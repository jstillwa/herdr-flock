// Fleet Overview state initialization, summary refresh coordinator, and item merging/filtering.

import { InputState } from "gpui-base";
import { checking, shared } from "herdr";
import { SENTINELS, SHARED_KEYS } from "../../constants.js";
import { bindField, bumpDataVersion } from "../ui.js";
import { createDropdownSearchState } from "../dropdown.js";
import {
  collectAgentCards,
  computeAgentBudget,
  extractLayoutMeta,
  sortAgentCards,
  statusMeta,
  normalizeStatus,
  isShepherdTerminal,
  getIdentityContext,
  isCanonicalTerminal,
  machineDisplayLabel,
  normalizeTerminalAddress,
} from "../helpers.js";

function localAddressAliases(addr, identityCtx = null) {
  const clean = String(addr || "").trim();
  if (!clean) return [];
  if (identityCtx) {
    const norm = normalizeTerminalAddress(clean, identityCtx);
    if (norm.ok && norm.canonical) {
      const out = new Set([clean, norm.canonical]);
      if (norm.isLocal) {
        out.add(norm.terminalId);
        out.add(`local/${norm.terminalId}`);
      } else if (norm.uiAddress) {
        out.add(norm.uiAddress);
      }
      return Array.from(out);
    }
    return [clean];
  }
  if (!clean.includes("/")) return [clean, `local/${clean}`];
  if (clean.startsWith("local/")) {
    const bare = clean.slice(6);
    return bare ? [clean, bare] : [clean];
  }
  return [clean];
}

const SHARED_STORE_KEYS = [
  "itemsByAddr",
  "rawItems",
  "meta",
  "loading",
  "loadedOnce",
  "loadingStage",
  "loadingStartedAt",
  "loadingAgentCount",
  "error",
  "lastRefreshMs",
  "reqSeq",
  "busyByAddr",
  "clearBusyByAddr",
  "clearReqSeqByAddr",
  "clearSeq",
  "clearEpochByAddr",
  "errorByAddr",
  "reqSeqByAddr",
];

export function createOverviewSummariesStore() {
  return {
    itemsByAddr: {},
    rawItems: [],
    meta: {
      llm_configured: false,
      llm_model: "",
      error: "",
      llm_error: "",
      background_journal: true,
      throttled: false,
      hasMeta: false,
    },
    loading: false,
    loadedOnce: false,
    loadingStage: "",
    loadingStartedAt: 0,
    loadingAgentCount: 0,
    error: "",
    lastRefreshMs: 0,
    reqSeq: 0,
    busyByAddr: {},
    clearBusyByAddr: {},
    clearReqSeqByAddr: {},
    clearSeq: 0,
    clearEpochByAddr: {},
    errorByAddr: {},
    reqSeqByAddr: {},
  };
}

export function ensureOverviewStore(viewOrClient) {
  const client = viewOrClient?.client || (viewOrClient && "state" in viewOrClient ? viewOrClient : null);
  if (client) {
    if (!client._overviewSummaries) {
      client._overviewSummaries = createOverviewSummariesStore();
    }
    return client._overviewSummaries;
  }
  if (viewOrClient && typeof viewOrClient === "object") {
    if (!viewOrClient._overviewSummaries) {
      viewOrClient._overviewSummaries = createOverviewSummariesStore();
    }
    return viewOrClient._overviewSummaries;
  }
  return createOverviewSummariesStore();
}

export const DEFAULT_OVERVIEW_LIMIT = 30;

