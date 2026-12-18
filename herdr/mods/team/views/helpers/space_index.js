// Pure single-pass per-frame Herdr Space entry index (acyclic leaf shared by the Spaces
// launcher, space-menu overlay, Other open spaces footer, and launch-dialog pickers).

import { isShellProgram, isTerminalLive } from "./terminal_kind.js";

export function sanitizeSpaceGroupId(raw) {
  const clean = String(raw ?? "")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "-")
    .replace(/^-+|-+$/g, "");
  return clean || "space";
}

export function cleanStr(v) {
  return String(v ?? "").trim();
}

// Toast/label-safe text: control characters stripped and length bounded.
export function displayLabel(raw, fallback = "space", maxLen = 80) {
  const text = String(raw ?? "").replace(/[\x00-\x1f\x7f]+/g, " ").trim();
  return (text || fallback).slice(0, maxLen);
}

function idMachinePrefix(id) {
  const clean = cleanStr(id);
  const slash = clean.indexOf("/");
  return slash > 0 ? clean.slice(0, slash) : "";
}

function bareIdOf(id) {
  const clean = cleanStr(id);
  const slash = clean.indexOf("/");
  return slash > 0 ? clean.slice(slash + 1) : clean;
}

function isLocalMachineName(name) {
  const clean = cleanStr(name);
  return !clean || clean === "local";
}

// Canonical Herdr machine key: "local" for the local machine, otherwise the trimmed name.
export function machineKey(machine) {
  return isLocalMachineName(machine) ? "local" : cleanStr(machine);
}

// Launch dialogs use "default" as an alias for this machine.
export function launchMachineKey(machine) {
  return cleanStr(machine) === "default" ? "local" : machineKey(machine);
}

// Accepts a SpaceEntry or a { id, bareId, machine, repo } boundSpace prop.
// Only explicit space folders bind; cwd-inferred (OSC-7) folders never do.
export function createSpaceBinding(raw) {
  if (!raw || typeof raw !== "object") return null;
  const id = cleanStr(raw.id);
  if (!id) return null;
  const isEntry = Object.prototype.hasOwnProperty.call(raw, "hasExplicitFolder");
  if (isEntry && !raw.hasExplicitFolder) return null;
  const repo = cleanStr(isEntry ? raw.folder : raw.repo);
  if (!repo) return null;
  const bareId = cleanStr(raw.bareId) || bareIdOf(id);
  const machine = launchMachineKey(raw.machine || idMachinePrefix(id));
  return { id, bareId, machine, repo };
}

export function spaceMachineName(sp) {
  const raw = cleanStr(sp?.machine) || idMachinePrefix(sp?.id);
  return isLocalMachineName(raw) ? "local" : raw;
}

function findMachineRecord(connectedMachines, machineName) {
  const list = Array.isArray(connectedMachines) ? connectedMachines : [];
  const local = isLocalMachineName(machineName);
  for (let i = 0; i < list.length; i += 1) {
    const m = list[i];
    if (!m) continue;
    if (local ? isLocalMachineName(m.name) : m.name === machineName) return m;
  }
  return null;
}

// Ready only when the machine's layout is "ready". A remote machine missing from a
// non-empty machines() list is never silently ready; an unlisted local machine is.
export function resolveSpaceReadiness(connectedMachines, machineName) {
  const list = Array.isArray(connectedMachines) ? connectedMachines : [];
  if (list.length === 0) return { ready: true, offline: false, reason: "" };
  const label = isLocalMachineName(machineName) ? "local" : displayLabel(machineName, "unknown", 40);
  const rec = findMachineRecord(list, machineName);
  if (!rec) {
    if (isLocalMachineName(machineName)) return { ready: true, offline: false, reason: "" };
    return { ready: false, offline: true, reason: `Machine "${label}" is not connected` };
  }
  if (rec.layout === "ready") return { ready: true, offline: false, reason: "" };
  if (rec.layout === "unavailable") {
    return { ready: false, offline: true, reason: `Machine "${label}" is unavailable` };
  }
  return { ready: false, offline: false, reason: `Machine "${label}" layout is still loading` };
}

export function folderBaseName(folder) {
  const parts = cleanStr(folder).split(/[\\/]/).filter(Boolean);
  return parts.length > 0 ? parts[parts.length - 1] : "";
}

function pickActiveTab(tabs) {
  for (let i = 0; i < tabs.length; i += 1) {
    if (tabs[i]?.active) return tabs[i];
  }
  return tabs.length === 1 ? tabs[0] : null;
}

