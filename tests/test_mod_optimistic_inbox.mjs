import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  inboxMod,
  promptCardMod,
  roomMod,
  uiMod,
  findById,
  collectText,
  makeBaseIdentityCtx,
  makeBaseState,
  createView,
  renderWithGuard,
} from "./_mod_test_helpers.mjs";

const optimisticMod = await import("../herdr/mods/team/client_optimistic.js");
const constantsMod = await import("../herdr/mods/team/constants.js");
const stalledQueueMod = await import("../herdr/mods/team/views/inbox/stalled_queue_card.js");
const beadAlertsMod = await import("../herdr/mods/team/views/inbox/bead_alerts.js");
const askMeMod = await import("../herdr/mods/team/views/inbox/ask_me.js");

test("1. Rank 1 (Inbox Answer question): instant hide + Focus advance + bead label cleanup + rollback + snapshot-before-return race + 409 commit", async () => {
  const env = resetHerdrTestEnv();
  env.sharedMap.set("team.focusMode", true);

  const state = makeBaseState({
    beads: [
      { id: "b-q1", title: "Bead Q1", status: "in_progress", priority: 1, labels: ["stage:needs-human", "needs-human"] },
      { id: "b-q2", title: "Bead Q2", status: "in_progress", priority: 2, labels: ["stage:needs-human"] },
    ],
    assignments: [
      { bead_id: "b-q1", column: "Needs You", owner: "coder", state: "blocked" },
      { bead_id: "b-q2", column: "Needs You", owner: "planner", state: "blocked" },
    ],
    questions: [
      {
        id: "q-1",
        bead_id: "b-q1",
        agent: "coder",
        question: "Pick storage?",
        options: ["SQLite", "Postgres"],
        status: "pending",
        created_at: "2026-12-01T10:00:00Z",
      },
      {
        id: "q-2",
        bead_id: "b-q2",
        agent: "planner",
        question: "Ship tonight?",
        options: ["Yes", "No"],
        status: "pending",
        created_at: "2026-12-01T10:05:00Z",
      },
    ],
  });

  const view = createView("panel", {}, state);
  view.client.runTeamCli = () => {
    throw new Error("Rank 1 UI answer must call hub answerQuestion, NOT runTeamCli");
  };

  let rejectAnswer;
  const answerCalls = [];
  view.client.answerQuestion = (qid, payload) => {
    answerCalls.push({ qid, payload });
    return new Promise((_, reject) => {
      rejectAnswer = reject;
    });
  };

  // Initial Focus render selects q-1; select option 0 + type custom draft
  let tree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.snapshot()));
  assert.equal(view.inbox.selectedAttentionKey, "question:q-1");
  findById(tree, "inbox-q-q-1-opt-0")._handlers.click({}, env.createCx());
  view.inbox.replyInput.set_value("Use SQLite WAL");
  view.inbox.replyInput._emit("change", {}, env.createCx());

  // Click Answer -> immediately hides q-1 (no needs_you_bead flash!), clears draft, advances Focus to q-2
  tree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.snapshot()));
  findById(tree, "inbox-q-answer-q-1")._handlers.click({}, env.createCx());
  assert.equal(view.inbox.replyText, "");
  assert.equal(view.inbox.replyInput.value(), "");

  const treePending = renderWithGuard(env, () =>
    inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.snapshot()),
  );
  assert.equal(findById(treePending, "inbox-q-q-1"), null, "q-1 hidden immediately");
  assert.equal(findById(treePending, "inbox-needs-b-q1"), null, "b-q1 must NOT flash as needs-you bead");
  assert.equal(view.inbox.selectedAttentionKey, "question:q-2", "Focus must advance immediately to q-2");
  assert.ok(findById(treePending, "inbox-q-q-2"), "Focus detail now renders q-2");
  assert.equal(env.hcCalls.length, 0);

  // Failure rolls back card, restores draft + option + Focus, and emits error toast
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(answerCalls.length, 1);
  assert.deepEqual(answerCalls[0], {
    qid: "q-1",
    payload: {
      answer: "Use SQLite WAL",
      chosen: [0],
      answer_source: "hub",
      sync_bd: true,
      deliver: true,
    },
  });
  rejectAnswer(new Error("hub 503"));
  await env.flushSpawns();

  assert.equal(uiMod.hasPendingOverlay(view.client, "question", "q-1"), false);
  assert.equal(uiMod.hasPendingOverlay(view.client, "bead", "b-q1"), false);
  assert.equal(view.inbox.askError, "hub 503");
  assert.equal(view.inbox.selectedAttentionKey, "question:q-1", "Focus snaps back to failed q-1");
  assert.equal(view.inbox.chosenByQid["q-1"].has(0), true);
  assert.equal(view.inbox.replyText, "Use SQLite WAL");
  assert.equal(view.inbox.replyInput.value(), "Use SQLite WAL");
  assert.equal(env.notifyCalls.at(-1)?.level, "error");
  assert.match(env.notifyCalls.at(-1)?.title || "", /Failed to answer q-1/);

  const treeRollback = renderWithGuard(env, () =>
    inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.snapshot()),
  );
  assert.ok(findById(treeRollback, "inbox-q-q-1"), "rolled-back q-1 card reappears");

  // Snapshot-before-return race: stale snapshot keeps q-1 hidden; answered snapshot clears overlay cleanly
  let resolveSecond;
  view.client.answerQuestion = () => new Promise((r) => { resolveSecond = r; });
  findById(treeRollback, "inbox-q-answer-q-1")._handlers.click({}, env.createCx());
  assert.equal(uiMod.hasPendingOverlay(view.client, "question", "q-1"), true);

  await view.client.applyHubSnapshot({
    api_version: 1,
    features: ["snapshot"],
    questions: [
      { ...state.questions[0], status: "pending" },
      state.questions[1],
    ],
    agents: [],
  });
  optimisticMod.reconcilePendingOverlays(view.client, ["question"]);
  assert.equal(uiMod.hasPendingOverlay(view.client, "question", "q-1"), true, "stale pending snapshot keeps overlay");

  await view.client.applyHubSnapshot({
    api_version: 1,
    features: ["snapshot"],
    questions: [
      { ...state.questions[0], status: "answered", answer: "Use SQLite WAL" },
      state.questions[1],
    ],
    agents: [],
  });
  optimisticMod.reconcilePendingOverlays(view.client, ["question"]);
  assert.equal(uiMod.hasPendingOverlay(view.client, "question", "q-1"), false, "answered snapshot clears overlay");

  resolveSecond({ id: "q-1", status: "answered", bd_sync_scheduled: true });
  await env.flushSpawns();
  assert.equal(uiMod.hasPendingOverlay(view.client, "question", "q-1"), false);

  // 409 question_already_answered commits q-2 locally so it doesn't flash back before refresh settles
  view.inbox.chosenByQid["q-2"] = new Set([0]);
  view.client.answerQuestion = async () => {
    const err = new Error("question_already_answered");
    err.status = 409;
    throw err;
  };
  askMeMod.submitQuestionAnswer(view, env.createCx(), state.questions[1]);
  await env.flushSpawns();
  assert.equal(view.inbox.askError, "This question has already been answered.");
  const tree409 = renderWithGuard(env, () =>
    inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.snapshot()),
  );
  assert.equal(findById(tree409, "inbox-q-q-2"), null, "409 already-answered commits locally without flash");
});