export function initOverviewState(view) {
  const fallbackStore = createOverviewSummariesStore();
  const getStore = () => (view?.client ? ensureOverviewStore(view.client) : fallbackStore);
  getStore();
  const ov = {
    viewMode: "cards",
    filter: SENTINELS.FILTER_ALL,
    machineFilter: SENTINELS.FILTER_ALL,
    displayLimit: DEFAULT_OVERVIEW_LIMIT,
    machineMenuOpen: false,
    projectMenuOpen: false,
    searchText: "",
    searchFocused: false,
    searchInput: null,
    confirmStopAddr: "",
    stopBusyAddrs: new Set(),
  };
  for (const key of SHARED_STORE_KEYS) {
    Object.defineProperty(ov, key, {
      enumerable: true,
      configurable: true,
      get: () => getStore()[key],
      set: (val) => {
        getStore()[key] = val;
      },
    });
  }
  ov.searchInput = bindField(
    ov,
    "searchText",
    InputState.new({ placeholder: "Search agents, tasks, paths..." }),
    {
      focusKey: "searchFocused",
      onChange: () => {
        ov.displayLimit = DEFAULT_OVERVIEW_LIMIT;
      },
    },
  );
  ov.machineSearch = createDropdownSearchState({ placeholder: "Search machines..." });
  ov.projectSearch = createDropdownSearchState({ placeholder: "Search projects..." });
  return ov;
}

function collectAliasesForTarget(ctxOrAddr, idCtx = null) {
  if (!ctxOrAddr) return [];
  const out = new Set();
  if (typeof ctxOrAddr === "object") {
    for (const candidate of [ctxOrAddr.address, ctxOrAddr.canonicalAddress]) {
      for (const alias of localAddressAliases(candidate, idCtx)) out.add(alias);
    }
  } else {
    for (const alias of localAddressAliases(ctxOrAddr, idCtx)) out.add(alias);
  }
  return Array.from(out);
}

export function lookupOverviewSummary(view, ctxOrAddr, state = null) {
  if (!ctxOrAddr) return null;
  const store = view?.client?._overviewSummaries || view?.overview || null;
  if (!store) return null;
  const idCtx = getIdentityContext(state || view?.client?.state);
  const aliases = collectAliasesForTarget(ctxOrAddr, idCtx);
  if (aliases.length === 0) return null;
  const byAddr = store.itemsByAddr || {};
  for (const alias of aliases) {
    if (byAddr[alias]) return byAddr[alias];
  }
  const aliasSet = new Set(aliases);
  for (const rawIt of store.rawItems || []) {
    const itAliases = localAddressAliases(rawIt?.address, idCtx);
    if (itAliases.some((a) => aliasSet.has(a))) return rawIt;
  }
  return null;
}

export function getAgentSummaryState(view, ctxOrAddr, state = null) {
  const store = view?.client?._overviewSummaries || view?.overview || null;
  const summary = lookupOverviewSummary(view, ctxOrAddr, state);
  const idCtx = getIdentityContext(state || view?.client?.state);
  const aliases = collectAliasesForTarget(ctxOrAddr, idCtx);
  const busyByAddr = store?.busyByAddr || {};
  const clearBusyByAddr = store?.clearBusyByAddr || {};
  const errorByAddr = store?.errorByAddr || {};
  let busyEntry = null;
  for (const a of aliases) {
    if (busyByAddr[a]) {
      busyEntry = busyByAddr[a];
      break;
    }
  }
  let clearBusy = false;
  for (const a of aliases) {
    if (clearBusyByAddr[a]) {
      clearBusy = true;
      break;
    }
  }
  let error = "";
  for (const a of aliases) {
    if (errorByAddr[a]) {
      error = String(errorByAddr[a]);
      break;
    }
  }
  return {
    summary,
    busy: Boolean(busyEntry),
    busyForce: Boolean(busyEntry && typeof busyEntry === "object" && busyEntry.force),
    clearBusy,
    error,
    loading: Boolean(store?.loading),
    loadedOnce: Boolean(store?.loadedOnce),
    meta: store?.meta || {
      llm_configured: false,
      llm_model: "",
      error: "",
      llm_error: "",
      background_journal: true,
      throttled: false,
      hasMeta: false,
    },
  };
}

