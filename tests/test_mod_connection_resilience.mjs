import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  clientMod,
  transportMod,
  mainMod,
  TeamMod,
  makeBaseIdentityCtx,
  makeBaseState,
  createView,
} from "./_mod_test_helpers.mjs";

const refreshMod = await import("../herdr/mods/team/client_refresh.js");
const sseMod = await import("../herdr/mods/team/sse_client.js");
const fleetIdxMod = await import("../herdr/mods/team/views/helpers/fleet_indexes.js");
const optimisticMod = await import("../herdr/mods/team/client_optimistic.js");

function flushTick() {
  return new Promise((resolve) => setImmediate(resolve));
}

function encodeAscii(str) {
  const bytes = new Uint8Array(str.length);
  for (let i = 0; i < str.length; i += 1) {
    bytes[i] = str.charCodeAt(i) & 0xff;
  }
  return bytes;
}

function encodeChunked(str) {
  return `${str.length.toString(16)}\r\n${str}\r\n`;
}

function makeMockSocket(chunks) {
  const queue = chunks.map((c) => (typeof c === "string" ? encodeAscii(c) : c));
  let waitResolve = null;
  let closed = false;
  return {
    get closed() {
      return closed;
    },
    push(chunk) {
      if (closed) return;
      const bytes = typeof chunk === "string" ? encodeAscii(chunk) : chunk;
      if (waitResolve) {
        const res = waitResolve;
        waitResolve = null;
        res(bytes);
      } else {
        queue.push(bytes);
      }
    },
    end() {
      if (waitResolve) {
        const res = waitResolve;
        waitResolve = null;
        res(null);
      } else {
        queue.push(null);
      }
    },
    async write() {},
    read() {
      if (closed) return Promise.resolve(null);
      if (queue.length > 0) return Promise.resolve(queue.shift());
      return new Promise((resolve) => {
        waitResolve = resolve;
      });
    },
    close() {
      closed = true;
      if (waitResolve) {
        const res = waitResolve;
        waitResolve = null;
        res(null);
      }
    },
  };
}

function makeHealthySnapshot(rev = 1) {
  return {
    revision: rev,
    api_version: 1,
    features: ["snapshot", "events"],
    runs: [{ id: `run-${rev}`, status: "running", agent: "coder", machine: "core:A-local" }],
    messages: [],
    questions: [],
    automations: [],
    automation_runs: [],
    notes: [],
    teams: [],
    agents: [{ slug: "coder", display_name: "Coder" }],
    agent_state: [],
    settings: { max_concurrent_runs: 8 },
  };
}

// ============================================================================
// 1. Idempotent GET fast retry & 15s default timeout (client_transport.js)
// ============================================================================

