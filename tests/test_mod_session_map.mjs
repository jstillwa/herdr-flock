import "./_node_test_setup.mjs";
import test, { mock } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import herdrSessionMap, {
  atomicWrite,
  cleanupSession,
  ensureSecureDir,
  getMapDir,
  getSafeHcId,
  isPidAlive,
  isSecureDir,
  pruneStaleEntries,
} from "../scripts/pi-extensions/herdr-session-map.ts";

function makeTempDir(t, prefix = "herdr-session-map-test-") {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), prefix));
  t.after(() => {
    fs.rmSync(dir, { recursive: true, force: true });
  });
  return dir;
}

function withEnv(t, overrides) {
  const prev = new Map();
  for (const [key, val] of Object.entries(overrides)) {
    prev.set(key, process.env[key]);
    if (val === undefined || val === null) {
      delete process.env[key];
    } else {
      process.env[key] = val;
    }
  }
  t.after(() => {
    for (const [key, val] of prev.entries()) {
      if (val === undefined) {
        delete process.env[key];
      } else {
        process.env[key] = val;
      }
    }
  });
}

function getDeadPid() {
  const child = spawnSync(process.execPath, ["-e", ""], { stdio: "ignore" });
  assert.ok(typeof child.pid === "number" && child.pid > 0);
  assert.equal(isPidAlive(child.pid), false);
  return child.pid;
}

function createMockPi() {
  const handlers = new Map();
  return {
    handlers,
    on(event, fn) {
      handlers.set(event, fn);
    },
  };
}

test("1. getMapDir prefers XDG_RUNTIME_DIR, then owned /run/user/<uid>, then os.tmpdir()", (t) => {
  const root = makeTempDir(t);
  const runUserRoot = path.join(root, "run-user");

  withEnv(t, { XDG_RUNTIME_DIR: path.join(root, "xdg") });
  assert.equal(getMapDir(runUserRoot), path.join(root, "xdg", "herdr-pi"));

  withEnv(t, { XDG_RUNTIME_DIR: "" });
  // Missing /run/user/<uid> falls back to os.tmpdir()/herdr-pi
  assert.equal(
    getMapDir(path.join(root, "missing-run-user")),
    path.join(os.tmpdir(), "herdr-pi"),
  );

  if (typeof process.getuid === "function") {
    const uid = process.getuid();
    const ownedUserDir = path.join(runUserRoot, String(uid));
    fs.mkdirSync(ownedUserDir, { recursive: true, mode: 0o700 });
    assert.equal(getMapDir(runUserRoot), path.join(ownedUserDir, "herdr-pi"));

    // Symlinked /run/user/<uid> is refused and falls back to os.tmpdir()/herdr-pi
    const symRunUserRoot = path.join(root, "sym-run-user");
    fs.mkdirSync(symRunUserRoot, { recursive: true });
    fs.symlinkSync(ownedUserDir, path.join(symRunUserRoot, String(uid)));
    assert.equal(getMapDir(symRunUserRoot), path.join(os.tmpdir(), "herdr-pi"));

    // Wrong-UID /run/user/<uid> is refused and falls back to os.tmpdir()/herdr-pi
    const origLstat = fs.lstatSync;
    const lstatMock = mock.method(fs, "lstatSync", (p, ...rest) => {
      const st = origLstat(p, ...rest);
      if (p === ownedUserDir) {
        return {
          isDirectory: () => true,
          isSymbolicLink: () => false,
          uid: uid + 1,
          mode: st.mode,
        };
      }
      return st;
    });
    t.after(() => lstatMock.mock.restore());
    assert.equal(getMapDir(runUserRoot), path.join(os.tmpdir(), "herdr-pi"));
  } else {
    fs.mkdirSync(runUserRoot, { recursive: true });
    assert.equal(getMapDir(runUserRoot), path.join(os.tmpdir(), "herdr-pi"));
  }
});

test("2. getSafeHcId rejects traversal and unsafe characters while accepting safe IDs", (t) => {
  const badIds = [
    "",
    "   ",
    ".",
    "..",
    "../escape",
    "..\\escape",
    "a/b",
    "a\\b",
    "id with spaces",
    "bad$id",
    "foo*bar",
    "foo%2fbar",
    "semi;colon",
  ];
  for (const bad of badIds) {
    withEnv(t, { HC_TERMINAL_ID: bad });
    assert.equal(getSafeHcId(), "", `expected rejection for ${JSON.stringify(bad)}`);
  }

  withEnv(t, { HC_TERMINAL_ID: "  term_1.a:b-2  " });
  assert.equal(getSafeHcId(), "term_1.a:b-2");
});

