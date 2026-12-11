import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  tomlMod,
  studioMod,
  overlayRegistryMod as registryMod,
  shellOverlayMod as shellMod,
  inboxMod,
  sidebarMod,
  roomMod,
  helpersMod,
  lifecycleMod,
  findById,
  collectText,
  getCallArgs,
  assertDescriptiveTooltips,
  renderWithGuard,
  makeBaseState,
  createView as _createView,
} from "./_mod_test_helpers.mjs";

const constantsMod = await import("../herdr/mods/team/constants.js");
const loadTeamMod = await import("../herdr/mods/team/views/overlays/load_team.js");
const beadDetailMod = await import("../herdr/mods/team/views/overlays/bead_detail.js");

const { SHARED_KEYS } = constantsMod;

function makeRichState() {
  return makeBaseState({
    teams: [
      {
        slug: "coding",
        name: "Coding Team",
        launch_mode: "team",
        project: "alpha",
        repo: "/Users/test/work/app",
        default_machine: "local",
        lead: "planner",
        members: [
          { agent: "planner", role: "Lead", count: 1, auto_spawn: true, machine: null, prompt: "" },
          { agent: "coder", role: "Implementer", count: 1, auto_spawn: false, machine: null, prompt: "" },
        ],
      },
    ],
    agentProfiles: [
      {
        slug: "planner",
        display_name: "Planner",
        role: "Lead",
        harness: "claude",
        model: "opus",
        thinking: "high",
        bypass_permissions: false,
      },
      {
        slug: "coder",
        display_name: "Coder",
        role: "Implementer",
        harness: "claude",
        model: "sonnet",
        thinking: "max",
        bypass_permissions: false,
      },
    ],
  });
}

function createView(role, propOverrides = {}, stateOverrides = null) {
  const view = _createView(role, propOverrides, stateOverrides);
  if (stateOverrides) {
    view.client._launchWatches = [];
  }
  return view;
}

test("8. renderLoadTeamOverlay preserves props().machine on initial open, adopts preset default on switch, and syncs config.repos[machine]", async () => {
  const env = resetHerdrTestEnv({ machines: [{ name: "dev-01", layout: "ready" }, { name: "dev-02", layout: "ready" }] });
  const state = makeRichState();
  state.config = {
    ...state.config,
    default_machine: "dev-01",
    default_repo: "/Users/test/work/default-app",
    repos: {
      local: "/Users/test/work/local-app",
      "dev-01": "/home/dev/work/app",
      "dev-02": "/home/dev/work/other",
    },
  };
  state.teams = [
    {
      slug: "remote-a",
      name: "Remote A",
      launch_mode: "team",
      project: "alpha",
      repo: "/home/dev/work/app",
      default_machine: "dev-01",
      lead: "planner",
      members: [{ agent: "planner", role: "Lead", count: 1, auto_spawn: true, machine: null, prompt: "" }],
    },
    {
      slug: "remote-b",
      name: "Remote B",
      launch_mode: "lead",
      project: "beta",
      repo: "/home/dev/work/other",
      default_machine: "dev-02",
      lead: "planner",
      members: [{ agent: "planner", role: "Lead", count: 1, auto_spawn: true, machine: null, prompt: "" }],
    },
  ];

  const ltProps = {
    role: "overlay",
    overlay: "ov-lt-prec",
    overlayKind: "load-team",
    teamSlug: "remote-a",
    machine: "local",
  };
  env.props = ltProps;
  const ltView = createView("overlay", ltProps, state);
  const launchedArgs = [];
  ltView.client.runTeamCli = async (args) => {
    launchedArgs.push(args);
    return { ok: true, data: { lead_terminal: "local/t1" } };
  };

  renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  await env.flushSpawns();
  const tree1 = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  assert.equal(ltView.overlayState.machine, "local", "initial open must preserve explicit props().machine='local'");
  assert.equal(
    ltView.overlayState.repo,
    "/Users/test/work/local-app",
    "launching remote-default preset locally must adopt config.repos.local",
  );
  assert.equal(ltView.overlayState.repoInput.value(), "/Users/test/work/local-app");

  // Switch to second preset: !ov.machineDirty adopts second preset's default_machine ("dev-02") & repo
  findById(tree1, "ov-team-remote-b")._handlers.click({}, env.createCx());
  renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  await env.flushSpawns();
  const tree2 = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  assert.equal(ltView.overlayState.machine, "dev-02");
  assert.equal(ltView.overlayState.repo, "/home/dev/work/other");

  // Click machine pill "local": syncs repo to config.repos.local when !ov.repoDirty
  findById(tree2, "ov-team-machine-local")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  const tree3 = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  assert.equal(ltView.overlayState.machine, "local");
  assert.equal(ltView.overlayState.repo, "/Users/test/work/local-app");

  // Launch uses local machine and local repo
  findById(tree3, "ov-team-launch")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(launchedArgs.length, 1);
  assert.equal(launchedArgs[0][launchedArgs[0].indexOf("--on") + 1], "local");
  assert.equal(launchedArgs[0][launchedArgs[0].indexOf("--repo") + 1], "/Users/test/work/local-app");
});

