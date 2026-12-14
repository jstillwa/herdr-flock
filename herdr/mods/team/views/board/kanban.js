// Kanban columns, bead cards, and workflow-chip renderers for the Board view.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import {
  beadProjectSlug,
  isBeadArchived,
  hasNeedsHumanLabel,
  hasNeedsYouLabel,
  hasFailedLabel,
  hasReviewLabel,
  isRunningStatus,
  resolveWaitsOnLabel,
  formatPriority,
  priorityColor,
  truncateText,
  machineDisplayLabel,
  findRunbookContextForEpic,
  computeRunbookPhaseProgress,
  renderRunbookProgressStrip,
} from "../helpers.js";
import { triggerArchiveDone } from "./toolbar.js";

export const DISPLAY_COLUMNS = [
  "Ready",
  "In Progress",
  "Awaiting merge",
  "Needs You",
  "Backlog / Blocked by deps",
  "Done",
];

const COLUMN_TOOLTIPS = {
  Ready: "Ready: open beads in bd ready (unblocked by dependencies, not in progress, and no stage label or active run).",
  "In Progress": "In Progress: beads with a live starting/running run (beats stage:review) or status in_progress without stage:review.",
  "Awaiting merge": "Awaiting merge: beads with stage:review (or legacy review) and no live starting/running run.",
  "Needs You": "Needs You: beads with status blocked, stage:needs-human or stage:failed (or legacy equivalents), or an active run in launch_stalled or exited_unreported.",
  "Backlog / Blocked by deps": "Backlog / Blocked by deps: open beads not in bd ready (waiting on dependencies or backlog).",
  Done: "Done: closed beads (shows up to 50 most recently updated).",
};

export function columnTooltip(col) {
  return COLUMN_TOOLTIPS[col] || col;
}

export function columnAccent(t, col) {
  if (col === "Needs You") return t.blocked;
  if (col === "Awaiting merge") return t.done;
  if (col === "In Progress") return t.working;
  if (col === "Ready") return t.accent;
  if (col === "Done") return t.ansi2 || t.done;
  return t.dim;
}

export function workflowChipsForBead(bead, activeRun, openQSet, blockedBeadSet, opts = {}) {
  const labels = Array.isArray(bead?.labels) ? bead.labels : [];
  const chips = [];
  if (blockedBeadSet.has(bead.id)) {
    chips.push({ key: "prompt", label: "Prompt", tone: "blocked" });
  }
  if (openQSet.has(bead.id) || hasNeedsHumanLabel(labels)) {
    chips.push({ key: "question", label: "Question", tone: "blocked" });
  }
  if (hasFailedLabel(labels) || activeRun?.status === "exited_unreported") {
    chips.push({ key: "failed", label: "Failed", tone: "blocked" });
  }
  if (activeRun?.status === "launch_stalled") {
    chips.push({ key: "stalled", label: "Stalled", tone: "blocked" });
  }
  const needsOperator = Boolean(
    blockedBeadSet.has(bead.id) ||
    openQSet.has(bead.id) ||
    hasNeedsYouLabel(labels) ||
    bead?.status === "blocked" ||
    activeRun?.status === "launch_stalled" ||
    activeRun?.status === "exited_unreported",
  );
  const liveRunning = Boolean(activeRun && isRunningStatus(activeRun.status));
  if (hasReviewLabel(labels) && bead?.status !== "closed") {
    if (needsOperator) {
      chips.push({
        key: "waits_on",
        label: "waits on: you",
        tone: "blocked",
        tooltip: "Bead has stage:review and also needs operator input",
      });
    } else if (!liveRunning) {
      const target = resolveWaitsOnLabel(opts?.latestRun || activeRun, opts);
      chips.push({
        key: "waits_on",
        label: `waits on: ${target}`,
        tone: "done",
        tooltip: target === "you" ? "Awaiting review by you" : `Awaiting merge by ${target}`,
      });
    }
  }
  if (isBeadArchived(bead)) {
    chips.push({ key: "archived", label: "Archived", tone: "dim" });
  }
  if (bead?.optimisticImporting) {
    chips.push({ key: "importing", label: "Importing...", tone: "accent" });
  }
  return chips;
}

export function renderWorkflowChip(t, id, chip) {
  const color = chip.tone === "blocked"
    ? t.blocked
    : (chip.tone === "done" ? t.done : (chip.tone === "dim" ? t.muted : t.accent));
  return div()
    .id(id)
    .px(5)
    .py(1)
    .rounded(4)
    .bg(chip.tone === "dim" ? t.raised : color + "22")
    .when(chip.tone === "dim", (el) => el.border_1().border_color(t.border))
    .when(Boolean(chip.tooltip), (el) => el.tooltip(chip.tooltip))
    .text_size(10)
    .font_semibold()
    .text_color(color)
    .child(chip.label);
}

