import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  clientMod,
  boardMod,
  inboxMod,
  memoryMod,
  tempsMod,
  automationsMod,
  configMod,
  drawerBeadMod,
  uiMod,
  panelsMod,
  TeamMod,
  findById,
  collectText,
  makeBaseState,
  createView,
  renderWithGuard,
} from "./_mod_test_helpers.mjs";

const optimisticMod = await import("../herdr/mods/team/client_optimistic.js");

test("1. Optimistic helper: pure projection, checking() guards, token supersession, and snapshot-before-return race", async () => {
  const env = resetHerdrTestEnv();
  const client = new clientMod.TeamClient();
  client.configLoaded = true;
  client.bdToken = "bd-tok";
  client.hubToken = "hub-tok";

  const origBead = { id: "b-1", title: "Task 1", status: "open", priority: 2, labels: [] };
  client.state.beads = [origBead];
  client.state.readyIds = new Set(["b-1"]);
  client.state.assignments = [{ bead_id: "b-1", column: "Ready", owner: "coder", state: "ready" }];

  // 1a. checking() guards no-op runOptimistic, refreshBead, refreshHubResource, refreshMemories
  env.checking = true;
  let mutateCalled = false;
  const started = uiMod.runOptimistic({ client }, env.createCx(), {
    entityType: "bead",
    entityId: "b-1",
    apply: (b) => ({ ...b, priority: 0 }),
    matchesServer: (b) => b?.priority === 0,
    mutate: async () => {
      mutateCalled = true;
      return {};
    },
  });
  assert.equal(started, false);
  assert.equal(mutateCalled, false);
  assert.equal(uiMod.hasPendingOverlay(client, "bead", "b-1"), false);
  assert.equal(await client.refreshBead("b-1"), null);
  env.checking = false;

  // 1b. Pure render projection does NOT mutate raw state, readyIds, or assignments
  const tok1 = optimisticMod.setPendingOverlay(client, {
    entityType: "bead",
    entityId: "b-1",
    apply: (b) => optimisticMod.applyOptimisticBeadColumn(b, "Awaiting merge"),
    matchesServer: (b) => optimisticMod.beadMatchesColumn(b, "Awaiting merge"),
    applyState: (draft, clonedMeta) => optimisticMod.updateStateForBeadColumn(draft, "b-1", "Awaiting merge", clonedMeta),
  });
  const projected = uiMod.projectOptimisticState(client, client.state);
  assert.equal(projected.beads[0].status, "in_progress");
  assert.deepEqual(projected.beads[0].labels, ["stage:review"]);
  assert.equal(projected.readyIds.has("b-1"), false);
  assert.equal(projected.assignments[0].column, "Awaiting merge");
  // Originals untouched
  assert.equal(client.state.beads[0].status, "open");
  assert.deepEqual(client.state.beads[0].labels, []);
  assert.equal(client.state.readyIds.has("b-1"), true);
  assert.equal(client.state.assignments[0].column, "Ready");

  // 1c. Token supersession: M2 overwrites M1; clearing with M1's token is a no-op
  const tok2 = optimisticMod.setPendingOverlay(client, {
    entityType: "bead",
    entityId: "b-1",
    apply: (b) => ({ ...b, priority: 0 }),
    matchesServer: (b) => b?.priority === 0,
  });
  assert.equal(optimisticMod.clearPendingOverlay(client, "bead", "b-1", tok1), false);
  assert.equal(uiMod.hasPendingOverlay(client, "bead", "b-1"), true);
  assert.equal(uiMod.projectOptimisticState(client, client.state).beads[0].priority, 0);
  assert.equal(optimisticMod.clearPendingOverlay(client, "bead", "b-1", tok2), true);
  assert.equal(uiMod.hasPendingOverlay(client, "bead", "b-1"), false);

  // 1d. Snapshot / bd refresh arriving BEFORE mutation call returns:
  // - Stale snapshot (priority still 2) keeps overlay active
  // - Fresh snapshot (priority already 0) clears overlay seamlessly
  let resolveMut;
  const origFetch = globalThis.fetch;
  let serverBead = { id: "b-1", title: "Task 1", status: "open", priority: 2, labels: [] };
  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.includes("/v0/beads/issues/b-1")) {
      return { ok: true, status: 200, text: async () => JSON.stringify(serverBead) };
    }
    if (u.includes("/v0/beads/issues")) {
      return { ok: true, status: 200, text: async () => JSON.stringify({ items: [serverBead], has_more: false }) };
    }
    if (u.includes("/v0/beads/ready")) {
      return { ok: true, status: 200, text: async () => JSON.stringify({ items: [{ id: "b-1" }], has_more: false }) };
    }
    if (u.includes("/v0/beads/memories")) {
      return { ok: true, status: 200, text: async () => JSON.stringify({ items: [] }) };
    }
    if (u.includes("/snapshot")) {
      return {
        ok: true,
        status: 200,
        headers: { get: () => '"rev-1"' },
        text: async () => JSON.stringify({ api_version: 1, features: [], agents: [{ slug: "coder" }] }),
      };
    }
    return { ok: true, status: 200, text: async () => "{}" };
  };

  try {
    client.identityStatus = "ready";
    client.identityContext = { ownMachine: "core:local", aliasToMachine: {}, machineToAlias: {} };
    client.identityLoadedAt = Date.now();

    uiMod.runOptimistic({ client }, env.createCx(), {
      entityType: "bead",
      entityId: "b-1",
      apply: (b) => ({ ...b, priority: 0 }),
      matchesServer: (b) => Number(b?.priority) === 0,
      mutate: () => new Promise((r) => { resolveMut = r; }),
    });
    assert.equal(uiMod.hasPendingOverlay(client, "bead", "b-1"), true);

    // Stale refresh before call returns -> overlay stays active
    await client.refreshBead("b-1");
    assert.equal(uiMod.hasPendingOverlay(client, "bead", "b-1"), true);
    assert.equal(client.snapshot().beads[0].priority, 0);

    // Fresh refresh WITH the change before call returns -> overlay clears cleanly
    serverBead = { id: "b-1", title: "Task 1", status: "open", priority: 0, labels: [] };
    await client.refreshBead("b-1");
    assert.equal(uiMod.hasPendingOverlay(client, "bead", "b-1"), false);
    assert.equal(client.snapshot().beads[0].priority, 0);

    // Late resolution of mutation promise stays clean
    resolveMut(serverBead);
    await env.flushSpawns();
    assert.equal(uiMod.hasPendingOverlay(client, "bead", "b-1"), false);
    assert.equal(client.snapshot().beads[0].priority, 0);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("2. Rank 2 (Archive done bulk): instant hide + Archived count increment, partial rollback, and zero refreshAll/hc tail", async () => {
  const env = resetHerdrTestEnv();
  const state = makeBaseState({
    beads: [
      { id: "d-1", title: "Done 1", status: "closed", priority: 2, labels: [], updated_at: "2026-04-02T10:00:00Z" },
      { id: "d-2", title: "Done 2", status: "closed", priority: 2, labels: [], updated_at: "2026-04-02T09:00:00Z" },
      { id: "d-3", title: "Done 3", status: "closed", priority: 2, labels: [], updated_at: "2026-04-02T08:00:00Z" },
    ],
  });
  const panelView = createView("panel", {}, state);
  const origRefreshAll = panelView.client.refreshAll;
  const origArchiveBeads = panelView.client.archiveBeads;
  let resolveArchive;
  panelView.client.refreshAll = () => {
    throw new Error("archiveDone must NOT call refreshAll");
  };
  panelView.client.archiveBeads = () =>
    new Promise((resolve) => {
      resolveArchive = resolve;
    });

  try {
    const treeBefore = renderWithGuard(env, () =>
      boardMod.renderBoard(panelView, env.createCx(), env.theme, state),
    );
    const archiveBtn = findById(treeBefore, "board-btn-archive-done");
    assert.ok(archiveBtn);
    archiveBtn._handlers.click({}, env.createCx());

    // Immediately before network resolves: all 3 hidden from Done, Archived (3) pill visible!
    const treePending = renderWithGuard(env, () =>
      boardMod.renderBoard(panelView, env.createCx(), env.theme, state),
    );
    assert.equal(findById(treePending, "board-card-d-1"), null);
    assert.equal(findById(treePending, "board-card-d-2"), null);
    assert.equal(findById(treePending, "board-card-d-3"), null);
    assert.equal(collectText(findById(treePending, "board-filter-archived")).join(""), "Archived (3)");

    // Partial failure: d-1 and d-3 succeed, d-2 fails
    await Promise.resolve();
    await Promise.resolve();
    resolveArchive({
      archived: 2,
      errors: [{ id: "d-2", error: "dolt conflict" }],
      updatedBeads: {
        "d-1": { ...state.beads[0], labels: ["archived"] },
        "d-3": { ...state.beads[2], labels: ["archived"] },
      },
    });
    await env.flushSpawns();

    const treeAfterPartial = renderWithGuard(env, () =>
      boardMod.renderBoard(panelView, env.createCx(), env.theme, state),
    );
    assert.equal(findById(treeAfterPartial, "board-card-d-1"), null);
    assert.ok(findById(treeAfterPartial, "board-card-d-2"), "failed d-2 must roll back into Done column");
    assert.equal(findById(treeAfterPartial, "board-card-d-3"), null);
    assert.equal(collectText(findById(treeAfterPartial, "board-filter-archived")).join(""), "Archived (2)");
    assert.equal(env.notifyCalls.at(-1)?.level, "warning");
    assert.equal(env.hcCalls.length, 0);
  } finally {
    panelView.client.refreshAll = origRefreshAll;
    panelView.client.archiveBeads = origArchiveBeads;
  }
});

test("3. Rank 6+15 (Bead Detail Move column + Priority): optimistic render in detail & board, failure rollback, zero refreshAll", async () => {
  const env = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "bead-detail", beadId: "b-6", overlay: "ov-b6" },
  });
  const state = makeBaseState({
    readyIds: new Set(["b-6"]),
    beads: [{ id: "b-6", title: "Move me", status: "open", priority: 2, labels: [] }],
    assignments: [{ bead_id: "b-6", column: "Ready", owner: "coder", state: "ready" }],
  });
  const ovView = createView("overlay", env.props, state);
  const origRefreshAll = ovView.client.refreshAll;
  const origGetBeadDetail = ovView.client.getBeadDetail;
  const origMoveBead = ovView.client.moveBeadToColumn;
  const origUpdateBead = ovView.client.updateBead;
  ovView.overlayState.beadDetail = { ...state.beads[0], comments: [], dependents: [] };
  ovView.client.refreshAll = () => {
    throw new Error("bead-detail move/priority must NOT call refreshAll");
  };
  let rejectMove;
  ovView.client.moveBeadToColumn = () =>
    new Promise((_, reject) => {
      rejectMove = reject;
    });
  ovView.client.getBeadDetail = async () => ({ ...state.beads[0], comments: [], dependents: [] });

  try {
    const tree1 = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, state));
    findById(tree1, "ov-bead-move-review")._handlers.click({}, env.createCx());

    // Immediately reflected in Bead Detail state badge AND Board column
    const treePending = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, state));
    assert.equal(collectText(findById(treePending, "ov-bead-state-badge")).join(""), "Awaiting merge (ready)");
    const boardView = createView("panel", {}, state);
    boardView.client = ovView.client;
    const boardPending = renderWithGuard(env, () => boardMod.renderBoard(boardView, env.createCx(), env.theme, state));
    assert.ok(findById(findById(boardPending, "board-col-Awaiting merge"), "board-card-b-6"));

    // Failure rolls back both Bead Detail and Board + surfaces inline ov.error
    await Promise.resolve();
    await Promise.resolve();
    rejectMove(new Error("bd timeout"));
    await env.flushSpawns();
    assert.equal(ovView.overlayState.error, "bd timeout");
    const treeRollback = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, state));
    assert.equal(collectText(findById(treeRollback, "ov-bead-state-badge")).join(""), "Ready");
    const boardRollback = renderWithGuard(env, () => boardMod.renderBoard(boardView, env.createCx(), env.theme, state));
    assert.ok(findById(findById(boardRollback, "board-col-Ready"), "board-card-b-6"));

    // Priority optimistic update + success
    let resolvePrio;
    ovView.client.updateBead = (id, patch) =>
      new Promise((resolve) => {
        resolvePrio = () => resolve({ ...state.beads[0], ...patch });
      });
    findById(treeRollback, "ov-bead-prio-0")._handlers.click({}, env.createCx());
    const boardPrioPending = renderWithGuard(env, () => boardMod.renderBoard(boardView, env.createCx(), env.theme, state));
    assert.ok(collectText(findById(boardPrioPending, "board-card-b-6")).includes("P0"));
    await Promise.resolve();
    await Promise.resolve();
    resolvePrio();
    await env.flushSpawns();
    assert.equal(state.beads[0].priority, 0);
    assert.equal(ovView.overlayState.status, "Set priority to P0");
  } finally {
    ovView.client.refreshAll = origRefreshAll;
    ovView.client.getBeadDetail = origGetBeadDetail;
    ovView.client.moveBeadToColumn = origMoveBead;
    ovView.client.updateBead = origUpdateBead;
  }
});

