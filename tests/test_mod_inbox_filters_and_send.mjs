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

test("14. sendRawToTargets and submitRenameTerminal call closeOverlay strictly AFTER await hc(...) finishes", async () => {
  // 14a. sendRawToTargets
  let resolveHc;
  const env = resetHerdrTestEnv({
    props: { role: "overlay", overlay: "ov-send" },
    hcImpl: () =>
      new Promise((resolve) => {
        resolveHc = resolve;
      }),
  });
  const ovView = createView("overlay", env.props);
  ovView.client.logMessage = async () => null;

  panelsMod.sendRawToTargets(
    ovView,
    env.createCx(),
    [{ address: "dev-box-01/t10", displayName: "Worker" }],
    "/compact",
    { overlayId: "ov-send", alwaysClose: true },
  );

  // Let async task reach `await hc(...)`
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(env.hcCalls.length, 1);
  assert.equal(env.closeOverlayCalls.length, 0, "closeOverlay must NOT run before hc resolves");

  resolveHc({ code: 0, stdout: "", stderr: "" });
  await env.flushSpawns();
  assert.equal(env.closeOverlayCalls.length, 1);
  assert.equal(env.closeOverlayCalls[0].id, "ov-send");
  assert.ok(env.closeOverlayCalls[0].at > env.hcCalls[0].at);

  // 14b. submitRenameTerminal
  let resolveRenameHc;
  const env2 = resetHerdrTestEnv({
    props: {
      role: "overlay",
      overlayKind: "rename-terminal",
      overlay: "ov-rename",
      target: { address: "dev-box-01/t10", displayName: "Old" },
    },
    hcImpl: () =>
      new Promise((resolve) => {
        resolveRenameHc = resolve;
      }),
  });
  const renameView = createView("overlay", env2.props);
  renameView.overlayState.renameText = "New Name";

  panelsMod.submitRenameTerminal(renameView, env2.createCx());
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(env2.hcCalls.length, 1);
  assert.deepEqual(env2.hcCalls[0].args, ["label", "dev-box-01/t10", "team.title=New Name"]);
  assert.equal(env2.closeOverlayCalls.length, 0, "closeOverlay must NOT run before rename hc resolves");

  resolveRenameHc({ code: 0, stdout: "", stderr: "" });
  await env2.flushSpawns();
  assert.equal(env2.closeOverlayCalls.length, 1);
  assert.equal(env2.closeOverlayCalls[0].id, "ov-rename");
  assert.ok(env2.closeOverlayCalls[0].at > env2.hcCalls[0].at);

  // 14c. Failure leaves overlay open and sets overlayState.error
  const env3 = resetHerdrTestEnv({
    props: {
      role: "overlay",
      overlayKind: "rename-terminal",
      overlay: "ov-rename-fail",
      target: { address: "dev-box-01/t10", displayName: "Old" },
    },
    hcImpl: async () => ({ code: 1, stdout: "", stderr: "permission denied" }),
  });
  const failView = createView("overlay", env3.props);
  failView.overlayState.renameText = "Bad";
  panelsMod.submitRenameTerminal(failView, env3.createCx());
  await env3.flushSpawns();
  assert.equal(env3.closeOverlayCalls.length, 0);
  assert.equal(failView.overlayState.error, "permission denied");
});

