// Agent card collection, Flock rollup, and agent-state helpers.

import { panes, shared, spaces } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { isRoomShellFocusAddr, matchesLocalNormalizedAddr } from "./terminal_kind.js";
import { isShepherdTerminal } from "./shepherd.js";
import {
  statusMeta,
  resolveTerminalActivity,
  normalizeStatus,
  isFinishedTempRun,
  parseBgShellReport,
} from "./status.js";
import { computeAgentBudget, resolveBudgetThresholds } from "./budget.js";
import { isBeadIncompleteOpen, indexAssignmentsByBead, indexAssignmentsByTerminal } from "./beads.js";
import {
  formatRepairReasons,
  getIdentityContext,
  isCanonicalMachine,
  isCanonicalTerminal,
  machineDisplayLabel,
  normalizeTerminalAddress,
  routeForCanonicalTerminal,
} from "./queue.js";
import {
  buildHerdrSpaceIndex,
  computeCardTargetOwnership,
  resolveHerdrLabelTarget,
  resolveSyncedDisplayName,
  resolveTerminalHerdrTargetAndName,
} from "./window_labels.js";
import {
  findParentLeadCard,
  buildLeadLookup,
  applyFlockRollup,
  buildAgentTree,
  collectOrphanedLeadCards,
  buildTeamChildEntry,
  collectChildrenByLeadAddr,
  isAttentionFirstEnabled,
  compareAgentCards,
  sortAgentCards,
  cardMatchesProject,
  findAgentState,
} from "./cards_tree.js";

export {
  findParentLeadCard,
  buildLeadLookup,
  applyFlockRollup,
  buildAgentTree,
  collectOrphanedLeadCards,
  buildTeamChildEntry,
  collectChildrenByLeadAddr,
  isAttentionFirstEnabled,
  compareAgentCards,
  sortAgentCards,
  cardMatchesProject,
  findAgentState,
};

export function effectiveLiveRunStatus(run, bead, isLive = true) {
  const raw = run?.status || "";
  if (raw === "exited_unreported" && isLive) return "";
  if ((raw === "exited_unreported" || raw === "launch_stalled") && bead?.status === "closed") {
    return "";
  }
  return raw;
}

export function indexBy(list, keyFn) {
  const map = {};
  for (const item of list || []) {
    const k = keyFn(item);
    if (k) map[k] = item;
  }
  return map;
}

export function buildRunsByTerminal(runs) {
  const map = {};
  const activeSet = new Set(["starting", "running", "launch_stalled", "exited_unreported"]);
  for (const run of runs || []) {
    if (!run || run.identity_state === "unresolved") continue;
    const mach = String(run.machine || "").trim();
    const addr = String(run.terminal || "").trim();
    if (!isCanonicalMachine(mach) || !isCanonicalTerminal(addr)) continue;
    if (!addr.startsWith(`${mach}/`)) continue;
    const prev = map[addr];
    if (!prev) {
      map[addr] = run;
      continue;
    }
    const prevActive = activeSet.has(prev.status);
    const currActive = activeSet.has(run.status);
    if (currActive && !prevActive) {
      map[addr] = run;
    } else if (currActive === prevActive && String(run.started_at || "") > String(prev.started_at || "")) {
      map[addr] = run;
    }
  }
  return map;
}

export function buildAgentCardRoleFlags(
  labels,
  profile,
  agentSlug,
  run,
  identityCtx = null,
  cardCanonicalMachine = "",
) {
  const isLead = Boolean(
    labels["team.lead"] === "1" ||
    (profile?.role || "").toLowerCase() === "orchestrator" ||
    agentSlug === "orchestrator",
  );
  const isPersistent = Boolean(
    labels["team.persistent"] === "1" ||
    isLead ||
    (run && run.is_temp === false),
  );
  const rawParent = String(labels["team.parent"] || (!isLead && run?.lead_addr ? run.lead_addr : "")).trim();
  let parentCanonical = "";
  if (!isLead && rawParent && rawParent !== "human") {
    if (isCanonicalTerminal(rawParent)) {
      parentCanonical = rawParent;
    } else if (rawParent.includes("/")) {
      const norm = normalizeTerminalAddress(rawParent, identityCtx);
      if (norm.ok && isCanonicalTerminal(norm.canonical)) {
        parentCanonical = norm.canonical;
      }
    } else if (cardCanonicalMachine && isCanonicalMachine(cardCanonicalMachine)) {
      parentCanonical = `${cardCanonicalMachine}/${rawParent}`;
    }
  }
  return { isLead, isPersistent, parentTerminal: rawParent, parentCanonical };
}

