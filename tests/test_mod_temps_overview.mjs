import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  helpersMod,
  tempsMod,
  overviewMod,
  findById,
  collectText,
  renderWithGuard,
  makeBaseState,
  lastTooltip,
  assertNonEchoTooltips,
  makeTestIdentityCtx as _makeTestIdentityCtx,
} from "./_mod_test_helpers.mjs";

const overviewStateMod = await import("../herdr/mods/team/views/overview/state.js");

function makeTestIdentityCtx(alias = "box") {
  return _makeTestIdentityCtx(alias, [
    { id: "B-remote", name: alias, state: "connected" },
    { id: "C-third", name: "third-box", state: "disconnected" },
  ]);
}

function createPanelView(cliImpl = async () => ({ ok: true, data: {} })) {
  const view = {
    bumpCount: 0,
    forceRefreshCount: 0,
    refreshing: false,
    temps: tempsMod.initTempsState(),
    overview: overviewMod.initOverviewState(),
    client: {
      runTeamCli: cliImpl,
      getFleetSummaries: async (opts = {}) =>
        cliImpl(["summary", "--json", ...(opts.cached ? ["--cached"] : []), ...(opts.force ? ["--force"] : [])]),
      inspectRunDiff: async () => ({ commitCount: 0, base_commit: "abc1234", dirty: false }),
    },
    bumpRefresh() {
      view.bumpCount += 1;
    },
    forceRefresh() {
      view.forceRefreshCount += 1;
    },
  };
  return view;
}

function listRunCardIds(tree) {
  const scroll = findById(tree, "temps-list-scroll");
  return (scroll?._children || [])
    .map((c) => c?._id)
    .filter((id) => typeof id === "string" && id.startsWith("temps-run-"));
}

function listOverviewCardIds(tree) {
  const scroll = findById(tree, "ov-summary-list-scroll");
  const ids = [];
  const walk = (node) => {
    if (!node || typeof node !== "object") return;
    if (
      typeof node._id === "string"
      && node._id.startsWith("ov-summary-card-")
      && !node._id.startsWith("ov-summary-card-err-")
    ) {
      ids.push(node._id);
    }
    for (const child of node._children || []) walk(child);
  };
  walk(scroll);
  return ids;
}

test("3. Overview excludes closed/non-live terminals and Shepherd immediately", () => {
  const env = resetHerdrTestEnv({
    agents: [
      { address: "local/t-live", status: "working", space_name: "Worker" },
      { address: "local/t-shep", status: "idle", space_name: "Shepherd" },
    ],
    terminals: [
      { address: "local/t-live", name: "worker", state: "live", status: "working", cwd: "/tmp/a" },
      { address: "local/t-closed", name: "closed-one", state: "finished", status: "done", cwd: "/tmp/b" },
      { address: "local/t-shep", name: "shepherd", state: "live", status: "idle", labels: { "team.shepherd": "1" } },
    ],
  });
  const view = createPanelView();
  view.overview.loadedOnce = true;
  view.overview.rawItems = [
    { address: "local/t-live", name: "worker", machine: "local", status: "working", task: "Live task" },
    { address: "local/t-closed", name: "closed-one", machine: "local", status: "done", task: "Closed linger" },
    { address: "local/t-removed", name: "vanished", machine: "local", status: "done", task: "Removed linger" },
    { address: "local/t-shep", name: "shepherd", machine: "local", status: "idle", task: "Shepherd labeled" },
    { address: "local/t-shep2", name: "Shepherd", machine: "local", status: "idle", task: "Shepherd by name" },
  ];
  for (const it of view.overview.rawItems) view.overview.itemsByAddr[it.address] = it;

  const tree = renderWithGuard(env, () =>
    overviewMod.renderOverview(view, env.createCx(), env.theme, makeBaseState()),
  );
  const cardIds = listOverviewCardIds(tree);
  assert.deepEqual(cardIds, ["ov-summary-card-local/t-live"]);

  // Even when allTerminals is empty, Shepherd by name or label is still filtered out
  const emptyTermsMerged = overviewStateMod.mergeOverviewItems(
    env.theme,
    makeBaseState(),
    { rawItems: view.overview.rawItems, itemsByAddr: view.overview.itemsByAddr },
    [],
    [],
    null,
  );
  assert.equal(
    emptyTermsMerged.some((it) => it.address === "local/t-shep2"),
    false,
    "expected Shepherd by name to be skipped even when allTerminals is empty",
  );
});

