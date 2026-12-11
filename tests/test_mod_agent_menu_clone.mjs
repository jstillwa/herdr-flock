import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  clientMod,
  sidebarMod,
  roomMod,
  roomHeaderMod,
  studioMod,
  panelsMod,
  overlayRegistryMod,
  makeBaseIdentityCtx,
  makeBaseState,
  createView,
  renderWithGuard,
  findById,
  collectText,
  assertNonEchoTooltips,
} from "./_mod_test_helpers.mjs";

const menusMod = await import("../herdr/mods/team/views/overlays/menus.js");

async function flushMicrotasks(n = 20) {
  for (let i = 0; i < n; i += 1) {
    await Promise.resolve();
  }
}

function buildSampleFleet() {
  const leadAddr = "dev-box-01/lead-01";
  const workerAddr = "dev-box-01/coder-01";
  const tempAddr = "dev-box-01/temp-01";
  const repo = "/home/user/work/app";
  const profiles = [
    { slug: "orchestrator", display_name: "Floor Lead", role: "Orchestrator", harness: "claude", model: "opus", default_machine: "dev-box-01" },
    { slug: "coder", display_name: "Coder", role: "Implementer", harness: "claude", model: "sonnet", default_machine: "dev-box-01" },
    { slug: "reviewer", display_name: "Reviewer", role: "Reviewer", harness: "codex", model: "gpt-5.3-codex", default_machine: "dev-box-01" },
  ];
  const agents = [
    { address: leadAddr, status: "idle", space_name: "Floor Lead" },
    { address: workerAddr, status: "working", space_name: "Coder" },
    { address: tempAddr, status: "idle", space_name: "Temp QA" },
  ];
  const terminals = [
    {
      address: leadAddr,
      state: "live",
      status: "idle",
      turn: 2,
      cwd: repo,
      labels: {
        "team.agent": "orchestrator",
        "team.lead": "1",
        "team.persistent": "1",
        "team.title": "Floor Lead",
        "team.project": "acme-api",
      },
    },
    {
      address: workerAddr,
      state: "live",
      status: "working",
      turn: 4,
      cwd: "/home/user/work/.herdr-worktrees/acme-101-coder",
      labels: {
        "team.agent": "coder",
        "team.persistent": "1",
        "team.parent": leadAddr,
        "team.bead": "acme-101",
        "team.run": "run-worker-1",
        "team.project": "acme-api",
      },
    },
    {
      address: tempAddr,
      state: "live",
      status: "idle",
      turn: 1,
      cwd: repo,
      labels: {
        "team.agent": "temp-qa-worker",
        "team.temp": "1",
        "team.parent": leadAddr,
        "team.project": "acme-api",
      },
    },
  ];
  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    agentProfiles: profiles,
    teams: [],
    runs: [
      {
        id: "run-lead-1",
        agent: "orchestrator",
        machine: "core:B-remote",
        repo,
        project: "acme-api",
        terminal: "core:B-remote/lead-01",
        status: "running",
      },
      {
        id: "run-worker-1",
        agent: "coder",
        machine: "core:B-remote",
        repo,
        worktree: "/home/user/work/.herdr-worktrees/acme-101-coder",
        bead_id: "acme-101",
        lead_addr: "core:B-remote/lead-01",
        project: "acme-api",
        terminal: "core:B-remote/coder-01",
        status: "running",
        is_temp: false,
      },
    ],
  });
  return { leadAddr, workerAddr, tempAddr, repo, profiles, agents, terminals, state };
}