test("3. ensureSecureDir enforces 0700 and refuses symlinks, non-dirs, wrong uid, and post-chmod swaps", (t) => {
  const root = makeTempDir(t);

  // Creates directory with 0700
  const freshDir = path.join(root, "fresh", "herdr-pi");
  assert.equal(ensureSecureDir(freshDir), true);
  if (process.platform !== "win32") {
    assert.equal(fs.lstatSync(freshDir).mode & 0o777, 0o700);
  }

  // Tightens loose 0755 permissions to 0700
  const looseDir = path.join(root, "loose");
  fs.mkdirSync(looseDir, { mode: 0o755 });
  fs.chmodSync(looseDir, 0o755);
  assert.equal(ensureSecureDir(looseDir), true);
  if (process.platform !== "win32") {
    assert.equal(fs.lstatSync(looseDir).mode & 0o777, 0o700);
  }

  // Refuses symlink
  const targetDir = path.join(root, "real-target");
  fs.mkdirSync(targetDir, { mode: 0o700 });
  const symDir = path.join(root, "sym-dir");
  fs.symlinkSync(targetDir, symDir);
  assert.equal(ensureSecureDir(symDir), false);
  assert.equal(isSecureDir(symDir), false);

  // Refuses regular file
  const filePath = path.join(root, "not-a-dir");
  fs.writeFileSync(filePath, "data", { mode: 0o600 });
  assert.equal(ensureSecureDir(filePath), false);

  const uid = typeof process.getuid === "function" ? process.getuid() : 0;
  const origLstat = fs.lstatSync;

  // Refuses wrong UID before chmod
  if (typeof process.getuid === "function") {
    const wrongUidDir = path.join(root, "wrong-uid");
    fs.mkdirSync(wrongUidDir, { mode: 0o700 });
    const uidMock = mock.method(fs, "lstatSync", (p, ...rest) => {
      const st = origLstat(p, ...rest);
      if (p === wrongUidDir) {
        return {
          isDirectory: () => true,
          isSymbolicLink: () => false,
          uid: uid + 1,
          mode: 0o40700,
        };
      }
      return st;
    });
    assert.equal(ensureSecureDir(wrongUidDir), false);
    assert.equal(isSecureDir(wrongUidDir), false);
    uidMock.mock.restore();
  }

  // Re-verifies type/symlink and owner after chmodSync (detects post-chmod swap)
  const swapDir = path.join(root, "swap-dir");
  fs.mkdirSync(swapDir, { mode: 0o755 });
  fs.chmodSync(swapDir, 0o755);
  let swapCalls = 0;
  const swapMock = mock.method(fs, "lstatSync", (p, ...rest) => {
    if (p === swapDir) {
      swapCalls += 1;
      if (swapCalls === 1) {
        return {
          isDirectory: () => true,
          isSymbolicLink: () => false,
          uid,
          mode: 0o40755,
        };
      }
      return {
        isDirectory: () => false,
        isSymbolicLink: () => true,
        uid: uid + 1,
        mode: 0o120700,
      };
    }
    return origLstat(p, ...rest);
  });
  t.after(() => swapMock.mock.restore());
  assert.equal(ensureSecureDir(swapDir), false);
});

test("4. atomicWrite writes 0600 with random suffix and never unlinks colliding file on EEXIST", (t) => {
  const root = makeTempDir(t);
  const target = path.join(root, "hc-t1");

  atomicWrite(target, '{"ok":1}\n');
  if (process.platform !== "win32") {
    assert.equal(fs.lstatSync(target).mode & 0o777, 0o600);
  }
  assert.equal(fs.readFileSync(target, "utf8"), '{"ok":1}\n');

  // Verify random hex suffix is included in temp path
  const seenTmpPaths = [];
  const origRename = fs.renameSync;
  const renameSpy = mock.method(fs, "renameSync", (src, dst) => {
    seenTmpPaths.push(src);
    return origRename(src, dst);
  });
  atomicWrite(target, '{"ok":2}\n');
  renameSpy.mock.restore();
  assert.equal(seenTmpPaths.length, 1);
  assert.match(
    path.basename(seenTmpPaths[0]),
    new RegExp(`^\\.hc-t1\\.tmp\\.${process.pid}\\.\\d+\\.[0-9a-f]{12}$`),
  );

  // Simulate EEXIST collision on deterministic temp path and ensure colliding file stays intact
  const fixedNow = 1700000000000;
  const fixedHex = "010203040506";
  const nowMock = mock.method(Date, "now", () => fixedNow);
  const randMock = mock.method(crypto, "randomBytes", () => Buffer.from(fixedHex, "hex"));
  t.after(() => {
    nowMock.mock.restore();
    randMock.mock.restore();
  });

  const collidingTmp = path.join(root, `.hc-t1.tmp.${process.pid}.${fixedNow}.${fixedHex}`);
  fs.writeFileSync(collidingTmp, "pre-existing-sentinel", { mode: 0o600 });

  assert.throws(
    () => atomicWrite(target, '{"ok":3}\n'),
    (err) => err && err.code === "EEXIST",
  );
  assert.equal(fs.readFileSync(collidingTmp, "utf8"), "pre-existing-sentinel");
  assert.equal(fs.readFileSync(target, "utf8"), '{"ok":2}\n');
});

