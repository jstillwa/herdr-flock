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

test("17. renderBeadMenuOverlay applies optimistic updates immediately and closes popup, renderConfirmDeleteBeadOverlay awaits delete before closeOverlay, and Open Room routes through focusAgentInRoom", async () => {
  // 17a. Move to applies optimistic overlay, closes popup immediately, and clears overlay on resolve
  let resolveMove;
  const env = resetHerdrTestEnv({
    props: {
      role: "overlay",
      overlayKind: "bead-menu",
      overlay: "ov-bead-menu",
      bead: { id: "b-1", title: "Sample bead", status: "open", priority: 2, labels: [], assignee: "" },
      liveTermAddr: "dev-box-01/t300",
      column: "Ready",
    },
  });
  const state = makeBaseState({
    readyIds: new Set(["b-1"]),
    beads: [{ id: "b-1", title: "Sample bead", status: "open", priority: 2, labels: [], assignee: "" }],
  });
  const menuView = createView("overlay", env.props, state);
  const moveCalls = [];
  menuView.client.moveBeadToColumn = (bead, col) => {
    moveCalls.push({ id: bead.id, col });
    return new Promise((resolve) => {
      resolveMove = resolve;
    });
  };

  const menuTree = renderWithGuard(env, () =>
    panelsMod.renderOverlay(menuView, env.createCx(), env.theme, state),
  );
  const moveReviewBtn = findById(menuTree, "ov-bead-menu-move-review");
  assert.ok(moveReviewBtn?._handlers?.click, "expected Move to Awaiting merge handler");
  assert.equal(collectText(moveReviewBtn).join(""), "Awaiting merge");
  moveReviewBtn._handlers.click({}, env.createCx());
  assert.equal(env.closeOverlayCalls.length, 1, "optimistic bead-menu must close popup immediately");
  assert.equal(env.closeOverlayCalls[0].id, "ov-bead-menu");
  assert.equal(uiMod.hasPendingOverlay(menuView.client, "bead", "b-1"), true);
  // Board immediately shows b-1 in Awaiting merge while mutation is in flight
  const boardView = createView("panel", {}, state);
  boardView.client = menuView.client;
  const boardTreePending = renderWithGuard(env, () =>
    boardMod.renderBoard(boardView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(findById(boardTreePending, "board-col-Awaiting merge"), "board-card-b-1"));

  await Promise.resolve();
  await Promise.resolve();
  assert.deepEqual(moveCalls, [{ id: "b-1", col: "Awaiting merge" }]);

  resolveMove({ id: "b-1", title: "Sample bead", status: "in_progress", priority: 2, labels: ["stage:review"], assignee: "" });
  await env.flushSpawns();
  assert.equal(uiMod.hasPendingOverlay(menuView.client, "bead", "b-1"), false);
  assert.equal(state.beads[0].status, "in_progress");
  assert.deepEqual(state.beads[0].labels, ["stage:review"]);

  // 17b. Priority updates optimistically, closes immediately, and rolls back with error toast on failure
  let rejectPrio;
  const prioState = makeBaseState({
    beads: [{ id: "b-1", title: "Sample bead", status: "open", priority: 2, labels: [], assignee: "" }],
  });
  const envPrio = resetHerdrTestEnv({
    props: {
      role: "overlay",
      overlayKind: "bead-menu",
      overlay: "ov-bead-prio",
      bead: prioState.beads[0],
      liveTermAddr: "",
      column: "Ready",
    },
  });
  const prioView = createView("overlay", envPrio.props, prioState);
  const prioCalls = [];
  prioView.client.updateBead = (id, patch) => {
    prioCalls.push({ id, patch });
    return new Promise((_, reject) => {
      rejectPrio = reject;
    });
  };
  const prioTree = renderWithGuard(envPrio, () =>
    panelsMod.renderOverlay(prioView, envPrio.createCx(), envPrio.theme, prioState),
  );
  const prio0Btn = findById(prioTree, "ov-bead-menu-prio-0");
  assert.ok(prio0Btn?._handlers?.click);
  prio0Btn._handlers.click({}, envPrio.createCx());
  assert.equal(envPrio.closeOverlayCalls.length, 1);
  assert.equal(uiMod.hasPendingOverlay(prioView.client, "bead", "b-1"), true);
  await Promise.resolve();
  await Promise.resolve();
  assert.deepEqual(prioCalls, [{ id: "b-1", patch: { priority: 0 } }]);
  rejectPrio(new Error("priority write failed"));
  await envPrio.flushSpawns();
  assert.equal(uiMod.hasPendingOverlay(prioView.client, "bead", "b-1"), false);
  assert.equal(prioState.beads[0].priority, 2, "failed priority update must roll back");
  assert.equal(envPrio.notifyCalls.at(-1)?.level, "error");

  // 17c. Close & Archive on open bead closes menu immediately & runs closeBead + updateBead(+archived); Unarchive removes archived
  let resolveClose;
  let resolveArch;
  const archState = makeBaseState({
    beads: [{ id: "b-1", title: "Open bead", status: "open", priority: 2, labels: [], assignee: "" }],
  });
  const envArch = resetHerdrTestEnv({
    props: {
      role: "overlay",
      overlayKind: "bead-menu",
      overlay: "ov-bead-arch",
      bead: archState.beads[0],
      liveTermAddr: "",
      column: "Ready",
    },
  });
  const archView = createView("overlay", envArch.props, archState);
  const archEvents = [];
  archView.client.closeBead = (id) => {
    archEvents.push(`close:${id}`);
    return new Promise((resolve) => {
      resolveClose = resolve;
    });
  };
  archView.client.updateBead = (id, patch) => {
    archEvents.push(`archive:${id}:${(patch?.add_labels || []).join(",")}`);
    return new Promise((resolve) => {
      resolveArch = resolve;
    });
  };
  const archTree = renderWithGuard(envArch, () =>
    panelsMod.renderOverlay(archView, envArch.createCx(), envArch.theme, archState),
  );
  const archBtn = findById(archTree, "ov-bead-menu-archive");
  assert.ok(archBtn?._handlers?.click);
  assert.ok(collectText(archBtn).includes("Close & Archive"));
  archBtn._handlers.click({}, envArch.createCx());
  assert.equal(envArch.closeOverlayCalls.length, 1);
  assert.equal(uiMod.hasPendingOverlay(archView.client, "bead", "b-1"), true);
  await Promise.resolve();
  await Promise.resolve();
  assert.deepEqual(archEvents, ["close:b-1"]);
  resolveClose({});
  await Promise.resolve();
  await Promise.resolve();
  assert.deepEqual(archEvents, ["close:b-1", "archive:b-1:archived"]);
  resolveArch({ id: "b-1", title: "Open bead", status: "closed", priority: 2, labels: ["archived"], assignee: "" });
  await envArch.flushSpawns();
  assert.equal(uiMod.hasPendingOverlay(archView.client, "bead", "b-1"), false);
  assert.equal(archState.beads[0].status, "closed");
  assert.ok(archState.beads[0].labels.includes("archived"));

  // Unarchive
  let resolveUnarch;
  const archivedState = makeBaseState({
    beads: [{ id: "b-arch", title: "Archived bead", status: "closed", priority: 2, labels: ["archived"], assignee: "" }],
  });
  const envUnarch = resetHerdrTestEnv({
    props: {
      role: "overlay",
      overlayKind: "bead-menu",
      overlay: "ov-bead-unarch",
      bead: archivedState.beads[0],
      liveTermAddr: "",
      column: "Done",
    },
  });
  const unarchView = createView("overlay", envUnarch.props, archivedState);
  const unarchCalls = [];
  unarchView.client.unarchiveBead = (id) => {
    unarchCalls.push(id);
    return new Promise((resolve) => {
      resolveUnarch = resolve;
    });
  };
  const unarchTree = renderWithGuard(envUnarch, () =>
    panelsMod.renderOverlay(unarchView, envUnarch.createCx(), envUnarch.theme, archivedState),
  );
  const unarchBtn = findById(unarchTree, "ov-bead-menu-unarchive");
  assert.ok(unarchBtn?._handlers?.click);
  unarchBtn._handlers.click({}, envUnarch.createCx());
  assert.equal(envUnarch.closeOverlayCalls.length, 1);
  assert.equal(uiMod.hasPendingOverlay(unarchView.client, "bead", "b-arch"), true);
  await Promise.resolve();
  await Promise.resolve();
  assert.deepEqual(unarchCalls, ["b-arch"]);
  resolveUnarch({ id: "b-arch", title: "Archived bead", status: "closed", priority: 2, labels: [], assignee: "" });
  await envUnarch.flushSpawns();
  assert.equal(uiMod.hasPendingOverlay(unarchView.client, "bead", "b-arch"), false);
  assert.deepEqual(archivedState.beads[0].labels, []);

  // 17d. Open Room routes through focusAgentInRoom (layout.select strictly before agent.focus)
  const envRoom = resetHerdrTestEnv({
    props: {
      role: "overlay",
      overlayKind: "bead-menu",
      overlay: "ov-bead-room",
      bead: { id: "b-1", title: "Sample bead", status: "in_progress", priority: 2, labels: [], assignee: "coder" },
      liveTermAddr: "dev-box-01/t300",
      column: "In Progress",
    },
  });
  const roomMenuView = createView("overlay", envRoom.props, state);
  const roomMenuTree = renderWithGuard(envRoom, () =>
    panelsMod.renderOverlay(roomMenuView, envRoom.createCx(), envRoom.theme, state),
  );
  const openRoomBtn = findById(roomMenuTree, "ov-bead-menu-open-room");
  assert.ok(openRoomBtn?._handlers?.click);
  openRoomBtn._handlers.click({}, envRoom.createCx());
  assert.equal(envRoom.closeOverlayCalls.length, 1);
  assert.equal(envRoom.runCalls.length, 2);
  assert.equal(envRoom.runCalls[0].cmd, "layout.select");
  assert.equal(envRoom.runCalls[1].cmd, "agent.focus");
  assert.deepEqual(envRoom.runCalls[1].args, { terminal: "dev-box-01/t300" });

  // 17e. renderConfirmDeleteBeadOverlay awaits deleteBead strictly before closeOverlay
  let resolveDelete;
  const envDel = resetHerdrTestEnv({
    props: {
      role: "overlay",
      overlayKind: "confirm-delete-bead",
      overlay: "ov-confirm-del",
      bead: { id: "b-del", title: "Delete me", status: "open" },
    },
  });
  const delView = createView("overlay", envDel.props, state);
  const delCalls = [];
  delView.client.deleteBead = (id) => {
    delCalls.push(id);
    return new Promise((resolve) => {
      resolveDelete = resolve;
    });
  };
  const delTree = renderWithGuard(envDel, () =>
    panelsMod.renderOverlay(delView, envDel.createCx(), envDel.theme, state),
  );
  const delText = collectText(delTree).join("\n");
  assert.ok(delText.includes("Delete bead b-del?"));
  assert.ok(delText.includes("This permanently removes the bead from Dolt."));
  const delConfirmBtn = findById(delTree, "ov-del-bead-confirm");
  assert.ok(delConfirmBtn?._handlers?.click);
  delConfirmBtn._handlers.click({}, envDel.createCx());
  await Promise.resolve();
  await Promise.resolve();
  assert.deepEqual(delCalls, ["b-del"]);
  assert.equal(envDel.closeOverlayCalls.length, 0, "closeOverlay must NOT run before deleteBead resolves");

  resolveDelete({});
  await envDel.flushSpawns();
  assert.equal(envDel.closeOverlayCalls.length, 1);
  assert.equal(envDel.closeOverlayCalls[0].id, "ov-confirm-del");
  assert.equal(envDel.notifyCalls.length, 1);
  assert.equal(envDel.notifyCalls[0].level, "success");

  // 17f. Failure in confirm-delete-bead leaves dialog open and sets ovError
  const envDelFail = resetHerdrTestEnv({
    props: {
      role: "overlay",
      overlayKind: "confirm-delete-bead",
      overlay: "ov-confirm-del-fail",
      bead: { id: "b-del", title: "Delete me", status: "open" },
    },
  });
  const delFailView = createView("overlay", envDelFail.props, state);
  delFailView.client.deleteBead = async () => {
    throw new Error("dolt unreachable");
  };
  const delFailTree = renderWithGuard(envDelFail, () =>
    panelsMod.renderOverlay(delFailView, envDelFail.createCx(), envDelFail.theme, state),
  );
  findById(delFailTree, "ov-del-bead-confirm")._handlers.click({}, envDelFail.createCx());
  await envDelFail.flushSpawns();
  assert.equal(envDelFail.closeOverlayCalls.length, 0);
  assert.equal(delFailView.overlayState.error, "dolt unreachable");
  assert.equal(delFailView.overlayState.busy, false);

  // 17g. Direct TeamClient.moveBeadToColumn (all 5 columns + stage:* cleanup), closeBead, reopenBead, updateBead status cleanup, and unarchiveBead
  const clientCalls = [];
  const origFetch = globalThis.fetch;
  let mockFetchResponse = { id: "b-closed" };
  globalThis.fetch = async (url, init = {}) => {
    clientCalls.push({
      method: init.method || "GET",
      url: String(url),
      body: init.body ? JSON.parse(init.body) : null,
    });
    return { ok: true, status: 200, text: async () => JSON.stringify(mockFetchResponse) };
  };
  try {
    const tc = new clientMod.TeamClient();
    tc.configLoaded = true;
    tc.bdToken = "tok";
    tc.hubToken = "tok";

    // Needs You on closed bead with legacy review + archived
    await tc.moveBeadToColumn({ id: "b-closed", status: "closed", labels: ["review", "archived"] }, "Needs You");
    assert.equal(clientCalls.length, 2);
    assert.ok(clientCalls[0].url.endsWith("/v0/beads/issues/b-closed:reopen"));
    assert.ok(clientCalls[1].url.endsWith("/v0/beads/issues/b-closed"));
    assert.deepEqual(clientCalls[1].body.patch.add_labels, ["stage:needs-human"]);
    assert.ok(clientCalls[1].body.patch.remove_labels.includes("review"));
    assert.ok(clientCalls[1].body.patch.remove_labels.includes("stage:review"));
    assert.ok(clientCalls[1].body.patch.remove_labels.includes("stage:failed"));
    assert.ok(clientCalls[1].body.patch.remove_labels.includes("archived"));
    assert.ok(!clientCalls[1].body.patch.remove_labels.includes("stage:needs-human"));

    // Ready
    clientCalls.length = 0;
    await tc.moveBeadToColumn({ id: "b-1", status: "blocked", labels: ["stage:failed", "stage:custom"] }, "Ready");
    assert.equal(clientCalls.length, 1);
    assert.equal(clientCalls[0].body.patch.status, "open");
    assert.ok(clientCalls[0].body.patch.remove_labels.includes("stage:failed"));
    assert.ok(clientCalls[0].body.patch.remove_labels.includes("stage:custom"));

    // In Progress
    clientCalls.length = 0;
    await tc.moveBeadToColumn({ id: "b-1", status: "open", labels: ["stage:review"] }, "In Progress");
    assert.equal(clientCalls.length, 1);
    assert.equal(clientCalls[0].body.patch.status, "in_progress");
    assert.ok(clientCalls[0].body.patch.remove_labels.includes("stage:review"));

    // Awaiting merge (and legacy Review alias)
    clientCalls.length = 0;
    await tc.moveBeadToColumn({ id: "b-1", status: "open", labels: ["needs-human"] }, "Awaiting merge");
    assert.equal(clientCalls.length, 1);
    assert.equal(clientCalls[0].body.patch.status, "in_progress");
    assert.deepEqual(clientCalls[0].body.patch.add_labels, ["stage:review"]);
    assert.ok(clientCalls[0].body.patch.remove_labels.includes("needs-human"));
    assert.ok(clientCalls[0].body.patch.remove_labels.includes("stage:needs-human"));
    assert.ok(!clientCalls[0].body.patch.remove_labels.includes("stage:review"));

    clientCalls.length = 0;
    await tc.moveBeadToColumn({ id: "b-1", status: "open", labels: [] }, "Review");
    assert.equal(clientCalls.length, 1);
    assert.deepEqual(clientCalls[0].body.patch.add_labels, ["stage:review"]);

    // Done (closeBead strips stage & legacy labels returned on :close)
    clientCalls.length = 0;
    mockFetchResponse = { id: "b-1", status: "closed", labels: ["stage:review", "failed", "project:herdr-app"] };
    await tc.moveBeadToColumn({ id: "b-1", status: "in_progress", labels: ["stage:review", "failed"] }, "Done");
    assert.equal(clientCalls.length, 2);
    assert.ok(clientCalls[0].url.endsWith("/v0/beads/issues/b-1:close"));
    assert.ok(clientCalls[1].url.endsWith("/v0/beads/issues/b-1"));
    assert.deepEqual(clientCalls[1].body.patch.remove_labels, ["stage:review", "failed"]);

    // closeBead with no stage labels skips redundant PATCH
    clientCalls.length = 0;
    mockFetchResponse = { id: "b-2", status: "closed", labels: ["project:herdr-app"] };
    await tc.closeBead("b-2", "Clean");
    assert.equal(clientCalls.length, 1);
    assert.ok(clientCalls[0].url.endsWith("/v0/beads/issues/b-2:close"));

    // Direct reopenBead strips stage labels
    clientCalls.length = 0;
    mockFetchResponse = { id: "b-3", status: "open", labels: ["stage:needs-human", "review"] };
    await tc.reopenBead("b-3");
    assert.equal(clientCalls.length, 2);
    assert.ok(clientCalls[0].url.endsWith("/v0/beads/issues/b-3:reopen"));
    assert.deepEqual(clientCalls[1].body.patch.remove_labels, ["stage:needs-human", "review"]);

    // Direct updateBead with status change strips stage labels
    clientCalls.length = 0;
    mockFetchResponse = { id: "b-4", status: "open" };
    await tc.updateBead("b-4", { status: "open" });
    assert.equal(clientCalls.length, 1);
    assert.ok(clientCalls[0].body.patch.remove_labels.includes("stage:review"));
    assert.ok(clientCalls[0].body.patch.remove_labels.includes("stage:needs-human"));
    assert.ok(clientCalls[0].body.patch.remove_labels.includes("stage:failed"));
    assert.ok(clientCalls[0].body.patch.remove_labels.includes("review"));

    clientCalls.length = 0;
    await tc.unarchiveBead("b-closed");
    assert.equal(clientCalls.length, 1);
    assert.deepEqual(clientCalls[0].body.patch.remove_labels, ["archived"]);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("29. Parent beads with open children are excluded from askMe badge, rendered in Inbox Waiting on open children, and show clickable children + disabled Move to Done in Task Detail", async () => {
  // 29a. findOpenChildren matches both parent_id and dotted <parent>.<n> IDs, ignores closed & unrelated prefixes, sorts by id
  const parentBead = { id: "herdr-7z4", title: "Epic parent", status: "in_progress", assignee: "human", labels: ["review"] };
  const sampleBeads = [
    parentBead,
    { id: "herdr-7z4.10", title: "Open dotted child", status: "in_progress", labels: [] },
    { id: "herdr-custom-kid", title: "Open parent_id child", status: "open", parent_id: "herdr-7z4", labels: [] },
    { id: "herdr-7z4.2", title: "Closed dotted child", status: "closed", labels: [] },
    { id: "herdr-7z40", title: "Unrelated sibling", status: "open", labels: [] },
  ];
  const foundKids = helpersMod.findOpenChildren(parentBead, sampleBeads);
  assert.deepEqual(
    foundKids.map((c) => c.id),
    ["herdr-7z4.10", "herdr-custom-kid"],
  );
  assert.equal(helpersMod.hasOpenChildren(parentBead, sampleBeads), true);
  assert.equal(helpersMod.hasOpenChildren(parentBead, [parentBead, { id: "herdr-7z4.2", status: "closed" }]), false);

  // 29b. Review / Needs You parent bead with open child + stalled run -> computeCounts().askMe === 0
  const env = resetHerdrTestEnv();
  const childBead = {
    id: "herdr-7z4.10",
    title: "Implement Step 43B UI",
    status: "in_progress",
    labels: [],
  };
  const closedChildBead = {
    id: "herdr-7z4.1",
    title: "Earlier closed step",
    status: "closed",
    labels: [],
  };
  const state = makeBaseState({
    beads: [parentBead, childBead, closedChildBead],
    runs: [
      {
        id: "run-parent-stalled",
        bead_id: "herdr-7z4",
        agent: "planner",
        machine: "dev-box-01",
        status: "launch_stalled",
        worktree_kept: true,
        started_at: "2026-04-02T10:00:00Z",
      },
    ],
  });

  assert.equal(helpersMod.computeCounts(state, [], []).askMe, 0);

  // 29c. renderInbox excludes herdr-7z4 from Ask me and renders it in muted Waiting on open children section
  const panelView = createView("panel", {}, state);
  const inboxTree = renderWithGuard(env, () =>
    inboxMod.renderInbox(panelView, env.createCx(), env.theme, state),
  );
  assert.equal(findById(inboxTree, "inbox-review-herdr-7z4"), null);
  assert.equal(findById(inboxTree, "inbox-needs-herdr-7z4"), null);
  assert.equal(findById(inboxTree, "inbox-run-run-parent-stalled"), null);

  const inboxText = collectText(inboxTree).join("\n");
  assert.ok(inboxText.includes("Needs Human: 0"), `expected 'Needs Human: 0' in Inbox header, got:\n${inboxText}`);
  assert.ok(
    inboxText.includes("Nothing needs human attention right now."),
    "expected empty actionable message when askTotal === 0 even with waitingParentBeads",
  );

  const waitSection = findById(inboxTree, "inbox-waiting-parents");
  assert.ok(waitSection, "expected inbox-waiting-parents section");
  const waitText = collectText(waitSection).join(" ");
  assert.ok(waitText.includes("WAITING ON OPEN CHILDREN (1)"));
  assert.ok(waitText.includes("1 open child(ren)"));
  assert.ok(!waitText.includes("Approve & Close"), "waiting card must not render Approve & Close");

  const waitChildLink = findById(inboxTree, "inbox-wait-child-herdr-7z4-herdr-7z4.10");
  assert.ok(waitChildLink?._handlers?.click, "expected clickable child pill in Waiting section");
  assert.ok(collectText(waitChildLink).join(" ").includes("herdr-7z4.10 Implement Step 43B UI"));
  assert.ok(findById(inboxTree, "inbox-wait-open-herdr-7z4")?._handlers?.click, "expected Open Parent button");

  // Clicking child link opens bead-detail overlay for herdr-7z4.10
  waitChildLink._handlers.click({}, env.createCx());
  assert.equal(env.openOverlayCalls.length, 1);
  assert.equal(env.openOverlayCalls[0].props.overlayKind, "bead-detail");
  assert.equal(env.openOverlayCalls[0].props.beadId, "herdr-7z4.10");

  // 29d. Closing herdr-7z4.10 makes herdr-7z4 actionable again (askMe === 1, rendered in Needs Human)
  const closedState = makeBaseState({
    beads: [
      { id: "herdr-7z4", title: "Epic parent", status: "in_progress", assignee: "human", labels: ["review"] },
      { id: "herdr-7z4.10", title: "Implement Step 43B UI", status: "closed", labels: [] },
      closedChildBead,
    ],
  });
  assert.equal(helpersMod.computeCounts(closedState, [], []).askMe, 1);
  const inboxAfterClose = renderWithGuard(env, () =>
    inboxMod.renderInbox(panelView, env.createCx(), env.theme, closedState),
  );
  assert.ok(findById(inboxAfterClose, "inbox-review-herdr-7z4"), "parent should move to Ask me Review once child closes");
  assert.equal(findById(inboxAfterClose, "inbox-waiting-parents"), null);

  // 29e. getBeadDetail includes include_comments=true&include_dependents=true
  const detailFetchUrls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    detailFetchUrls.push(String(url));
    return { ok: true, status: 200, text: async () => JSON.stringify({ id: "herdr-7z4" }) };
  };
  try {
    const tc = new clientMod.TeamClient();
    tc.configLoaded = true;
    tc.bdToken = "tok";
    await tc.getBeadDetail("herdr-7z4");
    assert.equal(detailFetchUrls.length, 1);
    assert.ok(detailFetchUrls[0].includes("include_comments=true"));
    assert.ok(detailFetchUrls[0].includes("include_dependents=true"));
  } finally {
    globalThis.fetch = origFetch;
  }

  // 29f. renderBeadDetailOverlay on herdr-7z4 shows OPEN CHILDREN, links to herdr-7z4.10, disables Move to -> Done, and omits Approve & Close
  const envDet = resetHerdrTestEnv({
    props: {
      role: "overlay",
      overlayKind: "bead-detail",
      modal: "bead-detail",
      beadId: "herdr-7z4",
      overlay: "ov-bd-parent",
    },
  });
  const detState = makeBaseState({
    beads: [parentBead, childBead, closedChildBead],
  });
  const bdOv = createView("overlay", envDet.props, detState);
  bdOv.overlayState.beadDetail = {
    ...parentBead,
    comments: [],
    dependents: [
      { id: "herdr-7z4.10", title: "Implement Step 43B UI", status: "in_progress", dependency_type: "parent-child" },
      { id: "herdr-7z4.11", title: "Extra dependent child", status: "open", dependency_type: "parent-child" },
      { id: "herdr-7z4.1", title: "Earlier closed step", status: "closed", dependency_type: "parent-child" },
    ],
  };

  const bdTree = renderWithGuard(envDet, () =>
    panelsMod.renderOverlay(bdOv, envDet.createCx(), envDet.theme, detState),
  );
  const openKidsSection = findById(bdTree, "ov-bead-open-children");
  assert.ok(openKidsSection, "expected OPEN CHILDREN section in Task Detail");
  assert.ok(collectText(openKidsSection).join(" ").includes("OPEN CHILDREN (2)"));
  assert.equal(findById(bdTree, "ov-bead-open-child-herdr-7z4.1"), null, "closed dependent should not appear");

  const childRow = findById(bdTree, "ov-bead-open-child-herdr-7z4.10");
  assert.ok(childRow?._handlers?.click, "expected clickable ov-bead-open-child-herdr-7z4.10");
  assert.ok(findById(bdTree, "ov-bead-open-child-herdr-7z4.11")?._handlers?.click);

  assert.equal(findById(bdTree, "ov-bead-approve-close"), null, "Task Detail footer must not render Approve & Close");
  const doneBtn = findById(bdTree, "ov-bead-move-done");
  assert.ok(doneBtn, "expected ov-bead-move-done button");
  assert.equal(doneBtn._handlers.click, undefined, "Move to -> Done must be disabled while children are open");
  const noteEl = findById(bdTree, "ov-bead-open-children-note");
  assert.ok(noteEl && collectText(noteEl).includes("Close open children first"));

  // Clicking ov-bead-open-child-herdr-7z4.10 closes current overlay and opens child bead-detail
  childRow._handlers.click({}, envDet.createCx());
  assert.equal(envDet.closeOverlayCalls.length, 1);
  assert.equal(envDet.closeOverlayCalls[0].id, "ov-bd-parent");
  assert.equal(envDet.openOverlayCalls.length, 1);
  assert.equal(envDet.openOverlayCalls[0].props.overlayKind, "bead-detail");
  assert.equal(envDet.openOverlayCalls[0].props.beadId, "herdr-7z4.10");

  // Once children close, Move to -> Done becomes enabled
  bdOv.overlayState.beadDetail = {
    ...parentBead,
    comments: [],
    dependents: [
      { id: "herdr-7z4.10", title: "Implement Step 43B UI", status: "closed", dependency_type: "parent-child" },
    ],
  };
  const bdTreeClosed = renderWithGuard(envDet, () =>
    panelsMod.renderOverlay(bdOv, envDet.createCx(), envDet.theme, closedState),
  );
  assert.equal(findById(bdTreeClosed, "ov-bead-open-children"), null);
  assert.ok(findById(bdTreeClosed, "ov-bead-move-done")?._handlers?.click, "Move to -> Done should be enabled once children close");
  assert.equal(findById(bdTreeClosed, "ov-bead-approve-close"), null);
});

test("85. TeamClient.setBeadProject sets, changes, clears, validates slugs, stays idempotent, preserves stage labels, and updates state.beads immediately", async () => {
  const clientCalls = [];
  const issues = {
    "b-1": { id: "b-1", title: "Task 1", status: "in_progress", labels: ["stage:review", "area:ui"] },
    "b-2": { id: "b-2", title: "Task 2", status: "open", labels: ["project:alpha", "project:stale", "stage:needs-human"] },
  };
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    const method = String(init.method || "GET").toUpperCase();
    const body = init.body ? JSON.parse(init.body) : null;
    clientCalls.push({ url: String(url), method, body });
    const id = decodeURIComponent(String(url).split("/").pop().split("?")[0]);
    if (method === "GET" && issues[id]) {
      return { ok: true, status: 200, text: async () => JSON.stringify(issues[id]) };
    }
    if (method === "PATCH" && issues[id]) {
      const patch = body?.patch || {};
      let labels = [...issues[id].labels];
      for (const r of patch.remove_labels || []) labels = labels.filter((l) => l !== r);
      for (const a of patch.add_labels || []) if (!labels.includes(a)) labels.push(a);
      issues[id] = { ...issues[id], labels };
      return { ok: true, status: 200, text: async () => JSON.stringify(issues[id]) };
    }
    return { ok: false, status: 404, text: async () => "{}" };
  };

  try {
    const tc = new clientMod.TeamClient();
    tc.loadConfig = async () => {
      tc.config = { bd_url: "http://127.0.0.1:8420", hub_url: "http://127.0.0.1:8421" };
      tc.bdToken = "tok";
      tc.configLoaded = true;
      return tc.config;
    };
    tc.state.beads = [{ ...issues["b-1"] }, { ...issues["b-2"] }];

    // Set project -> adds project:alpha, preserves stage:review, updates state.beads immediately
    await tc.setBeadProject("b-1", "alpha");
    assert.equal(clientCalls.length, 2);
    assert.deepEqual(clientCalls[1].body.patch, { add_labels: ["project:alpha"] });
    assert.deepEqual(tc.state.beads[0].labels, ["stage:review", "area:ui", "project:alpha"]);
    assert.ok(helpersMod.collectProjects(tc.state, []).includes("alpha"));

    // Idempotent set -> 0 PATCH calls
    clientCalls.length = 0;
    await tc.setBeadProject(tc.state.beads[0], "alpha");
    assert.equal(clientCalls.length, 0);

    // Change project -> removes all other project:* labels, adds project:beta, preserves stage:needs-human
    await tc.setBeadProject(tc.state.beads[1], "beta");
    assert.equal(clientCalls.length, 1);
    assert.deepEqual(clientCalls[0].body.patch, {
      add_labels: ["project:beta"],
      remove_labels: ["project:alpha", "project:stale"],
    });
    assert.deepEqual(tc.state.beads[1].labels, ["stage:needs-human", "project:beta"]);

    // Clear project -> removes project:beta, preserves stage:needs-human
    clientCalls.length = 0;
    await tc.setBeadProject(tc.state.beads[1], "");
    assert.equal(clientCalls.length, 1);
    assert.deepEqual(clientCalls[0].body.patch, { remove_labels: ["project:beta"] });
    assert.deepEqual(tc.state.beads[1].labels, ["stage:needs-human"]);

    // Idempotent clear -> 0 PATCH calls
    clientCalls.length = 0;
    await tc.setBeadProject(tc.state.beads[1], "");
    assert.equal(clientCalls.length, 0);

    // Invalid slugs throw without any fetch
    for (const bad of ["Bad_Slug", "has space", "foo:bar", "a".repeat(65)]) {
      await assert.rejects(() => tc.setBeadProject("b-1", bad), /Invalid project slug/);
    }
    assert.equal(clientCalls.length, 0);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("86. Task Detail Project searchable dropdown, New project... slug validation, (none) clear, and epic-children two-step confirm with zero render set_value()", async () => {
  // 86a. Non-epic task: searchable dropdown, New project... validation, and immediate Board/Inbox filter sync
  const env = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "bead-detail", beadId: "bd-proj-1", overlay: "ov-bd-proj-1" },
  });
  const taskBead = { id: "bd-proj-1", title: "Task One", status: "open", issue_type: "task", priority: 2, labels: ["project:alpha", "stage:review"] };
  const otherBead = { id: "bd-proj-2", title: "Task Two", status: "open", issue_type: "task", priority: 2, labels: ["project:beta"] };
  const state = makeBaseState({ beads: [taskBead, otherBead] });
  const ovView = createView("overlay", env.props, state);
  const patchCalls = [];
  ovView.client.updateBead = async (id, patch, opts = {}) => {
    patchCalls.push({ id, patch, hasSleep: typeof opts.sleep === "function" });
    const target = state.beads.find((b) => b.id === id);
    let labels = [...(target?.labels || [])];
    for (const r of patch.remove_labels || []) labels = labels.filter((l) => l !== r);
    for (const a of patch.add_labels || []) if (!labels.includes(a)) labels.push(a);
    return { ...target, labels };
  };
  ovView.client.getBeadDetail = async (id) => ({ ...(state.beads.find((b) => b.id === id) || taskBead), comments: [], dependents: [] });

  let tree = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, state));
  const ddTrigger = findById(tree, "ov-bead-project-dropdown");
  assert.ok(ddTrigger?._handlers?.click, "expected Project dropdown trigger");
  assert.ok(collectText(ddTrigger).join(" ").includes("alpha"));

  // Open dropdown and search for 'beta'
  ddTrigger._handlers.click({}, env.createCx());
  ovView.overlayState.projectSearchInput.set_value("beta");
  ovView.overlayState.projectSearchInput._emit("change", {}, env.createCx());
  tree = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, state));
  assert.ok(findById(tree, "ov-bead-project-dropdown-item-beta"), "expected matching project beta");
  assert.equal(findById(tree, "ov-bead-project-dropdown-item-alpha"), null, "non-matching alpha should be filtered");

  // Select beta
  findById(tree, "ov-bead-project-dropdown-item-beta")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(patchCalls, [
    { id: "bd-proj-1", patch: { add_labels: ["project:beta"], remove_labels: ["project:alpha"] }, hasSleep: true },
  ]);
  assert.deepEqual(state.beads[0].labels, ["stage:review", "project:beta"]);

  // Open dropdown -> New project... -> invalid slug blocked -> valid slug applied
  patchCalls.length = 0;
  ovView.overlayState.projectSearchInput.set_value("");
  ovView.overlayState.projectSearchInput._emit("change", {}, env.createCx());
  tree = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, state));
  findById(tree, "ov-bead-project-dropdown")._handlers.click({}, env.createCx());
  tree = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, state));
  findById(tree, "ov-bead-project-dropdown-item-__new__")._handlers.click({}, env.createCx());
  ovView.overlayState.newProjectInput.set_value("Invalid_Slug");
  ovView.overlayState.newProjectInput._emit("change", {}, env.createCx());
  tree = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, state));
  assert.ok(findById(tree, "ov-bead-project-new-error"), "expected validation error for invalid slug");
  assert.equal(findById(tree, "ov-bead-project-new-apply")._handlers.click, undefined, "Apply must be disabled on invalid slug");

  ovView.overlayState.newProjectInput.set_value("gamma-app");
  ovView.overlayState.newProjectInput._emit("change", {}, env.createCx());
  tree = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, state));
  assert.equal(findById(tree, "ov-bead-project-new-error"), null);
  findById(tree, "ov-bead-project-new-apply")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(patchCalls, [
    { id: "bd-proj-1", patch: { add_labels: ["project:gamma-app"], remove_labels: ["project:beta"] }, hasSleep: true },
  ]);
  assert.ok(helpersMod.collectProjects(state, []).includes("gamma-app"), "collectProjects must pick up gamma-app immediately");

  // Select (none) -> clears project label
  patchCalls.length = 0;
  tree = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, state));
  findById(tree, "ov-bead-project-dropdown")._handlers.click({}, env.createCx());
  tree = renderWithGuard(env, () => panelsMod.renderOverlay(ovView, env.createCx(), env.theme, state));
  findById(tree, "ov-bead-project-dropdown-item-none")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(patchCalls, [
    { id: "bd-proj-1", patch: { remove_labels: ["project:gamma-app"] }, hasSleep: true },
  ]);
  assert.deepEqual(state.beads[0].labels, ["stage:review"]);

  // 86b. Epic with children -> two-step confirm (default Only this epic vs Epic + N children)
  const envEpic = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "bead-detail", beadId: "ep-1", overlay: "ov-bd-ep-1" },
  });
  const epicBead = { id: "ep-1", title: "Epic One", status: "open", issue_type: "epic", priority: 1, labels: ["project:alpha"] };
  const childA = { id: "ep-1.1", title: "Child A", status: "open", issue_type: "task", parent_id: "ep-1", labels: ["project:alpha"] };
  const childB = { id: "ep-1.2", title: "Child B", status: "closed", issue_type: "task", parent_id: "ep-1", labels: ["project:alpha"] };
  const otherBeta = { id: "bd-beta", title: "Beta task", status: "open", issue_type: "task", labels: ["project:beta"] };
  const epicState = makeBaseState({ beads: [epicBead, childA, childB, otherBeta] });
  const epView = createView("overlay", envEpic.props, epicState);
  const epPatches = [];
  epView.client.updateBead = async (id, patch) => {
    epPatches.push({ id, patch });
    const target = epicState.beads.find((b) => b.id === id);
    let labels = [...(target?.labels || [])];
    for (const r of patch.remove_labels || []) labels = labels.filter((l) => l !== r);
    for (const a of patch.add_labels || []) if (!labels.includes(a)) labels.push(a);
    return { ...target, labels };
  };
  epView.client.getBeadDetail = async (id) => ({ ...(epicState.beads.find((b) => b.id === id) || epicBead), comments: [], dependents: [] });

  let epTree = renderWithGuard(envEpic, () => panelsMod.renderOverlay(epView, envEpic.createCx(), envEpic.theme, epicState));
  findById(epTree, "ov-bead-project-dropdown")._handlers.click({}, envEpic.createCx());
  epTree = renderWithGuard(envEpic, () => panelsMod.renderOverlay(epView, envEpic.createCx(), envEpic.theme, epicState));
  findById(epTree, "ov-bead-project-dropdown-item-beta")._handlers.click({}, envEpic.createCx());
  assert.equal(epPatches.length, 0, "epic with children must require two-step confirm before mutating");

  epTree = renderWithGuard(envEpic, () => panelsMod.renderOverlay(epView, envEpic.createCx(), envEpic.theme, epicState));
  assert.ok(findById(epTree, "ov-bead-project-confirm"), "expected epic-children confirm banner");
  assert.ok(findById(epTree, "ov-bead-project-confirm-self"), "expected Only this epic button");
  assert.ok(findById(epTree, "ov-bead-project-confirm-children"), "expected Epic + 2 children button");

  // Confirm Only this epic (default)
  findById(epTree, "ov-bead-project-confirm-self")._handlers.click({}, envEpic.createCx());
  await envEpic.flushSpawns();
  assert.deepEqual(epPatches, [
    { id: "ep-1", patch: { add_labels: ["project:beta"], remove_labels: ["project:alpha"] } },
  ]);
  assert.deepEqual(epicState.beads[1].labels, ["project:alpha"], "children stay alpha when Only this epic chosen");

  // Trigger again and confirm Epic + children
  epPatches.length = 0;
  epTree = renderWithGuard(envEpic, () => panelsMod.renderOverlay(epView, envEpic.createCx(), envEpic.theme, epicState));
  findById(epTree, "ov-bead-project-dropdown")._handlers.click({}, envEpic.createCx());
  epTree = renderWithGuard(envEpic, () => panelsMod.renderOverlay(epView, envEpic.createCx(), envEpic.theme, epicState));
  findById(epTree, "ov-bead-project-dropdown-item-alpha")._handlers.click({}, envEpic.createCx());
  epTree = renderWithGuard(envEpic, () => panelsMod.renderOverlay(epView, envEpic.createCx(), envEpic.theme, epicState));
  findById(epTree, "ov-bead-project-confirm-children")._handlers.click({}, envEpic.createCx());
  await envEpic.flushSpawns();
  assert.deepEqual(epPatches, [
    { id: "ep-1", patch: { add_labels: ["project:alpha"], remove_labels: ["project:beta"] } },
  ]);

  // Move all (epic + children) to gamma-all via New project...
  epPatches.length = 0;
  epTree = renderWithGuard(envEpic, () => panelsMod.renderOverlay(epView, envEpic.createCx(), envEpic.theme, epicState));
  findById(epTree, "ov-bead-project-dropdown")._handlers.click({}, envEpic.createCx());
  epTree = renderWithGuard(envEpic, () => panelsMod.renderOverlay(epView, envEpic.createCx(), envEpic.theme, epicState));
  findById(epTree, "ov-bead-project-dropdown-item-__new__")._handlers.click({}, envEpic.createCx());
  epView.overlayState.newProjectInput.set_value("gamma-all");
  epView.overlayState.newProjectInput._emit("change", {}, envEpic.createCx());
  epTree = renderWithGuard(envEpic, () => panelsMod.renderOverlay(epView, envEpic.createCx(), envEpic.theme, epicState));
  findById(epTree, "ov-bead-project-new-apply")._handlers.click({}, envEpic.createCx());
  assert.equal(epPatches.length, 0);
  epTree = renderWithGuard(envEpic, () => panelsMod.renderOverlay(epView, envEpic.createCx(), envEpic.theme, epicState));
  findById(epTree, "ov-bead-project-confirm-children")._handlers.click({}, envEpic.createCx());
  await envEpic.flushSpawns();
  assert.deepEqual(
    epPatches.map((c) => c.id),
    ["ep-1", "ep-1.1", "ep-1.2"],
  );
  assert.deepEqual(epicState.beads[0].labels, ["project:gamma-all"]);
  assert.deepEqual(epicState.beads[1].labels, ["project:gamma-all"]);
  assert.deepEqual(epicState.beads[2].labels, ["project:gamma-all"]);
});