test("4. Overview two-click Stop button arms, resets on other-card/refresh, calls hc kill, removes item, and surfaces errors", async () => {
  const env = resetHerdrTestEnv({
    agents: [
      { address: "local/t-a", status: "working", space_name: "Alpha" },
      { address: "local/t-b", status: "idle", space_name: "Beta" },
    ],
    terminals: [
      { address: "local/t-a", name: "alpha", state: "live", status: "working", cwd: "/tmp/a" },
      { address: "local/t-b", name: "beta", state: "live", status: "idle", cwd: "/tmp/b" },
    ],
  });
  const view = createPanelView();
  assert.equal(view.overview.confirmStopAddr, "");
  assert.ok(view.overview.stopBusyAddrs instanceof Set);
  assert.equal(view.overview.stopBusyAddrs.size, 0);

  view.overview.loadedOnce = true;
  view.overview.rawItems = [
    { address: "t-a", name: "alpha", machine: "local", status: "working", task: "Task A" },
    { address: "local/t-b", name: "beta", machine: "local", status: "idle", task: "Task B" },
  ];
  view.overview.itemsByAddr = {
    "t-a": view.overview.rawItems[0],
    "local/t-a": view.overview.rawItems[0],
    "local/t-b": view.overview.rawItems[1],
  };

  const state = makeBaseState();
  const tree1 = renderWithGuard(env, () => overviewMod.renderOverview(view, env.createCx(), env.theme, state));
  const stopBtnA = findById(tree1, "ov-summary-stop-local/t-a");
  assert.equal(collectText(stopBtnA).join(""), "Stop");

  // First click arms confirmStopAddr without calling hc
  stopBtnA._handlers.click({}, env.createCx());
  assert.equal(view.overview.confirmStopAddr, "local/t-a");
  assert.equal(env.hcCalls.length, 0);

  const treeArmed = renderWithGuard(env, () => overviewMod.renderOverview(view, env.createCx(), env.theme, state));
  const armedBtnA = findById(treeArmed, "ov-summary-stop-local/t-a");
  assert.equal(collectText(armedBtnA).join(""), "Confirm stop?");
  assert.equal(
    armedBtnA._calls.find(([m]) => m === "border_color")?.[1]?.[0],
    env.theme.blocked,
  );

  // Clicking another card resets confirmStopAddr and calls evCx.notify()
  let peekNotifyCount = 0;
  const peekCx = env.createCx();
  const origPeekNotify = peekCx.notify.bind(peekCx);
  peekCx.notify = () => {
    peekNotifyCount += 1;
    return origPeekNotify();
  };
  findById(treeArmed, "ov-summary-peek-local/t-b")._handlers.click({}, peekCx);
  assert.equal(view.overview.confirmStopAddr, "");
  assert.equal(peekNotifyCount, 1);

  // Re-arm and check refresh resets confirmStopAddr
  findById(tree1, "ov-summary-stop-local/t-a")._handlers.click({}, env.createCx());
  assert.equal(view.overview.confirmStopAddr, "local/t-a");
  findById(tree1, "ov-summary-refresh")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(view.overview.confirmStopAddr, "");

  // Re-arm and guard checking() === true
  const tree2 = renderWithGuard(env, () => overviewMod.renderOverview(view, env.createCx(), env.theme, state));
  findById(tree2, "ov-summary-stop-local/t-a")._handlers.click({}, env.createCx());
  const treeArmed2 = renderWithGuard(env, () => overviewMod.renderOverview(view, env.createCx(), env.theme, state));
  env.checking = true;
  findById(treeArmed2, "ov-summary-stop-local/t-a")._handlers.click({}, env.createCx());
  assert.equal(env.hcCalls.length, 0);
  env.checking = false;

  // Second click executes hc(["kill", addr]) and removes item from rawItems & itemsByAddr
  findById(treeArmed2, "ov-summary-stop-local/t-a")._handlers.click({}, env.createCx());
  await env.flushSpawns();

  assert.deepEqual(env.hcCalls, [{ args: ["kill", "local/t-a"], at: env.hcCalls[0].at }]);
  assert.equal(view.overview.rawItems.some((it) => it.address === "t-a" || it.address === "local/t-a"), false);
  assert.equal(view.overview.itemsByAddr["local/t-a"], undefined);
  assert.equal(view.overview.itemsByAddr["t-a"], undefined);
  assert.equal(view.overview.confirmStopAddr, "");
  assert.equal(view.overview.stopBusyAddrs.size, 0);
  assert.equal(view.bumpCount, 1);

  // Error path surfaces on ov.error
  env.hcImpl = async () => {
    throw new Error("kill rejected");
  };
  const treeB = renderWithGuard(env, () => overviewMod.renderOverview(view, env.createCx(), env.theme, state));
  findById(treeB, "ov-summary-stop-local/t-b")._handlers.click({}, env.createCx());
  const treeBArmed = renderWithGuard(env, () => overviewMod.renderOverview(view, env.createCx(), env.theme, state));
  findById(treeBArmed, "ov-summary-stop-local/t-b")._handlers.click({}, env.createCx());
  await env.flushSpawns();

  assert.match(view.overview.error, /kill rejected/);
  assert.equal(view.overview.confirmStopAddr, "");
  assert.equal(view.overview.stopBusyAddrs.size, 0);

  // Concurrent stops across two cards track stopBusyAddrs independently in Set
  const defKillA = {};
  const defKillB = {};
  defKillA.promise = new Promise((r) => { defKillA.resolve = r; });
  defKillB.promise = new Promise((r) => { defKillB.resolve = r; });
  env.hcImpl = (args) => (args[1] === "local/t-a" ? defKillA.promise : defKillB.promise);
  view.overview.rawItems = [
    { address: "t-a", name: "alpha", machine: "local", status: "working", task: "Task A" },
    { address: "local/t-b", name: "beta", machine: "local", status: "idle", task: "Task B" },
  ];
  view.overview.itemsByAddr = {
    "t-a": view.overview.rawItems[0],
    "local/t-a": view.overview.rawItems[0],
    "local/t-b": view.overview.rawItems[1],
  };
  const concTree0 = renderWithGuard(env, () => overviewMod.renderOverview(view, env.createCx(), env.theme, state));
  findById(concTree0, "ov-summary-stop-local/t-a")._handlers.click({}, env.createCx());
  const concTreeA = renderWithGuard(env, () => overviewMod.renderOverview(view, env.createCx(), env.theme, state));
  findById(concTreeA, "ov-summary-stop-local/t-a")._handlers.click({}, env.createCx());
  assert.equal(view.overview.stopBusyAddrs.has("local/t-a"), true);

  findById(concTreeA, "ov-summary-stop-local/t-b")._handlers.click({}, env.createCx());
  const concTreeB = renderWithGuard(env, () => overviewMod.renderOverview(view, env.createCx(), env.theme, state));
  findById(concTreeB, "ov-summary-stop-local/t-b")._handlers.click({}, env.createCx());
  assert.equal(view.overview.stopBusyAddrs.has("local/t-a"), true);
  assert.equal(view.overview.stopBusyAddrs.has("local/t-b"), true);

  defKillA.resolve({ code: 0, stdout: "", stderr: "" });
  for (let i = 0; i < 6; i += 1) await Promise.resolve();
  assert.equal(view.overview.stopBusyAddrs.has("local/t-a"), false);
  assert.equal(view.overview.stopBusyAddrs.has("local/t-b"), true);

  defKillB.resolve({ code: 0, stdout: "", stderr: "" });
  await env.flushSpawns();
  assert.equal(view.overview.stopBusyAddrs.size, 0);
});

