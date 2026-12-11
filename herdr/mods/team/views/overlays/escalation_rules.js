// Escalation Rules & Quiet Hours dialog overlay (accessible via team.escalation-rules).

import { v_flex, h_flex } from "gpui-base";
import { closeOverlay, props } from "herdr";
import { btn } from "../ui.js";
import { initEscalationEditorState, renderEscalationEditorContent } from "../config/escalation_card.js";
import { overlayShell } from "./shell.js";

export function initEscalationRulesOverlayState(_p, _cx, _view) {
  return {
    kind: "escalation-rules",
    editor: initEscalationEditorState(),
  };
}

export function renderEscalationRulesOverlay(view, cx, t, _state, ov) {
  const p = props() || {};
  const ovId = p.overlay;

  const body = v_flex()
    .id("ov-esc-body")
    .flex_1()
    .min_h(0)
    .overflow_y_scrollbar()
    .child(renderEscalationEditorContent(t, ov.editor, cx, { idPrefix: "ov-esc", showHeader: true }));

  const footer = h_flex()
    .flex_none()
    .justify_end()
    .child(
      btn(t, "ov-esc-close", "Close", {
        px: 9,
        py: 4,
        textSize: 11,
        tooltip: "Close escalation rules dialog",
        onClick: () => ovId && closeOverlay(ovId),
      }),
    );

  return overlayShell(view, t, "Escalation Rules", body, footer);
}