test("1. client_transport: GET default timeout is 15000ms, retries once on transient/502/503/504, never retries 4xx/500/writes or retries=0", async () => {
  resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  try {
    // 1a. Default GET timeout is 15000ms
    const timeoutArgs = [];
    globalThis.fetch = async () => ({
      ok: true,
      status: 200,
      async text() {
        return JSON.stringify({ ok: true });
      },
    });
    const sleepRecorder = (ms) => {
      timeoutArgs.push(ms);
      return new Promise(() => {});
    };
    const okRes = await transportMod.fetchJson("http://127.0.0.1:8421/health", "tok", { sleep: sleepRecorder });
    assert.equal(okRes.ok, true);
    assert.equal(timeoutArgs[0], 15000, "default GET timeout must be 15000ms");

    // 1b. GET retries once on transient network error with 250ms backoff via sleepFn
    let calls = 0;
    const backoffSleeps = [];
    globalThis.fetch = async () => {
      calls += 1;
      if (calls === 1) throw new Error("ECONNRESET");
      return {
        ok: true,
        status: 200,
        async text() {
          return JSON.stringify({ recovered: true });
        },
      };
    };
    const retryRes = await transportMod.fetchJson("http://127.0.0.1:8421/snapshot", "tok", {
      sleep: (ms) => {
        if (ms <= 500) {
          backoffSleeps.push(ms);
          return Promise.resolve();
        }
        return new Promise(() => {});
      },
    });
    assert.equal(calls, 2, "GET must retry once on transient network error");
    assert.equal(retryRes.recovered, true);
    assert.deepEqual(backoffSleeps, [250], "GET retry should back off 250ms via sleepFn");

    // 1c. GET retries once on 502 / 503 / 504
    for (const status of [502, 503, 504]) {
      let attempt = 0;
      globalThis.fetch = async () => {
        attempt += 1;
        if (attempt === 1) {
          return { ok: false, status, async text() { return `HTTP ${status}`; } };
        }
        return { ok: true, status: 200, async text() { return JSON.stringify({ status }); } };
      };
      const res = await transportMod.fetchJson("http://127.0.0.1:8421/snapshot", "tok");
      assert.equal(attempt, 2, `GET must retry once on HTTP ${status}`);
      assert.equal(res.status, status);
    }

    // 1d. GET does NOT retry on 400 / 401 / 404 / 500
    for (const status of [400, 401, 404, 500]) {
      let attempt = 0;
      globalThis.fetch = async () => {
        attempt += 1;
        return { ok: false, status, async text() { return JSON.stringify({ detail: `err-${status}` }); } };
      };
      await assert.rejects(
        () => transportMod.fetchJson("http://127.0.0.1:8421/item", "tok"),
        (err) => err.status === status,
      );
      assert.equal(attempt, 1, `GET must NOT retry on HTTP ${status}`);
    }

    // 1e. Write methods (POST/PUT/PATCH/DELETE) NEVER retry on transient error
    for (const method of ["POST", "PUT", "PATCH", "DELETE"]) {
      let attempt = 0;
      globalThis.fetch = async () => {
        attempt += 1;
        throw new Error("socket reset");
      };
      await assert.rejects(
        () => transportMod.fetchJson("http://127.0.0.1:8421/items", "tok", { method, body: { a: 1 } }),
        /socket reset/,
      );
      assert.equal(attempt, 1, `${method} must NOT retry on network error`);
    }

    // 1f. opts.retries = 0 disables GET retry
    let zeroRetryCalls = 0;
    globalThis.fetch = async () => {
      zeroRetryCalls += 1;
      throw new Error("transient fail");
    };
    await assert.rejects(
      () => transportMod.fetchJson("http://127.0.0.1:8421/snapshot", "tok", { retries: 0 }),
      /transient fail/,
    );
    assert.equal(zeroRetryCalls, 1, "retries: 0 must disable GET retry");

    // 1g. Immediate retry when no sleepFn is provided (even when shell setTimeout throws)
    let noSleepCalls = 0;
    globalThis.fetch = async () => {
      noSleepCalls += 1;
      if (noSleepCalls === 1) throw new Error("reset");
      return { ok: true, status: 200, async text() { return JSON.stringify({ immediate: true }); } };
    };
    const immRes = await transportMod.fetchJson("http://127.0.0.1:8421/snapshot", "tok");
    assert.equal(noSleepCalls, 2);
    assert.equal(immRes.immediate, true);
  } finally {
    globalThis.fetch = origFetch;
  }
});

// ============================================================================
// 2. 2-strike offline debounce, preserve hubEtag, isolated hub vs bd errors
// ============================================================================

