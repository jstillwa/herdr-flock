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

test("72. collectAttentionItems unifies sidebar badge, Inbox, Board asks_me, failed deliveries, and notifications", async () => {
  // 1. Dedupe question + needs-human bead, blocked prompt + blocked bead, stalled run + Needs You bead; include failed deliveries
  const env = resetHerdrTestEnv({
    terminals: [
      {
        address: "local/t1",
        name: "Coder",
        state: "live",
        status: "blocked",
        labels: { "team.agent": "coder", "team.bead": "b-prompt", "team.project": "alpha" },
        report: { kind: "permission", msg: "Allow edit?" },
      },
      {
        address: "local/t2",
        name: "Planner",
        state: "live",
        status: "idle",
        labels: { "team.agent": "planner", "team.project": "beta" },
      },
    ],
    agents: [
      { address: "local/t1", status: "blocked", space_name: "Coder" },
      { address: "local/t2", status: "idle", space_name: "Planner" },
    ],
  });

  const unifiedState = makeBaseState({
    agentProfiles: [
      { slug: "coder", display_name: "Coder", harness: "claude", model: "sonnet", role: "Worker" },
      { slug: "planner", display_name: "Planner", harness: "claude", model: "opus", role: "Lead" },
    ],
    beads: [
      { id: "b-ask", title: "Needs answer", status: "in_progress", labels: ["stage:needs-human", "project:alpha"] },
      { id: "b-prompt", title: "Blocked at terminal", status: "blocked", labels: ["project:alpha"] },
      { id: "b-stall", title: "Crashed worker", status: "in_progress", labels: ["stage:failed", "project:alpha"] },
      { id: "b-fail-msg", title: "Message failed bead", status: "in_progress", labels: ["project:alpha"] },
      { id: "b-closed-msg", title: "Closed msg bead", status: "closed", labels: ["project:alpha"] },
      { id: "b-other-proj", title: "Beta question bead", status: "in_progress", labels: ["stage:needs-human", "project:beta"] },
    ],
    questions: [
      { id: "q-ask", bead_id: "b-ask", agent: "coder", question: "Use SQLite?", status: "open" },
      { id: "q-beta", bead_id: "b-other-proj", agent: "planner", question: "Beta only?", status: "open" },
    ],
    runs: [
      {
        id: "r-stall",
        bead_id: "b-stall",
        agent: "coder",
        machine: "local",
        lead_addr: "human",
        project: "alpha",
        status: "exited_unreported",
        worktree_kept: true,
        started_at: "2026-12-01T00:00:00Z",
      },
    ],
    messages: [
      {
        id: "m-fail-alpha",
        from_addr: "human",
        to_addr: "local/t9",
        to_agent: "coder",
        project: "alpha",
        bead_id: "b-fail-msg",
        kind: "request",
        mode: "send",
        status: "failed",
        last_error: "target terminal exited",
        body: "Please run tests",
        created_at: "2026-12-01T00:01:00Z",
      },
      {
        id: "m-fail-closed-bead",
        from_addr: "local/t1",
        to_addr: "human",
        project: "alpha",
        bead_id: "b-closed-msg",
        kind: "report",
        mode: "send",
        status: "failed",
        last_error: "lead exited",
        body: "Final report",
        created_at: "2026-12-01T00:02:00Z",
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
        rendered_prompt: "CI failed",
        received_at: "2026-12-01T00:03:00Z",
      },
    ],
  });

  // Unfiltered: q-ask (1) + q-beta (1) + prompt t1 (1) + m-fail-alpha (1) + m-fail-closed-bead (1) + r-stall (1) + whe-1 (1) = 7
  const allItems = helpersMod.collectAttentionItems(unifiedState, env.agents, env.terminals);
  assert.equal(allItems.length, 7);
  assert.equal(helpersMod.computeCounts(unifiedState, env.agents, env.terminals).askMe, 7);

  // Project-filtered (alpha): excludes q-beta + b-other-proj -> 6 items
  const alphaItems = helpersMod.collectAttentionItems(unifiedState, env.agents, env.terminals, { project: "alpha" });
  assert.equal(alphaItems.length, 6);

  // Sidebar badge matches unfiltered count (7)
  const sbView = createView("sidebar", {}, unifiedState);
  const sbTree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, unifiedState));
  assert.ok(collectText(findById(sbTree, "team-nav-inbox")).includes("7"));
  assert.deepEqual(env.setBadgeCalls, ["7"]);
  // Initial synced snapshot seeds seenAttentionKeys without firing startup notifications
  assert.equal(env.notifyCalls.length, 0);
  assert.equal(env.playSoundCalls.length, 0);

  // Re-render with identical state does NOT repeat setBadge
  renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, unifiedState));
  assert.deepEqual(env.setBadgeCalls, ["7"]);

  // Inbox unfiltered and project-filtered match collectAttentionItems() count, dedupe cards, and render failed deliveries
  const ibView = createView("panel", {}, unifiedState);
  const ibUnfiltered = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, unifiedState));
  const ibUnfText = collectText(ibUnfiltered).join("\n");
  assert.ok(ibUnfText.includes("Needs Human: 7"), `expected 'Needs Human: 7', got:\n${ibUnfText}`);
  assert.ok(ibUnfText.includes("7 item(s)"), `expected '7 item(s)', got:\n${ibUnfText}`);

  env.sharedMap.set("team.project", "alpha");
  const ibAlpha = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, unifiedState));
  const ibAlphaText = collectText(ibAlpha).join("\n");
  assert.ok(ibAlphaText.includes("Needs Human: 6"), `expected 'Needs Human: 6', got:\n${ibAlphaText}`);
  assert.ok(ibAlphaText.includes("6 item(s)"), `expected '6 item(s)', got:\n${ibAlphaText}`);
  // Dedupe: question renders without duplicate needs-you bead; prompt renders without duplicate needs-you bead; stalled run renders without duplicate needs-you bead
  assert.ok(findById(ibAlpha, "inbox-q-q-ask"));
  assert.equal(findById(ibAlpha, "inbox-needs-b-ask"), null);
  assert.ok(findById(ibAlpha, "inbox-agent-blocked-local/t1"));
  assert.equal(findById(ibAlpha, "inbox-needs-b-prompt"), null);
  assert.ok(findById(ibAlpha, "inbox-run-r-stall"));
  assert.equal(findById(ibAlpha, "inbox-needs-b-stall"), null);
  // Failed deliveries render with Retry, Dismiss, and clickable bead chip
  assert.ok(findById(ibAlpha, "inbox-failed-msg-m-fail-alpha"));
  assert.ok(findById(ibAlpha, "inbox-failed-msg-m-fail-closed-bead"));
  assert.ok(findById(ibAlpha, "inbox-failed-msg-m-fail-alpha-bead"));
  findById(ibAlpha, "inbox-failed-msg-m-fail-alpha-bead")._handlers.click({}, env.createCx());
  assert.equal(env.openOverlayCalls.length, 1);
  assert.equal(env.openOverlayCalls[0].props.beadId, "b-fail-msg");

  // Retry & Dismiss actions on failed delivery card
  const retried = [];
  const dismissed = [];
  ibView.client.updateMessageStatus = async (id, patch, opts) => {
    retried.push({ id, patch, hasSleep: typeof opts?.sleep === "function" });
    return { id, status: "queued" };
  };
  ibView.client.deleteMessage = async (id, opts) => {
    dismissed.push({ id, hasSleep: typeof opts?.sleep === "function" });
    return { deleted: true, id };
  };
  findById(ibAlpha, "inbox-failed-retry-m-fail-alpha")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(retried.length, 1);
  assert.equal(retried[0].id, "m-fail-alpha");
  assert.equal(retried[0].patch.status, "queued");
  assert.equal(retried[0].hasSleep, true);
  assert.match(ibView.inbox.askStatus, /Re-queued message to Coder/);

  findById(ibAlpha, "inbox-failed-dismiss-m-fail-closed-bead")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(dismissed.length, 1);
  assert.equal(dismissed[0].id, "m-fail-closed-bead");
  assert.equal(dismissed[0].hasSleep, true);
  assert.match(ibView.inbox.askStatus, /Dismissed failed message/);

  // Board asks_me filter includes deduped beads + failed-message open bead, and excludes closed + other project
  const bdView = createView("panel", {}, unifiedState);
  bdView.board.filter = "asks_me";
  const bdTree = renderWithGuard(env, () => boardMod.renderBoard(bdView, env.createCx(), env.theme, unifiedState));
  assert.ok(findById(bdTree, "board-card-b-ask"));
  assert.ok(findById(bdTree, "board-card-b-prompt"));
  assert.ok(findById(bdTree, "board-card-b-stall"));
  assert.ok(findById(bdTree, "board-card-b-fail-msg"));
  assert.equal(findById(bdTree, "board-card-b-closed-msg"), null);
  assert.equal(findById(bdTree, "board-card-b-other-proj"), null);
  env.sharedMap.set("team.project", "all");

  // 2. Notifications, setBadge, and optional playSound for NEW items only
  const notifEnv = resetHerdrTestEnv({
    settings: { font_family: "monospace", sounds: { enabled: true } },
    terminals: [{ address: "local/t1", name: "Coder", state: "live", status: "idle" }],
    agents: [{ address: "local/t1", status: "idle", space_name: "Coder" }],
  });
  const notifSb = createView("sidebar", {}, makeBaseState({ hasSynced: true }));
  renderWithGuard(notifEnv, () => sidebarMod.renderSidebar(notifSb, notifEnv.createCx(), notifEnv.theme, makeBaseState()));
  assert.deepEqual(notifEnv.setBadgeCalls, [null]);
  assert.equal(notifEnv.notifyCalls.length, 0);

  // Add 1 new question, 1 new held webhook, 1 new failed delivery, 1 new crash (4 items -> 2 individual + summary)
  // and 1 non-notifiable blocked prompt + 1 review bead (must NOT notify!)
  notifEnv.terminals[0].status = "blocked";
  notifEnv.terminals[0].report = { kind: "permission", msg: "Allow?" };
  notifEnv.agents[0].status = "blocked";
  const wave1 = makeBaseState({
    beads: [
      { id: "b-new-crash", title: "Crashed job", status: "in_progress", assignee: "human", labels: ["stage:failed"] },
      { id: "b-new-rev", title: "Ready review", status: "in_progress", assignee: "human", labels: ["stage:review"] },
    ],
    questions: [{ id: "q-new", agent: "coder", question: "Continue deploy?", status: "open" }],
    webhookEvents: [{ id: "whe-new", webhook_name: "GitHub", status: "held", rendered_prompt: "Deploy prod" }],
    messages: [{ id: "m-new-fail", from_addr: "human", to_addr: "local/t9", to_agent: "coder", status: "failed", last_error: "exited", body: "Ping" }],
    runs: [{ id: "r-new-crash", bead_id: "b-new-crash", agent: "coder", machine: "local", lead_addr: "human", status: "exited_unreported", worktree_kept: true }],
  });
  renderWithGuard(notifEnv, () => sidebarMod.renderSidebar(notifSb, notifEnv.createCx(), notifEnv.theme, wave1));
  assert.equal(notifEnv.setBadgeCalls[notifEnv.setBadgeCalls.length - 1], "6");
  assert.equal(notifEnv.notifyCalls.length, 3);
  assert.equal(notifEnv.playSoundCalls.length, 1);
  assert.equal(notifEnv.playSoundCalls[0], "blocked");
  for (const n of notifEnv.notifyCalls) {
    assert.deepEqual(n.action, { name: "team.inbox" });
  }
  assert.match(notifEnv.notifyCalls[0].title, /Held webhook: GitHub/);
  assert.match(notifEnv.notifyCalls[1].title, /New question from coder/);

  // Clicking toast action routes to Inbox
  lifecycleMod.handleSidebarCommand("inbox");
  assert.equal(notifEnv.sharedMap.get("team.view"), "inbox");
  assert.deepEqual(notifEnv.runCalls[notifEnv.runCalls.length - 1], {
    cmd: "layout.select",
    args: { stack: "team-stage", child: "panel-stage" },
    at: notifEnv.runCalls[notifEnv.runCalls.length - 1].at,
  });

  // Cleaning crashed run's worktree while bead still carries stage:failed must NOT re-notify for the same crash
  notifEnv.notifyCalls.length = 0;
  notifEnv.playSoundCalls.length = 0;
  const wave2CleanedRun = makeBaseState({
    ...wave1,
    runs: [{ ...wave1.runs[0], worktree_kept: false }],
  });
  renderWithGuard(notifEnv, () => sidebarMod.renderSidebar(notifSb, notifEnv.createCx(), notifEnv.theme, wave2CleanedRun));
  assert.equal(notifEnv.notifyCalls.length, 0);
  assert.equal(notifEnv.playSoundCalls.length, 0);

  // Failed delivery + crash individual notifications + sounds disabled + checking() guard
  notifEnv.settings = { font_family: "monospace", sounds: { enabled: false } };
  const wave3 = makeBaseState({
    ...wave2CleanedRun,
    messages: [
      ...wave2CleanedRun.messages,
      { id: "m-new-fail-2", from_addr: "human", to_addr: "local/t8", to_agent: "reviewer", status: "failed", last_error: "timeout", body: "Check PR" },
    ],
  });
  renderWithGuard(notifEnv, () => sidebarMod.renderSidebar(notifSb, notifEnv.createCx(), notifEnv.theme, wave3));
  assert.equal(notifEnv.notifyCalls.length, 1);
  assert.equal(notifEnv.notifyCalls[0].level, "error");
  assert.match(notifEnv.notifyCalls[0].title, /Failed delivery to reviewer/);
  assert.deepEqual(notifEnv.notifyCalls[0].action, { name: "team.inbox" });
  assert.equal(notifEnv.playSoundCalls.length, 0, "playSound must respect settings().sounds.enabled === false");

  // checking() === true suppresses setBadge, notify, and playSound
  notifEnv.checking = true;
  const badgeCountBeforeCheck = notifEnv.setBadgeCalls.length;
  const notifCountBeforeCheck = notifEnv.notifyCalls.length;
  const wave4 = makeBaseState({
    questions: [{ id: "q-during-check", agent: "coder", question: "Ignored?", status: "open" }],
  });
  renderWithGuard(notifEnv, () => sidebarMod.renderSidebar(notifSb, notifEnv.createCx(), notifEnv.theme, wave4));
  assert.equal(notifEnv.setBadgeCalls.length, badgeCountBeforeCheck);
  assert.equal(notifEnv.notifyCalls.length, notifCountBeforeCheck);
  assert.equal(notifEnv.playSoundCalls.length, 0);
  notifEnv.checking = false;

  // Clearing all items clears setBadge(null)
  notifEnv.terminals = [];
  notifEnv.agents = [];
  renderWithGuard(notifEnv, () => sidebarMod.renderSidebar(notifSb, notifEnv.createCx(), notifEnv.theme, makeBaseState()));
  assert.equal(notifEnv.setBadgeCalls[notifEnv.setBadgeCalls.length - 1], null);
});

