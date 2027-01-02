// Shared ownership and lead-liveness predicate for Awaiting merge and waiting parent Inbox filtering.

import {
  HUMAN_SENTINEL,
  getIdentityContext,
  isCanonicalMachine,
  normalizeTerminalAddress,
} from "./queue.js";

function isRunningStatusLocal(status) {
  return status === "starting" || status === "running";
}

function isNewerRunLocal(candidate, prev) {
  const candRunning = isRunningStatusLocal(candidate?.status);
  const prevRunning = isRunningStatusLocal(prev?.status);
  if (candRunning !== prevRunning) return candRunning;
  if (candRunning && prevRunning && candidate.status !== prev.status) {
    return candidate.status === "running";
  }
  const candTs = String(candidate?.started_at || candidate?.updated_at || "");
  const prevTs = String(prev?.started_at || prev?.updated_at || "");
  if (candTs !== prevTs) return candTs > prevTs;
  return String(candidate?.updated_at || candidate?.started_at || "") >
    String(prev?.updated_at || prev?.started_at || "");
}

function beadProjectSlugLocal(bead) {
  const labels = Array.isArray(bead?.labels) ? bead.labels : [];
  for (let i = 0; i < labels.length; i += 1) {
    const lbl = labels[i];
    if (typeof lbl === "string" && lbl.startsWith("project:")) {
      const slug = lbl.slice("project:".length).trim();
      if (slug) return slug;
    }
  }
  return "";
}

function beadAgentSlugLocal(labels) {
  if (!Array.isArray(labels)) return "";
  for (let i = 0; i < labels.length; i += 1) {
    const lbl = labels[i];
    if (typeof lbl === "string" && lbl.startsWith("agent:")) {
      const slug = lbl.slice("agent:".length).trim();
      if (slug) return slug;
    }
  }
  return "";
}

function beadParentIds(bead) {
  if (!bead?.id) return [];
  const bid = String(bead.id);
  const explicit = String(bead.parent_id || bead.parent || "").trim();
  const dotIdx = bid.lastIndexOf(".");
  if (!explicit && dotIdx <= 0) return [];
  const out = [];
  if (explicit && explicit !== bid) out.push(explicit);
  let idx = dotIdx;
  while (idx > 0) {
    const prefix = bid.slice(0, idx);
    if (prefix && prefix !== bid && !out.includes(prefix)) {
      out.push(prefix);
    }
    idx = bid.lastIndexOf(".", idx - 1);
  }
  return out;
}

function normCached(clean, idCtx, cache) {
  if (!idCtx || !clean) return null;
  if (cache) {
    const hit = cache.get(clean);
    if (hit !== undefined) return hit;
  }
  const res = normalizeTerminalAddress(clean, idCtx);
  if (cache) cache.set(clean, res);
  return res;
}

function isCanonMachCached(mach, cache) {
  if (!mach) return false;
  if (cache) {
    const hit = cache.get(mach);
    if (hit !== undefined) return hit;
  }
  const res = isCanonicalMachine(mach);
  if (cache) cache.set(mach, res);
  return res;
}

function addAddrForms(set, rawAddr, idCtx, machineHint = "", normCache = null, machCache = null) {
  const clean = String(rawAddr || "").trim();
  if (!clean || clean === HUMAN_SENTINEL) return;
  set.add(clean);

  const slashIdx = clean.indexOf("/");
  const hasSlash = slashIdx >= 0;
  const machValid = Boolean(machineHint && isCanonMachCached(machineHint, machCache));
  const hasRemoteMachineHint = Boolean(
    !hasSlash && machValid && idCtx && machineHint !== idCtx.ownMachine,
  );
  if (!hasSlash && machValid) {
    set.add(`${machineHint}/${clean}`);
  } else if (hasSlash && !idCtx && machValid) {
    const tid = clean.slice(slashIdx + 1);
    if (tid) set.add(`${machineHint}/${tid}`);
  }

  if (idCtx && !hasRemoteMachineHint) {
    const norm = normCached(clean, idCtx, normCache);
    if (norm?.ok) {
      if (norm.canonical) set.add(norm.canonical);
      if (norm.uiAddress) set.add(norm.uiAddress);
      if (norm.isLocal && norm.terminalId) {
        set.add(norm.terminalId);
        set.add(`local/${norm.terminalId}`);
      }
    }
  } else if (idCtx && hasRemoteMachineHint) {
    const alias = idCtx.machineToAlias?.[machineHint];
    if (alias) set.add(`${alias}/${clean}`);
  }
}

