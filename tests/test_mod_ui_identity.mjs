import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { execFileSync } from "node:child_process";

import {
  REPO_ROOT,
  MOD_ROOT,
  resetHerdrTestEnv,
  helpersMod,
  tomlMod,
  clientMod,
  transportMod,
  sidebarMod,
  boardMod,
  inboxMod,
  promptCardMod,
  roomMod,
  drawerBeadMod,
  tempsMod,
  shellOverlayMod,
  bulkExitMod,
  terminalDialogsMod,
  agentEdMod,
  studioMod,
  dropdownMod,
  memoryMod,
  roomHeaderMod,
  automationsMod,
  configMod,
  overviewMod,
  pathPickerMod,
  uiMod,
  gpuiBaseMod,
  lifecycleMod,
  mainMod,
  overlayRegistryMod,
  panelsMod,
  TeamMod,
  findById,
  collectText,
  collectIdsByPrefix,
  makeBaseIdentityCtx,
  makeBaseState,
  createView,
  renderWithGuard,
  walkJsFiles,
} from "./_mod_test_helpers.mjs";

test("63. Shared JS normalization matches Python identity rules across 3 cores, unknown prefixes, legacy persisted values, and route translation", () => {
  const ctxA = helpersMod.buildIdentityContext(
    { core: { id: "A-core-111", name: "laptop-a" } },
    {
      machines: [
        { id: "B-core-222", name: "box", state: "connected" },
        { id: "C-core-333", name: "offline-box", state: "disconnected" },
      ],
    },
  );
  const ctxB = helpersMod.buildIdentityContext(
    { core: { id: "B-core-222", name: "worker-b" } },
    { machines: [{ id: "A-core-111", name: "mac-a", state: "connected" }] },
  );

  // Two cores sharing t1 normalize t1 and local/t1 only to their own core
  assert.equal(helpersMod.normalizeTerminalAddress("t1", ctxA).canonical, "core:A-core-111/t1");
  assert.equal(helpersMod.normalizeTerminalAddress("local/t1", ctxA).canonical, "core:A-core-111/t1");
  assert.equal(helpersMod.normalizeTerminalAddress("t1", ctxB).canonical, "core:B-core-222/t1");
  assert.equal(helpersMod.normalizeTerminalAddress("local/t1", ctxB).canonical, "core:B-core-222/t1");
  assert.equal(helpersMod.normalizeTerminalAddress("box/t1", ctxA).canonical, "core:B-core-222/t1");
  assert.equal(helpersMod.normalizeTerminalAddress("mac-a/t1", ctxB).canonical, "core:A-core-111/t1");
  assert.equal(helpersMod.normalizeTerminalAddress("core:C-core-333/t1", ctxA).canonical, "core:C-core-333/t1");

  // Unknown prefixes and malformed values never become local
  const badUnknown = helpersMod.normalizeTerminalAddress("unknown-alias/t1", ctxA);
  assert.equal(badUnknown.ok, false);
  assert.equal(badUnknown.code, "invalid_identity");
  assert.equal(badUnknown.isLocal, false);

  for (const invalidVal of ["", "core:bad id/t1", "core:A-core-111", "human"]) {
    const res = helpersMod.normalizeTerminalAddress(invalidVal, ctxA);
    assert.equal(res.ok, false, `expected '${invalidVal}' to fail`);
  }
  assert.equal(helpersMod.normalizeTerminalAddress("", ctxA, { allowEmpty: true }).canonical, "");
  assert.equal(helpersMod.normalizeTerminalAddress("human", ctxA, { allowHuman: true }).canonical, "human");

  // Persisted legacy local/bare/alias values remain unresolved unless migrated
  for (const legacyVal of ["t1", "local/t1", "box/t1", ""]) {
    const res = helpersMod.normalizeTerminalAddress(legacyVal, ctxA, { isPersisted: true });
    assert.equal(res.ok, false, `expected persisted '${legacyVal}' to be unresolved`);
    assert.equal(res.unresolved, true);
    assert.equal(res.isLocal, false);
  }

  // Malformed discovery payloads fail with identity_unavailable
  for (const [srv, mach] of [
    [{}, { machines: [] }],
    [{ core: { id: "local" } }, { machines: [] }],
    [{ core: { id: "core:double" } }, { machines: [] }],
    [{ core: { id: "A" } }, { machines: [{ id: "B", name: "local" }] }],
    [{ core: { id: "A" } }, { machines: [{ id: "A", name: "self" }] }],
    [{ core: { id: "A" } }, { machines: [{ id: "B", name: "dup" }, { id: "C", name: "dup" }] }],
  ]) {
    assert.throws(() => helpersMod.buildIdentityContext(srv, mach), (err) => err.code === "identity_unavailable");
  }

  // Route translation back to bare UI terminal vs alias/term vs unreachable
  const routeBare = helpersMod.routeForCanonicalTerminal("core:A-core-111/t1", ctxA, [
    { address: "t1", state: "live" },
    { address: "box/t1", state: "live" },
  ]);
  assert.equal(routeBare.ok, true);
  assert.equal(routeBare.uiAddress, "t1");
  assert.equal(routeBare.hcTarget, "t1");

  const routeRemote = helpersMod.routeForCanonicalTerminal("core:B-core-222/t1", ctxA, [
    { address: "t1", state: "live" },
    { address: "box/t1", state: "live" },
  ]);
  assert.equal(routeRemote.ok, true);
  assert.equal(routeRemote.uiAddress, "box/t1");
  assert.equal(routeRemote.hcTarget, "box/t1");

  const routeDisconnected = helpersMod.routeForCanonicalTerminal("core:C-core-333/t1", ctxA);
  assert.equal(routeDisconnected.ok, false);
  assert.equal(routeDisconnected.code, "unreachable_machine");
});

