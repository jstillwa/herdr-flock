// Launch crash probing, multi-terminal watch helpers, and Retry logic.

import { checking, terminals, closeOverlay, notify, props, run, shared, setShared, openOverlay } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { bumpDataVersion } from "../../client_optimistic.js";
import { runHc, makeSleepOpts } from "../../client_transport.js";
import {
  focusAgentInRoom,
  getIdentityContext,
  isCanonicalTerminal,
  routeForCanonicalTerminal,
} from "../helpers.js";

async function getHcTerminalJson(hcTarget, sleepFn = null) {
  if (!hcTarget) return null;
  try {
    const res = await runHc(["get", hcTarget, "--json"], {
      timeoutMs: 5000,
      label: `hc get ${hcTarget}`,
      ...(typeof sleepFn === "function" ? { sleep: sleepFn } : {}),
    });
    if (res && typeof res === "object" && res.code !== undefined && res.code !== 0) {
      return null;
    }
    const raw = typeof res === "string" ? res : String(res?.stdout ?? "");
    const trimmed = raw.trim();
    if (!trimmed) return null;
    const parsed = JSON.parse(trimmed);
    return parsed && typeof parsed === "object" ? parsed : null;
  } catch {
    return null;
  }
}

async function readHcTerminalLastLines(hcTarget, maxLines = 5, sleepFn = null) {
  if (!hcTarget) return [];
  try {
    const readRes = await runHc(["read", hcTarget], {
      timeoutMs: 5000,
      label: `hc read ${hcTarget}`,
      ...(typeof sleepFn === "function" ? { sleep: sleepFn } : {}),
    });
    const readRaw =
      typeof readRes === "string"
        ? readRes
        : (readRes?.code === undefined || readRes.code === 0 ? String(readRes?.stdout ?? "") : "");
    const lines = readRaw
      .split(/\r?\n/)
      .map((l) => l.trim())
      .filter(Boolean);
    return lines.slice(-maxLines);
  } catch {
    return [];
  }
}

export function buildLaunchFailureEntry(target, info, lastLines = [], context = {}) {
  const exitCode = info?.exit_code !== null && info?.exit_code !== undefined ? info.exit_code : null;
  const reason = String(info?.reason || "").trim();
  const codeStr = exitCode !== null ? `exit ${exitCode}` : (reason || "exited");
  const cleanLines = Array.isArray(lastLines) ? lastLines.filter(Boolean) : [];
  let detail = cleanLines.slice(-3).join(" | ");
  if (detail.length > 240) detail = `${detail.slice(0, 237)}...`;
  const label = String(target?.agent || context?.agent || "Agent").trim() || "Agent";
  const verb = context?.immediate ? "exited immediately" : "exited";
  const summary = detail
    ? `${label} ${verb} (${codeStr}): ${detail}`
    : `${label} ${verb} (${codeStr}). Check model and CLI flags.`;
  const now = Number(context?.now) > 0 ? Number(context.now) : Date.now();
  const keyPart = String(target?.canonical || target?.hcTarget || target?.uiAddress || label);
  return {
    id: `launch:${now}:${keyPart}`,
    terminal: String(target?.uiAddress || target?.hcTarget || target?.rawTerminal || ""),
    hcTarget: String(target?.hcTarget || ""),
    canonicalTerminal: String(target?.canonical || ""),
    agent: String(target?.agent || context?.agent || ""),
    team: String(target?.team || context?.team || ""),
    beadId: String(target?.beadId || context?.beadId || ""),
    project: String(target?.project || context?.project || ""),
    machine: String(target?.machine || context?.machine || ""),
    runId: String(target?.runId || ""),
    exitCode,
    reason,
    lastLines: cleanLines,
    summary,
    retryArgs: Array.isArray(context?.retryArgs) ? [...context.retryArgs] : null,
    overlayKind: String(context?.overlayKind || ""),
    createdAt: now,
  };
}

