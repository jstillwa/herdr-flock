// On-device wake-word controller and UI helpers for voice-agent.

import { exec, readTextFile, shared, setShared } from "herdr";

const DEFAULT_WAKE_PHRASE = "hey herdr";
const DEFAULT_WAKE_THRESHOLD = 0.25;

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

function wakeChipSpec({ enabled, settingUp, state, phrase, ready, t }) {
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
        ? `Turn on hands-free wake word ("${phrase}"). Listens on-device; audio stays local until triggered`
        : `Set up and turn on hands-free wake word ("${phrase}"). Downloads ~15 MB on-device model once`,
      color: null,
    };
  }
  if (state === "capturing") {
    return {
      on: true,
      icon: "mic",
      label: "Heard\u2026",
      tip: `Wake word "${phrase}" triggered. Speak your prompt (auto-sends after silence). Click to turn Wake off`,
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
    tip: `Listening on-device for "${phrase}". Click to turn Wake off (configure phrase in Voices)`,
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
      if (wakeConfig().bargeIn) this.view.stop(cx);
      cx.notify();
      return;
    }
    if (ev.kind === "transcript" && ev.text) {
      await this.view.deliverSpokenPrompt(cx, this.view.target(), String(ev.text).trim(), {
        via: "wake",
        keyword: ev.keyword || "",
      });
      return;
    }
    if (ev.kind === "empty") {
      this.view.flashHeard(cx, "Heard wake word, didn't catch a command", null, 4000);
      return;
    }
    if (ev.kind === "error") {
      this.view.flashHeard(cx, ev.error || "Couldn't transcribe wake command", null, 6000);
    }
  }

  async shutdown() {
    if (shared("voice-agent.wake") || this.state !== "stopped") {
      this.state = "stopped";
      await stopWake(this.view.py, this.binDir);
    }
  }

  chip(t) {
    const cfg = wakeConfig();
    return wakeChipSpec({
      enabled: Boolean(shared("voice-agent.wake")),
      settingUp: this.settingUp,
      state: this.state,
      phrase: cfg.phrase,
      ready: this.ready,
      t,
    });
  }

  activeStatus(who) {
    const cfg = wakeConfig();
    if (this.settingUp) {
      return { kind: "spinner", name: "Wake", text: "Installing on-device wake word engine (~15 MB)\u2026" };
    }
    if (!shared("voice-agent.wake")) return null;
    if (this.state === "capturing") {
      return { kind: "dot", name: `To ${who(this.view.target() ?? "") || "agent"}`, text: `Heard "${cfg.phrase}" \u2014 listening\u2026` };
    }
    if (this.state === "transcribing") {
      return { kind: "spinner", name: null, text: "Turning your words into text\u2026" };
    }
    return null;
  }

  idleTag() {
    if (!shared("voice-agent.wake")) return "";
    return ` \u00b7 Wake: "${wakeConfig().phrase}"`;
  }
}
