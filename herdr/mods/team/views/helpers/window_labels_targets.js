// Target resolution, occupancy counting, and ownership helpers for Herdr window label sync.

import { isCanonicalMachine, machineDisplayLabel, normalizeTerminalAddress } from "./queue.js";

export function cleanStr(v) {
  return String(v ?? "").trim();
}

export function inferMachineFromSpaceId(id) {
  const clean = cleanStr(id);
  const slash = clean.indexOf("/");
  if (slash <= 0) return null;
  return clean.slice(0, slash);
}

export function addressAliases(addr, idCtx = null) {
  const clean = cleanStr(addr);
  if (!clean) return [];
  const out = [];
  const seen = new Set();
  const push = (val) => {
    const s = cleanStr(val);
    if (s && !seen.has(s)) {
      seen.add(s);
      out.push(s);
    }
  };
  push(clean);
  if (idCtx) {
    const norm = normalizeTerminalAddress(clean, idCtx);
    if (norm?.ok) {
      if (norm.canonical) push(norm.canonical);
      if (norm.isLocal && norm.terminalId) {
        push(norm.terminalId);
        push(`local/${norm.terminalId}`);
      }
      if (norm.uiAddress) push(norm.uiAddress);
    }
  } else if (!clean.includes("/")) {
    push(`local/${clean}`);
  } else if (clean.startsWith("local/")) {
    push(clean.slice(6));
  }
  return out;
}

export function buildHerdrSpaceIndex(spacesList, panesList, liveAgents, idCtx = null) {
  const spaceById = new Map();
  const tabById = new Map();
  const agentByAddr = new Map();
  const paneByTermAddr = new Map();

  for (const sp of Array.isArray(spacesList) ? spacesList : []) {
    if (!sp || !sp.id) continue;
    const spId = String(sp.id);
    spaceById.set(spId, sp);
    for (const tb of Array.isArray(sp.tabs) ? sp.tabs : []) {
      if (!tb || !tb.id) continue;
      tabById.set(String(tb.id), { space: sp, tab: tb });
    }
  }

  for (const ag of Array.isArray(liveAgents) ? liveAgents : []) {
    if (!ag || !ag.address) continue;
    for (const alias of addressAliases(ag.address, idCtx)) {
      if (!agentByAddr.has(alias)) agentByAddr.set(alias, ag);
    }
  }

  for (const p of Array.isArray(panesList) ? panesList : []) {
    if (!p || !p.terminal) continue;
    for (const alias of addressAliases(p.terminal, idCtx)) {
      if (!paneByTermAddr.has(alias)) paneByTermAddr.set(alias, p);
    }
  }

  return { spaceById, tabById, agentByAddr, paneByTermAddr };
}

function resolveMachinePrefix(address, term) {
  for (const cand of [cleanStr(address), cleanStr(term?.address)]) {
    if (!cand) continue;
    const slash = cand.indexOf("/");
    if (slash > 0) {
      const prefix = cand.slice(0, slash);
      if (prefix && prefix !== "local" && !isCanonicalMachine(prefix)) {
        return prefix;
      }
    }
  }
  const termMach = cleanStr(term?.machine);
  if (termMach && termMach !== "local" && !isCanonicalMachine(termMach)) {
    return termMach;
  }
  return "";
}

function qualifyHerdrId(rawId, machinePrefix) {
  const id = cleanStr(rawId);
  if (!id || id.includes("/") || !machinePrefix) return id;
  return `${machinePrefix}/${id}`;
}