export function extractLaunchedEntries(res, fallbackTerminal = "") {
  const data = res?.data;
  if (!data || typeof data !== "object") return [];
  const entries = [];
  const seen = new Set();
  const addEntry = (rawTerminal, meta = {}) => {
    const clean = String(rawTerminal || "").trim();
    if (!clean || seen.has(clean)) return;
    seen.add(clean);
    entries.push({
      rawTerminal: clean,
      agent: String(meta.agent || ""),
      runId: String(meta.runId || ""),
      beadId: String(meta.beadId || ""),
      project: String(meta.project || data.project || ""),
      machine: String(meta.machine || ""),
      team: String(data.team || ""),
    });
  };

  if (Array.isArray(data.runs) && data.runs.length > 0) {
    for (const item of data.runs) {
      const runObj = item?.run && typeof item.run === "object" ? item.run : item;
      const term = item?.terminal_addr || item?.terminal || item?.run?.terminal || "";
      addEntry(term, {
        agent: runObj?.agent || item?.agent || "",
        runId: runObj?.id || item?.id || "",
        beadId: runObj?.bead_id || item?.bead_id || "",
        project: runObj?.project || item?.project || data.project || "",
        machine: runObj?.machine || item?.machine || "",
      });
    }
    return entries;
  }

  if (Array.isArray(data.runs) && data.runs.length === 0 && Array.isArray(data.reused) && data.reused.length > 0) {
    return [];
  }

  const single =
    fallbackTerminal ||
    data.terminal_addr ||
    data.lead_terminal ||
    data.terminal ||
    data.run?.terminal ||
    "";
  if (single) {
    const runObj = data.run && typeof data.run === "object" ? data.run : {};
    addEntry(single, {
      agent: runObj.agent || data.agent || "",
      runId: runObj.id || "",
      beadId: runObj.bead_id || data.bead_id || "",
      project: runObj.project || data.project || "",
      machine: runObj.machine || "",
    });
  }
  return entries;
}

export function resolveLaunchTargets(entries, idCtx, allTerms = []) {
  const out = [];
  for (const entry of entries || []) {
    const raw = String(entry?.rawTerminal || "").trim();
    if (!raw) continue;
    if (isCanonicalTerminal(raw)) {
      const route = idCtx ? routeForCanonicalTerminal(raw, idCtx, allTerms) : null;
      if (route?.ok) {
        out.push({
          ...entry,
          hcTarget: route.hcTarget,
          uiAddress: route.uiAddress,
          canonical: raw,
        });
      } else {
        out.push({
          ...entry,
          hcTarget: "",
          uiAddress: "",
          canonical: raw,
        });
      }
    } else {
      out.push({
        ...entry,
        hcTarget: raw,
        uiAddress: raw,
        canonical: "",
      });
    }
  }
  return out;
}

const DEFAULT_PROBE_BACKOFF_MS = [100, 200, 350];

function isTerminalReadyOrLive(info) {
  if (!info || typeof info !== "object") return false;
  if (info.state === "finished") return false;
  const status = String(info.status || "").trim();
  return Boolean(status);
}

function resolveProbeSchedule({ probeDelayMs, backoffMs } = {}) {
  if (Array.isArray(backoffMs)) {
    return backoffMs.map((n) => Number(n)).filter((n) => Number.isFinite(n) && n >= 0);
  }
  if (probeDelayMs !== undefined && probeDelayMs !== null) {
    const ms = Number(probeDelayMs);
    return Number.isFinite(ms) && ms > 0 ? [ms] : [];
  }
  return DEFAULT_PROBE_BACKOFF_MS;
}

