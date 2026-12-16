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
  findById,
  makeBaseState as _makeBaseState,
  createView as _createView,
} from "./_mod_test_helpers.mjs";

const modelPickerMod = await import("../herdr/mods/team/views/model_picker.js");
const timelineViewMod = await import("../herdr/mods/team/views/timeline/index.js");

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

test("1. Render-path harness counts: collectAgentCards, applyFlockRollup, and open-children index run once per frame", () => {
  const env = resetHerdrTestEnv();
  env.machines = [
    { name: null, layout: "ready" },
    { name: "box-a", layout: "ready" },
  ];
  env.terminals = [
    {
      address: "t1",
      state: "live",
      status: "working",
      name: "lead",
      labels: { "team.agent": "planner", "team.lead": "1", "team.project": "alpha" },
    },
    {
      address: "t2",
      state: "live",
      status: "blocked",
      name: "worker",
      report: { state: "blocked", kind: "question", msg: "Approve deploy? (Yes | No)" },
      labels: { "team.agent": "coder", "team.bead": "bd-2", "team.parent": "t1", "team.project": "alpha" },
    },
    {
      address: "box-a/t3",
      state: "live",
      status: "idle",
      name: "rev",
      labels: { "team.agent": "reviewer", "team.bead": "bd-3", "team.project": "alpha" },
    },
  ];
  env.agents = [
    { address: "t1", status: "working", focused: true },
    { address: "t2", status: "blocked", focused: false },
    { address: "box-a/t3", status: "idle", focused: false },
  ];
  env.focused = { agent: "t1", terminal: "t1" };

  const beads = [
    { id: "bd-1", title: "Parent epic", status: "open", priority: 1, assignee: "human", labels: ["project:alpha", "stage:review"] },
    { id: "bd-1.1", title: "Child 1", status: "open", priority: 2, labels: ["project:alpha"] },
    { id: "bd-1.1.1", title: "Grandchild", status: "open", priority: 2, labels: ["project:alpha"] },
    { id: "bd-1.2", title: "Closed child", status: "closed", priority: 2, labels: ["project:alpha"] },
    { id: "bd-10", title: "Sibling prefix parent", status: "open", priority: 2, labels: ["project:alpha"] },
    { id: "bd-10.1", title: "Sibling prefix child", status: "open", priority: 2, labels: ["project:alpha"] },
    { id: "bd-2", title: "Worker task", status: "in_progress", priority: 1, labels: ["project:alpha"] },
    { id: "bd-3", title: "Explicit parent link", parent_id: "bd-10", status: "open", priority: 2, labels: ["project:alpha"] },
  ];

  const state = makeBaseState({
    beads,
    readyIds: new Set(["bd-1.1", "bd-10.1"]),
    questions: [{ id: "q-1", status: "open", agent: "coder", question: "Continue?", bead_id: "bd-2", project: "alpha" }],
    messages: [{ id: "m-1", from_addr: "t1", to_addr: "t2", body: "Start", status: "delivered", project: "alpha" }],
    agentProfiles: [
      { slug: "planner", display_name: "Planner", role: "Lead", harness: "claude", model: "opus" },
      { slug: "coder", display_name: "Coder", role: "Implementer", harness: "claude", model: "sonnet" },
      { slug: "reviewer", display_name: "Reviewer", role: "Reviewer", harness: "codex", model: "o3" },
    ],
  });

  // Verify indexOpenChildrenByParent parity with findOpenChildren on multi-level & prefix edge cases
  const idx = helpersMod.indexOpenChildrenByParent(beads);
  for (const b of beads) {
    assert.deepEqual(
      (idx.get(b.id) || []).map((c) => c.id),
      helpersMod.findOpenChildren(b, beads).map((c) => c.id),
      `indexOpenChildrenByParent must match findOpenChildren for ${b.id}`,
    );
  }

  const sidebarView = createView("sidebar", {}, state, new clientMod.TeamClient());
  const inboxView = createView("panel", {}, state, new clientMod.TeamClient());
  const boardView = createView("panel", {}, state, new clientMod.TeamClient());

  globalThis.__HERDR_PERF_COUNTERS__ = {};
  try {
    // Sidebar render frame
    sidebarMod.renderSidebar(sidebarView, env.createCx(), env.theme, state);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.collectAgentCards, 1, "sidebar: collectAgentCards once per frame");
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.applyFlockRollup, 1, "sidebar: applyFlockRollup once per frame");
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.indexOpenChildrenByParent, 1, "sidebar: one O(B) child index");
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.findOpenChildren || 0, 0, "sidebar: zero O(B) per-bead child scans");

    // Inbox render frame
    globalThis.__HERDR_PERF_COUNTERS__ = {};
    const inboxTree = inboxMod.renderInbox(inboxView, env.createCx(), env.theme, state);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.collectAgentCards, 1, "inbox: collectAgentCards once per frame");
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.applyFlockRollup, 1, "inbox: applyFlockRollup once per frame");
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.indexOpenChildrenByParent, 1, "inbox: one O(B) child index");
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.findOpenChildren || 0, 0, "inbox: zero O(B) per-bead child scans");
    assert.ok(findById(inboxTree, "inbox-waiting-parents"), "waiting parent bead section still renders");

    // Unfiltered Board render frame
    globalThis.__HERDR_PERF_COUNTERS__ = {};
    boardMod.renderBoard(boardView, env.createCx(), env.theme, state);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.collectAgentCards, 1, "board: collectAgentCards once per frame");
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.applyFlockRollup, 1, "board: applyFlockRollup once per frame");
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.indexOpenChildrenByParent, 1, "board: one O(B) child index");
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.partitionBeads, 1, "board: unfiltered render partitions beads once");
  } finally {
    delete globalThis.__HERDR_PERF_COUNTERS__;
  }
});

