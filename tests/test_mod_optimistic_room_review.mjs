import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  clientMod,
  boardMod,
  inboxMod,
  roomMod,
  tempsMod,
  overviewMod,
  drawerBeadMod,
  uiMod,
  panelsMod,
  findById,
  collectText,
  makeBaseIdentityCtx,
  makeBaseState,
  createView,
  renderWithGuard,
} from "./_mod_test_helpers.mjs";

const roomAgentMod = await import("../herdr/mods/team/views/room/drawer_agent.js");

function hasSpinningIcon(node) {
  if (!node || typeof node !== "object") return false;
  if (node.tag === "svg") {
    const calls = Array.isArray(node._calls) ? node._calls : [];
    const hasSpin = calls.some(([m]) => m === "spin");
    const isSpinner = String(node._props?.path || node._args?.[0] || "").includes("spinner.svg");
    if (hasSpin || isSpinner) return true;
  }
  for (const child of node._children || []) {
    if (hasSpinningIcon(child)) return true;
  }
  return false;
}

test("1. Rank 3 (Room Composer Send/Steer): instant clear + queued strip pending item, snapshot-before-return, failure rollback, checking()", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: "box", layout: "ready" }],
    terminals: [
      { address: "local/t1", name: "Alice", state: "live", status: "working", labels: { "team.agent": "coder", "team.bead": "b-1" } },
      { address: "box/t1", name: "Bob", state: "live", status: "idle", labels: { "team.agent": "reviewer" } },
    ],
    focused: { agent: "local/t1", terminal: "local/t1" },
  });
  const idCtx = makeBaseIdentityCtx("box");
  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: idCtx,
    agentProfiles: [
      { slug: "coder", display_name: "Alice", role: "Worker" },
      { slug: "reviewer", display_name: "Bob", role: "Reviewer" },
    ],
    messages: [
      { id: "m-old", from_addr: "human", to_addr: "core:A-local/t1", status: "queued", body: "Existing queued", created_at: "2026-04-16T09:00:00Z" },
    ],
  });

  const roomView = createView("room-composer", {}, state);
  roomView.client.refreshAll = () => {
    throw new Error("Room composer send must NOT call refreshAll");
  };
  let resolveCli;
  const cliCalls = [];
  roomView.client.runTeamCli = (args) => {
    cliCalls.push(args);
    return new Promise((resolve) => {
      resolveCli = resolve;
    });
  };

  // checking() guard no-ops
  roomView.composerInput.set_value("Guarded msg");
  roomView.composerText = "Guarded msg";
  env.checking = true;
  roomMod.submitRoomComposer(roomView, env.createCx(), roomView.client.snapshot());
  assert.equal(cliCalls.length, 0);
  assert.equal(roomView.composerText, "Guarded msg");
  env.checking = false;

  // Submit in Send mode -> clears input immediately + appends pending item in rm-queued-strip + spinner on submit
  roomView.composerInput.set_value("Check edge cases");
  roomView.composerText = "Check edge cases";
  roomMod.submitRoomComposer(roomView, env.createCx(), roomView.client.snapshot());

  assert.equal(roomView.composerText, "");
  assert.equal(roomView.composerInput.value(), "");
  assert.equal(roomView.composerSendingAddrs.has("core:A-local/t1"), true);

  const treePending = renderWithGuard(env, () =>
    roomMod.renderRoomComposer(roomView, env.createCx(), env.theme, roomView.client.snapshot()),
  );
  const stripPending = findById(treePending, "rm-queued-strip");
  assert.ok(stripPending, "expected rm-queued-strip immediately");
  assert.ok(collectText(stripPending).join(" ").includes("Check edge cases"));
  assert.ok(collectText(stripPending).join(" ").includes("Sending..."));
  const submitBtnPending = findById(treePending, "room-composer-submit");
  assert.equal(collectText(submitBtnPending).join(""), "Sending...");
  assert.equal(hasSpinningIcon(submitBtnPending), true, "submit button must show spinner while sending");

  // Stale snapshot arriving BEFORE CLI returns keeps the pending item in rm-queued-strip
  await roomView.client.applyHubSnapshot({
    api_version: 1,
    features: ["snapshot"],
    messages: [
      { id: "m-old", from_addr: "human", to_addr: "core:A-local/t1", status: "queued", body: "Existing queued", created_at: "2026-04-16T09:00:00Z" },
    ],
  });
  const treeStaleSnap = renderWithGuard(env, () =>
    roomMod.renderRoomComposer(roomView, env.createCx(), env.theme, roomView.client.snapshot()),
  );
  assert.ok(collectText(findById(treeStaleSnap, "rm-queued-strip")).join(" ").includes("Check edge cases"));

  // Fresh snapshot arriving BEFORE CLI returns containing the server message clears overlay with ZERO duplicate
  await roomView.client.applyHubSnapshot({
    api_version: 1,
    features: ["snapshot"],
    messages: [
      { id: "m-srv-1", from_addr: "human", to_addr: "core:A-local/t1", status: "queued", body: "Check edge cases", created_at: "2026-04-16T10:00:00Z" },
      { id: "m-old", from_addr: "human", to_addr: "core:A-local/t1", status: "queued", body: "Existing queued", created_at: "2026-04-16T09:00:00Z" },
    ],
  });
  assert.equal(uiMod.hasPendingOverlay(roomView.client, "message"), false, "overlay must clear when server snapshot includes message");
  const treeFreshSnap = renderWithGuard(env, () =>
    roomMod.renderRoomComposer(roomView, env.createCx(), env.theme, roomView.client.snapshot()),
  );
  const stripFreshText = collectText(findById(treeFreshSnap, "rm-queued-strip")).join(" ");
  assert.equal(stripFreshText.split("Check edge cases").length - 1, 1, "must not duplicate message");
  assert.ok(findById(treeFreshSnap, "rm-queued-deliver-m-srv-1"));

  resolveCli({ ok: true, code: 0, data: { sent: false, queued: true, message: { id: "m-srv-1", status: "queued" } } });
  await env.flushSpawns();
  assert.equal(roomView.composerSendingAddrs.has("core:A-local/t1"), false);
  assert.match(roomView.composerStatus, /^Queued for Alice/);

  // Failure rollback: removes pending item, restores draft, surfaces Switch to Steer
  let rejectCli;
  roomView.client.runTeamCli = () => new Promise((resolve) => {
    rejectCli = resolve;
  });
  roomView.composerInput.set_value("Retry me");
  roomView.composerText = "Retry me";
  roomMod.submitRoomComposer(roomView, env.createCx(), roomView.client.snapshot());
  assert.equal(roomView.composerText, "");
  assert.equal(uiMod.hasPendingOverlay(roomView.client, "message"), true);

  await Promise.resolve();
  await Promise.resolve();
  rejectCli({ ok: false, code: 1, error: "Agent busy / unread" });
  await env.flushSpawns();
  assert.equal(uiMod.hasPendingOverlay(roomView.client, "message"), false);
  assert.equal(roomView.composerText, "Retry me", "draft must roll back on failure");
  assert.equal(roomView.composerInput.value(), "Retry me");
  assert.match(roomView.composerError, /Agent busy/);
  assert.equal(roomView.composerCanSwitchSteer, true);

  // Mid-flight terminal switch + failure restores draft for Alice and emits error toast
  roomMod.submitRoomComposer(roomView, env.createCx(), roomView.client.snapshot());
  env.focused = { agent: "box/t1", terminal: "box/t1" };
  renderWithGuard(env, () =>
    roomMod.renderRoomComposer(roomView, env.createCx(), env.theme, roomView.client.snapshot()),
  );
  await env.createCx().sleep(0);
  await Promise.resolve();
  await Promise.resolve();
  rejectCli({ ok: false, code: 1, error: "Target unreachable" });
  await env.flushSpawns();
  assert.equal(roomView.composerDraftsByAddr["core:A-local/t1"], "Retry me");
  assert.equal(env.notifyCalls.at(-1)?.level, "error");
});

