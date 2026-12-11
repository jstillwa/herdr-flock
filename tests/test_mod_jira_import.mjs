import {
  shellUnavailableSetTimeout,
} from "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  clientMod,
  transportMod,
  boardMod,
  uiMod,
  overlayRegistryMod,
  findById,
  collectText,
  makeBaseState,
  createView,
  renderWithGuard,
  assertVisitedTooltips,
} from "./_mod_test_helpers.mjs";

const { SHARED_KEYS } = await import("../herdr/mods/team/constants.js");
const importJiraMod = await import("../herdr/mods/team/views/overlays/import_jira.js");

function createShellCx(env, sleepCounter) {
  const cx = env.createCx();
  const origSpawn = cx.spawn;
  cx.spawn = (fn) =>
    origSpawn((asyncCx) => {
      asyncCx.sleep = () => {
        sleepCounter.count += 1;
        return Promise.resolve();
      };
      return fn(asyncCx);
    });
  return cx;
}

function typeIntoInput(env, input, text) {
  input.set_value(text);
  input._emit("change", {}, env.createCx());
}

test("1. Board toolbar renders Import from Jira button, gates on bdOnline, and opens dialog with active project", () => {
  const env = resetHerdrTestEnv();
  env.sharedMap.set(SHARED_KEYS.PROJECT, "acme-api");
  const state = makeBaseState({
    hubFeatures: ["runbooks"],
    beads: [
      { id: "acme-1", title: "Existing", status: "open", priority: 2, labels: ["project:acme-api"] },
    ],
    readyIds: new Set(["acme-1"]),
  });

  const panelView = createView("panel", {}, state);
  const tree = renderWithGuard(env, () =>
    boardMod.renderBoard(panelView, env.createCx(), env.theme, state),
  );
  assertVisitedTooltips(tree, "board-with-import-jira");

  const importBtn = findById(tree, "board-btn-import-jira");
  assert.ok(importBtn, "expected board-btn-import-jira in Board toolbar");
  assert.ok(collectText(importBtn).join(" ").includes("Import from Jira"));
  importBtn._handlers.click({}, env.createCx());

  assert.equal(env.openOverlayCalls.length, 1);
  assert.equal(env.openOverlayCalls[0].props.overlayKind, "import-jira");
  assert.equal(env.openOverlayCalls[0].props.project, "acme-api");

  // Offline bd serve disables button
  const offlineState = { ...state, bdOnline: false };
  const offlineTree = renderWithGuard(env, () =>
    boardMod.renderBoard(panelView, env.createCx(), env.theme, offlineState),
  );
  const offlineBtn = findById(offlineTree, "board-btn-import-jira");
  assert.ok(offlineBtn);
  assert.equal(offlineBtn._handlers.click, undefined);
});

test("2. Import from Jira dialog defaults, searchable project dropdown, limit validation, and checking() guards", () => {
  const env = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "import-jira", overlay: "ov-jira-1", project: "acme-api" },
  });
  const state = makeBaseState({
    beads: [
      { id: "b-1", title: "Alpha", status: "open", labels: ["project:acme-api"] },
      { id: "b-2", title: "Beta", status: "open", labels: ["project:core-web"] },
    ],
  });
  const ovView = createView("overlay", env.props, state);
  const ov = ovView.overlayState;
  assert.equal(ov.kind, "import-jira");
  assert.equal(ov.project, "acme-api");
  assert.equal(ov.limit, "50");

  // Render default state and verify tooltips + zero set_value()
  let tree = renderWithGuard(env, () =>
    overlayRegistryMod.renderOverlay(ovView, env.createCx(), env.theme, state),
  );
  assertVisitedTooltips(tree, "import-jira-initial");
  assert.equal(findById(tree, "ov-jira-preview")._handlers.click, undefined, "Preview disabled until source non-empty");
  assert.equal(findById(tree, "ov-jira-import")._handlers.click, undefined, "Import disabled before Preview");

  // Open searchable project dropdown and pick core-web
  const ddTrigger = findById(tree, "ov-jira-project-dropdown");
  assert.ok(ddTrigger);
  assert.ok(collectText(ddTrigger).join(" ").includes("acme-api"));
  ddTrigger._handlers.click({}, env.createCx());
  assert.equal(ov.projectMenuOpen, true);

  tree = renderWithGuard(env, () =>
    overlayRegistryMod.renderOverlay(ovView, env.createCx(), env.theme, state),
  );
  const coreItem = findById(tree, "ov-jira-project-dropdown-item-core-web");
  assert.ok(coreItem, "expected core-web option in project dropdown");
  coreItem._handlers.click({}, env.createCx());
  assert.equal(ov.project, "core-web");

  // Invalid limit shows inline error and disables Preview
  ov.source = "PROJ-12";
  ov.limit = "0";
  tree = renderWithGuard(env, () =>
    overlayRegistryMod.renderOverlay(ovView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(tree, "ov-jira-error"));
  assert.match(collectText(findById(tree, "ov-jira-error")).join(" "), /at least 1/);
  assert.equal(findById(tree, "ov-jira-preview")._handlers.click, undefined);

  // checking() guards preview and import
  ov.limit = "50";
  env.checking = true;
  assert.equal(importJiraMod.triggerJiraPreview(ovView, env.createCx(), ov), false);
  assert.equal(importJiraMod.triggerJiraImport(ovView, env.createCx(), ov), false);
  env.checking = false;
});

