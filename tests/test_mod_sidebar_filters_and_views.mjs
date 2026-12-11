import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  TeamMod,
  helpersMod,
  sidebarMod,
  overlayRegistryMod,
  lifecycleMod,
  findById,
  collectText,
  collectIdsByPrefix,
  makeBaseState as _makeBaseState,
  createView as _createView,
  renderWithGuard,
} from "./_mod_test_helpers.mjs";

const { SHARED_KEYS, SENTINELS } = await import("../herdr/mods/team/constants.js");
const filterHelpersMod = await import("../herdr/mods/team/views/sidebar/filter_helpers.js");

function makeBaseState(overrides = {}) {
  return _makeBaseState({
    apiVersion: 2,
    hubFeatures: ["activity"],
    ...overrides,
  });
}

function createView(role, propOverrides = {}, clientStateOverrides = null) {
  return _createView(role, propOverrides, clientStateOverrides, {
    configLoaded: true,
    hubToken: "hub-tok",
    bdToken: "bd-tok",
  });
}

function buildMixedFleetEnv() {
  const env = resetHerdrTestEnv({
    validateElementMethods: "auto",
    machines: [{ name: null, layout: "ready" }, { name: "box-a", layout: "ready" }],
    terminals: [
      {
        address: "local/t-lead",
        name: "lead-alpha",
        state: "live",
        status: "idle",
        labels: { "team.agent": "orchestrator", "team.lead": "1", "team.project": "alpha", "team.title": "Alpha Lead" },
      },
      {
        address: "local/t-work",
        name: "coder-alpha",
        state: "live",
        status: "working",
        labels: {
          "team.agent": "coder",
          "team.parent": "local/t-lead",
          "team.bead": "bd-101",
          "team.project": "alpha",
          "team.title": "Coder Alpha",
        },
      },
      {
        address: "box-a/t-block",
        name: "rev-beta",
        state: "live",
        status: "blocked",
        labels: {
          "team.agent": "reviewer",
          "team.parent": "local/t-lead",
          "team.bead": "bd-102",
          "team.project": "beta",
          "team.title": "Blocked Reviewer",
        },
      },
      {
        address: "local/t-unmanaged",
        name: "solo-pi",
        state: "live",
        status: "idle",
        program: { key: "pi", name: "Pi", agent: true },
        labels: { "team.title": "Solo Unmanaged" },
      },
      {
        address: "box-a/t-unmanaged-work",
        name: "solo-claude",
        state: "live",
        status: "working",
        program: { key: "claude", name: "Claude", agent: true },
        labels: { "team.title": "Solo Working" },
      },
    ],
  });
  const state = makeBaseState({
    agentProfiles: [
      { slug: "orchestrator", display_name: "Alpha Lead", role: "Orchestrator", harness: "claude", model: "opus" },
      { slug: "coder", display_name: "Coder Alpha", role: "Implementer", harness: "codex", model: "gpt-5" },
      { slug: "reviewer", display_name: "Blocked Reviewer", role: "Reviewer", harness: "pi", model: "sonnet" },
    ],
    beads: [
      { id: "bd-101", title: "Build search bar", status: "in_progress", labels: ["project:alpha"] },
      { id: "bd-102", title: "Audit permissions", status: "in_progress", labels: ["project:beta"] },
    ],
  });
  return { env, state };
}

