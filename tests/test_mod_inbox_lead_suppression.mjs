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

test("86. Awaiting merge beads waiting on a live agent lead stay on Board and out of Inbox, Attention Queue, counter, badge, and escalations", () => {
  const nowMs = Date.parse("2026-12-03T06:00:00Z");
  const oldIso = new Date(nowMs - 3600 * 1000).toISOString();
  const env = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "attention-counter", overlay: "ov-win-rev" },
    terminals: [
      {
        address: "t1g",
        state: "live",
        status: "idle",
        labels: { "team.agent": "planner", "team.title": "Planner Neon", "team.lead": "1" },
      },
      {
        address: "dev-box-01/t5",
        state: "live",
        status: "idle",
        labels: { "team.agent": "planner", "team.title": "Remote Lead", "team.lead": "1" },
      },
      {
        address: "t-dead",
        state: "finished",
        status: "idle",
        labels: { "team.agent": "planner", "team.lead": "1" },
      },
    ],
  });

  const state = makeBaseState({
    hasSynced: true,
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    agentProfiles: [{ slug: "planner", display_name: "Planner Neon", role: "Orchestrator" }],
    beads: [
      { id: "b-live-local", title: "Live local lead review", status: "in_progress", priority: 1, labels: ["stage:review"], updated_at: oldIso },
      { id: "b-live-remote", title: "Live remote lead review", status: "in_progress", priority: 1, labels: ["stage:review"], updated_at: oldIso },
      { id: "b-dead-term", title: "Finished lead review", status: "in_progress", priority: 1, labels: ["stage:review"], updated_at: oldIso },
      { id: "b-gone-term", title: "Missing lead review", status: "in_progress", priority: 1, labels: ["stage:review"], updated_at: oldIso },
      { id: "b-human-lead", title: "Human lead review", status: "in_progress", priority: 1, labels: ["stage:review"], updated_at: oldIso },
      { id: "b-empty-lead", title: "Empty lead review", status: "in_progress", priority: 1, labels: ["stage:review"], updated_at: oldIso },
      { id: "b-no-run", title: "No run review", status: "in_progress", priority: 1, labels: ["stage:review"], updated_at: oldIso },
    ],
    runs: [
      { id: "r-ll", bead_id: "b-live-local", agent: "coder", machine: "core:A-local", terminal: "core:A-local/t10", lead_addr: "core:A-local/t1g", status: "completed", started_at: oldIso, updated_at: oldIso },
      { id: "r-lr", bead_id: "b-live-remote", agent: "coder", machine: "core:B-remote", terminal: "core:B-remote/t11", lead_addr: "core:B-remote/t5", status: "completed", started_at: oldIso, updated_at: oldIso },
      { id: "r-dt", bead_id: "b-dead-term", agent: "coder", machine: "core:A-local", terminal: "core:A-local/t12", lead_addr: "core:A-local/t-dead", status: "completed", started_at: oldIso, updated_at: oldIso },
      { id: "r-gt", bead_id: "b-gone-term", agent: "coder", machine: "core:A-local", terminal: "core:A-local/t13", lead_addr: "core:A-local/t-gone", status: "completed", started_at: oldIso, updated_at: oldIso },
      { id: "r-hl", bead_id: "b-human-lead", agent: "coder", machine: "core:A-local", terminal: "core:A-local/t14", lead_addr: "human", status: "completed", started_at: oldIso, updated_at: oldIso },
      { id: "r-el", bead_id: "b-empty-lead", agent: "coder", machine: "core:A-local", terminal: "core:A-local/t15", lead_addr: "", status: "completed", started_at: oldIso, updated_at: oldIso },
    ],
  });

  // 1. Default collectAttentionItems & computeCounts include ONLY explicit human-owned reviews (b-human-lead);
  //    orphaned non-human agent reviews move to opt-in Fleet, and live-lead reviews stay on Board only.
  const attention = helpersMod.collectAttentionItems(state, env.agents, env.terminals);
  const reviewIds = attention.filter((it) => it.kind === "review_bead").map((it) => it.beadId);
  assert.deepEqual(reviewIds, ["b-human-lead"]);
  assert.equal(helpersMod.computeCounts(state, env.agents, env.terminals).askMe, 1);

  const allWithFleet = helpersMod.collectAttentionItems(state, env.agents, env.terminals, { includeFleet: true });
  const fleetReviewIds = allWithFleet
    .filter((it) => it.audience === "fleet" && it.kind === "review_bead")
    .map((it) => it.beadId);
  assert.deepEqual(fleetReviewIds, ["b-dead-term", "b-gone-term", "b-empty-lead", "b-no-run"]);

  // 2. Sidebar Inbox badge shows 1 (strictly Needs Human)
  const sbView = createView("sidebar", {}, state);
  const sbTree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  assert.ok(collectText(findById(sbTree, "team-nav-inbox")).includes("1"));
  assert.deepEqual(env.setBadgeCalls, ["1"]);

  // 3. Default Needs Human Inbox lists only b-human-lead; opt-in Fleet shows the 4 orphaned agent reviews
  const ibView = createView("panel", {}, state);
  const ibTree = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  const ibText = collectText(ibTree).join("\n");
  assert.ok(ibText.includes("Needs Human: 1"), `expected 'Needs Human: 1', got:\n${ibText}`);
  assert.ok(ibText.includes("1 item(s)"), `expected '1 item(s)', got:\n${ibText}`);
  assert.equal(findById(ibTree, "inbox-review-b-live-local"), null);
  assert.equal(findById(ibTree, "inbox-review-b-live-remote"), null);
  assert.equal(findById(ibTree, "inbox-review-b-dead-term"), null);
  assert.equal(findById(ibTree, "inbox-review-b-gone-term"), null);
  assert.equal(findById(ibTree, "inbox-review-b-empty-lead"), null);
  assert.equal(findById(ibTree, "inbox-review-b-no-run"), null);
  assert.ok(findById(ibTree, "inbox-review-b-human-lead"));

  findById(ibTree, "inbox-queue-filter-fleet")._handlers.click({}, env.createCx());
  const ibFleetTree = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  assert.equal(findById(ibFleetTree, "inbox-review-b-live-local"), null);
  assert.equal(findById(ibFleetTree, "inbox-review-b-live-remote"), null);
  assert.equal(findById(ibFleetTree, "inbox-review-b-human-lead"), null);
  assert.ok(findById(ibFleetTree, "inbox-review-b-dead-term"));
  assert.ok(findById(ibFleetTree, "inbox-review-b-gone-term"));
  assert.ok(findById(ibFleetTree, "inbox-review-b-empty-lead"));
  assert.ok(findById(ibFleetTree, "inbox-review-b-no-run"));
  findById(ibFleetTree, "inbox-queue-filter-all")._handlers.click({}, env.createCx());

  // Focus mode Attention Queue matches Needs Human
  ibView.inbox.focusMode = true;
  const focusTree = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  const focusListPane = findById(focusTree, "inbox-focus-list-pane");
  assert.ok(focusListPane);
  const focusListText = collectText(focusListPane).join("\n");
  assert.ok(!focusListText.includes("b-live-local"));
  assert.ok(!focusListText.includes("b-live-remote"));
  assert.ok(!focusListText.includes("b-dead-term"));
  assert.ok(focusListText.includes("b-human-lead"));
  assert.ok(findById(focusTree, "inbox-focus-row-0"));
  assert.equal(findById(focusTree, "inbox-focus-row-1"), null);

  // 4. Floating attention counter shows 1
  const winView = createView("overlay", env.props, state);
  const winTree = renderWithGuard(env, () => overlayRegistryMod.renderOverlay(winView, env.createCx(), env.theme, state));
  assert.equal(collectText(findById(winTree, "ov-attention-counter-count")).join(""), "1");

  // 5. Escalation rules evaluate only against Needs Human items (never live-lead or fleet reviews)
  const reviewEscCfg = {
    enabled: true,
    quietHours: { enabled: false, start: "22:00", end: "08:00", allowCritical: true },
    rules: [
      {
        id: "rule-review-toast",
        name: "Stale review alert",
        enabled: true,
        categories: ["review"],
        maxPriority: 2,
        minAgeSec: 60,
        action: "toast",
        cooldownSec: 300,
        webhookUrl: "",
      },
    ],
  };
  const escRes = helpersMod.runSidebarEscalations(sbView, state, attention, env.createCx(), {
    nowMs,
    config: reviewEscCfg,
  });
  assert.deepEqual(
    escRes.alerts.map((a) => a.item.beadId),
    ["b-human-lead"],
  );

  // 6. Board Awaiting merge column is unchanged and still shows ALL 7 beads with waits-on chips
  const bdView = createView("panel", {}, state);
  const bdTree = renderWithGuard(env, () => boardMod.renderBoard(bdView, env.createCx(), env.theme, state));
  const awaitingCol = findById(bdTree, "board-col-Awaiting merge");
  assert.ok(awaitingCol);
  for (const id of ["b-live-local", "b-live-remote", "b-dead-term", "b-gone-term", "b-human-lead", "b-empty-lead", "b-no-run"]) {
    assert.ok(findById(awaitingCol, `board-card-${id}`), `expected ${id} on Board Awaiting merge`);
  }
  assert.equal(collectText(findById(bdTree, "board-card-b-live-local-chip-waits_on")).join(""), "waits on: Planner Neon");
  assert.equal(collectText(findById(bdTree, "board-card-b-live-remote-chip-waits_on")).join(""), "waits on: Remote Lead");

  // 7. Assignment-only lead_addr fallback (no runs) also respects live vs human lead
  const assignOnlyState = makeBaseState({
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    beads: [
      { id: "b-assign-live", title: "Assign live lead", status: "in_progress", labels: ["stage:review"] },
      { id: "b-assign-human", title: "Assign human lead", status: "in_progress", labels: ["stage:review"] },
    ],
    assignments: [
      { bead_id: "b-assign-live", column: "Awaiting merge", lead_addr: "core:A-local/t1g" },
      { bead_id: "b-assign-human", column: "Awaiting merge", lead_addr: "human" },
    ],
  });
  const assignAtt = helpersMod.collectAttentionItems(assignOnlyState, env.agents, env.terminals);
  assert.deepEqual(assignAtt.map((i) => i.beadId), ["b-assign-human"]);
});

