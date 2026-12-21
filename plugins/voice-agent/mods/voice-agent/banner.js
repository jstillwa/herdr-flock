// Banner controls, target popup, and status-line rendering helpers for voice-agent.

import { div, svg } from "gpui-kit";
import { h_flex, v_flex, Popup } from "gpui-base";
import { openOverlay, closeOverlay, props } from "herdr";

const ICON = (name) => `mods/voice-agent/${name}.svg`;
const BAR_FRAMES = [
  "\u2581\u2583\u2585\u2587",
  "\u2583\u2585\u2587\u2585",
  "\u2585\u2587\u2585\u2583",
  "\u2587\u2585\u2583\u2581",
  "\u2585\u2583\u2581\u2583",
  "\u2583\u2581\u2583\u2585",
];
const SPIN_FRAMES = ["\u25d0", "\u25d3", "\u25d1", "\u25d2"];

function speakerLabel(addr, who, resolvedTags = {}) {
  if (!addr) return "";
  if (addr === "selection") return "Selection";
  if (addr === "system") return "Voice";
  const code = resolvedTags?.[addr];
  return code ? `[${code}] ${who(addr)}` : who(addr);
}

export function describeAgentsChip({ sc, fAddr, list, enabled, who }) {
  if (sc === "focused") {
    return {
      on: Boolean(fAddr),
      label: fAddr ? `Agents: ${who(fAddr)}` : "Agents: Focused",
      tip: `Following focused agent${fAddr ? ` (${who(fAddr)} \u00b7 ${fAddr})` : ""}. Click to search & select agents`,
    };
  }
  if (sc === "all") {
    return {
      on: true,
      label: `Agents: All (${list.length})`,
      tip: `Speaking all ${list.length} agents. Click to search & select agents`,
    };
  }
  if (enabled.length === 0) {
    return {
      on: false,
      label: "Agents: Off",
      tip: "All agents off by default. Click to search and pick which agents speak",
    };
  }
  return {
    on: true,
    label: enabled.length === 1 ? `Agents: ${enabled[0].space_name}` : `Agents: ${enabled.length} on`,
    tip: `Speaking: ${enabled.map((a) => `${a.space_name} (${a.address})`).join(", ")}. Click to change`,
  };
}

export function describeTargetChip({ targetAddr, pinnedTarget, code, who, flashActive }) {
  if (!targetAddr) {
    return {
      on: false,
      label: "To: None",
      tip: "No live agent terminals available",
    };
  }
  const shortLabel = code || who(targetAddr);
  const badge = code ? `[${code}] ` : "";
  const modeText = pinnedTarget ? "Pinned by voice" : "Auto: focused";
  return {
    on: Boolean(pinnedTarget) || Boolean(flashActive),
    label: `To: ${shortLabel}`,
    tip: `Voice target: ${badge}${who(targetAddr)} (${targetAddr}) \u00b7 ${modeText}. Click to switch or unpin`,
  };
}

