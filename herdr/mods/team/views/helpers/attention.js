// Attention Queue ranking, categorization, snooze filtering, and evidence summary helpers.

import { shared } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { isCanonicalTerminal, normalizeTerminalAddress } from "./queue.js";
import { parseTsMs, formatAttentionAge } from "./time.js";

export { formatAttentionAge };
export {
  collectAttentionItems,
  sortRunsActiveFirst,
  buildAddrProjectIndex,
  createProjectMatcher,
} from "./attention_collect.js";

export const ATTENTION_FILTERS = Object.freeze([
  Object.freeze({ id: "all", label: "Needs Human" }),
  Object.freeze({ id: "decide", label: "Decide" }),
  Object.freeze({ id: "review", label: "Review" }),
  Object.freeze({ id: "broken", label: "Broken" }),
  Object.freeze({ id: "fleet", label: "Fleet" }),
]);

export function computeBeadDependentsCountMap(allBeads) {
  if (globalThis.__HERDR_PERF_COUNTERS__) {
    globalThis.__HERDR_PERF_COUNTERS__.computeBeadDependentsCountMap =
      (globalThis.__HERDR_PERF_COUNTERS__.computeBeadDependentsCountMap || 0) + 1;
  }
  const counts = new Map();
  const sets = new Map();
  const list = Array.isArray(allBeads) ? allBeads : [];
  const addDep = (targetId, depId) => {
    const t = String(targetId || "").trim();
    const d = String(depId || "").trim();
    if (!t || !d || t === d) return;
    let set = sets.get(t);
    if (!set) {
      set = new Set();
      sets.set(t, set);
    }
    set.add(d);
  };

  for (const b of list) {
    if (!b?.id) continue;
    const bid = String(b.id).trim();
    if (Array.isArray(b.dependents)) {
      for (const dep of b.dependents) {
        const issue = dep?.issue && typeof dep.issue === "object" ? dep.issue : dep;
        const depId = String(issue?.id || dep?.issue_id || "").trim();
        const st = String(issue?.status || dep?.status || "").trim();
        if (depId && st !== "closed") addDep(bid, depId);
      }
    }
    if (b.status === "closed") continue;
    const parentRef = b.parent_id || b.parent;
    if (parentRef) addDep(parentRef, bid);
    const dotIdx = bid.lastIndexOf(".");
    if (dotIdx > 0) addDep(bid.slice(0, dotIdx), bid);
    if (Array.isArray(b.dependencies)) {
      for (const dep of b.dependencies) {
        const target = dep?.depends_on_id || dep?.issue?.id || dep?.id;
        if (target) addDep(target, bid);
      }
    }
    if (Array.isArray(b.blocked_by)) {
      for (const target of b.blocked_by) addDep(target, bid);
    }
  }

  for (const b of list) {
    if (!b?.id) continue;
    const bid = String(b.id).trim();
    const setLen = sets.get(bid)?.size || 0;
    const rawCount = Number(b.dependent_count);
    const n = Number.isFinite(rawCount) && rawCount > setLen ? rawCount : setLen;
    if (n > 0) counts.set(bid, n);
  }
  for (const [bid, set] of sets.entries()) {
    if (!counts.has(bid) && set.size > 0) counts.set(bid, set.size);
  }
  return counts;
}

export function attentionCategory(item) {
  if (!item) return "decide";
  if (item.kind === "review_bead") return "review";
  if (
    item.kind === "launch_failure" ||
    item.kind === "stalled_run" ||
    item.kind === "stalled_agent_queue" ||
    item.kind === "failed_message" ||
    item.kind === "chain_escalation" ||
    item.kind === "copilot_triage" ||
    (item.kind === "needs_you_bead" && Boolean(item.isFailed))
  ) {
    return "broken";
  }
  if (item.kind === "prompt") {
    const p = item.promptItem;
    const isErr = p?.oscStatus === "error" || p?.prompt?.kind === "error";
    const hasOpts = Array.isArray(p?.prompt?.options) && p.prompt.options.length > 0;
    if (isErr && !hasOpts) return "broken";
    return "decide";
  }
  return "decide";
}

