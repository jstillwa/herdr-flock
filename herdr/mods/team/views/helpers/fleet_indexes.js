// Revision-keyed FleetIndexes builder and signature helpers for render-frame reuse.

import { panes, shared, spaces } from "herdr";
import { SHARED_KEYS, SENTINELS } from "../../constants.js";
import { collectProjects } from "./preflight.js";
import { normalizeStatus } from "./status.js";
import { countLiveShells } from "../shells/data.js";
import { indexBy, buildRunsByTerminal, collectAgentCards } from "./cards.js";
import {
  beadMatchesProject,
  indexActiveRunsByBead,
  indexAssignmentsByBead,
  indexAssignmentsByTerminal,
  indexLatestRunsByBead,
  indexOpenChildrenByParent,
} from "./beads.js";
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

function serializeLabels(labels) {
  if (!labels || typeof labels !== "object") return "";
  const keys = Object.keys(labels);
  if (keys.length === 0) return "";
  if (keys.length > 1) keys.sort();
  const parts = [];
  for (let i = 0; i < keys.length; i += 1) {
    const k = keys[i];
    parts.push(`${k}=${labels[k] ?? ""}`);
  }
  return parts.join("\x1f");
}

export function computeTerminalsSignature(liveAgents, allTerminals, focusedInfo) {
  const terms = Array.isArray(allTerminals) ? allTerminals : [];
  const agentsList = Array.isArray(liveAgents) ? liveAgents : [];
  const parts = [
    String(focusedInfo?.agent || ""),
    String(focusedInfo?.terminal || ""),
    String(shared(SHARED_KEYS.SELECTED_TERMINAL) || ""),
    String(shared(SHARED_KEYS.ROOM_ACTIVE_TERMINAL) || ""),
    String((shared(SHARED_KEYS.VIEW) || "room") === "room" ? "room" : "other"),
    String(terms.length),
    String(agentsList.length),
  ];
  for (let i = 0; i < terms.length; i += 1) {
    const term = terms[i];
    if (!term) {
      parts.push("");
      continue;
    }
    const rep = term.report && typeof term.report === "object"
      ? term.report
      : (term.status && typeof term.status === "object" ? term.status : null);
    parts.push([
      term.address || "",
      term.state || "",
      term.machine || "",
      normalizeStatus(term.status),
      rep ? `${rep.state || ""}:${rep.kind || ""}:${rep.msg || ""}` : "",
      term.name || "",
      term.cwd || "",
      term.turn ?? "",
      term.started_at || "",
      term.created_at || "",
      term.pinned ? "1" : "0",
      term.space_index ?? "",
      term.tab_index ?? "",
      term.pane_index ?? "",
      term.space || "",
      term.tab || "",
      term.pane || "",
      term.program?.agent ? "1" : "0",
      term.program?.shell ? "1" : "0",
      term.program?.key || "",
      term.program?.name || "",
      serializeLabels(term.labels),
    ].join("\x1e"));
  }
  for (let i = 0; i < agentsList.length; i += 1) {
    const a = agentsList[i];
    if (!a) {
      parts.push("");
      continue;
    }
    parts.push([
      a.address || "",
      normalizeStatus(a.status),
      a.focused ? "1" : "0",
      a.seq ?? "",
      a.pinned ? "1" : "0",
      a.space_index ?? "",
      a.tab_index ?? "",
      a.pane_index ?? "",
      a.space || "",
      a.tab || "",
      a.pane || "",
      a.space_name || "",
      a.title || "",
      a.app || "",
      a.program?.key || "",
      a.program?.name || "",
    ].join("\x1e"));
  }
  const spacesList = (typeof spaces === "function" ? spaces() : []) || [];
  parts.push(String(spacesList.length));
  for (let i = 0; i < spacesList.length; i += 1) {
    const sp = spacesList[i];
    if (!sp) {
      parts.push("");
      continue;
    }
    const tabs = Array.isArray(sp.tabs) ? sp.tabs : [];
    const tabParts = [];
    for (let j = 0; j < tabs.length; j += 1) {
      const tb = tabs[j];
      if (!tb) continue;
      tabParts.push(`${tb.id || ""}:${tb.named ? 1 : 0}:${tb.name || ""}`);
    }
    parts.push(`${sp.id || ""}:${sp.named ? 1 : 0}:${sp.name || ""}:${tabParts.join(",")}`);
  }
  const panesList = (typeof panes === "function" ? panes() : []) || [];
  parts.push(String(panesList.length));
  for (let i = 0; i < panesList.length; i += 1) {
    const p = panesList[i];
    if (!p?.terminal) continue;
    parts.push(`${p.terminal}:${p.tab || ""}`);
  }
  return parts.join("\x1d");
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
    runEventsHead: captureArrayEdge(s.runEvents),
    teams: Array.isArray(s.teams) ? s.teams : null,
    teamsEdge: captureArrayEdge(s.teams),
    agentProfiles: Array.isArray(s.agentProfiles) ? s.agentProfiles : null,
    agentProfilesEdge: captureArrayEdge(s.agentProfiles),
    terminalActivity: s.terminalActivity && typeof s.terminalActivity === "object" ? { ...s.terminalActivity } : null,
    attentionItems: Array.isArray(s.attentionItems) ? s.attentionItems : null,
    attentionItemsEdge: captureArrayEdge(s.attentionItems),
    identityContext: s.identityContext,
    identityStatus: s.identityStatus,
    hubFeatures: Array.isArray(s.hubFeatures) ? s.hubFeatures : null,
    hubFeaturesEdge: captureArrayEdge(s.hubFeatures),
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
    sameArrayRef(s.teams, refs.teams, refs.teamsEdge) &&
    sameArrayRef(s.agentProfiles, refs.agentProfiles, refs.agentProfilesEdge) &&
    sameObjectShallow(s.terminalActivity, refs.terminalActivity) &&
    sameArrayRef(s.attentionItems, refs.attentionItems, refs.attentionItemsEdge) &&
    sameArrayRef(s.hubFeatures, refs.hubFeatures, refs.hubFeaturesEdge) &&
    sameObjectShallow(s.config?.budget, refs.budgetConfig) &&
    sameArrayRef(s.launchFailures, refs.launchFailures, refs.launchFailuresEdge)
  );
}

