import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  clientMod,
  boardMod,
  memoryMod,
  automationsMod,
  configMod,
  overviewMod,
  shellOverlayMod,
  bulkExitMod,
  terminalDialogsMod,
  overlayRegistryMod,
  uiMod,
  findById,
  collectText,
  makeBaseState,
  createView,
  renderWithGuard,
} from "./_mod_test_helpers.mjs";

const batchSteerMod = await import("../herdr/mods/team/views/overlays/batch_steer.js");
const preflightMod = await import("../herdr/mods/team/views/helpers/preflight.js");
const optimisticMod = await import("../herdr/mods/team/client_optimistic.js");

test("1. Rank 16+25: probeLaunchedTerminals uses backoff polling (zero mandatory 1000ms sleep) and Load Team renders stepped progress", async () => {
  // 1a. Early exit with 0ms sleep when hc get shows active status on pass 1
  const env0 = resetHerdrTestEnv({
    hcImpl: async (args) => {
      if (args[0] === "get") {
        return { code: 0, stdout: JSON.stringify({ address: args[1], state: "live", status: "working" }), stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });
  const sleeps0 = [];
  const res0 = await shellOverlayMod.probeLaunchedTerminals(
    [{ rawTerminal: "local/t1", hcTarget: "local/t1", uiAddress: "local/t1", agent: "coder" }],
    async (ms) => {
      if (ms >= 5000) return new Promise(() => {});
      sleeps0.push(ms);
    },
  );
  assert.deepEqual(sleeps0, [], "live terminal with active status must skip probe sleep completely");
  assert.equal(res0.live.length, 1);
  assert.equal(res0.crashed.length, 0);

  // 1b. Crash caught at first 100ms backoff step instead of waiting 1000ms
  let getCount = 0;
  const envCrash = resetHerdrTestEnv({
    hcImpl: async (args) => {
      if (args[0] === "get") {
        getCount += 1;
        if (getCount === 1) {
          return { code: 0, stdout: JSON.stringify({ address: "local/t2", state: "live" }), stderr: "" };
        }
        return { code: 0, stdout: JSON.stringify({ address: "local/t2", state: "finished", exit_code: 1 }), stderr: "" };
      }
      if (args[0] === "read") {
        return { code: 0, stdout: "Error: invalid model\n", stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });
  const sleepsCrash = [];
  const resCrash = await shellOverlayMod.probeLaunchedTerminals(
    [{ rawTerminal: "local/t2", hcTarget: "local/t2", uiAddress: "local/t2", agent: "coder" }],
    async (ms) => {
      if (ms >= 5000) return new Promise(() => {});
      sleepsCrash.push(ms);
    },
  );
  assert.deepEqual(sleepsCrash, [100], "crash after boot must be caught on first 100ms backoff step");
  assert.equal(resCrash.crashed.length, 1);
  assert.equal(resCrash.crashed[0].info.exit_code, 1);

  // 1c. Live terminal without status polls backoff schedule [100, 200, 350] (no 1000ms sleep)
  const envBackoff = resetHerdrTestEnv({
    hcImpl: async (args) => {
      if (args[0] === "get") {
        return { code: 0, stdout: JSON.stringify({ address: args[1], state: "live" }), stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });
  const sleepsBackoff = [];
  await shellOverlayMod.probeLaunchedTerminals(
    [{ rawTerminal: "local/t3", hcTarget: "local/t3", uiAddress: "local/t3", agent: "coder" }],
    async (ms) => {
      if (ms >= 5000) return new Promise(() => {});
      sleepsBackoff.push(ms);
    },
  );
  assert.deepEqual(sleepsBackoff, [100, 200, 350]);

  // 1d. checking() guard returns empty immediately
  envBackoff.checking = true;
  const chkRes = await shellOverlayMod.probeLaunchedTerminals(
    [{ rawTerminal: "local/t3", hcTarget: "local/t3", uiAddress: "local/t3", agent: "coder" }],
    async () => { throw new Error("must not sleep in checking()"); },
  );
  assert.deepEqual(chkRes, { crashed: [], live: [] });
  envBackoff.checking = false;

  // 1e. Load Team renders stepped progress (ov-team-launch-step) while launching & probing
  const envLt = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "load-team", overlay: "ov-lt-steps", teamSlug: "coding" },
    hcImpl: async (args) => {
      if (args[0] === "get") {
        return { code: 0, stdout: JSON.stringify({ address: args[1], state: "live", status: "working" }), stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });
  const ltState = makeBaseState({
    teams: [{ slug: "coding", name: "Coding Team", default_machine: "local", repo: "/tmp/repo", launch_mode: "team", members: [{ agent: "coder", role: "Impl", count: 1 }] }],
    agentProfiles: [{ slug: "coder", harness: "pi", model: "sonnet", role: "Implementer" }],
  });
  const ltView = createView("overlay", envLt.props, ltState);
  ltView.overlayState.repo = "/tmp/repo";
  ltView.overlayState.repoDirty = true;
  ltView.overlayState.repoProbeKey = "local|/tmp/repo";
  ltView.overlayState.repoProbeStatus = "exists";
  let resolveCli;
  ltView.client.runTeamCli = () => new Promise((r) => { resolveCli = r; });

  const tree0 = renderWithGuard(envLt, () => overlayRegistryMod.renderOverlay(ltView, envLt.createCx(), envLt.theme, ltState));
  await envLt.flushSpawns();
  const treeReady = renderWithGuard(envLt, () => overlayRegistryMod.renderOverlay(ltView, envLt.createCx(), envLt.theme, ltState));
  findById(treeReady, "ov-team-launch")._handlers.click({}, envLt.createCx());

  // Step 1 rendered while CLI in flight
  const treeStep1 = renderWithGuard(envLt, () => overlayRegistryMod.renderOverlay(ltView, envLt.createCx(), envLt.theme, ltState));
  const stepBox = findById(treeStep1, "ov-team-launch-step");
  assert.ok(stepBox, "expected stepped progress indicator while Load Team is in flight");
  assert.match(collectText(stepBox).join(" "), /Step 1\/3: Creating worktrees & spawning agents/);

  await Promise.resolve();
  resolveCli({
    ok: true,
    data: {
      team: "coding",
      runs: [{ id: "r-1", agent: "coder", terminal: "local/t-c1" }],
    },
  });
  await envLt.flushSpawns();
  assert.equal(envLt.closeOverlayCalls.at(-1)?.id, "ov-lt-steps");
  assert.equal(ltView.overlayState.launchStep, null);
});

test("2. Rank 17+20: Epic + N children project change applies optimistically, patches children in bounded parallel batches, handles partial rollback & snapshot-before-return", async () => {
  const env = resetHerdrTestEnv({
    props: {
      role: "overlay",
      overlayKind: "bead-menu",
      overlay: "ov-bm-epic-proj",
      bead: { id: "ep-1", title: "Epic 1", issue_type: "epic", status: "open", priority: 1, labels: ["project:alpha"] },
      column: "Ready",
    },
  });
  const ep = { id: "ep-1", title: "Epic 1", issue_type: "epic", status: "open", priority: 1, labels: ["project:alpha"] };
  const kids = Array.from({ length: 8 }, (_, i) => ({
    id: `ep-1.${i + 1}`,
    title: `Child ${i + 1}`,
    issue_type: "task",
    parent_id: "ep-1",
    status: "open",
    priority: 2,
    labels: ["project:alpha"],
  }));
  const state = makeBaseState({
    beads: [ep, ...kids, { id: "other-beta", title: "Other", status: "open", labels: ["project:beta"] }],
  });

  const client = new clientMod.TeamClient();
  Object.assign(client.state, state);
  const hostCx = env.createCx();
  const bgLoopPromise = client._runBgLoop(hostCx);

  const menuView = createView("overlay", env.props, state);
  menuView.client = client;
  const boardView = createView("panel", {}, state);
  boardView.client = client;

  let maxInFlight = 0;
  let currentInFlight = 0;
  const resolvers = new Map();
  client.updateBead = (id, patch) => {
    currentInFlight += 1;
    maxInFlight = Math.max(maxInFlight, currentInFlight);
    return new Promise((resolve, reject) => {
      resolvers.set(id, {
        resolve: (val) => {
          currentInFlight -= 1;
          resolve(val);
        },
        reject: (err) => {
          currentInFlight -= 1;
          reject(err);
        },
        patch,
      });
    });
  };

  try {
    let tree = renderWithGuard(env, () => overlayRegistryMod.renderOverlay(menuView, env.createCx(), env.theme, state));
    findById(tree, "ov-bead-menu-move-project")._handlers.click({}, env.createCx());
    tree = renderWithGuard(env, () => overlayRegistryMod.renderOverlay(menuView, env.createCx(), env.theme, state));
    findById(tree, "ov-bead-menu-project-item-beta")._handlers.click({}, env.createCx());
    tree = renderWithGuard(env, () => overlayRegistryMod.renderOverlay(menuView, env.createCx(), env.theme, state));
    assert.ok(findById(tree, "ov-bead-menu-project-confirm"));

    const doomedOvCx = {
      ...env.createCx(),
      spawn() {
        throw new Error("overlay spawn must NOT be used when detached on bg host");
      },
    };
    findById(tree, "ov-bead-menu-project-confirm-children")._handlers.click({}, doomedOvCx);

    // Menu closes immediately and all 9 beads (epic + 8 children) reflect project:beta optimistically
    assert.equal(env.closeOverlayCalls.at(-1)?.id, "ov-bm-epic-proj");
    for (const id of ["ep-1", ...kids.map((k) => k.id)]) {
      assert.equal(uiMod.hasPendingOverlay(client, "bead", id), true, `${id} should have pending overlay`);
      const projBead = uiMod.projectOptimisticState(client, client.state).beads.find((b) => b.id === id);
      assert.ok(projBead.labels.includes("project:beta"), `${id} should immediately project project:beta`);
    }

    // Stale snapshot before mutation resolves keeps overlays
    optimisticMod.reconcilePendingOverlays(client, ["bead"]);
    assert.equal(uiMod.hasPendingOverlay(client, "bead", "ep-1.2"), true);

    // Resolve parent first -> bounded parallel batch of 6 children starts immediately!
    await Promise.resolve();
    await Promise.resolve();
    assert.ok(resolvers.has("ep-1"));
    resolvers.get("ep-1").resolve({ ...ep, labels: ["project:beta"] });
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
    assert.equal(maxInFlight, 6, "children must patch in bounded parallel batches of 6");

    // Resolve batch 1 (ep-1.1..6) with ep-1.3 failing
    for (let i = 1; i <= 6; i++) {
      const cid = `ep-1.${i}`;
      if (i === 3) resolvers.get(cid).reject(new Error("dolt lock on child 3"));
      else resolvers.get(cid).resolve({ ...kids[i - 1], labels: ["project:beta"] });
    }
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();

    // Resolve batch 2 (ep-1.7..8)
    for (let i = 7; i <= 8; i++) {
      const cid = `ep-1.${i}`;
      resolvers.get(cid).resolve({ ...kids[i - 1], labels: ["project:beta"] });
    }
    for (let t = 0; t < 8; t++) await Promise.resolve();

    // Succeeded beads committed to project:beta, ONLY ep-1.3 rolled back to project:alpha, warning toast emitted!
    assert.equal(uiMod.hasPendingOverlay(client, "bead", "ep-1"), false);
    assert.equal(uiMod.hasPendingOverlay(client, "bead", "ep-1.3"), false);
    assert.ok(client.state.beads.find((b) => b.id === "ep-1").labels.includes("project:beta"));
    assert.ok(client.state.beads.find((b) => b.id === "ep-1.1").labels.includes("project:beta"));
    assert.ok(client.state.beads.find((b) => b.id === "ep-1.3").labels.includes("project:alpha"), "failed child must roll back");
    assert.ok(client.state.beads.find((b) => b.id === "ep-1.8").labels.includes("project:beta"));
    assert.equal(env.notifyCalls.at(-1)?.level, "warning");
  } finally {
    client.stopBgLoop();
    await bgLoopPromise;
  }

  // Snapshot arriving BEFORE mutation settles clears matching overlay via preflightMod.beadMatchesProjectLabel
  const envRace = resetHerdrTestEnv();
  const raceClient = new clientMod.TeamClient();
  raceClient.state.beads = [{ id: "b-race", title: "Race", status: "open", labels: ["project:alpha"] }];
  let resolveRace;
  raceClient.updateBead = () => new Promise((r) => { resolveRace = r; });
  preflightMod.runOptimisticBeadProject({ client: raceClient }, envRace.createCx(), {}, {
    bead: raceClient.state.beads[0],
    targetProject: "beta",
  });
  assert.equal(uiMod.hasPendingOverlay(raceClient, "bead", "b-race"), true);
  // Fresh snapshot arrives before updateBead returns
  await Promise.resolve();
  await Promise.resolve();
  raceClient.state.beads[0] = { id: "b-race", title: "Race", status: "open", labels: ["project:beta"] };
  optimisticMod.reconcilePendingOverlays(raceClient, ["bead"]);
  assert.equal(uiMod.hasPendingOverlay(raceClient, "bead", "b-race"), false, "matching snapshot clears overlay before call returns");
  resolveRace({ id: "b-race", title: "Race", status: "open", labels: ["project:beta"] });
  await envRace.flushSpawns();
});

test("3. Rank 29+40: Batch Steer, Bulk Exit, and Send Command run bounded parallel and render live per-target progress", async () => {
  const targets = [
    { name: "A1", address: "local/t1", displayName: "A1" },
    { name: "A2", address: "local/t2", displayName: "A2" },
    { name: "A3", address: "local/t3", displayName: "A3" },
  ];

  // 3a. Batch Steer live progress mid-flight
  const envBatch = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "batch-steer", overlay: "ov-bs", targets },
    terminals: targets.map((t) => ({ address: t.address, name: t.name, state: "live", status: "idle" })),
  });
  const batchState = makeBaseState();
  const batchView = createView("overlay", envBatch.props, batchState);
  const cliResolvers = [];
  batchView.client.runTeamCli = (args) =>
    new Promise((resolve) => {
      cliResolvers.push({ args, resolve });
    });

  batchSteerMod.sendBatchViaTeamSend(batchView, envBatch.createCx(), targets, "/status");
  await Promise.resolve();
  assert.equal(cliResolvers.length, 3, "targets start concurrently up to bounded concurrency 4");
  const midTree = renderWithGuard(envBatch, () =>
    overlayRegistryMod.renderOverlay(batchView, envBatch.createCx(), envBatch.theme, batchState),
  );
  assert.match(collectText(findById(midTree, "ov-batch-steer-send")).join(""), /Sending 0\/3/);
  assert.match(collectText(findById(midTree, "ov-batch-steer-result-0")).join(" "), /Sending\.\.\./);

  // Settle first one while others still running -> shows 1/3
  cliResolvers[0].resolve({ ok: true, data: { queued: false } });
  await Promise.resolve();
  await Promise.resolve();
  const midTree2 = renderWithGuard(envBatch, () =>
    overlayRegistryMod.renderOverlay(batchView, envBatch.createCx(), envBatch.theme, batchState),
  );
  assert.match(collectText(findById(midTree2, "ov-batch-steer-send")).join(""), /Sending 1\/3/);
  assert.match(collectText(findById(midTree2, "ov-batch-steer-result-0")).join(" "), /Sent/);
  assert.match(collectText(findById(midTree2, "ov-batch-steer-result-1")).join(" "), /Sending\.\.\./);

  cliResolvers[1].resolve({ ok: true, data: { queued: true, message_id: "m-2" } });
  cliResolvers[2].resolve({ ok: false, error: "offline" });
  await envBatch.flushSpawns();
  const doneTree = renderWithGuard(envBatch, () =>
    overlayRegistryMod.renderOverlay(batchView, envBatch.createCx(), envBatch.theme, batchState),
  );
  assert.match(collectText(findById(doneTree, "ov-batch-steer-result-1")).join(" "), /Queued/);
  assert.match(collectText(findById(doneTree, "ov-batch-steer-result-2")).join(" "), /Failed.*offline/);

  // 3b. Bulk Exit live progress mid-flight
  const remoteTargets = [
    { name: "R1", address: "box/t1", displayName: "R1" },
    { name: "R2", address: "box/t2", displayName: "R2" },
  ];
  const hcResolvers = [];
  const envExit = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "confirm-bulk-exit", overlay: "ov-be", targets: remoteTargets },
    machines: [{ name: "box", layout: "ready" }],
    terminals: remoteTargets.map((t) => ({ address: t.address, name: t.name, state: "live", status: "idle" })),
    hcImpl: (args) =>
      new Promise((resolve) => {
        hcResolvers.push({ args, resolve });
      }),
  });
  const exitView = createView("overlay", envExit.props, makeBaseState());
  bulkExitMod.executeBulkExit(exitView, envExit.createCx(), remoteTargets);
  await Promise.resolve();
  assert.equal(hcResolvers.length, 2, "remote hc kill runs concurrently");
  const exitMid = renderWithGuard(envExit, () =>
    overlayRegistryMod.renderOverlay(exitView, envExit.createCx(), envExit.theme, exitView.client.state),
  );
  assert.ok(findById(exitMid, "ov-bulk-exit-progress"), "expected live per-target exit progress");
  assert.match(collectText(findById(exitMid, "ov-bulk-exit-confirm")).join(""), /Exiting 0\/2/);
  hcResolvers[0].resolve({ code: 0, stdout: "", stderr: "" });
  hcResolvers[1].resolve({ code: 0, stdout: "", stderr: "" });
  await envExit.flushSpawns();
  const exitDone = renderWithGuard(envExit, () =>
    overlayRegistryMod.renderOverlay(exitView, envExit.createCx(), envExit.theme, exitView.client.state),
  );
  assert.equal(collectText(findById(exitDone, "ov-bulk-exit-results-summary")).join(""), "2 exited, 0 failed, 0 excluded");

  // 3c. Send Command live progress mid-flight
  const cmdResolvers = [];
  const envCmd = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "send-command", overlay: "ov-sc", targets },
    terminals: targets.map((t) => ({ address: t.address, name: t.name, state: "live", status: "idle" })),
    hcImpl: (args) =>
      new Promise((resolve) => {
        cmdResolvers.push({ args, resolve });
      }),
  });
  const cmdView = createView("overlay", envCmd.props, makeBaseState());
  cmdView.client.logMessage = async () => ({});
  terminalDialogsMod.sendRawToTargets(cmdView, envCmd.createCx(), targets, "/compact");
  await Promise.resolve();
  assert.equal(cmdResolvers.length, 3);
  const cmdMid = renderWithGuard(envCmd, () =>
    overlayRegistryMod.renderOverlay(cmdView, envCmd.createCx(), envCmd.theme, cmdView.client.state),
  );
  assert.match(collectText(findById(cmdMid, "ov-cmd-send")).join(""), /Sending 0\/3/);
  for (const r of cmdResolvers) r.resolve({ code: 0, stdout: "", stderr: "" });
  await envCmd.flushSpawns();
});