test("64. Async Desktop identity discovery honors checking(), sleep timeout, generation guard, ignores config.hub_machine, and disables dependent effects on failure", async () => {
  // 64a. checking() === true no-ops discovery
  const envChk = resetHerdrTestEnv({ checking: true });
  const chkClient = new clientMod.TeamClient();
  assert.equal(await chkClient.discoverIdentity(true), null);
  assert.equal(envChk.hcCalls.length, 0);

  // 64b. config.hub_machine is NEVER used as Desktop identity; timeout clears identityContext with identity_unavailable
  const envTimeout = resetHerdrTestEnv({
    hcImpl: () => new Promise(() => {}),
  });
  const tClient = new clientMod.TeamClient();
  tClient.config.hub_machine = "hub-host";
  await tClient.discoverIdentity(true, {
    timeoutMs: 15,
    sleep: (ms) => envTimeout.createCx().sleep(ms),
  });
  assert.equal(tClient.state.identityContext, null);
  assert.equal(tClient.state.identityStatus, "unavailable");
  assert.match(tClient.state.identityError, /timed out/i);

  // 64c. Generation guard drops stale discovery result when an explicitly forced/stale discoverIdentity supersedes it
  let resolveStaleStatus;
  let callCount = 0;
  const envGen = resetHerdrTestEnv({
    hcImpl: (args) => {
      if (args[0] === "server" && args[1] === "status") {
        callCount += 1;
        if (callCount === 1) {
          return new Promise((resolve) => {
            resolveStaleStatus = resolve;
          });
        }
        return Promise.resolve({
          code: 0,
          stdout: JSON.stringify({ core: { id: "A-new", name: "fresh-mac" } }),
          stderr: "",
        });
      }
      if (args[0] === "machine" && args[1] === "ls") {
        return Promise.resolve({
          code: 0,
          stdout: JSON.stringify({ machines: [{ id: "B-box", name: "box2", state: "connected" }] }),
          stderr: "",
        });
      }
      return Promise.resolve({ code: 0, stdout: "{}", stderr: "" });
    },
  });
  const gClient = new clientMod.TeamClient();
  gClient.config.hub_machine = "wrong-hub";
  const stalePromise = gClient.discoverIdentity(true);
  await Promise.resolve();
  const freshCtx = await gClient.discoverIdentity(true, { forceEvict: true });
  assert.equal(freshCtx.ownMachine, "core:A-new");
  resolveStaleStatus({
    code: 0,
    stdout: JSON.stringify({ core: { id: "A-stale", name: "stale-mac" } }),
    stderr: "",
  });
  await stalePromise;
  assert.equal(gClient.state.identityContext.ownMachine, "core:A-new");
  assert.equal(gClient.state.identityContext.aliasToMachine.box2, "core:B-box");

  // 64e. Routine concurrent force=true / refreshAll(true) must NOT evict a fresh in-flight discoverIdentity
  let resolveSlowStatus;
  let slowStatusCalls = 0;
  resetHerdrTestEnv({
    hcImpl: (args) => {
      if (args[0] === "server" && args[1] === "status") {
        slowStatusCalls += 1;
        return new Promise((resolve) => {
          resolveSlowStatus = resolve;
        });
      }
      if (args[0] === "machine" && args[1] === "ls") {
        return Promise.resolve({
          code: 0,
          stdout: JSON.stringify({ machines: [{ id: "B-box", name: "box2", state: "connected" }] }),
          stderr: "",
        });
      }
      return Promise.resolve({ code: 0, stdout: "{}", stderr: "" });
    },
  });
  const origFetchCoalesce = globalThis.fetch;
  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.includes("/v0/beads/context")) return { ok: true, status: 200, text: async () => "{}" };
    if (u.includes("/v0/beads/")) return { ok: true, status: 200, text: async () => JSON.stringify({ items: [] }) };
    if (u.includes("/snapshot")) {
      return {
        ok: true,
        status: 200,
        headers: { get: () => null },
        text: async () => JSON.stringify({ api_version: 1, features: [], revision: 1 }),
      };
    }
    return { ok: true, status: 200, text: async () => "{}" };
  };
  try {
    const cClient = new clientMod.TeamClient();
    cClient.loadConfig = async () => cClient.config;
    const firstIdPromise = cClient.discoverIdentity(true);
    await Promise.resolve();
    const epochBefore = cClient.identityEpoch;
    const secondIdPromise = cClient.discoverIdentity(true);
    const refreshPromise = cClient.refreshAll(true, { refreshIdentity: true });
    await Promise.resolve();
    assert.equal(cClient.identityEpoch, epochBefore, "concurrent force refresh must coalesce, not evict fresh identity");
    assert.equal(slowStatusCalls, 1, "only one hc server status subprocess should run while fresh");
    resolveSlowStatus({
      code: 0,
      stdout: JSON.stringify({ core: { id: "A-coalesced", name: "mac-mini" } }),
      stderr: "",
    });
    const [ctx1, ctx2] = await Promise.all([firstIdPromise, secondIdPromise, refreshPromise]);
    assert.equal(ctx1.ownMachine, "core:A-coalesced");
    assert.equal(ctx2.ownMachine, "core:A-coalesced");
    assert.equal(cClient.state.identityStatus, "ready");
  } finally {
    globalThis.fetch = origFetchCoalesce;
  }

  // 64d. Discovery failure disables dependent effects (local drain, reconcile, logMessage) and surfaces sidebar banner with zero render set_value()
  const envFail = resetHerdrTestEnv({
    terminals: [{ address: "t1", state: "live", status: "idle" }],
    hcImpl: async () => ({ code: 1, stdout: "", stderr: "hc daemon unavailable" }),
  });
  const failState = makeBaseState({
    identityStatus: "unavailable",
    identityError: "hc daemon unavailable",
    identityContext: null,
    config: { ...tomlMod.defaultConfig(), hub_machine: "hub-host" },
    messages: [
      { id: "m-1", from_addr: "human", to_addr: "core:A-new/t1", status: "queued", body: "hello" },
    ],
    runs: [
      { id: "r-1", machine: "core:A-new", terminal: "core:A-new/t1", status: "running", started_at: new Date(Date.now() - 120000).toISOString() },
    ],
  });
  const failSb = createView("sidebar", {}, failState);
  failSb.maybeDrainLocalQueue(envFail.createCx());
  failSb.maybeAutoReconcileLocal(envFail.createCx());
  await envFail.flushSpawns();
  assert.equal(envFail.hcCalls.filter((c) => c.args[0] === "send").length, 0);
  assert.equal(await failSb.client.logMessage({ to_addr: "t1", body: "blocked" }), null);

  const sbTree = renderWithGuard(envFail, () =>
    sidebarMod.renderSidebar(failSb, envFail.createCx(), envFail.theme, failState),
  );
  const idBanner = findById(sbTree, "sidebar-identity-error-banner");
  assert.ok(idBanner, "expected sidebar-identity-error-banner on failed discovery");
  assert.match(collectText(idBanner).join(" "), /hc daemon unavailable/);
});

