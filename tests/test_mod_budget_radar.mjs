import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  tomlMod,
  clientMod,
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

test("3. computeAgentBudget warns on context_pct 72.4 with singular compaction tooltip and /compact suggestion", () => {
  const nowMs = Date.parse("2026-12-01T12:00:00Z");
  const budget = helpersMod.computeAgentBudget(
    {
      turn: 4,
      run: {
        id: "r-ctx-warn",
        status: "running",
        started_at: "2026-12-01T11:55:00Z", // 5m
        hops: 1,
        max_hops: 20,
      },
      usage: {
        tokens: 18500,
        new_tokens: 1200,
        context_tokens: 144800,
        context_window: 200000,
        context_pct: 72.4,
        compactions: 1,
      },
    },
    { nowMs },
  );

  assert.equal(budget.contextPct, 72.4);
  assert.equal(budget.usageAvailable, true);
  assert.equal(budget.contextLevel, "warn");
  assert.equal(budget.level, "warn");
  assert.equal(budget.suggestCompact, true);
  assert.equal(budget.primarySuggestion, "compact");
  assert.equal(budget.suggestionLabel, "Suggest /compact");
  assert.ok(budget.compactText.includes("72%"), `expected 72% in compactText, got ${budget.compactText}`);
  assert.ok(budget.tooltip.includes("72% ctx"), `expected 72% ctx in tooltip, got ${budget.tooltip}`);
  assert.ok(budget.tooltip.includes("1 compaction"), `expected singular compaction in tooltip, got ${budget.tooltip}`);
  assert.ok(!budget.tooltip.includes("1 compactions"), `did not expect plural compactions in tooltip, got ${budget.tooltip}`);
  assert.ok(!budget.tooltip.includes("pending per-harness usage parsers"));
  assert.ok(
    budget.reasons.some((r) => r.includes("72%") && r.toLowerCase().includes("context")),
    `expected context warn reason, got ${JSON.stringify(budget.reasons)}`,
  );
});

test("4. computeAgentBudget escalates context_pct 88.2 to high while keeping handoff priority on high hops", () => {
  const nowMs = Date.parse("2026-12-01T12:00:00Z");
  const ctxHigh = helpersMod.computeAgentBudget(
    {
      turn: 6,
      run: {
        id: "r-ctx-high",
        status: "running",
        started_at: "2026-12-01T11:50:00Z", // 10m
        hops: 2,
        max_hops: 20,
      },
      usage: {
        tokens: 42000,
        context_tokens: 176400,
        context_window: 200000,
        context_pct: 88.2,
        compactions: 3,
      },
    },
    { nowMs },
  );

  assert.equal(ctxHigh.contextLevel, "high");
  assert.equal(ctxHigh.hopsLevel, "ok");
  assert.equal(ctxHigh.level, "high");
  assert.equal(ctxHigh.suggestCompact, true);
  assert.equal(ctxHigh.primarySuggestion, "compact");
  assert.ok(ctxHigh.compactText.includes("88%"), `expected 88% in compactText, got ${ctxHigh.compactText}`);
  assert.ok(ctxHigh.tooltip.includes("88% ctx"), `expected 88% ctx in tooltip, got ${ctxHigh.tooltip}`);
  assert.ok(ctxHigh.tooltip.includes("3 compactions"), `expected plural compactions in tooltip, got ${ctxHigh.tooltip}`);
  assert.ok(
    ctxHigh.reasons.some((r) => r.includes("88%") && r.toLowerCase().includes("context")),
    `expected context high reason, got ${JSON.stringify(ctxHigh.reasons)}`,
  );

  const hopsAndCtxHigh = helpersMod.computeAgentBudget(
    {
      turn: 6,
      run: {
        id: "r-hops-and-ctx",
        status: "running",
        started_at: "2026-12-01T11:50:00Z",
        hops: 20,
        max_hops: 20,
      },
      usage: {
        context_pct: 88.2,
        compactions: 3,
      },
    },
    { nowMs },
  );

  assert.equal(hopsAndCtxHigh.contextLevel, "high");
  assert.equal(hopsAndCtxHigh.hopsLevel, "high");
  assert.equal(hopsAndCtxHigh.level, "high");
  assert.equal(hopsAndCtxHigh.primarySuggestion, "handoff");
});

