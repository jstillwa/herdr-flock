import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  helpersMod,
  sidebarMod,
  bulkExitMod,
  terminalDialogsMod,
  panelsMod,
  findById,
  collectText,
  assertNonEchoTooltips,
  makeBaseState as _makeBaseState,
  createView as _createView,
  renderWithGuard,
} from "./_mod_test_helpers.mjs";

const constantsMod = await import("../herdr/mods/team/constants.js");
const batchSteerMod = await import("../herdr/mods/team/views/overlays/batch_steer.js");
const { SHARED_KEYS } = constantsMod;

function makeBaseState(overrides = {}) {
  return _makeBaseState({
    identityStatus: "none",
    identityContext: null,
    identityError: "",
    ...overrides,
  });
}

function createView(role, propOverrides = {}, clientStateOverrides = null) {
  return _createView(role, propOverrides, clientStateOverrides || {}, { replaceState: true });
}

function makeSidebarEnv() {
  return resetHerdrTestEnv({
    agents: [
      { address: "local/t1", status: "blocked", space_name: "Alpha", seq: 40 },
      { address: "local/t2", status: "working", space_name: "Beta", seq: 30 },
      { address: "box/t3", status: "done", space_name: "Gamma", seq: 20 },
      { address: "box/t4", status: "idle", space_name: "Delta", seq: 10 },
    ],
    terminals: [
      { address: "local/t1", name: "Alpha", state: "live", status: "blocked", labels: { "team.agent": "alpha", "team.lead": "1", "team.project": "p1" } },
      { address: "local/t2", name: "Beta", state: "live", status: "working", labels: { "team.agent": "beta", "team.parent": "local/t1", "team.project": "p1" } },
      { address: "box/t3", name: "Gamma", state: "live", status: "done", labels: { "team.agent": "gamma" } },
      { address: "box/t4", name: "Delta", state: "live", status: "idle", labels: { "team.agent": "delta" } },
    ],
    focused: { agent: "local/t1", terminal: "local/t1" },
  });
}

