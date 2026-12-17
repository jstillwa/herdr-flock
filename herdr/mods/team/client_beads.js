// Pure-fetch, epoch-gated tiered bead caching, pagination, and digest helpers for TeamClient.

import { checking } from "herdr";
import { recordDiagEvent } from "./diag_log.js";

export const BD_PAGE_LIMIT = 1000;
export const BD_LEGACY_PAGE_LIMIT = 100;
export const MAX_BD_PAGES = 50;
export const CLOSED_BEADS_TTL_MS = 180000;
export const SHOW_ARCHIVED_STALE_MS = 30000;
export const LEGACY_REPROBE_MS = 300000;
export const CONFIRMED_WRITE_TTL_MS = 30000;
export const DISAPPEARED_DETAIL_THRESHOLD = 3;

export function nowMonoMs(clockFn = null) {
  if (typeof clockFn === "function") return Number(clockFn());
  if (typeof globalThis.performance?.now === "function") {
    return Number(globalThis.performance.now());
  }
  return Date.now();
}

export function createBeadCacheState() {
  return {
    bdUrl: "",
    issuesLegacyUntil: 0,
    readyLegacyUntil: 0,
    readyLegacyUrl: "",
    openIds: new Set(),
    openSig: "",
    closedById: new Map(),
    closedLoadedAt: 0,
    hasClosedSnapshot: false,
    closedTruncated: false,
    wantClosed: false,
    confirmedWrites: new Map(),
  };
}

export function resetBeadCache(cache, bdUrl = "") {
  cache.bdUrl = String(bdUrl || "");
  cache.issuesLegacyUntil = 0;
  cache.readyLegacyUntil = 0;
  cache.readyLegacyUrl = "";
  cache.openIds = new Set();
  cache.openSig = "";
  cache.closedById = new Map();
  cache.closedLoadedAt = 0;
  cache.hasClosedSnapshot = false;
  cache.closedTruncated = false;
  cache.wantClosed = false;
  cache.confirmedWrites = new Map();
}

export function ensureBeadCache(client) {
  if (!client._beadCache) {
    client._beadCache = createBeadCacheState();
  }
  return client._beadCache;
}

function isCapabilityRejectError(err) {
  const status = Number(err?.status);
  return status === 400 || status === 422;
}

function beadDigestTuple(b) {
  return [
    b?.id || "",
    b?.status || "",
    b?.updated_at || "",
    Array.isArray(b?.labels) ? b.labels.join(",") : "",
    b?.title || "",
    b?.assignee || "",
    b?.priority ?? "",
    b?.parent || b?.parent_id || "",
    b?.issue_type || "",
  ];
}

function compareCodePoint(a, b) {
  return a < b ? -1 : (a > b ? 1 : 0);
}

export function computeBeadDigestEntries(beads) {
  const list = Array.isArray(beads) ? beads : [];
  const tuples = new Array(list.length);
  for (let i = 0; i < list.length; i += 1) {
    tuples[i] = beadDigestTuple(list[i]);
  }
  tuples.sort((a, b) => compareCodePoint(String(a[0]), String(b[0])));
  return tuples;
}

function computeOpenSignature(openItems) {
  return JSON.stringify(computeBeadDigestEntries(openItems));
}

export async function fetchPaginatedBdItems(client, path, baseQuery, options = {}) {
  const items = [];
  const seenCursors = new Set();
  let cursor = null;
  let truncated = false;
  let pagesFetched = 0;
  const isStale = typeof options?.isStale === "function" ? options.isStale : null;

  for (let pageIdx = 0; pageIdx < MAX_BD_PAGES; pageIdx += 1) {
    if (isStale && isStale()) {
      return { items, truncated: true, aborted: true, pagesFetched };
    }
    if (cursor !== null) seenCursors.add(cursor);
    const qs = cursor ? `${baseQuery}&cursor=${encodeURIComponent(cursor)}` : baseQuery;
    const page = await client.bdRequest("GET", `${path}?${qs}`, { opts: options });
    pagesFetched += 1;
    if (Array.isArray(page?.items)) items.push(...page.items);
    const hasMore = Boolean(page?.has_more);
    const nextCursor = hasMore && page?.next_cursor ? String(page.next_cursor) : null;
    if (!hasMore) {
      break;
    }
    if (!nextCursor || seenCursors.has(nextCursor) || pageIdx + 1 >= MAX_BD_PAGES) {
      truncated = true;
      recordDiagEvent({
        level: "warn",
        event: "bd_pagination_truncated",
        target: path,
        detail: !nextCursor
          ? `${path} returned has_more=true without next_cursor`
          : (seenCursors.has(nextCursor)
            ? `${path} returned repeated cursor`
            : `${path} hit MAX_BD_PAGES (${MAX_BD_PAGES})`),
      });
      break;
    }
    cursor = nextCursor;
  }
  return { items, truncated, aborted: false, pagesFetched };
}

