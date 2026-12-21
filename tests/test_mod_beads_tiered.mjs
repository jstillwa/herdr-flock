// Tests for pure-fetch, epoch-gated tiered bead caching and reconciliation (Workstream 1A).

import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import { resetHerdrTestEnv } from "./_herdr_loader.mjs";

const clientMod = await import("../herdr/mods/team/client.js");
const beadsMod = await import("../herdr/mods/team/client_beads.js");

function makeJsonResp(payload, status = 200, headers = {}) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: {
      get: (k) => headers[String(k).toLowerCase()] ?? null,
    },
    async text() {
      return JSON.stringify(payload);
    },
  };
}

function makeClient() {
  const client = new clientMod.TeamClient();
  client.configLoaded = true;
  client.bdToken = "bd-tok";
  client.hubToken = "hub-tok";
  return client;
}

test("1. Cold load fetches open full + closed brief in parallel, steady-state fetches open only and preserves FleetIndexes array identity", async () => {
  resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  try {
    const client = makeClient();
    const calls = [];
    const openBeads = [
      { id: "b-20", title: "Second", status: "open", description: "full open desc", labels: [], updated_at: "2026-12-16T01:00:00Z" },
      { id: "b-10", title: "First", status: "in_progress", description: "wip desc", labels: [], updated_at: "2026-12-16T02:00:00Z" },
    ];
    const closedBeads = [
      { id: "b-1", title: "Done 1", status: "closed", labels: [], updated_at: "2026-12-15T01:00:00Z" },
      { id: "b-2", title: "Done 2", status: "closed", labels: ["archived"], updated_at: "2026-12-15T02:00:00Z" },
    ];

    globalThis.fetch = async (url) => {
      const u = String(url);
      calls.push(u);
      if (u.includes("/snapshot")) {
        return makeJsonResp({ revision: 1, agents: [] }, 200, { etag: 'W/"rev-1"' });
      }
      if (u.includes("/v0/beads/issues?")) {
        if (u.includes("status=closed")) {
          assert.ok(u.includes("brief=true") && u.includes("limit=1000"), `unexpected closed qs: ${u}`);
          return makeJsonResp({ items: closedBeads, has_more: false });
        }
        assert.ok(u.includes("limit=1000") && !u.includes("all=true"), `unexpected open qs: ${u}`);
        return makeJsonResp({ items: openBeads, has_more: false });
      }
      if (u.includes("/v0/beads/ready")) {
        return makeJsonResp({ items: [{ id: "b-20" }], has_more: false });
      }
      return makeJsonResp({ items: [] });
    };

    const r1 = await client.refreshAll(true);
    assert.equal(r1.changed, true);
    // Preserves open server order (b-20 before b-10), not sorted by ID
    assert.deepEqual(client.state.beads.slice(0, 2).map((b) => b.id), ["b-20", "b-10"]);
    assert.equal(client.state.beads.length, 4);
    assert.equal(client.state.beads[0].description, "full open desc");

    const prevBeadsRef = client.state.beads;
    const prevReadyRef = client.state.readyIds;
    calls.length = 0;

    // Steady-state poll (past 1000ms debounce): fetches ONLY open (no status=closed call)
    client.lastFetchAt = Date.now() - 5000;
    const r2 = await client.refreshAll(false);
    assert.equal(r2.changed, false);
    assert.equal(calls.filter((u) => u.includes("status=closed")).length, 0);
    assert.equal(calls.filter((u) => u.includes("/v0/beads/issues?")).length, 1);
    // Reuses array & Set references so v0.4.1 FleetIndexes static cache stays hot
    assert.equal(client.state.beads, prevBeadsRef);
    assert.equal(client.state.readyIds, prevReadyRef);

    // Reordered open beads with identical content produce identical computeDigest
    const digestBefore = client.computeDigest();
    const reversed = [...openBeads].reverse();
    assert.deepEqual(
      beadsMod.computeBeadDigestEntries(openBeads),
      beadsMod.computeBeadDigestEntries(reversed),
    );
    assert.equal(client.computeDigest(), digestBefore);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("2. Evicted stale epoch and mid-flight bdUrl switch cannot corrupt _beadCache or state.beads", async () => {
  resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  try {
    const client = makeClient();
    let resolveSlowEpoch1;
    let epoch1Started = false;

    globalThis.fetch = async (url) => {
      const u = String(url);
      if (u.includes("/snapshot")) return makeJsonResp({ revision: 1, agents: [] }, 200, { etag: 'W/"rev-1"' });
      if (u.includes("/v0/beads/issues?") && u.includes("status=closed") && !epoch1Started) {
        epoch1Started = true;
        return new Promise((resolve) => {
          resolveSlowEpoch1 = () => resolve(makeJsonResp({
            items: [{ id: "stale-closed", status: "closed", title: "Stale", labels: [] }],
            has_more: false,
          }));
        });
      }
      if (u.includes("/v0/beads/issues?") && u.includes("status=closed")) {
        return makeJsonResp({
          items: [{ id: "fresh-closed", status: "closed", title: "Fresh", labels: [] }],
          has_more: false,
        });
      }
      if (u.includes("/v0/beads/issues?")) {
        return makeJsonResp({
          items: [{ id: "open-1", status: "open", title: "Open", labels: [] }],
          has_more: false,
        });
      }
      return makeJsonResp({ items: [] });
    };

    const p1 = client.refreshAll(true);
    // Flush microtasks until epoch 1 is blocked on closed fetch, then force-evict (simulate >2s age)
    for (let i = 0; i < 6; i += 1) await Promise.resolve();
    client.inFlightStartedAt = Date.now() - 5000;
    const r2 = await client.refreshAll(true);
    assert.equal(r2.changed, true);
    assert.deepEqual(client.state.beads.map((b) => b.id), ["open-1", "fresh-closed"]);

    // Now resolve abandoned epoch 1 -> must NOT corrupt _beadCache or state.beads
    resolveSlowEpoch1();
    const r1 = await p1;
    assert.equal(r1.stale, true);
    assert.deepEqual(client.state.beads.map((b) => b.id), ["open-1", "fresh-closed"]);
    assert.equal(client._beadCache.closedById.has("stale-closed"), false);
    assert.equal(client._beadCache.closedById.has("fresh-closed"), true);

    // Mid-flight bdUrl switch rejects old-server commit
    const oldResult = {
      mode: "tiered",
      bdUrl: "http://old-bd:8420",
      openItems: [{ id: "old-proj-bead", status: "open" }],
      openTruncated: false,
      closedItems: [],
      closedFetched: true,
      closedTruncated: false,
      aborted: false,
    };
    const commitRes = beadsMod.commitBeadFetchResult(client, oldResult);
    assert.equal(commitRes.committed, false);
    assert.equal(client.state.beads.some((b) => b.id === "old-proj-bead"), false);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("3. Targeted detail resolution for 1-3 disappeared open beads (close, 404 delete, no loop) + confirmed write vs refreshBead read", async () => {
  resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  try {
    const client = makeClient();
    let phase = 1;
    let closedListCalls = 0;
    const detailCalls = [];

    globalThis.fetch = async (url) => {
      const u = String(url);
      if (u.includes("/snapshot")) return makeJsonResp({ revision: phase, agents: [] }, 200, { etag: `W/"rev-${phase}"` });
      if (u.includes("/v0/beads/issues/b-closed-remote")) {
        detailCalls.push("b-closed-remote");
        return makeJsonResp({ id: "b-closed-remote", status: "closed", title: "Closed remotely", labels: [], updated_at: "2026-12-16T03:00:00Z" });
      }
      if (u.includes("/v0/beads/issues/b-deleted-remote")) {
        detailCalls.push("b-deleted-remote");
        return makeJsonResp({ detail: "not found" }, 404);
      }
      if (u.includes("/v0/beads/issues?")) {
        if (u.includes("status=closed")) {
          closedListCalls += 1;
          return makeJsonResp({ items: [], has_more: false });
        }
        if (phase === 1) {
          return makeJsonResp({
            items: [
              { id: "b-stay", status: "open", title: "Stay", labels: [] },
              { id: "b-closed-remote", status: "open", title: "Will close", labels: [] },
              { id: "b-deleted-remote", status: "open", title: "Will delete", labels: [] },
            ],
            has_more: false,
          });
        }
        return makeJsonResp({
          items: [{ id: "b-stay", status: "open", title: "Stay", labels: [] }],
          has_more: false,
        });
      }
      if (u.includes("/v0/beads/ready")) {
        // Deliberately keep deleted & closed IDs in stale ready response to verify readyIds reconciliation
        return makeJsonResp({ items: [{ id: "b-stay" }, { id: "b-deleted-remote" }, { id: "b-closed-remote" }], has_more: false });
      }
      return makeJsonResp({ items: [] });
    };

    await client.refreshAll(true);
    assert.equal(closedListCalls, 1);

    // Phase 2: two beads disappear from open -> resolved via parallel getBeadDetail (NOT full closed list!)
    phase = 2;
    client.lastFetchAt = Date.now() - 5000;
    await client.refreshAll(false);
    assert.equal(closedListCalls, 1, "should NOT refetch full closed list for <=3 disappeared IDs");
    assert.deepEqual(detailCalls.sort(), ["b-closed-remote", "b-deleted-remote"]);
    assert.equal(client.state.beads.find((b) => b.id === "b-closed-remote")?.status, "closed");
    assert.equal(client.state.beads.find((b) => b.id === "b-deleted-remote"), undefined);
    assert.equal(client.state.readyIds.has("b-deleted-remote"), false);
    assert.equal(client.state.readyIds.has("b-closed-remote"), false);

    // Phase 3: next poll does NOT re-probe deleted bead (loop-proof!)
    detailCalls.length = 0;
    client.lastFetchAt = Date.now() - 5000;
    await client.refreshAll(false);
    assert.deepEqual(detailCalls, []);

    // Confirmed local close survives an older poll returning open, then prunes on server echo
    client.spliceBead({ id: "b-stay", status: "closed", title: "Stay", labels: [], updated_at: "2026-12-16T04:00:00Z" });
    assert.equal(client._beadCache.confirmedWrites.has("b-stay"), true);
    client.lastFetchAt = Date.now() - 5000;
    await client.refreshAll(false);
    assert.equal(client.state.beads.find((b) => b.id === "b-stay")?.status, "closed");
    assert.equal(client.state.readyIds.has("b-stay"), false);

    // Read-only splice (fromRead: true, like refreshBead) must NOT create a sticky confirmedWrite
    client.spliceBead(
      { id: "b-closed-remote", status: "open", title: "Stale read", labels: [] },
      { fromRead: true },
    );
    assert.equal(client._beadCache.confirmedWrites.has("b-closed-remote"), false);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("4. Show archived sticky wantClosed bypasses 1000ms debounce and schedules follow-up when poll is in flight", async () => {
  resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  try {
    const client = makeClient();
    let closedCalls = 0;
    let releaseOpenPoll = null;
    let holdNextOpen = false;

    globalThis.fetch = async (url) => {
      const u = String(url);
      if (u.includes("/snapshot")) return makeJsonResp({ revision: 1, agents: [] }, 200, { etag: 'W/"rev-1"' });
      if (u.includes("/v0/beads/issues?") && u.includes("status=closed")) {
        closedCalls += 1;
        return makeJsonResp({ items: [{ id: `c-${closedCalls}`, status: "closed", title: "Archived", labels: ["archived"] }], has_more: false });
      }
      if (u.includes("/v0/beads/issues?")) {
        if (holdNextOpen) {
          holdNextOpen = false;
          return new Promise((resolve) => {
            releaseOpenPoll = () => resolve(makeJsonResp({ items: [{ id: "o-1", status: "open" }], has_more: false }));
          });
        }
        return makeJsonResp({ items: [{ id: "o-1", status: "open" }], has_more: false });
      }
      return makeJsonResp({ items: [] });
    };

    await client.refreshAll(true);
    assert.equal(closedCalls, 1);

    // Age closed cache past 30s, keep lastFetchAt < 1000ms (inside debounce!), start an open-only poll
    client._beadCache.closedLoadedAt = beadsMod.nowMonoMs() - 60000;
    client.lastFetchAt = Date.now() - 5000;
    holdNextOpen = true;
    const inFlightPoll = client.refreshAll(false);
    for (let i = 0; i < 6; i += 1) await Promise.resolve();

    // User clicks Show Archived while open-only poll is in flight -> schedules follow-up!
    const followup = beadsMod.requestClosedBeadsRefresh(client);
    assert.ok(followup !== null);
    releaseOpenPoll();
    await inFlightPoll;
    await followup;

    assert.equal(closedCalls, 2, "follow-up closed refresh must bypass 1000ms debounce and run after inFlight settles");
    assert.equal(client._beadCache.wantClosed, false);
    assert.ok(client.state.beads.some((b) => b.id === "c-2"));
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("5. Legacy 400/422 fallback, ignored status=closed response validation, and independent ready capability", async () => {
  resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  try {
    const client = makeClient();
    const seenUrls = [];

    globalThis.fetch = async (url) => {
      const u = String(url);
      seenUrls.push(u);
      if (u.includes("/snapshot")) return makeJsonResp({ revision: 1, agents: [] }, 200, { etag: 'W/"rev-1"' });
      if (u.includes("/v0/beads/ready")) {
        if (u.includes("brief=true")) return makeJsonResp({ detail: "unsupported param" }, 400);
        return makeJsonResp({ items: [{ id: "o-1" }], has_more: false });
      }
      if (u.includes("/v0/beads/issues?") && u.includes("status=closed")) {
        // Older server silently ignores status=closed and returns mixed open+closed items!
        return makeJsonResp({
          items: [
            { id: "o-1", status: "open", title: "Open" },
            { id: "c-1", status: "closed", title: "Closed" },
          ],
          has_more: false,
        });
      }
      if (u.includes("/v0/beads/issues?")) {
        return makeJsonResp({ items: [{ id: "o-1", status: "open", title: "Open" }], has_more: false });
      }
      return makeJsonResp({ items: [] });
    };

    await client.refreshAll(true);
    // Mixed closed response normalized cleanly without dropping c-1 or duplicating o-1
    assert.deepEqual(client.state.beads.map((b) => b.id).sort(), ["c-1", "o-1"]);
    assert.ok(client._beadCache.issuesLegacyUntil > 0);
    assert.ok(client._beadCache.readyLegacyUntil > 0);

    // Independent capability test: ready 400 alone must NOT set issuesLegacyUntil
    const c2 = makeClient();
    globalThis.fetch = async (url) => {
      const u = String(url);
      if (u.includes("/snapshot")) return makeJsonResp({ revision: 1, agents: [] }, 200, { etag: 'W/"rev-1"' });
      if (u.includes("/v0/beads/ready")) {
        if (u.includes("brief=true")) return makeJsonResp({ detail: "unsupported" }, 422);
        return makeJsonResp({ items: [{ id: "o-1" }], has_more: false });
      }
      if (u.includes("status=closed")) return makeJsonResp({ items: [{ id: "c-1", status: "closed" }], has_more: false });
      if (u.includes("/v0/beads/issues?")) return makeJsonResp({ items: [{ id: "o-1", status: "open" }], has_more: false });
      return makeJsonResp({ items: [] });
    };
    await c2.refreshAll(true);
    assert.equal(c2._beadCache.issuesLegacyUntil, 0);
    assert.ok(c2._beadCache.readyLegacyUntil > 0);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("6. deleteBead records confirmed delete so closed bead stays absent on next open-only refresh (C-193)", async () => {
  resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  try {
    const client = makeClient();
    globalThis.fetch = async (url, init = {}) => {
      const u = String(url);
      if (u.includes("/snapshot")) return makeJsonResp({ revision: 1, agents: [] }, 200, { etag: 'W/"rev-1"' });
      if (u.includes("/v0/beads/issues:delete") && init.method === "POST") {
        return makeJsonResp({ deleted: true });
      }
      if (u.includes("status=closed")) {
        return makeJsonResp({ items: [{ id: "c-del", status: "closed", title: "Gone" }], has_more: false });
      }
      if (u.includes("/v0/beads/issues?")) {
        return makeJsonResp({ items: [{ id: "o-keep", status: "open", title: "Stay" }], has_more: false });
      }
      if (u.includes("/v0/beads/ready")) return makeJsonResp({ items: [{ id: "o-keep" }], has_more: false });
      return makeJsonResp({ items: [] });
    };

    await client.refreshAll(true);
    assert.equal(client._beadCache.closedById.has("c-del"), true);
    assert.deepEqual(client.state.beads.map((b) => b.id).sort(), ["c-del", "o-keep"]);

    await client.deleteBead("c-del");
    assert.equal(client._beadCache.closedById.has("c-del"), false);
    assert.deepEqual(client.state.beads.map((b) => b.id), ["o-keep"]);

    // Subsequent open-only tiered refresh must NOT resurrect c-del from _beadCache.closedById.
    await client.refreshAll(false);
    assert.deepEqual(client.state.beads.map((b) => b.id), ["o-keep"]);
  } finally {
    globalThis.fetch = origFetch;
  }
});
