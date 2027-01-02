// Two-way synchronization between Herdr space/tab labels and Flock agent card labels (team.title).

import { agents, checking, machines, notify, panes, run, spaces, terminals } from "herdr";
import { bumpDataVersion } from "../../client_optimistic.js";
import { makeSleepFn, runHc } from "../../client_transport.js";
import {
  getIdentityContext,
  isCanonicalTerminal,
  normalizeTerminalAddress,
  routeForCanonicalTerminal,
} from "./queue.js";
import {
  buildHerdrSpaceIndex,
  cleanStr,
  computeCardTargetOwnership,
  countHerdrTargetOccupants,
  isHerdrTargetLayoutReady,
  resolveExplicitRenameTarget,
  resolveHerdrLabelTarget,
} from "./window_labels_targets.js";

export {
  buildHerdrSpaceIndex,
  computeCardTargetOwnership,
  isHerdrTargetLayoutReady,
  resolveHerdrLabelTarget,
};

const PENDING_TTL_MS = 5000;
const RETRY_COOLDOWN_MS = 10000;
const IN_FLIGHT_STALE_MS = 15000;

export function createWindowLabelSyncState() {
  return {
    seq: 0,
    byTerminal: new Map(),
    lastConflictKeyByTerminal: new Map(),
    inFlight: false,
    inFlightStartedAt: 0,
  };
}

export function resolveTerminalHerdrTargetAndName({
  address = "",
  canonicalAddress = "",
  labels = {},
  profile = null,
  term = null,
  agentEntry = null,
  agentSlug = "",
  beadId = "",
  fallbackName = "",
  liveAgents = [],
  idCtx = null,
  syncState = null,
} = {}) {
  const spaceIndex = buildHerdrSpaceIndex(
    (typeof spaces === "function" ? spaces() : []) || [],
    (typeof panes === "function" ? panes() : []) || [],
    liveAgents,
    idCtx,
  );
  const herdrTarget = resolveHerdrLabelTarget({
    address,
    canonicalAddress,
    agentEntry,
    term,
    spaceIndex,
  });
  const displayName = resolveSyncedDisplayName({
    address,
    canonicalAddress,
    labels,
    profile,
    term,
    agentEntry,
    agentSlug,
    beadId,
    fallbackName,
    herdrTarget,
    syncState,
    isTargetOwner: true,
  });
  return { herdrTarget, displayName };
}

function normSlugToken(s) {
  return String(s || "").toLowerCase().replace(/[^a-z0-9]+/g, "-");
}

