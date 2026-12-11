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

test("1. Clicking member in Studio Teams and Load Team opens team-member-override modal", async () => {
  const env = resetHerdrTestEnv({ machines: [{ name: "dev-02", layout: "ready" }] });
  const state = makeRichState();

  env.sharedMap.set(SHARED_KEYS.STUDIO_TAB, "teams");
  const stView = createView("panel", {}, state);
  renderWithGuard(env, () => studioMod.renderAgentsStudio(stView, env.createCx(), env.theme, state));
  await env.flushSpawns();
  const stTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(stView, env.createCx(), env.theme, state));
  assertDescriptiveTooltips(stTree, "studio-teams-member-click");

  const memBtn = findById(stTree, "studio-team-mem-name-1");
  assert.ok(memBtn, "expected clickable studio-team-mem-name-1");
  memBtn._handlers.click({}, env.createCx());
  assert.equal(env.openOverlayCalls.length, 1);
  assert.equal(env.openOverlayCalls[0].props.overlayKind, "team-member-override");
  assert.equal(env.openOverlayCalls[0].props.teamSlug, "coding");
  assert.equal(env.openOverlayCalls[0].props.agentSlug, "coder");

  const ltProps = { role: "overlay", overlay: "ov-lt-1", overlayKind: "load-team", teamSlug: "coding" };
  env.props = ltProps;
  const ltView = createView("overlay", ltProps, state);
  const ltTree = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  assertDescriptiveTooltips(ltTree, "load-team-member-click");

  const ltRow = findById(ltTree, "ov-team-member-1");
  assert.ok(ltRow?._handlers?.click, "expected clickable ov-team-member-1");
  ltRow._handlers.click({}, env.createCx());
  assert.equal(env.openOverlayCalls.length, 2);
  assert.equal(env.openOverlayCalls[1].props.overlayKind, "team-member-override");
  assert.equal(env.openOverlayCalls[1].props.agentSlug, "coder");
});