test("2. Closed dropdowns do not filter items or construct menu trees", () => {
  const env = resetHerdrTestEnv();
  let labelReads = 0;
  let modelLabelReads = 0;

  const trapItem = {
    value: "alpha",
    get label() {
      labelReads += 1;
      return "Alpha";
    },
    sublabel: "Sub",
  };
  const pickerState = modelPickerMod.createModelPickerState("perf");
  pickerState.catalogByKey["local:claude"] = {
    models: [
      {
        id: "sonnet",
        get label() {
          modelLabelReads += 1;
          return "Claude Sonnet";
        },
      },
    ],
  };

  globalThis.__HERDR_PERF_COUNTERS__ = {};
  try {
    const ddClosed = dropdownMod.renderDropdown(env.theme, {
      id: "perf-dd",
      open: false,
      triggerLabel: "Pick one",
      items: [trapItem],
    });
    assert.equal(findById(ddClosed, "perf-dd-menu"), null);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildDropdownMenu || 0, 0);
    assert.equal(labelReads, 0, "closed renderDropdown must not iterate/read menu items");

    const modelClosed = modelPickerMod.renderModelDropdown(env.theme, {
      id: "perf-model",
      value: "sonnet",
      harness: "claude",
      machine: "local",
      pickerState,
    });
    assert.equal(findById(modelClosed, "perf-model-menu"), null);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildModelMenu || 0, 0);
    assert.equal(modelLabelReads, 0, "closed renderModelDropdown must not filter/read model catalog");

    const thinkingClosed = modelPickerMod.renderThinkingDropdown(env.theme, {
      id: "perf-think",
      value: "high",
      harness: "claude",
      open: false,
    });
    assert.equal(findById(thinkingClosed, "perf-think-menu"), null);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildThinkingMenu || 0, 0);

    // Open state builds menus normally
    pickerState.modelMenuOpen = true;
    const ddOpen = dropdownMod.renderDropdown(env.theme, {
      id: "perf-dd",
      open: true,
      triggerLabel: "Pick one",
      items: [trapItem],
    });
    const modelOpen = modelPickerMod.renderModelDropdown(env.theme, {
      id: "perf-model",
      value: "sonnet",
      harness: "claude",
      machine: "local",
      pickerState,
    });
    const thinkingOpen = modelPickerMod.renderThinkingDropdown(env.theme, {
      id: "perf-think",
      value: "high",
      harness: "claude",
      open: true,
    });

    assert.ok(findById(ddOpen, "perf-dd-menu"));
    assert.ok(findById(modelOpen, "perf-model-menu"));
    assert.ok(findById(thinkingOpen, "perf-think-menu"));
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildDropdownMenu, 1);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildModelMenu, 1);
    assert.equal(globalThis.__HERDR_PERF_COUNTERS__.buildThinkingMenu, 1);
    assert.ok(labelReads > 0);
    assert.ok(modelLabelReads > 0);
  } finally {
    delete globalThis.__HERDR_PERF_COUNTERS__;
  }
});

