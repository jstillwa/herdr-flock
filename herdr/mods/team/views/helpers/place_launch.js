// Native Herdr Space quick-launch: knownAgents discovery cache, `tab.new` launcher with
// single-flight post-launch polling, space resume, managed launch prefill, and CLI --space probe.

import * as herdr from "herdr";
import { checking, focused, machines, notify, openOverlay, panes, run, setShared, shared, spaces, terminals } from "herdr";
import { SENTINELS, SHARED_KEYS } from "../../constants.js";
import { bumpDataVersion } from "../../client_optimistic.js";
import { makeSleepFn, runTeamCli, withTimeout } from "../../client_transport.js";
import { recordDiagEvent } from "../../diag_log.js";
import { cardMatchesSidebarFilters } from "../sidebar/filter_helpers.js";
import { buildTerminalCard } from "./cards.js";
import { focusAgentInRoom, focusShellInRoom } from "./focus.js";
import { getIdentityContext } from "./queue.js";
import {
  buildSpaceEntryIndex,
  cleanStr,
  createSpaceBinding,
  displayLabel,
  machineKey,
  resolveSpaceReadiness,
  resolveTermSpaceEntry,
  spaceMachineName,
} from "./space_index.js";
import { isShellProgram, isTerminalLive, matchesLocalNormalizedAddr } from "./terminal_kind.js";

const KNOWN_AGENTS_TTL_MS = 60000;
const KNOWN_AGENTS_NEGATIVE_TTL_MS = 15000;
const KNOWN_AGENTS_TIMEOUT_MS = 5000;
const KNOWN_AGENTS_STALE_LOCK_MS = 10000;
const LAUNCH_POLL_INTERVAL_MS = 200;
const LAUNCH_POLL_ATTEMPTS_LOCAL = 10;
const LAUNCH_POLL_ATTEMPTS_REMOTE = 20;
const LAUNCH_LOCK_GRACE_MS = 1500;
const CLI_PROBE_TIMEOUT_MS = 4000;
const CLI_PROBE_STALE_PENDING_MS = 2 * CLI_PROBE_TIMEOUT_MS;
const CLI_PROBE_RETRY_MS = 60000;
const SHORT_LABEL_MAX = 40;
const UNSAFE_MAP_KEYS = new Set(["__proto__", "constructor", "prototype"]);

export const MANAGED_OVERLAY_SPECS = Object.freeze({
  "spawn-agent": { width: 580, height: 740 },
  "load-team": { width: 660, height: 740 },
  "create-temp": { width: 680, height: 820 },
});

const knownAgentsByClient = new WeakMap();
const launchLocksByOwner = new WeakMap();
const cliProbeByClient = new WeakMap();
let launchSeq = 0;

function hasKnownAgentsApi() {
  return typeof herdr.knownAgents === "function";
}

// Machine and harness names shown in toasts, menus, and diag details.
export function shortLabel(raw, fallback) {
  return displayLabel(raw, fallback, SHORT_LABEL_MAX);
}

// Detaches async work onto the client's long-lived background loop when one is running so
// closing a transient overlay (space-menu, omnibar) never cancels it; else spawns on `cx`.
function spawnDetached(client, cx, task) {
  if (client?._hasBgLoop && typeof client.enqueueBgTask === "function") {
    client.enqueueBgTask(async (asyncCx) => {
      await task(asyncCx);
      bumpDataVersion();
    });
    return true;
  }
  if (!cx || typeof cx.spawn !== "function") return false;
  cx.spawn(task);
  return true;
}

function normalizeKnownAgents(raw) {
  const out = [];
  for (const it of Array.isArray(raw) ? raw : []) {
    if (!it || typeof it !== "object") continue;
    const key = cleanStr(it.key);
    if (!key) continue;
    out.push({
      key,
      name: cleanStr(it.name) || key,
      shell: Boolean(it.shell),
      agent: it.agent !== false,
      installed: it.installed !== false,
      run: Array.isArray(it.run) ? it.run.map((x) => String(x ?? "")).filter(Boolean) : [],
    });
  }
  return out;
}

