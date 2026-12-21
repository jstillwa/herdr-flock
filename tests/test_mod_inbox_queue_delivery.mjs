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

test("19. maybeDrainLocalQueue drains FIFO 1 per idle/done local terminal, skips working, marks exited failed, and ignores remote/legacy", async () => {
  const env = resetHerdrTestEnv({
    terminals: [
      { address: "local/t5", state: "live", status: "idle" },
      { address: "t6", state: "live", status: "done" },
      { address: "local/t7", state: "live", status: "working" },
      { address: "local/t405", state: "finished", status: "idle" },
      { address: "dev-box-01/t189", state: "live", status: "idle" },
    ],
  });

  const sbView = createView("sidebar", {}, {
    hubOnline: true,
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    runs: [
      { id: "run-remote", machine: "core:B-remote", terminal: "core:B-remote/t188", status: "running" },
    ],
    messages: [
      // 1. Older + newer queued messages for idle core:A-local/t5 -> only older delivers on this tick
      {
        id: "m-t5-old",
        to_addr: "core:A-local/t5",
        body: "First local t5",
        status: "queued",
        attempts: 0,
        created_at: "2026-04-02T10:00:00Z",
      },
      {
        id: "m-t5-new",
        to_addr: "core:A-local/t5",
        body: "Second local t5",
        status: "queued",
        attempts: 0,
        created_at: "2026-04-02T10:01:00Z",
      },
      // 2. Done local t6 -> delivers
      {
        id: "m-t6-done",
        to_addr: "core:A-local/t6",
        body: "Local done t6",
        status: "queued",
        attempts: 1,
        created_at: "2026-04-02T10:02:00Z",
      },
      // 3. Working local t7 -> skipped (remains queued)
      {
        id: "m-t7-work",
        to_addr: "core:A-local/t7",
        body: "Working t7",
        status: "queued",
        attempts: 0,
        created_at: "2026-04-02T10:03:00Z",
      },
      // 4. Missing core:A-local/t404 & finished core:A-local/t405 -> marked failed
      {
        id: "m-t404-missing",
        to_addr: "core:A-local/t404",
        body: "Gone local",
        status: "queued",
        attempts: 0,
        created_at: "2026-04-02T10:04:00Z",
      },
      {
        id: "m-t405-finished",
        to_addr: "core:A-local/t405",
        body: "Finished local",
        status: "queued",
        attempts: 0,
        created_at: "2026-04-02T10:05:00Z",
      },
      // 5. Remote core:B-remote/t188 & core:B-remote/t189 -> NEVER touched
      {
        id: "m-remote-qual",
        to_addr: "core:B-remote/t188",
        body: "Remote qualified",
        status: "queued",
        attempts: 0,
        created_at: "2026-04-02T10:00:30Z",
      },
      {
        id: "m-remote-bare",
        to_addr: "core:B-remote/t189",
        body: "Remote bare",
        status: "queued",
        attempts: 0,
        created_at: "2026-04-02T10:00:40Z",
      },
      // 6. Legacy non-canonical local/t5 & bare t5 & third core -> NEVER drained as this Desktop
      {
        id: "m-legacy-local",
        to_addr: "local/t5",
        body: "Legacy local/t5",
        status: "queued",
        attempts: 0,
        created_at: "2026-04-02T09:58:00Z",
      },
      {
        id: "m-legacy-bare",
        to_addr: "t5",
        body: "Legacy bare t5",
        status: "queued",
        attempts: 0,
        created_at: "2026-04-02T09:58:30Z",
      },
      {
        id: "m-third-core-t5",
        from_addr: "core:B-remote/t18j",
        to_addr: "core:C-third/t5",
        body: "Third core message to t5",
        status: "queued",
        attempts: 0,
        created_at: "2026-04-02T09:59:00Z",
      },
    ],
  });
  sbView.client.identityLoadedAt = Date.now();

  const claimCalls = [];
  const ackCalls = [];
  sbView.client.claimMessage = async (id, body, opts = {}) => {
    claimCalls.push({ id, body, hasSleep: typeof opts.sleep === "function" });
    const msg = (sbView.client.state.messages || []).find((x) => x.id === id);
    return {
      ...msg,
      status: "delivering",
      delivery_owner: body?.owner || "desktop",
      claim_token: `tok-${id}`,
      attempts: (Number(msg?.attempts) || 0) + 1,
    };
  };
  sbView.client.ackMessage = async (id, body, opts = {}) => {
    ackCalls.push({ id, body, hasSleep: typeof opts.sleep === "function" });
    return { id, ...body };
  };

  sbView.maybeDrainLocalQueue(env.createCx());
  await env.flushSpawns();

  // Only t5 (first FIFO) and t6 delivered via hc send (with local/ prefix stripped)
  assert.deepEqual(
    env.hcCalls.map((c) => c.args),
    [
      ["send", "--", "t5", "First local t5"],
      ["send", "--", "t6", "Local done t6"],
    ],
  );

  const claimsById = Object.fromEntries(claimCalls.map((c) => [c.id, c.body]));
  assert.equal(claimsById["m-t5-old"]?.owner, "desktop");
  assert.equal(claimsById["m-t5-old"]?.require_fifo, true);
  assert.equal(claimsById["m-t6-done"]?.owner, "desktop");

  const acksById = Object.fromEntries(ackCalls.map((u) => [u.id, u.body]));
  assert.equal(acksById["m-t5-old"]?.status, "delivered");
  assert.equal(acksById["m-t5-old"]?.claim_token, "tok-m-t5-old");
  assert.equal(acksById["m-t5-old"]?.delivered_to, "core:A-local/t5");

  assert.equal(acksById["m-t6-done"]?.status, "delivered");
  assert.equal(acksById["m-t6-done"]?.claim_token, "tok-m-t6-done");
  assert.equal(acksById["m-t6-done"]?.delivered_to, "core:A-local/t6");

  assert.equal(acksById["m-t404-missing"]?.status, "failed");
  assert.equal(acksById["m-t404-missing"]?.last_error, "target terminal exited");
  assert.equal(acksById["m-t405-finished"]?.status, "failed");
  assert.equal(acksById["m-t405-finished"]?.last_error, "target terminal exited");

  // FIFO second message for t5, working t7, legacy local/bare, and all remote messages untouched
  assert.equal(acksById["m-t5-new"], undefined);
  assert.equal(acksById["m-t7-work"], undefined);
  assert.equal(acksById["m-remote-qual"], undefined);
  assert.equal(acksById["m-remote-bare"], undefined);
  assert.equal(acksById["m-legacy-local"], undefined);
  assert.equal(acksById["m-legacy-bare"], undefined);
  assert.equal(acksById["m-third-core-t5"], undefined);
  assert.equal(sbView.drainingLocalQueue, false);
});