test("2. Rank 10 (Inbox Composer Send/Steer): instant clear + Everyone feed prepend, snapshot-before-return, failure rollback", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: "box", layout: "ready" }],
    terminals: [
      { address: "local/t1", name: "Alice", state: "live", status: "idle", labels: { "team.agent": "coder" } },
    ],
    focused: { agent: "local/t1" },
  });
  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("box"),
    agentProfiles: [{ slug: "coder", display_name: "Alice", role: "Worker" }],
    messages: [
      { id: "m-1", from_addr: "human", to_addr: "core:A-local/t1", status: "delivered", body: "Earlier msg", created_at: "2026-04-16T09:00:00Z" },
    ],
  });

  const ibView = createView("panel", {}, state);
  ibView.client.refreshAll = () => {
    throw new Error("Inbox composer send must NOT call refreshAll");
  };
  let resolveSend;
  ibView.client.runTeamCli = () => new Promise((resolve) => {
    resolveSend = resolve;
  });

  renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, ibView.client.snapshot()));
  ibView.inbox.composerInput.set_value("Inbox optimistic msg");
  ibView.inbox.composerText = "Inbox optimistic msg";
  inboxMod.submitInboxComposer(ibView, env.createCx(), ibView.client.snapshot());

  assert.equal(ibView.inbox.composerText, "");
  assert.equal(ibView.inbox.composerInput.value(), "");
  const treePending = renderWithGuard(env, () =>
    inboxMod.renderInbox(ibView, env.createCx(), env.theme, ibView.client.snapshot()),
  );
  const scrollText = collectText(findById(treePending, "inbox-messages-scroll")).join(" ");
  assert.ok(scrollText.includes("Inbox optimistic msg"));
  assert.ok(scrollText.indexOf("Inbox optimistic msg") < scrollText.indexOf("Earlier msg"), "pending item must prepend");
  const sendBtn = findById(treePending, "inbox-composer-send");
  assert.equal(collectText(sendBtn).join(""), "Sending...");
  assert.equal(hasSpinningIcon(sendBtn), true);

  // Stale snapshot before return keeps pending item; fresh snapshot clears cleanly
  await ibView.client.applyHubSnapshot({
    api_version: 1,
    features: ["snapshot"],
    messages: [{ id: "m-1", from_addr: "human", to_addr: "core:A-local/t1", status: "delivered", body: "Earlier msg", created_at: "2026-04-16T09:00:00Z" }],
  });
  assert.equal(uiMod.hasPendingOverlay(ibView.client, "message"), true);

  resolveSend({ ok: false, code: 1, error: "busy" });
  await env.flushSpawns();
  assert.equal(uiMod.hasPendingOverlay(ibView.client, "message"), false);
  assert.equal(ibView.inbox.composerText, "Inbox optimistic msg", "draft restored on failure");
  assert.match(ibView.inbox.composerError, /Target busy/);

  // Successful send commits delivered message without refreshAll
  ibView.client.runTeamCli = async () => ({ ok: true, code: 0, data: { sent: true, queued: false } });
  inboxMod.submitInboxComposer(ibView, env.createCx(), ibView.client.snapshot());
  await env.flushSpawns();
  const treeDone = renderWithGuard(env, () =>
    inboxMod.renderInbox(ibView, env.createCx(), env.theme, ibView.client.snapshot()),
  );
  assert.ok(collectText(findById(treeDone, "inbox-messages-scroll")).join(" ").includes("Inbox optimistic msg"));
});

