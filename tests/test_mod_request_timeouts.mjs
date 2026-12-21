import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  clientMod,
  lifecycleMod,
  panelsMod,
  inboxMod,
  automationsMod,
  overviewMod,
  findById,
  makeBaseState,
  createView as _createView,
} from "./_mod_test_helpers.mjs";

const schedFormMod = await import("../herdr/mods/team/views/automations/schedule_form.js");
const ruleFormMod = await import("../herdr/mods/team/views/automations/rule_form.js");
const whFormMod = await import("../herdr/mods/team/views/automations/webhook_form.js");
const boardToolbarMod = await import("../herdr/mods/team/views/board/toolbar.js");
const connectionsCardMod = await import("../herdr/mods/team/views/config/connections_card.js");
const endpointsCardMod = await import("../herdr/mods/team/views/config/endpoints_card.js");
const maintenanceCardMod = await import("../herdr/mods/team/views/config/maintenance_card.js");
const queueMod = await import("../herdr/mods/team/views/helpers/queue.js");
const termDialogsMod = await import("../herdr/mods/team/views/overlays/terminal_dialogs.js");
const bulkExitMod = await import("../herdr/mods/team/views/overlays/bulk_exit.js");
const promptCardMod = await import("../herdr/mods/team/views/inbox/prompt_card.js");
const stalledCardMod = await import("../herdr/mods/team/views/inbox/stalled_queue_card.js");
const evidenceMod = await import("../herdr/mods/team/views/inbox/attention_evidence.js");
const drawerAgentMod = await import("../herdr/mods/team/views/room/drawer_agent.js");

function createView(role, propOverrides = {}, clientStateOverrides = null) {
  return _createView(role, propOverrides, clientStateOverrides, {
    configLoaded: true,
    hubToken: "hub-tok",
    bdToken: "bd-tok",
  });
}

function createShellCx(env, sleepCounter) {
  const cx = env.createCx();
  const origSpawn = cx.spawn;
  cx.spawn = (fn) =>
    origSpawn((asyncCx) => {
      asyncCx.sleep = () => {
        sleepCounter.count += 1;
        return Promise.resolve();
      };
      return fn(asyncCx);
    });
  return cx;
}

async function withShellHungFetch(fn) {
  const origSetTimeout = globalThis.setTimeout;
  const origFetch = globalThis.fetch;
  globalThis.setTimeout = () => {
    throw new Error("setTimeout is not available in the shell");
  };
  globalThis.fetch = () => new Promise(() => {});
  try {
    return await fn();
  } finally {
    globalThis.setTimeout = origSetTimeout;
    globalThis.fetch = origFetch;
  }
}

test("all foreground HTTP mutation methods on TeamClient accept opts and time out via sleep when setTimeout throws", async () => {
  resetHerdrTestEnv();
  const client = new clientMod.TeamClient();
  client.configLoaded = true;
  client.hubToken = "hub-tok";
  client.bdToken = "bd-tok";

  await withShellHungFetch(async () => {
    let sleepCalls = 0;
    const opts = {
      sleep: () => {
        sleepCalls += 1;
        return Promise.resolve();
      },
      timeoutMs: 25,
    };

    const methods = [
      () => client.createBead({ title: "x" }, opts),
      () => client.deleteBead("bd-1", opts),
      () => client.addBeadComment("bd-1", "hi", "human", opts),
      () => client.addBeadDependency("bd-2", "bd-1", "blocks", opts),
      () => client.removeBeadDependency("bd-2", "bd-1", opts),
      () => client.createAutomation({ name: "a" }, opts),
      () => client.updateAutomation("a-1", { enabled: false }, opts),
      () => client.deleteAutomation("a-1", opts),
      () => client.runAutomation("a-1", opts),
      () => client.createContextRule({ name: "r" }, opts),
      () => client.updateContextRule("r-1", { enabled: false }, opts),
      () => client.deleteContextRule("r-1", opts),
      () => client.createWebhook({ slug: "w", name: "w" }, opts),
      () => client.updateWebhook("w-1", { enabled: false }, opts),
      () => client.rotateWebhookSecret("w-1", opts),
      () => client.deleteWebhook("w-1", opts),
      () => client.approveWebhookEvent("e-1", opts),
      () => client.rejectWebhookEvent("e-1", opts),
      () => client.putMemory("k", "v", opts),
      () => client.deleteMemory("k", opts),
      () => client.updateHubSettings({ max_concurrent_runs: 4 }, opts),
    ];

    for (const call of methods) {
      await assert.rejects(call, /timed out after 25ms/);
    }

    const archived = await client.archiveBeads(["bd-1", "bd-2"], opts);
    assert.equal(archived.archived, 0);
    assert.equal(archived.errors.length, 2);
    assert.match(archived.errors[0].error, /timed out after 25ms/);
    assert.ok(sleepCalls >= methods.length + 2);
  });
});