export async function fetchAllBeadsCompat(client, options = {}) {
  const cache = ensureBeadCache(client);
  const now = nowMonoMs(options?.nowMonoMs);
  const curUrl = client.bdUrl("");
  const useLegacy = curUrl === cache.bdUrl && now < cache.issuesLegacyUntil;
  if (useLegacy) {
    const res = await fetchPaginatedBdItems(client, "/v0/beads/issues", `all=true&limit=${BD_LEGACY_PAGE_LIMIT}`, options);
    return res.items;
  }
  try {
    const res = await fetchPaginatedBdItems(client, "/v0/beads/issues", `all=true&limit=${BD_PAGE_LIMIT}`, options);
    return res.items;
  } catch (err) {
    if (!isCapabilityRejectError(err)) throw err;
    const res = await fetchPaginatedBdItems(client, "/v0/beads/issues", `all=true&limit=${BD_LEGACY_PAGE_LIMIT}`, options);
    return res.items;
  }
}

export async function fetchAllReadyBeadsCompat(client, options = {}) {
  const cache = ensureBeadCache(client);
  const now = nowMonoMs(options?.nowMonoMs);
  const curUrl = client.bdUrl("");
  const useLegacy = curUrl === cache.readyLegacyUrl && now < cache.readyLegacyUntil;
  if (useLegacy) {
    const res = await fetchPaginatedBdItems(client, "/v0/beads/ready", `limit=${BD_LEGACY_PAGE_LIMIT}`, options);
    return res.items;
  }
  try {
    const res = await fetchPaginatedBdItems(client, "/v0/beads/ready", `limit=${BD_PAGE_LIMIT}&brief=true`, options);
    if (curUrl === cache.readyLegacyUrl) {
      cache.readyLegacyUntil = 0;
    }
    return res.items;
  } catch (err) {
    if (!isCapabilityRejectError(err)) throw err;
    cache.readyLegacyUrl = curUrl;
    cache.readyLegacyUntil = now + LEGACY_REPROBE_MS;
    const res = await fetchPaginatedBdItems(client, "/v0/beads/ready", `limit=${BD_LEGACY_PAGE_LIMIT}`, options);
    return res.items;
  }
}

async function resolveDisappearedBeads(client, disappearedIds, options) {
  if (disappearedIds.length === 0) {
    return { mode: "none", closedItems: [], reopenedItems: [], deletedIds: [], fullClosed: null };
  }
  if (disappearedIds.length > DISAPPEARED_DETAIL_THRESHOLD) {
    try {
      const closedPage = await fetchPaginatedBdItems(
        client,
        "/v0/beads/issues",
        `status=closed&limit=${BD_PAGE_LIMIT}&brief=true`,
        options,
      );
      return { mode: "full", closedItems: [], reopenedItems: [], deletedIds: [], fullClosed: closedPage };
    } catch (err) {
      recordDiagEvent({
        level: "warn",
        event: "bd_closed_refresh_failed",
        target: "/v0/beads/issues",
        detail: String(err?.message || err || "disappearance closed fetch failed"),
      });
      return { mode: "failed", closedItems: [], reopenedItems: [], deletedIds: [], fullClosed: null };
    }
  }

  const closedItems = [];
  const reopenedItems = [];
  const deletedIds = [];
  const settled = await Promise.allSettled(
    disappearedIds.map((id) =>
      client.bdRequest("GET", `/v0/beads/issues/${encodeURIComponent(id)}`, { opts: options }).then(
        (detail) => ({ id, detail }),
        (err) => ({ id, err }),
      ),
    ),
  );
  for (const entry of settled) {
    if (entry.status !== "fulfilled") continue;
    const { id, detail, err } = entry.value;
    if (err) {
      if (Number(err?.status) === 404) deletedIds.push(id);
      continue;
    }
    if (detail && detail.id) {
      if (detail.status === "closed") closedItems.push(detail);
      else reopenedItems.push(detail);
    }
  }
  return { mode: "detail", closedItems, reopenedItems, deletedIds, fullClosed: null };
}