test("4. Rank 31+37: Merge Queue Process Next renders active-row elapsed timer without locking other rows, plus optimistic Retry/Cancel rollback & snapshot race", async () => {
  const env = resetHerdrTestEnv();
  const state = makeBaseState({
    hubFeatures: ["merge_queue"],
    mergeQueue: [
      { id: "mq-1", branch: "feat/1", base_branch: "main", status: "queued", phase: "queued", bead_id: "b-1" },
      { id: "mq-2", branch: "feat/2", base_branch: "main", status: "bounced", phase: "verify", error: "test fail", bead_id: "b-2" },
    ],
  });
  const view = createView("panel", { view: "config" }, state);
  let resolveProc;
  view.client.processMergeQueue = () => new Promise((r) => { resolveProc = r; });

  const tree0 = renderWithGuard(env, () => configMod.renderConfig(view, env.createCx(), env.theme, state));
  findById(tree0, "config-mq-process-btn")._handlers.click({}, env.createCx());

  // While processing: active row shows elapsed timer badge AND mq-2 Retry remains clickable!
  const treeProc = renderWithGuard(env, () => configMod.renderConfig(view, env.createCx(), env.theme, state));
  assert.ok(findById(treeProc, "config-mq-elapsed-mq-1"), "expected elapsed timer on active row mq-1");
  assert.match(collectText(findById(treeProc, "config-mq-process-btn")).join(""), /Processing\.\.\./);
  assert.ok(findById(treeProc, "config-mq-retry-mq-2")._handlers.click, "other rows must remain unlocked during Process Next");
  const everyTimers = env.timers.filter((tm) => tm.type === "every" && !tm.canceled);
  assert.equal(everyTimers.length, 1, "expected 1s elapsed timer ticker");

  // Optimistic Retry on mq-2 while Process Next is running + failure rollback
  let rejectRetry;
  view.client.retryMergeQueue = () => new Promise((_, rej) => { rejectRetry = rej; });
  findById(treeProc, "config-mq-retry-mq-2")._handlers.click({}, env.createCx());
  const treeRetryPending = renderWithGuard(env, () => configMod.renderConfig(view, env.createCx(), env.theme, state));
  assert.match(collectText(findById(treeRetryPending, "config-mq-item-mq-2")).join(" "), /MQ: queued/);

  await Promise.resolve();
  await Promise.resolve();
  rejectRetry(new Error("hub rejected retry"));
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(uiMod.hasPendingOverlay(view.client, "mergeQueue", "mq-2"), false);
  assert.equal(view.cfg.mqError, "hub rejected retry");
  assert.equal(env.notifyCalls.at(-1)?.level, "error");
  const treeRetryRollback = renderWithGuard(env, () => configMod.renderConfig(view, env.createCx(), env.theme, state));
  assert.match(collectText(findById(treeRetryRollback, "config-mq-item-mq-2")).join(" "), /MQ: bounced/);

  // Finish Process Next -> cancels 1s elapsed timer cleanly
  resolveProc({ processed: true, item: { branch: "feat/1", status: "merged", phase: "merged" } });
  await env.flushSpawns();
  assert.equal(everyTimers[0].canceled, true, "elapsed timer must cancel when Process Next finishes");
});

