import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  clientMod,
  lifecycleMod,
  overlayRegistryMod,
  findById,
  makeBaseIdentityCtx,
  makeBaseState as _makeBaseState,
  createView as _createView,
  renderWithGuard,
} from "./_mod_test_helpers.mjs";

// Regression tests for the Herdr Space quick-launch hardening pass: fail-closed --space
// binding, machine-scoped space resolution, Load Team Lead precedence, explicit-space shell
// guards, detached launch polls and probes, navigation guards, and placement warnings.

const { SHARED_KEYS } = await import("../herdr/mods/team/constants.js");
const spaceIndexMod = await import("../herdr/mods/team/views/helpers/space_index.js");
const placeLaunch = await import("../herdr/mods/team/views/helpers/place_launch.js");
const picker = await import("../herdr/mods/team/views/space_picker.js");
const loadTeamSubmit = await import("../herdr/mods/team/views/overlays/load_team_submit.js");
const spaceGroupsMod = await import("../herdr/mods/team/views/sidebar/space_groups.js");
const focusMod = await import("../herdr/mods/team/views/helpers/focus.js");
const shellOverlayMod = await import("../herdr/mods/team/views/overlays/shell.js");

const CLAUDE = Object.freeze({ key: "claude", name: "Claude", shell: false, agent: true, run: ["claude"], installed: true });

function shellProgram(key = "zsh") {
  return { key, name: key, shell: true, agent: false };
}

function fixture() {
  return {
    machines: [{ name: null, layout: "ready" }, { name: "dev-box-01", layout: "ready" }],
    spaces: [
      {
        id: "sp-alpha", name: "Alpha Repo", folder: "/work/alpha", machine: null,
        tabs: [{ id: "tb-a1", name: "lead", index: 0, active: true }],
      },
      {
        id: "dev-box-01/sp-r1", name: "Remote API", folder: "/srv/api", machine: "dev-box-01",
        tabs: [{ id: "dev-box-01/tb-r1", name: "bash", index: 0, active: true }],
      },
    ],
    panes: [
      { pane: "pn-a1", terminal: "t-lead", tab: "tb-a1" },
      { pane: "dev-box-01/pn-r1", terminal: "dev-box-01/t-rshell", tab: "dev-box-01/tb-r1" },
    ],
    terminals: [
      {
        address: "t-lead", name: "alpha-lead", state: "live", status: "idle", space: "sp-alpha", cwd: "/work/alpha",
        program: { key: "claude", name: "Claude", shell: false, agent: true },
        labels: { "team.agent": "lead", "team.lead": "1" },
      },
      {
        address: "dev-box-01/t-rshell", name: "bash-r", state: "live", status: "idle", space: "sp-r1", cwd: "/srv/api",
        program: shellProgram("bash"),
      },
    ],
    agents: [{ address: "t-lead", status: "idle", space: "sp-alpha", tab: "tb-a1" }],
  };
}

function resetEnv(overrides = {}) {
  return resetHerdrTestEnv({
    validateElementMethods: "auto",
    ...fixture(),
    knownAgents: [CLAUDE],
    knownAgentsByMachine: { "": [CLAUDE], local: [CLAUDE], "dev-box-01": [CLAUDE] },
    ...overrides,
  });
}

function makeBaseState(overrides = {}) {
  return _makeBaseState({ apiVersion: 2, hubFeatures: ["activity"], ...overrides });
}

function createView(role, props = {}, state = null, opts = {}) {
  return _createView(role, props, state, { configLoaded: true, hubToken: "hub-tok", bdToken: "bd-tok", ...opts });
}

function buildIndex(env, cards = []) {
  return spaceIndexMod.buildSpaceEntryIndex({
    spacesList: env.spaces,
    allTerminals: env.terminals,
    panesList: env.panes,
    connectedMachines: env.machines,
    cards,
  });
}

function runCallsOf(env, cmd) {
  return env.runCalls.filter((c) => c.cmd === cmd);
}

