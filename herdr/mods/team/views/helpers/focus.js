import { run, shared, setShared, openOverlay, checking, machines, spaces, terminals, focused } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { buildTerminalCard, collectAgentCards, indexBy } from "./cards.js";
import { isMachineOffline } from "./preflight.js";
import { isRoomShellFocusAddr, isTerminalLive, matchesLocalNormalizedAddr } from "./terminal_kind.js";
import { machineKey, resolveSpaceReadiness } from "./space_index.js";
import { formatRepairReasons, getIdentityContext, isCanonicalMachine, isCanonicalTerminal, normalizeTerminalAddress, resolveUiTerminalAddress, routeForCanonicalMachine } from "./queue.js";

let focusDispatchSeq = 0;

function dispatchTerminalSlotFocus(targetAddr, expectedView, selectedKey, cx = null, opts = {}) {
  const seq = ++focusDispatchSeq;
  run("agent.focus", { terminal: targetAddr });
  const sameView = Boolean(opts?.skipRetryWhenSameView !== false && opts?.prevView === expectedView);
  if (!sameView && cx && cx.timer && typeof cx.timer.after === "function") {
    cx.timer.after(40, () => {
      if (seq !== focusDispatchSeq || shared(SHARED_KEYS.COMPOSER_FOCUSED)) return;
      if (selectedKey === SHARED_KEYS.SELECTED_TERMINAL && shared(SHARED_KEYS.ROOM_ACTIVE_TERMINAL)) return;
      if (shared(selectedKey) === targetAddr && (shared(SHARED_KEYS.VIEW) || "room") === expectedView) {
        run("agent.focus", { terminal: targetAddr });
      }
    });
  }
}

// Operator navigation counter: launch polls skip auto-focus once it moves (never bumped in render).
export function bumpNavSeq() {
  const next = (Number(shared(SHARED_KEYS.NAV_SEQ)) || 0) + 1;
  setShared(SHARED_KEYS.NAV_SEQ, next);
  return next;
}

export function focusAgentInRoom(address, cx = null, opts = {}) {
  const allTerms = opts?.terminals !== undefined ? (opts.terminals || []) : (terminals() || []);
  const targetAddr = resolveUiTerminalAddress(address, opts?.identityContext || null, allTerms);
  if (!targetAddr) return;
  bumpNavSeq();
  const prevView = shared(SHARED_KEYS.VIEW);
  if (shared(SHARED_KEYS.ROOM_ACTIVE_TERMINAL)) {
    setShared(SHARED_KEYS.ROOM_ACTIVE_TERMINAL, "");
  }
  setShared(SHARED_KEYS.SELECTED_TERMINAL, targetAddr);
  setShared(SHARED_KEYS.VIEW, "room");
  run("layout.select", { stack: "team-stage", child: "room-stage" });
  dispatchTerminalSlotFocus(targetAddr, "room", SHARED_KEYS.SELECTED_TERMINAL, cx, { prevView });
}

export function openBeadDetail(beadId) {
  openOverlay({
    mod: "team",
    kind: "dialog",
    width: 720,
    height: 620,
    props: {
      role: "overlay",
      overlayKind: "bead-detail",
      modal: "bead-detail",
      beadId,
    },
  });
}

export function openReviewCockpit(beadId, runId = "") {
  openOverlay({
    mod: "team",
    kind: "dialog",
    width: 920,
    height: 740,
    props: {
      role: "overlay",
      overlayKind: "review-cockpit",
      beadId: beadId || "",
      runId: runId || "",
    },
  });
}

export function getCollapsedLeadsSet() {
  const raw = shared(SHARED_KEYS.COLLAPSED_LEADS);
  if (!Array.isArray(raw)) return new Set();
  return new Set(raw.filter((x) => typeof x === "string" && x.length > 0));
}

export function setCollapsedLeads(addresses) {
  const list = Array.from(
    new Set((Array.isArray(addresses) ? addresses : Array.from(addresses || []))
      .map((x) => String(x || "").trim())
      .filter(Boolean)),
  );
  setShared(SHARED_KEYS.COLLAPSED_LEADS, list);
  return list;
}

