// Room header renderer and Shepherd session controls.

import { div, svg } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { agents, checking, focused, notify, run, terminals } from "herdr";
import { btn } from "../ui.js";
import { renderWindowCaptionButtons } from "../window_controls.js";
import { renderRoomTabsBar } from "./tabs.js";
import { resolveFleetIndexes } from "../helpers/fleet_indexes.js";
import {
  budgetToneColor,
  computeAgentBudget,
  openBeadDetail,
  iconPath,
  formatModelWithThinking,
  statusMeta,
  isShepherdTerminal,
  summonShepherd,
  isShepherdBusy,
  setShepherdBusy,
  truncateText,
} from "../helpers.js";
import { getRoomContext, getShepherdDisplayInfo, openRoomAgentContextMenu } from "./context.js";

export { getShepherdDisplayInfo };

export function stopShepherdSession(view, cx) {
  if (checking() || !cx || typeof cx.spawn !== "function" || !view?.client || isShepherdBusy(view)) {
    return;
  }
  setShepherdBusy(view, true);
  cx.notify();
  cx.spawn(async (asyncCx) => {
    try {
      const res = await view.client.runTeamCli(["shepherd", "stop", "--json"]);
      if (!res?.ok) {
        notify({
          level: "error",
          title: "Shepherd",
          body: res?.error || "Failed to stop Shepherd",
        });
      } else if (typeof view.bumpRefresh === "function") {
        view.bumpRefresh();
      }
    } catch (e) {
      notify({
        level: "error",
        title: "Shepherd",
        body: String(e?.message || e || "Failed to stop Shepherd"),
      });
    } finally {
      setShepherdBusy(view, false);
      asyncCx.notify();
    }
  });
}

function renderStatusPill(t, id, meta) {
  if (!meta) return null;
  return h_flex()
    .id(id)
    .flex_none()
    .px(6)
    .h(20)
    .gap(4)
    .items_center()
    .rounded(5)
    .bg(meta.color + "22")
    .text_size(10.5)
    .font_semibold()
    .text_color(meta.color)
    .when(Boolean(meta.activitySummary), (s) => s.tooltip(meta.activitySummary))
    .when(meta.key === "working" || meta.key === "subagents", (s) => s.child(svg(iconPath("spinner")).size(10).text_color(meta.color).spin(900)))
    .child(meta.label);
}

function renderMachineChip(t, machine) {
  return h_flex()
    .flex_none()
    .px(6)
    .h(20)
    .gap(4)
    .items_center()
    .rounded(5)
    .bg(t.raised)
    .border_1()
    .border_color(t.border)
    .text_size(10.5)
    .text_color(t.muted)
    .child(svg(iconPath("server")).size(10).flex_none().text_color(t.muted))
    .child(machine);
}

function renderShepherdRoomHeaderRow(t, ctx, meta, shepRuntimePill) {
  return h_flex()
    .flex_1()
    .min_w(0)
    .overflow_hidden()
    .gap(7)
    .items_center()
    .child(div().flex_none().font_semibold().text_size(13).child("Shepherd"))
    .child(
      div()
        .id("rm-shepherd-badge")
        .flex_none()
        .px(6)
        .py(2)
        .rounded(5)
        .bg(t.accent + "22")
        .text_size(10.5)
        .font_semibold()
        .text_color(t.accent)
        .child("Flock Assistant"),
    )
    .child(renderMachineChip(t, ctx.machine))
    .when(Boolean(shepRuntimePill), (inner) =>
      inner.child(
        div()
          .id("rm-shepherd-runtime-pill")
          .flex_none()
          .px(6)
          .py(2)
          .rounded(5)
          .bg(t.surface)
          .border_1()
          .border_color(t.border)
          .text_size(10.5)
          .text_color(t.muted)
          .child(shepRuntimePill),
      ),
    )
    .when(Boolean(meta), (inner) => inner.child(renderStatusPill(t, "rm-shepherd-status-pill", meta)));
}