function addTerminalInSpace(env, spaceId, term) {
  const tabId = `tb-new-${term.address}`;
  env.spaces = env.spaces.map((s) => (s.id === spaceId
    ? { ...s, tabs: [...s.tabs.map((tb) => ({ ...tb, active: false })), { id: tabId, name: "new", index: s.tabs.length, active: true }] }
    : s));
  env.panes = [...env.panes, { pane: `pn-${tabId}`, terminal: term.address, tab: tabId }];
  env.terminals = [...env.terminals, { state: "live", status: "idle", space: spaceId, ...term }];
}

// Makes run("tab.new") throw like an older herdr-app without the command.
function throwOnTabNew(env) {
  const calls = env.runCalls;
  env.runCalls = {
    push(entry) {
      if (entry.cmd === "tab.new") throw new Error("unknown command tab.new");
      calls.push(entry);
    },
    filter: (fn) => calls.filter(fn),
    get length() {
      return calls.length;
    },
  };
  return () => {
    env.runCalls = calls;
  };
}

function installCliHelp(env, supportsSpace) {
  const helpCalls = [];
  env.execImpl = async (_cmd, args) => {
    if (Array.isArray(args) && args.includes("--help")) {
      helpCalls.push(args);
      return { code: 0, stdout: `usage: team spawn AGENT${supportsSpace ? " [--space SPACE]" : ""}\n`, stderr: "" };
    }
    return { code: 0, stdout: "", stderr: "" };
  };
  return helpCalls;
}

function withFakeNow(startMs) {
  const realNow = Date.now;
  let now = startMs;
  Date.now = () => now;
  return {
    advance(ms) {
      now += ms;
    },
    restore() {
      Date.now = realNow;
    },
  };
}

function bgClientView(env, state) {
  const view = createView("sidebar", {}, state, { clientInstance: new clientMod.TeamClient() });
  const tasks = [];
  view.client._hasBgLoop = true;
  view.client.enqueueBgTask = (fn) => tasks.push(fn);
  return { view, tasks };
}

test("evaluateSpaceBinding fails closed while the CLI probe is pending (null) and accepts canonical core: machines", () => {
  resetEnv();
  const bound = { id: "sp-alpha", bareId: "sp-alpha", machine: "local", repo: "/work/alpha" };
  const pending = picker.evaluateSpaceBinding(bound, { repo: "/work/alpha", machine: "local", cliSupportsSpace: null });
  assert.equal(pending.active, false);
  assert.equal(pending.qualifiedSpaceId, "");
  assert.match(pending.dropReason, /Checking team CLI/);
  assert.deepEqual(picker.spaceBindingArgs(pending), []);

  const unknown = picker.evaluateSpaceBinding(bound, { repo: "/work/alpha", machine: "local" });
  assert.equal(unknown.active, true, "callers that do not gate on the CLI stay active");

  const canonical = picker.evaluateSpaceBinding(
    { id: "core:abc/sp-c", bareId: "sp-c", machine: "core:abc", repo: "/srv/c" },
    { repo: "/srv/c", machine: "core:abc", cliSupportsSpace: true },
  );
  assert.equal(canonical.active, true);
  assert.equal(canonical.qualifiedSpaceId, "core:abc/sp-c");
});

test("resolveSpaceEntry never resolves a bare id on a remote machine to a same-named local space", () => {
  const env = resetEnv();
  env.spaces = [...env.spaces, { id: "sp-shared", name: "Local Shared", folder: "/work/shared", machine: null, tabs: [] }];
  const idx = buildIndex(env);
  assert.equal(spaceIndexMod.resolveSpaceEntry(idx, "sp-shared", "dev-box-01"), null, "no local fallback for a remote bare id");
  assert.equal(spaceIndexMod.resolveSpaceEntry(idx, "sp-shared", "local")?.id, "sp-shared");
  assert.equal(spaceIndexMod.resolveSpaceEntry(idx, "local/sp-shared")?.id, "sp-shared", "local/ prefix is stripped");
  assert.equal(spaceIndexMod.resolveSpaceEntry(idx, "sp-r1", "dev-box-01")?.id, "dev-box-01/sp-r1");
  assert.equal(spaceIndexMod.resolveSpaceEntry(idx, "dev-box-01/sp-r1", "local"), null, "machine mismatch is rejected");
  assert.equal(spaceIndexMod.resolveSpaceEntry(idx, "dev-box-01/sp-r1")?.id, "dev-box-01/sp-r1");

  const remoteCard = { address: "dev-box-01/t-x", machine: "dev-box-01", spaceKey: "sp-shared", labels: {} };
  const cardIdx = buildIndex(env, [remoteCard]);
  assert.equal(cardIdx.spacesWithAgents.has("sp-shared"), false, "a remote card never occupies a local space");
  assert.equal(cardIdx.spaceIdByCard.get(remoteCard), "");
});