export function renderTargetPopup(view, { t, list, targetAddr, pinnedTarget, resolvedTags, who }) {
  const code = targetAddr ? (resolvedTags?.[targetAddr] ?? "") : "";
  const flashActive = Number(view.targetFlashUntil || 0) > Date.now();
  const spec = describeTargetChip({ targetAddr, pinnedTarget, code, who, flashActive });

  const triggerEl = h_flex().id("target-btn").flex_shrink_0().gap(4).items_center()
    .px(7).h(22).max_w(115).rounded(11).border(1).cursor_pointer().tooltip(spec.tip)
    .border_color(spec.on ? t.accent : t.border)
    .bg(spec.on ? t.accent : t.surface)
    .text_color(spec.on ? t.accent_foreground : t.muted)
    .hover((s) => s.bg(spec.on ? t.accent : t.hover))
    .on_mouse_down("left", (_e, cx) => cx.stop_propagation())
    .on_click((_e, cx) => {
      view.targetOpen = !view.targetOpen;
      cx.notify();
    })
    .child(svg(ICON("voice")).size(12).flex_shrink_0().text_color(spec.on ? t.accent_foreground : t.muted))
    .child(div().min_w(0).truncate().child(spec.label))
    .child(svg(ICON("chevron-down")).size(10).flex_shrink_0().text_color(spec.on ? t.accent_foreground : t.muted));

  const autoOn = !pinnedTarget;
  const rows = [
    h_flex().id("target-auto").flex_shrink_0().px(8).py(5).gap(8).items_center()
      .rounded(6).cursor_pointer()
      .bg(autoOn ? t.selected : t.raised)
      .hover((s) => s.bg(t.hover))
      .on_click((_e, cx) => view.setCommandTarget(cx, null))
      .child(div().w(12).flex_shrink_0().text_size(11).font_semibold().text_color(t.accent).child(autoOn ? "\u2713" : ""))
      .child(
        v_flex().flex_1().min_w(0)
          .child(div().text_size(12).font_medium().text_color(t.foreground).child("Auto (follow focused)"))
          .child(div().text_size(10.5).text_color(t.muted).child("Send voice commands to whichever agent is focused")),
      ),
    ...list.map((a) => {
      const itemCode = resolvedTags?.[a.address] ?? "";
      const isPinned = pinnedTarget === a.address;
      const isCurrent = targetAddr === a.address;
      return h_flex().id(`target-opt-${a.address}`).flex_shrink_0().px(8).py(5).gap(8).items_center()
        .rounded(6).cursor_pointer()
        .bg(isPinned || (!pinnedTarget && isCurrent) ? t.selected : t.raised)
        .hover((s) => s.bg(t.hover))
        .on_click((_e, cx) => view.selectVoiceTarget(cx, a.address))
        .child(div().w(12).flex_shrink_0().text_size(11).font_semibold().text_color(t.accent).child(isCurrent ? "\u2713" : ""))
        .child(div().w(10).flex_shrink_0().text_center().text_size(10).text_color(t[a.status] ?? t.dim).child(a.status === "idle" ? "\u25cb" : "\u25cf"))
        .when(Boolean(itemCode), (el) => el.child(
          div().flex_shrink_0().px(5).py(1).rounded(4)
            .bg(isPinned ? t.accent : t.surface)
            .text_size(10).font_semibold()
            .text_color(isPinned ? t.accent_foreground : t.foreground)
            .child(itemCode),
        ))
        .child(div().flex_1().min_w(0).truncate().text_size(12).text_color(t.foreground).child(a.space_name || a.address))
        .child(div().flex_shrink_0().text_size(10).text_color(t.dim).child(a.address.split("/").pop()));
    }),
  ];

  const listHeight = Math.min(280, Math.max(52, rows.length * 36 + 8));
  const menuEl = v_flex().id("target-menu").w(340).rounded(8).border(1)
    .border_color(t.border).bg(t.raised).shadow_lg()
    .on_mouse_down_out((_e, cx) => {
      if (view.targetOpen) {
        view.targetOpen = false;
        cx.notify();
      }
    })
    .child(v_flex().id("target-scroll").h(listHeight).p(4).gap(2).overflow_y_scrollbar().children(rows));

  return Popup.new("target-popup", triggerEl)
    .anchor("bottom_left")
    .when(Boolean(view.targetOpen), (el) => el.content(menuEl));
}