test("1. Clone agent spawns persistent duplicate on same machine/repo/lead without bead binding and survives closing menu", async () => {
  const { leadAddr, workerAddr, repo, agents, terminals, state } = buildSampleFleet();
  const env = resetHerdrTestEnv({
    agents,
    terminals,
    hcHandler: (args) => {
      if (args[0] === "get" && args[1] === "dev-box-01/coder-clone") {
        return { code: 0, stdout: JSON.stringify({ state: "live", status: "idle" }), stderr: "" };
      }
      return { code: 0, stdout: "{}", stderr: "" };
    },
  });

  const client = new clientMod.TeamClient();
  Object.assign(client.state, state);
  const hostCx = env.createCx();
  const bgLoopPromise = client._runBgLoop(hostCx);

  try {
    const cliCalls = [];
    let resolveSpawn;
    client.runTeamCli = (args) => {
      cliCalls.push(args);
      if (args[0] === "spawn") {
        return new Promise((resolve) => {
          resolveSpawn = resolve;
        });
      }
      if (args[0] === "send") {
        return Promise.resolve({ ok: true, code: 0, data: { queued: false } });
      }
      return Promise.resolve({ ok: true, code: 0, data: {} });
    };

    const sbView = createView("sidebar", {}, client.state, { clientInstance: client });
    const sbTree = renderWithGuard(env, () =>
      sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, client.snapshot()),
    );
    const workerCard = findById(sbTree, `team-agent-card-${workerAddr}`);
    assert.ok(workerCard?._handlers?.["mouse_down:right"]);
    workerCard._handlers["mouse_down:right"]({}, env.createCx());
    assert.equal(env.openOverlayCalls.length, 1);

    const menuProps = { ...env.openOverlayCalls[0].props, overlay: "ov-clone-agent-menu" };
    env.props = menuProps;
    const menuView = createView("overlay", menuProps, client.state, { clientInstance: client });
    const menuTree = renderWithGuard(env, () =>
      panelsMod.renderOverlay(menuView, env.createCx(), env.theme, client.snapshot()),
    );
    assertNonEchoTooltips(menuTree, "agent-menu-worker");

    const cloneRow = findById(menuTree, "ov-agent-menu-clone");
    assert.ok(cloneRow?._handlers?.click, "Clone agent row should appear for profile-backed worker");
    assert.equal(findById(menuTree, "ov-agent-menu-clone-team"), null, "Clone team must NOT appear on non-lead worker");

    const doomedMenuCx = {
      ...env.createCx(),
      spawn() {
        throw new Error("overlay spawn must NOT be used when host bgLoop is active");
      },
    };
    cloneRow._handlers.click({}, doomedMenuCx);

    // Menu closes immediately while spawn runs detached on host bgLoop
    assert.equal(env.closeOverlayCalls.length, 1);
    assert.equal(env.closeOverlayCalls[0].id, "ov-clone-agent-menu");

    await Promise.resolve();
    assert.equal(typeof resolveSpawn, "function");
    const spawnArgs = cliCalls[0];
    assert.equal(spawnArgs[0], "spawn");
    assert.equal(spawnArgs[1], "coder");
    assert.ok(spawnArgs.includes("--persistent"));
    assert.equal(spawnArgs[spawnArgs.indexOf("--on") + 1], "dev-box-01");
    assert.equal(spawnArgs[spawnArgs.indexOf("--repo") + 1], repo);
    assert.equal(spawnArgs[spawnArgs.indexOf("--lead") + 1], leadAddr);
    assert.equal(spawnArgs[spawnArgs.indexOf("--parent") + 1], leadAddr);
    assert.equal(spawnArgs[spawnArgs.indexOf("--project") + 1], "acme-api");
    assert.ok(!spawnArgs.includes("acme-101"), "Clone agent must NOT copy bead binding");
    assert.ok(!spawnArgs.includes("--no-worktree"));

    resolveSpawn({
      ok: true,
      code: 0,
      data: {
        terminal: "dev-box-01/coder-clone",
        run: { id: "run-coder-2", terminal: "dev-box-01/coder-clone", agent: "coder" },
      },
    });
    await flushMicrotasks();
    await env.flushSpawns();

    assert.ok(cliCalls.some((c) => c[0] === "send"), "Lead should be notified of cloned teammate");
    assert.ok(
      env.notifyCalls.some((n) => n.level === "success" && n.title.includes("coder")),
      `expected success toast for cloned agent, got ${JSON.stringify(env.notifyCalls)}`,
    );

    // Failure path emits notifyOnError toast even after menu closed
    env.notifyCalls.length = 0;
    client.runTeamCli = async (args) => {
      if (args[0] === "spawn") return { ok: false, code: 1, error: "quota reached" };
      return { ok: true, code: 0, data: {} };
    };
    menusMod.runCloneAgent(menuView, doomedMenuCx, menuProps.target, { state: client.state, ovId: null });
    await flushMicrotasks();
    await env.flushSpawns();
    assert.ok(
      env.notifyCalls.some((n) => n.level === "error" && n.body.includes("quota reached")),
      `expected error toast after detached spawn failure, got ${JSON.stringify(env.notifyCalls)}`,
    );

    // Standalone Lead clone passes --as-lead without --lead/--parent; standalone worker passes neither
    cliCalls.length = 0;
    client.runTeamCli = async (args) => {
      cliCalls.push(args);
      return { ok: true, code: 0, data: { terminal: "dev-box-01/cloned-lead", run: { id: "run-l2" } } };
    };
    menusMod.runCloneAgent(menuView, doomedMenuCx, {
      address: leadAddr,
      displayName: "Floor Lead",
      agentSlug: "orchestrator",
      isLead: true,
      machine: "dev-box-01",
      repo,
      project: "acme-api",
    }, { state: client.state, ovId: null });
    await flushMicrotasks();
    await env.flushSpawns();
    assert.ok(cliCalls[0].includes("--as-lead"));
    assert.ok(!cliCalls[0].includes("--lead"));
    assert.ok(!cliCalls[0].includes("--parent"));

    cliCalls.length = 0;
    menusMod.runCloneAgent(menuView, doomedMenuCx, {
      address: "dev-box-01/solo-coder",
      displayName: "Solo Coder",
      agentSlug: "coder",
      isLead: false,
      machine: "dev-box-01",
      repo,
    }, { state: client.state, ovId: null });
    await flushMicrotasks();
    await env.flushSpawns();
    assert.ok(!cliCalls[0].includes("--as-lead"));
    assert.ok(!cliCalls[0].includes("--lead"));
    assert.ok(!cliCalls[0].includes("--parent"));
  } finally {
    client.stopBgLoop();
    await bgLoopPromise;
  }
});

