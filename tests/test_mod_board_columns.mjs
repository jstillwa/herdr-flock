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
  assertVisitedTooltips,
} from "./_mod_test_helpers.mjs";

test("15. isBeadArchived + renderBoard hides archived closed beads by default, shows Archived (N), reveals when toggled, and Archive done archives only unarchived closed beads", async () => {
  assert.equal(helpersMod.isBeadArchived(null), false);
  assert.equal(helpersMod.isBeadArchived({ id: "b1", labels: [] }), false);
  assert.equal(helpersMod.isBeadArchived({ id: "b2", labels: ["review", "archived"] }), true);

  const env = resetHerdrTestEnv();
  const state = makeBaseState({
    readyIds: new Set(["b-ready"]),
    beads: [
      { id: "b-ready", title: "Ready task", status: "open", priority: 2, labels: [] },
      { id: "b-done-1", title: "Active done 1", status: "closed", priority: 2, labels: [], updated_at: "2026-04-02T10:00:00Z" },
      { id: "b-done-2", title: "Active done 2", status: "closed", priority: 1, labels: ["review"], updated_at: "2026-04-02T09:00:00Z" },
      { id: "b-arch-1", title: "Archived done 1", status: "closed", priority: 2, labels: ["archived"], updated_at: "2026-04-01T08:00:00Z" },
      { id: "b-arch-2", title: "Archived done 2", status: "closed", priority: 3, labels: ["archived"], updated_at: "2026-04-01T07:00:00Z" },
    ],
  });

  const panelView = createView("panel", {}, state);
  const treeDefault = renderWithGuard(env, () =>
    boardMod.renderBoard(panelView, env.createCx(), env.theme, state),
  );

  // Archived closed beads hidden by default; active done visible
  assert.ok(findById(treeDefault, "board-card-b-ready"));
  assert.ok(findById(treeDefault, "board-card-b-done-1"));
  assert.ok(findById(treeDefault, "board-card-b-done-2"));
  assert.equal(findById(treeDefault, "board-card-b-arch-1"), null);
  assert.equal(findById(treeDefault, "board-card-b-arch-2"), null);

  // Archived (2) toggle chip visible and toggles boardShowArchived
  const archivedChip = findById(treeDefault, "board-filter-archived");
  assert.ok(archivedChip, "expected board-filter-archived toggle chip");
  assert.ok(collectText(archivedChip).includes("Archived (2)"));
  archivedChip._handlers.click({}, env.createCx());
  assert.equal(panelView.board.showArchived, true);

  // When board.showArchived = true, archived closed beads appear with subtle 'archived' chip
  const treeRevealed = renderWithGuard(env, () =>
    boardMod.renderBoard(panelView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(treeRevealed, "board-card-b-arch-1"));
  assert.ok(findById(treeRevealed, "board-card-b-arch-2"));
  assert.ok(findById(treeRevealed, "board-card-b-arch-1-chip-archived"));

  // Archive done button archives ONLY unarchived closed beads (b-done-1, b-done-2)
  const archivedBatchCalls = [];
  panelView.client.archiveBeads = async (ids) => {
    archivedBatchCalls.push([...ids]);
    return { archived: ids.length, errors: [] };
  };
  const archiveDoneBtn = findById(treeRevealed, "board-btn-archive-done");
  assert.ok(archiveDoneBtn, "expected board-btn-archive-done button in Done header");
  assert.ok(collectText(archiveDoneBtn).join(" ").includes("Archive done (2)"));
  archiveDoneBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();

  assert.equal(archivedBatchCalls.length, 1);
  assert.deepEqual(archivedBatchCalls[0].sort(), ["b-done-1", "b-done-2"]);
  assert.equal(panelView.board.archiving, false);
  assert.equal(env.notifyCalls.length, 1);
  assert.equal(env.notifyCalls[0].level, "success");

  // List mode also shows toolbar Archive done button
  panelView.board.viewMode = "list";
  const listTree = renderWithGuard(env, () =>
    boardMod.renderBoard(panelView, env.createCx(), env.theme, state),
  );
  const listArchiveBtn = findById(listTree, "board-toolbar-archive-done");
  assert.ok(listArchiveBtn, "expected board-toolbar-archive-done in List mode");
  assert.ok(collectText(listArchiveBtn).join(" ").includes("Archive done (2)"));

  // Verify TeamClient.archiveBeads batches in groups of 6 and deleteBead sends exact v1.3.4 payload
  const client = new clientMod.TeamClient();
  client.configLoaded = true;
  client.bdToken = "tok";
  let maxInFlight = 0;
  let curInFlight = 0;
  const fetchCalls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    curInFlight += 1;
    if (curInFlight > maxInFlight) maxInFlight = curInFlight;
    fetchCalls.push({ url, method: init.method, body: JSON.parse(init.body) });
    await Promise.resolve();
    curInFlight -= 1;
    return { ok: true, status: 200, text: async () => "{}" };
  };
  try {
    const batchRes = await client.archiveBeads(["b1", "b2", "b3", "b4", "b5", "b6", "b7", "b8", "b8"]);
    assert.equal(batchRes.archived, 8);
    assert.deepEqual(batchRes.errors, []);
    assert.ok(maxInFlight <= 6, `expected max concurrency <= 6, got ${maxInFlight}`);
    assert.equal(fetchCalls.length, 8);

    fetchCalls.length = 0;
    await client.deleteBead("b-del");
    assert.equal(fetchCalls.length, 1);
    assert.ok(fetchCalls[0].url.endsWith("/v0/beads/issues:delete"));
    assert.equal(fetchCalls[0].method, "POST");
    assert.deepEqual(fetchCalls[0].body, {
      ids: ["b-del"],
      actor: "operator",
      force: true,
    });
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("16. renderBoard attaches right-click on_mouse_down('right') on BOTH Kanban cards and List rows", () => {
  const env = resetHerdrTestEnv({
    terminals: [
      { address: "dev-box-01/t201", state: "live", status: "working", labels: { "team.bead": "b-prog" } },
    ],
  });
  const state = makeBaseState({
    readyIds: new Set(["b-ready"]),
    beads: [
      { id: "b-ready", title: "Ready card", status: "open", priority: 2, labels: [], assignee: "" },
      { id: "b-prog", title: "Active card", status: "in_progress", priority: 1, labels: [], assignee: "coder" },
    ],
    runs: [
      { id: "run-201", bead_id: "b-prog", agent: "coder", machine: "dev-box-01", terminal: "dev-box-01/t201", status: "running" },
    ],
  });

  const panelView = createView("panel", {}, state);

  // 16a. Kanban view
  panelView.board.viewMode = "board";
  const kanbanTree = renderWithGuard(env, () =>
    boardMod.renderBoard(panelView, env.createCx(), env.theme, state),
  );
  const kanbanCard = findById(kanbanTree, "board-card-b-prog");
  assert.ok(kanbanCard?._handlers?.["mouse_down:right"], "Kanban card missing right-click handler");
  const kCx = env.createCx();
  kanbanCard._handlers["mouse_down:right"]({}, kCx);
  assert.equal(kCx.stopped, true);
  assert.equal(env.openOverlayCalls.length, 1);
  assert.deepEqual(env.openOverlayCalls[0], {
    mod: "team",
    kind: "popup",
    at: "pointer",
    width: 256,
    height: 420,
    props: {
      role: "overlay",
      overlayKind: "bead-menu",
      bead: {
        id: "b-prog",
        title: "Active card",
        status: "in_progress",
        priority: 1,
        labels: [],
        assignee: "coder",
      },
      liveTermAddr: "dev-box-01/t201",
      column: "In Progress",
    },
  });

  // 16b. List view
  env.openOverlayCalls.length = 0;
  panelView.board.viewMode = "list";
  const listTree = renderWithGuard(env, () =>
    boardMod.renderBoard(panelView, env.createCx(), env.theme, state),
  );
  const listRow = findById(listTree, "board-list-row-b-ready");
  assert.ok(listRow?._handlers?.["mouse_down:right"], "List row missing right-click handler");
  const lCx = env.createCx();
  listRow._handlers["mouse_down:right"]({}, lCx);
  assert.equal(lCx.stopped, true);
  assert.equal(env.openOverlayCalls.length, 1);
  assert.deepEqual(env.openOverlayCalls[0], {
    mod: "team",
    kind: "popup",
    at: "pointer",
    width: 256,
    height: 420,
    props: {
      role: "overlay",
      overlayKind: "bead-menu",
      bead: {
        id: "b-ready",
        title: "Ready card",
        status: "open",
        priority: 2,
        labels: [],
        assignee: "",
      },
      liveTermAddr: "",
      column: "Ready",
    },
  });
});

test("61. renderBoard shows filtered Done counts, excludes closed from Asks me, renames Backlog column, adds header tooltips, and renders Needs You chips", () => {
  const env = resetHerdrTestEnv({
    agents: [
      { address: "local/t-prompt", status: "blocked" },
    ],
    terminals: [
      { address: "local/t-prompt", state: "live", status: "blocked", labels: { "team.bead": "b-prompt" } },
      { address: "local/t-run", state: "live", status: "working", labels: { "team.bead": "b-running-review" } },
    ],
  });

  const doneBeads = [];
  for (let i = 0; i < 55; i += 1) {
    doneBeads.push({
      id: `b-done-${String(i).padStart(2, "0")}`,
      title: `Done ${i}`,
      status: "closed",
      assignee: i < 2 ? "alice" : "bob",
      labels: i === 0 ? ["stage:review", "stage:failed"] : [],
      updated_at: `2026-04-02T00:${String(i).padStart(2, "0")}:00Z`,
    });
  }

  const state = makeBaseState({
    readyIds: new Set(["b-ready"]),
    beads: [
      ...doneBeads,
      { id: "b-closed-q", title: "Closed with question", status: "closed", labels: ["needs-human", "review"], assignee: "alice" },
      { id: "b-prompt", title: "Blocked at terminal prompt", status: "blocked", labels: [] },
      { id: "b-question", title: "Needs human answer", status: "in_progress", labels: ["stage:needs-human"] },
      { id: "b-failed", title: "Crashed worker", status: "in_progress", assignee: "human", labels: ["stage:failed"] },
      { id: "b-stalled", title: "Launch stalled worker", status: "open", labels: [] },
      { id: "b-review", title: "Ready for review", status: "in_progress", assignee: "human", labels: ["stage:review"] },
      { id: "b-agent-review", title: "Agent review", status: "in_progress", labels: ["stage:review"] },
      { id: "b-running-review", title: "Re-running after review", status: "in_progress", labels: ["stage:review"] },
      { id: "b-ready", title: "Ready task", status: "open", labels: [] },
      { id: "b-backlog", title: "Blocked by deps", status: "open", labels: [] },
    ],
    questions: [
      { id: "q-closed", bead_id: "b-closed-q", status: "open" },
      { id: "q-open", bead_id: "b-prompt", status: "open" },
    ],
    runs: [
      { id: "r-stall", bead_id: "b-stalled", agent: "coder", lead_addr: "human", status: "launch_stalled", started_at: "2026-04-03T00:00:00Z" },
      { id: "r-fail", bead_id: "b-failed", agent: "coder", lead_addr: "human", status: "exited_unreported", started_at: "2026-04-03T00:01:00Z" },
      { id: "r-run", bead_id: "b-running-review", agent: "coder", status: "running", started_at: "2026-04-03T00:02:00Z" },
    ],
  });

  const view = createView("panel", {}, state);
  const treeAll = renderWithGuard(env, () =>
    boardMod.renderBoard(view, env.createCx(), env.theme, state),
  );

  // Column renamed from Review to Awaiting merge and Waiting (Deps) to Backlog / Blocked by deps, with all 6 headers having rule tooltips
  assert.equal(findById(treeAll, "board-col-Waiting (Deps)"), null);
  assert.equal(findById(treeAll, "board-col-Review"), null);
  assert.equal(findById(treeAll, "board-stat-Review"), null);
  assert.ok(findById(treeAll, "board-stat-Awaiting merge"));
  assert.ok(collectText(findById(treeAll, "board-stat-Awaiting merge")).join(" ").includes("Awaiting merge"));
  for (const col of [
    "Ready",
    "In Progress",
    "Awaiting merge",
    "Needs You",
    "Backlog / Blocked by deps",
    "Done",
  ]) {
    assert.ok(findById(treeAll, `board-col-${col}`), `missing column ${col}`);
    const hdr = findById(treeAll, `board-col-hdr-${col}`);
    assert.ok(hdr, `missing header for ${col}`);
    const tip = hdr._calls.find(([m]) => m === "tooltip")?.[1]?.[0] || "";
    assert.ok(tip.length > 20, `expected rule tooltip on ${col} header, got ${JSON.stringify(tip)}`);
  }
  assert.ok(findById(findById(treeAll, "board-col-Backlog / Blocked by deps"), "board-card-b-backlog"));

  // Classifier precedence in rendered columns:
  // b-running-review (live running + stage:review) -> In Progress; b-review (no live running) -> Awaiting merge
  assert.ok(findById(findById(treeAll, "board-col-In Progress"), "board-card-b-running-review"));
  assert.ok(findById(findById(treeAll, "board-col-Awaiting merge"), "board-card-b-review"));
  assert.equal(
    collectText(findById(findById(treeAll, "board-card-b-review"), "board-card-b-review-chip-waits_on")).join(""),
    "waits on: you",
  );

  // Needs You chips: Prompt, Question, Failed, Stalled
  const promptCard = findById(treeAll, "board-card-b-prompt");
  assert.ok(findById(promptCard, "board-card-b-prompt-chip-prompt"));
  assert.equal(collectText(findById(promptCard, "board-card-b-prompt-chip-prompt")).join(""), "Prompt");
  assert.ok(findById(promptCard, "board-card-b-prompt-chip-question"));
  assert.equal(collectText(findById(promptCard, "board-card-b-prompt-chip-question")).join(""), "Question");
  const questionCard = findById(treeAll, "board-card-b-question");
  assert.ok(findById(questionCard, "board-card-b-question-chip-question"));
  const failedCard = findById(treeAll, "board-card-b-failed");
  assert.ok(findById(failedCard, "board-card-b-failed-chip-failed"));
  assert.equal(collectText(findById(failedCard, "board-card-b-failed-chip-failed")).join(""), "Failed");
  const stalledCard = findById(treeAll, "board-card-b-stalled");
  assert.ok(findById(stalledCard, "board-card-b-stalled-chip-stalled"));
  assert.equal(collectText(findById(stalledCard, "board-card-b-stalled-chip-stalled")).join(""), "Stalled");

  // Unfiltered Done badge shows "50+" when > 50 visible Done beads exist
  assert.equal(collectText(findById(treeAll, "board-col-badge-Done")).join(""), "50+");

  // Filtered Done badge uses filtered count ("2" for assignee:alice, not "50+")
  view.board.filter = "assignee:alice";
  const treeAlice = renderWithGuard(env, () =>
    boardMod.renderBoard(view, env.createCx(), env.theme, state),
  );
  // 2 from doneBeads + b-closed-q = 3 closed beads for alice
  assert.equal(collectText(findById(treeAlice, "board-col-badge-Done")).join(""), "3");

  // Asks me filter excludes closed beads (even with stage:review, stage:failed, needs-human, open question)
  // and shows "0" in Done badge!
  view.board.filter = "asks_me";
  const treeAsks = renderWithGuard(env, () =>
    boardMod.renderBoard(view, env.createCx(), env.theme, state),
  );
  assert.equal(collectText(findById(treeAsks, "board-col-badge-Done")).join(""), "0");
  assert.equal(findById(treeAsks, "board-card-b-closed-q"), null);
  assert.equal(findById(treeAsks, "board-card-b-done-00"), null);
  assert.equal(findById(treeAsks, "board-card-b-running-review"), null);
  assert.equal(findById(treeAsks, "board-card-b-agent-review"), null);
  assert.ok(findById(treeAsks, "board-card-b-question"));
  assert.ok(findById(treeAsks, "board-card-b-failed"));
  assert.ok(findById(treeAsks, "board-card-b-stalled"));
  assert.ok(findById(treeAsks, "board-card-b-review"));
  assert.ok(findById(treeAsks, "board-card-b-prompt"));

  // List view uses Backlog / Blocked by deps and Awaiting merge labels
  view.board.filter = "all";
  view.board.viewMode = "list";
  const treeList = renderWithGuard(env, () =>
    boardMod.renderBoard(view, env.createCx(), env.theme, state),
  );
  const backlogRow = findById(treeList, "board-list-row-b-backlog");
  assert.ok(backlogRow);
  assert.ok(collectText(backlogRow).includes("Backlog / Blocked by deps"));
  const reviewRow = findById(treeList, "board-list-row-b-review");
  assert.ok(reviewRow);
  assert.ok(collectText(reviewRow).includes("Awaiting merge"));
  assert.equal(collectText(findById(reviewRow, "board-list-b-review-chip-waits_on")).join(""), "waits on: you");
});

test("66. Board Awaiting merge waits-on chip resolves lead_addr, unknown fallback, and Needs You precedence", () => {
  const env = resetHerdrTestEnv({
    terminals: [
      {
        address: "t1g",
        state: "live",
        status: "idle",
        labels: { "team.agent": "planner", "team.title": "Floor Lead", "team.lead": "1" },
      },
      {
        address: "t-run",
        state: "live",
        status: "working",
        labels: { "team.bead": "b-running-review" },
      },
    ],
  });

  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("remote-box"),
    agentProfiles: [{ slug: "planner", display_name: "Floor Lead", role: "Orchestrator" }],
    beads: [
      { id: "b-lead-agent", title: "Merged by named lead", status: "in_progress", labels: ["stage:review"] },
      { id: "b-lead-term", title: "Merged by terminal id", status: "in_progress", labels: ["stage:review"] },
      { id: "b-lead-remote", title: "Merged by remote lead", status: "in_progress", labels: ["stage:review"] },
      { id: "b-lead-unknown", title: "Merged without lead_addr", status: "in_progress", labels: ["stage:review"] },
      { id: "b-lead-human-addr", title: "Human-spawned review bead", status: "in_progress", labels: ["stage:review"] },
      { id: "b-needs-and-review", title: "Review + needs-human", status: "in_progress", labels: ["stage:review", "stage:needs-human"] },
      { id: "b-running-review", title: "Active rework with stale stage:review", status: "in_progress", labels: ["stage:review"] },
    ],
    runs: [
      {
        id: "r-agent",
        bead_id: "b-lead-agent",
        agent: "coder",
        machine: "core:A-local",
        terminal: "core:A-local/t10",
        lead_addr: "core:A-local/t1g",
        status: "completed",
        started_at: "2026-12-01T01:00:00Z",
      },
      {
        id: "r-term",
        bead_id: "b-lead-term",
        agent: "coder",
        machine: "core:A-local",
        terminal: "core:A-local/t11",
        lead_addr: "core:A-local/t99",
        status: "completed",
        started_at: "2026-12-01T02:00:00Z",
      },
      {
        id: "r-remote",
        bead_id: "b-lead-remote",
        agent: "coder",
        machine: "core:B-remote",
        terminal: "core:B-remote/t12",
        lead_addr: "core:B-remote/t5",
        status: "completed",
        started_at: "2026-12-01T03:00:00Z",
      },
      {
        id: "r-unknown",
        bead_id: "b-lead-unknown",
        agent: "coder",
        machine: "core:A-local",
        terminal: "core:A-local/t13",
        lead_addr: "",
        status: "completed",
        started_at: "2026-12-01T04:00:00Z",
      },
      {
        id: "r-human",
        bead_id: "b-lead-human-addr",
        agent: "coder",
        machine: "core:A-local",
        terminal: "core:A-local/t14",
        lead_addr: "human",
        status: "completed",
        started_at: "2026-12-01T05:00:00Z",
      },
      {
        id: "r-needs",
        bead_id: "b-needs-and-review",
        agent: "coder",
        machine: "core:A-local",
        terminal: "core:A-local/t15",
        lead_addr: "core:A-local/t1g",
        status: "completed",
        started_at: "2026-12-01T06:00:00Z",
      },
      {
        id: "r-run",
        bead_id: "b-running-review",
        agent: "coder",
        machine: "core:A-local",
        terminal: "core:A-local/t-run",
        lead_addr: "core:A-local/t1g",
        status: "running",
        started_at: "2026-12-01T07:00:00Z",
      },
    ],
  });

  const view = createView("panel", {}, state);
  const tree = renderWithGuard(env, () => boardMod.renderBoard(view, env.createCx(), env.theme, state));

  const awaitingCol = findById(tree, "board-col-Awaiting merge");
  assert.ok(awaitingCol, "expected Awaiting merge column");
  assert.equal(findById(tree, "board-col-Review"), null);

  // 1. Live lead terminal resolves to lead display name ("Floor Lead")
  assert.ok(findById(awaitingCol, "board-card-b-lead-agent"));
  assert.equal(
    collectText(findById(tree, "board-card-b-lead-agent-chip-waits_on")).join(""),
    "waits on: Floor Lead",
  );

  // 2. Local lead_addr without live terminal resolves to normalized terminal id ("t99")
  assert.ok(findById(awaitingCol, "board-card-b-lead-term"));
  assert.equal(
    collectText(findById(tree, "board-card-b-lead-term-chip-waits_on")).join(""),
    "waits on: t99",
  );

  // 3. Remote lead_addr resolves to alias/terminal ("remote-box/t5")
  assert.ok(findById(awaitingCol, "board-card-b-lead-remote"));
  assert.equal(
    collectText(findById(tree, "board-card-b-lead-remote-chip-waits_on")).join(""),
    "waits on: remote-box/t5",
  );

  // 4. Empty or "human" lead_addr in Awaiting merge resolves to "waits on: you"
  assert.equal(
    collectText(findById(tree, "board-card-b-lead-unknown-chip-waits_on")).join(""),
    "waits on: you",
  );
  assert.equal(
    collectText(findById(tree, "board-card-b-lead-human-addr-chip-waits_on")).join(""),
    "waits on: you",
  );

  // 5. stage:review + stage:needs-human routes to Needs You (winning precedence) and shows "waits on: you"
  const needsCol = findById(tree, "board-col-Needs You");
  assert.ok(findById(needsCol, "board-card-b-needs-and-review"));
  assert.equal(findById(awaitingCol, "board-card-b-needs-and-review"), null);
  assert.equal(
    collectText(findById(tree, "board-card-b-needs-and-review-chip-waits_on")).join(""),
    "waits on: you",
  );

  // 6. Live running run beats stage:review -> routes to In Progress (precedence unchanged)
  const inProgCol = findById(tree, "board-col-In Progress");
  assert.ok(findById(inProgCol, "board-card-b-running-review"));
  assert.equal(findById(awaitingCol, "board-card-b-running-review"), null);
  assert.equal(findById(tree, "board-card-b-running-review-chip-waits_on"), null);
});

test("80. Derived assignments in /snapshot align Board, Bead Detail, and Room Drawer owner and state", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: "box", layout: "ready" }],
    terminals: [
      {
        address: "t1",
        name: "coder",
        state: "live",
        status: "working",
        turn: 3,
        agent: "pi",
        cwd: "/tmp/repo",
        labels: { "team.agent": "coder" },
      },
    ],
    agents: [{ address: "t1", status: "working", focused: true }],
    focused: { agent: "t1", terminal: "t1" },
  });
  const idCtx = makeBaseIdentityCtx("box");
  env.hcImpl = async (args) => {
    if (args[0] === "server" && args[1] === "status") {
      return { code: 0, stdout: JSON.stringify({ core: { id: "A-local", name: "local" } }), stderr: "" };
    }
    if (args[0] === "machine" && args[1] === "ls") {
      return {
        code: 0,
        stdout: JSON.stringify([{ id: "box-core", name: "box", state: "connected" }]),
        stderr: "",
      };
    }
    return { code: 0, stdout: "{}", stderr: "" };
  };

  const prevFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.includes("/v0/beads/issues")) {
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({
          items: [
            {
              id: "bd-live",
              title: "Live terminal bead",
              status: "open",
              priority: 1,
              assignee: "stale-bd",
              labels: ["project:alpha"],
            },
            {
              id: "bd-remote",
              title: "Remote review bead",
              status: "in_progress",
              priority: 2,
              assignee: "",
              labels: ["project:alpha", "stage:review"],
            },
          ],
          has_more: false,
        }),
      };
    }
    if (u.includes("/v0/beads/ready")) {
      return { ok: true, status: 200, text: async () => JSON.stringify({ items: [{ id: "bd-live" }], has_more: false }) };
    }
    if (u.includes("/v0/beads/memories")) {
      return { ok: true, status: 200, text: async () => JSON.stringify({ items: [] }) };
    }
    if (u.includes("/v0/beads/context")) {
      return { ok: true, status: 200, text: async () => JSON.stringify({ project_id: "p1" }) };
    }
    if (u.includes("/snapshot")) {
      return {
        ok: true,
        status: 200,
        headers: { get: (k) => (k.toLowerCase() === "etag" ? '"rev-99"' : null) },
        text: async () => JSON.stringify({
          revision: 99,
          api_version: 1,
          features: ["snapshot", "context_rules", "webhooks", "activity", "agents_convert", "assignments"],
          identity_version: 1,
          hub_machine: "core:box-core",
          hub_display_name: "box",
          capabilities: [],
          runs: [],
          assignments: [
            {
              bead_id: "bd-live",
              project: "alpha",
              bead_status: "open",
              bd_assignee: "stale-bd",
              is_ready: true,
              has_open_children: false,
              run_id: "r-live",
              run_status: "running",
              run_agent: "coder",
              machine: "core:A-local",
              lead_addr: "core:A-local/t0",
              identity_state: "canonical",
              terminal: "core:A-local/t1",
              terminal_name: "coder",
              terminal_agent: "coder",
              terminal_state: "live",
              terminal_status: "working",
              terminal_turn: 3,
              terminal_live: true,
              owner: "coder",
              owner_source: "terminal",
              column: "In Progress",
              state: "working",
              drift: ["assignee_mismatch"],
            },
            {
              bead_id: "bd-remote",
              project: "alpha",
              bead_status: "in_progress",
              bd_assignee: "",
              is_ready: false,
              has_open_children: false,
              run_id: "r-remote",
              run_status: "completed",
              run_agent: "reviewer",
              machine: "core:box-core",
              lead_addr: "core:box-core/t0",
              identity_state: "canonical",
              terminal: "",
              terminal_name: "",
              terminal_agent: "",
              terminal_state: "",
              terminal_status: "",
              terminal_turn: 0,
              terminal_live: false,
              owner: "reviewer",
              owner_source: "run",
              column: "Awaiting merge",
              state: "awaiting_merge",
              drift: [],
            },
          ],
          messages: [],
          questions: [],
          automations: [],
          automation_runs: [],
          context_rules: [],
          webhooks: [],
          webhook_events: [],
          notes: [],
          teams: [],
          agents: [{ slug: "coder", name: "Coder", harness: "pi", model: "sonnet", role: "Worker" }],
          agent_state: [],
          settings: { hub_machine: "core:box-core" },
          activity: {},
        }),
      };
    }
    return { ok: false, status: 404, text: async () => "{}" };
  };

  try {
    const client = new clientMod.TeamClient();
    client.loadConfig = async () => {
      client.config = { bd_url: "http://127.0.0.1:8420", hub_url: "http://127.0.0.1:8421" };
      client.bdToken = "bd-tok";
      client.hubToken = "hub-tok";
      client.configLoaded = true;
      return client.config;
    };
    await client.refreshAll(true);
    const state = { ...client.snapshot(), identityContext: idCtx, identityStatus: "ready" };
    assert.equal(state.assignments.length, 2);

    // 1. Board Kanban & List render reconciled column and owner (not stale bd assignee)
    const panelView = createView("panel", {}, state);
    const boardTree = renderWithGuard(env, () => boardMod.renderBoard(panelView, env.createCx(), env.theme, state));
    const inProgCol = findById(boardTree, "board-col-In Progress");
    const awaitCol = findById(boardTree, "board-col-Awaiting merge");
    assert.ok(findById(inProgCol, "board-card-bd-live"), "bd-live must appear in In Progress from assignment");
    assert.ok(findById(awaitCol, "board-card-bd-remote"), "bd-remote must appear in Awaiting merge from assignment");
    const liveCardText = collectText(findById(inProgCol, "board-card-bd-live")).join(" ");
    assert.ok(liveCardText.includes("coder"), "card must show reconciled owner 'coder'");
    assert.ok(!liveCardText.includes("stale-bd"), "card must not show stale bd assignee");

    // Assignee filter uses reconciled owner
    panelView.board.filter = "assignee:coder";
    const filteredCoderTree = renderWithGuard(env, () => boardMod.renderBoard(panelView, env.createCx(), env.theme, state));
    assert.ok(findById(filteredCoderTree, "board-card-bd-live"));
    panelView.board.filter = "assignee:stale-bd";
    const filteredStaleTree = renderWithGuard(env, () => boardMod.renderBoard(panelView, env.createCx(), env.theme, state));
    assert.equal(findById(filteredStaleTree, "board-card-bd-live"), null);

    // 2. Bead Detail overlay shows reconciled state, owner, and bd drift badge
    env.props = { role: "overlay", overlay: "ov-bd-assign", overlayKind: "bead-detail", beadId: "bd-live" };
    const bdView = createView("overlay", env.props, state);
    const bdTree = renderWithGuard(env, () => panelsMod.renderOverlay(bdView, env.createCx(), env.theme, state));
    assert.equal(collectText(findById(bdTree, "ov-bead-state-badge")).join(""), "In Progress (working)");
    assert.equal(collectText(findById(bdTree, "ov-bead-owner-badge")).join(""), "owner: coder");
    assert.equal(collectText(findById(bdTree, "ov-bead-bd-assignee-badge")).join(""), "bd: stale-bd");

    // 3. Room Bead Drawer resolves beadId via assignment terminal join and shows same owner and state
    const drawerView = createView("room-drawer", {}, state);
    const drawerTree = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
    assert.equal(collectText(findById(drawerTree, "room-drawer-bead-state")).join(""), "In Progress (working)");
    assert.equal(collectText(findById(drawerTree, "room-drawer-bead-owner")).join(""), "owner: coder");
    await env.flushSpawns();
  } finally {
    globalThis.fetch = prevFetch;
  }
});