test("3. Rank 11+12+18 (Inbox Review Card & Review Cockpit): optimistic request changes, spinner-in-place Approve/Merge, bg detach & rollback", async () => {
  const env = resetHerdrTestEnv({
    terminals: [{ address: "local/t-coder", name: "coder", state: "live", status: "idle" }],
  });
  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("box"),
    beads: [
      { id: "b-rev-1", title: "Review One", status: "in_progress", priority: 1, labels: ["stage:review"], comments: [] },
      { id: "b-rev-2", title: "Review Two", status: "in_progress", priority: 2, labels: ["stage:review"], comments: [] },
    ],
    runs: [
      { id: "r-1", bead_id: "b-rev-1", agent: "coder", machine: "core:A-local", terminal: "core:A-local/t-coder", lead_addr: "human", repo: "/tmp/r", branch: "feat/1", worktree: "/tmp/wt1", status: "completed" },
      { id: "r-2", bead_id: "b-rev-2", agent: "coder", machine: "core:A-local", terminal: "core:A-local/t-coder", lead_addr: "human", repo: "/tmp/r", branch: "feat/2", worktree: "/tmp/wt2", status: "completed" },
    ],
    assignments: [
      { bead_id: "b-rev-1", column: "Awaiting merge", owner: "coder", state: "review" },
      { bead_id: "b-rev-2", column: "Awaiting merge", owner: "coder", state: "review" },
    ],
  });

  // 3a. Inbox Request changes: optimistic move out of Inbox + Board In Progress, failure rollback + restore draft
  const ibView = createView("panel", {}, state);
  const boardView = createView("panel", {}, state);
  boardView.client = ibView.client;
  ibView.client.refreshAll = () => {
    throw new Error("Inbox review actions must NOT call refreshAll");
  };
  let rejectComment;
  ibView.client.addBeadComment = () => new Promise((_, reject) => {
    rejectComment = reject;
  });

  let ibTree = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, ibView.client.snapshot()));
  findById(ibTree, "inbox-review-req-changes-b-rev-1")._handlers.click({}, env.createCx());
  ibView.inbox.requestChangesText = "Fix null check";
  ibTree = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, ibView.client.snapshot()));
  findById(ibTree, "inbox-review-req-send-b-rev-1")._handlers.click({}, env.createCx());

  // Immediately gone from Inbox Awaiting merge AND moved to In Progress on Board
  const ibPending = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, ibView.client.snapshot()));
  assert.equal(findById(ibPending, "inbox-review-b-rev-1"), null, "b-rev-1 must disappear from Inbox immediately");
  assert.ok(findById(ibPending, "inbox-review-b-rev-2"), "b-rev-2 remains unaffected");
  const boardPending = renderWithGuard(env, () => boardMod.renderBoard(boardView, env.createCx(), env.theme, ibView.client.snapshot()));
  assert.ok(findById(findById(boardPending, "board-col-In Progress"), "board-card-b-rev-1"));

  // Failure rolls back card into Inbox Awaiting merge AND restores draft text
  await Promise.resolve();
  await Promise.resolve();
  rejectComment(new Error("bd comment failed"));
  await env.flushSpawns();
  assert.equal(ibView.inbox.requestChangesText, "Fix null check");
  assert.equal(ibView.inbox.requestChangesBeadId, "b-rev-1");
  assert.equal(ibView.inbox.askError, "bd comment failed");
  const ibRollback = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, ibView.client.snapshot()));
  assert.ok(findById(ibRollback, "inbox-review-b-rev-1"), "card must roll back into Inbox on failure");

  // 3b. Inbox Approve & Close & Merge show spinner-in-place with active verb on clicked button only, b-rev-2 unlocked
  let resolveApprove;
  env.execImpl = async (_cmd, args) => {
    if (args[0] === "show-ref") return { code: 0, stdout: "", stderr: "" };
    if (args[0] === "rev-parse") return { code: 0, stdout: "main\n", stderr: "" };
    if (args[0] === "merge-base") return { code: 0, stdout: "", stderr: "" };
    return { code: 0, stdout: "", stderr: "" };
  };
  ibView.client.runTeamCli = () => new Promise((resolve) => {
    resolveApprove = resolve;
  });
  findById(ibRollback, "inbox-review-approve-b-rev-1")._handlers.click({}, env.createCx());
  const ibApproving = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, ibView.client.snapshot()));
  const approveBtn1 = findById(ibApproving, "inbox-review-approve-b-rev-1");
  const mergeBtn1 = findById(ibApproving, "inbox-review-merge-b-rev-1");
  assert.equal(collectText(approveBtn1).join(""), "Checking & closing...");
  assert.equal(hasSpinningIcon(approveBtn1), true);
  assert.equal(collectText(mergeBtn1).join(""), "Merge Branch");
  assert.equal(hasSpinningIcon(mergeBtn1), false, "unclicked Merge button must not spin");
  assert.ok(findById(ibApproving, "inbox-review-approve-b-rev-2")._handlers.click, "other card must stay unlocked");
  for (let i = 0; i < 12 && typeof resolveApprove !== "function"; i += 1) {
    await Promise.resolve();
  }
  resolveApprove({ ok: true, data: { outcome: "done" } });
  await env.flushSpawns();

  // 3c. Review Cockpit: optimistic Request changes + bg-detached spinner-in-place Merge + Close
  env.props = { role: "overlay", overlayKind: "review-cockpit", beadId: "b-rev-1", runId: "r-1", overlay: "ov-rc-opt" };
  const client = new clientMod.TeamClient();
  Object.assign(client.state, state);
  const hostCx = env.createCx();
  const bgLoopPromise = client._runBgLoop(hostCx);
  const rcView = createView("overlay", env.props, state);
  rcView.client = client;

  try {
    let rejectCockpitMerge;
    client.runTeamCli = (args) => {
      if (args[0] === "merge" && args.includes("--dry-run")) {
        return Promise.resolve({ ok: true, data: { branch: "feat/1", into_branch: "main", commit_count: 1, blockers: [], overlaps: [] } });
      }
      return new Promise((_, reject) => {
        rejectCockpitMerge = reject;
      });
    };
    let rcTree = renderWithGuard(env, () => panelsMod.renderOverlay(rcView, env.createCx(), env.theme, client.state));
    // Arm Merge + Close (runs on bgLoop -> tick microtasks until finally clears busyKeys + bumps DATA_VERSION)
    const verBeforeArm = Number(env.sharedMap.get("team.dataVersion")) || 0;
    findById(rcTree, "ov-cockpit-merge-close")._handlers.click({}, env.createCx());
    for (let i = 0; i < 12 && (rcView.overlayState.confirmMergeAction !== "merge_close" || uiMod.isBusyKey(rcView.overlayState, "merge_close", "busyKeys")); i += 1) {
      await Promise.resolve();
    }
    assert.equal(rcView.overlayState.confirmMergeAction, "merge_close");
    assert.ok(
      (Number(env.sharedMap.get("team.dataVersion")) || 0) > verBeforeArm,
      "detached runBusyKey must bump DATA_VERSION on settle without hub refresh",
    );
    rcTree = renderWithGuard(env, () => panelsMod.renderOverlay(rcView, env.createCx(), env.theme, client.state));
    // Click Merge + Close -> spinner-in-place + detached on bg loop -> close overlay mid-flight -> failure emits toast!
    const doomedCx = { ...env.createCx(), spawn() { throw new Error("must run on bg loop"); } };
    findById(rcTree, "ov-cockpit-merge-close")._handlers.click({}, doomedCx);
    const rcMerging = renderWithGuard(env, () => panelsMod.renderOverlay(rcView, env.createCx(), env.theme, client.state));
    const mcBtn = findById(rcMerging, "ov-cockpit-merge-close");
    assert.equal(collectText(mcBtn).join(""), "Merging & closing...");
    assert.equal(hasSpinningIcon(mcBtn), true);
    assert.equal(hasSpinningIcon(findById(rcMerging, "ov-cockpit-merge")), false);

    findById(rcMerging, "ov-cockpit-close")._handlers.click({}, env.createCx());
    await Promise.resolve();
    await Promise.resolve();
    rejectCockpitMerge(new Error("merge conflict in src/app.js"));
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
    assert.equal(env.notifyCalls.at(-1)?.level, "error");
    assert.match(env.notifyCalls.at(-1)?.body || "", /merge conflict/);

    // 3d. Detached reloadReviewCockpit bumps DATA_VERSION when diff/preview settle
    const { reloadReviewCockpit } = await import("../herdr/mods/team/views/overlays/review_cockpit_actions.js");
    client.inspectRunDiffBundle = async () => ({ ok: true, rawDiff: "", statusPorcelain: "" });
    client.runTeamCli = async () => ({ ok: true, data: { branch: "feat/1", into_branch: "main", commit_count: 1, blockers: [], overlaps: [] } });
    const verBeforeReload = Number(env.sharedMap.get("team.dataVersion")) || 0;
    reloadReviewCockpit(rcView, hostCx);
    await env.flushSpawns();
    assert.equal(rcView.overlayState.loadingDiff, false);
    assert.equal(rcView.overlayState.loadingPreview, false);
    assert.ok(
      (Number(env.sharedMap.get("team.dataVersion")) || 0) > verBeforeReload,
      "reloadReviewCockpit must bump DATA_VERSION on start and settle",
    );

    // 3e. Review Cockpit optimistic line comment -> steer + failure rollback
    rcView.overlayState.error = "";
    rcView.overlayState.lineCommentInput.set_value("Check locking");
    rcView.overlayState.lineCommentText = "Check locking";
    let rejectLineComment;
    client.addBeadComment = () => new Promise((_, reject) => {
      rejectLineComment = reject;
    });
    const rcCommentTree = renderWithGuard(env, () => panelsMod.renderOverlay(rcView, env.createCx(), env.theme, client.state));
    findById(rcCommentTree, "ov-cockpit-comment-steer")._handlers.click({}, env.createCx());
    assert.equal(rcView.overlayState.lineCommentText, "", "comment input clears immediately");
    await Promise.resolve();
    await Promise.resolve();
    rejectLineComment(new Error("comment write failed"));
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
    assert.equal(rcView.overlayState.lineCommentText, "Check locking", "comment text rolls back on failure");
  } finally {
    client.stopBgLoop();
    await bgLoopPromise;
  }
});