export async function probeLaunchedTerminals(
  targets,
  sleepFn,
  { probeDelayMs = undefined, backoffMs = undefined, maxLines = 5, onStep = null } = {},
) {
  const validTargets = (Array.isArray(targets) ? targets : []).filter((t) => Boolean(t?.hcTarget));
  if (checking() || validTargets.length === 0) {
    return { crashed: [], live: [] };
  }

  const probeBatch = (batch) =>
    Promise.all(
      batch.map(async (target) => ({
        target,
        info: await getHcTerminalJson(target.hcTarget, sleepFn),
      })),
    );

  const pass1 = validTargets.length === 1
    ? [{ target: validTargets[0], info: await getHcTerminalJson(validTargets[0].hcTarget, sleepFn) }]
    : await probeBatch(validTargets);

  const finished = [];
  const live = [];
  let pending = [];
  for (const item of pass1) {
    if (!item.info) continue;
    if (item.info.state === "finished") {
      finished.push(item);
    } else if (isTerminalReadyOrLive(item.info)) {
      live.push(item);
    } else {
      pending.push(item);
    }
  }

  const schedule = resolveProbeSchedule({ probeDelayMs, backoffMs });
  if (pending.length > 0 && sleepFn && schedule.length > 0) {
    for (let i = 0; i < schedule.length && pending.length > 0; i++) {
      const delayMs = schedule[i];
      if (typeof onStep === "function") {
        onStep({
          attempt: i + 1,
          totalAttempts: schedule.length,
          delayMs,
          liveCount: live.length,
          finishedCount: finished.length,
          pendingCount: pending.length,
        });
      }
      if (delayMs > 0) {
        await sleepFn(delayMs);
      }
      const nextTargets = pending.map((p) => p.target);
      const nextPass = nextTargets.length === 1
        ? [{ target: nextTargets[0], info: await getHcTerminalJson(nextTargets[0].hcTarget, sleepFn) }]
        : await Promise.all(
            nextTargets.map(async (target) => ({
              target,
              info: await getHcTerminalJson(target.hcTarget, sleepFn),
            })),
          );
      const stillPending = [];
      for (const item of nextPass) {
        if (!item.info) continue;
        if (item.info.state === "finished") {
          finished.push(item);
        } else if (isTerminalReadyOrLive(item.info)) {
          live.push(item);
        } else {
          stillPending.push(item);
        }
      }
      pending = stillPending;
    }
  }
  for (const item of pending) {
    live.push(item);
  }

  const crashed = finished.length === 0
    ? []
    : await Promise.all(
        finished.map(async ({ target, info }) => {
          const lastLines = await readHcTerminalLastLines(target.hcTarget, maxLines, sleepFn);
          return { target, info, lastLines };
        }),
      );

  return { crashed, live };
}

export async function probeWatchedTerminalsOnce(watches, sleepFn, { maxLines = 5 } = {}) {
  const list = (Array.isArray(watches) ? watches : []).filter((w) => Boolean(w?.hcTarget));
  if (checking() || list.length === 0) return { crashed: [], live: [] };
  const results = await Promise.all(
    list.map(async (watch) => ({
      watch,
      info: await getHcTerminalJson(watch.hcTarget, sleepFn),
    })),
  );
  const finished = [];
  const live = [];
  for (const item of results) {
    if (item.info && item.info.state === "finished") finished.push(item);
    else live.push(item);
  }
  const crashed = finished.length === 0
    ? []
    : await Promise.all(
        finished.map(async ({ watch, info }) => {
          const lastLines = await readHcTerminalLastLines(watch.hcTarget, maxLines, sleepFn);
          return { watch, info, lastLines };
        }),
      );
  return { crashed, live };
}

export async function checkImmediateLaunchCrash(termAddr, sleepFn, { probeDelayMs = undefined, backoffMs = undefined } = {}) {
  if (checking() || !termAddr) return "";
  const { crashed } = await probeLaunchedTerminals(
    [{ rawTerminal: termAddr, hcTarget: termAddr, uiAddress: termAddr, agent: "" }],
    sleepFn,
    { probeDelayMs, backoffMs },
  );
  if (crashed.length === 0) return "";
  const entry = buildLaunchFailureEntry(crashed[0].target, crashed[0].info, crashed[0].lastLines, {
    immediate: true,
  });
  return entry.summary;
}

