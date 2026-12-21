import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  clientMod,
  tomlMod,
  transportMod,
  roomMod,
  drawerBeadMod,
  studioMod,
  configMod,
  inboxMod,
  findById,
  collectText,
  makeBaseState as _makeBaseState,
  createView as _createView,
} from "./_mod_test_helpers.mjs";

const constantsMod = await import("../herdr/mods/team/constants.js");
const teamsTabMod = await import("../herdr/mods/team/views/agents_studio/teams_tab.js");
const roomodesMod = await import("../herdr/mods/team/views/agents_studio/roomodes_panel.js");
const maintMod = await import("../herdr/mods/team/views/config/maintenance_card.js");
const identityMod = await import("../herdr/mods/team/views/helpers/identity.js");
const askMeMod = await import("../herdr/mods/team/views/inbox/ask_me.js");

const { SHARED_KEYS } = constantsMod;

function makeBaseState(overrides = {}) {
  return _makeBaseState({
    apiVersion: 2,
    hubFeatures: ["agents_convert", "context_rules", "webhooks"],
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

function makeIdentityContext() {
  return identityMod.buildIdentityContext(
    { core: { id: "11111111111111111111111111111111", name: "local-box" } },
    { machines: [{ id: "22222222222222222222222222222222", name: "box-a", connected: true }] },
  );
}

// ============================================================================
// 1. client_transport.js: formatCliError, runTeamCli fallback, runHcJson, inspectRunDiff
// ============================================================================

test("room/drawer_bead: empty bead pane renders actions, opens overlays, and disables offline", () => {
  const env = resetHerdrTestEnv();
  const state = makeBaseState({ hubOnline: true });
  const view = createView("room-drawer", {}, state);

  const emptyTree = drawerBeadMod.renderBeadDrawerTab(view, env.theme, state, null, "", null);
  assert.ok(findById(emptyTree, "room-drawer-empty"));
  const spawnBtn = findById(emptyTree, "room-drawer-spawn-btn");
  const teamBtn = findById(emptyTree, "room-drawer-team-btn");
  assert.ok(spawnBtn && teamBtn);

  spawnBtn._handlers.click({}, env.createCx());
  teamBtn._handlers.click({}, env.createCx());
  assert.equal(env.openOverlayCalls.length, 2);
  assert.equal(env.openOverlayCalls[0].props.overlayKind, "spawn-agent");
  assert.equal(env.openOverlayCalls[1].props.overlayKind, "load-team");

  const offlineState = makeBaseState({ hubOnline: false });
  const offlineTree = drawerBeadMod.renderBeadDrawerTab(view, env.theme, offlineState, null, "", null);
  const offlineText = collectText(offlineTree).join("\n");
  assert.match(offlineText, /No linked bead/);
});

test("room/drawer_bead: renders diff states, completes bead (review/done/error), and runs two-step clean", async () => {
  const ownCore = "core:11111111111111111111111111111111";
  const env = resetHerdrTestEnv({
    machines: [{ name: null, layout: "ready" }],
  });

  const bead = {
    id: "bd-101",
    title: "Implement feature",
    status: "in_progress",
    priority: 1,
    labels: ["needs-you", "area:ui"],
    description: "",
    comments: [{ id: "c1", author: "lead", created_at: "2026-12-01T10:00:00Z", text: "Looks good" }],
  };
  const runRec = {
    id: "run-101",
    bead_id: "bd-101",
    machine: ownCore,
    status: "exited_unreported",
    worktree: "/tmp/wt-101",
    worktree_kept: true,
    base_branch: "main",
    base_commit: "1234567890abcdef",
  };
  const state = makeBaseState({
    beads: [bead],
    runs: [runRec],
    identityContext: makeIdentityContext(),
  });
  const view = createView("room-drawer", {}, state);
  view.drawerTargetBeadId = "bd-101";

  // Loading state before diff arrives
  view.drawerLoading = true;
  let tree = drawerBeadMod.renderBeadDrawerTab(view, env.theme, state, { bead, run: runRec }, "bd-101", runRec);
  assert.match(collectText(tree).join("\n"), /Loading\.\.\./);
  assert.match(collectText(tree).join("\n"), /No description provided\./);
  assert.match(collectText(tree).join("\n"), /Looks good/);

  // Diff with error, then clean diff, then dirty+stat diff
  view.drawerLoading = false;
  view.drawerDiffRunId = "run-101";
  view.drawerDiff = { commitCount: 0, dirty: false, error: "git failed", statusPorcelain: "", diffStat: "" };
  tree = drawerBeadMod.renderBeadDrawerTab(view, env.theme, state, { bead, run: runRec }, "bd-101", runRec);
  assert.match(collectText(tree).join("\n"), /git failed/);

  view.drawerDiff = { commitCount: 0, dirty: false, error: "", statusPorcelain: "", diffStat: "" };
  tree = drawerBeadMod.renderBeadDrawerTab(view, env.theme, state, { bead, run: runRec }, "bd-101", runRec);
  assert.match(collectText(tree).join("\n"), /Clean working tree, no commits ahead of base\./);

  view.drawerDiff = {
    commitCount: 2,
    dirty: true,
    error: "",
    statusPorcelain: " M file.js",
    diffStat: " file.js | 4 ++--",
  };
  tree = drawerBeadMod.renderBeadDrawerTab(view, env.theme, state, { bead, run: runRec }, "bd-101", runRec);
  const diffText = collectText(tree).join("\n");
  assert.match(diffText, /2 commit\(s\) \+ dirty/);
  assert.match(diffText, /WORKING TREE/);
  assert.match(diffText, /COMMITTED DIFF STAT/);

  // Ask human button opens overlay with beadId
  findById(tree, "room-act-ask")._handlers.click({}, env.createCx());
  assert.equal(env.openOverlayCalls.at(-1).props.overlayKind, "ask-human");
  assert.equal(env.openOverlayCalls.at(-1).props.beadId, "bd-101");

  // Complete -> review success
  const cliCalls = [];
  const fetchCalls = [];
  globalThis.fetch = async (url) => {
    fetchCalls.push(String(url));
    return {
      ok: true,
      status: 200,
      text: async () => JSON.stringify({ ...bead, status: "in_progress", labels: ["stage:review"] }),
    };
  };
  env.execImpl = async (_cmd, args) => {
    cliCalls.push(args);
    return { code: 0, stdout: JSON.stringify({ ok: true }), stderr: "" };
  };

  findById(tree, "room-act-review")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(cliCalls.at(-1), ["complete", "bd-101", "--outcome", "review", "--json"]);
  assert.equal(view.drawerBusy, false);
  assert.equal(view.drawerError, "");
  assert.ok(fetchCalls.some((u) => u.includes("/v0/beads/issues/bd-101")));

  // Complete -> done failure surfaces error and resets busy
  env.execImpl = async () => ({
    code: 1,
    stdout: "",
    stderr: JSON.stringify({ error: "Cannot close parent bead" }),
  });
  findById(tree, "room-act-done")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(view.drawerBusy, false);
  assert.equal(view.drawerError, "Cannot close parent bead");

  // Complete -> thrown error
  view.client.runTeamCli = async () => {
    throw new Error("cli exploded");
  };
  findById(tree, "room-act-done")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(view.drawerBusy, false);
  assert.equal(view.drawerError, "cli exploded");

  // Restore runTeamCli for clean flow: unmerged_work -> Force clean (--yes) -> success
  view.client.runTeamCli = async (args) => {
    cliCalls.push(args);
    if (!args.includes("--yes")) {
      return { ok: false, code: 1, error: "dirty", data: { error: "unmerged_work" } };
    }
    return { ok: true, code: 0, data: { cleaned: true } };
  };
  view.drawerError = "";
  findById(tree, "room-act-clean")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(view.confirmForceClean, true);
  assert.match(view.drawerError, /Force clean \(--yes\)/);

  // Re-render shows "Force clean (--yes)" and second click passes --yes
  const forceTree = drawerBeadMod.renderBeadDrawerTab(view, env.theme, state, { bead, run: runRec }, "bd-101", runRec);
  assert.match(collectText(findById(forceTree, "room-act-clean")).join(""), /Force clean \(--yes\)/);
  findById(forceTree, "room-act-clean")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(cliCalls.at(-1), ["clean", "run-101", "--json", "--yes"]);
  assert.equal(view.confirmForceClean, false);
  assert.equal(view.drawerDiff, null);
  assert.equal(view.drawerBusy, false);

  // Non-unmerged_work clean error and exception
  view.client.runTeamCli = async () => ({ ok: false, code: 1, error: "Run still live", data: { error: "live" } });
  findById(forceTree, "room-act-clean")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(view.drawerError, "Run still live");

  view.client.runTeamCli = async () => {
    throw new Error("clean threw");
  };
  findById(forceTree, "room-act-clean")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(view.drawerError, "clean threw");

  // canClean hides Clean button when run is running or unresolved
  const runningTree = drawerBeadMod.renderBeadDrawerTab(
    view,
    env.theme,
    state,
    { bead, run: runRec },
    "bd-101",
    { ...runRec, status: "running" },
  );
  assert.equal(findById(runningTree, "room-act-clean"), null);

  // Refresh drawer via room coordinator header button
  env.execImpl = async (_cmd, args) => {
    if (args[0] === "status") return { code: 0, stdout: "", stderr: "" };
    if (args[0] === "diff") return { code: 0, stdout: "", stderr: "" };
    if (args[0] === "rev-list") return { code: 0, stdout: "1\n", stderr: "" };
    return { code: 0, stdout: "", stderr: "" };
  };
  env.agents = [{ address: "t1", focused: true, labels: { "team.bead": "bd-101", "team.run": "run-101" } }];
  env.terminals = [{ address: "t1", status: "running", labels: { "team.bead": "bd-101", "team.run": "run-101" } }];
  env.focused = { agent: "t1" };
  env.sharedMap.set(SHARED_KEYS.DRAWER_TAB, "bead");
  const roomTree = roomMod.renderRoomDrawer(view, env.createCx(), env.theme, state);
  const refreshBtn = findById(roomTree, "room-drawer-refresh-diff");
  assert.ok(refreshBtn);
  refreshBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(view.drawerLoading, false);
  assert.equal(view.drawerDiffRunId, "run-101");
  assert.equal(view.drawerDiff.commitCount, 1);
  assert.equal(env.setValueCallsDuringRender, 0);
});

// ============================================================================
// 3. views/agents_studio/teams_tab.js: load, validate, save, delete

test("agents_studio/teams_tab: new team, validation, saveTeam, and two-step deleteTeam flows", async () => {
  const env = resetHerdrTestEnv();
  const teamA = {
    slug: "alpha",
    name: "Alpha Team",
    project: "proj-a",
    repo: "/tmp/repo-a",
    description: "Core delivery",
    when_to_use: "Feature work",
    default_machine: "local",
    launch_mode: "lead",
    lead: "planner",
    tags: ["core", "fast"],
    members: [
      { agent: "planner", role: "Lead", count: 1, auto_spawn: true },
      { agent: "coder", role: "Implementer", count: 2, auto_spawn: false },
    ],
  };
  const teamB = {
    slug: "beta",
    name: "Beta Team",
    launch_mode: "team",
    lead: "planner",
    members: [{ agent: "planner", role: "Lead", count: 1, auto_spawn: true }],
  };
  const profiles = [
    { slug: "planner", role: "Lead", harness: "claude", model: "sonnet" },
    { slug: "coder", role: "Implementer", harness: "codex", model: "gpt-5" },
  ];
  const state = makeBaseState({ teams: [teamA, teamB], agentProfiles: profiles });
  const view = createView("panel", {}, state);
  env.sharedMap.set(SHARED_KEYS.VIEW, "agents");
  env.sharedMap.set(SHARED_KEYS.STUDIO_TAB, "teams");

  // Render Teams subtab -> auto-hydrates teamA
  let tree = studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state);
  await env.flushSpawns();
  assert.equal(view.studio.teamSlug, "alpha");
  assert.equal(view.studio.teamMembers.length, 2);

  // Switch to New Team via "+ New team" header button
  findById(tree, "studio-btn-new-team")._handlers.click({}, env.createCx());
  assert.equal(view.studio.teamIsNew, true);
  assert.equal(view.studio.teamMembers.length, 2);

  // Validation errors: invalid slug, missing name, empty roster
  view.studio.teamSlugVal = "BAD SLUG!";
  teamsTabMod.saveTeam(view, env.createCx());
  assert.match(view.studio.teamError, /Team slug must match/);

  view.studio.teamSlugVal = "gamma";
  view.studio.teamNameVal = "   ";
  teamsTabMod.saveTeam(view, env.createCx());
  assert.equal(view.studio.teamError, "Team name is required");

  view.studio.teamNameVal = "Gamma Team";
  const savedMembers = view.studio.teamMembers;
  view.studio.teamMembers = [];
  teamsTabMod.saveTeam(view, env.createCx());
  assert.match(view.studio.teamError, /Add at least one member/);
  view.studio.teamMembers = savedMembers;

  // Save new team via UI button, including _mirrorWarning status
  view.studio.teamTagsVal = "tag1, tag2";
  view.studio.teamProjectVal = "proj-g";
  let savedPayload = null;
  view.client.saveTeamPreset = async (payload) => {
    savedPayload = payload;
    return { ...payload, _mirrorWarning: "disk readonly" };
  };

  tree = studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state);
  findById(tree, "studio-team-save")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(savedPayload.slug, "gamma");
  assert.deepEqual(savedPayload.tags, ["tag1", "tag2"]);
  assert.equal(view.studio.teamIsNew, false);
  assert.equal(view.studio.teamSlug, "gamma");
  assert.match(view.studio.teamStatus, /local mirror warning: disk readonly/);
  assert.equal(view.studio.teamBusy, false);

  // Save failure sets teamError and clears teamBusy
  view.client.saveTeamPreset = async () => {
    throw new Error("Hub rejected preset");
  };
  teamsTabMod.saveTeam(view, env.createCx());
  await env.flushSpawns();
  assert.equal(view.studio.teamError, "Hub rejected preset");
  assert.equal(view.studio.teamBusy, false);

  // Editing memberRoleInput triggers change handler and marks teamDirty
  const roleInp = teamsTabMod.ensureMemberRoleInput(view.studio, 1);
  roleInp.set_value("Reviewer");
  roleInp._emit("change", {}, env.createCx());
  assert.equal(view.studio.teamMembers[1].role, "Reviewer");
  assert.equal(view.studio.teamDirty, true);

  // Stale teamLoadSeq mid-save ignores old completion
  let resolveSlowSave;
  view.client.saveTeamPreset = () => new Promise((r) => { resolveSlowSave = r; });
  teamsTabMod.saveTeam(view, env.createCx());
  await Promise.resolve();
  assert.equal(view.studio.teamBusy, true);
  assert.equal(typeof resolveSlowSave, "function");
  teamsTabMod.loadTeamIntoEditor(view, teamB, false);
  resolveSlowSave({ ...teamA, slug: "gamma" });
  await env.flushSpawns();
  assert.equal(view.studio.teamSlug, "beta");

  // Delete Team two-step confirmation -> deletes beta and falls back to alpha
  const deletedSlugs = [];
  view.client.deleteTeamPreset = async (slug) => {
    deletedSlugs.push(slug);
    state.teams = [teamA];
    view.client.state.teams = [teamA];
    return { ok: true };
  };
  tree = studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state);
  const delBtn = findById(tree, "studio-team-delete");
  delBtn._handlers.click({}, env.createCx());
  assert.equal(view.studio.teamConfirmDelete, true);
  assert.equal(deletedSlugs.length, 0);

  tree = studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state);
  assert.match(collectText(findById(tree, "studio-team-delete")).join(""), /Confirm Delete\?/);
  findById(tree, "studio-team-delete")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(deletedSlugs, ["beta"]);
  assert.equal(view.studio.teamSlug, "alpha");
  assert.match(view.studio.teamStatus, /Deleted team preset 'beta'/);
  assert.equal(view.studio.teamBusy, false);

  // Delete last remaining team switches editor to New Team mode
  view.client.deleteTeamPreset = async (slug) => {
    deletedSlugs.push(slug);
    state.teams = [];
    view.client.state.teams = [];
    return { ok: true };
  };
  teamsTabMod.deleteTeam(view, env.createCx(), state);
  teamsTabMod.deleteTeam(view, env.createCx(), state);
  await env.flushSpawns();
  assert.deepEqual(deletedSlugs, ["beta", "alpha"]);
  assert.equal(view.studio.teamIsNew, true);

  // Delete error path surfaces teamError
  teamsTabMod.loadTeamIntoEditor(view, teamA, false);
  view.client.deleteTeamPreset = async () => {
    throw new Error("Delete forbidden");
  };
  teamsTabMod.deleteTeam(view, env.createCx(), state);
  teamsTabMod.deleteTeam(view, env.createCx(), state);
  await env.flushSpawns();
  assert.equal(view.studio.teamError, "Delete forbidden");
  assert.equal(view.studio.teamBusy, false);
  assert.equal(env.setValueCallsDuringRender, 0);
});

