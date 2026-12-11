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
  lastTooltip,
  collectIdsByPrefix,
  makeBaseIdentityCtx,
  makeBaseState,
  createView,
  renderWithGuard,
  walkJsFiles,
} from "./_mod_test_helpers.mjs";

test("12. Zero synchronous .set_value() calls during render() across RoomDrawer, AgentsStudio, Config, and Overlays", async () => {
  const bigMemory = (name) => `# Memory for ${name}\n` + "M".repeat(3 * 1024);

  const profiles = ["lotte", "liesel", "greta"].map((slug) => ({
    slug,
    display_name: slug.toUpperCase(),
    harness: "claude",
    model: "sonnet",
    role: "Worker",
    markdown: `---\nslug: ${slug}\nname: ${slug.toUpperCase()}\nharness: claude\nmodel: sonnet\nrole: Worker\n---\n\nInstructions for ${slug}.\n`,
  }));
  const agentStates = ["lotte", "liesel", "greta"].map((slug) => ({
    scope: "global",
    agent: slug,
    memory_md: bigMemory(slug),
    updated_at: "2026-04-01T12:00:00Z",
  }));
  const teams = [
    {
      slug: "alpha-team",
      name: "Alpha Team",
      project: "herdr",
      repo: "/home/user/work/herdr-workspace",
      default_machine: "dev-box-01",
      launch_mode: "lead",
      lead: "lotte",
      members: [{ agent: "lotte", role: "Lead", count: 1, auto_spawn: true }],
    },
  ];

  const env = resetHerdrTestEnv({
    terminals: [
      { address: "dev-box-01/t1", state: "live", labels: { "team.agent": "lotte" } },
      { address: "dev-box-01/t2", state: "live", labels: { "team.agent": "liesel" } },
      { address: "dev-box-01/t3", state: "live", labels: { "team.agent": "greta" } },
    ],
    focused: { agent: "dev-box-01/t1" },
  });
  env.sharedMap.set("team.drawerTab", "agent");

  const state = makeBaseState({
    agentProfiles: profiles,
    agentStates,
    teams,
  });

  // 12a. RoomDrawer switching lotte -> liesel -> greta across form / memory (no handoff tab)
  const drawerView = createView("room-drawer", {}, state);
  for (const [addr, slug] of [
    ["dev-box-01/t1", "lotte"],
    ["dev-box-01/t2", "liesel"],
    ["dev-box-01/t3", "greta"],
  ]) {
    env.focused = { agent: addr };
    renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
    await env.flushSpawns();
    // Switch mode to memory and render again (verifying state editor hydrates asynchronously, never in render)
    drawerView.agentEd.mode = "memory";
    renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
    await env.flushSpawns();
    assert.equal(drawerView.agentEd.memoryEditor.value(), bigMemory(slug));

    drawerView.agentEd.mode = "form";
    renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
    await env.flushSpawns();
    assert.equal(drawerView.agentEd.slug, slug);
  }

  // 12b. AgentsStudio (agents & teams subtabs)
  const panelView = createView("panel", {}, state);
  env.sharedMap.set("team.studioTab", "agents");
  renderWithGuard(env, () => studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state));
  await env.flushSpawns();
  env.sharedMap.set("team.studioTab", "teams");
  renderWithGuard(env, () => studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state));
  await env.flushSpawns();

  // 12c. Config (including Fleet Summary card hydration)
  const cfgState = makeBaseState({
    ...state,
    config: {
      ...tomlMod.defaultConfig(),
      summary: {
        enabled: true,
        api_url: "https://llm.example.com/v1/chat/completions",
        model: "cerebras/qwen-3.8-27b",
        api_key_file: "~/.config/herdr-team/summary-key",
        api_key_env: "",
        auth_provider: "custom-provider",
        max_turns: 4,
        timeout_sec: 25,
        api_key_status: "loaded",
      },
    },
  });
  renderWithGuard(env, () => configMod.renderConfig(panelView, env.createCx(), env.theme, cfgState));
  await env.flushSpawns();
  assert.equal(panelView.cfg.summaryApiUrlInput.value(), "https://llm.example.com/v1/chat/completions");
  assert.equal(panelView.cfg.summaryMaxTurnsInput.value(), "4");

  // 12d. LoadTeam, Spawn, & CreateTemp overlays
  env.props = { role: "overlay", overlayKind: "load-team", overlay: "ov-1" };
  const loadTeamOv = createView("overlay", env.props, state);
  loadTeamOv.overlayState.repo = "";
  renderWithGuard(env, () => panelsMod.renderOverlay(loadTeamOv, env.createCx(), env.theme, state));
  await env.flushSpawns();

  env.props = { role: "overlay", overlayKind: "spawn-agent", overlay: "ov-2" };
  const spawnOv = createView("overlay", env.props, state);
  spawnOv.overlayState.repo = "";
  renderWithGuard(env, () => panelsMod.renderOverlay(spawnOv, env.createCx(), env.theme, state));
  await env.flushSpawns();

  env.props = {
    role: "overlay",
    overlayKind: "create-temp",
    overlay: "ov-3",
    machine: "dev-box-01",
    leadAddr: "dev-box-01/t1",
    parentAddr: "dev-box-01/t1",
    project: "herdr",
  };
  const createTempOv = createView("overlay", env.props, state);
  createTempOv.overlayState.repo = "";
  renderWithGuard(env, () => panelsMod.renderOverlay(createTempOv, env.createCx(), env.theme, state));
  await env.flushSpawns();

  // 12e. Overview (first render spawns async summary refresh with zero render set_value())
  panelView.client.runTeamCli = async () => ({
    ok: true,
    data: { items: [], count: 0, llm_configured: false, llm_model: "" },
  });
  renderWithGuard(env, () => overviewMod.renderOverview(panelView, env.createCx(), env.theme, state));
  await env.flushSpawns();
  assert.equal(panelView.overview.loadedOnce, true);
});