test("9. Load Team runs preflight after member overrides and renders effective machine badges", async () => {
  const env = resetHerdrTestEnv({
    machines: [
      { name: null, layout: "ready" },
      { name: "dev-02", layout: "ready" },
      { name: "gpu-offline", layout: "unavailable" },
    ],
  });

  const state = {
    ...makeRichState(),
    agentProfiles: [
      { slug: "planner", display_name: "Planner", harness: "claude", model: "opus", role: "Lead" },
      { slug: "coder", display_name: "Coder", harness: "claude", model: "sonnet", role: "Implementer" },
    ],
    teams: [
      {
        slug: "squad",
        name: "Squad",
        project: "alpha",
        repo: "/Users/test/work/app",
        default_machine: "local",
        launch_mode: "team",
        lead: "planner",
        members: [
          { agent: "planner", role: "Lead", count: 1, auto_spawn: true, machine: null, prompt: "" },
          { agent: "coder", role: "Implementer", count: 1, auto_spawn: true, machine: null, prompt: "" },
        ],
      },
    ],
  };

  // 9a. Default state shows effective machine badges ("local") and no agy warning
  const ltProps = { role: "overlay", overlay: "ov-lt-pf", overlayKind: "load-team", teamSlug: "squad" };
  env.props = ltProps;
  const ltView = createView("overlay", ltProps, state);
  renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  await env.flushSpawns();
  const treeDefault = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  assert.equal(collectText(findById(treeDefault, "ov-team-member-0-machine")).join(""), "local");
  assert.equal(collectText(findById(treeDefault, "ov-team-member-1-machine")).join(""), "local");
  assert.equal(findById(treeDefault, "ov-team-preflight"), null);

  // 9b. Member override to harness="agy" + machine="dev-02" triggers agy preflight warning and updates machine badge
  env.sharedMap.set(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES, {
    squad: {
      coder: { harness: "agy", model: "gemini-3-pro", machine: "dev-02" },
    },
  });
  const treeOverridden = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  assert.equal(collectText(findById(treeOverridden, "ov-team-member-0-machine")).join(""), "local");
  assert.equal(collectText(findById(treeOverridden, "ov-team-member-1-machine")).join(""), "dev-02");
  const pfWarnText = collectText(findById(treeOverridden, "ov-team-preflight")).join(" ");
  assert.ok(pfWarnText.includes("coder uses agy"), "preflight must reflect overridden harness 'agy'");

  // Adding a per-member override prompt clears the agy standby warning
  env.sharedMap.set(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES, {
    squad: {
      coder: { harness: "agy", model: "gemini-3-pro", machine: "dev-02", prompt: "Focus on API tests" },
    },
  });
  const treeWithPrompt = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  assert.equal(findById(treeWithPrompt, "ov-team-preflight"), null, "override prompt must satisfy agy preflight");

  // 9c. Overriding an active member's machine to an offline host surfaces offline banner & disables Launch in team mode
  env.sharedMap.set(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES, {
    squad: {
      coder: { machine: "gpu-offline" },
    },
  });
  const treeOffline = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  assert.equal(collectText(findById(treeOffline, "ov-team-member-1-machine")).join(""), "gpu-offline");
  const offBanner = findById(treeOffline, "ov-team-offline");
  assert.ok(offBanner, "expected offline warning when active member override targets unavailable machine");
  assert.ok(collectText(offBanner).join(" ").includes("gpu-offline"));
  assert.ok(
    findById(treeOffline, "ov-team-launch")._calls.some(([m, a]) => m === "opacity" && a[0] === 0.45),
    "Launch Team button must be disabled when overridden active member machine is offline",
  );

  // Switching to "lead" mode excludes non-lead worker "coder", so offline warning clears
  findById(treeOffline, "ov-team-mode-lead")._handlers.click({}, env.createCx());
  const treeLeadOnly = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  assert.equal(findById(treeLeadOnly, "ov-team-offline"), null);
});