test("5. Rank 32+28+38: Runbook launch steps & Overview summarize progress + Stop card fade", async () => {
  // 5a. Runbook launch steps
  const envRb = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "runbook-launch", overlay: "ov-rb-step" },
  });
  const rbState = makeBaseState({
    hubFeatures: ["runbooks"],
    runbooks: [{
      slug: "bugfix",
      name: "Bugfix",
      team: "coding",
      launch_mode: "wave",
      beads: [{ id: "a", title: "Step A" }, { id: "b", title: "Step B" }],
    }],
  });
  const rbView = createView("overlay", envRb.props, rbState);
  let resolveLaunch;
  rbView.client.launchRunbook = () => new Promise((r) => { resolveLaunch = r; });

  const rbTree0 = renderWithGuard(envRb, () =>
    overlayRegistryMod.renderOverlay(rbView, envRb.createCx(), envRb.theme, rbState),
  );
  findById(rbTree0, "ov-rb-launch-btn")._handlers.click({}, envRb.createCx());
  const rbTreePending = renderWithGuard(envRb, () =>
    overlayRegistryMod.renderOverlay(rbView, envRb.createCx(), envRb.theme, rbState),
  );
  const stepsEl = findById(rbTreePending, "ov-rb-launch-steps");
  assert.ok(stepsEl, "expected ov-rb-launch-steps while launchRunbook is in flight");
  assert.match(collectText(stepsEl).join(" "), /Step 1\/3: Creating epic & 2 beads/);

  await Promise.resolve();
  resolveLaunch({ epic_id: "herdr-e9", beads: [{ bead_id: "herdr-e9.1" }] });
  await envRb.flushSpawns();
  assert.equal(envRb.closeOverlayCalls.at(-1)?.id, "ov-rb-step");

  // 5b. Overview summarize progress & Stop fade
  const envOv = resetHerdrTestEnv({
    agents: [{ address: "local/t1", status: "working", space_name: "Coder" }],
    terminals: [{ address: "local/t1", name: "Coder", state: "live", status: "working", labels: { "team.agent": "coder" } }],
  });
  const ovState = makeBaseState();
  const ovView = createView("panel", { view: "overview" }, ovState);
  ovView.overview.loadedOnce = true;
  let resolveForce;
  ovView.client.getFleetSummaries = () => new Promise((r) => { resolveForce = r; });

  overviewMod.refreshOverviewSummaries(ovView, envOv.createCx(), { force: true, agentCount: 1 });
  const ovTreeLoading = renderWithGuard(envOv, () =>
    overviewMod.renderOverview(ovView, envOv.createCx(), envOv.theme, ovState),
  );
  const progBanner = findById(ovTreeLoading, "ov-summary-progress-banner");
  assert.ok(progBanner, "expected ov-summary-progress-banner during summarization");
  assert.match(collectText(progBanner).join(" "), /Force re-summarizing 1 agent/);
  await Promise.resolve();
  const ovEvery = envOv.timers.filter((tm) => tm.type === "every" && !tm.canceled);
  assert.equal(ovEvery.length, 1);

  resolveForce({ ok: true, data: { items: [], llm_configured: true, llm_model: "gpt-test" } });
  await envOv.flushSpawns();
  assert.equal(ovEvery[0].canceled, true, "overview summary ticker must cancel on settle");

  // Stop card shows Stopping... while hc kill in flight
  let resolveKill;
  envOv.hcImpl = () => new Promise((r) => { resolveKill = r; });
  const ovTreeReady = renderWithGuard(envOv, () =>
    overviewMod.renderOverview(ovView, envOv.createCx(), envOv.theme, ovState),
  );
  findById(ovTreeReady, "ov-summary-stop-local/t1")._handlers.click({}, envOv.createCx());
  const ovTreeArmed = renderWithGuard(envOv, () =>
    overviewMod.renderOverview(ovView, envOv.createCx(), envOv.theme, ovState),
  );
  findById(ovTreeArmed, "ov-summary-stop-local/t1")._handlers.click({}, envOv.createCx());
  const ovTreeStopping = renderWithGuard(envOv, () =>
    overviewMod.renderOverview(ovView, envOv.createCx(), envOv.theme, ovState),
  );
  assert.equal(collectText(findById(ovTreeStopping, "ov-summary-stop-local/t1")).join(""), "Stopping...");
  await Promise.resolve();
  await Promise.resolve();
  resolveKill({ code: 0, stdout: "", stderr: "" });
  await envOv.flushSpawns();
});

