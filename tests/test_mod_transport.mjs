import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  clientMod,
  tomlMod,
  transportMod,
  roomMod,
  drawerBeadMod,
  studioMod,
  configMod,
  inboxMod,
  findById,
  collectText,
  makeBaseState as _makeBaseState,
  createView as _createView,
} from "./_mod_test_helpers.mjs";

const constantsMod = await import("../herdr/mods/team/constants.js");
const teamsTabMod = await import("../herdr/mods/team/views/agents_studio/teams_tab.js");
const roomodesMod = await import("../herdr/mods/team/views/agents_studio/roomodes_panel.js");
const maintMod = await import("../herdr/mods/team/views/config/maintenance_card.js");
const identityMod = await import("../herdr/mods/team/views/helpers/identity.js");
const askMeMod = await import("../herdr/mods/team/views/inbox/ask_me.js");

const { SHARED_KEYS } = constantsMod;

function makeBaseState(overrides = {}) {
  return _makeBaseState({
    apiVersion: 2,
    hubFeatures: ["agents_convert", "context_rules", "webhooks"],
    ...overrides,
  });
}

function createView(role, propOverrides = {}, clientStateOverrides = null) {
  return _createView(role, propOverrides, clientStateOverrides, {
    configLoaded: true,
    hubToken: "hub-tok",
    bdToken: "bd-tok",
  });
}

function makeIdentityContext() {
  return identityMod.buildIdentityContext(
    { core: { id: "11111111111111111111111111111111", name: "local-box" } },
    { machines: [{ id: "22222222222222222222222222222222", name: "box-a", connected: true }] },
  );
}

// ============================================================================
// 1. client_transport.js: formatCliError, runTeamCli fallback, runHcJson, inspectRunDiff
// ============================================================================

test("client_transport: parseJsonSafe and formatCliError handle all JSON/detail/stderr shapes", () => {
  resetHerdrTestEnv();

  assert.equal(transportMod.parseJsonSafe(null), null);
  assert.equal(transportMod.parseJsonSafe("   "), null);
  assert.equal(transportMod.parseJsonSafe("{bad json"), null);
  assert.deepEqual(transportMod.parseJsonSafe(' {"ok": true} '), { ok: true });

  assert.equal(
    transportMod.formatCliError({ error: "Save failed", detail: "  bad slug  " }, { code: 1 }),
    "Save failed: bad slug",
  );
  assert.equal(
    transportMod.formatCliError({ message: "Validation", detail: { field: "name" } }, { code: 1 }),
    'Validation: {"field":"name"}',
  );
  assert.equal(
    transportMod.formatCliError({ error: "Duplicate", detail: "Duplicate" }, { code: 1 }),
    "Duplicate",
  );
  assert.equal(
    transportMod.formatCliError({ detail: "Only detail" }, { code: 1 }),
    "Only detail",
  );
  assert.equal(
    transportMod.formatCliError({ extra: 42 }, { code: 2 }),
    '{"extra":42}',
  );

  // Circular detail falls back to String(detail), circular root object falls back to stderr/stdout/code
  const circular = {};
  circular.self = circular;
  assert.match(
    transportMod.formatCliError({ error: "Boom", detail: circular }, { code: 1 }),
    /Boom: \[object Object\]/,
  );
  assert.equal(
    transportMod.formatCliError(circular, { code: 3, stderr: "  stderr msg  ", stdout: "out" }),
    "stderr msg",
  );
  assert.equal(
    transportMod.formatCliError(null, { code: 4, stderr: "   ", stdout: "  stdout msg  " }),
    "stdout msg",
  );
  assert.equal(
    transportMod.formatCliError(null, { code: 7, stderr: "", stdout: "" }),
    "team exited 7",
  );
});

