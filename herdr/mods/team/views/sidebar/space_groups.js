// Pure Herdr Space group resolution, team-preserving grouping, collapse state, and header renderer.

import { div } from "gpui-kit";
import { h_flex } from "gpui-base";
import { checking, machines, notify, run, shared, setShared, spaces } from "herdr";
import { SENTINELS, SHARED_KEYS } from "../../constants.js";
import { compareAgentCards } from "../helpers.js";
import { sidebarStatusBucket } from "./filter_helpers.js";
import {
  buildSpaceEntryIndex,
  cleanStr,
  folderBaseName,
  resolveCardSpaceEntry,
  sanitizeSpaceGroupId,
  spaceEntryMatchesQuery,
  spaceStatusColor,
  spaceTabWord,
} from "../helpers/space_index.js";
import { resumeSpace } from "../helpers/place_launch.js";
import { openSpaceMenu } from "../overlays/space_menu.js";

export { sanitizeSpaceGroupId };

export const UNSPACED_GROUP_KEY = "__no_space__";

export function isGroupBySpaceEnabled() {
  return Boolean(shared(SHARED_KEYS.SIDEBAR_GROUP_BY_SPACE));
}

export function getCollapsedSpacesSet() {
  const raw = shared(SHARED_KEYS.COLLAPSED_SPACES);
  if (!Array.isArray(raw)) return new Set();
  return new Set(raw.filter((x) => typeof x === "string" && x.length > 0));
}

export function toggleCollapsedSpace(spaceKey, evCx = null) {
  if (checking()) return false;
  const key = String(spaceKey || "").trim();
  if (!key) return false;
  const set = getCollapsedSpacesSet();
  let nowCollapsed;
  if (set.has(key)) {
    set.delete(key);
    nowCollapsed = false;
  } else {
    set.add(key);
    nowCollapsed = true;
  }
  setShared(SHARED_KEYS.COLLAPSED_SPACES, Array.from(set));
  if (evCx && typeof evCx.notify === "function") evCx.notify();
  return nowCollapsed;
}

const UNSPACED_GROUP_INFO = Object.freeze({
  key: UNSPACED_GROUP_KEY,
  name: "No space",
  machine: "",
  isRemote: false,
  order: Number.MAX_SAFE_INTEGER,
  space: null,
});

// Group info for a resolved SpaceEntry; an unnamed, folderless space is named by its full id.
function spaceInfoFromEntry(entry, spacesList) {
  if (!entry) return UNSPACED_GROUP_INFO;
  const sp = Array.isArray(spacesList) ? spacesList[entry.order] || null : null;
  const name = cleanStr(sp?.name) || folderBaseName(entry.folder) || entry.id;
  return { key: entry.id, name, machine: entry.machine, isRemote: entry.isRemote, order: entry.order, space: sp };
}

// Machine-scoped card -> space resolution shared with the Spaces launcher and space-menu.
export function resolveCardSpaceInfo(card, spacesList, spaceEntryIndex = null) {
  const index = spaceEntryIndex?.byId instanceof Map ? spaceEntryIndex : buildSpaceEntryIndex({ spacesList });
  return spaceInfoFromEntry(resolveCardSpaceEntry(card, index), spacesList);
}

// Reuses the frame's buildSpaceEntryIndex card -> space resolution so space groups and
// `Other open spaces` occupancy can never disagree.
function resolveIndexedCardSpaceInfo(card, spaceEntryIndex) {
  const byCard = spaceEntryIndex.spaceIdByCard;
  const entry = byCard instanceof Map && byCard.has(card)
    ? (spaceEntryIndex.byId.get(byCard.get(card)) || null)
    : resolveCardSpaceEntry(card, spaceEntryIndex);
  if (!entry) return UNSPACED_GROUP_INFO;
  return { key: entry.id, name: entry.name, machine: entry.machine, isRemote: entry.isRemote, order: entry.order, space: null };
}

