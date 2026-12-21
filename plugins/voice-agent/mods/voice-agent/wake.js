// On-device wake-word controller and UI helpers for voice-agent.

import { agents, exec, readTextFile, writeTextFile, run, shared, setShared } from "herdr";
import { buildRosterPayload, formatSpokenCallsign } from "./callsigns.js";

const DEFAULT_WAKE_PHRASE = "hey herdr";
const DEFAULT_WAKE_THRESHOLD = 0.15;
const CONFIDENCE_THRESHOLD = 0.72;

function wakeConfig() {
  const rawPhrase = String(shared("voice-agent.wake_phrase") ?? "").trim();
  const phrase = rawPhrase || DEFAULT_WAKE_PHRASE;
  const rawThresh = Number(shared("voice-agent.wake_threshold"));
  const threshold = Number.isFinite(rawThresh) && rawThresh > 0.04 && rawThresh < 0.96
    ? rawThresh
    : DEFAULT_WAKE_THRESHOLD;
  const bargeIn = Boolean(shared("voice-agent.wake_barge_in"));
  return {
    phrase,
    threshold,
    bargeIn,
    sig: `${phrase}|${threshold.toFixed(2)}|${bargeIn ? 1 : 0}`,
  };
}

function parseJson(raw) {
  try { return JSON.parse(raw ?? ""); } catch { return null; }
}

async function checkWake(py, binDir) {
  const r = await exec(py, [`${binDir}/wake.py`, "--check"]).catch(() => null);
  return parseJson(r?.stdout);
}

async function setupWake(py, binDir) {
  const r = await exec(py, [`${binDir}/wake.py`, "--setup"], { timeout: 240000 }).catch((e) => ({
    code: -1,
    stdout: "",
    stderr: String(e),
  }));
  const parsed = parseJson(r?.stdout);
  if (parsed) return parsed;
  return { ok: false, error: (r?.stderr || "").trim().slice(-200) || "Wake word setup failed" };
}

async function startWake(py, binDir, cfg) {
  const args = [
    `${binDir}/wake.py`,
    "--start",
    "--phrase",
    cfg.phrase,
    "--threshold",
    String(cfg.threshold),
  ];
  if (cfg.bargeIn) args.push("--barge-in");
  const r = await exec(py, args).catch((e) => ({ code: -1, stdout: "", stderr: String(e) }));
  const parsed = parseJson(r?.stdout);
  if (parsed) return parsed;
  return { ok: false, error: (r?.stderr || "").trim().slice(-200) || "Couldn't start wake listener" };
}

async function stopWake(py, binDir) {
  await exec(py, [`${binDir}/wake.py`, "--stop"]).catch(() => {});
}

async function readWakeState(dataDir) {
  const raw = await readTextFile(`${dataDir}/state/wake.json`).catch(() => null);
  return parseJson(raw);
}

function wakeChipSpec({ enabled, settingUp, state, phrase, ready, targetLabel, t }) {
  const arrowTarget = targetLabel ? ` \u2192 ${targetLabel}` : "";
  if (settingUp) {
    return {
      on: true,
      icon: "mic",
      label: "Setting up\u2026",
      tip: "Installing on-device sherpa-onnx wake word engine into ~/.local/share/herdr-voice-agent",
      color: null,
    };
  }
  if (!enabled) {
    return {
      on: false,
      icon: "mic",
      label: "Wake",
      tip: ready
        ? `Turn on hands-free wake word ("${phrase}"${arrowTarget}). Listens on-device; audio stays local until triggered`
        : `Set up and turn on hands-free wake word ("${phrase}"${arrowTarget}). Downloads ~15 MB on-device model once`,
      color: null,
    };
  }
  if (state === "capturing") {
    return {
      on: true,
      icon: "mic",
      label: "Heard\u2026",
      tip: `Wake word "${phrase}" triggered${arrowTarget}. Speak your prompt (auto-sends after silence). Click to turn Wake off`,
      color: t.blocked,
    };
  }
  if (state === "transcribing") {
    return {
      on: true,
      icon: "mic",
      label: "Sending\u2026",
      tip: "Transcribing and sending your spoken prompt. Click to turn Wake off",
      color: null,
    };
  }
  if (state === "paused") {
    return {
      on: true,
      icon: "mic",
      label: "Wake: Paused",
      tip: `Wake word ("${phrase}") paused while speaking to prevent echo. Click to turn Wake off`,
      color: null,
    };
  }
  return {
    on: true,
    icon: "mic",
    label: "Wake: On",
    tip: `Listening on-device for "${phrase}"${arrowTarget}. Click to turn Wake off (configure phrase in Voices)`,
    color: null,
  };
}

