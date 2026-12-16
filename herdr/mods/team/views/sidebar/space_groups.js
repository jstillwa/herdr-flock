// Pure Herdr Space group resolution, team-preserving grouping, collapse state, and header renderer.

import { div } from "gpui-kit";
import { h_flex } from "gpui-base";
import { checking, machines, notify, run, shared, setShared, spaces } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { compareAgentCards } from "../helpers.js";
import { sidebarStatusBucket } from "./filter_helpers.js";

export const UNSPACED_GROUP_KEY = "__no_space__";

export function sanitizeSpaceGroupId(raw) {
  const clean = String(raw ?? "")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "-")
    .replace(/^-+|-+$/g, "");
  return clean || "space";
}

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

function inferMachineFromId(rawId) {
  const clean = String(rawId || "").trim();
  const slash = clean.indexOf("/");
  if (slash <= 0) return "";
  return clean.slice(0, slash);
}

function buildSpaceLookup(spacesList) {
  if (spacesList && spacesList.__isSpaceLookup) return spacesList;
  const byId = new Map();
  const byBare = new Map();
  const list = Array.isArray(spacesList) ? spacesList : [];
  for (let i = 0; i < list.length; i += 1) {
    const sp = list[i];
    if (!sp || !sp.id) continue;
    const id = String(sp.id).trim();
    if (!id) continue;
    const inferred = inferMachineFromId(id);
    const machine = String(sp.machine || inferred || "local").trim() || "local";
    const entry = { space: sp, order: i, machine };
    byId.set(id, entry);
    const slash = id.indexOf("/");
    const bare = slash > 0 ? id.slice(slash + 1) : id;
    if (!byBare.has(bare)) byBare.set(bare, []);
    byBare.get(bare).push(entry);
  }
  return { __isSpaceLookup: true, byId, byBare };
}

function matchSpaceCandidate(rawCand, cardMachine, lookup) {
  const cand = String(rawCand || "").trim();
  if (!cand) return null;
  const exact = lookup.byId.get(cand);
  if (exact) return exact;

  if (!cand.includes("/") && cardMachine && cardMachine !== "local") {
    const qualified = lookup.byId.get(`${cardMachine}/${cand}`);
    if (qualified) return qualified;
  }
  if (cand.startsWith("local/")) {
    const bareLocal = lookup.byId.get(cand.slice(6));
    if (bareLocal && bareLocal.machine === "local") return bareLocal;
  }

  const slash = cand.indexOf("/");
  const candMach = slash > 0 ? cand.slice(0, slash) : cardMachine;
  const bare = slash > 0 ? cand.slice(slash + 1) : cand;
  const bareHits = lookup.byBare.get(bare) || [];
  for (const entry of bareHits) {
    if (entry.machine === candMach) return entry;
  }
  return null;
}

export function resolveCardSpaceInfo(card, spacesList) {
  const lookup = buildSpaceLookup(spacesList);
  const cardMachine = String(
    card?.machine || card?.herdrTarget?.machine || inferMachineFromId(card?.address) || "local",
  ).trim() || "local";

  const candidates = [
    card?.herdrTarget?.spaceId,
    card?.spaceKey,
    card?.labels?.["herdr.space"],
  ];

  let matched = null;
  for (const cand of candidates) {
    matched = matchSpaceCandidate(cand, cardMachine, lookup);
    if (matched) break;
  }

  if (!matched) {
    return {
      key: UNSPACED_GROUP_KEY,
      name: "No space",
      machine: "",
      isRemote: false,
      order: Number.MAX_SAFE_INTEGER,
      space: null,
    };
  }

  const sp = matched.space;
  const id = String(sp.id);
  const folderBase = sp.folder ? String(sp.folder).split(/[\\/]/).filter(Boolean).pop() : "";
  const name = String(sp.name || "").trim() || folderBase || id;
  const inferred = inferMachineFromId(id);
  const spaceMachineRaw = String(sp.machine || inferred || "").trim();
  const machine = String(sp.machine || inferred || card?.machine || "local").trim() || "local";
  const isRemote = Boolean(spaceMachineRaw && spaceMachineRaw !== "local");

  return {
    key: id,
    name,
    machine,
    isRemote,
    order: matched.order,
    space: sp,
  };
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

export function groupSidebarRowsBySpace(visibleRows, spacesList, { attentionFirst = false, t = {} } = {}) {
  const rows = Array.isArray(visibleRows) ? visibleRows : [];
  if (rows.length === 0) return [];
  const lookup = buildSpaceLookup(spacesList);
  const blocks = partitionTreeBlocks(rows);
  const byKey = new Map();

  for (const block of blocks) {
    const info = resolveCardSpaceInfo(block.leadRow.card, lookup);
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
    const lookup = buildSpaceLookup(spacesList);
    for (const card of cards) {
      if (!card) continue;
      const info = resolveCardSpaceInfo(card, lookup);
      if (!info || info.key === UNSPACED_GROUP_KEY) continue;
      const bucket = sidebarStatusBucket(card);
      if (bucket === "attention" || Boolean(card.isOrphanedLead)) raise(info.key, 2);
      else if (bucket === "working") raise(info.key, 1);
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

export function renderSpaceGroupHeader(t, group, { collapsed = false, multiMachine = false } = {}) {
  const safeId = sanitizeSpaceGroupId(group.key);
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
    : `Herdr Space "${group.name}"${hostSuffix}: ${countWord}${statusSuffix}. ${actionText}.`;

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