test("Board, Memory, Config, Automations, and Inbox call sites forward asyncCx.sleep and clear busy with an error on hung fetch", async () => {
  await withShellHungFetch(async () => {
    // 1. Board toolbar: archiveBeads
    const envBoard = resetHerdrTestEnv();
    const boardSleep = { count: 0 };
    const boardView = createView("panel", {}, makeBaseState());
    boardToolbarMod.triggerArchiveDone(boardView, createShellCx(envBoard, boardSleep), ["bd-1"]);
    await envBoard.flushSpawns();
    assert.ok(boardSleep.count >= 1);
    assert.equal(boardView.board.archiving, false);
    assert.equal(envBoard.notifyCalls.length, 1);
    assert.equal(envBoard.notifyCalls[0].level, "error");
    assert.match(envBoard.notifyCalls[0].body, /timed out/);

    // 2. Memory: deleteMemory (bd)
    const envMem = resetHerdrTestEnv();
    const memSleep = { count: 0 };
    const memState = makeBaseState({
      memories: [{ key: "k1", content: "val" }],
    });
    const memView = createView("panel", {}, memState);
    const memTree = panelsMod.renderMemory(memView, envMem.createCx(), envMem.theme, memState);
    findById(memTree, "mem-del-bd-k1-0")._handlers.click({}, createShellCx(envMem, memSleep));
    assert.equal(memView.memory.confirmDeleteUid, "bd-k1-0");
    assert.equal(memView.memory.busy, false);
    const memTreeArmed = panelsMod.renderMemory(memView, envMem.createCx(), envMem.theme, memState);
    findById(memTreeArmed, "mem-del-bd-k1-0")._handlers.click({}, createShellCx(envMem, memSleep));
    await envMem.flushSpawns();
    assert.ok(memSleep.count >= 1);
    assert.equal(memView.memory.busy, false);
    assert.match(memView.memory.error, /timed out/);

    // 3. Config: Connections, Endpoints, Maintenance refreshAll timeouts
    const envCfg = resetHerdrTestEnv();
    const cfgSleep = { count: 0 };
    const cfgView = createView("panel", {}, makeBaseState());
    cfgView.client.testConfigConnections = async () => ({ ok: true, data: { ok: true, bd: { ok: true }, hub: { ok: true }, machines: { ok: true, items: [] } } });
    connectionsCardMod.runTestConnections(cfgView, createShellCx(envCfg, cfgSleep));
    await envCfg.flushSpawns();
    assert.ok(cfgSleep.count >= 1);
    assert.equal(cfgView.cfg.testing, false);

    const cfgSleep2 = { count: 0 };
    cfgView.cfg.bdUrl = "http://127.0.0.1:8420";
    cfgView.cfg.hubUrl = "http://127.0.0.1:8421";
    cfgView.cfg.maxConcurrent = "8";
    cfgView.cfg.idleWatchdog = "60";
    cfgView.client.runTeamCli = async () => ({ ok: true, data: { saved: "ok" } });
    endpointsCardMod.runSaveConfig(cfgView, createShellCx(envCfg, cfgSleep2), cfgView.client.snapshot());
    await envCfg.flushSpawns();
    assert.ok(cfgSleep2.count >= 1);
    assert.equal(cfgView.cfg.busy, false);

    const cfgSleep3 = { count: 0 };
    cfgView.cfg.rosterPath = "/tmp/roster";
    maintenanceCardMod.runRosterImport(cfgView, createShellCx(envCfg, cfgSleep3));
    await envCfg.flushSpawns();
    assert.ok(cfgSleep3.count >= 1);
    assert.equal(cfgView.cfg.importing, false);

    // 4. Automations: schedule save/run/toggle/delete, rule save/toggle/delete, webhook save/rotate/approve/reject/toggle/delete
    const envAuto = resetHerdrTestEnv();
    const autoState = makeBaseState({
      agentProfiles: [{ slug: "coder", display_name: "Coder" }],
      automations: [{
        id: "auto-1",
        name: "Nightly",
        enabled: true,
        schedule_kind: "interval",
        interval_sec: 3600,
        timezone: "UTC",
        target_mode: "temp",
        agent: "coder",
        prompt: "run checks",
      }],
      contextRules: [{
        id: "rule-1",
        name: "Style",
        enabled: true,
        scope_type: "global",
        scope_value: "",
        priority: 50,
        body: "keep it concise",
      }],
      webhooks: [{
        id: "wh-1",
        slug: "gh",
        name: "GitHub",
        enabled: true,
        require_approval: true,
        target_mode: "persistent",
        agent: "coder",
        prompt_template: "{{payload}}",
      }],
      webhookEvents: [{
        id: "whev-1",
        webhook_id: "wh-1",
        status: "held",
        payload_preview: "hi",
        received_at: new Date().toISOString(),
      }],
    });
    const autoView = createView("panel", {}, autoState);

    // Trigger schedule actions
    schedFormMod.loadScheduleIntoEditor(autoView, autoState.automations[0], false);
    const autoTree1 = automationsMod.renderAutomations(autoView, envAuto.createCx(), envAuto.theme, autoState);
    await envAuto.flushSpawns();
    for (const btnId of ["auto-btn-save", "auto-btn-run-now", "auto-switch-sched-auto-1"]) {
      const s = { count: 0 };
      autoView.auto.error = "";
      findById(autoTree1, btnId)._handlers.click({}, createShellCx(envAuto, s));
      await envAuto.flushSpawns();
      assert.ok(s.count >= 1, `expected sleep on ${btnId}`);
      assert.equal(autoView.auto.busy, false, `${btnId} must clear busy`);
      assert.match(autoView.auto.error, /timed out/, `${btnId} must record timeout error`);
    }
    // Two-click delete schedule
    const sDelSched = { count: 0 };
    findById(autoTree1, "auto-btn-delete")._handlers.click({}, createShellCx(envAuto, sDelSched));
    const autoTree1Confirm = automationsMod.renderAutomations(autoView, envAuto.createCx(), envAuto.theme, autoState);
    await envAuto.flushSpawns();
    findById(autoTree1Confirm, "auto-btn-delete")._handlers.click({}, createShellCx(envAuto, sDelSched));
    await envAuto.flushSpawns();
    assert.ok(sDelSched.count >= 1);
    assert.equal(autoView.auto.busy, false);
    assert.match(autoView.auto.error, /timed out/);

    // Trigger rule actions
    ruleFormMod.loadRuleIntoEditor(autoView, autoState.contextRules[0], false);
    const autoTreeRule = automationsMod.renderAutomations(autoView, envAuto.createCx(), envAuto.theme, autoState);
    await envAuto.flushSpawns();
    for (const btnId of ["auto-btn-save", "auto-switch-rule-rule-1"]) {
      const s = { count: 0 };
      autoView.auto.error = "";
      findById(autoTreeRule, btnId)._handlers.click({}, createShellCx(envAuto, s));
      await envAuto.flushSpawns();
      assert.ok(s.count >= 1, `expected sleep on rule ${btnId}`);
      assert.equal(autoView.auto.busy, false);
      assert.match(autoView.auto.error, /timed out/);
    }

    // Trigger webhook actions + events approve/reject
    whFormMod.loadWebhookIntoEditor(autoView, autoState.webhooks[0], false, { explicitSelect: true });
    autoView.auto.rightTab = "events";
    const autoTreeWh = automationsMod.renderAutomations(autoView, envAuto.createCx(), envAuto.theme, autoState);
    await envAuto.flushSpawns();
    for (const btnId of [
      "auto-btn-save",
      "auto-btn-rotate-secret",
      "auto-switch-wh-wh-1",
      "auto-wh-approve-whev-1",
      "auto-wh-reject-whev-1",
    ]) {
      const s = { count: 0 };
      autoView.auto.error = "";
      findById(autoTreeWh, btnId)._handlers.click({}, createShellCx(envAuto, s));
      await envAuto.flushSpawns();
      assert.ok(s.count >= 1, `expected sleep on webhook ${btnId}`);
      assert.equal(autoView.auto.busy, false);
      assert.match(autoView.auto.error, /timed out/);
    }

    // 5. Inbox outside webhooks: approve & reject
    const envInbox = resetHerdrTestEnv();
    const inboxState = makeBaseState({
      webhookEvents: [{
        id: "whev-2",
        webhook_id: "wh-1",
        webhook_name: "GitHub",
        webhook_slug: "gh",
        status: "held",
        payload_preview: "hello",
        received_at: new Date().toISOString(),
      }],
    });
    const inboxView = createView("panel", {}, inboxState);
    const inboxTree = inboxMod.renderInbox(inboxView, envInbox.createCx(), envInbox.theme, inboxState);
    for (const btnId of ["inbox-wh-approve-whev-2", "inbox-wh-reject-whev-2"]) {
      const s = { count: 0 };
      inboxView.inbox.askError = "";
      findById(inboxTree, btnId)._handlers.click({}, createShellCx(envInbox, s));
      await envInbox.flushSpawns();
      assert.ok(s.count >= 1, `expected sleep on ${btnId}`);
      assert.equal(inboxView.inbox.askBusy, false);
      assert.match(inboxView.inbox.askError, /timed out/);
    }
  });
});

