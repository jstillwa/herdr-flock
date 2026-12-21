import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

import {
  MOD_ROOT,
  resetHerdrTestEnv,
  helpersMod,
  sidebarMod,
  roomMod,
  shellsMod,
  lifecycleMod,
  findById,
  getCallArgs,
  lastTooltip,
  makeBaseIdentityCtx,
  makeBaseState,
  createView,
  renderWithGuard,
} from "./_mod_test_helpers.mjs";

const constantsMod = await import("../herdr/mods/team/constants.js");
const roomContextMod = await import("../herdr/mods/team/views/room/context.js");
const roomTabsMod = await import("../herdr/mods/team/views/room/tabs.js");
const shellsActionsMod = await import("../herdr/mods/team/views/shells/actions.js");
const shellsDataMod = await import("../herdr/mods/team/views/shells/data.js");
const launchProbeMod = await import("../herdr/mods/team/views/overlays/launch_probe.js");
const windowControlsMod = await import("../herdr/mods/team/views/window_controls.js");
const queueMod = await import("../herdr/mods/team/views/helpers/queue.js");

test("1. terminal_kind.js breaks the 3-way circular import and queue.js exports resolveUiTerminalAddress", async () => {
  const tkPath = path.join(MOD_ROOT, "views", "helpers", "terminal_kind.js");
  assert.ok(fs.existsSync(tkPath), "expected views/helpers/terminal_kind.js to exist");

  const tkSrc = fs.readFileSync(tkPath, "utf8");
  assert.doesNotMatch(tkSrc, /from\s+["'][^"']*(?:cards|focus|shells\/data)\.js["']/, "terminal_kind.js must not import cards.js, focus.js, or shells/data.js");

  const cardsSrc = fs.readFileSync(path.join(MOD_ROOT, "views", "helpers", "cards.js"), "utf8");
  const focusSrc = fs.readFileSync(path.join(MOD_ROOT, "views", "helpers", "focus.js"), "utf8");
  assert.doesNotMatch(cardsSrc, /from\s+["']\.\.\/shells\/data\.js["']/, "cards.js must not import from shells/data.js");
  assert.doesNotMatch(focusSrc, /from\s+["']\.\.\/shells\/data\.js["']/, "focus.js must not import from shells/data.js");

  const tkMod = await import("../herdr/mods/team/views/helpers/terminal_kind.js");
  for (const sym of [
    "SHELL_PROGRAM_KEYS",
    "isShellProgram",
    "isShellTerminal",
    "isShellAddress",
    "isRoomShellFocusAddr",
    "matchesLocalNormalizedAddr",
    "isTerminalLive",
  ]) {
    assert.ok(tkMod[sym] !== undefined, `terminal_kind.js must export ${sym}`);
    assert.equal(shellsDataMod[sym], tkMod[sym], `shells/data.js must re-export ${sym} from terminal_kind.js`);
  }

  assert.equal(tkMod.isTerminalLive(null), false);
  assert.equal(tkMod.isTerminalLive({ address: "t1", state: "finished" }), false);
  assert.equal(tkMod.isTerminalLive({ address: "t1", state: "live" }), true);
  assert.equal(tkMod.isTerminalLive({ address: "t1" }), true);
  assert.equal(tkMod.matchesLocalNormalizedAddr("t1", "local/t1"), true);
  assert.equal(tkMod.matchesLocalNormalizedAddr("local/t1", "t1"), true);
  assert.equal(tkMod.matchesLocalNormalizedAddr("box/t1", "t1"), false);

  assert.equal(typeof queueMod.resolveUiTerminalAddress, "function");
  const idCtx = makeBaseIdentityCtx("dev-box-01");
  assert.equal(queueMod.resolveUiTerminalAddress("t1", idCtx, []), "t1");
  assert.equal(
    queueMod.resolveUiTerminalAddress("core:A-local/t1", idCtx, [{ address: "t1", state: "live" }]),
    "t1",
  );
  assert.equal(
    queueMod.resolveUiTerminalAddress("core:B-remote/t9", idCtx, [{ address: "dev-box-01/t9", state: "live" }]),
    "dev-box-01/t9",
  );
  assert.equal(queueMod.resolveUiTerminalAddress("core:Z-unknown/t9", idCtx, []), "");
});

test("2. Companion shell labeled team.shell=1 running a foreground program never morphs into an agent card, stays pinned in collectRoomShells, and survives maybeRecoverExitedRoomShell", () => {
  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const env = resetHerdrTestEnv({
    agents: [
      { address: "t1", status: "working", space_name: "Coder" },
      // Even if Herdr reports the companion shell in agents() while running an interactive CLI
      { address: "t-shell-1", status: "working", space_name: "Shell" },
    ],
    terminals: [
      {
        address: "t1",
        name: "coder",
        state: "live",
        status: "working",
        cwd: "/work/repo",
        program: { key: "claude", name: "Claude Code", shell: false, agent: true },
        labels: { "team.agent": "coder" },
      },
      {
        address: "t-shell-1",
        name: "companion-vim",
        state: "live",
        status: "working",
        cwd: "/tmp/other",
        program: { key: "node", name: "node", shell: false, agent: false },
        labels: { "team.shell": "1", "team.parent": "core:A-local/t1" },
      },
    ],
    focused: { terminal: "t-shell-1", agent: null },
  });
  env.sharedMap.set("team.view", "room");
  env.sharedMap.set("team.selectedTerminal", "t1");
  env.sharedMap.set("team.roomActiveTerminal", "t-shell-1");

  const state = makeBaseState({ identityStatus: "ready", identityContext: idCtx });

  // 2a. Companion shell never morphs into a Sidebar agent card
  const cards = helpersMod.collectAgentCards(state, env.agents, env.terminals, env.focused);
  assert.equal(cards.some((c) => c.address === "t-shell-1"), false, "team.shell=1 must never become an agent card");
  assert.equal(cards.find((c) => c.address === "t1")?.focused, true, "owning agent t1 must remain highlighted");

  // 2b. Even when viewing Shells/board, Sidebar stays highlighted on SELECTED_TERMINAL when focused() is a shell
  env.sharedMap.set("team.view", "shells");
  const cardsInShells = helpersMod.collectAgentCards(state, env.agents, env.terminals, env.focused);
  assert.equal(
    cardsInShells.find((c) => c.address === "t1")?.focused,
    true,
    "Sidebar must stay highlighted on SELECTED_TERMINAL while viewing Shells",
  );
  env.sharedMap.set("team.view", "room");

  // 2c. Pinned in collectRoomShells even when program.shell === false AND team.shell label is missing
  env.terminals[1].labels = {};
  const ctx = roomContextMod.getRoomContext(state, createView("room-header", {}, state));
  const shellData = shellsDataMod.collectRoomShells(ctx, state, env.terminals, env.machines);
  assert.ok(
    shellData.matching.some((s) => s.address === "t-shell-1"),
    "active Room companion shell running foreground command must stay pinned in collectRoomShells().matching",
  );

  // 2d. maybeRecoverExitedRoomShell must NOT steal focus while shell is live running a foreground program
  const sbView = createView("sidebar", {}, state);
  env.runCalls.length = 0;
  const recovered = lifecycleMod.maybeRecoverExitedRoomShell(sbView, env.createCx());
  assert.equal(recovered, false, "live companion shell running node must not trigger recovery");
  assert.equal(env.sharedMap.get("team.roomActiveTerminal"), "t-shell-1");
  assert.equal(env.runCalls.length, 0);
});

test("3. maybeRecoverExitedRoomShell ignores 1-tick transient blips, recovers on 2nd missing tick or finished state, and respects COMPOSER_FOCUSED", () => {
  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const env = resetHerdrTestEnv({
    terminals: [
      { address: "t1", state: "live", status: "idle", labels: { "team.agent": "coder" } },
      { address: "dev-box-01/t-shell-r", state: "live", program: { key: "bash", shell: true } },
    ],
  });
  env.sharedMap.set("team.view", "room");
  env.sharedMap.set("team.selectedTerminal", "t1");
  env.sharedMap.set("team.roomActiveTerminal", "dev-box-01/t-shell-r");
  const state = makeBaseState({ identityStatus: "ready", identityContext: idCtx });
  const sbView = createView("sidebar", {}, state);

  // 3a. 1-tick transient remote blip (absent once) -> does NOT recover
  const savedShell = env.terminals.pop();
  assert.equal(lifecycleMod.maybeRecoverExitedRoomShell(sbView, env.createCx()), false);
  assert.equal(env.sharedMap.get("team.roomActiveTerminal"), "dev-box-01/t-shell-r");
  assert.equal(env.runCalls.length, 0);

  // Reappears on next tick -> resets missing counter
  env.terminals.push(savedShell);
  assert.equal(lifecycleMod.maybeRecoverExitedRoomShell(sbView, env.createCx()), false);

  // Disappears again: tick 1 ignored, tick 2 recovers!
  env.terminals.pop();
  assert.equal(lifecycleMod.maybeRecoverExitedRoomShell(sbView, env.createCx()), false);
  assert.equal(lifecycleMod.maybeRecoverExitedRoomShell(sbView, env.createCx()), true);
  assert.equal(env.sharedMap.get("team.roomActiveTerminal"), "");
  assert.ok(env.runCalls.some((c) => c.cmd === "agent.focus" && c.args?.terminal === "t1"));

  // 3b. Finished state recovers immediately, EXCEPT does NOT steal keyboard focus when COMPOSER_FOCUSED is true
  env.runCalls.length = 0;
  env.terminals.push({ ...savedShell, state: "finished" });
  env.sharedMap.set("team.roomActiveTerminal", "dev-box-01/t-shell-r");
  env.sharedMap.set(constantsMod.SHARED_KEYS.COMPOSER_FOCUSED, true);
  assert.equal(lifecycleMod.maybeRecoverExitedRoomShell(sbView, env.createCx()), true);
  assert.equal(env.sharedMap.get("team.roomActiveTerminal"), "");
  assert.equal(
    env.runCalls.some((c) => c.cmd === "agent.focus"),
    false,
    "must not steal keyboard focus when composer is focused",
  );
});

test("4. dispatchTerminalSlotFocus skips 40ms retry on same-view switch, invalidates stale retries via monotonic seq, and aborts on COMPOSER_FOCUSED or ROOM_ACTIVE_TERMINAL", () => {
  // 4a. Composer focus/blur keeps SHARED_KEYS.COMPOSER_FOCUSED in sync
  assert.equal(constantsMod.SHARED_KEYS.COMPOSER_FOCUSED, "team.composer_focused");
  const env = resetHerdrTestEnv({
    terminals: [
      { address: "t1", state: "live", status: "idle" },
      { address: "t2", state: "live", status: "idle" },
      { address: "t-shell-1", state: "live", program: { key: "zsh", shell: true } },
    ],
  });
  const compView = createView("room-composer", {}, makeBaseState());
  compView.composerInput._emit("focus", {}, env.createCx());
  assert.equal(env.sharedMap.get(constantsMod.SHARED_KEYS.COMPOSER_FOCUSED), true);
  compView.composerInput._emit("blur", {}, env.createCx());
  assert.equal(env.sharedMap.get(constantsMod.SHARED_KEYS.COMPOSER_FOCUSED), false);

  // 4b. Already on "room" -> skips 40ms retry timer!
  env.sharedMap.set("team.view", "room");
  env.timers.length = 0;
  env.runCalls.length = 0;
  helpersMod.focusAgentInRoom("t1", env.createCx());
  assert.equal(env.timers.length, 0, "same-view focusAgentInRoom must not schedule redundant 40ms retry");

  // 4c. Switching board -> room schedules 40ms retry, but aborts if COMPOSER_FOCUSED becomes true
  env.sharedMap.set("team.view", "board");
  env.timers.length = 0;
  env.runCalls.length = 0;
  helpersMod.focusAgentInRoom("t1", env.createCx());
  assert.equal(env.timers.length, 1);
  env.sharedMap.set(constantsMod.SHARED_KEYS.COMPOSER_FOCUSED, true);
  env.runAfterTimers(40);
  assert.equal(
    env.runCalls.filter((c) => c.cmd === "agent.focus").length,
    1,
    "40ms retry must abort when composer is focused",
  );
  env.sharedMap.set(constantsMod.SHARED_KEYS.COMPOSER_FOCUSED, false);

  // 4d. Switching board -> room schedules 40ms retry, but aborts if ROOM_ACTIVE_TERMINAL becomes non-empty
  env.sharedMap.set("team.view", "board");
  env.timers.length = 0;
  env.runCalls.length = 0;
  helpersMod.focusAgentInRoom("t1", env.createCx());
  env.sharedMap.set("team.roomActiveTerminal", "t-shell-1");
  env.runAfterTimers(40);
  assert.equal(
    env.runCalls.filter((c) => c.cmd === "agent.focus").length,
    1,
    "40ms retry must abort when companion shell tab is active",
  );
  env.sharedMap.set("team.roomActiveTerminal", "");

  // 4e. Newer dispatch invalidates earlier 40ms timer via monotonic seq even if same address re-dispatched
  env.sharedMap.set("team.view", "board");
  env.timers.length = 0;
  env.runCalls.length = 0;
  helpersMod.focusAgentInRoom("t1", env.createCx());
  helpersMod.focusAgentInRoom("t2", env.createCx());
  env.sharedMap.set("team.selectedTerminal", "t1");
  env.runAfterTimers(40);
  assert.equal(
    env.runCalls.filter((c) => c.cmd === "agent.focus" && c.args?.terminal === "t1").length,
    1,
    "earlier 40ms retry for t1 must be invalidated by newer dispatch seq",
  );

  // 4f. focusAgentInRoom resolves canonical address using default terminals() when opts.terminals omitted
  const idCtx = makeBaseIdentityCtx("dev-box-01");
  env.runCalls.length = 0;
  helpersMod.focusAgentInRoom("core:A-local/t1", env.createCx(), { identityContext: idCtx });
  assert.ok(
    env.runCalls.some((c) => c.cmd === "agent.focus" && c.args?.terminal === "t1"),
    "focusAgentInRoom must default opts.terminals to terminals() for canonical routing",
  );
});

test("5. Room stays anchored to live SELECTED_TERMINAL on focused() drift, focusRoomShellTab/openShellsView anchor owner, and restoreRoomTerminalFocus handles vim shell + dead selected", () => {
  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const env = resetHerdrTestEnv({
    agents: [
      { address: "t1", status: "working", space_name: "Alpha" },
      { address: "t2", status: "idle", space_name: "Beta" },
    ],
    terminals: [
      { address: "t1", name: "alpha", state: "live", status: "working", cwd: "/repo/a", labels: { "team.agent": "coder" } },
      { address: "t2", name: "beta", state: "live", status: "idle", cwd: "/repo/b", labels: { "team.agent": "qa" } },
      { address: "t-shell-1", name: "vim-shell", state: "live", cwd: "/repo/b", program: { key: "vim", name: "vim", shell: false } },
    ],
    focused: { agent: "t1", terminal: "t1" },
  });
  const state = makeBaseState({ identityStatus: "ready", identityContext: idCtx });

  // 5a. getRoomContext prefers live SELECTED_TERMINAL ("t2") even if Herdr native focused() drifted to "t1"
  env.sharedMap.set("team.selectedTerminal", "t2");
  const ctxAnchored = roomContextMod.getRoomContext(state, createView("room-header", {}, state));
  assert.equal(ctxAnchored?.address, "t2", "Room must stay anchored to live SELECTED_TERMINAL despite focused() drift");

  // 5b. If SELECTED_TERMINAL is dead ("finished"), getRoomContext falls back to live focused()
  env.terminals[1].state = "finished";
  const ctxDeadSel = roomContextMod.getRoomContext(state, createView("room-header", {}, state));
  assert.equal(ctxDeadSel?.address, "t1", "dead SELECTED_TERMINAL must fall through to live focused agent");
  env.terminals[1].state = "live";

  // 5c. focusRoomShellTab anchors SELECTED_TERMINAL to opts.ownerAddress before focusing shell
  env.sharedMap.set("team.selectedTerminal", "");
  env.focused = { agent: "t2", terminal: "t2" };
  helpersMod.focusRoomShellTab("t-shell-1", env.createCx(), { ownerAddress: "t2", terminals: env.terminals });
  assert.equal(env.sharedMap.get("team.selectedTerminal"), "t2", "focusRoomShellTab must anchor SELECTED_TERMINAL to ownerAddress");

  // 5d. openShellsView anchors empty SELECTED_TERMINAL to live non-shell focused agent before focusing shell
  env.sharedMap.set("team.selectedTerminal", "");
  env.focused = { agent: "t2", terminal: "t2" };
  env.terminals[2].program = { key: "zsh", name: "zsh", shell: true };
  shellsActionsMod.openShellsView(env.createCx(), { state, terminals: env.terminals });
  assert.equal(env.sharedMap.get("team.selectedTerminal"), "t2", "openShellsView must anchor empty SELECTED_TERMINAL");

  // 5e. restoreRoomTerminalFocus keeps companion shell alive even when running vim (program.shell === false)
  env.terminals[2].program = { key: "vim", name: "vim", shell: false };
  env.sharedMap.set("team.selectedTerminal", "t2");
  env.sharedMap.set("team.roomActiveTerminal", "t-shell-1");
  env.sharedMap.set("team.view", "shells");
  env.runCalls.length = 0;
  helpersMod.restoreRoomTerminalFocus(env.createCx(), { identityContext: idCtx, terminals: env.terminals });
  assert.equal(env.sharedMap.get("team.roomActiveTerminal"), "t-shell-1");
  assert.ok(env.runCalls.some((c) => c.cmd === "agent.focus" && c.args?.terminal === "t-shell-1"));

  // 5f. restoreRoomTerminalFocus falls back from dead SELECTED_TERMINAL and persists SELECTED_TERMINAL
  env.terminals[1].state = "finished";
  env.sharedMap.set("team.selectedTerminal", "t2");
  env.sharedMap.set("team.roomActiveTerminal", "t-shell-1");
  env.sharedMap.set("team.view", "shells");
  env.runCalls.length = 0;
  helpersMod.restoreRoomTerminalFocus(env.createCx(), { identityContext: idCtx, terminals: env.terminals });
  assert.equal(env.sharedMap.get("team.selectedTerminal"), "t1", "restoreRoomTerminalFocus must persist fallback SELECTED_TERMINAL");
  assert.equal(env.sharedMap.get("team.roomActiveTerminal"), "");
  assert.ok(env.runCalls.some((c) => c.cmd === "agent.focus" && c.args?.terminal === "t1"));
});

test("6. spawnRoomCompanionShell labels spawned shell, respects originOwner/view switch, and respects COMPOSER_FOCUSED; detached launch_probe shows toast instead of stealing focus", async () => {
  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const env = resetHerdrTestEnv({
    agents: [
      { address: "t1", status: "working" },
      { address: "t2", status: "idle" },
    ],
    terminals: [
      { address: "t1", name: "alpha", state: "live", status: "working", cwd: "/repo/a", labels: { "team.agent": "coder" } },
      { address: "t2", name: "beta", state: "live", status: "idle", cwd: "/repo/b", labels: { "team.agent": "qa" } },
    ],
    focused: { agent: "t1", terminal: "t1" },
  });
  const state = makeBaseState({ identityStatus: "ready", identityContext: idCtx });
  const hdrView = createView("room-header", {}, state);

  // 6a. User switches SELECTED_TERMINAL to t2 before spawned shell appears -> abort focusing shell!
  env.sharedMap.set("team.view", "room");
  env.sharedMap.set("team.selectedTerminal", "t1");
  const ctx1 = roomContextMod.getRoomContext(state, hdrView);
  roomTabsMod.spawnRoomCompanionShell(ctx1, state, hdrView, env.createCx());
  env.sharedMap.set("team.selectedTerminal", "t2");
  env.terminals.push({
    address: "t-shell-new-1",
    name: "zsh",
    state: "live",
    cwd: "/repo/a",
    program: { key: "zsh", shell: true },
    labels: {},
  });
  env.runCalls.length = 0;
  env.runAfterTimers(120);
  assert.equal(
    env.runCalls.some((c) => c.cmd === "agent.focus" && c.args?.terminal === "t-shell-new-1"),
    false,
    "must not steal focus when user switched selected agent while shell spawned",
  );

  // 6b. When user stays on t1 and composer is focused -> labels shell and sets ROOM_ACTIVE_TERMINAL without calling agent.focus
  env.sharedMap.set("team.selectedTerminal", "t1");
  env.sharedMap.set(constantsMod.SHARED_KEYS.COMPOSER_FOCUSED, true);
  env.hcCalls.length = 0;
  env.timers.length = 0;
  roomTabsMod.spawnRoomCompanionShell(ctx1, state, hdrView, env.createCx());
  env.terminals.push({
    address: "t-shell-new-2",
    name: "zsh",
    state: "live",
    cwd: "/repo/a",
    program: { key: "zsh", shell: true },
    labels: {},
  });
  env.runCalls.length = 0;
  env.runAfterTimers(120);
  await env.flushSpawns();
  assert.equal(env.sharedMap.get("team.roomActiveTerminal"), "t-shell-new-2");
  assert.equal(
    env.runCalls.some((c) => c.cmd === "agent.focus"),
    false,
    "must not steal focus via agent.focus when composer is focused",
  );
  assert.ok(
    env.hcCalls.some((c) => c.args[0] === "label" && c.args[1] === "t-shell-new-2" && c.args.includes("team.shell=1")),
    "expected fire-and-forget hc label team.shell=1 team.parent=... on newly spawned companion shell",
  );

  // 6c. Detached background launch_probe must NOT call focusAgentInRoom if user navigated away or composer is focused
  env.sharedMap.set("team.view", "board");
  env.sharedMap.set(constantsMod.SHARED_KEYS.COMPOSER_FOCUSED, false);
  const bgTasks = [];
  const bgView = createView("panel", {}, state);
  bgView.client._hasBgLoop = true;
  bgView.client.enqueueBgTask = (fn) => bgTasks.push(fn);
  bgView.client.runTeamCli = async () => ({
    ok: true,
    data: { terminal_addr: "t2", agent: "qa" },
  });
  const ov = { busy: false, error: "", kind: "spawn-agent" };
  launchProbeMod.runLaunchAndFocus(bgView, env.createCx(), ov, ["spawn", "qa"], {
    detachOnBgHost: true,
    focusRoom: true,
    crashProbeDelayMs: 0,
    backoffMs: [],
  });
  // User navigates from board -> inbox before bg launch finishes
  env.sharedMap.set("team.view", "inbox");
  env.runCalls.length = 0;
  env.notifyCalls.length = 0;
  assert.equal(bgTasks.length, 1);
  await bgTasks[0](env.createCx());
  assert.equal(
    env.runCalls.some((c) => c.cmd === "agent.focus"),
    false,
    "detached bg launch must not steal focus after user navigated away",
  );
  assert.ok(env.notifyCalls.length >= 1, "detached bg launch should show status toast when not stealing focus");
});

test("7. Room composer preserves draft across canonical -> bare transition, agent_card fixes temp tooltip, and Close caption SVG tints white on hover", () => {
  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const env = resetHerdrTestEnv({
    window: {
      platform: "windows",
      titlebar: "none",
      buttons: true,
      maximized: false,
      fullscreen: false,
      active: true,
      visible: true,
    },
    agents: [{ address: "t1", status: "idle", space_name: "TempCoder" }],
    terminals: [
      {
        address: "t1",
        name: "temp-coder",
        state: "live",
        status: "idle",
        cwd: "/repo/a",
        labels: { "team.agent": "coder", "team.run": "r-temp" },
      },
    ],
    focused: { agent: "t1", terminal: "t1" },
  });
  env.sharedMap.set("team.selectedTerminal", "t1");

  // 7a. Composer draft preserved on canonical -> bare key transition for same address
  const stateCanon = makeBaseState({ identityStatus: "ready", identityContext: idCtx });
  const compView = createView("room-composer", {}, stateCanon);
  renderWithGuard(env, () => roomMod.renderRoomComposer(compView, env.createCx(), env.theme, stateCanon));
  compView.composerText = "Important unfinished draft";
  compView.composerInput.set_value("Important unfinished draft");
  compView.composerDraftsByAddr[compView.composerLastTerminalKey] = "Important unfinished draft";
  assert.equal(compView.composerLastTerminalKey, "core:A-local/t1");

  const stateBare = makeBaseState({ identityStatus: "unavailable", identityContext: null });
  renderWithGuard(env, () => roomMod.renderRoomComposer(compView, env.createCx(), env.theme, stateBare));
  assert.equal(compView.composerLastTerminalKey, "t1");
  assert.equal(
    compView.composerText,
    "Important unfinished draft",
    "draft must survive canonical -> bare key transition for same address",
  );

  // 7b. Sidebar depth-0 non-persistent managed card tooltip includes "temp" (fixes dead card.isManaged)
  const stateTemp = makeBaseState({
    identityStatus: "ready",
    identityContext: idCtx,
    runs: [{ id: "r-temp", agent: "coder", machine: "core:A-local", terminal: "core:A-local/t1", status: "running", is_temp: true }],
  });
  const sbView = createView("sidebar", {}, stateTemp);
  const sbTree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, stateTemp));
  const cardEl = findById(sbTree, "team-agent-card-t1");
  assert.ok(cardEl, "expected depth-0 temp card");
  assert.match(lastTooltip(cardEl), /\btemp\b/, "managed non-persistent depth-0 card tooltip must include temp");

  // 7c. Windows Close caption button tints child SVG white (#ffffff) on hover
  const controls1 = windowControlsMod.renderWindowCaptionButtons(env.theme);
  const closeBtn1 = findById(controls1, "team-win-close");
  assert.ok(closeBtn1, "expected #team-win-close");
  const hoverCall = closeBtn1._calls.find(([m]) => m === "on_hover");
  assert.ok(hoverCall && typeof hoverCall[1]?.[0] === "function", "expected on_hover handler on #team-win-close");
  hoverCall[1][0](true, env.createCx());
  const controlsHovered = windowControlsMod.renderWindowCaptionButtons(env.theme);
  const closeSvgHovered = findById(controlsHovered, "team-win-close")?._children?.[0];
  assert.deepEqual(
    getCallArgs(closeSvgHovered, "text_color"),
    ["#ffffff"],
    "Close caption button child SVG must tint #ffffff while hovered",
  );
  // Reset hover state cleanly
  hoverCall[1][0](false, env.createCx());
});

test("8. composer separates flags with -- (C-191) and migrates/releases send locks across identity discovery (C-190)", async () => {
  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const env = resetHerdrTestEnv({
    agents: [{ address: "t1", status: "idle" }],
    terminals: [{ address: "t1", name: "alpha", state: "live", status: "idle", cwd: "/repo/a" }],
    focused: { agent: "t1", terminal: "t1" },
  });
  const pendingState = makeBaseState({ identityStatus: "pending", identityContext: null });
  const view = createView("room-composer", {}, pendingState);

  const cliArgs = [];
  let resolveSend = null;
  view.client.runTeamCli = (args) => {
    cliArgs.push(args);
    return new Promise((resolve) => { resolveSend = resolve; });
  };

  // 8a. Send "--help" while identity is pending -> "--" precedes [addr, msg], lock acquires under raw key.
  view.composerText = "--help";
  roomMod.submitRoomComposer(view, env.createCx(), pendingState);
  await new Promise((r) => setImmediate(r));
  assert.equal(cliArgs.length, 1);
  assert.deepEqual(cliArgs[0], [
    "send",
    "--mode",
    "send",
    "--kind",
    "request",
    "--from",
    "human",
    "--json",
    "--",
    "t1",
    "--help",
  ]);
  assert.equal(view.sending, true);

  // Identity resolves mid-flight -> render migrates lock to canonical key.
  const readyState = makeBaseState({ identityStatus: "ready", identityContext: idCtx });
  renderWithGuard(env, () => roomMod.renderRoomComposer(view, env.createCx(), env.theme, readyState));
  assert.equal(view.composerSendingAddrs.has("core:A-local/t1"), true);
  assert.equal(view.composerSendingAddrs.has("t1"), false);
  assert.equal(view.sending, true);

  // Complete send -> migrated lock releases cleanly (success path).
  resolveSend({ ok: true, code: 0, data: { sent: true, queued: false } });
  await env.flushSpawns();
  assert.equal(view.composerSendingAddrs.size, 0);
  assert.equal(view.sending, false);
  assert.equal(view.composerStatus, "Sent to alpha");

  // 8b. Send "--no-queue hi" while identity is pending, migrate mid-flight, then fail (rollback path).
  const pending2 = makeBaseState({ identityStatus: "pending", identityContext: null });
  const view2 = createView("room-composer", {}, pending2);
  let rejectSend = null;
  const cliArgs2 = [];
  view2.client.runTeamCli = (args) => {
    cliArgs2.push(args);
    return new Promise((resolve) => { rejectSend = () => resolve({ ok: false, error: "terminal busy" }); });
  };
  view2.composerText = "--no-queue hi";
  roomMod.submitRoomComposer(view2, env.createCx(), pending2);
  await new Promise((r) => setImmediate(r));
  assert.deepEqual(cliArgs2[0].slice(-3), ["--", "t1", "--no-queue hi"]);
  renderWithGuard(env, () => roomMod.renderRoomComposer(view2, env.createCx(), env.theme, readyState));
  assert.equal(view2.composerSendingAddrs.has("core:A-local/t1"), true);
  rejectSend();
  await env.flushSpawns();
  assert.equal(view2.composerSendingAddrs.size, 0);
  assert.equal(view2.sending, false);
  assert.equal(view2.composerError, "terminal busy");
});

test("9. companion shell and Shells panel require strict machine+folder match without pool[0]/addedAll[0] fallbacks (C-195, C-196)", async () => {
  const idCtx = makeBaseIdentityCtx("box-b");
  const env = resetHerdrTestEnv({
    machines: [{ name: "box-b", state: "connected", layout: "ready" }],
    agents: [{ address: "box-b/t1", status: "idle" }],
    terminals: [
      { address: "box-b/t1", name: "agent", state: "live", status: "idle", cwd: "/repo/a", labels: { "team.agent": "coder" } },
    ],
    focused: { agent: "box-b/t1", terminal: "box-b/t1" },
  });
  const state = makeBaseState({ identityStatus: "ready", identityContext: idCtx });
  const hdrView = createView("room-header", {}, state);
  env.sharedMap.set("team.view", "room");
  env.sharedMap.set("team.selectedTerminal", "box-b/t1");

  const fireNextPollTimer = () => {
    const idx = env.timers.findIndex((t) => t.type === "after" && t.ms === 120 && !t.ran && !t.canceled);
    assert.ok(idx >= 0, "expected a pending 120ms poll timer");
    const timer = env.timers[idx];
    timer.ran = true;
    timer.fn(env.createCx());
  };

  // 9a. Room companion shell (C-195): unrelated shell on box-b in /repo/b appears first -> must NOT be labeled or focused.
  const ctx = roomContextMod.getRoomContext(state, hdrView);
  const spawnRes = roomTabsMod.spawnRoomCompanionShell(ctx, state, hdrView, env.createCx());
  assert.equal(spawnRes.ok, true);
  env.terminals.push({
    address: "box-b/t-other",
    name: "zsh",
    state: "live",
    cwd: "/repo/b",
    program: { key: "zsh", shell: true },
    labels: {},
  });
  env.hcCalls.length = 0;
  env.runCalls.length = 0;
  fireNextPollTimer();
  await env.flushSpawns();
  assert.equal(env.hcCalls.some((c) => c.args[0] === "label" && c.args[1] === "box-b/t-other"), false);
  assert.equal(env.runCalls.some((c) => c.args?.terminal === "box-b/t-other"), false);
  assert.ok(env.timers.some((t) => t.type === "after" && t.ms === 120 && !t.ran), "must continue polling after non-matching shell");

  // Matching shell on box-b in /repo/a appears on next poll -> labeled & focused.
  env.terminals.push({
    address: "box-b/t-real",
    name: "zsh",
    state: "live",
    cwd: "/repo/a",
    program: { key: "zsh", shell: true },
    labels: {},
  });
  fireNextPollTimer();
  await env.flushSpawns();
  assert.equal(env.hcCalls.some((c) => c.args[0] === "label" && c.args[1] === "box-b/t-real"), true);

  // 9b. Shells panel (C-196): unrelated shell on local appears first -> must NOT be focused; matching shell focuses.
  const shellsMod = await import("../herdr/mods/team/views/shells/actions.js");
  env.sharedMap.set("team.view", "shells");
  env.sharedMap.set("team.selectedShell", "");
  env.runCalls.length = 0;
  env.timers.length = 0;
  const before = new Set(env.terminals.map((t) => t.address));
  shellsMod.scheduleSelectNewShell(hdrView, env.createCx(), before, { machine: "box-b", displayMachine: "box-b", folder: "/repo/a" });
  env.terminals.push({
    address: "t-local-unrelated",
    name: "zsh",
    state: "live",
    cwd: "/repo/x",
    program: { key: "zsh", shell: true },
    labels: {},
  });
  fireNextPollTimer();
  await env.flushSpawns();
  assert.equal(env.runCalls.some((c) => c.args?.terminal === "t-local-unrelated"), false);
  assert.ok(env.timers.some((t) => t.type === "after" && t.ms === 120 && !t.ran), "must continue polling after wrong-host shell");

  env.terminals.push({
    address: "box-b/t-shell-match",
    name: "zsh",
    state: "live",
    cwd: "/repo/a",
    program: { key: "zsh", shell: true },
    labels: {},
  });
  fireNextPollTimer();
  await env.flushSpawns();
  assert.equal(env.runCalls.some((c) => c.args?.terminal === "box-b/t-shell-match"), true);
});
