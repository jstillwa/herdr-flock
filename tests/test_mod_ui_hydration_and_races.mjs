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

test("createAsyncHydrator runs only latest generation A(v2) on A(v1)->B->A(v2) with notifyCount=1, and scheduleOverlayRepoSync clears ovRepo to ''", async () => {
  const env = resetHerdrTestEnv();
  const applied = [];
  const hydrator = uiMod.createAsyncHydrator(
    (name, _val) => name,
    (name, val) => {
      applied.push(`${name}:${val}`);
    },
  );

  let notifyCount = 0;
  const makeTrackedCx = () => {
    const cx = env.createCx();
    const origSpawn = cx.spawn;
    cx.spawn = (fn) =>
      origSpawn((asyncCx) => {
        const wrappedAsyncCx = {
          ...asyncCx,
          notify() {
            notifyCount += 1;
            return asyncCx.notify();
          },
        };
        return fn(wrappedAsyncCx);
      });
    return cx;
  };

  hydrator(makeTrackedCx(), "A", "v1");
  hydrator(makeTrackedCx(), "B", "vB");
  hydrator(makeTrackedCx(), "A", "v2");
  assert.equal(hydrator.isPending(), true);

  await env.flushSpawns();
  assert.deepEqual(applied, ["A:v2"]);
  assert.equal(notifyCount, 1);
  assert.equal(hydrator.isPending(), false);

  // External clear() before spawned callback runs suppresses both applyFn and asyncCx.notify()
  applied.length = 0;
  notifyCount = 0;
  hydrator(makeTrackedCx(), "A", "v3");
  assert.equal(hydrator.isPending(), true);
  hydrator.clear();
  assert.equal(hydrator.isPending(), false);
  await env.flushSpawns();
  assert.deepEqual(applied, []);
  assert.equal(notifyCount, 0);

  // Synchronous clear() inside applyFn (as loadAgentIntoEditor / scheduleAgentLoad does) must still fire asyncCx.notify() once and leave isPending() === false
  let selfClearNotifyCount = 0;
  const selfClearApplied = [];
  let selfClearingHydrator;
  selfClearingHydrator = uiMod.createAsyncHydrator(
    (name, _val) => name,
    (name, val) => {
      selfClearApplied.push(`${name}:${val}`);
      selfClearingHydrator.clear();
    },
  );
  const selfClearCx = env.createCx();
  const origSelfSpawn = selfClearCx.spawn;
  selfClearCx.spawn = (fn) =>
    origSelfSpawn((asyncCx) => {
      const wrappedAsyncCx = {
        ...asyncCx,
        notify() {
          selfClearNotifyCount += 1;
          return asyncCx.notify();
        },
      };
      return fn(wrappedAsyncCx);
    });
  selfClearingHydrator(selfClearCx, "A", "v4");
  assert.equal(selfClearingHydrator.isPending(), true);
  await env.flushSpawns();
  assert.deepEqual(selfClearApplied, ["A:v4"]);
  assert.equal(selfClearNotifyCount, 1);
  assert.equal(selfClearingHydrator.isPending(), false);

  // Switching preset from repo="/path/a" to repo="" clears overlayState.repo and overlayState.repoInput back to ""
  const envOv = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "load-team", overlay: "ov-clear-repo" },
  });
  const state = makeBaseState({
    teams: [
      {
        slug: "team-a",
        name: "Team A",
        repo: "/path/a",
        default_machine: "local",
        launch_mode: "lead",
        lead: "coder",
        members: [{ agent: "coder", role: "Dev", count: 1, auto_spawn: true }],
      },
      {
        slug: "team-b",
        name: "Team B",
        repo: "",
        default_machine: "local",
        launch_mode: "lead",
        lead: "coder",
        members: [{ agent: "coder", role: "Dev", count: 1, auto_spawn: true }],
      },
    ],
    agentProfiles: [
      { slug: "coder", display_name: "Coder", harness: "claude", model: "sonnet", role: "Dev" },
    ],
  });
  state.config.default_repo = "";

  const ovView = createView("overlay", envOv.props, state);
  ovView.overlayState.team = "team-a";
  renderWithGuard(envOv, () => panelsMod.renderOverlay(ovView, envOv.createCx(), envOv.theme, state));
  await envOv.flushSpawns();
  assert.equal(ovView.overlayState.repo, "/path/a");
  assert.equal(ovView.overlayState.repoInput.value(), "/path/a");

  ovView.overlayState.team = "team-b";
  renderWithGuard(envOv, () => panelsMod.renderOverlay(ovView, envOv.createCx(), envOv.theme, state));
  await envOv.flushSpawns();
  assert.equal(ovView.overlayState.repo, "");
  assert.equal(ovView.overlayState.repoInput.value(), "");
});