test("87. Board card context menu 'Move to project >' submenu supports search, New project..., (none), epic-children confirm, and applies optimistic update + immediate close", async () => {
  // 87a. Non-epic card: Move to project > -> search -> select closes immediately with optimistic overlay and clears on settle
  let resolvePatch;
  const taskBead = { id: "bm-1", title: "Menu bead", status: "open", issue_type: "task", priority: 2, labels: ["project:alpha", "stage:review"] };
  const betaBead = { id: "bm-2", title: "Beta bead", status: "open", issue_type: "task", priority: 2, labels: ["project:beta"] };
  const env = resetHerdrTestEnv({
    props: {
      role: "overlay",
      overlayKind: "bead-menu",
      overlay: "ov-bm-proj",
      bead: { id: "bm-1", title: "Menu bead", status: "open", priority: 2, labels: ["project:alpha", "stage:review"], assignee: "" },
      liveTermAddr: "",
      column: "Awaiting merge",
    },
  });
  const state = makeBaseState({ beads: [taskBead, betaBead] });
  const menuView = createView("overlay", env.props, state);
  const patchCalls = [];
  menuView.client.updateBead = (id, patch) => {
    patchCalls.push({ id, patch });
    return new Promise((resolve) => {
      resolvePatch = resolve;
    });
  };

  let tree = renderWithGuard(env, () => panelsMod.renderOverlay(menuView, env.createCx(), env.theme, state));
  const moveProjRow = findById(tree, "ov-bead-menu-move-project");
  assert.ok(moveProjRow?._handlers?.click, "expected Move to project > row");
  assert.ok(collectText(moveProjRow).join(" ").includes("Move to project"));

  moveProjRow._handlers.click({}, env.createCx());
  tree = renderWithGuard(env, () => panelsMod.renderOverlay(menuView, env.createCx(), env.theme, state));
  assert.ok(findById(tree, "ov-bead-menu-project-submenu"), "expected project submenu");
  assert.ok(findById(tree, "ov-bead-menu-project-none"), "expected (none) option");
  assert.ok(findById(tree, "ov-bead-menu-project-new"), "expected New project... option");

  // Search filters projects
  menuView.overlayState.projectSearchInput.set_value("beta");
  menuView.overlayState.projectSearchInput._emit("change", {}, env.createCx());
  tree = renderWithGuard(env, () => panelsMod.renderOverlay(menuView, env.createCx(), env.theme, state));
  assert.ok(findById(tree, "ov-bead-menu-project-item-beta"));
  assert.equal(findById(tree, "ov-bead-menu-project-item-alpha"), null);

  findById(tree, "ov-bead-menu-project-item-beta")._handlers.click({}, env.createCx());
  assert.equal(env.closeOverlayCalls.length, 1, "optimistic bead-menu project move closes popup immediately");
  assert.equal(env.closeOverlayCalls[0].id, "ov-bm-proj");
  assert.equal(uiMod.hasPendingOverlay(menuView.client, "bead", "bm-1"), true);
  assert.ok(uiMod.projectOptimisticState(menuView.client, state).beads[0].labels.includes("project:beta"));
  await Promise.resolve();
  await Promise.resolve();
  assert.deepEqual(patchCalls, [
    { id: "bm-1", patch: { add_labels: ["project:beta"], remove_labels: ["project:alpha"] } },
  ]);

  resolvePatch({ ...taskBead, labels: ["stage:review", "project:beta"] });
  await env.flushSpawns();
  assert.equal(uiMod.hasPendingOverlay(menuView.client, "bead", "bm-1"), false);
  assert.deepEqual(state.beads[0].labels, ["stage:review", "project:beta"]);

  // 87b. Epic card in Board menu: New project... + two-step confirm (Only this epic vs Cancel vs Epic + N children)
  const epBead = { id: "ep-m1", title: "Epic card", status: "open", issue_type: "epic", priority: 1, labels: ["project:alpha"] };
  const epKid = { id: "ep-m1.1", title: "Epic kid", status: "open", issue_type: "task", parent_id: "ep-m1", labels: ["project:alpha"] };
  const envEp = resetHerdrTestEnv({
    props: {
      role: "overlay",
      overlayKind: "bead-menu",
      overlay: "ov-bm-ep",
      bead: { id: "ep-m1", title: "Epic card", status: "open", priority: 1, labels: ["project:alpha"], assignee: "" },
      liveTermAddr: "",
      column: "Ready",
    },
  });
  const epState = makeBaseState({ beads: [epBead, epKid] });
  const epView = createView("overlay", envEp.props, epState);
  const epPatches = [];
  epView.client.updateBead = async (id, patch) => {
    epPatches.push({ id, patch });
    const target = epState.beads.find((b) => b.id === id);
    let labels = [...(target?.labels || [])];
    for (const r of patch.remove_labels || []) labels = labels.filter((l) => l !== r);
    for (const a of patch.add_labels || []) if (!labels.includes(a)) labels.push(a);
    return { ...target, labels };
  };

  let epTree = renderWithGuard(envEp, () => panelsMod.renderOverlay(epView, envEp.createCx(), envEp.theme, epState));
  findById(epTree, "ov-bead-menu-move-project")._handlers.click({}, envEp.createCx());
  epTree = renderWithGuard(envEp, () => panelsMod.renderOverlay(epView, envEp.createCx(), envEp.theme, epState));
  findById(epTree, "ov-bead-menu-project-new")._handlers.click({}, envEp.createCx());
  epView.overlayState.newProjectInput.set_value("Bad Slug");
  epView.overlayState.newProjectInput._emit("change", {}, envEp.createCx());
  epTree = renderWithGuard(envEp, () => panelsMod.renderOverlay(epView, envEp.createCx(), envEp.theme, epState));
  assert.ok(findById(epTree, "ov-bead-menu-project-new-error"));
  assert.equal(findById(epTree, "ov-bead-menu-project-new-apply")._handlers.click, undefined);

  epView.overlayState.newProjectInput.set_value("delta-proj");
  epView.overlayState.newProjectInput._emit("change", {}, envEp.createCx());
  epTree = renderWithGuard(envEp, () => panelsMod.renderOverlay(epView, envEp.createCx(), envEp.theme, epState));
  findById(epTree, "ov-bead-menu-project-new-apply")._handlers.click({}, envEp.createCx());
  assert.equal(epPatches.length, 0);
  assert.equal(envEp.closeOverlayCalls.length, 0, "menu stays open for two-step epic children confirm");

  epTree = renderWithGuard(envEp, () => panelsMod.renderOverlay(epView, envEp.createCx(), envEp.theme, epState));
  assert.ok(findById(epTree, "ov-bead-menu-project-confirm"));
  findById(epTree, "ov-bead-menu-project-confirm-children")._handlers.click({}, envEp.createCx());
  await envEp.flushSpawns();
  assert.deepEqual(
    epPatches.map((c) => c.id),
    ["ep-m1", "ep-m1.1"],
  );
  assert.equal(envEp.closeOverlayCalls.length, 1);
  assert.deepEqual(epState.beads[0].labels, ["project:delta-proj"]);
  assert.deepEqual(epState.beads[1].labels, ["project:delta-proj"]);
});

