import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  helpersMod,
  boardMod,
  overlayRegistryMod as overlaysMod,
  lifecycleMod,
  findById,
  collectText,
  renderWithGuard,
  assertVisitedTooltips,
  makeBaseIdentityCtx,
  createView as _createView,
} from "./_mod_test_helpers.mjs";

const { theme } = await import("herdr");

function createView(_env, role, state) {
  return _createView(role, {}, state || {}, {
    configLoaded: true,
    hubToken: "tok",
    bdToken: "bd-tok",
    ...(state
      ? {
          replaceState: false,
        }
      : {}),
  });
}

const SAMPLE_RUNBOOK = {
  slug: "bugfix",
  name: "Bugfix Runbook",
  description: "Reproduce, fix, review, verify",
  team: "coding",
  launch_mode: "wave",
  merge_into: "main",
  auto_merge: false,
  phases: [
    { id: "plan", label: "Plan" },
    { id: "build", label: "Build" },
    { id: "review", label: "Review" },
    { id: "verify", label: "Verify" },
  ],
  gates: [
    { name: "lint", kind: "lint", required: true },
    { name: "verify", kind: "verify", required: true },
    { name: "review", kind: "review", required: true },
  ],
  exit_criteria: ["Root cause reproduced", "Tests pass"],
  beads: [
    { id: "reproduce", title: "Reproduce", phase: "plan", agent: "planner", depends_on: [] },
    { id: "fix", title: "Fix", phase: "build", agent: "coder", depends_on: ["reproduce"] },
    { id: "review", title: "Review", phase: "review", agent: "reviewer", depends_on: ["fix"] },
    { id: "verify", title: "Verify", phase: "verify", agent: "reviewer", depends_on: ["review"] },
  ],
};