test("1. Sidebar Status (All/Attention/Working/Idle) and Scope (All/Managed/Leads/Unmanaged) filter cards and counts accurately", () => {
  const { env, state } = buildMixedFleetEnv();
  const sbView = createView("sidebar", {}, state);

  // Default: all 5 cards shown
  let tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  assert.ok(findById(tree, "team-status-pills"));
  assert.ok(findById(tree, "team-scope-pills"));
  assert.equal(findById(tree, "team-filters-clear"), null);
  assert.match(collectText(findById(tree, "team-status-pill-attention")).join(" "), /Attention 1/);
  assert.match(collectText(findById(tree, "team-status-pill-working")).join(" "), /Working 3/);
  assert.match(collectText(findById(tree, "team-status-pill-idle")).join(" "), /Idle 1/);
  assert.equal(collectIdsByPrefix(tree, "team-agent-card-").length, 5);

  // Filter Status -> Attention: only blocked reviewer shown at depth 0 (parent lead excluded)
  findById(tree, "team-status-pill-attention")._handlers.click({}, env.createCx());
  assert.equal(env.sharedMap.get(SHARED_KEYS.SIDEBAR_STATUS_FILTER), "attention");
  tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  assert.ok(findById(tree, "team-filters-clear"));
  assert.ok(findById(tree, "team-agent-card-box-a/t-block"));
  assert.equal(findById(tree, "team-agent-tree-row-box-a/t-block"), null, "filtered child surfaces at depth 0 when parent excluded");
  assert.equal(findById(tree, "team-agent-card-local/t-lead"), null);
  assert.equal(findById(tree, "team-agent-card-local/t-work"), null);
  assert.equal(findById(tree, "team-agent-card-local/t-unmanaged"), null);
  assert.match(collectText(findById(tree, "team-agents-section-header")).join(" "), /1\/5/);

  // Filter Status -> Idle: only unmanaged idle card shown
  findById(tree, "team-status-pill-idle")._handlers.click({}, env.createCx());
  tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  assert.ok(findById(tree, "team-agent-card-local/t-unmanaged"));
  assert.equal(findById(tree, "team-agent-card-box-a/t-block"), null);

  // Reset status to All, filter Scope -> Unmanaged
  findById(tree, "team-status-pill-all")._handlers.click({}, env.createCx());
  findById(tree, "team-scope-pill-unmanaged")._handlers.click({}, env.createCx());
  tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  assert.ok(findById(tree, "team-agent-card-local/t-unmanaged"));
  assert.ok(findById(tree, "team-agent-card-box-a/t-unmanaged-work"));
  assert.equal(findById(tree, "team-agent-card-local/t-lead"), null);
  assert.equal(findById(tree, "team-agent-card-local/t-work"), null);
  // Status pill counts reflect Unmanaged scope (0 attention, 1 working, 1 idle)
  assert.equal(collectText(findById(tree, "team-status-pill-attention")).join(" "), "Attention");
  assert.match(collectText(findById(tree, "team-status-pill-working")).join(" "), /Working 1/);
  assert.match(collectText(findById(tree, "team-status-pill-idle")).join(" "), /Idle 1/);

  // Filter Scope -> Leads
  findById(tree, "team-scope-pill-leads")._handlers.click({}, env.createCx());
  tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  assert.ok(findById(tree, "team-agent-card-local/t-lead"));
  assert.equal(findById(tree, "team-agent-card-local/t-work"), null);
  assert.equal(findById(tree, "team-agent-card-local/t-unmanaged"), null);

  // Filter Scope -> Managed
  findById(tree, "team-scope-pill-managed")._handlers.click({}, env.createCx());
  tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  assert.ok(findById(tree, "team-agent-card-local/t-lead"));
  assert.ok(findById(tree, "team-agent-card-local/t-work"));
  assert.ok(findById(tree, "team-agent-card-box-a/t-block"));
  assert.equal(findById(tree, "team-agent-card-local/t-unmanaged"), null);
});