export function attentionRankTier(item, dependentCount = 0) {
  if (!item) return 99;
  if (item.kind === "prompt") return 1;
  if (item.kind === "question") return dependentCount > 0 ? 2 : 3;
  if (item.kind === "webhook") return 4;
  if (
    item.kind === "launch_failure" ||
    item.kind === "stalled_run" ||
    item.kind === "stalled_agent_queue" ||
    item.kind === "failed_message" ||
    item.kind === "chain_escalation" ||
    item.kind === "copilot_triage" ||
    (item.kind === "needs_you_bead" && Boolean(item.isFailed))
  ) {
    return 5;
  }
  if (item.kind === "needs_you_bead" || item.kind === "copilot_rule" || item.kind === "copilot_memory_upkeep" || item.kind === "copilot_repo_knowledge") {
    return dependentCount > 0 ? 3 : 6;
  }
  if (item.kind === "review_bead") return 7;
  return 8;
}

function parsePositiveTsMs(raw) {
  const ms = parseTsMs(raw);
  return Number.isFinite(ms) && ms > 0 ? ms : null;
}

export function attentionTimestampMs(item) {
  if (!item) return null;
  if (item.kind === "question") {
    return parsePositiveTsMs(item.question?.created_at || item.question?.updated_at || item.bead?.updated_at);
  }
  if (item.kind === "webhook") {
    return parsePositiveTsMs(item.event?.received_at || item.event?.created_at);
  }
  if (item.kind === "failed_message") {
    return parsePositiveTsMs(item.message?.created_at || item.message?.updated_at);
  }
  if (item.kind === "launch_failure") {
    return parsePositiveTsMs(item.launchFailure?.createdAt);
  }
  if (item.kind === "chain_escalation") {
    return parsePositiveTsMs(item.chainRun?.ended_at || item.chainRun?.updated_at || item.chainRun?.started_at);
  }
  if (item.kind === "stalled_run" || item.kind === "stalled_agent_queue") {
    return parsePositiveTsMs(item.run?.stall_since || item.run?.updated_at || item.run?.started_at || item.bead?.updated_at);
  }
  if (item.kind === "copilot_triage" || item.kind === "copilot_rule" || item.kind === "copilot_memory_upkeep" || item.kind === "copilot_repo_knowledge") {
    return parsePositiveTsMs(item.proposal?.created_at || item.proposal?.updated_at || item.bead?.updated_at);
  }
  if (item.kind === "prompt") {
    return parsePositiveTsMs(
      item.promptItem?.run?.updated_at ||
      item.promptItem?.run?.started_at ||
      item.bead?.updated_at ||
      item.bead?.created_at,
    );
  }
  if (item.kind === "needs_you_bead" || item.kind === "review_bead") {
    return parsePositiveTsMs(
      item.run?.updated_at ||
      item.run?.started_at ||
      item.bead?.updated_at ||
      item.bead?.created_at,
    );
  }
  return parsePositiveTsMs(item.bead?.updated_at || item.bead?.created_at);
}

export function attentionPriorityNum(item) {
  const raw = item?.bead?.priority;
  if (raw !== undefined && raw !== null && raw !== "" && !Number.isNaN(Number(raw))) {
    return Number(raw);
  }
  if (
    item?.kind === "prompt" ||
    item?.kind === "question" ||
    item?.kind === "launch_failure" ||
    item?.kind === "stalled_run" ||
    item?.kind === "stalled_agent_queue"
  ) {
    return 1;
  }
  return 2;
}

export function rankAttentionItems(items, state, opts = {}) {
  const list = Array.isArray(items) ? items : [];
  const nowMs = Number.isFinite(opts?.nowMs) ? opts.nowMs : Date.now();
  const depCounts = opts?.depCounts instanceof Map
    ? opts.depCounts
    : computeBeadDependentsCountMap(state?.beads);

  return list
    .map((item, idx) => {
      const dependentCount = item?.beadId ? (depCounts.get(item.beadId) || 0) : 0;
      const rankTier = attentionRankTier(item, dependentCount);
      const category = attentionCategory(item);
      const timestampMs = attentionTimestampMs(item);
      const priorityNum = attentionPriorityNum(item);
      const ageLabel = formatAttentionAge(timestampMs, nowMs);
      return {
        ...item,
        rankTier,
        category,
        dependentCount,
        timestampMs,
        priorityNum,
        ageLabel,
        _origIdx: idx,
      };
    })
    .sort((a, b) => {
      if (a.rankTier !== b.rankTier) return a.rankTier - b.rankTier;
      const aHasTs = a.timestampMs !== null;
      const bHasTs = b.timestampMs !== null;
      if (aHasTs !== bHasTs) return aHasTs ? -1 : 1;
      if (aHasTs && bHasTs && a.timestampMs !== b.timestampMs) {
        return a.timestampMs - b.timestampMs;
      }
      if (a.dependentCount !== b.dependentCount) {
        return b.dependentCount - a.dependentCount;
      }
      if (a.priorityNum !== b.priorityNum) {
        return a.priorityNum - b.priorityNum;
      }
      return a._origIdx - b._origIdx;
    });
}