test("65. Three cores sharing t1 and duplicate names isolate cards, focus, bare activity with empty/set hub_machine, queue strip, and Deliver now", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: "box", layout: "ready" }],
    agents: [
      { address: "t1", status: "idle", space_name: "LocalWorker" },
      { address: "box/t1", status: "working", space_name: "RemoteWorker" },
    ],
    terminals: [
      {
        address: "t1",
        name: "worker",
        state: "live",
        status: "idle",
        labels: { "team.agent": "coder", "team.lead": "1", "team.project": "alpha" },
      },
      {
        address: "box/t1",
        name: "worker",
        state: "live",
        status: "working",
        labels: { "team.agent": "reviewer", "team.project": "alpha" },
      },
    ],
    focused: { agent: "box/t1", terminal: "box/t1" },
  });

  const idCtx = helpersMod.buildIdentityContext(
    { core: { id: "A-local", name: "mac" } },
    {
      machines: [
        { id: "B-box", name: "box", state: "connected" },
        { id: "C-third", name: "third", state: "disconnected" },
      ],
    },
  );

  // Absent/empty hub_machine AND non-empty hub_machine must NEVER leak bare activity "t1" to local t1 or box/t1
  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: idCtx,
    hubSettings: { max_concurrent_runs: 8, hub_machine: "" },
    config: { ...tomlMod.defaultConfig(), hub_machine: "" },
    agentProfiles: [
      { slug: "coder", display_name: "Local Worker", role: "Lead" },
      { slug: "reviewer", display_name: "Remote Worker", role: "Reviewer" },
    ],
    terminalActivity: {
      t1: { subagents: 9, bg_jobs: 4, summary: "wrong bare hub activity" },
      "core:C-third/t1": { subagents: 7, bg_jobs: 2, summary: "wrong third-core activity" },
      "core:B-box/t1": { subagents: 2, bg_jobs: 0, summary: "exact remote subagents" },
    },
    runs: [
      {
        id: "run-local-t1",
        agent: "coder",
        machine: "core:A-local",
        terminal: "core:A-local/t1",
        status: "running",
      },
      {
        id: "run-remote-t1",
        agent: "reviewer",
        machine: "core:B-box",
        terminal: "core:B-box/t1",
        lead_addr: "core:C-third/t1",
        status: "running",
      },
    ],
    messages: [
      {
        id: "m-for-local-t1",
        from_addr: "human",
        to_addr: "core:A-local/t1",
        kind: "request",
        status: "queued",
        body: "For Desktop t1 only",
        created_at: "2026-04-20T10:00:00Z",
      },
      {
        id: "m-for-third-t1",
        from_addr: "human",
        to_addr: "core:C-third/t1",
        kind: "request",
        status: "queued",
        body: "For third core t1 only",
        created_at: "2026-04-20T10:00:10Z",
      },
      {
        id: "m-legacy-local-t1",
        from_addr: "human",
        to_addr: "local/t1",
        kind: "request",
        status: "queued",
        body: "Legacy unresolved local/t1",
        created_at: "2026-04-20T10:00:20Z",
      },
      {
        id: "m-for-same-name",
        from_addr: "human",
        to_addr: "worker",
        kind: "request",
        status: "queued",
        body: "Legacy bare name worker",
        created_at: "2026-04-20T10:00:30Z",
      },
      {
        id: "m-for-box-t1",
        from_addr: "human",
        to_addr: "core:B-box/t1",
        kind: "request",
        status: "queued",
        body: "For remote box/t1 only",
        created_at: "2026-04-20T10:01:00Z",
      },
    ],
  });

  const cards = helpersMod.collectAgentCards(state, env.agents, env.terminals, env.focused);
  const localCard = cards.find((c) => c.address === "t1");
  const remoteCard = cards.find((c) => c.address === "box/t1");
  assert.equal(localCard.canonicalAddress, "core:A-local/t1");
  assert.equal(localCard.machine, "local");
  assert.equal(localCard.directSubagentCount, 0, "bare t1 activity must NOT match Desktop local t1");
  assert.equal(localCard.focused, false);

  assert.equal(remoteCard.canonicalAddress, "core:B-box/t1");
  assert.equal(remoteCard.machine, "box");
  assert.equal(remoteCard.directSubagentCount, 2, "canonical core:B-box/t1 activity matches box/t1");
  assert.equal(remoteCard.focused, true);

  // Remote worker with lead_addr core:C-third/t1 must NOT nest under core:A-local/t1 lead
  const treeRows = helpersMod.buildAgentTree(cards);
  assert.equal(treeRows.filter((r) => r.depth === 1).length, 0);

  // Room focused on remote box/t1 shows ONLY m-for-box-t1 (never local t1, third core, legacy local/t1, or same-name worker)
  const roomView = createView("room-composer", {}, state);
  const remoteDeliverCalls = [];
  roomView.client.deliverMessageNow = async (id) => {
    remoteDeliverCalls.push(id);
    return { id, status: "delivered" };
  };
  const remoteRoomTree = renderWithGuard(env, () =>
    roomMod.renderRoomComposer(roomView, env.createCx(), env.theme, state),
  );
  assert.equal(findById(remoteRoomTree, "rm-queued-msg-m-for-local-t1"), null);
  assert.equal(findById(remoteRoomTree, "rm-queued-msg-m-for-third-t1"), null);
  assert.equal(findById(remoteRoomTree, "rm-queued-msg-m-legacy-local-t1"), null);
  assert.equal(findById(remoteRoomTree, "rm-queued-msg-m-for-same-name"), null);
  assert.ok(findById(remoteRoomTree, "rm-queued-msg-m-for-box-t1"));

  // Clicking Deliver now on remote box/t1 calls hub deliverMessageNow (never local hc send!)
  findById(remoteRoomTree, "rm-queued-deliver-m-for-box-t1")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(remoteDeliverCalls, ["m-for-box-t1"]);
  assert.equal(env.hcCalls.length, 0);

  // Switching Room focus to local t1 (via bare UI "t1") shows ONLY m-for-local-t1, sends to "t1", and acks canonical "core:A-local/t1"
  env.focused = { agent: "t1", terminal: "t1" };
  const localAckCalls = [];
  roomView.client.claimMessage = async (id) => ({ id, body: "For Desktop t1 only", claim_token: "tok-loc" });
  roomView.client.ackMessage = async (id, body) => {
    localAckCalls.push(body);
    return { id, ...body };
  };
  const localRoomTree = renderWithGuard(env, () =>
    roomMod.renderRoomComposer(roomView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(localRoomTree, "rm-queued-msg-m-for-local-t1"));
  assert.equal(findById(localRoomTree, "rm-queued-msg-m-for-box-t1"), null);
  assert.equal(findById(localRoomTree, "rm-queued-msg-m-legacy-local-t1"), null);
  assert.equal(findById(localRoomTree, "rm-queued-msg-m-for-same-name"), null);

  findById(localRoomTree, "rm-queued-deliver-m-for-local-t1")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(env.hcCalls.map((c) => c.args), [["send", "--", "t1", "For Desktop t1 only"]]);
  assert.equal(localAckCalls.length, 1);
  assert.equal(localAckCalls[0].delivered_to, "core:A-local/t1");

  // Inbox Everyone feed keeps unresolved legacy local/t1 visible with repair badge and disables Deliver now
  const inboxState = {
    ...state,
    messages: [
      {
        id: "m-quarantined",
        from_addr: "human",
        to_addr: "",
        identity_state: "unresolved",
        repair_reasons: ["to_addr:noncanonical_recipient"],
        kind: "request",
        status: "queued",
        body: "Quarantined legacy message",
        created_at: "2026-04-20T09:59:00Z",
      },
    ],
  };
  const ibView = createView("panel", {}, inboxState);
  const ibTree = renderWithGuard(env, () =>
    inboxMod.renderInbox(ibView, env.createCx(), env.theme, inboxState),
  );
  assert.ok(findById(ibTree, "inbox-msg-m-quarantined"));
  assert.ok(findById(ibTree, "inbox-msg-unresolved-m-quarantined"));
  assert.equal(findById(ibTree, "inbox-msg-deliver-m-quarantined")._handlers.click, undefined);
});

