import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  sidebarMod,
  overlayRegistryMod,
  findById,
  makeBaseState as _makeBaseState,
  createView as _createView,
  renderWithGuard,
} from "./_mod_test_helpers.mjs";

// Follow-ups to the space-binding feature: `--lead human` on standalone space-bound spawns,
// the Add agent / Spaces launcher split button, and the shared active-team-members helper.

const placeLaunch = await import("../herdr/mods/team/views/helpers/place_launch.js");
const spaceIndex = await import("../herdr/mods/team/views/helpers/space_index.js");
const spacePicker = await import("../herdr/mods/team/views/space_picker.js");
const loadTeamSubmit = await import("../herdr/mods/team/views/overlays/load_team_submit.js");

const CLAUDE = Object.freeze({ key: "claude", name: "Claude", shell: false, agent: true, run: ["claude"], installed: true });

function makeBaseState(overrides = {}) {
  return _makeBaseState({
    apiVersion: 2,
    hubFeatures: ["activity"],
    agentProfiles: [
      { slug: "coder", display_name: "Worker Coder", role: "Implementer", harness: "claude", model: "sonnet", groups: [] },
    ],
    ...overrides,
  });
}

function createView(role, propOverrides = {}, state = null) {
  return _createView(role, propOverrides, state, { configLoaded: true, hubToken: "hub-tok", bdToken: "bd-tok" });
}

function resetEnv() {
  return resetHerdrTestEnv({
    validateElementMethods: "auto",
    machines: [{ name: null, layout: "ready" }],
    spaces: [
      {
        id: "sp-alpha", name: "Alpha Repo", named: true, folder: "/work/alpha", machine: null, status: "idle",
        tabs: [{ id: "tb-a1", name: "zsh", index: 0, named: false, active: true }],
      },
    ],
    panes: [{ pane: "pn-a1", terminal: "t-shell", tab: "tb-a1" }],
    terminals: [
      {
        address: "t-shell", name: "zsh-1", state: "live", status: "idle", space: "sp-alpha", cwd: "/work/alpha",
        program: { key: "zsh", name: "zsh", shell: true, agent: false },
      },
    ],
    agents: [],
    knownAgents: [CLAUDE],
  });
}

async function mountManagedOverlay(env, overlayKind, state) {
  env.execImpl = async (_cmd, args) =>
    Array.isArray(args) && args.includes("--help")
      ? { code: 0, stdout: "usage: team spawn AGENT [--on MACHINE] [--space SPACE]\n", stderr: "" }
      : { code: 0, stdout: "", stderr: "" };
  const idx = spaceIndex.buildSpaceEntryIndex({ spacesList: env.spaces, panesList: env.panes, connectedMachines: env.machines });
  placeLaunch.openManagedLaunchForSpace(overlayKind, idx.byId.get("sp-alpha"));
  env.props = { ...env.openOverlayCalls.at(-1).props, role: "overlay", overlay: `ov-${overlayKind}` };
  const view = createView("overlay", env.props, state);
  placeLaunch.probeCliSupportsSpace(view, env.createCx());
  await env.flushSpawns();
  const render = () => renderWithGuard(env, () => overlayRegistryMod.renderOverlay(view, env.createCx(), env.theme, state));
  render();
  await env.flushSpawns();
  return { view, render };
}

async function submitLaunch(env, view, render, submitId) {
  const cliCalls = [];
  view.client.runTeamCli = async (args) => {
    if (args[0] === "models") return { ok: true, data: { models: [], thinking_levels: [] } };
    cliCalls.push(args);
    return { ok: true, data: { terminal: "t-spawned" } };
  };
  view.client.convertAgentProfile = async ({ data }) => ({ markdown: `---\nslug: ${data?.slug || "temp"}\n---\n`, profile: data });
  view.overlayState.busy = false;
  const submit = findById(render(), submitId);
  assert.ok(submit?._handlers?.click, `${submitId} must be enabled`);
  submit._handlers.click({}, env.createCx());
  await env.flushSpawns();
  view.overlayState.busy = false;
  return cliCalls.at(-1) || [];
}

function argAfter(args, flag) {
  const i = args.indexOf(flag);
  return i >= 0 ? args[i + 1] : null;
}

test("openManagedLaunchForSpace binds boundSpace through createSpaceBinding (re-exported by space_picker.js)", () => {
  const env = resetEnv();
  assert.equal(spacePicker.createSpaceBinding, spaceIndex.createSpaceBinding);
  const idx = spaceIndex.buildSpaceEntryIndex({ spacesList: env.spaces, panesList: env.panes, connectedMachines: env.machines });
  const entry = idx.byId.get("sp-alpha");
  placeLaunch.openManagedLaunchForSpace("spawn-agent", entry);
  assert.deepEqual(env.openOverlayCalls.at(-1).props.boundSpace, spaceIndex.createSpaceBinding(entry));
});

