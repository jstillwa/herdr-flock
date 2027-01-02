// Local runtime error containment, /usage polling, and refreshAll result application.

import { checking } from "herdr";
import { computeLocalErrorBackoffMs, isLocalRuntimeError } from "./client_errors.js";
import { applyBeadRefreshResult } from "./client_beads.js";
import { reconcilePendingOverlays } from "./client_optimistic.js";
import { recordDiagEvent, sanitizeDiagText } from "./diag_log.js";

const FORBIDDEN_USAGE_KEYS = new Set([
  "__proto__",
  "constructor",
  "prototype",
  "toString",
  "valueOf",
  "hasOwnProperty",
  "__defineGetter__",
  "__defineSetter__",
  "__lookupGetter__",
  "__lookupSetter__",
]);

const ALLOWED_USAGE_FIELDS = [
  "tokens",
  "new_tokens",
  "context_tokens",
  "context_window",
  "context_pct",
  "contextPct",
  "cost_usd",
  "costUsd",
  "compactions",
];

function isValidUsageFieldValue(val) {
  return val === null || (typeof val === "number" && Number.isFinite(val) && val >= 0);
}

export function sanitizeTerminalUsageItems(rawItems) {
  const next = {};
  if (!rawItems || typeof rawItems !== "object" || Array.isArray(rawItems)) {
    return next;
  }
  for (const [k, v] of Object.entries(rawItems)) {
    if (FORBIDDEN_USAGE_KEYS.has(k)) continue;
    if (!v || typeof v !== "object" || Array.isArray(v)) continue;
    const entry = {};
    for (let i = 0; i < ALLOWED_USAGE_FIELDS.length; i += 1) {
      const field = ALLOWED_USAGE_FIELDS[i];
      if (!Object.prototype.hasOwnProperty.call(v, field)) continue;
      const val = v[field];
      if (isValidUsageFieldValue(val)) {
        entry[field] = val;
      }
    }
    next[k] = entry;
  }
  return next;
}

function usageEntriesEqual(a, b) {
  if (a === b) return true;
  if (!a || typeof a !== "object" || Array.isArray(a)) return false;
  if (!b || typeof b !== "object" || Array.isArray(b)) return false;
  for (let i = 0; i < ALLOWED_USAGE_FIELDS.length; i += 1) {
    const field = ALLOWED_USAGE_FIELDS[i];
    const hasA = Object.prototype.hasOwnProperty.call(a, field);
    const hasB = Object.prototype.hasOwnProperty.call(b, field);
    if (hasA !== hasB) return false;
    if (hasA && a[field] !== b[field]) return false;
  }
  return true;
}

function usageMapsEqual(a, b) {
  const prev = a && typeof a === "object" && !Array.isArray(a) ? a : {};
  const next = b && typeof b === "object" && !Array.isArray(b) ? b : {};
  const prevKeys = Object.keys(prev);
  const nextKeys = Object.keys(next);
  if (prevKeys.length !== nextKeys.length) return false;
  for (let i = 0; i < nextKeys.length; i += 1) {
    const k = nextKeys[i];
    if (!Object.prototype.hasOwnProperty.call(prev, k)) return false;
    if (!usageEntriesEqual(prev[k], next[k])) return false;
  }
  return true;
}

