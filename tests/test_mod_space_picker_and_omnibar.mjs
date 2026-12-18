import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

import {
  MOD_ROOT,
  resetHerdrTestEnv,
  helpersMod,
  clientMod,
  overlayRegistryMod,
  findById,
  findAll,
  collectText,
  walkJsFiles,
  makeBaseState as _makeBaseState,
  createView as _createView,
  renderWithGuard,
} from "./_mod_test_helpers.mjs";

// RED-phase contract tests for the Open Spaces dropdown + shared spaceBinding in
// Spawn Agent / Load Team / Create Temp, the Omnibar `tab` verb and SPACE fuzzy
// results, and the Shells header `+ Agent` button. Modules that do not exist yet are
// loaded with dynamic import() inside each test so every case reports its own failure.

const { SHARED_KEYS } = await import("../herdr/mods/team/constants.js");
const { buildHerdrSpaceIndex } = await import("../herdr/mods/team/views/helpers/window_labels_targets.js");
const shellsDataMod = await import("../herdr/mods/team/views/shells/data.js");
const shellsHeaderMod = await import("../herdr/mods/team/views/shells/header.js");
const omnibarMod = await import("../herdr/mods/team/views/helpers/omnibar_commands.js");

const SPACE_PICKER_PATH = "../herdr/mods/team/views/space_picker.js";
const SPACE_INDEX_PATH = "../herdr/mods/team/views/helpers/space_index.js";
const PLACE_LAUNCH_PATH = "../herdr/mods/team/views/helpers/place_launch.js";
const OMNIBAR_PLACES_PATH = "../herdr/mods/team/views/helpers/omnibar_places.js";

const CLAUDE = Object.freeze({
  key: "claude",
  name: "Claude",
  icon: "claude",
  tint: "#d97757",
  tile: "#2a1f1a",
  color: "#d97757",
  shell: false,
  agent: true,
  run: ["claude"],
  installed: true,
});
const ZSH = Object.freeze({
  key: "zsh",
  name: "zsh",
  icon: "terminal",
  tint: "#9a9ab0",
  tile: "#1c1c24",
  color: "#9a9ab0",
  shell: true,
  agent: false,
  run: ["zsh"],
  installed: true,
});

function makeBaseState(overrides = {}) {
  return _makeBaseState({
    apiVersion: 2,
    hubFeatures: ["activity"],
    agentProfiles: [
      { slug: "lead", display_name: "Alpha Lead", role: "Orchestrator", harness: "claude", model: "opus", groups: [] },
      { slug: "coder", display_name: "Worker Coder", role: "Implementer", harness: "claude", model: "sonnet", groups: [] },
    ],
    teams: [
      {
        slug: "squad",
        name: "Squad",
        launch_mode: "team",
        project: "",
        repo: "/srv/api",
        default_machine: "dev-box-01",
        lead: "lead",
        members: [
          { agent: "lead", role: "Lead", count: 1, auto_spawn: true, machine: null, prompt: "" },
          { agent: "coder", role: "Implementer", count: 1, auto_spawn: true, machine: null, prompt: "" },
        ],
      },
    ],
    ...overrides,
  });
}

function createView(role, propOverrides = {}, clientStateOverrides = null, opts = {}) {
  return _createView(role, propOverrides, clientStateOverrides, {
    configLoaded: true,
    hubToken: "hub-tok",
    bdToken: "bd-tok",
    ...opts,
  });
}

function shellProgram(key = "zsh") {
  return { key, name: key, shell: true, agent: false };
}

function spacesFixture() {
  return {
    machines: [{ name: null, layout: "ready" }, { name: "dev-box-01", layout: "ready" }],
    spaces: [
      {
        id: "sp-alpha", name: "Alpha Repo", named: true, folder: "/work/alpha", machine: null, status: "idle",
        tabs: [{ id: "tb-a1", name: "lead", index: 0, named: false, active: true }],
      },
      {
        id: "sp-worker", name: "Worker Space", named: true, folder: "/work/worker", machine: null, status: "working",
        tabs: [{ id: "tb-w1", name: "coder", index: 0, named: false, active: true }],
      },
      {
        id: "sp-shells", name: "Shell Only", named: true, folder: "", machine: null, status: "idle",
        tabs: [{ id: "tb-s1", name: "zsh", index: 0, named: false, active: true }],
      },
      {
        id: "dev-box-01/sp-r1", name: "Remote API", named: true, folder: "/srv/api", machine: "dev-box-01", status: "idle",
        tabs: [{ id: "dev-box-01/tb-r1", name: "bash", index: 0, named: false, active: true }],
      },
    ],
    panes: [
      { pane: "pn-a1", terminal: "t-lead", tab: "tb-a1" },
      { pane: "pn-w1", terminal: "t-worker", tab: "tb-w1" },
      { pane: "pn-s1", terminal: "t-shell", tab: "tb-s1" },
      { pane: "dev-box-01/pn-r1", terminal: "dev-box-01/t-rshell", tab: "dev-box-01/tb-r1" },
    ],
    terminals: [
      {
        address: "t-lead", name: "alpha-lead", state: "live", status: "idle", space: "sp-alpha", cwd: "/work/alpha",
        program: { key: "claude", name: "Claude", shell: false, agent: true },
        labels: { "team.agent": "lead", "team.lead": "1", "team.title": "Alpha Lead" },
      },
      {
        address: "t-worker", name: "worker-coder", state: "live", status: "working", space: "sp-worker", cwd: "/work/worker",
        program: { key: "claude", name: "Claude", shell: false, agent: true },
        labels: { "team.agent": "coder", "team.parent": "t-lead", "team.title": "Worker Coder" },
      },
      { address: "t-shell", name: "zsh-1", state: "live", status: "idle", space: "sp-shells", cwd: "/work/shellonly", program: shellProgram() },
      {
        address: "dev-box-01/t-rshell", name: "bash-r", state: "live", status: "idle", space: "sp-r1", cwd: "/srv/api",
        program: shellProgram("bash"),
      },
    ],
    agents: [
      { address: "t-lead", status: "idle", space: "sp-alpha", space_index: 0, tab: "tb-a1" },
      { address: "t-worker", status: "working", space: "sp-worker", space_index: 1, tab: "tb-w1" },
    ],
  };
}

