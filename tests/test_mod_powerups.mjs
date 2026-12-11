import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

import {
  resetHerdrTestEnv,
  TeamMod,
  helpersMod,
  lifecycleMod,
  sidebarMod,
  overviewMod,
  configMod,
  inboxMod,
  overlayRegistryMod,
  panelsMod as _panelsMod,
  findById,
  collectText,
  assertNonEchoTooltips,
  makeBaseState as _makeBaseState,
  createView as _createView,
  renderWithGuard,
} from "./_mod_test_helpers.mjs";

const constantsMod = await import("../herdr/mods/team/constants.js");
const escCardMod = await import("../herdr/mods/team/views/config/escalation_card.js");
const omnibarMod = await import("../herdr/mods/team/views/overlays/omnibar.js");
const batchSteerMod = await import("../herdr/mods/team/views/overlays/batch_steer.js");

const { SHARED_KEYS, SENTINELS } = constantsMod;

function makeBaseState(overrides = {}) {
  return _makeBaseState({
    identityStatus: "none",
    identityContext: null,
    identityError: "",
    ...overrides,
  });
}

function createView(role, propOverrides = {}, clientStateOverrides = null) {
  return _createView(role, propOverrides, clientStateOverrides || {}, { replaceState: true });
}

test("1. mod.json palette and handleSidebarCommand wire omnibar, saved-views, batch-steer, escalation-rules, and attention-window", () => {
  const modJsonPath = path.resolve(process.cwd(), "herdr", "mods", "team", "mod.json");
  const modJson = JSON.parse(fs.readFileSync(modJsonPath, "utf8"));
  const cmds = new Set((modJson.palette || []).map((e) => e.command));
  for (const required of [
    "team.omnibar",
    "team.saved-views",
    "team.save-view",
    "team.saved-view-1",
    "team.saved-view-2",
    "team.saved-view-3",
    "team.batch-steer",
    "team.escalation-rules",
    "team.attention-window",
  ]) {
    assert.ok(cmds.has(required), `missing palette entry ${required}`);
  }

  const env = resetHerdrTestEnv({
    terminals: [
      { address: "local/t1", name: "Coder", state: "live", status: "idle", labels: { "team.agent": "coder" } },
    ],
    agents: [{ address: "local/t1", status: "idle", space_name: "Coder" }],
  });
  const state = makeBaseState();
  const sbView = createView("sidebar", {}, state);

  lifecycleMod.handleSidebarCommand("omnibar", sbView, env.createCx());
  assert.equal(env.openOverlayCalls.at(-1).props.overlayKind, "omnibar");

  lifecycleMod.handleSidebarCommand("saved-views", sbView, env.createCx());
  assert.equal(env.openOverlayCalls.at(-1).props.overlayKind, "saved-views");

  lifecycleMod.handleSidebarCommand("escalation-rules", sbView, env.createCx());
  assert.equal(env.openOverlayCalls.at(-1).props.overlayKind, "escalation-rules");

  lifecycleMod.handleSidebarCommand("attention-window", sbView, env.createCx());
  const winCall = env.openOverlayCalls.at(-1);
  assert.equal(winCall.kind, "window");
  assert.equal(winCall.keep, true);
  assert.equal(winCall.props.overlayKind, "attention-counter");

  // batch-steer notifies when no agents are selected, opens batch-steer when selected
  lifecycleMod.handleSidebarCommand("batch-steer", sbView, env.createCx());
  assert.equal(env.notifyCalls.length, 1);
  env.sharedMap.set(SHARED_KEYS.SELECTED_AGENTS, ["local/t1"]);
  lifecycleMod.handleSidebarCommand("batch-steer", sbView, env.createCx());
  assert.equal(env.openOverlayCalls.at(-1).props.overlayKind, "batch-steer");
  assert.equal(env.openOverlayCalls.at(-1).props.targets.length, 1);
});

