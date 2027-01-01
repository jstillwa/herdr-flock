// Snapshot refresh, SSE revision subscription, and digest computation attached to TeamClient.prototype.

import { checking } from "herdr";
import { makeSleepFn, withTimeout } from "./client_transport.js";
import { subscribeRevisionEvents } from "./sse_client.js";
import { bumpDataVersion, reconcilePendingOverlays, spliceBeadIntoState } from "./client_optimistic.js";
import {
  applyBeadRefreshResult,
  computeClientDigest,
  ensureBeadCache,
  fetchTieredBeads,
  recordConfirmedBeadDelete,
  resetBeadCache,
} from "./client_beads.js";
import { recordDiagEvent, recordServiceTransition } from "./diag_log.js";

const HUB_ENTITY_TYPES = [
  "question",
  "message",
  "automation",
  "contextRule",
  "webhook",
  "webhookEvent",
  "chain",
  "chainRun",
  "note",
  "run",
  "copilotProposal",
  "mergeQueue",
  "prompt",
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

export const teamClientRefreshMethods = {
  computeDigest() {
    return computeClientDigest(this);
  },

  async _resolveAgentsFallback(force, myEpoch, overallTimeoutMs, sleepFn) {
    if (force || this.state.agentProfiles.length === 0) {
      const fallback = await withTimeout(
        this.getTeamAgents(),
        overallTimeoutMs,
        "agents fallback",
        sleepFn,
      ).catch(() => null);
      if (myEpoch !== this.refreshEpoch) return { stale: true };
      if (Array.isArray(fallback) && fallback.length > 0) {
        this.state.agentProfiles = fallback;
      } else {
        this.state.agentProfiles = [];
      }
    }
    return { stale: false };
  },

  async applyHubSnapshot(data, { myEpoch, overallTimeoutMs, sleepFn } = {}) {
    const snap = data && typeof data === "object" ? data : {};
    const apiVerRaw = snap.api_version;
    const apiVer = apiVerRaw !== undefined && apiVerRaw !== null ? Number(apiVerRaw) : null;
    this.state.hubApiVersion = Number.isFinite(apiVer) ? apiVer : null;
    this.state.hubVersion = String(snap.hub_version || "").trim();
    this.state.hubGitSha = String(snap.hub_git_sha || "").trim();
    this.state.hubFeatures = Array.isArray(snap.features) ? snap.features : [];
    if (this.hasFeature("updates")) {
      this.state.updates = snap.updates && typeof snap.updates === "object" && !Array.isArray(snap.updates) ? snap.updates : null;
    }
    const revRaw = snap.revision;
    if (revRaw !== undefined && revRaw !== null && Number.isFinite(Number(revRaw))) {
      this.hubRevision = Number(revRaw);
    }
    if (this.hasFeature("events")) {
      this.sseUnsupported = false;
    }
    const hasRules = this.hasFeature("context_rules");
    const hasWebhooks = this.hasFeature("webhooks");
    const hasChains = this.hasFeature("chains");
    const hasActivity = this.hasFeature("activity");
    const hasAssignments = this.hasFeature("assignments");
    const hasLeases = this.hasFeature("leases");
    const hasMergeQueue = this.hasFeature("merge_queue");
    const hasCopilot = this.hasFeature("shepherd_copilot");
    const hasRunbooks = this.hasFeature("runbooks");
    const hasRunEvents = this.hasFeature("run_events");

    this.state.runs = Array.isArray(snap.runs) ? snap.runs : [];
    this.state.leases = hasLeases && Array.isArray(snap.leases) ? snap.leases : [];
    this.state.assignments = hasAssignments && Array.isArray(snap.assignments) ? snap.assignments : [];
    this.state.attentionItems = Array.isArray(snap.attention_items) ? snap.attention_items : [];
    this.state.messages = Array.isArray(snap.messages) ? snap.messages : [];
    this.state.questions = Array.isArray(snap.questions) ? snap.questions : [];
    this.state.automations = Array.isArray(snap.automations) ? snap.automations : [];
    this.state.automationRuns = Array.isArray(snap.automation_runs) ? snap.automation_runs : [];
    this.state.contextRules = hasRules && Array.isArray(snap.context_rules) ? snap.context_rules : [];
    this.state.webhooks = hasWebhooks && Array.isArray(snap.webhooks) ? snap.webhooks : [];
    this.state.webhookEvents = hasWebhooks && Array.isArray(snap.webhook_events) ? snap.webhook_events : [];
    this.state.chains = hasChains && Array.isArray(snap.chains) ? snap.chains : [];
    this.state.chainRuns = hasChains && Array.isArray(snap.chain_runs) ? snap.chain_runs : [];
    this.state.copilotProposals = hasCopilot && Array.isArray(snap.copilot_proposals) ? snap.copilot_proposals : [];
    this.state.notes = Array.isArray(snap.notes) ? snap.notes : [];
    this.state.teams = Array.isArray(snap.teams) ? snap.teams : [];
    this.state.runbooks = hasRunbooks && Array.isArray(snap.runbooks) ? snap.runbooks : [];
    this.state.runbookRuns = hasRunbooks && Array.isArray(snap.runbook_runs) ? snap.runbook_runs : [];
    this.state.handoffs = Array.isArray(snap.handoffs) ? snap.handoffs : [];
    this.state.mergeQueue = hasMergeQueue && Array.isArray(snap.merge_queue) ? snap.merge_queue : [];
    this.state.runEvents = hasRunEvents && Array.isArray(snap.run_events) ? snap.run_events : [];
    const hubAgents = Array.isArray(snap.agents) ? snap.agents : [];
    if (hubAgents.length > 0) {
      this.state.agentProfiles = hubAgents;
    } else if (!this.state.hasSynced) {
      const res = await this._resolveAgentsFallback(true, myEpoch, overallTimeoutMs, sleepFn);
      if (res.stale) return { stale: true };
    } else {
      this.state.agentProfiles = [];
    }
    const rawStates = Array.isArray(snap.agent_state) ? snap.agent_state : [];
    if (!this._fullAgentStates) this._fullAgentStates = new Map();
    this.state.agentStates = rawStates.map((s) => {
      if (s && s.summarized && typeof s.memory_md !== "string") {
        const cached = this._fullAgentStates.get(`${s.scope || "global"}::${s.agent}`);
        if (cached && (cached.updated_at || "") === (s.updated_at || "")) {
          return cached;
        }
      }
      return s;
    });
    this.state.hubSettings = snap.settings ?? null;
    this.state.hubIdentityVersion = snap.identity_version ?? null;
    this.state.hubCapabilities = Array.isArray(snap.capabilities) ? snap.capabilities : [];
    this.state.terminalActivity = hasActivity && snap.activity && typeof snap.activity === "object" && !Array.isArray(snap.activity) ? snap.activity : {};
    this.state.terminalUsage = {};
    if (snap.terminal_usage && typeof snap.terminal_usage === "object" && !Array.isArray(snap.terminal_usage)) {
      for (const [k, v] of Object.entries(snap.terminal_usage)) {
        if (k !== "__proto__" && k !== "constructor" && k !== "prototype" && v && typeof v === "object" && !Array.isArray(v)) this.state.terminalUsage[k] = v;
      }
    }
    this._stateSyncSeq += 1;
    reconcilePendingOverlays(this, HUB_ENTITY_TYPES);
    return { stale: false };
  },

  _recordHubSuccess() {
    this._hubFailStreak = 0;
    this._hasSyncedHub = true;
    this.lastTransientHubError = "";
    recordServiceTransition("team-hub", this.state.hubOnline, true);
    this.state.hubOnline = true;
  },

  _recordHubFailure(errMsg, { immediate = false } = {}) {
    this._hubFailStreak = (this._hubFailStreak || 0) + 1;
    const shouldGoOffline = immediate || !this._hasSyncedHub || this._hubFailStreak >= 2;
    if (shouldGoOffline) {
      recordServiceTransition("team-hub", this.state.hubOnline, false, errMsg);
      this.hubEtag = null;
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

  async refreshHubSnapshot(opts = {}) {
    if (checking()) return { changed: false, state: this.snapshot() };
    const now = Date.now();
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
      const maxLoops = 4;
      for (let pass = 0; pass < maxLoops; pass += 1) {
        if (this.inFlight) {
          await this.inFlight.catch(() => null);
          if (myEpoch !== this.snapshotEpoch) {
            return { changed: anyChanged, state: this.snapshot(), stale: true };
          }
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
          return { changed: false, state: this.snapshot(), skipped: true };
        }

        await withTimeout(this.loadConfig(false), overallTimeoutMs, "loadConfig", sleepFn);
        if (myEpoch !== this.snapshotEpoch) {
          return { changed: anyChanged, state: this.snapshot(), stale: true };
        }

        const currentHubUrl = this.hubUrl("");
        if (this.hubEtagHubUrl !== currentHubUrl || !this.state.hubOnline) {
          this.hubEtag = null;
          this.hubEtagHubUrl = currentHubUrl;
        }

        const prevHubOnline = this.state.hubOnline;
        let wasNotModified = false;
        let hubErrorMsg = "";
        try {
          const snap = await this.fetchSnapshot(reqOpts);
          if (myEpoch !== this.snapshotEpoch) {
            return { changed: anyChanged, state: this.snapshot(), stale: true };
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
            if (applied.stale || myEpoch !== this.snapshotEpoch) {
              return { changed: anyChanged, state: this.snapshot(), stale: true };
            }
            this.hubEtag = snap?.etag || null;
          }
          this._recordHubSuccess();
        } catch (err) {
          const is404 = err?.status === 404;
          hubErrorMsg = is404
            ? "GET /snapshot returned 404 (hub out of date -- upgrade team-hub)"
            : (err?.message || "snapshot fetch failed");
          this._recordHubFailure(hubErrorMsg, { immediate: is404 });
        }

        const skipDigest = wasNotModified && prevHubOnline === this.state.hubOnline && this.state.hasSynced;
        this.state.hasSynced = true;
        this._syncConnectivityReason(this.state.hubOnline ? "" : hubErrorMsg, null);
        if (!skipDigest) {
          reconcilePendingOverlays(this, HUB_ENTITY_TYPES);
          const digest = this.computeDigest();
          const changed = digest !== this.lastDigest;
          this.lastDigest = digest;
          if (changed) {
            this._stateSyncSeq += 1;
            anyChanged = true;
          }
        }

        const nextPending = this._pendingSseRevision;
        if (
          hubErrorMsg ||
          nextPending === null ||
          nextPending === undefined ||
          (this.hubRevision !== null && this.hubRevision !== undefined && Number(nextPending) <= Number(this.hubRevision))
        ) {
          break;
        }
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
    this._sseDebounceTimer = streamCx.timer.after(waitMs, (timerCx) => {
      this._sseDebounceTimer = null;
      const pendingRev = this._sseDebouncedRevision;
      this._sseDebouncedRevision = null;
      if (pendingRev === null || pendingRev === undefined) return;
      this._triggerSseSnapshotRefresh(timerCx || streamCx, pendingRev, onChange);
    });
  },

  _scheduleSseReconnect(cx, onChange) {
    if (checking() || this._sseStopped || this.sseUnsupported) return;
    if (this.sseReconnectTimer || !cx?.timer?.after) return;
    const idx = Math.min(this.sseReconnectAttempt || 0, SSE_BACKOFF_MS.length - 1);
    const delayMs = SSE_BACKOFF_MS[idx];
    this.sseReconnectAttempt = (this.sseReconnectAttempt || 0) + 1;
    this._sseReconnectDueAt = Date.now() + delayMs;
    recordDiagEvent({ level: "warn", event: "sse_reconnect", target: this.sseHubUrl || "/events", attempt: this.sseReconnectAttempt, detail: `retry in ${delayMs}ms` });
    this.sseReconnectTimer = cx.timer.after(delayMs, (timerCx) => {
      this.sseReconnectTimer = null;
      this._sseReconnectDueAt = 0;
      this.startEventStream(timerCx, { onChange });
    });
  },

  ensureEventStream(cx, opts = {}) {
    if (checking() || this._sseStopped || this.sseUnsupported) return;
    if (!this.hasFeature("events") || !this.hubToken || this.sseInFlight) return;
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
    if (this.sseInFlight) return this.sseInFlight;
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

    const runStream = async (streamCx) => {
      const sleepFn = typeof opts?.sleep === "function" ? opts.sleep : makeSleepFn(streamCx);
      let result = { reason: "error" };
      try {
        await this.loadConfig(false);
        if (!this.hubToken || this._sseStopped) {
          return { reason: "stopped" };
        }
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
        if (this._sseSignal === signal) {
          this._sseSignal = null;
          this.sseConnected = false;
          this.sseInFlight = null;
        }
      }

      if (result.reason === "not_found" || result.reason === "unsupported") {
        this.sseUnsupported = true;
      } else if (
        result.reason !== "aborted" && result.reason !== "checking" && result.reason !== "stopped" && !this._sseStopped
      ) {
        this._scheduleSseReconnect(streamCx, onChange);
      }
      return result;
    };

    if (opts?.inline || !cx?.spawn) {
      const p = runStream(cx);
      this.sseInFlight = p;
      return p;
    }

    const p = cx.spawn((asyncCx) => runStream(asyncCx));
    this.sseInFlight = p;
    return p;
  },

  async _applyRefreshAllResults(results, { myEpoch, overallTimeoutMs, sleepFn }) {
    const [beadsRes, readyRes, memoriesRes, bdContextRes, snapshotRes] = results;
    const bdErrors = [];
    applyBeadRefreshResult(this, beadsRes, readyRes, bdErrors);

    if (memoriesRes.status === "fulfilled") {
      this.state.memories = Array.isArray(memoriesRes.value?.items) ? memoriesRes.value.items : [];
    } else {
      bdErrors.push(memoriesRes.reason?.message || "memories fetch failed");
    }

    if (bdContextRes.status === "fulfilled") {
      this.state.bdContext = bdContextRes.value || null;
    } else {
      if (!this._hasSyncedBd) this.state.bdContext = null;
      bdErrors.push(bdContextRes.reason?.message || "bd context fetch failed");
    }

    const hubErrors = [];
    let hub404 = false;
    if (snapshotRes.status === "fulfilled") {
      const snap = snapshotRes.value;
      if (snap?.notModified) {
        if (snap.etag) this.hubEtag = snap.etag;
      } else {
        const applied = await this.applyHubSnapshot(snap?.data, { myEpoch, overallTimeoutMs, sleepFn });
        if (applied.stale) return { stale: true };
        this.hubEtag = snap?.etag || null;
      }
    } else if (snapshotRes.reason?.status === 404) {
      hub404 = true;
      hubErrors.push("GET /snapshot returned 404 (hub out of date -- upgrade team-hub)");
    } else {
      hubErrors.push(snapshotRes.reason?.message || "snapshot fetch failed");
    }

    if (bdErrors.length === 0) this._recordBdSuccess();
    else this._recordBdFailure(bdErrors[0]);

    if (hubErrors.length === 0) this._recordHubSuccess();
    else this._recordHubFailure(hubErrors[0], { immediate: hub404 });

    this.state.hasSynced = true;
    this._syncConnectivityReason(
      this.state.hubOnline ? "" : hubErrors[0],
      this.state.bdOnline ? "" : bdErrors[0],
    );
    reconcilePendingOverlays(this);
    return { stale: false };
  },

  async refreshAll(force = false, opts = {}) {
    const now = Date.now();
    if (this.inFlight) {
      const ageMs = now - (this.inFlightStartedAt || 0);
      const activeTimeoutMs = Number(this.inFlightTimeoutMs) > 0
        ? Number(this.inFlightTimeoutMs)
        : REFRESH_OVERALL_TIMEOUT_MS;
      const shouldEvict = ageMs >= activeTimeoutMs || (force && ageMs >= REFRESH_FORCE_EVICT_MS);
      if (!shouldEvict) return this.inFlight;
      this.refreshEpoch = (this.refreshEpoch || 0) + 1;
      this.inFlight = null;
      this.inFlightTimeoutMs = 0;
    }
    const wantsClosed = Boolean(opts?.includeClosed || this._beadCache?.wantClosed);
    if (!force && !wantsClosed && this.state.hasSynced && now - this.lastFetchAt < 1000) {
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
        if (this.hubEtagHubUrl !== currentHubUrl || !this.state.hubOnline) {
          this.hubEtag = null;
          this.hubEtagHubUrl = currentHubUrl;
        }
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
          taskWithTimeout(
            fetchTieredBeads(this, {
              force: Boolean(force),
              includeClosed: Boolean(opts?.includeClosed),
              options: beadReqOpts,
            }),
            "fetchTieredBeads",
          ),
          taskWithTimeout(this.fetchAllReadyBeads(beadReqOpts), "fetchAllReadyBeads"),
          taskWithTimeout(this.bdRequest("GET", "/v0/beads/memories", { opts: reqOpts }), "fetchMemories"),
          taskWithTimeout(this.fetchBdContext(Boolean(force), reqOpts), "fetchBdContext"),
          taskWithTimeout(this.fetchSnapshot(reqOpts), "fetchSnapshot"),
          taskWithTimeout(
            this.discoverIdentity(refreshIdentity, {
              ...reqOpts,
              maxAgeMs: refreshIdentity ? 0 : identityMaxAgeMs,
              throwOnError: false,
            }),
            "discoverIdentity",
          ),
        ];
        results = await Promise.allSettled(tasks);
      } catch (err) {
        if (myEpoch !== this.refreshEpoch) return { changed: false, state: this.snapshot(), stale: true, epoch: myEpoch };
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
        const digest = this.computeDigest();
        const changed = digest !== this.lastDigest;
        this.lastDigest = digest;
        if (changed) this._stateSyncSeq += 1;
        return { changed, state: this.snapshot(), error: reason, epoch: myEpoch };
      }
      if (myEpoch !== this.refreshEpoch) return { changed: false, state: this.snapshot(), stale: true, epoch: myEpoch };

      const applied = await this._applyRefreshAllResults(results, { myEpoch, overallTimeoutMs, sleepFn });
      if (applied.stale) return { changed: false, state: this.snapshot(), stale: true, epoch: myEpoch };

      const digest = this.computeDigest();
      const changed = digest !== this.lastDigest;
      this.lastDigest = digest;
      if (changed) this._stateSyncSeq += 1;
      return { changed, state: this.snapshot(), epoch: myEpoch };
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
