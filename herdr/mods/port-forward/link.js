import { appHome, checking, exec, hc, notify, window as herdrWindow } from "herdr";
import { connect as netConnect } from "net";
import {
  browserOpenCommand,
  buildForwardUrl,
  buildSupervisorCommand,
  chooseLocalPort,
  classifyLinkClick,
  findMatchingForwards,
  forwardScriptPath,
  isBindFailureText,
  resolveMachineTarget,
} from "./logic.js";

const PYTHON_CANDIDATES_UNIX = ["python3", "/opt/homebrew/bin/python3", "/usr/bin/python3", "python"];
const POWERSHELL_CANDIDATES_WIN = ["powershell", "pwsh"];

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
  const timeoutMs = Number(opts?.timeoutMs) > 0 ? Number(opts.timeoutMs) : 10000;
  const sleepFn = typeof opts?.sleep === "function" ? opts.sleep : null;
  const label = opts?.label || `hc ${Array.isArray(args) ? args.join(" ") : String(args || "")}`;
  return await withTimeout(hc(args), timeoutMs, label, sleepFn);
}

async function delayMs(ms, sleepFn = null, platform = "macos", runtimeBin = null) {
  const delay = Math.max(1, Number(ms) || 150);
  if (typeof sleepFn === "function") {
    await sleepFn(delay);
    return;
  }
  if (typeof setTimeout === "function") {
    try {
      await new Promise((resolve) => {
        const t = setTimeout(resolve, delay);
        if (delay >= 500 && t && typeof t.unref === "function") t.unref();
      });
      return;
    } catch {
      // fall through when setTimeout is unavailable in shell runtime
    }
  }
  if (platform === "windows") {
    const psBin = String(runtimeBin || "").trim() || "powershell";
    await exec(psBin, ["-NoProfile", "-Command", `Start-Sleep -Milliseconds ${Math.round(delay)}`], {
      timeout: Math.max(2000, delay + 1000),
    }).catch(() => null);
  } else {
    await exec("sleep", [(delay / 1000).toFixed(3)], { timeout: Math.max(1000, delay + 500) }).catch(() => null);
  }
}

function parseJsonSafe(raw) {
  if (typeof raw !== "string" || !raw.trim()) return null;
  try {
    return JSON.parse(raw);
  } catch {
    return null;
  }
}

async function findSupervisorRuntime(platform) {
  if (platform === "windows") {
    for (const cand of POWERSHELL_CANDIDATES_WIN) {
      try {
        const res = await exec(cand, ["-NoProfile", "-Command", "exit 0"], { timeout: 3000 });
        if (res && res.code === 0) {
          return { bin: cand, missingError: null };
        }
      } catch {
        // try next candidate
      }
    }
    return {
      bin: null,
      missingError: "PowerShell is required on Windows to manage SSH port forwards.",
    };
  }

  for (const cand of PYTHON_CANDIDATES_UNIX) {
    try {
      const res = await exec(cand, ["--version"], { timeout: 3000 });
      if (res && res.code === 0) {
        return { bin: cand, missingError: null };
      }
    } catch {
      // try next candidate
    }
  }
  return {
    bin: null,
    missingError: "Python 3 is required on the viewer to manage SSH port forwards.",
  };
}

async function isLocalPortBusy(port) {
  let sock = null;
  try {
    sock = await netConnect("127.0.0.1", port);
    return true;
  } catch {
    return false;
  } finally {
    if (sock && typeof sock.close === "function") {
      try {
        sock.close();
      } catch {
        // ignore close errors
      }
    }
  }
}

async function queryTerminalStatus(address, opts = {}) {
  try {
    const res = await runHc(["get", address, "--json"], {
      timeoutMs: 5000,
      ...(typeof opts?.sleep === "function" ? { sleep: opts.sleep } : {}),
    });
    if (!res || res.code !== 0) {
      const errData = parseJsonSafe(res?.stdout) || parseJsonSafe(res?.stderr);
      const kind = errData?.error?.kind;
      const msg = String(errData?.error?.message || res?.stderr || res?.stdout || "");
      if (kind === "not_found" || msg.toLowerCase().includes("no terminal")) {
        return { ok: true, found: false, state: null, status: null, labels: {} };
      }
      return { ok: false, found: null, state: null, status: null, labels: {} };
    }
    const data = parseJsonSafe(res.stdout);
    if (!data || typeof data !== "object") {
      return { ok: false, found: null, state: null, status: null, labels: {} };
    }
    return {
      ok: true,
      found: true,
      state: data.state || null,
      status: data.status ?? null,
      labels: data.labels || {},
    };
  } catch {
    return { ok: false, found: null, state: null, status: null, labels: {} };
  }
}

