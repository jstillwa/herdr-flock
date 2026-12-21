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

test("1. Temps defaults to Actionable filter and filters Active, Worktrees, Failed, and History pills", () => {
  const env = resetHerdrTestEnv({
    terminals: [{ address: "local/t-live", state: "live", status: "working" }],
  });
  const view = createPanelView();
  assert.equal(view.temps.filter, "actionable");
  assert.equal(view.temps.confirmForceClean, false);
  assert.equal(view.temps.skippedDirtyCount, 0);

  const state = makeBaseState({
    beads: [
      { id: "b-open", title: "Open bead", status: "in_progress" },
      { id: "b-closed", title: "Closed bead", status: "closed" },
    ],
    runs: [
      { id: "r-live", agent: "coder", bead_id: "b-open", machine: "local", terminal: "local/t-live", status: "running", worktree_kept: true },
      { id: "r-stalled-open", agent: "coder", bead_id: "b-open", machine: "local", status: "launch_stalled", worktree_kept: false },
      { id: "r-stalled-closed", agent: "coder", bead_id: "b-closed", machine: "local", status: "launch_stalled", worktree_kept: false },
      { id: "r-wt-kept", agent: "coder", bead_id: "b-closed", machine: "local", status: "completed", worktree: "/tmp/wt", worktree_kept: true },
      { id: "r-done-cleaned", agent: "coder", bead_id: "b-closed", machine: "local", status: "completed", worktree_kept: false },
      { id: "r-pers-cleaned", agent: "lead", bead_id: "", machine: "local", is_temp: false, status: "completed", worktree_kept: false },
      { id: "r-aborted-cleaned", agent: "coder", bead_id: "b-closed", machine: "local", status: "aborted", worktree_kept: false },
    ],
  });

  const actionableTree = renderWithGuard(env, () =>
    tempsMod.renderTemps(view, env.createCx(), env.theme, state),
  );
  assert.deepEqual(listRunCardIds(actionableTree), [
    "temps-run-r-live",
    "temps-run-r-stalled-open",
    "temps-run-r-wt-kept",
  ]);
  assert.equal(collectText(findById(actionableTree, "temps-filter-actionable")).join(""), "Actionable (3)");
  assert.equal(collectText(findById(actionableTree, "temps-filter-active")).join(""), "Active (1)");
  assert.equal(collectText(findById(actionableTree, "temps-filter-worktrees")).join(""), "Worktrees (1)");
  assert.equal(collectText(findById(actionableTree, "temps-filter-failed")).join(""), "Failed (3)");
  assert.equal(collectText(findById(actionableTree, "temps-filter-history")).join(""), "History (7)");
  assert.equal(findById(actionableTree, "temps-filter-all"), null);

  findById(actionableTree, "temps-filter-worktrees")._handlers.click({}, env.createCx());
  const wtTree = renderWithGuard(env, () => tempsMod.renderTemps(view, env.createCx(), env.theme, state));
  assert.deepEqual(listRunCardIds(wtTree), ["temps-run-r-wt-kept"]);

  findById(wtTree, "temps-filter-active")._handlers.click({}, env.createCx());
  const activeTree = renderWithGuard(env, () => tempsMod.renderTemps(view, env.createCx(), env.theme, state));
  assert.deepEqual(listRunCardIds(activeTree), ["temps-run-r-live"]);

  findById(activeTree, "temps-filter-failed")._handlers.click({}, env.createCx());
  const failedTree = renderWithGuard(env, () => tempsMod.renderTemps(view, env.createCx(), env.theme, state));
  assert.deepEqual(listRunCardIds(failedTree), [
    "temps-run-r-stalled-open",
    "temps-run-r-stalled-closed",
    "temps-run-r-aborted-cleaned",
  ]);

  findById(failedTree, "temps-filter-history")._handlers.click({}, env.createCx());
  const historyTree = renderWithGuard(env, () => tempsMod.renderTemps(view, env.createCx(), env.theme, state));
  assert.equal(listRunCardIds(historyTree).length, 7);
  assert.equal(env.setValueCallsDuringRender, 0);
});

