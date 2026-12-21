import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

import { resetHerdrTestEnv, makeBaseState, createView, uiMod } from "./_mod_test_helpers.mjs";

const optimisticMod = await import("../herdr/mods/team/client_optimistic.js");
const constantsMod = await import("../herdr/mods/team/constants.js");
const contractsMod = await import("../herdr/mods/team/client_contracts.js");
const reviewActionsMod = await import("../herdr/mods/team/views/inbox/review_card_actions.js");
const mainMod = await import("../herdr/mods/team/main.js");
const herdr = await import("herdr");

const TEAM_MOD_DIR = path.resolve("herdr/mods/team");

function listJsFiles(dir) {
  const out = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      out.push(...listJsFiles(full));
    } else if (entry.isFile() && entry.name.endsWith(".js")) {
      out.push(full);
    }
  }
  return out.sort();
}

test("INV-UI-05 static: single-authority bumpDataVersion, requestHubRefresh, and review_card_actions send builder", () => {
  const files = listJsFiles(TEAM_MOD_DIR);
  assert.ok(files.length > 40, "expected team mod JS files");

  const dataVersionWriters = [];
  const leftovers = [];
  for (const file of files) {
    const rel = path.relative(TEAM_MOD_DIR, file).split(path.sep).join("/");
    const text = fs.readFileSync(file, "utf8");
    if (text.includes("refreshHubAfterMutation")) leftovers.push(`${rel}: refreshHubAfterMutation`);
    if (text.includes("refreshHubOrBump")) leftovers.push(`${rel}: refreshHubOrBump`);
    if (text.includes("refreshHubNow")) leftovers.push(`${rel}: refreshHubNow`);
    if (/if\s*\(\s*typeof\s+view\??\.refreshHub/.test(text)) {
      leftovers.push(`${rel}: inline refreshHub fallback`);
    }
    if (/setShared\s*\(\s*SHARED_KEYS\.DATA_VERSION\b/.test(text)) {
      dataVersionWriters.push(rel);
    }
  }

  assert.deepEqual(leftovers, [], `unexpected legacy refresh helpers:\n${leftovers.join("\n")}`);
  assert.deepEqual(dataVersionWriters, ["client_optimistic.js"], "only client_optimistic.js may write DATA_VERSION");

  for (const rel of ["lifecycle.js", "lifecycle_queue.js", "views/helpers/window_labels.js"]) {
    const text = fs.readFileSync(path.join(TEAM_MOD_DIR, rel), "utf8");
    assert.match(text, /\bbumpDataVersion\s*\(\s*\)/, `${rel} must call bumpDataVersion()`);
  }

  const reviewActionsText = fs.readFileSync(
    path.join(TEAM_MOD_DIR, "views/inbox/review_card_actions.js"),
    "utf8",
  );
  assert.doesNotMatch(reviewActionsText, /runTeamCli\s*\(\s*\[\s*["']send["']/, "must not build raw send argv");
  assert.match(reviewActionsText, /\bbuildTeamSendArgs\s*\(/, "must use buildTeamSendArgs");
});

test("INV-UI-05 dynamic: requestHubRefresh is synchronous, prefers view.requestHubRefresh, and falls back to bumpRefresh({ hubOnly: true })", () => {
  assert.equal(uiMod.requestHubRefresh, optimisticMod.requestHubRefresh, "views/ui.js must re-export client_optimistic.requestHubRefresh");

  const env = resetHerdrTestEnv();
  const calls = [];
  const viewWithMethod = {
    requestHubRefresh() {
      calls.push("requestHubRefresh");
    },
    bumpRefresh(opts) {
      calls.push(["bumpRefresh", opts]);
    },
  };
  const ret1 = uiMod.requestHubRefresh(viewWithMethod);
  assert.equal(ret1, undefined, "requestHubRefresh must return undefined synchronously");
  assert.deepEqual(calls, ["requestHubRefresh"]);

  const viewFallback = {
    bumpRefresh(opts) {
      calls.push(["fallback", opts]);
    },
  };
  const ret2 = uiMod.requestHubRefresh(viewFallback);
  assert.equal(ret2, undefined);
  assert.deepEqual(calls, ["requestHubRefresh", ["fallback", { hubOnly: true }]]);

  assert.equal(uiMod.requestHubRefresh(null), undefined);
  assert.equal(uiMod.requestHubRefresh(undefined), undefined);
  assert.equal(uiMod.requestHubRefresh({}), undefined);

  env.checking = true;
  uiMod.requestHubRefresh(viewWithMethod);
  assert.equal(calls.length, 2, "must no-op while checking() is true");
});

test("INV-UI-05 dynamic: TeamMod.requestHubRefresh bumps REFRESH_NONCE with hubOnly scope synchronously", () => {
  const env = resetHerdrTestEnv();
  const client = { _pendingRefreshScope: null };
  const fakeView = { client };
  fakeView.bumpRefresh = mainMod.default.prototype.bumpRefresh.bind(fakeView);
  fakeView.requestHubRefresh = mainMod.default.prototype.requestHubRefresh.bind(fakeView);

  const before = Number(herdr.shared(constantsMod.SHARED_KEYS.REFRESH_NONCE)) || 0;
  const ret = fakeView.requestHubRefresh();
  assert.equal(ret, undefined, "TeamMod.requestHubRefresh must be synchronous");
  assert.deepEqual(client._pendingRefreshScope, { hubOnly: true });
  assert.equal(Number(herdr.shared(constantsMod.SHARED_KEYS.REFRESH_NONCE)), before + 1);

  env.checking = true;
  client._pendingRefreshScope = null;
  assert.equal(fakeView.requestHubRefresh(), undefined);
  assert.equal(client._pendingRefreshScope, null);
  assert.equal(Number(herdr.shared(constantsMod.SHARED_KEYS.REFRESH_NONCE)), before + 1);
});

test("INV-UI-05 dynamic: bumpDataVersion increments DATA_VERSION and respects checking()", () => {
  const env = resetHerdrTestEnv();
  const start = Number(herdr.shared(constantsMod.SHARED_KEYS.DATA_VERSION)) || 0;
  optimisticMod.bumpDataVersion();
  assert.equal(Number(herdr.shared(constantsMod.SHARED_KEYS.DATA_VERSION)), start + 1);

  env.checking = true;
  optimisticMod.bumpDataVersion();
  assert.equal(Number(herdr.shared(constantsMod.SHARED_KEYS.DATA_VERSION)), start + 1);
});

test("INV-UI-04 dynamic: review_card_actions submitRequestChanges routes send argv through buildTeamSendArgs", async () => {
  const env = resetHerdrTestEnv();
  const bead = { id: "b-42", title: "Review item", status: "open", labels: ["stage:review"], comments: [] };
  const state = makeBaseState({ beads: [bead] });
  const view = createView("panel", { view: "inbox" }, state);
  view.inbox.requestChangesText = "--help please fix";
  view.inbox.requestChangesBeadId = "b-42";

  const cliCalls = [];
  let refreshCount = 0;
  view.requestHubRefresh = () => {
    refreshCount += 1;
  };
  view.client.addBeadComment = async () => ({ ok: true });
  view.client.moveBeadToColumn = async (b) => ({ ...b, labels: [] });
  view.client.runTeamCli = async (args) => {
    cliCalls.push(args);
    return { ok: true, data: {} };
  };

  reviewActionsMod.submitRequestChanges(
    view,
    env.createCx(),
    state,
    bead,
    { id: "r-42", agent: "coder", terminal: "local/t1" },
  );
  await env.flushSpawns();

  assert.equal(cliCalls.length, 1);
  assert.deepEqual(
    cliCalls[0],
    contractsMod.buildTeamSendArgs({
      to: "local/t1",
      body: "Changes requested on b-42: --help please fix",
      beadId: "b-42",
    }),
  );
  assert.deepEqual(cliCalls[0], [
    "send",
    "--mode", "send",
    "--kind", "request",
    "--from", "human",
    "--json",
    "--bead", "b-42",
    "--",
    "local/t1",
    "Changes requested on b-42: --help please fix",
  ]);
  assert.equal(refreshCount, 1);
});