export function toggleLeadCollapsed(address) {
  const addr = String(address || "").trim();
  if (!addr) return false;
  const set = getCollapsedLeadsSet();
  let nowCollapsed;
  if (set.has(addr)) {
    set.delete(addr);
    nowCollapsed = false;
  } else {
    set.add(addr);
    nowCollapsed = true;
  }
  setShared(SHARED_KEYS.COLLAPSED_LEADS, Array.from(set));
  return nowCollapsed;
}

export function cardSelectionKey(card) {
  if (!card) return "";
  return String(card.canonicalAddress || card.address || "").trim();
}

export function getSelectedAgentsSet() {
  const raw = shared(SHARED_KEYS.SELECTED_AGENTS);
  if (!Array.isArray(raw)) return new Set();
  return new Set(raw.filter((x) => typeof x === "string" && x.length > 0));
}

export function isCardSelected(selectedSet, card) {
  if (!selectedSet || selectedSet.size === 0 || !card) return false;
  if (card.canonicalAddress && selectedSet.has(card.canonicalAddress)) return true;
  if (card.address && selectedSet.has(card.address)) return true;
  return false;
}

export function setSelectedAgents(keys) {
  const list = Array.from(
    new Set((Array.isArray(keys) ? keys : Array.from(keys || [])).filter((x) => typeof x === "string" && x.length > 0)),
  );
  setShared(SHARED_KEYS.SELECTED_AGENTS, list);
  return list;
}

export function clearSelectedAgents() {
  setShared(SHARED_KEYS.SELECTED_AGENTS, []);
}

export function toggleAgentSelection(card) {
  const key = cardSelectionKey(card);
  if (!key) return false;
  const set = getSelectedAgentsSet();
  const wasSelected = isCardSelected(set, card);
  if (wasSelected) {
    if (card.canonicalAddress) set.delete(card.canonicalAddress);
    if (card.address) set.delete(card.address);
    setSelectedAgents(set);
    return false;
  }
  set.add(key);
  setSelectedAgents(set);
  return true;
}

export function selectAgentRange(visibleCards, anchorCardOrKey, targetCard, opts = {}) {
  const cards = Array.isArray(visibleCards) ? visibleCards : [];
  if (cards.length === 0 || !targetCard) return [];
  const targetKey = cardSelectionKey(targetCard);
  const targetIdx = cards.findIndex(
    (c) => c === targetCard || (targetKey && cardSelectionKey(c) === targetKey),
  );
  if (targetIdx < 0) return setSelectedAgents([]);

  const anchorKey = typeof anchorCardOrKey === "string"
    ? anchorCardOrKey.trim()
    : cardSelectionKey(anchorCardOrKey);
  let anchorIdx = anchorKey
    ? cards.findIndex(
        (c) =>
          cardSelectionKey(c) === anchorKey ||
          c.address === anchorKey ||
          c.canonicalAddress === anchorKey,
      )
    : -1;
  if (anchorIdx < 0) anchorIdx = targetIdx;

  const lo = Math.min(anchorIdx, targetIdx);
  const hi = Math.max(anchorIdx, targetIdx);
  const next = opts?.additive ? getSelectedAgentsSet() : new Set();
  for (let i = lo; i <= hi; i += 1) {
    const k = cardSelectionKey(cards[i]);
    if (k) next.add(k);
  }
  return setSelectedAgents(next);
}

export function removeSelectedAgents(keysToRemove) {
  const removeSet = new Set(Array.from(keysToRemove || []).filter(Boolean));
  if (removeSet.size === 0) return;
  const current = getSelectedAgentsSet();
  if (current.size === 0) return;
  let changed = false;
  for (const k of removeSet) {
    if (current.delete(k)) changed = true;
  }
  if (changed) setSelectedAgents(current);
}