test("2. Temps Clean finished -> skippedDirtyCount -> two-step Force clean and reset on filter/refresh", async () => {
  const env = resetHerdrTestEnv();
  const cliCalls = [];
  const view = createPanelView(async (args) => {
    cliCalls.push(args);
    if (args.includes("--yes")) {
      return {
        ok: true,
        data: { run: { id: args[1], worktree_kept: false } },
      };
    }
    return {
      ok: true,
      data: {
        counts: { cleaned: 1, skipped_live: 1, skipped_unmerged: 2, failed: 0 },
        skipped_unmerged_ids: ["r-wt-1", "r-wt-2"],
      },
    };
  });

  const emptyWtState = makeBaseState({
    runs: [{ id: "r-live", agent: "coder", machine: "local", status: "running", worktree_kept: true }],
  });
  const emptyTree = renderWithGuard(env, () => tempsMod.renderTemps(view, env.createCx(), env.theme, emptyWtState));
  const disabledCleanBtn = findById(emptyTree, "temps-btn-clean-all");
  assert.equal(collectText(disabledCleanBtn).join(""), "Clean finished (0)");
  assert.equal(disabledCleanBtn._handlers.click, undefined, "Clean finished (0) must be disabled");
  assert.equal(findById(emptyTree, "temps-btn-force-clean-all"), null);

  const state = makeBaseState({
    runs: [
      { id: "r-live", agent: "coder", machine: "local", status: "running", worktree_kept: true },
      { id: "r-wt-1", agent: "coder", machine: "local", status: "completed", worktree: "/tmp/wt1", worktree_kept: true },
      { id: "r-wt-2", agent: "coder", machine: "local", status: "aborted", worktree: "/tmp/wt2", worktree_kept: true },
    ],
  });

  const tree1 = renderWithGuard(env, () => tempsMod.renderTemps(view, env.createCx(), env.theme, state));
  const cleanAllBtn = findById(tree1, "temps-btn-clean-all");
  assert.equal(collectText(cleanAllBtn).join(""), "Clean finished (2)");
  cleanAllBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();

  assert.deepEqual(cliCalls, [["clean", "--all", "--json"]]);
  assert.equal(view.temps.skippedDirtyCount, 2);
  assert.equal(view.bumpCount, 1);
  assert.match(view.temps.status, /Cleaned 1 worktree\(s\) \(2 dirty\/unmerged, 1 live, 0 failed\)/);

  // First click on Force clean arms confirmForceClean without calling CLI
  const tree2 = renderWithGuard(env, () => tempsMod.renderTemps(view, env.createCx(), env.theme, state));
  const forceBtn1 = findById(tree2, "temps-btn-force-clean-all");
  assert.ok(forceBtn1, "expected Force clean button when skippedDirtyCount > 0");
  assert.equal(collectText(forceBtn1).join(""), "Force clean (2)");
  forceBtn1._handlers.click({}, env.createCx());
  assert.equal(view.temps.confirmForceClean, true);
  assert.equal(cliCalls.length, 1);

  const treeArmed = renderWithGuard(env, () => tempsMod.renderTemps(view, env.createCx(), env.theme, state));
  assert.equal(collectText(findById(treeArmed, "temps-btn-force-clean-all")).join(""), "Confirm force clean (2)?");

  // Filter change and refresh reset confirmForceClean
  findById(treeArmed, "temps-filter-worktrees")._handlers.click({}, env.createCx());
  assert.equal(view.temps.confirmForceClean, false);
  findById(treeArmed, "temps-btn-force-clean-all")._handlers.click({}, env.createCx());
  assert.equal(view.temps.confirmForceClean, true);
  findById(treeArmed, "temps-btn-refresh")._handlers.click({}, env.createCx());
  assert.equal(view.temps.confirmForceClean, false);
  assert.equal(view.forceRefreshCount, 1);

  // Arm then execute second click -> pins exact skipped run IDs (NEVER clean --all --yes)
  const treeRearm = renderWithGuard(env, () => tempsMod.renderTemps(view, env.createCx(), env.theme, state));
  findById(treeRearm, "temps-btn-force-clean-all")._handlers.click({}, env.createCx());
  const treeConfirm = renderWithGuard(env, () => tempsMod.renderTemps(view, env.createCx(), env.theme, state));
  findById(treeConfirm, "temps-btn-force-clean-all")._handlers.click({}, env.createCx());
  await env.flushSpawns();

  assert.deepEqual(cliCalls.slice(1), [
    ["clean", "r-wt-1", "--yes", "--json"],
    ["clean", "r-wt-2", "--yes", "--json"],
  ]);
  assert.equal(view.temps.confirmForceClean, false);
  assert.equal(view.temps.skippedDirtyCount, 0);
  assert.deepEqual(view.temps.skippedDirtyRunIds, []);
  assert.equal(view.bumpCount, 2);

  const treeAfter = renderWithGuard(env, () => tempsMod.renderTemps(view, env.createCx(), env.theme, state));
  assert.equal(findById(treeAfter, "temps-btn-force-clean-all"), null);
});