test("5. Zero render set_value() and descriptive non-echo tooltips on every clickable control in Temps and Overview", () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: "dev-02", layout: "ready" }],
    agents: [{ address: "local/t1", status: "blocked", space_name: "Worker" }],
    terminals: [
      {
        address: "local/t1",
        name: "worker",
        state: "live",
        status: "blocked",
        cwd: "/tmp/app",
        labels: { "team.agent": "coder", "team.bead": "b-1", "team.project": "alpha" },
      },
    ],
  });

  const state = makeBaseState({
    beads: [{ id: "b-1", title: "Fix issue", status: "blocked" }],
    runs: [
      { id: "r-1", agent: "coder", bead_id: "b-1", machine: "local", terminal: "local/t1", status: "running", worktree: "/tmp/wt1", worktree_kept: true },
      { id: "r-2", agent: "coder", bead_id: "b-1", machine: "local", status: "launch_stalled", worktree: "/tmp/wt2", worktree_kept: true },
    ],
  });

  const tpView = createPanelView();
  tpView.temps.openDiffRunId = "r-1";
  tpView.temps.skippedDirtyCount = 1;
  const tempsTree = renderWithGuard(env, () => tempsMod.renderTemps(tpView, env.createCx(), env.theme, state));
  assertNonEchoTooltips(tempsTree, "temps-unarmed");

  tpView.temps.confirmForceClean = true;
  const tempsArmedTree = renderWithGuard(env, () => tempsMod.renderTemps(tpView, env.createCx(), env.theme, state));
  assertNonEchoTooltips(tempsArmedTree, "temps-armed");

  const ovView = createPanelView();
  ovView.overview.loadedOnce = true;
  ovView.overview.projectMenuOpen = true;
  ovView.overview.itemsByAddr["local/t1"] = {
    address: "local/t1",
    task: "T",
    done: "D",
    now: "N",
    mode: "heuristic",
    cached: true,
    updated_at: new Date().toISOString(),
  };
  const ovTree = renderWithGuard(env, () => overviewMod.renderOverview(ovView, env.createCx(), env.theme, state));
  assertNonEchoTooltips(ovTree, "overview-unarmed");

  ovView.overview.confirmStopAddr = "local/t1";
  const ovArmedTree = renderWithGuard(env, () => overviewMod.renderOverview(ovView, env.createCx(), env.theme, state));
  assertNonEchoTooltips(ovArmedTree, "overview-armed");

  assert.equal(env.setValueCallsDuringRender, 0);
});