test("2. Omnibar parses dynamic targets, autocompletes, executes team send FIFO, and keeps overlay open on error", async () => {
  const env = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "omnibar", overlay: "ov-omni-1" },
    agents: [
      { address: "local/t1", status: "working", space_name: "Coder" },
      { address: "box/t2", status: "idle", space_name: "Reviewer" },
    ],
    terminals: [
      { address: "local/t1", name: "Coder", state: "live", status: "working", labels: { "team.agent": "coder", "team.bead": "herdr-12", "team.project": "app" } },
      { address: "box/t2", name: "Reviewer", state: "live", status: "idle", labels: { "team.agent": "reviewer", "team.project": "app" } },
    ],
  });
  const state = makeBaseState({
    beads: [{ id: "herdr-12", title: "Fix login", status: "in_progress", labels: ["project:app"] }],
    agentProfiles: [{ slug: "planner", display_name: "Planner", harness: "claude", model: "opus" }],
  });
  helpersMod.upsertSavedView({ name: "App Board", view: "board", project: "app", machine: "all", filters: { boardFilter: "asks_me" } });

  const view = createView("overlay", env.props, state);
  const tree0 = renderWithGuard(env, () =>
    overlayRegistryMod.renderOverlay(view, env.createCx(), env.theme, state),
  );
  assertNonEchoTooltips(tree0, "omnibar-initial");

  // Dynamic parse tests
  const parsedQuoted = omnibarMod.parseOmnibarQuery('send coder "run tests"');
  assert.equal(parsedQuoted.verb, "send");
  assert.equal(parsedQuoted.targetQuery, "coder");
  assert.equal(parsedQuoted.message, "run tests");

  // Type partial "send cod" -> Tab completes to "send coder "
  view.overlayState.query = "send cod";
  const bodyEl = findById(
    renderWithGuard(env, () => overlayRegistryMod.renderOverlay(view, env.createCx(), env.theme, state)),
    "ov-omnibar-body",
  );
  const tabCx = env.createCx();
  bodyEl._handlers.key_down({ key: "tab" }, tabCx);
  assert.equal(tabCx.stopped, true);
  assert.equal(view.overlayState.query, "send coder ");

  // Now send a message -> routes through `team send` and closes strictly after await settles
  const cliCalls = [];
  let resolveCli;
  view.client.runTeamCli = (args) => {
    cliCalls.push(args);
    return new Promise((resolve) => {
      resolveCli = resolve;
    });
  };
  view.overlayState.query = 'send coder "run tests"';
  const sendBody = findById(
    renderWithGuard(env, () => overlayRegistryMod.renderOverlay(view, env.createCx(), env.theme, state)),
    "ov-omnibar-body",
  );
  sendBody._handlers.key_down({ key: "enter" }, env.createCx());
  await Promise.resolve();
  assert.deepEqual(cliCalls, [
    ["send", "local/t1", "run tests", "--mode", "send", "--kind", "note", "--from", "human", "--json", "--bead", "herdr-12", "--project", "app"],
  ]);
  assert.equal(env.closeOverlayCalls.length, 0, "must not close before team send resolves");
  resolveCli({ ok: true, data: { queued: true, message_id: "m-1" } });
  await env.flushSpawns();
  assert.equal(env.closeOverlayCalls.length, 1);
  assert.equal(env.notifyCalls.at(-1).level, "success");

  // Error keeps overlay open and populates ov.error
  env.closeOverlayCalls.length = 0;
  view.client.runTeamCli = async () => ({ ok: false, error: "hub unavailable" });
  const errBody = findById(
    renderWithGuard(env, () => overlayRegistryMod.renderOverlay(view, env.createCx(), env.theme, state)),
    "ov-omnibar-body",
  );
  errBody._handlers.key_down({ key: "enter" }, env.createCx());
  await env.flushSpawns();
  assert.equal(env.closeOverlayCalls.length, 0);
  assert.equal(view.overlayState.error, "hub unavailable");

  // Open bead, spawn profile on bead, filter project, and apply saved view
  const openBeadSug = omnibarMod.buildOmnibarSuggestions("open herdr-12", state, { liveAgents: env.agents, allTerminals: env.terminals });
  assert.equal(openBeadSug[0].action.type, "open-bead");
  omnibarMod.executeOmnibarAction(view, env.createCx(), openBeadSug[0], { overlayId: "ov-omni-1" });
  assert.equal(env.openOverlayCalls.at(-1).props.overlayKind, "bead-detail");
  assert.equal(env.openOverlayCalls.at(-1).props.beadId, "herdr-12");

  const spawnSug = omnibarMod.buildOmnibarSuggestions("spawn planner on herdr-12", state, { liveAgents: env.agents, allTerminals: env.terminals });
  assert.equal(spawnSug[0].action.type, "spawn");
  assert.equal(spawnSug[0].action.agentSlug, "planner");
  assert.equal(spawnSug[0].action.beadId, "herdr-12");
  omnibarMod.executeOmnibarAction(view, env.createCx(), spawnSug[0], { overlayId: "ov-omni-1" });
  assert.equal(env.openOverlayCalls.at(-1).props.overlayKind, "spawn-agent");
  assert.equal(env.openOverlayCalls.at(-1).props.agentSlug, "planner");
  assert.equal(env.openOverlayCalls.at(-1).props.beadId, "herdr-12");

  const filterSug = omnibarMod.buildOmnibarSuggestions("filter project:app", state, { liveAgents: env.agents, allTerminals: env.terminals });
  assert.equal(filterSug[0].action.type, "filter");
  omnibarMod.executeOmnibarAction(view, env.createCx(), filterSug[0], { overlayId: "ov-omni-1" });
  assert.equal(env.sharedMap.get(SHARED_KEYS.PROJECT), "app");

  const viewSug = omnibarMod.buildOmnibarSuggestions("view App Board", state, { liveAgents: env.agents, allTerminals: env.terminals });
  assert.equal(viewSug[0].action.type, "apply-saved-view");
  omnibarMod.executeOmnibarAction(view, env.createCx(), viewSug[0], { overlayId: "ov-omni-1" });
  assert.equal(env.sharedMap.get(SHARED_KEYS.VIEW), "board");
});