function resetSpacesEnv(envOverrides = {}) {
  return resetHerdrTestEnv({
    validateElementMethods: "auto",
    ...spacesFixture(),
    knownAgents: [CLAUDE, ZSH],
    knownAgentsByMachine: { "": [CLAUDE, ZSH], local: [CLAUDE, ZSH], "dev-box-01": [ZSH] },
    ...envOverrides,
  });
}

async function buildIndexFromEnv(env) {
  const { buildSpaceEntryIndex } = await import(SPACE_INDEX_PATH);
  return buildSpaceEntryIndex({
    spacesList: env.spaces,
    allTerminals: env.terminals,
    panesList: env.panes,
    connectedMachines: env.machines,
    spaceIndex: buildHerdrSpaceIndex(env.spaces, env.panes, env.agents, null),
    cards: [
      { address: "t-lead", machine: "local", isLead: true, herdrTarget: { spaceId: "sp-alpha" }, spaceKey: "sp-alpha", labels: {} },
      { address: "t-worker", machine: "local", isLead: false, herdrTarget: { spaceId: "sp-worker" }, spaceKey: "sp-worker", labels: {} },
    ],
  });
}

function entryById(idx, id) {
  if (!idx) return null;
  if (idx.byId instanceof Map) return idx.byId.get(id) || null;
  return (idx.byId && idx.byId[id]) || null;
}

function boundSpaceId(bound) {
  if (!bound) return "";
  if (typeof bound === "string") return bound;
  return String(bound.id || bound.spaceId || "");
}

function runCallsOf(env, cmd) {
  return env.runCalls.filter((c) => c.cmd === cmd);
}

function textOf(node) {
  return collectText(node).join(" ").replace(/\s+/g, " ").trim();
}

function isDescendant(ancestor, node) {
  if (!ancestor || !node || ancestor === node) return false;
  for (const child of ancestor._children || []) {
    if (child === node || isDescendant(child, node)) return true;
  }
  return false;
}

function deepestClickable(root, re, exclude = () => false) {
  const hits = findAll(
    root,
    (n) => typeof n?._handlers?.click === "function" && re.test(textOf(n)) && !exclude(n),
  );
  const leaves = hits.filter((h) => !hits.some((o) => o !== h && isDescendant(h, o)));
  return leaves[0] || null;
}

function spyFfi(env) {
  const counts = {};
  for (const prop of ["terminals", "agents", "spaces", "panes", "machines", "focused"]) {
    let val = env[prop];
    Object.defineProperty(env, prop, {
      configurable: true,
      get() {
        counts[prop] = (counts[prop] || 0) + 1;
        return val;
      },
      set(v) {
        val = v;
      },
    });
  }
  return counts;
}

function resetCounts(counts) {
  for (const k of Object.keys(counts)) counts[k] = 0;
}

// Visible spaceBinding notices, matched per drop cause (plan INV-4 dropReason texts):
// repo/machine/Lead-machine drift -> "Space binding dropped: ...", older CLI ->
// "Upgrade team CLI for exact --space placement", Lead-bound temp -> "Subordinate
// temp stays headless (space binding not applied)".
const BINDING_NOTICE = Object.freeze({
  drift: /dropped/i,
  oldCli: /upgrade|\bcli\b/i,
  headless: /headless|not applied/i,
});
const ANY_BINDING_NOTICE = /dropped|headless|not applied|upgrade|\bcli\b/i;

function hasNotice(tree, re) {
  return re.test(textOf(tree));
}

