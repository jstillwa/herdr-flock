// Revision-keyed FleetIndexes builder and signature helpers for render-frame reuse.

import { panes, shared, spaces } from "herdr";
import { SHARED_KEYS, SENTINELS } from "../../constants.js";
import { collectProjects } from "./preflight.js";
import { countLiveShells } from "../shells/data.js";
import { indexBy, buildRunsByTerminal, collectAgentCards } from "./cards.js";
import {
  beadMatchesProject,
  indexActiveRunsByBead,
  indexAssignmentsByBead,
  indexAssignmentsByTerminal,
  indexLatestHandoffsByBead,
  indexLatestMergeQueueByBead,
  indexLatestRunsByBead,
  indexOpenChildrenByParent,
  isBeadArchived,
  partitionBeads,
} from "./beads.js";
import { buildHerdrSpaceIndex } from "./window_labels_targets.js";
import {
  computeBeadDependentsCountMap,
} from "./attention.js";
import {
  collectAttentionItems,
  sortRunsActiveFirst,
} from "./attention_collect.js";
import { buildReviewOwnershipContext } from "./review_ownership.js";
import { buildHandoffInFlightIndex } from "./timeline.js";
import {
  getIdentityContext,
  isCanonicalTerminal,
  normalizeTerminalAddress,
} from "./queue.js";

import { compactSigText } from "./fleet_indexes_sig.js";
export { computeTerminalsSignature } from "./fleet_indexes_sig.js";

const MAX_BOARD_PARTITION_CACHE = 4;
const MAX_ATTENTION_ITEMS_CACHE = 2;

function setBoundedMap(map, key, value, maxSize) {
  if (map.has(key)) {
    map.delete(key);
  } else {
    while (map.size >= maxSize) {
      map.delete(map.keys().next().value);
    }
  }
  map.set(key, value);
}

function sameArrayShallow(a, b) {
  if (a === b) return true;
  const la = Array.isArray(a) ? a.length : 0;
  const lb = Array.isArray(b) ? b.length : 0;
  if (la !== lb) return false;
  for (let i = 0; i < la; i += 1) {
    if (a[i] !== b[i]) return false;
  }
  return true;
}

function sameObjectShallow(a, b) {
  if (a === b) return true;
  if (!a && !b) return true;
  const objA = a && typeof a === "object" ? a : {};
  const objB = b && typeof b === "object" ? b : {};
  const keysA = Object.keys(objA);
  const keysB = Object.keys(objB);
  if (keysA.length !== keysB.length) return false;
  for (let i = 0; i < keysA.length; i += 1) {
    const k = keysA[i];
    if (!Object.prototype.hasOwnProperty.call(objB, k) || objA[k] !== objB[k]) return false;
  }
  return true;
}

function snapshotUsageMap(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const out = Object.create(null);
  const keys = Object.keys(raw);
  for (let i = 0; i < keys.length; i += 1) {
    const k = keys[i];
    const v = raw[k];
    out[k] = v && typeof v === "object" && !Array.isArray(v) ? { ...v } : v;
  }
  return out;
}

function sameUsageMap(a, ref) {
  if (!a && !ref) return true;
  const objA = a && typeof a === "object" && !Array.isArray(a) ? a : {};
  const objB = ref && typeof ref === "object" ? ref : {};
  const keysA = Object.keys(objA);
  const keysB = Object.keys(objB);
  if (keysA.length !== keysB.length) return false;
  for (let i = 0; i < keysA.length; i += 1) {
    const k = keysA[i];
    if (!Object.hasOwn(objB, k)) return false;
    const va = objA[k];
    const vb = objB[k];
    if (va && typeof va === "object" && !Array.isArray(va) && vb && typeof vb === "object" && !Array.isArray(vb)) {
      if (!sameObjectShallow(va, vb)) return false;
    } else if (va !== vb) {
      return false;
    }
  }
  return true;
}

const UNSAFE_KEYS = new Set(["__proto__", "constructor", "prototype", "toString", "valueOf", "hasOwnProperty"]);

function pickStringMap(raw) {
  const out = {};
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return out;
  for (const k of Object.keys(raw)) {
    if (!UNSAFE_KEYS.has(k) && typeof raw[k] === "string") out[k] = raw[k];
  }
  return out;
}

