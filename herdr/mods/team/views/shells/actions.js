// Coordinator actions for Shells room navigation, spawn focus containment, and 2-click Stop.

import { agents, checking, focused, machines, run, setShared, shared, terminals } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import {
  focusShellInRoom,
  killShellTerminal,
  openAgentShell,
  openCustomShellTarget,
  resolveAgentShellTarget,
  resolveFocusedContext,
  restoreRoomTerminalFocus,
} from "../helpers/focus.js";
import { resolveFleetIndexes } from "../helpers/fleet_indexes.js";
import { getIdentityContext, resolveUiTerminalAddress } from "../helpers/queue.js";
import { isRoomShellFocusAddr, isTerminalLive, matchesLocalNormalizedAddr } from "../helpers/terminal_kind.js";
import {
  collectRoomShells,
  filterShells,
  groupShells,
  normalizeFolderPath,
  resolveSelectedShell,
  scheduleLoadShellTail,
  setConfirmKillAddr,
} from "./data.js";

/**
 * The shells in the order the operator currently sees them: grouped, filtered and sorted exactly
 * as the list renders. Stop-and-advance must walk this list, not the unfiltered set, or it jumps
 * to the top row instead of the neighbour.
 */
export function visibleShellOrder(shellData, view) {
  const all = shellData?.all || [];
  const ls = view?.shellsList || null;
  if (!ls) return all;
  const filtered = filterShells(all, { query: ls.searchText, machineFilter: ls.machineFilter });
  return groupShells(filtered, ls.groupBy, getRoomAgentContext(shellData?.state || null, view)).flatMap(
    (sec) => sec.shells,
  );
}

export function getRoomAgentContext(state, view = null, preloaded = null) {
  const effState = state || (view?.client?.snapshot ? view.client.snapshot() : {});
  const liveAgents = preloaded?.liveAgents !== undefined ? preloaded.liveAgents : (agents() || []);
  const allTerms = preloaded?.allTerms !== undefined ? preloaded.allTerms : (terminals() || []);
  const focusedInfo = preloaded?.focusedInfo !== undefined ? preloaded.focusedInfo : focused();
  const selectedTerminal = String(shared(SHARED_KEYS.SELECTED_TERMINAL) || "").trim();
  const fleetIndexes = preloaded?.fleetIndexes || resolveFleetIndexes(view, effState, liveAgents, allTerms, focusedInfo);

  return resolveFocusedContext(
    effState,
    liveAgents,
    allTerms,
    focusedInfo,
    selectedTerminal,
    { cards: fleetIndexes.cards, fleetIndexes, preferSelected: true, noFallback: true },
  );
}

export function resolveShellRoomNewTarget(
  agentCtx,
  state,
  connectedMachines = null,
  precomputedShellTarget = null,
) {
  const shellTarget = precomputedShellTarget || resolveAgentShellTarget(agentCtx, state, connectedMachines);
  if (shellTarget.ok) {
    const machineLabel = shellTarget.isLocal ? "local" : (shellTarget.displayMachine || shellTarget.machine);
    return {
      ...shellTarget,
      fallback: false,
      tooltip: `Open shell on ${machineLabel} in ${shellTarget.folder}`,
    };
  }

  let reason = "";
  if (!agentCtx) {
    reason = "no agent focused";
  } else if (shellTarget.displayMachine && /offline/i.test(shellTarget.reason || "")) {
    reason = `${shellTarget.displayMachine} is offline`;
  } else {
    reason = shellTarget.reason || "agent machine unavailable";
  }

  return {
    ok: true,
    isLocal: true,
    machine: "local",
    canonicalMachine: "",
    displayMachine: "local",
    folder: "",
    fallback: true,
    reason,
    tooltip: `Open shell on local (${reason}; defaulting to local)`,
  };
}