function installCliHelp(env, { supportsSpace = true } = {}) {
  env.execImpl = async (_cmd, args) => {
    if (Array.isArray(args) && args.includes("--help")) {
      const spaceFlag = supportsSpace ? " [--space SPACE]" : "";
      return { code: 0, stdout: `usage: team spawn AGENT [--on MACHINE] [--repo PATH]${spaceFlag}\n`, stderr: "" };
    }
    return { code: 0, stdout: "", stderr: "" };
  };
}

async function managedProps(overlayKind, spaceId, env, extra = undefined) {
  const placeLaunch = await import(PLACE_LAUNCH_PATH);
  const idx = await buildIndexFromEnv(env);
  placeLaunch.openManagedLaunchForSpace(overlayKind, entryById(idx, spaceId), extra);
  return env.openOverlayCalls.at(-1).props;
}

async function mountOverlay(env, overlayProps, state, { supportsSpace = true, clientInstance = null } = {}) {
  installCliHelp(env, { supportsSpace });
  env.props = { ...overlayProps, role: "overlay", overlay: `ov-${overlayProps.overlayKind}` };
  const view = createView("overlay", env.props, state, clientInstance ? { clientInstance } : {});
  const placeLaunch = await import(PLACE_LAUNCH_PATH);
  placeLaunch.probeCliSupportsSpace(view, env.createCx());
  await env.flushSpawns();
  const render = () => renderWithGuard(env, () => overlayRegistryMod.renderOverlay(view, env.createCx(), env.theme, state));
  render();
  await env.flushSpawns();
  return { view, render };
}

// Clicks a launch overlay's submit button and returns the last `team` CLI argv it ran
// (model catalog lookups excluded). Create Temp also needs a hub profile conversion.
async function submitLaunch(env, view, render, submitId) {
  const cliCalls = [];
  view.client.runTeamCli = async (args) => {
    if (args[0] === "models") return { ok: true, data: { models: [], thinking_levels: [] } };
    cliCalls.push(args);
    return { ok: true, data: { terminal: "t-spawned", lead_terminal: "t-spawned" } };
  };
  view.client.convertAgentProfile = async ({ data }) => ({
    markdown: `---\nslug: ${data?.slug || "temp"}\n---\n`,
    profile: data,
  });
  view.overlayState.busy = false;
  const tree = render();
  const submit = findById(tree, submitId);
  assert.ok(submit?._handlers?.click, `${submitId} must be enabled`);
  submit._handlers.click({}, env.createCx());
  await env.flushSpawns();
  delete view.client.runTeamCli;
  delete view.client.convertAgentProfile;
  view.overlayState.busy = false;
  return cliCalls.at(-1) || [];
}

function submitSpawn(env, view, render) {
  return submitLaunch(env, view, render, "ov-spawn-submit");
}

function fillCreateTempForm(view) {
  const ed = view.overlayState.agentEd;
  assert.ok(ed, "create-temp keeps its agent editor on overlayState.agentEd");
  ed.displayNameVal = "Space Temp";
  ed.modelVal = "opus";
  ed.roleVal = "Implementer";
}

function pickBoundSpace(bound) {
  if (!bound || typeof bound !== "object") return bound;
  return { id: bound.id, bareId: bound.bareId, machine: bound.machine, repo: bound.repo };
}

function spaceArgOf(args) {
  const i = args.indexOf("--space");
  return i >= 0 ? args[i + 1] : null;
}

// ---------------------------------------------------------------------------
// 7. Open Spaces dropdown + shared spaceBinding
// ---------------------------------------------------------------------------

test("7a. space_picker.js exports the picker/binding API and createSpaceBinding binds only explicit folders", async () => {
  const env = resetSpacesEnv();
  const picker = await import(SPACE_PICKER_PATH);
  for (const name of [
    "createSpacePickerState",
    "createSpaceBinding",
    "evaluateSpaceBinding",
    "renderSpaceBindingHint",
    "collectOpenSpaceChoices",
    "renderOpenSpacesDropdown",
  ]) {
    assert.equal(typeof picker[name], "function", `space_picker must export ${name}`);
  }
  const idx = await buildIndexFromEnv(env);
  const bound = picker.createSpaceBinding(entryById(idx, "dev-box-01/sp-r1"));
  assert.deepEqual(
    pickBoundSpace(bound),
    { id: "dev-box-01/sp-r1", bareId: "sp-r1", machine: "dev-box-01", repo: "/srv/api" },
    "boundSpace carries { id, bareId, machine, repo }",
  );
  assert.deepEqual(
    pickBoundSpace(picker.createSpaceBinding(entryById(idx, "sp-alpha"))),
    { id: "sp-alpha", bareId: "sp-alpha", machine: "local", repo: "/work/alpha" },
  );
  assert.ok(!picker.createSpaceBinding(entryById(idx, "sp-shells")), "cwd-inferred folders never create a binding");

  const props = await managedProps("spawn-agent", "dev-box-01/sp-r1", env);
  assert.deepEqual(
    pickBoundSpace(props.boundSpace),
    { id: "dev-box-01/sp-r1", bareId: "sp-r1", machine: "dev-box-01", repo: "/srv/api" },
    "openManagedLaunchForSpace passes the same { id, bareId, machine, repo } boundSpace",
  );
});