export function extractLayoutMeta(agentEntry = null, term = null, sum = null) {
  const toFiniteIndex = (val) => {
    if (val === null || val === undefined || val === "") return null;
    const n = Number(val);
    return Number.isFinite(n) ? n : null;
  };
  return {
    pinned: Boolean(agentEntry?.pinned || term?.pinned || sum?.pinned),
    spaceIndex: toFiniteIndex(agentEntry?.space_index ?? term?.space_index ?? sum?.space_index),
    tabIndex: toFiniteIndex(agentEntry?.tab_index ?? term?.tab_index ?? sum?.tab_index),
    paneIndex: toFiniteIndex(agentEntry?.pane_index ?? term?.pane_index ?? sum?.pane_index),
    spaceKey: String(agentEntry?.space || term?.space || sum?.space || "").trim(),
    tabKey: String(agentEntry?.tab || term?.tab || sum?.tab || "").trim(),
    paneKey: String(agentEntry?.pane || term?.pane || sum?.pane || "").trim(),
  };
}

function applySyncedDisplayNames(cards, termRefs, agentEntryRefs, syncState, nowMs) {
  const ownerSet = computeCardTargetOwnership(cards);
  for (let i = 0; i < cards.length; i += 1) {
    const card = cards[i];
    card.displayName = resolveSyncedDisplayName({
      address: card.address,
      canonicalAddress: card.canonicalAddress,
      labels: card.labels,
      profile: card.profile,
      term: termRefs[i],
      agentEntry: agentEntryRefs[i],
      agentSlug: card.agentSlug,
      beadId: card.beadId,
      herdrTarget: card.herdrTarget,
      syncState,
      isTargetOwner: ownerSet.has(card),
      nowMs,
    });
  }
}

function matchesAnyAgentAddr(target, addrSet, seenCanonical, normAddr) {
  if (!target) return false;
  if (addrSet.has(target)) return true;
  const norm = normAddr ? normAddr(target) : null;
  if (norm?.ok && norm.canonical && seenCanonical.has(norm.canonical)) return true;
  for (const candidate of addrSet) {
    if (matchesLocalNormalizedAddr(target, candidate)) return true;
  }
  return false;
}

function resolveEffectiveFocusedAgentAddr(focusedInfo, liveAgents, addrSet, allTerminals, seenCanonical, normAddr) {
  const raw = String(focusedInfo?.agent || focusedInfo?.terminal || "").trim();
  if (raw) {
    if (!matchesAnyAgentAddr(raw, addrSet, seenCanonical, normAddr) && isRoomShellFocusAddr(raw, allTerminals)) {
      return String(shared(SHARED_KEYS.SELECTED_TERMINAL) || "").trim();
    }
    return raw;
  }
  return (liveAgents || []).find((a) => a?.focused)?.address || "";
}

function buildTerminalCardIndexes(state, preindexed = {}) {
  const idCtx = preindexed?.idCtx !== undefined ? preindexed.idCtx : getIdentityContext(state);
  const beadByIdMap = preindexed?.beadById instanceof Map ? preindexed.beadById : null;
  const beadsById = beadByIdMap ? null : indexBy(state?.beads, (b) => b.id);
  const profilesBySlug = preindexed?.profilesBySlug || indexBy(state?.agentProfiles, (p) => p.slug);
  const runsById = preindexed?.runsById || indexBy(state?.runs, (r) => r.id);
  const runsByTerminal = preindexed?.runsByTerminal || buildRunsByTerminal(state?.runs);
  const assignmentsByBead = preindexed?.assignmentsByBead || indexAssignmentsByBead(state);
  const assignmentsByTerminal = preindexed?.assignmentsByTerminal || indexAssignmentsByTerminal(state);
  return {
    state,
    idCtx,
    beadByIdMap,
    beadsById,
    profilesBySlug,
    runsById,
    runsByTerminal,
    assignmentsByBead,
    assignmentsByTerminal,
  };
}