test("2. client_refresh: 2-strike debounce preserves hubOnline/hubEtag/bdOnline on single blip and flips offline on strike 2", async () => {
  const env = resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  try {
    const client = new clientMod.TeamClient();
    client.configLoaded = true;
    client.bdToken = "bd-tok";
    client.hubToken = "hub-tok";
    client.identityLoadedAt = Date.now();
    client.state.identityStatus = "ready";
    client.state.identityContext = makeBaseIdentityCtx("dev-box-01");

    let hubMode = "ok";
    let bdMode = "ok";
    let hubRev = 10;
    const seenIfNoneMatch = [];

    globalThis.fetch = async (url, init = {}) => {
      const u = String(url);
      if (u.includes("/snapshot")) {
        seenIfNoneMatch.push(init.headers?.["If-None-Match"]);
        if (hubMode === "fail") throw new Error("hub socket reset");
        if (hubMode === "304") {
          return {
            ok: false,
            status: 304,
            headers: new Map([["etag", `"rev-${hubRev}"`]]),
            async text() {
              return "";
            },
          };
        }
        return {
          ok: true,
          status: 200,
          headers: new Map([["etag", `"rev-${hubRev}"`]]),
          async text() {
            return JSON.stringify(makeHealthySnapshot(hubRev));
          },
        };
      }
      if (bdMode === "fail") throw new Error("bd busy");
      if (u.includes("/v0/beads/context")) {
        return { ok: true, status: 200, async text() { return JSON.stringify({ backend: "dolt" }); } };
      }
      return { ok: true, status: 200, async text() { return JSON.stringify({ items: [], has_more: false }); } };
    };

    // Initial healthy sync establishes _hasSyncedHub and _hasSyncedBd
    await client.refreshAll(true);
    assert.equal(client.state.hubOnline, true);
    assert.equal(client.state.bdOnline, true);
    assert.equal(client.hubEtag, '"rev-10"');

    // Strike 1 on refreshHubSnapshot: stays online, preserves hubEtag, no offlineReason flash!
    hubMode = "fail";
    await client.refreshHubSnapshot({ force: true });
    assert.equal(client.state.hubOnline, true, "single hub blip must NOT flip hubOnline=false");
    assert.equal(client.hubEtag, '"rev-10"', "single hub blip must preserve hubEtag");
    assert.equal(client.state.offlineReason, "", "single hub blip must not flash offlineReason");
    assert.ok(client.lastTransientHubError.includes("hub socket reset"));

    // Recovery after strike 1 resets streak and sends preserved If-None-Match
    hubMode = "304";
    seenIfNoneMatch.length = 0;
    await client.refreshHubSnapshot({ force: true });
    assert.equal(client.state.hubOnline, true);
    assert.equal(seenIfNoneMatch[0], '"rev-10"', "preserved hubEtag should be reused on recovery");
    assert.equal(client._hubFailStreak, 0);

    // Strike 1 + Strike 2 on refreshHubSnapshot -> flips offline and preserves hubEtag for recovery
    hubMode = "fail";
    await client.refreshHubSnapshot({ force: true });
    assert.equal(client.state.hubOnline, true, "new strike 1 stays online");
    await client.refreshHubSnapshot({ force: true });
    assert.equal(client.state.hubOnline, false, "strike 2 must flip hubOnline=false");
    assert.equal(client.hubEtag, '"rev-10"', "strike 2 must preserve hubEtag for recovery");
    assert.match(client.state.offlineReason, /team-hub unreachable/);

    // Recover hub
    hubMode = "ok";
    hubRev = 11;
    await client.refreshHubSnapshot({ force: true });
    assert.equal(client.state.hubOnline, true);
    assert.equal(client.hubEtag, '"rev-11"');

    // Isolated bd failure: strike 1 keeps bdOnline=true and hubOnline=true; strike 2 flips ONLY bdOnline=false
    bdMode = "fail";
    await client.refreshAll(true);
    assert.equal(client.state.bdOnline, true, "single bd blip must NOT flip bdOnline=false");
    assert.equal(client.state.hubOnline, true, "bd failure must NEVER flip hubOnline=false");
    assert.equal(client.state.offlineReason, "");

    await client.refreshAll(true);
    assert.equal(client.state.bdOnline, false, "second consecutive bd failure flips bdOnline=false");
    assert.equal(client.state.hubOnline, true, "hubOnline must remain true when only bd fails");
    assert.match(client.state.offlineReason, /bd serve unreachable/);

    // Recover bd
    bdMode = "ok";
    await client.refreshAll(true);
    assert.equal(client.state.bdOnline, true);
    assert.equal(client.state.hubOnline, true);

    // Overall withTimeout trip in refreshAll follows 2-strike rule after prior sync
    globalThis.fetch = () => new Promise(() => {});
    const cx = env.createCx();
    await client.refreshAll(true, { sleep: (ms) => cx.sleep(ms), timeoutMs: 200, overallTimeoutMs: 25 });
    assert.equal(client.state.hubOnline, true, "overall timeout strike 1 must preserve hubOnline");
    assert.equal(client.state.bdOnline, true, "overall timeout strike 1 must preserve bdOnline");
    assert.equal(client.hubEtag, '"rev-11"', "overall timeout strike 1 must preserve hubEtag");

    await client.refreshAll(true, { sleep: (ms) => cx.sleep(ms), timeoutMs: 200, overallTimeoutMs: 25 });
    assert.equal(client.state.hubOnline, false, "overall timeout strike 2 flips hubOnline=false");
    assert.equal(client.state.bdOnline, false, "overall timeout strike 2 flips bdOnline=false");
    assert.equal(client.hubEtag, '"rev-11"', "overall timeout strike 2 must preserve hubEtag for recovery");
  } finally {
    globalThis.fetch = origFetch;
  }
});

// ============================================================================
// 3. 5s degraded recovery polling, 60s SSE readTimeout, 304 skips computeDigest, SSE coalescing & isolated sleep
// ============================================================================