test("Overlay mutations (new-task, add-memory bd, confirm-delete-bead, bead-detail comment) time out cleanly and keep overlay open", async () => {
  await withShellHungFetch(async () => {
    // 1. new-task createBead
    const envTask = resetHerdrTestEnv({
      props: { role: "overlay", overlayKind: "new-task", overlay: "ov-task" },
    });
    const taskState = makeBaseState();
    const taskView = createView("overlay", envTask.props, taskState);
    taskView.overlayState.title = "Hung task";
    const taskTree = panelsMod.renderOverlay(taskView, envTask.createCx(), envTask.theme, taskState);
    const sTask = { count: 0 };
    findById(taskTree, "ov-task-create")._handlers.click({}, createShellCx(envTask, sTask));
    await envTask.flushSpawns();
    assert.ok(sTask.count >= 1);
    assert.equal(taskView.overlayState.busy, false);
    assert.match(taskView.overlayState.error, /timed out/);
    assert.equal(envTask.closeOverlayCalls.length, 0);

    // 2. add-memory putMemory
    const envMem = resetHerdrTestEnv({
      props: { role: "overlay", overlayKind: "add-memory", overlay: "ov-mem" },
    });
    const memState = makeBaseState();
    const memView = createView("overlay", envMem.props, memState);
    memView.overlayState.memStore = "bd";
    memView.overlayState.memKey = "key-1";
    memView.overlayState.memBody = "body-1";
    const memTree = panelsMod.renderOverlay(memView, envMem.createCx(), envMem.theme, memState);
    const sMem = { count: 0 };
    findById(memTree, "ov-mem-save")._handlers.click({}, createShellCx(envMem, sMem));
    await envMem.flushSpawns();
    assert.ok(sMem.count >= 1);
    assert.equal(memView.overlayState.busy, false);
    assert.match(memView.overlayState.error, /timed out/);
    assert.equal(envMem.closeOverlayCalls.length, 0);

    // 3. confirm-delete-bead deleteBead
    const envDel = resetHerdrTestEnv({
      props: {
        role: "overlay",
        overlayKind: "confirm-delete-bead",
        overlay: "ov-del",
        bead: { id: "bd-42", title: "Delete me", status: "open" },
      },
    });
    const delState = makeBaseState();
    const delView = createView("overlay", envDel.props, delState);
    const delTree = panelsMod.renderOverlay(delView, envDel.createCx(), envDel.theme, delState);
    const sDel = { count: 0 };
    findById(delTree, "ov-del-bead-confirm")._handlers.click({}, createShellCx(envDel, sDel));
    await envDel.flushSpawns();
    assert.ok(sDel.count >= 1);
    assert.equal(delView.overlayState.busy, false);
    assert.match(delView.overlayState.error, /timed out/);
    assert.equal(envDel.closeOverlayCalls.length, 0);

    // 4. bead-detail addBeadComment
    const envDetail = resetHerdrTestEnv({
      props: { role: "overlay", overlayKind: "bead-detail", overlay: "ov-bd", beadId: "bd-42" },
    });
    const detailState = makeBaseState({
      beads: [{ id: "bd-42", title: "Target bead", status: "open", comments: [] }],
    });
    const detailView = createView("overlay", envDetail.props, detailState);
    detailView.overlayState.commentText = "comment text";
    const detailTree = panelsMod.renderOverlay(detailView, envDetail.createCx(), envDetail.theme, detailState);
    const sDetail = { count: 0 };
    findById(detailTree, "ov-bead-comment-submit")._handlers.click({}, createShellCx(envDetail, sDetail));
    await envDetail.flushSpawns();
    assert.ok(sDetail.count >= 1);
    assert.equal(detailView.overlayState.busy, false);
    assert.match(detailView.overlayState.error, /timed out/);
  });
});