test("buildSpaceEntryIndex de-duplicates colliding safeIds and records spaceIdByCard used by space groups", () => {
  const env = resetEnv();
  env.spaces = [
    ...env.spaces,
    { id: "sp.dup", name: "Dot", folder: "/work/dot", machine: null, tabs: [] },
    { id: "sp-dup", name: "Dash", folder: "/work/dash", machine: null, tabs: [] },
  ];
  const card = { address: "t-lead", machine: "local", herdrTarget: { spaceId: "sp-alpha" }, labels: {} };
  const idx = buildIndex(env, [card]);
  assert.equal(idx.byId.get("sp.dup").safeId, "sp-dup");
  assert.equal(idx.byId.get("sp-dup").safeId, "sp-dup-2", "only an actual collision gets a suffix");
  assert.equal(idx.byId.get("sp-alpha").safeId, "sp-alpha");
  assert.equal(new Set(idx.entries.map((e) => e.safeId)).size, idx.entries.length);
  assert.equal(idx.spaceIdByCard.get(card), "sp-alpha");
  assert.equal(idx.byId.get("dev-box-01/sp-r1").shellCount, 1);

  const groups = spaceGroupsMod.groupSidebarRowsBySpace([{ depth: 0, card }], env.spaces, { spaceEntryIndex: idx });
  assert.deepEqual(groups.map((g) => g.key), ["sp-alpha"]);
});

test("Load Team Lead precedence matches the CLI: override, else --on; fanout has a Lead only for an auto-spawned preset.lead without a bead", async () => {
  const env = resetEnv();
  installCliHelp(env, true);
  const view = createView("overlay", {}, makeBaseState());
  placeLaunch.probeCliSupportsSpace(view, env.createCx());
  await env.flushSpawns();
  assert.equal(placeLaunch.getCliSupportsSpace(view), true);

  const ov = { boundSpace: { id: "dev-box-01/sp-r1", bareId: "sp-r1", machine: "dev-box-01", repo: "/srv/api" }, repo: "/srv/api" };
  const preset = {
    slug: "squad",
    lead: "lead",
    members: [
      { agent: "lead", auto_spawn: true, machine: "other-box" },
      { agent: "coder", auto_spawn: true, machine: null },
    ],
  };
  const evalWith = (extra) => loadTeamSubmit.evaluateLoadTeamSpaceBinding(view, ov, {
    preset, selectedMode: "team", selectedBead: "", selectedMachine: "dev-box-01", teamOverrides: {}, ...extra,
  });
  assert.equal(evalWith({}).active, true, "--on wins over the preset member machine");
  assert.equal(evalWith({ selectedMode: "lead" }).active, true);
  assert.equal(evalWith({ teamOverrides: { lead: { machine: "default" } } }).active, true);
  assert.match(evalWith({ teamOverrides: { lead: { machine: "local" } } }).dropReason, /Lead launches on local/);

  assert.equal(evalWith({ selectedMode: "fanout" }).active, true, "fanout spawns an auto-spawned preset.lead");
  assert.match(evalWith({ selectedMode: "fanout", selectedBead: "b-1" }).dropReason, /no Lead/);
  const notAuto = { ...preset, members: [{ agent: "lead", auto_spawn: false }, { agent: "coder", auto_spawn: true }] };
  assert.match(evalWith({ selectedMode: "fanout", preset: notAuto }).dropReason, /no Lead/);
});