test("5. resolveBudgetThresholds honors context_warn_pct and context_high_pct overrides and usage-only sets hasData", () => {
  const nowMs = Date.parse("2026-12-01T12:00:00Z");
  assert.equal(helpersMod.DEFAULT_BUDGET_THRESHOLDS.contextWarnPct, 65);
  assert.equal(helpersMod.DEFAULT_BUDGET_THRESHOLDS.contextHighPct, 85);

  const customState = { config: { budget: { context_warn_pct: 50, context_high_pct: 70 } } };
  const resolved = helpersMod.resolveBudgetThresholds(customState);
  assert.equal(resolved.contextWarnPct, 50);
  assert.equal(resolved.contextHighPct, 70);

  const okUsageOnly = helpersMod.computeAgentBudget(
    { usage: { context_pct: 40, compactions: 0 } },
    { nowMs, state: customState },
  );
  assert.equal(okUsageOnly.hasData, true);
  assert.equal(okUsageOnly.usageAvailable, true);
  assert.equal(okUsageOnly.contextLevel, "ok");
  assert.equal(okUsageOnly.level, "ok");
  assert.ok(okUsageOnly.compactText.includes("40%"), `expected 40% in compactText, got ${okUsageOnly.compactText}`);
  assert.ok(!okUsageOnly.tooltip.includes("compaction"));

  const warnUsageOnly = helpersMod.computeAgentBudget(
    { usage: { context_pct: 52, tokens: 12000, new_tokens: 400, context_tokens: 104000, context_window: 200000 } },
    { nowMs, state: customState },
  );
  assert.equal(warnUsageOnly.hasData, true);
  assert.equal(warnUsageOnly.contextLevel, "warn");
  assert.equal(warnUsageOnly.level, "warn");
  assert.equal(warnUsageOnly.primarySuggestion, "compact");

  const highUsageOnly = helpersMod.computeAgentBudget(
    { usage: { context_pct: 71 } },
    { nowMs, state: customState },
  );
  assert.equal(highUsageOnly.contextLevel, "high");
  assert.equal(highUsageOnly.level, "high");
  assert.equal(highUsageOnly.primarySuggestion, "compact");

  const fromRunUsage = helpersMod.computeAgentBudget(
    { run: { status: "running", hops: 1, max_hops: 20, usage: { context_pct: 74.6, compactions: 2 } } },
    { nowMs },
  );
  assert.equal(fromRunUsage.contextPct, 74.6);
  assert.equal(fromRunUsage.contextLevel, "warn");
  assert.ok(fromRunUsage.compactText.includes("75%"), `expected 75% in compactText, got ${fromRunUsage.compactText}`);
  assert.ok(fromRunUsage.tooltip.includes("75% ctx"), `expected 75% ctx in tooltip, got ${fromRunUsage.tooltip}`);
  assert.ok(fromRunUsage.tooltip.includes("2 compactions"), `expected 2 compactions in tooltip, got ${fromRunUsage.tooltip}`);
});

