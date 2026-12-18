import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  clientMod,
  sidebarMod,
  lifecycleMod,
  overlayRegistryMod,
  shellsMod,
  shellOverlayMod,
  findById,
  collectText,
  makeBaseIdentityCtx,
  makeBaseState as _makeBaseState,
  createView as _createView,
  renderWithGuard,
} from "./_mod_test_helpers.mjs";

// Phase 4a remediation regressions for Herdr Space quick-launch: closed-overlay launch polls
// (H1), explicit-space shell guards (F1, L-2), machine-scoped space resolution (F2), fail-closed
// --space binding (H2 / M-3), placement warnings (M-4 / M1), Load Team Lead parity with the CLI
// (H1 / M-6), navigation guards during polls (M4), and the space-menu agent list height (M-5).

const { SHARED_KEYS } = await import("../herdr/mods/team/constants.js");
const spaceIndexMod = await import("../herdr/mods/team/views/helpers/space_index.js");
const placeLaunch = await import("../herdr/mods/team/views/helpers/place_launch.js");
const picker = await import("../herdr/mods/team/views/space_picker.js");
const loadTeamSubmit = await import("../herdr/mods/team/views/overlays/load_team_submit.js");
const focusMod = await import("../herdr/mods/team/views/helpers/focus.js");
const spaceMenuMod = await import("../herdr/mods/team/views/overlays/space_menu.js");
const { getRecentDiagEvents, _resetDiagLogForTests } = await import("../herdr/mods/team/diag_log.js");

const CLAUDE = Object.freeze({ key: "claude", name: "Claude", shell: false, agent: true, run: ["claude"], installed: true });
const LOCAL_CANONICAL = "core:A-local";
const REMOTE_CANONICAL = "core:B-remote";
const MENU_ROW_H = 26;
const MAX_MENU_AGENTS = 6;

function shellProgram(key = "zsh") {
  return { key, name: key, shell: true, agent: false };
}