function indexTerminalsByCanonical(allTerminals, idCtx) {
  const out = {};
  if (!idCtx) return out;
  for (const term of allTerminals || []) {
    const tAddr = String(term?.address || "").trim();
    if (!tAddr) continue;
    const norm = normalizeTerminalAddress(tAddr, idCtx);
    if (norm.ok && norm.canonical && !out[norm.canonical]) out[norm.canonical] = term;
  }
  return out;
}

export function resolveFocusedContext(state, liveAgents, allTerminals, focusedInfo, selectedTerminal, opts = {}) {
  const idCtx = opts?.fleetIndexes?.idCtx !== undefined
    ? opts.fleetIndexes.idCtx
    : getIdentityContext(state);
  const cards = Array.isArray(opts?.cards)
    ? opts.cards
    : collectAgentCards(state, liveAgents, allTerminals, focusedInfo, opts);
  const cardsByAddr = indexBy(cards, (c) => c.address);
  const cardsByCanonical = indexBy(cards, (c) => c.canonicalAddress);
  const termsByCanonical = indexTerminalsByCanonical(allTerminals, idCtx);

  const allowShellFocus = Boolean(opts?.allowShellFocus);
  const preferSelected = Boolean(opts?.preferSelected);
  const filterFocusAddr = (raw) => {
    const clean = String(raw || "").trim();
    if (!clean) return "";
    if (!allowShellFocus && isRoomShellFocusAddr(clean, allTerminals)) return "";
    return clean;
  };
  const safeFocusedAgent = filterFocusAddr(focusedInfo?.agent);
  const safeFocusedTerm = filterFocusAddr(focusedInfo?.terminal);
  const safeSelected = filterFocusAddr(selectedTerminal);
  const candidates = (preferSelected
    ? [safeSelected, safeFocusedAgent, safeFocusedTerm]
    : [safeFocusedAgent, safeFocusedTerm, safeSelected]
  ).filter(Boolean);

  for (const cleanAddr of candidates) {
    const norm = idCtx ? normalizeTerminalAddress(cleanAddr, idCtx) : null;
    const candCanonical = norm?.ok
      ? norm.canonical
      : (isCanonicalTerminal(cleanAddr) ? cleanAddr : "");

    if (candCanonical && cardsByCanonical[candCanonical]) return cardsByCanonical[candCanonical];
    if (cardsByAddr[cleanAddr]) return cardsByAddr[cleanAddr];
    const localCardHit = cards.find((c) => matchesLocalNormalizedAddr(cleanAddr, c.address));
    if (localCardHit) return localCardHit;

    const term = (candCanonical ? termsByCanonical[candCanonical] : null) ||
      (!norm || norm.ok ? (allTerminals || []).find((x) => matchesLocalNormalizedAddr(cleanAddr, x?.address)) : null) ||
      null;
    if (term && isTerminalLive(term)) {
      const termAddr = String(term.address || cleanAddr).trim();
      const termNorm = idCtx ? normalizeTerminalAddress(termAddr, idCtx) : null;
      const canonicalAddress = termNorm?.ok
        ? termNorm.canonical
        : (isCanonicalTerminal(termAddr) ? termAddr : "");
      const agentEntry = (liveAgents || []).find((a) => {
        if (!a?.address) return false;
        if (matchesLocalNormalizedAddr(a.address, termAddr)) return true;
        if (canonicalAddress && idCtx) {
          const aNorm = normalizeTerminalAddress(a.address, idCtx);
          return Boolean(aNorm.ok && aNorm.canonical === canonicalAddress);
        }
        return false;
      }) || null;

      return buildTerminalCard(
        term,
        agentEntry,
        opts?.fleetIndexes ? { ...opts.fleetIndexes, state, idCtx } : { state, idCtx },
        {
          address: termAddr,
          defaultRole: "Terminal",
          isFocused: true,
          resolveDisplayName: true,
          liveAgents,
          syncState: opts?.syncState || null,
        },
      );
    }
  }

  return opts?.noFallback ? null : (cards[0] || null);
}

