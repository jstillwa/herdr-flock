import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import type { ExtensionAPI, ExtensionContext } from "@mariozechner/pi-coding-agent";

const STALE_AGE_MS = 7 * 24 * 60 * 60 * 1000;
const SAFE_ID_RE = /^[A-Za-z0-9_.:-]+$/;
const MAX_MAP_BYTES = 65536;

export function getMapDir(runUserRoot = "/run/user"): string {
  const xdg = (process.env.XDG_RUNTIME_DIR || "").trim();
  if (xdg) {
    return path.join(xdg, "herdr-pi");
  }
  if (typeof process.getuid === "function") {
    const uid = process.getuid();
    const runUserDir = path.join(runUserRoot, String(uid));
    try {
      const st = fs.lstatSync(runUserDir);
      if (st.isDirectory() && !st.isSymbolicLink() && st.uid === uid) {
        return path.join(runUserDir, "herdr-pi");
      }
    } catch {
      // Fall back to os.tmpdir() when /run/user/<uid> is absent or inaccessible.
    }
  }
  return path.join(os.tmpdir(), "herdr-pi");
}

export function getSafeHcId(): string {
  const raw = (process.env.HC_TERMINAL_ID || "").trim();
  if (!raw || raw === "." || raw === ".." || !SAFE_ID_RE.test(raw)) {
    return "";
  }
  return raw;
}

function isValidDirOwnerAndType(st: fs.Stats): boolean {
  if (!st.isDirectory() || st.isSymbolicLink()) {
    return false;
  }
  if (typeof process.getuid === "function" && st.uid !== process.getuid()) {
    return false;
  }
  return true;
}

export function ensureSecureDir(dirPath: string): boolean {
  try {
    fs.mkdirSync(dirPath, { recursive: true, mode: 0o700 });
    let st = fs.lstatSync(dirPath);
    if (!isValidDirOwnerAndType(st)) {
      return false;
    }
    if ((st.mode & 0o077) !== 0) {
      fs.chmodSync(dirPath, 0o700);
      st = fs.lstatSync(dirPath);
      if (!isValidDirOwnerAndType(st)) {
        return false;
      }
      if (process.platform !== "win32" && (st.mode & 0o077) !== 0) {
        return false;
      }
    }
    return true;
  } catch {
    return false;
  }
}

export function isSecureDir(dirPath: string): boolean {
  try {
    const st = fs.lstatSync(dirPath);
    return isValidDirOwnerAndType(st) && (process.platform === "win32" || (st.mode & 0o077) === 0);
  } catch {
    return false;
  }
}

export function isPidAlive(pid: number): boolean {
  if (!Number.isInteger(pid) || pid <= 0) {
    return false;
  }
  try {
    process.kill(pid, 0);
    return true;
  } catch (err: unknown) {
    const code = (err as NodeJS.ErrnoException | null)?.code;
    return code === "EPERM";
  }
}

function readMapPid(filePath: string): number | null {
  try {
    const st = fs.lstatSync(filePath);
    if (!st.isFile() || st.isSymbolicLink() || st.size > MAX_MAP_BYTES) {
      return null;
    }
    const raw = fs.readFileSync(filePath, "utf8").trim();
    if (!raw.startsWith("{")) {
      return null;
    }
    const parsed: unknown = JSON.parse(raw);
    if (
      parsed &&
      typeof parsed === "object" &&
      "pid" in parsed &&
      typeof (parsed as { pid: unknown }).pid === "number"
    ) {
      const pid = (parsed as { pid: number }).pid;
      if (Number.isInteger(pid) && pid > 0) {
        return pid;
      }
    }
    return null;
  } catch {
    return null;
  }
}

