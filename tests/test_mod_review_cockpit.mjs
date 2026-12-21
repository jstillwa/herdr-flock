import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  helpersMod,
  transportMod,
  panelsMod,
  inboxMod,
  drawerBeadMod as roomDrawerMod,
  tempsMod,
  findById,
  collectText,
  renderWithGuard,
  assertVisitedTooltips,
  makeBaseIdentityCtx as _makeBaseIdentityCtx,
  makeBaseState as _makeBaseState,
  createView as _createView,
} from "./_mod_test_helpers.mjs";

const makeBaseIdentityCtx = (alias = "box-b") => _makeBaseIdentityCtx(alias);
const createView = (_env, role, propsOverride, state) => _createView(role, propsOverride || {}, state);

function makeBaseState(overrides = {}) {
  return _makeBaseState({
    hubFeatures: ["snapshot", "handoffs"],
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx(),
    lastError: "",
    bdError: "",
    hubError: "",
    ...overrides,
  });
}

const SAMPLE_DIFF = [
  "diff --git a/hub/delivery.py b/hub/delivery.py",
  "index 1111111..2222222 100644",
  "--- a/hub/delivery.py",
  "+++ b/hub/delivery.py",
  "@@ -40,3 +40,4 @@ def send_loop():",
  "     keep_line()",
  "-    old_line()",
  "+    new_line()",
  "+    added_line()",
  "diff --git a/tests/test_hub.py b/tests/test_hub.py",
  "new file mode 100644",
  "--- /dev/null",
  "+++ b/tests/test_hub.py",
  "@@ -0,0 +1,2 @@",
  "+def test_ok():",
  "+    assert True",
].join("\n");

test("1. parseUnifiedDiff and line comment formatting parse hunks, line numbers, dirty files, and steer text", () => {
  const parsed = helpersMod.parseUnifiedDiff(SAMPLE_DIFF, " M hub/delivery.py\n?? untracked.txt\n");
  assert.equal(parsed.files.length, 3);
  assert.equal(parsed.totalInsertions, 4);
  assert.equal(parsed.totalDeletions, 1);

  const f0 = parsed.files[0];
  assert.equal(f0.path, "hub/delivery.py");
  assert.equal(f0.status, "M");
  assert.equal(f0.dirty, true);
  assert.equal(f0.insertions, 2);
  assert.equal(f0.deletions, 1);
  assert.equal(f0.hunks[0].lines.length, 4);
  assert.deepEqual(
    f0.hunks[0].lines.map((l) => [l.kind, l.oldLine, l.newLine, l.lineNum]),
    [
      ["ctx", 40, 40, 40],
      ["del", 41, null, 41],
      ["add", null, 41, 41],
      ["add", null, 42, 42],
    ],
  );

  const f1 = parsed.files[1];
  assert.equal(f1.path, "tests/test_hub.py");
  assert.equal(f1.status, "A");
  assert.equal(f1.dirty, false);

  const f2 = parsed.files[2];
  assert.equal(f2.path, "untracked.txt");
  assert.equal(f2.status, "?");
  assert.equal(f2.dirty, true);

  const selected = { file: "hub/delivery.py", lineNum: 42, kind: "add", text: "    added_line()" };
  const beadBody = helpersMod.formatLineCommentBody(selected, "Handle empty queue");
  assert.match(beadBody, /`hub\/delivery\.py:42` \(\+\)/);
  assert.match(beadBody, /> added_line\(\)/);
  assert.match(beadBody, /Handle empty queue/);

  const steerMsg = helpersMod.formatLineSteerMessage("herdr-12", selected, "Handle empty queue");
  assert.equal(steerMsg, "Review comment on herdr-12 (hub/delivery.py:42): Handle empty queue");
});

