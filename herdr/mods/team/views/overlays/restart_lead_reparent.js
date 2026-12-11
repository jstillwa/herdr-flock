// Idempotent auto re-parenting of live children onto a restarted or resumed Lead.

import { terminals } from "herdr";
import { runHc } from "../../client_transport.js";
import {
  getIdentityContext,
  isCanonicalTerminal,
  normalizeTerminalAddress,
  routeForCanonicalTerminal,
} from "../helpers.js";

function addAddrVariants(set, rawAddr, idCtx) {
  const clean = String(rawAddr || "").trim();
  if (!clean || clean === "human") return;
  set.add(clean);
  if (idCtx) {
    const norm = normalizeTerminalAddress(clean, idCtx);
    if (norm?.ok && norm.canonical) set.add(norm.canonical);
  }
}

function matchesAddressSet(rawAddr, addrSet, idCtx, machineHint = "") {
  const clean = String(rawAddr || "").trim();
  if (!clean || clean === "human") return false;
  if (addrSet.has(clean)) return true;
  if (!clean.includes("/") && machineHint && addrSet.has(`${machineHint}/${clean}`)) return true;
  if (idCtx) {
    const norm = normalizeTerminalAddress(clean, idCtx);
    if (norm?.ok && norm.canonical && addrSet.has(norm.canonical)) return true;
    if (!clean.includes("/") && machineHint) {
      const qual = normalizeTerminalAddress(`${machineHint}/${clean}`, idCtx);
      if (qual?.ok && qual.canonical && addrSet.has(qual.canonical)) return true;
    }
  }
  return false;
}

async function fetchFreshLiveTerminals(runHcFn, knownTerms, idCtx, sleepOpts) {
  let freshTerms = null;
  try {
    const lsRes = await runHcFn(["ls", "--all", "--json"], {
      timeoutMs: 5000,
      label: "hc ls --all --json",
      ...sleepOpts,
    });
    const raw = typeof lsRes === "string"
      ? lsRes
      : (lsRes?.code === undefined || lsRes.code === 0 ? String(lsRes?.stdout ?? "") : "");
    const parsed = raw.trim() ? JSON.parse(raw.trim()) : null;
    if (parsed && Array.isArray(parsed.terminals)) {
      freshTerms = parsed.terminals;
    }
  } catch {
    freshTerms = null;
  }
  const sourceTerms = freshTerms || knownTerms;
  const liveSet = new Set();
  for (const term of sourceTerms || []) {
    if (!term || term.state !== "live") continue;
    addAddrVariants(liveSet, term.address, idCtx);
  }
  return liveSet;
}

async function fetchFreshRuns(client, sleepOpts) {
  const fallbackRuns = Array.isArray(client?.state?.runs) ? client.state.runs : [];
  if (typeof client?.hubRequest !== "function") return fallbackRuns;
  try {
    const res = await client.hubRequest("GET", "/runs?limit=500", { opts: sleepOpts });
    if (Array.isArray(res?.items)) return res.items;
  } catch {
    // Fall back to cached runs if GET /runs fails
  }
  return fallbackRuns;
}

function isExitedLabelError(errMsg) {
  return /\b(?:not[_\s-]?found|no such|exited|finished|dead|unknown terminal)\b/i.test(String(errMsg || ""));
}