test("2. team-member-override uses model/thinking dropdowns, writes TEAM_LAUNCH_OVERRIDES, updates UI badges, and passes --member-overrides-json on launch", async () => {
  const env = resetHerdrTestEnv({ machines: [{ name: "dev-02", layout: "ready" }] });
  const state = makeRichState();

  const ovProps = {
    role: "overlay",
    overlay: "ov-mem-1",
    overlayKind: "team-member-override",
    teamSlug: "coding",
    agentSlug: "coder",
    memberRole: "Implementer",
    memberMachine: "",
    baseProfile: state.agentProfiles[1],
    existingOverride: null,
  };
  env.props = ovProps;
  const ovView = createView("overlay", ovProps, state);
  ovView.client.listHarnessModels = async (harness) => ({
    ok: true,
    data: {
      harness,
      models:
        harness === "codex"
          ? [{ id: "gpt-5.4", label: "GPT-5.4", group: "openai" }]
          : [{ id: "sonnet", label: "Sonnet", group: "anthropic" }],
    },
  });

  const tree0 = renderWithGuard(env, () =>
    registryMod.renderOverlay(ovView, env.createCx(), env.theme, state),
  );
  assert.ok(collectText(tree0).join(" ").includes("Customize Member: Coder (coder)"));
  assertDescriptiveTooltips(tree0, "team-member-override-initial");

  // Switch harness claude -> codex: incompatible thinking ("max") resets to "" and models load
  findById(tree0, "ov-mem-harness-codex")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(ovView.overlayState.harness, "codex");
  assert.equal(ovView.overlayState.thinking, "");

  // Open model & thinking popups and verify explicit non-zero Popup scroll height
  findById(tree0, "ov-mem-model")._handlers.click({}, env.createCx());
  findById(tree0, "ov-mem-thinking")._handlers.click({}, env.createCx());
  const treePopups = renderWithGuard(env, () =>
    registryMod.renderOverlay(ovView, env.createCx(), env.theme, state),
  );
  const modelScroll = findById(treePopups, "ov-mem-model-scroll");
  const thinkingScroll = findById(treePopups, "ov-mem-thinking-scroll");
  assert.ok(modelScroll && Number(getCallArgs(modelScroll, "h")?.[0]) > 0, "model popup scroll height > 0");
  assert.ok(thinkingScroll && Number(getCallArgs(thinkingScroll, "h")?.[0]) > 0, "thinking popup scroll height > 0");
  assertDescriptiveTooltips(treePopups, "team-member-override-open-popups");

  findById(treePopups, "ov-mem-model-item-0")._handlers.click({}, env.createCx());
  findById(treePopups, "ov-mem-thinking-item-xhigh")._handlers.click({}, env.createCx());
  findById(treePopups, "ov-mem-machine-dev-02")._handlers.click({}, env.createCx());
  findById(treePopups, "ov-mem-bypass")._handlers.click({}, env.createCx());
  ovView.overlayState.roleInput.set_value("Security Auditor");
  ovView.overlayState.roleInput._emit("change", {}, env.createCx());
  ovView.overlayState.promptTextarea.set_value("Check auth tokens.");
  ovView.overlayState.promptTextarea._emit("change", {}, env.createCx());

  const treeFilled = renderWithGuard(env, () =>
    registryMod.renderOverlay(ovView, env.createCx(), env.theme, state),
  );
  findById(treeFilled, "ov-mem-apply")._handlers.click({}, env.createCx());
  assert.equal(env.closeOverlayCalls.at(-1).id, "ov-mem-1");

  const stored = env.sharedMap.get(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES);
  assert.deepEqual(stored, {
    coding: {
      coder: {
        harness: "codex",
        model: "gpt-5.4",
        thinking: "xhigh",
        bypass_permissions: true,
        machine: "dev-02",
        role: "Security Auditor",
        prompt: "Check auth tokens.",
      },
    },
  });
  // Saved profile remains unmodified
  assert.equal(state.agentProfiles[1].harness, "claude");
  assert.equal(state.agentProfiles[1].model, "sonnet");

  // Studio Teams reflects customized badge
  env.sharedMap.set(SHARED_KEYS.STUDIO_TAB, "teams");
  const stView = createView("panel", {}, state);
  renderWithGuard(env, () => studioMod.renderAgentsStudio(stView, env.createCx(), env.theme, state));
  await env.flushSpawns();
  const stCustomTree = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(stView, env.createCx(), env.theme, state),
  );
  const stBadge = findById(stCustomTree, "studio-team-mem-custom-1");
  assert.ok(stBadge, "expected customized badge in Studio Teams");
  assert.ok(collectText(stBadge).join(" ").includes("codex / gpt-5.4 (xhigh)"));

  // Load Team reflects customized badge, bypass badge, effective model/thinking, and Reset overrides
  const ltProps = { role: "overlay", overlay: "ov-lt-2", overlayKind: "load-team", teamSlug: "coding" };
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
  const ltCustomTree = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  assert.ok(findById(ltCustomTree, "ov-team-member-1-custom"), "expected customized pill on roster row");
  assert.ok(findById(ltCustomTree, "ov-team-member-1-bypass"), "expected bypass badge on roster row");
  assert.ok(findById(ltCustomTree, "ov-team-reset-overrides"), "expected Reset overrides pill");
  assert.ok(collectText(findById(ltCustomTree, "ov-team-member-1")).join(" ").includes("codex / gpt-5.4 (xhigh)"));
  assertDescriptiveTooltips(ltCustomTree, "load-team-with-overrides");

  // Launch Team passes --member-overrides-json and clears overrides on success
  findById(ltCustomTree, "ov-team-launch")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(launchedArgs.length, 1);
  const flagIdx = launchedArgs[0].indexOf("--member-overrides-json");
  assert.ok(flagIdx >= 0, "expected --member-overrides-json CLI flag");
  assert.deepEqual(JSON.parse(launchedArgs[0][flagIdx + 1]), stored.coding);
  assert.deepEqual(env.sharedMap.get(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES), {});
});