test("2. Filter bar hides unused Machine (<=1) & Project (<=1) controls and provides 1-click Clear filters in header and empty state", () => {
  const env = resetHerdrTestEnv({
    validateElementMethods: "auto",
    machines: [{ name: null, layout: "ready" }],
    terminals: [
      {
        address: "local/t-1",
        name: "solo",
        state: "live",
        status: "idle",
        labels: { "team.agent": "coder", "team.project": "only-one" },
      },
    ],
  });
  const state = makeBaseState({
    agentProfiles: [{ slug: "coder", display_name: "Solo Coder", role: "Implementer", harness: "claude", model: "sonnet" }],
  });
  const sbView = createView("sidebar", {}, state);

  // <=1 machine & <=1 project: machine & project filter controls hidden
  let tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  assert.equal(findById(tree, "team-machine-pills"), null);
  assert.equal(findById(tree, "team-machine-dropdown"), null);
  assert.equal(findById(tree, "team-project-dropdown"), null);

  // Search that yields 0 matches -> empty state shows 1-click Clear filters + search box inline 'x' clear
  sbView.agentSearchText = "nonexistent-needle";
  sbView.agentSearchInput.set_value("nonexistent-needle");
  tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  assert.ok(findById(tree, "team-agent-search-clear"));
  assert.ok(findById(tree, "team-filters-clear"));
  const emptyClear = findById(tree, "team-filters-empty-clear");
  assert.ok(emptyClear);
  assert.match(collectText(findById(tree, "team-agent-list-empty")).join(" "), /No agents match the current filter/);

  // Clicking empty-state Clear filters resets search, status, scope, machine, project, and active saved view
  env.sharedMap.set(SHARED_KEYS.SIDEBAR_STATUS_FILTER, "working");
  env.sharedMap.set(SHARED_KEYS.SIDEBAR_SCOPE_FILTER, "leads");
  env.sharedMap.set(SHARED_KEYS.ACTIVE_SAVED_VIEW_ID, "stale-view");
  emptyClear._handlers.click({}, env.createCx());
  assert.equal(sbView.agentSearchText, "");
  assert.equal(sbView.agentSearchInput.value(), "");
  assert.equal(env.sharedMap.get(SHARED_KEYS.SIDEBAR_STATUS_FILTER), SENTINELS.FILTER_ALL);
  assert.equal(env.sharedMap.get(SHARED_KEYS.SIDEBAR_SCOPE_FILTER), SENTINELS.FILTER_ALL);
  assert.equal(env.sharedMap.get(SHARED_KEYS.ACTIVE_SAVED_VIEW_ID), "");

  tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  assert.ok(findById(tree, "team-agent-card-local/t-1"));
  assert.equal(findById(tree, "team-filters-clear"), null);

  // Header Clear filters works identically
  env.sharedMap.set(SHARED_KEYS.SIDEBAR_STATUS_FILTER, "attention");
  tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  findById(tree, "team-filters-clear")._handlers.click({}, env.createCx());
  assert.equal(env.sharedMap.get(SHARED_KEYS.SIDEBAR_STATUS_FILTER), SENTINELS.FILTER_ALL);
});

test("3. Sidebar search matches status, role, harness, model, project, bead, machine, and address", () => {
  const { env, state } = buildMixedFleetEnv();
  const sbView = createView("sidebar", {}, state);

  const cases = [
    ["needs you", ["box-a/t-block"], ["local/t-lead", "local/t-work"]],
    ["subagents", ["local/t-lead"], ["local/t-work", "box-a/t-block"]],
    ["implementer", ["local/t-work"], ["box-a/t-block"]],
    ["gpt-5", ["local/t-work"], ["local/t-unmanaged"]],
    ["codex", ["local/t-work"], ["box-a/t-block"]],
    ["audit permissions", ["box-a/t-block"], ["local/t-work"]],
    ["bd-101", ["local/t-work"], ["box-a/t-block"]],
    ["box-a", ["box-a/t-block", "box-a/t-unmanaged-work"], ["local/t-work"]],
    ["unmanaged", ["local/t-unmanaged", "box-a/t-unmanaged-work"], ["local/t-lead"]],
  ];
  for (const [q, expectedPresent, expectedAbsent] of cases) {
    sbView.agentSearchText = q;
    const tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
    for (const addr of expectedPresent) {
      assert.ok(findById(tree, `team-agent-card-${addr}`), `query "${q}" should match ${addr}`);
    }
    for (const addr of expectedAbsent) {
      assert.equal(findById(tree, `team-agent-card-${addr}`), null, `query "${q}" should exclude ${addr}`);
    }
  }
});