test("3. Step 1 Preview and Step 2 Import N: dry-run list, skip badges, optimistic Board cards, and created bead IDs", async () => {
  const env = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "import-jira", overlay: "ov-jira-2", project: "acme-api" },
  });
  const state = makeBaseState({
    beads: [
      { id: "bd-55", title: "Already imported", status: "open", priority: 3, labels: ["jira:PROJ-11", "project:acme-api"] },
    ],
    readyIds: new Set(["bd-55"]),
  });

  const client = new clientMod.TeamClient();
  Object.assign(client.state, state);
  const ovView = createView("overlay", env.props, state);
  ovView.client = client;
  const boardView = createView("panel", {}, state);
  boardView.client = client;

  const ov = ovView.overlayState;
  typeIntoInput(env, ov.sourceInput, "project = PROJ AND status != Done");
  typeIntoInput(env, ov.limitInput, "25");

  const cliCalls = [];
  let resolvePreview;
  let resolveApply;
  client.runTeamCli = (args) => {
    cliCalls.push([...args]);
    if (args.includes("--apply")) {
      return new Promise((r) => { resolveApply = r; });
    }
    return new Promise((r) => { resolvePreview = r; });
  };

  // Click Step 1 Preview -> stepped progress shown, Cancel stays clickable
  let tree = renderWithGuard(env, () =>
    overlayRegistryMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
  );
  findById(tree, "ov-jira-preview")._handlers.click({}, env.createCx());
  assert.equal(ov.previewBusy, true);

  tree = renderWithGuard(env, () =>
    overlayRegistryMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
  );
  assert.ok(findById(tree, "ov-jira-progress"), "expected stepped progress banner during Preview");
  assert.ok(findById(tree, "ov-jira-cancel")._handlers.click, "Cancel must stay clickable while busy");
  await Promise.resolve();
  await Promise.resolve();
  assert.deepEqual(cliCalls[0], [
    "beads",
    "import-jira",
    "project = PROJ AND status != Done",
    "--project",
    "acme-api",
    "--limit",
    "25",
    "--json",
  ]);

  resolvePreview({
    ok: true,
    code: 0,
    data: {
      dry_run: true,
      runner: "hc:remote-box",
      fetched: 3,
      would_create_count: 2,
      skipped_count: 1,
      items: [
        {
          key: "PROJ-11",
          action: "skipped",
          reason: "duplicate",
          existing_bead_id: "bd-55",
          title: "Already imported",
          issue_type: "task",
          priority: 3,
          labels: ["jira:PROJ-11", "project:acme-api"],
        },
        {
          key: "PROJ-12",
          action: "would_create",
          title: "Fix token refresh race",
          issue_type: "bug",
          priority: 1,
          description: "Token refresh fails under load",
          labels: ["auth", "jira:PROJ-12", "project:acme-api"],
          bead_id: null,
        },
        {
          key: "PROJ-13",
          action: "would_create",
          title: "Add audit export",
          issue_type: "feature",
          priority: null,
          description: "",
          labels: ["jira:PROJ-13", "project:acme-api"],
          bead_id: null,
        },
      ],
    },
  });
  await env.flushSpawns();
  assert.equal(ov.previewBusy, false);

  tree = renderWithGuard(env, () =>
    overlayRegistryMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
  );
  assertVisitedTooltips(tree, "import-jira-preview-ready");

  const row0Text = collectText(findById(tree, "ov-jira-item-0")).join(" ");
  const row1Text = collectText(findById(tree, "ov-jira-item-1")).join(" ");
  const row2Text = collectText(findById(tree, "ov-jira-item-2")).join(" ");
  assert.match(row0Text, /PROJ-11/);
  assert.match(row0Text, /skip \(already bead bd-55\)/);
  assert.match(row1Text, /PROJ-12/);
  assert.match(row1Text, /P1/);
  assert.match(row1Text, /bug/);
  assert.match(row1Text, /will create/);
  assert.match(row2Text, /PROJ-13/);
  assert.match(row2Text, /P-/);
  assert.match(row2Text, /feature/);
  assert.match(row2Text, /will create/);

  const importBtn = findById(tree, "ov-jira-import");
  assert.ok(importBtn);
  assert.ok(collectText(importBtn).join(" ").includes("Import 2"));

  // Click Step 2 Import 2 -> optimistic cards appear on Board in Ready immediately
  importBtn._handlers.click({}, env.createCx());
  assert.equal(ov.importBusy, true);
  assert.equal(uiMod.hasPendingOverlay(client, "bead", "jira:PROJ-12"), true);
  assert.equal(uiMod.hasPendingOverlay(client, "bead", "jira:PROJ-13"), true);
  assert.equal(client.state.beads.length, 1, "raw client.state.beads untouched before commit");

  const boardTreeOptimistic = renderWithGuard(env, () =>
    boardMod.renderBoard(boardView, env.createCx(), env.theme, client.snapshot()),
  );
  const readyColOpt = findById(boardTreeOptimistic, "board-col-Ready");
  assert.ok(findById(readyColOpt, "board-card-jira:PROJ-12"), "optimistic card PROJ-12 in Ready");
  assert.ok(findById(readyColOpt, "board-card-jira:PROJ-13"), "optimistic card PROJ-13 in Ready");

  await Promise.resolve();
  await Promise.resolve();
  assert.deepEqual(cliCalls[1], [
    "beads",
    "import-jira",
    "project = PROJ AND status != Done",
    "--project",
    "acme-api",
    "--limit",
    "25",
    "--apply",
    "--json",
  ]);

  resolveApply({
    ok: true,
    code: 0,
    data: {
      dry_run: false,
      runner: "hc:remote-box",
      fetched: 3,
      created_count: 2,
      would_create_count: 0,
      skipped_count: 1,
      items: [
        {
          key: "PROJ-11",
          action: "skipped",
          reason: "duplicate",
          existing_bead_id: "bd-55",
          title: "Already imported",
          issue_type: "task",
          priority: 3,
          labels: ["jira:PROJ-11", "project:acme-api"],
          bead_id: "bd-55",
        },
        {
          key: "PROJ-12",
          action: "created",
          title: "Fix token refresh race",
          issue_type: "bug",
          priority: 1,
          description: "Token refresh fails under load",
          labels: ["auth", "jira:PROJ-12", "project:acme-api"],
          bead_id: "herdr-101",
        },
        {
          key: "PROJ-13",
          action: "created",
          title: "Add audit export",
          issue_type: "feature",
          priority: null,
          description: "",
          labels: ["jira:PROJ-13", "project:acme-api"],
          bead_id: "herdr-102",
        },
      ],
    },
  });
  await env.flushSpawns();

  assert.equal(ov.importBusy, false);
  assert.equal(uiMod.hasPendingOverlay(client, "bead", "jira:PROJ-12"), false);
  assert.equal(uiMod.hasPendingOverlay(client, "bead", "jira:PROJ-13"), false);
  assert.ok(client.state.beads.some((b) => b.id === "herdr-101"));
  assert.ok(client.state.beads.some((b) => b.id === "herdr-102"));
  assert.equal(client.state.readyIds.has("herdr-101"), true);
  assert.equal(client.state.readyIds.has("herdr-102"), true);

  const boardTreeFinal = renderWithGuard(env, () =>
    boardMod.renderBoard(boardView, env.createCx(), env.theme, client.snapshot()),
  );
  const readyColFinal = findById(boardTreeFinal, "board-col-Ready");
  assert.ok(findById(readyColFinal, "board-card-herdr-101"));
  assert.ok(findById(readyColFinal, "board-card-herdr-102"));
  assert.equal(findById(readyColFinal, "board-card-jira:PROJ-12"), null);

  tree = renderWithGuard(env, () =>
    overlayRegistryMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
  );
  assert.match(collectText(findById(tree, "ov-jira-item-1")).join(" "), /created herdr-101/);
  assert.match(collectText(findById(tree, "ov-jira-item-2")).join(" "), /created herdr-102/);
  assert.match(collectText(findById(tree, "ov-jira-status")).join(" "), /herdr-101, herdr-102/);
});