test("4. Rank 12+13+18+19 (Room Drawer Complete->Awaiting merge, Approve/Merge/Clean spinners, snapshot-before-return, rollback)", async () => {
  const env = resetHerdrTestEnv({
    terminals: [{ address: "local/t1", state: "live", status: "idle", labels: { "team.bead": "b-dr-1", "team.agent": "coder" } }],
    focused: { terminal: "local/t1", agent: "local/t1" },
  });
  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("box"),
    beads: [{ id: "b-dr-1", title: "Drawer Task", status: "in_progress", labels: [] }],
    runs: [{ id: "r-dr-1", bead_id: "b-dr-1", agent: "coder", machine: "core:A-local", terminal: "core:A-local/t1", status: "completed", worktree_kept: true, worktree: "/tmp/dr1", repo: "/tmp/repo", branch: "feat/dr1" }],
  });

  const drView = createView("room-drawer", {}, state);
  drView.drawerBeadId = "b-dr-1";
  drView.drawerTargetBeadId = "b-dr-1";
  drView.drawerBeadDetail = { ...state.beads[0], comments: [] };
  drView.client.refreshAll = () => {
    throw new Error("Drawer mutations must NOT call refreshAll");
  };

  let rejectComplete;
  drView.client.runTeamCli = () => new Promise((_, reject) => {
    rejectComplete = reject;
  });

  const ctx = { bead: state.beads[0], run: state.runs[0] };
  let drTree = renderWithGuard(env, () =>
    drawerBeadMod.renderBeadDrawerTab(drView, env.theme, drView.client.snapshot(), ctx, "b-dr-1", state.runs[0]),
  );
  findById(drTree, "room-act-review")._handlers.click({}, env.createCx());

  // Immediately transitions pill to "Awaiting merge" + spinner on room-act-review ONLY
  drTree = renderWithGuard(env, () =>
    drawerBeadMod.renderBeadDrawerTab(drView, env.theme, drView.client.snapshot(), ctx, "b-dr-1", state.runs[0]),
  );
  assert.equal(collectText(findById(drTree, "room-drawer-bead-state")).join(""), "Awaiting merge");
  assert.equal(collectText(findById(drTree, "room-act-review")).join(""), "Marking review...");
  assert.equal(hasSpinningIcon(findById(drTree, "room-act-review")), true);
  assert.equal(hasSpinningIcon(findById(drTree, "room-act-done")), false);

  // Failure rolls back pill to in_progress + sets drawerError
  await Promise.resolve();
  await Promise.resolve();
  rejectComplete(new Error("missing verification"));
  await env.flushSpawns();
  assert.equal(drView.drawerError, "missing verification");
  drTree = renderWithGuard(env, () =>
    drawerBeadMod.renderBeadDrawerTab(drView, env.theme, drView.client.snapshot(), ctx, "b-dr-1", state.runs[0]),
  );
  assert.equal(collectText(findById(drTree, "room-drawer-bead-state")).join(""), "in_progress");

  // Clean worktree spinner-in-place
  let resolveClean;
  drView.client.runTeamCli = () => new Promise((resolve) => {
    resolveClean = resolve;
  });
  findById(drTree, "room-act-clean")._handlers.click({}, env.createCx());
  drTree = renderWithGuard(env, () =>
    drawerBeadMod.renderBeadDrawerTab(drView, env.theme, drView.client.snapshot(), ctx, "b-dr-1", state.runs[0]),
  );
  const cleanBtn = findById(drTree, "room-act-clean");
  assert.equal(collectText(cleanBtn).join(""), "Cleaning...");
  assert.equal(hasSpinningIcon(cleanBtn), true);
  await Promise.resolve();
  await Promise.resolve();
  resolveClean({ ok: true, data: { cleaned: true } });
  await env.flushSpawns();

  // Temps per-run Clean spinner-in-place isolates r-1 from r-2
  const tpState = makeBaseState({
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("box"),
    runs: [
      { id: "r-1", agent: "coder", machine: "core:A-local", status: "completed", worktree_kept: true, worktree: "/tmp/wt1" },
      { id: "r-2", agent: "coder", machine: "core:A-local", status: "completed", worktree_kept: true, worktree: "/tmp/wt2" },
    ],
  });
  const tpView = createView("panel", {}, tpState);
  let resolveTpClean;
  tpView.client.runTeamCli = () => new Promise((resolve) => {
    resolveTpClean = resolve;
  });
  let tpTree = renderWithGuard(env, () => tempsMod.renderTemps(tpView, env.createCx(), env.theme, tpState));
  findById(tpTree, "temps-clean-r-1")._handlers.click({}, env.createCx());
  tpTree = renderWithGuard(env, () => tempsMod.renderTemps(tpView, env.createCx(), env.theme, tpState));
  assert.equal(collectText(findById(tpTree, "temps-clean-r-1")).join(""), "Cleaning...");
  assert.equal(hasSpinningIcon(findById(tpTree, "temps-clean-r-1")), true);
  assert.equal(collectText(findById(tpTree, "temps-clean-r-2")).join(""), "Clean worktree");
  assert.equal(hasSpinningIcon(findById(tpTree, "temps-clean-r-2")), false);
  await Promise.resolve();
  await Promise.resolve();
  resolveTpClean({ ok: true, data: {} });
  await env.flushSpawns();
});

