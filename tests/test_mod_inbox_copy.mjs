import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

import {
  MOD_ROOT,
  resetHerdrTestEnv,
  inboxMod,
  findById,
  makeBaseState,
  createView,
} from "./_mod_test_helpers.mjs";

const copyBtnMod = await import("../herdr/mods/team/views/ui.js");
const beadAlertsMod = await import("../herdr/mods/team/views/inbox/bead_alerts.js");
const attentionEvMod = await import("../herdr/mods/team/views/inbox/attention_evidence.js");
const reviewCardMod = await import("../herdr/mods/team/views/inbox/review_card.js");
const copilotMod = await import("../herdr/mods/team/views/inbox/copilot_cards.js");
const upkeepMod = await import("../herdr/mods/team/views/inbox/memory_upkeep_card.js");
const stalledQueueMod = await import("../herdr/mods/team/views/inbox/stalled_queue_card.js");

function makeFastCopyCx(env, sleepLog = []) {
  const cx = env.createCx();
  cx.spawn = (fn) => {
    const asyncCx = makeFastCopyCx(env, sleepLog);
    asyncCx.sleep = async (ms) => {
      sleepLog.push(ms);
    };
    const p = Promise.resolve().then(() => fn(asyncCx));
    env.spawns.push(p);
    return p;
  };
  return cx;
}

function findSvgIcon(node) {
  if (!node || typeof node !== "object") return "";
  if (node.tag === "svg") return String(node._props?.path || "");
  for (const ch of node._children || []) {
    const found = findSvgIcon(ch);
    if (found) return found;
  }
  return "";
}

function getTooltip(node) {
  const tips = (node?._calls || []).filter(([m]) => m === "tooltip");
  return tips.length > 0 ? String(tips[tips.length - 1][1]?.[0] || "") : "";
}

async function assertCopyButtonBehavior(env, renderTreeFn, view, btnId, expectedText, sleepLog) {
  const treeBefore = renderTreeFn();
  const btnNode = findById(treeBefore, btnId);
  assert.ok(btnNode, `Expected copy button ${btnId}`);
  assert.ok(getTooltip(btnNode).trim().length > 0, `Expected non-empty tooltip on ${btnId}`);
  assert.match(findSvgIcon(btnNode), /copy\.svg$/, `Expected copy.svg icon on ${btnId}`);

  // Mouse-down stops propagation so parent attention card is not focused/selected.
  const mdCx = makeFastCopyCx(env, sleepLog);
  if (typeof btnNode._handlers?.mouse_down_left === "function") {
    btnNode._handlers.mouse_down_left({}, mdCx);
    assert.equal(mdCx.stopped, true, `Expected mouse_down_left to stop propagation on ${btnId}`);
  }

  // Click copies exact text, stops propagation, and flips to copied state.
  env.clipboard = "";
  const clickCx = makeFastCopyCx(env, sleepLog);
  btnNode._handlers.click({}, clickCx);
  assert.equal(clickCx.stopped, true, `Expected click to stop propagation on ${btnId}`);
  assert.equal(env.clipboard, expectedText, `Clipboard mismatch for ${btnId}`);
  assert.equal(view.inbox.copiedKey, btnId, `Expected copiedKey === ${btnId}`);

  const treeCopied = renderTreeFn();
  const copiedNode = findById(treeCopied, btnId);
  assert.ok(copiedNode, `Expected copied button ${btnId}`);
  assert.match(findSvgIcon(copiedNode), /check\.svg$/, `Expected check.svg icon after click on ${btnId}`);
  assert.equal(getTooltip(copiedNode), "Copied to clipboard");

  // Wait for asyncCx.sleep(1800) reset without setTimeout.
  await env.flushSpawns();
  assert.equal(view.inbox.copiedKey, "", `Expected copiedKey reset after sleep for ${btnId}`);
  assert.equal(sleepLog[sleepLog.length - 1], 1800, `Expected asyncCx.sleep(1800) for ${btnId}`);
}