test("3. client_refresh & sse_client: 5s degraded polling even with SSE, 304 skips computeDigest, 60s SSE readTimeout, coalescing without shared streamCx.sleep", async () => {
  const env = resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  try {
    // 3a. POLL_INTERVAL_DEGRADED_MS === 5000 even when sseConnected === true
    assert.equal(refreshMod.POLL_INTERVAL_DEGRADED_MS, 5000);
    const client = new clientMod.TeamClient();
    client.configLoaded = true;
    client.bdToken = "bd-tok";
    client.hubToken = "hub-tok";
    client.sseConnected = true;
    client.state.hasSynced = true;
    client.state.hubOnline = true;
    client.state.bdOnline = true;
    assert.equal(client.pollIntervalMs(), 60000);

    client.state.hubOnline = false;
    assert.equal(client.pollIntervalMs(), 5000, "degraded hubOnline must poll every 5s even when sseConnected=true");
    client.state.hubOnline = true;
    client.state.bdOnline = false;
    assert.equal(client.pollIntervalMs(), 5000, "degraded bdOnline must poll every 5s even when sseConnected=true");
    const now = Date.now();
    client.lastFetchAt = now - 5000;
    client.lastFullRefreshCompletedAt = now - 5000;
    assert.equal(client.isPollDue(now), true);

    // 3b. 304 Not Modified in refreshHubSnapshot skips computeDigest() completely
    client.state.hubOnline = true;
    client.state.bdOnline = true;
    client._hasSyncedHub = true;
    client.hubEtag = '"rev-50"';
    client.hubEtagHubUrl = client.hubUrl("");
    client.hubRevision = 50;
    globalThis.fetch = async () => ({
      ok: false,
      status: 304,
      headers: new Map([["etag", '"rev-50"']]),
      async text() {
        return "";
      },
    });
    let digestCalls = 0;
    const origDigest = client.computeDigest.bind(client);
    client.computeDigest = () => {
      digestCalls += 1;
      return origDigest();
    };
    const r304 = await client.refreshHubSnapshot({ force: true });
    assert.equal(r304.changed, false);
    assert.equal(digestCalls, 0, "304 Not Modified with unchanged hubOnline must skip computeDigest()");
    client.computeDigest = origDigest;

    // 3c. sse_client default readTimeoutMs is 60000ms
    const seenSseSleeps = [];
    const sockTimeout = makeMockSocket([
      "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n",
    ]);
    const sseReadPromise = sseMod.subscribeRevisionEvents({
      url: "http://127.0.0.1:8421/events",
      token: "tok",
      sleep: (ms) => {
        seenSseSleeps.push(ms);
        return new Promise(() => {});
      },
      connectFn: async () => sockTimeout,
    });
    await flushTick();
    await flushTick();
    sockTimeout.end();
    await sseReadPromise;
    assert.ok(seenSseSleeps.includes(60000), `expected default SSE readTimeoutMs=60000, saw ${JSON.stringify(seenSseSleeps)}`);

    // 3d. SSE onRevision burst coalesces with 150ms debounce AND does NOT pass streamCx.sleep into refreshHubSnapshot
    const sseClient = new clientMod.TeamClient();
    sseClient.configLoaded = true;
    sseClient.hubToken = "hub-tok";
    sseClient.hubRevision = 200;
    sseClient.state.hubFeatures = ["snapshot", "events"];
    sseClient.state.hasSynced = true;
    sseClient._hasSyncedHub = true;

    let currentRev = 201;
    let snapshotFetches = 0;
    const receivedSleeps = [];
    const streamSleepSentinel = () => new Promise(() => {});
    const origRefreshSnap = sseClient.refreshHubSnapshot.bind(sseClient);
    sseClient.refreshHubSnapshot = (opts = {}) => {
      receivedSleeps.push(opts.sleep || null);
      return origRefreshSnap(opts);
    };
    globalThis.fetch = async () => {
      snapshotFetches += 1;
      return {
        ok: true,
        status: 200,
        headers: new Map([["etag", `"rev-${currentRev}"`]]),
        async text() {
          return JSON.stringify(makeHealthySnapshot(currentRev));
        },
      };
    };

    const burstSock = makeMockSocket([
      "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n",
    ]);
    env.netConnectImpl = async () => burstSock;
    sseClient.startEventStream(env.createCx(), {
      sleep: streamSleepSentinel,
      onChange: () => {},
    });
    await flushTick();
    await flushTick();

    // Push a rapid burst of 5 revisions (201..205)
    currentRev = 201;
    burstSock.push(
      encodeChunked('id: 201\ndata: {"revision": 201}\n\n') +
      encodeChunked('id: 202\ndata: {"revision": 202}\n\n') +
      encodeChunked('id: 203\ndata: {"revision": 203}\n\n') +
      encodeChunked('id: 204\ndata: {"revision": 204}\n\n') +
      encodeChunked('id: 205\ndata: {"revision": 205}\n\n'),
    );
    await flushTick();
    await flushTick();
    await flushTick();

    assert.ok(snapshotFetches <= 1, `burst of 5 SSE events must coalesce before debounce fires (got ${snapshotFetches})`);
    assert.ok(
      receivedSleeps.every((s) => s !== streamSleepSentinel),
      "refreshHubSnapshot must NEVER receive streamCx.sleep",
    );

    // Fire 150ms debounce timer -> fetches final revision 205 once
    currentRev = 205;
    env.runAfterTimers(200);
    await flushTick();
    await flushTick();
    await flushTick();
    assert.equal(sseClient.hubRevision, 205);
    assert.ok(snapshotFetches <= 2, `5-event burst should produce at most 2 fetches total (got ${snapshotFetches})`);

    burstSock.end();
    sseClient.stopEventStream();
    await env.flushSpawns();
  } finally {
    globalThis.fetch = origFetch;
  }
});

