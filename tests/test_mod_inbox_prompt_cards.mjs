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

test("20. parseTerminalPrompt handles nested parens + options, permission prompts, and standalone spawned terminals in collectBlockedPrompts/computeCounts", () => {
  const michaelTerm = {
    address: "dev-box-01/t188",
    state: "live",
    status: "blocked",
    labels: {
      "team.agent": "michael",
      "team.project": "cloaks-in-the-dark",
      "team.lead": "1",
    },
    report: {
      app: "claude-code",
      kind: "question",
      msg: "answer: The web app fixes and the lore/rules text fixes are on local branch integration/web-d16 (5da9e47); main is untouched and nothing is pushed. Merge to main and push to GitHub (private example/sample-app)? (Merge and push (Recommended) \u00b7 Merge locally only \u00b7 Hold)",
      state: "blocked",
    },
  };

  const parsedQ = helpersMod.parseTerminalPrompt(michaelTerm);
  assert.equal(parsedQ.kind, "question");
  assert.equal(
    parsedQ.promptText,
    "The web app fixes and the lore/rules text fixes are on local branch integration/web-d16 (5da9e47); main is untouched and nothing is pushed. Merge to main and push to GitHub (private example/sample-app)?",
  );
  assert.deepEqual(parsedQ.options, [
    "Merge and push (Recommended)",
    "Merge locally only",
    "Hold",
  ]);
  assert.equal(parsedQ.recommendedIdx, 0);

  // Pipe-delimited options and case-insensitive Question: prefix
  const pipeParsed = helpersMod.parseTerminalPrompt({
    status: {
      state: "blocked",
      kind: "question",
      msg: "Question: Choose mode (Fast | Safe (Recommended))",
    },
  });
  assert.equal(pipeParsed.promptText, "Choose mode");
  assert.deepEqual(pipeParsed.options, ["Fast", "Safe (Recommended)"]);
  assert.equal(pipeParsed.recommendedIdx, 1);

  // Permission prompt without trailing multi-option group
  const permTerm = {
    address: "dev-box-01/t190",
    state: "live",
    status: "blocked",
    labels: { "team.agent": "coder", "team.project": "cloaks-in-the-dark" },
    report: {
      app: "claude-code",
      kind: "permission",
      msg: "Allow Bash: git push origin main?",
      state: "blocked",
    },
  };
  const parsedPerm = helpersMod.parseTerminalPrompt(permTerm);
  assert.equal(parsedPerm.kind, "permission");
  assert.equal(parsedPerm.promptText, "Allow Bash: git push origin main?");
  assert.deepEqual(parsedPerm.options, []);
  assert.equal(parsedPerm.recommendedIdx, -1);

  // Object term.status without separate term.report
  const objStatusTerm = {
    address: "local/t77",
    state: "live",
    labels: { "team.agent": "coder" },
    status: {
      state: "blocked",
      kind: "permission",
      msg: "Approve tool call?",
    },
  };
  const parsedObj = helpersMod.parseTerminalPrompt(objStatusTerm);
  assert.equal(parsedObj.kind, "permission");
  assert.equal(parsedObj.promptText, "Approve tool call?");

  // Standalone spawned terminals (NOT in liveAgents!) included in collectBlockedPrompts & computeCounts
  const state = makeBaseState({
    agentProfiles: [
      { slug: "michael", display_name: "Michael", harness: "claude", model: "opus", role: "Orchestrator" },
      { slug: "coder", display_name: "Coder", harness: "claude", model: "sonnet", role: "Worker" },
    ],
    beads: [
      { id: "b-closed", status: "closed", labels: [] },
    ],
  });
  const closedTerm = {
    address: "dev-box-01/t191",
    state: "live",
    status: "blocked",
    labels: { "team.agent": "coder", "team.bead": "b-closed" },
    report: { kind: "question", msg: "Should be skipped because bead closed" },
  };
  const liveAgents = []; // Empty! Standalone spawned terminals only in terminals()
  const allTerms = [michaelTerm, permTerm, objStatusTerm, closedTerm];

  const blockedPrompts = helpersMod.collectBlockedPrompts(state, liveAgents, allTerms, null);
  assert.equal(blockedPrompts.length, 3);
  assert.deepEqual(
    blockedPrompts.map((p) => p.address).sort(),
    ["dev-box-01/t188", "dev-box-01/t190", "local/t77"],
  );
  const michaelCard = blockedPrompts.find((p) => p.address === "dev-box-01/t188");
  assert.equal(michaelCard.displayName, "Michael");
  assert.equal(michaelCard.prompt.options.length, 3);

  const counts = helpersMod.computeCounts(state, liveAgents, allTerms);
  assert.equal(counts.askMe, 3, "sidebar Inbox badge count must include standalone blocked terminals");
});