test("5. Rank 27 (Budget Radar): optimistic dismiss + pending queued message + rollback across Room, Drawer, Overview", async () => {
  const now = Date.now();
  const started45mAgo = new Date(now - 45 * 60 * 1000).toISOString();
  const env = resetHerdrTestEnv({
    terminals: [
      {
        address: "local/t-worker",
        name: "worker",
        state: "live",
        status: "working",
        turn: 24,
        labels: { "team.agent": "coder", "team.bead": "bd-1", "team.run": "run-worker" },
      },
    ],
    agents: [{ address: "local/t-worker", status: "working", space_name: "Worker" }],
    focused: { agent: "local/t-worker", terminal: "local/t-worker" },
  });
  const idCtx = makeBaseIdentityCtx("box");
  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: idCtx,
    beads: [{ id: "bd-1", title: "Work", status: "in_progress", labels: [] }],
    agentProfiles: [{ slug: "coder", display_name: "Coder", role: "Worker" }],
    runs: [
      {
        id: "run-worker",
        bead_id: "bd-1",
        agent: "coder",
        machine: "core:A-local",
        terminal: "core:A-local/t-worker",
        status: "running",
        hops: 16,
        max_hops: 20,
        started_at: started45mAgo,
      },
    ],
  });

  // 5a. Room composer budget banner: immediately dismisses + queues /compact in rm-queued-strip, rolls back on error
  const rmView = createView("room-composer", {}, state);
  rmView.client.refreshAll = () => {
    throw new Error("Budget action must NOT call refreshAll");
  };
  let resolveBudget;
  rmView.client.runTeamCli = () => new Promise((resolve) => {
    resolveBudget = resolve;
  });

  let compTree = renderWithGuard(env, () =>
    roomMod.renderRoomComposer(rmView, env.createCx(), env.theme, rmView.client.snapshot()),
  );
  assert.ok(findById(compTree, "room-budget-banner"));
  findById(compTree, "room-budget-compact")._handlers.click({}, env.createCx());

  compTree = renderWithGuard(env, () =>
    roomMod.renderRoomComposer(rmView, env.createCx(), env.theme, rmView.client.snapshot()),
  );
  assert.equal(findById(compTree, "room-budget-banner"), null, "banner dismisses immediately");
  assert.ok(collectText(findById(compTree, "rm-queued-strip")).join(" ").includes("/compact"));
  assert.match(rmView.composerStatus, /Sent \/compact/);

  // Failure restores banner and removes pending /compact message
  await Promise.resolve();
  await Promise.resolve();
  resolveBudget({ ok: false, code: 1, error: "terminal offline" });
  await env.flushSpawns();
  compTree = renderWithGuard(env, () =>
    roomMod.renderRoomComposer(rmView, env.createCx(), env.theme, rmView.client.snapshot()),
  );
  assert.ok(findById(compTree, "room-budget-banner"), "banner rolls back on error");
  assert.equal(findById(compTree, "rm-queued-strip"), null);
  assert.equal(rmView.composerError, "terminal offline");

  // 5b. Room Drawer Agent budget card: immediately hides suggestion pill + shows Sent /compact, rolls back on error
  const drView = createView("room-drawer", {}, state);
  drView.client.getBeadDetail = async () => ({ ...state.beads[0], comments: [] });
  drView.client.runTeamCli = () => new Promise((resolve) => {
    resolveBudget = resolve;
  });
  env.sharedMap.set("team.drawerTab", "agent");
  let drTree = renderWithGuard(env, () =>
    roomMod.renderRoomDrawer(drView, env.createCx(), env.theme, drView.client.snapshot()),
  );
  await env.flushSpawns();
  drTree = renderWithGuard(env, () =>
    roomMod.renderRoomDrawer(drView, env.createCx(), env.theme, drView.client.snapshot()),
  );
  assert.ok(findById(drTree, "room-drawer-budget-suggestion"));
  findById(drTree, "room-drawer-budget-compact")._handlers.click({}, env.createCx());
  drTree = renderWithGuard(env, () =>
    roomMod.renderRoomDrawer(drView, env.createCx(), env.theme, drView.client.snapshot()),
  );
  assert.equal(findById(drTree, "room-drawer-budget-suggestion"), null, "drawer suggestion pill hides immediately");
  assert.match(drView.drawerBudgetStatus, /Sent \/compact/);

  await Promise.resolve();
  await Promise.resolve();
  resolveBudget({ ok: false, code: 1, error: "send failed" });
  await env.flushSpawns();
  drTree = renderWithGuard(env, () =>
    roomMod.renderRoomDrawer(drView, env.createCx(), env.theme, drView.client.snapshot()),
  );
  assert.ok(findById(drTree, "room-drawer-budget-suggestion"), "drawer suggestion pill rolls back on error");
  assert.equal(drView.drawerBudgetError, "send failed");

  // 5c. Overview card budget chip: optimistically replaces suggestion chip with Sent handoff, rolls back on error
  const ovView = createView("panel", {}, state);
  ovView.overview.loadedOnce = true;
  ovView.client.runTeamCli = () => new Promise((resolve) => {
    resolveBudget = resolve;
  });
  let ovTree = renderWithGuard(env, () =>
    overviewMod.renderOverview(ovView, env.createCx(), env.theme, ovView.client.snapshot()),
  );
  findById(ovTree, "ov-budget-suggest-local/t-worker")._handlers.click({}, env.createCx());
  ovTree = renderWithGuard(env, () =>
    overviewMod.renderOverview(ovView, env.createCx(), env.theme, ovView.client.snapshot()),
  );
  assert.equal(findById(ovTree, "ov-budget-suggest-local/t-worker"), null);
  assert.equal(collectText(findById(ovTree, "ov-budget-sent-local/t-worker")).join(""), "Sent handoff");

  await Promise.resolve();
  await Promise.resolve();
  resolveBudget({ ok: false, code: 1, error: "hub error" });
  await env.flushSpawns();
  ovTree = renderWithGuard(env, () =>
    overviewMod.renderOverview(ovView, env.createCx(), env.theme, ovView.client.snapshot()),
  );
  assert.ok(findById(ovTree, "ov-budget-suggest-local/t-worker"), "overview suggestion chip rolls back on error");
  assert.equal(ovView.overview.error, "hub error");
});