test("2. Ranks 7 & 9 (Prompt quick-reply & structured multi-question submit): immediate dismiss, rollback, and terminal-transition race", async () => {
  const idCtx = makeBaseIdentityCtx("box");
  const env = resetHerdrTestEnv({
    machines: [
      { name: null, layout: "ready" },
      { name: "box", layout: "ready" },
    ],
    terminals: [
      {
        address: "local/t1",
        name: "Coder",
        state: "live",
        status: "blocked",
        turn: 4,
        labels: { "team.agent": "coder" },
        report: { kind: "question", msg: "Proceed? (Yes \u00b7 No)", state: "blocked" },
      },
      {
        address: "box/t2",
        name: "Reviewer",
        state: "live",
        status: "blocked",
        turn: 2,
        labels: { "team.agent": "reviewer" },
        report: { kind: "question", msg: "Multi?", state: "blocked" },
      },
    ],
    agents: [
      { address: "local/t1", status: "blocked", space_name: "Coder" },
      { address: "box/t2", status: "blocked", space_name: "Reviewer" },
    ],
  });
  env.sharedMap.set("team.focusMode", true);

  let rejectHc;
  env.hcImpl = (args) => {
    if (args[0] === "send" || args[0] === "keys") {
      return new Promise((_, reject) => {
        rejectHc = reject;
      });
    }
    return Promise.resolve({ code: 0, stdout: "", stderr: "" });
  };

  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: idCtx,
  });
  const view = createView("panel", {}, state);
  view.client.logMessage = async () => ({});
  view.client.inspectTerminalPrompt = async () => ({ ok: true, data: null });

  // 2a. Custom prompt quick-reply immediately clears draft & hides card, rolls back on failure
  let tree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.snapshot()));
  findById(tree, "inbox-prompt-local/t1-reply-toggle")._handlers.click({}, env.createCx());
  view.inbox.promptReplyInput.set_value("Proceed safely");
  view.inbox.promptReplyInput._emit("change", {}, env.createCx());
  tree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.snapshot()));
  findById(tree, "inbox-prompt-local/t1-reply-send")._handlers.click({}, env.createCx());

  assert.equal(view.inbox.promptReplyText, "");
  assert.equal(view.inbox.promptTargetAddr, "");
  assert.equal(uiMod.hasPendingOverlay(view.client, "prompt", "core:A-local/t1"), true);
  const treePromptPending = renderWithGuard(env, () =>
    inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.snapshot()),
  );
  assert.equal(findById(treePromptPending, "inbox-agent-blocked-local/t1"), null, "prompt card hidden immediately");
  assert.ok(findById(treePromptPending, "inbox-agent-blocked-box/t2"), "Focus advances to box/t2");

  await Promise.resolve();
  await Promise.resolve();
  rejectHc(new Error("hc transport lost"));
  await env.flushSpawns();

  assert.equal(uiMod.hasPendingOverlay(view.client, "prompt", "core:A-local/t1"), false);
  assert.equal(view.inbox.promptError, "hc transport lost");
  assert.equal(view.inbox.promptTargetAddr, "local/t1");
  assert.equal(view.inbox.promptReplyText, "Proceed safely");
  assert.equal(view.inbox.promptReplyInput.value(), "Proceed safely");
  assert.equal(env.notifyCalls.at(-1)?.level, "error");

  // 2b. Terminal status transition arriving before hc returns reconciles prompt overlay cleanly
  let resolveKeyHc;
  env.hcImpl = () => new Promise((r) => { resolveKeyHc = r; });
  tree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.snapshot()));
  findById(tree, "inbox-prompt-local/t1-opt-0")._handlers.click({}, env.createCx());
  assert.equal(uiMod.hasPendingOverlay(view.client, "prompt", "core:A-local/t1"), true);

  // Stale terminal (still blocked at turn 4) keeps overlay
  optimisticMod.reconcilePendingOverlays(view.client, ["prompt"], { terminals: env.terminals });
  assert.equal(uiMod.hasPendingOverlay(view.client, "prompt", "core:A-local/t1"), true);

  // Terminal flips to working before hc returns -> clears overlay
  await Promise.resolve();
  await Promise.resolve();
  env.terminals[0].status = "working";
  env.terminals[0].report = { state: "working", msg: "" };
  env.agents[0].status = "working";
  optimisticMod.reconcilePendingOverlays(view.client, ["prompt"], { terminals: env.terminals });
  assert.equal(uiMod.hasPendingOverlay(view.client, "prompt", "core:A-local/t1"), false);
  resolveKeyHc({ code: 0, stdout: "", stderr: "" });
  await env.flushSpawns();

  // 2c. Structured multi-question submit immediately hides card and rolls back selections + mismatch error on failure
  view.inbox.promptDetailsByAddr["box/t2"] = {
    key: "box/t2|2|Multi?",
    loading: false,
    data: {
      prompt_id: "pr-2",
      questions: [{ header: "Env", question: "Pick?", multiSelect: false, options: [{ label: "Prod" }, { label: "Dev" }] }],
    },
  };
  view.inbox.promptSelectionsByAddr["box/t2"] = { 0: { optionIndex: 1 } };
  let rejectStruct;
  view.client.submitTerminalPromptAnswers = () => new Promise((_, reject) => { rejectStruct = reject; });
  tree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.snapshot()));
  findById(tree, "inbox-prompt-box/t2-submit-answers")._handlers.click({}, env.createCx());

  assert.equal(uiMod.hasPendingOverlay(view.client, "prompt", "core:B-remote/t2"), true);
  assert.equal(view.inbox.promptSelectionsByAddr["box/t2"], undefined);
  const treeStructPending = renderWithGuard(env, () =>
    inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.snapshot()),
  );
  assert.equal(findById(treeStructPending, "inbox-agent-blocked-box/t2"), null);

  await Promise.resolve();
  await Promise.resolve();
  rejectStruct(new Error("prompt_mismatch: TUI changed"));
  await env.flushSpawns();

  assert.equal(uiMod.hasPendingOverlay(view.client, "prompt", "core:B-remote/t2"), false);
  assert.deepEqual(view.inbox.promptSelectionsByAddr["box/t2"], { 0: { optionIndex: 1 } });
  assert.match(view.inbox.promptError, /prompt_mismatch/);
  assert.equal(env.notifyCalls.at(-1)?.level, "error");
});