// ============================================================================
// 4. Preserve valid identityContext on transient hc timeout + 120s TTL + 5m /v0/beads/context cache
// ============================================================================

test("4. client: discoverIdentity preserves valid identityContext on transient hc error, uses 120s TTL, and caches /v0/beads/context for 5m", async () => {
  let hcFail = false;
  let hcCalls = 0;
  resetHerdrTestEnv({
    hcImpl: async (args) => {
      hcCalls += 1;
      if (hcFail) {
        return { code: 1, stdout: "", stderr: "hc timed out" };
      }
      if (args[0] === "server" && args[1] === "status") {
        return { code: 0, stdout: JSON.stringify({ core: { id: "A-local", name: "local-box" } }), stderr: "" };
      }
      if (args[0] === "machine" && args[1] === "ls") {
        return { code: 0, stdout: JSON.stringify({ machines: [] }), stderr: "" };
      }
      return { code: 0, stdout: "{}", stderr: "" };
    },
  });

  const client = new clientMod.TeamClient();
  client.configLoaded = true;
  client.bdToken = "bd-tok";
  client.hubToken = "hub-tok";

  // Initial discovery succeeds
  const ctx1 = await client.discoverIdentity(true);
  assert.equal(ctx1.ownMachine, "core:A-local");
  assert.equal(client.state.identityStatus, "ready");
  assert.equal(hcCalls, 2);

  // Within 120s TTL (e.g. 90s old), non-force discoverIdentity uses cache (0 hc calls!)
  client.identityLoadedAt = Date.now() - 90000;
  hcCalls = 0;
  const ctxCached = await client.discoverIdentity(false);
  assert.equal(ctxCached.ownMachine, "core:A-local");
  assert.equal(hcCalls, 0, "discoverIdentity default TTL must be 120000ms (90s old must hit cache)");

  // Transient hc failure when identity is already valid preserves identityContext and status="ready"!
  hcFail = true;
  const ctxPreserved = await client.discoverIdentity(true);
  assert.equal(client.state.identityStatus, "ready", "transient hc error must preserve identityStatus='ready'");
  assert.equal(client.state.identityContext?.ownMachine, "core:A-local", "transient hc error must preserve identityContext");
  assert.equal(ctxPreserved?.ownMachine, "core:A-local");

  // Explicit clearOnError: true DOES clear cached identity
  const ctxCleared = await client.discoverIdentity(true, { clearOnError: true });
  assert.equal(ctxCleared, null);
  assert.equal(client.state.identityStatus, "unavailable");
  assert.equal(client.state.identityContext, null);

  // /v0/beads/context cached for 5 minutes (bypass on force: true)
  const origFetch = globalThis.fetch;
  try {
    let contextCalls = 0;
    globalThis.fetch = async (url) => {
      const u = String(url);
      if (u.includes("/v0/beads/context")) {
        contextCalls += 1;
        return { ok: true, status: 200, async text() { return JSON.stringify({ backend: "dolt", n: contextCalls }); } };
      }
      if (u.includes("/snapshot")) {
        return {
          ok: true,
          status: 200,
          headers: new Map([["etag", '"rev-1"']]),
          async text() {
            return JSON.stringify(makeHealthySnapshot(1));
          },
        };
      }
      return { ok: true, status: 200, async text() { return JSON.stringify({ items: [], has_more: false }); } };
    };
    hcFail = false;

    await client.refreshAll(false);
    assert.equal(contextCalls, 1);
    assert.equal(client.state.bdContext.n, 1);

    // Non-force poll within 5 minutes skips /v0/beads/context
    client.lastFetchAt = 0;
    await client.refreshAll(false);
    assert.equal(contextCalls, 1, "non-force refreshAll within 5m must use cached /v0/beads/context");

    // Force poll bypasses cache
    await client.refreshAll(true);
    assert.equal(contextCalls, 2, "force refreshAll must bypass /v0/beads/context cache");

    // Expired (> 5 minutes) non-force poll refreshes /v0/beads/context
    client._bdContextLoadedAt = Date.now() - 301000;
    client.lastFetchAt = 0;
    await client.refreshAll(false);
    assert.equal(contextCalls, 3, "expired (>5m) /v0/beads/context must refetch");
  } finally {
    globalThis.fetch = origFetch;
  }
});

