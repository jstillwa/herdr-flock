import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  TeamMod,
  clientMod,
  helpersMod,
  sidebarMod,
  inboxMod,
  overviewMod,
  boardMod,
  dropdownMod,
  shellOverlayMod as shellMod,
  tempsMod,
  memoryMod,
  findById,
  collectText,
  assertNonEchoTooltips,
  renderWithGuard,
  makeBaseState as _makeBaseState,
  createView as _createView,
} from "./_mod_test_helpers.mjs";

const modelPickerMod = await import("../herdr/mods/team/views/model_picker.js");
const runEventsMod = await import("../herdr/mods/team/views/helpers/run_events.js");
const timelineViewMod = await import("../herdr/mods/team/views/timeline/index.js");
const fleetIndexesMod = await import("../herdr/mods/team/views/helpers/fleet_indexes.js");
const omnibarMod = await import("../herdr/mods/team/views/overlays/omnibar.js");
const loadTeamMod = await import("../herdr/mods/team/views/overlays/load_team.js");
const overlayRegistryMod = await import("../herdr/mods/team/views/overlays/registry.js");
const roomMod = await import("../herdr/mods/team/views/room/index.js");
const shellsDataMod = await import("../herdr/mods/team/views/shells/data.js");
const shellsListMod = await import("../herdr/mods/team/views/shells/list.js");
const shellsHeaderMod = await import("../herdr/mods/team/views/shells/header.js");
const cardsTreeMod = await import("../herdr/mods/team/views/helpers/cards_tree.js");
const herdrApi = await import("herdr");

function makeBaseState(overrides = {}) {
  return _makeBaseState({
    hubApiVersion: 1,
    hubFeatures: ["context_rules", "webhooks", "activity"],
    ...overrides,
  });
}

function createView(role, propOverrides = {}, clientStateOverrides = null, clientInstance = null) {
  return _createView(role, propOverrides, clientStateOverrides, { clientInstance });
}

test("6. Sidebar pre-indexes handoff-in-flight state once per frame (O(M+H+E)) and matches unindexed parity", () => {
  const env = resetHerdrTestEnv();
  const idCtx = helpersMod.buildIdentityContext(
    { core: { id: "core-local", name: "local-box" } },
    { machines: [{ id: "core-remote", name: "box-b", state: "connected" }] },
  );

  const terms = [];
  const liveAgents = [];
  const runs = [];
  const messages = [];
  const handoffs = [];
  const runEvents = [];
  const nowIso = new Date().toISOString();

  terms.push({
    address: "t0",
    state: "live",
    status: "idle",
    name: "lead",
    labels: { "team.lead": "1", "team.agent": "orchestrator", "team.project": "alpha" },
  });
  liveAgents.push({ address: "t0", status: "idle", focused: true });

  for (let i = 1; i <= 55; i += 1) {
    const isRemote = i % 2 === 0;
    const addr = isRemote ? `box-b/t${i}` : `t${i}`;
    const canon = isRemote ? `core:core-remote/t${i}` : `core:core-local/t${i}`;
    const bid = `bd-${i}`;
    const rid = `run-${i}`;
    terms.push({
      address: addr,
      state: "live",
      status: i % 5 === 0 ? "blocked" : "working",
      name: `worker-${i}`,
      labels: { "team.agent": "coder", "team.bead": bid, "team.parent": "t0", "team.project": "alpha" },
    });
    liveAgents.push({ address: addr, status: "working", focused: false });
    runs.push({
      id: rid,
      bead_id: bid,
      agent: "coder",
      machine: isRemote ? "core:core-remote" : "core:core-local",
      terminal: canon,
      lead_addr: "core:core-local/t0",
      status: i % 3 === 0 ? "completed" : "running",
      started_at: nowIso,
      ended_at: i % 3 === 0 ? nowIso : null,
    });
  }

  for (let i = 0; i < 200; i += 1) {
    const idx = (i % 55) + 1;
    const canon = idx % 2 === 0 ? `core:core-remote/t${idx}` : `core:core-local/t${idx}`;
    const status = i % 11 === 0 ? "queued" : (i % 13 === 0 ? "failed" : "delivered");
    messages.push({
      id: `m-${i}`,
      from_addr: i % 2 === 0 ? "core:core-local/t0" : canon,
      to_addr: i % 2 === 0 ? canon : "core:core-local/t0",
      bead_id: `bd-${idx}`,
      run_id: `run-${idx}`,
      kind: i % 2 === 0 ? "dispatch" : "report",
      status,
      created_at: nowIso,
      delivered_at: status === "delivered" ? nowIso : null,
      last_error: status === "failed" ? "boom" : "",
    });
  }
  for (let i = 1; i <= 30; i += 1) {
    handoffs.push({
      id: `ho-${i}`,
      bead_id: `bd-${i}`,
      run_id: `run-${i}`,
      agent: "coder",
      outcome: "review",
      created_at: nowIso,
    });
  }
  for (let i = 1; i <= 300; i += 1) {
    const idx = (i % 55) + 1;
    const canon = idx % 2 === 0 ? `core:core-remote/t${idx}` : `core:core-local/t${idx}`;
    runEvents.push({
      id: i,
      run_id: `run-${idx}`,
      bead_id: `bd-${idx}`,
      terminal: canon,
      ts: nowIso,
      kind: i % 2 === 0 ? "run.osc_status" : "message.posted",
      payload_data: i % 2 === 0 ? { to_osc_status: "working", terminal: canon } : { from_addr: canon },
    });
  }

  env.machines = [
    { name: null, layout: "ready" },
    { name: "box-b", layout: "ready" },
  ];
  env.terminals = terms;
  env.agents = liveAgents;
  env.focused = { agent: "t0", terminal: "t0" };

  const state = makeBaseState({
    identityContext: idCtx,
    identityStatus: "ready",
    runs,
    messages,
    handoffs,
    runEvents,
    agentProfiles: [
      { slug: "orchestrator", display_name: "Lead", role: "Orchestrator", harness: "claude" },
      { slug: "coder", display_name: "Coder", role: "Implementer", harness: "pi" },
    ],
  });

  const cards = helpersMod.collectAgentCards(state, liveAgents, terms, env.focused);
  const nowMs = Date.now() + 1000;
  const idx = helpersMod.buildHandoffInFlightIndex(state);
  for (const card of cards) {
    const indexed = helpersMod.computeHandoffInFlight(card, state, nowMs, idx);
    const unindexed = helpersMod.computeHandoffInFlight(card, state, nowMs);
    assert.deepEqual(indexed, unindexed, `Parity mismatch for ${card.address}`);
  }

  const sidebarView = createView("sidebar", {}, state, new clientMod.TeamClient());

  globalThis.__HERDR_PERF_COUNTERS__ = {};
  try {
    sidebarMod.renderSidebar(sidebarView, env.createCx(), env.theme, state);
    assert.equal(
      globalThis.__HERDR_PERF_COUNTERS__.buildHandoffInFlightIndex,
      1,
      "sidebar must pre-index handoff-in-flight state once per frame instead of scanning per card",
    );
  } finally {
    delete globalThis.__HERDR_PERF_COUNTERS__;
  }

  // normalizeTerminalAddress cache must isolate default opts from explicit opts
  const defNorm1 = helpersMod.normalizeTerminalAddress("human", idCtx);
  const defNorm2 = helpersMod.normalizeTerminalAddress("human", idCtx);
  const humanAllowed = helpersMod.normalizeTerminalAddress("human", idCtx, { allowHuman: true });
  assert.equal(defNorm1.ok, false);
  assert.equal(defNorm2.ok, false);
  assert.equal(humanAllowed.ok, true);
});