test("2. inspectRunDiffBundle supports dirty worktree diff, repo branch fallback, invalid branch, and checking()", async () => {
  const env = resetHerdrTestEnv();
  const idCtx = makeBaseIdentityCtx();

  env.checking = true;
  const chk = await transportMod.inspectRunDiffBundle({ worktree: "/tmp/wt", machine: "core:A-local" }, idCtx);
  assert.equal(chk.ok, false);
  env.checking = false;

  const unres = await transportMod.inspectRunDiffBundle(
    { worktree: "/tmp/wt", machine: "core:A-local", identity_state: "unresolved" },
    idCtx,
  );
  assert.equal(unres.ok, false);

  // Dirty worktree uses `git diff --no-color <base_commit>`
  env.execImpl = async (_cmd, args, opts) => {
    if (opts.cwd === "/tmp/wt" && args[0] === "status") {
      return { code: 0, stdout: " M hub/delivery.py\n", stderr: "" };
    }
    if (opts.cwd === "/tmp/wt" && args[0] === "diff") {
      assert.deepEqual(args, ["diff", "--no-color", "abc1234"]);
      return { code: 0, stdout: SAMPLE_DIFF, stderr: "" };
    }
    return { code: 1, stdout: "", stderr: "unexpected" };
  };
  const wtRes = await transportMod.inspectRunDiffBundle(
    { worktree: "/tmp/wt", base_commit: "abc1234", machine: "core:A-local" },
    idCtx,
  );
  assert.equal(wtRes.ok, true);
  assert.equal(wtRes.statusPorcelain, " M hub/delivery.py");
  assert.match(wtRes.rawDiff, /hub\/delivery\.py/);

  // Missing worktree falls back to repo branch diff, and invalid branch is rejected
  const badRes = await transportMod.inspectRunDiffBundle(
    { repo: "/tmp/repo", branch: "-evil", machine: "core:A-local" },
    idCtx,
  );
  assert.equal(badRes.ok, false);
  assert.match(badRes.error, /Refusing invalid branch name/);

  env.execImpl = async (_cmd, args, opts) => {
    assert.equal(opts.cwd, "/tmp/repo");
    assert.deepEqual(args, ["diff", "--no-color", "main...refs/heads/feat/herdr-12"]);
    return { code: 0, stdout: SAMPLE_DIFF, stderr: "" };
  };
  const repoRes = await transportMod.inspectRunDiffBundle(
    { repo: "/tmp/repo", branch: "feat/herdr-12", base_branch: "main", machine: "core:A-local" },
    idCtx,
  );
  assert.equal(repoRes.ok, true);
  assert.match(repoRes.rawDiff, /tests\/test_hub\.py/);
});

