// Saved views persistence, capture, and cross-panel filter application.

import { shared, setShared, run, checking, notify } from "herdr";
import { SHARED_KEYS, SENTINELS } from "../../constants.js";
import { openRoomView, openShellsView } from "../shells/actions.js";

const VALID_VIEWS = new Set([
  "room",
  "shells",
  "overview",
  "board",
  "inbox",
  "automations",
  "memory",
  "agents",
  "temps",
  "config",
]);

export function normalizeSidebarStatusFilter(raw) {
  const s = String(raw || "").trim().toLowerCase();
  if (s === "attention" || s === "needs_you") return "attention";
  if (s === "working") return "working";
  if (s === "idle") return "idle";
  return SENTINELS.FILTER_ALL;
}

export function normalizeSidebarScopeFilter(raw) {
  const s = String(raw || "").trim().toLowerCase();
  if (s === "managed" || s === "leads" || s === "unmanaged") return s;
  return SENTINELS.FILTER_ALL;
}

export function slugifySavedViewName(name) {
  return String(name || "")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 48);
}

export function normalizeSavedView(raw, idx = 0) {
  if (!raw || typeof raw !== "object") return null;
  const name = String(raw.name || "").trim();
  if (!name) return null;
  const viewId = VALID_VIEWS.has(raw.view) ? raw.view : "board";
  const rawFilters = raw.filters && typeof raw.filters === "object" && !Array.isArray(raw.filters)
    ? raw.filters
    : {};
  const id = String(raw.id || "").trim() || slugifySavedViewName(name) || `view-${idx + 1}`;
  const project = String(raw.project || "").trim() || SENTINELS.FILTER_ALL;
  const machine = String(raw.machine || "").trim() || SENTINELS.FILTER_ALL;

  const filters = {};
  if (typeof rawFilters.attentionFirst === "boolean") filters.attentionFirst = rawFilters.attentionFirst;
  if (typeof rawFilters.groupBySpace === "boolean") filters.groupBySpace = rawFilters.groupBySpace;
  if (typeof rawFilters.focusMode === "boolean") filters.focusMode = rawFilters.focusMode;
  if (typeof rawFilters.queueFilter === "string" && rawFilters.queueFilter.trim()) {
    filters.queueFilter = rawFilters.queueFilter.trim();
  }
  if (typeof rawFilters.boardFilter === "string" && rawFilters.boardFilter.trim()) {
    filters.boardFilter = rawFilters.boardFilter.trim();
  }
  if (rawFilters.boardViewMode === "board" || rawFilters.boardViewMode === "list") {
    filters.boardViewMode = rawFilters.boardViewMode;
  }
  if (typeof rawFilters.overviewFilter === "string" && rawFilters.overviewFilter.trim()) {
    filters.overviewFilter = rawFilters.overviewFilter.trim();
  }
  if (rawFilters.overviewViewMode === "cards" || rawFilters.overviewViewMode === "rows") {
    filters.overviewViewMode = rawFilters.overviewViewMode;
  }
  if (typeof rawFilters.searchText === "string" && rawFilters.searchText.trim()) {
    filters.searchText = rawFilters.searchText.trim();
  }
  const sidebarStatus = normalizeSidebarStatusFilter(rawFilters.sidebarStatus);
  if (sidebarStatus !== SENTINELS.FILTER_ALL) {
    filters.sidebarStatus = sidebarStatus;
  }
  const sidebarScope = normalizeSidebarScopeFilter(rawFilters.sidebarScope);
  if (sidebarScope !== SENTINELS.FILTER_ALL) {
    filters.sidebarScope = sidebarScope;
  }
  if (typeof rawFilters.sidebarSearch === "string" && rawFilters.sidebarSearch.trim()) {
    filters.sidebarSearch = rawFilters.sidebarSearch.trim();
  }

  return {
    id,
    name,
    view: viewId,
    project,
    machine,
    filters,
  };
}

export function getSavedViews() {
  const raw = shared(SHARED_KEYS.SAVED_VIEWS);
  if (!Array.isArray(raw)) return [];
  const out = [];
  const seenIds = new Set();
  for (let i = 0; i < raw.length; i += 1) {
    const norm = normalizeSavedView(raw[i], i);
    if (!norm || seenIds.has(norm.id)) continue;
    seenIds.add(norm.id);
    out.push(norm);
  }
  return out;
}