test("7b. Open Spaces picker is wired beside Browse ONLY in Spawn Agent, Load Team, and Create Temp", () => {
  const env = resetSpacesEnv();
  const state = makeBaseState();
  for (const [kind, prefix] of [["spawn-agent", "ov-spawn-repo"], ["load-team", "ov-team-repo"], ["create-temp", "ov-temp-repo"]]) {
    env.props = { role: "overlay", overlayKind: kind, overlay: `ov-${kind}`, repo: "/work/alpha" };
    const view = createView("overlay", env.props, state);
    const tree = renderWithGuard(env, () => overlayRegistryMod.renderOverlay(view, env.createCx(), env.theme, state));
    assert.ok(findById(tree, `${prefix}-browse`), `${kind}: expected ${prefix}-browse`);
    const spacesBtn = findById(tree, `${prefix}-spaces`);
    assert.ok(spacesBtn, `${kind}: expected ${prefix}-spaces beside Browse`);
    assert.doesNotMatch(textOf(tree), /Worker Space|Shell Only/, `${kind}: closed picker builds no items`);
  }

  const notWired = [
    path.join(MOD_ROOT, "views", "overlays", "runbook_launch.js"),
    path.join(MOD_ROOT, "views", "overlays", "move_agent.js"),
    path.join(MOD_ROOT, "views", "overlays", "restart_lead.js"),
    ...walkJsFiles(path.join(MOD_ROOT, "views", "config")),
    ...walkJsFiles(path.join(MOD_ROOT, "views", "agents_studio")),
    ...walkJsFiles(path.join(MOD_ROOT, "views", "automations")),
  ];
  for (const file of notWired) {
    const src = fs.readFileSync(file, "utf8");
    assert.doesNotMatch(src, /spacePicker/, `${path.relative(MOD_ROOT, file)} must not wire the Open Spaces picker`);
  }
});

test("7c. Open Spaces dropdown lists every open space only when open and adds no duplicate FFI reads", async () => {
  const env = resetSpacesEnv();
  const state = makeBaseState();
  env.props = { role: "overlay", overlayKind: "spawn-agent", overlay: "ov-spawn-agent", repo: "/work/alpha" };
  const view = createView("overlay", env.props, state);
  const counts = spyFfi(env);
  const render = () => renderWithGuard(env, () => overlayRegistryMod.renderOverlay(view, env.createCx(), env.theme, state));

  resetCounts(counts);
  let tree = render();
  const closedMachines = counts.machines || 0;
  for (const prop of ["terminals", "agents", "spaces", "panes", "focused"]) {
    assert.ok((counts[prop] || 0) <= 1, `closed picker: expected <= 1 ${prop}() call, got ${counts[prop]}`);
  }

  findById(tree, "ov-spawn-repo-spaces")._handlers.click({}, env.createCx());
  resetCounts(counts);
  tree = render();
  for (const prop of ["terminals", "agents", "spaces", "panes", "focused"]) {
    assert.ok((counts[prop] || 0) <= 1, `open picker: expected <= 1 ${prop}() call, got ${counts[prop]}`);
  }
  assert.ok((counts.machines || 0) <= closedMachines, "open picker reuses the machines() snapshot");
  const text = textOf(tree);
  for (const name of ["Alpha Repo", "Worker Space", "Shell Only", "Remote API"]) {
    assert.ok(text.includes(name), `open picker lists "${name}"`);
  }
});

test("7d. Selecting a space updates repo and machine and binds boundSpace only for explicit folders", async () => {
  const env = resetSpacesEnv();
  const state = makeBaseState();
  env.props = { role: "overlay", overlayKind: "spawn-agent", overlay: "ov-spawn-agent", repo: "/work/alpha" };
  const view = createView("overlay", env.props, state);
  const render = () => renderWithGuard(env, () => overlayRegistryMod.renderOverlay(view, env.createCx(), env.theme, state));
  const notTrigger = (n) => typeof n._id === "string" && n._id === "ov-spawn-repo-spaces";

  let tree = render();
  findById(tree, "ov-spawn-repo-spaces")._handlers.click({}, env.createCx());
  tree = render();
  const remoteItem = deepestClickable(tree, /Remote API/, notTrigger);
  assert.ok(remoteItem, "expected a selectable Remote API item");
  remoteItem._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(view.overlayState.repo, "/srv/api");
  assert.equal(view.overlayState.machine, "dev-box-01");
  assert.equal(boundSpaceId(view.overlayState.boundSpace), "dev-box-01/sp-r1");

  tree = render();
  findById(tree, "ov-spawn-repo-spaces")._handlers.click({}, env.createCx());
  tree = render();
  deepestClickable(tree, /Shell Only/, notTrigger)._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(view.overlayState.repo, "/work/shellonly", "blank-folder space falls back to its terminal cwd");
  assert.equal(view.overlayState.machine, "local");
  assert.equal(boundSpaceId(view.overlayState.boundSpace), "", "cwd-inferred folders never bind boundSpace");
});