function snapshotAckWatermarks(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  return {
    working_osc_by_term: pickStringMap(raw.working_osc_by_term),
    posted_by_from: pickStringMap(raw.posted_by_from),
  };
}

function sameAckWatermarks(a, ref) {
  const normA = a && typeof a === "object" && !Array.isArray(a) ? a : null;
  if (!normA && !ref) return true;
  if (!normA || !ref) return false;
  return (
    sameObjectShallow(normA.working_osc_by_term, ref.working_osc_by_term) &&
    sameObjectShallow(normA.posted_by_from, ref.posted_by_from)
  );
}

function sameSetShallow(a, b) {
  if (a === b) return true;
  if (!a && !b) return true;
  const sa = a instanceof Set ? a : new Set(Array.isArray(a) ? a : []);
  const sb = b instanceof Set ? b : new Set(Array.isArray(b) ? b : []);
  if (sa.size !== sb.size) return false;
  for (const v of sa) {
    if (!sb.has(v)) return false;
  }
  return true;
}

function captureArrayEdge(arr) {
  if (!Array.isArray(arr) || arr.length === 0) return [0, undefined, undefined];
  return [arr.length, arr[0], arr[arr.length - 1]];
}

function sameArrayRef(a, ref, edge) {
  if (a === ref) {
    if (!Array.isArray(a)) return true;
    const len = a.length;
    if (len !== edge[0]) return false;
    return len === 0 || (a[0] === edge[1] && a[len - 1] === edge[2]);
  }
  return sameArrayShallow(a, ref);
}

function sameSetRef(a, ref, size) {
  if (a === ref) {
    if (a instanceof Set) return a.size === size;
    if (Array.isArray(a)) return a.length === size;
    return true;
  }
  return sameSetShallow(a, ref);
}

export function captureFleetStateRefs(state) {
  const s = state || {};
  const readyIds = s.readyIds instanceof Set || Array.isArray(s.readyIds) ? s.readyIds : null;
  const optPrompts = s._optimisticPrompts instanceof Set ? s._optimisticPrompts : null;
  return {
    beads: Array.isArray(s.beads) ? s.beads : null,
    beadsEdge: captureArrayEdge(s.beads),
    readyIds,
    readyIdsSize: readyIds instanceof Set ? readyIds.size : (Array.isArray(readyIds) ? readyIds.length : 0),
    runs: Array.isArray(s.runs) ? s.runs : null,
    runsEdge: captureArrayEdge(s.runs),
    assignments: Array.isArray(s.assignments) ? s.assignments : null,
    assignmentsEdge: captureArrayEdge(s.assignments),
    messages: Array.isArray(s.messages) ? s.messages : null,
    messagesEdge: captureArrayEdge(s.messages),
    questions: Array.isArray(s.questions) ? s.questions : null,
    questionsEdge: captureArrayEdge(s.questions),
    webhooks: Array.isArray(s.webhooks) ? s.webhooks : null,
    webhooksEdge: captureArrayEdge(s.webhooks),
    webhookEvents: Array.isArray(s.webhookEvents) ? s.webhookEvents : null,
    webhookEventsEdge: captureArrayEdge(s.webhookEvents),
    chains: Array.isArray(s.chains) ? s.chains : null,
    chainsEdge: captureArrayEdge(s.chains),
    chainRuns: Array.isArray(s.chainRuns) ? s.chainRuns : null,
    chainRunsEdge: captureArrayEdge(s.chainRuns),
    copilotProposals: Array.isArray(s.copilotProposals) ? s.copilotProposals : null,
    copilotProposalsEdge: captureArrayEdge(s.copilotProposals),
    handoffs: Array.isArray(s.handoffs) ? s.handoffs : null,
    handoffsEdge: captureArrayEdge(s.handoffs),
    mergeQueue: Array.isArray(s.mergeQueue) ? s.mergeQueue : null,
    mergeQueueEdge: captureArrayEdge(s.mergeQueue),
    runEventsHead: captureArrayEdge(s.runEvents),
    teams: Array.isArray(s.teams) ? s.teams : null,
    teamsEdge: captureArrayEdge(s.teams),
    agentProfiles: Array.isArray(s.agentProfiles) ? s.agentProfiles : null,
    agentProfilesEdge: captureArrayEdge(s.agentProfiles),
    terminalActivity: s.terminalActivity && typeof s.terminalActivity === "object" ? { ...s.terminalActivity } : null,
    terminalUsage: snapshotUsageMap(s.terminalUsage),
    attentionItems: Array.isArray(s.attentionItems) ? s.attentionItems : null,
    attentionItemsEdge: captureArrayEdge(s.attentionItems),
    identityContext: s.identityContext,
    identityStatus: s.identityStatus,
    hubFeatures: Array.isArray(s.hubFeatures) ? s.hubFeatures : null,
    hubFeaturesEdge: captureArrayEdge(s.hubFeatures),
    ackWatermarks: snapshotAckWatermarks(s.ackWatermarks),
    budgetConfig: s.config?.budget && typeof s.config.budget === "object" ? s.config.budget : null,
    launchFailures: Array.isArray(s.launchFailures) ? s.launchFailures : null,
    launchFailuresEdge: captureArrayEdge(s.launchFailures),
    optimisticPrompts: optPrompts,
    optimisticPromptsSize: optPrompts ? optPrompts.size : 0,
  };
}