test("6. Rank 33: Automations enable/pause toggles apply optimistically across all 4 kinds, survive stale snapshots, and roll back on failure", async () => {
  const env = resetHerdrTestEnv();
  const state = makeBaseState({
    hubFeatures: ["context_rules", "webhooks", "chains"],
    automations: [
      { id: "a-1", name: "Sched 1", enabled: true, schedule_kind: "interval", interval_sec: 3600, target_mode: "temp", agent: "coder", prompt: "p" },
    ],
    contextRules: [
      { id: "r-1", name: "Rule 1", enabled: false, scope_type: "global", priority: 50, body: "b" },
    ],
    webhooks: [
      { id: "w-1", slug: "gh", name: "GH", enabled: true, target_mode: "persistent", agent: "coder" },
    ],
    chains: [
      { id: "c-1", name: "Chain 1", enabled: true, trigger_event: "bead.review", steps: [{ id: "s1", agent: "coder" }] },
    ],
  });
  const view = createView("panel", { view: "automations" }, state);
  let resolveSched;
  let rejectRule;
  view.client.updateAutomation = () => new Promise((r) => { resolveSched = r; });
  view.client.updateContextRule = () => new Promise((_, rej) => { rejectRule = rej; });

  const tree0 = renderWithGuard(env, () => automationsMod.renderAutomations(view, env.createCx(), env.theme, state));
  await env.flushSpawns();
  // Selected schedule is a-1 (enabled: true) -> click toggle switch -> immediately pauses both list switch AND right-pane editor
  findById(tree0, "auto-switch-sched-a-1")._handlers.click({}, env.createCx());
  assert.equal(uiMod.hasPendingOverlay(view.client, "automation", "a-1"), true);
  assert.equal(view.auto.schedEnabled, false);
  const treeSchedPending = renderWithGuard(env, () => automationsMod.renderAutomations(view, env.createCx(), env.theme, state));
  assert.equal(findById(treeSchedPending, "auto-switch-sched-a-1")._handlers.click, undefined, "in-flight toggle disabled");
  assert.ok(findById(treeSchedPending, "auto-switch-rule-r-1")._handlers.click, "other toggles remain unlocked");

  // Stale snapshot before PATCH returns preserves optimistic disabled state
  optimisticMod.reconcilePendingOverlays(view.client, ["automation"]);
  assert.equal(uiMod.hasPendingOverlay(view.client, "automation", "a-1"), true);

  // Matching snapshot before PATCH returns clears overlay cleanly
  state.automations[0] = { ...state.automations[0], enabled: false };
  optimisticMod.reconcilePendingOverlays(view.client, ["automation"]);
  assert.equal(uiMod.hasPendingOverlay(view.client, "automation", "a-1"), false);
  await Promise.resolve();
  resolveSched({ ...state.automations[0], enabled: false });
  await env.flushSpawns();

  // Rule toggle failure rolls back switch + sets st.error + emits error toast
  findById(treeSchedPending, "auto-switch-rule-r-1")._handlers.click({}, env.createCx());
  assert.equal(uiMod.hasPendingOverlay(view.client, "contextRule", "r-1"), true);
  assert.equal(uiMod.projectOptimisticState(view.client, state).contextRules[0].enabled, true);
  await Promise.resolve();
  await Promise.resolve();
  rejectRule(new Error("rule patch failed"));
  await env.flushSpawns();
  assert.equal(uiMod.hasPendingOverlay(view.client, "contextRule", "r-1"), false);
  assert.equal(state.contextRules[0].enabled, false);
  assert.equal(view.auto.error, "rule patch failed");
  assert.equal(env.notifyCalls.at(-1)?.level, "error");
});

