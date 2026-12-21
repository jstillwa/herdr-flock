import { View, div, svg } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import * as fs from "fs/promises";
import { agents, checking, focused, panes, terminals, window, theme, exec, home, readTextFile, watchFolder, shared, setShared, nextCommand, props, closeOverlay, openOverlay } from "herdr";
import { findPython, detach, ensureDirs, touchFile, removeFile, chunks, looksSecret, makeSleepFn, runHc, captureTerminal, parseLastReply, pickSpokenReply } from "./platform.js";
import { createTurnWatcher, resolveFocusedAgent } from "./watcher.js";
import { WakeController } from "./wake.js";
import { renderBannerStatus } from "./banner.js";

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
const READ_LAST_TIMEOUT_MS = 45000;

export default class VoiceAgent extends View {
  init(_props, cx) {
    this.py = window()?.platform === "windows" ? "python" : "python3";
    this.jobs = [];       // { terminal, sentences, summary } waiting
    this.current = null;  // { id, terminal, sentences, index, summary } being read
    this.held = {};       // terminal -> sentences paused by global mute
    this.seen = {};       // terminal -> last spool event handled
    this.packs = [];      // optional local Piper voice names
    this.mic = "idle";    // idle | starting | recording | transcribing
    this.micSeq = 0;
    this.micSession = null;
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
    this.turnWatcher = createTurnWatcher();
    this.wake = new WakeController(this, { dataDir: DATA, binDir: BIN });
    this.autoReading = {};   // terminal -> { token, extracting }
    this.lastHookAt = {};    // terminal -> ms timestamp of last local hook spool event
    this.lastAutoSpoken = {}; // terminal -> last extracted reply text to ignore status flicker
    this.lastAutoCapture = {}; // terminal -> last raw capture to skip redundant LLM calls
    this.hasBifrost = true;
    this.ready = true;

    if (checking()) return;
    this.seedAgentStatuses();

    cx.spawn(async (cx) => {
      this.py = await findPython();
      await ensureDirs(this.py, [`${DATA}/spool`, `${DATA}/state`, `${DATA}/voices`], [`${DATA}/spool`, `${DATA}/state`]);
      const chk = await exec(this.py, [`${BIN}/say.py`, "--check"]).catch(() => null);
      let info = null;
      try { info = JSON.parse(chk?.stdout ?? ""); } catch {}
      this.hasBifrost = Boolean(info?.bifrost_key);
      this.ready = Boolean(info?.ok);
      cx.notify();

      await this.beat();
      await this.loadPacks();
      await this.scan(cx, false); // what was waiting before Herdr started stays unsaid
      await this.wake.bootstrap(cx);
      cx.spawn(async (cx) => {
        try {
          for (;;) {
            await watchFolder(`${DATA}/state`);
            await this.progress(cx);
            if (shared("voice-agent.wake") || this.wake.state !== "stopped") {
              await this.wake.sync(cx);
            }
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
      if (this.current) cx.spawn(async (asyncCx) => this.progress(asyncCx));
      if (shared("voice-agent.wake")) cx.spawn(async (asyncCx) => this.wake.sync(asyncCx, { configOnly: true }));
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
          else if (c === "wake") this.wake.toggle(cx);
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
    await this.wake.shutdown();
    if (this.current) await exec(this.py, [`${BIN}/say.py`, "--stop"]).catch(() => {});
    if (this.mic === "starting" || this.mic === "recording") {
      const session = this.micSession;
      this.micSeq += 1;
      this.micSession = null;
      this.mic = "idle";
      const cancelArgs = session ? [`${BIN}/listen.py`, "cancel", "--session", session] : [`${BIN}/listen.py`, "cancel"];
      await exec(this.py, cancelArgs).catch(() => {});
    }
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

  focusedAgent(list = agents(), termList = terminals(), focus = focused()) {
    return resolveFocusedAgent(list, termList, focus);
  }

  isEnabled(terminal, fAddr = undefined) {
    if (terminal === "selection") return true;
    const sc = this.scope();
    if (sc === "all") return true;
    if (sc === "focused") return terminal === (fAddr === undefined ? this.focusedAgent() : fAddr);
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

  // ---- universal hc agent turn-done / blocked watcher ----

  seedAgentStatuses() {
    this.turnWatcher.seed(agents(), terminals(), focused(), shared("voice-agent.on"));
  }

  pollAgentTransitions(cx) {
    const { triggered, removed } = this.turnWatcher.poll(
      agents(),
      terminals(),
      focused(),
      shared("voice-agent.on"),
    );
    for (const addr of removed) {
      delete this.lastAutoSpoken[addr];
      delete this.lastAutoCapture[addr];
    }
    for (const item of triggered) {
      if (this.isEnabled(item.address)) {
        this.autoReadAgent(item.address, cx);
      }
    }
  }

  autoReadAgent(terminal, cx) {
    const token = `${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    const startedAt = Date.now();
    this.autoReading[terminal] = { token, extracting: false };
    cx.spawn(async (asyncCx) => {
      let notified = false;
      try {
        if (typeof asyncCx?.sleep === "function") {
          await asyncCx.sleep(AUTO_SETTLE_MS);
        }
        if (this.autoReading[terminal]?.token !== token) return;
        if ((this.lastHookAt[terminal] || 0) >= startedAt - HOOK_DEDUPE_WINDOW_MS) return;
        if (!this.isEnabled(terminal) || this.readingLast === terminal) return;
        if (this.turnWatcher.statusOf(terminal, agents(), terminals()) === "working") return;

        this.autoReading[terminal].extracting = true;
        notified = true;
        asyncCx.notify();

        const rawCapture = await captureTerminal(terminal, asyncCx);
        if (this.autoReading[terminal]?.token !== token || !rawCapture.trim()) return;
        if (this.lastAutoCapture[terminal] === rawCapture && this.lastAutoSpoken[terminal]) return;

        const extracted = await parseLastReply(this.py, BIN, rawCapture, READ_LAST_TIMEOUT_MS, `${DATA}/state`);
        if (this.autoReading[terminal]?.token !== token) return;
        if ((this.lastHookAt[terminal] || 0) >= startedAt - HOOK_DEDUPE_WINDOW_MS) return;
        if (!this.isEnabled(terminal) || !extracted.fullOrFallback) return;
        if (this.lastAutoSpoken[terminal] === extracted.fullOrFallback) return;
        this.lastAutoSpoken[terminal] = extracted.fullOrFallback;
        this.lastAutoCapture[terminal] = rawCapture;

        const wantSummary = (shared("voice-agent.mode") ?? "summary") === "summary";
        const { useSummary, spoken } = pickSpokenReply(extracted, wantSummary, SHORT);
        this.lastReply = { terminal, text: extracted.fullOrFallback, summarized: useSummary };
        this.say(terminal, spoken, asyncCx, useSummary, false);
      } finally {
        if (this.autoReading[terminal]?.token === token) {
          delete this.autoReading[terminal];
          if (notified) asyncCx.notify();
        }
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

  warnIfMuted(cx) {
    if (!shared("voice-agent.muted")) return false;
    this.flashHeard(cx, "Speech is muted \u2014 turn Speech on to listen", null, 5000);
    return true;
  }

  readAll(cx) {
    const last = this.lastReply;
    if (!last) return;
    if (this.warnIfMuted(cx)) return;
    this.stop(cx, last.terminal);
    this.lastReply = { ...last, summarized: false };
    this.say(last.terminal, last.text, cx, false, true);
  }

  readTarget() {
    const list = agents();
    const f = focused();
    if (f?.shown) return f.shown;
    if (f?.agent) return f.agent;
    if (f?.terminal) return f.terminal;
    if (this.lastTerminal && list.some((a) => a.address === this.lastTerminal)) return this.lastTerminal;
    const firstOn = list.find((a) => this.isEnabled(a.address));
    return firstOn?.address ?? list[0]?.address ?? null;
  }

  // Explicitly reads the last response of the focused (or target) agent, whether or not
  // hooks are installed or that agent is enabled for auto-read.
  readLast(cx) {
    if (this.readingLast || this.mic !== "idle") return;
    if (this.warnIfMuted(cx)) return;
    const to = this.readTarget();
    if (!to) return this.flashHeard(cx, "No agent terminal to read from", null, 0);
    this.stop(cx);
    this.readingLast = to;
    this.heard = null;
    cx.notify();

    cx.spawn(async (cx) => {
      const rawCapture = await captureTerminal(to, cx);
      if (this.readingLast !== to) return;

      if (!rawCapture.trim()) {
        const cached = this.lastReplies[to]?.text;
        this.readingLast = null;
        if (this.warnIfMuted(cx)) return;
        if (!cached) return this.flashHeard(cx, `Nothing to read in ${to}`, null, 6000);
        const useSummary = (shared("voice-agent.mode") ?? "summary") === "summary" && cached.length > SHORT;
        this.lastReply = { terminal: to, text: cached, summarized: useSummary };
        this.say(to, cached, cx, false, true);
        return;
      }

      const extracted = await parseLastReply(this.py, BIN, rawCapture, READ_LAST_TIMEOUT_MS, `${DATA}/state`);
      if (this.readingLast !== to) return;
      this.readingLast = null;
      if (this.warnIfMuted(cx)) return;

      if (!extracted.fullOrFallback) {
        return this.flashHeard(cx, "Couldn't find an assistant reply on screen", null, 6000);
      }

      const wantSummary = (shared("voice-agent.mode") ?? "summary") === "summary";
      const { useSummary, spoken } = pickSpokenReply(extracted, wantSummary, SHORT);
      this.lastReply = { terminal: to, text: extracted.fullOrFallback, summarized: useSummary };
      this.say(to, spoken, cx, useSummary, true);
    });
  }

  toggleMode(cx) {
    setShared("voice-agent.mode", (shared("voice-agent.mode") ?? "summary") === "summary" ? "full" : "summary");
    cx.notify();
  }

  // Global mute blocks every speech path; bypassRouting only overrides per-agent selection.
  say(terminal, text, cx, summary = false, bypassRouting = false) {
    if (!bypassRouting && !this.isEnabled(terminal)) return;
    const sentences = chunks(text.slice(0, MAX_CHARS));
    if (!sentences.length) return;
    if (terminal !== "selection") this.lastTerminal = terminal;
    if (shared("voice-agent.muted")) {
      if (!bypassRouting && terminal !== "selection") this.held[terminal] = sentences;
      cx.notify();
      return;
    }
    this.jobs.push({ terminal, sentences, summary, bypassRouting });
    this.next(cx);
  }

  // ---- the reader (say.py runs one job at a time and reports progress in state/now.json) ----

  ttsModel() {
    return String(shared("voice-agent.tts_model") ?? DEFAULT_TTS_MODEL);
  }

  next(cx) {
    while (!this.current && this.jobs.length) {
      const candidate = this.jobs[0];
      if (!candidate.bypassRouting && !this.isEnabled(candidate.terminal)) {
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
    } else if (this.current.index !== now.index) {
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
    const termList = terminals();
    const fAddr = this.focusedAgent(list, termList, focused());
    if (fAddr) return fAddr;
    if (this.lastTerminal && list.some((a) => a.address === this.lastTerminal)) return this.lastTerminal;
    const firstOn = list.find((a) => this.isEnabled(a.address, fAddr));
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
    const seq = ++this.micSeq;
    const session = `${Date.now()}-${seq}-${Math.random().toString(36).slice(2, 8)}`;
    this.mic = "starting";
    this.micSession = session;
    this.micTarget = to;
    this.heard = null;
    cx.notify();
    cx.spawn(async (asyncCx) => {
      const r = await exec(this.py, [`${BIN}/listen.py`, "start", "--session", session]).catch(() => null);
      if (this.micSeq !== seq) {
        await exec(this.py, [`${BIN}/listen.py`, "cancel", "--session", session]).catch(() => {});
        return;
      }
      if (r?.code !== 0) {
        let why = "";
        try { why = JSON.parse(r?.stdout ?? "").error ?? ""; } catch { /* no details */ }
        this.mic = "idle";
        this.micSession = null;
        this.heard = { text: why || "Couldn't start the microphone", to: null };
        asyncCx.notify();
        return;
      }
      this.mic = "recording";
      asyncCx.notify();
    });
  }

  flashHeard(cx, text, to = null, ms = 6000) {
    this.heard = { text, to };
    cx.notify();
    if (ms > 0) cx.timer.after(ms, (c) => { this.heard = null; c.notify(); });
  }

  async deliverSpokenPrompt(cx, to, text, logMeta = {}) {
    if (!to) {
      this.flashHeard(cx, "No agent to talk to", null, 6000);
      return;
    }
    const sent = await runHc(["send", "--json", to, text], {
      timeoutMs: 10000,
      sleep: makeSleepFn(cx),
    }).catch((e) => ({ code: -1, stdout: "", stderr: String(e) }));
    const failed = sent && sent.code !== 0;
    this.log({
      ...logMeta,
      to,
      text,
      send: sent && { code: sent.code, stdout: sent.stdout.slice(-500), stderr: sent.stderr.slice(-500) },
    });
    const msg = failed
      ? `Couldn't send "${text}": ${(sent.stderr || sent.stdout).trim().split("\n").pop()}`
      : text;
    this.flashHeard(cx, msg, failed ? null : to, 10000);
  }

  send(cx) {
    if (this.mic !== "recording") return;
    const seq = this.micSeq;
    this.mic = "transcribing";
    this.micSession = null;
    cx.notify();
    cx.spawn(async (cx) => {
      const r = await exec(this.py, [`${BIN}/listen.py`, "stop"]).catch((e) => ({ code: -1, stdout: "", stderr: String(e) }));
      let text = "";
      try { text = JSON.parse(r?.stdout ?? "").text ?? ""; } catch { /* nothing heard */ }
      const listenMeta = { listen: { code: r?.code, stderr: r?.stderr?.slice(-500) } };
      if (this.micSeq === seq) this.mic = "idle";
      if (!text) {
        this.log({ to: this.micTarget, text, ...listenMeta, send: null });
        this.flashHeard(cx, r?.code === 0 ? "Didn't catch that" : "Couldn't transcribe the recording", null, 10000);
        return;
      }
      await this.deliverSpokenPrompt(cx, this.micTarget, text, listenMeta);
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
    const session = this.micSession;
    this.micSeq += 1;
    this.micSession = null;
    this.mic = "idle";
    const cancelArgs = session ? [`${BIN}/listen.py`, "cancel", "--session", session] : [`${BIN}/listen.py`, "cancel"];
    cx.spawn(async () => { await exec(this.py, cancelArgs).catch(() => {}); });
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
        if (shared("voice-agent.muted")) continue;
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
    const termList = terminals();
    const fAddr = this.focusedAgent(list, termList, focused());
    const enabled = list.filter((a) => this.isEnabled(a.address, fAddr));
    const who = (terminal) => terminal === "selection"
      ? "Selection"
      : (list.find((a) => a.address === terminal)?.space_name
        ?? termList.find((x) => x.address === terminal)?.name
        ?? terminal);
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

    const cur = this.current;
    const summaries = (shared("voice-agent.mode") ?? "summary") === "summary";
    const status = renderBannerStatus(this, { t, muted, sc, list, fAddr, enabled, who, waiting });
    const wk = this.wake.chip(t);

    const micStarting = this.mic === "starting";
    const recording = this.mic === "recording";
    const micActive = micStarting || recording;
    const floating = Boolean(props()?.overlay);
    const readLastTarget = this.readTarget();
    const controls = h_flex().gap(8).items_center()
      .child(chip("mute", !muted, muted ? "speaker-off" : "speaker", muted ? "Muted" : "Speech",
        muted ? "Turn speech back on" : "Mute all speech", (cx) => this.toggleMute(cx)))
      .child(chip("talk", micActive, "mic", recording ? "Send" : (micStarting ? "Starting\u2026" : "Talk"),
        recording ? "Stop listening and send what you said" : (micStarting ? "Starting microphone\u2026" : `Say a prompt to ${who(this.target() ?? "") || "an agent"}`),
        (cx) => this.talk(cx), t.blocked))
      .when(!micActive, (el) => el.child(chip("wake", wk.on, wk.icon, wk.label, wk.tip,
        (cx) => this.wake.toggle(cx), wk.color)))
      .when(micActive, (el) => el.child(chip("cancel", false, "stop", "Cancel", "Throw this recording away", (cx) => this.cancelTalk(cx))))
      .when(!micActive, (el) => el.child(chip(
        "read-last",
        Boolean(this.readingLast),
        "play",
        this.readingLast ? "Reading\u2026" : "Read last",
        readLastTarget ? `Read the last response from ${who(readLastTarget)} (${readLastTarget})` : "Read the last response from the current agent",
        (cx) => this.readLast(cx),
      )))
      .when(Boolean(cur) && !micActive, (el) => el.child(chip("stop", false, "stop", "Stop", "Stop reading now", (cx) => this.stop(cx))))
      .when(Boolean(this.lastReply?.summarized) && !micActive, (el) => el.child(chip("full", false, "play", "Read all",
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
      .child(chip("voices", false, "voice", "Voices", "Pick Google Gemini TTS model, voices, speed, and wake word",
        () => openOverlay({ mod: "voice-agent-voices", kind: "dialog", width: 640, height: 0.78 })))
      .when(floating, (el) => el.child(div().id("close").flex_shrink_0().px(4).text_color(t.dim).cursor_pointer()
        .tooltip("Close (reopen: herdr-app do mod.open --name voice-agent)")
        .hover((s) => s.text_color(t.foreground))
        .on_mouse_down("left", (_e, cx) => cx.stop_propagation())
        .on_click(() => closeOverlay(props().overlay))
        .child("\u2715")));

    const active = Boolean(cur || micActive || this.wake.state === "capturing");
    return v_flex().id("root").size_full().px(12).py(7).gap(6).justify_center().text_size(12)
      .bg(active ? t.selected : t.chrome)
      .when(!floating, (el) => el.border_t(1).border_color(t.border))
      .child(controls)
      .child(h_flex().h(20).px(2).items_center().text_size(13).child(status));
  }
}