async function findLiveReusableForward(machine, remotePort) {
  let lsRes;
  try {
    lsRes = await runHc(["ls", "--label", "herdr.port_forward=1", "--json"], { timeoutMs: 5000 });
  } catch {
    return null;
  }
  if (!lsRes || lsRes.code !== 0) return null;
  const lsData = parseJsonSafe(lsRes.stdout);
  const terms = Array.isArray(lsData?.terminals) ? lsData.terminals : [];
  if (terms.length === 0) return null;

  const enriched = [];
  for (const t of terms) {
    const addr = String(t?.address || "");
    if (!addr || addr.includes("/") || t?.state !== "live") continue;
    const info = await queryTerminalStatus(addr);
    if (!info.ok || !info.found || info.state !== "live") continue;
    enriched.push({ address: addr, state: info.state, labels: info.labels });
  }

  const matches = findMatchingForwards(enriched, { machine, remotePort });
  for (const cand of matches) {
    const listening = await isLocalPortBusy(cand.localPort);
    if (!listening) continue;
    if (cand.sourceTerminal) {
      const src = await queryTerminalStatus(cand.sourceTerminal);
      if (!src.ok || !src.found || src.state !== "live") continue;
    }
    return cand;
  }
  return null;
}

async function allocFreePort(runtimeBin, scriptPath, platform) {
  try {
    const spec = buildSupervisorCommand(runtimeBin, scriptPath, platform, ["--free-port"]);
    const res = await exec(spec.cmd, spec.args, { timeout: 5000 });
    if (res && res.code === 0) {
      const port = Number(String(res.stdout || "").trim());
      if (Number.isInteger(port) && port >= 1024 && port <= 65535) {
        return port;
      }
    }
  } catch {
    // ignore fallback failure
  }
  return null;
}

export async function waitForForwardReady({
  fwdAddr,
  timeoutMs = 18000,
  pollIntervalMs = 150,
  sleep = null,
  maxPolls = 120,
  platform = "macos",
  runtimeBin = null,
} = {}) {
  const deadline = Date.now() + Math.max(1000, Number(timeoutMs) || 18000);
  let lastError = "SSH forward exited before becoming ready";
  const limit = Number(maxPolls) > 0 ? Number(maxPolls) : 120;

  for (let poll = 0; poll < limit && Date.now() < deadline; poll += 1) {
    let readRes = null;
    try {
      readRes = await runHc(["read", fwdAddr, "--lines", "40"], { timeoutMs: 5000, sleep });
    } catch {
      readRes = null;
    }
    const screen = `${readRes?.stdout || ""}\n${readRes?.stderr || ""}`;
    if (screen.includes("READY ")) {
      return { ok: true, address: fwdAddr };
    }

    let foundErrorLine = false;
    for (const line of screen.split(/\r?\n/)) {
      if (line.startsWith("ERROR: ")) {
        lastError = line.slice("ERROR: ".length).trim() || lastError;
        foundErrorLine = true;
        break;
      }
    }
    if (foundErrorLine) {
      return {
        ok: false,
        bindFailed: screen.includes("BIND_FAILED") || isBindFailureText(screen),
        error: lastError,
      };
    }

    const state = await queryTerminalStatus(fwdAddr, { sleep });
    if (state.ok && (state.found === false || state.state !== "live")) {
      return {
        ok: false,
        bindFailed: screen.includes("BIND_FAILED") || isBindFailureText(screen),
        error: lastError,
      };
    }

    if (poll + 1 < limit && Date.now() < deadline) {
      await delayMs(pollIntervalMs, sleep, platform, runtimeBin);
    }
  }

  return {
    ok: false,
    bindFailed: false,
    error: "Timed out waiting for SSH port forward",
  };
}

async function launchAndAwaitForward({
  runtimeBin,
  scriptPath,
  machine,
  target,
  remotePort,
  localPort,
  sourceTerminal,
  platform = "macos",
}) {
  const supervisor = buildSupervisorCommand(runtimeBin, scriptPath, platform, [
    "--machine",
    machine,
    "--target",
    target,
    "--remote-port",
    String(remotePort),
    "--local-port",
    String(localPort),
    "--source-terminal",
    sourceTerminal,
  ]);
  let runRes;
  try {
    runRes = await runHc(
      [
        "run",
        "--bg",
        "--json",
        "--no-parent",
        "--no-notify",
        "--rm",
        "--label",
        "herdr.port_forward=1",
        "--label",
        `herdr.pf.machine=${machine}`,
        "--label",
        `herdr.pf.remote_port=${remotePort}`,
        "--label",
        `herdr.pf.local_port=${localPort}`,
        "--label",
        `herdr.pf.source=${sourceTerminal}`,
        "--",
        supervisor.cmd,
        ...supervisor.args,
      ],
      { timeoutMs: 10000 },
    );
  } catch (err) {
    return {
      ok: false,
      bindFailed: false,
      error: String(err?.message || err || "hc run failed"),
    };
  }
  if (!runRes || runRes.code !== 0) {
    return {
      ok: false,
      bindFailed: false,
      error: (runRes?.stderr || runRes?.stdout || "hc run failed").trim(),
    };
  }
  const runData = parseJsonSafe(runRes.stdout);
  const fwdAddr = runData?.address;
  if (!fwdAddr) {
    return { ok: false, bindFailed: false, error: "hc run did not return a terminal address" };
  }

  return await waitForForwardReady({ fwdAddr, platform, runtimeBin });
}