function renderAgentRoomHeaderRow(t, ctx, meta, mh, budget, budgetTone, budgetChipLabel, beadId, beadTitle) {
  return h_flex()
    .flex_1()
    .min_w(0)
    .overflow_hidden()
    .gap(7)
    .items_center()
    .child(div().flex_none().font_semibold().text_size(13).child(ctx.displayName))
    .child(renderMachineChip(t, ctx.machine))
    .child(
      div()
        .flex_none()
        .max_w(160)
        .truncate()
        .px(6)
        .py(2)
        .rounded(5)
        .bg(t.accent + "22")
        .text_size(10.5)
        .font_medium()
        .text_color(t.accent)
        .child(ctx.role),
    )
    .when(Boolean(ctx.project), (inner) =>
      inner.child(
        div()
          .id("room-hdr-project-chip")
          .flex_none()
          .px(6)
          .py(2)
          .rounded(5)
          .bg(t.done + "20")
          .text_size(10.5)
          .font_medium()
          .text_color(t.done)
          .child(ctx.project),
      ),
    )
    .when(Boolean(mh), (inner) =>
      inner.child(div().flex_none().text_size(11).text_color(t.dim).child(mh)),
    )
    .when(Boolean(meta), (inner) => inner.child(renderStatusPill(t, "room-hdr-status-pill", meta)))
    .when(Boolean(budgetChipLabel), (inner) =>
      inner.child(
        div()
          .id("room-hdr-budget-chip")
          .flex_none()
          .px(6)
          .py(2)
          .rounded(5)
          .border_1()
          .border_color(budget.level !== "ok" ? `${budgetTone}66` : t.border)
          .bg(budget.level !== "ok" ? `${budgetTone}1E` : t.surface)
          .text_size(10.5)
          .when(budget.level !== "ok", (el) => el.font_semibold())
          .text_color(budget.level !== "ok" ? budgetTone : t.muted)
          .tooltip(budget.tooltip)
          .child(budgetChipLabel),
      ),
    )
    .when(Boolean(beadId), (inner) =>
      inner.child(
        h_flex()
          .id("room-hdr-bead-chip")
          .min_w(0)
          .h(22)
          .px(8)
          .gap(5)
          .items_center()
          .rounded(6)
          .border_1()
          .border_color(t.border)
          .bg(t.surface)
          .text_size(11)
          .tooltip(beadTitle ? `Open bead ${beadId}: ${beadTitle}` : `Open bead ${beadId}`)
          .cursor_pointer()
          .hover((s) => s.bg(t.hover).border_color(t.accent))
          .on_mouse_down("left", (_e, evCx) => evCx.stop_propagation())
          .on_click(() => openBeadDetail(beadId))
          .child(div().flex_none().font_semibold().text_color(t.accent).child(beadId))
          .when(Boolean(beadTitle), (b) =>
            b.child(div().min_w(0).truncate().text_color(t.muted).child(truncateText(beadTitle, 42))),
          ),
      ),
    );
}