test("88. herdr-996.12: run-less stage:review child, live-lead review children, and open parent epic stay out of Inbox, Attention Queue, counter, badge, escalations, and waiting-parents while Board stays unchanged", () => {
  const nowMs = Date.parse("2026-12-03T18:40:00Z");
  const oldIso = new Date(nowMs - 3600 * 1000).toISOString();
  const env = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "attention-counter", overlay: "ov-win-996-12" },
    terminals: [
      {
        address: "t1g",
        state: "live",
        status: "idle",
        labels: { "team.agent": "planner", "team.title": "Local Lead", "team.lead": "1" },
      },
      {
        address: "dev-box-01/t1dg",
        state: "live",
        status: "idle",
        labels: { "team.agent": "swe-lead", "team.title": "MDBin Lead", "team.lead": "1", "team.project": "mdbin" },
      },
      {
        address: "dev-box-01/t1dv",
        state: "live",
        status: "idle",
        labels: { "team.agent": "security-reviewer", "team.parent": "dev-box-01/t1dg", "team.project": "mdbin" },
      },
      {
        address: "dev-box-01/t-dead",
        state: "finished",
        status: "idle",
        labels: { "team.agent": "swe-lead", "team.lead": "1" },
      },
    ],
  });

  const parentEpic = {
    id: "herdr-bz4",
    title: "MDBin v1.2.0 epic",
    status: "in_progress",
    priority: 1,
    issue_type: "epic",
    labels: ["project:mdbin", "stage:review"],
    updated_at: oldIso,
  };
  const bz4_22 = {
    id: "herdr-bz4.22",
    title: "Open-a-paste form",
    status: "in_progress",
    priority: 1,
    assignee: "impl-open-paste",
    parent: "herdr-bz4",
    parent_id: null,
    labels: ["agent:impl-open-paste", "project:mdbin", "stage:review"],
    updated_at: oldIso,
  };
  const bz4_26 = {
    id: "herdr-bz4.26",
    title: "Remediation POST /open",
    status: "in_progress",
    priority: 1,
    assignee: "impl-open-fix",
    parent: "herdr-bz4",
    parent_id: null,
    labels: ["agent:impl-open-fix", "project:mdbin", "stage:review"],
    updated_at: oldIso,
  };
  const bz4_31 = {
    id: "herdr-bz4.31",
    title: "Final polish",
    status: "in_progress",
    priority: 1,
    assignee: "impl-final-polish",
    parent: "herdr-bz4",
    parent_id: null,
    labels: ["agent:impl-final-polish", "project:mdbin", "stage:review"],
    updated_at: oldIso,
  };
  const bz4_27 = {
    id: "herdr-bz4.27",
    title: "Re-verify (Security)",
    status: "in_progress",
    priority: 1,
    assignee: "security-reviewer",
    parent: "herdr-bz4",
    parent_id: null,
    labels: ["agent:security-reviewer", "project:mdbin", "stage:review"],
    updated_at: oldIso,
  };
  const humanReview = {
    id: "b-human-ctrl",
    title: "Human review item",
    status: "in_progress",
    priority: 1,
    labels: ["project:mdbin", "stage:review"],
    updated_at: oldIso,
  };
  const deadLeadReview = {
    id: "b-dead-ctrl",
    title: "Dead remote lead review",
    status: "in_progress",
    priority: 1,
    labels: ["project:mdbin", "stage:review"],
    updated_at: oldIso,
  };
  const runlessHuman = {
    id: "b-runless-human",
    title: "Run-less human-assigned review",
    status: "in_progress",
    priority: 1,
    assignee: "human",
    labels: ["project:mdbin", "stage:review"],
    updated_at: oldIso,
  };

  const baseRuns = [
    {
      id: "r-lead-live",
      bead_id: "",
      agent: "swe-lead",
      status: "running",
      machine: "core:B-remote",
      terminal: "core:B-remote/t1dg",
      lead_addr: "",
      is_temp: false,
      identity_state: "canonical",
      project: "mdbin",
      started_at: oldIso,
      updated_at: oldIso,
    },
    {
      id: "r-sec-live",
      bead_id: "",
      agent: "security-reviewer",
      status: "running",
      machine: "core:B-remote",
      terminal: "core:B-remote/t1dv",
      lead_addr: "core:B-remote/t1dg",
      is_temp: false,
      identity_state: "canonical",
      project: "mdbin",
      started_at: oldIso,
      updated_at: oldIso,
    },
    {
      id: "r-22",
      bead_id: "herdr-bz4.22",
      agent: "impl-open-paste",
      status: "completed",
      machine: "core:B-remote",
      terminal: "core:B-remote/t1fy",
      lead_addr: "core:B-remote/t1dg",
      is_temp: true,
      identity_state: "canonical",
      project: "mdbin",
      started_at: oldIso,
      updated_at: oldIso,
    },
    {
      id: "r-26",
      bead_id: "herdr-bz4.26",
      agent: "impl-open-fix",
      status: "completed",
      machine: "core:B-remote",
      terminal: "core:B-remote/t1g0",
      lead_addr: "core:B-remote/t1dg",
      is_temp: true,
      identity_state: "canonical",
      project: "mdbin",
      started_at: oldIso,
      updated_at: oldIso,
    },
    {
      id: "r-31",
      bead_id: "herdr-bz4.31",
      agent: "impl-final-polish",
      status: "completed",
      machine: "core:B-remote",
      terminal: "core:B-remote/t1g2",
      lead_addr: "core:B-remote/t1dg",
      is_temp: true,
      identity_state: "canonical",
      project: "mdbin",
      started_at: oldIso,
      updated_at: oldIso,
    },
    {
      id: "r-hum",
      bead_id: "b-human-ctrl",
      agent: "coder",
      status: "completed",
      machine: "core:B-remote",
      terminal: "core:B-remote/t1h0",
      lead_addr: "human",
      is_temp: true,
      identity_state: "canonical",
      project: "mdbin",
      started_at: oldIso,
      updated_at: oldIso,
    },
    {
      id: "r-dead",
      bead_id: "b-dead-ctrl",
      agent: "coder",
      status: "completed",
      machine: "core:B-remote",
      terminal: "core:B-remote/t1h1",
      lead_addr: "core:B-remote/t-dead",
      is_temp: true,
      identity_state: "canonical",
      project: "mdbin",
      started_at: oldIso,
      updated_at: oldIso,
    },
  ];

  const baseAssignments = [
    { bead_id: "herdr-bz4", project: "mdbin", owner: "", lead_addr: "", column: "Awaiting merge", terminal_live: false, has_open_children: true },
    { bead_id: "herdr-bz4.22", project: "mdbin", owner: "impl-open-paste", lead_addr: "core:B-remote/t1dg", column: "Awaiting merge", terminal_live: false },
    { bead_id: "herdr-bz4.26", project: "mdbin", owner: "impl-open-fix", lead_addr: "core:B-remote/t1dg", column: "Awaiting merge", terminal_live: false },
    { bead_id: "herdr-bz4.31", project: "mdbin", owner: "impl-final-polish", lead_addr: "core:B-remote/t1dg", column: "Awaiting merge", terminal_live: false },
    { bead_id: "herdr-bz4.27", project: "mdbin", owner: "security-reviewer", owner_source: "bead", lead_addr: "", column: "Awaiting merge", terminal_live: false },
    { bead_id: "b-human-ctrl", project: "mdbin", owner: "coder", lead_addr: "human", column: "Awaiting merge", terminal_live: false },
    { bead_id: "b-dead-ctrl", project: "mdbin", owner: "coder", lead_addr: "core:B-remote/t-dead", column: "Awaiting merge", terminal_live: false },
    { bead_id: "b-runless-human", project: "mdbin", owner: "human", owner_source: "bead", lead_addr: "", column: "Awaiting merge", terminal_live: false },
  ];

  const state = makeBaseState({
    hasSynced: true,
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    agentProfiles: [
      { slug: "swe-lead", display_name: "MDBin Lead", role: "Orchestrator" },
      { slug: "security-reviewer", display_name: "Security Reviewer", role: "Reviewer" },
    ],
    beads: [parentEpic, bz4_22, bz4_26, bz4_31, bz4_27, humanReview, deadLeadReview, runlessHuman],
    runs: baseRuns,
    assignments: baseAssignments,
  });

  // 1. Direct shared predicate checks (b-dead-ctrl hands off to live mdbin project lead t1dg)
  assert.equal(helpersMod.operatorMustActOnReview(bz4_22, state, { terminals: env.terminals }), false);
  assert.equal(helpersMod.operatorMustActOnReview(bz4_26, state, { terminals: env.terminals }), false);
  assert.equal(helpersMod.operatorMustActOnReview(bz4_31, state, { terminals: env.terminals }), false);
  assert.equal(helpersMod.operatorMustActOnReview(bz4_27, state, { terminals: env.terminals }), false);
  assert.equal(helpersMod.operatorMustActOnReview(humanReview, state, { terminals: env.terminals }), true);
  assert.equal(helpersMod.operatorMustActOnReview(deadLeadReview, state, { terminals: env.terminals }), false);
  assert.equal(helpersMod.operatorMustActOnReview(runlessHuman, state, { terminals: env.terminals }), true);
  assert.equal(
    helpersMod.operatorMustActOnWaitingParent(parentEpic, [bz4_22, bz4_26, bz4_27, bz4_31], state, { terminals: env.terminals }),
    false,
  );

  // 2. collectAttentionItems & computeCounts see only the 2 explicitly human-owned reviews
  const att = helpersMod.collectAttentionItems(state, env.agents, env.terminals);
  assert.deepEqual(att.map((it) => it.beadId), ["b-human-ctrl", "b-runless-human"]);
  assert.equal(helpersMod.computeCounts(state, env.agents, env.terminals).askMe, 2);

  // 3. Sidebar Inbox badge shows 2
  const sbView = createView("sidebar", {}, state);
  const sbTree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  assert.ok(collectText(findById(sbTree, "team-nav-inbox")).includes("2"));
  assert.deepEqual(env.setBadgeCalls, ["2"]);

  // 4. Split Inbox & WAITING ON OPEN CHILDREN exclude all herdr-bz4* beads and handed-off b-dead-ctrl
  const ibView = createView("panel", {}, state);
  const ibTree = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  const ibText = collectText(ibTree).join("\n");
  assert.ok(ibText.includes("Needs Human: 2"));
  assert.equal(findById(ibTree, "inbox-review-herdr-bz4.22"), null);
  assert.equal(findById(ibTree, "inbox-review-herdr-bz4.26"), null);
  assert.equal(findById(ibTree, "inbox-review-herdr-bz4.31"), null);
  assert.equal(findById(ibTree, "inbox-review-herdr-bz4.27"), null);
  assert.equal(findById(ibTree, "inbox-review-b-dead-ctrl"), null);
  assert.equal(findById(ibTree, "inbox-waiting-parents"), null);
  assert.ok(findById(ibTree, "inbox-review-b-human-ctrl"));
  assert.ok(findById(ibTree, "inbox-review-b-runless-human"));

  // Also test parent epic with Needs You (stage:needs-human) still owned by live lead
  const needsParentState = {
    ...state,
    beads: [
      { ...parentEpic, labels: ["project:mdbin", "stage:needs-human"] },
      bz4_22, bz4_26, bz4_31, bz4_27, humanReview, deadLeadReview, runlessHuman,
    ],
    assignments: baseAssignments.map((a) => (a.bead_id === "herdr-bz4" ? { ...a, column: "Needs You" } : a)),
  };
  const ibNeedsParentTree = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, needsParentState));
  assert.equal(findById(ibNeedsParentTree, "inbox-waiting-parents"), null);

  // 5. Focus mode Attention Queue matches
  ibView.inbox.focusMode = true;
  const focusTree = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  const focusText = collectText(findById(focusTree, "inbox-focus-list-pane")).join("\n");
  assert.ok(!focusText.includes("herdr-bz4"));
  assert.ok(!focusText.includes("b-dead-ctrl"));
  assert.ok(focusText.includes("b-human-ctrl"));
  assert.ok(focusText.includes("b-runless-human"));

  // 6. Floating attention counter shows 2
  const winView = createView("overlay", env.props, state);
  const winTree = renderWithGuard(env, () => overlayRegistryMod.renderOverlay(winView, env.createCx(), env.theme, state));
  assert.equal(collectText(findById(winTree, "ov-attention-counter-count")).join(""), "2");

  // 7. Escalation rules evaluate only against the 2 Needs Human beads
  const escRes = helpersMod.runSidebarEscalations(sbView, state, att, env.createCx(), {
    nowMs,
    config: {
      enabled: true,
      quietHours: { enabled: false, start: "22:00", end: "08:00", allowCritical: true },
      rules: [{
        id: "r-rev",
        name: "Review SLA",
        enabled: true,
        categories: ["review"],
        maxPriority: 2,
        minAgeSec: 60,
        action: "toast",
        cooldownSec: 300,
        webhookUrl: "",
      }],
    },
  });
  assert.deepEqual(escRes.alerts.map((a) => a.item.beadId), ["b-human-ctrl", "b-runless-human"]);

  // 8. Overview Needs you filter does not surface Awaiting merge beads
  const ovView = createView("panel", {}, state);
  ovView.overview.loadedOnce = true;
  ovView.overview.filter = "needs_you";
  const ovTree = renderWithGuard(env, () => overviewMod.renderOverview(ovView, env.createCx(), env.theme, state));
  const ovText = collectText(ovTree).join("\n");
  assert.ok(!ovText.includes("herdr-bz4.22"));
  assert.ok(!ovText.includes("herdr-bz4.27"));

  // 9. Board Awaiting merge column stays unchanged and shows ALL 8 beads
  const bdView = createView("panel", {}, state);
  const bdTree = renderWithGuard(env, () => boardMod.renderBoard(bdView, env.createCx(), env.theme, state));
  const awaitCol = findById(bdTree, "board-col-Awaiting merge");
  assert.ok(awaitCol);
  for (const id of ["herdr-bz4", "herdr-bz4.22", "herdr-bz4.26", "herdr-bz4.27", "herdr-bz4.31", "b-human-ctrl", "b-dead-ctrl", "b-runless-human"]) {
    assert.ok(findById(awaitCol, `board-card-${id}`), `Board Awaiting merge must keep ${id}`);
  }
});