function resolveCardRunMatch(labels, canonicalAddress, canonicalMachine, eff) {
  const isValidRunForCard = (r) =>
    Boolean(
      r &&
      r.identity_state !== "unresolved" &&
      isCanonicalMachine(r.machine) &&
      (!canonicalMachine || r.machine === canonicalMachine) &&
      (!r.terminal || !canonicalAddress || r.terminal === canonicalAddress),
    );
  const labelRun = labels["team.run"] ? eff.runsById[labels["team.run"]] : null;
  const run = isValidRunForCard(labelRun)
    ? labelRun
    : (canonicalAddress && isValidRunForCard(eff.runsByTerminal[canonicalAddress]) ? eff.runsByTerminal[canonicalAddress] : null);
  const unresolvedRun =
    labelRun &&
    (labelRun.identity_state === "unresolved" ||
      !isCanonicalMachine(labelRun.machine) ||
      (labelRun.terminal && !isCanonicalTerminal(labelRun.terminal)))
      ? labelRun
      : null;
  return { run, unresolvedRun };
}

function resolveCardDisplayTarget(cardMeta, indexes, opts) {
  if (opts.resolveDisplayName) {
    const resolved = resolveTerminalHerdrTargetAndName({
      ...cardMeta,
      fallbackName: cardMeta.term?.program?.name || cardMeta.address,
      liveAgents: opts.liveAgents || [],
      syncState: opts.syncState || null,
    });
    return {
      herdrTarget: resolved.herdrTarget,
      displayName: resolved.displayName,
      status: statusMeta({}, cardMeta.oscStatus, cardMeta.runStatus, cardMeta.statusExtra),
    };
  }
  return {
    herdrTarget: resolveHerdrLabelTarget({
      address: cardMeta.address,
      canonicalAddress: cardMeta.canonicalAddress,
      agentEntry: cardMeta.agentEntry,
      term: cardMeta.term,
      spaceIndex: indexes.spaceIndex,
    }),
    displayName: "",
    status: null,
  };
}