test("7. Rank 21+47: Bead Detail optimistic comment rollback & Memory optimistic delete with rollback", async () => {
  // 7a. Bead Detail comment optimistic append + failure rollback restores draft
  const envBd = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "bead-detail", beadId: "b-cmt", overlay: "ov-cmt" },
  });
  const bdState = makeBaseState({
    beads: [{ id: "b-cmt", title: "Comment bead", status: "open", priority: 2, labels: [], comments: [] }],
  });
  const bdView = createView("overlay", envBd.props, bdState);
  bdView.overlayState.beadDetail = { ...bdState.beads[0], comments: [], dependents: [] };
  let rejectComment;
  bdView.client.addBeadComment = () => new Promise((_, rej) => { rejectComment = rej; });
  bdView.client.getBeadDetail = async () => bdView.overlayState.beadDetail;

  bdView.overlayState.commentText = "Looks good to ship";
  const bdTree0 = renderWithGuard(envBd, () =>
    overlayRegistryMod.renderOverlay(bdView, envBd.createCx(), envBd.theme, bdState),
  );
  findById(bdTree0, "ov-bead-comment-submit")._handlers.click({}, envBd.createCx());
  assert.equal(bdView.overlayState.commentText, "", "comment input cleared immediately");
  const bdTreePending = renderWithGuard(envBd, () =>
    overlayRegistryMod.renderOverlay(bdView, envBd.createCx(), envBd.theme, bdState),
  );
  assert.ok(findById(bdTreePending, "ov-bead-c-0"), "pending comment rendered immediately");
  assert.match(collectText(findById(bdTreePending, "ov-bead-c-0")).join(" "), /Looks good to ship/);

  await Promise.resolve();
  await Promise.resolve();
  rejectComment(new Error("comment failed"));
  await envBd.flushSpawns();
  assert.equal(bdView.overlayState.commentText, "Looks good to ship", "failed comment restores input draft");
  assert.equal(bdView.overlayState.error, "comment failed");
  assert.equal(envBd.notifyCalls.at(-1)?.level, "error");

  // 7b. Memory optimistic delete + rollback on error
  const envMem = resetHerdrTestEnv();
  const memState = makeBaseState({
    memories: [{ key: "k-del", content: "temp val" }],
    notes: [{ id: "n-del", agent: "coder", kind: "note", title: "Note del", body: "body" }],
  });
  const memView = createView("panel", { view: "memory" }, memState);
  let rejectDel;
  memView.client.deleteMemory = () => new Promise((_, rej) => { rejectDel = rej; });
  const memTree0 = renderWithGuard(envMem, () => memoryMod.renderMemory(memView, envMem.createCx(), envMem.theme, memState));
  findById(memTree0, "mem-del-bd-k-del-0")._handlers.click({}, envMem.createCx());
  const memTreeArmed = renderWithGuard(envMem, () => memoryMod.renderMemory(memView, envMem.createCx(), envMem.theme, memState));
  findById(memTreeArmed, "mem-del-bd-k-del-0")._handlers.click({}, envMem.createCx());

  // Card disappears immediately while delete is in flight
  const memTreePending = renderWithGuard(envMem, () => memoryMod.renderMemory(memView, envMem.createCx(), envMem.theme, memState));
  assert.equal(findById(memTreePending, "mem-del-bd-k-del-0"), null, "deleted memory card hidden optimistically");

  await Promise.resolve();
  await Promise.resolve();
  rejectDel(new Error("bd delete failed"));
  await envMem.flushSpawns();
  const memTreeRollback = renderWithGuard(envMem, () => memoryMod.renderMemory(memView, envMem.createCx(), envMem.theme, memState));
  assert.ok(findById(memTreeRollback, "mem-del-bd-k-del-0"), "failed delete restores memory card");
  assert.equal(memView.memory.error, "bd delete failed");
  assert.equal(envMem.notifyCalls.at(-1)?.level, "error");
});