function hasNonClosedBead(items) {
  for (let i = 0; i < items.length; i += 1) {
    const st = items[i]?.status;
    if (st && st !== "closed") return true;
  }
  return false;
}

function buildLegacyResult(bdUrl, res, legacyFallback, options) {
  return {
    mode: "legacy",
    bdUrl,
    allItems: res.items,
    truncated: res.truncated,
    aborted: res.aborted,
    legacyFallback,
    fetchedAt: nowMonoMs(options?.nowMonoMs),
  };
}

async function fetchOpenAndClosedParallel(client, ctx) {
  const { bdUrl, sameUrl, cache, force, includeClosed, prevOpenIds, confirmedIdsClosedOrDeleted, options, runLegacy } = ctx;
  const [openRes, closedRes] = await Promise.allSettled([
    fetchPaginatedBdItems(client, "/v0/beads/issues", `limit=${BD_PAGE_LIMIT}`, options),
    fetchPaginatedBdItems(client, "/v0/beads/issues", `status=closed&limit=${BD_PAGE_LIMIT}&brief=true`, options),
  ]);
  const openCapErr = openRes.status === "rejected" && isCapabilityRejectError(openRes.reason);
  const closedCapErr = closedRes.status === "rejected" && isCapabilityRejectError(closedRes.reason);
  if (openCapErr || closedCapErr) {
    recordDiagEvent({
      level: "warn",
      event: "bd_tiered_fallback",
      target: "/v0/beads/issues",
      detail: "bd serve rejected tiered query params; falling back to legacy pagination",
    });
    return runLegacy(true);
  }
  if (openRes.status === "rejected") throw openRes.reason;

  const openPage = openRes.value;
  let closedFetched = false;
  let closedFailed = false;
  let closedItems = null;
  let closedTruncated = false;

  if (closedRes.status === "fulfilled") {
    if (hasNonClosedBead(closedRes.value.items)) {
      return buildLegacyResult(bdUrl, closedRes.value, true, options);
    }
    closedFetched = true;
    closedItems = closedRes.value.items;
    closedTruncated = closedRes.value.truncated;
  } else if (sameUrl && cache.hasClosedSnapshot && !force && !includeClosed) {
    closedFailed = true;
    recordDiagEvent({
      level: "warn",
      event: "bd_closed_refresh_failed",
      target: "/v0/beads/issues",
      detail: String(closedRes.reason?.message || closedRes.reason || "closed beads refresh failed"),
    });
  } else {
    throw closedRes.reason;
  }

  let extraClosed = [];
  let extraReopened = [];
  let extraDeleted = [];
  if (closedFetched && !openPage.truncated && !closedTruncated && prevOpenIds.size > 0) {
    const seenNow = new Set();
    for (const b of openPage.items) if (b?.id) seenNow.add(b.id);
    for (const b of closedItems) if (b?.id) seenNow.add(b.id);
    const skewed = [];
    for (const id of prevOpenIds) {
      if (!seenNow.has(id) && !confirmedIdsClosedOrDeleted.has(id)) skewed.push(id);
    }
    if (skewed.length > 0 && skewed.length <= DISAPPEARED_DETAIL_THRESHOLD) {
      const res = await resolveDisappearedBeads(client, skewed, options);
      extraClosed = res.closedItems;
      extraReopened = res.reopenedItems;
      extraDeleted = res.deletedIds;
    }
  }

  return {
    mode: "tiered",
    bdUrl,
    openItems: [...openPage.items, ...extraReopened],
    openTruncated: openPage.truncated,
    closedItems,
    closedFetched,
    closedFailed,
    closedTruncated,
    resolvedClosed: extraClosed,
    resolvedDeletes: extraDeleted,
    aborted: openPage.aborted,
    legacyFallback: false,
    fetchedAt: nowMonoMs(options?.nowMonoMs),
  };
}