export function filterSnoozedAttentionItems(items, snoozedMap, nowMs = Date.now()) {
  const active = [];
  const snoozed = [];
  const map = snoozedMap && typeof snoozedMap === "object" ? snoozedMap : {};
  for (const item of Array.isArray(items) ? items : []) {
    const until = Number(map[item?.key]);
    if (Number.isFinite(until) && until > nowMs) {
      snoozed.push(item);
    } else {
      active.push(item);
    }
  }
  return { active, snoozed };
}

export function filterAttentionByCategory(items, category = "all") {
  const list = Array.isArray(items) ? items : [];
  if (category === "fleet") {
    return list.filter((item) => item?.audience === "fleet");
  }
  const humanOnly = list.filter((item) => item?.audience !== "fleet");
  if (!category || category === "all") return humanOnly;
  return humanOnly.filter((item) => (item.category || attentionCategory(item)) === category);
}

export function parseDiffStatCounts(diff) {
  const combined = [diff?.diffStat || "", diff?.workingDiffStat || ""].filter(Boolean).join("\n");
  if (!combined) return null;
  let files = 0;
  let insertions = 0;
  let deletions = 0;
  let matched = false;
  for (const line of combined.split(/\r?\n/)) {
    const fm = line.match(/(\d+)\s+files?\s+changed/i);
    if (fm) {
      files += Number(fm[1]) || 0;
      matched = true;
    }
    const im = line.match(/(\d+)\s+insertions?\(\+\)/i);
    if (im) {
      insertions += Number(im[1]) || 0;
      matched = true;
    }
    const dm = line.match(/(\d+)\s+deletions?\(-\)/i);
    if (dm) {
      deletions += Number(dm[1]) || 0;
      matched = true;
    }
  }
  return matched ? { files, insertions, deletions } : null;
}

export function resolveSelectedAttentionItem(items, selectedKey, fallbackIdx = 0) {
  const list = Array.isArray(items) ? items : [];
  if (list.length === 0) return { item: null, index: -1 };
  if (selectedKey) {
    const idx = list.findIndex((it) => it?.key === selectedKey);
    if (idx >= 0) return { item: list[idx], index: idx };
  }
  const safeIdx = Math.max(0, Math.min(list.length - 1, Number(fallbackIdx) || 0));
  return { item: list[safeIdx], index: safeIdx };
}

function normalizeMatchTerminal(rawAddr, machineHint, idCtx) {
  const clean = String(rawAddr || "").trim();
  if (!clean) return "";
  if (isCanonicalTerminal(clean)) return clean;
  if (idCtx) {
    const norm = normalizeTerminalAddress(clean, idCtx);
    if (norm.ok && norm.canonical) return norm.canonical;
  }
  if (!clean.includes("/") && machineHint) return `${machineHint}/${clean}`;
  return clean;
}

function defaultStalledRunIsHuman(run, bead) {
  if (String(run?.lead_addr || "").trim().toLowerCase() === "human") return true;
  if (String(bead?.assignee || "").trim().toLowerCase() === "human") return true;
  const labels = Array.isArray(bead?.labels) ? bead.labels : [];
  return labels.includes("stage:needs-human") || labels.includes("needs-human");
}

