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

test("38. Master-Detail Automations Studio renders Schedules + Context Rules, instant toggles, starter templates, inline save, scoped Runs Open Room, and zero render set_value()", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: "dev-box-01", layout: "ready" }],
    terminals: [{ address: "dev-box-01/t505", state: "live", status: "idle", labels: { "team.agent": "planner" } }],
  });

  const automations = [
    {
      id: "a1",
      name: "Nightly Audit",
      enabled: true,
      schedule_kind: "daily",
      schedule_spec: "02:00",
      schedule_label: "Daily at 02:00 (UTC)",
      timezone: "UTC",
      target_mode: "temp",
      agent: "coder",
      machine: "dev-box-01",
      project: "herdr",
      repo: "/home/user/work/herdr-app",
      bypass_permissions: false,
      prompt: "Audit codebase",
      interval_sec: 86400,
      last_run_at: "2026-04-16T02:00:00Z",
      next_run_at: "2026-04-17T02:00:00Z",
      updated_at: "2026-04-16T02:00:00Z",
    },
  ];
  const contextRules = [
    {
      id: "r1",
      name: "Global Safety",
      enabled: true,
      scope_type: "global",
      scope_value: "",
      priority: 50,
      body: "Never push directly to main.",
      updated_at: "2026-04-16T01:00:00Z",
    },
  ];
  const automationRuns = [
    {
      id: "ar1",
      automation_id: "a1",
      status: "succeeded",
      trigger_source: "manual",
      run_id: "run-77",
      terminal: "dev-box-01/t505",
      bead_id: "bd-88",
      summary: "Audit clean",
      started_at: "2026-04-16T10:00:00Z",
    },
  ];
  const agentProfiles = [
    { slug: "planner", display_name: "Planner", folder: "Core", role: "Lead", harness: "claude", model: "opus" },
    { slug: "coder", display_name: "Coder", folder: "SWE", role: "Worker", harness: "claude", model: "sonnet" },
  ];
  const teams = [{ slug: "core", name: "Core", project: "herdr", launch_mode: "lead", members: [] }];

  const state = makeBaseState({
    automations,
    contextRules,
    automationRuns,
    agentProfiles,
    teams,
  });

  env.sharedMap.set("team.view", "automations");
  const panelView = createView("panel", {}, state);

  const schedPatches = [];
  const rulePatches = [];
  const createdRules = [];
  panelView.client.updateAutomation = async (id, patch) => {
    schedPatches.push({ id, patch });
    const idx = automations.findIndex((a) => a.id === id);
    if (idx >= 0) Object.assign(automations[idx], patch);
    return automations[idx];
  };
  panelView.client.updateContextRule = async (id, patch) => {
    rulePatches.push({ id, patch });
    const idx = contextRules.findIndex((r) => r.id === id);
    if (idx >= 0) Object.assign(contextRules[idx], patch);
    return contextRules[idx];
  };
  panelView.client.createContextRule = async (payload) => {
    const rec = { id: `r-${createdRules.length + 2}`, ...payload };
    createdRules.push(rec);
    contextRules.push(rec);
    return rec;
  };

  // Initial render via TeamMod.render -> routes to automations.js, zero synchronous set_value()
  renderWithGuard(env, () => panelView.render(env.createCx()));
  await env.flushSpawns();
  assert.equal(panelView.auto.selectedKind, "schedule");
  assert.equal(panelView.auto.selectedId, "a1");
  assert.equal(panelView.auto.nameInput.value(), "Nightly Audit");

  const tree1 = renderWithGuard(env, () =>
    automationsMod.renderAutomations(panelView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(tree1, "auto-list-sched-a1"));
  assert.ok(findById(tree1, "auto-switch-sched-a1"));
  assert.ok(findById(tree1, "auto-list-rule-r1"));
  assert.ok(findById(tree1, "auto-switch-rule-r1"));
  assert.ok(collectText(tree1).join(" ").includes("SCHEDULES (1)"));
  assert.ok(collectText(tree1).join(" ").includes("CONTEXT RULES (1)"));

  // Instant toggles stop propagation and call updateAutomation / updateContextRule
  const cxSw1 = env.createCx();
  findById(tree1, "auto-switch-sched-a1")._handlers.click({}, cxSw1);
  assert.equal(cxSw1.stopped, true);
  await env.flushSpawns();
  assert.deepEqual(schedPatches[0], { id: "a1", patch: { enabled: false } });

  const cxSw2 = env.createCx();
  findById(tree1, "auto-switch-rule-r1")._handlers.click({}, cxSw2);
  assert.equal(cxSw2.stopped, true);
  await env.flushSpawns();
  assert.deepEqual(rulePatches[0], { id: "r1", patch: { enabled: false } });

  // Starter Template (+ New -> Morning Triage) hydrates weekdays 09:00 persistent Lead
  findById(tree1, "auto-new-dropdown")._handlers.click({}, env.createCx());
  const treeMenu = renderWithGuard(env, () =>
    automationsMod.renderAutomations(panelView, env.createCx(), env.theme, state),
  );
  findById(treeMenu, "auto-new-dropdown-item-tpl-morning-triage")._handlers.click({}, env.createCx());
  assert.equal(panelView.auto.isNew, true);
  assert.equal(panelView.auto.nameInput.value(), "Morning Triage");
  assert.equal(panelView.auto.schedKind, "weekdays");
  assert.equal(panelView.auto.specInput.value(), "09:00");
  assert.equal(panelView.auto.target.mode, "persistent");
  assert.equal(panelView.auto.target.agent, "planner");

  // Click saved schedule a1, edit inline to weekdays + persistent + planner -> Save calls updateAutomation
  findById(tree1, "auto-list-sched-a1")._handlers.click({}, env.createCx());
  assert.equal(panelView.auto.isNew, false);
  assert.equal(panelView.auto.selectedId, "a1");
  const treeSched = renderWithGuard(env, () =>
    automationsMod.renderAutomations(panelView, env.createCx(), env.theme, state),
  );
  findById(treeSched, "auto-sched-kind-weekdays")._handlers.click({}, env.createCx());
  findById(treeSched, "auto-sched-mode-persistent")._handlers.click({}, env.createCx());
  findById(treeSched, "auto-sched-agent-dropdown")._handlers.click({}, env.createCx());
  const treeAgentPick = renderWithGuard(env, () =>
    automationsMod.renderAutomations(panelView, env.createCx(), env.theme, state),
  );
  findById(treeAgentPick, "auto-sched-agent-dropdown-item-planner")._handlers.click({}, env.createCx());
  findById(treeAgentPick, "auto-btn-save")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  const lastPatch = schedPatches[schedPatches.length - 1];
  assert.equal(lastPatch.id, "a1");
  assert.equal(lastPatch.patch.schedule_kind, "weekdays");
  assert.equal(lastPatch.patch.target_mode, "persistent");
  assert.equal(lastPatch.patch.agent, "planner");

  // Scoped Runs tab -> Open Room routes through focusAgentInRoom
  findById(treeSched, "auto-tab-runs")._handlers.click({}, env.createCx());
  const treeRuns = renderWithGuard(env, () =>
    automationsMod.renderAutomations(panelView, env.createCx(), env.theme, state),
  );
  const runRow = findById(treeRuns, "auto-run-row-ar1");
  assert.ok(runRow);
  const runText = collectText(runRow).join(" ");
  assert.ok(runText.includes("ok"));
  assert.ok(runText.includes("manual"));
  assert.ok(runText.includes("Audit clean"));
  findById(treeRuns, "auto-run-open-room-ar1")._handlers.click({}, env.createCx());
  assert.equal(env.runCalls[0].cmd, "layout.select");
  assert.equal(env.runCalls[1].cmd, "agent.focus");
  assert.deepEqual(env.runCalls[1].args, { terminal: "dev-box-01/t505" });

  // New Context Rule with folder scope -> Save calls createContextRule
  findById(treeRuns, "auto-new-dropdown")._handlers.click({}, env.createCx());
  const treeNewRuleMenu = renderWithGuard(env, () =>
    automationsMod.renderAutomations(panelView, env.createCx(), env.theme, state),
  );
  findById(treeNewRuleMenu, "auto-new-dropdown-item-new-rule")._handlers.click({}, env.createCx());
  assert.equal(panelView.auto.selectedKind, "rule");
  assert.equal(panelView.auto.isNew, true);

  panelView.auto.ruleNameInput.set_value("SWE Test Gate");
  panelView.auto.ruleNameInput._emit("change", {}, env.createCx());
  panelView.auto.ruleBodyInput.set_value("Always run unit tests before handoff.");
  panelView.auto.ruleBodyInput._emit("change", {}, env.createCx());

  const treeRule = renderWithGuard(env, () =>
    automationsMod.renderAutomations(panelView, env.createCx(), env.theme, state),
  );
  findById(treeRule, "auto-rule-scope-folder")._handlers.click({}, env.createCx());
  const treeRuleFolder = renderWithGuard(env, () =>
    automationsMod.renderAutomations(panelView, env.createCx(), env.theme, state),
  );
  findById(treeRuleFolder, "auto-rule-scope-dropdown")._handlers.click({}, env.createCx());
  const treeRulePick = renderWithGuard(env, () =>
    automationsMod.renderAutomations(panelView, env.createCx(), env.theme, state),
  );
  findById(treeRulePick, "auto-rule-scope-dropdown-item-swe")._handlers.click({}, env.createCx());
  assert.equal(panelView.auto.ruleScopeVal, "SWE");

  findById(treeRulePick, "auto-btn-save")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(createdRules.length, 1);
  assert.equal(createdRules[0].name, "SWE Test Gate");
  assert.equal(createdRules[0].scope_type, "folder");
  assert.equal(createdRules[0].scope_value, "SWE");
  assert.equal(createdRules[0].body, "Always run unit tests before handoff.");
  assert.equal(panelView.auto.isNew, false);
});