test("4. projectFilteredTree keeps Orphaned Leads clean under status, scope, and search filters", () => {
  const env = resetHerdrTestEnv({
    validateElementMethods: "auto",
    machines: [{ name: null, layout: "ready" }],
    terminals: [
      {
        address: "local/t-dead-lead",
        name: "lead-alpha",
        state: "exited",
        exit_code: 1,
        labels: { "team.agent": "orchestrator", "team.lead": "1", "team.project": "alpha", "team.title": "Alpha Lead" },
      },
      {
        address: "local/t-kid-work",
        name: "kid-work",
        state: "live",
        status: "working",
        labels: { "team.agent": "coder", "team.parent": "local/t-dead-lead", "team.project": "alpha", "team.title": "Working Kid" },
      },
      {
        address: "local/t-kid-idle",
        name: "kid-idle",
        state: "live",
        status: "idle",
        labels: { "team.agent": "reviewer", "team.parent": "local/t-dead-lead", "team.project": "alpha", "team.title": "Idle Kid" },
      },
      {
        address: "local/t-solo-unmanaged",
        name: "solo",
        state: "live",
        status: "idle",
        program: { key: "pi", name: "Pi", agent: true },
        labels: { "team.title": "Solo Unmanaged" },
      },
    ],
  });
  const state = makeBaseState({
    agentProfiles: [
      { slug: "orchestrator", display_name: "Alpha Lead", role: "Orchestrator" },
      { slug: "coder", display_name: "Working Kid", role: "Implementer" },
      { slug: "reviewer", display_name: "Idle Kid", role: "Reviewer" },
    ],
  });
  const sbView = createView("sidebar", {}, state);

  // Status=Working: shows orphaned lead grouping ONLY the working kid in 2 lines
  env.sharedMap.set(SHARED_KEYS.SIDEBAR_STATUS_FILTER, "working");
  let tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  assert.ok(findById(tree, "team-orphan-badge-local/t-dead-lead"));
  assert.equal(findById(tree, "team-agent-card-local/t-dead-lead")._children.length, 2);
  assert.ok(findById(tree, "team-agent-card-local/t-kid-work"));
  assert.equal(findById(tree, "team-agent-card-local/t-kid-idle"), null);

  // Collapsed orphaned lead with working kid: tinted '> 1' toggle on Line 1 + summary on Line 2
  env.sharedMap.set(SHARED_KEYS.COLLAPSED_LEADS, ["local/t-dead-lead"]);
  tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  const orphanToggle = findById(tree, "team-lead-toggle-local/t-dead-lead");
  assert.ok(orphanToggle);
  assert.deepEqual(collectText(orphanToggle), ["> 1"]);
  assert.equal(orphanToggle._calls.find(([m]) => m === "text_color")?.[1]?.[0], env.theme.working);
  assert.match(collectText(findById(tree, "team-agent-card-local/t-dead-lead")).join(" "), /\+1 agent .* 1 working/);
  env.sharedMap.set(SHARED_KEYS.COLLAPSED_LEADS, []);

  // Status=Attention: orphaned lead itself needs attention -> card renders at depth 0 with live count
  env.sharedMap.set(SHARED_KEYS.SIDEBAR_STATUS_FILTER, "attention");
  tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  assert.ok(findById(tree, "team-orphan-badge-local/t-dead-lead"));
  assert.match(collectText(findById(tree, "team-agent-card-local/t-dead-lead")).join(" "), /2 live agents/);
  assert.equal(findById(tree, "team-agent-card-local/t-kid-work"), null);

  // Scope=Leads: orphaned lead renders, children hidden
  env.sharedMap.set(SHARED_KEYS.SIDEBAR_STATUS_FILTER, "all");
  env.sharedMap.set(SHARED_KEYS.SIDEBAR_SCOPE_FILTER, "leads");
  tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  assert.ok(findById(tree, "team-orphan-badge-local/t-dead-lead"));
  assert.equal(findById(tree, "team-agent-card-local/t-kid-work"), null);

  // Scope=Unmanaged + query matching orphan name: must NOT leak orphan or managed children
  env.sharedMap.set(SHARED_KEYS.SIDEBAR_SCOPE_FILTER, "unmanaged");
  sbView.agentSearchText = "Alpha Lead";
  tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  assert.equal(findById(tree, "team-orphan-badge-local/t-dead-lead"), null);
  assert.equal(findById(tree, "team-agent-card-local/t-kid-work"), null);
  assert.equal(findById(tree, "team-agent-card-local/t-solo-unmanaged"), null);
});