test("7. FleetIndexes cache on TeamClient reuses derived work across Sidebar, Inbox, and Overview on 100-terminal/400-bead/300-event fixture", () => {
  const env = resetHerdrTestEnv();
  const idCtx = helpersMod.buildIdentityContext(
    { core: { id: "core-local", name: "local-box" } },
    { machines: [{ id: "core-remote", name: "box-b", state: "connected" }] },
  );

  const terms = [];
  const liveAgents = [];
  const runs = [];
  const beads = [];
  const readyIds = new Set();
  const assignments = [];
  const messages = [];
  const questions = [];
  const handoffs = [];
  const runEvents = [];
  const rawSummaryItems = [];

  for (let i = 0; i < 100; i += 1) {
    const isRemote = i % 2 === 1;
    const isLead = i < 2;
    const project = i % 3 === 0 ? "alpha" : "beta";
    const addr = isRemote ? `box-b/t${i}` : `t${i}`;
    const canon = isRemote ? `core:core-remote/t${i}` : `core:core-local/t${i}`;
    const status = i % 10 === 0 ? "blocked" : (i % 3 === 0 ? "working" : "idle");
    const beadId = `bd-${(i % 400) + 1}`;
    const startedAt = `2026-12-03T10:${String(i % 60).padStart(2, "0")}:00Z`;
    const labels = {
      "team.agent": isLead ? "orchestrator" : "coder",
      "team.project": project,
      ...(isLead ? { "team.lead": "1" } : { "team.bead": beadId, "team.parent": i % 2 === 0 ? "t0" : "box-b/t1" }),
    };
    terms.push({
      address: addr,
      state: "live",
      status,
      name: isLead ? `lead-${i}` : `worker-${i}`,
      turn: (i % 15) + 1,
      started_at: startedAt,
      report: status === "blocked" ? { state: "blocked", kind: "question", msg: "Proceed? (Yes | No)" } : null,
      labels,
    });
    liveAgents.push({ address: addr, status, focused: i === 0 });
    runs.push({
      id: `run-${i}`,
      bead_id: beadId,
      agent: isLead ? "orchestrator" : "coder",
      machine: isRemote ? "core:core-remote" : "core:core-local",
      terminal: canon,
      lead_addr: "core:core-local/t0",
      project,
      status: i % 5 === 0 ? "completed" : "running",
      started_at: startedAt,
      updated_at: startedAt,
      ended_at: i % 5 === 0 ? startedAt : null,
    });
    rawSummaryItems.push({
      address: canon,
      where: isRemote ? "box-b" : "local",
      name: isLead ? `lead-${i}` : `worker-${i}`,
      harness: "pi",
      status,
      task: `Task ${i}`,
      done: `Step ${i}`,
      now: `Active ${i}`,
      updated_at: startedAt,
      cached: true,
    });
  }

  for (let i = 1; i <= 400; i += 1) {
    const project = i % 3 === 0 ? "alpha" : "beta";
    const isChild = i > 50 && i <= 150;
    const parentNum = ((i - 51) % 50) + 1;
    const id = isChild ? `bd-${parentNum}.${i}` : `bd-${i}`;
    const status = i % 4 === 0 ? "closed" : (i % 7 === 0 ? "blocked" : "open");
    const labels = [`project:${project}`];
    if (status === "blocked" && i % 2 === 0) labels.push("stage:needs-human");
    if (status !== "closed" && i % 9 === 0) labels.push("stage:review");
    const ts = `2026-12-03T11:${String(i % 60).padStart(2, "0")}:00Z`;
    beads.push({
      id,
      title: `Bead ${id}`,
      status,
      priority: i % 4,
      labels,
      ...(isChild ? { parent_id: `bd-${parentNum}` } : {}),
      created_at: ts,
      updated_at: ts,
    });
    if (status === "open") readyIds.add(id);
    if (i <= 100) {
      assignments.push({
        bead_id: id,
        owner: "coder",
        column: status === "closed" ? "Done" : "In Progress",
        terminal: i % 2 === 1 ? `core:core-remote/t${i - 1}` : `core:core-local/t${i - 1}`,
        terminal_live: true,
        terminal_status: "working",
      });
    }
  }

  for (let i = 0; i < 200; i += 1) {
    const idx = i % 100;
    const ts = `2026-12-03T12:${String(i % 60).padStart(2, "0")}:00Z`;
    messages.push({
      id: `msg-${i}`,
      from_addr: "core:core-local/t0",
      to_addr: idx % 2 === 1 ? `core:core-remote/t${idx}` : `core:core-local/t${idx}`,
      bead_id: `bd-${(idx % 400) + 1}`,
      run_id: `run-${idx}`,
      kind: i % 2 === 0 ? "dispatch" : "report",
      status: i % 25 === 0 ? "failed" : "delivered",
      project: idx % 3 === 0 ? "alpha" : "beta",
      created_at: ts,
      delivered_at: ts,
    });
  }
  for (let i = 0; i < 8; i += 1) {
    questions.push({
      id: `q-${i}`,
      status: "open",
      agent: "coder",
      question: `Question ${i}?`,
      bead_id: `bd-${i + 1}`,
      project: i % 3 === 0 ? "alpha" : "beta",
      created_at: `2026-12-03T12:0${i}:00Z`,
    });
  }
  for (let i = 0; i < 30; i += 1) {
    handoffs.push({
      id: `ho-${i}`,
      bead_id: `bd-${i + 1}`,
      run_id: `run-${i}`,
      agent: "coder",
      outcome: "review",
      created_at: `2026-12-03T12:10:${String(i).padStart(2, "0")}Z`,
    });
  }
  for (let i = 1; i <= 300; i += 1) {
    const idx = i % 100;
    const canon = idx % 2 === 1 ? `core:core-remote/t${idx}` : `core:core-local/t${idx}`;
    runEvents.push({
      id: i,
      run_id: `run-${idx}`,
      bead_id: `bd-${(idx % 400) + 1}`,
      terminal: canon,
      ts: `2026-12-03T12:${String(i % 60).padStart(2, "0")}:${String(i % 60).padStart(2, "0")}Z`,
      kind: i % 2 === 0 ? "run.osc_status" : "message.posted",
      payload_data: i % 2 === 0 ? { to_osc_status: "working", terminal: canon } : { from_addr: canon },
    });
  }

  env.machines = [
    { name: null, layout: "ready" },
    { name: "box-b", layout: "ready" },
  ];
  env.terminals = terms;
  env.agents = liveAgents;
  env.focused = { agent: "t0", terminal: "t0" };

  const sharedClient = new clientMod.TeamClient();
  sharedClient.hubRevision = 42;
  Object.assign(
    sharedClient.state,
    makeBaseState({
      identityContext: idCtx,
      identityStatus: "ready",
      beads,
      readyIds,
      runs,
      assignments,
      messages,
      questions,
      handoffs,
      runEvents,
      agentProfiles: [
        { slug: "orchestrator", display_name: "Lead", role: "Orchestrator", harness: "claude" },
        { slug: "coder", display_name: "Coder", role: "Implementer", harness: "pi" },
      ],
    }),
  );

  const sidebarView = createView("sidebar", {}, null, sharedClient);
  const inboxView = createView("panel", {}, null, sharedClient);
  const overviewView = createView("panel", {}, null, sharedClient);
  overviewView.overview.loadedOnce = true;
  overviewView.overview.rawItems = rawSummaryItems;

  const origFetch = globalThis.fetch;
  let fetchCalls = 0;
  globalThis.fetch = async () => {
    fetchCalls += 1;
    throw new Error("render must not call fetch");
  };

  globalThis.__HERDR_PERF_COUNTERS__ = {};
  try {
    // Frame 1 (cold cache): Sidebar builds FleetIndexes once
    sidebarMod.renderSidebar(sidebarView, env.createCx(), env.theme, sharedClient.snapshot());
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildFleetIndexes, 1);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.collectAgentCards, 1);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.applyFlockRollup, 1);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.indexOpenChildrenByParent, 1);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildReviewOwnershipContext, 1);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.collectAttentionItems, 1);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildHandoffInFlightIndex, 1);

    // Frame 2..4 (no revision change, fresh shallow snapshot() each frame):
    // Sidebar, Inbox, Overview reuse cached FleetIndexes and parsed timestamps.
    globalThis.__HERDR_PERF_COUNTERS__ = {};
    sidebarMod.renderSidebar(sidebarView, env.createCx(), env.theme, sharedClient.snapshot());
    inboxMod.renderInbox(inboxView, env.createCx(), env.theme, sharedClient.snapshot());
    overviewMod.renderOverview(overviewView, env.createCx(), env.theme, sharedClient.snapshot());

    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildFleetIndexes || 0, 0, "no FleetIndexes rebuild without revision change");
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.collectAgentCards || 0, 0, "cards reused across Sidebar/Inbox/Overview");
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.applyFlockRollup || 0, 0, "Flock rollup reused");
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.indexOpenChildrenByParent || 0, 0, "open-children index reused");
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildReviewOwnershipContext || 0, 0, "review ownership context reused");
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.collectAttentionItems || 0, 0, "attention items reused");
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildHandoffInFlightIndex || 0, 0, "handoff-in-flight index reused");
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.computeBeadDependentsCountMap, 1, "depCounts built lazily once on first Inbox rank");
    assert.ok((globalThis.__HERDR_PERF_COUNTERS__.parseTsMsCacheMiss || 0) > 0, "warm up parseTsMs cache on Inbox/Overview timestamps");

    // Second pass across all three views: zero rebuilds AND zero Date.parse cache misses!
    globalThis.__HERDR_PERF_COUNTERS__ = {};
    sidebarMod.renderSidebar(sidebarView, env.createCx(), env.theme, sharedClient.snapshot());
    inboxMod.renderInbox(inboxView, env.createCx(), env.theme, sharedClient.snapshot());
    overviewMod.renderOverview(overviewView, env.createCx(), env.theme, sharedClient.snapshot());

    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildFleetIndexes || 0, 0);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.collectAgentCards || 0, 0);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.collectAttentionItems || 0, 0);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.computeBeadDependentsCountMap || 0, 0, "depCounts reused across Inbox renders");
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.parseTsMsCacheMiss || 0, 0, "all timestamps served from parseTsMs cache");

    // Verify render stayed side-effect free
    assert.equal(env.execCalls.length, 0);
    assert.equal(env.setValueCallsDuringRender, 0);
    assert.equal(fetchCalls, 0);
    assert.equal(sharedClient.localMutationSeq, 0);

    // Invalidation 1: hubRevision change rebuilds once, then reuses
    sharedClient.hubRevision = 43;
    globalThis.__HERDR_PERF_COUNTERS__ = {};
    sidebarMod.renderSidebar(sidebarView, env.createCx(), env.theme, sharedClient.snapshot());
    inboxMod.renderInbox(inboxView, env.createCx(), env.theme, sharedClient.snapshot());
    overviewMod.renderOverview(overviewView, env.createCx(), env.theme, sharedClient.snapshot());
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildFleetIndexes, 1, "hubRevision change invalidates once");
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.collectAgentCards, 1);

    // Invalidation 2: localMutationSeq change rebuilds once
    sharedClient.localMutationSeq += 1;
    globalThis.__HERDR_PERF_COUNTERS__ = {};
    inboxMod.renderInbox(inboxView, env.createCx(), env.theme, sharedClient.snapshot());
    overviewMod.renderOverview(overviewView, env.createCx(), env.theme, sharedClient.snapshot());
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildFleetIndexes, 1, "localMutationSeq change invalidates once");

    // Invalidation 3: terminalsSignature change rebuilds once
    env.terminals[5].status = "blocked";
    globalThis.__HERDR_PERF_COUNTERS__ = {};
    overviewMod.renderOverview(overviewView, env.createCx(), env.theme, sharedClient.snapshot());
    sidebarMod.renderSidebar(sidebarView, env.createCx(), env.theme, sharedClient.snapshot());
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildFleetIndexes, 1, "terminalsSignature change invalidates once");
  } finally {
    delete globalThis.__HERDR_PERF_COUNTERS__;
    globalThis.fetch = origFetch;
  }
});