export function resolveSyncedDisplayName({
  address = "",
  canonicalAddress = "",
  labels = {},
  profile = null,
  term = null,
  agentEntry = null,
  agentSlug = "",
  beadId = "",
  fallbackName = "",
  herdrTarget = null,
  syncState = null,
  isTargetOwner = true,
  nowMs = null,
} = {}) {
  const titleLabel = cleanStr(labels?.["team.title"]);
  const herdrNamedLabel = (herdrTarget?.named && herdrTarget?.name)
    ? cleanStr(herdrTarget.name)
    : "";
  const profileName = cleanStr(profile?.display_name);
  const cleanBeadId = cleanStr(beadId);
  const termName = cleanStr(term?.name);
  const termMatchesBead = Boolean(
    cleanBeadId &&
    termName &&
    (termName.includes(cleanBeadId) || normSlugToken(termName).includes(normSlugToken(cleanBeadId))),
  );
  const hasBareRoleTitle = Boolean(cleanBeadId && (!titleLabel || titleLabel === profileName));
  const fallback =
    (hasBareRoleTitle && termMatchesBead ? termName : "") ||
    profileName ||
    termName ||
    cleanStr(agentEntry?.space_name) ||
    cleanStr(agentEntry?.title) ||
    cleanStr(agentSlug) ||
    cleanStr(fallbackName) ||
    cleanStr(address);

  const termKey = cleanStr(canonicalAddress || address);
  const prev = (syncState?.byTerminal && termKey) ? syncState.byTerminal.get(termKey) : null;
  const now = typeof nowMs === "number" ? nowMs : Date.now();

  if (prev && isTargetOwner && herdrTarget) {
    let effPrevTitle = prev.titleLabel;
    let effPrevHerdr = prev.herdrName;
    let effPrevNamed = Boolean(prev.herdrNamed);
    const withinPending = (now - (prev.pendingAt || 0)) < PENDING_TTL_MS;
    if (prev.pendingDir === "to_flock" && withinPending) {
      if (titleLabel === prev.pendingValue) {
        effPrevTitle = prev.pendingValue;
      } else if (herdrNamedLabel === prev.pendingValue && Boolean(herdrTarget.named) === Boolean(prev.pendingValue)) {
        return cleanStr(prev.pendingValue) || fallback;
      } else if (titleLabel === prev.prePushTitle || titleLabel === prev.titleLabel) {
        return cleanStr(prev.pendingValue) || fallback;
      }
    }
    if (prev.pendingDir === "to_herdr" && withinPending) {
      if (herdrNamedLabel === prev.pendingValue && Boolean(herdrTarget.named) === Boolean(prev.pendingValue)) {
        effPrevHerdr = prev.pendingValue;
        effPrevNamed = Boolean(prev.pendingValue);
      } else if (titleLabel === prev.pendingValue) {
        return cleanStr(prev.pendingValue) || fallback;
      } else if (herdrNamedLabel === prev.prePushHerdr || herdrNamedLabel === prev.herdrName) {
        return cleanStr(prev.pendingValue) || fallback;
      }
    }
    const targetMatchesPendingTab = Boolean(
      prev.pendingDir === "to_herdr" &&
      withinPending &&
      prev.herdrKind === "tab" &&
      herdrTarget.tabId === prev.herdrTargetId &&
      !herdrTarget.named,
    );
    const herdrChanged =
      (herdrTarget.id !== prev.herdrTargetId && !targetMatchesPendingTab) ||
      herdrNamedLabel !== effPrevHerdr ||
      Boolean(herdrTarget.named) !== effPrevNamed;
    const flockChanged = titleLabel !== effPrevTitle;
    if (herdrChanged && !flockChanged) {
      return herdrNamedLabel || fallback;
    }
    if (
      prev.lastDir === "to_flock" &&
      !prev.pendingDir &&
      !flockChanged &&
      herdrTarget.kind === "tab" &&
      herdrTarget.named &&
      herdrNamedLabel
    ) {
      return herdrNamedLabel;
    }
  }

  if (titleLabel && !(hasBareRoleTitle && termMatchesBead && titleLabel === profileName)) {
    if (!prev && isTargetOwner && herdrNamedLabel) {
      if ((herdrTarget?.kind === "tab" && herdrTarget?.named) || (profileName && titleLabel === profileName)) {
        return herdrNamedLabel;
      }
    }
    return titleLabel;
  }

  if (isTargetOwner && herdrNamedLabel) {
    return herdrNamedLabel;
  }

  return fallback;
}

function makeSettledRecord(titleLabel, target, isOwner) {
  const herdrLabel = (target?.named && target?.name) ? cleanStr(target.name) : "";
  return {
    titleLabel,
    herdrTargetId: target ? String(target.id) : "",
    herdrKind: target ? String(target.kind) : "",
    herdrName: herdrLabel,
    herdrNamed: Boolean(target?.named && herdrLabel),
    isOwner: Boolean(isOwner),
    pendingDir: "",
    pendingValue: "",
    pendingAt: 0,
    prePushTitle: "",
    prePushHerdr: "",
    lastDir: "",
    lastAttemptAt: 0,
    lastFailedAt: 0,
  };
}

function resolveHcTargetAddress(card, idCtx, allTerminals) {
  if (card?.canonicalAddress && idCtx) {
    const route = routeForCanonicalTerminal(card.canonicalAddress, idCtx, allTerminals || []);
    if (route?.ok && route.uiAddress) return route.uiAddress;
  }
  return cleanStr(card?.address);
}

function makeConflict(termKey, dir, keptValue, droppedDir, droppedValue) {
  return {
    keptDir: dir === "to_herdr" ? "flock" : "herdr",
    keptValue: keptValue || "(default)",
    droppedDir,
    droppedValue: droppedValue || "(default)",
    key: `${termKey}|${dir}|${keptValue}|${droppedValue}`,
  };
}