test("copy.svg icon exists and renderCopyBtn guards empty text, checking(), and monotonic copiedSeq races", async () => {
  const svgPath = path.join(MOD_ROOT, "icons", "copy.svg");
  assert.ok(fs.existsSync(svgPath), "Expected herdr/mods/team/icons/copy.svg");
  const svgRaw = fs.readFileSync(svgPath, "utf8");
  assert.match(svgRaw, /viewBox="0 0 16 16"/);

  const env = resetHerdrTestEnv();
  const state = makeBaseState({ hubOnline: true, bdOnline: true });
  const view = createView("panel", {}, state);

  assert.equal(copyBtnMod.renderCopyBtn(env.theme, view, "empty-copy", "   "), null);

  // checking() guard blocks clipboard write & spawn
  env.checking = true;
  env.clipboard = "unchanged";
  const btnChecking = copyBtnMod.renderCopyBtn(env.theme, view, "btn-chk", "secret text", { label: "Copy" });
  const chkCx = env.createCx();
  btnChecking._handlers.click({}, chkCx);
  assert.equal(chkCx.stopped, true);
  assert.equal(env.clipboard, "unchanged");
  assert.equal(view.inbox.copiedKey, "");
  assert.equal(env.spawns.length, 0);
  env.checking = false;

  // Monotonic copiedSeq: a second click prevents the first sleep from clearing the second copiedKey
  let resolveFirstSleep;
  let resolveSecondSleep;
  let sleepIdx = 0;
  const makeControlledCx = () => {
    const cx = env.createCx();
    cx.spawn = (fn) => {
      const asyncCx = env.createCx();
      asyncCx.sleep = () =>
        new Promise((resolve) => {
          sleepIdx += 1;
          if (sleepIdx === 1) resolveFirstSleep = resolve;
          else resolveSecondSleep = resolve;
        });
      const p = Promise.resolve().then(() => fn(asyncCx));
      env.spawns.push(p);
      return p;
    };
    return cx;
  };

  const b1 = copyBtnMod.renderCopyBtn(env.theme, view, "btn-1", "first", { label: "Copy" });
  const b2 = copyBtnMod.renderCopyBtn(env.theme, view, "btn-2", "second", { label: "Copy" });
  b1._handlers.click({}, makeControlledCx());
  assert.equal(view.inbox.copiedKey, "btn-1");
  b2._handlers.click({}, makeControlledCx());
  assert.equal(view.inbox.copiedKey, "btn-2");
  await Promise.resolve();
  await Promise.resolve();

  // Render while copied with label shows "Copied"
  const b2Copied = copyBtnMod.renderCopyBtn(env.theme, view, "btn-2", "second", { label: "Copy" });
  assert.equal(b2Copied._children.includes("Copied"), true);

  resolveFirstSleep();
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(view.inbox.copiedKey, "btn-2", "Older timer must not clear newer copiedKey");

  resolveSecondSleep();
  await env.flushSpawns();
  assert.equal(view.inbox.copiedKey, "");
});