test("4. twg errors (not installed, auth, bad JQL) and hung CLI timeouts show inline errors cleanly", async () => {
  const env = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "import-jira", overlay: "ov-jira-err" },
  });
  const state = makeBaseState();
  const ovView = createView("overlay", env.props, state);
  ovView.client = new clientMod.TeamClient();
  Object.assign(ovView.client.state, state);
  const ov = ovView.overlayState;
  typeIntoInput(env, ov.sourceInput, "PROJ-404");

  // 4a. twg_not_found
  ovView.client.runTeamCli = async () => ({
    ok: false,
    code: 1,
    error: "twg_not_found",
    data: { error: "twg_not_found" },
  });
  let tree = renderWithGuard(env, () =>
    overlayRegistryMod.renderOverlay(ovView, env.createCx(), env.theme, state),
  );
  findById(tree, "ov-jira-preview")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  tree = renderWithGuard(env, () =>
    overlayRegistryMod.renderOverlay(ovView, env.createCx(), env.theme, state),
  );
  assert.match(collectText(findById(tree, "ov-jira-error")).join(" "), /twg CLI is not installed/);

  // 4b. Bad JQL / auth twg error envelope
  ovView.client.runTeamCli = async () => ({
    ok: false,
    code: 1,
    error: "twg_error",
    data: {
      error: "twg_error",
      twg_code: "TWG_AUTH_FAILED",
      runner: "hc:remote-box",
      detail: "Jira authentication expired; run twg auth login",
    },
  });
  findById(tree, "ov-jira-preview")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  tree = renderWithGuard(env, () =>
    overlayRegistryMod.renderOverlay(ovView, env.createCx(), env.theme, state),
  );
  const errText = collectText(findById(tree, "ov-jira-error")).join(" ");
  assert.match(errText, /TWG_AUTH_FAILED/);
  assert.match(errText, /Jira authentication expired/);

  // 4c. runTeamCli times out cleanly via asyncCx.sleep when exec hangs and setTimeout throws
  const origSetTimeout = globalThis.setTimeout;
  globalThis.setTimeout = shellUnavailableSetTimeout;
  try {
    env.execImpl = () => new Promise(() => {});
    const hungView = createView("overlay", env.props, state);
    hungView.client = new clientMod.TeamClient();
    Object.assign(hungView.client.state, state);
    typeIntoInput(env, hungView.overlayState.sourceInput, "PROJ-1");
    const sCounter = { count: 0 };
    const hungTree = renderWithGuard(env, () =>
      overlayRegistryMod.renderOverlay(hungView, env.createCx(), env.theme, state),
    );
    findById(hungTree, "ov-jira-preview")._handlers.click({}, createShellCx(env, sCounter));
    await env.flushSpawns();
    assert.ok(sCounter.count >= 1, "expected asyncCx.sleep timeout to fire");
    assert.equal(hungView.overlayState.previewBusy, false);
    assert.match(hungView.overlayState.error, /timed out/);
  } finally {
    globalThis.setTimeout = origSetTimeout;
  }

  // Also verify transportMod.runTeamCli timeout directly
  const envDirect = resetHerdrTestEnv({ execImpl: () => new Promise(() => {}) });
  globalThis.setTimeout = shellUnavailableSetTimeout;
  try {
    let sleepCalls = 0;
    const timeoutRes = await transportMod.runTeamCli(["beads", "import-jira", "PROJ-1", "--json"], {
      timeoutMs: 25,
      sleep: () => {
        sleepCalls += 1;
        return Promise.resolve();
      },
    });
    assert.equal(sleepCalls, 1);
    assert.equal(timeoutRes.ok, false);
    assert.match(timeoutRes.error, /timed out after 25ms/);
  } finally {
    globalThis.setTimeout = origSetTimeout;
  }
});