test("8. DATA_VERSION advances whenever background/detached work settles (success, guard/confirm early-return, or error)", async () => {
  const { SHARED_KEYS } = await import("../herdr/mods/team/constants.js");
  const verOf = (env) => Number(env.sharedMap.get(SHARED_KEYS.DATA_VERSION)) || 0;

  // 8a. runBusy & runBusyKey advance DATA_VERSION on both success and error
  const envUi = resetHerdrTestEnv();
  const target = { busy: false, busyKeys: new Set(), error: "", status: "" };
  let v = verOf(envUi);
  uiMod.runBusy(envUi.createCx(), target, async () => {});
  await envUi.flushSpawns();
  assert.ok(verOf(envUi) > v, "runBusy success must bump DATA_VERSION");
  v = verOf(envUi);
  uiMod.runBusy(envUi.createCx(), target, async () => { throw new Error("boom"); });
  await envUi.flushSpawns();
  assert.ok(verOf(envUi) > v, "runBusy error must bump DATA_VERSION");

  v = verOf(envUi);
  uiMod.runBusyKey(envUi.createCx(), target, "k1", async () => {});
  await envUi.flushSpawns();
  assert.ok(verOf(envUi) > v, "runBusyKey success must bump DATA_VERSION");
  v = verOf(envUi);
  uiMod.runBusyKey(envUi.createCx(), target, "k1", async () => { throw new Error("boom2"); });
  await envUi.flushSpawns();
  assert.ok(verOf(envUi) > v, "runBusyKey error must bump DATA_VERSION");

  // 8b. runLaunchAndFocus advances DATA_VERSION on !res.ok early-return, crash early-return, thrown error, and success
  const envLp = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "load-team", overlay: "ov-lp-dv" },
  });
  const lpView = createView("overlay", envLp.props, makeBaseState());
  const lpOv = { busy: false, error: "", kind: "load-team" };

  // !res.ok early-return
  v = verOf(envLp);
  lpView.client.runTeamCli = async () => ({ ok: false, error: "bad preset" });
  shellOverlayMod.runLaunchAndFocus(lpView, envLp.createCx(), lpOv, ["teams", "launch", "x", "--json"], { overlayId: "ov-lp-dv" });
  await envLp.flushSpawns();
  assert.ok(verOf(envLp) > v, "runLaunchAndFocus !res.ok early-return must bump DATA_VERSION");

  // thrown error
  v = verOf(envLp);
  lpView.client.runTeamCli = async () => { throw new Error("cli crash"); };
  shellOverlayMod.runLaunchAndFocus(lpView, envLp.createCx(), lpOv, ["teams", "launch", "x", "--json"], { overlayId: "ov-lp-dv" });
  await envLp.flushSpawns();
  assert.ok(verOf(envLp) > v, "runLaunchAndFocus error must bump DATA_VERSION");

  // crash probe early-return
  envLp.hcImpl = async (args) => {
    if (args[0] === "get") return { code: 0, stdout: JSON.stringify({ address: "local/t-c", state: "finished", exit_code: 1 }), stderr: "" };
    if (args[0] === "read") return { code: 0, stdout: "bad model", stderr: "" };
    return { code: 0, stdout: "", stderr: "" };
  };
  v = verOf(envLp);
  lpView.client.runTeamCli = async () => ({ ok: true, data: { lead_terminal: "local/t-c" } });
  shellOverlayMod.runLaunchAndFocus(lpView, envLp.createCx(), lpOv, ["teams", "launch", "x", "--json"], { overlayId: "ov-lp-dv" });
  await envLp.flushSpawns();
  assert.ok(verOf(envLp) > v, "runLaunchAndFocus crash early-return must bump DATA_VERSION");

  // success
  envLp.hcImpl = async (args) => {
    if (args[0] === "get") return { code: 0, stdout: JSON.stringify({ address: "local/t-ok", state: "live", status: "working" }), stderr: "" };
    return { code: 0, stdout: "", stderr: "" };
  };
  v = verOf(envLp);
  lpView.client.runTeamCli = async () => ({ ok: true, data: { lead_terminal: "local/t-ok" } });
  shellOverlayMod.runLaunchAndFocus(lpView, envLp.createCx(), lpOv, ["teams", "launch", "x", "--json"], { overlayId: "ov-lp-dv" });
  await envLp.flushSpawns();
  assert.ok(verOf(envLp) > v, "runLaunchAndFocus success must bump DATA_VERSION");

  // 8c. Bead Detail Merge Branch advances DATA_VERSION on preview, error, and success (and omits Approve & Close)
  let mergeCode = 0;
  let mergeStderr = "";
  const envBd = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "bead-detail", beadId: "b-dv", overlay: "ov-bd-dv" },
    execImpl: async (cmd, args) => {
      if (cmd === "git" && args.includes("show-ref")) return { code: 0, stdout: "", stderr: "" };
      if (cmd === "git" && args.includes("rev-parse")) return { code: 0, stdout: "main\n", stderr: "" };
      if (cmd === "git" && args.includes("merge-base")) return { code: 1, stdout: "", stderr: "" };
      if (cmd === "git" && args.includes("rev-list")) return { code: 0, stdout: "2\n", stderr: "" };
      if (cmd === "git" && args.includes("merge")) return { code: mergeCode, stdout: "", stderr: mergeStderr };
      return { code: 0, stdout: "", stderr: "" };
    },
  });
  const bdState = makeBaseState({
    identityStatus: "ready",
    identityContext: { ownMachine: "core:A-local", aliasToMachine: {}, machineToAlias: {} },
    beads: [{ id: "b-dv", title: "DV bead", status: "in_progress", priority: 1, labels: ["stage:review"] }],
    runs: [{ id: "r-dv", bead_id: "b-dv", agent: "coder", machine: "core:A-local", branch: "bead/b-dv", repo: "/tmp/repo", status: "completed" }],
  });
  const bdView = createView("overlay", envBd.props, bdState);
  bdView.overlayState.beadDetail = { ...bdState.beads[0], comments: [], dependents: [] };
  bdView.client.getBeadDetail = async () => bdView.overlayState.beadDetail;

  // Preview click
  v = verOf(envBd);
  const bdTree0 = renderWithGuard(envBd, () => overlayRegistryMod.renderOverlay(bdView, envBd.createCx(), envBd.theme, bdState));
  assert.equal(findById(bdTree0, "ov-bead-approve-close"), null, "Task Detail footer must not render Approve & Close");
  findById(bdTree0, "ov-bead-merge-branch")._handlers.click({}, envBd.createCx());
  await envBd.flushSpawns();
  assert.equal(bdView.overlayState.confirmMergeBranch, "bead/b-dv");
  assert.equal(bdView.overlayState.busy, false);
  assert.ok(verOf(envBd) > v, "Merge Branch preview must bump DATA_VERSION");

  // Merge error path
  v = verOf(envBd);
  mergeCode = 1;
  mergeStderr = "merge conflict";
  const bdTreeErr = renderWithGuard(envBd, () => overlayRegistryMod.renderOverlay(bdView, envBd.createCx(), envBd.theme, bdState));
  findById(bdTreeErr, "ov-bead-merge-branch")._handlers.click({}, envBd.createCx());
  await envBd.flushSpawns();
  assert.equal(bdView.overlayState.busy, false);
  assert.match(bdView.overlayState.error, /merge conflict/);
  assert.ok(verOf(envBd) > v, "Merge Branch error must bump DATA_VERSION");

  // Success path (preview + merge)
  mergeCode = 0;
  mergeStderr = "";
  const bdTreePreview2 = renderWithGuard(envBd, () => overlayRegistryMod.renderOverlay(bdView, envBd.createCx(), envBd.theme, bdState));
  findById(bdTreePreview2, "ov-bead-merge-branch")._handlers.click({}, envBd.createCx());
  await envBd.flushSpawns();
  v = verOf(envBd);
  const bdTreeOk = renderWithGuard(envBd, () => overlayRegistryMod.renderOverlay(bdView, envBd.createCx(), envBd.theme, bdState));
  findById(bdTreeOk, "ov-bead-merge-branch")._handlers.click({}, envBd.createCx());
  await envBd.flushSpawns();
  assert.match(bdView.overlayState.status, /Click Done above to close b-dv/);
  assert.ok(verOf(envBd) > v, "Merge Branch success must bump DATA_VERSION");

  // 8d. Detached runOptimistic (bgLoop) + Merge Queue ticker advance DATA_VERSION
  const envDet = resetHerdrTestEnv();
  const detClient = new clientMod.TeamClient();
  detClient.state.beads = [{ id: "b-det", title: "Det", status: "open", labels: ["project:a"] }];
  const hostCx = envDet.createCx();
  const bgLoop = detClient._runBgLoop(hostCx);
  try {
    let rejectPatch;
    detClient.updateBead = () => new Promise((_, rej) => { rejectPatch = rej; });
    v = verOf(envDet);
    preflightMod.runOptimisticBeadProject({ client: detClient }, envDet.createCx(), {}, {
      bead: detClient.state.beads[0],
      targetProject: "b",
    });
    const vAfterApply = verOf(envDet);
    assert.ok(vAfterApply > v, "detached runOptimistic apply must bump DATA_VERSION");
    await Promise.resolve();
    await Promise.resolve();
    rejectPatch(new Error("fail detached"));
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
    assert.ok(verOf(envDet) > vAfterApply, "detached runOptimistic rollback must bump DATA_VERSION");
  } finally {
    detClient.stopBgLoop();
    await bgLoop;
  }

  // Merge Queue 1s timer tick advances DATA_VERSION
  const envMq = resetHerdrTestEnv();
  const mqState = makeBaseState({
    hubFeatures: ["merge_queue"],
    mergeQueue: [{ id: "mq-1", branch: "feat/1", base_branch: "main", status: "queued", phase: "queued" }],
  });
  const mqView = createView("panel", { view: "config" }, mqState);
  let resolveMq;
  mqView.client.processMergeQueue = () => new Promise((r) => { resolveMq = r; });
  const mqTree = renderWithGuard(envMq, () => configMod.renderConfig(mqView, envMq.createCx(), envMq.theme, mqState));
  findById(mqTree, "config-mq-process-btn")._handlers.click({}, envMq.createCx());
  const vBeforeTick = verOf(envMq);
  const ticker = envMq.timers.find((tm) => tm.type === "every" && !tm.canceled);
  assert.ok(ticker);
  ticker.fn(envMq.createCx());
  const vAfterTick = verOf(envMq);
  assert.ok(vAfterTick > vBeforeTick, "Merge Queue 1s ticker must bump DATA_VERSION");
  await Promise.resolve();
  await Promise.resolve();
  resolveMq({ processed: true, item: { branch: "feat/1", status: "merged", phase: "merged" } });
  await envMq.flushSpawns();
  assert.ok(verOf(envMq) > vAfterTick, "Merge Queue process settle must bump DATA_VERSION");
});

