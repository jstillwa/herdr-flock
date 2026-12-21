// Status-line rendering helper for the voice-agent banner.

import { div } from "gpui-kit";
import { h_flex } from "gpui-base";

const BAR_FRAMES = [
  "\u2581\u2583\u2585\u2587",
  "\u2583\u2585\u2587\u2585",
  "\u2585\u2587\u2585\u2583",
  "\u2587\u2585\u2583\u2581",
  "\u2585\u2583\u2581\u2583",
  "\u2583\u2581\u2583\u2585",
];
const SPIN_FRAMES = ["\u25d0", "\u25d3", "\u25d1", "\u25d2"];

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

export function renderBannerStatus(view, { t, muted, sc, list, fAddr, enabled, who, waiting }) {
  const line = (accent, name, text) => h_flex().flex_1().min_w(0).gap(8).items_center()
    .when(Boolean(accent), (el) => el.child(accent))
    .when(Boolean(name), (el) => el.child(div().flex_shrink_0().font_semibold().text_color(t.foreground).child(name)))
    .child(div().min_w(0).truncate().text_color(t.foreground).child(text));
  const bars = div().flex_shrink_0().text_color(t.accent).frames(BAR_FRAMES, 140);
  const spin = () => div().flex_shrink_0().text_color(t.accent).frames(SPIN_FRAMES, 120);
  const dot = div().flex_shrink_0().size(8).rounded(4).bg(t.blocked).loop("opacity", { from: 0.3, to: 1, period: 900 });

  const cur = view.current;
  const pendingFor = Object.keys(view.pending)[0];
  const autoFor = Object.keys(view.autoReading).find((k) => view.autoReading[k]?.extracting);
  const wakeActive = view.wake.activeStatus(who);
  const modelLabel = view.hasBifrost ? view.ttsModel() : "system voice";

  if (!view.ready) return line(null, null, "Voice helpers unavailable: check ~/.local/share/herdr-voice-agent/bin");
  if (view.mic === "recording") return line(dot, `To ${who(view.micTarget)}`, "Listening\u2026 click Send when you're done");
  if (view.mic === "transcribing") return line(spin(), null, "Turning your words into text\u2026");
  if (wakeActive) return line(wakeActive.kind === "dot" ? dot : spin(), wakeActive.name, wakeActive.text);
  if (view.readingLast) return line(spin(), who(view.readingLast), "Reading last response\u2026");
  if (cur) return line(bars, `${who(cur.terminal)}${cur.summary ? " \u00b7 summary" : ""}`, cur.sentences[Math.max(0, cur.index)] ?? "");
  if (pendingFor) return line(spin(), who(pendingFor), "Summarizing the reply\u2026");
  if (autoFor) return line(spin(), who(autoFor), "Reading reply\u2026");
  if (view.heard) return line(null, view.heard.to ? `You \u2192 ${who(view.heard.to)}` : null, view.heard.text);

  const wakeTag = view.wake.idleTag();
  let idle;
  if (waiting.length) {
    idle = `Paused: ${waiting.map(who).join(", ")}. Turn speech back on to continue`;
  } else if (muted) {
    idle = `Speech muted: replies won't be read${wakeTag}`;
  } else if (sc === "focused") {
    idle = fAddr
      ? `Following focused: ${who(fAddr)} (${fAddr}) \u00b7 ${modelLabel}${wakeTag}`
      : `Following focused: focus an agent terminal \u00b7 ${modelLabel}${wakeTag}`;
  } else if (sc === "all") {
    idle = `Listening to all ${list.length} agents \u00b7 ${modelLabel}${wakeTag}`;
  } else if (enabled.length === 0) {
    idle = `Agents off by default \u00b7 click Agents to pick who speaks, or Read last for ${who(view.readTarget() ?? "") || "current"}${wakeTag}`;
  } else {
    const names = enabled.slice(0, 4).map((a) => `${a.space_name} (${a.address.split("/").pop()})`).join(", ");
    const extra = enabled.length > 4 ? ` +${enabled.length - 4} more` : "";
    idle = `Listening to ${names}${extra} \u00b7 ${modelLabel}${wakeTag}`;
  }
  return div().flex_1().min_w(0).truncate().text_color(waiting.length ? t.muted : t.dim).child(idle);
}
