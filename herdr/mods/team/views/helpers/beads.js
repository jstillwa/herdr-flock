// Bead classification, run-indexing, and count helpers for the Herdr Team mod.

import { SENTINELS } from "../../constants.js";
import { isShellTerminal } from "../shells/data.js";
import { collectAttentionItems } from "./attention.js";
import {
  buildReviewOwnershipContext,
  isLeadAddressLive,
  operatorMustActOnReview,
  operatorMustActOnWaitingParent,
  resolveBeadOwnership,
} from "./review_ownership.js";
import {
  isCanonicalTerminal,
  normalizeTerminalAddress,
  parseCanonicalTerminal,
} from "./queue.js";

export * from "./attention.js";
export {
  buildReviewOwnershipContext,
  isLeadAddressLive,
  operatorMustActOnReview,
  operatorMustActOnWaitingParent,
  resolveBeadOwnership,
};

export const BOARD_COLUMNS = [
  "Done",
  "Needs You",
  "Awaiting merge",
  "In Progress",
  "Ready",
  "Backlog / Blocked by deps",
];

const NEEDS_HUMAN_LABELS = new Set(["stage:needs-human", "needs-human"]);
const FAILED_LABELS = new Set(["stage:failed", "failed"]);
const REVIEW_LABELS = new Set(["stage:review", "review"]);
const NEEDS_YOU_RUN_STATUSES = new Set(["launch_stalled", "exited_unreported"]);
const ACTIVE_RUN_STATUSES = new Set([
  "starting",
  "running",
  "launch_stalled",
  "exited_unreported",
]);

export function hasNeedsHumanLabel(labels) {
  return Array.isArray(labels) && labels.some((l) => NEEDS_HUMAN_LABELS.has(l));
}

export function hasFailedLabel(labels) {
  return Array.isArray(labels) && labels.some((l) => FAILED_LABELS.has(l));
}

export function hasReviewLabel(labels) {
  return Array.isArray(labels) && labels.some((l) => REVIEW_LABELS.has(l));
}

export function hasNeedsYouLabel(labels) {
  return hasNeedsHumanLabel(labels) || hasFailedLabel(labels);
}

export function runTimestamp(run) {
  return String(run?.started_at || run?.updated_at || "");
}

export function runUpdatedTimestamp(run) {
  return String(run?.updated_at || run?.started_at || "");
}

export function isRunningStatus(status) {
  return status === "starting" || status === "running";
}

export function isNewerRun(candidate, prev) {
  const candRunning = isRunningStatus(candidate?.status);
  const prevRunning = isRunningStatus(prev?.status);
  if (candRunning !== prevRunning) return candRunning;
  if (candRunning && prevRunning && candidate.status !== prev.status) {
    return candidate.status === "running";
  }
  const candTs = runTimestamp(candidate);
  const prevTs = runTimestamp(prev);
  if (candTs !== prevTs) return candTs > prevTs;
  return runUpdatedTimestamp(candidate) > runUpdatedTimestamp(prev);
}

export function isBeadArchived(bead) {
  return Boolean(Array.isArray(bead?.labels) && bead.labels.includes("archived"));
}

export function classifyBead(bead, readyIds, activeRun = null) {
  const status = bead?.status || "";
  const labels = Array.isArray(bead?.labels) ? bead.labels : [];
  if (status === "closed") return "Done";
  const runBlocked = Boolean(activeRun && NEEDS_YOU_RUN_STATUSES.has(activeRun.status));
  if (status === "blocked" || hasNeedsYouLabel(labels) || runBlocked) return "Needs You";
  if (activeRun && isRunningStatus(activeRun.status)) return "In Progress";
  if (hasReviewLabel(labels)) return "Awaiting merge";
  if (status === "in_progress") return "In Progress";
  const isReady = readyIds instanceof Set
    ? readyIds.has(bead?.id)
    : Array.isArray(readyIds) && readyIds.includes(bead?.id);
  if (isReady) return "Ready";
  return "Backlog / Blocked by deps";
}

export function indexAssignmentsByBead(state) {
  const byBead = {};
  for (const row of state?.assignments || []) {
    if (row && row.bead_id) byBead[row.bead_id] = row;
  }
  return byBead;
}

