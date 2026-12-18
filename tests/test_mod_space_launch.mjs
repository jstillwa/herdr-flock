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
  sidebarMod,
  lifecycleMod,
  overlayRegistryMod,
  findById,
  findAll,
  collectText,
  collectIdsByPrefix,
  makeBaseIdentityCtx,
  makeBaseState as _makeBaseState,
  createView as _createView,
  renderWithGuard,
} from "./_mod_test_helpers.mjs";

// RED-phase contract tests for Herdr Space quick-launch (Spaces Quick-Launcher,
// space-menu overlay, Other open spaces footer, NAV_SEQ focus bookkeeping, and
// explicit-space companion shells). Modules that do not exist yet are loaded with
// dynamic import() inside each test so every case reports its own failure.

const { SHARED_KEYS } = await import("../herdr/mods/team/constants.js");
const focusMod = await import("../herdr/mods/team/views/helpers/focus.js");
const roomTabsMod = await import("../herdr/mods/team/views/room/tabs.js");
const { buildHerdrSpaceIndex } = await import("../herdr/mods/team/views/helpers/window_labels_targets.js");
const { getRecentDiagEvents, _resetDiagLogForTests } = await import("../herdr/mods/team/diag_log.js");

const NAV_SEQ_KEY = "team.navSeq";
const LAST_HARNESS_KEY = "team.lastHarnessByMachine";
const OTHER_SPACES_KEY = "team.otherSpacesExpanded";

const SPACE_INDEX_PATH = "../herdr/mods/team/views/helpers/space_index.js";
const PLACE_LAUNCH_PATH = "../herdr/mods/team/views/helpers/place_launch.js";

async function loadSpaceIndex() {
  return import(SPACE_INDEX_PATH);
}

