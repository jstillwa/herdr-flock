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

test("30. Lead right-click renders Add agent to team... and Add temp..., Add temp passes --lead/--parent/--project, and Add agent to team runs persistent spawn + saveTeamPreset + notifies Lead strictly before closeOverlay with zero render set_value()", async () => {
  const leadAddr = "dev-box-01/t500";
  const leadRepo = "/home/user/work/herdr-app";
  const matchingPreset = {
    slug: "herdr-core",
    name: "Herdr Core",
    project: "herdr",
    default_machine: "dev-box-01",
    launch_mode: "lead",
    lead: "michael",
    members: [{ agent: "michael", role: "Orchestrator", count: 1, auto_spawn: true }],
  };
  const profiles = [
    { slug: "michael", display_name: "Michael", role: "Orchestrator", harness: "claude", model: "opus", bypass_permissions: false },
    { slug: "ilsa", display_name: "Ilsa", role: "Implementer", harness: "claude", model: "sonnet", thinking: "high", bypass_permissions: true },
    { slug: "greta", display_name: "Greta", role: "Reviewer", harness: "codex", model: "gpt-5.3-codex", bypass_permissions: false },
  ];

  const env = resetHerdrTestEnv({
    agents: [
      { address: leadAddr, status: "idle", space_name: "Michael" },
    ],
    terminals: [
      {
        address: leadAddr,
        state: "live",
        status: "idle",
        turn: 1,
        cwd: leadRepo,
        labels: {
          "team.agent": "michael",
          "team.lead": "1",
          "team.title": "Michael",
          "team.project": "herdr",
        },
      },
    ],
  });

  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    agentProfiles: profiles,
    teams: [matchingPreset],
    runs: [
      {
        id: "run-lead-500",
        agent: "michael",
        machine: "core:B-remote",
        repo: leadRepo,
        project: "herdr",
        terminal: "core:B-remote/t500",
        status: "running",
      },
    ],
  });

  // 30a. Right-click Lead card with 0 workers
  const sbView = createView("sidebar", {}, state);
  const sbTree = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  const leadCard = findById(sbTree, `team-agent-card-${leadAddr}`);
  assert.ok(leadCard?._handlers?.["mouse_down:right"], "Lead card missing right-click handler");
  const rCx = env.createCx();
  leadCard._handlers["mouse_down:right"]({}, rCx);
  assert.equal(rCx.stopped, true);
  assert.equal(env.openOverlayCalls.length, 1);

  const menuOpen = env.openOverlayCalls[0];
  assert.ok(menuOpen.height >= 330, `Lead with 0 workers popup height should fit Clone agent row, got ${menuOpen.height}`);
  assert.equal(menuOpen.props.target.address, leadAddr);
  assert.equal(menuOpen.props.target.displayName, "Michael");
  assert.equal(menuOpen.props.target.agentSlug, "michael");
  assert.equal(menuOpen.props.target.beadId, "");
  assert.equal(menuOpen.props.target.runId, "run-lead-500");
  assert.equal(menuOpen.props.target.isLead, true);
  assert.equal(menuOpen.props.target.machine, "dev-box-01");
  assert.equal(menuOpen.props.target.project, "herdr");
  assert.equal(menuOpen.props.target.repo, leadRepo);

  // Render agent-menu and verify BOTH Add agent to team... and Add temp... exist
  env.props = { ...menuOpen.props, overlay: "ov-lead-menu" };
  const menuView = createView("overlay", env.props, state);
  const menuTree = renderWithGuard(env, () =>
    panelsMod.renderOverlay(menuView, env.createCx(), env.theme, state),
  );
  const addAgentRow = findById(menuTree, "ov-agent-menu-add-agent");
  const addTempRow = findById(menuTree, "ov-agent-menu-add-temp");
  assert.ok(addAgentRow?._handlers?.click, "expected ov-agent-menu-add-agent");
  assert.ok(addTempRow?._handlers?.click, "expected ov-agent-menu-add-temp");
  assert.deepEqual(collectText(addAgentRow), ["Add agent to team..."]);
  assert.deepEqual(collectText(addTempRow), ["Add temp..."]);
  assert.equal(findById(menuTree, "ov-agent-menu-toggle-collapse"), null, "collapse hidden when 0 workers");

  // 30b. Click Add temp... -> opens create-temp (NOT spawn-agent) with full inline form -> Spawn Temp passes --profile-markdown, auto-slug, --lead, --parent, --project, --bypass-permissions
  env.openOverlayCalls.length = 0;
  env.closeOverlayCalls.length = 0;
  addTempRow._handlers.click({}, env.createCx());
  assert.equal(env.closeOverlayCalls.length, 1);
  assert.equal(env.openOverlayCalls.length, 1);

  const createTempCall = env.openOverlayCalls[0];
  assert.equal(createTempCall.width, 680);
  assert.equal(createTempCall.height, 820);
  assert.equal(createTempCall.props.overlayKind, "create-temp");
  assert.equal(createTempCall.props.machine, "dev-box-01");
  assert.equal(createTempCall.props.repo, leadRepo);
  assert.equal(createTempCall.props.project, "herdr");
  assert.equal(createTempCall.props.leadAddr, leadAddr);
  assert.equal(createTempCall.props.parentAddr, leadAddr);

  // Explicit project overrides shared("team.project")
  env.sharedMap.set("team.project", "other-proj");
  env.props = { ...createTempCall.props, overlay: "ov-add-temp-create" };
  let resolveTempSpawn;
  const tempOv = createView("overlay", env.props, state);
  const tempConvertCalls = [];
  tempOv.client.convertAgentProfile = async ({ mode, data }) => {
    tempConvertCalls.push({ mode, data });
    return {
      markdown: [
        "---",
        `slug: ${data.slug}`,
        `name: ${data.display_name}`,
        `harness: ${data.harness}`,
        `model: ${data.model}`,
        `role: ${data.role}`,
        `thinking: ${data.thinking}`,
        `bypass_permissions: ${Boolean(data.bypass_permissions)}`,
        "---",
        "",
        data.body || "",
      ].join("\n"),
      profile: data,
    };
  };
  const tempCliCalls = [];
  const tempModelCalls = [];
  tempOv.client.runTeamCli = (args) => {
    if (args[0] === "models") {
      tempModelCalls.push(args);
      return Promise.resolve({ ok: true, data: { models: [], thinking_levels: [] } });
    }
    tempCliCalls.push(args);
    return new Promise((resolve) => {
      resolveTempSpawn = resolve;
    });
  };
  const tempTree1 = renderWithGuard(env, () =>
    panelsMod.renderOverlay(tempOv, env.createCx(), env.theme, state),
  );
  const leadBadge = findById(tempTree1, "ov-create-temp-lead-badge");
  const projBadge = findById(tempTree1, "ov-create-temp-project-badge");
  assert.ok(leadBadge && collectText(leadBadge).includes(`Under Lead: Michael (${leadAddr})`));
  assert.ok(projBadge && collectText(projBadge).includes("Project: herdr"));

  // Verify full Create Agent form controls + Launch Target inputs, and NO duplicate Default Machine pills
  for (const id of [
    "ov-temp-ed-slug-input",
    "ov-temp-ed-name-input",
    "ov-temp-ed-harness-codex",
    "ov-temp-ed-model",
    "ov-temp-ed-role-input",
    "ov-temp-ed-thinking",
    "ov-temp-ed-bypass-checkbox",
    "ov-temp-ed-body-input",
    "ov-temp-ed-mode-form",
    "ov-temp-ed-mode-raw",
    "ov-repo-input",
    "ov-task-input",
  ]) {
    assert.ok(findById(tempTree1, id), `missing ${id} in create-temp overlay`);
  }
  assert.equal(findById(tempTree1, "ov-temp-ed-mach-local"), null, "hideDefaultMachine must omit duplicate DEFAULT MACHINE pills");

  // Fill fields leaving Slug blank to verify auto-slug derivation
  assert.equal(tempOv.agentEd, undefined, "create-temp must not attach agentEd to view");
  const ed = tempOv.overlayState.agentEd;
  ed.displayNameInput.set_value("Security Auditor");
  ed.displayNameInput._emit("change", {}, env.createCx());
  findById(tempTree1, "ov-temp-ed-harness-codex")._handlers.click({}, env.createCx());
  findById(tempTree1, "ov-temp-ed-model")._handlers.click({}, env.createCx());
  const tempTreeModelOpen = renderWithGuard(env, () =>
    panelsMod.renderOverlay(tempOv, env.createCx(), env.theme, state),
  );
  findById(tempTreeModelOpen, "ov-temp-ed-model-custom-toggle")._handlers.click({}, env.createCx());
  const tempTreeCustom = renderWithGuard(env, () =>
    panelsMod.renderOverlay(tempOv, env.createCx(), env.theme, state),
  );
  assert.ok(findById(tempTreeCustom, "ov-temp-ed-model-input"), "expected ov-temp-ed-model-input in Custom mode");
  ed.modelInput.set_value("gpt-5.3-codex");
  ed.modelInput._emit("change", {}, env.createCx());
  ed.roleInput.set_value("Auditor");
  ed.roleInput._emit("change", {}, env.createCx());
  findById(tempTreeCustom, "ov-temp-ed-thinking")._handlers.click({}, env.createCx());
  const tempTreeCodex = renderWithGuard(env, () =>
    panelsMod.renderOverlay(tempOv, env.createCx(), env.theme, state),
  );
  findById(tempTreeCodex, "ov-temp-ed-thinking-item-high")._handlers.click({}, env.createCx());
  findById(tempTreeCodex, "ov-temp-ed-bypass-checkbox")._handlers.click({}, env.createCx());
  ed.bodyInput.set_value("Audit auth flow");
  ed.bodyInput._emit("change", {}, env.createCx());

  const tempTreeReady = renderWithGuard(env, () =>
    panelsMod.renderOverlay(tempOv, env.createCx(), env.theme, state),
  );
  env.closeOverlayCalls.length = 0;
  env.runCalls.length = 0;
  findById(tempTreeReady, "ov-create-temp-submit")._handlers.click({}, env.createCx());
  await Promise.resolve();
  await Promise.resolve();
  await Promise.resolve();
  await Promise.resolve();

  assert.equal(tempConvertCalls.length, 1);
  assert.equal(tempConvertCalls[0].mode, "to_markdown");
  assert.equal(tempConvertCalls[0].data.slug, "temp-security-auditor");
  assert.ok(
    tempModelCalls.some((args) => args.includes("--harness") && args.includes("codex") && args.includes("--on") && args.includes("dev-box-01")),
    "expected create-temp model discovery to route through view.client.runTeamCli with active machine",
  );
  assert.equal(tempCliCalls.length, 1);
  const sArgs = tempCliCalls[0];
  assert.equal(sArgs[0], "spawn");
  assert.equal(sArgs[1], "temp-security-auditor");
  const mdIdx = sArgs.indexOf("--profile-markdown");
  assert.ok(mdIdx >= 0, "missing --profile-markdown");
  const md = sArgs[mdIdx + 1];
  assert.ok(md.includes("slug: temp-security-auditor"));
  assert.ok(md.includes("name: Security Auditor"));
  assert.ok(md.includes("harness: codex"));
  assert.ok(md.includes("gpt-5.3-codex"));
  assert.ok(md.includes("thinking: high"));
  assert.ok(md.includes("bypass_permissions: true"));
  assert.ok(md.includes("Audit auth flow"));
  assert.equal(sArgs[sArgs.indexOf("--lead") + 1], leadAddr);
  assert.equal(sArgs[sArgs.indexOf("--parent") + 1], leadAddr);
  assert.equal(sArgs[sArgs.indexOf("--project") + 1], "herdr");
  assert.equal(sArgs[sArgs.indexOf("--repo") + 1], leadRepo);
  assert.equal(sArgs[sArgs.indexOf("--on") + 1], "dev-box-01");
  assert.ok(sArgs.includes("--bypass-permissions"));
  assert.ok(sArgs.includes("--json"));

  // closeOverlay must NOT run before async CLI spawn completes
  assert.equal(env.closeOverlayCalls.length, 0);

  resolveTempSpawn({ ok: true, data: { terminal_addr: "dev-box-01/t501" } });
  await env.flushSpawns();
  assert.equal(env.closeOverlayCalls.length, 1);
  assert.equal(env.closeOverlayCalls[0].id, "ov-add-temp-create");
  assert.equal(env.runCalls[0].cmd, "layout.select");
  assert.equal(env.runCalls[1].cmd, "agent.focus");
  assert.deepEqual(env.runCalls[1].args, { terminal: "dev-box-01/t501" });

  // 30c. Click Add agent to team... -> opens add-team-agent -> select ilsa -> Add to Team
  env.openOverlayCalls.length = 0;
  env.closeOverlayCalls.length = 0;
  env.props = { ...menuOpen.props, overlay: "ov-lead-menu-2" };
  const menuView2 = createView("overlay", env.props, state);
  const menuTree2 = renderWithGuard(env, () =>
    panelsMod.renderOverlay(menuView2, env.createCx(), env.theme, state),
  );
  findById(menuTree2, "ov-agent-menu-add-agent")._handlers.click({}, env.createCx());
  assert.equal(env.closeOverlayCalls.length, 1);
  assert.equal(env.openOverlayCalls.length, 1);

  const addAgentCall = env.openOverlayCalls[0];
  assert.equal(addAgentCall.props.overlayKind, "add-team-agent");
  assert.deepEqual(addAgentCall.props.existingAgents, ["michael"]);

  let resolveCli;
  let resolveSendCli;
  let resolvePreset;
  const envAdd = resetHerdrTestEnv({
    props: { ...addAgentCall.props, overlay: "ov-add-team-dialog" },
    hcImpl: (args) => {
      if (args?.[0] === "get") {
        return Promise.resolve({ code: 0, stdout: "", stderr: "" });
      }
      return Promise.resolve({ code: 0, stdout: "", stderr: "" });
    },
  });
  const addOv = createView("overlay", envAdd.props, state);
  assert.equal(addOv.overlayState.saveToPreset, true);

  const addCliCalls = [];
  const presetSaves = [];
  const logCalls = [];
  addOv.client.runTeamCli = (args) => {
    addCliCalls.push(args);
    if (args?.[0] === "send") {
      return new Promise((resolve) => {
        resolveSendCli = resolve;
      });
    }
    return new Promise((resolve) => {
      resolveCli = resolve;
    });
  };
  addOv.client.saveTeamPreset = (payload) => {
    presetSaves.push(payload);
    return new Promise((resolve) => {
      resolvePreset = resolve;
    });
  };
  addOv.client.logMessage = async (payload) => {
    logCalls.push(payload);
    return { id: "msg-1", ...payload };
  };

  const addTree1 = renderWithGuard(envAdd, () =>
    panelsMod.renderOverlay(addOv, envAdd.createCx(), envAdd.theme, state),
  );
  assert.ok(findById(addTree1, "ov-add-team-agent-michael-live"), "michael should be tagged already live");
  assert.equal(findById(addTree1, "ov-add-team-agent-ilsa-live"), null);

  // Select ilsa and verify save-to-preset checkbox shows
  findById(addTree1, "ov-add-team-agent-ilsa")._handlers.click({}, envAdd.createCx());
  const addTree2 = renderWithGuard(envAdd, () =>
    panelsMod.renderOverlay(addOv, envAdd.createCx(), envAdd.theme, state),
  );
  const savePresetCb = findById(addTree2, "ov-add-team-save-preset");
  assert.ok(savePresetCb && collectText(savePresetCb).includes("Also save 'ilsa' to team preset 'Herdr Core'"));

  const addSubmitBtn = findById(addTree2, "ov-add-team-submit");
  assert.ok(addSubmitBtn?._handlers?.click, "expected ov-add-team-submit enabled");
  addSubmitBtn._handlers.click({}, envAdd.createCx());

  // Step 1: team spawn running; closeOverlay must NOT be called yet
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(addCliCalls.length, 1);
  assert.deepEqual(addCliCalls[0], [
    "spawn",
    "ilsa",
    "--persistent",
    "--on",
    "dev-box-01",
    "--repo",
    leadRepo,
    "--lead",
    leadAddr,
    "--parent",
    leadAddr,
    "--project",
    "herdr",
    "--json",
  ]);
  assert.equal(envAdd.closeOverlayCalls.length, 0, "closeOverlay must wait for runTeamCli");

  // Step 2: saveTeamPreset running; closeOverlay must NOT be called yet
  resolveCli({ ok: true, data: { terminal: "dev-box-01/t502", run: { id: "run-ilsa-502", terminal: "dev-box-01/t502" } } });
  for (let i = 0; i < 6 && presetSaves.length === 0; i += 1) {
    await Promise.resolve();
  }
  assert.equal(presetSaves.length, 1);
  assert.deepEqual(presetSaves[0].members, [
    { agent: "michael", role: "Orchestrator", count: 1, auto_spawn: true },
    { agent: "ilsa", role: "Implementer", count: 1, auto_spawn: true, machine: null, prompt: "" },
  ]);
  assert.equal(envAdd.closeOverlayCalls.length, 0, "closeOverlay must wait for saveTeamPreset");

  // Step 3: team send to Lead running; closeOverlay must NOT be called yet
  resolvePreset({ team: presetSaves[0] });
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(addCliCalls.length, 2);
  assert.equal(addCliCalls[1][0], "send");
  assert.ok(addCliCalls[1].includes("--"), "team send args must include '--' before target and body");
  const ddIdx = addCliCalls[1].indexOf("--");
  assert.equal(addCliCalls[1][ddIdx + 1], leadAddr);
  assert.match(addCliCalls[1][ddIdx + 2], /Added persistent teammate ilsa \(dev-box-01\/t502\)/);
  assert.equal(envAdd.closeOverlayCalls.length, 0, "closeOverlay must wait for team send");

  // Finish team send (queued when busy) -> closeOverlay runs strictly AFTER all async steps, without duplicate logMessage
  resolveSendCli({ ok: true, data: { sent: false, queued: true } });
  await envAdd.flushSpawns();
  assert.equal(logCalls.length, 0, "team send success already logs message on hub");
  assert.equal(envAdd.closeOverlayCalls.length, 1);
  assert.equal(envAdd.closeOverlayCalls[0].id, "ov-add-team-dialog");
  assert.equal(envAdd.notifyCalls.length, 1);
  assert.equal(envAdd.notifyCalls[0].level, "success");
  assert.match(envAdd.notifyCalls[0].body, /Queued notification/);
});

