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

test("58. Mod editors capture target id/isNew before spawn, guard awaits with monotonic loadSeq, and read fresh snapshots on delete", async () => {
  const env = resetHerdrTestEnv({
    terminals: [{ address: "t1", name: "t1", machine: "local", cwd: "/tmp/p", state: "live", labels: {} }],
  });
  const tick = () => env.createCx().sleep(0);
  const deferred = () => {
    let resolve;
    let reject;
    const promise = new Promise((res, rej) => {
      resolve = res;
      reject = rej;
    });
    return { promise, resolve, reject };
  };

  // --- Part A: Agents Studio Raw Markdown Save (existing & new), State Tabs, and Delete ---
  const agentA = {
    slug: "agent-a",
    display_name: "Agent A",
    harness: "claude",
    model: "sonnet",
    role: "Implementer",
    markdown: "---\nslug: agent-a\nname: Agent A\nharness: claude\nmodel: sonnet\nrole: Implementer\n---\n\nOriginal A.\n",
  };
  const agentB = {
    slug: "agent-b",
    display_name: "Agent B",
    harness: "claude",
    model: "haiku",
    role: "Reviewer",
    markdown: "---\nslug: agent-b\nname: Agent B\nharness: claude\nmodel: haiku\nrole: Reviewer\n---\n\nOriginal B.\n",
  };
  const agentC = {
    slug: "agent-c",
    display_name: "Agent C",
    harness: "codex",
    model: "gpt-5.3-codex",
    role: "Tester",
    markdown: "---\nslug: agent-c\nname: Agent C\nharness: codex\nmodel: gpt-5.3-codex\nrole: Tester\n---\n\nOriginal C.\n",
  };

  const agentState = makeBaseState({
    agentProfiles: [agentA, agentB],
    agentStates: [
      { agent: "agent-a", scope: "global", handoff_md: "Handoff A global", memory_md: "Memory A global" },
      { agent: "agent-a", scope: "proj-x", handoff_md: "Handoff A proj-x", memory_md: "" },
      { agent: "agent-b", scope: "global", handoff_md: "Handoff B global", memory_md: "" },
    ],
    beads: [{ id: "b-1", title: "Bead 1", status: "open", project: "proj-x" }],
  });

  const stView = createView("panel", { role: "panel" }, agentState);
  studioMod.initStudioState(stView);
  agentEdMod.initAgentEditorState(stView, "agent");

  // Initial render hydrates agent-a
  renderWithGuard(env, () => studioMod.renderAgentsStudio(stView, env.createCx(), env.theme, agentState));
  await env.flushSpawns();
  assert.equal(stView.agentEd.slug, "agent-a");

  // Switch to Raw Markdown mode on agent-a
  let stTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(stView, env.createCx(), env.theme, agentState));
  findById(stTree, "agent-ed-mode-raw")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(stView.agentEd.mode, "raw");

  // Edit agent-a markdown and click Save while convertAgentProfile is deferred
  const editedMdA = "---\nslug: agent-a\nname: Agent A\nharness: claude\nmodel: sonnet\nrole: Implementer\n---\n\nUpdated A.\n";
  stView.agentEd.rawEditor.set_value(editedMdA);
  stView.agentEd.rawEditor._emit("change", {}, env.createCx());

  const convDef1 = deferred();
  const saveCalls = [];
  stView.client.convertAgentProfile = () => convDef1.promise;
  stView.client.saveAgentProfile = async (slug, payload) => {
    saveCalls.push({ slug, payload });
    return { ...agentA, slug, markdown: payload.markdown || agentA.markdown };
  };

  stTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(stView, env.createCx(), env.theme, agentState));
  findById(stTree, "agent-ed-save")._handlers.click({}, env.createCx());
  await tick();
  assert.equal(stView.agentEd.busy, true);

  // Switch selection to agent-b while convertAgentProfile is still in flight
  findById(stTree, "studio-agent-card-agent-b")._handlers.click({}, env.createCx());
  assert.equal(stView.agentEd.slug, "agent-b");
  assert.equal(stView.agentEd.busy, false);
  assert.equal(stView.studio.selectedAgentSlug, "agent-b");
  const agentBMdBefore = stView.agentEd.rawMarkdownVal;

  // Now resolve convertAgentProfile for agent-a
  convDef1.resolve({ profile: { slug: "agent-a" } });
  await env.flushSpawns();

  // Must save agent-a (NOT agent-b!) and leave agent-b untouched
  assert.equal(saveCalls.length, 1);
  assert.equal(saveCalls[0].slug, "agent-a");
  assert.equal(saveCalls[0].payload.markdown, editedMdA);
  assert.equal(stView.agentEd.slug, "agent-b");
  assert.equal(stView.studio.selectedAgentSlug, "agent-b");
  assert.equal(stView.agentEd.rawMarkdownVal, agentBMdBefore);
  assert.equal(stView.agentEd.status, "");
  assert.equal(stView.agentEd.error, "");
  assert.equal(stView.agentEd.busy, false);

  // Creating a NEW agent in Raw mode and switching to agent-b during convert must save the new slug (NOT agent-b!)
  saveCalls.length = 0;
  stTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(stView, env.createCx(), env.theme, agentState));
  findById(stTree, "studio-btn-new-agent")._handlers.click({}, env.createCx());
  assert.equal(stView.agentEd.isNew, true);
  stView.agentEd.slugInput.set_value("new-raw");
  stView.agentEd.slugInput._emit("change", {}, env.createCx());
  stView.agentEd.displayNameInput.set_value("New Raw");
  stView.agentEd.displayNameInput._emit("change", {}, env.createCx());
  stTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(stView, env.createCx(), env.theme, agentState));
  const convToRaw = deferred();
  stView.client.convertAgentProfile = () => convToRaw.promise;
  findById(stTree, "agent-ed-mode-raw")._handlers.click({}, env.createCx());
  convToRaw.resolve({ markdown: "---\nslug: new-raw\nname: New Raw\n---\n\nNew body.\n" });
  await env.flushSpawns();
  const newRawMd = "---\nslug: new-raw\nname: New Raw\n---\n\nNew body edited.\n";
  stView.agentEd.rawEditor.set_value(newRawMd);
  stView.agentEd.rawEditor._emit("change", {}, env.createCx());

  const convNewDef = deferred();
  stView.client.convertAgentProfile = () => convNewDef.promise;
  stTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(stView, env.createCx(), env.theme, agentState));
  findById(stTree, "agent-ed-save")._handlers.click({}, env.createCx());
  await tick();

  // Switch to agent-b while convert is in flight
  findById(stTree, "studio-agent-card-agent-b")._handlers.click({}, env.createCx());
  assert.equal(stView.agentEd.isNew, false);
  assert.equal(stView.agentEd.slug, "agent-b");

  convNewDef.resolve({ profile: { slug: "new-raw" } });
  await env.flushSpawns();
  assert.equal(saveCalls.length, 1);
  assert.equal(saveCalls[0].slug, "new-raw", "isNew captured before spawn must prevent overwriting agent-b");
  assert.equal(saveCalls[0].payload.markdown, newRawMd);
  assert.equal(stView.agentEd.slug, "agent-b");
  assert.equal(stView.agentEd.status, "");

  // Memory tab save: switching selected agent while saveAgentState is in flight leaves new agent untouched
  stTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(stView, env.createCx(), env.theme, agentState));
  findById(stTree, "studio-agent-card-agent-a")._handlers.click({}, env.createCx());
  assert.equal(findById(stTree, "agent-ed-mode-handoff"), null, "Handoff tab must not exist");
  findById(stTree, "agent-ed-mode-memory")._handlers.click({}, env.createCx());
  stTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(stView, env.createCx(), env.theme, agentState));
  await env.flushSpawns();
  stView.agentEd.memoryEditor.set_value("Updated global memory A");
  stView.agentEd.memoryEditor._emit("change", {}, env.createCx());
  const stateDef = deferred();
  const stateSaveCalls = [];
  stView.client.saveAgentState = (slug, body) => {
    stateSaveCalls.push({ slug, body });
    return stateDef.promise;
  };
  stTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(stView, env.createCx(), env.theme, agentState));
  findById(stTree, "agent-ed-save-state")._handlers.click({}, env.createCx());
  await tick();
  assert.equal(stView.agentEd.busy, true);

  // Switch to agent-b while saveAgentState is in flight
  findById(stTree, "studio-agent-card-agent-b")._handlers.click({}, env.createCx());
  assert.equal(stView.agentEd.slug, "agent-b");
  assert.equal(stView.agentEd.busy, false);

  stateDef.resolve({ agent: "agent-a", scope: "global", memory_md: "Updated global memory A" });
  await env.flushSpawns();
  assert.equal(stateSaveCalls.length, 1);
  assert.equal(stateSaveCalls[0].slug, "agent-a");
  assert.equal(stateSaveCalls[0].body.project, "global");
  assert.equal(stView.agentEd.slug, "agent-b");
  assert.equal(stView.agentEd.status, "");

  // Delete agent: switching away mid-delete keeps new selection; staying uses fresh snapshot()
  findById(stTree, "agent-ed-mode-form")._handlers.click({}, env.createCx());
  stTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(stView, env.createCx(), env.theme, agentState));
  const delDef1 = deferred();
  stView.client.deleteAgentProfile = () => delDef1.promise;
  findById(stTree, "agent-ed-delete")._handlers.click({}, env.createCx());
  stTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(stView, env.createCx(), env.theme, agentState));
  findById(stTree, "agent-ed-delete")._handlers.click({}, env.createCx());
  await tick();
  findById(stTree, "studio-agent-card-agent-b")._handlers.click({}, env.createCx());
  delDef1.resolve({ ok: true });
  await env.flushSpawns();
  assert.equal(stView.agentEd.slug, "agent-b", "switching away during delete must not yank selection");

  // Stay on agent-b during delete when client.snapshot() has added agent-c
  const delDef2 = deferred();
  stView.client.deleteAgentProfile = async () => {
    await delDef2.promise;
    stView.client.state.agentProfiles = [agentC];
    return { ok: true };
  };
  stTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(stView, env.createCx(), env.theme, agentState));
  findById(stTree, "agent-ed-delete")._handlers.click({}, env.createCx());
  stTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(stView, env.createCx(), env.theme, agentState));
  findById(stTree, "agent-ed-delete")._handlers.click({}, env.createCx());
  delDef2.resolve();
  await env.flushSpawns();
  assert.equal(stView.agentEd.slug, "agent-c", "delete onDeleted must read fresh client.snapshot()");

  // --- Part B: Automations (Schedule, Rule, Webhook, Rotate, Run Now, Delete) ---
  const sched1 = { id: "sched-1", name: "Sched One", enabled: true, schedule_kind: "interval", interval_sec: 3600, target_mode: "temp", agent: "agent-a", prompt: "Prompt 1" };
  const sched2 = { id: "sched-2", name: "Sched Two", enabled: true, schedule_kind: "interval", interval_sec: 1800, target_mode: "temp", agent: "agent-b", prompt: "Prompt 2" };
  const rule1 = { id: "rule-1", name: "Rule One", enabled: true, scope_type: "global", scope_value: "", priority: 10, body: "Body 1" };
  const rule2 = { id: "rule-2", name: "Rule Two", enabled: true, scope_type: "global", scope_value: "", priority: 20, body: "Body 2" };
  const wh1 = { id: "wh-1", slug: "hook-one", name: "Hook One", enabled: true, require_approval: true, target_mode: "persistent", agent: "agent-a", prompt_template: "T1" };
  const wh2 = { id: "wh-2", slug: "hook-two", name: "Hook Two", enabled: true, require_approval: true, target_mode: "persistent", agent: "agent-b", prompt_template: "T2" };

  const autoState = makeBaseState({
    agentProfiles: [agentA, agentB],
    automations: [sched1, sched2],
    contextRules: [rule1, rule2],
    webhooks: [wh1, wh2],
  });
  const auView = createView("panel", { role: "panel" }, autoState);
  automationsMod.initAutomationsState(auView);
  renderWithGuard(env, () => automationsMod.renderAutomations(auView, env.createCx(), env.theme, autoState));
  await env.flushSpawns();
  assert.equal(auView.auto.selectedId, "sched-1");

  // Edit sched-1, save, and switch to sched-2 while updateAutomation is in flight
  auView.auto.nameInput.set_value("Sched One Edited");
  auView.auto.nameInput._emit("change", {}, env.createCx());
  const updSchedDef = deferred();
  const schedCalls = [];
  auView.client.updateAutomation = (id, patch) => {
    schedCalls.push({ id, patch });
    return updSchedDef.promise;
  };
  let auTree = renderWithGuard(env, () => automationsMod.renderAutomations(auView, env.createCx(), env.theme, autoState));
  findById(auTree, "auto-btn-save")._handlers.click({}, env.createCx());
  await tick();
  findById(auTree, "auto-list-sched-sched-2")._handlers.click({}, env.createCx());
  assert.equal(auView.auto.selectedId, "sched-2");
  assert.equal(auView.auto.nameVal, "Sched Two");
  assert.equal(auView.auto.busy, false);

  updSchedDef.resolve({ ...sched1, name: "Sched One Edited" });
  await env.flushSpawns();
  assert.equal(schedCalls.length, 1);
  assert.equal(schedCalls[0].id, "sched-1");
  assert.equal(schedCalls[0].patch.name, "Sched One Edited");
  assert.equal(auView.auto.selectedId, "sched-2");
  assert.equal(auView.auto.nameVal, "Sched Two");
  assert.equal(auView.auto.status, "");

  // Rule save + switch to rule-2 mid-save
  findById(auTree, "auto-list-rule-rule-1")._handlers.click({}, env.createCx());
  auView.auto.ruleNameInput.set_value("Rule One Edited");
  auView.auto.ruleNameInput._emit("change", {}, env.createCx());
  const updRuleDef = deferred();
  const ruleCalls = [];
  auView.client.updateContextRule = (id, patch) => {
    ruleCalls.push({ id, patch });
    return updRuleDef.promise;
  };
  auTree = renderWithGuard(env, () => automationsMod.renderAutomations(auView, env.createCx(), env.theme, autoState));
  findById(auTree, "auto-btn-save")._handlers.click({}, env.createCx());
  await tick();
  findById(auTree, "auto-list-rule-rule-2")._handlers.click({}, env.createCx());
  updRuleDef.resolve({ ...rule1, name: "Rule One Edited" });
  await env.flushSpawns();
  assert.equal(ruleCalls.length, 1);
  assert.equal(ruleCalls[0].id, "rule-1");
  assert.equal(auView.auto.selectedId, "rule-2");
  assert.equal(auView.auto.ruleNameVal, "Rule Two");
  assert.equal(auView.auto.status, "");

  // Webhook create + switch to wh-1 mid-create must NOT leak revealedSecret or jump selection back
  findById(auTree, "auto-new-dropdown")._handlers.click({}, env.createCx());
  auTree = renderWithGuard(env, () => automationsMod.renderAutomations(auView, env.createCx(), env.theme, autoState));
  findById(auTree, "auto-new-dropdown-item-new-webhook")._handlers.click({}, env.createCx());
  auView.auto.whSlugInput.set_value("new-wh");
  auView.auto.whSlugInput._emit("change", {}, env.createCx());
  auView.auto.whNameInput.set_value("New Webhook");
  auView.auto.whNameInput._emit("change", {}, env.createCx());
  const createWhDef = deferred();
  const whCreateCalls = [];
  auView.client.createWebhook = (payload) => {
    whCreateCalls.push(payload);
    return createWhDef.promise;
  };
  auTree = renderWithGuard(env, () => automationsMod.renderAutomations(auView, env.createCx(), env.theme, autoState));
  findById(auTree, "auto-btn-save")._handlers.click({}, env.createCx());
  await tick();
  findById(auTree, "auto-list-wh-wh-1")._handlers.click({}, env.createCx());
  createWhDef.resolve({ webhook: { ...wh1, id: "wh-new", slug: "new-wh", name: "New Webhook" }, secret: "sec-new" });
  await env.flushSpawns();
  assert.equal(whCreateCalls.length, 1);
  assert.equal(whCreateCalls[0].slug, "new-wh");
  assert.equal(auView.auto.selectedId, "wh-1");
  assert.equal(auView.auto.revealedSecret, "");

  // Webhook rotate secret + switch to wh-2 mid-rotate
  const rotDef = deferred();
  const rotCalls = [];
  auView.client.rotateWebhookSecret = (id) => {
    rotCalls.push(id);
    return rotDef.promise;
  };
  auTree = renderWithGuard(env, () => automationsMod.renderAutomations(auView, env.createCx(), env.theme, autoState));
  findById(auTree, "auto-btn-rotate-secret")._handlers.click({}, env.createCx());
  await tick();
  findById(auTree, "auto-list-wh-wh-2")._handlers.click({}, env.createCx());
  rotDef.resolve({ webhook: wh1, secret: "sec-rotated" });
  await env.flushSpawns();
  assert.deepEqual(rotCalls, ["wh-1"]);
  assert.equal(auView.auto.selectedId, "wh-2");
  assert.equal(auView.auto.revealedSecret, "");

  // Run now + switch to sched-2 mid-run
  findById(auTree, "auto-list-sched-sched-1")._handlers.click({}, env.createCx());
  auTree = renderWithGuard(env, () => automationsMod.renderAutomations(auView, env.createCx(), env.theme, autoState));
  const runNowDef = deferred();
  const runNowCalls = [];
  auView.client.runAutomation = (id) => {
    runNowCalls.push(id);
    return runNowDef.promise;
  };
  findById(auTree, "auto-btn-run-now")._handlers.click({}, env.createCx());
  await tick();
  findById(auTree, "auto-list-sched-sched-2")._handlers.click({}, env.createCx());
  runNowDef.resolve({ status: "ok" });
  await env.flushSpawns();
  assert.deepEqual(runNowCalls, ["sched-1"]);
  assert.equal(auView.auto.selectedId, "sched-2");
  assert.equal(auView.auto.status, "");

  // Delete automation reads fresh snapshot()
  findById(auTree, "auto-list-sched-sched-1")._handlers.click({}, env.createCx());
  auTree = renderWithGuard(env, () => automationsMod.renderAutomations(auView, env.createCx(), env.theme, autoState));
  const delAutoDef = deferred();
  auView.client.deleteAutomation = async () => {
    await delAutoDef.promise;
    auView.client.state.automations = [{ id: "sched-3", name: "Sched Fresh", enabled: true, schedule_kind: "interval", interval_sec: 900, target_mode: "temp", agent: "agent-a", prompt: "Prompt 3" }];
    return { ok: true };
  };
  findById(auTree, "auto-btn-delete")._handlers.click({}, env.createCx());
  auTree = renderWithGuard(env, () => automationsMod.renderAutomations(auView, env.createCx(), env.theme, autoState));
  findById(auTree, "auto-btn-delete")._handlers.click({}, env.createCx());
  delAutoDef.resolve();
  await env.flushSpawns();
  assert.equal(auView.auto.selectedId, "sched-3", "deleteSelected must read fresh client.snapshot()");

  // --- Part C: Teams Studio Save & Delete ---
  const teamA = {
    slug: "team-a",
    name: "Team A",
    launch_mode: "lead",
    lead: "agent-a",
    members: [{ agent: "agent-a", role: "Lead", count: 1, auto_spawn: true }],
  };
  const teamB = {
    slug: "team-b",
    name: "Team B",
    launch_mode: "team",
    lead: "agent-b",
    members: [{ agent: "agent-b", role: "Reviewer", count: 1, auto_spawn: false }],
  };
  const teamC = {
    slug: "team-c",
    name: "Team C",
    launch_mode: "lead",
    lead: "agent-c",
    members: [{ agent: "agent-c", role: "Tester", count: 1, auto_spawn: true }],
  };

  const tmState = makeBaseState({
    agentProfiles: [agentA, agentB, agentC],
    teams: [teamA, teamB],
  });
  const tmView = createView("panel", { role: "panel" }, tmState);
  studioMod.initStudioState(tmView);
  agentEdMod.initAgentEditorState(tmView, "agent");
  env.sharedMap.set("team.studioTab", "teams");

  renderWithGuard(env, () => studioMod.renderAgentsStudio(tmView, env.createCx(), env.theme, tmState));
  await env.flushSpawns();
  assert.equal(tmView.studio.teamSlug, "team-a");

  tmView.studio.teamNameInput.set_value("Team A Edited");
  tmView.studio.teamNameInput._emit("change", {}, env.createCx());
  const saveTeamDef = deferred();
  const teamSaveCalls = [];
  tmView.client.saveTeamPreset = (payload) => {
    teamSaveCalls.push(payload);
    return saveTeamDef.promise;
  };
  let tmTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(tmView, env.createCx(), env.theme, tmState));
  findById(tmTree, "studio-team-save")._handlers.click({}, env.createCx());
  await tick();
  assert.equal(tmView.studio.teamBusy, true);

  // Switch to team-b while saveTeamPreset is in flight
  findById(tmTree, "studio-team-card-team-b")._handlers.click({}, env.createCx());
  assert.equal(tmView.studio.teamSlug, "team-b");
  assert.equal(tmView.studio.teamNameVal, "Team B");
  assert.equal(tmView.studio.teamBusy, false);

  saveTeamDef.resolve({ ...teamA, name: "Team A Edited" });
  await env.flushSpawns();
  assert.equal(teamSaveCalls.length, 1);
  assert.equal(teamSaveCalls[0].slug, "team-a");
  assert.equal(teamSaveCalls[0].name, "Team A Edited");
  assert.equal(tmView.studio.teamSlug, "team-b");
  assert.equal(tmView.studio.teamNameVal, "Team B");
  assert.equal(tmView.studio.teamStatus, "");

  // Delete team-b reads fresh snapshot() when team-c was added during delete
  const delTeamDef = deferred();
  tmView.client.deleteTeamPreset = async () => {
    await delTeamDef.promise;
    tmView.client.state.teams = [teamC];
    return { ok: true };
  };
  tmTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(tmView, env.createCx(), env.theme, tmState));
  findById(tmTree, "studio-team-delete")._handlers.click({}, env.createCx());
  tmTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(tmView, env.createCx(), env.theme, tmState));
  findById(tmTree, "studio-team-delete")._handlers.click({}, env.createCx());
  delTeamDef.resolve();
  await env.flushSpawns();
  assert.equal(tmView.studio.teamSlug, "team-c", "deleteTeam must read fresh client.snapshot().teams");
});

