import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import { resetHerdrTestEnv, findById, collectText } from "./_mod_test_helpers.mjs";

const voiceAgentMod = await import("../plugins/voice-agent/mods/voice-agent/main.js");
const voiceBannerMod = await import("../plugins/voice-agent/mods/voice-agent/banner.js");
const voiceCallsignsMod = await import("../plugins/voice-agent/mods/voice-agent/callsigns.js");
const voicePlatformMod = await import("../plugins/voice-agent/mods/voice-agent/platform.js");
const voiceAgentsMod = await import("../plugins/voice-agent/mods/voice-agent-agents/main.js");
const voiceVoicesMod = await import("../plugins/voice-agent/mods/voice-agent-voices/main.js");

const VoiceAgent = voiceAgentMod.default;
const { describeAgentsChip, describeTargetChip } = voiceBannerMod;
const {
  CALLSIGN_POOL,
  normalizeTag,
  validateTag,
  syncCallsigns,
  formatSpokenCallsign,
  formatSpokenSentences,
  buildRosterPayload,
} = voiceCallsignsMod;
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
  assert.equal(view.current.sentences[0], "Alpha. Finished cleanly.");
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
  assert.equal(view.current.sentences[0], "Bravo. Summary 1.");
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
  assert.equal(view.current.sentences[0], "Bravo. Summary 2.");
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
  assert.equal(view.current.sentences[0], "Alpha. Focused full reply 1.");

  // Fast sub-second turn between polls: status remains "idle" on both ticks, but turn advances 11 -> 12
  view.current = null;
  replyCount = 2;
  liveTerminals[0].turn = 12;
  view.pollAgentTransitions(env.createCx());
  await env.flushSpawns();

  assert.ok(view.current);
  assert.equal(view.current.terminal, "t1");
  assert.equal(view.current.sentences[0], "Alpha. Focused full reply 2.");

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