test("5. pruneStaleEntries prunes by PID liveness, preserves live idle sessions, and skips symlinks", (t) => {
  const root = makeTempDir(t);
  const mapDir = path.join(root, "herdr-pi");
  assert.equal(ensureSecureDir(mapDir), true);

  const livePid = process.pid;
  const deadPid = getDeadPid();
  const ancientTime = new Date(Date.now() - 30 * 24 * 60 * 60 * 1000);

  // Live idle session (> 7 days old): both <pid> and hc-<id> MUST survive
  const livePidFile = path.join(mapDir, String(livePid));
  const liveHcFile = path.join(mapDir, "hc-live-term");
  fs.writeFileSync(livePidFile, JSON.stringify({ pid: livePid, sessionFile: "/tmp/live.jsonl" }));
  fs.writeFileSync(liveHcFile, JSON.stringify({ pid: livePid, sessionFile: "/tmp/live.jsonl" }));
  fs.utimesSync(livePidFile, ancientTime, ancientTime);
  fs.utimesSync(liveHcFile, ancientTime, ancientTime);

  // Dead session (fresh, 0s old): both <deadPid> and hc-<dead> MUST be pruned immediately
  const deadPidFile = path.join(mapDir, String(deadPid));
  const deadHcFile = path.join(mapDir, "hc-dead-term");
  fs.writeFileSync(deadPidFile, JSON.stringify({ pid: deadPid, sessionFile: "/tmp/dead.jsonl" }));
  fs.writeFileSync(deadHcFile, JSON.stringify({ pid: deadPid, sessionFile: "/tmp/dead.jsonl" }));

  // Corrupt non-JSON files: fresh kept, ancient pruned
  const freshCorrupt = path.join(mapDir, "hc-fresh-corrupt");
  const oldCorrupt = path.join(mapDir, "hc-old-corrupt");
  fs.writeFileSync(freshCorrupt, "not-json");
  fs.writeFileSync(oldCorrupt, "not-json");
  fs.utimesSync(oldCorrupt, ancientTime, ancientTime);

  // Temp files: dead pid pruned, live pid kept
  const deadTmp = path.join(mapDir, `.hc-x.tmp.${deadPid}.1.abcdef012345`);
  const liveTmp = path.join(mapDir, `.hc-x.tmp.${livePid}.1.abcdef012345`);
  fs.writeFileSync(deadTmp, "tmp");
  fs.writeFileSync(liveTmp, "tmp");

  // Symlink inside mapDir: untouched
  const outsideFile = path.join(root, "outside.txt");
  fs.writeFileSync(outsideFile, "keep");
  const symEntry = path.join(mapDir, "hc-sym");
  fs.symlinkSync(outsideFile, symEntry);
  fs.utimesSync(symEntry, ancientTime, ancientTime);

  // isPidAlive handles EPERM (alive) and pid <= 0 (dead)
  const origKill = process.kill;
  const killMock = mock.method(process, "kill", (pid, sig) => {
    if (pid === 777777) {
      const err = new Error("EPERM");
      err.code = "EPERM";
      throw err;
    }
    return origKill.call(process, pid, sig);
  });
  assert.equal(isPidAlive(777777), true);
  assert.equal(isPidAlive(0), false);
  assert.equal(isPidAlive(-5), false);
  killMock.mock.restore();

  pruneStaleEntries(mapDir);

  assert.equal(fs.existsSync(livePidFile), true);
  assert.equal(fs.existsSync(liveHcFile), true);
  assert.equal(fs.existsSync(deadPidFile), false);
  assert.equal(fs.existsSync(deadHcFile), false);
  assert.equal(fs.existsSync(freshCorrupt), true);
  assert.equal(fs.existsSync(oldCorrupt), false);
  assert.equal(fs.existsSync(deadTmp), false);
  assert.equal(fs.existsSync(liveTmp), true);
  assert.equal(fs.lstatSync(symEntry).isSymbolicLink(), true);
  assert.equal(fs.readFileSync(outsideFile, "utf8"), "keep");
});