test("89. herdr-996.12: remote lead liveness works before remote terminals load, while identityStatus is pending, across canonical/alias/bare forms, and surfaces beads once lead is gone", () => {
  const nowMs = Date.parse("2026-12-03T18:40:00Z");
  const oldIso = new Date(nowMs - 3600 * 1000).toISOString();

  const parentEpic = { id: "herdr-bz4", title: "Epic", status: "open", labels: ["project:mdbin", "stage:review"], updated_at: oldIso };
  const childWithRun = { id: "herdr-bz4.22", title: "Child run", status: "in_progress", parent: "herdr-bz4", labels: ["project:mdbin", "stage:review"], updated_at: oldIso };
  const childNoRun = { id: "herdr-bz4.27", title: "Runless child", status: "in_progress", parent: "herdr-bz4", assignee: "security-reviewer", labels: ["agent:security-reviewer", "project:mdbin", "stage:review"], updated_at: oldIso };
  const humanCtrl = { id: "b-human", title: "Human ctrl", status: "in_progress", labels: ["project:mdbin", "stage:review"], updated_at: oldIso };

  const sharedRuns = [
    { id: "r-lead", bead_id: "", agent: "swe-lead", status: "running", machine: "core:B-remote", terminal: "core:B-remote/t1dg", lead_addr: "", is_temp: false, identity_state: "canonical", project: "mdbin", started_at: oldIso, updated_at: oldIso },
    { id: "r-22", bead_id: "herdr-bz4.22", agent: "coder", status: "completed", machine: "core:B-remote", terminal: "core:B-remote/t1fy", lead_addr: "core:B-remote/t1dg", is_temp: true, identity_state: "canonical", project: "mdbin", started_at: oldIso, updated_at: oldIso },
    { id: "r-hum", bead_id: "b-human", agent: "coder", status: "completed", machine: "core:B-remote", terminal: "core:B-remote/t1fz", lead_addr: "human", is_temp: true, identity_state: "canonical", project: "mdbin", started_at: oldIso, updated_at: oldIso },
  ];

  // 1. Desktop has NOT loaded remote terminals (terminals() = [] or only local t1g), hub has running lead run
  const envNoRemoteTerms = resetHerdrTestEnv({
    terminals: [{ address: "t1g", state: "live", status: "idle", labels: { "team.lead": "1" } }],
  });
  const unloadedState = makeBaseState({
    hasSynced: true,
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    beads: [parentEpic, childWithRun, childNoRun, humanCtrl],
    runs: sharedRuns,
  });
  const attUnloaded = helpersMod.collectAttentionItems(unloadedState, [], envNoRemoteTerms.terminals);
  assert.deepEqual(attUnloaded.map((i) => i.beadId), ["b-human"]);
  assert.equal(
    helpersMod.operatorMustActOnWaitingParent(parentEpic, [childWithRun, childNoRun], unloadedState, { terminals: envNoRemoteTerms.terminals }),
    false,
  );

  // 2. While identityStatus is still 'pending' (even with no running hub lead run yet), do not fall back to human
  const pendingState = makeBaseState({
    hasSynced: true,
    identityStatus: "pending",
    identityContext: null,
    beads: [parentEpic, childWithRun, childNoRun, humanCtrl],
    runs: sharedRuns.filter((r) => r.id !== "r-lead"),
  });
  const attPending = helpersMod.collectAttentionItems(pendingState, [], [{ address: "dev-box-01/t1dg", state: "live" }]);
  assert.deepEqual(attPending.map((i) => i.beadId), ["b-human"]);

  // 3. Canonical vs alias vs bare terminal matching preserves 3-core isolation:
  // local bare t1dg is LIVE, remote core:B-remote/t1dg is NOT in terminals and NOT running -> remote lead is dead!
  const envLocalSameId = resetHerdrTestEnv({
    terminals: [{ address: "t1dg", state: "live", status: "idle", labels: { "team.lead": "1" } }],
  });
  const deadRemoteState = makeBaseState({
    hasSynced: true,
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    beads: [parentEpic, childWithRun, childNoRun, humanCtrl],
    runs: sharedRuns.filter((r) => r.id !== "r-lead"),
  });
  const attDeadRemoteHuman = helpersMod.collectAttentionItems(deadRemoteState, [], envLocalSameId.terminals);
  assert.deepEqual(attDeadRemoteHuman.map((i) => i.beadId), ["b-human"]);
  const attDeadRemoteAll = helpersMod.collectAttentionItems(deadRemoteState, [], envLocalSameId.terminals, { includeFleet: true });
  assert.deepEqual(attDeadRemoteAll.map((i) => i.beadId), ["herdr-bz4.22", "herdr-bz4.27", "b-human"]);
  assert.equal(
    helpersMod.operatorMustActOnWaitingParent(parentEpic, [childWithRun, childNoRun], deadRemoteState, { terminals: envLocalSameId.terminals }),
    true,
  );

  // 4. Explicitly finished remote terminal in terminals() overrides stale 'running' hub run
  const envDeadRemoteTerm = resetHerdrTestEnv({
    terminals: [{ address: "dev-box-01/t1dg", state: "finished", status: "idle", labels: { "team.lead": "1" } }],
  });
  const attExplicitFinishedHuman = helpersMod.collectAttentionItems(unloadedState, [], envDeadRemoteTerm.terminals);
  assert.deepEqual(attExplicitFinishedHuman.map((i) => i.beadId), ["b-human"]);
  const attExplicitFinishedAll = helpersMod.collectAttentionItems(unloadedState, [], envDeadRemoteTerm.terminals, { includeFleet: true });
  assert.deepEqual(attExplicitFinishedAll.map((i) => i.beadId), ["herdr-bz4.22", "herdr-bz4.27", "b-human"]);

  // 5. Bare remote lead_addr ('t1dg' with machine='core:B-remote') resolves to remote core, not local
  const bareRemoteRunState = makeBaseState({
    hasSynced: true,
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    beads: [childWithRun],
    runs: [{
      id: "r-22-bare",
      bead_id: "herdr-bz4.22",
      agent: "coder",
      status: "completed",
      machine: "core:B-remote",
      terminal: "core:B-remote/t1fy",
      lead_addr: "t1dg",
      is_temp: true,
      project: "mdbin",
    }],
  });
  assert.equal(helpersMod.operatorMustActOnReview(childWithRun, bareRemoteRunState, { terminals: envLocalSameId.terminals }), true);
  const envRemoteLive = resetHerdrTestEnv({
    terminals: [{ address: "dev-box-01/t1dg", state: "live", status: "idle", labels: { "team.lead": "1" } }],
  });
  assert.equal(helpersMod.operatorMustActOnReview(childWithRun, bareRemoteRunState, { terminals: envRemoteLive.terminals }), false);
});

