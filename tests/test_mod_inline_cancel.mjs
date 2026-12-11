import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  agentEdMod,
  studioMod,
  roomMod,
  automationsMod,
  uiMod,
  findById,
  collectText,
  assertNonEchoTooltips,
  makeBaseState,
  createView,
  renderWithGuard,
} from "./_mod_test_helpers.mjs";

test("ui.cancelBtn renders Cancel and Discard? states with non-echo tooltips and disabled gating", () => {
  const env = resetHerdrTestEnv();
  const clicks = [];

  const normal = uiMod.cancelBtn(env.theme, "test-cancel", {
    tooltip: "Cancel creating item",
    onClick: () => clicks.push("normal"),
  });
  assert.deepEqual(collectText(normal), ["Cancel"]);
  assert.equal(typeof normal._handlers.click, "function");
  assertNonEchoTooltips(normal, "cancelBtn-normal");
  normal._handlers.click({}, env.createCx());
  assert.deepEqual(clicks, ["normal"]);

  const armed = uiMod.cancelBtn(env.theme, "test-cancel-armed", {
    confirmDiscard: true,
    onClick: () => clicks.push("armed"),
  });
  assert.deepEqual(collectText(armed), ["Discard?"]);
  assertNonEchoTooltips(armed, "cancelBtn-armed");
  const borderCall = armed._calls.find(([m]) => m === "border_color");
  assert.equal(borderCall[1][0], env.theme.blocked, "armed Discard? must use danger/blocked border");

  const disabled = uiMod.cancelBtn(env.theme, "test-cancel-disabled", {
    disabled: true,
    onClick: () => clicks.push("disabled"),
  });
  assert.equal(disabled._handlers.click, undefined, "disabled cancelBtn must not attach click handler");
});

