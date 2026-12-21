import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import { resetHerdrTestEnv, findById, collectText } from "./_mod_test_helpers.mjs";

const voiceAgentMod = await import("../plugins/voice-agent/mods/voice-agent/main.js");
const voiceAgentsMod = await import("../plugins/voice-agent/mods/voice-agent-agents/main.js");
const voiceVoicesMod = await import("../plugins/voice-agent/mods/voice-agent-voices/main.js");

const VoiceAgent = voiceAgentMod.default;
const VoiceAgentAgents = voiceAgentsMod.default;
const VoiceAgentVoices = voiceVoicesMod.default;

function sampleAgents() {
  return [
    {
      address: "t1",
      pane: "p1",
      space: "sp1",
      space_name: "work",
      tab: "tb1",
      tab_index: 1,
      tab_name: "1",
      status: "idle",
      app: "pi",
      program: { key: "pi", name: "Pi", icon: "icons/pi.svg", tint: true },
      title: "pi - work",
      pane_name: null,
      focused: true,
    },
    {
      address: "remote-1/t2",
      pane: "remote-1/p2",
      space: "remote-1/sp2",
      space_name: "api-service",
      tab: "remote-1/tb2",
      tab_index: 1,
      tab_name: "1",
      status: "working",
      app: "claude-code",
      program: { key: "claude", name: "Claude Code", icon: "icons/claude.svg", tint: false },
      title: "ITHELP-42",
      pane_name: null,
      focused: false,
    },
  ];
}

function sampleSpaces() {
  return [
    { id: "sp1", name: "work", machine: null, branch: "main", active: true },
    { id: "remote-1/sp2", name: "api-service", machine: "remote-1", branch: "feat", active: false },
  ];
}

test("checking() mode skips process spawning across all three mods", async () => {
  for (const ModClass of [VoiceAgent, VoiceAgentAgents, VoiceAgentVoices]) {
    const env = resetHerdrTestEnv({
      checking: true,
      agents: sampleAgents(),
      spaces: sampleSpaces(),
    });
    const view = new ModClass();
    view.init({}, env.createCx());
    await env.flushSpawns();
    assert.equal(env.execCalls.length, 0);
    assert.equal(env.timers.length, 0);
    const tree = view.render(env.createCx());
    assert.ok(tree);
  }
});

