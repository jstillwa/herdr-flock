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

test("32. Shepherd is excluded from AGENTS cards, renders sb-nav-shepherd, and renders Room header/starters/drawer when focused", async () => {
  const shepAddr = "dev-box-01/t700";
  const workerAddr = "dev-box-01/t701";
  const shepTerm = {
    address: shepAddr,
    state: "live",
    status: "idle",
    name: "shepherd",
    labels: {
      "team.shepherd": "1",
      "team.persistent": "1",
      "team.title": "Shepherd",
      "team.project": "shepherd-should-not-leak",
      "team.harness": "pi",
      "team.model": "inception/mercury-3",
    },
  };
  const finishedShepTerm = {
    address: "dev-box-01/t699",
    state: "finished",
    status: "exited",
    labels: { "team.shepherd": "1", "team.title": "Shepherd" },
  };
  const workerTerm = {
    address: workerAddr,
    state: "live",
    status: "working",
    name: "coder",
    labels: { "team.agent": "coder", "team.project": "herdr" },
  };

  // 32a. No-card filtering + findShepherdTerminal
  const baseState = makeBaseState({
    agentProfiles: [
      { slug: "coder", display_name: "Coder", role: "Implementer", harness: "claude", model: "sonnet" },
    ],
    teams: [{ slug: "core", name: "Core", project: "herdr", members: [] }],
    beads: [
      { id: "bd-1", title: "Open bead", status: "open", labels: ["project:herdr"] },
      { id: "bd-2", title: "Closed bead", status: "closed", labels: ["project:herdr"] },
    ],
  });

  const cards = helpersMod.collectAgentCards(
    baseState,
    [
      { address: shepAddr, status: "idle", space_name: "Shepherd" },
      { address: workerAddr, status: "working", space_name: "Coder" },
    ],
    [finishedShepTerm, shepTerm, workerTerm],
    { agent: shepAddr },
  );
  assert.equal(cards.length, 1);
  assert.equal(cards[0].address, workerAddr);
  assert.deepEqual(helpersMod.collectActiveAgentProjects(cards), ["herdr"]);
  assert.equal(helpersMod.findShepherdTerminal([finishedShepTerm]), null);
  assert.equal(helpersMod.findShepherdTerminal([finishedShepTerm, shepTerm, workerTerm])?.address, shepAddr);

  // 32b. Sidebar sb-nav-shepherd when offline -> spawns via `team shepherd ensure --json` and focuses
  const envOff = resetHerdrTestEnv({
    terminals: [workerTerm],
    agents: [{ address: workerAddr, status: "working", space_name: "Coder" }],
    focused: { agent: workerAddr },
  });
  const sbOffView = createView("sidebar", {}, baseState);
  const offCliCalls = [];
  sbOffView.client.runTeamCli = async (args) => {
    offCliCalls.push(args);
    return { ok: true, data: { action: "spawned", terminal_addr: shepAddr } };
  };
  const sbOffTree = renderWithGuard(envOff, () =>
    sidebarMod.renderSidebar(sbOffView, envOff.createCx(), envOff.theme, baseState),
  );
  assert.equal(findById(sbOffTree, `team-agent-card-${shepAddr}`), null, "Shepherd must never appear in AGENTS list");
  const navContainer = findById(sbOffTree, "team-sidebar-nav");
  const navIds = (navContainer?._children || []).map((c) => c?._id).filter(Boolean);
  const shepNavIdx = navIds.indexOf("sb-nav-shepherd");
  const cfgNavIdx = navIds.indexOf("team-nav-config");
  assert.ok(shepNavIdx >= 0, "missing sb-nav-shepherd");
  assert.equal(shepNavIdx + 1, cfgNavIdx, "sb-nav-shepherd must sit right above team-nav-config");

  const shepBtnOff = findById(sbOffTree, "sb-nav-shepherd");
  shepBtnOff._handlers.click({}, envOff.createCx());
  await envOff.flushSpawns();
  assert.deepEqual(offCliCalls, [["shepherd", "ensure", "--json"]]);
  assert.equal(envOff.runCalls[0].cmd, "layout.select");
  assert.equal(envOff.runCalls[1].cmd, "agent.focus");
  assert.deepEqual(envOff.runCalls[1].args, { terminal: shepAddr });

  // 32c. Sidebar sb-nav-shepherd when already live -> focuses immediately without CLI call
  const envLive = resetHerdrTestEnv({
    terminals: [shepTerm, workerTerm],
    agents: [
      { address: shepAddr, status: "idle", space_name: "Shepherd" },
      { address: workerAddr, status: "working", space_name: "Coder" },
    ],
    focused: { agent: workerAddr },
  });
  const sbLiveView = createView("sidebar", {}, baseState);
  const liveCliCalls = [];
  sbLiveView.client.runTeamCli = async (args) => {
    liveCliCalls.push(args);
    return { ok: true };
  };
  const sbLiveTree = renderWithGuard(envLive, () =>
    sidebarMod.renderSidebar(sbLiveView, envLive.createCx(), envLive.theme, baseState),
  );
  assert.equal(findById(sbLiveTree, `team-agent-card-${shepAddr}`), null);
  findById(sbLiveTree, "sb-nav-shepherd")._handlers.click({}, envLive.createCx());
  assert.equal(liveCliCalls.length, 0, "must NOT call runTeamCli when Shepherd is already live");
  assert.equal(envLive.runCalls[0].cmd, "layout.select");
  assert.equal(envLive.runCalls[1].cmd, "agent.focus");
  assert.deepEqual(envLive.runCalls[1].args, { terminal: shepAddr });

  // 32d. Room header, starter bar, and drawer when Shepherd is focused
  const envRoom = resetHerdrTestEnv({
    terminals: [shepTerm, workerTerm],
    agents: [{ address: shepAddr, status: "idle", space_name: "Shepherd" }],
    focused: { terminal: shepAddr },
  });
  envRoom.sharedMap.set("team.view", "room");
  envRoom.sharedMap.set("team.project", "herdr");
  envRoom.sharedMap.set("team.drawerTab", "agent");

  const roomHdrView = createView("room-header", {}, baseState);
  const roomCompView = createView("room-composer", {}, baseState);
  const roomDrawerView = createView("room-drawer", {}, baseState);
  const roomCliCalls = [];
  const mockCli = async (args) => {
    roomCliCalls.push(args);
    return { ok: true, data: { terminal_addr: shepAddr } };
  };
  roomHdrView.client.runTeamCli = mockCli;
  roomCompView.client.runTeamCli = mockCli;
  roomDrawerView.client.runTeamCli = mockCli;

  const hdrTree = renderWithGuard(envRoom, () =>
    roomMod.renderRoomHeader(roomHdrView, envRoom.createCx(), envRoom.theme, baseState),
  );
  const compTree = renderWithGuard(envRoom, () =>
    roomMod.renderRoomComposer(roomCompView, envRoom.createCx(), envRoom.theme, baseState),
  );
  const drawerTree = renderWithGuard(envRoom, () =>
    roomMod.renderRoomDrawer(roomDrawerView, envRoom.createCx(), envRoom.theme, baseState),
  );

  assert.ok(findById(hdrTree, "rm-shepherd-restart"));
  assert.ok(findById(hdrTree, "rm-shepherd-stop"));
  assert.ok(collectText(hdrTree).join(" ").includes("Flock Assistant"));
  assert.ok(findById(compTree, "rm-shepherd-starters"));
  assert.ok(findById(compTree, "rm-shepherd-start-team"));
  assert.ok(findById(compTree, "rm-shepherd-start-agent"));
  assert.ok(findById(compTree, "rm-shepherd-start-beads"));

  assert.ok(findById(drawerTree, "room-drawer-shepherd-pane"));
  assert.equal(findById(drawerTree, "room-drawer-agent-unlinked-pane"), null);
  const drawerText = collectText(drawerTree).join("\n");
  assert.ok(!drawerText.includes("Unlinked terminal"));
  assert.ok(drawerText.includes("1 agent profiles"));
  assert.ok(drawerText.includes("1 team presets"));
  assert.ok(drawerText.includes("1 open beads"));
  assert.ok(findById(drawerTree, "rm-shepherd-configure"));

  // Click starters + restart + stop
  findById(compTree, "rm-shepherd-start-team")._handlers.click({}, envRoom.createCx());
  await envRoom.flushSpawns();
  findById(compTree, "rm-shepherd-start-agent")._handlers.click({}, envRoom.createCx());
  await envRoom.flushSpawns();
  findById(compTree, "rm-shepherd-start-beads")._handlers.click({}, envRoom.createCx());
  await envRoom.flushSpawns();
  findById(hdrTree, "rm-shepherd-restart")._handlers.click({}, envRoom.createCx());
  await envRoom.flushSpawns();
  findById(hdrTree, "rm-shepherd-stop")._handlers.click({}, envRoom.createCx());
  await envRoom.flushSpawns();

  assert.deepEqual(roomCliCalls, [
    ["shepherd", "prompt", "team", "--json"],
    ["shepherd", "prompt", "agent", "--json"],
    ["shepherd", "prompt", "beads", "--project", "herdr", "--json"],
    ["shepherd", "ensure", "--restart", "--json"],
    ["shepherd", "stop", "--json"],
  ]);

  // Configure Shepherd button switches to Config view
  findById(drawerTree, "rm-shepherd-configure")._handlers.click({}, envRoom.createCx());
  assert.equal(envRoom.sharedMap.get("team.view"), "config");
});

