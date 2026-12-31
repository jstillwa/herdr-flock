// Lead lookup, Flock rollup, agent tree building, sorting, and state lookup helpers.

import { shared } from "herdr";
import { SHARED_KEYS, SENTINELS } from "../../constants.js";
import { statusMeta, isFinishedTempRun } from "./status.js";
import { isBeadIncompleteOpen } from "./beads.js";
import {
  getIdentityContext,
  isCanonicalMachine,
  isCanonicalTerminal,
  machineDisplayLabel,
  normalizeTerminalAddress,
  routeForCanonicalTerminal,
} from "./queue.js";

export function findParentLeadCard(card, leadsByAddr, leadsByProject, leadsByCanonical = null) {
  if (!card || card.isLead) return null;
  const parentCanonical = String(card.parentCanonical || "").trim();
  if (parentCanonical && leadsByCanonical) {
    const canonMatch = leadsByCanonical[parentCanonical];
    if (canonMatch && canonMatch.address !== card.address) {
      return canonMatch;
    }
    return null;
  }
  const parentAddr = String(card.parentTerminal || "").trim();
  if (parentAddr) {
    if (card.canonicalAddress) {
      return null;
    }
    if (leadsByAddr[parentAddr] && leadsByAddr[parentAddr].address !== card.address) {
      return leadsByAddr[parentAddr];
    }
    if (!parentAddr.includes("/") && card.machine) {
      const qualified = `${card.machine}/${parentAddr}`;
      if (leadsByAddr[qualified] && leadsByAddr[qualified].address !== card.address) {
        return leadsByAddr[qualified];
      }
    }
    if (parentAddr.includes("/")) {
      const slashIdx = parentAddr.indexOf("/");
      const prefix = parentAddr.slice(0, slashIdx);
      const bare = parentAddr.slice(slashIdx + 1);
      const bareCandidate = leadsByAddr[bare];
      if (
        bareCandidate &&
        bareCandidate.address !== card.address &&
        prefix === bareCandidate.machine
      ) {
        return bareCandidate;
      }
    }
    return null;
  }
  const proj = String(card.project || "").trim();
  if (proj && leadsByProject[proj] && leadsByProject[proj].address !== card.address) {
    return leadsByProject[proj];
  }
  return null;
}

export function buildLeadLookup(cards) {
  const leadsByAddr = {};
  const leadsByCanonical = {};
  const leadsByProject = {};
  for (const card of cards) {
    if (!card?.isLead || !card?.address) continue;
    leadsByAddr[card.address] = card;
    if (card.canonicalAddress && isCanonicalTerminal(card.canonicalAddress)) {
      leadsByCanonical[card.canonicalAddress] = card;
    }
    if (card.project && !leadsByProject[card.project]) {
      leadsByProject[card.project] = card;
    }
  }
  return { leadsByAddr, leadsByCanonical, leadsByProject };
}