export async function applyRefreshAllResults(client, results, { myEpoch, overallTimeoutMs, sleepFn }) {
  let [beadsRes, readyRes, memoriesRes, bdContextRes, snapshotRes] = results;
  if (Array.isArray(results)) results.length = 0;
  const bdErrors = [];
  let bdLocalError = false;
  const beadsLocalErr = beadsRes.status === "rejected" && isLocalRuntimeError(beadsRes.reason);
  const readyLocalErr = readyRes.status === "rejected" && isLocalRuntimeError(readyRes.reason);
  if (beadsLocalErr) {
    client._recordLocalError(beadsRes.reason, "snapshot");
    bdLocalError = true;
  } else if (readyLocalErr) {
    client._recordLocalError(readyRes.reason, "snapshot");
    bdLocalError = true;
  }
  if (!(beadsLocalErr && readyLocalErr)) {
    const prevBeads = client.state.beads;
    const prevReadyIds = client.state.readyIds;
    const tempErrors = beadsLocalErr || readyLocalErr ? [] : bdErrors;
    try {
      applyBeadRefreshResult(
        client,
        beadsLocalErr ? { status: "fulfilled", value: prevBeads } : beadsRes,
        readyLocalErr ? { status: "fulfilled", value: [] } : readyRes,
        tempErrors,
      );
    } catch (err) {
      if (isLocalRuntimeError(err)) {
        if (!bdLocalError) client._recordLocalError(err, "snapshot");
        bdLocalError = true;
      } else {
        bdErrors.push(err?.message || "beads apply failed");
      }
    }
    if (beadsLocalErr && !Array.isArray(prevBeads)) client.state.beads = prevBeads;
    if (readyLocalErr) client.state.readyIds = prevReadyIds;
    if (tempErrors !== bdErrors) {
      for (let i = 0; i < tempErrors.length; i += 1) bdErrors.push(tempErrors[i]);
    }
  }
  beadsRes = null;
  readyRes = null;

  if (memoriesRes.status === "fulfilled") {
    client.state.memories = Array.isArray(memoriesRes.value?.items) ? memoriesRes.value.items : [];
  } else if (isLocalRuntimeError(memoriesRes.reason)) {
    if (!bdLocalError) client._recordLocalError(memoriesRes.reason, "snapshot");
    bdLocalError = true;
  } else {
    bdErrors.push(memoriesRes.reason?.message || "memories fetch failed");
  }
  memoriesRes = null;

  if (bdContextRes.status === "fulfilled") {
    client.state.bdContext = bdContextRes.value || null;
  } else if (isLocalRuntimeError(bdContextRes.reason)) {
    if (!bdLocalError) client._recordLocalError(bdContextRes.reason, "snapshot");
    bdLocalError = true;
  } else {
    if (!client._hasSyncedBd) client.state.bdContext = null;
    bdErrors.push(bdContextRes.reason?.message || "bd context fetch failed");
  }
  bdContextRes = null;

  const hubErrors = [];
  let hub404 = false;
  let hubLocalError = false;
  if (snapshotRes.status === "fulfilled") {
    let snap = snapshotRes.value;
    snapshotRes = null;
    if (snap?.notModified) {
      if (snap.etag) client.hubEtag = snap.etag;
      snap = null;
    } else {
      try {
        const applied = await client.applyHubSnapshot(snap?.data, { myEpoch, overallTimeoutMs, sleepFn });
        if (applied.stale) return { stale: true };
        client.hubEtag = snap?.etag || null;
      } catch (err) {
        if (isLocalRuntimeError(err)) {
          client._recordLocalError(err, "snapshot");
          hubLocalError = true;
        } else {
          hubErrors.push(err?.message || "snapshot apply failed");
        }
      } finally {
        snap = null;
      }
    }
  } else {
    const snapErr = snapshotRes.reason;
    snapshotRes = null;
    if (isLocalRuntimeError(snapErr)) {
      client._recordLocalError(snapErr, "snapshot");
      hubLocalError = true;
    } else if (snapErr?.status === 404) {
      hub404 = true;
      hubErrors.push("GET /snapshot returned 404 (hub out of date -- upgrade team-hub)");
    } else {
      hubErrors.push(snapErr?.message || "snapshot fetch failed");
    }
  }

  if (!bdLocalError) {
    if (bdErrors.length === 0) client._recordBdSuccess();
    else client._recordBdFailure(bdErrors[0]);
  }

  if (!hubLocalError) {
    if (hubErrors.length === 0) client._recordHubSuccess({ clearLocalError: !bdLocalError });
    else client._recordHubFailure(hubErrors[0], { immediate: hub404, clearEtag: hub404 });
  }

  client.state.hasSynced = true;
  client._syncConnectivityReason(
    hubLocalError ? null : (client.state.hubOnline ? "" : hubErrors[0]),
    bdLocalError ? null : (client.state.bdOnline ? "" : bdErrors[0]),
  );
  reconcilePendingOverlays(client);
  return { stale: false };
}

