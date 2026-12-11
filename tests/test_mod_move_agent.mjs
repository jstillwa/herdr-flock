import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  clientMod,
  sidebarMod,
  panelsMod,
  makeBaseIdentityCtx,
  makeBaseState,
  createView,
  renderWithGuard,
  findById,
  collectText,
  assertNonEchoTooltips,
} from "./_mod_test_helpers.mjs";

const helpersMod = await import("../herdr/mods/team/views/helpers.js");
const menusMod = await import("../herdr/mods/team/views/overlays/menus.js");
const moveAgentMod = await import("../herdr/mods/team/views/overlays/move_agent.js");

async function flushMicrotasks(n = 25) {
  for (let i = 0; i < n; i += 1) {
    await Promise.resolve();
  }
}

function buildMoveTestFleet({ workerStatus = "working", leadStatus = "idle" } = {}) {
  const leadAddr = "dev-box-01/lead-01";
  const leadCanon = "core:B-remote/lead-01";
  const workerAddr = "dev-box-01/coder-01";
  const workerCanon = "core:B-remote/coder-01";
  const repoRemote = "/home/dev/work/acme-api";
  const repoLocal = "/Users/dev/work/acme-api";
  const workerWt = "/home/dev/work/.herdr-worktrees/acme-101-coder";

  const profiles = [
    {
      slug: "orchestrator",
      display_name: "Floor Lead",
      role: "Orchestrator",
      harness: "claude",
      model: "opus",
      thinking: "medium",
      default_machine: "dev-box-01",
    },
    {
      slug: "coder",
      display_name: "Coder",
      role: "Implementer",
      harness: "claude",
      model: "sonnet",
      thinking: "high",
      default_machine: "dev-box-01",
    },
  ];
  const agents = [
    { address: leadAddr, status: leadStatus, space_name: "Floor Lead" },
    { address: workerAddr, status: workerStatus, space_name: "Coder" },
  ];
  const terminals = [
    {
      address: leadAddr,
      state: "live",
      status: leadStatus,
      turn: 2,
      cwd: repoRemote,
      labels: {
        "team.agent": "orchestrator",
        "team.lead": "1",
        "team.persistent": "1",
        "team.title": "Floor Lead",
        "team.project": "acme-api",
        "team.harness": "claude",
        "team.model": "opus",
      },
    },
    {
      address: workerAddr,
      state: "live",
      status: workerStatus,
      turn: 4,
      cwd: workerWt,
      labels: {
        "team.agent": "coder",
        "team.persistent": "1",
        "team.parent": leadCanon,
        "team.bead": "acme-101",
        "team.run": "run-worker-1",
        "team.project": "acme-api",
        "team.harness": "claude",
        "team.model": "sonnet",
      },
    },
  ];
  const runs = [
    {
      id: "run-lead-1",
      agent: "orchestrator",
      machine: "core:B-remote",
      repo: repoRemote,
      project: "acme-api",
      terminal: leadCanon,
      status: "running",
      harness: "claude",
      model: "opus",
      thinking: "medium",
      is_temp: false,
    },
    {
      id: "run-worker-1",
      agent: "coder",
      machine: "core:B-remote",
      repo: repoRemote,
      worktree: workerWt,
      bead_id: "acme-101",
      lead_addr: leadCanon,
      project: "acme-api",
      terminal: workerCanon,
      status: "running",
      harness: "claude",
      model: "sonnet",
      thinking: "high",
      is_temp: false,
    },
  ];
  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    agentProfiles: profiles,
    teams: [],
    runs,
    beads: [
      { id: "acme-101", title: "Move command support", status: "in_progress", labels: ["project:acme-api"] },
    ],
    config: {
      default_machine: "local",
      default_repo: repoLocal,
      repos: {
        local: repoLocal,
        "dev-box-01": repoRemote,
      },
    },
  });
  return {
    leadAddr,
    leadCanon,
    workerAddr,
    workerCanon,
    repoRemote,
    repoLocal,
    workerWt,
    profiles,
    agents,
    terminals,
    state,
  };
}