test("45. Phase 4 polish: _modeHydrator passes asyncCx.sleep, loadAgentIntoEditor falls back from raw without markdown, renderOverlay renders passive placeholder on kind mismatch, and overlays pass cx to focusAgentInRoom", async () => {
  // 45a. createAsyncHydrator passes trailing asyncCx and _modeHydrator forwards sleepFn to convertAgentProfile
  const envEd = resetHerdrTestEnv({ props: { role: "panel" } });
  const edView = createView("panel");
  const ed = edView.agentEd;
  agentEdMod.loadAgentIntoEditor(
    edView,
    { slug: "coder", display_name: "Coder", harness: "claude", model: "sonnet", role: "Worker" },
    false,
  );
  const convertOptsSeen = [];
  edView.client.convertAgentProfile = async (payload, opts = {}) => {
    convertOptsSeen.push({ payload, hasSleep: typeof opts.sleep === "function" });
    return { markdown: "---\nslug: coder\n---\n" };
  };
  envEd.sharedMap.set("team.agentEditorMode", "raw");
  ed.lastSharedMode = "form";
  const st = makeBaseState({ agentProfiles: [{ slug: "coder" }] });
  renderWithGuard(envEd, () => agentEdMod.renderAgentEditor(edView, envEd.createCx(), envEd.theme, st));
  await envEd.flushSpawns();
  assert.equal(ed.mode, "raw");
  assert.equal(convertOptsSeen.length, 1);
  assert.equal(convertOptsSeen[0].hasSleep, true);

  // 45b. loadAgentIntoEditor falls back to "form" in raw mode when markdown is missing (even for isNew: false)
  assert.equal(ed.mode, "raw");
  agentEdMod.loadAgentIntoEditor(
    edView,
    { slug: "cli-only", display_name: "CLI Only", harness: "claude", model: "sonnet", role: "Worker" },
    false,
  );
  assert.equal(ed.mode, "form");
  assert.equal(ed.rawMarkdownVal, "");
  assert.equal(ed.rawEditorSynced, false);

  // 45c. renderOverlay renders passive placeholder on kind mismatch or uninitialized overlayState with zero render side effects, and create-temp isolates ov.agentEd from view.agentEd
  const envReg = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "load-team", overlay: "ov-reg-1" },
  });
  const regView = createView("overlay", envReg.props, makeBaseState());
  const markerMismatch = { kind: "spawn-agent", customMarker: true };
  regView.overlayState = markerMismatch;
  const mismatchTree = renderWithGuard(envReg, () =>
    panelsMod.renderOverlay(regView, envReg.createCx(), envReg.theme, makeBaseState()),
  );
  assert.equal(regView.overlayState, markerMismatch, "renderOverlay must not overwrite mismatched overlayState during render");
  assert.ok(collectText(mismatchTree).join(" ").includes("Overlay not initialized."));

  const markerNoKind = { team: "seeded-no-kind", preSeeded: true };
  regView.overlayState = markerNoKind;
  const noKindTree = renderWithGuard(envReg, () =>
    panelsMod.renderOverlay(regView, envReg.createCx(), envReg.theme, makeBaseState()),
  );
  assert.equal(regView.overlayState, markerNoKind);
  assert.ok(collectText(noKindTree).join(" ").includes("Overlay not initialized."));

  const envCt = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "create-temp", overlay: "ov-ct-iso" },
  });
  const ctView = createView("overlay", envCt.props, makeBaseState());
  assert.equal(ctView.agentEd, undefined, "create-temp must not populate view.agentEd");
  assert.ok(ctView.overlayState?.agentEd, "create-temp must store agentEd on overlayState");
  const sentinelEd = { sentinel: true };
  ctView.agentEd = sentinelEd;
  renderWithGuard(envCt, () => panelsMod.renderOverlay(ctView, envCt.createCx(), envCt.theme, makeBaseState()));
  assert.equal(ctView.agentEd, sentinelEd, "rendering create-temp must not touch view.agentEd");

  // 45d. Overlays pass active cx / asyncCx to focusAgentInRoom (scheduling 40ms re-assert timer)
  const baseOvState = makeBaseState({
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    beads: [{ id: "bd-55", title: "Focus check", status: "in_progress", priority: 2 }],
    agentProfiles: [{ slug: "coder", display_name: "Coder", harness: "claude", model: "sonnet", role: "Dev", default_machine: "local" }],
    teams: [{
      slug: "core",
      name: "Core",
      default_machine: "local",
      launch_mode: "lead",
      lead: "coder",
      members: [{ agent: "coder", role: "Dev", count: 1, auto_spawn: true }],
    }],
    runs: [{ id: "r-55", bead_id: "bd-55", terminal: "core:A-local/t55", status: "running", agent: "coder", machine: "core:A-local" }],
  });

  // spawn overlay -> asyncCx
  const envSpawn = resetHerdrTestEnv({
    machines: [{ name: null, layout: "ready" }],
    props: { role: "overlay", overlayKind: "spawn-agent", overlay: "ov-sp", beadId: "", agentSlug: "coder", machine: "local", repo: "/tmp/repo" },
  });
  const spawnView = createView("overlay", envSpawn.props, baseOvState);
  spawnView.overlayState.repoProbeKey = "local|/tmp/repo";
  spawnView.overlayState.repoProbeStatus = "ok";
  spawnView.client.runTeamCli = async () => ({ ok: true, data: { terminal: "local/t55" } });
  const spawnTree = renderWithGuard(envSpawn, () => panelsMod.renderOverlay(spawnView, envSpawn.createCx(), envSpawn.theme, baseOvState));
  const spawnBtn = findById(spawnTree, "ov-spawn-submit");
  assert.ok(spawnBtn?._handlers?.click);
  spawnBtn._handlers.click({}, envSpawn.createCx());
  await envSpawn.flushSpawns();
  assert.ok(envSpawn.timers.some((t) => t.type === "after" && t.ms === 40), "spawn overlay should pass asyncCx to focusAgentInRoom");

  // load-team overlay -> asyncCx
  const envTeam = resetHerdrTestEnv({
    machines: [{ name: null, layout: "ready" }],
    props: { role: "overlay", overlayKind: "load-team", overlay: "ov-tm", beadId: "", team: "core", machine: "local", repo: "/tmp/repo" },
  });
  const teamView = createView("overlay", envTeam.props, baseOvState);
  teamView.overlayState.repo = "/tmp/repo";
  teamView.overlayState.repoDirty = true;
  teamView.overlayState.repoProbeKey = "local|/tmp/repo";
  teamView.overlayState.repoProbeStatus = "ok";
  teamView.client.runTeamCli = async () => ({ ok: true, data: { lead_terminal: "local/t55" } });
  const teamTree = renderWithGuard(envTeam, () => panelsMod.renderOverlay(teamView, envTeam.createCx(), envTeam.theme, baseOvState));
  const teamBtn = findById(teamTree, "ov-team-launch");
  assert.ok(teamBtn?._handlers?.click);
  teamBtn._handlers.click({}, envTeam.createCx());
  await envTeam.flushSpawns();
  assert.ok(envTeam.timers.some((t) => t.type === "after" && t.ms === 40), "load-team overlay should pass asyncCx to focusAgentInRoom");

  // bead-detail overlay -> spawn (asyncCx), launch team (asyncCx), and open room (evCx)
  const envBd = resetHerdrTestEnv({
    machines: [{ name: null, layout: "ready" }],
    terminals: [{ address: "local/t55", state: "live" }],
    props: { role: "overlay", overlayKind: "bead-detail", overlay: "ov-bd", beadId: "bd-55" },
  });
  const bdView = createView("overlay", envBd.props, baseOvState);
  bdView.client.runTeamCli = async () => ({ ok: true, data: { terminal: "local/t55", lead_terminal: "local/t55" } });
  const bdTree = renderWithGuard(envBd, () => panelsMod.renderOverlay(bdView, envBd.createCx(), envBd.theme, baseOvState));
  envBd.sharedMap.set("team.view", "board");
  findById(bdTree, "ov-bead-spawn-btn")._handlers.click({}, envBd.createCx());
  await envBd.flushSpawns();
  assert.equal(envBd.timers.filter((t) => t.type === "after" && t.ms === 40).length, 1);

  envBd.sharedMap.set("team.view", "board");
  findById(bdTree, "ov-bead-launch-team")._handlers.click({}, envBd.createCx());
  await envBd.flushSpawns();
  assert.equal(envBd.timers.filter((t) => t.type === "after" && t.ms === 40).length, 2);

  envBd.sharedMap.set("team.view", "board");
  findById(bdTree, "ov-bead-open-room")._handlers.click({}, envBd.createCx());
  assert.equal(envBd.timers.filter((t) => t.type === "after" && t.ms === 40).length, 3);

  // bead-menu overlay -> open room (evCx)
  const envBm = resetHerdrTestEnv({
    props: {
      role: "overlay",
      overlayKind: "bead-menu",
      overlay: "ov-bm",
      bead: { id: "bd-55", title: "Focus check", status: "in_progress", priority: 2 },
      liveTermAddr: "local/t55",
      column: "In Progress",
    },
  });
  const bmView = createView("overlay", envBm.props, baseOvState);
  const bmTree = renderWithGuard(envBm, () => panelsMod.renderOverlay(bmView, envBm.createCx(), envBm.theme, baseOvState));
  findById(bmTree, "ov-bead-menu-open-room")._handlers.click({}, envBm.createCx());
  assert.ok(envBm.timers.some((t) => t.type === "after" && t.ms === 40), "bead-menu Open Room should pass evCx to focusAgentInRoom");
});

