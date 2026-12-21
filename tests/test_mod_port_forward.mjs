import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

import { resetHerdrTestEnv } from "./_herdr_loader.mjs";

const logicMod = await import("../herdr/mods/port-forward/logic.js");
const linkMod = await import("../herdr/mods/port-forward/link.js");

const {
  buildForwardUrl,
  buildSupervisorCommand,
  chooseLocalPort,
  classifyLinkClick,
  forwardScriptPath,
  isBindFailureText,
} = logicMod;
const { handleLink, runHc, waitForForwardReady } = linkMod;

test("mod.json link_handlers pattern matches localhost, 127.0.0.1, [::1] and skips external hosts", () => {
  const modJsonPath = path.join(process.cwd(), "herdr", "mods", "port-forward", "mod.json");
  const modJson = JSON.parse(fs.readFileSync(modJsonPath, "utf8"));
  assert.equal(modJson.place, "none");
  assert.equal(modJson.link_handlers.length, 1);
  assert.equal(modJson.link_handlers[0].kind, "url");

  const rawPat = modJson.link_handlers[0].pattern;
  assert.ok(rawPat.startsWith("(?i)"));
  const re = new RegExp(rawPat.slice(4), "i");

  for (const ok of [
    "http://localhost:5173",
    "http://localhost:5173/app?tab=2#top",
    "https://localhost:8443/",
    "http://localhost/health",
    "http://127.0.0.1:8080/api?x=1",
    "http://[::1]:3000/hello",
  ]) {
    assert.ok(re.test(ok), `expected match for ${ok}`);
  }

  for (const no of [
    "https://example.com:5173/",
    "http://localhost.example.com:5173/",
    "http://10.0.0.5:3000/",
    "ftp://localhost:21/",
  ]) {
    assert.equal(re.test(no), false, `expected no match for ${no}`);
  }
});

test("handleLink returns pass in checking() mode without spawning anything", async () => {
  const env = resetHerdrTestEnv({ checking: true });
  const res = await handleLink({
    link: { kind: "url", raw: "http://localhost:5173/", url: "http://localhost:5173/" },
    source: { terminal: "box/t3", machine: "box", cwd: "/tmp", pane: "p1", tab: "tb1", space: "sp1" },
  });
  assert.equal(res, "pass");
  assert.equal(env.hcCalls.length, 0);
  assert.equal(env.execCalls.length, 0);
});

test("handleLink returns pass for local terminals and non-localhost URLs", async () => {
  const env = resetHerdrTestEnv();

  assert.equal(
    await handleLink({
      link: { kind: "url", raw: "http://localhost:5173", url: "http://localhost:5173" },
      source: { terminal: "t1", machine: null, cwd: "/tmp", pane: "p1", tab: "tb1", space: "sp1" },
    }),
    "pass",
  );
  assert.equal(
    await handleLink({
      link: { kind: "url", raw: "https://github.com/org/repo", url: "https://github.com/org/repo" },
      source: { terminal: "box/t3", machine: "box", cwd: "/tmp", pane: "p1", tab: "tb1", space: "sp1" },
    }),
    "pass",
  );
  assert.equal(
    await handleLink({
      link: { kind: "url", raw: "http://localhost.evil.com:5173", url: "http://localhost.evil.com:5173" },
      source: { terminal: "box/t3", machine: "box", cwd: "/tmp", pane: "p1", tab: "tb1", space: "sp1" },
    }),
    "pass",
  );
  assert.equal(
    await handleLink({
      link: { kind: "file", raw: "/tmp/index.html", path: "/tmp/index.html" },
      source: { terminal: "box/t3", machine: "box", cwd: "/tmp", pane: "p1", tab: "tb1", space: "sp1" },
    }),
    "pass",
  );
  assert.equal(env.hcCalls.length, 0);
  assert.equal(env.execCalls.length, 0);
});