test("client_transport: runTeamCli handles checking(), primary->PATH fallback, and non-zero errors", async () => {
  const env = resetHerdrTestEnv();

  // checking() short-circuits without exec
  env.checking = true;
  const checkRes = await transportMod.runTeamCli(["agents", "list", "--json"]);
  assert.equal(checkRes.ok, false);
  assert.equal(checkRes.error, "Skipped during check mode");
  assert.equal(env.execCalls.length, 0);
  env.checking = false;

  // Primary ~/.local/bin/team throws ENOENT -> falls back to bare "team"
  env.execImpl = async (cmd, args) => {
    if (cmd.endsWith("/.local/bin/team")) {
      throw new Error("ENOENT");
    }
    return { code: 0, stdout: JSON.stringify({ synced: true, args }), stderr: "" };
  };
  const fbRes = await transportMod.runTeamCli(["agents", "sync", "--json"]);
  assert.equal(fbRes.ok, true);
  assert.equal(fbRes.data.synced, true);
  assert.equal(env.execCalls.length, 2);
  assert.equal(env.execCalls[0].cmd, "/Users/test/.local/bin/team");
  assert.equal(env.execCalls[1].cmd, "team");

  // Non-zero exit parses JSON from stderr when stdout is empty
  env.execImpl = async () => ({
    code: 2,
    stdout: "",
    stderr: JSON.stringify({ error: "Conflict", detail: "Already exists" }),
  });
  const errJsonRes = await transportMod.runTeamCli(["teams", "create"]);
  assert.equal(errJsonRes.ok, false);
  assert.equal(errJsonRes.code, 2);
  assert.equal(errJsonRes.error, "Conflict: Already exists");
  assert.equal(errJsonRes.detail, "Already exists");

  // Non-zero exit parses JSON from stdout and plain stderr fallback
  env.execImpl = async () => ({
    code: 1,
    stdout: JSON.stringify({ error: "unmerged_work", detail: "dirty" }),
    stderr: "",
  });
  const outErrRes = await transportMod.runTeamCli(["clean", "run-1"]);
  assert.equal(outErrRes.ok, false);
  assert.equal(outErrRes.data.error, "unmerged_work");
  assert.equal(outErrRes.error, "unmerged_work: dirty");
});

test("client_transport: runTeamCli does NOT fall back to PATH on timeout/non-ENOENT and uses 240s default for team launches", async () => {
  const env = resetHerdrTestEnv();

  // Primary ~/.local/bin/team times out -> MUST surface the timeout error without falling back to bare "team"
  env.execImpl = async (cmd) => {
    if (cmd.endsWith("/.local/bin/team")) {
      throw new Error("`herdr.exec`: timed out after 60000ms");
    }
    throw new Error("`herdr.exec`: cannot run team: program not found");
  };
  const timeoutRes = await transportMod.runTeamCli(["teams", "launch", "coding", "--json"]);
  assert.equal(timeoutRes.ok, false);
  assert.match(timeoutRes.error, /timed out/i);
  assert.equal(env.execCalls.length, 1, "must not re-run via PATH fallback after a non-ENOENT error");
  assert.equal(env.execCalls[0].cmd, "/Users/test/.local/bin/team");
  assert.equal(env.execCalls[0].opts.timeout, 240000, "multi-agent team launch gets 240s default timeout");

  // Regular short CLI commands still default to 60s
  env.execCalls.length = 0;
  env.execImpl = async () => ({ code: 0, stdout: "{}", stderr: "" });
  const shortRes = await transportMod.runTeamCli(["agents", "list", "--json"]);
  assert.equal(shortRes.ok, true);
  assert.equal(env.execCalls[0].opts.timeout, 60000);
});

test("client_transport: runHc covers checking, sleep timeout when setTimeout throws, and success", async () => {
  const env = resetHerdrTestEnv();

  env.checking = true;
  const skipped = await transportMod.runHc(["ls", "--all", "--json"]);
  assert.equal(skipped.skipped, true);
  assert.equal(env.hcCalls.length, 0);
  env.checking = false;

  env.hcImpl = () => new Promise(() => {});
  let sleepCalls = 0;
  await assert.rejects(
    () =>
      transportMod.runHc(["send", "--", "t1", "hi"], {
        timeoutMs: 20,
        sleep: () => {
          sleepCalls += 1;
          return Promise.resolve();
        },
      }),
    /hc send -- t1 hi timed out after 20ms/,
  );
  assert.equal(sleepCalls, 1);

  env.hcImpl = async (args) => ({ code: 0, stdout: JSON.stringify({ ok: true, args }), stderr: "" });
  const ok = await transportMod.runHc(["get", "t1", "--json"], { timeoutMs: 100 });
  assert.equal(ok.code, 0);
  assert.deepEqual(JSON.parse(ok.stdout).args, ["get", "t1", "--json"]);
});