test("2. Clone team saves <lead>-copy preset with profile-backed members only, does NOT spawn, handles collisions, and opens Studio > Teams", async () => {
  const { leadAddr, repo, agents, terminals, state } = buildSampleFleet();
  const env = resetHerdrTestEnv({ agents, terminals });
  const client = new clientMod.TeamClient();
  Object.assign(client.state, state);
  const hostCx = env.createCx();
  const bgLoopPromise = client._runBgLoop(hostCx);

  try {
    const cliCalls = [];
    const savedPresets = [];
    client.runTeamCli = async (args) => {
      cliCalls.push(args);
      return { ok: true, code: 0, data: {} };
    };
    client.saveTeamPreset = async (payload) => {
      savedPresets.push(payload);
      const saved = { ...payload, yaml: `slug: ${payload.slug}\n` };
      client.state.teams = [...(client.state.teams || []), saved];
      return saved;
    };

    const sbView = createView("sidebar", {}, client.state, { clientInstance: client });
    const sbTree = renderWithGuard(env, () =>
      sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, client.snapshot()),
    );
    const leadCard = findById(sbTree, `team-agent-card-${leadAddr}`);
    leadCard._handlers["mouse_down:right"]({}, env.createCx());
    assert.equal(env.openOverlayCalls.length, 1);

    const menuProps = { ...env.openOverlayCalls[0].props, overlay: "ov-clone-team-menu" };
    env.props = menuProps;
    const menuView = createView("overlay", menuProps, client.state, { clientInstance: client });
    const menuTree = renderWithGuard(env, () =>
      panelsMod.renderOverlay(menuView, env.createCx(), env.theme, client.snapshot()),
    );
    assertNonEchoTooltips(menuTree, "agent-menu-lead-with-kids");

    const cloneTeamRow = findById(menuTree, "ov-agent-menu-clone-team");
    assert.ok(cloneTeamRow?._handlers?.click, "Clone team to preset row should appear on Lead with children");
    assert.deepEqual(collectText(cloneTeamRow), ["Clone team to preset"]);
    const teamIds = menusMod
      .getVisibleMenuItems("team", menuProps.target, { teamChildren: menuProps.teamChildren, state: client.state })
      .map((it) => it.id);
    assert.ok(
      teamIds.indexOf("ov-agent-menu-clone-team") < teamIds.indexOf("ov-agent-menu-team-conclude"),
      `Clone team to preset should appear before Send /conclude-task to team, got ${JSON.stringify(teamIds)}`,
    );

    const doomedMenuCx = {
      ...env.createCx(),
      spawn() {
        throw new Error("overlay spawn must NOT be used when host bgLoop is active");
      },
    };
    cloneTeamRow._handlers.click({}, doomedMenuCx);

    assert.equal(env.closeOverlayCalls.length, 1);
    assert.equal(env.closeOverlayCalls[0].id, "ov-clone-team-menu");
    await flushMicrotasks();
    await env.flushSpawns();

    assert.equal(cliCalls.length, 0, "Clone team must NOT run any team spawn CLI commands");
    assert.equal(savedPresets.length, 1);
    const preset1 = savedPresets[0];
    assert.equal(preset1.slug, "orchestrator-copy");
    assert.equal(preset1.launch_mode, "team");
    assert.equal(preset1.lead, "orchestrator");
    assert.equal(preset1.default_machine, "dev-box-01");
    assert.equal(preset1.project, "acme-api");
    assert.equal(preset1.repo, repo);
    assert.deepEqual(preset1.members, [
      { agent: "orchestrator", role: "Orchestrator", count: 1, auto_spawn: true, machine: "dev-box-01", prompt: "" },
      { agent: "coder", role: "Implementer", count: 1, auto_spawn: true, machine: "dev-box-01", prompt: "" },
    ]);
    assert.equal(env.sharedMap.get("team.view"), "agents");
    assert.equal(env.sharedMap.get("team.studioTab"), "teams");
    assert.equal(env.sharedMap.get("team.studioSelectTeam"), "orchestrator-copy");
    assert.ok(
      env.runCalls.some((c) => c.cmd === "layout.select" && c.args?.child === "panel-stage"),
      "expected layout.select to switch to panel-stage",
    );
    assert.ok(
      env.notifyCalls.some((n) => n.level === "success" && n.body.includes("orchestrator-copy")),
      `expected success toast, got ${JSON.stringify(env.notifyCalls)}`,
    );

    // Render Studio > Teams and verify newly cloned preset loads into editor
    const studioView = createView("panel", {}, client.state, { clientInstance: client });
    renderWithGuard(env, () =>
      studioMod.renderAgentsStudio(studioView, env.createCx(), env.theme, client.snapshot()),
    );
    await env.flushSpawns();
    assert.equal(studioView.studio.teamSlug, "orchestrator-copy");

    // Collision fallback: -copy exists -> -copy-2, then -copy-3, mentions collision in toast
    env.notifyCalls.length = 0;
    menusMod.runCloneTeam(menuView, doomedMenuCx, menuProps.target, {
      state: client.state,
      teamChildren: menuProps.teamChildren,
      ovId: null,
    });
    await flushMicrotasks();
    await env.flushSpawns();
    assert.equal(savedPresets[1].slug, "orchestrator-copy-2");
    assert.ok(
      env.notifyCalls.some((n) => n.body.includes("orchestrator-copy-2") && n.body.includes("already existed")),
      `expected collision explanation in toast, got ${JSON.stringify(env.notifyCalls)}`,
    );

    menusMod.runCloneTeam(menuView, doomedMenuCx, menuProps.target, {
      state: client.state,
      teamChildren: menuProps.teamChildren,
      ovId: null,
    });
    await flushMicrotasks();
    await env.flushSpawns();
    assert.equal(savedPresets[2].slug, "orchestrator-copy-3");

    // Clone team error emits notifyOnError even after menu closed
    env.notifyCalls.length = 0;
    client.saveTeamPreset = async () => {
      throw new Error("hub save failed");
    };
    menusMod.runCloneTeam(menuView, doomedMenuCx, menuProps.target, {
      state: client.state,
      teamChildren: menuProps.teamChildren,
      ovId: null,
    });
    await flushMicrotasks();
    await env.flushSpawns();
    assert.ok(
      env.notifyCalls.some((n) => n.level === "error" && n.body.includes("hub save failed")),
      `expected error toast on saveTeamPreset failure, got ${JSON.stringify(env.notifyCalls)}`,
    );

    // Long slug collision preserves <= 32 chars and valid ^[a-z0-9-]{1,32}$
    const longSlug = "very-long-orchestrator-profile-name";
    const col1 = menusMod.resolveUniqueTeamCloneSlug(longSlug, []);
    assert.ok(/^[a-z0-9-]{1,32}$/.test(col1.slug), `invalid slug: ${col1.slug}`);
    assert.ok(col1.slug.endsWith("-copy"));
    const col2 = menusMod.resolveUniqueTeamCloneSlug(longSlug, [{ slug: col1.slug }]);
    assert.ok(/^[a-z0-9-]{1,32}$/.test(col2.slug), `invalid collision slug: ${col2.slug}`);
    assert.ok(col2.slug.endsWith("-copy-2"));
  } finally {
    client.stopBgLoop();
    await bgLoopPromise;
  }
});