function buildAddrIndexes(allTerms, activeRunsFirst, profilesBySlug, idCtx) {
  const addrProject = {};
  const addrInfo = { human: { slug: "human", displayName: "You", project: "" } };
  const resolveDisplayName = (slug, fallback = "") => {
    const clean = String(slug || "").trim();
    if (!clean) return fallback;
    if (clean === "human") return "You";
    return profilesBySlug[clean]?.display_name || clean;
  };
  const setAddrProject = (addr, proj) => {
    const cleanAddr = String(addr || "").trim();
    const cleanProj = String(proj || "").trim();
    if (!cleanAddr || !cleanProj) return;
    if (!addrProject[cleanAddr]) addrProject[cleanAddr] = cleanProj;
    if (idCtx && !isCanonicalTerminal(cleanAddr)) {
      const norm = normalizeTerminalAddress(cleanAddr, idCtx);
      if (norm.ok && norm.canonical && !addrProject[norm.canonical]) {
        addrProject[norm.canonical] = cleanProj;
      }
    }
  };
  const setAddrInfo = (addr, info, overwrite = false) => {
    const clean = String(addr || "").trim();
    if (!clean) return;
    if (overwrite || !addrInfo[clean]) addrInfo[clean] = info;
    if (idCtx && !isCanonicalTerminal(clean)) {
      const norm = normalizeTerminalAddress(clean, idCtx);
      if (norm.ok && norm.canonical && (overwrite || !addrInfo[norm.canonical])) {
        addrInfo[norm.canonical] = info;
      }
    }
  };

  for (const r of activeRunsFirst) {
    if (r?.identity_state === "unresolved") continue;
    const termAddr = String(r?.terminal || "").trim();
    if (!termAddr || !isCanonicalTerminal(termAddr)) continue;
    const proj = String(r?.project || "").trim();
    setAddrProject(termAddr, proj);
    const slug = String(r?.agent || "").trim();
    if (slug) {
      setAddrInfo(termAddr, {
        slug,
        displayName: resolveDisplayName(slug, slug),
        project: proj,
      });
    }
  }

  for (const term of allTerms) {
    const addr = String(term?.address || "").trim();
    if (!addr) continue;
    const labels = term?.labels || {};
    const slug = String(labels["team.agent"] || "").trim();
    const titleLabel = String(labels["team.title"] || "").trim();
    const proj = String(labels["team.project"] || "").trim();
    const termName = String(term?.name || "").trim();
    setAddrProject(addr, proj);
    const displayName = titleLabel || (slug ? resolveDisplayName(slug, slug) : "") || termName || "";
    if (!slug && !displayName && !proj) continue;
    const norm = idCtx ? normalizeTerminalAddress(addr, idCtx) : null;
    const existing = addrInfo[addr] || (norm?.ok ? addrInfo[norm.canonical] : null) || null;
    setAddrInfo(addr, {
      slug: slug || existing?.slug || "",
      displayName: displayName || existing?.displayName || addr,
      project: proj || existing?.project || "",
    }, Boolean(titleLabel || slug));
  }

  return { addrProject, addrInfo, resolveDisplayName };
}

