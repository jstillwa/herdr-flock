// Pure sidebar card classification, status/scope/search filtering, and tree projection helpers.

import { shared } from "herdr";
import { SHARED_KEYS, SENTINELS } from "../../constants.js";
import {
  cardMatchesProject,
  compareAgentCards,
  buildTeamChildEntry,
  statusMeta,
  normalizeSidebarStatusFilter,
  normalizeSidebarScopeFilter,
} from "../helpers.js";

export { normalizeSidebarStatusFilter, normalizeSidebarScopeFilter };

export const SIDEBAR_STATUS_FILTERS = Object.freeze([
  Object.freeze({ id: SENTINELS.FILTER_ALL, label: "All", tip: "Show agents across all statuses" }),
  Object.freeze({ id: "attention", label: "Attention", tip: "Show agents needing attention (Needs you, stalled, or orphaned)" }),
  Object.freeze({ id: "working", label: "Working", tip: "Show actively working agents and subagent hosts" }),
  Object.freeze({ id: "idle", label: "Idle", tip: "Show idle, waiting, and done agents" }),
]);

export const SIDEBAR_SCOPE_FILTERS = Object.freeze([
  Object.freeze({ id: SENTINELS.FILTER_ALL, label: "All", tip: "Show all agents and unmanaged agent terminals" }),
  Object.freeze({ id: "managed", label: "Managed", tip: "Show Flock-managed agents (leads, workers, and linked profiles)" }),
  Object.freeze({ id: "leads", label: "Leads", tip: "Show Lead orchestrators only" }),
  Object.freeze({ id: "unmanaged", label: "Unmanaged", tip: "Show unmanaged standalone agent terminals" }),
]);

export function isManagedAgentCard(card) {
  if (!card) return false;
  if (card.isLead || card.isOrphanedLead || card.isPersistent) return true;
  if (card.run || card.unresolvedRun || card.beadId || card.assignment || card.profile) return true;
  const labels = card.labels || {};
  return Boolean(
    labels["team.agent"] ||
    labels["team.run"] ||
    labels["team.bead"] ||
    labels["team.lead"] === "1" ||
    labels["team.persistent"] === "1" ||
    labels["team.project"],
  );
}

export function sidebarStatusBucket(card) {
  if (!card) return "idle";
  const key = card.status?.key || statusMeta({}, card.oscStatus, card.runStatus, card.statusExtra || {}).key;
  if (key === "blocked" || key === "orphaned") return "attention";
  if (key === "working" || key === "subagents") return "working";
  return "idle";
}

export function cardMatchesSidebarStatus(card, statusFilter) {
  const f = normalizeSidebarStatusFilter(statusFilter);
  if (f === SENTINELS.FILTER_ALL) return true;
  return sidebarStatusBucket(card) === f;
}

export function cardMatchesSidebarScope(card, scopeFilter) {
  const f = normalizeSidebarScopeFilter(scopeFilter);
  if (f === SENTINELS.FILTER_ALL) return true;
  if (f === "leads") return Boolean(card?.isLead);
  if (f === "managed") return isManagedAgentCard(card);
  if (f === "unmanaged") return !isManagedAgentCard(card);
  return true;
}

export function cardMatchesSidebarSearch(card, rawQuery) {
  const q = String(rawQuery || "").trim().toLowerCase();
  if (!q) return true;
  if (!card) return false;
  const bucket = sidebarStatusBucket(card);
  return [
    card.displayName,
    card.agentSlug,
    card.address,
    card.canonicalAddress,
    card.role,
    card.harness,
    card.model,
    card.thinking,
    card.project || "",
    card.beadId,
    card.bead?.title || "",
    card.machine,
    card.cwd,
    card.herdrTarget?.name || "",
    card.herdrTarget?.spaceId || "",
    card.spaceKey || "",
    card.labels?.["herdr.space"] || "",
    card.status?.label || "",
    card.status?.shortLabel || "",
    card.status?.key || "",
    card.oscStatus,
    card.runStatus,
    card.activitySummary,
    bucket,
    card.isLead ? "lead" : "",
    card.isOrphanedLead ? "orphaned" : "",
    isManagedAgentCard(card) ? "managed" : "unmanaged",
  ]
    .filter(Boolean)
    .join(" ")
    .toLowerCase()
    .includes(q);
}