export function resolveHerdrLabelTarget({
  address = "",
  canonicalAddress = "",
  agentEntry = null,
  term = null,
  spaceIndex = null,
} = {}) {
  if (!spaceIndex) return null;
  const cleanAddr = cleanStr(address);
  const cleanCanon = cleanStr(canonicalAddress);
  const ag = agentEntry ||
    (cleanCanon ? spaceIndex.agentByAddr.get(cleanCanon) : null) ||
    (cleanAddr ? spaceIndex.agentByAddr.get(cleanAddr) : null) ||
    null;
  const pane = (!ag?.tab)
    ? ((cleanCanon ? spaceIndex.paneByTermAddr.get(cleanCanon) : null) ||
       (cleanAddr ? spaceIndex.paneByTermAddr.get(cleanAddr) : null) ||
       null)
    : null;

  const machinePrefix = resolveMachinePrefix(cleanAddr, term);
  const rawTabId = cleanStr(ag?.tab || pane?.tab || term?.tab || term?.labels?.["herdr.tab"]);
  const rawSpaceId = cleanStr(ag?.space || term?.space || term?.labels?.["herdr.space"]);
  const tabId = qualifyHerdrId(rawTabId, machinePrefix);
  const spaceId = qualifyHerdrId(rawSpaceId, machinePrefix);

  const tabMatch =
    (tabId ? spaceIndex.tabById.get(tabId) : null) ||
    (rawTabId && rawTabId !== tabId ? spaceIndex.tabById.get(rawTabId) : null) ||
    null;
  const space =
    tabMatch?.space ||
    (spaceId ? spaceIndex.spaceById.get(spaceId) : null) ||
    (rawSpaceId && rawSpaceId !== spaceId ? spaceIndex.spaceById.get(rawSpaceId) : null) ||
    null;
  let tab = tabMatch?.tab || null;

  if (!tab && space && Array.isArray(space.tabs)) {
    if (tabId) {
      tab = space.tabs.find((tb) => {
        const id = String(tb?.id || "");
        return id === tabId || (rawTabId && id === rawTabId);
      }) || null;
    }
    if (!tab && Number.isInteger(ag?.tab_index)) {
      tab = space.tabs.find((tb) => tb?.index === ag.tab_index) || null;
    }
  }

  if (tab && tab.named) {
    const name = cleanStr(tab.name);
    const machine = space?.machine !== undefined
      ? space.machine
      : inferMachineFromSpaceId(tab.id);
    return {
      kind: "tab",
      id: String(tab.id),
      name,
      named: Boolean(name),
      spaceId: String(space?.id || spaceId || ""),
      tabId: String(tab.id),
      machine: machine || null,
    };
  }

  if (space) {
    const named = Boolean(space.named);
    const name = named ? cleanStr(space.name) : "";
    const machine = space.machine !== undefined
      ? space.machine
      : inferMachineFromSpaceId(space.id);
    return {
      kind: "space",
      id: String(space.id),
      name,
      named: Boolean(named && name),
      spaceId: String(space.id),
      tabId: String(tab?.id || tabId || ""),
      machine: machine || null,
    };
  }

  return null;
}

export function isHerdrTargetLayoutReady(target, connectedMachines = null, idCtx = null) {
  if (!target) return false;
  const list = Array.isArray(connectedMachines) ? connectedMachines : [];
  if (list.length === 0) return true;

  const rawMach = target.machine ?? inferMachineFromSpaceId(target.id);
  const isLocal = !rawMach || rawMach === "local";
  if (isLocal) {
    const localEntry = list.find((m) => m && (m.name === null || m.name === "local"));
    return localEntry ? localEntry.layout === "ready" : true;
  }

  let alias = String(rawMach);
  if (isCanonicalMachine(alias) && idCtx) {
    alias = machineDisplayLabel(alias, idCtx) || alias;
  }
  const remoteEntry = list.find((m) => m && (m.name === alias || m.name === rawMach));
  return remoteEntry ? remoteEntry.layout === "ready" : true;
}

export function computeCardTargetOwnership(cards) {
  const byTargetId = new Map();
  for (const card of Array.isArray(cards) ? cards : []) {
    const tid = cleanStr(card?.herdrTarget?.id);
    if (!tid) continue;
    let list = byTargetId.get(tid);
    if (!list) {
      list = [];
      byTargetId.set(tid, list);
    }
    list.push(card);
  }

  const ownerSet = new Set();
  for (const list of byTargetId.values()) {
    if (list.length === 1) {
      ownerSet.add(list[0]);
    }
  }
  return ownerSet;
}

