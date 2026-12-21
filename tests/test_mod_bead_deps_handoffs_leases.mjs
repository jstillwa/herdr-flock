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

test("79. Task Detail (bead-detail) renders blockers & dependents, navigates on click, adds/removes blockers via bd serve, and uses zero render set_value()", async () => {
  const env = resetHerdrTestEnv();
  const detailCalls = [];
  const state = makeBaseState({
    beads: [
      { id: "bd-parent", title: "Parent Epic", status: "open", issue_type: "epic", priority: 1, labels: ["project:demo"] },
      { id: "bd-1", title: "First blocker", status: "open", issue_type: "task", priority: 2, labels: ["project:demo"] },
      { id: "bd-2", title: "Target bead", status: "open", issue_type: "task", priority: 2, labels: ["project:demo"] },
      { id: "bd-3", title: "Downstream dependent", status: "open", issue_type: "task", priority: 3, labels: ["project:demo"] },
      { id: "bd-child", title: "Open child", status: "open", issue_type: "task", priority: 2, parent_id: "bd-2", labels: ["project:demo"] },
    ],
  });

  let currentDetail = {
    id: "bd-2",
    title: "Target bead",
    status: "open",
    issue_type: "task",
    priority: 2,
    labels: ["project:demo"],
    description: "Needs bd-1 first.",
    comments: [],
    dependencies: [
      { id: "bd-parent", title: "Parent Epic", status: "open", dependency_type: "parent-child" },
      { id: "bd-1", title: "First blocker", status: "open", dependency_type: "blocks" },
      { id: "bd-0", title: "Already closed blocker", status: "closed", dependency_type: "blocks" },
    ],
    dependents: [
      { id: "bd-child", title: "Open child", status: "open", dependency_type: "parent-child" },
      { id: "bd-3", title: "Downstream dependent", status: "open", dependency_type: "blocks" },
    ],
  };

  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    const method = String(init.method || "GET").toUpperCase();
    const body = init.body ? JSON.parse(init.body) : null;
    detailCalls.push({ method, url, body });
    if (method === "GET" && url.includes("/v0/beads/issues/bd-2")) {
      return { ok: true, status: 200, text: async () => JSON.stringify(currentDetail) };
    }
    if (method === "POST" && url.endsWith("/v0/beads/dependencies:remove")) {
      currentDetail = {
        ...currentDetail,
        dependencies: currentDetail.dependencies.filter((d) => d.id !== body.depends_on_id),
      };
      return { ok: true, status: 200, text: async () => JSON.stringify({ removed: true }) };
    }
    if (method === "POST" && url.endsWith("/v0/beads/dependencies:add")) {
      const edge = body.edges[0];
      currentDetail = {
        ...currentDetail,
        dependencies: [
          ...currentDetail.dependencies,
          { id: edge.depends_on_id, title: "New blocker", status: "open", dependency_type: edge.type },
        ],
      };
      return { ok: true, status: 200, text: async () => JSON.stringify({ added: 1 }) };
    }
    return { ok: true, status: 200, text: async () => "{}" };
  };
  try {
    env.props = { role: "overlay", overlay: "ov-bd-deps", overlayKind: "bead-detail", beadId: "bd-2" };
    const bdView = createView("overlay", env.props, state);
    bdView.client = new clientMod.TeamClient();
    Object.assign(bdView.client.state, state);
    bdView.client.configLoaded = true;
    bdView.client.bdToken = "bd-tok";
    overlayRegistryMod.mountOverlay(bdView, env.props, env.createCx(), lifecycleMod.makeSleepFn);
    await env.flushSpawns();

    const tree1 = renderWithGuard(env, () => panelsMod.renderOverlay(bdView, env.createCx(), env.theme, state));
    const checkTooltips = (node, label) => {
      const stack = [node];
      while (stack.length > 0) {
        const cur = stack.pop();
        if (!cur || typeof cur !== "object") continue;
        if (typeof cur._handlers?.click === "function") {
          const tips = (cur._calls || []).filter(([m]) => m === "tooltip");
          const tip = tips.length ? tips[tips.length - 1][1]?.[0] : "";
          assert.ok(typeof tip === "string" && tip.trim(), `${label}: missing tooltip on ${cur._id || cur.tag}`);
        }
        for (const ch of cur._children || []) stack.push(ch);
      }
    };
    checkTooltips(tree1, "bead-detail-deps");

    const blockersSec = findById(tree1, "ov-bead-blockers");
    const dependentsSec = findById(tree1, "ov-bead-dependents");
    const childrenSec = findById(tree1, "ov-bead-open-children");
    assert.ok(blockersSec, "expected ov-bead-blockers section");
    assert.ok(dependentsSec, "expected ov-bead-dependents section");
    assert.ok(childrenSec, "expected ov-bead-open-children section");
    assert.ok(collectText(blockersSec).join(" ").includes("BLOCKERS (2)"));
    assert.ok(collectText(dependentsSec).join(" ").includes("DEPENDENTS (1)"));
    // parent-child stays in OPEN CHILDREN and is not duplicated in BLOCKERS or DEPENDENTS
    assert.equal(findById(tree1, "ov-bead-blocker-bd-parent"), null);
    assert.equal(findById(tree1, "ov-bead-dependent-bd-child"), null);
    assert.ok(findById(tree1, "ov-bead-blocker-bd-1"));
    assert.ok(findById(tree1, "ov-bead-blocker-bd-0"));
    assert.ok(findById(tree1, "ov-bead-dependent-bd-3"));

    // Clicking blocker/dependent opens its bead-detail overlay
    findById(tree1, "ov-bead-blocker-bd-1")._handlers.click({}, env.createCx());
    assert.equal(env.closeOverlayCalls.at(-1).id, "ov-bd-deps");
    assert.equal(env.openOverlayCalls.at(-1).props.overlayKind, "bead-detail");
    assert.equal(env.openOverlayCalls.at(-1).props.beadId, "bd-1");

    findById(tree1, "ov-bead-dependent-bd-3")._handlers.click({}, env.createCx());
    assert.equal(env.openOverlayCalls.at(-1).props.beadId, "bd-3");

    // Removing a blocker calls POST /v0/beads/dependencies:remove and refreshes detail
    findById(tree1, "ov-bead-dep-rm-bd-1")._handlers.click({}, env.createCx());
    await env.flushSpawns();
    const rmCall = detailCalls.find((c) => c.url.endsWith("/v0/beads/dependencies:remove"));
    assert.ok(rmCall);
    assert.deepEqual(rmCall.body, { actor: "herdr-team", issue_id: "bd-2", depends_on_id: "bd-1" });
    const tree2 = renderWithGuard(env, () => panelsMod.renderOverlay(bdView, env.createCx(), env.theme, state));
    assert.equal(findById(tree2, "ov-bead-blocker-bd-1"), null);
    assert.match(collectText(findById(tree2, "ov-bead-status")).join(""), /Removed dependency on bd-1/);

    // Adding a blocker calls POST /v0/beads/dependencies:add, refreshes detail, and clears input
    bdView.overlayState.blockerInputText = "bd-4";
    const tree3 = renderWithGuard(env, () => panelsMod.renderOverlay(bdView, env.createCx(), env.theme, state));
    findById(tree3, "ov-bead-dep-add-submit")._handlers.click({}, env.createCx());
    await env.flushSpawns();
    const addCall = detailCalls.find((c) => c.url.endsWith("/v0/beads/dependencies:add"));
    assert.ok(addCall);
    assert.deepEqual(addCall.body, {
      actor: "herdr-team",
      edges: [{ issue_id: "bd-2", depends_on_id: "bd-4", type: "blocks" }],
    });
    assert.equal(bdView.overlayState.blockerInputText, "");
    const tree4 = renderWithGuard(env, () => panelsMod.renderOverlay(bdView, env.createCx(), env.theme, state));
    assert.ok(findById(tree4, "ov-bead-blocker-bd-4"));
    assert.match(collectText(findById(tree4, "ov-bead-status")).join(""), /Added blocker bd-4/);

    // Self-dependency input disables Add blocker button
    bdView.overlayState.blockerInputText = "bd-2";
    const treeSelf = renderWithGuard(env, () => panelsMod.renderOverlay(bdView, env.createCx(), env.theme, state));
    assert.equal(findById(treeSelf, "ov-bead-dep-add-submit")._handlers.click, undefined);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("83. Handoff contract in snapshot, Room Drawer, Task Detail, Inbox, and Approve & Close verification gate downgrade handling", async () => {
  const env = resetHerdrTestEnv();
  const client = new clientMod.TeamClient();
  client.configLoaded = true;
  await client.applyHubSnapshot({
    api_version: 1,
    features: ["snapshot", "handoffs"],
    agents: [{ slug: "coder", name: "Coder", harness: "pi", model: "x" }],
    handoffs: [
      {
        id: "h-1",
        bead_id: "bd-h1",
        run_id: "r-h1",
        outcome: "review",
        artifacts: ["sha:abc123"],
        files: ["src/a.py", "tests/test_a.py"],
        verification: { cmd: "pytest -q", exit_code: 0 },
        next: "Merge branch bead/bd-h1",
        created_at: "2026-12-01T00:02:00Z",
      },
      {
        id: "h-0",
        bead_id: "bd-h1",
        run_id: "r-h1",
        outcome: "review",
        artifacts: [],
        files: ["src/a.py"],
        verification: { cmd: "pytest -q", exit_code: 1 },
        next: "Fix failing test",
        created_at: "2026-12-01T00:01:00Z",
      },
      {
        id: "h-2",
        bead_id: "bd-h2",
        run_id: "r-h2",
        outcome: "review",
        artifacts: [],
        files: ["src/b.py"],
        verification: { cmd: "pytest -q", exit_code: 2 },
        next: "Fix failure in b.py",
        created_at: "2026-12-01T00:03:00Z",
      },
    ],
  });
  assert.equal(client.state.handoffs.length, 3);
  const byBead = helpersMod.indexLatestHandoffsByBead(client.state.handoffs);
  assert.equal(byBead["bd-h1"].id, "h-1");
  assert.equal(helpersMod.isVerificationPassing(byBead["bd-h1"]), true);
  assert.equal(helpersMod.isVerificationPassing(byBead["bd-h2"]), false);

  const state = makeBaseState({
    beads: [
      { id: "bd-h1", title: "Verified review bead", status: "in_progress", labels: ["stage:review"] },
      { id: "bd-h2", title: "Failed verify bead", status: "in_progress", labels: ["stage:review"] },
    ],
    runs: [
      { id: "r-h1", bead_id: "bd-h1", agent: "coder", machine: "core:local-core-1", lead_addr: "human", status: "completed", outcome: "review", started_at: "2026-12-01T00:00:00Z" },
      { id: "r-h2", bead_id: "bd-h2", agent: "coder", machine: "core:local-core-1", lead_addr: "human", status: "completed", outcome: "review", started_at: "2026-12-01T00:00:00Z" },
    ],
    handoffs: client.state.handoffs,
  });

  // 1. Inbox displays verification pills and handles downgraded done -> review without falsely claiming Closed
  const ibView = createView("panel", {}, state);
  ibView.client.runTeamCli = async () => ({
    ok: true,
    data: {
      bead_id: "bd-h2",
      outcome: "review",
      requested_outcome: "done",
      verification_gate: {
        required: true,
        passed: false,
        downgraded: true,
        reason: "Verification command 'pytest -q' failed (exit_code=2); outcome 'done' landed in 'review'.",
      },
    },
  });
  const ibTree = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, state));
  assert.match(collectText(findById(ibTree, "inbox-review-verify-bd-h1")).join(""), /verified: pytest -q \(exit 0\)/);
  assert.match(collectText(findById(ibTree, "inbox-review-verify-bd-h2")).join(""), /verify failed: pytest -q \(exit 2\)/);
  assert.match(collectText(findById(ibTree, "inbox-review-bd-h1")).join(" "), /Next: Merge branch bead\/bd-h1/);

  findById(ibTree, "inbox-review-approve-bd-h2")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(ibView.inbox.askStatus, "");
  assert.match(ibView.inbox.askError, /exit_code=2/);

  // 2. Room Drawer renders HANDOFF section and completeActiveBead surfaces gate downgrade
  const roomView = createView("room-drawer", {}, state);
  roomView.client.runTeamCli = ibView.client.runTeamCli;
  roomView.client.getBeadDetail = async () => state.beads[1];
  const drawerTree = renderWithGuard(env, () =>
    drawerBeadMod.renderBeadDrawerTab(roomView, env.theme, state, { bead: state.beads[0], run: state.runs[0] }, "bd-h1", state.runs[0]),
  );
  const handoffNode = findById(drawerTree, "room-drawer-handoff");
  assert.ok(handoffNode, "Room drawer should render handoff section");
  assert.match(collectText(findById(drawerTree, "room-drawer-handoff-verify")).join(""), /verified: pytest -q \(exit 0\)/);
  assert.match(collectText(handoffNode).join(" "), /Files: src\/a\.py, tests\/test_a\.py/);
  assert.match(collectText(handoffNode).join(" "), /Artifacts: sha:abc123/);

  roomView.drawerTargetBeadId = "bd-h2";
  lifecycleMod.completeActiveBead(roomView, env.createCx(), "bd-h2", "done");
  await env.flushSpawns();
  assert.match(roomView.drawerError, /exit_code=2/);

  // 3. Task Detail renders LATEST HANDOFF and omits Approve & Close
  env.props = { role: "overlay", overlay: "ov-bd-h2", overlayKind: "bead-detail", beadId: "bd-h2" };
  const bdOv = createView("overlay", env.props, state);
  bdOv.overlayState.beadDetail = { ...state.beads[1], comments: [] };
  bdOv.client.runTeamCli = ibView.client.runTeamCli;
  const bdTree = renderWithGuard(env, () => panelsMod.renderOverlay(bdOv, env.createCx(), env.theme, state));
  const ovHandoff = findById(bdTree, "ov-bead-handoff");
  assert.ok(ovHandoff, "Bead detail should render LATEST HANDOFF section");
  assert.match(collectText(findById(bdTree, "ov-bead-handoff-verify")).join(""), /verify failed: pytest -q \(exit 2\)/);
  assert.equal(findById(bdTree, "ov-bead-approve-close"), null, "Task Detail footer must not render Approve & Close");
});