test("68. Sidebar, Room order, and Overview default to Herdr native layout order (pinned first, seq-jitter-free), handle remote fallbacks, and sync Attention first toggle", () => {
  const idCtx = {
    version: 1,
    ownMachine: "core:local-1111",
    aliasToMachine: {
      "box-a": "core:box-aaaa",
      "box-b": "core:box-bbbb",
    },
    machineToAlias: {
      "core:local-1111": "local",
      "core:box-aaaa": "box-a",
      "core:box-bbbb": "box-b",
    },
  };

  // agents() returns local agents in (space, tab, pane) order; t-third is pinned even though it's last in agents() and idle with seq=1.
  // Remote terminals r-b1, r-a2, r-a1 are NOT in this client's agents().
  const env = resetHerdrTestEnv({
    machines: [{ name: "box-a", layout: "ready" }, { name: "box-b", layout: "ready" }],
    agents: [
      { address: "t-first", status: "idle", seq: 10, pinned: false, space_name: "Space1", tab_index: 0 },
      { address: "t-second", status: "blocked", seq: 20, pinned: false, space_name: "Space1", tab_index: 1 },
      { address: "t-third", status: "idle", seq: 1, pinned: true, space_name: "Space2", tab_index: 0 },
    ],
    terminals: [
      { address: "t-first", name: "Zeta", state: "live", status: "idle", labels: { "team.title": "Zeta" } },
      { address: "t-second", name: "Alpha", state: "live", status: "blocked", labels: { "team.title": "Alpha" } },
      { address: "t-third", name: "PinnedIdle", state: "live", status: "idle", labels: { "team.title": "PinnedIdle" } },
      { address: "box-b/t1", name: "B-One", state: "live", status: "blocked", labels: { "team.title": "B-One" } },
      { address: "box-a/t2", name: "A-FirstByName", state: "live", status: "idle", space_index: 1, tab_index: 0, labels: { "team.title": "A-FirstByName" } },
      { address: "box-a/t1", name: "A-LaterByName", state: "live", status: "working", space_index: 0, tab_index: 2, labels: { "team.title": "A-LaterByName" } },
      { address: "box-a/t3", name: "A-NoLayout-Z", state: "live", status: "done", labels: { "team.title": "A-NoLayout-Z" } },
      { address: "box-a/t4", name: "A-NoLayout-A", state: "live", status: "idle", labels: { "team.title": "A-NoLayout-A" } },
    ],
  });

  const state = makeBaseState({ identityContext: idCtx });
  const sbView = createView("sidebar", {}, state);
  const ovView = createView("panel", {}, state);
  ovView.overview.loadedOnce = true;

  const expectedNativeOrder = [
    "t-third",       // pinned first (in agents())
    "t-first",       // agents() index 0
    "t-second",      // agents() index 1
    "box-a/t1",      // remote box-a with space_index 0 < space_index 1
    "box-a/t2",      // remote box-a with space_index 1
    "box-a/t4",      // remote box-a without layout meta, name "A-NoLayout-A" < "A-NoLayout-Z"
    "box-a/t3",      // remote box-a without layout meta, name "A-NoLayout-Z"
    "box-b/t1",      // remote box-b after box-a
  ];

  const extractSidebarOrder = (tree) =>
    findById(tree, "team-agent-list")._children.map((c) => c._id.replace(/^team-agent-card-/, ""));
  const extractOverviewOrder = (tree) => {
    const out = [];
    const walk = (n) => {
      if (!n || typeof n !== "object") return;
      if (typeof n._id === "string" && n._id.startsWith("ov-summary-card-") && !n._id.startsWith("ov-summary-card-err-")) {
        out.push(n._id.replace(/^ov-summary-card-/, ""));
      }
      for (const ch of n._children || []) walk(ch);
    };
    walk(findById(tree, "ov-summary-list-scroll"));
    return out;
  };

  // 1. Default native order matches across Sidebar, Room setAgentOrder, Overview, and Inbox getLiveTargets
  const sbTree1 = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  const ovTree1 = renderWithGuard(env, () => overviewMod.renderOverview(ovView, env.createCx(), env.theme, state));
  assert.deepEqual(extractSidebarOrder(sbTree1), expectedNativeOrder);
  assert.deepEqual(env.agentOrder, expectedNativeOrder);
  assert.deepEqual(extractOverviewOrder(ovTree1), expectedNativeOrder);
  assert.deepEqual(inboxMod.getLiveTargets(state).map((x) => x.address), expectedNativeOrder);

  // 2. Poll updates changing seq & status do NOT jitter Sidebar, Room order, or Overview when Attention first is off
  env.agents = [
    { address: "t-first", status: "working", seq: 999, pinned: false, space_name: "Space1", tab_index: 0 },
    { address: "t-second", status: "done", seq: 500, pinned: false, space_name: "Space1", tab_index: 1 },
    { address: "t-third", status: "working", seq: 888, pinned: true, space_name: "Space2", tab_index: 0 },
  ];
  env.terminals[0].status = "working";
  env.terminals[1].status = "done";
  env.terminals[2].status = "working";
  const sbTreePoll = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  const ovTreePoll = renderWithGuard(env, () => overviewMod.renderOverview(ovView, env.createCx(), env.theme, state));
  assert.deepEqual(extractSidebarOrder(sbTreePoll), expectedNativeOrder);
  assert.deepEqual(env.agentOrder, expectedNativeOrder);
  assert.deepEqual(extractOverviewOrder(ovTreePoll), expectedNativeOrder);

  // 3. Toggle "Attention first" ON in Sidebar -> restores status-rank desc, seq desc, name asc across Sidebar & Overview
  findById(sbTreePoll, "team-sort-attention-toggle")._handlers.click({}, env.createCx());
  assert.equal(env.sharedMap.get("team.attentionFirst"), true);

  const expectedAttentionOrder = [
    "box-b/t1",      // blocked (rank 5)
    "t-first",       // working (rank 4, seq 999)
    "t-third",       // working (rank 4, seq 888)
    "box-a/t1",      // working (rank 4, seq 0)
    "t-second",      // done (rank 2, seq 500)
    "box-a/t3",      // done (rank 2, seq 0)
    "box-a/t2",      // idle (rank 1, "A-FirstByName")
    "box-a/t4",      // idle (rank 1, "A-NoLayout-A")
  ];

  const sbTreeAttn = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  const ovTreeAttn = renderWithGuard(env, () => overviewMod.renderOverview(ovView, env.createCx(), env.theme, state));
  assert.deepEqual(extractSidebarOrder(sbTreeAttn), expectedAttentionOrder);
  assert.deepEqual(env.agentOrder, expectedAttentionOrder);
  assert.deepEqual(extractOverviewOrder(ovTreeAttn), expectedAttentionOrder);

  // 4. Toggle "Attention first" OFF from Overview -> restores native layout order in both views
  findById(ovTreeAttn, "ov-sort-attention-toggle")._handlers.click({}, env.createCx());
  assert.equal(env.sharedMap.get("team.attentionFirst"), false);
  const sbTreeRestored = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  const ovTreeRestored = renderWithGuard(env, () => overviewMod.renderOverview(ovView, env.createCx(), env.theme, state));
  assert.deepEqual(extractSidebarOrder(sbTreeRestored), expectedNativeOrder);
  assert.deepEqual(extractOverviewOrder(ovTreeRestored), expectedNativeOrder);
  assert.equal(env.setValueCallsDuringRender, 0);
});