export async function fetchTieredBeads(client, { force = false, includeClosed = false, options = {} } = {}) {
  const cache = ensureBeadCache(client);
  const now = nowMonoMs(options?.nowMonoMs);
  const bdUrl = client.bdUrl("");
  const sameUrl = bdUrl === cache.bdUrl;
  const prevOpenIds = sameUrl ? new Set(cache.openIds) : new Set();
  const prevClosedIds = sameUrl ? new Set(cache.closedById.keys()) : new Set();
  const confirmedIdsClosedOrDeleted = new Set();
  if (sameUrl) {
    for (const [id, entry] of cache.confirmedWrites.entries()) {
      if (entry.deleted || entry.status === "closed") confirmedIdsClosedOrDeleted.add(id);
    }
  }

  const runLegacy = async (legacyFallback) => {
    const res = await fetchPaginatedBdItems(client, "/v0/beads/issues", `all=true&limit=${BD_LEGACY_PAGE_LIMIT}`, options);
    return buildLegacyResult(bdUrl, res, legacyFallback, options);
  };

  if (sameUrl && !force && now < cache.issuesLegacyUntil) {
    return runLegacy(false);
  }

  const closedAge = now - cache.closedLoadedAt;
  const closedStale = !sameUrl || !cache.hasClosedSnapshot || closedAge < 0 || closedAge >= CLOSED_BEADS_TTL_MS;
  const wantClosed = Boolean(force || includeClosed || (sameUrl && cache.wantClosed) || closedStale);

  if (wantClosed) {
    return fetchOpenAndClosedParallel(client, {
      bdUrl,
      sameUrl,
      cache,
      force,
      includeClosed,
      prevOpenIds,
      confirmedIdsClosedOrDeleted,
      options,
      runLegacy,
    });
  }

  let openPage;
  try {
    openPage = await fetchPaginatedBdItems(client, "/v0/beads/issues", `limit=${BD_PAGE_LIMIT}`, options);
  } catch (err) {
    if (!isCapabilityRejectError(err)) throw err;
    recordDiagEvent({
      level: "warn",
      event: "bd_tiered_fallback",
      target: "/v0/beads/issues",
      detail: "bd serve rejected open-only query params; falling back to legacy pagination",
    });
    return runLegacy(true);
  }

  const newOpenIds = new Set();
  for (const b of openPage.items) if (b?.id) newOpenIds.add(b.id);

  let closedFetched = false;
  let closedItems = null;
  let closedTruncated = false;
  let resolvedClosed = [];
  let resolvedReopened = [];
  let resolvedDeletes = [];

  if (!openPage.truncated && prevOpenIds.size > 0) {
    const disappeared = [];
    for (const id of prevOpenIds) {
      if (!newOpenIds.has(id) && !prevClosedIds.has(id) && !confirmedIdsClosedOrDeleted.has(id)) {
        disappeared.push(id);
      }
    }
    if (disappeared.length > 0) {
      const resolved = await resolveDisappearedBeads(client, disappeared, options);
      if (resolved.mode === "full" && resolved.fullClosed) {
        if (hasNonClosedBead(resolved.fullClosed.items)) {
          return buildLegacyResult(bdUrl, resolved.fullClosed, true, options);
        }
        closedFetched = true;
        closedItems = resolved.fullClosed.items;
        closedTruncated = resolved.fullClosed.truncated;
      } else if (resolved.mode === "detail") {
        resolvedClosed = resolved.closedItems;
        resolvedReopened = resolved.reopenedItems;
        resolvedDeletes = resolved.deletedIds;
      }
    }
  }

  return {
    mode: "tiered",
    bdUrl,
    openItems: [...openPage.items, ...resolvedReopened],
    openTruncated: openPage.truncated,
    closedItems,
    closedFetched,
    closedFailed: false,
    closedTruncated,
    resolvedClosed,
    resolvedDeletes,
    aborted: openPage.aborted,
    legacyFallback: false,
    fetchedAt: nowMonoMs(options?.nowMonoMs),
  };
}