test("21. renderInbox renders live prompt cards, sends keys & logs messages on option/permission click, sends custom reply, and routes Open Room through focusAgentInRoom", async () => {
  const michaelTerm = {
    address: "dev-box-01/t188",
    state: "live",
    status: "blocked",
    turn: 1,
    labels: {
      "team.agent": "michael",
      "team.project": "cloaks-in-the-dark",
      "team.lead": "1",
    },
    report: {
      app: "claude-code",
      kind: "question",
      msg: "answer: Merge to main and push to GitHub (private example/sample-app)? (Merge and push (Recommended) \u00b7 Merge locally only \u00b7 Hold)",
      state: "blocked",
    },
  };
  const permTerm = {
    address: "dev-box-01/t190",
    state: "live",
    status: "blocked",
    turn: 1,
    labels: {
      "team.agent": "coder",
      "team.project": "cloaks-in-the-dark",
      "team.bead": "bd-42",
    },
    report: {
      app: "claude-code",
      kind: "permission",
      msg: "Allow Bash: git status?",
      state: "blocked",
    },
  };

  const env = resetHerdrTestEnv({
    agents: [], // Standalone spawned terminals not in agents()
    terminals: [michaelTerm, permTerm],
    focused: { terminal: "dev-box-01/t188" },
  });

  const state = makeBaseState({
    agentProfiles: [
      { slug: "michael", display_name: "Michael", harness: "claude", model: "opus", role: "Orchestrator" },
      { slug: "coder", display_name: "Coder", harness: "claude", model: "sonnet", role: "Worker" },
    ],
    beads: [
      { id: "bd-42", title: "Inspect git status", status: "in_progress", labels: ["project:cloaks-in-the-dark"] },
    ],
  });

  const panelView = createView("panel", {}, state);
  const loggedMsgs = [];
  panelView.client.logMessage = async (payload) => {
    loggedMsgs.push(payload);
    return { id: `msg-${loggedMsgs.length}`, ...payload };
  };

  // Render with zero synchronous set_value() guard
  const tree = renderWithGuard(env, () =>
    inboxMod.renderInbox(panelView, env.createCx(), env.theme, state),
  );

  // Verify Michael's card and option pills
  const michaelCard = findById(tree, "inbox-agent-blocked-dev-box-01/t188");
  assert.ok(michaelCard, "Michael live prompt card missing");
  const michaelText = collectText(michaelCard).join(" ");
  assert.ok(michaelText.includes("QUESTION"));
  assert.ok(michaelText.includes("Michael"));
  assert.ok(michaelText.includes("dev-box-01"));
  assert.ok(michaelText.includes("cloaks-in-the-dark"));
  assert.ok(michaelText.includes("Merge to main and push to GitHub (private example/sample-app)?"));

  const opt0 = findById(tree, "inbox-prompt-dev-box-01/t188-opt-0");
  const opt1 = findById(tree, "inbox-prompt-dev-box-01/t188-opt-1");
  const opt2 = findById(tree, "inbox-prompt-dev-box-01/t188-opt-2");
  assert.ok(opt0 && opt1 && opt2, "Expected 3 option pills on Michael card");
  assert.deepEqual(collectText(opt0), ["1. Merge and push (Recommended)"]);
  assert.deepEqual(collectText(opt1), ["2. Merge locally only"]);
  assert.deepEqual(collectText(opt2), ["3. Hold"]);

  // Clicking option 2 (index 1) sends hc(["keys", "dev-box-01/t188", "2"]) and logs via client.logMessage
  opt1._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(env.hcCalls[0].args, ["keys", "dev-box-01/t188", "2"]);
  assert.equal(loggedMsgs.length, 1);
  assert.equal(loggedMsgs[0].to_addr, "dev-box-01/t188");
  assert.equal(loggedMsgs[0].to_agent, "michael");
  assert.equal(loggedMsgs[0].project, "cloaks-in-the-dark");
  assert.equal(loggedMsgs[0].body, "Selected prompt option 2: Merge locally only");
  assert.equal(loggedMsgs[0].status, "delivered");

  // Submit / Enter and Cancel (Esc) buttons on Michael's question card
  const enterBtn = findById(tree, "inbox-prompt-dev-box-01/t188-enter");
  const escBtn = findById(tree, "inbox-prompt-dev-box-01/t188-esc");
  assert.ok(enterBtn && escBtn);
  michaelTerm.turn += 1;
  enterBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(env.hcCalls[1].args, ["keys", "dev-box-01/t188", "enter"]);
  michaelTerm.turn += 1;
  escBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(env.hcCalls[2].args, ["keys", "dev-box-01/t188", "esc"]);

  // Permission card executes Allow / Enter and Deny / Esc
  const permCard = findById(tree, "inbox-agent-blocked-dev-box-01/t190");
  assert.ok(permCard, "Permission prompt card missing");
  const permText = collectText(permCard).join(" ");
  assert.ok(permText.includes("PERMISSION"));
  assert.ok(permText.includes("Allow Bash: git status?"));

  const allowBtn = findById(tree, "inbox-prompt-dev-box-01/t190-allow");
  const denyBtn = findById(tree, "inbox-prompt-dev-box-01/t190-deny");
  assert.ok(allowBtn && denyBtn);
  allowBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(env.hcCalls[3].args, ["keys", "dev-box-01/t190", "enter"]);
  permTerm.turn += 1;
  denyBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(env.hcCalls[4].args, ["keys", "dev-box-01/t190", "esc"]);

  // Quick custom reply toggle -> Send executes hc(["send", "--force", ...]) and clears retained InputState outside render()
  michaelTerm.turn += 1;
  const replyToggle = findById(tree, "inbox-prompt-dev-box-01/t188-reply-toggle");
  assert.ok(replyToggle);
  replyToggle._handlers.click({}, env.createCx());
  assert.equal(panelView.inbox.promptTargetAddr, "dev-box-01/t188");

  panelView.inbox.promptReplyInput.set_value("Wait for CI first");
  panelView.inbox.promptReplyInput._emit("change", {}, env.createCx());
  const treeWithReply = renderWithGuard(env, () =>
    inboxMod.renderInbox(panelView, env.createCx(), env.theme, state),
  );
  const sendReplyBtn = findById(treeWithReply, "inbox-prompt-dev-box-01/t188-reply-send");
  assert.ok(sendReplyBtn?._handlers?.click);
  sendReplyBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(env.hcCalls[5].args, ["send", "--force", "--", "dev-box-01/t188", "Wait for CI first"]);
  assert.equal(panelView.inbox.promptReplyText, "");
  assert.equal(panelView.inbox.promptReplyInput.value(), "");
  assert.equal(panelView.inbox.promptTargetAddr, "");

  // Open Room routes through focusAgentInRoom (layout.select strictly before agent.focus)
  const openRoomBtn = findById(tree, "inbox-blocked-room-dev-box-01/t188");
  assert.ok(openRoomBtn?._handlers?.click);
  openRoomBtn._handlers.click({}, env.createCx());
  assert.equal(env.runCalls[0].cmd, "layout.select");
  assert.equal(env.runCalls[1].cmd, "agent.focus");
  assert.deepEqual(env.runCalls[1].args, { terminal: "dev-box-01/t188" });
});