test("31. create-temp supports Raw Markdown mode, --no-worktree, bead & --task flags, and keeps overlay open on validation or CLI errors with zero render set_value()", async () => {
  const leadAddr = "dev-box-01/t500";
  const leadRepo = "/home/user/work/herdr-app";
  const env = resetHerdrTestEnv({
    machines: [
      { name: "dev-box-01", layout: "ready" },
      { name: "gpu-01", layout: "ready" },
    ],
    props: {
      role: "overlay",
      overlayKind: "create-temp",
      overlay: "ov-create-temp-31",
      leadTarget: {
        address: leadAddr,
        displayName: "Michael",
        machine: "dev-box-01",
        repo: leadRepo,
        project: "herdr",
      },
      machine: "dev-box-01",
      repo: leadRepo,
      project: "herdr",
      leadAddr,
      parentAddr: leadAddr,
    },
  });
  const state = makeBaseState({
    beads: [
      { id: "bd-11", title: "Verify auth cookies", status: "open", priority: 1, labels: ["project:herdr"] },
      { id: "bd-other", title: "Other project bead", status: "open", priority: 2, labels: ["project:other"] },
    ],
  });

  const tempOv = createView("overlay", env.props, state);
  const convertCalls31 = [];
  tempOv.client.convertAgentProfile = async ({ mode, data, markdown }) => {
    convertCalls31.push({ mode, data, markdown });
    if (mode === "to_markdown") {
      return {
        markdown: `---\nslug: ${data.slug}\nname: ${data.display_name || data.slug}\nharness: ${data.harness}\nmodel: ${data.model}\nrole: ${data.role}\n---\n\n${data.body || ""}\n`,
        profile: data,
      };
    }
    const text = String(markdown || "");
    if (!text.startsWith("---\n")) {
      const err = new Error("Missing YAML frontmatter opening '---'");
      err.status = 400;
      throw err;
    }
    return {
      markdown: text,
      profile: {
        slug: "custom-temp",
        display_name: "Custom Temp",
        harness: "pi",
        model: "sonnet",
        role: "Temp",
        body: "Inspect cookies.",
      },
    };
  };
  const cliCalls = [];
  let nextCliResult = { ok: false, error: "hub rejected temp" };
  tempOv.client.runTeamCli = async (args) => {
    cliCalls.push(args);
    return nextCliResult;
  };

  const tree1 = renderWithGuard(env, () =>
    panelsMod.renderOverlay(tempOv, env.createCx(), env.theme, state),
  );
  // Connected hc machines + local pills rendered
  assert.ok(findById(tree1, "ov-create-temp-machine-dev-box-01"));
  assert.ok(findById(tree1, "ov-create-temp-machine-gpu-01"));
  assert.ok(findById(tree1, "ov-create-temp-machine-local"));

  // Toggle Direct in repo (--no-worktree), expand bead picker, select bd-11, set task
  findById(tree1, "ov-create-temp-wt-direct")._handlers.click({}, env.createCx());
  assert.equal(tempOv.overlayState.noWorktree, true);
  findById(tree1, "ov-create-temp-bead-toggle")._handlers.click({}, env.createCx());
  const treeBeadOpen = renderWithGuard(env, () =>
    panelsMod.renderOverlay(tempOv, env.createCx(), env.theme, state),
  );
  assert.ok(findById(treeBeadOpen, "ov-create-temp-bead-bd-11"));
  assert.equal(findById(treeBeadOpen, "ov-create-temp-bead-bd-other"), null, "other project beads filtered out");
  findById(treeBeadOpen, "ov-create-temp-bead-bd-11")._handlers.click({}, env.createCx());
  assert.equal(tempOv.overlayState.bead, "bd-11");

  tempOv.overlayState.taskInput.set_value("Check SameSite flags");
  tempOv.overlayState.taskInput._emit("change", {}, env.createCx());

  // Switch to Raw Markdown mode -> verify Editor renders -> edit invalid markdown -> submit stays open with error
  findById(treeBeadOpen, "ov-temp-ed-mode-raw")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  const treeRaw = renderWithGuard(env, () =>
    panelsMod.renderOverlay(tempOv, env.createCx(), env.theme, state),
  );
  assert.ok(findById(treeRaw, "ov-temp-ed-raw-container"));

  assert.equal(tempOv.agentEd, undefined, "create-temp must not attach agentEd to view");
  tempOv.overlayState.agentEd.rawEditor.set_value("not valid frontmatter");
  tempOv.overlayState.agentEd.rawEditor._emit("change", {}, env.createCx());
  findById(treeRaw, "ov-create-temp-submit")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(cliCalls.length, 0);
  assert.equal(env.closeOverlayCalls.length, 0);
  assert.match(tempOv.overlayState.error, /Missing YAML frontmatter/);

  // Put valid raw markdown, switch back to Form -> round-trips cleanly
  const validMd = "---\nslug: custom-temp\nname: Custom Temp\nharness: pi\nmodel: sonnet\nrole: Temp\n---\n\nInspect cookies.\n";
  tempOv.overlayState.agentEd.rawEditor.set_value(validMd);
  tempOv.overlayState.agentEd.rawEditor._emit("change", {}, env.createCx());
  findById(treeRaw, "ov-temp-ed-mode-form")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(tempOv.overlayState.agentEd.mode, "form");
  assert.equal(tempOv.overlayState.agentEd.slugVal, "custom-temp");
  assert.equal(tempOv.overlayState.agentEd.harness, "pi");

  // CLI error keeps overlay open and sets overlayState.error
  const treeFormBack = renderWithGuard(env, () =>
    panelsMod.renderOverlay(tempOv, env.createCx(), env.theme, state),
  );
  findById(treeFormBack, "ov-create-temp-submit")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(cliCalls.length, 1);
  assert.equal(env.closeOverlayCalls.length, 0);
  assert.equal(tempOv.overlayState.error, "hub rejected temp");
  assert.equal(tempOv.overlayState.busy, false);

  // Success sends bead_id, --no-worktree, --task, and closes overlay + focuses terminal
  nextCliResult = { ok: true, data: { terminal: "dev-box-01/t509" } };
  findById(treeFormBack, "ov-create-temp-submit")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(cliCalls.length, 2);
  const okArgs = cliCalls[1];
  assert.equal(okArgs[0], "spawn");
  assert.equal(okArgs[1], "custom-temp");
  assert.equal(okArgs[2], "bd-11");
  assert.ok(okArgs.includes("--no-worktree"));
  assert.equal(okArgs[okArgs.indexOf("--task") + 1], "Check SameSite flags");
  assert.equal(env.closeOverlayCalls.length, 1);
  assert.equal(env.runCalls[0].cmd, "layout.select");
  assert.equal(env.runCalls[1].cmd, "agent.focus");
  assert.deepEqual(env.runCalls[1].args, { terminal: "dev-box-01/t509" });
});

