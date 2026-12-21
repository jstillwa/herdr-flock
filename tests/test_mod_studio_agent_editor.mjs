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

test("9. getLaunchPreflightChecks enforces blockers, OS mismatch, missing folder, and temp concurrency cap", () => {
  const baseState = makeBaseState({
    runs: [
      { id: "r1", bead_id: "b-busy", agent: "coder", machine: "dev-box-01", status: "running", is_temp: true },
    ],
    hubSettings: { max_concurrent_runs: 2, active_runs: 2, active_temp_runs: 2 },
  });

  // Blank repo blocker
  const blankRes = panelsMod.getLaunchPreflightChecks(baseState, { machine: "dev-box-01", repo: "   " });
  assert.ok(blankRes.blockers.some((b) => /Workspace \/ Repo path is required/i.test(b)));

  // Duplicate active bead blocker
  const dupRes = panelsMod.getLaunchPreflightChecks(baseState, {
    machine: "dev-box-01",
    repo: "/home/user/work/repo",
    beadId: "b-busy",
  });
  assert.ok(dupRes.blockers.some((b) => /already has an active run/i.test(b)));

  // Remote ~ blocker
  const tildeRes = panelsMod.getLaunchPreflightChecks(baseState, {
    machine: "dev-box-01",
    repo: "~/work/repo",
  });
  assert.ok(tildeRes.blockers.some((b) => /instead of '~'/i.test(b)));

  // macOS/Linux OS-mismatch warning WITHOUT false "folder will be created"
  const osMismatch = panelsMod.getLaunchPreflightChecks(baseState, {
    machine: "dev-box-01",
    repo: "/Users/user/work/herdr-app",
    repoProbeKey: "dev-box-01|/Users/user/work/herdr-app",
    repoProbeStatus: "missing",
  });
  assert.ok(osMismatch.warnings.some((w) => /macOS path/i.test(w)));
  assert.ok(!osMismatch.warnings.some((w) => /folder will be created/i.test(w)));

  const linuxOnLocal = panelsMod.getLaunchPreflightChecks(baseState, {
    machine: "local",
    repo: "/home/user/work/herdr-workspace",
    repoProbeKey: "local|/home/user/work/herdr-workspace",
    repoProbeStatus: "missing",
  });
  assert.ok(linuxOnLocal.warnings.some((w) => /Linux path/i.test(w)));
  assert.ok(!linuxOnLocal.warnings.some((w) => /folder will be created/i.test(w)));

  // Missing valid folder -> "folder will be created on launch"
  const missingFolder = panelsMod.getLaunchPreflightChecks(baseState, {
    machine: "dev-box-01",
    repo: "/home/user/work/new-folder",
    repoProbeKey: "dev-box-01|/home/user/work/new-folder",
    repoProbeStatus: "missing",
  });
  assert.ok(missingFolder.warnings.some((w) => /folder will be created on launch/i.test(w)));

  // Persistent team / lead skips temp concurrency-cap warning; fanout & temp spawn enforce it
  const preset = {
    slug: "core",
    name: "Core",
    default_machine: "dev-box-01",
    members: [{ agent: "planner", count: 1, auto_spawn: true }],
  };
  const profilesBySlug = { planner: { slug: "planner", harness: "claude" }, coder: { slug: "coder", harness: "claude" } };

  const teamRes = panelsMod.getLaunchPreflightChecks(baseState, {
    machine: "dev-box-01",
    repo: "/home/user/work/repo",
    mode: "team",
    preset,
    profilesBySlug,
  });
  assert.ok(!teamRes.warnings.some((w) => /temp slot/i.test(w)));

  const leadRes = panelsMod.getLaunchPreflightChecks(baseState, {
    machine: "dev-box-01",
    repo: "/home/user/work/repo",
    mode: "lead",
    preset: null,
    agentSlug: "planner",
    profilesBySlug,
  });
  assert.ok(!leadRes.warnings.some((w) => /temp slot/i.test(w)));

  const fanoutRes = panelsMod.getLaunchPreflightChecks(baseState, {
    machine: "dev-box-01",
    repo: "/home/user/work/repo",
    mode: "fanout",
    preset,
    profilesBySlug,
  });
  assert.ok(fanoutRes.warnings.some((w) => /temp slot/i.test(w)));

  const tempSpawnRes = panelsMod.getLaunchPreflightChecks(baseState, {
    machine: "dev-box-01",
    repo: "/home/user/work/repo",
    mode: "worker",
    preset: null,
    agentSlug: "coder",
    profilesBySlug,
  });
  assert.ok(tempSpawnRes.warnings.some((w) => /temp slot/i.test(w)));
});

