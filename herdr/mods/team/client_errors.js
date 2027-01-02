// Error classification and backoff helpers for local runtime faults (e.g., QuickJS OOM).

export const LOCAL_ERROR_BACKOFF_MS = Object.freeze([30000, 60000, 120000, 300000]);

const OOM_RE = /out of memory/i;
const NETWORK_TYPE_ERROR_RE = /failed to fetch|fetch failed|networkerror|network error|load failed|connection refused|dns|econn/i;

function getErrorMessage(err) {
  if (typeof err === "string") return err;
  return typeof err?.message === "string" ? err.message : "";
}

export function isRemoteHttpError(err) {
  if (!err || typeof err !== "object") return false;
  if (err.isHttpError === true) return true;
  const status = Number(err.status);
  return Number.isFinite(status) && status >= 400 && err.code !== "invalid_json";
}

export function isOutOfMemoryError(err) {
  if (err === null || err === undefined) return false;
  if (isRemoteHttpError(err)) return false;
  if (err instanceof RangeError) return true;
  if (typeof err === "object" && (err.name === "RangeError" || err.name === "InternalError")) {
    return true;
  }
  return OOM_RE.test(getErrorMessage(err));
}

export function isLocalRuntimeError(err) {
  if (isRemoteHttpError(err)) return false;
  if (isOutOfMemoryError(err)) return true;
  if (!err || typeof err !== "object") return false;
  const name = err.name;
  if (err instanceof TypeError || name === "TypeError") {
    return !NETWORK_TYPE_ERROR_RE.test(getErrorMessage(err));
  }
  if (
    err instanceof SyntaxError ||
    err instanceof ReferenceError ||
    name === "SyntaxError" ||
    name === "ReferenceError"
  ) {
    return true;
  }
  return err.code === "invalid_json";
}

export function computeLocalErrorBackoffMs(streak) {
  const idx = Math.min(
    Math.max(0, Math.floor(Number(streak) || 1) - 1),
    LOCAL_ERROR_BACKOFF_MS.length - 1,
  );
  return LOCAL_ERROR_BACKOFF_MS[idx];
}