test("3. Menu visibility rules and extensible registry add rows without touching renderer", () => {
  const env = resetHerdrTestEnv({});
  const state = makeBaseState({
    agentProfiles: [
      { slug: "orchestrator", display_name: "Lead", role: "Orchestrator" },
      { slug: "coder", display_name: "Coder", role: "Implementer" },
    ],
  });

  // 3a. Lead with 0 children: Clone agent shown, Clone team hidden
  const leadNoKidsProps = {
    role: "overlay",
    overlay: "ov-vis-1",
    overlayKind: "agent-menu",
    target: { address: "local/t1", displayName: "Lead", agentSlug: "orchestrator", isLead: true, machine: "local" },
    teamChildren: [],
  };
  env.props = leadNoKidsProps;
  const v1 = createView("overlay", leadNoKidsProps, state);
  const t1 = renderWithGuard(env, () => panelsMod.renderOverlay(v1, env.createCx(), env.theme, state));
  assert.ok(findById(t1, "ov-agent-menu-clone"));
  assert.equal(findById(t1, "ov-agent-menu-clone-team"), null);

  // 3b. Unlinked / temp agent (not in agentProfiles): Clone agent hidden
  const tempProps = {
    role: "overlay",
    overlay: "ov-vis-2",
    overlayKind: "agent-menu",
    target: { address: "local/t2", displayName: "Temp", agentSlug: "temp-adhoc", isLead: false, isTemp: true, machine: "local" },
    teamChildren: [],
  };
  env.props = tempProps;
  const v2 = createView("overlay", tempProps, state);
  const t2 = renderWithGuard(env, () => panelsMod.renderOverlay(v2, env.createCx(), env.theme, state));
  assert.equal(findById(t2, "ov-agent-menu-clone"), null);
  assert.equal(findById(t2, "ov-agent-menu-clone-team"), null);

  // 3c. Register custom items in agent, team, and bulk sections without touching renderer
  const customCalls = [];
  const unregisterAgent = menusMod.registerAgentMenuItem({
    id: "ov-agent-menu-custom-probe",
    label: "Custom agent action",
    section: "agent",
    when: (target) => target.agentSlug === "orchestrator",
    run: (_view, _cx, target) => customCalls.push({ kind: "agent", addr: target.address }),
  });
  const unregisterTeam = menusMod.registerAgentMenuItem({
    id: "ov-agent-menu-custom-team-probe",
    label: "Custom team action",
    section: "team",
    when: (target) => Boolean(target.isLead),
    run: (_view, _cx, target) => customCalls.push({ kind: "team", addr: target.address }),
  });
  const unregisterBulk = menusMod.registerAgentMenuItem({
    id: "ov-bulk-agent-menu-custom-probe",
    label: "Custom bulk action",
    section: "bulk",
    when: (targets) => Array.isArray(targets) && targets.length >= 2,
    run: (_view, _cx, targets) => customCalls.push({ kind: "bulk", count: targets.length }),
  });

  try {
    env.props = leadNoKidsProps;
    const tCustomLead = renderWithGuard(env, () => panelsMod.renderOverlay(v1, env.createCx(), env.theme, state));
    assertNonEchoTooltips(tCustomLead, "agent-menu-custom");
    const customAgentRow = findById(tCustomLead, "ov-agent-menu-custom-probe");
    const customTeamRow = findById(tCustomLead, "ov-agent-menu-custom-team-probe");
    assert.ok(customAgentRow?._handlers?.click);
    assert.ok(customTeamRow?._handlers?.click);
    assert.deepEqual(collectText(customAgentRow), ["Custom agent action"]);
    customAgentRow._handlers.click({}, env.createCx());
    customTeamRow._handlers.click({}, env.createCx());

    // Hidden when `when` returns false
    env.props = tempProps;
    const tCustomTemp = renderWithGuard(env, () => panelsMod.renderOverlay(v2, env.createCx(), env.theme, state));
    assert.equal(findById(tCustomTemp, "ov-agent-menu-custom-probe"), null);

    // Bulk section custom item
    const bulkProps = {
      role: "overlay",
      overlay: "ov-vis-bulk",
      overlayKind: "agent-bulk-menu",
      targets: [
        { address: "local/t1", displayName: "Lead" },
        { address: "local/t2", displayName: "Coder" },
      ],
    };
    env.props = bulkProps;
    const vBulk = createView("overlay", bulkProps, state);
    const tBulk = renderWithGuard(env, () => panelsMod.renderOverlay(vBulk, env.createCx(), env.theme, state));
    assertNonEchoTooltips(tBulk, "bulk-menu-custom");
    const customBulkRow = findById(tBulk, "ov-bulk-agent-menu-custom-probe");
    assert.ok(customBulkRow?._handlers?.click);
    customBulkRow._handlers.click({}, env.createCx());

    assert.deepEqual(customCalls, [
      { kind: "agent", addr: "local/t1" },
      { kind: "team", addr: "local/t1" },
      { kind: "bulk", count: 2 },
    ]);
  } finally {
    unregisterAgent();
    unregisterTeam();
    unregisterBulk();
  }
});

