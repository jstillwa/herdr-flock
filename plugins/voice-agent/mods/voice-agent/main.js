import { View, div, svg } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import * as fs from "fs/promises";
import { agents, checking, focused, panes, window, theme, exec, home, readTextFile, watchFolder, shared, setShared, nextCommand, props, closeOverlay, openOverlay } from "herdr";
import { findPython, detach, ensureDirs, touchFile, removeFile, chunks, looksSecret, makeSleepFn, runHc } from "./platform.js";

// Scripts and runtime state live in ~/.local/share/herdr-voice-agent:
//   spool/<terminal>.json  replies from optional local Claude hooks ({kind: "say" | "stop", id, text})
//   spool/.heartbeat       touched while this mod runs, so hooks hand replies to it
//   state/now.json         what say.py is reading ({job, index, done})
//   voices/*.onnx          optional local Piper voice packs
const DATA = `${home()}/.local/share/herdr-voice-agent`;
const BIN = `${DATA}/bin`;
const DEFAULT_TTS_MODEL = "gemini-3.8-flash-lite-tts";
const SYSTEM_VOICES_LINUX = ["male1", "female1", "male2", "female2", "male3", "female3"];
const SYSTEM_VOICES_MACOS = ["Samantha", "Daniel", "Karen", "Rishi", "Reed", "Eddy"];
const SYSTEM_VOICES_WINDOWS = ["David", "Zira"];
const ICON = (name) => `mods/voice-agent/${name}.svg`;
const MAX_CHARS = 6000;
const SHORT = 400; // characters; shorter replies are read as they are
const AUTO_SETTLE_MS = 800; // let output flush and local hooks land before reading scrollback
const HOOK_DEDUPE_WINDOW_MS = 3000;

export default class VoiceAgent extends View {
  init(_props, cx) {
    this.py = "python3";
    this.jobs = [];       // { terminal, sentences, summary } waiting
    this.current = null;  // { id, terminal, sentences, index, summary } being read
    this.held = {};       // terminal -> sentences paused by global mute
    this.seen = {};       // terminal -> last spool event handled
    this.packs = [];      // optional local Piper voice names
    this.mic = "idle";    // idle | recording | transcribing
    this.readingLast = null; // terminal address while fetching/extracting last response
    this.heard = null;    // { text, to } after a spoken prompt or status hint
    this.clipOk = true;
    this.clipLast = {};
    this.wasActive = false;
    this.lastSpoken = "";
    this.lastTerminal = null;
    this.lastReply = null;   // { terminal, text, summarized } for Read all
    this.lastReplies = {};   // terminal -> { text, raw, full } from latest hook reply
    this.pending = {};       // terminal -> reply id being summarized
    this.agentStatuses = {}; // terminal -> last observed status for working -> done/blocked detection
    this.agentStatusSeeded = false;
    this.autoReading = {};   // terminal -> active auto-read token
    this.lastHookAt = {};    // terminal -> ms timestamp of last local hook spool event
    this.lastAutoSpoken = {}; // terminal -> last extracted reply text to ignore status flicker
    this.hasBifrost = true;
    this.ready = true;

    if (checking()) return;

    cx.spawn(async (cx) => {
      this.py = await findPython();
      await ensureDirs(this.py, [`${DATA}/spool`, `${DATA}/state`, `${DATA}/voices`]);
      const chk = await exec(this.py, [`${BIN}/say.py`, "--check"]).catch(() => null);
      let info = null;
      try { info = JSON.parse(chk?.stdout ?? ""); } catch {}
      this.hasBifrost = Boolean(info?.bifrost_key);
      this.ready = Boolean(info?.ok);
      cx.notify();

      await this.beat();
      await this.loadPacks();
      await this.scan(cx, false); // what was waiting before Herdr started stays unsaid
      this.seedAgentStatuses();
      cx.spawn(async (cx) => {
        try {
          for (;;) {
            await watchFolder(`${DATA}/state`);
            await this.progress(cx);
          }
        } catch {}
      });
      try {
        for (;;) {
          await watchFolder(`${DATA}/spool`);
          await this.scan(cx, true);
        }
      } catch {}
    });
    cx.timer.every(20000, () => { this.beat(); });
    cx.timer.every(1000, (cx) => {
      this.pollAgentTransitions(cx);
      if (shared("voice-agent.select") && !this.polling) cx.spawn(async (cx) => this.pollSelection(cx));
    });
    cx.spawn(async (cx) => {
      try {
        for (;;) {
          const c = await nextCommand();
          if (c === "stop") this.stop(cx);
          else if (c === "mute") this.toggleMute(cx);
          else if (c === "select") this.toggleSelect(cx);
          else if (c === "talk") this.talk(cx);
          else if (c === "last") this.readLast(cx);
          else if (c === "full") this.readAll(cx);
          else if (c === "summary") this.toggleMode(cx);
          else if (c === "agents") this.openAgents();
          else if (c === "focused") this.toggleFollowFocused(cx);
          cx.notify();
        }
      } catch {}
    });
  }

