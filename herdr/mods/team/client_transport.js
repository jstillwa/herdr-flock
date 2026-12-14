// Transport primitives (fetch with timeouts, snapshot fetch, CLI exec, mirror writes, git diff).

import { home, readTextFile, writeTextFile, exec, hc, checking } from "herdr";
import { hasHubFeature, isCanonicalMachine, routeForCanonicalMachine } from "./views/helpers/identity.js";
import { isValidBranchName } from "./views/helpers/git.js";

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

export function formatCliError(parsed, res) {
  if (parsed && typeof parsed === "object") {
    const base = parsed.error || parsed.message || "";
    const detail = parsed.detail;
    let detailStr = "";
    if (typeof detail === "string") {
      detailStr = detail.trim();
    } else if (detail !== undefined && detail !== null) {
      try {
        detailStr = JSON.stringify(detail);
      } catch {
        detailStr = String(detail);
      }
    }
    if (base && detailStr && detailStr !== base) {
      return `${base}: ${detailStr}`;
    }
    if (base) return String(base);
    if (detailStr) return detailStr;
    try {
      return JSON.stringify(parsed);
    } catch {
      // fall through
    }
  }
  return (res.stderr || "").trim() || (res.stdout || "").trim() || `team exited ${res.code}`;
}

let cachedSetTimeoutFn = null;
let cachedSetTimeoutOk = false;

export function makeSleepFn(asyncCx) {
  if (asyncCx && typeof asyncCx.sleep === "function") {
    return (ms) => asyncCx.sleep(ms);
  }
  if (typeof setTimeout === "function") {
    return (ms) =>
      new Promise((resolve) => {
        try {
          const t = setTimeout(resolve, ms);
          if (t && typeof t.unref === "function") t.unref();
        } catch {
          // Shell runtime may expose a throwing setTimeout stub; keep timeout pending so races settle from the main promise.
        }
      });
  }
  return null;
}