// ============================================================================
// 4. views/config/maintenance_card.js: sync, reconcile, roster import

test("config/maintenance_card: runSyncAll, runReconcileAll, and runRosterImport flows", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: "box-a", layout: "ready" }],
  });
  const state = makeBaseState({
    config: { ...tomlMod.defaultConfig(), default_machine: "local" },
  });
  const view = createView("panel", {}, state);
  env.sharedMap.set(SHARED_KEYS.VIEW, "config");

  // Render Config so view.cfg is hydrated
  let tree = configMod.renderConfig(view, env.createCx(), env.theme, state);
  await env.flushSpawns();
  assert.ok(findById(tree, "config-card-maintenance"));

  // 1. Sync Agents & Teams success
  const syncCalls = [];
  view.client.runTeamCli = async (args) => {
    syncCalls.push(args);
    return { ok: true, code: 0, data: {} };
  };
  findById(tree, "config-btn-sync-all")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(syncCalls, [["agents", "sync", "--json"], ["teams", "sync", "--json"]]);
  assert.equal(view.cfg.maintStatus, "Synced agents & teams from team-hub.");
  assert.equal(view.cfg.maintBusy, false);

  // Partial failure + thrown error in runSyncAll
  view.client.runTeamCli = async (args) =>
    args[0] === "agents"
      ? { ok: false, error: "agents err" }
      : { ok: false, error: "teams err" };
  maintMod.runSyncAll(view, env.createCx());
  await env.flushSpawns();
  assert.equal(view.cfg.maintError, "agents sync: agents err; teams sync: teams err");
  assert.equal(view.cfg.maintBusy, false);

  view.client.runTeamCli = async () => {
    throw new Error("sync threw");
  };
  maintMod.runSyncAll(view, env.createCx());
  await env.flushSpawns();
  assert.equal(view.cfg.maintError, "sync threw");

  // 2. Reconcile Runs success, CLI failure, and thrown error
  view.client.runTeamCli = async (args) => {
    assert.deepEqual(args, ["reconcile", "--json"]);
    return { ok: true, code: 0, data: { checked: 5, exited_unreported: ["r1", "r2"] } };
  };
  findById(tree, "config-btn-reconcile")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(view.cfg.maintStatus, "Reconciled runs (5 checked, 2 exited_unreported).");
  assert.equal(view.cfg.maintBusy, false);

  view.client.runTeamCli = async () => ({ ok: false, error: "hub timeout" });
  maintMod.runReconcileAll(view, env.createCx());
  await env.flushSpawns();
  assert.equal(view.cfg.maintError, "hub timeout");

  view.client.runTeamCli = async () => {
    throw new Error("reconcile exploded");
  };
  maintMod.runReconcileAll(view, env.createCx());
  await env.flushSpawns();
  assert.equal(view.cfg.maintError, "reconcile exploded");

  // 3. Roster Import validation, machine pill, success, failure, and catch
  view.cfg.rosterPath = "";
  maintMod.runRosterImport(view, env.createCx());
  assert.equal(view.cfg.rosterError, "SOURCE FOLDER is required");

  // Select remote machine pill and set source folder + projects filter
  const machPill = findById(tree, "config-roster-mach-box-a");
  assert.ok(machPill);
  machPill._handlers.click({}, env.createCx());
  assert.equal(view.cfg.rosterMachine, "box-a");

  view.cfg.rosterPath = "/tmp/roster-src";
  view.cfg.rosterProjects = "alpha,beta";
  const importCalls = [];
  view.client.importRoster = async (dir, proj, machine) => {
    importCalls.push({ dir, proj, machine });
    return {
      ok: true,
      data: { pushed_agents: ["a1", "a2"], pushed_teams: ["t1"], pushed_states: ["s1", "s2", "s3"] },
    };
  };

  tree = configMod.renderConfig(view, env.createCx(), env.theme, state);
  findById(tree, "config-btn-import-roster")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(importCalls, [{ dir: "/tmp/roster-src", proj: "alpha,beta", machine: "box-a" }]);
  assert.equal(view.cfg.rosterStatus, "Imported & synced 2 agents, 1 teams, 3 states.");
  assert.equal(view.cfg.importing, false);

  view.client.importRoster = async () => ({ ok: false, error: "Invalid YAML" });
  maintMod.runRosterImport(view, env.createCx());
  await env.flushSpawns();
  assert.equal(view.cfg.rosterError, "Invalid YAML");
  assert.equal(view.cfg.importing, false);

  view.client.importRoster = async () => {
    throw new Error("import network down");
  };
  maintMod.runRosterImport(view, env.createCx());
  await env.flushSpawns();
  assert.equal(view.cfg.rosterError, "import network down");
  assert.equal(view.cfg.importing, false);
});