test("10. renderLoadTeamOverlay lets user pick existing project, type new project slug, clear preset project, and validates slug in preflight", async () => {
  const env = resetHerdrTestEnv({ machines: [{ name: "dev-01", layout: "ready" }] });
  const state = makeRichState();
  state.config = { ...state.config, default_machine: "local", default_repo: "/Users/test/work/app" };
  state.teams = [
    {
      slug: "swe-small",
      name: "Small SWE Team",
      launch_mode: "team",
      project: "",
      repo: "/Users/test/work/app",
      default_machine: "local",
      lead: "planner",
      members: [{ agent: "coder", role: "Impl", count: 1, auto_spawn: false, machine: null, prompt: "" }],
    },
    {
      slug: "alpha-team",
      name: "Alpha Team",
      launch_mode: "team",
      project: "alpha",
      repo: "/Users/test/work/alpha",
      default_machine: "local",
      lead: "planner",
      members: [{ agent: "coder", role: "Impl", count: 1, auto_spawn: false, machine: null, prompt: "" }],
    },
  ];
  state.runs = [
    { id: "r-alpha", agent: "planner", machine: "local", project: "alpha", status: "running", terminal: "local/t1", is_temp: false },
    { id: "r-beta", agent: "coder", machine: "local", project: "beta", status: "running", terminal: "local/t2", is_temp: false },
  ];

  const ltProps = { role: "overlay", overlay: "ov-lt-proj", overlayKind: "load-team", teamSlug: "swe-small", machine: "local" };
  env.props = ltProps;
  const ltView = createView("overlay", ltProps, state);
  const launchedArgs = [];
  ltView.client.runTeamCli = async (args) => {
    launchedArgs.push(args);
    return { ok: true, data: { lead_terminal: "local/t9" } };
  };

  renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  await env.flushSpawns();
  assert.equal(env.setValueCallsDuringRender, 0);

  // 1. Typing a new project slug creates/passes --project <new-slug>
  ltView.overlayState.projectInput.set_value("fresh-proj");
  ltView.overlayState.projectInput._emit("change", {}, env.createCx());
  assert.equal(ltView.overlayState.projectDirty, true);
  assert.equal(ltView.overlayState.project, "fresh-proj");

  const treeNewProj = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  findById(treeNewProj, "ov-team-launch")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(launchedArgs.length, 1);
  assert.equal(launchedArgs[0][launchedArgs[0].indexOf("--project") + 1], "fresh-proj");

  // 2. Invalid project slug blocks launch in preflight
  ltView.overlayState.projectInput.set_value("Bad_Project");
  ltView.overlayState.projectInput._emit("change", {}, env.createCx());
  const treeBadProj = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  assert.ok(findById(treeBadProj, "ov-team-preflight-blockers"));
  assert.equal(findById(treeBadProj, "ov-team-launch")._handlers.click, undefined, "launch button must be disabled on invalid project slug");

  // 3. Open Pick dropdown and choose existing project "beta"
  findById(treeBadProj, "ov-team-project-dropdown")._handlers.click({}, env.createCx());
  assert.equal(ltView.overlayState.projectMenuOpen, true);
  const treePickOpen = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  findById(treePickOpen, "ov-team-project-dropdown-item-beta")._handlers.click({}, env.createCx());
  assert.equal(ltView.overlayState.project, "beta");
  assert.equal(ltView.overlayState.projectInput.value(), "beta");

  const treePickedBeta = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  findById(treePickedBeta, "ov-team-launch")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(launchedArgs.length, 2);
  assert.equal(launchedArgs[1][launchedArgs[1].indexOf("--project") + 1], "beta");

  // 4. Switching to alpha-team when !projectDirty hydrates "alpha", and picking "(none)" explicitly passes --project ""
  ltView.overlayState.projectDirty = false;
  findById(treePickedBeta, "ov-team-alpha-team")._handlers.click({}, env.createCx());
  renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  await env.flushSpawns();
  assert.equal(ltView.overlayState.project, "alpha");
  assert.equal(ltView.overlayState.projectInput.value(), "alpha");

  ltView.overlayState.projectMenuOpen = true;
  const treeAlphaOpen = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  findById(treeAlphaOpen, "ov-team-project-dropdown-item-none")._handlers.click({}, env.createCx());
  assert.equal(ltView.overlayState.project, "");
  assert.equal(ltView.overlayState.projectDirty, true);

  const treeAlphaCleared = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  findById(treeAlphaCleared, "ov-team-launch")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(launchedArgs.length, 3);
  const projFlagIdx = launchedArgs[2].indexOf("--project");
  assert.ok(projFlagIdx >= 0, "clearing preset project must pass --project '' to override preset.project");
  assert.equal(launchedArgs[2][projFlagIdx + 1], "");
});