function partitionTreeBlocks(visibleRows) {
  const blocks = [];
  let current = null;
  for (const row of visibleRows || []) {
    if (!row) continue;
    if (row.depth === 0 || !current) {
      current = { leadRow: row, rows: [row] };
      blocks.push(current);
    } else {
      current.rows.push(row);
    }
  }
  return blocks;
}

function groupUrgencyTier(group) {
  if (group.attentionCount > 0) return 2;
  if (group.workingCount > 0) return 1;
  return 0;
}

export function groupSidebarRowsBySpace(visibleRows, spacesList, { attentionFirst = false, t = {}, spaceEntryIndex = null } = {}) {
  const rows = Array.isArray(visibleRows) ? visibleRows : [];
  if (rows.length === 0) return [];
  const indexed = spaceEntryIndex?.byId instanceof Map;
  const listIndex = indexed ? null : buildSpaceEntryIndex({ spacesList });
  const blocks = partitionTreeBlocks(rows);
  const byKey = new Map();

  for (const block of blocks) {
    const info = indexed
      ? resolveIndexedCardSpaceInfo(block.leadRow.card, spaceEntryIndex)
      : resolveCardSpaceInfo(block.leadRow.card, spacesList, listIndex);
    let grp = byKey.get(info.key);
    if (!grp) {
      grp = {
        key: info.key,
        name: info.name,
        machine: info.machine,
        isRemote: info.isRemote,
        order: info.order,
        space: info.space,
        rows: [],
        cardCount: 0,
        attentionCount: 0,
        workingCount: 0,
        hasFocused: false,
        topCard: null,
      };
      byKey.set(info.key, grp);
    }
    for (const r of block.rows) {
      grp.rows.push(r);
      const card = r.card;
      grp.cardCount += 1;
      const bucket = sidebarStatusBucket(card);
      if (bucket === "attention" || Boolean(card?.isOrphanedLead)) {
        grp.attentionCount += 1;
      } else if (bucket === "working") {
        grp.workingCount += 1;
      }
      if (card?.focused) grp.hasFocused = true;
      if (!grp.topCard) {
        grp.topCard = card || null;
      } else if (attentionFirst && card && compareAgentCards(t, card, grp.topCard, { attentionFirst: true }) < 0) {
        grp.topCard = card;
      }
    }
  }

  const groups = Array.from(byKey.values());
  if (attentionFirst) {
    groups.sort((a, b) => {
      const tierDiff = groupUrgencyTier(b) - groupUrgencyTier(a);
      if (tierDiff !== 0) return tierDiff;
      if (a.key === UNSPACED_GROUP_KEY && b.key !== UNSPACED_GROUP_KEY) return 1;
      if (b.key === UNSPACED_GROUP_KEY && a.key !== UNSPACED_GROUP_KEY) return -1;
      if (a.topCard && b.topCard) {
        const cardCmp = compareAgentCards(t, a.topCard, b.topCard, { attentionFirst: true });
        if (cardCmp !== 0) return cardCmp;
      }
      if (a.order !== b.order) return a.order - b.order;
      return a.name.localeCompare(b.name);
    });
  } else {
    groups.sort((a, b) => {
      if (a.order !== b.order) return a.order - b.order;
      return a.name.localeCompare(b.name);
    });
  }
  return groups;
}

function spaceDisplayLabel(sp) {
  const name = String(sp?.name || "").trim();
  if (name) return name;
  const folderBase = sp?.folder ? String(sp.folder).split(/[\\/]/).filter(Boolean).pop() : "";
  return folderBase || String(sp?.id || "");
}

function compareSpaceNames(a, b) {
  const na = spaceDisplayLabel(a);
  const nb = spaceDisplayLabel(b);
  const la = na.toLowerCase();
  const lb = nb.toLowerCase();
  if (la !== lb) return la < lb ? -1 : 1;
  if (na !== nb) return na < nb ? -1 : 1;
  const ia = String(a?.id || "");
  const ib = String(b?.id || "");
  return ia < ib ? -1 : (ia > ib ? 1 : 0);
}

