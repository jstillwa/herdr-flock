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

test("1. focusAgentInRoom calls layout.select strictly before agent.focus and guards 40ms re-assert", () => {
  const env = resetHerdrTestEnv();
  const cx = env.createCx();

  helpersMod.focusAgentInRoom("dev-box-01/t184", cx);

  assert.equal(env.sharedMap.get("team.selectedTerminal"), "dev-box-01/t184");
  assert.equal(env.sharedMap.get("team.view"), "room");
  assert.equal(env.runCalls.length, 2);
  assert.deepEqual(env.runCalls[0], {
    cmd: "layout.select",
    args: { stack: "team-stage", child: "room-stage" },
    at: 0,
  });
  assert.deepEqual(env.runCalls[1], {
    cmd: "agent.focus",
    args: { terminal: "dev-box-01/t184" },
    at: 1,
  });

  // 40ms timer re-asserts when still selected and in room view
  assert.equal(env.timers.length, 1);
  assert.equal(env.timers[0].ms, 40);
  env.runAfterTimers(40);
  assert.equal(env.runCalls.length, 3);
  assert.deepEqual(env.runCalls[2].cmd, "agent.focus");
  assert.deepEqual(env.runCalls[2].args, { terminal: "dev-box-01/t184" });

  // Skips 40ms re-assert if user switched to another terminal
  const env2 = resetHerdrTestEnv();
  helpersMod.focusAgentInRoom("dev-box-01/t184", env2.createCx());
  env2.sharedMap.set("team.selectedTerminal", "dev-box-01/t185");
  env2.runAfterTimers(40);
  assert.equal(env2.runCalls.length, 2, "must skip re-assert after switching terminal");

  // Skips 40ms re-assert if user switched away from room view
  const env3 = resetHerdrTestEnv();
  helpersMod.focusAgentInRoom("dev-box-01/t184", env3.createCx());
  env3.sharedMap.set("team.view", "board");
  env3.runAfterTimers(40);
  assert.equal(env3.runCalls.length, 2, "must skip re-assert after leaving room view");

  // Without cx (overlay close path), schedules zero timers
  const env4 = resetHerdrTestEnv();
  helpersMod.focusAgentInRoom("dev-box-01/t184");
  assert.equal(env4.timers.length, 0);
  assert.equal(env4.runCalls[0].cmd, "layout.select");
  assert.equal(env4.runCalls[1].cmd, "agent.focus");

  // Verify sidebar card click, inbox Open Room, temps Open Room, and bead-detail Open Room all select layout first
  const env5 = resetHerdrTestEnv({
    agents: [{ address: "dev-box-01/t184", status: "blocked", space_name: "Worker" }],
    terminals: [{ address: "dev-box-01/t184", state: "live", status: "blocked", labels: { "team.bead": "b-1" } }],
  });
  env5.sharedMap.set("team.view", "board");
  const sbView = createView("sidebar");
  const sbTree = sidebarMod.renderSidebar(sbView, env5.createCx(), env5.theme, makeBaseState());
  const cardEl = findById(sbTree, "team-agent-card-dev-box-01/t184");
  assert.ok(cardEl?._handlers?.click, "sidebar agent card click handler missing");
  cardEl._handlers.click({}, env5.createCx());
  assert.equal(env5.runCalls[0].cmd, "layout.select");
  assert.equal(env5.runCalls[1].cmd, "agent.focus");

  // Inbox Open Room
  env5.runCalls.length = 0;
  env5.sharedMap.set("team.view", "inbox");
  const panelView = createView("panel");
  const inboxTree = inboxMod.renderInbox(panelView, env5.createCx(), env5.theme, makeBaseState());
  const inboxOpenBtn = findById(inboxTree, "inbox-blocked-room-dev-box-01/t184");
  assert.ok(inboxOpenBtn?._handlers?.click, "inbox Open Room click handler missing");
  inboxOpenBtn._handlers.click({}, env5.createCx());
  assert.equal(env5.runCalls[0].cmd, "layout.select");
  assert.equal(env5.runCalls[1].cmd, "agent.focus");

  // Temps Open Room
  env5.runCalls.length = 0;
  env5.sharedMap.set("team.view", "temps");
  const tempsState = makeBaseState({
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    runs: [{ id: "run-184", bead_id: "b-1", agent: "coder", machine: "core:B-remote", terminal: "core:B-remote/t184", status: "running" }],
  });
  const tempsTree = panelsMod.renderTemps(panelView, env5.createCx(), env5.theme, tempsState);
  const tempsOpenBtn = findById(tempsTree, "temps-room-run-184");
  assert.ok(tempsOpenBtn?._handlers?.click, "temps Open Room click handler missing");
  tempsOpenBtn._handlers.click({}, env5.createCx());
  assert.equal(env5.runCalls[0].cmd, "layout.select");
  assert.equal(env5.runCalls[1].cmd, "agent.focus");

  // Bead-detail overlay Open Room
  env5.runCalls.length = 0;
  env5.props = { role: "overlay", overlayKind: "bead-detail", beadId: "b-1", overlay: "ov-bd" };
  const bdState = makeBaseState({
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    beads: [{ id: "b-1", title: "Test", status: "in_progress", labels: [] }],
    runs: [{ id: "run-184", bead_id: "b-1", agent: "coder", machine: "core:B-remote", terminal: "core:B-remote/t184", status: "running" }],
  });
  const bdOv = createView("overlay", env5.props, bdState);
  const bdTree = panelsMod.renderOverlay(bdOv, env5.createCx(), env5.theme, bdState);
  const bdOpenBtn = findById(bdTree, "ov-bead-open-room");
  assert.ok(bdOpenBtn?._handlers?.click, "bead-detail Open Room click handler missing");
  bdOpenBtn._handlers.click({}, env5.createCx());
  assert.equal(env5.runCalls[0].cmd, "layout.select");
  assert.equal(env5.runCalls[1].cmd, "agent.focus");
  assert.equal(env5.closeOverlayCalls.length, 1);
});