test("49. Room queued strip delivers locally via hc send, acks canonical delivered_to, and forwards { sleep }", async () => {
  const env = resetHerdrTestEnv({
    terminals: [
      {
        address: "local/t20",
        name: "coder-local",
        state: "live",
        status: "working",
        labels: { "team.agent": "coder" },
      },
    ],
    focused: { agent: "local/t20" },
  });

  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    agentProfiles: [{ slug: "coder", display_name: "Local Coder", role: "Worker" }],
    messages: [
      {
        id: "m-local-addr",
        from_addr: "human",
        to_addr: "core:A-local/t20",
        kind: "request",
        status: "queued",
        attempts: 0,
        body: "Local queued via canonical addr",
        created_at: "2026-04-16T10:01:00Z",
      },
      {
        id: "m-local-name",
        from_addr: "human",
        to_addr: "coder-local",
        kind: "request",
        status: "queued",
        attempts: 2,
        body: "Legacy same-name message ignored",
        created_at: "2026-04-16T10:02:00Z",
      },
    ],
  });

  const roomView = createView("room-composer", {}, state);
  const claimCalls = [];
  const ackCalls = [];
  const remoteDeliverCalls = [];
  roomView.client.claimMessage = async (id, body, opts = {}) => {
    claimCalls.push({ id, body, hasSleep: typeof opts.sleep === "function" });
    const msg = (state.messages || []).find((x) => x.id === id);
    return {
      ...msg,
      status: "delivering",
      claim_token: `tok-${id}`,
      attempts: (Number(msg?.attempts) || 0) + 1,
    };
  };
  roomView.client.ackMessage = async (id, body, opts = {}) => {
    ackCalls.push({ id, body, hasSleep: typeof opts.sleep === "function" });
    return { id, ...body };
  };
  roomView.client.deliverMessageNow = async (id, opts = {}) => {
    remoteDeliverCalls.push({ id, hasSleep: typeof opts.sleep === "function" });
    return { id, status: "delivered" };
  };

  const tree = renderWithGuard(env, () =>
    roomMod.renderRoomComposer(roomView, env.createCx(), env.theme, state),
  );
  // Same-name non-canonical message is NOT displayed in queued strip
  assert.equal(findById(tree, "rm-queued-deliver-m-local-name"), null);
  const deliverAddrBtn = findById(tree, "rm-queued-deliver-m-local-addr");
  assert.ok(deliverAddrBtn?._handlers?.click, "expected Deliver now button for core:A-local/t20 queued message");

  deliverAddrBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();

  assert.deepEqual(
    env.hcCalls.map((c) => c.args),
    [["send", "--", "t20", "Local queued via canonical addr"]],
  );
  assert.equal(remoteDeliverCalls.length, 0);
  assert.equal(claimCalls.length, 1);
  assert.equal(claimCalls[0].id, "m-local-addr");
  assert.equal(claimCalls[0].hasSleep, true);
  assert.equal(ackCalls.length, 1);
  assert.equal(ackCalls[0].id, "m-local-addr");
  assert.equal(ackCalls[0].body.status, "delivered");
  assert.equal(ackCalls[0].body.claim_token, "tok-m-local-addr");
  assert.equal(ackCalls[0].body.delivered_to, "core:A-local/t20");
  assert.equal(ackCalls[0].hasSleep, true);
  assert.match(roomView.composerStatus, /Delivered queued message to Local Coder/);
  assert.equal(roomView.composerError, "");
  assert.equal(roomView.composerQueueBusyId, "");

  // Error on hc send surfaces composerError and releases claim back to queued (never delivered)
  const origHc = env.hcImpl;
  env.hcImpl = async () => ({ code: 1, stdout: "", stderr: "local terminal busy" });
  deliverAddrBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  env.hcImpl = origHc;
  assert.equal(ackCalls.length, 2);
  assert.equal(ackCalls[1].id, "m-local-addr");
  assert.equal(ackCalls[1].body.status, "queued");
  assert.equal(ackCalls[1].body.last_error, "local terminal busy");
  assert.equal(roomView.composerError, "local terminal busy");
  assert.equal(roomView.composerQueueBusyId, "");
});

