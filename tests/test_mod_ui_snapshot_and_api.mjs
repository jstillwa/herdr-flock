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

test("43. refreshAll uses GET /snapshot with ETag/304 Not Modified, surfaces upgrade hint on 404, and saveAgentProfile/saveTeamPreset write local mirrors via writeTextFile without exec", async () => {
  const env = resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  try {
    const client = new clientMod.TeamClient();
    client.configLoaded = true;
    client.bdToken = "bd-tok";
    client.hubToken = "hub-tok";

    const hubRequests = [];
    let snapshotCalls = 0;
    let currentRevision = 1;
    let snapshotMode = "normal";

    const snapRev1 = {
      revision: 1,
      api_version: 1,
      features: ["snapshot", "context_rules", "webhooks", "activity", "agents_convert"],
      hub_machine: "local",
      runs: [{ id: "run-1", status: "running", updated_at: "2026-04-20T00:00:00Z" }],
      messages: [{ id: "msg-1", status: "queued", body: "hello" }],
      questions: [{ id: "q-1", status: "open" }],
      automations: [{ id: "auto-1", name: "Daily", enabled: true }],
      automation_runs: [{ id: "ar-1", status: "ok" }],
      context_rules: [{ id: "cr-1", name: "Rule", enabled: true, body: "Always test" }],
      webhooks: [{ id: "wh-1", slug: "hook", name: "Hook", enabled: true }],
      webhook_events: [{ id: "we-1", webhook_id: "wh-1", status: "held" }],
      notes: [{ id: "n-1", body: "note" }],
      teams: [{ slug: "core", name: "Core", members: [] }],
      agents: [{ slug: "coder", display_name: "Coder", harness: "pi", model: "sonnet", role: "Dev", markdown: "---\nslug: coder\n---\n" }],
      agent_state: [{ scope: "global", agent: "coder", handoff_md: "handoff" }],
      settings: { max_concurrent_runs: 6, idle_watchdog_sec: 45 },
      activity: { "local/t1": { subagents: 2, bg_jobs: 1, summary: "working" } },
    };

    const snapRev2 = {
      ...snapRev1,
      revision: 2,
      runs: [{ id: "run-1", status: "completed", updated_at: "2026-04-20T00:01:00Z" }],
      notes: [{ id: "n-1", body: "note" }, { id: "n-2", body: "updated" }],
    };

    globalThis.fetch = async (url, init = {}) => {
      const u = String(url);
      if (u.startsWith("http://127.0.0.1:8421")) {
        hubRequests.push({ url: u, headers: init.headers || {} });
      }
      if (u.includes("/snapshot")) {
        snapshotCalls += 1;
        if (snapshotMode === "404") {
          return {
            ok: false,
            status: 404,
            async text() {
              return JSON.stringify({ detail: "Not Found" });
            },
          };
        }
        if (snapshotMode === "offline") {
          throw new Error("connection refused");
        }
        const ifNoneMatch = init.headers?.["If-None-Match"];
        const activeSnap = currentRevision === 1 ? snapRev1 : snapRev2;
        const activeEtag = `"rev-${currentRevision}"`;
        if (ifNoneMatch && ifNoneMatch === activeEtag) {
          return {
            ok: false,
            status: 304,
            headers: {
              get(name) {
                return String(name).toLowerCase() === "etag" ? activeEtag : null;
              },
            },
            async text() {
              throw new Error("resp.text() must not be called on 304 Not Modified");
            },
          };
        }
        return {
          ok: true,
          status: 200,
          headers: {
            get(name) {
              return String(name).toLowerCase() === "etag" ? activeEtag : null;
            },
          },
          async text() {
            return JSON.stringify(activeSnap);
          },
        };
      }
      if (u.includes("/v0/beads/issues")) {
        return { ok: true, status: 200, async text() { return JSON.stringify({ items: [], has_more: false }); } };
      }
      if (u.includes("/v0/beads/context")) {
        return { ok: true, status: 200, async text() { return JSON.stringify({ backend: "dolt", database: "herdr" }); } };
      }
      if (u.includes("/settings")) {
        return { ok: true, status: 200, async text() { return JSON.stringify({ max_concurrent_runs: 8 }); } };
      }
      return { ok: true, status: 200, async text() { return JSON.stringify({ items: [] }); } };
    };

    // 1) Initial refreshAll calls GET /snapshot (1 hub request, not 14) and unpacks all fields
    const r1 = await client.refreshAll(true);
    assert.equal(r1.changed, true);
    assert.equal(snapshotCalls, 1);
    assert.equal(hubRequests.length, 1, "must make exactly 1 hub HTTP request via /snapshot");
    assert.equal(hubRequests[0].headers["If-None-Match"], undefined);
    assert.equal(client.hubEtag, '"rev-1"');
    assert.equal(client.state.hubOnline, true);
    assert.equal(client.state.runs[0].id, "run-1");
    assert.equal(client.state.messages[0].id, "msg-1");
    assert.equal(client.state.questions[0].id, "q-1");
    assert.equal(client.state.automations[0].id, "auto-1");
    assert.equal(client.state.automationRuns[0].id, "ar-1");
    assert.equal(client.state.contextRules[0].id, "cr-1");
    assert.equal(client.state.webhooks[0].id, "wh-1");
    assert.equal(client.state.webhookEvents[0].id, "we-1");
    assert.equal(client.state.notes[0].id, "n-1");
    assert.equal(client.state.teams[0].slug, "core");
    assert.equal(client.state.agentProfiles[0].slug, "coder");
    assert.equal(client.state.agentStates[0].agent, "coder");
    assert.equal(client.state.hubSettings.max_concurrent_runs, 6);
    assert.equal(client.state.terminalActivity["local/t1"].subagents, 2);

    // 2) Second refreshAll(true) sends If-None-Match and handles 304 Not Modified without changing digest
    hubRequests.length = 0;
    const r2 = await client.refreshAll(true);
    assert.equal(r2.changed, false, "304 Not Modified with unchanged bd must yield changed === false");
    assert.equal(hubRequests.length, 1);
    assert.equal(hubRequests[0].headers["If-None-Match"], '"rev-1"');
    assert.equal(client.state.hubOnline, true);
    assert.equal(client.state.runs[0].status, "running");
    assert.equal(client.state.notes.length, 1);

    // 3) New ETag / revision propagates updated state and changed === true
    hubRequests.length = 0;
    currentRevision = 2;
    const r3 = await client.refreshAll(true);
    assert.equal(r3.changed, true);
    assert.equal(hubRequests.length, 1);
    assert.equal(hubRequests[0].headers["If-None-Match"], '"rev-1"');
    assert.equal(client.hubEtag, '"rev-2"');
    assert.equal(client.state.runs[0].status, "completed");
    assert.equal(client.state.notes.length, 2);

    // 4) 2-strike offline debounce: first blip preserves hubOnline & hubEtag; second strike flips offline while preserving hubEtag
    snapshotMode = "offline";
    await client.refreshAll(true);
    assert.equal(client.state.hubOnline, true);
    assert.equal(client.hubEtag, '"rev-2"');
    await client.refreshAll(true);
    assert.equal(client.state.hubOnline, false);
    assert.equal(client.hubEtag, '"rev-2"');

    snapshotMode = "normal";
    currentRevision = 1;
    hubRequests.length = 0;
    const rRec = await client.refreshAll(true);
    assert.equal(rRec.changed, true);
    assert.equal(hubRequests[0].headers["If-None-Match"], '"rev-2"', "must reuse preserved If-None-Match after offline");
    assert.equal(client.hubEtag, '"rev-1"');

    // 5) 404 on /snapshot makes no legacy fallback requests, clears hubEtag, and sets upgrade hint
    snapshotMode = "404";
    hubRequests.length = 0;
    await client.refreshAll(true);
    assert.equal(client.state.hubOnline, false);
    assert.equal(client.hubEtag, null);
    assert.equal(hubRequests.length, 1, "404 on /snapshot must NOT issue legacy fallback hub requests");
    assert.match(client.state.offlineReason, /404/);
    assert.match(client.state.offlineReason, /upgrade team-hub/i);

    // 6) saveAgentProfile writes canonical markdown via writeTextFile without spawning exec
    env.execCalls.length = 0;
    const agentPath = `${env.home}/.config/herdr-team/agents/coder.md`;
    env.files.set(agentPath, "---\nslug: coder\n---\nOld body\n");
    const canonicalAgentMd = "---\nslug: coder\nmodel: sonnet\n---\nNew body\n";

    globalThis.fetch = async (url, init = {}) => {
      const u = String(url);
      if (u.endsWith("/agents/coder") && init.method === "PUT") {
        return {
          ok: true,
          status: 200,
          async text() {
            return JSON.stringify({
              agent: { slug: "coder", model: "sonnet", markdown: canonicalAgentMd },
            });
          },
        };
      }
      if (u.endsWith("/teams") && init.method === "POST") {
        return {
          ok: true,
          status: 200,
          async text() {
            return JSON.stringify({
              slug: "alpha-team",
              name: "Alpha Team",
              members: [],
              yaml: "slug: alpha-team\nname: Alpha Team\nmembers: []\n",
            });
          },
        };
      }
      throw new Error(`Unexpected fetch: ${init.method || "GET"} ${u}`);
    };

    const savedAgent = await client.saveAgentProfile("coder", { data: { slug: "coder", model: "sonnet" } });
    assert.equal(savedAgent.slug, "coder");
    assert.equal(env.execCalls.length, 0, "saveAgentProfile must NOT spawn team agents sync");
    const agentManifestPath = `${env.home}/.config/herdr-team/agents/.herdr-sync.json`;
    const expectedAgentManifest = `${JSON.stringify({ version: 1, managed: ["coder.md"] }, null, 2)}\n`;
    assert.equal(env.writeTextFileCalls.length, 2);
    assert.deepEqual(env.writeTextFileCalls[0], {
      path: agentPath,
      text: canonicalAgentMd,
      expected: "---\nslug: coder\n---\nOld body\n",
    });
    assert.deepEqual(env.writeTextFileCalls[1], {
      path: agentManifestPath,
      text: expectedAgentManifest,
      expected: null,
    });
    assert.equal(env.files.get(agentPath), canonicalAgentMd);
    assert.equal(env.files.get(agentManifestPath), expectedAgentManifest);

    // Identical content and already-tracked manifest skip writeTextFile
    await client.saveAgentProfile("coder", { data: { slug: "coder", model: "sonnet" } });
    assert.equal(env.writeTextFileCalls.length, 2, "identical on-disk content must skip writeTextFile");

    // 7) saveTeamPreset writes canonical yaml + sync manifest via writeTextFile without spawning exec
    const teamPath = `${env.home}/.config/herdr-team/teams/alpha-team.yaml`;
    const teamManifestPath = `${env.home}/.config/herdr-team/teams/.herdr-sync.json`;
    const expectedTeamManifest = `${JSON.stringify({ version: 1, managed: ["alpha-team.yaml"] }, null, 2)}\n`;
    const savedTeam = await client.saveTeamPreset({ slug: "alpha-team", name: "Alpha Team", members: [] });
    assert.equal(savedTeam.slug, "alpha-team");
    assert.equal(env.execCalls.length, 0, "saveTeamPreset must NOT spawn team teams sync");
    assert.equal(env.writeTextFileCalls.length, 4);
    assert.deepEqual(env.writeTextFileCalls[2], {
      path: teamPath,
      text: "slug: alpha-team\nname: Alpha Team\nmembers: []\n",
      expected: null,
    });
    assert.deepEqual(env.writeTextFileCalls[3], {
      path: teamManifestPath,
      text: expectedTeamManifest,
      expected: null,
    });
    assert.equal(env.files.get(teamPath), "slug: alpha-team\nname: Alpha Team\nmembers: []\n");
    assert.equal(env.files.get(teamManifestPath), expectedTeamManifest);

    // 8) writeLocalMirrorFile retries once on concurrent modification and no-ops under checking()
    let failOnce = true;
    const origWrite = env.writeTextFileImpl;
    const beforeRetryCalls = env.writeTextFileCalls.length;
    env.writeTextFileImpl = async (path, text, expected) => {
      if (failOnce) {
        failOnce = false;
        env.files.set(path, "concurrently-updated");
        throw new Error("stale snapshot");
      }
      return origWrite(path, text, expected);
    };
    await client.writeLocalMirrorFile(teamPath, "final-content");
    assert.equal(env.files.get(teamPath), "final-content");
    assert.equal(env.writeTextFileCalls.length, beforeRetryCalls + 2);

    env.checking = true;
    await client.writeLocalMirrorFile(teamPath, "should-not-write");
    assert.equal(env.files.get(teamPath), "final-content");
    assert.equal(env.writeTextFileCalls.length, beforeRetryCalls + 2);
    env.checking = false;
    env.writeTextFileImpl = origWrite;

    // 9) ShellFetch missing-headers fallback derives ETag from payload.revision and sends If-None-Match on next poll
    const sfClient = new clientMod.TeamClient();
    sfClient.configLoaded = true;
    sfClient.bdToken = "bd-tok";
    sfClient.hubToken = "hub-tok";
    const sfCalls = [];
    globalThis.fetch = async (url, init = {}) => {
      const u = String(url);
      if (u.includes("/snapshot")) {
        sfCalls.push(init.headers || {});
        if (init.headers?.["If-None-Match"] === 'W/"rev-42"') {
          return {
            ok: false,
            status: 304,
            async text() {
              return "";
            },
          };
        }
        return {
          ok: true,
          status: 200,
          // Deliberately omit `headers` property to mirror Herdr ShellFetch
          async text() {
            return JSON.stringify({ ...snapRev1, revision: 42 });
          },
        };
      }
      if (u.includes("/v0/beads/issues")) {
        return { ok: true, status: 200, async text() { return JSON.stringify({ items: [], has_more: false }); } };
      }
      if (u.includes("/v0/beads/context")) {
        return { ok: true, status: 200, async text() { return JSON.stringify({ backend: "dolt", database: "herdr" }); } };
      }
      return { ok: true, status: 200, async text() { return JSON.stringify({ items: [] }); } };
    };
    const sfR1 = await sfClient.refreshAll(true);
    assert.equal(sfR1.changed, true);
    assert.equal(sfClient.hubEtag, 'W/"rev-42"');
    const sfR2 = await sfClient.refreshAll(true);
    assert.equal(sfR2.changed, false);
    assert.equal(sfCalls[1]["If-None-Match"], 'W/"rev-42"');

    // 10) Path-traversal and invalid slug rejection never calls writeTextFile
    const writeCountBeforeBadSlug = env.writeTextFileCalls.length;
    globalThis.fetch = async (url, init = {}) => {
      const u = String(url);
      if (u.endsWith("/agents/coder") && init.method === "PUT") {
        return {
          ok: true,
          status: 200,
          async text() {
            return JSON.stringify({
              agent: { slug: "../../evil", markdown: "pwned" },
            });
          },
        };
      }
      if (u.endsWith("/teams") && init.method === "POST") {
        return {
          ok: true,
          status: 200,
          async text() {
            return JSON.stringify({
              slug: "../evil-team",
              yaml: "pwned: true\n",
            });
          },
        };
      }
      throw new Error(`Unexpected fetch for bad slug test: ${u}`);
    };
    for (const badSlug of ["../../evil", "a/b", "a\\b", "BadSlug", ""]) {
      await assert.rejects(
        () => client.saveAgentProfile(badSlug, { data: { slug: badSlug } }),
        /Invalid agent slug/,
      );
      await assert.rejects(
        () => client.saveTeamPreset({ slug: badSlug, name: "Bad", members: [] }),
        /Invalid team slug/,
      );
    }
    // Even if server response tampers with slug on an otherwise valid request slug, reject before writeTextFile
    await assert.rejects(
      () => client.saveAgentProfile("coder", { data: { slug: "coder" } }),
      /Invalid agent slug/,
    );
    await assert.rejects(
      () => client.saveTeamPreset({ slug: "alpha-team", name: "Alpha", members: [] }),
      /Invalid team slug/,
    );
    assert.equal(env.writeTextFileCalls.length, writeCountBeforeBadSlug);

    // 11) Local mirror writeTextFile failure after successful hub PUT/POST returns _mirrorWarning and updates state + localMutationSeq
    env.writeTextFileImpl = async () => {
      throw new Error("EACCES: permission denied");
    };
    globalThis.fetch = async (url, init = {}) => {
      const u = String(url);
      if (u.endsWith("/agents/coder") && init.method === "PUT") {
        return {
          ok: true,
          status: 200,
          async text() {
            return JSON.stringify({
              agent: { slug: "coder", model: "opus", markdown: "---\nslug: coder\nmodel: opus\n---\n" },
            });
          },
        };
      }
      if (u.endsWith("/teams") && init.method === "POST") {
        return {
          ok: true,
          status: 200,
          async text() {
            return JSON.stringify({
              slug: "beta-team",
              name: "Beta Team",
              members: [{ agent: "coder", role: "Dev", count: 1, auto_spawn: true }],
              yaml: "slug: beta-team\nname: Beta Team\nmembers: []\n",
            });
          },
        };
      }
      if (u.endsWith("/agents/coder") && init.method === "DELETE") {
        return { ok: true, status: 200, async text() { return JSON.stringify({ deleted: true }); } };
      }
      if (u.endsWith("/teams/beta-team") && init.method === "DELETE") {
        return { ok: true, status: 200, async text() { return JSON.stringify({ deleted: true }); } };
      }
      throw new Error(`Unexpected fetch: ${init.method || "GET"} ${u}`);
    };

    const seqBeforeAgentMirrorErr = client.localMutationSeq;
    const savedWithWarn = await client.saveAgentProfile("coder", { data: { slug: "coder", model: "opus" } });
    assert.equal(savedWithWarn.slug, "coder");
    assert.match(savedWithWarn._mirrorWarning, /permission denied/);
    assert.equal(client.localMutationSeq, seqBeforeAgentMirrorErr + 1);
    assert.equal(client.state.agentProfiles.find((p) => p.slug === "coder")?.model, "opus");

    const seqBeforeTeamMirrorErr = client.localMutationSeq;
    const savedTeamWithWarn = await client.saveTeamPreset({ slug: "beta-team", name: "Beta Team", members: [] });
    assert.equal(savedTeamWithWarn.slug, "beta-team");
    assert.match(savedTeamWithWarn._mirrorWarning, /permission denied/);
    assert.equal(client.localMutationSeq, seqBeforeTeamMirrorErr + 1);
    assert.equal(client.state.teams.find((t) => t.slug === "beta-team")?.name, "Beta Team");

    // 12) Optimistic removal in deleteAgentProfile & deleteTeamPreset + getTeamAgents unchanged no-op seq
    env.writeTextFileImpl = origWrite;
    env.execImpl = async (_cmd, args) => {
      if (args?.[0] === "agents" && args?.[1] === "list") {
        return { code: 0, stdout: "[]", stderr: "" };
      }
      return { code: 0, stdout: JSON.stringify({ synced: true }), stderr: "" };
    };
    const seqBeforeDelAgent = client.localMutationSeq;
    await client.deleteAgentProfile("coder");
    assert.equal(client.localMutationSeq, seqBeforeDelAgent + 1);
    assert.equal(client.state.agentProfiles.some((p) => p.slug === "coder"), false);

    const seqBeforeDelTeam = client.localMutationSeq;
    await client.deleteTeamPreset("beta-team");
    assert.equal(client.localMutationSeq, seqBeforeDelTeam + 1);
    assert.equal(client.state.teams.some((t) => t.slug === "beta-team"), false);

    // Repeated getTeamAgents returning [] when already [] must NOT bump localMutationSeq
    client.state.agentProfiles = [];
    const seqBeforeEmptyList = client.localMutationSeq;
    await client.getTeamAgents();
    await client.getTeamAgents();
    assert.equal(client.localMutationSeq, seqBeforeEmptyList);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("46. Throwing setTimeout stub ('setTimeout is not available in the shell') never breaks withTimeout, fetchJson, makeSleepFn, or saveAgentProfile", async () => {
  const env = resetHerdrTestEnv();
  const origSetTimeout = globalThis.setTimeout;
  const origFetch = globalThis.fetch;
  let stubCallCount = 0;

  try {
    globalThis.setTimeout = () => {
      stubCallCount += 1;
      throw new Error("setTimeout is not available in the shell");
    };

    // 46a. withTimeout catches synchronous setTimeout throw and caches the bad stub ref
    const r1 = await transportMod.withTimeout(Promise.resolve("ok-1"), 500, "test1");
    assert.equal(r1, "ok-1");
    assert.equal(stubCallCount, 1);

    const r2 = await transportMod.withTimeout(Promise.resolve("ok-2"), 500, "test2");
    assert.equal(r2, "ok-2");
    assert.equal(stubCallCount, 1, "should reuse cached failure for same setTimeout function reference");

    await assert.rejects(
      () => transportMod.withTimeout(Promise.reject(new Error("boom")), 50, "op"),
      /boom/,
    );

    // 46b. makeSleepFn(null) never throws or rejects when raced through withTimeout
    const fallbackSleep = lifecycleMod.makeSleepFn(null);
    const r3 = await transportMod.withTimeout(Promise.resolve("ok-3"), 500, "test3", fallbackSleep);
    assert.equal(r3, "ok-3");

    // 46c. fetchJson and saveAgentProfile succeed both without sleep and with sleep
    const client = new clientMod.TeamClient();
    client.configLoaded = true;
    client.hubToken = "hub-tok";
    globalThis.fetch = async (url, init = {}) => {
      const u = String(url);
      if (u.endsWith("/agents/coder") && init.method === "PUT") {
        return {
          ok: true,
          status: 200,
          async text() {
            return JSON.stringify({
              agent: { slug: "coder", model: "opus", markdown: "---\nslug: coder\nmodel: opus\n---\n" },
            });
          },
        };
      }
      return {
        ok: true,
        status: 200,
        async text() {
          return JSON.stringify({ ok: true });
        },
      };
    };

    const jsonRes = await client.fetchJson("http://127.0.0.1:8421/health", "hub-tok");
    assert.equal(jsonRes.ok, true);

    const savedNoSleep = await client.saveAgentProfile("coder", { data: { slug: "coder", model: "opus" } });
    assert.equal(savedNoSleep.slug, "coder");
    assert.equal(savedNoSleep.model, "opus");

    const sleepCalled = [];
    const mockSleep = (ms) => {
      sleepCalled.push(ms);
      return new Promise(() => {});
    };
    const savedWithSleep = await client.saveAgentProfile(
      "coder",
      { data: { slug: "coder", model: "opus" } },
      { sleep: mockSleep },
    );
    assert.equal(savedWithSleep.slug, "coder");
    assert.equal(sleepCalled.length, 2, "expected mockSleep to be passed for fetch and resp.text");

    // 46d. Changing globalThis.setTimeout back to a working implementation re-checks cleanly
    globalThis.setTimeout = env.nativeSetTimeout;
    await assert.rejects(
      () => transportMod.withTimeout(new Promise(() => {}), 15, "restored-timeout"),
      /restored-timeout timed out after 15ms/,
    );
  } finally {
    globalThis.setTimeout = origSetTimeout;
    globalThis.fetch = origFetch;
  }
});

test("75. API handshake: mod gates optional features on api_version/features and old-hub 404 renders upgrade hint", async () => {
  const env = resetHerdrTestEnv();
  const origFetch = globalThis.fetch;

  try {
    // 1) Old-hub /snapshot 404 sets hubOnline=false with upgrade hint and displays it in Sidebar banner
    const oldClient = new clientMod.TeamClient();
    oldClient.configLoaded = true;
    oldClient.bdToken = "bd-tok";
    oldClient.hubToken = "hub-tok";
    const hubRequests = [];
    globalThis.fetch = async (url) => {
      const u = String(url);
      if (u.startsWith("http://127.0.0.1:8421")) {
        hubRequests.push(u);
        return { ok: false, status: 404, async text() { return JSON.stringify({ detail: "Not Found" }); } };
      }
      if (u.includes("/v0/beads/issues")) {
        return { ok: true, status: 200, async text() { return JSON.stringify({ items: [], has_more: false }); } };
      }
      if (u.includes("/v0/beads/context")) {
        return { ok: true, status: 200, async text() { return JSON.stringify({ backend: "dolt" }); } };
      }
      return { ok: true, status: 200, async text() { return JSON.stringify({ items: [] }); } };
    };
    const oldRes = await oldClient.refreshAll(true, { sleep: (ms) => env.createCx().sleep(ms) });
    assert.equal(hubRequests.length, 1);
    assert.ok(hubRequests[0].endsWith("/snapshot?view=hot"));
    assert.equal(oldRes.state.hubOnline, false);
    assert.match(oldRes.state.offlineReason, /404/);
    assert.match(oldRes.state.offlineReason, /upgrade team-hub/i);

    const sbView = createView("sidebar", {}, oldRes.state);
    const sbTree = renderWithGuard(env, () =>
      sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, oldRes.state),
    );
    const banner = findById(sbTree, "team-sidebar-offline-banner");
    assert.ok(banner, "Sidebar offline banner must render on /snapshot 404");
    const bannerText = collectText(banner).join(" ");
    assert.match(bannerText, /404/);
    assert.match(bannerText, /upgrade team-hub/i);

    // 2) Snapshot omitting 'features' (or reporting only ['snapshot']) gates optional features cleanly
    const minClient = new clientMod.TeamClient();
    minClient.configLoaded = true;
    minClient.bdToken = "bd-tok";
    minClient.hubToken = "hub-tok";
    globalThis.fetch = async (url) => {
      const u = String(url);
      if (u.includes("/snapshot")) {
        return {
          ok: true,
          status: 200,
          async text() {
            return JSON.stringify({
              revision: 7,
              api_version: 1,
              automations: [{ id: "a1", name: "Sched", enabled: true, schedule_kind: "interval", interval_sec: 60 }],
              context_rules: [{ id: "r1", name: "Rule", enabled: true, body: "x" }],
              webhooks: [{ id: "w1", slug: "hk", name: "Hook", enabled: true }],
              webhook_events: [{ id: "we1", webhook_id: "w1", status: "held", payload_preview: "{}" }],
              activity: { "core:A/t1": { subagents: 3, bg_jobs: 1, summary: "busy" } },
            });
          },
        };
      }
      if (u.includes("/v0/beads/issues")) {
        return { ok: true, status: 200, async text() { return JSON.stringify({ items: [], has_more: false }); } };
      }
      if (u.includes("/v0/beads/context")) {
        return { ok: true, status: 200, async text() { return JSON.stringify({ backend: "dolt" }); } };
      }
      return { ok: true, status: 200, async text() { return JSON.stringify({ items: [] }); } };
    };
    const minRes = await minClient.refreshAll(true, { sleep: (ms) => env.createCx().sleep(ms) });
    assert.equal(minRes.state.hubOnline, true);
    assert.equal(minRes.state.hubApiVersion, 1);
    assert.deepEqual(minRes.state.hubFeatures, []);
    assert.deepEqual(minRes.state.contextRules, []);
    assert.deepEqual(minRes.state.webhooks, []);
    assert.deepEqual(minRes.state.webhookEvents, []);
    assert.deepEqual(minRes.state.terminalActivity, {});
    assert.equal(minClient.hasFeature("context_rules"), false);
    assert.equal(minClient.hasFeature("webhooks"), false);
    assert.equal(minClient.hasFeature("activity"), false);
    assert.equal(minClient.hasFeature("agents_convert"), false);

    // Optional action methods fail closed when features are absent
    await assert.rejects(() => minClient.createContextRule({ name: "x" }), /context_rules/);
    await assert.rejects(() => minClient.createWebhook({ slug: "x" }), /webhooks/);
    await assert.rejects(() => minClient.convertAgentProfile({ mode: "to_markdown", data: {} }), /agents_convert/);
    await assert.rejects(() => minClient.exportRoomodes(), /agents_convert/);

    // 3) Views gate optional UI when features are missing from hubFeatures
    const gatedState = makeBaseState({
      hubApiVersion: 1,
      hubFeatures: ["snapshot"],
      automations: [{ id: "a1", name: "Sched", enabled: true, schedule_kind: "interval", interval_sec: 60, agent: "coder" }],
      contextRules: [{ id: "r1", name: "Rule", enabled: true, body: "x" }],
      webhooks: [{ id: "w1", slug: "hk", name: "Hook", enabled: true }],
      webhookEvents: [{ id: "we1", webhook_id: "w1", status: "held", payload_preview: "{}", received_at: "2026-04-20T00:00:00Z" }],
      terminalActivity: { "core:A-local/t1": { subagents: 2, bg_jobs: 1, summary: "subagent" } },
    });

    const panelView = createView("panel", {}, gatedState);
    const autoTree = renderWithGuard(env, () =>
      automationsMod.renderAutomations(panelView, env.createCx(), env.theme, gatedState),
    );
    assert.ok(findById(autoTree, "auto-filter-schedules"));
    assert.equal(findById(autoTree, "auto-filter-rules"), null);
    assert.equal(findById(autoTree, "auto-filter-webhooks"), null);
    assert.equal(findById(autoTree, "auto-sec-hdr-rules"), null);
    assert.equal(findById(autoTree, "auto-sec-hdr-webhooks"), null);

    const counts = helpersMod.computeCounts(gatedState, [], []);
    assert.equal(counts.heldWebhooks, 0);
    assert.equal(counts.askMe, 0);

    const inboxTree = renderWithGuard(env, () =>
      inboxMod.renderInbox(panelView, env.createCx(), env.theme, gatedState),
    );
    assert.equal(findById(inboxTree, "inbox-outside-webhooks"), null);

    const act = helpersMod.resolveTerminalActivity(gatedState, "core:A-local/t1");
    assert.equal(act.subagents, 0);
    assert.equal(act.bg_jobs, 0);

    env.sharedMap.set("team.studioTab", "agents");
    const studioTree = renderWithGuard(env, () =>
      studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, gatedState),
    );
    assert.ok(findById(studioTree, "studio-btn-new-agent"));
    assert.equal(findById(studioTree, "studio-btn-import-roomodes"), null);
    assert.equal(findById(studioTree, "studio-btn-export-roomodes"), null);

    // 4) Full api_version + features enables everything
    assert.equal(helpersMod.hasHubFeature({ hubApiVersion: 0, hubFeatures: ["webhooks"] }, "webhooks"), false);
    assert.equal(helpersMod.hasHubFeature({ hubApiVersion: 1, hubFeatures: ["webhooks"] }, "webhooks"), true);
  } finally {
    globalThis.fetch = origFetch;
  }
});