test("3. Overview multi-select and Batch Steer route through team send (FIFO default) with recipient preview and per-target results", async () => {
  const idCtx = helpersMod.buildIdentityContext(
    { core: { id: "A-local", name: "mac-local" } },
    { machines: [{ id: "B-remote", name: "box", state: "connected" }] },
  );
  const env = resetHerdrTestEnv({
    agents: [
      { address: "t1", status: "working", space_name: "Alpha" },
      { address: "box/t2", status: "blocked", space_name: "Beta" },
      { address: "t3", status: "idle", space_name: "Legacy" },
    ],
    terminals: [
      { address: "t1", name: "Alpha", state: "live", status: "working", labels: { "team.agent": "alpha", "team.run": "r-1", "team.bead": "b-1" } },
      { address: "box/t2", name: "Beta", state: "live", status: "blocked", labels: { "team.agent": "beta", "team.run": "r-2" } },
      { address: "t3", name: "Legacy", state: "live", status: "idle", labels: { "team.run": "r-unresolved" } },
    ],
  });
  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: idCtx,
    runs: [
      { id: "r-1", machine: "core:A-local", terminal: "core:A-local/t1", status: "running", agent: "alpha", bead_id: "b-1" },
      { id: "r-2", machine: "core:B-remote", terminal: "core:B-remote/t2", status: "running", agent: "beta" },
      { id: "r-unresolved", machine: "old-host", terminal: "old-host/t3", identity_state: "unresolved", repair_reasons: ["machine:noncanonical"], status: "running" },
    ],
  });

  const panelView = createView("panel", {}, state);
  panelView.overview.loadedOnce = true;

  // Overview multi-select toggle + range + Batch steer button
  const ovTree0 = renderWithGuard(env, () =>
    overviewMod.renderOverview(panelView, env.createCx(), env.theme, state),
  );
  assertNonEchoTooltips(ovTree0, "overview-initial");
  findById(ovTree0, "ov-summary-card-t1")._handlers.click({ modifiers: { control: true } }, env.createCx());
  const ovTree1 = renderWithGuard(env, () =>
    overviewMod.renderOverview(panelView, env.createCx(), env.theme, state),
  );
  findById(ovTree1, "ov-summary-card-t3")._handlers.click({ modifiers: { shift: true } }, env.createCx());
  const ovTree2 = renderWithGuard(env, () =>
    overviewMod.renderOverview(panelView, env.createCx(), env.theme, state),
  );
  assert.equal(collectText(findById(ovTree2, "ov-selected-count")).join(""), "3 selected");
  assertNonEchoTooltips(ovTree2, "overview-selected");

  // Click Batch steer... -> opens batch-steer overlay with 3 targets
  findById(ovTree2, "ov-selected-steer")._handlers.click({}, env.createCx());
  const batchProps = env.openOverlayCalls.at(-1).props;
  assert.equal(batchProps.overlayKind, "batch-steer");
  assert.equal(batchProps.targets.length, 3);

  // Render batch-steer overlay: shows 2 ready + 1 excluded
  env.props = { ...batchProps, overlay: "ov-batch-1" };
  const batchView = createView("overlay", env.props, state);
  const cliArgsLog = [];
  batchView.client.runTeamCli = async (args) => {
    cliArgsLog.push(args);
    if (args[0] === "send" && args[1] === "t1") {
      return { ok: true, data: { queued: true, message_id: "msg-q1" } };
    }
    if (args[0] === "send" && args[1] === "box/t2") {
      return { ok: false, error: "box unreachable" };
    }
    if (args[0] === "assign") {
      return { ok: true, data: { queued: false } };
    }
    return { ok: true, data: {} };
  };

  const batchTree = renderWithGuard(env, () =>
    overlayRegistryMod.renderOverlay(batchView, env.createCx(), env.theme, state),
  );
  assertNonEchoTooltips(batchTree, "batch-steer");
  assert.match(collectText(findById(batchTree, "ov-batch-recipients")).join(" "), /Excluded.*machine:noncanonical/);

  // Click /compact chip and Send
  findById(batchTree, "ov-batch-chip-0")._handlers.click({}, env.createCx());
  const batchTree2 = renderWithGuard(env, () =>
    overlayRegistryMod.renderOverlay(batchView, env.createCx(), env.theme, state),
  );
  findById(batchTree2, "ov-batch-steer-send")._handlers.click({}, env.createCx());
  await env.flushSpawns();

  assert.deepEqual(cliArgsLog, [
    ["send", "t1", "/compact", "--mode", "send", "--kind", "note", "--from", "human", "--json", "--bead", "b-1"],
    ["send", "box/t2", "/compact", "--mode", "send", "--kind", "note", "--from", "human", "--json"],
  ]);
  assert.equal(batchView.overlayState.results.length, 3);
  assert.equal(batchView.overlayState.results[0].status, "queued");
  assert.equal(batchView.overlayState.results[1].status, "failed");
  assert.equal(batchView.overlayState.results[2].status, "excluded");
  assert.equal(env.closeOverlayCalls.length, 0, "keeps results visible");

  const resultsTree = renderWithGuard(env, () =>
    overlayRegistryMod.renderOverlay(batchView, env.createCx(), env.theme, state),
  );
  assert.match(collectText(findById(resultsTree, "ov-batch-steer-result-0")).join(" "), /Queued.*Alpha.*msg-q1/);
  assert.match(collectText(findById(resultsTree, "ov-batch-steer-result-1")).join(" "), /Failed.*Beta.*box unreachable/);
  assert.match(collectText(findById(resultsTree, "ov-batch-steer-result-2")).join(" "), /Excluded.*Legacy.*machine:noncanonical/);

  // Reassign bead invokes team assign
  cliArgsLog.length = 0;
  batchSteerMod.reassignBatchViaTeamAssign(batchView, env.createCx(), batchProps.targets, "b-99", { mode: "send" });
  await env.flushSpawns();
  assert.deepEqual(cliArgsLog, [
    ["assign", "alpha", "b-99", "--mode", "send", "--json"],
    ["assign", "beta", "b-99", "--mode", "send", "--json"],
  ]);

  // checking() is a no-op
  cliArgsLog.length = 0;
  env.checking = true;
  batchSteerMod.sendBatchViaTeamSend(batchView, env.createCx(), batchProps.targets, "/status");
  await env.flushSpawns();
  assert.equal(cliArgsLog.length, 0);
});