export function buildTerminalCard(term, agentEntry, indexes = {}, opts = {}) {
  const state = indexes.state || opts.state || {};
  const eff = indexes.runsById ? indexes : buildTerminalCardIndexes(state, indexes);
  const idCtx = eff.idCtx;
  const address = String(opts.address || term?.address || agentEntry?.address || "").trim();
  const normAddr = typeof indexes.normAddr === "function"
    ? indexes.normAddr(address)
    : (idCtx ? normalizeTerminalAddress(address, idCtx) : null);
  const canonicalAddress = normAddr?.ok ? normAddr.canonical : (isCanonicalTerminal(address) ? address : "");
  const canonicalMachine = normAddr?.ok
    ? normAddr.machine
    : (canonicalAddress ? canonicalAddress.slice(0, canonicalAddress.indexOf("/")) : "");

  const labels = term?.labels || {};
  const { run, unresolvedRun } = resolveCardRunMatch(labels, canonicalAddress, canonicalMachine, eff);
  const termAssignment = canonicalAddress ? (eff.assignmentsByTerminal[canonicalAddress] || null) : null;
  const agentSlug = labels["team.agent"] || run?.agent || term?.program?.key || agentEntry?.app || "";
  const profile = (agentSlug && eff.profilesBySlug[agentSlug]) || null;
  const beadId = labels["team.bead"] || run?.bead_id || termAssignment?.bead_id || "";
  const beadByIdMap = eff.beadByIdMap || (eff.beadById instanceof Map ? eff.beadById : null);
  const bead = (beadId && (beadByIdMap ? beadByIdMap.get(beadId) : eff.beadsById?.[beadId])) || null;
  const assignment = beadId ? (eff.assignmentsByBead[beadId] || termAssignment) : termAssignment;
  const machine = canonicalMachine
    ? machineDisplayLabel(canonicalMachine, idCtx)
    : (address.includes("/") ? address.split("/")[0] : "local");
  const rawOscStatus = normalizeStatus(agentEntry?.status) || normalizeStatus(term?.status) || "idle";
  const runStatus = effectiveLiveRunStatus(run, bead, true);
  const defaultRole = opts.defaultRole || "Agent";
  const role = profile?.role || labels["team.role"] || (labels["team.run"] ? "Worker" : (term?.program?.name || defaultRole));
  const model = profile?.model || labels["team.model"] || "";
  const thinking = profile?.thinking || labels["team.thinking"] || "";
  const harness = profile?.harness || labels["team.harness"] || term?.program?.key || agentEntry?.app || "";
  const turn = term?.turn ?? run?.last_turn ?? 0;
  const startedAt = String(run?.started_at || term?.started_at || term?.created_at || "").trim();
  const cwd = term?.cwd || run?.worktree || "";
  const project = labels["team.project"] || run?.project || "";
  const isFocused = opts.isFocused !== undefined
    ? Boolean(opts.isFocused)
    : Boolean(
        (opts.focusedCanonical && canonicalAddress && opts.focusedCanonical === canonicalAddress) ||
        (opts.focusedAddr && matchesLocalNormalizedAddr(opts.focusedAddr, address)),
      );
  const roleFlags = buildAgentCardRoleFlags(labels, profile, agentSlug, run, idCtx, canonicalMachine);
  const activity = resolveTerminalActivity(state, canonicalAddress || term || address);
  const bgShellReport = rawOscStatus === "working" ? parseBgShellReport(term) : null;
  const finishedTempRun = isFinishedTempRun(runStatus, roleFlags.isPersistent);
  const oscStatus = bgShellReport ? "done" : rawOscStatus;
  const directSubagentCount = activity.subagents;
  const bgJobCount = bgShellReport
    ? (finishedTempRun ? 0 : Math.max(activity.bg_jobs, bgShellReport.count))
    : activity.bg_jobs;
  const beadOpen = Boolean(
    beadId &&
    (assignment
      ? (assignment.column !== "Done" && assignment.column !== "Awaiting merge")
      : isBeadIncompleteOpen(bead)),
  );
  const directSummary = bgShellReport
    ? (activity.summary
      ? (activity.summary.includes(bgShellReport.msg) ? activity.summary : `${activity.summary}; ${bgShellReport.msg}`)
      : bgShellReport.msg)
    : activity.summary;
  const statusExtra = {
    subagentCount: directSubagentCount,
    bgJobCount,
    beadOpen,
    activitySummary: directSummary,
  };
  const layoutMeta = extractLayoutMeta(agentEntry, term, null);
  const termUsageMap =
    state?.terminalUsage && typeof state.terminalUsage === "object" && !Array.isArray(state.terminalUsage)
      ? state.terminalUsage
      : null;
  const runUsage =
    run?.usage && typeof run.usage === "object" && !Array.isArray(run.usage) ? run.usage : null;
  const budget = computeAgentBudget(
    {
      turn,
      run,
      term,
      startedAt,
      usage:
        runUsage ||
        (canonicalAddress && termUsageMap && Object.hasOwn(termUsageMap, canonicalAddress)
          ? termUsageMap[canonicalAddress]
          : null) ||
        (address && termUsageMap && Object.hasOwn(termUsageMap, address) ? termUsageMap[address] : null) ||
        null,
    },
    {
      state,
      ...(indexes.budgetThresholds ? { resolvedThresholds: indexes.budgetThresholds } : {}),
      ...(indexes.budgetNowMs ? { nowMs: indexes.budgetNowMs } : {}),
    },
  );
  const { herdrTarget, displayName, status } = resolveCardDisplayTarget(
    { address, canonicalAddress, labels, profile, term, agentEntry, agentSlug, beadId, idCtx, oscStatus, runStatus, statusExtra },
    indexes,
    opts,
  );

  return {
    address, canonicalAddress, canonicalMachine, machine, labels, herdrTarget,
    run, unresolvedRun, runStatus, agentSlug, profile, displayName,
    role, model, thinking, harness, oscStatus, beadId, bead, assignment,
    turn, startedAt, budget, cwd, project, ...roleFlags,
    activity, directSubagentCount, subagentCount: directSubagentCount, bgJobCount, beadOpen,
    directActivitySummary: directSummary, activitySummary: directSummary,
    childActiveCount: 0, childBlockedCount: 0, statusExtra, status,
    seq: agentEntry?.seq ?? 0, agentIndex: opts.agentIndex ?? null,
    ...layoutMeta, focused: isFocused, program: agentEntry?.program || term?.program || null,
  };
}