  async close() {
    await removeFile(this.py, `${DATA}/spool/.heartbeat`);
    if (this.current) await exec(this.py, [`${BIN}/say.py`, "--stop"]).catch(() => {});
    if (this.mic === "recording") await exec(this.py, [`${BIN}/listen.py`, "cancel"]).catch(() => {});
  }

  beat() {
    return touchFile(this.py, `${DATA}/spool/.heartbeat`);
  }

  async loadPacks() {
    const names = await fs.readdir(`${DATA}/voices`).catch(() => []);
    this.packs = names.filter((n) => n.endsWith(".onnx") && names.includes(`${n}.json`)).map((n) => n.slice(0, -5)).sort();
  }

  // ---- routing & agent selection (all agents OFF by default) ----

  scope() {
    const s = shared("voice-agent.scope");
    return s === "focused" || s === "all" ? s : "selected";
  }

  focusedAgent() {
    const list = agents();
    const f = focused();
    const has = (t) => t && list.some((a) => a.address === t);
    if (has(f?.agent)) return f.agent;
    if (has(f?.terminal)) return f.terminal;
    return null;
  }

  isEnabled(terminal) {
    if (terminal === "selection") return true;
    const sc = this.scope();
    if (sc === "all") return true;
    if (sc === "focused") return terminal === this.focusedAgent();
    return Boolean((shared("voice-agent.on") ?? {})[terminal]);
  }

  silenced(terminal) {
    if (Boolean(shared("voice-agent.muted"))) return true;
    return !this.isEnabled(terminal);
  }

  openAgents() {
    openOverlay({ mod: "voice-agent-agents", kind: "popup", width: 440 });
  }

  toggleFollowFocused(cx) {
    const next = this.scope() === "focused" ? "selected" : "focused";
    setShared("voice-agent.scope", next);
    if (next !== "focused" && this.current && this.current.terminal !== "selection" && !this.isEnabled(this.current.terminal)) {
      this.stop(cx, this.current.terminal);
    }
    cx.notify();
  }

  // ---- replies from the hook ----

  async scan(cx, speak) {
    const names = await fs.readdir(`${DATA}/spool`).catch(() => []);
    for (const name of names) {
      if (name.startsWith(".") || !name.endsWith(".json")) continue;
      let ev;
      try { ev = JSON.parse(await readTextFile(`${DATA}/spool/${name}`)); } catch { continue; }
      if (!ev?.id || !ev.terminal || this.seen[ev.terminal] === ev.id) continue;
      this.seen[ev.terminal] = ev.id;
      if (!speak) continue;
      if (ev.kind === "stop") this.stop(cx, ev.terminal);
      else if (ev.kind === "say" && ev.text) {
        this.lastHookAt[ev.terminal] = Date.now();
        this.lastReplies[ev.terminal] = { text: ev.full || ev.text, raw: ev.raw || "" };
        this.reply(ev, cx);
      }
    }
  }

  // ---- universal hc agent status watcher (working -> done / blocked) ----

  seedAgentStatuses() {
    this.agentStatuses = {};
    for (const a of agents() || []) {
      if (a?.address) this.agentStatuses[a.address] = String(a.status || "").toLowerCase();
    }
    this.agentStatusSeeded = true;
  }

  pollAgentTransitions(cx) {
    if (!this.agentStatusSeeded) return this.seedAgentStatuses();
    const list = agents() || [];
    const alive = new Set();
    for (const a of list) {
      const addr = a?.address;
      if (!addr) continue;
      alive.add(addr);
      const prev = this.agentStatuses[addr];
      const cur = String(a.status || "").toLowerCase();
      this.agentStatuses[addr] = cur;
      if (prev === "working" && (cur === "done" || cur === "blocked")) {
        if (this.isEnabled(addr) && !this.autoReading[addr]) {
          this.autoReadAgent(addr, cx);
        }
      }
    }
    for (const addr of Object.keys(this.agentStatuses)) {
      if (!alive.has(addr)) {
        delete this.agentStatuses[addr];
        delete this.lastAutoSpoken[addr];
      }
    }
  }