test("1. Multi-select Ctrl/Cmd-click toggle, Shift-click range, Esc/Clear reset, visible marking, and zero render side effects", () => {
  const env = makeSidebarEnv();
  const state = makeBaseState();
  const sbView = createView("sidebar", {}, state);

  // Initial render produces no render-time side effects
  const tree0 = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  assert.equal(env.sharedCalls.length, 0);
  assert.equal(env.runCalls.length, 0);
  assert.equal(env.hcCalls.length, 0);
  assert.equal(env.openOverlayCalls.length, 0);
  assert.equal(findById(tree0, "team-agents-selected-count"), null);

  // Ctrl-click toggles local/t1 on without focusing Room
  findById(tree0, "team-agent-card-local/t1")._handlers.click({ modifiers: { control: true } }, env.createCx());
  assert.deepEqual(env.sharedMap.get(SHARED_KEYS.SELECTED_AGENTS), ["local/t1"]);
  assert.equal(env.runCalls.length, 0);

  // Cmd-click (platform: true) toggles box/t3 on
  const tree1 = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(tree1, "team-agent-selected-local/t1"), "selected badge missing for local/t1");
  assert.equal(findById(tree1, "team-agent-selected-local/t2"), null);
  assert.equal(collectText(findById(tree1, "team-agents-selected-count")).join(""), "1 selected");

  findById(tree1, "team-agent-card-box/t3")._handlers.click({ modifiers: { platform: true } }, env.createCx());
  assert.deepEqual(env.sharedMap.get(SHARED_KEYS.SELECTED_AGENTS), ["local/t1", "box/t3"]);
  assert.equal(env.runCalls.length, 0);

  // Ctrl-click local/t1 again toggles it off
  const tree2 = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  assert.equal(collectText(findById(tree2, "team-agents-selected-count")).join(""), "2 selected");
  findById(tree2, "team-agent-card-local/t1")._handlers.click({ modifiers: { control: true } }, env.createCx());
  assert.deepEqual(env.sharedMap.get(SHARED_KEYS.SELECTED_AGENTS), ["box/t3"]);

  // Shift-click local/t1 selects range [local/t1, local/t2, box/t3] (anchor was box/t3? No, anchor updated to local/t1 on toggle off! Wait: let's test anchor from box/t3 -> Shift-click box/t4 and local/t1)
  // First click box/t3 with Cmd (off) then Cmd (on) to anchor at box/t3, then Shift-click local/t1 (upward range)
  const tree3 = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  findById(tree3, "team-agent-card-local/t1")._handlers.click({ modifiers: { control: true } }, env.createCx());
  const tree3b = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  // Anchor is now local/t1; Shift-click box/t3 selects [local/t1, local/t2, box/t3]
  findById(tree3b, "team-agent-card-box/t3")._handlers.click({ modifiers: { shift: true } }, env.createCx());
  assert.deepEqual(env.sharedMap.get(SHARED_KEYS.SELECTED_AGENTS), ["local/t1", "local/t2", "box/t3"]);

  // Collapse Lead local/t1 (hides local/t2) -> Shift-click box/t4 skips collapsed local/t2
  env.sharedMap.set(SHARED_KEYS.COLLAPSED_LEADS, ["local/t1"]);
  const treeCollapsed = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  assert.equal(findById(treeCollapsed, "team-agent-card-local/t2"), null);
  findById(treeCollapsed, "team-agent-card-box/t4")._handlers.click({ modifiers: { shift: true } }, env.createCx());
  assert.deepEqual(env.sharedMap.get(SHARED_KEYS.SELECTED_AGENTS), ["local/t1", "box/t3", "box/t4"]);

  // Esc clears selection and stops propagation
  const escCx = env.createCx();
  treeCollapsed._handlers.key_down({ key: "escape" }, escCx);
  assert.equal(escCx.stopped, true);
  assert.deepEqual(env.sharedMap.get(SHARED_KEYS.SELECTED_AGENTS), []);

  // Re-select two cards and test Clear button + plain click
  const treeCleared = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  assert.equal(findById(treeCleared, "team-agents-selected-count"), null);
  findById(treeCleared, "team-agent-card-local/t1")._handlers.click({ modifiers: { control: true } }, env.createCx());
  findById(treeCleared, "team-agent-card-box/t3")._handlers.click({ modifiers: { control: true } }, env.createCx());
  const treeTwo = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  findById(treeTwo, "team-agents-selected-clear")._handlers.click({}, env.createCx());
  assert.deepEqual(env.sharedMap.get(SHARED_KEYS.SELECTED_AGENTS), []);

  // Plain click clears selection if active and focuses Room
  findById(treeTwo, "team-agent-card-local/t1")._handlers.click({ modifiers: { control: true } }, env.createCx());
  findById(treeTwo, "team-agent-card-box/t3")._handlers.click({ modifiers: { control: true } }, env.createCx());
  const treeBeforePlain = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  findById(treeBeforePlain, "team-agent-card-box/t4")._handlers.click({}, env.createCx());
  assert.deepEqual(env.sharedMap.get(SHARED_KEYS.SELECTED_AGENTS), []);
  assert.equal(env.runCalls.filter((c) => c.cmd === "agent.focus").length, 1);
  assert.equal(env.runCalls.find((c) => c.cmd === "agent.focus").args.terminal, "box/t4");
});

test("2. Right-click on selected card opens N agents bulk menu; right-click on unselected or single card opens single agent-menu", () => {
  const env = makeSidebarEnv();
  const state = makeBaseState();
  const sbView = createView("sidebar", {}, state);

  // Select 1 card -> right-click opens single agent-menu
  env.sharedMap.set(SHARED_KEYS.SELECTED_AGENTS, ["local/t1"]);
  const tree1 = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  findById(tree1, "team-agent-card-local/t1")._handlers["mouse_down:right"]({}, env.createCx());
  assert.equal(env.openOverlayCalls.length, 1);
  assert.equal(env.openOverlayCalls[0].props.overlayKind, "agent-menu");

  // Select 3 cards -> right-click unselected box/t4 opens single agent-menu
  env.sharedMap.set(SHARED_KEYS.SELECTED_AGENTS, ["local/t1", "local/t2", "box/t3"]);
  const tree3 = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  findById(tree3, "team-agent-card-box/t4")._handlers["mouse_down:right"]({}, env.createCx());
  assert.equal(env.openOverlayCalls.length, 2);
  assert.equal(env.openOverlayCalls[1].props.overlayKind, "agent-menu");
  assert.equal(env.openOverlayCalls[1].props.target.address, "box/t4");

  // Right-click selected card local/t2 opens agent-bulk-menu with 3 targets
  const rCx = env.createCx();
  findById(tree3, "team-agent-card-local/t2")._handlers["mouse_down:right"]({}, rCx);
  assert.equal(rCx.stopped, true);
  assert.equal(env.openOverlayCalls.length, 3);
  const bulkProps = env.openOverlayCalls[2].props;
  assert.equal(bulkProps.overlayKind, "agent-bulk-menu");
  assert.equal(bulkProps.targets.length, 3);
  assert.deepEqual(bulkProps.targets.map((t) => t.address), ["local/t1", "local/t2", "box/t3"]);

  // Render agent-bulk-menu and verify title + 3 bulk actions + tooltips
  env.props = { ...bulkProps, overlay: "ov-bulk-1" };
  const menuView = createView("overlay", env.props, state);
  const menuTree = renderWithGuard(env, () =>
    panelsMod.renderOverlay(menuView, env.createCx(), env.theme, state),
  );
  assert.equal(collectText(findById(menuTree, "ov-bulk-agent-menu-title")).join(""), "3 agents");
  assert.ok(findById(menuTree, "ov-bulk-agent-menu-cmd")?._handlers?.click);
  assert.ok(findById(menuTree, "ov-bulk-agent-menu-conclude")?._handlers?.click);
  assert.ok(findById(menuTree, "ov-bulk-agent-menu-exit")?._handlers?.click);
  assertNonEchoTooltips(menuTree, "agent-bulk-menu");
});

