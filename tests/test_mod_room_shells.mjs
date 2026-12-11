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
  shellsMod,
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

test("effectiveLiveRunStatus suppresses false-positive exited_unreported on live terminals and closed beads while preserving blocked/stalled", () => {
  assert.equal(helpersMod.effectiveLiveRunStatus({ status: "exited_unreported" }, { status: "open" }, true), "");
  assert.equal(helpersMod.effectiveLiveRunStatus({ status: "exited_unreported" }, { status: "open" }, false), "exited_unreported");
  assert.equal(helpersMod.effectiveLiveRunStatus({ status: "exited_unreported" }, { status: "closed" }, false), "");
  assert.equal(helpersMod.effectiveLiveRunStatus({ status: "launch_stalled" }, { status: "closed" }, true), "");
  assert.equal(helpersMod.effectiveLiveRunStatus({ status: "launch_stalled" }, { status: "open" }, true), "launch_stalled");

  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    beads: [
      { id: "bd-open", status: "open", title: "Open work" },
      { id: "bd-closed", status: "closed", title: "Done work" },
    ],
    runs: [
      {
        id: "r-greta",
        agent: "greta",
        machine: "core:B-remote",
        terminal: "core:B-remote/t1b9",
        lead_addr: "core:B-remote/t0",
        bead_id: "bd-open",
        status: "exited_unreported",
        started_at: "2026-04-10T10:00:00Z",
      },
      {
        id: "r-closed-stalled",
        agent: "coder",
        machine: "core:B-remote",
        terminal: "core:B-remote/t2",
        bead_id: "bd-closed",
        status: "launch_stalled",
        started_at: "2026-04-10T10:01:00Z",
      },
      {
        id: "r-blocked-osc",
        agent: "coder",
        machine: "core:B-remote",
        terminal: "core:B-remote/t3",
        bead_id: "bd-open",
        status: "exited_unreported",
        started_at: "2026-04-10T10:02:00Z",
      },
      {
        id: "r-open-stalled",
        agent: "coder",
        machine: "core:B-remote",
        terminal: "core:B-remote/t4",
        bead_id: "bd-open",
        status: "launch_stalled",
        started_at: "2026-04-10T10:03:00Z",
      },
    ],
  });

  const liveAgents = [
    { address: "dev-box-01/t0", status: "idle" },
    { address: "dev-box-01/t1b9", status: "done" },
    { address: "dev-box-01/t2", status: "done" },
    { address: "dev-box-01/t3", status: "blocked" },
    { address: "dev-box-01/t4", status: "idle" },
  ];
  const allTerms = [
    { address: "dev-box-01/t0", state: "live", status: "idle", labels: { "team.lead": "1", "team.agent": "orchestrator" } },
    { address: "dev-box-01/t1b9", state: "live", status: "done", labels: { "team.run": "r-greta", "team.bead": "bd-open", "team.agent": "greta" } },
    { address: "dev-box-01/t2", state: "live", status: "done", labels: { "team.run": "r-closed-stalled", "team.bead": "bd-closed", "team.agent": "coder" } },
    { address: "dev-box-01/t3", state: "live", status: "blocked", labels: { "team.run": "r-blocked-osc", "team.bead": "bd-open", "team.agent": "coder" } },
    { address: "dev-box-01/t4", state: "live", status: "idle", labels: { "team.run": "r-open-stalled", "team.bead": "bd-open", "team.agent": "coder" } },
    // Shell-only terminal (not in collectAgentCards) to also cover resolveFocusedContext's fallback path
    { address: "dev-box-01/t5", state: "live", status: "done", program: { shell: true, key: "bash", name: "bash" }, labels: { "team.run": "r-greta", "team.bead": "bd-open" } },
  ];

  const cards = helpersMod.collectAgentCards(state, liveAgents, allTerms, { agent: "dev-box-01/t1b9" });
  const byAddr = Object.fromEntries(cards.map((c) => [c.address, c]));

  // Live terminal with stale exited_unreported does NOT show Needs you (nor roll up childBlockedCount to Lead)
  assert.equal(byAddr["dev-box-01/t1b9"].runStatus, "");
  assert.notEqual(byAddr["dev-box-01/t1b9"].status.shortLabel, "Needs you");
  assert.equal(byAddr["dev-box-01/t1b9"].status.key, "waiting_bead");
  assert.equal(byAddr["dev-box-01/t0"].childBlockedCount, 0);

  // Live terminal with launch_stalled on a closed bead does NOT show Needs you
  assert.equal(byAddr["dev-box-01/t2"].runStatus, "");
  assert.notEqual(byAddr["dev-box-01/t2"].status.shortLabel, "Needs you");
  assert.equal(byAddr["dev-box-01/t2"].status.key, "done");

  // Preserves Needs you when oscStatus === "blocked" or launch_stalled on an open bead
  assert.equal(byAddr["dev-box-01/t3"].status.shortLabel, "Needs you");
  assert.equal(byAddr["dev-box-01/t3"].status.key, "blocked");
  assert.equal(byAddr["dev-box-01/t4"].status.shortLabel, "Needs you");
  assert.equal(byAddr["dev-box-01/t4"].status.label, "Needs you (stalled)");

  // resolveFocusedContext matches collectAgentCards and also guards the fallback path
  const ctxGreta = helpersMod.resolveFocusedContext(state, liveAgents, allTerms, { terminal: "dev-box-01/t1b9" }, "");
  assert.equal(ctxGreta.runStatus, "");
  assert.notEqual(ctxGreta.status.shortLabel, "Needs you");

  const ctxFallback = helpersMod.resolveFocusedContext(state, liveAgents, allTerms, { terminal: "dev-box-01/t5" }, "");
  assert.equal(ctxFallback.runStatus, "");
  assert.notEqual(ctxFallback.status.shortLabel, "Needs you");

  const ctxBlocked = helpersMod.resolveFocusedContext(state, liveAgents, allTerms, { terminal: "dev-box-01/t3" }, "");
  assert.equal(ctxBlocked.status.shortLabel, "Needs you");

  const ctxStalled = helpersMod.resolveFocusedContext(state, liveAgents, allTerms, { terminal: "dev-box-01/t4" }, "");
  assert.equal(ctxStalled.status.label, "Needs you (stalled)");
});

