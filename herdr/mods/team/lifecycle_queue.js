// Auto-reconcile, local FIFO queue drain, and terminal prompt inspection coordinators.

import { checking, shared, setShared, terminals } from "herdr";
import { SHARED_KEYS } from "./constants.js";
import { parseJsonSafe, makeSleepFn, runHc } from "./client_transport.js";
import { probeWatchedTerminalsOnce, buildLaunchFailureEntry } from "./views/overlays/shell.js";
import { parseTsMs } from "./views/helpers/time.js";
import {
  MESSAGE_STATUS,
  DEFAULT_MAX_ATTEMPTS,
  getIdentityContext,
  isCanonicalTerminal,
  isRetryDeferred,
  normalizeTerminalAddress,
  routeForCanonicalMachine,
  buildLocalQueueContext,
  resolveLocalQueuedTarget,
  deliverQueuedMessage,
  failQueuedMessage,
  flushPendingLocalAcks,
  getPendingAckMap,
} from "./views/helpers/queue.js";

const AUTO_RECONCILE_GRACE_MS = 60000;

function isAutoReconcileCandidate(runRow, nowMs) {
  const runTerm = String(runRow?.terminal || "").trim();
  if (!runTerm) return false;
  const startedRaw = String(runRow?.started_at || "").trim();
  if (startedRaw) {
    const startedMs = parseTsMs(startedRaw);
    if (!Number.isFinite(startedMs) || nowMs - startedMs < AUTO_RECONCILE_GRACE_MS) {
      return false;
    }
  }
  return true;
}

function findTermForRun(runRow, terms, idCtx) {
  const runId = String(runRow?.id || "");
  const runTerm = String(runRow?.terminal || "").trim();
  if (!isCanonicalTerminal(runTerm) || !idCtx) return null;
  let finishedMatch = null;
  for (const term of terms || []) {
    if (!term) continue;
    const addr = String(term.address || "").trim();
    if (!addr) continue;
    const norm = normalizeTerminalAddress(addr, idCtx);
    if (!norm.ok) continue;
    let matched = false;
    if (norm.canonical === runTerm) {
      matched = true;
    } else if (runId && term.labels && term.labels["team.run"] === runId && norm.isLocal) {
      matched = true;
    }
    if (!matched) continue;
    if (term.state !== "finished") return term;
    if (!finishedMatch) finishedMatch = term;
  }
  return finishedMatch;
}

function needsLocalLeaseHeartbeat(state, localRuns, termSnap, idCtx, nowMs) {
  const leases = Array.isArray(state?.leases) ? state.leases : [];
  if (leases.length === 0) return false;
  const localRunIds = new Set(localRuns.map((r) => String(r?.id || "")).filter(Boolean));
  const localRunById = new Map(localRuns.map((r) => [String(r?.id || ""), r]));
  for (const lease of leases) {
    if (!lease || lease.status !== "active") continue;
    const runId = String(lease.run_id || "");
    if (!runId || !localRunIds.has(runId)) continue;
    const runRow = localRunById.get(runId);
    const term = findTermForRun(runRow, termSnap, idCtx);
    if (!term || term.state === "finished") continue;
    const leaseSec = Number(lease.lease_sec) > 0 ? Number(lease.lease_sec) : 300;
    const leaseMs = leaseSec * 1000;
    const hbMs = parseTsMs(lease.heartbeat);
    const expMs = parseTsMs(lease.expires_at);
    const renewAfterMs = Math.max(30000, leaseMs / 3);
    if (Number.isFinite(hbMs) && nowMs - hbMs >= renewAfterMs) return true;
    if (Number.isFinite(expMs) && expMs - nowMs <= leaseMs / 2) return true;
  }
  return false;
}