test("8. mergeRunEvents fast-path reuses sorted snapshot array and closed Timeline bead filter skips dropdown option building", () => {
  const env = resetHerdrTestEnv();
  const sortedEvents = [
    { id: 1, run_id: "r1", ts: "2026-12-01T00:00:01Z", kind: "run.status", payload_data: { to_status: "running" } },
    { id: 2, run_id: "r1", ts: "2026-12-01T00:00:02Z", kind: "run.osc_status", payload_data: { to_osc_status: "working" } },
    { id: 5, run_id: "r1", ts: "2026-12-01T00:00:05Z", kind: "run.status", payload_data: { to_status: "completed" } },
  ];
  assert.equal(runEventsMod.mergeRunEvents(sortedEvents, []), sortedEvents);
  assert.deepEqual(runEventsMod.mergeRunEvents([], []), []);

  const mergedExtra = runEventsMod.mergeRunEvents(sortedEvents, [
    { id: 2, run_id: "r1", ts: "2026-12-01T00:00:02Z", kind: "run.osc_status", payload_data: { to_osc_status: "idle" } },
    { id: 3, run_id: "r1", ts: "2026-12-01T00:00:03Z", kind: "message.posted", payload_data: { from_addr: "t0" } },
  ]);
  assert.deepEqual(mergedExtra.map((e) => e.id), [1, 2, 3, 5]);
  assert.equal(mergedExtra[1].payload_data.to_osc_status, "idle");

  let titleReads = 0;
  const trapBeads = [
    {
      id: "bd-1",
      status: "in_progress",
      get title() {
        titleReads += 1;
        return "Trap bead";
      },
    },
    {
      id: "bd-2",
      status: "open",
      get title() {
        titleReads += 1;
        return "Trap bead 2";
      },
    },
  ];
  const state = makeBaseState({ beads: trapBeads, runEvents: sortedEvents, runs: [], messages: [] });
  const tlView = createView("panel", {}, state);
  tlView.timeline.beadFilter = "bd-1";
  tlView.timeline.beadMenuOpen = false;
  timelineViewMod.renderTimeline(tlView, env.createCx(), env.theme, state);
  assert.equal(titleReads, 0, "closed Timeline bead dropdown with active beadFilter must not build bead options");
});