test("3. Review & Merge cockpit opens from Inbox/Detail/Drawer/Temps, shows file list/hunks/overlaps, steers on line comment, and merges safely", async () => {
  const env = resetHerdrTestEnv({
    terminals: [
      {
        address: "local/t-coder",
        name: "Coder",
        state: "live",
        status: "idle",
        labels: { "team.agent": "coder", "team.bead": "herdr-12" },
      },
    ],
    execImpl: async (cmd, args) => {
      if (cmd === "git" && args[0] === "status") {
        return { code: 0, stdout: " M hub/delivery.py\n", stderr: "" };
      }
      if (cmd === "git" && args[0] === "diff" && args[1] === "--no-color") {
        return { code: 0, stdout: SAMPLE_DIFF, stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const state = makeBaseState({
    beads: [
      {
        id: "herdr-12",
        title: "Harden delivery loop",
        status: "in_progress",
        labels: ["stage:review"],
      },
    ],
    runs: [
      {
        id: "r-12",
        bead_id: "herdr-12",
        agent: "coder",
        machine: "core:A-local",
        terminal: "core:A-local/t-coder",
        lead_addr: "human",
        repo: "/tmp/repo",
        worktree: "/tmp/wt-12",
        branch: "feat/herdr-12",
        base_commit: "abc1234",
        base_branch: "main",
        status: "completed",
        worktree_kept: true,
      },
    ],
    handoffs: [
      {
        id: "h-12",
        bead_id: "herdr-12",
        run_id: "r-12",
        outcome: "review",
        verification: { cmd: "pytest -q", exit_code: 0 },
        created_at: "2026-12-01T12:00:00Z",
      },
    ],
    assignments: [
      {
        bead_id: "herdr-12",
        owner: "coder",
        column: "Awaiting merge",
        state: "awaiting_merge",
        machine: "core:A-local",
      },
    ],
  });

  // Entry buttons open review-cockpit overlay
  const ibView = createView(env, "panel", {}, state);
  const ibTree = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  findById(ibTree, "inbox-review-cockpit-herdr-12")._handlers.click({}, env.createCx());
  assert.equal(env.openOverlayCalls.at(-1).props.overlayKind, "review-cockpit");
  assert.equal(env.openOverlayCalls.at(-1).props.beadId, "herdr-12");

  const drawerView = createView(env, "room-drawer", {}, state);
  const drawerTree = renderWithGuard(env, () =>
    roomDrawerMod.renderBeadDrawerTab(drawerView, env.theme, state, { bead: state.beads[0] }, "herdr-12", state.runs[0]),
  );
  findById(drawerTree, "room-act-review-cockpit")._handlers.click({}, env.createCx());
  assert.equal(env.openOverlayCalls.at(-1).props.overlayKind, "review-cockpit");

  const tempsView = createView(env, "panel", {}, state);
  const tempsTree = renderWithGuard(env, () => tempsMod.renderTemps(tempsView, env.createCx(), env.theme, state));
  findById(tempsTree, "temps-review-r-12")._handlers.click({}, env.createCx());
  assert.equal(env.openOverlayCalls.at(-1).props.overlayKind, "review-cockpit");

  // Mount and test the cockpit overlay
  env.props = { role: "overlay", overlayKind: "review-cockpit", beadId: "herdr-12", runId: "r-12", overlay: "ov-rc-1" };
  const ovView = createView(env, "overlay", env.props, state);
  const cliCalls = [];
  const commentsPosted = [];
  const movedCols = [];
  let allowClose = false;

  ovView.client.addBeadComment = async (id, text, author) => {
    commentsPosted.push({ id, text, author });
    return { ok: true };
  };
  ovView.client.moveBeadToColumn = async (bead, col) => {
    movedCols.push({ id: bead.id, col });
    return { ok: true };
  };
  ovView.client.runTeamCli = async (args) => {
    cliCalls.push(args);
    if (args[0] === "merge" && args.includes("--dry-run")) {
      return {
        ok: true,
        data: {
          dry_run: true,
          can_merge: true,
          run_id: "r-12",
          bead_id: "herdr-12",
          branch: "feat/herdr-12",
          into_branch: "main",
          commit_count: 2,
          overlaps: [
            {
              file: "hub/delivery.py",
              run_id: "r-14",
              bead_id: "herdr-14",
              agent: "reviewer",
              status: "running",
              dirty: true,
              committed: false,
            },
          ],
          integration_suggestion: "Overlap on 1 file(s) with herdr-14 (reviewer); merge carefully.",
          blockers: [],
          warnings: [],
        },
      };
    }
    if (args[0] === "merge" && args.includes("--close")) {
      return {
        ok: true,
        data: allowClose
          ? { ok: true, merged: true, branch: "feat/herdr-12", into_branch: "main", closed: true, outcome: "done" }
          : {
              ok: true,
              merged: true,
              branch: "feat/herdr-12",
              into_branch: "main",
              closed: false,
              outcome: "review",
              verification_gate: { downgraded: true, reason: "Passing verification required" },
            },
      };
    }
    if (args[0] === "merge") {
      return {
        ok: true,
        data: { ok: true, merged: true, branch: "feat/herdr-12", into_branch: "main" },
      };
    }
    if (args[0] === "send") {
      return { ok: true, data: { sent: true, queued: false } };
    }
    return { ok: true, data: {} };
  };

  panelsMod.mountOverlay(ovView, env.props, env.createCx(), () => null);
  await env.flushSpawns();

  const tree1 = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, state));
  assertVisitedTooltips(tree1, "review-cockpit");

  // Verify verification badge, overlap warning, file list, and hunks rendered
  assert.match(collectText(findById(tree1, "ov-cockpit-verify-badge")).join(""), /verified: pytest -q/);
  const overlapText = collectText(findById(tree1, "ov-cockpit-overlaps")).join("\n");
  assert.match(overlapText, /hub\/delivery\.py also dirty in herdr-14 \(reviewer\)/);
  assert.match(overlapText, /Overlap on 1 file\(s\) with herdr-14/);
  assert.ok(findById(tree1, "ov-cockpit-file-0"));
  assert.ok(findById(tree1, "ov-cockpit-file-1"));

  // Click a diff line -> selects line, updates label, focuses input, zero render set_value
  const lineEl = findById(tree1, "ov-cockpit-line-l-0-0-3");
  assert.ok(lineEl, "expected clickable hunk line");
  lineEl._handlers.click({}, env.createCx());
  assert.equal(ovView.overlayState.selectedLine.file, "hub/delivery.py");
  assert.equal(ovView.overlayState.selectedLine.lineNum, 42);
  assert.equal(ovView.overlayState.lineCommentInput.is_focused(), true);

  // Type line comment and click Comment -> Steer
  ovView.overlayState.lineCommentInput.set_value("Check retry backoff");
  ovView.overlayState.lineCommentInput._emit("change", {}, env.createCx());
  const treeWithComment = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, state));
  assert.match(collectText(findById(treeWithComment, "ov-cockpit-selected-line")).join(""), /hub\/delivery\.py:42/);

  findById(treeWithComment, "ov-cockpit-comment-steer")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(commentsPosted.length, 1);
  assert.match(commentsPosted[0].text, /hub\/delivery\.py:42/);
  assert.match(commentsPosted[0].text, /Check retry backoff/);
  const sendCall = cliCalls.find((c) => c[0] === "send");
  assert.deepEqual(sendCall, [
    "send",
    "--mode",
    "steer",
    "--kind",
    "request",
    "--from",
    "human",
    "--json",
    "--bead",
    "herdr-12",
    "--",
    "local/t-coder",
    "Review comment on herdr-12 (hub/delivery.py:42): Check retry backoff",
  ]);

  // Clicking file 1 switches selected file and clears line selection from file 0
  findById(treeWithComment, "ov-cockpit-file-1")._handlers.click({}, env.createCx());
  assert.equal(ovView.overlayState.selectedFile, "tests/test_hub.py");
  assert.equal(ovView.overlayState.selectedLine, null);
  const treeFile1 = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, state));
  assert.match(collectText(findById(treeFile1, "ov-cockpit-hunks-pane")).join("\n"), /def test_ok\(\):/);

  // Request changes posts comment, moves to In Progress, and steers
  ovView.overlayState.lineCommentInput.set_value("Add regression test");
  ovView.overlayState.lineCommentInput._emit("change", {}, env.createCx());
  const treeReq = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, state));
  findById(treeReq, "ov-cockpit-req-changes")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(commentsPosted.length, 2);
  assert.deepEqual(movedCols, [{ id: "herdr-12", col: "In Progress" }]);

  // Two-step Merge... -> Confirm merge (2) -> runs team merge --dry-run then team merge
  const treeMerge1 = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, state));
  const mergeExecBefore = cliCalls.filter((c) => c[0] === "merge" && !c.includes("--dry-run")).length;
  findById(treeMerge1, "ov-cockpit-merge")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(ovView.overlayState.confirmMergeAction, "merge");
  assert.equal(cliCalls.filter((c) => c[0] === "merge" && !c.includes("--dry-run")).length, mergeExecBefore);

  const treeMergeArmed = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, state));
  assert.equal(collectText(findById(treeMergeArmed, "ov-cockpit-merge")).join(""), "Confirm merge (2)");
  findById(treeMergeArmed, "ov-cockpit-merge")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(cliCalls.find((c) => c[0] === "merge" && !c.includes("--dry-run") && !c.includes("--close")), [
    "merge",
    "r-12",
    "--json",
  ]);

  // Two-step Merge + Close: keeps overlay open when verification gate downgrades, closes when closed: true
  const treeMC1 = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, state));
  findById(treeMC1, "ov-cockpit-merge-close")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(ovView.overlayState.confirmMergeAction, "merge_close");

  const treeMCArmed = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, state));
  findById(treeMCArmed, "ov-cockpit-merge-close")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(env.closeOverlayCalls.length, 0);
  assert.match(ovView.overlayState.error, /Passing verification required/);

  // Retry Merge + Close with passing gate -> closes overlay after await
  allowClose = true;
  const treeMC2 = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, state));
  findById(treeMC2, "ov-cockpit-merge-close")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  const treeMC2Armed = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, state));
  findById(treeMC2Armed, "ov-cockpit-merge-close")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(env.closeOverlayCalls.length, 1);
  assert.equal(env.closeOverlayCalls[0].id, "ov-rc-1");

  // checking() === true blocks cockpit actions
  env.checking = true;
  const beforeChkCalls = cliCalls.length;
  findById(treeMC2Armed, "ov-cockpit-refresh")._handlers.click({}, env.createCx());
  findById(treeMC2Armed, "ov-cockpit-merge")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(cliCalls.length, beforeChkCalls);
});