export function indexAssignmentsByTerminal(state) {
  const byTerm = {};
  for (const row of state?.assignments || []) {
    const term = String(row?.terminal || "").trim();
    if (!term) continue;
    const prev = byTerm[term];
    if (!prev) {
      byTerm[term] = row;
      continue;
    }
    const prevLive = Boolean(prev.terminal_live && prev.column !== "Done");
    const currLive = Boolean(row.terminal_live && row.column !== "Done");
    if (currLive && !prevLive) {
      byTerm[term] = row;
    } else if (currLive === prevLive && prev.column === "Done" && row.column !== "Done") {
      byTerm[term] = row;
    }
  }
  return byTerm;
}

export function partitionBeads(beads, readyIds, runsByBead = null, assignmentsByBead = null) {
  if (globalThis.__HERDR_PERF_COUNTERS__) {
    globalThis.__HERDR_PERF_COUNTERS__.partitionBeads =
      (globalThis.__HERDR_PERF_COUNTERS__.partitionBeads || 0) + 1;
  }
  const cols = {};
  for (const c of BOARD_COLUMNS) cols[c] = [];
  const getRun = (id) => {
    if (!runsByBead || !id) return null;
    if (runsByBead instanceof Map) return runsByBead.get(id) ?? null;
    return runsByBead[id] ?? null;
  };
  const getCol = (bead) => {
    const assignedCol = bead?.id && assignmentsByBead ? assignmentsByBead[bead.id]?.column : null;
    if (assignedCol && Object.prototype.hasOwnProperty.call(cols, assignedCol)) {
      return assignedCol;
    }
    return classifyBead(bead, readyIds, getRun(bead?.id));
  };
  for (const bead of beads || []) {
    const col = getCol(bead);
    cols[col].push(bead);
  }
  return cols;
}

export function indexLatestHandoffsByBead(handoffs) {
  const latest = {};
  for (const h of handoffs || []) {
    const bid = h?.bead_id;
    if (!bid) continue;
    const prev = latest[bid];
    if (!prev || String(h.created_at || "") > String(prev.created_at || "")) {
      latest[bid] = h;
    }
  }
  return latest;
}

export function indexLatestMergeQueueByBead(mergeQueue) {
  const latest = {};
  for (const item of mergeQueue || []) {
    const bid = item?.bead_id;
    if (!bid) continue;
    const prev = latest[bid];
    if (!prev || String(item.created_at || "") > String(prev.created_at || "")) {
      latest[bid] = item;
    }
  }
  return latest;
}

export function formatMergeQueueStatusLabel(item) {
  if (!item) return "";
  const st = String(item.status || "queued");
  const phase = String(item.phase || st);
  if (st === "processing" && phase && phase !== st) return `MQ: ${phase}`;
  if (st === "bounced" && item.error_code) return `MQ: bounced (${item.error_code})`;
  return `MQ: ${st}`;
}

export function isVerificationPassing(handoff) {
  const v = handoff?.verification;
  return Boolean(v && typeof v.cmd === "string" && v.cmd.trim() && v.exit_code === 0);
}

export function indexLatestRunsByBead(runs) {
  const latest = {};
  for (const run of runs || []) {
    const bid = run?.bead_id;
    if (!bid) continue;
    const prev = latest[bid];
    if (!prev || isNewerRun(run, prev)) {
      latest[bid] = run;
    }
  }
  return latest;
}

export function indexActiveRunsByBead(runs) {
  const latest = indexLatestRunsByBead(runs);
  const byBead = {};
  for (const [bid, run] of Object.entries(latest)) {
    if (ACTIVE_RUN_STATUSES.has(run.status)) {
      byBead[bid] = run;
    }
  }
  return byBead;
}

export function isBeadIncompleteOpen(bead) {
  return Boolean(
    bead &&
    bead.status !== "closed" &&
    !hasReviewLabel(bead.labels),
  );
}

export function isQuestionOpen(q) {
  return Boolean(q && (q.status === "open" || q.status === "pending"));
}

