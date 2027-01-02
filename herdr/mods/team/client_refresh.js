// Snapshot refresh, SSE revision subscription, and digest computation attached to TeamClient.prototype.

import { checking } from "herdr";
import { makeSleepFn, withTimeout } from "./client_transport.js";
import { subscribeRevisionEvents } from "./sse_client.js";
import { bumpDataVersion, reconcilePendingOverlays, spliceBeadIntoState } from "./client_optimistic.js";
import { computeClientDigest, ensureBeadCache, fetchTieredBeads, recordConfirmedBeadDelete, resetBeadCache } from "./client_beads.js";
import { isLocalRuntimeError } from "./client_errors.js";
import { applyRefreshAllResults, sanitizeTerminalUsageItems, teamClientUsageRefreshMethods } from "./client_usage_refresh.js";
import { recordDiagEvent, recordServiceTransition } from "./diag_log.js";
import { hasHubFeature } from "./views/helpers/identity.js";

const HUB_ENTITY_TYPES = [
  "question", "message", "automation", "contextRule", "webhook", "webhookEvent",
  "chain", "chainRun", "note", "run", "copilotProposal", "mergeQueue", "prompt",
];

export const POLL_INTERVAL_FALLBACK_MS = 15000;
export const POLL_INTERVAL_SSE_MS = 60000;
export const POLL_INTERVAL_DEGRADED_MS = 5000;
export const LOCAL_MAINTENANCE_INTERVAL_MS = 5000;
export const REFRESH_OVERALL_TIMEOUT_MS = 25000;
export const REFRESH_EVICT_GRACE_MS = 1000;
export const REFRESH_FORCE_EVICT_MS = 2000;

export function resolveRefreshOverallTimeoutMs(opts = {}) {
  const val = Number(opts?.overallTimeoutMs);
  return Number.isFinite(val) && val > 0 ? val : REFRESH_OVERALL_TIMEOUT_MS;
}

const SSE_BACKOFF_MS = [1000, 2000, 5000, 15000, 30000];
const SSE_REVISION_DEBOUNCE_MS = 150;

function latchPendingSseRevision(client, rev) {
  if (rev === null || rev === undefined || rev === "") return;
  const num = Number(rev);
  if (!Number.isFinite(num)) return;
  if (client.hubRevision !== null && client.hubRevision !== undefined && num <= Number(client.hubRevision)) {
    return;
  }
  const prev = Number(client._pendingSseRevision);
  client._pendingSseRevision = Number.isFinite(prev) ? Math.max(prev, num) : num;
}

function cancelTimer(timer) {
  if (!timer) return null;
  if (typeof timer.cancel === "function") timer.cancel();
  timer.canceled = true;
  return null;
}

const UNSAFE_KEYS = new Set(["__proto__", "constructor", "prototype", "toString", "valueOf", "hasOwnProperty"]);
const asStr = (v) => (typeof v === "string" ? v : undefined);
const asBool = (v) => Boolean(v);
function pickSafeMap(raw, coerce) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const out = {};
  for (const k of Object.keys(raw)) {
    if (UNSAFE_KEYS.has(k)) continue;
    const val = coerce(raw[k]);
    if (val !== undefined) out[k] = val;
  }
  return out;
}

function resetHubScopedCaches(client, currentHubUrl) {
  if (client.hubEtagHubUrl === currentHubUrl) return;
  const switched = Boolean(client.hubEtagHubUrl);
  client.hubEtag = null;
  client.hubEtagHubUrl = currentHubUrl;
  if (!switched) return;
  client._notesLoadedFull = false;
  client._notesStale = false;
  client._notesLoadedRevision = null;
  client._notesFetchInFlight = null;
  client._notesRetryAfterMs = 0;
  client._fullAgentProfiles = new Map();
  if (client._fullAgentStates instanceof Map) client._fullAgentStates.clear();
  client.state.hubFeatures = null;
}

function updateDigestSafe(client, source = "snapshot") {
  try {
    const digest = client.computeDigest();
    const changed = digest !== client.lastDigest;
    client.lastDigest = digest;
    if (changed) client._stateSyncSeq += 1;
    return { changed, localError: false };
  } catch (err) {
    if (isLocalRuntimeError(err)) {
      client._recordLocalError(err, source);
      return { changed: false, localError: true };
    }
    throw err;
  }
}