export function renderRoomHeader(view, _cx, t, state) {
  const liveAgents = agents() || [];
  const allTerms = terminals() || [];
  const focusedInfo = focused();
  const fleetIndexes = resolveFleetIndexes(view, state, liveAgents, allTerms, focusedInfo);
  const ctx = getRoomContext(state, view, { liveAgents, allTerms, focusedInfo, fleetIndexes });
  const isShepherd = Boolean(ctx && isShepherdTerminal(ctx));
  const shepherdBusy = isShepherdBusy(view);
  const shepInfo = isShepherd ? getShepherdDisplayInfo(state, ctx) : null;
  const meta = ctx ? statusMeta(t, ctx.oscStatus, ctx.runStatus, ctx.statusExtra || {}) : null;
  const mh = ctx ? [formatModelWithThinking(ctx.model, ctx.thinking), ctx.harness].filter(Boolean).join(" / ") : "";
  const shepRuntimePill = shepInfo
    ? [shepInfo.harness, formatModelWithThinking(shepInfo.model, shepInfo.thinking)].filter(Boolean).join(" / ")
    : "";
  const beadId = ctx?.beadId || "";
  const beadTitle = ctx?.bead?.title || "";
  const budget = ctx && !isShepherd ? (ctx.budget || computeAgentBudget(ctx, { state })) : null;
  const budgetTone = budget ? budgetToneColor(t, budget.level) : t.muted;
  const budgetChipLabel = budget && budget.hasData
    ? (budget.level !== "ok"
      ? [budget.compactText, budget.shortSuggestion].filter(Boolean).join(" \u00b7 ")
      : budget.compactText)
    : "";

  const drawerToggleBtn = btn(t, "room-hdr-drawer", "Drawer", {
    icon: "drawer",
    h: 26,
    px: 8,
    stopMouseDown: true,
    tooltip: "Toggle room drawer",
    onClick: () => run("layout.toggle", { id: "room-drawer" }),
  });
  const captionBtns = renderWindowCaptionButtons(t);

  if (!ctx) {
    return v_flex()
      .id("team-room-header")
      .size_full()
      .min_h(0)
      .justify_start()
      .bg(t.chrome)
      .border_b(1)
      .border_color(t.border)
      .text_color(t.foreground)
      .text_size(12)
      .child(
        h_flex()
          .id("team-room-header-top")
          .flex_none()
          .h(44)
          .w_full()
          .pl(12)
          .pr(captionBtns ? 4 : 12)
          .gap(8)
          .items_center()
          .child(div().flex_1().text_color(t.dim).child("No agent focused. Pick an agent from the sidebar or spawn one."))
          .child(drawerToggleBtn)
          .when(Boolean(captionBtns), (el) => el.child(captionBtns)),
      );
  }

  const topRow = h_flex()
    .id("team-room-header-top")
    .flex_1()
    .min_h(0)
    .pl(12)
    .pr(captionBtns ? 4 : 12)
    .gap(8)
    .items_center()
    .when(isShepherd, (el) =>
      el
        .child(renderShepherdRoomHeaderRow(t, ctx, meta, shepRuntimePill))
        .child(
          btn(t, "rm-shepherd-restart", shepherdBusy ? "Working..." : "Restart", {
            icon: "refresh",
            disabled: shepherdBusy,
            h: 26,
            px: 8,
            stopMouseDown: true,
            tooltip: "Restart Shepherd session",
            onClick: (_e, evCx) => summonShepherd(view, evCx, { restart: true }),
          }),
        )
        .child(
          btn(t, "rm-shepherd-stop", "Stop", {
            icon: "stop",
            disabled: shepherdBusy,
            h: 26,
            px: 8,
            stopMouseDown: true,
            tooltip: "Stop Shepherd session",
            onClick: (_e, evCx) => stopShepherdSession(view, evCx),
          }),
        )
        .child(drawerToggleBtn)
        .when(Boolean(captionBtns), (inner) => inner.child(captionBtns)),
    )
    .when(!isShepherd, (el) =>
      el
        .child(renderAgentRoomHeaderRow(t, ctx, meta, mh, budget, budgetTone, budgetChipLabel, beadId, beadTitle))
        .child(drawerToggleBtn)
        .when(Boolean(captionBtns), (inner) => inner.child(captionBtns)),
    );

  return v_flex()
    .id("team-room-header")
    .size_full()
    .min_h(0)
    .bg(t.chrome)
    .border_b(1)
    .border_color(t.border)
    .text_color(t.foreground)
    .text_size(12)
    .when(Boolean(ctx && !isShepherd), (el) =>
      el.on_mouse_down("right", (_e, evCx) => openRoomAgentContextMenu(view, ctx, state, evCx)),
    )
    .child(topRow)
    .child(renderRoomTabsBar(view, t, state, ctx, { allTerms, focusedInfo, fleetIndexes }));
}
