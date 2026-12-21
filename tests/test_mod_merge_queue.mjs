import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  TeamMod,
  helpersMod,
  panelsMod,
  inboxMod,
  configMod,
  findById,
  collectText,
  makeTestIdentityCtx,
  createView as _createView,
} from "./_mod_test_helpers.mjs";

const makeBaseIdentityCtx = () => makeTestIdentityCtx("");
const createView = (_env, role, propsOverride, state) => _createView(role, propsOverride || {}, state);

test("1. TeamClient hydrates mergeQueue from snapshot and posts merge-queue actions", async () => {
  const env = resetHerdrTestEnv();
  const view = createView(env, "sidebar", {}, {});
  await view.client.applyHubSnapshot({
    api_version: 1,
    features: ["snapshot", "merge_queue"],
    runs: [],
    messages: [],
    questions: [],
    automations: [],
    automation_runs: [],
    teams: [],
    agents: [{ slug: "coder", name: "Coder" }],
    agent_state: [],
    merge_queue: [
      {
        id: "mq-1",
        bead_id: "b-1",
        branch: "bead/b-1--111",
        base_branch: "main",
        status: "queued",
        phase: "queued",
      },
    ],
    settings: {
      max_concurrent_runs: 8,
      repo_verify_cmds: { "/tmp/repo": "pytest -q" },
    },
  });
  assert.equal(view.client.state.mergeQueue.length, 1);
  assert.equal(view.client.state.mergeQueue[0].id, "mq-1");

  const calls = [];
  view.client.loadConfig = async () => view.client.config;
  view.client.fetchJson = async (url, _tok, opts) => {
    calls.push({ url, method: opts.method, body: opts.body });
    return { ok: true, id: "mq-2", status: "queued" };
  };
  await view.client.enqueueMergeQueue({ target_id: "b-2", close_on_merge: true });
  await view.client.processMergeQueue({ item_id: "mq-2" });
  await view.client.retryMergeQueue("mq-2", { verify_cmd: "npm test" });
  await view.client.cancelMergeQueue("mq-2");
  await view.client.setRepoVerifyCmd("/tmp/repo", "uv run pytest -q");

  assert.equal(calls.length, 5);
  assert.match(calls[0].url, /\/merge-queue$/);
  assert.equal(calls[0].body.target_id, "b-2");
  assert.match(calls[1].url, /\/merge-queue\/process$/);
  assert.match(calls[2].url, /\/merge-queue\/mq-2\/retry$/);
  assert.match(calls[3].url, /\/merge-queue\/mq-2\/cancel$/);
  assert.match(calls[4].url, /\/settings$/);
  assert.equal(calls[4].method, "PATCH");
  assert.deepEqual(calls[4].body.repo_verify_cmds, { "/tmp/repo": "uv run pytest -q" });
});

