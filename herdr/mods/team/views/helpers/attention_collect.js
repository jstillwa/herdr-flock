// Decomposed attention item collectors and shared project-matching helpers.

import { SENTINELS } from "../../constants.js";
import {
  classifySendError,
  getIdentityContext,
  hasHubFeature,
  isCanonicalTerminal,
  normalizeTerminalAddress,
} from "./queue.js";
import { collectBlockedPrompts } from "./status.js";
import { buildReviewOwnershipContext, resolveBeadOwnership } from "./review_ownership.js";
import {
  BOARD_COLUMNS,
  beadMatchesProject,
  beadProjectSlug,
  classifyBead,
  hasFailedLabel,
  hasNeedsHumanLabel,
  indexActiveRunsByBead,
  indexAssignmentsByBead,
  indexLatestRunsByBead,
  indexOpenChildrenByParent,
  isQuestionOpen,
  isRunningStatus,
} from "./beads.js";
import { collectStalledQueueAttentionItems } from "./attention.js";

export function sortRunsActiveFirst(runs) {
  return [...(Array.isArray(runs) ? runs : [])].sort((a, b) => {
    const aAct = isRunningStatus(a?.status) ? 1 : 0;
    const bAct = isRunningStatus(b?.status) ? 1 : 0;
    if (bAct !== aAct) return bAct - aAct;
    const ta = String(a?.started_at || "");
    const tb = String(b?.started_at || "");
    return tb < ta ? -1 : (tb > ta ? 1 : 0);
  });
}

export function buildAddrProjectIndex(allTerms, activeRunsFirst, idCtx) {
  const addrProject = {};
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
  for (const term of allTerms || []) setAddrProject(term?.address, term?.labels?.["team.project"]);
  for (const r of activeRunsFirst || []) {
    if (r?.identity_state !== "unresolved" && isCanonicalTerminal(r?.terminal)) {
      setAddrProject(r.terminal, r?.project);
    }
  }
  return addrProject;
}