test("Studio New Team: Cancel button presence, busy disable, clean/dirty Discard?, previous team restore, stale hydrator guard, empty list, and tooltips", async () => {
  const env = resetHerdrTestEnv({ props: { role: "panel" } });
  const teamA = {
    slug: "team-a",
    name: "Team Alpha",
    project: "alpha",
    repo: "/work/alpha",
    description: "Alpha team",
    when_to_use: "Alpha work",
    default_machine: "local",
    launch_mode: "lead",
    lead: "planner",
    members: [{ agent: "planner", role: "Lead", count: 1, auto_spawn: true }],
    tags: ["core"],
  };
  const teamB = {
    slug: "team-b",
    name: "Team Beta",
    project: "beta",
    repo: "/work/beta",
    description: "Beta team",
    when_to_use: "Beta work",
    default_machine: "local",
    launch_mode: "team",
    lead: "coder",
    members: [{ agent: "coder", role: "Implementer", count: 1, auto_spawn: false }],
    tags: ["qa"],
  };
  const state = makeBaseState({
    teams: [teamA, teamB],
    agentProfiles: [
      { slug: "planner", display_name: "Planner", role: "Lead", harness: "claude", model: "opus" },
      { slug: "coder", display_name: "Coder", role: "Implementer", harness: "claude", model: "sonnet" },
    ],
  });

  env.sharedMap.set("team.view", "agents");
  env.sharedMap.set("team.studioTab", "teams");
  const view = createView("panel", {}, state);

  // Initial render hydrates team-a; then explicitly select team-b
  renderWithGuard(env, () => studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state));
  await env.flushSpawns();
  let tree = renderWithGuard(env, () => studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state));
  assert.equal(findById(tree, "studio-team-cancel"), null, "Cancel must be absent when teamIsNew is false");

  findById(tree, "studio-team-card-team-b")._handlers.click({}, env.createCx());
  assert.equal(view.studio.teamSlug, "team-b");

  // Click + New team -> Cancel appears
  tree = renderWithGuard(env, () => studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state));
  findById(tree, "studio-btn-new-team")._handlers.click({}, env.createCx());
  assert.equal(view.studio.teamIsNew, true);
  tree = renderWithGuard(env, () => studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state));
  const cancelEl = findById(tree, "studio-team-cancel");
  assert.ok(cancelEl, "Cancel must render when teamIsNew is true");
  assert.deepEqual(collectText(cancelEl), ["Cancel"]);
  assertNonEchoTooltips(tree, "studio-new-team-clean");

  // Disabled while busy
  view.studio.teamBusy = true;
  const busyTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state));
  assert.equal(findById(busyTree, "studio-team-cancel")._handlers.click, undefined, "Cancel must be disabled while teamBusy");
  view.studio.teamBusy = false;

  // Clean cancel restores team-b immediately and clears error/status
  view.studio.teamError = "validation err";
  view.studio.teamStatus = "status note";
  tree = renderWithGuard(env, () => studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state));
  findById(tree, "studio-team-cancel")._handlers.click({}, env.createCx());
  assert.equal(view.studio.teamIsNew, false);
  assert.equal(view.studio.teamSlug, "team-b");
  assert.equal(view.studio.teamNameVal, "Team Beta");
  assert.equal(view.studio.teamError, "");
  assert.equal(view.studio.teamStatus, "");

  // Enter New team again, make dirty -> first click arms Discard?, editing clears arm, second click discards to team-b
  findById(tree, "studio-btn-new-team")._handlers.click({}, env.createCx());
  view.studio.teamNameInput.set_value("Unsaved Team");
  view.studio.teamNameInput._emit("change", {}, env.createCx());
  assert.equal(view.studio.teamDirty, true);

  tree = renderWithGuard(env, () => studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state));
  findById(tree, "studio-team-cancel")._handlers.click({}, env.createCx());
  assert.equal(view.studio.teamIsNew, true, "first click on dirty form must arm Discard?, not cancel");
  assert.equal(view.studio.teamConfirmDiscard, true);

  const armedTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state));
  assert.deepEqual(collectText(findById(armedTree, "studio-team-cancel")), ["Discard?"]);
  assertNonEchoTooltips(armedTree, "studio-new-team-armed");

  // Editing disarms confirmDiscard
  view.studio.teamDescInput.set_value("More edits");
  view.studio.teamDescInput._emit("change", {}, env.createCx());
  assert.equal(view.studio.teamConfirmDiscard, false);

  // Re-arm and confirm discard, with a pending stale hydrator for teamA queued right before Cancel
  tree = renderWithGuard(env, () => studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state));
  findById(tree, "studio-team-cancel")._handlers.click({}, env.createCx());
  assert.equal(view.studio.teamConfirmDiscard, true);

  view.studio._teamHydrator(env.createCx(), view, teamA, false);
  const seqBefore = view.studio.teamLoadSeq;
  tree = renderWithGuard(env, () => studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state));
  findById(tree, "studio-team-cancel")._handlers.click({}, env.createCx());
  assert.ok(view.studio.teamLoadSeq > seqBefore, "Cancel must bump teamLoadSeq");
  await env.flushSpawns();
  assert.equal(view.studio.teamSlug, "team-b", "stale hydrator must not overwrite cancelled/restored selection");
  assert.equal(view.studio.teamDirty, false);
  assert.equal(view.studio.teamConfirmDiscard, false);

  // Empty teams list: clean cancel exits teamIsNew cleanly
  const emptyState = makeBaseState({ teams: [], agentProfiles: state.agentProfiles });
  const emptyView = createView("panel", {}, emptyState);
  let emptyTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(emptyView, env.createCx(), env.theme, emptyState));
  findById(emptyTree, "studio-btn-new-team")._handlers.click({}, env.createCx());
  assert.equal(emptyView.studio.teamIsNew, true);
  emptyTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(emptyView, env.createCx(), env.theme, emptyState));
  findById(emptyTree, "studio-team-cancel")._handlers.click({}, env.createCx());
  assert.equal(emptyView.studio.teamIsNew, false);
  assert.equal(emptyView.studio.teamHasLoaded, false);
  assert.equal(emptyView.studio.teamSlug, "");
});