function getMachineCache(client, key) {
  if (!client || typeof client !== "object") return null;
  let byMachine = knownAgentsByClient.get(client);
  if (!byMachine) {
    byMachine = new Map();
    knownAgentsByClient.set(client, byMachine);
  }
  let entry = byMachine.get(key);
  if (!entry) {
    entry = { status: "idle", items: [], fetchedAt: 0, failedAt: 0, loading: false, loadingStartedAt: 0, gen: 0 };
    byMachine.set(key, entry);
  }
  return entry;
}

// Queries only the requested machine; 60s success TTL, 15s negative cache, 5s timeout,
// 10s stale in-flight eviction, and a generation guard against slow stale replies.
export function fetchKnownAgentsCached(client, machine, cx) {
  if (checking() || !hasKnownAgentsApi()) return;
  const key = machineKey(machine);
  const entry = getMachineCache(client, key);
  if (!entry) return;
  const now = Date.now();
  if (entry.loading && now - entry.loadingStartedAt < KNOWN_AGENTS_STALE_LOCK_MS) return;
  if (!entry.loading) {
    if (entry.status === "ready" && now - entry.fetchedAt < KNOWN_AGENTS_TTL_MS) return;
    if (entry.status === "error" && now - entry.failedAt < KNOWN_AGENTS_NEGATIVE_TTL_MS) return;
  }
  const gen = entry.gen + 1;
  const task = async (asyncCx) => {
    let items = null;
    try {
      const reply = Promise.resolve(herdr.knownAgents({ on: key === "local" ? null : key }));
      items = normalizeKnownAgents(await withTimeout(reply, KNOWN_AGENTS_TIMEOUT_MS, "knownAgents", makeSleepFn(asyncCx)));
    } catch {
      items = null;
    }
    if (entry.gen !== gen) return;
    entry.loading = false;
    if (items) {
      entry.status = "ready";
      entry.items = items;
      entry.fetchedAt = Date.now();
    } else {
      entry.status = "error";
      entry.items = [];
      entry.failedAt = Date.now();
    }
    asyncCx?.notify?.();
  };
  entry.gen = gen;
  entry.loading = true;
  entry.loadingStartedAt = now;
  if (!spawnDetached(client, cx, task)) entry.loading = false;
}

export function getKnownAgentsState(client, machine) {
  if (!hasKnownAgentsApi()) return { status: "unavailable", items: [] };
  const byMachine = client && typeof client === "object" ? knownAgentsByClient.get(client) : null;
  const entry = byMachine ? byMachine.get(machineKey(machine)) : null;
  if (!entry) return { status: "idle", items: [] };
  if (entry.status === "ready") return { status: "ready", items: entry.items };
  if (entry.loading) return { status: "loading", items: [] };
  return { status: entry.status, items: [] };
}

export function listInstalledAgents(items) {
  return (Array.isArray(items) ? items : []).filter(
    (it) => it && it.installed && it.agent && !it.shell && Array.isArray(it.run) && it.run.length > 0,
  );
}

// Fresh argv from the live knownAgents cache; null when the harness is not cached or installed.
export function resolveKnownAgentHarness(client, machine, harnessKey) {
  const key = cleanStr(harnessKey);
  if (!key) return null;
  const st = getKnownAgentsState(client, machine);
  if (st.status !== "ready") return null;
  const hit = listInstalledAgents(st.items).find((it) => it.key === key);
  return hit ? { key: hit.key, name: hit.name, argv: hit.run.slice() } : null;
}

export function getLastHarness(machine) {
  const key = machineKey(machine);
  const map = shared(SHARED_KEYS.LAST_HARNESS_BY_MACHINE);
  if (!map || typeof map !== "object" || UNSAFE_MAP_KEYS.has(key)) return null;
  if (!Object.prototype.hasOwnProperty.call(map, key)) return null;
  const rec = map[key];
  if (!rec || typeof rec.key !== "string" || !rec.key) return null;
  return { key: rec.key, name: shortLabel(rec.name, rec.key) };
}