test("2b. C-184: bulk force-clean ignores newly finished runs, retains failed IDs, and fails closed without skipped_unmerged_ids", async () => {
  const env = resetHerdrTestEnv();
  const cliCalls = [];
  let mode = "with-ids";
  const view = createPanelView(async (args) => {
    cliCalls.push(args);
    if (args[1] === "--all") {
      if (mode === "no-ids") {
        return {
          ok: true,
          data: { counts: { cleaned: 0, skipped_live: 0, skipped_unmerged: 2, failed: 0 } },
        };
      }
      return {
        ok: true,
        data: {
          counts: { cleaned: 0, skipped_live: 0, skipped_unmerged: 2, failed: 0 },
          skipped_unmerged_ids: ["r-old-1", "r-old-2"],
        },
      };
    }
    if (args[1] === "r-old-2") {
      return { ok: false, error: "worktree locked" };
    }
    return { ok: true, data: { run: { id: args[1], worktree_kept: false } } };
  });

  const state = makeBaseState({
    runs: [
      { id: "r-old-1", agent: "coder", machine: "local", status: "completed", worktree: "/tmp/wt1", worktree_kept: true },
      { id: "r-old-2", agent: "coder", machine: "local", status: "completed", worktree: "/tmp/wt2", worktree_kept: true },
    ],
  });

  const t1 = renderWithGuard(env, () => tempsMod.renderTemps(view, env.createCx(), env.theme, state));
  findById(t1, "temps-btn-clean-all")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(view.temps.skippedDirtyRunIds, ["r-old-1", "r-old-2"]);

  // Newly finished dirty run r-new-3 appears after preview -> must NOT be force-cleaned.
  state.runs.push({ id: "r-new-3", agent: "coder", machine: "local", status: "completed", worktree: "/tmp/wt3", worktree_kept: true });

  const t2 = renderWithGuard(env, () => tempsMod.renderTemps(view, env.createCx(), env.theme, state));
  findById(t2, "temps-btn-force-clean-all")._handlers.click({}, env.createCx());
  const t3 = renderWithGuard(env, () => tempsMod.renderTemps(view, env.createCx(), env.theme, state));
  assert.equal(collectText(findById(t3, "temps-btn-force-clean-all")).join(""), "Confirm force clean (2)?");
  findById(t3, "temps-btn-force-clean-all")._handlers.click({}, env.createCx());
  await env.flushSpawns();

  assert.deepEqual(cliCalls.slice(1), [
    ["clean", "r-old-1", "--yes", "--json"],
    ["clean", "r-old-2", "--yes", "--json"],
  ]);
  assert.ok(!cliCalls.some((c) => c.includes("--all") && c.includes("--yes")));
  assert.deepEqual(view.temps.skippedDirtyRunIds, ["r-old-2"]);
  assert.equal(view.temps.skippedDirtyCount, 1);
  assert.match(view.temps.error, /r-old-2: worktree locked/);

  // Older CLI omitting skipped_unmerged_ids/skipped must NOT expose unrestricted Force clean.
  mode = "no-ids";
  const t4 = renderWithGuard(env, () => tempsMod.renderTemps(view, env.createCx(), env.theme, state));
  findById(t4, "temps-btn-clean-all")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(view.temps.skippedDirtyRunIds, []);
  assert.equal(view.temps.skippedDirtyCount, 0);
  assert.match(view.temps.error, /did not return skipped run IDs/);
  const t5 = renderWithGuard(env, () => tempsMod.renderTemps(view, env.createCx(), env.theme, state));
  assert.equal(findById(t5, "temps-btn-force-clean-all"), null);
});