export function applyFlockRollup(cards) {
  if (globalThis.__HERDR_PERF_COUNTERS__) {
    globalThis.__HERDR_PERF_COUNTERS__.applyFlockRollup =
      (globalThis.__HERDR_PERF_COUNTERS__.applyFlockRollup || 0) + 1;
  }
  if (!Array.isArray(cards) || cards.length === 0) return {};
  const { leadsByAddr, leadsByCanonical, leadsByProject } = buildLeadLookup(cards);
  const childrenByLead = {};

  for (const card of cards) {
    if (!card) continue;
    if (card.directSubagentCount === undefined) {
      card.directSubagentCount = Math.max(
        0,
        Number(card.subagentCount ?? card.statusExtra?.subagentCount ?? card.activity?.subagents) || 0,
      );
    }
    if (card.bgJobCount === undefined) {
      card.bgJobCount = Math.max(
        0,
        Number(card.statusExtra?.bgJobCount ?? card.activity?.bg_jobs) || 0,
      );
    }
    if (card.beadOpen === undefined) {
      card.beadOpen = Boolean(card.statusExtra?.beadOpen ?? (card.beadId && isBeadIncompleteOpen(card.bead)));
    }
    if (card.directActivitySummary === undefined) {
      card.directActivitySummary = String(
        card.activitySummary ?? card.statusExtra?.activitySummary ?? card.activity?.summary ?? "",
      ).trim();
    }
    const baseExtra = {
      subagentCount: card.directSubagentCount,
      bgJobCount: card.bgJobCount,
      beadOpen: card.beadOpen,
      activitySummary: card.directActivitySummary,
    };
    card.subagentCount = card.directSubagentCount;
    card.childActiveCount = 0;
    card.childBlockedCount = 0;
    card.activitySummary = card.directActivitySummary;
    card.statusExtra = baseExtra;
    if (!card.isLead || !card.address) {
      card.status = statusMeta({}, card.oscStatus, card.runStatus, baseExtra);
    }
  }

  for (const card of cards) {
    const lead = findParentLeadCard(card, leadsByAddr, leadsByProject, leadsByCanonical);
    if (lead) {
      if (!childrenByLead[lead.address]) childrenByLead[lead.address] = [];
      childrenByLead[lead.address].push(card);
    }
  }

  for (const lead of Object.values(leadsByAddr)) {
    const kids = childrenByLead[lead.address] || [];
    let childActiveCount = 0;
    let childBlockedCount = 0;
    const activeNames = [];
    for (const kid of kids) {
      if (isFinishedTempRun(kid.runStatus || kid.run?.status, kid.isPersistent)) continue;
      const kKey = kid.status?.key;
      if (kKey === "working" || kKey === "subagents") {
        childActiveCount += 1;
        if (activeNames.length < 3 && kid.displayName) activeNames.push(kid.displayName);
      } else if (kKey === "blocked") {
        childBlockedCount += 1;
      }
    }
    lead.childActiveCount = childActiveCount;
    lead.childBlockedCount = childBlockedCount;
    lead.subagentCount = lead.directSubagentCount + childActiveCount;
    let summary = lead.directActivitySummary;
    if (childActiveCount > 0) {
      const flockPart = `${childActiveCount} active worker${childActiveCount === 1 ? "" : "s"}${activeNames.length ? `: ${activeNames.join(", ")}` : ""}`;
      summary = summary ? `${summary}; ${flockPart}` : flockPart;
    }
    lead.activitySummary = summary;
    lead.statusExtra = {
      subagentCount: lead.subagentCount,
      bgJobCount: lead.bgJobCount,
      beadOpen: lead.beadOpen,
      activitySummary: summary,
    };
    lead.status = statusMeta({}, lead.oscStatus, lead.runStatus, lead.statusExtra);
  }

  return childrenByLead;
}

export function buildAgentTree(sortedCards, opts = {}) {
  const cards = Array.isArray(sortedCards) ? sortedCards : [];
  const { leadsByAddr, leadsByCanonical, leadsByProject } = buildLeadLookup(cards);
  if (!opts?.skipRollup) applyFlockRollup(cards);

  const childrenByLead = {};
  const topLevel = [];
  for (const card of cards) {
    const lead = findParentLeadCard(card, leadsByAddr, leadsByProject, leadsByCanonical);
    if (lead) {
      if (!childrenByLead[lead.address]) childrenByLead[lead.address] = [];
      childrenByLead[lead.address].push(card);
    } else {
      topLevel.push(card);
    }
  }

  const rows = [];
  for (const card of topLevel) {
    const children = card.isLead ? (childrenByLead[card.address] || []) : [];
    rows.push({
      card,
      depth: 0,
      isGroupLead: card.isLead && children.length > 0,
      childCount: children.length,
      parentAddress: "",
    });
    for (const child of children) {
      rows.push({
        card: child,
        depth: 1,
        isGroupLead: false,
        childCount: 0,
        parentAddress: card.address,
      });
    }
  }
  return rows;
}

