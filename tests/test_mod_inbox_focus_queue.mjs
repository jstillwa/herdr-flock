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

test("81. Attention Queue ranks prompts > blocking questions > questions > webhooks > crashes > reviews (then age & dependents), filters, snoozes, and renders inline Diff/Tail/Request changes", async () => {
  const now = Date.parse("2026-12-01T12:00:00Z");
  const env = resetHerdrTestEnv({
    terminals: [
      {
        address: "local/t1",
        name: "Coder",
        state: "live",
        status: "blocked",
        labels: { "team.agent": "coder", "team.bead": "b-prompt", "team.project": "alpha" },
        report: { kind: "permission", msg: "Allow Bash: rm -rf build? (Yes \u00b7 No)" },
      },
    ],
    agents: [
      { address: "local/t1", status: "blocked", space_name: "Coder" },
    ],
    hcImpl: async (args) => {
      if (args[0] === "read" && args[1] === "local/t1") {
        return { code: 0, stdout: "line 1\n$ rm -rf build/\nAllow? (1/2)", stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
    execImpl: async (cmd, args) => {
      if (cmd === "git" && args[0] === "status") return { code: 0, stdout: "", stderr: "" };
      if (cmd === "git" && args[0] === "diff" && args[1] === "--stat") {
        if (args.length >= 3) {
          return { code: 0, stdout: " 2 files changed, 214 insertions(+), 31 deletions(-)", stderr: "" };
        }
        return { code: 0, stdout: "", stderr: "" };
      }
      if (cmd === "git" && args[0] === "diff" && args[1] === "--no-color") {
        return { code: 0, stdout: "@@ -1,2 +1,3 @@\n+const ok = true;\n-const old = false;", stderr: "" };
      }
      if (cmd === "git" && args[0] === "rev-list") return { code: 0, stdout: "2", stderr: "" };
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const state = makeBaseState({
    identityContext: makeBaseIdentityCtx(),
    identityStatus: "ready",
    agentProfiles: [
      { slug: "coder", display_name: "Coder", harness: "claude", model: "sonnet", role: "Worker" },
      { slug: "planner", display_name: "Planner", harness: "claude", model: "opus", role: "Lead" },
      { slug: "reviewer", display_name: "Reviewer", harness: "codex", model: "gpt-5", role: "Reviewer" },
    ],
    beads: [
      { id: "b-prompt", title: "Blocked prompt", status: "blocked", priority: 1, labels: ["project:alpha"] },
      {
        id: "b-q-block",
        title: "Blocking question",
        status: "in_progress",
        priority: 2,
        labels: ["stage:needs-human", "project:alpha"],
        dependents: [{ id: "b-child-1", status: "open" }, { id: "b-child-2", status: "open" }],
      },
      { id: "b-child-1", title: "Child 1", status: "open", parent_id: "b-q-block", labels: ["project:alpha"] },
      { id: "b-child-2", title: "Child 2", status: "open", parent_id: "b-q-block", labels: ["project:alpha"] },
      { id: "b-q-leaf", title: "Leaf question", status: "in_progress", priority: 0, labels: ["stage:needs-human", "project:alpha"] },
      { id: "b-crash", title: "Broken worker", status: "in_progress", priority: 2, labels: ["stage:failed", "project:alpha"] },
      { id: "b-rev-old", title: "Older review", status: "in_progress", priority: 2, labels: ["stage:review", "project:alpha"], updated_at: "2026-12-01T11:30:00Z" },
      { id: "b-rev-new", title: "Newer review", status: "in_progress", priority: 0, labels: ["stage:review", "project:alpha"], updated_at: "2026-12-01T11:55:00Z" },
      { id: "b-fleet-rev", title: "Agent fleet review", status: "in_progress", priority: 1, labels: ["stage:review", "project:alpha"], updated_at: "2026-12-01T11:56:00Z" },
    ],
    questions: [
      { id: "q-leaf", bead_id: "b-q-leaf", agent: "coder", question: "Color?", options: ["Blue", "Red"], status: "open", created_at: "2026-12-01T11:00:00Z" },
      { id: "q-block", bead_id: "b-q-block", agent: "planner", question: "Cache eviction?", options: ["LRU", "LFU"], recommended: 0, status: "open", created_at: "2026-12-01T11:48:00Z" },
    ],
    runs: [
      {
        id: "r-crash",
        bead_id: "b-crash",
        agent: "reviewer",
        machine: "core:A-local",
        lead_addr: "human",
        project: "alpha",
        status: "exited_unreported",
        started_at: "2026-12-01T11:40:00Z",
      },
      {
        id: "r-rev-old",
        bead_id: "b-rev-old",
        agent: "coder",
        machine: "core:A-local",
        lead_addr: "human",
        project: "alpha",
        status: "completed",
        worktree: "/tmp/wt-old",
        branch: "feat/rev-old",
        repo: "/tmp/repo",
        base_commit: "abc1234",
        started_at: "2026-12-01T11:20:00Z",
        updated_at: "2026-12-01T11:30:00Z",
      },
      {
        id: "r-rev-new",
        bead_id: "b-rev-new",
        agent: "coder",
        machine: "core:A-local",
        lead_addr: "human",
        project: "alpha",
        status: "completed",
        started_at: "2026-12-01T11:50:00Z",
        updated_at: "2026-12-01T11:55:00Z",
      },
    ],
    webhooks: [{ id: "wh-1", slug: "ci", name: "CI Hook", project: "alpha" }],
    webhookEvents: [
      {
        id: "whe-1",
        webhook_id: "wh-1",
        webhook_slug: "ci",
        webhook_name: "CI Hook",
        status: "held",
        event_type: "check_run",
        rendered_prompt: "Run smoke tests",
        received_at: "2026-12-01T11:45:00Z",
      },
    ],
    assignments: [
      {
        bead_id: "b-rev-old",
        owner: "coder-assigned",
        column: "Awaiting merge",
        state: "awaiting_merge",
        machine: "core:A-local",
      },
    ],
  });

  const collected = helpersMod.collectAttentionItems(state, env.agents, env.terminals);
  const ranked = helpersMod.rankAttentionItems(collected, state, { nowMs: now });
  assert.deepEqual(
    ranked.map((r) => r.id),
    [
      "prompt:core:A-local/t1",
      "question:q-block",
      "question:q-leaf",
      "webhook:whe-1",
      "stalled_run:r-crash",
      "review_bead:b-rev-old",
      "review_bead:b-rev-new",
    ],
  );
  assert.equal(ranked[1].dependentCount, 2);
  assert.equal(ranked[5].ageLabel, "30m");

  // Render Inbox: verify ranked order, category filters, snooze, inline Tail & Diff & Request changes
  const ibView = createView("panel", {}, state);
  const postedComments = [];
  const patchedBeads = [];
  const cliCalls = [];
  ibView.client.addBeadComment = async (id, text, author) => {
    postedComments.push({ id, text, author });
    return { ok: true };
  };
  ibView.client.moveBeadToColumn = async (bead, col) => {
    patchedBeads.push({ id: bead.id, col });
    return { ok: true };
  };
  ibView.client.runTeamCli = async (args) => {
    cliCalls.push(args);
    return { ok: true, data: {} };
  };

  const treeAll = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  assert.ok(findById(treeAll, "inbox-queue-filter-all"));
  assert.ok(findById(treeAll, "inbox-queue-filter-decide"));
  assert.ok(findById(treeAll, "inbox-queue-filter-review"));
  assert.ok(findById(treeAll, "inbox-queue-filter-broken"));
  assert.ok(findById(treeAll, "inbox-queue-filter-fleet"));
  assert.ok(findById(treeAll, "inbox-focus-mode-toggle"));
  assert.equal(findById(treeAll, "inbox-review-b-fleet-rev"), null, "agent fleet review stays out of default Needs Human");

  // Opt-in Fleet filter displays agent fleet review without inflating Needs Human count
  findById(treeAll, "inbox-queue-filter-fleet")._handlers.click({}, env.createCx());
  const treeFleet = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  assert.ok(findById(treeFleet, "inbox-review-b-fleet-rev"));
  assert.equal(findById(treeFleet, "inbox-q-q-block"), null);

  // Category filter: Review shows only Needs Human reviews
  findById(treeFleet, "inbox-queue-filter-review")._handlers.click({}, env.createCx());
  const treeRev = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  assert.ok(findById(treeRev, "inbox-review-b-rev-old"));
  assert.equal(collectText(findById(treeRev, "inbox-review-owner-b-rev-old")).join(""), "owner: coder-assigned");
  assert.ok(findById(treeRev, "inbox-review-b-rev-new"));
  assert.equal(findById(treeRev, "inbox-review-b-fleet-rev"), null);
  assert.equal(findById(treeRev, "inbox-agent-blocked-local/t1"), null);
  assert.equal(findById(treeRev, "inbox-q-q-block"), null);

  // Expand inline Diff on b-rev-old -> loads diffStat (+214 -31) and hunks
  findById(treeRev, "inbox-review-diff-b-rev-old")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  const treeRevDiff = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  assert.equal(collectText(findById(treeRevDiff, "inbox-review-stat-b-rev-old")).join(""), "+214 -31");
  const diffBoxText = collectText(findById(treeRevDiff, "inbox-review-diff-box-b-rev-old")).join("\n");
  assert.ok(diffBoxText.includes("+const ok = true;"));

  // Request changes on b-rev-old -> inline input + submit posts comment & moves to In Progress
  findById(treeRevDiff, "inbox-review-req-changes-b-rev-old")._handlers.click({}, env.createCx());
  const treeReq = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  assert.ok(findById(treeReq, "inbox-review-req-wrap-b-rev-old"));
  ibView.inbox.requestChangesText = "Add unit test for edge case";
  const treeReqReady = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  findById(treeReqReady, "inbox-review-req-send-b-rev-old")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(postedComments.length, 1);
  assert.equal(postedComments[0].id, "b-rev-old");
  assert.match(postedComments[0].text, /Add unit test for edge case/);
  assert.deepEqual(patchedBeads, [{ id: "b-rev-old", col: "In Progress" }]);

  // Back to All: Tail button loads last terminal lines inline, Snooze hides & Wake restores
  findById(treeReqReady, "inbox-queue-filter-all")._handlers.click({}, env.createCx());
  const treeBackAll = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  findById(treeBackAll, "inbox-queue-tail-0")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  const treeTail = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  assert.ok(collectText(findById(treeTail, "inbox-evidence-tail-prompt:core:A-local/t1")).join("\n").includes("$ rm -rf build/"));

  // Snooze item 0 -> advances selection to item 1 (q-block) and renders Snoozed (1)
  findById(treeTail, "inbox-queue-snooze-0")._handlers.click({}, env.createCx());
  const treeSnoozed = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  assert.equal(ibView.inbox.selectedAttentionKey, "question:q-block");
  assert.equal(findById(treeSnoozed, "inbox-agent-blocked-local/t1"), null);
  const snoozedToggle = findById(treeSnoozed, "inbox-queue-snoozed-toggle");
  assert.ok(snoozedToggle);
  assert.ok(collectText(snoozedToggle).join("").includes("Snoozed (1)"));

  // View snoozed & wake item
  snoozedToggle._handlers.click({}, env.createCx());
  const treeViewSnoozed = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  assert.ok(findById(treeViewSnoozed, "inbox-agent-blocked-local/t1"));
  findById(treeViewSnoozed, "inbox-queue-snooze-0")._handlers.click({}, env.createCx());
  const treeRestored = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  assert.equal(findById(treeRestored, "inbox-queue-snoozed-toggle"), null);
});

test("82. Focus mode and keyboard navigation (j/k, 1-9, a, r, s, f, Esc) respect input-focus guard and tooltips", async () => {
  const origFetch = globalThis.fetch;
  globalThis.fetch = async () => ({ ok: true, status: 200, text: async () => "{}" });
  try {
  const env = resetHerdrTestEnv({
    terminals: [
      {
        address: "local/t1",
        name: "Coder",
        state: "live",
        status: "blocked",
        labels: { "team.agent": "coder", "team.bead": "b-p" },
        report: { kind: "question", msg: "Pick mode? (Fast (Recommended) \u00b7 Safe)" },
      },
    ],
    agents: [{ address: "local/t1", status: "blocked", space_name: "Coder" }],
    hcImpl: async (args) => {
      if (args[0] === "read") return { code: 0, stdout: "$ pytest -q\n633 passed", stderr: "" };
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const state = makeBaseState({
    beads: [
      { id: "b-p", title: "Prompt bead", status: "blocked", priority: 1 },
      { id: "b-q", title: "Question bead", status: "in_progress", priority: 1, labels: ["stage:needs-human"] },
    ],
    questions: [
      { id: "q-1", bead_id: "b-q", agent: "planner", question: "Strategy?", options: ["LRU", "LFU"], status: "open", created_at: "2026-12-01T10:00:00Z" },
    ],
    webhooks: [{ id: "wh-1", slug: "ci", name: "CI" }],
    webhookEvents: [
      { id: "whe-1", webhook_id: "wh-1", webhook_name: "CI", status: "held", received_at: "2026-12-01T11:00:00Z" },
    ],
  });

  // 1. team.focus palette command enters Inbox Focus mode
  lifecycleMod.handleSidebarCommand("focus", null, env.createCx());
  assert.equal(env.sharedMap.get("team.view"), "inbox");
  assert.equal(env.sharedMap.get("team.focusMode"), true);
  assert.deepEqual(env.runCalls.at(-1).args, { stack: "team-stage", child: "panel-stage" });

  const ibView = createView("panel", {}, state);
  const answerCalls = [];
  const rejectedIds = [];
  ibView.client.answerQuestion = async (qid, payload) => {
    answerCalls.push([qid, payload]);
    return { id: qid, status: "answered", bd_sync_scheduled: true };
  };
  ibView.client.rejectWebhookEvent = async (eid) => {
    rejectedIds.push(eid);
    ibView.client.state.webhookEvents = ibView.client.state.webhookEvents.filter((e) => e.id !== eid);
    return { id: eid, status: "rejected" };
  };

  const focusTree = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, ibView.client.snapshot()));
  await env.flushSpawns();
  const focusTreeWithEv = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, ibView.client.snapshot()));
  assert.equal(findById(focusTreeWithEv, "inbox-everyone-pane"), null);
  assert.ok(findById(focusTreeWithEv, "inbox-focus-list-pane"));
  assert.ok(findById(focusTreeWithEv, "inbox-focus-detail-pane"));
  assert.ok(findById(focusTreeWithEv, "inbox-focus-shortcuts-bar"));
  assert.ok(findById(focusTreeWithEv, "inbox-focus-row-0"));
  assert.ok(findById(focusTreeWithEv, "inbox-focus-row-1"));
  assert.ok(findById(focusTreeWithEv, "inbox-focus-row-2"));

  // Check tooltips on every clickable control in Focus mode
  const checkTooltips = (node, label) => {
    const stack = [node];
    while (stack.length > 0) {
      const cur = stack.pop();
      if (!cur || typeof cur !== "object") continue;
      if (typeof cur._handlers?.click === "function") {
        const tips = (cur._calls || []).filter(([m]) => m === "tooltip");
        const tip = tips.length ? tips[tips.length - 1][1]?.[0] : "";
        assert.ok(typeof tip === "string" && tip.trim(), `${label}: missing tooltip on ${cur._id || cur.tag}`);
      }
      for (const ch of cur._children || []) stack.push(ch);
    }
  };
  checkTooltips(focusTreeWithEv, "focus-mode");

  // 2. '2' on prompt (item 0) sends hc(["keys", "local/t1", "2"])
  const rootEl = findById(focusTreeWithEv, "team-inbox-root");
  const keyCx = env.createCx();
  rootEl._handlers.key_down({ key: "2", keystroke: "2", modifiers: {} }, keyCx);
  await env.flushSpawns();
  assert.equal(keyCx.stopped, true);
  assert.ok(env.hcCalls.some((c) => c.args[0] === "keys" && c.args[1] === "local/t1" && c.args[2] === "2"));

  // 3. 'j' moves to item 1 (question:q-1) and scrolls queueScroll; '2' picks option 1 ('LFU'), 'a' submits answer
  const jCx = env.createCx();
  rootEl._handlers.key_down({ key: "j", keystroke: "j", modifiers: {} }, jCx);
  assert.equal(jCx.stopped, true);
  assert.equal(ibView.inbox.selectedAttentionKey, "question:q-1");
  assert.deepEqual(ibView.inbox.queueScroll.scrolledTo.at(-1), 1);

  const treeAtQ = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, ibView.client.snapshot()));
  const rootAtQ = findById(treeAtQ, "team-inbox-root");
  rootAtQ._handlers.key_down({ key: "2", keystroke: "2", modifiers: {} }, env.createCx());
  assert.deepEqual(Array.from(ibView.inbox.chosenByQid["q-1"] || []), [1]);
  rootAtQ._handlers.key_down({ key: "a", keystroke: "a", modifiers: {} }, env.createCx());
  await env.flushSpawns();
  assert.equal(answerCalls.length, 1);
  assert.equal(answerCalls[0][0], "q-1");
  assert.equal(answerCalls[0][1].answer, "LFU");
  assert.deepEqual(answerCalls[0][1].chosen, [1]);

  // 4. Answering q-1 removed it and auto-advanced Focus to webhook:whe-1; 'r' rejects webhook
  const treeAtWh = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, ibView.client.snapshot()));
  assert.equal(ibView.inbox.selectedAttentionKey, "webhook:whe-1");
  findById(treeAtWh, "team-inbox-root")._handlers.key_down({ key: "r", keystroke: "r", modifiers: {} }, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(rejectedIds, ["whe-1"]);

  // 5. Terminal advances to a new prompt -> 's' snoozes it
  env.terminals[0].report = { kind: "question", msg: "Next prompt?" };
  const treeBack = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, ibView.client.snapshot()));
  const promptKey = ibView.inbox.selectedAttentionKey;
  assert.match(promptKey, /^prompt:/);
  findById(treeBack, "team-inbox-root")._handlers.key_down({ key: "s", keystroke: "s", modifiers: {} }, env.createCx());
  assert.ok(Number(env.sharedMap.get("team.snoozedAttention")[promptKey]) > Date.now());
  const treeS = treeBack;

  // 6. Input-focus guard: when replyFocused is true, j/k/s/f are NOT hijacked; Escape blurs & refocuses queueHandle
  ibView.inbox.replyFocused = true;
  const guardedCx = env.createCx();
  const prevKey = ibView.inbox.selectedAttentionKey;
  findById(treeS, "team-inbox-root")._handlers.key_down({ key: "j", keystroke: "j", modifiers: {} }, guardedCx);
  assert.equal(guardedCx.stopped, false);
  assert.equal(ibView.inbox.selectedAttentionKey, prevKey);
  const escInputCx = env.createCx();
  const beforeFocus = ibView.inbox.queueHandle.focusedCount;
  findById(treeS, "team-inbox-root")._handlers.key_down({ key: "escape", keystroke: "escape", modifiers: {} }, escInputCx);
  assert.equal(escInputCx.stopped, true);
  assert.equal(ibView.inbox.queueHandle.focusedCount, beforeFocus + 1);
  ibView.inbox.replyFocused = false;

  // 7. 'f' toggles back to Split Inbox
  findById(treeS, "team-inbox-root")._handlers.key_down({ key: "f", keystroke: "f", modifiers: {} }, env.createCx());
  assert.equal(env.sharedMap.get("team.focusMode"), false);
  const splitTree = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  assert.ok(findById(splitTree, "inbox-everyone-pane"));
  await env.flushSpawns();
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("83. Inbox Question cards show origin context, Peek/Open Room/Detail/Tail, Lead fallback, and queue header Peek on live items", async () => {
  const env = resetHerdrTestEnv();
  const idCtx = helpersMod.buildIdentityContext(
    { core: { id: "core-local", name: "local-box" } },
    { machines: [{ id: "core-remote", name: "dev-box", state: "connected" }] },
  );
  env.machines = [{ name: null, layout: "ready" }, { name: "dev-box", layout: "ready" }];
  env.terminals = [
    {
      address: "dev-box/t10",
      name: "planner-neon-a59aab",
      state: "live",
      status: "idle",
      labels: { "team.agent": "planner-neon", "team.lead": "1", "team.project": "alpha" },
    },
    {
      address: "dev-box/t20",
      name: "coder-bd-2",
      state: "live",
      status: "working",
      labels: { "team.agent": "coder", "team.bead": "bd-2", "team.project": "alpha" },
    },
  ];
  env.agents = [
    { address: "dev-box/t10", status: "idle", focused: false },
    { address: "dev-box/t20", status: "working", focused: false },
  ];
  env.hcImpl = async (args) => {
    if (args[0] === "read" && args[1] === "dev-box/t10") {
      return { code: 0, stdout: "line 1\nWaiting on operator answer for protected PRs\n", stderr: "" };
    }
    return { code: 0, stdout: "", stderr: "" };
  };

  const state = makeBaseState({
    identityContext: idCtx,
    identityStatus: "ready",
    beads: [
      { id: "bd-1", title: "Publish protected PRs for alpha", status: "open", priority: 1, labels: ["project:alpha", "stage:needs-human"] },
      { id: "bd-2", title: "Fix worker build pipeline", status: "open", priority: 2, labels: ["project:alpha", "stage:needs-human"] },
      { id: "bd-3", title: "Archive retired workflow", status: "open", priority: 2, labels: ["project:alpha", "stage:needs-human"] },
    ],
    runs: [
      {
        id: "r-worker-live",
        bead_id: "bd-2",
        agent: "coder",
        machine: "core:core-remote",
        terminal: "core:core-remote/t20",
        lead_addr: "core:core-remote/t10",
        project: "alpha",
        status: "running",
      },
    ],
    questions: [
      {
        id: "q-live",
        bead_id: "bd-1",
        agent: "devops",
        terminal: "core:core-remote/t10",
        lead_addr: "core:core-remote/t10",
        question: "Which publisher should push protected PRs?",
        options: ["Maintainer", "Service"],
        recommended: 0,
        status: "pending",
        created_at: "2026-12-17T10:00:00Z",
      },
      {
        id: "q-fallback-lead",
        bead_id: "bd-1",
        agent: "devops",
        terminal: "core:core-remote/t99-dead",
        lead_addr: "core:core-remote/t10",
        question: "Worker exited; ask Lead?",
        options: ["Yes", "No"],
        status: "pending",
        created_at: "2026-12-17T09:59:00Z",
      },
      {
        id: "q-dead",
        bead_id: "bd-3",
        agent: "ghost",
        terminal: "core:core-remote/t88-dead",
        lead_addr: "core:core-remote/t89-dead",
        question: "Both worker and lead exited?",
        options: ["Archive"],
        status: "pending",
        created_at: "2026-12-17T09:58:00Z",
      },
    ],
  });

  const ibView = createView("panel", {}, state);
  const tree = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));

  // 1. Live question card shows project, bead title, origin terminal/machine/status, Peek, Open Room, Detail
  const qLiveCard = findById(tree, "inbox-q-q-live");
  assert.ok(qLiveCard);
  assert.match(collectText(findById(qLiveCard, "inbox-q-project-q-live")).join(""), /alpha/);
  assert.match(collectText(findById(qLiveCard, "inbox-q-bead-title-q-live")).join(""), /Publish protected PRs for alpha/);
  assert.match(collectText(findById(qLiveCard, "inbox-q-origin-q-live")).join(""), /devops via planner-neon-a59aab @ dev-box \(idle\)/);

  const peekBtn = findById(qLiveCard, "inbox-q-peek-q-live");
  assert.ok(peekBtn, "live question card must expose Peek button");
  peekBtn._handlers.click({}, env.createCx());
  assert.ok(env.runCalls.some((c) => c.cmd === "terminal.peek" && c.args?.terminal === "dev-box/t10"));

  const roomBtn = findById(qLiveCard, "inbox-q-room-q-live");
  assert.ok(roomBtn, "live question card must expose Open Room button");
  roomBtn._handlers.click({}, env.createCx());
  assert.ok(env.runCalls.some((c) => c.cmd === "agent.focus" && c.args?.terminal === "dev-box/t10"));

  assert.ok(findById(qLiveCard, "inbox-q-detail-q-live"), "question card with bead_id must expose Detail button");

  // 2. Queue header Tail on live question fetches and renders inline TERMINAL EVIDENCE
  const queueCards = (findById(tree, "inbox-ask-scroll")?._children || [])
    .filter((c) => c?._id?.startsWith("inbox-queue-item-"));
  const qLiveIdx = queueCards.findIndex((c) => Boolean(findById(c, "inbox-q-q-live")));
  const qDeadIdx = queueCards.findIndex((c) => Boolean(findById(c, "inbox-q-q-dead")));
  assert.ok(qLiveIdx >= 0, "expected q-live in queue");
  assert.ok(qDeadIdx >= 0, "expected q-dead in queue");
  assert.equal(findById(tree, `inbox-queue-tail-${qDeadIdx}`), null, "exited question must omit Tail button");
  const tailBtnLive = findById(tree, `inbox-queue-tail-${qLiveIdx}`);
  assert.ok(tailBtnLive, "live question queue item must expose Tail button");
  tailBtnLive._handlers.click({}, env.createCx());
  await env.flushSpawns();
  const treeWithTail = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  const evBox = findById(treeWithTail, "inbox-evidence-tail-question:q-live");
  assert.ok(evBox, "Tail click on question must render TERMINAL EVIDENCE panel");
  assert.match(collectText(evBox).join("\n"), /Waiting on operator answer for protected PRs/);

  // 3. Fallback to live Lead when asking worker terminal exited
  const qLeadCard = findById(tree, "inbox-q-q-fallback-lead");
  assert.ok(qLeadCard);
  assert.match(collectText(findById(qLeadCard, "inbox-q-origin-q-fallback-lead")).join(""), /devops \(exited\) -> Lead planner-neon-a59aab @ dev-box \(idle\)/);
  assert.ok(findById(qLeadCard, "inbox-q-peek-q-fallback-lead"), "fallback Lead must still offer Peek");

  // 4. Both exited -> shows (exited) and omits broken Peek / Open Room
  const qDeadCard = findById(tree, "inbox-q-q-dead");
  assert.ok(qDeadCard);
  assert.match(collectText(findById(qDeadCard, "inbox-q-origin-q-dead")).join(""), /ghost @ dev-box \(exited\)/);
  assert.equal(findById(qDeadCard, "inbox-q-peek-q-dead"), null);
  assert.equal(findById(qDeadCard, "inbox-q-room-q-dead"), null);

  // 5. Live-terminal needs_you_bead (bd-2) exposes queue header Peek and Tail
  const qItemNeedYouIdx = (findById(tree, "inbox-ask-scroll")?._children || [])
    .findIndex((c) => c?._id?.startsWith("inbox-queue-item-") && collectText(c).join(" ").includes("bd-2"));
  assert.ok(qItemNeedYouIdx >= 0, "expected bd-2 needs_you_bead item in queue");
  const headerPeek = findById(tree, `inbox-queue-peek-${qItemNeedYouIdx}`);
  assert.ok(headerPeek, "live needs_you_bead must expose queue header Peek button");
  headerPeek._handlers.click({}, env.createCx());
  assert.ok(env.runCalls.some((c) => c.cmd === "terminal.peek" && c.args?.terminal === "dev-box/t20"));

  // 6. Option switching updates highlight & stops mouse_down propagation; clicking custom reply stops focus steal
  const opt0 = findById(qLiveCard, "inbox-q-q-live-opt-0");
  assert.ok(opt0);
  const optMdCx = env.createCx();
  opt0._handlers["mouse_down:left"]?.({}, optMdCx);
  assert.equal(optMdCx.stopped, true, "option pill must stop mouse_down propagation so queueHandle does not steal focus");
  opt0._handlers.click({}, env.createCx());
  assert.deepEqual(Array.from(ibView.inbox.chosenByQid["q-live"] || []), [0]);

  const treeOpt0 = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  const opt0After = findById(treeOpt0, "inbox-q-q-live-opt-0");
  const opt1After = findById(treeOpt0, "inbox-q-q-live-opt-1");
  assert.ok((opt0After._calls || []).some(([m, a]) => m === "bg" && a[0] === env.theme.selected));
  assert.ok((opt1After._calls || []).some(([m, a]) => m === "bg" && a[0] === env.theme.raised));
  assert.equal((opt0After._calls || []).some(([m]) => m === "hover"), false, "selected option must not be masked by hover");

  opt1After._handlers.click({}, env.createCx());
  assert.deepEqual(Array.from(ibView.inbox.chosenByQid["q-live"] || []), [1]);
  const treeOpt1 = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  assert.ok((findById(treeOpt1, "inbox-q-q-live-opt-1")._calls || []).some(([m, a]) => m === "bg" && a[0] === env.theme.selected));
  assert.ok((findById(treeOpt1, "inbox-q-q-live-opt-1")._calls || []).some(([m, a]) => m === "border_color" && a[0] === env.theme.accent));
  const opt0UnselectedRec = findById(treeOpt1, "inbox-q-q-live-opt-0");
  assert.ok((opt0UnselectedRec._calls || []).some(([m, a]) => m === "bg" && a[0] === env.theme.raised));
  assert.ok(
    (opt0UnselectedRec._calls || []).some(([m, a]) => m === "border_color" && a[0] === env.theme.border),
    "unselected recommended option must use neutral border, not accent/done blue outline",
  );
  assert.match(collectText(opt0UnselectedRec).join(" "), /Recommended/);

  const replyWrap = findById(treeOpt1, "inbox-q-input-wrap-q-live");
  assert.ok(replyWrap, "selected question must render custom reply input wrap");
  const inputMdCx = env.createCx();
  replyWrap._handlers["mouse_down:left"]?.({}, inputMdCx);
  assert.equal(inputMdCx.stopped, true, "custom reply input wrap must stop mouse_down propagation so queueHandle does not steal focus");
});
