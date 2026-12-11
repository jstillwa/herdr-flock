// Stepped progress and preview/result list renderers for the Import from Jira dialog.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { formatPriority, iconPath, priorityColor, truncateText } from "../helpers.js";

export function getWouldCreateItems(preview) {
  const items = Array.isArray(preview?.items) ? preview.items : [];
  return items.filter((it) => it && it.action === "would_create");
}

export function renderSteppedProgressBar(t, ov) {
  const hasApplied = Boolean(ov.applyResult);
  const hasPreview = Boolean(ov.preview) && !hasApplied;
  const steps = [
    {
      id: "preview",
      label: "1. Query & Preview",
      state: ov.previewBusy ? "active" : (hasPreview || hasApplied ? "done" : "current"),
    },
    {
      id: "import",
      label: "2. Import",
      state: ov.importBusy ? "active" : (hasApplied ? "done" : (hasPreview ? "current" : "pending")),
    },
    {
      id: "done",
      label: "3. Created",
      state: hasApplied ? "done" : "pending",
    },
  ];

  const isBusy = Boolean(ov.previewBusy || ov.importBusy);
  const progressText = ov.previewBusy
    ? "Step 1/2: Querying Jira via twg (dry-run; remote hc exec may take several seconds)..."
    : `Step 2/2: Creating ${getWouldCreateItems(ov.preview).length} bead(s) in Dolt (safe to close while running)...`;

  return v_flex()
    .id("ov-jira-steps")
    .flex_none()
    .gap(6)
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .children(
          steps.map((st) => {
            const isActive = st.state === "active";
            const isDone = st.state === "done";
            const isCurrent = st.state === "current";
            const tone = isActive ? t.working : (isDone ? t.done : (isCurrent ? t.accent : t.dim));
            const bg = isActive || isDone || isCurrent ? `${tone}18` : t.surface;
            return h_flex()
              .id(`ov-jira-step-${st.id}`)
              .flex_1()
              .min_w(0)
              .px(8)
              .py(5)
              .gap(5)
              .items_center()
              .rounded(6)
              .border_1()
              .border_color(isActive || isCurrent || isDone ? `${tone}55` : t.border)
              .bg(bg)
              .when(isActive, (el) =>
                el.child(svg(iconPath("spinner")).size(11).flex_none().text_color(tone).spin(900)),
              )
              .when(isDone, (el) =>
                el.child(svg(iconPath("check")).size(11).flex_none().text_color(tone)),
              )
              .child(
                div()
                  .truncate()
                  .text_size(11)
                  .font_semibold()
                  .text_color(tone)
                  .child(st.label),
              );
          }),
        ),
    )
    .when(isBusy, (el) =>
      el.child(
        h_flex()
          .id("ov-jira-progress")
          .px(9)
          .py(6)
          .gap(7)
          .items_center()
          .rounded(6)
          .border_1()
          .border_color(`${t.working}55`)
          .bg(`${t.working}14`)
          .child(svg(iconPath("spinner")).size(12).flex_none().text_color(t.working).spin(900))
          .child(
            div()
              .flex_1()
              .min_w(0)
              .text_size(11)
              .text_color(t.foreground)
              .child(progressText),
          ),
      ),
    );
}

