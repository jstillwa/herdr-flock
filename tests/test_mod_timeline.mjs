import "./_herdr_loader.mjs";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  TeamMod,
  helpersMod,
  sidebarMod,
  overlayRegistryMod as overlaysMod,
  drawerBeadMod as roomDrawerMod,
  findById,
  findAll,
  collectText,
  renderWithGuard,
  assertVisitedTooltips as assertAllClickableHaveTooltips,
  createView as _createView,
} from "./_mod_test_helpers.mjs";

const { SHARED_KEYS } = await import("../herdr/mods/team/constants.js");
const timelineMod = await import("../herdr/mods/team/views/timeline/index.js");
const omnibarMod = await import("../herdr/mods/team/views/helpers/omnibar_commands.js");

function createTestView(role, _env, state = null, propsOverride = null, { mockRunEvents = true } = {}) {
  const view = _createView(role, propsOverride || {}, state ? { ...state, hasSynced: true } : null);
  view.client.state.hasSynced = true;
  view.client._hasSidebar = true;
  view.client.refreshAll = async () => ({ changed: false });
  if (mockRunEvents) view.client.getRunEvents = async () => [];
  view.client.getBeadDetail = async (id) => ({ id, title: id, status: "open", comments: [], dependencies: [], dependents: [] });
  return view;
}