test("9. Custom onSuccess handlers (MQ Retry/Cancel, Automations toggle, Memory delete) clear pending overlays before requestHubRefresh fires", async () => {
  // 9a. Merge Queue Retry & Cancel clear overlays before synchronous requestHubRefresh runs
  const envMq = resetHerdrTestEnv();
  const mqState = makeBaseState({
    hubFeatures: ["merge_queue"],
    mergeQueue: [
      { id: "mq-r", branch: "feat/r", base_branch: "main", status: "bounced", bead_id: "b-1" },
      { id: "mq-c", branch: "feat/c", base_branch: "main", status: "queued", bead_id: "b-2" },
    ],
  });
  const mqView = createView("panel", { view: "config" }, mqState);
  let mqRefreshCalls = 0;
  mqView.requestHubRefresh = () => {
    mqRefreshCalls += 1;
    assert.equal(uiMod.hasPendingOverlay(mqView.client, "mergeQueue", "mq-r"), false, "Retry must clear overlay before refresh");
    assert.equal(uiMod.hasPendingOverlay(mqView.client, "mergeQueue", "mq-c"), false, "Cancel must clear overlay before refresh");
  };
  mqView.client.retryMergeQueue = async () => ({ id: "mq-r", branch: "feat/r", status: "queued", phase: "queued" });
  mqView.client.cancelMergeQueue = async () => ({ id: "mq-c", branch: "feat/c", status: "cancelled", phase: "cancelled" });

  let mqTree = renderWithGuard(envMq, () => configMod.renderConfig(mqView, envMq.createCx(), envMq.theme, mqState));
  findById(mqTree, "config-mq-retry-mq-r")._handlers.click({}, envMq.createCx());
  await envMq.flushSpawns();
  assert.equal(mqRefreshCalls, 1);
  assert.equal(uiMod.hasPendingOverlay(mqView.client, "mergeQueue", "mq-r"), false, "Retry must clear overlay even when refresh is deferred");
  assert.equal(mqState.mergeQueue[0].status, "queued");
  mqTree = renderWithGuard(envMq, () => configMod.renderConfig(mqView, envMq.createCx(), envMq.theme, mqState));
  assert.ok(findById(mqTree, "config-mq-cancel-mq-r")._handlers.click, "unlocked Cancel button must be clickable after Retry settles");

  findById(mqTree, "config-mq-cancel-mq-c")._handlers.click({}, envMq.createCx());
  await envMq.flushSpawns();
  assert.equal(mqRefreshCalls, 2);
  assert.equal(uiMod.hasPendingOverlay(mqView.client, "mergeQueue", "mq-c"), false, "Cancel must clear overlay even when refresh is deferred");
  assert.equal(mqState.mergeQueue[1].status, "cancelled");

  // 9b. Automations toggle clears overlay before requestHubRefresh so toggle is immediately re-clickable
  const envAuto = resetHerdrTestEnv();
  const autoState = makeBaseState({
    automations: [
      { id: "a-clr", name: "Auto Clear", enabled: true, schedule_kind: "interval", interval_sec: 3600, target_mode: "temp", agent: "coder", prompt: "p" },
    ],
  });
  const autoView = createView("panel", { view: "automations" }, autoState);
  let autoRefreshCalls = 0;
  autoView.requestHubRefresh = () => {
    autoRefreshCalls += 1;
    assert.equal(uiMod.hasPendingOverlay(autoView.client, "automation", "a-clr"), false, "Automations toggle must clear overlay before refresh");
  };
  autoView.client.updateAutomation = async (id, patch) => ({ ...autoState.automations[0], ...patch });
  let autoTree = renderWithGuard(envAuto, () => automationsMod.renderAutomations(autoView, envAuto.createCx(), envAuto.theme, autoState));
  await envAuto.flushSpawns();
  findById(autoTree, "auto-switch-sched-a-clr")._handlers.click({}, envAuto.createCx());
  await envAuto.flushSpawns();
  assert.equal(autoRefreshCalls, 1);
  assert.equal(uiMod.hasPendingOverlay(autoView.client, "automation", "a-clr"), false, "Automations toggle must clear overlay on settle");
  assert.equal(autoState.automations[0].enabled, false);
  autoTree = renderWithGuard(envAuto, () => automationsMod.renderAutomations(autoView, envAuto.createCx(), envAuto.theme, autoState));
  assert.ok(findById(autoTree, "auto-switch-sched-a-clr")._handlers.click, "Automations switch must unlock after settle");

  // 9c. Memory delete clears overlay on settle so re-creating the same key is not hidden by lingering apply: () => null
  const envMem = resetHerdrTestEnv();
  const memState = makeBaseState({
    memories: [{ key: "same-key", content: "v1" }],
    notes: [{ id: "n-clr", agent: "coder", kind: "note", title: "Note", body: "b" }],
  });
  const memView = createView("panel", { view: "memory" }, memState);
  let memRefreshCalls = 0;
  memView.requestHubRefresh = () => {
    memRefreshCalls += 1;
    assert.equal(uiMod.hasPendingOverlay(memView.client, "note", "n-clr"), false, "hub note delete must clear overlay before refresh");
  };
  memView.client.deleteMemory = async () => ({});
  memView.client.deleteNote = async () => ({});

  let memTree = renderWithGuard(envMem, () => memoryMod.renderMemory(memView, envMem.createCx(), envMem.theme, memState));
  findById(memTree, "mem-del-bd-same-key-0")._handlers.click({}, envMem.createCx());
  memTree = renderWithGuard(envMem, () => memoryMod.renderMemory(memView, envMem.createCx(), envMem.theme, memState));
  findById(memTree, "mem-del-bd-same-key-0")._handlers.click({}, envMem.createCx());
  await envMem.flushSpawns();
  assert.equal(uiMod.hasPendingOverlay(memView.client, "memory", "same-key"), false, "bd memory delete must clear overlay");
  memState.memories.push({ key: "same-key", content: "recreated v2" });
  memTree = renderWithGuard(envMem, () => memoryMod.renderMemory(memView, envMem.createCx(), envMem.theme, memState));
  assert.ok(findById(memTree, "mem-del-bd-same-key-0"), "re-created memory key must be visible immediately");

  findById(memTree, "mem-del-note-n-clr")._handlers.click({}, envMem.createCx());
  memTree = renderWithGuard(envMem, () => memoryMod.renderMemory(memView, envMem.createCx(), envMem.theme, memState));
  findById(memTree, "mem-del-note-n-clr")._handlers.click({}, envMem.createCx());
  await envMem.flushSpawns();
  assert.equal(memRefreshCalls, 1);
  assert.equal(uiMod.hasPendingOverlay(memView.client, "note", "n-clr"), false, "hub note delete must clear overlay");
});

