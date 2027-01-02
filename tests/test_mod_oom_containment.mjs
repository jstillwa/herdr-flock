import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  clientMod,
  transportMod,
  makeBaseIdentityCtx,
} from "./_mod_test_helpers.mjs";

const beadsMod = await import("../herdr/mods/team/client_beads.js");

function makeHealthySnapshot(rev = 10, features = ["snapshot", "events"]) {
  return {
    revision: rev,
    api_version: 1,
    features,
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

function makeConfiguredClient({ features = ["snapshot", "events"] } = {}) {
  const client = new clientMod.TeamClient();
  client.configLoaded = true;
  client.bdToken = "bd-tok";
  client.hubToken = "hub-tok";
  client.state.hubFeatures = features;
  client.state.bdOnline = true;
  client.state.hubOnline = true;
  return client;
}

function makeManyBeadsAndMemories() {
  const beads = [];
  for (let i = 0; i < 500; i += 1) {
    beads.push({
      id: `bd-${String(i).padStart(4, "0")}`,
      title: `Task number ${i} with description payload`,
      status: i % 3 === 0 ? "in_progress" : "open",
      updated_at: "2027-01-01T00:00:00Z",
      labels: ["project:alpha", `tier:${i % 4}`],
      assignee: "coder",
      priority: i % 5,
    });
  }
  const memories = [];
  for (let i = 0; i < 20; i += 1) {
    memories.push({
      key: `mem-${i}`,
      updated_at: "2027-01-01T00:00:00Z",
      content: "x".repeat(4000),
    });
  }
  return { beads, memories };
}

function makeSleepSpy() {
  const calls = [];
  const sleep = (ms) => {
    calls.push(ms);
    if (ms <= 1000) return Promise.resolve();
    return new Promise(() => {});
  };
  return { calls, sleep };
}

async function seedSyncedClient(client, { etag = 'W/"rev-10"', rev = 10, features = ["snapshot", "events"] } = {}) {
  globalThis.fetch = async () => ({
    ok: true,
    status: 200,
    headers: new Map([["etag", etag]]),
    async text() {
      return JSON.stringify(makeHealthySnapshot(rev, features));
    },
  });
  await client.refreshHubSnapshot({ force: true });
  assert.equal(client.hubEtag, etag);
  assert.equal(client.state.hubOnline, true);
  assert.equal(client.state.hasSynced, true);
}

// ============================================================================
// 1. client_errors.js
// ============================================================================

test("client_errors: exports LOCAL_ERROR_BACKOFF_MS, isOutOfMemoryError, isLocalRuntimeError, and computeLocalErrorBackoffMs", async () => {
  const errorsMod = await import("../herdr/mods/team/client_errors.js");

  assert.ok(Array.isArray(errorsMod.LOCAL_ERROR_BACKOFF_MS));
  assert.equal(errorsMod.LOCAL_ERROR_BACKOFF_MS[0], 30000);
  assert.equal(errorsMod.LOCAL_ERROR_BACKOFF_MS[errorsMod.LOCAL_ERROR_BACKOFF_MS.length - 1], 300000);
  for (let i = 1; i < errorsMod.LOCAL_ERROR_BACKOFF_MS.length; i += 1) {
    assert.ok(
      errorsMod.LOCAL_ERROR_BACKOFF_MS[i] >= errorsMod.LOCAL_ERROR_BACKOFF_MS[i - 1],
      "LOCAL_ERROR_BACKOFF_MS must be non-decreasing",
    );
  }

  const internalOom = Object.assign(new Error("out of memory"), { name: "InternalError" });
  const rangeOom = new RangeError("Allocation failed: Out of Memory");
  const genericOom = new Error("JavaScript out of memory");
  const http500 = Object.assign(new Error("HTTP 500 Internal Server Error"), { status: 500 });
  const http503 = Object.assign(new Error("Service Unavailable"), { status: 503 });
  const timeoutErr = new Error("fetch http://127.0.0.1:8421/snapshot timed out after 15000ms");
  const netErr = new Error("ECONNRESET");
  const invalidJsonErr = Object.assign(new Error("Malformed JSON response (HTTP 200)"), {
    code: "invalid_json",
    status: 200,
  });

  assert.equal(errorsMod.isOutOfMemoryError(internalOom), true);
  assert.equal(errorsMod.isOutOfMemoryError(rangeOom), true);
  assert.equal(errorsMod.isOutOfMemoryError(genericOom), true);
  assert.equal(errorsMod.isOutOfMemoryError(http500), false);
  assert.equal(errorsMod.isOutOfMemoryError(timeoutErr), false);
  assert.equal(errorsMod.isOutOfMemoryError(null), false);

  assert.equal(errorsMod.isLocalRuntimeError(internalOom), true);
  assert.equal(errorsMod.isLocalRuntimeError(rangeOom), true);
  assert.equal(errorsMod.isLocalRuntimeError(genericOom), true);
  assert.equal(errorsMod.isLocalRuntimeError(new SyntaxError("Unexpected token")), true);
  assert.equal(errorsMod.isLocalRuntimeError(new TypeError("Cannot read property")), true);
  assert.equal(errorsMod.isLocalRuntimeError(new ReferenceError("missingVar is not defined")), true);
  assert.equal(errorsMod.isLocalRuntimeError(invalidJsonErr), true);
  assert.equal(errorsMod.isLocalRuntimeError(http500), false);
  assert.equal(errorsMod.isLocalRuntimeError(http503), false);
  assert.equal(errorsMod.isLocalRuntimeError(timeoutErr), false);
  assert.equal(errorsMod.isLocalRuntimeError(netErr), false);

  assert.equal(errorsMod.computeLocalErrorBackoffMs(1), 30000);
  assert.equal(errorsMod.computeLocalErrorBackoffMs(2), 60000);
  assert.equal(errorsMod.computeLocalErrorBackoffMs(3), 120000);
  assert.equal(errorsMod.computeLocalErrorBackoffMs(4), 300000);
  assert.equal(errorsMod.computeLocalErrorBackoffMs(10), 300000);
});

// ============================================================================
// 2. client_transport.js
// ============================================================================

test("client_transport: parseJsonSafe parses valid JSON, returns null on SyntaxError, and re-throws OOM", () => {
  resetHerdrTestEnv();

  assert.deepEqual(transportMod.parseJsonSafe('  {"ok": true, "n": 1}  '), { ok: true, n: 1 });
  assert.equal(transportMod.parseJsonSafe(null), null);
  assert.equal(transportMod.parseJsonSafe("   "), null);
  assert.equal(transportMod.parseJsonSafe("{broken"), null);

  const origParse = JSON.parse;
  try {
    JSON.parse = () => {
      throw new Error("out of memory");
    };
    assert.throws(
      () => transportMod.parseJsonSafe('{"ok": true}'),
      /out of memory/i,
    );
  } finally {
    JSON.parse = origParse;
  }
});

test("client_transport: requestWithTimeout and fetchSnapshot make 1 fetch call with no retry on OOM", async () => {
  resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  const origParse = JSON.parse;

  try {
    // 2a. fetch() throws OOM
    let fetchCalls = 0;
    const sleepA = makeSleepSpy();
    globalThis.fetch = async () => {
      fetchCalls += 1;
      throw new Error("out of memory");
    };
    await assert.rejects(
      () => transportMod.requestWithTimeout("http://127.0.0.1:8421/snapshot", "tok", { sleep: sleepA.sleep }),
      /out of memory/i,
    );
    assert.equal(fetchCalls, 1, "requestWithTimeout must not retry when fetch throws OOM");
    assert.deepEqual(sleepA.calls.filter((ms) => ms <= 500), [], "must not sleep for 250ms retry on OOM");

    // 2b. resp.text() throws OOM via fetchSnapshot
    let textOomCalls = 0;
    const seenHeaders = [];
    const sleepB = makeSleepSpy();
    globalThis.fetch = async (_url, init = {}) => {
      textOomCalls += 1;
      seenHeaders.push(init.headers?.["If-None-Match"]);
      return {
        ok: true,
        status: 200,
        headers: new Map([["etag", 'W/"rev-11"']]),
        async text() {
          throw new Error("out of memory");
        },
      };
    };
    await assert.rejects(
      () => transportMod.fetchSnapshot("http://127.0.0.1:8421/snapshot", "tok", 'W/"rev-10"', { sleep: sleepB.sleep }),
      /out of memory/i,
    );
    assert.equal(textOomCalls, 1, "fetchSnapshot must not retry when resp.text throws OOM");
    assert.deepEqual(seenHeaders, ['W/"rev-10"']);
    assert.deepEqual(sleepB.calls.filter((ms) => ms <= 500), [], "must not sleep for 250ms retry on OOM");

    // 2c. JSON.parse() throws OOM via fetchSnapshot
    let parseOomCalls = 0;
    const sleepC = makeSleepSpy();
    globalThis.fetch = async () => {
      parseOomCalls += 1;
      return {
        ok: true,
        status: 200,
        headers: new Map([["etag", 'W/"rev-11"']]),
        async text() {
          return '{"revision":11}';
        },
      };
    };
    JSON.parse = () => {
      throw Object.assign(new Error("out of memory"), { name: "InternalError" });
    };
    await assert.rejects(
      () => transportMod.fetchSnapshot("http://127.0.0.1:8421/snapshot", "tok", 'W/"rev-10"', { sleep: sleepC.sleep }),
      /out of memory/i,
    );
    assert.equal(parseOomCalls, 1, "fetchSnapshot must not retry when JSON.parse throws OOM");
    assert.deepEqual(sleepC.calls.filter((ms) => ms <= 500), [], "must not sleep for 250ms retry on OOM");
  } finally {
    JSON.parse = origParse;
    globalThis.fetch = origFetch;
  }
});

test("client_transport: fetchUsage sends If-None-Match and handles 200 and 304 responses", async () => {
  resetHerdrTestEnv();
  assert.equal(typeof transportMod.fetchUsage, "function", "client_transport must export fetchUsage");

  const origFetch = globalThis.fetch;
  try {
    const requests = [];
    let mode = "200";
    globalThis.fetch = async (url, init = {}) => {
      requests.push({ url: String(url), method: init.method, headers: { ...(init.headers || {}) } });
      if (mode === "304") {
        return {
          ok: false,
          status: 304,
          headers: new Map([["etag", 'W/"usage-2"']]),
          async text() {
            return "";
          },
        };
      }
      if (mode === "304-no-etag") {
        return {
          ok: false,
          status: 304,
          headers: new Map(),
          async text() {
            return "";
          },
        };
      }
      return {
        ok: true,
        status: 200,
        headers: new Map([["etag", 'W/"usage-2"']]),
        async text() {
          return JSON.stringify({
            version: 1,
            items: { "core:A-local/t1": { context_pct: 55.2, compactions: 1 } },
            hub_machine: "core:A-local",
          });
        },
      };
    };

    const res200 = await transportMod.fetchUsage("http://127.0.0.1:8421/usage", "hub-tok", 'W/"usage-1"', {});
    assert.equal(res200.notModified, false);
    assert.equal(res200.etag, 'W/"usage-2"');
    assert.deepEqual(res200.data, {
      version: 1,
      items: { "core:A-local/t1": { context_pct: 55.2, compactions: 1 } },
      hub_machine: "core:A-local",
    });
    assert.equal(requests[0].method, "GET");
    assert.equal(requests[0].headers.Authorization, "Bearer hub-tok");
    assert.equal(requests[0].headers["If-None-Match"], 'W/"usage-1"');

    mode = "304";
    const res304 = await transportMod.fetchUsage("http://127.0.0.1:8421/usage", "hub-tok", 'W/"usage-2"', {});
    assert.equal(res304.notModified, true);
    assert.equal(res304.etag, 'W/"usage-2"');
    assert.equal(requests[1].headers["If-None-Match"], 'W/"usage-2"');

    mode = "304-no-etag";
    const res304Fallback = await transportMod.fetchUsage("http://127.0.0.1:8421/usage", "hub-tok", 'W/"usage-2"', {});
    assert.equal(res304Fallback.notModified, true);
    assert.equal(res304Fallback.etag, 'W/"usage-2"');
  } finally {
    globalThis.fetch = origFetch;
  }
});

// ============================================================================
// 3. client_digest.js & computeClientDigest in client_beads.js
// ============================================================================

function assertDigestContract(digestFn, label) {
  const client = makeConfiguredClient();
  const { beads, memories } = makeManyBeadsAndMemories();
  client.hubEtag = 'W/"rev-10"';
  client.state.beads = beads;
  client.state.memories = memories;
  client.state.readyIds = new Set(["bd-0001", "bd-0002"]);
  client.state.terminalUsage = { "core:A-local/t1": { context_pct: 30, compactions: 0 } };

  const d1 = digestFn(client);
  assert.equal(typeof d1, "string", `${label} must return a string`);
  assert.match(d1, /^[0-9a-f]+$/i, `${label} must return hex string, got length ${d1.length}`);
  assert.ok(d1.length > 0 && d1.length <= 32, `${label} must be compact (<= 32 chars), got ${d1.length}`);

  const dSame = digestFn(client);
  assert.equal(dSame, d1, `${label} must be stable when state is unchanged`);

  const origStatus = client.state.beads[10].status;
  client.state.beads[10].status = origStatus === "open" ? "in_progress" : "open";
  const dStatus = digestFn(client);
  assert.notEqual(dStatus, d1, `${label} must change when a bead status changes`);
  client.state.beads[10].status = origStatus;

  const origUpdatedAt = client.state.beads[10].updated_at;
  client.state.beads[10].updated_at = "2027-01-02T00:00:00Z";
  const dUpdated = digestFn(client);
  assert.notEqual(dUpdated, d1, `${label} must change when a bead updated_at changes`);
  client.state.beads[10].updated_at = origUpdatedAt;

  client.state.terminalUsage = { "core:A-local/t1": { context_pct: 82.5, compactions: 2 } };
  const dUsage = digestFn(client);
  assert.notEqual(dUsage, d1, `${label} must change when terminalUsage changes`);

  client.hubEtag = null;
  const dNoEtag = digestFn(client);
  assert.match(dNoEtag, /^[0-9a-f]+$/i, `${label} must return hex string when hubEtag is null`);
  assert.ok(dNoEtag.length > 0 && dNoEtag.length <= 32, `${label} must remain <= 32 chars when hubEtag is null, got ${dNoEtag.length}`);
}

test("client_digest: computeFastClientDigest returns compact fixed-length hex sensitive to bead and usage changes", async () => {
  resetHerdrTestEnv();
  const digestMod = await import("../herdr/mods/team/client_digest.js");
  assertDigestContract(digestMod.computeFastClientDigest, "computeFastClientDigest");
});

test("client_beads: computeClientDigest returns compact fixed-length hex sensitive to bead and usage changes", () => {
  resetHerdrTestEnv();
  assertDigestContract(beadsMod.computeClientDigest, "computeClientDigest");
});

// ============================================================================
// 4. TeamClient OOM / fault containment & refreshUsage
// ============================================================================

test("TeamClient: OOM from resp.text during refreshHubSnapshot preserves etag/online, backs off, skips poll, and recovers on force", async () => {
  resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  try {
    const client = makeConfiguredClient();
    await seedSyncedClient(client, { etag: 'W/"rev-10"', rev: 10 });
    assert.equal(client.pollIntervalMs(), 15000);

    let mode = "oom";
    let fetchCalls = 0;
    const seenIfNoneMatch = [];
    const sleepSpy = makeSleepSpy();

    globalThis.fetch = async (_url, init = {}) => {
      fetchCalls += 1;
      seenIfNoneMatch.push(init.headers?.["If-None-Match"]);
      if (mode === "oom") {
        return {
          ok: true,
          status: 200,
          headers: new Map([["etag", 'W/"rev-11"']]),
          async text() {
            throw new Error("out of memory");
          },
        };
      }
      return {
        ok: false,
        status: 304,
        headers: new Map([["etag", 'W/"rev-10"']]),
        async text() {
          return "";
        },
      };
    };

    // Strike 1: OOM from resp.text()
    await client.refreshHubSnapshot({ force: true, sleep: sleepSpy.sleep });
    assert.equal(fetchCalls, 1, "OOM must make exactly 1 fetch call with no retry");
    assert.equal(client.hubEtag, 'W/"rev-10"', "OOM must preserve hubEtag");
    assert.equal(client.state.hubOnline, true, "OOM must preserve hubOnline === true");
    assert.equal(client._hubFailStreak, 0, "OOM must not increment _hubFailStreak");
    assert.equal(typeof client.state.localError, "string");
    assert.ok(client.state.localError.length > 0, "OOM must set non-empty client.state.localError");
    assert.match(client.state.localError, /memory|error/i);
    assert.ok(client.pollIntervalMs() >= 30000, `expected pollIntervalMs >= 30000, got ${client.pollIntervalMs()}`);

    // Non-forced refresh while in backoff skips calling fetch
    await client.refreshHubSnapshot({ sleep: sleepSpy.sleep });
    assert.equal(fetchCalls, 1, "non-forced refreshHubSnapshot during local error backoff must skip fetch");

    // Strike 2: forced OOM still must not trip offline debounce and escalates backoff
    await client.refreshHubSnapshot({ force: true, sleep: sleepSpy.sleep });
    assert.equal(fetchCalls, 2, "second OOM must make exactly 1 fetch call with no retry");
    assert.equal(client.hubEtag, 'W/"rev-10"', "repeated OOM must preserve hubEtag");
    assert.equal(client.state.hubOnline, true, "repeated OOM must never flip hubOnline offline");
    assert.equal(client._hubFailStreak, 0, "repeated OOM must not increment _hubFailStreak");
    assert.ok(client.pollIntervalMs() >= 60000, `expected escalated pollIntervalMs >= 60000, got ${client.pollIntervalMs()}`);

    // Recovery invariant: forced refresh with healthy response clears localError and resets backoff
    mode = "304";
    await client.refreshHubSnapshot({ force: true, sleep: sleepSpy.sleep });
    assert.equal(fetchCalls, 3);
    assert.equal(seenIfNoneMatch[2], 'W/"rev-10"', "recovery must send preserved If-None-Match");
    assert.equal(client.state.localError, "", "healthy forced refresh must clear localError");
    assert.equal(client.state.hubOnline, true);
    assert.equal(client.pollIntervalMs(), 15000, "healthy forced refresh must reset backoff");
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("TeamClient: OOM from JSON.parse during refreshHubSnapshot preserves hubEtag and hubOnline with no retry", async () => {
  resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  const origParse = JSON.parse;
  try {
    const client = makeConfiguredClient();
    await seedSyncedClient(client, { etag: 'W/"rev-10"', rev: 10 });

    let fetchCalls = 0;
    const sleepSpy = makeSleepSpy();
    globalThis.fetch = async () => {
      fetchCalls += 1;
      return {
        ok: true,
        status: 200,
        headers: new Map([["etag", 'W/"rev-11"']]),
        async text() {
          return '{"revision":11}';
        },
      };
    };
    JSON.parse = () => {
      throw Object.assign(new Error("out of memory"), { name: "InternalError" });
    };

    await client.refreshHubSnapshot({ force: true, sleep: sleepSpy.sleep });
    assert.equal(fetchCalls, 1, "JSON.parse OOM must make exactly 1 fetch call");
    assert.equal(client.hubEtag, 'W/"rev-10"', "JSON.parse OOM must preserve hubEtag");
    assert.equal(client.state.hubOnline, true, "JSON.parse OOM must preserve hubOnline === true");
    assert.equal(client._hubFailStreak, 0, "JSON.parse OOM must not increment _hubFailStreak");
    assert.ok(typeof client.state.localError === "string" && client.state.localError.length > 0);
    assert.match(client.state.localError, /memory|error/i);
    assert.ok(client.pollIntervalMs() >= 30000, `expected pollIntervalMs >= 30000, got ${client.pollIntervalMs()}`);

    await client.refreshHubSnapshot({ force: true, sleep: sleepSpy.sleep });
    assert.equal(fetchCalls, 2, "second JSON.parse OOM must make exactly 1 fetch call");
    assert.equal(client.hubEtag, 'W/"rev-10"', "repeated JSON.parse OOM must preserve hubEtag");
    assert.equal(client.state.hubOnline, true, "repeated JSON.parse OOM must never flip hubOnline offline");
    assert.equal(client._hubFailStreak, 0, "repeated JSON.parse OOM must not increment _hubFailStreak");
    assert.ok(client.pollIntervalMs() >= 60000, `expected escalated pollIntervalMs >= 60000, got ${client.pollIntervalMs()}`);
  } finally {
    JSON.parse = origParse;
    globalThis.fetch = origFetch;
  }
});

test("TeamClient: malformed HTTP 200 JSON during refreshHubSnapshot preserves hubEtag and hubOnline without retrying", async () => {
  resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  try {
    const client = makeConfiguredClient();
    await seedSyncedClient(client, { etag: 'W/"rev-10"', rev: 10 });

    let fetchCalls = 0;
    const sleepSpy = makeSleepSpy();
    globalThis.fetch = async () => {
      fetchCalls += 1;
      return {
        ok: true,
        status: 200,
        headers: new Map([["etag", 'W/"rev-11"']]),
        async text() {
          return "{broken";
        },
      };
    };

    await client.refreshHubSnapshot({ force: true, sleep: sleepSpy.sleep });
    assert.equal(fetchCalls, 1, "malformed HTTP 200 JSON must not retry");
    assert.equal(client.hubEtag, 'W/"rev-10"', "malformed JSON must preserve hubEtag");
    assert.equal(client.state.hubOnline, true, "malformed JSON must preserve hubOnline === true");
    assert.equal(client._hubFailStreak, 0, "malformed JSON must not increment _hubFailStreak");
    assert.ok(typeof client.state.localError === "string" && client.state.localError.length > 0);
    assert.ok(client.pollIntervalMs() >= 30000, `expected pollIntervalMs >= 30000, got ${client.pollIntervalMs()}`);

    await client.refreshHubSnapshot({ force: true, sleep: sleepSpy.sleep });
    assert.equal(fetchCalls, 2, "second malformed HTTP 200 JSON must not retry");
    assert.equal(client.hubEtag, 'W/"rev-10"', "repeated malformed JSON must preserve hubEtag");
    assert.equal(client.state.hubOnline, true, "repeated malformed JSON must never flip hubOnline offline");
    assert.equal(client._hubFailStreak, 0, "repeated malformed JSON must not increment _hubFailStreak");
    assert.ok(client.pollIntervalMs() >= 60000, `expected escalated pollIntervalMs >= 60000, got ${client.pollIntervalMs()}`);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("TeamClient: transient HTTP 500 flips hubOnline offline after 2 failures while preserving hubEtag for recovery", async () => {
  resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  try {
    const client = makeConfiguredClient();
    await seedSyncedClient(client, { etag: 'W/"rev-10"', rev: 10 });

    let mode = "500";
    const seenIfNoneMatch = [];
    globalThis.fetch = async (_url, init = {}) => {
      seenIfNoneMatch.push(init.headers?.["If-None-Match"]);
      if (mode === "500") {
        return {
          ok: false,
          status: 500,
          headers: new Map(),
          async text() {
            return JSON.stringify({ detail: "upstream boom" });
          },
        };
      }
      return {
        ok: false,
        status: 304,
        headers: new Map([["etag", 'W/"rev-10"']]),
        async text() {
          return "";
        },
      };
    };

    await client.refreshHubSnapshot({ force: true });
    assert.equal(client.state.hubOnline, true, "strike 1 HTTP 500 stays online");
    assert.equal(client.hubEtag, 'W/"rev-10"');

    await client.refreshHubSnapshot({ force: true });
    assert.equal(client.state.hubOnline, false, "strike 2 HTTP 500 flips hubOnline offline");
    assert.equal(client.hubEtag, 'W/"rev-10"', "offline transition must still preserve hubEtag");

    mode = "304";
    seenIfNoneMatch.length = 0;
    await client.refreshHubSnapshot({ force: true });
    assert.equal(seenIfNoneMatch[0], 'W/"rev-10"', "recovery after offline must send preserved If-None-Match");
    assert.equal(client.state.hubOnline, true);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("TeamClient: refreshAll contains snapshot OOM, skips non-forced poll in backoff, and recovers on force", async () => {
  resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  try {
    const client = makeConfiguredClient();
    client.identityLoadedAt = Date.now();
    client.state.identityStatus = "ready";
    client.state.identityContext = makeBaseIdentityCtx("dev-box-01");

    let snapMode = "ok";
    let snapCalls = 0;
    const seenIfNoneMatch = [];
    const sleepSpy = makeSleepSpy();

    globalThis.fetch = async (url, init = {}) => {
      const u = String(url);
      if (u.includes("/snapshot")) {
        snapCalls += 1;
        seenIfNoneMatch.push(init.headers?.["If-None-Match"]);
        if (snapMode === "oom") {
          return {
            ok: true,
            status: 200,
            headers: new Map([["etag", 'W/"rev-11"']]),
            async text() {
              throw new Error("out of memory");
            },
          };
        }
        if (snapMode === "304") {
          return {
            ok: false,
            status: 304,
            headers: new Map([["etag", 'W/"rev-10"']]),
            async text() {
              return "";
            },
          };
        }
        return {
          ok: true,
          status: 200,
          headers: new Map([["etag", 'W/"rev-10"']]),
          async text() {
            return JSON.stringify(makeHealthySnapshot(10));
          },
        };
      }
      if (u.includes("/v0/beads/context")) {
        return { ok: true, status: 200, async text() { return JSON.stringify({ backend: "dolt" }); } };
      }
      return { ok: true, status: 200, async text() { return JSON.stringify({ items: [], has_more: false }); } };
    };

    await client.refreshAll(true, { sleep: sleepSpy.sleep });
    assert.equal(client.hubEtag, 'W/"rev-10"');
    assert.equal(client.state.hubOnline, true);
    assert.equal(client.state.bdOnline, true);

    snapMode = "oom";
    snapCalls = 0;
    await client.refreshAll(true, { sleep: sleepSpy.sleep });
    assert.equal(snapCalls, 1, "refreshAll snapshot OOM must make exactly 1 fetch call");
    assert.equal(client.hubEtag, 'W/"rev-10"', "refreshAll snapshot OOM must preserve hubEtag");
    assert.equal(client.state.hubOnline, true, "refreshAll snapshot OOM must keep hubOnline === true");
    assert.equal(client._hubFailStreak, 0, "refreshAll snapshot OOM must not increment _hubFailStreak");
    assert.ok(typeof client.state.localError === "string" && client.state.localError.length > 0);
    assert.match(client.state.localError, /memory|error/i);
    assert.ok(client.pollIntervalMs() >= 30000, `expected pollIntervalMs >= 30000, got ${client.pollIntervalMs()}`);

    // Clear lastFetchAt so skip proves local-error backoff, not the 1s refreshAll throttle
    client.lastFetchAt = 0;
    await client.refreshAll(false, { sleep: sleepSpy.sleep });
    assert.equal(snapCalls, 1, "non-forced refreshAll during local error backoff must skip snapshot fetch");

    // Second forced OOM strike still must not trip offline debounce
    await client.refreshAll(true, { sleep: sleepSpy.sleep });
    assert.equal(snapCalls, 2, "second refreshAll snapshot OOM must make exactly 1 fetch call");
    assert.equal(client.hubEtag, 'W/"rev-10"');
    assert.equal(client.state.hubOnline, true);
    assert.equal(client._hubFailStreak, 0);
    assert.ok(client.pollIntervalMs() >= 60000, `expected escalated pollIntervalMs >= 60000, got ${client.pollIntervalMs()}`);

    snapMode = "304";
    seenIfNoneMatch.length = 0;
    await client.refreshAll(true, { sleep: sleepSpy.sleep });
    assert.equal(seenIfNoneMatch[0], 'W/"rev-10"', "refreshAll recovery must send preserved If-None-Match");
    assert.equal(client.state.localError, "", "healthy forced refreshAll must clear localError");
    assert.equal(client.state.hubOnline, true);
    assert.equal(client.pollIntervalMs(), 15000, "healthy forced refreshAll must reset backoff");
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("TeamClient: refreshUsage gates on usage feature and hubOnline, filters prototype keys, handles 304, and contains OOM", async () => {
  resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  try {
    const client = makeConfiguredClient({ features: ["snapshot", "events"] });
    assert.equal(typeof client.refreshUsage, "function", "TeamClient must define refreshUsage()");

    let fetchCalls = 0;
    const requests = [];
    let mode = "200";
    globalThis.fetch = async (url, init = {}) => {
      fetchCalls += 1;
      requests.push({ url: String(url), method: init.method, headers: { ...(init.headers || {}) } });
      if (mode === "oom") {
        return {
          ok: true,
          status: 200,
          headers: new Map([["etag", 'W/"usage-2"']]),
          async text() {
            throw new Error("out of memory");
          },
        };
      }
      if (mode === "304") {
        return {
          ok: false,
          status: 304,
          headers: new Map([["etag", 'W/"usage-1"']]),
          async text() {
            return "";
          },
        };
      }
      return {
        ok: true,
        status: 200,
        headers: new Map([["etag", 'W/"usage-1"']]),
        async text() {
          return '{"version":1,"items":{"core:A-local/t1":{"context_pct":42.5,"compactions":1},"__proto__":{"polluted":true},"constructor":{"polluted":true},"prototype":{"polluted":true}},"hub_machine":"core:A-local"}';
        },
      };
    };

    // Without "usage" feature: skips fetch
    await client.refreshUsage();
    assert.equal(fetchCalls, 0, "refreshUsage must skip when usage feature is absent");

    // Enable feature, but hubOnline === false: skips fetch
    client.state.hubFeatures = ["snapshot", "usage"];
    client.hubEtag = 'W/"rev-10"';
    client.state.hubOnline = false;
    await client.refreshUsage();
    assert.equal(fetchCalls, 0, "refreshUsage must skip when hubOnline is false");

    // Healthy 200 hydration with prototype-pollution filtering
    client.state.hubOnline = true;
    const seqBefore200 = client._stateSyncSeq;
    const res1 = await client.refreshUsage();
    assert.equal(fetchCalls, 1);
    assert.equal(requests[0].method, "GET");
    assert.match(requests[0].url, /\/usage$/);
    assert.equal(requests[0].headers.Authorization, "Bearer hub-tok");
    assert.equal(res1.changed, true);
    assert.ok(client._stateSyncSeq > seqBefore200, "refreshUsage 200 change must increment _stateSyncSeq");
    assert.equal(client.usageEtag, 'W/"usage-1"');
    assert.deepEqual(client.state.terminalUsage["core:A-local/t1"], { context_pct: 42.5, compactions: 1 });
    assert.equal(({}).polluted, undefined);
    assert.equal(Object.prototype.hasOwnProperty.call(client.state.terminalUsage, "__proto__"), false);
    assert.equal(Object.prototype.hasOwnProperty.call(client.state.terminalUsage, "constructor"), false);
    assert.equal(Object.prototype.hasOwnProperty.call(client.state.terminalUsage, "prototype"), false);

    // Subsequent call sends If-None-Match and handles 304
    mode = "304";
    const seqAfter200 = client._stateSyncSeq;
    const res2 = await client.refreshUsage();
    assert.equal(fetchCalls, 2);
    assert.equal(requests[1].headers["If-None-Match"], 'W/"usage-1"');
    assert.equal(res2.changed, false);
    assert.equal(client._stateSyncSeq, seqAfter200, "refreshUsage 304 must leave _stateSyncSeq unchanged");
    assert.equal(client.usageEtag, 'W/"usage-1"');
    assert.deepEqual(client.state.terminalUsage["core:A-local/t1"], { context_pct: 42.5, compactions: 1 });

    // OOM during refreshUsage does NOT flip hubOnline offline or wipe hubEtag
    mode = "oom";
    await client.refreshUsage();
    assert.equal(fetchCalls, 3, "OOM during refreshUsage must make only 1 fetch call");
    assert.equal(client.state.hubOnline, true, "OOM during refreshUsage must not flip hubOnline offline");
    assert.equal(client.hubEtag, 'W/"rev-10"', "OOM during refreshUsage must not wipe hubEtag");
    assert.equal(client.usageEtag, 'W/"usage-1"', "OOM during refreshUsage must preserve usageEtag");
    assert.ok(typeof client.state.localError === "string" && client.state.localError.length > 0, "OOM during refreshUsage must set non-empty client.state.localError");
    assert.ok(client.pollIntervalMs() >= 30000, `expected pollIntervalMs >= 30000 after refreshUsage OOM, got ${client.pollIntervalMs()}`);
    assert.deepEqual(client.state.terminalUsage["core:A-local/t1"], { context_pct: 42.5, compactions: 1 });
  } finally {
    globalThis.fetch = origFetch;
  }
});
