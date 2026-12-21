// Safe remote file read, edit/write, directory listing, and chunked binary-safe transfers.

import { appHome, checking, exec, hc, writeTextFile } from "herdr";
import { basenamePosix, joinPosix, validateRemoteMachine } from "./paths.js";

// 4 MiB chunks stay strictly below hc's 8 MiB (8388608 B) exec stdout/stdin ceiling.
export const CHUNK_SIZE = 4 * 1024 * 1024;
export const MAX_EDIT_TEXT_BYTES = 2 * 1024 * 1024;
export const MAX_HC_FILE_BYTES = 8 * 1024 * 1024;
export const INLINE_EDIT_CHAR_LIMIT = 16000;

export const REMOTE_STAT_SH = [
  't="$1"',
  'with_hash="${2:-0}"',
  'case "$t" in "~") t="$HOME" ;; "~/"*) t="$HOME/${t#~/}" ;; esac',
  'printf "PATH\\t%s\\0" "$t"',
  'if [ -d "$t" ]; then printf "STATUS\\tdir\\0"; exit 0; fi',
  'if [ ! -e "$t" ]; then printf "STATUS\\tmissing\\0"; exit 0; fi',
  'if [ ! -f "$t" ]; then printf "STATUS\\tother\\0"; exit 0; fi',
  'sz="$(stat -L -c %s -- "$t" 2>/dev/null || stat -L -f %z -- "$t" 2>/dev/null || wc -c < "$t" | tr -d "[:space:]")"',
  'printf "STATUS\\tfile\\0SIZE\\t%s\\0" "$sz"',
  'if [ "$with_hash" = "1" ]; then',
  '  if command -v sha256sum >/dev/null 2>&1; then',
  '    h="$(sha256sum -- "$t" | awk \'{sub(/^\\\\/, ""); print $1}\')"',
  '  elif command -v shasum >/dev/null 2>&1; then',
  '    h="$(shasum -a 256 -- "$t" | awk \'{sub(/^\\\\/, ""); print $1}\')"',
  '  elif command -v openssl >/dev/null 2>&1; then',
  '    h="$(openssl dgst -sha256 -r -- "$t" | awk \'{sub(/^\\\\/, ""); print $1}\')"',
  "  else",
  '    h=""',
  "  fi",
  '  printf "SHA256\\t%s\\0" "$h"',
  "fi",
  "exit 0",
].join("\n");

export const REMOTE_LIST_DIR_SH = [
  't="$1"',
  'case "$t" in "~") t="$HOME" ;; "~/"*) t="$HOME/${t#~/}" ;; esac',
  'if [ ! -d "$t" ]; then echo "Not a directory" >&2; exit 2; fi',
  'cd -- "$t" 2>/dev/null || exit 1',
  'cwd="$(pwd -P 2>/dev/null || pwd)"',
  'printf "CWD\\t%s\\0" "$cwd"',
  "n=0",
  "for p in .[!.]* ..?* *; do",
  '  case "$p" in .|..) continue ;; esac',
  '  [ -e "$p" ] || [ -L "$p" ] || continue',
  '  if [ -d "$p" ]; then k="D"; else k="F"; fi',
  '  printf "%s\\t%s\\0" "$k" "$p"',
  "  n=$((n + 1))",
  '  if [ "$n" -ge 300 ]; then break; fi',
  "done",
  "exit 0",
].join("\n");

const LOCAL_FIND_HC =
  'HC="$(command -v hc 2>/dev/null || true)"; [ -n "$HC" ] || HC="$HOME/.local/bin/hc"; [ -x "$HC" ] || { echo "hc executable not found" >&2; exit 127; }';

export const LOCAL_DL_INIT_SH = [
  'dest="$1"',
  'mkdir -p -- "$(dirname -- "$dest")" || exit 1',
  'mktemp -- "${dest}.part.XXXXXX"',
].join("\n");