test("4. Targeted refresh & identity caching: bumpRefresh({ hubOnly/beadId }) skips unrelated fetches & cached identity skips hc subprocesses", async () => {
  const env = resetHerdrTestEnv({
    hcImpl: async (args) => {
      if (args[0] === "server" && args[1] === "status") {
        return { code: 0, stdout: JSON.stringify({ core: { id: "A-local", name: "mac-local" } }), stderr: "" };
      }
      if (args[0] === "machine" && args[1] === "ls") {
        return { code: 0, stdout: JSON.stringify({ machines: [] }), stderr: "" };
      }
      return { code: 0, stdout: "{}", stderr: "" };
    },
  });

  const fetchedUrls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    const u = String(url);
    fetchedUrls.push(u);
    if (u.includes("/v0/beads/issues/b-99")) {
      return { ok: true, status: 200, text: async () => JSON.stringify({ id: "b-99", title: "Fresh 99", status: "in_progress", labels: [] }) };
    }
    if (u.includes("/v0/beads/issues")) {
      return { ok: true, status: 200, text: async () => JSON.stringify({ items: [{ id: "b-99", title: "Old 99", status: "open", labels: [] }], has_more: false }) };
    }
    if (u.includes("/v0/beads/ready")) {
      return { ok: true, status: 200, text: async () => JSON.stringify({ items: [], has_more: false }) };
    }
    if (u.includes("/v0/beads/memories")) {
      return { ok: true, status: 200, text: async () => JSON.stringify({ items: [] }) };
    }
    if (u.includes("/snapshot")) {
      return {
        ok: true,
        status: 200,
        headers: { get: () => '"rev-10"' },
        text: async () => JSON.stringify({ api_version: 1, features: [], agents: [{ slug: "coder" }] }),
      };
    }
    return { ok: true, status: 200, text: async () => "{}" };
  };

  try {
    env.checking = false;
    env.props = { role: "sidebar" };
    const sidebar = new TeamMod();
    let spawnIdx = 0;
    const baseCx = env.createCx();
    sidebar.init(env.props, {
      ...baseCx,
      spawn(fn) {
        spawnIdx += 1;
        if (spawnIdx === 1) return Promise.resolve();
        return baseCx.spawn(fn);
      },
    });
    const activeClient = new clientMod.TeamClient();
    sidebar.client = activeClient;
    activeClient.state.hasSynced = false;
    activeClient.state.identityStatus = "pending";
    activeClient.state.identityContext = null;
    activeClient.identityLoadedAt = 0;
    activeClient.inFlight = null;
    sidebar.forceRefresh(env.createCx());
    await env.flushSpawns();
    // Initial sync discovered identity once (2 hc calls: server status + machine ls)
    assert.equal(env.hcCalls.length, 2);

    // Plain bumpRefresh() within 30s reuses cached identity (0 extra hc calls!)
    fetchedUrls.length = 0;
    env.hcCalls.length = 0;
    sidebar.bumpRefresh();
    sidebar.render(env.createCx());
    await env.flushSpawns();
    assert.equal(env.hcCalls.length, 0, "bumpRefresh within 30s must NOT re-run hc identity subprocesses");

    // Targeted hub-only refresh skips ALL bd endpoints and hc identity
    fetchedUrls.length = 0;
    env.hcCalls.length = 0;
    sidebar.bumpRefresh({ hubOnly: true });
    sidebar.render(env.createCx());
    await env.flushSpawns();
    assert.equal(fetchedUrls.some((u) => u.includes("/snapshot")), true);
    assert.equal(fetchedUrls.some((u) => u.includes("/v0/beads/")), false, "hubOnly refresh must skip all bd calls");
    assert.equal(env.hcCalls.length, 0);

    // Targeted beadId refresh fetches ONLY /v0/beads/issues/b-99
    fetchedUrls.length = 0;
    env.hcCalls.length = 0;
    sidebar.bumpRefresh({ beadId: "b-99" });
    sidebar.render(env.createCx());
    await env.flushSpawns();
    assert.deepEqual(
      fetchedUrls,
      ["http://127.0.0.1:8420/v0/beads/issues/b-99?include_comments=true&include_dependents=true"],
    );
    assert.equal(activeClient.state.beads[0].title, "Fresh 99");
    assert.equal(env.hcCalls.length, 0);

    // Explicit manual forceRefresh DOES refresh identity
    env.hcCalls.length = 0;
    sidebar.forceRefresh(env.createCx());
    await env.flushSpawns();
    assert.equal(env.hcCalls.length, 2, "explicit forceRefresh refreshes identity");
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("5. Per-item busy locks replace all 7 pane-wide locks (Inbox, Automations, Memory, Temps, Drawer, Merge Queue)", async () => {
  // 5a. Inbox: ib.askBusyKeys (webhooks) + ib.deliverBusyIds (everyone feed)
  const envIb = resetHerdrTestEnv();
  const ibState = makeBaseState({
    hubFeatures: ["webhooks"],
    webhookEvents: [
      { id: "ev-1", webhook_id: "wh-1", webhook_name: "WH1", status: "held", payload_preview: "p1", received_at: new Date().toISOString() },
      { id: "ev-2", webhook_id: "wh-1", webhook_name: "WH1", status: "held", payload_preview: "p2", received_at: new Date().toISOString() },
    ],
    messages: [
      { id: "m-1", from_addr: "human", to_addr: "local/t1", status: "queued", body: "hi 1", created_at: new Date().toISOString() },
      { id: "m-2", from_addr: "human", to_addr: "local/t2", status: "queued", body: "hi 2", created_at: new Date().toISOString() },
    ],
  });
  const ibView = createView("panel", {}, ibState);
  let resolveWh1;
  let resolveCancel1;
  ibView.client.rejectWebhookEvent = (id) =>
    id === "ev-1" ? new Promise((r) => { resolveWh1 = r; }) : Promise.resolve({});
  ibView.client.deleteMessage = (id) =>
    id === "m-1" ? new Promise((r) => { resolveCancel1 = r; }) : Promise.resolve({});

  let ibTree = renderWithGuard(envIb, () => inboxMod.renderInbox(ibView, envIb.createCx(), envIb.theme, ibState));
  findById(ibTree, "inbox-wh-reject-ev-1")._handlers.click({}, envIb.createCx());
  findById(ibTree, "inbox-cancel-m-1")._handlers.click({}, envIb.createCx());

  ibTree = renderWithGuard(envIb, () => inboxMod.renderInbox(ibView, envIb.createCx(), envIb.theme, ibState));
  assert.equal(ibView.inbox.askBusy, false);
  assert.equal(ibView.inbox.deliverBusy, false);
  assert.equal(findById(ibTree, "inbox-wh-reject-ev-1")._handlers.click, undefined, "ev-1 busy");
  assert.ok(findById(ibTree, "inbox-wh-reject-ev-2")._handlers.click, "ev-2 must remain unlocked");
  assert.equal(findById(ibTree, "inbox-msg-m-1"), null, "m-1 optimistically removed on cancel");
  assert.ok(findById(ibTree, "inbox-cancel-m-2")._handlers.click, "m-2 must remain unlocked");
  await Promise.resolve();
  await Promise.resolve();
  resolveWh1();
  resolveCancel1();
  await envIb.flushSpawns();

  // 5b. Automations: st.busyKeys isolates toggle switches
  const envAuto = resetHerdrTestEnv();
  const autoState = makeBaseState({
    automations: [
      { id: "a-1", name: "Auto 1", enabled: true, schedule_kind: "interval", interval_sec: 3600, target_mode: "temp", agent: "coder", prompt: "p" },
      { id: "a-2", name: "Auto 2", enabled: true, schedule_kind: "interval", interval_sec: 3600, target_mode: "temp", agent: "coder", prompt: "p" },
    ],
  });
  const autoView = createView("panel", {}, autoState);
  let resolveAuto1;
  autoView.client.updateAutomation = () => new Promise((r) => { resolveAuto1 = r; });
  let autoTree = renderWithGuard(envAuto, () => automationsMod.renderAutomations(autoView, envAuto.createCx(), envAuto.theme, autoState));
  findById(autoTree, "auto-switch-sched-a-1")._handlers.click({}, envAuto.createCx());
  autoTree = renderWithGuard(envAuto, () => automationsMod.renderAutomations(autoView, envAuto.createCx(), envAuto.theme, autoState));
  assert.equal(autoView.auto.busy, false);
  assert.equal(findById(autoTree, "auto-switch-sched-a-1")._handlers.click, undefined, "a-1 switch busy");
  assert.ok(findById(autoTree, "auto-switch-sched-a-2")._handlers.click, "a-2 switch must remain unlocked");
  await Promise.resolve();
  await Promise.resolve();
  resolveAuto1({ ...autoState.automations[0], enabled: false });
  await envAuto.flushSpawns();

  // 5c. Memory: mem.busyKeys isolates cards
  const envMem = resetHerdrTestEnv({
    agents: [{ address: "local/t1", status: "idle", focused: true }],
    terminals: [{ address: "local/t1", state: "live", status: "idle", labels: { "team.agent": "coder" } }],
    focused: { agent: "local/t1", terminal: "local/t1" },
  });
  const memState = makeBaseState({
    agentProfiles: [{ slug: "coder", display_name: "Coder" }],
    notes: [
      { id: "n-1", agent: "coder", kind: "note", title: "N1", body: "B1" },
      { id: "n-2", agent: "coder", kind: "note", title: "N2", body: "B2" },
    ],
  });
  const memView = createView("panel", {}, memState);
  let resolveMemSend;
  memView.client.runTeamCli = () => new Promise((r) => { resolveMemSend = r; });
  let memTree = renderWithGuard(envMem, () => memoryMod.renderMemory(memView, envMem.createCx(), envMem.theme, memState));
  findById(memTree, "mem-send-note-n-1")._handlers.click({}, envMem.createCx());
  memTree = renderWithGuard(envMem, () => memoryMod.renderMemory(memView, envMem.createCx(), envMem.theme, memState));
  assert.equal(memView.memory.busy, false);
  assert.equal(findById(memTree, "mem-send-note-n-1")._handlers.click, undefined, "n-1 send busy");
  assert.ok(findById(memTree, "mem-send-note-n-2")._handlers.click, "n-2 send must remain unlocked");
  await Promise.resolve();
  await Promise.resolve();
  resolveMemSend({ ok: true, data: {} });
  await envMem.flushSpawns();

  // 5d. Temps: tp.busyKeys isolates run cards
  const envTp = resetHerdrTestEnv();
  const tpState = makeBaseState({
    identityStatus: "ready",
    identityContext: { ownMachine: "core:A-local", aliasToMachine: {}, machineToAlias: {} },
    runs: [
      { id: "r-1", agent: "coder", machine: "core:A-local", status: "completed", worktree_kept: true, worktree: "/tmp/wt1" },
      { id: "r-2", agent: "coder", machine: "core:A-local", status: "completed", worktree_kept: true, worktree: "/tmp/wt2" },
    ],
  });
  const tpView = createView("panel", {}, tpState);
  let resolveClean1;
  tpView.client.runTeamCli = () => new Promise((r) => { resolveClean1 = r; });
  let tpTree = renderWithGuard(envTp, () => tempsMod.renderTemps(tpView, envTp.createCx(), envTp.theme, tpState));
  findById(tpTree, "temps-clean-r-1")._handlers.click({}, envTp.createCx());
  tpTree = renderWithGuard(envTp, () => tempsMod.renderTemps(tpView, envTp.createCx(), envTp.theme, tpState));
  assert.equal(tpView.temps.busy, false);
  assert.equal(findById(tpTree, "temps-clean-r-1")._handlers.click, undefined, "r-1 clean busy");
  assert.ok(findById(tpTree, "temps-clean-r-2")._handlers.click, "r-2 clean must remain unlocked");
  await Promise.resolve();
  await Promise.resolve();
  resolveClean1({ ok: true, data: {} });
  await envTp.flushSpawns();

  // 5e. Room Drawer: drawerBusyKeys isolates complete vs clean
  const envDr = resetHerdrTestEnv({
    terminals: [{ address: "local/t1", state: "live", status: "idle", labels: { "team.bead": "b-dr", "team.agent": "coder" } }],
    focused: { terminal: "local/t1", agent: "local/t1" },
  });
  const drState = makeBaseState({
    identityStatus: "ready",
    identityContext: { ownMachine: "core:A-local", aliasToMachine: {}, machineToAlias: {} },
    beads: [{ id: "b-dr", title: "Drawer bead", status: "in_progress", labels: [] }],
    runs: [{ id: "r-dr", bead_id: "b-dr", agent: "coder", machine: "core:A-local", terminal: "core:A-local/t1", status: "completed", worktree_kept: true, worktree: "/tmp/dr" }],
  });
  const drView = createView("room-drawer", {}, drState);
  drView.drawerBeadId = "b-dr";
  drView.drawerBeadDetail = { ...drState.beads[0], comments: [] };
  let resolveComplete;
  drView.client.runTeamCli = () => new Promise((r) => { resolveComplete = r; });
  drView.client.getBeadDetail = async () => drView.drawerBeadDetail;
  const drCtx = { bead: drState.beads[0], run: drState.runs[0] };
  let drTree = renderWithGuard(envDr, () => drawerBeadMod.renderBeadDrawerTab(drView, envDr.theme, drState, drCtx, "b-dr", drState.runs[0]));
  findById(drTree, "room-act-review")._handlers.click({}, envDr.createCx());
  drTree = renderWithGuard(envDr, () => drawerBeadMod.renderBeadDrawerTab(drView, envDr.theme, drState, drCtx, "b-dr", drState.runs[0]));
  assert.equal(drView.drawerBusy, false);
  assert.equal(findById(drTree, "room-act-review")._handlers.click, undefined, "complete busy");
  assert.ok(findById(drTree, "room-act-clean")._handlers.click, "clean worktree must remain unlocked");
  await Promise.resolve();
  await Promise.resolve();
  resolveComplete({ ok: true, data: { outcome: "review" } });
  await envDr.flushSpawns();

  // 5f. Merge Queue: cfgSt.mqBusyKeys isolates queue rows
  const envMq = resetHerdrTestEnv();
  const mqState = makeBaseState({
    hubFeatures: ["merge_queue"],
    mergeQueue: [
      { id: "mq-1", branch: "feat/1", base_branch: "main", status: "bounced", bead_id: "b-1" },
      { id: "mq-2", branch: "feat/2", base_branch: "main", status: "bounced", bead_id: "b-2" },
    ],
  });
  const mqView = createView("panel", {}, mqState);
  let resolveMq1;
  mqView.client.retryMergeQueue = () => new Promise((r) => { resolveMq1 = r; });
  let mqTree = renderWithGuard(envMq, () => configMod.renderConfig(mqView, envMq.createCx(), envMq.theme, mqState));
  findById(mqTree, "config-mq-retry-mq-1")._handlers.click({}, envMq.createCx());
  mqTree = renderWithGuard(envMq, () => configMod.renderConfig(mqView, envMq.createCx(), envMq.theme, mqState));
  assert.equal(mqView.cfg.mqBusy, false);
  assert.ok(collectText(findById(mqTree, "config-mq-item-mq-1")).join(" ").includes("MQ: queued"), "mq-1 optimistically queued");
  assert.equal(findById(mqTree, "config-mq-cancel-mq-1")._handlers.click, undefined, "mq-1 actions locked while in flight");
  assert.ok(findById(mqTree, "config-mq-retry-mq-2")._handlers.click, "mq-2 retry must remain unlocked");
  await Promise.resolve();
  await Promise.resolve();
  resolveMq1({ branch: "feat/1" });
  await envMq.flushSpawns();
});

test("6. Bead Detail Move/Priority detaches onto host bg loop so closing overlay mid-flight still settles or rolls back with error toast", async () => {
  const env = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "bead-detail", beadId: "b-det", overlay: "ov-bdet" },
  });
  const state = makeBaseState({
    readyIds: new Set(["b-det"]),
    beads: [{ id: "b-det", title: "Close mid-flight", status: "open", priority: 2, labels: [] }],
  });
  const client = new clientMod.TeamClient();
  Object.assign(client.state, state);

  // Start persistent host background loop (just like mounted sidebar in desktop)
  const hostCx = env.createCx();
  const bgLoopPromise = client._runBgLoop(hostCx);

  const ovView = createView("overlay", env.props, state);
  ovView.client = client;
  ovView.overlayState.beadDetail = { ...state.beads[0], comments: [], dependents: [] };
  const boardView = createView("panel", {}, state);
  boardView.client = client;

  let resolveMove;
  let rejectPrio;
  client.moveBeadToColumn = () =>
    new Promise((resolve) => {
      resolveMove = resolve;
    });
  client.updateBead = () =>
    new Promise((_, reject) => {
      rejectPrio = reject;
    });
  client.getBeadDetail = async () => ({ ...client.state.beads[0], comments: [], dependents: [] });

  try {
    // 6a. Move column -> close Bead Detail BEFORE mutation resolves -> success commits & clears overlay
    const tree1 = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, state));
    const doomedOverlayCx = {
      ...env.createCx(),
      spawn() {
        throw new Error("overlay spawn must NOT be used when host bg loop is active");
      },
    };
    findById(tree1, "ov-bead-move-review")._handlers.click({}, doomedOverlayCx);
    assert.equal(uiMod.hasPendingOverlay(client, "bead", "b-det"), true);

    // Close overlay immediately before moveBeadToColumn resolves
    findById(tree1, "ov-bead-close")._handlers.click({}, env.createCx());
    assert.equal(env.closeOverlayCalls.length, 1);
    assert.equal(env.closeOverlayCalls[0].id, "ov-bdet");

    // Board shows optimistic move immediately
    let boardTree = renderWithGuard(env, () => boardMod.renderBoard(boardView, env.createCx(), env.theme, client.state));
    assert.ok(findById(findById(boardTree, "board-col-Awaiting merge"), "board-card-b-det"));

    await Promise.resolve();
    await Promise.resolve();
    assert.equal(typeof resolveMove, "function", "move must run on persistent bg loop");
    resolveMove({ id: "b-det", title: "Close mid-flight", status: "in_progress", priority: 2, labels: ["stage:review"] });
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();

    assert.equal(uiMod.hasPendingOverlay(client, "bead", "b-det"), false);
    assert.equal(client.state.beads[0].status, "in_progress");
    assert.deepEqual(client.state.beads[0].labels, ["stage:review"]);
    boardTree = renderWithGuard(env, () => boardMod.renderBoard(boardView, env.createCx(), env.theme, client.state));
    assert.ok(findById(findById(boardTree, "board-col-Awaiting merge"), "board-card-b-det"));

    // 6b. Priority -> close Bead Detail BEFORE mutation rejects -> rolls back + emits error toast
    const ovView2 = createView("overlay", env.props, client.state);
    ovView2.client = client;
    ovView2.overlayState.beadDetail = { ...client.state.beads[0], comments: [], dependents: [] };
    const tree2 = renderWithGuard(env, () => panelsMod.renderOverlay(ovView2, env.createCx(), env.theme, client.state));
    findById(tree2, "ov-bead-prio-0")._handlers.click({}, doomedOverlayCx);
    assert.equal(uiMod.hasPendingOverlay(client, "bead", "b-det"), true);

    // Close overlay before rejection
    findById(tree2, "ov-bead-close")._handlers.click({}, env.createCx());
    assert.equal(env.closeOverlayCalls.length, 2);

    // Board shows P0 while in flight
    boardTree = renderWithGuard(env, () => boardMod.renderBoard(boardView, env.createCx(), env.theme, client.state));
    assert.ok(collectText(findById(boardTree, "board-card-b-det")).includes("P0"));

    await Promise.resolve();
    await Promise.resolve();
    assert.equal(typeof rejectPrio, "function", "priority update must run on persistent bg loop");
    rejectPrio(new Error("dolt write failed"));
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();

    assert.equal(uiMod.hasPendingOverlay(client, "bead", "b-det"), false);
    assert.equal(client.state.beads[0].priority, 2, "failed priority must roll back");
    boardTree = renderWithGuard(env, () => boardMod.renderBoard(boardView, env.createCx(), env.theme, client.state));
    assert.ok(collectText(findById(boardTree, "board-card-b-det")).includes("P2"));
    assert.equal(env.notifyCalls.at(-1)?.level, "error");
    assert.match(env.notifyCalls.at(-1)?.title || "", /Failed to update b-det/);
    assert.match(env.notifyCalls.at(-1)?.body || "", /dolt write failed/);
  } finally {
    client.stopBgLoop();
    await bgLoopPromise;
  }
});