export function makeSleepOpts(asyncCx) {
  const sleep = makeSleepFn(asyncCx);
  return sleep ? { sleep } : {};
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
  if (cachedSetTimeoutFn === setTimeout && !cachedSetTimeoutOk) return promise;

  let timerId = null;
  let resolveTimer;
  const delayPromise = new Promise((resolve) => {
    resolveTimer = resolve;
  });
  try {
    timerId = setTimeout(() => resolveTimer(), timeoutMs);
    if (timeoutMs >= 500 && timerId && typeof timerId.unref === "function") timerId.unref();
    cachedSetTimeoutFn = setTimeout;
    cachedSetTimeoutOk = true;
  } catch {
    cachedSetTimeoutFn = setTimeout;
    cachedSetTimeoutOk = false;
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

function isRetryableGetError(err) {
  const status = Number(err?.status);
  if (Number.isFinite(status) && status > 0) {
    return status === 502 || status === 503 || status === 504;
  }
  return true;
}

async function runFetchOnce(fetchImpl, url, method, headers, body, timeoutMs, allowNotModified, sleepFn) {
  const resp = await withTimeout(
    fetchImpl(url, {
      method,
      headers,
      body,
    }),
    timeoutMs,
    `fetch ${url}`,
    sleepFn,
  );
  if (allowNotModified && resp.status === 304) {
    return { resp, notModified: true, data: null };
  }
  const text = await withTimeout(
    resp.text(),
    timeoutMs,
    `read ${url}`,
    sleepFn,
  );
  const data = parseJsonSafe(text);
  if (!resp.ok) {
    const msg = (data && (data.detail || data.title || data.error || data.message)) || text || `HTTP ${resp.status}`;
    const err = new Error(String(msg));
    err.status = resp.status;
    err.payload = data;
    throw err;
  }
  return { resp, notModified: false, data: data ?? {} };
}

export async function requestWithTimeout(url, token, options = {}, activeSleep = null) {
  const fetchImpl = fetch;
  const method = String(options.method || "GET").toUpperCase();
  const isWrite = method === "PUT" || method === "POST" || method === "PATCH" || method === "DELETE";
  const defaultTimeoutMs = isWrite ? 20000 : 15000;
  const headers = {
    Accept: "application/json",
    ...(options.headers || {}),
  };
  if (token) headers.Authorization = `Bearer ${token}`;
  let body = options.body;
  if (body !== undefined && typeof body !== "string") {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(body);
  }
  const timeoutMs = Number(options.timeoutMs) > 0 ? Number(options.timeoutMs) : defaultTimeoutMs;
  const sleepFn = typeof options.sleep === "function"
    ? options.sleep
    : (typeof options.sleepFn === "function"
      ? options.sleepFn
      : (options._fromPoll === true && typeof activeSleep === "function" ? activeSleep : null));
  const maxRetries = method === "GET"
    ? (options.retries !== undefined ? Math.max(0, Number(options.retries) || 0) : 1)
    : 0;
  const retryDelayMs = options.retryDelayMs !== undefined
    ? Math.max(0, Number(options.retryDelayMs) || 0)
    : Math.min(250, timeoutMs);

  let attempt = 0;
  for (;;) {
    try {
      return await runFetchOnce(
        fetchImpl,
        url,
        method,
        headers,
        body,
        timeoutMs,
        Boolean(options.allowNotModified),
        sleepFn,
      );
    } catch (err) {
      if (attempt >= maxRetries || !isRetryableGetError(err)) {
        throw err;
      }
      if (typeof options.shouldRetry === "function" && !options.shouldRetry()) {
        throw err;
      }
      attempt += 1;
      if (retryDelayMs > 0 && typeof sleepFn === "function") {
        await sleepFn(retryDelayMs);
      }
      if (typeof options.shouldRetry === "function" && !options.shouldRetry()) {
        throw err;
      }
    }
  }
}

export async function fetchJson(url, token, options = {}, activeSleep = null) {
  const { data } = await requestWithTimeout(url, token, options, activeSleep);
  return data;
}

export function reqSleepOpts(opts) {
  const out = {};
  if (typeof opts?.sleep === "function") out.sleep = opts.sleep;
  else if (typeof opts?.sleepFn === "function") out.sleepFn = opts.sleepFn;
  if (Number(opts?.timeoutMs) > 0) out.timeoutMs = Number(opts.timeoutMs);
  if (opts?.retries !== undefined) out.retries = opts.retries;
  if (opts?.retryDelayMs !== undefined) out.retryDelayMs = opts.retryDelayMs;
  if (typeof opts?.shouldRetry === "function") out.shouldRetry = opts.shouldRetry;
  return out;
}

export function requireHubFeature(state, featureName) {
  if (!hasHubFeature(state, featureName)) {
    const err = new Error(`Hub feature '${featureName}' is unavailable; upgrade team-hub`);
    err.code = "feature_unavailable";
    err.feature = featureName;
    throw err;
  }
}

async function serviceRequest(client, { service, method = "GET", path, body = undefined, feature = "", opts = {} }) {
  if (feature) requireHubFeature(client.state, feature);
  await client.loadConfig(false);
  const url = service === "bd" ? client.bdUrl(path) : client.hubUrl(path);
  const token = service === "bd" ? client.bdToken : client.hubToken;
  const reqOpts = {
    method,
    ...(body !== undefined ? { body } : {}),
    ...(opts?.headers ? { headers: opts.headers } : {}),
    ...(opts?._fromPoll === true ? { _fromPoll: true } : {}),
    ...reqSleepOpts(opts),
  };
  return client.fetchJson(url, token, reqOpts);
}

export function hubRequest(client, method, path, { body = undefined, feature = "", opts = {} } = {}) {
  return serviceRequest(client, { service: "hub", method, path, body, feature, opts });
}

export function bdRequest(client, method, path, { body = undefined, opts = {} } = {}) {
  return serviceRequest(client, { service: "bd", method, path, body, opts });
}

export async function fetchSnapshot(url, token, etag, options = {}, activeSleep = null) {
  const headers = { ...(options.headers || {}) };
  if (etag) headers["If-None-Match"] = etag;
  const { resp, notModified, data } = await requestWithTimeout(
    url,
    token,
    { ...options, method: "GET", body: undefined, headers, allowNotModified: true },
    activeSleep,
  );
  const respEtag = resp.headers?.get?.("etag") || resp.headers?.etag || resp.headers?.ETag || null;
  if (notModified) {
    return {
      notModified: true,
      etag: respEtag || etag,
    };
  }
  const nextEtag = respEtag || (data?.revision != null ? `"rev-${data.revision}"` : null);
  return {
    notModified: false,
    etag: nextEtag,
    data,
  };
}

export async function writeLocalMirrorFile(path, content) {
  if (checking()) return;
  const text = String(content ?? "");
  const prev = (await readTextFile(path).catch(() => null)) ?? null;
  if (prev === text) return;
  try {
    await writeTextFile(path, text, prev);
  } catch {
    const prev2 = (await readTextFile(path).catch(() => null)) ?? null;
    if (prev2 === text) return;
    await writeTextFile(path, text, prev2);
  }
}

const LONG_TEAM_CLI_TIMEOUT_MS = 240000;

function isExecNotFoundError(err) {
  const msg = String(err?.message || err || "");
  return /\b(?:enoent|program not found|no such file|cannot find the file|not found)\b/i.test(msg);
}

function defaultTeamCliTimeoutMs(args) {
  if (!Array.isArray(args) || args.length === 0) return 60000;
  const cmd = String(args[0] || "");
  const sub = String(args[1] || "");
  if (
    (cmd === "teams" && sub === "launch") ||
    (cmd === "runbooks" && sub === "run") ||
    (cmd === "upgrade" && sub !== "check" && sub !== "status") ||
    cmd === "move" ||
    cmd === "resume" ||
    cmd === "swap"
  ) {
    return LONG_TEAM_CLI_TIMEOUT_MS;
  }
  return 60000;
}

export async function runTeamCli(args, opts = {}) {
  if (checking()) {
    return {
      ok: false,
      code: 0,
      error: "Skipped during check mode",
      data: null,
      stdout: "",
      stderr: "",
    };
  }
  const timeoutMs = Number(opts?.timeoutMs) > 0 ? Number(opts.timeoutMs) : defaultTeamCliTimeoutMs(args);
  const sleepFn = typeof opts?.sleep === "function" ? opts.sleep : null;
  const label = opts?.label || `team ${Array.isArray(args) ? args.join(" ") : String(args || "")}`;
  const runExec = async () => {
    const primary = `${home()}/.local/bin/team`;
    try {
      return await exec(primary, args, { timeout: timeoutMs });
    } catch (err) {
      if (!isExecNotFoundError(err)) throw err;
      return await exec("team", args, { timeout: timeoutMs });
    }
  };
  let res;
  try {
    res = await withTimeout(runExec(), timeoutMs, label, sleepFn);
  } catch (e) {
    return {
      ok: false,
      code: 1,
      error: String(e?.message || e || `${label} failed`),
      data: null,
      stdout: "",
      stderr: "",
    };
  }
  const outJson = parseJsonSafe(res.stdout);
  const errJson = parseJsonSafe(res.stderr);
  const parsed = outJson ?? errJson;
  if (res.code !== 0) {
    const errMsg = formatCliError(parsed, res);
    return {
      ok: false,
      code: res.code,
      error: String(errMsg),
      detail: parsed && typeof parsed === "object" ? parsed.detail : undefined,
      data: parsed,
      stdout: res.stdout,
      stderr: res.stderr,
    };
  }
  return {
    ok: true,
    code: 0,
    data: parsed,
    stdout: res.stdout,
    stderr: res.stderr,
  };
}

export async function runHc(args, opts = {}) {
  if (checking()) {
    return { code: 0, stdout: "", stderr: "", skipped: true };
  }
  const timeoutMs = Number(opts?.timeoutMs) > 0 ? Number(opts.timeoutMs) : 10000;
  const sleepFn = typeof opts?.sleep === "function" ? opts.sleep : null;
  const label = opts?.label || `hc ${Array.isArray(args) ? args.join(" ") : String(args || "")}`;
  return await withTimeout(hc(args), timeoutMs, label, sleepFn);
}

export async function runHcJson(args, opts = {}) {
  if (checking()) return null;
  const label = opts?.label || `hc ${Array.isArray(args) ? args.join(" ") : String(args || "")}`;
  let res;
  try {
    res = await runHc(args, { ...opts, label });
  } catch (e) {
    const err = new Error(String(e?.message || e || `${label} failed`));
    err.code = "identity_unavailable";
    throw err;
  }
  if (!res || res.code !== 0) {
    const msg = (res?.stderr || res?.stdout || `${label} exited ${res?.code ?? "unknown"}`).trim();
    const err = new Error(msg || `${label} failed`);
    err.code = "identity_unavailable";
    throw err;
  }
  const parsed = parseJsonSafe(res.stdout);
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    const err = new Error(`${label} returned empty or malformed JSON`);
    err.code = "identity_unavailable";
    throw err;
  }
  return parsed;
}

function resolveDiffExecTarget(run, identityCtx = null, { requireWorktree = true } = {}) {
  if (!run || (requireWorktree && !run.worktree) || (!requireWorktree && !run.worktree && !(run.repo && run.branch))) {
    return { ok: false, on: null, error: requireWorktree ? "No worktree recorded for run" : "No worktree or branch recorded for run" };
  }
  if (run.identity_state === "unresolved") {
    return { ok: false, on: null, error: "Run identity is unresolved; repair before inspecting worktree" };
  }
  if (isCanonicalMachine(run.machine)) {
    const route = routeForCanonicalMachine(run.machine, identityCtx);
    if (!route.ok) {
      return { ok: false, on: null, error: route.error || `Machine ${run.machine} is unreachable` };
    }
    return { ok: true, on: route.on };
  }
  if (identityCtx) {
    return { ok: false, on: null, error: `Run machine '${run.machine || "local"}' is unresolved` };
  }
  return { ok: true, on: !run.machine || run.machine === "local" ? null : run.machine };
}

export async function inspectRunDiff(run, identityCtx = null) {
  const target = resolveDiffExecTarget(run, identityCtx);
  if (!target.ok) {
    return {
      worktree: run?.worktree || "",
      base_commit: run?.base_commit || "",
      base_branch: run?.base_branch || "",
      statusPorcelain: "",
      diffStat: "",
      workingDiffStat: "",
      commitCount: 0,
      dirty: false,
      error: target.error,
    };
  }
  const opts = { cwd: run.worktree, on: target.on, timeout: 15000 };
  try {
    const statusRes = await exec("git", ["status", "--porcelain"], opts);
    if (statusRes.code !== 0) {
      return {
        worktree: run.worktree,
        base_commit: run.base_commit || "",
        base_branch: run.base_branch || "",
        statusPorcelain: "",
        diffStat: "",
        workingDiffStat: "",
        commitCount: 0,
        dirty: false,
        error: (statusRes.stderr || statusRes.stdout || "git status failed").trim(),
      };
    }
    const statusPorcelain = (statusRes.stdout || "").trimEnd();
    let diffStat = "";
    let commitCount = 0;
    if (run.base_commit) {
      const [statRes, countRes] = await Promise.all([
        exec("git", ["diff", "--stat", `${run.base_commit}...HEAD`], opts),
        exec("git", ["rev-list", "--count", `${run.base_commit}..HEAD`], opts),
      ]);
      if (statRes.code === 0) diffStat = (statRes.stdout || "").trimEnd();
      if (countRes.code === 0) commitCount = Number((countRes.stdout || "0").trim()) || 0;
    }
    const workStatRes = await exec("git", ["diff", "--stat"], opts).catch(() => ({ code: 1, stdout: "" }));
    const workingDiffStat = workStatRes.code === 0 ? (workStatRes.stdout || "").trimEnd() : "";
    return {
      worktree: run.worktree,
      base_commit: run.base_commit || "",
      base_branch: run.base_branch || "",
      statusPorcelain,
      diffStat,
      workingDiffStat,
      commitCount,
      dirty: Boolean(statusPorcelain.trim()),
      error: "",
    };
  } catch (e) {
    return {
      worktree: run.worktree,
      base_commit: run.base_commit || "",
      base_branch: run.base_branch || "",
      statusPorcelain: "",
      diffStat: "",
      workingDiffStat: "",
      commitCount: 0,
      dirty: false,
      error: String(e?.message || e),
    };
  }
}

export async function inspectRunDiffHunks(run, identityCtx = null, { maxLines = 160 } = {}) {
  if (checking()) {
    return { ok: false, lines: [], truncated: false, error: "Skipped during check mode" };
  }
  const target = resolveDiffExecTarget(run, identityCtx);
  if (!target.ok) {
    return { ok: false, lines: [], truncated: false, error: target.error };
  }
  const opts = { cwd: run.worktree, on: target.on, timeout: 15000 };
  try {
    const args = run.base_commit
      ? ["diff", "--no-color", `${run.base_commit}...HEAD`]
      : ["diff", "--no-color", "HEAD"];
    let res = await exec("git", args, opts);
    if (res.code !== 0 || !(res.stdout || "").trim()) {
      res = await exec("git", ["diff", "--no-color"], opts);
    }
    if (res.code !== 0) {
      return {
        ok: false,
        lines: [],
        truncated: false,
        error: (res.stderr || res.stdout || "git diff failed").trim(),
      };
    }
    const allLines = String(res.stdout || "").split(/\r?\n/);
    if (allLines.length === 1 && !allLines[0]) {
      return { ok: true, lines: [], truncated: false, error: "" };
    }
    const cap = Math.max(20, Number(maxLines) || 160);
    const truncated = allLines.length > cap;
    return {
      ok: true,
      lines: truncated ? allLines.slice(0, cap) : allLines,
      totalLines: allLines.length,
      truncated,
      error: "",
    };
  } catch (e) {
    return { ok: false, lines: [], truncated: false, error: String(e?.message || e) };
  }
}

export async function inspectRunDiffBundle(run, identityCtx = null, { maxBytes = 2097152 } = {}) {
  if (checking()) {
    return { ok: false, rawDiff: "", statusPorcelain: "", truncated: false, error: "Skipped during check mode" };
  }
  const target = resolveDiffExecTarget(run, identityCtx, { requireWorktree: false });
  if (!target.ok) {
    return { ok: false, rawDiff: "", statusPorcelain: "", truncated: false, error: target.error };
  }

  let statusPorcelain = "";
  let rawDiff = "";
  let usedRepoFallback = false;
  let lastError = "";

  if (run.worktree) {
    const wtOpts = { cwd: run.worktree, on: target.on, timeout: 15000 };
    try {
      const stRes = await exec("git", ["status", "--porcelain"], wtOpts);
      if (stRes.code === 0) {
        statusPorcelain = String(stRes.stdout || "").trimEnd();
        const isDirty = Boolean(statusPorcelain.trim());
        const diffArgs = run.base_commit
          ? (isDirty
            ? ["diff", "--no-color", run.base_commit]
            : ["diff", "--no-color", `${run.base_commit}...HEAD`])
          : (isDirty ? ["diff", "--no-color", "HEAD"] : ["diff", "--no-color"]);
        let diffRes = await exec("git", diffArgs, wtOpts);
        if (diffRes.code !== 0 && !run.base_commit) {
          diffRes = await exec("git", ["diff", "--no-color"], wtOpts);
        }
        if (diffRes.code === 0) {
          rawDiff = String(diffRes.stdout || "");
        } else {
          lastError = (diffRes.stderr || diffRes.stdout || "git diff failed").trim();
        }
      } else {
        lastError = (stRes.stderr || stRes.stdout || "git status failed").trim();
        usedRepoFallback = Boolean(run.repo && run.branch);
      }
    } catch (e) {
      lastError = String(e?.message || e);
      usedRepoFallback = Boolean(run.repo && run.branch);
    }
  } else {
    usedRepoFallback = Boolean(run.repo && run.branch);
  }

  if (usedRepoFallback && run.repo && run.branch) {
    const cleanBranch = String(run.branch).trim();
    if (!isValidBranchName(cleanBranch)) {
      return {
        ok: false,
        rawDiff: "",
        statusPorcelain: "",
        truncated: false,
        error: `Refusing invalid branch name: "${cleanBranch}"`,
      };
    }
    const repoOpts = { cwd: run.repo, on: target.on, timeout: 15000 };
    const baseRef = run.base_commit && !String(run.base_commit).startsWith("-")
      ? String(run.base_commit).trim()
      : (run.base_branch && isValidBranchName(run.base_branch) ? String(run.base_branch).trim() : "HEAD");
    try {
      const diffRes = await exec("git", ["diff", "--no-color", `${baseRef}...refs/heads/${cleanBranch}`], repoOpts);
      if (diffRes.code === 0) {
        rawDiff = String(diffRes.stdout || "");
        statusPorcelain = "";
        lastError = "";
      } else {
        lastError = (diffRes.stderr || diffRes.stdout || "git diff failed").trim();
      }
    } catch (e) {
      lastError = String(e?.message || e);
    }
  }

  if (lastError && !rawDiff && !statusPorcelain) {
    return {
      ok: false,
      rawDiff: "",
      statusPorcelain: "",
      truncated: false,
      error: lastError,
    };
  }

  const cap = Math.max(16384, Number(maxBytes) || 2097152);
  const truncated = rawDiff.length > cap;
  const boundedDiff = truncated ? rawDiff.slice(0, cap) : rawDiff;
  return {
    ok: true,
    rawDiff: boundedDiff,
    statusPorcelain,
    truncated,
    error: "",
  };
}