export const LOCAL_DL_CHUNK_SH = [
  LOCAL_FIND_HC,
  'machine="$1"; remote="$2"; off1="$3"; len="$4"; tmpdest="$5"',
  'chunk="$(mktemp -- "${tmpdest}.c.XXXXXX")" || exit 1',
  'cleanup() { rm -f -- "$chunk"; }',
  "trap cleanup EXIT",
  '"$HC" exec --on "$machine" -- sh -c \'tail -c +"$2" -- "$1" | head -c "$3"; exit 0\' rchunk "$remote" "$off1" "$len" > "$chunk" || exit 1',
  'got="$(wc -c < "$chunk" | tr -d "[:space:]")"',
  'if [ "$got" != "$len" ]; then echo "chunk size mismatch: expected $len got $got" >&2; exit 1; fi',
  'cat -- "$chunk" >> "$tmpdest" || exit 1',
  "exit 0",
].join("\n");

export const LOCAL_UL_CHUNK_SH = [
  LOCAL_FIND_HC,
  'src="$1"; off1="$2"; len="$3"; machine="$4"; rtmp="$5"',
  'chunk="$(mktemp)" || exit 1',
  'cleanup() { rm -f -- "$chunk"; }',
  "trap cleanup EXIT",
  'tail -c +"$off1" -- "$src" | head -c "$len" > "$chunk" || exit 1',
  'got="$(wc -c < "$chunk" | tr -d "[:space:]")"',
  'if [ "$got" != "$len" ]; then echo "local chunk read mismatch: expected $len got $got" >&2; exit 1; fi',
  '"$HC" exec -i --on "$machine" -- sh -c \'cat >> "$1"\' rappend "$rtmp" < "$chunk" || exit 1',
  "exit 0",
].join("\n");

export const LOCAL_FINALIZE_SH = [
  'tmp="$1"; dest="$2"; overwrite="${3:-0}"',
  'if [ "$overwrite" = "1" ]; then mv -f -- "$tmp" "$dest"; exit $?; fi',
  'if err="$(ln -- "$tmp" "$dest" 2>&1)"; then rm -f -- "$tmp" || true; exit 0; fi',
  'if [ -e "$dest" ] || [ -L "$dest" ]; then echo "RF_EXISTS: destination already exists" >&2; exit 17; fi',
  'printf "%s\\n" "$err" >&2',
  "exit 1",
].join("\n");

export const LOCAL_STAGE_WRITE_SH = [
  LOCAL_FIND_HC,
  'machine="$1"; remote="$2"; stage="$3"',
  '"$HC" file write --json --on "$machine" -- "$remote" < "$stage"',
].join("\n");

export function parseJsonSafe(raw) {
  if (!raw || typeof raw !== "string") return null;
  const trimmed = raw.trim();
  if (!trimmed) return null;
  try {
    return JSON.parse(trimmed);
  } catch {
    return null;
  }
}

export function formatHcError(res, fallback = "hc failed") {
  const errObj = parseJsonSafe(res?.stderr)?.error ?? parseJsonSafe(res?.stdout)?.error;
  if (errObj && typeof errObj === "object") {
    const msg = String(errObj.message || errObj.kind || fallback);
    const hint = errObj.hint ? ` (${errObj.hint})` : "";
    return { kind: String(errObj.kind || ""), message: `${msg}${hint}` };
  }
  const raw = String(res?.stderr || res?.stdout || "").trim();
  return { kind: "", message: raw || `${fallback} (exit ${res?.code ?? "unknown"})` };
}

export function isNonPosixError(msg) {
  const s = String(msg || "").toLowerCase();
  return s.includes("cannot start sh: program not found") || s.includes("program not found: sh");
}

export function parseNullRecords(stdout) {
  const out = {};
  const entries = [];
  let cwd = "";
  for (const part of String(stdout || "").split("\0")) {
    if (!part) continue;
    const tab = part.indexOf("\t");
    if (tab < 0) continue;
    const key = part.slice(0, tab);
    const val = part.slice(tab + 1);
    if (key === "CWD") cwd = val;
    else if (key === "D") entries.push({ kind: "dir", name: val });
    else if (key === "F") entries.push({ kind: "file", name: val });
    else out[key] = val;
  }
  return { fields: out, cwd, entries };
}