export function setSavedViews(list) {
  const out = [];
  const seenIds = new Set();
  for (let i = 0; i < (Array.isArray(list) ? list.length : 0); i += 1) {
    const norm = normalizeSavedView(list[i], i);
    if (!norm || seenIds.has(norm.id)) continue;
    seenIds.add(norm.id);
    out.push(norm);
  }
  setShared(SHARED_KEYS.SAVED_VIEWS, out);
  return out;
}

export function upsertSavedView(entry) {
  const norm = normalizeSavedView(entry, 0);
  if (!norm) return { list: getSavedViews(), saved: null };
  const current = getSavedViews();
  const idx = current.findIndex(
    (v) => v.id === norm.id || v.name.toLowerCase() === norm.name.toLowerCase(),
  );
  const next = [...current];
  if (idx >= 0) {
    const merged = { ...norm, id: current[idx].id };
    next[idx] = merged;
    return { list: setSavedViews(next), saved: merged };
  }
  let uniqueId = norm.id;
  const used = new Set(current.map((v) => v.id));
  let suffix = 2;
  while (used.has(uniqueId)) {
    uniqueId = `${norm.id}-${suffix}`;
    suffix += 1;
  }
  const created = { ...norm, id: uniqueId };
  next.push(created);
  return { list: setSavedViews(next), saved: created };
}

export function deleteSavedView(idOrName) {
  const needle = String(idOrName || "").trim().toLowerCase();
  if (!needle) return getSavedViews();
  const current = getSavedViews();
  const removed = current.find(
    (v) => v.id.toLowerCase() === needle || v.name.toLowerCase() === needle,
  );
  const next = current.filter(
    (v) => v.id.toLowerCase() !== needle && v.name.toLowerCase() !== needle,
  );
  if (removed && shared(SHARED_KEYS.ACTIVE_SAVED_VIEW_ID) === removed.id) {
    setShared(SHARED_KEYS.ACTIVE_SAVED_VIEW_ID, "");
  }
  return setSavedViews(next);
}

function readCurrentSidebarSearch(view = null) {
  const raw = view?.role === "sidebar"
    ? view?.agentSearchText
    : shared(SHARED_KEYS.SIDEBAR_SEARCH);
  return String(raw ?? shared(SHARED_KEYS.SIDEBAR_SEARCH) ?? "").trim();
}

export function captureCurrentViewSnapshot(name, view = null) {
  const activeView = String(shared(SHARED_KEYS.VIEW) || "room").trim() || "room";
  const project = String(shared(SHARED_KEYS.PROJECT) || SENTINELS.FILTER_ALL);
  const machine = String(shared(SHARED_KEYS.MACHINE_FILTER) || SENTINELS.FILTER_ALL);
  const filters = {};
  const attFirst = shared(SHARED_KEYS.ATTENTION_FIRST);
  if (typeof attFirst === "boolean") filters.attentionFirst = attFirst;
  const groupBySpace = shared(SHARED_KEYS.SIDEBAR_GROUP_BY_SPACE);
  if (typeof groupBySpace === "boolean") filters.groupBySpace = groupBySpace;
  const focusMode = shared(SHARED_KEYS.FOCUS_MODE);
  if (typeof focusMode === "boolean") filters.focusMode = focusMode;

  const sidebarStatus = normalizeSidebarStatusFilter(shared(SHARED_KEYS.SIDEBAR_STATUS_FILTER));
  if (sidebarStatus !== SENTINELS.FILTER_ALL) filters.sidebarStatus = sidebarStatus;
  const sidebarScope = normalizeSidebarScopeFilter(shared(SHARED_KEYS.SIDEBAR_SCOPE_FILTER));
  if (sidebarScope !== SENTINELS.FILTER_ALL) filters.sidebarScope = sidebarScope;
  const sidebarSearch = readCurrentSidebarSearch(view);
  if (sidebarSearch) filters.sidebarSearch = sidebarSearch;

  if (view?.board) {
    if (view.board.filter) filters.boardFilter = view.board.filter;
    if (view.board.viewMode) filters.boardViewMode = view.board.viewMode;
    if (view.board.searchText) filters.searchText = view.board.searchText;
  }
  if (view?.overview) {
    if (view.overview.filter) filters.overviewFilter = view.overview.filter;
    if (view.overview.viewMode) filters.overviewViewMode = view.overview.viewMode;
    if (!filters.searchText && view.overview.searchText) {
      filters.searchText = view.overview.searchText;
    }
  }
  if (view?.inbox) {
    if (view.inbox.queueFilter) filters.queueFilter = view.inbox.queueFilter;
    if (typeof view.inbox.focusMode === "boolean") filters.focusMode = view.inbox.focusMode;
  }

  return normalizeSavedView({
    name,
    view: activeView,
    project,
    machine,
    filters,
  });
}