test("2. Review cockpit and Inbox review card render merge queue badge and Queue Merge / Retry Queue actions", async () => {
  const env = resetHerdrTestEnv();
  const baseState = {
    beads: [{ id: "b-10", title: "Add merge queue", status: "in_progress", labels: ["stage:review"] }],
    readyIds: new Set(),
    memories: [],
    runs: [
      {
        id: "r-10",
        bead_id: "b-10",
        agent: "coder",
        machine: "core:A-local",
        terminal: "core:A-local/t1",
        lead_addr: "human",
        status: "completed",
        repo: "/tmp/repo",
        worktree: "/tmp/wt-10",
        branch: "bead/b-10--111111",
        base_branch: "main",
      },
    ],
    messages: [],
    questions: [],
    automations: [],
    automationRuns: [],
    contextRules: [],
    webhooks: [],
    webhookEvents: [],
    notes: [],
    teams: [],
    agentProfiles: [],
    agentStates: [],
    handoffs: [],
    assignments: [],
    mergeQueue: [
      {
        id: "mq-10",
        bead_id: "b-10",
        run_id: "r-10",
        branch: "bead/b-10--111111",
        base_branch: "main",
        status: "bounced",
        phase: "bounced",
        error_code: "verification_failed",
        error: "Verification command 'pytest -q' failed (exit_code=1).",
        bounced_to: "core:A-local/t1",
        created_at: "2026-12-03T05:00:00Z",
      },
    ],
    hubSettings: { max_concurrent_runs: 8, active_runs: 0, active_temp_runs: 0, repo_verify_cmds: {} },
    bdTokenLoaded: true,
    hubTokenLoaded: true,
    bdOnline: true,
    hubOnline: true,
    hubFeatures: ["snapshot", "handoffs", "merge_queue"],
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx(),
  };

  // Inbox review card shows bounced badge & Retry Queue button
  const inboxView = createView(env, "panel", { view: "inbox" }, baseState);
  const inboxTree = inboxMod.renderInbox(inboxView, env.createCx(), env.theme, inboxView.client.snapshot());
  const badge = findById(inboxTree, "inbox-review-mq-b-10");
  assert.ok(badge, "expected inbox-review-mq-b-10 badge");
  assert.match(collectText(badge).join(" "), /MQ: bounced \(verification_failed\)/);

  const retryBtn = findById(inboxTree, "inbox-review-queue-b-10");
  assert.ok(retryBtn, "expected inbox-review-queue-b-10 button");
  assert.match(collectText(retryBtn).join(" "), /Retry Queue/);

  let retriedId = "";
  inboxView.client.retryMergeQueue = async (id) => {
    retriedId = id;
    return { id, status: "queued" };
  };
  retryBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(retriedId, "mq-10");

  // Review cockpit shows bounce banner, badge, and Retry Queue button
  const prevProps = env.props;
  env.props = { role: "overlay", overlay: "ov-rc-1", overlayKind: "review-cockpit", beadId: "b-10", runId: "r-10" };
  const cockpitView = createView(env, "overlay", env.props, baseState);
  cockpitView.client.runTeamCli = async () => ({ ok: true, data: { can_merge: true, commit_count: 1, blockers: [] } });
  cockpitView.client.inspectRunDiffBundle = async () => ({ ok: true, rawDiff: "", statusPorcelain: "" });
  const rcTree = panelsMod.renderOverlay(cockpitView, env.createCx(), env.theme, cockpitView.client.snapshot());
  env.props = prevProps;

  assert.ok(findById(rcTree, "ov-cockpit-mq-badge"), "expected cockpit mq badge");
  assert.ok(findById(rcTree, "ov-cockpit-mq-bounce"), "expected cockpit mq bounce banner");
  const rcQueueBtn = findById(rcTree, "ov-cockpit-queue-merge");
  assert.ok(rcQueueBtn, "expected ov-cockpit-queue-merge button");
  assert.match(collectText(rcQueueBtn).join(" "), /Retry Queue/);

  // When no mergeQueue item exists, button reads "Queue Merge" and calls enqueueMergeQueue
  cockpitView.client.state.mergeQueue = [];
  let enqueued = null;
  cockpitView.client.enqueueMergeQueue = async (payload) => {
    enqueued = payload;
    return { id: "mq-new", branch: "bead/b-10--111111", base_branch: "main", status: "queued" };
  };
  env.props = { role: "overlay", overlay: "ov-rc-1", overlayKind: "review-cockpit", beadId: "b-10", runId: "r-10" };
  const rcTree2 = panelsMod.renderOverlay(cockpitView, env.createCx(), env.theme, cockpitView.client.snapshot());
  env.props = prevProps;
  const qBtn = findById(rcTree2, "ov-cockpit-queue-merge");
  assert.match(collectText(qBtn).join(" "), /Queue Merge/);
  qBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(enqueued?.target_id, "r-10");
  assert.equal(enqueued?.close_on_merge, true);
});

test("3. Config Studio Merge Queue card renders items, verify commands, and runs process/clear", async () => {
  const env = resetHerdrTestEnv();
  const cfgState = {
    beads: [],
    readyIds: new Set(),
    memories: [],
    runs: [],
    messages: [],
    questions: [],
    automations: [],
    automationRuns: [],
    contextRules: [],
    webhooks: [],
    webhookEvents: [],
    notes: [],
    teams: [],
    agentProfiles: [],
    agentStates: [],
    handoffs: [],
    assignments: [],
    mergeQueue: [
      {
        id: "mq-99",
        bead_id: "b-99",
        branch: "bead/b-99--999",
        base_branch: "main",
        status: "queued",
        phase: "queued",
      },
    ],
    hubSettings: {
      max_concurrent_runs: 8,
      idle_watchdog_sec: 60,
      repo_verify_cmds: { "/tmp/repo": "pytest -q" },
    },
    bdTokenLoaded: true,
    hubTokenLoaded: true,
    bdOnline: true,
    hubOnline: true,
    hubFeatures: ["snapshot", "merge_queue"],
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx(),
    config: helpersMod.buildConfigDefaults ? helpersMod.buildConfigDefaults() : {
      bd_url: "http://127.0.0.1:8420",
      hub_url: "http://127.0.0.1:8421",
      default_machine: "local",
      worktree_roots: {},
      repos: {},
      shepherd: {},
      summary: {},
    },
  };

  const cfgView = createView(env, "panel", { view: "config" }, cfgState);
  let processed = false;
  let clearedRepo = "";
  cfgView.client.processMergeQueue = async () => {
    processed = true;
    return { processed: true, item: { branch: "bead/b-99--999", status: "merged", phase: "merged" } };
  };
  cfgView.client.setRepoVerifyCmd = async (repo, cmd) => {
    clearedRepo = `${repo}:${cmd}`;
    return { repo_verify_cmds: {} };
  };

  const tree = configMod.renderConfig(cfgView, env.createCx(), env.theme, cfgView.client.snapshot());
  assert.ok(findById(tree, "config-card-merge-queue"), "expected config-card-merge-queue");
  assert.ok(findById(tree, "config-mq-item-mq-99"), "expected config-mq-item-mq-99");
  assert.ok(findById(tree, "config-mq-verify-row-0"), "expected config-mq-verify-row-0");

  findById(tree, "config-mq-process-btn")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(processed, true);

  findById(tree, "config-mq-verify-clear-0")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(clearedRepo, "/tmp/repo:null");
});

