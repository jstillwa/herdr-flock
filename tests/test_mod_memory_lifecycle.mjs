// TDD RED tests for Phase 3 (INV-C1) bounded caches, loop lifecycle, and TeamMod.close cleanup.

import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  clientMod,
  TeamMod,
  makeBaseState,
  createView,
} from "./_mod_test_helpers.mjs";

const beadsMod = await import("../herdr/mods/team/client_beads.js");
const fleetMod = await import("../herdr/mods/team/views/helpers/fleet_indexes.js");
const fleetSigMod = await import("../herdr/mods/team/views/helpers/fleet_indexes_sig.js");
const timelineMod = await import("../herdr/mods/team/views/timeline/index.js");
const shellsDataMod = await import("../herdr/mods/team/views/shells/data.js");
const windowLabelsMod = await import("../herdr/mods/team/views/helpers/window_labels.js");

function makeJsonResp(payload, status = 200, headers = {}) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: {
      get: (k) => headers[String(k).toLowerCase()] ?? null,
    },
    async text() {
      return JSON.stringify(payload);
    },
  };
}

function makeClient() {
  const client = new clientMod.TeamClient();
  client.configLoaded = true;
  client.bdToken = "bd-tok";
  client.hubToken = "hub-tok";
  return client;
}

function flushTick() {
  return new Promise((resolve) => setImmediate(resolve));
}