export function utf8ByteLength(str) {
  if (typeof TextEncoder !== "undefined") {
    return new TextEncoder().encode(String(str ?? "")).length;
  }
  return unescape(encodeURIComponent(String(str ?? ""))).length;
}

export function makeSleepFn(asyncCx) {
  if (asyncCx && typeof asyncCx.sleep === "function") {
    return (ms) => asyncCx.sleep(ms);
  }
  return null;
}

export function withTimeout(promise, ms, label = "Request", sleepFn = null) {
  const timeoutMs = Number(ms);
  if (!Number.isFinite(timeoutMs) || timeoutMs <= 0) return promise;

  if (typeof sleepFn === "function") {
    const timeoutPromise = Promise.resolve()
      .then(() => sleepFn(timeoutMs))
      .then(() => {
        throw new Error(`${label || "Request"} timed out after ${timeoutMs}ms`);
      });
    return Promise.race([promise, timeoutPromise]);
  }

  if (typeof setTimeout !== "function") return promise;

  let timerId = null;
  let resolveTimer;
  const delayPromise = new Promise((resolve) => {
    resolveTimer = resolve;
  });
  try {
    timerId = setTimeout(() => resolveTimer(), timeoutMs);
    if (timeoutMs >= 500 && timerId && typeof timerId.unref === "function") timerId.unref();
  } catch {
    return promise;
  }

  const timeoutPromise = delayPromise.then(() => {
    throw new Error(`${label || "Request"} timed out after ${timeoutMs}ms`);
  });
  const settled = Promise.resolve(promise).finally(() => {
    if (timerId !== null && typeof clearTimeout === "function") {
      try {
        clearTimeout(timerId);
      } catch {
        // ignore cleanup failures
      }
    }
  });
  return Promise.race([settled, timeoutPromise]);
}

export async function runHc(args, opts = {}) {
  if (checking()) {
    return { code: 0, stdout: "", stderr: "", skipped: true };
  }
  const timeoutMs = Number(opts?.timeoutMs) > 0 ? Number(opts.timeoutMs) : 30000;
  const sleepFn = typeof opts?.sleep === "function" ? opts.sleep : null;
  const label = opts?.label || `hc ${Array.isArray(args) ? args.join(" ") : String(args || "")}`;
  return await withTimeout(hc(args), timeoutMs, label, sleepFn);
}

function hcTimeoutOpts(opts, defaultTimeoutMs = 30000) {
  const timeoutMs = Number(opts?.timeoutMs) > 0 ? Number(opts.timeoutMs) : defaultTimeoutMs;
  return {
    timeoutMs,
    ...(typeof opts?.sleep === "function" ? { sleep: opts.sleep } : {}),
  };
}

export async function statRemoteFile(machine, rawPath, opts = {}) {
  if (checking()) return { ok: false, skipped: true };
  const mc = validateRemoteMachine(machine);
  if (!mc.ok) return { ok: false, error: mc.error };
  const withHash = opts.withHash ? "1" : "0";
  let res;
  try {
    res = await runHc(
      ["exec", "--on", mc.machine, "--", "sh", "-c", REMOTE_STAT_SH, "rf-stat", String(rawPath || ""), withHash],
      hcTimeoutOpts(opts, 30000),
    );
  } catch (e) {
    return { ok: false, error: String(e?.message || e || "stat failed") };
  }
  if (!res || res.code !== 0) {
    const err = formatHcError(res, "stat failed");
    if (isNonPosixError(err.message)) {
      return {
        ok: false,
        posixShell: false,
        error: `Remote machine '${mc.machine}' has no POSIX shell (sh); chunked binary transfer requires a POSIX host.`,
      };
    }
    return { ok: false, posixShell: true, error: err.message };
  }
  const { fields } = parseNullRecords(res.stdout);
  const status = fields.STATUS || "missing";
  const size = fields.SIZE !== undefined ? Number(fields.SIZE) : null;
  return {
    ok: true,
    posixShell: true,
    resolvedPath: fields.PATH || String(rawPath || ""),
    status,
    exists: status !== "missing",
    kind: status,
    size: Number.isFinite(size) ? size : null,
    sha256: fields.SHA256 || "",
  };
}