test("2. static check: no file under herdr/mods/team calls run('agent.focus') outside focusAgentInRoom", () => {
  const files = walkJsFiles(MOD_ROOT);
  assert.ok(files.length >= 8, "expected mod JS files");

  for (const file of files) {
    const rel = path.relative(MOD_ROOT, file);
    const src = fs.readFileSync(file, "utf8");
    const lines = src.split("\n");
    for (let i = 0; i < lines.length; i++) {
      if (lines[i].includes("agent.focus")) {
        assert.equal(
          rel,
          path.join("views", "helpers", "focus.js"),
          `Unexpected agent.focus reference in ${rel}:${i + 1}`,
        );
        // Must be inside focusAgentInRoom function (top of views/helpers/focus.js)
        assert.ok(i < 25, `agent.focus at ${rel}:${i + 1} should be inside focusAgentInRoom`);
      }
    }
  }
});

test("3. collectAgentCards marks only focused().agent as focused even if agents() has stale focused:true", () => {
  const state = makeBaseState();
  const liveAgents = [
    { address: "t12", focused: true, status: "idle", space_name: "Old" },
    { address: "dev-box-01/t180", focused: false, status: "working", space_name: "New" },
  ];
  const allTerms = [
    { address: "t12", state: "live", status: "idle" },
    { address: "dev-box-01/t180", state: "live", status: "working" },
  ];
  const focusedInfo = { agent: "dev-box-01/t180" };

  const cards = helpersMod.collectAgentCards(state, liveAgents, allTerms, focusedInfo);
  const byAddr = Object.fromEntries(cards.map((c) => [c.address, c]));

  assert.equal(byAddr["dev-box-01/t180"].focused, true);
  assert.equal(byAddr["t12"].focused, false);
  assert.equal(cards.filter((c) => c.focused).length, 1);
});

test("4. collectActiveAgentProjects returns [] when no live agent carries a project and active slugs otherwise", () => {
  assert.deepEqual(helpersMod.collectActiveAgentProjects([]), []);
  assert.deepEqual(
    helpersMod.collectActiveAgentProjects([
      { address: "t1", project: "" },
      { address: "t2", project: "global" },
      { address: "t3", project: "all" },
    ]),
    [],
  );
  assert.deepEqual(
    helpersMod.collectActiveAgentProjects([
      { address: "t1", project: "zeta" },
      { address: "t2", project: "alpha" },
      { address: "t3", project: "zeta" },
      { address: "t4", project: "global" },
    ]),
    ["alpha", "zeta"],
  );
});