test("6. Rank 12+13+18+19: Bead Detail Approve/Merge bg-detach + spinners, Drawer snapshot-before-return, Inbox stalled Clean spinner", async () => {
  const env = resetHerdrTestEnv({
    terminals: [{ address: "local/t1", state: "live", status: "idle", labels: { "team.bead": "b-det-2", "team.agent": "coder" } }],
    focused: { terminal: "local/t1", agent: "local/t1" },
  });
  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("box"),
    beads: [{ id: "b-det-2", title: "Detail Spinner Test", status: "in_progress", labels: ["stage:review"] }],
    runs: [
      { id: "r-det-2", bead_id: "b-det-2", agent: "coder", machine: "core:A-local", terminal: "core:A-local/t1", lead_addr: "human", repo: "/tmp/repo", branch: "feat/det2", worktree: "/tmp/wt2", worktree_kept: true, status: "launch_stalled" },
    ],
  });

  // 6a. Bead Detail Merge Branch shows spinner-in-place and notifies error if closed mid-flight
  env.props = { role: "overlay", overlayKind: "bead-detail", beadId: "b-det-2", overlay: "ov-bd-spin" };
  const client = new clientMod.TeamClient();
  Object.assign(client.state, state);
  const hostCx = env.createCx();
  const bgLoopPromise = client._runBgLoop(hostCx);
  const bdView = createView("overlay", env.props, state);
  bdView.client = client;
  bdView.overlayState.beadDetail = { ...state.beads[0], comments: [], dependents: [] };

  try {
    let resolveMergeGit;
    env.execImpl = async (_cmd, args) => {
      if (args[0] === "show-ref") return { code: 0, stdout: "", stderr: "" };
      if (args[0] === "rev-parse") return { code: 0, stdout: "main\n", stderr: "" };
      if (args[0] === "rev-list") return { code: 0, stdout: "2\n", stderr: "" };
      if (args[0] === "merge-base") return { code: 0, stdout: "", stderr: "" };
      if (args[0] === "merge") {
        return new Promise((resolve) => {
          resolveMergeGit = resolve;
        });
      }
      return { code: 0, stdout: "", stderr: "" };
    };

    const bdTree = renderWithGuard(env, () => panelsMod.renderOverlay(bdView, env.createCx(), env.theme, client.state));
    assert.equal(findById(bdTree, "ov-bead-approve-close"), null, "Task Detail footer must not render Approve & Close");
    const doomedCx = { ...env.createCx(), spawn() { throw new Error("must run on bg loop"); } };

    // Detached merge preview without hub refresh must bump DATA_VERSION so Bead Detail clears spinner
    const verBeforePreview = Number(env.sharedMap.get("team.dataVersion")) || 0;
    findById(bdTree, "ov-bead-merge-branch")._handlers.click({}, doomedCx);
    for (let i = 0; i < 12 && (bdView.overlayState.confirmMergeBranch !== "feat/det2" || uiMod.isBusyKey(bdView.overlayState, "merge", "busyKeys")); i += 1) {
      await Promise.resolve();
    }
    assert.equal(bdView.overlayState.confirmMergeBranch, "feat/det2");
    assert.ok(
      (Number(env.sharedMap.get("team.dataVersion")) || 0) > verBeforePreview,
      "detached merge preview must bump DATA_VERSION on settle",
    );

    const bdArmedTree = renderWithGuard(env, () => panelsMod.renderOverlay(bdView, env.createCx(), env.theme, client.state));
    findById(bdArmedTree, "ov-bead-merge-branch")._handlers.click({}, doomedCx);

    const bdBusyTree = renderWithGuard(env, () => panelsMod.renderOverlay(bdView, env.createCx(), env.theme, client.state));
    const mergeBtn = findById(bdBusyTree, "ov-bead-merge-branch");
    assert.equal(collectText(mergeBtn).join(""), "Merging branch...");
    assert.equal(hasSpinningIcon(mergeBtn), true);
    assert.equal(hasSpinningIcon(findById(bdBusyTree, "ov-bead-close")), false);

    // Close dialog mid-flight -> merge failure must emit toast + bump DATA_VERSION
    const verBeforeMergeErr = Number(env.sharedMap.get("team.dataVersion")) || 0;
    findById(bdBusyTree, "ov-bead-close")._handlers.click({}, env.createCx());
    for (let i = 0; i < 12 && typeof resolveMergeGit !== "function"; i += 1) {
      await Promise.resolve();
    }
    resolveMergeGit({ code: 1, stdout: "", stderr: "merge conflict" });
    for (let i = 0; i < 12 && (env.notifyCalls.length === 0 || uiMod.isBusyKey(bdView.overlayState, "merge", "busyKeys")); i += 1) {
      await Promise.resolve();
    }
    assert.equal(env.notifyCalls.at(-1)?.level, "error");
    assert.match(env.notifyCalls.at(-1)?.body || "", /merge conflict/);
    assert.ok(
      (Number(env.sharedMap.get("team.dataVersion")) || 0) > verBeforeMergeErr,
      "detached Merge Branch error must bump DATA_VERSION on settle",
    );
  } finally {
    client.stopBgLoop();
    await bgLoopPromise;
  }

  // 6b. Room Drawer Complete -> Awaiting merge reconciles cleanly when fresh snapshot arrives before CLI returns
  const drView = createView("room-drawer", {}, {
    ...state,
    beads: [{ id: "b-det-2", title: "Detail Spinner Test", status: "in_progress", labels: [] }],
  });
  let resolveDrComplete;
  drView.client.runTeamCli = () => new Promise((resolve) => {
    resolveDrComplete = resolve;
  });
  drView.client.getBeadDetail = async () => ({ id: "b-det-2", title: "Detail Spinner Test", status: "in_progress", labels: ["stage:review"], comments: [] });
  const drCtx = { bead: drView.client.state.beads[0], run: state.runs[0] };
  let drTree = renderWithGuard(env, () =>
    drawerBeadMod.renderBeadDrawerTab(drView, env.theme, drView.client.snapshot(), drCtx, "b-det-2", state.runs[0]),
  );
  findById(drTree, "room-act-review")._handlers.click({}, env.createCx());
  assert.equal(uiMod.hasPendingOverlay(drView.client, "bead", "b-det-2"), true);

  // Fresh bead refresh arrives BEFORE runTeamCli returns -> overlay clears seamlessly
  await drView.client.refreshBead("b-det-2");
  assert.equal(uiMod.hasPendingOverlay(drView.client, "bead", "b-det-2"), false);
  await Promise.resolve();
  await Promise.resolve();
  resolveDrComplete({ ok: true, data: { outcome: "review" } });
  await env.flushSpawns();

  // 6c. Inbox Stalled Run Clean shows spinner-in-place with "Cleaning..."
  const ibView = createView("panel", {}, {
    ...state,
    beads: [{ id: "b-det-2", title: "Stalled", status: "open", labels: [] }],
  });
  let resolveIbClean;
  ibView.client.runTeamCli = () => new Promise((resolve) => {
    resolveIbClean = resolve;
  });
  let ibTree = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, ibView.client.snapshot()));
  findById(ibTree, "inbox-run-clean-r-det-2")._handlers.click({}, env.createCx());
  ibTree = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, ibView.client.snapshot()));
  const ibCleanBtn = findById(ibTree, "inbox-run-clean-r-det-2");
  assert.equal(collectText(ibCleanBtn).join(""), "Cleaning...");
  assert.equal(hasSpinningIcon(ibCleanBtn), true);
  await Promise.resolve();
  await Promise.resolve();
  resolveIbClean({ ok: true, data: {} });
  await env.flushSpawns();
});

