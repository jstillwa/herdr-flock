// Pure decision, URL parsing, port selection, and bind-failure detection helpers
// for the port-forward terminal link handler mod.

export const LOCALHOST_HOSTS = new Set(["localhost", "127.0.0.1", "[::1]", "::1"]);

export function parseLocalhostUrl(rawUrl) {
  if (typeof rawUrl !== "string") return null;
  const trimmed = rawUrl.trim();
  if (!trimmed) return null;

  let parsed;
  try {
    parsed = new URL(trimmed);
  } catch {
    return null;
  }

  const scheme = String(parsed.protocol || "").toLowerCase();
  if (scheme !== "http:" && scheme !== "https:") return null;

  const host = String(parsed.hostname || "").toLowerCase();
  if (!LOCALHOST_HOSTS.has(host)) return null;

  let remotePort;
  if (parsed.port) {
    remotePort = Number(parsed.port);
  } else {
    remotePort = scheme === "https:" ? 443 : 80;
  }
  if (!Number.isInteger(remotePort) || remotePort < 1 || remotePort > 65535) {
    return null;
  }

  const pathname = parsed.pathname || "/";
  const search = parsed.search || "";
  const hash = parsed.hash || "";
  return {
    scheme,
    host,
    remotePort,
    pathAndQuery: `${pathname}${search}${hash}`,
  };
}

export function canonicalTerminalAddress(terminal, machine) {
  if (typeof terminal !== "string") return null;
  const trimmed = terminal.trim();
  if (!trimmed) return null;
  const mach = typeof machine === "string" ? machine.trim() : "";
  if (mach && !trimmed.includes("/")) {
    return `${mach}/${trimmed}`;
  }
  return trimmed;
}

export function classifyLinkClick(click) {
  if (!click || typeof click !== "object") {
    return { action: "pass", reason: "invalid_click" };
  }
  const source = click.source;
  const machine = typeof source?.machine === "string" ? source.machine.trim() : "";
  if (!machine) {
    return { action: "pass", reason: "local_terminal" };
  }
  const link = click.link;
  if (!link || link.kind !== "url" || typeof link.url !== "string") {
    return { action: "pass", reason: "not_url" };
  }
  const parsed = parseLocalhostUrl(link.url);
  if (!parsed) {
    return { action: "pass", reason: "not_localhost" };
  }
  const sourceTerminal = canonicalTerminalAddress(source.terminal, machine);
  if (!sourceTerminal) {
    return { action: "pass", reason: "missing_source_terminal" };
  }
  return {
    action: "forward",
    machine,
    sourceTerminal,
    scheme: parsed.scheme,
    host: parsed.host,
    remotePort: parsed.remotePort,
    pathAndQuery: parsed.pathAndQuery,
  };
}

export function buildForwardUrl(scheme, localPort, pathAndQuery = "/") {
  const proto = String(scheme || "http:").toLowerCase();
  const suffix =
    typeof pathAndQuery === "string" && pathAndQuery.startsWith("/")
      ? pathAndQuery
      : `/${pathAndQuery || ""}`;
  return `${proto}//127.0.0.1:${localPort}${suffix}`;
}

export function isBindFailureText(text) {
  const lower = String(text || "").toLowerCase();
  return [
    "address already in use",
    "cannot listen to port",
    "could not request local forwarding",
    "permission denied",
  ].some((needle) => lower.includes(needle));
}

export function resolveMachineTarget(machinesPayload, machineName) {
  if (!machinesPayload || !Array.isArray(machinesPayload.machines)) return null;
  const entry = machinesPayload.machines.find((m) => m && m.name === machineName);
  if (!entry || typeof entry.target !== "string") return null;
  const target = entry.target.trim();
  return target || null;
}

export function findMatchingForwards(forwards, { machine, remotePort }) {
  if (!Array.isArray(forwards)) return [];
  const matches = [];
  for (const item of forwards) {
    if (!item || item.state !== "live") continue;
    const addr = String(item.address || "");
    if (!addr || addr.includes("/")) continue;
    const labels = item.labels || {};
    if (labels["herdr.pf.machine"] !== machine) continue;
    if (Number(labels["herdr.pf.remote_port"]) !== remotePort) continue;
    const localPort = Number(labels["herdr.pf.local_port"]);
    if (!Number.isInteger(localPort) || localPort < 1 || localPort > 65535) continue;
    matches.push({
      address: addr,
      localPort,
      sourceTerminal: labels["herdr.pf.source"] || null,
    });
  }
  return matches;
}

export async function chooseLocalPort(
  remotePort,
  isBusyFn,
  { maxAttempts = 32, minUnprivileged = 1024 } = {},
) {
  const startPort = remotePort >= minUnprivileged ? remotePort : 18000 + remotePort;
  for (let offset = 0; offset < maxAttempts; offset += 1) {
    const candidate = startPort + offset;
    if (candidate > 65535) break;
    const busy = await isBusyFn(candidate);
    if (!busy) return candidate;
  }
  return null;
}

export function browserOpenCommand(url, platform, { runtimeBin = "powershell" } = {}) {
  if (platform === "linux") {
    return { cmd: "xdg-open", args: [url] };
  }
  if (platform === "windows") {
    const escaped = String(url).replace(/'/g, "''");
    const bin = String(runtimeBin || "").trim() || "powershell";
    return { cmd: bin, args: ["-NoProfile", "-Command", `Start-Process '${escaped}'`] };
  }
  return { cmd: "open", args: [url] };
}

export function forwardScriptPath(baseHome, platform) {
  const cleanBase = String(baseHome || "").replace(/[\\/]+$/, "");
  const sep = platform === "windows" ? "\\" : "/";
  const file = platform === "windows" ? "forward.ps1" : "forward.py";
  return `${cleanBase}${sep}mods${sep}port-forward${sep}${file}`;
}

export function buildSupervisorCommand(runtimeBin, scriptPath, platform, forwardArgs = []) {
  if (platform === "windows") {
    return {
      cmd: runtimeBin,
      args: ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", scriptPath, ...forwardArgs],
    };
  }
  return {
    cmd: runtimeBin,
    args: [scriptPath, ...forwardArgs],
  };
}