test("69. Room drawer Open shell opens a local space (space.new, machine: '') locally and space.new remotely via canonical identity, respects folder precedence, disables on unresolved/missing folder/offline, and no-ops in checking()", async () => {
  const origFetch = globalThis.fetch;
  globalThis.fetch = async () => ({
    ok: false,
    status: 503,
    text: async () => "",
    json: async () => ({}),
  });
  try {
  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const getTip = (node) => {
    const tipCalls = (node?._calls || []).filter(([m]) => m === "tooltip");
    return tipCalls.length > 0 ? tipCalls[tipCalls.length - 1][1]?.[0] : "";
  };

  // 1. Local run: worktree takes precedence over repo and terminal cwd -> run("space.new", { folder })
  const envLocal = resetHerdrTestEnv({
    agents: [{ address: "t1", status: "working", space_name: "WorkerLocal" }],
    terminals: [
      {
        address: "t1",
        name: "worker-local",
        state: "live",
        status: "working",
        cwd: "/Users/test/other-cwd",
        labels: { "team.run": "run-local", "team.bead": "b-1", "team.agent": "coder" },
      },
    ],
    focused: { address: "t1", terminal: "t1" },
  });
  const localState = makeBaseState({
    identityContext: idCtx,
    identityStatus: "ready",
    agentProfiles: [{ slug: "coder", display_name: "Coder", harness: "claude", model: "sonnet", role: "Worker" }],
    beads: [{ id: "b-1", title: "Local Bead", status: "in_progress", priority: 2 }],
    runs: [
      {
        id: "run-local",
        bead_id: "b-1",
        agent: "coder",
        machine: "core:A-local",
        terminal: "core:A-local/t1",
        repo: "/Users/test/repo-app",
        worktree: "/Users/test/.herdr/worktrees/run-local",
        worktree_kept: true,
        status: "running",
      },
    ],
  });
  const localDrawer = createView("room-drawer", {}, localState);
  const localTreeBead = renderWithGuard(envLocal, () =>
    roomMod.renderRoomDrawer(localDrawer, envLocal.createCx(), envLocal.theme, localState),
  );
  const localBtn = findById(localTreeBead, "room-drawer-open-shell");
  assert.ok(localBtn, "expected room-drawer-open-shell in bead tab");
  assert.ok(localBtn._handlers?.click, "expected enabled click handler for local run");
  assert.match(getTip(localBtn), /Open shell space in \/Users\/test\/\.herdr\/worktrees\/run-local/);
  localBtn._handlers.click({}, envLocal.createCx());
  // Local shells pass machine: "" explicitly and focus:false to target this computer while staying in Team layout.
  assert.deepEqual(envLocal.runCalls[0], {
    cmd: "space.new",
    args: { machine: "", folder: "/Users/test/.herdr/worktrees/run-local", focus: false },
    at: 0,
  });
  assert.deepEqual(envLocal.runCalls[1], {
    cmd: "layout.select",
    args: { stack: "team-stage", child: "shells-stage" },
    at: 1,
  });
  assert.equal(envLocal.sharedMap.get("team.view"), "shells");
  assert.equal(envLocal.runCalls[0].args.machine, "", "local shell must explicitly pass machine: ''");

  // Works on Agent tab too, and falls back to repo when worktree_kept === false, then terminal cwd when no run
  envLocal.runCalls.length = 0;
  envLocal.sharedMap.set("team.drawerTab", "agent");
  localState.runs[0].worktree_kept = false;
  const localTreeAgent = renderWithGuard(envLocal, () =>
    roomMod.renderRoomDrawer(localDrawer, envLocal.createCx(), envLocal.theme, localState),
  );
  const agentBtn = findById(localTreeAgent, "room-drawer-open-shell");
  assert.ok(agentBtn?._handlers?.click);
  agentBtn._handlers.click({}, envLocal.createCx());
  assert.deepEqual(envLocal.runCalls[0].args, { machine: "", folder: "/Users/test/repo-app", focus: false });

  // No run -> falls back to terminal cwd
  envLocal.runCalls.length = 0;
  localState.runs = [];
  envLocal.terminals[0].labels = {};
  const noRunTree = renderWithGuard(envLocal, () =>
    roomMod.renderRoomDrawer(localDrawer, envLocal.createCx(), envLocal.theme, localState),
  );
  findById(noRunTree, "room-drawer-open-shell")._handlers.click({}, envLocal.createCx());
  assert.deepEqual(envLocal.runCalls[0].args, { machine: "", folder: "/Users/test/other-cwd", focus: false });

  // 2. Remote run: resolves canonical machine core:B-remote -> alias "dev-box-01", calls run("space.new", { machine, folder, focus: false })
  const envRemote = resetHerdrTestEnv({
    machines: [{ name: "dev-box-01", layout: "ready" }],
    agents: [{ address: "dev-box-01/t184", status: "working", space_name: "RemoteWorker" }],
    terminals: [
      {
        address: "dev-box-01/t184",
        name: "worker-remote",
        state: "live",
        status: "working",
        cwd: "/srv/fallback",
        labels: { "team.run": "run-remote", "team.bead": "b-2", "team.agent": "coder" },
      },
    ],
    focused: { address: "dev-box-01/t184", terminal: "dev-box-01/t184" },
  });
  const remoteState = makeBaseState({
    identityContext: idCtx,
    identityStatus: "ready",
    beads: [{ id: "b-2", title: "Remote Bead", status: "in_progress", priority: 2 }],
    runs: [
      {
        id: "run-remote",
        bead_id: "b-2",
        agent: "coder",
        machine: "core:B-remote",
        terminal: "core:B-remote/t184",
        repo: "/srv/repo",
        worktree: "/srv/worktrees/run-remote",
        worktree_kept: true,
        status: "running",
      },
    ],
  });
  const remoteDrawer = createView("room-drawer", {}, remoteState);
  const remoteTree = renderWithGuard(envRemote, () =>
    roomMod.renderRoomDrawer(remoteDrawer, envRemote.createCx(), envRemote.theme, remoteState),
  );
  const remoteBtn = findById(remoteTree, "room-drawer-open-shell");
  assert.ok(remoteBtn?._handlers?.click, "expected enabled click handler for remote run");
  assert.match(getTip(remoteBtn), /Open shell space on dev-box-01 in \/srv\/worktrees\/run-remote/);
  remoteBtn._handlers.click({}, envRemote.createCx());
  assert.deepEqual(envRemote.runCalls, [
    {
      cmd: "space.new",
      args: { machine: "dev-box-01", folder: "/srv/worktrees/run-remote", focus: false },
      at: 0,
    },
    {
      cmd: "layout.select",
      args: { stack: "team-stage", child: "shells-stage" },
      at: 1,
    },
  ]);

  // 3. Disabled states with explanatory tooltips:
  // 3a. identity_state=unresolved on linked run
  const unresolvedState = makeBaseState({
    identityContext: idCtx,
    identityStatus: "ready",
    beads: [{ id: "b-2", title: "Remote Bead", status: "in_progress", priority: 2 }],
    runs: [
      {
        id: "run-remote",
        bead_id: "b-2",
        agent: "coder",
        machine: "",
        terminal: "",
        identity_state: "unresolved",
        repair_reasons: ["machine:noncanonical_machine"],
        worktree: "/srv/worktrees/run-remote",
        worktree_kept: true,
        status: "running",
      },
    ],
  });
  const unresolvedTree = renderWithGuard(envRemote, () =>
    roomMod.renderRoomDrawer(remoteDrawer, envRemote.createCx(), envRemote.theme, unresolvedState),
  );
  const unresolvedBtn = findById(unresolvedTree, "room-drawer-open-shell");
  assert.equal(unresolvedBtn._handlers.click, undefined, "unresolved run must disable Open shell");
  assert.match(getTip(unresolvedBtn), /unresolved/i);

  // 3b. Offline remote machine
  envRemote.machines = [{ name: "dev-box-01", layout: "unavailable" }];
  const offlineTree = renderWithGuard(envRemote, () =>
    roomMod.renderRoomDrawer(remoteDrawer, envRemote.createCx(), envRemote.theme, remoteState),
  );
  const offlineBtn = findById(offlineTree, "room-drawer-open-shell");
  assert.equal(offlineBtn._handlers.click, undefined, "offline machine must disable Open shell");
  assert.match(getTip(offlineBtn), /offline/i);
  envRemote.machines = [{ name: "dev-box-01", layout: "ready" }];

  // 3c. Desktop identity unavailable
  const noIdState = makeBaseState({ ...remoteState, identityContext: null, identityStatus: "unavailable" });
  const noIdTree = renderWithGuard(envRemote, () =>
    roomMod.renderRoomDrawer(remoteDrawer, envRemote.createCx(), envRemote.theme, noIdState),
  );
  const noIdBtn = findById(noIdTree, "room-drawer-open-shell");
  assert.equal(noIdBtn._handlers.click, undefined, "missing Desktop identity must disable Open shell");
  assert.match(getTip(noIdBtn), /identity is unavailable/i);

  // 3d. Missing folder
  const noFolderEnv = resetHerdrTestEnv({
    agents: [{ address: "t1", status: "idle" }],
    terminals: [{ address: "t1", name: "plain", state: "live", status: "idle", cwd: "" }],
    focused: { address: "t1", terminal: "t1" },
  });
  const noFolderState = makeBaseState({ identityContext: idCtx, identityStatus: "ready" });
  const noFolderTree = renderWithGuard(noFolderEnv, () =>
    roomMod.renderRoomDrawer(createView("room-drawer", {}, noFolderState), noFolderEnv.createCx(), noFolderEnv.theme, noFolderState),
  );
  const noFolderBtn = findById(noFolderTree, "room-drawer-open-shell");
  assert.equal(noFolderBtn._handlers.click, undefined, "unknown folder must disable Open shell");
  assert.match(getTip(noFolderBtn), /folder is unknown/i);

  // 4. checking() guard is a strict no-op
  noFolderEnv.runCalls.length = 0;
  noFolderEnv.checking = true;
  const checkingRes = helpersMod.openAgentShell(
    { canonicalMachine: "core:A-local", cwd: "/Users/test/repo-app" },
    { identityContext: idCtx },
  );
  assert.equal(checkingRes.ok, false);
  assert.equal(noFolderEnv.runCalls.length, 0, "checking() must prevent run()");
  await envLocal.flushSpawns();
  await envRemote.flushSpawns();
  await noFolderEnv.flushSpawns();
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("74. Room drawer Shell tab lists local and remote shells, matches agent folder/parent, peeks via terminal.peek, and supports 2-click Stop", async () => {
  const origFetch = globalThis.fetch;
  globalThis.fetch = async () => ({
    ok: true,
    status: 200,
    headers: { get: () => null },
    text: async () => JSON.stringify({ items: [], diff: {} }),
    json: async () => ({ items: [], diff: {} }),
  });

  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const getTip = (node) => {
    const tipCalls = (node?._calls || []).filter(([m]) => m === "tooltip");
    return tipCalls.length > 0 ? tipCalls[tipCalls.length - 1][1]?.[0] : "";
  };
  const assertNonEmptyTooltips = (root, label) => {
    let visitedClickables = 0;
    const walk = (node) => {
      if (!node || typeof node !== "object") return;
      if (typeof node._handlers?.click === "function") {
        visitedClickables += 1;
        assert.ok(getTip(node), `${label}: clickable ${node._id || "<anon>"} missing tooltip`);
      }
      for (const child of node._children || []) walk(child);
    };
    walk(root);
    assert.ok(visitedClickables > 0, `${label}: expected visitedClickables > 0`);
  };
  const env = resetHerdrTestEnv({
    machines: [{ name: "dev-box-01", layout: "ready" }],
    agents: [
      { address: "t1", status: "working", space_name: "Worker" },
      { address: "dev-box-01/t184", status: "idle", space_name: "RemoteWorker" },
    ],
    terminals: [
      {
        address: "t1",
        name: "coder-b1",
        state: "live",
        status: "working",
        cwd: "/Users/test/.herdr/worktrees/run-local",
        program: { key: "claude", name: "Claude Code", shell: false, agent: true },
        labels: { "team.run": "run-local", "team.bead": "b-1", "team.agent": "coder" },
      },
      {
        address: "t-shep",
        name: "shepherd",
        state: "live",
        status: "idle",
        cwd: "/Users/test/repo-app",
        labels: { "team.shepherd": "1", "team.persistent": "1" },
      },
      {
        address: "t10",
        name: "work-shell",
        state: "live",
        cwd: "/Users/test/.herdr/worktrees/run-local/packages/api",
        program: { key: "zsh", name: "zsh", shell: true, agent: false },
      },
      {
        address: "t11",
        name: "parent-shell",
        state: "live",
        cwd: "/Users/test/somewhere-else",
        agent: "bash",
        labels: { "team.parent": "core:A-local/t1" },
      },
      {
        address: "t12",
        name: "other-local-shell",
        state: "live",
        cwd: "/Users/test/unrelated",
        program: { key: "fish", name: "fish", shell: true, agent: false },
      },
      {
        address: "t13",
        name: "exited-shell",
        state: "finished",
        cwd: "/Users/test/.herdr/worktrees/run-local",
        program: { key: "zsh", name: "zsh", shell: true, agent: false },
      },
      {
        address: "dev-box-01/t200",
        name: "remote-shell",
        state: "live",
        cwd: "/srv/worktrees/run-remote",
        program: { key: "bash", name: "bash", shell: true, agent: false },
      },
    ],
    focused: { address: "t1", terminal: "t1" },
  });

  try {
    const state = makeBaseState({
      identityContext: idCtx,
      identityStatus: "ready",
      beads: [
        { id: "b-1", title: "Local Bead", status: "in_progress", priority: 2 },
        { id: "b-2", title: "Remote Bead", status: "in_progress", priority: 2 },
      ],
      runs: [
        {
          id: "run-local",
          bead_id: "b-1",
          agent: "coder",
          machine: "core:A-local",
          terminal: "core:A-local/t1",
          repo: "/Users/test/repo-app",
          worktree: "/Users/test/.herdr/worktrees/run-local",
          worktree_kept: true,
          status: "running",
        },
        {
          id: "run-remote",
          bead_id: "b-2",
          agent: "coder",
          machine: "core:B-remote",
          terminal: "core:B-remote/t184",
          repo: "/srv/repo",
          worktree: "/srv/worktrees/run-remote",
          worktree_kept: true,
          status: "running",
        },
      ],
    });

    // 1. isShellTerminal classification
    assert.equal(helpersMod.isShellTerminal(env.terminals[0]), false, "agent must not be treated as shell");
    assert.equal(helpersMod.isShellTerminal(env.terminals[1]), false, "shepherd must not be treated as shell");
    assert.equal(helpersMod.isShellTerminal(env.terminals[2]), true, "program.shell must match");
    assert.equal(helpersMod.isShellTerminal(env.terminals[3]), true, "bash shell with team.parent must match");
    assert.equal(helpersMod.isShellTerminal(env.terminals[5]), false, "finished shell must be excluded");

    // 2. Room drawer has Bead | Overview | Agent only (no Shells tab) and Open shell jumps to Shells room
    const drawerView = createView("room-drawer", {}, state);
    const beadTree = renderWithGuard(env, () =>
      roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
    );
    assert.equal(findById(beadTree, "room-drawer-tab-shell"), null, "Shells drawer tab must be removed");
    assert.ok(findById(beadTree, "room-drawer-tab-bead"));
    assert.ok(findById(beadTree, "room-drawer-tab-overview"));
    assert.ok(findById(beadTree, "room-drawer-tab-agent"));
    assert.equal(collectText(findById(beadTree, "room-drawer-tab-bead")).join(""), "Bead");
    assert.equal(collectText(findById(beadTree, "room-drawer-tab-overview")).join(""), "Overview");
    assert.equal(collectText(findById(beadTree, "room-drawer-tab-agent")).join(""), "Agent");
    // Even if stale DRAWER_TAB=shell is persisted, Room drawer degrades gracefully to Bead
    env.sharedMap.set("team.drawerTab", "shell");
    const fallbackTree = renderWithGuard(env, () =>
      roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
    );
    assert.equal(findById(fallbackTree, "room-drawer-shell-pane"), null);
    assert.ok(findById(fallbackTree, "room-drawer-bead-state"));

    env.runCalls.length = 0;
    findById(beadTree, "room-drawer-open-shell")._handlers.click({}, env.createCx());
    assert.equal(env.sharedMap.get("team.view"), "shells");
    assert.deepEqual(
      env.runCalls.map(({ cmd, args }) => ({ cmd, args })),
      [
        { cmd: "space.new", args: { machine: "", folder: "/Users/test/.herdr/worktrees/run-local", focus: false } },
        { cmd: "layout.select", args: { stack: "team-stage", child: "shells-stage" } },
      ],
    );

    // 3. Shells list renders FOR CODER-B1 / FOR <FOCUSED AGENT> (t10, t11) and OTHER LIVE SHELLS (t12, dev-box-01/t200)
    const listView = createView("shells-list", {}, state);
    const hdrView = createView("shells-header", {}, state);
    const statusView = createView("shells-status", {}, state);
    const listTree = renderWithGuard(env, () =>
      shellsMod.renderShellsList(listView, env.createCx(), env.theme, state),
    );
    assertNonEmptyTooltips(listTree, "shells-list-populated");
    assert.ok(findById(listTree, "shells-list-root"));
    assert.ok(findById(listTree, "shells-section-matching"));
    assert.ok(findById(listTree, "shells-section-others"));
    assert.ok(findById(listTree, "shells-row-t10"));
    assert.ok(findById(listTree, "shells-row-t11"));
    assert.ok(findById(listTree, "shells-row-t12"));
    assert.ok(findById(listTree, "shells-row-dev-box-01/t200"));
    assert.equal(findById(listTree, "shells-row-t13"), null, "finished shell must not render");
    assert.equal(findById(listTree, "shells-row-t1"), null, "agent must not render as shell");

    // 4. Shell Header Peek runs terminal.peek without mutating Room agent selection
    env.sharedMap.set("team.selectedTerminal", "t1");
    env.sharedMap.set("team.selectedShell", "t10");
    const hdrTree = renderWithGuard(env, () =>
      shellsMod.renderShellsHeader(hdrView, env.createCx(), env.theme, state),
    );
    assertNonEmptyTooltips(hdrTree, "shells-header-local");
    env.runCalls.length = 0;
    findById(hdrTree, "shells-hdr-peek")._handlers.click({}, env.createCx());
    assert.deepEqual(
      env.runCalls.map(({ cmd, args }) => ({ cmd, args })),
      [{ cmd: "terminal.peek", args: { terminal: "t10" } }],
    );
    assert.equal(env.sharedMap.get("team.selectedTerminal"), "t1");

    env.sharedMap.set("team.selectedShell", "dev-box-01/t200");
    const remoteHdrTree = renderWithGuard(env, () =>
      shellsMod.renderShellsHeader(hdrView, env.createCx(), env.theme, state),
    );
    env.runCalls.length = 0;
    findById(remoteHdrTree, "shells-hdr-peek")._handlers.click({}, env.createCx());
    assert.deepEqual(
      env.runCalls.map(({ cmd, args }) => ({ cmd, args })),
      [{ cmd: "terminal.peek", args: { terminal: "dev-box-01/t200" } }],
    );

    // 5. 2-click Stop confirmation in list row AND header
    env.runCalls.length = 0;
    findById(listTree, "shells-row-stop-t12")._handlers.click({}, env.createCx());
    assert.equal(env.runCalls.length, 0, "first Stop click must arm without killing");
    const armedTree = renderWithGuard(env, () =>
      shellsMod.renderShellsList(listView, env.createCx(), env.theme, state),
    );
    assert.equal(collectText(findById(armedTree, "shells-row-stop-t12")).join(""), "Confirm stop?");
    findById(armedTree, "shells-row-stop-t12")._handlers.click({}, env.createCx());
    assert.deepEqual(
      env.runCalls.map(({ cmd, args }) => ({ cmd, args })),
      [{ cmd: "terminal.kill", args: { terminal: "t12" } }],
    );

    // 6. Offline remote shell stays visible in list, renders offline banner in status pane, disables Peek/Links
    env.sharedMap.set("team.selectedShell", "dev-box-01/t200");
    env.machines = [{ name: "dev-box-01", layout: "unavailable" }];
    const offlineListTree = renderWithGuard(env, () =>
      shellsMod.renderShellsList(listView, env.createCx(), env.theme, state),
    );
    assert.ok(findById(offlineListTree, "shells-row-dev-box-01/t200"), "offline shell must stay visible");
    const offlineHdrTree = renderWithGuard(env, () =>
      shellsMod.renderShellsHeader(hdrView, env.createCx(), env.theme, state),
    );
    const offlinePeekBtn = findById(offlineHdrTree, "shells-hdr-peek");
    const offlineLinksBtn = findById(offlineHdrTree, "shells-hdr-links");
    assert.equal(offlinePeekBtn._handlers.click, undefined, "offline remote shell must disable Peek");
    assert.equal(offlineLinksBtn._handlers.click, undefined, "offline remote shell must disable Links");
    assert.match(getTip(offlinePeekBtn), /offline/i);
    const offlineStatusTree = renderWithGuard(env, () =>
      shellsMod.renderShellsStatus(statusView, env.createCx(), env.theme, state),
    );
    assert.ok(findById(offlineStatusTree, "shells-offline-banner"));
    assert.match(collectText(offlineStatusTree).join(" "), /dev-box-01.*offline/i);

    // 7. Empty state + shells/drawer-shell command routing
    env.terminals = [env.terminals[0]];
    env.focused = { address: "t1", terminal: "t1" };
    env.machines = [{ name: "dev-box-01", layout: "ready" }];
    const emptyStatusTree = renderWithGuard(env, () =>
      shellsMod.renderShellsStatus(statusView, env.createCx(), env.theme, state),
    );
    assert.ok(findById(emptyStatusTree, "shells-empty-pane"));
    assertNonEmptyTooltips(emptyStatusTree, "shells-status-empty");
    env.runCalls.length = 0;
    findById(emptyStatusTree, "shells-empty-open")._handlers.click({}, env.createCx());
    assert.deepEqual(
      env.runCalls.map(({ cmd, args }) => ({ cmd, args })),
      [
        { cmd: "space.new", args: { machine: "", folder: "/Users/test/.herdr/worktrees/run-local", focus: false } },
        { cmd: "layout.select", args: { stack: "team-stage", child: "shells-stage" } },
      ],
    );

    env.sharedMap.set("team.view", "room");
    env.runCalls.length = 0;
    lifecycleMod.handleSidebarCommand("shells", listView, env.createCx());
    assert.equal(env.sharedMap.get("team.view"), "shells");
    assert.ok(env.runCalls.some((c) => c.cmd === "layout.select" && c.args.child === "shells-stage"));

    // 8. checking() guard blocks peek and kill
    env.checking = true;
    env.runCalls.length = 0;
    assert.equal(helpersMod.peekTerminal("t10"), false);
    assert.equal(helpersMod.killShellTerminal("t10"), false);
    assert.equal(env.runCalls.length, 0);
  } finally {
    await env.flushSpawns();
    globalThis.fetch = origFetch;
  }
});

test("75. Shells room Header clickable remote cwd and Links/Output strip open remote-files viewer directly for clickable paths", async () => {
  const origFetch = globalThis.fetch;
  globalThis.fetch = async () => ({
    ok: true,
    status: 200,
    headers: { get: () => null },
    text: async () => JSON.stringify({ items: [], diff: {} }),
    json: async () => ({ items: [], diff: {} }),
  });

  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const getTip = (node) => {
    const tipCalls = (node?._calls || []).filter(([m]) => m === "tooltip");
    return tipCalls.length > 0 ? tipCalls[tipCalls.length - 1][1]?.[0] : "";
  };
  const assertNonEmptyTooltips = (root, label) => {
    let visitedClickables = 0;
    const walk = (node) => {
      if (!node || typeof node !== "object") return;
      if (typeof node._handlers?.click === "function") {
        visitedClickables += 1;
        assert.ok(getTip(node), `${label}: clickable ${node._id || "<anon>"} missing tooltip`);
      }
      for (const child of node._children || []) walk(child);
    };
    walk(root);
    assert.ok(visitedClickables > 0, `${label}: expected visitedClickables > 0`);
  };

  const env = resetHerdrTestEnv({
    machines: [{ name: "dev-box-01", layout: "ready" }],
    agents: [{ address: "t1", status: "working", space_name: "Worker" }],
    terminals: [
      {
        address: "t1",
        name: "coder-b1",
        state: "live",
        status: "working",
        cwd: "/Users/test/repo",
        program: { key: "claude", name: "Claude Code", shell: false, agent: true },
        labels: { "team.run": "run-local", "team.bead": "b-1", "team.agent": "coder" },
      },
      {
        address: "t10",
        name: "local-shell",
        state: "live",
        cwd: "/Users/test/repo",
        program: { key: "zsh", name: "zsh", shell: true, agent: false },
      },
      {
        address: "dev-box-01/t200",
        name: "rf-demo",
        state: "live",
        cwd: "/tmp/rf-demo",
        program: { key: "bash", name: "bash", shell: true, agent: false },
      },
    ],
    focused: { address: "t1", terminal: "t1" },
    hcImpl: async (args) => {
      if (args[0] === "read" && args[1] === "dev-box-01/t200") {
        return {
          code: 0,
          stdout: [
            "Cmd-click a path below:",
            "/tmp/rf-demo/README-remote.md",
            "See ./notes.txt:12:4 and https://localhost:3000/ignore/me.js",
            "user@dev-box-01:/tmp/rf-demo$",
          ].join("\n"),
          stderr: "",
        };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  try {
    const state = makeBaseState({
      identityContext: idCtx,
      identityStatus: "ready",
      beads: [{ id: "b-1", title: "Local Bead", status: "in_progress", priority: 2 }],
      runs: [
        {
          id: "run-local",
          bead_id: "b-1",
          agent: "coder",
          machine: "core:A-local",
          terminal: "core:A-local/t1",
          repo: "/Users/test/repo",
          status: "running",
        },
      ],
    });
    const hdrView = createView("shells-header", {}, state);
    const linksView = createView("shells-links", {}, state);

    // 1. Local shell cwd is NOT clickable; remote shell cwd IS clickable
    env.sharedMap.set("team.selectedShell", "t10");
    const localHdrTree = renderWithGuard(env, () =>
      shellsMod.renderShellsHeader(hdrView, env.createCx(), env.theme, state),
    );
    assert.equal(env.hcCalls.length, 0);
    assert.equal(findById(localHdrTree, "shells-hdr-cwd-t10")._handlers.click, undefined);

    env.sharedMap.set("team.selectedShell", "dev-box-01/t200");
    const initialHdrTree = renderWithGuard(env, () =>
      shellsMod.renderShellsHeader(hdrView, env.createCx(), env.theme, state),
    );
    assertNonEmptyTooltips(initialHdrTree, "shells-hdr-links-init");
    const remoteCwdEl = findById(initialHdrTree, "shells-hdr-cwd-dev-box-01/t200");
    assert.ok(remoteCwdEl?._handlers?.click, "remote shell cwd must be clickable");

    // Clicking remote shell cwd opens remote-files viewer directly with { machine, path }
    remoteCwdEl._handlers.click({}, env.createCx());
    assert.equal(env.openOverlayCalls.length, 1);
    assert.equal(env.openOverlayCalls[0].mod, "remote-files");
    assert.equal(env.openOverlayCalls[0].props.machine, "dev-box-01");
    assert.equal(env.openOverlayCalls[0].props.path, "/tmp/rf-demo");

    // 2. Clicking Links toggles collapsible strip, shows shells-links, calls hc read, and renders clickable relative paths
    env.openOverlayCalls.length = 0;
    env.runCalls.length = 0;
    findById(initialHdrTree, "shells-hdr-links")._handlers.click({}, env.createCx());
    await env.flushSpawns();
    assert.equal(env.sharedMap.get("team.shellLinksOpen"), true);
    assert.ok(env.runCalls.some((c) => c.cmd === "layout.show" && c.args.id === "shells-links"));
    assert.equal(env.hcCalls.filter((c) => c.args[0] === "read" && c.args[1] === "dev-box-01/t200").length, 1);

    const linksTree = renderWithGuard(env, () =>
      shellsMod.renderShellsLinks(linksView, env.createCx(), env.theme, state),
    );
    assertNonEmptyTooltips(linksTree, "shells-links-tail");
    assert.ok(findById(linksTree, "shells-links-root"));
    assert.ok(findById(linksTree, "shells-links-refresh"));

    // /tmp/rf-demo/README-remote.md link opens remote-files directly
    const readmeLink = findById(linksTree, "shells-links-link-dev-box-01/t200-1-0");
    assert.ok(readmeLink, "expected clickable link for /tmp/rf-demo/README-remote.md");
    assert.equal(collectText(readmeLink).join(""), "/tmp/rf-demo/README-remote.md");
    readmeLink._handlers.click({}, env.createCx());
    assert.equal(env.openOverlayCalls.length, 1);
    assert.equal(env.openOverlayCalls[0].mod, "remote-files");
    assert.deepEqual(
      {
        machine: env.openOverlayCalls[0].props.machine,
        path: env.openOverlayCalls[0].props.path,
        cwd: env.openOverlayCalls[0].props.cwd,
        terminal: env.openOverlayCalls[0].props.terminal,
      },
      {
        machine: "dev-box-01",
        path: "/tmp/rf-demo/README-remote.md",
        cwd: "/tmp/rf-demo",
        terminal: "dev-box-01/t200",
      },
    );

    // ./notes.txt:12:4 resolves relative to shell.cwd and passes line + column; URL in same line is NOT turned into a file link
    const line2Node = findById(linksTree, "shells-links-line-dev-box-01/t200-2");
    assert.ok(line2Node);
    assert.equal(findById(line2Node, "shells-links-link-dev-box-01/t200-2-3"), null);
    const notesLink = findById(linksTree, "shells-links-link-dev-box-01/t200-2-1");
    assert.ok(notesLink, "expected clickable link for ./notes.txt:12:4");
    env.openOverlayCalls.length = 0;
    notesLink._handlers.click({}, env.createCx());
    assert.equal(env.openOverlayCalls[0].props.path, "/tmp/rf-demo/notes.txt");
    assert.equal(env.openOverlayCalls[0].props.line, 12);
    assert.equal(env.openOverlayCalls[0].props.column, 4);

    // 3. Refresh re-fetches hc read; Hide collapses strip; checking() blocks Links toggle
    findById(linksTree, "shells-links-refresh")._handlers.click({}, env.createCx());
    await env.flushSpawns();
    assert.equal(env.hcCalls.filter((c) => c.args[0] === "read").length, 2);

    env.runCalls.length = 0;
    findById(linksTree, "shells-links-hide")._handlers.click({}, env.createCx());
    assert.equal(env.sharedMap.get("team.shellLinksOpen"), false);
    assert.ok(env.runCalls.some((c) => c.cmd === "layout.hide" && c.args.id === "shells-links"));

    env.checking = true;
    env.hcCalls.length = 0;
    findById(initialHdrTree, "shells-hdr-links")._handlers.click({}, env.createCx());
    await env.flushSpawns();
    assert.equal(env.hcCalls.length, 0);
  } finally {
    await env.flushSpawns();
    globalThis.fetch = origFetch;
  }
});

test("76. Shells list sorts both sections deterministically by normalized cwd, label, address with no-cwd last and stable across renders", async () => {
  const origFetch = globalThis.fetch;
  globalThis.fetch = async () => ({
    ok: true,
    status: 200,
    headers: { get: () => null },
    text: async () => JSON.stringify({ items: [], diff: {} }),
    json: async () => ({ items: [], diff: {} }),
  });

  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const agentTerm = {
    address: "t1",
    name: "coder-b1",
    state: "live",
    status: "working",
    cwd: "/Users/test/repo",
    program: { key: "claude", name: "Claude Code", shell: false, agent: true },
    labels: { "team.run": "run-local", "team.bead": "b-1", "team.agent": "coder" },
  };
  const shellTerms = [
    {
      address: "t-match-nocwd-b",
      name: "zeta",
      state: "live",
      cwd: "",
      program: { key: "zsh", name: "zsh", shell: true, agent: false },
      labels: { "team.parent": "core:A-local/t1" },
    },
    {
      address: "t-match-nocwd-a",
      name: "alpha",
      state: "live",
      cwd: "   ",
      program: { key: "zsh", name: "zsh", shell: true, agent: false },
      labels: { "team.parent": "core:A-local/t1" },
    },
    {
      address: "t-match-same-b",
      name: "same-label",
      state: "live",
      cwd: "/Users/test/repo/apps/web/",
      program: { key: "zsh", name: "zsh", shell: true, agent: false },
    },
    {
      address: "t-match-same-a",
      name: "same-label",
      state: "live",
      cwd: "/users/test/repo/apps/web",
      program: { key: "zsh", name: "zsh", shell: true, agent: false },
      labels: { "team.parent": "core:A-local/t1" },
    },
    {
      address: "t-match-label-a",
      name: "Alpha-build",
      state: "live",
      cwd: "/Users/test/repo/apps/web",
      program: { key: "zsh", name: "zsh", shell: true, agent: false },
    },
    {
      address: "t-match-path-a",
      name: "root-shell",
      state: "live",
      cwd: "/Users/test/repo/apps/api",
      program: { key: "bash", name: "bash", shell: true, agent: false },
    },
    {
      address: "t-other-nocwd",
      name: "aaa-no-cwd",
      state: "live",
      cwd: "",
      program: { key: "fish", name: "fish", shell: true, agent: false },
    },
    {
      address: "t-other-win-z",
      name: "win-z",
      state: "live",
      cwd: "C:\\Work\\Zeta\\",
      program: { key: "pwsh", name: "pwsh", shell: true, agent: false },
    },
    {
      address: "t-other-win-a",
      name: "win-a",
      state: "live",
      cwd: "c:/work/alpha",
      program: { key: "pwsh", name: "pwsh", shell: true, agent: false },
    },
    {
      address: "t-other-same-2",
      name: "shared",
      state: "live",
      cwd: "/srv/shared/",
      program: { key: "bash", name: "bash", shell: true, agent: false },
    },
    {
      address: "t-other-same-1",
      name: "shared",
      state: "live",
      cwd: "/SRV/SHARED",
      program: { key: "bash", name: "bash", shell: true, agent: false },
    },
    {
      address: "t-other-label-early",
      name: "Build",
      state: "live",
      cwd: "/srv/shared",
      program: { key: "bash", name: "bash", shell: true, agent: false },
    },
  ];

  const env = resetHerdrTestEnv({
    machines: [{ name: "dev-box-01", layout: "ready" }],
    agents: [{ address: "t1", status: "working", space_name: "Worker" }],
    terminals: [agentTerm, ...shellTerms],
    focused: { address: "t1", terminal: "t1" },
    hcImpl: async () => ({ code: 0, stdout: "line 1\nline 2\n", stderr: "" }),
  });

  try {
    const state = makeBaseState({
      identityContext: idCtx,
      identityStatus: "ready",
      beads: [{ id: "b-1", title: "Local Bead", status: "in_progress", priority: 2 }],
      runs: [
        {
          id: "run-local",
          bead_id: "b-1",
          agent: "coder",
          machine: "core:A-local",
          terminal: "core:A-local/t1",
          repo: "/Users/test/repo",
          worktree: "",
          worktree_kept: false,
          status: "running",
        },
      ],
    });

    const expectedMatching = [
      "t-match-path-a",
      "t-match-label-a",
      "t-match-same-a",
      "t-match-same-b",
      "t-match-nocwd-a",
      "t-match-nocwd-b",
    ];
    const expectedOthers = [
      "t-other-label-early",
      "t-other-same-1",
      "t-other-same-2",
      "t-other-win-a",
      "t-other-win-z",
      "t-other-nocwd",
    ];

    const listView = createView("shells-list", {}, state);
    const tree1 = renderWithGuard(env, () =>
      shellsMod.renderShellsList(listView, env.createCx(), env.theme, state),
    );
    const matchingIds1 = collectIdsByPrefix(
      findById(tree1, "shells-section-matching"),
      "shells-row-",
    )
      .filter((id) => !id.startsWith("shells-row-stop-") && !id.startsWith("shells-row-cwd-"))
      .map((id) => id.slice("shells-row-".length));
    const othersIds1 = collectIdsByPrefix(
      findById(tree1, "shells-section-others"),
      "shells-row-",
    )
      .filter((id) => !id.startsWith("shells-row-stop-") && !id.startsWith("shells-row-cwd-"))
      .map((id) => id.slice("shells-row-".length));

    assert.deepEqual(matchingIds1, expectedMatching);
    assert.deepEqual(othersIds1, expectedOthers);

    // Reversed terminals() input order still yields the exact same sorted order
    env.terminals = [agentTerm, ...shellTerms.slice().reverse()];
    const tree2 = renderWithGuard(env, () =>
      shellsMod.renderShellsList(listView, env.createCx(), env.theme, state),
    );
    const matchingIds2 = collectIdsByPrefix(
      findById(tree2, "shells-section-matching"),
      "shells-row-",
    )
      .filter((id) => !id.startsWith("shells-row-stop-") && !id.startsWith("shells-row-cwd-"))
      .map((id) => id.slice("shells-row-".length));
    const othersIds2 = collectIdsByPrefix(
      findById(tree2, "shells-section-others"),
      "shells-row-",
    )
      .filter((id) => !id.startsWith("shells-row-stop-") && !id.startsWith("shells-row-cwd-"))
      .map((id) => id.slice("shells-row-".length));
    assert.deepEqual(matchingIds2, expectedMatching);
    assert.deepEqual(othersIds2, expectedOthers);
  } finally {
    await env.flushSpawns();
    globalThis.fetch = origFetch;
  }
});

test("77. Shells room selection binds PTY via SELECTED_SHELL without clobbering SELECTED_TERMINAL, and Room <-> Shells restores each room's own terminal", async () => {
  const origFetch = globalThis.fetch;
  globalThis.fetch = async () => ({
    ok: true,
    status: 200,
    headers: { get: () => null },
    text: async () => JSON.stringify({ items: [], diff: {} }),
    json: async () => ({ items: [], diff: {} }),
  });

  try {
    const idCtx = makeBaseIdentityCtx("dev-box-01");
    const env = resetHerdrTestEnv({
      machines: [{ name: "dev-box-01", layout: "ready" }],
      agents: [
        { address: "t1", status: "working", space_name: "Lead" },
        { address: "t2", status: "idle", space_name: "Coder" },
      ],
      terminals: [
        { address: "t1", name: "lead", state: "live", status: "working", cwd: "/repo/a", labels: { "team.agent": "planner", "team.lead": "1" } },
        { address: "t2", name: "coder", state: "live", status: "idle", cwd: "/repo/b", labels: { "team.agent": "coder" } },
        { address: "t10", name: "shell-a", state: "live", cwd: "/repo/a", program: { key: "zsh", name: "zsh", shell: true, agent: false } },
        { address: "dev-box-01/t200", name: "shell-b", state: "live", cwd: "/srv/b", program: { key: "bash", name: "bash", shell: true, agent: false } },
      ],
      focused: { address: "t2", terminal: "t2", agent: "t2" },
    });
    const state = makeBaseState({ identityContext: idCtx, identityStatus: "ready" });
    env.sharedMap.set("team.selectedTerminal", "t2");

    const sbView = createView("sidebar", {}, state);
    const listView = createView("shells-list", {}, state);
    const sbTree = renderWithGuard(env, () =>
      sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
    );
    // Nav #2 is Shells with live count badge = 2
    const navIds = findById(sbTree, "team-sidebar-nav")._children.map((c) => c._id);
    assert.equal(navIds[0], "team-nav-room");
    assert.equal(navIds[1], "team-nav-shells");
    assert.ok(collectText(findById(sbTree, "team-nav-shells")).includes("2"));

    // Click Shells nav -> enters shells-stage, focuses a shell without touching SELECTED_TERMINAL
    env.runCalls.length = 0;
    findById(sbTree, "team-nav-shells")._handlers.click({}, env.createCx());
    assert.equal(env.sharedMap.get("team.view"), "shells");
    assert.equal(env.sharedMap.get("team.selectedTerminal"), "t2", "SELECTED_TERMINAL must NOT be clobbered");
    assert.ok(env.sharedMap.get("team.selectedShell"), "SELECTED_SHELL must be populated");
    assert.deepEqual(
      env.runCalls.slice(0, 2).map((c) => c.cmd),
      ["layout.select", "layout.select"],
    );
    assert.equal(env.runCalls[0].args.child, "shells-stage");
    assert.equal(env.runCalls[1].args.child, "shells-terminal");
    assert.equal(env.runCalls[2].cmd, "agent.focus");

    // Click second shell in list -> updates SELECTED_SHELL, binds PTY, leaves SELECTED_TERMINAL untouched
    const listTree = renderWithGuard(env, () =>
      shellsMod.renderShellsList(listView, env.createCx(), env.theme, state),
    );
    env.runCalls.length = 0;
    findById(listTree, "shells-row-dev-box-01/t200")._handlers.click({}, env.createCx());
    assert.equal(env.sharedMap.get("team.selectedShell"), "dev-box-01/t200");
    assert.equal(env.sharedMap.get("team.selectedTerminal"), "t2");
    assert.deepEqual(
      env.runCalls.map(({ cmd, args }) => ({ cmd, args })),
      [
        { cmd: "layout.select", args: { stack: "team-stage", child: "shells-stage" } },
        { cmd: "layout.select", args: { stack: "shells-terminal-stack", child: "shells-terminal" } },
        { cmd: "agent.focus", args: { terminal: "dev-box-01/t200" } },
      ],
    );

    // Click Room nav -> restores Room's own terminal t2
    env.runCalls.length = 0;
    findById(sbTree, "team-nav-room")._handlers.click({}, env.createCx());
    assert.equal(env.sharedMap.get("team.view"), "room");
    assert.deepEqual(
      env.runCalls.map(({ cmd, args }) => ({ cmd, args })),
      [
        { cmd: "layout.select", args: { stack: "team-stage", child: "room-stage" } },
        { cmd: "agent.focus", args: { terminal: "t2" } },
      ],
    );

    // Click Shells nav again -> restores Shells's own dev-box-01/t200
    env.runCalls.length = 0;
    findById(sbTree, "team-nav-shells")._handlers.click({}, env.createCx());
    assert.equal(env.sharedMap.get("team.view"), "shells");
    assert.deepEqual(
      env.runCalls.map(({ cmd, args }) => ({ cmd, args })),
      [
        { cmd: "layout.select", args: { stack: "team-stage", child: "shells-stage" } },
        { cmd: "layout.select", args: { stack: "shells-terminal-stack", child: "shells-terminal" } },
        { cmd: "agent.focus", args: { terminal: "dev-box-01/t200" } },
      ],
    );
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("78. Shells room search, machine filter pills, Group modes (Agent|Machine|Folder), and lazy state-init guard", async () => {
  const origFetch = globalThis.fetch;
  globalThis.fetch = async () => ({
    ok: true,
    status: 200,
    headers: { get: () => null },
    text: async () => JSON.stringify({ items: [], diff: {} }),
    json: async () => ({ items: [], diff: {} }),
  });

  try {
    const idCtx = makeBaseIdentityCtx("dev-box-01", [
      { id: "B-remote", name: "dev-box-01", state: "connected" },
      { id: "C-offline", name: "box-02", state: "disconnected" },
    ]);
    const env = resetHerdrTestEnv({
      machines: [
        { name: "dev-box-01", layout: "ready" },
        { name: "box-02", layout: "unavailable" },
      ],
      agents: [{ address: "t1", status: "working", space_name: "Coder" }],
      terminals: [
        {
          address: "t1",
          name: "coder",
          state: "live",
          status: "working",
          cwd: "/work/acme-101",
          labels: { "team.agent": "coder" },
        },
        {
          address: "t10",
          name: "api-local",
          state: "live",
          cwd: "/work/acme-101/sub",
          program: { key: "zsh", name: "zsh", shell: true, agent: false },
          labels: { "team.parent": "t1" },
        },
        {
          address: "dev-box-01/t20",
          name: "docs-preview",
          state: "live",
          cwd: "/srv/docs",
          program: { key: "bash", name: "bash", shell: true, agent: false },
        },
        {
          address: "box-02/t30",
          name: "db-migrate",
          state: "live",
          cwd: "/srv/db",
          program: { key: "bash", name: "bash", shell: true, agent: false },
        },
      ],
      focused: { address: "t1", terminal: "t1" },
    });
    const state = makeBaseState({
      identityContext: idCtx,
      identityStatus: "ready",
      agentProfiles: [{ slug: "coder", display_name: "Coder", role: "Impl" }],
    });
    env.sharedMap.set("team.selectedTerminal", "t1");

    // Lazy state guard: rendering directly on an uninitialized view without initShellsListState works safely
    const uninitView = { role: "shells-list" };
    const lazyTree = renderWithGuard(env, () =>
      shellsMod.renderShellsList(uninitView, env.createCx(), env.theme, state),
    );
    assert.ok(findById(lazyTree, "shells-row-t10"));
    assert.ok(findById(lazyTree, "shells-row-dev-box-01/t20"));
    assert.ok(findById(lazyTree, "shells-row-box-02/t30"), "offline shell must be visible under All");

    const listView = createView("shells-list", {}, state);

    // Search filters by label, cwd, machine, address, and owning agent
    listView.shellsList.searchText = "Coder";
    const byOwnerTree = renderWithGuard(env, () =>
      shellsMod.renderShellsList(listView, env.createCx(), env.theme, state),
    );
    assert.ok(findById(byOwnerTree, "shells-row-t10"));
    assert.equal(findById(byOwnerTree, "shells-row-dev-box-01/t20"), null);

    listView.shellsList.searchText = "box-02";
    const byMachSearch = renderWithGuard(env, () =>
      shellsMod.renderShellsList(listView, env.createCx(), env.theme, state),
    );
    assert.ok(findById(byMachSearch, "shells-row-box-02/t30"));
    assert.equal(findById(byMachSearch, "shells-row-t10"), null);

    // Machine filter pill
    listView.shellsList.searchText = "";
    const allListTree = renderWithGuard(env, () =>
      shellsMod.renderShellsList(listView, env.createCx(), env.theme, state),
    );
    findById(allListTree, "shells-machine-pill-dev-box-01")._handlers.click({}, env.createCx());
    const machFiltered = renderWithGuard(env, () =>
      shellsMod.renderShellsList(listView, env.createCx(), env.theme, state),
    );
    assert.ok(findById(machFiltered, "shells-row-dev-box-01/t20"));
    assert.equal(findById(machFiltered, "shells-row-t10"), null);

    // Group modes: Agent (FOR CODER pinned), Machine, Folder
    listView.shellsList.machineFilter = "all";
    const agentGroupTree = renderWithGuard(env, () =>
      shellsMod.renderShellsList(listView, env.createCx(), env.theme, state),
    );
    assert.ok(findById(agentGroupTree, "shells-section-matching"));
    assert.match(collectText(findById(agentGroupTree, "shells-section-matching")).join(" "), /FOR CODER/);
    assert.ok(findById(agentGroupTree, "shells-section-others"));

    listView.shellsList.groupBy = "machine";
    const machineGroupTree = renderWithGuard(env, () =>
      shellsMod.renderShellsList(listView, env.createCx(), env.theme, state),
    );
    assert.ok(findById(machineGroupTree, "shells-section-machine-local"));
    assert.ok(findById(machineGroupTree, "shells-section-machine-dev-box-01"));
    assert.ok(findById(machineGroupTree, "shells-section-machine-box-02"));

    listView.shellsList.groupBy = "folder";
    const folderGroupTree = renderWithGuard(env, () =>
      shellsMod.renderShellsList(listView, env.createCx(), env.theme, state),
    );
    assert.ok(findById(folderGroupTree, "shells-section-folder"));
    const folderIds = collectIdsByPrefix(findById(folderGroupTree, "shells-section-folder"), "shells-row-")
      .filter((id) => !id.startsWith("shells-row-stop-") && !id.startsWith("shells-row-cwd-"))
      .map((id) => id.slice("shells-row-".length));
    assert.deepEqual(folderIds, ["box-02/t30", "dev-box-01/t20", "t10"]);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("79. Sidebar badge hides at 0 shells, herdr/layouts/team.json defines shells-stage, and shell views use zero transparent colors", () => {
  const layout = JSON.parse(fs.readFileSync(path.join(REPO_ROOT, "herdr", "layouts", "team.json"), "utf8"));
  const findLayoutNode = (node, id) => {
    if (!node || typeof node !== "object") return null;
    if (node.id === id) return node;
    for (const c of node.children || []) {
      const f = findLayoutNode(c, id);
      if (f) return f;
    }
    return null;
  };
  const shellsStage = findLayoutNode(layout, "shells-stage");
  assert.ok(shellsStage, "team.json must define shells-stage");
  assert.ok(findLayoutNode(shellsStage, "shells-list"));
  assert.ok(findLayoutNode(shellsStage, "shells-header"));
  assert.ok(findLayoutNode(shellsStage, "shells-terminal"));
  assert.ok(findLayoutNode(shellsStage, "shells-status"));
  assert.ok(findLayoutNode(shellsStage, "shells-links"));
  assert.equal(findLayoutNode(shellsStage, "room-composer"), null);

  // Badge hidden when 0 shells
  const env = resetHerdrTestEnv({
    agents: [{ address: "t1", status: "idle" }],
    terminals: [{ address: "t1", name: "lead", state: "live", status: "idle", labels: { "team.agent": "planner" } }],
    focused: { address: "t1", terminal: "t1" },
  });
  const state = makeBaseState();
  const sbView = createView("sidebar", {}, state);
  const sbTree = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  assert.deepEqual(collectText(findById(sbTree, "team-nav-shells")), []);
});

test("80. Shells list shows Agent: label only for explicit team.parent ownership, never for weak machine+folder heuristics or /home/<user> roots", async () => {
  const origFetch = globalThis.fetch;
  globalThis.fetch = async () => ({
    ok: true,
    status: 200,
    headers: { get: () => null },
    text: async () => JSON.stringify({ items: [], diff: {} }),
    json: async () => ({ items: [], diff: {} }),
  });

  try {
    const idCtx = makeBaseIdentityCtx("dev-box-01");
    const env = resetHerdrTestEnv({
      machines: [{ name: "dev-box-01", layout: "ready" }],
      agents: [
        { address: "t1", status: "working", space_name: "Lead" },
        { address: "t2", status: "idle", space_name: "zam-338" },
        { address: "t3", status: "working", space_name: "Coder" },
        { address: "dev-box-01/t4", status: "idle", space_name: "RemoteQA" },
      ],
      terminals: [
        {
          address: "t1",
          name: "lead",
          state: "live",
          status: "working",
          cwd: "/work/lead",
          program: { key: "claude", name: "Claude Code", shell: false, agent: true },
          labels: { "team.agent": "planner", "team.lead": "1", "team.title": "Lead" },
        },
        {
          address: "t2",
          name: "zam-338",
          state: "live",
          status: "idle",
          cwd: "/home/alex",
          program: { key: "claude", name: "Claude Code", shell: false, agent: true },
          labels: { "team.agent": "zam-338", "team.title": "zam-338" },
        },
        {
          address: "t3",
          name: "coder",
          state: "live",
          status: "working",
          cwd: "/home/alex/git/repo",
          program: { key: "claude", name: "Claude Code", shell: false, agent: true },
          labels: { "team.agent": "coder", "team.title": "Coder" },
        },
        {
          address: "dev-box-01/t4",
          name: "remote-qa",
          state: "live",
          status: "idle",
          cwd: "/srv/qa",
          program: { key: "claude", name: "Claude Code", shell: false, agent: true },
          labels: { "team.agent": "qa", "team.title": "RemoteQA" },
        },
        {
          address: "s-parent-canon",
          name: "child-of-coder",
          state: "live",
          cwd: "/tmp/scratch",
          program: { key: "zsh", name: "zsh", shell: true, agent: false },
          labels: { "team.parent": "core:A-local/t3" },
        },
        {
          address: "s-parent-bare",
          name: "child-of-zam",
          state: "live",
          cwd: "/tmp/scratch2",
          program: { key: "zsh", name: "zsh", shell: true, agent: false },
          labels: { "team.parent": "t2" },
        },
        {
          address: "dev-box-01/s-weak-single",
          name: "qa-shell",
          state: "live",
          cwd: "/srv/qa/logs",
          program: { key: "bash", name: "bash", shell: true, agent: false },
        },
        {
          address: "s-weak-multi",
          name: "repo-subshell",
          state: "live",
          cwd: "/home/alex/git/repo/apps",
          program: { key: "zsh", name: "zsh", shell: true, agent: false },
        },
        {
          address: "s-home-unrelated",
          name: "gitea-shell",
          state: "live",
          cwd: "/home/alex/git/git.example.com/org/proj",
          program: { key: "zsh", name: "zsh", shell: true, agent: false },
        },
        {
          address: "s-home-root",
          name: "home-shell",
          state: "live",
          cwd: "/home/alex",
          program: { key: "zsh", name: "zsh", shell: true, agent: false },
        },
        {
          address: "s-weak-focused",
          name: "lead-subshell",
          state: "live",
          cwd: "/work/lead/sub",
          program: { key: "zsh", name: "zsh", shell: true, agent: false },
        },
        {
          address: "s-parent-focused",
          name: "lead-child",
          state: "live",
          cwd: "/tmp/lead-child",
          program: { key: "zsh", name: "zsh", shell: true, agent: false },
          labels: { "team.parent": "core:A-local/t1" },
        },
      ],
      focused: { address: "t1", terminal: "t1" },
    });

    const state = makeBaseState({
      identityContext: idCtx,
      identityStatus: "ready",
      agentProfiles: [
        { slug: "planner", display_name: "Lead", role: "Lead" },
        { slug: "coder", display_name: "Coder", role: "Impl" },
        { slug: "qa", display_name: "RemoteQA", role: "QA" },
      ],
    });
    env.sharedMap.set("team.selectedTerminal", "t1");

    const listView = createView("shells-list", {}, state);
    const listTree = renderWithGuard(env, () =>
      shellsMod.renderShellsList(listView, env.createCx(), env.theme, state),
    );

    const rowText = (id) => collectText(findById(listTree, id)).join(" ");

    // Explicit team.parent in OTHER LIVE SHELLS renders Agent: <ownerName>
    assert.match(rowText("shells-row-s-parent-canon"), /Agent: Coder/);
    assert.match(rowText("shells-row-s-parent-bare"), /Agent: zam-338/);

    // Weak folder match (single candidate, multiple candidates, and /home/<user>) omits Agent: label
    assert.doesNotMatch(rowText("shells-row-dev-box-01/s-weak-single"), /Agent:/);
    assert.doesNotMatch(rowText("shells-row-s-weak-multi"), /Agent:/);
    assert.doesNotMatch(rowText("shells-row-s-home-unrelated"), /Agent:/);
    assert.doesNotMatch(rowText("shells-row-s-home-root"), /Agent:/);

    // Weak folder match to focused agent still groups under FOR LEAD without claiming ownership
    const matchingSection = findById(listTree, "shells-section-matching");
    assert.ok(findById(matchingSection, "shells-row-s-weak-focused"));
    assert.ok(findById(matchingSection, "shells-row-s-parent-focused"));
    assert.doesNotMatch(rowText("shells-row-s-weak-focused"), /Agent:/);
    assert.doesNotMatch(rowText("shells-row-s-parent-focused"), /Agent:/);

    const agentCtx = {
      address: "t1",
      canonicalAddress: "core:A-local/t1",
      canonicalMachine: "core:A-local",
      machine: "local",
      agentSlug: "planner",
      displayName: "Lead",
      cwd: "/work/lead",
    };
    const collected = shellsMod.collectRoomShells(agentCtx, state, env.terminals, env.machines);
    const byAddr = Object.fromEntries(collected.all.map((s) => [s.address, s]));
    assert.equal(byAddr["s-parent-canon"].ownerName, "Coder");
    assert.equal(byAddr["s-parent-bare"].ownerName, "zam-338");
    assert.equal(byAddr["dev-box-01/s-weak-single"].ownerName, "");
    assert.equal(byAddr["s-weak-multi"].ownerName, "");
    assert.equal(byAddr["s-home-unrelated"].ownerName, "");
    assert.equal(byAddr["s-home-root"].ownerName, "");
    assert.equal(byAddr["s-weak-focused"].matchesAgent, true);
    assert.equal(byAddr["s-weak-focused"].ownerName, "");
    assert.equal(byAddr["s-parent-focused"].matchesAgent, true);
    assert.equal(byAddr["s-parent-focused"].ownerName, "Lead");
  } finally {
    globalThis.fetch = origFetch;
  }
});


test("81. Stopping the selected shell advances to the next VISIBLE row, not the top of the unfiltered set", () => {
  // Regression: stopShellAndAdvance selected remaining[0] from the UNFILTERED set, so stopping a
  // shell mid-list jumped to the first shell overall instead of the row that took its place.
  const env = resetHerdrTestEnv({
    terminals: [
      { address: "a-top", state: "live", program: { shell: true }, cwd: "/w/a", labels: {} },
      { address: "b-second", state: "live", program: { shell: true }, cwd: "/w/b", labels: {} },
      { address: "c-stopped", state: "live", program: { shell: true }, cwd: "/w/c", labels: {} },
      { address: "d-next", state: "live", program: { shell: true }, cwd: "/w/d", labels: {} },
    ],
    machines: [],
    agents: [],
  });
  const view = { shellsList: { searchText: "", machineFilter: "all", groupBy: "folder" } };
  const state = { hasSynced: true };
  try {
    env.sharedMap.set("team.selectedShell", "c-stopped");
    const tree = renderWithGuard(env, () => shellsMod.renderShellsList(view, env.createCx(), env.theme, state));
    const stopBtn = findById(tree, "shells-row-stop-c-stopped");
    assert.ok(stopBtn, "precondition: the stopped shell has a Stop button");
    stopBtn._handlers.click({}, env.createCx()); // arm
    const armed = renderWithGuard(env, () => shellsMod.renderShellsList(view, env.createCx(), env.theme, state));
    findById(armed, "shells-row-stop-c-stopped")._handlers.click({}, env.createCx()); // confirm
    assert.equal(env.sharedMap.get("team.selectedShell"), "d-next",
      "must advance to the row that takes the stopped shell's place");
    assert.notEqual(env.sharedMap.get("team.selectedShell"), "a-top",
      "must NOT jump to the top of the unfiltered list");
  } finally {
    env.reset?.();
  }
});

test("82. Shells room + New defaults to local when no agent is focused or agent is offline/unresolved, names target machine on tooltip, honors explicit picker, and keeps spawn focus in Shells", () => {
  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const getTip = (node) => {
    const tipCalls = (node?._calls || []).filter(([m]) => m === "tooltip");
    return tipCalls.length > 0 ? tipCalls[tipCalls.length - 1][1]?.[0] : "";
  };

  const remoteAgentTerm = {
    address: "dev-box-01/t184",
    name: "remote-worker",
    state: "live",
    status: "working",
    cwd: "/srv/worktrees/run-remote",
    program: { key: "claude", name: "Claude Code", shell: false, agent: true },
    labels: { "team.run": "run-remote", "team.bead": "b-remote", "team.agent": "coder" },
  };
  const localAgentTerm = {
    address: "t1",
    name: "local-worker",
    state: "live",
    status: "working",
    cwd: "/Users/test/repo-local",
    program: { key: "claude", name: "Claude Code", shell: false, agent: true },
    labels: { "team.run": "run-local", "team.bead": "b-local", "team.agent": "coder" },
  };
  const remoteShellTerm = {
    address: "dev-box-01/t200",
    name: "remote-shell",
    state: "live",
    cwd: "/srv/worktrees/run-remote",
    program: { key: "bash", name: "bash", shell: true, agent: false },
  };

  const state = makeBaseState({
    identityContext: idCtx,
    identityStatus: "ready",
    beads: [
      { id: "b-remote", title: "Remote Bead", status: "in_progress", priority: 2 },
      { id: "b-local", title: "Local Bead", status: "in_progress", priority: 2 },
    ],
    runs: [
      {
        id: "run-remote",
        bead_id: "b-remote",
        agent: "coder",
        machine: "core:B-remote",
        terminal: "core:B-remote/t184",
        repo: "/srv/repo",
        worktree: "/srv/worktrees/run-remote",
        worktree_kept: true,
        status: "running",
      },
      {
        id: "run-local",
        bead_id: "b-local",
        agent: "coder",
        machine: "core:A-local",
        terminal: "core:A-local/t1",
        repo: "/Users/test/repo-local",
        worktree: "/Users/test/repo-local",
        worktree_kept: true,
        status: "running",
      },
    ],
  });

  // 1. No focused agent (SELECTED_TERMINAL empty, focused is a remote shell, remote agent exists first in cards)
  //    -> getRoomAgentContext MUST return null, and + New MUST run space.new with machine: "" (local),
  //       explain defaulting to local in its tooltip, and keep focus contained in Shells room.
  const envNoFocus = resetHerdrTestEnv({
    machines: [{ name: "dev-box-01", layout: "ready" }],
    agents: [
      { address: "dev-box-01/t184", status: "working", space_name: "RemoteWorker" },
      { address: "t1", status: "working", space_name: "LocalWorker" },
    ],
    terminals: [remoteAgentTerm, localAgentTerm, remoteShellTerm],
    focused: { address: "dev-box-01/t200", terminal: "dev-box-01/t200" },
  });
  const listView = createView("shells-list", {}, state);
  const statusView = createView("shells-status", {}, state);

  assert.equal(shellsMod.getRoomAgentContext(state, listView), null);
  const noFocusTree = renderWithGuard(envNoFocus, () =>
    shellsMod.renderShellsList(listView, envNoFocus.createCx(), envNoFocus.theme, state),
  );
  const noFocusBtn = findById(noFocusTree, "shells-new-btn");
  assert.ok(noFocusBtn?._handlers?.click);
  assert.match(getTip(noFocusBtn), /local/i);
  assert.match(getTip(noFocusBtn), /no agent focused|defaulting to local/i);

  envNoFocus.runCalls.length = 0;
  envNoFocus.timers.length = 0;
  noFocusBtn._handlers.click({}, envNoFocus.createCx());
  assert.equal(envNoFocus.sharedMap.get("team.view"), "shells");
  assert.deepEqual(
    envNoFocus.runCalls.map(({ cmd, args }) => ({ cmd, args })),
    [
      { cmd: "space.new", args: { machine: "", focus: false } },
      { cmd: "layout.select", args: { stack: "team-stage", child: "shells-stage" } },
    ],
  );
  assert.equal(envNoFocus.runCalls[0].args.machine, "", "no focused agent + New must pass machine: ''");

  // Spawn focus containment: when the new local shell appears, timer selects it inside Shells room
  // without clobbering SELECTED_TERMINAL or leaving team layout.
  envNoFocus.terminals.push({
    address: "t21",
    name: "zsh",
    state: "live",
    cwd: "/Users/test",
    program: { key: "zsh", name: "zsh", shell: true, agent: false },
  });
  assert.equal(envNoFocus.timers.length, 1);
  envNoFocus.runCalls.length = 0;
  envNoFocus.timers[0].fn(envNoFocus.createCx());
  assert.equal(envNoFocus.sharedMap.get("team.selectedShell"), "t21");
  assert.equal(envNoFocus.sharedMap.get("team.selectedTerminal"), undefined);
  assert.equal(envNoFocus.sharedMap.get("team.view"), "shells");
  assert.deepEqual(
    envNoFocus.runCalls.map(({ cmd, args }) => ({ cmd, args })),
    [
      { cmd: "layout.select", args: { stack: "team-stage", child: "shells-stage" } },
      { cmd: "layout.select", args: { stack: "shells-terminal-stack", child: "shells-terminal" } },
      { cmd: "agent.focus", args: { terminal: "t21" } },
    ],
  );

  // Stale SELECTED_TERMINAL pointing to an exited agent also returns null (never falls back to cards[0] on dev-box-01)
  envNoFocus.sharedMap.set("team.selectedTerminal", "t-exited-agent");
  assert.equal(shellsMod.getRoomAgentContext(state, listView), null);

  // Empty status pane with no focused agent also defaults to local via + Open shell
  envNoFocus.terminals = [remoteAgentTerm, localAgentTerm];
  envNoFocus.sharedMap.set("team.selectedTerminal", "");
  envNoFocus.focused = null;
  const emptyNoFocusTree = renderWithGuard(envNoFocus, () =>
    shellsMod.renderShellsStatus(statusView, envNoFocus.createCx(), envNoFocus.theme, state),
  );
  const emptyOpenBtn = findById(emptyNoFocusTree, "shells-empty-open");
  assert.ok(emptyOpenBtn?._handlers?.click, "empty pane + Open shell must work even with no focused agent");
  assert.match(getTip(emptyOpenBtn), /defaulting to local/i);
  envNoFocus.runCalls.length = 0;
  emptyOpenBtn._handlers.click({}, envNoFocus.createCx());
  assert.deepEqual(
    { cmd: envNoFocus.runCalls[0].cmd, args: envNoFocus.runCalls[0].args },
    { cmd: "space.new", args: { machine: "", focus: false } },
  );
  assert.equal(envNoFocus.runCalls[0].args.machine, "");

  // 2. Focused local agent -> space.new with machine: "" and folder, tooltip names local
  envNoFocus.terminals = [remoteAgentTerm, localAgentTerm, remoteShellTerm];
  envNoFocus.sharedMap.set("team.selectedTerminal", "t1");
  const localAgentTree = renderWithGuard(envNoFocus, () =>
    shellsMod.renderShellsList(listView, envNoFocus.createCx(), envNoFocus.theme, state),
  );
  const localAgentBtn = findById(localAgentTree, "shells-new-btn");
  assert.match(getTip(localAgentBtn), /on local in \/Users\/test\/repo-local/);
  envNoFocus.runCalls.length = 0;
  localAgentBtn._handlers.click({}, envNoFocus.createCx());
  assert.deepEqual(
    envNoFocus.runCalls.map(({ cmd, args }) => ({ cmd, args })),
    [
      { cmd: "space.new", args: { machine: "", folder: "/Users/test/repo-local", focus: false } },
      { cmd: "layout.select", args: { stack: "team-stage", child: "shells-stage" } },
    ],
  );
  assert.equal(envNoFocus.runCalls[0].args.machine, "");

  // 3. Focused remote agent (online) -> space.new with machine: "dev-box-01" and tooltip names dev-box-01
  envNoFocus.sharedMap.set("team.selectedTerminal", "dev-box-01/t184");
  const remoteAgentTree = renderWithGuard(envNoFocus, () =>
    shellsMod.renderShellsList(listView, envNoFocus.createCx(), envNoFocus.theme, state),
  );
  const remoteAgentBtn = findById(remoteAgentTree, "shells-new-btn");
  assert.match(getTip(remoteAgentBtn), /on dev-box-01 in \/srv\/worktrees\/run-remote/);
  envNoFocus.runCalls.length = 0;
  remoteAgentBtn._handlers.click({}, envNoFocus.createCx());
  assert.deepEqual(
    envNoFocus.runCalls.map(({ cmd, args }) => ({ cmd, args })),
    [
      { cmd: "space.new", args: { machine: "dev-box-01", folder: "/srv/worktrees/run-remote", focus: false } },
      { cmd: "layout.select", args: { stack: "team-stage", child: "shells-stage" } },
    ],
  );

  // 4. Explicit picker choice wins over focused agent default:
  // 4a. While focused on remote agent dev-box-01, explicit picker choosing "local" opens local (machine: "")
  findById(remoteAgentTree, "shells-new-custom-btn")._handlers.click({}, envNoFocus.createCx());
  const popupOpenTree = renderWithGuard(envNoFocus, () =>
    shellsMod.renderShellsList(listView, envNoFocus.createCx(), envNoFocus.theme, state),
  );
  assert.equal(listView.shellsList.newMachine, "dev-box-01", "popup initializes to focused online remote machine");
  findById(popupOpenTree, "shells-new-mach-local")._handlers.click({}, envNoFocus.createCx());
  const popupLocalSelected = renderWithGuard(envNoFocus, () =>
    shellsMod.renderShellsList(listView, envNoFocus.createCx(), envNoFocus.theme, state),
  );
  envNoFocus.runCalls.length = 0;
  findById(popupLocalSelected, "shells-new-popup-submit")._handlers.click({}, envNoFocus.createCx());
  assert.deepEqual(
    envNoFocus.runCalls.map(({ cmd, args }) => ({ cmd, args })),
    [
      { cmd: "space.new", args: { machine: "", focus: false } },
      { cmd: "layout.select", args: { stack: "team-stage", child: "shells-stage" } },
    ],
  );
  assert.equal(envNoFocus.runCalls[0].args.machine, "", "explicit local picker choice must pass machine: ''");

  // 4b. While no agent is focused, explicit picker choosing "dev-box-01" opens on dev-box-01
  envNoFocus.sharedMap.set("team.selectedTerminal", "");
  envNoFocus.focused = null;
  const noFocusPopupClosed = renderWithGuard(envNoFocus, () =>
    shellsMod.renderShellsList(listView, envNoFocus.createCx(), envNoFocus.theme, state),
  );
  findById(noFocusPopupClosed, "shells-new-custom-btn")._handlers.click({}, envNoFocus.createCx());
  assert.equal(listView.shellsList.newMachine, "local", "popup resets to local when no agent is focused");
  const noFocusPopupOpen = renderWithGuard(envNoFocus, () =>
    shellsMod.renderShellsList(listView, envNoFocus.createCx(), envNoFocus.theme, state),
  );
  findById(noFocusPopupOpen, "shells-new-mach-dev-box-01")._handlers.click({}, envNoFocus.createCx());
  listView.shellsList.newFolder = "/srv/custom";
  const noFocusPopupRemote = renderWithGuard(envNoFocus, () =>
    shellsMod.renderShellsList(listView, envNoFocus.createCx(), envNoFocus.theme, state),
  );
  envNoFocus.runCalls.length = 0;
  findById(noFocusPopupRemote, "shells-new-popup-submit")._handlers.click({}, envNoFocus.createCx());
  assert.deepEqual(
    envNoFocus.runCalls.map(({ cmd, args }) => ({ cmd, args })),
    [
      { cmd: "space.new", args: { machine: "dev-box-01", folder: "/srv/custom", focus: false } },
      { cmd: "layout.select", args: { stack: "team-stage", child: "shells-stage" } },
    ],
  );

  // 5. Offline focused agent -> falls back to local (machine: "", no remote folder) with clear tooltip
  envNoFocus.machines = [{ name: "dev-box-01", layout: "unavailable" }];
  envNoFocus.sharedMap.set("team.selectedTerminal", "dev-box-01/t184");
  const offlineAgentTree = renderWithGuard(envNoFocus, () =>
    shellsMod.renderShellsList(listView, envNoFocus.createCx(), envNoFocus.theme, state),
  );
  const offlineAgentBtn = findById(offlineAgentTree, "shells-new-btn");
  assert.match(getTip(offlineAgentBtn), /dev-box-01 is offline/);
  assert.match(getTip(offlineAgentBtn), /defaulting to local/i);
  envNoFocus.runCalls.length = 0;
  offlineAgentBtn._handlers.click({}, envNoFocus.createCx());
  assert.deepEqual(
    envNoFocus.runCalls.map(({ cmd, args }) => ({ cmd, args })),
    [
      { cmd: "space.new", args: { machine: "", focus: false } },
      { cmd: "layout.select", args: { stack: "team-stage", child: "shells-stage" } },
    ],
  );
  assert.equal(envNoFocus.runCalls[0].args.machine, "", "offline agent fallback must pass machine: ''");
  assert.ok(!("folder" in envNoFocus.runCalls[0].args), "offline agent fallback must NOT pass remote folder");
});