test("openAgentShell refuses mismatched or closed explicit spaces and survives a throwing tab.new", () => {
  const env = resetEnv();
  const state = makeBaseState({ identityContext: makeBaseIdentityCtx("dev-box-01"), identityStatus: "ready" });

  const mismatched = {
    address: "t-lead", canonicalMachine: "core:A-local", cwd: "/work/alpha",
    herdrTarget: { kind: "space", spaceId: "dev-box-01/sp-r1" }, labels: {},
  };
  const resMismatch = focusMod.openAgentShell(mismatched, state);
  assert.equal(runCallsOf(env, "tab.new").length, 0, "a remote-qualified space never hosts a local agent's shell");
  assert.equal(resMismatch.cmd, "space.new");

  env.runCalls.length = 0;
  const closed = { address: "t-lead", canonicalMachine: "core:A-local", cwd: "/work/alpha", labels: { "herdr.space": "sp-gone" } };
  const resClosed = focusMod.openAgentShell(closed, state);
  assert.equal(resClosed.ok, false);
  assert.match(resClosed.reason, /no longer open/);
  assert.equal(env.runCalls.length, 0);

  const restore = throwOnTabNew(env);
  try {
    const bound = { address: "t-lead", canonicalMachine: "core:A-local", cwd: "/work/alpha", labels: { "herdr.space": "sp-alpha" } };
    const res = focusMod.openAgentShell(bound, state);
    assert.equal(res.ok, false);
    assert.match(res.reason, /tab\.new/);
  } finally {
    restore();
  }
});

test("launchTabInSpace releases its lock and refuses cleanly when tab.new throws", () => {
  const env = resetEnv();
  const view = createView("sidebar", {}, makeBaseState());
  const entry = buildIndex(env).byId.get("sp-alpha");
  const restore = throwOnTabNew(env);
  try {
    const res = placeLaunch.launchTabInSpace(view, env.createCx(), entry, { kind: "shell" });
    assert.equal(res.ok, false);
    assert.match(res.reason, /tab\.new/);
  } finally {
    restore();
  }
  const retry = placeLaunch.launchTabInSpace(view, env.createCx(), entry, { kind: "shell" });
  assert.equal(retry.ok, true, "the failed launch released its single-flight lock");
  assert.equal(runCallsOf(env, "tab.new").length, 1);
});

test("launchTabInSpace polls on the surviving background loop, focuses the new tab, and remembers the harness", async () => {
  const env = resetEnv();
  const { view, tasks } = bgClientView(env, makeBaseState());
  const entry = buildIndex(env).byId.get("sp-alpha");
  const res = placeLaunch.launchTabInSpace(view, env.createCx(), entry, { kind: "agent", harness: CLAUDE, argv: CLAUDE.run });
  assert.equal(res.ok, true);
  assert.equal(tasks.length, 1, "the poll runs on client.enqueueBgTask");
  assert.equal(env.timers.length, 0, "no overlay-scoped timer is used");
  assert.deepEqual(placeLaunch.getLastHarness("local"), { key: "claude", name: "Claude" });

  let sleeps = 0;
  await tasks[0]({
    sleep: async () => {
      sleeps += 1;
      if (sleeps === 2) {
        addTerminalInSpace(env, "sp-alpha", {
          address: "t-new", name: "claude", cwd: "/work/alpha", program: { key: "claude", name: "Claude", shell: false, agent: true },
        });
      }
    },
    notify() {},
  });
  assert.ok(runCallsOf(env, "agent.focus").some((c) => c.args.terminal === "t-new"));
});