export function renderBeadProjectBadge(t, id, projectSlug, opts = {}) {
  if (!projectSlug) return null;
  const { px = 5, py = 1, textSize = 10, flexNone = false } = opts || {};
  return div()
    .id(id)
    .px(px)
    .py(py)
    .when(flexNone, (el) => el.flex_none())
    .rounded(4)
    .bg(t.done + "1C")
    .border_1()
    .border_color(t.done + "45")
    .text_size(textSize)
    .font_medium()
    .text_color(t.done)
    .child(projectSlug);
}

export function renderBeadCard(
  t,
  bead,
  col,
  activeRun,
  liveTermAddr,
  openQSet,
  blockedBeadSet,
  {
    openBeadDetail,
    openBoardCardMenu,
    idCtx = null,
    latestRun = null,
    assignment = null,
    allTerms = null,
    runs = null,
    agentProfiles = null,
    state = null,
  },
) {
  const prioColor = priorityColor(t, bead.priority);
  const prioLabel = formatPriority(bead.priority);
  const rbCtx = bead?.issue_type === "epic" && state ? findRunbookContextForEpic(bead, state) : { runbookRun: null, runbook: null, slug: "" };
  const rbProgress = (rbCtx.slug || rbCtx.runbookRun)
    ? computeRunbookPhaseProgress(bead, state?.beads || [], rbCtx.runbookRun, rbCtx.runbook)
    : null;
  const waitRun = latestRun || (assignment?.lead_addr
    ? { lead_addr: assignment.lead_addr, terminal: assignment.terminal, agent: assignment.run_agent }
    : null);
  const chips = workflowChipsForBead(bead, activeRun, openQSet, blockedBeadSet, {
    latestRun: waitRun,
    idCtx,
    terms: allTerms,
    runs,
    agentProfiles,
  });
  const displayRun = activeRun || latestRun;
  const projectSlug = beadProjectSlug(bead);
  const assignee = assignment ? (assignment.owner || "") : (bead.assignee || displayRun?.agent || "");
  const effectiveMachine = assignment?.machine || displayRun?.machine || "";
  const isUnresolved = (assignment?.identity_state || displayRun?.identity_state) === "unresolved";
  const machine = isUnresolved
    ? "unresolved"
    : machineDisplayLabel(effectiveMachine, idCtx);

  return h_flex()
    .id(`board-card-${bead.id}`)
    .flex_none()
    .rounded(8)
    .border_1()
    .border_color(t.border)
    .bg(t.surface)
    .overflow_hidden()
    .tooltip(`Open ${bead.id} details (right-click for actions)`)
    .cursor_pointer()
    .hover((s) => s.bg(t.hover).border_color(t.accent))
    .on_mouse_down("right", (_e, evCx) => {
      evCx.stop_propagation();
      openBoardCardMenu(bead, liveTermAddr, col);
    })
    .on_click(() => openBeadDetail(bead.id))
    .child(div().w(4).flex_none().bg(prioColor))
    .child(
      v_flex()
        .flex_1()
        .min_w(0)
        .p(9)
        .gap(5)
        .child(
          h_flex()
            .gap(6)
            .items_center()
            .child(
              div()
                .px(5)
                .py(1)
                .rounded(4)
                .bg(prioColor + "22")
                .text_size(10)
                .font_semibold()
                .text_color(prioColor)
                .child(prioLabel),
            )
            .child(div().text_size(11).font_semibold().text_color(t.accent).child(bead.id))
            .when(Boolean(machine), (el) =>
              el.child(
                div()
                  .ml_auto()
                  .px(5)
                  .py(1)
                  .rounded(4)
                  .bg(t.raised)
                  .border_1()
                  .border_color(t.border)
                  .text_size(10)
                  .text_color(t.muted)
                  .child(machine),
              ),
            ),
        )
        .child(
          div()
            .text_size(12)
            .font_medium()
            .text_color(t.foreground)
            .child(truncateText(bead.title || bead.id, 72)),
        )
        .when(Boolean(assignee) || Boolean(projectSlug) || chips.length > 0, (el) =>
          el.child(
            h_flex()
              .flex_wrap()
              .gap(4)
              .items_center()
              .when(Boolean(projectSlug), (inner) =>
                inner.child(renderBeadProjectBadge(t, `board-card-${bead.id}-project`, projectSlug)),
              )
              .when(Boolean(assignee), (inner) =>
                inner.child(
                  div()
                    .px(5)
                    .py(1)
                    .rounded(4)
                    .bg(t.accent + "1E")
                    .text_size(10)
                    .font_medium()
                    .text_color(t.accent)
                    .child(assignee),
                ),
              )
              .children(
                chips.map((c) => renderWorkflowChip(t, `board-card-${bead.id}-chip-${c.key}`, c)),
              ),
          ),
        )
        .when(Boolean(rbProgress && rbProgress.stages.length > 0), (el) =>
          el.child(
            renderRunbookProgressStrip(t, `board-card-${bead.id}-rb-strip`, rbProgress.stages, { compact: true }),
          ),
        ),
    );
}