test("3. Reset to profile in modal and Reset overrides in Load Team clear overrides cleanly", () => {
  const env = resetHerdrTestEnv({ machines: [{ name: "dev-02", layout: "ready" }] });
  const state = makeRichState();
  env.sharedMap.set(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES, {
    coding: { coder: { model: "opus", prompt: "Extra." } },
  });

  const ovProps = {
    role: "overlay",
    overlay: "ov-mem-reset-test",
    overlayKind: "team-member-override",
    teamSlug: "coding",
    agentSlug: "coder",
    memberRole: "Implementer",
    memberMachine: "",
    baseProfile: state.agentProfiles[1],
  };
  env.props = ovProps;
  const ovView = createView("overlay", ovProps, state);
  const tree = renderWithGuard(env, () =>
    registryMod.renderOverlay(ovView, env.createCx(), env.theme, state),
  );
  findById(tree, "ov-mem-reset")._handlers.click({}, env.createCx());
  assert.deepEqual(env.sharedMap.get(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES), {});
  assert.equal(env.closeOverlayCalls.at(-1).id, "ov-mem-reset-test");

  // Also test Reset overrides pill in Load Team
  env.sharedMap.set(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES, {
    coding: { planner: { thinking: "max" } },
  });
  const ltProps = { role: "overlay", overlay: "ov-lt-reset", overlayKind: "load-team", teamSlug: "coding" };
  env.props = ltProps;
  const ltView = createView("overlay", ltProps, state);
  const ltTree = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  findById(ltTree, "ov-team-reset-overrides")._handlers.click({}, env.createCx());
  assert.deepEqual(env.sharedMap.get(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES), {});
});

test("4. Cancel in team-member-override closes overlay without mutating TEAM_LAUNCH_OVERRIDES", () => {
  const env = resetHerdrTestEnv({ machines: [{ name: "dev-02", layout: "ready" }] });
  const state = makeRichState();
  const initialOverrides = {
    coding: { coder: { model: "opus", prompt: "Keep this." } },
  };
  env.sharedMap.set(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES, initialOverrides);

  const ovProps = {
    role: "overlay",
    overlay: "ov-mem-cancel-test",
    overlayKind: "team-member-override",
    teamSlug: "coding",
    agentSlug: "coder",
    memberRole: "Implementer",
    memberMachine: "",
    baseProfile: state.agentProfiles[1],
  };
  env.props = ovProps;
  const ovView = createView("overlay", ovProps, state);
  const tree = renderWithGuard(env, () =>
    registryMod.renderOverlay(ovView, env.createCx(), env.theme, state),
  );

  findById(tree, "ov-mem-harness-codex")._handlers.click({}, env.createCx());
  findById(tree, "ov-mem-machine-dev-02")._handlers.click({}, env.createCx());
  findById(tree, "ov-mem-bypass")._handlers.click({}, env.createCx());
  ovView.overlayState.roleInput.set_value("Temp Role");
  ovView.overlayState.roleInput._emit("change", {}, env.createCx());
  ovView.overlayState.promptTextarea.set_value("Unsaved prompt");
  ovView.overlayState.promptTextarea._emit("change", {}, env.createCx());

  findById(tree, "ov-mem-cancel")._handlers.click({}, env.createCx());
  assert.equal(env.closeOverlayCalls.at(-1).id, "ov-mem-cancel-test");
  assert.deepEqual(env.sharedMap.get(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES), initialOverrides);
});

test("5. Failed Launch Team preserves TEAM_LAUNCH_OVERRIDES, keeps overlay open, and renders ov.error", async () => {
  const env = resetHerdrTestEnv({ machines: [{ name: "dev-02", layout: "ready" }] });
  const state = makeRichState();
  const initialOverrides = {
    coding: {
      coder: {
        harness: "codex",
        model: "gpt-5.4",
        prompt: "Audit auth.",
      },
    },
  };
  env.sharedMap.set(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES, initialOverrides);

  const ltProps = { role: "overlay", overlay: "ov-lt-fail", overlayKind: "load-team", teamSlug: "coding" };
  env.props = ltProps;
  const ltView = createView("overlay", ltProps, state);
  ltView.client.runTeamCli = async () => ({ ok: false, error: "launch failed" });

  renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  await env.flushSpawns();
  const ltTree = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );

  findById(ltTree, "ov-team-launch")._handlers.click({}, env.createCx());
  await env.flushSpawns();

  assert.equal(env.closeOverlayCalls.length, 0, "failed launch must not close overlay");
  assert.equal(ltView.overlayState.error, "launch failed");
  assert.deepEqual(env.sharedMap.get(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES), initialOverrides);

  const errTree = renderWithGuard(env, () =>
    loadTeamMod.renderLoadTeamOverlay(ltView, env.createCx(), env.theme, state, ltView.overlayState),
  );
  assert.ok(collectText(errTree).join(" ").includes("launch failed"));
});