test("1. Menu visibility, buildTargetFromCard.isShepherd, and estimateAgentMenuHeight rules", () => {
  const env = resetHerdrTestEnv({});
  const state = makeBaseState({
    agentProfiles: [
      { slug: "orchestrator", display_name: "Lead", role: "Orchestrator" },
      { slug: "coder", display_name: "Coder", role: "Implementer" },
    ],
  });

  // buildTargetFromCard exposes isShepherd, cwd, and oscStatus
  const shepTarget = helpersMod.buildTargetFromCard({
    address: "local/shep",
    labels: { "team.shepherd": "1", "team.agent": "shepherd" },
    cwd: "/work/repo",
    oscStatus: "idle",
  });
  assert.equal(shepTarget.isShepherd, true);
  assert.equal(shepTarget.cwd, "/work/repo");
  assert.equal(shepTarget.oscStatus, "idle");

  const normalTarget = helpersMod.buildTargetFromCard({
    address: "local/coder-1",
    agentSlug: "coder",
    labels: { "team.agent": "coder" },
    cwd: "/work/wt",
    oscStatus: "working",
  });
  assert.equal(normalTarget.isShepherd, false);

  // 1a. Managed worker: Move to host..., Switch harness..., Restart & resume... shown; Move team to host... hidden
  const workerProps = {
    role: "overlay",
    overlay: "ov-m-worker",
    overlayKind: "agent-menu",
    target: normalTarget,
    teamChildren: [],
  };
  env.props = workerProps;
  const vWorker = createView("overlay", workerProps, state);
  const tWorker = renderWithGuard(env, () => panelsMod.renderOverlay(vWorker, env.createCx(), env.theme, state));
  assertNonEchoTooltips(tWorker, "agent-menu-move-worker");
  assert.ok(findById(tWorker, "ov-agent-menu-move"), "Move to host... should appear for managed worker");
  assert.ok(findById(tWorker, "ov-agent-menu-switch"), "Switch harness... should appear for managed worker");
  assert.ok(findById(tWorker, "ov-agent-menu-resume"), "Restart & resume... should appear for managed worker");
  assert.equal(findById(tWorker, "ov-agent-menu-move-team"), null);

  // 1b. Lead with 0 children: Move to host... shown; Move team to host... hidden
  const leadNoKids = {
    address: "local/lead-0",
    displayName: "Lead",
    agentSlug: "orchestrator",
    isLead: true,
    hasExplicitAgent: true,
    machine: "local",
  };
  const leadNoKidsProps = {
    role: "overlay",
    overlay: "ov-m-lead-0",
    overlayKind: "agent-menu",
    target: leadNoKids,
    teamChildren: [],
  };
  env.props = leadNoKidsProps;
  const vLead0 = createView("overlay", leadNoKidsProps, state);
  const tLead0 = renderWithGuard(env, () => panelsMod.renderOverlay(vLead0, env.createCx(), env.theme, state));
  assert.ok(findById(tLead0, "ov-agent-menu-move"));
  assert.equal(findById(tLead0, "ov-agent-menu-move-team"), null);

  // 1c. Lead with children: BOTH Move to host... and Move team to host... shown
  const kids = [{ address: "local/coder-1", displayName: "Coder", agentSlug: "coder" }];
  const leadWithKidsProps = {
    role: "overlay",
    overlay: "ov-m-lead-1",
    overlayKind: "agent-menu",
    target: leadNoKids,
    teamChildren: kids,
  };
  env.props = leadWithKidsProps;
  const vLead1 = createView("overlay", leadWithKidsProps, state);
  const tLead1 = renderWithGuard(env, () => panelsMod.renderOverlay(vLead1, env.createCx(), env.theme, state));
  assertNonEchoTooltips(tLead1, "agent-menu-move-lead-kids");
  assert.ok(findById(tLead1, "ov-agent-menu-move"));
  assert.ok(findById(tLead1, "ov-agent-menu-move-team"));

  // Height increases by 26px when Move team to host... is added
  const hNoKids = menusMod.estimateAgentMenuHeight(leadNoKids, [], state);
  const hWithKids = menusMod.estimateAgentMenuHeight(leadNoKids, kids, state);
  assert.ok(hWithKids > hNoKids);
  const visibleAgent = menusMod.getVisibleMenuItems("agent", leadNoKids, { teamChildren: kids, state });
  const visibleTeam = menusMod.getVisibleMenuItems("team", leadNoKids, { teamChildren: kids, state });
  assert.ok(visibleAgent.some((i) => i.id === "ov-agent-menu-move"));
  assert.ok(visibleTeam.some((i) => i.id === "ov-agent-menu-move-team"));
  assert.equal(
    hWithKids,
    24 + 40 + 3 * 7 + 18 + (visibleAgent.length + visibleTeam.length) * 26,
  );

  // 1d. Excluded: Orphaned Lead (allows Restart & resume... only), Shepherd, and unlinked terminal
  const orphanedLeadTarget = { address: "local/dead", isLead: true, isOrphanedLead: true, hasExplicitAgent: true };
  const pOrph = { role: "overlay", overlay: "ov-ex-orph", overlayKind: "agent-menu", target: orphanedLeadTarget, teamChildren: kids };
  env.props = pOrph;
  const vOrph = createView("overlay", pOrph, state);
  const tOrph = renderWithGuard(env, () => panelsMod.renderOverlay(vOrph, env.createCx(), env.theme, state));
  assert.equal(findById(tOrph, "ov-agent-menu-move"), null, "orphaned lead must NOT show Move to host...");
  assert.equal(findById(tOrph, "ov-agent-menu-switch"), null, "orphaned lead must NOT show Switch harness...");
  assert.equal(findById(tOrph, "ov-agent-menu-move-team"), null, "orphaned lead must NOT show Move team to host...");
  assert.ok(findById(tOrph, "ov-agent-menu-resume"), "orphaned lead MUST show Restart & resume...");

  const excludedTargets = [
    { name: "shepherd", target: shepTarget, kids: [] },
    { name: "unlinked terminal", target: { address: "local/plain", hasExplicitAgent: false }, kids: [] },
  ];
  for (const { name, target, kids: tkids } of excludedTargets) {
    const pEx = { role: "overlay", overlay: `ov-ex-${name}`, overlayKind: "agent-menu", target, teamChildren: tkids };
    env.props = pEx;
    const vEx = createView("overlay", pEx, state);
    const tEx = renderWithGuard(env, () => panelsMod.renderOverlay(vEx, env.createCx(), env.theme, state));
    assert.equal(findById(tEx, "ov-agent-menu-move"), null, `${name} must NOT show Move to host...`);
    assert.equal(findById(tEx, "ov-agent-menu-switch"), null, `${name} must NOT show Switch harness...`);
    assert.equal(findById(tEx, "ov-agent-menu-resume"), null, `${name} must NOT show Restart & resume...`);
    assert.equal(findById(tEx, "ov-agent-menu-move-team"), null, `${name} must NOT show Move team to host...`);
  }
});