test("classifyLinkClick accepts localhost, 127.0.0.1, [::1] and preserves path/query/hash", () => {
  const c1 = classifyLinkClick({
    link: { kind: "url", url: "http://localhost:5173/dash/view?tab=2&x=y#sec" },
    source: { terminal: "t3", machine: "dev-box" },
  });
  assert.equal(c1.action, "forward");
  assert.equal(c1.machine, "dev-box");
  assert.equal(c1.sourceTerminal, "dev-box/t3");
  assert.equal(c1.remotePort, 5173);
  assert.equal(c1.pathAndQuery, "/dash/view?tab=2&x=y#sec");
  assert.equal(buildForwardUrl(c1.scheme, 5174, c1.pathAndQuery), "http://127.0.0.1:5174/dash/view?tab=2&x=y#sec");

  const c2 = classifyLinkClick({
    link: { kind: "url", url: "http://[::1]:3000/api?v=1" },
    source: { terminal: "dev-box/t4", machine: "dev-box" },
  });
  assert.equal(c2.action, "forward");
  assert.equal(c2.sourceTerminal, "dev-box/t4");
  assert.equal(c2.remotePort, 3000);
  assert.equal(c2.pathAndQuery, "/api?v=1");

  const c3 = classifyLinkClick({
    link: { kind: "url", url: "https://127.0.0.1/status" },
    source: { terminal: "dev-box/t5", machine: "dev-box" },
  });
  assert.equal(c3.action, "forward");
  assert.equal(c3.scheme, "https:");
  assert.equal(c3.remotePort, 443);

  assert.equal(isBindFailureText("bind [127.0.0.1]:5173: Address already in use"), true);
  assert.equal(isBindFailureText("ssh: Could not resolve hostname nope"), false);
});

test("handleLink starts hc --bg forward using machine target, preserves path/query, and opens browser", async () => {
  const env = resetHerdrTestEnv({
    home: "/Users/tester",
    appHome: "/Users/tester/.config/herdr-app",
    window: {
      platform: "macos",
      titlebar: "system",
      buttons: false,
      maximized: false,
      fullscreen: false,
      active: true,
      visible: true,
    },
    netConnectImpl: async () => {
      throw new Error("ECONNREFUSED");
    },
    hcImpl: async (args) => {
      if (args[0] === "machine" && args[1] === "ls") {
        return {
          code: 0,
          stdout: JSON.stringify({
            machines: [{ name: "dev-box", target: "user@dev-box.internal", state: "connected" }],
          }),
          stderr: "",
        };
      }
      if (args[0] === "ls") {
        return { code: 0, stdout: JSON.stringify({ terminals: [] }), stderr: "" };
      }
      if (args[0] === "run") {
        return { code: 0, stdout: JSON.stringify({ address: "t99" }), stderr: "" };
      }
      if (args[0] === "read" && args[1] === "t99") {
        return { code: 0, stdout: "READY 127.0.0.1:5173 -> dev-box:localhost:5173\n", stderr: "" };
      }
      return { code: 0, stdout: "{}", stderr: "" };
    },
    execImpl: async (cmd, args) => {
      if (cmd === "python3" && args[0] === "--version") {
        return { code: 0, stdout: "Python 3.13.0", stderr: "" };
      }
      if (cmd === "open") {
        return { code: 0, stdout: "", stderr: "" };
      }
      return { code: 1, stdout: "", stderr: "unexpected" };
    },
  });

  const res = await handleLink({
    link: {
      kind: "url",
      raw: "http://localhost:5173/docs/page?q=hello&n=1#top",
      url: "http://localhost:5173/docs/page?q=hello&n=1#top",
    },
    source: { terminal: "dev-box/t3", machine: "dev-box", cwd: "/srv/app", pane: "p1", tab: "tb1", space: "sp1" },
  });

  assert.equal(res, "handled");
  assert.equal(env.notifyCalls.length, 0);
  assert.equal(env.execCalls.some((c) => c.args?.includes("--wait-ready")), false);
  assert.equal(env.hcCalls.some((c) => c.args[0] === "read" && c.args[1] === "t99"), true);

  const runCall = env.hcCalls.find((c) => c.args[0] === "run");
  assert.ok(runCall, "expected hc run --bg call");
  assert.ok(runCall.args.includes("--bg"));
  assert.ok(runCall.args.includes("--rm"));
  assert.ok(runCall.args.includes("herdr.port_forward=1"));
  assert.ok(runCall.args.includes("herdr.pf.machine=dev-box"));
  assert.ok(runCall.args.includes("herdr.pf.remote_port=5173"));
  assert.ok(runCall.args.includes("herdr.pf.local_port=5173"));
  assert.ok(runCall.args.includes("herdr.pf.source=dev-box/t3"));
  assert.ok(runCall.args.includes("user@dev-box.internal"));
  assert.ok(runCall.args.includes("/Users/tester/.config/herdr-app/mods/port-forward/forward.py"));

  const openCall = env.execCalls.find((c) => c.cmd === "open");
  assert.deepEqual(openCall.args, ["http://127.0.0.1:5173/docs/page?q=hello&n=1#top"]);
});