export async function reparentLiveChildrenToLead({
  client,
  oldLeadTargets = [],
  newLeadAddr,
  allTerminals = null,
  runs = null,
  sleepOpts = {},
  runHcFn = runHc,
} = {}) {
  const state = client?.snapshot?.() || client?.state || {};
  const idCtx = getIdentityContext(state);
  const rawNew = String(newLeadAddr || "").trim();
  const normNew = rawNew && idCtx && !isCanonicalTerminal(rawNew)
    ? normalizeTerminalAddress(rawNew, idCtx)
    : null;
  const newLeadCanonical = (normNew?.ok && normNew.canonical) ? normNew.canonical : rawNew;

  const result = {
    newLeadCanonical,
    reparentedTerminals: [],
    reparentedRuns: [],
    skippedExited: [],
    errors: [],
  };
  if (!newLeadCanonical) return result;

  const oldSet = new Set();
  for (const cand of Array.isArray(oldLeadTargets) ? oldLeadTargets : [oldLeadTargets]) {
    addAddrVariants(oldSet, cand, idCtx);
  }
  if (oldSet.size === 0 || oldSet.has(newLeadCanonical)) return result;

  const knownTerms = Array.isArray(allTerminals) ? allTerminals : (terminals() || []);
  const freshLiveSet = await fetchFreshLiveTerminals(runHcFn, knownTerms, idCtx, sleepOpts);
  const freshRuns = Array.isArray(runs) ? runs : await fetchFreshRuns(client, sleepOpts);

  const termsByCanon = new Map();
  for (const term of knownTerms) {
    if (!term?.address) continue;
    const norm = idCtx ? normalizeTerminalAddress(term.address, idCtx) : null;
    const key = (norm?.ok && norm.canonical) ? norm.canonical : term.address;
    if (!termsByCanon.has(key) || term.state === "live") {
      termsByCanon.set(key, term);
    }
  }

  const candidateTerms = new Map();
  for (const term of knownTerms) {
    if (!term?.address || term.state !== "live") continue;
    const parentLbl = String(term.labels?.["team.parent"] || "").trim();
    if (!matchesAddressSet(parentLbl, oldSet, idCtx, term.machine)) continue;
    const norm = idCtx ? normalizeTerminalAddress(term.address, idCtx) : null;
    const key = (norm?.ok && norm.canonical) ? norm.canonical : term.address;
    candidateTerms.set(key, { term, key, currentParent: parentLbl });
  }
  for (const r of freshRuns) {
    if (!r || (r.status !== "starting" && r.status !== "running")) continue;
    if (r.identity_state === "unresolved") continue;
    if (!matchesAddressSet(r.lead_addr, oldSet, idCtx, r.machine)) continue;
    const rTerm = String(r.terminal || "").trim();
    if (!rTerm) continue;
    const norm = idCtx ? normalizeTerminalAddress(rTerm, idCtx) : null;
    const key = (norm?.ok && norm.canonical) ? norm.canonical : rTerm;
    if (!candidateTerms.has(key)) {
      const matchedTerm = termsByCanon.get(key) || { address: rTerm, machine: r.machine, state: "live", labels: {} };
      candidateTerms.set(key, {
        term: matchedTerm,
        key,
        currentParent: String(matchedTerm.labels?.["team.parent"] || "").trim(),
      });
    }
  }

  const skippedSet = new Set();
  for (const { term, key, currentParent } of candidateTerms.values()) {
    if (!matchesAddressSet(key, freshLiveSet, idCtx, term.machine)) {
      skippedSet.add(key);
      result.skippedExited.push(key);
      continue;
    }
    if (currentParent === newLeadCanonical) continue;
    const route = idCtx && isCanonicalTerminal(key)
      ? routeForCanonicalTerminal(key, idCtx, knownTerms)
      : null;
    const hcTarget = (route?.ok && route.hcTarget) ? route.hcTarget : term.address;
    try {
      const lblRes = await runHcFn(["label", hcTarget, `team.parent=${newLeadCanonical}`], sleepOpts);
      if (lblRes && lblRes.code !== undefined && lblRes.code !== 0) {
        const msg = (lblRes.stderr || lblRes.stdout || `hc label exited ${lblRes.code}`).trim();
        if (isExitedLabelError(msg)) {
          skippedSet.add(key);
          result.skippedExited.push(key);
        } else {
          result.errors.push(`${hcTarget}: ${msg}`);
        }
      } else {
        result.reparentedTerminals.push(key);
      }
    } catch (e) {
      const msg = String(e?.message || e);
      if (isExitedLabelError(msg)) {
        skippedSet.add(key);
        result.skippedExited.push(key);
      } else {
        result.errors.push(`${hcTarget}: ${msg}`);
      }
    }
  }

  for (const r of freshRuns) {
    if (!r || !r.id) continue;
    if (r.status !== "starting" && r.status !== "running") continue;
    if (r.identity_state === "unresolved") continue;
    if (!matchesAddressSet(r.lead_addr, oldSet, idCtx, r.machine)) continue;
    if (String(r.lead_addr || "").trim() === newLeadCanonical) continue;
    const rTerm = String(r.terminal || "").trim();
    const norm = rTerm && idCtx ? normalizeTerminalAddress(rTerm, idCtx) : null;
    const termKey = (norm?.ok && norm.canonical) ? norm.canonical : rTerm;
    if (termKey) {
      if (skippedSet.has(termKey) || !matchesAddressSet(termKey, freshLiveSet, idCtx, r.machine)) {
        if (!skippedSet.has(termKey)) {
          skippedSet.add(termKey);
          result.skippedExited.push(termKey);
        }
        continue;
      }
    }
    try {
      if (typeof client?.updateRun === "function") {
        const updated = await client.updateRun(r.id, { lead_addr: newLeadCanonical }, sleepOpts);
        if (Array.isArray(client?.state?.runs)) {
          const idx = client.state.runs.findIndex((item) => item?.id === r.id);
          if (idx >= 0) {
            client.state.runs[idx] = updated || { ...client.state.runs[idx], lead_addr: newLeadCanonical };
          }
        }
        result.reparentedRuns.push(r.id);
      }
    } catch (e) {
      result.errors.push(`run ${r.id}: ${String(e?.detail || e?.message || e)}`);
    }
  }

  return result;
}