test("4. Saved Views capture, apply cross-role panel filters, bind to team.saved-view-1..3, and manage via overlay", () => {
  const env = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "saved-views", overlay: "ov-sv-1" },
  });
  const state = makeBaseState({
    beads: [{ id: "b-1", title: "Task", status: "open", labels: ["project:alpha"] }],
  });
  const panelView = createView("panel", {}, state);
  panelView.board.filter = "asks_me";
  panelView.board.viewMode = "list";
  env.sharedMap.set(SHARED_KEYS.VIEW, "board");
  env.sharedMap.set(SHARED_KEYS.PROJECT, "alpha");
  env.sharedMap.set(SHARED_KEYS.MACHINE_FILTER, "box");
  env.sharedMap.set(SHARED_KEYS.ATTENTION_FIRST, true);

  const snap = helpersMod.captureCurrentViewSnapshot("Alpha Triage", panelView);
  assert.equal(snap.view, "board");
  assert.equal(snap.project, "alpha");
  assert.equal(snap.machine, "box");
  assert.equal(snap.filters.boardFilter, "asks_me");
  assert.equal(snap.filters.boardViewMode, "list");
  assert.equal(snap.filters.attentionFirst, true);

  // Render saved-views overlay, save a view, apply it via slot #1, and delete it
  const ovView = createView("overlay", env.props, state);
  ovView.overlayState.nameText = "My Saved";
  const svTree0 = renderWithGuard(env, () =>
    overlayRegistryMod.renderOverlay(ovView, env.createCx(), env.theme, state),
  );
  assertNonEchoTooltips(svTree0, "saved-views-empty");
  findById(svTree0, "ov-saved-view-save")._handlers.click({}, env.createCx());
  assert.equal(helpersMod.getSavedViews().length, 1);

  // Reset shared filters, then invoke team.saved-view-1 command from sidebar
  env.sharedMap.set(SHARED_KEYS.VIEW, "room");
  env.sharedMap.set(SHARED_KEYS.PROJECT, SENTINELS.FILTER_ALL);
  env.sharedMap.set(SHARED_KEYS.MACHINE_FILTER, SENTINELS.FILTER_ALL);
  helpersMod.upsertSavedView(snap);
  // Slot #1 is "My Saved" (board); apply slot #2 ("Alpha Triage")
  const sbView = createView("sidebar", {}, state);
  lifecycleMod.handleSidebarCommand("saved-view-2", sbView, env.createCx());
  assert.equal(env.sharedMap.get(SHARED_KEYS.VIEW), "board");
  assert.equal(env.sharedMap.get(SHARED_KEYS.PROJECT), "alpha");
  assert.equal(env.sharedMap.get(SHARED_KEYS.MACHINE_FILTER), "box");

  // Panel render consumes PENDING_VIEW_FILTERS cleanly without render set_value()
  panelView.board.filter = "all";
  panelView.board.viewMode = "board";
  const panelRoot = new TeamMod();
  const prevChecking = env.checking;
  const prevProps = env.props;
  env.checking = true;
  env.props = { role: "panel" };
  panelRoot.init(env.props, env.createCx());
  env.checking = prevChecking;
  env.props = prevProps;
  panelRoot.client.state = state;
  panelRoot.client.snapshot = () => state;
  renderWithGuard(env, () => panelRoot.render(env.createCx()));
  assert.equal(panelRoot.board.filter, "asks_me");
  assert.equal(panelRoot.board.viewMode, "list");

  // Delete saved view in overlay
  const svTree1 = renderWithGuard(env, () =>
    overlayRegistryMod.renderOverlay(ovView, env.createCx(), env.theme, state),
  );
  assertNonEchoTooltips(svTree1, "saved-views-populated");
  findById(svTree1, "ov-saved-view-delete-0")._handlers.click({}, env.createCx());
  assert.equal(helpersMod.getSavedViews().length, 1);
});