export class WakeController {
  constructor(view, { dataDir, binDir }) {
    this.view = view;
    this.dataDir = dataDir;
    this.binDir = binDir;
    this.ready = false;
    this.settingUp = false;
    this.restarting = false;
    this.syncing = false;
    this.state = "stopped";
    this.sig = "";
    this.lastEventId = null;
    this.lockedTarget = null;
  }

  async bootstrap(cx) {
    const info = await checkWake(this.view.py, this.binDir);
    this.ready = Boolean(info?.ok);
    const prev = await readWakeState(this.dataDir);
    if (prev?.event_id) this.lastEventId = prev.event_id;
    if (shared("voice-agent.wake") && this.ready) {
      const cfg = wakeConfig();
      const started = await startWake(this.view.py, this.binDir, cfg);
      if (started?.ok) {
        this.sig = cfg.sig;
        this.state = "listening";
      } else {
        setShared("voice-agent.wake", false);
        this.state = "stopped";
      }
    } else {
      this.state = "stopped";
    }
    cx.notify();
  }

  toggle(cx) {
    if (this.settingUp) return;
    if (shared("voice-agent.wake")) {
      setShared("voice-agent.wake", false);
      this.state = "stopped";
      this.sig = "";
      this.lockedTarget = null;
      cx.notify();
      cx.spawn(async () => { await stopWake(this.view.py, this.binDir); });
      return;
    }
    setShared("voice-agent.wake", true);
    cx.notify();
    cx.spawn(async (asyncCx) => { await this.enableAndStart(asyncCx); });
  }

  async enableAndStart(asyncCx) {
    if (!this.ready) {
      this.settingUp = true;
      asyncCx.notify();
      const res = await setupWake(this.view.py, this.binDir);
      this.settingUp = false;
      this.ready = Boolean(res?.ok);
      if (!this.ready) {
        setShared("voice-agent.wake", false);
        this.view.flashHeard(asyncCx, res?.error || "Wake word setup failed", null, 8000);
        return;
      }
    }
    if (!shared("voice-agent.wake")) return;
    const cfg = wakeConfig();
    const started = await startWake(this.view.py, this.binDir, cfg);
    if (!started?.ok) {
      setShared("voice-agent.wake", false);
      this.state = "stopped";
      this.view.flashHeard(asyncCx, started?.error || "Couldn't start wake listener", null, 8000);
      return;
    }
    this.sig = cfg.sig;
    this.state = "listening";
    asyncCx.notify();
  }

  async sync(cx, opts = {}) {
    if (this.settingUp || this.syncing) return;
    this.syncing = true;
    try {
      const enabled = Boolean(shared("voice-agent.wake"));
      if (enabled && this.ready && !this.restarting) {
        const cfg = wakeConfig();
        if (cfg.sig !== this.sig) {
          this.restarting = true;
          try {
            const started = await startWake(this.view.py, this.binDir, cfg);
            if (started?.ok) {
              this.sig = cfg.sig;
              this.state = "listening";
            }
          } finally {
            this.restarting = false;
          }
        }
      }
      if (opts.configOnly) return;
      const ev = await readWakeState(this.dataDir);
      if (!ev) return;
      const nextState = enabled ? String(ev.state || "stopped") : "stopped";
      const stateChanged = nextState !== this.state;
      this.state = nextState;

      if (ev.event_id && ev.event_id !== this.lastEventId) {
        this.lastEventId = ev.event_id;
        if (!enabled) {
          if (stateChanged) cx.notify();
          return;
        }
        await this.handleEvent(ev, cx);
        return;
      }
      if (stateChanged) cx.notify();
    } finally {
      this.syncing = false;
    }
  }

  async handleEvent(ev, cx) {
    if (ev.kind === "wake") {
      this.lockedTarget = this.view.target();
      if (wakeConfig().bargeIn) this.view.stop(cx);
      cx.notify();
      return;
    }
    if (ev.kind === "transcript" || ev.kind === "unmatched") {
      const locked = this.lockedTarget;
      this.lockedTarget = null;
      await this.view.handleRoutedSpeech(cx, ev, locked, {
        via: "wake",
        keyword: ev.keyword || "",
      });
      return;
    }
    if (ev.kind === "empty") {
      this.lockedTarget = null;
      this.view.flashHeard(cx, "Heard wake word, didn't catch a command", null, 4000);
      return;
    }
    if (ev.kind === "error") {
      this.lockedTarget = null;
      this.view.flashHeard(cx, ev.error || "Couldn't transcribe wake command", null, 6000, "error");
    }
  }

  async shutdown() {
    this.lockedTarget = null;
    if (shared("voice-agent.wake") || this.state !== "stopped") {
      this.state = "stopped";
      await stopWake(this.view.py, this.binDir);
    }
  }