function makeFixtureState() {
  const idCtx = helpersMod.buildIdentityContext(
    { core: { id: "core-a", name: "local-box" } },
    { machines: [] },
  );
  return {
    hubOnline: true,
    bdOnline: true,
    hubApiVersion: 1,
    hubFeatures: ["snapshot", "events", "assignments", "handoffs", "run_events"],
    identityContext: idCtx,
    identityStatus: "ready",
    config: { default_machine: "core:core-a", shepherd: {}, summary: {} },
    agentProfiles: [
      { slug: "orchestrator", display_name: "Lead", role: "Orchestrator", harness: "claude" },
      { slug: "coder", display_name: "Coder", role: "Worker", harness: "codex" },
      { slug: "reviewer", display_name: "Reviewer", role: "Reviewer", harness: "pi" },
    ],
    beads: [
      { id: "herdr-tl-1", title: "Implement timeline", status: "in_progress", priority: 1, labels: [] },
      { id: "herdr-tl-2", title: "Other task", status: "open", priority: 2, labels: [] },
    ],
    readyIds: new Set(["herdr-tl-2"]),
    runs: [
      {
        id: "run-lead",
        bead_id: "",
        agent: "orchestrator",
        machine: "core:core-a",
        terminal: "core:core-a/t0",
        lead_addr: "",
        status: "running",
        last_osc_status: "idle",
        is_temp: false,
        started_at: "2026-12-01T14:00:00Z",
        updated_at: "2026-12-01T14:20:00Z",
      },
      {
        id: "run-coder",
        bead_id: "herdr-tl-1",
        agent: "coder",
        machine: "core:core-a",
        terminal: "core:core-a/t1",
        lead_addr: "core:core-a/t0",
        status: "completed",
        outcome: "review",
        last_osc_status: "done",
        is_temp: true,
        started_at: "2026-12-01T14:01:00Z",
        ended_at: "2026-12-01T14:15:00Z",
        updated_at: "2026-12-01T14:15:00Z",
      },
      {
        id: "run-rev",
        bead_id: "herdr-tl-1",
        agent: "reviewer",
        machine: "core:core-a",
        terminal: "core:core-a/t2",
        lead_addr: "core:core-a/t0",
        status: "running",
        last_osc_status: "working",
        is_temp: true,
        started_at: "2026-12-01T14:16:00Z",
        updated_at: "2026-12-01T14:20:00Z",
      },
    ],
    messages: [
      {
        id: "msg-disp",
        from_addr: "core:core-a/t0",
        to_addr: "core:core-a/t1",
        from_agent: "orchestrator",
        to_agent: "coder",
        bead_id: "herdr-tl-1",
        run_id: "run-coder",
        kind: "dispatch",
        mode: "send",
        status: "delivered",
        body: "Implement timeline graph",
        created_at: "2026-12-01T14:01:05Z",
        delivered_at: "2026-12-01T14:01:06Z",
      },
      {
        id: "msg-rep",
        from_addr: "core:core-a/t1",
        to_addr: "core:core-a/t0",
        from_agent: "coder",
        to_agent: "orchestrator",
        bead_id: "herdr-tl-1",
        run_id: "run-coder",
        kind: "report",
        mode: "send",
        status: "delivered",
        body: "Completed implementation; ready for review",
        created_at: "2026-12-01T14:15:00Z",
        delivered_at: "2026-12-01T14:15:05Z",
      },
      {
        id: "msg-q-rev",
        from_addr: "core:core-a/t0",
        to_addr: "core:core-a/t2",
        from_agent: "orchestrator",
        to_agent: "reviewer",
        bead_id: "herdr-tl-1",
        run_id: "run-rev",
        kind: "dispatch",
        mode: "send",
        status: "queued",
        body: "Review PR for herdr-tl-1",
        created_at: "2026-12-01T14:16:10Z",
        delivered_at: null,
      },
    ],
    questions: [
      {
        id: "q-1",
        bead_id: "herdr-tl-1",
        run_id: "run-coder",
        agent: "coder",
        terminal: "core:core-a/t1",
        question: "Use PathBuilder for arrows?",
        options: ["Yes", "No"],
        status: "answered",
        answer: "Yes",
        created_at: "2026-12-01T14:08:00Z",
        answered_at: "2026-12-01T14:10:00Z",
      },
    ],
    handoffs: [
      {
        id: "ho-1",
        bead_id: "herdr-tl-1",
        run_id: "run-coder",
        agent: "coder",
        outcome: "review",
        files: ["views/timeline/index.js"],
        verification: { cmd: "node --test", exit_code: 0 },
        next: "reviewer",
        created_at: "2026-12-01T14:14:55Z",
      },
    ],
    runEvents: [
      {
        id: 1,
        run_id: "run-coder",
        bead_id: "herdr-tl-1",
        agent: "coder",
        terminal: "core:core-a/t1",
        ts: "2026-12-01T14:01:00Z",
        kind: "run.status",
        payload_data: { from_status: null, to_status: "starting", bead_id: "herdr-tl-1" },
      },
      {
        id: 2,
        run_id: "run-coder",
        bead_id: "herdr-tl-1",
        agent: "coder",
        terminal: "core:core-a/t1",
        ts: "2026-12-01T14:01:05Z",
        kind: "message.posted",
        payload_data: {
          message_id: "msg-disp",
          kind: "dispatch",
          status: "queued",
          from_addr: "core:core-a/t0",
          to_addr: "core:core-a/t1",
          bead_id: "herdr-tl-1",
        },
      },
      {
        id: 3,
        run_id: "run-coder",
        bead_id: "herdr-tl-1",
        agent: "coder",
        terminal: "core:core-a/t1",
        ts: "2026-12-01T14:01:06Z",
        kind: "run.osc_status",
        payload_data: { from_osc_status: "", to_osc_status: "working", turn: 1 },
      },
      {
        id: 4,
        run_id: "run-coder",
        bead_id: "herdr-tl-1",
        agent: "coder",
        terminal: "core:core-a/t1",
        ts: "2026-12-01T14:08:00Z",
        kind: "run.osc_status",
        payload_data: { from_osc_status: "working", to_osc_status: "blocked", turn: 3 },
      },
      {
        id: 5,
        run_id: "run-coder",
        bead_id: "herdr-tl-1",
        agent: "coder",
        terminal: "core:core-a/t1",
        ts: "2026-12-01T14:10:05Z",
        kind: "run.osc_status",
        payload_data: { from_osc_status: "blocked", to_osc_status: "working", turn: 4 },
      },
      {
        id: 6,
        run_id: "run-coder",
        bead_id: "herdr-tl-1",
        agent: "coder",
        terminal: "core:core-a/t1",
        ts: "2026-12-01T14:14:55Z",
        kind: "handoff.created",
        payload_data: {
          handoff_id: "ho-1",
          bead_id: "herdr-tl-1",
          outcome: "review",
          files: ["views/timeline/index.js"],
          verification_cmd: "node --test",
          verification_exit_code: 0,
          verification_passed: true,
          next: "reviewer",
        },
      },
      {
        id: 7,
        run_id: "run-coder",
        bead_id: "herdr-tl-1",
        agent: "coder",
        terminal: "core:core-a/t1",
        ts: "2026-12-01T14:15:00Z",
        kind: "run.status",
        payload_data: { from_status: "running", to_status: "completed", bead_id: "herdr-tl-1" },
      },
      {
        id: 8,
        run_id: "run-coder",
        bead_id: "herdr-tl-1",
        agent: "coder",
        terminal: "core:core-a/t1",
        ts: "2026-12-01T14:15:05Z",
        kind: "message.delivered",
        payload_data: {
          message_id: "msg-rep",
          to_addr: "core:core-a/t0",
          bead_id: "herdr-tl-1",
        },
      },
      {
        id: 9,
        run_id: "run-lead",
        bead_id: "",
        agent: "orchestrator",
        terminal: "core:core-a/t0",
        ts: "2026-12-01T14:15:20Z",
        kind: "run.osc_status",
        payload_data: { from_osc_status: "idle", to_osc_status: "working", turn: 5 },
      },
      {
        id: 10,
        run_id: "run-rev",
        bead_id: "herdr-tl-1",
        agent: "reviewer",
        terminal: "core:core-a/t2",
        ts: "2026-12-01T14:16:10Z",
        kind: "message.posted",
        payload_data: {
          message_id: "msg-q-rev",
          kind: "dispatch",
          status: "queued",
          from_addr: "core:core-a/t0",
          to_addr: "core:core-a/t2",
          bead_id: "herdr-tl-1",
        },
      },
    ],
  };
}