test("4. C-187: Cockpit keys merge queue lookup by exact linkedRun.id instead of sibling run on same bead", async () => {
  const env = resetHerdrTestEnv();
  const state = makeBaseState({
    hubFeatures: ["snapshot", "handoffs", "merge_queue"],
    beads: [{ id: "b-multi", title: "Multi-run bead", status: "in_progress" }],
    runs: [
      {
        id: "r-A",
        bead_id: "b-multi",
        agent: "coder",
        machine: "core:A-local",
        repo: "/tmp/repo",
        worktree: "/tmp/wt-A",
        branch: "feat/r-A",
        base_branch: "main",
        status: "completed",
        worktree_kept: true,
      },
      {
        id: "r-B",
        bead_id: "b-multi",
        agent: "coder",
        machine: "core:A-local",
        repo: "/tmp/repo",
        worktree: "/tmp/wt-B",
        branch: "feat/r-B",
        base_branch: "main",
        status: "completed",
        worktree_kept: true,
      },
    ],
    mergeQueue: [
      {
        id: "mq-B",
        bead_id: "b-multi",
        run_id: "r-B",
        branch: "feat/r-B",
        status: "bounced",
        phase: "bounced",
        error: "conflict on r-B",
        created_at: "2026-12-20T12:00:00Z",
      },
    ],
  });

  env.props = { role: "overlay", overlayKind: "review-cockpit", beadId: "b-multi", runId: "r-A", overlay: "ov-rc-mq" };
  const ovView = createView(env, "overlay", env.props, state);
  const enqueueCalls = [];
  const retryCalls = [];
  ovView.client.enqueueMergeQueue = async (body) => {
    enqueueCalls.push(body);
    return { id: "mq-A", branch: "feat/r-A", base_branch: "main" };
  };
  ovView.client.retryMergeQueue = async (id, body) => {
    retryCalls.push({ id, body });
    return { id, branch: "feat/r-B" };
  };

  panelsMod.mountOverlay(ovView, env.props, env.createCx(), () => null);
  await env.flushSpawns();

  // r-A has no mergeQueue item even though r-B has a newer bounced entry on the same bead.
  const tree1 = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, state));
  const qBtn1 = findById(tree1, "ov-cockpit-queue-merge");
  assert.equal(collectText(qBtn1).join(""), "Queue Merge");
  assert.equal(findById(tree1, "ov-cockpit-mq-bounce"), null);

  qBtn1._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(enqueueCalls, [{ target_id: "r-A", close_on_merge: true }]);
  assert.equal(retryCalls.length, 0);

  // When r-A has its own older queued entry while r-B has a newer bounced entry, show r-A's entry.
  state.mergeQueue.push({
    id: "mq-A-own",
    bead_id: "b-multi",
    run_id: "r-A",
    branch: "feat/r-A",
    status: "queued",
    phase: "queued",
    created_at: "2026-12-20T11:00:00Z",
  });
  const tree2 = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, state));
  assert.equal(collectText(findById(tree2, "ov-cockpit-queue-merge")).join(""), "Queued (queued)");
  assert.equal(findById(tree2, "ov-cockpit-mq-bounce"), null);

  // Without a linked run, bead-level fallback still surfaces mqByBead[beadId].
  const noRunState = { ...state, runs: [] };
  ovView.overlayState.runId = "";
  const tree3 = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, noRunState));
  assert.equal(collectText(findById(tree3, "ov-cockpit-queue-merge")).join(""), "Retry Queue");
});