test("6. runLaunchAndFocus catches immediate crash, preserves TEAM_LAUNCH_OVERRIDES, keeps overlay open, and skips focus", async () => {
  const env = resetHerdrTestEnv({ machines: [{ name: "dev-01", layout: "ready" }] });
  const state = makeRichState();
  const initialOverrides = { coding: { coder: { model: "bad-model" } } };
  env.sharedMap.set(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES, initialOverrides);

  let getCount = 0;
  env.hcImpl = async (args) => {
    if (args[0] === "get" && args[1] === "local/t-crash" && args[2] === "--json") {
      getCount += 1;
      if (getCount === 1) {
        return { code: 0, stdout: JSON.stringify({ address: "local/t-crash", state: "live" }), stderr: "" };
      }
      return {
        code: 0,
        stdout: JSON.stringify({ address: "local/t-crash", state: "finished", exit_code: 1 }),
        stderr: "",
      };
    }
    if (args[0] === "read" && args[1] === "local/t-crash") {
      return {
        code: 0,
        stdout: 'Booting...\nError: Model "bad-model" not found\n',
        stderr: "",
      };
    }
    return { code: 0, stdout: "", stderr: "" };
  };

  const ltProps = { role: "overlay", overlay: "ov-crash", overlayKind: "load-team", teamSlug: "coding" };
  env.props = ltProps;
  const view = createView("overlay", ltProps, state);
  view.client.runTeamCli = async () => ({ ok: true, data: { lead_terminal: "local/t-crash" } });

  let onSuccessCalled = false;
  const ov = { busy: false, error: "" };
  shellMod.runLaunchAndFocus(view, env.createCx(), ov, ["teams", "launch", "coding", "--json"], {
    overlayId: "ov-crash",
    crashProbeDelayMs: 1,
    onSuccess: () => {
      onSuccessCalled = true;
      env.sharedMap.set(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES, {});
    },
  });
  await env.flushSpawns();

  assert.equal(getCount, 2, "expected hc get probe before and after sleep");
  assert.equal(ov.busy, false);
  assert.ok(ov.error.includes("exit 1"), `expected exit code in ov.error, got: ${ov.error}`);
  assert.ok(
    ov.error.includes('Error: Model "bad-model" not found'),
    `expected terminal output in ov.error, got: ${ov.error}`,
  );
  assert.equal(env.closeOverlayCalls.length, 0, "crashed launch must not close overlay");
  assert.equal(onSuccessCalled, false, "crashed launch must not invoke onSuccess");
  assert.deepEqual(env.sharedMap.get(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES), initialOverrides);
  assert.equal(
    env.runCalls.filter((c) => c.cmd === "agent.focus").length,
    0,
    "crashed launch must not focus dead terminal",
  );
});

test("7. runLaunchAndFocus succeeds normally when hc get stays live across the probe check", async () => {
  const env = resetHerdrTestEnv();
  const state = makeRichState();
  let getCount = 0;
  env.hcImpl = async (args) => {
    if (args[0] === "get" && args[1] === "local/t-ok" && args[2] === "--json") {
      getCount += 1;
      return { code: 0, stdout: JSON.stringify({ address: "local/t-ok", state: "live" }), stderr: "" };
    }
    return { code: 0, stdout: "", stderr: "" };
  };

  const ltProps = { role: "overlay", overlay: "ov-ok", overlayKind: "load-team", teamSlug: "coding" };
  env.props = ltProps;
  const view = createView("overlay", ltProps, state);
  view.client.runTeamCli = async () => ({ ok: true, data: { lead_terminal: "local/t-ok" } });

  let onSuccessCalled = false;
  const ov = { busy: false, error: "" };
  shellMod.runLaunchAndFocus(view, env.createCx(), ov, ["teams", "launch", "coding", "--json"], {
    overlayId: "ov-ok",
    crashProbeDelayMs: 1,
    onSuccess: () => {
      onSuccessCalled = true;
    },
  });
  await env.flushSpawns();

  assert.equal(getCount, 2);
  assert.equal(ov.busy, false);
  assert.equal(ov.error, "");
  assert.equal(onSuccessCalled, true);
  assert.equal(env.closeOverlayCalls.at(-1).id, "ov-ok");
  const focusCalls = env.runCalls.filter((c) => c.cmd === "agent.focus");
  assert.equal(focusCalls.length, 1);
  assert.equal(focusCalls[0].args.terminal, "local/t-ok");
});