test("1. TeamClient hydrates runEvents gated on run_events feature and getRunEvents handles 404 gracefully", async () => {
  const env = resetHerdrTestEnv({ props: { role: "panel" } });
  const view = createTestView("panel", env, null, null, { mockRunEvents: false });

  await view.client.applyHubSnapshot({
    api_version: 1,
    features: ["snapshot", "run_events"],
    run_events: [{ id: 10, run_id: "r1", kind: "run.status", ts: "2026-12-01T14:00:00Z", payload_data: {} }],
  });
  assert.equal(view.client.state.runEvents.length, 1);

  // Without feature, runEvents clears
  await view.client.applyHubSnapshot({
    api_version: 1,
    features: ["snapshot"],
    run_events: [{ id: 11, run_id: "r1", kind: "run.status", ts: "2026-12-01T14:00:00Z", payload_data: {} }],
  });
  assert.equal(view.client.state.runEvents.length, 0);

  // Missing hubToken skips network call cleanly
  view.client.state.hubFeatures = ["snapshot", "run_events"];
  view.client.state.hubOnline = true;
  view.client.loadConfig = async () => view.client.config;
  view.client.hubToken = "";
  const noTokRes = await view.client.getRunEvents({ beadId: "herdr-tl-1" });
  assert.deepEqual(noTokRes, []);

  // 404 on /run-events degrades gracefully without marking hub offline
  view.client.hubToken = "test-hub-tok";
  view.client.fetchJson = async () => {
    const err = new Error("Not found");
    err.status = 404;
    throw err;
  };
  const fallback = await view.client.getRunEvents({ beadId: "herdr-tl-1" });
  assert.deepEqual(fallback, []);
  assert.equal(view.client.state.hubOnline, true);

  // Successful fetch passes bead_id and limit
  let seenUrl = "";
  view.client.fetchJson = async (url) => {
    seenUrl = url;
    return { items: [{ id: 42, kind: "handoff.created" }] };
  };
  const items = await view.client.getRunEvents({ beadId: "herdr-tl-1", limit: 150 });
  assert.match(seenUrl, /\/run-events\?bead_id=herdr-tl-1&limit=150$/);
  assert.equal(items.length, 1);
});

