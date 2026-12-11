// Shared memoized timestamp parser and time/duration formatters for the Herdr Team mod.

const _tsParseCache = new Map();
const TS_PARSE_CACHE_MAX = 2048;

export function parseTsMs(ts) {
  if (typeof ts === "number" && Number.isFinite(ts)) return ts;
  if (!ts) return null;
  const key = String(ts).trim();
  if (!key) return null;
  const cached = _tsParseCache.get(key);
  if (cached !== undefined) return cached;
  if (globalThis.__HERDR_PERF_COUNTERS__) {
    globalThis.__HERDR_PERF_COUNTERS__.parseTsMsCacheMiss =
      (globalThis.__HERDR_PERF_COUNTERS__.parseTsMsCacheMiss || 0) + 1;
  }
  const parsed = Date.parse(key);
  const res = Number.isFinite(parsed) ? parsed : null;
  if (_tsParseCache.size >= TS_PARSE_CACHE_MAX) _tsParseCache.clear();
  _tsParseCache.set(key, res);
  return res;
}

export function formatShortTime(iso) {
  if (!iso) return "";
  const s = String(iso);
  return s.slice(0, 19).replace("T", " ");
}

const MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

export function formatClockHM(iso, nowMs = Date.now()) {
  const ts = parseTsMs(iso);
  if (ts === null) return "";
  const d = new Date(ts);
  const now = new Date(nowMs);
  const sameDay =
    d.getFullYear() === now.getFullYear() &&
    d.getMonth() === now.getMonth() &&
    d.getDate() === now.getDate();
  if (!sameDay) {
    return `${MONTH_NAMES[d.getMonth()]} ${d.getDate()}`;
  }
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return `${hh}:${mm}`;
}

export function formatLocalDateTime(iso) {
  const ts = parseTsMs(iso);
  if (ts === null) return String(iso || "").trim();
  const d = new Date(ts);
  const pad2 = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
}

export function formatDurationMs(deltaMs) {
  const sec = Math.max(0, Math.floor(deltaMs / 1000));
  if (sec < 60) return `${sec}s`;
  const min = Math.floor(sec / 60);
  const remSec = sec % 60;
  if (min < 60) return `${min}m ${remSec}s`;
  const hr = Math.floor(min / 60);
  const remMin = min % 60;
  return `${hr}h ${remMin}m`;
}

export function formatDuration(startedAt, endedAt = null, nowMs = Date.now()) {
  if (!startedAt) return "";
  const startMs = parseTsMs(startedAt);
  if (startMs === null) return "";
  const endMs = endedAt ? parseTsMs(endedAt) : nowMs;
  if (endMs === null) return "";
  return formatDurationMs(endMs - startMs);
}

export function formatCompactRuntime(runtimeSec) {
  if (runtimeSec === null || runtimeSec === undefined || !Number.isFinite(runtimeSec)) {
    return "";
  }
  const sec = Math.max(0, Math.floor(runtimeSec));
  if (sec < 60) return `${sec}s`;
  const min = Math.floor(sec / 60);
  if (min < 60) return `${min}m`;
  const hr = Math.floor(min / 60);
  const remMin = min % 60;
  return remMin > 0 ? `${hr}h${remMin}m` : `${hr}h`;
}

export function formatFullRuntime(runtimeSec) {
  if (runtimeSec === null || runtimeSec === undefined || !Number.isFinite(runtimeSec)) {
    return "";
  }
  return formatDurationMs(Math.max(0, Math.floor(runtimeSec)) * 1000);
}

export function formatAttentionAge(tsMs, nowMs = Date.now()) {
  if (!Number.isFinite(tsMs) || tsMs <= 0) return "";
  const sec = Math.max(0, Math.floor((nowMs - tsMs) / 1000));
  if (sec < 60) return "<1m";
  const min = Math.floor(sec / 60);
  if (min < 60) return `${min}m`;
  const hr = Math.floor(min / 60);
  if (hr < 24) return `${hr}h`;
  const day = Math.floor(hr / 24);
  return `${day}d`;
}

export function formatRelativeAge(iso, nowMs = Date.now()) {
  const raw = String(iso || "").trim();
  if (!raw) return "";
  const ts = parseTsMs(raw);
  if (ts === null) return "";
  const sec = Math.max(0, Math.floor((nowMs - ts) / 1000));
  if (sec < 10) return "just now";
  if (sec < 60) return `${sec}s ago`;
  const min = Math.floor(sec / 60);
  if (min < 60) return `${min}m ago`;
  const hr = Math.floor(min / 60);
  if (hr < 24) return `${hr}h ago`;
  const days = Math.floor(hr / 24);
  return `${days}d ago`;
}