test("launchTabInSpace keeps focus when the stage view or focused terminal changed after the click", async () => {
  for (const move of ["view", "focused"]) {
    const env = resetEnv();
    env.focused = { terminal: "t-lead", agent: "t-lead" };
    const { view, tasks } = bgClientView(env, makeBaseState());
    placeLaunch.launchTabInSpace(view, env.createCx(), buildIndex(env).byId.get("sp-alpha"), { kind: "shell" });
    if (move === "view") env.sharedMap.set(SHARED_KEYS.VIEW, "board");
    else env.focused = { terminal: "dev-box-01/t-rshell", agent: "" };
    addTerminalInSpace(env, "sp-alpha", { address: "t-new-sh", name: "zsh", cwd: "/work/alpha", program: shellProgram() });
    await tasks[0]({ sleep: async () => {}, notify() {} });
    assert.equal(runCallsOf(env, "agent.focus").length, 0, `${move} change: focus is not stolen`);
    assert.match(JSON.stringify(env.notifyCalls.at(-1)), /focus unchanged/);
  }
});

test("fetchKnownAgentsCached and probeCliSupportsSpace detach onto the background loop", async () => {
  const env = resetEnv();
  installCliHelp(env, true);
  const { view, tasks } = bgClientView(env, makeBaseState());
  placeLaunch.fetchKnownAgentsCached(view.client, "local", null);
  placeLaunch.probeCliSupportsSpace(view, null);
  assert.equal(tasks.length, 2, "no overlay cx is required once the host loop runs");
  assert.equal(placeLaunch.getKnownAgentsState(view.client, "local").status, "loading");
  const asyncCx = { sleep: async () => {}, notify() {} };
  for (const task of tasks) await task(asyncCx);
  assert.equal(placeLaunch.getKnownAgentsState(view.client, "local").status, "ready");
  assert.equal(placeLaunch.getCliSupportsSpace(view), true);
});

test("probeCliSupportsSpace re-probes an unsupported CLI after 60s and evicts a stuck pending probe", async () => {
  const env = resetEnv();
  const clock = withFakeNow(5_000_000);
  try {
    const helpCalls = installCliHelp(env, false);
    const view = createView("sidebar", {}, makeBaseState(), { clientInstance: new clientMod.TeamClient() });
    placeLaunch.probeCliSupportsSpace(view, env.createCx());
    await env.flushSpawns();
    assert.equal(placeLaunch.getCliSupportsSpace(view), false);
    const firstCount = helpCalls.length;

    clock.advance(30_000);
    placeLaunch.probeCliSupportsSpace(view, env.createCx());
    await env.flushSpawns();
    assert.equal(helpCalls.length, firstCount, "unsupported result is cached for 60s");

    installCliHelp(env, true);
    clock.advance(31_000);
    placeLaunch.probeCliSupportsSpace(view, env.createCx());
    assert.equal(placeLaunch.getCliSupportsSpace(view), false, "a re-probe keeps the known-unsupported answer");
    await env.flushSpawns();
    assert.equal(placeLaunch.getCliSupportsSpace(view), true, "an in-session CLI upgrade recovers");

    const { view: bgView, tasks } = bgClientView(env, makeBaseState());
    placeLaunch.probeCliSupportsSpace(bgView, null);
    clock.advance(5_000);
    placeLaunch.probeCliSupportsSpace(bgView, null);
    assert.equal(tasks.length, 1, "a fresh pending probe is single-flight");
    clock.advance(4_000);
    placeLaunch.probeCliSupportsSpace(bgView, null);
    assert.equal(tasks.length, 2, "a probe pending for > 8s is evicted and retried");
    const asyncCx = { sleep: async () => {}, notify() {} };
    await tasks[0](asyncCx);
    assert.equal(placeLaunch.getCliSupportsSpace(bgView), null, "the evicted probe's late reply is ignored");
    await tasks[1](asyncCx);
    assert.equal(placeLaunch.getCliSupportsSpace(bgView), true);
  } finally {
    clock.restore();
  }
});

test("Sidebar view commands bump NAV_SEQ so pending launch polls never steal focus", () => {
  for (const cmd of ["board", "focus", "agents", "agents-teams"]) {
    const env = resetEnv();
    lifecycleMod.handleSidebarCommand(cmd, null, env.createCx());
    assert.ok(Number(env.sharedMap.get(SHARED_KEYS.NAV_SEQ)) >= 1, `${cmd} bumps NAV_SEQ`);
  }
});