export function maybeAutoReconcileLocal(view, cx) {
  if (checking() || view.role !== "sidebar" || view.autoReconciling) return;
  const now = Date.now();
  if (now - (view.lastAutoReconcileAt || 0) < 15000) return;

  const state = view.client.snapshot();
  if (!state.hubOnline) return;
  const idCtx = getIdentityContext(state);
  if (!idCtx) return;

  const localRuns = (state.runs || []).filter(
    (r) =>
      r &&
      r.identity_state !== "unresolved" &&
      r.machine === idCtx.ownMachine &&
      (r.status === "starting" || r.status === "running"),
  );
  if (localRuns.length === 0) return;

  const termSnap = terminals() || [];
  if (!Array.isArray(termSnap) || termSnap.length === 0) return;

  const hasStaleLocal = localRuns.some((r) => {
    if (!isAutoReconcileCandidate(r, now)) return false;
    const term = findTermForRun(r, termSnap, idCtx);
    return !term || term.state === "finished";
  });
  const needsLeaseRenew = !hasStaleLocal && needsLocalLeaseHeartbeat(state, localRuns, termSnap, idCtx, now);
  if (!hasStaleLocal && !needsLeaseRenew) return;

  view.lastAutoReconcileAt = now;
  view.autoReconciling = true;
  cx.spawn(async (asyncCx) => {
    const sleepFn = makeSleepFn(asyncCx);
    try {
      const freshIdCtx = await view.client
        .ensureIdentityContext({ maxAgeMs: 120000, ...(sleepFn ? { sleep: sleepFn } : {}) })
        .catch(() => null);
      if (!freshIdCtx) return;

      const freshSnap = view.client.snapshot();
      const freshRuns = (freshSnap.runs || []).filter(
        (r) =>
          r &&
          r.identity_state !== "unresolved" &&
          r.machine === freshIdCtx.ownMachine &&
          (r.status === "starting" || r.status === "running"),
      );
      if (freshRuns.length === 0) return;

      const hcRes = await runHc(["ls", "--json"], {
        timeoutMs: 15000,
        sleep: sleepFn,
      }).catch(() => null);
      if (!hcRes || hcRes.code !== 0) return;
      const parsed = parseJsonSafe(hcRes.stdout);
      if (!parsed || !Array.isArray(parsed.terminals)) return;

      const freshLocalTerms = parsed.terminals.filter((term) => {
        const addr = String(term?.address || "").trim();
        if (!addr) return false;
        const norm = normalizeTerminalAddress(addr, freshIdCtx);
        return norm.ok && norm.isLocal;
      });
      if (freshLocalTerms.length === 0) return;

      const checkNow = Date.now();
      const hasMissingYoungLocalRun = freshRuns.some((r) => {
        const runTerm = String(r?.terminal || "").trim();
        if (!runTerm) return false;
        const startedRaw = String(r?.started_at || "").trim();
        if (!startedRaw) return false;
        const startedMs = parseTsMs(startedRaw);
        if (!Number.isFinite(startedMs) || checkNow - startedMs >= AUTO_RECONCILE_GRACE_MS) {
          return false;
        }
        return !findTermForRun(r, freshLocalTerms, freshIdCtx);
      });
      if (hasMissingYoungLocalRun) return;

      const stillStaleLocal = freshRuns.some((r) => {
        if (!isAutoReconcileCandidate(r, checkNow)) return false;
        const term = findTermForRun(r, freshLocalTerms, freshIdCtx);
        return !term || term.state === "finished";
      });
      const stillNeedsRenew = !stillStaleLocal && needsLocalLeaseHeartbeat(
        freshSnap,
        freshRuns,
        freshLocalTerms,
        freshIdCtx,
        checkNow,
      );
      if (!stillStaleLocal && !stillNeedsRenew) return;

      const res = await view.client.reconcileSnapshot(
        freshLocalTerms,
        [],
        {
          completeMachines: [freshIdCtx.ownMachine],
          ...(sleepFn ? { sleep: sleepFn } : {}),
        },
      );
      if (res) view.bumpRefresh({ hubOnly: true });
    } finally {
      view.autoReconciling = false;
      asyncCx.notify();
    }
  });
}

function hasActionableLocalQueueWork(queuedLocal, stateMessages, allTerms, runs, queueCtx, idCtx, pendingMap, now) {
  if (pendingMap.size > 0) return true;
  if (queuedLocal.length === 0) return false;
  const busyTargets = new Set();
  for (const m of stateMessages || []) {
    if (m && m.status === MESSAGE_STATUS.DELIVERING) {
      const t = resolveLocalQueuedTarget(m, allTerms, runs, queueCtx, idCtx);
      if (t.isLocal && !t.unresolved && t.canonicalKey) busyTargets.add(t.canonicalKey);
    }
  }
  const seenTargets = new Set();
  for (const { msg: m, target } of queuedLocal) {
    const canonKey = target.canonicalKey;
    if (!canonKey || busyTargets.has(canonKey) || seenTargets.has(canonKey)) continue;
    seenTargets.add(canonKey);
    const term = target.term;
    if (!term || term.state === "finished") return true;
    const status = String(term.status || "").trim();
    if (status !== "idle" && status !== "done" && status !== "") continue;
    if (isRetryDeferred(m, now)) continue;
    return true;
  }
  return false;
}