function resolvePendingSync(prev, target, termKey, titleLabel, herdrLabel, settle) {
  let effPrev = prev;
  let dir = "";
  let nextValue = "";
  let conflict = null;

  if (prev.pendingDir === "to_herdr") {
    const targetMatchesPendingTab = prev.herdrKind === "tab" && target.tabId === prev.herdrTargetId && !target.named;
    if (target.id !== prev.herdrTargetId && !targetMatchesPendingTab) {
      effPrev = { ...prev, titleLabel: prev.pendingValue, herdrName: prev.pendingValue, herdrNamed: Boolean(prev.pendingValue) };
    } else {
      const settledHerdr = herdrLabel === prev.pendingValue && Boolean(target.named) === Boolean(prev.pendingValue) && !targetMatchesPendingTab;
      const flockMoved = titleLabel !== prev.pendingValue && titleLabel !== prev.prePushTitle;
      const herdrMoved = !targetMatchesPendingTab && herdrLabel !== prev.prePushHerdr && herdrLabel !== prev.pendingValue;
      if (settledHerdr && !flockMoved) return { done: settle(true) };
      if (settledHerdr && flockMoved) {
        effPrev = { ...prev, herdrName: prev.pendingValue, herdrNamed: Boolean(prev.pendingValue), titleLabel: prev.pendingValue };
      } else if (herdrMoved && !flockMoved) {
        dir = "to_herdr";
        nextValue = prev.pendingValue;
        conflict = makeConflict(termKey, dir, nextValue, "herdr", herdrLabel);
      } else if (!flockMoved && !herdrMoved) {
        return { done: null };
      }
    }
  } else if (prev.pendingDir === "to_flock") {
    const settledFlock = titleLabel === prev.pendingValue;
    const herdrMoved = target.id !== prev.herdrTargetId || (herdrLabel !== prev.pendingValue && herdrLabel !== prev.prePushHerdr);
    const flockMoved = titleLabel !== prev.prePushTitle && titleLabel !== prev.pendingValue;
    if (settledFlock && !herdrMoved) return { done: settle(true) };
    if (settledFlock && herdrMoved) {
      effPrev = { ...prev, titleLabel: prev.pendingValue, herdrName: prev.pendingValue, herdrNamed: Boolean(prev.pendingValue) };
    } else if (flockMoved && !herdrMoved) {
      dir = "to_flock";
      nextValue = prev.pendingValue;
      conflict = makeConflict(termKey, dir, nextValue, "flock", titleLabel);
    } else if (!herdrMoved && !flockMoved) {
      return { done: null };
    }
  }
  return { effPrev, dir, nextValue, conflict };
}

