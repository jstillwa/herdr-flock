import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import { resetHerdrTestEnv } from "./_herdr_loader.mjs";

const {
  MAX_DISK_DIAG_LINES,
  _resetDiagLogForTests,
  describeCommandArgs,
  flushDiagLog,
  getClientDiagLogPath,
  getRecentDiagEvents,
  recordDiagEvent,
  sanitizeDiagText,
  sanitizeDiagUrl,
} = await import("../herdr/mods/team/diag_log.js");
const { requestWithTimeout, runHc, runTeamCli } = await import("../herdr/mods/team/client_transport.js");
const { subscribeRevisionEvents } = await import("../herdr/mods/team/sse_client.js");
const { TeamClient } = await import("../herdr/mods/team/client.js");
const { default: TeamMod, _resetClientForTests } = await import("../herdr/mods/team/main.js");

test("1. diag_log redacts credentials, strips URL query/userinfo, and keeps command labels payload-safe", () => {
  resetHerdrTestEnv();
  _resetDiagLogForTests();

  const text = sanitizeDiagText("Authorization: Bearer secret-tok-999 token=xyz123\nnext line");
  assert.doesNotMatch(text, /secret-tok-999/);
  assert.doesNotMatch(text, /xyz123/);
  assert.doesNotMatch(text, /\n/);
  assert.match(text, /\[REDACTED\]/);

  assert.equal(
    sanitizeDiagUrl("http://alice:pw@127.0.0.1:8421/snapshot?token=secret#hash"),
    "http://127.0.0.1:8421/snapshot",
  );
  assert.equal(describeCommandArgs("hc", ["send", "--json", "t1", "private prompt body"]), "hc send");
  assert.equal(describeCommandArgs("hc", ["exec", "--on", "dev-01", "--", "git", "status"]), "hc exec (git status)");
  assert.equal(describeCommandArgs("team", ["spawn", "coder", "--task", "secret instructions"]), "team spawn");
  assert.equal(describeCommandArgs("team", ["teams", "launch", "core"]), "team teams launch");
});

test("2. checking() mode suppresses diagnostic recording and disk flush", async () => {
  const env = resetHerdrTestEnv({ checking: true });
  _resetDiagLogForTests();

  const rec = recordDiagEvent({ level: "error", event: "fetch_timeout", detail: "should skip" });
  assert.equal(rec, null);
  assert.equal(getRecentDiagEvents().length, 0);
  const res = await flushDiagLog();
  assert.equal(res.skipped, true);
  assert.equal(env.writeTextFileCalls.length, 0);
});