test("3. Bulk Send /conclude-task and Send command call per-target hc send once per card and report per-target failures", async () => {
  const targets = [
    { address: "local/t1", displayName: "Alpha", agentSlug: "alpha" },
    { address: "local/t2", displayName: "Beta", agentSlug: "beta" },
    { address: "box/t3", displayName: "Gamma", agentSlug: "gamma" },
  ];

  // 3a. Bulk Send /conclude-task: all succeed -> 3 hc send calls + 3 logMessage calls + closes overlay
  const envOk = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "agent-bulk-menu", overlay: "ov-bulk-ok", targets },
    hcImpl: async () => ({ code: 0, stdout: "", stderr: "" }),
  });
  const okState = makeBaseState();
  const okView = createView("overlay", envOk.props, okState);
  const loggedOk = [];
  okView.client.logMessage = async (p) => {
    loggedOk.push(p);
    return p;
  };
  const okTree = renderWithGuard(envOk, () =>
    panelsMod.renderOverlay(okView, envOk.createCx(), envOk.theme, okState),
  );
  findById(okTree, "ov-bulk-agent-menu-conclude")._handlers.click({}, envOk.createCx());
  await envOk.flushSpawns();
  assert.deepEqual(
    envOk.hcCalls.map((c) => c.args),
    [
      ["send", "--", "local/t1", "/conclude-task"],
      ["send", "--", "local/t2", "/conclude-task"],
      ["send", "--", "box/t3", "/conclude-task"],
    ],
  );
  assert.equal(loggedOk.length, 3);
  assert.equal(envOk.closeOverlayCalls.length, 1);
  assert.equal(envOk.notifyCalls[0].level, "success");

  // 3b. Partial failure on Send /conclude-task: keeps menu open and reports per-target results
  const envPart = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "agent-bulk-menu", overlay: "ov-bulk-part", targets },
    hcImpl: async (args) => {
      if (args.includes("local/t2")) return { code: 1, stdout: "", stderr: "pane dead" };
      return { code: 0, stdout: "", stderr: "" };
    },
  });
  const partView = createView("overlay", envPart.props, okState);
  partView.client.logMessage = async (p) => p;
  const partTree = renderWithGuard(envPart, () =>
    panelsMod.renderOverlay(partView, envPart.createCx(), envPart.theme, okState),
  );
  findById(partTree, "ov-bulk-agent-menu-conclude")._handlers.click({}, envPart.createCx());
  await envPart.flushSpawns();
  assert.equal(envPart.hcCalls.length, 3, "must still attempt remaining targets on failure");
  assert.equal(envPart.closeOverlayCalls.length, 0, "must keep menu open on partial failure");
  assert.equal(partView.overlayState.results.length, 3);
  assert.equal(partView.overlayState.results[0].ok, true);
  assert.equal(partView.overlayState.results[1].ok, false);
  assert.match(partView.overlayState.results[1].detail, /pane dead/);
  assert.equal(partView.overlayState.results[2].ok, true);
  assert.equal(envPart.notifyCalls[0].level, "warning");
  const partAfterTree = renderWithGuard(envPart, () =>
    panelsMod.renderOverlay(partView, envPart.createCx(), envPart.theme, okState),
  );
  assert.ok(findById(partAfterTree, "ov-bulk-agent-menu-results"));
  assert.match(collectText(findById(partAfterTree, "ov-bulk-agent-menu-error")).join(""), /Beta: pane dead/);

  // 3c. Clicking Send command... opens send-command dialog with chips, and chip + Send sends to all targets
  const envCmdOpen = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "agent-bulk-menu", overlay: "ov-bulk-cmd", targets },
  });
  const openCmdView = createView("overlay", envCmdOpen.props, okState);
  const openCmdTree = renderWithGuard(envCmdOpen, () =>
    panelsMod.renderOverlay(openCmdView, envCmdOpen.createCx(), envCmdOpen.theme, okState),
  );
  findById(openCmdTree, "ov-bulk-agent-menu-cmd")._handlers.click({}, envCmdOpen.createCx());
  assert.equal(envCmdOpen.openOverlayCalls.length, 1);
  const cmdProps = envCmdOpen.openOverlayCalls[0].props;
  assert.equal(cmdProps.overlayKind, "send-command");
  assert.equal(cmdProps.scopeLabel, "3 agents");
  assert.equal(cmdProps.targets.length, 3);

  const envCmd = resetHerdrTestEnv({
    props: { ...cmdProps, overlay: "ov-cmd-bulk" },
    hcImpl: async () => ({ code: 0, stdout: "", stderr: "" }),
  });
  const cmdView = createView("overlay", envCmd.props, okState);
  cmdView.client.logMessage = async (p) => p;
  const cmdTree = renderWithGuard(envCmd, () =>
    panelsMod.renderOverlay(cmdView, envCmd.createCx(), envCmd.theme, okState),
  );
  assert.equal(collectText(findById(cmdTree, "ov-cmd-chip-2")).join(""), "/compact");
  findById(cmdTree, "ov-cmd-chip-2")._handlers.click({}, envCmd.createCx());
  const cmdTree2 = renderWithGuard(envCmd, () =>
    panelsMod.renderOverlay(cmdView, envCmd.createCx(), envCmd.theme, okState),
  );
  findById(cmdTree2, "ov-cmd-send")._handlers.click({}, envCmd.createCx());
  await envCmd.flushSpawns();
  assert.deepEqual(
    envCmd.hcCalls.map((c) => c.args),
    [
      ["send", "--", "local/t1", "/compact"],
      ["send", "--", "local/t2", "/compact"],
      ["send", "--", "box/t3", "/compact"],
    ],
  );
  assert.equal(envCmd.closeOverlayCalls.length, 1);
});