test("71. Async races, render allocations, dropdown folder search, hydrator preserveFeedback, and Switch to Steer gating", async () => {
  const deferred = () => {
    let resolve;
    let reject;
    const promise = new Promise((res, rej) => {
      resolve = res;
      reject = rej;
    });
    return { promise, resolve, reject };
  };

  // 1. scheduleInspectPrompt per-address sequence counter and pruning of exited terminals
  {
    const env = resetHerdrTestEnv({
      terminals: [
        { address: "local/t1", name: "t1", state: "live", status: "blocked", turn: 1, cwd: "/tmp/a" },
        { address: "local/dead", name: "dead", state: "finished", status: "done", turn: 1, cwd: "/tmp/b" },
      ],
    });
    const view = createView("panel", {}, makeBaseState());
    view.inbox.promptDetailsByAddr["local/dead"] = { key: "k", loading: false, data: { questions: [] }, error: "" };
    view.inbox.promptSelectionsByAddr["local/dead"] = { 0: { optionIndices: [0] } };
    view.inbox.promptInspectSeq["local/dead"] = 3;

    const d1 = deferred();
    const d2 = deferred();
    let callIdx = 0;
    view.client.inspectTerminalPrompt = () => {
      callIdx += 1;
      return callIdx === 1 ? d1.promise : d2.promise;
    };

    const item = { address: "local/t1", machine: "local", cwd: "/tmp/a", turn: 1, prompt: { rawMsg: "Q" } };
    view.scheduleInspectPrompt(env.createCx(), item, false);
    // Dead terminal state should be pruned
    assert.equal(view.inbox.promptDetailsByAddr["local/dead"], undefined);
    assert.equal(view.inbox.promptSelectionsByAddr["local/dead"], undefined);
    assert.equal(view.inbox.promptInspectSeq["local/dead"], undefined);
    assert.equal(view.inbox.promptInspectPending.has("local/t1"), true);

    // Force second inspect while first is in flight
    view.scheduleInspectPrompt(env.createCx(), { ...item, turn: 2 }, true);
    assert.equal(view.inbox.promptInspectSeq["local/t1"], 2);

    // Slower first response resolves first -> must NOT overwrite or clear pending
    d1.resolve({ ok: true, data: { questions: [{ header: "Stale" }] } });
    await Promise.resolve();
    await Promise.resolve();
    assert.equal(view.inbox.promptInspectPending.has("local/t1"), true);
    assert.equal(view.inbox.promptDetailsByAddr["local/t1"].loading, true);

    // Second response resolves -> updates detail and clears pending
    d2.resolve({ ok: true, data: { questions: [{ header: "Fresh" }] } });
    await env.flushSpawns();
    assert.equal(view.inbox.promptInspectPending.has("local/t1"), false);
    assert.equal(view.inbox.promptDetailsByAddr["local/t1"].data.questions[0].header, "Fresh");
  }

  // 2. Shared Shepherd busy flag synchronizes across sidebar, room, board, config, and studio
  {
    const shepTerm = {
      address: "local/shep",
      name: "shepherd",
      state: "live",
      status: "idle",
      labels: { "team.shepherd": "1" },
    };
    const env = resetHerdrTestEnv({
      terminals: [shepTerm],
      agents: [{ address: "local/shep", status: "idle", space_name: "Shepherd" }],
      focused: { terminal: "local/shep" },
    });
    const st = makeBaseState({ agentProfiles: [{ slug: "coder", harness: "claude", model: "sonnet" }] });
    const sbView = createView("sidebar", {}, st);
    const hdrView = createView("room-header", {}, st);
    const compView = createView("room-composer", {}, st);
    const drawerView = createView("room-drawer", {}, st);
    const panelView = createView("panel", {}, st);

    const shepDef = deferred();
    const cliCalls = [];
    const mockCli = (args) => {
      cliCalls.push(args);
      return shepDef.promise;
    };
    hdrView.client.runTeamCli = mockCli;
    sbView.client.runTeamCli = mockCli;

    const hdrTree = renderWithGuard(env, () => roomMod.renderRoomHeader(hdrView, env.createCx(), env.theme, st));
    findById(hdrTree, "rm-shepherd-restart")._handlers.click({}, env.createCx());
    assert.equal(helpersMod.isShepherdBusy(sbView), true);
    assert.equal(helpersMod.isShepherdBusy(compView), true);
    assert.equal(helpersMod.isShepherdBusy(panelView), true);

    // Duplicate summon from sidebar is ignored and sb-nav-shepherd has no click handler while busy
    const sbBusyTree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, st));
    assert.equal(findById(sbBusyTree, "sb-nav-shepherd")._handlers.click, undefined);
    const compBusyTree = renderWithGuard(env, () => roomMod.renderRoomComposer(compView, env.createCx(), env.theme, st));
    assert.equal(findById(compBusyTree, "rm-shepherd-start-team")._handlers.click, undefined);
    const drwBusyTree = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, st));
    assert.equal(findById(drwBusyTree, "rm-shepherd-drawer-team")._handlers.click, undefined);
    const bdBusyTree = renderWithGuard(env, () => boardMod.renderBoard(panelView, env.createCx(), env.theme, st));
    assert.equal(findById(bdBusyTree, "bd-plan-shepherd")._handlers.click, undefined);
    helpersMod.summonShepherd(sbView, env.createCx(), { workflow: "beads" });

    shepDef.resolve({ ok: true, data: { terminal_addr: "local/shep" } });
    await env.flushSpawns();
    assert.equal(cliCalls.length, 1);
    assert.equal(helpersMod.isShepherdBusy(sbView), false);
    assert.equal(helpersMod.isShepherdBusy(hdrView), false);
  }

  // 3. Bead detail mount races mutations and renders error + not-found states
  {
    const env = resetHerdrTestEnv({
      props: { role: "overlay", overlayKind: "bead-detail", beadId: "b-race", overlay: "ov-race" },
    });
    const st = makeBaseState({
      beads: [{ id: "b-race", title: "Cached", status: "open", priority: 2 }],
    });
    const mountDef = deferred();
    const mutDef = deferred();
    let getCount = 0;
    const ovView = createView("overlay", env.props, st);
    ovView.client.getBeadDetail = () => {
      getCount += 1;
      return getCount === 1 ? mountDef.promise : mutDef.promise;
    };
    ovView.client.updateBead = async () => ({ id: "b-race", priority: 0 });

    const tick = () => env.createCx().sleep(0);
    overlayRegistryMod.mountOverlay(ovView, env.props, env.createCx(), lifecycleMod.makeSleepFn);
    const loadingTree = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, st));
    findById(loadingTree, "ov-bead-prio-0")._handlers.click({}, env.createCx());
    await tick();
    mutDef.resolve({ id: "b-race", title: "After P0", status: "open", priority: 0, comments: [] });
    await tick();
    assert.equal(ovView.overlayState.beadDetail?.priority, 0);

    // Slow mount resolves later -> must NOT clobber mutation result
    mountDef.resolve({ id: "b-race", title: "Stale Mount", status: "open", priority: 2, comments: [] });
    await env.flushSpawns();
    assert.equal(ovView.overlayState.beadDetail?.title, "After P0");
    assert.equal(ovView.overlayState.beadDetail?.priority, 0);

    // Error state on failed mount when bead is not in state.beads
    const errEnv = resetHerdrTestEnv({
      props: { role: "overlay", overlayKind: "bead-detail", beadId: "b-err", overlay: "ov-err" },
    });
    const errState = makeBaseState({ beads: [] });
    const errOv = createView("overlay", errEnv.props, errState);
    errOv.client.getBeadDetail = async () => {
      throw new Error("bd unreachable");
    };
    overlayRegistryMod.mountOverlay(errOv, errEnv.props, errEnv.createCx(), lifecycleMod.makeSleepFn);
    const treeLoading = renderWithGuard(errEnv, () => panelsMod.renderOverlay(errOv, errEnv.createCx(), errEnv.theme, errState));
    assert.ok(findById(treeLoading, "ov-bead-loading"));
    await errEnv.flushSpawns();
    const treeErr = renderWithGuard(errEnv, () => panelsMod.renderOverlay(errOv, errEnv.createCx(), errEnv.theme, errState));
    assert.equal(findById(treeErr, "ov-bead-loading"), null);
    assert.match(collectText(findById(treeErr, "ov-bead-load-error")).join(" "), /bd unreachable/);

    // Not-found state when getBeadDetail resolves null
    const nfOv = createView("overlay", errEnv.props, errState);
    nfOv.client.getBeadDetail = async () => null;
    overlayRegistryMod.mountOverlay(nfOv, errEnv.props, errEnv.createCx(), lifecycleMod.makeSleepFn);
    await errEnv.flushSpawns();
    const treeNf = renderWithGuard(errEnv, () => panelsMod.renderOverlay(nfOv, errEnv.createCx(), errEnv.theme, errState));
    assert.equal(findById(treeNf, "ov-bead-loading"), null);
    assert.match(collectText(findById(treeNf, "ov-bead-not-found")).join(" "), /not found/i);
  }

  // 4. Zero InputState.new during render in Automations and >12 member Teams
  {
    const env = resetHerdrTestEnv();
    const st = makeBaseState();
    const uninitView = { client: { state: st, snapshot: () => st }, auto: null };
    const origInputNew = gpuiBaseMod.InputState.new;
    let allocs = 0;
    gpuiBaseMod.InputState.new = (...args) => {
      allocs += 1;
      return origInputNew(...args);
    };
    try {
      const autoPlaceholder = automationsMod.renderAutomations(uninitView, env.createCx(), env.theme, st);
      assert.equal(allocs, 0, "renderAutomations must not allocate InputState.new when view.auto is unset");
      assert.match(collectText(autoPlaceholder).join(" "), /not initialized/i);

      const panelView = createView("panel", {}, st);
      panelView.studio.teamMembers = Array.from({ length: 15 }, (_, i) => ({
        agent: `agent-${i}`,
        role: `Role ${i}`,
        count: 1,
        auto_spawn: false,
      }));
      panelView.studio.teamHasLoaded = true;
      env.sharedMap.set("team.studioTab", "teams");
      allocs = 0;
      const teamTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, st));
      assert.equal(allocs, 0, "renderTeamMemberRow must not allocate InputState.new during render");
      assert.ok(findById(teamTree, "studio-team-mem-role-14"));
    } finally {
      gpuiBaseMod.InputState.new = origInputNew;
    }
  }

  // 5. Dropdown search filters once and matches folder section headings
  {
    const env = resetHerdrTestEnv();
    const profiles = [
      { slug: "alice", display_name: "Alice", folder: "Engineering", harness: "claude", model: "sonnet", role: "Dev" },
      { slug: "bob", display_name: "Bob", folder: "Design", harness: "claude", model: "sonnet", role: "UX" },
    ];
    const st = makeBaseState({ agentProfiles: profiles });
    const panelView = createView("panel", {}, st);
    env.sharedMap.set("team.studioTab", "teams");
    panelView.studio.teamIsNew = true;
    panelView.studio.teamAddMemberMenuOpen = true;
    panelView.studio.teamAddMemberSearch = "Engineering";
    const studioTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, st));
    assert.ok(findById(studioTree, "studio-team-add-member-dropdown-item-alice"), "folder search must match Engineering item");
    assert.equal(findById(studioTree, "studio-team-add-member-dropdown-item-bob"), null);

    // Automations target agent dropdown matches folder heading
    panelView.auto.selectedKind = "schedule";
    panelView.auto.isNew = true;
    panelView.auto.target.mode = "temp";
    panelView.auto.target.agentMenuOpen = true;
    panelView.auto.target.agentSearchVal = "Engineering";
    const autoTree = renderWithGuard(env, () => automationsMod.renderAutomations(panelView, env.createCx(), env.theme, st));
    assert.ok(findById(autoTree, "auto-sched-agent-dropdown-item-alice"), "automations folder search must match Engineering item");
    assert.equal(findById(autoTree, "auto-sched-agent-dropdown-item-bob"), null);
  }

  // 6. createAsyncHydrator preserves feedback on background refresh and catches apply errors
  {
    const env = resetHerdrTestEnv();
    const autoState = makeBaseState({
      automations: [
        { id: "s-1", name: "Sched 1", enabled: true, schedule_kind: "interval", interval_sec: 3600, target_mode: "temp", agent: "coder", prompt: "Go" },
      ],
    });
    const auView = createView("panel", {}, autoState);
    renderWithGuard(env, () => automationsMod.renderAutomations(auView, env.createCx(), env.theme, autoState));
    await env.flushSpawns();
    auView.auto.status = "Saved schedule";
    auView.auto.error = "";
    const updatedAutoState = makeBaseState({
      automations: [
        { ...autoState.automations[0], next_run_at: "2026-12-01T00:00:00Z" },
      ],
    });
    renderWithGuard(env, () => automationsMod.renderAutomations(auView, env.createCx(), env.theme, updatedAutoState));
    await env.flushSpawns();
    assert.equal(auView.auto.status, "Saved schedule", "background re-hydration must preserve st.status");

    const { _resetDiagLogForTests, getRecentDiagEvents } = await import("../herdr/mods/team/diag_log.js");
    _resetDiagLogForTests();
    const throwingHydrator = uiMod.createAsyncHydrator(
      (k) => k,
      () => {
        throw new Error("boom");
      },
    );
    throwingHydrator(env.createCx(), "k1");
    await env.flushSpawns();
    assert.equal(throwingHydrator.isPending(), false);
    const hydrateErr = getRecentDiagEvents().find((e) => e.event === "hydrate_error");
    assert.ok(hydrateErr, "createAsyncHydrator must record hydrate_error instead of swallowing silently");
    assert.equal(hydrateErr.level, "error");
    assert.equal(hydrateErr.target, "k1");
    assert.match(hydrateErr.detail, /boom/);
  }

  // 7. Room composer shows Switch to Steer only for send delivery errors, never offline/cancel errors
  {
    const env = resetHerdrTestEnv({
      terminals: [{ address: "local/t1", name: "worker", state: "live", status: "working" }],
      agents: [{ address: "local/t1", status: "working", space_name: "Worker" }],
      focused: { terminal: "local/t1" },
    });
    const st = makeBaseState();
    const compView = createView("room-composer", {}, st);
    compView.sendMode = "send";
    compView.composerText = "hi";

    // Offline hub -> no Switch to Steer
    const offlineState = { ...st, hubOnline: false };
    compView.composerError = "team-hub is offline -- wait for reconnect before sending";
    let compTree = renderWithGuard(env, () => roomMod.renderRoomComposer(compView, env.createCx(), env.theme, offlineState));
    assert.equal(findById(compTree, "room-composer-switch-steer"), null);

    // Offline error from submitRoomComposer when hubOnline drops -> no Switch to Steer
    compView.composerError = "";
    roomMod.submitRoomComposer(compView, env.createCx(), offlineState);
    compTree = renderWithGuard(env, () => roomMod.renderRoomComposer(compView, env.createCx(), env.theme, offlineState));
    assert.equal(findById(compTree, "room-composer-switch-steer"), null);

    // Queue cancel error when online -> no Switch to Steer
    compView.composerError = "delete failed";
    compView.composerCanSwitchSteer = false;
    compTree = renderWithGuard(env, () => roomMod.renderRoomComposer(compView, env.createCx(), env.theme, st));
    assert.equal(findById(compTree, "room-composer-switch-steer"), null);

    // Delivery error from submitRoomComposer -> shows Switch to Steer
    compView.client.runTeamCli = async () => ({ ok: false, error: "Target terminal busy" });
    roomMod.submitRoomComposer(compView, env.createCx(), st);
    await env.flushSpawns();
    compTree = renderWithGuard(env, () => roomMod.renderRoomComposer(compView, env.createCx(), env.theme, st));
    assert.ok(findById(compTree, "room-composer-switch-steer"), "delivery error must offer Switch to Steer");
  }
});