test("11. runLaunchAndFocus probes every newly launched terminal in one window (skipping reused lead), keeps Launch failed card with last lines & Retry", async () => {
  const env = resetHerdrTestEnv({ machines: [{ name: "dev-01", layout: "ready" }] });
  const state = makeRichState();
  state.identityContext = {
    ownCoreId: "c1",
    ownMachine: "core:c1",
    ownName: "local",
    machinesById: {},
    aliasToMachine: {},
    machineToAlias: {},
  };
  const initialOverrides = { coding: { coder: { model: "bad-model" } } };
  env.sharedMap.set(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES, initialOverrides);

  // Verify probeLaunchedTerminals uses a single sleep window across multiple terminals.
  const sleepCalls = [];
  env.hcImpl = async (args) => {
    if (args[0] === "get" && args[1] === "t-coder") {
      return {
        code: 0,
        stdout: JSON.stringify({ address: "t-coder", state: "finished", exit_code: 1 }),
        stderr: "",
      };
    }
    if (args[0] === "get" && args[1] === "t-rev") {
      return {
        code: 0,
        stdout: JSON.stringify({ address: "t-rev", state: "live" }),
        stderr: "",
      };
    }
    if (args[0] === "read" && args[1] === "t-coder") {
      return {
        code: 0,
        stdout: 'Loading config...\nError: Model "bad-model" not found\n',
        stderr: "",
      };
    }
    throw new Error(`unexpected hc call: ${args.join(" ")}`);
  };

  const singleWindowProbe = await shellMod.probeLaunchedTerminals(
    [
      { rawTerminal: "core:c1/t-coder", hcTarget: "t-coder", uiAddress: "t-coder", canonical: "core:c1/t-coder", agent: "coder" },
      { rawTerminal: "core:c1/t-rev", hcTarget: "t-rev", uiAddress: "t-rev", canonical: "core:c1/t-rev", agent: "reviewer" },
    ],
    async (ms) => {
      if (ms >= 5000) return new Promise(() => {});
      sleepCalls.push(ms);
    },
    { probeDelayMs: 1000 },
  );
  assert.deepEqual(sleepCalls, [1000], "must probe all pending terminals in a single probeDelayMs window");
  assert.equal(singleWindowProbe.crashed.length, 1);
  assert.equal(singleWindowProbe.crashed[0].target.agent, "coder");
  assert.deepEqual(singleWindowProbe.crashed[0].lastLines, [
    "Loading config...",
    'Error: Model "bad-model" not found',
  ]);
  assert.equal(singleWindowProbe.live.length, 1);
  assert.equal(singleWindowProbe.live[0].target.agent, "reviewer");

  // Full runLaunchAndFocus flow: reused lead is NOT probed, newly launched teammate crash keeps overlay open with Launch failed card & Retry.
  let retryShouldSucceed = false;
  let cliLaunchCount = 0;
  const hcGetTargets = [];
  env.hcImpl = async (args) => {
    if (args[0] === "get") {
      hcGetTargets.push(args[1]);
      if (args[1] === "t-coder") {
        return {
          code: 0,
          stdout: JSON.stringify({ address: "t-coder", state: "finished", exit_code: 1 }),
          stderr: "",
        };
      }
      return {
        code: 0,
        stdout: JSON.stringify({ address: args[1], state: "live" }),
        stderr: "",
      };
    }
    if (args[0] === "read" && args[1] === "t-coder") {
      return {
        code: 0,
        stdout: 'Booting coder...\nError: Model "bad-model" not found\n',
        stderr: "",
      };
    }
    return { code: 0, stdout: "", stderr: "" };
  };

  const ltProps = { role: "overlay", overlay: "ov-team-multi", overlayKind: "load-team", teamSlug: "coding" };
  env.props = ltProps;
  const ltView = createView("overlay", ltProps, state);
  ltView.overlayState.repo = "/tmp/repo";
  ltView.overlayState.repoDirty = true;
  ltView.client.state.identityContext = state.identityContext;
  ltView.client.runTeamCli = async () => {
    cliLaunchCount += 1;
    if (!retryShouldSucceed) {
      return {
        ok: true,
        data: {
          team: "coding",
          mode: "team",
          lead_terminal: "core:c1/t-lead",
          reused: [{ agent: "planner", terminal: "core:c1/t-lead" }],
          runs: [
            { id: "run-coder", agent: "coder", terminal: "core:c1/t-coder" },
            { id: "run-rev", agent: "reviewer", terminal: "core:c1/t-rev" },
          ],
        },
      };
    }
    return {
      ok: true,
      data: {
        team: "coding",
        mode: "team",
        lead_terminal: "core:c1/t-lead",
        reused: [{ agent: "planner", terminal: "core:c1/t-lead" }],
        runs: [{ id: "run-coder-2", agent: "coder", terminal: "core:c1/t-coder-2" }],
      },
    };
  };

  let onSuccessCount = 0;
  shellMod.runLaunchAndFocus(ltView, env.createCx(), ltView.overlayState, ["teams", "launch", "coding", "--json"], {
    overlayId: "ov-team-multi",
    crashProbeDelayMs: 1,
    onSuccess: () => {
      onSuccessCount += 1;
    },
  });
  await env.flushSpawns();

  assert.equal(cliLaunchCount, 1);
  assert.ok(!hcGetTargets.includes("t-lead"), "reused lead must not be probed as newly launched");
  assert.ok(hcGetTargets.includes("t-coder"), "newly launched coder must be probed");
  assert.ok(hcGetTargets.includes("t-rev"), "newly launched reviewer must be probed");
  assert.equal(env.closeOverlayCalls.length, 0, "teammate crash must keep overlay open");
  assert.equal(onSuccessCount, 0, "teammate crash must not invoke onSuccess");
  assert.deepEqual(env.sharedMap.get(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES), initialOverrides);
  assert.equal(ltView.client.state.launchFailures.length, 1);
  assert.equal(ltView.client.pruneAndGetLaunchWatches().some((w) => w.hcTarget === "t-rev"), true);

  const failTree = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, ltView.client.snapshot(), ltView.overlayState),
  );
  assertDescriptiveTooltips(failTree, "load-team-launch-failed");
  const failCard = findById(failTree, "ov-team-launch-failed");
  assert.ok(failCard, "expected persistent launch failed card in load-team overlay");
  const failCardText = collectText(failCard).join(" ");
  assert.ok(failCardText.includes("LAUNCH FAILED"));
  assert.ok(failCardText.includes('Error: Model "bad-model" not found'));

  // Retry succeeds when fixed
  retryShouldSucceed = true;
  findById(failTree, "ov-team-launch-failed-retry")._handlers.click({}, env.createCx());
  await env.flushSpawns();

  assert.equal(cliLaunchCount, 2);
  assert.equal(onSuccessCount, 1);
  assert.equal(ltView.client.state.launchFailures.length, 0, "successful Retry must clear failure card");
  assert.equal(env.closeOverlayCalls.at(-1).id, "ov-team-multi");
});