export function buildTeamChildEntry(card) {
  if (!card) return null;
  const labels = card.labels || {};
  const run = card.run || card.unresolvedRun || null;
  return {
    address: card.address || "",
    displayName: card.displayName || card.address || "",
    agentSlug: card.agentSlug || "",
    role: card.role || card.profile?.role || labels["team.role"] || "",
    machine: card.machine || "",
    beadId: card.beadId || "",
    runId: run?.id || "",
    isTemp: Boolean(labels["team.temp"] === "1" || run?.is_temp === true),
    hasExplicitAgent: Boolean(labels["team.agent"] || run?.agent || card.profile),
  };
}

export function collectChildrenByLeadAddr(treeRows) {
  const childrenByLeadAddr = {};
  for (const r of treeRows || []) {
    if (r.depth === 1 && r.parentAddress && r.card) {
      if (!childrenByLeadAddr[r.parentAddress]) childrenByLeadAddr[r.parentAddress] = [];
      childrenByLeadAddr[r.parentAddress].push(buildTeamChildEntry(r.card));
    }
  }
  return childrenByLeadAddr;
}

export function isAttentionFirstEnabled() {
  return Boolean(shared(SHARED_KEYS.ATTENTION_FIRST));
}

export function compareAgentCards(t, a, b, opts = {}) {
  const attentionFirst =
    typeof opts?.attentionFirst === "boolean"
      ? opts.attentionFirst
      : isAttentionFirstEnabled();

  if (attentionFirst) {
    const rankOf = (item) => {
      if (item?.status && typeof item.status.rank === "number") return item.status.rank;
      return statusMeta(t || {}, item?.oscStatus, item?.runStatus, item?.statusExtra || {}).rank;
    };
    const ra = rankOf(a);
    const rb = rankOf(b);
    if (rb !== ra) return rb - ra;
    const seqA = Number(a?.seq) || 0;
    const seqB = Number(b?.seq) || 0;
    if (seqB !== seqA) return seqB - seqA;
    const nameCmp = String(a?.displayName || "").localeCompare(String(b?.displayName || ""));
    if (nameCmp !== 0) return nameCmp;
    return String(a?.address || "").localeCompare(String(b?.address || ""));
  }

  const aPinned = Boolean(a?.pinned);
  const bPinned = Boolean(b?.pinned);
  if (aPinned !== bPinned) return aPinned ? -1 : 1;

  const aHasIdx = Number.isInteger(a?.agentIndex) && a.agentIndex >= 0;
  const bHasIdx = Number.isInteger(b?.agentIndex) && b.agentIndex >= 0;
  if (aHasIdx && bHasIdx) {
    if (a.agentIndex !== b.agentIndex) return a.agentIndex - b.agentIndex;
  } else if (aHasIdx !== bHasIdx) {
    return aHasIdx ? -1 : 1;
  }

  const machA = String(a?.machine || "local");
  const machB = String(b?.machine || "local");
  const aLocal = machA === "local";
  const bLocal = machB === "local";
  if (aLocal !== bLocal) return aLocal ? -1 : 1;
  const machCmp = machA.localeCompare(machB);
  if (machCmp !== 0) return machCmp;

  for (const [numField, strField] of [
    ["spaceIndex", "spaceKey"],
    ["tabIndex", "tabKey"],
    ["paneIndex", "paneKey"],
  ]) {
    const va = a?.[numField];
    const vb = b?.[numField];
    const aNum = typeof va === "number" && Number.isFinite(va);
    const bNum = typeof vb === "number" && Number.isFinite(vb);
    if (aNum && bNum) {
      if (va !== vb) return va - vb;
      continue;
    }
    if (aNum !== bNum) return aNum ? -1 : 1;
    const sa = String(a?.[strField] || "");
    const sb = String(b?.[strField] || "");
    if (sa && sb) {
      const cmp = sa.localeCompare(sb);
      if (cmp !== 0) return cmp;
    } else if (Boolean(sa) !== Boolean(sb)) {
      return sa ? -1 : 1;
    }
  }

  const nameCmp = String(a?.displayName || "").localeCompare(String(b?.displayName || ""));
  if (nameCmp !== 0) return nameCmp;
  return String(a?.address || "").localeCompare(String(b?.address || ""));
}

