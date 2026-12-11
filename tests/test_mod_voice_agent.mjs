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