export function collectStalledQueueAttentionItems(
  state,
  { beadById, closedBeadIds, skippedParentBeadIds, matchesProject, idCtx, isRunExplicitlyHuman = null },
) {
  const rawDismissed = shared(SHARED_KEYS.DISMISSED_STALL_RUNS);
  const dismissedSet = new Set(Array.isArray(rawDismissed) ? rawDismissed.map(String) : []);
  const allRuns = Array.isArray(state?.runs) ? state.runs : [];
  const allMessages = Array.isArray(state?.messages) ? state.messages : [];
  const serverItemsByRunId = new Map();
  for (const si of Array.isArray(state?.attentionItems) ? state.attentionItems : []) {
    if (si?.kind === "stalled_agent_queue" && si?.run_id) {
      serverItemsByRunId.set(String(si.run_id), si);
    }
  }

  const queuedMsgs = allMessages.filter(
    (m) => m && m.status === "queued" && m.identity_state !== "unresolved" && String(m.to_addr || "").trim(),
  );
  const runsById = new Map();
  for (const r of allRuns) {
    if (r?.id) runsById.set(String(r.id), r);
  }

  const out = [];
  const seenRunIds = new Set();

  for (const r of allRuns) {
    if (!r?.id || r.status !== "running" || !r.stall_reason || r.stall_dismissed) continue;
    const rid = String(r.id);
    if (dismissedSet.has(rid)) continue;
    if (r.bead_id && closedBeadIds.has(r.bead_id)) continue;
    if (r.bead_id && skippedParentBeadIds.has(r.bead_id)) continue;
    if (!matchesProject(r.bead_id || "", r.project || "", r.terminal || "")) continue;

    const runTermKey = normalizeMatchTerminal(r.terminal, r.machine || "", idCtx);
    const matchedMsgs = runTermKey
      ? queuedMsgs.filter((m) => normalizeMatchTerminal(m.to_addr, "", idCtx) === runTermKey)
      : [];
    const serverEntry = serverItemsByRunId.get(rid) || null;
    const serverCount = Number(serverEntry?.queued_count || 0);
    const count = Math.max(matchedMsgs.length, serverCount);
    if (count <= 0) continue;

    seenRunIds.add(rid);
    const word = count === 1 ? "message" : "messages";
    const bead = r.bead_id ? (beadById.get(r.bead_id) || null) : null;
    const isHuman = typeof isRunExplicitlyHuman === "function"
      ? Boolean(isRunExplicitlyHuman(r, bead))
      : defaultStalledRunIsHuman(r, bead);
    out.push({
      id: `stalled_agent_queue:${rid}`,
      key: `stalled_agent_queue:${rid}`,
      kind: "stalled_agent_queue",
      audience: isHuman ? "human" : "fleet",
      notifiable: isHuman,
      beadId: r.bead_id || "",
      bead,
      project: r.project || "",
      run: r,
      queuedCount: count,
      queuedMessages: matchedMsgs,
      stallReason: r.stall_reason,
      stallDetail: r.stall_detail || serverEntry?.stall_detail || "",
      summary: `${count} ${word} waiting`,
    });
  }

  for (const [rid, si] of serverItemsByRunId.entries()) {
    if (seenRunIds.has(rid) || dismissedSet.has(rid)) continue;
    const linkedRun = runsById.get(rid) || {
      id: rid,
      agent: si.agent || "",
      bead_id: si.bead_id || "",
      project: si.project || "",
      machine: si.machine || "",
      terminal: si.terminal || "",
      status: "running",
      stall_reason: si.stall_reason || "provider_error",
      stall_detail: si.stall_detail || "",
      stall_since: si.stall_since || null,
    };
    if (linkedRun.stall_dismissed) continue;
    if (si.bead_id && closedBeadIds.has(si.bead_id)) continue;
    if (!matchesProject(si.bead_id || "", si.project || "", si.terminal || "")) continue;
    const count = Math.max(1, Number(si.queued_count || 0));
    const word = count === 1 ? "message" : "messages";
    const bead = si.bead_id ? (beadById.get(si.bead_id) || null) : null;
    const isHuman = typeof isRunExplicitlyHuman === "function"
      ? Boolean(isRunExplicitlyHuman(linkedRun, bead))
      : defaultStalledRunIsHuman(linkedRun, bead);
    out.push({
      id: `stalled_agent_queue:${rid}`,
      key: `stalled_agent_queue:${rid}`,
      kind: "stalled_agent_queue",
      audience: isHuman ? "human" : "fleet",
      notifiable: isHuman,
      beadId: si.bead_id || "",
      bead,
      project: si.project || "",
      run: linkedRun,
      queuedCount: count,
      queuedMessages: [],
      stallReason: si.stall_reason || "provider_error",
      stallDetail: si.stall_detail || "",
      summary: si.summary || `${count} ${word} waiting`,
    });
  }

  return out;
}