test("9. Two-tier static FleetIndexes survive terminal ticks, reviewCtx is lazy, and terminal-only projects merge", () => {
  const env = resetHerdrTestEnv();
  const idCtx = helpersMod.buildIdentityContext(
    { core: { id: "core-local", name: "local-box" } },
    { machines: [] },
  );
  const terms = [
    {
      address: "t0",
      state: "live",
      status: "working",
      name: "coder-0",
      labels: { "team.agent": "coder", "team.bead": "bd-1", "team.project": "alpha" },
    },
  ];
  const liveAgents = [{ address: "t0", status: "working", focused: true }];
  env.terminals = terms;
  env.agents = liveAgents;
  env.focused = { agent: "t0", terminal: "t0" };

  const client = new clientMod.TeamClient();
  client.hubRevision = 10;
  Object.assign(
    client.state,
    makeBaseState({
      identityContext: idCtx,
      identityStatus: "ready",
      beads: [
        { id: "bd-1", title: "Task 1", status: "in_progress", labels: ["project:alpha", "stage:review"] },
        { id: "bd-2", title: "Task 2", status: "open", labels: ["project:alpha"], dependencies: [{ depends_on_id: "bd-1" }] },
      ],
      runs: [
        {
          id: "run-1",
          bead_id: "bd-1",
          agent: "coder",
          machine: "core:core-local",
          terminal: "core:core-local/t0",
          project: "alpha",
          status: "running",
          started_at: "2026-12-03T10:00:00Z",
        },
      ],
      agentProfiles: [{ slug: "coder", display_name: "Coder", role: "Implementer", harness: "pi" }],
      handoffs: [{ id: "ho-1", bead_id: "bd-1", run_id: "run-1", agent: "coder", outcome: "review", created_at: "2026-12-03T10:01:00Z" }],
    }),
  );

  globalThis.__HERDR_PERF_COUNTERS__ = {};
  try {
    // Initial build without reading reviewCtx skips buildReviewOwnershipContext
    const idx1 = client.getFleetIndexes(client.snapshot(), liveAgents, terms, env.focused);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildStaticFleetIndexes, 1);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildFleetIndexes, 1);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildReviewOwnershipContext || 0, 0, "reviewCtx must be lazy");

    // Warm up lazy static caches and verify reviewCtx computes once on read
    const dep1 = idx1.getDepCounts();
    const ho1 = idx1.getHandoffInFlightIndex();
    const obj1 = idx1.getBeadsByIdObj();
    assert.ok(idx1.reviewCtx);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildReviewOwnershipContext, 1);
    assert.ok(idx1.reviewCtx);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildReviewOwnershipContext, 1, "reviewCtx cached after first read");

    // Terminal tick + brand-new terminal-only project label: live tier rebuilds, static tier + lazy caches survive!
    terms[0].status = "blocked";
    terms[0].labels["team.project"] = "gamma";
    globalThis.__HERDR_PERF_COUNTERS__ = {};
    const idx2 = client.getFleetIndexes(client.snapshot(), liveAgents, terms, env.focused);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildFleetIndexes, 1);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildStaticFleetIndexes || 0, 0, "static indexes reused across terminal tick");
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.indexOpenChildrenByParent || 0, 0);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildReviewOwnershipContext || 0, 0);
    assert.deepEqual(idx2.projects, ["alpha", "gamma"]);
    assert.equal(idx2.getDepCounts(), dep1, "depCounts survives terminal tick");
    assert.equal(idx2.getHandoffInFlightIndex(), ho1, "handoffInFlightIndex survives terminal tick");
    assert.equal(idx2.getBeadsByIdObj(), obj1, "beadsByIdObj survives terminal tick");
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.computeBeadDependentsCountMap || 0, 0);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildHandoffInFlightIndex || 0, 0);

    // Resetting _fleetIndexesCache (like _resetClientForTests) also invalidates _staticFleetCache
    client._fleetIndexesCache = null;
    globalThis.__HERDR_PERF_COUNTERS__ = {};
    client.getFleetIndexes(client.snapshot(), liveAgents, terms, env.focused);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildStaticFleetIndexes, 1);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildFleetIndexes, 1);
  } finally {
    delete globalThis.__HERDR_PERF_COUNTERS__;
  }
});

test("10. Omnibar reuses warm FleetIndexes cards and projects without uncached collectAgentCards scan", () => {
  const env = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "omnibar", overlay: "ov-omni-perf" },
    terminals: [
      { address: "local/t1", name: "Coder", state: "live", status: "working", labels: { "team.agent": "coder", "team.project": "app" } },
    ],
    agents: [{ address: "local/t1", status: "working", space_name: "Coder" }],
  });
  const sharedClient = new clientMod.TeamClient();
  sharedClient.hubRevision = 7;
  Object.assign(
    sharedClient.state,
    makeBaseState({
      beads: [{ id: "bd-1", title: "Fix perf", status: "open", labels: ["project:app"] }],
      agentProfiles: [{ slug: "coder", display_name: "Coder", harness: "claude" }],
    }),
  );

  // Warm FleetIndexes cache via resolveFleetIndexes
  const view = createView("overlay", env.props, null, sharedClient);
  fleetIndexesMod.resolveFleetIndexes(view, sharedClient.snapshot(), env.agents, env.terminals, env.focused);

  globalThis.__HERDR_PERF_COUNTERS__ = {};
  try {
    const tree = renderWithGuard(env, () =>
      overlayRegistryMod.renderOverlay(view, env.createCx(), env.theme, sharedClient.snapshot()),
    );
    assert.ok(findById(tree, "ov-omnibar-body"));
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildFleetIndexes || 0, 0, "Omnibar must hit warm FleetIndexes");
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.collectAgentCards || 0, 0, "Omnibar must not run uncached collectAgentCards");
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildReviewOwnershipContext || 0, 0, "Omnibar must not force reviewCtx");
  } finally {
    delete globalThis.__HERDR_PERF_COUNTERS__;
  }
});

test("11. Load Team caps open bead picker at DEFAULT_LOAD_TEAM_BEAD_LIMIT (40), pins selected bead, and paginates", () => {
  const env = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "load-team", overlay: "ov-lt-cap", beadId: "bd-065" },
  });
  const beads = Array.from({ length: 75 }, (_, i) => ({
    id: `bd-${String(i + 1).padStart(3, "0")}`,
    title: `Open task ${i + 1}`,
    status: "open",
    priority: 2,
    labels: ["project:alpha"],
  }));
  const state = makeBaseState({
    beads,
    teams: [{ slug: "alpha-team", name: "Alpha", launch_mode: "lead", project: "alpha", members: [{ agent: "coder", role: "Lead", count: 1 }] }],
    agentProfiles: [{ slug: "coder", display_name: "Coder", harness: "claude" }],
  });
  const view = createView("overlay", env.props, state);
  const renderOnce = () =>
    renderWithGuard(env, () => overlayRegistryMod.renderOverlay(view, env.createCx(), env.theme, state));

  let tree = renderOnce();
  assertNonEchoTooltips(tree, "load-team-bead-cap");
  assert.ok(findById(tree, "ov-team-bead-bd-065"), "currently selected bead beyond cap must stay visible at top");
  assert.ok(findById(tree, "ov-team-bead-bd-039"), "first 39 other beads visible");
  assert.equal(findById(tree, "ov-team-bead-bd-045"), null, "beads beyond 40 cap hidden initially");
  const pagerText = collectText(findById(tree, "ov-team-bead-pager")).join(" ");
  assert.match(pagerText, /Showing 40 of 75 open beads -- type to search/);

  // Click Show +40 more -> reveals all 75 and shows Top 40 reset
  findById(tree, "ov-team-bead-show-more")._handlers.click({}, env.createCx());
  tree = renderOnce();
  assert.ok(findById(tree, "ov-team-bead-bd-075"));
  assert.ok(findById(tree, "ov-team-bead-reset-limit"));

  // Click Top 40 -> collapses back to 40
  findById(tree, "ov-team-bead-reset-limit")._handlers.click({}, env.createCx());
  tree = renderOnce();
  assert.equal(findById(tree, "ov-team-bead-bd-075"), null);
  assert.equal(loadTeamMod.DEFAULT_LOAD_TEAM_BEAD_LIMIT, 40);

  // Non-empty search finds bead #75 and hides empty-query pager
  view.overlayState.beadSearch.input.set_value("bd-075");
  view.overlayState.beadSearch.input._emit("change", {}, env.createCx());
  tree = renderOnce();
  assert.ok(findById(tree, "ov-team-bead-bd-075"));
  assert.equal(findById(tree, "ov-team-bead-pager"), null);
});

