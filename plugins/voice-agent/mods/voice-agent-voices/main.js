import { View, div, svg } from "gpui-kit";
import { h_flex, v_flex, Popup, InputState, Input } from "gpui-base";
import * as fs from "fs/promises";
import { agents, checking, spaces, window, theme, exec, home, watchFolder, shared, setShared, props, closeOverlay } from "herdr";

// Opened from the Voice Agent banner's Voices button. Writes choices to shared state:
//   voice-agent.voices    { default?, <terminal>? } -> "gemini:<voice>" | "system:<voice>" | "piper:<pack>"
//   voice-agent.tts_model Google Gemini TTS model id on Bifrost
//   voice-agent.speed     playback speed multiplier
const DATA = `${home()}/.local/share/herdr-voice-agent`;
const BIN = `${DATA}/bin`;
const ICON = (name) => `mods/voice-agent/${name}.svg`;
const DEFAULT_TTS_MODEL = "gemini-3.8-flash-lite-tts";
const SPEEDS = [0.8, 0.9, 1, 1.15, 1.3];
const WAKE_PRESETS = ["hey herdr", "ok herdr", "hey flock", "computer", "hey jarvis"];
const DEFAULT_WAKE_PHRASE = WAKE_PRESETS[0];
const DEFAULT_WAKE_THRESHOLD = 0.15;
const WAKE_THRESHOLDS = [
  { id: "strict", val: 0.25, label: "Strict", tip: "Fewer false triggers; speak clearly" },
  { id: "balanced", val: DEFAULT_WAKE_THRESHOLD, label: "Balanced", tip: "Recommended default sensitivity" },
  { id: "sensitive", val: 0.10, label: "Sensitive", tip: "Easier to trigger from farther away" },
];
const savedWakePhrase = () => String(shared("voice-agent.wake_phrase") ?? DEFAULT_WAKE_PHRASE).trim() || DEFAULT_WAKE_PHRASE;

const GEMINI_MODELS = [
  { id: "gemini-3.8-flash-lite-tts", label: "3.8 Flash Lite", note: "Fastest \u00b7 lowest cost" },
  { id: "gemini-3.8-flash-tts", label: "3.8 Flash", note: "Balanced 3.8 TTS" },
  { id: "gemini-3.1-flash-tts-preview", label: "3.1 Flash", note: "3.1 Flash preview" },
  { id: "gemini-2.5-flash-preview-tts", label: "2.5 Flash", note: "2.5 Flash preview" },
  { id: "gemini-2.5-pro-preview-tts", label: "2.5 Pro", note: "Highest expressiveness" },
];

const GEMINI_VOICES = [
  { name: "Kore", about: "Firm, clear" },
  { name: "Puck", about: "Upbeat, energetic" },
  { name: "Charon", about: "Informative, deep" },
  { name: "Aoede", about: "Breezy, warm" },
  { name: "Fenrir", about: "Excitable, crisp" },
  { name: "Zephyr", about: "Bright, articulate" },
  { name: "Orus", about: "Firm, steady" },
  { name: "Leda", about: "Youthful, light" },
  { name: "Callirrhoe", about: "Easy-going" },
  { name: "Autonoe", about: "Bright, clear" },
  { name: "Enceladus", about: "Breathy, calm" },
  { name: "Iapetus", about: "Clear, measured" },
  { name: "Umbriel", about: "Easy-going, warm" },
  { name: "Algieba", about: "Smooth, steady" },
  { name: "Despina", about: "Smooth, natural" },
  { name: "Erinome", about: "Clear, crisp" },
  { name: "Algenib", about: "Gravelly, deep" },
  { name: "Rasalgethi", about: "Informative" },
  { name: "Laomedeia", about: "Upbeat" },
  { name: "Achernar", about: "Soft, gentle" },
  { name: "Alnilam", about: "Firm" },
  { name: "Schedar", about: "Even, neutral" },
  { name: "Gacrux", about: "Mature, grounded" },
  { name: "Pulcherrima", about: "Forward, expressive" },
  { name: "Achird", about: "Friendly" },
  { name: "Zubenelgenubi", about: "Casual, relaxed" },
  { name: "Vindemiatrix", about: "Gentle, calm" },
  { name: "Sadachbia", about: "Lively" },
  { name: "Sadaltager", about: "Knowledgeable" },
  { name: "Sulafat", about: "Warm, reassuring" },
];