test("client_transport: runHcJson covers checking, failure, malformed JSON, and success", async () => {
  const env = resetHerdrTestEnv();

  env.checking = true;
  assert.equal(await transportMod.runHcJson(["server", "status", "--json"]), null);
  env.checking = false;

  env.hcImpl = async () => {
    throw new Error("socket down");
  };
  await assert.rejects(
    () => transportMod.runHcJson(["server", "status", "--json"]),
    (e) => e.code === "identity_unavailable" && /socket down/.test(e.message),
  );

  env.hcImpl = async () => ({ code: 1, stdout: "", stderr: "not running" });
  await assert.rejects(
    () => transportMod.runHcJson(["machine", "ls", "--json"]),
    (e) => e.code === "identity_unavailable" && /not running/.test(e.message),
  );

  env.hcImpl = async () => ({ code: 0, stdout: "[]", stderr: "" });
  await assert.rejects(
    () => transportMod.runHcJson(["machine", "ls", "--json"]),
    (e) => e.code === "identity_unavailable" && /empty or malformed JSON/.test(e.message),
  );

  env.hcImpl = async () => ({ code: 0, stdout: '{"id":"abc"}', stderr: "" });
  assert.deepEqual(await transportMod.runHcJson(["server", "status", "--json"]), { id: "abc" });
});

test("client_transport: inspectRunDiff covers guards, identity routing, git failures, clean, and dirty branches", async () => {
  const env = resetHerdrTestEnv();
  const idCtx = makeIdentityContext();

  // Missing run or worktree
  const noWt = await transportMod.inspectRunDiff(null);
  assert.equal(noWt.error, "No worktree recorded for run");
  assert.equal(noWt.commitCount, 0);

  // Unresolved identity_state
  const unresState = await transportMod.inspectRunDiff({
    worktree: "/tmp/wt-1",
    identity_state: "unresolved",
    base_commit: "abc1234",
    base_branch: "main",
  });
  assert.match(unresState.error, /unresolved/);

  // Canonical machine unreachable
  const unreach = await transportMod.inspectRunDiff(
    { worktree: "/tmp/wt-1", machine: "core:99999999999999999999999999999999" },
    idCtx,
  );
  assert.match(unreach.error, /not paired|disconnected|unreachable|Offline/i);

  // Non-canonical machine with identityCtx present
  const nonCanon = await transportMod.inspectRunDiff({ worktree: "/tmp/wt-1", machine: "local" }, idCtx);
  assert.match(nonCanon.error, /unresolved/);

  // git status non-zero exit
  env.execImpl = async () => ({ code: 128, stdout: "", stderr: "not a git repository" });
  const gitFail = await transportMod.inspectRunDiff(
    { worktree: "/tmp/wt-1", machine: "core:11111111111111111111111111111111" },
    idCtx,
  );
  assert.equal(gitFail.error, "not a git repository");

  // git status throws exception
  env.execImpl = async () => {
    throw new Error("exec crashed");
  };
  const gitThrow = await transportMod.inspectRunDiff({ worktree: "/tmp/wt-2", machine: "local" });
  assert.equal(gitThrow.error, "exec crashed");

  // Clean working tree with base_commit + working diff fallback rejection
  env.execCalls = [];
  env.execImpl = async (_cmd, args) => {
    if (args[0] === "status") return { code: 0, stdout: "", stderr: "" };
    if (args[0] === "diff" && args.includes("--stat") && args.length === 3) {
      return { code: 0, stdout: " 1 file changed, 3 insertions(+)\n", stderr: "" };
    }
    if (args[0] === "rev-list") return { code: 0, stdout: "2\n", stderr: "" };
    if (args[0] === "diff" && args.length === 2) {
      return Promise.reject(new Error("diff failed"));
    }
    return { code: 0, stdout: "", stderr: "" };
  };
  const cleanDiff = await transportMod.inspectRunDiff(
    {
      worktree: "/tmp/wt-3",
      machine: "core:22222222222222222222222222222222",
      base_commit: "deadbeef",
      base_branch: "main",
    },
    idCtx,
  );
  assert.equal(cleanDiff.error, "");
  assert.equal(cleanDiff.dirty, false);
  assert.equal(cleanDiff.commitCount, 2);
  assert.equal(cleanDiff.diffStat, " 1 file changed, 3 insertions(+)");
  assert.equal(cleanDiff.workingDiffStat, "");
  assert.equal(env.execCalls[0].opts.on, "box-a");

  // Dirty working tree without base_commit on remote legacy machine
  env.execCalls = [];
  env.execImpl = async (_cmd, args) => {
    if (args[0] === "status") return { code: 0, stdout: " M src/app.js\n", stderr: "" };
    if (args[0] === "diff") return { code: 0, stdout: " src/app.js | 2 +-\n", stderr: "" };
    return { code: 0, stdout: "", stderr: "" };
  };
  const dirtyDiff = await transportMod.inspectRunDiff({ worktree: "/tmp/wt-4", machine: "box-b" });
  assert.equal(dirtyDiff.error, "");
  assert.equal(dirtyDiff.dirty, true);
  assert.equal(dirtyDiff.statusPorcelain, " M src/app.js");
  assert.equal(dirtyDiff.workingDiffStat, " src/app.js | 2 +-");
  assert.equal(env.execCalls[0].opts.on, "box-b");
});