export const teamClientRefreshMethods = {
  ...teamClientUsageRefreshMethods,

  computeDigest() {
    return computeClientDigest(this);
  },

  async _resolveAgentsFallback(force, myEpoch, overallTimeoutMs, sleepFn) {
    if (force || this.state.agentProfiles.length === 0) {
      const fallback = await withTimeout(this.getTeamAgents(), overallTimeoutMs, "agents fallback", sleepFn).catch(() => null);
      if (myEpoch !== this.refreshEpoch) return { stale: true };
      this.state.agentProfiles = Array.isArray(fallback) && fallback.length > 0 ? fallback : [];
    }
    return { stale: false };
  },

  async applyHubSnapshot(data, { myEpoch, overallTimeoutMs, sleepFn } = {}) {
    const snap = data && typeof data === "object" ? data : {};
    const apiVer = snap.api_version !== undefined && snap.api_version !== null ? Number(snap.api_version) : null;
    const nextApiVersion = Number.isFinite(apiVer) ? apiVer : null;
    const nextVersion = String(snap.hub_version || "").trim();
    const nextGitSha = String(snap.hub_git_sha || "").trim();
    const nextFeatures = Array.isArray(snap.features) ? snap.features : [];
    const nextMeta = { hubApiVersion: nextApiVersion, hubFeatures: nextFeatures };
    const hasNext = (name) => hasHubFeature(nextMeta, name);
    const revRaw = snap.revision;
    const hasNextRev = revRaw !== undefined && revRaw !== null && Number.isFinite(Number(revRaw));
    const nextRev = hasNextRev ? Number(revRaw) : null;
    const nextSnapshotMode = snap.snapshot_mode === "hot" ? "hot" : "full";
    const rawWm = snap.ack_watermarks;
    const nextAckWatermarks = rawWm && typeof rawWm === "object" && !Array.isArray(rawWm)
      ? { working_osc_by_term: pickSafeMap(rawWm.working_osc_by_term, asStr) || {}, posted_by_from: pickSafeMap(rawWm.posted_by_from, asStr) || {} }
      : null;
    const nextSnapshotTruncated = pickSafeMap(snap.truncated, asBool);
    const hubAgents = Array.isArray(snap.agents) ? snap.agents : [];
    const fullProfiles = this._fullAgentProfiles || new Map();
    let nextAgentProfiles;
    if (hubAgents.length > 0) {
      const liveHashes = new Map();
      nextAgentProfiles = hubAgents.map((a) => {
        if (a && a.slug) liveHashes.set(a.slug, a.content_hash || "");
        const cached = a && a.summarized === true && a.slug ? fullProfiles.get(a.slug) : null;
        return cached && cached.content_hash && cached.content_hash === a.content_hash ? cached : a;
      });
      for (const [slug, cached] of fullProfiles) {
        if (!liveHashes.has(slug) || !cached?.content_hash || cached.content_hash !== liveHashes.get(slug)) {
          fullProfiles.delete(slug);
        }
      }
    } else if (!this.state.hasSynced) {
      const effectiveEpoch = myEpoch === undefined ? this.refreshEpoch : myEpoch;
      const res = await this._resolveAgentsFallback(true, effectiveEpoch, overallTimeoutMs, sleepFn);
      if (res.stale) return { stale: true };
      nextAgentProfiles = this.state.agentProfiles;
    } else {
      nextAgentProfiles = [];
    }
    const rawStates = Array.isArray(snap.agent_state) ? snap.agent_state : [];
    const fullStates = this._fullAgentStates || new Map();
    const nextAgentStates = rawStates.map((s) => {
      if (s && s.summarized && typeof s.memory_md !== "string") {
        const cached = fullStates.get(`${s.scope || "global"}::${s.agent}`);
        if (cached && (cached.updated_at || "") === (s.updated_at || "")) return cached;
      }
      return s;
    });
    const nextCapabilities = Array.isArray(snap.capabilities) ? snap.capabilities : [];
    const nextActivity = hasNext("activity") && snap.activity && typeof snap.activity === "object" && !Array.isArray(snap.activity) ? snap.activity : {};
    const preserveUsage = hasNext("usage") && this.usageEtag !== null;
    const nextUsage = preserveUsage ? this.state.terminalUsage : sanitizeTerminalUsageItems(snap.terminal_usage);
    const hasUpdates = hasNext("updates");
    const nextUpdates = hasUpdates && snap.updates && typeof snap.updates === "object" && !Array.isArray(snap.updates) ? snap.updates : null;
    const arr = (v) => (Array.isArray(v) ? v : []);
    const s = this.state;
    s.hubApiVersion = nextApiVersion;
    s.hubVersion = nextVersion;
    s.hubGitSha = nextGitSha;
    s.hubFeatures = nextFeatures;
    s.snapshotMode = nextSnapshotMode;
    s.ackWatermarks = nextAckWatermarks;
    s.snapshotTruncated = nextSnapshotTruncated;
    if (hasUpdates) s.updates = nextUpdates;
    if (hasNextRev) this.hubRevision = nextRev;
    if (hasNext("events")) this.sseUnsupported = false;
    s.runs = arr(snap.runs);
    s.leases = hasNext("leases") ? arr(snap.leases) : [];
    s.assignments = hasNext("assignments") ? arr(snap.assignments) : [];
    s.attentionItems = arr(snap.attention_items);
    s.messages = arr(snap.messages);
    s.questions = arr(snap.questions);
    s.automations = arr(snap.automations);
    s.automationRuns = arr(snap.automation_runs);
    s.contextRules = hasNext("context_rules") ? arr(snap.context_rules) : [];
    s.webhooks = hasNext("webhooks") ? arr(snap.webhooks) : [];
    s.webhookEvents = hasNext("webhooks") ? arr(snap.webhook_events) : [];
    s.chains = hasNext("chains") ? arr(snap.chains) : [];
    s.chainRuns = hasNext("chains") ? arr(snap.chain_runs) : [];
    s.copilotProposals = hasNext("shepherd_copilot") ? arr(snap.copilot_proposals) : [];
    if (nextSnapshotMode === "hot" && this._notesLoadedFull === true) {
      if (nextRev !== null && this._notesLoadedRevision != null && nextRev !== this._notesLoadedRevision) {
        this._notesStale = true;
      }
    } else {
      s.notes = arr(snap.notes);
      if (nextSnapshotMode === "full") {
        this._notesLoadedFull = false;
        this._notesStale = false;
        this._notesLoadedRevision = null;
      }
    }
    s.teams = arr(snap.teams);
    s.runbooks = hasNext("runbooks") ? arr(snap.runbooks) : [];
    s.runbookRuns = hasNext("runbooks") ? arr(snap.runbook_runs) : [];
    s.handoffs = arr(snap.handoffs);
    s.mergeQueue = hasNext("merge_queue") ? arr(snap.merge_queue) : [];
    s.runEvents = hasNext("run_events") ? arr(snap.run_events) : [];
    s.agentProfiles = nextAgentProfiles;
    this._fullAgentProfiles = fullProfiles;
    this._fullAgentStates = fullStates;
    s.agentStates = nextAgentStates;
    s.hubSettings = snap.settings ?? null;
    s.hubIdentityVersion = snap.identity_version ?? null;
    s.hubCapabilities = nextCapabilities;
    s.terminalActivity = nextActivity;
    s.terminalUsage = nextUsage;
    this._stateSyncSeq += 1;
    reconcilePendingOverlays(this, HUB_ENTITY_TYPES);
    return { stale: false };
  },

  _recordHubSuccess({ clearLocalError = true } = {}) {
    this._hubFailStreak = 0;
    this._hasSyncedHub = true;
    this.lastTransientHubError = "";
    if (clearLocalError) this._clearLocalError("snapshot");
    recordServiceTransition("team-hub", this.state.hubOnline, true);
    this.state.hubOnline = true;
  },

  _recordHubFailure(errMsg, { immediate = false, clearEtag = false } = {}) {
    if (clearEtag) this.hubEtag = null;
    this._hubFailStreak = (this._hubFailStreak || 0) + 1;
    const shouldGoOffline = immediate || !this._hasSyncedHub || this._hubFailStreak >= 2;
    if (shouldGoOffline) {
      recordServiceTransition("team-hub", this.state.hubOnline, false, errMsg);
      this.state.hubOnline = false;
      this.lastTransientHubError = "";
      return true;
    }
    this.lastTransientHubError = String(errMsg || "snapshot fetch failed");
    return false;
  },

  _recordBdSuccess() {
    this._bdFailStreak = 0;
    this._hasSyncedBd = true;
    this.lastTransientBdError = "";
    recordServiceTransition("bd-serve", this.state.bdOnline, true);
    this.state.bdOnline = true;
  },

  _recordBdFailure(errMsg) {
    this._bdFailStreak = (this._bdFailStreak || 0) + 1;
    const shouldGoOffline = !this._hasSyncedBd || this._bdFailStreak >= 2;
    if (shouldGoOffline) {
      recordServiceTransition("bd-serve", this.state.bdOnline, false, errMsg);
      this.state.bdOnline = false;
      this.lastTransientBdError = "";
      return true;
    }
    this.lastTransientBdError = String(errMsg || "bd fetch failed");
    return false;
  },

  _syncConnectivityReason(hubErrorMsg = null, bdErrorMsg = null) {
    if (hubErrorMsg !== null) this._lastHubError = hubErrorMsg;
    if (bdErrorMsg !== null) this._lastBdError = bdErrorMsg;
    if (this.state.bdOnline && this.state.hubOnline) {
      this.state.lastSyncMs = Date.now();
      this.state.offlineReason = "";
      return;
    }
    const parts = [];
    if (!this.state.hubOnline) {
      parts.push(`team-hub unreachable (${this._lastHubError || "snapshot fetch failed"})`);
    }
    if (!this.state.bdOnline) {
      parts.push(`bd serve unreachable (${this._lastBdError || "bd fetch failed"})`);
    }
    this.state.offlineReason = parts.join("; ");
  },

  async _runSnapshotFetchPass({ pass, opts, myEpoch, overallTimeoutMs, sleepFn, reqOpts }) {
    if (this.inFlight) {
      await this.inFlight.catch(() => null);
      if (myEpoch !== this.snapshotEpoch) return { done: true, stale: true, changed: false };
    }
    const expectedRev = pass === 0
      ? (opts?.expectedRevision ?? this._pendingSseRevision ?? null)
      : (this._pendingSseRevision ?? null);
    this._pendingSseRevision = null;
    if (
      pass === 0 &&
      opts?.force !== true &&
      expectedRev !== null &&
      expectedRev !== undefined &&
      this.hubRevision !== null &&
      Number(expectedRev) === this.hubRevision
    ) {
      return { done: true, skipped: true, changed: false };
    }
    const prevHubOnline = this.state.hubOnline;
    let wasNotModified = false;
    let hubErrorMsg = "";
    try {
      await withTimeout(this.loadConfig(false), overallTimeoutMs, "loadConfig", sleepFn);
      if (myEpoch !== this.snapshotEpoch) return { done: true, stale: true, changed: false };
      const currentHubUrl = this.hubUrl("");
      resetHubScopedCaches(this, currentHubUrl);
      const snap = await this.fetchSnapshot(reqOpts);
      if (myEpoch !== this.snapshotEpoch || this.hubUrl("") !== currentHubUrl) {
        return { done: true, stale: true, changed: false };
      }
      if (snap?.notModified) {
        wasNotModified = true;
        if (snap.etag) this.hubEtag = snap.etag;
        if (expectedRev !== null && expectedRev !== undefined && Number.isFinite(Number(expectedRev))) {
          this.hubRevision = Number(expectedRev);
        }
      } else {
        const applied = await this.applyHubSnapshot(snap?.data, {
          myEpoch: this.refreshEpoch,
          overallTimeoutMs,
          sleepFn,
        });
        if (applied.stale || myEpoch !== this.snapshotEpoch || this.hubUrl("") !== currentHubUrl) {
          return { done: true, stale: true, changed: false };
        }
        this.hubEtag = snap?.etag || null;
      }
      this._recordHubSuccess();
    } catch (err) {
      if (isLocalRuntimeError(err)) {
        this._recordLocalError(err, "snapshot");
        return { done: true, changed: false };
      }
      const is404 = err?.status === 404;
      hubErrorMsg = is404
        ? "GET /snapshot returned 404 (hub out of date -- upgrade team-hub)"
        : (err?.message || "snapshot fetch failed");
      this._recordHubFailure(hubErrorMsg, { immediate: is404, clearEtag: is404 });
    }

    const skipDigest = wasNotModified && prevHubOnline === this.state.hubOnline && this.state.hasSynced;
    this.state.hasSynced = true;
    this._syncConnectivityReason(this.state.hubOnline ? "" : hubErrorMsg, null);
    let changed = false;
    if (!skipDigest) {
      reconcilePendingOverlays(this, HUB_ENTITY_TYPES);
      const digestRes = updateDigestSafe(this, "snapshot");
      if (digestRes.localError) return { done: true, changed: false };
      changed = digestRes.changed;
    }

    const nextPending = this._pendingSseRevision;
    const done = Boolean(
      hubErrorMsg ||
      nextPending === null ||
      nextPending === undefined ||
      (this.hubRevision !== null && this.hubRevision !== undefined && Number(nextPending) <= Number(this.hubRevision)),
    );
    return { done, changed };
  },

  async refreshHubSnapshot(opts = {}) {
    if (checking()) return { changed: false, state: this.snapshot() };
    const now = Date.now();
    if (opts?.force !== true && now < (this._localErrorBackoffUntilMs || 0)) {
      return { changed: false, state: this.snapshot(), skipped: true };
    }
    if (this.snapshotInFlight) {
      const ageMs = now - (this.snapshotInFlightStartedAt || 0);
      const activeTimeoutMs = Number(this.snapshotInFlightTimeoutMs) > 0
        ? Number(this.snapshotInFlightTimeoutMs)
        : REFRESH_OVERALL_TIMEOUT_MS;
      if (ageMs < activeTimeoutMs) {
        latchPendingSseRevision(this, opts?.expectedRevision);
        return this.snapshotInFlight;
      }
      this.snapshotEpoch = (this.snapshotEpoch || 0) + 1;
      this.snapshotInFlight = null;
      this.snapshotInFlightTimeoutMs = 0;
    }

    const myEpoch = ++this.snapshotEpoch;
    const sleepFn = typeof opts?.sleep === "function" ? opts.sleep : null;
    const reqTimeoutMs = Number(opts?.timeoutMs) > 0 ? Number(opts.timeoutMs) : 15000;
    const overallTimeoutMs = resolveRefreshOverallTimeoutMs(opts);
    const deadline = now + overallTimeoutMs;
    let settled = false;
    const reqOpts = {
      ...(sleepFn ? { sleep: sleepFn } : {}),
      _fromPoll: true,
      timeoutMs: Math.min(reqTimeoutMs, overallTimeoutMs),
      shouldRetry: () => !settled && myEpoch === this.snapshotEpoch && Date.now() < deadline,
    };
    this.snapshotInFlightStartedAt = now;
    this.snapshotInFlightTimeoutMs = overallTimeoutMs;

    const runPromise = (async () => {
      let anyChanged = false;
      for (let pass = 0; pass < 4; pass += 1) {
        const res = await this._runSnapshotFetchPass({ pass, opts, myEpoch, overallTimeoutMs, sleepFn, reqOpts });
        if (res.changed) anyChanged = true;
        if (res.stale) return { changed: anyChanged, state: this.snapshot(), stale: true };
        if (res.skipped) return { changed: false, state: this.snapshot(), skipped: true };
        if (res.done) break;
      }
      return { changed: anyChanged, state: this.snapshot() };
    })();

    this.snapshotInFlight = runPromise;
    try {
      return await runPromise;
    } finally {
      settled = true;
      if (myEpoch === this.snapshotEpoch) {
        this.snapshotInFlight = null;
        this.snapshotInFlightTimeoutMs = 0;
      }
    }
  },

  stopEventStream() {
    this._sseStopped = true;
    this.sseConnected = false;
    this.sseInFlight = null;
    this._sseReconnectDueAt = 0;
    this.sseReconnectTimer = cancelTimer(this.sseReconnectTimer);
    this._sseDebounceTimer = cancelTimer(this._sseDebounceTimer);
    this._sseDebouncedRevision = null;
    if (this._sseSignal) {
      this._sseSignal.aborted = true;
      if (typeof this._sseSignal.closeSocket === "function") this._sseSignal.closeSocket();
      this._sseSignal = null;
    }
  },

  _triggerSseSnapshotRefresh(cx, rev, onChange) {
    if (checking() || this._sseStopped) return;
    if (this.hubRevision !== null && rev !== null && rev !== undefined && Number(rev) === this.hubRevision) {
      return;
    }
    this._lastSseRefreshAt = Date.now();
    const runRefresh = (refreshCx) => {
      const refreshSleep = makeSleepFn(refreshCx);
      return this.refreshHubSnapshot({
        expectedRevision: rev,
        ...(refreshSleep ? { sleep: refreshSleep } : {}),
      })
        .then((res) => {
          if (res?.changed && onChange) {
            onChange(res, refreshCx || cx);
          }
        })
        .catch(() => {});
    };
    if (cx && typeof cx.spawn === "function") {
      cx.spawn((refreshCx) => runRefresh(refreshCx));
    } else {
      runRefresh(null);
    }
  },

  _handleSseRevision(streamCx, rev, onChange, debounceMs = SSE_REVISION_DEBOUNCE_MS) {
    if (this.hubRevision !== null && rev === this.hubRevision) return;
    const now = Date.now();
    const waitMs = Math.max(0, Number(debounceMs) || 0);
    const withinBurst = waitMs > 0 && (
      Boolean(this.snapshotInFlight) ||
      Boolean(this._sseDebounceTimer) ||
      now - (this._lastSseRefreshAt || 0) < waitMs
    );
    if (!withinBurst || !streamCx?.timer?.after) {
      this._triggerSseSnapshotRefresh(streamCx, rev, onChange);
      return;
    }
    this._sseDebouncedRevision = rev;
    if (this._sseDebounceTimer) return;
    let timer = null;
    timer = streamCx.timer.after(waitMs, (timerCx) => {
      if (timer?.canceled || this._sseStopped) return;
      this._sseDebounceTimer = null;
      const pendingRev = this._sseDebouncedRevision;
      this._sseDebouncedRevision = null;
      if (pendingRev === null || pendingRev === undefined) return;
      this._triggerSseSnapshotRefresh(timerCx || streamCx, pendingRev, onChange);
    });
    this._sseDebounceTimer = timer;
  },

  _scheduleSseReconnect(cx, onChange) {
    if (checking() || this._sseStopped || this.sseUnsupported) return;
    if (this.sseReconnectTimer || !cx?.timer?.after) return;
    const idx = Math.min(this.sseReconnectAttempt || 0, SSE_BACKOFF_MS.length - 1);
    const delayMs = SSE_BACKOFF_MS[idx];
    this.sseReconnectAttempt = (this.sseReconnectAttempt || 0) + 1;
    this._sseReconnectDueAt = Date.now() + delayMs;
    recordDiagEvent({ level: "warn", event: "sse_reconnect", target: this.sseHubUrl || "/events", attempt: this.sseReconnectAttempt, detail: `retry in ${delayMs}ms` });
    let timer = null;
    timer = cx.timer.after(delayMs, (timerCx) => {
      if (timer?.canceled || this._sseStopped) return;
      this.sseReconnectTimer = null;
      this._sseReconnectDueAt = 0;
      this.startEventStream(timerCx, { onChange });
    });
    this.sseReconnectTimer = timer;
  },

  ensureEventStream(cx, opts = {}) {
    if (checking() || this._sseStopped || this.sseUnsupported) return;
    if (!this.hasFeature("events") || !this.hubToken || this.sseInFlight || (this._sseSignal && !this._sseSignal.aborted)) return;
    if (this.sseReconnectTimer) {
      const dueAt = Number(this._sseReconnectDueAt) || 0;
      if (dueAt <= 0 || Date.now() < dueAt + 5000) return;
      this.sseReconnectTimer = cancelTimer(this.sseReconnectTimer);
      this._sseReconnectDueAt = 0;
    }
    this.startEventStream(cx, opts);
  },

  startEventStream(cx, opts = {}) {
    if (checking() || this._sseStopped || this.sseUnsupported) return null;
    if (this.sseInFlight || (this._sseSignal && !this._sseSignal.aborted)) return this.sseInFlight;
    if (!opts?.force && (!this.hasFeature("events") || !this.hubToken)) return null;

    const currentHubUrl = this.hubUrl("");
    if (this.sseHubUrl && this.sseHubUrl !== currentHubUrl) {
      this.sseUnsupported = false;
      this.hubRevision = null;
    }
    this.sseHubUrl = currentHubUrl;

    const onChange = typeof opts?.onChange === "function" ? opts.onChange : null;
    const debounceMs = opts?.debounceMs !== undefined ? Number(opts.debounceMs) : SSE_REVISION_DEBOUNCE_MS;
    const signal = { aborted: false, closeSocket: null };
    this._sseSignal = signal;

    const clearSignal = () => {
      if (this._sseSignal !== signal) return;
      this._sseSignal = null;
      this.sseConnected = false;
      this.sseInFlight = null;
    };
    const runStream = async (streamCx) => {
      const sleepFn = typeof opts?.sleep === "function" ? opts.sleep : makeSleepFn(streamCx);
      let result = { reason: "error" };
      try {
        await this.loadConfig(false);
        if (!this.hubToken || this._sseStopped) return { reason: "stopped" };
        result = await subscribeRevisionEvents({
          url: this.hubUrl("/events"),
          token: this.hubToken,
          lastRevision: this.hubRevision,
          sleep: sleepFn,
          connectTimeoutMs: Number(opts?.connectTimeoutMs) > 0 ? Number(opts.connectTimeoutMs) : 10000,
          readTimeoutMs: Number(opts?.readTimeoutMs) > 0 ? Number(opts.readTimeoutMs) : 60000,
          signal,
          connectFn: opts?.connectFn || null,
          onOpen: () => {
            if (signal.aborted || this._sseSignal !== signal) return;
            this.sseConnected = true;
            this.sseReconnectAttempt = 0;
          },
          onRevision: (rev) => {
            if (signal.aborted || this._sseSignal !== signal) return;
            this._handleSseRevision(streamCx, rev, onChange, debounceMs);
          },
        });
      } catch (err) {
        result = { reason: "error", error: err };
      } finally {
        clearSignal();
      }
      if (signal.aborted || this.sseHubUrl !== currentHubUrl) return result;
      if (result.reason === "not_found" || result.reason === "unsupported") this.sseUnsupported = true;
      else if (result.reason !== "aborted" && result.reason !== "checking" && result.reason !== "stopped" && !this._sseStopped) {
        this._scheduleSseReconnect(streamCx, onChange);
      }
      return result;
    };
    try {
      const p = opts?.inline || !cx?.spawn ? runStream(cx) : cx.spawn((asyncCx) => runStream(asyncCx));
      this.sseInFlight = p;
      return p;
    } catch (err) {
      signal.aborted = true;
      clearSignal();
      throw err;
    }
  },

  async refreshAll(force = false, opts = {}) {
    const now = Date.now();
    const isForce = Boolean(force || opts?.force === true);
    if (!isForce && now < (this._localErrorBackoffUntilMs || 0)) {
      return { changed: false, state: this.snapshot(), skipped: true, epoch: this.refreshEpoch };
    }
    if (this.inFlight) {
      const ageMs = now - (this.inFlightStartedAt || 0);
      const activeTimeoutMs = Number(this.inFlightTimeoutMs) > 0
        ? Number(this.inFlightTimeoutMs)
        : REFRESH_OVERALL_TIMEOUT_MS;
      const shouldEvict = ageMs >= activeTimeoutMs || (isForce && ageMs >= REFRESH_FORCE_EVICT_MS);
      if (!shouldEvict) return this.inFlight;
      this.refreshEpoch = (this.refreshEpoch || 0) + 1;
      this.inFlight = null;
      this.inFlightTimeoutMs = 0;
    }
    const wantsClosed = Boolean(opts?.includeClosed || this._beadCache?.wantClosed);
    if (!isForce && !wantsClosed && this.state.hasSynced && now - this.lastFetchAt < 1000) {
      return { changed: false, state: this.snapshot(), epoch: this.refreshEpoch };
    }
    const myEpoch = ++this.refreshEpoch;
    const sleepFn = typeof opts?.sleep === "function" ? opts.sleep : null;
    const reqTimeoutMs = Number(opts?.timeoutMs) > 0 ? Number(opts.timeoutMs) : 15000;
    const overallTimeoutMs = resolveRefreshOverallTimeoutMs(opts);
    const deadline = now + overallTimeoutMs;
    let settled = false;
    const reqOpts = {
      ...(sleepFn ? { sleep: sleepFn } : {}),
      _fromPoll: true,
      timeoutMs: Math.min(reqTimeoutMs, overallTimeoutMs),
      shouldRetry: () => !settled && myEpoch === this.refreshEpoch && Date.now() < deadline,
    };
    if (sleepFn) this._activeSleep = sleepFn;
    this.lastFetchAt = now;
    this.inFlightStartedAt = now;
    this.inFlightTimeoutMs = overallTimeoutMs;

    const runPromise = (async () => {
      let results;
      try {
        await withTimeout(this.loadConfig(false), overallTimeoutMs, "loadConfig", sleepFn);
        if (myEpoch !== this.refreshEpoch) return { changed: false, state: this.snapshot(), stale: true, epoch: myEpoch };

        const currentHubUrl = this.hubUrl("");
        resetHubScopedCaches(this, currentHubUrl);
        if (this.sseHubUrl && this.sseHubUrl !== currentHubUrl) {
          this.stopEventStream();
          this._sseStopped = false;
          this.sseUnsupported = false;
          this.hubRevision = null;
        }

        const currentBdUrl = this.bdUrl("");
        const beadCache = ensureBeadCache(this);
        if (beadCache.bdUrl && beadCache.bdUrl !== currentBdUrl) {
          resetBeadCache(beadCache, currentBdUrl);
        }

        const refreshIdentity = Boolean(opts?.refreshIdentity);
        const identityMaxAgeMs = Number(opts?.identityMaxAgeMs) >= 0 ? Number(opts.identityMaxAgeMs) : 120000;
        const beadReqOpts = {
          ...reqOpts,
          isStale: () => settled || myEpoch !== this.refreshEpoch || this.bdUrl("") !== currentBdUrl,
        };
        const taskWithTimeout = (promise, label) => withTimeout(promise, overallTimeoutMs, label, sleepFn);
        const tasks = [
          taskWithTimeout(fetchTieredBeads(this, { force: isForce, includeClosed: Boolean(opts?.includeClosed), options: beadReqOpts }), "fetchTieredBeads"),
          taskWithTimeout(this.fetchAllReadyBeads(beadReqOpts), "fetchAllReadyBeads"),
          taskWithTimeout(this.bdRequest("GET", "/v0/beads/memories", { opts: reqOpts }), "fetchMemories"),
          taskWithTimeout(this.fetchBdContext(isForce, reqOpts), "fetchBdContext"),
          taskWithTimeout(this.fetchSnapshot(reqOpts), "fetchSnapshot"),
          taskWithTimeout(this.discoverIdentity(refreshIdentity, { ...reqOpts, maxAgeMs: refreshIdentity ? 0 : identityMaxAgeMs, throwOnError: false }), "discoverIdentity"),
        ];
        results = await Promise.allSettled(tasks);
      } catch (err) {
        if (myEpoch !== this.refreshEpoch) return { changed: false, state: this.snapshot(), stale: true, epoch: myEpoch };
        if (isLocalRuntimeError(err)) {
          this._recordLocalError(err, "snapshot");
          return { changed: false, state: this.snapshot(), error: this.state.localError, epoch: myEpoch };
        }
        const reason = String(err?.message || err || "refresh timed out");
        recordDiagEvent({ level: "error", event: "refresh_timeout", timeout_ms: overallTimeoutMs, detail: reason });
        const hubOffline = this._recordHubFailure(reason);
        const bdOffline = this._recordBdFailure(reason);
        this.state.hasSynced = true;
        if (hubOffline && bdOffline) {
          this._lastHubError = reason;
          this._lastBdError = reason;
          this.state.offlineReason = `refresh unreachable (${reason})`;
        } else {
          this._syncConnectivityReason(hubOffline ? reason : null, bdOffline ? reason : null);
        }
        const digestRes = updateDigestSafe(this, "snapshot");
        if (digestRes.localError) {
          return { changed: false, state: this.snapshot(), error: this.state.localError, epoch: myEpoch };
        }
        return { changed: digestRes.changed, state: this.snapshot(), error: reason, epoch: myEpoch };
      }
      if (myEpoch !== this.refreshEpoch) return { changed: false, state: this.snapshot(), stale: true, epoch: myEpoch };

      const applied = await applyRefreshAllResults(this, results, { myEpoch, overallTimeoutMs, sleepFn });
      results = null;
      if (applied.stale) return { changed: false, state: this.snapshot(), stale: true, epoch: myEpoch };

      const digestRes = updateDigestSafe(this, "snapshot");
      if (digestRes.localError) {
        return { changed: false, state: this.snapshot(), error: this.state.localError, epoch: myEpoch };
      }
      return { changed: digestRes.changed, state: this.snapshot(), epoch: myEpoch };
    })();

    this.inFlight = runPromise;
    try {
      return await runPromise;
    } finally {
      settled = true;
      if (myEpoch === this.refreshEpoch) {
        const completedAt = Date.now();
        this.lastFullRefreshCompletedAt = completedAt;
        this.inFlight = null;
        this.inFlightTimeoutMs = 0;
        this.lastFetchAt = completedAt;
        if (sleepFn && this._activeSleep === sleepFn) this._activeSleep = null;
      }
    }
  },

  spliceBead(bead, opts = {}) {
    const ok = spliceBeadIntoState(this, bead, opts);
    if (ok) {
      const digest = this.computeDigest();
      if (digest !== this.lastDigest) {
        this.lastDigest = digest;
        bumpDataVersion();
      }
    }
    return ok;
  },

  async refreshBead(beadId, opts = {}) {
    if (checking() || !beadId) return null;
    await this.loadConfig(false);
    try {
      const fresh = await this.getBeadDetail(beadId, opts);
      if (fresh && fresh.id) {
        this.spliceBead(fresh, { ...opts, fromRead: true });
      }
      this._recordBdSuccess();
      this._syncConnectivityReason(null, "");
      return fresh;
    } catch (err) {
      if (err?.status === 404) {
        recordConfirmedBeadDelete(this, beadId);
        this.state.beads = (this.state.beads || []).filter((b) => b?.id !== beadId);
        if (this.state.readyIds instanceof Set) this.state.readyIds.delete(beadId);
        this.localMutationSeq = (this.localMutationSeq || 0) + 1;
        reconcilePendingOverlays(this, ["bead"]);
        const digest = this.computeDigest();
        if (digest !== this.lastDigest) {
          this.lastDigest = digest;
          bumpDataVersion();
        }
        return null;
      }
      throw err;
    }
  },

  async refreshMemories(opts = {}) {
    if (checking()) return this.state.memories || [];
    await this.loadConfig(false);
    const res = await this.fetchJson(this.bdUrl("/v0/beads/memories"), this.bdToken, {
      ...(opts?.sleep ? { sleep: opts.sleep } : {}),
      ...(opts?.timeoutMs ? { timeoutMs: opts.timeoutMs } : {}),
    });
    this.state.memories = Array.isArray(res?.items) ? res.items : [];
    this._recordBdSuccess();
    this._syncConnectivityReason(null, "");
    reconcilePendingOverlays(this, ["memory"]);
    const digest = this.computeDigest();
    if (digest !== this.lastDigest) {
      this.lastDigest = digest;
      bumpDataVersion();
    }
    return this.state.memories;
  },

  async refreshHubResource(opts = {}) {
    if (checking()) return { changed: false, state: this.snapshot() };
    const res = await this.refreshHubSnapshot(opts);
    if (res?.changed) {
      bumpDataVersion();
    }
    return res;
  },
};