test("handleLink reuses a live forward for same machine and port without spawning hc run", async () => {
  const closedSockets = [];
  const env = resetHerdrTestEnv({
    netConnectImpl: async (host, port) => {
      if (host === "127.0.0.1" && port === 5179) {
        return {
          close() {
            closedSockets.push(port);
          },
        };
      }
      throw new Error("ECONNREFUSED");
    },
    hcImpl: async (args) => {
      if (args[0] === "machine" && args[1] === "ls") {
        return {
          code: 0,
          stdout: JSON.stringify({ machines: [{ name: "dev-box", target: "dev-box" }] }),
          stderr: "",
        };
      }
      if (args[0] === "ls") {
        return {
          code: 0,
          stdout: JSON.stringify({
            terminals: [
              { address: "other-viewer/t8", state: "live" },
              { address: "t50", state: "live" },
            ],
          }),
          stderr: "",
        };
      }
      if (args[0] === "get" && args[1] === "t50") {
        return {
          code: 0,
          stdout: JSON.stringify({
            address: "t50",
            state: "live",
            labels: {
              "herdr.port_forward": "1",
              "herdr.pf.machine": "dev-box",
              "herdr.pf.remote_port": "5173",
              "herdr.pf.local_port": "5179",
              "herdr.pf.source": "dev-box/t3",
            },
          }),
          stderr: "",
        };
      }
      if (args[0] === "get" && args[1] === "dev-box/t3") {
        return {
          code: 0,
          stdout: JSON.stringify({ address: "dev-box/t3", state: "live", status: "done" }),
          stderr: "",
        };
      }
      return { code: 1, stdout: "", stderr: "unexpected" };
    },
    execImpl: async (cmd) => {
      if (cmd === "open") return { code: 0, stdout: "", stderr: "" };
      return { code: 1, stdout: "", stderr: "unexpected" };
    },
  });

  const res = await handleLink({
    link: { kind: "url", url: "http://127.0.0.1:5173/second?foo=bar" },
    source: { terminal: "dev-box/t4", machine: "dev-box" },
  });

  assert.equal(res, "handled");
  assert.deepEqual(closedSockets, [5179]);
  assert.equal(env.hcCalls.some((c) => c.args[0] === "run"), false);
  const openCall = env.execCalls.find((c) => c.cmd === "open");
  assert.deepEqual(openCall.args, ["http://127.0.0.1:5179/second?foo=bar"]);
});