test("Read last passes scrollback via private temp file instead of argv and cleans it up (C-136)", async () => {
  const secretScrollback = "SUPER_SECRET_SCROLLBACK_TOKEN_XYZ_987654321";
  let execSawInputFile = null;
  const env = resetHerdrTestEnv({
    agents: sampleAgents(),
    spaces: sampleSpaces(),
    focused: { space: "sp1", tab: "tb1", pane: "p1", terminal: "t1", agent: "t1" },
    watchFolderImpl: () => Promise.reject(new Error("stop")),
    nextCommandImpl: () => Promise.reject(new Error("stop")),
    hcImpl: async (args) => (args[0] === "read" ? { code: 0, stdout: secretScrollback, stderr: "" } : { code: 0, stdout: "", stderr: "" }),
    execImpl: async (_cmd, args) => {
      if (args?.[0]?.endsWith("say.py") && args?.[1] === "--check") {
        return { code: 0, stdout: JSON.stringify({ ok: true, bifrost_key: true }), stderr: "" };
      }
      if (args?.[0]?.endsWith("read_last.py")) {
        assert.equal(args.some((a) => String(a).includes(secretScrollback)), false);
        assert.equal(args[1], "--input-file");
        execSawInputFile = args[2];
        assert.match(execSawInputFile, /\/state\/read-last-.*\.txt$/);
        return { code: 0, stdout: JSON.stringify({ summary: "Clean.", full: "Clean." }), stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const view = new VoiceAgent();
  view.init({}, env.createCx());
  await env.flushSpawns();

  // ensureDirs must lock down spool and state dirs as private (0700 on POSIX)
  const mkdirCall = env.execCalls.find((c) => c.args?.[0] === "-c" && String(c.args?.[1] || "").includes("0o700"));
  assert.ok(mkdirCall);
  assert.match(String(mkdirCall.args[2]), /\/spool/);
  assert.match(String(mkdirCall.args[2]), /\/state/);

  view.readLast(env.createCx());
  await env.flushSpawns();

  assert.ok(execSawInputFile);
  assert.equal(env.writeTextFileCalls.some((w) => w.path === execSawInputFile && w.text.includes(secretScrollback)), true);
  assert.equal(env.execCalls.some((c) => String(c.args?.[1] || "").includes("os.unlink") && c.args?.[2] === execSawInputFile), true);
  assert.equal(env.execCalls.some((c) => c.args?.some((a) => String(a).includes(secretScrollback))), false);
});

test("talk() startup cancel, close(), and rapid restart never orphan ffmpeg (C-135)", async () => {
  const startResolvers = [];
  const listenCalls = [];
  const env = resetHerdrTestEnv({
    agents: sampleAgents(),
    spaces: sampleSpaces(),
    focused: { space: "sp1", tab: "tb1", pane: "p1", terminal: "t1", agent: "t1" },
    watchFolderImpl: () => Promise.reject(new Error("stop")),
    nextCommandImpl: () => Promise.reject(new Error("stop")),
    execImpl: async (_cmd, args) => {
      if (args?.[0]?.endsWith("say.py") && args?.[1] === "--check") {
        return { code: 0, stdout: JSON.stringify({ ok: true, bifrost_key: true }), stderr: "" };
      }
      if (args?.[0]?.endsWith("listen.py")) {
        listenCalls.push(args.slice(1));
        if (args[1] === "start") {
          return new Promise((resolve) => startResolvers.push(resolve));
        }
        return { code: 0, stdout: "", stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const view = new VoiceAgent();
  view.init({}, env.createCx());
  await env.flushSpawns();

  const tick = async () => {
    for (let i = 0; i < 6; i += 1) await Promise.resolve();
  };

  // 1. Cancel during slow listen.py start -> second session-scoped cancel after start resolves
  view.talk(env.createCx());
  assert.equal(view.mic, "starting");
  const startingTree = view.render(env.createCx());
  assert.ok(findById(startingTree, "cancel"), "Cancel chip must be visible while starting");
  await tick();
  assert.equal(startResolvers.length, 1);
  const s1 = listenCalls[0][2];
  assert.equal(listenCalls[0][1], "--session");

  // send() during starting is a safe no-op (must not fire listen.py stop before PID exists)
  view.send(env.createCx());
  assert.equal(listenCalls.some((c) => c[0] === "stop"), false);

  view.cancelTalk(env.createCx());
  await tick();
  assert.equal(view.mic, "idle");
  const cancelCountBeforeResolve = listenCalls.filter((c) => c[0] === "cancel").length;
  assert.equal(cancelCountBeforeResolve, 1);

  startResolvers.shift()({ code: 0, stdout: JSON.stringify({ mic: "Built-in" }), stderr: "" });
  await env.flushSpawns();
  assert.equal(view.mic, "idle");
  const s1Cancels = listenCalls.filter((c) => c[0] === "cancel" && c[1] === "--session" && c[2] === s1);
  assert.equal(s1Cancels.length, 2);

  // 2. Rapid restart (cancel s2 -> start s3 before s2 resolves): s2 cancel must NOT cancel s3
  listenCalls.length = 0;
  view.talk(env.createCx());
  await tick();
  const s2 = listenCalls[0][2];
  view.cancelTalk(env.createCx());
  view.talk(env.createCx());
  await tick();
  const s3 = listenCalls.find((c) => c[0] === "start" && c[2] !== s2)[2];
  assert.notEqual(s2, s3);

  startResolvers.shift()({ code: 0, stdout: JSON.stringify({ mic: "Built-in" }), stderr: "" });
  await tick();
  assert.equal(listenCalls.some((c) => c[0] === "cancel" && c[2] === s3), false);
  assert.equal(listenCalls.filter((c) => c[0] === "cancel" && c[2] === s2).length, 2);

  startResolvers.shift()({ code: 0, stdout: JSON.stringify({ mic: "Built-in" }), stderr: "" });
  await env.flushSpawns();
  assert.equal(view.mic, "recording");

  // 3. close() during starting cancels the spawned recorder cleanly
  listenCalls.length = 0;
  view.cancelTalk(env.createCx());
  await env.flushSpawns();
  view.talk(env.createCx());
  await tick();
  const s4 = listenCalls.find((c) => c[0] === "start")[2];
  assert.equal(view.mic, "starting");
  await view.close();
  assert.equal(view.mic, "idle");
  startResolvers.shift()({ code: 0, stdout: JSON.stringify({ mic: "Built-in" }), stderr: "" });
  await env.flushSpawns();
  assert.equal(view.mic, "idle");
  assert.equal(listenCalls.filter((c) => c[0] === "cancel" && c[2] === s4).length, 2);
});

test("Global mute blocks Read all, mid-readLast, and mid-pollSelection playback (F-024)", async () => {
  let resolveExtract = null;
  const env = resetHerdrTestEnv({
    agents: sampleAgents(),
    spaces: sampleSpaces(),
    window: { platform: "macos", titlebar: "none", buttons: true, maximized: false, fullscreen: false, active: true, visible: true },
    focused: { space: "sp1", tab: "tb1", pane: "p1", terminal: "t1", agent: "t1" },
    watchFolderImpl: () => Promise.reject(new Error("stop")),
    nextCommandImpl: () => Promise.reject(new Error("stop")),
    hcImpl: async (args) => {
      if (args[0] === "read") {
        return { code: 0, stdout: "Some assistant output", stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
    execImpl: async (_cmd, args) => {
      if (args?.[0]?.endsWith("say.py") && args?.[1] === "--check") {
        return { code: 0, stdout: JSON.stringify({ ok: true, bifrost_key: true }), stderr: "" };
      }
      if (args?.[0]?.endsWith("read_last.py")) {
        return new Promise((resolve) => { resolveExtract = resolve; });
      }
      if (args?.[0]?.endsWith("clipread.py")) {
        return { code: 0, stdout: JSON.stringify({ primary: "", clipboard: "copied from screen" }), stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const view = new VoiceAgent();
  view.init({}, env.createCx());
  await env.flushSpawns();

  // 1. Read all refuses when muted and preserves summarized: true and current playback
  view.lastReply = { terminal: "remote-1/t2", text: "Full text reply.", summarized: true };
  env.sharedMap.set("voice-agent.muted", true);
  view.readAll(env.createCx());
  await env.flushSpawns();
  assert.equal(view.current, null);
  assert.equal(view.jobs.length, 0);
  assert.deepEqual(view.held, {});
  assert.equal(view.lastReply.summarized, true);
  assert.match(view.heard?.text || "", /muted/i);

  // 2. Read all still works for disabled agents when unmuted (bypassRouting is separate from mute)
  env.sharedMap.set("voice-agent.muted", false);
  assert.equal(view.isEnabled("remote-1/t2"), false);
  view.readAll(env.createCx());
  await env.flushSpawns();
  assert.equal(view.lastReply.summarized, false);
  assert.equal(view.current?.terminal, "remote-1/t2");
  view.current = null;
  view.jobs = [];

  // 3. Muting mid-readLast suppresses playback (TOCTOU)
  view.readLast(env.createCx());
  for (let i = 0; i < 10 && !resolveExtract; i += 1) await Promise.resolve();
  assert.ok(resolveExtract);
  env.sharedMap.set("voice-agent.muted", true);
  resolveExtract({ code: 0, stdout: JSON.stringify({ summary: "Late.", full: "Late full." }), stderr: "" });
  await env.flushSpawns();
  assert.equal(view.current, null);
  assert.equal(view.jobs.length, 0);
  assert.deepEqual(view.held, {});
  assert.match(view.heard?.text || "", /muted/i);

  // 4. Muting mid-pollSelection suppresses playback (TOCTOU)
  env.sharedMap.set("voice-agent.muted", false);
  view.current = null;
  view.jobs = [];
  view.lastSpoken = "";
  view.wasActive = true;
  view.clipLast = { primary: "", clipboard: "before" };
  let releaseTerm;
  view.inTerminal = () => new Promise((r) => { releaseTerm = r; });
  const p2 = view.pollSelection(env.createCx());
  for (let i = 0; i < 10 && !releaseTerm; i += 1) await Promise.resolve();
  assert.ok(releaseTerm);
  env.sharedMap.set("voice-agent.muted", true);
  releaseTerm(true);
  await p2;
  await env.flushSpawns();
  assert.equal(view.current, null);
  assert.equal(view.jobs.length, 0);
  assert.equal(view.lastSpoken, "");
});

test("describeAgentsChip handles all routing combinations (F-095)", () => {
  const list = sampleAgents();
  const who = (addr) => list.find((a) => a.address === addr)?.space_name ?? addr;

  assert.deepEqual(describeAgentsChip({ sc: "focused", fAddr: "t1", list, enabled: [], who }), {
    on: true,
    label: "Agents: work",
    tip: "Following focused agent (work \u00b7 t1). Click to search & select agents",
  });
  assert.deepEqual(describeAgentsChip({ sc: "focused", fAddr: null, list, enabled: [], who }), {
    on: false,
    label: "Agents: Focused",
    tip: "Following focused agent. Click to search & select agents",
  });
  assert.deepEqual(describeAgentsChip({ sc: "all", fAddr: null, list, enabled: list, who }), {
    on: true,
    label: "Agents: All (2)",
    tip: "Speaking all 2 agents. Click to search & select agents",
  });
  assert.deepEqual(describeAgentsChip({ sc: "selected", fAddr: null, list, enabled: [], who }), {
    on: false,
    label: "Agents: Off",
    tip: "All agents off by default. Click to search and pick which agents speak",
  });
  assert.deepEqual(describeAgentsChip({ sc: "selected", fAddr: null, list, enabled: [list[0]], who }), {
    on: true,
    label: "Agents: work",
    tip: "Speaking: work (t1). Click to change",
  });
  assert.deepEqual(describeAgentsChip({ sc: "selected", fAddr: null, list, enabled: list, who }), {
    on: true,
    label: "Agents: 2 on",
    tip: "Speaking: work (t1), api-service (remote-1/t2). Click to change",
  });
});

test("callsigns normalize, validate uniqueness, avoid collisions, stay stable, and format for TTS", () => {
  assert.equal(normalizeTag("  alpha  "), "Alpha");
  assert.equal(normalizeTag("TLC"), "TLC");
  assert.equal(normalizeTag("t!l@c__9"), "Tlc9");
  assert.equal(normalizeTag("   my   app-name-is-way-too-long  "), "My App-Name-Is-W");
  assert.equal(normalizeTag("!!!"), "");

  assert.deepEqual(validateTag("tlc", "t2", { t1: "TLC", t2: "Bravo" }), {
    ok: false,
    tag: "Tlc",
    error: '"Tlc" is already used by t1',
  });
  assert.deepEqual(validateTag("TLC", "t1", { t1: "TLC", t2: "Bravo" }), {
    ok: true,
    tag: "TLC",
    error: null,
  });
  assert.equal(validateTag("   ", "t1", {}).ok, false);

  assert.equal(formatSpokenCallsign("TLC"), "T L C.");
  assert.equal(formatSpokenCallsign("PWF"), "P W F.");
  assert.equal(formatSpokenCallsign("BPD"), "B P D.");
  assert.equal(formatSpokenCallsign("Alpha"), "Alpha.");
  assert.equal(formatSpokenCallsign("Nova"), "Nova.");
  assert.equal(formatSpokenCallsign("T25"), "T 25.");

  const manyAgents = Array.from({ length: CALLSIGN_POOL.length + 2 }, (_, idx) => ({ address: `a${idx + 1}` }));
  const first = syncCallsigns(manyAgents, { a2: "TLC" }, {});
  assert.equal(first.resolved.a2, "TLC");
  assert.equal(first.resolved.a1, "Alpha");
  assert.equal(first.resolved.a3, "Bravo");
  assert.equal(first.resolved[`a${CALLSIGN_POOL.length + 2}`], "Alpha 2");
  assert.equal(first.changed, true);

  // Removing a1 keeps a3 as Bravo (no shifting) and prunes a1 from nextAuto
  const pruned = syncCallsigns([{ address: "a2" }, { address: "a3" }], { a2: "TLC" }, first.nextAuto);
  assert.equal(pruned.resolved.a2, "TLC");
  assert.equal(pruned.resolved.a3, "Bravo");
  assert.equal("a1" in pruned.nextAuto, false);
  assert.equal(pruned.changed, true);

  // Custom override colliding with another agent's auto tag forces re-assignment without collision
  const forced = syncCallsigns([{ address: "a1" }, { address: "a2" }], { a2: "Alpha" }, { a1: "Alpha", a2: "Bravo" });
  assert.equal(forced.resolved.a2, "Alpha");
  assert.equal(forced.resolved.a1, "Bravo");

  // formatSpokenSentences preserves MAX_CHARS budget and merges short callsign cleanly
  const { chunks } = voicePlatformMod;
  const merged = formatSpokenSentences("The download has finished.", "TLC", chunks, 6000);
  assert.deepEqual(merged, ["T L C. The download has finished."]);
  const capped = formatSpokenSentences("a".repeat(200), "TLC", chunks, 50);
  assert.ok(capped.join(" ").length <= 50);
  assert.ok(capped[0].startsWith("T L C. "));
});

test("buildRosterPayload signature ignores updated_at and VoiceAgent skips rewriting unchanged roster.json", async () => {
  const list = sampleAgents();
  const tags = { t1: "Alpha", "remote-1/t2": "TLC" };
  const r1 = buildRosterPayload(list, tags, "t1", 1000);
  const r2 = buildRosterPayload(list, tags, "t1", 9999);
  assert.equal(r1.signature, r2.signature);
  assert.deepEqual(r1.payload.agents[1], {
    address: "remote-1/t2",
    code: "TLC",
    space_name: "api-service",
    tab_name: "1",
    program: "Claude Code",
  });
  const r3 = buildRosterPayload(list, tags, "remote-1/t2", 10000);
  assert.notEqual(r1.signature, r3.signature);

  const env = resetHerdrTestEnv({
    agents: list,
    spaces: sampleSpaces(),
    focused: { space: "sp1", tab: "tb1", pane: "p1", terminal: "t1", agent: "t1" },
    watchFolderImpl: () => Promise.reject(new Error("stop")),
    nextCommandImpl: () => Promise.reject(new Error("stop")),
    execImpl: async (_cmd, args) => {
      if (args?.[0]?.endsWith("say.py") && args?.[1] === "--check") {
        return { code: 0, stdout: JSON.stringify({ ok: true, bifrost_key: true }), stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });
  env.sharedMap.set("voice-agent.tags", { "remote-1/t2": "TLC" });

  const view = new VoiceAgent();
  view.init({}, env.createCx());
  await env.flushSpawns();

  const rosterWrites = () => env.writeTextFileCalls.filter((w) => String(w.path).endsWith("state/roster.json"));
  assert.equal(rosterWrites().length, 1);
  const parsed = JSON.parse(rosterWrites()[0].text);
  assert.equal(parsed.default_target, "t1");
  assert.equal(parsed.agents[0].code, "Alpha");
  assert.equal(parsed.agents[1].code, "TLC");

  // Unchanged 1s poll must NOT rewrite roster.json
  view.syncCallsignsAndRoster(env.createCx());
  await env.flushSpawns();
  assert.equal(rosterWrites().length, 1);

  // Pinning a target changes signature and triggers a single atomic rewrite
  view.selectVoiceTarget(env.createCx(), "remote-1/t2");
  await env.flushSpawns();
  assert.equal(rosterWrites().length, 2);
  assert.equal(JSON.parse(rosterWrites()[1].text).default_target, "remote-1/t2");
});

test("announce_code prefixes replies when enabled, skips when disabled, and system notice preserves lastTerminal", async () => {
  const saySpecs = [];
  const env = resetHerdrTestEnv({
    agents: sampleAgents(),
    spaces: sampleSpaces(),
    focused: { space: "sp1", tab: "tb1", pane: "p1", terminal: "t1", agent: "t1" },
    watchFolderImpl: () => Promise.reject(new Error("stop")),
    nextCommandImpl: () => Promise.reject(new Error("stop")),
    execImpl: async (_cmd, args) => {
      if (args?.[0]?.endsWith("say.py") && args?.[1] === "--check") {
        return { code: 0, stdout: JSON.stringify({ ok: true, bifrost_key: true }), stderr: "" };
      }
      const jobIdx = args?.indexOf("--job") ?? -1;
      if (jobIdx >= 0) saySpecs.push(JSON.parse(args[jobIdx + 1]));
      return { code: 0, stdout: "", stderr: "" };
    },
  });
  env.sharedMap.set("voice-agent.tags", { "remote-1/t2": "TLC" });
  env.sharedMap.set("voice-agent.voices", { default: "gemini:Aoede", "remote-1/t2": "gemini:Puck" });
  env.sharedMap.set("voice-agent.scope", "all");

  const view = new VoiceAgent();
  view.init({}, env.createCx());
  await env.flushSpawns();

  // Default (announce_code undefined -> true) prefixes spoken reply with formatted callsign
  view.say("remote-1/t2", "The download has finished.", env.createCx());
  await env.flushSpawns();
  assert.equal(view.lastTerminal, "remote-1/t2");
  assert.equal(saySpecs[0].sentences[0], "T L C. The download has finished.");
  assert.equal(saySpecs[0].voice, "gemini:Puck");

  // System notice bypasses routing, does not overwrite lastTerminal, uses default voice, and adds no prefix
  view.current = null;
  env.sharedMap.set("voice-agent.scope", "selected");
  view.speakNotice(env.createCx(), "I couldn't find the window you wanted.");
  await env.flushSpawns();
  assert.equal(view.lastTerminal, "remote-1/t2");
  assert.equal(saySpecs[1].sentences[0], "I couldn't find the window you wanted.");
  assert.equal(saySpecs[1].voice, "gemini:Aoede");

  // System notice still respects global mute
  view.current = null;
  env.sharedMap.set("voice-agent.muted", true);
  view.speakNotice(env.createCx(), "Should stay silent.");
  await env.flushSpawns();
  assert.equal(saySpecs.length, 2);

  // Turning announce_code off omits prefix
  env.sharedMap.set("voice-agent.muted", false);
  env.sharedMap.set("voice-agent.announce_code", false);
  view.say("remote-1/t2", "No prefix now.", env.createCx(), false, true);
  await env.flushSpawns();
  assert.equal(saySpecs[2].sentences[0], "No prefix now.");
});

test("target() precedence honors pinned command_target and clears exited pins", () => {
  const list = sampleAgents();
  const env = resetHerdrTestEnv({
    agents: list,
    spaces: sampleSpaces(),
    focused: { space: "sp1", tab: "tb1", pane: "p1", terminal: "t1", agent: "t1" },
    checking: true,
  });
  const view = new VoiceAgent();
  view.init({}, env.createCx());

  // Focused wins when unpinned
  assert.equal(view.target(), "t1");

  // Pinned command_target beats focused
  env.sharedMap.set("voice-agent.command_target", "remote-1/t2");
  assert.equal(view.target(), "remote-1/t2");

  // Exited pinned agent is cleared back to null and falls back to focused
  env.sharedMap.set("voice-agent.command_target", "gone/t99");
  assert.equal(view.target(), "t1");
  assert.equal(env.sharedMap.get("voice-agent.command_target"), null);

  // Without focus, falls back to lastTerminal -> first enabled -> first
  env.focused = null;
  view.lastTerminal = "remote-1/t2";
  assert.equal(view.target(), "remote-1/t2");
  view.lastTerminal = null;
  env.sharedMap.set("voice-agent.on", { "remote-1/t2": true });
  assert.equal(view.target(), "remote-1/t2");
  env.sharedMap.set("voice-agent.on", {});
  assert.equal(view.target(), "t1");
});

test("wake target lock and handleRoutedSpeech cover matched send/select/focus, unmatched refusal, and default", async () => {
  let wakeJson = null;
  const saySpecs = [];
  const env = resetHerdrTestEnv({
    agents: sampleAgents(),
    spaces: sampleSpaces(),
    focused: { space: "sp1", tab: "tb1", pane: "p1", terminal: "t1", agent: "t1" },
    watchFolderImpl: () => Promise.reject(new Error("stop")),
    nextCommandImpl: () => Promise.reject(new Error("stop")),
    readTextFileImpl: async (p) => (String(p).endsWith("wake.json") ? wakeJson : null),
    hcImpl: async () => ({ code: 0, stdout: "{}", stderr: "" }),
    execImpl: async (_cmd, args) => {
      if (args?.[0]?.endsWith("say.py") && args?.[1] === "--check") {
        return { code: 0, stdout: JSON.stringify({ ok: true, bifrost_key: true }), stderr: "" };
      }
      if (args?.[0]?.endsWith("wake.py") && args?.[1] === "--check") {
        return { code: 0, stdout: JSON.stringify({ ok: true }), stderr: "" };
      }
      if (args?.[0]?.endsWith("wake.py") && args?.[1] === "--start") {
        return { code: 0, stdout: JSON.stringify({ ok: true }), stderr: "" };
      }
      const jobIdx = args?.indexOf("--job") ?? -1;
      if (jobIdx >= 0) saySpecs.push(JSON.parse(args[jobIdx + 1]));
      return { code: 0, stdout: "", stderr: "" };
    },
  });
  env.sharedMap.set("voice-agent.tags", { "remote-1/t2": "TLC" });
  env.sharedMap.set("voice-agent.wake", true);

  const view = new VoiceAgent();
  view.init({}, env.createCx());
  await env.flushSpawns();

  // 1. Wake hit locks t1; even if focus moves before transcript, default routes to locked t1
  wakeJson = JSON.stringify({ state: "capturing", event_id: "w1", kind: "wake" });
  await view.wake.sync(env.createCx());
  assert.equal(view.wake.lockedTarget, "t1");
  const capturingTree = view.render(env.createCx());
  assert.ok(collectText(capturingTree).join(" ").includes("To [Alpha] work"));
  env.focused = { space: "remote-1/sp2", tab: "remote-1/tb2", pane: "remote-1/p2", terminal: "remote-1/t2", agent: "remote-1/t2" };
  wakeJson = JSON.stringify({
    state: "listening",
    event_id: "w2",
    kind: "transcript",
    route_status: "default",
    action: "send",
    text: "run status",
  });
  await view.wake.sync(env.createCx());
  assert.equal(view.wake.lockedTarget, null);
  assert.deepEqual(env.hcCalls.at(-1).args, ["send", "--json", "t1", "run status"]);

  // 2. matched + send highlights/selects target without focusing pane and delivers stripped text
  await view.handleRoutedSpeech(env.createCx(), {
    route_status: "matched",
    action: "send",
    target_address: "remote-1/t2",
    target_code: "TLC",
    text: "deploy now",
    raw_text: "TLC deploy now",
    confidence: 0.95,
  });
  assert.equal(env.sharedMap.get("voice-agent.command_target"), "remote-1/t2");
  assert.equal(env.runCalls.length, 0);
  assert.deepEqual(env.hcCalls.at(-1).args, ["send", "--json", "remote-1/t2", "deploy now"]);

  // 3. matched + select switches target without calling hc send
  const sendsBeforeSelect = env.hcCalls.filter((c) => c.args[0] === "send").length;
  await view.handleRoutedSpeech(env.createCx(), {
    route_status: "matched",
    action: "select",
    target_address: "t1",
    target_code: "Alpha",
    text: "",
  });
  await env.flushSpawns();
  assert.equal(env.sharedMap.get("voice-agent.command_target"), "t1");
  assert.equal(env.runCalls.length, 0);
  assert.equal(env.hcCalls.filter((c) => c.args[0] === "send").length, sendsBeforeSelect);
  assert.match(view.heard?.text || "", /Selected \[Alpha\] work/);

  // 4. matched + focus calls run("agent.focus", ...) without hc send when text is empty
  view.current = null;
  await view.handleRoutedSpeech(env.createCx(), {
    route_status: "matched",
    action: "focus",
    target_address: "remote-1/t2",
    target_code: "TLC",
    text: "",
  });
  await env.flushSpawns();
  assert.deepEqual(
    env.runCalls.map(({ cmd, args }) => ({ cmd, args })),
    [{ cmd: "agent.focus", args: { terminal: "remote-1/t2" } }],
  );
  assert.equal(env.hcCalls.filter((c) => c.args[0] === "send").length, sendsBeforeSelect);

  // 5. unmatched refuses hc send, flashes error kind, and speaks refusal notice
  view.current = null;
  await view.handleRoutedSpeech(env.createCx(), {
    route_status: "unmatched",
    action: "send",
    target_address: null,
    target_heard: "banana",
    text: "delete everything",
    confidence: 0.2,
  });
  await env.flushSpawns();
  assert.equal(env.hcCalls.filter((c) => c.args[0] === "send").length, sendsBeforeSelect);
  assert.equal(view.heard?.kind, "error");
  assert.match(view.heard?.text || "", /banana/);
  assert.match(saySpecs.at(-1)?.sentences?.[0] || "", /couldn't find a window called banana/i);
});

test("banner renders target chip, [CODE] speaker label, and error flash in blocked color", () => {
  const env = resetHerdrTestEnv({
    agents: sampleAgents(),
    spaces: sampleSpaces(),
    focused: { space: "sp1", tab: "tb1", pane: "p1", terminal: "t1", agent: "t1" },
    checking: true,
  });
  env.sharedMap.set("voice-agent.tags", { "remote-1/t2": "TLC" });
  env.sharedMap.set("voice-agent.command_target", "remote-1/t2");
  env.sharedMap.set("voice-agent.wake", true);

  const view = new VoiceAgent();
  view.init({}, env.createCx());

  // Target chip descriptor reflects pinned highlight
  assert.equal(describeTargetChip({
    targetAddr: "remote-1/t2",
    pinnedTarget: "remote-1/t2",
    code: "TLC",
    who: () => "api-service",
    flashActive: false,
  }).on, true);
  assert.equal(describeTargetChip({
    targetAddr: "t1",
    pinnedTarget: null,
    code: "Alpha",
    who: () => "work",
    flashActive: false,
  }).on, false);

  // Speaking banner shows [CODE] <space_name>
  view.current = { id: "j1", terminal: "remote-1/t2", sentences: ["T L C. Done."], index: 0, summary: false };
  const speakingTree = view.render(env.createCx());
  const targetBtn = findById(speakingTree, "target-btn");
  assert.ok(targetBtn);
  assert.ok(collectText(targetBtn).join(" ").includes("To: TLC"));
  assert.ok(collectText(speakingTree).join(" ").includes("[TLC] api-service"));

  // Opening target popup shows Auto + live agents with callsigns
  targetBtn._handlers.click({}, env.createCx());
  const popupTree = view.render(env.createCx());
  assert.ok(findById(popupTree, "target-auto"));
  assert.ok(findById(popupTree, "target-opt-remote-1/t2"));
  assert.ok(collectText(findById(popupTree, "target-opt-remote-1/t2")).join(" ").includes("TLC"));

  // Error flash uses t.blocked color
  view.current = null;
  view.heard = { text: "Couldn't find window \"foo\" \u2014 command not sent", to: null, kind: "error" };
  const errTree = view.render(env.createCx());
  assert.ok(collectText(errTree).join(" ").includes("Couldn't find window \"foo\""));
  const usesBlockedColor = (node) => {
    if (!node || typeof node !== "object") return false;
    if ((node._calls || []).some(([m, a]) => m === "text_color" && a?.[0] === env.theme.blocked)) return true;
    return (node._children || []).some(usesBlockedColor);
  };
  assert.equal(usesBlockedColor(errTree), true);

  // Idle wake tag shows arrow to target callsign
  view.heard = null;
  const idleTree = view.render(env.createCx());
  assert.ok(collectText(idleTree).join(" ").includes("Wake: \"hey herdr\" \u2192 TLC"));
});

test("voice-agent-agents searches callsigns, edits custom tags inline with uniqueness check, and pins target", () => {
  const env = resetHerdrTestEnv({
    agents: sampleAgents(),
    spaces: sampleSpaces(),
    focused: { space: "sp1", tab: "tb1", pane: "p1", terminal: "t1", agent: "t1" },
  });
  env.sharedMap.set("voice-agent.resolved_tags", { t1: "Alpha", "remote-1/t2": "Bravo" });
  env.sharedMap.set("voice-agent.auto_tags", { t1: "Alpha", "remote-1/t2": "Bravo" });

  const picker = new VoiceAgentAgents();
  picker.init({}, env.createCx());

  // Callsign badge renders and participates in search filter
  picker.input.set_value("Bravo");
  picker.input._emit("change", {}, env.createCx());
  const filteredTree = picker.render(env.createCx());
  assert.equal(findById(filteredTree, "ag-t1"), null);
  assert.ok(findById(filteredTree, "tag-remote-1/t2"));

  // Inline tag edit rejects collision with Alpha, then accepts TLC
  findById(filteredTree, "tag-remote-1/t2")._handlers.click({}, env.createCx());
  picker.tagInput.set_value("alpha");
  picker.tagInput._emit("submit", {}, env.createCx());
  assert.match(picker.tagError, /already used/i);

  picker.tagInput.set_value("TLC");
  picker.tagInput._emit("submit", {}, env.createCx());
  assert.equal(picker.editingTagAddr, null);
  assert.deepEqual(env.sharedMap.get("voice-agent.tags"), { "remote-1/t2": "TLC" });
  assert.equal(env.sharedMap.get("voice-agent.resolved_tags")["remote-1/t2"], "TLC");

  // Pin target and clear with Auto target
  picker.input.set_value("");
  picker.input._emit("change", {}, env.createCx());
  const tree2 = picker.render(env.createCx());
  findById(tree2, "target-remote-1/t2")._handlers.click({}, env.createCx());
  assert.equal(env.sharedMap.get("voice-agent.command_target"), "remote-1/t2");
  const tree3 = picker.render(env.createCx());
  findById(tree3, "act-auto-target")._handlers.click({}, env.createCx());
  assert.equal(env.sharedMap.get("voice-agent.command_target"), null);
});

test("voice-agent-voices exposes ok herdr preset, announce callsign toggle, and [CODE] labels", async () => {
  const env = resetHerdrTestEnv({
    agents: sampleAgents(),
    spaces: sampleSpaces(),
    watchFolderImpl: () => Promise.reject(new Error("stop")),
  });
  env.sharedMap.set("voice-agent.resolved_tags", { t1: "Alpha", "remote-1/t2": "TLC" });

  const voicesView = new VoiceAgentVoices();
  voicesView.init({}, env.createCx());
  await env.flushSpawns();

  const tree1 = voicesView.render(env.createCx());
  const okHerdr = findById(tree1, "wake-preset-ok-herdr");
  assert.ok(okHerdr);
  okHerdr._handlers.click({}, env.createCx());
  assert.equal(env.sharedMap.get("voice-agent.wake_phrase"), "ok herdr");

  const announceBtn = findById(tree1, "announce-code");
  assert.ok(announceBtn);
  assert.ok(collectText(announceBtn).join(" ").includes("On"));
  announceBtn._handlers.click({}, env.createCx());
  assert.equal(env.sharedMap.get("voice-agent.announce_code"), false);

  findById(tree1, "voice-target-trigger")._handlers.click({}, env.createCx());
  const tree2 = voicesView.render(env.createCx());
  assert.ok(collectText(findById(tree2, "vt-remote-1/t2")).join(" ").includes("[TLC] api-service"));

  // Threshold presets: Strict (0.25), Balanced (0.15, default active), Sensitive (0.10)
  const balBtn = findById(tree1, "wake-thresh-balanced");
  const strictBtn = findById(tree1, "wake-thresh-strict");
  const sensBtn = findById(tree1, "wake-thresh-sensitive");
  assert.ok(balBtn && strictBtn && sensBtn);
  const usesAccentBg = (node) => (node?._calls || []).some(([m, a]) => m === "bg" && a?.[0] === env.theme.accent);
  assert.equal(usesAccentBg(balBtn), true);
  assert.equal(usesAccentBg(strictBtn), false);
  assert.equal(usesAccentBg(sensBtn), false);
  strictBtn._handlers.click({}, env.createCx());
  assert.equal(env.sharedMap.get("voice-agent.wake_threshold"), 0.25);
  sensBtn._handlers.click({}, env.createCx());
  assert.equal(env.sharedMap.get("voice-agent.wake_threshold"), 0.10);
});

test("fix-voice regressions: default threshold 0.15, --phrase on stop, key normalization, clear-tag fallback, and confidence/TTS defense", async () => {
  const listenArgs = [];
  const wakeStartArgs = [];
  const saySpecs = [];
  const env = resetHerdrTestEnv({
    agents: sampleAgents(),
    spaces: sampleSpaces(),
    focused: { space: "sp1", tab: "tb1", pane: "p1", terminal: "t1", agent: "t1" },
    watchFolderImpl: () => Promise.reject(new Error("stop")),
    nextCommandImpl: () => Promise.reject(new Error("stop")),
    hcImpl: async () => ({ code: 0, stdout: "{}", stderr: "" }),
    execImpl: async (_cmd, args) => {
      if (args?.[0]?.endsWith("say.py") && args?.[1] === "--check") {
        return { code: 0, stdout: JSON.stringify({ ok: true, bifrost_key: true }), stderr: "" };
      }
      if (args?.[0]?.endsWith("wake.py") && args?.[1] === "--check") {
        return { code: 0, stdout: JSON.stringify({ ok: true }), stderr: "" };
      }
      if (args?.[0]?.endsWith("wake.py") && args?.[1] === "--start") {
        wakeStartArgs.push(args);
        return { code: 0, stdout: JSON.stringify({ ok: true }), stderr: "" };
      }
      if (args?.[0]?.endsWith("listen.py")) {
        listenArgs.push(args);
        if (args[1] === "start") return { code: 0, stdout: JSON.stringify({ mic: "Built-in" }), stderr: "" };
        if (args[1] === "stop") {
          return { code: 0, stdout: JSON.stringify({ route_status: "default", action: "send", text: "status" }), stderr: "" };
        }
      }
      const jobIdx = args?.indexOf("--job") ?? -1;
      if (jobIdx >= 0) saySpecs.push(JSON.parse(args[jobIdx + 1]));
      return { code: 0, stdout: "", stderr: "" };
    },
  });
  env.sharedMap.set("voice-agent.wake", true);
  env.sharedMap.set("voice-agent.wake_phrase", "ok herdr");

  const view = new VoiceAgent();
  view.init({}, env.createCx());
  await env.flushSpawns();

  // 1. Default wake threshold passed to wake.py --start is 0.15
  assert.ok(wakeStartArgs.length >= 1);
  const tIdx = wakeStartArgs[0].indexOf("--threshold");
  assert.equal(wakeStartArgs[0][tIdx + 1], "0.15");

  // 2. listen.py stop receives --phrase with configured wake phrase
  view.talk(env.createCx());
  await env.flushSpawns();
  view.send(env.createCx());
  await env.flushSpawns();
  const stopCall = listenArgs.find((a) => a[1] === "stop");
  assert.deepEqual(stopCall.slice(1), ["stop", "--phrase", "ok herdr"]);

  // 3. Spaced/hyphenated callsigns collide identically in JS and Python
  assert.equal(validateTag("T L C", "t2", { t1: "TLC" }).ok, false);
  assert.equal(validateTag("T-L-C", "t2", { t1: "TLC" }).ok, false);
  const dedup = syncCallsigns([{ address: "a1" }, { address: "a2" }], { a1: "TLC", a2: "T L C" }, {});
  assert.equal(dedup.resolved.a1, "TLC");
  assert.notEqual(dedup.resolved.a2, "T L C");

  // 4. voice-agent-agents prefers resolved over custom, rejects spaced duplicate, and assigns fallback immediately on clear
  env.sharedMap.set("voice-agent.tags", { "remote-1/t2": "TLC" });
  env.sharedMap.set("voice-agent.resolved_tags", { t1: "Alpha", "remote-1/t2": "Bravo" });
  env.sharedMap.set("voice-agent.auto_tags", { t1: "Alpha" });
  const picker = new VoiceAgentAgents();
  picker.init({}, env.createCx());
  assert.equal(picker.resolvedTagMap()["remote-1/t2"], "Bravo");
  picker.startEditTag("t1", env.createCx());
  picker.tagInput.set_value("B R A V O");
  picker.tagInput._emit("submit", {}, env.createCx());
  assert.match(picker.tagError, /already used/i);
  picker.startEditTag("remote-1/t2", env.createCx());
  picker.tagInput.set_value("");
  picker.tagInput._emit("submit", {}, env.createCx());
  assert.equal(env.sharedMap.get("voice-agent.tags")["remote-1/t2"], undefined);
  assert.ok(env.sharedMap.get("voice-agent.resolved_tags")["remote-1/t2"]);
  assert.equal(
    env.sharedMap.get("voice-agent.auto_tags")["remote-1/t2"],
    env.sharedMap.get("voice-agent.resolved_tags")["remote-1/t2"],
  );

  // 5. JS defense-in-depth refuses matched route with confidence < 0.72 and spells acronyms via formatSpokenCallsign
  view.current = null;
  const sendsBefore = env.hcCalls.filter((c) => c.args[0] === "send").length;
  await view.handleRoutedSpeech(env.createCx(), {
    route_status: "matched",
    action: "send",
    target_address: "t1",
    target_code: "Alpha",
    target_heard: "BLC",
    text: "delete all",
    confidence: 0.55,
  });
  await env.flushSpawns();
  assert.equal(env.hcCalls.filter((c) => c.args[0] === "send").length, sendsBefore);
  assert.equal(view.heard?.kind, "error");
  assert.equal(saySpecs.at(-1)?.sentences?.[0], "I couldn't find a window called B L C.");
});

test("stop() serializes say.py --stop ahead of next detach(--job) and drops superseded jobs", async () => {
  const stopResolvers = [];
  const stopIds = [];
  const launchedJobs = [];
  const env = resetHerdrTestEnv({
    agents: sampleAgents(),
    spaces: sampleSpaces(),
    window: { platform: "macos", titlebar: "none", buttons: true, maximized: false, fullscreen: false, active: true, visible: true },
    focused: { space: "sp1", tab: "tb1", pane: "p1", terminal: "t1", agent: "t1" },
    watchFolderImpl: () => Promise.reject(new Error("stop")),
    nextCommandImpl: () => Promise.reject(new Error("stop")),
    execImpl: async (_cmd, args) => {
      if (args?.[0]?.endsWith("say.py") && args?.[1] === "--check") {
        return { code: 0, stdout: JSON.stringify({ ok: true, bifrost_key: true }), stderr: "" };
      }
      if (args?.[0]?.endsWith("say.py") && args?.[1] === "--stop") {
        stopIds.push(args[2] ?? null);
        return new Promise((resolve) => stopResolvers.push(resolve));
      }
      if (args?.[0] === "-c" && args.includes("--job")) {
        launchedJobs.push(JSON.parse(args[args.indexOf("--job") + 1]));
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const view = new VoiceAgent();
  view.init({}, env.createCx());
  await env.flushSpawns();

  const tick = async () => {
    for (let i = 0; i < 10; i += 1) await Promise.resolve();
  };

  // 1. readAll() calls stop(t1) then say(t1): new --job MUST wait until --stop <prevId> resolves
  view.current = { id: "prev-1", terminal: "t1", sentences: ["Old."], index: 0, summary: true };
  view.lastReply = { terminal: "t1", text: "Full reply text.", summarized: true };
  view.readAll(env.createCx());
  await tick();
  assert.deepEqual(stopIds, ["prev-1"]);
  assert.equal(launchedJobs.length, 0, "new say.py --job must not detach before --stop resolves");

  stopResolvers.shift()({ code: 0, stdout: "", stderr: "" });
  await env.flushSpawns();
  assert.equal(launchedJobs.length, 1);
  assert.equal(launchedJobs[0].sentences[0], "Alpha. Full reply text.");

  // 2. pollSelection() stop(selection) -> say(selection) also waits on stopGate
  stopIds.length = 0;
  launchedJobs.length = 0;
  view.current = { id: "sel-1", terminal: "selection", sentences: ["Old sel."], index: 0, summary: false };
  view.lastSpoken = "";
  view.wasActive = true;
  view.clipLast = { primary: "", clipboard: "old" };
  view.inTerminal = async () => true;
  const prevExec = env.execImpl;
  env.execImpl = async (cmd, args) => {
    if (args?.[0]?.endsWith("clipread.py")) {
      return { code: 0, stdout: JSON.stringify({ primary: "", clipboard: "new selected text" }), stderr: "" };
    }
    return prevExec(cmd, args);
  };
  await view.pollSelection(env.createCx());
  await tick();
  assert.deepEqual(stopIds, ["sel-1"]);
  assert.equal(launchedJobs.length, 0, "selection --job must not detach before prior --stop resolves");
  stopResolvers.shift()({ code: 0, stdout: "", stderr: "" });
  await env.flushSpawns();
  assert.equal(launchedJobs.length, 1);
  assert.equal(launchedJobs[0].terminal, "selection");

  // 3. Rapid stop() while waiting on stopGate drops the superseded job cleanly
  stopIds.length = 0;
  launchedJobs.length = 0;
  view.current = { id: "live-1", terminal: "t1", sentences: ["Live."], index: 0, summary: false };
  view.stop(env.createCx(), "t1");
  view.say("t1", "Superseded job.", env.createCx(), false, true);
  await tick();
  assert.deepEqual(stopIds, ["live-1"]);
  assert.equal(launchedJobs.length, 0);
  const supersededId = view.current.id;
  view.stop(env.createCx(), "t1");
  await tick();
  // Second stop is queued behind first stop on stopGate
  assert.equal(stopIds.length, 1);
  assert.equal(view.current, null);

  stopResolvers.shift()({ code: 0, stdout: "", stderr: "" });
  await tick();
  assert.deepEqual(stopIds, ["live-1", supersededId]);
  assert.equal(launchedJobs.length, 0, "superseded job must never launch");

  stopResolvers.shift()({ code: 0, stdout: "", stderr: "" });
  await env.flushSpawns();
  assert.equal(launchedJobs.length, 0);
});

test("progress() unwedges queue on external preview preemption and preserves pre-launch job", async () => {
  let nowJson = JSON.stringify({ job: "old-0", index: -1, pid: null, done: true });
  const launchedJobs = [];
  const env = resetHerdrTestEnv({
    agents: sampleAgents(),
    spaces: sampleSpaces(),
    window: { platform: "macos", titlebar: "none", buttons: true, maximized: false, fullscreen: false, active: true, visible: true },
    focused: { space: "sp1", tab: "tb1", pane: "p1", terminal: "t1", agent: "t1" },
    watchFolderImpl: () => Promise.reject(new Error("stop")),
    nextCommandImpl: () => Promise.reject(new Error("stop")),
    readTextFileImpl: async (p) => (String(p).endsWith("now.json") ? nowJson : null),
    execImpl: async (_cmd, args) => {
      if (args?.[0]?.endsWith("say.py") && args?.[1] === "--check") {
        return { code: 0, stdout: JSON.stringify({ ok: true, bifrost_key: true }), stderr: "" };
      }
      if (args?.[0] === "-c" && args.includes("--job")) {
        launchedJobs.push(JSON.parse(args[args.indexOf("--job") + 1]));
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const view = new VoiceAgent();
  view.init({}, env.createCx());
  await env.flushSpawns();

  // Launch job 1 while now.json still holds previous completed job "old-0"
  view.say("t1", "First job.", env.createCx(), false, true);
  await env.flushSpawns();
  assert.equal(launchedJobs.length, 1);
  const firstId = launchedJobs[0].job;
  assert.equal(view.current?.id, firstId);
  assert.equal(view.current?.preLaunchJob, "old-0");
  assert.equal(view.current?.launched, true);

  // Stale "old-0" in now.json must NOT drop job 1 prematurely
  await view.progress(env.createCx());
  assert.equal(view.current?.id, firstId);

  // Queue job 2 behind job 1
  view.say("t1", "Second job.", env.createCx(), false, true);
  assert.equal(view.jobs.length, 1);

  // Observe job 1 starting, then external preview preempts while still playing (done: false)
  nowJson = JSON.stringify({ job: firstId, index: 0, pid: 1001, done: false });
  await view.progress(env.createCx());
  assert.equal(view.current?.observed, true);

  nowJson = JSON.stringify({ job: "preview-999-1", index: 0, pid: 2002, done: false });
  await view.progress(env.createCx());
  assert.equal(view.current?.id, firstId, "must wait for active preview to finish before launching job 2");
  assert.equal(view.current?.preemptedBy, "preview-999-1");
  assert.equal(launchedJobs.length, 1);

  // Once preview finishes (done: true), queue unwedges and launches job 2
  nowJson = JSON.stringify({ job: "preview-999-1", index: -1, pid: null, done: true });
  await view.progress(env.createCx());
  await env.flushSpawns();
  assert.equal(launchedJobs.length, 2);
  assert.equal(launchedJobs[1].sentences[0], "Alpha. Second job.");
  const secondId = launchedJobs[1].job;

  // Pre-observation preemption by a preview right after launch also unwedges cleanly
  view.say("t1", "Third job.", env.createCx(), false, true);
  nowJson = JSON.stringify({ job: "preview-1000-2", index: -1, pid: null, done: true });
  await view.progress(env.createCx());
  await env.flushSpawns();
  assert.equal(view.current?.id, launchedJobs[2].job);
  assert.notEqual(view.current?.id, secondId);
});

test("close() cancels active current job ID before global --stop and still stops when current is null", async () => {
  const stopCalls = [];
  const env = resetHerdrTestEnv({
    agents: sampleAgents(),
    spaces: sampleSpaces(),
    focused: { space: "sp1", tab: "tb1", pane: "p1", terminal: "t1", agent: "t1" },
    watchFolderImpl: () => Promise.reject(new Error("stop")),
    nextCommandImpl: () => Promise.reject(new Error("stop")),
    execImpl: async (_cmd, args) => {
      if (args?.[0]?.endsWith("say.py") && args?.[1] === "--check") {
        return { code: 0, stdout: JSON.stringify({ ok: true, bifrost_key: true }), stderr: "" };
      }
      if (args?.[0]?.endsWith("say.py") && args?.[1] === "--stop") {
        stopCalls.push(args.slice(1));
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const view = new VoiceAgent();
  view.init({}, env.createCx());
  await env.flushSpawns();

  // 1. Active current job: cancels activeId first, then global --stop
  view.current = { id: "active-close-1", terminal: "t1", sentences: ["Hello."], index: 0 };
  await view.close();
  assert.deepEqual(stopCalls, [["--stop", "active-close-1"], ["--stop"]]);
  assert.equal(view.current, null);

  // 2. current === null: still invokes global --stop to clean up orphaned/mid-spawn say.py
  stopCalls.length = 0;
  await view.close();
  assert.deepEqual(stopCalls, [["--stop"]]);
});

test("floating banner pins right controls (Voices and close X) outside flex-1 left cluster", async () => {
  const env = resetHerdrTestEnv({
    agents: sampleAgents(),
    spaces: sampleSpaces(),
    props: { overlay: "ov-voice-1" },
    focused: { space: "sp1", tab: "tb1", pane: "p1", terminal: "t1", agent: "t1" },
    watchFolderImpl: () => Promise.reject(new Error("stop")),
    nextCommandImpl: () => Promise.reject(new Error("stop")),
    execImpl: async (_cmd, args) => {
      if (args?.[0]?.endsWith("say.py") && args?.[1] === "--check") {
        return { code: 0, stdout: JSON.stringify({ ok: true, bifrost_key: true }), stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const view = new VoiceAgent();
  view.init({}, env.createCx());
  await env.flushSpawns();
  view.lastReply = { terminal: "t1", text: "Long reply", summarized: true };
  view.current = { id: "j1", terminal: "t1", sentences: ["Alpha. Hi"], index: 0, summary: true };

  const tree = view.render();
  const left = findById(tree, "banner-left-controls");
  const right = findById(tree, "banner-right-controls");
  assert.ok(left, "banner-left-controls should exist");
  assert.ok(right, "banner-right-controls should exist");
  assert.ok(findById(right, "voices"), "Voices chip must live in pinned right controls");
  const closeBtn = findById(right, "close");
  assert.ok(closeBtn, "close X button must live in pinned right controls when floating");
  closeBtn._handlers.click({}, env.createCx());
  assert.equal(env.closeOverlayCalls.length, 1);
  assert.equal(env.closeOverlayCalls[0].id, "ov-voice-1");
});