test("6. cleanupSession does not create mapDir and removes only its own PID maps", (t) => {
  const root = makeTempDir(t);
  const xdg = path.join(root, "xdg");
  const mapDir = path.join(xdg, "herdr-pi");
  withEnv(t, { XDG_RUNTIME_DIR: xdg, HC_TERMINAL_ID: "t-shared" });

  // Does not create mapDir when missing
  cleanupSession();
  assert.equal(fs.existsSync(mapDir), false);

  // When hc-<id> belongs to another PID, cleanup removes only own <pid> file
  assert.equal(ensureSecureDir(mapDir), true);
  const ownPidFile = path.join(mapDir, String(process.pid));
  const sharedHcFile = path.join(mapDir, "hc-t-shared");
  fs.writeFileSync(ownPidFile, JSON.stringify({ pid: process.pid, sessionFile: "/tmp/mine.jsonl" }), { mode: 0o600 });
  fs.writeFileSync(sharedHcFile, JSON.stringify({ pid: process.pid + 1000, sessionFile: "/tmp/newer.jsonl" }), { mode: 0o600 });

  cleanupSession();
  assert.equal(fs.existsSync(ownPidFile), false);
  assert.equal(fs.existsSync(sharedHcFile), true);

  // When hc-<id> belongs to process.pid, cleanup removes both
  fs.writeFileSync(ownPidFile, JSON.stringify({ pid: process.pid, sessionFile: "/tmp/mine.jsonl" }), { mode: 0o600 });
  fs.writeFileSync(sharedHcFile, JSON.stringify({ pid: process.pid, sessionFile: "/tmp/mine.jsonl" }), { mode: 0o600 });

  cleanupSession();
  assert.equal(fs.existsSync(ownPidFile), false);
  assert.equal(fs.existsSync(sharedHcFile), false);
});

test("7. extension lifecycle hooks record maps, reject traversal IDs, prune on start, and clean up", (t) => {
  const root = makeTempDir(t);
  const xdg = path.join(root, "xdg");
  const mapDir = path.join(xdg, "herdr-pi");
  const deadPid = getDeadPid();

  const pi = createMockPi();
  herdrSessionMap(pi);
  assert.deepEqual([...pi.handlers.keys()].sort(), [
    "agent_start",
    "session_shutdown",
    "session_start",
  ]);

  // Pre-seed dead entry inside mapDir to verify session_start prunes it
  assert.equal(ensureSecureDir(mapDir), true);
  const deadFile = path.join(mapDir, String(deadPid));
  fs.writeFileSync(deadFile, JSON.stringify({ pid: deadPid, sessionFile: "/tmp/old.jsonl" }), { mode: 0o600 });

  // Traversal HC_TERMINAL_ID writes only <pid> and nothing outside mapDir
  withEnv(t, { XDG_RUNTIME_DIR: xdg, HC_TERMINAL_ID: "../outside" });
  const ctx = {
    cwd: "/tmp/proj",
    sessionManager: { getSessionFile: () => "/tmp/s1.jsonl" },
  };
  pi.handlers.get("session_start")({}, ctx);
  assert.equal(fs.existsSync(deadFile), false);
  assert.equal(fs.existsSync(path.join(xdg, "hc-outside")), false);
  const pidMap = JSON.parse(fs.readFileSync(path.join(mapDir, String(process.pid)), "utf8"));
  assert.equal(pidMap.sessionFile, "/tmp/s1.jsonl");
  assert.equal(pidMap.hcTerminalId, null);

  // agent_start with valid HC_TERMINAL_ID updates both maps without pruning
  withEnv(t, { XDG_RUNTIME_DIR: xdg, HC_TERMINAL_ID: "t1g" });
  fs.writeFileSync(deadFile, JSON.stringify({ pid: deadPid, sessionFile: "/tmp/old2.jsonl" }), { mode: 0o600 });
  pi.handlers.get("agent_start")({}, {
    cwd: "/tmp/proj",
    sessionManager: { getSessionFile: () => "/tmp/s2.jsonl" },
  });
  assert.equal(fs.existsSync(deadFile), true);
  const hcMap = JSON.parse(fs.readFileSync(path.join(mapDir, "hc-t1g"), "utf8"));
  assert.equal(hcMap.sessionFile, "/tmp/s2.jsonl");
  assert.equal(hcMap.pid, process.pid);
  assert.equal(hcMap.hcTerminalId, "t1g");

  // session_shutdown removes own maps
  pi.handlers.get("session_shutdown")({}, ctx);
  assert.equal(fs.existsSync(path.join(mapDir, String(process.pid))), false);
  assert.equal(fs.existsSync(path.join(mapDir, "hc-t1g")), false);
});