export function resolveAgentShellTarget(ctx, state, connectedMachines = null) {
  if (!ctx) {
    return {
      ok: false,
      isLocal: false,
      machine: "",
      canonicalMachine: "",
      displayMachine: "",
      folder: "",
      reason: "No agent terminal focused",
    };
  }

  const runId = String(ctx?.labels?.["team.run"] || "").trim();
  const rawRun = ctx?.run || (runId ? (state?.runs || []).find((r) => r?.id === runId) : null) || null;
  if (rawRun) {
    if (rawRun.identity_state === "unresolved") {
      const reasons = formatRepairReasons(rawRun);
      return {
        ok: false,
        isLocal: false,
        machine: "",
        canonicalMachine: "",
        displayMachine: "",
        folder: "",
        reason: reasons ? `Run identity is unresolved (${reasons})` : "Run identity is unresolved",
      };
    }
    if (rawRun.machine && !isCanonicalMachine(rawRun.machine)) {
      return {
        ok: false,
        isLocal: false,
        machine: "",
        canonicalMachine: "",
        displayMachine: "",
        folder: "",
        reason: `Run machine '${rawRun.machine}' is unresolved`,
      };
    }
  }

  const hasKeptWorktree = Boolean(
    rawRun?.worktree &&
    rawRun.worktree_kept !== false &&
    rawRun.worktree_dir_kept !== false,
  );
  const folder = String(
    (hasKeptWorktree ? rawRun.worktree : "") ||
    rawRun?.repo ||
    ctx?.repo ||
    ctx?.cwd ||
    "",
  ).trim();
  if (!folder) {
    return {
      ok: false,
      isLocal: false,
      machine: "",
      canonicalMachine: "",
      displayMachine: "",
      folder: "",
      reason: "Agent folder is unknown",
    };
  }

  const idCtx = getIdentityContext(state);
  if (!idCtx) {
    return {
      ok: false,
      isLocal: false,
      machine: "",
      canonicalMachine: "",
      displayMachine: "",
      folder,
      reason: String(state?.identityError || "Desktop identity is unavailable"),
    };
  }

  let canonicalMachine = "";
  if (rawRun && isCanonicalMachine(rawRun.machine)) {
    canonicalMachine = rawRun.machine;
  } else if (isCanonicalMachine(ctx.canonicalMachine)) {
    canonicalMachine = ctx.canonicalMachine;
  } else if (ctx.address) {
    const norm = normalizeTerminalAddress(ctx.address, idCtx);
    if (norm.ok && isCanonicalMachine(norm.machine)) {
      canonicalMachine = norm.machine;
    }
  }

  if (!isCanonicalMachine(canonicalMachine)) {
    return {
      ok: false,
      isLocal: false,
      machine: "",
      canonicalMachine: "",
      displayMachine: "",
      folder,
      reason: "Agent machine identity is unresolved",
    };
  }

  const route = routeForCanonicalMachine(canonicalMachine, idCtx);
  if (!route.ok) {
    return {
      ok: false,
      isLocal: route.isLocal,
      machine: "",
      canonicalMachine,
      displayMachine: route.displayLabel || canonicalMachine,
      folder,
      reason: route.error || `Machine ${canonicalMachine} is unreachable`,
    };
  }

  if (!route.isLocal && isMachineOffline(canonicalMachine, connectedMachines, idCtx)) {
    return {
      ok: false,
      isLocal: false,
      machine: route.on || "",
      canonicalMachine,
      displayMachine: route.displayLabel || route.on || canonicalMachine,
      folder,
      reason: `Machine "${route.displayLabel || canonicalMachine}" is offline`,
    };
  }

  return {
    ok: true,
    isLocal: route.isLocal,
    machine: route.isLocal ? "local" : (route.on || ""),
    canonicalMachine,
    displayMachine: route.displayLabel || (route.isLocal ? "local" : route.on || ""),
    folder,
    reason: "",
  };
}