test("4. Bulk Exit confirms batch once, calls terminal.kill for local and hc kill for remote, removes exited from selection, and renders per-target results", async () => {
  const targets = [
    { address: "local/t1", displayName: "Alpha" },
    { address: "box/t3", displayName: "Gamma" },
    { address: "box/t4", displayName: "Delta" },
  ];
  const env = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "confirm-bulk-exit", overlay: "ov-exit-1", targets },
    hcImpl: async (args) => {
      if (args[0] === "kill" && args[1] === "box/t4") {
        return { code: 1, stdout: "", stderr: "remote unreachable" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });
  env.sharedMap.set(SHARED_KEYS.SELECTED_AGENTS, ["local/t1", "box/t3", "box/t4"]);
  const state = makeBaseState();
  const exitView = createView("overlay", env.props, state);

  // Step 1: confirmation UI
  const confirmTree = renderWithGuard(env, () =>
    panelsMod.renderOverlay(exitView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(confirmTree, "ov-bulk-exit-row-0"));
  assert.ok(findById(confirmTree, "ov-bulk-exit-row-1"));
  assert.ok(findById(confirmTree, "ov-bulk-exit-row-2"));
  assertNonEchoTooltips(confirmTree, "confirm-bulk-exit-step1");

  // Confirm batch exit -> local uses run("terminal.kill"), remote uses hc(["kill", ...])
  findById(confirmTree, "ov-bulk-exit-confirm")._handlers.click({}, env.createCx());
  await env.flushSpawns();

  assert.deepEqual(
    env.runCalls.map((c) => [c.cmd, c.args]),
    [["terminal.kill", { terminal: "local/t1" }]],
  );
  assert.deepEqual(
    env.hcCalls.map((c) => c.args),
    [
      ["kill", "box/t3"],
      ["kill", "box/t4"],
    ],
  );
  // Exited cards removed from selection, failed card retained
  assert.deepEqual(env.sharedMap.get(SHARED_KEYS.SELECTED_AGENTS), ["box/t4"]);
  assert.equal(env.closeOverlayCalls.length, 0, "results screen stays open until Close");
  assert.equal(env.notifyCalls[0].level, "warning");

  // Step 2: per-target results UI
  const resultsTree = renderWithGuard(env, () =>
    panelsMod.renderOverlay(exitView, env.createCx(), env.theme, state),
  );
  assert.equal(collectText(findById(resultsTree, "ov-bulk-exit-results-summary")).join(""), "2 exited, 1 failed, 0 excluded");
  assert.match(collectText(findById(resultsTree, "ov-bulk-exit-result-0")).join(" "), /Exited.*Alpha/);
  assert.match(collectText(findById(resultsTree, "ov-bulk-exit-result-1")).join(" "), /Exited.*Gamma/);
  assert.match(collectText(findById(resultsTree, "ov-bulk-exit-result-2")).join(" "), /Failed.*Delta.*remote unreachable/);
  assertNonEchoTooltips(resultsTree, "confirm-bulk-exit-results");

  findById(resultsTree, "ov-bulk-exit-close")._handlers.click({}, env.createCx());
  assert.equal(env.closeOverlayCalls.length, 1);
  assert.equal(env.closeOverlayCalls[0].id, "ov-exit-1");
});

test("5. Identity rules: unresolved runs are excluded with reason, canonical routes translate, and checking() is a no-op", async () => {
  const idCtx = helpersMod.buildIdentityContext(
    { core: { id: "A-local", name: "mac-local" } },
    { machines: [{ id: "B-remote", name: "box", state: "connected" }] },
  );

  const env = resetHerdrTestEnv({
    agents: [
      { address: "t1", status: "blocked", space_name: "LocalAgent", seq: 30 },
      { address: "box/t2", status: "working", space_name: "RemoteAgent", seq: 20 },
      { address: "t3", status: "idle", space_name: "LegacyRunAgent", seq: 10 },
    ],
    terminals: [
      { address: "t1", name: "LocalAgent", state: "live", status: "blocked", labels: { "team.run": "r-local" } },
      { address: "box/t2", name: "RemoteAgent", state: "live", status: "working", labels: { "team.run": "r-remote" } },
      { address: "t3", name: "LegacyRunAgent", state: "live", status: "idle", labels: { "team.run": "r-unresolved" } },
    ],
    hcImpl: async () => ({ code: 0, stdout: "", stderr: "" }),
  });

  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: idCtx,
    runs: [
      { id: "r-local", machine: "core:A-local", terminal: "core:A-local/t1", status: "running" },
      { id: "r-remote", machine: "core:B-remote", terminal: "core:B-remote/t2", status: "running" },
      {
        id: "r-unresolved",
        machine: "legacy-host",
        terminal: "legacy-host/t3",
        identity_state: "unresolved",
        repair_reasons: ["machine:noncanonical"],
        status: "running",
      },
    ],
  });

  const sbView = createView("sidebar", {}, state);
  const sbTree = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );

  // Select all 3 cards (t1 -> box/t2 -> t3 via Shift-click) and right-click t1
  findById(sbTree, "team-agent-card-t1")._handlers.click({ modifiers: { control: true } }, env.createCx());
  const sbTree2 = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  findById(sbTree2, "team-agent-card-t3")._handlers.click({ modifiers: { shift: true } }, env.createCx());
  const sbTree3 = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  findById(sbTree3, "team-agent-card-t1")._handlers["mouse_down:right"]({}, env.createCx());
  const bulkProps = env.openOverlayCalls[0].props;
  assert.equal(bulkProps.targets.length, 3);

  // Send /conclude-task excludes unresolved r-unresolved with reason and only sends to t1 & box/t2
  env.props = { ...bulkProps, overlay: "ov-id-menu" };
  const menuView = createView("overlay", env.props, state);
  menuView.client.logMessage = async (p) => p;
  const menuTree = renderWithGuard(env, () =>
    panelsMod.renderOverlay(menuView, env.createCx(), env.theme, state),
  );
  assert.match(collectText(menuTree).join(" "), /2 ready, 1 unresolved/);
  findById(menuTree, "ov-bulk-agent-menu-conclude")._handlers.click({}, env.createCx());
  await env.flushSpawns();

  assert.deepEqual(
    env.hcCalls.map((c) => c.args),
    [
      ["send", "--", "t1", "/conclude-task"],
      ["send", "--", "box/t2", "/conclude-task"],
    ],
  );
  assert.equal(env.closeOverlayCalls.length, 0, "excluded target keeps overlay open to report reason");
  assert.equal(menuView.overlayState.results.length, 3);
  const exclSend = menuView.overlayState.results.find((r) => r.address === "t3");
  assert.equal(exclSend.status, "excluded");
  assert.match(exclSend.detail, /machine:noncanonical/);

  // Bulk Exit excludes unresolved t3 with reason, kills t1 via terminal.kill and box/t2 via hc kill
  env.hcCalls.length = 0;
  env.runCalls.length = 0;
  env.props = { role: "overlay", overlayKind: "confirm-bulk-exit", overlay: "ov-id-exit", targets: bulkProps.targets };
  const exitView = createView("overlay", env.props, state);
  const exitConfirmTree = renderWithGuard(env, () =>
    panelsMod.renderOverlay(exitView, env.createCx(), env.theme, state),
  );
  assert.match(collectText(findById(exitConfirmTree, "ov-bulk-exit-row-2")).join(" "), /Excluded.*machine:noncanonical/);

  findById(exitConfirmTree, "ov-bulk-exit-confirm")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(
    env.runCalls.map((c) => [c.cmd, c.args]),
    [["terminal.kill", { terminal: "t1" }]],
  );
  assert.deepEqual(
    env.hcCalls.map((c) => c.args),
    [["kill", "box/t2"]],
  );
  assert.equal(exitView.overlayState.results.length, 3);
  assert.equal(exitView.overlayState.results[2].status, "excluded");
  assert.match(exitView.overlayState.results[2].detail, /machine:noncanonical/);

  // checking() no-op: sendRawToTargets and executeBulkExit must do nothing when checking() is true
  const envCheck = resetHerdrTestEnv({
    checking: true,
    props: { role: "overlay", overlayKind: "confirm-bulk-exit", overlay: "ov-chk", targets: bulkProps.targets },
  });
  const chkView = createView("overlay", envCheck.props, state);
  chkView.client.logMessage = async () => {
    throw new Error("must not call logMessage during checking()");
  };
  envCheck.checking = true;
  panelsMod.sendRawToTargets(chkView, envCheck.createCx(), bulkProps.targets, "/conclude-task");
  panelsMod.executeBulkExit(chkView, envCheck.createCx(), bulkProps.targets);
  assert.equal(envCheck.spawns.length, 0);
  await envCheck.flushSpawns();
  assert.equal(envCheck.totalSpawns, 0);
  assert.equal(envCheck.hcCalls.length, 0);
  assert.equal(envCheck.runCalls.length, 0);
  assert.equal(envCheck.notifyCalls.length, 0);
});