test("33. Config Shepherd section hydrates/saves cleanly and Board/Studio/Lead-menu triggers invoke Shepherd prompts", async () => {
  // 33a. Config Shepherd section
  const envCfg = resetHerdrTestEnv({
    machines: [
      { name: "dev-box-01", layout: "ready" },
      { name: "gpu-01", layout: "ready" },
    ],
  });
  const cfgState = makeBaseState({
    config: {
      ...tomlMod.defaultConfig(),
      shepherd: {
        enabled: true,
        harness: "pi",
        model: "inception/mercury-3",
        thinking: "",
        machine: "",
        bypass_permissions: false,
        custom_prompt: "Always use small PRs.",
      },
    },
  });
  const panelView = createView("panel", {}, cfgState);
  const cfgCliCalls = [];
  panelView.client.runTeamCli = async (args) => {
    if (args[0] === "models") {
      return { ok: true, data: { models: [], thinking_levels: [] } };
    }
    cfgCliCalls.push(args);
    return { ok: true, data: { saved: "/Users/test/.config/herdr-team/config.toml", hub_synced: true } };
  };

  const cfgTree1 = renderWithGuard(envCfg, () =>
    configMod.renderConfig(panelView, envCfg.createCx(), envCfg.theme, cfgState),
  );
  await envCfg.flushSpawns();
  assert.equal(panelView.cfg.shepherdHarness, "pi");
  assert.equal(panelView.cfg.shepherdModelInput.value(), "inception/mercury-3");
  assert.equal(panelView.cfg.shepherdPromptInput.value(), "Always use small PRs.");

  for (const id of [
    "config-card-shepherd",
    "cfg-shepherd-open",
    "cfg-shepherd-restart",
    "cfg-shepherd-harness-pi",
    "cfg-shepherd-harness-claude",
    "cfg-shepherd-model",
    "cfg-shepherd-thinking",
    "cfg-shepherd-machine-default",
    "cfg-shepherd-machine-local",
    "cfg-shepherd-machine-gpu-01",
    "cfg-shepherd-bypass",
    "cfg-shepherd-prompt-input",
    "cfg-shepherd-save",
  ]) {
    assert.ok(findById(cfgTree1, id), `missing ${id} in Config Shepherd card`);
  }

  // Switch harness to codex, toggle model Custom mode, pick thinking high, save
  findById(cfgTree1, "cfg-shepherd-harness-codex")._handlers.click({}, envCfg.createCx());
  const cfgTreeCodexHarness = renderWithGuard(envCfg, () =>
    configMod.renderConfig(panelView, envCfg.createCx(), envCfg.theme, cfgState),
  );
  findById(cfgTreeCodexHarness, "cfg-shepherd-model")._handlers.click({}, envCfg.createCx());
  const cfgTreeModelOpen = renderWithGuard(envCfg, () =>
    configMod.renderConfig(panelView, envCfg.createCx(), envCfg.theme, cfgState),
  );
  findById(cfgTreeModelOpen, "cfg-shepherd-model-custom-toggle")._handlers.click({}, envCfg.createCx());
  const cfgTreeCustom = renderWithGuard(envCfg, () =>
    configMod.renderConfig(panelView, envCfg.createCx(), envCfg.theme, cfgState),
  );
  assert.ok(findById(cfgTreeCustom, "cfg-shepherd-model-input"), "expected cfg-shepherd-model-input in Custom mode");
  panelView.cfg.shepherdModelInput.set_value("gpt-5.3-codex");
  panelView.cfg.shepherdModelInput._emit("change", {}, envCfg.createCx());
  findById(cfgTreeCustom, "cfg-shepherd-thinking")._handlers.click({}, envCfg.createCx());
  const cfgTreeCodex = renderWithGuard(envCfg, () =>
    configMod.renderConfig(panelView, envCfg.createCx(), envCfg.theme, cfgState),
  );
  findById(cfgTreeCodex, "cfg-shepherd-thinking-item-high")._handlers.click({}, envCfg.createCx());
  findById(cfgTreeCodex, "cfg-shepherd-machine-dev-box-01")._handlers.click({}, envCfg.createCx());
  findById(cfgTreeCodex, "cfg-shepherd-bypass")._handlers.click({}, envCfg.createCx());
  findById(cfgTreeCodex, "cfg-shepherd-save")._handlers.click({}, envCfg.createCx());
  await envCfg.flushSpawns();

  assert.equal(cfgCliCalls.length, 1);
  assert.deepEqual(cfgCliCalls[0], [
    "config",
    "set",
    "--shepherd-harness",
    "codex",
    "--shepherd-model",
    "gpt-5.3-codex",
    "--shepherd-thinking",
    "high",
    "--shepherd-machine",
    "dev-box-01",
    "--shepherd-bypass",
    "--shepherd-prompt=Always use small PRs.",
    "--json",
  ]);

  // Prompt starting with --- is passed as --shepherd-prompt=<value>
  panelView.cfg.shepherdPromptInput.set_value("--- Always use small PRs ---");
  panelView.cfg.shepherdPromptInput._emit("change", {}, envCfg.createCx());
  findById(cfgTreeCodex, "cfg-shepherd-save")._handlers.click({}, envCfg.createCx());
  await envCfg.flushSpawns();
  assert.equal(cfgCliCalls.length, 2);
  assert.ok(cfgCliCalls[1].includes("--shepherd-prompt=--- Always use small PRs ---"));

  // 33b. Board `Plan with Shepherd` (passes active project filter when set)
  const envCtx = resetHerdrTestEnv({
    terminals: [
      { address: "dev-box-01/t10", state: "live", status: "idle", labels: { "team.agent": "coder", "team.project": "herdr" } },
    ],
  });
  envCtx.sharedMap.set("team.project", "herdr");
  const ctxState = makeBaseState({
    agentProfiles: [{ slug: "coder", display_name: "Coder", harness: "claude", model: "sonnet", role: "Worker" }],
    teams: [{ slug: "core", name: "Core", project: "herdr", members: [] }],
  });
  const ctxPanel = createView("panel", {}, ctxState);
  const ctxCliCalls = [];
  ctxPanel.client.runTeamCli = async (args) => {
    ctxCliCalls.push(args);
    return { ok: true, data: { terminal_addr: "dev-box-01/t700" } };
  };

  const boardTree = renderWithGuard(envCtx, () =>
    boardMod.renderBoard(ctxPanel, envCtx.createCx(), envCtx.theme, ctxState),
  );
  const bdBtn = findById(boardTree, "bd-plan-shepherd");
  assert.ok(bdBtn?._handlers?.click, "missing bd-plan-shepherd on Board");
  bdBtn._handlers.click({}, envCtx.createCx());
  await envCtx.flushSpawns();
  assert.deepEqual(ctxCliCalls[0], ["shepherd", "prompt", "beads", "--project", "herdr", "--json"]);

  // 33c. Agents & Teams Studio `Draft with Shepherd` and `Design with Shepherd`
  envCtx.sharedMap.set("team.studioTab", "agents");
  const studioAgentsTree = renderWithGuard(envCtx, () =>
    studioMod.renderAgentsStudio(ctxPanel, envCtx.createCx(), envCtx.theme, ctxState),
  );
  await envCtx.flushSpawns();
  const stAgentBtn = findById(studioAgentsTree, "st-shepherd-agent");
  assert.ok(stAgentBtn?._handlers?.click, "missing st-shepherd-agent on Agents tab");
  stAgentBtn._handlers.click({}, envCtx.createCx());
  await envCtx.flushSpawns();
  assert.deepEqual(ctxCliCalls[1], ["shepherd", "prompt", "agent", "--json"]);

  envCtx.sharedMap.set("team.studioTab", "teams");
  const studioTeamsTree = renderWithGuard(envCtx, () =>
    studioMod.renderAgentsStudio(ctxPanel, envCtx.createCx(), envCtx.theme, ctxState),
  );
  await envCtx.flushSpawns();
  const stTeamBtn = findById(studioTeamsTree, "st-shepherd-team");
  assert.ok(stTeamBtn?._handlers?.click, "missing st-shepherd-team on Teams tab");
  stTeamBtn._handlers.click({}, envCtx.createCx());
  await envCtx.flushSpawns();
  assert.deepEqual(ctxCliCalls[2], ["shepherd", "prompt", "team", "--json"]);

  // 33d. Lead right-click menu `Draft temp with Shepherd` awaits CLI before closeOverlay
  let resolveMenuCli;
  const envMenu = resetHerdrTestEnv({
    props: {
      role: "overlay",
      overlayKind: "agent-menu",
      overlay: "ov-lead-shep-menu",
      target: {
        address: "dev-box-01/t500",
        displayName: "Michael",
        agentSlug: "michael",
        beadId: "",
        runId: "",
        isLead: true,
        machine: "dev-box-01",
        project: "herdr",
        repo: "/home/user/work/herdr-app",
      },
      teamChildren: [],
    },
  });
  const menuView = createView("overlay", envMenu.props, ctxState);
  const menuCliCalls = [];
  menuView.client.runTeamCli = (args) => {
    menuCliCalls.push(args);
    return new Promise((resolve) => {
      resolveMenuCli = resolve;
    });
  };
  const menuTree = renderWithGuard(envMenu, () =>
    panelsMod.renderOverlay(menuView, envMenu.createCx(), envMenu.theme, ctxState),
  );
  const shepTempRow = findById(menuTree, "ov-agent-menu-shepherd-temp");
  assert.ok(shepTempRow?._handlers?.click, "missing ov-agent-menu-shepherd-temp on Lead menu");
  shepTempRow._handlers.click({}, envMenu.createCx());
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(menuCliCalls.length, 1);
  assert.deepEqual(menuCliCalls[0], [
    "shepherd",
    "prompt",
    "temp_under_lead",
    "--project",
    "herdr",
    "--repo",
    "/home/user/work/herdr-app",
    "--machine",
    "dev-box-01",
    "--lead",
    "dev-box-01/t500",
    "--lead-name",
    "Michael",
    "--json",
  ]);
  assert.equal(envMenu.closeOverlayCalls.length, 0, "closeOverlay must wait until runTeamCli resolves");

  resolveMenuCli({ ok: true, data: { terminal_addr: "dev-box-01/t700" } });
  await envMenu.flushSpawns();
  assert.equal(envMenu.closeOverlayCalls.length, 1);
  assert.equal(envMenu.closeOverlayCalls[0].id, "ov-lead-shep-menu");
  assert.equal(envMenu.runCalls[0].cmd, "layout.select");
  assert.equal(envMenu.runCalls[1].cmd, "agent.focus");
  assert.deepEqual(envMenu.runCalls[1].args, { terminal: "dev-box-01/t700" });
});