function planSingleCardSync(card, isOwner, prev, { connectedMachines, idCtx, allTerminals, nowMs }) {
  const target = card?.herdrTarget || null;
  const termKey = cleanStr(card?.canonicalAddress || card?.address);
  if (!target || !termKey) return null;

  const titleLabel = cleanStr(card?.labels?.["team.title"]);
  const herdrLabel = (target.named && target.name) ? cleanStr(target.name) : "";
  const settle = (owner = isOwner) => {
    const nextRec = makeSettledRecord(titleLabel, target, owner);
    if (
      prev &&
      !prev.pendingDir &&
      prev.titleLabel === nextRec.titleLabel &&
      prev.herdrTargetId === nextRec.herdrTargetId &&
      prev.herdrName === nextRec.herdrName &&
      Boolean(prev.herdrNamed) === Boolean(nextRec.herdrNamed) &&
      Boolean(prev.isOwner) === Boolean(nextRec.isOwner)
    ) {
      return null;
    }
    return { settled: { termKey, record: nextRec } };
  };

  if (!isOwner) return settle(false);

  let effPrev = prev;
  let dir = "";
  let nextValue = "";
  let conflict = null;

  if (prev && prev.pendingDir && (nowMs - (prev.pendingAt || 0) < PENDING_TTL_MS)) {
    const pendingRes = resolvePendingSync(prev, target, termKey, titleLabel, herdrLabel, settle);
    if ("done" in pendingRes) return pendingRes.done;
    effPrev = pendingRes.effPrev;
    dir = pendingRes.dir;
    nextValue = pendingRes.nextValue;
    conflict = pendingRes.conflict;
  }

  const profileName = cleanStr(card?.profile?.display_name);
  if (!dir && !effPrev) {
    if (titleLabel === herdrLabel) return settle(true);
    if (titleLabel && !herdrLabel) { dir = "to_herdr"; nextValue = titleLabel; }
    else if (!titleLabel && herdrLabel) { dir = "to_flock"; nextValue = herdrLabel; }
    else if (target.kind === "tab" && target.named && herdrLabel) { dir = "to_flock"; nextValue = herdrLabel; }
    else if (profileName && titleLabel === profileName) { dir = "to_flock"; nextValue = herdrLabel; }
    else { dir = "to_herdr"; nextValue = titleLabel; }
  } else if (!dir) {
    const flockChanged = titleLabel !== effPrev.titleLabel;
    const herdrChanged = target.id !== effPrev.herdrTargetId || herdrLabel !== effPrev.herdrName || Boolean(target.named) !== Boolean(effPrev.herdrNamed);
    if (!flockChanged && !herdrChanged) {
      if (titleLabel === herdrLabel) return settle(true);
      if (nowMs - (effPrev.lastFailedAt || effPrev.lastAttemptAt || 0) < RETRY_COOLDOWN_MS) return null;
      if (effPrev.lastDir === "to_herdr") { dir = "to_herdr"; nextValue = titleLabel; }
      else if (effPrev.lastDir === "to_flock") { dir = "to_flock"; nextValue = herdrLabel; }
      else if (titleLabel) { dir = "to_herdr"; nextValue = titleLabel; }
      else { dir = "to_flock"; nextValue = herdrLabel; }
    } else if (herdrChanged && !flockChanged) {
      if (herdrLabel === titleLabel) return settle(true);
      dir = "to_flock";
      nextValue = herdrLabel;
    } else if (flockChanged && !herdrChanged) {
      if (titleLabel === herdrLabel) return settle(true);
      dir = "to_herdr";
      nextValue = titleLabel;
    } else {
      if (titleLabel === herdrLabel) return settle(true);
      if (herdrLabel && !titleLabel) {
        dir = "to_flock";
        nextValue = herdrLabel;
        conflict = makeConflict(termKey, dir, nextValue, "flock", "");
      } else {
        dir = "to_herdr";
        nextValue = titleLabel;
        conflict = makeConflict(termKey, dir, nextValue, "herdr", herdrLabel);
      }
    }
  }

  if (dir === "to_herdr") {
    if (!isHerdrTargetLayoutReady(target, connectedMachines, idCtx)) return null;
    return {
      action: {
        dir: "to_herdr",
        termKey,
        cmd: target.kind === "tab" ? "tab.rename" : "space.rename",
        targetId: target.id,
        targetKind: target.kind,
        name: nextValue,
        prevTitle: titleLabel,
        prevHerdr: herdrLabel,
        target,
        conflict,
      },
    };
  }
  if (dir === "to_flock") {
    const hcTarget = resolveHcTargetAddress(card, idCtx, allTerminals);
    if (!hcTarget) return null;
    return {
      action: {
        dir: "to_flock",
        termKey,
        hcTarget,
        targetId: target.id,
        targetKind: target.kind,
        name: nextValue,
        prevTitle: titleLabel,
        prevHerdr: herdrLabel,
        target,
        conflict,
      },
    };
  }
  return null;
}

export function planWindowLabelSync({
  cards = [],
  connectedMachines = [],
  idCtx = null,
  allTerminals = [],
  syncState = null,
  nowMs = Date.now(),
} = {}) {
  const actions = [];
  const settledUpdates = [];
  const ownerSet = computeCardTargetOwnership(cards);
  const byTerminal = syncState?.byTerminal || new Map();

  for (const card of Array.isArray(cards) ? cards : []) {
    const termKey = cleanStr(card?.canonicalAddress || card?.address);
    const res = planSingleCardSync(card, ownerSet.has(card), termKey ? (byTerminal.get(termKey) || null) : null, {
      connectedMachines,
      idCtx,
      allTerminals,
      nowMs,
    });
    if (res?.settled) settledUpdates.push(res.settled);
    if (res?.action) actions.push(res.action);
  }

  return { actions, settledUpdates };
}

function pruneExitedWindowLabelEntries(syncState, cards, termsList, idCtx) {
  const liveAddrs = new Set();
  for (const card of Array.isArray(cards) ? cards : []) {
    const addr = cleanStr(card?.address);
    const canon = cleanStr(card?.canonicalAddress);
    if (addr) liveAddrs.add(addr);
    if (canon) liveAddrs.add(canon);
  }
  for (const term of termsList) {
    if (term?.state && term.state !== "live") continue;
    const addr = cleanStr(term?.address);
    if (!addr) continue;
    liveAddrs.add(addr);
    if (idCtx) {
      const norm = normalizeTerminalAddress(addr, idCtx);
      if (norm?.ok) {
        if (norm.canonical) liveAddrs.add(norm.canonical);
        if (norm.uiAddress) liveAddrs.add(norm.uiAddress);
        if (norm.isLocal && norm.terminalId) liveAddrs.add(`local/${norm.terminalId}`);
      }
    }
  }
  const shouldKeep = (key) => liveAddrs.has(key) || (!idCtx && isCanonicalTerminal(key));
  for (const key of Array.from(syncState.byTerminal.keys())) {
    if (!shouldKeep(key)) syncState.byTerminal.delete(key);
  }
  for (const key of Array.from(syncState.lastConflictKeyByTerminal.keys())) {
    if (!shouldKeep(key)) syncState.lastConflictKeyByTerminal.delete(key);
  }
}