test("client_transport & TeamClient: hubRequest/bdRequest unify config load, tokens, sleep opts, and feature_unavailable", async () => {
  resetHerdrTestEnv();
  const client = new clientMod.TeamClient();
  let loadConfigCalls = 0;
  client.loadConfig = async (force) => {
    loadConfigCalls += 1;
    assert.equal(force, false);
    client.config = { ...tomlMod.defaultConfig(), bd_url: "http://127.0.0.1:8420/", hub_url: "http://127.0.0.1:8421/" };
    client.bdToken = "bd-secret";
    client.hubToken = "hub-secret";
    client.configLoaded = true;
    return client.config;
  };
  client.state.hubFeatures = ["snapshot", "webhooks", "shepherd_copilot"];

  const seen = [];
  client.fetchJson = async (url, token, opts) => {
    seen.push({ url, token, opts });
    return { ok: true };
  };

  const sleepFn = () => Promise.resolve();
  assert.deepEqual(transportMod.reqSleepOpts({ sleep: sleepFn, timeoutMs: "250" }), {
    sleep: sleepFn,
    timeoutMs: 250,
  });
  assert.deepEqual(transportMod.reqSleepOpts({ sleep: "bad", timeoutMs: 0 }), {});

  await transportMod.hubRequest(client, "POST", "/notes", { body: { text: "hi" }, opts: { sleep: sleepFn, timeoutMs: 1200 } });
  await transportMod.bdRequest(client, "PATCH", "/v0/beads/issues/b-1", { body: { actor: "a" }, opts: { timeoutMs: 900 } });
  await client.hubRequest("POST", "/shepherd/memory-upkeep", { body: { project: "p" }, feature: "shepherd_copilot", opts: { sleep: sleepFn } });
  await client.bdRequest("GET", "/v0/beads/memories", { opts: { _fromPoll: true, timeoutMs: 500 } });

  assert.equal(loadConfigCalls, 4);
  assert.equal(seen[0].url, "http://127.0.0.1:8421/notes");
  assert.equal(seen[0].token, "hub-secret");
  assert.equal(seen[0].opts.method, "POST");
  assert.deepEqual(seen[0].opts.body, { text: "hi" });
  assert.equal(seen[0].opts.sleep, sleepFn);
  assert.equal(seen[0].opts.timeoutMs, 1200);

  assert.equal(seen[1].url, "http://127.0.0.1:8420/v0/beads/issues/b-1");
  assert.equal(seen[1].token, "bd-secret");
  assert.equal(seen[1].opts.method, "PATCH");
  assert.equal(seen[1].opts.timeoutMs, 900);

  assert.equal(seen[2].url, "http://127.0.0.1:8421/shepherd/memory-upkeep");
  assert.equal(seen[2].opts.sleep, sleepFn);

  assert.equal(seen[3].url, "http://127.0.0.1:8420/v0/beads/memories");
  assert.equal(seen[3].opts._fromPoll, true);

  // Folded stalled & copilot actions work directly on TeamClient
  await client.deliverMessages({ sleep: sleepFn });
  await client.updateRun("run-9", { stall_dismissed: true }, { timeoutMs: 400 });
  await client.runShepherdMemoryUpkeep({ project: "alpha" }, { sleep: sleepFn });
  await client.actMemoryUpkeepItem("prop-1", { item_type: "role", key: "coder", action: "apply" }, { timeoutMs: 600 });
  assert.equal(seen.length, 8);
  assert.equal(seen[4].url, "http://127.0.0.1:8421/messages/deliver");
  assert.equal(seen[5].url, "http://127.0.0.1:8421/runs/run-9");
  assert.equal(seen[5].opts.method, "PATCH");
  assert.equal(seen[6].url, "http://127.0.0.1:8421/shepherd/memory-upkeep");
  assert.equal(seen[7].url, "http://127.0.0.1:8421/copilot/proposals/prop-1/memory-upkeep/item");

  // Unified feature_unavailable error code across all feature-gated methods (including memory upkeep)
  client.state.hubFeatures = ["snapshot"];
  const gatedCalls = [
    ["context_rules", () => client.createContextRule({ name: "r" })],
    ["webhooks", () => client.createWebhook({ slug: "w", name: "w" })],
    ["chains", () => client.createChain({ name: "c" })],
    ["shepherd_copilot", () => client.runShepherdMemoryUpkeep({})],
    ["shepherd_copilot", () => client.actMemoryUpkeepItem("p-1", {})],
    ["merge_queue", () => client.enqueueMergeQueue({})],
    ["agents_convert", () => client.convertAgentProfile({ mode: "to_md", data: {} })],
    ["runbooks", () => client.previewRunbook("rb-1", {})],
  ];
  for (const [feature, call] of gatedCalls) {
    await assert.rejects(
      call,
      (err) => err && err.code === "feature_unavailable" && err.feature === feature && err.message.includes(feature),
    );
  }
});

