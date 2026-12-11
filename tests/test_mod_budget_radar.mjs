import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  tomlMod,
  helpersMod,
  sidebarMod,
  roomMod,
  overviewMod,
  tempsMod,
  lifecycleMod,
  findById,
  collectText,
  lastTooltip,
  assertNonEchoTooltips,
  renderWithGuard,
  makeTestIdentityCtx,
  makeBaseState as _makeBaseState,
} from "./_mod_test_helpers.mjs";

function makeBaseState(overrides = {}) {
  return _makeBaseState({
    hubSettings: { max_concurrent_runs: 8, active_runs: 1, active_temp_runs: 1 },
    identityStatus: "ready",
    identityContext: makeTestIdentityCtx(""),
    ...overrides,
  });
}

function createFullView(role, state, cliImpl = async () => ({ ok: true, data: { sent: true, queued: false } })) {
  const view = {
    role,
    bumpCount: 0,
    forceRefreshCount: 0,
    refreshing: false,
    drawerBeadId: "",
    drawerBeadDetail: null,
    drawerDiffRunId: "",
    drawerDiff: null,
    drawerLoading: false,
    drawerBusy: false,
    drawerError: "",
    client: {
      snapshot: () => state,
      runTeamCli: cliImpl,
      getFleetSummaries: async () => ({ ok: true, data: { items: [] } }),
      inspectRunDiff: async () => ({ commitCount: 0, base_commit: "abc1234", dirty: false }),
      getBead: async () => ({}),
    },
    bumpRefresh() {
      view.bumpCount += 1;
    },
    forceRefresh() {
      view.forceRefreshCount += 1;
    },
    syncRoomDrawerTarget() {},
    submitComposer(cx) {
      roomMod.submitRoomComposer(view, cx, state);
    },
  };
  lifecycleMod.initSidebarState(view);
  lifecycleMod.initComposerState(view);
  lifecycleMod.initDrawerState(view);
  lifecycleMod.initPanelState(view);
  return view;
}

test("1. computeAgentBudget evaluates turns, runtime, hops, future usage placeholders, and threshold suggestions", () => {
  const nowMs = Date.parse("2026-12-01T12:00:00Z");

  // Healthy run well below thresholds
  const okBudget = helpersMod.computeAgentBudget(
    {
      turn: 8,
      run: {
        id: "r-ok",
        status: "running",
        started_at: "2026-12-01T11:48:00Z", // 12m
        hops: 3,
        max_hops: 20,
      },
    },
    { nowMs },
  );
  assert.equal(okBudget.turns, 8);
  assert.equal(okBudget.runtimeSec, 720);
  assert.equal(okBudget.runtimeLabel, "12m");
  assert.equal(okBudget.hops, 3);
  assert.equal(okBudget.maxHops, 20);
  assert.equal(okBudget.hopsLabel, "3/20");
  assert.equal(okBudget.tokens, null);
  assert.equal(okBudget.contextPct, null);
  assert.equal(okBudget.costUsd, null);
  assert.equal(okBudget.usageAvailable, false);
  assert.equal(okBudget.level, "ok");
  assert.equal(okBudget.primarySuggestion, null);
  assert.equal(okBudget.compactText, "8t \u00b7 12m \u00b7 3/20h");
  assert.ok(okBudget.tooltip.includes("pending per-harness usage parsers"));

  // Turn warning -> suggest /compact
  const turnWarn = helpersMod.computeAgentBudget(
    {
      turn: 24,
      run: {
        id: "r-tw",
        status: "running",
        started_at: "2026-12-01T11:50:00Z", // 10m
        hops: 2,
        max_hops: 20,
      },
    },
    { nowMs },
  );
  assert.equal(turnWarn.turnsLevel, "warn");
  assert.equal(turnWarn.level, "warn");
  assert.equal(turnWarn.suggestCompact, true);
  assert.equal(turnWarn.primarySuggestion, "compact");
  assert.equal(turnWarn.suggestionLabel, "Suggest /compact");

  // Runtime high (65m) -> suggest handoff
  const rtHigh = helpersMod.computeAgentBudget(
    {
      turn: 10,
      run: {
        id: "r-rt",
        status: "running",
        started_at: "2026-12-01T10:55:00Z", // 65m
        hops: 1,
        max_hops: 20,
      },
    },
    { nowMs },
  );
  assert.equal(rtHigh.runtimeLevel, "high");
  assert.equal(rtHigh.runtimeLabel, "1h5m");
  assert.equal(rtHigh.level, "high");
  assert.equal(rtHigh.suggestHandoff, true);
  assert.equal(rtHigh.primarySuggestion, "handoff");
  assert.equal(rtHigh.suggestionLabel, "Suggest handoff");

  // Hops near/at cap -> suggest handoff
  const hopWarn = helpersMod.computeAgentBudget(
    {
      turn: 5,
      run: {
        id: "r-hw",
        status: "running",
        started_at: "2026-12-01T11:55:00Z",
        hops: 15,
        max_hops: 20,
      },
    },
    { nowMs },
  );
  assert.equal(hopWarn.hopsLevel, "warn");
  assert.equal(hopWarn.level, "warn");
  assert.equal(hopWarn.primarySuggestion, "handoff");

  const hopCap = helpersMod.computeAgentBudget(
    {
      turn: 5,
      run: {
        id: "r-hc",
        status: "running",
        started_at: "2026-12-01T11:55:00Z",
        hops: 20,
        max_hops: 20,
      },
    },
    { nowMs },
  );
  assert.equal(hopCap.hopsLevel, "high");
  assert.equal(hopCap.level, "high");
  assert.equal(hopCap.primarySuggestion, "handoff");

  // Standalone terminal with no run and unlimited hops (max_hops: 0)
  const standalone = helpersMod.computeAgentBudget({ turn: 4 }, { nowMs });
  assert.equal(standalone.hasRun, false);
  assert.equal(standalone.runtimeSec, null);
  assert.equal(standalone.hops, null);
  assert.equal(standalone.level, "ok");
  assert.equal(standalone.compactText, "4t");

  const unlimited = helpersMod.computeAgentBudget(
    { turn: 2, run: { status: "running", hops: 25, max_hops: 0, started_at: "2026-12-01T11:58:00Z" } },
    { nowMs },
  );
  assert.equal(unlimited.hopsLevel, "ok");
  assert.equal(unlimited.hopsLabel, "25");

  // Custom config thresholds override defaults
  const custom = helpersMod.computeAgentBudget(
    { turn: 10 },
    { nowMs, state: { config: { budget: { turns_warn: 8, turns_high: 15 } } } },
  );
  assert.equal(custom.turnsLevel, "warn");
  assert.equal(custom.primarySuggestion, "compact");
});