test("3. Ranks 4 & 14 (Deliver now & Cancel queued in Inbox + Room): per-card isolation, instant update, rollback, and snapshot race", async () => {
  const idCtx = makeBaseIdentityCtx("box");
  const env = resetHerdrTestEnv({
    terminals: [{ address: "local/t1", name: "Coder", state: "live", status: "idle" }],
    focused: { agent: "local/t1", terminal: "local/t1" },
  });
  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: idCtx,
    messages: [
      { id: "m-1", from_addr: "human", to_addr: "core:A-local/t1", status: "queued", kind: "request", body: "First queued", created_at: "2026-12-01T10:00:00Z" },
      { id: "m-2", from_addr: "human", to_addr: "core:A-local/t1", status: "queued", kind: "request", body: "Second queued", created_at: "2026-12-01T10:01:00Z" },
    ],
  });

  const ibView = createView("panel", {}, state);
  const rmView = createView("room-composer", {}, state);
  rmView.client = ibView.client;
  rmView.focusedCtx = () => ({
    address: "local/t1",
    canonicalAddress: "core:A-local/t1",
    displayName: "Coder",
    term: { address: "local/t1", name: "Coder" },
  });

  let rejectClaim1;
  let rejectDelete2;
  ibView.client.claimMessage = () => new Promise((_, reject) => { rejectClaim1 = reject; });
  ibView.client.deleteMessage = () => new Promise((_, reject) => { rejectDelete2 = reject; });

  // Deliver m-1 from Room queued strip -> m-1 removed from strip, m-2 remains interactive (no strip lock!)
  let rmTree = renderWithGuard(env, () => roomMod.renderRoomComposer(rmView, env.createCx(), env.theme, ibView.client.snapshot()));
  findById(rmTree, "rm-queued-deliver-m-1")._handlers.click({}, env.createCx());
  rmTree = renderWithGuard(env, () => roomMod.renderRoomComposer(rmView, env.createCx(), env.theme, ibView.client.snapshot()));
  assert.equal(findById(rmTree, "rm-queued-msg-m-1"), null, "m-1 immediately removed from queued strip");
  assert.ok(findById(rmTree, "rm-queued-cancel-m-2")._handlers.click, "m-2 remains unlocked");

  // In Inbox Everyone, m-1 badge flipped to delivered immediately
  let ibTree = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, ibView.client.snapshot()));
  assert.ok(collectText(findById(ibTree, "inbox-msg-m-1")).includes("delivered"));

  // Cancel m-2 concurrently from Room strip -> m-2 immediately removed from both Room strip and Inbox Everyone
  findById(rmTree, "rm-queued-cancel-m-2")._handlers.click({}, env.createCx());
  rmTree = renderWithGuard(env, () => roomMod.renderRoomComposer(rmView, env.createCx(), env.theme, ibView.client.snapshot()));
  ibTree = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, ibView.client.snapshot()));
  assert.equal(findById(rmTree, "rm-queued-msg-m-2"), null);
  assert.equal(findById(ibTree, "inbox-msg-m-2"), null);

  // Failures roll both back to queued + surface errors + toast
  await Promise.resolve();
  await Promise.resolve();
  rejectClaim1(new Error("claim conflict"));
  rejectDelete2(new Error("delete failed"));
  await env.flushSpawns();

  rmTree = renderWithGuard(env, () => roomMod.renderRoomComposer(rmView, env.createCx(), env.theme, ibView.client.snapshot()));
  ibTree = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, ibView.client.snapshot()));
  assert.ok(findById(rmTree, "rm-queued-msg-m-1"), "m-1 rolled back into strip");
  assert.ok(findById(rmTree, "rm-queued-msg-m-2"), "m-2 rolled back into strip");
  assert.ok(findById(ibTree, "inbox-msg-m-2"), "m-2 rolled back into Everyone");
  assert.equal(env.notifyCalls.some((n) => n.level === "error"), true);
});