test("27. Config panel renders IDLE WATCHDOG SEC, displays live watchdog: 60s/off in Card 1, sends --idle-watchdog-sec 90 on Save, validates bounds, and executes zero render set_value()", async () => {
  // parseConfigToml parses idle_watchdog_sec and defaults to 60
  assert.equal(tomlMod.defaultConfig().idle_watchdog_sec, 60);
  assert.equal(tomlMod.defaultConfig().lead_working_watchdog_sec, 14400);
  assert.equal(tomlMod.parseConfigToml("idle_watchdog_sec = 90\n").idle_watchdog_sec, 90);
  assert.equal(tomlMod.parseConfigToml("lead_working_watchdog_sec = 7200\n").lead_working_watchdog_sec, 7200);
  assert.equal(tomlMod.parseConfigToml("lead_working_watchdog_sec = 90000\n").lead_working_watchdog_sec, 14400);
  assert.equal(tomlMod.parseConfigToml("idle_watchdog_sec = 0\n").idle_watchdog_sec, 0);
  assert.equal(tomlMod.parseConfigToml("idle_watchdog_sec = 4000\n").idle_watchdog_sec, 60);

  const env = resetHerdrTestEnv();
  const state = makeBaseState({
    hubSettings: {
      max_concurrent_runs: 8,
      idle_watchdog_sec: 60,
      active_runs: 0,
      active_temp_runs: 0,
    },
  });

  const panelView = createView("panel", {}, state);
  const saveCalls = [];
  panelView.client.saveConfigSettings = async (args) => {
    saveCalls.push(args);
    return { ok: true, data: { saved: "~/.config/herdr-team/config.toml", hub_synced: true } };
  };

  // Initial render + async hydration
  const tree1 = renderWithGuard(env, () =>
    configMod.renderConfig(panelView, env.createCx(), env.theme, state),
  );
  await env.flushSpawns();
  assert.equal(panelView.cfg.idleWatchdogInput.value(), "60");

  // Card 1 displays live watchdog: 60s; Card 2 displays IDLE WATCHDOG SEC (0=OFF)
  const card1Text = collectText(findById(tree1, "config-status-hub")).join(" ");
  assert.ok(card1Text.includes("watchdog: 60s"), `expected watchdog: 60s in Card 1, got: ${card1Text}`);
  const card2Text = collectText(findById(tree1, "config-card-settings")).join(" ");
  assert.ok(card2Text.includes("IDLE WATCHDOG SEC (0=OFF)"), "missing IDLE WATCHDOG SEC label");
  assert.ok(findById(tree1, "config-idle-watchdog-wrap"), "missing config-idle-watchdog-wrap");

  // Card 1 shows watchdog: off when idle_watchdog_sec === 0
  const offState = makeBaseState({
    hubSettings: { max_concurrent_runs: 8, idle_watchdog_sec: 0, active_runs: 0, active_temp_runs: 0 },
  });
  const offTree = renderWithGuard(env, () =>
    configMod.renderConfig(panelView, env.createCx(), env.theme, offState),
  );
  assert.ok(collectText(findById(offTree, "config-status-hub")).join(" ").includes("watchdog: off"));

  // Reject invalid negative and > 3600 values
  const saveBtn = findById(tree1, "config-btn-save");
  for (const badVal of ["-5", "3601", "abc"]) {
    panelView.cfg.idleWatchdogInput.set_value(badVal);
    panelView.cfg.idleWatchdogInput._emit("change", {}, env.createCx());
    saveBtn._handlers.click({}, env.createCx());
    assert.match(panelView.cfg.error, /IDLE WATCHDOG SEC/);
    assert.equal(saveCalls.length, 0);
  }

  // Valid value 90 -> Save passes --idle-watchdog-sec 90
  panelView.cfg.idleWatchdogInput.set_value("90");
  panelView.cfg.idleWatchdogInput._emit("change", {}, env.createCx());
  saveBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();

  assert.equal(saveCalls.length, 1);
  const idx = saveCalls[0].indexOf("--idle-watchdog-sec");
  assert.ok(idx >= 0, `expected --idle-watchdog-sec in ${JSON.stringify(saveCalls[0])}`);
  assert.equal(saveCalls[0][idx + 1], "90");

  // computeDigest captures idle_watchdog_sec in config and hubSettings
  const c = new clientMod.TeamClient();
  c.state.config.idle_watchdog_sec = 60;
  c.state.hubSettings = { max_concurrent_runs: 8, idle_watchdog_sec: 60 };
  const d1 = c.computeDigest();
  c.state.hubSettings.idle_watchdog_sec = 90;
  const d2 = c.computeDigest();
  assert.notEqual(d1, d2);

  // Dynamic [worktree_roots] rows generated from connected machines() and config.worktree_roots
  const dynEnv = resetHerdrTestEnv({ machines: [{ name: "dev-host-1", layout: "ready" }] });
  const dynState = makeBaseState({
    config: {
      ...tomlMod.defaultConfig(),
      worktree_roots: { local: "~/.herdr/wt", "dev-host-1": "/srv/wt" },
    },
  });
  const dynView = createView("panel", {}, dynState);
  dynView.client.config = dynState.config;
  const dynSaves = [];
  dynView.client.saveConfigSettings = async (args) => {
    dynSaves.push(args);
    return { ok: true, data: { saved: "~/.config/herdr-team/config.toml", hub_synced: true } };
  };
  renderWithGuard(dynEnv, () => configMod.renderConfig(dynView, dynEnv.createCx(), dynEnv.theme, dynState));
  await dynEnv.flushSpawns();
  const dynTree = renderWithGuard(dynEnv, () =>
    configMod.renderConfig(dynView, dynEnv.createCx(), dynEnv.theme, dynState),
  );
  assert.ok(findById(dynTree, "config-wt-local-wrap"), "expected local worktree root input");
  assert.ok(findById(dynTree, "config-wt-dev-host-1-wrap"), "expected dynamic remote worktree root input");
  assert.ok(findById(dynTree, "config-roster-mach-dev-host-1"), "expected dynamic roster target machine pill");
  findById(dynTree, "config-btn-save")._handlers.click({}, dynEnv.createCx());
  await dynEnv.flushSpawns();
  assert.equal(dynSaves.length, 1);
  assert.ok(dynSaves[0].includes("local=~/.herdr/wt"));
  assert.ok(dynSaves[0].includes("dev-host-1=/srv/wt"));

  // (a) Editing a dynamically added [worktree_roots] input and saving passes the updated value
  const remoteEntry = dynView.cfg.wtInputs.get("dev-host-1");
  remoteEntry.input.set_value("/srv/wt-updated");
  remoteEntry.input._emit("change", {}, dynEnv.createCx());
  assert.equal(dynView.cfg.dirty, true);
  findById(dynTree, "config-btn-save")._handlers.click({}, dynEnv.createCx());
  await dynEnv.flushSpawns();
  assert.equal(dynSaves.length, 2);
  assert.ok(dynSaves[1].includes("dev-host-1=/srv/wt-updated"));

  // (b) Setting cfgSt.dirty = true before a remote machine's worktree_roots arrives still hydrates wtInputs
  // and does NOT emit --remove-worktree-root-machine on save
  const lateEnv = resetHerdrTestEnv();
  const lateState = makeBaseState({
    config: {
      ...tomlMod.defaultConfig(),
      worktree_roots: { local: "~/.herdr/wt" },
    },
  });
  const lateView = createView("panel", {}, lateState);
  lateView.client.config = lateState.config;
  const lateSaves = [];
  lateView.client.saveConfigSettings = async (args) => {
    lateSaves.push(args);
    return { ok: true, data: { saved: "~/.config/herdr-team/config.toml", hub_synced: true } };
  };
  renderWithGuard(lateEnv, () => configMod.renderConfig(lateView, lateEnv.createCx(), lateEnv.theme, lateState));
  await lateEnv.flushSpawns();

  // User edits defaultRepo -> dirty === true, before remote machine "dev-host-2" arrives
  lateView.cfg.defaultRepoInput.set_value("/srv/edited-repo");
  lateView.cfg.defaultRepoInput._emit("change", {}, lateEnv.createCx());
  assert.equal(lateView.cfg.dirty, true);

  // Now remote machine's worktree_roots arrives on snapshot update while dirty === true
  const arrivedState = makeBaseState({
    config: {
      ...tomlMod.defaultConfig(),
      worktree_roots: { local: "~/.herdr/wt", "dev-host-2": "/srv/wt-two" },
    },
  });
  const arrivedTree = renderWithGuard(lateEnv, () =>
    configMod.renderConfig(lateView, lateEnv.createCx(), lateEnv.theme, arrivedState),
  );
  await lateEnv.flushSpawns();

  assert.equal(lateView.cfg.defaultRepo, "/srv/edited-repo", "dirty user edit must not be overwritten");
  assert.ok(lateView.cfg.wtInputs.has("dev-host-2"), "new machine wtInputs entry must be hydrated even while dirty");
  assert.equal(lateView.cfg.wtValues["dev-host-2"], "/srv/wt-two");

  findById(arrivedTree, "config-btn-save")._handlers.click({}, lateEnv.createCx());
  await lateEnv.flushSpawns();
  assert.equal(lateSaves.length, 1);
  assert.ok(!lateSaves[0].includes("--remove-worktree-root-machine"), `unexpected removal in ${JSON.stringify(lateSaves[0])}`);
  assert.ok(lateSaves[0].includes("dev-host-2=/srv/wt-two"));
});