let pendingNonceSeq = 0;

function setSearchField(holder, textProp, inputProp, val, cx, fromRender) {
  const clean = String(val || "");
  holder[textProp] = clean;
  const inp = holder[inputProp];
  if (!inp || inp.value() === clean) return;
  if (!fromRender) {
    inp.set_value(clean);
  } else if (cx && typeof cx.spawn === "function" && !checking()) {
    cx.spawn(async (asyncCx) => {
      if (holder[textProp] === clean && inp.value() !== clean) {
        inp.set_value(clean);
        asyncCx.notify();
      }
    });
  }
}

function applySidebarSearchField(view, val, cx = null, { fromRender = false } = {}) {
  if (!view || view.role !== "sidebar") return;
  setSearchField(view, "agentSearchText", "agentSearchInput", val, cx, fromRender);
}

export function applySavedView(sv, view = null, cx = null) {
  const norm = normalizeSavedView(sv);
  if (!norm) return null;
  if (checking()) return norm;

  const sidebarStatus = normalizeSidebarStatusFilter(norm.filters.sidebarStatus);
  const sidebarScope = normalizeSidebarScopeFilter(norm.filters.sidebarScope);
  const sidebarSearch = String(norm.filters.sidebarSearch || "");

  setShared(SHARED_KEYS.PROJECT, norm.project || SENTINELS.FILTER_ALL);
  setShared(SHARED_KEYS.MACHINE_FILTER, norm.machine || SENTINELS.FILTER_ALL);
  setShared(SHARED_KEYS.SIDEBAR_STATUS_FILTER, sidebarStatus);
  setShared(SHARED_KEYS.SIDEBAR_SCOPE_FILTER, sidebarScope);
  setShared(SHARED_KEYS.SIDEBAR_SEARCH, sidebarSearch);
  setShared(SHARED_KEYS.ACTIVE_SAVED_VIEW_ID, norm.id);
  if (typeof norm.filters.attentionFirst === "boolean") {
    setShared(SHARED_KEYS.ATTENTION_FIRST, norm.filters.attentionFirst);
  }
  if (typeof norm.filters.groupBySpace === "boolean") {
    setShared(SHARED_KEYS.SIDEBAR_GROUP_BY_SPACE, norm.filters.groupBySpace);
  }
  if (typeof norm.filters.focusMode === "boolean") {
    setShared(SHARED_KEYS.FOCUS_MODE, norm.filters.focusMode);
  } else if (norm.view === "inbox") {
    setShared(SHARED_KEYS.FOCUS_MODE, false);
  }

  pendingNonceSeq += 1;
  const nonce = Date.now() * 100 + (pendingNonceSeq % 100);
  setShared(SHARED_KEYS.PENDING_VIEW_FILTERS, {
    nonce,
    view: norm.view,
    filters: { ...norm.filters, sidebarStatus, sidebarScope, sidebarSearch },
  });

  if (view) {
    applyPanelFiltersObject(view, norm.filters, cx, { fromRender: false });
    if (view.role === "sidebar") {
      view.lastAppliedSidebarFiltersNonce = nonce;
      applySidebarSearchField(view, sidebarSearch, cx, { fromRender: false });
    }
  }

  if (norm.view === "room") {
    openRoomView(cx, { view });
  } else if (norm.view === "shells") {
    openShellsView(cx, { view });
  } else {
    setShared(SHARED_KEYS.VIEW, norm.view);
    run("layout.select", {
      stack: "team-stage",
      child: "panel-stage",
    });
  }
  return norm;
}