function sanitizeItemsForClearEpoch(store, items, idCtx = null, startClearEpoch = null) {
  if (startClearEpoch === null) return items;
  const epochMap = store?.clearEpochByAddr || {};
  const clearBusyMap = store?.clearBusyByAddr || {};
  return items.map((rawIt) => {
    if (!rawIt) return rawIt;
    const aliases = localAddressAliases(rawIt.address, idCtx);
    const wasCleared = aliases.some(
      (a) => Boolean(clearBusyMap[a]) || (Number(epochMap[a]) || 0) > startClearEpoch,
    );
    return wasCleared ? { ...rawIt, journal: [], journal_updated_at: null } : rawIt;
  });
}

function applySummaryPayload(ov, data, idCtx = null, { startClearSeq = null } = {}) {
  const rawItems = Array.isArray(data?.items) ? data.items : [];
  const items = sanitizeItemsForClearEpoch(ov, rawItems, idCtx, startClearSeq);
  const byAddr = {};
  for (const it of items) {
    for (const alias of localAddressAliases(it?.address, idCtx)) {
      byAddr[alias] = it;
    }
  }
  ov.rawItems = items;
  ov.itemsByAddr = byAddr;
  ov.meta = {
    llm_configured: Boolean(data?.llm_configured),
    llm_model: String(data?.llm_model || ""),
    error: String(data?.error || ""),
    llm_error: String(data?.llm_error || ""),
    background_journal: data?.background_journal !== undefined
      ? Boolean(data.background_journal)
      : (ov.meta?.background_journal ?? true),
    throttled: Boolean(data?.throttled),
    hasMeta: true,
  };
  ov.loadedOnce = true;
}

function mergeAgentSummaryPayload(store, targetAliases, data, idCtx = null, { startClearEpoch = null } = {}) {
  const rawItems = Array.isArray(data?.items) ? data.items : [];
  const items = sanitizeItemsForClearEpoch(store, rawItems, idCtx, startClearEpoch);
  const nextRaw = [...(store.rawItems || [])];
  const nextByAddr = { ...(store.itemsByAddr || {}) };
  const targetSet = new Set(targetAliases);
  for (const it of items) {
    for (const a of localAddressAliases(it?.address, idCtx)) targetSet.add(a);
  }
  for (const a of targetSet) delete nextByAddr[a];

  if (items.length > 0) {
    for (const it of items) {
      const itAliases = localAddressAliases(it?.address, idCtx);
      for (const a of itAliases) nextByAddr[a] = it;
      if (items.length === 1) {
        for (const a of targetAliases) nextByAddr[a] = it;
      }
      const itAliasSet = new Set(itAliases);
      const existingIdx = nextRaw.findIndex((existing) =>
        localAddressAliases(existing?.address, idCtx).some((a) => itAliasSet.has(a) || (items.length === 1 && targetSet.has(a))),
      );
      if (existingIdx >= 0) nextRaw[existingIdx] = it;
      else nextRaw.push(it);
    }
  } else if (!data?.error) {
    for (let i = nextRaw.length - 1; i >= 0; i -= 1) {
      if (localAddressAliases(nextRaw[i]?.address, idCtx).some((a) => targetSet.has(a))) {
        nextRaw.splice(i, 1);
      }
    }
  }

  store.rawItems = nextRaw;
  store.itemsByAddr = nextByAddr;
  if (data && typeof data === "object") {
    store.meta = {
      ...(store.meta || {}),
      llm_configured: Boolean(data.llm_configured),
      llm_model: String(data.llm_model || ""),
      background_journal: data.background_journal !== undefined
        ? Boolean(data.background_journal)
        : (store.meta?.background_journal ?? true),
      throttled: Boolean(data.throttled),
      hasMeta: true,
    };
  }
}