function makeEntry(sp, connectedMachines, order) {
  const id = cleanStr(sp.id);
  const machine = spaceMachineName(sp);
  const folder = cleanStr(sp.folder);
  const tabs = Array.isArray(sp.tabs) ? sp.tabs : [];
  const readiness = resolveSpaceReadiness(connectedMachines, machine);
  const bareId = bareIdOf(id);
  const activeTab = pickActiveTab(tabs);
  return {
    id,
    bareId,
    safeId: sanitizeSpaceGroupId(id),
    order,
    name: cleanStr(sp.name) || folderBaseName(folder) || bareId,
    folder,
    fallbackCwd: "",
    effectiveFolder: folder,
    hasExplicitFolder: Boolean(folder),
    machine,
    isRemote: machine !== "local",
    branch: cleanStr(sp.branch),
    active: Boolean(sp.active),
    status: cleanStr(sp.status),
    tabCount: tabs.length,
    ready: readiness.ready,
    offline: readiness.offline,
    offlineReason: readiness.reason,
    activeTabId: activeTab ? cleanStr(activeTab.id) : "",
    activeTerminalAddr: "",
    activeTerminalIsShell: false,
    agentCount: 0,
    shellCount: 0,
    inferredProject: "",
  };
}

// GPUI ids must be unique per frame: distinct space ids that sanitize to the same safeId get -2, -3, ...
function uniqueSafeId(safeId, usedSafeIds) {
  let out = safeId;
  for (let n = 2; usedSafeIds.has(out); n += 1) out = `${safeId}-${n}`;
  usedSafeIds.add(out);
  return out;
}

export function spaceFolderLabel(entry, cwdSuffix = " (cwd)") {
  if (entry?.folder) return entry.folder;
  return entry?.fallbackCwd ? `${entry.fallbackCwd}${cwdSuffix}` : "(no folder)";
}

export function spaceTabWord(entry) {
  const n = Number(entry?.tabCount) || 0;
  return n === 1 ? "1 tab" : `${n} tabs`;
}

// Offline -> blocked, loading -> working, ready -> liveColor with a live active tab (else dim).
export function spaceStatusColor(t, entry, liveColor) {
  if (entry?.offline) return t.blocked;
  if (!entry?.ready) return t.working;
  return entry.activeTerminalAddr ? liveColor : t.dim;
}

function lookupTerm(termByAddr, addr) {
  const clean = cleanStr(addr);
  if (!clean) return null;
  return termByAddr.get(clean) || null;
}

function indexTermAddr(termByAddr, addr, term) {
  termByAddr.set(addr, term);
  if (!addr.includes("/")) termByAddr.set(`local/${addr}`, term);
  else if (addr.startsWith("local/")) termByAddr.set(addr.slice(6), term);
}

// A terminal's space: its pane's tab when known, else its `space` / herdr.space label scoped
// to the terminal's own machine (a remote terminal never resolves to a local space). The pane
// maps default to the ones buildSpaceEntryIndex recorded on the index.
export function resolveTermSpaceEntry(
  spaceEntryIndex,
  term,
  { tabOfTerm = spaceEntryIndex?.tabOfTerm, entryByTabId = spaceEntryIndex?.entryByTabId } = {},
) {
  const addr = cleanStr(term?.address);
  const tabId = addr && tabOfTerm instanceof Map ? tabOfTerm.get(addr) : "";
  if (tabId && entryByTabId instanceof Map && entryByTabId.has(tabId)) return entryByTabId.get(tabId);
  const rawSpace = cleanStr(term?.space || term?.labels?.["herdr.space"]);
  if (!rawSpace) return null;
  return resolveSpaceEntry(spaceEntryIndex, rawSpace, rawSpace.includes("/") ? "" : (idMachinePrefix(addr) || "local"));
}

// Qualified candidates are self-scoped; bare candidates resolve only on the card's machine.
export function resolveCardSpaceEntry(card, spaceEntryIndex) {
  const machine = cleanStr(card?.machine || card?.herdrTarget?.machine || idMachinePrefix(card?.address)) || "local";
  for (const raw of [card?.herdrTarget?.spaceId, card?.spaceKey, card?.labels?.["herdr.space"]]) {
    const cand = cleanStr(raw);
    if (!cand) continue;
    const entry = resolveSpaceEntry(spaceEntryIndex, cand, cand.includes("/") ? "" : machine);
    if (entry) return entry;
  }
  return null;
}

function indexPanes(panesList) {
  const tabOfTerm = new Map();
  const termsByTab = new Map();
  for (const p of Array.isArray(panesList) ? panesList : []) {
    const termAddr = cleanStr(p?.terminal);
    const tabId = cleanStr(p?.tab);
    if (!termAddr || !tabId) continue;
    if (!tabOfTerm.has(termAddr)) tabOfTerm.set(termAddr, tabId);
    let list = termsByTab.get(tabId);
    if (!list) {
      list = [];
      termsByTab.set(tabId, list);
    }
    list.push(termAddr);
  }
  return { tabOfTerm, termsByTab };
}