async function loadPlaceLaunch() {
  return import(PLACE_LAUNCH_PATH);
}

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
const CODEX = Object.freeze({
  key: "codex",
  name: "Codex",
  icon: "codex",
  tint: "#10a37f",
  tile: "#10251f",
  color: "#10a37f",
  shell: false,
  agent: true,
  run: ["codex"],
  installed: false,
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
      { slug: "lead", display_name: "Alpha Lead", role: "Orchestrator", harness: "claude", model: "opus" },
      { slug: "coder", display_name: "Worker Coder", role: "Implementer", harness: "pi", model: "sonnet" },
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

// Open-spaces fixture: Lead space, worker-only space, shell-only space (blank folder),
// remote shell space, an empty-tab space, and optional extra shell-only spaces.
function spacesFixture({ extraShellSpaces = 0, remoteLayout = "ready" } = {}) {
  const spaces = [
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
      tabs: [
        { id: "tb-s1", name: "zsh", index: 0, named: false, active: true },
        { id: "tb-s2", name: "zsh", index: 1, named: false, active: false },
      ],
    },
    {
      id: "dev-box-01/sp-r1", name: "Remote API", named: true, folder: "/srv/api", machine: "dev-box-01", status: "idle",
      tabs: [{ id: "dev-box-01/tb-r1", name: "bash", index: 0, named: false, active: true }],
    },
    {
      id: "sp-empty", name: "Empty Tab", named: true, folder: "/work/empty", machine: null, status: "idle",
      tabs: [{ id: "tb-e1", name: "1", index: 0, named: false, active: true }],
    },
  ];
  const panes = [
    { pane: "pn-a1", terminal: "t-lead", tab: "tb-a1" },
    { pane: "pn-w1", terminal: "t-worker", tab: "tb-w1" },
    { pane: "pn-s1", terminal: "t-shell", tab: "tb-s1" },
    { pane: "pn-s2", terminal: "t-shell2", tab: "tb-s2" },
    { pane: "dev-box-01/pn-r1", terminal: "dev-box-01/t-rshell", tab: "dev-box-01/tb-r1" },
  ];
  const terminals = [
    {
      address: "t-lead", name: "alpha-lead", state: "live", status: "idle", space: "sp-alpha", cwd: "/work/alpha",
      program: { key: "claude", name: "Claude", shell: false, agent: true },
      labels: { "team.agent": "lead", "team.lead": "1", "team.title": "Alpha Lead" },
    },
    {
      address: "t-worker", name: "worker-coder", state: "live", status: "working", space: "sp-worker", cwd: "/work/worker",
      program: { key: "pi", name: "Pi", shell: false, agent: true },
      labels: { "team.agent": "coder", "team.parent": "t-lead", "team.title": "Worker Coder" },
    },
    { address: "t-shell", name: "zsh-1", state: "live", status: "idle", space: "sp-shells", cwd: "/work/shellonly", program: shellProgram() },
    { address: "t-shell2", name: "zsh-2", state: "live", status: "idle", space: "sp-shells", cwd: "/work/shellonly/sub", program: shellProgram() },
    {
      address: "dev-box-01/t-rshell", name: "bash-r", state: "live", status: "idle", space: "sp-r1", cwd: "/srv/api",
      program: shellProgram("bash"),
    },
  ];
  const agents = [
    { address: "t-lead", status: "idle", space: "sp-alpha", space_index: 0, tab: "tb-a1" },
    { address: "t-worker", status: "working", space: "sp-worker", space_index: 1, tab: "tb-w1" },
  ];
  for (let i = 0; i < extraShellSpaces; i += 1) {
    const n = String(i).padStart(2, "0");
    spaces.push({
      id: `sp-x${n}`, name: `Extra ${n}`, named: true, folder: `/work/x${n}`, machine: null, status: "idle",
      tabs: [{ id: `tb-x${n}`, name: "zsh", index: 0, named: false, active: true }],
    });
    panes.push({ pane: `pn-x${n}`, terminal: `t-x${n}`, tab: `tb-x${n}` });
    terminals.push({
      address: `t-x${n}`, name: `zsh-x${n}`, state: "live", status: "idle", space: `sp-x${n}`, cwd: `/work/x${n}`,
      program: shellProgram(),
    });
  }
  return {
    machines: [{ name: null, layout: "ready" }, { name: "dev-box-01", layout: remoteLayout }],
    spaces,
    panes,
    terminals,
    agents,
  };
}

function resetSpacesEnv(fixtureOpts = {}, envOverrides = {}) {
  const fx = spacesFixture(fixtureOpts);
  const env = resetHerdrTestEnv({
    validateElementMethods: "auto",
    ...fx,
    knownAgentsByMachine: { "": [CLAUDE, CODEX, ZSH], local: [CLAUDE, CODEX, ZSH], "dev-box-01": [CODEX, ZSH] },
    knownAgents: [CLAUDE, CODEX, ZSH],
    ...envOverrides,
  });
  return env;
}

function manualCards() {
  return [
    {
      address: "t-lead", canonicalAddress: "", machine: "local", isLead: true, oscStatus: "idle",
      herdrTarget: { kind: "space", spaceId: "sp-alpha", name: "Alpha Repo" }, spaceKey: "sp-alpha", labels: {},
    },
    {
      address: "t-worker", canonicalAddress: "", machine: "local", isLead: false, oscStatus: "working",
      herdrTarget: { kind: "space", spaceId: "sp-worker", name: "Worker Space" }, spaceKey: "sp-worker", labels: {},
    },
  ];
}

async function buildIndexFromEnv(env, { cards = manualCards(), connectedMachines = env.machines } = {}) {
  const { buildSpaceEntryIndex } = await loadSpaceIndex();
  return buildSpaceEntryIndex({
    spacesList: env.spaces,
    allTerminals: env.terminals,
    panesList: env.panes,
    connectedMachines,
    spaceIndex: buildHerdrSpaceIndex(env.spaces, env.panes, env.agents, null),
    cards,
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

function navSeq(env) {
  return Number(env.sharedMap.get(NAV_SEQ_KEY) || 0);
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

// Deepest element with a click handler whose collected text matches `re`.
function deepestClickable(root, re) {
  const hits = findAll(root, (n) => typeof n?._handlers?.click === "function" && re.test(textOf(n)));
  const leaves = hits.filter((h) => !hits.some((o) => o !== h && isDescendant(h, o)));
  return leaves[0] || null;
}

function hasScrollWithExplicitHeight(root) {
  return findAll(root, (n) => {
    const calls = n?._calls || [];
    const scroll = calls.some(([m]) => m === "overflow_y_scrollbar");
    const height = calls.some(([m, args]) => m === "h" && typeof args?.[0] === "number" && args[0] > 0);
    return scroll && height;
  }).length > 0;
}

function countNodes(el) {
  if (!el || typeof el !== "object") return 0;
  let total = 1;
  for (const ch of el._children || []) total += countNodes(ch);
  return total;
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

function addTerminalInSpace(env, spaceId, term, { tabId = "" } = {}) {
  const sp = env.spaces.find((s) => s.id === spaceId);
  const prefix = sp?.machine ? `${sp.machine}/` : "";
  const newTabId = tabId || `${prefix}tb-new-${term.address.replace(/[^a-z0-9]+/gi, "-")}`;
  env.spaces = env.spaces.map((s) => (s.id === spaceId
    ? { ...s, tabs: [...(s.tabs || []).map((tb) => ({ ...tb, active: false })), { id: newTabId, name: "new", index: (s.tabs || []).length, named: false, active: true }] }
    : s));
  env.panes = [...env.panes, { pane: `${prefix}pn-${newTabId}`, terminal: term.address, tab: newTabId }];
  env.terminals = [...env.terminals, { state: "live", status: "idle", space: spaceId.replace(prefix, ""), ...term }];
}

// space_launch_outcome diag events whose redacted detail/target carry the given
// outcome token ("focused", "timeout", "ambiguous").
function launchOutcomeEvents(token) {
  const re = new RegExp(`\\b${token}\\b`, "i");
  return getRecentDiagEvents().filter(
    (e) => e.event === "space_launch_outcome" && re.test(`${e.detail || ""} ${e.target || ""}`),
  );
}

const tick = () => new Promise((resolve) => setImmediate(resolve));

// Drives both timer-based (cx.timer.after) and spawn/sleep-based polling loops to completion.
async function drivePolls(env, rounds = 80) {
  for (let i = 0; i < rounds; i += 1) {
    const pendingTimers = env.timers.some((t) => t.type === "after" && !t.ran && !t.canceled);
    env.runAfterTimers();
    await env.flushSpawns();
    await tick();
    const stillPending = env.timers.some((t) => t.type === "after" && !t.ran && !t.canceled);
    if (!pendingTimers && !stillPending && env.spawns.length === 0) break;
  }
}

function withFakeNow(startMs = Date.now()) {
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

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

// ---------------------------------------------------------------------------
// 1. SHARED_KEYS
// ---------------------------------------------------------------------------

test("1. SHARED_KEYS registers LAST_HARNESS_BY_MACHINE, OTHER_SPACES_EXPANDED, and NAV_SEQ", () => {
  assert.equal(SHARED_KEYS.LAST_HARNESS_BY_MACHINE, LAST_HARNESS_KEY);
  assert.equal(SHARED_KEYS.OTHER_SPACES_EXPANDED, OTHER_SPACES_KEY);
  assert.equal(SHARED_KEYS.NAV_SEQ, NAV_SEQ_KEY);
});

// ---------------------------------------------------------------------------
// 2. space_index.js buildSpaceEntryIndex
// ---------------------------------------------------------------------------

test("2a. buildSpaceEntryIndex returns entries in spaces() order with byId lookup, bare/qualified ids, machine, and tab/shell counts", async () => {
  const env = resetSpacesEnv();
  const idx = await buildIndexFromEnv(env);
  assert.ok(Array.isArray(idx.entries), "entries must be an array");
  assert.deepEqual(idx.entries.map((e) => e.id), env.spaces.map((s) => s.id));

  const alpha = entryById(idx, "sp-alpha");
  assert.ok(alpha, "byId must resolve sp-alpha");
  assert.equal(alpha.bareId, "sp-alpha");
  assert.equal(alpha.name, "Alpha Repo");
  assert.equal(alpha.folder, "/work/alpha");
  assert.equal(alpha.machine, "local");
  assert.equal(alpha.isRemote, false);
  assert.equal(alpha.tabCount, 1);
  assert.equal(alpha.agentCount, 1);

  const remote = entryById(idx, "dev-box-01/sp-r1");
  assert.ok(remote, "byId must resolve machine-qualified remote id");
  assert.equal(remote.bareId, "sp-r1");
  assert.equal(remote.machine, "dev-box-01");
  assert.equal(remote.isRemote, true);

  const shells = entryById(idx, "sp-shells");
  assert.equal(shells.tabCount, 2);
  assert.equal(shells.shellCount, 2);
  assert.equal(shells.agentCount, 0);
});

test("2b. buildSpaceEntryIndex marks ready ONLY for layout === 'ready' (never for loading, unavailable, or missing machines)", async () => {
  const env = resetSpacesEnv();
  env.spaces = [
    ...env.spaces,
    { id: "ghost-box/sp-g1", name: "Ghost", named: true, folder: "/srv/ghost", machine: "ghost-box", tabs: [] },
  ];

  const readyIdx = await buildIndexFromEnv(env);
  assert.equal(entryById(readyIdx, "sp-alpha").ready, true, "local space on ready machine is ready");
  assert.equal(entryById(readyIdx, "dev-box-01/sp-r1").ready, true, "remote space on ready machine is ready");
  assert.equal(entryById(readyIdx, "dev-box-01/sp-r1").offline, false);
  assert.equal(
    entryById(readyIdx, "ghost-box/sp-g1").ready,
    false,
    "machine missing from a non-empty machines() list must never be silently ready",
  );

  const loadingIdx = await buildIndexFromEnv(env, {
    connectedMachines: [{ name: null, layout: "ready" }, { name: "dev-box-01", layout: "loading" }],
  });
  assert.equal(entryById(loadingIdx, "dev-box-01/sp-r1").ready, false, "loading layout is not ready");

  const offlineIdx = await buildIndexFromEnv(env, {
    connectedMachines: [{ name: null, layout: "ready" }, { name: "dev-box-01", layout: "unavailable" }],
  });
  const offlineRemote = entryById(offlineIdx, "dev-box-01/sp-r1");
  assert.equal(offlineRemote.ready, false, "unavailable layout is not ready");
  assert.equal(offlineRemote.offline, true, "unavailable layout marks the space offline");
  assert.ok(String(offlineRemote.offlineReason || "").length > 0, "offline space carries a reason");
});

test("2c. buildSpaceEntryIndex derives spacesWithAgents from ALL supplied live cards (worker-only spaces count)", async () => {
  const env = resetSpacesEnv();
  const idx = await buildIndexFromEnv(env);
  assert.ok(idx.spacesWithAgents instanceof Set, "spacesWithAgents must be a Set");
  assert.equal(idx.spacesWithAgents.has("sp-alpha"), true);
  assert.equal(idx.spacesWithAgents.has("sp-worker"), true, "worker (non-Lead) cards still mark their space");
  assert.equal(idx.spacesWithAgents.has("sp-shells"), false);
  assert.equal(idx.spacesWithAgents.has("dev-box-01/sp-r1"), false);
  assert.equal(entryById(idx, "sp-worker").agentCount, 1);

  const noCardsIdx = await buildIndexFromEnv(env, { cards: [] });
  assert.equal(noCardsIdx.spacesWithAgents.size, 0);
});

test("2d. buildSpaceEntryIndex resolves activeTerminalAddr strictly from the active tab's live pane terminal", async () => {
  const env = resetSpacesEnv();
  env.spaces = [
    ...env.spaces,
    {
      id: "sp-dead", name: "Dead Active", named: true, folder: "/work/dead", machine: null,
      tabs: [
        { id: "tb-d1", name: "dead", index: 0, named: false, active: true },
        { id: "tb-d2", name: "live", index: 1, named: false, active: false },
      ],
    },
  ];
  env.panes = [
    ...env.panes,
    { pane: "pn-d1", terminal: "t-dead", tab: "tb-d1" },
    { pane: "pn-d2", terminal: "t-live2", tab: "tb-d2" },
  ];
  env.terminals = [
    ...env.terminals,
    { address: "t-dead", name: "dead", state: "finished", status: "idle", space: "sp-dead", cwd: "/work/dead", program: shellProgram() },
    { address: "t-live2", name: "live2", state: "live", status: "idle", space: "sp-dead", cwd: "/work/dead", program: shellProgram() },
  ];
  const idx = await buildIndexFromEnv(env);

  const alpha = entryById(idx, "sp-alpha");
  assert.equal(alpha.activeTerminalAddr, "t-lead");
  assert.equal(alpha.activeTerminalIsShell, false);

  const shells = entryById(idx, "sp-shells");
  assert.equal(shells.activeTerminalAddr, "t-shell", "active tab tb-s1 wins over inactive tb-s2");
  assert.equal(shells.activeTerminalIsShell, true);

  assert.equal(entryById(idx, "dev-box-01/sp-r1").activeTerminalAddr, "dev-box-01/t-rshell");
  assert.equal(entryById(idx, "sp-empty").activeTerminalAddr, "", "active tab without a pane terminal resolves to ''");
  assert.equal(
    entryById(idx, "sp-dead").activeTerminalAddr,
    "",
    "finished active-tab terminal resolves to '' (never falls back to another tab's live terminal)",
  );
});

test("2e. buildSpaceEntryIndex hasExplicitFolder/effectiveFolder/fallbackCwd and GPUI-safe safeId", async () => {
  const env = resetSpacesEnv();
  env.spaces = [
    ...env.spaces,
    { id: "dev-box-01/Sp_R2.Weird", name: "Weird Id", named: true, folder: "/srv/weird", machine: "dev-box-01", tabs: [] },
  ];
  const idx = await buildIndexFromEnv(env);

  const alpha = entryById(idx, "sp-alpha");
  assert.equal(alpha.hasExplicitFolder, true);
  assert.equal(alpha.effectiveFolder, "/work/alpha");

  const shells = entryById(idx, "sp-shells");
  assert.equal(shells.hasExplicitFolder, false, "blank sp.folder is not an explicit folder");
  assert.equal(shells.folder, "");
  assert.equal(shells.fallbackCwd, "/work/shellonly", "fallbackCwd comes from the active terminal cwd");
  assert.equal(shells.effectiveFolder, "/work/shellonly");

  for (const entry of idx.entries) {
    assert.match(entry.safeId, /^[a-z0-9_-]+$/, `safeId for ${entry.id} must be lowercase [a-z0-9_-]`);
  }
  assert.equal(entryById(idx, "dev-box-01/sp-r1").safeId, "dev-box-01-sp-r1");
  const weird = entryById(idx, "dev-box-01/Sp_R2.Weird");
  assert.match(weird.safeId, /^[a-z0-9_-]+$/);
  assert.notEqual(weird.safeId, entryById(idx, "dev-box-01/sp-r1").safeId);
});

// ---------------------------------------------------------------------------
// 3. place_launch.js
// ---------------------------------------------------------------------------

test("3a. place_launch imports cleanly on older herdr-app without knownAgents and still launches shells", async () => {
  const env = resetSpacesEnv({}, { omitKnownAgents: true });
  const herdrApi = await import("herdr");
  assert.equal(typeof herdrApi.knownAgents, "undefined", "loader simulates an older herdr-app");

  const placeLaunch = await loadPlaceLaunch();
  for (const name of [
    "fetchKnownAgentsCached",
    "getKnownAgentsState",
    "getLastHarness",
    "rememberLastHarness",
    "launchTabInSpace",
    "resumeSpace",
    "openManagedLaunchForSpace",
    "probeCliSupportsSpace",
    "getCliSupportsSpace",
  ]) {
    assert.equal(typeof placeLaunch[name], "function", `place_launch must export ${name}`);
  }

  const state = makeBaseState();
  const view = createView("sidebar", {}, state);
  const cx = env.createCx();
  placeLaunch.fetchKnownAgentsCached(view.client, "local", cx);
  await env.flushSpawns();
  const kaState = placeLaunch.getKnownAgentsState(view.client, "local");
  assert.equal(kaState.status, "unavailable", "missing knownAgents API marks the cache unavailable");
  assert.deepEqual(kaState.items, []);
  assert.equal(env.knownAgentsCalls.length, 0);

  const idx = await buildIndexFromEnv(env);
  const res = placeLaunch.launchTabInSpace(view, cx, entryById(idx, "sp-alpha"), { kind: "shell" });
  assert.equal(res?.ok, true);
  assert.deepEqual(runCallsOf(env, "tab.new").map((c) => c.args), [
    { space: "sp-alpha", folder: "/work/alpha", focus: false },
  ]);
  await drivePolls(env);
});

test("3b. fetchKnownAgentsCached caches per client for 60s, queries the remote machine with { on }, and no-ops in checking()", async () => {
  const env = resetSpacesEnv();
  const placeLaunch = await loadPlaceLaunch();
  const clock = withFakeNow(1_000_000);
  try {
    const clientA = new clientMod.TeamClient();
    const clientB = new clientMod.TeamClient();
    const cx = env.createCx();

    env.checking = true;
    placeLaunch.fetchKnownAgentsCached(clientA, "dev-box-01", cx);
    await env.flushSpawns();
    assert.equal(env.knownAgentsCalls.length, 0, "checking() must not call knownAgents");
    env.checking = false;

    placeLaunch.fetchKnownAgentsCached(clientA, "dev-box-01", cx);
    await env.flushSpawns();
    assert.equal(env.knownAgentsCalls.length, 1);
    assert.equal(env.knownAgentsCalls[0].on, "dev-box-01");
    const ready = placeLaunch.getKnownAgentsState(clientA, "dev-box-01");
    assert.equal(ready.status, "ready");
    assert.deepEqual(ready.items.map((i) => i.key), ["codex", "zsh"]);

    clock.advance(30_000);
    placeLaunch.fetchKnownAgentsCached(clientA, "dev-box-01", cx);
    await env.flushSpawns();
    assert.equal(env.knownAgentsCalls.length, 1, "within the 60s success TTL the cache is reused");

    placeLaunch.fetchKnownAgentsCached(clientB, "dev-box-01", cx);
    await env.flushSpawns();
    assert.equal(env.knownAgentsCalls.length, 2, "caches are per client (WeakMap), not module-global");

    clock.advance(31_000);
    placeLaunch.fetchKnownAgentsCached(clientA, "dev-box-01", cx);
    await env.flushSpawns();
    assert.equal(env.knownAgentsCalls.length, 3, "after 60s the cache refetches");
  } finally {
    clock.restore();
  }
});

test("3c. fetchKnownAgentsCached negative-caches failures for 15s", async () => {
  const env = resetSpacesEnv();
  const placeLaunch = await loadPlaceLaunch();
  const clock = withFakeNow(2_000_000);
  try {
    const client = new clientMod.TeamClient();
    const cx = env.createCx();
    env.knownAgentsImpl = async () => {
      throw new Error("machine unreachable");
    };
    placeLaunch.fetchKnownAgentsCached(client, "dev-box-01", cx);
    await env.flushSpawns();
    assert.equal(env.knownAgentsCalls.length, 1);
    const failed = placeLaunch.getKnownAgentsState(client, "dev-box-01");
    assert.equal(failed.status, "error");
    assert.deepEqual(failed.items, []);

    clock.advance(5_000);
    placeLaunch.fetchKnownAgentsCached(client, "dev-box-01", cx);
    await env.flushSpawns();
    assert.equal(env.knownAgentsCalls.length, 1, "failures are negative-cached for 15s");

    env.knownAgentsImpl = null;
    clock.advance(11_000);
    placeLaunch.fetchKnownAgentsCached(client, "dev-box-01", cx);
    await env.flushSpawns();
    assert.equal(env.knownAgentsCalls.length, 2, "after 15s a failed machine is retried");
    assert.equal(placeLaunch.getKnownAgentsState(client, "dev-box-01").status, "ready");
  } finally {
    clock.restore();
  }
});

test("3d. fetchKnownAgentsCached evicts a 10s stale in-flight lock and a slow stale reply never overwrites newer data", async () => {
  const env = resetSpacesEnv();
  const placeLaunch = await loadPlaceLaunch();
  const clock = withFakeNow(3_000_000);
  try {
    const client = new clientMod.TeamClient();
    const cx = env.createCx();
    const replies = [];
    env.knownAgentsImpl = () => {
      const d = deferred();
      replies.push(d);
      return d.promise;
    };

    placeLaunch.fetchKnownAgentsCached(client, "local", cx);
    await tick();
    assert.equal(env.knownAgentsCalls.length, 1);

    placeLaunch.fetchKnownAgentsCached(client, "local", cx);
    await tick();
    assert.equal(env.knownAgentsCalls.length, 1, "single-flight while a fresh request is in flight");

    clock.advance(10_500);
    placeLaunch.fetchKnownAgentsCached(client, "local", cx);
    await tick();
    assert.equal(env.knownAgentsCalls.length, 2, "a >10s stale in-flight lock is evicted");

    replies[1].resolve([CLAUDE]);
    await tick();
    await tick();
    assert.deepEqual(placeLaunch.getKnownAgentsState(client, "local").items.map((i) => i.key), ["claude"]);

    replies[0].resolve([CODEX]);
    await env.flushSpawns();
    await tick();
    assert.deepEqual(
      placeLaunch.getKnownAgentsState(client, "local").items.map((i) => i.key),
      ["claude"],
      "generation guard drops the older, slower reply",
    );
  } finally {
    clock.restore();
  }
});

test("3e. rememberLastHarness stores only { key, name } per machine (never the executable run argv)", async () => {
  const env = resetSpacesEnv();
  const placeLaunch = await loadPlaceLaunch();
  placeLaunch.rememberLastHarness("local", { ...CLAUDE, run: ["claude", "--dangerous-argv-marker"] });
  placeLaunch.rememberLastHarness("dev-box-01", ZSH);

  assert.deepEqual(placeLaunch.getLastHarness("local"), { key: "claude", name: "Claude" });
  assert.deepEqual(placeLaunch.getLastHarness("dev-box-01"), { key: "zsh", name: "zsh" });
  assert.equal(placeLaunch.getLastHarness("other-box") ?? null, null);

  const stored = env.sharedMap.get(LAST_HARNESS_KEY);
  assert.ok(stored && typeof stored === "object", "last harness map is stored under SHARED_KEYS.LAST_HARNESS_BY_MACHINE");
  const serialized = JSON.stringify(stored);
  assert.doesNotMatch(serialized, /dangerous-argv-marker/);
  assert.doesNotMatch(serialized, /"run"/);
});

test("3f. launchTabInSpace runs tab.new { space, folder, argv?, focus:false } and omits folder when sp.folder is blank", async () => {
  const env = resetSpacesEnv();
  const placeLaunch = await loadPlaceLaunch();
  const state = makeBaseState();
  const view = createView("sidebar", {}, state);
  const idx = await buildIndexFromEnv(env);

  const resShell = placeLaunch.launchTabInSpace(view, env.createCx(), entryById(idx, "sp-alpha"), { kind: "shell" });
  assert.equal(resShell?.ok, true);
  const resAgent = placeLaunch.launchTabInSpace(view, env.createCx(), entryById(idx, "sp-worker"), {
    kind: "agent",
    harness: CLAUDE,
    argv: CLAUDE.run,
  });
  assert.equal(resAgent?.ok, true);
  const resBlank = placeLaunch.launchTabInSpace(view, env.createCx(), entryById(idx, "sp-shells"), { kind: "shell" });
  assert.equal(resBlank?.ok, true);
  const resRemote = placeLaunch.launchTabInSpace(view, env.createCx(), entryById(idx, "dev-box-01/sp-r1"), { kind: "shell" });
  assert.equal(resRemote?.ok, true);

  assert.deepEqual(runCallsOf(env, "tab.new").map((c) => c.args), [
    { space: "sp-alpha", folder: "/work/alpha", focus: false },
    { space: "sp-worker", folder: "/work/worker", argv: ["claude"], focus: false },
    { space: "sp-shells", focus: false },
    { space: "dev-box-01/sp-r1", folder: "/srv/api", focus: false },
  ]);
  assert.equal(runCallsOf(env, "space.new").length, 0, "launching into a space never creates a new space");
  await drivePolls(env);
});

test("3g. launchTabInSpace revalidates machines() and spaces() at click time and refuses without a local space.new fallback", async () => {
  const env = resetSpacesEnv();
  const placeLaunch = await loadPlaceLaunch();
  const state = makeBaseState();
  const view = createView("sidebar", {}, state);
  const idx = await buildIndexFromEnv(env);
  const remote = entryById(idx, "dev-box-01/sp-r1");
  assert.equal(remote.ready, true, "entry was ready at render time");

  env.machines = [{ name: null, layout: "ready" }, { name: "dev-box-01", layout: "loading" }];
  const resLoading = placeLaunch.launchTabInSpace(view, env.createCx(), remote, { kind: "shell" });
  assert.equal(resLoading?.ok, false);

  env.machines = [{ name: null, layout: "ready" }, { name: "dev-box-01", layout: "unavailable" }];
  const resOffline = placeLaunch.launchTabInSpace(view, env.createCx(), remote, { kind: "shell" });
  assert.equal(resOffline?.ok, false);

  env.machines = [{ name: null, layout: "ready" }, { name: "dev-box-01", layout: "ready" }];
  const alpha = entryById(idx, "sp-alpha");
  env.spaces = env.spaces.filter((s) => s.id !== "sp-alpha");
  const resGone = placeLaunch.launchTabInSpace(view, env.createCx(), alpha, { kind: "shell" });
  assert.equal(resGone?.ok, false, "a space closed since render is refused");

  assert.equal(runCallsOf(env, "tab.new").length, 0);
  assert.equal(runCallsOf(env, "space.new").length, 0, "never falls back to space.new on local");

  env.checking = true;
  const resChecking = placeLaunch.launchTabInSpace(view, env.createCx(), remote, { kind: "shell" });
  env.checking = false;
  assert.equal(resChecking?.ok, false);
  assert.equal(env.runCalls.length, 0, "checking() is a strict no-op");
});

test("3h. launchTabInSpace single-flight lock per space prevents duplicate rapid-click launches", async () => {
  const env = resetSpacesEnv();
  const placeLaunch = await loadPlaceLaunch();
  const state = makeBaseState();
  const view = createView("sidebar", {}, state);
  const idx = await buildIndexFromEnv(env);
  const alpha = entryById(idx, "sp-alpha");

  placeLaunch.launchTabInSpace(view, env.createCx(), alpha, { kind: "shell" });
  const second = placeLaunch.launchTabInSpace(view, env.createCx(), alpha, { kind: "shell" });
  assert.equal(second?.ok, false, "second rapid click on the same space is rejected");
  placeLaunch.launchTabInSpace(view, env.createCx(), entryById(idx, "sp-worker"), { kind: "shell" });
  assert.deepEqual(
    runCallsOf(env, "tab.new").map((c) => c.args.space),
    ["sp-alpha", "sp-worker"],
    "the lock is per space, not global",
  );
  await drivePolls(env);
});

test("3i. launchTabInSpace focuses only a uniquely identified new live terminal in the launched space", async () => {
  const env = resetSpacesEnv();
  const placeLaunch = await loadPlaceLaunch();
  const state = makeBaseState();
  const view = createView("sidebar", {}, state);
  const idx = await buildIndexFromEnv(env);

  placeLaunch.launchTabInSpace(view, env.createCx(), entryById(idx, "sp-alpha"), { kind: "agent", harness: CLAUDE, argv: CLAUDE.run });
  const navBefore = navSeq(env);
  addTerminalInSpace(env, "sp-alpha", {
    address: "t-new-claude", name: "claude", cwd: "/work/alpha",
    program: { key: "claude", name: "Claude", shell: false, agent: true },
  });
  await drivePolls(env);

  const focusCalls = runCallsOf(env, "agent.focus").map((c) => c.args.terminal);
  assert.ok(focusCalls.includes("t-new-claude"), `expected agent.focus on the new terminal, got ${JSON.stringify(focusCalls)}`);
  assert.ok(navSeq(env) > navBefore, "focusing the launched tab is a navigation (NAV_SEQ bump)");
});

test("3j. launchTabInSpace never focuses a new terminal from a different space (no addedAll[0] fallback) and notifies on timeout", async () => {
  const env = resetSpacesEnv();
  _resetDiagLogForTests();
  const placeLaunch = await loadPlaceLaunch();
  const state = makeBaseState();
  const view = createView("sidebar", {}, state);
  const idx = await buildIndexFromEnv(env);

  placeLaunch.launchTabInSpace(view, env.createCx(), entryById(idx, "sp-alpha"), { kind: "shell" });
  addTerminalInSpace(env, "sp-worker", {
    address: "t-unrelated", name: "zsh", cwd: "/work/worker", program: shellProgram(),
  });
  await drivePolls(env);

  const focusCalls = runCallsOf(env, "agent.focus").map((c) => c.args.terminal);
  assert.ok(!focusCalls.includes("t-unrelated"), "must not focus a terminal spawned in another space");
  assert.equal(focusCalls.length, 0);
  assert.ok(env.notifyCalls.length >= 1, "timeout with 0 matches notifies the operator");
  assert.match(JSON.stringify(env.notifyCalls.at(-1)), /timed out|not detect|no new|could not find/i);
  assert.ok(launchOutcomeEvents("timeout").length >= 1, "timeout path records a space_launch_outcome diag event with outcome=timeout");
  assert.equal(launchOutcomeEvents("focused").length, 0);
});

test("3k. launchTabInSpace leaves focus unchanged and notifies when 2+ new terminals match the space", async () => {
  const env = resetSpacesEnv();
  _resetDiagLogForTests();
  const placeLaunch = await loadPlaceLaunch();
  const state = makeBaseState();
  const view = createView("sidebar", {}, state);
  const idx = await buildIndexFromEnv(env);

  placeLaunch.launchTabInSpace(view, env.createCx(), entryById(idx, "sp-alpha"), { kind: "shell" });
  addTerminalInSpace(env, "sp-alpha", { address: "t-new-a", name: "zsh", cwd: "/work/alpha", program: shellProgram() });
  addTerminalInSpace(env, "sp-alpha", { address: "t-new-b", name: "zsh", cwd: "/work/alpha", program: shellProgram() });
  await drivePolls(env);

  assert.equal(runCallsOf(env, "agent.focus").length, 0, "ambiguous match leaves focus unchanged");
  assert.ok(env.notifyCalls.length >= 1);
  assert.match(JSON.stringify(env.notifyCalls.at(-1)), /ambiguous|multiple|2 new|more than one/i);
  assert.ok(launchOutcomeEvents("ambiguous").length >= 1, "ambiguous path records a space_launch_outcome diag event with outcome=ambiguous");
  assert.equal(launchOutcomeEvents("focused").length, 0);
});

test("3l. launchTabInSpace skips auto-focus when NAV_SEQ changed or the composer is focused", async () => {
  const env = resetSpacesEnv();
  const placeLaunch = await loadPlaceLaunch();
  const state = makeBaseState();
  const view = createView("sidebar", {}, state);
  const idx = await buildIndexFromEnv(env);

  placeLaunch.launchTabInSpace(view, env.createCx(), entryById(idx, "sp-alpha"), { kind: "shell" });
  env.sharedMap.set(NAV_SEQ_KEY, navSeq(env) + 1);
  addTerminalInSpace(env, "sp-alpha", { address: "t-nav-moved", name: "zsh", cwd: "/work/alpha", program: shellProgram() });
  await drivePolls(env);
  assert.equal(runCallsOf(env, "agent.focus").length, 0, "operator navigated elsewhere: do not steal focus");

  placeLaunch.launchTabInSpace(view, env.createCx(), entryById(idx, "sp-worker"), { kind: "shell" });
  env.sharedMap.set(SHARED_KEYS.COMPOSER_FOCUSED, true);
  addTerminalInSpace(env, "sp-worker", { address: "t-composer", name: "zsh", cwd: "/work/worker", program: shellProgram() });
  await drivePolls(env);
  assert.equal(runCallsOf(env, "agent.focus").length, 0, "composer focus is never stolen");
  assert.equal(runCallsOf(env, "tab.new").length, 2);
});

test("3m. launchTabInSpace warns when a native agent launch is hidden by the active sidebar filter and logs a redacted outcome", async () => {
  const env = resetSpacesEnv();
  _resetDiagLogForTests();
  const placeLaunch = await loadPlaceLaunch();
  const state = makeBaseState();
  const view = createView("sidebar", {}, state);
  const idx = await buildIndexFromEnv(env);
  env.sharedMap.set(SHARED_KEYS.SIDEBAR_SCOPE_FILTER, "leads");

  const secretHarness = { ...CLAUDE, run: ["claude", "--secret-argv-marker"] };
  placeLaunch.launchTabInSpace(view, env.createCx(), entryById(idx, "sp-worker"), {
    kind: "agent",
    harness: secretHarness,
    argv: secretHarness.run,
    task: "private task text marker",
  });
  addTerminalInSpace(env, "sp-worker", {
    address: "t-native", name: "claude", cwd: "/work/worker",
    program: { key: "claude", name: "Claude", shell: false, agent: true },
  });
  await drivePolls(env);

  assert.ok(
    env.notifyCalls.some((n) => /hidden|filter/i.test(JSON.stringify(n))),
    `expected a hidden-by-filter warning, got ${JSON.stringify(env.notifyCalls)}`,
  );
  const outcomes = getRecentDiagEvents().filter((e) => e.event === "space_launch_outcome");
  assert.ok(outcomes.length >= 1, "space_launch_outcome diag event recorded");
  assert.ok(
    launchOutcomeEvents("focused").length >= 1,
    `diag detail/target must carry the outcome token "focused", got ${JSON.stringify(outcomes)}`,
  );
  const serialized = JSON.stringify(outcomes);
  assert.doesNotMatch(serialized, /secret-argv-marker/);
  assert.doesNotMatch(serialized, /private task text marker/);
});

test("3n. resumeSpace focuses the active tab terminal (room-stage for agents, shells-stage for shells), bumps NAV_SEQ, and never spawns", async () => {
  const env = resetSpacesEnv();
  const placeLaunch = await loadPlaceLaunch();
  const state = makeBaseState();
  const view = createView("sidebar", {}, state);
  const idx = await buildIndexFromEnv(env);

  const nav0 = navSeq(env);
  placeLaunch.resumeSpace(view, env.createCx(), entryById(idx, "sp-alpha"), state, env.terminals);
  assert.ok(runCallsOf(env, "layout.select").some((c) => c.args.child === "room-stage"));
  assert.ok(runCallsOf(env, "agent.focus").some((c) => c.args.terminal === "t-lead"));
  assert.ok(navSeq(env) > nav0, "resume bumps NAV_SEQ");

  env.runCalls.length = 0;
  const nav1 = navSeq(env);
  placeLaunch.resumeSpace(view, env.createCx(), entryById(idx, "sp-shells"), state, env.terminals);
  assert.ok(runCallsOf(env, "layout.select").some((c) => c.args.child === "shells-stage"));
  assert.ok(runCallsOf(env, "agent.focus").some((c) => c.args.terminal === "t-shell"));
  assert.ok(navSeq(env) > nav1);

  env.runCalls.length = 0;
  env.notifyCalls.length = 0;
  placeLaunch.resumeSpace(view, env.createCx(), entryById(idx, "sp-empty"), state, env.terminals);
  assert.equal(runCallsOf(env, "agent.focus").length, 0);
  assert.ok(env.notifyCalls.length >= 1, "no live terminal in the active tab notifies cleanly");

  for (const cmd of ["tab.new", "space.new"]) {
    assert.equal(runCallsOf(env, cmd).length, 0, `resumeSpace must never ${cmd}`);
  }
});

test("3o. openManagedLaunchForSpace prefills machine and repo and binds boundSpace only for explicit folders", async () => {
  const env = resetSpacesEnv();
  const placeLaunch = await loadPlaceLaunch();
  const idx = await buildIndexFromEnv(env);

  placeLaunch.openManagedLaunchForSpace("spawn-agent", entryById(idx, "sp-alpha"));
  let props = env.openOverlayCalls.at(-1)?.props || {};
  assert.equal(props.overlayKind, "spawn-agent");
  assert.equal(props.machine, "local");
  assert.equal(props.repo, "/work/alpha");
  assert.equal(boundSpaceId(props.boundSpace), "sp-alpha");

  placeLaunch.openManagedLaunchForSpace("load-team", entryById(idx, "dev-box-01/sp-r1"));
  props = env.openOverlayCalls.at(-1)?.props || {};
  assert.equal(props.overlayKind, "load-team");
  assert.equal(props.machine, "dev-box-01");
  assert.equal(props.repo, "/srv/api");
  assert.equal(boundSpaceId(props.boundSpace), "dev-box-01/sp-r1");

  placeLaunch.openManagedLaunchForSpace("create-temp", entryById(idx, "sp-shells"));
  props = env.openOverlayCalls.at(-1)?.props || {};
  assert.equal(props.overlayKind, "create-temp");
  assert.equal(props.repo, "/work/shellonly", "repo falls back to the effective (cwd) folder");
  assert.equal(boundSpaceId(props.boundSpace), "", "cwd-inferred folders never bind the space");
});

test("3p. probeCliSupportsSpace probes `team spawn --help` once per client, caches support, and no-ops in checking()", async () => {
  const env = resetSpacesEnv();
  const placeLaunch = await loadPlaceLaunch();
  const helpCalls = [];
  env.execImpl = async (_cmd, args) => {
    if (Array.isArray(args) && args.includes("--help")) {
      helpCalls.push(args);
      return { code: 0, stdout: "usage: team spawn AGENT [--on MACHINE] [--repo PATH] [--space SPACE]\n", stderr: "" };
    }
    return { code: 0, stdout: "", stderr: "" };
  };
  const state = makeBaseState();

  const clientA = new clientMod.TeamClient();
  const viewA = createView("sidebar", {}, state, { clientInstance: clientA });

  env.checking = true;
  placeLaunch.probeCliSupportsSpace(viewA, env.createCx());
  await env.flushSpawns();
  env.checking = false;
  assert.equal(helpCalls.length, 0, "checking() must not exec");

  placeLaunch.probeCliSupportsSpace(viewA, env.createCx());
  await env.flushSpawns();
  const firstCount = helpCalls.length;
  assert.ok(firstCount >= 1 && firstCount <= 2, `expected spawn/teams launch --help probes, got ${firstCount}`);
  assert.ok(helpCalls.some((a) => a.includes("spawn")), "probes team spawn --help");
  assert.equal(placeLaunch.getCliSupportsSpace(viewA), true);

  placeLaunch.probeCliSupportsSpace(viewA, env.createCx());
  await env.flushSpawns();
  assert.equal(helpCalls.length, firstCount, "probe runs once per client");

  env.execImpl = async (_cmd, args) => {
    if (Array.isArray(args) && args.includes("--help")) {
      helpCalls.push(args);
      return { code: 0, stdout: "usage: team spawn AGENT [--on MACHINE] [--repo PATH]\n", stderr: "" };
    }
    return { code: 0, stdout: "", stderr: "" };
  };
  const clientB = new clientMod.TeamClient();
  const viewB = createView("sidebar", {}, state, { clientInstance: clientB });
  placeLaunch.probeCliSupportsSpace(viewB, env.createCx());
  await env.flushSpawns();
  assert.ok(helpCalls.length > firstCount, "a new client probes again");
  assert.equal(placeLaunch.getCliSupportsSpace(viewB), false, "older CLI without --space is unsupported");
});

// ---------------------------------------------------------------------------
// 4. focus.js NAV_SEQ and openAgentShell explicit space binding
// ---------------------------------------------------------------------------

test("4a. focusAgentInRoom, focusShellInRoom, and focusRoomShellTab bump NAV_SEQ; restoreRoomTerminalFocus and sidebar render do not", () => {
  const env = resetSpacesEnv();
  const state = makeBaseState();
  assert.equal(navSeq(env), 0);

  focusMod.focusAgentInRoom("t-lead", env.createCx(), { terminals: env.terminals });
  const afterAgent = navSeq(env);
  assert.ok(afterAgent >= 1, "focusAgentInRoom bumps NAV_SEQ");

  focusMod.focusShellInRoom("t-shell", env.createCx(), { terminals: env.terminals });
  const afterShell = navSeq(env);
  assert.ok(afterShell > afterAgent, "focusShellInRoom bumps NAV_SEQ");

  focusMod.focusRoomShellTab("t-shell", env.createCx(), { terminals: env.terminals, ownerAddress: "t-lead" });
  const afterTab = navSeq(env);
  assert.ok(afterTab > afterShell, "focusRoomShellTab bumps NAV_SEQ");

  focusMod.restoreRoomTerminalFocus(env.createCx(), { terminals: env.terminals });
  assert.equal(navSeq(env), afterTab, "restoreRoomTerminalFocus is recovery, not navigation");

  const sbView = createView("sidebar", {}, state);
  renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  assert.equal(navSeq(env), afterTab, "sidebar render never bumps NAV_SEQ");
});

test("4b. openAgentShell uses tab.new in an explicit (herdrTarget/herdr.space) binding, refuses unready machines, and keeps space.new for unbound ctx", () => {
  const env = resetSpacesEnv();
  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const state = makeBaseState({ identityContext: idCtx, identityStatus: "ready" });

  const ctxLocal = {
    address: "t-lead", canonicalMachine: "core:A-local", cwd: "/work/alpha",
    herdrTarget: { kind: "space", spaceId: "sp-alpha", name: "Alpha Repo" }, labels: {},
  };
  const resLocal = focusMod.openAgentShell(ctxLocal, state);
  assert.equal(resLocal.ok, true);
  assert.deepEqual(env.runCalls.map((c) => ({ cmd: c.cmd, args: c.args })), [
    { cmd: "tab.new", args: { space: "sp-alpha", folder: "/work/alpha", focus: false } },
  ]);

  env.runCalls.length = 0;
  const ctxRemote = {
    address: "dev-box-01/t-r", canonicalMachine: "core:B-remote", cwd: "/srv/api",
    labels: { "herdr.space": "sp-r1" },
  };
  const resRemote = focusMod.openAgentShell(ctxRemote, state);
  assert.equal(resRemote.ok, true);
  assert.deepEqual(env.runCalls.map((c) => ({ cmd: c.cmd, args: c.args })), [
    { cmd: "tab.new", args: { space: "dev-box-01/sp-r1", folder: "/srv/api", focus: false } },
  ], "remote herdr.space label is machine-qualified");

  env.runCalls.length = 0;
  env.machines = [{ name: null, layout: "ready" }, { name: "dev-box-01", layout: "loading" }];
  const resNotReady = focusMod.openAgentShell(ctxRemote, state, { fallbackToLocal: true });
  assert.equal(resNotReady.ok, false, "explicit space on an unready machine is refused");
  assert.equal(env.runCalls.length, 0, "no local fallback for an explicit space binding");

  env.machines = [{ name: null, layout: "ready" }, { name: "dev-box-01", layout: "ready" }];
  const ctxInferred = { address: "t-lead", canonicalMachine: "core:A-local", cwd: "/work/alpha", spaceKey: "sp-alpha", labels: {} };
  const resInferred = focusMod.openAgentShell(ctxInferred, state);
  assert.equal(resInferred.ok, true);
  assert.deepEqual(env.runCalls.map((c) => ({ cmd: c.cmd, args: c.args })), [
    { cmd: "space.new", args: { machine: "", folder: "/work/alpha", focus: false } },
  ], "folder-inferred spaceKey is not an explicit binding");
});

test("4c. spawnRoomCompanionShell in an explicitly bound space uses tab.new and still tags team.shell=1 and team.parent", async () => {
  const env = resetSpacesEnv();
  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const state = makeBaseState({ identityContext: idCtx, identityStatus: "ready" });
  const view = createView("room-header", {}, state);
  const ctx = {
    address: "t-lead", canonicalAddress: "core:A-local/t-lead", canonicalMachine: "core:A-local", cwd: "/work/alpha",
    herdrTarget: { kind: "space", spaceId: "sp-alpha", name: "Alpha Repo" }, labels: {},
  };
  const res = roomTabsMod.spawnRoomCompanionShell(ctx, state, view, env.createCx());
  assert.equal(res?.ok, true);
  assert.deepEqual(runCallsOf(env, "tab.new").map((c) => c.args), [
    { space: "sp-alpha", folder: "/work/alpha", focus: false },
  ]);
  assert.equal(runCallsOf(env, "space.new").length, 0);

  addTerminalInSpace(env, "sp-alpha", { address: "t-companion", name: "zsh", cwd: "/work/alpha", program: shellProgram() });
  await drivePolls(env);
  const labelCalls = env.hcCalls.map((c) => c.args).filter((a) => a[0] === "label");
  assert.ok(
    labelCalls.some((a) => a[1] === "t-companion" && a.includes("team.shell=1") && a.includes("team.parent=core:A-local/t-lead")),
    `expected team.shell/team.parent tagging, got ${JSON.stringify(labelCalls)}`,
  );
});

// ---------------------------------------------------------------------------
// 5. Spaces Quick-Launcher popup + space-menu overlay + palette
// ---------------------------------------------------------------------------

function renderSidebarTree(env, view, state) {
  return renderWithGuard(env, () => sidebarMod.renderSidebar(view, env.createCx(), env.theme, state));
}

// Fixture space ids are lowercase [a-z0-9/-], so this mirrors buildSpaceEntryIndex's
// safeId (2e: "dev-box-01/sp-r1" -> "dev-box-01-sp-r1").
function safeIdOf(spaceId) {
  return String(spaceId).toLowerCase().replace(/[^a-z0-9_-]+/g, "-");
}

// Exact `${prefix}${safeId}` row ids only (never child ids such as `${rowId}-plus`).
function exactRowIds(tree, prefix, spacesList) {
  const rowIds = new Set(spacesList.map((sp) => `${prefix}${safeIdOf(sp.id)}`));
  return collectIdsByPrefix(tree, prefix).filter((id) => rowIds.has(id));
}

function launcherRowIds(popup, spacesList) {
  return exactRowIds(popup, "team-spaces-launcher-row-", spacesList);
}

function setLauncherQuery(env, view, query) {
  const search = view.spacesLauncherSearch;
  assert.ok(search?.input, "sidebar retains view.spacesLauncherSearch.input");
  search.input.set_value(query);
  search.input._emit("change", {}, env.createCx());
}

function launcherRow(popup, safeId) {
  return findAll(popup, (n) => typeof n?._id === "string" && n._id.startsWith("team-spaces-launcher") && n._id.includes(safeId))[0] || null;
}

async function openLauncher(env, view, state) {
  let tree = renderSidebarTree(env, view, state);
  const trigger = findById(tree, "team-btn-spaces-launcher");
  assert.ok(trigger?._handlers?.click, "expected clickable #team-btn-spaces-launcher");
  trigger._handlers.click({}, env.createCx());
  await env.flushSpawns();
  tree = renderSidebarTree(env, view, state);
  await env.flushSpawns();
  tree = renderSidebarTree(env, view, state);
  return tree;
}

test("5a. Sidebar actions row renders #team-btn-spaces-launcher beside Add agent, enabled with team-hub offline, closed popup renders no menu nodes", () => {
  const env = resetSpacesEnv();
  const state = makeBaseState({ hubOnline: false, offlineReason: "team-hub is offline" });
  const view = createView("sidebar", {}, state);
  const tree = renderSidebarTree(env, view, state);

  const actions = findById(tree, "team-sidebar-actions");
  assert.ok(actions, "expected #team-sidebar-actions");
  const order = collectIdsByPrefix(actions, "team-btn-");
  const addIdx = order.indexOf("team-btn-add-agent");
  const launcherIdx = order.indexOf("team-btn-spaces-launcher");
  assert.ok(addIdx >= 0 && launcherIdx > addIdx, `launcher trigger must follow Add agent, got ${JSON.stringify(order)}`);

  const trigger = findById(tree, "team-btn-spaces-launcher");
  assert.equal(typeof trigger._handlers.click, "function", "launcher stays enabled while team-hub is offline");
  const tip = (trigger._calls || []).filter(([m]) => m === "tooltip").at(-1)?.[1]?.[0] || "";
  assert.ok(tip.length > 10, "launcher trigger needs a descriptive tooltip");

  const popup = findById(tree, "team-spaces-launcher-popup");
  if (popup) {
    const menuNodes = collectIdsByPrefix(popup, "team-spaces-launcher-").filter((id) => id !== "team-spaces-launcher-popup");
    assert.deepEqual(menuNodes, [], "closed popup renders 0 menu nodes");
    assert.doesNotMatch(textOf(popup), /Shell Only|Remote API/);
  }
});

test("5b. Opening the launcher lists all open spaces with an explicit-height scroll and queries knownAgents only for the local machine", async () => {
  const env = resetSpacesEnv();
  const state = makeBaseState();
  const view = createView("sidebar", {}, state);
  const tree = await openLauncher(env, view, state);

  const popup = findById(tree, "team-spaces-launcher-popup");
  assert.ok(popup, "expected #team-spaces-launcher-popup when open");
  const popupText = textOf(popup);
  for (const name of ["Alpha Repo", "Worker Space", "Shell Only", "Remote API", "Empty Tab"]) {
    assert.ok(popupText.includes(name), `launcher must list open space "${name}" (including shell-only spaces)`);
  }
  assert.ok(hasScrollWithExplicitHeight(popup), "popup scroll container needs an explicit pixel .h()");

  assert.ok(env.knownAgentsCalls.length >= 1, "opening the launcher queries knownAgents");
  for (const call of env.knownAgentsCalls) {
    assert.ok(!call.on || call.on === "local", `no remote fan-out on open, got on=${call.on}`);
  }
});

test("5c. Launcher rows: name resumes (never spawns), + Shell and + [LastHarness] run tab.new, ... opens space-menu (no nested tray)", async () => {
  const env = resetSpacesEnv();
  const placeLaunch = await loadPlaceLaunch();
  placeLaunch.rememberLastHarness("local", CLAUDE);
  const state = makeBaseState();
  const view = createView("sidebar", {}, state);
  let tree = await openLauncher(env, view, state);
  let popup = findById(tree, "team-spaces-launcher-popup");

  const alphaRow = launcherRow(popup, "sp-alpha");
  assert.ok(alphaRow, "expected a launcher row for sp-alpha");
  const nameBtn = deepestClickable(alphaRow, /Alpha Repo/);
  assert.ok(nameBtn, "space name is clickable");
  env.runCalls.length = 0;
  nameBtn._handlers.click({}, env.createCx());
  assert.ok(runCallsOf(env, "agent.focus").some((c) => c.args.terminal === "t-lead"), "name click resumes the active tab");
  assert.equal(runCallsOf(env, "tab.new").length, 0, "name click never spawns");
  assert.equal(runCallsOf(env, "space.new").length, 0);

  tree = await openLauncher(env, view, state);
  popup = findById(tree, "team-spaces-launcher-popup");
  const shellBtn = deepestClickable(launcherRow(popup, "sp-alpha"), /^\+\s*Shell$/);
  assert.ok(shellBtn, "expected + Shell");
  env.runCalls.length = 0;
  shellBtn._handlers.click({}, env.createCx());
  assert.deepEqual(runCallsOf(env, "tab.new").map((c) => c.args), [{ space: "sp-alpha", folder: "/work/alpha", focus: false }]);

  tree = await openLauncher(env, view, state);
  popup = findById(tree, "team-spaces-launcher-popup");
  const harnessBtn = deepestClickable(launcherRow(popup, "sp-worker"), /^\+\s*Claude$/);
  assert.ok(harnessBtn, "expected + Claude (last harness) on the local worker space");
  env.runCalls.length = 0;
  harnessBtn._handlers.click({}, env.createCx());
  assert.deepEqual(runCallsOf(env, "tab.new").map((c) => c.args), [
    { space: "sp-worker", folder: "/work/worker", argv: ["claude"], focus: false },
  ]);

  tree = await openLauncher(env, view, state);
  popup = findById(tree, "team-spaces-launcher-popup");
  const moreBtn = deepestClickable(launcherRow(popup, "sp-alpha"), /^\.\.\.$/);
  assert.ok(moreBtn, "expected ... overflow button");
  const before = env.openOverlayCalls.length;
  moreBtn._handlers.click({}, env.createCx());
  assert.equal(env.openOverlayCalls.length, before + 1);
  assert.equal(env.openOverlayCalls.at(-1).props.overlayKind, "space-menu");
  const after = renderSidebarTree(env, view, state);
  assert.doesNotMatch(textOf(after), /Spawn Flock agent/, "no nested inline tray inside the popup");
  await drivePolls(env);
});

function mountSpaceMenu(env, overlayProps, state) {
  env.props = { ...overlayProps, role: "overlay", overlay: "ov-space-menu" };
  const ovView = createView("overlay", env.props, state);
  overlayRegistryMod.mountOverlay(ovView, env.props, env.createCx(), lifecycleMod.makeSleepFn);
  const render = () => renderWithGuard(env, () => overlayRegistryMod.renderOverlay(ovView, env.createCx(), env.theme, state));
  return { ovView, render };
}

async function renderSpaceMenu(env, overlayProps, state) {
  env.props = { ...overlayProps, role: "overlay", overlay: "ov-space-menu" };
  const ovView = createView("overlay", env.props, state);
  const render = () => renderWithGuard(env, () => overlayRegistryMod.renderOverlay(ovView, env.createCx(), env.theme, state));
  render();
  await env.flushSpawns();
  return { ovView, tree: render(), render };
}

test("5d. space-menu overlay renders Resume, Quick tab (unmanaged) with installed agents, and Managed Flock actions", async () => {
  const env = resetSpacesEnv();
  const state = makeBaseState();
  const view = createView("sidebar", {}, state);
  const tree = await openLauncher(env, view, state);
  deepestClickable(launcherRow(findById(tree, "team-spaces-launcher-popup"), "sp-alpha"), /^\.\.\.$/)._handlers.click({}, env.createCx());
  const ovProps = env.openOverlayCalls.at(-1).props;
  assert.equal(ovProps.overlayKind, "space-menu");

  const { tree: menu } = await renderSpaceMenu(env, ovProps, state);
  const menuText = textOf(menu);
  assert.doesNotMatch(menuText, /Unknown overlay|Overlay not initialized/);
  assert.match(menuText, /Alpha Repo/);
  assert.match(menuText, /Quick tab \(unmanaged\)/);
  assert.match(menuText, /Managed Flock/);
  for (const re of [/^Resume active tab$/, /^Open shell here$/, /Claude/, /^Spawn Flock agent\.\.\.$/, /^Load team here\.\.\.$/, /^Create temp agent\.\.\.$/]) {
    assert.ok(deepestClickable(menu, re), `expected enabled space-menu item ${re}`);
  }
  assert.equal(deepestClickable(menu, /Codex/), null, "uninstalled agents are not offered");

  env.runCalls.length = 0;
  deepestClickable(menu, /^Open shell here$/)._handlers.click({}, env.createCx());
  assert.deepEqual(runCallsOf(env, "tab.new").map((c) => c.args), [{ space: "sp-alpha", folder: "/work/alpha", focus: false }]);

  const { tree: menu2 } = await renderSpaceMenu(env, ovProps, state);
  const before = env.openOverlayCalls.length;
  deepestClickable(menu2, /^Spawn Flock agent\.\.\.$/)._handlers.click({}, env.createCx());
  await env.flushSpawns();
  const spawnCall = env.openOverlayCalls.slice(before).find((c) => c?.props?.overlayKind === "spawn-agent");
  assert.ok(spawnCall, "Spawn Flock agent... opens the spawn-agent overlay");
  assert.equal(spawnCall.props.repo, "/work/alpha");
  assert.equal(spawnCall.props.machine, "local");
  assert.equal(boundSpaceId(spawnCall.props.boundSpace), "sp-alpha");
  await drivePolls(env);
});

test("5e. space-menu disables Quick tab when the space is not ready and Managed Flock when team-hub is offline or not ready", async () => {
  const env = resetSpacesEnv({ remoteLayout: "loading" });
  const state = makeBaseState({ hubOnline: false, offlineReason: "team-hub is offline" });
  const view = createView("sidebar", {}, state);

  let tree = await openLauncher(env, view, state);
  deepestClickable(launcherRow(findById(tree, "team-spaces-launcher-popup"), "sp-alpha"), /^\.\.\.$/)._handlers.click({}, env.createCx());
  const localProps = env.openOverlayCalls.at(-1).props;
  const { tree: localMenu } = await renderSpaceMenu(env, localProps, state);
  assert.match(textOf(localMenu), /Spawn Flock agent\.\.\./);
  assert.ok(deepestClickable(localMenu, /^Open shell here$/), "Quick tab stays enabled with team-hub offline");
  for (const re of [/^Spawn Flock agent\.\.\.$/, /^Load team here\.\.\.$/, /^Create temp agent\.\.\.$/]) {
    assert.equal(deepestClickable(localMenu, re), null, `${re} disabled while team-hub is offline`);
  }

  state.hubOnline = true;
  tree = await openLauncher(env, view, state);
  const remoteMore = deepestClickable(launcherRow(findById(tree, "team-spaces-launcher-popup"), "dev-box-01-sp-r1"), /^\.\.\.$/);
  assert.ok(remoteMore, "unready remote spaces are still listed with an overflow menu");
  remoteMore._handlers.click({}, env.createCx());
  const remoteProps = env.openOverlayCalls.at(-1).props;
  const { tree: remoteMenu } = await renderSpaceMenu(env, remoteProps, state);
  assert.match(textOf(remoteMenu), /Open shell here/);
  assert.equal(deepestClickable(remoteMenu, /^Open shell here$/), null, "Quick tab disabled when !ready");
  for (const re of [/^Spawn Flock agent\.\.\.$/, /^Load team here\.\.\.$/, /^Create temp agent\.\.\.$/]) {
    assert.equal(deepestClickable(remoteMenu, re), null, `${re} disabled when !ready`);
  }
});

test("5f. Palette command team.spaces-launcher is registered and handleSidebarCommand opens the launcher popup", async () => {
  const modJson = JSON.parse(fs.readFileSync(path.join(MOD_ROOT, "mod.json"), "utf8"));
  const entry = (modJson.palette || []).find((p) => p.command === "team.spaces-launcher");
  assert.ok(entry, "mod.json must include the team.spaces-launcher palette command");
  assert.equal(entry.group, "Team");
  assert.match(String(entry.title || ""), /^Team: /);

  for (const cmd of ["team.spaces-launcher", "spaces-launcher"]) {
    const env = resetSpacesEnv();
    const state = makeBaseState();
    const view = createView("sidebar", {}, state);
    const cx = env.createCx();
    lifecycleMod.handleSidebarCommand(cmd, view, cx);
    await env.flushSpawns();
    const tree = renderSidebarTree(env, view, state);
    const popup = findById(tree, "team-spaces-launcher-popup");
    assert.ok(popup && textOf(popup).includes("Shell Only"), `${cmd} opens the Spaces launcher popup`);
  }
});

test("5g. Launcher search filters rows by space name, folder, branch, and machine", async () => {
  const env = resetSpacesEnv();
  env.spaces = env.spaces.map((sp) => (sp.id === "sp-alpha" ? { ...sp, branch: "feature/zeta-search" } : sp));
  const state = makeBaseState();
  const view = createView("sidebar", {}, state);
  await openLauncher(env, view, state);

  for (const [field, query, expected] of [
    ["name", "Remote API", ["dev-box-01-sp-r1"]],
    ["folder", "/work/empty", ["sp-empty"]],
    ["branch", "zeta-search", ["sp-alpha"]],
    ["machine", "dev-box-01", ["dev-box-01-sp-r1"]],
  ]) {
    setLauncherQuery(env, view, query);
    const popup = findById(renderSidebarTree(env, view, state), "team-spaces-launcher-popup");
    assert.ok(popup, `popup stays open while searching by ${field}`);
    assert.deepEqual(
      launcherRowIds(popup, env.spaces).sort(),
      expected.map((safeId) => `team-spaces-launcher-row-${safeId}`),
      `${field} query ${JSON.stringify(query)} filters launcher rows`,
    );
  }

  setLauncherQuery(env, view, "");
  const cleared = findById(renderSidebarTree(env, view, state), "team-spaces-launcher-popup");
  assert.equal(launcherRowIds(cleared, env.spaces).length, env.spaces.length, "clearing the search lists every open space");
});

test("5h. Launcher caps visible rows at 20 with a 'Type to filter N more spaces...' footer", async () => {
  const env = resetSpacesEnv({ extraShellSpaces: 30 });
  const state = makeBaseState();
  const view = createView("sidebar", {}, state);
  const tree = await openLauncher(env, view, state);
  assert.equal(env.spaces.length, 35, "fixture: 5 base spaces + 30 shell-only spaces");

  const popup = findById(tree, "team-spaces-launcher-popup");
  assert.ok(popup, "expected #team-spaces-launcher-popup");
  assert.equal(launcherRowIds(popup, env.spaces).length, 20, "popup renders at most 20 rows");
  assert.match(textOf(popup), /Type to filter 15 more spaces(\.\.\.|\u2026)/);
  assert.ok(hasScrollWithExplicitHeight(popup), "capped list keeps an explicit-height scroll container");

  setLauncherQuery(env, view, "Extra 2");
  const filtered = findById(renderSidebarTree(env, view, state), "team-spaces-launcher-popup");
  assert.equal(launcherRowIds(filtered, env.spaces).length, 10, "Extra 20..Extra 29 match the query");
  assert.doesNotMatch(textOf(filtered), /Type to filter/, "no overflow footer once matches fit in 20 rows");
});

test("5i. + [LastHarness] opens space-menu instead of spawning when the harness is not cached or not installed", async () => {
  for (const [label, harness, envOverrides] of [
    ["not cached (knownAgents unavailable)", CLAUDE, { omitKnownAgents: true }],
    ["not installed", CODEX, {}],
  ]) {
    const env = resetSpacesEnv({}, envOverrides);
    const placeLaunch = await loadPlaceLaunch();
    placeLaunch.rememberLastHarness("local", harness);
    const state = makeBaseState();
    const view = createView("sidebar", {}, state);
    const tree = await openLauncher(env, view, state);
    const popup = findById(tree, "team-spaces-launcher-popup");

    const harnessRe = new RegExp(`^\\+\\s*${harness.name}$`);
    const harnessBtn = deepestClickable(launcherRow(popup, "sp-worker"), harnessRe);
    assert.ok(harnessBtn, `${label}: remembered + ${harness.name} is still offered`);
    env.runCalls.length = 0;
    const before = env.openOverlayCalls.length;
    harnessBtn._handlers.click({}, env.createCx());
    await env.flushSpawns();
    assert.equal(runCallsOf(env, "tab.new").length, 0, `${label}: never spawns without a fresh argv`);
    assert.equal(env.openOverlayCalls.length, before + 1, `${label}: falls back to one overlay`);
    const menuProps = env.openOverlayCalls.at(-1).props;
    assert.equal(menuProps.overlayKind, "space-menu", `${label}: falls back to space-menu`);
    assert.match(JSON.stringify(menuProps), /sp-worker/, `${label}: space-menu targets the clicked space`);
  }
});

test("5j. space-menu disables Resume active tab when the space has no live active terminal", async () => {
  const env = resetSpacesEnv();
  const state = makeBaseState();
  const view = createView("sidebar", {}, state);
  const tree = await openLauncher(env, view, state);
  deepestClickable(launcherRow(findById(tree, "team-spaces-launcher-popup"), "sp-empty"), /^\.\.\.$/)._handlers.click({}, env.createCx());
  const props = env.openOverlayCalls.at(-1).props;
  assert.equal(props.overlayKind, "space-menu");

  const { tree: menu } = await renderSpaceMenu(env, props, state);
  assert.match(textOf(menu), /Resume active tab/, "Resume stays visible");
  assert.equal(deepestClickable(menu, /^Resume active tab$/), null, "Resume is disabled without an active terminal");
  assert.ok(deepestClickable(menu, /^Open shell here$/), "Quick tab shell stays enabled");
});

test("5k. space-menu onMount fetches knownAgents for a remote space on demand and shows 'Checking agents...' with Shell enabled", async () => {
  const env = resetSpacesEnv();
  const remoteReply = deferred();
  env.knownAgentsImpl = (opts) => (opts?.on === "dev-box-01" ? remoteReply.promise : [CLAUDE, CODEX, ZSH]);
  const state = makeBaseState();
  const view = createView("sidebar", {}, state);
  const tree = await openLauncher(env, view, state);
  assert.equal(env.knownAgentsCalls.filter((c) => c.on === "dev-box-01").length, 0, "opening the launcher never fans out to remotes");

  deepestClickable(launcherRow(findById(tree, "team-spaces-launcher-popup"), "dev-box-01-sp-r1"), /^\.\.\.$/)._handlers.click({}, env.createCx());
  const props = env.openOverlayCalls.at(-1).props;
  assert.equal(props.overlayKind, "space-menu");
  const menu = mountSpaceMenu(env, props, state);
  await tick();
  await tick();
  assert.ok(env.knownAgentsCalls.some((c) => c.on === "dev-box-01"), "space-menu onMount queries knownAgents for the remote machine");

  let menuTree = menu.render();
  assert.match(textOf(menuTree), /Checking agents(\.\.\.|\u2026)/);
  assert.ok(deepestClickable(menuTree, /^Open shell here$/), "Shell stays enabled while agents load");

  remoteReply.resolve([{ ...CODEX, installed: true }, ZSH]);
  await env.flushSpawns();
  await tick();
  menuTree = menu.render();
  assert.doesNotMatch(textOf(menuTree), /Checking agents/);
  assert.ok(deepestClickable(menuTree, /Codex/), "remote installed agents appear once discovery resolves");
});

test("5l. space-menu shows 'Agent discovery unavailable' on older herdr-app while Open shell here stays enabled", async () => {
  const env = resetSpacesEnv({}, { omitKnownAgents: true });
  const state = makeBaseState();
  const view = createView("sidebar", {}, state);
  const tree = await openLauncher(env, view, state);
  deepestClickable(launcherRow(findById(tree, "team-spaces-launcher-popup"), "sp-alpha"), /^\.\.\.$/)._handlers.click({}, env.createCx());
  const props = env.openOverlayCalls.at(-1).props;
  const menu = mountSpaceMenu(env, props, state);
  await env.flushSpawns();
  const menuTree = menu.render();

  assert.match(textOf(menuTree), /Agent discovery unavailable/);
  assert.ok(deepestClickable(menuTree, /^Open shell here$/), "Shell stays enabled without agent discovery");
  assert.equal(deepestClickable(menuTree, /Claude/), null, "no agent items without discovery");
  assert.equal(env.knownAgentsCalls.length, 0);
});

// ---------------------------------------------------------------------------
// 6. Space header right-click + Other open spaces footer
// ---------------------------------------------------------------------------

function otherRows(tree) {
  return collectIdsByPrefix(tree, "team-other-space-row-");
}

function otherRowIds(tree, spacesList) {
  return exactRowIds(tree, "team-other-space-row-", spacesList);
}

test("6a. By space header right-click opens space-menu for real spaces and is a no-op for No space", () => {
  const env = resetSpacesEnv();
  env.agents = [...env.agents, { address: "t-headless", status: "idle" }];
  env.terminals = [
    ...env.terminals,
    {
      address: "t-headless", name: "headless", state: "live", status: "idle",
      program: { key: "pi", name: "Pi", shell: false, agent: true }, labels: { "team.title": "Headless" },
    },
  ];
  env.sharedMap.set(SHARED_KEYS.SIDEBAR_GROUP_BY_SPACE, true);
  const state = makeBaseState();
  const view = createView("sidebar", {}, state);
  const tree = renderSidebarTree(env, view, state);

  const alphaHdr = findById(tree, "team-space-group-sp-alpha");
  assert.ok(alphaHdr, "expected sp-alpha space header");
  const rightClick = alphaHdr._handlers["mouse_down:right"];
  assert.equal(typeof rightClick, "function", "space header handles right-click");
  rightClick({}, env.createCx());
  assert.equal(env.openOverlayCalls.at(-1)?.props?.overlayKind, "space-menu");

  const noneHdr = findById(tree, "team-space-group-__no_space__");
  assert.ok(noneHdr, "expected No space header");
  const before = env.openOverlayCalls.length;
  noneHdr._handlers["mouse_down:right"]?.({}, env.createCx());
  assert.equal(env.openOverlayCalls.length, before, "No space right-click is a clean no-op");
});

test("6b. Other open spaces (N) counts agent-free spaces from UNFILTERED cards and is collapsed by default", () => {
  const env = resetSpacesEnv();
  env.sharedMap.set(SHARED_KEYS.SIDEBAR_GROUP_BY_SPACE, true);
  env.sharedMap.set(SHARED_KEYS.SIDEBAR_SCOPE_FILTER, "leads");
  const state = makeBaseState();
  const view = createView("sidebar", {}, state);
  const tree = renderSidebarTree(env, view, state);

  const toggle = findById(tree, "team-other-open-spaces-toggle");
  assert.ok(toggle, "expected #team-other-open-spaces-toggle");
  assert.match(textOf(toggle), /Other open spaces \(3\)/, "Shell Only, Remote API, Empty Tab (worker space excluded despite Leads filter)");
  assert.deepEqual(otherRows(tree), [], "collapsed by default");
  assert.notEqual(env.sharedMap.get(OTHER_SPACES_KEY), true);
});

test("6c. Expanding Other open spaces renders rows; left-click resumes, right-click and + open space-menu", () => {
  const env = resetSpacesEnv();
  env.sharedMap.set(SHARED_KEYS.SIDEBAR_GROUP_BY_SPACE, true);
  const state = makeBaseState();
  const view = createView("sidebar", {}, state);
  let tree = renderSidebarTree(env, view, state);
  const cx = env.createCx();
  findById(tree, "team-other-open-spaces-toggle")._handlers.click({}, cx);
  assert.equal(env.sharedMap.get(OTHER_SPACES_KEY), true, "toggle persists via SHARED_KEYS.OTHER_SPACES_EXPANDED");

  tree = renderSidebarTree(env, view, state);
  assert.deepEqual(
    otherRowIds(tree, env.spaces).sort(),
    ["team-other-space-row-dev-box-01-sp-r1", "team-other-space-row-sp-empty", "team-other-space-row-sp-shells"],
  );
  assert.equal(findById(tree, "team-other-space-row-sp-worker"), null, "spaces with live agents are not listed");

  const shellsRow = findById(tree, "team-other-space-row-sp-shells");
  env.runCalls.length = 0;
  shellsRow._handlers.click({}, env.createCx());
  assert.ok(runCallsOf(env, "agent.focus").some((c) => c.args.terminal === "t-shell"), "left-click resumes the active tab");
  assert.equal(runCallsOf(env, "tab.new").length, 0);

  const before = env.openOverlayCalls.length;
  shellsRow._handlers["mouse_down:right"]({}, env.createCx());
  assert.equal(env.openOverlayCalls.at(-1)?.props?.overlayKind, "space-menu");
  const plusBtn = deepestClickable(shellsRow, /^\+$/);
  assert.ok(plusBtn, "expected + button on the row");
  plusBtn._handlers.click({}, env.createCx());
  assert.equal(env.openOverlayCalls.length, before + 2);
  assert.equal(env.openOverlayCalls.at(-1)?.props?.overlayKind, "space-menu");
});

test("6d. Other open spaces pages a non-cumulative window of max 15 rows with Prev/Next and reveals search matches while collapsed", () => {
  const env = resetSpacesEnv({ extraShellSpaces: 34 });
  env.sharedMap.set(SHARED_KEYS.SIDEBAR_GROUP_BY_SPACE, true);
  const state = makeBaseState();
  const view = createView("sidebar", {}, state);

  let tree = renderSidebarTree(env, view, state);
  assert.match(textOf(findById(tree, "team-other-open-spaces-toggle")), /\(37\)/);

  view.agentSearchText = "Remote API";
  tree = renderSidebarTree(env, view, state);
  assert.ok(findById(tree, "team-other-space-row-dev-box-01-sp-r1"), "search match is revealed while collapsed");
  view.agentSearchText = "";

  env.sharedMap.set(OTHER_SPACES_KEY, true);
  tree = renderSidebarTree(env, view, state);
  const page1 = otherRowIds(tree, env.spaces);
  assert.equal(page1.length, 15, "first window shows 15 rows");

  const next = deepestClickable(tree, /^Next/i);
  assert.ok(next, "expected a Next paging control");
  next._handlers.click({}, env.createCx());
  tree = renderSidebarTree(env, view, state);
  const page2 = otherRowIds(tree, env.spaces);
  assert.ok(page2.length > 0 && page2.length <= 15, "window never grows past 15 rows");
  assert.equal(page2.filter((id) => page1.includes(id)).length, 0, "paging is non-cumulative");

  const prev = deepestClickable(tree, /^Prev/i);
  assert.ok(prev, "expected a Prev paging control");
  prev._handlers.click({}, env.createCx());
  tree = renderSidebarTree(env, view, state);
  assert.deepEqual(otherRowIds(tree, env.spaces), page1);
});

test("6e. Expanded sidebar with 30+ shell-only spaces keeps toggle order, agent-only setAgentOrder, <= 1 FFI call per source, and bounded node deltas", async () => {
  const env = resetSpacesEnv({ extraShellSpaces: 34 });
  const spacesList = env.spaces;
  const state = makeBaseState();
  const view = createView("sidebar", {}, state);
  const counts = spyFfi(env);

  const assertBudget = (label, fn) => {
    for (const k of Object.keys(counts)) counts[k] = 0;
    view.client._fleetIndexesCache = null;
    const out = fn();
    for (const prop of ["terminals", "agents", "spaces", "panes", "machines", "focused"]) {
      assert.ok((counts[prop] || 0) <= 1, `${label}: expected <= 1 ${prop}() call, got ${counts[prop]}`);
    }
    return out;
  };

  env.sharedMap.set(SHARED_KEYS.SIDEBAR_GROUP_BY_SPACE, false);
  const flatTree = assertBudget("sidebar(flat)", () => renderSidebarTree(env, view, state));

  env.sharedMap.set(SHARED_KEYS.SIDEBAR_GROUP_BY_SPACE, true);
  env.sharedMap.set(OTHER_SPACES_KEY, false);
  const collapsedTree = assertBudget("sidebar(collapsed)", () => renderSidebarTree(env, view, state));
  assert.ok(findById(collapsedTree, "team-other-open-spaces-toggle"), "collapsed footer renders its toggle");
  assert.deepEqual(otherRowIds(collapsedTree, spacesList), [], "collapsed footer renders no rows");

  env.sharedMap.set(OTHER_SPACES_KEY, true);
  const tree = assertBudget("sidebar(expanded)", () => renderSidebarTree(env, view, state));
  assert.ok(findById(tree, "team-other-open-spaces-toggle"), "footer renders");
  assert.equal(otherRowIds(tree, spacesList).length, 15, "expanded footer renders a 15-row window of 37 spaces");

  const flatNodes = countNodes(flatTree);
  const collapsedNodes = countNodes(collapsedTree);
  const expandedNodes = countNodes(tree);
  assert.ok(
    collapsedNodes - flatNodes <= 40,
    `collapsed By space + footer must stay within 40 nodes of flat: flat=${flatNodes} collapsed=${collapsedNodes}`,
  );
  assert.ok(
    expandedNodes - collapsedNodes > 0 && expandedNodes - collapsedNodes <= 130,
    `15-row window must add 1..130 nodes: collapsed=${collapsedNodes} expanded=${expandedNodes}`,
  );
  assert.ok(expandedNodes <= 700, `sidebar GPUI node count exceeded budget: ${expandedNodes}`);

  const hdrChildren = findById(tree, "team-agents-section-header")._children;
  const toggleIdx = hdrChildren.findIndex((c) => c?._id === "team-group-by-space-toggle");
  const attnIdx = hdrChildren.findIndex((c) => c?._id === "team-sort-attention-toggle");
  assert.ok(toggleIdx >= 0 && attnIdx === toggleIdx + 1, "By space toggle stays immediately before Attention first");
  assert.deepEqual([...env.agentOrder].sort(), ["t-lead", "t-worker"], "setAgentOrder stays agent-only");

  findById(tree, "team-btn-spaces-launcher")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  const openTree = assertBudget("sidebar(launcher open)", () => renderSidebarTree(env, view, state));
  assert.ok(findById(openTree, "team-spaces-launcher-popup"));
});

// Same live-fleet shape as test_mod_render_perf_indexes.mjs Test 16 (85 live of 98 agent
// terminals across 32 `dev-box` spaces, 59 shells, 250 beads, 180 runs, 120 messages and
// handoffs) plus `shellOnlySpaces` extra spaces that hold only a live shell tab.
function liveFleetWithShellOnlySpaces({ shellOnlySpaces = 30 } = {}) {
  const nowIso = new Date().toISOString();
  const spaces = [];
  const terminals = [];
  const agents = [];
  const panes = [];
  const beads = [];
  const assignments = [];
  const runs = [];
  const messages = [];
  const handoffs = [];

  for (let s = 0; s < 32; s += 1) {
    const tabs = [];
    for (let tb = 0; tb < (s < 20 ? 2 : 1); tb += 1) {
      tabs.push({ id: `dev-box/tb${s}_${tb}`, index: tb, name: `tab-${s}-${tb}`, named: tb === 0 });
    }
    spaces.push({ id: `dev-box/sp${s}`, name: `space-${s}`, named: true, machine: "dev-box", tabs });
  }
  for (let i = 0; i < 98; i += 1) {
    const addr = i < 2 ? `t${i}` : `dev-box/t${i}`;
    const spIdx = i % 32;
    const tabId = spaces[spIdx].tabs[0].id;
    const isLead = i % 15 === 0;
    terminals.push({
      address: addr,
      state: i < 85 ? "live" : "finished",
      status: i % 5 === 0 ? "working" : "idle",
      name: `agent-${i}`,
      cwd: `/home/user/work/repo-${i % 8}`,
      turn: i % 20,
      started_at: nowIso,
      space: spaces[spIdx].id,
      tab: tabId,
      program: { key: "pi", name: "pi", agent: true, shell: false },
      labels: {
        "team.agent": isLead ? "orchestrator" : "coder",
        "team.project": `proj-${i % 4}`,
        ...(isLead ? { "team.lead": "1" } : { "team.parent": `dev-box/t${Math.floor(i / 15) * 15}`, "team.bead": `proj-${i}` }),
      },
    });
    if (i < 85) {
      agents.push({ address: addr, status: i % 5 === 0 ? "working" : "idle", focused: i === 1, space: spaces[spIdx].id, tab: tabId });
    }
    if (i < 52) panes.push({ pane: `p${i}`, tab: tabId, terminal: addr });
  }
  for (let i = 0; i < 59; i += 1) {
    terminals.push({
      address: i < 3 ? `sh${i}` : `dev-box/sh${i}`,
      state: i < 47 ? "live" : "finished",
      status: "idle",
      name: `shell-${i}`,
      cwd: `/home/user/work/repo-${i % 8}`,
      space: spaces[i % 32].id,
      program: { key: "bash", name: "bash", agent: false, shell: true },
      labels: i % 3 === 0 ? { "team.shell": "1", "team.parent": `dev-box/t${(i % 20) + 1}` } : {},
    });
  }
  for (let n = 0; n < shellOnlySpaces; n += 1) {
    const spaceId = `dev-box/shsp${n}`;
    const tabId = `dev-box/shtb${n}`;
    const addr = `dev-box/shx${n}`;
    spaces.push({
      id: spaceId, name: `scratch-space-${n}`, named: true, folder: `/home/user/scratch/s${n}`, machine: "dev-box",
      tabs: [{ id: tabId, index: 0, name: "bash", named: false, active: true }],
    });
    panes.push({ pane: `dev-box/shp${n}`, tab: tabId, terminal: addr });
    terminals.push({
      address: addr, state: "live", status: "idle", name: `scratch-${n}`, cwd: `/home/user/scratch/s${n}`, space: spaceId,
      program: { key: "bash", name: "bash", agent: false, shell: true }, labels: {},
    });
  }
  for (let i = 0; i < 250; i += 1) {
    const bid = `proj-${i}`;
    let status = "closed";
    let col = "Done";
    const labels = [`project:proj-${i % 4}`];
    if (i < 16) { status = "open"; col = "Awaiting merge"; labels.push("stage:review"); }
    else if (i < 19) { status = "in_progress"; col = "In Progress"; }
    else if (i < 35) { status = "open"; col = "Needs You"; labels.push("stage:needs-human"); }
    beads.push({ id: bid, title: `Bead ${i}`, status, priority: i % 4, labels, updated_at: nowIso });
    assignments.push({ bead_id: bid, owner: "coder", column: col, terminal: `core:core-remote/t${i % 98}`, terminal_live: i >= 16 && i < 19, run_id: `run-${i % 180}` });
  }
  for (let i = 0; i < 180; i += 1) {
    const status = i < 16 ? "completed" : (i < 19 ? "running" : (i < 130 ? "exited_unreported" : "running"));
    runs.push({
      id: `run-${i}`, bead_id: i < 22 ? `proj-${i}` : "", agent: "coder", project: `proj-${i % 4}`,
      machine: "core:core-remote", terminal: `core:core-remote/t${i % 98}`, lead_addr: "core:core-remote/t0", status,
      branch: i < 16 ? `bead/proj-${i}` : "", worktree: i < 16 ? `/work/wt-${i}` : "",
      started_at: nowIso, ended_at: status === "running" ? null : nowIso,
    });
  }
  for (let i = 0; i < 120; i += 1) {
    messages.push({
      id: `m-${i}`, from_addr: "core:core-remote/t0", to_addr: `core:core-remote/t${(i % 80) + 1}`,
      bead_id: `proj-${i % 80}`, run_id: `run-${i % 80}`, body: `Status update ${i}: completed tests and verified output.`,
      kind: i % 2 === 0 ? "report" : "dispatch", status: i === 0 ? "queued" : (i < 4 ? "failed" : "delivered"),
      last_error: i > 0 && i < 4 ? "delivery timeout" : "", created_at: nowIso,
    });
    handoffs.push({ id: `h-${i}`, bead_id: `proj-${i % 80}`, run_id: `run-${i % 80}`, agent: "coder", outcome: "review", summary: `Summary ${i}`, created_at: nowIso });
  }
  return { spaces, terminals, agents, panes, beads, assignments, runs, messages, handoffs };
}

test("6f. 85-agent / 32-space fleet + 30 shell-only spaces keeps the sidebar <= 700 nodes collapsed and expanded, <= 1 FFI call per source, and 0 closed-launcher nodes", () => {
  const fx = liveFleetWithShellOnlySpaces({ shellOnlySpaces: 30 });
  const env = resetHerdrTestEnv({
    validateElementMethods: "auto",
    machines: [{ name: null, layout: "ready" }, { name: "dev-box", layout: "ready" }],
    spaces: fx.spaces,
    panes: fx.panes,
    terminals: fx.terminals,
    agents: fx.agents,
  });
  env.focused = { agent: "dev-box/t1", terminal: "dev-box/t1" };
  env.sharedMap.set(SHARED_KEYS.SELECTED_TERMINAL, "dev-box/t1");
  const idCtx = helpersMod.buildIdentityContext(
    { core: { id: "core-local", name: "win-desktop" } },
    { machines: [{ id: "core-remote", name: "dev-box", state: "connected" }] },
  );
  const state = makeBaseState({
    identityContext: idCtx,
    identityStatus: "ready",
    beads: fx.beads,
    readyIds: new Set(),
    runs: fx.runs,
    assignments: fx.assignments,
    messages: fx.messages,
    handoffs: fx.handoffs,
    runEvents: [],
    agentProfiles: [
      { slug: "orchestrator", display_name: "Lead", role: "Orchestrator", harness: "pi" },
      { slug: "coder", display_name: "Coder", role: "Implementer", harness: "pi" },
    ],
    hubFeatures: ["context_rules", "webhooks", "activity", "assignments", "leases", "run_events", "shepherd_copilot", "merge_queue"],
  });
  const client = new clientMod.TeamClient();
  const view = createView("sidebar", {}, state, { clientInstance: client });
  const counts = spyFfi(env);

  const renderBudgeted = (label) => {
    for (const k of Object.keys(counts)) counts[k] = 0;
    client._fleetIndexesCache = null;
    const tree = renderSidebarTree(env, view, state);
    for (const prop of ["terminals", "agents", "spaces", "panes", "machines", "focused"]) {
      assert.ok((counts[prop] || 0) <= 1, `${label}: expected <= 1 ${prop}() FFI call per render, got ${counts[prop]}`);
    }
    return tree;
  };
  const closedLauncherNodes = (tree) =>
    collectIdsByPrefix(tree, "team-spaces-launcher-").filter((id) => id !== "team-spaces-launcher-popup");

  env.sharedMap.set(SHARED_KEYS.SIDEBAR_GROUP_BY_SPACE, true);
  env.sharedMap.set(OTHER_SPACES_KEY, false);
  const collapsed = renderBudgeted("sidebar(85 agents, collapsed)");
  assert.ok(findById(collapsed, "team-btn-spaces-launcher"), "launcher trigger renders on the live-fleet sidebar");
  assert.deepEqual(closedLauncherNodes(collapsed), [], "closed launcher renders 0 popup nodes");
  const toggle = findById(collapsed, "team-other-open-spaces-toggle");
  assert.ok(toggle, "expected #team-other-open-spaces-toggle on the live-fleet sidebar");
  assert.match(textOf(toggle), /Other open spaces \(30\)/, "only the 30 shell-only spaces are agent-free");
  assert.deepEqual(otherRowIds(collapsed, fx.spaces), [], "collapsed footer renders no rows");
  const collapsedNodes = countNodes(collapsed);
  assert.ok(collapsedNodes <= 700, `collapsed live-fleet sidebar exceeded 700 GPUI nodes: ${collapsedNodes}`);

  env.sharedMap.set(OTHER_SPACES_KEY, true);
  const expanded = renderBudgeted("sidebar(85 agents, expanded)");
  const rows = otherRowIds(expanded, fx.spaces);
  assert.equal(rows.length, 15, "expanded footer renders a 15-row window of 30 shell-only spaces");
  assert.ok(rows.every((id) => id.startsWith("team-other-space-row-dev-box-shsp")), "only shell-only spaces are listed");
  assert.ok(deepestClickable(expanded, /^Next/i), "expected a Next paging control for the remaining 15 spaces");
  assert.deepEqual(closedLauncherNodes(expanded), [], "closed launcher renders 0 popup nodes while expanded");
  const expandedNodes = countNodes(expanded);
  assert.ok(expandedNodes <= 700, `expanded live-fleet sidebar exceeded 700 GPUI nodes: ${expandedNodes}`);
  assert.ok(
    expandedNodes - collapsedNodes > 0 && expandedNodes - collapsedNodes <= 130,
    `15-row window must add 1..130 nodes: collapsed=${collapsedNodes} expanded=${expandedNodes}`,
  );
});