test("18. Inbox resolves readable names, bare-address project filtering, filter pills, status/kind badges, and Deliver now", async () => {
  const env = resetHerdrTestEnv({
    terminals: [
      {
        address: "dev-box-01/t18j",
        state: "live",
        status: "idle",
        labels: { "team.agent": "ilsa", "team.project": "cloaks-in-the-dark" },
      },
      {
        address: "dev-box-01/t188",
        state: "live",
        status: "working",
        labels: { "team.agent": "michael", "team.project": "cloaks-in-the-dark" },
      },
      {
        address: "dev-box-01/t200",
        state: "live",
        status: "idle",
        labels: { "team.agent": "coder", "team.project": "flatland" },
      },
    ],
    agents: [
      { address: "dev-box-01/t188", status: "working", space_name: "Michael" },
    ],
  });
  env.sharedMap.set("team.project", "cloaks-in-the-dark");

  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    agentProfiles: [
      { slug: "ilsa", display_name: "Ilsa", harness: "claude", model: "sonnet", role: "Researcher" },
      { slug: "michael", display_name: "Michael", harness: "claude", model: "opus", role: "Orchestrator" },
      { slug: "greta", display_name: "Greta", harness: "claude", model: "sonnet", role: "Editor" },
      { slug: "coder", display_name: "Coder", harness: "claude", model: "sonnet", role: "Coder" },
    ],
    runs: [
      {
        id: "run-ilsa",
        bead_id: "",
        agent: "ilsa",
        machine: "core:B-remote",
        project: "cloaks-in-the-dark",
        terminal: "core:B-remote/t18j",
        status: "running",
        started_at: "2026-04-02T10:00:00Z",
      },
      {
        id: "run-michael",
        bead_id: "",
        agent: "michael",
        machine: "core:B-remote",
        project: "cloaks-in-the-dark",
        terminal: "core:B-remote/t188",
        status: "running",
        started_at: "2026-04-02T10:01:00Z",
      },
    ],
    messages: [
      {
        id: "m-queued",
        from_addr: "core:B-remote/t18j",
        to_addr: "core:B-remote/t188",
        from_agent: "",
        to_agent: "",
        project: "",
        kind: "report",
        mode: "send",
        status: "queued",
        body: "Draft chapters complete",
        created_at: "2026-04-02T10:05:00Z",
      },
      {
        id: "m-dispatch",
        from_addr: "human",
        to_addr: "core:B-remote/t189",
        from_agent: "human",
        to_agent: "greta",
        project: "cloaks-in-the-dark",
        kind: "dispatch",
        mode: "spawn",
        status: "delivered",
        body: "Spawned Greta",
        created_at: "2026-04-02T10:04:00Z",
      },
      {
        id: "m-failed",
        from_addr: "core:B-remote/t188",
        to_addr: "core:B-remote/t404",
        from_agent: "michael",
        to_agent: "greta",
        project: "cloaks-in-the-dark",
        kind: "request",
        mode: "send",
        status: "failed",
        last_error: "target terminal exited",
        body: "Old task",
        created_at: "2026-04-02T10:03:00Z",
      },
      {
        id: "m-other-proj",
        from_addr: "human",
        to_addr: "core:B-remote/t200",
        from_agent: "human",
        to_agent: "coder",
        project: "flatland",
        kind: "request",
        mode: "send",
        status: "queued",
        body: "Flatland only",
        created_at: "2026-04-02T10:06:00Z",
      },
    ],
  });

  const view = createView("panel", {}, state);
  const treeAll = renderWithGuard(env, () =>
    inboxMod.renderInbox(view, env.createCx(), env.theme, state),
  );

  // Bare-address message t18j -> t188 matches cloaks-in-the-dark and renders Ilsa -> Michael
  const msgQueuedEl = findById(treeAll, "inbox-msg-m-queued");
  assert.ok(msgQueuedEl, "expected bare-address t18j -> t188 message to appear under cloaks-in-the-dark");
  const msgQueuedText = collectText(msgQueuedEl).join(" ");
  assert.ok(msgQueuedText.includes("Ilsa -> Michael"), `expected 'Ilsa -> Michael', got: ${msgQueuedText}`);
  assert.ok(msgQueuedText.includes("report"));
  assert.ok(msgQueuedText.includes("queued"));

  // You -> Greta for dispatch
  const msgDispatchEl = findById(treeAll, "inbox-msg-m-dispatch");
  assert.ok(msgDispatchEl);
  const msgDispatchText = collectText(msgDispatchEl).join(" ");
  assert.ok(msgDispatchText.includes("You -> Greta"), `expected 'You -> Greta', got: ${msgDispatchText}`);
  assert.ok(msgDispatchText.includes("dispatch"));

  // Failed badge & error text
  const msgFailedEl = findById(treeAll, "inbox-msg-m-failed");
  assert.ok(msgFailedEl);
  const msgFailedText = collectText(msgFailedEl).join(" ");
  assert.ok(msgFailedText.includes("failed"));
  assert.ok(msgFailedText.includes("target terminal exited"));

  // Other project excluded
  assert.equal(findById(treeAll, "inbox-msg-m-other-proj"), null);

  // Filter pills: All | Queued (1) | Dispatches | Reports
  const queuedPill = findById(treeAll, "inbox-msg-filter-queued");
  assert.ok(queuedPill);
  assert.ok(collectText(queuedPill).includes("Queued (1)"));
  queuedPill._handlers.click({}, env.createCx());
  assert.equal(view.inbox.msgFilter, "queued");
  const treeQueued = renderWithGuard(env, () =>
    inboxMod.renderInbox(view, env.createCx(), env.theme, state),
  );
  assert.ok(findById(treeQueued, "inbox-msg-m-queued"));
  assert.equal(findById(treeQueued, "inbox-msg-m-dispatch"), null);
  assert.equal(findById(treeQueued, "inbox-msg-m-failed"), null);

  findById(treeQueued, "inbox-msg-filter-dispatches")._handlers.click({}, env.createCx());
  const treeDispatches = renderWithGuard(env, () =>
    inboxMod.renderInbox(view, env.createCx(), env.theme, state),
  );
  assert.ok(findById(treeDispatches, "inbox-msg-m-dispatch"));
  assert.equal(findById(treeDispatches, "inbox-msg-m-queued"), null);

  findById(treeDispatches, "inbox-msg-filter-reports")._handlers.click({}, env.createCx());
  const treeReports = renderWithGuard(env, () =>
    inboxMod.renderInbox(view, env.createCx(), env.theme, state),
  );
  assert.ok(findById(treeReports, "inbox-msg-m-queued"));
  assert.equal(findById(treeReports, "inbox-msg-m-dispatch"), null);

  // Search by resolved display name ("Ilsa") matches bare t18j message
  view.inbox.msgFilter = "all";
  view.inbox.msgSearchText = "ilsa";
  const treeSearch = renderWithGuard(env, () =>
    inboxMod.renderInbox(view, env.createCx(), env.theme, state),
  );
  assert.ok(findById(treeSearch, "inbox-msg-m-queued"));
  assert.equal(findById(treeSearch, "inbox-msg-m-dispatch"), null);

  // Deliver now button on remote queued t188 invokes view.client.deliverMessageNow("m-queued")
  view.inbox.msgSearchText = "";
  const deliveredIds = [];
  view.client.deliverMessageNow = async (id) => {
    deliveredIds.push(id);
    return { id, status: "delivered" };
  };
  const deliverBtn = findById(treeQueued, "inbox-msg-deliver-m-queued");
  assert.ok(deliverBtn?._handlers?.click, "expected Deliver now button on queued message");
  deliverBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(deliveredIds, ["m-queued"]);
  assert.ok(view.inbox.composerStatus.includes("Delivered queued message"));

  // Inbox composer in Send mode against working target sets "Queued for delivery when idle"
  view.inbox.target = "dev-box-01/t188";
  view.inbox.sendMode = "send";
  view.inbox.composerText = "Check status";
  view.client.runTeamCli = async () => ({
    ok: true,
    code: 0,
    data: { sent: false, queued: true, message: { id: "m-new", status: "queued" } },
  });
  inboxMod.submitInboxComposer(view, env.createCx(), state);
  await env.flushSpawns();
  assert.equal(view.inbox.composerStatus, "Queued for delivery when idle");
  assert.equal(view.inbox.composerError, "");

  // computeDigest includes message status/fields so status changes trigger UI refresh
  const d1 = view.client.computeDigest();
  view.client.state.messages[0].status = "failed";
  const d2 = view.client.computeDigest();
  assert.notEqual(d1, d2);
});