const SYSTEM_VOICES_MACOS = [
  { name: "Samantha", about: "macOS built-in \u00b7 US English" },
  { name: "Daniel", about: "macOS built-in \u00b7 British English" },
  { name: "Karen", about: "macOS built-in \u00b7 Australian English" },
  { name: "Rishi", about: "macOS built-in \u00b7 Indian English" },
  { name: "Reed", about: "macOS built-in \u00b7 US English" },
  { name: "Eddy", about: "macOS built-in \u00b7 US English" },
];

const SYSTEM_VOICES_LINUX = [
  { name: "male1", about: "Speech Dispatcher built-in" },
  { name: "female1", about: "Speech Dispatcher built-in" },
  { name: "male2", about: "Speech Dispatcher built-in" },
  { name: "female2", about: "Speech Dispatcher built-in" },
];

const SYSTEM_VOICES_WINDOWS = [
  { name: "David", about: "Windows built-in \u00b7 US English" },
  { name: "Zira", about: "Windows built-in \u00b7 US English" },
];

const nice = (id) => {
  const [engine, ...rest] = id.split(":");
  const name = rest.join(":");
  if (engine === "gemini") return `${name} \u00b7 Google Gemini`;
  if (engine === "system") return `System ${name}`;
  const [lang, speaker, quality] = name.split("-");
  return `${(speaker ?? name).replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase())} \u00b7 ${lang}${quality ? ` \u00b7 ${quality}` : ""}`;
};

export default class VoiceAgentVoices extends View {
  init(_props, cx) {
    this.py = "python3";
    this.target = "default";
    this.targetOpen = false;
    this.packs = [];
    this.playing = null;
    const savedWake = savedWakePhrase();
    this.wakeDraft = savedWake;
    this.wakeInput = InputState.new({ placeholder: "Custom wake phrase (e.g. hey herdr, computer)\u2026" });
    this.wakeInput.set_value(savedWake);

    if (checking()) return;

    this.wakeInput.on("change", (_e, cx) => {
      this.wakeDraft = this.wakeInput.value();
      cx.notify();
    });
    this.wakeInput.on("submit", (_e, cx) => {
      this.saveWakePhrase(this.wakeInput.value(), cx);
    });

    cx.spawn(async (cx) => {
      const cands = window()?.platform === "windows"
        ? ["python", "python3", "py"]
        : ["python3", "/opt/homebrew/bin/python3", "/usr/bin/python3", "python"];
      for (const cand of cands) {
        const probe = await exec(cand, ["--version"]).catch(() => null);
        if (probe?.code === 0) {
          this.py = cand;
          break;
        }
      }
      await exec(this.py, ["-c", "import os, sys; os.makedirs(sys.argv[1], exist_ok=True)", `${DATA}/voices`]).catch(() => {});
      try {
        for (;;) {
          await this.load();
          cx.notify();
          await watchFolder(`${DATA}/voices`);
        }
      } catch {}
    });
  }

  async load() {
    const names = await fs.readdir(`${DATA}/voices`).catch(() => []);
    this.packs = names.filter((n) => n.endsWith(".onnx") && names.includes(`${n}.json`)).map((n) => n.slice(0, -5)).sort();
  }

  choose(id) {
    const voices = { ...(shared("voice-agent.voices") ?? {}) };
    if (id) voices[this.target] = id;
    else delete voices[this.target];
    setShared("voice-agent.voices", voices);
  }

  saveWakePhrase(raw, cx) {
    const cleaned = String(raw ?? "").trim() || DEFAULT_WAKE_PHRASE;
    this.wakeDraft = cleaned;
    this.wakeInput.set_value(cleaned);
    setShared("voice-agent.wake_phrase", cleaned);
    if (cx) cx.notify();
  }