test("10. Bead Detail preserves optimistic comments/deps in ov.beadDetail when getBeadDetail fails or lags, and pins stepped progress outside scrollable body", async () => {
  const env = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "bead-detail", beadId: "b-stale", overlay: "ov-stale" },
  });
  const state = makeBaseState({
    beads: [{ id: "b-stale", title: "Stale detail test", status: "open", priority: 2, labels: [], comments: [], dependencies: [] }],
  });
  const view = createView("overlay", env.props, state);
  view.overlayState.beadDetail = { ...state.beads[0], comments: [], dependencies: [], dependents: [] };
  view.client.addBeadComment = async () => ({ ok: true });
  view.client.addBeadDependency = async () => ({ ok: true });
  // Simulate getBeadDetail failing on comment and returning stale (missing dep) on addBeadDependency
  let detailMode = "fail";
  view.client.getBeadDetail = async () => {
    if (detailMode === "fail") throw new Error("getBeadDetail timeout");
    return { ...state.beads[0], comments: [{ id: "c1", author: "human", text: "Persisted comment" }], dependencies: [], dependents: [] };
  };

  view.overlayState.commentText = "Persisted comment";
  let tree = renderWithGuard(env, () => overlayRegistryMod.renderOverlay(view, env.createCx(), env.theme, state));
  findById(tree, "ov-bead-comment-submit")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(uiMod.hasPendingOverlay(view.client, "bead", "b-stale"), false);
  tree = renderWithGuard(env, () => overlayRegistryMod.renderOverlay(view, env.createCx(), env.theme, state));
  assert.match(collectText(findById(tree, "ov-bead-c-0")).join(" "), /Persisted comment/, "comment must stay visible in ov.beadDetail even if getBeadDetail failed");

  detailMode = "stale";
  view.overlayState.blockerInputText = "b-blk";
  tree = renderWithGuard(env, () => overlayRegistryMod.renderOverlay(view, env.createCx(), env.theme, state));
  findById(tree, "ov-bead-dep-add-submit")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(uiMod.hasPendingOverlay(view.client, "bead", "b-stale"), false);
  tree = renderWithGuard(env, () => overlayRegistryMod.renderOverlay(view, env.createCx(), env.theme, state));
  assert.ok(findById(tree, "ov-bead-blocker-b-blk"), "added blocker must stay visible in ov.beadDetail even if getBeadDetail returned stale data");

  // Verify stepped progress is pinned outside scrollable body in Load Team & Runbook Launch
  const envLt = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "load-team", overlay: "ov-lt-pin", teamSlug: "coding" },
  });
  const ltState = makeBaseState({
    teams: [{ slug: "coding", name: "Coding Team", default_machine: "local", repo: "/work/app", launch_mode: "team", members: [{ agent: "coder", role: "Impl", count: 1 }] }],
    agentProfiles: [{ slug: "coder", harness: "pi", model: "sonnet", role: "Implementer" }],
  });
  const ltView = createView("overlay", envLt.props, ltState);
  ltView.overlayState.busy = true;
  ltView.overlayState.launchStep = { index: 2, total: 3, label: "Verifying terminal..." };
  const ltTree = renderWithGuard(envLt, () => overlayRegistryMod.renderOverlay(ltView, envLt.createCx(), envLt.theme, ltState));
  const ltBody = findById(ltTree, "ov-team-body");
  assert.equal(findById(ltBody, "ov-team-launch-step"), null, "stepped progress must NOT live inside scrollable ov-team-body");
  assert.ok(findById(ltTree, "ov-team-launch-step"), "stepped progress must be pinned in the non-scrolling footer");
});