export function indexOpenChildrenByParent(allBeads) {
  if (globalThis.__HERDR_PERF_COUNTERS__) {
    globalThis.__HERDR_PERF_COUNTERS__.indexOpenChildrenByParent =
      (globalThis.__HERDR_PERF_COUNTERS__.indexOpenChildrenByParent || 0) + 1;
  }
  const byParent = new Map();
  const list = Array.isArray(allBeads) ? allBeads : [];
  const addChild = (pid, child) => {
    if (!pid || pid === String(child.id)) return;
    let arr = byParent.get(pid);
    if (!arr) {
      arr = [];
      byParent.set(pid, arr);
    }
    if (arr[arr.length - 1] !== child) {
      arr.push(child);
    }
  };
  for (const c of list) {
    if (!c?.id || c.status === "closed") continue;
    const cid = String(c.id);
    const parentRef = c.parent_id || c.parent;
    if (parentRef) addChild(String(parentRef), c);
    let dot = cid.indexOf(".");
    while (dot >= 0) {
      addChild(cid.slice(0, dot), c);
      dot = cid.indexOf(".", dot + 1);
    }
  }
  for (const arr of byParent.values()) {
    if (arr.length > 1) {
      arr.sort((a, b) => String(a.id).localeCompare(String(b.id)));
    }
  }
  return byParent;
}

export function findOpenChildren(bead, allBeads) {
  if (globalThis.__HERDR_PERF_COUNTERS__) {
    globalThis.__HERDR_PERF_COUNTERS__.findOpenChildren =
      (globalThis.__HERDR_PERF_COUNTERS__.findOpenChildren || 0) + 1;
  }
  if (!bead || !bead.id) return [];
  const parentId = String(bead.id);
  const prefix = `${parentId}.`;
  const list = Array.isArray(allBeads) ? allBeads : [];
  return list
    .filter((c) => {
      if (!c?.id || c.id === parentId || c.status === "closed") return false;
      return c.parent_id === parentId || c.parent === parentId || String(c.id).startsWith(prefix);
    })
    .sort((a, b) => String(a.id).localeCompare(String(b.id)));
}

export function hasOpenChildren(bead, allBeads) {
  if (globalThis.__HERDR_PERF_COUNTERS__) {
    globalThis.__HERDR_PERF_COUNTERS__.hasOpenChildren =
      (globalThis.__HERDR_PERF_COUNTERS__.hasOpenChildren || 0) + 1;
  }
  if (!bead || !bead.id) return false;
  const parentId = String(bead.id);
  const prefix = `${parentId}.`;
  const list = Array.isArray(allBeads) ? allBeads : [];
  return list.some((c) => {
    if (!c?.id || c.id === parentId || c.status === "closed") return false;
    return c.parent_id === parentId || c.parent === parentId || String(c.id).startsWith(prefix);
  });
}

export function beadProjectSlug(bead) {
  const labels = Array.isArray(bead?.labels) ? bead.labels : [];
  for (const lbl of labels) {
    if (typeof lbl === "string" && lbl.startsWith("project:")) {
      return lbl.slice("project:".length);
    }
  }
  return "";
}

export function computeCounts(state, liveAgents, allTerminals, precomputedAttention = null) {
  const allBeads = Array.isArray(state?.beads) ? state.beads : [];
  const openBeads = allBeads.filter((b) => b.status !== "closed").length;
  const activeRuns = (state?.runs || []).filter((r) => r.status === "starting" || r.status === "running").length;
  const rawAttention = Array.isArray(precomputedAttention)
    ? precomputedAttention
    : collectAttentionItems(state, liveAgents, allTerminals);
  const attentionItems = rawAttention.filter((item) => item?.audience !== "fleet");
  const heldWebhooks = attentionItems.filter((item) => item.kind === "webhook").length;
  const liveShellCount = (allTerminals || []).filter((term) => isShellTerminal(term)).length;

  return {
    openBeads,
    activeRuns,
    heldWebhooks,
    liveShellCount,
    askMe: attentionItems.length,
  };
}