test("Spawn Agent pins --lead human only for a standalone space-bound spawn", async () => {
  const env = resetEnv();
  const state = makeBaseState();
  const { view, render } = await mountManagedOverlay(env, "spawn-agent", state);
  view.overlayState.agentSlug = "coder";

  const standalone = await submitLaunch(env, view, render, "ov-spawn-submit");
  assert.equal(argAfter(standalone, "--space"), "local/sp-alpha");
  assert.equal(argAfter(standalone, "--lead"), "human", `expected --lead human, got ${JSON.stringify(standalone)}`);

  view.overlayState.asLead = true;
  const asLead = await submitLaunch(env, view, render, "ov-spawn-submit");
  assert.equal(argAfter(asLead, "--space"), "local/sp-alpha");
  assert.equal(asLead.includes("--lead"), false, "a Lead spawn never pins --lead human");
  view.overlayState.asLead = false;

  view.overlayState.repo = "/work/other";
  view.overlayState.repoDirty = true;
  const unbound = await submitLaunch(env, view, render, "ov-spawn-submit");
  assert.equal(argAfter(unbound, "--space"), null);
  assert.equal(unbound.includes("--lead"), false, "no --space means no --lead human");
});

test("Create Temp pins --lead human for a standalone space-bound temp but keeps a Lead-bound temp's --lead", async () => {
  const env = resetEnv();
  const state = makeBaseState();
  const { view, render } = await mountManagedOverlay(env, "create-temp", state);
  const ed = view.overlayState.agentEd;
  ed.displayNameVal = "Space Temp";
  ed.modelVal = "opus";
  ed.roleVal = "Implementer";

  const standalone = await submitLaunch(env, view, render, "ov-create-temp-submit");
  assert.equal(argAfter(standalone, "--space"), "local/sp-alpha");
  assert.equal(argAfter(standalone, "--lead"), "human", `expected --lead human, got ${JSON.stringify(standalone)}`);

  view.overlayState.leadAddr = "t-lead";
  const leadBound = await submitLaunch(env, view, render, "ov-create-temp-submit");
  assert.equal(argAfter(leadBound, "--space"), null);
  assert.equal(argAfter(leadBound, "--lead"), "t-lead");
  assert.equal(leadBound.filter((a) => a === "--lead").length, 1);
});

test("Sidebar joins the 28px Spaces launcher trigger onto Add agent in one split container", () => {
  const env = resetEnv();
  const state = makeBaseState({ hubOnline: false, offlineReason: "team-hub is offline" });
  const view = createView("sidebar", {}, state);
  const tree = renderWithGuard(env, () => sidebarMod.renderSidebar(view, env.createCx(), env.theme, state));

  const split = findById(tree, "team-add-agent-split");
  assert.ok(split, "expected #team-add-agent-split");
  const callNames = (node) => (node?._calls || []).map(([m]) => m);
  assert.ok(callNames(split).includes("overflow_hidden"), "split container clips its rounded corners");
  assert.deepEqual((split._calls || []).find(([m]) => m === "gap")?.[1], [0]);

  const addAgent = findById(split, "team-btn-add-agent");
  const trigger = findById(split, "team-btn-spaces-launcher");
  assert.ok(addAgent && trigger, "Add agent and the launcher trigger live inside the split container");
  assert.equal(addAgent._handlers?.click, undefined, "Add agent is disabled while team-hub is offline");
  assert.equal(typeof trigger._handlers?.click, "function", "launcher trigger stays enabled while team-hub is offline");
  assert.deepEqual((trigger._calls || []).find(([m]) => m === "w")?.[1], [28]);
  assert.ok(callNames(trigger).includes("border_l"), "launcher trigger joins Add agent with a left border");
});

test("collectActiveTeamMembers mirrors the CLI's per-mode spawn set", () => {
  const lead = { agent: "lead", auto_spawn: true };
  const coder = { agent: "coder", auto_spawn: false };
  const tester = { agent: "tester", auto_spawn: true };
  const preset = { lead: "lead", members: [lead, coder, null, tester] };
  assert.deepEqual(loadTeamSubmit.collectActiveTeamMembers(preset, "team"), [lead, coder, tester]);
  assert.deepEqual(loadTeamSubmit.collectActiveTeamMembers(preset, "lead"), [lead]);
  assert.deepEqual(loadTeamSubmit.collectActiveTeamMembers(preset, "fanout"), [lead, tester]);
  const noAuto = { lead: "lead", members: [coder] };
  assert.deepEqual(loadTeamSubmit.collectActiveTeamMembers(noAuto, "fanout"), [coder], "fanout falls back to all members");
  assert.deepEqual(loadTeamSubmit.collectActiveTeamMembers(null, "team"), []);
});