test("56. Desktop claim-before-send retries only ack on failure, skips send on 409 claim conflict, and disables cancel while delivering", async () => {
  const env = resetHerdrTestEnv({
    terminals: [
      { address: "local/t5", state: "live", status: "idle", labels: { "team.agent": "coder" } },
      { address: "local/t6", state: "live", status: "idle", labels: { "team.agent": "reviewer" } },
    ],
  });

  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const sbView = createView("sidebar", {}, {
    hubOnline: true,
    identityStatus: "ready",
    identityContext: idCtx,
    messages: [
      {
        id: "m-ack-fail",
        from_addr: "human",
        to_addr: "core:A-local/t5",
        body: "Deliver once even if ack fails",
        status: "queued",
        attempts: 0,
        created_at: "2026-04-02T10:00:00Z",
      },
      {
        id: "m-claimed-elsewhere",
        from_addr: "human",
        to_addr: "core:A-local/t6",
        body: "Claimed by hub",
        status: "queued",
        attempts: 0,
        created_at: "2026-04-02T10:00:05Z",
      },
    ],
  });
  sbView.client.identityLoadedAt = Date.now();

  let ackAttempts = 0;
  let allowAckSuccess = false;
  sbView.client.claimMessage = async (id) => {
    if (id === "m-claimed-elsewhere") {
      const err = new Error("message_already_delivering");
      err.status = 409;
      throw err;
    }
    return { id, body: "Deliver once even if ack fails", status: "delivering", claim_token: "tok-1", attempts: 1 };
  };
  sbView.client.ackMessage = async (id, body) => {
    ackAttempts += 1;
    if (!allowAckSuccess) {
      throw new Error("transient network error");
    }
    return { id, ...body };
  };

  // Tick 1: m-ack-fail sends once, ack fails 3 immediate retries and is queued in _pendingMessageAcks;
  // m-claimed-elsewhere gets 409 on claim and NEVER calls hc send!
  sbView.maybeDrainLocalQueue(env.createCx());
  await env.flushSpawns();

  assert.deepEqual(
    env.hcCalls.map((c) => c.args),
    [["send", "--", "t5", "Deliver once even if ack fails"]],
  );
  assert.equal(ackAttempts, 3);
  assert.equal(sbView.client._pendingMessageAcks.size, 1);

  // Tick 2 (even with msg still visible in stale snapshot as queued, and ack now healthy):
  // flushes pending ack ONLY via ackMessage, NEVER calls hc send again!
  sbView.lastLocalDrainAt = 0;
  allowAckSuccess = true;
  sbView.maybeDrainLocalQueue(env.createCx());
  await env.flushSpawns();

  assert.equal(env.hcCalls.length, 1);
  assert.equal(ackAttempts, 4);
  assert.equal(sbView.client._pendingMessageAcks.size, 0);

  // UI renders delivering status and disables Cancel & Deliver now while status === "delivering"
  const deliveringState = makeBaseState({
    identityStatus: "ready",
    identityContext: idCtx,
    messages: [
      {
        id: "m-in-flight",
        from_addr: "human",
        to_addr: "core:A-local/t5",
        kind: "request",
        status: "delivering",
        body: "Currently sending",
        created_at: "2026-04-02T10:00:00Z",
      },
    ],
  });
  const roomView = createView("room-composer", {}, deliveringState);
  roomView.focusedCtx = () => ({ address: "local/t5", machine: "local", displayName: "Coder", term: { address: "local/t5", name: "coder" } });
  const rmTree = renderWithGuard(env, () =>
    roomMod.renderRoomComposer(roomView, env.createCx(), env.theme, deliveringState),
  );
  const rmDeliver = findById(rmTree, "rm-queued-deliver-m-in-flight");
  const rmCancel = findById(rmTree, "rm-queued-cancel-m-in-flight");
  assert.ok(rmDeliver && rmCancel);
  assert.ok(collectText(rmDeliver).join(" ").includes("Delivering..."));
  let deleteCalled = false;
  roomView.client.deleteMessage = async () => {
    deleteCalled = true;
    return { deleted: true };
  };
  rmCancel._handlers.click?.({}, env.createCx());
  await env.flushSpawns();
  assert.equal(deleteCalled, false);

  const inboxView = createView("panel", {}, deliveringState);
  const inboxTree = renderWithGuard(env, () =>
    inboxMod.renderInbox(inboxView, env.createCx(), env.theme, deliveringState),
  );
  const ibDeliver = findById(inboxTree, "inbox-msg-deliver-m-in-flight");
  const ibCancel = findById(inboxTree, "inbox-cancel-m-in-flight");
  assert.ok(ibDeliver && ibCancel);
  assert.ok(collectText(ibDeliver).join(" ").includes("Delivering..."));
  inboxView.client.deleteMessage = async () => {
    deleteCalled = true;
    return { deleted: true };
  };
  ibCancel._handlers.click?.({}, env.createCx());
  await env.flushSpawns();
  assert.equal(deleteCalled, false);
});