test("4. Ranks 8, 23 & 24 (Stalled interrupt/dismiss, failed message retry/dismiss, chain dismiss) + checking() guards + interrupt commitOverlayInState", async () => {
  const idCtx = makeBaseIdentityCtx("box");
  const env = resetHerdrTestEnv({
    terminals: [{ address: "local/t1", name: "Coder", state: "live", status: "working" }],
  });
  let rejectHc;
  env.hcImpl = () => new Promise((_, reject) => { rejectHc = reject; });

  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: idCtx,
    hubFeatures: ["chains"],
    runs: [
      {
        id: "r-stall",
        agent: "coder",
        bead_id: "b-1",
        machine: "core:A-local",
        terminal: "core:A-local/t1",
        lead_addr: "human",
        status: "running",
        stall_reason: "provider_error",
        stall_detail: "502 Bad Gateway",
      },
    ],
    messages: [
      { id: "m-q", from_addr: "human", to_addr: "core:A-local/t1", status: "queued", body: "Wake up", created_at: "2026-12-01T10:00:00Z" },
      { id: "m-fail", from_addr: "human", to_addr: "core:A-local/t9", status: "failed", last_error: "exited", body: "Ping", created_at: "2026-12-01T10:01:00Z" },
    ],
    chainRuns: [
      { id: "cr-1", chain_name: "CI Loop", status: "escalated", bead_id: "b-2", hops: 5, max_hops: 5, error: "tests failing" },
    ],
  });

  const view = createView("panel", {}, state);

  // 4a. checking() guards block all Inbox mutations
  env.checking = true;
  askMeMod.submitQuestionAnswer(view, env.createCx(), { id: "q-chk", options: ["A"] });
  promptCardMod.sendPromptKey(view, env.createCx(), { address: "local/t1" }, "1", "Yes");
  stalledQueueMod.triggerInterruptAndDeliver(view, env.createCx(), state, { run: state.runs[0] });
  stalledQueueMod.triggerDismissStalledQueue(view, env.createCx(), state, { run: state.runs[0] });
  beadAlertsMod.triggerRetryFailedMessage(view, env.createCx(), state, state.messages[1], "t9");
  beadAlertsMod.triggerDismissFailedMessage(view, env.createCx(), state, state.messages[1], "t9");
  beadAlertsMod.triggerDismissChainEscalation(view, env.createCx(), state, state.chainRuns[0]);
  assert.equal(view.client._optimistic.buckets.size, 0);
  env.checking = false;

  // 4b. Interrupt & deliver immediately hides stall card, rolls back on hc failure with error toast
  let tree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.snapshot()));
  findById(tree, "inbox-stalled-interrupt-r-stall")._handlers.click({}, env.createCx());
  tree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.snapshot()));
  assert.equal(findById(tree, "inbox-stalled-queue-r-stall"), null, "stall card hidden immediately on interrupt");
  assert.ok(findById(tree, "inbox-failed-retry-m-fail")._handlers.click, "other alert cards must NOT be locked");

  await Promise.resolve();
  await Promise.resolve();
  rejectHc(new Error("interrupt refused"));
  await env.flushSpawns();
  tree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.snapshot()));
  assert.ok(findById(tree, "inbox-stalled-queue-r-stall"), "stall card rolls back on interrupt failure");
  assert.equal(view.inbox.askError, "interrupt refused");

  // 4c. Interrupt & deliver success commits stall_dismissed in client.state via commitOverlayInState (no snap-back before poll)
  env.hcImpl = async () => ({ code: 0, stdout: "", stderr: "" });
  view.client.deliverMessages = async () => ({ delivered: [] });
  findById(tree, "inbox-stalled-interrupt-r-stall")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(uiMod.hasPendingOverlay(view.client, "run", "r-stall"), false);
  assert.equal(view.client.state.runs[0].stall_dismissed, true, "commitOverlayInState persists stall_dismissed on success");
  tree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.snapshot()));
  assert.equal(findById(tree, "inbox-stalled-queue-r-stall"), null, "stall card stays gone after interrupt resolves before poll");

  // Reset run for dismiss test
  view.client.state.runs = [{ ...view.client.state.runs[0], stall_dismissed: false }];
  tree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.snapshot()));

  // 4d. Dismiss stalled queue updates DISMISSED_STALL_RUNS optimistically and rolls back on PATCH failure
  let rejectPatchRun;
  view.client.updateRun = () => new Promise((_, reject) => { rejectPatchRun = reject; });
  findById(tree, "inbox-stalled-dismiss-r-stall")._handlers.click({}, env.createCx());
  assert.deepEqual(env.sharedMap.get("team.dismissedStallRuns"), ["r-stall"]);
  tree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.snapshot()));
  assert.equal(findById(tree, "inbox-stalled-queue-r-stall"), null);

  await Promise.resolve();
  await Promise.resolve();
  rejectPatchRun(new Error("hub offline"));
  await env.flushSpawns();
  assert.deepEqual(env.sharedMap.get("team.dismissedStallRuns"), []);
  tree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.snapshot()));
  assert.ok(findById(tree, "inbox-stalled-queue-r-stall"));
  assert.equal(view.inbox.askError, "hub offline");

  // 4e. Failed message Retry & Chain escalation Dismiss hide immediately and roll back on failure
  let rejectRetry;
  let rejectChain;
  view.client.updateMessageStatus = () => new Promise((_, reject) => { rejectRetry = reject; });
  view.client.stopChainRun = () => new Promise((_, reject) => { rejectChain = reject; });
  findById(tree, "inbox-failed-retry-m-fail")._handlers.click({}, env.createCx());
  findById(tree, "inbox-chain-dismiss-cr-1")._handlers.click({}, env.createCx());
  tree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.snapshot()));
  assert.equal(findById(tree, "inbox-failed-msg-m-fail"), null, "failed msg hidden immediately on Retry");
  assert.equal(findById(tree, "inbox-chain-esc-cr-1"), null, "chain escalation hidden immediately on Dismiss");

  await Promise.resolve();
  await Promise.resolve();
  rejectRetry(new Error("retry 500"));
  rejectChain(new Error("stop 500"));
  await env.flushSpawns();
  tree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.snapshot()));
  assert.ok(findById(tree, "inbox-failed-msg-m-fail"), "failed msg rolls back");
  assert.ok(findById(tree, "inbox-chain-esc-cr-1"), "chain escalation rolls back");
  assert.equal(env.notifyCalls.at(-1)?.level, "error");
});