test("5. Closing dialog mid-import detaches onto host bgLoop (detachOnBgHost) and rolls back + notifyOnError on failure", async () => {
  const env = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "import-jira", overlay: "ov-jira-bg", project: "acme-api" },
  });
  const state = makeBaseState({
    beads: [],
    readyIds: new Set(),
  });
  const client = new clientMod.TeamClient();
  Object.assign(client.state, state);
  const hostCx = env.createCx();
  const bgLoopPromise = client._runBgLoop(hostCx);

  const boardView = createView("panel", {}, state);
  boardView.client = client;

  const makePreviewData = (key) => ({
    dry_run: true,
    fetched: 1,
    would_create_count: 1,
    skipped_count: 0,
    items: [
      {
        key,
        action: "would_create",
        title: `Task ${key}`,
        issue_type: "task",
        priority: 2,
        labels: [`jira:${key}`, "project:acme-api"],
      },
    ],
  });

  try {
    // 5a. Close mid-import -> success commits real bead to Board + success toast
    let resolveApply;
    client.runTeamCli = () => new Promise((r) => { resolveApply = r; });
    const ovView1 = createView("overlay", env.props, client.state);
    ovView1.client = client;
    ovView1.overlayState.source = "PROJ-201";
    ovView1.overlayState.preview = makePreviewData("PROJ-201");

    const tree1 = renderWithGuard(env, () =>
      overlayRegistryMod.renderOverlay(ovView1, env.createCx(), env.theme, client.snapshot()),
    );
    const doomedOverlayCx = {
      ...env.createCx(),
      spawn() {
        throw new Error("overlay spawn must NOT be used when host bgLoop is active");
      },
    };
    findById(tree1, "ov-jira-import")._handlers.click({}, doomedOverlayCx);
    assert.equal(uiMod.hasPendingOverlay(client, "bead", "jira:PROJ-201"), true);

    // Close dialog immediately while import is in flight
    findById(tree1, "ov-jira-cancel")._handlers.click({}, env.createCx());
    assert.equal(env.closeOverlayCalls.length, 1);
    assert.equal(env.closeOverlayCalls[0].id, "ov-jira-bg");

    // Optimistic card visible on Board immediately
    let bTree = renderWithGuard(env, () =>
      boardMod.renderBoard(boardView, env.createCx(), env.theme, client.snapshot()),
    );
    assert.ok(findById(findById(bTree, "board-col-Ready"), "board-card-jira:PROJ-201"));

    await Promise.resolve();
    await Promise.resolve();
    assert.equal(typeof resolveApply, "function");
    resolveApply({
      ok: true,
      code: 0,
      data: {
        dry_run: false,
        fetched: 1,
        created_count: 1,
        would_create_count: 0,
        skipped_count: 0,
        items: [
          {
            key: "PROJ-201",
            action: "created",
            title: "Task PROJ-201",
            issue_type: "task",
            priority: 2,
            labels: ["jira:PROJ-201", "project:acme-api"],
            bead_id: "herdr-201",
          },
        ],
      },
    });
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();

    assert.equal(uiMod.hasPendingOverlay(client, "bead", "jira:PROJ-201"), false);
    assert.ok(client.state.beads.some((b) => b.id === "herdr-201"));
    bTree = renderWithGuard(env, () =>
      boardMod.renderBoard(boardView, env.createCx(), env.theme, client.snapshot()),
    );
    assert.ok(findById(findById(bTree, "board-col-Ready"), "board-card-herdr-201"));
    assert.equal(env.notifyCalls.at(-1)?.level, "success");

    // 5b. Close mid-import -> failure rolls back optimistic card + emits notifyOnError
    let resolveFail;
    client.runTeamCli = () => new Promise((r) => { resolveFail = r; });
    const ovView2 = createView("overlay", env.props, client.state);
    ovView2.client = client;
    ovView2.overlayState.source = "PROJ-202";
    ovView2.overlayState.preview = makePreviewData("PROJ-202");

    const tree2 = renderWithGuard(env, () =>
      overlayRegistryMod.renderOverlay(ovView2, env.createCx(), env.theme, client.snapshot()),
    );
    findById(tree2, "ov-jira-import")._handlers.click({}, doomedOverlayCx);
    assert.equal(uiMod.hasPendingOverlay(client, "bead", "jira:PROJ-202"), true);
    findById(tree2, "ov-jira-cancel")._handlers.click({}, env.createCx());
    assert.equal(env.closeOverlayCalls.length, 2);

    await Promise.resolve();
    await Promise.resolve();
    resolveFail({
      ok: false,
      code: 1,
      error: "twg_error",
      data: { error: "twg_error", twg_code: "TWG_RATE_LIMIT", detail: "Jira API rate limit exceeded" },
    });
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();

    assert.equal(uiMod.hasPendingOverlay(client, "bead", "jira:PROJ-202"), false);
    bTree = renderWithGuard(env, () =>
      boardMod.renderBoard(boardView, env.createCx(), env.theme, client.snapshot()),
    );
    assert.equal(findById(bTree, "board-card-jira:PROJ-202"), null);
    assert.equal(env.notifyCalls.at(-1)?.level, "error");
    assert.match(env.notifyCalls.at(-1)?.title || "", /Jira import failed/);
    assert.match(env.notifyCalls.at(-1)?.body || "", /Jira API rate limit exceeded/);
  } finally {
    client.stopBgLoop();
    await bgLoopPromise;
  }
});