test("2. buildBeadThread and computeHandoffInFlight derive thread items and handoff chips", () => {
  const state = makeFixtureState();
  const nowMs = Date.parse("2026-12-01T14:20:00Z");

  // Per-bead thread
  const allThread = helpersMod.buildBeadThread(state, "herdr-tl-1");
  assert.equal(allThread.hasRunEvents, true);
  assert.ok(allThread.items.length >= 9, `expected >= 9 thread items, got ${allThread.items.length}`);
  assert.ok(allThread.items.some((x) => x.kind === "handoff.created"));
  assert.ok(allThread.items.some((x) => x.kind === "question.asked"));

  const termAnsweredState = makeFixtureState();
  termAnsweredState.questions = [
    {
      ...termAnsweredState.questions[0],
      status: "answered",
      answer: "(answered in terminal)",
      answer_source: "terminal",
      answered_at: "2026-12-01T14:07:30Z",
    },
  ];
  const termThread = helpersMod.buildBeadThread(termAnsweredState, "herdr-tl-1");
  const termAnsItem = termThread.items.find((x) => x.kind === "question.answered");
  assert.equal(termAnsItem?.badge, "Answered in terminal");
  assert.match(termAnsItem?.summary || "", /in terminal/);

  const blockedOnly = helpersMod.buildBeadThread(state, "herdr-tl-1", { category: "blocked" });
  assert.ok(blockedOnly.items.length >= 1);
  assert.ok(blockedOnly.items.every((x) => x.category === "blocked"));

  const searchFiltered = helpersMod.buildBeadThread(state, "herdr-tl-1", { search: "PathBuilder" });
  assert.equal(searchFiltered.items.length, 1);

  // Handoff-in-flight chip states: acked (coder after lead progressed), queued (reviewer pending dispatch)
  const coderChip = helpersMod.computeHandoffInFlight(
    { address: "core:core-a/t1", canonicalAddress: "core:core-a/t1", run: state.runs[1], beadId: "herdr-tl-1" },
    state,
    nowMs,
  );
  assert.equal(coderChip?.state, "acked");
  assert.equal(coderChip?.label, "handoff: acked");

  const revChip = helpersMod.computeHandoffInFlight(
    { address: "core:core-a/t2", canonicalAddress: "core:core-a/t2", run: state.runs[2], beadId: "herdr-tl-1" },
    state,
    nowMs,
  );
  assert.equal(revChip?.state, "queued");
  assert.equal(revChip?.label, "dispatch: queued");
});

test("3. Timeline panel renders Per-Bead Thread, Bead Dropdown, and Sidebar chips", async () => {
  const state = makeFixtureState();
  const env = resetHerdrTestEnv({
    props: { role: "panel" },
    terminals: [
      { address: "t0", state: "live", osc_status: "idle", labels: { "team.lead": "1", "team.agent": "orchestrator" } },
      { address: "t1", state: "live", osc_status: "done", labels: { "team.agent": "coder", "team.bead": "herdr-tl-1", "team.parent": "t0" } },
      { address: "t2", state: "live", osc_status: "working", labels: { "team.agent": "reviewer", "team.bead": "herdr-tl-1", "team.parent": "t0" } },
    ],
    agents: [
      { address: "t0", status: "idle", space_name: "Lead" },
      { address: "t1", status: "done", space_name: "Coder" },
      { address: "t2", status: "working", space_name: "Reviewer" },
    ],
  });
  env.sharedMap.set(SHARED_KEYS.VIEW, "timeline");

  const view = createTestView("panel", env, state);

  const tree1 = renderWithGuard(env, () => view.render(env.createCx()));
  assert.ok(findById(tree1, "team-timeline-view"), "missing timeline view root");
  assert.ok(findById(tree1, "tl-thread-panel"), "missing thread panel");
  assertAllClickableHaveTooltips(tree1, "Timeline");

  // Open Bead Dropdown -> explicit non-zero scroll height
  const beadDropTrigger = findById(tree1, "tl-bead-filter");
  beadDropTrigger._handlers.click({}, env.createCx());
  const treeOpen = renderWithGuard(env, () => view.render(env.createCx()));
  assert.ok(findById(treeOpen, "tl-bead-filter-popup"), "missing bead dropdown popup");
  const herdrOpt = findById(treeOpen, "tl-bead-filter-item-herdr-tl-1");
  assert.ok(herdrOpt, "missing herdr-tl-1 option in bead dropdown");
  herdrOpt._handlers.click({}, env.createCx());

  // Selecting a specific bead renders Per-Bead Thread and category filter pills
  const treeBead = renderWithGuard(env, () => view.render(env.createCx()));
  assert.ok(findById(treeBead, "tl-thread-panel"), "expected Per-Bead Thread when bead selected");
  assert.ok(findById(treeBead, "tl-thread-cat-blocked"), "expected category filter pills in thread");
  assertAllClickableHaveTooltips(treeBead, "Timeline Thread");

  // Sidebar renders handoff-in-flight chip + timeline nav icon
  const sbView = createTestView("sidebar", env, state);
  const sbTree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, sbView.client.snapshot()));
  assert.ok(findById(sbTree, "team-nav-timeline"), "missing team-nav-timeline in sidebar");
  const revChipEl = findById(sbTree, "team-agent-handoff-t2");
  assert.ok(revChipEl, "expected handoff-in-flight chip on reviewer sidebar card");
  assert.ok(collectText(revChipEl).join(" ").includes("queued"));
  await env.flushSpawns();
  await sbView.close();
  await view.close();
});