test("12. Temps and Memory views paginate at 40 items while keeping full counts and resetting limit on filter changes", () => {
  const env = resetHerdrTestEnv();
  const runs = Array.from({ length: 65 }, (_, i) => ({
    id: `run-${i + 1}`,
    bead_id: `bd-${i + 1}`,
    agent: "coder",
    machine: "local",
    status: "running",
    started_at: "2026-12-03T10:00:00Z",
    worktree_kept: true,
  }));
  const notes = Array.from({ length: 65 }, (_, i) => ({
    id: `note-${i + 1}`,
    agent: "coder",
    kind: i % 2 === 0 ? "note" : "decision",
    title: `Note ${i + 1}`,
    body: `Body ${i + 1}`,
    created_at: "2026-12-03T10:00:00Z",
  }));
  const state = makeBaseState({ runs, notes });

  // Temps pagination
  const tempsView = createView("panel", {}, state);
  const renderT = () => renderWithGuard(env, () => tempsMod.renderTemps(tempsView, env.createCx(), env.theme, state));
  let tTree = renderT();
  assertNonEchoTooltips(tTree, "temps-pager");
  const tCountIds = (tree) =>
    (findById(tree, "temps-list-scroll")?._children || []).filter((c) => c?._id?.startsWith("temps-run-")).length;
  assert.equal(tCountIds(tTree), 40);
  assert.match(collectText(findById(tTree, "temps-filter-actionable")).join(""), /Actionable \(65\)/);
  assert.match(collectText(findById(tTree, "temps-show-more")).join(""), /Show \+40 more \(25 remaining\)/);

  findById(tTree, "temps-show-more")._handlers.click({}, env.createCx());
  tTree = renderT();
  assert.equal(tCountIds(tTree), 65);
  assert.ok(findById(tTree, "temps-reset-limit"));

  // Switching filter tab resets displayLimit to 40
  findById(tTree, "temps-filter-history")._handlers.click({}, env.createCx());
  assert.equal(tempsView.temps.displayLimit, tempsMod.DEFAULT_TEMPS_LIMIT);
  tTree = renderT();
  assert.equal(tCountIds(tTree), 40);

  // Memory pagination
  const memView = createView("panel", {}, state);
  const renderM = () => renderWithGuard(env, () => memoryMod.renderMemory(memView, env.createCx(), env.theme, state));
  let mTree = renderM();
  assertNonEchoTooltips(mTree, "memory-pager");
  const mCountIds = (tree) =>
    (findById(tree, "memory-list-scroll")?._children || []).filter((c) => c?._id?.startsWith("memory-item-")).length;
  assert.equal(mCountIds(mTree), 40);
  assert.match(collectText(mTree).join(" "), /65 notes/);
  assert.match(collectText(findById(mTree, "memory-show-more")).join(""), /Show \+40 more \(25 remaining\)/);

  findById(mTree, "memory-show-more")._handlers.click({}, env.createCx());
  mTree = renderM();
  assert.equal(mCountIds(mTree), 65);
  assert.ok(findById(mTree, "memory-reset-limit"));

  // Changing kind filter resets displayLimit to 40
  findById(mTree, "mem-kind-note")._handlers.click({}, env.createCx());
  assert.equal(memView.memory.displayLimit, memoryMod.DEFAULT_MEMORY_LIMIT);
  findById(mTree, "mem-kind-all")._handlers.click({}, env.createCx());
  mTree = renderM();
  assert.equal(mCountIds(mTree), 40);
});

test("13. collectRoomShells matchingOnly matches full matching set, routeForCanonicalTerminal supports Map O(1), and renderRoomHeader reuses FleetIndexes", () => {
  const env = resetHerdrTestEnv();
  const idCtx = helpersMod.buildIdentityContext(
    { core: { id: "core-local", name: "local-box" } },
    { machines: [{ id: "core-remote", name: "box-b", state: "connected" }] },
  );
  const spacesList = [
    { id: "box-b/sp1", name: "alpha", named: true, machine: "box-b", tabs: [{ id: "box-b/tb1", index: 0, name: "main", named: true }] },
    { id: "box-b/sp2", name: "beta", named: true, machine: "box-b", tabs: [{ id: "box-b/tb2", index: 0, name: "other", named: true }] },
  ];
  const terms = [
    {
      address: "box-b/t1",
      state: "live",
      status: "working",
      name: "coder-1",
      cwd: "/work/alpha",
      space: "box-b/sp1",
      tab: "box-b/tb1",
      program: { key: "pi", name: "pi", agent: true, shell: false },
      labels: { "team.agent": "coder", "team.project": "alpha" },
    },
    {
      address: "box-b/sh-parent",
      state: "live",
      status: "idle",
      name: "parent-sh",
      cwd: "/work/other",
      space: "box-b/sp2",
      program: { key: "bash", name: "bash", agent: false, shell: true },
      labels: { "team.shell": "1", "team.parent": "box-b/t1" },
    },
    {
      address: "box-b/sh-folder",
      state: "live",
      status: "idle",
      name: "folder-sh",
      cwd: "/work/alpha/sub",
      space: "box-b/sp2",
      program: { key: "bash", name: "bash", agent: false, shell: true },
      labels: {},
    },
  ];
  for (let i = 0; i < 40; i += 1) {
    terms.push({
      address: `box-b/sh-other-${i}`,
      state: "live",
      status: "idle",
      name: `other-${i}`,
      cwd: `/work/unrelated-${i}`,
      space: "box-b/sp2",
      program: { key: "bash", name: "bash", agent: false, shell: true },
      labels: {},
    });
  }
  const liveAgents = [{ address: "box-b/t1", status: "working", focused: true, space: "box-b/sp1", tab: "box-b/tb1" }];
  env.machines = [{ name: null, layout: "ready" }, { name: "box-b", layout: "ready" }];
  env.spaces = spacesList;
  env.panes = [{ pane: "p1", tab: "box-b/tb1", terminal: "box-b/t1" }];
  env.terminals = terms;
  env.agents = liveAgents;
  env.focused = { agent: "box-b/t1", terminal: "box-b/t1" };

  const state = makeBaseState({
    identityContext: idCtx,
    identityStatus: "ready",
    agentProfiles: [{ slug: "coder", display_name: "Coder", role: "Implementer" }],
  });
  const client = new clientMod.TeamClient();
  const fi = client.getFleetIndexes(state, liveAgents, terms, env.focused);

  assert.ok(fi.spaceIndex && fi.spaceIndex.spaceById.has("box-b/sp1"), "FleetIndexes exposes cached spaceIndex");
  assert.ok(fi.termsByCanonical instanceof Map && fi.termsByCanonical.has("core:core-remote/t1"), "FleetIndexes exposes termsByCanonical Map");

  // routeForCanonicalTerminal parity between array and Map
  const routeFromArr = helpersMod.routeForCanonicalTerminal("core:core-remote/sh-folder", idCtx, terms);
  const routeFromMap = helpersMod.routeForCanonicalTerminal("core:core-remote/sh-folder", idCtx, fi.termsByCanonical);
  assert.deepEqual(routeFromMap, routeFromArr);

  // collectRoomShells matchingOnly matches full matching set and skips others
  const ctx = fi.cards[0];
  const full = shellsDataMod.collectRoomShells(ctx, state, terms, env.machines, { fleetIndexes: fi });
  const fast = shellsDataMod.collectRoomShells(ctx, state, terms, env.machines, { fleetIndexes: fi, matchingOnly: true });
  assert.deepEqual(fast.matching, full.matching);
  assert.equal(fast.others.length, 0);
  assert.equal(full.matching.length, 2);
  assert.equal(full.others.length, 40);
  assert.equal(full.all.length, 42);
  // Full merged order matches direct sort
  const expectedAll = [...full.matching, ...full.others].sort(shellsDataMod.compareRoomShells);
  assert.deepEqual(full.all.map((s) => s.address), expectedAll.map((s) => s.address));

  // renderRoomHeader builds FleetIndexes once on cold frame and renders companion shell tabs
  const headerClient = new clientMod.TeamClient();
  const headerView = createView("room-header", {}, state, headerClient);
  globalThis.__HERDR_PERF_COUNTERS__ = {};
  try {
    const tree = roomMod.renderRoomHeader(headerView, env.createCx(), env.theme, state);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildFleetIndexes, 1, "room-header builds FleetIndexes once");
    assert.ok(findById(tree, "room-tab-shell-box-b/sh-parent"));
    assert.ok(findById(tree, "room-tab-shell-box-b/sh-folder"));
    assert.equal(findById(tree, "room-tab-shell-box-b/sh-other-0"), null);
  } finally {
    delete globalThis.__HERDR_PERF_COUNTERS__;
  }
});