export function focusShellInRoom(shellOrAddr, cx = null, opts = {}) {
  if (checking()) return;
  const isObj = shellOrAddr && typeof shellOrAddr === "object";
  const isOffline = Boolean(opts?.offline || (isObj && shellOrAddr.offline));
  const rawDisplay = isObj
    ? String(shellOrAddr.address || shellOrAddr.canonicalAddress || shellOrAddr.peekAddress || "").trim()
    : String(shellOrAddr || "").trim();
  if (!rawDisplay) return;

  bumpNavSeq();
  const prevView = shared(SHARED_KEYS.VIEW);
  setShared(SHARED_KEYS.SHELL_CONFIRM_KILL, "");
  setShared(SHARED_KEYS.SELECTED_SHELL, rawDisplay);
  setShared(SHARED_KEYS.VIEW, "shells");
  run("layout.select", { stack: "team-stage", child: "shells-stage" });

  if (isOffline) {
    setShared(SHARED_KEYS.SHELL_LINKS_OPEN, false);
    run("layout.select", { stack: "shells-terminal-stack", child: "shells-status" });
    run("layout.hide", { id: "shells-links" });
    return;
  }

  const allTerms = opts?.terminals !== undefined ? (opts.terminals || []) : (terminals() || []);
  const rawTarget = isObj
    ? String(shellOrAddr.peekAddress || shellOrAddr.canonicalAddress || shellOrAddr.address || "").trim()
    : rawDisplay;
  const targetAddr = resolveUiTerminalAddress(rawTarget, opts?.identityContext || null, allTerms);
  if (!targetAddr) return;
  run("layout.select", { stack: "shells-terminal-stack", child: "shells-terminal" });
  dispatchTerminalSlotFocus(targetAddr, "shells", SHARED_KEYS.SELECTED_SHELL, cx, { prevView });
}

export function focusRoomShellTab(shellOrAddr, cx = null, opts = {}) {
  if (checking()) return;
  const isObj = shellOrAddr && typeof shellOrAddr === "object";
  const rawDisplay = isObj
    ? String(shellOrAddr.address || shellOrAddr.peekAddress || shellOrAddr.canonicalAddress || "").trim()
    : String(shellOrAddr || "").trim();
  if (!rawDisplay) return;

  const allTerms = opts?.terminals !== undefined ? (opts.terminals || []) : (terminals() || []);
  const idCtx = opts?.identityContext || null;
  const rawTarget = isObj
    ? String(shellOrAddr.peekAddress || shellOrAddr.address || shellOrAddr.canonicalAddress || "").trim()
    : rawDisplay;
  const targetAddr = resolveUiTerminalAddress(rawTarget, idCtx, allTerms);
  if (!targetAddr) return;
  bumpNavSeq();

  const explicitOwner = String(opts?.ownerAddress || "").trim();
  let ownerAddr = explicitOwner ? resolveUiTerminalAddress(explicitOwner, idCtx, allTerms) : "";
  if (!ownerAddr && !String(shared(SHARED_KEYS.SELECTED_TERMINAL) || "").trim()) {
    const focusedInfo = typeof focused === "function" ? focused() : null;
    const fAddr = String(focusedInfo?.agent || focusedInfo?.terminal || "").trim();
    if (fAddr && !isRoomShellFocusAddr(fAddr, allTerms)) {
      const fTerm = allTerms.find((t) => matchesLocalNormalizedAddr(fAddr, t?.address));
      if (!fTerm || isTerminalLive(fTerm)) {
        ownerAddr = resolveUiTerminalAddress(fAddr, idCtx, allTerms) || fAddr;
      }
    }
  }
  if (ownerAddr) {
    setShared(SHARED_KEYS.SELECTED_TERMINAL, ownerAddr);
  }

  const prevView = shared(SHARED_KEYS.VIEW);
  setShared(SHARED_KEYS.ROOM_ACTIVE_TERMINAL, targetAddr);
  setShared(SHARED_KEYS.VIEW, "room");
  run("layout.select", { stack: "team-stage", child: "room-stage" });
  dispatchTerminalSlotFocus(targetAddr, "room", SHARED_KEYS.ROOM_ACTIVE_TERMINAL, cx, { prevView });
}