test("3. transport timeouts and errors (fetch, hc, team CLI, SSE) record structured client diag events", async () => {
  const env = resetHerdrTestEnv({ allowSetTimeout: true });
  _resetDiagLogForTests();

  const origFetch = globalThis.fetch;
  try {
    // 3a) fetch timeout -> logs fetch_timeout_retry + fetch_timeout without leaking query/auth
    globalThis.fetch = () => new Promise(() => {});
    await assert.rejects(
      () =>
        requestWithTimeout(
          "http://127.0.0.1:8421/snapshot?secret=123",
          "bearer-token-abc",
          { method: "GET", timeoutMs: 25, retries: 1, retryDelayMs: 5 },
          (ms) => new Promise((r) => env.nativeSetTimeout(r, ms)),
        ),
      /timed out after 25ms/,
    );

    // 3b) hc timeout + non-zero exit
    env.hcImpl = () => new Promise(() => {});
    await assert.rejects(
      () =>
        runHc(["send", "t1", "secret payload"], {
          timeoutMs: 20,
          sleep: (ms) => new Promise((r) => env.nativeSetTimeout(r, ms)),
        }),
      /timed out after 20ms/,
    );

    env.hcImpl = async () => ({ code: 1, stdout: "", stderr: "terminal t1 not found" });
    const badHc = await runHc(["get", "t1", "--json"]);
    assert.equal(badHc.code, 1);

    // 3c) team CLI exit error
    env.execImpl = async () => ({ code: 1, stdout: "", stderr: JSON.stringify({ error: "timeout", detail: "hc ls timed out after 15s" }) });
    const badCli = await runTeamCli(["reconcile", "--json"]);
    assert.equal(badCli.ok, false);

    // 3d) SSE connect timeout
    await assert.rejects(
      () =>
        subscribeRevisionEvents({
          url: "http://127.0.0.1:8421/events",
          token: "secret-sse-token",
          connectTimeoutMs: 20,
          sleep: (ms) => new Promise((r) => env.nativeSetTimeout(r, ms)),
          connectFn: () => new Promise(() => {}),
        }),
      /timed out after 20ms/,
    );

    const events = getRecentDiagEvents();
    const kinds = events.map((e) => e.event);
    assert.ok(kinds.includes("fetch_timeout_retry"), `expected fetch_timeout_retry in ${kinds}`);
    assert.ok(kinds.includes("fetch_timeout"), `expected fetch_timeout in ${kinds}`);
    assert.ok(kinds.includes("hc_timeout"), `expected hc_timeout in ${kinds}`);
    assert.ok(kinds.includes("hc_exit_error"), `expected hc_exit_error in ${kinds}`);
    assert.ok(kinds.includes("cli_timeout"), `expected cli_timeout in ${kinds}`);
    assert.ok(kinds.includes("sse_timeout"), `expected sse_timeout in ${kinds}`);

    const serialized = JSON.stringify(events);
    assert.doesNotMatch(serialized, /bearer-token-abc/);
    assert.doesNotMatch(serialized, /secret-sse-token/);
    assert.doesNotMatch(serialized, /secret payload/);
    assert.doesNotMatch(serialized, /secret=123/);

    const hcTimeout = events.find((e) => e.event === "hc_timeout");
    assert.equal(hcTimeout.command, "hc send");
    assert.equal(hcTimeout.timeout_ms, 20);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("4. flushDiagLog coalesces batches, retries stale CAS snapshots, bounds line count, and flushes on sidebar close()", async () => {
  const env = resetHerdrTestEnv();
  _resetDiagLogForTests();
  _resetClientForTests();

  const logPath = getClientDiagLogPath();
  assert.equal(logPath, `${env.home}/.local/state/herdr-team/client.log.jsonl`);

  // Seed more than MAX_DISK_DIAG_LINES to verify bounded trimming.
  const preExisting = [];
  for (let i = 0; i < MAX_DISK_DIAG_LINES + 10; i += 1) {
    preExisting.push(JSON.stringify({ ts: `2026-12-15T00:00:00.${String(i).padStart(3, "0")}Z`, source: "client", level: "warn", event: `old_${i}` }));
  }
  env.files.set(logPath, `${preExisting.join("\n")}\n`);

  recordDiagEvent({ level: "error", event: "fetch_timeout", target: "http://127.0.0.1:8421/snapshot", timeout_ms: 15000, detail: "timed out" });
  recordDiagEvent({ level: "error", event: "hc_timeout", command: "hc ls", timeout_ms: 10000, detail: "timed out" });

  // Force one stale snapshot CAS failure on the first writeTextFile attempt.
  let attempts = 0;
  const origWrite = env.writeTextFileImpl;
  env.writeTextFileImpl = async (path, text, expected) => {
    attempts += 1;
    if (attempts === 1) throw new Error(`stale snapshot for ${path}`);
    return origWrite(path, text, expected);
  };

  const res = await flushDiagLog();
  assert.equal(res.flushed, 2);
  assert.equal(attempts, 2);

  const lines = env.files.get(logPath).trim().split("\n");
  assert.equal(lines.length, MAX_DISK_DIAG_LINES);
  const lastTwo = lines.slice(-2).map((l) => JSON.parse(l));
  assert.equal(lastTwo[0].event, "fetch_timeout");
  assert.equal(lastTwo[1].event, "hc_timeout");

  // Service offline -> online transition + sidebar close() flush.
  env.writeTextFileImpl = origWrite;
  const client = new TeamClient();
  client._hasSyncedHub = true;
  client.state.hubOnline = true;
  client._recordHubFailure("snapshot timeout");
  client._recordHubFailure("snapshot timeout");
  assert.equal(client.state.hubOnline, false);
  client._recordHubSuccess();
  assert.equal(client.state.hubOnline, true);

  const mod = new TeamMod();
  mod.role = "sidebar";
  mod.client = client;
  await mod.close();

  const updatedLines = env.files.get(logPath).trim().split("\n").map((l) => JSON.parse(l));
  const lastEvents = updatedLines.slice(-2).map((e) => e.event);
  assert.deepEqual(lastEvents, ["service_offline", "service_online"]);
});