export function openRoomView(cx = null, opts = {}) {
  if (checking()) return;
  const effState = opts?.state || (opts?.view?.client?.snapshot ? opts.view.client.snapshot() : {});
  const allTerms = opts?.terminals ?? terminals() ?? [];
  const liveAgents = opts?.agents ?? agents() ?? [];
  const idCtx = getIdentityContext(effState);
  const selected = String(shared(SHARED_KEYS.SELECTED_TERMINAL) || "").trim();
  const resolvedSelected = resolveUiTerminalAddress(selected, idCtx, allTerms);
  const selectedTerm = resolvedSelected
    ? allTerms.find((t) => matchesLocalNormalizedAddr(resolvedSelected, t?.address))
    : null;
  const selectedIsLive = Boolean(
    resolvedSelected &&
    !isRoomShellFocusAddr(resolvedSelected, allTerms) &&
    (allTerms.length === 0 ? true : (selectedTerm && isTerminalLive(selectedTerm))),
  );
  let fallbackAgent = "";
  if (!selectedIsLive) {
    const focusedAgent = String(focused()?.agent || "").trim();
    const fTerm = focusedAgent
      ? allTerms.find((t) => matchesLocalNormalizedAddr(focusedAgent, t?.address))
      : null;
    if (focusedAgent && !isRoomShellFocusAddr(focusedAgent, allTerms) && (!fTerm || isTerminalLive(fTerm))) {
      fallbackAgent = focusedAgent;
    } else {
      const nonShell = liveAgents.find((a) => {
        if (!a?.address || isRoomShellFocusAddr(a.address, allTerms)) return false;
        const t = allTerms.find((x) => matchesLocalNormalizedAddr(a.address, x?.address));
        return !t || isTerminalLive(t);
      });
      if (nonShell?.address) {
        fallbackAgent = String(nonShell.address).trim();
      } else {
        const liveTerm = allTerms.find(
          (t) => t?.address && isTerminalLive(t) && !isRoomShellFocusAddr(t.address, allTerms),
        );
        fallbackAgent = String(liveTerm?.address || "").trim();
      }
    }
  }
  restoreRoomTerminalFocus(cx, {
    fallbackAgent,
    identityContext: idCtx,
    terminals: allTerms,
  });
}

export function openShellsView(cx = null, opts = {}) {
  if (checking()) return;
  const view = opts?.view || null;
  const effState = opts?.state || (view?.client?.snapshot ? view.client.snapshot() : {});
  const allTerms = opts?.terminals ?? terminals() ?? [];
  const connectedMachines = opts?.machines ?? machines();
  if (!String(shared(SHARED_KEYS.SELECTED_TERMINAL) || "").trim()) {
    const focusedInfo = typeof focused === "function" ? focused() : null;
    const fAddr = String(focusedInfo?.agent || focusedInfo?.terminal || "").trim();
    if (fAddr && !isRoomShellFocusAddr(fAddr, allTerms)) {
      const fTerm = allTerms.find((t) => matchesLocalNormalizedAddr(fAddr, t?.address));
      if (!fTerm || isTerminalLive(fTerm)) {
        setShared(SHARED_KEYS.SELECTED_TERMINAL, fAddr);
      }
    }
  }
  const agentCtx = opts?.agentCtx ?? getRoomAgentContext(effState, view);
  const shellData = collectRoomShells(agentCtx, effState, allTerms, connectedMachines);
  const selectedAddr = String(shared(SHARED_KEYS.SELECTED_SHELL) || "").trim();
  const preferredPool = shellData.matching.length > 0 && !selectedAddr ? shellData.matching : shellData.all;
  const targetShell = selectedAddr
    ? resolveSelectedShell(shellData.all, selectedAddr)
    : (preferredPool[0] || null);

  if (targetShell) {
    focusShellInRoom(targetShell, cx, {
      identityContext: getIdentityContext(effState),
      terminals: allTerms,
    });
    if (Boolean(shared(SHARED_KEYS.SHELL_LINKS_OPEN)) && !targetShell.offline) {
      scheduleLoadShellTail(view, cx, targetShell, { force: false });
    }
    return;
  }

  setConfirmKillAddr(view, "");
  setShared(SHARED_KEYS.SHELL_LINKS_OPEN, false);
  setShared(SHARED_KEYS.VIEW, "shells");
  run("layout.select", { stack: "team-stage", child: "shells-stage" });
  run("layout.select", { stack: "shells-terminal-stack", child: "shells-status" });
  run("layout.hide", { id: "shells-links" });
}

export function selectShellInRoom(shell, view, cx) {
  if (checking() || !shell) return;
  const effState = view?.client?.snapshot ? view.client.snapshot() : {};
  const allTerms = terminals() || [];
  focusShellInRoom(shell, cx, {
    identityContext: getIdentityContext(effState),
    terminals: allTerms,
  });
  if (Boolean(shared(SHARED_KEYS.SHELL_LINKS_OPEN)) && !shell.offline) {
    scheduleLoadShellTail(view, cx, shell, { force: false });
  }
}