test("Studio New Agent & Duplicate: Cancel button presence, busy/converting disable, formDirty/rawDirty/memoryDirty Discard?, previous agent restore, stale hydrator guard, and opts.ed isolation", async () => {
  const env = resetHerdrTestEnv({ props: { role: "panel" } });
  const agentA = {
    slug: "agent-a",
    display_name: "Agent Alpha",
    harness: "claude",
    model: "sonnet",
    role: "Implementer",
    markdown: "---\nslug: agent-a\nname: Agent Alpha\nharness: claude\nmodel: sonnet\nrole: Implementer\n---\n\nAlpha body.\n",
  };
  const agentB = {
    slug: "agent-b",
    display_name: "Agent Beta",
    harness: "codex",
    model: "gpt-5.3-codex",
    role: "Reviewer",
    markdown: "---\nslug: agent-b\nname: Agent Beta\nharness: codex\nmodel: gpt-5.3-codex\nrole: Reviewer\n---\n\nBeta body.\n",
  };
  const state = makeBaseState({ agentProfiles: [agentA, agentB] });
  env.sharedMap.set("team.view", "agents");
  env.sharedMap.set("team.studioTab", "agents");
  const view = createView("panel", {}, state);

  renderWithGuard(env, () => studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state));
  await env.flushSpawns();
  let tree = renderWithGuard(env, () => studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state));
  assert.equal(findById(tree, "studio-ed-cancel"), null, "Cancel must be absent when ed.isNew is false");

  // Select agent-b as previous selection
  findById(tree, "studio-agent-card-agent-b")._handlers.click({}, env.createCx());
  assert.equal(view.agentEd.slug, "agent-b");

  // Click + New agent
  tree = renderWithGuard(env, () => studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state));
  findById(tree, "studio-btn-new-agent")._handlers.click({}, env.createCx());
  assert.equal(view.agentEd.isNew, true);

  tree = renderWithGuard(env, () => studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state));
  const cancelEl = findById(tree, "studio-ed-cancel");
  assert.ok(cancelEl, "Cancel must appear when ed.isNew is true");
  assert.deepEqual(collectText(cancelEl), ["Cancel"]);
  assertNonEchoTooltips(tree, "studio-new-agent-clean");

  // Disabled while busy or converting
  view.agentEd.busy = true;
  let busyTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state));
  assert.equal(findById(busyTree, "studio-ed-cancel")._handlers.click, undefined);
  view.agentEd.busy = false;
  view.agentEd.converting = true;
  busyTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state));
  assert.equal(findById(busyTree, "studio-ed-cancel")._handlers.click, undefined);
  view.agentEd.converting = false;

  // Clean cancel restores agent-b immediately
  view.agentEd.error = "bad slug";
  view.agentEd.status = "draft";
  tree = renderWithGuard(env, () => studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state));
  findById(tree, "studio-ed-cancel")._handlers.click({}, env.createCx());
  assert.equal(view.agentEd.isNew, false);
  assert.equal(view.agentEd.slug, "agent-b");
  assert.equal(view.studio.selectedAgentSlug, "agent-b");
  assert.equal(view.agentEd.error, "");
  assert.equal(view.agentEd.status, "");

  // Dirty via formDirty / rawDirty / memoryDirty all require two-step Discard?
  for (const dirtyKey of ["formDirty", "rawDirty", "memoryDirty"]) {
    findById(tree, "studio-btn-new-agent")._handlers.click({}, env.createCx());
    view.agentEd[dirtyKey] = true;
    tree = renderWithGuard(env, () => studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state));
    findById(tree, "studio-ed-cancel")._handlers.click({}, env.createCx());
    assert.equal(view.agentEd.isNew, true, `${dirtyKey} must arm Discard? before cancelling`);
    assert.equal(view.agentEd.confirmDiscard, true);
    const armedTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state));
    assert.deepEqual(collectText(findById(armedTree, "studio-ed-cancel")), ["Discard?"]);
    assertNonEchoTooltips(armedTree, `studio-new-agent-armed-${dirtyKey}`);

    // Queue a stale hydrator before confirming discard
    agentEdMod.scheduleAgentLoad(view, env.createCx(), agentA, false);
    const seqBefore = view.agentEd.loadSeq;
    findById(armedTree, "studio-ed-cancel")._handlers.click({}, env.createCx());
    assert.ok(view.agentEd.loadSeq > seqBefore);
    await env.flushSpawns();
    assert.equal(view.agentEd.isNew, false);
    assert.equal(view.agentEd.slug, "agent-b", `stale hydrator must not overwrite restored agent-b (${dirtyKey})`);
    assert.equal(view.agentEd.formDirty, false);
    assert.equal(view.agentEd.rawDirty, false);
    assert.equal(view.agentEd.memoryDirty, false);
    assert.equal(view.agentEd.confirmDiscard, false);
    tree = renderWithGuard(env, () => studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state));
  }

  // Duplicate button creates dirty unsaved copy -> Cancel arms Discard? then restores agent-b
  findById(tree, "studio-ed-duplicate")._handlers.click({}, env.createCx());
  assert.equal(view.agentEd.isNew, true);
  assert.equal(view.agentEd.formDirty, true);
  tree = renderWithGuard(env, () => studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state));
  findById(tree, "studio-ed-cancel")._handlers.click({}, env.createCx());
  assert.equal(view.agentEd.confirmDiscard, true);
  tree = renderWithGuard(env, () => studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state));
  findById(tree, "studio-ed-cancel")._handlers.click({}, env.createCx());
  assert.equal(view.agentEd.isNew, false);
  assert.equal(view.agentEd.slug, "agent-b");

  // opts.ed isolation works for Cancel too
  const customOwner = { client: view.client };
  const customEd = agentEdMod.initAgentEditorState(customOwner, "iso");
  agentEdMod.loadAgentIntoEditor(customOwner, agentA, false);
  agentEdMod.loadAgentIntoEditor(customOwner, null, true);
  const isoTree = renderWithGuard(env, () =>
    agentEdMod.renderAgentEditor(view, env.createCx(), env.theme, state, { ed: customEd }),
  );
  findById(isoTree, "iso-ed-cancel")._handlers.click({}, env.createCx());
  assert.equal(customEd.isNew, false);
  assert.equal(customEd.slug, "agent-a");
  assert.equal(view.agentEd.slug, "agent-b", "view.agentEd must stay isolated when opts.ed cancels");
});