test("5. Escalation Rules evaluate quiet hours, snooze, sound+toast (>5m), outbound webhook (>15m), and floating attention counter", async () => {
  // 5a. Quiet hours overnight wrap (22:00 - 08:00) and same-day window (12:00 - 13:30)
  const qhOvernight = { enabled: true, start: "22:00", end: "08:00", allowCritical: true };
  assert.equal(helpersMod.isWithinQuietHours(qhOvernight, new Date(2026, 11, 2, 23, 30)), true);
  assert.equal(helpersMod.isWithinQuietHours(qhOvernight, new Date(2026, 11, 2, 7, 59)), true);
  assert.equal(helpersMod.isWithinQuietHours(qhOvernight, new Date(2026, 11, 2, 8, 0)), false);
  assert.equal(helpersMod.isWithinQuietHours(qhOvernight, new Date(2026, 11, 2, 14, 0)), false);
  const qhSameDay = { enabled: true, start: "12:00", end: "13:30", allowCritical: false };
  assert.equal(helpersMod.isWithinQuietHours(qhSameDay, new Date(2026, 11, 2, 12, 30)), true);
  assert.equal(helpersMod.isWithinQuietHours(qhSameDay, new Date(2026, 11, 2, 13, 30)), false);

  // 5b. Rule evaluation: blocked > 5m -> sound_toast, > 15m -> webhook, cooldown, quiet hours, snooze
  const nowMs = Date.UTC(2026, 11, 2, 14, 0, 0);
  const cfg = {
    enabled: true,
    quietHours: { enabled: false, start: "22:00", end: "08:00", allowCritical: true },
    rules: [
      { id: "r-toast", name: "Blocked >5m", enabled: true, categories: ["decide"], maxPriority: 1, minAgeSec: 300, action: "sound_toast", cooldownSec: 300 },
      { id: "r-wh", name: "Stale >15m", enabled: true, categories: ["decide"], maxPriority: 1, minAgeSec: 900, action: "webhook", cooldownSec: 900, webhookUrl: "https://hooks.example.com/alert" },
    ],
  };
  const items = [
    { key: "question:q1", kind: "question", category: "decide", priorityNum: 1, timestampMs: nowMs - 1000 * 1000, beadId: "b-1" }, // 16.6m old
    { key: "question:q2", kind: "question", category: "decide", priorityNum: 0, timestampMs: nowMs - 400 * 1000, beadId: "b-2" },  // 6.6m old P0
    { key: "question:q3", kind: "question", category: "decide", priorityNum: 2, timestampMs: nowMs - 1000 * 1000, beadId: "b-3" }, // P2 ignored by maxPriority 1
  ];
  const firedMap = new Map();
  const res1 = helpersMod.evaluateEscalationRules(items, cfg, { nowMs, nowDate: new Date(2026, 11, 2, 14, 0), lastFiredMap: firedMap });
  assert.equal(res1.alerts.length, 3); // q1: r-toast + r-wh; q2: r-toast
  // Re-evaluating within cooldown produces 0 alerts
  const resCooldown = helpersMod.evaluateEscalationRules(items, cfg, { nowMs: nowMs + 60_000, nowDate: new Date(2026, 11, 2, 14, 1), lastFiredMap: firedMap });
  assert.equal(resCooldown.alerts.length, 0);

  // Quiet hours suppresses P1 but allows P0 when allowCritical=true
  const qhCfg = { ...cfg, quietHours: { enabled: true, start: "22:00", end: "08:00", allowCritical: true } };
  const resQh = helpersMod.evaluateEscalationRules(items, qhCfg, {
    nowMs,
    nowDate: new Date(2026, 11, 2, 23, 0),
    lastFiredMap: new Map(),
  });
  assert.deepEqual(resQh.alerts.map((a) => a.item.key), ["question:q2"]);

  // Global snooze suppresses everything (including P0)
  const resGlobalSnooze = helpersMod.evaluateEscalationRules(items, cfg, {
    nowMs,
    globalSnoozeUntil: nowMs + 600_000,
    lastFiredMap: new Map(),
  });
  assert.equal(resGlobalSnooze.globallySnoozed, true);
  assert.equal(resGlobalSnooze.alerts.length, 0);

  // Per-item snooze suppresses only snoozed item
  const resItemSnooze = helpersMod.evaluateEscalationRules(items, cfg, {
    nowMs,
    snoozedMap: { "question:q1": nowMs + 600_000 },
    lastFiredMap: new Map(),
  });
  assert.deepEqual(resItemSnooze.alerts.map((a) => a.item.key), ["question:q2"]);

  // 5c. runSidebarEscalations fires sound + toast + outbound webhook POST via fetch
  const env = resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  const fetchPosts = [];
  globalThis.fetch = async (url, init) => {
    fetchPosts.push({ url, method: init?.method, body: JSON.parse(init?.body || "{}") });
    return { ok: true, status: 200, text: async () => "{}" };
  };
  try {
    const sbView = createView("sidebar", {}, makeBaseState());
    helpersMod.saveEscalationConfig(cfg);
    const stateSynced = makeBaseState({
      hasSynced: true,
      questions: [{ id: "q1", bead_id: "b-1", agent: "coder", question: "Need decision", status: "open", created_at: new Date(nowMs - 1000 * 1000).toISOString() }],
      beads: [{ id: "b-1", title: "Critical bug", status: "in_progress", priority: 1, labels: ["stage:needs-human"] }],
    });
    const attItems = helpersMod.collectAttentionItems(stateSynced, [], []);
    helpersMod.runSidebarEscalations(sbView, stateSynced, attItems, env.createCx(), { nowMs });
    await env.flushSpawns();
    assert.equal(env.notifyCalls.length, 1);
    assert.equal(env.playSoundCalls.length, 1);
    assert.equal(fetchPosts.length, 1);
    assert.equal(fetchPosts[0].url, "https://hooks.example.com/alert");
    assert.equal(fetchPosts[0].body.event, "herdr.escalation");
    assert.equal(fetchPosts[0].body.item.bead_id, "b-1");
  } finally {
    globalThis.fetch = origFetch;
  }

  // 5d. Config Escalation Card & Floating Attention Counter window & Inbox Queue controls render cleanly with tooltips and zero render set_value()
  const envUi = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "attention-counter", overlay: "ov-win-1" },
  });
  const uiState = makeBaseState({
    questions: [{ id: "q1", bead_id: "b-1", agent: "coder", question: "Approve?", status: "open" }],
  });
  const cfgView = createView("panel", {}, uiState);
  const cfgTree = renderWithGuard(envUi, () =>
    configMod.renderConfig(cfgView, envUi.createCx(), envUi.theme, uiState),
  );
  assert.ok(findById(cfgTree, "config-card-escalations"));
  assertNonEchoTooltips(cfgTree, "config-with-escalations");

  // Save valid quiet hours & global snooze
  cfgView.cfg.escalation.quietEnabled = true;
  cfgView.cfg.escalation.quietStartVal = "22:00";
  cfgView.cfg.escalation.quietEndVal = "07:00";
  assert.equal(escCardMod.saveEscalationEditor(cfgView.cfg.escalation, envUi.createCx()), true);
  assert.equal(helpersMod.getEscalationConfig().quietHours.end, "07:00");

  // Floating attention counter window
  const winView = createView("overlay", envUi.props, uiState);
  const winTree = renderWithGuard(envUi, () =>
    overlayRegistryMod.renderOverlay(winView, envUi.createCx(), envUi.theme, uiState),
  );
  assert.equal(collectText(findById(winTree, "ov-attention-counter-count")).join(""), "1");
  assertNonEchoTooltips(winTree, "attention-counter-window");
  findById(winTree, "ov-attention-counter-snooze")._handlers.click({}, envUi.createCx());
  assert.equal(helpersMod.isGloballySnoozed(), true);

  // Inbox renders Pause/Wake & Rules & Counter buttons with tooltips
  const ibTree = renderWithGuard(envUi, () =>
    inboxMod.renderInbox(cfgView, envUi.createCx(), envUi.theme, uiState),
  );
  assert.ok(findById(ibTree, "inbox-queue-global-snooze"));
  assert.ok(findById(ibTree, "inbox-queue-rules-btn"));
  assert.ok(findById(ibTree, "inbox-queue-counter-btn"));
  assertNonEchoTooltips(ibTree, "inbox-escalation-controls");
});