// ============================================================================
// 5. Concurrent _bgQueue (BG_MAX_CONCURRENCY = 6)
// ============================================================================

test("5. client: _bgQueue runs up to BG_MAX_CONCURRENCY=6 tasks concurrently so fast sends never stall behind slow spawns", async () => {
  const env = resetHerdrTestEnv();
  const client = new clientMod.TeamClient();
  const bgPromise = client._runBgLoop(env.createCx());

  let resolveSlow = null;
  const resolvers = [];
  try {
    // 5a. Slow task #1 does NOT block fast tasks #2..#6
    const completed = [];
    client.enqueueBgTask(async () => {
      await new Promise((r) => { resolveSlow = r; });
      completed.push("slow-1");
    });
    for (let i = 1; i <= 5; i += 1) {
      client.enqueueBgTask(async () => {
        completed.push(`fast-${i}`);
      });
    }
    await flushTick();
    await flushTick();
    assert.deepEqual(
      completed,
      ["fast-1", "fast-2", "fast-3", "fast-4", "fast-5"],
      "fast tasks must complete while slow task #1 is still pending",
    );
    resolveSlow();
    resolveSlow = null;
    await flushTick();
    assert.deepEqual(completed, ["fast-1", "fast-2", "fast-3", "fast-4", "fast-5", "slow-1"]);

    // 5b. Concurrency caps strictly at 6 across 8 tasks, and errors do not leak slots
    let active = 0;
    let maxActive = 0;
    for (let i = 0; i < 8; i += 1) {
      client.enqueueBgTask(async () => {
        active += 1;
        maxActive = Math.max(maxActive, active);
        try {
          await new Promise((res, rej) => {
            resolvers.push({ idx: i, res, rej });
          });
        } finally {
          active -= 1;
        }
      });
    }
    await flushTick();
    await flushTick();
    assert.equal(maxActive, 6, "concurrency must reach and cap at BG_MAX_CONCURRENCY=6");
    assert.equal(resolvers.length, 6, "tasks 7 & 8 must stay queued while 6 are active");

    // Reject task 0 and resolve task 1 -> tasks 6 & 7 immediately start
    resolvers[0].rej(new Error("boom"));
    resolvers[1].res();
    await flushTick();
    await flushTick();
    assert.equal(resolvers.length, 8, "freeing 2 slots must immediately start remaining 2 queued tasks");
    assert.equal(maxActive, 6, "max concurrency must never exceed 6");

    for (let i = 2; i < resolvers.length; i += 1) resolvers[i].res();
    await flushTick();
    await flushTick();
    assert.equal(active, 0);
  } finally {
    if (resolveSlow) resolveSlow();
    for (const r of resolvers) r.res();
    client.stopBgLoop();
    await bgPromise;
  }
});

// ============================================================================
// 6. maybeDrainLocalQueue no busy-spin, maybeAutoReconcileLocal local hc ls --json, hubOnly bumpRefresh
// ============================================================================