test("10. agent_editor builders, hub convertAgentProfile, async switchAgentEditorMode, 400 error guard, and independent dirty flags", async () => {
  const env = resetHerdrTestEnv();
  const view = createView("room-drawer");
  const ed = view.agentEd;

  agentEdMod.loadAgentIntoEditor(
    view,
    {
      slug: "agy-agent",
      display_name: "true",
      harness: "agy",
      model: "4",
      role: "~",
      groups: ["read", ["edit", { fileRegex: "\\.md$" }]],
      extra_args: [],
      markdown: '---\nslug: agy-agent\nname: "true"\nharness: agy\nmodel: "4"\nrole: "~"\n---\n',
    },
    false,
  );
  // Simulate stale empty groupOptsByName entry on non-edit group
  ed.groupOptsByName.read = {};
  const builtGroups = agentEdMod.buildGroupsFromEditor(ed);
  assert.deepEqual(builtGroups, ["read", ["edit", { fileRegex: "\\.md$" }]]);

  const built = agentEdMod.buildProfileDataFromEditor(ed);
  assert.equal(built.slug, "agy-agent");
  assert.equal(built.harness, "agy");
  assert.equal(built.model, "4");
  assert.equal(built.role, "~");
  assert.equal(built.display_name, "true");

  // Brand-new blank agent leaves rawMarkdownVal empty initially and populates via convertAgentProfile on switch to raw
  agentEdMod.loadAgentIntoEditor(view, { slug: "fresh-agy", harness: "agy", model: "gemini", role: "Worker" }, true);
  assert.equal(ed.rawMarkdownVal, "");

  // Test real client.convertAgentProfile against mocked fetch(POST /agents/convert)
  const prevFetch = globalThis.fetch;
  const fetchCalls = [];
  let nextFetchStatus = 200;
  let nextFetchPayload = {
    markdown: "---\nslug: fresh-agy\nharness: agy\nmodel: gemini\nrole: Worker\n---\n",
    profile: { slug: "fresh-agy", display_name: "fresh-agy", harness: "agy", model: "gemini", role: "Worker" },
  };
  globalThis.fetch = async (url, init) => {
    fetchCalls.push({ url, init });
    return {
      ok: nextFetchStatus >= 200 && nextFetchStatus < 300,
      status: nextFetchStatus,
      headers: { get: () => null },
      text: async () => JSON.stringify(nextFetchPayload),
    };
  };
  try {
    // form -> raw calls convertAgentProfile({ mode: "to_markdown", data })
    agentEdMod.switchAgentEditorMode(view, env.createCx(), ed, "raw");
    await env.flushSpawns();
    assert.equal(ed.mode, "raw");
    assert.equal(fetchCalls.length, 1);
    assert.ok(fetchCalls[0].url.endsWith("/agents/convert"));
    assert.equal(fetchCalls[0].init.method, "POST");
    const sentToMd = JSON.parse(fetchCalls[0].init.body);
    assert.equal(sentToMd.mode, "to_markdown");
    assert.equal(sentToMd.data.slug, "fresh-agy");
    assert.equal(ed.rawEditor.value(), nextFetchPayload.markdown);

    // Dirty raw -> form with hub 400 keeps user in raw mode and sets ed.error
    ed.rawEditor.set_value("---\nslug: fresh-agy\nmax_hops: true\n---\n");
    ed.rawEditor._emit("change", {}, env.createCx());
    assert.equal(ed.rawDirty, true);
    nextFetchStatus = 400;
    nextFetchPayload = { detail: "max_hops must be an integer >= 0" };
    agentEdMod.switchAgentEditorMode(view, env.createCx(), ed, "form");
    await env.flushSpawns();
    assert.equal(ed.mode, "raw");
    assert.match(ed.error, /max_hops/);

    // Valid dirty raw -> form calls from_markdown and updates form inputs
    nextFetchStatus = 200;
    nextFetchPayload = {
      markdown: "---\nslug: fresh-agy\nharness: pi\nmodel: sonnet\nrole: Reviewer\n---\n",
      profile: { slug: "fresh-agy", display_name: "Fresh Agy", harness: "pi", model: "sonnet", role: "Reviewer" },
    };
    agentEdMod.switchAgentEditorMode(view, env.createCx(), ed, "form");
    await env.flushSpawns();
    assert.equal(ed.mode, "form");
    assert.equal(ed.error, "");
    assert.equal(ed.harness, "pi");
    assert.equal(ed.roleVal, "Reviewer");
  } finally {
    globalThis.fetch = prevFetch;
  }

  // Concurrent switch guard: stale conversion response never overwrites a newer mode switch or profile load
  agentEdMod.loadAgentIntoEditor(
    view,
    { slug: "saved-agy", harness: "agy", model: "gemini", role: "Worker", markdown: "---\nslug: saved-agy\n---\n" },
    false,
  );
  let resolveSlow;
  view.client.convertAgentProfile = () =>
    new Promise((resolve) => {
      resolveSlow = resolve;
    });
  ed.formDirty = true;
  agentEdMod.switchAgentEditorMode(view, env.createCx(), ed, "raw");
  assert.equal(ed.converting, true);
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(typeof resolveSlow, "function");
  agentEdMod.switchAgentEditorMode(view, env.createCx(), ed, "memory");
  assert.equal(ed.mode, "memory");
  assert.equal(ed.converting, false);
  resolveSlow({ markdown: "---\nslug: stale\n---\n", profile: { slug: "stale" } });
  await env.flushSpawns();
  assert.equal(ed.mode, "memory");

  // Profile reload also invalidates an in-flight conversion
  resolveSlow = null;
  ed.mode = "form";
  ed.formDirty = true;
  agentEdMod.switchAgentEditorMode(view, env.createCx(), ed, "raw");
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(typeof resolveSlow, "function");
  agentEdMod.loadAgentIntoEditor(
    view,
    { slug: "other-agent", harness: "claude", model: "sonnet", role: "Worker", markdown: "---\nslug: other-agent\n---\n" },
    false,
  );
  resolveSlow({ markdown: "---\nslug: stale\n---\n", profile: { slug: "stale" } });
  await env.flushSpawns();
  assert.equal(ed.slug, "other-agent");
  assert.equal(ed.mode, "form");

  // Independent formDirty and memoryDirty tracking
  const cx = env.createCx();
  assert.equal(ed.formDirty, false);
  assert.equal(ed.memoryDirty, false);

  ed.memoryEditor.set_value("Updated memory text");
  ed.memoryEditor._emit("change", {}, cx);
  assert.equal(ed.memoryDirty, true);
  assert.equal(ed.formDirty, false);
});

