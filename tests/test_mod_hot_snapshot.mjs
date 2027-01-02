import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  clientMod,
  helpersMod,
  agentEdMod,
  memoryMod,
  makeTestIdentityCtx,
  makeBaseState,
  createView,
  renderWithGuard,
} from "./_mod_test_helpers.mjs";

function makeConfiguredClient({ features = ["snapshot", "events"], apiVersion = 1 } = {}) {
  const client = new clientMod.TeamClient();
  client.configLoaded = true;
  client.bdToken = "bd-tok";
  client.hubToken = "hub-tok";
  client.state.hubApiVersion = apiVersion;
  client.state.hubFeatures = features;
  client.state.bdOnline = true;
  client.state.hubOnline = true;
  return client;
}

function flushTick() {
  return new Promise((resolve) => setImmediate(resolve));
}

test("1. TeamClient.fetchSnapshot requests /snapshot?view=hot on cold start and when snapshot_hot is advertised, /snapshot when unsupported, and falls back on 400/422", async () => {
  resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  const requests = [];
  let rejectHotWith = 0;
  try {
    globalThis.fetch = async (url, init = {}) => {
      const urlStr = String(url);
      requests.push({ url: urlStr, method: init.method || "GET" });
      if (rejectHotWith && urlStr.includes("view=hot")) {
        return {
          ok: false,
          status: rejectHotWith,
          headers: new Map(),
          async text() {
            return JSON.stringify({ detail: "invalid view" });
          },
        };
      }
      return {
        ok: true,
        status: 200,
        headers: new Map([["etag", 'W/"rev-1"']]),
        async text() {
          return JSON.stringify({
            revision: 1,
            api_version: 1,
            features: ["snapshot", "events"],
          });
        },
      };
    };

    const client = makeConfiguredClient({ features: ["snapshot", "events"] });

    // Known hub without snapshot_hot feature: plain /snapshot.
    await client.fetchSnapshot();
    assert.equal(requests.length, 1);
    assert.equal(requests[0].method, "GET");
    assert.equal(requests[0].url, client.hubUrl("/snapshot"));

    // Cold start (hubFeatures === null): optimistically requests /snapshot?view=hot so startup never pulls 3MB+ legacy snapshot.
    client.state.hubFeatures = null;
    await client.fetchSnapshot();
    assert.equal(requests.length, 2);
    assert.equal(requests[1].url, client.hubUrl("/snapshot?view=hot"));

    // Cold start fallback if a hub/proxy rejects ?view=hot with 400 or 422: retries plain /snapshot once.
    rejectHotWith = 400;
    await client.fetchSnapshot();
    assert.equal(requests.length, 4);
    assert.equal(requests[2].url, client.hubUrl("/snapshot?view=hot"));
    assert.equal(requests[3].url, client.hubUrl("/snapshot"));
    rejectHotWith = 0;

    // Once snapshot_hot is advertised: /snapshot?view=hot.
    client.state.hubFeatures = ["snapshot", "events", "snapshot_hot"];
    await client.fetchSnapshot();
    assert.equal(requests.length, 5);
    assert.equal(requests[4].url, client.hubUrl("/snapshot?view=hot"));
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("2. applyHubSnapshot hydrates snapshotMode, ackWatermarks, snapshotTruncated and merges cached _fullAgentProfiles", async () => {
  resetHerdrTestEnv();
  const client = makeConfiguredClient({ features: ["snapshot", "snapshot_hot"] });

  assert.equal(client.state.snapshotMode, "full");
  assert.equal(client.state.ackWatermarks, null);
  assert.equal(client.state.snapshotTruncated, null);
  assert.ok(client._fullAgentProfiles instanceof Map);
  assert.equal(client._notesLoadedFull, false);

  const fullMdV1 = "---\nslug: planner\n---\nFull planner instructions v1\n";
  client._fullAgentProfiles.set("planner", {
    slug: "planner",
    display_name: "Planner",
    harness: "claude",
    model: "sonnet",
    role: "Lead",
    content_hash: "hash-v1",
    markdown: fullMdV1,
    body: "Full planner instructions v1",
    summarized: false,
  });

  const watermarks = {
    working_osc_by_term: { "core:A-local/t1": "2027-01-02T01:05:00Z" },
    posted_by_from: { t1: "2027-01-02T01:06:00Z" },
  };
  const truncated = { notes: true, run_events: true };

  await client.applyHubSnapshot({
    revision: 20,
    api_version: 1,
    features: ["snapshot", "snapshot_hot"],
    snapshot_mode: "hot",
    ack_watermarks: watermarks,
    truncated,
    agents: [
      {
        slug: "planner",
        display_name: "Planner",
        harness: "claude",
        model: "sonnet",
        role: "Lead",
        summarized: true,
        content_hash: "hash-v1",
      },
    ],
  });

  assert.equal(client.state.snapshotMode, "hot");
  assert.deepEqual(client.state.ackWatermarks, watermarks);
  assert.deepEqual(client.state.snapshotTruncated, truncated);
  assert.equal(client.state.agentProfiles.length, 1);
  assert.equal(client.state.agentProfiles[0].markdown, fullMdV1);
  assert.equal(client.state.agentProfiles[0].body, "Full planner instructions v1");

  // When content_hash changes, stale cached markdown must NOT be merged.
  await client.applyHubSnapshot({
    revision: 21,
    api_version: 1,
    features: ["snapshot", "snapshot_hot"],
    snapshot_mode: "hot",
    ack_watermarks: watermarks,
    truncated,
    agents: [
      {
        slug: "planner",
        display_name: "Planner",
        harness: "claude",
        model: "sonnet",
        role: "Lead",
        summarized: true,
        content_hash: "hash-v2",
      },
    ],
  });

  assert.equal(client.state.agentProfiles[0].summarized, true);
  assert.equal(client.state.agentProfiles[0].content_hash, "hash-v2");
  assert.equal(client.state.agentProfiles[0].markdown, undefined);

  // Full snapshot resets hot metadata cleanly.
  await client.applyHubSnapshot({
    revision: 22,
    api_version: 1,
    features: ["snapshot"],
    agents: [
      {
        slug: "planner",
        display_name: "Planner",
        markdown: fullMdV1,
      },
    ],
  });

  assert.equal(client.state.snapshotMode, "full");
  assert.equal(client.state.ackWatermarks, null);
  assert.equal(client.state.snapshotTruncated, null);
});

test("3. TeamClient.getAgent and TeamClient.getNotes fetch full detail endpoints and cache cleanly", async () => {
  resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  const requests = [];
  const fullMd = "---\nslug: planner\n---\nDetailed planner body\n";
  const noteItems = [
    {
      id: "n-1",
      agent: "planner",
      kind: "note",
      title: "Planner Note",
      body: "Full note body",
      created_at: "2027-01-02T01:00:00Z",
    },
  ];

  try {
    globalThis.fetch = async (url, init = {}) => {
      const u = String(url);
      requests.push({
        url: u,
        method: init.method || "GET",
        auth: init.headers?.Authorization || "",
      });
      if (u.includes("/agents/planner")) {
        return {
          ok: true,
          status: 200,
          headers: new Map(),
          async text() {
            return JSON.stringify({
              slug: "planner",
              display_name: "Planner",
              harness: "claude",
              model: "sonnet",
              role: "Lead",
              content_hash: "hash-v1",
              markdown: fullMd,
              body: "Detailed planner body",
            });
          },
        };
      }
      if (u.includes("/notes?limit=200")) {
        return {
          ok: true,
          status: 200,
          headers: new Map(),
          async text() {
            return JSON.stringify({ items: noteItems });
          },
        };
      }
      throw new Error(`Unexpected fetch URL: ${u}`);
    };

    const client = makeConfiguredClient({ features: ["snapshot", "snapshot_hot"] });
    client.state.agentProfiles = [
      {
        slug: "planner",
        display_name: "Planner",
        harness: "claude",
        model: "sonnet",
        role: "Lead",
        summarized: true,
        content_hash: "hash-v1",
      },
    ];

    assert.equal(typeof client.getAgent, "function", "TeamClient must define getAgent()");
    const profile = await client.getAgent("planner");
    assert.equal(requests.length, 1);
    assert.equal(requests[0].method, "GET");
    assert.equal(requests[0].url, client.hubUrl("/agents/planner"));
    assert.equal(requests[0].auth, "Bearer hub-tok");
    assert.equal(profile.markdown, fullMd);
    assert.equal(client._fullAgentProfiles.get("planner")?.markdown, fullMd);
    assert.equal(client.state.agentProfiles[0].markdown, fullMd);

    assert.equal(typeof client.getNotes, "function", "TeamClient must define getNotes()");
    const notes = await client.getNotes({ limit: 200 });
    assert.equal(requests.length, 2);
    assert.equal(requests[1].method, "GET");
    assert.equal(requests[1].url, client.hubUrl("/notes?limit=200"));
    assert.equal(requests[1].auth, "Bearer hub-tok");
    assert.deepEqual(notes, noteItems);
    assert.deepEqual(client.state.notes, noteItems);
    assert.equal(client._notesLoadedFull, true);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("4. buildHandoffInFlightIndex consumes state.ackWatermarks when runEvents is empty and FleetIndexes invalidates on ackWatermarks change", () => {
  resetHerdrTestEnv();
  const idCtx = makeTestIdentityCtx("");
  const nowMs = Date.parse("2027-01-02T01:10:00Z");
  const workingIso = "2027-01-02T01:05:00Z";
  const postedIso = "2027-01-02T01:06:00Z";

  const baseState = makeBaseState({
    identityStatus: "ready",
    identityContext: idCtx,
    hubApiVersion: 1,
    hubFeatures: ["snapshot", "snapshot_hot"],
    snapshotMode: "hot",
    runEvents: [],
    ackWatermarks: {
      working_osc_by_term: { "core:A-local/t1": workingIso },
      posted_by_from: { t1: postedIso },
    },
    agentProfiles: [{ slug: "coder", display_name: "Coder", harness: "pi", role: "Worker" }],
    runs: [
      {
        id: "run-worker",
        bead_id: "bd-ack",
        agent: "coder",
        machine: "core:A-local",
        terminal: "core:A-local/t-worker",
        lead_addr: "core:A-local/t1",
        status: "running",
        started_at: "2027-01-02T00:50:00Z",
      },
    ],
    handoffs: [
      {
        id: "ho-1",
        bead_id: "bd-ack",
        run_id: "run-worker",
        agent: "coder",
        outcome: "review",
        created_at: "2027-01-02T01:00:00Z",
      },
    ],
    messages: [
      {
        id: "msg-rep",
        from_addr: "core:A-local/t-worker",
        to_addr: "core:A-local/t1",
        from_agent: "coder",
        to_agent: "lead",
        bead_id: "bd-ack",
        run_id: "run-worker",
        kind: "report",
        status: "delivered",
        body: "Handoff report ready",
        created_at: "2027-01-02T01:01:00Z",
        delivered_at: "2027-01-02T01:01:00Z",
      },
    ],
  });

  const handoffIdx = helpersMod.buildHandoffInFlightIndex(baseState);
  assert.equal(handoffIdx.maxWorkingOscMsByTerm.get("core:A-local/t1"), Date.parse(workingIso));
  assert.equal(handoffIdx.maxPostedMsByRawFrom.get("t1"), Date.parse(postedIso));

  const card = {
    address: "local/t-worker",
    canonicalAddress: "core:A-local/t-worker",
    beadId: "bd-ack",
    run: baseState.runs[0],
  };
  const chip = helpersMod.computeHandoffInFlight(card, baseState, nowMs, handoffIdx);
  assert.ok(chip, "expected delivered-handoff chip");
  assert.equal(chip.state, "acked");
  assert.equal(chip.label, "handoff: acked");
  assert.equal(chip.tone, "done");

  // FleetIndexes must invalidate static/handoff cache when state.ackWatermarks changes.
  const client = new clientMod.TeamClient();
  Object.assign(client.state, baseState, { ackWatermarks: null });
  const liveAgents = [{ address: "local/t-worker", status: "idle" }];
  const allTerminals = [
    {
      address: "local/t-worker",
      state: "live",
      status: "idle",
      labels: { "team.agent": "coder", "team.bead": "bd-ack", "team.run": "run-worker" },
    },
  ];
  const focused = { agent: "local/t-worker", terminal: "local/t-worker" };

  const idx1 = client.getFleetIndexes(client.state, liveAgents, allTerminals, focused);
  const hi1 = idx1.getHandoffInFlightIndex();
  assert.equal(hi1.maxWorkingOscMsByTerm.get("core:A-local/t1"), undefined);

  client.state.ackWatermarks = {
    working_osc_by_term: { "core:A-local/t1": workingIso },
    posted_by_from: { t1: postedIso },
  };

  const idx2 = client.getFleetIndexes(client.state, liveAgents, allTerminals, focused);
  const hi2 = idx2.getHandoffInFlightIndex();
  assert.notEqual(idx2, idx1, "expected FleetIndexes to invalidate when state.ackWatermarks changes");
  assert.notEqual(hi2, hi1, "expected handoff index to rebuild when state.ackWatermarks changes");
  assert.equal(hi2.maxWorkingOscMsByTerm.get("core:A-local/t1"), Date.parse(workingIso));
  assert.equal(hi2.maxPostedMsByRawFrom.get("t1"), Date.parse(postedIso));
});

test("5. Agent Editor load triggers lazy getAgent on summarized profile and Memory view triggers lazy getNotes in hot mode", async () => {
  const env = resetHerdrTestEnv();

  // 5a. Agent Editor load on summarized profile triggers client.getAgent(slug).
  const summarizedProfile = {
    slug: "planner",
    display_name: "Planner",
    harness: "claude",
    model: "sonnet",
    role: "Lead",
    summarized: true,
    content_hash: "hash-p1",
  };
  const fullProfile = {
    ...summarizedProfile,
    summarized: false,
    markdown: "---\nslug: planner\n---\nFull planner instructions\n",
    body: "Full planner instructions",
    role_definition: "Plan the work",
    custom_instructions: "Be concise",
    extra_args: ["--verbose"],
  };
  const edView = createView("room-drawer", {}, {
    agentProfiles: [summarizedProfile],
    hubApiVersion: 1,
    hubFeatures: ["snapshot", "snapshot_hot"],
    snapshotMode: "hot",
  }, { hubToken: "hub-tok" });
  const getAgentCalls = [];
  edView.client.getAgent = async (slug) => {
    getAgentCalls.push(slug);
    return fullProfile;
  };

  agentEdMod.loadAgentIntoEditor(edView, summarizedProfile, false);
  await env.flushSpawns();
  await flushTick();
  assert.deepEqual(
    getAgentCalls,
    ["planner"],
    "loading a summarized agent profile must call client.getAgent(slug)",
  );
  assert.equal(edView.agentEd.bodyVal, "Full planner instructions");

  // 5b. Memory view in hot mode triggers client.getNotes once (not on every render).
  const hotState = makeBaseState({
    hubApiVersion: 1,
    hubFeatures: ["snapshot", "snapshot_hot"],
    snapshotMode: "hot",
    snapshotTruncated: { notes: true },
    notes: [],
  });
  const memView = createView("panel", { role: "panel" }, hotState, { hubToken: "hub-tok" });
  memView.memory = memoryMod.initMemoryState();
  memView.client._notesLoadedFull = false;
  const getNotesCalls = [];
  let resolveNotes = null;
  memView.client.getNotes = (params) => {
    getNotesCalls.push(params);
    return new Promise((resolve) => {
      resolveNotes = () => {
        const items = [
          {
            id: "n-1",
            agent: "planner",
            kind: "note",
            title: "Lazy note",
            body: "Loaded on demand",
            created_at: "2027-01-02T01:00:00Z",
          },
        ];
        memView.client.state.notes = items;
        memView.client._notesLoadedFull = true;
        resolve(items);
      };
    });
  };

  // Two renders before microtasks flush must only schedule one fetch.
  renderWithGuard(env, () => memoryMod.renderMemory(memView, env.createCx(), env.theme, hotState));
  renderWithGuard(env, () => memoryMod.renderMemory(memView, env.createCx(), env.theme, hotState));
  await flushTick();
  assert.equal(getNotesCalls.length, 1, "Memory view must trigger client.getNotes once in hot mode");
  assert.equal(getNotesCalls[0]?.limit, 200);

  // Additional render while fetch is still in flight must not trigger a duplicate call.
  renderWithGuard(env, () => memoryMod.renderMemory(memView, env.createCx(), env.theme, hotState));
  await flushTick();
  assert.equal(getNotesCalls.length, 1, "Memory view must not re-fetch notes while request is in flight");

  if (resolveNotes) resolveNotes();
  await env.flushSpawns();
  await flushTick();
  assert.equal(memView.client._notesLoadedFull, true);

  // Additional render after _notesLoadedFull === true must not trigger another call.
  renderWithGuard(env, () => memoryMod.renderMemory(memView, env.createCx(), env.theme, memView.client.state));
  await flushTick();
  assert.equal(getNotesCalls.length, 1, "Memory view must not re-fetch notes after _notesLoadedFull is true");
});