export function refreshAgentSummary(view, cx, addressOrCtx, { force = false } = {}) {
  if (checking() || !cx || typeof cx.spawn !== "function" || !view?.client) return;
  const cleanAddr = typeof addressOrCtx === "object"
    ? String(addressOrCtx?.address || addressOrCtx?.canonicalAddress || "").trim()
    : String(addressOrCtx || "").trim();
  if (!cleanAddr) return;

  const store = ensureOverviewStore(view.client);
  const idCtx = getIdentityContext(view.client.state);
  const aliases = collectAliasesForTarget(addressOrCtx, idCtx);
  const primaryKey = aliases[0] || cleanAddr;

  if (!store.busyByAddr) store.busyByAddr = {};
  if (!store.errorByAddr) store.errorByAddr = {};
  if (!store.reqSeqByAddr) store.reqSeqByAddr = {};

  if (aliases.some((a) => Boolean(store.busyByAddr[a])) && !force) return;

  const nextSeq = (Number(store.reqSeqByAddr[primaryKey]) || 0) + 1;
  const startClearEpoch = aliases.reduce(
    (mx, a) => Math.max(mx, Number(store.clearEpochByAddr?.[a]) || 0),
    0,
  );
  const busyToken = { seq: nextSeq, force: Boolean(force) };
  for (const a of aliases) {
    store.reqSeqByAddr[a] = nextSeq;
    store.busyByAddr[a] = busyToken;
    delete store.errorByAddr[a];
  }
  bumpDataVersion();
  if (typeof cx?.notify === "function") cx.notify();

  cx.spawn(async (asyncCx) => {
    try {
      const res = await view.client.getFleetSummaries({
        terminal: cleanAddr,
        force: Boolean(force),
      });
      if ((Number(store.reqSeqByAddr[primaryKey]) || 0) !== nextSeq) return;
      if (res?.ok && res.data) {
        const curIdCtx = getIdentityContext(view.client.state) || idCtx;
        mergeAgentSummaryPayload(store, aliases, res.data, curIdCtx, { startClearEpoch });
        const topErr = String(res.data.error || "").trim();
        const firstItemErr = String(res.data.items?.[0]?.error || res.data.items?.[0]?.llm_error || "").trim();
        if (topErr && !firstItemErr) {
          for (const a of aliases) store.errorByAddr[a] = topErr;
        }
      } else if (res && !res.ok) {
        const errMsg = res.error || "Failed to refresh agent summary";
        for (const a of aliases) store.errorByAddr[a] = errMsg;
      }
    } catch (e) {
      if ((Number(store.reqSeqByAddr[primaryKey]) || 0) === nextSeq) {
        const errMsg = String(e?.detail || e?.message || e);
        for (const a of aliases) store.errorByAddr[a] = errMsg;
      }
    } finally {
      let clearedBusy = false;
      for (const a of aliases) {
        if (store.busyByAddr?.[a]?.seq === nextSeq) {
          delete store.busyByAddr[a];
          clearedBusy = true;
        }
      }
      if (clearedBusy || (Number(store.reqSeqByAddr[primaryKey]) || 0) === nextSeq) {
        bumpDataVersion();
        asyncCx.notify();
      }
    }
  });
}

const journalSnap = (it) => ({
  journal: Array.isArray(it?.journal) ? [...it.journal] : [],
  journal_updated_at: it?.journal_updated_at ?? null,
});

function patchStoredJournals(store, aliases, idCtx, patchFn) {
  const aliasSet = new Set(aliases);
  const nextByAddr = { ...(store.itemsByAddr || {}) };
  for (const a of aliases) {
    if (nextByAddr[a]) nextByAddr[a] = patchFn(nextByAddr[a], a);
  }
  store.itemsByAddr = nextByAddr;
  store.rawItems = (store.rawItems || []).map((it) => {
    const itAliases = localAddressAliases(it?.address, idCtx);
    const matchAlias = itAliases.find((a) => aliasSet.has(a));
    return matchAlias ? patchFn(it, matchAlias, itAliases) : it;
  });
}