test("14. Board reuses cached partition across terminal-only ticks and collectOrphanedLeadCards fast-paths and resolves orphans", () => {
  const env = resetHerdrTestEnv();
  const idCtx = helpersMod.buildIdentityContext(
    { core: { id: "core-local", name: "local-box" } },
    { machines: [{ id: "core-remote", name: "box-b", state: "connected" }] },
  );
  const beads = Array.from({ length: 120 }, (_, i) => ({
    id: `bd-${i + 1}`,
    title: `Task ${i + 1}`,
    status: i < 5 ? "open" : "closed",
    priority: 2,
    labels: ["project:alpha"],
    updated_at: `2026-12-${String((i % 28) + 1).padStart(2, "0")}T10:00:00Z`,
  }));
  const terms = [
    {
      address: "t1",
      state: "live",
      status: "working",
      turn: 1,
      name: "worker-1",
      labels: { "team.agent": "coder", "team.bead": "bd-1", "team.project": "alpha" },
    },
  ];
  const liveAgents = [{ address: "t1", status: "working", focused: true }];
  env.machines = [{ name: null, layout: "ready" }];
  env.terminals = terms;
  env.agents = liveAgents;
  env.focused = { agent: "t1", terminal: "t1" };

  const state = makeBaseState({
    identityContext: idCtx,
    identityStatus: "ready",
    beads,
    readyIds: new Set(["bd-1", "bd-2"]),
    agentProfiles: [{ slug: "coder", display_name: "Coder", role: "Implementer" }],
  });

  const client = new clientMod.TeamClient();
  const boardView = createView("panel", {}, state, client);
  globalThis.__HERDR_PERF_COUNTERS__ = {};
  try {
    boardMod.renderBoard(boardView, env.createCx(), env.theme, state);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.partitionBeads, 1);

    // Terminal-only tick busts termSig, but static FleetIndexes board partition cache hits
    terms[0].turn = 2;
    boardMod.renderBoard(boardView, env.createCx(), env.theme, state);
    assert.equal(
      globalThis.__HERDR_PERF_COUNTERS__.partitionBeads,
      1,
      "terminal-only tick must reuse static board partition without re-partitioning beads",
    );

    // Changing beads array invalidates static cache and recomputes once
    const nextState = makeBaseState({
      ...state,
      beads: [...beads, { id: "bd-999", title: "New task", status: "open", priority: 1, labels: ["project:alpha"] }],
    });
    boardMod.renderBoard(boardView, env.createCx(), env.theme, nextState);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.partitionBeads, 2);
  } finally {
    delete globalThis.__HERDR_PERF_COUNTERS__;
  }

  // collectOrphanedLeadCards: empty fast path when no card has a dead parent
  const fiNoOrphan = client.getFleetIndexes(state, liveAgents, terms, env.focused);
  assert.deepEqual(
    cardsTreeMod.collectOrphanedLeadCards(fiNoOrphan.cards, state, terms, {
      idCtx,
      termsByCanonical: fiNoOrphan.termsByCanonical,
      t: env.theme,
    }),
    [],
  );

  // collectOrphanedLeadCards: resolves orphaned lead and picks latest run without sorting
  const orphanTerms = [
    { address: "box-b/t0", state: "finished", exit_code: 1, name: "old-lead", labels: { "team.lead": "1", "team.agent": "orchestrator", "team.project": "alpha" } },
    { address: "box-b/t2", state: "live", status: "working", name: "child-1", labels: { "team.agent": "coder", "team.parent": "box-b/t0", "team.project": "alpha" } },
  ];
  const orphanAgents = [{ address: "box-b/t2", status: "working", focused: false }];
  const orphanState = makeBaseState({
    identityContext: idCtx,
    identityStatus: "ready",
    runs: [
      { id: "r-old", agent: "orchestrator", machine: "core:core-remote", terminal: "core:core-remote/t0", status: "completed", started_at: "2026-12-01T08:00:00Z", repo: "/old" },
      { id: "r-new", agent: "orchestrator", machine: "core:core-remote", terminal: "core:core-remote/t0", status: "exited_unreported", started_at: "2026-12-05T12:00:00Z", repo: "/new" },
    ],
    agentProfiles: [
      { slug: "orchestrator", display_name: "Lead", role: "Orchestrator" },
      { slug: "coder", display_name: "Coder", role: "Implementer" },
    ],
  });
  env.terminals = orphanTerms;
  env.agents = orphanAgents;
  const fiOrphan = client.getFleetIndexes(orphanState, orphanAgents, orphanTerms, { agent: "box-b/t2" });
  const orphans = cardsTreeMod.collectOrphanedLeadCards(fiOrphan.cards, orphanState, orphanTerms, {
    idCtx,
    termsByCanonical: fiOrphan.termsByCanonical,
    t: env.theme,
  });
  assert.equal(orphans.length, 1);
  assert.equal(orphans[0].address, "box-b/t0");
  assert.equal(orphans[0].run?.id, "r-new");
  assert.equal(orphans[0].repo, "/new");
});

test("15. Overview paginates at DEFAULT_OVERVIEW_LIMIT (30), expands, resets, and resets on filter changes", () => {
  const env = resetHerdrTestEnv();
  const terms = [];
  const liveAgents = [];
  for (let i = 1; i <= 45; i += 1) {
    const addr = `t${i}`;
    terms.push({
      address: addr,
      state: "live",
      status: i <= 5 ? "working" : "idle",
      name: `agent-${i}`,
      cwd: "/work/repo",
      program: { key: "pi", name: "pi", agent: true, shell: false },
      labels: { "team.agent": "coder", "team.project": "alpha" },
    });
    liveAgents.push({ address: addr, status: i <= 5 ? "working" : "idle", focused: i === 1 });
  }
  env.machines = [{ name: null, layout: "ready" }];
  env.terminals = terms;
  env.agents = liveAgents;
  env.focused = { agent: "t1", terminal: "t1" };

  const state = makeBaseState({
    agentProfiles: [{ slug: "coder", display_name: "Coder", role: "Implementer" }],
  });
  const ovView = createView("panel", {}, state);
  ovView.overview.loadedOnce = true;

  const renderOv = () => renderWithGuard(env, () => overviewMod.renderOverview(ovView, env.createCx(), env.theme, state));
  const countCardRows = (tree) =>
    (findById(tree, "ov-summary-list-scroll")?._children || []).filter((c) => c?._id?.startsWith("ov-summary-row-")).length;

  let tree = renderOv();
  assertNonEchoTooltips(tree, "overview-pager");
  // 30 cards in 2-column grid = 15 rows
  assert.equal(countCardRows(tree), 15);
  assert.match(collectText(tree).join(" "), /45 agents/);
  assert.match(collectText(findById(tree, "ov-show-more")).join(""), /Show \+30 more \(15 remaining\)/);

  findById(tree, "ov-show-more")._handlers.click({}, env.createCx());
  tree = renderOv();
  // 45 cards in 2-column grid = 23 rows
  assert.equal(countCardRows(tree), 23);
  assert.ok(findById(tree, "ov-reset-limit"));

  findById(tree, "ov-reset-limit")._handlers.click({}, env.createCx());
  assert.equal(ovView.overview.displayLimit, overviewMod.DEFAULT_OVERVIEW_LIMIT);
  tree = renderOv();
  assert.equal(countCardRows(tree), 15);

  // Expanding then switching status filter resets displayLimit back to 30
  findById(tree, "ov-show-more")._handlers.click({}, env.createCx());
  assert.equal(ovView.overview.displayLimit, overviewMod.DEFAULT_OVERVIEW_LIMIT * 2);
  findById(tree, "ov-filter-working")._handlers.click({}, env.createCx());
  assert.equal(ovView.overview.displayLimit, overviewMod.DEFAULT_OVERVIEW_LIMIT);
});