export function applyPanelFiltersObject(view, filters, cx = null, { fromRender = false } = {}) {
  if (!view || !filters || typeof filters !== "object") return;

  if (view.board) {
    if (filters.boardFilter) view.board.filter = filters.boardFilter;
    if (filters.boardViewMode) view.board.viewMode = filters.boardViewMode;
    if (filters.searchText !== undefined) {
      setSearchField(view.board, "searchText", "searchInput", filters.searchText, cx, fromRender);
    }
  }
  if (view.overview) {
    if (filters.overviewFilter) view.overview.filter = filters.overviewFilter;
    if (filters.overviewViewMode) view.overview.viewMode = filters.overviewViewMode;
    if (filters.searchText !== undefined) {
      setSearchField(view.overview, "searchText", "searchInput", filters.searchText, cx, fromRender);
    }
  }
  if (view.inbox) {
    if (filters.queueFilter) view.inbox.queueFilter = filters.queueFilter;
    if (typeof filters.focusMode === "boolean") view.inbox.focusMode = filters.focusMode;
  }
}

export function consumePendingViewFilters(view, cx = null) {
  const pending = shared(SHARED_KEYS.PENDING_VIEW_FILTERS);
  if (!pending || typeof pending !== "object" || !pending.nonce) return false;
  if (view.lastAppliedViewFiltersNonce === pending.nonce) return false;
  view.lastAppliedViewFiltersNonce = pending.nonce;
  applyPanelFiltersObject(view, pending.filters || {}, cx, { fromRender: true });
  return true;
}

export function consumePendingSidebarFilters(view, cx = null) {
  if (!view || view.role !== "sidebar") return false;
  const pending = shared(SHARED_KEYS.PENDING_VIEW_FILTERS);
  if (!pending || typeof pending !== "object" || !pending.nonce) return false;
  if (view.lastAppliedSidebarFiltersNonce === pending.nonce) return false;
  view.lastAppliedSidebarFiltersNonce = pending.nonce;
  const targetSearch = String(pending.filters?.sidebarSearch ?? shared(SHARED_KEYS.SIDEBAR_SEARCH) ?? "");
  applySidebarSearchField(view, targetSearch, cx, { fromRender: true });
  return true;
}

export function savedViewMatchesCurrentState(sv, view = null) {
  if (!sv) return false;
  const activeView = String(shared(SHARED_KEYS.VIEW) || "room").trim() || "room";
  const project = String(shared(SHARED_KEYS.PROJECT) || SENTINELS.FILTER_ALL).trim() || SENTINELS.FILTER_ALL;
  const machine = String(shared(SHARED_KEYS.MACHINE_FILTER) || SENTINELS.FILTER_ALL).trim() || SENTINELS.FILTER_ALL;
  const sidebarStatus = normalizeSidebarStatusFilter(shared(SHARED_KEYS.SIDEBAR_STATUS_FILTER));
  const sidebarScope = normalizeSidebarScopeFilter(shared(SHARED_KEYS.SIDEBAR_SCOPE_FILTER));
  const sidebarSearch = readCurrentSidebarSearch(view);
  const f = sv.filters || {};

  if (sv.view !== activeView) return false;
  if ((sv.project || SENTINELS.FILTER_ALL) !== project) return false;
  if ((sv.machine || SENTINELS.FILTER_ALL) !== machine) return false;
  if (normalizeSidebarStatusFilter(f.sidebarStatus) !== sidebarStatus) return false;
  if (normalizeSidebarScopeFilter(f.sidebarScope) !== sidebarScope) return false;
  if (String(f.sidebarSearch || "").trim() !== sidebarSearch) return false;
  if (typeof f.attentionFirst === "boolean" && f.attentionFirst !== Boolean(shared(SHARED_KEYS.ATTENTION_FIRST))) {
    return false;
  }
  if (typeof f.groupBySpace === "boolean" && f.groupBySpace !== Boolean(shared(SHARED_KEYS.SIDEBAR_GROUP_BY_SPACE))) {
    return false;
  }
  return true;
}

export function resolveActiveSavedView(savedViews, view = null) {
  const activeId = String(shared(SHARED_KEYS.ACTIVE_SAVED_VIEW_ID) || "").trim();
  if (!activeId) return { view: null, modified: false };
  const sv = (Array.isArray(savedViews) ? savedViews : []).find((item) => item?.id === activeId) || null;
  if (!sv) return { view: null, modified: false };
  return { view: sv, modified: !savedViewMatchesCurrentState(sv, view) };
}