export function buildFleetIndexes(state, liveAgents, allTerminals, focusedInfo, opts = {}) {
  if (globalThis.__HERDR_PERF_COUNTERS__) {
    globalThis.__HERDR_PERF_COUNTERS__.buildFleetIndexes =
      (globalThis.__HERDR_PERF_COUNTERS__.buildFleetIndexes || 0) + 1;
  }
  const allBeads = Array.isArray(state?.beads) ? state.beads : [];
  const allRuns = Array.isArray(state?.runs) ? state.runs : [];
  const allTerms = Array.isArray(allTerminals) ? allTerminals : [];
  const allAgents = Array.isArray(liveAgents) ? liveAgents : [];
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

  const { addrProject, addrInfo, resolveDisplayName } = buildAddrIndexes(
    allTerms,
    activeRunsFirst,
    profilesBySlug,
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

  const projects = collectProjects(state, allTerms);
  const cards = collectAgentCards(state, allAgents, allTerms, focusedInfo, {
    idCtx,
    beadById,
    profilesBySlug,
    runsById,
    runsByTerminal,
    assignmentsByBead,
    assignmentsByTerminal,
    syncState: opts?.syncState || null,
  });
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
  const reviewCtx = buildReviewOwnershipContext(state, allTerms, {
    idCtx,
    beadById,
    latestRunsByBead,
    assignmentsByBead,
    openChildrenByParent,
  });

  const indexes = {
    idCtx,
    beadById,
    closedBeadIds,
    openChildrenByParent,
    skippedParentBeadIds,
    openBeadsCount, activeRunsCount, liveShellCount: countLiveShells(allTerms),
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
    reviewCtx,
    _handoffInFlightIndex: null,
    _depCounts: null,
    _beadsByIdObj: null,
    _attentionCache: new Map(),
    getBeadsByIdObj() {
      if (!this._beadsByIdObj) {
        this._beadsByIdObj = Object.fromEntries(this.beadById);
      }
      return this._beadsByIdObj;
    },
    getHandoffInFlightIndex() {
      if (!this._handoffInFlightIndex) {
        this._handoffInFlightIndex = buildHandoffInFlightIndex(state);
      }
      return this._handoffInFlightIndex;
    },
    getDepCounts() {
      if (!this._depCounts) {
        this._depCounts = computeBeadDependentsCountMap(allBeads);
      }
      return this._depCounts;
    },
    getAttentionItems(project = SENTINELS.FILTER_ALL) {
      const cleanProj = String(project || SENTINELS.FILTER_ALL).trim() || SENTINELS.FILTER_ALL;
      const rawDismissed = shared(SHARED_KEYS.DISMISSED_STALL_RUNS);
      const dismissedSig = Array.isArray(rawDismissed) && rawDismissed.length > 0
        ? rawDismissed.map(String).join("\x1f")
        : "";
      const cacheKey = `${cleanProj}\0${dismissedSig}`;
      if (this._attentionCache.has(cacheKey)) {
        return this._attentionCache.get(cacheKey);
      }
      const items = collectAttentionItems(state, allAgents, allTerms, {
        project: cleanProj,
        focused: focusedInfo,
        cards: this.cards,
        openChildrenByParent: this.openChildrenByParent,
        reviewCtx: this.reviewCtx,
        fleetIndexes: this,
      });
      this._attentionCache.set(cacheKey, items);
      return items;
    },
    getCounts(project = SENTINELS.FILTER_ALL) {
      const attentionItems = this.getAttentionItems(project);
      let heldWebhooks = 0;
      for (let i = 0; i < attentionItems.length; i += 1) {
        if (attentionItems[i]?.kind === "webhook") heldWebhooks += 1;
      }
      return {
        openBeads: this.openBeadsCount, activeRuns: this.activeRunsCount,
        liveShellCount: this.liveShellCount, heldWebhooks, askMe: attentionItems.length,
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
