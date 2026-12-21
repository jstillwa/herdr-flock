// Cross-platform Python, process-detach, timeout, hc, and text helpers for voice-agent.

import { checking, exec, hc, window, writeTextFile } from "herdr";

export function pythonCandidates() {
  if (window()?.platform === "windows") {
    return ["python", "python3", "py"];
  }
  return ["python3", "/opt/homebrew/bin/python3", "/usr/bin/python3", "python"];
}

export async function findPython() {
  const cands = pythonCandidates();
  for (const cand of cands) {
    const probe = await exec(cand, ["--version"]).catch(() => null);
    if (probe?.code === 0) return cand;
  }
  return cands[0];
}

// Starts a program that outlives exec's 30 s limit on Windows, macOS, and Linux.
const DETACH_PY = [
  "import subprocess, sys",
  "kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)",
  "if sys.platform == 'win32':",
  "    kw['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000) | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0x200) | getattr(subprocess, 'DETACHED_PROCESS', 0x8)",
  "else:",
  "    kw['start_new_session'] = True",
  "subprocess.Popen(sys.argv[1:], **kw)",
].join("\n");

export function detach(py, args) {
  return exec(py, ["-c", DETACH_PY, ...args]);
}

export function ensureDirs(py, dirs, privateDirs = []) {
  const pyCode = [
    "import os, sys",
    "priv = set(sys.argv[1].split(os.pathsep)) if sys.argv[1] else set()",
    "for p in sys.argv[2:]:",
    "    os.makedirs(p, exist_ok=True)",
    "    if p in priv and sys.platform != 'win32':",
    "        os.chmod(p, 0o700)",
  ].join("\n");
  const sep = window()?.platform === "windows" ? ";" : ":";
  return exec(py, ["-c", pyCode, privateDirs.join(sep), ...dirs]).catch(() => null);
}

export function touchFile(py, path) {
  return exec(py, [
    "-c",
    "import os, pathlib, sys; p = pathlib.Path(sys.argv[1]); p.parent.mkdir(parents=True, exist_ok=True); p.touch(); os.utime(p, None)",
    path,
  ]).catch(() => {});
}

export function removeFile(py, path) {
  return exec(py, [
    "-c",
    "import os, sys\ntry:\n    os.unlink(sys.argv[1])\nexcept OSError:\n    pass",
    path,
  ]).catch(() => {});
}

// One sentence at a time (very short ones joined), so the banner shows what is being read
// and Stop lands quickly.
export function chunks(text) {
  const out = [];
  for (const s of text.match(/[^.!?]+[.!?]*\s*/g) ?? [text]) {
    const last = out.length - 1;
    if (last >= 0 && out[last].trim().length < 40) out[last] += s;
    else out.push(s);
  }
  return out.map((s) => s.trim()).filter(Boolean);
}

// Copied text that looks like a password, token or key: one "word" mixing letter cases with digits
// or symbols. Read selection never says it aloud.
export function looksSecret(text) {
  if (/\s/.test(text) || text.length < 8 || text.length > 200) return false;
  if (/^(sk-|ghp_|gho_|github_pat_|xox[bpa]-|AKIA|eyJ)/.test(text)) return true;
  const kinds = [/[a-z]/, /[A-Z]/, /[0-9]/, /[^A-Za-z0-9]/].filter((r) => r.test(text)).length;
  return kinds >= 3 && !/^https?:\/\//.test(text);
}

export function makeSleepFn(asyncCx) {
  return asyncCx && typeof asyncCx.sleep === "function" ? (ms) => asyncCx.sleep(ms) : null;
}

export function withTimeout(promise, ms, label = "Request", sleepFn = null) {
  const timeoutMs = Number(ms);
  if (!Number.isFinite(timeoutMs) || timeoutMs <= 0) return promise;
  if (typeof sleepFn === "function") {
    const timeoutPromise = Promise.resolve()
      .then(() => sleepFn(timeoutMs))
      .then(() => {
        throw new Error(`${label} timed out after ${timeoutMs}ms`);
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
    throw new Error(`${label} timed out after ${timeoutMs}ms`);
  });
  const settled = Promise.resolve(promise).finally(() => {
    if (timerId !== null && typeof clearTimeout === "function") {
      try { clearTimeout(timerId); } catch {}
    }
  });
  return Promise.race([settled, timeoutPromise]);
}

export async function runHc(args, opts = {}) {
  if (checking()) return { code: 0, stdout: "", stderr: "", skipped: true };
  const timeoutMs = Number(opts?.timeoutMs) > 0 ? Number(opts.timeoutMs) : 10000;
  const sleepFn = typeof opts?.sleep === "function" ? opts.sleep : null;
  const label = `hc ${Array.isArray(args) ? args.join(" ") : String(args || "")}`;
  return await withTimeout(hc(args), timeoutMs, label, sleepFn);
}

export async function captureTerminal(terminal, asyncCx = null, lines = 350) {
  const cap = await runHc(["read", terminal, "--lines", String(lines)], {
    timeoutMs: 10000,
    sleep: makeSleepFn(asyncCx),
  }).catch(() => null);
  return cap?.code === 0 ? (cap.stdout ?? "").replace(/\0/g, "") : "";
}

export async function parseLastReply(py, binDir, rawCapture, timeoutMs = 45000, stateDir = null) {
  const payload = String(rawCapture ?? "").slice(-16000);
  const dir = stateDir || `${String(binDir || "").replace(/[\\/]+bin[\\/]*$/, "")}/state`;
  const nonce = `${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
  const tmpPath = `${dir}/read-last-${nonce}.txt`;
  let wrote = false;
  let ext = null;
  try {
    await writeTextFile(tmpPath, payload, null);
    wrote = true;
    ext = await exec(py, [`${binDir}/read_last.py`, "--input-file", tmpPath], { timeout: timeoutMs }).catch(() => null);
  } catch {
    ext = null;
  } finally {
    if (wrote) await removeFile(py, tmpPath);
  }
  let parsed = null;
  try { parsed = JSON.parse(ext?.stdout ?? ""); } catch {}
  const full = String(parsed?.full ?? "").trim();
  const summary = String(parsed?.summary ?? "").trim();
  return { full, summary, fullOrFallback: full || summary };
}

export function pickSpokenReply(extracted, wantSummary, shortLimit) {
  const useSummary = Boolean(wantSummary) && Boolean(extracted.summary) && extracted.fullOrFallback.length > shortLimit;
  return { useSummary, spoken: useSummary ? extracted.summary : extracted.fullOrFallback };
}