test("7e. Spawn passes --space machine/bareId only while the binding is active, and drops it visibly on repo/machine change", async () => {
  const env = resetSpacesEnv();
  const state = makeBaseState();

  const localProps = await managedProps("spawn-agent", "sp-alpha", env);
  const local = await mountOverlay(env, localProps, state);
  assert.equal(hasNotice(local.render(), ANY_BINDING_NOTICE), false, "fresh binding is active with no notice");
  assert.equal(spaceArgOf(await submitSpawn(env, local.view, local.render)), "local/sp-alpha");

  const remoteProps = await managedProps("spawn-agent", "dev-box-01/sp-r1", env);
  const remote = await mountOverlay(env, remoteProps, state);
  assert.equal(spaceArgOf(await submitSpawn(env, remote.view, remote.render)), "dev-box-01/sp-r1");

  remote.view.overlayState.repo = "/srv/other";
  remote.view.overlayState.repoDirty = true;
  assert.equal(hasNotice(remote.render(), BINDING_NOTICE.drift), true, "repo change drops the binding with a visible notice");
  assert.equal(spaceArgOf(await submitSpawn(env, remote.view, remote.render)), null);

  remote.view.overlayState.repo = "/srv/api";
  remote.view.overlayState.machine = "local";
  assert.equal(hasNotice(remote.render(), BINDING_NOTICE.drift), true, "machine change drops the binding with a visible notice");
  assert.equal(spaceArgOf(await submitSpawn(env, remote.view, remote.render)), null);
});

test("7f. spaceBinding drops when the team CLI lacks --space support", async () => {
  const env = resetSpacesEnv();
  const state = makeBaseState();
  const props = await managedProps("spawn-agent", "sp-alpha", env);
  const oldCli = await mountOverlay(env, props, state, {
    supportsSpace: false,
    clientInstance: new clientMod.TeamClient(),
  });
  const tree = oldCli.render();
  assert.equal(hasNotice(tree, BINDING_NOTICE.oldCli), true, "unsupported CLI shows an upgrade-CLI notice");
  assert.equal(hasNotice(tree, BINDING_NOTICE.headless), false, "older CLI is not reported as a headless subordinate");
  assert.equal(spaceArgOf(await submitSpawn(env, oldCli.view, oldCli.render)), null);
});

test("7g. Standalone Create Temp submits spawn --space; a Lead-bound temp stays headless with a visible note", async () => {
  const env = resetSpacesEnv();
  const state = makeBaseState();

  const tempProps = await managedProps("create-temp", "sp-alpha", env);
  const temp = await mountOverlay(env, tempProps, state);
  assert.equal(boundSpaceId(temp.view.overlayState.boundSpace), "sp-alpha");
  assert.equal(hasNotice(temp.render(), ANY_BINDING_NOTICE), false, "standalone temp binding is active with no notice");
  fillCreateTempForm(temp.view);
  const standaloneArgs = await submitLaunch(env, temp.view, temp.render, "ov-create-temp-submit");
  assert.equal(standaloneArgs[0], "spawn", `expected a team spawn argv, got ${JSON.stringify(standaloneArgs)}`);
  assert.equal(spaceArgOf(standaloneArgs), "local/sp-alpha", "standalone Create Temp passes --space machine/bareId");

  temp.view.overlayState.leadAddr = "t-lead";
  assert.equal(hasNotice(temp.render(), BINDING_NOTICE.headless), true, "Lead-bound temp shows the headless (not applied) note");
  const leadBoundArgs = await submitLaunch(env, temp.view, temp.render, "ov-create-temp-submit");
  assert.equal(leadBoundArgs[0], "spawn");
  assert.equal(spaceArgOf(leadBoundArgs), null, "Lead-bound temp never passes --space");
});

test("7h. Load Team submits teams launch --space; a member override moving the Lead off-machine drops it without changing ov.machine", async () => {
  const env = resetSpacesEnv();
  const state = makeBaseState();

  const teamProps = await managedProps("load-team", "dev-box-01/sp-r1", env, { teamSlug: "squad" });
  const team = await mountOverlay(env, teamProps, state);
  assert.equal(boundSpaceId(team.view.overlayState.boundSpace), "dev-box-01/sp-r1");
  assert.equal(team.view.overlayState.machine, "dev-box-01");
  assert.equal(hasNotice(team.render(), ANY_BINDING_NOTICE), false, "Lead on the bound machine keeps the binding active");
  const activeArgs = await submitLaunch(env, team.view, team.render, "ov-team-launch");
  assert.deepEqual(activeArgs.slice(0, 3), ["teams", "launch", "squad"], `expected teams launch argv, got ${JSON.stringify(activeArgs)}`);
  assert.equal(spaceArgOf(activeArgs), "dev-box-01/sp-r1", "Load Team passes --space machine/bareId");

  env.sharedMap.set(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES, { squad: { lead: { machine: "local" } } });
  const tree = team.render();
  assert.equal(team.view.overlayState.machine, "dev-box-01", "ov.machine stays on the bound space's machine");
  assert.equal(boundSpaceId(team.view.overlayState.boundSpace), "dev-box-01/sp-r1", "boundSpace is retained, only evaluated inactive");
  assert.equal(hasNotice(tree, BINDING_NOTICE.drift), true, "Lead machine mismatch drops the space binding with a visible notice");
  const droppedArgs = await submitLaunch(env, team.view, team.render, "ov-team-launch");
  assert.deepEqual(droppedArgs.slice(0, 3), ["teams", "launch", "squad"]);
  assert.equal(spaceArgOf(droppedArgs), null, "Lead on another machine never passes --space");
});