export function sameFleetStateRefs(state, refs) {
  if (!refs) return false;
  const s = state || {};
  const re = Array.isArray(s.runEvents) ? s.runEvents : [];
  return (
    s.identityContext === refs.identityContext &&
    s.identityStatus === refs.identityStatus &&
    re.length === refs.runEventsHead[0] &&
    (re.length === 0 || (re[0] === refs.runEventsHead[1] && re[re.length - 1] === refs.runEventsHead[2])) &&
    sameSetRef(s._optimisticPrompts, refs.optimisticPrompts, refs.optimisticPromptsSize) &&
    sameArrayRef(s.beads, refs.beads, refs.beadsEdge) &&
    sameSetRef(s.readyIds, refs.readyIds, refs.readyIdsSize) &&
    sameArrayRef(s.runs, refs.runs, refs.runsEdge) &&
    sameArrayRef(s.assignments, refs.assignments, refs.assignmentsEdge) &&
    sameArrayRef(s.messages, refs.messages, refs.messagesEdge) &&
    sameArrayRef(s.questions, refs.questions, refs.questionsEdge) &&
    sameArrayRef(s.webhooks, refs.webhooks, refs.webhooksEdge) &&
    sameArrayRef(s.webhookEvents, refs.webhookEvents, refs.webhookEventsEdge) &&
    sameArrayRef(s.chains, refs.chains, refs.chainsEdge) &&
    sameArrayRef(s.chainRuns, refs.chainRuns, refs.chainRunsEdge) &&
    sameArrayRef(s.copilotProposals, refs.copilotProposals, refs.copilotProposalsEdge) &&
    sameArrayRef(s.handoffs, refs.handoffs, refs.handoffsEdge) &&
    sameArrayRef(s.mergeQueue, refs.mergeQueue, refs.mergeQueueEdge) &&
    sameArrayRef(s.teams, refs.teams, refs.teamsEdge) &&
    sameArrayRef(s.agentProfiles, refs.agentProfiles, refs.agentProfilesEdge) &&
    sameObjectShallow(s.terminalActivity, refs.terminalActivity) &&
    sameUsageMap(s.terminalUsage, refs.terminalUsage) &&
    sameArrayRef(s.attentionItems, refs.attentionItems, refs.attentionItemsEdge) &&
    sameArrayRef(s.hubFeatures, refs.hubFeatures, refs.hubFeaturesEdge) &&
    sameAckWatermarks(s.ackWatermarks, refs.ackWatermarks) &&
    sameObjectShallow(s.config?.budget, refs.budgetConfig) &&
    sameArrayRef(s.launchFailures, refs.launchFailures, refs.launchFailuresEdge)
  );
}