test("7. Bead Detail runBeadMutation detaches onto host bgLoop and emits notifyOnError when closed mid-flight", async () => {
  const beadDetailMod = await import("../herdr/mods/team/views/overlays/bead_detail.js");
  const env = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "bead-detail", beadId: "b-det-7", overlay: "ov-bd-7" },
  });
  const state = makeBaseState({
    beads: [{ id: "b-det-7", title: "Bead Mutation Detach", status: "open", labels: [] }],
  });
  const client = new clientMod.TeamClient();
  Object.assign(client.state, state);
  client.getBeadDetail = async () => ({ ...state.beads[0], comments: [], dependents: [] });

  const hostCx = env.createCx();
  const bgLoopPromise = client._runBgLoop(hostCx);
  const bdView = createView("overlay", env.props, state);
  bdView.client = client;
  bdView.overlayState.beadDetail = { ...state.beads[0], comments: [], dependents: [] };

  try {
    const bdTree = renderWithGuard(env, () => panelsMod.renderOverlay(bdView, env.createCx(), env.theme, client.state));
    const doomedCx = {
      ...env.createCx(),
      spawn() {
        throw new Error("must run on bg loop");
      },
    };
    const runBeadMutation = beadDetailMod.buildBeadMutationRunner(bdView, bdView.overlayState, "b-det-7");
    let rejectMutation;
    const verBefore = Number(env.sharedMap.get("team.dataVersion")) || 0;

    runBeadMutation(
      doomedCx,
      () => new Promise((_, reject) => { rejectMutation = reject; }),
      "Updated bead",
    );
    assert.equal(bdView.overlayState.busy, true);

    // User closes Bead Detail dialog mid-flight -> mutation continues on bgLoop
    findById(bdTree, "ov-bead-close")._handlers.click({}, env.createCx());
    assert.equal(env.closeOverlayCalls.at(-1)?.id, "ov-bd-7");

    for (let i = 0; i < 8 && typeof rejectMutation !== "function"; i += 1) {
      await Promise.resolve();
    }
    rejectMutation(new Error("bd write failed"));
    for (let i = 0; i < 12 && (env.notifyCalls.length === 0 || bdView.overlayState.busy); i += 1) {
      await Promise.resolve();
    }

    assert.equal(bdView.overlayState.busy, false);
    assert.equal(bdView.overlayState.error, "bd write failed");
    assert.equal(env.notifyCalls.at(-1)?.level, "error");
    assert.match(env.notifyCalls.at(-1)?.title || "", /b-det-7/);
    assert.match(env.notifyCalls.at(-1)?.body || "", /bd write failed/);
    assert.ok((Number(env.sharedMap.get("team.dataVersion")) || 0) > verBefore);
  } finally {
    client.stopBgLoop();
    await bgLoopPromise;
  }
});