async function openInBrowser(url, platform, runtimeBin = null) {
  let resolvedBin = runtimeBin;
  if (platform === "windows" && !resolvedBin) {
    const rt = await findSupervisorRuntime(platform);
    resolvedBin = rt.bin;
    if (!resolvedBin) {
      throw new Error(rt.missingError || "PowerShell is required on Windows to open URLs.");
    }
  }
  const cmd = browserOpenCommand(url, platform, { runtimeBin: resolvedBin || "powershell" });
  const res = await exec(cmd.cmd, cmd.args, { timeout: 10000 });
  if (!res || res.code !== 0) {
    throw new Error((res?.stderr || res?.stdout || `Failed to launch ${cmd.cmd}`).trim());
  }
}

export async function handleLink(click) {
  if (checking()) return "pass";

  const decision = classifyLinkClick(click);
  if (decision.action !== "forward") {
    return "pass";
  }

  const platform = herdrWindow()?.platform || "macos";

  let machinesRes;
  try {
    machinesRes = await runHc(["machine", "ls", "--json"], { timeoutMs: 5000 });
  } catch (err) {
    notify({
      title: "Port forward failed",
      body: `Could not query machines: ${String(err?.message || err)}`,
      level: "error",
    });
    return "handled";
  }
  const machinesData = machinesRes?.code === 0 ? parseJsonSafe(machinesRes.stdout) : null;
  const target = resolveMachineTarget(machinesData, decision.machine);
  if (!target) {
    notify({
      title: "Port forward failed",
      body: `No SSH target found for machine "${decision.machine}".`,
      level: "error",
    });
    return "handled";
  }

  const existing = await findLiveReusableForward(decision.machine, decision.remotePort);
  if (existing) {
    try {
      const targetUrl = buildForwardUrl(decision.scheme, existing.localPort, decision.pathAndQuery);
      await openInBrowser(targetUrl, platform);
    } catch (err) {
      notify({
        title: "Open browser failed",
        body: String(err?.message || err),
        level: "error",
      });
    }
    return "handled";
  }

  const runtime = await findSupervisorRuntime(platform);
  if (!runtime.bin) {
    notify({
      title: "Port forward failed",
      body: runtime.missingError || "Required forward supervisor runtime is missing.",
      level: "error",
    });
    return "handled";
  }

  const scriptPath = forwardScriptPath(appHome(), platform);

  let localPort = await chooseLocalPort(decision.remotePort, isLocalPortBusy, {
    minUnprivileged: platform === "windows" ? 1 : 1024,
  });
  if (!localPort) {
    localPort = await allocFreePort(runtime.bin, scriptPath, platform);
  }
  if (!localPort) {
    notify({
      title: "Port forward failed",
      body: "Could not find an available local port.",
      level: "error",
    });
    return "handled";
  }

  let launch = await launchAndAwaitForward({
    runtimeBin: runtime.bin,
    scriptPath,
    machine: decision.machine,
    target,
    remotePort: decision.remotePort,
    localPort,
    sourceTerminal: decision.sourceTerminal,
    platform,
  });

  if (!launch.ok && launch.bindFailed) {
    const fallbackPort = await allocFreePort(runtime.bin, scriptPath, platform);
    if (fallbackPort && fallbackPort !== localPort) {
      localPort = fallbackPort;
      launch = await launchAndAwaitForward({
        runtimeBin: runtime.bin,
        scriptPath,
        machine: decision.machine,
        target,
        remotePort: decision.remotePort,
        localPort,
        sourceTerminal: decision.sourceTerminal,
        platform,
      });
    }
  }

  if (!launch.ok) {
    notify({
      title: "Port forward failed",
      body: launch.error || `Failed to forward ${decision.machine}:${decision.remotePort}`,
      level: "error",
    });
    return "handled";
  }

  try {
    const targetUrl = buildForwardUrl(decision.scheme, localPort, decision.pathAndQuery);
    await openInBrowser(targetUrl, platform, runtime.bin);
  } catch (err) {
    notify({
      title: "Open browser failed",
      body: String(err?.message || err),
      level: "error",
    });
  }
  return "handled";
}