test("25. THINKING / EFFORT pills work across harnesses, serialize/parse round-trip, send thinking on save, display in studio/cards, and execute zero render set_value()", async () => {
  const profiles = [
    {
      slug: "alpha-lead",
      display_name: "Alpha Lead",
      harness: "claude",
      model: "claude-opus-5-5",
      thinking: "",
      role: "Lead",
      markdown: "---\nslug: alpha-lead\nname: Alpha Lead\nharness: claude\nmodel: claude-opus-5-5\nrole: Lead\n---\n\nLead carefully.\n",
    },
  ];

  const env = resetHerdrTestEnv({
    terminals: [
      { address: "dev-box-01/t10", state: "live", status: "idle", labels: { "team.agent": "alpha-lead" } },
    ],
    focused: { agent: "dev-box-01/t10" },
  });
  env.sharedMap.set("team.studioTab", "agents");

  const state = makeBaseState({ agentProfiles: profiles });
  const panelView = createView("panel", {}, state);
  const saveCalls = [];
  panelView.client.saveAgentProfile = async (slug, payload) => {
    saveCalls.push({ slug, payload });
    return {
      ...profiles[0],
      ...(payload.data || {}),
      slug,
    };
  };

  // Initial render loads alpha-lead asynchronously with zero synchronous set_value()
  renderWithGuard(env, () => studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state));
  await env.flushSpawns();
  assert.equal(panelView.agentEd.slug, "alpha-lead");
  assert.equal(panelView.agentEd.thinking, "");

  // Verify claude THINKING / EFFORT dropdown items (default, low, medium, high, xhigh, max; no off/minimal)
  const treeClaude = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(treeClaude, "studio-ed-thinking"), "missing studio-ed-thinking dropdown");
  findById(treeClaude, "studio-ed-thinking")._handlers.click({}, env.createCx());
  const treeClaudeOpen = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  for (const lvl of ["default", "low", "medium", "high", "xhigh", "max"]) {
    assert.ok(findById(treeClaudeOpen, `studio-ed-thinking-item-${lvl}`), `claude missing thinking item ${lvl}`);
  }
  assert.equal(findById(treeClaudeOpen, "studio-ed-thinking-item-off"), null);
  assert.equal(findById(treeClaudeOpen, "studio-ed-thinking-item-minimal"), null);

  // Switch harness to pi -> off and minimal appear; codex -> no off/minimal/max; agy -> same as claude
  findById(treeClaudeOpen, "studio-ed-harness-pi")._handlers.click({}, env.createCx());
  const treePi = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  for (const lvl of ["default", "off", "minimal", "low", "medium", "high", "xhigh", "max"]) {
    assert.ok(findById(treePi, `studio-ed-thinking-item-${lvl}`), `pi missing thinking item ${lvl}`);
  }

  // Click 'off' on pi, then switch to codex -> unsupported 'off' resets cleanly to ""
  findById(treePi, "studio-ed-thinking-item-off")._handlers.click({}, env.createCx());
  assert.equal(panelView.agentEd.thinking, "off");
  const treePiOff = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  findById(treePiOff, "studio-ed-harness-codex")._handlers.click({}, env.createCx());
  assert.equal(panelView.agentEd.thinking, "");
  const treeCodex = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  findById(treeCodex, "studio-ed-thinking")._handlers.click({}, env.createCx());
  const treeCodexOpen = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  for (const lvl of ["default", "low", "medium", "high", "xhigh"]) {
    assert.ok(findById(treeCodexOpen, `studio-ed-thinking-item-${lvl}`), `codex missing thinking item ${lvl}`);
  }
  assert.equal(findById(treeCodexOpen, "studio-ed-thinking-item-max"), null);
  assert.equal(findById(treeCodexOpen, "studio-ed-thinking-item-off"), null);

  // Switch to agy, then back to claude and select 'high'
  findById(treeCodexOpen, "studio-ed-harness-agy")._handlers.click({}, env.createCx());
  const treeAgy = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(treeAgy, "studio-ed-thinking-item-max"));
  findById(treeAgy, "studio-ed-harness-claude")._handlers.click({}, env.createCx());
  const treeClaude2 = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );

  panelView.agentEd.formDirty = false;
  findById(treeClaude2, "studio-ed-thinking-item-high")._handlers.click({}, env.createCx());
  assert.equal(panelView.agentEd.thinking, "high");
  assert.equal(panelView.agentEd.formDirty, true);

  // Round-trip through buildProfileDataFromEditor & hub-backed switchAgentEditorMode
  const builtThinking = agentEdMod.buildProfileDataFromEditor(panelView.agentEd);
  assert.equal(builtThinking.thinking, "high");

  const convertCalls25 = [];
  panelView.client.convertAgentProfile = async ({ mode, data, markdown }) => {
    convertCalls25.push({ mode, data, markdown });
    if (mode === "to_markdown") {
      return {
        markdown: `---\nslug: ${data.slug}\nharness: ${data.harness}\nmodel: ${data.model}\nrole: ${data.role}\nthinking: ${data.thinking}\n---\n`,
        profile: data,
      };
    }
    if (String(markdown || "").includes("thinking: turbo")) {
      const err = new Error("Invalid thinking 'turbo'");
      err.status = 400;
      throw err;
    }
    return {
      markdown,
      profile: { slug: "alpha-lead", harness: "pi", model: "sonnet", role: "Lead", thinking: "xhigh" },
    };
  };

  agentEdMod.switchAgentEditorMode(panelView, env.createCx(), panelView.agentEd, "raw");
  await env.flushSpawns();
  assert.equal(panelView.agentEd.mode, "raw");
  assert.equal(convertCalls25[0].mode, "to_markdown");
  assert.equal(convertCalls25[0].data.thinking, "high");
  assert.ok(panelView.agentEd.rawEditor.value().includes("thinking: high"));

  // Hub 400 rejection keeps mode in raw and displays error inline
  panelView.agentEd.rawEditor.set_value("---\nslug: a\nharness: claude\nmodel: sonnet\nrole: W\nthinking: turbo\n---\n");
  panelView.agentEd.rawEditor._emit("change", {}, env.createCx());
  agentEdMod.switchAgentEditorMode(panelView, env.createCx(), panelView.agentEd, "form");
  await env.flushSpawns();
  assert.equal(panelView.agentEd.mode, "raw");
  assert.match(panelView.agentEd.error, /Invalid thinking/);

  // Valid dirty raw -> form restores thinking
  panelView.agentEd.rawEditor.set_value("---\nslug: alpha-lead\nharness: claude\nmodel: claude-opus-5-5\nrole: Lead\nthinking: high\n---\n");
  panelView.agentEd.rawEditor._emit("change", {}, env.createCx());
  panelView.client.convertAgentProfile = async ({ markdown }) => ({
    markdown,
    profile: { slug: "alpha-lead", display_name: "Alpha Lead", harness: "claude", model: "claude-opus-5-5", role: "Lead", thinking: "high" },
  });
  agentEdMod.switchAgentEditorMode(panelView, env.createCx(), panelView.agentEd, "form");
  await env.flushSpawns();
  assert.equal(panelView.agentEd.mode, "form");
  assert.equal(panelView.agentEd.thinking, "high");

  // Save sends thinking: "high"
  const treeBeforeSave = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  const saveBtn = findById(treeBeforeSave, "studio-ed-save");
  assert.ok(saveBtn?._handlers?.click, "expected studio-ed-save button");
  saveBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();

  assert.equal(saveCalls.length, 1);
  assert.equal(saveCalls[0].slug, "alpha-lead");
  assert.equal(saveCalls[0].payload.data.thinking, "high");

  // Left profile card in Agents Studio and helpers collectAgentCards / resolveFocusedContext display thinking concisely
  const treeAfterSave = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  const card = findById(treeAfterSave, "studio-agent-card-alpha-lead");
  assert.ok(collectText(card).join(" ").includes("claude / claude-opus-5-5 (high)"));

  const cards = helpersMod.collectAgentCards(state, [], env.terminals, env.focused);
  assert.equal(cards[0].thinking, "high");
  const focusedCtx = helpersMod.resolveFocusedContext(state, [], env.terminals, env.focused, "");
  assert.equal(focusedCtx.thinking, "high");

  // Room drawer also renders THINKING / EFFORT dropdown with zero synchronous set_value()
  env.sharedMap.set("team.drawerTab", "agent");
  const drawerView = createView("room-drawer", {}, state);
  renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
  await env.flushSpawns();
  const drawerTree = renderWithGuard(env, () =>
    roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(drawerTree, "drawer-ed-thinking"), "Room drawer missing THINKING / EFFORT dropdown");
  findById(drawerTree, "drawer-ed-thinking")._handlers.click({}, env.createCx());
  const drawerTreeOpen = renderWithGuard(env, () =>
    roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(drawerTreeOpen, "drawer-ed-thinking-item-high"), "Room drawer missing THINKING / EFFORT item high");
  assert.equal(drawerView.agentEd.thinking, "high");
});