test("2. Sidebar cards, Room header/composer/drawer, Overview, and Temps surface budget radar and execute /compact and handoff", async () => {
  const now = Date.now();
  const started45mAgo = new Date(now - 45 * 60 * 1000).toISOString();
  const started10mAgo = new Date(now - 10 * 60 * 1000).toISOString();

  const env = resetHerdrTestEnv({
    terminals: [
      {
        address: "local/t-lead",
        name: "lead",
        state: "live",
        status: "idle",
        turn: 26,
        labels: { "team.agent": "lead-agent", "team.lead": "1", "team.project": "alpha" },
      },
      {
        address: "local/t-worker",
        name: "worker",
        state: "live",
        status: "working",
        turn: 24,
        labels: {
          "team.agent": "coder",
          "team.bead": "bd-1",
          "team.run": "run-worker",
          "team.project": "alpha",
          "team.parent": "local/t-lead",
        },
      },
      {
        address: "local/t-solo",
        name: "solo",
        state: "live",
        status: "working",
        turn: 12,
        labels: {
          "team.agent": "coder",
          "team.bead": "bd-2",
          "team.run": "run-solo",
        },
      },
      {
        address: "local/t-unlinked",
        name: "unlinked",
        state: "live",
        status: "idle",
        turn: 9,
        labels: {
          "team.agent": "coder",
          "team.project": "alpha",
        },
      },
    ],
    agents: [
      { address: "local/t-lead", status: "idle", space_name: "Lead" },
      { address: "local/t-worker", status: "working", space_name: "Worker" },
      { address: "local/t-solo", status: "working", space_name: "Solo" },
      { address: "local/t-unlinked", status: "idle", space_name: "Unlinked" },
    ],
    focused: { agent: "local/t-worker", terminal: "local/t-worker" },
  });

  const state = makeBaseState({
    beads: [
      { id: "bd-1", title: "Fix parser", status: "in_progress", labels: ["project:alpha"] },
      { id: "bd-2", title: "Check solo", status: "in_progress", labels: [] },
    ],
    agentProfiles: [
      { slug: "lead-agent", display_name: "Floor Lead", harness: "claude", model: "sonnet", role: "Orchestrator" },
      { slug: "coder", display_name: "Coder", harness: "pi", model: "gpt-6", role: "Implementer" },
    ],
    runs: [
      {
        id: "run-worker",
        bead_id: "bd-1",
        agent: "coder",
        machine: "core:A-local",
        terminal: "core:A-local/t-worker",
        lead_addr: "core:A-local/t-lead",
        project: "alpha",
        status: "running",
        hops: 16,
        max_hops: 20,
        started_at: started45mAgo,
      },
      {
        id: "run-solo",
        bead_id: "bd-2",
        agent: "coder",
        machine: "core:A-local",
        terminal: "core:A-local/t-solo",
        status: "running",
        hops: 2,
        max_hops: 20,
        started_at: started10mAgo,
      },
    ],
  });

  const cliCalls = [];
  const sbView = createFullView("sidebar", state, async (args) => {
    cliCalls.push(args);
    return { ok: true, data: { sent: true, queued: false } };
  });

  // 2a. Sidebar renders budget badges for threshold-crossed lead & worker, and compact text for solo
  const sbTree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  const workerBudgetPill = findById(sbTree, "team-agent-budget-local/t-worker");
  assert.ok(workerBudgetPill, "expected worker card budget pill when threshold crossed");
  const workerPillText = collectText(workerBudgetPill).join(" ");
  assert.ok(workerPillText.includes("24t"), `expected turns in worker pill, got ${workerPillText}`);
  assert.ok(workerPillText.includes("16/20h"), `expected hops in worker pill, got ${workerPillText}`);
  assert.ok(workerPillText.includes("handoff"), `expected handoff suggestion, got ${workerPillText}`);

  const leadBudgetPill = findById(sbTree, "team-agent-budget-local/t-lead");
  assert.ok(leadBudgetPill, "expected lead budget pill when lead turns >= 20");
  assert.ok(collectText(leadBudgetPill).join(" ").includes("/compact"));

  const soloCard = findById(sbTree, "team-agent-card-local/t-solo");
  assert.equal(soloCard._children.length, 2, "bead-bound standalone card is strictly 2 lines");
  const soloText = collectText(soloCard).join(" ");
  assert.ok(soloText.includes("bd-2") && soloText.includes("Check solo"));
  const soloTip = soloCard._calls.find(([m]) => m === "tooltip")?.[1]?.[0] || "";
  assert.ok(soloTip.includes("Turns: 12"), `expected turns in solo tooltip, got ${soloTip}`);
  assert.ok(soloTip.includes("Hops: 2/20"), `expected hops in solo tooltip, got ${soloTip}`);

  const unlinkedCard = findById(sbTree, "team-agent-card-local/t-unlinked");
  assert.equal(unlinkedCard._children.length, 2, "unlinked standalone card is strictly 2 lines");
  const unlinkedText = collectText(unlinkedCard).join(" ");
  assert.ok(unlinkedText.includes("turn 9"), `expected subtle turn 9 on unlinked standalone card, got ${unlinkedText}`);
  assertNonEchoTooltips(sbTree, "sidebar-budget");

  // 2b. Room header shows budget chip and Room composer shows threshold banner with /compact, Request handoff, Dismiss
  const rmHdrView = createFullView("room-header", state);
  const hdrTree = renderWithGuard(env, () => roomMod.renderRoomHeader(rmHdrView, env.createCx(), env.theme, state));
  const hdrChip = findById(hdrTree, "room-hdr-budget-chip");
  assert.ok(hdrChip, "expected room-hdr-budget-chip");
  const hdrChipText = collectText(hdrChip).join(" ");
  assert.ok(hdrChipText.includes("24t") && hdrChipText.includes("16/20h") && hdrChipText.includes("handoff"));
  assertNonEchoTooltips(hdrTree, "room-header-budget");

  const rmCompView = createFullView("room-composer", state, async (args) => {
    cliCalls.push(args);
    return { ok: true, data: { sent: false, queued: true } };
  });
  const compTree = renderWithGuard(env, () => roomMod.renderRoomComposer(rmCompView, env.createCx(), env.theme, state));
  const banner = findById(compTree, "room-budget-banner");
  assert.ok(banner, "expected room-budget-banner when threshold crossed");
  assert.ok(findById(compTree, "room-budget-compact"));
  assert.ok(findById(compTree, "room-budget-handoff"));
  assert.ok(findById(compTree, "room-budget-dismiss"));
  assertNonEchoTooltips(compTree, "room-composer-budget");

  // Clicking Send /compact dispatches team send with /compact and records queued status + auto-dismisses
  findById(compTree, "room-budget-compact")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(cliCalls.length, 1);
  assert.equal(cliCalls[0][0], "send");
  assert.equal(cliCalls[0][1], "local/t-worker");
  assert.equal(cliCalls[0][2], "/compact");
  assert.ok(cliCalls[0].includes("--bead") && cliCalls[0].includes("bd-1"));
  assert.ok(rmCompView.composerStatus.includes("Queued /compact"));
  const compAfterCompact = renderWithGuard(env, () => roomMod.renderRoomComposer(rmCompView, env.createCx(), env.theme, state));
  assert.equal(findById(compAfterCompact, "room-budget-banner"), null, "banner dismisses after successful action");

  // Reset dismissal and test Request handoff + Dismiss
  rmCompView.budgetDismissedByKey = {};
  const compTree2 = renderWithGuard(env, () => roomMod.renderRoomComposer(rmCompView, env.createCx(), env.theme, state));
  findById(compTree2, "room-budget-handoff")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(cliCalls.length, 2);
  assert.equal(cliCalls[1][2], helpersMod.HANDOFF_SUGGESTION_PROMPT);

  rmCompView.budgetDismissedByKey = {};
  const compTree3 = renderWithGuard(env, () => roomMod.renderRoomComposer(rmCompView, env.createCx(), env.theme, state));
  findById(compTree3, "room-budget-dismiss")._handlers.click({}, env.createCx());
  const compAfterDismiss = renderWithGuard(env, () => roomMod.renderRoomComposer(rmCompView, env.createCx(), env.theme, state));
  assert.equal(findById(compAfterDismiss, "room-budget-banner"), null);

  // 2c. Room Drawer Agent tab shows budget radar card & actions
  env.sharedMap.set("team.drawerTab", "agent");
  const drawerView = createFullView("room-drawer", state, async (args) => {
    cliCalls.push(args);
    return { ok: true, data: { sent: true, queued: false } };
  });
  const drawerTree = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
  await env.flushSpawns();
  const drawerTree2 = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
  assert.ok(findById(drawerTree2, "room-drawer-agent-budget"));
  assert.ok(collectText(findById(drawerTree2, "room-drawer-budget-turns")).join("").includes("24"));
  assert.ok(collectText(findById(drawerTree2, "room-drawer-budget-hops")).join("").includes("16/20"));
  assert.ok(findById(drawerTree2, "room-drawer-budget-compact"));
  assert.ok(findById(drawerTree2, "room-drawer-budget-handoff"));
  assertNonEchoTooltips(drawerTree2, "room-drawer-agent-budget");

  // 2d. Fleet Overview Cards & Rows show budget chips and clickable suggestion
  const ovView = createFullView("panel", state, async (args) => {
    cliCalls.push(args);
    return { ok: true, data: { sent: true, queued: false } };
  });
  ovView.overview.loadedOnce = true;
  const ovCardTree = renderWithGuard(env, () => overviewMod.renderOverview(ovView, env.createCx(), env.theme, state));
  assert.ok(findById(ovCardTree, "ov-budget-turns-local/t-worker"));
  assert.ok(findById(ovCardTree, "ov-budget-runtime-local/t-worker"));
  assert.ok(findById(ovCardTree, "ov-budget-hops-local/t-worker"));
  const ovSuggest = findById(ovCardTree, "ov-budget-suggest-local/t-worker");
  assert.ok(ovSuggest);
  assertNonEchoTooltips(ovCardTree, "overview-cards-budget");

  ovSuggest._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(cliCalls.length, 3);
  assert.equal(cliCalls[2][1], "local/t-worker");
  assert.equal(cliCalls[2][2], helpersMod.HANDOFF_SUGGESTION_PROMPT);

  ovView.overview.viewMode = "rows";
  const ovRowTree = renderWithGuard(env, () => overviewMod.renderOverview(ovView, env.createCx(), env.theme, state));
  assert.ok(findById(ovRowTree, "ov-budget-local/t-worker"));
  assertNonEchoTooltips(ovRowTree, "overview-rows-budget");

  // 2e. Temps shows turns, hops, and threshold suggestion pill
  const tpView = createFullView("panel", state);
  const tpTree = renderWithGuard(env, () => tempsMod.renderTemps(tpView, env.createCx(), env.theme, state));
  const tpWorkerCard = findById(tpTree, "temps-run-run-worker");
  const tpTexts = collectText(tpWorkerCard).join(" ");
  assert.ok(tpTexts.includes("turns: 24"), `expected turns in Temps card, got ${tpTexts}`);
  assert.ok(tpTexts.includes("hops: 16/20"), `expected hops in Temps card, got ${tpTexts}`);
  assert.ok(findById(tpTree, "temps-budget-run-worker"));
  assertNonEchoTooltips(tpTree, "temps-budget");

  // 2f. checking() prevents sendBudgetSuggestion from dispatching
  env.checking = true;
  const callsBeforeCheck = cliCalls.length;
  const blockedRes = helpersMod.sendBudgetSuggestion(rmCompView, env.createCx(), state, { address: "local/t-worker" }, "compact");
  assert.equal(blockedRes, false);
  await env.flushSpawns();
  assert.equal(cliCalls.length, callsBeforeCheck);
  env.checking = false;
});