function makeStoppableEnv(props = { role: "sidebar" }) {
  let stopped = false;
  const pendingRejects = [];
  const env = resetHerdrTestEnv({
    props,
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
  return { env, stopCommands };
}

test("client_beads: caps closed beads to MAX_CLOSED_BEADS (200) newest-first and keeps hasClosedSnapshot true", async () => {
  resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  try {
    const client = makeClient();
    const baseMs = Date.parse("2026-01-01T00:00:00Z");
    const page1Ordered = Array.from({ length: 450 }, (_, i) => ({
      id: `c-${String(i).padStart(3, "0")}`,
      title: `Closed ${i}`,
      status: "closed",
      labels: [],
      updated_at: new Date(baseMs + i * 3600_000).toISOString(),
    }));
    // Deterministic permutation so newest 200 are neither strictly head nor strictly tail.
    const page1Shuffled = page1Ordered.map((_, idx) => page1Ordered[(idx * 73) % 450]);
    const expectedNewest200 = page1Ordered.slice(250).map((b) => b.id).sort();
    const page2Older = Array.from({ length: 50 }, (_, i) => ({
      id: `old-${String(i).padStart(3, "0")}`,
      title: `Older ${i}`,
      status: "closed",
      labels: [],
      updated_at: new Date(baseMs - (i + 1) * 3600_000).toISOString(),
    }));

    let closedCalls = 0;
    globalThis.fetch = async (url) => {
      const u = String(url);
      if (u.includes("/v0/beads/issues?") && u.includes("status=closed")) {
        closedCalls += 1;
        if (!u.includes("cursor=")) {
          return makeJsonResp({ items: page1Shuffled, has_more: true, next_cursor: "page-2" });
        }
        return makeJsonResp({ items: page2Older, has_more: false });
      }
      if (u.includes("/v0/beads/issues?")) {
        return makeJsonResp({
          items: [{ id: "open-1", title: "Open 1", status: "open", labels: [] }],
          has_more: false,
        });
      }
      return makeJsonResp({ items: [] });
    };

    const res1 = await beadsMod.fetchTieredBeads(client, { force: true });
    const commit1 = beadsMod.commitBeadFetchResult(client, res1);
    assert.equal(commit1.committed, true);
    assert.ok(closedCalls <= 1, `expected at most 1 closed-bead page fetch, got ${closedCalls}`);
    assert.equal(client._beadCache.closedById.size, 200);
    assert.deepEqual(
      Array.from(client._beadCache.closedById.keys()).sort(),
      expectedNewest200,
    );
    assert.equal(client._beadCache.hasClosedSnapshot, true);

    const closedBeadsInState = client.state.beads.filter((b) => b.status === "closed");
    assert.equal(closedBeadsInState.length, 200);

    // Subsequent steady-state poll must make 0 status=closed fetches.
    const callsBefore = closedCalls;
    const res2 = await beadsMod.fetchTieredBeads(client, { force: false });
    beadsMod.commitBeadFetchResult(client, res2);
    assert.equal(closedCalls - callsBefore, 0);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("TeamClient: caps _fullAgentStates at 32, guards _runBgLoop with generation token, clears _bgQueue on stopBgLoop, and clears transient caches", async () => {
  resetHerdrTestEnv();
  const client = makeClient();
  client.hubRequest = async (_method, path) => {
    const match = /^\/agent-state\/([^?]+)/.exec(String(path));
    const agent = match ? decodeURIComponent(match[1]) : "unknown";
    return { agent, project: "global", memory_md: `memory for ${agent}` };
  };

  for (let i = 0; i < 40; i += 1) {
    await client.getAgentState(`agent-${i}`);
  }
  assert.ok(
    client._fullAgentStates.size <= 32,
    `expected _fullAgentStates.size <= 32, got ${client._fullAgentStates.size}`,
  );
  assert.equal(client._fullAgentStates.has("global::agent-39"), true);

  // stopBgLoop() clears queued tasks.
  client.enqueueBgTask(() => {});
  client.enqueueBgTask(() => {});
  assert.equal(client._bgQueue.length, 2);
  client.stopBgLoop();
  assert.equal(client._bgQueue.length, 0);

  // Starting a new _runBgLoop() supersedes the older loop via _bgRunGen.
  const executedBy = [];
  const cx1 = { id: "cx1" };
  const cx2 = { id: "cx2" };
  const loop1 = client._runBgLoop(cx1);
  await flushTick();
  const wakeLoop1 = client._bgWake;
  const gen1 = client._bgRunGen;

  const loop2 = client._runBgLoop(cx2);
  await flushTick();
  const gen2 = client._bgRunGen;

  let taskDoneResolve = null;
  const taskDone = new Promise((resolve) => {
    taskDoneResolve = resolve;
  });
  client.enqueueBgTask(async (cx) => {
    executedBy.push(cx.id);
    taskDoneResolve();
  });
  if (typeof wakeLoop1 === "function") wakeLoop1();
  await taskDone;
  await flushTick();

  try {
    assert.equal(typeof gen1, "number", "expected numeric _bgRunGen on loop1");
    assert.equal(typeof gen2, "number", "expected numeric _bgRunGen on loop2");
    assert.notEqual(gen2, gen1, "starting a second _runBgLoop must advance _bgRunGen");
    assert.deepEqual(executedBy, ["cx2"]);
    assert.equal(client._hasBgLoop, true);
  } finally {
    client.stopBgLoop();
    if (typeof wakeLoop1 === "function") wakeLoop1();
    await Promise.race([Promise.allSettled([loop1, loop2]), flushTick()]);
  }

  // clearTransientCaches() clears all transient TeamClient caches.
  client._fleetIndexesCache = { key: "k", refs: {}, indexes: {} };
  client._staticFleetCache = { stateKey: "k", refs: {}, staticIndexes: {} };
  client._fullAgentStates = new Map([["global::a", { agent: "a" }]]);
  client._fullAgentProfiles = new Map([["a", { slug: "a" }]]);
  client._shellTailByAddr = { t1: { lines: ["hello"], fetchedAt: 1, seq: 1 } };
  client._windowLabelSync = {
    seq: 4,
    byTerminal: new Map([["t1", { titleLabel: "A" }]]),
    lastConflictKeyByTerminal: new Map([["t1", "k"]]),
    inFlight: false,
    inFlightStartedAt: 0,
  };
  client._overviewSummaries.itemsByAddr = { t1: { summary: "busy" } };
  client._overviewSummaries.rawItems = [{ address: "t1" }];
  client.lastDigest = "digest-123";

  assert.equal(typeof client.clearTransientCaches, "function");
  client.clearTransientCaches();
  assert.equal(client._fleetIndexesCache, null);
  assert.equal(client._staticFleetCache, null);
  assert.equal(client._fullAgentStates.size, 0);
  assert.equal(client._fullAgentProfiles.size, 0);
  assert.equal(Object.keys(client._shellTailByAddr || {}).length, 0);
  assert.ok(
    client._windowLabelSync === null ||
      (client._windowLabelSync.byTerminal.size === 0 &&
        client._windowLabelSync.lastConflictKeyByTerminal.size === 0),
    "expected _windowLabelSync to be null or empty",
  );
  assert.equal(Object.keys(client._overviewSummaries.itemsByAddr || {}).length, 0);
  assert.equal(client._overviewSummaries.rawItems.length, 0);
  assert.equal(client.lastDigest, "");
});

test("FleetIndexes & sig: caps _boardPartitionCache (<=4), _attentionItemsCache (<=2), and bounds rep.msg in termSig", () => {
  resetHerdrTestEnv();
  const beads = Array.from({ length: 8 }, (_, i) => ({
    id: `b-${i}`,
    title: `Task ${i}`,
    status: "open",
    project: `proj-${i}`,
    labels: [`project:proj-${i}`],
  }));
  const state = makeBaseState({ beads });
  const staticIdx = fleetMod.buildStaticFleetIndexes(state);
  const idx = fleetMod.buildFleetIndexes(state, [], [], null, { staticIndexes: staticIdx });

  for (let i = 0; i < 8; i += 1) {
    idx.getBoardPartition(`proj-${i}`, false);
  }
  assert.ok(
    staticIdx._boardPartitionCache.size <= 4,
    `expected _boardPartitionCache.size <= 4, got ${staticIdx._boardPartitionCache.size}`,
  );
  assert.equal(staticIdx._boardPartitionCache.has("proj-7\x000"), true);

  for (let i = 0; i < 6; i += 1) {
    idx.getAttentionItems(`proj-${i}`);
  }
  assert.ok(
    staticIdx._attentionItemsCache.size <= 2,
    `expected _attentionItemsCache.size <= 2, got ${staticIdx._attentionItemsCache.size}`,
  );

  const prefix = "A".repeat(49990);
  const term1 = {
    address: "t1",
    state: "live",
    status: "blocked",
    report: { state: "blocked", kind: "question", msg: prefix + "0123456789" },
    labels: { "team.agent": "coder" },
  };
  const term2 = {
    ...term1,
    report: { state: "blocked", kind: "question", msg: prefix + "9876543210" },
  };
  const sig1 = fleetSigMod.computeTerminalsSignature([], [term1], null, { spaces: [], panes: [] });
  const sig2 = fleetSigMod.computeTerminalsSignature([], [term2], null, { spaces: [], panes: [] });
  assert.ok(sig1.length < 1000, `expected termSig < 1000 chars, got ${sig1.length}`);
  assert.ok(sig2.length < 1000, `expected termSig < 1000 chars, got ${sig2.length}`);
  assert.notEqual(sig1, sig2, "termSig must still change when rep.msg changes");
});

test("View caches: timeline eventsByBead capped <= 16, shellTailStore capped <= 64 with pruning, window_labels prunes exited terminals", async () => {
  const env = resetHerdrTestEnv({
    props: { role: "panel" },
    machines: [{ name: null, layout: "ready" }],
    spaces: [
      {
        id: "s1",
        index: 1,
        name: "Live Space",
        named: true,
        folder: "/tmp/repo",
        machine: null,
        tabs: [{ id: "tab-1", index: 1, name: "1", named: false, active: true }],
      },
    ],
    agents: [
      { address: "t-live", space: "s1", space_name: "Live Space", tab: "tab-1", tab_index: 1, tab_name: "1", status: "idle" },
    ],
    terminals: [
      { address: "t-live", state: "live", name: "coder", labels: { "team.agent": "coder", "team.title": "Live Space" } },
      { address: "t-dead", state: "finished", name: "old", labels: { "team.agent": "coder", "team.title": "Dead" } },
      ...Array.from({ length: 71 }, (_, i) => ({
        address: `sh-${i}`,
        state: "live",
        program: { key: "zsh", shell: true },
      })),
    ],
    hcImpl: async () => ({ code: 0, stdout: "line 1\nline 2\n", stderr: "" }),
  });

  // 1. Timeline eventsByBead capped <= 16.
  const panel = createView("panel", {}, makeBaseState());
  panel.client.getRunEvents = async ({ beadId }) => [{ id: beadId, kind: "run.status" }];
  for (let i = 0; i < 22; i += 1) {
    timelineMod.scheduleLoadTimelineEvents(panel, env.createCx(), `bead-${i}`, true);
    await env.flushSpawns();
  }
  const tlKeys = Object.keys(panel.timeline.eventsByBead);
  assert.ok(tlKeys.length <= 16, `expected eventsByBead length <= 16, got ${tlKeys.length}`);
  assert.equal(Object.hasOwn(panel.timeline.eventsByBead, "bead-21"), true);

  // 2. Shell tail store prunes exited terminals (< 64 entries) and caps <= 64.
  const store = shellsDataMod.getShellTailStore(panel);
  store["t-dead"] = { loading: false, lines: ["stale"], fetchedAt: 1, seq: 1 };
  store["t-live"] = { loading: false, lines: ["live"], fetchedAt: 2, seq: 1 };
  assert.equal(typeof shellsDataMod.pruneShellTailStore, "function");
  shellsDataMod.pruneShellTailStore(store, new Set(["t-live"]));
  assert.equal(Object.hasOwn(store, "t-dead"), false, "expected exited terminal t-dead to be pruned with < 64 entries");
  assert.equal(Object.hasOwn(store, "t-live"), true, "expected live terminal t-live to be kept");

  store["t-dead"] = { loading: false, lines: ["stale"], fetchedAt: 1, seq: 1 };
  for (let i = 0; i < 71; i += 1) {
    shellsDataMod.scheduleLoadShellTail(
      panel,
      env.createCx(),
      { address: `sh-${i}`, peekAddress: `sh-${i}`, offline: false },
      { force: true },
    );
    await env.flushSpawns();
  }
  const shellKeys = Object.keys(store);
  assert.ok(shellKeys.length <= 64, `expected shellTailStore length <= 64, got ${shellKeys.length}`);
  assert.equal(Object.hasOwn(store, "t-dead"), false, "expected exited terminal t-dead to be pruned");
  assert.equal(Object.hasOwn(store, "sh-70"), true);

  // 3. window_labels prunes exited terminal addresses from byTerminal and lastConflictKeyByTerminal.
  const sbView = createView("sidebar", {}, makeBaseState());
  const syncState = windowLabelsMod.createWindowLabelSyncState();
  syncState.byTerminal.set("t-live", {
    titleLabel: "Live Space",
    herdrTargetId: "s1",
    herdrKind: "space",
    herdrName: "Live Space",
    herdrNamed: true,
    isOwner: true,
    pendingDir: "",
    pendingValue: "",
    pendingAt: 0,
    prePushTitle: "",
    prePushHerdr: "",
    lastDir: "",
    lastAttemptAt: 0,
    lastFailedAt: 0,
  });
  syncState.byTerminal.set("t-dead", { titleLabel: "Dead", herdrTargetId: "s9", herdrKind: "space", herdrName: "Dead", herdrNamed: true, isOwner: true });
  syncState.byTerminal.set("t-gone", { titleLabel: "Gone", herdrTargetId: "s8", herdrKind: "space", herdrName: "Gone", herdrNamed: true, isOwner: true });
  syncState.lastConflictKeyByTerminal.set("t-dead", "dead-conflict");
  syncState.lastConflictKeyByTerminal.set("t-gone", "gone-conflict");
  sbView.windowLabelSync = syncState;
  sbView.client._windowLabelSync = syncState;

  const cards = [
    {
      address: "t-live",
      canonicalAddress: "",
      labels: { "team.title": "Live Space" },
      herdrTarget: { id: "s1", kind: "space", name: "Live Space", named: true, machine: null },
      profile: null,
    },
  ];
  windowLabelsMod.maybeSyncWindowLabels(sbView, env.createCx(), cards, sbView.client.state, {
    connectedMachines: env.machines,
    allTerminals: env.terminals,
  });
  await env.flushSpawns();

  assert.equal(syncState.byTerminal.has("t-live"), true);
  assert.equal(syncState.byTerminal.has("t-dead"), false, "expected exited t-dead pruned from byTerminal");
  assert.equal(syncState.byTerminal.has("t-gone"), false, "expected missing t-gone pruned from byTerminal");
  assert.equal(syncState.lastConflictKeyByTerminal.has("t-dead"), false, "expected exited t-dead pruned from lastConflictKeyByTerminal");
  assert.equal(syncState.lastConflictKeyByTerminal.has("t-gone"), false, "expected missing t-gone pruned from lastConflictKeyByTerminal");
});

test("TeamMod.close: marks _closed, releases panel and active-sidebar transient caches, while preserving overlapping sidebar safety", async () => {
  const { env, stopCommands } = makeStoppableEnv({ role: "sidebar" });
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

    env.props = { role: "panel" };
    const panel = new TeamMod();
    panel.init({ role: "panel" }, env.createCx());
    panel.timeline.eventsByBead = { "b-1": [{ id: 1 }] };
    panel.timeline.expandedIds = new Set(["ev-1"]);
    panel.composerDraftsByAddr = { t1: "unsent draft" };

    await panel.close();
    assert.equal(panel._closed, true);
    assert.equal(Object.keys(panel.timeline.eventsByBead || {}).length, 0);
    assert.equal(panel.timeline.expandedIds.size, 0);
    assert.equal(Object.keys(panel.composerDraftsByAddr || {}).length, 0);

    // Mount replacement sidebar BEFORE oldSidebar.close() runs.
    env.props = { role: "sidebar" };
    const newSidebar = new TeamMod();
    newSidebar.maybeDrainLocalQueue = () => {};
    newSidebar.maybeAutoReconcileLocal = () => {};
    newSidebar.maybeProbeRecentLaunches = () => {};
    newSidebar.init({ role: "sidebar" }, env.createCx());

    let sseSocketClosed = false;
    sharedClient._sseSignal = {
      aborted: false,
      closeSocket: () => {
        sseSocketClosed = true;
      },
    };
    sharedClient._fleetIndexesCache = { key: "k", refs: {}, indexes: {} };
    sharedClient._staticFleetCache = { stateKey: "k", refs: {}, staticIndexes: {} };
    sharedClient._fullAgentStates = new Map([["global::a", { agent: "a" }]]);
    sharedClient._fullAgentProfiles = new Map([["a", { slug: "a" }]]);
    sharedClient.lastDigest = "digest-abc";

    await oldSidebar.close();
    assert.equal(oldSidebar._closed, true);
    assert.equal(sharedClient._sseStopped, false);
    assert.equal(sseSocketClosed, false);
    assert.equal(sharedClient._activeSidebar, newSidebar);
    assert.ok(sharedClient._fleetIndexesCache, "superseded sidebar close must preserve _fleetIndexesCache");
    assert.ok(sharedClient._staticFleetCache, "superseded sidebar close must preserve _staticFleetCache");
    assert.equal(sharedClient._fullAgentStates.size, 1);
    assert.equal(sharedClient._fullAgentProfiles.size, 1);
    assert.equal(sharedClient.lastDigest, "digest-abc");

    await newSidebar.close();
    assert.equal(newSidebar._closed, true);
    assert.equal(sharedClient._sseStopped, true);
    assert.equal(sseSocketClosed, true);
    assert.equal(sharedClient._activeSidebar, null);
    assert.equal(sharedClient._fleetIndexesCache, null);
    assert.equal(sharedClient._staticFleetCache, null);
    assert.equal(sharedClient._fullAgentStates.size, 0);
    assert.equal(sharedClient._fullAgentProfiles.size, 0);
    assert.equal(sharedClient.lastDigest, "");
  } finally {
    stopCommands();
    await env.flushSpawns({ allowRejections: true });
  }
});