function defaultExtractTerminal(res) {
  return (
    res?.data?.terminal_addr ||
    res?.data?.lead_terminal ||
    res?.data?.terminal ||
    res?.data?.run?.terminal ||
    res?.data?.runs?.[0]?.terminal ||
    res?.data?.runs?.[0]?.run?.terminal ||
    ""
  );
}

function buildOverlayFailurePayload(failureEntries) {
  const summaries = failureEntries.map((f) => f.summary).filter(Boolean);
  const combinedSummary = summaries.join("\n");
  const allLines = [];
  for (const f of failureEntries) {
    const prefix = failureEntries.length > 1 && f.agent ? `[${f.agent}] ` : "";
    if (Array.isArray(f.lastLines) && f.lastLines.length > 0) {
      for (const line of f.lastLines) allLines.push(`${prefix}${line}`);
    } else if (f.summary) {
      allLines.push(f.summary);
    }
  }
  return {
    id: failureEntries[0].id,
    title: failureEntries.length > 1
      ? `Launch failed (${failureEntries.length} terminals exited)`
      : `Launch failed${failureEntries[0].agent ? `: ${failureEntries[0].agent}` : ""}`,
    entries: failureEntries,
    lastLines: allLines.slice(-8),
    summary: combinedSummary,
    retryArgs: failureEntries[0].retryArgs,
  };
}

function reportLaunchError(ov, opts, errMsg, errObj = null) {
  if (ov) ov.error = errMsg;
  if (!opts?.notifyOnError) return;
  const note = typeof opts.notifyOnError === "function"
    ? opts.notifyOnError(errMsg, errObj)
    : {
        title: typeof opts.notifyOnError === "string" ? opts.notifyOnError : "Launch failed",
        body: errMsg,
        level: "error",
      };
  if (note) notify(note);
}

function finishLaunchFocus(opts, focusAddr, launchedEntries, fallbackToRoom, asyncCx) {
  const isDetachedBg = Boolean(opts?.detachOnBgHost);
  const currentView = shared(SHARED_KEYS.VIEW) || "room";
  const navigatedAway = Boolean(isDetachedBg && opts?.originView && currentView !== opts.originView);
  const composerBusy = Boolean(isDetachedBg && shared(SHARED_KEYS.COMPOSER_FOCUSED));
  if (navigatedAway || composerBusy) {
    const label = launchedEntries?.[0]?.agent || focusAddr || "Agent";
    notify({
      level: "info",
      title: "Launch ready",
      body: `${label} is running${focusAddr ? ` (${focusAddr})` : ""}.`,
    });
    return;
  }
  if (focusAddr) {
    focusAgentInRoom(focusAddr, asyncCx);
  } else if (fallbackToRoom) {
    setShared(SHARED_KEYS.VIEW, "room");
    run("layout.select", { stack: "team-stage", child: "room-stage" });
  }
}

// Surfaces CLI `--space` placement drops (space_warning, unverified attachment, per-run
// warnings) as a warning toast so a dropped placement is never silent.
function notifySpacePlacementWarnings(data) {
  if (!data || typeof data !== "object") return;
  const msgs = [];
  const add = (raw) => {
    const text = String(raw ?? "").replace(/[\x00-\x1f\x7f]+/g, " ").trim().slice(0, 240);
    if (text && !msgs.includes(text)) msgs.push(text);
  };
  add(data.space_warning);
  if (data.space_attachment_verified === false && !data.space_warning) {
    add("Herdr did not confirm attachment to the requested space; the agent may have opened in a new space");
  }
  for (const r of Array.isArray(data.runs) ? data.runs : []) add(r?.space_warning);
  if (msgs.length > 0) notify({ level: "warning", title: "Space placement", body: msgs.slice(0, 3).join("\n") });
}