test("handleLink falls back to another local port when preferred port is busy", async () => {
  const probed = [];
  const chosen = await chooseLocalPort(5173, async (port) => {
    probed.push(port);
    return port === 5173 || port === 5174;
  });
  assert.deepEqual(probed, [5173, 5174, 5175]);
  assert.equal(chosen, 5175);

  const env = resetHerdrTestEnv({
    netConnectImpl: async (_host, port) => {
      if (port === 5173) {
        return { close() {} };
      }
      throw new Error("ECONNREFUSED");
    },
    hcImpl: async (args) => {
      if (args[0] === "machine" && args[1] === "ls") {
        return {
          code: 0,
          stdout: JSON.stringify({ machines: [{ name: "dev-box", target: "dev-box" }] }),
          stderr: "",
        };
      }
      if (args[0] === "ls") {
        return { code: 0, stdout: JSON.stringify({ terminals: [] }), stderr: "" };
      }
      if (args[0] === "run") {
        return { code: 0, stdout: JSON.stringify({ address: "t77" }), stderr: "" };
      }
      if (args[0] === "read" && args[1] === "t77") {
        return { code: 0, stdout: "READY 127.0.0.1:5174 -> dev-box:localhost:5173\n", stderr: "" };
      }
      return { code: 0, stdout: "{}", stderr: "" };
    },
    execImpl: async (cmd, args) => {
      if (cmd === "python3" && args[0] === "--version") return { code: 0, stdout: "Python 3.13", stderr: "" };
      if (cmd === "open") return { code: 0, stdout: "", stderr: "" };
      return { code: 1, stdout: "", stderr: "" };
    },
  });

  const res = await handleLink({
    link: { kind: "url", url: "http://localhost:5173/app?x=1" },
    source: { terminal: "dev-box/t3", machine: "dev-box" },
  });

  assert.equal(res, "handled");
  const runCall = env.hcCalls.find((c) => c.args[0] === "run");
  assert.ok(runCall.args.includes("herdr.pf.local_port=5174"));
  const openCall = env.execCalls.find((c) => c.cmd === "open");
  assert.deepEqual(openCall.args, ["http://127.0.0.1:5174/app?x=1"]);
});

test("handleLink retries with --free-port when ssh reports bind_failed", async () => {
  const runLocalPorts = [];
  const env = resetHerdrTestEnv({
    netConnectImpl: async () => {
      throw new Error("ECONNREFUSED");
    },
    hcImpl: async (args) => {
      if (args[0] === "machine" && args[1] === "ls") {
        return {
          code: 0,
          stdout: JSON.stringify({ machines: [{ name: "dev-box", target: "dev-box" }] }),
          stderr: "",
        };
      }
      if (args[0] === "ls") {
        return { code: 0, stdout: JSON.stringify({ terminals: [] }), stderr: "" };
      }
      if (args[0] === "run") {
        const idx = args.indexOf("--local-port");
        runLocalPorts.push(Number(args[idx + 1]));
        return { code: 0, stdout: JSON.stringify({ address: `t${runLocalPorts.length}` }), stderr: "" };
      }
      if (args[0] === "read" && args[1] === "t1") {
        return { code: 0, stdout: "BIND_FAILED\nERROR: Address already in use\n", stderr: "" };
      }
      if (args[0] === "read" && args[1] === "t2") {
        return { code: 0, stdout: "READY 127.0.0.1:49152 -> dev-box:localhost:5173\n", stderr: "" };
      }
      return { code: 0, stdout: "{}", stderr: "" };
    },
    execImpl: async (cmd, args) => {
      if (cmd === "python3" && args[0] === "--version") return { code: 0, stdout: "Python 3.13", stderr: "" };
      if (cmd === "python3" && args.includes("--free-port")) return { code: 0, stdout: "49152\n", stderr: "" };
      if (cmd === "open") return { code: 0, stdout: "", stderr: "" };
      return { code: 1, stdout: "", stderr: "" };
    },
  });

  const res = await handleLink({
    link: { kind: "url", url: "http://localhost:5173/" },
    source: { terminal: "dev-box/t3", machine: "dev-box" },
  });

  assert.equal(res, "handled");
  assert.deepEqual(runLocalPorts, [5173, 49152]);
  assert.equal(env.execCalls.some((c) => c.args?.includes("--wait-ready")), false);
  const openCall = env.execCalls.find((c) => c.cmd === "open");
  assert.deepEqual(openCall.args, ["http://127.0.0.1:49152/"]);
});