  renderWakeSection(t, heading, pill, button) {
    const wakePhrase = savedWakePhrase();
    const wakeThresh = Number(shared("voice-agent.wake_threshold") ?? DEFAULT_WAKE_THRESHOLD);
    const bargeIn = Boolean(shared("voice-agent.wake_barge_in"));
    const announceCode = shared("voice-agent.announce_code") !== false;
    const dirty = this.wakeDraft.trim() !== "" && this.wakeDraft.trim() !== wakePhrase;
    return v_flex().gap(6)
      .child(heading("Hands-free wake word (on-device)"))
      .child(div().text_size(11.5).text_color(t.muted).child(
        "Listens locally via sherpa-onnx (no audio leaves your machine until triggered). Comma-separate multiple phrases."))
      .child(h_flex().gap(6).flex_wrap().children(WAKE_PRESETS.map((p) =>
        pill(`wake-preset-${p.replace(/\s+/g, "-")}`, wakePhrase.toLowerCase() === p, p,
          (cx) => this.saveWakePhrase(p, cx), `Use "${p}" as the wake word`))))
      .child(h_flex().gap(8).items_center()
        .child(h_flex().flex_1().h(30).px(8).items_center().rounded(7).border(1).border_color(t.input).bg(t.background)
          .child(Input.new(this.wakeInput).flex_1().h_full().text_size(12).text_color(t.foreground)))
        .child(button("wake-save", dirty ? "Apply" : "Saved", null, (cx) => this.saveWakePhrase(this.wakeDraft, cx), dirty)))
      .child(h_flex().gap(6).items_center().flex_wrap()
        .children(WAKE_THRESHOLDS.map((s) =>
          pill(`wake-thresh-${s.id}`, Math.abs(wakeThresh - s.val) < 0.025, s.label,
            () => setShared("voice-agent.wake_threshold", s.val), s.tip)))
        .child(pill("wake-echo-pause", !bargeIn, "Pause while speaking",
          () => setShared("voice-agent.wake_barge_in", false),
          "Pause wake listening while TTS is speaking to prevent speaker self-triggers"))
        .child(pill("wake-echo-barge", bargeIn, "Allow barge-in",
          () => setShared("voice-agent.wake_barge_in", true),
          "Keep listening while speaking so the wake word interrupts playback (best with headphones)")))
      .child(h_flex().gap(6).items_center().flex_wrap()
        .child(pill("announce-code", announceCode, announceCode ? "Announce callsign: On" : "Announce callsign: Off",
          () => setShared("voice-agent.announce_code", !announceCode),
          "Prefix spoken replies with the agent's short callsign (e.g. Alpha, TLC)"))
        .child(div().text_size(11).text_color(t.dim).child(
          "Prefix spoken replies with the agent's short callsign (e.g. Alpha, TLC)")));
  }

  preview(id, cx) {
    this.playing = id;
    cx.notify();
    const model = String(shared("voice-agent.tts_model") ?? DEFAULT_TTS_MODEL);
    const speed = String(shared("voice-agent.speed") ?? 1);
    cx.spawn(async (cx) => {
      await exec(this.py, [
        `${BIN}/say.py`,
        "--preview",
        id,
        "--model",
        model,
        "--speed",
        speed,
      ]).catch(() => {});
      if (this.playing === id) this.playing = null;
      cx.notify();
    });
  }