test("4. Bead Detail, Room Drawer, Palette, Omnibar, and checking() guard integrate Timeline", async () => {
  const state = makeFixtureState();
  const env = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "bead-detail", beadId: "herdr-tl-1" },
    terminals: [
      { address: "t1", state: "live", osc_status: "working", labels: { "team.agent": "coder", "team.bead": "herdr-tl-1" } },
    ],
  });
  const ovView = createTestView("overlay", env, state, { role: "overlay", overlayKind: "bead-detail", beadId: "herdr-tl-1" });
  ovView.overlayState.beadDetail = {
    id: "herdr-tl-1",
    title: "Implement timeline",
    status: "in_progress",
    priority: 1,
    labels: [],
    comments: [],
    dependencies: [],
    dependents: [],
  };
  ovView.overlayState.beadRunEvents = state.runEvents.filter((e) => e.bead_id === "herdr-tl-1");

  const ovTree = renderWithGuard(env, () => overlaysMod.renderOverlay(ovView, env.createCx(), env.theme, ovView.client.snapshot()));
  assert.ok(findById(ovTree, "ov-bead-thread-section"), "Bead Detail must render THREAD & RUN EVENTS section");
  const openTlBtn = findById(ovTree, "ov-bead-thread-open-timeline");
  assert.ok(openTlBtn, "Bead Detail must render Open Timeline button");
  openTlBtn._handlers.click({}, env.createCx());
  assert.equal(env.sharedMap.get(SHARED_KEYS.VIEW), "timeline");
  assert.ok(String(env.sharedMap.get(SHARED_KEYS.TIMELINE_BEAD) || "").includes("herdr-tl-1"));

  // Room Bead Drawer renders RECENT THREAD
  const drView = createTestView("room-drawer", env, state);
  const drTree = renderWithGuard(env, () =>
    roomDrawerMod.renderBeadDrawerTab(drView, env.theme, drView.client.snapshot(), { bead: state.beads[0] }, "herdr-tl-1", state.runs[1]),
  );
  assert.ok(findById(drTree, "room-drawer-thread"), "Room Bead Drawer must render RECENT THREAD section");
  assert.ok(findById(drTree, "room-drawer-thread-open-timeline"), "Room Bead Drawer must render Open Timeline button");

  // mod.json palette + Omnibar BUILTIN_VIEWS
  const modJson = JSON.parse(fs.readFileSync(path.join(process.cwd(), "herdr/mods/team/mod.json"), "utf8"));
  assert.ok(modJson.palette.some((p) => p.command === "team.timeline"), "mod.json palette must expose team.timeline");
  const omniItems = omnibarMod.buildOmnibarSuggestions("view timeline", state, {});
  assert.ok(omniItems.some((it) => it.action?.viewId === "timeline"), "Omnibar must suggest switching to timeline view");

  // checking() mode skips side effects
  env.checking = true;
  env.props = { role: "panel" };
  env.sharedMap.set(SHARED_KEYS.VIEW, "timeline");
  let fetchCalled = false;
  const chkView = new TeamMod();
  chkView.init({}, env.createCx());
  chkView.client.getRunEvents = async () => {
    fetchCalled = true;
    return [];
  };
  timelineMod.scheduleLoadTimelineEvents(chkView, env.createCx(), "herdr-tl-1", true);
  await env.flushSpawns();
  assert.equal(fetchCalled, false, "scheduleLoadTimelineEvents must no-op when checking() is true");
});