  autoReadAgent(terminal, cx) {
    const token = `${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    const startedAt = Date.now();
    this.autoReading[terminal] = token;
    cx.spawn(async (asyncCx) => {
      try {
        if (typeof asyncCx?.sleep === "function") {
          await asyncCx.sleep(AUTO_SETTLE_MS);
        }
        if (this.autoReading[terminal] !== token) return;
        if ((this.lastHookAt[terminal] || 0) >= startedAt - HOOK_DEDUPE_WINDOW_MS) return;
        if (!this.isEnabled(terminal) || this.readingLast === terminal) return;

        const cap = await runHc(["read", terminal, "--lines", "350"], {
          timeoutMs: 10000,
          sleep: makeSleepFn(asyncCx),
        }).catch(() => null);
        if (this.autoReading[terminal] !== token) return;
        const rawCapture = cap?.code === 0 ? (cap.stdout ?? "") : "";
        if (!rawCapture.trim()) return;

        const ext = await exec(this.py, [`${BIN}/read_last.py`, rawCapture.slice(-16000)]).catch(() => null);
        if (this.autoReading[terminal] !== token) return;
        if ((this.lastHookAt[terminal] || 0) >= startedAt - HOOK_DEDUPE_WINDOW_MS) return;
        if (!this.isEnabled(terminal)) return;

        let parsed = null;
        try { parsed = JSON.parse(ext?.stdout ?? ""); } catch {}
        const fullText = String(parsed?.full ?? "").trim();
        const summaryText = String(parsed?.summary ?? "").trim();
        const fullOrFallback = fullText || summaryText;
        if (!fullOrFallback) return;
        if (this.lastAutoSpoken[terminal] === fullOrFallback) return;
        this.lastAutoSpoken[terminal] = fullOrFallback;

        const wantSummary = (shared("voice-agent.mode") ?? "summary") === "summary";
        const useSummary = wantSummary && Boolean(summaryText) && fullOrFallback.length > SHORT;
        const spoken = useSummary ? summaryText : fullOrFallback;
        this.lastReply = { terminal, text: fullOrFallback, summarized: useSummary };
        this.say(terminal, spoken, asyncCx, useSummary, false);
      } finally {
        if (this.autoReading[terminal] === token) delete this.autoReading[terminal];
      }
    });
  }

  // Long replies are read as a summary (voice-agent.mode "summary", the default); Read all reads
  // the whole reply. Replies from disabled agents are ignored completely (not summarized or queued).
  reply(ev, cx) {
    const { terminal, text, raw, full } = ev;
    if (!this.isEnabled(terminal)) return;
    if (full) return this.question(ev, cx);
    const summarize = (shared("voice-agent.mode") ?? "summary") === "summary" && Boolean(raw) && text.length > SHORT;
    this.lastReply = { terminal, text, summarized: summarize };
    if (!summarize) return this.say(terminal, text, cx);
    this.pending[terminal] = ev.id;
    cx.notify();
    cx.spawn(async (cx) => {
      const r = await exec(this.py, [`${BIN}/summarize.py`, raw]).catch(() => null);
      if (this.pending[terminal] !== ev.id) return;
      delete this.pending[terminal];
      if (!this.isEnabled(terminal)) return;
      const summary = r?.code === 0 ? r.stdout.trim() : "";
      this.say(terminal, summary || `${chunks(text).slice(0, 2).join(" ")} The full reply is on screen.`, cx, true);
    });
  }

  // A question or prompt the agent waits on: its explanation (summarized when long), then the
  // question and option labels as they are. Read all adds the options' descriptions.
  question(ev, cx) {
    const { terminal, text, raw, full, intro } = ev;
    if (!this.isEnabled(terminal)) return;
    this.lastReply = { terminal, text: full, summarized: true };
    const summarize = (shared("voice-agent.mode") ?? "summary") === "summary" && Boolean(raw) && (intro ?? "").length > SHORT;
    if (!summarize) return this.say(terminal, `${intro ?? ""} ${text}`.trim(), cx);
    this.pending[terminal] = ev.id;
    cx.notify();
    cx.spawn(async (cx) => {
      const r = await exec(this.py, [`${BIN}/summarize.py`, raw]).catch(() => null);
      if (this.pending[terminal] !== ev.id) return;
      delete this.pending[terminal];
      if (!this.isEnabled(terminal)) return;
      const summary = r?.code === 0 ? r.stdout.trim() : chunks(intro).slice(0, 2).join(" ");
      this.say(terminal, `${summary} ${text}`, cx, true);
    });
  }

  readAll(cx) {
    const last = this.lastReply;
    if (!last) return;
    this.stop(cx, last.terminal);
    this.lastReply = { ...last, summarized: false };
    this.say(last.terminal, last.text, cx, false, true);
  }

  readTarget() {
    const list = agents();
    const f = focused();
    if (f?.agent) return f.agent;
    if (f?.terminal) return f.terminal;
    if (this.lastTerminal && list.some((a) => a.address === this.lastTerminal)) return this.lastTerminal;
    const firstOn = list.find((a) => this.isEnabled(a.address));
    return firstOn?.address ?? list[0]?.address ?? null;
  }

  // Explicitly reads the last response of the focused (or target) agent, whether or not
  // hooks are installed or that agent is enabled for auto-read.
  readLast(cx) {
    if (this.readingLast || this.mic === "recording") return;
    if (shared("voice-agent.muted")) {
      this.heard = { text: "Speech is muted \u2014 turn Speech on to listen", to: null };
      cx.notify();
      cx.timer.after(5000, (cx) => { this.heard = null; cx.notify(); });
      return;
    }
    const to = this.readTarget();
    if (!to) {
      this.heard = { text: "No agent terminal to read from", to: null };
      cx.notify();
      return;
    }
    this.stop(cx);
    this.readingLast = to;
    this.heard = null;
    cx.notify();

    cx.spawn(async (cx) => {
      const cap = await runHc(["read", to, "--lines", "350"], { timeoutMs: 10000, sleep: makeSleepFn(cx) }).catch(() => null);
      if (this.readingLast !== to) return;
      const rawCapture = cap?.code === 0 ? (cap.stdout ?? "") : "";

      if (!rawCapture.trim()) {
        const cached = this.lastReplies[to]?.text;
        this.readingLast = null;
        if (!cached) {
          this.heard = { text: `Nothing to read in ${to}`, to: null };
          cx.notify();
          cx.timer.after(6000, (cx) => { this.heard = null; cx.notify(); });
          return;
        }
        const useSummary = (shared("voice-agent.mode") ?? "summary") === "summary" && cached.length > SHORT;
        this.lastReply = { terminal: to, text: cached, summarized: useSummary };
        this.say(to, cached, cx, false, true);
        return;
      }

      const ext = await exec(this.py, [`${BIN}/read_last.py`, rawCapture.slice(-16000)]).catch(() => null);
      if (this.readingLast !== to) return;
      this.readingLast = null;

      let parsed = null;
      try { parsed = JSON.parse(ext?.stdout ?? ""); } catch {}
      const fullText = String(parsed?.full ?? "").trim();
      const summaryText = String(parsed?.summary ?? "").trim();

      if (!fullText && !summaryText) {
        this.heard = { text: "Couldn't find an assistant reply on screen", to: null };
        cx.notify();
        cx.timer.after(6000, (cx) => { this.heard = null; cx.notify(); });
        return;
      }

      const fullOrFallback = fullText || summaryText;
      const wantSummary = (shared("voice-agent.mode") ?? "summary") === "summary";
      const useSummary = wantSummary && Boolean(summaryText) && fullOrFallback.length > SHORT;
      const spoken = useSummary ? summaryText : fullOrFallback;
      this.lastReply = { terminal: to, text: fullOrFallback, summarized: useSummary };
      this.say(to, spoken, cx, useSummary, true);
    });
  }

  toggleMode(cx) {
    setShared("voice-agent.mode", (shared("voice-agent.mode") ?? "summary") === "summary" ? "full" : "summary");
    cx.notify();
  }

  // While muted globally, replies for enabled agents wait in `held` until unmuted.
  // Disabled agents never queue or hold stale replies unless forced by an explicit user click.
  say(terminal, text, cx, summary = false, force = false) {
    if (!force && !this.isEnabled(terminal)) return;
    const sentences = chunks(text.slice(0, MAX_CHARS));
    if (!sentences.length) return;
    if (terminal !== "selection") this.lastTerminal = terminal;
    if (!force && shared("voice-agent.muted")) {
      if (terminal !== "selection") this.held[terminal] = sentences;
      cx.notify();
      return;
    }
    this.jobs.push({ terminal, sentences, summary, force });
    this.next(cx);
  }

  // ---- the reader (say.py runs one job at a time and reports progress in state/now.json) ----

  ttsModel() {
    return String(shared("voice-agent.tts_model") ?? DEFAULT_TTS_MODEL);
  }

  next(cx) {
    while (!this.current && this.jobs.length) {
      const candidate = this.jobs[0];
      if (!candidate.force && !this.isEnabled(candidate.terminal)) {
        this.jobs.shift();
        continue;
      }
      break;
    }
    if (this.current || !this.jobs.length) return cx.notify();
    const job = this.jobs.shift();
    const id = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    this.current = { ...job, id, index: 0 };
    cx.notify();
    cx.spawn(async () => {
      await this.loadPacks();
      if (this.current?.id !== id) return;
      const spec = {
        job: id,
        terminal: job.terminal,
        sentences: job.sentences,
        voice: this.voiceFor(job.terminal),
        model: this.ttsModel(),
        speed: Number(shared("voice-agent.speed") ?? 1),
      };
      await detach(this.py, [this.py, `${BIN}/say.py`, "--job", JSON.stringify(spec)]).catch(() => {});
    });
  }

  async progress(cx) {
    let now;
    try { now = JSON.parse(await readTextFile(`${DATA}/state/now.json`)); } catch { return; }
    if (!this.current || now?.job !== this.current.id) return;
    if (now.done) {
      this.current = null;
      this.next(cx);
    } else {
      this.current.index = now.index;
      cx.notify();
    }
  }

  // Without a terminal: everything. With one: only what that terminal asked to say.
  stop(cx, terminal) {
    if (!terminal || this.readingLast === terminal) this.readingLast = null;
    const mine = (t) => !terminal || t === terminal;
    this.jobs = this.jobs.filter((j) => !mine(j.terminal));
    for (const t of Object.keys(this.held)) if (mine(t)) delete this.held[t];
    for (const t of Object.keys(this.pending)) if (mine(t)) delete this.pending[t];
    for (const t of Object.keys(this.autoReading)) if (mine(t)) delete this.autoReading[t];
    if (this.current && mine(this.current.terminal)) {
      const id = this.current.id;
      this.current = null;
      cx.spawn(async (cx) => {
        await exec(this.py, [`${BIN}/say.py`, "--stop", id]).catch(() => {});
        this.next(cx);
      });
    }
    cx.notify();
  }

  // Global mute pauses active/queued sentences from enabled agents to resume when unmuted.
  hold(cx, terminal) {
    const kept = {};
    const keep = (t, sentences) => { if (t !== "selection" && (!terminal || t === terminal)) (kept[t] ??= []).push(...sentences); };
    if (this.current) keep(this.current.terminal, this.current.sentences.slice(Math.max(0, this.current.index)));
    for (const j of this.jobs) keep(j.terminal, j.sentences);
    this.stop(cx, terminal);
    Object.assign(this.held, kept);
  }

  resume(cx, terminal) {
    for (const [t, sentences] of Object.entries(this.held)) {
      if ((terminal && t !== terminal) || this.silenced(t)) continue;
      delete this.held[t];
      this.jobs.push({ terminal: t, sentences });
    }
    this.next(cx);
  }

  // voice-agent.voices: { default?, <terminal>? } of "gemini:<voice>" | "system:<voice>" | "piper:<pack>".
  voiceFor(terminal) {
    const chosen = shared("voice-agent.voices") ?? {};
    const pick = chosen[terminal] ?? chosen.default;
    if (pick && (!pick.startsWith("piper:") || this.packs.includes(pick.slice(6)))) return pick;
    if (this.hasBifrost) return "gemini:Kore";
    if (this.packs.length) return `piper:${this.packs[0]}`;
    const n = parseInt(terminal.replace(/\D/g, ""), 10) || 0;
    const plat = window()?.platform;
    const sys = plat === "windows"
      ? SYSTEM_VOICES_WINDOWS
      : (plat === "macos" ? SYSTEM_VOICES_MACOS : SYSTEM_VOICES_LINUX);
    return `system:${sys[n % sys.length]}`;
  }

  toggleMute(cx) {
    const muted = !shared("voice-agent.muted");
    setShared("voice-agent.muted", muted);
    if (muted) this.hold(cx);
    else this.resume(cx);
  }

  // ---- talking to an agent ----

  // The agent being looked at, else the one that spoke last, else the first enabled, else the first.
  target() {
    const list = agents();
    const f = focused();
    const has = (t) => t && list.some((a) => a.address === t);
    if (has(f?.agent)) return f.agent;
    if (has(f?.terminal)) return f.terminal;
    if (has(this.lastTerminal)) return this.lastTerminal;
    const firstOn = list.find((a) => this.isEnabled(a.address));
    return firstOn?.address ?? list[0]?.address ?? null;
  }

  talk(cx) {
    if (this.mic === "recording") return this.send(cx);
    if (this.mic !== "idle") return;
    const to = this.target();
    if (!to) {
      this.heard = { text: "No agent to talk to", to: null };
      return cx.notify();
    }
    this.stop(cx); // don't listen to ourselves
    this.mic = "recording";
    this.micTarget = to;
    this.heard = null;
    cx.notify();
    cx.spawn(async (cx) => {
      const r = await exec(this.py, [`${BIN}/listen.py`, "start"]).catch(() => null);
      if (r?.code !== 0) {
        let why = "";
        try { why = JSON.parse(r?.stdout ?? "").error ?? ""; } catch { /* no details */ }
        this.mic = "idle";
        this.heard = { text: why || "Couldn't start the microphone", to: null };
        cx.notify();
      }
    });
  }

  send(cx) {
    this.mic = "transcribing";
    cx.notify();
    cx.spawn(async (cx) => {
      const r = await exec(this.py, [`${BIN}/listen.py`, "stop"]).catch((e) => ({ code: -1, stdout: "", stderr: String(e) }));
      let text = "";
      try { text = JSON.parse(r?.stdout ?? "").text ?? ""; } catch { /* nothing heard */ }
      let sent = null;
      if (text) sent = await runHc(["send", "--json", this.micTarget, text], { timeoutMs: 10000, sleep: makeSleepFn(cx) }).catch((e) => ({ code: -1, stdout: "", stderr: String(e) }));
      const failed = sent && sent.code !== 0;
      this.log({ to: this.micTarget, text, listen: { code: r?.code, stderr: r?.stderr?.slice(-500) },
        send: sent && { code: sent.code, stdout: sent.stdout.slice(-500), stderr: sent.stderr.slice(-500) } });
      this.heard = !text ? { text: r?.code === 0 ? "Didn't catch that" : "Couldn't transcribe the recording", to: null }
        : failed ? { text: `Couldn't send "${text}": ${(sent.stderr || sent.stdout).trim().split("\n").pop()}`, to: null }
        : { text, to: this.micTarget };
      this.mic = "idle";
      cx.notify();
      cx.timer.after(10000, (cx) => { this.heard = null; cx.notify(); });
    });
  }

  // state/talk.log: the last 100 recordings, one JSON line each, for troubleshooting. Only this
  // user can read it.
  log(entry) {
    const line = JSON.stringify({ at: new Date().toISOString(), ...entry });
    const script = 'umask 077; printf "%s\\n" "$1" >> "$2" && tail -n 100 "$2" > "$2.tmp" && mv "$2.tmp" "$2"';
    exec("sh", ["-c", script, "sh", line, `${DATA}/state/talk.log`]).catch(() => {});
  }

  cancelTalk(cx) {
    this.mic = "idle";
    cx.spawn(async () => { await exec(this.py, [`${BIN}/listen.py`, "cancel"]).catch(() => {}); });
  }

  // ---- reading highlighted or copied text ----

  toggleSelect(cx) {
    const on = !shared("voice-agent.select");
    setShared("voice-agent.select", on);
    this.clipLast = {};
    this.clipOk = true;
    if (!on) this.stop(cx, "selection");
  }

  async pollSelection(cx) {
    this.polling = true;
    const win = window();
    const active = Boolean(win?.active && win?.visible !== false);
    if (!active) {
      this.wasActive = false;
      this.polling = false;
      return;
    }
    const ours = this.wasActive;
    this.wasActive = true;
    try {
      const r = win?.platform === "linux"
        ? await exec("env", ["GDK_BACKEND=x11", "python3", "-I", `${BIN}/clipread.py`]).catch(() => null)
        : await exec(this.py, [`${BIN}/clipread.py`]).catch(() => null);
      let now;
      try { now = JSON.parse(r?.stdout ?? ""); } catch { now = null; }
      if (Boolean(now) !== this.clipOk) { this.clipOk = Boolean(now); cx.notify(); }
      if (!now) return;
      for (const which of ["primary", "clipboard"]) {
        const text = (now[which] ?? "").trim();
        const first = !(which in this.clipLast);
        const changed = text !== this.clipLast[which];
        this.clipLast[which] = text;
        if (first || !changed || !text || !ours || text === this.lastSpoken || shared("voice-agent.muted") || looksSecret(text)) continue;
        if (!(await this.inTerminal(text, cx))) continue;
        this.lastSpoken = text;
        this.stop(cx, "selection");
        this.say("selection", text, cx, false, true);
      }
    } finally {
      this.polling = false;
    }
  }

  async inTerminal(text, cx = null) {
    const needle = text.replace(/\s+/g, "");
    const f = focused();
    const shown = panes().filter((p) => p.tab === f?.tab && p.terminal).map((p) => p.terminal);
    const sleep = makeSleepFn(cx);
    for (const terminal of new Set([f?.terminal, ...shown].filter(Boolean))) {
      const r = await runHc(["read", terminal, "--lines", "300"], { timeoutMs: 10000, sleep }).catch(() => null);
      if (r?.code === 0 && r.stdout.replace(/\s+/g, "").includes(needle)) return true;
    }
    return false;
  }

  // ---- the banner ----

  render() {
    const t = theme();
    const muted = Boolean(shared("voice-agent.muted"));
    const select = Boolean(shared("voice-agent.select"));
    const sc = this.scope();
    const list = agents();
    const fAddr = this.focusedAgent();
    const enabled = list.filter((a) => this.isEnabled(a.address));
    const who = (terminal) => terminal === "selection" ? "Selection" : (list.find((a) => a.address === terminal)?.space_name ?? terminal);
    const waiting = Object.keys(this.held).filter((k) => this.held[k].length);

    const chip = (id, on, icon, label, tip, click, color, trailingIcon, maxW) => h_flex().id(id).flex_shrink_0().gap(6).items_center()
      .px(9).h(22).rounded(11).border(1).cursor_pointer().tooltip(tip)
      .when(Boolean(maxW), (el) => el.max_w(maxW))
      .border_color(on ? (color ?? t.accent) : t.border)
      .bg(on ? (color ?? t.accent) : t.surface)
      .text_color(on ? t.accent_foreground : t.muted)
      .hover((s) => s.bg(on ? (color ?? t.accent) : t.hover))
      .on_mouse_down("left", (_e, cx) => cx.stop_propagation())
      .on_click((_e, cx) => { click(cx); cx.notify(); })
      .child(svg(ICON(icon)).size(12).flex_shrink_0().text_color(on ? t.accent_foreground : t.muted))
      .when(Boolean(label), (el) => el.child(maxW ? div().min_w(0).truncate().child(label) : label))
      .when(Boolean(trailingIcon), (el) => el.child(svg(ICON(trailingIcon)).size(10).flex_shrink_0().text_color(on ? t.accent_foreground : t.muted)));

    const agentsOn = sc === "all" || (sc === "focused" && Boolean(fAddr)) || (sc === "selected" && enabled.length > 0);
    const agentsLabel = sc === "focused"
      ? (fAddr ? `Agents: ${who(fAddr)}` : "Agents: Focused")
      : sc === "all"
        ? `Agents: All (${list.length})`
        : enabled.length === 0
          ? "Agents: Off"
          : enabled.length === 1
            ? `Agents: ${enabled[0].space_name}`
            : `Agents: ${enabled.length} on`;
    const agentsTip = sc === "focused"
      ? `Following focused agent${fAddr ? ` (${who(fAddr)} \u00b7 ${fAddr})` : ""}. Click to search & select agents`
      : sc === "all"
        ? `Speaking all ${list.length} agents. Click to search & select agents`
        : enabled.length === 0
          ? "All agents off by default. Click to search and pick which agents speak"
          : `Speaking: ${enabled.map((a) => `${a.space_name} (${a.address})`).join(", ")}. Click to change`;

    const line = (accent, name, text) => h_flex().flex_1().min_w(0).gap(8).items_center()
      .when(Boolean(accent), (el) => el.child(accent))
      .when(Boolean(name), (el) => el.child(div().flex_shrink_0().font_semibold().text_color(t.foreground).child(name)))
      .child(div().min_w(0).truncate().text_color(t.foreground).child(text));
    const bars = div().flex_shrink_0().text_color(t.accent).frames([
      "\u2581\u2583\u2585\u2587",
      "\u2583\u2585\u2587\u2585",
      "\u2585\u2587\u2585\u2583",
      "\u2587\u2585\u2583\u2581",
      "\u2585\u2583\u2581\u2583",
      "\u2583\u2581\u2583\u2585",
    ], 140);
    const spinFrames = ["\u25d0", "\u25d3", "\u25d1", "\u25d2"];
    const dot = div().flex_shrink_0().size(8).rounded(4).bg(t.blocked).loop("opacity", { from: 0.3, to: 1, period: 900 });

    const cur = this.current;
    const pendingFor = Object.keys(this.pending)[0];
    const summaries = (shared("voice-agent.mode") ?? "summary") === "summary";
    const modelLabel = this.hasBifrost ? this.ttsModel() : "system voice";
    let status;
    if (!this.ready) status = line(null, null, "Voice helpers unavailable: check ~/.local/share/herdr-voice-agent/bin");
    else if (this.mic === "recording") status = line(dot, `To ${who(this.micTarget)}`, "Listening\u2026 click Send when you're done");
    else if (this.mic === "transcribing") status = line(div().flex_shrink_0().text_color(t.accent).frames(spinFrames, 120), null, "Turning your words into text\u2026");
    else if (this.readingLast) status = line(div().flex_shrink_0().text_color(t.accent).frames(spinFrames, 120), who(this.readingLast), "Reading last response\u2026");
    else if (cur) status = line(bars, `${who(cur.terminal)}${cur.summary ? " \u00b7 summary" : ""}`, cur.sentences[Math.max(0, cur.index)] ?? "");
    else if (pendingFor) status = line(div().flex_shrink_0().text_color(t.accent).frames(spinFrames, 120), who(pendingFor), "Summarizing the reply\u2026");
    else if (this.heard) status = line(null, this.heard.to ? `You \u2192 ${who(this.heard.to)}` : null, this.heard.text);
    else {
      let idle;
      if (waiting.length) {
        idle = `Paused: ${waiting.map(who).join(", ")}. Turn speech back on to continue`;
      } else if (muted) {
        idle = "Speech muted: replies won't be read";
      } else if (sc === "focused") {
        idle = fAddr
          ? `Following focused: ${who(fAddr)} (${fAddr}) \u00b7 ${modelLabel}`
          : `Following focused: focus an agent terminal \u00b7 ${modelLabel}`;
      } else if (sc === "all") {
        idle = `Listening to all ${list.length} agents \u00b7 ${modelLabel}`;
      } else if (enabled.length === 0) {
        idle = `Agents off by default \u00b7 click Agents to pick who speaks, or Read last for ${who(this.readTarget() ?? "") || "current"}`;
      } else {
        const names = enabled.slice(0, 4).map((a) => `${a.space_name} (${a.address.split("/").pop()})`).join(", ");
        const extra = enabled.length > 4 ? ` +${enabled.length - 4} more` : "";
        idle = `Listening to ${names}${extra} \u00b7 ${modelLabel}`;
      }
      status = div().flex_1().min_w(0).truncate().text_color(waiting.length ? t.muted : t.dim).child(idle);
    }

    const recording = this.mic === "recording";
    const floating = Boolean(props()?.overlay);
    const readLastTarget = this.readTarget();
    const controls = h_flex().gap(8).items_center()
      .child(chip("mute", !muted, muted ? "speaker-off" : "speaker", muted ? "Muted" : "Speech",
        muted ? "Turn speech back on" : "Mute all speech", (cx) => this.toggleMute(cx)))
      .child(chip("talk", recording, "mic", recording ? "Send" : "Talk",
        recording ? "Stop listening and send what you said" : `Say a prompt to ${who(this.target() ?? "") || "an agent"}`,
        (cx) => this.talk(cx), t.blocked))
      .when(recording, (el) => el.child(chip("cancel", false, "stop", "Cancel", "Throw this recording away", (cx) => this.cancelTalk(cx))))
      .when(!recording, (el) => el.child(chip(
        "read-last",
        Boolean(this.readingLast),
        "play",
        this.readingLast ? "Reading\u2026" : "Read last",
        readLastTarget ? `Read the last response from ${who(readLastTarget)} (${readLastTarget})` : "Read the last response from the current agent",
        (cx) => this.readLast(cx),
      )))
      .when(Boolean(cur) && !recording, (el) => el.child(chip("stop", false, "stop", "Stop", "Stop reading now", (cx) => this.stop(cx))))
      .when(Boolean(this.lastReply?.summarized) && !recording, (el) => el.child(chip("full", false, "play", "Read all",
        `Read ${who(this.lastReply.terminal)}'s whole reply instead of the summary`, (cx) => this.readAll(cx))))
      .child(div().w(1).h(16).flex_shrink_0().bg(t.border))
      .child(chip("agents-btn", agentsOn, agentsOn ? "speaker" : "speaker-off", agentsLabel, agentsTip,
        () => this.openAgents(), null, "chevron-down", 210))
      .child(chip("follow-focused", sc === "focused", "voice", "Follow focused",
        sc === "focused" ? "Following whichever agent is focused. Click to return to Selected mode" : "Speak whichever agent terminal is focused",
        (cx) => this.toggleFollowFocused(cx)))
      .child(div().flex_1())
      .child(div().w(1).h(16).flex_shrink_0().bg(t.border))
      .child(chip("select", select, "select", "Read selection",
        select ? "Stop reading highlighted text" : "Read terminal text aloud when you highlight or copy it in Herdr", (cx) => this.toggleSelect(cx)))
      .when(select && !this.clipOk, (el) => el.child(div().flex_shrink_0().text_color(t.blocked).child("can't read the selection")))
      .child(chip("mode", summaries, "summary", summaries ? "Summaries" : "Full replies",
        summaries ? "Long replies are summarized before reading. Click to read them in full" : "Replies are read in full. Click to summarize long ones",
        (cx) => this.toggleMode(cx)))
      .child(chip("voices", false, "voice", "Voices", "Pick Google Gemini TTS model, voices and speed",
        () => openOverlay({ mod: "voice-agent-voices", kind: "dialog", width: 640, height: 0.78 })))
      .when(floating, (el) => el.child(div().id("close").flex_shrink_0().px(4).text_color(t.dim).cursor_pointer()
        .tooltip("Close (reopen: herdr-app do mod.open --name voice-agent)")
        .hover((s) => s.text_color(t.foreground))
        .on_mouse_down("left", (_e, cx) => cx.stop_propagation())
        .on_click(() => closeOverlay(props().overlay))
        .child("\u2715")));

    return v_flex().id("root").size_full().px(12).py(7).gap(6).justify_center().text_size(12)
      .bg(cur || recording ? t.selected : t.chrome)
      .when(!floating, (el) => el.border_t(1).border_color(t.border))
      .child(controls)
      .child(h_flex().h(20).px(2).items_center().text_size(13).child(status));
  }
}