function setAddrEntry(map, addr, value, idCtx, overwrite = false) {
  const clean = String(addr || "").trim();
  if (!clean) return;
  if (overwrite || !map[clean]) map[clean] = value;
  if (idCtx && !isCanonicalTerminal(clean)) {
    const norm = normalizeTerminalAddress(clean, idCtx);
    if (norm.ok && norm.canonical && (overwrite || !map[norm.canonical])) {
      map[norm.canonical] = value;
    }
  }
}

function buildBaseAddrIndexes(activeRunsFirst, profilesBySlug, idCtx) {
  const addrProject = Object.create(null);
  const addrInfo = Object.create(null);
  addrInfo.human = { slug: "human", displayName: "You", project: "" };
  const resolveDisplayName = (slug, fallback = "") => {
    const clean = String(slug || "").trim();
    if (!clean) return fallback;
    if (clean === "human") return "You";
    return profilesBySlug[clean]?.display_name || clean;
  };
  for (let i = 0; i < activeRunsFirst.length; i += 1) {
    const r = activeRunsFirst[i];
    if (r?.identity_state === "unresolved") continue;
    const termAddr = String(r?.terminal || "").trim();
    if (!termAddr || !isCanonicalTerminal(termAddr)) continue;
    const proj = String(r?.project || "").trim();
    if (proj) setAddrEntry(addrProject, termAddr, proj, idCtx, false);
    const slug = String(r?.agent || "").trim();
    if (slug) {
      setAddrEntry(addrInfo, termAddr, {
        slug,
        displayName: resolveDisplayName(slug, slug),
        project: proj,
      }, idCtx, false);
    }
  }
  return { addrProject, addrInfo, resolveDisplayName };
}

function buildAddrIndexes(allTerms, baseAddrProject, baseAddrInfo, resolveDisplayName, idCtx) {
  const addrProject = Object.create(baseAddrProject);
  const addrInfo = Object.create(baseAddrInfo);
  for (let i = 0; i < allTerms.length; i += 1) {
    const term = allTerms[i];
    const addr = String(term?.address || "").trim();
    if (!addr) continue;
    const labels = term?.labels || {};
    const slug = String(labels["team.agent"] || "").trim();
    const titleLabel = String(labels["team.title"] || "").trim();
    const proj = String(labels["team.project"] || "").trim();
    const termName = String(term?.name || "").trim();
    if (proj) setAddrEntry(addrProject, addr, proj, idCtx, false);
    const displayName = titleLabel || (slug ? resolveDisplayName(slug, slug) : "") || termName || "";
    if (!slug && !displayName && !proj) continue;
    const norm = idCtx ? normalizeTerminalAddress(addr, idCtx) : null;
    const existing = addrInfo[addr] || (norm?.ok ? addrInfo[norm.canonical] : null) || null;
    setAddrEntry(addrInfo, addr, {
      slug: slug || existing?.slug || "",
      displayName: displayName || existing?.displayName || addr,
      project: proj || existing?.project || "",
    }, idCtx, Boolean(titleLabel || slug));
  }
  return { addrProject, addrInfo };
}

function mergeTerminalProjects(baseProjects, baseProjectsSet, allTerms) {
  if (!allTerms || allTerms.length === 0) return baseProjects;
  let extra = null;
  let extraSet = null;
  for (let i = 0; i < allTerms.length; i += 1) {
    const raw = allTerms[i]?.labels?.["team.project"];
    if (!raw) continue;
    const s = String(raw).trim();
    if (!s || s === "global" || s === SENTINELS.FILTER_ALL) continue;
    if (baseProjectsSet.has(s)) continue;
    if (!extra) {
      extra = [...baseProjects];
      extraSet = new Set();
    }
    if (!extraSet.has(s)) {
      extraSet.add(s);
      extra.push(s);
    }
  }
  return extra ? extra.sort() : baseProjects;
}