test("2. Right-click Move to host... opens move-agent dialog, checks defaults, working toggle, overrides, and submits cleanly", async () => {
  const {
    workerAddr,
    workerCanon,
    repoLocal,
    workerWt,
    agents,
    terminals,
    state,
  } = buildMoveTestFleet({ workerStatus: "working" });
  const newWorkerAddr = "t-moved-coder";
  const newWorkerCanon = "core:A-local/t-moved-coder";
  const cliCalls = [];
  let refreshCount = 0;

  const env = resetHerdrTestEnv({
    agents,
    terminals,
    machines: [{ name: "dev-box-01", layout: "ready" }],
    hcImpl: async (args) => {
      if (args[0] === "get" && args[1] === newWorkerAddr) {
        return { code: 0, stdout: JSON.stringify({ state: "live", status: "idle" }), stderr: "" };
      }
      return { code: 0, stdout: "{}", stderr: "" };
    },
  });

  const client = new clientMod.TeamClient();
  Object.assign(client.state, state);
  Object.assign(client.config, state.config);
  const hostCx = env.createCx();
  const bgLoopPromise = client._runBgLoop(hostCx);

  try {
    client.listHarnessModels = async () => ({ ok: true, data: { models: [{ id: "gpt-5.3-codex", label: "GPT-5.3 Codex" }] } });
    client.runTeamCli = async (args) => {
      cliCalls.push(args);
      return {
        ok: true,
        code: 0,
        data: {
          ok: true,
          team: false,
          terminal: newWorkerCanon,
          destination: { terminal: newWorkerCanon, machine: "core:A-local", mode: "native" },
          run: { id: "run-worker-2", terminal: newWorkerCanon, agent: "coder" },
        },
      };
    };

    // 2a. Right-click worker card -> Move to host...
    const sbView = createView("sidebar", {}, client.state, { clientInstance: client });
    const sbTree = renderWithGuard(env, () =>
      sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, client.snapshot()),
    );
    const workerCard = findById(sbTree, `team-agent-card-${workerAddr}`);
    assert.ok(workerCard?._handlers?.["mouse_down:right"]);
    workerCard._handlers["mouse_down:right"]({}, env.createCx());
    assert.equal(env.openOverlayCalls.length, 1);

    const menuProps = { ...env.openOverlayCalls[0].props, overlay: "ov-agent-menu-1" };
    env.props = menuProps;
    const menuView = createView("overlay", menuProps, client.state, { clientInstance: client });
    const menuTree = renderWithGuard(env, () =>
      panelsMod.renderOverlay(menuView, env.createCx(), env.theme, client.snapshot()),
    );
    const moveRow = findById(menuTree, "ov-agent-menu-move");
    assert.ok(moveRow?._handlers?.click);
    moveRow._handlers.click({}, env.createCx());

    assert.equal(env.closeOverlayCalls.length, 1);
    assert.equal(env.openOverlayCalls.length, 2);
    assert.equal(env.openOverlayCalls[1].props.overlayKind, "move-agent");
    assert.equal(env.openOverlayCalls[1].props.mode, "move");

    // 2b. Render Move dialog
    const ovProps = { ...env.openOverlayCalls[1].props, overlay: "ov-move-1" };
    env.props = ovProps;
    const ovView = createView("overlay", ovProps, client.state, { clientInstance: client });
    ovView.refreshHubAfterMutation = async () => { refreshCount += 1; };
    const ovTree1 = renderWithGuard(env, () =>
      panelsMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
    );
    await env.flushSpawns();
    assertNonEchoTooltips(ovTree1, "move-agent-dialog");
    assert.equal(env.setValueCallsDuringRender, 0, "zero render set_value()");

    // Defaults to 'local' (first other online machine when source is dev-box-01) and local config repo
    assert.equal(ovView.overlayState.machine, "local");
    assert.equal(ovView.overlayState.repo, repoLocal);

    // Context card shows source cwd + session-only notice
    const noticeText = collectText(findById(ovTree1, "ov-move-agent-session-notice")).join(" ");
    assert.match(noticeText, /Migrates conversation session only; source worktrees and uncommitted files stay on dev-box-01\./);
    const cwdText = collectText(findById(ovTree1, "ov-move-agent-source-cwd")).join(" ");
    assert.ok(cwdText.includes(workerWt), `expected source worktree cwd in context card, got ${cwdText}`);

    // Working source displays Move now (--force) checkbox
    const forceRow = findById(ovTree1, "ov-move-agent-force");
    assert.ok(forceRow?._handlers?.click, "Move now toggle should appear when source is working");
    forceRow._handlers.click({}, env.createCx());
    assert.equal(ovView.overlayState.force, true);

    // Switch harness to codex without model -> validation error, no CLI call
    findById(ovTree1, "ov-move-agent-harness-codex")._handlers.click({}, env.createCx());
    assert.equal(ovView.overlayState.harness, "codex");
    assert.equal(ovView.overlayState.model, "");
    const ovTreeMissingModel = renderWithGuard(env, () =>
      panelsMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
    );
    findById(ovTreeMissingModel, "ov-move-agent-submit")._handlers.click({}, env.createCx());
    assert.equal(cliCalls.length, 0);
    assert.match(ovView.overlayState.error, /Model is required/);

    // Set model + thinking + bypass and submit via detached bgLoop
    ovView.overlayState.model = "gpt-5.3-codex";
    ovView.overlayState.modelInput.set_value("gpt-5.3-codex");
    ovView.overlayState.thinking = "high";
    ovView.overlayState.bypassPermissions = true;

    const doomedOvCx = {
      ...env.createCx(),
      spawn() {
        throw new Error("overlay cx.spawn must not be used when host bgLoop is active (detachOnBgHost)");
      },
    };
    const ovTreeReady = renderWithGuard(env, () =>
      panelsMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
    );
    findById(ovTreeReady, "ov-move-agent-submit")._handlers.click({}, doomedOvCx);
    await flushMicrotasks();
    await env.flushSpawns();

    assert.equal(cliCalls.length, 1);
    const mv = cliCalls[0];
    assert.equal(mv[0], "move");
    assert.equal(mv[1], workerCanon);
    assert.equal(mv[mv.indexOf("--on") + 1], "local");
    assert.equal(mv[mv.indexOf("--repo") + 1], repoLocal);
    assert.equal(mv[mv.indexOf("--override-harness") + 1], "codex");
    assert.equal(mv[mv.indexOf("--override-model") + 1], "gpt-5.3-codex");
    assert.equal(mv[mv.indexOf("--override-thinking") + 1], "high");
    assert.ok(mv.includes("--bypass-permissions"));
    assert.ok(mv.includes("--force"));
    assert.ok(mv.includes("--json"));
    assert.ok(!mv.includes("--team"));

    assert.equal(refreshCount, 1, "expected hub refresh after move");
    assert.ok(
      env.runCalls.some((c) => c.cmd === "agent.focus" && c.args?.terminal === newWorkerAddr),
      `expected focusAgentInRoom on ${newWorkerAddr}, got ${JSON.stringify(env.runCalls)}`,
    );
    assert.ok(
      env.closeOverlayCalls.some((c) => c.id === "ov-move-1"),
      "move dialog should close after completion",
    );
    assert.ok(
      env.notifyCalls.some((n) => n.level === "success" && n.title.includes("Moved")),
      `expected success toast, got ${JSON.stringify(env.notifyCalls)}`,
    );
  } finally {
    client.stopBgLoop();
    await bgLoopPromise;
  }
});