export function beadMatchesProject(bead, project) {
  if (!project || project === SENTINELS.FILTER_ALL) return true;
  const labels = Array.isArray(bead?.labels) ? bead.labels : [];
  return labels.includes(`project:${project}`);
}

export function resolveWaitsOnLabel(run, opts = {}) {
  const rawLead = String(run?.lead_addr || "").trim();
  if (!rawLead || rawLead === "human") return "you";

  const idCtx = opts?.idCtx || null;
  const terms = Array.isArray(opts?.terms) ? opts.terms : [];
  const termsByCanonical = opts?.termsByCanonical instanceof Map ? opts.termsByCanonical : null;
  const runs = Array.isArray(opts?.runs) ? opts.runs : [];
  const runsByTerminal = opts?.runsByTerminal && typeof opts.runsByTerminal === "object" ? opts.runsByTerminal : null;
  let profilesBySlug = opts?.profilesBySlug && typeof opts.profilesBySlug === "object" ? opts.profilesBySlug : null;
  if (!profilesBySlug) {
    profilesBySlug = {};
    for (const p of Array.isArray(opts?.agentProfiles) ? opts.agentProfiles : []) {
      if (p?.slug) profilesBySlug[p.slug] = p;
    }
  }

  const norm = idCtx ? normalizeTerminalAddress(rawLead, idCtx) : null;
  const canonLead = norm?.ok && norm.canonical
    ? norm.canonical
    : (isCanonicalTerminal(rawLead) ? rawLead : "");

  const matchesAddr = (candidate) => {
    const clean = String(candidate || "").trim();
    if (!clean) return false;
    if (clean === rawLead || (canonLead && clean === canonLead)) return true;
    if (idCtx && canonLead) {
      const candNorm = normalizeTerminalAddress(clean, idCtx);
      if (candNorm.ok && candNorm.canonical === canonLead) return true;
    }
    return false;
  };

  if (termsByCanonical && canonLead) {
    const term = termsByCanonical.get(canonLead) || null;
    if (term) {
      const title = String(term.labels?.["team.title"] || "").trim();
      if (title) return title;
      const slug = String(term.labels?.["team.agent"] || "").trim();
      if (slug) return profilesBySlug[slug]?.display_name || slug;
    }
  } else {
    for (const term of terms) {
      if (!matchesAddr(term?.address)) continue;
      const title = String(term?.labels?.["team.title"] || "").trim();
      if (title) return title;
      const slug = String(term?.labels?.["team.agent"] || "").trim();
      if (slug) return profilesBySlug[slug]?.display_name || slug;
    }
  }

  let matchedRun = (runsByTerminal && canonLead ? runsByTerminal[canonLead] : null) || null;
  if (!matchedRun && !runsByTerminal) {
    for (const r of runs) {
      if (!r || !matchesAddr(r.terminal)) continue;
      const isActive = r.status === "running" || r.status === "starting";
      if (!matchedRun || (isActive && matchedRun.status !== "running" && matchedRun.status !== "starting")) {
        matchedRun = r;
      }
    }
  }
  if (matchedRun?.agent) {
    return profilesBySlug[matchedRun.agent]?.display_name || matchedRun.agent;
  }

  if (norm?.ok && norm.uiAddress) return norm.uiAddress;
  if (isCanonicalTerminal(rawLead)) {
    const [mach, termId] = parseCanonicalTerminal(rawLead);
    if (idCtx) {
      if (mach === idCtx.ownMachine) return termId;
      const alias = idCtx.machineToAlias?.[mach];
      if (alias) return `${alias}/${termId}`;
    }
    return termId;
  }
  if (rawLead.startsWith("local/")) return rawLead.slice(6) || "you";
  return rawLead;
}

export function formatPriority(p) {
  if (p === undefined || p === null || p === "") return "P2";
  const n = Number(p);
  if (Number.isNaN(n)) return String(p);
  return `P${n}`;
}

export function priorityColor(t, p) {
  const n = p === undefined || p === null || p === "" ? 2 : Number(p);
  if (n <= 0) return t.blocked;
  if (n === 1) return t.ansi3 || t.working;
  if (n === 2) return t.accent;
  if (n === 3) return t.muted;
  return t.dim;
}