function resolveUiTerminalMachine(addr, idCtx = null) {
  const clean = String(addr || "").trim();
  if (!clean) return "";
  if (idCtx) {
    const norm = normalizeTerminalAddress(clean, idCtx);
    if (norm?.ok && norm.machine) return norm.machine;
  }
  if (!clean.includes("/") || clean.startsWith("local/")) return "local";
  return clean.slice(0, clean.indexOf("/"));
}

export function restoreRoomTerminalFocus(cx = null, opts = {}) {
  const prevView = shared(SHARED_KEYS.VIEW);
  setShared(SHARED_KEYS.VIEW, "room");
  run("layout.select", { stack: "team-stage", child: "room-stage" });
  const terms = opts?.terminals !== undefined ? (opts.terminals || []) : (terminals() || []);
  const idCtx = opts?.identityContext || null;
  const rawSelected = String(shared(SHARED_KEYS.SELECTED_TERMINAL) || "").trim();
  const resolvedSelected = resolveUiTerminalAddress(rawSelected, idCtx, terms);
  const selectedTerm = resolvedSelected
    ? terms.find((t) => matchesLocalNormalizedAddr(resolvedSelected, t?.address))
    : null;
  const selectedIsLive = Boolean(
    resolvedSelected &&
    !isRoomShellFocusAddr(resolvedSelected, terms) &&
    (terms.length === 0 ? true : (selectedTerm && isTerminalLive(selectedTerm))),
  );

  let agentAddr = selectedIsLive ? resolvedSelected : "";
  if (!agentAddr) {
    const resolvedFallback = resolveUiTerminalAddress(opts?.fallbackAgent, idCtx, terms);
    if (resolvedFallback && !isRoomShellFocusAddr(resolvedFallback, terms)) {
      const fbTerm = terms.find((t) => matchesLocalNormalizedAddr(resolvedFallback, t?.address));
      if (terms.length === 0 || (fbTerm && isTerminalLive(fbTerm))) {
        agentAddr = resolvedFallback;
      }
    }
  }
  if (!agentAddr && terms.length > 0) {
    const liveNonShell = terms.find(
      (t) => t?.address && isTerminalLive(t) && !isRoomShellFocusAddr(t.address, terms),
    );
    if (liveNonShell?.address) {
      agentAddr = resolveUiTerminalAddress(liveNonShell.address, idCtx, terms) || liveNonShell.address;
    }
  }
  if (agentAddr && agentAddr !== rawSelected) {
    setShared(SHARED_KEYS.SELECTED_TERMINAL, agentAddr);
  }

  const rawActiveShell = String(shared(SHARED_KEYS.ROOM_ACTIVE_TERMINAL) || "").trim();
  if (rawActiveShell) {
    const shellAddr = resolveUiTerminalAddress(rawActiveShell, idCtx, terms);
    const liveShell = shellAddr
      ? terms.find((t) => matchesLocalNormalizedAddr(shellAddr, t?.address) && isTerminalLive(t))
      : null;
    const sameMachine = Boolean(
      selectedIsLive &&
      agentAddr &&
      liveShell &&
      resolveUiTerminalMachine(liveShell.address || shellAddr, idCtx) === resolveUiTerminalMachine(agentAddr, idCtx),
    );
    if (sameMachine) {
      if (rawActiveShell !== shellAddr) {
        setShared(SHARED_KEYS.ROOM_ACTIVE_TERMINAL, shellAddr);
      }
      dispatchTerminalSlotFocus(shellAddr, "room", SHARED_KEYS.ROOM_ACTIVE_TERMINAL, cx, { prevView });
      return;
    }
    setShared(SHARED_KEYS.ROOM_ACTIVE_TERMINAL, "");
  }

  if (!agentAddr) return;
  dispatchTerminalSlotFocus(agentAddr, "room", SHARED_KEYS.SELECTED_TERMINAL, cx, { prevView });
}

