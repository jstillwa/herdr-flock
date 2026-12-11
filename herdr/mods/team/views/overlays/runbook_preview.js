// Dry-run preview and launch progress components for Runbook Launch overlay.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { fieldLabel } from "../ui.js";
import { iconPath, renderRunbookProgressStrip } from "../helpers.js";

function renderDryRunBeadDag(t, previewBeads) {
  return v_flex()
    .gap(3)
    .child(div().text_size(10.5).font_semibold().text_color(t.muted).child(`Bead DAG (${previewBeads.length}):`))
    .children(
      previewBeads.map((b) =>
        h_flex()
          .id(`ov-rb-prev-bead-${b.id}`)
          .gap(6)
          .items_center()
          .text_size(10.5)
          .child(div().px(4).py(1).rounded(3).bg(t.raised).text_color(t.dim).child(b.phase || "-"))
          .child(div().flex_1().min_w(0).truncate().text_color(t.foreground).child(b.title))
          .when(Boolean(b.agent), (row) => row.child(div().text_color(t.accent).child(b.agent)))
          .child(
            div()
              .text_color(b.ready_initially ? t.done : t.muted)
              .child(b.ready_initially ? "ready" : `after ${b.depends_on.join(", ")}`),
          ),
      ),
    );
}

export function renderDryRunPreviewBox(t, ov, preview) {
  if (ov.previewBusy && !preview) {
    return h_flex()
      .id("ov-rb-preview-loading").p(10).gap(7).items_center().rounded(7).bg(t.surface).border_1().border_color(t.border)
      .text_size(11.5).text_color(t.muted)
      .child(svg(iconPath("spinner")).size(12).flex_none().text_color(t.working).spin(900))
      .child("Computing dry-run preview...");
  }
  if (!preview) return null;
  const phases = Array.isArray(preview.phases) ? preview.phases : [];
  const previewStages = phases.map((p) => {
    const pBeads = (preview.beads || []).filter((b) => b.phase === p.id);
    return { id: p.id, label: p.label, total: pBeads.length, done: 0, active: 0, blocked: 0, status: "pending" };
  });
  const gates = Array.isArray(preview.gates) ? preview.gates : [];
  const criteria = Array.isArray(preview.exit_criteria) ? preview.exit_criteria : [];
  const slots = preview.slots || {};
  const wt = preview.worktrees || {};
  const team = preview.team || {};
  const agents = Array.isArray(preview.agents) ? preview.agents : [];
  const machinesList = Array.isArray(preview.machines) ? preview.machines : [];
  const warnings = Array.isArray(preview.warnings) ? preview.warnings : [];
  const blockers = Array.isArray(preview.blockers) ? preview.blockers : [];

  return v_flex()
    .id("ov-rb-preview-box")
    .p(10)
    .gap(7)
    .rounded(7)
    .bg(t.surface)
    .border_1()
    .border_color(blockers.length > 0 ? t.blocked : t.border)
    .child(
      h_flex()
        .justify_between()
        .items_center()
        .child(fieldLabel(t, "DRY-RUN PREVIEW", { size: 11 }))
        .when(ov.previewBusy, (el) => el.child(div().text_size(10.5).text_color(t.muted).child("Updating..."))),
    )
    .when(previewStages.length > 0, (el) => el.child(renderRunbookProgressStrip(t, "ov-rb-preview-phases", previewStages)))
    .child(
      h_flex()
        .flex_wrap()
        .gap(6)
        .items_center()
        .child(
          div()
            .id("ov-rb-prev-team")
            .px(6)
            .py(2)
            .rounded(4)
            .bg(t.raised)
            .text_size(10.5)
            .text_color(team.found ? t.foreground : t.blocked)
            .child(`Team: ${team.slug || "-"} (${team.member_count ?? 0} members)`),
        )
        .child(
          div()
            .id("ov-rb-prev-slots")
            .px(6)
            .py(2)
            .rounded(4)
            .bg(t.raised)
            .text_size(10.5)
            .text_color(t.foreground)
            .child(`Slots: ${slots.available_slots ?? 0}/${slots.effective_max_concurrent_runs ?? 0} free (ready ${slots.initial_ready_count ?? 0}, queue ${slots.will_queue_count ?? 0})`),
        )
        .child(
          div()
            .id("ov-rb-prev-wt")
            .px(6)
            .py(2)
            .rounded(4)
            .bg(t.raised)
            .text_size(10.5)
            .text_color(t.foreground)
            .child(`Worktrees: ${wt.enabled ? `${wt.estimated_count ?? 0} planned` : "off"} -> ${wt.merge_into || "main"}`),
        ),
    )
    .when(agents.length > 0, (el) =>
      el.child(
        div()
          .id("ov-rb-prev-agents")
          .text_size(10.5)
          .text_color(t.muted)
          .child(`Agents: ${agents.map((a) => `${a.slug}${a.found ? ` (${a.harness}/${a.model})` : " (missing)"}`).join(", ")}`),
      ),
    )
    .when(machinesList.length > 0, (el) =>
      el.child(
        div()
          .id("ov-rb-prev-machines")
          .text_size(10.5)
          .text_color(t.muted)
          .child(`Machines: ${machinesList.map((m) => `${m.machine} (${m.status})`).join(", ")}`),
      ),
    )
    .when(gates.length > 0, (el) =>
      el.child(
        h_flex()
          .flex_wrap()
          .gap(4)
          .items_center()
          .child(div().text_size(10.5).text_color(t.muted).child("Gates:"))
          .children(
            gates.map((g, idx) =>
              div()
                .id(`ov-rb-prev-gate-${idx}`)
                .px(5)
                .py(1)
                .rounded(4)
                .bg(t.accent + "1E")
                .text_size(10)
                .text_color(t.accent)
                .child(g.name || g.kind),
            ),
          ),
      ),
    )
    .when(criteria.length > 0, (el) =>
      el.child(
        v_flex()
          .gap(2)
          .child(div().text_size(10.5).font_semibold().text_color(t.muted).child("Exit criteria:"))
          .children(criteria.map((c) => div().text_size(10.5).text_color(t.muted).child(`- ${c}`))),
      ),
    )
    .child(renderDryRunBeadDag(t, preview.beads || []))
    .children(blockers.map((blk) => div().text_size(11).text_color(t.blocked).child(`Blocker: ${blk}`)))
    .children(warnings.map((w) => div().text_size(11).text_color(t.working).child(`Warning: ${w}`)));
}