test("87. Stalled agent badge in Sidebar & Room drawer and Inbox queued-messages card with Interrupt & deliver, Switch model, and Dismiss", async () => {
  const hcCalls = [];
  const fetchCalls = [];
  const env = resetHerdrTestEnv({
    terminals: [
      {
        address: "dev-box-01/t1dg",
        state: "live",
        status: "working",
        turn: 4,
        labels: { "team.agent": "mdbin-lead", "team.run": "run-stalled-1", "team.lead": "1" },
      },
      {
        address: "dev-box-01/t2ok",
        state: "live",
        status: "working",
        turn: 2,
        labels: { "team.agent": "coder", "team.run": "run-healthy-2" },
      },
    ],
    agents: [
      { address: "dev-box-01/t1dg", status: "working", space_name: "MDBin Lead", focused: true },
      { address: "dev-box-01/t2ok", status: "working", space_name: "Coder" },
    ],
    focused: { agent: "dev-box-01/t1dg", terminal: "dev-box-01/t1dg" },
    hcImpl: async (args) => {
      hcCalls.push(args);
      return { code: 0, stdout: JSON.stringify({ ok: true }), stderr: "" };
    },
  });

  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: idCtx,
    agentProfiles: [
      {
        slug: "mdbin-lead",
        display_name: "MDBin Lead",
        harness: "pi",
        model: "gemini-4-neon",
        role: "Orchestrator",
        markdown: "---\nslug: mdbin-lead\nname: MDBin Lead\nharness: pi\nmodel: gemini-4-neon\nrole: Orchestrator\n---\n",
      },
      {
        slug: "coder",
        display_name: "Coder",
        harness: "claude",
        model: "sonnet",
        role: "Implementer",
      },
    ],
    runs: [
      {
        id: "run-stalled-1",
        bead_id: "",
        agent: "mdbin-lead",
        machine: "core:B-remote",
        terminal: "core:B-remote/t1dg",
        lead_addr: "human",
        status: "running",
        stall_reason: "provider_error",
        stall_detail: "Retry failed after 15 attempts: Request timed out",
        stall_since: "2026-12-03T10:05:00Z",
        stall_dismissed: false,
        started_at: "2026-12-03T10:00:00Z",
      },
      {
        id: "run-healthy-2",
        bead_id: "bd-ok",
        agent: "coder",
        machine: "core:B-remote",
        terminal: "core:B-remote/t2ok",
        lead_addr: "core:B-remote/t1dg",
        status: "running",
        stall_reason: "",
        stall_detail: "",
        started_at: "2026-12-03T10:01:00Z",
      },
    ],
    messages: [
      {
        id: "m-wait-1",
        from_addr: "core:B-remote/t2ok",
        to_addr: "core:B-remote/t1dg",
        from_agent: "coder",
        to_agent: "mdbin-lead",
        kind: "report",
        mode: "send",
        status: "queued",
        body: "First report waiting",
        created_at: "2026-12-03T10:06:00Z",
      },
      {
        id: "m-wait-2",
        from_addr: "core:B-remote/t3",
        to_addr: "core:B-remote/t1dg",
        from_agent: "reviewer",
        to_agent: "mdbin-lead",
        kind: "report",
        mode: "send",
        status: "queued",
        body: "Second report waiting",
        created_at: "2026-12-03T10:07:00Z",
      },
    ],
  });

  // 1. Sidebar card renders 'Stalled: model API errors' only on stalled agent
  const sbView = createView("sidebar", {}, state);
  const sbTree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  const stalledCard = findById(sbTree, "team-agent-card-dev-box-01/t1dg");
  const healthyCard = findById(sbTree, "team-agent-card-dev-box-01/t2ok");
  assert.ok(stalledCard);
  assert.ok(healthyCard);
  assert.ok(collectText(findById(stalledCard, "team-agent-stall-dev-box-01/t1dg")).join("").includes("Stalled: model API errors"));
  assert.equal(findById(healthyCard, "team-agent-stall-dev-box-01/t2ok"), null);

  // 2. Room drawer renders 'Stalled: model API errors' on both Bead and Agent tabs
  const drView = createView("room-drawer", {}, state);
  env.sharedMap.set("team.drawerTab", "bead");
  const drBeadTree = renderWithGuard(env, () => roomMod.renderRoomDrawer(drView, env.createCx(), env.theme, state));
  assert.equal(collectText(findById(drBeadTree, "room-drawer-stall-badge")).join(""), "Stalled: model API errors");
  assert.ok(collectText(findById(drBeadTree, "room-drawer-stall-detail")).join("").includes("Request timed out"));
  env.sharedMap.set("team.drawerTab", "agent");
  const drAgentTree = renderWithGuard(env, () => roomMod.renderRoomDrawer(drView, env.createCx(), env.theme, state));
  assert.equal(collectText(findById(drAgentTree, "room-drawer-stall-badge")).join(""), "Stalled: model API errors");

  // 3. Inbox Attention Queue shows 'Stalled: model API errors' + '2 messages waiting' + 3 actions
  const panelView = createView("panel", {}, state);
  panelView.client.fetchJson = async (url, _tok, reqOpts = {}) => {
    fetchCalls.push({ url, method: reqOpts.method || "GET", body: reqOpts.body });
    return { ok: true };
  };
  panelView.client.loadConfig = async () => {};
  panelView.client.runTeamCli = async () => ({ ok: true, data: { models: [{ id: "sonnet", label: "sonnet" }] } });

  const ibTree = renderWithGuard(env, () => inboxMod.renderInbox(panelView, env.createCx(), env.theme, state));
  const stalledInboxCard = findById(ibTree, "inbox-stalled-queue-run-stalled-1");
  assert.ok(stalledInboxCard);
  const cardText = collectText(stalledInboxCard).join("\n");
  assert.ok(cardText.includes("Stalled: model API errors"));
  assert.ok(cardText.includes("2 messages waiting"));

  const intBtn = findById(stalledInboxCard, "inbox-stalled-interrupt-run-stalled-1");
  const switchBtn = findById(stalledInboxCard, "inbox-stalled-switch-model-run-stalled-1");
  const dismissBtn = findById(stalledInboxCard, "inbox-stalled-dismiss-run-stalled-1");
  const getTip = (el) => el?._calls?.find(([m]) => m === "tooltip")?.[1]?.[0] || "";
  assert.ok(intBtn && getTip(intBtn));
  assert.ok(switchBtn && getTip(switchBtn));
  assert.ok(dismissBtn && getTip(dismissBtn));

  // 4. Interrupt & deliver calls hc interrupt and triggers POST /messages/deliver
  intBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(hcCalls, [["interrupt", "--json", "dev-box-01/t1dg"]]);
  assert.ok(fetchCalls.some((c) => c.method === "POST" && c.url.endsWith("/messages/deliver")));
  assert.ok(panelView.inbox.askStatus.includes("Sent interrupt"));

  // 5. Switch model navigates to Agents Studio and opens the existing agent model picker
  switchBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(env.sharedMap.get("team.view"), "agents");
  assert.equal(env.sharedMap.get("team.studioSelectAgent"), "mdbin-lead");
  assert.equal(panelView.agentEd.pendingOpenModelPicker, true);
  // Rendering Agents Studio triggers scheduleAgentLoad -> onLoaded opens modelPicker
  renderWithGuard(env, () => studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state));
  await env.flushSpawns();
  assert.equal(panelView.agentEd.modelPicker.modelMenuOpen, true);

  // 6. Dismiss hides the item and sends PATCH /runs/run-stalled-1 { stall_dismissed: true }
  env.sharedMap.set("team.view", "inbox");
  const ibTree2 = renderWithGuard(env, () => inboxMod.renderInbox(panelView, env.createCx(), env.theme, state));
  const dismissBtn2 = findById(ibTree2, "inbox-stalled-dismiss-run-stalled-1");
  dismissBtn2._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.ok(fetchCalls.some((c) => c.method === "PATCH" && c.url.endsWith("/runs/run-stalled-1") && c.body?.stall_dismissed === true));
  const ibTreeAfter = renderWithGuard(env, () => inboxMod.renderInbox(panelView, env.createCx(), env.theme, state));
  assert.equal(findById(ibTreeAfter, "inbox-stalled-queue-run-stalled-1"), null);
});