test("90. Runless unassigned project reviews and lead-owned stage:failed beads stay with live project lead, stage:needs-human always surfaces, and Needs You cards have inline actions", async () => {
  const oldIso = "2026-12-15T10:00:00Z";
  const env = resetHerdrTestEnv({
    terminals: [
      {
        address: "dev-box-01/t1sj",
        state: "live",
        status: "idle",
        labels: { "team.lead": "1", "team.agent": "planner", "team.project": "nx-it-sre", "team.title": "SRE" },
      },
      {
        address: "dev-box-01/t1v9",
        state: "live",
        status: "idle",
        labels: { "team.agent": "devops", "team.project": "nx-it-sre", "team.parent": "dev-box-01/t1sj" },
      },
    ],
  });
  env.agents = [
    { address: "dev-box-01/t1sj", status: "idle", focused: false },
    { address: "dev-box-01/t1v9", status: "idle", focused: false },
  ];

  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const beads = [
    { id: "b-runless-proj-rev", title: "Runless SRE review", status: "open", priority: 1, labels: ["project:nx-it-sre", "stage:review"], updated_at: oldIso },
    { id: "b-runless-nolead-rev", title: "Orphan project review", status: "open", priority: 1, labels: ["project:other-proj", "stage:review"], updated_at: oldIso },
    { id: "b-runless-human-rev", title: "Human review", status: "open", priority: 1, assignee: "human", labels: ["project:nx-it-sre", "stage:review"], updated_at: oldIso },
    { id: "b-lead-failed", title: "Lead-owned failed subtask", status: "in_progress", priority: 1, assignee: "devops", labels: ["agent:devops", "project:nx-it-sre", "stage:failed"], updated_at: oldIso },
    { id: "b-lead-needs-human", title: "Explicit needs human", status: "in_progress", priority: 1, assignee: "devops", labels: ["agent:devops", "project:nx-it-sre", "stage:needs-human"], updated_at: oldIso },
    { id: "b-nolead-failed", title: "Failed with no lead", status: "in_progress", priority: 1, assignee: "devops", labels: ["agent:devops", "project:other-proj", "stage:failed"], updated_at: oldIso },
  ];
  const assignments = [
    { bead_id: "b-runless-proj-rev", column: "Awaiting merge", project: "nx-it-sre", owner: "", terminal: "", terminal_live: false, lead_addr: "" },
    { bead_id: "b-runless-nolead-rev", column: "Awaiting merge", project: "other-proj", owner: "", terminal: "", terminal_live: false, lead_addr: "" },
    { bead_id: "b-runless-human-rev", column: "Awaiting merge", project: "nx-it-sre", owner: "human", terminal: "", terminal_live: false, lead_addr: "" },
    { bead_id: "b-lead-failed", column: "Needs You", project: "nx-it-sre", owner: "devops", terminal: "core:B-remote/t1v9", terminal_live: true, lead_addr: "core:B-remote/t1sj" },
    { bead_id: "b-lead-needs-human", column: "Needs You", project: "nx-it-sre", owner: "devops", terminal: "core:B-remote/t1v9", terminal_live: true, lead_addr: "core:B-remote/t1sj" },
    { bead_id: "b-nolead-failed", column: "Needs You", project: "other-proj", owner: "devops", terminal: "", terminal_live: false, lead_addr: "" },
  ];
  const state = makeBaseState({
    hasSynced: true,
    identityStatus: "ready",
    identityContext: idCtx,
    agentProfiles: [
      { slug: "planner", display_name: "SRE", role: "Orchestrator" },
      { slug: "devops", display_name: "DevOps", role: "Implementer" },
    ],
    beads,
    assignments,
  });

  // 1. Default Needs Human surfaces ONLY explicit stage:needs-human and human-assigned beads;
  //    orphaned non-human beads move to opt-in Fleet, and live-project-lead beads stay on Board only.
  const att = helpersMod.collectAttentionItems(state, env.agents, env.terminals);
  assert.deepEqual(
    att.map((it) => it.beadId).sort(),
    ["b-lead-needs-human", "b-runless-human-rev"],
  );
  const attWithFleet = helpersMod.collectAttentionItems(state, env.agents, env.terminals, { includeFleet: true });
  assert.deepEqual(
    attWithFleet.filter((it) => it.audience === "fleet").map((it) => it.beadId).sort(),
    ["b-nolead-failed", "b-runless-nolead-rev"],
  );

  // 2. Needs Human card renders Open Room (when live), Move to Ready, two-click Close, and Open Detail
  const ibView = createView("panel", {}, state);
  let movedArgs = null;
  let closedArgs = null;
  ibView.client.moveBeadToColumn = async (bead, col) => {
    movedArgs = { id: bead.id, col };
    return { ...bead, status: "open", labels: ["agent:devops", "project:nx-it-sre"] };
  };
  ibView.client.closeBead = async (id, reason) => {
    closedArgs = { id, reason };
    return { id, status: "closed" };
  };
  ibView.refreshBeadAfterMutation = async () => null;
  ibView.refreshHubAfterMutation = async () => null;

  let tree = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  assert.equal(findById(tree, "inbox-needs-b-lead-failed"), null);
  assert.equal(findById(tree, "inbox-review-b-runless-proj-rev"), null);
  assert.equal(findById(tree, "inbox-needs-b-nolead-failed"), null);
  assert.equal(findById(tree, "inbox-review-b-runless-nolead-rev"), null);

  const roomBtn = findById(tree, "inbox-needs-room-b-lead-needs-human");
  const readyBtn = findById(tree, "inbox-needs-ready-b-lead-needs-human");
  const closeBtn = findById(tree, "inbox-needs-close-b-lead-needs-human");
  const openBtn = findById(tree, "inbox-needs-open-b-lead-needs-human");
  assert.ok(roomBtn && readyBtn && closeBtn && openBtn, "expected all 4 actions on live Needs Human card");

  // Open Room focuses live worker terminal
  env.runCalls.length = 0;
  roomBtn._handlers.click({}, env.createCx());
  assert.ok(env.runCalls.some((c) => c.cmd === "agent.focus" && c.args.terminal === "dev-box-01/t1v9"));

  // Move to Ready calls moveBeadToColumn(..., "Ready")
  readyBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(movedArgs, { id: "b-lead-needs-human", col: "Ready" });

  // Switch to opt-in Fleet filter to inspect & act on orphaned agent beads
  findById(tree, "inbox-queue-filter-fleet")._handlers.click({}, env.createCx());
  tree = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  assert.ok(findById(tree, "inbox-needs-b-nolead-failed"));
  assert.ok(findById(tree, "inbox-review-b-runless-nolead-rev"));
  assert.equal(findById(tree, "inbox-needs-room-b-nolead-failed"), null, "Open Room hidden when no live terminal");

  // Two-click Close on Fleet bead: first click arms Confirm Close without closing; second click closes
  const closeNoLead = findById(tree, "inbox-needs-close-b-nolead-failed");
  closeNoLead._handlers.click({}, env.createCx());
  assert.equal(closedArgs, null);
  assert.equal(ibView.inbox.confirmCloseNeedsBeadId, "b-nolead-failed");
  tree = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  const confirmBtn = findById(tree, "inbox-needs-close-b-nolead-failed");
  assert.match(collectText(confirmBtn).join(""), /Confirm Close/);
  confirmBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(closedArgs, { id: "b-nolead-failed", reason: "Closed from Inbox" });
});