// Stores only { key, name } per machine; executable argv is always re-resolved at launch.
export function rememberLastHarness(machine, harness) {
  if (checking()) return null;
  const key = machineKey(machine);
  const hKey = cleanStr(harness?.key);
  if (!hKey || UNSAFE_MAP_KEYS.has(key)) return null;
  const prev = shared(SHARED_KEYS.LAST_HARNESS_BY_MACHINE);
  const next = {};
  if (prev && typeof prev === "object") {
    for (const k of Object.keys(prev)) {
      const v = prev[k];
      if (UNSAFE_MAP_KEYS.has(k) || !v || typeof v.key !== "string") continue;
      next[k] = { key: v.key, name: shortLabel(v.name, v.key) };
    }
  }
  const rec = { key: hKey, name: shortLabel(harness?.name, hKey) };
  next[key] = rec;
  setShared(SHARED_KEYS.LAST_HARNESS_BY_MACHINE, next);
  return rec;
}

function recordLaunchOutcome(spaceId, machine, kind, outcome, level = "info") {
  recordDiagEvent({
    event: "space_launch_outcome",
    level,
    target: spaceId,
    detail: `machine=${shortLabel(machine, "unknown")} kind=${kind} outcome=${outcome}`,
  });
}

function getLaunchLocks(view) {
  const owner = view?.client && typeof view.client === "object" ? view.client : view;
  if (!owner || typeof owner !== "object") return new Map();
  let locks = launchLocksByOwner.get(owner);
  if (!locks) {
    locks = new Map();
    launchLocksByOwner.set(owner, locks);
  }
  return locks;
}

// New live terminals whose pane tab (or machine-scoped `space`) resolves to `spaceId`.
function findNewSpaceTerminals(spaceId, beforeAddrs) {
  const index = buildSpaceEntryIndex({ spacesList: spaces() || [], panesList: panes() || [] });
  const target = index.byId.get(spaceId);
  if (!target) return [];
  return (terminals() || []).filter((t) =>
    t?.address && isTerminalLive(t) && !beforeAddrs.has(t.address) && resolveTermSpaceEntry(index, t) === target,
  );
}

// Mirrors the sidebar's status, scope, machine, project, and search filters on the launched
// terminal's real card so the "hidden by filter" warning matches what the sidebar shows.
function isLaunchHiddenBySidebarFilters(view, term) {
  const state = view?.client?.state || {};
  const card = buildTerminalCard(term, null, { state, idCtx: getIdentityContext(state) }, {
    address: cleanStr(term?.address),
    resolveDisplayName: true,
  });
  return !cardMatchesSidebarFilters(card, {
    statusFilter: shared(SHARED_KEYS.SIDEBAR_STATUS_FILTER) || SENTINELS.FILTER_ALL,
    scopeFilter: shared(SHARED_KEYS.SIDEBAR_SCOPE_FILTER) || SENTINELS.FILTER_ALL,
    machineFilter: cleanStr(shared(SHARED_KEYS.MACHINE_FILTER)) || SENTINELS.FILTER_ALL,
    effectiveProject: cleanStr(shared(SHARED_KEYS.PROJECT)) || SENTINELS.FILTER_ALL,
    query: cleanStr(shared(SHARED_KEYS.SIDEBAR_SEARCH)).toLowerCase(),
  });
}

function focusedTerminalAddr() {
  const info = focused();
  return cleanStr(info?.terminal || info?.agent);
}

// The operator moved on since the click: navigation, stage view, or the focused terminal changed.
function launchNavigationMoved(launch) {
  if ((Number(shared(SHARED_KEYS.NAV_SEQ)) || 0) !== launch.startNavSeq) return true;
  if ((shared(SHARED_KEYS.VIEW) || "room") !== launch.startView) return true;
  return focusedTerminalAddr() !== launch.startFocused;
}