test("6. Overview preserves Budget Radar chips alongside multi-select selection and Batch Steer in Cards and Rows modes", async () => {
  const idCtx = helpersMod.buildIdentityContext(
    { core: { id: "A-local", name: "mac-local" } },
    { machines: [] },
  );
  const env = resetHerdrTestEnv({
    agents: [
      { address: "t1", status: "working", space_name: "Alpha" },
      { address: "t2", status: "idle", space_name: "Beta" },
    ],
    terminals: [
      {
        address: "t1",
        name: "Alpha",
        state: "live",
        status: "working",
        turn: 24,
        labels: { "team.agent": "alpha", "team.run": "r-1", "team.bead": "b-1" },
      },
      {
        address: "t2",
        name: "Beta",
        state: "live",
        status: "idle",
        turn: 2,
        labels: { "team.agent": "beta", "team.run": "r-2" },
      },
    ],
  });
  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: idCtx,
    runs: [
      {
        id: "r-1",
        machine: "core:A-local",
        terminal: "core:A-local/t1",
        status: "running",
        agent: "alpha",
        bead_id: "b-1",
        hops: 16,
        max_hops: 20,
        started_at: new Date(Date.now() - 45 * 60 * 1000).toISOString(),
      },
    ],
  });
  const panelView = createView("panel", {}, state);
  panelView.overview.loadedOnce = true;

  // Cards mode: select t1 and verify both Budget Radar chips and selection badge appear
  const cardTree0 = renderWithGuard(env, () =>
    overviewMod.renderOverview(panelView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(cardTree0, "ov-budget-turns-t1"));
  assert.ok(findById(cardTree0, "ov-budget-hops-t1"));
  assert.ok(findById(cardTree0, "ov-budget-suggest-t1"));
  findById(cardTree0, "ov-summary-card-t1")._handlers.click({ modifiers: { control: true } }, env.createCx());

  const cardTree1 = renderWithGuard(env, () =>
    overviewMod.renderOverview(panelView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(cardTree1, "ov-summary-selected-t1"));
  assert.ok(findById(cardTree1, "ov-budget-suggest-t1"));
  assert.ok(findById(cardTree1, "ov-selected-steer"));
  assertNonEchoTooltips(cardTree1, "overview-cards-budget-and-select");

  // Rows mode: also renders both Budget Radar chip and selection badge
  panelView.overview.viewMode = "rows";
  const rowTree = renderWithGuard(env, () =>
    overviewMod.renderOverview(panelView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(rowTree, "ov-summary-selected-t1"));
  assert.ok(findById(rowTree, "ov-budget-t1"));
  assertNonEchoTooltips(rowTree, "overview-rows-budget-and-select");
});

test("7. Escalation Rules validation rejects malformed quiet hours, bounds, and non-http webhook URLs", () => {
  const env = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "escalation-rules", overlay: "ov-esc-val" },
  });
  const state = makeBaseState();
  const escView = createView("overlay", env.props, state);
  const escTree = renderWithGuard(env, () =>
    overlayRegistryMod.renderOverlay(escView, env.createCx(), env.theme, state),
  );
  assertNonEchoTooltips(escTree, "escalation-rules-overlay");

  const ed = escView.overlayState.editor;
  ed.quietEnabled = true;
  ed.quietStartVal = "25:99";
  assert.equal(escCardMod.saveEscalationEditor(ed, env.createCx()), false);
  assert.match(ed.error, /HH:MM/);

  ed.quietStartVal = "22:00";
  ed.quietEndVal = "08:00";
  ed.r0MinAgeMinVal = "0";
  assert.equal(escCardMod.saveEscalationEditor(ed, env.createCx()), false);
  assert.match(ed.error, /between 1 and 1440/);

  ed.r0MinAgeMinVal = "5";
  ed.r1Enabled = true;
  ed.r1WebhookUrlVal = "ftp://bad.example.com";
  assert.equal(escCardMod.saveEscalationEditor(ed, env.createCx()), false);
  assert.match(ed.error, /http:\/\/ or https:\/\//);

  ed.r1WebhookUrlVal = "https://hooks.example.com/ok";
  assert.equal(escCardMod.saveEscalationEditor(ed, env.createCx()), true);
  assert.equal(ed.error, "");
  assert.equal(helpersMod.getEscalationConfig().rules[1].webhookUrl, "https://hooks.example.com/ok");
});