export function buildStaticFleetIndexes(state) {
  if (globalThis.__HERDR_PERF_COUNTERS__) {
    globalThis.__HERDR_PERF_COUNTERS__.buildStaticFleetIndexes =
      (globalThis.__HERDR_PERF_COUNTERS__.buildStaticFleetIndexes || 0) + 1;
  }
  const allBeads = Array.isArray(state?.beads) ? state.beads : [];
  const allRuns = Array.isArray(state?.runs) ? state.runs : [];
  const idCtx = getIdentityContext(state);

  const openChildrenByParent = indexOpenChildrenByParent(allBeads);
  const beadById = new Map();
  const closedBeadIds = new Set();
  const skippedParentBeadIds = new Set();
  let openBeadsCount = 0;
  for (let i = 0; i < allBeads.length; i += 1) {
    const b = allBeads[i];
    if (!b) continue;
    if (b.status !== "closed") openBeadsCount += 1;
    if (!b.id) continue;
    beadById.set(b.id, b);
    if (b.status === "closed") {
      closedBeadIds.add(b.id);
    } else if (openChildrenByParent.has(String(b.id))) {
      skippedParentBeadIds.add(b.id);
    }
  }

  let activeRunsCount = 0;
  for (let i = 0; i < allRuns.length; i += 1) {
    const r = allRuns[i];
    if (r && (r.status === "starting" || r.status === "running")) {
      activeRunsCount += 1;
    }
  }

  const runsById = indexBy(allRuns, (r) => r.id);
  const runsByBead = indexActiveRunsByBead(allRuns);
  const latestRunsByBead = indexLatestRunsByBead(allRuns);
  const runsByTerminal = buildRunsByTerminal(allRuns);
  const activeRunsFirst = sortRunsActiveFirst(allRuns);
  const assignmentsByBead = indexAssignmentsByBead(state);
  const assignmentsByTerminal = indexAssignmentsByTerminal(state);
  const profilesBySlug = indexBy(state?.agentProfiles, (p) => p.slug);

  const {
    addrProject: baseAddrProject,
    addrInfo: baseAddrInfo,
    resolveDisplayName,
  } = buildBaseAddrIndexes(activeRunsFirst, profilesBySlug, idCtx);
  const baseProjects = collectProjects(state, []);
  const baseProjectsSet = new Set(baseProjects);

  return {
    allBeads,
    idCtx,
    openChildrenByParent,
    beadById,
    closedBeadIds,
    skippedParentBeadIds,
    openBeadsCount,
    activeRunsCount,
    runsById,
    runsByBead,
    latestRunsByBead,
    runsByTerminal,
    activeRunsFirst,
    assignmentsByBead,
    assignmentsByTerminal,
    profilesBySlug,
    resolveDisplayName,
    baseAddrProject,
    baseAddrInfo,
    baseProjects,
    baseProjectsSet,
    _handoffInFlightIndex: null,
    _depCounts: null,
    _beadsByIdObj: null,
    _latestHandoffsByBead: null,
    _latestMqByBead: null,
    _reviewCtxCache: null,
    _attentionItemsCache: new Map(),
    _boardPartitionCache: new Map(),
  };
}

function indexTerminalsByCanonical(allTerms, idCtx) {
  const map = new Map();
  if (!idCtx) return map;
  for (let i = 0; i < allTerms.length; i += 1) {
    const term = allTerms[i];
    const addr = String(term?.address || "").trim();
    if (!addr) continue;
    const norm = normalizeTerminalAddress(addr, idCtx);
    if (!norm.ok || !norm.canonical) continue;
    const prev = map.get(norm.canonical);
    if (!prev || (prev.state !== "live" && term.state === "live")) {
      map.set(norm.canonical, term);
    }
  }
  return map;
}