test("90. herdr-rfb: bounced failed messages stay out of operator Inbox failed list while unbounced recipient-exited messages label 'undeliverable: recipient exited'", () => {
  const env = resetHerdrTestEnv({
    terminals: [
      { address: "t1", name: "lead", state: "live", status: "idle", labels: { "team.agent": "planner", "team.project": "alpha" } },
    ],
  });
  const state = makeBaseState({
    hasSynced: true,
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    beads: [
      { id: "b-bounce", title: "Bounced msg bead", status: "in_progress", labels: ["project:alpha"] },
      { id: "b-undeliv", title: "Undeliverable msg bead", status: "in_progress", labels: ["project:alpha"] },
    ],
    messages: [
      {
        id: "m-bounced",
        from_addr: "core:A-local/t1",
        to_addr: "core:A-local/t9",
        from_agent: "planner",
        to_agent: "coder",
        project: "alpha",
        bead_id: "b-bounce",
        kind: "request",
        mode: "send",
        status: "failed",
        last_error: "target terminal exited",
        bounced_to: "core:A-local/t1",
        body: "Please inspect logs",
        created_at: "2026-12-01T00:01:00Z",
      },
      {
        id: "m-bounce-report",
        from_addr: "watchdog",
        to_addr: "core:A-local/t1",
        from_agent: "watchdog",
        to_agent: "planner",
        project: "alpha",
        bead_id: "b-bounce",
        kind: "report",
        mode: "send",
        status: "delivered",
        body: "[kind=report: terminal, do not reply with ack] Delivery failed: coder (core:A-local/t9) exited before your message was delivered. Original (truncated): Please inspect logs",
        created_at: "2026-12-01T00:01:05Z",
      },
      {
        id: "m-human-exited",
        from_addr: "human",
        to_addr: "core:A-local/t9",
        from_agent: "human",
        to_agent: "coder",
        project: "alpha",
        bead_id: "b-undeliv",
        kind: "request",
        mode: "send",
        status: "failed",
        last_error: "target terminal exited",
        bounced_to: "",
        body: "Human ping to exited worker",
        created_at: "2026-12-01T00:02:00Z",
      },
      {
        id: "m-sender-gone",
        from_addr: "core:A-local/t8",
        to_addr: "core:A-local/t9",
        from_agent: "reviewer",
        to_agent: "coder",
        project: "alpha",
        bead_id: "b-undeliv",
        kind: "request",
        mode: "send",
        status: "failed",
        last_error: "undeliverable: recipient exited",
        bounced_to: "",
        body: "Review ping when both gone",
        created_at: "2026-12-01T00:03:00Z",
      },
    ],
  });

  // Bounced message is excluded everywhere; default Needs Human keeps human-party failure, Fleet keeps agent-to-agent failure
  const humanItems = helpersMod.collectAttentionItems(state, env.agents, env.terminals);
  assert.deepEqual(
    humanItems.map((it) => it.id),
    ["failed_message:m-human-exited"],
  );
  const allItems = helpersMod.collectAttentionItems(state, env.agents, env.terminals, { includeFleet: true });
  assert.deepEqual(
    allItems.map((it) => it.id),
    ["failed_message:m-human-exited", "failed_message:m-sender-gone"],
  );
  assert.equal(helpersMod.computeCounts(state, env.agents, env.terminals, allItems).askMe, 1);

  // Inbox Needs Human pane excludes m-bounced and agent-to-agent m-sender-gone, showing m-human-exited clearly
  const ibView = createView("panel", {}, state);
  const ibTree = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  assert.equal(findById(ibTree, "inbox-failed-msg-m-bounced"), null);
  assert.equal(findById(ibTree, "inbox-failed-msg-m-sender-gone"), null);

  const humanCard = findById(ibTree, "inbox-failed-msg-m-human-exited");
  assert.ok(humanCard);
  assert.ok(collectText(humanCard).join(" ").includes("undeliverable: recipient exited"));

  // Opt-in Fleet filter displays unbounced agent-to-agent failure clearly while still excluding bounced
  findById(ibTree, "inbox-queue-filter-fleet")._handlers.click({}, env.createCx());
  const ibFleetTree = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  assert.equal(findById(ibFleetTree, "inbox-failed-msg-m-bounced"), null);
  const goneCard = findById(ibFleetTree, "inbox-failed-msg-m-sender-gone");
  assert.ok(goneCard);
  assert.ok(collectText(goneCard).join(" ").includes("undeliverable: recipient exited"));

  // Everyone feed still displays the original bounced message with bounced-to context and the bounce report
  const everyoneBounced = findById(ibTree, "inbox-msg-m-bounced");
  assert.ok(everyoneBounced);
  assert.ok(collectText(everyoneBounced).join(" ").includes("bounced to"));
  assert.ok(findById(ibTree, "inbox-msg-m-bounce-report"));
});