test("3. Move team to host... passes --team, hides force toggle when idle, probes all moved terminals, and keeps dialog open on failure", async () => {
  const { leadAddr, leadCanon, repoLocal, agents, terminals, state } = buildMoveTestFleet({
    workerStatus: "idle",
    leadStatus: "idle",
  });
  const newLeadCanon = "core:A-local/lead-new";
  const newChildCanon = "core:A-local/coder-new";
  const probedTargets = [];
  const cliCalls = [];

  const env = resetHerdrTestEnv({
    agents,
    terminals,
    machines: [{ name: "dev-box-01", layout: "ready" }],
    hcImpl: async (args) => {
      if (args[0] === "get") {
        probedTargets.push(args[1]);
        return { code: 0, stdout: JSON.stringify({ state: "live", status: "idle" }), stderr: "" };
      }
      return { code: 0, stdout: "{}", stderr: "" };
    },
  });

  const client = new clientMod.TeamClient();
  Object.assign(client.state, state);
  Object.assign(client.config, state.config);
  const hostCx = env.createCx();
  const bgLoopPromise = client._runBgLoop(hostCx);

  try {
    let shouldFail = true;
    client.runTeamCli = async (args) => {
      cliCalls.push(args);
      if (shouldFail) {
        return { ok: false, code: 1, error: "busy_timeout: worker still working" };
      }
      return {
        ok: true,
        code: 0,
        data: {
          ok: true,
          team: true,
          terminal: newLeadCanon,
          moved_count: 2,
          destination: { machine: "core:A-local", repo: repoLocal },
          lead: { terminal: newLeadCanon, run: { id: "run-lead-2", agent: "orchestrator" } },
          children: [{ terminal: newChildCanon, run: { id: "run-worker-2", agent: "coder" } }],
        },
      };
    };

    const sbView = createView("sidebar", {}, client.state, { clientInstance: client });
    const sbTree = renderWithGuard(env, () =>
      sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, client.snapshot()),
    );
    findById(sbTree, `team-agent-card-${leadAddr}`)._handlers["mouse_down:right"]({}, env.createCx());

    const menuProps = { ...env.openOverlayCalls[0].props, overlay: "ov-lead-menu" };
    env.props = menuProps;
    const menuView = createView("overlay", menuProps, client.state, { clientInstance: client });
    const menuTree = renderWithGuard(env, () =>
      panelsMod.renderOverlay(menuView, env.createCx(), env.theme, client.snapshot()),
    );
    const moveTeamRow = findById(menuTree, "ov-agent-menu-move-team");
    assert.ok(moveTeamRow?._handlers?.click);
    moveTeamRow._handlers.click({}, env.createCx());

    const ovProps = { ...env.openOverlayCalls[1].props, overlay: "ov-move-team" };
    assert.equal(ovProps.overlayKind, "move-agent");
    assert.equal(ovProps.mode, "move-team");
    env.props = ovProps;
    const ovView = createView("overlay", ovProps, client.state, { clientInstance: client });
    ovView.refreshHubAfterMutation = async () => {};
    const ovTree = renderWithGuard(env, () =>
      panelsMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
    );
    assertNonEchoTooltips(ovTree, "move-team-dialog");

    // Idle source + idle children hides force toggle and renders team summary
    assert.equal(findById(ovTree, "ov-move-agent-force"), null);
    assert.match(collectText(findById(ovTree, "ov-move-agent-team-summary")).join(" "), /Lead \+ 1 live worker/);

    // 3a. Failure keeps dialog open, shows inline error + notifyOnError toast
    findById(ovTree, "ov-move-agent-submit")._handlers.click({}, env.createCx());
    await flushMicrotasks();
    await env.flushSpawns();
    assert.equal(env.closeOverlayCalls.some((c) => c.id === "ov-move-team"), false);
    assert.match(ovView.overlayState.error, /busy_timeout/);
    assert.ok(env.notifyCalls.some((n) => n.level === "error" && n.body.includes("busy_timeout")));

    // 3b. Success probes both Lead & child terminals, passes --team, focuses lead-new
    shouldFail = false;
    cliCalls.length = 0;
    probedTargets.length = 0;
    findById(ovTree, "ov-move-agent-submit")._handlers.click({}, env.createCx());
    await flushMicrotasks();
    await env.flushSpawns();

    const mv = cliCalls[0];
    assert.equal(mv[0], "move");
    assert.equal(mv[1], leadCanon);
    assert.ok(mv.includes("--team"));
    assert.equal(mv[mv.indexOf("--on") + 1], "local");
    assert.ok(probedTargets.includes("lead-new"), `expected lead-new probe, got ${JSON.stringify(probedTargets)}`);
    assert.ok(probedTargets.includes("coder-new"), `expected coder-new probe, got ${JSON.stringify(probedTargets)}`);
    assert.ok(env.runCalls.some((c) => c.cmd === "agent.focus" && c.args?.terminal === "lead-new"));
    assert.ok(env.closeOverlayCalls.some((c) => c.id === "ov-move-team"));
  } finally {
    client.stopBgLoop();
    await bgLoopPromise;
  }
});