export function renderRunbookLaunchSteps(t, ov) {
  const step = ov?.launchStep;
  if (!ov?.busy || !step) return null;
  const idx = Number(step.index) || 1;
  const labels = ["Create DAG", "Start & Sync", "Done"];
  return v_flex()
    .id("ov-rb-launch-steps")
    .flex_none()
    .p(9)
    .gap(6)
    .rounded(7)
    .border_1()
    .border_color(t.accent + "55")
    .bg(t.accent + "14")
    .child(
      h_flex()
        .gap(7)
        .items_center()
        .child(svg(iconPath("spinner")).size(12).flex_none().text_color(t.working).spin(900))
        .child(
          div()
            .flex_1()
            .min_w(0)
            .text_size(11.5)
            .font_semibold()
            .text_color(t.foreground)
            .child(`Step ${idx}/${step.total || 3}: ${step.label || "Launching..."}`),
        ),
    )
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .children(
          labels.map((lbl, i) => {
            const stepNum = i + 1;
            const done = idx > stepNum;
            const active = idx === stepNum;
            const col = done ? t.done : (active ? t.working : t.dim);
            return h_flex()
              .id(`ov-rb-launch-step-pill-${stepNum}`)
              .px(6)
              .py(2)
              .items_center()
              .rounded(4)
              .bg(active ? t.working + "22" : (done ? t.done + "18" : t.raised))
              .border_1()
              .border_color(active ? t.working + "55" : (done ? t.done + "45" : t.border))
              .text_size(10)
              .font_semibold()
              .text_color(col)
              .child(`${stepNum}. ${lbl}`);
          }),
        ),
    );
}