test("3. probeOverlayRepo debounces rapid keystrokes, guards stale sequence races, and detects real local OS", async () => {
  const env = resetHerdrTestEnv();
  env.machines = [
    { name: null, layout: "ready" },
    { name: "box-a", layout: "ready" },
  ];

  // 3a. Rapid keystrokes debounce into a single exec call for the final path
  const ovState = {
    repoProbeSeq: 0,
    repoProbeKey: "",
    repoProbeStatus: "unknown",
    repoProbeMsg: "",
  };
  const pendingSleeps = [];
  const makeDebounceCx = () => ({
    notify() {},
    spawn(fn) {
      const asyncCx = {
        notify() {},
        sleep(ms) {
          return new Promise((resolve) => pendingSleeps.push({ ms, resolve }));
        },
      };
      const p = Promise.resolve().then(() => fn(asyncCx));
      env.spawns.push(p);
      return p;
    },
  });

  env.execImpl = async () => ({ code: 0, stdout: "", stderr: "" });
  const cx = makeDebounceCx();
  shellMod.probeOverlayRepo(cx, ovState, "/home/dev/r", "box-a");
  shellMod.probeOverlayRepo(cx, ovState, "/home/dev/re", "box-a");
  shellMod.probeOverlayRepo(cx, ovState, "/home/dev/rep", "box-a");
  shellMod.probeOverlayRepo(cx, ovState, "/home/dev/repo", "box-a");

  // Yield microtasks so each spawned coroutine enters its 250ms sleep
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(env.execCalls.length, 0, "no exec must run before 250ms debounce elapses");
  assert.equal(pendingSleeps.length, 4);
  assert.ok(pendingSleeps.every((s) => s.ms === 250));

  for (const s of pendingSleeps.splice(0, pendingSleeps.length)) s.resolve();
  await env.flushSpawns();

  assert.equal(env.execCalls.length, 1, "only final debounced path should execute");
  assert.equal(env.execCalls[0].cmd, "test");
  assert.deepEqual(env.execCalls[0].args, ["-d", "/home/dev/repo"]);
  assert.equal(ovState.repoProbeStatus, "exists");

  // 3b. Sequence / ABA race: slow probe A resolves after probe B and must be ignored
  env.execCalls.length = 0;
  let resolveSlowA = null;
  let callNum = 0;
  env.execImpl = async (_cmd, args) => {
    callNum += 1;
    if (callNum === 1) {
      return new Promise((resolve) => {
        resolveSlowA = () => resolve({ code: 1, stdout: "", stderr: "" });
      });
    }
    return { code: 0, stdout: "", stderr: "" };
  };

  shellMod.probeOverlayRepo(env.createCx(), ovState, "/home/dev/A", "box-a", { debounceMs: 0 });
  await Promise.resolve();
  await Promise.resolve();
  shellMod.probeOverlayRepo(env.createCx(), ovState, "/home/dev/B", "box-a", { debounceMs: 0 });
  for (let i = 0; i < 6; i += 1) await Promise.resolve();

  // Probe B settles while slow probe A is still pending
  assert.equal(ovState.repoProbeKey, "box-a|/home/dev/B");
  assert.equal(ovState.repoProbeStatus, "exists");

  // Resolve slow A and flush all spawns; stale A must not overwrite B
  resolveSlowA();
  await env.flushSpawns();
  assert.equal(ovState.repoProbeKey, "box-a|/home/dev/B");
  assert.equal(ovState.repoProbeStatus, "exists", "stale probe A result must not overwrite B");

  // 3c. Real local OS detection on Linux desktop (no false macOS mismatch)
  env.execCalls.length = 0;
  env.window = { ...env.window, platform: "linux" };
  env.home = "/home/alice";
  env.execImpl = async () => ({ code: 0, stdout: "", stderr: "" });

  const linuxOv = { repoProbeSeq: 0, repoProbeKey: "", repoProbeStatus: "unknown", repoProbeMsg: "" };
  shellMod.probeOverlayRepo(env.createCx(), linuxOv, "/home/alice/work", "local", { debounceMs: 0 });
  await env.flushSpawns();
  assert.equal(env.execCalls.length, 1, "Linux local host must probe /home/... paths locally");
  assert.equal(linuxOv.repoProbeStatus, "exists");

  const linuxOkCheck = shellMod.getLaunchPreflightChecks(makeBaseState(), {
    machine: "local",
    repo: "/home/alice/work",
    repoProbeKey: "local|/home/alice/work",
    repoProbeStatus: "exists",
  });
  assert.equal(
    linuxOkCheck.warnings.some((w) => /Linux path|macOS path/i.test(w)),
    false,
    "Linux local host must not warn about /home/ path",
  );

  const macPathOnLinuxLocal = shellMod.getLaunchPreflightChecks(makeBaseState(), {
    machine: "local",
    repo: "/Users/alice/work",
  });
  assert.ok(
    macPathOnLinuxLocal.warnings.some((w) => /macOS path.*local.*Linux/i.test(w)),
    "Linux local host should warn on /Users/ path",
  );
});