test("7. Temps per-run Clean worktree uses two-step unmerged_work confirm, keys by run id, handles catch, and guards checking()", async () => {
  const env = resetHerdrTestEnv();
  const cliCalls = [];
  let shouldReject = false;
  const view = createPanelView(async (args) => {
    cliCalls.push(args);
    if (shouldReject) throw new Error("clean subprocess crashed");
    if (args[1] === "r-1" && !args.includes("--yes")) {
      return {
        ok: false,
        error: "Worktree has uncommitted or unmerged changes",
        data: { error: "unmerged_work", run_id: "r-1", dirty: true, commit_count: 2 },
      };
    }
    return { ok: true, data: { run: { id: args[1], worktree_kept: false } } };
  });
  view.client.inspectRunDiff = async (r) => ({
    worktree: r.worktree,
    base_commit: "abc1234",
    commitCount: 2,
    dirty: true,
    statusPorcelain: " M src/a.js\n?? src/b.js",
  });

  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: makeTestIdentityCtx(),
    beads: [{ id: "b-1", title: "Bead 1", status: "in_progress" }],
    runs: [
      { id: "r-1", agent: "coder", bead_id: "b-1", machine: "core:A-local", status: "completed", worktree: "/tmp/wt1", worktree_kept: true },
      { id: "r-2", agent: "coder", bead_id: "b-1", machine: "core:A-local", status: "completed", worktree: "/tmp/wt2", worktree_kept: true },
    ],
  });

  const tree1 = renderWithGuard(env, () => tempsMod.renderTemps(view, env.createCx(), env.theme, state));
  assertNonEchoTooltips(tree1, "temps-per-run-unarmed");

  // checking() === true must no-op
  env.checking = true;
  findById(tree1, "temps-clean-r-1")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(cliCalls.length, 0);
  env.checking = false;

  // First click on r-1 sends NO --yes
  findById(tree1, "temps-clean-r-1")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(cliCalls, [["clean", "r-1", "--json"]]);
  assert.equal(view.temps.confirmForceCleanRunId, "r-1");
  assert.match(view.temps.error, /2 dirty file\(s\)/);
  assert.match(view.temps.error, /2 unmerged commit\(s\)/);

  // Armed UI updates r-1 button to "Confirm force clean" while r-2 stays "Clean worktree"
  const treeArmed = renderWithGuard(env, () => tempsMod.renderTemps(view, env.createCx(), env.theme, state));
  assertNonEchoTooltips(treeArmed, "temps-per-run-armed");
  assert.equal(collectText(findById(treeArmed, "temps-clean-r-1")).join(""), "Confirm force clean");
  assert.equal(collectText(findById(treeArmed, "temps-clean-r-2")).join(""), "Clean worktree");
  assert.match(collectText(findById(treeArmed, "temps-feedback")).join(""), /2 dirty file\(s\)/);

  // Clicking r-2 while r-1 is armed must NOT pass --yes and must clear r-1's confirm
  findById(treeArmed, "temps-clean-r-2")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(cliCalls[1], ["clean", "r-2", "--json"]);
  assert.equal(view.temps.confirmForceCleanRunId, "");
  assert.equal(view.temps.status, "Cleaned worktree for r-2");

  // Re-arm r-1, then second click passes --yes
  const treeRearm = renderWithGuard(env, () => tempsMod.renderTemps(view, env.createCx(), env.theme, state));
  findById(treeRearm, "temps-clean-r-1")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(view.temps.confirmForceCleanRunId, "r-1");

  const treeConfirm = renderWithGuard(env, () => tempsMod.renderTemps(view, env.createCx(), env.theme, state));
  findById(treeConfirm, "temps-clean-r-1")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(cliCalls[3], ["clean", "r-1", "--json", "--yes"]);
  assert.equal(view.temps.confirmForceCleanRunId, "");
  assert.equal(view.temps.status, "Cleaned worktree for r-1");

  // Rejection in runTeamCli is caught and displayed inline
  shouldReject = true;
  const treeErr = renderWithGuard(env, () => tempsMod.renderTemps(view, env.createCx(), env.theme, state));
  findById(treeErr, "temps-clean-r-1")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.match(view.temps.error, /clean subprocess crashed/);
  assert.equal(view.temps.busy, false);
});