test("5. indexActiveRunsByBead overrides older exited_unreported/launch_stalled with newer running/completed", () => {
  const runs = [
    {
      id: "run-old-exited",
      bead_id: "bd-1",
      status: "exited_unreported",
      started_at: "2026-04-01T10:00:00Z",
    },
    {
      id: "run-new-running",
      bead_id: "bd-1",
      status: "running",
      started_at: "2026-04-01T10:05:00Z",
    },
    {
      id: "run-old-stalled",
      bead_id: "bd-2",
      status: "launch_stalled",
      started_at: "2026-04-01T09:00:00Z",
    },
    {
      id: "run-new-completed",
      bead_id: "bd-2",
      status: "completed",
      started_at: "2026-04-01T09:30:00Z",
    },
  ];

  const active = helpersMod.indexActiveRunsByBead(runs);
  assert.equal(active["bd-1"]?.id, "run-new-running");
  assert.equal(active["bd-1"]?.status, "running");
  assert.equal(active["bd-2"], undefined, "completed latest run should clear old launch_stalled");

  const latest = helpersMod.indexLatestRunsByBead(runs);
  assert.equal(latest["bd-2"]?.id, "run-new-completed");
});

test("6. computeCounts excludes closed beads and deleted-bead cleaned runs from askMe", () => {
  const state = makeBaseState({
    beads: [
      { id: "b-closed", status: "closed", labels: ["needs-human", "review"] },
      { id: "b-open-review", status: "open", assignee: "human", labels: ["review"] },
      { id: "b-agent-review", status: "open", labels: ["stage:review"] },
    ],
    questions: [
      { id: "q-closed", status: "open", bead_id: "b-closed" },
      { id: "q-open", status: "open", bead_id: "b-open-review" },
    ],
    runs: [
      {
        id: "r-closed",
        bead_id: "b-closed",
        lead_addr: "human",
        status: "launch_stalled",
        worktree_kept: true,
        started_at: "2026-04-01T01:00:00Z",
      },
      {
        id: "r-deleted-cleaned",
        bead_id: "b-deleted",
        lead_addr: "human",
        status: "exited_unreported",
        worktree_kept: false,
        started_at: "2026-04-01T02:00:00Z",
      },
      {
        id: "r-deleted-kept",
        bead_id: "b-kept",
        lead_addr: "human",
        status: "exited_unreported",
        worktree_kept: true,
        started_at: "2026-04-01T03:00:00Z",
      },
      {
        id: "r-agent-kept",
        bead_id: "b-agent-kept",
        status: "exited_unreported",
        worktree_kept: true,
        started_at: "2026-04-01T04:00:00Z",
      },
    ],
  });
  const liveAgents = [
    { address: "t-closed", status: "blocked" },
  ];
  const allTerms = [
    { address: "t-closed", state: "live", labels: { "team.bead": "b-closed" } },
  ];

  const counts = helpersMod.computeCounts(state, liveAgents, allTerms);
  // Expected askMe: q-open (1) + b-open-review (1) + r-deleted-kept (1) = 3
  // Agent-owned b-agent-review and r-agent-kept are excluded from askMe (Fleet only).
  assert.equal(counts.openBeads, 2);
  assert.equal(counts.askMe, 3);
});

test("7. buildAgentTree nests workers under live Lead by parentTerminal or project with zero duplicates", () => {
  const cards = [
    { address: "dev-box-01/t10", machine: "dev-box-01", isLead: true, project: "herdr", parentTerminal: "" },
    { address: "dev-box-01/t11", machine: "dev-box-01", isLead: false, project: "", parentTerminal: "dev-box-01/t10" },
    { address: "dev-box-01/t12", machine: "dev-box-01", isLead: false, project: "herdr", parentTerminal: "" },
    { address: "local/t20", machine: "local", isLead: false, project: "other", parentTerminal: "" },
  ];

  const rows = helpersMod.buildAgentTree(cards);
  assert.equal(rows.length, 4);
  const addrs = rows.map((r) => r.card.address);
  assert.equal(new Set(addrs).size, 4, "no duplicate cards");

  assert.deepEqual(
    rows.map((r) => ({ addr: r.card.address, depth: r.depth, parent: r.parentAddress })),
    [
      { addr: "dev-box-01/t10", depth: 0, parent: "" },
      { addr: "dev-box-01/t11", depth: 1, parent: "dev-box-01/t10" },
      { addr: "dev-box-01/t12", depth: 1, parent: "dev-box-01/t10" },
      { addr: "local/t20", depth: 0, parent: "" },
    ],
  );
});