export async function statLocalFile(localPath, opts = {}) {
  if (checking()) return { ok: false, skipped: true };
  const withHash = opts.withHash ? "1" : "0";
  const res = await exec("sh", ["-c", REMOTE_STAT_SH, "rf-lstat", String(localPath || ""), withHash], { timeout: 30000 });
  if (!res || res.code !== 0) {
    return { ok: false, error: String(res?.stderr || "Local stat failed").trim() };
  }
  const { fields } = parseNullRecords(res.stdout);
  const status = fields.STATUS || "missing";
  const size = fields.SIZE !== undefined ? Number(fields.SIZE) : null;
  return {
    ok: true,
    resolvedPath: fields.PATH || String(localPath || ""),
    status,
    exists: status !== "missing",
    kind: status,
    size: Number.isFinite(size) ? size : null,
    sha256: fields.SHA256 || "",
  };
}

export async function listRemoteDir(machine, dirPath, opts = {}) {
  if (checking()) return { ok: false, skipped: true };
  const mc = validateRemoteMachine(machine);
  if (!mc.ok) return { ok: false, error: mc.error };
  let res;
  try {
    res = await runHc(
      ["exec", "--on", mc.machine, "--", "sh", "-c", REMOTE_LIST_DIR_SH, "rf-ls", String(dirPath || "")],
      hcTimeoutOpts(opts, 30000),
    );
  } catch (e) {
    return { ok: false, error: String(e?.message || e || "Directory listing failed") };
  }
  if (!res || res.code !== 0) {
    return { ok: false, error: formatHcError(res, "Directory listing failed").message };
  }
  const { cwd, entries } = parseNullRecords(res.stdout);
  entries.sort((a, b) => (a.kind === b.kind ? a.name.localeCompare(b.name) : a.kind === "dir" ? -1 : 1));
  return {
    ok: true,
    cwd: cwd || String(dirPath || ""),
    entries: entries.map((e) => ({ ...e, path: joinPosix(cwd || dirPath, e.name) })),
  };
}

export async function readRemoteFileForView(machine, rawPath, opts = {}) {
  if (checking()) return { ok: false, skipped: true };
  const mc = validateRemoteMachine(machine);
  if (!mc.ok) return { ok: false, kind: "error", error: mc.error };
  const hcOpts = hcTimeoutOpts(opts, 30000);

  const stat = await statRemoteFile(mc.machine, rawPath, { ...hcOpts, withHash: false });
  let targetPath = String(rawPath || "");
  let size = null;
  let sha256 = "";
  let posixShell = true;

  if (stat.ok) {
    targetPath = stat.resolvedPath;
    size = stat.size;
    if (stat.kind === "dir") {
      const listing = await listRemoteDir(mc.machine, targetPath, hcOpts);
      return {
        ok: true,
        kind: "dir",
        resolvedPath: listing.ok ? listing.cwd : targetPath,
        entries: listing.ok ? listing.entries : [],
        error: listing.ok ? "" : listing.error,
        posixShell: true,
      };
    }
    if (stat.kind === "missing") {
      return { ok: true, kind: "missing", resolvedPath: targetPath, size: 0, sha256: "", posixShell: true };
    }
    if (stat.kind !== "file") {
      return { ok: false, kind: "error", resolvedPath: targetPath, error: "Not a regular file", posixShell: true };
    }
    if (size !== null && size > MAX_EDIT_TEXT_BYTES) {
      return { ok: true, kind: "large", resolvedPath: targetPath, size, sha256: "", posixShell: true };
    }
    if (size !== null && size <= MAX_EDIT_TEXT_BYTES) {
      const hStat = await statRemoteFile(mc.machine, targetPath, { ...hcOpts, withHash: true });
      if (hStat.ok) sha256 = hStat.sha256 || "";
    }
  } else if (stat.posixShell === false) {
    posixShell = false;
  } else {
    return { ok: false, kind: "error", resolvedPath: targetPath, error: stat.error || "Remote stat failed" };
  }

  let readRes;
  try {
    readRes = await runHc(["file", "read", "--json", "--on", mc.machine, "--", targetPath], hcOpts);
  } catch (e) {
    return { ok: false, kind: "error", resolvedPath: targetPath, error: String(e?.message || e || "Read failed"), posixShell };
  }
  if (!readRes || readRes.code !== 0) {
    const err = formatHcError(readRes, "Read failed");
    if (err.kind === "not_text") {
      return { ok: true, kind: "binary", resolvedPath: targetPath, size, sha256, posixShell };
    }
    if (err.kind === "not_found") {
      return { ok: true, kind: "missing", resolvedPath: targetPath, size: 0, sha256: "", posixShell };
    }
    if (err.kind === "too_large") {
      return { ok: true, kind: "large", resolvedPath: targetPath, size, sha256, posixShell };
    }
    return { ok: false, kind: "error", resolvedPath: targetPath, error: err.message, posixShell };
  }

  const parsed = parseJsonSafe(readRes.stdout);
  const text = typeof parsed?.text === "string" ? parsed.text : String(readRes.stdout ?? "");
  return {
    ok: true,
    kind: "text",
    resolvedPath: targetPath,
    text,
    lines: typeof parsed?.lines === "number" ? parsed.lines : text.split("\n").length,
    size: size ?? utf8ByteLength(text),
    sha256,
    posixShell,
  };
}