  renderTargetDropdown(t, list, voices) {
    const spaceMap = new Map(spaces().map((s) => [s.id, s]));
    const customTags = shared("voice-agent.tags") ?? {};
    const resolvedTags = shared("voice-agent.resolved_tags") ?? {};
    const autoTags = shared("voice-agent.auto_tags") ?? {};
    const codeOf = (addr) => resolvedTags[addr] || customTags[addr] || autoTags[addr] || "";
    const selectedAgent = this.target === "default" ? null : list.find((a) => a.address === this.target);
    const selCode = selectedAgent ? codeOf(selectedAgent.address) : "";
    const triggerLabel = selectedAgent
      ? `${selCode ? `[${selCode}] ` : ""}${selectedAgent.space_name} (${selectedAgent.address})`
      : "Everyone (default)";
    const customCount = Object.keys(voices).filter((k) => k !== "default" && list.some((a) => a.address === k)).length;

    const triggerEl = h_flex()
      .id("voice-target-trigger")
      .flex_1()
      .min_w(0)
      .h(30)
      .px(10)
      .gap(8)
      .items_center()
      .rounded(7)
      .border(1)
      .cursor_pointer()
      .border_color(this.targetOpen ? t.accent : t.border)
      .bg(t.surface)
      .hover((s) => s.bg(t.hover).border_color(t.accent))
      .on_click((_e, cx) => {
        this.targetOpen = !this.targetOpen;
        cx.notify();
      })
      .child(div().flex_1().min_w(0).truncate().text_size(12.5).font_medium().text_color(t.foreground).child(triggerLabel))
      .when(customCount > 0, (el) =>
        el.child(div().flex_shrink_0().text_size(11).text_color(t.dim).child(`${customCount} custom`)),
      )
      .child(svg(ICON("chevron-down")).size(12).flex_shrink_0().text_color(t.dim));

    const items = [
      { id: "default", title: "Everyone (default)", sub: "Used unless an agent has its own voice", badge: voices.default?.split(":").pop() ?? "Kore" },
      ...list.map((a) => {
        const sp = spaceMap.get(a.space);
        const machine = sp?.machine ?? "This computer";
        const ownVoice = voices[a.address]?.split(":").pop() ?? "";
        const code = codeOf(a.address);
        return {
          id: a.address,
          title: code ? `[${code}] ${a.space_name}` : a.space_name,
          sub: `${a.program?.name ?? a.app ?? "agent"} \u00b7 ${machine} \u00b7 ${a.address}`,
          badge: ownVoice,
        };
      }),
    ];

    const listHeight = Math.min(280, Math.max(60, items.length * 42 + 8));
    const menuEl = v_flex()
      .id("voice-target-menu")
      .w(420)
      .rounded(8)
      .border(1)
      .border_color(t.border)
      .bg(t.raised)
      .shadow_lg()
      .on_mouse_down_out((_e, cx) => {
        if (this.targetOpen) {
          this.targetOpen = false;
          cx.notify();
        }
      })
      .child(
        v_flex()
          .id("voice-target-scroll")
          .h(listHeight)
          .p(4)
          .gap(2)
          .overflow_y_scrollbar()
          .children(items.map((it) => {
            const on = this.target === it.id;
            return h_flex()
              .id(`vt-${it.id}`)
              .flex_shrink_0()
              .px(8)
              .py(5)
              .gap(8)
              .items_center()
              .rounded(6)
              .cursor_pointer()
              .bg(on ? t.selected : t.raised)
              .hover((s) => s.bg(t.hover))
              .on_click((_e, cx) => {
                this.target = it.id;
                this.targetOpen = false;
                cx.notify();
              })
              .child(div().w(12).flex_shrink_0().text_size(11).font_semibold().text_color(t.accent).child(on ? "\u2713" : ""))
              .child(
                v_flex()
                  .flex_1()
                  .min_w(0)
                  .child(div().truncate().text_size(12).font_medium().text_color(t.foreground).child(it.title))
                  .child(div().truncate().text_size(10.5).text_color(t.muted).child(it.sub)),
              )
              .when(Boolean(it.badge), (el) =>
                el.child(div().flex_shrink_0().px(6).py(1).rounded(4).bg(t.surface).text_size(10.5).text_color(t.muted).child(it.badge)),
              );
          })),
      );

    return Popup.new("voice-target-popup", triggerEl)
      .anchor("bottom_left")
      .when(this.targetOpen, (el) => el.content(menuEl));
  }