  chip(t, targetLabel = "") {
    const cfg = wakeConfig();
    return wakeChipSpec({
      enabled: Boolean(shared("voice-agent.wake")),
      settingUp: this.settingUp,
      state: this.state,
      phrase: cfg.phrase,
      ready: this.ready,
      targetLabel,
      t,
    });
  }

  activeStatus(who, resolvedTags = {}) {
    const cfg = wakeConfig();
    if (this.settingUp) {
      return { kind: "spinner", name: "Wake", text: "Installing on-device wake word engine (~15 MB)\u2026" };
    }
    if (!shared("voice-agent.wake")) return null;
    if (this.state === "capturing") {
      const addr = this.lockedTarget || this.view.target() || "";
      const code = addr ? (resolvedTags?.[addr] || "") : "";
      const label = addr ? (code ? `[${code}] ${who(addr)}` : who(addr)) : "agent";
      return { kind: "dot", name: `To ${label}`, text: `Heard "${cfg.phrase}" \u2014 listening\u2026` };
    }
    if (this.state === "transcribing") {
      return { kind: "spinner", name: null, text: "Turning your words into text\u2026" };
    }
    return null;
  }

  idleTag(targetCode = "") {
    if (!shared("voice-agent.wake")) return "";
    const arrow = targetCode ? ` \u2192 ${targetCode}` : "";
    return ` \u00b7 Wake: "${wakeConfig().phrase}"${arrow}`;
  }
}

export function createRosterWriter(dataDir) {
  let cachedSig = null;
  let inFlight = false;
  let pending = null;
  const path = `${dataDir}/state/roster.json`;

  return {
    get signature() {
      return cachedSig;
    },
    async write(list, tags, defaultTarget) {
      const { payload, signature } = buildRosterPayload(list, tags, defaultTarget);
      if (signature === cachedSig) return false;
      const text = JSON.stringify(payload, null, 2);
      if (inFlight) {
        pending = { signature, text };
        return false;
      }
      inFlight = true;
      let current = { signature, text };
      let wrote = false;
      try {
        while (current) {
          const next = current;
          current = null;
          try {
            const prev = await readTextFile(path).catch(() => null);
            try {
              await writeTextFile(path, next.text, prev);
            } catch {
              const prev2 = await readTextFile(path).catch(() => null);
              await writeTextFile(path, next.text, prev2);
            }
            cachedSig = next.signature;
            wrote = true;
          } catch {
            // Keep cachedSig unchanged so the next sync retries.
          }
          if (pending) {
            current = pending;
            pending = null;
          }
        }
      } finally {
        inFlight = false;
      }
      return wrote;
    },
  };
}

export async function dispatchRoutedSpeech(view, cx, routed, fallbackTarget = null, logMeta = {}) {
  const payload = routed && typeof routed === "object" ? routed : {};
  const routeStatus = payload.route_status || "default";
  const action = payload.action || "send";
  const text = String(payload.text ?? "").trim();
  const rawText = payload.raw_text ?? payload.text ?? "";
  const targetAddr = payload.target_address ?? null;
  const targetHeard = String(payload.target_heard ?? "").trim();
  const confidence = typeof payload.confidence === "number" ? payload.confidence : null;
  const list = agents();
  const baseLog = { ...logMeta, route_status: routeStatus, action, confidence, text, raw_text: rawText };

  const refuseUnmatched = (heardLabel, extra = {}) => {
    view.log({ ...baseLog, ...extra, route_status: "unmatched", target_heard: heardLabel, send: null });
    const msg = heardLabel
      ? `Couldn't find window "${heardLabel}" \u2014 command not sent`
      : "Couldn't find the window you wanted \u2014 command not sent";
    view.flashHeard(cx, msg, null, 7000, "error");
    const spokenLabel = heardLabel ? formatSpokenCallsign(heardLabel).replace(/\.$/, "") : "";
    view.speakNotice(cx, spokenLabel
      ? `I couldn't find a window called ${spokenLabel}.`
      : "I couldn't find the window you wanted.");
  };

  if (routeStatus === "unmatched") {
    refuseUnmatched(targetHeard);
    return;
  }
  if (routeStatus === "matched") {
    if (confidence !== null && confidence < CONFIDENCE_THRESHOLD) {
      refuseUnmatched(targetHeard || String(payload.target_code ?? "").trim(), { low_confidence: true });
      return;
    }
    if (!targetAddr || !list.some((a) => a.address === targetAddr)) {
      refuseUnmatched(targetHeard || String(payload.target_code ?? "").trim(), { target_exited: Boolean(targetAddr) });
      return;
    }
    view.selectVoiceTarget(cx, targetAddr);
    const code = view.tagFor(targetAddr, list) || String(payload.target_code ?? "").trim();
    const name = view.whoLabel(targetAddr, list);
    const display = code ? `[${code}] ${name}` : name;
    if (action === "focus") run("agent.focus", { terminal: targetAddr });
    if (action === "select" || (action === "focus" && !text)) {
      const verb = action === "focus" ? "Focused" : "Selected";
      const speakVerb = action === "focus" ? "Focused" : "Target";
      const spokenTarget = code ? formatSpokenCallsign(code) : `${name}.`;
      view.log({ ...baseLog, to: targetAddr, target_code: code || null, send: null });
      view.flashHeard(cx, `${verb} ${display}`, targetAddr, 5000, "info");
      view.speakNotice(cx, `${speakVerb} ${spokenTarget}`);
      return;
    }
    if (!text) {
      view.flashHeard(cx, `Selected ${display}`, targetAddr, 4000, "info");
      return;
    }
    await view.deliverSpokenPrompt(cx, targetAddr, text, { ...baseLog, target_code: code || null });
    return;
  }
  if (!text) {
    view.flashHeard(cx, "Heard wake word, didn't catch a command", null, 4000);
    return;
  }
  await view.deliverSpokenPrompt(cx, fallbackTarget || view.target(list), text, baseLog);
}

