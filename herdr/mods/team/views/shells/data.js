// Pure shell classification, collection, grouping, filtering, and hc-read tail state.

import { agents, checking, focused, machines, panes, setShared, shared, spaces, terminals } from "herdr";
import { SHARED_KEYS, SENTINELS } from "../../constants.js";
import { makeSleepOpts, runHc } from "../../client_transport.js";
import { collectAgentCards } from "../helpers/cards.js";
import { resolveAgentShellTarget } from "../helpers/focus.js";
import { isMachineOffline } from "../helpers/preflight.js";
import {
  getIdentityContext,
  isCanonicalTerminal,
  machineDisplayLabel,
  normalizeTerminalAddress,
  resolveUiTerminalAddress,
  routeForCanonicalTerminal,
} from "../helpers/queue.js";
import { normalizeStatus } from "../helpers/status.js";
import {
  SHELL_PROGRAM_KEYS,
  isTerminalLive,
  isShellProgram,
  isShellTerminal,
  matchesLocalNormalizedAddr,
  isShellAddress,
  isRoomShellFocusAddr,
} from "../helpers/terminal_kind.js";
import { buildHerdrSpaceIndex, resolveHerdrLabelTarget } from "../helpers/window_labels_targets.js";

export {
  SHELL_PROGRAM_KEYS,
  isTerminalLive,
  isShellProgram,
  isShellTerminal,
  matchesLocalNormalizedAddr,
  isShellAddress,
  isRoomShellFocusAddr,
};

export function normalizeFolderPath(raw) {
  let clean = String(raw || "").trim().replace(/\\/g, "/");
  if (!clean) return "";
  while (clean.length > 1 && clean.endsWith("/")) {
    clean = clean.slice(0, -1);
  }
  return clean;
}

export function normalizeShellSortPath(raw) {
  return normalizeFolderPath(raw).toLowerCase();
}

function compareShellStrings(a, b) {
  const sa = String(a || "");
  const sb = String(b || "");
  const la = sa.toLowerCase();
  const lb = sb.toLowerCase();
  if (la !== lb) return la < lb ? -1 : 1;
  if (sa !== sb) return sa < sb ? -1 : 1;
  return 0;
}

export function compareRoomShells(a, b) {
  const pathA = a?.sortCwd ?? normalizeShellSortPath(a?.cwd);
  const pathB = b?.sortCwd ?? normalizeShellSortPath(b?.cwd);
  if (!pathA && pathB) return 1;
  if (pathA && !pathB) return -1;
  if (pathA !== pathB) return pathA < pathB ? -1 : 1;

  const labelCmp = compareShellStrings(a?.label, b?.label);
  if (labelCmp !== 0) return labelCmp;

  return compareShellStrings(a?.address, b?.address);
}

function stripSpaceMachinePrefix(spaceId, machine) {
  const clean = String(spaceId || "").trim();
  if (!clean || !machine || machine === "local") return clean;
  const prefix = `${machine}/`;
  return clean.startsWith(prefix) ? clean.slice(prefix.length) : clean;
}

function sameMachineSpaceId(spaceA, spaceB, machine) {
  const a = String(spaceA || "").trim();
  const b = String(spaceB || "").trim();
  if (!a || !b) return false;
  if (a === b) return true;
  return stripSpaceMachinePrefix(a, machine) === stripSpaceMachinePrefix(b, machine);
}

function resolveEntrySpaceId({ address = "", canonicalAddress = "", term = null, agentEntry = null }, spaceIndex) {
  const resolved = resolveHerdrLabelTarget({
    address,
    canonicalAddress,
    agentEntry,
    term,
    spaceIndex,
  });
  if (resolved?.spaceId) return resolved.spaceId;
  const rawTab = String(
    agentEntry?.tab ||
    (canonicalAddress ? spaceIndex?.paneByTermAddr.get(canonicalAddress)?.tab : "") ||
    (address ? spaceIndex?.paneByTermAddr.get(address)?.tab : "") ||
    term?.tab ||
    term?.labels?.["herdr.tab"] ||
    "",
  ).trim();
  if (rawTab) {
    const tabHit = spaceIndex?.tabById.get(rawTab);
    if (tabHit?.space?.id) return String(tabHit.space.id).trim();
  }
  return String(
    agentEntry?.space ||
    term?.space ||
    term?.labels?.["herdr.space"] ||
    "",
  ).trim();
}