function getOrComputeBoardPartition(staticIdx, state, selectedProject, showArchived) {
  const cleanProj = String(selectedProject || SENTINELS.FILTER_ALL).trim() || SENTINELS.FILTER_ALL;
  const cacheKey = `${cleanProj}\0${showArchived ? 1 : 0}`;
  const hit = staticIdx._boardPartitionCache.get(cacheKey);
  if (hit) return hit;
  const { allBeads, runsByBead, assignmentsByBead } = staticIdx;
  const projectBeads = cleanProj === SENTINELS.FILTER_ALL
    ? allBeads
    : allBeads.filter((b) => beadMatchesProject(b, cleanProj));
  let archivedDoneCount = 0;
  const visibleProjectBeads = showArchived ? projectBeads : [];
  for (let i = 0; i < projectBeads.length; i += 1) {
    const b = projectBeads[i];
    const isArchDone = Boolean(b?.status === "closed" && isBeadArchived(b));
    if (isArchDone) archivedDoneCount += 1;
    else if (!showArchived) visibleProjectBeads.push(b);
  }
  const rawCols = partitionBeads(visibleProjectBeads, state?.readyIds, runsByBead, assignmentsByBead);
  const doneSorted = [...(rawCols["Done"] || [])].sort((a, b) => {
    const ta = String(a?.updated_at || a?.closed_at || "");
    const tb = String(b?.updated_at || b?.closed_at || "");
    return tb < ta ? -1 : (tb > ta ? 1 : 0);
  });
  const activeDoneIds = [];
  for (let i = 0; i < doneSorted.length; i += 1) {
    const b = doneSorted[i];
    if (b?.id && !isBeadArchived(b)) activeDoneIds.push(b.id);
  }
  const entry = {
    projectBeads,
    archivedDoneCount,
    visibleProjectBeads,
    rawCols,
    doneSorted,
    activeDoneIds,
  };
  setBoundedMap(staticIdx._boardPartitionCache, cacheKey, entry, MAX_BOARD_PARTITION_CACHE);
  return entry;
}

function applyNamedCardDisplayNames(cards, addrInfo) {
  for (let i = 0; i < cards.length; i += 1) {
    const card = cards[i];
    if (!card || !card.displayName) continue;
    const titleLabel = String(card.labels?.["team.title"] || "").trim();
    if (titleLabel || !card.herdrTarget?.named || !card.herdrTarget?.name) continue;
    const keys = [card.address, card.canonicalAddress].filter(Boolean);
    for (let j = 0; j < keys.length; j += 1) {
      const k = keys[j];
      const existing = addrInfo[k];
      addrInfo[k] = {
        slug: card.agentSlug || existing?.slug || "",
        displayName: card.displayName,
        project: card.project || existing?.project || "",
      };
    }
  }
}

function computeReviewTermSig(allTerms) {
  let out = String(allTerms.length);
  for (let i = 0; i < allTerms.length; i += 1) {
    const t = allTerms[i];
    if (!t?.address) continue;
    const lb = t.labels;
    out += "\x1d" + t.address + "\x1e" + (t.state || "") + "\x1e" + (t.machine || "") +
      (lb ? "\x1e" + (lb["team.lead"] || "") + "\x1e" + (lb["team.agent"] || "") + "\x1e" + (lb["team.project"] || "") + "\x1e" + (lb["team.parent"] || "") : "");
  }
  return out;
}

function computeBlockedPromptSig(allTerms, cards) {
  let out = "";
  for (let i = 0; i < cards.length; i += 1) {
    const c = cards[i];
    if (!c || (c.oscStatus !== "blocked" && c.oscStatus !== "error")) continue;
    out += "\x1d" + c.address + "\x1e" + c.oscStatus + "\x1e" + (c.beadId || "") + "\x1e" + (c.project || "");
  }
  for (let i = 0; i < allTerms.length; i += 1) {
    const t = allTerms[i];
    if (!t || t.state !== "live") continue;
    const rep = t.report && typeof t.report === "object" ? t.report : (t.status && typeof t.status === "object" ? t.status : null);
    if (!rep && t.status !== "blocked" && t.status !== "error") continue;
    out += "\x1dR\x1e" + (t.address || "") + "\x1e" + (rep ? (rep.state || "") + ":" + (rep.kind || "") + ":" + compactSigText(rep.msg) : String(t.status));
  }
  return out;
}

function getOrComputeReviewCtx(staticIdx, state, allTerms, reviewTermSig) {
  const hit = staticIdx._reviewCtxCache;
  if (hit && hit.sig === reviewTermSig) return hit.ctx;
  const ctx = buildReviewOwnershipContext(state, allTerms, {
    idCtx: staticIdx.idCtx,
    beadById: staticIdx.beadById,
    latestRunsByBead: staticIdx.latestRunsByBead,
    assignmentsByBead: staticIdx.assignmentsByBead,
    openChildrenByParent: staticIdx.openChildrenByParent,
  });
  staticIdx._reviewCtxCache = { sig: reviewTermSig, ctx };
  return ctx;
}