function addrCandidates(rawAddr, ctx, machineHint = "") {
  const clean = String(rawAddr || "").trim();
  if (!clean || clean === HUMAN_SENTINEL) return [];
  const idCtx = ctx?.idCtx || null;
  const hasSlash = clean.includes("/");
  const machValid = Boolean(machineHint && isCanonMachCached(machineHint, ctx?.machCache || null));
  const hasRemoteMachineHint = Boolean(
    !hasSlash && machValid && idCtx && machineHint !== idCtx.ownMachine,
  );
  const candidates = hasRemoteMachineHint ? [] : [clean];
  if (!hasSlash && machValid) {
    candidates.push(`${machineHint}/${clean}`);
    const alias = idCtx?.machineToAlias?.[machineHint];
    if (alias) candidates.push(`${alias}/${clean}`);
  }
  if (idCtx && !hasRemoteMachineHint) {
    const norm = normCached(clean, idCtx, ctx?.normCache || null);
    if (norm?.ok) {
      if (norm.canonical && !candidates.includes(norm.canonical)) candidates.push(norm.canonical);
      if (norm.uiAddress && !candidates.includes(norm.uiAddress)) candidates.push(norm.uiAddress);
    }
  }
  return candidates;
}

export function isLeadAddressLive(rawAddr, ctx, opts = {}) {
  const clean = String(rawAddr || "").trim();
  if (!clean || clean === HUMAN_SENTINEL || opts?.unresolved) return false;
  const machineHint = String(opts?.machine || "").trim();
  const cacheKey = `${clean}\0${machineHint}`;
  const liveCache = ctx?.leadLiveCache || null;
  if (liveCache) {
    const hit = liveCache.get(cacheKey);
    if (hit !== undefined) return hit;
  }

  let result = false;
  const candidates = addrCandidates(clean, ctx, machineHint);
  let blockedDead = false;
  for (let i = 0; i < candidates.length; i += 1) {
    if (ctx?.explicitlyDeadAddrs?.has(candidates[i])) {
      blockedDead = true;
      break;
    }
  }
  if (!blockedDead) {
    for (let i = 0; i < candidates.length; i += 1) {
      if (ctx?.liveTermAddrs?.has(candidates[i])) {
        result = true;
        break;
      }
    }
    if (!result && ctx?.identityPending) {
      result = true;
    }
  }
  if (liveCache) liveCache.set(cacheKey, result);
  return result;
}

function isLiveLeadTerminal(rawAddr, ctx, opts = {}) {
  const clean = String(rawAddr || "").trim();
  if (!clean || clean === HUMAN_SENTINEL || opts?.unresolved) return false;
  if (!isLeadAddressLive(clean, ctx, opts)) return false;
  const candidates = addrCandidates(clean, ctx, String(opts?.machine || "").trim());
  for (let i = 0; i < candidates.length; i += 1) {
    if (ctx?.liveLeadTermAddrs?.has(candidates[i])) return true;
  }
  return false;
}

function addLiveAgentEntry(liveAgentsByKey, proj, slug, entry) {
  if (!slug) return;
  const keys = proj ? [`${proj}\0${slug}`, `*\0${slug}`] : [`*\0${slug}`];
  for (let i = 0; i < keys.length; i += 1) {
    const k = keys[i];
    let arr = liveAgentsByKey.get(k);
    if (!arr) {
      arr = [];
      liveAgentsByKey.set(k, arr);
    }
    arr.push(entry);
  }
}

function addLiveProjectLead(liveLeadsByProject, proj, addr) {
  if (!proj || !addr) return;
  let set = liveLeadsByProject.get(proj);
  if (!set) {
    set = new Set();
    liveLeadsByProject.set(proj, set);
  }
  set.add(addr);
}