export function schedulePollNewShell(
  view,
  cx,
  beforeAddrs,
  target = {},
  { expectedView = "shells", originOwner = "", ctx = null, state = null, onFound } = {},
) {
  if (checking() || !cx || !cx.timer || typeof cx.timer.after !== "function") return;
  const prevSet = beforeAddrs instanceof Set ? beforeAddrs : new Set(beforeAddrs || []);
  const targetFolder = normalizeFolderPath(target.folder || "");
  const defaultView = expectedView === "room" ? "room" : "";
  const cleanOriginOwner = String(originOwner || "").trim();
  let attempts = 0;

  const isContextStillValid = () => {
    if ((shared(SHARED_KEYS.VIEW) || defaultView) !== expectedView) return false;
    if (cleanOriginOwner) {
      const curSelected = String(shared(SHARED_KEYS.SELECTED_TERMINAL) || "").trim();
      if (!matchesLocalNormalizedAddr(curSelected, cleanOriginOwner)) return false;
    }
    return true;
  };

  const poll = (timerCx) => {
    if (checking() || !isContextStillValid()) return;
    attempts += 1;
    const allTerms = terminals() || [];
    const effState = (view?.client?.snapshot ? view.client.snapshot() : null) || state || {};
    const shellData = collectRoomShells(ctx, effState, allTerms, machines());
    const addedMatching = shellData.matching.filter((s) => !prevSet.has(s.address));
    const addedAll = shellData.all.filter((s) => !prevSet.has(s.address));
    const composerFocused = Boolean(shared(SHARED_KEYS.COMPOSER_FOCUSED));
    if (
      addedAll.length > 0 &&
      onFound?.({ addedMatching, addedAll, effState, allTerms, targetFolder, timerCx, composerFocused })
    ) {
      timerCx?.notify?.();
      return;
    }
    if (attempts < 10 && isContextStillValid()) {
      timerCx.timer.after(120, poll);
    }
  };

  cx.timer.after(120, poll);
}

export function scheduleSelectNewShell(view, cx, beforeAddrs, target = {}) {
  const wantMachine = target.displayMachine || target.machine || "";
  schedulePollNewShell(view, cx, beforeAddrs, target, {
    expectedView: "shells",
    onFound: ({ addedAll, effState, allTerms, targetFolder, timerCx }) => {
      const match = addedAll.find((s) => {
        const folderOk = !targetFolder || normalizeFolderPath(s.cwd) === targetFolder;
        const machOk = !wantMachine || s.machine === wantMachine;
        return folderOk && machOk;
      }) || addedAll[0];
      if (!match) return false;
      focusShellInRoom(match, timerCx, {
        identityContext: getIdentityContext(effState),
        terminals: allTerms,
      });
      return true;
    },
  });
}

function spawnShellAndJump(view, cx, opts = {}) {
  if (checking()) return { ok: false, reason: "checking" };
  const allTerms = terminals() || [];
  const beforeAddrs = new Set(
    allTerms.filter((t) => t?.address && isTerminalLive(t)).map((t) => t.address),
  );
  const res = typeof opts.spawn === "function" ? opts.spawn() : null;
  if (!res?.ok) return res;
  setConfirmKillAddr(view, "");
  setShared(SHARED_KEYS.VIEW, "shells");
  run("layout.select", { stack: "team-stage", child: "shells-stage" });
  scheduleSelectNewShell(view, cx, beforeAddrs, res);
  return res;
}

export function spawnAgentShellAndJump(ctx, state, view, cx, opts = {}) {
  return spawnShellAndJump(view, cx, { spawn: () => openAgentShell(ctx, state, opts) });
}

export function spawnCustomShellAndJump({ machine = "local", folder = "" }, view, cx) {
  return spawnShellAndJump(view, cx, { spawn: () => openCustomShellTarget({ machine, folder }) });
}

export function stopShellAndAdvance(shell, allShells, view, cx) {
  if (checking() || !shell) return;
  const currentSelected = String(shared(SHARED_KEYS.SELECTED_SHELL) || "").trim();
  const wasSelected = currentSelected === shell.address ||
    (shell.canonicalAddress && currentSelected === shell.canonicalAddress) ||
    currentSelected === shell.peekAddress;

  setConfirmKillAddr(view, "");
  killShellTerminal(shell.peekAddress || shell.address);

  if (!wasSelected) return;
  // Advance within the list the operator is actually looking at (grouped, filtered, sorted),
  // not the unfiltered set: pick the row that takes the stopped shell's place, falling back to
  // the previous row when the stopped shell was last.
  const list = (allShells || []).filter((s) => s.address !== shell.address);
  if (list.length === 0) {
    setShared(SHARED_KEYS.SELECTED_SHELL, "");
    setShared(SHARED_KEYS.SHELL_LINKS_OPEN, false);
    run("layout.select", { stack: "shells-terminal-stack", child: "shells-status" });
    run("layout.hide", { id: "shells-links" });
    return;
  }
  const stoppedIdx = (allShells || []).findIndex((s) => s.address === shell.address);
  const next = list[Math.min(list.length - 1, Math.max(0, stoppedIdx))] || list[list.length - 1];
  selectShellInRoom(next, view, cx);
}