test("6. Overview 2-column grid pairs 3 cards into 2 rows with half-width spacer and descriptive mode/cached tooltips", () => {
  const env = resetHerdrTestEnv({
    agents: [
      { address: "local/t-1", status: "blocked", space_name: "Alpha" },
      { address: "local/t-2", status: "working", space_name: "Beta" },
      { address: "local/t-3", status: "done", space_name: "Gamma" },
    ],
    terminals: [
      {
        address: "local/t-1",
        name: "alpha",
        state: "live",
        status: "blocked",
        cwd: "/tmp/repo-1",
        labels: { "team.agent": "coder", "team.bead": "b-1", "team.project": "proj-a" },
      },
      {
        address: "local/t-2",
        name: "beta",
        state: "live",
        status: "working",
        cwd: "/tmp/repo-2",
        labels: { "team.agent": "reviewer", "team.project": "proj-a" },
      },
      {
        address: "local/t-3",
        name: "gamma",
        state: "live",
        status: "done",
        cwd: "/tmp/repo-3",
      },
    ],
  });

  const view = createPanelView();
  view.overview.loadedOnce = true;
  view.overview.itemsByAddr = {
    "local/t-1": {
      address: "local/t-1",
      task: "Fix auth",
      done: "Added test",
      now: "Waiting for approval",
      mode: "llm",
      model: "qwen",
      cached: true,
      updated_at: new Date().toISOString(),
    },
    "local/t-2": {
      address: "local/t-2",
      task: "Review PR",
      done: "Checked diff",
      now: "Running checks",
      mode: "heuristic",
      cached: false,
      updated_at: new Date().toISOString(),
    },
    "local/t-3": {
      address: "local/t-3",
      task: "Docs update",
      done: "Updated README",
      now: "Done",
      mode: "heuristic",
      cached: true,
      updated_at: new Date().toISOString(),
    },
  };

  const state = makeBaseState({
    beads: [{ id: "b-1", title: "Auth bug", status: "blocked" }],
  });
  const tree = renderWithGuard(env, () =>
    overviewMod.renderOverview(view, env.createCx(), env.theme, state),
  );

  const scroll = findById(tree, "ov-summary-list-scroll");
  assert.deepEqual(
    scroll._children.map((c) => c._id),
    ["ov-summary-row-0", "ov-summary-row-1"],
  );

  const row0 = findById(tree, "ov-summary-row-0");
  assert.equal(row0._children.length, 2);
  assert.equal(row0._children[0]._id, "ov-summary-card-local/t-1");
  assert.equal(row0._children[1]._id, "ov-summary-card-local/t-2");
  assert.ok(row0._calls.some(([m]) => m === "items_stretch"));

  const row1 = findById(tree, "ov-summary-row-1");
  assert.equal(row1._children.length, 2);
  assert.equal(row1._children[0]._id, "ov-summary-card-local/t-3");
  assert.equal(row1._children[1]._id, null, "expected invisible half-width spacer in final odd row");
  assert.ok(row1._children[1]._calls.some(([m]) => m === "flex_1"));
  assert.ok(row1._children[1]._calls.some(([m, args]) => m === "min_w" && args[0] === 0));

  for (const cardId of listOverviewCardIds(tree)) {
    const card = findById(tree, cardId);
    assert.ok(card._calls.some(([m]) => m === "flex_1"));
    assert.ok(card._calls.some(([m, args]) => m === "min_w" && args[0] === 0));
  }

  assert.equal(
    lastTooltip(findById(tree, "ov-summary-mode-local/t-1")),
    "Summarized by configured LLM model from recent conversation turns",
  );
  assert.equal(
    lastTooltip(findById(tree, "ov-summary-mode-local/t-2")),
    "Extracted locally from raw transcript without an LLM call (configure [summary] in Config for LLM mode)",
  );
  assert.equal(
    lastTooltip(findById(tree, "ov-summary-cached-local/t-1")),
    "Reused cached summary because the session log has not changed (click Force to regenerate)",
  );
  assert.equal(findById(tree, "ov-summary-cached-local/t-2"), null);
  assert.equal(
    lastTooltip(findById(tree, "ov-summary-cached-local/t-3")),
    "Reused cached summary because the session log has not changed (click Force to regenerate)",
  );

  assertNonEchoTooltips(tree, "overview-2col-grid");
  assert.equal(env.setValueCallsDuringRender, 0);
});