export function clearAgentJournal(view, cx, addressOrCtx) {
  if (checking() || !cx || typeof cx.spawn !== "function" || !view?.client) return;
  const cleanAddr = typeof addressOrCtx === "object"
    ? String(addressOrCtx?.address || addressOrCtx?.canonicalAddress || "").trim()
    : String(addressOrCtx || "").trim();
  if (!cleanAddr) return;

  const store = ensureOverviewStore(view.client);
  const idCtx = getIdentityContext(view.client.state);
  const aliases = collectAliasesForTarget(addressOrCtx, idCtx);
  const primaryKey = aliases[0] || cleanAddr;

  if (!store.clearBusyByAddr) store.clearBusyByAddr = {};
  if (!store.clearReqSeqByAddr) store.clearReqSeqByAddr = {};
  if (!store.clearEpochByAddr) store.clearEpochByAddr = {};
  if (!store.errorByAddr) store.errorByAddr = {};
  if (aliases.some((a) => Boolean(store.clearBusyByAddr[a]))) return;

  const clearOpSeq = (Number(store.clearReqSeqByAddr[primaryKey]) || 0) + 1;
  const startClearEpoch = (Number(store.clearSeq) || 0) + 1;
  store.clearSeq = startClearEpoch;

  const prevByAlias = new Map();
  for (const a of aliases) {
    if (store.itemsByAddr?.[a]) prevByAlias.set(a, journalSnap(store.itemsByAddr[a]));
    store.clearReqSeqByAddr[a] = clearOpSeq;
    store.clearBusyByAddr[a] = clearOpSeq;
    store.clearEpochByAddr[a] = startClearEpoch;
    delete store.errorByAddr[a];
  }
  const prevRaw = new Map();
  const aliasSet = new Set(aliases);
  for (const it of store.rawItems || []) {
    const itAliases = localAddressAliases(it?.address, idCtx);
    if (itAliases.some((a) => aliasSet.has(a))) {
      const snap = journalSnap(it);
      for (const a of itAliases) prevRaw.set(a, snap);
    }
  }
  const rollbackIfCurrent = (ctxId) => {
    if ((Number(store.clearEpochByAddr[primaryKey]) || 0) !== startClearEpoch) return;
    patchStoredJournals(store, aliases, ctxId, (it, a, itAliases) => {
      const snap = prevByAlias.get(a) || (itAliases || []).map((k) => prevRaw.get(k)).find(Boolean);
      return snap ? { ...it, ...snap } : it;
    });
  };

  // Optimistically clear immediately on start; refreshAgentSummary cannot drop this epoch
  patchStoredJournals(store, aliases, idCtx, (it) => ({ ...it, journal: [], journal_updated_at: null }));
  bumpDataVersion();
  if (typeof cx?.notify === "function") cx.notify();

  cx.spawn(async (asyncCx) => {
    try {
      const res = await view.client.getFleetSummaries({ terminal: cleanAddr, clearJournal: true });
      if ((Number(store.clearReqSeqByAddr[primaryKey]) || 0) !== clearOpSeq) return;
      const curIdCtx = getIdentityContext(view.client.state) || idCtx;
      if (res?.ok && res.data) {
        const topErr = String(res.data.error || "").trim();
        if (topErr) {
          for (const a of aliases) store.errorByAddr[a] = topErr;
          rollbackIfCurrent(curIdCtx);
          return;
        }
        const items = Array.isArray(res.data.items) ? res.data.items : [];
        const doneEpoch = (Number(store.clearSeq) || 0) + 1;
        store.clearSeq = doneEpoch;
        for (const a of aliases) store.clearEpochByAddr[a] = doneEpoch;
        for (const it of items) {
          for (const a of localAddressAliases(it?.address, curIdCtx)) store.clearEpochByAddr[a] = doneEpoch;
        }
        if (items.length > 0) {
          const itemErr = String(items[0]?.error || items[0]?.llm_error || "").trim();
          if (itemErr) for (const a of aliases) store.errorByAddr[a] = itemErr;
          mergeAgentSummaryPayload(store, aliases, res.data, curIdCtx);
        } else {
          patchStoredJournals(store, aliases, curIdCtx, (it) => ({ ...it, journal: [], journal_updated_at: null }));
        }
      } else {
        const errMsg = res?.error || "Failed to clear session journal";
        for (const a of aliases) store.errorByAddr[a] = errMsg;
        rollbackIfCurrent(curIdCtx);
      }
    } catch (e) {
      if ((Number(store.clearReqSeqByAddr[primaryKey]) || 0) === clearOpSeq) {
        const errMsg = String(e?.detail || e?.message || e);
        for (const a of aliases) store.errorByAddr[a] = errMsg;
        rollbackIfCurrent(idCtx);
      }
    } finally {
      let clearedBusy = false;
      for (const a of aliases) {
        if (store.clearBusyByAddr?.[a] === clearOpSeq) {
          delete store.clearBusyByAddr[a];
          clearedBusy = true;
        }
      }
      if (clearedBusy || (Number(store.clearReqSeqByAddr[primaryKey]) || 0) === clearOpSeq) {
        bumpDataVersion();
        asyncCx.notify();
      }
    }
  });
}

