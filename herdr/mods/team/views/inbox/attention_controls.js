// Inbox escalation rule controls: quiet hours badge, global snooze toggle, Rules dialog, and Counter window.

import { div } from "gpui-kit";
import { checking, openOverlay } from "herdr";
import { btn } from "../ui.js";
import {
  clearGlobalEscalationSnooze,
  formatRemainingSnooze,
  getEscalationConfig,
  getGlobalEscalationSnoozeUntil,
  isWithinQuietHours,
  setGlobalEscalationSnooze,
} from "../helpers.js";

export function renderAttentionEscalationControls(view, t) {
  const ib = view.inbox;
  const escCfg = getEscalationConfig();
  const inQuietHours = escCfg.enabled && isWithinQuietHours(escCfg.quietHours);
  const snoozeUntil = getGlobalEscalationSnoozeUntil();
  const globalSnoozeRem = snoozeUntil > 0 ? formatRemainingSnooze(snoozeUntil) : "";

  return [
    inQuietHours
      ? div()
          .id("inbox-queue-quiet-badge")
          .px(6)
          .py(2)
          .rounded(4)
          .bg(t.accent + "20")
          .text_size(10)
          .font_semibold()
          .text_color(t.accent)
          .child("Quiet hours")
      : null,
    btn(
      t,
      "inbox-queue-global-snooze",
      globalSnoozeRem ? `Paused ${globalSnoozeRem} (Wake)` : "Pause alerts 15m",
      {
        px: 6,
        py: 3,
        textSize: 10,
        tooltip: globalSnoozeRem
          ? "Resume escalation sound, toast, and webhook alerts"
          : "Globally snooze escalation alerts for 15 minutes",
        onClick: (_e, evCx) => {
          if (checking()) return;
          if (globalSnoozeRem) {
            clearGlobalEscalationSnooze();
            ib.askStatus = "Escalation alerts resumed";
          } else {
            setGlobalEscalationSnooze(15 * 60 * 1000);
            ib.askStatus = "Escalation alerts paused for 15m";
          }
          evCx.notify();
        },
      },
    ),
    btn(t, "inbox-queue-rules-btn", "Rules", {
      px: 6,
      py: 3,
      textSize: 10,
      tooltip: "Open Escalation Rules & Quiet Hours dialog",
      onClick: () =>
        openOverlay({
          mod: "team",
          kind: "dialog",
          width: 620,
          height: 620,
          props: { role: "overlay", overlayKind: "escalation-rules" },
        }),
    }),
    btn(t, "inbox-queue-counter-btn", "Counter", {
      px: 6,
      py: 3,
      textSize: 10,
      tooltip: "Open keep-on-screen floating attention counter window",
      onClick: () =>
        openOverlay({
          mod: "team",
          kind: "window",
          key: "team-attention-pill",
          keep: true,
          width: 260,
          height: 88,
          props: { role: "overlay", overlayKind: "attention-counter" },
        }),
    }),
  ].filter(Boolean);
}