test("52. Config Fleet Summary card hydrates without render set_value(), shows api_key_status badge, validates bounds, and saves via CLI", async () => {
  const env = resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  try {
    globalThis.fetch = async (url) => {
      const u = String(url);
      let body = { items: [] };
      if (u.includes("/v0/beads/issues")) {
        body = { items: [], has_more: false };
      } else if (u.includes("/v0/beads/context")) {
        body = { backend: "dolt", database: "herdr", bd_version: "0.9.0" };
      } else if (u.includes("/snapshot")) {
        body = {
          revision: 1,
          runs: [],
          messages: [],
          questions: [],
          automations: [],
          automation_runs: [],
          context_rules: [],
          webhooks: [],
          webhook_events: [],
          notes: [],
          teams: [],
          agents: [{ slug: "coder", display_name: "Coder", harness: "pi", model: "sonnet", role: "Worker" }],
          agent_state: [],
          settings: { max_concurrent_runs: 8, idle_watchdog_sec: 60 },
          activity: {},
        };
      }
      return {
        ok: true,
        status: 200,
        headers: { get: () => null },
        async text() {
          return JSON.stringify(body);
        },
      };
    };

    assert.equal(tomlMod.defaultConfig().summary.model, "");
    assert.equal(tomlMod.defaultConfig().summary.background_journal, true);
    assert.equal(tomlMod.parseConfigToml('[summary]\nenabled = true\n').summary.model, "");
    assert.equal(tomlMod.parseConfigToml('[summary]\nenabled = true\n').summary.background_journal, true);
    assert.equal(tomlMod.parseConfigToml('[summary]\nbackground_journal = false\n').summary.background_journal, false);
    assert.equal(tomlMod.parseConfigToml('[summary]\nmodel = ""\n').summary.model, "");

    env.files.set(
      "/Users/test/.config/herdr-team/config.toml",
      [
        'bd_url = "http://127.0.0.1:8420"',
        'hub_url = "http://127.0.0.1:8421"',
        "",
        "[summary]",
        "enabled = true",
        'api_url = "https://gateway.example.com/v1/chat/completions"',
        'model = "cerebras/qwen-3.8-27b"',
        'api_key_file = "~/.config/herdr-team/summary-key"',
        'api_key_env = ""',
        'auth_provider = ""',
        "max_turns = 5",
        "timeout_sec = 30",
        "",
      ].join("\n"),
    );
    env.files.set("/Users/test/.config/herdr-team/summary-key", "secret-token-value\n");

    const panelView = createView("panel");
    await panelView.client.loadConfig(true);
    assert.equal(panelView.client.config.summary.model, "cerebras/qwen-3.8-27b");
    assert.equal(panelView.client.config.summary.max_turns, 5);
    assert.equal(panelView.client.state.summaryApiKeyStatus, "loaded");
    // Raw key must never be stored on state or config
    assert.equal(JSON.stringify(panelView.client.snapshot()).includes("secret-token-value"), false);

    const cliCalls = [];
    panelView.client.runTeamCli = async (args) => {
      cliCalls.push(args);
      env.files.set(
        "/Users/test/.config/herdr-team/config.toml",
        [
          'bd_url = "http://127.0.0.1:8420"',
          'hub_url = "http://127.0.0.1:8421"',
          "",
          "[summary]",
          "enabled = false",
          'api_url = "https://gateway.example.com/v1/chat/completions"',
          'model = "qwen/qwen3-32b"',
          'api_key_file = ""',
          'api_key_env = "SUMMARY_KEY"',
          'auth_provider = "custom-provider"',
          "max_turns = 4",
          "timeout_sec = 30",
          "",
        ].join("\n"),
      );
      return {
        ok: true,
        data: {
          saved: "/Users/test/.config/herdr-team/config.toml",
          config: {
            summary: {
              enabled: false,
              api_url: "https://gateway.example.com/v1/chat/completions",
              model: "qwen/qwen3-32b",
              auth_provider: "custom-provider",
              api_key_file: "",
              api_key_env: "SUMMARY_KEY",
              max_turns: 4,
              api_key_status: "missing",
            },
          },
        },
      };
    };

    const tree1 = renderWithGuard(env, () =>
      configMod.renderConfig(panelView, env.createCx(), env.theme, panelView.client.snapshot()),
    );
    await env.flushSpawns();
    assert.ok(findById(tree1, "cfg-summary-card"));
    assert.ok(collectText(findById(tree1, "cfg-summary-card")).includes("MODEL (OPTIONAL -- INHERITS SHEPHERD)"));
    assert.ok(collectText(findById(tree1, "cfg-summary-key-status")).includes("Key loaded"));
    assert.equal(panelView.cfg.summaryApiUrlInput.value(), "https://gateway.example.com/v1/chat/completions");
    assert.equal(panelView.cfg.summaryModelInput.value(), "cerebras/qwen-3.8-27b");
    assert.ok(
      fs
        .readFileSync(path.join(MOD_ROOT, "views/config/index.js"), "utf8")
        .includes("Inherit Shepherd model (inception/mercury-3)"),
    );
    assert.equal(panelView.cfg.summaryMaxTurnsInput.value(), "5");

    // Key missing, Key via env, and Heuristic mode status badges
    const missingState = makeBaseState({
      summaryApiKeyStatus: "missing",
      config: {
        ...tomlMod.defaultConfig(),
        summary: { ...tomlMod.defaultConfig().summary, api_key_file: "~/.config/missing" },
      },
    });
    const missingView = createView("panel", {}, missingState);
    const missingTree = renderWithGuard(env, () =>
      configMod.renderConfig(missingView, env.createCx(), env.theme, missingState),
    );
    await env.flushSpawns();
    assert.ok(collectText(findById(missingTree, "cfg-summary-key-status")).includes("Key missing"));

    const envState = makeBaseState({
      summaryApiKeyStatus: "env",
      config: {
        ...tomlMod.defaultConfig(),
        summary: { ...tomlMod.defaultConfig().summary, enabled: true, api_key_env: "MY_SUMMARY_KEY" },
      },
    });
    const envView = createView("panel", {}, envState);
    const envTree = renderWithGuard(env, () =>
      configMod.renderConfig(envView, env.createCx(), env.theme, envState),
    );
    await env.flushSpawns();
    assert.ok(collectText(findById(envTree, "cfg-summary-key-status")).includes("Key via env"));

    const heuristicState = makeBaseState({
      summaryApiKeyStatus: "unconfigured",
      config: {
        ...tomlMod.defaultConfig(),
        summary: { ...tomlMod.defaultConfig().summary, enabled: true },
      },
    });
    const heuristicView = createView("panel", {}, heuristicState);
    const heuristicTree = renderWithGuard(env, () =>
      configMod.renderConfig(heuristicView, env.createCx(), env.theme, heuristicState),
    );
    await env.flushSpawns();
    assert.ok(collectText(findById(heuristicTree, "cfg-summary-key-status")).includes("Heuristic mode"));
    assert.equal(heuristicView.cfg.summaryModelInput.value(), "");

    // Validation: invalid max_turns, invalid URL, invalid AUTH PROVIDER, invalid API KEY ENV VAR
    panelView.cfg.summaryMaxTurnsInput.set_value("12");
    panelView.cfg.summaryMaxTurnsInput._emit("change", {}, env.createCx());
    findById(tree1, "cfg-summary-save")._handlers.click({}, env.createCx());
    await env.flushSpawns();
    assert.equal(cliCalls.length, 0);
    assert.match(panelView.cfg.summaryError, /1 and 10/i);

    panelView.cfg.summaryMaxTurnsInput.set_value("4");
    panelView.cfg.summaryMaxTurnsInput._emit("change", {}, env.createCx());
    panelView.cfg.summaryApiUrlInput.set_value("ftp://bad-url");
    panelView.cfg.summaryApiUrlInput._emit("change", {}, env.createCx());
    findById(tree1, "cfg-summary-save")._handlers.click({}, env.createCx());
    await env.flushSpawns();
    assert.equal(cliCalls.length, 0);
    assert.match(panelView.cfg.summaryError, /http:\/\/ or https:\/\//i);

    panelView.cfg.summaryApiUrlInput.set_value("https://gateway.example.com/v1/chat/completions");
    panelView.cfg.summaryApiUrlInput._emit("change", {}, env.createCx());
    panelView.cfg.summaryAuthProviderInput.set_value("bad provider!");
    panelView.cfg.summaryAuthProviderInput._emit("change", {}, env.createCx());
    findById(tree1, "cfg-summary-save")._handlers.click({}, env.createCx());
    await env.flushSpawns();
    assert.equal(cliCalls.length, 0);
    assert.match(panelView.cfg.summaryError, /AUTH PROVIDER/i);

    panelView.cfg.summaryAuthProviderInput.set_value("custom-provider");
    panelView.cfg.summaryAuthProviderInput._emit("change", {}, env.createCx());
    panelView.cfg.summaryApiKeyEnvInput.set_value("123-BAD");
    panelView.cfg.summaryApiKeyEnvInput._emit("change", {}, env.createCx());
    findById(tree1, "cfg-summary-save")._handlers.click({}, env.createCx());
    await env.flushSpawns();
    assert.equal(cliCalls.length, 0);
    assert.match(panelView.cfg.summaryError, /API KEY ENV VAR/i);

    // Blank MODEL is allowed (inherits shepherd.model) and passes --summary-model ""
    panelView.cfg.summaryApiKeyFileInput.set_value("");
    panelView.cfg.summaryApiKeyFileInput._emit("change", {}, env.createCx());
    panelView.cfg.summaryApiKeyEnvInput.set_value("SUMMARY_KEY");
    panelView.cfg.summaryApiKeyEnvInput._emit("change", {}, env.createCx());
    panelView.cfg.summaryModelInput.set_value("   ");
    panelView.cfg.summaryModelInput._emit("change", {}, env.createCx());
    findById(tree1, "cfg-summary-save")._handlers.click({}, env.createCx());
    await env.flushSpawns();
    assert.equal(cliCalls.length, 1);
    assert.equal(cliCalls[0][cliCalls[0].indexOf("--summary-model") + 1], "");

    // Explicit MODEL override + toggle Enabled -> Save Summary invokes team config set --summary-* --json
    panelView.cfg.summaryModelInput.set_value("qwen/qwen3-32b");
    panelView.cfg.summaryModelInput._emit("change", {}, env.createCx());
    findById(tree1, "cfg-summary-enabled")._handlers.click({}, env.createCx());
    findById(tree1, "cfg-summary-save")._handlers.click({}, env.createCx());
    await env.flushSpawns();

    assert.equal(cliCalls.length, 2);
    assert.deepEqual(cliCalls[1], [
      "config",
      "set",
      "--no-summary-enabled",
      "--summary-api-url",
      "https://gateway.example.com/v1/chat/completions",
      "--summary-model",
      "qwen/qwen3-32b",
      "--summary-auth-provider",
      "custom-provider",
      "--summary-api-key-file",
      "",
      "--summary-api-key-env",
      "SUMMARY_KEY",
      "--summary-max-turns",
      "4",
      "--summary-background-journal",
      "true",
      "--json",
    ]);
    assert.equal(panelView.cfg.summaryDirty, false);
    assert.equal(panelView.cfg.summaryApiKeyStatus, "missing");

    // Re-enable and save with --summary-enabled; real forceRefresh reloads config.toml (summaryApiKeyStatus === "env")
    panelView.client.runTeamCli = async (args) => {
      cliCalls.push(args);
      env.files.set(
        "/Users/test/.config/herdr-team/config.toml",
        [
          'bd_url = "http://127.0.0.1:8420"',
          'hub_url = "http://127.0.0.1:8421"',
          "",
          "[summary]",
          "enabled = true",
          "background_journal = true",
          'api_url = "https://gateway.example.com/v1/chat/completions"',
          'model = "qwen/qwen3-32b"',
          'api_key_file = ""',
          'api_key_env = "SUMMARY_KEY"',
          'auth_provider = "custom-provider"',
          "max_turns = 4",
          "timeout_sec = 30",
          "",
        ].join("\n"),
      );
      return {
        ok: true,
        data: {
          saved: "/Users/test/.config/herdr-team/config.toml",
          config: {
            summary: {
              enabled: true,
              background_journal: true,
              api_url: "https://gateway.example.com/v1/chat/completions",
              model: "qwen/qwen3-32b",
              auth_provider: "custom-provider",
              api_key_file: "",
              api_key_env: "SUMMARY_KEY",
              max_turns: 4,
              api_key_status: "missing",
            },
          },
        },
      };
    };
    const treeDisabled = renderWithGuard(env, () =>
      configMod.renderConfig(panelView, env.createCx(), env.theme, panelView.client.snapshot()),
    );
    await env.flushSpawns();
    findById(treeDisabled, "cfg-summary-enabled")._handlers.click({}, env.createCx());
    findById(treeDisabled, "cfg-summary-save")._handlers.click({}, env.createCx());
    await env.flushSpawns();
    assert.equal(cliCalls.length, 3);
    assert.equal(cliCalls[2][2], "--summary-enabled");
    assert.equal(cliCalls[2][cliCalls[2].indexOf("--summary-background-journal") + 1], "true");
    assert.equal(panelView.client.state.summaryApiKeyStatus, "env");

    // Re-render panelView directly with post-forceRefresh snapshot() to confirm Key missing and feedback survive
    renderWithGuard(env, () =>
      configMod.renderConfig(panelView, env.createCx(), env.theme, panelView.client.snapshot()),
    );
    await env.flushSpawns();
    const treeAfterReload = renderWithGuard(env, () =>
      configMod.renderConfig(panelView, env.createCx(), env.theme, panelView.client.snapshot()),
    );
    const feedbackText = collectText(findById(treeAfterReload, "config-summary-feedback")).join(" ");
    assert.match(feedbackText, /Saved Fleet Summary settings/i);
    assert.ok(
      collectText(findById(treeAfterReload, "cfg-summary-key-status")).includes("Key missing"),
      "CLI-verified Key missing status must be preserved across post-forceRefresh reload when api_key_env is set",
    );

    // Background session journal checkbox discloses endpoint + best-effort redaction and saves --summary-background-journal false
    const bgCheckbox = findById(treeAfterReload, "cfg-summary-background-journal");
    assert.ok(bgCheckbox, "expected cfg-summary-background-journal checkbox");
    assert.ok(String(lastTooltip(bgCheckbox) || "").includes("https://gateway.example.com/v1/chat/completions"));
    assert.match(String(lastTooltip(bgCheckbox) || ""), /best-effort/i);
    assert.match(collectText(bgCheckbox).join(" "), /best-effort redaction/i);
    bgCheckbox._handlers.click({}, env.createCx());
    assert.equal(panelView.cfg.summaryBackgroundJournal, false);
    findById(treeAfterReload, "cfg-summary-save")._handlers.click({}, env.createCx());
    await env.flushSpawns();
    assert.equal(cliCalls.length, 4);
    assert.equal(cliCalls[3][cliCalls[3].indexOf("--summary-background-journal") + 1], "false");
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("70. TOML multiline/[[tables]]/unicode round-trip, path picker dotfiles & --, Config default_repo clear & Shepherd re-hydration, and core guards", async () => {
  // 1) TOML parser: multiline basic & literal strings, [[array]] headers, unicode & control escapes
  const tomlDoc = [
    'bd_url = "http://127.0.0.1:8420"',
    'default_repo = "/srv/work/repo"',
    "",
    "[[extra_items]]",
    'name = "ignored"',
    'default_repo = "/wrong/repo"',
    'snippet = """',
    "key_inside_multiline = true",
    '"""',
    "",
    "[shepherd]",
    'harness = "pi"',
    'model = "inception/mercury-3"',
    'custom_prompt = """',
    "Line 1: keep = and # literal",
    'Line 2: quoted "ok" and unicode \\u2713 \\U0001F600',
    "Line 3: trimmed \\",
    "   continuation",
    'trailing quotes """""',
    "",
    "[summary]",
    "enabled = true",
    "model = '''",
    "raw\\nmodel = stay",
    "'''",
    "",
    "[worktree_roots]",
    'local = "/tmp/wt\\u002droot"',
  ].join("\n");

  const parsed = tomlMod.parseConfigToml(tomlDoc);
  assert.equal(parsed.default_repo, "/srv/work/repo", "[[extra_items]] must not leak into top-level");
  assert.equal(parsed.shepherd.harness, "pi");
  assert.equal(
    parsed.shepherd.custom_prompt,
    'Line 1: keep = and # literal\nLine 2: quoted "ok" and unicode \u2713 \u{1F600}\nLine 3: trimmed continuation\ntrailing quotes ""',
  );
  assert.equal(parsed.summary.model, "raw\\nmodel = stay\n");
  assert.equal(parsed.worktree_roots.local, "/tmp/wt-root");

  // Single-line basic string escapes (like config.py _toml_str output) round-trip cleanly
  const singleLineToml = '[shepherd]\ncustom_prompt = "Line A\\nLine B\\t\\u2713 \\U0001F680 \\b\\f"\n';
  const parsedSingle = tomlMod.parseConfigToml(singleLineToml);
  assert.equal(parsedSingle.shepherd.custom_prompt, "Line A\nLine B\t\u2713 \u{1F680} \b\f");
  assert.equal(tomlMod.parseTomlValue('"""\nhello = world\n"""'), "hello = world\n");
  assert.equal(tomlMod.parseTomlValue("'''\nraw\\n#keep'''''"), "raw\\n#keep''");

  // 2) Remote path picker lists dot-directories (.config, .herdr, .local, .pi) & leading-dash names with --
  if (fs.existsSync("/bin/sh")) {
    const dotRoot = fs.mkdtempSync(path.join(os.tmpdir(), "herdr-dots-"));
    try {
      fs.mkdirSync(path.join(dotRoot, ".config"));
      fs.mkdirSync(path.join(dotRoot, ".herdr"));
      fs.mkdirSync(path.join(dotRoot, "-dashdir"));
      fs.mkdirSync(path.join(dotRoot, "visible"));
      fs.writeFileSync(path.join(dotRoot, ".env"), "x", "utf8");
      fs.writeFileSync(path.join(dotRoot, "-dashfile"), "y", "utf8");

      const dotOut = execFileSync(
        "/bin/sh",
        ["-c", pathPickerMod.REMOTE_LIST_SH, "browse", dotRoot, "file"],
        { encoding: "utf8" },
      );
      const dotParsed = pathPickerMod.parseRemoteBrowseOutput(dotOut);
      const dirNames = dotParsed.entries.filter((e) => e.kind === "dir").map((e) => e.name);
      const fileNames = dotParsed.entries.filter((e) => e.kind === "file").map((e) => e.name);
      assert.ok(dirNames.includes(".config"), "REMOTE_LIST_SH must list .config");
      assert.ok(dirNames.includes(".herdr"), "REMOTE_LIST_SH must list .herdr");
      assert.ok(dirNames.includes("-dashdir"), "REMOTE_LIST_SH must list -dashdir");
      assert.ok(dirNames.includes("visible"));
      assert.ok(!dirNames.includes(".") && !dirNames.includes(".."), "must never list . or ..");
      assert.ok(fileNames.includes(".env"), "REMOTE_LIST_SH must list .env");
      assert.ok(fileNames.includes("-dashfile"), "REMOTE_LIST_SH must list -dashfile");

      const dashStartOut = execFileSync(
        "/bin/sh",
        ["-c", pathPickerMod.REMOTE_LIST_SH, "browse", path.join(dotRoot, "-dashdir"), "folder"],
        { encoding: "utf8" },
      );
      const dashParsed = pathPickerMod.parseRemoteBrowseOutput(dashStartOut);
      assert.equal(dashParsed.cwd, fs.realpathSync(path.join(dotRoot, "-dashdir")));
    } finally {
      fs.rmSync(dotRoot, { recursive: true, force: true });
    }
  }

  // 3) Config Studio: clearing default_repo passes --default-repo "", and Shepherd re-hydrates despite hydratedDigest match
  const envCfg = resetHerdrTestEnv();
  const cfgState = makeBaseState({
    config: {
      ...tomlMod.defaultConfig(),
      default_repo: "/srv/old-repo",
      shepherd: {
        harness: "pi",
        model: "inception/mercury-3",
        thinking: "",
        machine: "",
        bypass_permissions: false,
        custom_prompt: "initial prompt",
      },
    },
  });
  const cfgView = createView("panel", {}, cfgState);
  cfgView.client.config = cfgState.config;
  const savedArgs = [];
  cfgView.client.saveConfigSettings = async (args) => {
    savedArgs.push(args);
    return { ok: true, data: { saved: "~/.config/herdr-team/config.toml", hub_synced: true } };
  };
  renderWithGuard(envCfg, () => configMod.renderConfig(cfgView, envCfg.createCx(), envCfg.theme, cfgState));
  await envCfg.flushSpawns();
  assert.equal(cfgView.cfg.defaultRepo, "/srv/old-repo");

  // Clear defaultRepo -> Save passes ["--default-repo", ""]
  cfgView.cfg.defaultRepoInput.set_value("");
  cfgView.cfg.defaultRepoInput._emit("change", {}, envCfg.createCx());
  const cfgTree = renderWithGuard(envCfg, () =>
    configMod.renderConfig(cfgView, envCfg.createCx(), envCfg.theme, cfgState),
  );
  findById(cfgTree, "config-btn-save")._handlers.click({}, envCfg.createCx());
  await envCfg.flushSpawns();
  assert.equal(savedArgs.length, 1);
  const defRepoIdx = savedArgs[0].indexOf("--default-repo");
  assert.ok(defRepoIdx >= 0, "expected --default-repo even when cleared");
  assert.equal(savedArgs[0][defRepoIdx + 1], "");

  // Simulate shepherdDirty blocking Shepherd hydration while main hydration updates hydratedDigest
  const configIndexMod = await import("../herdr/mods/team/views/config/index.js");
  const updatedShepState = makeBaseState({
    config: {
      ...cfgState.config,
      shepherd: {
        ...cfgState.config.shepherd,
        custom_prompt: "server updated prompt",
      },
    },
  });
  cfgView.cfg.shepherdDirty = true;
  cfgView.cfg.dirty = false;
  renderWithGuard(envCfg, () => configMod.renderConfig(cfgView, envCfg.createCx(), envCfg.theme, updatedShepState));
  await envCfg.flushSpawns();
  assert.equal(cfgView.cfg.hydratedDigest, configIndexMod.buildConfigDigest(updatedShepState));
  assert.equal(cfgView.cfg.shepherdPromptVal, "initial prompt");

  // Now clear shepherdDirty: even though hydratedDigest === digest, Shepherd must re-hydrate
  cfgView.cfg.shepherdDirty = false;
  renderWithGuard(envCfg, () => configMod.renderConfig(cfgView, envCfg.createCx(), envCfg.theme, updatedShepState));
  await envCfg.flushSpawns();
  assert.equal(cfgView.cfg.shepherdPromptVal, "server updated prompt");
  assert.equal(cfgView.cfg.shepherdPromptInput.value(), "server updated prompt");

  // 4) client_actions deleteAgentProfile / deleteTeamPreset reject empty/invalid slugs
  resetHerdrTestEnv();
  const guardClient = new clientMod.TeamClient();
  guardClient.configLoaded = true;
  let httpCalls = 0;
  guardClient.fetchJson = async () => {
    httpCalls += 1;
    return {};
  };
  await assert.rejects(() => guardClient.deleteAgentProfile(""), /Invalid agent slug/);
  await assert.rejects(() => guardClient.deleteAgentProfile("   "), /Invalid agent slug/);
  await assert.rejects(() => guardClient.deleteAgentProfile("../bad"), /Invalid agent slug/);
  await assert.rejects(() => guardClient.deleteTeamPreset(""), /Invalid team slug/);
  await assert.rejects(() => guardClient.deleteTeamPreset("   "), /Invalid team slug/);
  await assert.rejects(() => guardClient.deleteTeamPreset("../bad"), /Invalid team slug/);
  assert.equal(httpCalls, 0, "invalid delete slugs must not issue HTTP requests");

  // 5) refreshAll catches loadConfig failure/timeout inside try/catch and records offlineReason
  guardClient.loadConfig = async () => {
    throw new Error("config read failed");
  };
  const refreshErrRes = await guardClient.refreshAll(true);
  assert.equal(refreshErrRes.error, "config read failed");
  assert.equal(guardClient.state.hasSynced, true);
  assert.equal(guardClient.state.bdOnline, false);
  assert.equal(guardClient.state.hubOnline, false);
  assert.match(guardClient.state.offlineReason, /config read failed/);
});