test("74. Drafts stay keyed per target/question, composer shows 'to:' chip, post-await writes & busy Sets stay isolated, and Inbox avoids silent targets[0] fallback", async () => {
  const origFetch = globalThis.fetch;
  globalThis.fetch = async () => ({ ok: true, status: 200, text: async () => "{}" });
  try {
  // 66a. Room composer: drafts keyed by target address, 'to: <agent>' chip, zero render set_value, and post-await target guard
  const envRoom = resetHerdrTestEnv({
    machines: [
      { name: null, layout: "ready" },
      { name: "box", layout: "ready" },
    ],
    terminals: [
      { address: "t1", name: "agent-a", state: "live", status: "idle", labels: { "team.agent": "alice" } },
      { address: "box/t1", name: "agent-b", state: "live", status: "idle", labels: { "team.agent": "bob" } },
    ],
    focused: { agent: "t1" },
  });
  envRoom.sharedMap.set("team.selectedTerminal", "t1");
  const roomIdCtx = helpersMod.buildIdentityContext(
    { core: { id: "A-local", name: "mac" } },
    { machines: [{ id: "B-box", name: "box", state: "connected" }] },
  );
  const roomState = makeBaseState({
    identityStatus: "ready",
    identityContext: roomIdCtx,
    agentProfiles: [
      { slug: "alice", display_name: "Alice", role: "Worker" },
      { slug: "bob", display_name: "Bob", role: "Worker" },
    ],
    messages: [
      { id: "q-a1", from_addr: "human", to_addr: "core:A-local/t1", kind: "request", status: "queued", body: "Queued A", created_at: "2026-12-01T10:00:00Z" },
      { id: "q-b1", from_addr: "human", to_addr: "core:B-box/t1", kind: "request", status: "queued", body: "Queued B", created_at: "2026-12-01T10:01:00Z" },
    ],
  });
  const roomView = createView("room-composer", {}, roomState);

  const treeA1 = renderWithGuard(envRoom, () =>
    roomMod.renderRoomComposer(roomView, envRoom.createCx(), envRoom.theme, roomState),
  );
  assert.deepEqual(collectText(findById(treeA1, "room-composer-target")), ["to: Alice"]);
  assert.equal(roomView.composerLastTerminalKey, "core:A-local/t1");

  // Type draft for Alice
  roomView.composerInput.set_value("Draft for Alice");
  roomView.composerInput._emit("change", {}, envRoom.createCx());
  assert.equal(roomView.composerText, "Draft for Alice");
  assert.equal(roomView.composerDraftsByAddr["core:A-local/t1"], "Draft for Alice");

  // Switch to Bob (box/t1 -> core:B-box/t1) -> Bob draft & input empty, chip updates to Bob
  envRoom.focused = { agent: "box/t1" };
  envRoom.sharedMap.set("team.selectedTerminal", "box/t1");
  const treeB1 = renderWithGuard(envRoom, () =>
    roomMod.renderRoomComposer(roomView, envRoom.createCx(), envRoom.theme, roomState),
  );
  await envRoom.flushSpawns();
  assert.deepEqual(collectText(findById(treeB1, "room-composer-target")), ["to: Bob"]);
  assert.equal(roomView.composerLastTerminalKey, "core:B-box/t1");
  assert.equal(roomView.composerText, "");
  assert.equal(roomView.composerInput.value(), "");

  // Type draft for Bob
  roomView.composerInput.set_value("Draft for Bob");
  roomView.composerInput._emit("change", {}, envRoom.createCx());
  assert.equal(roomView.composerDraftsByAddr["core:B-box/t1"], "Draft for Bob");

  // Switch back to Alice -> Alice draft restored
  envRoom.focused = { agent: "t1" };
  envRoom.sharedMap.set("team.selectedTerminal", "t1");
  renderWithGuard(envRoom, () =>
    roomMod.renderRoomComposer(roomView, envRoom.createCx(), envRoom.theme, roomState),
  );
  await envRoom.flushSpawns();
  assert.equal(roomView.composerText, "Draft for Alice");
  assert.equal(roomView.composerInput.value(), "Draft for Alice");

  // Submit Alice, switch to Bob mid-flight -> Alice completion must NOT clobber Bob's draft/status or block Bob send
  let resolveAliceSend;
  const sentArgs = [];
  roomView.client.runTeamCli = (args) => {
    sentArgs.push(args);
    const sepIdx = args.indexOf("--");
    const targetArg = sepIdx >= 0 ? args[sepIdx + 1] : args[1];
    if (targetArg === "t1") {
      return new Promise((resolve) => { resolveAliceSend = resolve; });
    }
    return Promise.resolve({ ok: true, code: 0, data: { sent: true, queued: false } });
  };
  roomMod.submitRoomComposer(roomView, envRoom.createCx(), roomState);
  assert.equal(roomView.composerSendingAddrs.has("core:A-local/t1"), true);

  envRoom.focused = { agent: "box/t1" };
  envRoom.sharedMap.set("team.selectedTerminal", "box/t1");
  const treeBWhileAliceBusy = renderWithGuard(envRoom, () =>
    roomMod.renderRoomComposer(roomView, envRoom.createCx(), envRoom.theme, roomState),
  );
  // Let _composerInputHydrator run without waiting on unresolved resolveAliceSend
  await envRoom.createCx().sleep(0);
  assert.equal(roomView.composerText, "Draft for Bob");
  assert.equal(roomView.composerInput.value(), "Draft for Bob");
  assert.equal(roomView.sending, false);
  assert.ok(findById(treeBWhileAliceBusy, "room-composer-submit")._handlers.click, "Bob submit must stay enabled while Alice is sending");

  // Resolve Alice send while focused on Bob
  resolveAliceSend({ ok: true, code: 0, data: { sent: true, queued: false } });
  await envRoom.flushSpawns();
  assert.equal(roomView.composerText, "Draft for Bob");
  assert.equal(roomView.composerInput.value(), "Draft for Bob");
  assert.equal(roomView.composerStatus, "");
  assert.equal(roomView.composerSendingAddrs.has("core:A-local/t1"), false);

  // Return to Alice -> Alice's sent draft was cleared
  envRoom.focused = { agent: "t1" };
  envRoom.sharedMap.set("team.selectedTerminal", "t1");
  renderWithGuard(envRoom, () =>
    roomMod.renderRoomComposer(roomView, envRoom.createCx(), envRoom.theme, roomState),
  );
  await envRoom.flushSpawns();
  assert.equal(roomView.composerText, "");
  assert.equal(roomView.composerInput.value(), "");

  // Queued strip: cancelling q-a1 on Alice then switching to Bob preserves busy isolation & post-await status guard
  let resolveCancelA;
  roomView.client.deleteMessage = (id) => {
    if (id === "q-a1") return new Promise((resolve) => { resolveCancelA = resolve; });
    return Promise.resolve({ deleted: true, id });
  };
  const treeWithStripA = renderWithGuard(envRoom, () =>
    roomMod.renderRoomComposer(roomView, envRoom.createCx(), envRoom.theme, roomState),
  );
  findById(treeWithStripA, "rm-queued-cancel-q-a1")._handlers.click({}, envRoom.createCx());
  assert.equal(roomView.composerQueueBusyIds.has("q-a1"), true);
  assert.equal(roomView.composerQueueBusyAddrs.has("core:A-local/t1"), true);

  envRoom.focused = { agent: "box/t1" };
  envRoom.sharedMap.set("team.selectedTerminal", "box/t1");
  const treeWithStripB = renderWithGuard(envRoom, () =>
    roomMod.renderRoomComposer(roomView, envRoom.createCx(), envRoom.theme, roomState),
  );
  await envRoom.createCx().sleep(0);
  assert.ok(findById(treeWithStripB, "rm-queued-cancel-q-b1")._handlers.click, "Bob queue strip must stay interactive");
  resolveCancelA({ deleted: true, id: "q-a1" });
  await envRoom.flushSpawns();
  assert.equal(roomView.composerStatus, "");
  assert.equal(roomView.composerQueueBusyIds.has("q-a1"), false);
  assert.equal(roomView.composerQueueBusyAddrs.has("core:A-local/t1"), false);
  assert.equal(roomView.composerQueueBusyId, "");

  // 66b. Inbox Ask Me: drafts keyed per qid, quick answer on Q2 ignores Q1's draft, per-qid busy Set
  const envInbox = resetHerdrTestEnv({
    machines: [
      { name: null, layout: "ready" },
      { name: "box", layout: "ready" },
    ],
    terminals: [
      {
        address: "local/t1",
        name: "t1",
        state: "live",
        status: "blocked",
        labels: { "team.agent": "alice" },
        report: { app: "claude-code", kind: "question", msg: "Approve A? (Yes | No)", state: "blocked" },
      },
      {
        address: "box/t1",
        name: "t1-box",
        state: "live",
        status: "blocked",
        labels: { "team.agent": "bob" },
        report: { app: "claude-code", kind: "question", msg: "Approve B? (Yes | No)", state: "blocked" },
      },
    ],
  });
  const inboxIdCtx = helpersMod.buildIdentityContext(
    { core: { id: "A-local", name: "mac" } },
    { machines: [{ id: "B-box", name: "box", state: "connected" }] },
  );
  const inboxState = makeBaseState({
    identityStatus: "ready",
    identityContext: inboxIdCtx,
    agentProfiles: [
      { slug: "alice", display_name: "Alice", role: "Worker" },
      { slug: "bob", display_name: "Bob", role: "Worker" },
    ],
    questions: [
      { id: "q-1", status: "open", question: "First question?", options: ["Opt A1", "Opt A2"], multi: false },
      { id: "q-2", status: "open", question: "Second question?", options: ["Opt B1", "Opt B2"], multi: false },
    ],
  });
  const ibView = createView("panel", {}, inboxState);
  delete ibView.client.inspectTerminalPrompt;
  ibView.inbox.chosenByQid["q-2"] = new Set([1]);
  const ibTree1 = renderWithGuard(envInbox, () =>
    inboxMod.renderInbox(ibView, envInbox.createCx(), envInbox.theme, inboxState),
  );
  assert.equal(ibView.inbox.selectedQid, "q-1");

  // Type draft for Q1
  ibView.inbox.replyInput.set_value("Q1 custom draft");
  ibView.inbox.replyInput._emit("change", {}, envInbox.createCx());

  // Click Quick Answer on Q2 -> MUST submit "Opt B2" via hub answerQuestion and ignore Q1's draft!
  const answerHubCalls = [];
  ibView.client.answerQuestion = async (qid, payload) => {
    answerHubCalls.push([qid, payload]);
    return { id: qid, status: "answered", bd_sync_scheduled: true };
  };
  findById(ibTree1, "inbox-q-quick-answer-q-2")._handlers.click({}, envInbox.createCx());
  await envInbox.flushSpawns();
  assert.equal(answerHubCalls.length, 1);
  assert.equal(answerHubCalls[0][0], "q-2");
  assert.equal(answerHubCalls[0][1].answer, "Opt B2");
  assert.deepEqual(answerHubCalls[0][1].chosen, [1]);

  // Auto-selection returns to q-1 and restores Q1 draft cleanly via async hydrator
  const ibTree2 = renderWithGuard(envInbox, () =>
    inboxMod.renderInbox(ibView, envInbox.createCx(), envInbox.theme, ibView.client.snapshot()),
  );
  await envInbox.flushSpawns();
  assert.equal(ibView.inbox.selectedQid, "q-1");
  assert.equal(ibView.inbox.replyText, "Q1 custom draft");
  assert.equal(ibView.inbox.replyInput.value(), "Q1 custom draft");

  // Re-open Q2 in state for switch + per-qid isolation check
  ibView.client.state.questions[1] = {
    id: "q-2",
    status: "open",
    question: "Second question?",
    options: ["Opt B1", "Opt B2"],
    multi: false,
  };
  const ibTree3 = renderWithGuard(envInbox, () =>
    inboxMod.renderInbox(ibView, envInbox.createCx(), envInbox.theme, ibView.client.snapshot()),
  );
  // Switch to Q2 via Reply... -> Q2 draft is empty; return to Q1 -> Q1 draft restored
  findById(ibTree3, "inbox-q-select-q-2")._handlers.click({}, envInbox.createCx());
  assert.equal(ibView.inbox.selectedQid, "q-2");
  assert.equal(ibView.inbox.replyText, "");
  assert.equal(ibView.inbox.replyInput.value(), "");
  const ibTree4 = renderWithGuard(envInbox, () =>
    inboxMod.renderInbox(ibView, envInbox.createCx(), envInbox.theme, ibView.client.snapshot()),
  );
  findById(ibTree4, "inbox-q-select-q-1")._handlers.click({}, envInbox.createCx());
  assert.equal(ibView.inbox.selectedQid, "q-1");
  assert.equal(ibView.inbox.replyText, "Q1 custom draft");
  assert.equal(ibView.inbox.replyInput.value(), "Q1 custom draft");

  // Optimistic hide + per-question busy Set: submitting Q1 hides Q1 immediately while keeping Q2 interactive
  ibView.inbox.chosenByQid["q-2"] = new Set([1]);
  let resolveQ1;
  ibView.client.answerQuestion = (qid) => {
    if (qid === "q-1") return new Promise((resolve) => { resolveQ1 = resolve; });
    return Promise.resolve({ id: qid, status: "answered", bd_sync_scheduled: true });
  };
  const ibTreeBeforeQ1 = renderWithGuard(envInbox, () =>
    inboxMod.renderInbox(ibView, envInbox.createCx(), envInbox.theme, ibView.client.snapshot()),
  );
  findById(ibTreeBeforeQ1, "inbox-q-answer-q-1")._handlers.click({}, envInbox.createCx());
  assert.equal(ibView.inbox.askBusyQids.has("q-1"), true);
  assert.equal(ibView.inbox.askBusyQids.has("q-2"), false);
  const ibTreeWhileQ1Busy = renderWithGuard(envInbox, () =>
    inboxMod.renderInbox(ibView, envInbox.createCx(), envInbox.theme, ibView.client.snapshot()),
  );
  assert.equal(findById(ibTreeWhileQ1Busy, "inbox-q-q-1"), null, "Q1 hidden optimistically while in flight");
  assert.ok(
    findById(ibTreeWhileQ1Busy, "inbox-q-answer-q-2")?._handlers?.click ||
    findById(ibTreeWhileQ1Busy, "inbox-q-quick-answer-q-2")?._handlers?.click,
  );
  await envInbox.createCx().sleep(0);
  resolveQ1({ id: "q-1", status: "answered", bd_sync_scheduled: true });
  await envInbox.flushSpawns();
  assert.equal(ibView.inbox.askBusyQids.has("q-1"), false);

  // 66c. Prompt cards: reply drafts keyed by canonical terminal key, busy Set per key, and multiCustomKey guard
  const promptTree1 = renderWithGuard(envInbox, () =>
    inboxMod.renderInbox(ibView, envInbox.createCx(), envInbox.theme, inboxState),
  );
  findById(promptTree1, "inbox-prompt-local/t1-reply-toggle")._handlers.click({}, envInbox.createCx());
  ibView.inbox.promptReplyInput.set_value("Reply for t1");
  ibView.inbox.promptReplyInput._emit("change", {}, envInbox.createCx());
  assert.equal(ibView.inbox.promptReplyDraftsByAddr["core:A-local/t1"], "Reply for t1");

  // Switch reply target to box/t1 -> reply input becomes empty
  findById(promptTree1, "inbox-prompt-box/t1-reply-toggle")._handlers.click({}, envInbox.createCx());
  assert.equal(ibView.inbox.promptTargetAddr, "box/t1");
  assert.equal(ibView.inbox.promptReplyText, "");
  assert.equal(ibView.inbox.promptReplyInput.value(), "");

  // Switch back to local/t1 -> reply draft restored
  findById(promptTree1, "inbox-prompt-local/t1-reply-toggle")._handlers.click({}, envInbox.createCx());
  assert.equal(ibView.inbox.promptTargetAddr, "local/t1");
  assert.equal(ibView.inbox.promptReplyText, "Reply for t1");
  assert.equal(ibView.inbox.promptReplyInput.value(), "Reply for t1");

  // Busy Set + optimistic dismiss: local/t1 key send in flight hides local/t1 immediately, leaving box/t1 interactive
  let resolveHcT1;
  envInbox.hcImpl = (args) => {
    if (args[1] === "local/t1") {
      return new Promise((resolve) => { resolveHcT1 = resolve; });
    }
    return Promise.resolve({ code: 0, stdout: "", stderr: "" });
  };
  findById(promptTree1, "inbox-prompt-local/t1-opt-0")._handlers.click({}, envInbox.createCx());
  assert.equal(ibView.inbox.promptBusyAddrs.has("core:A-local/t1"), true);
  assert.equal(ibView.inbox.promptBusyAddrs.has("core:B-box/t1"), false);
  const promptTreeBusy = renderWithGuard(envInbox, () =>
    inboxMod.renderInbox(ibView, envInbox.createCx(), envInbox.theme, ibView.client.snapshot()),
  );
  assert.equal(findById(promptTreeBusy, "inbox-agent-blocked-local/t1"), null, "local/t1 dismissed optimistically while in flight");
  assert.ok(findById(promptTreeBusy, "inbox-prompt-box/t1-opt-0")._handlers.click);
  await envInbox.createCx().sleep(0);
  resolveHcT1({ code: 0, stdout: "", stderr: "" });
  await envInbox.flushSpawns();
  assert.equal(ibView.inbox.promptBusyAddrs.has("core:A-local/t1"), false);

  // Transition local/t1 to a new prompt so structured prompt card renders
  envInbox.terminals[0].report = { kind: "question", msg: "Next structured prompt?" };

  // Structured prompt: submitting local/t1 does NOT wipe box/t1's active multiCustomKey/multiCustomInput
  ibView.inbox.promptDetailsByAddr["local/t1"] = {
    loading: false,
    data: { questions: [{ header: "Q1", question: "Pick?", multiSelect: false, options: [{ label: "Yes" }] }] },
  };
  ibView.inbox.promptSelectionsByAddr["local/t1"] = { 0: { optionIndex: 0 } };
  ibView.inbox.multiCustomKey = "box/t1|0";
  ibView.inbox.multiCustomInput.set_value("Keep box custom");
  let resolveSubmitT1;
  ibView.client.submitTerminalPromptAnswers = () =>
    new Promise((resolve) => { resolveSubmitT1 = resolve; });
  const structTree = renderWithGuard(envInbox, () =>
    inboxMod.renderInbox(ibView, envInbox.createCx(), envInbox.theme, inboxState),
  );
  findById(structTree, "inbox-prompt-local/t1-submit-answers")._handlers.click({}, envInbox.createCx());
  await envInbox.createCx().sleep(0);
  resolveSubmitT1({ ok: true, data: { summary: "ok" } });
  await envInbox.flushSpawns();
  assert.equal(ibView.inbox.multiCustomKey, "box/t1|0");
  assert.equal(ibView.inbox.multiCustomInput.value(), "Keep box custom");

  // 66d. Inbox composer: drafts keyed per canonical terminal key, searchable target picker, post-await guard, and NO silent fallback to targets[0]
  ibView.inbox.target = "local/t1";
  ibView.inbox.composerInput.set_value("Inbox draft for t1");
  ibView.inbox.composerInput._emit("change", {}, envInbox.createCx());
  assert.equal(ibView.inbox.composerDraftsByAddr["core:A-local/t1"], "Inbox draft for t1");
  const ibCompTree1 = renderWithGuard(envInbox, () =>
    inboxMod.renderInbox(ibView, envInbox.createCx(), envInbox.theme, inboxState),
  );
  // Open searchable target dropdown -> search "box" -> pick box/t1 -> draft clears; pick local/t1 -> draft restores
  findById(ibCompTree1, "inbox-target-dropdown")._handlers.click({}, envInbox.createCx());
  assert.equal(ibView.inbox.targetMenuOpen, true);
  ibView.inbox.targetSearchInput.set_value("box");
  ibView.inbox.targetSearchInput._emit("change", {}, envInbox.createCx());
  const ibCompDropOpen = renderWithGuard(envInbox, () =>
    inboxMod.renderInbox(ibView, envInbox.createCx(), envInbox.theme, inboxState),
  );
  assert.ok(findById(ibCompDropOpen, "inbox-target-dropdown-item-box-t1"));
  assert.equal(findById(ibCompDropOpen, "inbox-target-dropdown-item-local-t1"), null);
  findById(ibCompDropOpen, "inbox-target-dropdown-item-box-t1")._handlers.click({}, envInbox.createCx());
  assert.equal(ibView.inbox.targetMenuOpen, false);
  assert.equal(ibView.inbox.target, "box/t1");
  assert.equal(ibView.inbox.composerText, "");
  assert.equal(ibView.inbox.composerInput.value(), "");
  ibView.inbox.targetSearchInput.set_value("");
  ibView.inbox.targetSearchInput._emit("change", {}, envInbox.createCx());
  const ibCompTree2 = renderWithGuard(envInbox, () =>
    inboxMod.renderInbox(ibView, envInbox.createCx(), envInbox.theme, inboxState),
  );
  findById(ibCompTree2, "inbox-target-dropdown")._handlers.click({}, envInbox.createCx());
  const ibCompDropOpen2 = renderWithGuard(envInbox, () =>
    inboxMod.renderInbox(ibView, envInbox.createCx(), envInbox.theme, inboxState),
  );
  findById(ibCompDropOpen2, "inbox-target-dropdown-item-local-t1")._handlers.click({}, envInbox.createCx());
  assert.equal(ibView.inbox.target, "local/t1");
  assert.equal(ibView.inbox.composerText, "Inbox draft for t1");
  assert.equal(ibView.inbox.composerInput.value(), "Inbox draft for t1");

  // Send to local/t1, switch to box/t1 mid-flight -> box/t1 stays sendable, local/t1 completion does not wipe box/t1
  findById(
    renderWithGuard(envInbox, () => inboxMod.renderInbox(ibView, envInbox.createCx(), envInbox.theme, inboxState)),
    "inbox-target-dropdown",
  )._handlers.click({}, envInbox.createCx());
  findById(
    renderWithGuard(envInbox, () => inboxMod.renderInbox(ibView, envInbox.createCx(), envInbox.theme, inboxState)),
    "inbox-target-dropdown-item-box-t1",
  )._handlers.click({}, envInbox.createCx());
  assert.equal(ibView.inbox.target, "box/t1");
  ibView.inbox.composerInput.set_value("Inbox draft for box");
  ibView.inbox.composerInput._emit("change", {}, envInbox.createCx());
  findById(
    renderWithGuard(envInbox, () => inboxMod.renderInbox(ibView, envInbox.createCx(), envInbox.theme, inboxState)),
    "inbox-target-dropdown",
  )._handlers.click({}, envInbox.createCx());
  findById(
    renderWithGuard(envInbox, () => inboxMod.renderInbox(ibView, envInbox.createCx(), envInbox.theme, inboxState)),
    "inbox-target-dropdown-item-local-t1",
  )._handlers.click({}, envInbox.createCx());
  assert.equal(ibView.inbox.target, "local/t1");
  let resolveInboxT1;
  ibView.client.runTeamCli = (args) => {
    if (args[1] === "local/t1") return new Promise((resolve) => { resolveInboxT1 = resolve; });
    return Promise.resolve({ ok: true, code: 0, data: { sent: true } });
  };
  inboxMod.submitInboxComposer(ibView, envInbox.createCx(), inboxState);
  assert.equal(ibView.inbox.sendingAddrs.has("core:A-local/t1"), true);
  findById(
    renderWithGuard(envInbox, () => inboxMod.renderInbox(ibView, envInbox.createCx(), envInbox.theme, inboxState)),
    "inbox-target-dropdown",
  )._handlers.click({}, envInbox.createCx());
  findById(
    renderWithGuard(envInbox, () => inboxMod.renderInbox(ibView, envInbox.createCx(), envInbox.theme, inboxState)),
    "inbox-target-dropdown-item-box-t1",
  )._handlers.click({}, envInbox.createCx());
  assert.equal(ibView.inbox.target, "box/t1");
  assert.equal(ibView.inbox.composerText, "Inbox draft for box");
  assert.equal(ibView.inbox.sending, false);
  await envInbox.createCx().sleep(0);
  resolveInboxT1({ ok: true, code: 0, data: { sent: true, queued: false } });
  await envInbox.flushSpawns();
  assert.equal(ibView.inbox.composerText, "Inbox draft for box");
  assert.equal(ibView.inbox.composerInput.value(), "Inbox draft for box");
  assert.equal(ibView.inbox.sendingAddrs.has("core:A-local/t1"), false);
  assert.equal(ibView.inbox.composerDraftsByAddr["core:A-local/t1"], undefined);

  // Switch back to local/t1, then remove local/t1 from live terminals -> must NOT silently fall back to box/t1 (targets[0])!
  ibView.inbox.target = "local/t1";
  envInbox.terminals.shift();
  const inboxSendCalls = [];
  ibView.client.runTeamCli = async (args) => {
    inboxSendCalls.push(args);
    return { ok: true, code: 0, data: { sent: true } };
  };
  const ibMissingTree = renderWithGuard(envInbox, () =>
    inboxMod.renderInbox(ibView, envInbox.createCx(), envInbox.theme, inboxState),
  );
  assert.equal(ibView.inbox.target, "local/t1");
  assert.match(collectText(findById(ibMissingTree, "inbox-target-dropdown")).join(" "), /local\/t1 \(offline/);
  assert.equal(findById(ibMissingTree, "inbox-composer-send")._handlers.click, undefined);
  inboxMod.submitInboxComposer(ibView, envInbox.createCx(), inboxState);
  await envInbox.flushSpawns();
  assert.equal(inboxSendCalls.length, 0);
  assert.match(ibView.inbox.composerError, /local\/t1 is no longer live/);
  await envInbox.flushSpawns();
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("collectAttentionItems surfaces older held webhook approval past 100 newer events (C-234)", () => {
  const env = resetHerdrTestEnv();
  const webhookEvents = [
    ...Array.from({ length: 105 }, (_, i) => ({
      id: `wh-new-${i}`,
      webhook_id: "wh-1",
      status: i % 2 === 0 ? "dispatched" : "filtered",
      received_at: `2026-05-01T12:${String(Math.floor(i / 60)).padStart(2, "0")}:${String(i % 60).padStart(2, "0")}Z`,
    })),
    {
      id: "wh-held-old",
      webhook_id: "wh-1",
      status: "held",
      bead_id: "bd-wh",
      received_at: "2026-05-01T00:00:00Z",
    },
  ];
  const state = makeBaseState({
    hubFeatures: ["snapshot", "webhooks"],
    webhooks: [{ id: "wh-1", slug: "gh", project: "alpha", require_approval: true }],
    webhookEvents,
  });
  const items = helpersMod.collectAttentionItems(state, env.agents, env.terminals);
  const held = items.filter((it) => it.kind === "webhook");
  assert.deepEqual(held.map((it) => it.id), ["webhook:wh-held-old"]);
  const alphaHeld = helpersMod.collectAttentionItems(state, env.agents, env.terminals, { project: "alpha" });
  assert.deepEqual(alphaHeld.filter((it) => it.kind === "webhook").map((it) => it.id), ["webhook:wh-held-old"]);
});