test("6. F13: overlay action helpers rely on initOverlayState and never lazily fabricate view.overlayState", async () => {
  const env = resetHerdrTestEnv({
    props: {
      role: "overlay",
      overlay: "ov-no-state",
      target: { address: "local/t1", displayName: "Alpha" },
      targets: [{ address: "local/t1", displayName: "Alpha", agentSlug: "alpha" }],
    },
  });
  const fakeView = { client: { snapshot: () => ({}), runTeamCli: async () => ({ ok: true }), logMessage: async () => null }, bumpRefresh: () => {} };
  const cx = env.createCx();

  batchSteerMod.sendBatchViaTeamSend(fakeView, cx, env.props.targets, "/status");
  batchSteerMod.reassignBatchViaTeamAssign(fakeView, cx, env.props.targets, "b-1");
  bulkExitMod.executeBulkExit(fakeView, cx, env.props.targets);
  terminalDialogsMod.sendRawToTargets(fakeView, cx, env.props.targets, "/status");
  terminalDialogsMod.submitRenameTerminal(fakeView, cx);
  terminalDialogsMod.submitSendCommand(fakeView, cx);
  assert.equal(env.spawns.length, 0);
  await env.flushSpawns();

  assert.equal(fakeView.overlayState, undefined, "must not lazily fabricate view.overlayState");
  assert.equal(env.totalSpawns, 0);
  assert.equal(env.hcCalls.length, 0);
  assert.equal(env.runCalls.length, 0);
});