// ============================================================================
// 2. views/room/drawer_bead.js: empty pane, diff display, complete & clean flows

test("views/ui: runBusy manages busy/error/status, forwards sleep, and honors isActive/shouldNotify", async () => {
  const uiMod = await import("../herdr/mods/team/views/ui.js");
  const env = resetHerdrTestEnv();
  const target = { busy: false, error: "old", status: "old-ok", seq: 1 };
  let receivedSleep = null;
  let notifyCount = 0;
  const cx = env.createCx();
  const origNotify = cx.notify;
  cx.notify = () => {
    notifyCount += 1;
    origNotify.call(cx);
  };
  const origSpawn = cx.spawn;
  cx.spawn = (fn) =>
    origSpawn((asyncCx) => {
      asyncCx.sleep = () => Promise.resolve();
      const origAsyncNotify = asyncCx.notify;
      asyncCx.notify = () => {
        notifyCount += 1;
        origAsyncNotify.call(asyncCx);
      };
      return fn(asyncCx);
    });

  const started = uiMod.runBusy(cx, target, async (_asyncCx, sleepOpts) => {
    receivedSleep = sleepOpts.sleep;
    target.status = "done";
  });
  assert.equal(started, true);
  assert.equal(target.busy, true);
  assert.equal(target.error, "");
  assert.equal(target.status, "");
  // Re-entrant call while busy is skipped
  assert.equal(uiMod.runBusy(cx, target, async () => {}), false);
  await env.flushSpawns();
  assert.equal(typeof receivedSleep, "function");
  assert.equal(target.busy, false);
  assert.equal(target.status, "done");
  assert.equal(notifyCount, 2);

  // Error capture + isActive false suppresses stale clear/error
  target.seq = 2;
  uiMod.runBusy(
    cx,
    target,
    { isActive: () => target.seq === 2, shouldNotify: () => false },
    async () => {
      target.seq = 3;
      throw new Error("stale failure");
    },
  );
  await env.flushSpawns();
  assert.equal(target.busy, true);
  assert.equal(target.error, "");
  assert.equal(notifyCount, 3);
});

test("requestWithTimeout and fetchSnapshot reject malformed HTTP 200 JSON without wiping client state (C-201)", async () => {
  resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  try {
    const client = new clientMod.TeamClient();
    client.configLoaded = true;
    client.hubToken = "hub-tok";
    client.state.hubOnline = true;
    client.state.hasSynced = true;
    client._hasSyncedHub = true;
    client.state.hubFeatures = ["snapshot", "webhooks"];
    client.state.runs = [{ id: "r-keep", status: "running" }];

    globalThis.fetch = async () => ({
      ok: true,
      status: 200,
      headers: { get: () => null },
      text: async () => "<html>proxy login</html>",
    });

    await assert.rejects(
      () => transportMod.fetchSnapshot("http://127.0.0.1:8421/snapshot", "tok", null, { retries: 0 }),
      (err) => err?.code === "invalid_json" && err?.status === 200 && /Malformed JSON/.test(err.message),
    );

    // ExpectJson=false allows plain-text 200 responses (e.g., Slack "ok").
    const plain = await transportMod.requestWithTimeout("http://example.invalid/hook", "", {
      method: "POST",
      body: { hi: true },
      expectJson: false,
      redactUrlPath: true,
    });
    assert.equal(plain.resp.status, 200);

    // Strike 1 of malformed /snapshot preserves existing runs/features and hubOnline.
    await client.refreshHubSnapshot({ force: true });
    assert.equal(client.state.hubOnline, true);
    assert.deepEqual(client.state.runs, [{ id: "r-keep", status: "running" }]);
    assert.deepEqual(client.state.hubFeatures, ["snapshot", "webhooks"]);
  } finally {
    globalThis.fetch = origFetch;
  }
});