test("40. Automations Studio renders Webhooks with instant toggle, N held pill, one-time secret banner cleared on selection switch, scoped Events tab, and missing-feature resilience", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: "dev-box-01", layout: "ready" }],
    terminals: [{ address: "dev-box-01/t777", state: "live", status: "idle", labels: { "team.agent": "planner" } }],
  });

  const automations = [
    {
      id: "a1",
      name: "Nightly Audit",
      enabled: true,
      schedule_kind: "daily",
      schedule_spec: "02:00",
      timezone: "UTC",
      target_mode: "temp",
      agent: "coder",
      prompt: "Audit",
    },
  ];
  const webhooks = [
    {
      id: "wh-1",
      slug: "github-prs",
      name: "GitHub PRs",
      enabled: true,
      require_approval: true,
      target_mode: "persistent",
      agent: "planner",
      team_slug: "",
      project: "herdr",
      machine: "dev-box-01",
      repo: "/home/user/work/herdr-app",
      bypass_permissions: false,
      prompt_template: "PR {{event}}: {{payload}}",
      held_count: 1,
      hook_path: "/hooks/github-prs",
      updated_at: "2026-04-17T01:00:00Z",
    },
  ];
  const webhookEvents = [
    {
      id: "whe-1",
      webhook_id: "wh-1",
      webhook_slug: "github-prs",
      webhook_name: "GitHub PRs",
      status: "held",
      event_type: "pull_request.opened",
      payload_preview: '{"number":42}',
      rendered_prompt: "PR pull_request.opened: {\"number\":42}",
      terminal: "",
      run_id: "",
      received_at: "2026-04-17T01:05:00Z",
    },
    {
      id: "whe-2",
      webhook_id: "wh-1",
      webhook_slug: "github-prs",
      webhook_name: "GitHub PRs",
      status: "dispatched",
      event_type: "push",
      payload_preview: '{"ref":"main"}',
      rendered_prompt: "PR push: {\"ref\":\"main\"}",
      terminal: "dev-box-01/t777",
      run_id: "run-900",
      received_at: "2026-04-17T00:55:00Z",
    },
    {
      id: "whe-other",
      webhook_id: "wh-other",
      webhook_slug: "other",
      webhook_name: "Other",
      status: "held",
      event_type: "ping",
      payload_preview: "{}",
      received_at: "2026-04-17T00:50:00Z",
    },
  ];
  const agentProfiles = [
    { slug: "planner", display_name: "Planner", folder: "Core", role: "Lead", harness: "claude", model: "opus" },
    { slug: "coder", display_name: "Coder", folder: "SWE", role: "Worker", harness: "claude", model: "sonnet" },
  ];

  const state = makeBaseState({
    automations,
    webhooks,
    webhookEvents,
    agentProfiles,
  });

  env.sharedMap.set("team.view", "automations");
  const panelView = createView("panel", {}, state);

  const whPatches = [];
  const whCreated = [];
  const whRotated = [];
  const approvedIds = [];
  const rejectedIds = [];

  panelView.client.updateWebhook = async (id, patch) => {
    whPatches.push({ id, patch });
    const idx = webhooks.findIndex((w) => w.id === id);
    if (idx >= 0) Object.assign(webhooks[idx], patch);
    return webhooks[idx];
  };
  panelView.client.createWebhook = async (payload) => {
    const rec = {
      id: `wh-${webhooks.length + 1}`,
      held_count: 0,
      hook_path: `/hooks/${payload.slug}`,
      ...payload,
    };
    webhooks.push(rec);
    whCreated.push(rec);
    return { webhook: rec, secret: "whsec_created_once_123" };
  };
  panelView.client.rotateWebhookSecret = async (id) => {
    whRotated.push(id);
    const rec = webhooks.find((w) => w.id === id) || webhooks[0];
    return { webhook: rec, secret: "whsec_rotated_once_456" };
  };
  panelView.client.approveWebhookEvent = async (eid) => {
    approvedIds.push(eid);
    const ev = webhookEvents.find((e) => e.id === eid);
    if (ev) {
      ev.status = "dispatched";
      ev.terminal = "dev-box-01/t777";
    }
    return ev;
  };
  panelView.client.rejectWebhookEvent = async (eid) => {
    rejectedIds.push(eid);
    const ev = webhookEvents.find((e) => e.id === eid);
    if (ev) ev.status = "rejected";
    return ev;
  };

  renderWithGuard(env, () => panelView.render(env.createCx()));
  await env.flushSpawns();

  // Left pane shows WEBHOOKS (1), instant toggle switch, and 1 held pill
  const tree1 = renderWithGuard(env, () =>
    automationsMod.renderAutomations(panelView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(tree1, "auto-list-wh-wh-1"));
  assert.ok(findById(tree1, "auto-switch-wh-wh-1"));
  const heldPill = findById(tree1, "auto-list-wh-held-wh-1");
  assert.ok(heldPill);
  assert.ok(collectText(heldPill).includes("1 held"));
  assert.ok(collectText(tree1).join(" ").includes("WEBHOOKS (1)"));
  assert.ok(collectText(tree1).join(" ").includes("1 schedules \u00b7 0 rules \u00b7 1 webhooks"));

  // Instant toggle stops propagation and calls updateWebhook
  const cxSw = env.createCx();
  findById(tree1, "auto-switch-wh-wh-1")._handlers.click({}, cxSw);
  assert.equal(cxSw.stopped, true);
  await env.flushSpawns();
  assert.deepEqual(whPatches[0], { id: "wh-1", patch: { enabled: false } });

  // + New -> Inbound Webhook (Held) starter template creates webhook and shows one-time secret banner
  findById(tree1, "auto-new-dropdown")._handlers.click({}, env.createCx());
  const treeMenu = renderWithGuard(env, () =>
    automationsMod.renderAutomations(panelView, env.createCx(), env.theme, state),
  );
  findById(treeMenu, "auto-new-dropdown-item-tpl-inbound-webhook")._handlers.click({}, env.createCx());
  assert.equal(panelView.auto.selectedKind, "webhook");
  assert.equal(panelView.auto.isNew, true);
  assert.equal(panelView.auto.whRequireApproval, true);

  const treeNewWh = renderWithGuard(env, () =>
    automationsMod.renderAutomations(panelView, env.createCx(), env.theme, state),
  );
  findById(treeNewWh, "auto-btn-save")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(whCreated.length, 1);
  assert.equal(panelView.auto.revealedSecret, "whsec_created_once_123");

  const treeSecret = renderWithGuard(env, () =>
    automationsMod.renderAutomations(panelView, env.createCx(), env.theme, state),
  );
  const banner = findById(treeSecret, "auto-wh-secret-banner");
  assert.ok(banner, "expected auto-wh-secret-banner after webhook creation");
  const bannerText = collectText(banner).join(" ");
  assert.ok(bannerText.includes("Shown once -- copy now. Closing or navigating away clears it forever."));
  assert.ok(bannerText.includes("whsec_created_once_123"));

  // Copy curl copies snippet with secret
  findById(treeSecret, "auto-wh-secret-copy-curl")._handlers.click({}, env.createCx());
  assert.ok(env.clipboard.includes("X-Herdr-Webhook-Secret: whsec_created_once_123"));
  assert.ok(env.clipboard.includes("/hooks/github-events"));

  // Switching selection to another item clears st.revealedSecret immediately!
  findById(treeSecret, "auto-list-wh-wh-1")._handlers.click({}, env.createCx());
  assert.equal(panelView.auto.selectedId, "wh-1");
  assert.equal(panelView.auto.revealedSecret, "");
  const treeWh1 = renderWithGuard(env, () =>
    automationsMod.renderAutomations(panelView, env.createCx(), env.theme, state),
  );
  assert.equal(findById(treeWh1, "auto-wh-secret-banner"), null, "banner must clear on selection switch");

  // Rotate secret reveals new one-time secret banner, and switching to schedule clears it
  findById(treeWh1, "auto-btn-rotate-secret")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(whRotated, ["wh-1"]);
  assert.equal(panelView.auto.revealedSecret, "whsec_rotated_once_456");

  findById(treeWh1, "auto-list-sched-a1")._handlers.click({}, env.createCx());
  assert.equal(panelView.auto.selectedKind, "schedule");
  assert.equal(panelView.auto.revealedSecret, "");

  // Select wh-1 and switch to Events tab: scoped to wh-1 only, Approve/Reject & Open Room work
  findById(treeWh1, "auto-list-wh-wh-1")._handlers.click({}, env.createCx());
  const treeWh1Settings = renderWithGuard(env, () =>
    automationsMod.renderAutomations(panelView, env.createCx(), env.theme, state),
  );
  findById(treeWh1Settings, "auto-tab-events")._handlers.click({}, env.createCx());
  const treeEvents = renderWithGuard(env, () =>
    automationsMod.renderAutomations(panelView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(treeEvents, "auto-wh-event-row-whe-1"));
  assert.ok(findById(treeEvents, "auto-wh-event-row-whe-2"));
  assert.equal(findById(treeEvents, "auto-wh-event-row-whe-other"), null, "events tab must be scoped to selectedId");

  // Open Room on dispatched event whe-2 routes through focusAgentInRoom
  findById(treeEvents, "auto-wh-open-room-whe-2")._handlers.click({}, env.createCx());
  assert.equal(env.runCalls[0].cmd, "layout.select");
  assert.equal(env.runCalls[1].cmd, "agent.focus");
  assert.deepEqual(env.runCalls[1].args, { terminal: "dev-box-01/t777" });

  // Approve held event whe-1
  findById(treeEvents, "auto-wh-approve-whe-1")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(approvedIds, ["whe-1"]);

  // refreshAll clears webhooks & webhookEvents cleanly when snapshot lacks 'webhooks'
  const origFetch = globalThis.fetch;
  try {
    const client = new clientMod.TeamClient();
    client.configLoaded = true;
    client.bdToken = "bd-tok";
    client.hubToken = "hub-tok";
    client.state.webhooks = [{ id: "stale-wh" }];
    client.state.webhookEvents = [{ id: "stale-ev" }];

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
              webhooks: [{ id: "ignored-wh" }],
              webhook_events: [{ id: "ignored-ev" }],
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
    assert.equal(client.state.hubOnline, true, "missing webhooks feature must NOT mark hubOnline = false");
    assert.equal(client.state.offlineReason, "");
    assert.deepEqual(client.state.webhooks, []);
    assert.deepEqual(client.state.webhookEvents, []);
    assert.equal(client.hasFeature("webhooks"), false);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("67. Automations & Webhooks target forms and client_actions emit canonical core IDs, separate display labels, and guard unresolved/unavailable targets", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: "box-b", layout: "ready" }],
  });
  const ctxA = helpersMod.buildIdentityContext(
    { core: { id: "A-local", name: "mac-a" } },
    { machines: [{ id: "B-remote", name: "box-b", state: "connected" }] },
  );
  const ctxB = helpersMod.buildIdentityContext(
    { core: { id: "B-remote", name: "box-b" } },
    { machines: [{ id: "A-local", name: "mac-a", state: "connected" }] },
  );

  // 1. Two Desktop clients clicking "local" and saving schedules/webhooks emit distinct canonical core IDs
  const postedSchedPayloads = [];
  const postedWhPayloads = [];
  const stateA = makeBaseState({
    identityContext: ctxA,
    identityStatus: "ready",
    agentProfiles: [{ slug: "coder", display_name: "Coder", role: "Worker", harness: "claude", model: "sonnet" }],
    automations: [],
    webhooks: [],
  });
  const viewA = createView("panel", {}, stateA);
  viewA.client.createAutomation = async (payload) => {
    postedSchedPayloads.push(payload);
    return { id: "a-new-1", ...payload };
  };
  viewA.client.createWebhook = async (payload) => {
    postedWhPayloads.push(payload);
    return { webhook: { id: "wh-new-1", held_count: 0, ...payload }, secret: "whsec_test_a" };
  };

  env.sharedMap.set("team.view", "automations");
  const treeAInit = renderWithGuard(env, () => automationsMod.renderAutomations(viewA, env.createCx(), env.theme, stateA));
  findById(treeAInit, "auto-empty-new-sched")._handlers.click({}, env.createCx());
  viewA.auto.nameInput.set_value("Client A Local Sched");
  viewA.auto.nameInput._emit("change", {}, env.createCx());
  viewA.auto.promptInput.set_value("Check A");
  viewA.auto.promptInput._emit("change", {}, env.createCx());

  const treeANew = renderWithGuard(env, () => automationsMod.renderAutomations(viewA, env.createCx(), env.theme, stateA));
  const localPillA = findById(treeANew, "auto-sched-mach-core:A-local");
  const remotePillA = findById(treeANew, "auto-sched-mach-core:B-remote");
  assert.ok(localPillA, "expected canonical pill id for local core");
  assert.ok(remotePillA, "expected canonical pill id for remote core");
  assert.deepEqual(collectText(localPillA), ["local"]);
  assert.deepEqual(collectText(remotePillA), ["box-b"]);

  localPillA._handlers.click({}, env.createCx());
  const treeASel = renderWithGuard(env, () => automationsMod.renderAutomations(viewA, env.createCx(), env.theme, stateA));
  const canonLabel = findById(treeASel, "auto-sched-mach-canonical");
  assert.ok(canonLabel);
  assert.ok(collectText(canonLabel).join(" ").includes("core:A-local"));

  findById(treeASel, "auto-btn-save")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(postedSchedPayloads[0].machine, "core:A-local");

  // Client B saving "local" emits core:B-remote (distinct from core:A-local)
  const stateB = makeBaseState({
    identityContext: ctxB,
    identityStatus: "ready",
    agentProfiles: [{ slug: "coder", display_name: "Coder", role: "Worker", harness: "claude", model: "sonnet" }],
  });
  const viewB = createView("panel", {}, stateB);
  viewB.client.createWebhook = async (payload) => {
    postedWhPayloads.push(payload);
    return { webhook: { id: "wh-new-b", held_count: 0, ...payload }, secret: "whsec_test_b" };
  };
  const treeBInit = renderWithGuard(env, () => automationsMod.renderAutomations(viewB, env.createCx(), env.theme, stateB));
  findById(treeBInit, "auto-empty-new-webhook")._handlers.click({}, env.createCx());
  viewB.auto.whSlugInput.set_value("hook-b");
  viewB.auto.whSlugInput._emit("change", {}, env.createCx());
  viewB.auto.whNameInput.set_value("Hook B");
  viewB.auto.whNameInput._emit("change", {}, env.createCx());
  const treeBNew = renderWithGuard(env, () => automationsMod.renderAutomations(viewB, env.createCx(), env.theme, stateB));
  findById(treeBNew, "auto-wh-mach-core:B-remote")._handlers.click({}, env.createCx());
  findById(treeBNew, "auto-btn-save")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(postedWhPayloads[0].machine, "core:B-remote");
  assert.notEqual(postedSchedPayloads[0].machine, postedWhPayloads[0].machine);

  // 2. Unresolved legacy automation & webhook render repair state and omit machine on non-machine edits
  const legacyState = makeBaseState({
    identityContext: ctxA,
    identityStatus: "ready",
    agentProfiles: [{ slug: "coder", display_name: "Coder", role: "Worker", harness: "claude", model: "sonnet" }],
    automations: [
      {
        id: "leg-sched",
        name: "Legacy Sched",
        enabled: true,
        schedule_kind: "interval",
        interval_sec: 3600,
        timezone: "UTC",
        target_mode: "persistent",
        agent: "coder",
        machine: "",
        identity_state: "unresolved",
        repair_reasons: ["machine:noncanonical_machine"],
        prompt: "Old check",
      },
    ],
    webhooks: [
      {
        id: "leg-wh",
        slug: "leg-wh",
        name: "Legacy WH",
        enabled: true,
        require_approval: true,
        target_mode: "persistent",
        agent: "coder",
        machine: "",
        identity_state: "unresolved",
        repair_reasons: ["machine:noncanonical_machine"],
        prompt_template: "{{payload}}",
      },
    ],
  });
  const legView = createView("panel", {}, legacyState);
  const legPatches = [];
  legView.client.updateAutomation = async (id, patch) => {
    legPatches.push(patch);
    return { ...legacyState.automations[0], ...patch };
  };
  renderWithGuard(env, () => automationsMod.renderAutomations(legView, env.createCx(), env.theme, legacyState));
  await env.flushSpawns();
  const legTree = renderWithGuard(env, () => automationsMod.renderAutomations(legView, env.createCx(), env.theme, legacyState));
  assert.ok(findById(legTree, "auto-list-sched-unresolved-leg-sched"));
  assert.ok(findById(legTree, "auto-list-wh-unresolved-leg-wh"));
  assert.ok(findById(legTree, "auto-sched-mach-unresolved"));
  legView.auto.promptInput.set_value("Updated prompt only");
  legView.auto.promptInput._emit("change", {}, env.createCx());
  findById(legTree, "auto-btn-save")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(Object.prototype.hasOwnProperty.call(legPatches[0], "machine"), false);

  // 3. TeamClient createAutomation/updateAutomation/createWebhook/updateWebhook normalize via identityContext
  const rawClient = new clientMod.TeamClient();
  Object.assign(rawClient.state, makeBaseState({ identityContext: ctxA, identityStatus: "ready" }));
  const fetchedCalls = [];
  rawClient.configLoaded = true;
  rawClient.hubToken = "tok";
  rawClient.fetchJson = async (url, _tok, opts) => {
    fetchedCalls.push({ url, method: opts.method, body: opts.body });
    return opts.body;
  };

  await rawClient.createAutomation({ name: "S1", agent: "coder", prompt: "p", machine: "local" });
  await rawClient.updateAutomation("a1", { machine: "box-b" });
  await rawClient.createWebhook({ slug: "w1", name: "W1", agent: "coder", machine: "box-b" });
  await rawClient.updateWebhook("w1", { machine: "" });
  assert.equal(fetchedCalls[0].body.machine, "core:A-local");
  assert.equal(fetchedCalls[1].body.machine, "core:B-remote");
  assert.equal(fetchedCalls[2].body.machine, "core:B-remote");
  assert.equal(fetchedCalls[3].body.machine, "");

  await assert.rejects(
    () => rawClient.createAutomation({ name: "Bad", agent: "coder", prompt: "p", machine: "unknown-alias" }),
    (err) => err && err.code === "invalid_identity",
  );
  rawClient.state.identityContext = null;
  rawClient.state.identityStatus = "unavailable";
  await assert.rejects(
    () => rawClient.createWebhook({ slug: "w2", name: "W2", agent: "coder", machine: "local" }),
    (err) => err && err.code === "identity_unavailable",
  );
});