export function requestClosedBeadsRefresh(client, { bumpVersionFn = null, cx = null, opts = {} } = {}) {
  if (checking() || !client || typeof client.refreshAll !== "function") return null;
  if (!client.state?.hasSynced) return null;
  const cache = ensureBeadCache(client);
  if (!cache.hasClosedSnapshot) return null;
  const age = nowMonoMs(opts?.nowMonoMs) - cache.closedLoadedAt;
  if (age >= 0 && age <= SHOW_ARCHIVED_STALE_MS) {
    return null;
  }
  cache.wantClosed = true;
  const trigger = () => {
    if (!cache.wantClosed) return null;
    const run = (asyncCx) => {
      const sleep = asyncCx && typeof asyncCx.sleep === "function" ? (ms) => asyncCx.sleep(ms) : opts?.sleep;
      return client.refreshAll(false, {
        ...opts,
        ...(typeof sleep === "function" ? { sleep } : {}),
        includeClosed: true,
      }).then((res) => {
        if (res?.changed && typeof bumpVersionFn === "function") bumpVersionFn();
        return res;
      }).catch(() => null);
    };
    if (cx && typeof cx.spawn === "function") {
      return cx.spawn((asyncCx) => run(asyncCx));
    }
    return run(null);
  };
  if (client.inFlight) {
    if (cache._wantClosedFollowup) return cache._wantClosedFollowup;
    const p = client.inFlight.catch(() => null).then(() => {
      cache._wantClosedFollowup = null;
      return trigger();
    });
    cache._wantClosedFollowup = p;
    return p;
  }
  return trigger();
}

export function computeClientDigest(client) {
  const s = client.state;
  const base = {
    hubOnline: s.hubOnline,
    bdOnline: s.bdOnline,
    offlineReason: s.offlineReason,
    localMutationSeq: client.localMutationSeq || 0,
    hubApiVersion: s.hubApiVersion,
    hubVersion: s.hubVersion || "",
    hubGitSha: s.hubGitSha || "",
    hubFeatures: s.hubFeatures,
    localModMeta: s.localModMeta ? [s.localModMeta.version || "", s.localModMeta.git_sha || ""] : null,
    updatesKey: s.updates ? [s.updates.checked_at || "", s.updates.releases?.[0]?.tag_name || "", s.updates.main?.sha || "", s.updates.last_error || ""] : null,
    beads: computeBeadDigestEntries(s.beads),
    ready: Array.from(s.readyIds).sort(),
    memories: (s.memories || []).map((m) => [
      m?.key || m?.id || m?.name || "",
      m?.updated_at || "",
      m?.content ?? m?.value ?? m?.body ?? m?.text ?? "",
    ]),
    bdTokenLoaded: s.bdTokenLoaded,
    hubTokenLoaded: s.hubTokenLoaded,
    summaryApiKeyStatus: s.summaryApiKeyStatus,
    identityStatus: s.identityStatus,
    identityError: s.identityError,
    identityOwnMachine: s.identityContext?.ownMachine || "",
    identityAliases: s.identityContext
      ? Object.entries(s.identityContext.aliasToMachine || {}).sort()
      : [],
    config: s.config,
    bdContext: s.bdContext,
  };
  if (client.hubEtag) {
    base.hubEtag = client.hubEtag;
    return JSON.stringify(base);
  }
  return JSON.stringify({
    ...base,
    hubEtag: null,
    hubSettings: s.hubSettings,
    assignments: (s.assignments || []).map((a) => [
      a.bead_id || "",
      a.owner || "",
      a.column || "",
      a.state || "",
      a.run_id || "",
      a.terminal || "",
      a.lease_status || "",
      a.escalation_stage || "",
    ]),
    messageStatuses: s.messages.map((m) => [m.id, m.status || "delivered"]),
    mergeQueue: (s.mergeQueue || []).map((q) => [q.id, q.status || "", q.phase || "", q.updated_at || ""]),
    attentionItems: (s.attentionItems || []).map((a) => [a.id || "", a.queued_count || 0]),
    runEventsHead: [(s.runEvents || []).length, s.runEvents?.[0]?.id || 0],
    agentFolders: (s.agentProfiles || []).map((p) => [p.slug, p.folder || ""]),
  });
}