function isMachineLayoutReadyForSort(machineName, machinesList) {
  if (!Array.isArray(machinesList) || machinesList.length === 0) return true;
  const target = machineName || null;
  const entry = machinesList.find((m) => m && ((m.name ?? null) === target));
  return entry ? entry.layout === "ready" : true;
}

function computeSpaceActivityTierMap(spacesList, cards = []) {
  const tierById = new Map();
  const raise = (id, tier) => {
    if (!id) return;
    if ((tierById.get(id) || 0) < tier) tierById.set(id, tier);
  };
  const statusTier = (raw) => {
    const s = String(raw || "").trim().toLowerCase();
    if (s === "blocked" || s === "error" || s === "attention" || s === "orphaned") return 2;
    if (s === "working" || s === "subagents") return 1;
    return 0;
  };
  for (const sp of spacesList) {
    if (!sp?.id) continue;
    raise(sp.id, statusTier(sp.status));
    for (const tb of Array.isArray(sp.tabs) ? sp.tabs : []) {
      raise(sp.id, statusTier(tb?.status));
    }
  }
  if (Array.isArray(cards) && cards.length > 0) {
    const index = buildSpaceEntryIndex({ spacesList });
    for (const card of cards) {
      if (!card) continue;
      const entry = resolveCardSpaceEntry(card, index);
      if (!entry) continue;
      const bucket = sidebarStatusBucket(card);
      if (bucket === "attention" || Boolean(card.isOrphanedLead)) raise(entry.id, 2);
      else if (bucket === "working") raise(entry.id, 1);
    }
  }
  return tierById;
}

export function planSpaceSortMoves(spacesList, mode = "name", { machinesList = null, cards = [] } = {}) {
  const list = Array.isArray(spacesList) ? spacesList.filter((sp) => sp && sp.id) : [];
  if (list.length < 2) return [];
  const sortMode = mode === "activity" ? "activity" : "name";
  const tierById = sortMode === "activity" ? computeSpaceActivityTierMap(list, cards) : null;

  // Partition into contiguous per-machine blocks so moves never cross machine boundaries.
  const desired = [];
  let blockStart = 0;
  while (blockStart < list.length) {
    const mach = list[blockStart].machine ?? null;
    let blockEnd = blockStart + 1;
    while (blockEnd < list.length && (list[blockEnd].machine ?? null) === mach) {
      blockEnd += 1;
    }
    const block = list.slice(blockStart, blockEnd);
    if (block.length > 1 && isMachineLayoutReadyForSort(mach, machinesList)) {
      block.sort((a, b) => {
        if (tierById) {
          const td = (tierById.get(b.id) || 0) - (tierById.get(a.id) || 0);
          if (td !== 0) return td;
        }
        return compareSpaceNames(a, b);
      });
    }
    for (const sp of block) desired.push(sp);
    blockStart = blockEnd;
  }

  const order = list.map((sp) => sp.id);
  const moves = [];
  for (let i = 0; i < desired.length; i += 1) {
    const targetId = desired[i].id;
    const from = order.indexOf(targetId);
    if (from === i || from < 0) continue;
    moves.push({ id: targetId, index: i + 1 });
    order.splice(i, 0, order.splice(from, 1)[0]);
  }
  return moves;
}

export function sortHerdrSpaces(mode = "name", opts = {}) {
  const sortMode = mode === "activity" ? "activity" : "name";
  if (checking()) return { moved: 0, moves: [], mode: sortMode, skipped: true };
  const spacesList = Array.isArray(opts?.spacesList)
    ? opts.spacesList
    : ((typeof spaces === "function" ? spaces() : []) || []);
  const machinesList = Array.isArray(opts?.machinesList)
    ? opts.machinesList
    : ((typeof machines === "function" ? machines() : []) || []);
  const moves = planSpaceSortMoves(spacesList, sortMode, {
    machinesList,
    cards: Array.isArray(opts?.cards) ? opts.cards : [],
  });
  for (const mv of moves) {
    run("space.move", { id: mv.id, index: mv.index });
  }
  const label = sortMode === "activity" ? "by activity" : "A-Z";
  if (opts?.silent !== true && typeof notify === "function") {
    notify({
      level: "info",
      title: "Sort Spaces",
      body: moves.length > 0
        ? `Sorted Herdr Spaces ${label} (${moves.length} move${moves.length === 1 ? "" : "s"}).`
        : `Herdr Spaces are already sorted ${label}.`,
    });
  }
  if (opts?.cx && typeof opts.cx.notify === "function") opts.cx.notify();
  return { moved: moves.length, moves, mode: sortMode, skipped: false };
}