test("22. Multi-question Inbox card renders Push/PDFs/Railway with descriptions and Answered pill, and Submit answers invokes submitTerminalPromptAnswers with zero render set_value()", async () => {
  const michaelTerm = {
    address: "dev-box-01/t188",
    state: "live",
    status: "blocked",
    turn: 9,
    cwd: "/home/user/git/github.com/example/sample-app",
    labels: {
      "team.agent": "michael",
      "team.project": "cloaks-in-the-dark",
      "team.lead": "1",
      "team.bead": "bd-99",
    },
    report: {
      app: "claude-code",
      kind: "question",
      msg: "answer: Merge to main and push to GitHub? (Merge and push (Recommended) \u00b7 Merge locally only \u00b7 Hold)",
      state: "blocked",
    },
  };

  const inspectPayload = {
    terminal: "dev-box-01/t188",
    machine: "dev-box-01",
    cwd: "/home/user/git/github.com/example/sample-app",
    blocked: true,
    app: "claude-code",
    kind: "question",
    source: "claude-jsonl",
    tool_use_id: "toolu_multi_3q",
    questions: [
      {
        header: "Push",
        question: "Merge integration/web-d16 to main and push to GitHub?",
        multiSelect: false,
        options: [
          { label: "Merge and push (Recommended)", description: "Fast-forward main and push." },
          { label: "Merge locally only", description: "Update local main only." },
        ],
      },
      {
        header: "PDFs",
        question: "Rebuild the Playtest Edition PDFs?",
        multiSelect: false,
        options: [
          { label: "Clean up then rebuild (Recommended)", description: "Strip D-ids and rebuild." },
          { label: "Rebuild as-is", description: "Rebuild now." },
          { label: "Not now", description: "Leave PDFs alone." },
        ],
      },
      {
        header: "Railway",
        question: "Deploy player web app to Railway now?",
        multiSelect: false,
        options: [
          { label: "Deploy now", description: "Push to Railway after GitHub." },
          { label: "Not yet", description: "Hold Railway deploy." },
        ],
      },
    ],
    answered: [true, false, false],
    current_tab: 1,
    on_submit_tab: false,
  };

  const env = resetHerdrTestEnv({
    agents: [],
    terminals: [michaelTerm],
    focused: { terminal: "dev-box-01/t188" },
  });

  const state = makeBaseState({
    agentProfiles: [
      { slug: "michael", display_name: "Michael", harness: "claude", model: "opus", role: "Orchestrator" },
    ],
    beads: [
      { id: "bd-99", title: "Release checklist", status: "in_progress", labels: ["project:cloaks-in-the-dark"] },
    ],
  });

  const panelView = createView("panel", {}, state);
  const inspectCalls = [];
  panelView.client.inspectTerminalPrompt = async (addr, cwd, machine) => {
    inspectCalls.push({ addr, cwd, machine });
    return { ok: true, code: 0, data: inspectPayload };
  };
  const submitCalls = [];
  panelView.client.submitTerminalPromptAnswers = async (addr, answers, opts) => {
    submitCalls.push({ addr, answers, opts });
    return {
      ok: true,
      code: 0,
      data: {
        submitted: true,
        terminal: addr,
        answered_count: answers.length,
        summary: "PDFs: Clean up then rebuild (Recommended); Railway: Not yet",
      },
    };
  };

  // Initial render triggers async scheduleInspectPrompt without calling set_value()
  renderWithGuard(env, () =>
    inboxMod.renderInbox(panelView, env.createCx(), env.theme, state),
  );
  await env.flushSpawns();
  assert.equal(inspectCalls.length, 1);
  assert.deepEqual(inspectCalls[0], {
    addr: "dev-box-01/t188",
    cwd: "/home/user/git/github.com/example/sample-app",
    machine: "dev-box-01",
  });

  // Second render shows unified 3-question card with Push, PDFs, Railway
  const tree = renderWithGuard(env, () =>
    inboxMod.renderInbox(panelView, env.createCx(), env.theme, state),
  );
  // Cached key prevents redundant inspectTerminalPrompt during subsequent renders
  await env.flushSpawns();
  assert.equal(inspectCalls.length, 1);

  const card = findById(tree, "inbox-agent-blocked-dev-box-01/t188");
  assert.ok(card, "expected unified card");
  const cardText = collectText(card).join(" ");
  assert.ok(cardText.includes("QUESTION (3)"));
  assert.ok(cardText.includes("Push"));
  assert.ok(cardText.includes("PDFs"));
  assert.ok(cardText.includes("Railway"));
  assert.ok(cardText.includes("Strip D-ids and rebuild."));
  assert.ok(cardText.includes("Hold Railway deploy."));

  const q0 = findById(tree, "inbox-prompt-dev-box-01/t188-q-0");
  const q1 = findById(tree, "inbox-prompt-dev-box-01/t188-q-1");
  const q2 = findById(tree, "inbox-prompt-dev-box-01/t188-q-2");
  assert.ok(q0 && q1 && q2);
  assert.ok(collectText(q0).includes("Answered"), "Push should carry Answered pill");
  assert.ok(collectText(q1).includes("Current"), "PDFs should carry Current pill");

  // Select PDFs option 0 and Railway option 1
  findById(tree, "inbox-prompt-dev-box-01/t188-q-1-opt-0")._handlers.click({}, env.createCx());
  findById(tree, "inbox-prompt-dev-box-01/t188-q-2-opt-1")._handlers.click({}, env.createCx());

  const treeSelected = renderWithGuard(env, () =>
    inboxMod.renderInbox(panelView, env.createCx(), env.theme, state),
  );
  const submitBtn = findById(treeSelected, "inbox-prompt-dev-box-01/t188-submit-answers");
  assert.ok(submitBtn?._handlers?.click);
  assert.ok(collectText(submitBtn).includes("Submit answers (2/3)"));

  submitBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();

  assert.equal(submitCalls.length, 1);
  assert.deepEqual(submitCalls[0], {
    addr: "dev-box-01/t188",
    answers: [
      { index: 1, option_index: 0 },
      { index: 2, option_index: 1 },
    ],
    opts: { beadId: "bd-99", project: "cloaks-in-the-dark" },
  });
  assert.equal(panelView.inbox.promptSelectionsByAddr["dev-box-01/t188"], undefined);
  assert.equal(panelView.inbox.promptDetailsByAddr["dev-box-01/t188"], undefined);
  assert.ok(panelView.inbox.promptStatus.includes("Submitted answers"));

  // Also verify real TeamClient.inspectTerminalPrompt and submitTerminalPromptAnswers CLI args
  const realClient = new clientMod.TeamClient();
  const cliInvocations = [];
  env.execImpl = async (cmd, args) => {
    cliInvocations.push({ cmd, args });
    return { code: 0, stdout: JSON.stringify({ ok: true }), stderr: "" };
  };
  await realClient.inspectTerminalPrompt("dev-box-01/t188", "/repo", "dev-box-01");
  await realClient.submitTerminalPromptAnswers(
    "dev-box-01/t188",
    [{ index: 1, option_index: 0 }],
    { beadId: "bd-99", project: "cloaks-in-the-dark" },
  );
  await realClient.submitTerminalPromptAnswers(
    "dev-box-01/t188",
    [{ index: 1, option_index: 0 }],
    { beadId: "bd-99", project: "cloaks-in-the-dark", promptId: "prompt_abc123" },
  );
  delete panelView.client.inspectTerminalPrompt;
  delete panelView.client.submitTerminalPromptAnswers;
  assert.deepEqual(cliInvocations[0].args, [
    "prompt",
    "inspect",
    "dev-box-01/t188",
    "--cwd",
    "/repo",
    "--on",
    "dev-box-01",
    "--json",
  ]);
  assert.deepEqual(cliInvocations[1].args, [
    "prompt",
    "answer",
    "dev-box-01/t188",
    "--answers-json",
    JSON.stringify([{ index: 1, option_index: 0 }]),
    "--bead",
    "bd-99",
    "--project",
    "cloaks-in-the-dark",
    "--json",
  ]);
  assert.deepEqual(cliInvocations[2].args, [
    "prompt",
    "answer",
    "dev-box-01/t188",
    "--answers-json",
    JSON.stringify([{ index: 1, option_index: 0 }]),
    "--prompt-id",
    "prompt_abc123",
    "--bead",
    "bd-99",
    "--project",
    "cloaks-in-the-dark",
    "--json",
  ]);
});