test("1. TeamClient hydrates runbooks/runbookRuns gated on feature and calls preview/launch/from-epic", async () => {
  const env = resetHerdrTestEnv();
  const view = createView(env, "panel", {});

  await view.client.applyHubSnapshot({
    api_version: 1,
    features: ["snapshot"],
    runbooks: [SAMPLE_RUNBOOK],
    runbook_runs: [{ id: "rbr-1", runbook_slug: "bugfix", epic_id: "herdr-e1" }],
  });
  assert.deepEqual(view.client.state.runbooks, []);
  assert.deepEqual(view.client.state.runbookRuns, []);

  await view.client.applyHubSnapshot({
    api_version: 1,
    features: ["snapshot", "runbooks"],
    runbooks: [SAMPLE_RUNBOOK],
    runbook_runs: [{ id: "rbr-1", runbook_slug: "bugfix", epic_id: "herdr-e1" }],
  });
  assert.equal(view.client.state.runbooks.length, 1);
  assert.equal(view.client.state.runbookRuns.length, 1);

  const calls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    calls.push({ url: String(url), method: init.method || "GET", body: init.body ? JSON.parse(init.body) : null });
    if (String(url).endsWith("/runbooks/bugfix/preview")) {
      return { ok: true, status: 200, text: async () => JSON.stringify({ epic: { title: "Bugfix: Auth" }, beads: [] }) };
    }
    if (String(url).endsWith("/runbooks/bugfix/launch")) {
      return { ok: true, status: 201, text: async () => JSON.stringify({ epic_id: "herdr-e9", beads: [] }) };
    }
    if (String(url).endsWith("/runbooks/from-epic")) {
      return { ok: true, status: 201, text: async () => JSON.stringify({ runbook: { ...SAMPLE_RUNBOOK, slug: "saved-rb" } }) };
    }
    return { ok: true, status: 200, text: async () => "{}" };
  };

  try {
    const prev = await view.client.previewRunbook("bugfix", { title: "Auth" });
    assert.equal(prev.epic.title, "Bugfix: Auth");
    const launched = await view.client.launchRunbook("bugfix", { title: "Auth" });
    assert.equal(launched.epic_id, "herdr-e9");
    const saved = await view.client.saveRunbookFromEpic({ epic_id: "herdr-e9", slug: "saved-rb" });
    assert.equal(saved.runbook.slug, "saved-rb");
    assert.ok(view.client.state.runbooks.some((r) => r.slug === "saved-rb"));
    assert.equal(calls.length, 3);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("2. Board renders Runbook button, epic Plan>Build>Review>Verify progress strip, and palette team.runbook", async () => {
  const env = resetHerdrTestEnv();
  const state = {
    hubOnline: true,
    bdOnline: true,
    hubFeatures: ["snapshot", "runbooks"],
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    runbooks: [SAMPLE_RUNBOOK],
    runbookRuns: [{ id: "rbr-1", runbook_slug: "bugfix", epic_id: "herdr-e1", phases: SAMPLE_RUNBOOK.phases }],
    beads: [
      { id: "herdr-e1", title: "Bugfix: OAuth", issue_type: "epic", status: "open", priority: 1, labels: ["runbook:bugfix"] },
      { id: "herdr-e1.1", parent_id: "herdr-e1", title: "Repro", issue_type: "bug", status: "closed", priority: 1, labels: ["phase:plan"] },
      { id: "herdr-e1.2", parent_id: "herdr-e1", title: "Fix", issue_type: "bug", status: "in_progress", priority: 1, labels: ["phase:build"] },
      { id: "herdr-e1.3", parent_id: "herdr-e1", title: "Review", issue_type: "task", status: "open", priority: 1, labels: ["phase:review", "stage:needs-human"] },
    ],
    readyIds: new Set(["herdr-e1"]),
    runs: [],
    teams: [{ slug: "coding", name: "Coding Team", members: [{ agent: "coder" }] }],
    agentProfiles: [{ slug: "coder", harness: "pi", model: "sonnet", role: "Coder" }],
  };
  const view = createView(env, "panel", state);
  const cx = env.createCx();
  const t = theme();

  const tree = renderWithGuard(env, () => boardMod.renderBoard(view, cx, t, view.client.snapshot()));
  assertVisitedTooltips(tree, "board-with-runbook");
  const rbBtn = findById(tree, "board-btn-runbook");
  assert.ok(rbBtn, "expected board-btn-runbook in Board toolbar");
  rbBtn._handlers.click({}, cx);
  assert.equal(env.openOverlayCalls.at(-1)?.props?.overlayKind, "runbook-launch");

  const strip = findById(tree, "board-card-herdr-e1-rb-strip");
  assert.ok(strip, "expected Plan>Build>Review>Verify progress strip on runbook epic card");
  const stripText = collectText(strip).join(" ");
  assert.match(stripText, /Plan 1\/1/);
  assert.match(stripText, /Build 0\/1/);
  assert.match(stripText, /Review 0\/1/);
  assert.match(stripText, /Verify/);

  // Command palette team.runbook opens runbook-launch dialog
  lifecycleMod.handleSidebarCommand("runbook", view, cx);
  assert.equal(env.openOverlayCalls.at(-1)?.props?.overlayKind, "runbook-launch");

  // Progress helper status calculation
  const prog = helpersMod.computeRunbookPhaseProgress(state.beads[0], state.beads, state.runbookRuns[0], SAMPLE_RUNBOOK);
  const byId = Object.fromEntries(prog.stages.map((s) => [s.id, s]));
  assert.equal(byId.plan.status, "done");
  assert.equal(byId.build.status, "active");
  assert.equal(byId.review.status, "blocked");
  assert.equal(byId.verify.status, "pending");
});

test("3. Runbook Launch overlay previews dry-run DAG/slots/worktrees and Bead Detail Save as Template extracts epic", async () => {
  const env = resetHerdrTestEnv();
  const state = {
    hubOnline: true,
    bdOnline: true,
    hubFeatures: ["snapshot", "runbooks"],
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    runbooks: [SAMPLE_RUNBOOK],
    runbookRuns: [{ id: "rbr-1", runbook_slug: "bugfix", epic_id: "herdr-e1", phases: SAMPLE_RUNBOOK.phases }],
    beads: [
      { id: "herdr-e1", title: "Finished Auth Epic", issue_type: "epic", status: "closed", priority: 1, labels: ["runbook:bugfix"] },
      { id: "herdr-e1.1", parent_id: "herdr-e1", title: "Plan", issue_type: "task", status: "closed", priority: 1, labels: ["phase:plan"] },
    ],
    teams: [{ slug: "coding", name: "Coding Team", members: [{ agent: "coder" }] }],
    agentProfiles: [{ slug: "coder", harness: "pi", model: "sonnet", role: "Coder" }],
  };

  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u.endsWith("/runbooks/bugfix/preview")) {
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({
          runbook: SAMPLE_RUNBOOK,
          epic: { title: "Bugfix: Auth timeout", labels: ["runbook:bugfix"] },
          phases: SAMPLE_RUNBOOK.phases,
          gates: SAMPLE_RUNBOOK.gates,
          exit_criteria: SAMPLE_RUNBOOK.exit_criteria,
          team: { slug: "coding", found: true, member_count: 3 },
          agents: [{ slug: "coder", found: true, harness: "pi", model: "sonnet" }],
          machines: [{ machine: "local", status: "online" }],
          slots: { effective_max_concurrent_runs: 2, available_slots: 2, initial_ready_count: 1, will_queue_count: 0 },
          worktrees: { enabled: true, estimated_count: 4, merge_into: "main", auto_merge: false },
          beads: [
            { id: "reproduce", title: "Reproduce", phase: "plan", agent: "planner", depends_on: [], ready_initially: true },
            { id: "fix", title: "Fix", phase: "build", agent: "coder", depends_on: ["reproduce"], ready_initially: false },
          ],
          warnings: [],
          blockers: [],
        }),
      };
    }
    if (u.endsWith("/runbooks/bugfix/launch")) {
      return { ok: true, status: 201, text: async () => JSON.stringify({ epic_id: "herdr-e42", beads: [{ bead_id: "herdr-e42.1" }] }) };
    }
    if (u.endsWith("/runbooks/from-epic")) {
      const body = JSON.parse(init.body || "{}");
      return { ok: true, status: 201, text: async () => JSON.stringify({ runbook: { ...SAMPLE_RUNBOOK, slug: body.slug } }) };
    }
    return { ok: true, status: 200, text: async () => "{}" };
  };

  try {
    // Render Runbook Launcher overlay
    env.props = { role: "overlay", overlayKind: "runbook-launch", overlay: "ov-rb-1" };
    const rbView = createView(env, "overlay", state);
    rbView.overlayState = overlaysMod.initOverlayState("runbook-launch", env.props, env.createCx(), rbView);
    overlaysMod.mountOverlay(rbView, env.props, env.createCx(), (asyncCx) => asyncCx.sleep);
    await env.flushSpawns();

    const cx = env.createCx();
    const t = theme();
    const rbTree = renderWithGuard(env, () => overlaysMod.renderOverlay(rbView, cx, t, rbView.client.snapshot()));
    assertVisitedTooltips(rbTree, "runbook-launch-overlay");
    assert.ok(findById(rbTree, "ov-rb-preview-box"), "expected dry-run preview box after mount");
    const prevText = collectText(findById(rbTree, "ov-rb-preview-box")).join(" ");
    assert.match(prevText, /Team: coding/);
    assert.match(prevText, /Slots: 2\/2 free/);
    assert.match(prevText, /Worktrees: 4 planned/);

    // Launch runbook closes overlay after await
    findById(rbTree, "ov-rb-launch-btn")._handlers.click({}, cx);
    await env.flushSpawns();
    assert.ok(env.closeOverlayCalls.some((c) => c.id === "ov-rb-1"));

    // Bead Detail on epic shows progress strip and Save as Template button
    env.props = { role: "overlay", overlayKind: "bead-detail", beadId: "herdr-e1", overlay: "ov-bd-1" };
    const bdView = createView(env, "overlay", state);
    bdView.overlayState = overlaysMod.initOverlayState("bead-detail", env.props, cx, bdView);
    bdView.overlayState.beadDetail = state.beads[0];
    const bdTree = renderWithGuard(env, () => overlaysMod.renderOverlay(bdView, cx, t, bdView.client.snapshot()));
    assert.ok(findById(bdTree, "ov-bead-runbook-progress"), "expected runbook progress in epic Bead Detail");
    const saveTplBtn = findById(bdTree, "ov-bead-save-runbook");
    assert.ok(saveTplBtn, "expected Save as Template button on epic Bead Detail");
    saveTplBtn._handlers.click({}, cx);
    assert.equal(env.openOverlayCalls.at(-1)?.props?.overlayKind, "save-runbook");

    // Save Runbook overlay submits to /runbooks/from-epic and closes on success
    env.props = { role: "overlay", overlayKind: "save-runbook", epicId: "herdr-e1", title: "Finished Auth Epic", overlay: "ov-sr-1" };
    const srView = createView(env, "overlay", state);
    srView.overlayState = overlaysMod.initOverlayState("save-runbook", env.props, cx, srView);
    const srTree = renderWithGuard(env, () => overlaysMod.renderOverlay(srView, cx, t, srView.client.snapshot()));
    assertVisitedTooltips(srTree, "save-runbook-overlay");
    findById(srTree, "ov-save-rb-submit")._handlers.click({}, cx);
    await env.flushSpawns();
    assert.ok(env.closeOverlayCalls.some((c) => c.id === "ov-sr-1"));
    assert.ok(srView.client.state.runbooks.some((r) => r.slug === "finished-auth-epic"));
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("4. Runbook Launch Edit action opens pre-filled save-runbook form, updates via PUT, refreshes row, and shows errors inline", async () => {
  const env = resetHerdrTestEnv();
  const state = {
    hubOnline: true,
    bdOnline: true,
    hubFeatures: ["snapshot", "runbooks"],
    runbooks: [structuredClone(SAMPLE_RUNBOOK)],
    teams: [
      { slug: "coding", name: "Coding Team", members: [{ agent: "coder" }] },
      { slug: "review", name: "Review Team", members: [{ agent: "reviewer" }] },
    ],
    agentProfiles: [{ slug: "coder", harness: "pi", model: "sonnet", role: "Coder" }],
  };

  let failNextUpdate = false;
  const putCalls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    const method = init.method || "GET";
    if (u.endsWith("/runbooks/bugfix/preview")) {
      return { ok: true, status: 200, text: async () => JSON.stringify({ epic: { title: "Bugfix" }, beads: [] }) };
    }
    if (method === "PUT" && u.endsWith("/runbooks/bugfix")) {
      const body = JSON.parse(init.body || "{}");
      putCalls.push(body);
      if (failNextUpdate) {
        return { ok: false, status: 400, text: async () => JSON.stringify({ detail: "field 'name' must be a non-empty string" }) };
      }
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({
          ...SAMPLE_RUNBOOK,
          ...body,
          slug: "bugfix",
          updated_at: "2026-12-05T00:00:00Z",
        }),
      };
    }
    return { ok: true, status: 200, text: async () => "{}" };
  };

  try {
    env.props = { role: "overlay", overlayKind: "runbook-launch", overlay: "ov-rb-edit-host" };
    const rbView = createView(env, "overlay", state);
    const cx = env.createCx();
    const t = theme();
    rbView.overlayState = overlaysMod.initOverlayState("runbook-launch", env.props, cx, rbView);

    const rbTree = renderWithGuard(env, () => overlaysMod.renderOverlay(rbView, cx, t, rbView.client.snapshot()));
    assertVisitedTooltips(rbTree, "runbook-launch-with-edit");

    const editBtn = findById(rbTree, "ov-rb-edit-bugfix");
    assert.ok(editBtn, "expected Edit button on runbook row");

    let stopped = false;
    editBtn._handlers.click({}, { ...cx, stop_propagation: () => { stopped = true; } });
    assert.equal(stopped, true, "clicking Edit should stop propagation to row click");
    const openCall = env.openOverlayCalls.at(-1);
    assert.equal(openCall?.props?.overlayKind, "save-runbook");
    assert.equal(openCall?.props?.mode, "edit");
    assert.equal(openCall?.props?.runbookSlug, "bugfix");

    // Open save-runbook in edit mode and verify pre-filled state and immutable slug
    env.props = { ...openCall.props, overlay: "ov-sr-edit-1" };
    const srView = createView(env, "overlay", state);
    srView.overlayState = overlaysMod.initOverlayState("save-runbook", env.props, cx, srView);
    assert.equal(srView.overlayState.isEdit, true);
    assert.equal(srView.overlayState.slug, "bugfix");
    assert.equal(srView.overlayState.name, "Bugfix Runbook");
    assert.equal(srView.overlayState.description, "Reproduce, fix, review, verify");
    assert.equal(srView.overlayState.team, "coding");
    assert.equal(srView.overlayState.gatesText, "lint, verify, review");
    assert.equal(srView.overlayState.exitCriteriaText, "Root cause reproduced | Tests pass");

    const srTree = renderWithGuard(env, () => overlaysMod.renderOverlay(srView, cx, t, srView.client.snapshot()));
    assertVisitedTooltips(srTree, "save-runbook-edit-overlay");
    assert.ok(findById(srTree, "ov-save-rb-slug-readonly"), "expected read-only slug display in edit mode");
    assert.equal(findById(srTree, "ov-save-rb-slug-wrap"), null, "slug input should not be editable in edit mode");

    // Server validation failure renders error inline and keeps overlay open
    failNextUpdate = true;
    srView.overlayState.name = "";
    findById(srTree, "ov-save-rb-submit")._handlers.click({}, cx);
    await env.flushSpawns();
    assert.equal(env.closeOverlayCalls.some((c) => c.id === "ov-sr-edit-1"), false);
    const errTree = renderWithGuard(env, () => overlaysMod.renderOverlay(srView, cx, t, srView.client.snapshot()));
    const errBox = findById(errTree, "ov-save-rb-error");
    assert.ok(errBox, "expected inline error box on update failure");
    assert.match(collectText(errBox).join(" "), /name.*non-empty/);

    // Valid edit saves via PUT /runbooks/bugfix, updates state, refreshes row, and closes
    failNextUpdate = false;
    srView.overlayState.name = "Bugfix Runbook v2";
    srView.overlayState.description = "Updated workflow";
    srView.overlayState.team = "review";
    findById(errTree, "ov-save-rb-submit")._handlers.click({}, cx);
    await env.flushSpawns();
    assert.equal(putCalls.length, 2);
    assert.equal(putCalls[1].slug, "bugfix");
    assert.equal(putCalls[1].name, "Bugfix Runbook v2");
    assert.equal(putCalls[1].beads.length, 4);
    assert.ok(env.closeOverlayCalls.some((c) => c.id === "ov-sr-edit-1"));

    // Runbook launch row reflects updated runbook fields
    env.props = { role: "overlay", overlayKind: "runbook-launch", overlay: "ov-rb-edit-host" };
    rbView.client.state.runbooks = srView.client.state.runbooks;
    const updatedRbTree = renderWithGuard(env, () => overlaysMod.renderOverlay(rbView, cx, t, rbView.client.snapshot()));
    const rowText = collectText(findById(updatedRbTree, "ov-rb-item-bugfix")).join(" ");
    assert.match(rowText, /Bugfix Runbook v2/);
    assert.match(rowText, /Updated workflow/);
    assert.match(rowText, /team:review/);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("5. Runbook Launch pins selector and unsupported warning outside ov-rb-body (zero nested overflow_y_scrollbar) and sizes ov-rb-list cleanly", async () => {
  const env = resetHerdrTestEnv();
  const nineRunbooks = Array.from({ length: 9 }, (_, i) => ({
    ...SAMPLE_RUNBOOK,
    slug: `rb-${String(i + 1).padStart(2, "0")}`,
    name: `Runbook ${String(i + 1).padStart(2, "0")}`,
    description: `Description for runbook ${i + 1}`,
  }));

  function walkScroll(node, ancestorScrollId, out = []) {
    if (!node || typeof node !== "object") return out;
    const hasScroll = Array.isArray(node._calls) && node._calls.some(([m]) => m === "overflow_y_scrollbar");
    const nodeId = node._id || node.tag || "<anon>";
    if (hasScroll && ancestorScrollId) {
      out.push([ancestorScrollId, nodeId]);
    }
    const nextAncestor = hasScroll ? nodeId : ancestorScrollId;
    for (const child of node._children || []) {
      walkScroll(child, nextAncestor, out);
    }
    return out;
  }

  // Case A: 9 runbooks + !hasRunbooks warning + dry-run preview in ov-rb-body
  const stateMany = {
    hubOnline: true,
    bdOnline: true,
    hubFeatures: ["snapshot"], // triggers !hasRunbooks warning banner
    runbooks: nineRunbooks,
    teams: [{ slug: "coding", name: "Coding Team", members: [{ agent: "coder" }] }],
    agentProfiles: [{ slug: "coder", harness: "pi", model: "sonnet", role: "Coder" }],
  };
  env.props = { role: "overlay", overlayKind: "runbook-launch", overlay: "ov-rb-scroll-many" };
  const rbView = createView(env, "overlay", stateMany);
  const cx = env.createCx();
  const t = theme();
  rbView.overlayState = overlaysMod.initOverlayState("runbook-launch", env.props, cx, rbView);
  rbView.overlayState.preview = {
    runbook: nineRunbooks[0],
    phases: SAMPLE_RUNBOOK.phases,
    gates: SAMPLE_RUNBOOK.gates,
    exit_criteria: SAMPLE_RUNBOOK.exit_criteria,
    team: { slug: "coding", found: true, member_count: 1 },
    slots: { effective_max_concurrent_runs: 2, available_slots: 2, initial_ready_count: 1, will_queue_count: 0 },
    worktrees: { enabled: true, estimated_count: 4, merge_into: "main" },
    beads: SAMPLE_RUNBOOK.beads,
    warnings: [],
    blockers: [],
  };

  renderWithGuard(env, () => overlaysMod.renderOverlay(rbView, cx, t, rbView.client.snapshot()));
  await env.flushSpawns();
  const treeMany = renderWithGuard(env, () => overlaysMod.renderOverlay(rbView, cx, t, rbView.client.snapshot()));

  const pinnedTop = findById(treeMany, "ov-rb-pinned-top");
  const rbBody = findById(treeMany, "ov-rb-body");
  const rbList = findById(treeMany, "ov-rb-list");
  assert.ok(pinnedTop, "expected ov-rb-pinned-top container");
  assert.ok(rbBody, "expected ov-rb-body container");
  assert.ok(rbList, "expected ov-rb-list container");
  assert.ok(pinnedTop._calls.some(([m]) => m === "flex_none"), "ov-rb-pinned-top must call flex_none()");
  assert.ok(findById(pinnedTop, "ov-rb-unsupported"), "!hasRunbooks warning must be pinned in ov-rb-pinned-top");
  assert.ok(findById(pinnedTop, "ov-rb-search-wrap"), "search input must be pinned in ov-rb-pinned-top");
  assert.ok(findById(pinnedTop, "ov-rb-list"), "ov-rb-list must live inside ov-rb-pinned-top");
  assert.equal(findById(rbBody, "ov-rb-list"), null, "ov-rb-list must NOT be nested inside ov-rb-body");
  assert.equal(findById(rbBody, "ov-rb-unsupported"), null, "!hasRunbooks warning must NOT be inside ov-rb-body");
  assert.ok(rbList._calls.some(([m]) => m === "flex_none"), "ov-rb-list must call flex_none()");
  assert.equal(rbList._calls.find(([m]) => m === "h")?.[1]?.[0], 140, "9 runbooks must cap ov-rb-list height at 140px");
  assert.equal(rbList._calls.some(([m]) => m === "max_h"), false, "ov-rb-list must use explicit .h(listHeight) instead of .max_h()");

  assert.deepEqual(
    walkScroll(treeMany, ""),
    [],
    "Runbook Launch overlay must have zero nested overflow_y_scrollbar containers",
  );

  // Case B: 2 runbooks use compact explicit height and zero nested scrollbars
  const stateTwo = {
    ...stateMany,
    hubFeatures: ["snapshot", "runbooks"],
    runbooks: nineRunbooks.slice(0, 2),
  };
  env.props = { role: "overlay", overlayKind: "runbook-launch", overlay: "ov-rb-scroll-two" };
  const twoView = createView(env, "overlay", stateTwo);
  twoView.overlayState = overlaysMod.initOverlayState("runbook-launch", env.props, cx, twoView);
  const treeTwo = renderWithGuard(env, () => overlaysMod.renderOverlay(twoView, cx, t, twoView.client.snapshot()));
  const listTwo = findById(treeTwo, "ov-rb-list");
  assert.ok(listTwo._calls.some(([m]) => m === "flex_none"));
  assert.equal(listTwo._calls.find(([m]) => m === "h")?.[1]?.[0], 108, "2 runbooks with description should compute 108px height");
  assert.deepEqual(walkScroll(treeTwo, ""), []);
});

test("6. previewRunbook and launchRunbook canonicalize local machine and reject unknown Desktop aliases (C-227)", async () => {
  const env = resetHerdrTestEnv();
  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const view = createView(env, "panel", {
    hubOnline: true,
    bdOnline: true,
    hubFeatures: ["snapshot", "runbooks"],
    identityStatus: "ready",
    identityContext: idCtx,
  });

  const sent = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    sent.push({ url: String(url), body: init.body ? JSON.parse(init.body) : null });
    return { ok: true, status: 200, text: async () => JSON.stringify({ epic_id: "herdr-e99", beads: [] }) };
  };
  try {
    await view.client.previewRunbook("bugfix", { title: "Auth", machine: "local" });
    await view.client.launchRunbook("bugfix", { title: "Auth", machine: "local" });
    assert.equal(sent.length, 2);
    assert.equal(sent[0].body.machine, idCtx.ownMachine);
    assert.equal(sent[1].body.machine, idCtx.ownMachine);

    await assert.rejects(
      () => view.client.launchRunbook("bugfix", { title: "Auth", machine: "ghost-alias" }),
      (err) => err?.code === "invalid_identity",
    );
    assert.equal(sent.length, 2, "unknown Desktop alias must be rejected before sending HTTP POST");
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("7. saveRunbook validates hub-returned slug before mirror write and deleteRunbook syncs local runbooks (F-084, C-235)", async () => {
  const env = resetHerdrTestEnv();
  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const view = createView(env, "panel", {
    hubOnline: true,
    bdOnline: true,
    hubFeatures: ["snapshot", "runbooks"],
    identityStatus: "ready",
    identityContext: idCtx,
    runbooks: [],
  });

  const origFetch = globalThis.fetch;
  let nextSlug = "../escape";
  globalThis.fetch = async (_url, init = {}) => {
    if (init.method === "DELETE") {
      return { ok: true, status: 200, text: async () => JSON.stringify({ deleted: true }) };
    }
    return {
      ok: true,
      status: 200,
      text: async () => JSON.stringify({ slug: nextSlug, name: "RB", yaml: "slug: rb\n" }),
    };
  };
  env.execImpl = async () => ({ code: 0, stdout: JSON.stringify({ synced: [], removed: ["good-rb"] }), stderr: "" });
  try {
    await assert.rejects(
      () => view.client.saveRunbook({ slug: "good-rb", name: "RB" }),
      /Invalid runbook slug '\.\.\/escape'/,
    );
    assert.equal(env.writeTextFileCalls.length, 0, "unsafe hub-returned slug must not write local mirror");
    assert.equal(view.client.state.runbooks.length, 0, "unsafe hub-returned slug must not enter client state");

    nextSlug = "good-rb";
    await view.client.saveRunbook({ slug: "good-rb", name: "RB" });
    const rbPath = `${env.home}/.config/herdr-team/runbooks/good-rb.yaml`;
    const manifestPath = `${env.home}/.config/herdr-team/runbooks/.herdr-sync.json`;
    assert.equal(env.files.get(rbPath), "slug: rb\n");
    assert.deepEqual(JSON.parse(env.files.get(manifestPath)), { version: 1, managed: ["good-rb.yaml"] });

    await view.client.deleteRunbook("good-rb");
    assert.deepEqual(env.execCalls.map((c) => c.args), [["runbooks", "sync", "--json"]]);
  } finally {
    globalThis.fetch = origFetch;
  }
});