test("91. Needs Human strictly excludes agent fleet alerts, surfaces closed-bead Shepherd proposals, and hands off restarted project Lead reviews", () => {
  const nowIso = "2026-12-17T12:00:00Z";
  const env = resetHerdrTestEnv({
    terminals: [
      {
        address: "dev-box-01/t1sj",
        state: "finished",
        status: "idle",
        labels: { "team.lead": "1", "team.agent": "planner", "team.project": "nx-it-sre" },
      },
      {
        address: "dev-box-01/t1xf",
        state: "live",
        status: "idle",
        labels: { "team.lead": "1", "team.agent": "planner", "team.project": "nx-it-sre" },
      },
    ],
    agents: [{ address: "dev-box-01/t1xf", status: "idle", focused: false }],
  });

  const state = makeBaseState({
    hasSynced: true,
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    hubFeatures: ["snapshot", "context_rules", "shepherd_copilot"],
    beads: [
      { id: "sre-rev-1", title: "Old lead review", status: "in_progress", labels: ["project:nx-it-sre", "stage:review"], updated_at: nowIso },
      { id: "orphan-rev", title: "Unowned project review", status: "in_progress", labels: ["project:abandoned", "stage:review"], updated_at: nowIso },
      { id: "orphan-fail", title: "Unowned failed task", status: "in_progress", labels: ["project:abandoned", "stage:failed"], updated_at: nowIso },
      { id: "b-closed-retro", title: "Closed retro bead", status: "closed", labels: ["project:docroom"], updated_at: nowIso },
      { id: "b-closed-triage", title: "Closed triage bead", status: "closed", labels: ["project:docroom"], updated_at: nowIso },
    ],
    runs: [
      {
        id: "r-sre-rev",
        bead_id: "sre-rev-1",
        agent: "devops",
        project: "nx-it-sre",
        machine: "core:B-remote",
        terminal: "core:B-remote/t1v9",
        lead_addr: "core:B-remote/t1sj",
        status: "completed",
        started_at: nowIso,
      },
      {
        id: "r-orphan-stall",
        bead_id: "orphan-fail",
        agent: "coder",
        project: "abandoned",
        machine: "core:B-remote",
        terminal: "core:B-remote/t9z",
        lead_addr: "",
        status: "exited_unreported",
        started_at: nowIso,
      },
      {
        id: "r-agent-queue",
        bead_id: "",
        agent: "coder",
        project: "nx-it-sre",
        machine: "core:B-remote",
        terminal: "core:B-remote/t8z",
        lead_addr: "core:B-remote/t1xf",
        status: "running",
        stall_reason: "provider_error",
        stall_detail: "rate limited",
        started_at: nowIso,
      },
    ],
    messages: [
      {
        id: "m-queued-agent",
        from_addr: "core:B-remote/t1xf",
        to_addr: "core:B-remote/t8z",
        project: "abandoned",
        status: "queued",
        body: "Continue task",
        created_at: nowIso,
      },
      {
        id: "m-agent-fail",
        from_addr: "core:B-remote/t1xf",
        to_addr: "core:B-remote/t9z",
        project: "abandoned",
        kind: "request",
        status: "failed",
        last_error: "target terminal exited",
        body: "Agent to agent",
        created_at: nowIso,
      },
    ],
    copilotProposals: [
      {
        id: "cop-rule-closed",
        kind: "context_rule",
        status: "pending",
        target_audience: "operator",
        project: "docroom",
        bead_id: "b-closed-retro",
        title: "Retro context rule from closed bead",
        summary: "Always run smoke check.",
        payload: { name: "Smoke check", body: "Always run smoke check." },
        created_at: nowIso,
      },
      {
        id: "cop-upkeep-closed",
        kind: "memory_upkeep",
        status: "pending",
        target_audience: "operator",
        project: "docroom",
        bead_id: "b-closed-retro",
        title: "Memory upkeep digest",
        summary: "Tighten role memory.",
        payload: { project: "docroom", roles: [], doc_rewrites: [] },
        created_at: nowIso,
      },
      {
        id: "cop-rk-closed",
        kind: "repo_knowledge",
        status: "pending",
        target_audience: "operator",
        project: "docroom",
        bead_id: "b-closed-retro",
        title: "Repo knowledge update",
        summary: "Update ref doc.",
        payload: { path: ".agent/project/REF/REF-Test.md", markdown: "- Keep updated." },
        created_at: nowIso,
      },
      {
        id: "cop-triage-closed",
        kind: "triage",
        status: "pending",
        target_audience: "operator",
        project: "docroom",
        bead_id: "b-closed-triage",
        title: "Stale triage for closed bead",
        summary: "Should stay suppressed.",
        recommended_action: "retry",
        payload: { bead_id: "b-closed-triage" },
        created_at: nowIso,
      },
      {
        id: "cop-rule-lead-only",
        kind: "context_rule",
        status: "pending",
        target_audience: "lead",
        project: "docroom",
        bead_id: "b-closed-retro",
        title: "Lead-only rule",
        summary: "Not for operator.",
        payload: { name: "Lead rule", body: "Lead only" },
        created_at: nowIso,
      },
    ],
  });

  // 1. Restarted project Lead (t1sj finished -> t1xf live on nx-it-sre) adopts sre-rev-1 via handoff
  const ownership = helpersMod.resolveBeadOwnership(state.beads[0], state, { terminals: env.terminals });
  assert.equal(ownership.liveLead, true);
  assert.equal(ownership.reason, "live_project_lead_handoff");

  // 2. Default Needs Human & red badge contain ONLY the 3 operator proposals on closed beads
  //    (closed triage, lead-only rule, and all agent fleet items are excluded)
  const humanItems = helpersMod.collectAttentionItems(state, env.agents, env.terminals);
  assert.deepEqual(
    humanItems.map((it) => it.id).sort(),
    [
      "copilot_memory_upkeep:cop-upkeep-closed",
      "copilot_repo_knowledge:cop-rk-closed",
      "copilot_rule:cop-rule-closed",
    ],
  );
  assert.equal(helpersMod.computeCounts(state, env.agents, env.terminals).askMe, 3);

  // 3. Opt-in Fleet contains orphaned review, stalled run, stalled queue, and agent-to-agent failed message
  //    (and NOT sre-rev-1 because live replacement lead t1xf owns nx-it-sre)
  const allItems = helpersMod.collectAttentionItems(state, env.agents, env.terminals, { includeFleet: true });
  const fleetIds = allItems.filter((it) => it.audience === "fleet").map((it) => it.id).sort();
  assert.deepEqual(fleetIds, [
    "failed_message:m-agent-fail",
    "review_bead:orphan-rev",
    "stalled_agent_queue:r-agent-queue",
    "stalled_run:r-orphan-stall",
  ]);
  for (const it of allItems.filter((x) => x.audience === "fleet")) {
    assert.equal(it.notifiable, false, `fleet item ${it.id} must never be notifiable`);
  }

  // 4. Inbox renders the 3 proposals in Needs Human and the 4 fleet alerts only when Fleet is clicked
  const ibView = createView("panel", {}, state);
  const humanTree = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  const humanText = collectText(humanTree).join("\n");
  assert.ok(humanText.includes("Needs Human: 3"));
  assert.ok(findById(humanTree, "inbox-copilot-rule-cop-rule-closed"));
  assert.ok(findById(humanTree, "inbox-copilot-memory-upkeep-cop-upkeep-closed"));
  assert.ok(findById(humanTree, "inbox-copilot-knowledge-cop-rk-closed"));
  assert.equal(findById(humanTree, "inbox-review-orphan-rev"), null);
  assert.equal(findById(humanTree, "inbox-run-r-orphan-stall"), null);
  assert.equal(findById(humanTree, "inbox-failed-msg-m-agent-fail"), null);

  findById(humanTree, "inbox-queue-filter-fleet")._handlers.click({}, env.createCx());
  const fleetTree = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  assert.ok(findById(fleetTree, "inbox-review-orphan-rev"));
  assert.ok(findById(fleetTree, "inbox-run-r-orphan-stall"));
  assert.ok(findById(fleetTree, "inbox-stalled-queue-r-agent-queue"));
  assert.ok(findById(fleetTree, "inbox-failed-msg-m-agent-fail"));
  assert.equal(findById(fleetTree, "inbox-review-sre-rev-1"), null);
});