test("Inbox copy buttons cover Everyone feed, Question, Failed delivery, Launch failure, Stalled run, Stalled queue, Prompts, Review, Copilot, Webhooks, Evidence, Chain/Needs/Wait, and Error banners", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: "dev-02", layout: "ready" }],
    agents: [
      { address: "local/t1", status: "blocked", space_name: "Worker" },
      { address: "local/t2", status: "blocked", space_name: "Planner" },
    ],
    terminals: [
      {
        address: "local/t1",
        name: "worker",
        state: "live",
        status: { state: "blocked", kind: "question", msg: "Choose mode? (Fast | Safe (Recommended))" },
        cwd: "/Users/test/work/app",
        labels: { "team.agent": "coder", "team.bead": "b-1", "team.project": "alpha" },
      },
      {
        address: "local/t2",
        name: "planner",
        state: "live",
        status: { state: "blocked", kind: "question", msg: "Pick deployment target?" },
        cwd: "/Users/test/work/app",
        labels: { "team.agent": "planner", "team.bead": "b-2", "team.project": "alpha" },
      },
    ],
  });

  const nowIso = new Date().toISOString();
  const state = makeBaseState({
    hubOnline: true,
    bdOnline: true,
    hubFeatures: ["webhooks", "shepherd_copilot", "merge_queue"],
    agentProfiles: [
      { slug: "coder", display_name: "Coder", harness: "claude", model: "sonnet" },
      { slug: "planner", display_name: "Planner", harness: "claude", model: "opus" },
    ],
    beads: [
      { id: "b-1", title: "Fix inbox copy buttons", status: "open", priority: 1, assignee: "coder", labels: ["project:alpha", "review"] },
      { id: "b-2", title: "Blocked bead task", status: "blocked", priority: 0, assignee: "planner", description: "Needs operator unblock", labels: ["project:alpha", "needs-you"] },
      { id: "b-parent", title: "Parent epic waiting on kids", status: "blocked", priority: 1, assignee: "human", labels: ["project:alpha", "needs-human"] },
      { id: "b-kid", title: "Open child task", status: "in_progress", priority: 2, parent: "b-parent", labels: ["project:alpha"] },
    ],
    runs: [
      { id: "r-rev", agent: "coder", bead_id: "b-1", machine: "local", terminal: "local/t1", status: "completed", repo: "/Users/test/work/app", branch: "bead/b-1", worktree: "/Users/test/.herdr/worktrees/r-rev", project: "alpha" },
      { id: "r-crash", agent: "coder", bead_id: "b-2", machine: "local", terminal: "local/t1", status: "exited_unreported", error: "Process died with exit 137", project: "alpha" },
      { id: "r-stall", agent: "coder", bead_id: "b-2", machine: "local", terminal: "local/t1", status: "running", stall_reason: "provider_error", stall_detail: "HTTP 503 upstream overloaded", project: "alpha" },
    ],
    handoffs: [
      { bead_id: "b-1", run_id: "r-rev", summary: "Added copy buttons", next: "Merge after visual check", verification: { cmd: "pytest -q", exit_code: 0 }, created_at: nowIso },
    ],
    messages: [
      { id: "m-ok", from_addr: "human", to_addr: "local/t1", kind: "request", mode: "send", status: "delivered", project: "alpha", bead_id: "b-1", body: "Please check full error log", created_at: nowIso },
      { id: "m-fail", from_addr: "human", to_addr: "local/t9", kind: "request", mode: "send", status: "failed", last_error: "target terminal exited", project: "alpha", bead_id: "b-1", body: "Retry this failed delivery text", created_at: nowIso },
      { id: "m-queued", from_addr: "human", to_addr: "local/t1", kind: "request", mode: "send", status: "queued", project: "alpha", body: "Queued payload for stalled worker", created_at: nowIso },
    ],
    questions: [
      { id: "q-1", bead_id: "b-2", agent: "coder", question: "Which strategy should we ship?", options: ["Fast path", "Safe path"], recommended: 1, multi: false, status: "open" },
    ],
    webhookEvents: [
      { id: "whe-1", webhook_id: "wh-1", webhook_slug: "gh", webhook_name: "GitHub CI", status: "held", event_type: "workflow_run", rendered_prompt: "Full untruncated webhook payload: " + "x".repeat(300), last_error: "webhook dispatch timed out", received_at: nowIso },
    ],
    notes: [
      { id: "dig-1", kind: "digest", title: "Standup Digest", body: "## Fleet Digest\n- All systems nominal", created_at: nowIso },
    ],
    copilotProposals: [
      {
        id: "prop-triage",
        kind: "triage",
        status: "pending",
        title: "Triage b-2",
        summary: "Worker hit rate limit",
        log_excerpt: "429 Too Many Requests",
        recommended_action: "retry",
        bead_id: "b-2",
        created_at: nowIso,
      },
      {
        id: "prop-rule",
        kind: "context_rule",
        status: "pending",
        title: "Always run lint",
        payload: { scope_type: "project", scope_value: "alpha", body: "Run `ruff check` before `team complete`." },
        bead_id: "b-2",
        created_at: nowIso,
      },
      {
        id: "prop-rk",
        kind: "repo_knowledge",
        status: "pending",
        title: "Update architecture note",
        summary: "Clarify QuickJS frame budget",
        payload: { path: ".agent/project/REF.md", reason: "contradiction", diff_preview: "+Keep frames under budget" },
        bead_id: "b-2",
        created_at: nowIso,
      },
      {
        id: "prop-upkeep",
        kind: "memory_upkeep",
        status: "pending",
        title: "Weekly Upkeep",
        summary: "Prune 2 stale lines",
        payload: {
          roles: [{ agent: "coder", status: "pending", summary: "Trimmed old note", proposed_md: "# Coder\nCurrent truth only", error: "role upkeep conflict" }],
          doc_rewrites: [{ id: "doc-1", path: ".agent/project/PROC.md", status: "pending", summary: "Updated gate", diff: "-old\n+new", error: "doc lock error" }],
        },
        created_at: nowIso,
      },
    ],
    chainRuns: [
      { id: "cr-1", chain_name: "ci-fix", bead_id: "b-2", status: "escalated", hops: 5, max_hops: 5, error: "Max hops exceeded on lint fix", ended_at: nowIso },
    ],
    launchFailures: [
      { id: "lf-1", agent: "coder", team: "core", beadId: "b-2", machine: "local", terminal: "local/t9", exitCode: 1, lastLines: ["Error: invalid model id", "exiting..."], summary: "Model rejected" },
    ],
  });

  const view = createView("panel", {}, state);
  view.inbox.askError = "Ask error: merge conflict in file.js";
  view.inbox.promptError = "Prompt error: terminal disconnected";
  view.inbox.composerError = "Composer error: target busy";
  view.inbox.expandedDiffBeadIds.add("b-1");
  view.inbox.evidenceByKey["review_bead:b-1"] = {
    loading: false,
    diff: { diffStat: "1 file changed, 2 insertions(+)" },
    hunks: { lines: ["@@ -1,1 +1,2 @@", "+added line"] },
    error: "partial diff warning",
  };
  view.inbox.evidenceByKey["prompt:local/t1"] = {
    loading: false,
    tailLines: ["line 1 output", "line 2 error"],
    error: "hc read warning",
  };
  view.inbox.promptDetailsByAddr["local/t2"] = {
    key: "local/t2|0|Pick deployment target?",
    loading: false,
    data: {
      current_tab: 0,
      answered: [false],
      questions: [
        { header: "Env", question: "Deploy target?", multiSelect: false, options: [{ label: "Staging", description: "Safe" }] },
      ],
    },
  };

  const sleepLog = [];
  const renderInboxTree = () => inboxMod.renderInbox(view, makeFastCopyCx(env, sleepLog), env.theme, {
    ...state,
    hubOnline: false,
    offlineReason: "team-hub unreachable at 127.0.0.1:9420",
  });

  // 1. Everyone feed message + failed error strip + top-level banners + composer error + question + prompts + webhook + digest + waiting parent
  await assertCopyButtonBehavior(env, renderInboxTree, view, "inbox-msg-copy-m-ok", "Please check full error log", sleepLog);
  await assertCopyButtonBehavior(env, renderInboxTree, view, "inbox-msg-copy-err-m-fail", "target terminal exited", sleepLog);
  await assertCopyButtonBehavior(env, renderInboxTree, view, "inbox-ask-error-copy", "Ask error: merge conflict in file.js", sleepLog);
  await assertCopyButtonBehavior(env, renderInboxTree, view, "inbox-prompt-error-copy", "Prompt error: terminal disconnected", sleepLog);
  await assertCopyButtonBehavior(env, renderInboxTree, view, "inbox-offline-error-copy", "team-hub unreachable at 127.0.0.1:9420", sleepLog);
  await assertCopyButtonBehavior(env, renderInboxTree, view, "inbox-composer-error-copy", "Composer error: target busy", sleepLog);
  await assertCopyButtonBehavior(
    env,
    renderInboxTree,
    view,
    "inbox-q-copy-q-1",
    "Which strategy should we ship?\n1. Fast path\n2. Safe path (Recommended)",
    sleepLog,
  );
  await assertCopyButtonBehavior(
    env,
    renderInboxTree,
    view,
    "inbox-prompt-copy-local/t1",
    "Choose mode?\n1. Fast\n2. Safe (Recommended)",
    sleepLog,
  );
  await assertCopyButtonBehavior(
    env,
    renderInboxTree,
    view,
    "inbox-prompt-copy-local/t2",
    "[Env] Deploy target?\n  1. Staging - Safe",
    sleepLog,
  );
  await assertCopyButtonBehavior(
    env,
    renderInboxTree,
    view,
    "inbox-wh-copy-whe-1",
    "Full untruncated webhook payload: " + "x".repeat(300),
    sleepLog,
  );
  await assertCopyButtonBehavior(env, renderInboxTree, view, "inbox-wh-copy-err-whe-1", "webhook dispatch timed out", sleepLog);
  await assertCopyButtonBehavior(env, renderInboxTree, view, "inbox-digest-copy", "## Fleet Digest\n- All systems nominal", sleepLog);
  await assertCopyButtonBehavior(
    env,
    renderInboxTree,
    view,
    "inbox-wait-copy-b-parent",
    "b-parent: Parent epic waiting on kids\n- b-kid: Open child task",
    sleepLog,
  );

  // 2. Direct card renderers for all remaining Inbox card types (Failed delivery, Launch failure, Stalled run, Stalled queue, Review + Diff, Copilot triage/rule/knowledge/upkeep, Chain, Needs You, Evidence tail)
  const renderAllCardsTree = () => ({
    _id: "test-extras-root",
    _children: [
      ...beadAlertsMod.renderFailedMessageCards(view, env.theme, state, [state.messages[1]], {
        resolvePartyName: (a) => a,
        openBeadDetail: () => {},
      }),
      ...beadAlertsMod.renderLaunchFailureCards(view, env.theme, state, state.launchFailures, () => {}),
      ...beadAlertsMod.renderStalledRunCards(view, env.theme, state, [], [state.runs[1]], { "b-2": state.beads[1] }),
      stalledQueueMod.renderStalledAgentQueueCard(
        view,
        env.theme,
        state,
        [],
        {
          run: state.runs[2],
          summary: "1 message waiting",
          stallDetail: "HTTP 503 upstream overloaded",
          queuedMessages: [state.messages[2]],
        },
        () => {},
      ),
      ...reviewCardMod.renderReviewBeadCards(view, env.theme, state, [], [state.beads[0]], { "b-1": state.runs[0] }, () => {}),
      copilotMod.renderStandaloneTriageCard(view, env.theme, state, state.copilotProposals[0], () => {}),
      copilotMod.renderRuleProposalCard(view, env.theme, state, state.copilotProposals[1], () => {}),
      copilotMod.renderRepoKnowledgeProposalCard(view, env.theme, state, state.copilotProposals[2], () => {}),
      upkeepMod.renderMemoryUpkeepCard(view, env.theme, state, state.copilotProposals[3]),
      ...beadAlertsMod.renderChainEscalationCards(view, env.theme, state, state.chainRuns, () => {}),
      ...beadAlertsMod.renderNeedsYouBeadCards(env.theme, [state.beads[1]], () => {}, null, view),
      attentionEvMod.renderTerminalTailEvidence(env.theme, { kind: "prompt", key: "prompt:local/t1" }, view.inbox, view),
    ].filter(Boolean),
  });

  await assertCopyButtonBehavior(env, renderAllCardsTree, view, "inbox-failed-msg-copy-m-fail", "Retry this failed delivery text", sleepLog);
  await assertCopyButtonBehavior(env, renderAllCardsTree, view, "inbox-failed-msg-copy-err-m-fail", "undeliverable: recipient exited", sleepLog);
  await assertCopyButtonBehavior(
    env,
    renderAllCardsTree,
    view,
    "inbox-launch-failed-lf-1-copy",
    "Launch failed: coder (exit 1)\nteam: core | agent: coder | terminal: local/t9 | machine: local\nError: invalid model id\nexiting...",
    sleepLog,
  );
  await assertCopyButtonBehavior(
    env,
    renderAllCardsTree,
    view,
    "inbox-run-copy-r-crash",
    "[exited_unreported] b-2 Blocked bead task (unresolved)\nAgent: coder | Run: r-crash | Terminal: local/t1\nError: Process died with exit 137",
    sleepLog,
  );
  await assertCopyButtonBehavior(
    env,
    renderAllCardsTree,
    view,
    "inbox-stalled-copy-r-stall",
    "Stalled: model API errors (coder)\nAgent: coder | Run: r-stall | Terminal: local/t1 | Machine: unresolved\nDetail: HTTP 503 upstream overloaded\nQueued payload for stalled worker",
    sleepLog,
  );
  await assertCopyButtonBehavior(env, renderAllCardsTree, view, "inbox-stalled-copy-err-r-stall", "HTTP 503 upstream overloaded", sleepLog);
  await assertCopyButtonBehavior(
    env,
    renderAllCardsTree,
    view,
    "inbox-review-copy-b-1",
    "b-1: Fix inbox copy buttons\nBranch: bead/b-1 | Worktree: /Users/test/.herdr/worktrees/r-rev\nverified: pytest -q (exit 0)\nAdded copy buttons\nNext: Merge after visual check",
    sleepLog,
  );
  await assertCopyButtonBehavior(
    env,
    renderAllCardsTree,
    view,
    "inbox-review-diff-copy-b-1",
    "1 file changed, 2 insertions(+)\n@@ -1,1 +1,2 @@\n+added line",
    sleepLog,
  );
  await assertCopyButtonBehavior(env, renderAllCardsTree, view, "inbox-review-diff-copy-err-b-1", "partial diff warning", sleepLog);
  await assertCopyButtonBehavior(
    env,
    renderAllCardsTree,
    view,
    "inbox-triage-copy-prop-triage",
    "Triage b-2\n\nWorker hit rate limit\n\n429 Too Many Requests",
    sleepLog,
  );
  await assertCopyButtonBehavior(env, renderAllCardsTree, view, "inbox-rule-copy-prop-rule", "Run `ruff check` before `team complete`.", sleepLog);
  await assertCopyButtonBehavior(env, renderAllCardsTree, view, "inbox-knowledge-copy-prop-rk", "+Keep frames under budget", sleepLog);
  await assertCopyButtonBehavior(
    env,
    renderAllCardsTree,
    view,
    "inbox-upkeep-copy-prop-upkeep",
    "Weekly Upkeep\nPrune 2 stale lines\nRole coder: Trimmed old note\nDoc .agent/project/PROC.md: Updated gate",
    sleepLog,
  );
  await assertCopyButtonBehavior(env, renderAllCardsTree, view, "inbox-upkeep-role-copy-prop-upkeep-coder", "# Coder\nCurrent truth only", sleepLog);
  await assertCopyButtonBehavior(env, renderAllCardsTree, view, "inbox-upkeep-role-copy-err-prop-upkeep-coder", "role upkeep conflict", sleepLog);
  await assertCopyButtonBehavior(env, renderAllCardsTree, view, "inbox-upkeep-doc-copy-prop-upkeep-doc-1", "-old\n+new", sleepLog);
  await assertCopyButtonBehavior(env, renderAllCardsTree, view, "inbox-upkeep-doc-copy-err-prop-upkeep-doc-1", "doc lock error", sleepLog);
  await assertCopyButtonBehavior(
    env,
    renderAllCardsTree,
    view,
    "inbox-chain-copy-cr-1",
    "[escalated] ci-fix (b-2) hops 5/5\nError: Max hops exceeded on lint fix",
    sleepLog,
  );
  await assertCopyButtonBehavior(env, renderAllCardsTree, view, "inbox-chain-copy-err-cr-1", "Max hops exceeded on lint fix", sleepLog);
  await assertCopyButtonBehavior(
    env,
    renderAllCardsTree,
    view,
    "inbox-needs-copy-b-2",
    "[P0] b-2: Blocked bead task\nowner: planner\nNeeds operator unblock",
    sleepLog,
  );
  await assertCopyButtonBehavior(env, renderAllCardsTree, view, "inbox-evidence-copy-prompt:local/t1", "line 1 output\nline 2 error", sleepLog);
  await assertCopyButtonBehavior(env, renderAllCardsTree, view, "inbox-evidence-copy-err-prompt:local/t1", "hc read warning", sleepLog);
});