test("parseUnifiedDiff tracks hunk line counts so ---/+++/rename/@@ content lines never corrupt headers (C-197)", () => {
  const sqlDiff = [
    "diff --git a/schema.sql b/schema.sql",
    "index 1111111..2222222 100644",
    "--- a/schema.sql",
    "+++ b/schema.sql",
    "@@ -1,3 +1,3 @@",
    " SELECT 1;",
    "--- old comment",
    "+++ new_expr",
    "rename to x",
    "@@ -10 +10,2 @@",
    "-old_single",
    "+new_one",
    "+new_two",
    "\\ No newline at end of file",
  ].join("\n");
  const parsed = helpersMod.parseUnifiedDiff(sqlDiff, "");
  assert.equal(parsed.files.length, 1);
  const f = parsed.files[0];
  assert.equal(f.path, "schema.sql");
  assert.equal(f.oldPath, "schema.sql");
  assert.equal(f.status, "M");
  assert.equal(f.insertions, 3);
  assert.equal(f.deletions, 2);
  assert.equal(f.hunks.length, 2);
  assert.deepEqual(
    f.hunks[0].lines.map((l) => [l.kind, l.oldLine, l.newLine, l.text]),
    [
      ["ctx", 1, 1, "SELECT 1;"],
      ["del", 2, null, "-- old comment"],
      ["add", null, 2, "++ new_expr"],
      ["ctx", 3, 3, "rename to x"],
    ],
  );
  assert.deepEqual(
    f.hunks[1].lines.map((l) => [l.kind, l.oldLine, l.newLine, l.text]),
    [
      ["del", 10, null, "old_single"],
      ["add", null, 10, "new_one"],
      ["add", null, 11, "new_two"],
      ["meta", null, null, "\\ No newline at end of file"],
    ],
  );

  // Content line starting with "@@ " inside an active hunk stays content instead of splitting the hunk.
  const nestedHeaderDiff = [
    "diff --git a/doc.md b/doc.md",
    "--- a/doc.md",
    "+++ b/doc.md",
    "@@ -1,2 +1,2 @@",
    " intro",
    "@@ -9,9 +9,9 @@ literal",
  ].join("\n");
  const parsed2 = helpersMod.parseUnifiedDiff(nestedHeaderDiff, "");
  assert.equal(parsed2.files[0].hunks.length, 1);
  assert.equal(parsed2.files[0].hunks[0].lines.length, 2);
  assert.equal(parsed2.files[0].hunks[0].lines[1].text, "@@ -9,9 +9,9 @@ literal");
});