test("12. maybeProbeRecentLaunches catches delayed crash on later ticks and keeps persistent Launch failed card with last lines and Retry in Inbox & Bead Detail", async () => {
  const env = resetHerdrTestEnv({ machines: [{ name: "local", layout: "ready" }] });
  const state = makeRichState();
  state.hasSynced = true;
  state.beads = [{ id: "b-launch", title: "Launch task", status: "open", priority: 1, labels: [] }];
  state.identityContext = {
    ownCoreId: "c1",
    ownMachine: "core:c1",
    ownName: "local",
    machinesById: {},
    aliasToMachine: {},
    machineToAlias: {},
  };

  let workerPhase = "live";
  let retryCalls = 0;
  env.hcImpl = async (args) => {
    if (args[0] === "get" && args[1] === "t-delayed") {
      if (workerPhase === "live") {
        return { code: 0, stdout: JSON.stringify({ address: "t-delayed", state: "live" }), stderr: "" };
      }
      return { code: 0, stdout: JSON.stringify({ address: "t-delayed", state: "finished", exit_code: 2 }), stderr: "" };
    }
    if (args[0] === "get" && args[1] === "t-retried") {
      return { code: 0, stdout: JSON.stringify({ address: "t-retried", state: "live" }), stderr: "" };
    }
    if (args[0] === "read" && args[1] === "t-delayed") {
      return { code: 0, stdout: "Connecting...\nFatal: invalid API key\n", stderr: "" };
    }
    return { code: 0, stdout: "", stderr: "" };
  };

  const bdProps = { role: "overlay", overlay: "ov-bd-launch", overlayKind: "bead-detail", beadId: "b-launch" };
  env.props = bdProps;
  const bdView = createView("overlay", bdProps, state);
  bdView.client.state.identityContext = state.identityContext;
  bdView.client.state.beads = state.beads;
  bdView.client.runTeamCli = async (args) => {
    retryCalls += 1;
    if (retryCalls === 1) {
      return {
        ok: true,
        data: {
          run: { id: "run-delayed", agent: "coder", bead_id: "b-launch", terminal: "core:c1/t-delayed" },
          terminal: "core:c1/t-delayed",
        },
      };
    }
    assert.deepEqual(args, ["spawn", "coder", "b-launch", "--on", "local", "--json"]);
    return {
      ok: true,
      data: {
        run: { id: "run-retried", agent: "coder", bead_id: "b-launch", terminal: "core:c1/t-retried" },
        terminal: "core:c1/t-retried",
      },
    };
  };

  // Initial launch passes 1s window -> overlay closes, terminal is watched for later ticks.
  shellMod.runLaunchAndFocus(bdView, env.createCx(), bdView.overlayState, ["spawn", "coder", "b-launch", "--on", "local", "--json"], {
    overlayId: "ov-bd-launch",
    crashProbeDelayMs: 1,
  });
  await env.flushSpawns();
  assert.equal(env.closeOverlayCalls.length, 1);
  assert.equal(bdView.client.pruneAndGetLaunchWatches().length, 1);
  assert.equal(bdView.client.state.launchFailures.length, 0);

  // Sidebar tick 1: still live (pass null stateOverrides so shared client watches are preserved)
  env.props = { role: "sidebar" };
  const sbView = createView("sidebar", { role: "sidebar" }, null);
  sbView.client = bdView.client;
  sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, sbView.client.snapshot());
  lifecycleMod.maybeProbeRecentLaunches(sbView, env.createCx());
  await env.flushSpawns();
  assert.equal(bdView.client.state.launchFailures.length, 0);
  assert.equal(bdView.client.pruneAndGetLaunchWatches().length, 1);

  // Worker crashes before tick 2
  workerPhase = "crashed";
  lifecycleMod.maybeProbeRecentLaunches(sbView, env.createCx());
  await env.flushSpawns();

  assert.equal(bdView.client.pruneAndGetLaunchWatches().length, 0, "crashed watch should be removed");
  assert.equal(bdView.client.state.launchFailures.length, 1, "delayed crash must persist launch failure");
  const failure = bdView.client.state.launchFailures[0];
  assert.equal(failure.agent, "coder");
  assert.equal(failure.beadId, "b-launch");
  assert.equal(failure.exitCode, 2);
  assert.deepEqual(failure.lastLines, ["Connecting...", "Fatal: invalid API key"]);

  // Sidebar badge + error toast notification
  sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, sbView.client.snapshot());
  assert.equal(env.setBadgeCalls.at(-1), "1");
  assert.ok(env.notifyCalls.some((n) => n.level === "error" && /Launch failed: coder/.test(n.title)));

  // Inbox renders persistent Launch failed card with last lines, Retry, and Dismiss
  const inboxProps = { role: "panel" };
  env.props = inboxProps;
  env.sharedMap.set(SHARED_KEYS.VIEW, "inbox");
  const inboxView = createView("panel", inboxProps, null);
  inboxView.client = bdView.client;
  const inboxTree = renderWithGuard(env, () =>
    inboxMod.renderInbox(inboxView, env.createCx(), env.theme, inboxView.client.snapshot()),
  );
  assertDescriptiveTooltips(inboxTree, "inbox-launch-failed");
  const inboxCard = findById(inboxTree, `inbox-launch-failed-${failure.id}`);
  assert.ok(inboxCard, "expected persistent Launch failed card in Inbox");
  const inboxText = collectText(inboxCard).join(" ");
  assert.ok(inboxText.includes("LAUNCH FAILED"));
  assert.ok(inboxText.includes("Fatal: invalid API key"));

  // Bead Detail re-opened for b-launch also displays the persistent Launch failed card
  env.props = bdProps;
  const bdReopened = createView("overlay", bdProps, null);
  bdReopened.client = bdView.client;
  const bdTree = renderWithGuard(env, () =>
    beadDetailMod.renderBeadDetailOverlay(bdReopened, env.createCx(), env.theme, bdReopened.client.snapshot(), bdReopened.overlayState),
  );
  assertDescriptiveTooltips(bdTree, "bead-detail-launch-failed");
  const bdCard = findById(bdTree, "ov-bead-launch-failed-0");
  assert.ok(bdCard, "expected persistent Launch failed card in Bead Detail");
  assert.ok(collectText(bdCard).join(" ").includes("Fatal: invalid API key"));

  // Clicking Retry on Inbox card re-runs spawn and clears persistent failure when live
  findById(inboxTree, `inbox-launch-failed-${failure.id}-retry`)._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(retryCalls, 2);
  assert.equal(bdView.client.state.launchFailures.length, 0);
  assert.match(inboxView.inbox.askStatus, /Retried launch/);
});