function makeStageFilePath(reqSeq = 0) {
  const base = typeof appHome === "function" ? appHome() : "";
  const root = String(base || "").replace(/\/+$/, "");
  return root ? `${root}/remote-files-stage-${Date.now()}-${reqSeq}.tmp` : "";
}

export async function saveRemoteTextFile(machine, resolvedPath, newText, opts = {}) {
  if (checking()) return { ok: false, skipped: true };
  const mc = validateRemoteMachine(machine);
  if (!mc.ok) return { ok: false, error: mc.error };

  const text = String(newText ?? "");
  const expectedText = typeof opts.expectedText === "string" ? opts.expectedText : null;
  const expectedSha256 = typeof opts.expectedSha256 === "string" ? opts.expectedSha256 : "";
  const forceOverwrite = Boolean(opts.forceOverwrite);
  const byteLen = utf8ByteLength(text);

  if (byteLen > MAX_HC_FILE_BYTES) {
    return {
      ok: false,
      error: `Text exceeds 8 MB (${byteLen} bytes); use Upload to transfer large files safely.`,
    };
  }

  const hcOpts = hcTimeoutOpts(opts, 30000);
  // Fast atomic path for small/medium modifications to existing text files.
  if (
    !forceOverwrite &&
    expectedText !== null &&
    expectedText.length > 0 &&
    expectedText !== text &&
    expectedText.length + text.length <= INLINE_EDIT_CHAR_LIMIT
  ) {
    let editRes;
    try {
      editRes = await runHc(
        [
          "file",
          "edit",
          "--json",
          "--on",
          mc.machine,
          `--old=${expectedText}`,
          `--new=${text}`,
          "--",
          resolvedPath,
        ],
        hcOpts,
      );
    } catch (e) {
      return { ok: false, error: String(e?.message || e || "Edit failed") };
    }
    if (editRes && editRes.code === 0) {
      const st = await statRemoteFile(mc.machine, resolvedPath, { ...hcOpts, withHash: true });
      return {
        ok: true,
        resolvedPath,
        size: st.ok && st.size !== null ? st.size : byteLen,
        sha256: st.ok ? st.sha256 : "",
      };
    }
    const err = formatHcError(editRes, "Edit failed");
    if (err.kind === "edit_failed") {
      return { ok: false, conflict: true, error: "Remote file changed on disk since you opened it." };
    }
    return { ok: false, error: err.message };
  }

  // Conflict check for larger text files, new files, or empty-to-nonempty edits.
  if (!forceOverwrite) {
    const st = await statRemoteFile(mc.machine, resolvedPath, {
      ...hcOpts,
      withHash: Boolean(expectedSha256),
    });
    if (!st.ok) {
      return {
        ok: false,
        error: st.error || "Cannot verify remote file before saving (conflict check failed).",
      };
    }
    if (!expectedSha256 && st.exists) {
      return {
        ok: false,
        conflict: true,
        error:
          expectedText === null
            ? "Remote file already exists on disk."
            : "Cannot verify remote file checksum before overwriting; confirm force overwrite.",
      };
    }
    if (expectedSha256 && (!st.exists || !st.sha256 || st.sha256 !== expectedSha256)) {
      return { ok: false, conflict: true, error: "Remote file changed on disk since you opened it." };
    }
  }

  const stagePath = opts.stagePath || makeStageFilePath(opts.reqSeq || 0);
  if (!stagePath) {
    return { ok: false, error: "Cannot stage write: appHome() is unavailable." };
  }
  try {
    await writeTextFile(stagePath, text, null);
    const writeRes = await exec("sh", ["-c", LOCAL_STAGE_WRITE_SH, "rf-write", mc.machine, resolvedPath, stagePath], {
      timeout: 60000,
    });
    if (!writeRes || writeRes.code !== 0) {
      return { ok: false, error: formatHcError(writeRes, "Remote write failed").message };
    }
    const after = await statRemoteFile(mc.machine, resolvedPath, { ...hcOpts, withHash: true });
    return {
      ok: true,
      resolvedPath,
      size: after.ok && after.size !== null ? after.size : byteLen,
      sha256: after.ok ? after.sha256 : "",
    };
  } finally {
    await exec("rm", ["-f", "--", stagePath], { timeout: 5000 }).catch(() => {});
  }
}