// Explicit Herdr Space binding only (herdrTarget or herdr.space label), never folder-inferred
// spaceKey. A machine-qualified space id must name the agent's own machine (else null).
function resolveExplicitShellSpace(ctx, target) {
  const raw = String(ctx?.herdrTarget?.spaceId || ctx?.labels?.["herdr.space"] || "").trim();
  if (!raw) return null;
  const targetMachine = target.isLocal || !target.machine ? "local" : machineKey(target.machine);
  const slash = raw.indexOf("/");
  if (slash > 0) {
    if (machineKey(raw.slice(0, slash)) !== targetMachine) return null;
    return { spaceId: targetMachine === "local" ? raw.slice(slash + 1) : raw, machine: targetMachine };
  }
  if (targetMachine === "local") return { spaceId: raw, machine: "local" };
  return { spaceId: `${targetMachine}/${raw}`, machine: targetMachine };
}

function openAgentShellInSpace(target, space, connectedMachines) {
  const refuse = (reason) => ({ ...target, ok: false, spaceId: space.spaceId, reason });
  const readiness = resolveSpaceReadiness(connectedMachines, space.machine);
  if (!readiness.ready) return refuse(readiness.reason || "Space machine layout is not ready");
  if (!(spaces() || []).some((sp) => String(sp?.id) === space.spaceId)) {
    return refuse("The agent's Herdr Space is no longer open");
  }
  const args = { space: space.spaceId, ...(target.folder ? { folder: target.folder } : {}), focus: false };
  try {
    run("tab.new", args);
  } catch {
    return refuse("Could not open a tab in the agent's Herdr Space (this Herdr version may not support tab.new)");
  }
  return { ...target, spaceId: space.spaceId, cmd: "tab.new", args };
}

export function openAgentShell(ctx, state, opts = {}) {
  if (checking()) return { ok: false, reason: "checking" };
  const connectedMachines = opts?.machines ?? machines();
  const target = resolveAgentShellTarget(ctx, state, connectedMachines);
  const hasExplicitSpace = Boolean(ctx?.herdrTarget?.spaceId || ctx?.labels?.["herdr.space"]);
  if (!target.ok) {
    if (!opts?.fallbackToLocal || hasExplicitSpace) return target;
    const args = { machine: "", focus: false };
    run("space.new", args);
    return {
      ok: true,
      isLocal: true,
      machine: "local",
      canonicalMachine: "",
      displayMachine: "local",
      folder: "",
      fallback: true,
      fallbackReason: target.reason || "No agent terminal focused",
      cmd: "space.new",
      args,
    };
  }
  const explicitSpace = resolveExplicitShellSpace(ctx, target);
  if (explicitSpace) return openAgentShellInSpace(target, explicitSpace, connectedMachines);
  const args = target.isLocal
    ? { machine: "", folder: target.folder, focus: false }
    : { machine: target.machine, folder: target.folder, focus: false };
  // In Herdr 0.1.20+, omitted `machine` in space.new from clicks/mods follows the focused
  // space's machine; passing `machine: ""` explicitly selects this computer (local), and
  // `focus: false` keeps the operator in Team layout.
  run("space.new", args);
  return { ...target, cmd: "space.new", args };
}

export function openCustomShellTarget({ machine = "local", folder = "" } = {}) {
  if (checking()) return { ok: false, reason: "checking" };
  const cleanMachine = String(machine || "local").trim() || "local";
  const cleanFolder = String(folder || "").trim();
  const isLocal = cleanMachine === "local";
  const args = isLocal
    ? { machine: "", ...(cleanFolder ? { folder: cleanFolder } : {}), focus: false }
    : { machine: cleanMachine, ...(cleanFolder ? { folder: cleanFolder } : {}), focus: false };
  run("space.new", args);
  return { ok: true, isLocal, machine: cleanMachine, folder: cleanFolder, cmd: "space.new", args };
}

export function peekTerminal(address) {
  if (checking()) return false;
  const target = String(address || "").trim();
  if (!target) return false;
  run("terminal.peek", { terminal: target });
  return true;
}

export function killShellTerminal(address) {
  if (checking()) return false;
  const target = String(address || "").trim();
  if (!target) return false;
  run("terminal.kill", { terminal: target });
  return true;
}