test("13. Dismiss removes persistent Launch failed card cleanly", () => {
  const env = resetHerdrTestEnv();
  const state = makeRichState();
  const panelView = createView("panel", { role: "panel" }, state);
  panelView.client.recordLaunchFailures([
    {
      id: "launch:1:t-gone",
      terminal: "t-gone",
      hcTarget: "t-gone",
      agent: "reviewer",
      team: "coding",
      beadId: "",
      project: "",
      machine: "local",
      exitCode: 1,
      reason: "",
      lastLines: ["Error: bad flag"],
      summary: "reviewer exited (exit 1): Error: bad flag",
      retryArgs: ["spawn", "reviewer", "--json"],
      createdAt: 1,
    },
  ]);

  const tree1 = renderWithGuard(env, () =>
    inboxMod.renderInbox(panelView, env.createCx(), env.theme, panelView.client.snapshot()),
  );
  const dismissBtn = findById(tree1, "inbox-launch-failed-launch:1:t-gone-dismiss");
  assert.ok(dismissBtn);
  dismissBtn._handlers.click({}, env.createCx());
  assert.equal(panelView.client.state.launchFailures.length, 0);
});

test("14. renderLoadTeamOverlay renders Team name field defaulting to preset name, tracks switches, passes --title, omits when cleared, and validates 1-60 printable ASCII", async () => {
  const env = resetHerdrTestEnv({ machines: [{ name: "local", layout: "ready" }] });
  const state = makeRichState();
  state.teams.push({
    slug: "review",
    name: "Code Review Team",
    launch_mode: "lead",
    project: "alpha",
    repo: "/Users/test/work/app",
    default_machine: "local",
    lead: "planner",
    members: [
      { agent: "planner", role: "Lead", count: 1, auto_spawn: true, machine: null, prompt: "" },
    ],
  });

  const ltProps = { role: "overlay", overlay: "ov-lt-title", overlayKind: "load-team", teamSlug: "coding", machine: "local" };
  env.props = ltProps;
  const ltView = createView("overlay", ltProps, state);
  const launchedArgs = [];
  ltView.client.runTeamCli = async (args) => {
    launchedArgs.push(args);
    return { ok: true, data: { lead_terminal: "local/t9" } };
  };

  const treeInitial = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  assert.ok(findById(treeInitial, "ov-team-title-wrap"), "expected Team name input wrapper");
  await env.flushSpawns();
  assert.equal(ltView.overlayState.teamTitle, "Coding Team");
  assert.equal(ltView.overlayState.teamTitleInput.value(), "Coding Team");
  assert.equal(ltView.overlayState.teamTitleDirty, false);

  // Switching preset while !teamTitleDirty updates default to new preset's name
  findById(treeInitial, "ov-team-review")._handlers.click({}, env.createCx());
  const treeReview = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  await env.flushSpawns();
  assert.equal(ltView.overlayState.teamTitle, "Code Review Team");
  assert.equal(ltView.overlayState.teamTitleInput.value(), "Code Review Team");

  // Launch with default passes --title "Code Review Team"
  findById(treeReview, "ov-team-launch")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(launchedArgs.length, 1);
  assert.equal(launchedArgs[0][launchedArgs[0].indexOf("--title") + 1], "Code Review Team");

  // Typing custom Team name sets teamTitleDirty, preserves across preset switch, and passes --title
  ltView.overlayState.teamTitleInput.set_value("Auth Refactor");
  ltView.overlayState.teamTitleInput._emit("change", {}, env.createCx());
  assert.equal(ltView.overlayState.teamTitleDirty, true);
  findById(treeReview, "ov-team-coding")._handlers.click({}, env.createCx());
  const treeCustom = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  await env.flushSpawns();
  assert.equal(ltView.overlayState.teamTitle, "Auth Refactor");
  findById(treeCustom, "ov-team-launch")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(launchedArgs.length, 2);
  assert.equal(launchedArgs[1][launchedArgs[1].indexOf("--title") + 1], "Auth Refactor");

  // Clearing optional Team name omits --title
  ltView.overlayState.teamTitleInput.set_value("   ");
  ltView.overlayState.teamTitleInput._emit("change", {}, env.createCx());
  const treeBlank = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  findById(treeBlank, "ov-team-launch")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(launchedArgs.length, 3);
  assert.ok(!launchedArgs[2].includes("--title"));

  // >60 chars and non-ASCII block launch in preflight
  for (const badName of ["x".repeat(61), "Team \u00e9", "Bad\nLine"]) {
    ltView.overlayState.teamTitleInput.set_value(badName);
    ltView.overlayState.teamTitleInput._emit("change", {}, env.createCx());
    const treeBad = renderWithGuard(env, () =>
      loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
    );
    const blockers = findById(treeBad, "ov-team-preflight-blockers");
    assert.ok(blockers, `expected blocker for invalid team name ${JSON.stringify(badName)}`);
    assert.ok(collectText(blockers).join(" ").includes("1-60 printable ASCII"));
    assert.equal(findById(treeBad, "ov-team-launch")._handlers.click, undefined);
  }
});