export async function downloadRemoteFile(machine, remotePath, localDest, opts = {}) {
  if (checking()) return { ok: false, skipped: true };
  const mc = validateRemoteMachine(machine);
  if (!mc.ok) return { ok: false, error: mc.error };
  const dest = String(localDest || "").trim();
  if (!dest) return { ok: false, error: "Destination path is required" };

  if (!opts.overwrite) {
    const existing = await statLocalFile(dest, { withHash: false });
    if (existing.ok && existing.exists) {
      return { ok: false, exists: true, dest, error: `Destination already exists: ${basenamePosix(dest)}` };
    }
  }

  const hcOpts = hcTimeoutOpts(opts, 30000);
  const stat = await statRemoteFile(mc.machine, remotePath, { ...hcOpts, withHash: true });
  if (!stat.ok) return { ok: false, error: stat.error || "Remote stat failed" };
  if (stat.kind === "missing") return { ok: false, error: `Remote file not found: ${stat.resolvedPath}` };
  if (stat.kind !== "file") return { ok: false, error: `Remote path is not a regular file: ${stat.resolvedPath}` };
  if (stat.size === null || !stat.sha256) {
    return { ok: false, error: "Cannot verify remote file size and SHA-256 before download" };
  }

  const size = stat.size;
  const expectedSha = stat.sha256;
  const initRes = await exec("sh", ["-c", LOCAL_DL_INIT_SH, "rf-dl-init", dest], { timeout: 15000 });
  if (!initRes || initRes.code !== 0) {
    return { ok: false, error: String(initRes?.stderr || "Cannot create local temp file").trim() };
  }
  const tmpDest = String(initRes.stdout || "").trim();
  if (!tmpDest) return { ok: false, error: "mktemp returned empty temp path" };

  let renamed = false;
  try {
    const totalChunks = size === 0 ? 0 : Math.ceil(size / CHUNK_SIZE);
    let bytesDone = 0;
    if (typeof opts.onProgress === "function") {
      opts.onProgress({ phase: "download", bytesDone: 0, totalBytes: size, chunk: 0, totalChunks });
    }
    for (let idx = 0; idx < totalChunks; idx += 1) {
      if (typeof opts.isCancelled === "function" && opts.isCancelled()) {
        return { ok: false, cancelled: true, error: "Download cancelled" };
      }
      const offset0 = idx * CHUNK_SIZE;
      const offset1 = offset0 + 1;
      const chunkLen = Math.min(CHUNK_SIZE, size - offset0);
      const chunkRes = await exec(
        "sh",
        ["-c", LOCAL_DL_CHUNK_SH, "rf-dl-chunk", mc.machine, stat.resolvedPath, String(offset1), String(chunkLen), tmpDest],
        { timeout: 180000 },
      );
      if (!chunkRes || chunkRes.code !== 0) {
        return {
          ok: false,
          error: String(chunkRes?.stderr || `Chunk ${idx + 1}/${totalChunks} download failed`).trim(),
        };
      }
      bytesDone += chunkLen;
      if (typeof opts.onProgress === "function") {
        opts.onProgress({ phase: "download", bytesDone, totalBytes: size, chunk: idx + 1, totalChunks });
      }
    }

    if (typeof opts.isCancelled === "function" && opts.isCancelled()) {
      return { ok: false, cancelled: true, error: "Download cancelled" };
    }

    const localVerify = await statLocalFile(tmpDest, { withHash: true });
    if (typeof opts.isCancelled === "function" && opts.isCancelled()) {
      return { ok: false, cancelled: true, error: "Download cancelled" };
    }
    if (!localVerify.ok || localVerify.size !== size || localVerify.sha256 !== expectedSha) {
      return {
        ok: false,
        error: `Download verification failed (expected size=${size} sha=${expectedSha.slice(0, 12)}, got size=${localVerify.size} sha=${String(localVerify.sha256 || "").slice(0, 12)})`,
      };
    }

    const overwriteFlag = opts.overwrite ? "1" : "0";
    const mvRes = await exec("sh", ["-c", LOCAL_FINALIZE_SH, "rf-dl-mv", tmpDest, dest, overwriteFlag], {
      timeout: 15000,
    });
    if (!mvRes || mvRes.code !== 0) {
      const stderr = String(mvRes?.stderr || "").trim();
      if (!opts.overwrite && (mvRes?.code === 17 || stderr.includes("RF_EXISTS"))) {
        return { ok: false, exists: true, dest, error: `Destination already exists: ${basenamePosix(dest)}` };
      }
      return { ok: false, error: stderr || "Failed to rename downloaded file" };
    }
    renamed = true;
    return { ok: true, path: dest, size, sha256: expectedSha };
  } finally {
    if (!renamed) {
      await exec("rm", ["-f", "--", tmpDest], { timeout: 5000 }).catch(() => {});
    }
  }
}