function isShepherdEntry(entry) {
  return Boolean(entry && typeof entry === "object" && entry.labels?.["team.shepherd"] === "1");
}

function memberKeyForAddress(rawAddr, idCtx) {
  const clean = cleanStr(rawAddr);
  if (!clean) return "";
  if (idCtx) {
    const norm = normalizeTerminalAddress(clean, idCtx);
    if (norm?.ok && norm.canonical) return norm.canonical;
  }
  return clean.startsWith("local/") ? clean.slice(6) : clean;
}

export function countHerdrTargetOccupants({
  terms = [],
  liveAgs = [],
  pnList = [],
  spaceIndex = null,
  idCtx = null,
  targetAddr = "",
  targetCanonical = "",
} = {}) {
  const agentCountByTab = new Map();
  const spaceMembers = new Map();
  if (!spaceIndex) return { agentCountByTab, spaceMemberCountBySpace: new Map() };

  const addSpaceMember = (spId, key) => {
    if (!spId || !key) return;
    let set = spaceMembers.get(spId);
    if (!set) {
      set = new Set();
      spaceMembers.set(spId, set);
    }
    set.add(key);
  };

  const termsByAddr = new Map();
  const termsByCanonical = new Map();
  for (const t of Array.isArray(terms) ? terms : []) {
    const a = cleanStr(t?.address);
    if (!a) continue;
    if (!termsByAddr.has(a)) termsByAddr.set(a, t);
    if (idCtx) {
      const norm = normalizeTerminalAddress(a, idCtx);
      if (norm?.ok && norm.canonical) {
        const prev = termsByCanonical.get(norm.canonical);
        if (!prev || (prev.state !== "live" && t.state === "live")) {
          termsByCanonical.set(norm.canonical, t);
        }
      }
    }
  }

  const agentsByAddr = new Map();
  const agentsByCanonical = new Map();
  for (const ag of Array.isArray(liveAgs) ? liveAgs : []) {
    const a = cleanStr(ag?.address);
    if (!a) continue;
    if (!agentsByAddr.has(a)) agentsByAddr.set(a, ag);
    if (idCtx) {
      const norm = normalizeTerminalAddress(a, idCtx);
      if (norm?.ok && norm.canonical && !agentsByCanonical.has(norm.canonical)) {
        agentsByCanonical.set(norm.canonical, ag);
      }
    }
  }

  const addrSet = new Set();
  const seenCanon = new Set();
  const addEntry = (rawAddr) => {
    const clean = cleanStr(rawAddr);
    if (!clean) return;
    if (idCtx) {
      const norm = normalizeTerminalAddress(clean, idCtx);
      if (norm?.ok && norm.canonical) {
        if (seenCanon.has(norm.canonical)) return;
        seenCanon.add(norm.canonical);
        addrSet.add(termsByCanonical.get(norm.canonical)?.address || clean);
        return;
      }
    }
    addrSet.add(clean);
  };

  const targetKey = memberKeyForAddress(targetCanonical || targetAddr, idCtx);
  for (const term of Array.isArray(terms) ? terms : []) {
    if (!term?.address || term.state !== "live" || isShepherdEntry(term)) continue;
    const labels = term.labels || {};
    const isTeamWorker = Boolean(labels["team.run"] || labels["team.agent"] || labels["team.bead"]);
    const isAgent = Boolean(term.program?.agent) || isTeamWorker || (Boolean(term.status) && !term.program?.shell);
    const isTarget = Boolean(targetKey && memberKeyForAddress(term.address, idCtx) === targetKey);
    if (isAgent || isTarget) addEntry(term.address);
  }
  for (const ag of Array.isArray(liveAgs) ? liveAgs : []) {
    if (ag?.address && !isShepherdEntry(ag)) addEntry(ag.address);
  }

  for (const addr of addrSet) {
    const norm = idCtx ? normalizeTerminalAddress(addr, idCtx) : null;
    const canon = norm?.ok ? norm.canonical : "";
    const ag = agentsByAddr.get(addr) || (canon ? agentsByCanonical.get(canon) : null) || null;
    const term = termsByAddr.get(addr) || (canon ? termsByCanonical.get(canon) : null) || null;
    if (isShepherdEntry(term) || isShepherdEntry(ag)) continue;

    const resolved = resolveHerdrLabelTarget({
      address: addr,
      canonicalAddress: canon,
      agentEntry: ag,
      term,
      spaceIndex,
    });
    if (!resolved) continue;
    const spId = cleanStr(resolved.spaceId || (resolved.kind === "space" ? resolved.id : ""));
    const tbId = cleanStr(resolved.tabId || (resolved.kind === "tab" ? resolved.id : ""));
    addSpaceMember(spId, memberKeyForAddress(canon || addr, idCtx));
    if (tbId) {
      agentCountByTab.set(tbId, (agentCountByTab.get(tbId) || 0) + 1);
    }
  }

  for (const p of Array.isArray(pnList) ? pnList : []) {
    if (!p?.tab) continue;
    const tabMatch = spaceIndex.tabById.get(cleanStr(p.tab));
    const spId = cleanStr(tabMatch?.space?.id);
    if (!spId) continue;
    const key = p.terminal ? memberKeyForAddress(p.terminal, idCtx) : (p.pane ? `pane:${p.pane}` : "");
    addSpaceMember(spId, key);
  }

  const spaceMemberCountBySpace = new Map();
  for (const [spId, set] of spaceMembers.entries()) {
    spaceMemberCountBySpace.set(spId, set.size);
  }
  return { agentCountByTab, spaceMemberCountBySpace };
}