test("15. Sidebar Lead card and Room header display team.title instead of agent name while members keep own titles", () => {
  const leadAddr = "local/t-lead";
  const workerAddr = "local/t-worker";
  const env = resetHerdrTestEnv({
    machines: [{ name: null, layout: "ready" }],
    terminals: [
      {
        address: leadAddr,
        name: "planner-term",
        state: "live",
        status: "idle",
        labels: {
          "team.agent": "planner",
          "team.lead": "1",
          "team.persistent": "1",
          "team.project": "alpha",
          "team.title": "Auth Refactor",
        },
      },
      {
        address: workerAddr,
        name: "coder-term",
        state: "live",
        status: "working",
        labels: {
          "team.agent": "coder",
          "team.parent": leadAddr,
          "team.persistent": "1",
          "team.project": "alpha",
          "team.title": "Coder",
        },
      },
    ],
    agents: [
      { address: leadAddr, status: "idle", space_name: "work", focused: true },
      { address: workerAddr, status: "working", space_name: "work" },
    ],
    focused: { terminal: leadAddr, agent: leadAddr },
  });
  const state = makeRichState();

  const cards = helpersMod.collectAgentCards(state, env.agents, env.terminals, env.focused);
  const leadCard = cards.find((c) => c.address === leadAddr);
  const workerCard = cards.find((c) => c.address === workerAddr);
  assert.equal(leadCard.displayName, "Auth Refactor");
  assert.equal(workerCard.displayName, "Coder");

  const sbView = createView("sidebar", {}, state);
  const sbTree = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  const leadCardText = collectText(findById(sbTree, `team-agent-card-${leadAddr}`)).join(" ");
  const workerCardText = collectText(findById(sbTree, `team-agent-card-${workerAddr}`)).join(" ");
  assert.ok(leadCardText.includes("Auth Refactor"));
  assert.ok(!leadCardText.includes("Planner"));
  assert.ok(workerCardText.includes("Coder"));

  const rmHdrView = createView("room-header", {}, state);
  const rmHdrTree = renderWithGuard(env, () =>
    roomMod.renderRoomHeader(rmHdrView, env.createCx(), env.theme, state),
  );
  const hdrText = collectText(findById(rmHdrTree, "team-room-header")).join(" ");
  assert.ok(hdrText.includes("Auth Refactor"));
  assert.ok(!hdrText.includes("Planner"));
});