function fillActiveTerminals(entries, termsByTab, termByAddr) {
  for (let i = 0; i < entries.length; i += 1) {
    const entry = entries[i];
    if (!entry.activeTabId) continue;
    const tabTerms = termsByTab.get(entry.activeTabId) || [];
    for (let j = 0; j < tabTerms.length; j += 1) {
      const term = lookupTerm(termByAddr, tabTerms[j]);
      if (!term || !isTerminalLive(term)) continue;
      entry.activeTerminalAddr = cleanStr(term.address) || tabTerms[j];
      entry.activeTerminalIsShell = isShellProgram(term);
      entry.fallbackCwd = cleanStr(term.cwd);
      if (!entry.hasExplicitFolder) entry.effectiveFolder = entry.fallbackCwd;
      break;
    }
  }
}

export function buildSpaceEntryIndex({
  spacesList = [],
  allTerminals = [],
  panesList = [],
  connectedMachines = [],
  cards = [],
} = {}) {
  const entries = [];
  const byId = new Map();
  const entryByTabId = new Map();
  const usedSafeIds = new Set();
  const spaces = Array.isArray(spacesList) ? spacesList : [];
  for (let i = 0; i < spaces.length; i += 1) {
    const sp = spaces[i];
    if (!sp || !cleanStr(sp.id)) continue;
    const entry = makeEntry(sp, connectedMachines, i);
    if (byId.has(entry.id)) continue;
    entry.safeId = uniqueSafeId(entry.safeId, usedSafeIds);
    entries.push(entry);
    byId.set(entry.id, entry);
    for (const tb of Array.isArray(sp.tabs) ? sp.tabs : []) {
      const tabId = cleanStr(tb?.id);
      if (tabId) entryByTabId.set(tabId, entry);
    }
  }
  const { tabOfTerm, termsByTab } = indexPanes(panesList);
  const index = { entries, byId, tabOfTerm, entryByTabId, spacesWithAgents: new Set(), spaceIdByCard: new Map() };

  // Single terminals pass: address index plus per-space live shell counts.
  const termByAddr = new Map();
  for (const term of Array.isArray(allTerminals) ? allTerminals : []) {
    const addr = cleanStr(term?.address);
    if (!addr) continue;
    indexTermAddr(termByAddr, addr, term);
    if (!isTerminalLive(term) || !isShellProgram(term)) continue;
    const entry = resolveTermSpaceEntry(index, term);
    if (entry) entry.shellCount += 1;
  }
  fillActiveTerminals(entries, termsByTab, termByAddr);

  for (const card of Array.isArray(cards) ? cards : []) {
    if (!card) continue;
    const entry = resolveCardSpaceEntry(card, index);
    index.spaceIdByCard.set(card, entry ? entry.id : "");
    if (!entry) continue;
    entry.agentCount += 1;
    index.spacesWithAgents.add(entry.id);
    if (!entry.inferredProject && card.project) entry.inferredProject = cleanStr(card.project);
  }
  return index;
}

// Machine-scoped lookup: a bare id on an explicit remote machine resolves only to that machine's
// space (never a same-named local one), `local/` is stripped, and any match on a different
// machine than the expected one (machine arg or id prefix) is rejected.
export function resolveSpaceEntry(spaceEntryIndex, rawId, machine = "") {
  const byId = spaceEntryIndex?.byId;
  const id = cleanStr(rawId);
  if (!(byId instanceof Map) || !id) return null;
  const prefix = idMachinePrefix(id);
  const bare = bareIdOf(id);
  const mach = cleanStr(machine);
  const expected = prefix ? machineKey(prefix) : (mach ? machineKey(mach) : "");
  if (prefix && mach && machineKey(mach) !== expected) return null;
  let candidates;
  if (!expected) candidates = [id];
  else if (expected === "local") candidates = [bare, `local/${bare}`];
  else candidates = [`${expected}/${bare}`, bare];
  for (const key of candidates) {
    const entry = byId.get(key);
    if (entry && (!expected || entry.machine === expected)) return entry;
  }
  return null;
}

export function spaceEntryMatchesQuery(entry, rawQuery) {
  const q = cleanStr(rawQuery).toLowerCase();
  if (!q) return true;
  if (!entry) return false;
  const hay = `${entry.name}\n${entry.effectiveFolder}\n${entry.branch}\n${entry.machine}`.toLowerCase();
  return hay.includes(q);
}