export function resolveExplicitRenameTarget({
  target = null,
  spaceIndex = null,
  agentCountByTab = new Map(),
  spaceMemberCountBySpace = new Map(),
} = {}) {
  if (!target || !spaceIndex) return { effectiveTarget: target, blockedShared: false };
  if (target.kind === "tab") {
    const tabAgents = agentCountByTab.get(target.id) || 0;
    return { effectiveTarget: target, blockedShared: tabAgents > 1 };
  }
  if (target.kind === "space") {
    const space = spaceIndex.spaceById.get(target.id) || null;
    const tabCount = Array.isArray(space?.tabs) ? space.tabs.length : 0;
    const spaceOccupants = spaceMemberCountBySpace.get(target.id) || 0;
    if (tabCount > 1 || spaceOccupants > 1) {
      const candidateTabId = cleanStr(target.tabId);
      const tabMatch = candidateTabId ? spaceIndex.tabById.get(candidateTabId) : null;
      const tab = tabMatch?.tab || (
        Array.isArray(space?.tabs) && candidateTabId
          ? space.tabs.find((tb) => String(tb?.id || "") === candidateTabId) || null
          : null
      );
      const tabAgents = candidateTabId ? (agentCountByTab.get(candidateTabId) || 0) : 0;
      if (tab && tabAgents <= 1) {
        const tabName = cleanStr(tab.name);
        const tabNamed = Boolean(tab.named && tabName);
        return {
          effectiveTarget: {
            kind: "tab",
            id: String(tab.id),
            name: tabNamed ? tabName : "",
            named: tabNamed,
            spaceId: String(space?.id || target.spaceId || target.id),
            tabId: String(tab.id),
            machine: target.machine ?? (space?.machine !== undefined ? space.machine : inferMachineFromSpaceId(tab.id)),
          },
          blockedShared: false,
        };
      }
      return { effectiveTarget: target, blockedShared: true };
    }
  }
  return { effectiveTarget: target, blockedShared: false };
}