async function executeLaunchTask(view, asyncCx, ov, argsOrFn, opts) {
  const {
    fallbackError = "Launch failed",
    focusRoom = true,
    fallbackToRoom = true,
    overlayId = null,
    onSuccess = null,
    extractTerminal = defaultExtractTerminal,
  } = opts;
  let closed = false;
  const sleepOpts = makeSleepOpts(asyncCx);
  const sleepFn = typeof asyncCx?.sleep === "function" ? sleepOpts.sleep : null;
  try {
    const built = typeof argsOrFn === "function" ? await argsOrFn(asyncCx, sleepOpts) : argsOrFn;
    const args = Array.isArray(built) ? built : built?.args;
    const meta = Array.isArray(built) ? undefined : built?.meta;
    const cliOpts = opts.timeoutMs ? { timeoutMs: opts.timeoutMs, ...sleepOpts } : sleepOpts;
    const res = await view.client.runTeamCli(args, cliOpts);
    if (!res.ok) {
      reportLaunchError(ov, opts, res.error || fallbackError, res);
      return;
    }
    notifySpacePlacementWarnings(res.data);

    const rawFocusAddr = extractTerminal(res);
    const launchedEntries = typeof opts.extractTerminals === "function"
      ? opts.extractTerminals(res)
      : extractLaunchedEntries(res, rawFocusAddr);
    const needsIdCtx =
      isCanonicalTerminal(rawFocusAddr) ||
      launchedEntries.some((e) => isCanonicalTerminal(e.rawTerminal));
    let idCtx = getIdentityContext(view?.client?.snapshot?.() || view?.client?.state);
    if (needsIdCtx && !idCtx && typeof view?.client?.ensureIdentityContext === "function") {
      idCtx = await view.client.ensureIdentityContext({ maxAgeMs: 15000, ...sleepOpts }).catch(() => null);
    }
    const allTerms = terminals() || [];
    let focusAddr = rawFocusAddr;
    if (isCanonicalTerminal(rawFocusAddr)) {
      const route = idCtx ? routeForCanonicalTerminal(rawFocusAddr, idCtx, allTerms) : null;
      focusAddr = route?.ok ? route.uiAddress : "";
    }

    const probeTargets = resolveLaunchTargets(launchedEntries, idCtx, allTerms);
    const totalTerms = probeTargets.filter((t) => Boolean(t?.hcTarget)).length;
    if (totalTerms > 0) {
      ov.launchStep = {
        index: 2,
        total: 3,
        label: totalTerms > 1 ? `Verifying ${totalTerms} terminals...` : "Verifying terminal...",
      };
      bumpDataVersion();
      asyncCx.notify();
    }
    const { crashed, live } = await probeLaunchedTerminals(probeTargets, sleepFn, {
      ...(opts.crashProbeDelayMs !== undefined ? { probeDelayMs: opts.crashProbeDelayMs } : {}),
      ...(Array.isArray(opts.backoffMs) ? { backoffMs: opts.backoffMs } : {}),
      onStep: ({ liveCount }) => {
        ov.launchStep = {
          index: 2,
          total: 3,
          label: totalTerms > 1
            ? `Verifying terminals (${liveCount}/${totalTerms} ready)...`
            : "Verifying terminal...",
        };
        bumpDataVersion();
        asyncCx.notify();
      },
    });

    const liveTargets = live.map((item) => item.target).filter((t) => Boolean(t?.hcTarget));
    if (liveTargets.length > 0 && typeof view?.client?.registerLaunchWatches === "function") {
      view.client.registerLaunchWatches(liveTargets, {
        retryArgs: Array.isArray(args) ? args : null,
        overlayKind: ov?.kind || "",
        team: res?.data?.team || "",
      });
    }

    if (crashed.length > 0) {
      const now = Date.now();
      const failureEntries = crashed.map((c) =>
        buildLaunchFailureEntry(c.target, c.info, c.lastLines, {
          immediate: true,
          now,
          retryArgs: Array.isArray(args) ? args : null,
          overlayKind: ov?.kind || "",
          team: res?.data?.team || "",
        }),
      );
      view.client?.recordLaunchFailures?.(failureEntries);
      ov._activeFailureIds = failureEntries.map((f) => f.id);
      ov.launchFailure = buildOverlayFailurePayload(failureEntries);
      reportLaunchError(ov, opts, ov.launchFailure.summary, ov.launchFailure);
      view.bumpRefresh();
      return;
    }

    if (Array.isArray(ov._activeFailureIds) && ov._activeFailureIds.length > 0) {
      view.client?.clearLaunchFailuresByIds?.(ov._activeFailureIds);
      ov._activeFailureIds = [];
    }
    if (opts.failureId) {
      view.client?.dismissLaunchFailure?.(opts.failureId);
    }

    if (typeof onSuccess === "function") {
      await onSuccess(res, asyncCx, sleepOpts, meta);
    }
    ov.launchStep = {
      index: 3,
      total: 3,
      label: focusRoom ? "Focusing Room..." : "Finishing...",
    };
    asyncCx.notify();
    view.bumpRefresh();
    if (focusRoom) {
      finishLaunchFocus(opts, focusAddr, launchedEntries, fallbackToRoom, asyncCx);
    }
    if (overlayId) {
      closed = true;
      closeOverlay(overlayId);
    }
  } catch (e) {
    reportLaunchError(ov, opts, String(e?.detail || e?.message || e), e);
  } finally {
    ov.busy = false;
    ov.launchStep = null;
    bumpDataVersion();
    if (!closed) asyncCx.notify();
  }
}