export function renderBannerStatus(view, { t, muted, sc, list, fAddr, enabled, who, waiting, resolvedTags = {}, targetAddr = null }) {
  const line = (accent, name, text, textColor = null, strong = false) => h_flex().flex_1().min_w(0).gap(8).items_center()
    .when(Boolean(accent), (el) => el.child(accent))
    .when(Boolean(name), (el) => el.child(div().flex_shrink_0().font_semibold().text_color(textColor ?? t.foreground).child(name)))
    .child(div().min_w(0).truncate().when(strong, (d) => d.font_semibold()).text_color(textColor ?? t.foreground).child(text));
  const bars = div().flex_shrink_0().text_color(t.accent).frames(BAR_FRAMES, 140);
  const spin = () => div().flex_shrink_0().text_color(t.accent).frames(SPIN_FRAMES, 120);
  const dot = div().flex_shrink_0().size(8).rounded(4).bg(t.blocked).loop("opacity", { from: 0.3, to: 1, period: 900 });
  const labelFor = (addr) => speakerLabel(addr, who, resolvedTags);

  const cur = view.current;
  const pendingFor = Object.keys(view.pending)[0];
  const autoFor = Object.keys(view.autoReading).find((k) => view.autoReading[k]?.extracting);
  const wakeActive = view.wake.activeStatus(who, resolvedTags);
  const modelLabel = view.hasBifrost ? view.ttsModel() : "system voice";

  if (!view.ready) return line(null, null, "Voice helpers unavailable: check ~/.local/share/herdr-voice-agent/bin");
  if (view.mic === "recording") return line(dot, `To ${labelFor(view.micTarget)}`, "Listening\u2026 click Send when you're done");
  if (view.mic === "transcribing") return line(spin(), null, "Turning your words into text\u2026");
  if (wakeActive) return line(wakeActive.kind === "dot" ? dot : spin(), wakeActive.name, wakeActive.text);
  if (view.readingLast) return line(spin(), labelFor(view.readingLast), "Reading last response\u2026");
  if (cur) {
    const curLabel = cur.isSystemNotice ? "Voice" : `${labelFor(cur.terminal)}${cur.summary ? " \u00b7 summary" : ""}`;
    return line(bars, curLabel, cur.sentences[Math.max(0, cur.index)] ?? "");
  }
  if (pendingFor) return line(spin(), labelFor(pendingFor), "Summarizing the reply\u2026");
  if (autoFor) return line(spin(), labelFor(autoFor), "Reading reply\u2026");
  if (view.heard) {
    if (view.heard.kind === "error") {
      return line(div().flex_shrink_0().size(8).rounded(4).bg(t.blocked), null, view.heard.text, t.blocked, true);
    }
    return line(null, view.heard.to ? `You \u2192 ${labelFor(view.heard.to)}` : null, view.heard.text);
  }

  const targetTag = targetAddr ? (resolvedTags?.[targetAddr] || who(targetAddr)) : "";
  const wakeTag = view.wake.idleTag(targetTag);
  let idle;
  if (waiting.length) {
    idle = `Paused: ${waiting.map(labelFor).join(", ")}. Turn speech back on to continue`;
  } else if (muted) {
    idle = `Speech muted: replies won't be read${wakeTag}`;
  } else if (sc === "focused") {
    idle = fAddr
      ? `Following focused: ${labelFor(fAddr)} (${fAddr}) \u00b7 ${modelLabel}${wakeTag}`
      : `Following focused: focus an agent terminal \u00b7 ${modelLabel}${wakeTag}`;
  } else if (sc === "all") {
    idle = `Listening to all ${list.length} agents \u00b7 ${modelLabel}${wakeTag}`;
  } else if (enabled.length === 0) {
    idle = `Agents off by default \u00b7 click Agents to pick who speaks, or Read last for ${labelFor(view.readTarget() ?? "") || "current"}${wakeTag}`;
  } else {
    const names = enabled.slice(0, 4).map((a) => `${a.space_name} (${a.address.split("/").pop()})`).join(", ");
    const extra = enabled.length > 4 ? ` +${enabled.length - 4} more` : "";
    idle = `Listening to ${names}${extra} \u00b7 ${modelLabel}${wakeTag}`;
  }
  return div().flex_1().min_w(0).truncate().text_color(waiting.length ? t.muted : t.dim).child(idle);
}