test("39. Room Send succeeds on done/working, renders rm-queued-strip, Inbox renders inbox-cancel-*, and refreshAll gates contextRules when snapshot lacks context_rules", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: "dev-box-01", layout: "ready" }],
    terminals: [
      {
        address: "dev-box-01/t10",
        name: "coder-one",
        state: "live",
        status: "done",
        labels: { "team.agent": "coder" },
      },
    ],
    focused: { agent: "dev-box-01/t10" },
  });
  env.sharedMap.set("team.selectedTerminal", "dev-box-01/t10");

  const queuedMsgs = [
    {
      id: "m-q-2",
      from_addr: "human",
      to_addr: "core:B-remote/t10",
      kind: "request",
      status: "queued",
      body: "Second queued by canonical addr",
      created_at: "2026-04-16T10:02:00Z",
    },
    {
      id: "m-q-1",
      from_addr: "human",
      to_addr: "core:B-remote/t10",
      kind: "request",
      status: "queued",
      body: "First queued by canonical addr",
      created_at: "2026-04-16T10:01:00Z",
    },
    {
      id: "m-q-other",
      from_addr: "human",
      to_addr: "core:B-remote/t99",
      kind: "request",
      status: "queued",
      body: "Different terminal",
      created_at: "2026-04-16T10:00:00Z",
    },
  ];
  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    agentProfiles: [{ slug: "coder", display_name: "Coder", role: "Worker" }],
    messages: queuedMsgs,
  });

  // 39a. Send in Room when oscStatus === "done" succeeds without "Agent busy/unread"
  const roomView = createView("room-composer", {}, state);
  const cliCalls = [];
  roomView.client.runTeamCli = async (args) => {
    cliCalls.push(args);
    return { ok: true, code: 0, data: { sent: true, queued: false } };
  };
  roomView.sendMode = "send";
  roomView.composerInput.set_value("Proceed on done terminal");
  roomView.composerText = "Proceed on done terminal";

  roomMod.submitRoomComposer(roomView, env.createCx(), state);
  await env.flushSpawns();

  assert.equal(cliCalls.length, 1);
  assert.deepEqual(cliCalls[0], [
    "send",
    "--mode",
    "send",
    "--kind",
    "request",
    "--from",
    "human",
    "--json",
    "--",
    "dev-box-01/t10",
    "Proceed on done terminal",
  ]);
  assert.equal(roomView.composerText, "");
  assert.equal(roomView.composerInput.value(), "");
  assert.equal(roomView.composerError, "");
  assert.equal(roomView.composerStatus, "Sent to Coder");

  // 39b. Send in Room when oscStatus === "working" queues cleanly and sets "Queued for ..."
  env.terminals[0].status = "working";
  roomView.client.runTeamCli = async (args) => {
    cliCalls.push(args);
    return {
      ok: true,
      code: 0,
      data: { sent: false, queued: true, message: { id: "m-q-3", status: "queued" } },
    };
  };
  roomView.composerInput.set_value("Follow up while working");
  roomView.composerText = "Follow up while working";

  roomMod.submitRoomComposer(roomView, env.createCx(), state);
  await env.flushSpawns();

  assert.equal(cliCalls.length, 2);
  assert.equal(roomView.composerText, "");
  assert.equal(roomView.composerInput.value(), "");
  assert.equal(roomView.composerError, "");
  assert.match(roomView.composerStatus, /^Queued for Coder/);

  // 39c. Room renders rm-queued-strip in FIFO order with rm-queued-deliver-* and rm-queued-cancel-*
  // and zero synchronous set_value() during render()
  const roomTree = renderWithGuard(env, () =>
    roomMod.renderRoomComposer(roomView, env.createCx(), env.theme, state),
  );
  const strip = findById(roomTree, "rm-queued-strip");
  assert.ok(strip, "expected rm-queued-strip in Room composer");
  assert.ok(findById(strip, "rm-queued-msg-m-q-1"));
  assert.ok(findById(strip, "rm-queued-msg-m-q-2"));
  assert.equal(findById(strip, "rm-queued-msg-m-q-other"), null);
  assert.deepEqual(collectText(findById(strip, "rm-queued-pos-m-q-1")), ["#1"]);
  assert.deepEqual(collectText(findById(strip, "rm-queued-pos-m-q-2")), ["#2"]);

  const deliverBtn = findById(strip, "rm-queued-deliver-m-q-1");
  const cancelBtn = findById(strip, "rm-queued-cancel-m-q-1");
  assert.ok(deliverBtn?._handlers?.click);
  assert.ok(cancelBtn?._handlers?.click);

  const deletedIds = [];
  roomView.client.deleteMessage = async (id) => {
    deletedIds.push(id);
    return { deleted: true, id };
  };
  cancelBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(deletedIds, ["m-q-1"]);
  assert.equal(roomView.composerStatus, "Cancelled queued message");
  assert.equal(roomView.composerQueueBusyId, "");

  // 39d. Inbox -> Everyone renders inbox-cancel-* on queued rows and calls deleteMessage
  const inboxView = createView("panel", {}, state);
  const inboxDeletedIds = [];
  inboxView.client.deleteMessage = async (id) => {
    inboxDeletedIds.push(id);
    return { deleted: true, id };
  };
  const inboxTree = renderWithGuard(env, () =>
    inboxMod.renderInbox(inboxView, env.createCx(), env.theme, state),
  );
  const inboxCancelBtn = findById(inboxTree, "inbox-cancel-m-q-1");
  assert.ok(inboxCancelBtn?._handlers?.click, "expected inbox-cancel-m-q-1 button on queued row");
  inboxCancelBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(inboxDeletedIds, ["m-q-1"]);
  assert.match(inboxView.inbox.composerStatus, /Cancelled queued message/);
  assert.equal(inboxView.inbox.deliverBusy, false);

  // Error case on Inbox Cancel populates view.inbox.composerError cleanly
  inboxView.client.deleteMessage = async () => {
    throw new Error("delete failed");
  };
  inboxCancelBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(inboxView.inbox.composerError, "delete failed");
  assert.equal(inboxView.inbox.deliverBusy, false);

  // 39e. refreshAll clears contextRules without marking hubOnline = false when snapshot lacks 'context_rules'
  const origFetch = globalThis.fetch;
  try {
    const client = new clientMod.TeamClient();
    client.configLoaded = true;
    client.bdToken = "bd-tok";
    client.hubToken = "hub-tok";
    client.state.contextRules = [{ id: "stale-rule", name: "Stale" }];

    globalThis.fetch = async (url) => {
      const u = String(url);
      if (u.includes("/snapshot")) {
        return {
          ok: true,
          status: 200,
          async text() {
            return JSON.stringify({
              revision: 1,
              api_version: 1,
              features: ["snapshot"],
              context_rules: [{ id: "ignored-rule", name: "ShouldBeGated" }],
            });
          },
        };
      }
      if (u.includes("/v0/beads/issues")) {
        return {
          ok: true,
          status: 200,
          async text() {
            return JSON.stringify({ items: [], has_more: false });
          },
        };
      }
      if (u.includes("/v0/beads/context")) {
        return {
          ok: true,
          status: 200,
          async text() {
            return JSON.stringify({ backend: "dolt", database: "herdr" });
          },
        };
      }
      return {
        ok: true,
        status: 200,
        async text() {
          return JSON.stringify({ items: [] });
        },
      };
    };

    await client.refreshAll(true);
    assert.equal(client.state.hubOnline, true, "missing context_rules feature must NOT mark hubOnline = false");
    assert.equal(client.state.bdOnline, true);
    assert.equal(client.state.offlineReason, "");
    assert.deepEqual(client.state.contextRules, []);
    assert.equal(client.hasFeature("context_rules"), false);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("41. computeCounts includes heldWebhooks in askMe, Sidebar shows red Inbox badge, and Inbox renders Outside held webhooks with Approve & Reject", async () => {
  const env = resetHerdrTestEnv();
  const state = makeBaseState({
    webhooks: [
      { id: "wh-1", slug: "deploy-hook", name: "Deploy Hook", project: "herdr" },
    ],
    webhookEvents: [
      {
        id: "ev-held-1",
        webhook_id: "wh-1",
        webhook_slug: "deploy-hook",
        webhook_name: "Deploy Hook",
        status: "held",
        event_type: "release.published",
        payload_preview: '{"tag":"v1.2.3"}',
        rendered_prompt: "Deploy release v1.2.3",
        received_at: "2026-04-17T02:00:00Z",
      },
      {
        id: "ev-held-2",
        webhook_id: "wh-1",
        webhook_slug: "deploy-hook",
        webhook_name: "Deploy Hook",
        status: "held",
        event_type: "push",
        payload_preview: '{"ref":"main"}',
        rendered_prompt: "Push to main",
        received_at: "2026-04-17T02:01:00Z",
      },
      {
        id: "ev-dispatched",
        webhook_id: "wh-1",
        webhook_slug: "deploy-hook",
        webhook_name: "Deploy Hook",
        status: "dispatched",
        event_type: "ping",
        payload_preview: "{}",
        received_at: "2026-04-17T01:00:00Z",
      },
    ],
  });

  const counts = helpersMod.computeCounts(state, [], []);
  assert.equal(counts.heldWebhooks, 2);
  assert.equal(counts.askMe, 2);

  // Sidebar Inbox badge displays "2"
  const sbView = createView("sidebar", {}, state);
  const sbTree = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  const navInbox = findById(sbTree, "team-nav-inbox");
  assert.ok(navInbox);
  assert.ok(collectText(navInbox).includes("2"));

  // Inbox renders held webhook cards (and NOT already-dispatched ones) with zero render set_value()
  const inboxView = createView("panel", {}, state);
  const approvedIds = [];
  const rejectedIds = [];
  inboxView.client.approveWebhookEvent = async (eid) => {
    approvedIds.push(eid);
    return { id: eid, status: "dispatched", terminal: "dev-box-01/t888" };
  };
  inboxView.client.rejectWebhookEvent = async (eid) => {
    rejectedIds.push(eid);
    return { id: eid, status: "rejected" };
  };

  const inboxTree = renderWithGuard(env, () =>
    inboxMod.renderInbox(inboxView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(inboxTree, "inbox-outside-webhooks"));
  assert.ok(findById(inboxTree, "inbox-wh-card-ev-held-1"));
  assert.ok(findById(inboxTree, "inbox-wh-card-ev-held-2"));
  assert.equal(findById(inboxTree, "inbox-wh-card-ev-dispatched"), null);
  assert.ok(collectText(inboxTree).join(" ").includes("OUTSIDE / HELD WEBHOOKS (2)"));

  findById(inboxTree, "inbox-wh-approve-ev-held-1")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(approvedIds, ["ev-held-1"]);
  assert.match(inboxView.inbox.askStatus, /dev-box-01\/t888/);

  findById(inboxTree, "inbox-wh-reject-ev-held-2")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(rejectedIds, ["ev-held-2"]);
});

test("60. Send paths log honest status/last_error, forward to_agent/project, and pass '--' before hc send args", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: null, layout: "ready" }],
    hcImpl: async (args) => {
      if (args?.[0] === "send" && args.includes("local/t-fail")) {
        return { code: 1, stdout: "", stderr: "terminal not found" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  // 60a. TeamClient.logMessage normalizes outbound endpoints to canonical and forwards status, last_error, to_agent, and project (never legacy delivered boolean)
  const postedPayloads = [];
  const directClient = new clientMod.TeamClient();
  directClient.state.identityStatus = "ready";
  directClient.state.identityContext = makeBaseIdentityCtx("dev-box-01");
  directClient.loadConfig = async () => ({});
  directClient.fetchJson = async (_url, _tok, req) => {
    postedPayloads.push(req.body);
    return { id: `m-${postedPayloads.length}`, ...req.body };
  };

  await directClient.logMessage({
    to_addr: "local/t-fail",
    to_agent: "coder",
    project: "herdr-app",
    body: "- item one",
    status: "failed",
    last_error: "terminal not found",
  });
  assert.equal(postedPayloads.length, 1);
  assert.equal(postedPayloads[0].from_addr, "human");
  assert.equal(postedPayloads[0].to_addr, "core:A-local/t-fail");
  assert.equal(postedPayloads[0].status, "failed");
  assert.equal(postedPayloads[0].last_error, "terminal not found");
  assert.equal(postedPayloads[0].to_agent, "coder");
  assert.equal(postedPayloads[0].project, "herdr-app");
  assert.equal(Object.prototype.hasOwnProperty.call(postedPayloads[0], "delivered"), false);

  // Legacy delivered: false fallback inside logMessage maps to status: "failed"
  await directClient.logMessage({
    to_addr: "local/t-legacy",
    body: "legacy fail",
    delivered: false,
    last_error: "legacy reason",
  });
  assert.equal(postedPayloads[1].to_addr, "core:A-local/t-legacy");
  assert.equal(postedPayloads[1].status, "failed");
  assert.equal(postedPayloads[1].last_error, "legacy reason");

  // 60b. sendRawToTargets passes '--' for '- item' bodies and logs honest failed status + last_error + metadata
  const view = createView("overlay", { role: "overlay", overlay: "ov-send-60" });
  const loggedRaw = [];
  view.client.logMessage = async (payload) => {
    loggedRaw.push(payload);
    return { id: `raw-${loggedRaw.length}`, ...payload };
  };
  panelsMod.sendRawToTargets(
    view,
    env.createCx(),
    [
      { address: "local/t-ok", displayName: "OK", agentSlug: "reviewer", project: "herdr-app", beadId: "bd-1", runId: "r-1" },
      { address: "local/t-fail", displayName: "Fail", agentSlug: "coder", project: "herdr-app", beadId: "bd-2", runId: "r-2" },
    ],
    "- item",
    { overlayId: "ov-send-60", alwaysClose: false },
  );
  await env.flushSpawns();
  assert.deepEqual(
    env.hcCalls.map((c) => c.args),
    [
      ["send", "--", "local/t-ok", "- item"],
      ["send", "--", "local/t-fail", "- item"],
    ],
  );
  assert.equal(loggedRaw.length, 2);
  assert.equal(loggedRaw[0].status, "delivered");
  assert.equal(loggedRaw[0].last_error, "");
  assert.equal(loggedRaw[0].to_agent, "reviewer");
  assert.equal(loggedRaw[0].project, "herdr-app");
  assert.equal(loggedRaw[1].status, "failed");
  assert.equal(loggedRaw[1].last_error, "terminal not found");
  assert.equal(loggedRaw[1].to_agent, "coder");
  assert.equal(loggedRaw[1].project, "herdr-app");

  // 60c. deliverQueuedMessage passes '--' for leading-dash body and acks canonical delivered_to
  const dashAcks = [];
  await helpersMod.deliverQueuedMessage(
    {
      state: { identityStatus: "ready", identityContext: makeBaseIdentityCtx("dev-box-01") },
      claimMessage: async (id) => ({ id, body: "- item", claim_token: "tok-dash" }),
      ackMessage: async (id, body) => {
        dashAcks.push(body);
        return { id, ...body };
      },
    },
    { id: "m-dash", to_addr: "core:A-local/t-dash", body: "- item" },
    "t-dash",
  );
  assert.deepEqual(env.hcCalls[2].args, ["send", "--", "t-dash", "- item"]);
  assert.equal(dashAcks[0].delivered_to, "core:A-local/t-dash");

  // 60d. Inbox submitPromptCustomReply passes '--' for '- item' and logs failed status + reason on hc error
  const envPrompt = resetHerdrTestEnv({
    terminals: [
      {
        address: "local/t-fail",
        state: "live",
        status: "blocked",
        labels: { "team.agent": "coder", "team.project": "herdr-app", "team.bead": "bd-9" },
        osc: { kind: "permission", msg: "Allow?", state: "blocked" },
      },
    ],
    hcImpl: async () => ({ code: 1, stdout: "", stderr: "blocked by shell" }),
  });
  const promptView = createView("panel", {}, makeBaseState({
    agentProfiles: [{ slug: "coder", display_name: "Coder", harness: "claude", model: "sonnet", role: "Worker" }],
    beads: [{ id: "bd-9", title: "Test", status: "in_progress", labels: ["project:herdr-app"] }],
  }));
  const promptLogs = [];
  promptView.client.logMessage = async (payload) => {
    promptLogs.push(payload);
    return { id: "p-1", ...payload };
  };
  promptView.inbox.promptReplyText = "- item";
  promptCardMod.submitPromptCustomReply(promptView, envPrompt.createCx(), {
    address: "local/t-fail",
    displayName: "Coder",
    agentSlug: "coder",
    project: "herdr-app",
    beadId: "bd-9",
    run: { id: "run-9" },
  });
  await envPrompt.flushSpawns();
  assert.deepEqual(envPrompt.hcCalls[0].args, ["send", "--force", "--", "local/t-fail", "- item"]);
  assert.equal(promptLogs.length, 1);
  assert.equal(promptLogs[0].status, "failed");
  assert.equal(promptLogs[0].last_error, "blocked by shell");
  assert.equal(promptLogs[0].to_agent, "coder");
  assert.equal(promptLogs[0].project, "herdr-app");
  assert.equal(promptView.inbox.promptError, "blocked by shell");

  // 60e. Add Team Agent reports Lead notification failure honestly (status: "failed", warning notify)
  const envAddFail = resetHerdrTestEnv({
    machines: [{ name: null, layout: "ready" }],
    props: {
      role: "overlay",
      overlayKind: "add-team-agent",
      overlay: "ov-add-fail",
      leadTarget: {
        address: "local/t500",
        displayName: "Lead",
        agentSlug: "michael",
        machine: "local",
        repo: "/tmp/repo",
        project: "herdr-app",
        run: { id: "run-lead-500" },
      },
      existingAgents: ["michael"],
    },
    hcImpl: async () => ({ code: 0, stdout: "", stderr: "" }),
  });
  const addFailState = makeBaseState({
    agentProfiles: [
      { slug: "michael", display_name: "Michael", harness: "claude", model: "opus", role: "Orchestrator" },
      { slug: "ilsa", display_name: "Ilsa", harness: "claude", model: "sonnet", role: "Implementer" },
    ],
  });
  const addFailView = createView("overlay", envAddFail.props, addFailState);
  const addFailLogs = [];
  addFailView.client.runTeamCli = async (args) => {
    if (args?.[0] === "spawn") {
      return { ok: true, data: { terminal: "local/t501", run: { id: "run-ilsa-501", terminal: "local/t501" } } };
    }
    return { ok: false, error: "lead terminal exited", data: null };
  };
  addFailView.client.logMessage = async (payload) => {
    addFailLogs.push(payload);
    return { id: "add-fail-1", ...payload };
  };
  const addFailTree = renderWithGuard(envAddFail, () =>
    panelsMod.renderOverlay(addFailView, envAddFail.createCx(), envAddFail.theme, addFailState),
  );
  findById(addFailTree, "ov-add-team-submit")._handlers.click({}, envAddFail.createCx());
  await envAddFail.flushSpawns();
  assert.equal(addFailLogs.length, 1);
  assert.equal(addFailLogs[0].to_addr, "local/t500");
  assert.equal(addFailLogs[0].to_agent, "michael");
  assert.equal(addFailLogs[0].project, "herdr-app");
  assert.equal(addFailLogs[0].status, "failed");
  assert.equal(addFailLogs[0].last_error, "lead terminal exited");
  assert.equal(envAddFail.notifyCalls.length, 1);
  assert.equal(envAddFail.notifyCalls[0].level, "warning");
  assert.match(envAddFail.notifyCalls[0].title, /Lead notification failed/);
});

test("61. Inbox Everyone feed paginates >40 messages and truncateMarkdownPreview bounds multi-KB scans", () => {
  const env = resetHerdrTestEnv();
  const largeBody = "```js\n" + "line of markdown text\n".repeat(400);
  const prev = uiMod.truncateMarkdownPreview(largeBody, 120, 4);
  assert.equal(prev.truncated, true);
  assert.ok(prev.text.length <= 130, `expected bounded preview, got ${prev.text.length}`);
  assert.ok(prev.text.endsWith("\n```"), "unclosed code fence in preview must be closed");

  const shortPrev = uiMod.truncateMarkdownPreview("one\ntwo", 120, 4);
  assert.equal(shortPrev.truncated, false);
  assert.equal(shortPrev.text, "one\ntwo");

  const crlfPrev = uiMod.truncateMarkdownPreview("a\r\nb\r\nc\r\nd\r\ne", 10, 4);
  assert.equal(crlfPrev.truncated, true);
  assert.equal(crlfPrev.text, "a\nb\nc\nd\n...");

  const messages = [];
  for (let i = 0; i < 65; i += 1) {
    messages.push({
      id: `msg-page-${i}`,
      from_addr: "human",
      to_addr: "core:B-remote/t10",
      from_agent: "human",
      to_agent: "coder",
      kind: "request",
      status: "delivered",
      body: `Body #${i} ` + "x".repeat(300),
      created_at: `2026-12-04T06:${String(59 - (i % 60)).padStart(2, "0")}:00Z`,
    });
  }
  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    messages,
  });
  const view = createView("panel", {}, state);
  const tree1 = renderWithGuard(env, () =>
    inboxMod.renderInbox(view, env.createCx(), env.theme, state),
  );
  assert.ok(findById(tree1, "inbox-msg-msg-page-0"));
  assert.ok(findById(tree1, "inbox-msg-msg-page-19"));
  assert.equal(findById(tree1, "inbox-msg-msg-page-20"), null, "initial feed caps at 20 latest cards");
  const showMore = findById(tree1, "inbox-feed-show-more");
  assert.ok(showMore, "expected Show +20 more pager button");

  showMore._handlers.click({}, env.createCx());
  const tree2 = renderWithGuard(env, () =>
    inboxMod.renderInbox(view, env.createCx(), env.theme, state),
  );
  assert.ok(findById(tree2, "inbox-msg-msg-page-39"), "clicking Show more reveals next page of messages");
  assert.equal(findById(tree2, "inbox-msg-msg-page-40"), null, "second page caps at 40 latest cards");
  const resetBtn = findById(tree2, "inbox-feed-reset-limit");
  assert.ok(resetBtn, "expected Latest 20 reset button after expanding");
  resetBtn._handlers.click({}, env.createCx());
  const tree3 = renderWithGuard(env, () =>
    inboxMod.renderInbox(view, env.createCx(), env.theme, state),
  );
  assert.equal(findById(tree3, "inbox-msg-msg-page-20"), null);
});