test("59. Handoff/Memory scope dropdown, Load Team searchable bounded preset list, Create Temp machine discovery, and per-machine [repos] defaults", async () => {
  const env = resetHerdrTestEnv({
    machines: [
      { name: null, layout: "ready" },
      { name: "dev-02", layout: "ready" },
      { name: "gpu-01", layout: "ready" },
    ],
  });

  // 57a. 24 projects in Handoff/Memory editor render compact searchable Popup dropdown with zero inline scope pills
  const manyProjects = Array.from({ length: 24 }, (_, i) => `proj-${String(i + 1).padStart(2, "0")}`);
  const manyBeads = manyProjects.map((proj, idx) => ({
    id: `bd-p${idx + 1}`,
    title: `Task ${proj}`,
    status: "open",
    priority: 2,
    labels: [`project:${proj}`],
  }));
  const manyTeams = Array.from({ length: 20 }, (_, i) => ({
    slug: `team-${String(i + 1).padStart(2, "0")}`,
    name: `Team ${String(i + 1).padStart(2, "0")}`,
    description: i === 14 ? "Specialized QA squad" : `Preset description ${i + 1}`,
    project: manyProjects[i % manyProjects.length],
    repo: "",
    default_machine: "local",
    launch_mode: "lead",
    lead: "coder",
    members: [{ agent: "coder", role: "Lead", count: 1, auto_spawn: true }],
  }));
  const scaleState = makeBaseState({
    agentProfiles: [
      { slug: "coder", display_name: "Coder", harness: "claude", model: "sonnet", role: "Worker" },
    ],
    beads: manyBeads,
    teams: manyTeams,
    agentStates: [
      { agent: "coder", scope: "global", handoff_md: "Global handoff", memory_md: "Global mem" },
      { agent: "coder", scope: "proj-17", handoff_md: "Proj 17 handoff", memory_md: "Proj 17 mem" },
    ],
    config: {
      default_machine: "local",
      default_repo: "/Users/test/work/default-app",
      repos: {
        local: "/Users/test/work/local-app",
        "dev-02": "/home/dev/work/remote-app",
      },
    },
  });

  const stView = createView("panel", { role: "panel" }, scaleState);
  studioMod.initStudioState(stView);
  agentEdMod.initAgentEditorState(stView, "agent");
  env.sharedMap.set("team.studioTab", "agents");
  renderWithGuard(env, () => studioMod.renderAgentsStudio(stView, env.createCx(), env.theme, scaleState));
  await env.flushSpawns();
  stView.agentEd.mode = "memory";
  let stTree = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(stView, env.createCx(), env.theme, scaleState),
  );
  await env.flushSpawns();
  stTree = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(stView, env.createCx(), env.theme, scaleState),
  );
  assert.equal(findById(stTree, "agent-ed-mode-handoff"), null, "Handoff tab must not exist");
  assert.equal(findById(stTree, "agent-ed-scope-dropdown"), null, "per-project scope dropdown must be removed");
  assert.equal(findById(stTree, "agent-ed-scope-global"), null);
  assert.ok(findById(stTree, "agent-ed-memory-scope-pill"), "expected global scope pill");
  const budgetEl = findById(stTree, "agent-ed-memory-budget");
  assert.ok(budgetEl, "expected role memory budget indicator");
  assert.ok(collectText(budgetEl).join("").includes("/ 4000 chars"));
  assert.equal(stView.agentEd.stateScope, "global");
  assert.equal(stView.agentEd.memoryVal, "Global mem");

  // Enforces 4000-char role memory budget client-side before sending
  stView.agentEd.memoryEditor.set_value("Z".repeat(4001));
  stView.agentEd.memoryEditor._emit("change", {}, env.createCx());
  stTree = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(stView, env.createCx(), env.theme, scaleState),
  );
  findById(stTree, "agent-ed-save-state")._handlers.click({}, env.createCx());
  assert.match(stView.agentEd.error, /4000 chars/);

  // 57b. Load Team Preset renders search input and explicit capped scroll list (h <= 180)
  const ltProps = { role: "overlay", overlay: "ov-lt-scale", overlayKind: "load-team" };
  env.props = ltProps;
  const ltView = createView("overlay", ltProps, scaleState);
  let ltTree = renderWithGuard(env, () =>
    panelsMod.renderOverlay(ltView, env.createCx(), env.theme, scaleState),
  );
  await env.flushSpawns();
  ltTree = renderWithGuard(env, () =>
    panelsMod.renderOverlay(ltView, env.createCx(), env.theme, scaleState),
  );
  assert.ok(findById(ltTree, "ov-team-search"), "expected Load Team preset search input");
  const presetList = findById(ltTree, "ov-team-preset-list");
  assert.ok(presetList, "expected bounded ov-team-preset-list container");
  assert.ok(presetList._calls.some((c) => c[0] === "flex_none"), "ov-team-preset-list must call flex_none()");
  assert.equal(findById(findById(ltTree, "ov-team-body"), "ov-team-preset-list"), null, "ov-team-preset-list must not be nested inside ov-team-body");
  const presetListH = presetList._calls.find((c) => c[0] === "h");
  assert.ok(presetListH && Number(presetListH[1][0]) === 180, "20 presets must cap scroll height at 180px");
  assert.equal(collectText(findById(ltTree, "ov-team-preset-count")).join(""), "20");

  ltView.overlayState.teamSearchInput.set_value("Specialized QA");
  ltView.overlayState.teamSearchInput._emit("change", {}, env.createCx());
  ltTree = renderWithGuard(env, () =>
    panelsMod.renderOverlay(ltView, env.createCx(), env.theme, scaleState),
  );
  assert.ok(findById(ltTree, "ov-team-team-15"), "matching preset must remain visible");
  assert.equal(findById(ltTree, "ov-team-team-01"), null, "non-matching preset must be filtered out");
  assert.equal(collectText(findById(ltTree, "ov-team-preset-count")).join(""), "1 of 20");
  assert.equal(ltView.overlayState.team || "team-01", "team-01", "filtering must not clear active selection");

  // 57c. Create Temp passes view, syncs ed.defaultMachine & model discovery on machine switch, and syncs [repos]
  const ctProps = { role: "overlay", overlay: "ov-ct-scale", overlayKind: "create-temp", machine: "dev-02" };
  env.props = ctProps;
  const ctView = createView("overlay", ctProps, scaleState);
  const ctModelCalls = [];
  ctView.client.listHarnessModels = async (harness, opts) => {
    ctModelCalls.push({ harness, machine: opts?.machine });
    return {
      ok: true,
      data: { models: [{ id: `${opts?.machine}-model`, label: `${opts?.machine}-model`, group: opts?.machine }] },
    };
  };
  let ctTree = renderWithGuard(env, () =>
    panelsMod.renderOverlay(ctView, env.createCx(), env.theme, scaleState),
  );
  await env.flushSpawns();
  assert.equal(ctView.overlayState.repo, "/home/dev/work/remote-app", "create-temp init must read config.repos[machine]");
  assert.equal(ctView.overlayState.agentEd.defaultMachine, "dev-02");

  // Open model dropdown on dev-02 -> queries dev-02
  findById(ctTree, "ov-temp-ed-model")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(ctModelCalls, [{ harness: "claude", machine: "dev-02" }]);

  // Switch machine pill to local -> updates defaultMachine, triggers model discovery on local, and syncs config.repos.local
  ctTree = renderWithGuard(env, () =>
    panelsMod.renderOverlay(ctView, env.createCx(), env.theme, scaleState),
  );
  findById(ctTree, "ov-create-temp-machine-local")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(ctView.overlayState.machine, "local");
  assert.equal(ctView.overlayState.agentEd.defaultMachine, "local");
  assert.equal(ctView.overlayState.repo, "/Users/test/work/local-app");
  assert.equal(ctView.overlayState.repoInput.value(), "/Users/test/work/local-app");
  assert.ok(
    ctModelCalls.some((c) => c.harness === "claude" && c.machine === "local"),
    "machine switch in Create Temp must trigger model discovery on new machine",
  );

  // 57d. Spawn overlay syncs config.repos[machine] on init and machine switch (and respects repoDirty)
  const spProps = { role: "overlay", overlay: "ov-sp-repos", overlayKind: "spawn-agent", machine: "dev-02" };
  env.props = spProps;
  const spView = createView("overlay", spProps, scaleState);
  let spTree = renderWithGuard(env, () =>
    panelsMod.renderOverlay(spView, env.createCx(), env.theme, scaleState),
  );
  await env.flushSpawns();
  assert.equal(spView.overlayState.repo, "/home/dev/work/remote-app", "spawn init must read config.repos['dev-02']");

  findById(spTree, "ov-spawn-machine-local")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(spView.overlayState.repo, "/Users/test/work/local-app", "spawn switch to local must sync config.repos.local");

  spTree = renderWithGuard(env, () =>
    panelsMod.renderOverlay(spView, env.createCx(), env.theme, scaleState),
  );
  findById(spTree, "ov-spawn-machine-gpu-01")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(
    spView.overlayState.repo,
    "/Users/test/work/default-app",
    "spawn switch to machine without [repos] entry must fall back to config.default_repo",
  );

  // Once user edits repo (repoDirty), machine switch must preserve user's custom repo
  spView.overlayState.repoInput.set_value("/custom/user/repo");
  spView.overlayState.repoInput._emit("change", {}, env.createCx());
  assert.equal(spView.overlayState.repoDirty, true);
  spTree = renderWithGuard(env, () =>
    panelsMod.renderOverlay(spView, env.createCx(), env.theme, scaleState),
  );
  findById(spTree, "ov-spawn-machine-dev-02")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(spView.overlayState.repo, "/custom/user/repo");
});