  render() {
    const t = theme();
    const list = agents();
    const voices = shared("voice-agent.voices") ?? {};
    const ttsModel = String(shared("voice-agent.tts_model") ?? DEFAULT_TTS_MODEL);
    const fallback = voices.default ?? "gemini:Kore";
    const current = voices[this.target] ?? fallback;
    const own = this.target !== "default" && Boolean(voices[this.target]);
    const speed = Number(shared("voice-agent.speed") ?? 1);
    const plat = window()?.platform;
    const sysVoices = plat === "windows"
      ? SYSTEM_VOICES_WINDOWS
      : (plat === "macos" ? SYSTEM_VOICES_MACOS : SYSTEM_VOICES_LINUX);

    const button = (id, label, icon, onClick, primary) => h_flex().id(id).flex_shrink_0().gap(6).items_center().px(10).h(26).rounded(6)
      .cursor_pointer().border(1).border_color(primary ? t.solid : t.border)
      .bg(primary ? t.solid : t.surface).text_color(primary ? t.solid_foreground : t.foreground)
      .hover((s) => s.bg(primary ? t.solid : t.hover))
      .on_click((_e, cx) => { onClick(cx); cx.notify(); })
      .when(Boolean(icon), (el) => el.child(svg(ICON(icon)).size(12).text_color(primary ? t.solid_foreground : t.foreground)))
      .when(Boolean(label), (el) => el.child(label));
    const pill = (id, on, label, onClick, tip) => div().id(id).flex_shrink_0().px(10).py(3).rounded(12).cursor_pointer().border(1)
      .when(Boolean(tip), (el) => el.tooltip(tip))
      .border_color(on ? t.accent : t.border).bg(on ? t.accent : t.surface).text_color(on ? t.accent_foreground : t.muted)
      .hover((s) => s.bg(on ? t.accent : t.hover))
      .on_click((_e, cx) => { onClick(cx); cx.notify(); })
      .child(label);
    const heading = (text) => div().pt(10).text_size(11).font_semibold().text_color(t.dim).child(text.toUpperCase());

    const row = (id, title, sub, right) => h_flex().id(`row-${id}`).gap(10).items_center().px(10).py(7).rounded(8)
      .bg(t.surface).border(1).border_color(t.border)
      .child(v_flex().flex_1().min_w(0)
        .child(div().truncate().text_color(t.foreground).child(title))
        .when(Boolean(sub), (el) => el.child(div().truncate().text_size(11).text_color(t.muted).child(sub))))
      .children(right);

    const voiceRow = (id, sub, label) => {
      const inUse = current === id;
      return row(id, label ?? nice(id), sub, [
        button(`play-${id}`, this.playing === id ? "Playing\u2026" : "Hear it", "play", (cx) => this.preview(id, cx)),
        inUse ? button(`use-${id}`, "In use", "check", () => {}, true) : button(`use-${id}`, "Use", null, () => this.choose(id)),
      ]);
    };

    return v_flex().id("voices").size_full().p(16).gap(8).text_size(13).text_color(t.foreground)
      .child(h_flex().items_center()
        .child(div().flex_1().text_size(16).font_semibold().child("Voices"))
        .child(button("close", "Done", null, () => closeOverlay(props().overlay), true)))
      .child(div().text_color(t.muted).child("Pick Google Gemini TTS voices on Bifrost per agent, or use local fallback voices."))
      .child(v_flex().id("scroll").flex_1().min_h(0).gap(6).overflow_y_scrollbar()
        .child(heading("Voice for"))
        .child(h_flex().gap(8).items_center()
          .child(this.renderTargetDropdown(t, list, voices))
          .when(own, (el) => el.child(pill("same", false, "Use Everyone's", () => this.choose(null)))))
        .child(heading("Bifrost Google TTS model"))
        .child(h_flex().gap(6).flex_wrap().children(GEMINI_MODELS.map((m) =>
          pill(`model-${m.id}`, ttsModel === m.id, m.label, () => setShared("voice-agent.tts_model", m.id), `${m.id} \u00b7 ${m.note}`))))
        .child(heading("Speed"))
        .child(h_flex().gap(6).children(SPEEDS.map((s) =>
          pill(`speed-${s}`, Math.abs(speed - s) < 0.01, `${s}\u00d7`, () => setShared("voice-agent.speed", s)))))
        .child(this.renderWakeSection(t, heading, pill, button))
        .child(heading("Google Gemini voices (Bifrost)"))
        .children(GEMINI_VOICES.map((v) => voiceRow(`gemini:${v.name}`, v.about, v.name)))
        .when(this.packs.length > 0, (el) => el.child(heading("Local Piper voice packs")))
        .children(this.packs.map((p) => voiceRow(`piper:${p}`, "Local Piper voice pack")))
        .child(heading("System fallback voices (offline)"))
        .children(sysVoices.map((v) => voiceRow(`system:${v.name}`, v.about, v.name)))
        .child(div().pt(6).text_size(12).text_color(t.muted).child(
          "Bifrost Gemini TTS discovers your key/URL from env, ~/.pi/agent/auth.json + mcp.json, or ~/.local/share/herdr-voice-agent/config.json.")));
  }
}