export function renderSortSpacesButton(t) {
  return div()
    .id("team-sort-spaces-az")
    .flex_none()
    .px(5)
    .py(2)
    .rounded(4)
    .bg(t.raised)
    .border_1()
    .border_color(t.border)
    .text_size(10)
    .font_medium()
    .text_color(t.muted)
    .cursor_pointer()
    .hover((s) => s.bg(t.hover).text_color(t.foreground))
    .tooltip("Sort Herdr Spaces A-Z within each machine (updates both Team and Herdr layouts)")
    .on_click((_e, evCx) => {
      sortHerdrSpaces("name", { cx: evCx });
    })
    .child("A-Z");
}

export function renderSpaceGroupHeader(t, group, { collapsed = false, multiMachine = false, spaceEntry = null } = {}) {
  const safeId = spaceEntry?.safeId || sanitizeSpaceGroupId(group.key);
  const urgentCollapsed = Boolean(collapsed && group.attentionCount > 0);
  const countColor = group.attentionCount > 0
    ? t.blocked
    : (group.workingCount > 0 ? t.working : t.dim);
  const countBg = group.attentionCount > 0
    ? t.blocked + "22"
    : (group.workingCount > 0 ? t.working + "22" : t.raised);
  const hdrBg = urgentCollapsed ? t.blocked + "14" : t.surface;
  const hdrBorder = urgentCollapsed ? t.blocked + "66" : t.border;
  const hdrHoverBg = urgentCollapsed ? t.blocked + "22" : t.hover;

  const countWord = group.cardCount === 1 ? "1 agent" : `${group.cardCount} agents`;
  const statusParts = [];
  if (group.attentionCount > 0) statusParts.push(`${group.attentionCount} needing attention`);
  if (group.workingCount > 0) statusParts.push(`${group.workingCount} working`);
  const hostSuffix = group.isRemote && group.machine ? ` on ${group.machine}` : "";
  const statusSuffix = statusParts.length > 0 ? ` (${statusParts.join(", ")})` : "";
  const actionText = collapsed ? "Click to expand space group" : "Click to collapse space group";
  const tipText = group.key === UNSPACED_GROUP_KEY
    ? `Agents without a Herdr Space: ${countWord}${statusSuffix}. ${actionText}.`
    : `Herdr Space "${group.name}"${hostSuffix}: ${countWord}${statusSuffix}. ${actionText}; right-click for space actions.`;

  return h_flex()
    .id(`team-space-group-${safeId}`)
    .flex_none()
    .mt(3)
    .px(7)
    .py(3)
    .gap(5)
    .items_center()
    .rounded(5)
    .bg(hdrBg)
    .border_1()
    .border_color(hdrBorder)
    .cursor_pointer()
    .hover((s) => s.bg(hdrHoverBg))
    .tooltip(tipText)
    .on_click((_e, evCx) => {
      toggleCollapsedSpace(group.key, evCx);
    })
    .on_mouse_down("right", (_e, evCx) => {
      evCx?.stop_propagation?.();
      if (checking() || group.key === UNSPACED_GROUP_KEY || !spaceEntry) return;
      openSpaceMenu(spaceEntry);
    })
    .child(
      div()
        .flex_none()
        .text_size(10)
        .font_semibold()
        .text_color(urgentCollapsed ? t.blocked : t.dim)
        .child(collapsed ? ">" : "v"),
    )
    .child(
      div()
        .flex_1()
        .min_w(0)
        .truncate()
        .text_size(10.5)
        .font_semibold()
        .text_color(group.key === UNSPACED_GROUP_KEY ? t.muted : t.foreground)
        .child(group.name),
    )
    .when(Boolean(group.isRemote && multiMachine && group.machine), (el) =>
      el.child(
        div()
          .id(`team-space-group-host-${safeId}`)
          .flex_none()
          .px(4)
          .py(0.5)
          .rounded(3)
          .bg(t.raised)
          .border_1()
          .border_color(t.border)
          .text_size(9)
          .text_color(t.muted)
          .child(group.machine),
      ),
    )
    .when(urgentCollapsed, (el) =>
      el.child(
        div()
          .id(`team-space-group-urgent-${safeId}`)
          .flex_none()
          .px(4)
          .py(0.5)
          .rounded(4)
          .bg(t.blocked + "26")
          .text_size(9.5)
          .font_semibold()
          .text_color(t.blocked)
          .child(`${group.attentionCount}!`),
      ),
    )
    .child(
      div()
        .id(`team-space-group-count-${safeId}`)
        .flex_none()
        .px(5)
        .py(0.5)
        .rounded(4)
        .bg(countBg)
        .text_size(9.5)
        .font_semibold()
        .text_color(countColor)
        .child(String(group.cardCount)),
    );
}