function finishUniqueLaunch(view, pollCx, launch, term) {
  const { spaceId, spaceName, machine, kind, harnessName } = launch;
  if (launchNavigationMoved(launch) || shared(SHARED_KEYS.COMPOSER_FOCUSED)) {
    recordLaunchOutcome(spaceId, machine, kind, "skipped");
    notify({ level: "info", title: "Quick tab", body: `Started tab in ${spaceName} (focus unchanged)` });
    return;
  }
  const terms = terminals() || [];
  const opts = { terminals: terms, identityContext: getIdentityContext(view?.client?.state || null) };
  if (isShellProgram(term)) focusShellInRoom(term.address, pollCx, opts);
  else focusAgentInRoom(term.address, pollCx, opts);
  recordLaunchOutcome(spaceId, machine, kind, "focused");
  if (kind === "agent" && !isShellProgram(term) && isLaunchHiddenBySidebarFilters(view, term)) {
    notify({
      level: "info",
      title: "Quick tab (unmanaged)",
      body: `Launched unmanaged ${harnessName} in ${spaceName} (hidden by active filter)`,
    });
  }
}

function releaseLaunchLock(view, launch) {
  const locks = getLaunchLocks(view);
  if (locks.get(launch.lockKey)?.seq === launch.seq) locks.delete(launch.lockKey);
}

// One poll attempt; true once the launch settled (focused, ambiguous, timed out, or superseded).
function pollLaunchOnce(view, pollCx, launch, attempt) {
  if (checking() || getLaunchLocks(view).get(launch.lockKey)?.seq !== launch.seq) return true;
  const matches = findNewSpaceTerminals(launch.spaceId, launch.beforeAddrs);
  if (matches.length === 0 && attempt < launch.maxAttempts) return false;
  releaseLaunchLock(view, launch);
  if (matches.length === 1) {
    finishUniqueLaunch(view, pollCx, launch, matches[0]);
  } else if (matches.length > 1) {
    recordLaunchOutcome(launch.spaceId, launch.machine, launch.kind, "ambiguous", "warn");
    notify({
      level: "info",
      title: "Quick tab",
      body: `Started tab in ${launch.spaceName} (multiple new terminals detected; focus unchanged)`,
    });
  } else {
    recordLaunchOutcome(launch.spaceId, launch.machine, launch.kind, "timeout", "warn");
    notify({
      level: "warning",
      title: "Quick tab",
      body: `Tab launch in ${launch.spaceName} is still starting or timed out; focus unchanged`,
    });
  }
  pollCx?.notify?.();
  return true;
}

// Polls on the client's surviving background loop when available so closing space-menu or the
// Omnibar right after a launch never cancels the poll, focus, toast, or diag event.
function scheduleLaunchPoll(view, cx, launch) {
  const client = view?.client;
  if (client?._hasBgLoop && typeof client.enqueueBgTask === "function") {
    client.enqueueBgTask(async (asyncCx) => {
      if (typeof asyncCx?.sleep !== "function") {
        releaseLaunchLock(view, launch);
        return;
      }
      for (let attempt = 1; ; attempt += 1) {
        await asyncCx.sleep(LAUNCH_POLL_INTERVAL_MS);
        if (pollLaunchOnce(view, asyncCx, launch, attempt)) return;
      }
    });
    return;
  }
  if (!cx?.timer || typeof cx.timer.after !== "function") {
    releaseLaunchLock(view, launch);
    return;
  }
  let attempt = 0;
  const poll = (timerCx) => {
    attempt += 1;
    if (pollLaunchOnce(view, timerCx, launch, attempt)) return;
    const next = timerCx?.timer && typeof timerCx.timer.after === "function" ? timerCx : cx;
    next.timer.after(LAUNCH_POLL_INTERVAL_MS, poll);
  };
  cx.timer.after(LAUNCH_POLL_INTERVAL_MS, poll);
}

function refuseLaunch(spaceId, machine, kind, title, reason) {
  recordLaunchOutcome(spaceId || "none", machine || "unknown", kind, "refused", "warn");
  notify({ level: "warning", title, body: reason });
  return { ok: false, reason };
}

function buildTabNewArgs(spaceId, liveSpace, argv, opts) {
  const folder = cleanStr(liveSpace.folder);
  const name = cleanStr(opts?.name);
  const task = cleanStr(opts?.task);
  return {
    space: spaceId,
    ...(folder ? { folder } : {}),
    ...(argv.length > 0 ? { argv } : {}),
    ...(name ? { name } : {}),
    ...(task ? { task } : {}),
    focus: false,
  };
}