test("91. herdr-e6s.4: aligned JS queue respects backoff/max-attempts, classifies dead/busy/error acks, and times out hung hc send", async () => {
  const env = resetHerdrTestEnv({
    terminals: [
      { address: "local/t5", state: "live", status: "idle" },
      { address: "local/t6", state: "live", status: "idle" },
    ],
  });
  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const futureRetry = new Date(Date.now() + 60000).toISOString();
  const sbView = createView("sidebar", {}, {
    hubOnline: true,
    identityStatus: "ready",
    identityContext: idCtx,
    messages: [
      {
        id: "m-backoff",
        to_addr: "core:A-local/t5",
        body: "Still in backoff",
        status: "queued",
        attempts: 1,
        next_retry_at: futureRetry,
        created_at: "2026-04-02T10:00:00Z",
      },
      {
        id: "m-exhausted",
        to_addr: "core:A-local/t6",
        body: "Too many attempts",
        status: "queued",
        attempts: 12,
        last_error: "prior timeout",
        created_at: "2026-04-02T10:01:00Z",
      },
    ],
  });
  sbView.client.identityLoadedAt = Date.now();

  const drainClaims = [];
  const drainAcks = [];
  sbView.client.claimMessage = async (id, body) => {
    drainClaims.push({ id, body });
    return { id, body: "Too many attempts", status: "delivering", claim_token: `tok-${id}`, attempts: 13 };
  };
  sbView.client.ackMessage = async (id, body) => {
    drainAcks.push({ id, body });
    return { id, ...body };
  };

  sbView.maybeDrainLocalQueue(env.createCx());
  await env.flushSpawns();

  // m-backoff is deferred (never claimed/sent); m-exhausted fails via FIFO claim + failed ack
  assert.equal(env.hcCalls.length, 0);
  assert.deepEqual(drainClaims.map((c) => c.id), ["m-exhausted"]);
  assert.equal(drainClaims[0].body.require_fifo, true);
  assert.equal(drainAcks.length, 1);
  assert.equal(drainAcks[0].id, "m-exhausted");
  assert.equal(drainAcks[0].body.status, "failed");
  assert.equal(drainAcks[0].body.last_error, "prior timeout");
  assert.equal(drainAcks[0].body.consume_attempt, true);

  // deliverQueuedMessage classifies dead, busy, and transient errors with canonical ack rules
  const ackPayloads = [];
  const fakeClient = {
    state: { identityStatus: "ready", identityContext: idCtx },
    claimMessage: async (id) => ({ id, body: "hello", claim_token: `tok-${id}`, attempts: 2 }),
    ackMessage: async (id, body) => {
      ackPayloads.push({ id, body });
      return { id, ...body };
    },
  };

  env.hcImpl = async () => ({ code: 1, stdout: "", stderr: JSON.stringify({ error: { kind: "not_found", message: "t5 gone" } }) });
  await assert.rejects(() =>
    helpersMod.deliverQueuedMessage(fakeClient, { id: "m-dead", to_addr: "core:A-local/t5", body: "hello" }, "t5"),
  );
  assert.equal(ackPayloads[0].body.status, "failed");
  assert.equal(ackPayloads[0].body.consume_attempt, true);
  assert.equal(ackPayloads[0].body.next_retry_at, null);

  env.hcImpl = async () => ({ code: 1, stdout: "", stderr: "status_mismatch: t5 is working" });
  await assert.rejects(() =>
    helpersMod.deliverQueuedMessage(fakeClient, { id: "m-busy", to_addr: "core:A-local/t5", body: "hello" }, "t5"),
  );
  assert.equal(ackPayloads[1].body.status, "queued");
  assert.equal(ackPayloads[1].body.consume_attempt, false);
  assert.equal(ackPayloads[1].body.next_retry_at, null);

  env.hcImpl = async () => ({ code: 1, stdout: "", stderr: "socket connection refused" });
  await assert.rejects(() =>
    helpersMod.deliverQueuedMessage(fakeClient, { id: "m-err", to_addr: "core:A-local/t5", body: "hello" }, "t5"),
  );
  assert.equal(ackPayloads[2].body.status, "queued");
  assert.equal(ackPayloads[2].body.consume_attempt, true);
  assert.ok(ackPayloads[2].body.next_retry_at);

  // Hung hc send rejects via withTimeout using cx.sleep instead of hanging forever
  env.hcImpl = () => new Promise(() => {});
  const cx = env.createCx();
  await assert.rejects(
    () =>
      helpersMod.deliverQueuedMessage(
        fakeClient,
        { id: "m-hang", to_addr: "core:A-local/t5", body: "hello" },
        "t5",
        { sleep: (ms) => cx.sleep(ms), sendTimeoutMs: 25 },
      ),
    /timed out/i,
  );
  assert.equal(ackPayloads[3].body.status, "queued");
  assert.equal(ackPayloads[3].body.consume_attempt, true);
});