export function maybeDrainLocalQueue(view, cx) {
  if (checking() || view.role !== "sidebar" || view.drainingLocalQueue) return;
  const now = Date.now();
  if (now - (view.lastLocalDrainAt || 0) < 4000) return;

  const state = view.client.snapshot();
  if (!state.hubOnline) return;
  const idCtx = getIdentityContext(state);
  if (!idCtx) return;

  const allTerms = terminals() || [];
  const queueCtx = buildLocalQueueContext(allTerms, state.runs, idCtx);
  const queuedLocal = (state.messages || [])
    .filter((m) => m && m.status === MESSAGE_STATUS.QUEUED && m.identity_state !== "unresolved")
    .map((m) => ({ msg: m, target: resolveLocalQueuedTarget(m, allTerms, state.runs, queueCtx, idCtx) }))
    .filter((entry) => entry.target.isLocal && !entry.target.unresolved)
    .sort((a, b) => {
      const ta = String(a.msg.created_at || "");
      const tb = String(b.msg.created_at || "");
      if (ta !== tb) return ta < tb ? -1 : 1;
      const ia = String(a.msg.id || "");
      const ib = String(b.msg.id || "");
      return ia < ib ? -1 : (ia > ib ? 1 : 0);
    });
  const pendingMap = getPendingAckMap(view.client);
  if (!hasActionableLocalQueueWork(queuedLocal, state.messages, allTerms, state.runs, queueCtx, idCtx, pendingMap, now)) {
    return;
  }

  view.lastLocalDrainAt = now;
  view.drainingLocalQueue = true;

  cx.spawn(async (asyncCx) => {
    const sleepFn = makeSleepFn(asyncCx);
    const sleepOpts = sleepFn ? { sleep: sleepFn } : {};
    let mutated = false;
    const handledTargets = new Set();
    const skippedMsgIds = new Set(pendingMap.keys());
    try {
      const freshIdCtx = await view.client
        .ensureIdentityContext({ maxAgeMs: 120000, ...sleepOpts })
        .catch(() => null);
      if (!freshIdCtx) return;

      if (await flushPendingLocalAcks(view.client, sleepOpts)) {
        mutated = true;
      }
      const freshTerms = terminals() || allTerms;
      const freshQueueCtx = buildLocalQueueContext(freshTerms, state.runs, freshIdCtx);
      for (const m of state.messages || []) {
        if (!m) continue;
        if (m.status === MESSAGE_STATUS.DELIVERING || pendingMap.has(m.id)) {
          const t = resolveLocalQueuedTarget(m, freshTerms, state.runs, freshQueueCtx, freshIdCtx);
          if (t.isLocal && !t.unresolved && t.canonicalKey) handledTargets.add(t.canonicalKey);
        }
      }
      const checkNow = Date.now();
      for (const { msg: m } of queuedLocal) {
        const target = resolveLocalQueuedTarget(m, freshTerms, state.runs, freshQueueCtx, freshIdCtx);
        const canonKey = target.canonicalKey;
        if (!target.isLocal || target.unresolved || !canonKey || skippedMsgIds.has(m.id) || handledTargets.has(canonKey)) {
          continue;
        }

        const term = target.term;
        if (!term || term.state === "finished") {
          try {
            await failQueuedMessage(view.client, m, [canonKey], "target terminal exited", {
              ...sleepOpts,
              leaseSec: 10,
            });
            mutated = true;
          } catch {
            // Best-effort status update (or already claimed by another consumer).
          }
          handledTargets.add(canonKey);
          continue;
        }

        const status = String(term.status || "").trim();
        if (status !== "idle" && status !== "done" && status !== "") {
          handledTargets.add(canonKey);
          continue;
        }

        if (isRetryDeferred(m, checkNow)) {
          handledTargets.add(canonKey);
          continue;
        }

        if (DEFAULT_MAX_ATTEMPTS > 0 && (Number(m.attempts) || 0) >= DEFAULT_MAX_ATTEMPTS) {
          try {
            await failQueuedMessage(
              view.client,
              m,
              [canonKey],
              String(m.last_error || "max delivery attempts reached"),
              { ...sleepOpts, leaseSec: 10 },
            );
            mutated = true;
          } catch {
            // Best-effort status update (or already claimed by another consumer).
          }
          handledTargets.add(canonKey);
          continue;
        }

        handledTargets.add(canonKey);
        try {
          await deliverQueuedMessage(view.client, m, target.localAddr, {
            ...sleepOpts,
            requireFifo: true,
            targetAliases: [canonKey],
            identityContext: freshIdCtx,
            canonicalKey: canonKey,
          });
          mutated = true;
        } catch {
          // Keep queued or pending-ack for next tick.
        }
      }
      if (mutated) view.bumpRefresh({ hubOnly: true });
    } finally {
      view.drainingLocalQueue = false;
      asyncCx.notify();
    }
  });
}