test("6. Empty preview results, (none) project omits --project, and snapshot reconciliation clears temp card", async () => {
  const env = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "import-jira", overlay: "ov-jira-edge", project: "" },
  });
  const state = makeBaseState({
    beads: [{ id: "b-1", title: "Existing", status: "open", labels: ["project:acme-api"] }],
  });
  const client = new clientMod.TeamClient();
  Object.assign(client.state, state);
  const ovView = createView("overlay", env.props, state);
  ovView.client = client;
  const ov = ovView.overlayState;
  typeIntoInput(env, ov.sourceInput, "project = EMPTY");

  const calls = [];
  client.runTeamCli = async (args) => {
    calls.push([...args]);
    return {
      ok: true,
      code: 0,
      data: {
        dry_run: true,
        fetched: 0,
        would_create_count: 0,
        skipped_count: 0,
        items: [],
      },
    };
  };

  let tree = renderWithGuard(env, () =>
    overlayRegistryMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
  );
  findById(tree, "ov-jira-preview")._handlers.click({}, env.createCx());
  await env.flushSpawns();

  assert.deepEqual(calls[0], ["beads", "import-jira", "project = EMPTY", "--limit", "50", "--json"]);
  tree = renderWithGuard(env, () =>
    overlayRegistryMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
  );
  assert.ok(findById(tree, "ov-jira-no-matches"));
  assert.equal(findById(tree, "ov-jira-import")._handlers.click, undefined, "Import 0 must stay disabled");

  // Snapshot arriving before apply returns reconciles temp optimistic card via matchesServer
  let resolveApply;
  client.runTeamCli = () => new Promise((r) => { resolveApply = r; });
  ov.preview = {
    dry_run: true,
    fetched: 1,
    would_create_count: 1,
    skipped_count: 0,
    items: [
      { key: "PROJ-301", action: "would_create", title: "Race test", issue_type: "task", priority: 2, labels: ["jira:PROJ-301"] },
    ],
  };
  tree = renderWithGuard(env, () =>
    overlayRegistryMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
  );
  findById(tree, "ov-jira-import")._handlers.click({}, env.createCx());
  assert.equal(uiMod.hasPendingOverlay(client, "bead", "jira:PROJ-301"), true);

  // Simulated background snapshot arrives with the created bead
  client.state.beads.push({
    id: "herdr-301",
    title: "Race test",
    status: "open",
    priority: 2,
    labels: ["jira:PROJ-301"],
  });
  const { reconcilePendingOverlays } = await import("../herdr/mods/team/client_optimistic.js");
  reconcilePendingOverlays(client, ["bead"]);
  assert.equal(uiMod.hasPendingOverlay(client, "bead", "jira:PROJ-301"), false);

  resolveApply({
    ok: true,
    code: 0,
    data: {
      dry_run: false,
      fetched: 1,
      created_count: 1,
      skipped_count: 0,
      items: [
        { key: "PROJ-301", action: "created", title: "Race test", issue_type: "task", priority: 2, labels: ["jira:PROJ-301"], bead_id: "herdr-301" },
      ],
    },
  });
  await env.flushSpawns();
  assert.equal(client.state.beads.filter((b) => b.id === "herdr-301").length, 1);
});