test("space-menu uses a fixed popup height with an explicit-height agent list and index-suffixed agent ids", async () => {
  const env = resetEnv();
  const state = makeBaseState();
  const entry = buildIndex(env).byId.get("sp-alpha");
  const { openSpaceMenu } = await import("../herdr/mods/team/views/overlays/space_menu.js");
  openSpaceMenu(entry);
  const firstHeight = env.openOverlayCalls.at(-1).height;
  env.props = { ...env.openOverlayCalls.at(-1).props, role: "overlay", overlay: "ov-space-menu" };
  const ovView = createView("overlay", env.props, state);
  overlayRegistryMod.mountOverlay(ovView, env.props, env.createCx(), lifecycleMod.makeSleepFn);
  await env.flushSpawns();
  const tree = renderWithGuard(env, () => overlayRegistryMod.renderOverlay(ovView, env.createCx(), env.theme, state));
  openSpaceMenu(entry);
  assert.equal(env.openOverlayCalls.at(-1).height, firstHeight, "height never depends on discovery state");

  const list = findById(tree, "ov-space-menu-agents");
  assert.ok(list, "expected the agent list container");
  const calls = list._calls || [];
  assert.ok(calls.some(([m]) => m === "overflow_y_scrollbar"));
  assert.ok(calls.some(([m, args]) => m === "h" && args[0] >= 6 * 26), "agent list reserves MAX_MENU_AGENTS rows");
  assert.ok(findById(tree, "ov-space-menu-agent-0-claude"), "agent ids are index-suffixed");
  const root = findById(tree, "ov-space-menu-root");
  assert.ok(!(root._calls || []).some(([m]) => m === "size_full"), "popup root avoids size_full around the scroll list");
});

test("Launch dialogs surface CLI space_warning and unverified space attachment as a warning toast", async () => {
  const env = resetEnv();
  const view = createView("overlay", { overlayKind: "spawn-agent" }, makeBaseState());
  for (const data of [
    { terminal: "", space_warning: "--space sp-alpha was not applied" },
    { terminal: "", space: "local/sp-alpha", space_attachment_verified: false },
    { runs: [{ terminal: "", space_warning: "run placement dropped" }] },
  ]) {
    env.notifyCalls.length = 0;
    view.client.runTeamCli = async () => ({ ok: true, data });
    const ov = { kind: "spawn-agent", busy: false, error: "" };
    shellOverlayMod.runLaunchAndFocus(view, env.createCx(), ov, ["spawn", "coder", "--json"], { focusRoom: false, overlayId: "" });
    await env.flushSpawns();
    const warn = env.notifyCalls.find((n) => n.title === "Space placement");
    assert.ok(warn, `expected a Space placement warning for ${JSON.stringify(data)}`);
    assert.equal(warn.level, "warning");
  }
});

test("Omnibar tab harness discovery runs from the input change handler while suggestion builders stay pure", async () => {
  const env = resetEnv();
  const state = makeBaseState();
  const omnibarCommands = await import("../herdr/mods/team/views/helpers/omnibar_commands.js");
  const view = createView("overlay", { overlayKind: "omnibar", overlay: "ov-omni" }, state, {
    clientInstance: new clientMod.TeamClient(),
  });
  omnibarCommands.buildOmnibarSuggestions("tab claude Alpha", state, {
    fleetIndexes: { spacesList: env.spaces, panesList: env.panes, cards: [] }, view,
  });
  await env.flushSpawns();
  assert.equal(env.knownAgentsCalls.length, 0, "buildOmnibarSuggestions never schedules discovery");

  const input = view.overlayState.queryInput;
  input.set_value("tab claude Alpha");
  input._emit("change", {}, env.createCx());
  await env.flushSpawns();
  assert.ok(env.knownAgentsCalls.length >= 1, "typing a `tab HARNESS` query starts discovery before the next frame");
});