test("4. Room header and drawer agent card open agent-menu on right-click while Shepherd header ignores it", () => {
  const { leadAddr, workerAddr, agents, terminals, state } = buildSampleFleet();

  // 4a. Focused Lead in Room: right-clicking header and linked drawer agent card opens agent-menu with teamChildren
  const envLead = resetHerdrTestEnv({
    agents,
    terminals,
    focused: { agent: leadAddr, terminal: leadAddr },
  });
  const hdrView = createView("room-header", {}, state);
  const hdrTree = renderWithGuard(envLead, () =>
    roomHeaderMod.renderRoomHeader(hdrView, envLead.createCx(), envLead.theme, state),
  );
  const headerEl = findById(hdrTree, "team-room-header");
  assert.ok(headerEl?._handlers?.["mouse_down:right"], "Room header missing right-click handler");
  const rCx1 = envLead.createCx();
  headerEl._handlers["mouse_down:right"]({}, rCx1);
  assert.equal(rCx1.stopped, true);
  assert.equal(envLead.openOverlayCalls.length, 1);
  assert.equal(envLead.openOverlayCalls[0].props.overlayKind, "agent-menu");
  assert.equal(envLead.openOverlayCalls[0].props.target.address, leadAddr);
  assert.equal(envLead.openOverlayCalls[0].props.target.isLead, true);
  assert.equal(envLead.openOverlayCalls[0].props.teamChildren.length, 2);

  envLead.sharedMap.set("team.drawerTab", "agent");
  const drwView = createView("room-drawer", {}, state);
  const drwTree = renderWithGuard(envLead, () =>
    roomMod.renderRoomDrawer(drwView, envLead.createCx(), envLead.theme, state),
  );
  const linkedCard = findById(drwTree, "room-drawer-agent-linked-banner");
  assert.ok(linkedCard?._handlers?.["mouse_down:right"], "Linked drawer agent card missing right-click handler");
  linkedCard._handlers["mouse_down:right"]({}, envLead.createCx());
  assert.equal(envLead.openOverlayCalls.length, 2);
  assert.equal(envLead.openOverlayCalls[1].props.overlayKind, "agent-menu");
  assert.equal(envLead.openOverlayCalls[1].props.target.address, leadAddr);

  // 4b. Unlinked terminal in Room drawer opens agent-menu on right-click of identity card
  const unlinkedAddr = "dev-box-01/plain-claude";
  const envUnlinked = resetHerdrTestEnv({
    terminals: [
      ...terminals,
      { address: unlinkedAddr, state: "live", status: "idle", cwd: "/tmp/proj", program: { key: "claude", name: "Claude" } },
    ],
    focused: { agent: unlinkedAddr, terminal: unlinkedAddr },
  });
  envUnlinked.sharedMap.set("team.drawerTab", "agent");
  const drwUnlinked = createView("room-drawer", {}, state);
  const drwUnlinkedTree = renderWithGuard(envUnlinked, () =>
    roomMod.renderRoomDrawer(drwUnlinked, envUnlinked.createCx(), envUnlinked.theme, state),
  );
  const idCard = findById(drwUnlinkedTree, "room-drawer-agent-identity-card");
  assert.ok(idCard?._handlers?.["mouse_down:right"], "Unlinked drawer identity card missing right-click handler");
  idCard._handlers["mouse_down:right"]({}, envUnlinked.createCx());
  assert.equal(envUnlinked.openOverlayCalls.length, 1);
  assert.equal(envUnlinked.openOverlayCalls[0].props.overlayKind, "agent-menu");
  assert.equal(envUnlinked.openOverlayCalls[0].props.target.address, unlinkedAddr);

  // 4c. Shepherd in Room header does NOT attach agent-menu right-click
  const shepAddr = "dev-box-01/shepherd";
  const envShep = resetHerdrTestEnv({
    terminals: [{ address: shepAddr, state: "live", status: "idle", labels: { "team.shepherd": "1" } }],
    focused: { agent: shepAddr, terminal: shepAddr },
  });
  const shepHdrView = createView("room-header", {}, state);
  const shepHdrTree = renderWithGuard(envShep, () =>
    roomHeaderMod.renderRoomHeader(shepHdrView, envShep.createCx(), envShep.theme, state),
  );
  const shepHeaderEl = findById(shepHdrTree, "team-room-header");
  assert.equal(shepHeaderEl?._handlers?.["mouse_down:right"], undefined);
});