test("6. lifecycle_queue: maybeDrainLocalQueue skips spawn when all targets are working, maybeAutoReconcileLocal uses hc ls --json, and all 3 use hubOnly refresh", async () => {
  // 6a. Working-only local queued targets: zero spawns, zero ensureIdentityContext, zero notify
  const envWork = resetHerdrTestEnv({
    terminals: [{ address: "t5", state: "live", status: "working" }],
  });
  const sbWork = createView("sidebar", {}, {
    hubOnline: true,
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    messages: [
      {
        id: "m-work-1",
        to_addr: "core:A-local/t5",
        body: "Waiting for worker",
        status: "queued",
        created_at: "2026-04-02T10:00:00Z",
      },
    ],
  });
  let idEnsureCalls = 0;
  sbWork.client.ensureIdentityContext = async () => {
    idEnsureCalls += 1;
    return sbWork.client.state.identityContext;
  };
  const cxWork = envWork.createCx();
  let spawnCalls = 0;
  const origSpawn = cxWork.spawn;
  cxWork.spawn = (fn) => {
    spawnCalls += 1;
    return origSpawn(fn);
  };

  sbWork.maybeDrainLocalQueue(cxWork);
  await envWork.flushSpawns();
  assert.equal(spawnCalls, 0, "working-only local queue must NOT spawn async drain task");
  assert.equal(idEnsureCalls, 0, "working-only local queue must NOT call ensureIdentityContext");
  assert.equal(envWork.notifyCount, 0, "working-only local queue must NOT call notify()");

  // 6b. When a target is idle, drain runs and bumps hubOnly refresh
  envWork.terminals = [{ address: "t5", state: "live", status: "idle" }];
  sbWork.client.claimMessage = async (id) => ({ id, body: "Waiting for worker", claim_token: "tok-1", status: "delivering" });
  sbWork.client.ackMessage = async (id, body) => ({ id, ...body });
  const drainBumps = [];
  sbWork.bumpRefresh = (opts) => drainBumps.push(opts);
  sbWork.maybeDrainLocalQueue(cxWork);
  await envWork.flushSpawns();
  assert.equal(spawnCalls, 1);
  assert.deepEqual(drainBumps, [{ hubOnly: true }], "maybeDrainLocalQueue must call bumpRefresh({ hubOnly: true })");

  // 6c. maybeAutoReconcileLocal calls `hc ls --json` (NO --all) and bumpRefresh({ hubOnly: true })
  const seenHcArgs = [];
  const envRec = resetHerdrTestEnv({
    terminals: [{ address: "local/t99", state: "finished", exit_code: 1 }],
    hcImpl: async (args) => {
      seenHcArgs.push(args);
      if (args[0] === "ls") {
        return {
          code: 0,
          stdout: JSON.stringify({ terminals: [{ address: "t99", state: "finished", exit_code: 1 }] }),
          stderr: "",
        };
      }
      return { code: 0, stdout: "{}", stderr: "" };
    },
  });
  const sbRec = createView("sidebar", {}, {
    hubOnline: true,
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    runs: [
      {
        id: "r-old",
        machine: "core:A-local",
        terminal: "core:A-local/t99",
        status: "running",
        started_at: new Date(Date.now() - 120000).toISOString(),
      },
    ],
  });
  sbRec.client.identityLoadedAt = Date.now();
  sbRec.client.reconcileSnapshot = async () => ({ checked: 1 });
  const recBumps = [];
  sbRec.bumpRefresh = (opts) => recBumps.push(opts);
  sbRec.maybeAutoReconcileLocal(envRec.createCx());
  await envRec.flushSpawns();
  assert.deepEqual(seenHcArgs, [["ls", "--json"]], "maybeAutoReconcileLocal must call local-only hc ls --json");
  assert.deepEqual(recBumps, [{ hubOnly: true }], "maybeAutoReconcileLocal must call bumpRefresh({ hubOnly: true })");
});

// ============================================================================
// 7. O(1) FleetIndexes direct-ref cache & single projectOptimisticState in main.js
// ============================================================================

test("7. fleet_indexes & main: captureFleetStateRefs stores direct refs for O(1) identity checks and main.js avoids double projection", () => {
  const env = resetHerdrTestEnv();
  const beads = Array.from({ length: 100 }, (_, i) => ({ id: `b-${i}`, title: `Item ${i}`, status: "open" }));
  const runs = [{ id: "r-1", status: "running" }];
  const messages = [{ id: "m-1", status: "delivered" }];
  const readyIds = new Set(["b-0"]);
  const terminalActivity = { "core:A-local/t1": { subagents: 1 } };

  let middleReads = 0;
  const trackedBeads = new Proxy(beads, {
    get(target, prop, receiver) {
      if (typeof prop === "string" && /^\d+$/.test(prop)) {
        const idx = Number(prop);
        if (idx > 0 && idx < target.length - 1) middleReads += 1;
      }
      return Reflect.get(target, prop, receiver);
    },
  });

  const state = makeBaseState({
    beads: trackedBeads,
    runs,
    messages,
    readyIds,
    terminalActivity,
  });

  const refs = fleetIdxMod.captureFleetStateRefs(state);
  assert.equal(refs.beads, trackedBeads, "captureFleetStateRefs must store direct beads array reference");
  assert.equal(refs.runs, runs, "captureFleetStateRefs must store direct runs array reference");
  assert.equal(refs.messages, messages, "captureFleetStateRefs must store direct messages array reference");
  assert.equal(refs.readyIds, readyIds, "captureFleetStateRefs must store direct readyIds Set reference");

  middleReads = 0;
  assert.equal(fleetIdxMod.sameFleetStateRefs(state, refs), true);
  assert.equal(middleReads, 0, "sameFleetStateRefs must stay O(1) without scanning middle array elements");

  // main.js render() uses client.snapshot() directly without re-running projectOptimisticState
  const prevChecking = env.checking;
  env.checking = true;
  env.props = { role: "sidebar-top" };
  const modView = new TeamMod();
  modView.init(env.props, env.createCx());
  env.checking = prevChecking;

  let applyCount = 0;
  modView.client.state.beads = [{ id: "b-opt", title: "Opt", status: "open", priority: 2, labels: [] }];
  optimisticMod.setPendingOverlay(modView.client, {
    entityType: "bead",
    entityId: "b-opt",
    apply: (b) => {
      applyCount += 1;
      return { ...b, priority: 0 };
    },
    matchesServer: (b) => b?.priority === 0,
  });
  modView.render(env.createCx());
  assert.equal(applyCount, 1, "TeamMod.render() must project optimistic state once via snapshot(), not twice");
  mainMod._resetClientForTests();
});