test("84. Leases feature in /snapshot and breaker escalation badge in Bead Detail & Room Drawer", async () => {
  const env = resetHerdrTestEnv({
    terminals: [
      {
        address: "t1",
        name: "coder",
        state: "live",
        status: "working",
        turn: 3,
        labels: { "team.agent": "coder", "team.bead": "bd-esc" },
      },
    ],
    focused: { agent: "t1" },
  });
  const idCtx = helpersMod.buildIdentityContext(
    { core: { id: "A-local", name: "mac" } },
    { machines: [] },
  );
  const prevFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.includes("/v0/beads/issues")) {
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({
          items: [{ id: "bd-esc", title: "Escalated bead", status: "in_progress", priority: 1, assignee: "coder", labels: [] }],
          has_more: false,
        }),
      };
    }
    if (u.includes("/v0/beads/ready")) {
      return { ok: true, status: 200, text: async () => JSON.stringify({ items: [], has_more: false }) };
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
        headers: { get: () => '"rev-101"' },
        text: async () => JSON.stringify({
          revision: 101,
          api_version: 1,
          features: ["snapshot", "context_rules", "webhooks", "activity", "agents_convert", "assignments", "leases"],
          identity_version: 1,
          hub_machine: "core:A-local",
          hub_display_name: "mac",
          capabilities: [],
          runs: [],
          leases: [
            {
              bead_id: "bd-esc",
              agent: "coder",
              run_id: "r-esc",
              status: "active",
              escalation_stage: "interrupted",
              breaker_reason: "loop",
              heartbeat: "2026-05-01T12:00:00Z",
              expires_at: "2026-05-01T12:05:00Z",
            },
          ],
          assignments: [
            {
              bead_id: "bd-esc",
              project: "",
              bead_status: "in_progress",
              bd_assignee: "coder",
              is_ready: false,
              has_open_children: false,
              run_id: "r-esc",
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
              drift: [],
              lease_status: "active",
              lease_expires_at: "2026-05-01T12:05:00Z",
              lease_heartbeat: "2026-05-01T12:00:00Z",
              escalation_stage: "interrupted",
              breaker_reason: "loop",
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
          settings: { hub_machine: "core:A-local" },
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
    assert.equal(state.leases.length, 1);
    assert.equal(state.leases[0].escalation_stage, "interrupted");

    env.props = { role: "overlay", overlay: "ov-bd-esc", overlayKind: "bead-detail", beadId: "bd-esc" };
    const bdView = createView("overlay", env.props, state);
    const bdTree = renderWithGuard(env, () => panelsMod.renderOverlay(bdView, env.createCx(), env.theme, state));
    assert.equal(collectText(findById(bdTree, "ov-bead-breaker-badge")).join(""), "breaker: interrupted");

    const drawerView = createView("room-drawer", {}, state);
    const drawerTree = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
    assert.equal(collectText(findById(drawerTree, "room-drawer-bead-breaker")).join(""), "breaker: interrupted");
  } finally {
    globalThis.fetch = prevFetch;
  }
});