const DEFAULT_OTHER_SPACES_LIMIT = 15;

// Open spaces with no live agent card, from UNFILTERED fleet occupancy (sidebar filters ignored).
function collectOtherOpenSpaces(spaceEntryIndex, { machineFilter = SENTINELS.FILTER_ALL } = {}) {
  const entries = Array.isArray(spaceEntryIndex?.entries) ? spaceEntryIndex.entries : [];
  const occupied = spaceEntryIndex?.spacesWithAgents instanceof Set ? spaceEntryIndex.spacesWithAgents : new Set();
  const machine = machineFilter && machineFilter !== SENTINELS.FILTER_ALL ? String(machineFilter) : "";
  return entries.filter((e) => !occupied.has(e.id) && (!machine || e.machine === machine));
}

function setOtherSpacesPage(view, page, evCx) {
  if (view) view.otherSpacesPage = Math.max(0, page);
  evCx?.notify?.();
}

// Compact 4-node row (status as a left border) to keep the expanded window inside the sidebar node budget.
function renderOtherSpaceRow(view, t, entry, { multiMachine, state }) {
  const rowId = `team-other-space-row-${entry.safeId}`;
  const spaceName = entry.name || entry.id;
  const statusColor = spaceStatusColor(t, entry, t.muted);
  const tabWord = spaceTabWord(entry);
  const metaText = multiMachine && entry.isRemote ? `${entry.machine} - ${tabWord}` : tabWord;
  const openMenu = (evCx) => {
    evCx?.stop_propagation?.();
    if (checking()) return;
    openSpaceMenu(entry);
  };
  return h_flex()
    .id(rowId)
    .flex_none()
    .h(22)
    .px(7)
    .gap(5)
    .items_center()
    .rounded(5)
    .border_l(2)
    .border_color(statusColor)
    .cursor_pointer()
    .hover((s) => s.bg(t.hover))
    .tooltip(`Resume the active tab of Herdr Space ${spaceName}; right-click or + for space actions`)
    .on_click((_e, evCx) => {
      if (checking()) return;
      resumeSpace(view, evCx, entry, state);
    })
    .on_mouse_down("right", (_e, evCx) => openMenu(evCx))
    .child(div().flex_1().min_w(0).truncate().text_size(10.5).text_color(t.foreground).child(spaceName))
    .child(div().flex_none().max_w(110).truncate().text_size(9.5).text_color(t.dim).child(metaText))
    .child(
      div()
        .id(`${rowId}-plus`)
        .flex_none()
        .px(5)
        .rounded(4)
        .text_size(11)
        .font_semibold()
        .text_color(t.muted)
        .cursor_pointer()
        .hover((s) => s.bg(t.raised).text_color(t.foreground))
        .tooltip(`Open shell, agent, or Managed Flock actions for ${spaceName}`)
        .on_mouse_down("left", (_e, evCx) => evCx?.stop_propagation?.())
        .on_click((_e, evCx) => openMenu(evCx))
        .child("+"),
    );
}