test("handleLink does not reuse a forward whose source terminal has finished", async () => {
  const env = resetHerdrTestEnv({
    netConnectImpl: async (_host, port) => {
      if (port === 5179) return { close() {} };
      throw new Error("ECONNREFUSED");
    },
    hcImpl: async (args) => {
      if (args[0] === "machine" && args[1] === "ls") {
        return { code: 0, stdout: JSON.stringify({ machines: [{ name: "dev-box", target: "dev-box" }] }), stderr: "" };
      }
      if (args[0] === "ls") {
        return { code: 0, stdout: JSON.stringify({ terminals: [{ address: "t50", state: "live" }] }), stderr: "" };
      }
      if (args[0] === "get" && args[1] === "t50") {
        return {
          code: 0,
          stdout: JSON.stringify({
            address: "t50",
            state: "live",
            labels: {
              "herdr.port_forward": "1",
              "herdr.pf.machine": "dev-box",
              "herdr.pf.remote_port": "5173",
              "herdr.pf.local_port": "5179",
              "herdr.pf.source": "dev-box/t3",
            },
          }),
          stderr: "",
        };
      }
      if (args[0] === "get" && args[1] === "dev-box/t3") {
        return { code: 0, stdout: JSON.stringify({ address: "dev-box/t3", state: "finished", status: null }), stderr: "" };
      }
      if (args[0] === "run") {
        return { code: 0, stdout: JSON.stringify({ address: "t51" }), stderr: "" };
      }
      if (args[0] === "read" && args[1] === "t51") {
        return { code: 0, stdout: "READY 127.0.0.1:5173 -> dev-box:localhost:5173\n", stderr: "" };
      }
      return { code: 0, stdout: "{}", stderr: "" };
    },
    execImpl: async (cmd, args) => {
      if (cmd === "python3" && args[0] === "--version") return { code: 0, stdout: "Python 3.13", stderr: "" };
      if (cmd === "open") return { code: 0, stdout: "", stderr: "" };
      return { code: 1, stdout: "", stderr: "" };
    },
  });

  const res = await handleLink({
    link: { kind: "url", url: "http://localhost:5173/app" },
    source: { terminal: "dev-box/t4", machine: "dev-box" },
  });
  assert.equal(res, "handled");
  assert.equal(env.hcCalls.some((c) => c.args[0] === "run"), true);
  const openCall = env.execCalls.find((c) => c.cmd === "open");
  assert.deepEqual(openCall.args, ["http://127.0.0.1:5173/app"]);
});

test("port-forward runHc and waitForForwardReady enforce timeouts and poll hc read cleanly", async () => {
  const env = resetHerdrTestEnv({
    hcImpl: () => new Promise(() => {}),
  });
  await assert.rejects(
    () => runHc(["machine", "ls", "--json"], { timeoutMs: 20, sleep: () => Promise.resolve() }),
    /timed out after 20ms/,
  );

  // waitForForwardReady polls hc read until READY arrives
  let reads = 0;
  env.hcImpl = async (args) => {
    if (args[0] === "read") {
      reads += 1;
      if (reads < 2) return { code: 0, stdout: "", stderr: "" };
      return { code: 0, stdout: "READY 127.0.0.1:5173\n", stderr: "" };
    }
    if (args[0] === "get") {
      return { code: 0, stdout: JSON.stringify({ address: "t1", state: "live" }), stderr: "" };
    }
    return { code: 0, stdout: "", stderr: "" };
  };
  const readyRes = await waitForForwardReady({
    fwdAddr: "t1",
    timeoutMs: 2000,
    pollIntervalMs: 5,
    sleep: () => Promise.resolve(),
  });
  assert.deepEqual(readyRes, { ok: true, address: "t1" });
  assert.equal(reads, 2);

  // Early exit without ERROR line reports failure
  env.hcImpl = async (args) => {
    if (args[0] === "read") return { code: 0, stdout: "", stderr: "" };
    if (args[0] === "get") return { code: 0, stdout: JSON.stringify({ address: "t1", state: "finished" }), stderr: "" };
    return { code: 0, stdout: "", stderr: "" };
  };
  const exitedRes = await waitForForwardReady({
    fwdAddr: "t1",
    timeoutMs: 2000,
    pollIntervalMs: 5,
    sleep: () => Promise.resolve(),
  });
  assert.equal(exitedRes.ok, false);
  assert.equal(exitedRes.bindFailed, false);
  assert.match(exitedRes.error, /exited before becoming ready/i);

  // Hung hc read hits maxPolls/timeout cleanly instead of hanging
  env.hcImpl = () => new Promise(() => {});
  const hungRes = await waitForForwardReady({
    fwdAddr: "t1",
    timeoutMs: 1000,
    pollIntervalMs: 5,
    maxPolls: 2,
    sleep: () => Promise.resolve(),
  });
  assert.equal(hungRes.ok, false);
  assert.match(hungRes.error, /Timed out/);
});