test("7i. evaluateSpaceBinding activates only on matching repo/machine, standalone, Lead-machine match, and CLI support", async () => {
  resetSpacesEnv();
  const picker = await import(SPACE_PICKER_PATH);
  const local = Object.freeze({ id: "sp-alpha", bareId: "sp-alpha", machine: "local", repo: "/work/alpha" });
  const remote = Object.freeze({ id: "dev-box-01/sp-r1", bareId: "sp-r1", machine: "dev-box-01", repo: "/srv/api" });
  // Frozen inputs: evaluation is pure and never rewrites repo/machine on the caller's state.
  const evaluate = (bound, opts) => picker.evaluateSpaceBinding(bound, Object.freeze({ ...opts }));

  const repoMatch = evaluate(local, { repo: "/work/alpha", machine: "local", cliSupportsSpace: true });
  assert.equal(repoMatch.active, true, "matching repo + machine is active");
  assert.equal(repoMatch.qualifiedSpaceId, "local/sp-alpha");
  assert.ok(!repoMatch.dropReason, "an active binding has no dropReason");

  const remoteMatch = evaluate(remote, { repo: "/srv/api", machine: "dev-box-01", leadMachine: "dev-box-01" });
  assert.equal(remoteMatch.active, true, "unknown CLI support (probe pending) and a matching Lead machine stay active");
  assert.equal(remoteMatch.qualifiedSpaceId, "dev-box-01/sp-r1");

  const repoDrift = evaluate(remote, { repo: "/srv/other", machine: "dev-box-01", cliSupportsSpace: true });
  assert.equal(repoDrift.active, false);
  assert.ok(!repoDrift.qualifiedSpaceId);
  assert.match(String(repoDrift.dropReason || ""), /dropped/i);
  assert.match(String(repoDrift.dropReason || ""), /repo/i);

  const machineDrift = evaluate(remote, { repo: "/srv/api", machine: "local", cliSupportsSpace: true });
  assert.equal(machineDrift.active, false);
  assert.match(String(machineDrift.dropReason || ""), /dropped/i);
  assert.match(String(machineDrift.dropReason || ""), /machine/i);

  const subordinate = evaluate(local, { repo: "/work/alpha", machine: "local", leadAddr: "t-lead", cliSupportsSpace: true });
  assert.equal(subordinate.active, false, "Lead-bound (subordinate) launches drop the binding");
  assert.match(String(subordinate.dropReason || ""), BINDING_NOTICE.headless);

  const leadElsewhere = evaluate(remote, { repo: "/srv/api", machine: "dev-box-01", leadMachine: "local", cliSupportsSpace: true });
  assert.equal(leadElsewhere.active, false, "leadMachine !== machine drops the binding");
  assert.ok(!leadElsewhere.qualifiedSpaceId);
  assert.match(String(leadElsewhere.dropReason || ""), /dropped/i);

  const oldCli = evaluate(local, { repo: "/work/alpha", machine: "local", cliSupportsSpace: false });
  assert.equal(oldCli.active, false, "cliSupportsSpace === false drops the binding");
  assert.match(String(oldCli.dropReason || ""), BINDING_NOTICE.oldCli);

  const unbound = evaluate(null, { repo: "/work/alpha", machine: "local", cliSupportsSpace: true });
  assert.equal(unbound.active, false);
  assert.ok(!unbound.qualifiedSpaceId);
  assert.ok(!unbound.dropReason, "no binding means nothing was dropped");
});