test("23. Multi-select question toggles multiple options (option_indices: [0, 2]) and Refresh re-invokes inspectTerminalPrompt", async () => {
  const multiTerm = {
    address: "local/t90",
    state: "live",
    status: "blocked",
    turn: 2,
    cwd: "/Users/test/repo",
    labels: {
      "team.agent": "coder",
      "team.project": "herdr",
    },
    report: {
      app: "pi",
      kind: "question",
      msg: "Which targets to rebuild?",
      state: "blocked",
    },
  };

  const inspectPayload = {
    terminal: "local/t90",
    machine: "local",
    cwd: "/Users/test/repo",
    blocked: true,
    app: "pi",
    kind: "question",
    source: "pi-jsonl",
    tool_use_id: "call_pi_multi",
    questions: [
      {
        header: "Targets",
        question: "Which targets should we rebuild?",
        multiSelect: true,
        options: [
          { label: "Handbook", description: "Player handbook PDF" },
          { label: "Dossier", description: "GM dossier PDF" },
          { label: "Pack", description: "Character pack PDF" },
        ],
      },
    ],
    answered: [false],
    current_tab: 0,
    on_submit_tab: false,
  };

  const env = resetHerdrTestEnv({
    agents: [],
    terminals: [multiTerm],
    focused: { terminal: "local/t90" },
  });
  const state = makeBaseState({
    agentProfiles: [
      { slug: "coder", display_name: "Coder", harness: "pi", model: "sonnet", role: "Worker" },
    ],
  });

  const panelView = createView("panel", {}, state);
  let inspectCount = 0;
  panelView.client.inspectTerminalPrompt = async () => {
    inspectCount += 1;
    return { ok: true, code: 0, data: inspectPayload };
  };
  const submitCalls = [];
  panelView.client.submitTerminalPromptAnswers = async (addr, answers, opts) => {
    submitCalls.push({ addr, answers, opts });
    return { ok: true, code: 0, data: { submitted: true, answered_count: 1, summary: "Targets: Handbook, Pack" } };
  };

  renderWithGuard(env, () =>
    inboxMod.renderInbox(panelView, env.createCx(), env.theme, state),
  );
  await env.flushSpawns();
  assert.equal(inspectCount, 1);

  const tree = renderWithGuard(env, () =>
    inboxMod.renderInbox(panelView, env.createCx(), env.theme, state),
  );

  // Toggle option 0, option 1, option 2, then untoggle option 1 -> [0, 2]
  findById(tree, "inbox-prompt-local/t90-q-0-opt-0")._handlers.click({}, env.createCx());
  let treeMid = renderWithGuard(env, () =>
    inboxMod.renderInbox(panelView, env.createCx(), env.theme, state),
  );
  findById(treeMid, "inbox-prompt-local/t90-q-0-opt-1")._handlers.click({}, env.createCx());
  treeMid = renderWithGuard(env, () =>
    inboxMod.renderInbox(panelView, env.createCx(), env.theme, state),
  );
  findById(treeMid, "inbox-prompt-local/t90-q-0-opt-2")._handlers.click({}, env.createCx());
  treeMid = renderWithGuard(env, () =>
    inboxMod.renderInbox(panelView, env.createCx(), env.theme, state),
  );
  findById(treeMid, "inbox-prompt-local/t90-q-0-opt-1")._handlers.click({}, env.createCx());

  const treeFinal = renderWithGuard(env, () =>
    inboxMod.renderInbox(panelView, env.createCx(), env.theme, state),
  );

  // Click Refresh and verify inspectTerminalPrompt is re-invoked even with same key
  const refreshBtn = findById(treeFinal, "inbox-prompt-local/t90-refresh");
  assert.ok(refreshBtn?._handlers?.click, "expected Refresh button");
  refreshBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(inspectCount, 2, "Refresh should force re-inspect");

  // Submit multi-select answers
  const submitBtn = findById(treeFinal, "inbox-prompt-local/t90-submit-answers");
  assert.ok(submitBtn?._handlers?.click);
  submitBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();

  delete panelView.client.inspectTerminalPrompt;
  delete panelView.client.submitTerminalPromptAnswers;

  assert.equal(submitCalls.length, 1);
  assert.deepEqual(submitCalls[0].answers, [{ index: 0, option_indices: [0, 2] }]);
});