test("88. New Task dialog Project picker: filter=All + picked project, filter=<p> prefill, No project, + New slug validation, optimistic Board card + rollback, zero render set_value()", async () => {
  // 88a. filter=All defaults to "No project"; picking "alpha" creates with project:alpha, shows optimistic card immediately, and renders project badge on card
  const baseBeads = [
    { id: "bd-a", title: "Alpha existing", status: "open", issue_type: "task", priority: 2, labels: ["project:alpha"] },
    { id: "bd-b", title: "Beta existing", status: "open", issue_type: "task", priority: 2, labels: ["project:beta"] },
  ];
  const envAll = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "new-task", overlay: "ov-new-all" },
  });
  envAll.sharedMap.set("team.project", "all");
  const stateAll = makeBaseState({ beads: [...baseBeads], readyIds: new Set(["bd-a", "bd-b"]) });
  const ovAll = createView("overlay", envAll.props, stateAll);
  const createCallsAll = [];
  let resolveCreateAll;
  ovAll.client.createBead = (payload) => {
    createCallsAll.push(payload);
    return new Promise((resolve) => {
      resolveCreateAll = resolve;
    });
  };

  let treeAll = renderWithGuard(envAll, () => panelsMod.renderOverlay(ovAll, envAll.createCx(), envAll.theme, stateAll));
  assert.equal(envAll.setValueCallsDuringRender, 0);
  const ddAll = findById(treeAll, "ov-task-project-dropdown");
  assert.ok(ddAll, "expected searchable Project dropdown in New Task");
  assert.ok(collectText(ddAll).join(" ").includes("No project"));

  // Open dropdown and verify search + "No project" + existing projects
  ddAll._handlers.click({}, envAll.createCx());
  treeAll = renderWithGuard(envAll, () => panelsMod.renderOverlay(ovAll, envAll.createCx(), envAll.theme, stateAll));
  assert.ok(findById(treeAll, "ov-task-project-dropdown-search-wrap"), "search input must render");
  assert.ok(findById(treeAll, "ov-task-project-dropdown-item-all"), "No project option must render");
  assert.ok(collectText(findById(treeAll, "ov-task-project-dropdown-item-all")).join("").includes("No project"));

  // Search for "alpha" and pick it
  ovAll.overlayState.projectSearch.input.set_value("alpha");
  ovAll.overlayState.projectSearch.input._emit("change", {}, envAll.createCx());
  treeAll = renderWithGuard(envAll, () => panelsMod.renderOverlay(ovAll, envAll.createCx(), envAll.theme, stateAll));
  assert.ok(findById(treeAll, "ov-task-project-dropdown-item-alpha"));
  assert.equal(findById(treeAll, "ov-task-project-dropdown-item-beta"), null);
  findById(treeAll, "ov-task-project-dropdown-item-alpha")._handlers.click({}, envAll.createCx());
  assert.equal(ovAll.overlayState.project, "alpha");

  ovAll.overlayState.title = "Picked project task";
  treeAll = renderWithGuard(envAll, () => panelsMod.renderOverlay(ovAll, envAll.createCx(), envAll.theme, stateAll));
  findById(treeAll, "ov-task-create")._handlers.click({}, envAll.createCx());

  // Immediately before createBead settles: optimistic card is visible on Board with project badge
  const boardViewAll = createView("panel", {}, stateAll);
  boardViewAll.client = ovAll.client;
  const boardPendingTree = renderWithGuard(envAll, () =>
    boardMod.renderBoard(boardViewAll, envAll.createCx(), envAll.theme, ovAll.client.state),
  );
  const readyColPending = findById(boardPendingTree, "board-col-Ready");
  const optCardId = collectIdsByPrefix(readyColPending, "board-card-pending-bead-").find(
    (id) => !id.endsWith("-project"),
  );
  assert.ok(optCardId, "optimistic task card must appear in Ready immediately");
  assert.equal(collectText(findById(readyColPending, `${optCardId}-project`)).join(""), "alpha");

  await Promise.resolve();
  await Promise.resolve();
  assert.deepEqual(createCallsAll, [
    {
      title: "Picked project task",
      description: undefined,
      priority: 2,
      issue_type: "task",
      labels: ["project:alpha"],
    },
  ]);

  resolveCreateAll({
    id: "bd-picked",
    title: "Picked project task",
    status: "open",
    priority: 2,
    issue_type: "task",
    labels: ["project:alpha"],
  });
  await envAll.flushSpawns();
  assert.equal(envAll.closeOverlayCalls.length, 1);

  const boardSettledTree = renderWithGuard(envAll, () =>
    boardMod.renderBoard(boardViewAll, envAll.createCx(), envAll.theme, ovAll.client.state),
  );
  const settledCard = findById(findById(boardSettledTree, "board-col-Ready"), "board-card-bd-picked");
  assert.ok(settledCard, "created card must appear in Ready");
  assert.equal(collectText(findById(settledCard, "board-card-bd-picked-project")).join(""), "alpha");

  boardViewAll.board.viewMode = "list";
  const listSettledTree = renderWithGuard(envAll, () =>
    boardMod.renderBoard(boardViewAll, envAll.createCx(), envAll.theme, ovAll.client.state),
  );
  assert.equal(collectText(findById(listSettledTree, "board-list-bd-picked-project")).join(""), "alpha");

  // 88b. Concrete Board filter=<p> pre-fills Project dropdown; switching to "No project" omits project label
  const envPrefill = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "new-task", overlay: "ov-new-prefill" },
  });
  envPrefill.sharedMap.set("team.project", "beta");
  const statePrefill = makeBaseState({ beads: [...baseBeads], readyIds: new Set(["bd-a", "bd-b"]) });
  const ovPrefill = createView("overlay", envPrefill.props, statePrefill);
  assert.equal(ovPrefill.overlayState.project, "beta");

  const createCallsPrefill = [];
  ovPrefill.client.createBead = async (payload) => {
    createCallsPrefill.push(payload);
    return {
      id: `bd-p-${createCallsPrefill.length}`,
      title: payload.title,
      status: "open",
      priority: payload.priority,
      issue_type: payload.issue_type,
      labels: payload.labels || [],
    };
  };
  let treePrefill = renderWithGuard(envPrefill, () =>
    panelsMod.renderOverlay(ovPrefill, envPrefill.createCx(), envPrefill.theme, statePrefill),
  );
  assert.ok(collectText(findById(treePrefill, "ov-task-project-dropdown")).join(" ").includes("beta"));

  ovPrefill.overlayState.title = "Prefilled beta task";
  treePrefill = renderWithGuard(envPrefill, () =>
    panelsMod.renderOverlay(ovPrefill, envPrefill.createCx(), envPrefill.theme, statePrefill),
  );
  findById(treePrefill, "ov-task-create")._handlers.click({}, envPrefill.createCx());
  await envPrefill.flushSpawns();
  assert.deepEqual(createCallsPrefill[0].labels, ["project:beta"]);

  // Re-open with filter=beta, then pick "No project" -> no project label
  const envNoProj = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "new-task", overlay: "ov-new-noproj" },
  });
  envNoProj.sharedMap.set("team.project", "beta");
  const stateNoProj = makeBaseState({ beads: [...baseBeads], readyIds: new Set(["bd-a", "bd-b"]) });
  const ovNoProj = createView("overlay", envNoProj.props, stateNoProj);
  const createCallsNoProj = [];
  ovNoProj.client.createBead = async (payload) => {
    createCallsNoProj.push(payload);
    return {
      id: "bd-no-proj",
      title: payload.title,
      status: "open",
      priority: payload.priority,
      issue_type: payload.issue_type,
      labels: payload.labels || [],
    };
  };
  let treeNoProj = renderWithGuard(envNoProj, () =>
    panelsMod.renderOverlay(ovNoProj, envNoProj.createCx(), envNoProj.theme, stateNoProj),
  );
  findById(treeNoProj, "ov-task-project-dropdown")._handlers.click({}, envNoProj.createCx());
  treeNoProj = renderWithGuard(envNoProj, () =>
    panelsMod.renderOverlay(ovNoProj, envNoProj.createCx(), envNoProj.theme, stateNoProj),
  );
  findById(treeNoProj, "ov-task-project-dropdown-item-all")._handlers.click({}, envNoProj.createCx());
  assert.equal(ovNoProj.overlayState.project, "");

  ovNoProj.overlayState.title = "Unscoped task";
  treeNoProj = renderWithGuard(envNoProj, () =>
    panelsMod.renderOverlay(ovNoProj, envNoProj.createCx(), envNoProj.theme, stateNoProj),
  );
  findById(treeNoProj, "ov-task-create")._handlers.click({}, envNoProj.createCx());
  await envNoProj.flushSpawns();
  assert.equal(createCallsNoProj[0].labels, undefined, "No project must pass no project label");

  envNoProj.sharedMap.set("team.project", "all");
  const boardNoProjView = createView("panel", {}, stateNoProj);
  boardNoProjView.client = ovNoProj.client;
  const boardNoProjTree = renderWithGuard(envNoProj, () =>
    boardMod.renderBoard(boardNoProjView, envNoProj.createCx(), envNoProj.theme, ovNoProj.client.state),
  );
  assert.ok(findById(boardNoProjTree, "board-card-bd-no-proj"));
  assert.equal(findById(boardNoProjTree, "board-card-bd-no-proj-project"), null);

  // 88c. "+ New" slug input: rejects invalid slugs inline, accepts valid slug, and rolls back optimistic card on failure
  const envNewSlug = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "new-task", overlay: "ov-new-slug" },
  });
  envNewSlug.sharedMap.set("team.project", "all");
  const stateSlug = makeBaseState({ beads: [...baseBeads], readyIds: new Set(["bd-a", "bd-b"]) });
  const ovSlug = createView("overlay", envNewSlug.props, stateSlug);
  const createCallsSlug = [];
  let rejectNext = false;
  ovSlug.client.createBead = async (payload) => {
    createCallsSlug.push(payload);
    if (rejectNext) throw new Error("dolt unreachable");
    return {
      id: "bd-fresh",
      title: payload.title,
      status: "open",
      priority: payload.priority,
      issue_type: payload.issue_type,
      labels: payload.labels || [],
    };
  };

  ovSlug.overlayState.title = "New slug task";
  let treeSlug = renderWithGuard(envNewSlug, () =>
    panelsMod.renderOverlay(ovSlug, envNewSlug.createCx(), envNewSlug.theme, stateSlug),
  );
  findById(treeSlug, "ov-task-project-new-btn")._handlers.click({}, envNewSlug.createCx());
  assert.equal(ovSlug.overlayState.newProjectMode, true);

  for (const bad of ["Bad_Slug", "has space", "foo:bar", "a".repeat(65)]) {
    ovSlug.overlayState.newProjectInput.set_value(bad);
    ovSlug.overlayState.newProjectInput._emit("change", {}, envNewSlug.createCx());
    treeSlug = renderWithGuard(envNewSlug, () =>
      panelsMod.renderOverlay(ovSlug, envNewSlug.createCx(), envNewSlug.theme, stateSlug),
    );
    const errEl = findById(treeSlug, "ov-task-project-error");
    assert.ok(errEl, `expected inline error for invalid slug '${bad}'`);
    assert.match(collectText(errEl).join(""), /\^\[a-z0-9-\]\{1,64\}\$/);
    assert.equal(findById(treeSlug, "ov-task-create")._handlers.click, undefined, "Create must be disabled on invalid slug");
  }
  assert.equal(createCallsSlug.length, 0);

  // Valid new slug passes project:<slug>, and failure rolls back optimistic bead
  ovSlug.overlayState.newProjectInput.set_value("fresh-proj");
  ovSlug.overlayState.newProjectInput._emit("change", {}, envNewSlug.createCx());
  treeSlug = renderWithGuard(envNewSlug, () =>
    panelsMod.renderOverlay(ovSlug, envNewSlug.createCx(), envNewSlug.theme, stateSlug),
  );
  assert.equal(findById(treeSlug, "ov-task-project-error"), null);

  rejectNext = true;
  findById(treeSlug, "ov-task-create")._handlers.click({}, envNewSlug.createCx());
  await envNewSlug.flushSpawns();
  assert.equal(envNewSlug.closeOverlayCalls.length, 0, "failed create keeps dialog open");
  assert.equal(ovSlug.overlayState.error, "dolt unreachable");
  assert.equal(uiMod.hasPendingOverlay(ovSlug.client, "bead"), false);

  rejectNext = false;
  findById(treeSlug, "ov-task-create")._handlers.click({}, envNewSlug.createCx());
  await envNewSlug.flushSpawns();
  assert.equal(envNewSlug.closeOverlayCalls.length, 1);
  assert.deepEqual(createCallsSlug.at(-1).labels, ["project:fresh-proj"]);
  assert.equal(envNewSlug.setValueCallsDuringRender, 0);

  // 88d. Closing dialog mid-flight detaches onto host bg loop: success commits & clears pending; failure rolls back & toasts
  const envBg = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "new-task", overlay: "ov-new-bg" },
  });
  envBg.sharedMap.set("team.project", "all");
  const bgState = makeBaseState({ beads: [...baseBeads], readyIds: new Set(["bd-a", "bd-b"]) });
  const bgClient = new clientMod.TeamClient();
  bgClient.configLoaded = true;
  bgClient.bdToken = "bd-tok";
  bgClient.hubToken = "hub-tok";
  bgClient.state = { ...bgClient.state, ...bgState };
  const bgLoopPromise = bgClient._runBgLoop(envBg.createCx());
  const ovBg = createView("overlay", envBg.props, bgState, { clientInstance: bgClient });
  const boardBgView = createView("panel", {}, bgState, { clientInstance: bgClient });
  let resolveBgCreate;
  let rejectBgCreate;
  let nextShouldReject = false;
  bgClient.createBead = () =>
    new Promise((resolve, reject) => {
      if (nextShouldReject) rejectBgCreate = reject;
      else resolveBgCreate = resolve;
    });

  const doomedOverlayCx = {
    ...envBg.createCx(),
    spawn() {
      throw new Error("overlay spawn must NOT be used when host bg loop is active");
    },
  };
  try {
    ovBg.overlayState.title = "Detached task";
    ovBg.overlayState.project = "alpha";
    const bgTree = renderWithGuard(envBg, () =>
      panelsMod.renderOverlay(ovBg, envBg.createCx(), envBg.theme, bgClient.state),
    );
    findById(bgTree, "ov-task-create")._handlers.click({}, doomedOverlayCx);
    assert.equal(uiMod.hasPendingOverlay(bgClient, "bead"), true);

    // User clicks Cancel mid-flight before createBead resolves
    findById(bgTree, "ov-task-cancel")._handlers.click({}, envBg.createCx());
    assert.equal(envBg.closeOverlayCalls.length, 1);

    let boardBgTree = renderWithGuard(envBg, () =>
      boardMod.renderBoard(boardBgView, envBg.createCx(), envBg.theme, bgClient.state),
    );
    const pendingBgId = collectIdsByPrefix(findById(boardBgTree, "board-col-Ready"), "board-card-pending-bead-").find(
      (id) => !id.endsWith("-project"),
    );
    assert.ok(pendingBgId, "pending card stays on Board after mid-flight Cancel");

    await Promise.resolve();
    await Promise.resolve();
    resolveBgCreate({
      id: "bd-bg-ok",
      title: "Detached task",
      status: "open",
      priority: 2,
      issue_type: "task",
      labels: ["project:alpha"],
    });
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();

    assert.equal(uiMod.hasPendingOverlay(bgClient, "bead"), false);
    assert.equal(envBg.closeOverlayCalls.length, 1, "must not double-close already cancelled overlay");
    boardBgTree = renderWithGuard(envBg, () =>
      boardMod.renderBoard(boardBgView, envBg.createCx(), envBg.theme, bgClient.state),
    );
    assert.ok(findById(findById(boardBgTree, "board-col-Ready"), "board-card-bd-bg-ok"));
    assert.equal(collectText(findById(boardBgTree, "board-card-bd-bg-ok-project")).join(""), "alpha");

    // Mid-flight close + failure rolls back pending bead and emits error toast
    nextShouldReject = true;
    const ovBg2 = createView("overlay", envBg.props, bgClient.state, { clientInstance: bgClient });
    ovBg2.overlayState.title = "Detached fail task";
    ovBg2.overlayState.project = "beta";
    const bgTree2 = renderWithGuard(envBg, () =>
      panelsMod.renderOverlay(ovBg2, envBg.createCx(), envBg.theme, bgClient.state),
    );
    findById(bgTree2, "ov-task-create")._handlers.click({}, doomedOverlayCx);
    assert.equal(uiMod.hasPendingOverlay(bgClient, "bead"), true);
    findById(bgTree2, "ov-task-cancel")._handlers.click({}, envBg.createCx());
    assert.equal(envBg.closeOverlayCalls.length, 2);

    await Promise.resolve();
    await Promise.resolve();
    rejectBgCreate(new Error("dolt bg failure"));
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();

    assert.equal(uiMod.hasPendingOverlay(bgClient, "bead"), false);
    boardBgTree = renderWithGuard(envBg, () =>
      boardMod.renderBoard(boardBgView, envBg.createCx(), envBg.theme, bgClient.state),
    );
    assert.equal(
      collectIdsByPrefix(boardBgTree, "board-card-pending-bead-").length,
      0,
      "failed mid-flight create must roll back pending card",
    );
    assert.equal(envBg.notifyCalls.at(-1)?.level, "error");
    assert.match(envBg.notifyCalls.at(-1)?.title || "", /Failed to create task/);
    assert.match(envBg.notifyCalls.at(-1)?.body || "", /dolt bg failure/);
  } finally {
    bgClient.stopBgLoop();
    await bgLoopPromise;
  }
});