export function sortAgentCards(t, cards, opts = {}) {
  return [...(cards || [])].sort((a, b) => compareAgentCards(t, a, b, opts));
}

export function cardMatchesProject(card, project) {
  if (!project || project === SENTINELS.FILTER_ALL) return true;
  return card?.project === project;
}

export function findAgentState(state, agentSlug, _preferredScope = "") {
  const slug = String(agentSlug || "").trim();
  const list = Array.isArray(state?.agentStates) ? state.agentStates : [];
  const hasContent = (rec) =>
    Boolean(
      String(rec?.memory_md || "").trim() ||
      rec?.has_memory ||
      String(rec?.memory_preview || "").trim(),
    );

  if (!slug) {
    return {
      scope: "global",
      agent: "",
      memory_md: "",
      updated_at: "",
      found: false,
    };
  }

  const globalNonEmpty = list.find(
    (s) => s?.agent === slug && (s?.scope || "global") === "global" && hasContent(s),
  );
  if (globalNonEmpty) return { ...globalNonEmpty, scope: "global", found: true };

  const anyGlobal = list.find((s) => s?.agent === slug && (s?.scope || "global") === "global");
  if (anyGlobal) return { ...anyGlobal, scope: "global", found: true };

  return {
    scope: "global",
    agent: slug,
    memory_md: "",
    updated_at: "",
    found: false,
  };
}

function buildOrphanLiveLookups(cards, allTerminals, idCtx, prebuiltTermsByCanonical = null) {
  const { leadsByAddr, leadsByCanonical } = buildLeadLookup(cards);
  const liveTermSet = new Set();
  for (const card of cards || []) {
    if (card?.address) liveTermSet.add(card.address);
    if (card?.canonicalAddress) liveTermSet.add(card.canonicalAddress);
  }
  if (prebuiltTermsByCanonical instanceof Map) {
    for (const [canon, term] of prebuiltTermsByCanonical.entries()) {
      if (term?.state === "live") {
        liveTermSet.add(canon);
        const addr = String(term.address || "").trim();
        if (addr) liveTermSet.add(addr);
      }
    }
    for (const term of allTerminals || []) {
      if (term?.state === "live" && term?.address) {
        const addr = String(term.address).trim();
        if (addr) liveTermSet.add(addr);
      }
    }
  } else {
    for (const term of allTerminals || []) {
      if (term?.state !== "live") continue;
      const addr = String(term?.address || "").trim();
      if (!addr) continue;
      liveTermSet.add(addr);
      if (idCtx) {
        const norm = normalizeTerminalAddress(addr, idCtx);
        if (norm?.ok && norm.canonical) liveTermSet.add(norm.canonical);
      }
    }
  }
  return { leadsByAddr, leadsByCanonical, liveTermSet };
}

function buildOrphanMetaLookups(state, allTerminals, idCtx, prebuiltTermsByCanonical = null) {
  const termsByAddr = {};
  const termsByCanonicalMap = prebuiltTermsByCanonical instanceof Map ? prebuiltTermsByCanonical : new Map();
  const buildCanonMap = !(prebuiltTermsByCanonical instanceof Map);
  for (const term of allTerminals || []) {
    const addr = String(term?.address || "").trim();
    if (!addr) continue;
    if (!termsByAddr[addr] || term.state === "live") termsByAddr[addr] = term;
    if (buildCanonMap && idCtx) {
      const norm = normalizeTerminalAddress(addr, idCtx);
      if (norm?.ok && norm.canonical) {
        const prev = termsByCanonicalMap.get(norm.canonical);
        if (!prev || (prev.state !== "live" && term.state === "live")) {
          termsByCanonicalMap.set(norm.canonical, term);
        }
      }
    }
  }
  const latestRunByTerm = {};
  for (const run of state?.runs || []) {
    if (!run || run.identity_state === "unresolved") continue;
    const rTerm = String(run.terminal || "").trim();
    if (!rTerm) continue;
    const started = String(run.started_at || "");
    const prevRaw = latestRunByTerm[rTerm];
    if (!prevRaw || started > String(prevRaw.started_at || "")) {
      latestRunByTerm[rTerm] = run;
    }
    const norm = idCtx ? normalizeTerminalAddress(rTerm, idCtx) : null;
    if (norm?.ok && norm.canonical && norm.canonical !== rTerm) {
      const prevCanon = latestRunByTerm[norm.canonical];
      if (!prevCanon || started > String(prevCanon.started_at || "")) {
        latestRunByTerm[norm.canonical] = run;
      }
    }
  }
  const profilesBySlug = {};
  for (const p of state?.agentProfiles || []) {
    if (p?.slug) profilesBySlug[p.slug] = p;
  }
  return { termsByAddr, termsByCanonicalMap, latestRunByTerm, profilesBySlug };
}