// ============================================================================
// 5. views/inbox/ask_me.js: option select, multi-select, custom draft, submit errors

test("inbox/ask_me: option toggling, draft preservation, validation, and CLI answer submission", async () => {
  const env = resetHerdrTestEnv();
  const q1 = {
    id: "q-1",
    bead_id: "bd-11",
    agent: "coder",
    question: "Pick database?",
    options: ["SQLite", "Postgres"],
    recommended: 0,
    multi: false,
    status: "open",
  };
  const q2 = {
    id: "q-2",
    bead_id: "bd-22",
    agent: "tester",
    question: "Enable checks?",
    options: ["Lint", "Typecheck", "E2E"],
    multi: true,
    status: "open",
  };
  const state = makeBaseState({ questions: [q1, q2] });
  const view = createView("panel", {}, state);

  const openedBeads = [];
  const openBeadDetail = (id) => openedBeads.push(id);

  // Render cards and test bead chip click
  let cards = askMeMod.renderOpenQuestionCards(view, env.theme, state, [q1, q2], openBeadDetail);
  assert.equal(cards.length, 2);
  findById(cards[0], "inbox-q-bead-q-1")._handlers.click({}, env.createCx());
  assert.deepEqual(openedBeads, ["bd-11"]);

  // Validation error when submitting with no option and empty reply
  askMeMod.submitQuestionAnswer(view, env.createCx(), q1);
  assert.equal(view.inbox.askError, "Pick an option or enter a custom reply before submitting.");

  // Single-select toggle on then off
  findById(cards[0], "inbox-q-q-1-opt-0")._handlers.click({}, env.createCx());
  assert.equal(view.inbox.chosenByQid["q-1"].has(0), true);
  assert.equal(view.inbox.selectedQid, "q-1");

  // Re-render shows selected state and input; clicking same single-select option again deselects it
  cards = askMeMod.renderOpenQuestionCards(view, env.theme, state, [q1, q2], openBeadDetail);
  assert.ok(findById(cards[0], "inbox-q-input-wrap-q-1"));
  findById(cards[0], "inbox-q-q-1-opt-0")._handlers.click({}, env.createCx());
  assert.equal(view.inbox.chosenByQid["q-1"].size, 0);

  // Type draft on q-1, click Reply... on q-2 -> saves q-1 draft and switches cleanly
  view.inbox.replyText = "Use SQLite WAL";
  view.inbox.replyInput.set_value("Use SQLite WAL");
  cards = askMeMod.renderOpenQuestionCards(view, env.theme, state, [q1, q2], openBeadDetail);
  findById(cards[1], "inbox-q-select-q-2")._handlers.click({}, env.createCx());
  assert.equal(view.inbox.selectedQid, "q-2");
  assert.equal(view.inbox.replyDraftsByQid["q-1"], "Use SQLite WAL");
  assert.equal(view.inbox.replyText, "");

  // Multi-select options 0 and 2 on q-2, toggle 2 off and back on, then submit
  findById(cards[1], "inbox-q-q-2-opt-0")._handlers.click({}, env.createCx());
  cards = askMeMod.renderOpenQuestionCards(view, env.theme, state, [q1, q2], openBeadDetail);
  findById(cards[1], "inbox-q-q-2-opt-2")._handlers.click({}, env.createCx());
  cards = askMeMod.renderOpenQuestionCards(view, env.theme, state, [q1, q2], openBeadDetail);
  findById(cards[1], "inbox-q-q-2-opt-2")._handlers.click({}, env.createCx());
  assert.equal(view.inbox.chosenByQid["q-2"].has(2), false);
  cards = askMeMod.renderOpenQuestionCards(view, env.theme, state, [q1, q2], openBeadDetail);
  findById(cards[1], "inbox-q-q-2-opt-2")._handlers.click({}, env.createCx());
  assert.deepEqual([...view.inbox.chosenByQid["q-2"]].sort(), [0, 2]);

  const answerCalls = [];
  view.client.answerQuestion = async (qid, payload) => {
    answerCalls.push([qid, payload]);
    return { id: qid, status: "answered", bd_sync_scheduled: true };
  };
  cards = askMeMod.renderOpenQuestionCards(view, env.theme, state, [q1, q2], openBeadDetail);
  findById(cards[1], "inbox-q-answer-q-2")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(answerCalls.at(-1), [
    "q-2",
    { answer: "Lint, E2E", chosen: [0, 2], answer_source: "hub", sync_bd: true, deliver: true },
  ]);
  assert.equal(view.inbox.askStatus, "Answered q-2");
  assert.equal(view.inbox.chosenByQid["q-2"], undefined);
  assert.equal(view.inbox.askBusyQids.has("q-2"), false);

  // Quick answer button on unselected q-1 when option chosen -> submits saved option
  findById(cards[0], "inbox-q-q-1-opt-1")._handlers.click({}, env.createCx());
  view.inbox.selectedQid = "";
  cards = askMeMod.renderOpenQuestionCards(view, env.theme, state, [q1, q2], openBeadDetail);
  // Draft "Use SQLite WAL" takes precedence over option label while still sending chosen=[1]
  findById(cards[0], "inbox-q-quick-answer-q-1")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(answerCalls.at(-1), [
    "q-1",
    { answer: "Use SQLite WAL", chosen: [1], answer_source: "hub", sync_bd: true, deliver: true },
  ]);

  // Failure and thrown exception paths roll back draft & choices
  view.client.answerQuestion = async () => {
    throw new Error("Question already closed");
  };
  view.inbox.chosenByQid["q-1"] = new Set([0]);
  askMeMod.submitQuestionAnswer(view, env.createCx(), q1);
  await env.flushSpawns();
  assert.equal(view.inbox.askError, "Question already closed");
  assert.equal(view.inbox.askBusyQids.has("q-1"), false);
  assert.equal(view.inbox.chosenByQid["q-1"].has(0), true);

  // Real double-answer 409/question_already_answered shows readable message and refreshes Inbox
  let bumpCount = 0;
  const origBump = view.bumpRefresh;
  view.bumpRefresh = () => {
    bumpCount += 1;
    if (typeof origBump === "function") origBump.call(view);
  };
  view.client.answerQuestion = async () => {
    const err = new Error("question_already_answered: Question 'q-1' is already answered (use --force to overwrite)");
    err.status = 409;
    throw err;
  };
  view.inbox.chosenByQid["q-1"] = new Set([0]);
  askMeMod.submitQuestionAnswer(view, env.createCx(), q1);
  await env.flushSpawns();
  assert.equal(view.inbox.askError, "This question has already been answered.");
  assert.equal(bumpCount, 1);

  view.client.answerQuestion = async () => {
    throw new Error("answer hub crash");
  };
  view.inbox.chosenByQid["q-1"] = new Set([0]);
  askMeMod.submitQuestionAnswer(view, env.createCx(), q1);
  await env.flushSpawns();
  assert.equal(view.inbox.askError, "answer hub crash");
  assert.equal(view.inbox.askBusyQids.has("q-1"), false);

  // Full inbox view renders Ask Me section without render set_value()
  env.sharedMap.set(SHARED_KEYS.VIEW, "inbox");
  inboxMod.renderInbox(view, env.createCx(), env.theme, state);
  assert.equal(env.setValueCallsDuringRender, 0);
});