export function clearSidebarFilters(view = null, evCx = null, { clearActiveView = true } = {}) {
  if (checking()) return;
  setShared(SHARED_KEYS.SIDEBAR_STATUS_FILTER, SENTINELS.FILTER_ALL);
  setShared(SHARED_KEYS.SIDEBAR_SCOPE_FILTER, SENTINELS.FILTER_ALL);
  setShared(SHARED_KEYS.MACHINE_FILTER, SENTINELS.FILTER_ALL);
  setShared(SHARED_KEYS.PROJECT, SENTINELS.FILTER_ALL);
  setShared(SHARED_KEYS.SIDEBAR_SEARCH, "");
  if (clearActiveView) {
    setShared(SHARED_KEYS.ACTIVE_SAVED_VIEW_ID, "");
  }
  if (view && view.role === "sidebar") {
    view.agentSearchText = "";
    if (view.agentSearchInput && view.agentSearchInput.value() !== "") {
      view.agentSearchInput.set_value("");
    }
  }
  evCx?.notify?.();
}

export function suggestSavedViewName(view = null) {
  const activeView = String(shared(SHARED_KEYS.VIEW) || "room").trim() || "room";
  const viewLabel = activeView.charAt(0).toUpperCase() + activeView.slice(1);
  const parts = [viewLabel];
  const st = normalizeSidebarStatusFilter(shared(SHARED_KEYS.SIDEBAR_STATUS_FILTER));
  const sc = normalizeSidebarScopeFilter(shared(SHARED_KEYS.SIDEBAR_SCOPE_FILTER));
  const proj = String(shared(SHARED_KEYS.PROJECT) || SENTINELS.FILTER_ALL).trim();
  const mach = String(shared(SHARED_KEYS.MACHINE_FILTER) || SENTINELS.FILTER_ALL).trim();
  const search = readCurrentSidebarSearch(view);
  if (st !== SENTINELS.FILTER_ALL) parts.push(st.charAt(0).toUpperCase() + st.slice(1));
  if (sc !== SENTINELS.FILTER_ALL) parts.push(sc.charAt(0).toUpperCase() + sc.slice(1));
  if (proj && proj !== SENTINELS.FILTER_ALL) parts.push(proj);
  if (mach && mach !== SENTINELS.FILTER_ALL) parts.push(mach);
  if (search) parts.push(`"${search.slice(0, 16)}"`);
  return parts.join(" - ");
}

export function saveQuickSavedView(rawName, view = null, evCx = null) {
  if (checking()) return null;
  const cleanName = String(rawName || "").trim() || suggestSavedViewName(view);
  const snap = captureCurrentViewSnapshot(cleanName, view);
  const { saved } = upsertSavedView(snap);
  if (!saved) return null;
  setShared(SHARED_KEYS.ACTIVE_SAVED_VIEW_ID, saved.id);
  if (view) {
    view.sidebarQuickSaveOpen = false;
    view.sidebarQuickSaveName = "";
    view.sidebarSavedViewsMenuOpen = false;
    if (view.sidebarQuickSaveInput && view.sidebarQuickSaveInput.value() !== "") {
      view.sidebarQuickSaveInput.set_value("");
    }
  }
  notify({
    title: `Saved view: ${saved.name}`,
    body: formatSavedViewSummary(saved),
    level: "success",
  });
  evCx?.notify?.();
  return saved;
}

export function formatSavedViewSummary(sv) {
  if (!sv) return "";
  const parts = [`view:${sv.view}`];
  if (sv.project && sv.project !== SENTINELS.FILTER_ALL) parts.push(`proj:${sv.project}`);
  if (sv.machine && sv.machine !== SENTINELS.FILTER_ALL) parts.push(`mach:${sv.machine}`);
  const f = sv.filters || {};
  if (f.sidebarStatus && f.sidebarStatus !== SENTINELS.FILTER_ALL) parts.push(`status:${f.sidebarStatus}`);
  if (f.sidebarScope && f.sidebarScope !== SENTINELS.FILTER_ALL) parts.push(`scope:${f.sidebarScope}`);
  if (f.sidebarSearch) parts.push(`q:${f.sidebarSearch}`);
  if (f.attentionFirst) parts.push("attn");
  if (f.groupBySpace) parts.push("by-space");
  if (f.focusMode) parts.push("focus");
  if (f.queueFilter && f.queueFilter !== "all") parts.push(`queue:${f.queueFilter}`);
  if (f.boardFilter && f.boardFilter !== "all") parts.push(`board:${f.boardFilter}`);
  if (f.overviewFilter && f.overviewFilter !== "all") parts.push(`ov:${f.overviewFilter}`);
  return parts.join(" | ");
}
