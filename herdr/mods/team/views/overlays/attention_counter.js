// Floating keep-open attention counter window (`kind: "window", keep: true`).

import { div, svg } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { agents, checking, closeOverlay, focused, props, run, setShared, terminals } from "herdr";
import { SHARED_KEYS, SENTINELS } from "../../constants.js";
import { btn } from "../ui.js";
import {
  clearGlobalEscalationSnooze,
  filterSnoozedAttentionItems,
  formatRemainingSnooze,
  getEscalationConfig,
  getGlobalEscalationSnoozeUntil,
  iconPath,
  isWithinQuietHours,
  setGlobalEscalationSnooze,
} from "../helpers.js";
import { resolveFleetIndexes } from "../helpers/fleet_indexes.js";

export function initAttentionCounterOverlayState(_p, _cx, view) {
  view?.handle?.focus?.();
  return { kind: "attention-counter" };
}

export function renderAttentionCounterOverlay(view, _cx, t, state, _ov) {
  const p = props() || {};
  const ovId = p.overlay;
  const allItems = resolveFleetIndexes(view, state, agents() || [], terminals() || [], focused())
    .getAttentionItems(SENTINELS.FILTER_ALL);
  const { active } = filterSnoozedAttentionItems(allItems);
  const count = active.length;
  const escCfg = getEscalationConfig();
  const inQuiet = isWithinQuietHours(escCfg.quietHours);
  const snoozeUntil = getGlobalEscalationSnoozeUntil();
  const snoozeRem = snoozeUntil > 0 ? formatRemainingSnooze(snoozeUntil) : "";

  const statusText = snoozeRem
    ? `Paused ${snoozeRem}`
    : (inQuiet ? "Quiet hours" : (count > 0 ? "Needs Human" : "All clear"));

  return v_flex()
    .id("ov-attention-counter-root")
    .p(10)
    .gap(6)
    .rounded(10)
    .bg(t.popover)
    .border_1()
    .border_color(count > 0 ? t.blocked + "88" : t.border)
    .text_color(t.foreground)
    .child(
      h_flex()
        .gap(8)
        .items_center()
        .child(
          div()
            .size(9)
            .flex_none()
            .rounded(5)
            .bg(count > 0 ? t.blocked : t.done),
        )
        .child(
          div()
            .id("ov-attention-counter-count")
            .text_size(14)
            .font_semibold()
            .text_color(count > 0 ? t.blocked : t.foreground)
            .child(String(count)),
        )
        .child(
          div()
            .flex_1()
            .min_w(0)
            .truncate()
            .text_size(11.5)
            .text_color(t.muted)
            .child(statusText),
        )
        .child(
          div()
            .id("ov-attention-counter-close")
            .size(20)
            .flex_none()
            .flex()
            .items_center()
            .justify_center()
            .rounded(4)
            .text_color(t.dim)
            .tooltip("Close floating attention counter")
            .cursor_pointer()
            .hover((s) => s.bg(t.hover).text_color(t.foreground))
            .on_mouse_down("left", (_e, evCx) => evCx.stop_propagation())
            .on_click(() => ovId && closeOverlay(ovId))
            .child(svg(iconPath("close")).size(11)),
        ),
    )
    .child(
      h_flex()
        .gap(5)
        .items_center()
        .child(
          btn(t, "ov-attention-counter-focus", "Focus Queue", {
            primary: count > 0,
            px: 8,
            py: 3,
            textSize: 10.5,
            stopMouseDown: true,
            tooltip: "Open Inbox in Focus mode to triage attention items",
            onClick: () => {
              if (checking()) return;
              setShared(SHARED_KEYS.VIEW, "inbox");
              setShared(SHARED_KEYS.FOCUS_MODE, true);
              run("layout.select", { stack: "team-stage", child: "panel-stage" });
            },
          }),
        )
        .child(
          btn(
            t,
            "ov-attention-counter-snooze",
            snoozeRem ? "Wake" : "Snooze 15m",
            {
              px: 8,
              py: 3,
              textSize: 10.5,
              stopMouseDown: true,
              tooltip: snoozeRem
                ? "Resume escalation alerts immediately"
                : "Pause escalation alerts globally for 15 minutes",
              onClick: (_e, evCx) => {
                if (checking()) return;
                if (snoozeRem) clearGlobalEscalationSnooze();
                else setGlobalEscalationSnooze(15 * 60 * 1000);
                evCx.notify();
              },
            },
          ),
        ),
    );
}