test("8. team.title label takes first precedence for displayName in collectAgentCards and resolveFocusedContext", () => {
  const state = makeBaseState({
    agentProfiles: [{ slug: "coder", display_name: "Profile Name", role: "Implementer" }],
  });
  const liveAgents = [
    { address: "dev-box-01/t50", space_name: "Space Name", title: "Agent Title", status: "idle" },
  ];
  const allTerms = [
    {
      address: "dev-box-01/t50",
      state: "live",
      name: "Term Name",
      labels: { "team.agent": "coder", "team.title": "Custom Label Title" },
    },
    {
      address: "local/t51",
      state: "live",
      name: "Plain Term",
      labels: { "team.agent": "coder", "team.title": "Focused Custom Title" },
    },
  ];

  const cards = helpersMod.collectAgentCards(state, liveAgents, allTerms, { agent: "dev-box-01/t50" });
  const c50 = cards.find((c) => c.address === "dev-box-01/t50");
  assert.equal(c50.displayName, "Custom Label Title");

  const ctx51 = helpersMod.resolveFocusedContext(state, liveAgents, allTerms, { terminal: "local/t51" }, "");
  assert.equal(ctx51.displayName, "Focused Custom Title");
});

test("13. maybeAutoReconcileLocal sends canonical observer envelope with empty machines=[], complete_machines=[ownMachine], and sleep", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: "dev-box-01", layout: "unavailable" }],
    terminals: [{ address: "local/t99", state: "finished" }],
    hcImpl: async (args) => {
      if (args[0] === "server" && args[1] === "status") {
        return { code: 0, stdout: JSON.stringify({ core: { id: "A-local", name: "mac" } }), stderr: "" };
      }
      if (args[0] === "machine" && args[1] === "ls") {
        return { code: 0, stdout: JSON.stringify({ machines: [{ id: "B-remote", name: "dev-box-01", state: "connected" }] }), stderr: "" };
      }
      if (args[0] === "ls") {
        return {
          code: 0,
          stdout: JSON.stringify({
            machines: [{ name: "dev-box-01", state: "connected" }],
            terminals: [{ address: "local/t99", state: "finished" }],
          }),
          stderr: "",
        };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });
  const sbView = createView("sidebar", {}, {
    hubOnline: true,
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    runs: [
      {
        id: "run-local-stale",
        machine: "core:A-local",
        terminal: "core:A-local/t99",
        status: "running",
        started_at: new Date(Date.now() - 120000).toISOString(),
      },
    ],
  });
  sbView.client.identityLoadedAt = Date.now();

  const calls = [];
  const origReconcile = sbView.client.reconcileSnapshot;
  sbView.client.reconcileSnapshot = async (terms, machinesList, opts) => {
    calls.push({ terms, machinesList, opts });
    return { checked: 1 };
  };

  sbView.maybeAutoReconcileLocal(env.createCx());
  await env.flushSpawns();

  assert.equal(calls.length, 1);
  assert.deepEqual(calls[0].machinesList, []);
  assert.deepEqual(calls[0].opts?.completeMachines, ["core:A-local"]);
  assert.equal(typeof calls[0].opts?.sleep, "function");

  // Also verify TeamClient.reconcileSnapshot sends canonical observer envelope
  sbView.client.reconcileSnapshot = origReconcile;
  const fetchCalls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    fetchCalls.push({ url, body: JSON.parse(init.body) });
    return { ok: true, status: 200, text: async () => "{}" };
  };
  try {
    sbView.client.configLoaded = true;
    sbView.client.hubToken = "tok";
    await sbView.client.reconcileSnapshot(env.terminals, [], { completeMachines: ["core:A-local"] });
    assert.equal(fetchCalls.length, 1);
    assert.equal(fetchCalls[0].body.identity_version, 1);
    assert.equal(fetchCalls[0].body.observer_machine, "core:A-local");
    assert.equal(fetchCalls[0].body.local_machine, "core:A-local");
    assert.deepEqual(fetchCalls[0].body.complete_machines, ["core:A-local"]);
    assert.deepEqual(fetchCalls[0].body.machines, []);
    assert.equal(fetchCalls[0].body.terminals[0].address, "core:A-local/t99");
    assert.equal(fetchCalls[0].body.terminals[0].machine, "core:A-local");
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("28. Lead card right-click Collapse team / Expand team syncs shared('team.collapsedLeads'), hides/shows nested workers, renders +N agents urgency badge & stacked strip, and uses zero render set_value()", () => {
  const michaelAddr = "dev-box-01/t100";
  const ilsaAddr = "dev-box-01/t101";
  const gretaAddr = "dev-box-01/t102";

  const env = resetHerdrTestEnv({
    agents: [
      { address: michaelAddr, status: "idle", space_name: "Michael" },
      { address: ilsaAddr, status: "idle", space_name: "Ilsa" },
      { address: gretaAddr, status: "working", space_name: "Greta" },
    ],
    terminals: [
      {
        address: michaelAddr,
        state: "live",
        status: "idle",
        turn: 5,
        labels: { "team.agent": "michael", "team.lead": "1", "team.title": "Michael", "team.project": "herdr" },
      },
      {
        address: ilsaAddr,
        state: "live",
        status: "idle",
        turn: 2,
        labels: { "team.agent": "ilsa", "team.parent": michaelAddr, "team.title": "Ilsa", "team.project": "herdr" },
      },
      {
        address: gretaAddr,
        state: "live",
        status: "working",
        turn: 3,
        labels: { "team.agent": "greta", "team.parent": michaelAddr, "team.title": "Greta", "team.project": "herdr" },
      },
    ],
  });

  const state = makeBaseState({
    agentProfiles: [
      { slug: "michael", display_name: "Michael", role: "Orchestrator" },
      { slug: "ilsa", display_name: "Ilsa", role: "Implementer" },
      { slug: "greta", display_name: "Greta", role: "Reviewer" },
    ],
  });

  const sbView = createView("sidebar", {}, state);

  // 28a. Initially expanded: all 3 cards visible, no collapsed stack strip, strict 2-line Lead card with 'v 2' toggle
  const treeExpanded = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  const michaelCard = findById(treeExpanded, `team-agent-card-${michaelAddr}`);
  assert.ok(michaelCard, "Michael Lead card should be visible");
  assert.equal(michaelCard._children.length, 2, "Lead card must be strictly 2 lines");
  assert.ok(findById(treeExpanded, `team-agent-card-${ilsaAddr}`), "Ilsa worker should be visible initially");
  assert.ok(findById(treeExpanded, `team-agent-card-${gretaAddr}`), "Greta worker should be visible initially");
  assert.equal(findById(treeExpanded, `team-agent-collapsed-stack-${michaelAddr}`), null);
  assert.equal(findById(treeExpanded, `team-lead-collapsed-badge-${michaelAddr}`), null);
  const expandedToggle = findById(michaelCard, `team-lead-toggle-${michaelAddr}`);
  assert.ok(expandedToggle, "expected Line 1 lead toggle button");
  assert.deepEqual(collectText(expandedToggle), ["v 2"]);
  assert.ok(!collectText(michaelCard).includes("2 agents"), "Lead card omits redundant 3rd-line '2 agents' footer");
  assert.ok(collectText(michaelCard).includes("Orchestrator"));

  // 28b. Right-click Michael -> opens agent-menu -> Collapse team (2 workers)
  assert.ok(michaelCard._handlers?.["mouse_down:right"], "Michael card missing right-click handler");
  const rCx1 = env.createCx();
  michaelCard._handlers["mouse_down:right"]({}, rCx1);
  assert.equal(rCx1.stopped, true);
  assert.equal(env.openOverlayCalls.length, 1);
  const menuCall1 = env.openOverlayCalls[0];
  assert.equal(menuCall1.props.overlayKind, "agent-menu");
  assert.equal(menuCall1.props.isCollapsed, false);

  env.props = { ...menuCall1.props, overlay: "ov-agent-menu-1" };
  const ovView1 = createView("overlay", env.props, state);
  const menuTree1 = renderWithGuard(env, () =>
    panelsMod.renderOverlay(ovView1, env.createCx(), env.theme, state),
  );
  const collapseItem = findById(menuTree1, "ov-agent-menu-toggle-collapse");
  assert.ok(collapseItem?._handlers?.click, "expected ov-agent-menu-toggle-collapse");
  assert.deepEqual(collectText(collapseItem), ["Collapse team (2 workers)"]);

  collapseItem._handlers.click({}, env.createCx());
  assert.deepEqual(env.sharedMap.get("team.collapsedLeads"), [michaelAddr]);
  assert.equal(env.closeOverlayCalls.length, 1);
  assert.equal(env.closeOverlayCalls[0].id, "ov-agent-menu-1");

  // 28c. Re-render sidebar: workers hidden, 2-line Lead card with tinted '> 2' toggle + urgency breakdown tooltip, and stacked strip
  const treeCollapsed = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  assert.equal(findById(treeCollapsed, `team-agent-card-${ilsaAddr}`), null, "Ilsa should be hidden when collapsed");
  assert.equal(findById(treeCollapsed, `team-agent-card-${gretaAddr}`), null, "Greta should be hidden when collapsed");

  const collapsedMichaelCard = findById(treeCollapsed, `team-agent-card-${michaelAddr}`);
  assert.ok(collapsedMichaelCard, "Michael should still be visible");
  assert.equal(collapsedMichaelCard._children.length, 2, "collapsed Lead card must remain strictly 2 lines");
  assert.ok(!collectText(collapsedMichaelCard).includes("turn 5"), "turn N must not appear on Lead card");
  assert.equal(findById(treeCollapsed, `team-lead-collapsed-badge-${michaelAddr}`), null, "redundant 3rd-line badge removed");

  const collapsedToggle = findById(treeCollapsed, `team-lead-toggle-${michaelAddr}`);
  assert.ok(collapsedToggle, "expected collapsed toggle chip on Line 1 of Lead card");
  assert.deepEqual(collectText(collapsedToggle), ["> 2"]);
  const toggleColorCall = collapsedToggle._calls.find(([m]) => m === "text_color");
  assert.equal(toggleColorCall?.[1]?.[0], env.theme.working);
  const toggleBgCall = collapsedToggle._calls.find(([m]) => m === "bg");
  assert.equal(toggleBgCall?.[1]?.[0], env.theme.working + "22");
  const toggleTip = collapsedToggle._calls.find(([m]) => m === "tooltip")?.[1]?.[0] || "";
  assert.ok(toggleTip.includes("+2 agents"), `expected '+2 agents' in '${toggleTip}'`);
  assert.ok(toggleTip.includes("1 working"), `expected '1 working' in '${toggleTip}'`);
  assert.ok(toggleTip.includes("Expand team workers"), `expected expand hint in '${toggleTip}'`);

  const stackStrip = findById(treeCollapsed, `team-agent-collapsed-stack-${michaelAddr}`);
  assert.ok(stackStrip, "expected collapsed stack indicator strip beneath Michael card");

  // 28d. Right-click collapsed Michael -> opens agent-menu -> Expand team (2 hidden) -> workers reappear
  env.openOverlayCalls.length = 0;
  env.closeOverlayCalls.length = 0;
  const rCx2 = env.createCx();
  collapsedMichaelCard._handlers["mouse_down:right"]({}, rCx2);
  assert.equal(rCx2.stopped, true);
  assert.equal(env.openOverlayCalls.length, 1);
  const menuCall2 = env.openOverlayCalls[0];
  assert.equal(menuCall2.props.isCollapsed, true);

  env.props = { ...menuCall2.props, overlay: "ov-agent-menu-2" };
  const ovView2 = createView("overlay", env.props, state);
  const menuTree2 = renderWithGuard(env, () =>
    panelsMod.renderOverlay(ovView2, env.createCx(), env.theme, state),
  );
  const expandItem = findById(menuTree2, "ov-agent-menu-toggle-collapse");
  assert.ok(expandItem?._handlers?.click, "expected ov-agent-menu-toggle-collapse when collapsed");
  assert.deepEqual(collectText(expandItem), ["Expand team (2 hidden)"]);

  expandItem._handlers.click({}, env.createCx());
  assert.deepEqual(env.sharedMap.get("team.collapsedLeads"), []);
  assert.equal(env.closeOverlayCalls.length, 1);
  assert.equal(env.closeOverlayCalls[0].id, "ov-agent-menu-2");

  const treeReexpanded = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(treeReexpanded, `team-agent-card-${ilsaAddr}`), "Ilsa should reappear after Expand team");
  assert.ok(findById(treeReexpanded, `team-agent-card-${gretaAddr}`), "Greta should reappear after Expand team");
  assert.equal(findById(treeReexpanded, `team-agent-collapsed-stack-${michaelAddr}`), null);

  // 28e. Inline header toggle also syncs shared('team.collapsedLeads') and blocked child urgency takes t.blocked tint + full breakdown tooltip
  env.agents[1].status = "working";
  env.terminals[1].status = "working";
  env.agents[2].status = "blocked";
  env.terminals[2].status = "blocked";
  const toggleBtn = findById(treeReexpanded, `team-lead-toggle-${michaelAddr}`);
  assert.ok(toggleBtn?._handlers?.click, "expected inline toggle button");
  toggleBtn._handlers.click({}, env.createCx());
  assert.deepEqual(env.sharedMap.get("team.collapsedLeads"), [michaelAddr]);

  const treeBlockedCollapsed = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  const blockedToggle = findById(treeBlockedCollapsed, `team-lead-toggle-${michaelAddr}`);
  assert.ok(blockedToggle, "expected collapsed toggle on blocked team");
  assert.deepEqual(collectText(blockedToggle), ["> 2"]);
  const blockedColorCall = blockedToggle._calls.find(([m]) => m === "text_color");
  assert.equal(blockedColorCall?.[1]?.[0], env.theme.blocked);
  const blockedTip = blockedToggle._calls.find(([m]) => m === "tooltip")?.[1]?.[0] || "";
  assert.ok(blockedTip.includes("+2 agents"), `expected '+2 agents' in '${blockedTip}'`);
  assert.ok(blockedTip.includes("1 working"), `expected '1 working' in '${blockedTip}'`);
  assert.ok(blockedTip.includes("1 needs you"), `expected '1 needs you' in '${blockedTip}'`);
  assert.ok(blockedTip.includes("Expand team workers"), `expected expand hint in '${blockedTip}'`);
});