function indexChildrenByParent(allBeads) {
  const parentsWithOpenChild = new Set();
  for (let i = 0; i < allBeads.length; i += 1) {
    const b = allBeads[i];
    if (!b?.id || b.status === "closed") continue;
    const pids = beadParentIds(b);
    for (let j = 0; j < pids.length; j += 1) {
      parentsWithOpenChild.add(pids[j]);
    }
  }
  const allChildrenByParent = new Map();
  for (let i = 0; i < allBeads.length; i += 1) {
    const b = allBeads[i];
    if (!b?.id) continue;
    const pids = beadParentIds(b);
    if (pids.length === 0) continue;
    if (b.status === "closed" && !pids.some((pid) => parentsWithOpenChild.has(pid))) continue;
    for (let j = 0; j < pids.length; j += 1) {
      const pid = pids[j];
      let arr = allChildrenByParent.get(pid);
      if (!arr) {
        arr = [];
        allChildrenByParent.set(pid, arr);
      }
      arr.push(b);
    }
  }
  return allChildrenByParent;
}

export function buildReviewOwnershipContext(state, allTerminals = [], opts = {}) {
  if (opts?._isReviewCtx) return opts;
  if (globalThis.__HERDR_PERF_COUNTERS__) {
    globalThis.__HERDR_PERF_COUNTERS__.buildReviewOwnershipContext =
      (globalThis.__HERDR_PERF_COUNTERS__.buildReviewOwnershipContext || 0) + 1;
  }

  const allBeads = Array.isArray(state?.beads) ? state.beads : [];
  const allRuns = Array.isArray(state?.runs) ? state.runs : [];
  const allAssigns = Array.isArray(state?.assignments) ? state.assignments : [];
  const allTerms = Array.isArray(allTerminals)
    ? allTerminals
    : (Array.isArray(state?.terminals) ? state.terminals : []);
  const idCtx = opts?.idCtx !== undefined ? opts.idCtx : getIdentityContext(state);

  const normCache = new Map();
  const machCache = new Map();

  const profilesBySlug = {};
  for (const p of state?.agentProfiles || []) {
    if (p?.slug) profilesBySlug[p.slug] = p;
  }
  const isLeadAgentSlug = (slug) => {
    const clean = String(slug || "").trim();
    if (!clean) return false;
    if (clean === "orchestrator") return true;
    return String(profilesBySlug[clean]?.role || "").toLowerCase() === "orchestrator";
  };

  let beadById = opts?.beadById instanceof Map ? opts.beadById : null;
  if (!beadById) {
    beadById = new Map();
    for (let i = 0; i < allBeads.length; i += 1) {
      const b = allBeads[i];
      if (b?.id) beadById.set(b.id, b);
    }
  }

  let latestRunsByBead = opts?.latestRunsByBead || null;
  if (!latestRunsByBead) {
    latestRunsByBead = {};
    for (let i = 0; i < allRuns.length; i += 1) {
      const r = allRuns[i];
      const bid = r?.bead_id;
      if (!bid) continue;
      const prev = latestRunsByBead[bid];
      if (!prev || isNewerRunLocal(r, prev)) latestRunsByBead[bid] = r;
    }
  }

  let assignmentsByBead = opts?.assignmentsByBead || null;
  if (!assignmentsByBead) {
    assignmentsByBead = {};
    for (let i = 0; i < allAssigns.length; i += 1) {
      const row = allAssigns[i];
      if (row?.bead_id) assignmentsByBead[row.bead_id] = row;
    }
  }

  const allChildrenByParent = indexChildrenByParent(allBeads);

  const liveFromTerms = new Set();
  const deadFromTerms = new Set();
  for (let i = 0; i < allTerms.length; i += 1) {
    const term = allTerms[i];
    if (!term) continue;
    const addr = String(term.address || "").trim();
    if (!addr) continue;
    const machHint = String(term.machine || "").trim();
    if (term.state === "live") {
      addAddrForms(liveFromTerms, addr, idCtx, machHint, normCache, machCache);
    } else if (term.state) {
      addAddrForms(deadFromTerms, addr, idCtx, machHint, normCache, machCache);
    }
  }
  const explicitlyDeadAddrs = new Set();
  for (const d of deadFromTerms) {
    if (!liveFromTerms.has(d)) explicitlyDeadAddrs.add(d);
  }

  const ctxBase = {
    _isReviewCtx: true,
    idCtx,
    identityPending: state?.identityStatus === "pending",
    normCache,
    machCache,
    leadLiveCache: new Map(),
    explicitlyDeadAddrs,
    liveTermAddrs: new Set(liveFromTerms),
    liveLeadTermAddrs: new Set(),
    liveAgentsByKey: new Map(),
    liveLeadsByProject: new Map(),
    beadById,
    latestRunsByBead,
    assignmentsByBead,
    allChildrenByParent,
  };

  const isDead = (addr, machHint = "") => {
    if (explicitlyDeadAddrs.size === 0) return false;
    const cands = addrCandidates(addr, ctxBase, machHint);
    for (let i = 0; i < cands.length; i += 1) {
      if (explicitlyDeadAddrs.has(cands[i])) return true;
    }
    return false;
  };

  for (let i = 0; i < allTerms.length; i += 1) {
    const term = allTerms[i];
    if (!term || term.state !== "live") continue;
    const addr = String(term.address || "").trim();
    if (!addr) continue;
    const machHint = String(term.machine || "").trim();
    const labels = term.labels || {};
    const slug = String(labels["team.agent"] || "").trim();
    const proj = String(labels["team.project"] || "").trim();
    const leadAddr = String(labels["team.parent"] || "").trim();
    if (labels["team.lead"] === "1" || isLeadAgentSlug(slug)) {
      addAddrForms(ctxBase.liveLeadTermAddrs, addr, idCtx, machHint, normCache, machCache);
      addLiveProjectLead(ctxBase.liveLeadsByProject, proj, addr);
    }
    if (slug) {
      addLiveAgentEntry(ctxBase.liveAgentsByKey, proj, slug, {
        terminal: addr,
        machine: machHint,
        leadAddr,
        project: proj,
      });
    }
  }

  const seenLeadProjectPairs = new Set();

  for (let i = 0; i < allAssigns.length; i += 1) {
    const row = allAssigns[i];
    if (!row || row.identity_state === "unresolved") continue;
    if (!row.terminal_live) continue;
    const termAddr = String(row.terminal || "").trim();
    if (!termAddr) continue;
    const machHint = String(row.machine || "").trim();
    if (!isDead(termAddr, machHint)) {
      addAddrForms(ctxBase.liveTermAddrs, termAddr, idCtx, machHint, normCache, machCache);
      const slug = String(row.owner || row.terminal_agent || row.run_agent || "").trim();
      const proj = String(row.project || "").trim();
      if (isLeadAgentSlug(slug)) {
        addAddrForms(ctxBase.liveLeadTermAddrs, termAddr, idCtx, machHint, normCache, machCache);
        addLiveProjectLead(ctxBase.liveLeadsByProject, proj, termAddr);
      }
      if (slug) {
        addLiveAgentEntry(ctxBase.liveAgentsByKey, proj, slug, {
          terminal: termAddr,
          machine: machHint,
          leadAddr: String(row.lead_addr || "").trim(),
          project: proj,
        });
      }
    }
  }

  for (let i = 0; i < allRuns.length; i += 1) {
    const r = allRuns[i];
    if (!r || !isRunningStatusLocal(r.status) || r.identity_state === "unresolved") continue;
    const termAddr = String(r.terminal || "").trim();
    if (!termAddr) continue;
    const machHint = String(r.machine || "").trim();
    if (!isDead(termAddr, machHint)) {
      addAddrForms(ctxBase.liveTermAddrs, termAddr, idCtx, machHint, normCache, machCache);
      const slug = String(r.agent || "").trim();
      const proj = String(r.project || "").trim();
      const leadAddr = String(r.lead_addr || "").trim();
      if ((r.is_temp === false && !leadAddr) || isLeadAgentSlug(slug)) {
        addAddrForms(ctxBase.liveLeadTermAddrs, termAddr, idCtx, machHint, normCache, machCache);
        addLiveProjectLead(ctxBase.liveLeadsByProject, proj, termAddr);
      }
      if (slug) {
        addLiveAgentEntry(ctxBase.liveAgentsByKey, proj, slug, {
          terminal: termAddr,
          machine: machHint,
          leadAddr,
          project: proj,
        });
      }
    }
  }

  const noteLiveLead = (leadAddr, machHint, proj) => {
    if (!leadAddr || leadAddr === HUMAN_SENTINEL) return;
    const pairKey = `${leadAddr}\0${machHint}\0${proj}`;
    if (seenLeadProjectPairs.has(pairKey)) return;
    seenLeadProjectPairs.add(pairKey);
    if (isLeadAddressLive(leadAddr, ctxBase, { machine: machHint })) {
      addAddrForms(ctxBase.liveLeadTermAddrs, leadAddr, idCtx, machHint, normCache, machCache);
      addLiveProjectLead(ctxBase.liveLeadsByProject, proj, leadAddr);
    }
  };

  for (let i = 0; i < allRuns.length; i += 1) {
    const r = allRuns[i];
    if (!r || r.identity_state === "unresolved" || !r.lead_addr) continue;
    noteLiveLead(String(r.lead_addr).trim(), String(r.machine || "").trim(), String(r.project || "").trim());
  }
  for (let i = 0; i < allAssigns.length; i += 1) {
    const row = allAssigns[i];
    if (!row || row.identity_state === "unresolved" || !row.lead_addr) continue;
    noteLiveLead(String(row.lead_addr).trim(), String(row.machine || "").trim(), String(row.project || "").trim());
  }

  return ctxBase;
}