test("85. Automations Studio renders Wave automations, + New Wave, wave fields, and saves kind=wave with zero render set_value()", async () => {
  const env = resetHerdrTestEnv();
  const idCtx = helpersMod.buildIdentityContext(
    { core: { id: "A-local", name: "mac" } },
    { machines: [] },
  );
  const waveAuto = {
    id: "wave-1",
    name: "Epic Delivery Wave",
    kind: "wave",
    epic_id: "herdr-t7i",
    merge_into: "main",
    auto_merge: false,
    max_concurrent_runs: 3,
    enabled: true,
    schedule_kind: "interval",
    schedule_spec: "",
    interval_sec: 3600,
    timezone: "UTC",
    schedule_label: "Wave: herdr-t7i",
    target_mode: "temp",
    agent: "coder",
    team_slug: "",
    machine: "core:A-local",
    project: "alpha",
    repo: "/tmp/repo",
    bypass_permissions: false,
    prompt: "",
    identity_state: "canonical",
  };
  const state = makeBaseState({
    identityContext: idCtx,
    identityStatus: "ready",
    hubFeatures: ["snapshot", "context_rules", "webhooks", "activity", "agents_convert", "wave_automations"],
    automations: [waveAuto],
    agentProfiles: [{ slug: "coder", name: "Coder", harness: "pi", model: "sonnet", role: "Worker" }],
  });
  const view = createView("panel", {}, state);
  let createdBody = null;
  view.client.createAutomation = async (payload) => {
    createdBody = payload;
    return { id: "wave-2", ...payload, schedule_label: `Wave: ${payload.epic_id}` };
  };

  // Initial render schedules hydration cleanly without sync set_value()
  renderWithGuard(env, () => automationsMod.renderAutomations(view, env.createCx(), env.theme, state));
  await env.flushSpawns();
  const tree = renderWithGuard(env, () => automationsMod.renderAutomations(view, env.createCx(), env.theme, state));

  assert.ok(findById(tree, "auto-list-wave-badge-wave-1"), "Wave badge rendered in list");
  assert.ok(findById(tree, "auto-wave-epic-input"), "Wave epic input rendered");
  assert.ok(findById(tree, "auto-wave-merge-into-input"), "Wave merge_into input rendered");
  assert.ok(findById(tree, "auto-wave-max-runs-input"), "Wave max concurrent runs input rendered");
  assert.ok(findById(tree, "auto-wave-auto-merge"), "Wave auto-merge checkbox rendered");
  assert.equal(findById(tree, "auto-sched-interval-input"), null, "Interval box hidden in wave mode");

  // Every clickable element in wave view has a descriptive tooltip
  let visitedClickables = 0;
  const missingTooltips = [];
  const stack = [tree];
  while (stack.length > 0) {
    const cur = stack.pop();
    if (!cur || typeof cur !== "object") continue;
    if (typeof cur._handlers?.click === "function") {
      visitedClickables += 1;
      const tips = (cur._calls || []).filter(([m]) => m === "tooltip");
      const tip = tips.length ? tips[tips.length - 1][1]?.[0] : "";
      if (!String(tip || "").trim()) missingTooltips.push(cur._id || cur.tag || "(no-id)");
    }
    for (const ch of cur._children || []) stack.push(ch);
  }
  assert.ok(visitedClickables > 0, "Expected clickable elements in Automations wave view");
  assert.deepEqual(missingTooltips, []);

  // Switch to + New Wave via dropdown, fill epic & save
  view.auto.newMenuOpen = true;
  const openTree = renderWithGuard(env, () => automationsMod.renderAutomations(view, env.createCx(), env.theme, state));
  const newWaveOpt = findById(openTree, "auto-new-dropdown-item-new-wave");
  assert.ok(newWaveOpt, "+ New Wave option present in dropdown");
  newWaveOpt._handlers.click({}, env.createCx());

  view.auto.nameVal = "Created Wave";
  view.auto.epicIdVal = "epic-42";
  view.auto.mergeIntoVal = "main";
  view.auto.maxRunsVal = "4";
  view.auto.autoMerge = true;
  view.auto.target.machine = "core:A-local";
  const newTree = renderWithGuard(env, () => automationsMod.renderAutomations(view, env.createCx(), env.theme, state));
  const saveBtn = findById(newTree, "auto-btn-save");
  saveBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();

  assert.ok(createdBody);
  assert.equal(createdBody.kind, "wave");
  assert.equal(createdBody.epic_id, "epic-42");
  assert.equal(createdBody.merge_into, "main");
  assert.equal(createdBody.auto_merge, true);
  assert.equal(createdBody.max_concurrent_runs, 4);
  assert.equal(createdBody.machine, "core:A-local");
});