// opts: { kind: "shell" | "agent", harness?: { key, name }, argv?: string[], name?, task? }.
// Revalidates the live space and machine readiness at click time, never falls back to space.new,
// and remembers an agent harness as the machine's last used one once tab.new was issued.
export function launchTabInSpace(view, cx, spaceEntry, opts = {}) {
  if (checking()) return { ok: false, reason: "checking" };
  const kind = opts?.kind === "agent" ? "agent" : "shell";
  const spaceId = cleanStr(spaceEntry?.id);
  const spaceName = displayLabel(spaceEntry?.name || spaceId);
  const title = "Quick tab (unmanaged)";
  if (!spaceId) return refuseLaunch("", "", kind, title, "No Herdr Space selected");
  const liveSpace = (spaces() || []).find((sp) => sp && String(sp.id) === spaceId);
  if (!liveSpace) return refuseLaunch(spaceId, spaceEntry?.machine, kind, title, `Herdr Space ${spaceName} is no longer open`);
  const machine = spaceMachineName(liveSpace);
  const readiness = resolveSpaceReadiness(machines() || [], machine);
  if (!readiness.ready) {
    return refuseLaunch(spaceId, machine, kind, title, `Cannot open a tab in ${spaceName}: ${readiness.reason}`);
  }
  const argv = kind === "agent" && Array.isArray(opts?.argv) ? opts.argv.map((x) => String(x ?? "")).filter(Boolean) : [];
  if (kind === "agent" && argv.length === 0) {
    return refuseLaunch(spaceId, machine, kind, title, `No launch command is known for that agent on ${shortLabel(machine, "local")}`);
  }
  const maxAttempts = machine === "local" ? LAUNCH_POLL_ATTEMPTS_LOCAL : LAUNCH_POLL_ATTEMPTS_REMOTE;
  // Single-flight per (space, kind, harness): repeated clicks of one action are rejected while
  // different launches into the same space proceed (their poll then reports "ambiguous").
  const lockKey = `${spaceId}|${kind}|${cleanStr(opts?.harness?.key)}`;
  const locks = getLaunchLocks(view);
  const held = locks.get(lockKey);
  if (held && Date.now() - held.startedAt < held.staleMs) {
    return { ok: false, reason: `A tab is already starting in ${spaceName}` };
  }
  const seq = ++launchSeq;
  const args = buildTabNewArgs(spaceId, liveSpace, argv, opts);
  const launch = {
    spaceId,
    lockKey,
    spaceName,
    machine,
    kind,
    seq,
    beforeAddrs: new Set((terminals() || []).filter((t) => t?.address && isTerminalLive(t)).map((t) => t.address)),
    harnessName: shortLabel(opts?.harness?.name || opts?.harness?.key, "agent"),
    startNavSeq: Number(shared(SHARED_KEYS.NAV_SEQ)) || 0,
    startView: shared(SHARED_KEYS.VIEW) || "room",
    startFocused: focusedTerminalAddr(),
    maxAttempts,
  };
  locks.set(lockKey, { seq, startedAt: Date.now(), staleMs: maxAttempts * LAUNCH_POLL_INTERVAL_MS + LAUNCH_LOCK_GRACE_MS });
  try {
    run("tab.new", args);
  } catch {
    locks.delete(lockKey);
    return refuseLaunch(spaceId, machine, kind, title, `Could not open a tab in ${spaceName} (this Herdr version may not support tab.new)`);
  }
  if (kind === "agent" && opts?.harness) rememberLastHarness(machine, opts.harness);
  scheduleLaunchPoll(view, cx, launch);
  return { ok: true, spaceId, seq, args };
}