test("5. Timeline refreshIconBtn and offlineBanner pass valid string IDs", async () => {
  const state = makeFixtureState();
  state.hubOnline = false;
  state.offlineReason = "hub down";

  const env = resetHerdrTestEnv({
    props: { role: "panel" },
    terminals: [{ address: "t0", state: "live", labels: { "team.lead": "1", "team.agent": "orchestrator" } }],
  });
  env.sharedMap.set(SHARED_KEYS.VIEW, "timeline");
  const view = createTestView("panel", env, state);

  const tree = renderWithGuard(env, () => view.render(env.createCx()));
  const refreshEl = findById(tree, "tl-refresh");
  assert.ok(refreshEl && typeof refreshEl._id === "string", "tl-refresh must carry a string element ID");
  const offlineEl = findById(tree, "tl-offline-banner");
  assert.ok(offlineEl && typeof offlineEl._id === "string", "tl-offline-banner must carry a string element ID");
  assert.ok(collectText(offlineEl).join(" ").includes("hub down"));

  await view.close();
});

test("6. Idle team with no handoff data renders no handoff: acked badges and non-Working header while real acked handoff still renders", async () => {
  const nowMs = Date.now();
  const recentIso = new Date(nowMs - 60_000).toISOString();
  const delivIso = new Date(nowMs - 45_000).toISOString();
  const ackIso = new Date(nowMs - 30_000).toISOString();
  const staleIso = new Date(nowMs - 2 * 60 * 60 * 1000).toISOString();

  const idCtx = helpersMod.buildIdentityContext(
    { core: { id: "core-a", name: "local-box" } },
    { machines: [] },
  );

  // 7-member team where all members are status=done and runs carry only `outcome` (no handoff records),
  // plus delivered dispatch/report messages, a stale (>30m) handoff on an unrelated bead, and working events.
  const memberTerms = [];
  const memberAgents = [];
  const runs = [
    {
      id: "run-lead-idle",
      bead_id: "",
      agent: "orchestrator",
      machine: "core:core-a",
      terminal: "core:core-a/t0",
      lead_addr: "",
      status: "running",
      last_osc_status: "done",
      is_temp: false,
      started_at: staleIso,
      updated_at: recentIso,
    },
  ];
  const messages = [];
  const runEvents = [
    {
      id: 901,
      run_id: "run-lead-idle",
      bead_id: "",
      agent: "orchestrator",
      terminal: "core:core-a/t0",
      ts: ackIso,
      kind: "run.osc_status",
      payload_data: { to_osc_status: "working", turn: 1 },
    },
  ];

  for (let i = 1; i <= 7; i += 1) {
    const addr = `t${i}`;
    const canon = `core:core-a/${addr}`;
    const rid = `run-m-${i}`;
    memberAgents.push({ address: addr, status: "done", space_name: `Member ${i}` });
    memberTerms.push({
      address: addr,
      name: `worker-${i}`,
      state: "live",
      status: "done",
      labels: {
        "team.agent": "coder",
        "team.parent": "t0",
        "team.project": "proj-idle",
        "team.run": rid,
        "team.persistent": "1",
      },
    });
    runs.push({
      id: rid,
      bead_id: "",
      agent: "coder",
      machine: "core:core-a",
      terminal: canon,
      lead_addr: "core:core-a/t0",
      status: "running",
      outcome: "done",
      last_osc_status: "done",
      is_temp: false,
      started_at: staleIso,
      updated_at: recentIso,
    });
    messages.push(
      {
        id: `msg-disp-${i}`,
        from_addr: "core:core-a/t0",
        to_addr: canon,
        bead_id: "",
        run_id: rid,
        kind: "dispatch",
        mode: "send",
        status: "delivered",
        body: "Start work",
        created_at: recentIso,
        delivered_at: delivIso,
      },
      {
        id: `msg-rep-${i}`,
        from_addr: canon,
        to_addr: "core:core-a/t0",
        bead_id: "",
        run_id: rid,
        kind: "report",
        mode: "send",
        status: "delivered",
        body: "Status report without handoff",
        created_at: recentIso,
        delivered_at: delivIso,
      },
    );
    runEvents.push({
      id: 910 + i,
      run_id: rid,
      bead_id: "",
      agent: "coder",
      terminal: canon,
      ts: ackIso,
      kind: "run.osc_status",
      payload_data: { to_osc_status: "working", turn: 2 },
    });
  }

  const idleState = {
    hubOnline: true,
    bdOnline: true,
    hubApiVersion: 1,
    hubFeatures: ["snapshot", "events", "assignments", "handoffs", "run_events"],
    identityContext: idCtx,
    identityStatus: "ready",
    config: { default_machine: "core:core-a", shepherd: {}, summary: {} },
    agentProfiles: [
      { slug: "orchestrator", display_name: "Lead", role: "Orchestrator", harness: "claude" },
      { slug: "coder", display_name: "Coder", role: "Implementer", harness: "claude" },
    ],
    beads: [],
    readyIds: new Set(),
    runs,
    messages,
    questions: [],
    // Only a stale (>30m) handoff on member 1's old bead -> must not render as in-flight/acked
    handoffs: [
      {
        id: "ho-stale-1",
        bead_id: "bd-old-1",
        run_id: "run-m-1",
        agent: "coder",
        outcome: "done",
        created_at: staleIso,
      },
    ],
    runEvents,
  };

  const env = resetHerdrTestEnv({
    props: { role: "sidebar" },
    terminals: [
      {
        address: "t0",
        name: "lead",
        state: "live",
        status: "done",
        labels: { "team.lead": "1", "team.agent": "orchestrator", "team.title": "Team Idle", "team.project": "proj-idle" },
      },
      ...memberTerms,
    ],
    agents: [
      { address: "t0", status: "done", space_name: "Team Idle" },
      ...memberAgents,
    ],
  });

  // 1) computeHandoffInFlight returns null for every member without handoff data
  for (let i = 1; i <= 7; i += 1) {
    const chip = helpersMod.computeHandoffInFlight(
      { address: `t${i}`, canonicalAddress: `core:core-a/t${i}`, run: runs[i], beadId: "" },
      idleState,
      nowMs,
    );
    assert.equal(chip, null, `member t${i} without handoff data must not render a handoff chip`);
  }

  // 2) Sidebar expanded: zero handoff pills and Lead header does not read Working
  const sbView = createTestView("sidebar", env, idleState);
  const sbExpanded = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, sbView.client.snapshot()),
  );
  const handoffPills = findAll(sbExpanded, (n) => typeof n._id === "string" && n._id.startsWith("team-agent-handoff-"));
  assert.equal(handoffPills.length, 0, "idle team with no handoffs must render zero handoff pills");
  const leadCard = findById(sbExpanded, "team-agent-card-t0");
  assert.ok(leadCard, "expected Lead card");
  const leadTexts = collectText(leadCard);
  assert.ok(leadTexts.includes("Team Idle"));
  assert.ok(leadTexts.includes("Done (unread)"), `expected Done (unread) on done lead, got ${JSON.stringify(leadTexts)}`);
  assert.ok(!leadTexts.some((txt) => /Working/i.test(txt)), `lead header must not read Working when team is done: ${JSON.stringify(leadTexts)}`);

  // 3) Sidebar collapsed with idle lead: collapsed badge reads +7 agents / 7 done, never Working
  env.agents[0].status = "idle";
  env.terminals[0].status = "idle";
  env.sharedMap.set(SHARED_KEYS.COLLAPSED_LEADS, ["t0"]);
  const sbCollapsed = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, sbView.client.snapshot()),
  );
  const collapsedLead = findById(sbCollapsed, "team-agent-card-t0");
  assert.equal(collapsedLead._children.length, 2, "collapsed Lead card must be strictly 2 lines");
  const collapsedTexts = collectText(collapsedLead);
  assert.ok(collapsedTexts.includes("Idle"), `expected Idle on idle lead, got ${JSON.stringify(collapsedTexts)}`);
  assert.ok(!collapsedTexts.some((txt) => /Working/i.test(txt)), `collapsed header must not read Working: ${JSON.stringify(collapsedTexts)}`);
  const collapsedToggle = findById(sbCollapsed, "team-lead-toggle-t0");
  assert.ok(collapsedToggle);
  assert.deepEqual(collectText(collapsedToggle), ["> 7"]);
  assert.equal(collapsedToggle._calls.find(([m]) => m === "text_color")?.[1]?.[0], env.theme.done);
  const toggleTip = collapsedToggle._calls.find(([m]) => m === "tooltip")?.[1]?.[0] || "";
  assert.ok(toggleTip.includes("7 done"), `expected '7 done' in collapsed toggle tooltip, got ${toggleTip}`);
  assert.ok(toggleTip.includes("Expand team workers"));

  // 4) Unrelated working event does NOT mark a real un-acked handoff as acked
  const realState = makeFixtureState();
  realState.runs[1].started_at = recentIso;
  realState.handoffs = [
    {
      id: "ho-real-unacked",
      bead_id: "herdr-tl-1",
      run_id: "run-coder",
      agent: "coder",
      outcome: "review",
      created_at: recentIso,
    },
  ];
  realState.messages = [
    {
      id: "msg-rep-unacked",
      from_addr: "core:core-a/t1",
      to_addr: "core:core-a/t0",
      from_agent: "coder",
      to_agent: "orchestrator",
      bead_id: "herdr-tl-1",
      run_id: "run-coder",
      kind: "report",
      mode: "send",
      status: "delivered",
      body: "Ready for review",
      created_at: recentIso,
      delivered_at: delivIso,
    },
  ];
  realState.runEvents = [
    {
      id: 50,
      run_id: "run-unrelated",
      bead_id: "herdr-tl-2",
      agent: "reviewer",
      terminal: "core:core-a/t99",
      ts: ackIso,
      kind: "run.osc_status",
      payload_data: { to_osc_status: "working", turn: 1 },
    },
  ];
  const unackedChip = helpersMod.computeHandoffInFlight(
    { address: "core:core-a/t1", canonicalAddress: "core:core-a/t1", run: realState.runs[1], beadId: "herdr-tl-1" },
    realState,
    nowMs,
  );
  assert.equal(unackedChip?.state, "delivered");
  assert.equal(unackedChip?.label, "handoff: delivered");

  // 5) Real acked handoff still renders on both computeHandoffInFlight and Sidebar
  realState.runEvents.push({
    id: 51,
    run_id: "run-lead",
    bead_id: "",
    agent: "orchestrator",
    terminal: "core:core-a/t0",
    ts: ackIso,
    kind: "run.osc_status",
    payload_data: { to_osc_status: "working", turn: 5 },
  });
  const ackedChip = helpersMod.computeHandoffInFlight(
    { address: "core:core-a/t1", canonicalAddress: "core:core-a/t1", run: realState.runs[1], beadId: "herdr-tl-1" },
    realState,
    nowMs,
  );
  assert.equal(ackedChip?.state, "acked");
  assert.equal(ackedChip?.label, "handoff: acked");

  const envAcked = resetHerdrTestEnv({
    props: { role: "sidebar" },
    terminals: [
      { address: "t0", name: "lead", state: "live", status: "working", labels: { "team.lead": "1", "team.agent": "orchestrator" } },
      { address: "t1", name: "coder", state: "live", status: "done", labels: { "team.agent": "coder", "team.bead": "herdr-tl-1", "team.parent": "t0", "team.run": "run-coder" } },
    ],
    agents: [
      { address: "t0", status: "working", space_name: "Lead" },
      { address: "t1", status: "done", space_name: "Coder" },
    ],
  });
  const sbAckedView = createTestView("sidebar", envAcked, realState);
  const sbAckedTree = renderWithGuard(envAcked, () =>
    sidebarMod.renderSidebar(sbAckedView, envAcked.createCx(), envAcked.theme, sbAckedView.client.snapshot()),
  );
  const coderAckedEl = findById(sbAckedTree, "team-agent-handoff-t1");
  assert.ok(coderAckedEl, "expected real handoff: acked pill on coder sidebar card");
  assert.ok(collectText(coderAckedEl).includes("handoff: acked"));

  await sbView.close();
  await sbAckedView.close();
});