test("24. Multi-question Inbox card supports inline Type something... custom answer per question, preserves custom text across switches, and submits custom_text with zero render set_value()", async () => {
  const michaelTerm = {
    address: "dev-box-01/t188",
    state: "live",
    status: "blocked",
    turn: 11,
    cwd: "/home/user/git/github.com/example/sample-app",
    labels: {
      "team.agent": "michael",
      "team.project": "cloaks-in-the-dark",
      "team.lead": "1",
      "team.bead": "bd-99",
    },
    report: {
      app: "claude-code",
      kind: "question",
      msg: "answer: Merge to main and push to GitHub?",
      state: "blocked",
    },
  };

  const inspectPayload = {
    terminal: "dev-box-01/t188",
    machine: "dev-box-01",
    cwd: "/home/user/git/github.com/example/sample-app",
    blocked: true,
    app: "claude-code",
    kind: "question",
    source: "claude-jsonl",
    tool_use_id: "toolu_multi_custom_3q",
    questions: [
      {
        header: "Push",
        question: "Merge integration/web-d16 to main and push to GitHub?",
        multiSelect: false,
        options: [
          { label: "Merge and push (Recommended)", description: "Fast-forward main and push." },
          { label: "Merge locally only", description: "Update local main only." },
        ],
      },
      {
        header: "PDFs",
        question: "Rebuild the Playtest Edition PDFs?",
        multiSelect: false,
        options: [
          { label: "Clean up then rebuild (Recommended)", description: "Strip D-ids and rebuild." },
          { label: "Rebuild as-is", description: "Rebuild now." },
          { label: "Not now", description: "Leave PDFs alone." },
        ],
      },
      {
        header: "Railway",
        question: "Deploy player web app to Railway now?",
        multiSelect: false,
        options: [
          { label: "Deploy now", description: "Push to Railway after GitHub." },
          { label: "Not yet", description: "Hold Railway deploy." },
        ],
      },
    ],
    answered: [true, false, false],
    current_tab: 1,
    on_submit_tab: false,
  };

  const env = resetHerdrTestEnv({
    agents: [],
    terminals: [michaelTerm],
    focused: { terminal: "dev-box-01/t188" },
  });

  const state = makeBaseState({
    agentProfiles: [
      { slug: "michael", display_name: "Michael", harness: "claude", model: "opus", role: "Orchestrator" },
    ],
    beads: [
      { id: "bd-99", title: "Release checklist", status: "in_progress", labels: ["project:cloaks-in-the-dark"] },
    ],
  });

  const panelView = createView("panel", {}, state);
  panelView.client.inspectTerminalPrompt = async () => ({
    ok: true,
    code: 0,
    data: inspectPayload,
  });
  const submitCalls = [];
  panelView.client.submitTerminalPromptAnswers = async (addr, answers, opts) => {
    submitCalls.push({ addr, answers, opts });
    return {
      ok: true,
      code: 0,
      data: {
        submitted: true,
        terminal: addr,
        answered_count: answers.length,
        summary: "PDFs: Rebuild after weekend playtest; Railway: Deploy Monday",
      },
    };
  };

  // Initial inspect render
  renderWithGuard(env, () =>
    inboxMod.renderInbox(panelView, env.createCx(), env.theme, state),
  );
  await env.flushSpawns();

  // Render 3-question card and verify Type something... rows on all 3 questions
  const tree0 = renderWithGuard(env, () =>
    inboxMod.renderInbox(panelView, env.createCx(), env.theme, state),
  );
  const customRow0 = findById(tree0, "inbox-prompt-custom-row-dev-box-01/t188-0");
  const customRow1 = findById(tree0, "inbox-prompt-custom-row-dev-box-01/t188-1");
  const customRow2 = findById(tree0, "inbox-prompt-custom-row-dev-box-01/t188-2");
  assert.ok(customRow0 && customRow1 && customRow2, "expected Type something... row on every question");
  assert.ok(collectText(customRow0).includes("3. Type something..."));
  assert.ok(collectText(customRow1).includes("4. Type something..."));
  assert.ok(collectText(customRow2).includes("3. Type something..."));

  // Click "4. Type something..." on Question 1 (PDFs)
  customRow1._handlers.click({}, env.createCx());
  assert.equal(panelView.inbox.multiCustomKey, "dev-box-01/t188|1");
  assert.equal(panelView.inbox.multiCustomInput.value(), "");
  assert.equal(panelView.inbox.multiCustomInput.is_focused(), true);

  const treeQ1Editing = renderWithGuard(env, () =>
    inboxMod.renderInbox(panelView, env.createCx(), env.theme, state),
  );
  const q1InputWrap = findById(treeQ1Editing, "inbox-prompt-custom-input-wrap-dev-box-01/t188-1");
  assert.ok(q1InputWrap, "expected inline input inside Question 1 custom row");
  assert.ok(q1InputWrap._handlers?.["mouse_down:left"], "expected mouse_down:left stop_propagation on input wrap");
  const stopCx = env.createCx();
  q1InputWrap._handlers["mouse_down:left"]({}, stopCx);
  assert.equal(stopCx.stopped, true);

  // Type "Rebuild after weekend playtest" into shared InputState
  panelView.inbox.multiCustomInput.set_value("Rebuild after weekend playtest");
  panelView.inbox.multiCustomInput._emit("change", {}, env.createCx());

  // Click "3. Type something..." on Question 2 (Railway) and type "Deploy Monday"
  const customRow2AfterQ1 = findById(treeQ1Editing, "inbox-prompt-custom-row-dev-box-01/t188-2");
  customRow2AfterQ1._handlers.click({}, env.createCx());
  assert.equal(panelView.inbox.multiCustomKey, "dev-box-01/t188|2");
  assert.equal(panelView.inbox.multiCustomInput.value(), "");

  panelView.inbox.multiCustomInput.set_value("Deploy Monday");
  panelView.inbox.multiCustomInput._emit("change", {}, env.createCx());

  // Re-render and verify Q1 still retains & displays "Custom: Rebuild after weekend playtest"
  const treeBothTyped = renderWithGuard(env, () =>
    inboxMod.renderInbox(panelView, env.createCx(), env.theme, state),
  );
  const q1Saved = findById(treeBothTyped, "inbox-prompt-custom-saved-dev-box-01/t188-1");
  assert.ok(q1Saved, "expected saved custom answer text visible on Question 1");
  assert.deepEqual(collectText(q1Saved), ["Custom: Rebuild after weekend playtest"]);
  assert.equal(
    panelView.inbox.promptSelectionsByAddr["dev-box-01/t188"][1]?.customText,
    "Rebuild after weekend playtest",
  );
  assert.ok(findById(treeBothTyped, "inbox-prompt-custom-input-wrap-dev-box-01/t188-2"));
  assert.equal(findById(treeBothTyped, "inbox-prompt-custom-input-wrap-dev-box-01/t188-1"), null);

  // Click "Submit answers (2/3)" and verify payload + cleanup
  const submitBtn = findById(treeBothTyped, "inbox-prompt-dev-box-01/t188-submit-answers");
  assert.ok(submitBtn?._handlers?.click);
  assert.ok(collectText(submitBtn).includes("Submit answers (2/3)"));

  submitBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();

  delete panelView.client.inspectTerminalPrompt;
  delete panelView.client.submitTerminalPromptAnswers;

  assert.equal(submitCalls.length, 1);
  assert.deepEqual(submitCalls[0], {
    addr: "dev-box-01/t188",
    answers: [
      { index: 1, custom_text: "Rebuild after weekend playtest" },
      { index: 2, custom_text: "Deploy Monday" },
    ],
    opts: { beadId: "bd-99", project: "cloaks-in-the-dark" },
  });
  assert.equal(panelView.inbox.multiCustomKey, "");
  assert.equal(panelView.inbox.multiCustomInput.value(), "");
  assert.equal(panelView.inbox.promptSelectionsByAddr["dev-box-01/t188"], undefined);
});