export function pruneStaleEntries(dirPath: string): void {
  const cutoff = Date.now() - STALE_AGE_MS;
  try {
    for (const name of fs.readdirSync(dirPath)) {
      const fullPath = path.join(dirPath, name);
      try {
        const st = fs.lstatSync(fullPath);
        if (!st.isFile() || st.isSymbolicLink()) {
          continue;
        }
        if (name.startsWith(".")) {
          const tmpMatch = /^\..+\.tmp\.(\d+)\./.exec(name);
          if (tmpMatch) {
            const tmpPid = Number(tmpMatch[1]);
            if (!isPidAlive(tmpPid) || st.mtimeMs < cutoff) {
              fs.unlinkSync(fullPath);
            }
          } else if (st.mtimeMs < cutoff) {
            fs.unlinkSync(fullPath);
          }
          continue;
        }
        const pid = /^\d+$/.test(name) ? (readMapPid(fullPath) ?? Number(name)) : readMapPid(fullPath);
        if (pid !== null) {
          if (!isPidAlive(pid)) {
            fs.unlinkSync(fullPath);
          }
        } else if (st.mtimeMs < cutoff) {
          fs.unlinkSync(fullPath);
        }
      } catch {
        // Ignore individual entry errors during best-effort pruning.
      }
    }
  } catch {
    // Ignore directory read errors.
  }
}

export function atomicWrite(targetPath: string, content: string): void {
  const dir = path.dirname(targetPath);
  const base = path.basename(targetPath);
  const rand = crypto.randomBytes(6).toString("hex");
  const tmpPath = path.join(dir, `.${base}.tmp.${process.pid}.${Date.now()}.${rand}`);
  let created = false;
  try {
    fs.writeFileSync(tmpPath, content, { encoding: "utf8", mode: 0o600, flag: "wx" });
    created = true;
    fs.chmodSync(tmpPath, 0o600);
    fs.renameSync(tmpPath, targetPath);
  } catch (err: unknown) {
    const code = (err as NodeJS.ErrnoException | null)?.code;
    if (created || (code && code !== "EEXIST" && code !== "EISDIR")) {
      try {
        fs.unlinkSync(tmpPath);
      } catch {
        // Ignore cleanup failure.
      }
    }
    throw err;
  }
}

export function recordSession(ctx: ExtensionContext, prune: boolean): void {
  try {
    const sessionFile = ctx?.sessionManager?.getSessionFile?.();
    if (!sessionFile || typeof sessionFile !== "string") {
      return;
    }
    const mapDir = getMapDir();
    if (!ensureSecureDir(mapDir)) {
      return;
    }
    if (prune) {
      pruneStaleEntries(mapDir);
    }
    const hcId = getSafeHcId();
    const payload =
      JSON.stringify({
        sessionFile,
        pid: process.pid,
        hcTerminalId: hcId || null,
        cwd: ctx?.cwd || "",
        updatedAt: new Date().toISOString(),
      }) + "\n";

    atomicWrite(path.join(mapDir, String(process.pid)), payload);
    if (hcId) {
      atomicWrite(path.join(mapDir, `hc-${hcId}`), payload);
    }
  } catch {
    // Best-effort mapping; never interrupt the Pi session.
  }
}

export function cleanupSession(): void {
  try {
    const mapDir = getMapDir();
    if (!isSecureDir(mapDir)) {
      return;
    }
    const targets = [path.join(mapDir, String(process.pid))];
    const hcId = getSafeHcId();
    if (hcId) {
      targets.push(path.join(mapDir, `hc-${hcId}`));
    }
    for (const target of targets) {
      try {
        const ownerPid = readMapPid(target);
        if (ownerPid === process.pid) {
          fs.unlinkSync(target);
        }
      } catch {
        // Ignore ENOENT or permission errors on shutdown.
      }
    }
  } catch {
    // Best-effort cleanup on shutdown.
  }
}

export default function herdrSessionMap(pi: ExtensionAPI): void {
  pi.on("session_start", (_event, ctx) => {
    recordSession(ctx, true);
  });
  pi.on("agent_start", (_event, ctx) => {
    recordSession(ctx, false);
  });
  pi.on("session_shutdown", () => {
    cleanupSession();
  });
}