function resolveContextSpaceId(ctx, allTerminals, spaceIndex) {
  if (!ctx) return "";
  const direct = String(
    ctx.spaceKey ||
    ctx.herdrTarget?.spaceId ||
    ctx.space ||
    ctx.labels?.["herdr.space"] ||
    "",
  ).trim();
  if (direct) return direct;
  const ctxAddr = String(ctx.address || "").trim();
  const ctxCanon = String(ctx.canonicalAddress || "").trim();
  const term = (allTerminals || []).find((t) => t?.address === ctxAddr) || null;
  const resolved = resolveEntrySpaceId(
    { address: ctxAddr, canonicalAddress: ctxCanon, term },
    spaceIndex,
  );
  if (resolved) return resolved;
  const ctxTab = String(ctx.tabKey || ctx.tab || ctx.labels?.["herdr.tab"] || "").trim();
  return ctxTab ? String(spaceIndex?.tabById.get(ctxTab)?.space?.id || "").trim() : "";
}

export function countLiveShells(allTerminals = []) {
  let n = 0;
  for (const term of allTerminals || []) {
    if (isShellTerminal(term)) n += 1;
  }
  return n;
}

function shellMatchesParent(shellMeta, card, idCtx) {
  if (!card) return false;
  const { parentRaw, parentNorm } = shellMeta;
  if (!parentRaw) return false;
  const cAddr = String(card.address || "").trim();
  let cCanon = String(card.canonicalAddress || "").trim();
  if (!cCanon && cAddr && idCtx) {
    const cNorm = normalizeTerminalAddress(cAddr, idCtx);
    if (cNorm.ok) cCanon = cNorm.canonical;
  }
  return Boolean(
    (cAddr && parentRaw === cAddr) ||
      (cCanon && (parentRaw === cCanon || parentNorm?.canonical === cCanon)),
  );
}

function mergeSortedShells(a, b) {
  if (a.length === 0) return b.slice();
  if (b.length === 0) return a.slice();
  const out = new Array(a.length + b.length);
  let i = 0;
  let j = 0;
  let k = 0;
  while (i < a.length && j < b.length) {
    out[k++] = compareRoomShells(a[i], b[j]) <= 0 ? a[i++] : b[j++];
  }
  while (i < a.length) out[k++] = a[i++];
  while (j < b.length) out[k++] = b[j++];
  return out;
}

function resolveShellOwner(shellMeta, ctx, getAgentCardByKey, idCtx) {
  if (!shellMeta?.parentRaw) {
    return { ownerAddress: "", ownerSlug: "", ownerName: "" };
  }
  if (ctx && shellMatchesParent(shellMeta, ctx, idCtx)) {
    return {
      ownerAddress: ctx.address || "",
      ownerSlug: ctx.agentSlug || "",
      ownerName: ctx.displayName || ctx.agentSlug || ctx.address || "",
    };
  }
  const byKey = getAgentCardByKey();
  const card =
    byKey.get(shellMeta.parentRaw) ||
    (shellMeta.parentNorm?.canonical ? byKey.get(shellMeta.parentNorm.canonical) : null) ||
    null;
  if (card) {
    return {
      ownerAddress: card.address || "",
      ownerSlug: card.agentSlug || "",
      ownerName: card.displayName || card.agentSlug || card.address || "",
    };
  }
  return { ownerAddress: "", ownerSlug: "", ownerName: "" };
}