test("92. C-185: deliverQueuedMessage and failQueuedMessage release retargeted claims without sending or failing stale terminal", async () => {
  const env = resetHerdrTestEnv({
    terminals: [
      { address: "local/tA", state: "live", status: "idle" },
      { address: "local/tB", state: "live", status: "idle" },
    ],
  });
  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const claimCalls = [];
  const ackCalls = [];
  const fakeClient = {
    state: { identityStatus: "ready", identityContext: idCtx },
    claimMessage: async (id, body) => {
      claimCalls.push({ id, body });
      return {
        id,
        to_addr: "core:A-local/tB",
        body: "for retargeted recipient",
        status: "delivering",
        claim_token: `tok-${id}`,
        attempts: 1,
      };
    },
    ackMessage: async (id, body) => {
      ackCalls.push({ id, body });
      return { id, ...body };
    },
  };

  const deliverRes = await helpersMod.deliverQueuedMessage(
    fakeClient,
    { id: "m-ret-deliv", to_addr: "core:A-local/tA", body: "stale snapshot" },
    "tA",
    { requireFifo: true, targetAliases: ["core:A-local/tA"], identityContext: idCtx, canonicalKey: "core:A-local/tA" },
  );
  assert.deepEqual(deliverRes, { delivered: false, skipped: true, retargeted: true, local: true });
  assert.equal(env.hcCalls.length, 0);
  assert.deepEqual(claimCalls[0].body.expected_to_addrs, ["core:A-local/tA"]);
  assert.equal(ackCalls[0].id, "m-ret-deliv");
  assert.equal(ackCalls[0].body.status, "queued");
  assert.equal(ackCalls[0].body.claim_token, "tok-m-ret-deliv");
  assert.equal(ackCalls[0].body.consume_attempt, false);
  assert.equal(ackCalls[0].body.next_retry_at, null);

  const failRes = await helpersMod.failQueuedMessage(
    fakeClient,
    { id: "m-ret-fail", to_addr: "core:A-local/tA", body: "stale snapshot" },
    ["core:A-local/tA"],
    "target terminal exited",
    { identityContext: idCtx },
  );
  assert.deepEqual(failRes, { failed: false, skipped: true, retargeted: true, status: "queued" });
  assert.equal(env.hcCalls.length, 0);
  assert.deepEqual(claimCalls[1].body.expected_to_addrs, ["core:A-local/tA"]);
  assert.equal(ackCalls[1].id, "m-ret-fail");
  assert.equal(ackCalls[1].body.status, "queued");
  assert.equal(ackCalls[1].body.claim_token, "tok-m-ret-fail");
  assert.equal(ackCalls[1].body.consume_attempt, false);
  assert.equal(ackCalls[1].body.next_retry_at, null);
});