function renderIssueRow(t, item, idx) {
  const key = String(item?.key || `ITEM-${idx}`);
  const title = String(item?.title || key);
  const issueType = String(item?.issue_type || "task");
  const hasPrio = item?.priority !== null && item?.priority !== undefined;
  const prioLabel = hasPrio ? formatPriority(item.priority) : "P-";
  const prioCol = hasPrio ? priorityColor(t, item.priority) : t.dim;
  const action = String(item?.action || "");

  let badgeLabel = "will create";
  let badgeTone = t.accent;
  if (action === "skipped") {
    const existingId = item?.existing_bead_id || item?.bead_id || "";
    badgeLabel = existingId ? `skip (already bead ${existingId})` : "skip (duplicate)";
    badgeTone = t.muted;
  } else if (action === "created") {
    const newId = item?.bead_id || "";
    badgeLabel = newId ? `created ${newId}` : "created";
    badgeTone = t.done;
  }

  return h_flex()
    .id(`ov-jira-item-${idx}`)
    .flex_none()
    .px(9)
    .py(6)
    .gap(7)
    .items_center()
    .rounded(6)
    .border_1()
    .border_color(action === "created" ? `${t.done}50` : t.border)
    .bg(action === "skipped" ? t.raised : t.surface)
    .child(
      div()
        .flex_none()
        .px(5)
        .py(1)
        .rounded(4)
        .bg(`${prioCol}22`)
        .text_size(10)
        .font_semibold()
        .text_color(prioCol)
        .child(prioLabel),
    )
    .child(
      div()
        .flex_none()
        .px(5)
        .py(1)
        .rounded(4)
        .bg(t.raised)
        .border_1()
        .border_color(t.border)
        .text_size(10)
        .font_medium()
        .text_color(t.muted)
        .child(issueType),
    )
    .child(
      div()
        .flex_none()
        .text_size(11.5)
        .font_semibold()
        .text_color(t.accent)
        .child(key),
    )
    .child(
      div()
        .flex_1()
        .min_w(0)
        .truncate()
        .text_size(11.5)
        .text_color(action === "skipped" ? t.muted : t.foreground)
        .child(truncateText(title, 64)),
    )
    .child(
      div()
        .id(`ov-jira-item-status-${idx}`)
        .flex_none()
        .px(6)
        .py(2)
        .rounded(4)
        .bg(action === "skipped" ? t.background : `${badgeTone}1E`)
        .border_1()
        .border_color(action === "skipped" ? t.border : `${badgeTone}45`)
        .text_size(10.5)
        .font_semibold()
        .text_color(badgeTone)
        .child(badgeLabel),
    );
}

export function renderResultsSection(t, ov) {
  const result = ov.applyResult || ov.preview;
  if (!result) {
    return div()
      .id("ov-jira-empty-hint")
      .flex_none()
      .p(10)
      .rounded(7)
      .border_1()
      .border_color(t.border)
      .bg(t.surface)
      .text_size(11.5)
      .text_color(t.muted)
      .child(
        "Enter a Jira key (e.g. PROJ-123) or JQL query and click Preview to inspect issue mappings and duplicate checks before creating beads.",
      );
  }

  const items = Array.isArray(result.items) ? result.items : [];
  const fetched = Number(result.fetched ?? items.length);
  const skipped = Number(
    result.skipped_count ?? items.filter((it) => it?.action === "skipped").length,
  );
  const created = Number(
    result.created_count ?? items.filter((it) => it?.action === "created").length,
  );
  const wouldCreate = Number(
    result.would_create_count ?? getWouldCreateItems(result).length,
  );
  const runner = String(result.runner || "").trim();
  const isApplied = Boolean(ov.applyResult) || result.dry_run === false;

  const summaryText = isApplied
    ? `${fetched} fetched: ${created} created, ${skipped} skipped`
    : `${fetched} fetched: ${wouldCreate} will create, ${skipped} skipped`;

  return v_flex()
    .id("ov-jira-results")
    .flex_none()
    .gap(6)
    .child(
      h_flex()
        .id("ov-jira-summary")
        .px(9)
        .py(6)
        .gap(8)
        .items_center()
        .justify_between()
        .rounded(6)
        .bg(t.raised)
        .border_1()
        .border_color(t.border)
        .child(
          div()
            .text_size(11.5)
            .font_semibold()
            .text_color(t.foreground)
            .child(summaryText),
        )
        .when(Boolean(runner), (el) =>
          el.child(
            div()
              .px(6)
              .py(1)
              .rounded(4)
              .bg(t.surface)
              .border_1()
              .border_color(t.border)
              .text_size(10)
              .text_color(t.muted)
              .child(`runner: ${runner}`),
          ),
        ),
    )
    .when(items.length === 0, (el) =>
      el.child(
        div()
          .id("ov-jira-no-matches")
          .p(10)
          .rounded(6)
          .bg(t.surface)
          .border_1()
          .border_color(t.border)
          .text_size(11.5)
          .text_color(t.dim)
          .child("No Jira issues matched."),
      ),
    )
    .when(items.length > 0, (el) =>
      el.child(
        v_flex()
          .id("ov-jira-items-list")
          .gap(4)
          .children(items.map((item, idx) => renderIssueRow(t, item, idx))),
      ),
    );
}