test("inspectRunDiffBundle and reloadReviewCockpit surface git diff failure even when statusPorcelain is non-empty (C-198)", async () => {
  const env = resetHerdrTestEnv();
  const idCtx = makeBaseIdentityCtx();
  const { reloadReviewCockpit } = await import("../herdr/mods/team/views/overlays/review_cockpit_actions.js");
  env.execImpl = async (_cmd, args) => {
    if (args[0] === "status") {
      return { code: 0, stdout: " M a.js\n", stderr: "" };
    }
    if (args[0] === "diff") {
      return { code: 128, stdout: "", stderr: "fatal: bad object" };
    }
    return { code: 0, stdout: "", stderr: "" };
  };
  const run = { id: "r-dirty", worktree: "/tmp/wt", machine: "core:A-local", base_commit: "deadbeef" };
  const bundle = await transportMod.inspectRunDiffBundle(run, idCtx);
  assert.equal(bundle.ok, false);
  assert.equal(bundle.statusPorcelain, " M a.js");
  assert.match(bundle.error, /bad object/);

  const state = makeBaseState({ runs: [run], beads: [{ id: "b-1", title: "Dirty", status: "in_progress" }] });
  const ovView = createView(env, "overlay", { overlay: "ov-1", overlayKind: "review-cockpit", beadId: "b-1", runId: "r-dirty" }, state);
  ovView.overlayState = { kind: "review-cockpit", beadId: "b-1", runId: "r-dirty", selectedFile: "__all__", loadSeq: 0 };
  reloadReviewCockpit(ovView, env.createCx());
  await env.flushSpawns();
  assert.match(ovView.overlayState.diffError, /bad object/);
  assert.equal(ovView.overlayState.parsedDiff?.files?.length, 1);
  assert.equal(ovView.overlayState.parsedDiff.files[0].path, "a.js");
  assert.equal(ovView.overlayState.parsedDiff.files[0].dirty, true);
});

test("resolveRunExecTarget agrees between diff and merge on empty run.machine (F-088)", async () => {
  const env = resetHerdrTestEnv();
  const idCtx = makeBaseIdentityCtx();
  const run = { id: "r-empty-mach", worktree: "/tmp/wt", repo: "/tmp/repo", branch: "feat/x", machine: "" };

  const diffWithCtx = await transportMod.inspectRunDiff(run, idCtx);
  const previewWithCtx = await helpersMod.previewBranchMerge(run, idCtx);
  const mergeWithCtx = await helpersMod.mergeBranch(run, "", idCtx);
  assert.match(diffWithCtx.error, /unresolved/i);
  assert.equal(previewWithCtx.ok, false);
  assert.match(previewWithCtx.error, /unresolved/i);
  assert.equal(mergeWithCtx.ok, false);
  assert.match(mergeWithCtx.error, /unresolved/i);

  const seenOns = [];
  env.execImpl = async (_cmd, args, opts) => {
    seenOns.push(opts?.on);
    if (args[0] === "rev-parse") return { code: 0, stdout: "main\n", stderr: "" };
    if (args[0] === "rev-list") return { code: 0, stdout: "1\n", stderr: "" };
    return { code: 0, stdout: "", stderr: "" };
  };
  const diffNoCtx = await transportMod.inspectRunDiff(run, null);
  const previewNoCtx = await helpersMod.previewBranchMerge(run, null);
  assert.equal(diffNoCtx.error, "");
  assert.equal(previewNoCtx.ok, true);
  assert.ok(seenOns.length >= 2 && seenOns.every((on) => on === null), "both diff and merge must run locally when identityCtx is absent");
});