function resolveOrphanParentKey(card, { leadsByAddr, leadsByCanonical, liveTermSet }) {
  if (!card || card.isLead) return null;
  const rawParent = String(card.parentTerminal || "").trim();
  const parentCanon = String(card.parentCanonical || "").trim();
  if ((!rawParent && !parentCanon) || rawParent === "human") return null;
  if (rawParent === card.address || (parentCanon && parentCanon === card.canonicalAddress)) return null;
  if (findParentLeadCard(card, leadsByAddr, {}, leadsByCanonical)) return null;
  if (parentCanon && liveTermSet.has(parentCanon)) return null;
  if (rawParent && liveTermSet.has(rawParent)) return null;
  if (rawParent && !rawParent.includes("/") && card.machine && liveTermSet.has(`${card.machine}/${rawParent}`)) {
    return null;
  }
  if (parentCanon) return { key: parentCanon, rawParent };
  if (rawParent.includes("/")) return { key: rawParent, rawParent };
  const qualMach = card.canonicalMachine || card.machine || "";
  return { key: qualMach ? `${qualMach}/${rawParent}` : rawParent, rawParent };
}

function resolveOrphanLeadMeta(groupKey, rawParent, kids, state, allTerminals, idCtx, lookups, t) {
  const { termsByAddr, termsByCanonicalMap, latestRunByTerm, profilesBySlug } = lookups;
  const deadTerm = termsByCanonicalMap.get(groupKey) || termsByAddr[groupKey] || termsByAddr[rawParent] || null;
  const deadRun = latestRunByTerm[groupKey] || latestRunByTerm[rawParent] || null;
  const firstKid = kids[0];
  const normKey = idCtx ? normalizeTerminalAddress(groupKey, idCtx) : null;
  const canonicalAddress = isCanonicalTerminal(groupKey)
    ? groupKey
    : (normKey?.ok && isCanonicalTerminal(normKey.canonical) ? normKey.canonical : "");
  const canonicalMachine = normKey?.ok && isCanonicalMachine(normKey.machine)
    ? normKey.machine
    : (isCanonicalMachine(deadRun?.machine) ? deadRun.machine : (firstKid.canonicalMachine || ""));
  const machine = canonicalMachine
    ? machineDisplayLabel(canonicalMachine, idCtx)
    : (groupKey.includes("/") ? groupKey.split("/")[0] : (firstKid.machine || "local"));
  const route = canonicalAddress && idCtx
    ? routeForCanonicalTerminal(canonicalAddress, idCtx, termsByCanonicalMap.size > 0 ? termsByCanonicalMap : allTerminals)
    : null;
  const uiAddress = (route?.ok && route.uiAddress)
    ? route.uiAddress
    : (deadTerm?.address || (canonicalAddress.includes("/") ? `${machine}/${canonicalAddress.slice(canonicalAddress.indexOf("/") + 1)}` : (rawParent || groupKey)));
  const project = String(deadTerm?.labels?.["team.project"] || deadRun?.project || kids.find((k) => k.project)?.project || "").trim();
  const matchingPreset = project ? (state?.teams || []).find((tm) => tm?.project === project || tm?.slug === project) : null;
  const agentSlug = String(deadTerm?.labels?.["team.agent"] || deadRun?.agent || matchingPreset?.lead || "").trim();
  const profile = (agentSlug && profilesBySlug[agentSlug]) || null;
  const cfgRepo = (machine && state?.config?.repos?.[machine]) || state?.config?.default_repo || "";
  const kidRepo = kids.find((k) => k.run?.repo)?.run?.repo || kids.find((k) => !k.run?.worktree && k.cwd)?.cwd || "";
  const repo = String(deadRun?.repo || deadTerm?.cwd || cfgRepo || kidRepo || "").trim();
  const harness = String(deadTerm?.labels?.["team.harness"] || deadRun?.harness || profile?.harness || "").trim();
  const model = String(deadTerm?.labels?.["team.model"] || deadRun?.model || profile?.model || "").trim();
  const thinking = String(deadTerm?.labels?.["team.thinking"] ?? deadRun?.thinking ?? profile?.thinking ?? "").trim();
  const bypassPermissions = Boolean(
    deadTerm?.labels?.["team.bypass"] === "1" || (deadRun?.bypass_permissions ?? profile?.bypass_permissions),
  );
  const displayName = String(deadTerm?.labels?.["team.title"] || profile?.display_name || agentSlug || uiAddress).trim();
  const role = String(profile?.role || deadTerm?.labels?.["team.role"] || "Lead").trim() || "Lead";
  const exitCode = deadTerm?.exit_code !== undefined && deadTerm?.exit_code !== null
    ? deadTerm.exit_code
    : (deadRun?.exit_code ?? null);
  const status = statusMeta(t || {}, "orphaned", "", { isOrphaned: true });

  return {
    address: uiAddress,
    canonicalAddress,
    canonicalMachine,
    machine,
    labels: deadTerm?.labels || {},
    run: deadRun,
    runStatus: deadRun?.status || "exited_unreported",
    agentSlug,
    profile,
    displayName,
    role,
    model,
    thinking,
    harness,
    oscStatus: "orphaned",
    beadId: "",
    bead: null,
    assignment: null,
    turn: deadTerm?.turn ?? deadRun?.last_turn ?? 0,
    startedAt: deadRun?.started_at || "",
    budget: { level: "ok", hasData: false },
    cwd: repo,
    repo,
    project,
    isLead: true,
    isOrphanedLead: true,
    orphanedExitCode: exitCode,
    orphanKey: groupKey,
    orphanedChildCount: kids.length,
    orphanedChildren: kids,
    isPersistent: true,
    parentTerminal: "",
    parentCanonical: "",
    bypassPermissions,
    directSubagentCount: 0,
    subagentCount: 0,
    bgJobCount: 0,
    beadOpen: false,
    directActivitySummary: "",
    activitySummary: "",
    childActiveCount: 0,
    childBlockedCount: 0,
    statusExtra: { isOrphaned: true },
    status,
    seq: Number.MAX_SAFE_INTEGER,
    focused: false,
  };
}