function fixture() {
  return {
    machines: [{ name: null, layout: "ready" }, { name: "dev-box-01", layout: "ready" }],
    spaces: [
      { id: "sp-alpha", name: "Alpha Repo", folder: "/work/alpha", machine: null, tabs: [{ id: "tb-a1", name: "lead", index: 0, active: true }] },
      { id: "dev-box-01/sp-r1", name: "Remote API", folder: "/srv/api", machine: "dev-box-01", tabs: [{ id: "dev-box-01/tb-r1", name: "bash", index: 0, active: true }] },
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
      { address: "dev-box-01/t-rshell", name: "bash-r", state: "live", status: "idle", space: "sp-r1", cwd: "/srv/api", program: shellProgram("bash") },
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

function identityState() {
  return makeBaseState({ identityContext: makeBaseIdentityCtx("dev-box-01"), identityStatus: "ready" });
}

function createView(role, props = {}, state = null, opts = {}) {
  return _createView(role, props, state, { configLoaded: true, hubToken: "hub-tok", bdToken: "bd-tok", ...opts });
}

function buildIndex(env) {
  return spaceIndexMod.buildSpaceEntryIndex({
    spacesList: env.spaces,
    allTerminals: env.terminals,
    panesList: env.panes,
    connectedMachines: env.machines,
  });
}

function runCallsOf(env, cmd) {
  return env.runCalls.filter((c) => c.cmd === cmd);
}

function textOf(node) {
  return collectText(node).join(" ").replace(/\s+/g, " ").trim();
}

function launchOutcomes(outcome) {
  return getRecentDiagEvents().filter(
    (e) => e.event === "space_launch_outcome" && String(e.detail || "").includes(`outcome=${outcome}`),
  );
}

function addTerminalInSpace(env, spaceId, term) {
  const tabId = `tb-new-${term.address}`;
  env.spaces = env.spaces.map((s) => (s.id === spaceId
    ? { ...s, tabs: [...s.tabs.map((tb) => ({ ...tb, active: false })), { id: tabId, name: "new", index: s.tabs.length, active: true }] }
    : s));
  env.panes = [...env.panes, { pane: `pn-${tabId}`, terminal: term.address, tab: tabId }];
  env.terminals = [...env.terminals, { state: "live", status: "idle", space: spaceId, ...term }];
}

function installCliHelp(env, supportsSpace) {
  env.execImpl = async (_cmd, args) => {
    if (Array.isArray(args) && args.includes("--help")) {
      return { code: 0, stdout: `usage: team spawn AGENT${supportsSpace ? " [--space SPACE]" : ""}\n`, stderr: "" };
    }
    return { code: 0, stdout: "", stderr: "" };
  };
}

// Marks a client as running the host's long-lived background loop and captures its tasks.
function attachBgLoop(view) {
  const tasks = [];
  view.client._hasBgLoop = true;
  view.client.enqueueBgTask = (fn) => tasks.push(fn);
  return tasks;
}

async function drainBgTasks(tasks) {
  const asyncCx = { sleep: async () => {}, notify() {} };
  while (tasks.length > 0) await tasks.shift()(asyncCx);
}

// Overlay-scoped cx factory modelling Herdr Desktop: closing an overlay cancels every timer it
// registered and every spawned task it still owns (their sleeps reject once the overlay closed).
function installOverlayScopedCx(env) {
  const timersByOverlay = new Map();
  const closed = new Set();
  const closeCalls = env.closeOverlayCalls;
  const pushClose = closeCalls.push.bind(closeCalls);
  closeCalls.push = (entry) => {
    closed.add(entry?.id);
    for (const rec of timersByOverlay.get(entry?.id) || []) rec.cancel();
    return pushClose(entry);
  };
  const overlayCx = (overlayId) => {
    const cx = env.createCx();
    const owned = timersByOverlay.get(overlayId) || [];
    timersByOverlay.set(overlayId, owned);
    const baseTimer = cx.timer;
    cx.timer = {
      after(ms, fn) {
        const rec = baseTimer.after(ms, fn);
        owned.push(rec);
        if (closed.has(overlayId)) rec.cancel();
        return rec;
      },
      every(ms, fn) {
        const rec = baseTimer.every(ms, fn);
        owned.push(rec);
        if (closed.has(overlayId)) rec.cancel();
        return rec;
      },
    };
    cx.spawn = (fn) => {
      const p = Promise.resolve().then(() => {
        if (closed.has(overlayId)) return undefined;
        const asyncCx = env.createCx();
        const sleep = asyncCx.sleep;
        asyncCx.sleep = async (ms) => {
          if (closed.has(overlayId)) throw new Error("overlay closed");
          return sleep(ms);
        };
        return fn(asyncCx);
      });
      env.spawns.push(p);
      return p;
    };
    return cx;
  };
  return { overlayCx, timersOf: (id) => timersByOverlay.get(id) || [], isClosed: (id) => closed.has(id) };
}

async function mountSpaceMenu(env, state, entry, { bgLoop }) {
  spaceMenuMod.openSpaceMenu(entry);
  env.props = { ...env.openOverlayCalls.at(-1).props, role: "overlay", overlay: "ov-space-menu" };
  const view = createView("overlay", env.props, state, { clientInstance: new clientMod.TeamClient() });
  const tasks = bgLoop ? attachBgLoop(view) : null;
  overlayRegistryMod.mountOverlay(view, env.props, env.createCx(), lifecycleMod.makeSleepFn);
  if (tasks) await drainBgTasks(tasks);
  await env.flushSpawns();
  const render = () => renderWithGuard(env, () => overlayRegistryMod.renderOverlay(view, env.createCx(), env.theme, state));
  return { view, tasks, render };
}

// ---------------------------------------------------------------------------
// H1: launch polls survive the space-menu / Omnibar closing right after the click
// ---------------------------------------------------------------------------

test("H1 control: without a background loop the closing space-menu cancels its overlay-scoped launch poll", async () => {
  const env = resetEnv();
  const scoped = installOverlayScopedCx(env);
  const state = makeBaseState();
  const entry = buildIndex(env).byId.get("sp-alpha");
  const menu = await mountSpaceMenu(env, state, entry, { bgLoop: false });

  findById(menu.render(), "ov-space-menu-shell")._handlers.click({}, scoped.overlayCx("ov-space-menu"));
  assert.equal(runCallsOf(env, "tab.new").length, 1);
  assert.ok(scoped.isClosed("ov-space-menu"), "a successful launch closes the menu");
  assert.ok(scoped.timersOf("ov-space-menu").length >= 1, "fallback poll uses the overlay cx timer");
  assert.ok(scoped.timersOf("ov-space-menu").every((t) => t.canceled), "closing the overlay cancels its timers");

  addTerminalInSpace(env, "sp-alpha", { address: "t-lost", name: "zsh", cwd: "/work/alpha", program: shellProgram() });
  env.runAfterTimers();
  await env.flushSpawns();
  assert.equal(runCallsOf(env, "agent.focus").length, 0, "the canceled poll never runs (the H1 hazard)");
});

test("H1: space-menu agent launch polls on client.enqueueBgTask after closeOverlay, focuses, and logs space_launch_outcome", async () => {
  const env = resetEnv();
  _resetDiagLogForTests();
  const scoped = installOverlayScopedCx(env);
  const state = makeBaseState();
  const entry = buildIndex(env).byId.get("sp-alpha");
  const menu = await mountSpaceMenu(env, state, entry, { bgLoop: true });

  const agentRow = findById(menu.render(), "ov-space-menu-agent-0-claude");
  assert.ok(agentRow?._handlers?.click, "cached installed agent row is clickable");
  agentRow._handlers.click({}, scoped.overlayCx("ov-space-menu"));

  assert.deepEqual(runCallsOf(env, "tab.new").map((c) => c.args), [
    { space: "sp-alpha", folder: "/work/alpha", argv: ["claude"], focus: false },
  ]);
  assert.ok(scoped.isClosed("ov-space-menu"), "space-menu closes right after the launch");
  assert.equal(scoped.timersOf("ov-space-menu").length, 0, "no overlay-scoped timer carries the poll");
  assert.equal(menu.tasks.length, 1, "the poll is queued on the surviving background loop");

  addTerminalInSpace(env, "sp-alpha", {
    address: "t-new-agent", name: "claude", cwd: "/work/alpha", program: { key: "claude", name: "Claude", shell: false, agent: true },
  });
  await drainBgTasks(menu.tasks);
  assert.ok(runCallsOf(env, "agent.focus").some((c) => c.args.terminal === "t-new-agent"), "the new tab is auto-focused");
  assert.equal(launchOutcomes("focused").length, 1, "space_launch_outcome records the focused outcome");
  assert.match(String(launchOutcomes("focused")[0].detail), /kind=agent/);
});

test("H1: Omnibar `tab shell SPACE` launch completes polling on the background loop after the Omnibar closes", async () => {
  const env = resetEnv();
  _resetDiagLogForTests();
  const scoped = installOverlayScopedCx(env);
  const state = makeBaseState();
  env.props = { role: "overlay", overlayKind: "omnibar", overlay: "ov-omni" };
  const view = createView("overlay", env.props, state, { clientInstance: new clientMod.TeamClient() });
  const tasks = attachBgLoop(view);
  const render = () => renderWithGuard(env, () => overlayRegistryMod.renderOverlay(view, env.createCx(), env.theme, state));

  view.overlayState.query = "tab shell Alpha";
  view.overlayState.selectedIndex = 0;
  render();
  findById(render(), "ov-omnibar-body")._handlers.key_down({ key: "enter" }, scoped.overlayCx("ov-omni"));
  await env.flushSpawns();

  assert.deepEqual(runCallsOf(env, "tab.new").map((c) => c.args), [{ space: "sp-alpha", folder: "/work/alpha", focus: false }]);
  assert.ok(scoped.isClosed("ov-omni"), "the Omnibar closes after a successful launch");
  assert.equal(scoped.timersOf("ov-omni").length, 0, "no overlay-scoped timer carries the poll");
  const pollTasks = tasks.length;
  assert.ok(pollTasks >= 1, "the poll is queued on client.enqueueBgTask");

  addTerminalInSpace(env, "sp-alpha", { address: "t-omni-shell", name: "zsh", cwd: "/work/alpha", program: shellProgram() });
  await drainBgTasks(tasks);
  assert.ok(runCallsOf(env, "agent.focus").some((c) => c.args.terminal === "t-omni-shell"), "the new shell tab is focused");
  assert.equal(launchOutcomes("focused").length, 1);
  assert.match(String(launchOutcomes("focused")[0].detail), /kind=shell/);
});

// ---------------------------------------------------------------------------
// M4: navigation since the click suppresses auto-focus during the poll
// ---------------------------------------------------------------------------

test("M4: a NAV_SEQ bump, stage VIEW change, or native focused() change during the poll keeps focus and logs skipped", async () => {
  const moves = {
    navSeq: (env) => env.sharedMap.set(SHARED_KEYS.NAV_SEQ, (Number(env.sharedMap.get(SHARED_KEYS.NAV_SEQ)) || 0) + 1),
    view: (env) => env.sharedMap.set(SHARED_KEYS.VIEW, "board"),
    focused: (env) => {
      env.focused = { terminal: "dev-box-01/t-rshell", agent: "" };
    },
  };
  for (const [label, move] of Object.entries(moves)) {
    const env = resetEnv();
    _resetDiagLogForTests();
    env.focused = { terminal: "t-lead", agent: "t-lead" };
    const view = createView("sidebar", {}, makeBaseState(), { clientInstance: new clientMod.TeamClient() });
    const tasks = attachBgLoop(view);
    const res = placeLaunch.launchTabInSpace(view, env.createCx(), buildIndex(env).byId.get("sp-alpha"), { kind: "shell" });
    assert.equal(res.ok, true);
    move(env);
    addTerminalInSpace(env, "sp-alpha", { address: `t-${label}`, name: "zsh", cwd: "/work/alpha", program: shellProgram() });
    await drainBgTasks(tasks);
    assert.equal(runCallsOf(env, "agent.focus").length, 0, `${label}: focus is not stolen`);
    assert.equal(runCallsOf(env, "layout.select").length, 0, `${label}: stage is not switched`);
    assert.equal(launchOutcomes("skipped").length, 1, `${label}: outcome is skipped`);
    assert.equal(launchOutcomes("focused").length, 0);
  }
});

// ---------------------------------------------------------------------------
// F1 / L-2: explicit-space companion shells
// ---------------------------------------------------------------------------

test("F1: openAgentShell ignores a herdr.space label qualified with another machine and never opens a tab there", () => {
  const env = resetEnv();
  const state = identityState();

  const localAgent = { address: "t-lead", canonicalMachine: LOCAL_CANONICAL, cwd: "/work/alpha", labels: { "herdr.space": "dev-box-01/sp-r1" } };
  const localRes = focusMod.openAgentShell(localAgent, state);
  assert.equal(runCallsOf(env, "tab.new").length, 0, "a local agent never opens a tab in a remote space");
  assert.equal(localRes.cmd, "space.new");
  assert.deepEqual(runCallsOf(env, "space.new").map((c) => c.args), [{ machine: "", folder: "/work/alpha", focus: false }]);

  env.runCalls.length = 0;
  const remoteAgent = { address: "dev-box-01/t-ragent", canonicalMachine: REMOTE_CANONICAL, cwd: "/srv/api", labels: { "herdr.space": "local/sp-alpha" } };
  const remoteRes = focusMod.openAgentShell(remoteAgent, state);
  assert.equal(runCallsOf(env, "tab.new").length, 0, "a remote agent never opens a tab in a local space");
  assert.equal(remoteRes.cmd, "space.new");
  assert.equal(runCallsOf(env, "space.new")[0]?.args?.machine, "dev-box-01");

  env.runCalls.length = 0;
  const boundRemote = { ...remoteAgent, labels: { "herdr.space": "sp-r1" } };
  const boundRes = focusMod.openAgentShell(boundRemote, state);
  assert.equal(boundRes.cmd, "tab.new", "a bare label resolves on the agent's own machine");
  assert.deepEqual(runCallsOf(env, "tab.new").map((c) => c.args), [{ space: "dev-box-01/sp-r1", folder: "/srv/api", focus: false }]);
});

test("L-2: openAgentShellInSpace refuses tab.new (and never falls back to space.new) when the explicit space is closed", () => {
  const env = resetEnv();
  const state = identityState();
  const cases = [
    { address: "t-lead", canonicalMachine: LOCAL_CANONICAL, cwd: "/work/alpha", labels: { "herdr.space": "sp-gone" } },
    { address: "dev-box-01/t-ragent", canonicalMachine: REMOTE_CANONICAL, cwd: "/srv/api", labels: { "herdr.space": "sp-gone" } },
    { address: "t-lead", canonicalMachine: LOCAL_CANONICAL, cwd: "/work/alpha", herdrTarget: { kind: "space", spaceId: "sp-closed" }, labels: {} },
  ];
  for (const ctx of cases) {
    env.runCalls.length = 0;
    const res = focusMod.openAgentShell(ctx, state, { fallbackToLocal: true });
    assert.equal(res.ok, false, `${ctx.address}: closed space is refused`);
    assert.match(String(res.reason), /no longer open/);
    assert.equal(env.runCalls.length, 0, `${ctx.address}: neither tab.new nor space.new runs`);
  }
});

// ---------------------------------------------------------------------------
// F2: machine-scoped space resolution
// ---------------------------------------------------------------------------

test("F2: resolveSpaceEntry never maps a remote machine's bare id onto a local space, even with a colliding bare id", () => {
  const env = resetEnv();
  env.spaces = [
    ...env.spaces,
    { id: "sp-local-only", name: "Local Only", folder: "/work/local-only", machine: null, tabs: [] },
    { id: "sp-dup", name: "Local Dup", folder: "/work/dup", machine: null, tabs: [] },
    { id: "dev-box-01/sp-dup", name: "Remote Dup", folder: "/srv/dup", machine: "dev-box-01", tabs: [] },
  ];
  const idx = buildIndex(env);
  assert.equal(spaceIndexMod.resolveSpaceEntry(idx, "sp-local-only", "dev-box-01"), null);
  assert.equal(spaceIndexMod.resolveSpaceEntry(idx, "sp-dup", "dev-box-01")?.id, "dev-box-01/sp-dup");
  assert.equal(spaceIndexMod.resolveSpaceEntry(idx, "sp-dup", "local")?.id, "sp-dup");
  assert.equal(spaceIndexMod.resolveSpaceEntry(idx, "local/sp-dup", "dev-box-01"), null, "prefix/machine mismatch is rejected");
  assert.equal(spaceIndexMod.resolveSpaceEntry(idx, "dev-box-01/sp-dup", "dev-box-01")?.id, "dev-box-01/sp-dup");
});

test("F2: the shells header + Agent for a remote shell opens space-menu for the remote space, not a same-id local one", () => {
  const env = resetEnv();
  env.spaces = [...env.spaces, { id: "sp-r1", name: "Local Shadow", folder: "/work/shadow", machine: null, tabs: [] }];
  env.sharedMap.set(SHARED_KEYS.SELECTED_SHELL, "dev-box-01/t-rshell");
  const state = makeBaseState();
  const view = createView("shells-header", {}, state);
  const tree = renderWithGuard(env, () => shellsMod.renderShellsHeader(view, env.createCx(), env.theme, state));
  findById(tree, "shells-hdr-new-agent")._handlers.click({}, env.createCx());
  const call = env.openOverlayCalls.at(-1);
  assert.equal(call?.props?.overlayKind, "space-menu");
  assert.equal(call.props.spaceEntry.id, "dev-box-01/sp-r1");
  assert.equal(call.props.spaceEntry.machine, "dev-box-01");
});

// ---------------------------------------------------------------------------
// H2 / M-3: --space binding fails closed while the CLI probe is unknown
// ---------------------------------------------------------------------------

test("H2: a pending or failed CLI probe (cliSupportsSpace === null) keeps the binding inactive with a checking hint", async () => {
  const env = resetEnv();
  const bound = { id: "sp-alpha", bareId: "sp-alpha", machine: "local", repo: "/work/alpha" };
  const evalNull = picker.evaluateSpaceBinding(bound, { repo: "/work/alpha", machine: "local", cliSupportsSpace: null });
  assert.deepEqual(evalNull, { active: false, qualifiedSpaceId: "", dropReason: "Checking team CLI for --space support..." });
  assert.deepEqual(picker.spaceBindingArgs(evalNull), []);

  const pendingView = createView("overlay", {}, makeBaseState(), { clientInstance: new clientMod.TeamClient() });
  const pendingTasks = attachBgLoop(pendingView);
  placeLaunch.probeCliSupportsSpace(pendingView, null);
  assert.equal(pendingTasks.length, 1, "the probe is in flight");
  assert.equal(placeLaunch.getCliSupportsSpace(pendingView), null);
  const pending = picker.evaluateOverlaySpaceBinding(pendingView, { boundSpace: bound, repo: "/work/alpha" }, "local");
  assert.equal(pending.active, false, "pending probe fails closed");
  assert.match(pending.dropReason, /Checking team CLI/);

  env.execImpl = async () => ({ code: 1, stdout: "", stderr: "" });
  const failedView = createView("overlay", {}, makeBaseState(), { clientInstance: new clientMod.TeamClient() });
  placeLaunch.probeCliSupportsSpace(failedView, env.createCx());
  await env.flushSpawns();
  assert.equal(placeLaunch.getCliSupportsSpace(failedView), null, "an empty probe reply stays unknown");
  assert.equal(picker.evaluateOverlaySpaceBinding(failedView, { boundSpace: bound, repo: "/work/alpha" }, "local").active, false);

  installCliHelp(env, true);
  const okView = createView("overlay", {}, makeBaseState(), { clientInstance: new clientMod.TeamClient() });
  placeLaunch.probeCliSupportsSpace(okView, env.createCx());
  await env.flushSpawns();
  const active = picker.evaluateOverlaySpaceBinding(okView, { boundSpace: bound, repo: "/work/alpha" }, "local");
  assert.equal(active.active, true, "a confirmed CLI activates the binding");
  assert.deepEqual(picker.spaceBindingArgs(active), ["--space", "local/sp-alpha"]);
});

test("H2: the Spawn Agent dialog shows the checking hint while the CLI probe is unresolved", () => {
  const env = resetEnv();
  const state = makeBaseState();
  placeLaunch.openManagedLaunchForSpace("spawn-agent", buildIndex(env).byId.get("sp-alpha"));
  env.props = { ...env.openOverlayCalls.at(-1).props, role: "overlay", overlay: "ov-spawn-agent" };
  const view = createView("overlay", env.props, state, { clientInstance: new clientMod.TeamClient() });
  assert.equal(placeLaunch.getCliSupportsSpace(view), null);
  const tree = renderWithGuard(env, () => overlayRegistryMod.renderOverlay(view, env.createCx(), env.theme, state));
  assert.match(textOf(tree), /Checking team CLI for --space support/);
});

// ---------------------------------------------------------------------------
// M-4 / M1: placement warnings from the CLI reach the operator
// ---------------------------------------------------------------------------

test("M-4: runLaunchAndFocus raises one warning toast for space_warning or space_attachment_verified === false, none when verified", async () => {
  const env = resetEnv();
  const view = createView("overlay", { overlayKind: "spawn-agent" }, makeBaseState());
  const launchWith = async (data) => {
    env.notifyCalls.length = 0;
    view.client.runTeamCli = async () => ({ ok: true, data });
    const ov = { kind: "spawn-agent", busy: false, error: "" };
    shellOverlayMod.runLaunchAndFocus(view, env.createCx(), ov, ["spawn", "coder", "--json"], { focusRoom: false, overlayId: "" });
    await env.flushSpawns();
    return env.notifyCalls.filter((n) => n.title === "Space placement");
  };

  const warned = await launchWith({ terminal: "", space_warning: "--space local/sp-alpha\nwas not applied" });
  assert.equal(warned.length, 1);
  assert.equal(warned[0].level, "warning");
  assert.equal(warned[0].body, "--space local/sp-alpha was not applied", "control characters are flattened");

  const unverified = await launchWith({ terminal: "", space: "local/sp-alpha", space_attachment_verified: false });
  assert.equal(unverified.length, 1);
  assert.match(unverified[0].body, /did not confirm attachment/);

  const both = await launchWith({ terminal: "", space_warning: "placement dropped", space_attachment_verified: false });
  assert.equal(both.length, 1);
  assert.equal(both[0].body, "placement dropped", "an explicit warning is not duplicated by the generic one");

  assert.deepEqual(await launchWith({ terminal: "", space: "local/sp-alpha", space_attachment_verified: true }), []);
  assert.deepEqual(await launchWith({ terminal: "" }), []);
});

// ---------------------------------------------------------------------------
// H1 / M-6: Load Team Lead placement matches the CLI's resolve_lead_launch_target
// ---------------------------------------------------------------------------

// Same matrix as tests/test_spawn_space_remediation.py::LEAD_PARITY_CASES. The bound space
// lives on `--on` (dev-box-01): `expected` is the Lead machine, or null when no Lead launches.
const LEAD_PARITY_CASES = [
  { name: "team: --on wins over member.machine", mode: "team", overrides: {}, bead: "", expected: "dev-box-01" },
  { name: "team: override.machine wins over --on", mode: "team", overrides: { "lead-one": { machine: "ov-box" } }, bead: "", expected: "ov-box" },
  { name: "team: override default keeps --on", mode: "team", overrides: { "lead-one": { machine: "default" } }, bead: "", expected: "dev-box-01" },
  { name: "lead: --on with a bead", mode: "lead", overrides: {}, bead: "bd-1", expected: "dev-box-01" },
  { name: "lead: override.machine wins over --on", mode: "lead", overrides: { "lead-one": { machine: "ov-box" } }, bead: "", expected: "ov-box" },
  { name: "fanout: no bead keeps the auto-spawned preset.lead", mode: "fanout", overrides: {}, bead: "", expected: "dev-box-01" },
  { name: "fanout: a bead launches no Lead", mode: "fanout", overrides: {}, bead: "bd-1", expected: null },
];

test("M-6: Load Team --space binding follows the CLI Lead precedence across team, lead, and fanout modes", async () => {
  const env = resetEnv();
  installCliHelp(env, true);
  const view = createView("overlay", {}, makeBaseState());
  placeLaunch.probeCliSupportsSpace(view, env.createCx());
  await env.flushSpawns();
  assert.equal(placeLaunch.getCliSupportsSpace(view), true);

  const preset = {
    slug: "squad",
    lead: "lead-one",
    default_machine: "local",
    members: [
      { agent: "lead-one", role: "Orchestrator", machine: "lead-box", auto_spawn: true },
      { agent: "worker-one", role: "Implementer", machine: null, auto_spawn: true },
    ],
  };
  const ov = { boundSpace: { id: "dev-box-01/sp-r1", bareId: "sp-r1", machine: "dev-box-01", repo: "/srv/api" }, repo: "/srv/api" };
  for (const c of LEAD_PARITY_CASES) {
    const res = loadTeamSubmit.evaluateLoadTeamSpaceBinding(view, ov, {
      preset, selectedMode: c.mode, selectedBead: c.bead, selectedMachine: "dev-box-01", teamOverrides: c.overrides,
    });
    if (c.expected === "dev-box-01") {
      assert.equal(res.active, true, c.name);
      assert.equal(res.qualifiedSpaceId, "dev-box-01/sp-r1", c.name);
    } else if (c.expected === null) {
      assert.equal(res.active, false, c.name);
      assert.match(res.dropReason, /no Lead/, c.name);
    } else {
      assert.equal(res.active, false, c.name);
      assert.match(res.dropReason, new RegExp(`Lead launches on ${c.expected}`), c.name);
    }
  }

  const leadNotAuto = { ...preset, members: [{ agent: "lead-one", auto_spawn: false }, { agent: "worker-one", auto_spawn: true }] };
  const noAutoLead = loadTeamSubmit.evaluateLoadTeamSpaceBinding(view, ov, {
    preset: leadNotAuto, selectedMode: "fanout", selectedBead: "", selectedMachine: "dev-box-01", teamOverrides: {},
  });
  assert.match(noAutoLead.dropReason, /no Lead/, "fanout skips a Lead that is not auto-spawned");
  const noneAuto = { ...preset, members: preset.members.map((m) => ({ ...m, auto_spawn: false })) };
  const allMembers = loadTeamSubmit.evaluateLoadTeamSpaceBinding(view, ov, {
    preset: noneAuto, selectedMode: "fanout", selectedBead: "", selectedMachine: "dev-box-01", teamOverrides: {},
  });
  assert.equal(allMembers.active, true, "with no auto-spawn members fanout considers every member, including the Lead");
});

// ---------------------------------------------------------------------------
// M-5: space-menu fits MAX_MENU_AGENTS rows in an explicit-height scroll list
// ---------------------------------------------------------------------------

test("M-5: space-menu popup height fits MAX_MENU_AGENTS agents in an explicit-height scroll list plus every fixed row", async () => {
  const many = Array.from({ length: MAX_MENU_AGENTS + 2 }, (_, i) => ({
    key: `agent${i}`, name: `Agent ${i}`, shell: false, agent: true, run: [`agent${i}`], installed: true,
  }));
  const env = resetEnv({ knownAgents: many, knownAgentsByMachine: { "": many, local: many } });
  const state = makeBaseState({ hubOnline: true });
  const entry = buildIndex(env).byId.get("sp-alpha");
  const menu = await mountSpaceMenu(env, state, entry, { bgLoop: false });
  const popupHeight = env.openOverlayCalls.find((c) => c?.props?.overlayKind === "space-menu").height;
  const tree = menu.render();

  for (let i = 0; i < MAX_MENU_AGENTS; i += 1) {
    assert.ok(findById(tree, `ov-space-menu-agent-${i}-agent${i}`), `agent row ${i} renders`);
  }
  assert.equal(findById(tree, `ov-space-menu-agent-${MAX_MENU_AGENTS}-agent${MAX_MENU_AGENTS}`), null, "rows cap at MAX_MENU_AGENTS");

  const list = findById(tree, "ov-space-menu-agents");
  const listCalls = list?._calls || [];
  assert.ok(listCalls.some(([m]) => m === "overflow_y_scrollbar"), "agent list scrolls");
  const listH = listCalls.filter(([m]) => m === "h").at(-1)?.[1]?.[0];
  assert.equal(listH, MAX_MENU_AGENTS * MENU_ROW_H, "agent list has an explicit pixel height for MAX_MENU_AGENTS rows");

  const root = findById(tree, "ov-space-menu-root");
  const rootH = (root._calls || []).filter(([m]) => m === "h").at(-1)?.[1]?.[0];
  assert.equal(rootH, popupHeight, "the root matches the popup height");
  assert.ok(!(root._calls || []).some(([m]) => m === "size_full"), "popup root avoids size_full");
  const fixedRows = ["ov-space-menu-resume", "ov-space-menu-shell", "ov-space-menu-spawn-agent", "ov-space-menu-load-team", "ov-space-menu-create-temp"];
  for (const id of fixedRows) assert.ok(findById(tree, id), `expected #${id}`);
  assert.ok(popupHeight >= listH + fixedRows.length * MENU_ROW_H + 46, "popup reserves the agent list plus every fixed row and the header");
});

// ---------------------------------------------------------------------------
// U-10: standalone space-bound Spawn Agent / Create Temp pin `--lead human`
// U-9: the Spaces launcher trigger joins Add agent in one split button
// ---------------------------------------------------------------------------

const CODER_PROFILE = Object.freeze({ slug: "coder", display_name: "Worker Coder", role: "Implementer", harness: "claude", model: "sonnet", groups: [] });

async function mountManagedLaunch(env, overlayKind, state) {
  installCliHelp(env, true);
  placeLaunch.openManagedLaunchForSpace(overlayKind, buildIndex(env).byId.get("sp-alpha"));
  env.props = { ...env.openOverlayCalls.at(-1).props, role: "overlay", overlay: `ov-${overlayKind}` };
  const view = createView("overlay", env.props, state);
  placeLaunch.probeCliSupportsSpace(view, env.createCx());
  await env.flushSpawns();
  const render = () => renderWithGuard(env, () => overlayRegistryMod.renderOverlay(view, env.createCx(), env.theme, state));
  render();
  await env.flushSpawns();
  return { view, render };
}

// Clicks the overlay's submit button and returns the last `team` CLI argv (model lookups excluded).
async function submitManagedLaunch(env, view, render, submitId) {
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

function leadArgsOf(args) {
  return args.flatMap((a, i) => (a === "--lead" ? [args[i + 1]] : []));
}

test("U-10: standalone space-bound Spawn Agent adds --lead human; asLead or a Lead address never does", async () => {
  const env = resetEnv();
  const state = makeBaseState({ agentProfiles: [CODER_PROFILE] });
  const { view, render } = await mountManagedLaunch(env, "spawn-agent", state);
  view.overlayState.agentSlug = "coder";

  const standalone = await submitManagedLaunch(env, view, render, "ov-spawn-submit");
  assert.equal(standalone[0], "spawn", `expected a team spawn argv, got ${JSON.stringify(standalone)}`);
  assert.ok(standalone.includes("--space"), "the standalone spawn carries --space");
  assert.deepEqual(leadArgsOf(standalone), ["human"], `expected ['--lead', 'human'], got ${JSON.stringify(standalone)}`);

  view.overlayState.asLead = true;
  const asLead = await submitManagedLaunch(env, view, render, "ov-spawn-submit");
  assert.ok(asLead.includes("--as-lead"));
  assert.deepEqual(leadArgsOf(asLead), [], "an asLead spawn never pins --lead human");
  view.overlayState.asLead = false;

  view.overlayState.leadAddr = "t-lead";
  const leadBound = await submitManagedLaunch(env, view, render, "ov-spawn-submit");
  assert.deepEqual(leadArgsOf(leadBound), ["t-lead"], "a Lead-bound spawn keeps only its own --lead");
});

test("U-10: standalone space-bound Create Temp adds --lead human; asLead or a Lead address never does", async () => {
  const env = resetEnv();
  const state = makeBaseState();
  const { view, render } = await mountManagedLaunch(env, "create-temp", state);
  const ed = view.overlayState.agentEd;
  ed.displayNameVal = "Space Temp";
  ed.modelVal = "opus";
  ed.roleVal = "Implementer";

  const standalone = await submitManagedLaunch(env, view, render, "ov-create-temp-submit");
  assert.equal(standalone[0], "spawn", `expected a team spawn argv, got ${JSON.stringify(standalone)}`);
  assert.ok(standalone.includes("--space"), "the standalone temp carries --space");
  assert.deepEqual(leadArgsOf(standalone), ["human"], `expected ['--lead', 'human'], got ${JSON.stringify(standalone)}`);

  view.overlayState.asLead = true;
  const asLead = await submitManagedLaunch(env, view, render, "ov-create-temp-submit");
  assert.ok(asLead.includes("--space"), "asLead keeps the space binding");
  assert.deepEqual(leadArgsOf(asLead), [], "an asLead temp never pins --lead human");
  view.overlayState.asLead = false;

  view.overlayState.leadAddr = "t-lead";
  const leadBound = await submitManagedLaunch(env, view, render, "ov-create-temp-submit");
  assert.deepEqual(leadArgsOf(leadBound), ["t-lead"], "a Lead-bound temp keeps only its own --lead");
});

test("U-9: #team-btn-spaces-launcher sits inside the joined split container right after #team-btn-add-agent", () => {
  const env = resetEnv();
  const state = makeBaseState();
  const view = createView("sidebar", {}, state);
  const tree = renderWithGuard(env, () => sidebarMod.renderSidebar(view, env.createCx(), env.theme, state));

  const split = findById(tree, "team-add-agent-split");
  assert.ok(split, "expected #team-add-agent-split");
  const halves = split._children || [];
  assert.equal(halves.length, 2, "the split container holds exactly two halves");
  assert.equal(halves[0]?._id, "team-btn-add-agent", "Add agent is the left half");
  assert.ok(findById(halves[1], "team-btn-spaces-launcher"), "the launcher trigger (inside its popup anchor) is the right half");
  const splitCalls = (split._calls || []).map(([m]) => m);
  assert.ok(splitCalls.includes("rounded") && splitCalls.includes("overflow_hidden"), "the split container owns the rounded corners");
  assert.deepEqual((split._calls || []).find(([m]) => m === "gap")?.[1], [0], "no gap separates the two halves");
  const trigger = findById(split, "team-btn-spaces-launcher");
  assert.ok((trigger._calls || []).some(([m]) => m === "border_l"), "the trigger joins Add agent with a left border");
  assert.equal(typeof trigger._handlers?.click, "function", "the launcher trigger is clickable");
});