test("agents are OFF by default and disabled spool replies do not summarize or queue", async () => {
  const env = resetHerdrTestEnv({
    agents: sampleAgents(),
    spaces: sampleSpaces(),
    focused: { space: "sp1", tab: "tb1", pane: "p1", terminal: "t1", agent: "t1" },
    watchFolderImpl: () => Promise.reject(new Error("stop")),
    nextCommandImpl: () => Promise.reject(new Error("stop")),
    execImpl: async (cmd, args) => {
      if (args?.[0]?.endsWith("say.py") && args?.[1] === "--check") {
        return { code: 0, stdout: JSON.stringify({ ok: true, bifrost_key: true }), stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const view = new VoiceAgent();
  view.init({}, env.createCx());
  await env.flushSpawns();

  assert.equal(view.scope(), "selected");
  assert.equal(view.isEnabled("t1"), false);
  assert.equal(view.isEnabled("remote-1/t2"), false);

  // Incoming long reply for disabled agent must not invoke summarize.py or queue into held
  view.reply({ terminal: "remote-1/t2", id: "1", text: "x".repeat(600), raw: "x".repeat(600) }, env.createCx());
  await env.flushSpawns();
  assert.equal(view.jobs.length, 0);
  assert.deepEqual(view.held, {});
  assert.equal(env.execCalls.some((c) => c.args?.some((a) => String(a).includes("summarize.py"))), false);

  const tree = view.render(env.createCx());
  const agentsBtn = findById(tree, "agents-btn");
  assert.ok(agentsBtn);
  assert.ok(collectText(agentsBtn).join(" ").includes("Agents: Off"));
  assert.ok(findById(tree, "read-last"));
});

test("Follow focused routes only the focused agent", async () => {
  const env = resetHerdrTestEnv({
    agents: sampleAgents(),
    spaces: sampleSpaces(),
    focused: { space: "sp1", tab: "tb1", pane: "p1", terminal: "t1", agent: "t1" },
    watchFolderImpl: () => Promise.reject(new Error("stop")),
    nextCommandImpl: () => Promise.reject(new Error("stop")),
    execImpl: async (cmd, args) => {
      if (args?.[0]?.endsWith("say.py") && args?.[1] === "--check") {
        return { code: 0, stdout: JSON.stringify({ ok: true, bifrost_key: true }), stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const view = new VoiceAgent();
  view.init({}, env.createCx());
  await env.flushSpawns();

  const tree = view.render(env.createCx());
  const followBtn = findById(tree, "follow-focused");
  followBtn._handlers.click({}, env.createCx());

  assert.equal(view.scope(), "focused");
  assert.equal(view.isEnabled("t1"), true);
  assert.equal(view.isEnabled("remote-1/t2"), false);
});

test("Read last extracts terminal output and triggers speech even when agent is off by default", async () => {
  const env = resetHerdrTestEnv({
    agents: sampleAgents(),
    spaces: sampleSpaces(),
    focused: { space: "sp1", tab: "tb1", pane: "p1", terminal: "t1", agent: "t1" },
    watchFolderImpl: () => Promise.reject(new Error("stop")),
    nextCommandImpl: () => Promise.reject(new Error("stop")),
    hcImpl: async (args) => {
      if (args[0] === "read") {
        return { code: 0, stdout: "Assistant response finished cleanly.", stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
    execImpl: async (cmd, args) => {
      if (args?.[0]?.endsWith("say.py") && args?.[1] === "--check") {
        return { code: 0, stdout: JSON.stringify({ ok: true, bifrost_key: true }), stderr: "" };
      }
      if (args?.[0]?.endsWith("read_last.py")) {
        return {
          code: 0,
          stdout: JSON.stringify({
            summary: "Finished cleanly.",
            full: "Assistant response finished cleanly. " + "More detail here. ".repeat(30),
          }),
          stderr: "",
        };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const view = new VoiceAgent();
  view.init({}, env.createCx());
  await env.flushSpawns();

  const tree = view.render(env.createCx());
  const readLastBtn = findById(tree, "read-last");
  assert.ok(readLastBtn);
  readLastBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();

  assert.equal(env.hcCalls.some((c) => c.args[0] === "read" && c.args[1] === "t1"), true);
  assert.equal(env.execCalls.some((c) => c.args?.[0]?.endsWith("read_last.py")), true);
  assert.ok(view.current);
  assert.equal(view.current.sentences[0], "Finished cleanly.");
  assert.equal(view.lastReply?.summarized, true);

  // Read all replays the full extracted reply without needing agent enabled
  const fullTree = view.render(env.createCx());
  const readAllBtn = findById(fullTree, "full");
  assert.ok(readAllBtn);
  readAllBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(view.lastReply?.summarized, false);
});

test("voice-agent-agents popup filters, toggles, and preserves explicit scroll height", async () => {
  const env = resetHerdrTestEnv({
    agents: sampleAgents(),
    spaces: sampleSpaces(),
    focused: { space: "sp1", tab: "tb1", pane: "p1", terminal: "t1", agent: "t1" },
  });

  const picker = new VoiceAgentAgents();
  picker.init({}, env.createCx());

  const tree = picker.render(env.createCx());
  const scrollEl = findById(tree, "agents-scroll");
  assert.ok(scrollEl);
  const heightCall = scrollEl._calls.find(([name]) => name === "h");
  assert.ok(heightCall && heightCall[1][0] >= 96, "agents-scroll must have explicit non-zero height");

  // Filter down to remote agent via InputState
  picker.input.set_value("ITHELP");
  picker.input._emit("change", {}, env.createCx());
  const filteredTree = picker.render(env.createCx());
  assert.equal(findById(filteredTree, "ag-t1"), null);
  const remoteRow = findById(filteredTree, "ag-remote-1/t2");
  assert.ok(remoteRow);

  // Enable shown selects only the filtered agent
  const enableShownBtn = findById(filteredTree, "act-shown");
  enableShownBtn._handlers.click({}, env.createCx());
  assert.deepEqual(env.sharedMap.get("voice-agent.on"), { "remote-1/t2": true });

  // Clear all resets selection back to empty
  const afterTree = picker.render(env.createCx());
  const clearBtn = findById(afterTree, "act-clear");
  clearBtn._handlers.click({}, env.createCx());
  assert.deepEqual(env.sharedMap.get("voice-agent.on"), {});
});

test("voice-agent-voices selects Bifrost Gemini model, voice, and Popup target", async () => {
  const env = resetHerdrTestEnv({
    agents: sampleAgents(),
    spaces: sampleSpaces(),
    watchFolderImpl: () => Promise.reject(new Error("stop")),
  });

  const voicesView = new VoiceAgentVoices();
  voicesView.init({}, env.createCx());
  await env.flushSpawns();

  const tree1 = voicesView.render(env.createCx());
  const modelPill = findById(tree1, "model-gemini-3.8-flash-tts");
  assert.ok(modelPill);
  modelPill._handlers.click({}, env.createCx());
  assert.equal(env.sharedMap.get("voice-agent.tts_model"), "gemini-3.8-flash-tts");

  // Open target Popup dropdown and pick remote agent
  const trigger = findById(tree1, "voice-target-trigger");
  assert.ok(trigger);
  trigger._handlers.click({}, env.createCx());
  const tree2 = voicesView.render(env.createCx());
  const scroll = findById(tree2, "voice-target-scroll");
  assert.ok(scroll);
  const hCall = scroll._calls.find(([name]) => name === "h");
  assert.ok(hCall && hCall[1][0] >= 60);

  const remoteItem = findById(tree2, "vt-remote-1/t2");
  assert.ok(remoteItem);
  remoteItem._handlers.click({}, env.createCx());
  assert.equal(voicesView.target, "remote-1/t2");

  const tree3 = voicesView.render(env.createCx());
  const puckBtn = findById(tree3, "use-gemini:Puck");
  assert.ok(puckBtn);
  puckBtn._handlers.click({}, env.createCx());
  assert.deepEqual(env.sharedMap.get("voice-agent.voices"), { "remote-1/t2": "gemini:Puck" });
});

test("Read last times out cleanly via cx.sleep when hc read hangs", async () => {
  const env = resetHerdrTestEnv({
    agents: sampleAgents(),
    spaces: sampleSpaces(),
    focused: { space: "sp1", tab: "tb1", pane: "p1", terminal: "t1", agent: "t1" },
    watchFolderImpl: () => Promise.reject(new Error("stop")),
    nextCommandImpl: () => Promise.reject(new Error("stop")),
    hcImpl: () => new Promise(() => {}),
    execImpl: async (cmd, args) => {
      if (args?.[0]?.endsWith("say.py") && args?.[1] === "--check") {
        return { code: 0, stdout: JSON.stringify({ ok: true, bifrost_key: true }), stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const view = new VoiceAgent();
  view.init({}, env.createCx());
  await env.flushSpawns();

  let sleepCount = 0;
  const cx = env.createCx();
  const origSpawn = cx.spawn;
  cx.spawn = (fn) =>
    origSpawn((asyncCx) => {
      asyncCx.sleep = () => {
        sleepCount += 1;
        return Promise.resolve();
      };
      return fn(asyncCx);
    });

  const tree = view.render(cx);
  findById(tree, "read-last")._handlers.click({}, cx);
  await env.flushSpawns();

  assert.ok(sleepCount >= 1);
  assert.equal(view.readingLast, null);
  assert.match(view.heard?.text || "", /Nothing to read/);
});

test("Universal hc watcher auto-reads enabled agent on working -> done and working -> blocked", async () => {
  const liveAgents = sampleAgents();
  // Seed t1 as already done at startup (must stay silent) and remote-1/t2 as working
  liveAgents[0].status = "done";
  liveAgents[1].status = "working";
  let replyCount = 0;

  const env = resetHerdrTestEnv({
    agents: liveAgents,
    spaces: sampleSpaces(),
    focused: { space: "sp1", tab: "tb1", pane: "p1", terminal: "t1", agent: "t1" },
    watchFolderImpl: () => Promise.reject(new Error("stop")),
    nextCommandImpl: () => Promise.reject(new Error("stop")),
    hcImpl: async (args) => {
      if (args[0] === "read") {
        return { code: 0, stdout: `Reply #${replyCount} from ${args[1]}`, stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
    execImpl: async (cmd, args) => {
      if (args?.[0]?.endsWith("say.py") && args?.[1] === "--check") {
        return { code: 0, stdout: JSON.stringify({ ok: true, bifrost_key: true }), stderr: "" };
      }
      if (args?.[0]?.endsWith("read_last.py")) {
        return {
          code: 0,
          stdout: JSON.stringify({
            summary: `Summary ${replyCount}.`,
            full: `Full reply ${replyCount}. ` + "Extra context. ".repeat(35),
          }),
          stderr: "",
        };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  // Enable both agents via "all" scope
  env.sharedMap.set("voice-agent.scope", "all");

  const view = new VoiceAgent();
  view.init({}, env.createCx());
  await env.flushSpawns();

  // Startup already-done agent t1 must NOT have triggered hc read
  assert.equal(env.hcCalls.length, 0);
  assert.equal(view.current, null);

  // Transition remote-1/t2 from working -> done
  replyCount = 1;
  liveAgents[1].status = "done";
  view.pollAgentTransitions(env.createCx());
  await env.flushSpawns();

  assert.equal(env.hcCalls.some((c) => c.args[0] === "read" && c.args[1] === "remote-1/t2"), true);
  assert.ok(view.current);
  assert.equal(view.current.terminal, "remote-1/t2");
  assert.equal(view.current.sentences[0], "Summary 1.");
  assert.equal(view.lastReply?.summarized, true);

  // Status flicker with identical reply text must NOT re-read
  view.current = null;
  liveAgents[1].status = "working";
  view.pollAgentTransitions(env.createCx());
  liveAgents[1].status = "done";
  view.pollAgentTransitions(env.createCx());
  await env.flushSpawns();
  assert.equal(view.current, null);

  // New reply on working -> blocked MUST trigger auto-read
  replyCount = 2;
  liveAgents[1].status = "working";
  view.pollAgentTransitions(env.createCx());
  liveAgents[1].status = "blocked";
  view.pollAgentTransitions(env.createCx());
  await env.flushSpawns();
  assert.ok(view.current);
  assert.equal(view.current.sentences[0], "Summary 2.");
});

test("Universal hc watcher skips disabled agents and deduplicates against local Claude spool hooks", async () => {
  const liveAgents = sampleAgents();
  liveAgents[0].status = "working";
  liveAgents[1].status = "working";

  const env = resetHerdrTestEnv({
    agents: liveAgents,
    spaces: sampleSpaces(),
    focused: { space: "sp1", tab: "tb1", pane: "p1", terminal: "t1", agent: "t1" },
    watchFolderImpl: () => Promise.reject(new Error("stop")),
    nextCommandImpl: () => Promise.reject(new Error("stop")),
    hcImpl: async () => ({ code: 0, stdout: "Terminal scrollback", stderr: "" }),
    execImpl: async (cmd, args) => {
      if (args?.[0]?.endsWith("say.py") && args?.[1] === "--check") {
        return { code: 0, stdout: JSON.stringify({ ok: true, bifrost_key: true }), stderr: "" };
      }
      if (args?.[0]?.endsWith("read_last.py")) {
        return { code: 0, stdout: JSON.stringify({ summary: "Auto read", full: "Auto read" }), stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  // Only t1 enabled; remote-1/t2 disabled
  env.sharedMap.set("voice-agent.on", { t1: true });

  const view = new VoiceAgent();
  view.init({}, env.createCx());
  await env.flushSpawns();

  // Disabled remote-1/t2 transitions working -> done: zero hc read calls
  liveAgents[1].status = "done";
  view.pollAgentTransitions(env.createCx());
  await env.flushSpawns();
  assert.equal(env.hcCalls.length, 0);

  // Enabled t1 receives a local hook spool event just before working -> done: watcher must skip (no double-speak)
  view.lastHookAt.t1 = Date.now();
  liveAgents[0].status = "done";
  view.pollAgentTransitions(env.createCx());
  await env.flushSpawns();
  assert.equal(env.hcCalls.length, 0);
});

test("Windows platform selects python, Windows system voices, and env-free preview CLI", async () => {
  const env = resetHerdrTestEnv({
    window: { platform: "windows", titlebar: "none", buttons: true, maximized: false, fullscreen: false, active: true, visible: true },
    agents: sampleAgents(),
    spaces: sampleSpaces(),
    focused: { space: "sp1", tab: "tb1", pane: "p1", terminal: "t1", agent: "t1" },
    watchFolderImpl: () => Promise.reject(new Error("stop")),
    nextCommandImpl: () => Promise.reject(new Error("stop")),
    execImpl: async (cmd, args) => {
      if (cmd === "python" && args?.[0] === "--version") {
        return { code: 0, stdout: "Python 3.13.0", stderr: "" };
      }
      if (args?.[0]?.endsWith("say.py") && args?.[1] === "--check") {
        return { code: 0, stdout: JSON.stringify({ ok: true, bifrost_key: false, player: true, system_voice: true }), stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const view = new VoiceAgent();
  view.init({}, env.createCx());
  await env.flushSpawns();
  assert.equal(view.py, "python");
  assert.equal(view.voiceFor("t1"), "system:Zira");
  assert.equal(env.execCalls.some((c) => c.cmd === "touch" || c.cmd === "mkdir" || c.cmd === "rm"), false);

  const voicesView = new VoiceAgentVoices();
  voicesView.init({}, env.createCx());
  await env.flushSpawns();
  const tree = voicesView.render(env.createCx());
  assert.ok(findById(tree, "use-system:David"));
  assert.ok(findById(tree, "use-system:Zira"));

  voicesView.preview("gemini:Kore", env.createCx());
  await env.flushSpawns();
  assert.equal(env.execCalls.some((c) => c.cmd === "env"), false);
  assert.equal(
    env.execCalls.some((c) => c.cmd === "python" && c.args?.includes("--preview") && c.args?.includes("--speed")),
    true,
  );
});

test("Focused agent working -> idle and fast turn++ auto-read while done -> idle look does not", async () => {
  const liveAgents = sampleAgents();
  liveAgents[0].status = "working";
  liveAgents[1].status = "done";
  const liveTerminals = [
    { address: "t1", state: "live", status: "working", turn: 10, reported: true, program: { agent: true } },
    { address: "remote-1/t2", state: "live", status: "done", turn: 4, reported: true, program: { agent: true } },
    { address: "t9", state: "live", status: null, turn: 88, reported: false, program: { agent: false, shell: true } },
  ];
  let replyCount = 0;

  const env = resetHerdrTestEnv({
    agents: liveAgents,
    terminals: liveTerminals,
    spaces: sampleSpaces(),
    focused: { space: "sp1", tab: "tb1", pane: "p1", terminal: "t1", agent: "t1" },
    watchFolderImpl: () => Promise.reject(new Error("stop")),
    nextCommandImpl: () => Promise.reject(new Error("stop")),
    hcImpl: async (args) => {
      if (args[0] === "read") {
        return { code: 0, stdout: `Focused reply #${replyCount} from ${args[1]}`, stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
    execImpl: async (cmd, args) => {
      if (args?.[0]?.endsWith("say.py") && args?.[1] === "--check") {
        return { code: 0, stdout: JSON.stringify({ ok: true, bifrost_key: true }), stderr: "" };
      }
      if (args?.[0]?.endsWith("read_last.py")) {
        return {
          code: 0,
          stdout: JSON.stringify({
            summary: `Focused summary ${replyCount}.`,
            full: `Focused full reply ${replyCount}.`,
          }),
          stderr: "",
        };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  env.sharedMap.set("voice-agent.scope", "focused");

  const view = new VoiceAgent();
  view.init({}, env.createCx());
  await env.flushSpawns();

  // Focused agent finishes turn: Herdr transitions agents().status directly working -> idle
  replyCount = 1;
  liveAgents[0].status = "idle";
  liveTerminals[0].status = "idle";
  liveTerminals[0].turn = 11;
  // Non-agent shell turn increment must be completely ignored
  liveTerminals[2].turn = 89;
  view.pollAgentTransitions(env.createCx());
  await env.flushSpawns();

  assert.equal(env.hcCalls.filter((c) => c.args[0] === "read").length, 1);
  assert.equal(env.hcCalls[0].args[1], "t1");
  assert.ok(view.current);
  assert.equal(view.current.terminal, "t1");
  assert.equal(view.current.sentences[0], "Focused full reply 1.");

  // Fast sub-second turn between polls: status remains "idle" on both ticks, but turn advances 11 -> 12
  view.current = null;
  replyCount = 2;
  liveTerminals[0].turn = 12;
  view.pollAgentTransitions(env.createCx());
  await env.flushSpawns();

  assert.ok(view.current);
  assert.equal(view.current.terminal, "t1");
  assert.equal(view.current.sentences[0], "Focused full reply 2.");

  // Looking at an already-done agent flips its status done -> idle without incrementing turn: must NOT read
  view.current = null;
  env.sharedMap.set("voice-agent.scope", "all");
  liveAgents[1].status = "idle";
  view.pollAgentTransitions(env.createCx());
  await env.flushSpawns();
  assert.equal(view.current, null);
});

test("Follow focused watches parked Room/Peek agent in terminals() and cancels mid-turn working flicker", async () => {
  const liveAgents = sampleAgents();
  const liveTerminals = [
    { address: "t1", state: "live", status: "idle", turn: 1, reported: true, program: { agent: true } },
    { address: "remote-1/t99", name: "lead-room", state: "live", status: "working", turn: 7, reported: true, program: { agent: true } },
  ];

  const env = resetHerdrTestEnv({
    agents: liveAgents,
    terminals: liveTerminals,
    spaces: sampleSpaces(),
    focused: { space: "sp1", tab: "tb1", pane: null, terminal: "remote-1/t99", shown: "remote-1/t99", agent: null },
    watchFolderImpl: () => Promise.reject(new Error("stop")),
    nextCommandImpl: () => Promise.reject(new Error("stop")),
    hcImpl: async (args) => ({ code: 0, stdout: `Room capture for ${args[1]}`, stderr: "" }),
    execImpl: async (cmd, args) => {
      if (args?.[0]?.endsWith("say.py") && args?.[1] === "--check") {
        return { code: 0, stdout: JSON.stringify({ ok: true, bifrost_key: true }), stderr: "" };
      }
      if (args?.[0]?.endsWith("read_last.py")) {
        return { code: 0, stdout: JSON.stringify({ summary: "Room done.", full: "Room done." }), stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  env.sharedMap.set("voice-agent.scope", "focused");

  const view = new VoiceAgent();
  view.init({}, env.createCx());
  await env.flushSpawns();

  // Mid-turn flicker: transitions to idle, then back to working before AUTO_SETTLE_MS resolves
  const cxFlicker = env.createCx();
  const origSpawn = cxFlicker.spawn;
  cxFlicker.spawn = (fn) =>
    origSpawn((asyncCx) => {
      asyncCx.sleep = async () => {
        liveTerminals[1].status = "working";
      };
      return fn(asyncCx);
    });
  liveTerminals[1].status = "idle";
  liveTerminals[1].turn = 8;
  view.pollAgentTransitions(cxFlicker);
  await env.flushSpawns();
  assert.equal(env.hcCalls.length, 0);
  assert.equal(view.current, null);

  // Sync watcher with resumed working state, then complete the real turn
  view.pollAgentTransitions(env.createCx());
  liveTerminals[1].status = "idle";
  liveTerminals[1].turn = 9;
  view.pollAgentTransitions(env.createCx());
  await env.flushSpawns();

  assert.equal(env.hcCalls.some((c) => c.args[0] === "read" && c.args[1] === "remote-1/t99"), true);
  assert.ok(view.current);
  assert.equal(view.current.terminal, "remote-1/t99");
  assert.equal(view.current.sentences[0], "Room done.");
});

test("Wake toggle runs on-demand setup, starts daemon, delivers transcript via hc send, and stops on close", async () => {
  let wakeJson = JSON.stringify({ state: "stopped", event_id: "stale-startup", kind: "transcript", text: "old" });
  let wakeReady = false;

  const env = resetHerdrTestEnv({
    agents: sampleAgents(),
    spaces: sampleSpaces(),
    focused: { space: "sp1", tab: "tb1", pane: "p1", terminal: "t1", agent: "t1" },
    watchFolderImpl: () => Promise.reject(new Error("stop")),
    nextCommandImpl: () => Promise.reject(new Error("stop")),
    readTextFileImpl: async (p) => {
      if (String(p).endsWith("wake.json")) return wakeJson;
      return null;
    },
    hcImpl: async () => ({ code: 0, stdout: "{}", stderr: "" }),
    execImpl: async (cmd, args) => {
      if (args?.[0]?.endsWith("say.py") && args?.[1] === "--check") {
        return { code: 0, stdout: JSON.stringify({ ok: true, bifrost_key: true }), stderr: "" };
      }
      if (args?.[0]?.endsWith("wake.py") && args?.[1] === "--check") {
        return { code: 0, stdout: JSON.stringify({ ok: wakeReady }), stderr: "" };
      }
      if (args?.[0]?.endsWith("wake.py") && args?.[1] === "--setup") {
        wakeReady = true;
        return { code: 0, stdout: JSON.stringify({ ok: true }), stderr: "" };
      }
      if (args?.[0]?.endsWith("wake.py") && args?.[1] === "--start") {
        return { code: 0, stdout: JSON.stringify({ ok: true, pid: 4242 }), stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const view = new VoiceAgent();
  view.init({}, env.createCx());
  await env.flushSpawns();

  // Startup must NOT send stale wake transcript
  assert.equal(env.hcCalls.length, 0);

  // Clicking Wake when not yet installed runs --setup then --start
  const tree1 = view.render(env.createCx());
  const wakeBtn = findById(tree1, "wake");
  assert.ok(wakeBtn);
  wakeBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();

  assert.equal(env.sharedMap.get("voice-agent.wake"), true);
  assert.equal(env.execCalls.some((c) => c.args?.[0]?.endsWith("wake.py") && c.args?.[1] === "--setup"), true);
  assert.equal(env.execCalls.some((c) => c.args?.[0]?.endsWith("wake.py") && c.args?.[1] === "--start"), true);
  assert.equal(view.wake.state, "listening");

  // Incoming wake transcript event auto-sends to focused agent t1 and deduplicates repeat sync
  wakeJson = JSON.stringify({
    state: "listening",
    event_id: "ev-101",
    kind: "transcript",
    keyword: "HEY_HERDER",
    text: "run the tests",
  });
  await view.wake.sync(env.createCx());
  await view.wake.sync(env.createCx());
  const sends = env.hcCalls.filter((c) => c.args[0] === "send");
  assert.equal(sends.length, 1);
  assert.deepEqual(sends[0].args, ["send", "--json", "t1", "run the tests"]);
  assert.equal(view.heard?.text, "run the tests");
  assert.equal(view.heard?.to, "t1");

  // Updating phrase in Voices restarts wake daemon with new phrase on sync
  const voicesView = new VoiceAgentVoices();
  voicesView.init({}, env.createCx());
  await env.flushSpawns();
  const vTree = voicesView.render(env.createCx());
  const compPreset = findById(vTree, "wake-preset-computer");
  assert.ok(compPreset);
  compPreset._handlers.click({}, env.createCx());
  assert.equal(env.sharedMap.get("voice-agent.wake_phrase"), "computer");

  await view.wake.sync(env.createCx());
  const starts = env.execCalls.filter((c) => c.args?.[0]?.endsWith("wake.py") && c.args?.[1] === "--start");
  assert.equal(starts.length, 2);
  assert.equal(starts[1].args.includes("computer"), true);

  // Closing the mod stops the wake daemon cleanly
  await view.close();
  assert.equal(env.execCalls.some((c) => c.args?.[0]?.endsWith("wake.py") && c.args?.[1] === "--stop"), true);
});