export function recordConfirmedBeadWrite(client, bead, opts = {}) {
  if (!client || !bead?.id) return;
  const cache = ensureBeadCache(client);
  const now = nowMonoMs(opts?.nowMonoMs);
  const id = String(bead.id);
  if (bead.status === "closed") {
    cache.openIds.delete(id);
    cache.closedById.set(id, bead);
  } else {
    cache.closedById.delete(id);
    cache.openIds.add(id);
  }
  cache.openSig = "";
  if (opts?.fromRead === true) return;
  cache.confirmedWrites.set(id, {
    status: String(bead.status || ""),
    updatedAt: String(bead.updated_at || ""),
    bead,
    deleted: false,
    recordedAt: now,
  });
}

export function recordConfirmedBeadDelete(client, beadId, opts = {}) {
  if (!client || !beadId) return;
  const cache = ensureBeadCache(client);
  const id = String(beadId);
  cache.openIds.delete(id);
  cache.closedById.delete(id);
  cache.openSig = "";
  cache.confirmedWrites.set(id, {
    status: "",
    updatedAt: "",
    bead: null,
    deleted: true,
    recordedAt: nowMonoMs(opts?.nowMonoMs),
  });
}

function reconcileConfirmedWrites(cache, openById, closedById, now) {
  let appliedAny = false;
  const removedFromReady = [];
  for (const [id, entry] of Array.from(cache.confirmedWrites.entries())) {
    const age = now - entry.recordedAt;
    if (age < 0 || age >= CONFIRMED_WRITE_TTL_MS) {
      cache.confirmedWrites.delete(id);
      continue;
    }
    if (entry.deleted) {
      if (!openById.has(id) && !closedById.has(id)) {
        cache.confirmedWrites.delete(id);
        continue;
      }
      openById.delete(id);
      closedById.delete(id);
      removedFromReady.push(id);
      appliedAny = true;
      continue;
    }
    const serverBead = openById.get(id) || closedById.get(id) || null;
    const echoed = Boolean(
      serverBead &&
      String(serverBead.status || "") === entry.status &&
      (!entry.updatedAt || String(serverBead.updated_at || "") >= entry.updatedAt),
    );
    if (echoed) {
      cache.confirmedWrites.delete(id);
      continue;
    }
    if (entry.status === "closed") {
      openById.delete(id);
      closedById.set(id, entry.bead);
      removedFromReady.push(id);
    } else {
      closedById.delete(id);
      openById.set(id, entry.bead);
    }
    appliedAny = true;
  }
  return { appliedAny, removedFromReady };
}