test("handleLink notifies on missing machine target without leaking setTimeout", async () => {
  const env = resetHerdrTestEnv({
    hcImpl: async (args) => {
      if (args[0] === "machine" && args[1] === "ls") {
        return { code: 0, stdout: JSON.stringify({ machines: [] }), stderr: "" };
      }
      return { code: 0, stdout: "{}", stderr: "" };
    },
  });

  const res = await handleLink({
    link: { kind: "url", url: "http://localhost:5173" },
    source: { terminal: "ghost/t1", machine: "ghost" },
  });

  assert.equal(res, "handled");
  assert.equal(env.notifyCalls.length, 1);
  assert.equal(env.notifyCalls[0].level, "error");
});

test("Windows handleLink uses forward.ps1 via PowerShell without calling Python stub and supports --free-port retry", async () => {
  assert.equal(
    forwardScriptPath("C:\\Users\\tester\\.config\\herdr-app\\", "windows"),
    "C:\\Users\\tester\\.config\\herdr-app\\mods\\port-forward\\forward.ps1",
  );
  assert.equal(
    forwardScriptPath("/Users/tester/.config/herdr-app/", "macos"),
    "/Users/tester/.config/herdr-app/mods/port-forward/forward.py",
  );
  assert.deepEqual(
    buildSupervisorCommand(
      "powershell",
      "C:\\Users\\tester\\.config\\herdr-app\\mods\\port-forward\\forward.ps1",
      "windows",
      ["--free-port"],
    ),
    {
      cmd: "powershell",
      args: [
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        "C:\\Users\\tester\\.config\\herdr-app\\mods\\port-forward\\forward.ps1",
        "--free-port",
      ],
    },
  );

  const runLocalPorts = [];
  const env = resetHerdrTestEnv({
    home: "C:\\Users\\tester",
    appHome: "C:\\Users\\tester\\.config\\herdr-app",
    window: {
      platform: "windows",
      titlebar: "system",
      buttons: false,
      maximized: false,
      fullscreen: false,
      active: true,
      visible: true,
    },
    netConnectImpl: async () => {
      throw new Error("ECONNREFUSED");
    },
    hcImpl: async (args) => {
      if (args[0] === "machine" && args[1] === "ls") {
        return {
          code: 0,
          stdout: JSON.stringify({ machines: [{ name: "dev-box", target: "dev-box" }] }),
          stderr: "",
        };
      }
      if (args[0] === "ls") {
        return { code: 0, stdout: JSON.stringify({ terminals: [] }), stderr: "" };
      }
      if (args[0] === "run") {
        const idx = args.indexOf("--local-port");
        runLocalPorts.push(Number(args[idx + 1]));
        return { code: 0, stdout: JSON.stringify({ address: `t${runLocalPorts.length}` }), stderr: "" };
      }
      if (args[0] === "read" && args[1] === "t1") {
        return { code: 0, stdout: "BIND_FAILED\nERROR: Address already in use\n", stderr: "" };
      }
      if (args[0] === "read" && args[1] === "t2") {
        return { code: 0, stdout: "READY 127.0.0.1:52100 -> dev-box:localhost:5173\n", stderr: "" };
      }
      return { code: 0, stdout: "{}", stderr: "" };
    },
    execImpl: async (cmd, args) => {
      if (cmd === "python" || cmd === "python3" || cmd === "py") {
        return { code: 9009, stdout: "", stderr: "Python was not found; run without arguments to install from the Microsoft Store." };
      }
      if (cmd === "powershell" && args.includes("exit 0")) {
        return { code: 0, stdout: "", stderr: "" };
      }
      if (cmd === "powershell" && args.includes("--free-port")) {
        return { code: 0, stdout: "52100\r\n", stderr: "" };
      }
      if (cmd === "powershell" && args.some((a) => String(a).includes("Start-Process"))) {
        return { code: 0, stdout: "", stderr: "" };
      }
      return { code: 1, stdout: "", stderr: "unexpected" };
    },
  });

  const res = await handleLink({
    link: { kind: "url", url: "http://localhost:5173/dash?x=1" },
    source: { terminal: "dev-box/t3", machine: "dev-box" },
  });

  assert.equal(res, "handled");
  assert.equal(env.notifyCalls.length, 0);
  assert.equal(
    env.execCalls.some((c) => ["python", "python3", "py"].includes(c.cmd)),
    false,
    "Windows link handler must not invoke Python stub candidates",
  );
  assert.deepEqual(runLocalPorts, [5173, 52100]);

  const runCall = env.hcCalls.find((c) => c.args[0] === "run");
  assert.ok(runCall);
  const sepIdx = runCall.args.indexOf("--");
  assert.deepEqual(runCall.args.slice(sepIdx + 1, sepIdx + 7), [
    "powershell",
    "-NoProfile",
    "-ExecutionPolicy",
    "Bypass",
    "-File",
    "C:\\Users\\tester\\.config\\herdr-app\\mods\\port-forward\\forward.ps1",
  ]);

  const openCall = env.execCalls.find((c) => c.cmd === "powershell" && c.args.some((a) => String(a).includes("Start-Process")));
  assert.ok(openCall);
  assert.ok(openCall.args.join(" ").includes("http://127.0.0.1:52100/dash?x=1"));
});