test("detached completeActiveBead(done) guards drawer writes when drawer switches to another bead (C-194)", async () => {
  const env = resetHerdrTestEnv();
  const detailA = { id: "bead-A", title: "Bead A", status: "closed" };
  const detailB = { id: "bead-B", title: "Bead B", status: "in_progress" };
  const state = makeBaseState({ beads: [detailA, detailB] });
  const view = createView("room-drawer", {}, state);
  view.client._hasBgLoop = true;
  const bgTasks = [];
  view.client.enqueueBgTask = (fn) => bgTasks.push(fn);

  // Success path: complete bead-A while switching drawer to bead-B mid-flight.
  view.drawerTargetBeadId = "bead-A";
  view.drawerBeadId = "bead-A";
  view.drawerBeadDetail = { id: "bead-A", title: "Old A", status: "open" };
  view.drawerError = "";
  let resolveCliA = null;
  const spliced = [];
  view.client.runTeamCli = () => new Promise((resolve) => { resolveCliA = resolve; });
  view.client.getBeadDetail = async () => detailA;
  view.client.spliceBead = (b) => spliced.push(b);

  lifecycleMod.completeActiveBead(view, env.createCx(), "bead-A", "done");
  assert.equal(bgTasks.length, 1);
  view.drawerTargetBeadId = "bead-B";
  view.drawerBeadId = "bead-B";
  view.drawerBeadDetail = detailB;
  view.drawerError = "bead-B error";

  const bgDone1 = bgTasks.shift()();
  resolveCliA({ ok: true, data: { outcome: "review", verification_gate: { reason: "gate blocked A" } } });
  await bgDone1;
  assert.equal(view.drawerBeadId, "bead-B");
  assert.equal(view.drawerBeadDetail, detailB);
  assert.equal(view.drawerError, "bead-B error");
  assert.deepEqual(spliced, [detailA], "shared bead cache must still update bead-A");

  // Failure path: complete bead-A fails after switching to bead-B -> bead-B drawerError preserved.
  view.drawerTargetBeadId = "bead-A";
  view.drawerBeadId = "bead-A";
  let resolveCliFail = null;
  view.client.runTeamCli = () => new Promise((resolve) => { resolveCliFail = resolve; });
  lifecycleMod.completeActiveBead(view, env.createCx(), "bead-A", "done");
  view.drawerTargetBeadId = "bead-B";
  view.drawerBeadId = "bead-B";
  view.drawerBeadDetail = detailB;
  view.drawerError = "keep B error";
  const bgDone2 = bgTasks.shift()();
  resolveCliFail({ ok: false, error: "bead-A failed" });
  await bgDone2;
  assert.equal(view.drawerError, "keep B error");
  assert.equal(view.drawerBeadDetail, detailB);
});