export function renderBanner(view, { t, muted, select, sc, list, fAddr, enabled, who, waiting, resolvedTags, targetAddr, pinnedTarget, summaries }) {
  const chip = (id, on, icon, label, tip, click, color, trailingIcon, maxW) => h_flex().id(id).flex_shrink_0().gap(4).items_center()
    .px(7).h(22).rounded(11).border(1).cursor_pointer().tooltip(tip)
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

  const { on: agentsOn, label: agentsLabel, tip: agentsTip } = describeAgentsChip({ sc, fAddr, list, enabled, who });
  const targetLabel = targetAddr ? speakerLabel(targetAddr, who, resolvedTags) : "";
  const wakeTargetAddr = view.wake.state === "capturing" && view.wake.lockedTarget ? view.wake.lockedTarget : targetAddr;
  const wakeTargetLabel = wakeTargetAddr ? speakerLabel(wakeTargetAddr, who, resolvedTags) : "";
  const cur = view.current;
  const status = renderBannerStatus(view, { t, muted, sc, list, fAddr, enabled, who, waiting, resolvedTags, targetAddr });
  const wk = view.wake.chip(t, wakeTargetLabel);
  const micStarting = view.mic === "starting";
  const recording = view.mic === "recording";
  const micActive = micStarting || recording;
  const floating = Boolean(props()?.overlay);
  const readLastTarget = view.readTarget();

  const leftControls = h_flex().id("banner-left-controls").flex_1().min_w(0).gap(5).items_center()
    .child(chip("mute", !muted, muted ? "speaker-off" : "speaker", muted ? "Muted" : "Speech",
      muted ? "Turn speech back on" : "Mute all speech", (cx) => view.toggleMute(cx)))
    .child(chip("talk", micActive, "mic", recording ? "Send" : (micStarting ? "Starting\u2026" : "Talk"),
      recording ? "Stop listening and send what you said" : (micStarting ? "Starting microphone\u2026" : `Say a prompt to ${targetLabel || "an agent"}`),
      (cx) => view.talk(cx), t.blocked))
    .when(!micActive, (el) => el.child(chip("wake", wk.on, wk.icon, wk.label, wk.tip,
      (cx) => view.wake.toggle(cx), wk.color)))
    .when(!micActive, (el) => el.child(renderTargetPopup(view, { t, list, targetAddr, pinnedTarget, resolvedTags, who })))
    .when(micActive, (el) => el.child(chip("cancel", false, "stop", "Cancel", "Throw this recording away", (cx) => view.cancelTalk(cx))))
    .when(!micActive, (el) => el.child(chip(
      "read-last", Boolean(view.readingLast), "play", view.readingLast ? "Reading\u2026" : "Read last",
      readLastTarget ? `Read the last response from ${speakerLabel(readLastTarget, who, resolvedTags)} (${readLastTarget})` : "Read the last response from the current agent",
      (cx) => view.readLast(cx),
    )))
    .when(Boolean(cur) && !micActive, (el) => el.child(chip("stop", false, "stop", "Stop", "Stop reading now", (cx) => view.stop(cx))))
    .when(Boolean(view.lastReply?.summarized) && !micActive, (el) => el.child(chip("full", false, "play", "Read all",
      `Read ${who(view.lastReply.terminal)}'s whole reply instead of the summary`, (cx) => view.readAll(cx))))
    .child(div().w(1).h(16).flex_shrink_0().bg(t.border))
    .child(chip("agents-btn", agentsOn, agentsOn ? "speaker" : "speaker-off", agentsLabel, agentsTip,
      () => view.openAgents(), null, "chevron-down", 130))
    .child(chip("follow-focused", sc === "focused", "voice", "Focused",
      sc === "focused" ? "Following whichever agent is focused. Click to return to Selected mode" : "Speak whichever agent terminal is focused",
      (cx) => view.toggleFollowFocused(cx)));

  const rightControls = h_flex().id("banner-right-controls").flex_shrink_0().gap(5).items_center()
    .child(div().w(1).h(16).flex_shrink_0().bg(t.border))
    .child(chip("select", select, "select", "Selection",
      select ? "Stop reading highlighted text" : "Read terminal text aloud when you highlight or copy it in Herdr", (cx) => view.toggleSelect(cx)))
    .when(select && !view.clipOk, (el) => el.child(div().flex_shrink_0().text_color(t.blocked).child("can't read")))
    .child(chip("mode", summaries, "summary", summaries ? "Summaries" : "Full",
      summaries ? "Long replies are summarized before reading. Click to read them in full" : "Replies are read in full. Click to summarize long ones",
      (cx) => view.toggleMode(cx)))
    .child(chip("voices", false, "voice", "Voices", "Pick Google Gemini TTS model, voices, speed, and wake word",
      () => openOverlay({ mod: "voice-agent-voices", kind: "dialog", width: 640, height: 0.78 })))
    .when(floating, (el) => el.child(h_flex().id("close").flex_shrink_0().px(6).h(22).rounded(6).items_center().justify_center()
      .text_color(t.muted).cursor_pointer()
      .tooltip("Close Voice Agent (reopen: herdr-app do mod.open --name voice-agent)")
      .hover((s) => s.bg(t.hover).text_color(t.foreground))
      .on_mouse_down("left", (_e, cx) => cx.stop_propagation())
      .on_click(() => closeOverlay(props().overlay))
      .child("\u2715")));

  const controls = h_flex().w_full().gap(6).items_center()
    .child(leftControls)
    .child(rightControls);

  const active = Boolean(cur || micActive || view.wake.state === "capturing");
  return v_flex().id("root").size_full().px(10).py(7).gap(6).justify_center().text_size(12)
    .bg(active ? t.selected : t.chrome)
    .when(!floating, (el) => el.border_t(1).border_color(t.border))
    .child(controls)
    .child(h_flex().h(20).px(2).items_center().text_size(13).child(status));
}