test("35. Zero unbounded pill walls across Teams, Save Team, Bead Detail, Automation, Memory, Room Drawer, and Board with 16+ profiles", async () => {
  const folders = ["Engineering", "QA", "Docs"];
  const profiles = [];
  for (let i = 0; i < 15; i++) {
    const folder = folders[i % folders.length];
    const slug = `agent-${String(i + 1).padStart(2, "0")}`;
    profiles.push({
      slug,
      display_name: `Agent ${i + 1}`,
      folder,
      harness: i % 2 === 0 ? "claude" : "codex",
      model: i % 2 === 0 ? "sonnet" : "gpt-5.3-codex",
      role: folder === "QA" ? "Reviewer" : "Implementer",
      markdown: `---\nslug: ${slug}\nname: Agent ${i + 1}\nharness: claude\nmodel: sonnet\nrole: Worker\nfolder: ${folder}\n---\n`,
    });
  }
  profiles.push({
    slug: "planner",
    display_name: "Planner",
    folder: "",
    harness: "claude",
    model: "opus",
    role: "Lead",
  });

  const teams = [
    {
      slug: "core-team",
      name: "Core Team",
      project: "herdr",
      launch_mode: "lead",
      lead: "planner",
      members: [{ agent: "planner", role: "Lead", count: 1, auto_spawn: true }],
    },
  ];
  const beads = [
    { id: "bd-101", title: "First task", status: "open", priority: 1, assignee: "agent-01", labels: [] },
    { id: "bd-102", title: "Second task", status: "in_progress", priority: 2, assignee: "agent-06", labels: [] },
  ];

  const env = resetHerdrTestEnv({
    machines: [{ name: "dev-box-01", layout: "ready" }],
    terminals: [{ address: "local/t900", state: "live", status: "idle", name: "claude", labels: {} }],
    focused: { terminal: "local/t900" },
  });
  const state = makeBaseState({ agentProfiles: profiles, teams, beads, readyIds: new Set(["bd-101"]) });

  // 35a. Teams tab in Agents Studio
  env.sharedMap.set("team.studioTab", "teams");
  const panelView = createView("panel", {}, state);
  renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  await env.flushSpawns();

  const teamsTree = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(teamsTree, "studio-team-lead-dropdown"));
  assert.ok(findById(teamsTree, "studio-team-add-member-dropdown"));
  assert.deepEqual(collectIdsByPrefix(teamsTree, "studio-team-lead-agent-"), []);
  assert.deepEqual(collectIdsByPrefix(teamsTree, "studio-team-add-mem-"), []);

  // Open + Add member popup -> shows folder headings -> click agent-01 -> adds member row
  findById(teamsTree, "studio-team-add-member-dropdown")._handlers.click({}, env.createCx());
  const teamsOpenTree = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  const menuText = collectText(findById(teamsOpenTree, "studio-team-add-member-dropdown-menu")).join(" ");
  assert.ok(menuText.includes("Engineering"));
  assert.ok(menuText.includes("QA"));
  assert.ok(menuText.includes("Docs"));
  const beforeMembers = panelView.studio.teamMembers.length;
  findById(teamsOpenTree, "studio-team-add-member-dropdown-item-agent-01")._handlers.click({}, env.createCx());
  assert.equal(panelView.studio.teamMembers.length, beforeMembers + 1);
  assert.equal(panelView.studio.teamMembers[beforeMembers].agent, "agent-01");
  assert.equal(panelView.studio.teamAddMemberMenuOpen, false);

  // 35b. Load Team replaces Save Team tab with Manage Teams in Studio, and Studio Teams tab uses Popup dropdowns
  env.props = { role: "overlay", overlayKind: "load-team", overlay: "ov-lt" };
  const loadTeamOv = createView("overlay", env.props, state);
  const loadTeamTree = renderWithGuard(env, () =>
    panelsMod.renderOverlay(loadTeamOv, env.createCx(), env.theme, state),
  );
  assert.equal(findById(loadTeamTree, "ov-team-tab-save"), null);
  assert.equal(findById(loadTeamTree, "ov-save-team-lead-dropdown"), null);
  assert.equal(findById(loadTeamTree, "ov-save-team-members-dropdown"), null);
  const manageStudioBtn = findById(loadTeamTree, "ov-team-manage-studio");
  assert.ok(manageStudioBtn);
  env.closeOverlayCalls.length = 0;
  env.runCalls.length = 0;
  manageStudioBtn._handlers.click({}, env.createCx());
  assert.equal(env.sharedMap.get("team.view"), "agents");
  assert.equal(env.sharedMap.get("team.studioTab"), "teams");
  assert.equal(env.runCalls[0].cmd, "layout.select");
  assert.equal(env.closeOverlayCalls.some((c) => c.id === "ov-lt"), true);
  assert.ok(findById(teamsTree, "studio-team-lead-dropdown"));
  assert.ok(findById(teamsTree, "studio-team-add-member-dropdown"));

  // 35c. Bead Detail overlay
  env.props = { role: "overlay", overlayKind: "bead-detail", overlay: "ov-bd", beadId: "bd-101" };
  const beadOv = createView("overlay", env.props, state);
  const beadTree = renderWithGuard(env, () =>
    panelsMod.renderOverlay(beadOv, env.createCx(), env.theme, state),
  );
  assert.ok(findById(beadTree, "ov-bead-agent-dropdown"));
  assert.ok(findById(beadTree, "ov-bead-team-dropdown"));
  assert.deepEqual(collectIdsByPrefix(beadTree, "ov-bead-agent-agent-"), []);
  assert.deepEqual(collectIdsByPrefix(beadTree, "ov-bead-team-core-"), []);

  // 35d. Automations Studio inline agent dropdown (replaces removed new-automation overlay)
  const autoState = {
    ...state,
    automations: [
      {
        id: "auto-sched-1",
        name: "Nightly Audit",
        agent: "agent-01",
        target_mode: "persistent",
        machine: "local",
        schedule_kind: "interval",
        interval_sec: 3600,
        prompt: "Review open tasks",
        enabled: true,
      },
    ],
  };
  const autoPanelView = createView("panel", {}, autoState);
  renderWithGuard(env, () =>
    automationsMod.renderAutomations(autoPanelView, env.createCx(), env.theme, autoState),
  );
  await env.flushSpawns();
  const autoTree = renderWithGuard(env, () =>
    automationsMod.renderAutomations(autoPanelView, env.createCx(), env.theme, autoState),
  );
  assert.ok(findById(autoTree, "auto-sched-agent-dropdown"));
  assert.deepEqual(collectIdsByPrefix(autoTree, "auto-sched-agent-agent-"), []);
  assert.deepEqual(collectIdsByPrefix(autoTree, "auto-sched-agent-dropdown-item-"), []);

  findById(autoTree, "auto-sched-agent-dropdown")._handlers.click({}, env.createCx());
  const autoOpenTree = renderWithGuard(env, () =>
    automationsMod.renderAutomations(autoPanelView, env.createCx(), env.theme, autoState),
  );
  assert.ok(findById(autoOpenTree, "auto-sched-agent-dropdown-menu"));
  assert.ok(collectIdsByPrefix(autoOpenTree, "auto-sched-agent-dropdown-item-").length >= 16);
  findById(autoOpenTree, "auto-sched-agent-dropdown-item-agent-03")._handlers.click({}, env.createCx());
  assert.equal(autoPanelView.auto.target.agent, "agent-03");
  assert.equal(autoPanelView.auto.target.agentMenuOpen, false);

  // 35e. Memory Note overlay + Memory panel WHOSE MEMORY dropdown
  env.props = { role: "overlay", overlayKind: "add-memory", overlay: "ov-mem" };
  const memOv = createView("overlay", env.props, state);
  memOv.overlayState.memStore = "note";
  const memTree = renderWithGuard(env, () =>
    panelsMod.renderOverlay(memOv, env.createCx(), env.theme, state),
  );
  assert.ok(findById(memTree, "ov-mem-agent-dropdown"));
  assert.deepEqual(collectIdsByPrefix(memTree, "ov-mem-agent-agent-"), []);
  assert.equal(findById(memTree, "ov-mem-agent-human"), null);

  const memPanelView = createView("panel", {}, state);
  memPanelView.memory.ownerMenuOpen = true;
  const memPanelTree = renderWithGuard(env, () =>
    panelsMod.renderMemory(memPanelView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(memPanelTree, "mem-owner-dropdown"));
  assert.deepEqual(collectIdsByPrefix(memPanelTree, "mem-owner-agent-"), []);
  const memOwnerPick = findById(memPanelTree, "mem-owner-dropdown-item-agent-02");
  assert.ok(memOwnerPick);
  memOwnerPick._handlers.click({}, env.createCx());
  assert.equal(memPanelView.memory.ownerFilter, "agent-02");
  assert.equal(memPanelView.memory.ownerMenuOpen, false);

  // 35f. Spawn Agent & Add Agent to Team overlays (search + folder filter + grouped cards)
  env.props = { role: "overlay", overlayKind: "spawn-agent", overlay: "ov-sp" };
  const spawnOv = createView("overlay", env.props, state);
  const spawnTree = renderWithGuard(env, () =>
    panelsMod.renderOverlay(spawnOv, env.createCx(), env.theme, state),
  );
  assert.ok(findById(spawnTree, "ov-spawn-agent-search"));
  assert.ok(findById(spawnTree, "ov-spawn-folder-filter"));
  assert.ok(findById(spawnTree, "ov-spawn-folder-hdr-0"));

  env.props = {
    role: "overlay",
    overlayKind: "add-team-agent",
    overlay: "ov-at",
    leadTarget: { address: "dev-box-01/t1", machine: "dev-box-01", repo: "/repo" },
  };
  const addTeamOv = createView("overlay", env.props, state);
  const addTeamTree = renderWithGuard(env, () =>
    panelsMod.renderOverlay(addTeamOv, env.createCx(), env.theme, state),
  );
  assert.ok(findById(addTeamTree, "ov-add-team-agent-search"));
  assert.ok(findById(addTeamTree, "ov-add-team-folder-filter"));
  assert.ok(findById(addTeamTree, "ov-add-team-folder-hdr-0"));

  // 35g. Room unlinked drawer
  env.sharedMap.set("team.drawerTab", "agent");
  const drawerView = createView("room-drawer", {}, state);
  const drawerTree = renderWithGuard(env, () =>
    roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(drawerTree, "room-drawer-link-dropdown"));
  assert.deepEqual(collectIdsByPrefix(drawerTree, "room-drawer-link-prof-"), []);

  // 35h. Board assignee dropdown
  const boardTree = renderWithGuard(env, () =>
    boardMod.renderBoard(panelView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(boardTree, "board-filter-assignee-dropdown"));
  assert.deepEqual(collectIdsByPrefix(boardTree, "board-filter-assignee-agent-"), []);

  findById(boardTree, "board-filter-assignee-dropdown")._handlers.click({}, env.createCx());
  const boardOpenTree = renderWithGuard(env, () =>
    boardMod.renderBoard(panelView, env.createCx(), env.theme, state),
  );
  findById(boardOpenTree, "board-filter-assignee-dropdown-item-agent-06")._handlers.click({}, env.createCx());
  assert.equal(panelView.board.filter, "assignee:agent-06");
  const boardFiltered = renderWithGuard(env, () =>
    boardMod.renderBoard(panelView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(boardFiltered, "board-card-bd-102"));
  assert.equal(findById(boardFiltered, "board-card-bd-101"), null);

  // 35i. Project filters across Sidebar, Board, and Memory use Popup dropdowns with explicit scroll height and zero inline project pills
  const projState = makeBaseState({
    agentProfiles: profiles,
    teams,
    beads: [
      { id: "bd-201", title: "Alpha task", status: "open", priority: 1, labels: ["project:alpha"] },
      { id: "bd-202", title: "Beta task", status: "open", priority: 2, labels: ["project:beta"] },
    ],
    notes: [
      { id: "n-alpha", agent: "agent-01", kind: "note", title: "Alpha note", body: "Alpha body", bead_id: "bd-201" },
      { id: "n-beta", agent: "agent-02", kind: "note", title: "Beta note", body: "Beta body", bead_id: "bd-202" },
    ],
    agentStates: [
      { agent: "agent-01", scope: "global", memory_md: "Global memory 01" },
      { agent: "agent-02", scope: "alpha", memory_md: "Legacy project memory (hidden)" },
    ],
  });
  const envProj = resetHerdrTestEnv({
    machines: [{ name: "dev-box-01", layout: "ready" }],
    terminals: [
      { address: "local/t901", state: "live", status: "idle", name: "claude", labels: { "team.agent": "agent-01", "team.project": "alpha" } },
      { address: "local/t902", state: "live", status: "idle", name: "codex", labels: { "team.agent": "agent-02", "team.project": "beta" } },
    ],
    focused: { terminal: "local/t901" },
  });

  const sbProjView = createView("sidebar", {}, projState);
  const sbProjClosed = renderWithGuard(envProj, () =>
    sidebarMod.renderSidebar(sbProjView, envProj.createCx(), envProj.theme, projState),
  );
  assert.equal(findById(sbProjClosed, "team-project-pills"), null);
  assert.deepEqual(collectIdsByPrefix(sbProjClosed, "team-project-pill-"), []);
  const sbProjTrig = findById(sbProjClosed, "team-project-dropdown");
  assert.ok(sbProjTrig);
  sbProjTrig._handlers.click({}, envProj.createCx());
  assert.equal(sbProjView.sidebarProjectMenuOpen, true);
  const sbProjOpen = renderWithGuard(envProj, () =>
    sidebarMod.renderSidebar(sbProjView, envProj.createCx(), envProj.theme, projState),
  );
  const sbProjScroll = findById(sbProjOpen, "team-project-dropdown-scroll");
  assert.ok(sbProjScroll);
  const sbH = sbProjScroll._calls.find((c) => c[0] === "h");
  assert.ok(sbH && Number(sbH[1][0]) > 0, "sidebar project dropdown must have non-zero scroll height");
  findById(sbProjOpen, "team-project-dropdown-item-alpha")._handlers.click({}, envProj.createCx());
  assert.equal(sbProjView.sidebarProjectMenuOpen, false);
  assert.equal(envProj.sharedMap.get("team.project"), "alpha");
  const sbProjFiltered = renderWithGuard(envProj, () =>
    sidebarMod.renderSidebar(sbProjView, envProj.createCx(), envProj.theme, projState),
  );
  assert.ok(findById(sbProjFiltered, "team-agent-card-local/t901"));
  assert.equal(findById(sbProjFiltered, "team-agent-card-local/t902"), null);

  envProj.sharedMap.set("team.project", "*");
  const panelProjView = createView("panel", {}, projState);
  const boardProjClosed = renderWithGuard(envProj, () =>
    boardMod.renderBoard(panelProjView, envProj.createCx(), envProj.theme, projState),
  );
  assert.equal(findById(boardProjClosed, "board-project-pills"), null);
  assert.deepEqual(collectIdsByPrefix(boardProjClosed, "board-project-pill-"), []);
  findById(boardProjClosed, "board-project-dropdown")._handlers.click({}, envProj.createCx());
  assert.equal(panelProjView.board.projectMenuOpen, true);
  const boardProjOpen = renderWithGuard(envProj, () =>
    boardMod.renderBoard(panelProjView, envProj.createCx(), envProj.theme, projState),
  );
  const boardProjScroll = findById(boardProjOpen, "board-project-dropdown-scroll");
  assert.ok(boardProjScroll);
  const boardH = boardProjScroll._calls.find((c) => c[0] === "h");
  assert.ok(boardH && Number(boardH[1][0]) > 0, "board project dropdown must have non-zero scroll height");
  findById(boardProjOpen, "board-project-dropdown-item-alpha")._handlers.click({}, envProj.createCx());
  assert.equal(panelProjView.board.projectMenuOpen, false);
  assert.equal(envProj.sharedMap.get("team.project"), "alpha");
  const boardProjFiltered = renderWithGuard(envProj, () =>
    boardMod.renderBoard(panelProjView, envProj.createCx(), envProj.theme, projState),
  );
  assert.ok(findById(boardProjFiltered, "board-card-bd-201"));
  assert.equal(findById(boardProjFiltered, "board-card-bd-202"), null);

  const memProjClosed = renderWithGuard(envProj, () =>
    panelsMod.renderMemory(panelProjView, envProj.createCx(), envProj.theme, projState),
  );
  assert.equal(findById(memProjClosed, "memory-project-pills"), null);
  assert.deepEqual(collectIdsByPrefix(memProjClosed, "mem-proj-"), []);
  findById(memProjClosed, "mem-project-dropdown")._handlers.click({}, envProj.createCx());
  assert.equal(panelProjView.memory.projectMenuOpen, true);
  const memProjOpen = renderWithGuard(envProj, () =>
    panelsMod.renderMemory(panelProjView, envProj.createCx(), envProj.theme, projState),
  );
  const memProjScroll = findById(memProjOpen, "mem-project-dropdown-scroll");
  assert.ok(memProjScroll);
  const memH = memProjScroll._calls.find((c) => c[0] === "h");
  assert.ok(memH && Number(memH[1][0]) > 0, "memory project dropdown must have non-zero scroll height");
  findById(memProjOpen, "mem-project-dropdown-item-alpha")._handlers.click({}, envProj.createCx());
  assert.equal(panelProjView.memory.projectMenuOpen, false);
  assert.equal(panelProjView.memory.project, "alpha");
  const memProjFiltered = renderWithGuard(envProj, () =>
    panelsMod.renderMemory(panelProjView, envProj.createCx(), envProj.theme, projState),
  );
  assert.equal(findById(memProjClosed, "mem-kind-handoff"), null, "Memory view must not show handoff filter pill");
  assert.ok(findById(memProjFiltered, "memory-item-note-n-alpha"));
  assert.equal(findById(memProjFiltered, "memory-item-note-n-beta"), null);
  assert.ok(findById(memProjFiltered, "memory-item-state-memory-global-agent-01"));
  assert.equal(findById(memProjFiltered, "memory-item-state-memory-alpha-agent-02"), null);
});