test("Windows handleLink falls back to pwsh and notifies when PowerShell is unavailable", async () => {
  const envPwsh = resetHerdrTestEnv({
    appHome: "C:\\Users\\tester\\.config\\herdr-app",
    window: {
      platform: "windows",
      titlebar: "system",
      buttons: false,
      maximized: false,
      fullscreen: false,
      active: true,
      visible: true,
    },
    netConnectImpl: async () => {
      throw new Error("ECONNREFUSED");
    },
    hcImpl: async (args) => {
      if (args[0] === "machine" && args[1] === "ls") {
        return { code: 0, stdout: JSON.stringify({ machines: [{ name: "dev-box", target: "dev-box" }] }), stderr: "" };
      }
      if (args[0] === "ls") return { code: 0, stdout: JSON.stringify({ terminals: [] }), stderr: "" };
      if (args[0] === "run") return { code: 0, stdout: JSON.stringify({ address: "t1" }), stderr: "" };
      if (args[0] === "read") return { code: 0, stdout: "READY 127.0.0.1:5173\n", stderr: "" };
      return { code: 0, stdout: "{}", stderr: "" };
    },
    execImpl: async (cmd, args) => {
      if (cmd === "powershell" && args.includes("exit 0")) return { code: 1, stdout: "", stderr: "missing" };
      if (cmd === "pwsh" && args.includes("exit 0")) return { code: 0, stdout: "", stderr: "" };
      if (cmd === "pwsh" && args.some((a) => String(a).includes("Start-Process"))) return { code: 0, stdout: "", stderr: "" };
      return { code: 1, stdout: "", stderr: "" };
    },
  });

  assert.equal(
    await handleLink({
      link: { kind: "url", url: "http://localhost:5173/" },
      source: { terminal: "dev-box/t3", machine: "dev-box" },
    }),
    "handled",
  );
  const runCall = envPwsh.hcCalls.find((c) => c.args[0] === "run");
  assert.equal(runCall.args[runCall.args.indexOf("--") + 1], "pwsh");
  const openNew = envPwsh.execCalls.find((c) => c.cmd === "pwsh" && c.args.some((a) => String(a).includes("Start-Process")));
  assert.ok(openNew, "new-forward path must invoke pwsh to open browser");
  assert.equal(
    envPwsh.execCalls.some((c) => c.cmd === "powershell" && c.args.some((a) => String(a).includes("Start-Process"))),
    false,
  );

  // Reusable-forward fast path must also discover and use pwsh when powershell is missing (C-180).
  const envReusePwsh = resetHerdrTestEnv({
    appHome: "C:\\Users\\tester\\.config\\herdr-app",
    window: {
      platform: "windows",
      titlebar: "system",
      buttons: false,
      maximized: false,
      fullscreen: false,
      active: true,
      visible: true,
    },
    netConnectImpl: async (_host, port) => {
      if (port === 5179) return { close() {} };
      throw new Error("ECONNREFUSED");
    },
    hcImpl: async (args) => {
      if (args[0] === "machine" && args[1] === "ls") {
        return { code: 0, stdout: JSON.stringify({ machines: [{ name: "dev-box", target: "dev-box" }] }), stderr: "" };
      }
      if (args[0] === "ls") {
        return { code: 0, stdout: JSON.stringify({ terminals: [{ address: "t50", state: "live" }] }), stderr: "" };
      }
      if (args[0] === "get" && args[1] === "t50") {
        return {
          code: 0,
          stdout: JSON.stringify({
            address: "t50",
            state: "live",
            labels: {
              "herdr.port_forward": "1",
              "herdr.pf.machine": "dev-box",
              "herdr.pf.remote_port": "5173",
              "herdr.pf.local_port": "5179",
              "herdr.pf.source": "dev-box/t3",
            },
          }),
          stderr: "",
        };
      }
      if (args[0] === "get" && args[1] === "dev-box/t3") {
        return { code: 0, stdout: JSON.stringify({ address: "dev-box/t3", state: "live" }), stderr: "" };
      }
      return { code: 0, stdout: "{}", stderr: "" };
    },
    execImpl: async (cmd, args) => {
      if (cmd === "powershell" && args.includes("exit 0")) return { code: 1, stdout: "", stderr: "missing" };
      if (cmd === "pwsh" && args.includes("exit 0")) return { code: 0, stdout: "", stderr: "" };
      if (cmd === "pwsh" && args.some((a) => String(a).includes("Start-Process"))) return { code: 0, stdout: "", stderr: "" };
      return { code: 1, stdout: "", stderr: "" };
    },
  });
  assert.equal(
    await handleLink({
      link: { kind: "url", url: "http://localhost:5173/reused" },
      source: { terminal: "dev-box/t4", machine: "dev-box" },
    }),
    "handled",
  );
  assert.equal(envReusePwsh.notifyCalls.length, 0);
  const openReuse = envReusePwsh.execCalls.find((c) => c.cmd === "pwsh" && c.args.some((a) => String(a).includes("Start-Process")));
  assert.ok(openReuse, "reusable-forward path must invoke pwsh to open browser");
  assert.equal(
    envReusePwsh.execCalls.some((c) => c.cmd === "powershell" && c.args.some((a) => String(a).includes("Start-Process"))),
    false,
  );

  const envMissing = resetHerdrTestEnv({
    window: {
      platform: "windows",
      titlebar: "system",
      buttons: false,
      maximized: false,
      fullscreen: false,
      active: true,
      visible: true,
    },
    hcImpl: async (args) => {
      if (args[0] === "machine" && args[1] === "ls") {
        return { code: 0, stdout: JSON.stringify({ machines: [{ name: "dev-box", target: "dev-box" }] }), stderr: "" };
      }
      if (args[0] === "ls") return { code: 0, stdout: JSON.stringify({ terminals: [] }), stderr: "" };
      return { code: 0, stdout: "{}", stderr: "" };
    },
    execImpl: async () => ({ code: 1, stdout: "", stderr: "not found" }),
  });

  assert.equal(
    await handleLink({
      link: { kind: "url", url: "http://localhost:5173/" },
      source: { terminal: "dev-box/t3", machine: "dev-box" },
    }),
    "handled",
  );
  assert.equal(envMissing.notifyCalls.length, 1);
  assert.match(envMissing.notifyCalls[0].body, /PowerShell is required on Windows/);
});