export async function uploadLocalFile(machine, localSrc, remoteDest, opts = {}) {
  if (checking()) return { ok: false, skipped: true };
  const mc = validateRemoteMachine(machine);
  if (!mc.ok) return { ok: false, error: mc.error };
  const src = String(localSrc || "").trim();
  const dest = String(remoteDest || "").trim();
  if (!src || !dest) return { ok: false, error: "Source and destination paths are required" };

  const localStat = await statLocalFile(src, { withHash: true });
  if (!localStat.ok || !localStat.exists || localStat.kind !== "file") {
    return { ok: false, error: localStat.error || `Local file not found: ${src}` };
  }
  if (localStat.size === null || !localStat.sha256) {
    return { ok: false, error: "Cannot compute local file size and SHA-256" };
  }

  const hcOpts = hcTimeoutOpts(opts, 30000);
  const remoteStat = await statRemoteFile(mc.machine, dest, { ...hcOpts, withHash: false });
  if (!remoteStat.ok) return { ok: false, error: remoteStat.error || "Remote stat failed" };
  if (remoteStat.kind === "dir") {
    return { ok: false, error: `Remote destination is a directory: ${remoteStat.resolvedPath}` };
  }
  const targetPath = remoteStat.resolvedPath;
  if (!opts.overwrite && remoteStat.exists) {
    return { ok: false, exists: true, dest: targetPath, error: `Remote file already exists: ${targetPath}` };
  }

  let mkRes;
  try {
    mkRes = await runHc(
      [
        "exec",
        "--on",
        mc.machine,
        "--",
        "sh",
        "-c",
        'mkdir -p -- "$(dirname -- "$1")" && mktemp -- "${1}.part.XXXXXX"; exit $?',
        "rf-ul-init",
        targetPath,
      ],
      hcOpts,
    );
  } catch (e) {
    return { ok: false, error: String(e?.message || e || "Failed to create remote temp file") };
  }
  if (!mkRes || mkRes.code !== 0) {
    return { ok: false, error: formatHcError(mkRes, "Failed to create remote temp file").message };
  }
  const remoteTmp = String(mkRes.stdout || "").trim();
  if (!remoteTmp) return { ok: false, error: "Remote mktemp returned empty path" };

  let renamed = false;
  try {
    const size = localStat.size;
    const expectedSha = localStat.sha256;
    const totalChunks = size === 0 ? 0 : Math.ceil(size / CHUNK_SIZE);
    let bytesDone = 0;
    if (typeof opts.onProgress === "function") {
      opts.onProgress({ phase: "upload", bytesDone: 0, totalBytes: size, chunk: 0, totalChunks });
    }
    for (let idx = 0; idx < totalChunks; idx += 1) {
      if (typeof opts.isCancelled === "function" && opts.isCancelled()) {
        return { ok: false, cancelled: true, error: "Upload cancelled" };
      }
      const offset0 = idx * CHUNK_SIZE;
      const offset1 = offset0 + 1;
      const chunkLen = Math.min(CHUNK_SIZE, size - offset0);
      const chunkRes = await exec(
        "sh",
        ["-c", LOCAL_UL_CHUNK_SH, "rf-ul-chunk", src, String(offset1), String(chunkLen), mc.machine, remoteTmp],
        { timeout: 180000 },
      );
      if (!chunkRes || chunkRes.code !== 0) {
        return {
          ok: false,
          error: String(chunkRes?.stderr || `Chunk ${idx + 1}/${totalChunks} upload failed`).trim(),
        };
      }
      bytesDone += chunkLen;
      if (typeof opts.onProgress === "function") {
        opts.onProgress({ phase: "upload", bytesDone, totalBytes: size, chunk: idx + 1, totalChunks });
      }
    }

    if (typeof opts.isCancelled === "function" && opts.isCancelled()) {
      return { ok: false, cancelled: true, error: "Upload cancelled" };
    }

    const verify = await statRemoteFile(mc.machine, remoteTmp, { ...hcOpts, withHash: true });
    if (typeof opts.isCancelled === "function" && opts.isCancelled()) {
      return { ok: false, cancelled: true, error: "Upload cancelled" };
    }
    if (!verify.ok || verify.size !== size || verify.sha256 !== expectedSha) {
      return {
        ok: false,
        error: `Upload verification failed (expected size=${size} sha=${expectedSha.slice(0, 12)}, got size=${verify.size} sha=${String(verify.sha256 || "").slice(0, 12)})`,
      };
    }

    const overwriteFlag = opts.overwrite ? "1" : "0";
    const mvRes = await runHc(
      ["exec", "--on", mc.machine, "--", "sh", "-c", LOCAL_FINALIZE_SH, "rf-ul-mv", remoteTmp, targetPath, overwriteFlag],
      hcOpts,
    );
    if (!mvRes || mvRes.code !== 0) {
      const err = formatHcError(mvRes, "Failed to finalize remote upload");
      if (!opts.overwrite && (mvRes?.code === 17 || err.message.includes("RF_EXISTS"))) {
        return { ok: false, exists: true, dest: targetPath, error: `Remote file already exists: ${targetPath}` };
      }
      return { ok: false, error: err.message };
    }
    renamed = true;
    return { ok: true, path: targetPath, size, sha256: expectedSha };
  } finally {
    if (!renamed) {
      await runHc(["exec", "--on", mc.machine, "--", "rm", "-f", "--", remoteTmp], hcTimeoutOpts(opts, 15000)).catch(() => {});
    }
  }
}