test("8. Temps & Overview isolate local t1, remote box/t1, third core t1, handle alias rename, map canonical runs to bare UI Open Room, and keep unresolved legacy rows visible with repair state", () => {
  const env = resetHerdrTestEnv({
    machines: [
      { name: "box", layout: "ready" },
      { name: "third-box", layout: "unavailable" },
    ],
    terminals: [
      // Local bare UI terminal t1 (no local/ prefix) + remote box/t1
      { address: "t1", name: "worker", state: "live", status: "working", labels: { "team.agent": "coder" } },
      { address: "box/t1", name: "worker", state: "live", status: "done", labels: { "team.agent": "reviewer" } },
    ],
  });

  const idCtx = makeTestIdentityCtx("box");
  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: idCtx,
    beads: [
      { id: "b-loc", title: "Local bead", status: "in_progress" },
      { id: "b-rem", title: "Remote bead", status: "in_progress" },
      { id: "b-third", title: "Third core bead", status: "in_progress" },
      { id: "b-leg", title: "Legacy bead", status: "in_progress" },
    ],
    runs: [
      {
        id: "r-local",
        agent: "coder",
        bead_id: "b-loc",
        machine: "core:A-local",
        terminal: "core:A-local/t1",
        status: "running",
        worktree: "/tmp/wt-loc",
        worktree_kept: true,
      },
      {
        id: "r-remote",
        agent: "reviewer",
        bead_id: "b-rem",
        machine: "core:B-remote",
        terminal: "core:B-remote/t1",
        status: "running",
        worktree: "/home/dev/wt-rem",
        worktree_kept: true,
      },
      {
        id: "r-third",
        agent: "coder",
        bead_id: "b-third",
        machine: "core:C-third",
        terminal: "core:C-third/t1",
        status: "completed",
        worktree: "/srv/wt-third",
        worktree_kept: true,
      },
      {
        id: "r-legacy",
        agent: "coder",
        bead_id: "b-leg",
        machine: "",
        terminal: "",
        identity_state: "unresolved",
        repair_reasons: ["machine:missing_machine", "terminal:noncanonical_terminal"],
        status: "completed",
        worktree: "/tmp/wt-legacy",
        worktree_kept: true,
      },
    ],
  });

  const tpView = createPanelView();
  const tree = renderWithGuard(env, () => tempsMod.renderTemps(tpView, env.createCx(), env.theme, state));

  // All 4 runs render, including unresolved legacy run with repair state
  assert.deepEqual(listRunCardIds(tree), [
    "temps-run-r-local",
    "temps-run-r-remote",
    "temps-run-r-third",
    "temps-run-r-legacy",
  ]);
  assert.ok(findById(tree, "temps-run-unresolved-r-legacy"));
  assert.ok(collectText(findById(tree, "temps-run-r-legacy")).join(" ").includes("machine:missing_machine"));

  // Unresolved & disconnected third-core runs disable Diff and Clean worktree, and have no Open Room
  assert.equal(findById(tree, "temps-room-r-third"), null);
  assert.equal(findById(tree, "temps-room-r-legacy"), null);
  assert.equal(findById(tree, "temps-diff-r-legacy")._handlers.click, undefined);
  assert.equal(findById(tree, "temps-clean-r-legacy")._handlers.click, undefined);
  assert.equal(findById(tree, "temps-diff-r-third")._handlers.click, undefined);
  assert.equal(findById(tree, "temps-clean-r-third")._handlers.click, undefined);

  // Canonical local run maps back to actual bare UI terminal "t1" (not "core:A-local/t1" or "local/t1")
  env.runCalls.length = 0;
  const openLocalBtn = findById(tree, "temps-room-r-local");
  assert.ok(openLocalBtn?._handlers?.click);
  openLocalBtn._handlers.click({}, env.createCx());
  assert.deepEqual(
    env.runCalls.map((c) => [c.cmd, c.args]),
    [
      ["layout.select", { stack: "team-stage", child: "room-stage" }],
      ["agent.focus", { terminal: "t1" }],
    ],
  );

  // Canonical remote run maps back to observer alias "box/t1"
  env.runCalls.length = 0;
  const openRemoteBtn = findById(tree, "temps-room-r-remote");
  assert.ok(openRemoteBtn?._handlers?.click);
  openRemoteBtn._handlers.click({}, env.createCx());
  assert.deepEqual(
    env.runCalls.map((c) => [c.cmd, c.args]),
    [
      ["layout.select", { stack: "team-stage", child: "room-stage" }],
      ["agent.focus", { terminal: "box/t1" }],
    ],
  );

  // Alias rename box -> box2 keeps canonical identity and routes Open Room to box2/t1
  env.terminals = [
    { address: "t1", name: "worker", state: "live", status: "working", labels: { "team.agent": "coder" } },
    { address: "box2/t1", name: "worker", state: "live", status: "done", labels: { "team.agent": "reviewer" } },
  ];
  state.identityContext = makeTestIdentityCtx("box2");
  const renamedTree = renderWithGuard(env, () => tempsMod.renderTemps(tpView, env.createCx(), env.theme, state));
  assert.ok(collectText(findById(renamedTree, "temps-run-r-remote")).includes("box2"));
  env.runCalls.length = 0;
  findById(renamedTree, "temps-room-r-remote")._handlers.click({}, env.createCx());
  assert.equal(env.runCalls[1].args.terminal, "box2/t1");

  // Overview merges both same-named local t1 and remote box2/t1 as distinct items without colliding
  const ovView = createPanelView();
  ovView.overview.loadedOnce = true;
  ovView.overview.rawItems = [
    { address: "core:A-local/t1", name: "worker", machine: "core:A-local", status: "working", task: "Local task" },
    { address: "core:B-remote/t1", name: "worker", machine: "core:B-remote", status: "done", task: "Remote task" },
  ];
  ovView.overview.itemsByAddr = {
    "core:A-local/t1": ovView.overview.rawItems[0],
    "core:B-remote/t1": ovView.overview.rawItems[1],
  };
  const ovItems = overviewStateMod.mergeOverviewItems(
    env.theme,
    state,
    ovView.overview,
    [],
    env.terminals,
    null,
  );
  assert.equal(ovItems.length, 2);
  const ovLocal = ovItems.find((x) => x.address === "t1");
  const ovRemote = ovItems.find((x) => x.address === "box2/t1");
  assert.equal(ovLocal?.summary?.task, "Local task");
  assert.equal(ovRemote?.summary?.task, "Remote task");
});