export function resumeSpace(view, cx, spaceEntry, state = null, allTerminals = null) {
  if (checking()) return { ok: false, reason: "checking" };
  const spaceName = displayLabel(spaceEntry?.name || spaceEntry?.id);
  const addr = cleanStr(spaceEntry?.activeTerminalAddr);
  const terms = Array.isArray(allTerminals) ? allTerminals : (terminals() || []);
  const term = addr ? terms.find((t) => matchesLocalNormalizedAddr(addr, t?.address)) : null;
  if (!addr || (terms.length > 0 && !(term && isTerminalLive(term)))) {
    const reason = `No active terminal in ${spaceName}`;
    notify({ level: "info", title: "Resume space", body: reason });
    return { ok: false, reason };
  }
  const opts = { terminals: terms, identityContext: getIdentityContext(state || view?.client?.state || null) };
  const isShell = term ? isShellProgram(term) : Boolean(spaceEntry?.activeTerminalIsShell);
  if (isShell) focusShellInRoom(addr, cx, opts);
  else focusAgentInRoom(addr, cx, opts);
  return { ok: true, address: addr, stage: isShell ? "shells" : "room" };
}

export function openManagedLaunchForSpace(overlayKind, spaceEntry, extra = {}) {
  if (checking()) return false;
  const spec = MANAGED_OVERLAY_SPECS[overlayKind];
  if (!spec || !cleanStr(spaceEntry?.id)) return false;
  const boundSpace = createSpaceBinding(spaceEntry);
  openOverlay({
    mod: "team",
    kind: "dialog",
    width: spec.width,
    height: spec.height,
    props: {
      role: "overlay",
      overlayKind,
      machine: spaceEntry.machine || "local",
      ...(spaceEntry.effectiveFolder ? { repo: spaceEntry.effectiveFolder } : {}),
      ...(boundSpace ? { boundSpace } : {}),
      ...(spaceEntry.inferredProject ? { project: spaceEntry.inferredProject } : {}),
      ...(extra && typeof extra === "object" ? extra : {}),
    },
  });
  return true;
}

function cliProbeIsFresh(prev, now) {
  if (!prev) return false;
  if (prev.status === "pending") return now - prev.at < CLI_PROBE_STALE_PENDING_MS;
  if (prev.status === "done") return prev.supports === true || now - prev.at < CLI_PROBE_RETRY_MS;
  return now - prev.at < CLI_PROBE_RETRY_MS;
}

// Probes `team spawn --help` per client so older CLIs never receive an unknown --space flag.
// Support is cached for the session; "unsupported" and failed probes are retried after 60s (an
// in-session CLI upgrade recovers) and a probe stuck pending for 2x its timeout is evicted.
export function probeCliSupportsSpace(view, cx) {
  if (checking()) return;
  const client = view?.client;
  if (!client || typeof client !== "object") return;
  const now = Date.now();
  const prev = cliProbeByClient.get(client);
  if (cliProbeIsFresh(prev, now)) return;
  const rec = { status: "pending", supports: null, at: now, previous: prev?.supports === false ? false : null };
  const task = async (asyncCx) => {
    const sleep = makeSleepFn(asyncCx);
    const res = await runTeamCli(["spawn", "--help"], {
      timeoutMs: CLI_PROBE_TIMEOUT_MS,
      label: "team spawn --help",
      ...(sleep ? { sleep } : {}),
    }).catch(() => null);
    if (cliProbeByClient.get(client) !== rec) return;
    const text = `${res?.stdout || ""}\n${res?.stderr || ""}`;
    rec.at = Date.now();
    if (!res || !text.trim()) {
      rec.status = "error";
    } else {
      rec.supports = /(^|[\s[])--space\b/.test(text);
      rec.status = "done";
    }
    asyncCx?.notify?.();
  };
  cliProbeByClient.set(client, rec);
  if (spawnDetached(client, cx, task)) return;
  if (prev) cliProbeByClient.set(client, prev);
  else cliProbeByClient.delete(client);
}

// true / false once probed (a re-probe of an older CLI keeps false); null while unknown or failed.
export function getCliSupportsSpace(view) {
  const client = view?.client;
  const rec = client && typeof client === "object" ? cliProbeByClient.get(client) : null;
  if (!rec) return null;
  return rec.status === "done" ? rec.supports : rec.previous;
}