test("Room Drawer agent Cancel uses shared cancelBtn/cancelCurrentAgent and behaves identically to editor Cancel", async () => {
  const env = resetHerdrTestEnv({
    focused: { terminal: "local/t9" },
    terminals: [
      { address: "local/t9", state: "live", name: "claude", program: { key: "claude", name: "Claude", agent: true }, labels: {} },
    ],
  });
  env.sharedMap.set("team.drawerTab", "agent");
  const profiles = [{ slug: "coder", display_name: "Coder", harness: "claude", model: "sonnet", role: "Worker" }];
  const state = makeBaseState({ agentProfiles: profiles });
  const drawerView = createView("room-drawer", {}, state);

  // Enter creating mode from unlinked pane
  let tree = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
  findById(tree, "room-drawer-agent-create-btn")._handlers.click({}, env.createCx());
  assert.equal(drawerView.agentEd.creatingForTerminal, "local/t9");
  assert.equal(drawerView.agentEd.isNew, true);

  // Creating pane has room-drawer-agent-cancel-create (and no duplicate drawer-ed-cancel in footer)
  tree = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
  assert.ok(findById(tree, "room-drawer-agent-cancel-create"));
  assert.equal(findById(tree, "drawer-ed-cancel"), null, "drawer must not show duplicate Cancel in footer");
  assertNonEchoTooltips(tree, "room-drawer-creating-clean");

  // Disabled while busy
  drawerView.agentEd.busy = true;
  const busyTree = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
  assert.equal(findById(busyTree, "room-drawer-agent-cancel-create")._handlers.click, undefined);
  drawerView.agentEd.busy = false;

  // Clean cancel immediately exits creating mode back to unlinked pane
  drawerView.agentEd.error = "err";
  drawerView.agentEd.status = "st";
  tree = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
  findById(tree, "room-drawer-agent-cancel-create")._handlers.click({}, env.createCx());
  assert.equal(drawerView.agentEd.creatingForTerminal, "");
  assert.equal(drawerView.agentEd.isNew, false);
  assert.equal(drawerView.agentEd.error, "");
  assert.equal(drawerView.agentEd.status, "");
  tree = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
  assert.ok(findById(tree, "room-drawer-agent-unlinked-pane"));

  // Re-enter creating mode, make dirty -> arms Discard? then discards + blocks stale hydrator
  findById(tree, "room-drawer-agent-create-btn")._handlers.click({}, env.createCx());
  drawerView.agentEd.roleInput.set_value("Reviewer");
  drawerView.agentEd.roleInput._emit("change", {}, env.createCx());
  assert.equal(drawerView.agentEd.formDirty, true);

  tree = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
  findById(tree, "room-drawer-agent-cancel-create")._handlers.click({}, env.createCx());
  assert.equal(drawerView.agentEd.confirmDiscard, true);
  assert.equal(drawerView.agentEd.creatingForTerminal, "local/t9");
  const armedTree = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
  assert.deepEqual(collectText(findById(armedTree, "room-drawer-agent-cancel-create")), ["Discard?"]);
  assertNonEchoTooltips(armedTree, "room-drawer-creating-armed");

  agentEdMod.scheduleAgentLoad(drawerView, env.createCx(), profiles[0], false);
  const seqBefore = drawerView.agentEd.loadSeq;
  findById(armedTree, "room-drawer-agent-cancel-create")._handlers.click({}, env.createCx());
  assert.ok(drawerView.agentEd.loadSeq > seqBefore);
  await env.flushSpawns();
  assert.equal(drawerView.agentEd.creatingForTerminal, "");
  assert.equal(drawerView.agentEd.isNew, false);
  assert.equal(drawerView.agentEd.hasLoadedProfile, false, "stale hydrator must not load profile after drawer cancel");
});