export function createProjectMatcher({ project, beadById, latestRunsByBead, addrProject, idCtx }) {
  const cleanProj = String(project || "").trim();
  const isProjectFiltered = Boolean(cleanProj && cleanProj !== SENTINELS.FILTER_ALL);
  return (beadId, explicitProject = "", addr = "") => {
    if (!isProjectFiltered) return true;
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
}

function buildAttentionContext(state, liveAgents, allTerminals, opts = {}) {
  const fi = opts?.fleetIndexes || null;
  const allBeads = Array.isArray(state?.beads) ? state.beads : [];
  const allRuns = Array.isArray(state?.runs) ? state.runs : [];
  const allTerms = Array.isArray(allTerminals) ? allTerminals : [];
  const project = String(opts?.project || "").trim();
  const isProjectFiltered = Boolean(project && project !== SENTINELS.FILTER_ALL);

  let beadById = fi?.beadById instanceof Map ? fi.beadById : null;
  let closedBeadIds = fi?.closedBeadIds instanceof Set ? fi.closedBeadIds : null;
  let skippedParentBeadIds = fi?.skippedParentBeadIds instanceof Set ? fi.skippedParentBeadIds : null;
  const openChildrenIndex = fi?.openChildrenByParent instanceof Map
    ? fi.openChildrenByParent
    : (opts?.openChildrenByParent instanceof Map
      ? opts.openChildrenByParent
      : indexOpenChildrenByParent(allBeads));

  if (!beadById || !closedBeadIds || !skippedParentBeadIds) {
    beadById = new Map();
    closedBeadIds = new Set();
    skippedParentBeadIds = new Set();
    for (const b of allBeads) {
      if (!b?.id) continue;
      beadById.set(b.id, b);
      if (b.status === "closed") closedBeadIds.add(b.id);
      else if (openChildrenIndex.has(String(b.id))) skippedParentBeadIds.add(b.id);
    }
  }

  const runsByBead = fi?.runsByBead || indexActiveRunsByBead(allRuns);
  const latestRunsByBead = fi?.latestRunsByBead || indexLatestRunsByBead(allRuns);
  const assignmentsByBead = fi?.assignmentsByBead || indexAssignmentsByBead(state);
  const idCtx = fi ? fi.idCtx : getIdentityContext(state);
  const reviewCtx = fi?.reviewCtx?._isReviewCtx
    ? fi.reviewCtx
    : (opts?.reviewCtx?._isReviewCtx
      ? opts.reviewCtx
      : buildReviewOwnershipContext(state, allTerms, {
          idCtx,
          beadById,
          latestRunsByBead,
          assignmentsByBead,
          openChildrenByParent: openChildrenIndex,
        }));

  let matchesProject;
  if (fi && typeof fi.matchesProject === "function") {
    matchesProject = (beadId, explicitProject = "", addr = "") =>
      fi.matchesProject(project, beadId, explicitProject, addr);
  } else {
    const addrProject = isProjectFiltered
      ? buildAddrProjectIndex(allTerms, sortRunsActiveFirst(allRuns), idCtx)
      : {};
    matchesProject = createProjectMatcher({
      project,
      beadById,
      latestRunsByBead,
      addrProject,
      idCtx,
    });
  }

  return {
    state,
    liveAgents,
    allBeads,
    allTerms,
    project,
    isProjectFiltered,
    beadById,
    closedBeadIds,
    skippedParentBeadIds,
    runsByBead,
    latestRunsByBead,
    assignmentsByBead,
    idCtx,
    reviewCtx,
    cards: opts?.cards ?? fi?.cards,
    focused: opts?.focused ?? null,
    matchesProject,
  };
}

function collectHeldWebhookItems(ctx, items) {
  if (!hasHubFeature(ctx.state, "webhooks")) return;
  const webhooksById = {};
  for (const w of ctx.state?.webhooks || []) {
    if (w?.id) webhooksById[w.id] = w;
  }
  for (const ev of ctx.state?.webhookEvents || []) {
    if (!ev || ev.status !== "held") continue;
    const wh = ev.webhook_id ? webhooksById[ev.webhook_id] : null;
    const evProject = wh?.project || "";
    if (ctx.isProjectFiltered && evProject !== ctx.project) continue;
    items.push({
      id: `webhook:${ev.id}`,
      key: `webhook:${ev.id}`,
      kind: "webhook",
      audience: "human",
      notifiable: true,
      beadId: ev.bead_id || "",
      bead: ev.bead_id ? (ctx.beadById.get(ev.bead_id) || null) : null,
      project: evProject,
      event: ev,
    });
  }
}

function collectChainEscalationItems(ctx, items) {
  const chainEscalatedBeadIds = new Set();
  if (!hasHubFeature(ctx.state, "chains")) return chainEscalatedBeadIds;
  for (const cr of ctx.state?.chainRuns || []) {
    if (!cr || (cr.status !== "escalated" && cr.status !== "halted")) continue;
    if (cr.bead_id && ctx.closedBeadIds.has(cr.bead_id)) continue;
    if (!ctx.matchesProject(cr.bead_id || "", cr.project || "")) continue;
    if (cr.bead_id) chainEscalatedBeadIds.add(cr.bead_id);
    items.push({
      id: `chain_escalation:${cr.id}`,
      key: `chain_escalation:${cr.id}`,
      kind: "chain_escalation",
      audience: "human",
      notifiable: true,
      beadId: cr.bead_id || "",
      bead: cr.bead_id ? (ctx.beadById.get(cr.bead_id) || null) : null,
      project: cr.project || "",
      chainRun: cr,
    });
  }
  return chainEscalatedBeadIds;
}

function collectOpenQuestionItems(ctx, items) {
  const questionBeadIds = new Set();
  for (const q of ctx.state?.questions || []) {
    if (!isQuestionOpen(q)) continue;
    if (q.bead_id && ctx.closedBeadIds.has(q.bead_id)) continue;
    if (!ctx.matchesProject(q.bead_id || "", q.project || "")) continue;
    const qBead = q.bead_id ? (ctx.beadById.get(q.bead_id) || null) : null;
    if (q.bead_id) questionBeadIds.add(q.bead_id);
    items.push({
      id: `question:${q.id}`,
      key: `question:${q.id}`,
      kind: "question",
      audience: "human",
      notifiable: true,
      beadId: q.bead_id || "",
      bead: qBead,
      project: q.project || beadProjectSlug(qBead) || (q.bead_id ? (ctx.latestRunsByBead[q.bead_id]?.project || "") : ""),
      question: q,
    });
  }
  return questionBeadIds;
}

function collectBlockedPromptItems(ctx, items) {
  const blockedPromptBeadIds = new Set();
  const blockedPrompts = collectBlockedPrompts(ctx.state, ctx.liveAgents, ctx.allTerms, ctx.focused, {
    cards: ctx.cards,
  });
  for (const bp of blockedPrompts) {
    if (!ctx.matchesProject(bp.beadId || "", bp.project || "", bp.address)) continue;
    if (bp.beadId) blockedPromptBeadIds.add(bp.beadId);
    items.push({
      id: `prompt:${bp.canonicalAddress || bp.address}`,
      key: `prompt:${bp.canonicalAddress || bp.address}`,
      kind: "prompt",
      audience: "human",
      notifiable: false,
      beadId: bp.beadId || "",
      bead: bp.bead || (bp.beadId ? (ctx.beadById.get(bp.beadId) || null) : null),
      project: bp.project || "",
      promptItem: bp,
    });
  }
  return blockedPromptBeadIds;
}

function isDeadRecipientFailure(lastError) {
  const err = String(lastError || "").trim();
  const errLower = err.toLowerCase();
  return (
    classifySendError(err) === "dead" ||
    errLower === "target terminal exited" ||
    errLower === "undeliverable: recipient exited"
  );
}

function isIgnorableFailedMessage(m) {
  const strippedBody = String(m.body || "")
    .replace(/^\s*\[kind=[^\]]*\]\s*/i, "")
    .trim();
  if ((m.kind === "note" || m.kind === "request") && /^\/exit(?:\s|$)/i.test(strippedBody)) {
    return isDeadRecipientFailure(m.last_error);
  }
  if (m.kind === "report") {
    if (/^Delivery failed:/i.test(strippedBody)) return false;
    const fromAddr = String(m.from_addr || "").trim().toLowerCase();
    const isWatchdog =
      fromAddr === "watchdog" ||
      fromAddr === "herdr-watch" ||
      /^Watchdog(?::|\s*\()/.test(strippedBody);
    if (isWatchdog) {
      return isDeadRecipientFailure(m.last_error);
    }
  }
  return false;
}

function isHumanPartyMessage(m) {
  const fromAddr = String(m?.from_addr || "").trim().toLowerCase();
  const fromAgent = String(m?.from_agent || "").trim().toLowerCase();
  const toAddr = String(m?.to_addr || "").trim().toLowerCase();
  const toAgent = String(m?.to_agent || "").trim().toLowerCase();
  return fromAddr === "human" || fromAgent === "human" || toAddr === "human" || toAgent === "human";
}

function isRunExplicitlyHuman(run, bead, ctx) {
  if (String(run?.lead_addr || "").trim().toLowerCase() === "human") return true;
  if (bead && hasNeedsHumanLabel(bead.labels)) return true;
  if (bead && resolveBeadOwnership(bead, ctx.state, ctx.reviewCtx).explicitHuman) return true;
  return false;
}

function collectFailedMessageItems(ctx, items) {
  for (const m of ctx.state?.messages || []) {
    if (!m || m.status !== "failed") continue;
    if (String(m.bounced_to || "").trim()) continue;
    if (isIgnorableFailedMessage(m)) continue;
    if (!ctx.matchesProject(m.bead_id || "", m.project || "", m.to_addr || m.from_addr || "")) continue;
    const mBead = m.bead_id ? (ctx.beadById.get(m.bead_id) || null) : null;
    const isHuman = isHumanPartyMessage(m);
    items.push({
      id: `failed_message:${m.id}`,
      key: `failed_message:${m.id}`,
      kind: "failed_message",
      audience: isHuman ? "human" : "fleet",
      notifiable: isHuman,
      beadId: m.bead_id || "",
      bead: mBead,
      project: m.project || beadProjectSlug(mBead) || "",
      message: m,
    });
  }
}

function collectLaunchFailureItems(ctx, items) {
  const launchFailedRunIds = new Set();
  for (const f of ctx.state?.launchFailures || []) {
    if (!f) continue;
    if (!ctx.matchesProject(f.beadId || "", f.project || "", f.canonicalTerminal || f.terminal || "")) continue;
    if (f.runId) launchFailedRunIds.add(f.runId);
    items.push({
      id: `launch_failure:${f.id}`,
      key: f.beadId ? `crash:${f.beadId}` : `launch_failure:${f.id}`,
      kind: "launch_failure",
      audience: "human",
      notifiable: true,
      beadId: f.beadId || "",
      bead: f.beadId ? (ctx.beadById.get(f.beadId) || null) : null,
      project: f.project || "",
      launchFailure: f,
    });
  }
  return launchFailedRunIds;
}

function indexPendingCopilotProposals(ctx) {
  const triageByRunId = new Map();
  const triageByBeadId = new Map();
  const pendingRuleProposals = [];
  const pendingMemoryUpkeepProposals = [];
  const pendingRepoKnowledgeProposals = [];
  const standaloneTriageProposals = [];
  if (!hasHubFeature(ctx.state, "shepherd_copilot")) {
    return {
      triageByRunId,
      triageByBeadId,
      pendingRuleProposals,
      pendingMemoryUpkeepProposals,
      pendingRepoKnowledgeProposals,
      standaloneTriageProposals,
    };
  }
  for (const p of ctx.state?.copilotProposals || []) {
    if (!p || p.status !== "pending") continue;
    if (p.target_audience === "lead") continue;
    if (p.kind === "triage" && p.bead_id && ctx.closedBeadIds.has(p.bead_id)) continue;
    if (!ctx.matchesProject(p.bead_id || "", p.project || "")) continue;
    if (p.kind === "triage") {
      if (p.recommended_action === "info" && !p.bead_id) continue;
      if (p.run_id && !triageByRunId.has(p.run_id)) triageByRunId.set(p.run_id, p);
      if (p.bead_id && !triageByBeadId.has(p.bead_id)) triageByBeadId.set(p.bead_id, p);
      standaloneTriageProposals.push(p);
    } else if (p.kind === "context_rule") {
      pendingRuleProposals.push(p);
    } else if (p.kind === "memory_upkeep") {
      pendingMemoryUpkeepProposals.push(p);
    } else if (p.kind === "repo_knowledge") {
      pendingRepoKnowledgeProposals.push(p);
    }
  }
  return {
    triageByRunId,
    triageByBeadId,
    pendingRuleProposals,
    pendingMemoryUpkeepProposals,
    pendingRepoKnowledgeProposals,
    standaloneTriageProposals,
  };
}

function collectStalledRunItems(ctx, items, { launchFailedRunIds, triageByRunId, triageByBeadId, attachedTriageIds }) {
  const stalledBeadIds = new Set();
  for (const r of Object.values(ctx.runsByBead)) {
    if (!r || ctx.closedBeadIds.has(r.bead_id)) continue;
    if (r.id && launchFailedRunIds.has(r.id)) continue;
    if (r.bead_id && ctx.skippedParentBeadIds.has(r.bead_id)) continue;
    if (!ctx.beadById.has(r.bead_id) && !r.worktree_kept) continue;
    if (r.status !== "launch_stalled" && r.status !== "exited_unreported") continue;
    const assigned = r.bead_id ? ctx.assignmentsByBead[r.bead_id] : null;
    if (r.status === "exited_unreported" && assigned?.terminal_live && assigned?.column !== "Needs You") continue;
    if (!ctx.matchesProject(r.bead_id || "", r.project || "", r.terminal || "")) continue;
    if (r.bead_id) stalledBeadIds.add(r.bead_id);
    const bead = r.bead_id ? (ctx.beadById.get(r.bead_id) || null) : null;
    const isHuman = isRunExplicitlyHuman(r, bead, ctx);
    const matchedTriage = (r.id && triageByRunId.get(r.id)) || (r.bead_id && triageByBeadId.get(r.bead_id)) || null;
    if (matchedTriage?.id && isHuman) attachedTriageIds.add(matchedTriage.id);
    items.push({
      id: `stalled_run:${r.id}`,
      key: r.bead_id ? `crash:${r.bead_id}` : `stalled_run:${r.id}`,
      kind: "stalled_run",
      audience: isHuman ? "human" : "fleet",
      notifiable: isHuman,
      beadId: r.bead_id || "",
      bead,
      project: r.project || "",
      run: r,
      triageProposal: matchedTriage,
    });
  }
  return stalledBeadIds;
}

function collectNeedsYouAndReviewBeadItems(
  ctx,
  items,
  { stalledBeadIds, chainEscalatedBeadIds, questionBeadIds, blockedPromptBeadIds, triageByBeadId, attachedTriageIds },
) {
  for (const b of ctx.allBeads) {
    if (!b || b.status === "closed") continue;
    if (ctx.skippedParentBeadIds.has(b.id)) continue;
    if (ctx.isProjectFiltered && !beadMatchesProject(b, ctx.project)) continue;
    const activeRun = ctx.runsByBead[b.id] || null;
    const assignedCol = ctx.assignmentsByBead[b.id]?.column;
    const col = BOARD_COLUMNS.includes(assignedCol)
      ? assignedCol
      : classifyBead(b, ctx.state?.readyIds, activeRun);
    if (col === "Needs You") {
      const isFailed = hasFailedLabel(b.labels);
      const needsHuman = hasNeedsHumanLabel(b.labels);
      if (stalledBeadIds.has(b.id) || chainEscalatedBeadIds.has(b.id)) continue;
      if (!isFailed && questionBeadIds.has(b.id) && (needsHuman || b.status === "blocked")) continue;
      if (!isFailed && blockedPromptBeadIds.has(b.id) && (b.status === "blocked" || needsHuman)) continue;
      const ownership = resolveBeadOwnership(b, ctx.state, ctx.reviewCtx);
      if (!needsHuman && !ownership.mustHumanAct) continue;
      const isHuman = needsHuman || Boolean(ownership.explicitHuman);
      const matchedTriage = isFailed ? (triageByBeadId.get(b.id) || null) : null;
      if (matchedTriage?.id && isHuman) attachedTriageIds.add(matchedTriage.id);
      items.push({
        id: `needs_you_bead:${b.id}`,
        key: isFailed ? `crash:${b.id}` : `needs_you_bead:${b.id}`,
        kind: "needs_you_bead",
        audience: isHuman ? "human" : "fleet",
        notifiable: isHuman && isFailed,
        isFailed,
        beadId: b.id,
        bead: b,
        project: beadProjectSlug(b),
        run: activeRun,
        triageProposal: matchedTriage,
      });
    } else if (col === "Awaiting merge") {
      const ownership = resolveBeadOwnership(b, ctx.state, ctx.reviewCtx);
      if (!ownership.mustHumanAct) continue;
      const isHuman = Boolean(ownership.explicitHuman);
      items.push({
        id: `review_bead:${b.id}`,
        key: `review_bead:${b.id}`,
        kind: "review_bead",
        audience: isHuman ? "human" : "fleet",
        notifiable: false,
        beadId: b.id,
        bead: b,
        project: beadProjectSlug(b),
        run: ctx.latestRunsByBead[b.id] || null,
      });
    }
  }
}

function collectCopilotProposalItems(ctx, items, copilotIndex, attachedTriageIds) {
  const groups = [
    ["copilot_triage", copilotIndex.standaloneTriageProposals, true],
    ["copilot_rule", copilotIndex.pendingRuleProposals, false],
    ["copilot_memory_upkeep", copilotIndex.pendingMemoryUpkeepProposals, false],
    ["copilot_repo_knowledge", copilotIndex.pendingRepoKnowledgeProposals, false],
  ];
  for (const [kind, list, skipAttached] of groups) {
    for (const p of list) {
      if (skipAttached && attachedTriageIds.has(p.id)) continue;
      items.push({
        id: `${kind}:${p.id}`,
        key: `${kind}:${p.id}`,
        kind,
        audience: "human",
        notifiable: true,
        beadId: p.bead_id || "",
        bead: p.bead_id ? (ctx.beadById.get(p.bead_id) || null) : null,
        project: p.project || "",
        proposal: p,
      });
    }
  }
}

export function collectAttentionItems(state, liveAgents, allTerminals, opts = {}) {
  if (globalThis.__HERDR_PERF_COUNTERS__) {
    globalThis.__HERDR_PERF_COUNTERS__.collectAttentionItems =
      (globalThis.__HERDR_PERF_COUNTERS__.collectAttentionItems || 0) + 1;
  }
  const ctx = buildAttentionContext(state, liveAgents, allTerminals, opts);
  const items = [];
  collectHeldWebhookItems(ctx, items);
  const chainEscalatedBeadIds = collectChainEscalationItems(ctx, items);
  const questionBeadIds = collectOpenQuestionItems(ctx, items);
  const blockedPromptBeadIds = collectBlockedPromptItems(ctx, items);
  collectFailedMessageItems(ctx, items);
  const launchFailedRunIds = collectLaunchFailureItems(ctx, items);
  const copilotIndex = indexPendingCopilotProposals(ctx);
  const attachedTriageIds = new Set();
  const stalledBeadIds = collectStalledRunItems(ctx, items, {
    launchFailedRunIds,
    triageByRunId: copilotIndex.triageByRunId,
    triageByBeadId: copilotIndex.triageByBeadId,
    attachedTriageIds,
  });
  collectNeedsYouAndReviewBeadItems(ctx, items, {
    stalledBeadIds,
    chainEscalatedBeadIds,
    questionBeadIds,
    blockedPromptBeadIds,
    triageByBeadId: copilotIndex.triageByBeadId,
    attachedTriageIds,
  });
  collectCopilotProposalItems(ctx, items, copilotIndex, attachedTriageIds);
  items.push(
    ...collectStalledQueueAttentionItems(ctx.state, {
      beadById: ctx.beadById,
      closedBeadIds: ctx.closedBeadIds,
      skippedParentBeadIds: ctx.skippedParentBeadIds,
      matchesProject: ctx.matchesProject,
      idCtx: ctx.idCtx,
      isRunExplicitlyHuman: (run, bead) => isRunExplicitlyHuman(run, bead, ctx),
    }),
  );
  if (opts?.includeFleet) return items;
  return items.filter((it) => it?.audience !== "fleet");
}