// ============================================================================
// 6. views/agents_studio/roomodes_panel.js: export, copy, import validation & save

test("agents_studio/roomodes_panel: export, clipboard copy, close, and import .roomodes flows", async () => {
  const env = resetHerdrTestEnv();
  const state = makeBaseState({
    agentProfiles: [{ slug: "coder", role: "Implementer", harness: "claude", model: "sonnet" }],
  });
  const view = createView("panel", {}, state);
  env.sharedMap.set(SHARED_KEYS.VIEW, "agents");
  env.sharedMap.set(SHARED_KEYS.STUDIO_TAB, "agents");

  let tree = studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state);
  await env.flushSpawns();

  // Export .roomodes error path
  view.client.exportRoomodes = async () => {
    throw new Error("Export unavailable");
  };
  findById(tree, "studio-btn-export-roomodes")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(view.studio.error, "Export unavailable");
  assert.equal(view.studio.busy, false);

  // Export .roomodes success -> renders panel -> Copy YAML -> Close
  view.client.exportRoomodes = async () => ({ yaml: "customModes:\n  - slug: coder\n" });
  findById(tree, "studio-btn-export-roomodes")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(view.studio.roomodesMode, "export");
  assert.match(view.studio.roomodesYaml, /slug: coder/);

  tree = studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state);
  assert.ok(findById(tree, "studio-roomodes-panel"));
  findById(tree, "studio-roomodes-copy")._handlers.click({}, env.createCx());
  assert.equal(env.clipboard, "customModes:\n  - slug: coder\n");
  assert.equal(view.studio.status, "Copied .roomodes YAML to clipboard");

  findById(tree, "studio-roomodes-close")._handlers.click({}, env.createCx());
  assert.equal(view.studio.roomodesMode, "");

  // Open Import .roomodes panel -> validate empty YAML
  tree = studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state);
  findById(tree, "studio-btn-import-roomodes")._handlers.click({}, env.createCx());
  assert.equal(view.studio.roomodesMode, "import");

  tree = studioMod.renderAgentsStudio(view, env.createCx(), env.theme, state);
  findById(tree, "studio-roomodes-submit")._handlers.click({}, env.createCx());
  assert.equal(view.studio.error, "Paste .roomodes YAML before importing");

  // Select harness pill, set YAML & model, handle import error then success
  findById(tree, "studio-roomodes-har-codex")._handlers.click({}, env.createCx());
  assert.equal(view.studio.roomodesHarness, "codex");
  view.studio.roomodesEditor.set_value("customModes:\n  - slug: reviewer\n");
  view.studio.roomodesModel = "gpt-5";

  view.client.importRoomodes = async () => {
    throw new Error("Malformed .roomodes");
  };
  roomodesMod.submitImportRoomodes(view, env.createCx());
  await env.flushSpawns();
  assert.equal(view.studio.error, "Malformed .roomodes");
  assert.equal(view.studio.busy, false);

  const importArgs = [];
  view.client.importRoomodes = async (yamlText, harness, model) => {
    importArgs.push({ yamlText, harness, model });
    return {
      imported: ["reviewer"],
      items: [{ slug: "reviewer", role: "Reviewer", harness: "codex", model: "gpt-5", markdown: "# Reviewer" }],
    };
  };
  findById(tree, "studio-roomodes-submit")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(importArgs, [{
    yamlText: "customModes:\n  - slug: reviewer\n",
    harness: "codex",
    model: "gpt-5",
  }]);
  assert.equal(view.studio.roomodesMode, "");
  assert.equal(view.studio.selectedAgentSlug, "reviewer");
  assert.equal(view.agentEd.slug, "reviewer");
  assert.match(view.studio.status, /Imported 1 agent\(s\) \(reviewer\)/);
  assert.equal(env.setValueCallsDuringRender, 0);
});

// ============================================================================
// 7. views/ui.js: runBusy helper
