// Frameless window caption controls and top drag headers for Sidebar and Panel stages.

import { div, svg } from "gpui-kit";
import { h_flex } from "gpui-base";
import { checking, run, shared, window } from "herdr";
import { SHARED_KEYS } from "../constants.js";
import { projectOptimisticState } from "../client_optimistic.js";
import { iconPath } from "./helpers/status.js";
import { renderSidebarHeader } from "./sidebar/nav.js";

const PANEL_TITLES = Object.freeze({
  overview: "Overview",
  board: "Board",
  inbox: "Inbox",
  automations: "Automations",
  memory: "Memory",
  agents: "Agents Studio",
  temps: "Temps",
  timeline: "Timeline",
  config: "Config",
});

const hoveredCaptionIds = new Set();

function renderCaptionButton(t, id, iconName, tip, cmd, { isClose = false } = {}) {
  const hoverDanger = t.blocked || "#e81123";
  const hoverFg = isClose ? "#ffffff" : t.foreground;
  const isHovered = hoveredCaptionIds.has(id);
  const iconEl = svg(iconPath(iconName))
    .size(12)
    .flex_none()
    .text_color(isHovered ? hoverFg : t.muted)
    .hover((s) => s.text_color(hoverFg));
  return div()
    .id(id)
    .w(40)
    .h(28)
    .flex_none()
    .flex()
    .items_center()
    .justify_center()
    .rounded(5)
    .text_color(isHovered ? hoverFg : t.muted)
    .cursor_pointer()
    .hover((s) =>
      isClose
        ? s.bg(hoverDanger).text_color("#ffffff")
        : s.bg(t.hover).text_color(t.foreground),
    )
    .tooltip(tip)
    .on_hover((hovered, evCx) => {
      if (checking()) return;
      if (hovered) hoveredCaptionIds.add(id);
      else hoveredCaptionIds.delete(id);
      evCx?.notify?.();
    })
    .on_mouse_down("left", (_e, evCx) => evCx.stop_propagation())
    .on_click((_e, evCx) => {
      evCx?.stop_propagation?.();
      if (!checking()) run(cmd);
    })
    .child(iconEl);
}

export function renderWindowCaptionButtons(t) {
  if (checking()) return null;
  const win = window();
  if (!win?.buttons) return null;

  const maxIcon = win.maximized ? "win-restore" : "win-max";
  const maxTip = win.maximized ? "Restore window" : "Maximize window";

  return h_flex()
    .id("team-win-controls")
    .flex_none()
    .items_center()
    .gap(2)
    .on_mouse_down("right", (_e, evCx) => evCx.stop_propagation())
    .child(renderCaptionButton(t, "team-win-minimize", "win-min", "Minimize window", "window.minimize"))
    .child(renderCaptionButton(t, "team-win-maximize", maxIcon, maxTip, "window.maximize"))
    .child(renderCaptionButton(t, "team-win-close", "win-close", "Close window", "window.close", { isClose: true }));
}

export function renderPanelWindowHeader(_view, _cx, t, _state) {
  const viewId = String(shared(SHARED_KEYS.VIEW) || "board").trim();
  const title = PANEL_TITLES[viewId] || "Board";
  const captionBtns = renderWindowCaptionButtons(t);

  return h_flex()
    .id("team-panel-window-header")
    .size_full()
    .pl(12)
    .pr(captionBtns ? 4 : 12)
    .gap(8)
    .items_center()
    .bg(t.chrome)
    .border_b(1)
    .border_color(t.border)
    .text_color(t.muted)
    .text_size(11.5)
    .child(div().flex_1().min_w(0).truncate().font_medium().child(title))
    .when(Boolean(captionBtns), (el) => el.child(captionBtns));
}

export function renderSidebarTopHeader(view, _cx, t, rawState) {
  const state = rawState || projectOptimisticState(view?.client, view?.client?.snapshot?.() || {});
  const isDegraded = !state.hubOnline || !state.bdOnline;
  const win = window();
  const leftPad = win?.platform === "macos" && !win?.fullscreen ? 76 : 12;

  return renderSidebarHeader(view, t, state, {
    topPad: 0,
    leftPad,
    isDegraded,
    fillHeight: true,
  });
}