test("4. Single poll owner, single DATA_VERSION bump per changed refresh, completion-time debounce, and memory digest", async () => {
  const env = resetHerdrTestEnv();

  let snapshotCalls = 0;
  let currentEtag = '"rev-1"';
  let currentMemories = [{ key: "arch", content: "v1", updated_at: "2026-01-01T00:00:00Z" }];
  let currentBeads = [{ id: "bd-1", status: "open", updated_at: "2026-01-01T00:00:00Z", labels: [], title: "T1" }];

  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u.endsWith("/snapshot")) {
      snapshotCalls += 1;
      const reqEtag = init?.headers?.["If-None-Match"];
      if (reqEtag && reqEtag === currentEtag) {
        return { ok: true, status: 304, headers: { get: () => currentEtag }, async text() { return ""; } };
      }
      return {
        ok: true,
        status: 200,
        headers: { get: (k) => (k.toLowerCase() === "etag" ? currentEtag : null) },
        async text() {
          return JSON.stringify({
            api_version: 1,
            features: ["context_rules", "webhooks", "activity"],
            runs: [],
            messages: [],
            questions: [],
            automations: [],
            automation_runs: [],
            context_rules: [],
            webhooks: [],
            webhook_events: [],
            notes: [],
            teams: [],
            agents: [],
            agent_state: [],
            settings: { max_concurrent_runs: 8 },
            activity: {},
          });
        },
      };
    }
    if (u.includes("/v0/beads/issues")) {
      return { ok: true, status: 200, async text() { return JSON.stringify({ items: currentBeads, has_more: false }); } };
    }
    if (u.includes("/v0/beads/ready")) {
      return { ok: true, status: 200, async text() { return JSON.stringify({ items: [], has_more: false }); } };
    }
    if (u.includes("/v0/beads/memories")) {
      return { ok: true, status: 200, async text() { return JSON.stringify({ items: currentMemories }); } };
    }
    if (u.includes("/v0/beads/context")) {
      return { ok: true, status: 200, async text() { return JSON.stringify({ backend: "dolt", database: "herdr" }); } };
    }
    return { ok: true, status: 200, async text() { return JSON.stringify({}); } };
  };

  try {
    // 4a. Mount all 5 roles with checking=false (ignoring the infinite nextCommand loop spawn in env.spawns)
    const sharedClient = new clientMod.TeamClient();
    const initRole = (role) => {
      env.checking = false;
      env.props = { role };
      const view = new TeamMod();
      view.client = sharedClient;
      const baseCx = env.createCx();
      let spawnIdx = 0;
      const initCx = {
        ...baseCx,
        spawn(fn) {
          spawnIdx += 1;
          // First spawn inside TeamMod.init is the infinite `for (;;) await nextCommand()` loop.
          if (spawnIdx === 1) {
            return Promise.resolve();
          }
          return baseCx.spawn(fn);
        },
      };
      view.init(env.props, initCx);
      view.client = sharedClient;
      return view;
    };

    const sidebarView = initRole("sidebar");
    const headerView = initRole("room-header");
    const composerView = initRole("room-composer");
    const drawerView = initRole("room-drawer");
    const panelView = initRole("panel");

    // Only sidebar owns the periodic refresh timer; panel's timer only handles overview auto-refresh; room-header has none.
    const everyTimers = env.timers.filter((tm) => tm.type === "every");
    assert.equal(everyTimers.length, 2, "only sidebar (5s) and panel overview (10s) should register periodic timers");
    assert.equal(everyTimers[0].ms, 5000);
    assert.equal(everyTimers[1].ms, 10000);

    await env.flushSpawns();
    assert.equal(snapshotCalls, 1, "startup across 5 mounted roles must run only 1 initial snapshot fetch");
    assert.equal(Number(env.sharedMap.get("team.dataVersion")) || 0, 1, "initial changed sync bumps DATA_VERSION once");

    // Panel's 10s timer when NOT on overview must not trigger refreshAll
    snapshotCalls = 0;
    env.sharedMap.set("team.view", "board");
    everyTimers[1].fn(env.createCx());
    await env.flushSpawns();
    assert.equal(snapshotCalls, 0, "panel timer must not poll /snapshot");

    // Empty hub agents after initial sync must NOT spawn `team agents list --json`
    assert.equal(
      env.execCalls.filter((c) => c.args?.includes("agents") && c.args?.includes("list")).length,
      1,
      "agents list fallback may run at most once on initial sync when empty",
    );

    // 4b. bumpRefresh from panel -> render across all 5 roles -> only 1 refresh, 0 DATA_VERSION bumps when unchanged
    const verBeforeUnchanged = Number(env.sharedMap.get("team.dataVersion")) || 0;
    snapshotCalls = 0;
    panelView.bumpRefresh();
    for (const v of [panelView, headerView, composerView, drawerView, sidebarView]) {
      v.render(env.createCx());
    }
    await env.flushSpawns();
    assert.equal(snapshotCalls, 1, "bumpRefresh across 5 mounted roles must trigger only 1 refresh");
    assert.equal(
      Number(env.sharedMap.get("team.dataVersion")) || 0,
      verBeforeUnchanged,
      "unchanged refresh from bumpRefresh must NOT bump DATA_VERSION",
    );
    assert.equal(
      env.execCalls.filter((c) => c.args?.includes("agents") && c.args?.includes("list")).length,
      1,
      "subsequent snapshots with agents=[] must NOT re-run team agents list subprocess",
    );

    // 4c. Memory content edit (same array length=1, same key, same updated_at) changes digest & bumps DATA_VERSION once
    const digestBeforeMemEdit = sharedClient.computeDigest();
    currentMemories = [{ key: "arch", content: "v2-updated", updated_at: "2026-01-01T00:00:00Z" }];
    sharedClient.state.memories = currentMemories;
    assert.notEqual(sharedClient.computeDigest(), digestBeforeMemEdit, "editing memory content must change digest");
    sharedClient.state.memories = [{ key: "arch", content: "v1", updated_at: "2026-01-01T00:00:00Z" }];

    // Restore memories to v2 on server and trigger bumpRefresh across all 5 roles -> exactly ONE DATA_VERSION bump
    const verBeforeMemChange = Number(env.sharedMap.get("team.dataVersion")) || 0;
    snapshotCalls = 0;
    panelView.bumpRefresh();
    for (const v of [panelView, headerView, composerView, drawerView, sidebarView]) {
      v.render(env.createCx());
    }
    await env.flushSpawns();
    assert.equal(snapshotCalls, 1);
    assert.equal(
      Number(env.sharedMap.get("team.dataVersion")) || 0,
      verBeforeMemChange + 1,
      "changed memory refresh across 5 roles must bump DATA_VERSION exactly once",
    );

    // 4d. Swapping a memory (delete + add with same length) also changes digest
    const digestAfterV2 = sharedClient.computeDigest();
    sharedClient.state.memories = [{ key: "design", content: "v2-updated", updated_at: "2026-01-01T00:00:00Z" }];
    assert.notEqual(sharedClient.computeDigest(), digestAfterV2, "swapping memory key with same count must change digest");
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("5. refreshAll records lastFetchAt on completion so slow fetches honor 1s non-forced debounce", async () => {
  const env = resetHerdrTestEnv();
  const client = new clientMod.TeamClient();
  let fetchCount = 0;
  let origNow = Date.now;
  let fakeNow = 100000;
  Date.now = () => fakeNow;

  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.endsWith("/snapshot")) {
      fetchCount += 1;
      // Simulate a 1500ms slow network request
      fakeNow += 1500;
      return {
        ok: true,
        status: 200,
        headers: { get: () => '"rev-slow"' },
        async text() {
          return JSON.stringify({ api_version: 1, features: [], agents: [{ slug: "coder" }] });
        },
      };
    }
    if (u.includes("/v0/beads/issues") || u.includes("/v0/beads/ready")) {
      return { ok: true, status: 200, async text() { return JSON.stringify({ items: [], has_more: false }); } };
    }
    if (u.includes("/v0/beads/memories")) {
      return { ok: true, status: 200, async text() { return JSON.stringify({ items: [] }); } };
    }
    return { ok: true, status: 200, async text() { return JSON.stringify({}); } };
  };

  try {
    await client.refreshAll(false);
    assert.equal(fetchCount, 1);

    // 200ms after completion (even though 1700ms elapsed since start), non-forced refresh must debounce!
    fakeNow += 200;
    const debouncedRes = await client.refreshAll(false);
    assert.equal(debouncedRes.changed, false);
    assert.equal(fetchCount, 1, "non-forced refresh within 1s of completion must debounce");
  } finally {
    Date.now = origNow;
    globalThis.fetch = origFetch;
  }
});