export function runLaunchAndFocus(view, evCx, ov, argsOrFn, opts = {}) {
  if (checking() || ov.busy) return;
  const canBg = Boolean(
    opts.detachOnBgHost &&
    view?.client?._hasBgLoop &&
    typeof view?.client?.enqueueBgTask === "function",
  );
  if (!canBg && (!evCx || typeof evCx.spawn !== "function")) return;

  const resolvedOpts = {
    ...opts,
    originView: opts.originView || shared(SHARED_KEYS.VIEW) || "room",
    overlayId: opts.overlayId !== undefined ? opts.overlayId : props()?.overlay,
  };
  ov.busy = true;
  ov.error = "";
  ov.launchFailure = null;
  ov.launchStep = {
    index: 1,
    total: 3,
    label: resolvedOpts.spawnStepLabel || "Spawning agent...",
  };
  ov.retryLaunch = (retryCx) => runLaunchAndFocus(view, retryCx, ov, argsOrFn, opts);
  evCx?.notify?.();

  const runTask = (asyncCx) => executeLaunchTask(view, asyncCx, ov, argsOrFn, resolvedOpts);
  if (canBg) {
    view.client.enqueueBgTask(runTask);
    return;
  }
  evCx.spawn(runTask);
}

export function retryLaunchFailure(view, evCx, failure, opts = {}) {
  if (checking() || !failure || !view?.client) return;
  const ov = opts.ov || null;
  if (ov?.busy) return;
  if (Array.isArray(failure.retryArgs) && failure.retryArgs.length > 0) {
    const targetOv = ov || {
      kind: failure.overlayKind || "",
      busy: false,
      error: "",
      launchFailure: null,
      _activeFailureIds: [failure.id],
    };
    if (ov) {
      ov._activeFailureIds = [failure.id];
    }
    const setBusy = typeof opts.onBusyChange === "function" ? opts.onBusyChange : null;
    if (setBusy) setBusy(true);
    targetOv.busy = true;
    targetOv.error = "";
    evCx.notify();
    let closed = false;
    evCx.spawn(async (asyncCx) => {
      const sleepOpts = makeSleepOpts(asyncCx);
      const sleepFn = typeof asyncCx?.sleep === "function" ? sleepOpts.sleep : null;
      try {
        const res = await view.client.runTeamCli(failure.retryArgs, sleepOpts);
        if (!res.ok) {
          const errMsg = res.error || "Retry launch failed";
          targetOv.error = errMsg;
          view.client.recordLaunchFailures([
            {
              ...failure,
              lastLines: [errMsg],
              summary: errMsg,
              createdAt: Date.now(),
            },
          ]);
          view.bumpRefresh();
          return;
        }

        const rawFocusAddr = defaultExtractTerminal(res);
        const launchedEntries = extractLaunchedEntries(res, rawFocusAddr);
        const needsIdCtx =
          isCanonicalTerminal(rawFocusAddr) ||
          launchedEntries.some((e) => isCanonicalTerminal(e.rawTerminal));
        let idCtx = getIdentityContext(view?.client?.snapshot?.() || view?.client?.state);
        if (needsIdCtx && !idCtx && typeof view?.client?.ensureIdentityContext === "function") {
          idCtx = await view.client.ensureIdentityContext({ maxAgeMs: 15000, ...sleepOpts }).catch(() => null);
        }
        const allTerms = terminals() || [];
        let focusAddr = rawFocusAddr;
        if (isCanonicalTerminal(rawFocusAddr)) {
          const route = idCtx ? routeForCanonicalTerminal(rawFocusAddr, idCtx, allTerms) : null;
          focusAddr = route?.ok ? route.uiAddress : "";
        }

        const probeTargets = resolveLaunchTargets(launchedEntries, idCtx, allTerms);
        const { crashed, live } = await probeLaunchedTerminals(probeTargets, sleepFn, {
          ...(opts.crashProbeDelayMs !== undefined ? { probeDelayMs: opts.crashProbeDelayMs } : {}),
          ...(Array.isArray(opts.backoffMs) ? { backoffMs: opts.backoffMs } : {}),
        });

        const liveTargets = live.map((item) => item.target).filter((t) => Boolean(t?.hcTarget));
        if (liveTargets.length > 0 && typeof view.client.registerLaunchWatches === "function") {
          view.client.registerLaunchWatches(liveTargets, {
            retryArgs: failure.retryArgs,
            overlayKind: failure.overlayKind || "",
            team: res?.data?.team || failure.team || "",
          });
        }

        if (crashed.length > 0) {
          const now = Date.now();
          const failureEntries = crashed.map((c) =>
            buildLaunchFailureEntry(c.target, c.info, c.lastLines, {
              immediate: true,
              now,
              retryArgs: failure.retryArgs,
              overlayKind: failure.overlayKind || "",
              team: res?.data?.team || failure.team || "",
            }),
          );
          view.client.dismissLaunchFailure(failure.id);
          view.client.recordLaunchFailures(failureEntries);
          if (ov) {
            ov._activeFailureIds = failureEntries.map((f) => f.id);
            ov.launchFailure = buildOverlayFailurePayload(failureEntries);
            ov.error = ov.launchFailure.summary;
          }
          view.bumpRefresh();
          return;
        }

        view.client.dismissLaunchFailure(failure.id);
        if (ov) {
          ov.launchFailure = null;
          ov._activeFailureIds = [];
        }
        if (typeof opts.onSuccess === "function") {
          await opts.onSuccess(res, asyncCx, sleepOpts);
        }
        view.bumpRefresh();
        if (opts.focusRoom && focusAddr) {
          focusAgentInRoom(focusAddr, asyncCx);
        }
        if (opts.overlayId) {
          closed = true;
          closeOverlay(opts.overlayId);
        }
      } catch (e) {
        const errMsg = String(e?.detail || e?.message || e);
        targetOv.error = errMsg;
      } finally {
        targetOv.busy = false; if (setBusy) setBusy(false); bumpDataVersion();
        if (!closed) asyncCx.notify();
      }
    });
    return;
  }

  if (failure.team) {
    openOverlay({
      mod: "team",
      kind: "dialog",
      width: 660,
      height: 740,
      props: {
        role: "overlay",
        overlayKind: "load-team",
        teamSlug: failure.team,
        beadId: failure.beadId || undefined,
        machine: failure.machine || undefined,
      },
    });
    return;
  }
  openOverlay({
    mod: "team",
    kind: "dialog",
    width: 580,
    height: 740,
    props: {
      role: "overlay",
      overlayKind: "spawn-agent",
      agentSlug: failure.agent || undefined,
      beadId: failure.beadId || undefined,
      machine: failure.machine || undefined,
    },
  });
}