test("76. Summarized agent_state in snapshot: TeamClient, Memory, and Agent Editor lazy-fetch full text", async () => {
  const env = resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  const fetchCalls = [];
  const fullMemoryV1 = "FULL MEMORY CONTENT V1 " + "Y".repeat(300);
  const fullMemoryV2 = "FULL MEMORY CONTENT V2 " + "Z".repeat(300);

  let serverUpdatedAt = "2026-05-01T00:00:00Z";
  let failGetAgentState = false;

  globalThis.fetch = async (url, _init = {}) => {
    const u = String(url);
    fetchCalls.push(u);
    if (u.includes("/agent-state/coder")) {
      if (failGetAgentState) {
        return { ok: false, status: 500, async text() { return JSON.stringify({ detail: "boom" }); } };
      }
      return {
        ok: true,
        status: 200,
        async text() {
          return JSON.stringify({
            scope: "global",
            agent: "coder",
            memory_md: serverUpdatedAt === "2026-05-01T00:00:00Z" ? fullMemoryV1 : fullMemoryV2,
            updated_at: serverUpdatedAt,
          });
        },
      };
    }
    return { ok: true, status: 200, async text() { return JSON.stringify({ items: [] }); } };
  };

  try {
    // 1) applyHubSnapshot handles summarized agent_state and caches fetched full state until updated_at changes
    const tc = new clientMod.TeamClient();
    tc.hubToken = "tok";
    tc.configLoaded = true;
    await tc.applyHubSnapshot({
      api_version: 1,
      features: ["snapshot"],
      agents: [{ slug: "coder", name: "Coder", harness: "claude", model: "sonnet", role: "Worker" }],
      agent_state: [
        {
          scope: "global",
          agent: "coder",
          updated_at: "2026-05-01T00:00:00Z",
          summarized: true,
          has_memory: true,
          memory_chars: fullMemoryV1.length,
          memory_preview: fullMemoryV1.slice(0, 240) + "...",
        },
      ],
    });
    assert.equal(tc.state.agentStates.length, 1);
    assert.equal(tc.state.agentStates[0].summarized, true);

    // findAgentState recognizes summarized global content
    const found = helpersMod.findAgentState(tc.state, "coder", "proj-a");
    assert.equal(found.found, true);
    assert.equal(found.scope, "global");

    // getAgentState populates full text, preserved across subsequent snapshots with same updated_at
    const fetched = await tc.getAgentState("coder", "global");
    assert.equal(fetched.memory_md, fullMemoryV1);
    await tc.applyHubSnapshot({
      api_version: 1,
      features: ["snapshot"],
      agents: [{ slug: "coder", name: "Coder", harness: "claude", model: "sonnet", role: "Worker" }],
      agent_state: [
        {
          scope: "global",
          agent: "coder",
          updated_at: "2026-05-01T00:00:00Z",
          summarized: true,
          has_memory: true,
          memory_chars: fullMemoryV1.length,
          memory_preview: fullMemoryV1.slice(0, 240) + "...",
        },
      ],
    });
    assert.equal(tc.state.agentStates[0].memory_md, fullMemoryV1);

    // When updated_at advances in a later snapshot, summary replaces stale cached full record
    serverUpdatedAt = "2026-05-01T00:05:00Z";
    await tc.applyHubSnapshot({
      api_version: 1,
      features: ["snapshot"],
      agents: [{ slug: "coder", name: "Coder", harness: "claude", model: "sonnet", role: "Worker" }],
      agent_state: [
        {
          scope: "global",
          agent: "coder",
          updated_at: serverUpdatedAt,
          summarized: true,
          has_memory: true,
          memory_chars: fullMemoryV2.length,
          memory_preview: fullMemoryV2.slice(0, 240) + "...",
        },
      ],
    });
    assert.equal(tc.state.agentStates[0].memory_md, undefined);
    assert.equal(tc.state.agentStates[0].summarized, true);

    // 2) Agent Editor in Form mode does NOT fetch /agent-state; switching to Memory lazy-fetches full text
    fetchCalls.length = 0;
    const sumState = makeBaseState({
      agentProfiles: [{ slug: "coder", name: "Coder", harness: "claude", model: "sonnet", role: "Worker" }],
      agentStates: tc.state.agentStates,
    });
    const stView = createView("panel", { role: "panel" }, sumState);
    stView.client.fetchJson = tc.fetchJson.bind(tc);
    stView.client.hubToken = "tok";
    stView.client.configLoaded = true;
    studioMod.initStudioState(stView);
    agentEdMod.initAgentEditorState(stView, "agent");
    env.sharedMap.set("team.studioTab", "agents");

    renderWithGuard(env, () =>
      studioMod.renderAgentsStudio(stView, env.createCx(), env.theme, sumState),
    );
    await env.flushSpawns();
    assert.equal(fetchCalls.filter((u) => u.includes("/agent-state/")).length, 0);

    let stTree = renderWithGuard(env, () =>
      studioMod.renderAgentsStudio(stView, env.createCx(), env.theme, sumState),
    );
    findById(stTree, "agent-ed-mode-memory")._handlers.click({}, env.createCx());
    stTree = renderWithGuard(env, () =>
      studioMod.renderAgentsStudio(stView, env.createCx(), env.theme, sumState),
    );
    await env.flushSpawns();
    assert.equal(fetchCalls.filter((u) => u.includes("/agent-state/coder")).length, 1);
    assert.equal(stView.agentEd.memoryVal, fullMemoryV2);
    assert.equal(stView.agentEd.memoryEditor.value(), fullMemoryV2);

    // 3) Memory view renders summarized agent_state preview and fetches full text on Send
    fetchCalls.length = 0;
    env.terminals = [{ address: "local/t1", name: "t1", state: "live", status: "idle", agent: "pi" }];
    env.focused = { agent: "local/t1" };
    const memView = createView("panel", { role: "panel" }, sumState);
    memView.memory = memoryMod.initMemoryState();
    memView.client.fetchJson = tc.fetchJson.bind(tc);
    memView.client.hubToken = "tok";
    memView.client.configLoaded = true;
    const cliSendCalls = [];
    memView.client.runTeamCli = async (args) => {
      cliSendCalls.push(args);
      return { ok: true, data: {} };
    };
    const memTree = renderWithGuard(env, () =>
      memoryMod.renderMemory(memView, env.createCx(), env.theme, sumState),
    );
    assert.equal(findById(memTree, "mem-send-state-handoff-global-coder"), null, "Memory view must not render handoff card");
    const sendBtn = findById(memTree, "mem-send-state-memory-global-coder");
    assert.ok(sendBtn, "expected summarized role memory card in Memory view");
    sendBtn._handlers.click({}, env.createCx());
    await env.flushSpawns();
    assert.equal(cliSendCalls.length, 1);
    assert.ok(cliSendCalls[0][2].includes(fullMemoryV2), "Memory Send must deliver full memory_md, not preview");

    // 4) Failed getAgentState surfaces inline error and disables Save without overwriting
    failGetAgentState = true;
    const errState = makeBaseState({
      agentProfiles: [{ slug: "coder", name: "Coder", harness: "claude", model: "sonnet", role: "Worker" }],
      agentStates: [
        {
          scope: "global",
          agent: "coder",
          updated_at: "2026-05-01T01:00:00Z",
          summarized: true,
          has_memory: true,
          memory_chars: 500,
          memory_preview: "preview...",
        },
      ],
    });
    const errView = createView("panel", { role: "panel" }, errState);
    errView.client.fetchJson = tc.fetchJson.bind(tc);
    errView.client.hubToken = "tok";
    errView.client.configLoaded = true;
    studioMod.initStudioState(errView);
    agentEdMod.initAgentEditorState(errView, "agent");
    renderWithGuard(env, () =>
      studioMod.renderAgentsStudio(errView, env.createCx(), env.theme, errState),
    );
    await env.flushSpawns();
    errView.agentEd.mode = "memory";
    renderWithGuard(env, () =>
      studioMod.renderAgentsStudio(errView, env.createCx(), env.theme, errState),
    );
    await env.flushSpawns();
    assert.ok(errView.agentEd.stateLoadError, "expected inline error when full state fetch fails");
    const errTree = renderWithGuard(env, () =>
      studioMod.renderAgentsStudio(errView, env.createCx(), env.theme, errState),
    );
    assert.ok(findById(errTree, "agent-ed-state-load-error"));
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("78. Markdown rendering (raw HTML off) with expand, project dropdowns from beads/runs, memory delete confirm, and context-menu Send /exit confirm", async () => {
  const origFetch = globalThis.fetch;
  globalThis.fetch = async () => ({
    ok: false,
    status: 503,
    text: async () => "",
    json: async () => ({}),
  });
  try {
  const env = resetHerdrTestEnv({
    machines: [{ name: "box", layout: "ready" }],
    terminals: [
      {
        address: "local/t1",
        name: "coder",
        state: "live",
        status: "idle",
        labels: { "team.agent": "coder", "team.bead": "bd-md", "team.project": "live-proj" },
      },
    ],
    agents: [{ address: "local/t1", status: "idle", space_name: "Coder" }],
    focused: { terminal: "local/t1" },
  });

  const longDesc = `## Heading\n${"Detail line with **bold** and <script>alert(1)</script>. ".repeat(12)}`;
  const longComment = `Comment **md** with <b>html</b> and code:\n\`\`\`js\nconst x = 1;\n\`\`\`\n${"More text ".repeat(35)}`;
  const longMsg = `Message **md** with <img src=x>:\n${"Log output ".repeat(32)}`;
  const longFailed = `Failed **msg** with <i>tag</i>:\n${"Failure detail ".repeat(22)}`;
  const longMem = `Memory **entry** with <div>raw</div>:\n\`\`\`sh\necho hi\n\`\`\`\n${"Remember this ".repeat(26)}`;

  const state = makeBaseState({
    identityStatus: "ready",
    identityError: "",
    identityContext: makeBaseIdentityCtx("box"),
    agentProfiles: [{ slug: "coder", display_name: "Coder", harness: "claude", model: "sonnet", role: "Impl" }],
    beads: [
      {
        id: "bd-md",
        title: "Markdown bead",
        status: "open",
        priority: 1,
        labels: ["project:finished-bead-proj", "stage:review"],
        description: longDesc,
        comments: [{ id: "c-md", author: "reviewer", text: longComment, created_at: "2026-12-01T10:00:00Z" }],
      },
    ],
    runs: [
      {
        id: "run-fin",
        bead_id: "bd-md",
        agent: "coder",
        project: "finished-run-proj",
        machine: "core:A-local",
        terminal: "core:A-local/t9",
        lead_addr: "human",
        status: "completed",
      },
    ],
    messages: [
      {
        id: "msg-md",
        from_addr: "human",
        to_addr: "core:A-local/t1",
        to_agent: "coder",
        project: "live-proj",
        kind: "request",
        status: "delivered",
        body: longMsg,
        created_at: "2026-12-01T10:01:00Z",
      },
      {
        id: "msg-fail-md",
        from_addr: "human",
        to_addr: "core:A-local/t1",
        to_agent: "coder",
        project: "finished-bead-proj",
        kind: "request",
        status: "failed",
        last_error: "exited",
        body: longFailed,
        created_at: "2026-12-01T10:02:00Z",
      },
    ],
    memories: [{ key: "arch-notes", content: longMem, updated_at: "2026-12-01T10:03:00Z" }],
    notes: [{ id: "note-1", agent: "coder", kind: "note", title: "Note 1", body: "Short **note**", created_at: "2026-12-01T10:04:00Z" }],
  });

  const hasRawHtmlFalse = (tv) =>
    Boolean(tv && tv.tag === "TextView" && tv._props?.mode === "markdown" &&
      (tv._calls || []).some(([m, a]) => m === "raw_html" && a[0] === false));

  // 1. Bead Detail: description & comment render TextView.markdown with raw_html(false) and Show more/Show less toggle
  env.props = { role: "overlay", overlay: "ov-md", overlayKind: "bead-detail", beadId: "bd-md" };
  const bdView = createView("overlay", env.props, state);
  const bdTree1 = renderWithGuard(env, () => panelsMod.renderOverlay(bdView, env.createCx(), env.theme, state));
  const bdDescTv1 = findById(bdTree1, "ov-bead-desc-md-bd-md");
  const bdComTv1 = findById(bdTree1, "ov-bead-comment-md-bd-md-c-md");
  assert.ok(hasRawHtmlFalse(bdDescTv1), "bead detail description must use TextView.markdown with raw_html(false)");
  assert.ok(hasRawHtmlFalse(bdComTv1), "bead detail comment must use TextView.markdown with raw_html(false)");
  assert.ok(bdDescTv1._props.text.length < longDesc.length, "long bead description should start collapsed");
  assert.ok(bdComTv1._props.text.length < longComment.length, "long bead comment should start collapsed");
  findById(bdTree1, "ov-bead-desc-md-bd-md-toggle")._handlers.click({}, env.createCx());
  findById(bdTree1, "ov-bead-comment-md-bd-md-c-md-toggle")._handlers.click({}, env.createCx());
  const bdTree2 = renderWithGuard(env, () => panelsMod.renderOverlay(bdView, env.createCx(), env.theme, state));
  assert.equal(findById(bdTree2, "ov-bead-desc-md-bd-md")._props.text, longDesc);
  assert.equal(findById(bdTree2, "ov-bead-comment-md-bd-md-c-md")._props.text, longComment);

  // 2. Room Bead Drawer: description & comment render TextView.markdown with raw_html(false) and expand
  const drawerView = createView("room-drawer", {}, state);
  drawerView.drawerBeadId = "bd-md";
  drawerView.drawerBeadDetail = state.beads[0];
  const drTree1 = renderWithGuard(env, () =>
    roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
  );
  const drDescTv1 = findById(drTree1, "room-drawer-desc-md-bd-md");
  const drComTv1 = findById(drTree1, "room-comment-md-bd-md-c-md");
  assert.ok(hasRawHtmlFalse(drDescTv1));
  assert.ok(hasRawHtmlFalse(drComTv1));
  assert.ok(drDescTv1._props.text.length < longDesc.length);
  findById(drTree1, "room-drawer-desc-md-bd-md-toggle")._handlers.click({}, env.createCx());
  const drTree2 = renderWithGuard(env, () =>
    roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
  );
  assert.equal(findById(drTree2, "room-drawer-desc-md-bd-md")._props.text, longDesc);

  // 3. Inbox messages & failed messages render TextView.markdown with raw_html(false) and expand
  const panelView = createView("panel", {}, state);
  const ibTree1 = renderWithGuard(env, () => inboxMod.renderInbox(panelView, env.createCx(), env.theme, state));
  const msgTv1 = findById(ibTree1, "inbox-msg-md-msg-md");
  const failTv1 = findById(ibTree1, "inbox-failed-msg-md-msg-fail-md");
  assert.ok(hasRawHtmlFalse(msgTv1));
  assert.ok(hasRawHtmlFalse(failTv1));
  assert.ok(msgTv1._props.text.length < longMsg.length);
  assert.ok(failTv1._props.text.length < longFailed.length);
  findById(ibTree1, "inbox-msg-md-msg-md-toggle")._handlers.click({}, env.createCx());
  findById(ibTree1, "inbox-failed-msg-md-msg-fail-md-toggle")._handlers.click({}, env.createCx());
  const ibTree2 = renderWithGuard(env, () => inboxMod.renderInbox(panelView, env.createCx(), env.theme, state));
  assert.equal(findById(ibTree2, "inbox-msg-md-msg-md")._props.text, longMsg);
  assert.equal(findById(ibTree2, "inbox-failed-msg-md-msg-fail-md")._props.text, longFailed);

  // 4. Memory: TextView.markdown (raw_html false) + expand toggle + two-step delete confirmation
  const memTree1 = renderWithGuard(env, () => panelsMod.renderMemory(panelView, env.createCx(), env.theme, state));
  const memTv1 = findById(memTree1, "memory-md-bd-arch-notes-0");
  assert.ok(hasRawHtmlFalse(memTv1));
  assert.ok(memTv1._props.text.length < longMem.length);
  assert.equal((memTv1._props.text.match(/```/g) || []).length % 2, 0, "truncated markdown preview should close open code fences");
  findById(memTree1, "memory-md-bd-arch-notes-0-toggle")._handlers.click({}, env.createCx());
  const memTree2 = renderWithGuard(env, () => panelsMod.renderMemory(panelView, env.createCx(), env.theme, state));
  assert.equal(findById(memTree2, "memory-md-bd-arch-notes-0")._props.text, longMem);
  assert.ok(collectText(findById(memTree2, "memory-md-bd-arch-notes-0-toggle")).includes("Show less"));

  const deleteCalls = [];
  panelView.client.deleteMemory = async (key) => { deleteCalls.push({ kind: "bd", key }); };
  panelView.client.deleteNote = async (id) => { deleteCalls.push({ kind: "note", id }); };
  findById(memTree2, "mem-del-bd-arch-notes-0")._handlers.click({}, env.createCx());
  assert.equal(deleteCalls.length, 0, "first click on memory Delete must arm confirm, not delete immediately");
  assert.equal(panelView.memory.confirmDeleteUid, "bd-arch-notes-0");
  const memArmed = renderWithGuard(env, () => panelsMod.renderMemory(panelView, env.createCx(), env.theme, state));
  assert.equal(collectText(findById(memArmed, "mem-del-bd-arch-notes-0")).join(""), "Confirm delete");
  findById(memArmed, "mem-del-cancel-bd-arch-notes-0")._handlers.click({}, env.createCx());
  assert.equal(panelView.memory.confirmDeleteUid, "");
  assert.equal(deleteCalls.length, 0);
  findById(memArmed, "mem-del-bd-arch-notes-0")._handlers.click({}, env.createCx());
  const memArmed2 = renderWithGuard(env, () => panelsMod.renderMemory(panelView, env.createCx(), env.theme, state));
  findById(memArmed2, "mem-del-bd-arch-notes-0")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(deleteCalls, [{ kind: "bd", key: "arch-notes" }]);

  // 5. Project dropdowns sourced from beads & runs even when zero live agents carry that project
  env.sharedMap.set("team.project", "finished-bead-proj");
  const sbView = createView("sidebar", {}, state);
  sbView.sidebarProjectMenuOpen = true;
  const sbTree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  assert.ok(findById(sbTree, "team-project-dropdown-item-finished-bead-proj"), "Sidebar project dropdown must list bead projects");
  assert.ok(findById(sbTree, "team-project-dropdown-item-finished-run-proj"), "Sidebar project dropdown must list run projects");
  assert.equal(collectText(findById(sbTree, "team-project-dropdown")).join(" ").includes("finished-bead-proj"), true);

  panelView.board.projectMenuOpen = true;
  const bdProjTree = renderWithGuard(env, () => boardMod.renderBoard(panelView, env.createCx(), env.theme, state));
  assert.ok(findById(bdProjTree, "board-project-dropdown-item-finished-bead-proj"), "Board project dropdown must list bead projects");
  assert.ok(findById(bdProjTree, "board-project-dropdown-item-finished-run-proj"), "Board project dropdown must list run projects");
  assert.ok(findById(bdProjTree, "board-card-bd-md"), "Board must keep finished-bead-proj filtered even with no live agents in that project");

  const ibProjTree = renderWithGuard(env, () => inboxMod.renderInbox(panelView, env.createCx(), env.theme, state));
  assert.ok(findById(ibProjTree, "inbox-project-filter-chip"), "Inbox must honor project filter from beads/runs without live agents");
  assert.ok(findById(ibProjTree, "inbox-review-bd-md"));

  panelView.overview.loadedOnce = true;
  panelView.overview.projectMenuOpen = true;
  const ovProjTree = renderWithGuard(env, () => overviewMod.renderOverview(panelView, env.createCx(), env.theme, state));
  assert.ok(findById(ovProjTree, "ov-summary-project-dropdown-item-finished-bead-proj"), "Overview project dropdown must list bead projects");
  assert.ok(findById(ovProjTree, "ov-summary-project-dropdown-item-finished-run-proj"), "Overview project dropdown must list run projects");

  // 6. Context-menu Send /exit opens confirm-agent-exit dialog instead of sending immediately
  env.openOverlayCalls.length = 0;
  env.hcCalls.length = 0;
  env.props = {
    role: "overlay",
    overlay: "ov-agent-menu-exit-test",
    overlayKind: "agent-menu",
    target: { address: "local/t1", displayName: "Coder", beadId: "bd-md", machine: "local" },
    teamChildren: [],
  };
  const menuView = createView("overlay", env.props, state);
  const menuTree = renderWithGuard(env, () => panelsMod.renderOverlay(menuView, env.createCx(), env.theme, state));
  findById(menuTree, "ov-agent-menu-exit")._handlers.click({}, env.createCx());
  assert.equal(env.hcCalls.length, 0, "clicking Send /exit in context menu must not send immediately");
  assert.equal(env.closeOverlayCalls.at(-1).id, "ov-agent-menu-exit-test");
  const confirmOv = env.openOverlayCalls.at(-1);
  assert.equal(confirmOv.props.overlayKind, "confirm-agent-exit");

  env.props = { ...confirmOv.props, overlay: "ov-confirm-agent-exit" };
  const confirmView = createView("overlay", env.props, state);
  confirmView.client.logMessage = async () => null;
  confirmView.bumpRefresh = () => {};
  const confirmTree = renderWithGuard(env, () => panelsMod.renderOverlay(confirmView, env.createCx(), env.theme, state));
  assert.match(collectText(confirmTree).join(" "), /Sends raw \/exit to Coder \(local\/t1\)/);
  findById(confirmTree, "ov-agent-exit-cancel")._handlers.click({}, env.createCx());
  assert.equal(env.hcCalls.length, 0);
  assert.equal(env.closeOverlayCalls.at(-1).id, "ov-confirm-agent-exit");

  // Confirming sends /exit via hc send and closes on success; stays open with error on failure
  env.hcImpl = async () => ({ code: 1, stdout: "", stderr: "pane busy" });
  findById(confirmTree, "ov-agent-exit-confirm")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(env.hcCalls.length, 1);
  assert.deepEqual(env.hcCalls[0].args, ["send", "--", "local/t1", "/exit"]);
  const confirmErrTree = renderWithGuard(env, () => panelsMod.renderOverlay(confirmView, env.createCx(), env.theme, state));
  assert.match(collectText(findById(confirmErrTree, "ov-agent-exit-error")).join(""), /pane busy/);

  env.hcImpl = async () => ({ code: 0, stdout: "", stderr: "" });
  findById(confirmErrTree, "ov-agent-exit-confirm")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(env.closeOverlayCalls.at(-1).id, "ov-confirm-agent-exit");
  } finally {
    globalThis.fetch = origFetch;
  }
});