test("4. Target machine picker defaults, offline gating, checking() guard, and mode extensibility", async () => {
  const env = resetHerdrTestEnv({
    machines: [
      { name: "dev-box-01", layout: "unavailable" },
      { name: "dev-box-02", layout: "ready" },
    ],
  });
  const baseState = makeBaseState({
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    config: {
      default_machine: "local",
      repos: { local: "/Users/dev/app", "dev-box-02": "/srv/app" },
    },
  });

  // pickDefaultTargetMachine skips offline dev-box-01 and source 'local', picking 'dev-box-02'
  assert.equal(
    moveAgentMod.pickDefaultTargetMachine(
      "local",
      ["dev-box-01", "dev-box-02", "local"],
      env.machines,
      baseState.identityContext,
    ),
    "dev-box-02",
  );
  // When only offline remote exists and source is local, falls back to local
  assert.equal(
    moveAgentMod.pickDefaultTargetMachine(
      "local",
      ["dev-box-01", "local"],
      [{ name: "dev-box-01", layout: "unavailable" }],
      baseState.identityContext,
    ),
    "local",
  );

  // Mode extensibility check
  assert.equal(moveAgentMod.getMoveModeMeta("switch").submitLabel, "Switch");
  assert.equal(moveAgentMod.getMoveModeMeta("resume").submitLabel, "Resume");

  // Offline source or destination disables submit and shows offline warning
  const ovProps = {
    role: "overlay",
    overlay: "ov-offline-test",
    overlayKind: "move-agent",
    mode: "move",
    machine: "dev-box-01",
    target: {
      address: "local/t1",
      displayName: "Coder",
      agentSlug: "coder",
      machine: "local",
      beadId: "acme-101",
      harness: "claude",
      model: "sonnet",
    },
    teamChildren: [],
  };
  env.props = ovProps;
  const offlineState = { ...baseState, bdOnline: false };
  const ovView = createView("overlay", ovProps, offlineState);
  const ovTree = renderWithGuard(env, () =>
    panelsMod.renderOverlay(ovView, env.createCx(), env.theme, offlineState),
  );
  const offlineBanner = findById(ovTree, "ov-move-agent-offline");
  assert.ok(offlineBanner, "expected offline banner when target machine and bd serve are offline");
  const bannerTxt = collectText(offlineBanner).join(" ");
  assert.match(bannerTxt, /bd serve is unreachable/);
  assert.match(bannerTxt, /dev-box-01.*is offline/);
  assert.equal(findById(ovTree, "ov-move-agent-submit")?._handlers?.click, undefined);

  // Switch to online dev-box-02 updates non-dirty repo to config.repos['dev-box-02']
  ovView.overlayState.repoDirty = false;
  findById(ovTree, "ov-move-agent-machine-dev-box-02")._handlers.click({}, env.createCx());
  assert.equal(ovView.overlayState.machine, "dev-box-02");
  assert.equal(ovView.overlayState.repo, "/srv/app");

  // checking() mode prevents any mutations
  env.checking = true;
  findById(ovTree, "ov-move-agent-harness-pi")._handlers.click({}, env.createCx());
  assert.equal(ovView.overlayState.harness, "claude");
  env.checking = false;
});