export function removeOverviewItem(ov, address) {
  if (!ov) return;
  const targetAliases = new Set(localAddressAliases(address));
  ov.rawItems = (ov.rawItems || []).filter((it) => {
    const aliases = localAddressAliases(it?.address);
    return !aliases.some((a) => targetAliases.has(a));
  });
  if (ov.itemsByAddr && typeof ov.itemsByAddr === "object") {
    for (const alias of targetAliases) delete ov.itemsByAddr[alias];
  }
}

export function refreshOverviewSummaries(view, cx, opts = {}) {
  if (checking() || !cx || typeof cx.spawn !== "function") return;
  const ov = view?.overview || (view?.client ? ensureOverviewStore(view.client) : null);
  if (!ov) return;
  if (ov.loading && !opts.force) return;

  const reqSeq = ++ov.reqSeq;
  const startClearSeq = Number(ov.clearSeq) || 0;
  const isBackground = Boolean(opts.background);
  const doCachedFirst = Boolean(opts.initial && !ov.loadedOnce && !opts.force);
  if ("confirmStopAddr" in ov) ov.confirmStopAddr = "";
  ov.loading = true;
  ov.error = "";
  ov.loadingStage = opts.force ? "force" : (doCachedFirst ? "cached" : "live");
  ov.loadingStartedAt = Date.now();
  ov.loadingAgentCount = Math.max(
    Number(opts.agentCount) || 0,
    Array.isArray(ov.rawItems) ? ov.rawItems.length : 0,
  );
  if (!opts.fromRender && !isBackground && typeof cx?.notify === "function") cx.notify();

  cx.spawn(async (asyncCx) => {
    let ticker = null;
    const shouldTick = !isBackground || shared(SHARED_KEYS.VIEW) === "overview";
    if (shouldTick && !checking() && asyncCx?.timer && typeof asyncCx.timer.every === "function") {
      ticker = asyncCx.timer.every(1000, (timerCx) => {
        if (checking() || ov.reqSeq !== reqSeq || !ov.loading) {
          ticker?.cancel?.();
          return;
        }
        bumpDataVersion();
        timerCx?.notify?.();
      });
    }
    try {
      if (doCachedFirst) {
        const cachedRes = await view.client.getFleetSummaries({ cached: true });
        if (ov.reqSeq !== reqSeq) return;
        if (cachedRes?.ok && cachedRes.data) {
          applySummaryPayload(ov, cachedRes.data, getIdentityContext(view.client?.state), { startClearSeq });
          ov.loadingAgentCount = Math.max(
            ov.loadingAgentCount || 0,
            Array.isArray(cachedRes.data?.items) ? cachedRes.data.items.length : 0,
          );
        }
        ov.loadingStage = "live";
        asyncCx.notify();
      }

      const liveRes = await view.client.getFleetSummaries({
        force: Boolean(opts.force),
        ...(isBackground ? { background: true } : {}),
      });
      if (ov.reqSeq !== reqSeq) return;
      if (liveRes?.ok && liveRes.data) {
        applySummaryPayload(ov, liveRes.data, getIdentityContext(view.client?.state), { startClearSeq });
        ov.error = "";
      } else if (liveRes && !liveRes.ok) {
        ov.error = liveRes.error || "Failed to load fleet summaries";
      }
    } catch (e) {
      if (ov.reqSeq === reqSeq) {
        ov.error = String(e?.detail || e?.message || e);
      }
    } finally {
      ticker?.cancel?.();
      if (ov.reqSeq === reqSeq) {
        ov.loading = false;
        ov.loadedOnce = true;
        ov.loadingStage = "";
        ov.loadingStartedAt = 0;
        ov.lastRefreshMs = Date.now();
        bumpDataVersion();
        asyncCx.notify();
      }
    }
  });
}