test("refreshHubSnapshot latches _pendingSseRevision monotonically mid-flight and drains follow-up (C-188)", async () => {
  resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  try {
    const client = new clientMod.TeamClient();
    client.configLoaded = true;
    client.hubToken = "hub-tok";
    client.bdToken = "bd-tok";
    client.hubRevision = 200;
    client.state.hubOnline = true;
    client.state.bdOnline = true;
    client.state.hasSynced = true;

    let snapCalls = 0;
    let releaseFirst = null;
    globalThis.fetch = async (url) => {
      if (String(url).includes("/snapshot")) {
        snapCalls += 1;
        if (snapCalls === 1) {
          await new Promise((resolve) => { releaseFirst = resolve; });
          return {
            ok: true,
            status: 200,
            headers: { get: (k) => (k.toLowerCase() === "etag" ? '"rev-201"' : null) },
            text: async () => JSON.stringify({ revision: 201, features: ["snapshot"], runs: [{ id: "r-201", status: "running" }], agents: [] }),
          };
        }
        return {
          ok: true,
          status: 200,
          headers: { get: (k) => (k.toLowerCase() === "etag" ? '"rev-205"' : null) },
          text: async () => JSON.stringify({ revision: 205, features: ["snapshot"], runs: [{ id: "r-205", status: "running" }], agents: [] }),
        };
      }
      return { ok: true, status: 200, text: async () => JSON.stringify({}) };
    };

    const p1 = client.refreshHubSnapshot({ expectedRevision: 201 });
    await new Promise((r) => setImmediate(r));
    assert.equal(snapCalls, 1);
    const inFlightRef = client.snapshotInFlight;

    // Mid-flight revisions 205 then out-of-order 203 must latch monotonically at 205 and share in-flight refresh.
    const p2 = client.refreshHubSnapshot({ expectedRevision: 205 });
    const p3 = client.refreshHubSnapshot({ expectedRevision: 203 });
    assert.equal(client.snapshotInFlight, inFlightRef);
    assert.equal(client._pendingSseRevision, 205);

    releaseFirst();
    const [res] = await Promise.all([p1, p2, p3]);
    assert.equal(snapCalls, 2, "must immediately follow up with rev 205 after rev 201 settles");
    assert.equal(client.hubRevision, 205);
    assert.equal(client.state.runs[0].id, "r-205");
    assert.equal(res.changed, true);
    assert.equal(client._pendingSseRevision, null);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("refreshAll isolates hung bd requests via per-task timeout so settled hub snapshot keeps hubOnline=true (C-189)", async () => {
  const env = resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  try {
    const client = new clientMod.TeamClient();
    client.configLoaded = true;
    client.hubToken = "hub-tok";
    client.bdToken = "bd-tok";

    globalThis.fetch = (url) => {
      if (String(url).includes("/snapshot")) {
        return Promise.resolve({
          ok: true,
          status: 200,
          headers: { get: (k) => (k.toLowerCase() === "etag" ? '"rev-77"' : null) },
          text: async () => JSON.stringify({
            revision: 77,
            features: ["snapshot"],
            runs: [{ id: "r-77", status: "running" }],
            agents: [{ slug: "coder" }],
          }),
        });
      }
      // Hang all bd serve endpoints forever.
      return new Promise(() => {});
    };

    const cx = env.createCx();
    await client.refreshAll(true, { sleep: (ms) => cx.sleep(ms), timeoutMs: 200, overallTimeoutMs: 25 });
    assert.equal(client.state.hubOnline, true, "settled hub snapshot must keep hubOnline=true when bd hangs");
    assert.equal(client.state.bdOnline, false, "hung bd must flip bdOnline=false on first sync");
    assert.equal(client.hubRevision, 77);
    assert.equal(client.state.runs[0].id, "r-77");
    assert.match(client.state.offlineReason, /bd serve unreachable/);
    assert.doesNotMatch(client.state.offlineReason, /team-hub unreachable/);
  } finally {
    globalThis.fetch = origFetch;
  }
});