function indexLiveAgentsAndTerms(liveAgents, allTerminals, idCtx, normAddrCached, prebuiltTermsByCanonical = null) {
  const agentsByAddr = {};
  const agentIndexByAddr = {};
  const agentsByCanonical = {};
  const agentIndexByCanonical = {};
  for (let i = 0; i < (liveAgents || []).length; i += 1) {
    const a = liveAgents[i];
    const addr = String(a?.address || "").trim();
    if (!addr) continue;
    if (!agentsByAddr[addr]) {
      agentsByAddr[addr] = a;
      agentIndexByAddr[addr] = i;
    }
    if (idCtx) {
      const norm = normAddrCached(addr);
      if (norm?.ok && norm.canonical && !agentsByCanonical[norm.canonical]) {
        agentsByCanonical[norm.canonical] = a;
        agentIndexByCanonical[norm.canonical] = i;
      }
    }
  }
  const termsByAddr = indexBy(allTerminals, (x) => x.address);
  let termsByCanonical;
  if (prebuiltTermsByCanonical instanceof Map) {
    termsByCanonical = prebuiltTermsByCanonical;
  } else {
    termsByCanonical = new Map();
    if (idCtx) {
      for (const t of allTerminals || []) {
        const addr = String(t?.address || "").trim();
        if (!addr) continue;
        const norm = normAddrCached(addr);
        if (!norm?.ok || !norm.canonical) continue;
        const prev = termsByCanonical.get(norm.canonical);
        if (!prev || (prev.state !== "live" && t.state === "live")) {
          termsByCanonical.set(norm.canonical, t);
        }
      }
    }
  }
  return { agentsByAddr, agentIndexByAddr, agentsByCanonical, agentIndexByCanonical, termsByAddr, termsByCanonical };
}