function buildRoomShellEntry(term, matchCtx) {
  const {
    ctx,
    idCtx,
    termsByCanonical,
    isMachineOfflineCached,
    ctxFolders,
    ctxAddr,
    ctxCanon,
    ctxCanonMachine,
    ctxDisplayMachine,
    activeRoomAddr,
    activeRoomUiAddr,
    spaceIndex,
    agentSpaceId,
    getAgentCardByKey,
    matchingOnly,
  } = matchCtx;

  const address = String(term.address || "").trim();
  const norm = idCtx ? normalizeTerminalAddress(address, idCtx) : null;
  const canonicalAddress = norm?.ok
    ? norm.canonical
    : (isCanonicalTerminal(address) ? address : "");
  const canonicalMachine = norm?.ok
    ? norm.machine
    : (canonicalAddress ? canonicalAddress.slice(0, canonicalAddress.indexOf("/")) : "");
  const machine = canonicalMachine
    ? machineDisplayLabel(canonicalMachine, idCtx)
    : (address.includes("/") ? address.split("/")[0] : "local");
  const isLocal = norm ? Boolean(norm.isLocal) : !address.includes("/");
  const route = canonicalAddress && idCtx
    ? routeForCanonicalTerminal(canonicalAddress, idCtx, termsByCanonical)
    : { ok: true, uiAddress: address };
  const peekAddress = route.ok && route.uiAddress ? route.uiAddress : address;

  const cwd = String(term.cwd || "").trim();
  const cwdNorm = normalizeFolderPath(cwd);
  const parentRaw = String(term.labels?.["team.parent"] || "").trim();
  const parentNorm = parentRaw && idCtx ? normalizeTerminalAddress(parentRaw, idCtx) : null;
  const parentMatch = Boolean(
    parentRaw &&
    ((ctxAddr && parentRaw === ctxAddr) ||
      (ctxCanon && (parentRaw === ctxCanon || parentNorm?.canonical === ctxCanon))),
  );
  const machineMatch = Boolean(
    ctxCanonMachine && canonicalMachine
      ? ctxCanonMachine === canonicalMachine
      : (ctxDisplayMachine && ctxDisplayMachine === machine),
  );
  const folderMatch = Boolean(
    ctx &&
    machineMatch &&
    cwdNorm &&
    ctxFolders.some((f) => cwdNorm === f || cwdNorm.startsWith(`${f}/`)),
  );
  const spaceId = resolveEntrySpaceId({ address, canonicalAddress, term }, spaceIndex);
  const shellSpaceId = ctx && machineMatch && agentSpaceId ? spaceId : "";
  const spaceMatch = Boolean(
    ctx &&
    machineMatch &&
    agentSpaceId &&
    shellSpaceId &&
    sameMachineSpaceId(agentSpaceId, shellSpaceId, machine),
  );
  const activeRoomMatch = Boolean(
    ctx &&
    activeRoomAddr &&
    machineMatch &&
    (matchesLocalNormalizedAddr(activeRoomAddr, address) ||
      matchesLocalNormalizedAddr(activeRoomAddr, peekAddress) ||
      (activeRoomUiAddr &&
        (matchesLocalNormalizedAddr(activeRoomUiAddr, address) ||
          matchesLocalNormalizedAddr(activeRoomUiAddr, peekAddress))) ||
      (canonicalAddress && activeRoomAddr === canonicalAddress)),
  );
  const matchesAgent = Boolean(ctx && (parentMatch || spaceMatch || folderMatch || activeRoomMatch));
  if (matchingOnly && !matchesAgent) return null;

  const offline = Boolean(!isLocal && isMachineOfflineCached(canonicalMachine || machine));
  const shellKey = String(term.program?.key || term.agent || "shell").trim();
  const shellName = String(term.program?.name || shellKey || "shell").trim();
  const label = String(term.name || term.title || shellName || address).trim();
  const status = normalizeStatus(term.status);
  const owner = resolveShellOwner(
    { parentRaw, parentNorm },
    ctx,
    getAgentCardByKey,
    idCtx,
  );

  return {
    address,
    canonicalAddress,
    canonicalMachine,
    machine,
    isLocal,
    offline,
    peekAddress,
    cwd,
    sortCwd: normalizeShellSortPath(cwd),
    shellKey,
    shellName,
    label,
    status,
    matchesAgent,
    ownerAddress: owner.ownerAddress,
    ownerSlug: owner.ownerSlug,
    ownerName: owner.ownerName,
    spaceName: String(term.space_name || "").trim(),
    spaceId,
  };
}