export function cardMatchesSidebarFilters(card, {
  statusFilter = SENTINELS.FILTER_ALL,
  scopeFilter = SENTINELS.FILTER_ALL,
  machineFilter = SENTINELS.FILTER_ALL,
  effectiveProject = SENTINELS.FILTER_ALL,
  query = "",
} = {}) {
  if (!card) return false;
  if (machineFilter !== SENTINELS.FILTER_ALL && card.machine !== machineFilter) return false;
  if (!cardMatchesProject(card, effectiveProject)) return false;
  if (!cardMatchesSidebarScope(card, scopeFilter)) return false;
  if (!cardMatchesSidebarStatus(card, statusFilter)) return false;
  return cardMatchesSidebarSearch(card, query);
}

export function computeSidebarStatusCounts(cards, orphanedLeads = [], {
  scopeFilter = SENTINELS.FILTER_ALL,
  machineFilter = SENTINELS.FILTER_ALL,
  effectiveProject = SENTINELS.FILTER_ALL,
  query = "",
} = {}) {
  const counts = { all: 0, attention: 0, working: 0, idle: 0 };
  const opts = {
    statusFilter: SENTINELS.FILTER_ALL,
    scopeFilter,
    machineFilter,
    effectiveProject,
    query,
  };
  for (const card of cards || []) {
    if (!cardMatchesSidebarFilters(card, opts)) continue;
    counts.all += 1;
    counts[sidebarStatusBucket(card)] += 1;
  }
  for (const orphan of orphanedLeads || []) {
    if (!cardMatchesSidebarFilters(orphan, opts)) continue;
    counts.all += 1;
    counts.attention += 1;
  }
  return counts;
}

export function hasActiveSidebarFilters(view = null, {
  statusFilter = undefined,
  scopeFilter = undefined,
  machineFilter = undefined,
  effectiveProject = undefined,
} = {}) {
  const st = normalizeSidebarStatusFilter(
    statusFilter !== undefined ? statusFilter : shared(SHARED_KEYS.SIDEBAR_STATUS_FILTER),
  );
  const sc = normalizeSidebarScopeFilter(
    scopeFilter !== undefined ? scopeFilter : shared(SHARED_KEYS.SIDEBAR_SCOPE_FILTER),
  );
  const mach = String(
    machineFilter !== undefined ? machineFilter : (shared(SHARED_KEYS.MACHINE_FILTER) || SENTINELS.FILTER_ALL),
  ).trim() || SENTINELS.FILTER_ALL;
  const proj = String(
    effectiveProject !== undefined ? effectiveProject : (shared(SHARED_KEYS.PROJECT) || SENTINELS.FILTER_ALL),
  ).trim() || SENTINELS.FILTER_ALL;
  const search = String(
    (view?.role === "sidebar" ? view?.agentSearchText : shared(SHARED_KEYS.SIDEBAR_SEARCH)) ??
    shared(SHARED_KEYS.SIDEBAR_SEARCH) ??
    "",
  ).trim();
  return (
    st !== SENTINELS.FILTER_ALL ||
    sc !== SENTINELS.FILTER_ALL ||
    mach !== SENTINELS.FILTER_ALL ||
    proj !== SENTINELS.FILTER_ALL ||
    Boolean(search)
  );
}