export const teamClientUsageRefreshMethods = {
  _recordLocalError(err, source = "snapshot") {
    this._localErrorStreak = (this._localErrorStreak || 0) + 1;
    this._localErrorSource = source;
    const backoffMs = computeLocalErrorBackoffMs(this._localErrorStreak);
    this._localErrorBackoffUntilMs = Date.now() + backoffMs;
    const msg = sanitizeDiagText(err?.message || err || "local runtime error", 400) || "local runtime error";
    this.state.localError = msg;
    recordDiagEvent({
      level: "error",
      event: "local_runtime_error",
      detail: msg,
      streak: this._localErrorStreak,
      backoff_ms: backoffMs,
    });
    return backoffMs;
  },

  _clearLocalError(source = null) {
    if (source && this._localErrorSource && this._localErrorSource !== source) {
      return;
    }
    this._localErrorStreak = 0;
    this._localErrorBackoffUntilMs = 0;
    this._localErrorSource = "";
    this.state.localError = "";
  },

  async refreshUsage(opts = {}) {
    if (checking()) return { changed: false, skipped: true };
    if (!Array.isArray(this.state.hubFeatures) || !this.hasFeature("usage") || !this.state.hubOnline) {
      return { changed: false, skipped: true };
    }
    if (opts?.force !== true && Date.now() < (this._localErrorBackoffUntilMs || 0)) {
      return { changed: false, skipped: true };
    }
    if (this._usageInFlight) return this._usageInFlight;

    const currentHubUrl = this.hubUrl("");
    if (this.usageEtagHubUrl !== currentHubUrl) {
      this.usageEtag = null;
      this.usageEtagHubUrl = currentHubUrl;
    }

    const reqOpts = {
      _fromPoll: true,
      ...(typeof opts?.sleep === "function" ? { sleep: opts.sleep } : {}),
      ...(Number(opts?.timeoutMs) > 0 ? { timeoutMs: Number(opts.timeoutMs) } : {}),
      ...(typeof opts?.shouldRetry === "function" ? { shouldRetry: opts.shouldRetry } : {}),
    };

    const runPromise = (async () => {
      try {
        const res = await this.fetchUsage(reqOpts);
        if (this.hubUrl("") !== currentHubUrl) {
          return { changed: false, stale: true };
        }
        this._lastUsageRefreshMs = Date.now();
        if (res?.notModified) {
          if (res.etag) this.usageEtag = res.etag;
          this._clearLocalError("usage");
          return { changed: false, notModified: true };
        }
        const nextUsage = sanitizeTerminalUsageItems(res?.data?.items);
        const changed = !usageMapsEqual(this.state.terminalUsage, nextUsage);
        this.usageEtag = res?.etag || null;
        this._clearLocalError("usage");
        if (changed) {
          this.state.terminalUsage = nextUsage;
          this._stateSyncSeq = (this._stateSyncSeq || 0) + 1;
          return { changed: true };
        }
        return { changed: false };
      } catch (err) {
        if (this.hubUrl("") !== currentHubUrl) {
          return { changed: false, stale: true };
        }
        this._lastUsageRefreshMs = Date.now();
        const msg = sanitizeDiagText(err?.message || err || "usage fetch failed", 400) || "usage fetch failed";
        if (isLocalRuntimeError(err)) {
          this._recordLocalError(err, "usage");
        }
        return { changed: false, error: msg };
      }
    })();

    this._usageInFlight = runPromise;
    try {
      return await runPromise;
    } finally {
      this._usageInFlight = null;
    }
  },
};