function renderOtherSpacesPager(view, t, page, pageCount, total) {
  const start = page * DEFAULT_OTHER_SPACES_LIMIT;
  const end = Math.min(total, start + DEFAULT_OTHER_SPACES_LIMIT);
  const pagerBtn = (id, label, enabled, tooltip, nextPage) =>
    div()
      .id(id)
      .flex_none()
      .px(6)
      .rounded(4)
      .text_size(9.5)
      .text_color(enabled ? t.foreground : t.dim)
      .tooltip(tooltip)
      .when(!enabled, (el) => el.opacity(0.45))
      .when(enabled, (el) => el.cursor_pointer().hover((s) => s.bg(t.hover)).on_click((_e, evCx) => setOtherSpacesPage(view, nextPage, evCx)))
      .child(label);
  return h_flex()
    .id("team-other-spaces-pager")
    .flex_none()
    .px(7)
    .gap(8)
    .items_center()
    .text_size(9.5)
    .text_color(t.dim)
    .child(pagerBtn("team-other-spaces-prev", "Prev", page > 0, "Show the previous 15 open spaces", page - 1))
    .child(`${start + 1}-${end} of ${total}`)
    .child(pagerBtn("team-other-spaces-next", "Next", page < pageCount - 1, "Show the next 15 open spaces", page + 1));
}

// Collapsed `Other open spaces (N)` footer with a non-cumulative 15-row window when expanded
// (or when the sidebar search matches agent-free spaces).
export function renderOtherOpenSpacesSection(view, t, { spaceEntryIndex, machineFilter, query = "", multiMachine = false, state = null }) {
  const all = collectOtherOpenSpaces(spaceEntryIndex, { machineFilter });
  if (all.length === 0) return [];
  const cleanQuery = String(query || "").trim();
  const list = cleanQuery ? all.filter((e) => spaceEntryMatchesQuery(e, cleanQuery)) : all;
  const expanded = Boolean(shared(SHARED_KEYS.OTHER_SPACES_EXPANDED));
  const showRows = list.length > 0 && (expanded || Boolean(cleanQuery));
  const out = [
    h_flex()
      .id("team-other-open-spaces-toggle")
      .flex_none()
      .mt(5)
      .px(7)
      .py(3)
      .gap(5)
      .items_center()
      .rounded(5)
      .border_1()
      .border_color(t.border)
      .cursor_pointer()
      .hover((s) => s.bg(t.hover))
      .tooltip(expanded
        ? "Hide open Herdr Spaces that have no live agents"
        : "Show open Herdr Spaces that have no live agents (shell-only or empty)")
      .on_click((_e, evCx) => {
        if (checking()) return;
        setShared(SHARED_KEYS.OTHER_SPACES_EXPANDED, !expanded);
        setOtherSpacesPage(view, 0, evCx);
      })
      .child(
        div()
          .flex_1()
          .min_w(0)
          .truncate()
          .text_size(10.5)
          .font_semibold()
          .text_color(t.muted)
          .child(`${showRows ? "v" : ">"}  Other open spaces (${all.length})`),
      ),
  ];
  if (!showRows) return out;
  const pageCount = Math.max(1, Math.ceil(list.length / DEFAULT_OTHER_SPACES_LIMIT));
  const page = Math.min(Math.max(0, Number(view?.otherSpacesPage) || 0), pageCount - 1);
  const windowRows = list.slice(page * DEFAULT_OTHER_SPACES_LIMIT, (page + 1) * DEFAULT_OTHER_SPACES_LIMIT);
  for (const entry of windowRows) out.push(renderOtherSpaceRow(view, t, entry, { multiMachine, state }));
  if (pageCount > 1) out.push(renderOtherSpacesPager(view, t, page, pageCount, list.length));
  return out;
}