test("All runHc call sites in team mod time out via asyncCx.sleep when hc hangs and setTimeout throws", async () => {
  const ownMach = "core:11111111111111111111111111111111";
  const idCtx = {
    ownMachine: ownMach,
    coreByMachine: { local: ownMach },
    machineByCore: { [ownMach]: "local" },
  };
  const hungHc = () => new Promise(() => {});

  // 1. queue.js: deliverQueuedMessage local hc send
  {
    const env = resetHerdrTestEnv({ hcImpl: hungHc });
    const client = new clientMod.TeamClient();
    client.configLoaded = true;
    client.state.identityContext = idCtx;
    const acks = [];
    client.claimMessage = async () => ({ claim_token: "tok-1", body: "hello" });
    client.ackMessage = async (_id, payload) => {
      acks.push(payload);
      return {};
    };
    let sleepCount = 0;
    await assert.rejects(
      () =>
        queueMod.deliverQueuedMessage(
          client,
          { id: "m-1", to_addr: `${ownMach}/t1`, body: "hello" },
          "t1",
          {
            identityContext: idCtx,
            timeoutMs: 25,
            sleep: () => {
              sleepCount += 1;
              return Promise.resolve();
            },
          },
        ),
      /timed out after 25ms/,
    );
    assert.equal(sleepCount, 1);
    assert.equal(acks.length, 1);
    assert.match(acks[0].last_error, /timed out after 25ms/);
  }

  // 2. terminal_dialogs.js: sendRawToTargets + submitRenameTerminal
  {
    const env = resetHerdrTestEnv({
      hcImpl: hungHc,
      props: { role: "overlay", overlayKind: "rename-terminal", overlay: "ov-ren", target: { address: "local/t1", name: "t1" } },
      terminals: [{ address: "local/t1", state: "live" }],
    });
    const view = createView("overlay", env.props, makeBaseState({ identityContext: null, identityStatus: "none" }));
    view.client.logMessage = async () => ({});
    const sSend = { count: 0 };
    termDialogsMod.sendRawToTargets(view, createShellCx(env, sSend), [{ address: "local/t1", displayName: "t1" }], "/status");
    await env.flushSpawns();
    assert.ok(sSend.count >= 1);
    assert.equal(view.overlayState.busy, false);
    assert.match(view.overlayState.error, /timed out/);

    view.overlayState.renameText = "Worker";
    const sRen = { count: 0 };
    termDialogsMod.submitRenameTerminal(view, createShellCx(env, sRen));
    await env.flushSpawns();
    assert.ok(sRen.count >= 1);
    assert.equal(view.overlayState.busy, false);
    assert.match(view.overlayState.error, /timed out/);
    assert.equal(env.closeOverlayCalls.length, 0);
  }

  // 3. bulk_exit.js: executeBulkExit remote hc kill
  {
    const env = resetHerdrTestEnv({ hcImpl: hungHc });
    const view = createView("overlay", {}, makeBaseState({ identityContext: null, identityStatus: "none" }));
    const sExit = { count: 0 };
    bulkExitMod.executeBulkExit(view, createShellCx(env, sExit), [
      { address: "box/t9", displayName: "remote-worker" },
    ]);
    await env.flushSpawns();
    assert.ok(sExit.count >= 1);
    assert.equal(view.overlayState.busy, false);
    assert.match(view.overlayState.error, /timed out/);
  }

  // 4. prompt_card.js: sendPromptKey + submitPromptCustomReply
  {
    const env = resetHerdrTestEnv({ hcImpl: hungHc });
    const view = createView("panel", {}, makeBaseState({ identityContext: idCtx, identityStatus: "ready" }));
    view.client.logMessage = async () => ({});
    const item = { address: "local/t1", displayName: "Worker" };
    const sKey = { count: 0 };
    promptCardMod.sendPromptKey(view, createShellCx(env, sKey), item, "1", "Yes");
    await env.flushSpawns();
    assert.ok(sKey.count >= 1);
    assert.match(view.inbox.promptError, /timed out/);

    view.inbox.promptTargetAddr = "local/t1";
    view.inbox.promptReplyText = "proceed";
    const sReply = { count: 0 };
    promptCardMod.submitPromptCustomReply(view, createShellCx(env, sReply), item);
    await env.flushSpawns();
    assert.ok(sReply.count >= 1);
    assert.match(view.inbox.promptError, /timed out/);
  }

  // 5. stalled_queue_card.js: triggerInterruptAndDeliver
  {
    const env = resetHerdrTestEnv({
      hcImpl: hungHc,
      terminals: [{ address: "t1", state: "live" }],
    });
    const state = makeBaseState({ identityContext: idCtx, identityStatus: "ready" });
    const view = createView("panel", {}, state);
    const sStall = { count: 0 };
    stalledCardMod.triggerInterruptAndDeliver(view, createShellCx(env, sStall), state, {
      run: { id: "r-1", agent: "coder", terminal: `${ownMach}/t1` },
    });
    await env.flushSpawns();
    assert.ok(sStall.count >= 1);
    assert.equal(view.inbox.askBusy, false);
    assert.match(view.inbox.askError, /timed out/);
  }

  // 6. attention_evidence.js: scheduleLoadItemEvidence
  {
    const env = resetHerdrTestEnv({ hcImpl: hungHc });
    const state = makeBaseState({ identityContext: idCtx, identityStatus: "ready" });
    const view = createView("panel", {}, state);
    const sEv = { count: 0 };
    evidenceMod.scheduleLoadItemEvidence(
      view,
      createShellCx(env, sEv),
      { key: "k-1", kind: "prompt", promptItem: { address: "local/t1" } },
      state,
    );
    await env.flushSpawns();
    assert.ok(sEv.count >= 1);
    assert.equal(view.inbox.evidenceByKey["k-1"].loading, false);
    assert.match(view.inbox.evidenceByKey["k-1"].error, /timed out/);
  }

  // 7. overview/card.js: Stop button (hc kill)
  {
    const env = resetHerdrTestEnv({ hcImpl: hungHc });
    const state = makeBaseState({ identityContext: idCtx, identityStatus: "ready" });
    const view = createView("panel", {}, state);
    view.overview.rawItems = [
      { address: "local/t1", name: "coder", machine: "local", status: "working", task: "Task 1" },
    ];
    view.overview.itemsByAddr = { "local/t1": view.overview.rawItems[0] };
    const tree0 = overviewMod.renderOverview(view, env.createCx(), env.theme, state);
    findById(tree0, "ov-summary-stop-local/t1")._handlers.click({}, env.createCx());
    const tree1 = overviewMod.renderOverview(view, env.createCx(), env.theme, state);
    const sOv = { count: 0 };
    findById(tree1, "ov-summary-stop-local/t1")._handlers.click({}, createShellCx(env, sOv));
    await env.flushSpawns();
    assert.ok(sOv.count >= 1);
    assert.equal(view.overview.stopBusyAddrs.size, 0);
    assert.match(view.overview.error, /timed out/);
  }

  // 8. room/drawer_agent.js: link existing profile (hc label)
  {
    const env = resetHerdrTestEnv({ hcImpl: hungHc });
    const state = makeBaseState({
      identityContext: idCtx,
      identityStatus: "ready",
      agentProfiles: [{ slug: "coder", display_name: "Coder", harness: "claude" }],
    });
    const view = createView("room-drawer", {}, state);
    view.linkProfileMenuOpen = true;
    const ctx = {
      address: "local/t1",
      machine: "local",
      title: "t1",
      agentSlug: "",
      status: "idle",
      labels: {},
    };
    const tree = drawerAgentMod.renderAgentDrawerTab(view, env.createCx(), env.theme, state, ctx, {
      ed: view.agentEd,
      profiles: state.agentProfiles,
      currentTermAddr: "local/t1",
      linkedSlug: "",
      linkedProfile: null,
      isCreating: false,
      isHydratingLinked: false,
    });
    const itemEl = findById(tree, "room-drawer-link-dropdown-item-coder");
    assert.ok(itemEl);
    const sDraw = { count: 0 };
    itemEl._handlers.click({}, createShellCx(env, sDraw));
    await env.flushSpawns();
    assert.ok(sDraw.count >= 1);
    assert.equal(view.agentEd.busy, false);
    assert.match(view.agentEd.drawerLinkError, /timed out/);
  }
});