test("4. TeamMod dispatches team.config and panel stage renders Config with merge_queue and zero render set_value()", async () => {
  const cmdQueue = [];
  let resolveNextCmd = null;
  let rejectNextCmd = null;
  let stopped = false;
  const pushCommand = (cmd) => {
    if (resolveNextCmd) {
      const r = resolveNextCmd;
      resolveNextCmd = null;
      rejectNextCmd = null;
      r(cmd);
    } else {
      cmdQueue.push(cmd);
    }
  };
  const stopCommands = () => {
    stopped = true;
    if (rejectNextCmd) {
      const rej = rejectNextCmd;
      resolveNextCmd = null;
      rejectNextCmd = null;
      rej(new Error("stop"));
    }
  };

  const env = resetHerdrTestEnv({
    props: { role: "sidebar" },
    nextCommandImpl: () => {
      if (stopped) return Promise.reject(new Error("stop"));
      if (cmdQueue.length > 0) return Promise.resolve(cmdQueue.shift());
      return new Promise((resolve, reject) => {
        resolveNextCmd = resolve;
        rejectNextCmd = reject;
      });
    },
  });
  env.sharedMap.set("team.view", "room");

  const sidebarView = new TeamMod();
  sidebarView.init({}, env.createCx());
  const prevState = sidebarView.client.state;
  const prevRefreshAll = sidebarView.client.refreshAll.bind(sidebarView.client);
  try {
    sidebarView.client.refreshAll = async () => ({ changed: false });
    sidebarView.client.state = {
      ...prevState,
      hasSynced: true,
      bdOnline: true,
      hubOnline: true,
      bdTokenLoaded: true,
      hubTokenLoaded: true,
      hubFeatures: ["snapshot", "merge_queue"],
      mergeQueue: [],
      hubSettings: {
        max_concurrent_runs: 8,
        idle_watchdog_sec: 60,
        repo_verify_cmds: { "/tmp/repo": "pytest -q" },
      },
      identityStatus: "ready",
      identityContext: makeBaseIdentityCtx(),
      config: helpersMod.buildConfigDefaults ? helpersMod.buildConfigDefaults() : {
        bd_url: "http://127.0.0.1:8420",
        hub_url: "http://127.0.0.1:8421",
        default_machine: "local",
        worktree_roots: {},
        repos: {},
        shepherd: {},
        summary: {},
      },
    };

    const panelView = createView(env, "panel", {}, sidebarView.client.state);

    pushCommand("config");
    await env.createCx().sleep(0);

    assert.equal(env.sharedMap.get("team.view"), "config");
    assert.deepEqual(env.runCalls.at(-1), {
      cmd: "layout.select",
      args: { stack: "team-stage", child: "panel-stage" },
      at: env.runCalls.at(-1).at,
    });

    env.inRender = true;
    let panelTree = null;
    try {
      panelTree = panelView.render(env.createCx());
    } finally {
      env.inRender = false;
    }

    assert.equal(env.setValueCallsDuringRender, 0);
    assert.ok(findById(panelTree, "team-panel-config"), "panel stage must render Config view");
    assert.ok(findById(panelTree, "config-card-connections"), "Config must render connections card");
    assert.ok(findById(panelTree, "config-card-merge-queue"), "Config must render merge queue card");
    assert.ok(findById(panelTree, "config-card-maintenance"), "Config must render maintenance card");
    assert.equal(findById(panelTree, "config-mq-feedback"), null);

    // Card shell and Config root also tolerate missing escalation state or falsy children
    panelView.cfg.escalation = null;
    env.inRender = true;
    try {
      const noEscTree = panelView.render(env.createCx());
      assert.ok(findById(noEscTree, "team-panel-config"));
      assert.equal(findById(noEscTree, "config-card-escalations"), null);
    } finally {
      env.inRender = false;
    }
  } finally {
    stopCommands();
    sidebarView.client.refreshAll = prevRefreshAll;
    sidebarView.client.state = prevState;
    await env.flushSpawns({ allowRejections: true });
  }
});