export function collectAgentCards(state, liveAgents, allTerminals, focusedInfo, opts = {}) {
  if (globalThis.__HERDR_PERF_COUNTERS__) {
    globalThis.__HERDR_PERF_COUNTERS__.collectAgentCards =
      (globalThis.__HERDR_PERF_COUNTERS__.collectAgentCards || 0) + 1;
  }
  const preindexed = opts || {};
  const cardIndexes = buildTerminalCardIndexes(state, preindexed);
  const idCtx = cardIndexes.idCtx;
  const spaceIndex = opts?.spaceIndex || buildHerdrSpaceIndex(
    opts?.spaces !== undefined
      ? (opts.spaces || [])
      : ((typeof spaces === "function" ? spaces() : []) || []),
    opts?.panes !== undefined
      ? (opts.panes || [])
      : ((typeof panes === "function" ? panes() : []) || []),
    liveAgents,
    idCtx,
  );
  const syncState = opts?.syncState || null;
  const normCache = new Map();
  const normAddrCached = (raw) => {
    const clean = String(raw || "").trim();
    if (!clean || !idCtx) return null;
    const hit = normCache.get(clean);
    if (hit !== undefined) return hit;
    const res = normalizeTerminalAddress(clean, idCtx);
    normCache.set(clean, res);
    return res;
  };
  const {
    agentsByAddr,
    agentIndexByAddr,
    agentsByCanonical,
    agentIndexByCanonical,
    termsByAddr,
    termsByCanonical,
  } = indexLiveAgentsAndTerms(liveAgents, allTerminals, idCtx, normAddrCached, opts?.termsByCanonical || null);

  const addrSet = new Set();
  const seenCanonical = new Set();
  const addEntryAddr = (rawAddr) => {
    const clean = String(rawAddr || "").trim();
    if (!clean) return;
    if (idCtx) {
      const norm = normAddrCached(clean);
      if (norm?.ok && norm.canonical) {
        if (seenCanonical.has(norm.canonical)) return;
        seenCanonical.add(norm.canonical);
        const preferred = termsByCanonical.get(norm.canonical)?.address || clean;
        addrSet.add(preferred);
        return;
      }
    }
    addrSet.add(clean);
  };

  for (const term of allTerminals || []) {
    if (!term?.address || term.state !== "live") continue;
    if (isShepherdTerminal(term)) continue;
    const labels = term.labels || {};
    if (labels["team.shell"] === "1") continue;
    const isTeamWorker = Boolean(labels["team.run"] || labels["team.agent"] || labels["team.bead"]);
    const isAgent = Boolean(term.program?.agent) || isTeamWorker || (Boolean(term.status) && !term.program?.shell);
    if (isAgent) addEntryAddr(term.address);
  }
  for (const a of liveAgents || []) {
    if (!a?.address || isShepherdTerminal(a)) continue;
    const aNorm = idCtx ? normAddrCached(a.address) : null;
    const aTerm = termsByAddr[a.address] || (aNorm?.ok && aNorm.canonical ? termsByCanonical.get(aNorm.canonical) : null) || null;
    if (aTerm && (isShepherdTerminal(aTerm) || aTerm.labels?.["team.shell"] === "1" || aTerm.state === "finished")) {
      continue;
    }
    addEntryAddr(a.address);
  }

  const focusedAddr = resolveEffectiveFocusedAgentAddr(
    focusedInfo,
    liveAgents,
    addrSet,
    allTerminals,
    seenCanonical,
    normAddrCached,
  );
  const focusedNorm = focusedAddr && idCtx ? normAddrCached(focusedAddr) : null;
  const focusedCanonical = focusedNorm?.ok ? focusedNorm.canonical : "";
  const budgetThresholds = resolveBudgetThresholds(state);
  const budgetNowMs = Date.now();
  const buildIndexes = {
    ...cardIndexes,
    normAddr: normAddrCached,
    spaceIndex,
    budgetThresholds,
    budgetNowMs,
  };
  const cards = [];
  const termRefs = [];
  const agentEntryRefs = [];

  for (const address of addrSet) {
    const normAddr = idCtx ? normAddrCached(address) : null;
    const canonicalAddress = normAddr?.ok ? normAddr.canonical : (isCanonicalTerminal(address) ? address : "");
    let agentEntry = agentsByAddr[address] || null;
    let agentIndex = agentEntry ? agentIndexByAddr[address] : null;
    if (!agentEntry && canonicalAddress) {
      agentEntry = agentsByCanonical[canonicalAddress] || null;
      agentIndex = agentEntry ? agentIndexByCanonical[canonicalAddress] : null;
    }
    const term = termsByAddr[address] || (canonicalAddress ? termsByCanonical.get(canonicalAddress) : null) || null;
    if (isShepherdTerminal(term) || isShepherdTerminal(agentEntry)) continue;
    if (term?.labels?.["team.shell"] === "1") continue;
    cards.push(
      buildTerminalCard(term, agentEntry, buildIndexes, {
        address,
        agentIndex,
        focusedAddr,
        focusedCanonical,
        defaultRole: "Agent",
      }),
    );
    termRefs.push(term);
    agentEntryRefs.push(agentEntry);
  }

  applySyncedDisplayNames(cards, termRefs, agentEntryRefs, syncState, budgetNowMs);
  applyFlockRollup(cards);
  return cards;
}

export function buildTargetFromCard(card) {
  if (!card) return null;
  const run = card.run || card.unresolvedRun || null;
  const labels = card.labels || {};
  const rawParent = String(
    card.parentTerminal ||
    (!card.isLead ? (labels["team.parent"] || run?.lead_addr || "") : ""),
  ).trim();
  const parentAddr = rawParent && rawParent !== "human" && rawParent !== card.address ? rawParent : "";
  const parentCanonical = !card.isLead ? String(card.parentCanonical || "").trim() : "";
  const isOrphanedLead = Boolean(card.isOrphanedLead);
  return {
    address: card.address || "",
    canonicalAddress: card.canonicalAddress || "",
    displayName: card.displayName || card.address || "",
    agentSlug: card.agentSlug || "",
    role: card.role || card.profile?.role || labels["team.role"] || "",
    hasExplicitAgent: Boolean(labels["team.agent"] || run?.agent || card.profile),
    isTemp: Boolean(labels["team.temp"] === "1" || run?.is_temp === true),
    bypassPermissions: Boolean(card.bypassPermissions ?? (labels["team.bypass"] === "1" || run?.bypass_permissions)),
    beadId: isOrphanedLead ? "" : (card.beadId || ""),
    runId: isOrphanedLead ? "" : (run?.id || labels["team.run"] || ""),
    run: isOrphanedLead ? null : run,
    unresolvedRun: card.unresolvedRun || null,
    isLead: Boolean(card.isLead),
    isOrphanedLead,
    isShepherd: Boolean(card.isShepherd || labels["team.shepherd"] === "1"),
    orphanedExitCode: card.orphanedExitCode ?? null,
    parentAddr,
    parentCanonical,
    machine: card.machine || "",
    project: card.project || "",
    repo: card.repo || card.run?.repo || card.cwd || "",
    cwd: card.cwd || card.run?.worktree || card.run?.repo || "",
    oscStatus: card.oscStatus || "",
    runStatus: card.runStatus || "",
    harness: card.harness || "",
    model: card.model || "",
    thinking: card.thinking || "",
  };
}

