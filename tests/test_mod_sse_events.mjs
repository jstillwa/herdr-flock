import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import { resetHerdrTestEnv } from "./_herdr_loader.mjs";

const sseMod = await import("../herdr/mods/team/sse_client.js");
const clientMod = await import("../herdr/mods/team/client.js");
const refreshMod = await import("../herdr/mods/team/client_refresh.js");
const constantsMod = await import("../herdr/mods/team/constants.js");
const mainMod = await import("../herdr/mods/team/main.js");

const TeamMod = mainMod.default;
const { SHARED_KEYS } = constantsMod;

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
  const hex = str.length.toString(16);
  return `${hex}\r\n${str}\r\n`;
}

function makeMockSocket(chunks) {
  const queue = chunks.map((c) => (typeof c === "string" ? encodeAscii(c) : c));
  const writes = [];
  let waitResolve = null;
  let closed = false;
  return {
    writes,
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
    async write(data) {
      writes.push(String(data));
    },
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

test("sse_client: parses split chunked HTTP/1.1 SSE frames, keepalives, headers, and handles 404/https/abort", async () => {
  const env = resetHerdrTestEnv();

  // 1. https:// returns unsupported without dialing
  let dialed = 0;
  const httpsRes = await sseMod.subscribeRevisionEvents({
    url: "https://hub.example.test/events",
    connectFn: async () => {
      dialed += 1;
      return makeMockSocket([]);
    },
  });
  assert.equal(httpsRes.reason, "unsupported");
  assert.equal(dialed, 0);

  // 2. 404 returns not_found cleanly
  const sock404 = makeMockSocket(["HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n"]);
  const res404 = await sseMod.subscribeRevisionEvents({
    url: "http://127.0.0.1:8421/events",
    token: "tok-1",
    connectFn: async () => sock404,
  });
  assert.equal(res404.reason, "not_found");
  assert.equal(res404.status, 404);
  assert.equal(sock404.closed, true);

  // 3. Chunked stream split across arbitrary boundaries + keepalive + Last-Event-ID
  const frame1 = encodeChunked('id: 10\ndata: {"revision": 10}\n\n');
  const frame2 = encodeChunked(': keepalive\n\nid: 11\ndata: {"revision": 11}\n\n');
  const endChunk = "0\r\n\r\n";
  const headers = "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n";
  const combined = headers + frame1 + frame2 + endChunk;
  const splitParts = [
    combined.slice(0, 25),
    combined.slice(25, 92),
    combined.slice(92, 130),
    combined.slice(130),
  ];
  const sockOk = makeMockSocket(splitParts);
  const revs = [];
  let opened = 0;
  const okRes = await sseMod.subscribeRevisionEvents({
    url: "http://127.0.0.1:8421/events",
    token: "secret-tok",
    lastRevision: 9,
    sleep: (ms) => env.createCx().sleep(ms),
    onOpen: () => {
      opened += 1;
    },
    onRevision: (rev) => revs.push(rev),
    connectFn: async (host, port) => {
      assert.equal(host, "127.0.0.1");
      assert.equal(port, 8421);
      return sockOk;
    },
  });
  assert.equal(okRes.reason, "eof");
  assert.equal(opened, 1);
  assert.deepEqual(revs, [10, 11]);
  assert.match(sockOk.writes[0], /^GET \/events HTTP\/1\.1\r\n/);
  assert.match(sockOk.writes[0], /Authorization: Bearer secret-tok\r\n/);
  assert.match(sockOk.writes[0], /Last-Event-ID: 9\r\n/);

  // 4. checking() mode short-circuits
  env.checking = true;
  const checkRes = await sseMod.subscribeRevisionEvents({
    url: "http://127.0.0.1:8421/events",
  });
  assert.equal(checkRes.reason, "checking");
});

test("TeamClient: SSE revision bump refetches only /snapshot, slows polling from 15s to 60s, and handles 404/reconnect", async () => {
  const env = resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  try {
    const client = new clientMod.TeamClient();
    client.configLoaded = true;
    client.hubToken = "hub-tok";
    client.bdToken = "bd-tok";

    let hubRev = 100;
    let snapshotCalls = 0;
    let bdCalls = 0;
    globalThis.fetch = async (url) => {
      const u = String(url);
      if (u.includes("/snapshot")) {
        snapshotCalls += 1;
        return {
          ok: true,
          status: 200,
          headers: new Map([["etag", `"rev-${hubRev}"`]]),
          async text() {
            return JSON.stringify({
              revision: hubRev,
              api_version: 1,
              features: ["snapshot", "events"],
              runs: [{ id: `r-${hubRev}`, status: "running", agent: "coder", machine: "core:m1" }],
              messages: [],
              questions: [],
              automations: [],
              automation_runs: [],
              notes: [],
              teams: [],
              agents: [{ slug: "coder", name: "Coder" }],
              agent_state: [],
              settings: { max_concurrent_runs: 8 },
            });
          },
        };
      }
      bdCalls += 1;
      if (u.includes("/v0/beads/context")) {
        return { ok: true, status: 200, async text() { return JSON.stringify({ backend: "dolt" }); } };
      }
      return { ok: true, status: 200, async text() { return JSON.stringify({ items: [] }); } };
    };

    // Fallback poll interval before SSE connects is 15 s
    assert.equal(refreshMod.POLL_INTERVAL_FALLBACK_MS, 15000);
    assert.equal(refreshMod.POLL_INTERVAL_SSE_MS, 60000);
    assert.equal(client.pollIntervalMs(), 15000);

    await client.refreshAll(true);
    assert.equal(client.hubRevision, 100);
    assert.equal(snapshotCalls, 1);
    const bdCallsAfterInitial = bdCalls;

    const sseSock = makeMockSocket([
      "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n" +
        encodeChunked('id: 100\ndata: {"revision": 100}\n\n'),
    ]);
    env.netConnectImpl = async () => sseSock;

    let changeCount = 0;
    const cx = env.createCx();
    client.startEventStream(cx, {
      sleep: () => new Promise(() => {}),
      onChange: () => {
        changeCount += 1;
      },
    });
    await flushTick();
    await flushTick();

    // Connected: polling slows from 15s to 60s; same revision (100) did NOT refetch /snapshot
    assert.equal(client.sseConnected, true);
    assert.equal(client.pollIntervalMs(), 60000);
    assert.equal(snapshotCalls, 1);
    assert.equal(client.isPollDue(client.lastFullRefreshCompletedAt + 20000), false);
    assert.equal(client.isPollDue(client.lastFullRefreshCompletedAt + 59000), false);
    assert.equal(client.isPollDue(client.lastFullRefreshCompletedAt + 60000), true);

    // Push bumped revision 101 -> refetches /snapshot ONLY (no bd calls!) and invokes onChange
    hubRev = 101;
    sseSock.push(encodeChunked('id: 101\ndata: {"revision": 101}\n\n'));
    await flushTick();
    await flushTick();
    await flushTick();
    assert.equal(snapshotCalls, 2);
    assert.equal(bdCalls, bdCallsAfterInitial, "SSE bump must refetch /snapshot only, not bd serve");
    assert.equal(client.hubRevision, 101);
    assert.equal(client.hubEtag, '"rev-101"');
    assert.equal(client.state.runs[0].id, "r-101");
    assert.equal(changeCount, 1);

    // Stream drops -> sseConnected=false, polling reverts to 15s, reconnect timer scheduled
    sseSock.end();
    await env.flushSpawns();
    assert.equal(client.sseConnected, false);
    assert.equal(client.pollIntervalMs(), 15000);
    assert.equal(client.isPollDue(client.lastFullRefreshCompletedAt + 16000), true);
    assert.ok(client.sseReconnectTimer, "disconnect should schedule SSE reconnect timer");

    // Reconnect hits 404 on old hub -> sseUnsupported=true, hubOnline stays true, no further timer
    const sock404 = makeMockSocket(["HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n"]);
    env.netConnectImpl = async () => sock404;
    env.runAfterTimers(10000);
    await env.flushSpawns();
    assert.equal(client.sseUnsupported, true);
    assert.equal(client.sseConnected, false);
    assert.equal(client.state.hubOnline, true, "404 on /events must NOT flip hubOnline = false");
    assert.equal(client.sseReconnectTimer, null);

    client.stopEventStream();
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("TeamMod: sidebar/panel single-owner timers honor 15s->60s poll gate and close() stops SSE", async () => {
  let stopped = false;
  const pendingRejects = [];
  const env = resetHerdrTestEnv({
    props: { role: "sidebar" },
    nextCommandImpl: () => {
      if (stopped) return Promise.reject(new Error("stop"));
      return new Promise((_resolve, reject) => {
        pendingRejects.push(reject);
      });
    },
  });
  const stopCommands = () => {
    stopped = true;
    while (pendingRejects.length > 0) {
      const rej = pendingRejects.shift();
      rej(new Error("stop"));
    }
  };

  try {
    env.timers.length = 0;
    const prevChecking = env.checking;
    env.checking = true;
    const bootstrap = new TeamMod();
    bootstrap.init(env.props, env.createCx());
    env.checking = prevChecking;

    const sharedClient = bootstrap.client;
    sharedClient.configLoaded = true;
    sharedClient.hubToken = "tok";
    sharedClient.state.hasSynced = true;
    sharedClient.sseConnected = true;
    sharedClient.lastFetchAt = Date.now();
    sharedClient.lastFullRefreshCompletedAt = sharedClient.lastFetchAt;
    let refreshAllCalls = 0;
    sharedClient.refreshAll = async () => {
      refreshAllCalls += 1;
      return { changed: false, state: sharedClient.snapshot() };
    };

    const sidebar = new TeamMod();
    sidebar.maybeDrainLocalQueue = () => {};
    sidebar.maybeAutoReconcileLocal = () => {};
    sidebar.maybeProbeRecentLaunches = () => {};
    sidebar.init(env.props, env.createCx());

    env.props = { role: "panel" };
    const panel = new TeamMod();
    panel.init(env.props, env.createCx());

    env.props = { role: "room-header" };
    const roomHeader = new TeamMod();
    roomHeader.init(env.props, env.createCx());
    await flushTick();

    const everyTimers = env.timers.filter((t) => t.type === "every");
    assert.deepEqual(
      everyTimers.map((t) => t.ms),
      [5000, 10000],
      "yd8.10 single-owner layout registers only sidebar (5s) and panel overview (10s) timers",
    );

    // Fire sidebar 5s timer while SSE is connected and < 60s elapsed -> skipped!
    refreshAllCalls = 0;
    everyTimers[0].fn(env.createCx());
    await flushTick();
    assert.equal(refreshAllCalls, 0, "sidebar poll must be skipped within 60s while SSE is connected");

    // Disconnecting SSE falls back to 15s poll interval
    sidebar.client.sseConnected = false;
    sidebar.client.lastFetchAt = Date.now() - 16000;
    sidebar.client.lastFullRefreshCompletedAt = sidebar.client.lastFetchAt;
    everyTimers[0].fn(env.createCx());
    await flushTick();
    assert.equal(refreshAllCalls, 1, "after SSE drops and 15s elapses, fallback polling fires");

    // verify close() aborts active SSE signal and cancels mount timer tasks
    let closedCalled = false;
    sidebar.client._sseSignal = {
      aborted: false,
      closeSocket: () => {
        closedCalled = true;
      },
    };
    await sidebar.close();
    await panel.close();
    await roomHeader.close();
    assert.equal(closedCalled, true);
    assert.equal(sidebar.client._sseStopped, true);
    assert.equal(everyTimers[0].canceled, true);
    assert.equal(everyTimers[1].canceled, true);

    void SHARED_KEYS;
  } finally {
    stopCommands();
    await env.flushSpawns({ allowRejections: true });
  }
});

test("TeamMod + TeamClient: overlapping sidebar close() during layout switch does not kill new sidebar SSE, and overdue reconnect timer self-heals", async () => {
  let stopped = false;
  const pendingRejects = [];
  const env = resetHerdrTestEnv({
    props: { role: "sidebar" },
    nextCommandImpl: () => {
      if (stopped) return Promise.reject(new Error("stop"));
      return new Promise((_resolve, reject) => {
        pendingRejects.push(reject);
      });
    },
  });
  const stopCommands = () => {
    stopped = true;
    while (pendingRejects.length > 0) {
      pendingRejects.shift()(new Error("stop"));
    }
  };

  try {
    const oldSidebar = new TeamMod();
    oldSidebar.maybeDrainLocalQueue = () => {};
    oldSidebar.maybeAutoReconcileLocal = () => {};
    oldSidebar.maybeProbeRecentLaunches = () => {};
    oldSidebar.init({ role: "sidebar" }, env.createCx());

    const sharedClient = oldSidebar.client;
    sharedClient.configLoaded = true;
    sharedClient.hubToken = "tok";
    sharedClient.state.hubFeatures = ["events"];
    sharedClient.state.hasSynced = true;
    sharedClient.refreshAll = async () => ({ changed: false, state: sharedClient.snapshot() });

    // Mount replacement sidebar BEFORE old sidebar's async close() runs (layout switch overlap)
    const newSidebar = new TeamMod();
    newSidebar.maybeDrainLocalQueue = () => {};
    newSidebar.maybeAutoReconcileLocal = () => {};
    newSidebar.maybeProbeRecentLaunches = () => {};
    newSidebar.init({ role: "sidebar" }, env.createCx());

    let oldSignalAborted = false;
    sharedClient._sseSignal = {
      aborted: false,
      closeSocket: () => {
        oldSignalAborted = true;
      },
    };

    await oldSidebar.close();
    assert.equal(sharedClient._sseStopped, false, "old sidebar close() must not stop SSE owned by the newer sidebar");
    assert.equal(oldSignalAborted, false, "old sidebar close() must not close the active sidebar SSE socket");
    assert.equal(sharedClient._activeSidebar, newSidebar);

    // Simulate a dropped/orphaned sseReconnectTimer whose dueAt passed >5s ago
    let staleTimerCanceled = false;
    sharedClient._sseSignal = null;
    sharedClient.sseInFlight = null;
    sharedClient.sseReconnectTimer = {
      canceled: false,
      cancel: () => {
        staleTimerCanceled = true;
      },
    };
    sharedClient._sseReconnectDueAt = Date.now() - 10000;

    let startedWithCx = false;
    const origStart = sharedClient.startEventStream.bind(sharedClient);
    sharedClient.startEventStream = (_cx, _opts) => {
      startedWithCx = true;
      return null;
    };
    sharedClient.ensureEventStream(env.createCx());
    assert.equal(staleTimerCanceled, true, "overdue sseReconnectTimer must be canceled");
    assert.equal(sharedClient.sseReconnectTimer, null);
    assert.equal(startedWithCx, true, "ensureEventStream must immediately restart SSE when reconnect timer was dropped");
    sharedClient.startEventStream = origStart;

    // Closing the active sidebar tears down SSE cleanly
    await newSidebar.close();
    assert.equal(sharedClient._sseStopped, true);
    assert.equal(sharedClient._activeSidebar, null);
  } finally {
    stopCommands();
    await env.flushSpawns({ allowRejections: true });
  }
});

test("subscribeRevisionEvents closes late-resolving dial() socket after connect timeout (C-202)", async () => {
  resetHerdrTestEnv();
  let resolveDial = null;
  let closeCalls = 0;
  const lateSocket = {
    close() {
      closeCalls += 1;
    },
    write: async () => {},
    read: async () => null,
  };
  await assert.rejects(
    () =>
      sseMod.subscribeRevisionEvents({
        url: "http://127.0.0.1:8421/events",
        token: "tok",
        connectTimeoutMs: 10,
        sleep: () => Promise.resolve(),
        connectFn: () => new Promise((resolve) => { resolveDial = resolve; }),
      }),
    /timed out/,
  );
  assert.equal(closeCalls, 0);
  resolveDial(lateSocket);
  await flushTick();
  await flushTick();
  assert.equal(closeCalls, 1, "late-resolving dial socket must be closed exactly once");
});