test("16. Load Team pins preset list outside ov-team-body (zero nested scrollbars), sets flex_none, renders all 8+ presets, and enables search for >4 presets", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: "gpu-offline", layout: "unavailable" }],
  });
  const eightTeams = Array.from({ length: 8 }, (_, i) => ({
    slug: `team-${String(i + 1).padStart(2, "0")}`,
    name: `Team ${String(i + 1).padStart(2, "0")}`,
    project: i % 2 === 0 ? "alpha" : "beta",
    launch_mode: i % 2 === 0 ? "team" : "lead",
    description: `Preset description for team ${i + 1}`,
    default_machine: i === 0 ? "gpu-offline" : "local",
    repo: "/Users/test/work/app",
    lead: "planner",
    members: [
      { agent: "planner", role: "Lead", count: 1, auto_spawn: true, machine: null, prompt: "" },
      { agent: "coder", role: "Implementer", count: 1, auto_spawn: false, machine: null, prompt: "" },
    ],
  }));
  const state = makeRichState();
  state.teams = eightTeams;

  const ltProps = { role: "overlay", overlay: "ov-lt-scroll", overlayKind: "load-team", teamSlug: "team-01" };
  env.props = ltProps;
  const ltView = createView("overlay", ltProps, state);
  renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  await env.flushSpawns();
  let tree = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );

  const pinnedTop = findById(tree, "ov-team-pinned-top");
  const ltBody = findById(tree, "ov-team-body");
  const presetList = findById(tree, "ov-team-preset-list");
  assert.ok(pinnedTop, "expected ov-team-pinned-top container");
  assert.ok(ltBody, "expected ov-team-body container");
  assert.ok(presetList, "expected ov-team-preset-list container");
  assert.ok(pinnedTop._calls.some(([m]) => m === "flex_none"), "ov-team-pinned-top must be flex_none()");
  assert.ok(findById(pinnedTop, "ov-team-offline"), "offline banner must be pinned in ov-team-pinned-top");
  assert.ok(findById(pinnedTop, "ov-team-preset-list"), "preset list must live inside ov-team-pinned-top");
  assert.equal(findById(ltBody, "ov-team-preset-list"), null, "ov-team-preset-list must NOT be a descendant of ov-team-body");
  assert.equal(findById(ltBody, "ov-team-offline"), null, "offline banner must NOT be inside scrollable ov-team-body");
  assert.ok(presetList._calls.some(([m]) => m === "flex_none"), "ov-team-preset-list must call flex_none()");
  assert.equal(presetList._calls.find(([m]) => m === "h")?.[1]?.[0], 180, "8 presets must cap preset list height at 180px");

  // Walk entire tree to ensure zero nested overflow_y_scrollbar() containers.
  const nestedScrollPairs = [];
  function walkScroll(node, ancestorScrollId) {
    if (!node || typeof node !== "object") return;
    const hasScroll = Array.isArray(node._calls) && node._calls.some(([m]) => m === "overflow_y_scrollbar");
    const nodeId = node._id || node.tag || "<anon>";
    if (hasScroll && ancestorScrollId) {
      nestedScrollPairs.push([ancestorScrollId, nodeId]);
    }
    const nextAncestor = hasScroll ? nodeId : ancestorScrollId;
    for (const child of node._children || []) {
      walkScroll(child, nextAncestor);
    }
  }
  walkScroll(tree, "");
  assert.deepEqual(nestedScrollPairs, [], "Load Team overlay must have zero nested overflow_y_scrollbar containers");

  // Search enabled for 8 teams and all 8 preset cards rendered without truncation.
  assert.ok(findById(tree, "ov-team-search"), "8-team fleet must render preset search input");
  assert.equal(collectText(findById(tree, "ov-team-preset-count")).join(""), "8");
  for (let i = 1; i <= 8; i++) {
    const slug = `team-${String(i).padStart(2, "0")}`;
    assert.ok(findById(presetList, `ov-team-${slug}`), `expected preset ${slug} inside ov-team-preset-list`);
  }

  // Filtering narrows list to matching bottom preset (team-08) and clears cleanly.
  ltView.overlayState.teamSearchInput.set_value("team 08");
  ltView.overlayState.teamSearchInput._emit("change", {}, env.createCx());
  tree = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  assert.ok(findById(tree, "ov-team-team-08"));
  assert.equal(findById(tree, "ov-team-team-01"), null);
  assert.equal(collectText(findById(tree, "ov-team-preset-count")).join(""), "1 of 8");

  // Short 4-team state hides search input while still pinning preset list outside ov-team-body.
  const shortState = makeRichState();
  shortState.teams = eightTeams.slice(0, 4);
  const shortView = createView("overlay", { ...ltProps, overlay: "ov-lt-4" }, shortState);
  const shortTree = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(shortView, env.createCx(), env.theme, shortState, shortView.overlayState),
  );
  assert.equal(findById(shortTree, "ov-team-search"), null, "4 presets must keep search input hidden");
  assert.equal(findById(findById(shortTree, "ov-team-body"), "ov-team-preset-list"), null);
});