export function maybeSyncWindowLabels(
  view,
  cx,
  cards,
  state,
  {
    connectedMachines = null,
    allTerminals = null,
    nowMs = Date.now(),
  } = {},
) {
  if (checking() || view?.role !== "sidebar") return false;
  if (!view.windowLabelSync) {
    view.windowLabelSync = view.client?._windowLabelSync || createWindowLabelSyncState();
  }
  const syncState = view.windowLabelSync;
  if (view.client) view.client._windowLabelSync = syncState;

  if (syncState.inFlight && (nowMs - (syncState.inFlightStartedAt || 0) < IN_FLIGHT_STALE_MS)) {
    return false;
  }

  const idCtx = getIdentityContext(state);
  const machinesList = Array.isArray(connectedMachines) ? connectedMachines : (machines() || []);
  const termsList = Array.isArray(allTerminals) ? allTerminals : (terminals() || []);
  const plan = planWindowLabelSync({
    cards,
    connectedMachines: machinesList,
    idCtx,
    allTerminals: termsList,
    syncState,
    nowMs,
  });

  if (!(syncState.lastConflictKeyByTerminal instanceof Map)) {
    syncState.lastConflictKeyByTerminal = new Map();
  }
  pruneExitedWindowLabelEntries(syncState, cards, termsList, idCtx);
  for (const upd of plan.settledUpdates) {
    syncState.byTerminal.set(upd.termKey, upd.record);
    if (!upd.record.pendingDir && upd.record.titleLabel === upd.record.herdrName) {
      syncState.lastConflictKeyByTerminal.delete(upd.termKey);
    }
  }

  if (plan.settledUpdates.length > 0) {
    syncState.seq = (syncState.seq || 0) + 1;
  }

  if (plan.actions.length === 0) {
    return false;
  }

  if (!cx || typeof cx.spawn !== "function") {
    return false;
  }

  for (const act of plan.actions) {
    syncState.byTerminal.set(act.termKey, {
      titleLabel: act.prevTitle,
      herdrTargetId: act.target.id,
      herdrKind: act.target.kind,
      herdrName: act.prevHerdr,
      herdrNamed: Boolean(act.target.named && act.prevHerdr),
      isOwner: true,
      pendingDir: act.dir,
      pendingValue: act.name,
      pendingAt: nowMs,
      prePushTitle: act.prevTitle,
      prePushHerdr: act.prevHerdr,
      lastDir: act.dir,
      lastAttemptAt: nowMs,
      lastFailedAt: 0,
    });
  }
  syncState.seq = (syncState.seq || 0) + 1;

  syncState.inFlight = true;
  syncState.inFlightStartedAt = nowMs;

  cx.spawn(async (asyncCx) => {
    const sleepFn = makeSleepFn(asyncCx);
    let flockMutated = false;
    try {
      for (const act of plan.actions) {
        let actOk = false;
        if (act.dir === "to_herdr") {
          try {
            run(act.cmd, { id: act.targetId, name: act.name });
            actOk = true;
          } catch (_e) {
            const rec = syncState.byTerminal.get(act.termKey);
            if (rec && rec.pendingDir === "to_herdr") {
              rec.pendingDir = "";
              rec.lastFailedAt = Date.now();
            }
          }
        } else if (act.dir === "to_flock") {
          let res = { code: 1, stdout: "", stderr: "" };
          try {
            res = await runHc(["label", act.hcTarget, `team.title=${act.name}`], {
              timeoutMs: 10000,
              label: "hc label",
              sleep: sleepFn,
            });
          } catch (e) {
            res = { code: 1, stdout: "", stderr: String(e?.message || e) };
          }
          if (res?.code === 0) {
            flockMutated = true;
            actOk = true;
          } else {
            const rec = syncState.byTerminal.get(act.termKey);
            if (rec && rec.pendingDir === "to_flock") {
              rec.pendingDir = "";
              rec.lastFailedAt = Date.now();
            }
          }
        }
        if (actOk && act.conflict) {
          const prevConflictKey = syncState.lastConflictKeyByTerminal.get(act.termKey) || "";
          if (act.conflict.key !== prevConflictKey) {
            syncState.lastConflictKeyByTerminal.set(act.termKey, act.conflict.key);
            const droppedLabel = act.conflict.droppedDir === "herdr" ? "Herdr" : "Flock";
            notify({
              title: "Label sync conflict",
              body: `Kept "${act.conflict.keptValue}" and dropped concurrent ${droppedLabel} rename "${act.conflict.droppedValue}"`,
              level: "warning",
            });
          }
        }
      }
      if (flockMutated) {
        bumpDataVersion();
      }
    } finally {
      syncState.inFlight = false;
      asyncCx.notify();
    }
  });

  return true;
}