test("50. Sidebar renders orphaned higher-urgency worker at depth 0 above lower-urgency standalone card when filter excludes parent lead", () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: null, layout: "ready" }, { name: "dev-02", layout: "ready" }],
    terminals: [
      {
        address: "local/t-lead",
        name: "lead-local",
        state: "live",
        status: "idle",
        labels: { "team.lead": "1", "team.agent": "orchestrator", "team.project": "alpha" },
      },
      {
        address: "dev-02/t-idle",
        name: "alpha-idle",
        state: "live",
        status: "idle",
        labels: { "team.agent": "reviewer" },
      },
      {
        address: "dev-02/t-worker",
        name: "worker-blocked",
        state: "live",
        status: "blocked",
        labels: { "team.agent": "coder", "team.parent": "local/t-lead", "team.project": "alpha" },
      },
    ],
  });

  const state = makeBaseState({
    agentProfiles: [
      { slug: "orchestrator", display_name: "Lead", role: "Orchestrator" },
      { slug: "coder", display_name: "Blocked Worker", role: "Worker" },
      { slug: "reviewer", display_name: "AA Idle Standalone", role: "Reviewer" },
    ],
  });

  // Default (native/fallback order without agents()): both orphaned worker and standalone idle render at depth 0 sorted by name
  const sbView = createView("sidebar", {}, state);
  env.sharedMap.set("team.machineFilter", "dev-02");

  const treeDefault = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  const listDefault = findById(treeDefault, "team-agent-list");
  assert.ok(listDefault, "expected team-agent-list");
  assert.equal(findById(treeDefault, "team-agent-tree-row-dev-02/t-worker"), null, "orphaned worker must render at depth 0, not depth 1");
  assert.ok(findById(treeDefault, "team-agent-card-dev-02/t-worker"), "expected depth-0 card for orphaned worker");
  assert.ok(findById(treeDefault, "team-agent-card-dev-02/t-idle"), "expected depth-0 card for standalone idle agent");
  assert.deepEqual(
    listDefault._children.map((c) => c._id),
    ["team-agent-card-dev-02/t-idle", "team-agent-card-dev-02/t-worker"],
  );
  assert.deepEqual(env.agentOrder, ["dev-02/t-idle", "dev-02/t-worker"]);

  // Toggle "Attention first": orphaned higher-urgency blocked worker sorts above standalone idle card
  const toggleBtn = findById(treeDefault, "team-sort-attention-toggle");
  assert.ok(toggleBtn?._handlers?.click, "expected team-sort-attention-toggle");
  toggleBtn._handlers.click({}, env.createCx());
  assert.equal(env.sharedMap.get("team.attentionFirst"), true);

  const tree = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  const listEl = findById(tree, "team-agent-list");
  assert.deepEqual(
    listEl._children.map((c) => c._id),
    ["team-agent-card-dev-02/t-worker", "team-agent-card-dev-02/t-idle"],
  );
  assert.deepEqual(env.agentOrder, ["dev-02/t-worker", "dev-02/t-idle"]);
});
