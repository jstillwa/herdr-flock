// Shepherd assistant drawer pane for Room view.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { btn } from "../ui.js";
import { statusMeta, summonShepherd, isShepherdBusy } from "../helpers.js";
import { getActiveProjectFilter, getShepherdDisplayInfo, openConfigView } from "./context.js";

export function renderShepherdDrawerPane(view, t, state, ctx) {
  const activeProject = getActiveProjectFilter();
  const shepInfo = getShepherdDisplayInfo(state, ctx);
  const shepMeta = statusMeta(t, ctx.oscStatus, ctx.runStatus, ctx.statusExtra || {});
  const shepherdBusy = isShepherdBusy(view);
  const profileCount = (state.agentProfiles || []).length;
  const teamCount = (state.teams || []).length;
  const openBeadCount = (state.beads || []).filter((b) => b?.status !== "closed").length;

  const shepherdWorkflowCard = (id, title, desc, workflow, project = "") =>
    v_flex()
      .id(id)
      .flex_none()
      .p(10)
      .gap(4)
      .rounded(8)
      .border_1()
      .border_color(t.border)
      .bg(t.surface)
      .tooltip(`Start /grill-me workflow: ${title}`)
      .when(shepherdBusy, (el) => el.opacity(0.45))
      .when(!shepherdBusy, (el) =>
        el
          .cursor_pointer()
          .hover((s) => s.bg(t.hover).border_color(t.accent))
          .on_click((_e, evCx) => summonShepherd(view, evCx, { workflow, project })),
      )
      .child(
        h_flex()
          .justify_between()
          .items_center()
          .child(div().text_size(12).font_semibold().text_color(t.foreground).child(title))
          .child(div().text_size(10.5).text_color(t.accent).child("/grill-me")),
      )
      .child(div().text_size(11).text_color(t.muted).child(desc));

  return v_flex()
    .id("room-drawer-shepherd-pane")
    .flex_1()
    .min_h(0)
    .p(12)
    .gap(12)
    .overflow_y_scrollbar()
    .child(
      v_flex()
        .id("room-drawer-shepherd-status")
        .p(10)
        .gap(8)
        .rounded(8)
        .bg(t.background)
        .border_1()
        .border_color(t.border)
        .child(
          h_flex()
            .gap(6)
            .items_center()
            .child(div().flex_1().text_size(12.5).font_semibold().child("Shepherd Session"))
            .when(Boolean(shepMeta), (inner) =>
              inner.child(
                div()
                  .px(6)
                  .py(2)
                  .rounded(4)
                  .bg(shepMeta.color + "22")
                  .text_size(10)
                  .font_semibold()
                  .text_color(shepMeta.color)
                  .child(shepMeta.label),
              ),
            ),
        )
        .child(div().text_size(11).text_color(t.muted).child(`terminal_addr: ${ctx.address}`))
        .child(
          v_flex()
            .gap(3)
            .text_size(11)
            .text_color(t.muted)
            .child(`harness: ${shepInfo.harness}`)
            .child(`model: ${shepInfo.model}`)
            .child(`thinking: ${shepInfo.thinking || "default"}`)
            .child(`machine: ${shepInfo.machine || "default"}`)
            .child(`bypass_permissions: ${shepInfo.bypassPermissions ? "on" : "off"}`),
        )
        .child(
          h_flex().pt(2).child(
            btn(t, "rm-shepherd-configure", "Configure Shepherd", {
              h: 28,
              px: 10,
              rounded: 7,
              tooltip: "Open Config panel to edit Shepherd settings",
              onClick: () => openConfigView(),
            }),
          ),
        ),
    )
    .child(
      v_flex()
        .id("room-drawer-shepherd-snapshot")
        .p(10)
        .gap(6)
        .rounded(8)
        .bg(t.surface)
        .border_1()
        .border_color(t.border)
        .child(div().text_size(10.5).font_semibold().text_color(t.dim).child("LIVE FLOCK SNAPSHOT"))
        .child(
          h_flex()
            .flex_wrap()
            .gap(6)
            .child(div().px(7).py(3).rounded(5).bg(t.background).border_1().border_color(t.border).text_size(11).child(`${profileCount} agent profiles`))
            .child(div().px(7).py(3).rounded(5).bg(t.background).border_1().border_color(t.border).text_size(11).child(`${teamCount} team presets`))
            .child(div().px(7).py(3).rounded(5).bg(t.background).border_1().border_color(t.border).text_size(11).child(`${openBeadCount} open beads`)),
        ),
    )
    .child(
      v_flex()
        .id("room-drawer-shepherd-workflows")
        .gap(6)
        .child(div().text_size(10.5).font_semibold().text_color(t.dim).child("QUICK /GRILL-ME WORKFLOWS"))
        .child(
          shepherdWorkflowCard(
            "rm-shepherd-drawer-team",
            "Design a Team",
            "Interview & generate a new team preset and member profiles.",
            "team",
          ),
        )
        .child(
          shepherdWorkflowCard(
            "rm-shepherd-drawer-agent",
            "Design Agent / Temp",
            "Clarify & create a reusable agent profile or ephemeral temp.",
            "agent",
          ),
        )
        .child(
          shepherdWorkflowCard(
            "rm-shepherd-drawer-beads",
            "Plan & Add Beads",
            activeProject
              ? `Scope an epic, child beads, and dependencies for ${activeProject}.`
              : "Scope a project epic, child beads, and dependency ordering.",
            "beads",
            activeProject,
          ),
        ),
    );
}
