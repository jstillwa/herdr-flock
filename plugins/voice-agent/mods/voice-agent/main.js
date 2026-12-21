import { View } from "gpui-kit";
import * as fs from "fs/promises";
import { agents, checking, focused, panes, terminals, window, theme, exec, home, readTextFile, watchFolder, shared, setShared, nextCommand, openOverlay } from "herdr";
import { findPython, detach, ensureDirs, touchFile, removeFile, chunks, looksSecret, makeSleepFn, runHc, captureTerminal, parseLastReply, pickSpokenReply } from "./platform.js";
import { createTurnWatcher, resolveFocusedAgent } from "./watcher.js";
import { WakeController, createRosterWriter, dispatchRoutedSpeech, startTalkCapture, stopTalkCapture, cancelTalkCapture, appendTalkLog } from "./wake.js";
import { renderBanner } from "./banner.js";
import { syncCallsigns, buildRosterPayload, formatSpokenSentences, mapsEqual } from "./callsigns.js";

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
    this.stopGate = Promise.resolve(); // serializes say.py --stop before next detach(--job)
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
    this.targetOpen = false;
    this.targetFlashUntil = 0;
    this.rosterWriter = createRosterWriter(DATA);

    if (checking()) return;
    this.seedAgentStatuses();
    this.syncCallsigns(agents());

    cx.spawn(async (cx) => {
      this.py = await findPython();
      await ensureDirs(this.py, [`${DATA}/spool`, `${DATA}/state`, `${DATA}/voices`], [`${DATA}/spool`, `${DATA}/state`]);
      const chk = await exec(this.py, [`${BIN}/say.py`, "--check"]).catch(() => null);
      let info = null;
      try { info = JSON.parse(chk?.stdout ?? ""); } catch {}
      this.hasBifrost = Boolean(info?.bifrost_key);
      this.ready = Boolean(info?.ok);
      cx.notify();

      await this.syncRoster(agents());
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
      this.syncCallsignsAndRoster(cx);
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
    const activeId = this.current?.id ?? null;
    this.current = null;
    await this.stopGate;
    if (activeId) await exec(this.py, [`${BIN}/say.py`, "--stop", activeId]).catch(() => {});
    await exec(this.py, [`${BIN}/say.py`, "--stop"]).catch(() => {});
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

  // ---- routing, callsigns & roster ----

  liveCallsigns(list = agents()) {
    return syncCallsigns(list, shared("voice-agent.tags"), shared("voice-agent.auto_tags"));
  }

  tagFor(terminal, list = agents()) {
    if (!terminal || terminal === "selection" || terminal === "system") return "";
    return this.liveCallsigns(list).resolved[terminal] ?? "";
  }

  whoLabel(terminal, list = agents(), termList = terminals()) {
    if (!terminal) return "";
    if (terminal === "selection") return "Selection";
    if (terminal === "system") return "Voice";
    return list.find((a) => a.address === terminal)?.space_name
      ?? termList.find((x) => x.address === terminal)?.name
      ?? terminal;
  }

  syncCallsigns(list = agents()) {
    const { resolved, nextAuto, changed } = this.liveCallsigns(list);
    if (changed) setShared("voice-agent.auto_tags", nextAuto);
    if (!mapsEqual(shared("voice-agent.resolved_tags"), resolved)) {
      setShared("voice-agent.resolved_tags", resolved);
    }
    const pinned = shared("voice-agent.command_target");
    if (pinned && !list.some((a) => a.address === pinned)) {
      setShared("voice-agent.command_target", null);
    }
    return resolved;
  }

  async syncRoster(list = agents(), resolved = null) {
    const tags = resolved ?? this.syncCallsigns(list);
    return this.rosterWriter.write(list, tags, this.target(list));
  }

  syncCallsignsAndRoster(cx) {
    const list = agents();
    const resolved = this.syncCallsigns(list);
    const { signature } = buildRosterPayload(list, resolved, this.target(list));
    if (signature !== this.rosterWriter.signature) {
      cx.spawn(async () => { await this.syncRoster(list, resolved); });
    }
  }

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
  say(terminal, text, cx, summary = false, bypassRouting = false, opts = {}) {
    const isNotice = Boolean(opts?.isSystemNotice);
    if (!isNotice && !bypassRouting && !this.isEnabled(terminal)) return;
    const shouldPrefix = terminal !== "selection" && !isNotice && shared("voice-agent.announce_code") !== false;
    const code = shouldPrefix ? this.tagFor(terminal) : "";
    const sentences = formatSpokenSentences(text, code, chunks, MAX_CHARS);
    if (!sentences.length) return;
    if (terminal !== "selection" && !isNotice) this.lastTerminal = terminal;
    if (shared("voice-agent.muted")) {
      if (!isNotice && !bypassRouting && terminal !== "selection") this.held[terminal] = sentences;
      cx.notify();
      return;
    }
    this.jobs.push({ terminal, sentences, summary, bypassRouting: bypassRouting || isNotice, isSystemNotice: isNotice });
    this.next(cx);
  }

  speakNotice(cx, text) {
    if (!text || shared("voice-agent.muted")) return;
    this.say("system", text, cx, false, true, { isSystemNotice: true });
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
    this.current = { ...job, id, index: 0, launched: false, observed: false, preLaunchJob: null, preemptedBy: null };
    cx.notify();
    const gate = this.stopGate;
    cx.spawn(async () => {
      await gate;
      if (this.current?.id !== id) return;
      await this.loadPacks();
      if (this.current?.id !== id) return;
      let prev = null;
      try { prev = JSON.parse(await readTextFile(`${DATA}/state/now.json`))?.job ?? null; } catch {}
      if (this.current?.id !== id) return;
      this.current.preLaunchJob = prev;
      const spec = {
        job: id,
        terminal: job.terminal,
        sentences: job.sentences,
        voice: job.isSystemNotice ? this.voiceFor("default") : this.voiceFor(job.terminal),
        model: this.ttsModel(),
        speed: Number(shared("voice-agent.speed") ?? 1),
      };
      await detach(this.py, [this.py, `${BIN}/say.py`, "--job", JSON.stringify(spec)]).catch(() => {});
      if (this.current?.id === id) this.current.launched = true;
    });
  }

  async progress(cx) {
    let now;
    try { now = JSON.parse(await readTextFile(`${DATA}/state/now.json`)); } catch { return; }
    const cur = this.current;
    if (!cur || !now?.job) return;
    if (now.job === cur.id) {
      cur.observed = true;
      if (now.done) {
        this.current = null;
        this.next(cx);
      } else if (cur.index !== now.index) {
        cur.index = now.index;
        cx.notify();
      }
      return;
    }
    const preempted = cur.observed
      || cur.preemptedBy === now.job
      || (cur.launched && now.job !== cur.preLaunchJob && (String(now.job).startsWith("preview-") || now.done === false));
    if (!preempted) return;
    if (now.done) {
      this.current = null;
      this.next(cx);
    } else {
      cur.preemptedBy = now.job;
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
    const stoppingCurrent = Boolean(this.current && mine(this.current.terminal));
    const cancelId = stoppingCurrent ? this.current.id : null;
    if (stoppingCurrent) this.current = null;
    if (cancelId || !terminal) {
      const stopRun = this.stopGate.then(async () => {
        if (cancelId) await exec(this.py, [`${BIN}/say.py`, "--stop", cancelId]).catch(() => {});
        if (!terminal) await exec(this.py, [`${BIN}/say.py`, "--stop"]).catch(() => {});
      });
      this.stopGate = stopRun;
      cx.spawn(async (asyncCx) => {
        await stopRun;
        this.next(asyncCx);
      });
    }
    cx.notify();
  }

  // Global mute pauses active/queued sentences from enabled agents to resume when unmuted.
  hold(cx, terminal) {
    const kept = {};
    const keep = (t, sentences) => { if (t !== "selection" && t !== "system" && (!terminal || t === terminal)) (kept[t] ??= []).push(...sentences); };
    if (this.current && !this.current.isSystemNotice) keep(this.current.terminal, this.current.sentences.slice(Math.max(0, this.current.index)));
    for (const j of this.jobs) if (!j.isSystemNotice) keep(j.terminal, j.sentences);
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
    const pick = terminal === "default" ? chosen.default : (chosen[terminal] ?? chosen.default);
    if (pick && (!pick.startsWith("piper:") || this.packs.includes(pick.slice(6)))) return pick;
    if (this.hasBifrost) return "gemini:Kore";
    if (this.packs.length) return `piper:${this.packs[0]}`;
    const n = terminal === "default" ? 0 : (parseInt(terminal.replace(/\D/g, ""), 10) || 0);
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

  // Pinned voice target, else focused agent, else last speaker, else first enabled, else first.
  target(list = agents()) {
    const pinned = shared("voice-agent.command_target");
    if (pinned) {
      if (list.some((a) => a.address === pinned)) return pinned;
      setShared("voice-agent.command_target", null);
    }
    const termList = terminals();
    const fAddr = this.focusedAgent(list, termList, focused());
    if (fAddr) return fAddr;
    if (this.lastTerminal && list.some((a) => a.address === this.lastTerminal)) return this.lastTerminal;
    const firstOn = list.find((a) => this.isEnabled(a.address, fAddr));
    return firstOn?.address ?? list[0]?.address ?? null;
  }

  setCommandTarget(cx, addr) {
    setShared("voice-agent.command_target", addr || null);
    this.targetOpen = false;
    if (addr) {
      this.pulseTargetHighlight(cx);
    } else {
      this.targetFlashUntil = 0;
    }
    cx.spawn(async () => { await this.syncRoster(); });
    cx.notify();
  }

  selectVoiceTarget(cx, addr) {
    setShared("voice-agent.command_target", addr);
    this.targetOpen = false;
    this.pulseTargetHighlight(cx);
    cx.spawn(async () => { await this.syncRoster(); });
    cx.notify();
  }

  pulseTargetHighlight(cx, ms = 2500) {
    const until = Date.now() + ms;
    this.targetFlashUntil = until;
    cx.timer.after(ms, (c) => {
      if (this.targetFlashUntil === until) c.notify();
    });
  }

  talk(cx) {
    return startTalkCapture(this, cx, BIN);
  }

  flashHeard(cx, text, to = null, ms = 6000, kind = "info") {
    const entry = { text, to, kind };
    this.heard = entry;
    cx.notify();
    if (ms > 0) cx.timer.after(ms, (c) => {
      if (this.heard === entry) {
        this.heard = null;
        c.notify();
      }
    });
  }

  async deliverSpokenPrompt(cx, to, text, logMeta = {}) {
    if (!to) {
      this.flashHeard(cx, "No agent to talk to", null, 6000, "error");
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
    this.flashHeard(cx, msg, failed ? null : to, 10000, failed ? "error" : "info");
  }

  async handleRoutedSpeech(cx, routed, fallbackTarget = null, logMeta = {}) {
    return dispatchRoutedSpeech(this, cx, routed, fallbackTarget, logMeta);
  }

  send(cx) {
    return stopTalkCapture(this, cx, BIN);
  }

  log(entry) {
    appendTalkLog(DATA, entry);
  }

  cancelTalk(cx) {
    return cancelTalkCapture(this, cx, BIN);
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
    const who = (terminal) => this.whoLabel(terminal, list, termList);
    const waiting = Object.keys(this.held).filter((k) => this.held[k].length);
    const { resolved: resolvedTags } = this.liveCallsigns(list);
    const rawPinned = shared("voice-agent.command_target");
    const pinnedTarget = rawPinned && list.some((a) => a.address === rawPinned) ? rawPinned : null;
    const targetAddr = pinnedTarget
      ?? fAddr
      ?? (this.lastTerminal && list.some((a) => a.address === this.lastTerminal) ? this.lastTerminal : null)
      ?? enabled[0]?.address
      ?? list[0]?.address
      ?? null;
    const summaries = (shared("voice-agent.mode") ?? "summary") === "summary";
    return renderBanner(this, { t, muted, select, sc, list, fAddr, enabled, who, waiting, resolvedTags, targetAddr, pinnedTarget, summaries });
  }
}