export function collectOrphanedLeadCards(cards, state, allTerminals, opts = {}) {
  const list = Array.isArray(cards) ? cards : [];
  if (list.length === 0) return [];
  const idCtx = opts?.idCtx !== undefined ? opts.idCtx : getIdentityContext(state);
  const prebuiltCanon = opts?.termsByCanonical instanceof Map ? opts.termsByCanonical : null;
  const liveLookups = buildOrphanLiveLookups(list, allTerminals, idCtx, prebuiltCanon);
  const groups = new Map();
  const rawParentByKey = {};
  for (const card of list) {
    const resolved = resolveOrphanParentKey(card, liveLookups);
    if (!resolved) continue;
    if (!groups.has(resolved.key)) {
      groups.set(resolved.key, []);
      rawParentByKey[resolved.key] = resolved.rawParent;
    }
    groups.get(resolved.key).push(card);
  }
  if (groups.size === 0) return [];
  const metaLookups = buildOrphanMetaLookups(state, allTerminals, idCtx, prebuiltCanon);
  const out = [];
  for (const [groupKey, kids] of groups.entries()) {
    out.push(resolveOrphanLeadMeta(groupKey, rawParentByKey[groupKey], kids, state, allTerminals, idCtx, metaLookups, opts?.t));
  }
  return out;
}