function buildShellTermsByCanonical(allTerminals, idCtx) {
  if (!idCtx) return null;
  const map = new Map();
  for (const term of allTerminals || []) {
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

function buildAgentCardKeyMap(cards, idCtx) {
  const map = new Map();
  for (const card of cards || []) {
    if (!card) continue;
    const cAddr = String(card.address || "").trim();
    let cCanon = String(card.canonicalAddress || "").trim();
    if (!cCanon && cAddr && idCtx) {
      const cNorm = normalizeTerminalAddress(cAddr, idCtx);
      if (cNorm.ok) cCanon = cNorm.canonical;
    }
    if (cAddr && !map.has(cAddr)) map.set(cAddr, card);
    if (cCanon && !map.has(cCanon)) map.set(cCanon, card);
  }
  return map;
}

export function collectRoomShells(ctx, state, allTerminals = [], connectedMachines = null, opts = {}) {
  const effMachines = connectedMachines ?? machines();
  const shellTarget = resolveAgentShellTarget(ctx, state, effMachines);
  const fi = opts?.fleetIndexes || null;
  const idCtx = fi?.idCtx !== undefined ? fi.idCtx : getIdentityContext(state);
  const termsByCanonical = opts?.termsByCanonical instanceof Map
    ? opts.termsByCanonical
    : (fi?.termsByCanonical instanceof Map
      ? fi.termsByCanonical
      : buildShellTermsByCanonical(allTerminals, idCtx));
  const ctxAddr = String(ctx?.address || "").trim();
  const activeRoomAddr = String(shared(SHARED_KEYS.ROOM_ACTIVE_TERMINAL) || "").trim();
  const activeRoomUiAddr = activeRoomAddr
    ? (resolveUiTerminalAddress(activeRoomAddr, idCtx, termsByCanonical || allTerminals) || activeRoomAddr)
    : "";
  const isPinnedActiveRoomShell = (term) => {
    if (!ctx || !activeRoomUiAddr || !term?.address || !isTerminalLive(term)) return false;
    if (ctxAddr && matchesLocalNormalizedAddr(ctxAddr, term.address)) return false;
    if (matchesLocalNormalizedAddr(activeRoomUiAddr, term.address)) return true;
    return activeRoomAddr !== activeRoomUiAddr && matchesLocalNormalizedAddr(activeRoomAddr, term.address);
  };
  const shellTerms = [];
  for (const term of allTerminals || []) {
    if (isShellTerminal(term) || isPinnedActiveRoomShell(term)) shellTerms.push(term);
  }
  if (shellTerms.length === 0) {
    return { matching: [], others: [], all: [], total: 0, shellTarget };
  }

  const ctxFolders = Array.from(
    new Set(
      [shellTarget.folder, ctx?.cwd, ctx?.run?.worktree]
        .map(normalizeFolderPath)
        .filter(Boolean),
    ),
  );
  const ctxCanon = String(ctx?.canonicalAddress || "").trim();
  const ctxCanonMachine = shellTarget.canonicalMachine || String(ctx?.canonicalMachine || "").trim();
  const fallbackCtxMachine = ctx ? (ctxAddr.includes("/") ? ctxAddr.split("/")[0] : "local") : "";
  const ctxDisplayMachine = shellTarget.displayMachine || String(ctx?.machine || fallbackCtxMachine).trim();

  let cachedLiveAgents = null;
  const getLiveAgents = () => {
    if (!cachedLiveAgents) cachedLiveAgents = agents() || [];
    return cachedLiveAgents;
  };
  // Built even without an agent ctx so every shell entry carries its Herdr spaceId.
  const spaceIndex = opts?.spaceIndex ||
    fi?.spaceIndex ||
    buildHerdrSpaceIndex(
      opts?.spaces ?? (typeof spaces === "function" ? spaces() : []),
      opts?.panes ?? (typeof panes === "function" ? panes() : []),
      getLiveAgents(),
      idCtx,
    );
  const agentSpaceId = ctx ? resolveContextSpaceId(ctx, allTerminals, spaceIndex) : "";

  let cachedAgentCards = Array.isArray(opts?.agentCards)
    ? opts.agentCards
    : (Array.isArray(fi?.cards) ? fi.cards : null);
  let cachedAgentCardByKey = null;
  const getAgentCardByKey = () => {
    if (cachedAgentCardByKey) return cachedAgentCardByKey;
    if (!cachedAgentCards) {
      cachedAgentCards = collectAgentCards(state, getLiveAgents(), allTerminals, focused(), { spaceIndex });
    }
    cachedAgentCardByKey = buildAgentCardKeyMap(cachedAgentCards, idCtx);
    return cachedAgentCardByKey;
  };

  const offlineByMachine = new Map();
  const isMachineOfflineCached = (machKey) => {
    const key = String(machKey || "");
    if (offlineByMachine.has(key)) return offlineByMachine.get(key);
    const val = Boolean(isMachineOffline(key, effMachines, idCtx));
    offlineByMachine.set(key, val);
    return val;
  };

  const matchingOnly = Boolean(opts?.matchingOnly && ctx);
  const matchCtx = {
    ctx,
    idCtx,
    termsByCanonical: termsByCanonical || allTerminals,
    isMachineOfflineCached,
    ctxFolders,
    ctxAddr,
    ctxCanon,
    ctxCanonMachine,
    ctxDisplayMachine,
    activeRoomAddr,
    activeRoomUiAddr,
    spaceIndex,
    agentSpaceId,
    getAgentCardByKey,
    matchingOnly,
  };

  const matching = [];
  const others = [];
  for (const term of shellTerms) {
    const entry = buildRoomShellEntry(term, matchCtx);
    if (!entry) continue;
    if (entry.matchesAgent) matching.push(entry);
    else others.push(entry);
  }

  matching.sort(compareRoomShells);
  if (matchingOnly) {
    return {
      matching,
      others: [],
      all: matching,
      total: matching.length,
      shellTarget,
    };
  }
  others.sort(compareRoomShells);
  const all = mergeSortedShells(matching, others);

  return {
    matching,
    others,
    all,
    total: all.length,
    shellTarget,
  };
}

export function resolveSelectedShell(allShells, selectedAddr = null) {
  const list = Array.isArray(allShells) ? allShells : [];
  if (list.length === 0) return null;
  const clean = String(selectedAddr || "").trim();
  if (clean) {
    const exact = list.find(
      (s) => s.address === clean || (s.canonicalAddress && s.canonicalAddress === clean) || s.peekAddress === clean,
    );
    if (exact) return exact;
  }
  return list[0];
}

export function collectShellMachines(allShells) {
  const seen = new Set();
  for (const s of allShells || []) {
    if (s?.machine) seen.add(s.machine);
  }
  const list = Array.from(seen);
  list.sort((a, b) => {
    if (a === "local" && b !== "local") return -1;
    if (b === "local" && a !== "local") return 1;
    return compareShellStrings(a, b);
  });
  return [SENTINELS.FILTER_ALL, ...list];
}

export function filterShells(allShells, { query = "", machineFilter = SENTINELS.FILTER_ALL } = {}) {
  const q = String(query || "").trim().toLowerCase();
  const mFilter = String(machineFilter || SENTINELS.FILTER_ALL).trim();
  return (allShells || []).filter((s) => {
    if (!s) return false;
    if (mFilter && mFilter !== SENTINELS.FILTER_ALL && s.machine !== mFilter) return false;
    if (!q) return true;
    const hay = [
      s.label,
      s.cwd,
      s.machine,
      s.address,
      s.canonicalAddress,
      s.shellName,
      s.ownerName,
      s.ownerSlug,
      s.ownerAddress,
    ]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
    return hay.includes(q);
  });
}

export function groupShells(filteredShells, groupMode = "agent", agentCtx = null) {
  const list = Array.isArray(filteredShells) ? [...filteredShells] : [];
  if (list.length === 0) return [];

  if (groupMode === "machine") {
    const byMachine = new Map();
    for (const s of list) {
      const key = s.machine || "local";
      if (!byMachine.has(key)) byMachine.set(key, { machine: key, offline: s.offline, shells: [] });
      const grp = byMachine.get(key);
      if (s.offline) grp.offline = true;
      grp.shells.push(s);
    }
    const groups = Array.from(byMachine.values());
    groups.sort((a, b) => {
      if (a.machine === "local" && b.machine !== "local") return -1;
      if (b.machine === "local" && a.machine !== "local") return 1;
      if (a.offline !== b.offline) return a.offline ? 1 : -1;
      return compareShellStrings(a.machine, b.machine);
    });
    return groups.map((g) => ({
      id: `machine-${g.machine}`,
      title: g.offline ? `${g.machine.toUpperCase()} (OFFLINE)` : g.machine.toUpperCase(),
      shells: g.shells.sort(compareRoomShells),
      isPrimary: !g.offline,
      offline: g.offline,
    }));
  }

  if (groupMode === "folder") {
    return [
      {
        id: "folder",
        title: "BY FOLDER",
        shells: list.sort(compareRoomShells),
        isPrimary: true,
        offline: false,
      },
    ];
  }

  const matching = list.filter((s) => s.matchesAgent).sort(compareRoomShells);
  const others = list.filter((s) => !s.matchesAgent).sort(compareRoomShells);
  const sections = [];
  if (agentCtx && matching.length > 0) {
    const agentLabel = String(agentCtx.displayName || agentCtx.agentSlug || "AGENT").trim().toUpperCase();
    sections.push({
      id: "matching",
      title: `FOR ${agentLabel}`,
      shells: matching,
      isPrimary: true,
      offline: false,
    });
  }
  if (others.length > 0) {
    sections.push({
      id: "others",
      title: matching.length > 0 || agentCtx ? "OTHER LIVE SHELLS" : "LIVE SHELLS",
      shells: others,
      isPrimary: matching.length === 0,
      offline: false,
    });
  }
  return sections;
}

export const MAX_SHELL_TAIL_ENTRIES = 64;
const UNSAFE_SHELL_KEYS = new Set([
  "__proto__",
  "constructor",
  "prototype",
  "toString",
  "valueOf",
  "hasOwnProperty",
]);
const shellOrderByStore = new WeakMap();

function getShellOrder(store) {
  let order = shellOrderByStore.get(store);
  if (!order) {
    order = new Set(Object.keys(store));
    shellOrderByStore.set(store, order);
  }
  return order;
}

function getLiveTerminalAddrs() {
  const list = (terminals() || []).filter(isTerminalLive).map((t) => t.address).filter(Boolean);
  return list.length > 0 ? list : null;
}

export function pruneShellTailStore(store, liveAddrs = null) {
  if (!store || typeof store !== "object") return store;
  const order = getShellOrder(store);
  const ownKeys = Object.keys(store);
  const ownSet = new Set(ownKeys);
  for (const key of order) {
    if (!ownSet.has(key)) order.delete(key);
  }
  for (const key of ownKeys) {
    if (!order.has(key)) order.add(key);
  }
  if (liveAddrs != null) {
    const liveSet = liveAddrs instanceof Set ? liveAddrs : new Set(liveAddrs);
    for (const key of ownKeys) {
      if (!liveSet.has(key)) {
        delete store[key];
        order.delete(key);
      }
    }
  }
  while (order.size > MAX_SHELL_TAIL_ENTRIES) {
    const oldest = order.values().next().value;
    order.delete(oldest);
    delete store[oldest];
  }
  return store;
}

function setShellTailEntry(store, addr, value, liveAddrs = null) {
  if (!store || typeof store !== "object") return;
  if (typeof addr !== "string" || !addr || UNSAFE_SHELL_KEYS.has(addr)) return;
  const order = getShellOrder(store);
  if (Object.hasOwn(store, addr)) delete store[addr];
  order.delete(addr);
  store[addr] = value;
  order.add(addr);
  pruneShellTailStore(store, liveAddrs);
}

export function getShellTailStore(view) {
  if (view?.client) {
    if (!view.client._shellTailByAddr) view.client._shellTailByAddr = {};
    return view.client._shellTailByAddr;
  }
  if (view) {
    if (!view.shellTailByAddr) view.shellTailByAddr = {};
    return view.shellTailByAddr;
  }
  return {};
}

export function getConfirmKillAddr(view) {
  const fromShared = shared(SHARED_KEYS.SHELL_CONFIRM_KILL);
  if (typeof fromShared === "string" && fromShared) return fromShared;
  return String(view?.shellConfirmKillAddr || "");
}

export function setConfirmKillAddr(view, addr) {
  const clean = String(addr || "").trim();
  if (view) view.shellConfirmKillAddr = clean;
  setShared(SHARED_KEYS.SHELL_CONFIRM_KILL, clean);
}

export function shellStatusColor(t, status) {
  if (status === "working") return t.working;
  if (status === "blocked" || status === "error") return t.blocked;
  return status === "done" ? t.done : t.dim;
}

export function scheduleLoadShellTail(view, cx, shell, { force = false } = {}) {
  if (checking() || view?._closed || !shell?.peekAddress || shell.offline) return;
  const addr = shell.address;
  if (typeof addr !== "string" || !addr || UNSAFE_SHELL_KEYS.has(addr)) return;
  const store = getShellTailStore(view);
  const entry = Object.hasOwn(store, addr) ? (store[addr] || {}) : {};
  const now = Date.now();
  if (entry.loading || (!force && entry.fetchedAt && now - entry.fetchedAt < 5000)) return;
  const seq = (entry.seq || 0) + 1;
  setShellTailEntry(store, addr, { ...entry, loading: true, error: "", seq }, getLiveTerminalAddrs());
  setShared(SHARED_KEYS.SHELL_TAIL_VERSION, (Number(shared(SHARED_KEYS.SHELL_TAIL_VERSION)) || 0) + 1);
  cx?.notify?.();
  if (!cx || typeof cx.spawn !== "function") return;

  cx.spawn(async (asyncCx) => {
    try {
      const res = await runHc(["read", shell.peekAddress], makeSleepOpts(asyncCx));
      if (view?._closed) return;
      const raw = typeof res === "string"
        ? res
        : (res?.code === undefined || res.code === 0 ? String(res?.stdout ?? "") : "");
      const lines = raw
        .split(/\r?\n/)
        .map((l) => l.trimEnd())
        .filter((l) => l.trim().length > 0)
        .slice(-20);
      const cur = Object.hasOwn(store, addr) ? store[addr] : null;
      if (cur?.seq === seq) {
        setShellTailEntry(store, addr, {
          ...cur,
          loading: false,
          lines,
          fetchedAt: Date.now(),
          error: res && typeof res === "object" && res.code && res.code !== 0
            ? (res.stderr || `hc read exited ${res.code}`).trim()
            : "",
        }, getLiveTerminalAddrs());
      }
    } catch (e) {
      if (view?._closed) return;
      const cur = Object.hasOwn(store, addr) ? store[addr] : null;
      if (cur?.seq === seq) {
        setShellTailEntry(store, addr, {
          ...cur,
          loading: false,
          error: String(e?.message || e || "Failed to read terminal output"),
          fetchedAt: Date.now(),
        }, getLiveTerminalAddrs());
      }
    } finally {
      if (!view?._closed) {
        setShared(SHARED_KEYS.SHELL_TAIL_VERSION, (Number(shared(SHARED_KEYS.SHELL_TAIL_VERSION)) || 0) + 1);
        asyncCx?.notify?.();
      }
    }
  });
}