function resolveBeadLeadState(bead, ctx, visited = new Set()) {
  if (!bead || !bead.id || bead.status === "closed") {
    return { mustHumanAct: false, liveLead: false, explicitHuman: false, reason: "closed" };
  }
  const bid = String(bead.id);
  if (visited.has(bid)) return null;
  visited.add(bid);

  const latestRun = ctx.latestRunsByBead[bid] || null;
  const assignment = ctx.assignmentsByBead[bid] || null;
  const directLead = String((latestRun ? latestRun.lead_addr : assignment?.lead_addr) || "").trim();
  const directUnresolved = Boolean(
    latestRun
      ? latestRun.identity_state === "unresolved"
      : assignment?.identity_state === "unresolved",
  );
  const directMachine = String(latestRun?.machine || assignment?.machine || "").trim();

  if (directLead === HUMAN_SENTINEL) {
    return { mustHumanAct: true, liveLead: false, explicitHuman: true, reason: "explicit_human_lead" };
  }
  if (assignment?.owner === HUMAN_SENTINEL || bead.assignee === HUMAN_SENTINEL) {
    return { mustHumanAct: true, liveLead: false, explicitHuman: true, reason: "explicit_human_owner" };
  }
  if (directLead) {
    if (isLeadAddressLive(directLead, ctx, { unresolved: directUnresolved, machine: directMachine })) {
      return { mustHumanAct: false, liveLead: true, explicitHuman: false, reason: "live_direct_lead" };
    }
    const directProj = beadProjectSlugLocal(bead) || String(latestRun?.project || assignment?.project || "").trim();
    if (directProj && ctx.liveLeadsByProject.get(directProj)?.size > 0) {
      return { mustHumanAct: false, liveLead: true, explicitHuman: false, reason: "live_project_lead_handoff" };
    }
    return { mustHumanAct: true, liveLead: false, explicitHuman: false, reason: "dead_direct_lead" };
  }

  const directTerm = String((latestRun?.terminal || assignment?.terminal) || "").trim();
  if (directTerm && !directUnresolved && isLiveLeadTerminal(directTerm, ctx, { machine: directMachine })) {
    return { mustHumanAct: false, liveLead: true, explicitHuman: false, reason: "live_lead_terminal" };
  }

  const pids = beadParentIds(bead);
  for (let i = 0; i < pids.length; i += 1) {
    const pid = pids[i];
    const parentBead = ctx.beadById.get(pid) || null;
    if (parentBead) {
      const pRes = resolveBeadLeadState(parentBead, ctx, visited);
      if (pRes) {
        if (pRes.explicitHuman) {
          return { mustHumanAct: true, liveLead: false, explicitHuman: true, reason: "parent_explicit_human" };
        }
        if (pRes.liveLead) {
          return { mustHumanAct: false, liveLead: true, explicitHuman: false, reason: "parent_live_lead" };
        }
      }
    } else {
      const pRun = ctx.latestRunsByBead[pid] || null;
      const pAssign = ctx.assignmentsByBead[pid] || null;
      const pLead = String((pRun ? pRun.lead_addr : pAssign?.lead_addr) || "").trim();
      const pUnres = Boolean(pRun ? pRun.identity_state === "unresolved" : pAssign?.identity_state === "unresolved");
      const pMach = String(pRun?.machine || pAssign?.machine || "").trim();
      if (pLead === HUMAN_SENTINEL) {
        return { mustHumanAct: true, liveLead: false, explicitHuman: true, reason: "parent_explicit_human" };
      }
      if (pLead && isLeadAddressLive(pLead, ctx, { unresolved: pUnres, machine: pMach })) {
        return { mustHumanAct: false, liveLead: true, explicitHuman: false, reason: "parent_live_lead" };
      }
      const pTerm = String((pRun?.terminal || pAssign?.terminal) || "").trim();
      if (pTerm && !pUnres && isLiveLeadTerminal(pTerm, ctx, { machine: pMach })) {
        return { mustHumanAct: false, liveLead: true, explicitHuman: false, reason: "parent_live_lead_terminal" };
      }
    }

    const siblings = ctx.allChildrenByParent.get(pid) || [];
    for (let j = 0; j < siblings.length; j += 1) {
      const sib = siblings[j];
      if (!sib?.id || sib.id === bid) continue;
      const sRun = ctx.latestRunsByBead[sib.id] || null;
      const sAssign = ctx.assignmentsByBead[sib.id] || null;
      const sLead = String((sRun ? sRun.lead_addr : sAssign?.lead_addr) || "").trim();
      const sUnres = Boolean(sRun ? sRun.identity_state === "unresolved" : sAssign?.identity_state === "unresolved");
      const sMach = String(sRun?.machine || sAssign?.machine || "").trim();
      if (sLead && sLead !== HUMAN_SENTINEL && isLeadAddressLive(sLead, ctx, { unresolved: sUnres, machine: sMach })) {
        return { mustHumanAct: false, liveLead: true, explicitHuman: false, reason: "parent_sibling_live_lead" };
      }
    }
  }

  const ownerSlug = String(
    assignment?.owner || bead.assignee || beadAgentSlugLocal(bead.labels) || "",
  ).trim();
  const proj = beadProjectSlugLocal(bead) || String(assignment?.project || "").trim();
  if (!latestRun && ownerSlug !== HUMAN_SENTINEL) {
    if (ownerSlug) {
      const key = proj ? `${proj}\0${ownerSlug}` : `*\0${ownerSlug}`;
      const matches = ctx.liveAgentsByKey.get(key) || [];
      for (let i = 0; i < matches.length; i += 1) {
        const entry = matches[i];
        if (entry.leadAddr === HUMAN_SENTINEL) continue;
        if (!entry.leadAddr || isLeadAddressLive(entry.leadAddr, ctx, { machine: entry.machine })) {
          return { mustHumanAct: false, liveLead: true, explicitHuman: false, reason: "live_owner_agent" };
        }
      }
    }
    if (proj && ctx.liveLeadsByProject.get(proj)?.size > 0) {
      return { mustHumanAct: false, liveLead: true, explicitHuman: false, reason: "live_project_lead" };
    }
  }

  return { mustHumanAct: true, liveLead: false, explicitHuman: false, reason: "no_live_lead" };
}

export function resolveBeadOwnership(bead, state, opts = {}) {
  const ctx = buildReviewOwnershipContext(
    state,
    opts?.terminals ?? state?.terminals,
    opts,
  );
  return resolveBeadLeadState(bead, ctx, new Set());
}

export function operatorMustActOnReview(bead, state, opts = {}) {
  return resolveBeadOwnership(bead, state, opts).mustHumanAct;
}

export function operatorMustActOnWaitingParent(bead, openChildren, state, opts = {}) {
  const ctx = buildReviewOwnershipContext(
    state,
    opts?.terminals ?? state?.terminals,
    opts,
  );
  const res = resolveBeadLeadState(bead, ctx, new Set());
  if (res.explicitHuman) return true;
  if (res.liveLead) return false;

  const bid = String(bead?.id || "");
  for (let i = 0; i < (Array.isArray(openChildren) ? openChildren.length : 0); i += 1) {
    const child = openChildren[i];
    if (!child?.id) continue;
    const cRes = resolveBeadLeadState(child, ctx, bid ? new Set([bid]) : new Set());
    if (cRes && cRes.liveLead) return false;
  }
  return true;
}