export function commitBeadFetchResult(client, result, opts = {}) {
  if (!result || result.aborted) return { committed: false, removedFromReady: [] };
  const currentUrl = client.bdUrl("");
  if (result.bdUrl !== currentUrl) {
    resetBeadCache(ensureBeadCache(client), currentUrl);
    return { committed: false, removedFromReady: [] };
  }
  const cache = ensureBeadCache(client);
  const now = nowMonoMs(opts?.nowMonoMs);
  if (!cache.bdUrl) {
    cache.bdUrl = currentUrl;
  } else if (cache.bdUrl !== currentUrl) {
    resetBeadCache(cache, currentUrl);
  }

  let openItems = [];
  let openTruncated = false;
  let closedFetched = false;
  let closedTruncated = false;
  let closedItems = null;
  let resolvedClosed = [];
  let resolvedDeletes = [];

  if (result.mode === "legacy") {
    for (const b of result.allItems || []) {
      if (!b?.id) continue;
      if (b.status === "closed") {
        if (!closedItems) closedItems = [];
        closedItems.push(b);
      } else {
        openItems.push(b);
      }
    }
    if (!closedItems) closedItems = [];
    closedFetched = true;
    openTruncated = Boolean(result.truncated);
    closedTruncated = Boolean(result.truncated);
    if (result.legacyFallback) {
      cache.issuesLegacyUntil = now + LEGACY_REPROBE_MS;
    }
  } else {
    openItems = Array.isArray(result.openItems) ? result.openItems : [];
    openTruncated = Boolean(result.openTruncated);
    closedFetched = Boolean(result.closedFetched);
    closedTruncated = Boolean(result.closedTruncated);
    closedItems = result.closedItems;
    resolvedClosed = Array.isArray(result.resolvedClosed) ? result.resolvedClosed : [];
    resolvedDeletes = Array.isArray(result.resolvedDeletes) ? result.resolvedDeletes : [];
    cache.issuesLegacyUntil = 0;
  }

  const openById = new Map();
  if (openTruncated && Array.isArray(client.state?.beads)) {
    for (const prev of client.state.beads) {
      if (prev?.id && prev.status !== "closed") openById.set(prev.id, prev);
    }
  }
  for (const b of openItems) {
    if (b?.id) openById.set(b.id, b);
  }

  const nextClosed = closedFetched && !closedTruncated ? new Map() : new Map(cache.closedById);
  let closedChanged = false;
  if (closedFetched) {
    for (const b of closedItems || []) {
      if (b?.id) nextClosed.set(b.id, b);
    }
    cache.closedLoadedAt = now;
    cache.closedTruncated = closedTruncated;
    if (!closedTruncated) cache.hasClosedSnapshot = true;
    cache.wantClosed = false;
    closedChanged = true;
  }
  for (const b of resolvedClosed) {
    if (b?.id) {
      nextClosed.set(b.id, b);
      closedChanged = true;
    }
  }
  for (const id of resolvedDeletes) {
    if (nextClosed.delete(id)) closedChanged = true;
    openById.delete(id);
  }
  for (const id of openById.keys()) {
    if (nextClosed.delete(id)) closedChanged = true;
  }

  const { appliedAny, removedFromReady } = reconcileConfirmedWrites(cache, openById, nextClosed, now);
  for (const id of resolvedDeletes) removedFromReady.push(id);
  for (const b of resolvedClosed) if (b?.id) removedFromReady.push(b.id);

  const finalOpen = Array.from(openById.values());
  const nextOpenSig = computeOpenSignature(finalOpen);
  const canReuseBeadsArray = Boolean(
    Array.isArray(client.state?.beads) &&
    client.state.beads.length === finalOpen.length + nextClosed.size &&
    !closedChanged &&
    !appliedAny &&
    resolvedDeletes.length === 0 &&
    cache.openSig !== "" &&
    cache.openSig === nextOpenSig,
  );

  cache.openIds = new Set(openById.keys());
  cache.openSig = nextOpenSig;
  cache.closedById = nextClosed;

  if (!canReuseBeadsArray) {
    client.state.beads = [...finalOpen, ...nextClosed.values()];
  }
  return { committed: true, removedFromReady };
}

export function applyBeadRefreshResult(client, beadsRes, readyRes, bdErrors) {
  let removedFromReady = [];
  if (beadsRes.status === "fulfilled") {
    const val = beadsRes.value;
    if (Array.isArray(val)) {
      client.state.beads = val;
    } else {
      const committed = commitBeadFetchResult(client, val);
      removedFromReady = committed.removedFromReady;
    }
  } else {
    bdErrors.push(beadsRes.reason?.message || "beads fetch failed");
  }

  if (readyRes.status === "fulfilled") {
    const readyItems = Array.isArray(readyRes.value) ? readyRes.value : [];
    const nextReady = new Set();
    for (const item of readyItems) {
      if (item?.id) nextReady.add(item.id);
    }
    for (const id of removedFromReady) nextReady.delete(id);
    const prevReady = client.state.readyIds;
    let sameReady = prevReady instanceof Set && prevReady.size === nextReady.size;
    if (sameReady) {
      for (const id of nextReady) {
        if (!prevReady.has(id)) {
          sameReady = false;
          break;
        }
      }
    }
    if (!sameReady) {
      client.state.readyIds = nextReady;
    }
  } else {
    bdErrors.push(readyRes.reason?.message || "ready fetch failed");
  }
}