test("5. DATA_VERSION advances on every optimistic/background settlement (success, guard/confirm early-return, and error/rollback)", async () => {
  const idCtx = makeBaseIdentityCtx("box");
  const env = resetHerdrTestEnv({
    terminals: [{ address: "local/t1", name: "Coder", state: "live", status: "idle" }],
  });
  const dataVer = () => Number(env.sharedMap.get(constantsMod.SHARED_KEYS.DATA_VERSION)) || 0;

  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: idCtx,
    beads: [{ id: "b-dv", title: "DV Bead", status: "in_progress", labels: ["stage:needs-human"] }],
    questions: [{ id: "q-dv", bead_id: "b-dv", question: "Pick?", options: ["A", "B"], status: "pending" }],
    runs: [{ id: "r-dv", agent: "coder", bead_id: "b-dv", machine: "core:A-local", terminal: "core:A-local/t1", status: "running", stall_reason: "provider_error", worktree_kept: true }],
    messages: [
      { id: "m-dv-unres", from_addr: "human", to_addr: "", identity_state: "unresolved", status: "queued", body: "hi", created_at: "2026-12-01T10:00:00Z" },
      { id: "m-dv-fail", from_addr: "human", to_addr: "core:A-local/t9", status: "failed", last_error: "exited", body: "hi", created_at: "2026-12-01T10:01:00Z" },
    ],
  });

  const view = createView("panel", {}, state);
  const hostCx = env.createCx();
  const bgLoopPromise = view.client._runBgLoop(hostCx);

  try {
    // 5a. Guard / validation early-returns advance DATA_VERSION
    const v0 = dataVer();
    askMeMod.submitQuestionAnswer(view, env.createCx(), state.questions[0]);
    const v1 = dataVer();
    assert.ok(v1 > v0, "empty question answer guard must advance DATA_VERSION");

    stalledQueueMod.triggerInterruptAndDeliver(view, env.createCx(), state, {
      run: { id: "r-unreach", agent: "coder", terminal: "" },
    });
    const v2 = dataVer();
    assert.ok(v2 > v1, "unreachable stalled terminal guard must advance DATA_VERSION");

    stalledQueueMod.triggerDismissStalledQueue(
      view,
      env.createCx(),
      { ...state, hubOnline: false },
      { run: state.runs[0] },
    );
    const v3 = dataVer();
    assert.ok(v3 > v2, "offline stalled dismiss early-return must advance DATA_VERSION");

    const ibTree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.snapshot()));
    findById(ibTree, "inbox-msg-deliver-m-dv-unres")?._handlers?.click?.({}, env.createCx());
    // Render enabled Deliver button, then simulate identityContext becoming unavailable before click
    view.client.state.messages[0].identity_state = "canonical";
    view.client.state.messages[0].to_addr = "core:A-local/t1";
    const ibTreeUnres = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.snapshot()));
    view.client.state.identityContext = null;
    const vBeforeUnres = dataVer();
    findById(ibTreeUnres, "inbox-msg-deliver-m-dv-unres")._handlers.click({}, env.createCx());
    assert.ok(dataVer() > vBeforeUnres, "unresolved deliver guard must advance DATA_VERSION");
    view.client.state.identityContext = idCtx;

    // 5b. Confirm-unmerged early return in triggerCleanStalledRun advances DATA_VERSION
    const tickBg = async () => {
      for (let i = 0; i < 6; i += 1) await Promise.resolve();
    };
    view.client.runTeamCli = async () => ({ ok: false, data: { error: "unmerged_work", branch: "feat/x" } });
    const vBeforeClean = dataVer();
    beadAlertsMod.triggerCleanStalledRun(view, env.createCx(), state.runs[0]);
    assert.ok(dataVer() > vBeforeClean, "clean start must advance DATA_VERSION");
    const vMidClean = dataVer();
    await tickBg();
    await env.flushSpawns();
    assert.ok(dataVer() > vMidClean, "clean unmerged_work confirm settle must advance DATA_VERSION");

    // 5c. Detached/background success settle (incl. bd fallback tasks) advances DATA_VERSION
    let resolveAns;
    let resolveBdComment;
    view.client.answerQuestion = () => new Promise((r) => { resolveAns = r; });
    view.client.addBeadComment = () => new Promise((r) => { resolveBdComment = r; });
    view.client.updateBead = async () => ({ id: "b-dv", labels: [] });
    view.inbox.chosenByQid["q-dv"] = new Set([0]);
    const vBeforeAns = dataVer();
    askMeMod.submitQuestionAnswer(view, env.createCx(), state.questions[0]);
    const vOptAns = dataVer();
    assert.ok(vOptAns > vBeforeAns, "optimistic apply must advance DATA_VERSION");
    await tickBg();
    resolveAns({ id: "q-dv", status: "answered", bd_sync_scheduled: false });
    await tickBg();
    await env.flushSpawns();
    const vAfterAns = dataVer();
    assert.ok(vAfterAns > vOptAns, "answer success settle must advance DATA_VERSION");
    resolveBdComment({ id: "c-1" });
    await tickBg();
    assert.ok(dataVer() > vAfterAns, "background bd fallback settle must advance DATA_VERSION");

    // 5d. Error / rollback settle advances DATA_VERSION
    let rejectRetry;
    view.client.updateMessageStatus = () => new Promise((_, reject) => { rejectRetry = reject; });
    const vBeforeRetry = dataVer();
    beadAlertsMod.triggerRetryFailedMessage(view, env.createCx(), state, state.messages[1], "t9");
    const vOptRetry = dataVer();
    assert.ok(vOptRetry > vBeforeRetry, "retry optimistic apply must advance DATA_VERSION");
    await tickBg();
    rejectRetry(new Error("hub 500"));
    await tickBg();
    await env.flushSpawns();
    assert.ok(dataVer() > vOptRetry, "retry error rollback settle must advance DATA_VERSION");
  } finally {
    view.client.stopBgLoop();
    await bgLoopPromise;
  }
});