test("5. Right-click Switch harness... opens mode=switch with locked host, preserved worktree, highlighted harness, and invokes team swap", async () => {
  const {
    workerAddr,
    workerCanon,
    workerWt,
    agents,
    terminals,
    state,
  } = buildMoveTestFleet({ workerStatus: "working" });
  const swappedAddr = "dev-box-01/t-swapped-1";
  const swappedCanon = "core:B-remote/t-swapped-1";
  const cliCalls = [];
  let refreshCount = 0;

  const env = resetHerdrTestEnv({
    agents,
    terminals,
    machines: [{ name: "dev-box-01", layout: "ready" }],
    hcImpl: async (args) => {
      if (args[0] === "get" && args[1] === swappedAddr) {
        return { code: 0, stdout: JSON.stringify({ state: "live", status: "idle" }), stderr: "" };
      }
      return { code: 0, stdout: "{}", stderr: "" };
    },
  });

  const client = new clientMod.TeamClient();
  Object.assign(client.state, state);
  Object.assign(client.config, state.config);
  const hostCx = env.createCx();
  const bgLoopPromise = client._runBgLoop(hostCx);

  try {
    client.runTeamCli = async (args) => {
      cliCalls.push(args);
      return {
        ok: true,
        code: 0,
        data: {
          ok: true,
          team: false,
          terminal: swappedCanon,
          destination: { terminal: swappedCanon, machine: "core:B-remote", harness: "codex", mode: "native" },
          run: { id: "run-worker-swap", terminal: swappedCanon, agent: "coder" },
        },
      };
    };

    const sbView = createView("sidebar", {}, client.state, { clientInstance: client });
    const sbTree = renderWithGuard(env, () =>
      sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, client.snapshot()),
    );
    findById(sbTree, `team-agent-card-${workerAddr}`)._handlers["mouse_down:right"]({}, env.createCx());

    const menuProps = { ...env.openOverlayCalls[0].props, overlay: "ov-switch-menu" };
    env.props = menuProps;
    const menuView = createView("overlay", menuProps, client.state, { clientInstance: client });
    const menuTree = renderWithGuard(env, () =>
      panelsMod.renderOverlay(menuView, env.createCx(), env.theme, client.snapshot()),
    );
    const switchRow = findById(menuTree, "ov-agent-menu-switch");
    assert.ok(switchRow?._handlers?.click);
    switchRow._handlers.click({}, env.createCx());

    assert.equal(env.openOverlayCalls[1].props.overlayKind, "move-agent");
    assert.equal(env.openOverlayCalls[1].props.mode, "switch");

    const ovProps = { ...env.openOverlayCalls[1].props, overlay: "ov-switch-dialog" };
    env.props = ovProps;
    const ovView = createView("overlay", ovProps, client.state, { clientInstance: client });
    ovView.refreshHubAfterMutation = async () => { refreshCount += 1; };
    const ovTree = renderWithGuard(env, () =>
      panelsMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
    );
    await env.flushSpawns();
    assertNonEchoTooltips(ovTree, "switch-harness-dialog");

    // Current host locked/pre-selected, harness pre-filled to codex, highlighted, worktree preserved
    assert.equal(ovView.overlayState.machine, "dev-box-01");
    assert.equal(ovView.overlayState.repo, workerWt);
    assert.equal(ovView.overlayState.harness, "codex");
    assert.ok(findById(ovTree, "ov-move-agent-machine-locked"), "machine should be locked in switch mode");
    assert.equal(findById(ovTree, "ov-move-agent-machine-local"), null, "machine pills must not render in switch mode");
    assert.equal(findById(ovTree, "ov-move-agent-machine-dev-box-01"), null, "machine pills must not render in switch mode");
    assert.ok(findById(ovTree, "ov-move-agent-harness-highlight"), "target harness section should be highlighted");
    const forceTxt = collectText(findById(ovTree, "ov-move-agent-force")).join(" ");
    assert.match(forceTxt, /Switch now/);

    // Missing model validation blocks submit
    findById(ovTree, "ov-move-agent-submit")._handlers.click({}, env.createCx());
    assert.equal(cliCalls.length, 0);
    assert.match(ovView.overlayState.error, /Model is required/);

    // Fill model + thinking + bypass + force and submit
    ovView.overlayState.model = "gpt-5.3-codex";
    ovView.overlayState.modelInput.set_value("gpt-5.3-codex");
    ovView.overlayState.thinking = "high";
    ovView.overlayState.bypassPermissions = true;
    ovView.overlayState.force = true;

    const ovTreeReady = renderWithGuard(env, () =>
      panelsMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
    );
    findById(ovTreeReady, "ov-move-agent-submit")._handlers.click({}, env.createCx());
    await flushMicrotasks();
    await env.flushSpawns();

    assert.equal(cliCalls.length, 1);
    const sw = cliCalls[0];
    assert.equal(sw[0], "swap");
    assert.equal(sw[1], workerCanon);
    assert.ok(!sw.includes("--on"), "swap CLI must not pass --on");
    assert.ok(!sw.includes("--override-harness"), "swap CLI uses --harness, not --override-harness");
    assert.equal(sw[sw.indexOf("--harness") + 1], "codex");
    assert.equal(sw[sw.indexOf("--model") + 1], "gpt-5.3-codex");
    assert.equal(sw[sw.indexOf("--thinking") + 1], "high");
    assert.equal(sw[sw.indexOf("--repo") + 1], workerWt);
    assert.ok(sw.includes("--bypass-permissions"));
    assert.ok(sw.includes("--force"));
    assert.ok(sw.includes("--json"));

    assert.equal(refreshCount, 1);
    assert.ok(env.runCalls.some((c) => c.cmd === "agent.focus" && c.args?.terminal === swappedAddr));
    assert.ok(env.closeOverlayCalls.some((c) => c.id === "ov-switch-dialog"));
    assert.ok(env.notifyCalls.some((n) => n.level === "success" && n.title.includes("Switched")));
  } finally {
    client.stopBgLoop();
    await bgLoopPromise;
  }
});

