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
  shellsMod,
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

test("54. Every clickable control across all views, drawers, dropdowns, and overlays carries a non-empty descriptive hover tooltip", async () => {
  const origFetch = globalThis.fetch;
  globalThis.fetch = async () => ({
    ok: false,
    status: 503,
    text: async () => "",
    json: async () => ({}),
  });
  try {
  const assertAllClickablesHaveTooltips = (root, label) => {
    const missing = [];
    const echoes = [];
    let visitedClickables = 0;
    const walk = (node, pathStr) => {
      if (!node || typeof node !== "object") return;
      if (typeof node._handlers?.click === "function") {
        visitedClickables += 1;
        const tipCalls = (node._calls || []).filter(([m]) => m === "tooltip");
        const lastTip = tipCalls.length > 0 ? tipCalls[tipCalls.length - 1][1]?.[0] : "";
        if (typeof lastTip !== "string" || !lastTip.trim()) {
          missing.push(`${pathStr} (id=${node._id || "none"}, tag=${node.tag})`);
        } else {
          const rawLabel = collectText(node).join(" ").replace(/\s+/g, " ").trim();
          const cleanTip = lastTip.toLowerCase().trim();
          const cleanLabel = rawLabel.toLowerCase().trim();
          const strippedLabel = cleanLabel
            .replace(/^(?:\u2713|\u25b8|\u25be|\u2610|\u2612|\[x\]|\[ \])\s*/i, "")
            .replace(/\s*(?:\u25b4|\u25be)$/i, "")
            .trim();
          if (cleanLabel && (cleanTip === cleanLabel || (strippedLabel && cleanTip === strippedLabel))) {
            echoes.push(`${pathStr} (id=${node._id || "none"}, label=${JSON.stringify(rawLabel)}, tooltip=${JSON.stringify(lastTip)})`);
          }
        }
      }
      const children = node._children || [];
      for (let i = 0; i < children.length; i += 1) {
        walk(children[i], `${pathStr}>${children[i]?._id || children[i]?.tag || i}`);
      }
    };
    walk(root, label);
    assert.ok(visitedClickables > 0, `Expected > 0 clickable controls in ${label}`);
    assert.deepEqual(missing, [], `Clickable nodes missing tooltip in ${label}: ${missing.join(", ")}`);
    assert.deepEqual(echoes, [], `Clickable nodes with label-echo tooltip in ${label}: ${echoes.join(", ")}`);
  };

  const env = resetHerdrTestEnv({
    machines: [{ name: "dev-02", layout: "ready" }],
    agents: [
      { address: "local/t1", status: "working", space_name: "Lead" },
      { address: "local/t2", status: "blocked", space_name: "Worker" },
      { address: "local/t3", status: "blocked", space_name: "Reviewer" },
      { address: "local/t4", status: "blocked", space_name: "Tester" },
      { address: "local/shep", status: "idle", space_name: "Shepherd" },
    ],
    terminals: [
      { address: "local/t1", name: "lead", state: "live", status: "working", cwd: "/Users/test/work/app", labels: { "team.agent": "planner", "team.bead": "b-1", "team.lead": "1", "team.project": "alpha" } },
      { address: "local/t2", name: "worker", state: "live", status: "blocked", cwd: "/Users/test/work/app", labels: { "team.agent": "coder", "team.bead": "b-2", "team.parent": "local/t1", "team.project": "alpha" } },
      { address: "local/t3", name: "opts", state: "live", status: { state: "blocked", kind: "question", msg: "Pick mode? (Fast | Thorough (Recommended))" }, cwd: "/Users/test/work/app", labels: { "team.agent": "coder", "team.project": "alpha" } },
      { address: "local/t4", name: "perm", state: "live", status: { state: "blocked", kind: "permission", msg: "Allow tool execution?" }, cwd: "/Users/test/work/app", labels: { "team.agent": "coder", "team.project": "alpha" } },
      { address: "local/shep", name: "shepherd", state: "live", status: "idle", cwd: "/Users/test/work/app", labels: { "team.shepherd": "1" } },
    ],
    focused: { address: "local/t1", terminal: "local/t1" },
  });

  const richState = makeBaseState({
    hubOnline: true,
    bdOnline: true,
    agentProfiles: [
      { slug: "planner", display_name: "Planner", role: "Lead", folder: "Core", harness: "claude", model: "opus", groups: ["read", "edit"], markdown: "---\nname: planner\n---\n" },
      { slug: "coder", display_name: "Coder", role: "Implementer", folder: "Core", harness: "claude", model: "sonnet", groups: ["read", "edit", "command"], markdown: "---\nname: coder\n---\n" },
    ],
    teams: [
      { slug: "core", name: "Core Team", launch_mode: "lead", project: "alpha", default_machine: "local", repo: "/Users/test/work/app", members: [{ agent: "planner", role: "Lead", count: 1, auto_spawn: true }, { agent: "coder", role: "Impl", count: 1 }] },
    ],
    beads: [
      { id: "b-1", title: "Epic task", status: "in_progress", priority: 1, assignee: "planner", labels: ["project:alpha"] },
      { id: "b-2", title: "Worker task", status: "blocked", priority: 0, assignee: "coder", labels: ["project:alpha", "needs-human"], parent: "b-1" },
      { id: "b-3", title: "Review task", status: "open", priority: 2, assignee: "coder", labels: ["project:alpha", "review"] },
      { id: "b-4", title: "Archived done", status: "closed", priority: 3, labels: ["project:alpha", "archived"] },
      { id: "b-5", title: "Ready done", status: "closed", priority: 2, labels: ["project:alpha"] },
    ],
    readyIds: new Set(["b-3"]),
    runs: [
      { id: "r-1", agent: "planner", bead_id: "b-1", machine: "local", terminal: "local/t1", status: "running", repo: "/Users/test/work/app", worktree: "/Users/test/.herdr/worktrees/r-1", worktree_kept: true, project: "alpha" },
      { id: "r-2", agent: "coder", bead_id: "b-2", machine: "local", terminal: "local/t2", status: "launch_stalled", repo: "/Users/test/work/app", branch: "bead/b-2", worktree: "/Users/test/.herdr/worktrees/r-2", worktree_kept: true, project: "alpha" },
    ],
    messages: [
      { id: "m-1", from_addr: "human", to_addr: "local/t1", kind: "request", mode: "send", status: "queued", bead_id: "b-1", body: "Queued note", created_at: new Date().toISOString() },
      { id: "m-2", from_addr: "local/t2", to_addr: "human", kind: "report", mode: "steer", status: "delivered", bead_id: "b-2", body: "Done check", created_at: new Date().toISOString() },
      { id: "m-fail", from_addr: "human", to_addr: "local/t2", kind: "request", mode: "send", status: "failed", last_error: "target terminal exited", project: "alpha", bead_id: "b-2", body: "Failed note", created_at: new Date().toISOString() },
    ],
    questions: [
      { id: "q-1", bead_id: "b-2", agent: "coder", question: "Pick one?", options: ["A", "B"], recommended: 0, multi: false, status: "open" },
    ],
    automations: [
      { id: "a-1", name: "Morning", enabled: true, schedule_kind: "daily", schedule_spec: "09:00", target_mode: "temp", agent: "coder", prompt: "Check", timezone: "UTC" },
    ],
    automationRuns: [
      { id: "ar-1", automation_id: "a-1", status: "ok", terminal: "local/t1", bead_id: "b-1", started_at: new Date().toISOString(), summary: "OK" },
    ],
    contextRules: [
      { id: "cr-1", name: "Style", enabled: true, scope_type: "project", scope_value: "alpha", priority: 50, body: "Run tests" },
    ],
    webhooks: [
      { id: "wh-1", slug: "gh", name: "GitHub", enabled: true, require_approval: true, target_mode: "persistent", agent: "planner", prompt_template: "{{payload}}", held_count: 1 },
    ],
    webhookEvents: [
      { id: "whe-1", webhook_id: "wh-1", webhook_slug: "gh", webhook_name: "GitHub", status: "held", event_type: "push", payload_preview: "{}" },
    ],
    memories: [{ key: "arch", content: "Use GPUI", updated_at: new Date().toISOString() }],
    notes: [{ id: "n-1", agent: "coder", kind: "note", title: "Note", body: "Body", bead_id: "b-1", created_at: new Date().toISOString() }],
    agentStates: [{ agent: "coder", scope: "alpha", handoff_md: "Handoff", memory_md: "Memory", updated_at: new Date().toISOString() }],
    config: {
      ...tomlMod.defaultConfig(),
      worktree_roots: { local: "~/.herdr/worktrees", "dev-02": "/home/dev/wt" },
    },
  });

  // 1. Sidebar (enabled + project dropdown open + offline banner)
  const sbView = createView("sidebar", {}, richState);
  sbView.sidebarProjectMenuOpen = true;
  assertAllClickablesHaveTooltips(
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, richState),
    "sidebar-online",
  );
  const offlineState = { ...richState, hubOnline: false, bdOnline: false, offlineReason: "offline" };
  assertAllClickablesHaveTooltips(
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, offlineState),
    "sidebar-offline",
  );

  // 2. Room (header, composer with queued + error, bead drawer, agent drawer, shepherd drawer)
  const rmHdrView = createView("room-header", {}, richState);
  const rmCompView = createView("room-composer", {}, richState);
  const rmDrawerView = createView("room-drawer", {}, richState);
  rmCompView.composerError = "Busy";
  rmCompView.sendMode = "send";
  rmCompView.composerText = "hello";
  assertAllClickablesHaveTooltips(roomMod.renderRoomHeader(rmHdrView, env.createCx(), env.theme, richState), "room-header");
  assertAllClickablesHaveTooltips(roomMod.renderRoomComposer(rmCompView, env.createCx(), env.theme, richState), "room-composer");
  assertAllClickablesHaveTooltips(roomMod.renderRoomDrawer(rmDrawerView, env.createCx(), env.theme, richState), "room-drawer-bead");
  env.sharedMap.set("team.drawerTab", "overview");
  assertAllClickablesHaveTooltips(roomMod.renderRoomDrawer(rmDrawerView, env.createCx(), env.theme, richState), "room-drawer-overview");
  env.sharedMap.set("team.drawerTab", "agent");
  rmDrawerView.linkProfileMenuOpen = true;
  roomMod.renderRoomDrawer(rmDrawerView, env.createCx(), env.theme, richState);
  await env.flushSpawns();
  const agentDrawerTree = roomMod.renderRoomDrawer(rmDrawerView, env.createCx(), env.theme, richState);
  assert.ok(findById(agentDrawerTree, "room-drawer-agent-pane"), "expected hydrated linked agent drawer pane");
  assertAllClickablesHaveTooltips(agentDrawerTree, "room-drawer-agent");
  // Unlinked terminal + creating pane
  env.focused = { address: "local/unlinked", terminal: "local/unlinked" };
  env.terminals.push({ address: "local/unlinked", name: "claude", state: "live", status: "idle" });
  const unlinkedTree = roomMod.renderRoomDrawer(rmDrawerView, env.createCx(), env.theme, richState);
  assertAllClickablesHaveTooltips(unlinkedTree, "room-drawer-unlinked");
  findById(unlinkedTree, "room-drawer-agent-create-btn")._handlers.click({}, env.createCx());
  const creatingTree = roomMod.renderRoomDrawer(rmDrawerView, env.createCx(), env.theme, richState);
  assert.ok(findById(creatingTree, "room-drawer-agent-creating-pane"), "expected creating agent drawer pane");
  assertAllClickablesHaveTooltips(creatingTree, "room-drawer-creating");
  // Shells room (list, header, links, offline & empty status pane)
  env.terminals.push({
    address: "local/sh-1",
    name: "zsh",
    state: "live",
    cwd: "/tmp/wt-b1",
    program: { key: "zsh", name: "zsh", shell: true, agent: false },
  });
  env.terminals.push({
    address: "dev-02/sh-2",
    name: "remote-sh",
    state: "live",
    cwd: "/srv/app",
    program: { key: "bash", name: "bash", shell: true, agent: false },
  });
  env.sharedMap.set("team.selectedShell", "dev-02/sh-2");
  env.sharedMap.set("team.shellLinksOpen", true);
  const shListView = createView("shells-list", {}, richState);
  shListView.shellsList.searchText = "sh";
  shListView.shellsList.groupMenuOpen = true;
  assertAllClickablesHaveTooltips(shellsMod.renderShellsList(shListView, env.createCx(), env.theme, richState), "shells-list");
  shListView.shellsList.groupMenuOpen = false;
  shListView.shellsList.newMenuOpen = true;
  assertAllClickablesHaveTooltips(shellsMod.renderShellsList(shListView, env.createCx(), env.theme, richState), "shells-list-new-popup");
  const shHdrView = createView("shells-header", {}, richState);
  assertAllClickablesHaveTooltips(shellsMod.renderShellsHeader(shHdrView, env.createCx(), env.theme, richState), "shells-header");
  const shLinksView = createView("shells-links", {}, richState);
  assertAllClickablesHaveTooltips(shellsMod.renderShellsLinks(shLinksView, env.createCx(), env.theme, richState), "shells-links");
  const shStatusView = createView("shells-status", {}, richState);
  env.machines = [{ name: "dev-02", layout: "unavailable" }];
  assertAllClickablesHaveTooltips(shellsMod.renderShellsStatus(shStatusView, env.createCx(), env.theme, richState), "shells-status-offline");
  env.machines = [{ name: "dev-02", layout: "ready" }];
  assertAllClickablesHaveTooltips(shellsMod.renderShellsHeader(shHdrView, env.createCx(), env.theme, richState), "shells-header-online");
  // Shepherd focused
  env.focused = { address: "local/shep", terminal: "local/shep" };
  assertAllClickablesHaveTooltips(roomMod.renderRoomHeader(rmHdrView, env.createCx(), env.theme, richState), "room-header-shepherd");
  assertAllClickablesHaveTooltips(roomMod.renderRoomComposer(rmCompView, env.createCx(), env.theme, richState), "room-composer-shepherd");
  assertAllClickablesHaveTooltips(roomMod.renderRoomDrawer(rmDrawerView, env.createCx(), env.theme, richState), "room-drawer-shepherd");
  env.focused = { address: "local/t1", terminal: "local/t1" };

  // 3. Overview (unarmed + armed Stop + flattened summary payload)
  const ovView = createView("panel", {}, richState);
  ovView.overview.loadedOnce = true;
  ovView.overview.projectMenuOpen = true;
  ovView.overview.itemsByAddr["local/t1"] = {
    address: "local/t1",
    task: "T",
    done: "D",
    now: "N",
    mode: "heuristic",
    cached: true,
    updated_at: new Date().toISOString(),
  };
  assertAllClickablesHaveTooltips(overviewMod.renderOverview(ovView, env.createCx(), env.theme, richState), "overview");
  ovView.overview.viewMode = "rows";
  assertAllClickablesHaveTooltips(overviewMod.renderOverview(ovView, env.createCx(), env.theme, richState), "overview-rows");
  ovView.overview.viewMode = "cards";
  ovView.overview.confirmStopAddr = "local/t1";
  assertAllClickablesHaveTooltips(overviewMod.renderOverview(ovView, env.createCx(), env.theme, richState), "overview-armed-stop");

  // 4. Board (Kanban + List + dropdowns open)
  const bdView = createView("panel", {}, richState);
  bdView.board.assigneeMenuOpen = true;
  bdView.board.projectMenuOpen = true;
  assertAllClickablesHaveTooltips(boardMod.renderBoard(bdView, env.createCx(), env.theme, richState), "board-kanban");
  bdView.board.viewMode = "list";
  assertAllClickablesHaveTooltips(boardMod.renderBoard(bdView, env.createCx(), env.theme, offlineState), "board-list");

  // 5. Inbox (structured + unstructured option/permission prompts + active project filter chip)
  const ibView = createView("panel", {}, richState);
  ibView.inbox.selectedQid = "q-1";
  ibView.inbox.targetMenuOpen = true;
  ibView.inbox.promptTargetAddr = "local/t2";
  ibView.inbox.promptDetailsByAddr["local/t2"] = {
    loading: false,
    data: {
      current_tab: 0,
      answered: [false],
      questions: [{ header: "H1", question: "Choose?", multiSelect: false, options: [{ label: "Opt 1", description: "Desc 1" }] }],
    },
  };
  env.sharedMap.set("team.project", "alpha");
  const ibTree = inboxMod.renderInbox(ibView, env.createCx(), env.theme, richState);
  assert.ok(findById(ibTree, "inbox-project-filter-chip"), "expected active project filter chip in Inbox");
  assert.ok(findById(ibTree, "inbox-prompt-local/t3-enter"), "expected unstructured options prompt Enter button");
  assert.ok(findById(ibTree, "inbox-prompt-local/t3-esc"), "expected unstructured options prompt Esc button");
  assert.ok(findById(ibTree, "inbox-prompt-local/t4-allow"), "expected unstructured permission prompt Allow button");
  assert.ok(findById(ibTree, "inbox-prompt-local/t4-deny"), "expected unstructured permission prompt Deny button");
  assertAllClickablesHaveTooltips(ibTree, "inbox");
  env.sharedMap.set("team.project", "all");

  // 6. Automations (Schedule + Runs, target.mode === "team" + open dropdowns, Rule + dropdown, Webhook + secret + Events, New menu)
  const auView = createView("panel", {}, richState);
  auView.auto.newMenuOpen = true;
  await env.flushSpawns();
  automationsMod.renderAutomations(auView, env.createCx(), env.theme, richState);
  await env.flushSpawns();
  auView.auto.target.agentMenuOpen = true;
  auView.auto.target.projectMenuOpen = true;
  assertAllClickablesHaveTooltips(automationsMod.renderAutomations(auView, env.createCx(), env.theme, richState), "automations-sched");
  auView.auto.target.mode = "team";
  auView.auto.target.teamMenuOpen = true;
  assertAllClickablesHaveTooltips(automationsMod.renderAutomations(auView, env.createCx(), env.theme, richState), "automations-sched-team-target");
  auView.auto.rightTab = "runs";
  assertAllClickablesHaveTooltips(automationsMod.renderAutomations(auView, env.createCx(), env.theme, richState), "automations-sched-runs");
  findById(automationsMod.renderAutomations(auView, env.createCx(), env.theme, richState), "auto-list-rule-cr-1")._handlers.click({}, env.createCx());
  auView.auto.ruleScopeMenuOpen = true;
  assertAllClickablesHaveTooltips(automationsMod.renderAutomations(auView, env.createCx(), env.theme, richState), "automations-rule");
  findById(automationsMod.renderAutomations(auView, env.createCx(), env.theme, richState), "auto-list-wh-wh-1")._handlers.click({}, env.createCx());
  auView.auto.revealedSecret = "whsec_test";
  auView.auto.revealedSecretForId = "wh-1";
  assertAllClickablesHaveTooltips(automationsMod.renderAutomations(auView, env.createCx(), env.theme, richState), "automations-webhook");
  auView.auto.rightTab = "events";
  assertAllClickablesHaveTooltips(automationsMod.renderAutomations(auView, env.createCx(), env.theme, richState), "automations-webhook-events");

  // 7. Memory (open dropdowns + armed delete + expand toggle)
  const memView = createView("panel", {}, richState);
  memView.memory.ownerMenuOpen = true;
  memView.memory.projectMenuOpen = true;
  memView.memory.confirmDeleteUid = "note-n-1";
  const longMemState = {
    ...richState,
    memories: [{ key: "arch", content: "Long ".repeat(80), updated_at: new Date().toISOString() }],
  };
  assertAllClickablesHaveTooltips(panelsMod.renderMemory(memView, env.createCx(), env.theme, longMemState), "memory");

  // 8. Agents Studio (Agents Form/Handoff/Memory/Raw + Teams + Roomodes)
  env.sharedMap.set("team.studioTab", "agents");
  const agView = createView("panel", {}, richState);
  agView.client.convertAgentProfile = async () => ({
    markdown: "---\nname: planner\n---\nBody\n",
    profile: richState.agentProfiles[0],
  });
  agView.studio.agentFolderFilterOpen = true;
  agView.agentEd.folderMenuOpen = true;
  studioMod.renderAgentsStudio(agView, env.createCx(), env.theme, richState);
  await env.flushSpawns();
  agView.agentEd.modelPicker.modelMenuOpen = true;
  agView.agentEd.modelPicker.thinkingMenuOpen = true;
  agView.agentEd.modelPicker.catalogByKey["local:claude"] = {
    models: [{ id: "claude-opus-4-6", label: "Claude Opus 4.6", group: "anthropic" }],
  };
  const studioAgentsTree = studioMod.renderAgentsStudio(agView, env.createCx(), env.theme, richState);
  assert.equal(findById(studioAgentsTree, "studio-ed-mode-handoff"), null, "agent editor must not render Handoff tab");
  assert.ok(findById(studioAgentsTree, "studio-ed-mode-memory"), "expected hydrated agent editor memory tab");
  assert.ok(findById(studioAgentsTree, "studio-ed-model-menu"), "expected open studio-ed-model popup");
  assert.ok(findById(studioAgentsTree, "studio-ed-thinking-menu"), "expected open studio-ed-thinking popup");
  assertAllClickablesHaveTooltips(studioAgentsTree, "studio-agents");

  findById(studioAgentsTree, "studio-ed-mode-memory")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assertAllClickablesHaveTooltips(studioMod.renderAgentsStudio(agView, env.createCx(), env.theme, richState), "studio-agents-memory");

  findById(studioAgentsTree, "studio-ed-mode-raw")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assertAllClickablesHaveTooltips(studioMod.renderAgentsStudio(agView, env.createCx(), env.theme, richState), "studio-agents-raw");

  agView.studio.roomodesMode = "import";
  assertAllClickablesHaveTooltips(studioMod.renderAgentsStudio(agView, env.createCx(), env.theme, richState), "studio-roomodes-import");
  agView.studio.roomodesMode = "export";
  assertAllClickablesHaveTooltips(studioMod.renderAgentsStudio(agView, env.createCx(), env.theme, richState), "studio-roomodes-export");
  agView.studio.roomodesMode = "";
  env.sharedMap.set("team.studioTab", "teams");
  agView.studio.teamLeadMenuOpen = true;
  agView.studio.teamAddMemberMenuOpen = true;
  studioMod.renderAgentsStudio(agView, env.createCx(), env.theme, richState);
  await env.flushSpawns();
  const studioTeamsTree = studioMod.renderAgentsStudio(agView, env.createCx(), env.theme, richState);
  assert.ok(findById(studioTeamsTree, "studio-team-mem-dec-0"), "expected hydrated team member row controls");
  assertAllClickablesHaveTooltips(studioTeamsTree, "studio-teams");

  // 9. Temps (unarmed + armed Force clean)
  const tpView = createView("panel", {}, richState);
  tpView.temps.openDiffRunId = "r-1";
  tpView.temps.skippedDirtyCount = 1;
  assertAllClickablesHaveTooltips(panelsMod.renderTemps(tpView, env.createCx(), env.theme, richState), "temps");
  tpView.temps.confirmForceClean = true;
  assertAllClickablesHaveTooltips(panelsMod.renderTemps(tpView, env.createCx(), env.theme, richState), "temps-armed-force-clean");

  // 10. Config (including open Shepherd model & thinking popups)
  const cfgView = createView("panel", {}, richState);
  cfgView.cfg.testResult = { ok: true, bd: { ok: true }, hub: { ok: true }, machines: { ok: true, items: ["dev-02"] } };
  cfgView.cfg.shepherdModelPicker.modelMenuOpen = true;
  cfgView.cfg.shepherdModelPicker.thinkingMenuOpen = true;
  cfgView.cfg.shepherdModelPicker.catalogByKey["local:pi"] = {
    models: [{ id: "inception/mercury-3", label: "inception/mercury-3", group: "inception" }],
  };
  const cfgCovTree = configMod.renderConfig(cfgView, env.createCx(), env.theme, richState);
  assert.ok(findById(cfgCovTree, "cfg-shepherd-model-menu"), "expected open cfg-shepherd-model popup");
  assert.ok(findById(cfgCovTree, "cfg-shepherd-thinking-menu"), "expected open cfg-shepherd-thinking popup");
  assertAllClickablesHaveTooltips(cfgCovTree, "config");

  // 11. All Overlays
  const overlayPropsList = [
    { role: "overlay", overlay: "ov-1", overlayKind: "load-team", machine: "dev-02" },
    { role: "overlay", overlay: "ov-2", overlayKind: "spawn-agent" },
    { role: "overlay", overlay: "ov-3", overlayKind: "create-temp" },
    { role: "overlay", overlay: "ov-4", overlayKind: "bead-detail", beadId: "b-1" },
    { role: "overlay", overlay: "ov-5", overlayKind: "add-team-agent", leadTarget: { address: "local/t1", displayName: "Lead", machine: "local", project: "alpha", repo: "/Users/test/work/app" } },
    { role: "overlay", overlay: "ov-6", overlayKind: "new-task" },
    { role: "overlay", overlay: "ov-7", overlayKind: "ask-human", beadId: "b-1" },
    { role: "overlay", overlay: "ov-8", overlayKind: "add-memory" },
    { role: "overlay", overlay: "ov-9", overlayKind: "confirm-delete-bead", bead: { id: "b-1", title: "Epic task" } },
    { role: "overlay", overlay: "ov-10", overlayKind: "agent-menu", target: { address: "local/t1", displayName: "Lead", isLead: true, machine: "local" }, teamChildren: [{ address: "local/t2", displayName: "Worker" }] },
    { role: "overlay", overlay: "ov-10b", overlayKind: "agent-bulk-menu", targets: [{ address: "local/t1", displayName: "Lead" }, { address: "local/t2", displayName: "Worker" }] },
    { role: "overlay", overlay: "ov-11", overlayKind: "bead-menu", bead: { id: "b-1", title: "Epic task", status: "in_progress", priority: 1 }, liveTermAddr: "local/t1", column: "In Progress" },
    { role: "overlay", overlay: "ov-12", overlayKind: "rename-terminal", target: { address: "local/t1", displayName: "Lead" } },
    { role: "overlay", overlay: "ov-13", overlayKind: "send-command", targets: [{ address: "local/t1", displayName: "Lead" }] },
    { role: "overlay", overlay: "ov-14a", overlayKind: "confirm-agent-exit", target: { address: "local/t1", displayName: "Lead", beadId: "b-1" } },
    { role: "overlay", overlay: "ov-14", overlayKind: "confirm-team-exit", target: { address: "local/t1", displayName: "Lead" }, teamChildren: [{ address: "local/t2", displayName: "Worker" }] },
    { role: "overlay", overlay: "ov-14b", overlayKind: "confirm-bulk-exit", targets: [{ address: "local/t1", displayName: "Lead" }, { address: "local/t2", displayName: "Worker" }] },
    { role: "overlay", overlay: "ov-15", overlayKind: "team-member-override", teamSlug: "core", agentSlug: "coder", memberRole: "Impl", memberMachine: "", baseProfile: richState.agentProfiles[1] },
  ];
  for (const ovProps of overlayPropsList) {
    env.props = ovProps;
    const ovViewItem = createView("overlay", ovProps, richState);
    if (ovProps.overlayKind === "create-temp") ovViewItem.overlayState.beadPickerOpen = true;
    if (ovProps.overlayKind === "new-task") {
      ovViewItem.overlayState.projectMenuOpen = true;
      assertAllClickablesHaveTooltips(
        panelsMod.renderOverlay(ovViewItem, env.createCx(), env.theme, richState),
        "overlay-new-task-picker-open",
      );
      ovViewItem.overlayState.projectMenuOpen = false;
      ovViewItem.overlayState.newProjectMode = true;
    }
    if (ovProps.overlayKind === "load-team") {
      ovViewItem.overlayState.projectMenuOpen = true;
      ovViewItem.overlayState.repoBrowse.openId = "ov-team-repo";
      ovViewItem.overlayState.repoBrowse.machine = "dev-02";
      ovViewItem.overlayState.repoBrowse.cwd = "/home/dev/work";
      ovViewItem.overlayState.repoBrowse.parent = "/home/dev";
      ovViewItem.overlayState.repoBrowse.entries = [{ kind: "dir", name: "app", path: "/home/dev/work/app" }];
    }
    assertAllClickablesHaveTooltips(
      panelsMod.renderOverlay(ovViewItem, env.createCx(), env.theme, richState),
      `overlay-${ovProps.overlayKind}`,
    );
  }

  // 12. path_picker.js remote file, error, and loading states
  const ppInp = gpuiBaseMod.InputState.new({ value: "" });
  const ppFileSt = { openId: "pp-cov", machine: "dev-02", cwd: "/home/dev", parent: "/home", entries: [{ kind: "dir", name: "sub", path: "/home/dev/sub" }, { kind: "file", name: "a.key", path: "/home/dev/a.key" }], loading: false, error: "", reqSeq: 1 };
  assertAllClickablesHaveTooltips(
    pathPickerMod.renderPathInput(env.theme, { id: "pp-cov", inputEl: uiMod.inputBox(env.theme, "pp-cov-wrap", ppInp), browseState: ppFileSt, machine: "dev-02", initialPath: "", mode: "file", onSelect: () => {} }),
    "path-picker-remote-file",
  );
  const ppErrSt = { openId: "pp-cov", machine: "dev-02", cwd: "", parent: "", entries: [], loading: false, error: "err", reqSeq: 2 };
  assertAllClickablesHaveTooltips(
    pathPickerMod.renderPathInput(env.theme, { id: "pp-cov", inputEl: uiMod.inputBox(env.theme, "pp-cov-wrap", ppInp), browseState: ppErrSt, machine: "dev-02", initialPath: "", mode: "folder", onSelect: () => {} }),
    "path-picker-remote-error",
  );
  const ppLoadSt = { openId: "pp-cov", machine: "dev-02", cwd: "", parent: "", entries: [], loading: true, error: "", reqSeq: 3 };
  assertAllClickablesHaveTooltips(
    pathPickerMod.renderPathInput(env.theme, { id: "pp-cov", inputEl: uiMod.inputBox(env.theme, "pp-cov-wrap", ppInp), browseState: ppLoadSt, machine: "dev-02", initialPath: "", mode: "folder", onSelect: () => {} }),
    "path-picker-remote-loading",
  );
  await env.flushSpawns();
  } finally {
    globalThis.fetch = origFetch;
  }
});