test("16. FFI call-count & GPUI node-budget gate across all 12 views at live fleet scale + Inbox Ask Me pagination", () => {
  const env = resetHerdrTestEnv();
  const idCtx = helpersMod.buildIdentityContext(
    { core: { id: "core-local", name: "win-desktop" } },
    { machines: [{ id: "core-remote", name: "dev-box", state: "connected" }] },
  );
  const nowIso = new Date().toISOString();
  const terms = [];
  const liveAgents = [];
  const spacesList = [];
  const panesList = [];
  const runs = [];
  const beads = [];
  const assignments = [];
  const messages = [];
  const handoffs = [];
  const runEvents = [];
  const copilotProposals = [];

  for (let s = 0; s < 32; s += 1) {
    const tabs = [];
    for (let tb = 0; tb < (s < 20 ? 2 : 1); tb += 1) {
      tabs.push({ id: `dev-box/tb${s}_${tb}`, index: tb, name: `tab-${s}-${tb}`, named: tb === 0 });
    }
    spacesList.push({ id: `dev-box/sp${s}`, name: `space-${s}`, named: true, machine: "dev-box", tabs });
  }
  for (let i = 0; i < 98; i += 1) {
    const addr = i < 2 ? `t${i}` : `dev-box/t${i}`;
    const spIdx = i % 32;
    const tabId = spacesList[spIdx].tabs[0].id;
    const isLead = i % 15 === 0;
    terms.push({
      address: addr,
      state: i < 85 ? "live" : "finished",
      status: i % 5 === 0 ? "working" : "idle",
      name: `agent-${i}`,
      cwd: `/home/user/work/repo-${i % 8}`,
      turn: i % 20,
      started_at: nowIso,
      space: spacesList[spIdx].id,
      tab: tabId,
      program: { key: "pi", name: "pi", agent: true, shell: false },
      labels: {
        "team.agent": isLead ? "orchestrator" : "coder",
        "team.project": `proj-${i % 4}`,
        ...(isLead ? { "team.lead": "1" } : { "team.parent": `dev-box/t${Math.floor(i / 15) * 15}`, "team.bead": `proj-${i}` }),
      },
    });
    if (i < 85) {
      liveAgents.push({ address: addr, status: i % 5 === 0 ? "working" : "idle", focused: i === 1, space: spacesList[spIdx].id, tab: tabId });
    }
    if (i < 52) panesList.push({ pane: `p${i}`, tab: tabId, terminal: addr });
  }
  for (let i = 0; i < 59; i += 1) {
    terms.push({
      address: i < 3 ? `sh${i}` : `dev-box/sh${i}`,
      state: i < 47 ? "live" : "finished",
      status: "idle",
      name: `shell-${i}`,
      cwd: `/home/user/work/repo-${i % 8}`,
      space: spacesList[i % 32].id,
      program: { key: "bash", name: "bash", agent: false, shell: true },
      labels: i % 3 === 0 ? { "team.shell": "1", "team.parent": `dev-box/t${(i % 20) + 1}` } : {},
    });
  }
  for (let i = 0; i < 250; i += 1) {
    const bid = `proj-${i}`;
    let status = "closed";
    let col = "Done";
    const labels = [`project:proj-${i % 4}`];
    if (i < 16) { status = "open"; col = "Awaiting merge"; labels.push("stage:review"); }
    else if (i < 19) { status = "in_progress"; col = "In Progress"; }
    else if (i < 35) { status = "open"; col = "Needs You"; labels.push("stage:needs-human"); }
    beads.push({ id: bid, title: `Bead ${i}`, status, priority: i % 4, labels, updated_at: nowIso });
    assignments.push({ bead_id: bid, owner: "coder", column: col, terminal: `core:core-remote/t${i % 98}`, terminal_live: i >= 16 && i < 19, run_id: `run-${i % 180}` });
  }
  for (let i = 0; i < 180; i += 1) {
    const status = i < 16 ? "completed" : (i < 19 ? "running" : (i < 130 ? "exited_unreported" : "running"));
    runs.push({
      id: `run-${i}`,
      bead_id: i < 22 ? `proj-${i}` : "",
      agent: "coder",
      project: `proj-${i % 4}`,
      machine: "core:core-remote",
      terminal: `core:core-remote/t${i % 98}`,
      lead_addr: "core:core-remote/t0",
      status,
      branch: i < 16 ? `bead/proj-${i}` : "",
      worktree: i < 16 ? `/work/wt-${i}` : "",
      started_at: nowIso,
      ended_at: status === "running" ? null : nowIso,
    });
  }
  for (let i = 0; i < 120; i += 1) {
    messages.push({
      id: `m-${i}`,
      from_addr: "core:core-remote/t0",
      to_addr: `core:core-remote/t${(i % 80) + 1}`,
      bead_id: `proj-${i % 80}`,
      run_id: `run-${i % 80}`,
      body: `Status update ${i}: completed tests and verified output.`,
      kind: i % 2 === 0 ? "report" : "dispatch",
      status: i === 0 ? "queued" : (i < 4 ? "failed" : "delivered"),
      last_error: i > 0 && i < 4 ? "delivery timeout" : "",
      created_at: nowIso,
    });
    handoffs.push({ id: `h-${i}`, bead_id: `proj-${i % 80}`, run_id: `run-${i % 80}`, agent: "coder", outcome: "review", summary: `Summary ${i}`, created_at: nowIso });
  }
  for (let i = 0; i < 10; i += 1) {
    copilotProposals.push({
      id: `cp-${i}`,
      kind: "context_rule",
      status: i < 5 ? "pending" : "dismissed",
      title: `Rule ${i}`,
      summary: `Proposal ${i}`,
      payload: { name: `rule-${i}`, body: `Body ${i}` },
      created_at: nowIso,
    });
  }

  const ffiCounts = {};
  const spyProp = (prop, initial) => {
    let val = initial;
    Object.defineProperty(env, prop, {
      configurable: true,
      get() {
        ffiCounts[prop] = (ffiCounts[prop] || 0) + 1;
        return val;
      },
      set(v) { val = v; },
    });
  };
  spyProp("terminals", terms);
  spyProp("agents", liveAgents);
  spyProp("spaces", spacesList);
  spyProp("panes", panesList);
  spyProp("machines", [{ name: null, layout: "ready" }, { name: "dev-box", layout: "ready" }]);
  spyProp("focused", { agent: "dev-box/t1", terminal: "dev-box/t1" });
  herdrApi.setShared("team.selected_terminal", "dev-box/t1");

  const state = makeBaseState({
    identityContext: idCtx,
    identityStatus: "ready",
    beads,
    readyIds: new Set(),
    runs,
    assignments,
    messages,
    handoffs,
    runEvents,
    copilotProposals,
    agentProfiles: [
      { slug: "orchestrator", display_name: "Lead", role: "Orchestrator", harness: "pi" },
      { slug: "coder", display_name: "Coder", role: "Implementer", harness: "pi" },
    ],
    hubFeatures: ["context_rules", "webhooks", "activity", "assignments", "leases", "run_events", "shepherd_copilot", "merge_queue"],
  });

  const client = new clientMod.TeamClient();
  const cx = env.createCx();
  const sidebarView = createView("sidebar", {}, state, client);
  const roomHeaderView = createView("room-header", {}, state, client);
  const roomComposerView = createView("room-composer", {}, state, client);
  const roomDrawerView = createView("room-drawer", {}, state, client);
  const panelView = createView("panel", {}, state, client);
  panelView.overview.loadedOnce = true;
  const shellsListView = createView("shells-list", {}, state, client);
  const shellsHeaderView = createView("shells-header", {}, state, client);

  const countNodes = (el) => {
    if (!el || typeof el !== "object") return 0;
    let total = 1;
    if (Array.isArray(el._children)) {
      for (const ch of el._children) total += countNodes(ch);
    }
    return total;
  };
  const assertViewBudget = (label, maxNodes, fn) => {
    for (const k of Object.keys(ffiCounts)) ffiCounts[k] = 0;
    client._fleetIndexesCache = null;
    const tree = fn();
    for (const prop of ["terminals", "agents", "spaces", "panes", "machines", "focused"]) {
      const n = ffiCounts[prop] || 0;
      assert.ok(n <= 1, `${label}: expected <= 1 ${prop}() FFI call per render, got ${n}`);
    }
    const nodes = countNodes(tree);
    assert.ok(nodes > 0, `${label}: expected non-empty GPUI tree`);
    assert.ok(nodes <= maxNodes, `${label}: GPUI node count ${nodes} exceeded budget ${maxNodes}`);
    return tree;
  };

  assertViewBudget("renderRoomHeader", 100, () => roomMod.renderRoomHeader(roomHeaderView, cx, env.theme, state));
  assertViewBudget("renderRoomComposer", 80, () => roomMod.renderRoomComposer(roomComposerView, cx, env.theme, state));
  assertViewBudget("renderRoomDrawer", 100, () => roomMod.renderRoomDrawer(roomDrawerView, cx, env.theme, state));
  const sbFlatTree = assertViewBudget("renderSidebar(flat)", 700, () => sidebarMod.renderSidebar(sidebarView, cx, env.theme, state));
  herdrApi.setShared("team.sidebarGroupBySpace", true);
  assertViewBudget("renderSidebar(bySpace)", 800, () => sidebarMod.renderSidebar(sidebarView, cx, env.theme, state));
  herdrApi.setShared("team.sidebarGroupBySpace", false);
  assertViewBudget("renderBoard", 1250, () => boardMod.renderBoard(panelView, cx, env.theme, state));
  const inboxTree = assertViewBudget("renderInbox", 850, () => inboxMod.renderInbox(panelView, cx, env.theme, state));
  assertViewBudget("renderOverview", 1250, () => overviewMod.renderOverview(panelView, cx, env.theme, state));
  assertViewBudget("renderTemps", 600, () => tempsMod.renderTemps(panelView, cx, env.theme, state));
  assertViewBudget("renderMemory", 120, () => memoryMod.renderMemory(panelView, cx, env.theme, state));
  assertViewBudget("renderTimeline", 150, () => timelineViewMod.renderTimeline(panelView, cx, env.theme, state));
  assertViewBudget("renderShellsList", 700, () => shellsListMod.renderShellsList(shellsListView, cx, env.theme, state));
  assertViewBudget("renderShellsHeader", 80, () => shellsHeaderMod.renderShellsHeader(shellsHeaderView, cx, env.theme, state));

  // Verify Inbox Ask Me pagination caps at DEFAULT_QUEUE_LIMIT (15), expands, and resets on filter switch
  assert.ok(findById(sbFlatTree, "team-sidebar-show-more"), "expected Sidebar pagination pager on 85-agent fleet");
  const countQueueItems = (tree) =>
    (findById(tree, "inbox-ask-scroll")?._children || []).filter((c) => c?._id?.startsWith("inbox-queue-item-")).length;
  assert.equal(countQueueItems(inboxTree), inboxMod.DEFAULT_QUEUE_LIMIT);
  const showMore = findById(inboxTree, "inbox-queue-show-more");
  assert.ok(showMore, "expected #inbox-queue-show-more when attention items exceed DEFAULT_QUEUE_LIMIT");
  showMore._handlers.click({}, cx);
  const expandedTree = inboxMod.renderInbox(panelView, cx, env.theme, state);
  assert.ok(countQueueItems(expandedTree) > inboxMod.DEFAULT_QUEUE_LIMIT, "Show more should expand visible Ask Me items");
  assert.ok(findById(expandedTree, "inbox-queue-reset-limit"), "expected Top 15 reset button after expanding");
  findById(expandedTree, "inbox-queue-filter-fleet")._handlers.click({}, cx);
  assert.equal(panelView.inbox.queueLimit, inboxMod.DEFAULT_QUEUE_LIMIT);
});