test("7j. renderSpaceBindingHint renders the dropReason under the given string id and nothing for active or unbound bindings", async () => {
  const env = resetSpacesEnv();
  const picker = await import(SPACE_PICKER_PATH);
  const remote = Object.freeze({ id: "dev-box-01/sp-r1", bareId: "sp-r1", machine: "dev-box-01", repo: "/srv/api" });

  const drift = picker.evaluateSpaceBinding(remote, { repo: "/srv/other", machine: "dev-box-01", cliSupportsSpace: true });
  const hint = picker.renderSpaceBindingHint(env.theme, "ov-test-space-hint", drift);
  assert.ok(hint, "a dropped binding renders a visible hint");
  assert.ok(findById(hint, "ov-test-space-hint"), "hint carries the caller's string id");
  assert.ok(textOf(hint).includes(String(drift.dropReason)), "hint shows the dropReason text");

  const oldCli = picker.evaluateSpaceBinding(remote, { repo: "/srv/api", machine: "dev-box-01", cliSupportsSpace: false });
  assert.match(textOf(picker.renderSpaceBindingHint(env.theme, "ov-test-space-hint", oldCli)), BINDING_NOTICE.oldCli);

  for (const [label, evalResult] of [
    ["active", picker.evaluateSpaceBinding(remote, { repo: "/srv/api", machine: "dev-box-01", cliSupportsSpace: true })],
    ["unbound", picker.evaluateSpaceBinding(null, { repo: "/srv/api", machine: "dev-box-01", cliSupportsSpace: true })],
  ]) {
    const quiet = picker.renderSpaceBindingHint(env.theme, "ov-test-space-hint", evalResult);
    assert.ok(!quiet || !ANY_BINDING_NOTICE.test(textOf(quiet)), `${label} binding renders no drop notice`);
  }
});

// ---------------------------------------------------------------------------
// 8. Omnibar `tab` verb + SPACE fuzzy results, shells data/header
// ---------------------------------------------------------------------------

async function mountOmnibar(env, state) {
  env.props = { role: "overlay", overlayKind: "omnibar", overlay: "ov-omni-space" };
  const view = createView("overlay", env.props, state);
  const render = () => renderWithGuard(env, () => overlayRegistryMod.renderOverlay(view, env.createCx(), env.theme, state));
  return { view, render };
}

function omnibarItems(tree) {
  const items = [];
  for (let i = 0; ; i += 1) {
    const el = findById(tree, `ov-omnibar-item-${i}`);
    if (!el) break;
    const parts = collectText(el);
    items.push({ el, badge: String(parts[0] || ""), text: textOf(el) });
  }
  return items;
}

test("8a. Omnibar fuzzy SPACE matches rank strictly below saved views, live agents, and beads; bare Enter resumes the space", async () => {
  const env = resetSpacesEnv();
  await import(OMNIBAR_PLACES_PATH);
  const state = makeBaseState({
    beads: [{ id: "herdr-77", title: "alpha bug", status: "open", priority: 2 }],
  });
  helpersMod.upsertSavedView({ name: "Alpha Board", view: "board", project: "all", machine: "all", filters: {} });
  const omni = await mountOmnibar(env, state);

  omni.view.overlayState.query = "alpha";
  const items = omnibarItems(omni.render());
  const spaceIdx = items.map((it, i) => (it.badge === "SPACE" ? i : -1)).filter((i) => i >= 0);
  assert.ok(spaceIdx.length >= 1, `expected a SPACE result, got ${JSON.stringify(items.map((i) => i.badge))}`);
  assert.ok(items[spaceIdx[0]].text.includes("Alpha Repo"));
  const firstSpace = Math.min(...spaceIdx);
  for (const badge of ["SAVED", "AGENT", "BEAD"]) {
    const idxs = items.map((it, i) => (it.badge === badge ? i : -1)).filter((i) => i >= 0);
    assert.ok(idxs.length >= 1, `fixture should produce a ${badge} result`);
    assert.ok(Math.max(...idxs) < firstSpace, `${badge} results must rank above SPACE results`);
  }

  omni.view.overlayState.query = "Shell Only";
  omni.view.overlayState.selectedIndex = 0;
  const shellItems = omnibarItems(omni.render());
  assert.equal(shellItems[0]?.badge, "SPACE");
  env.runCalls.length = 0;
  findById(omni.render(), "ov-omnibar-body")._handlers.key_down({ key: "enter" }, env.createCx());
  await env.flushSpawns();
  assert.ok(runCallsOf(env, "agent.focus").some((c) => c.args.terminal === "t-shell"), "bare Enter resumes the space");
  assert.equal(runCallsOf(env, "tab.new").length, 0, "bare Enter never spawns");
  assert.equal(runCallsOf(env, "space.new").length, 0);
});