export function startTalkCapture(view, cx, binDir) {
  if (view.mic === "recording") return view.send(cx);
  if (view.mic !== "idle") return;
  const list = agents();
  const resolved = view.syncCallsigns(list);
  cx.spawn(async () => { await view.syncRoster(list, resolved); });
  const to = view.target(list);
  if (!to) {
    view.heard = { text: "No agent to talk to", to: null, kind: "error" };
    return cx.notify();
  }
  view.stop(cx); // don't listen to ourselves
  const seq = ++view.micSeq;
  const session = `${Date.now()}-${seq}-${Math.random().toString(36).slice(2, 8)}`;
  view.mic = "starting";
  view.micSession = session;
  view.micTarget = to;
  view.heard = null;
  cx.notify();
  cx.spawn(async (asyncCx) => {
    const r = await exec(view.py, [`${binDir}/listen.py`, "start", "--session", session]).catch(() => null);
    if (view.micSeq !== seq) {
      await exec(view.py, [`${binDir}/listen.py`, "cancel", "--session", session]).catch(() => {});
      return;
    }
    if (r?.code !== 0) {
      let why = "";
      try { why = JSON.parse(r?.stdout ?? "").error ?? ""; } catch { /* no details */ }
      view.mic = "idle";
      view.micSession = null;
      view.heard = { text: why || "Couldn't start the microphone", to: null, kind: "error" };
      asyncCx.notify();
      return;
    }
    view.mic = "recording";
    asyncCx.notify();
  });
}

export function stopTalkCapture(view, cx, binDir) {
  if (view.mic !== "recording") return;
  const seq = view.micSeq;
  const fallback = view.micTarget;
  view.mic = "transcribing";
  view.micSession = null;
  cx.notify();
  cx.spawn(async (asyncCx) => {
    const r = await exec(view.py, [`${binDir}/listen.py`, "stop", "--phrase", wakeConfig().phrase]).catch((e) => ({ code: -1, stdout: "", stderr: String(e) }));
    let parsed = null;
    try { parsed = JSON.parse(r?.stdout ?? ""); } catch { /* nothing heard */ }
    const text = String(parsed?.text ?? "").trim();
    const routeStatus = parsed?.route_status || "default";
    const action = parsed?.action || "send";
    const listenMeta = { listen: { code: r?.code, stderr: r?.stderr?.slice(-500) } };
    if (view.micSeq === seq) view.mic = "idle";
    const isControl = routeStatus === "unmatched" || (routeStatus === "matched" && (action === "select" || action === "focus"));
    if (!parsed || (!text && !isControl)) {
      view.log({ to: fallback, text, ...listenMeta, send: null });
      view.flashHeard(asyncCx, r?.code === 0 ? "Didn't catch that" : "Couldn't transcribe the recording", null, 10000);
      return;
    }
    await view.handleRoutedSpeech(asyncCx, parsed, fallback, listenMeta);
  });
}

export function appendTalkLog(dataDir, entry) {
  const line = JSON.stringify({ at: new Date().toISOString(), ...entry });
  const script = 'umask 077; printf "%s\\n" "$1" >> "$2" && tail -n 100 "$2" > "$2.tmp" && mv "$2.tmp" "$2"';
  exec("sh", ["-c", script, "sh", line, `${dataDir}/state/talk.log`]).catch(() => {});
}

export function cancelTalkCapture(view, cx, binDir) {
  const session = view.micSession;
  view.micSeq += 1;
  view.micSession = null;
  view.mic = "idle";
  const cancelArgs = session ? [`${binDir}/listen.py`, "cancel", "--session", session] : [`${binDir}/listen.py`, "cancel"];
  cx.spawn(async () => { await exec(view.py, cancelArgs).catch(() => {}); });
}