test("17. reviewCtx and getAttentionItems survive turn/working ticks via staticIdx cache, and Collapse/Expand teams hides nested workers", () => {
  const env = resetHerdrTestEnv();
  const idCtx = helpersMod.buildIdentityContext(
    { core: { id: "core-local", name: "local-box" } },
    { machines: [{ id: "core-remote", name: "box-b", state: "connected" }] },
  );
  const terms = [
    {
      address: "box-b/t0",
      state: "live",
      status: "idle",
      turn: 1,
      name: "lead-1",
      program: { key: "pi", name: "pi", agent: true },
      labels: { "team.lead": "1", "team.agent": "orchestrator", "team.project": "alpha" },
    },
    {
      address: "box-b/t1",
      state: "live",
      status: "working",
      turn: 2,
      name: "worker-1",
      program: { key: "pi", name: "pi", agent: true },
      labels: { "team.agent": "coder", "team.parent": "box-b/t0", "team.bead": "bd-1", "team.project": "alpha" },
    },
    {
      address: "box-b/t2",
      state: "live",
      status: "idle",
      turn: 3,
      name: "worker-2",
      program: { key: "pi", name: "pi", agent: true },
      labels: { "team.agent": "coder", "team.parent": "box-b/t0", "team.bead": "bd-2", "team.project": "alpha" },
    },
  ];
  const liveAgents = [
    { address: "box-b/t0", status: "idle", focused: true },
    { address: "box-b/t1", status: "working", focused: false },
    { address: "box-b/t2", status: "idle", focused: false },
  ];
  env.machines = [{ name: null, layout: "ready" }, { name: "box-b", layout: "ready" }];
  env.terminals = terms;
  env.agents = liveAgents;
  env.focused = { agent: "box-b/t0", terminal: "box-b/t0" };

  const state = makeBaseState({
    identityContext: idCtx,
    identityStatus: "ready",
    beads: [
      { id: "bd-1", title: "Review task", status: "open", priority: 1, labels: ["project:alpha", "stage:review"] },
      { id: "bd-2", title: "Active task", status: "in_progress", priority: 2, labels: ["project:alpha"] },
    ],
    runs: [
      { id: "r-1", bead_id: "bd-1", agent: "coder", project: "alpha", machine: "core:core-remote", terminal: "core:core-remote/t1", lead_addr: "core:core-remote/t0", status: "completed" },
    ],
    agentProfiles: [
      { slug: "orchestrator", display_name: "Lead", role: "Orchestrator" },
      { slug: "coder", display_name: "Coder", role: "Implementer" },
    ],
  });

  const client = new clientMod.TeamClient();
  const sbView = createView("sidebar", {}, state, client);
  const cx = env.createCx();

  globalThis.__HERDR_PERF_COUNTERS__ = {};
  try {
    let tree = sidebarMod.renderSidebar(sbView, cx, env.theme, state);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildReviewOwnershipContext, 1);

    // Turn++ and working->idle tick MUST NOT recompute reviewCtx
    terms[1].turn = 9;
    terms[1].status = "idle";
    liveAgents[1].status = "idle";
    sidebarMod.renderSidebar(sbView, cx, env.theme, state);
    assert.equal(
      globalThis.__HERDR_PERF_COUNTERS__.buildReviewOwnershipContext,
      1,
      "turn/working tick must reuse cached reviewCtx on staticIdx",
    );

    // Terminal exiting invalidates reviewTermSig and recomputes reviewCtx
    terms[0].state = "finished";
    sidebarMod.renderSidebar(sbView, cx, env.theme, state);
    assert.equal(
      globalThis.__HERDR_PERF_COUNTERS__.buildReviewOwnershipContext,
      2,
      "lead exit must invalidate cached reviewCtx",
    );
    terms[0].state = "live";

    // Collapse teams button collapses all leads and skips rendering nested worker cards
    tree = sidebarMod.renderSidebar(sbView, cx, env.theme, state);
    assert.ok(findById(tree, "team-agent-card-box-b/t1"), "worker visible before collapsing");
    const collapseBtn = findById(tree, "team-collapse-all-leads");
    assert.ok(collapseBtn, "expected #team-collapse-all-leads pill when leads have children");
    assert.match(collectText(collapseBtn).join(""), /Collapse teams/);
    collapseBtn._handlers.click({}, cx);

    tree = sidebarMod.renderSidebar(sbView, cx, env.theme, state);
    assert.equal(findById(tree, "team-agent-card-box-b/t1"), null, "collapsed worker must not render");
    assert.equal(findById(tree, "team-agent-card-box-b/t2"), null, "collapsed worker must not render");
    const expandBtn = findById(tree, "team-collapse-all-leads");
    assert.match(collectText(expandBtn).join(""), /Expand teams/);
    expandBtn._handlers.click({}, cx);

    tree = sidebarMod.renderSidebar(sbView, cx, env.theme, state);
    assert.ok(findById(tree, "team-agent-card-box-b/t1"), "worker restored after Expand teams");
  } finally {
    delete globalThis.__HERDR_PERF_COUNTERS__;
  }
});
