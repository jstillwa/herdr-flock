// List-mode table/row renderer for the Board view.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { beadProjectSlug, formatPriority, priorityColor, machineDisplayLabel } from "../helpers.js";
import { columnAccent, workflowChipsForBead, renderWorkflowChip, renderBeadProjectBadge } from "./kanban.js";

export const LIST_PRIORITY_COLUMNS = [
  "Needs You",
  "Awaiting merge",
  "In Progress",
  "Ready",
  "Backlog / Blocked by deps",
  "Done",
];

function renderBoardListRow(t, col, bead, ctx) {
  const { idCtx = null, runsByBead, latestRunsByBead = {}, assignmentsByBead = {}, allTerms = null, runs = null, agentProfiles = null, liveTermForBead, openQSet, blockedBeadSet, openBeadDetail, openBoardCardMenu } = ctx;
  const run = runsByBead[bead.id] || null;
  const latestRun = latestRunsByBead[bead.id] || null;
  const assignment = assignmentsByBead[bead.id] || null;
  const displayRun = run || latestRun;
  const liveTermAddr = liveTermForBead(bead.id);
  const prioColor = priorityColor(t, bead.priority);
  const colColor = columnAccent(t, col);
  const waitRun = latestRun || (assignment?.lead_addr ? { lead_addr: assignment.lead_addr, terminal: assignment.terminal, agent: assignment.run_agent } : null);
  const chips = workflowChipsForBead(bead, run, openQSet, blockedBeadSet, { latestRun: waitRun, idCtx, terms: allTerms, runs, agentProfiles });
  const projectSlug = beadProjectSlug(bead);
  const ownerName = assignment ? (assignment.owner || "") : (bead.assignee || displayRun?.agent || "");
  const machineRaw = assignment?.machine || displayRun?.machine || "";
  const isUnresolved = (assignment?.identity_state || displayRun?.identity_state) === "unresolved";
  return h_flex()
    .id(`board-list-row-${bead.id}`)
    .flex_none().px(10).py(8).gap(10).items_center()
    .rounded(8).border_1().border_color(t.border).bg(t.surface)
    .tooltip(`Open ${bead.id} details (right-click for actions)`)
    .cursor_pointer().hover((s) => s.bg(t.hover).border_color(t.accent))
    .on_mouse_down("right", (_e, evCx) => { evCx.stop_propagation(); openBoardCardMenu(bead, liveTermAddr, col); })
    .on_click(() => openBeadDetail(bead.id))
    .child(div().w(4).h(22).flex_none().rounded(2).bg(prioColor))
    .child(div().w(28).flex_none().text_size(11).font_semibold().text_color(prioColor).child(formatPriority(bead.priority)))
    .child(div().w(92).flex_none().truncate().text_size(11.5).font_semibold().text_color(t.accent).child(bead.id))
    .child(div().w(116).flex_none().px(6).py(2).rounded(5).bg(colColor + "20").text_size(10.5).font_semibold().text_color(colColor).truncate().child(col))
    .child(div().flex_1().min_w(0).truncate().text_size(12).text_color(t.foreground).child(bead.title || bead.id))
    .children(chips.map((c) => renderWorkflowChip(t, `board-list-${bead.id}-chip-${c.key}`, c)))
    .when(Boolean(projectSlug), (inner) =>
      inner.child(renderBeadProjectBadge(t, `board-list-${bead.id}-project`, projectSlug, { px: 6, py: 2, textSize: 10.5, flexNone: true })),
    )
    .when(Boolean(ownerName), (inner) =>
      inner.child(div().px(6).py(2).flex_none().rounded(4).bg(t.accent + "1E").text_size(10.5).text_color(t.accent).child(ownerName)),
    )
    .when(Boolean(machineRaw) || isUnresolved, (inner) =>
      inner.child(
        div().px(6).py(2).flex_none().rounded(4).bg(t.raised).border_1().border_color(t.border)
          .text_size(10.5).text_color(isUnresolved ? t.working : t.muted)
          .child(isUnresolved ? "unresolved" : machineDisplayLabel(machineRaw, idCtx)),
      ),
    )
    .child(
      div().id(`board-list-open-${bead.id}`).px(8).py(3).flex_none().rounded(5)
        .bg(t.raised).border_1().border_color(t.border).text_size(11).text_color(t.foreground).child("Open"),
    );
}

export function renderBoardList(t, ctx) {
  const { filteredCols } = ctx;
  const listRows = [];
  for (const col of LIST_PRIORITY_COLUMNS) {
    for (const bead of filteredCols[col] || []) {
      listRows.push({ col, bead });
    }
  }

  return v_flex()
    .id("board-list-scroll")
    .flex_1()
    .min_h(0)
    .p(14)
    .gap(6)
    .overflow_y_scrollbar()
    .when(listRows.length === 0, (inner) =>
      inner.child(
        div()
          .p(16)
          .rounded(8)
          .bg(t.surface)
          .border_1()
          .border_color(t.border)
          .text_size(12)
          .text_color(t.dim)
          .child("No tasks match the current filter."),
      ),
    )
    .children(listRows.map(({ col, bead }) => renderBoardListRow(t, col, bead, ctx)));
}