export function partitionBulkTargets(targets, state = null, allTerms = []) {
  const list = Array.isArray(targets) ? targets : [];
  const idCtx = getIdentityContext(state);
  const runs = Array.isArray(state?.runs) ? state.runs : [];
  const runsById = indexBy(runs, (r) => r?.id);
  const resolved = [];
  const excluded = [];

  for (let i = 0; i < list.length; i += 1) {
    const target = list[i];
    if (!target || typeof target !== "object") {
      excluded.push({
        target,
        name: `Target ${i + 1}`,
        address: "",
        reason: "Invalid target entry",
      });
      continue;
    }

    const rawAddr = String(target.address || "").trim();
    const name = String(target.displayName || rawAddr || `Target ${i + 1}`).trim();

    if (!rawAddr) {
      excluded.push({
        target,
        name,
        address: "",
        reason: "Missing terminal address",
      });
      continue;
    }

    if (target.unresolved || target.identity_state === "unresolved") {
      const reasons = formatRepairReasons(target);
      excluded.push({
        target,
        name,
        address: rawAddr,
        reason: reasons ? `Unresolved target identity (${reasons})` : "Unresolved target identity",
      });
      continue;
    }

    const linkedRun =
      target.unresolvedRun ||
      (target.run && typeof target.run === "object" ? target.run : null) ||
      (target.runId ? runsById[target.runId] : null) ||
      null;

    if (linkedRun) {
      if (linkedRun.identity_state === "unresolved") {
        const reasons = formatRepairReasons(linkedRun);
        excluded.push({
          target,
          name,
          address: rawAddr,
          reason: reasons ? `Unresolved run identity (${reasons})` : "Unresolved run identity",
        });
        continue;
      }
      if (linkedRun.machine && !isCanonicalMachine(linkedRun.machine)) {
        excluded.push({
          target,
          name,
          address: rawAddr,
          reason: `Unresolved run machine '${linkedRun.machine}'`,
        });
        continue;
      }
      if (linkedRun.terminal && !isCanonicalTerminal(linkedRun.terminal)) {
        excluded.push({
          target,
          name,
          address: rawAddr,
          reason: `Unresolved run terminal '${linkedRun.terminal}'`,
        });
        continue;
      }
    }

    if (state?.identityStatus === "unavailable") {
      excluded.push({
        target,
        name,
        address: rawAddr,
        reason: state?.identityError || "Desktop identity is unavailable",
      });
      continue;
    }

    if (idCtx) {
      const norm = normalizeTerminalAddress(rawAddr, idCtx);
      if (!norm.ok || norm.isSentinel) {
        excluded.push({
          target,
          name,
          address: rawAddr,
          reason: norm.error || `Unresolved terminal address '${rawAddr}'`,
        });
        continue;
      }
      const route = routeForCanonicalTerminal(norm.canonical, idCtx, allTerms);
      if (!route.ok) {
        excluded.push({
          target,
          name,
          address: rawAddr,
          reason: route.error || `Machine ${norm.machine} is unreachable`,
        });
        continue;
      }
      const isCanon = isCanonicalTerminal(rawAddr);
      resolved.push({
        target,
        name,
        address: rawAddr,
        canonicalAddress: norm.canonical,
        hcTarget: isCanon ? route.hcTarget : rawAddr,
        uiAddress: isCanon ? (route.uiAddress || rawAddr) : rawAddr,
        isLocal: norm.isLocal,
      });
    } else {
      const isLocal = !rawAddr.includes("/") || rawAddr.startsWith("local/");
      resolved.push({
        target,
        name,
        address: rawAddr,
        canonicalAddress: String(target.canonicalAddress || ""),
        hcTarget: rawAddr,
        uiAddress: rawAddr,
        isLocal,
      });
    }
  }

  return { resolved, excluded };
}