export function projectFilteredTree(
  allTreeRows,
  filteredCards,
  {
    orphanedLeads = [],
    statusFilter = SENTINELS.FILTER_ALL,
    scopeFilter = SENTINELS.FILTER_ALL,
    machineFilter = SENTINELS.FILTER_ALL,
    effectiveProject = SENTINELS.FILTER_ALL,
    query = "",
    attentionFirst = false,
    t = {},
  } = {},
) {
  const filteredSet = new Set(filteredCards);
  const visibleParentAddrs = new Set();
  for (const r of allTreeRows) {
    if (r.depth === 0 && filteredSet.has(r.card)) {
      visibleParentAddrs.add(r.card.address);
    }
  }
  const filteredKidsByLeadAddr = {};
  const groupedChildSet = new Set();
  for (const r of allTreeRows) {
    if (r.depth === 1 && filteredSet.has(r.card) && r.parentAddress && visibleParentAddrs.has(r.parentAddress)) {
      if (!filteredKidsByLeadAddr[r.parentAddress]) filteredKidsByLeadAddr[r.parentAddress] = [];
      filteredKidsByLeadAddr[r.parentAddress].push(r.card);
      groupedChildSet.add(r.card);
    }
  }

  const visibleOrphans = [];
  const orphanChildrenByAddr = {};
  const orphanByFirstChild = new Map();
  const orphanCardsWithoutMatchedChild = [];
  const filterOpts = { statusFilter, scopeFilter, machineFilter, effectiveProject, query };

  for (const orphan of orphanedLeads || []) {
    const rawKids = Array.isArray(orphan.orphanedChildren) ? orphan.orphanedChildren : [];
    const orphanMatchesSelf = cardMatchesSidebarFilters(orphan, filterOpts);
    let matchedKids = rawKids.filter((k) => filteredSet.has(k));
    if (matchedKids.length === 0 && query && orphanMatchesSelf) {
      matchedKids = rawKids.filter((k) =>
        cardMatchesSidebarFilters(k, { ...filterOpts, query: "" }),
      );
    }
    if (matchedKids.length === 0 && !orphanMatchesSelf) continue;

    visibleOrphans.push(orphan);
    filteredKidsByLeadAddr[orphan.address] = matchedKids;
    orphanChildrenByAddr[orphan.address] = rawKids.map(buildTeamChildEntry);
    for (const k of matchedKids) groupedChildSet.add(k);
    const firstVisible = matchedKids.length > 0 ? filteredCards.find((c) => matchedKids.includes(c)) : null;
    if (firstVisible && !orphanByFirstChild.has(firstVisible)) {
      orphanByFirstChild.set(firstVisible, orphan);
    } else {
      orphanCardsWithoutMatchedChild.push(orphan);
    }
  }

  const pushLeadAndKids = (rows, leadCard) => {
    const kids = leadCard.isLead ? (filteredKidsByLeadAddr[leadCard.address] || []) : [];
    rows.push({
      card: leadCard,
      depth: 0,
      isGroupLead: Boolean(leadCard.isLead && kids.length > 0),
      childCount: kids.length,
      parentAddress: "",
    });
    for (const kidCard of kids) {
      rows.push({
        card: kidCard,
        depth: 1,
        isGroupLead: false,
        childCount: 0,
        parentAddress: leadCard.address,
      });
    }
  };

  const treeRows = [];
  if (attentionFirst && visibleOrphans.length > 0) {
    const topLevel = [
      ...visibleOrphans,
      ...filteredCards.filter((card) => !groupedChildSet.has(card)),
    ].sort((a, b) => compareAgentCards(t, a, b, { attentionFirst: true }));
    for (const topCard of topLevel) pushLeadAndKids(treeRows, topCard);
  } else {
    for (const card of filteredCards) {
      const orphanAnchor = orphanByFirstChild.get(card);
      if (orphanAnchor) pushLeadAndKids(treeRows, orphanAnchor);
      if (groupedChildSet.has(card)) continue;
      pushLeadAndKids(treeRows, card);
    }
    for (const orphan of orphanCardsWithoutMatchedChild) {
      pushLeadAndKids(treeRows, orphan);
    }
  }
  return { treeRows, filteredKidsByLeadAddr, orphanChildrenByAddr };
}