test("5. Views dropdown supports inline quick-save, active/edited indicator, 1-click update/reset, and full Sidebar filter round-trip", async () => {
  const { env, state } = buildMixedFleetEnv();
  const sbView = createView("sidebar", {}, state);

  // Set sidebar filters: Attention + Managed + beta + box-a + attentionFirst + search
  env.sharedMap.set(SHARED_KEYS.VIEW, "room");
  env.sharedMap.set(SHARED_KEYS.SIDEBAR_STATUS_FILTER, "attention");
  env.sharedMap.set(SHARED_KEYS.SIDEBAR_SCOPE_FILTER, "managed");
  env.sharedMap.set(SHARED_KEYS.PROJECT, "beta");
  env.sharedMap.set(SHARED_KEYS.MACHINE_FILTER, "box-a");
  env.sharedMap.set(SHARED_KEYS.ATTENTION_FIRST, true);
  sbView.agentSearchText = "Reviewer";
  sbView.agentSearchInput.set_value("Reviewer");
  env.sharedMap.set(SHARED_KEYS.SIDEBAR_SEARCH, "Reviewer");

  // Open Views dropdown and click "+ Save current view..." -> opens inline quick-save bar inside popup (no modal!)
  let tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  findById(tree, "team-saved-views-dropdown")._handlers.click({}, env.createCx());
  assert.equal(sbView.sidebarSavedViewsMenuOpen, true);

  tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  const quickSaveItem = findById(tree, "team-saved-views-dropdown-item-__quick_save__");
  assert.ok(quickSaveItem);
  quickSaveItem._handlers.click({}, env.createCx());
  assert.equal(env.openOverlayCalls.length, 0, "inline quick-save must NOT open modal overlay");
  assert.equal(sbView.sidebarSavedViewsMenuOpen, true, "keepOpen keeps Views dropdown open");
  assert.equal(sbView.sidebarQuickSaveOpen, true);
  assert.ok(sbView.sidebarQuickSaveName.length > 0);

  // Edit quick-save name and click Save
  tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  assert.ok(findById(tree, "team-saved-views-quick-save-bar"));
  sbView.sidebarQuickSaveInput.set_value("Beta Attention");
  sbView.sidebarQuickSaveInput._emit("change", {}, env.createCx());
  findById(tree, "team-saved-views-quick-save-submit")._handlers.click({}, env.createCx());

  const saved = helpersMod.getSavedViews();
  assert.equal(saved.length, 1);
  assert.equal(saved[0].name, "Beta Attention");
  assert.equal(saved[0].project, "beta");
  assert.equal(saved[0].machine, "box-a");
  assert.equal(saved[0].filters.sidebarStatus, "attention");
  assert.equal(saved[0].filters.sidebarScope, "managed");
  assert.equal(saved[0].filters.sidebarSearch, "Reviewer");
  assert.equal(saved[0].filters.attentionFirst, true);
  assert.equal(sbView.sidebarQuickSaveOpen, false);
  assert.equal(sbView.sidebarSavedViewsMenuOpen, false);
  assert.equal(env.sharedMap.get(SHARED_KEYS.ACTIVE_SAVED_VIEW_ID), saved[0].id);

  // Trigger shows active view name & badge
  tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  const trigText = collectText(findById(tree, "team-saved-views-dropdown")).join(" ");
  assert.match(trigText, /Beta Attention/);
  assert.match(trigText, /active/);

  // Modify a filter -> trigger indicates edited state & Update action appears
  env.sharedMap.set(SHARED_KEYS.SIDEBAR_STATUS_FILTER, "working");
  sbView.sidebarSavedViewsMenuOpen = true;
  tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  const editedTrig = collectText(findById(tree, "team-saved-views-dropdown")).join(" ");
  assert.match(editedTrig, /Beta Attention\*/);
  assert.match(editedTrig, /edited/);
  assert.ok(findById(tree, "team-saved-views-dropdown-item-__update_active__"));
  assert.ok(findById(tree, "team-saved-views-dropdown-item-__reset_filters__"));

  // Click Reset filters in Views dropdown -> clears filters & active view
  findById(tree, "team-saved-views-dropdown-item-__reset_filters__")._handlers.click({}, env.createCx());
  assert.equal(env.sharedMap.get(SHARED_KEYS.SIDEBAR_STATUS_FILTER), "all");
  assert.equal(env.sharedMap.get(SHARED_KEYS.SIDEBAR_SCOPE_FILTER), "all");
  assert.equal(env.sharedMap.get(SHARED_KEYS.PROJECT), "all");
  assert.equal(env.sharedMap.get(SHARED_KEYS.MACHINE_FILTER), "all");
  assert.equal(env.sharedMap.get(SHARED_KEYS.ACTIVE_SAVED_VIEW_ID), "");
  assert.equal(sbView.agentSearchText, "");

  // Apply via team.saved-view-1 command -> sidebar consumes PENDING_VIEW_FILTERS cleanly without render set_value()
  const sidebarRoot = new TeamMod();
  const prevChecking = env.checking;
  const prevProps = env.props;
  env.checking = true;
  env.props = { role: "sidebar" };
  sidebarRoot.init(env.props, env.createCx());
  env.checking = prevChecking;
  env.props = prevProps;
  sidebarRoot.client.state = state;
  sidebarRoot.client.snapshot = () => state;

  lifecycleMod.handleSidebarCommand("saved-view-1", sidebarRoot, env.createCx());
  renderWithGuard(env, () => sidebarRoot.render(env.createCx()));
  assert.equal(env.setValueCallsDuringRender, 0, "must never call set_value synchronously during render()");
  assert.equal(sidebarRoot.agentSearchText, "Reviewer");
  await env.flushSpawns();
  assert.equal(sidebarRoot.agentSearchInput.value(), "Reviewer");
  assert.equal(env.sharedMap.get(SHARED_KEYS.SIDEBAR_STATUS_FILTER), "attention");
  assert.equal(env.sharedMap.get(SHARED_KEYS.SIDEBAR_SCOPE_FILTER), "managed");

  // Saved Views overlay displays Active badge and Reset filters button
  const ovProps = { role: "overlay", overlayKind: "saved-views", overlay: "ov-sv-active" };
  const ovView = createView("overlay", ovProps, state);
  const prevOvProps = env.props;
  env.props = ovProps;
  const ovTree = renderWithGuard(env, () =>
    overlayRegistryMod.renderOverlay(ovView, env.createCx(), env.theme, state),
  );
  env.props = prevOvProps;
  assert.equal(collectText(findById(ovTree, "ov-saved-view-active-0")).join(""), "Active");
  assert.ok(findById(ovTree, "ov-saved-views-reset"));
  assert.equal(filterHelpersMod.hasActiveSidebarFilters(sbView), true);
});