test("7. DATA_VERSION advances on every Preview and detached background Import path (success, 0-created, error)", async () => {
  const env = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "import-jira", overlay: "ov-jira-ver", project: "acme-api" },
  });
  const state = makeBaseState({ beads: [], readyIds: new Set() });
  const client = new clientMod.TeamClient();
  Object.assign(client.state, state);
  const hostCx = env.createCx();
  const bgLoopPromise = client._runBgLoop(hostCx);

  const dataVer = () => Number(env.sharedMap.get(SHARED_KEYS.DATA_VERSION)) || 0;

  try {
    const ovView = createView("overlay", env.props, client.state);
    ovView.client = client;
    const ov = ovView.overlayState;
    typeIntoInput(env, ov.sourceInput, "PROJ-401");

    // 7a. Preview success advances DATA_VERSION
    client.runTeamCli = async () => ({
      ok: true,
      code: 0,
      data: {
        dry_run: true,
        fetched: 1,
        would_create_count: 1,
        skipped_count: 0,
        items: [
          {
            key: "PROJ-401",
            action: "would_create",
            title: "Ver test 1",
            issue_type: "task",
            priority: 2,
            labels: ["jira:PROJ-401", "project:acme-api"],
          },
        ],
      },
    });
    const v0 = dataVer();
    let tree = renderWithGuard(env, () =>
      overlayRegistryMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
    );
    findById(tree, "ov-jira-preview")._handlers.click({}, env.createCx());
    await env.flushSpawns();
    const v1 = dataVer();
    assert.ok(v1 > v0, `expected DATA_VERSION to advance after Preview success (${v0} -> ${v1})`);

    // 7b. Preview malformed JSON early-return advances DATA_VERSION and clears spinner
    client.runTeamCli = async () => ({ ok: true, code: 0, data: { unexpected: true } });
    findById(tree, "ov-jira-preview")._handlers.click({}, env.createCx());
    await env.flushSpawns();
    const v2 = dataVer();
    assert.ok(v2 > v1, `expected DATA_VERSION to advance on Preview malformed JSON early-return (${v1} -> ${v2})`);
    assert.equal(ov.previewBusy, false);

    // 7c. Preview error advances DATA_VERSION and clears spinner
    client.runTeamCli = async () => ({ ok: false, code: 1, error: "twg_error", data: { error: "twg_error", detail: "bad JQL" } });
    findById(tree, "ov-jira-preview")._handlers.click({}, env.createCx());
    await env.flushSpawns();
    const v3 = dataVer();
    assert.ok(v3 > v2, `expected DATA_VERSION to advance on Preview error (${v2} -> ${v3})`);
    assert.equal(ov.previewBusy, false);

    // Restore valid preview for detached Import tests (overlay stays open so DATA_VERSION must drive redraw)
    ov.preview = {
      dry_run: true,
      fetched: 1,
      would_create_count: 1,
      skipped_count: 0,
      items: [
        {
          key: "PROJ-401",
          action: "would_create",
          title: "Ver test 1",
          issue_type: "task",
          priority: 2,
          labels: ["jira:PROJ-401", "project:acme-api"],
        },
      ],
    };
    ov.error = "";

    // 7d. Detached Import success (with created bead) advances DATA_VERSION on start AND settle
    let resolveSuccess;
    client.runTeamCli = () => new Promise((r) => { resolveSuccess = r; });
    tree = renderWithGuard(env, () =>
      overlayRegistryMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
    );
    const vBeforeImport = dataVer();
    findById(tree, "ov-jira-import")._handlers.click({}, env.createCx());
    const vOptimistic = dataVer();
    assert.ok(vOptimistic > vBeforeImport, "expected DATA_VERSION to advance when optimistic import starts");

    await Promise.resolve();
    await Promise.resolve();
    resolveSuccess({
      ok: true,
      code: 0,
      data: {
        dry_run: false,
        fetched: 1,
        created_count: 1,
        skipped_count: 0,
        items: [
          {
            key: "PROJ-401",
            action: "created",
            title: "Ver test 1",
            issue_type: "task",
            priority: 2,
            labels: ["jira:PROJ-401", "project:acme-api"],
            bead_id: "herdr-401",
          },
        ],
      },
    });
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
    const vAfterSuccess = dataVer();
    assert.ok(vAfterSuccess > vOptimistic, "expected DATA_VERSION to advance when detached Import succeeds");
    assert.equal(ov.importBusy, false);
    tree = renderWithGuard(env, () =>
      overlayRegistryMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
    );
    assert.equal(findById(tree, "ov-jira-progress"), null, "spinner must clear on open overlay after detached success");

    // 7e. Detached Import 0-created (all skipped by race) still advances DATA_VERSION & clears spinner
    ov.applyResult = null;
    ov.preview = {
      dry_run: true,
      fetched: 1,
      would_create_count: 1,
      skipped_count: 0,
      items: [
        { key: "PROJ-402", action: "would_create", title: "Skipped race", issue_type: "task", priority: 2, labels: ["jira:PROJ-402"] },
      ],
    };
    let resolveZero;
    client.runTeamCli = () => new Promise((r) => { resolveZero = r; });
    tree = renderWithGuard(env, () =>
      overlayRegistryMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
    );
    findById(tree, "ov-jira-import")._handlers.click({}, env.createCx());
    const vZeroStart = dataVer();
    await Promise.resolve();
    await Promise.resolve();
    resolveZero({
      ok: true,
      code: 0,
      data: {
        dry_run: false,
        fetched: 1,
        created_count: 0,
        skipped_count: 1,
        items: [
          { key: "PROJ-402", action: "skipped", existing_bead_id: "herdr-999", title: "Skipped race", issue_type: "task", priority: 2, labels: ["jira:PROJ-402"] },
        ],
      },
    });
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
    assert.ok(dataVer() > vZeroStart, "expected DATA_VERSION to advance on 0-created detached settle");
    assert.equal(ov.importBusy, false);

    // 7f. Detached Import error advances DATA_VERSION & clears spinner + shows inline error on open overlay
    ov.applyResult = null;
    ov.preview = {
      dry_run: true,
      fetched: 1,
      would_create_count: 1,
      skipped_count: 0,
      items: [
        { key: "PROJ-403", action: "would_create", title: "Fail test", issue_type: "task", priority: 2, labels: ["jira:PROJ-403"] },
      ],
    };
    let resolveErr;
    client.runTeamCli = () => new Promise((r) => { resolveErr = r; });
    tree = renderWithGuard(env, () =>
      overlayRegistryMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
    );
    findById(tree, "ov-jira-import")._handlers.click({}, env.createCx());
    const vErrStart = dataVer();
    await Promise.resolve();
    await Promise.resolve();
    resolveErr({ ok: false, code: 1, error: "twg_error", data: { error: "twg_error", detail: "Auth failed" } });
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
    assert.ok(dataVer() > vErrStart, "expected DATA_VERSION to advance on detached Import error");
    assert.equal(ov.importBusy, false);
    tree = renderWithGuard(env, () =>
      overlayRegistryMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
    );
    assert.equal(findById(tree, "ov-jira-progress"), null, "spinner must clear on open overlay after detached error");
    assert.match(collectText(findById(tree, "ov-jira-error")).join(" "), /Auth failed/);
  } finally {
    client.stopBgLoop();
    await bgLoopPromise;
  }
});