test("26. Bypass permissions / sandbox checkbox toggles, updates harness hints, round-trips markdown, saves bypass_permissions: true, renders studio/overlay pills, and executes zero render set_value()", async () => {
  const profiles = [
    {
      slug: "alpha-lead",
      display_name: "Alpha Lead",
      harness: "claude",
      model: "claude-opus-5-5",
      thinking: "",
      role: "Lead",
      bypass_permissions: false,
      markdown: "---\nslug: alpha-lead\nname: Alpha Lead\nharness: claude\nmodel: claude-opus-5-5\nrole: Lead\n---\n\nLead carefully.\n",
    },
  ];
  const teams = [
    {
      slug: "alpha-team",
      name: "Alpha Team",
      launch_mode: "lead",
      lead: "alpha-lead",
      members: [{ agent: "alpha-lead", role: "Lead", count: 1, auto_spawn: true }],
    },
  ];

  const env = resetHerdrTestEnv({
    terminals: [
      { address: "dev-box-01/t10", state: "live", status: "idle", labels: { "team.agent": "alpha-lead" } },
    ],
    focused: { agent: "dev-box-01/t10" },
  });
  env.sharedMap.set("team.studioTab", "agents");

  const state = makeBaseState({ agentProfiles: profiles, teams });
  const panelView = createView("panel", {}, state);
  const saveCalls = [];
  panelView.client.saveAgentProfile = async (slug, payload) => {
    saveCalls.push({ slug, payload });
    return {
      ...profiles[0],
      ...(payload.data || {}),
      slug,
    };
  };

  // Load initial profile asynchronously
  renderWithGuard(env, () => studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state));
  await env.flushSpawns();
  assert.equal(panelView.agentEd.bypassPermissions, false);

  // Verify checkbox present & unchecked, and harness hint matches claude
  const tree1 = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  const checkbox1 = findById(tree1, "studio-ed-bypass-checkbox");
  assert.ok(checkbox1?._handlers?.click, "expected studio-ed-bypass-checkbox");
  assert.ok(collectText(checkbox1).includes("Bypass permissions / sandbox"));
  assert.deepEqual(
    collectText(findById(tree1, "studio-ed-bypass-hint")),
    ["Passes --dangerously-skip-permissions"],
  );
  assert.equal(findById(tree1, "studio-agent-card-alpha-lead-bypass"), null);

  // Check harness-specific subtitle hints across claude, codex, agy, pi
  findById(tree1, "studio-ed-harness-codex")._handlers.click({}, env.createCx());
  const treeCodex = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  assert.deepEqual(
    collectText(findById(treeCodex, "studio-ed-bypass-hint")),
    ["Passes --dangerously-bypass-approvals-and-sandbox"],
  );

  findById(treeCodex, "studio-ed-harness-agy")._handlers.click({}, env.createCx());
  const treeAgy = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  assert.deepEqual(
    collectText(findById(treeAgy, "studio-ed-bypass-hint")),
    ["Passes --dangerously-skip-permissions"],
  );

  findById(treeAgy, "studio-ed-harness-pi")._handlers.click({}, env.createCx());
  const treePi = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  assert.deepEqual(
    collectText(findById(treePi, "studio-ed-bypass-hint")),
    ["No-op for pi (runs unrestricted by default)"],
  );

  // Switch back to claude and toggle bypass checkbox on
  findById(treePi, "studio-ed-harness-claude")._handlers.click({}, env.createCx());
  const tree2 = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  panelView.agentEd.formDirty = false;
  findById(tree2, "studio-ed-bypass-checkbox")._handlers.click({}, env.createCx());
  assert.equal(panelView.agentEd.bypassPermissions, true);
  assert.equal(panelView.agentEd.formDirty, true);

  // Round-trip buildProfileDataFromEditor + hub-backed switchAgentEditorMode (including 400 error retention)
  const builtBypass = agentEdMod.buildProfileDataFromEditor(panelView.agentEd);
  assert.equal(builtBypass.bypass_permissions, true);

  panelView.client.convertAgentProfile = async ({ mode, data, markdown }) => {
    if (mode === "to_markdown") {
      return {
        markdown: `---\nslug: ${data.slug}\nharness: ${data.harness}\nmodel: ${data.model}\nrole: ${data.role}\nbypass_permissions: ${Boolean(data.bypass_permissions)}\n---\n`,
        profile: data,
      };
    }
    if (String(markdown || "").includes('bypass_permissions: "true"')) {
      const err = new Error("bypass_permissions must be a boolean");
      err.status = 400;
      throw err;
    }
    return {
      markdown,
      profile: { slug: "alpha-lead", display_name: "Alpha Lead", harness: "claude", model: "claude-opus-5-5", role: "Lead", bypass_permissions: true },
    };
  };

  agentEdMod.switchAgentEditorMode(panelView, env.createCx(), panelView.agentEd, "raw");
  await env.flushSpawns();
  assert.equal(panelView.agentEd.mode, "raw");
  assert.ok(panelView.agentEd.rawEditor.value().includes("bypass_permissions: true"));

  panelView.agentEd.rawEditor.set_value('---\nslug: b\nharness: claude\nmodel: sonnet\nrole: W\nbypass_permissions: "true"\n---\n');
  panelView.agentEd.rawEditor._emit("change", {}, env.createCx());
  agentEdMod.switchAgentEditorMode(panelView, env.createCx(), panelView.agentEd, "form");
  await env.flushSpawns();
  assert.equal(panelView.agentEd.mode, "raw");
  assert.match(panelView.agentEd.error, /must be a boolean/);

  panelView.agentEd.rawEditor.set_value("---\nslug: alpha-lead\nharness: claude\nmodel: claude-opus-5-5\nrole: Lead\nbypass_permissions: true\n---\n");
  panelView.agentEd.rawEditor._emit("change", {}, env.createCx());
  agentEdMod.switchAgentEditorMode(panelView, env.createCx(), panelView.agentEd, "form");
  await env.flushSpawns();
  assert.equal(panelView.agentEd.mode, "form");
  assert.equal(panelView.agentEd.bypassPermissions, true);

  // Save sends bypass_permissions: true and updates left card with amber 'bypass' pill
  const treeBeforeSave = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  findById(treeBeforeSave, "studio-ed-save")._handlers.click({}, env.createCx());
  await env.flushSpawns();

  assert.equal(saveCalls.length, 1);
  assert.equal(saveCalls[0].slug, "alpha-lead");
  assert.equal(saveCalls[0].payload.data.bypass_permissions, true);

  const treeAfterSave = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  const bypassPill = findById(treeAfterSave, "studio-agent-card-alpha-lead-bypass");
  assert.ok(bypassPill, "expected bypass pill on Agents Studio card");
  assert.deepEqual(collectText(bypassPill), ["bypass"]);

  // Spawn Agent & Load Team overlays render bypass pill and launch-time override checkboxes (default off -> toggles on)
  env.props = { role: "overlay", overlayKind: "spawn-agent", overlay: "ov-spawn", repo: "/tmp/test-repo" };
  const spawnOv = createView("overlay", env.props, state);
  assert.equal(spawnOv.overlayState.bypassPermissions, false);
  const spawnCliCalls = [];
  spawnOv.client.runTeamCli = async (args) => {
    spawnCliCalls.push(args);
    return { ok: true, data: { terminal: "dev-box-01/t77" } };
  };
  const spawnTree = renderWithGuard(env, () => panelsMod.renderOverlay(spawnOv, env.createCx(), env.theme, state));
  const spawnPill = findById(spawnTree, "ov-spawn-agent-alpha-lead-bypass");
  assert.ok(spawnPill, "expected bypass pill in Spawn Agent overlay");
  assert.deepEqual(collectText(spawnPill), ["bypass"]);

  const spawnBypassCb = findById(spawnTree, "ov-spawn-bypass-checkbox");
  assert.ok(spawnBypassCb?._handlers?.click, "expected ov-spawn-bypass-checkbox");
  assert.deepEqual(
    collectText(findById(spawnTree, "ov-spawn-bypass-hint")),
    ["Off by default -- follows this agent's saved config"],
  );

  // Spawn with checkbox OFF -> omits --bypass-permissions
  findById(spawnTree, "ov-spawn-submit")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(spawnCliCalls.length, 1);
  assert.ok(!spawnCliCalls[0].includes("--bypass-permissions"));

  // Toggle spawn override checkbox ON -> passes --bypass-permissions
  spawnBypassCb._handlers.click({}, env.createCx());
  assert.equal(spawnOv.overlayState.bypassPermissions, true);
  const spawnTreeOn = renderWithGuard(env, () => panelsMod.renderOverlay(spawnOv, env.createCx(), env.theme, state));
  assert.deepEqual(
    collectText(findById(spawnTreeOn, "ov-spawn-bypass-hint")),
    ["Override active -- launches this agent with bypass enabled"],
  );
  findById(spawnTreeOn, "ov-spawn-submit")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(spawnCliCalls.length, 2);
  assert.ok(spawnCliCalls[1].includes("--bypass-permissions"));
  delete spawnOv.client.runTeamCli;

  // Load Team overlay: default OFF omits --bypass-permissions, toggled ON appends --bypass-permissions
  env.props = { role: "overlay", overlayKind: "load-team", overlay: "ov-team", repo: "/tmp/test-repo" };
  const teamOv = createView("overlay", env.props, state);
  assert.equal(teamOv.overlayState.bypassPermissions, false);
  const teamCliCalls = [];
  teamOv.client.runTeamCli = async (args) => {
    teamCliCalls.push(args);
    return { ok: true, data: { lead_terminal: "dev-box-01/t88" } };
  };
  const teamTree = renderWithGuard(env, () => panelsMod.renderOverlay(teamOv, env.createCx(), env.theme, state));
  const teamPill = findById(teamTree, "ov-team-member-0-bypass");
  assert.ok(teamPill, "expected bypass pill in Load Team overlay");
  assert.deepEqual(collectText(teamPill), ["bypass"]);

  const teamBypassCb = findById(teamTree, "ov-team-bypass-checkbox");
  assert.ok(teamBypassCb?._handlers?.click, "expected ov-team-bypass-checkbox");
  assert.ok(collectText(teamBypassCb).includes("Bypass permissions / sandbox (override all team members)"));
  assert.deepEqual(
    collectText(findById(teamTree, "ov-team-bypass-hint")),
    ["Off by default -- follows each agent's saved config"],
  );

  // Launch with checkbox OFF -> omits --bypass-permissions
  findById(teamTree, "ov-team-launch")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(teamCliCalls.length, 1);
  assert.equal(teamCliCalls[0][0], "teams");
  assert.equal(teamCliCalls[0][1], "launch");
  assert.ok(!teamCliCalls[0].includes("--bypass-permissions"));

  // Toggle Load Team bypass checkbox ON -> subtitle updates & Launch passes --bypass-permissions
  teamBypassCb._handlers.click({}, env.createCx());
  assert.equal(teamOv.overlayState.bypassPermissions, true);
  const teamTreeOn = renderWithGuard(env, () => panelsMod.renderOverlay(teamOv, env.createCx(), env.theme, state));
  assert.deepEqual(
    collectText(findById(teamTreeOn, "ov-team-bypass-hint")),
    ["Override active -- launches all spawned team members with bypass enabled"],
  );
  findById(teamTreeOn, "ov-team-launch")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(teamCliCalls.length, 2);
  assert.ok(teamCliCalls[1].includes("--bypass-permissions"));
  delete teamOv.client.runTeamCli;

  // Room drawer also renders bypass checkbox with zero synchronous set_value()
  env.sharedMap.set("team.drawerTab", "agent");
  const drawerView = createView("room-drawer", {}, state);
  renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
  await env.flushSpawns();
  const drawerTree = renderWithGuard(env, () =>
    roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(drawerTree, "drawer-ed-bypass-checkbox"), "Room drawer missing bypass checkbox");
  assert.equal(drawerView.agentEd.bypassPermissions, true);
});

