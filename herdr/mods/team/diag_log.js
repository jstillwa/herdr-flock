// Bounded local JSONL diagnostic logger for the Herdr Team Desktop mod.

import { home, readTextFile, writeTextFile, checking } from "herdr";

export const MAX_MEMORY_DIAG_ENTRIES = 500;
export const MAX_DISK_DIAG_LINES = 500;
export const MAX_DISK_DIAG_BYTES = 262144;
export const SLOW_FETCH_MS = 3000;
export const SLOW_CLI_MS = 5000;
export const SLOW_HC_MS = 3000;

const MAX_DETAIL_CHARS = 400;
const BEARER_RE = /\b(Bearer)\s+[A-Za-z0-9._~+/=-]{6,}/gi;
const SECRET_KV_RE =
  /\b(authorization|auth[_-]?token|hub[_-]?token|bd[_-]?token|api[_-]?key|token|secret|password)((?:\\?["'])?\s*[:=]\s*)(\\"(?:\\\\\\\\|\\\\\\"|\\\\[^"\\]|\\(?!["\\])|[^"\\])*(?:\\"|(?=$))|"(?:\\.|[^"\\])*(?:"|(?=$))|'(?:\\.|[^'\\])*(?:'|(?=$))|[^\s,;}\]]+)/gi;
const EMBEDDED_URL_RE = /https?:\/\/[^\s"'<>()[\]\\]+/gi;
const KNOWN_WEBHOOK_HOST_RE =
  /(?:^|\.)(?:hooks\.slack(?:-gov)?\.com|hooks\.zapier\.com|webhook\.office\.com|outlook\.office(?:365)?\.com)$/i;
const KNOWN_WEBHOOK_PATH_RE =
  /^\/(?:services\/[A-Za-z0-9_-]+\/[A-Za-z0-9_-]+\/[^/?#\s]+|api\/(?:v\d+\/)?webhooks\/[^/?#\s]+(?:\/[^/?#\s]+)?|webhook\/[^/?#\s]+|v1\/spaces\/[^/?#\s]+\/messages)/i;
const CTRL_WS_RE = /[\x00-\x1f\x7f]+/g;
const TIMEOUT_MSG_RE = /\b(?:timed out|timeout|etimedout)\b/i;

const memoryEntries = [];
let pendingEntries = [];
let flushInFlight = null;
let flushing = false;

export function getClientDiagLogPath() {
  const h = String(home() || "").replace(/[\\/]+$/, "");
  if (!h) return "";
  return `${h}/.local/state/herdr-team/client.log.jsonl`;
}

export function isTimeoutErrorMessage(raw) {
  return TIMEOUT_MSG_RE.test(String(raw || ""));
}

function isKnownWebhookTarget(hostPort, path) {
  const cleanHost = String(hostPort || "")
    .trim()
    .toLowerCase()
    .replace(/^\[([^\]]+)\](?::\d+)?$/, "$1")
    .replace(/:\d+$/, "");
  if (cleanHost && KNOWN_WEBHOOK_HOST_RE.test(cleanHost)) {
    return Boolean(path && path !== "/");
  }
  return KNOWN_WEBHOOK_PATH_RE.test(String(path || ""));
}

function formatSanitizedUrl(raw, { redactPath = false } = {}) {
  const text = String(raw || "").trim();
  if (!text) return "";
  const match = text.match(/^(https?:\/\/)(?:[^/@\s]+@)?([^/?#\s]+)([^?#\s]*)/i);
  if (match) {
    const scheme = match[1];
    const host = match[2];
    const path = match[3] || "/";
    const safePath = (redactPath || isKnownWebhookTarget(host, path)) && path !== "/"
      ? "/[REDACTED_PATH]"
      : path;
    return `${scheme}${host}${safePath}`;
  }
  const clean = text.split("#", 1)[0].split("?", 1)[0];
  if (clean.startsWith("/") && (redactPath || KNOWN_WEBHOOK_PATH_RE.test(clean)) && clean !== "/") {
    return "/[REDACTED_PATH]";
  }
  return clean;
}

function redactSecretKv(_match, key, sep, val) {
  if (val.startsWith('\\"')) return `${key}${sep}\\"[REDACTED]\\"`;
  if (val.startsWith('"')) return `${key}${sep}"[REDACTED]"`;
  if (val.startsWith("'")) return `${key}${sep}'[REDACTED]'`;
  return `${key}${sep}[REDACTED]`;
}

export function sanitizeDiagText(raw, maxLen = MAX_DETAIL_CHARS) {
  let text = String(raw ?? "");
  if (!text) return "";
  text = text.replace(EMBEDDED_URL_RE, (m) => formatSanitizedUrl(m));
  text = text.replace(BEARER_RE, "$1 [REDACTED]");
  text = text.replace(SECRET_KV_RE, redactSecretKv);
  text = text.replace(CTRL_WS_RE, " ").trim();
  if (maxLen > 3 && text.length > maxLen) {
    return `${text.slice(0, maxLen - 3).trimEnd()}...`;
  }
  return text.slice(0, maxLen);
}

export function sanitizeDiagUrl(raw, opts = {}) {
  const clean = formatSanitizedUrl(raw, opts);
  if (!clean) return "";
  return sanitizeDiagText(clean, 240);
}

function firstNonFlag(tokens, skipValueFlags = null) {
  for (let i = 0; i < tokens.length; i += 1) {
    const tok = String(tokens[i] || "");
    if (!tok) continue;
    if (skipValueFlags && skipValueFlags.has(tok)) {
      i += 1;
      continue;
    }
    if (tok.startsWith("-")) continue;
    return tok;
  }
  return "";
}

export function describeCommandArgs(prog, args) {
  const cleanProg = String(prog || "").trim() || "cmd";
  const arr = Array.isArray(args) ? args.map((x) => String(x ?? "")) : [];
  if (arr.length === 0) return cleanProg;
  if (cleanProg === "hc") {
    const sub = firstNonFlag(arr);
    if (!sub) return "hc";
    if (sub === "exec") {
      const sep = arr.indexOf("--");
      if (sep >= 0 && sep + 1 < arr.length) {
        return `hc exec (${describeCommandArgs(arr[sep + 1], arr.slice(sep + 2))})`;
      }
      return "hc exec";
    }
    if (sub === "machine" || sub === "server") {
      const idx = arr.indexOf(sub);
      const sub2 = firstNonFlag(arr.slice(idx + 1));
      return sub2 ? `hc ${sub} ${sub2}` : `hc ${sub}`;
    }
    return `hc ${sub}`;
  }
  if (cleanProg === "team") {
    const sub = firstNonFlag(arr);
    if (!sub) return "team";
    if (sub === "teams" || sub === "messages" || sub === "beads" || sub === "agents" || sub === "runbooks" || sub === "config") {
      const idx = arr.indexOf(sub);
      const sub2 = firstNonFlag(arr.slice(idx + 1));
      return sub2 ? `team ${sub} ${sub2}` : `team ${sub}`;
    }
    return `team ${sub}`;
  }
  if (cleanProg === "git") {
    const sub = firstNonFlag(arr, new Set(["-C", "-c"]));
    return sub ? `git ${sub}` : "git";
  }
  return cleanProg;
}

function normalizeLevel(raw) {
  const clean = String(raw || "info").trim().toLowerCase();
  if (clean === "error" || clean === "err" || clean === "critical") return "error";
  if (clean === "warn" || clean === "warning") return "warn";
  if (clean === "debug") return "debug";
  return "info";
}

export function recordDiagEvent(entry = {}) {
  if (checking()) return null;
  const rec = {
    ts: entry.ts || new Date().toISOString(),
    source: "client",
    level: normalizeLevel(entry.level),
    event: sanitizeDiagText(entry.event || "log", 64),
  };
  if (entry.method) rec.method = sanitizeDiagText(String(entry.method).toUpperCase(), 16);
  if (entry.target) {
    const rawTarget = String(entry.target);
    rec.target = rawTarget.includes("://") || rawTarget.startsWith("/")
      ? sanitizeDiagUrl(rawTarget)
      : sanitizeDiagText(rawTarget, 240);
  }
  if (entry.status !== undefined && entry.status !== null && Number.isFinite(Number(entry.status))) {
    rec.status = Number(entry.status);
  }
  if (entry.duration_ms !== undefined && entry.duration_ms !== null && Number.isFinite(Number(entry.duration_ms))) {
    rec.duration_ms = Math.round(Number(entry.duration_ms) * 10) / 10;
  }
  if (entry.timeout_ms !== undefined && entry.timeout_ms !== null && Number.isFinite(Number(entry.timeout_ms))) {
    rec.timeout_ms = Math.round(Number(entry.timeout_ms));
  }
  if (entry.command) rec.command = sanitizeDiagText(entry.command, 120);
  if (entry.attempt !== undefined && entry.attempt !== null && Number.isFinite(Number(entry.attempt))) {
    rec.attempt = Number(entry.attempt);
  }
  if (entry.error) rec.error = sanitizeDiagText(entry.error, 80);
  if (entry.detail) rec.detail = sanitizeDiagText(entry.detail, MAX_DETAIL_CHARS);

  memoryEntries.push(rec);
  if (memoryEntries.length > MAX_MEMORY_DIAG_ENTRIES) {
    memoryEntries.splice(0, memoryEntries.length - MAX_MEMORY_DIAG_ENTRIES);
  }
  pendingEntries.push(rec);
  if (pendingEntries.length > MAX_MEMORY_DIAG_ENTRIES) {
    pendingEntries.splice(0, pendingEntries.length - MAX_MEMORY_DIAG_ENTRIES);
  }
  return rec;
}

export function recordServiceTransition(service, wasOnline, isOnline, detail = "") {
  if (wasOnline === isOnline) return null;
  return recordDiagEvent({
    level: isOnline ? "info" : "error",
    event: isOnline ? "service_online" : "service_offline",
    target: service,
    detail: isOnline ? "recovered" : detail,
  });
}

export function hasPendingDiagEvents() {
  return pendingEntries.length > 0;
}

export function getRecentDiagEvents(limit = 100) {
  const n = Math.max(0, Number(limit) || 0);
  if (n === 0 || n >= memoryEntries.length) return memoryEntries.slice();
  return memoryEntries.slice(-n);
}

function mergeJsonlBounded(prevText, newLines) {
  const existing = prevText ? String(prevText).split(/\r?\n/).filter((l) => l.trim().length > 0) : [];
  let combined = existing.concat(newLines);
  if (combined.length > MAX_DISK_DIAG_LINES) {
    combined = combined.slice(-MAX_DISK_DIAG_LINES);
  }
  let text = combined.length > 0 ? `${combined.join("\n")}\n` : "";
  while (text.length > MAX_DISK_DIAG_BYTES && combined.length > 1) {
    combined.shift();
    text = `${combined.join("\n")}\n`;
  }
  return text;
}

async function writeMergedBatch(logPath, lines) {
  const prev = (await readTextFile(logPath).catch(() => null)) ?? null;
  const nextText = mergeJsonlBounded(prev, lines);
  if (nextText === (prev ?? "")) return true;
  try {
    await writeTextFile(logPath, nextText, prev);
    return true;
  } catch {
    const prev2 = (await readTextFile(logPath).catch(() => null)) ?? null;
    const nextText2 = mergeJsonlBounded(prev2, lines);
    if (nextText2 === (prev2 ?? "")) return true;
    await writeTextFile(logPath, nextText2, prev2);
    return true;
  }
}

export async function flushDiagLog(opts = {}) {
  if (checking()) return { flushed: 0, skipped: true };
  if (pendingEntries.length === 0) return { flushed: 0, skipped: false };
  if (flushInFlight) return flushInFlight;

  const logPath = opts?.path || getClientDiagLogPath();
  if (!logPath) return { flushed: 0, skipped: true };

  const run = (async () => {
    flushing = true;
    let totalFlushed = 0;
    try {
      while (pendingEntries.length > 0) {
        const batch = pendingEntries;
        pendingEntries = [];
        const lines = batch.map((rec) => JSON.stringify(rec));
        try {
          await writeMergedBatch(logPath, lines);
          totalFlushed += batch.length;
        } catch {
          // Best-effort: avoid infinite growth or blocking the UI if disk is unavailable.
          break;
        }
      }
      return { flushed: totalFlushed, skipped: false };
    } finally {
      flushing = false;
      flushInFlight = null;
    }
  })();

  flushInFlight = run;
  return run;
}

export function maybeFlushDiagLog(cx) {
  if (checking() || flushing || pendingEntries.length === 0) return false;
  if (cx && typeof cx.spawn === "function") {
    cx.spawn(async () => {
      await flushDiagLog().catch(() => null);
    });
    return true;
  }
  void flushDiagLog().catch(() => null);
  return true;
}

export function _resetDiagLogForTests() {
  memoryEntries.length = 0;
  pendingEntries = [];
  flushInFlight = null;
  flushing = false;
}