test("Automations Create & Duplicate: Cancel button presence, busy disable, clean/dirty Discard?, cross-kind previous selection restore, stale hydrator guard, and empty list", async () => {
  const env = resetHerdrTestEnv({ props: { role: "panel" } });
  const sched1 = {
    id: "a1",
    name: "Nightly",
    enabled: true,
    schedule_kind: "daily",
    schedule_spec: "02:00",
    timezone: "UTC",
    target_mode: "temp",
    agent: "coder",
    prompt: "Check",
  };
  const rule1 = {
    id: "r1",
    name: "House Rule",
    enabled: true,
    scope_type: "global",
    scope_value: "",
    priority: 50,
    body: "Be concise.",
  };
  const state = makeBaseState({
    automations: [sched1],
    contextRules: [rule1],
    agentProfiles: [{ slug: "coder", display_name: "Coder", harness: "claude", model: "sonnet", role: "Worker" }],
  });

  env.sharedMap.set("team.view", "automations");
  const view = createView("panel", {}, state);

  // Initial render hydrates sched1; then select rule1
  renderWithGuard(env, () => automationsMod.renderAutomations(view, env.createCx(), env.theme, state));
  await env.flushSpawns();
  let tree = renderWithGuard(env, () => automationsMod.renderAutomations(view, env.createCx(), env.theme, state));
  assert.equal(findById(tree, "auto-btn-cancel"), null, "Cancel must be absent when st.isNew is false");

  findById(tree, "auto-list-rule-r1")._handlers.click({}, env.createCx());
  assert.equal(view.auto.selectedKind, "rule");
  assert.equal(view.auto.selectedId, "r1");

  // Open + New dropdown -> New Schedule (clean form)
  tree = renderWithGuard(env, () => automationsMod.renderAutomations(view, env.createCx(), env.theme, state));
  findById(tree, "auto-new-dropdown")._handlers.click({}, env.createCx());
  tree = renderWithGuard(env, () => automationsMod.renderAutomations(view, env.createCx(), env.theme, state));
  findById(tree, "auto-new-dropdown-item-new-schedule")._handlers.click({}, env.createCx());
  assert.equal(view.auto.isNew, true);
  assert.equal(view.auto.selectedKind, "schedule");
  assert.equal(view.auto.dirty, false);

  tree = renderWithGuard(env, () => automationsMod.renderAutomations(view, env.createCx(), env.theme, state));
  assert.ok(findById(tree, "auto-btn-cancel"));
  assert.deepEqual(collectText(findById(tree, "auto-btn-cancel")), ["Cancel"]);
  assertNonEchoTooltips(tree, "automations-new-clean");

  // Disabled while busy or detailBusy
  view.auto.busy = true;
  let busyTree = renderWithGuard(env, () => automationsMod.renderAutomations(view, env.createCx(), env.theme, state));
  assert.equal(findById(busyTree, "auto-btn-cancel")._handlers.click, undefined);
  view.auto.busy = false;
  view.auto.busyKeys.add("detail:schedule:new");
  busyTree = renderWithGuard(env, () => automationsMod.renderAutomations(view, env.createCx(), env.theme, state));
  assert.equal(findById(busyTree, "auto-btn-cancel")._handlers.click, undefined);
  view.auto.busyKeys.delete("detail:schedule:new");

  // Clean cancel restores rule r1 across kinds!
  tree = renderWithGuard(env, () => automationsMod.renderAutomations(view, env.createCx(), env.theme, state));
  findById(tree, "auto-btn-cancel")._handlers.click({}, env.createCx());
  assert.equal(view.auto.isNew, false);
  assert.equal(view.auto.selectedKind, "rule");
  assert.equal(view.auto.selectedId, "r1");

  // Duplicate on rule1 creates dirty isNew copy -> Cancel arms Discard? then discards back to rule r1
  tree = renderWithGuard(env, () => automationsMod.renderAutomations(view, env.createCx(), env.theme, state));
  findById(tree, "auto-btn-duplicate")._handlers.click({}, env.createCx());
  assert.equal(view.auto.isNew, true);
  assert.equal(view.auto.dirty, true);

  tree = renderWithGuard(env, () => automationsMod.renderAutomations(view, env.createCx(), env.theme, state));
  findById(tree, "auto-btn-cancel")._handlers.click({}, env.createCx());
  assert.equal(view.auto.isNew, true, "dirty Duplicate copy must arm Discard?");
  assert.equal(view.auto.confirmDiscard, true);

  const armedTree = renderWithGuard(env, () => automationsMod.renderAutomations(view, env.createCx(), env.theme, state));
  assert.deepEqual(collectText(findById(armedTree, "auto-btn-cancel")), ["Discard?"]);
  assertNonEchoTooltips(armedTree, "automations-new-armed");

  // Editing disarms confirmDiscard
  view.auto.ruleNameInput.set_value("Edited Copy");
  view.auto.ruleNameInput._emit("change", {}, env.createCx());
  assert.equal(view.auto.confirmDiscard, false);

  // Re-arm, schedule stale hydrator for sched1, then discard -> rule r1 stays restored
  tree = renderWithGuard(env, () => automationsMod.renderAutomations(view, env.createCx(), env.theme, state));
  findById(tree, "auto-btn-cancel")._handlers.click({}, env.createCx());
  assert.equal(view.auto.confirmDiscard, true);
  view.auto._loadHydrator(env.createCx(), view, "schedule", sched1, JSON.stringify(sched1), {});
  const seqBefore = view.auto.loadSeq;
  tree = renderWithGuard(env, () => automationsMod.renderAutomations(view, env.createCx(), env.theme, state));
  findById(tree, "auto-btn-cancel")._handlers.click({}, env.createCx());
  assert.ok(view.auto.loadSeq > seqBefore);
  await env.flushSpawns();
  assert.equal(view.auto.isNew, false);
  assert.equal(view.auto.selectedKind, "rule");
  assert.equal(view.auto.selectedId, "r1");
  assert.equal(view.auto.dirty, false);

  // Empty automations list: clean cancel returns to auto-empty-detail
  const emptyState = makeBaseState({ automations: [], contextRules: [], webhooks: [], chains: [] });
  const emptyView = createView("panel", {}, emptyState);
  let emptyTree = renderWithGuard(env, () => automationsMod.renderAutomations(emptyView, env.createCx(), env.theme, emptyState));
  findById(emptyTree, "auto-empty-new-sched")._handlers.click({}, env.createCx());
  assert.equal(emptyView.auto.isNew, true);
  emptyTree = renderWithGuard(env, () => automationsMod.renderAutomations(emptyView, env.createCx(), env.theme, emptyState));
  findById(emptyTree, "auto-btn-cancel")._handlers.click({}, env.createCx());
  assert.equal(emptyView.auto.isNew, false);
  assert.equal(emptyView.auto.hasLoaded, false);
  emptyTree = renderWithGuard(env, () => automationsMod.renderAutomations(emptyView, env.createCx(), env.theme, emptyState));
  assert.ok(findById(emptyTree, "auto-empty-detail"));
});