test("34. Agent Folders round-trip markdown/save, group into collapsible tree, filter via Popover dropdown, and pick folder with zero render set_value()", async () => {
  const profiles = [
    {
      slug: "api-dev",
      display_name: "API Dev",
      folder: "Engineering",
      harness: "claude",
      model: "sonnet",
      role: "Backend",
      markdown: "---\nslug: api-dev\nname: API Dev\nharness: claude\nmodel: sonnet\nrole: Backend\nfolder: Engineering\n---\n",
    },
    {
      slug: "qa-bot",
      display_name: "QA Bot",
      folder: "QA",
      harness: "codex",
      model: "gpt-5.3-codex",
      role: "QA",
      markdown: "---\nslug: qa-bot\nname: QA Bot\nharness: codex\nmodel: gpt-5.3-codex\nrole: QA\nfolder: QA\n---\n",
    },
    {
      slug: "solo",
      display_name: "Solo",
      folder: "",
      harness: "pi",
      model: "sonnet",
      role: "Worker",
      markdown: "---\nslug: solo\nname: Solo\nharness: pi\nmodel: sonnet\nrole: Worker\n---\n",
    },
  ];

  // 34a. dropdown helpers: collectAgentFolders & groupProfilesByFolder
  assert.deepEqual(dropdownMod.collectAgentFolders(profiles), ["Engineering", "QA"]);
  const grouped = dropdownMod.groupProfilesByFolder(profiles);
  assert.deepEqual(
    grouped.map((g) => ({ label: g.label, slugs: g.items.map((x) => x.slug) })),
    [
      { label: "Engineering", slugs: ["api-dev"] },
      { label: "QA", slugs: ["qa-bot"] },
      { label: "Ungrouped", slugs: ["solo"] },
    ],
  );
  // Zero folders -> single section with empty label (no noisy header)
  const noFolders = dropdownMod.groupProfilesByFolder([{ slug: "a" }, { slug: "b" }]);
  assert.deepEqual(noFolders.map((g) => g.label), [""]);

  // 34b. Validate folder in validateAgentFolder, buildProfileDataFromEditor, and hub-backed mode switch
  const env = resetHerdrTestEnv({
    machines: [{ name: "dev-box-01", layout: "ready" }],
  });
  env.sharedMap.set("team.studioTab", "agents");
  const state = makeBaseState({ agentProfiles: profiles });
  const panelView = createView("panel", {}, state);

  const saveCalls = [];
  panelView.client.saveAgentProfile = async (slug, payload) => {
    saveCalls.push({ slug, payload });
    return {
      ...profiles.find((p) => p.slug === slug),
      ...(payload.data || {}),
      slug,
    };
  };
  panelView.client.convertAgentProfile = async ({ mode, data, markdown }) => {
    if (mode === "to_markdown") {
      const folderLine = data.folder ? `folder: ${data.folder}\n` : "";
      return {
        markdown: `---\nslug: ${data.slug}\nharness: ${data.harness}\nmodel: ${data.model}\nrole: ${data.role}\n${folderLine}---\n`,
        profile: data,
      };
    }
    return {
      markdown,
      profile: { slug: "api-dev", display_name: "API Dev", harness: "claude", model: "sonnet", role: "Worker", folder: "Engineering" },
    };
  };

  renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  await env.flushSpawns();
  assert.equal(panelView.agentEd.slug, "api-dev");
  assert.equal(panelView.agentEd.folderVal, "Engineering");
  assert.equal(panelView.agentEd.folderInput.value(), "Engineering");

  assert.equal(agentEdMod.buildProfileDataFromEditor(panelView.agentEd).folder, "Engineering");
  panelView.agentEd.formDirty = true;
  agentEdMod.switchAgentEditorMode(panelView, env.createCx(), panelView.agentEd, "raw");
  await env.flushSpawns();
  assert.equal(panelView.agentEd.mode, "raw");
  assert.ok(panelView.agentEd.rawEditor.value().includes("folder: Engineering"));

  agentEdMod.switchAgentEditorMode(panelView, env.createCx(), panelView.agentEd, "form");
  await env.flushSpawns();
  assert.equal(panelView.agentEd.mode, "form");
  assert.equal(panelView.agentEd.folderVal, "Engineering");

  // Empty folder produces empty string
  panelView.agentEd.folderVal = "";
  panelView.agentEd.folderInput.set_value("");
  assert.equal(agentEdMod.buildProfileDataFromEditor(panelView.agentEd).folder, "");

  // Reject invalid folder values in validateAgentFolder
  for (const bad of ["../escape", "/leading", "trailing/", "x".repeat(49)]) {
    const res = agentEdMod.validateAgentFolder(bad);
    assert.equal(res.ok, false, `expected invalid folder rejection for ${bad}`);
  }
  assert.deepEqual(agentEdMod.validateAgentFolder("  Engineering/API  "), { ok: true, value: "Engineering/API" });

  // Restore Engineering for UI checks
  panelView.agentEd.folderVal = "Engineering";
  panelView.agentEd.folderInput.set_value("Engineering");
  panelView.agentEd.formDirty = false;

  // 34c. Collapsible folder headers (Engineering, QA, Ungrouped)
  const tree1 = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(tree1, "studio-folder-hdr-engineering"));
  assert.ok(findById(tree1, "studio-folder-hdr-qa"));
  assert.ok(findById(tree1, "studio-folder-hdr-ungrouped"));
  assert.ok(findById(tree1, "studio-agent-card-api-dev"));
  assert.ok(findById(tree1, "studio-agent-card-qa-bot"));
  assert.ok(findById(tree1, "studio-agent-card-solo"));

  // Collapse Engineering -> api-dev hidden, qa-bot still shown; expand -> api-dev returns
  findById(tree1, "studio-folder-hdr-engineering")._handlers.click({}, env.createCx());
  const treeCollapsed = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  assert.equal(findById(treeCollapsed, "studio-agent-card-api-dev"), null);
  assert.ok(findById(treeCollapsed, "studio-agent-card-qa-bot"));

  findById(treeCollapsed, "studio-folder-hdr-engineering")._handlers.click({}, env.createCx());
  const treeExpanded = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(treeExpanded, "studio-agent-card-api-dev"));

  // 34d. Filter by folder via studio-agent-folder-filter Popup dropdown
  const filterTrigger = findById(treeExpanded, "studio-agent-folder-filter");
  assert.ok(filterTrigger?._handlers?.click, "missing studio-agent-folder-filter");
  filterTrigger._handlers.click({}, env.createCx());
  const treeFilterOpen = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  const qaFilterItem = findById(treeFilterOpen, "studio-agent-folder-filter-item-qa");
  assert.ok(qaFilterItem?._handlers?.click, "missing QA filter item");
  qaFilterItem._handlers.click({}, env.createCx());
  assert.equal(panelView.studio.agentFilterFolder, "QA");
  assert.equal(panelView.studio.agentFolderFilterOpen, false);

  const treeFiltered = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(treeFiltered, "studio-agent-card-qa-bot"));
  assert.equal(findById(treeFiltered, "studio-agent-card-api-dev"), null);
  assert.equal(findById(treeFiltered, "studio-agent-card-solo"), null);

  // Clicking + New agent while filtered to QA pre-fills folder: "QA"
  findById(treeFiltered, "studio-btn-new-agent")._handlers.click({}, env.createCx());
  assert.equal(panelView.agentEd.isNew, true);
  assert.equal(panelView.agentEd.folderVal, "QA");
  assert.equal(panelView.agentEd.folderInput.value(), "QA");

  // Clicking folder-new '+' on Engineering pre-fills folder: "Engineering"
  findById(treeExpanded, "studio-folder-new-engineering")._handlers.click({}, env.createCx());
  assert.equal(panelView.agentEd.isNew, true);
  assert.equal(panelView.agentEd.folderVal, "Engineering");

  // 34e. Picking an existing folder via studio-ed-folder-pick sets folderVal & folderInput outside render()
  const treeEdOpen = (() => {
    findById(treeExpanded, "studio-ed-folder-pick")._handlers.click({}, env.createCx());
    return renderWithGuard(env, () =>
      studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
    );
  })();
  const pickQa = findById(treeEdOpen, "studio-ed-folder-pick-item-qa");
  assert.ok(pickQa?._handlers?.click, "missing studio-ed-folder-pick-item-qa");
  pickQa._handlers.click({}, env.createCx());
  assert.equal(panelView.agentEd.folderVal, "QA");
  assert.equal(panelView.agentEd.folderInput.value(), "QA");
  assert.equal(panelView.agentEd.folderMenuOpen, false);

  // Save sends folder in data payload
  panelView.agentEd.slugInput.set_value("qa-two");
  panelView.agentEd.slugInput._emit("change", {}, env.createCx());
  findById(treeEdOpen, "studio-ed-save")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(saveCalls.length, 1);
  assert.equal(saveCalls[0].slug, "qa-two");
  assert.equal(saveCalls[0].payload.data.folder, "QA");
});