test("6. Right-click Restart & resume... on orphaned Lead opens mode=resume and invokes team resume", async () => {
  const { leadAddr, leadCanon, repoRemote, agents, terminals, state } = buildMoveTestFleet({
    workerStatus: "idle",
    leadStatus: "idle",
  });
  const orphanedTerminals = terminals.map((t) =>
    t.address === leadAddr ? { ...t, state: "finished", exit_code: 0 } : t,
  );
  const orphanedAgents = agents.filter((a) => a.address !== leadAddr);
  const newLeadAddr = "dev-box-01/lead-resumed";
  const newLeadCanon = "core:B-remote/lead-resumed";
  const cliCalls = [];

  const env = resetHerdrTestEnv({
    agents: orphanedAgents,
    terminals: orphanedTerminals,
    machines: [{ name: "dev-box-01", layout: "ready" }],
    hcImpl: async (args) => {
      if (args[0] === "get" && args[1] === newLeadAddr) {
        return { code: 0, stdout: JSON.stringify({ state: "live", status: "idle" }), stderr: "" };
      }
      return { code: 0, stdout: "{}", stderr: "" };
    },
  });

  const client = new clientMod.TeamClient();
  Object.assign(client.state, state);
  Object.assign(client.config, state.config);
  const hostCx = env.createCx();
  const bgLoopPromise = client._runBgLoop(hostCx);

  try {
    client.runTeamCli = async (args) => {
      cliCalls.push(args);
      return {
        ok: true,
        code: 0,
        data: {
          ok: true,
          team: false,
          terminal: newLeadCanon,
          destination: { terminal: newLeadCanon, machine: "core:B-remote", harness: "claude", mode: "native" },
          run: { id: "run-lead-2", terminal: newLeadCanon, agent: "orchestrator" },
        },
      };
    };

    const sbView = createView("sidebar", {}, client.state, { clientInstance: client });
    const sbTree = renderWithGuard(env, () =>
      sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, client.snapshot()),
    );
    const orphCard = findById(sbTree, `team-agent-card-${leadAddr}`);
    assert.ok(orphCard?._handlers?.["mouse_down:right"]);
    orphCard._handlers["mouse_down:right"]({}, env.createCx());

    const menuProps = { ...env.openOverlayCalls[0].props, overlay: "ov-orph-menu" };
    env.props = menuProps;
    const menuView = createView("overlay", menuProps, client.state, { clientInstance: client });
    const menuTree = renderWithGuard(env, () =>
      panelsMod.renderOverlay(menuView, env.createCx(), env.theme, client.snapshot()),
    );
    assert.equal(findById(menuTree, "ov-agent-menu-switch"), null);
    assert.equal(findById(menuTree, "ov-agent-menu-move"), null);
    const resumeRow = findById(menuTree, "ov-agent-menu-resume");
    assert.ok(resumeRow?._handlers?.click);
    resumeRow._handlers.click({}, env.createCx());

    const ovProps = { ...env.openOverlayCalls[1].props, overlay: "ov-resume-dialog" };
    assert.equal(ovProps.overlayKind, "move-agent");
    assert.equal(ovProps.mode, "resume");
    env.props = ovProps;
    const ovView = createView("overlay", ovProps, client.state, { clientInstance: client });
    ovView.refreshHubAfterMutation = async () => {};
    const ovTree = renderWithGuard(env, () =>
      panelsMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
    );
    assertNonEchoTooltips(ovTree, "resume-agent-dialog");

    assert.equal(ovView.overlayState.machine, "dev-box-01");
    assert.equal(ovView.overlayState.repo, repoRemote);
    assert.equal(findById(ovTree, "ov-move-agent-machine-locked"), null, "machine must not be locked in resume mode");
    assert.ok(findById(ovTree, "ov-move-agent-machine-local"), "machine picker should remain editable in resume mode");
    assert.ok(findById(ovTree, "ov-move-agent-machine-dev-box-01"), "machine picker should remain editable in resume mode");

    findById(ovTree, "ov-move-agent-submit")._handlers.click({}, env.createCx());
    await flushMicrotasks();
    await env.flushSpawns();

    assert.equal(cliCalls.length, 1);
    const rs = cliCalls[0];
    assert.equal(rs[0], "resume");
    assert.equal(rs[1], leadCanon);
    assert.equal(rs[rs.indexOf("--on") + 1], "dev-box-01");
    assert.equal(rs[rs.indexOf("--repo") + 1], repoRemote);
    assert.ok(rs.includes("--json"));
    assert.ok(env.runCalls.some((c) => c.cmd === "agent.focus" && c.args?.terminal === newLeadAddr));
    assert.ok(env.notifyCalls.some((n) => n.level === "success" && n.title.includes("Resumed")));
  } finally {
    client.stopBgLoop();
    await bgLoopPromise;
  }
});