test("refreshAll and triggerRefresh respect custom overallTimeoutMs during eviction checks (F-015)", async () => {
  const env = resetHerdrTestEnv({
    hcImpl: async () => ({ code: 0, stdout: "{}", stderr: "" }),
  });
  const refreshMod = await import("../herdr/mods/team/client_refresh.js");
  assert.equal(refreshMod.REFRESH_OVERALL_TIMEOUT_MS, 25000);
  assert.equal(refreshMod.REFRESH_EVICT_GRACE_MS, 1000);

  const origNow = Date.now;
  const origFetch = globalThis.fetch;
  let fakeNow = 100000;
  Date.now = () => fakeNow;
  globalThis.fetch = async () => ({ ok: true, status: 200, headers: { get: () => null }, text: async () => "{}" });
  try {
    // client.refreshAll eviction honors inFlightTimeoutMs = 45000
    const client = new clientMod.TeamClient();
    client.configLoaded = true;
    client.hubToken = "hub-tok";
    client.bdToken = "bd-tok";
    client.discoverIdentity = async () => null;
    const resolvers = [];
    client.loadConfig = () => new Promise((resolve) => { resolvers.push(resolve); });
    const p1 = client.refreshAll(false, { overallTimeoutMs: 45000 });
    const inFlight1 = client.inFlight;
    assert.equal(client.inFlightTimeoutMs, 45000);

    fakeNow += 26000;
    const pAt26 = client.refreshAll(false, { overallTimeoutMs: 45000 });
    assert.equal(client.inFlight, inFlight1, "call at 26s must NOT evict in-flight refresh with overallTimeoutMs=45000");

    fakeNow += 20000; // total age = 46000ms >= 45000ms
    const pAt46 = client.refreshAll(false, { overallTimeoutMs: 45000 });
    assert.notEqual(client.inFlight, inFlight1, "call past 45s must evict hung refresh");
    for (const r of resolvers) r();
    client.loadConfig = async () => {};
    await Promise.allSettled([p1, pAt26, pAt46]);

    // triggerRefresh eviction honors refreshingTimeoutMs + REFRESH_EVICT_GRACE_MS = 46000
    const view = createView("sidebar-top", {}, makeBaseState());
    view.client.isPollDue = () => true;
    let calls = 0;
    let releaseRefresh = null;
    view.client.refreshAll = () => {
      calls += 1;
      return new Promise((resolve) => {
        if (calls === 1) releaseRefresh = () => resolve({ changed: false, state: view.client.snapshot() });
        else resolve({ changed: false, state: view.client.snapshot() });
      });
    };
    fakeNow = 200000;
    lifecycleMod.triggerRefresh(view, env.createCx(), false, { overallTimeoutMs: 45000 });
    await new Promise((r) => setImmediate(r));
    assert.equal(calls, 1);

    fakeNow += 26000;
    lifecycleMod.triggerRefresh(view, env.createCx(), false, { overallTimeoutMs: 45000 });
    await new Promise((r) => setImmediate(r));
    assert.equal(calls, 1, "triggerRefresh at 26s must NOT evict refresh with overallTimeoutMs=45000");

    fakeNow += 20500; // total age = 46500ms >= 45000 + 1000
    lifecycleMod.triggerRefresh(view, env.createCx(), false, { overallTimeoutMs: 45000 });
    await new Promise((r) => setImmediate(r));
    assert.equal(calls, 2, "triggerRefresh past 46s must evict refresh");
    releaseRefresh?.();
    await env.flushSpawns();
  } finally {
    Date.now = origNow;
    globalThis.fetch = origFetch;
  }
});