test("35. extra_args uses quote-preserving codec and stays verbatim on unrelated edits (C-199)", async () => {
  const env = resetHerdrTestEnv();
  const { formatArgvText, parseArgvText } = await import("../herdr/mods/team/views/agent_editor/form.js");

  const tricky = ["--prompt", "hello world", "--path", "/my dir/a\"b", "--single", "it's ok", "--win", "C:\\tmp\\a", "--empty", ""];
  const formatted = formatArgvText(tricky);
  assert.deepEqual(parseArgvText(formatted), { ok: true, args: tricky });
  assert.equal(parseArgvText('--flag "unclosed').ok, false);
  assert.equal(parseArgvText("--flag trailing\\").ok, false);

  const view = createView("room-drawer");
  const ed = view.agentEd;
  agentEdMod.loadAgentIntoEditor(
    view,
    {
      slug: "quoted-agent",
      display_name: "Quoted",
      harness: "claude",
      model: "sonnet",
      role: "Worker",
      extra_args: ["--prompt", "hello world", "--path", "/my dir/a\"b"],
    },
    false,
  );
  assert.equal(ed.extraArgsDirty, false);
  ed.roleInput.set_value("Reviewer");
  ed.roleInput._emit("change", {}, env.createCx());
  assert.equal(ed.extraArgsDirty, false);
  const checkUnrelated = agentEdMod.validateEditorFormData(ed);
  assert.equal(checkUnrelated.ok, true);
  assert.deepEqual(checkUnrelated.data.extra_args, ["--prompt", "hello world", "--path", "/my dir/a\"b"]);

  ed.extraArgsInput.set_value('--msg "two words" --raw \'three words\'');
  ed.extraArgsInput._emit("change", {}, env.createCx());
  assert.equal(ed.extraArgsDirty, true);
  const checkEdited = agentEdMod.validateEditorFormData(ed);
  assert.equal(checkEdited.ok, true);
  assert.deepEqual(checkEdited.data.extra_args, ["--msg", "two words", "--raw", "three words"]);

  ed.extraArgsInput.set_value('--msg "unclosed');
  ed.extraArgsInput._emit("change", {}, env.createCx());
  assert.equal(agentEdMod.validateEditorFormData(ed).ok, false);
});