test("9. Overview Cards | Rows toggle switches to compact single-row mode with working actions, Stop confirm, and tooltips", async () => {
  const env = resetHerdrTestEnv({
    agents: [
      { address: "local/t-1", status: "blocked", space_name: "Planner" },
      { address: "local/t-2", status: "working", space_name: "Worker" },
      { address: "local/t-3", status: "done", space_name: "Reviewer" },
    ],
    terminals: [
      {
        address: "local/t-1",
        name: "planner",
        state: "live",
        status: "blocked",
        cwd: "/tmp/repo",
        labels: { "team.agent": "planner", "team.bead": "b-1" },
      },
      {
        address: "local/t-2",
        name: "coder",
        state: "live",
        status: "working",
        cwd: "/tmp/repo",
        labels: { "team.agent": "coder" },
      },
      {
        address: "local/t-3",
        name: "reviewer",
        state: "live",
        status: "done",
        cwd: "/tmp/repo",
        labels: { "team.agent": "reviewer" },
      },
    ],
  });

  const state = makeBaseState({
    beads: [{ id: "b-1", title: "Fix auth bug", status: "blocked" }],
    agentProfiles: [
      { slug: "planner", display_name: "Planner", role: "Planner (Neon) \u2014 plan author" },
      { slug: "coder", display_name: "Coder", role: "Implementer" },
      { slug: "reviewer", display_name: "Reviewer", role: "Quality Reviewer" },
    ],
  });

  const view = createPanelView();
  view.overview.loadedOnce = true;
  view.overview.itemsByAddr = {
    "local/t-1": {
      address: "local/t-1",
      task: "Plan fix",
      done: "Scoped issue",
      now: "Waiting for approval",
      mode: "llm",
      cached: true,
      updated_at: new Date().toISOString(),
    },
    "local/t-2": {
      address: "local/t-2",
      task: "Write patch",
      done: "Edited card",
      now: "Running tests",
      mode: "heuristic",
      cached: false,
      error: "minor summary warning",
      updated_at: new Date().toISOString(),
    },
  };

  // Default is Cards (2-col grid)
  const cardTree = renderWithGuard(env, () =>
    overviewMod.renderOverview(view, env.createCx(), env.theme, state),
  );
  assert.equal(view.overview.viewMode, "cards");
  assert.ok(findById(cardTree, "ov-summary-row-0"));
  assert.ok(findById(cardTree, "ov-view-cards"));
  assert.ok(findById(cardTree, "ov-view-rows"));

  // Arm Stop first, then click Rows toggle -> clears confirmStopAddr and switches to compact rows
  findById(cardTree, "ov-summary-stop-local/t-1")._handlers.click({}, env.createCx());
  assert.equal(view.overview.confirmStopAddr, "local/t-1");
  findById(cardTree, "ov-view-rows")._handlers.click({}, env.createCx());
  assert.equal(view.overview.viewMode, "rows");
  assert.equal(view.overview.confirmStopAddr, "");

  const rowTree = renderWithGuard(env, () =>
    overviewMod.renderOverview(view, env.createCx(), env.theme, state),
  );
  const scroll = findById(rowTree, "ov-summary-list-scroll");
  assert.equal(findById(rowTree, "ov-summary-row-0"), null, "compact row mode must not wrap in 2-col grid rows");
  assert.deepEqual(
    scroll._children.map((c) => c._id),
    ["ov-summary-card-local/t-1", "ov-summary-card-local/t-2", "ov-summary-card-local/t-3"],
  );

  // Compact row renders short role, inline summary, error chip, mode & cached chips
  const t1Row = findById(rowTree, "ov-summary-card-local/t-1");
  assert.equal(t1Row.tag, "h_flex");
  const t1Texts = collectText(t1Row);
  assert.ok(t1Texts.includes("Plan"), `expected compact short role 'Plan', got ${JSON.stringify(t1Texts)}`);
  assert.ok(t1Texts.some((s) => s.includes("Plan fix") && s.includes("Waiting for approval")));
  assert.ok(findById(rowTree, "ov-summary-mode-local/t-1"));
  assert.ok(findById(rowTree, "ov-summary-cached-local/t-1"));
  assert.ok(findById(rowTree, "ov-summary-card-err-local/t-2"));

  // Open Room, Peek, and Bead click work in compact row mode
  findById(rowTree, "ov-summary-open-local/t-1")._handlers.click({}, env.createCx());
  assert.equal(env.runCalls[0].cmd, "layout.select");
  assert.equal(env.runCalls[1].cmd, "agent.focus");
  assert.deepEqual(env.runCalls[1].args, { terminal: "local/t-1" });

  findById(rowTree, "ov-summary-peek-local/t-2")._handlers.click({}, env.createCx());
  assert.equal(env.runCalls[2].cmd, "terminal.peek");
  assert.deepEqual(env.runCalls[2].args, { terminal: "local/t-2" });

  findById(rowTree, "ov-summary-bead-local/t-1")._handlers.click({}, env.createCx());
  assert.equal(env.openOverlayCalls[0].props.overlayKind, "bead-detail");
  assert.equal(env.openOverlayCalls[0].props.beadId, "b-1");

  // Two-click Stop works in compact row mode
  findById(rowTree, "ov-summary-stop-local/t-2")._handlers.click({}, env.createCx());
  assert.equal(view.overview.confirmStopAddr, "local/t-2");
  const armedRowTree = renderWithGuard(env, () =>
    overviewMod.renderOverview(view, env.createCx(), env.theme, state),
  );
  assert.ok(collectText(findById(armedRowTree, "ov-summary-stop-local/t-2")).includes("Confirm stop?"));
  findById(armedRowTree, "ov-summary-stop-local/t-2")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(env.hcCalls.map((c) => c.args), [["kill", "local/t-2"]]);

  const afterStopTree = renderWithGuard(env, () =>
    overviewMod.renderOverview(view, env.createCx(), env.theme, state),
  );
  assertNonEchoTooltips(afterStopTree, "overview-compact-rows");
  assert.equal(env.setValueCallsDuringRender, 0);

  // Switch back to Cards restores 2-col grid
  findById(afterStopTree, "ov-view-cards")._handlers.click({}, env.createCx());
  assert.equal(view.overview.viewMode, "cards");
  const backToCardsTree = renderWithGuard(env, () =>
    overviewMod.renderOverview(view, env.createCx(), env.theme, state),
  );
  assert.ok(findById(backToCardsTree, "ov-summary-row-0"));
});