export function renderBoardKanban(view, t, state, ctx) {
  const {
    idCtx = null,
    filteredCols,
    filteredDoneTotal,
    runsByBead,
    latestRunsByBead = {},
    assignmentsByBead = {},
    allTerms = null,
    runs = null,
    agentProfiles = null,
    liveTermForBead,
    openQSet,
    blockedBeadSet,
    activeDoneIds,
    canArchiveDone,
    archiving,
    openBeadDetail,
    openBoardCardMenu,
  } = ctx;

  return h_flex()
    .id("board-columns-scroll")
    .flex_1()
    .min_h(0)
    .min_w(0)
    .p(12)
    .gap(10)
    .overflow_x_scrollbar()
    .children(
      DISPLAY_COLUMNS.map((col) => {
        const items = filteredCols[col] || [];
        const accent = columnAccent(t, col);
        return v_flex()
          .id(`board-col-${col}`)
          .flex_1()
          .min_w(195)
          .h_full()
          .min_h(0)
          .rounded(9)
          .border_1()
          .border_color(t.border)
          .bg(t.chrome)
          .child(
            h_flex()
              .id(`board-col-hdr-${col}`)
              .flex_none()
              .px(10)
              .py(8)
              .gap(6)
              .items_center()
              .border_b(1)
              .border_color(t.border)
              .tooltip(columnTooltip(col))
              .child(div().size(8).rounded(4).bg(accent))
              .child(div().flex_1().min_w(0).truncate().text_size(12).font_semibold().child(col))
              .when(col === "Done" && activeDoneIds.length > 0, (hdr) =>
                hdr.child(
                  div()
                    .id("board-btn-archive-done")
                    .px(6)
                    .py(2)
                    .flex_none()
                    .rounded(5)
                    .border_1()
                    .border_color(t.border)
                    .bg(t.raised)
                    .text_size(10)
                    .font_medium()
                    .text_color(canArchiveDone ? t.muted : t.dim)
                    .when(!canArchiveDone, (btn) =>
                      btn
                        .opacity(0.45)
                        .tooltip(!state.bdOnline ? "bd serve is unreachable" : "Archiving..."),
                    )
                    .when(canArchiveDone, (btn) =>
                      btn
                        .cursor_pointer()
                        .hover((s) => s.bg(t.hover).text_color(t.foreground).border_color(t.accent))
                        .tooltip(`Hide ${activeDoneIds.length} visible closed beads by adding the archived label`)
                        .on_click((_e, evCx) => triggerArchiveDone(view, evCx, activeDoneIds)),
                    )
                    .child(archiving ? "Archiving..." : `Archive done (${activeDoneIds.length})`),
                ),
              )
              .child(
                div()
                  .id(`board-col-badge-${col}`)
                  .px(6)
                  .py(1)
                  .rounded(8)
                  .bg(t.raised)
                  .text_size(10.5)
                  .font_semibold()
                  .text_color(t.muted)
                  .child(
                    col === "Done" && (filteredDoneTotal ?? items.length) > 50
                      ? "50+"
                      : String(items.length),
                  ),
              ),
          )
          .child(
            v_flex()
              .id(`board-col-list-${col}`)
              .flex_1()
              .min_h(0)
              .p(8)
              .gap(7)
              .overflow_y_scrollbar()
              .when(items.length === 0, (inner) =>
                inner.child(
                  div()
                    .p(10)
                    .text_size(11.5)
                    .text_color(t.dim)
                    .child("No tasks"),
                ),
              )
              .children(
                items.map((bead) =>
                  renderBeadCard(
                    t,
                    bead,
                    col,
                    runsByBead[bead.id] || null,
                    liveTermForBead(bead.id),
                    openQSet,
                    blockedBeadSet,
                    {
                      openBeadDetail,
                      openBoardCardMenu,
                      idCtx,
                      latestRun: latestRunsByBead[bead.id] || null,
                      assignment: assignmentsByBead[bead.id] || null,
                      allTerms,
                      runs,
                      agentProfiles,
                      state,
                    },
                  ),
                ),
              ),
          );
      }),
    );
}