export function syncExplicitRenameToHerdr({
  addr = "",
  newName = "",
  state = null,
  client = null,
  spacesList = null,
  panesList = null,
  liveAgents = null,
  allTerminals = null,
  connectedMachines = null,
} = {}) {
  if (checking()) return { synced: false, target: null };
  const cleanAddr = cleanStr(addr);
  const cleaned = cleanStr(newName);
  if (!cleanAddr) return { synced: false, target: null };

  const idCtx = getIdentityContext(state);
  const norm = idCtx ? normalizeTerminalAddress(cleanAddr, idCtx) : null;
  const canonicalAddress = norm?.ok && norm.canonical ? norm.canonical : "";
  const terms = Array.isArray(allTerminals) ? allTerminals : (terminals() || []);
  const liveAgs = Array.isArray(liveAgents) ? liveAgents : (agents() || []);
  const spList = Array.isArray(spacesList) ? spacesList : (spaces() || []);
  const pnList = Array.isArray(panesList) ? panesList : (panes() || []);
  const machList = Array.isArray(connectedMachines) ? connectedMachines : (machines() || []);

  const spaceIndex = buildHerdrSpaceIndex(spList, pnList, liveAgs, idCtx);
  const term = terms.find((t) => {
    const tAddr = cleanStr(t?.address);
    if (!tAddr) return false;
    if (tAddr === cleanAddr) return true;
    if (canonicalAddress && idCtx) {
      const tNorm = normalizeTerminalAddress(tAddr, idCtx);
      return Boolean(tNorm?.ok && tNorm.canonical === canonicalAddress);
    }
    return false;
  }) || null;

  const target = resolveHerdrLabelTarget({
    address: cleanAddr,
    canonicalAddress,
    term,
    spaceIndex,
  });
  if (!target) return { synced: false, target: null };

  const { agentCountByTab, spaceMemberCountBySpace } = countHerdrTargetOccupants({
    terms,
    liveAgs,
    pnList,
    spaceIndex,
    idCtx,
    targetAddr: cleanAddr,
    targetCanonical: canonicalAddress,
  });
  const { effectiveTarget, blockedShared } = resolveExplicitRenameTarget({
    target,
    spaceIndex,
    agentCountByTab,
    spaceMemberCountBySpace,
  });

  const currentHerdrLabel = effectiveTarget.named ? cleanStr(effectiveTarget.name) : "";
  const termKey = canonicalAddress || cleanAddr;
  const syncState = client?._windowLabelSync || null;
  let synced = false;

  if (!blockedShared && cleaned !== currentHerdrLabel && isHerdrTargetLayoutReady(effectiveTarget, machList, idCtx)) {
    const cmd = effectiveTarget.kind === "tab" ? "tab.rename" : "space.rename";
    try {
      run(cmd, { id: effectiveTarget.id, name: cleaned });
      synced = true;
    } catch (_e) {
      synced = false;
    }
  }

  if (syncState?.byTerminal && termKey) {
    const now = Date.now();
    const prev = syncState.byTerminal.get(termKey);
    const needsSync = !blockedShared && cleaned !== currentHerdrLabel;
    syncState.byTerminal.set(termKey, {
      titleLabel: cleaned,
      herdrTargetId: effectiveTarget.id,
      herdrKind: effectiveTarget.kind,
      herdrName: currentHerdrLabel,
      herdrNamed: effectiveTarget.named,
      isOwner: !blockedShared,
      pendingDir: synced ? "to_herdr" : "",
      pendingValue: synced ? cleaned : "",
      pendingAt: synced ? now : 0,
      prePushTitle: prev?.titleLabel || "",
      prePushHerdr: currentHerdrLabel,
      lastDir: needsSync ? "to_herdr" : "",
      lastAttemptAt: synced ? now : 0,
      lastFailedAt: 0,
    });
    syncState.seq = (syncState.seq || 0) + 1;
  }

  return { synced, target: effectiveTarget };
}