test("6. Prompt overlay stays settled after hc success until promptMatchesServer() or 10s TTL expiry, and detaches onto host bg loop", async () => {
  const idCtx = makeBaseIdentityCtx("box");
  const env = resetHerdrTestEnv({
    terminals: [
      {
        address: "local/t1",
        name: "Coder",
        state: "live",
        status: "blocked",
        turn: 7,
        labels: { "team.agent": "coder" },
        report: { kind: "question", msg: "Ship? (Yes \u00b7 No)", state: "blocked" },
      },
    ],
    agents: [{ address: "local/t1", status: "blocked", space_name: "Coder" }],
  });

  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: idCtx,
  });
  const view = createView("panel", {}, state);
  view.client.logMessage = async () => ({});
  view.client.inspectTerminalPrompt = async () => ({ ok: true, data: null });

  const hostCx = env.createCx();
  const bgLoopPromise = view.client._runBgLoop(hostCx);

  try {
    const origNow = Date.now;
    let fakeNow = 1_000_000;
    Date.now = () => fakeNow;
    try {
      const tickBg = async () => {
        for (let i = 0; i < 8; i += 1) await Promise.resolve();
      };
      let tree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.snapshot()));
      assert.ok(findById(tree, "inbox-agent-blocked-local/t1"));

      // Click prompt option -> succeeds on bg host loop while terminal still reports blocked
      findById(tree, "inbox-prompt-local/t1-opt-0")._handlers.click({}, env.createCx());
      await tickBg();
      await env.flushSpawns();

      // Overlay remains settled (inFlight=false) and still suppresses stale blocked prompt at +5s
      fakeNow += 5000;
      assert.equal(uiMod.hasPendingOverlay(view.client, "prompt", "core:A-local/t1"), true);
      tree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.snapshot()));
      assert.equal(findById(tree, "inbox-agent-blocked-local/t1"), null, "settled prompt stays hidden while terminal still blocked within 10s");

      // At +10s TTL expiry, un-transitioned prompt resurfaces and reconcile clears it
      fakeNow += 5000;
      assert.equal(uiMod.hasPendingOverlay(view.client, "prompt", "core:A-local/t1"), false);
      tree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.snapshot()));
      assert.ok(findById(tree, "inbox-agent-blocked-local/t1"), "prompt resurfaces after 10s TTL expiry if ignored");
      assert.equal(optimisticMod.reconcilePendingOverlays(view.client, ["prompt"], { terminals: env.terminals }), 1);

      // Re-click -> succeeds, then terminal transitions before 10s -> promptMatchesServer() clears overlay cleanly
      findById(tree, "inbox-prompt-local/t1-opt-0")._handlers.click({}, env.createCx());
      await tickBg();
      await env.flushSpawns();
      assert.equal(uiMod.hasPendingOverlay(view.client, "prompt", "core:A-local/t1"), true);

      env.terminals[0].status = "working";
      env.terminals[0].report = { state: "working", msg: "" };
      env.agents[0].status = "working";
      assert.equal(uiMod.hasPendingOverlay(view.client, "prompt", "core:A-local/t1"), false);
      assert.equal(optimisticMod.reconcilePendingOverlays(view.client, ["prompt"], { terminals: env.terminals }), 1);
    } finally {
      Date.now = origNow;
    }
  } finally {
    view.client.stopBgLoop();
    await bgLoopPromise;
  }
});