test("8b. Omnibar `tab [shell|HARNESS] [SPACE]` launches via tab.new with host/folder disambiguation and no `in` verb", async () => {
  const env = resetSpacesEnv();
  env.spaces = [
    ...env.spaces,
    { id: "sp-svc", name: "svc", named: true, folder: "/work/svc", machine: null, tabs: [] },
    { id: "sp-svc2", name: "svc", named: true, folder: "/work/svc2", machine: null, tabs: [] },
    { id: "dev-box-01/sp-svc-r", name: "svc", named: true, folder: "/srv/svc", machine: "dev-box-01", tabs: [] },
  ];
  await import(OMNIBAR_PLACES_PATH);
  assert.equal(omnibarMod.parseOmnibarQuery("tab shell Alpha").verb, "tab");
  assert.notEqual(omnibarMod.parseOmnibarQuery("in Alpha").verb, "in", "there is no `in` verb");

  const state = makeBaseState();
  const omni = await mountOmnibar(env, state);

  omni.view.overlayState.query = "tab shell Alpha";
  omni.view.overlayState.selectedIndex = 0;
  omni.render();
  env.runCalls.length = 0;
  findById(omni.render(), "ov-omnibar-body")._handlers.key_down({ key: "enter" }, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(runCallsOf(env, "tab.new").map((c) => c.args), [{ space: "sp-alpha", folder: "/work/alpha", focus: false }]);

  omni.view.overlayState.query = "tab shell svc";
  omni.view.overlayState.selectedIndex = 0;
  const svcItems = omnibarItems(omni.render()).filter((it) => /\bsvc\b/.test(it.text));
  assert.equal(svcItems.length, 3, "one tab target per same-named space");
  assert.equal(new Set(svcItems.map((it) => it.text)).size, 3, "same-named spaces are disambiguated");
  assert.ok(svcItems.some((it) => it.text.includes("dev-box-01")), "different hosts show the host");
  assert.ok(svcItems.some((it) => it.text.includes("/work/svc2")), "same host shows the folder");
  const remoteItem = svcItems.find((it) => it.text.includes("dev-box-01"));
  env.runCalls.length = 0;
  remoteItem.el._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(runCallsOf(env, "tab.new").map((c) => c.args), [
    { space: "dev-box-01/sp-svc-r", folder: "/srv/svc", focus: false },
  ]);

  omni.view.overlayState.query = "tab claude Alpha";
  omni.view.overlayState.selectedIndex = 0;
  omni.render();
  await env.flushSpawns();
  omni.render();
  env.runCalls.length = 0;
  findById(omni.render(), "ov-omnibar-body")._handlers.key_down({ key: "enter" }, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(runCallsOf(env, "tab.new").map((c) => c.args), [
    { space: "sp-alpha", folder: "/work/alpha", argv: ["claude"], focus: false },
  ]);
  assert.equal(runCallsOf(env, "space.new").length, 0);
});

test("8c. collectRoomShells populates spaceId on shell entries even when ctx is null", () => {
  const env = resetSpacesEnv();
  const state = makeBaseState();
  const data = shellsDataMod.collectRoomShells(null, state, env.terminals, env.machines);
  const local = data.all.find((s) => s.address === "t-shell");
  assert.ok(local, "expected the local shell entry");
  assert.equal(local.spaceId, "sp-shells");
  const remote = data.all.find((s) => s.address === "dev-box-01/t-rshell");
  assert.ok(remote, "expected the remote shell entry");
  assert.match(String(remote.spaceId || ""), /sp-r1$/);
});

test("8d. Shells header + Agent opens space-menu for spaced shells and a prefilled spawn-agent for unspaced shells", () => {
  const env = resetSpacesEnv();
  env.terminals = [
    ...env.terminals,
    { address: "t-loose", name: "loose", state: "live", status: "idle", cwd: "/work/loose", program: shellProgram() },
  ];
  const state = makeBaseState();
  const view = createView("shells-header", {}, state);
  const counts = spyFfi(env);

  env.sharedMap.set(SHARED_KEYS.SELECTED_SHELL, "t-shell");
  resetCounts(counts);
  let tree = renderWithGuard(env, () => shellsHeaderMod.renderShellsHeader(view, env.createCx(), env.theme, state));
  for (const prop of ["terminals", "agents", "spaces", "panes", "machines", "focused"]) {
    assert.ok((counts[prop] || 0) <= 1, `shells header: expected <= 1 ${prop}() call, got ${counts[prop]}`);
  }
  let addBtn = findById(tree, "shells-hdr-new-agent");
  assert.ok(addBtn, "expected #shells-hdr-new-agent");
  assert.match(textOf(addBtn), /\+ Agent/);
  assert.equal(typeof addBtn._handlers["mouse_down:left"], "function", "window_drag header button stops mouse_down propagation");
  addBtn._handlers.click({}, env.createCx());
  assert.equal(env.openOverlayCalls.at(-1)?.props?.overlayKind, "space-menu");

  env.sharedMap.set(SHARED_KEYS.SELECTED_SHELL, "t-loose");
  tree = renderWithGuard(env, () => shellsHeaderMod.renderShellsHeader(view, env.createCx(), env.theme, state));
  addBtn = findById(tree, "shells-hdr-new-agent");
  assert.ok(addBtn?._handlers?.click);
  const before = env.openOverlayCalls.length;
  addBtn._handlers.click({}, env.createCx());
  assert.equal(env.openOverlayCalls.length, before + 1);
  const call = env.openOverlayCalls.at(-1);
  assert.equal(call.props.overlayKind, "spawn-agent", "unspaced shells never open space-menu");
  assert.equal(call.props.repo, "/work/loose");
  assert.equal(call.props.machine, "local");
  assert.equal(boundSpaceId(call.props.boundSpace), "");
});