test("8. Omnibar handles stop, filter machine, snooze/wake, and Sidebar Views dropdown applies saved views", () => {
  const env = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "omnibar", overlay: "ov-omni-2" },
    agents: [{ address: "box/t2", status: "idle", space_name: "Reviewer" }],
    terminals: [{ address: "box/t2", name: "Reviewer", state: "live", status: "idle", labels: { "team.agent": "reviewer" } }],
    machines: [{ name: "box", layout: "ready" }],
  });
  const state = makeBaseState();
  helpersMod.upsertSavedView({ name: "Box Overview", view: "overview", project: "all", machine: "box", filters: { overviewFilter: "needs_you" } });

  const view = createView("overlay", env.props, state);
  const stopSug = omnibarMod.buildOmnibarSuggestions("stop reviewer", state, {
    liveAgents: env.agents,
    allTerminals: env.terminals,
    connectedMachines: env.machines,
  });
  assert.equal(stopSug[0].action.type, "stop-agent");
  omnibarMod.executeOmnibarAction(view, env.createCx(), stopSug[0], { overlayId: "ov-omni-2" });
  assert.equal(env.openOverlayCalls.at(-1).props.overlayKind, "confirm-agent-exit");

  const machSug = omnibarMod.buildOmnibarSuggestions("filter machine:box", state, {
    liveAgents: env.agents,
    allTerminals: env.terminals,
    connectedMachines: env.machines,
  });
  assert.equal(machSug[0].action.type, "filter");
  omnibarMod.executeOmnibarAction(view, env.createCx(), machSug[0], { overlayId: "ov-omni-2" });
  assert.equal(env.sharedMap.get(SHARED_KEYS.MACHINE_FILTER), "box");

  const snoozeSug = omnibarMod.buildOmnibarSuggestions("snooze 30", state);
  omnibarMod.executeOmnibarAction(view, env.createCx(), snoozeSug[0], { overlayId: "ov-omni-2" });
  assert.equal(helpersMod.isGloballySnoozed(), true);

  const wakeSug = omnibarMod.buildOmnibarSuggestions("wake", state);
  omnibarMod.executeOmnibarAction(view, env.createCx(), wakeSug[0], { overlayId: "ov-omni-2" });
  assert.equal(helpersMod.isGloballySnoozed(), false);

  // Sidebar renders Views: dropdown with saved view entry
  const sbView = createView("sidebar", {}, state);
  sbView.sidebarSavedViewsMenuOpen = true;
  const sbTree = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(sbTree, "team-saved-views-dropdown"));
  assert.ok(collectText(sbTree).some((txt) => txt.includes("Box Overview")));
});