export function maybeAutoRefreshOverview(view, cx, opts = {}) {
  if (checking()) return;
  const ov = view?.overview || (view?.client ? ensureOverviewStore(view.client) : null);
  if (!ov || ov.loading) return;
  const isBackground = Boolean(opts?.background);
  const cooldownMs = Number(opts?.cooldownMs) > 0
    ? Number(opts.cooldownMs)
    : (isBackground && shared(SHARED_KEYS.VIEW) !== "overview" ? 60000 : 20000);
  if (!ov.loadedOnce) {
    refreshOverviewSummaries(view, cx, { initial: !isBackground, background: isBackground });
    return;
  }
  if (Date.now() - (ov.lastRefreshMs || 0) >= cooldownMs) {
    refreshOverviewSummaries(view, cx, { force: false, background: isBackground });
  }
}

export function mergeOverviewItems(t, state, ov, liveAgents, allTerminals, focusedInfo, opts = {}) {
  const fi = opts?.fleetIndexes || null;
  const idCtx = fi ? fi.idCtx : getIdentityContext(state);
  const cards = Array.isArray(opts?.cards)
    ? opts.cards
    : (fi?.cards || collectAgentCards(state, liveAgents, allTerminals, focusedInfo));
  const itemsByCanonical = {};
  if (idCtx) {
    for (const rawIt of ov.rawItems || []) {
      const norm = normalizeTerminalAddress(rawIt?.address, idCtx);
      if (norm.ok && norm.canonical) itemsByCanonical[norm.canonical] = rawIt;
    }
  }
  const termsByAddr = {};
  for (const term of allTerminals || []) {
    for (const alias of localAddressAliases(term?.address, idCtx)) {
      if (!termsByAddr[alias]) termsByAddr[alias] = term;
    }
  }
  const merged = [];
  const seen = new Set();

  for (const card of cards) {
    const aliases = localAddressAliases(card.address, idCtx);
    for (const alias of aliases) seen.add(alias);
    if (card.canonicalAddress) seen.add(card.canonicalAddress);
    const sum = (card.canonicalAddress ? itemsByCanonical[card.canonicalAddress] : null) ||
      aliases.map((a) => ov.itemsByAddr[a]).find(Boolean) ||
      null;
    const status = statusMeta(t, card.oscStatus, card.runStatus, card.statusExtra || {});
    merged.push({
      address: card.address,
      canonicalAddress: card.canonicalAddress || "",
      machine: card.machine || "local",
      where: sum?.where || card.machine || "local",
      displayName: card.displayName || sum?.name || card.address,
      role: card.role || "",
      project: card.project || "",
      beadId: card.beadId || "",
      beadTitle: card.bead?.title || "",
      harness: card.harness || sum?.harness || "",
      model: card.model || "",
      thinking: card.thinking || "",
      turn: card.turn ?? 0,
      run: card.run || null,
      startedAt: card.startedAt || "",
      budget: card.budget || computeAgentBudget(card, { state }),
      cwd: card.cwd || sum?.cwd || "",
      pinned: Boolean(card.pinned),
      agentIndex: card.agentIndex ?? null,
      spaceIndex: card.spaceIndex ?? null,
      tabIndex: card.tabIndex ?? null,
      paneIndex: card.paneIndex ?? null,
      spaceKey: card.spaceKey || "",
      tabKey: card.tabKey || "",
      paneKey: card.paneKey || "",
      seq: card.seq ?? 0,
      agentSlug: card.agentSlug || "",
      unresolvedRun: card.unresolvedRun || null,
      isLead: Boolean(card.isLead),
      labels: card.labels || {},
      oscStatus: card.oscStatus || "idle",
      runStatus: card.runStatus || "",
      statusExtra: card.statusExtra || {},
      status,
      summary: sum,
    });
  }

  for (const sum of ov.rawItems || []) {
    const addr = String(sum?.address || "").trim();
    const aliases = localAddressAliases(addr, idCtx);
    if (aliases.length === 0 || aliases.some((a) => seen.has(a))) continue;
    for (const alias of aliases) seen.add(alias);
    const term = aliases.map((a) => termsByAddr[a]).find(Boolean) || null;
    if (isShepherdTerminal(term) || String(sum?.name || "").toLowerCase() === "shepherd") continue;
    if (Array.isArray(allTerminals) && allTerminals.length > 0 && (!term || term.state !== "live")) continue;
    const norm = idCtx ? normalizeTerminalAddress(addr, idCtx) : null;
    const uiAddr = term?.address || (isCanonicalTerminal(addr) && norm?.ok && norm.uiAddress ? norm.uiAddress : addr);
    const machine = norm?.ok
      ? machineDisplayLabel(norm.machine, idCtx)
      : String(sum.machine || (addr.includes("/") ? addr.split("/")[0] : "local"));
    const oscStatus = normalizeStatus(sum.status) || normalizeStatus(term?.status) || "idle";
    const status = statusMeta(t, oscStatus, "", {});
    const layoutMeta = extractLayoutMeta(null, term, sum);
    const turn = term?.turn ?? 0;
    const startedAt = String(term?.started_at || term?.created_at || "").trim();
    const budget = computeAgentBudget({ turn, term, startedAt }, { state });
    merged.push({
      address: uiAddr,
      canonicalAddress: norm?.ok ? norm.canonical : "",
      machine,
      where: String(sum.where || machine || "local"),
      displayName: (term?.labels?.["team.title"] || "").trim() || String(sum.name || term?.name || sum.where || uiAddr),
      role: term?.program?.name || (sum.harness ? String(sum.harness) : "Agent"),
      project: term?.labels?.["team.project"] || "",
      beadId: term?.labels?.["team.bead"] || "",
      beadTitle: "",
      harness: String(sum.harness || term?.program?.key || ""),
      model: "",
      thinking: "",
      turn,
      run: null,
      startedAt,
      budget,
      cwd: String(sum.cwd || term?.cwd || ""),
      agentIndex: null,
      ...layoutMeta,
      seq: 0,
      agentSlug: term?.labels?.["team.agent"] || "",
      unresolvedRun: null,
      isLead: term?.labels?.["team.lead"] === "1",
      labels: term?.labels || {},
      oscStatus,
      runStatus: "",
      statusExtra: {},
      status,
      summary: sum,
    });
  }

  return sortAgentCards(t, merged, opts);
}

export function matchesStatusFilter(item, filterKey) {
  const key = item.status?.key || "idle";
  if (filterKey === "needs_you") return key === "blocked";
  if (filterKey === "working") return key === "working" || key === "subagents";
  if (filterKey === "done") return key === "done";
  if (filterKey === "idle") return key === "idle" || key === "waiting_bead";
  return true;
}

export function matchesSearch(item, query) {
  if (!query) return true;
  const sum = item.summary || {};
  return [
    item.displayName,
    item.address,
    item.where,
    item.cwd,
    item.project,
    item.beadId,
    item.harness,
    sum.task || "",
    sum.done || "",
    sum.now || "",
  ]
    .join(" ")
    .toLowerCase()
    .includes(query);
}