export function buildFleetIndexes(state, liveAgents, allTerminals, focusedInfo, opts = {}) {
  if (globalThis.__HERDR_PERF_COUNTERS__) {
    globalThis.__HERDR_PERF_COUNTERS__.buildFleetIndexes =
      (globalThis.__HERDR_PERF_COUNTERS__.buildFleetIndexes || 0) + 1;
  }
  const allTerms = Array.isArray(allTerminals) ? allTerminals : [];
  const allAgents = Array.isArray(liveAgents) ? liveAgents : [];
  const staticIdx = opts?.staticIndexes || buildStaticFleetIndexes(state);
  const { allBeads, idCtx, openChildrenByParent, beadById, closedBeadIds, skippedParentBeadIds, openBeadsCount, activeRunsCount, runsById, runsByBead, latestRunsByBead, runsByTerminal, activeRunsFirst, assignmentsByBead, assignmentsByTerminal, profilesBySlug, resolveDisplayName, baseAddrProject, baseAddrInfo, baseProjects, baseProjectsSet } = staticIdx;

  const { addrProject, addrInfo } = buildAddrIndexes(
    allTerms,
    baseAddrProject,
    baseAddrInfo,
    resolveDisplayName,
    idCtx,
  );

  const matchesProject = (project, beadId, explicitProject = "", addr = "") => {
    const cleanProj = String(project || "").trim();
    if (!cleanProj || cleanProj === SENTINELS.FILTER_ALL) return true;
    if (explicitProject) return explicitProject === cleanProj;
    if (beadId) {
      const b = beadById.get(beadId);
      if (b) return beadMatchesProject(b, cleanProj);
      const r = latestRunsByBead[beadId];
      return r?.project ? r.project === cleanProj : false;
    }
    const cleanAddr = String(addr || "").trim();
    if (cleanAddr) {
      let p = addrProject[cleanAddr];
      if (!p && idCtx && !isCanonicalTerminal(cleanAddr)) {
        const norm = normalizeTerminalAddress(cleanAddr, idCtx);
        if (norm.ok && norm.canonical) p = addrProject[norm.canonical];
      }
      if (p) return p === cleanProj;
    }
    return false;
  };

  const termsByCanonical = indexTerminalsByCanonical(allTerms, idCtx);
  const spacesList = opts?.spaces !== undefined ? (opts.spaces || []) : ((typeof spaces === "function" ? spaces() : []) || []);
  const panesList = opts?.panes !== undefined ? (opts.panes || []) : ((typeof panes === "function" ? panes() : []) || []);
  const spaceIndex = buildHerdrSpaceIndex(spacesList, panesList, allAgents, idCtx);

  const projects = mergeTerminalProjects(baseProjects, baseProjectsSet, allTerms);
  const cards = collectAgentCards(state, allAgents, allTerms, focusedInfo, {
    idCtx,
    beadById,
    profilesBySlug,
    runsById,
    runsByTerminal,
    assignmentsByBead,
    assignmentsByTerminal,
    spaceIndex,
    termsByCanonical,
    syncState: opts?.syncState || null,
  });
  applyNamedCardDisplayNames(cards, addrInfo);

  const indexes = {
    idCtx,
    beadById,
    closedBeadIds,
    openChildrenByParent,
    skippedParentBeadIds,
    openBeadsCount,
    activeRunsCount,
    liveShellCount: countLiveShells(allTerms),
    runsById,
    runsByBead,
    latestRunsByBead,
    runsByTerminal,
    activeRunsFirst,
    assignmentsByBead,
    assignmentsByTerminal,
    profilesBySlug,
    addrProject,
    addrInfo,
    resolveDisplayName,
    matchesProject,
    projects,
    cards,
    spacesList,
    panesList,
    spaceIndex,
    termsByCanonical,
    getLatestHandoffsByBead() {
      return (staticIdx._latestHandoffsByBead ??= indexLatestHandoffsByBead(state?.handoffs));
    },
    getLatestMergeQueueByBead() {
      return (staticIdx._latestMqByBead ??= indexLatestMergeQueueByBead(state?.mergeQueue));
    },
    getBoardPartition(selectedProject = SENTINELS.FILTER_ALL, showArchived = false) {
      return getOrComputeBoardPartition(staticIdx, state, selectedProject, showArchived);
    },
    _reviewTermSig: null,
    _blockedPromptSig: null,
    _reviewCtx: null,
    get reviewCtx() {
      if (!this._reviewCtx) {
        if (this._reviewTermSig === null) this._reviewTermSig = computeReviewTermSig(allTerms);
        this._reviewCtx = getOrComputeReviewCtx(staticIdx, state, allTerms, this._reviewTermSig);
      }
      return this._reviewCtx;
    },
    _attentionCache: new Map(),
    getBeadsByIdObj() {
      return (staticIdx._beadsByIdObj ??= Object.fromEntries(staticIdx.beadById));
    },
    getHandoffInFlightIndex() {
      return (staticIdx._handoffInFlightIndex ??= buildHandoffInFlightIndex(state));
    },
    getDepCounts() {
      return (staticIdx._depCounts ??= computeBeadDependentsCountMap(allBeads));
    },
    _getAttentionPartition(project = SENTINELS.FILTER_ALL) {
      const cleanProj = String(project || SENTINELS.FILTER_ALL).trim() || SENTINELS.FILTER_ALL;
      const rawDismissed = shared(SHARED_KEYS.DISMISSED_STALL_RUNS);
      const dismissedSig = Array.isArray(rawDismissed) && rawDismissed.length > 0 ? rawDismissed.map(String).join("\x1f") : "";
      const cacheKey = `${cleanProj}\0${dismissedSig}`;
      if (this._attentionCache.has(cacheKey)) return this._attentionCache.get(cacheKey);
      if (this._reviewTermSig === null) this._reviewTermSig = computeReviewTermSig(allTerms);
      if (this._blockedPromptSig === null) this._blockedPromptSig = computeBlockedPromptSig(allTerms, this.cards);
      const staticKey = `${cacheKey}\0${this._reviewTermSig}\0${this._blockedPromptSig}`;
      if (staticIdx._attentionItemsCache.has(staticKey)) {
        const cached = staticIdx._attentionItemsCache.get(staticKey);
        setBoundedMap(this._attentionCache, cacheKey, cached, MAX_ATTENTION_ITEMS_CACHE);
        return cached;
      }
      const all = collectAttentionItems(state, allAgents, allTerms, {
        project: cleanProj,
        focused: focusedInfo,
        cards: this.cards,
        openChildrenByParent: this.openChildrenByParent,
        reviewCtx: this.reviewCtx,
        fleetIndexes: this,
        includeFleet: true,
      });
      const partition = {
        all,
        human: all.filter((it) => it?.audience !== "fleet"),
        fleet: all.filter((it) => it?.audience === "fleet"),
      };
      setBoundedMap(staticIdx._attentionItemsCache, staticKey, partition, MAX_ATTENTION_ITEMS_CACHE);
      setBoundedMap(this._attentionCache, cacheKey, partition, MAX_ATTENTION_ITEMS_CACHE);
      return partition;
    },
    getAttentionItems(project = SENTINELS.FILTER_ALL) {
      return this._getAttentionPartition(project).human;
    },
    getFleetAttentionItems(project = SENTINELS.FILTER_ALL) {
      return this._getAttentionPartition(project).fleet;
    },
    getCounts(project = SENTINELS.FILTER_ALL) {
      const attentionItems = this.getAttentionItems(project);
      let heldWebhooks = 0;
      for (let i = 0; i < attentionItems.length; i += 1) {
        if (attentionItems[i]?.kind === "webhook") heldWebhooks += 1;
      }
      return {
        openBeads: this.openBeadsCount,
        activeRuns: this.activeRunsCount,
        liveShellCount: this.liveShellCount,
        heldWebhooks,
        askMe: attentionItems.length,
      };
    },
  };
  return indexes;
}

export function resolveFleetIndexes(view, state, liveAgents, allTerminals, focusedInfo) {
  if (view?.client && typeof view.client.getFleetIndexes === "function") {
    return view.client.getFleetIndexes(state, liveAgents, allTerminals, focusedInfo);
  }
  return buildFleetIndexes(state, liveAgents, allTerminals, focusedInfo, {
    syncState: view?.windowLabelSync || null,
  });
}