test("6. buildTerminalCard surfaces 72% context budget from state.terminalUsage and run.usage", () => {
  const nowMs = Date.parse("2026-12-01T12:00:00Z");
  const idCtx = makeTestIdentityCtx("");
  const canonicalUsageAddr = "core:A-local/t-usage";
  const canonicalRunAddr = "core:A-local/t-run-usage";

  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: idCtx,
    terminalUsage: {
      [canonicalUsageAddr]: { context_pct: 72.4, compactions: 1 },
      [canonicalRunAddr]: { context_pct: 20, compactions: 0 },
      "local/t-raw": { context_pct: 72.4, compactions: 1 },
    },
    runs: [
      {
        id: "run-usage",
        agent: "coder",
        machine: "core:A-local",
        terminal: canonicalRunAddr,
        status: "running",
        hops: 1,
        max_hops: 20,
        started_at: "2026-12-01T11:55:00Z",
        usage: { context_pct: 72.4, compactions: 2 },
      },
    ],
  });

  const termUsage = {
    address: "local/t-usage",
    state: "live",
    status: "working",
    turn: 3,
    labels: { "team.agent": "coder" },
  };
  const cardFromState = helpersMod.buildTerminalCard(
    termUsage,
    { address: "local/t-usage", status: "working" },
    { state, idCtx, budgetNowMs: nowMs },
  );
  assert.equal(cardFromState.canonicalAddress, canonicalUsageAddr);
  assert.equal(cardFromState.budget.contextPct, 72.4);
  assert.equal(cardFromState.budget.level, "warn");
  assert.ok(cardFromState.budget.compactText.includes("72%"), `expected 72% in card compactText, got ${cardFromState.budget.compactText}`);
  assert.ok(cardFromState.budget.tooltip.includes("1 compaction"), `expected 1 compaction in card tooltip, got ${cardFromState.budget.tooltip}`);

  const termRun = {
    address: "local/t-run-usage",
    state: "live",
    status: "working",
    turn: 3,
    labels: { "team.agent": "coder", "team.run": "run-usage" },
  };
  const cardFromRun = helpersMod.buildTerminalCard(
    termRun,
    { address: "local/t-run-usage", status: "working" },
    { state, idCtx, budgetNowMs: nowMs },
  );
  assert.equal(cardFromRun.budget.contextPct, 72.4);
  assert.equal(cardFromRun.budget.level, "warn");
  assert.ok(cardFromRun.budget.compactText.includes("72%"), `expected 72% in run card compactText, got ${cardFromRun.budget.compactText}`);
  assert.ok(cardFromRun.budget.tooltip.includes("2 compactions"), `expected 2 compactions in run card tooltip, got ${cardFromRun.budget.tooltip}`);

  const cardFromRawAddr = helpersMod.buildTerminalCard(
    { address: "local/t-raw", state: "live", status: "working", turn: 2, labels: { "team.agent": "coder" } },
    { address: "local/t-raw", status: "working" },
    { state: makeBaseState({ terminalUsage: state.terminalUsage }), idCtx: null, budgetNowMs: nowMs },
  );
  assert.equal(cardFromRawAddr.budget.contextPct, 72.4);
  assert.equal(cardFromRawAddr.budget.level, "warn");
  assert.ok(cardFromRawAddr.budget.compactText.includes("72%"));
});

test("7. TeamClient hydrates state.terminalUsage from snapshot and FleetIndexes invalidates cached cards on usage change", async () => {
  resetHerdrTestEnv();
  const idCtx = makeTestIdentityCtx("");
  const canonicalAddr = "core:A-local/t-ctx";

  const client = new clientMod.TeamClient();
  assert.deepEqual(client.state.terminalUsage, {});

  client.state.identityStatus = "ready";
  client.state.identityContext = idCtx;

  await client.applyHubSnapshot({
    revision: 10,
    api_version: 1,
    features: ["snapshot", "activity"],
    agents: [{ slug: "coder", display_name: "Coder", harness: "pi", role: "Implementer" }],
    runs: [],
    terminal_usage: {
      [canonicalAddr]: { context_pct: 40, compactions: 0 },
    },
  });

  assert.deepEqual(client.state.terminalUsage, {
    [canonicalAddr]: { context_pct: 40, compactions: 0 },
  });

  const liveAgents = [{ address: "local/t-ctx", status: "working" }];
  const allTerminals = [
    {
      address: "local/t-ctx",
      state: "live",
      status: "working",
      turn: 4,
      labels: { "team.agent": "coder" },
    },
  ];
  const focused = { agent: "local/t-ctx", terminal: "local/t-ctx" };

  const idx1 = client.getFleetIndexes(client.state, liveAgents, allTerminals, focused);
  const card1 = idx1.cards.find((c) => c.address === "local/t-ctx");
  assert.ok(card1, "expected card in initial FleetIndexes");
  assert.equal(card1.budget.contextPct, 40);
  assert.equal(card1.budget.level, "ok");

  // Update terminalUsage without bumping hubRevision, localMutationSeq, or _stateSyncSeq
  client.state.terminalUsage = {
    [canonicalAddr]: { context_pct: 72.4, compactions: 1 },
  };

  const idx2 = client.getFleetIndexes(client.state, liveAgents, allTerminals, focused);
  assert.notEqual(idx2, idx1, "expected FleetIndexes to rebuild when state.terminalUsage changes");
  const card2 = idx2.cards.find((c) => c.address === "local/t-ctx");
  assert.ok(card2, "expected card in rebuilt FleetIndexes");
  assert.equal(card2.budget.contextPct, 72.4);
  assert.equal(card2.budget.level, "warn");
  assert.ok(card2.budget.compactText.includes("72%"), `expected 72% in rebuilt card compactText, got ${card2.budget.compactText}`);
});