export function maybeProbeRecentLaunches(view, cx) {
  if (checking() || view.role !== "sidebar" || view.probingLaunches) return;
  if (typeof view?.client?.pruneAndGetLaunchWatches !== "function") return;
  const watches = view.client.pruneAndGetLaunchWatches();
  if (watches.length === 0) return;

  view.probingLaunches = true;
  cx.spawn(async (asyncCx) => {
    const sleepFn = makeSleepFn(asyncCx);
    try {
      const { crashed, live } = await probeWatchedTerminalsOnce(watches, sleepFn);
      const now = Date.now();
      const crashedEntries = [];
      for (const { watch, info, lastLines } of crashed) {
        view.client.removeLaunchWatch(watch.id);
        crashedEntries.push(
          buildLaunchFailureEntry(
            {
              uiAddress: watch.uiAddress,
              hcTarget: watch.hcTarget,
              canonical: watch.canonical,
              agent: watch.agent,
              team: watch.team,
              beadId: watch.beadId,
              project: watch.project,
              machine: watch.machine,
              runId: watch.runId,
            },
            info,
            lastLines,
            {
              immediate: false,
              now,
              retryArgs: watch.retryArgs,
              overlayKind: watch.overlayKind,
              team: watch.team,
            },
          ),
        );
      }
      for (const { watch } of live) {
        view.client.tickLaunchWatch(watch.id, now);
      }
      if (crashedEntries.length > 0) {
        view.client.recordLaunchFailures(crashedEntries);
        const ver = (Number(shared(SHARED_KEYS.DATA_VERSION)) || 0) + 1;
        setShared(SHARED_KEYS.DATA_VERSION, ver);
        view.bumpRefresh({ hubOnly: true });
      }
    } finally {
      view.probingLaunches = false;
      asyncCx.notify();
    }
  });
}

export function scheduleInspectPrompt(view, cx, item, force = false) {
  if (checking()) return;
  const addr = String(item?.address || "").trim();
  if (!addr) return;
  const key = `${addr}|${item?.term?.turn ?? item?.turn ?? 0}|${item?.prompt?.rawMsg || ""}`;
  if (!view.inbox) view.inbox = {};
  const ib = view.inbox;
  if (!ib.promptDetailsByAddr) ib.promptDetailsByAddr = {};
  if (!ib.promptSelectionsByAddr) ib.promptSelectionsByAddr = {};
  if (!ib.promptInspectPending) ib.promptInspectPending = new Set();
  if (!ib.promptInspectSeq) ib.promptInspectSeq = {};

  const liveAddrs = new Set();
  for (const term of terminals() || []) {
    if (term?.address && term.state !== "finished") {
      liveAddrs.add(String(term.address));
    }
  }
  for (const map of [ib.promptDetailsByAddr, ib.promptSelectionsByAddr, ib.promptInspectSeq]) {
    for (const k of Object.keys(map)) {
      if (k !== addr && !liveAddrs.has(k) && !ib.promptInspectPending.has(k)) {
        delete map[k];
      }
    }
  }

  const existing = ib.promptDetailsByAddr[addr];
  if (!force) {
    if (ib.promptInspectPending.has(addr)) return;
    if (existing && existing.key === key && !existing.loading) return;
  }
  const seq = (ib.promptInspectSeq[addr] || 0) + 1;
  ib.promptInspectSeq[addr] = seq;
  ib.promptInspectPending.add(addr);
  ib.promptDetailsByAddr[addr] = {
    key,
    loading: true,
    data: existing?.data || null,
    error: "",
  };
  const cwd = String(item?.cwd || item?.term?.cwd || "");
  const idCtx = getIdentityContext(view.client.snapshot());
  let machine = String(item?.canonicalMachine || item?.machine || "");
  if (idCtx && item?.canonicalMachine) {
    const route = routeForCanonicalMachine(item.canonicalMachine, idCtx);
    machine = route.ok ? (route.on || "") : "";
  } else if (machine === "local") {
    machine = "";
  }
  cx.spawn(async (asyncCx) => {
    try {
      const res = await view.client.inspectTerminalPrompt(addr, cwd, machine);
      if (ib.promptInspectSeq?.[addr] !== seq) return;
      ib.promptDetailsByAddr[addr] = {
        key,
        loading: false,
        data: res?.ok ? (res.data || null) : (existing?.data || null),
        error: res?.ok ? "" : (res?.error || "Failed to inspect prompt"),
      };
    } catch (e) {
      if (ib.promptInspectSeq?.[addr] !== seq) return;
      ib.promptDetailsByAddr[addr] = {
        key,
        loading: false,
        data: existing?.data || null,
        error: String(e?.message || e),
      };
    } finally {
      if (ib.promptInspectSeq?.[addr] === seq) {
        ib.promptInspectPending.delete(addr);
        asyncCx.notify();
      }
    }
  });
}