test("maybeDrainLocalQueue drains strictly FIFO by (created_at, id) across >200 messages (C-186)", async () => {
  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const env = resetHerdrTestEnv({
    terminals: [{ address: "t5", name: "worker", state: "live", status: "idle" }],
    hcImpl: async () => ({ code: 0, stdout: "", stderr: "" }),
  });
  const deliveredHistory = Array.from({ length: 205 }, (_, i) => ({
    id: `m-done-${String(i).padStart(3, "0")}`,
    to_addr: "core:A-local/t5",
    body: `done ${i}`,
    status: "delivered",
    created_at: `2026-04-03T10:${String(Math.floor(i / 60)).padStart(2, "0")}:${String(i % 60).padStart(2, "0")}Z`,
  }));
  const sbView = createView("sidebar", {}, {
    hubOnline: true,
    identityStatus: "ready",
    identityContext: idCtx,
    messages: [
      ...deliveredHistory,
      {
        id: "m-fifo-b",
        to_addr: "core:A-local/t5",
        body: "second tied ts",
        status: "queued",
        created_at: "2026-04-02T00:00:00Z",
      },
      {
        id: "m-fifo-a",
        to_addr: "core:A-local/t5",
        body: "first tied ts",
        status: "queued",
        created_at: "2026-04-02T00:00:00Z",
      },
    ],
  });
  sbView.client.identityLoadedAt = Date.now();
  const claimed = [];
  sbView.client.claimMessage = async (id, body) => {
    claimed.push({ id, body });
    return { id, to_addr: "core:A-local/t5", body: id === "m-fifo-a" ? "first tied ts" : "second tied ts", claim_token: `tok-${id}`, attempts: 1 };
  };
  sbView.client.ackMessage = async (id, body) => ({ id, ...body });

  sbView.maybeDrainLocalQueue(env.createCx());
  await env.flushSpawns();
  assert.deepEqual(claimed.map((c) => c.id), ["m-fifo-a"], "earliest (created_at, id) must drain first past 200 newer messages");
  assert.equal(claimed[0].body.require_fifo, true);
  assert.deepEqual(env.hcCalls.map((c) => c.args), [["send", "--", "t5", "first tied ts"]]);
});
