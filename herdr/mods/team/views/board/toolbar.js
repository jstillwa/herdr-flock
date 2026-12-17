// Board toolbar (view toggle, archive action, filters, search, project pills).

import { div, svg } from "gpui-kit";
import { v_flex, h_flex, Input } from "gpui-base";
import { checking, setShared, openOverlay, notify } from "herdr";
import { SHARED_KEYS, SENTINELS } from "../../constants.js";
import {
  addBeadLabel,
  bumpDataVersion,
  clearPendingOverlay,
  commitOverlayInState,
  spliceBeadIntoState,
} from "../../client_optimistic.js";
import { requestClosedBeadsRefresh } from "../../client_beads.js";
import { pill, refreshIconBtn, runOptimistic, hasPendingOverlay } from "../ui.js";
import { iconPath, summonShepherd, isShepherdBusy, hasHubFeature } from "../helpers.js";
import { renderDropdown, renderProjectDropdown } from "../dropdown.js";
import { columnAccent } from "./kanban.js";

export function triggerArchiveDone(view, evCx, activeDoneIds) {
  const b = view.board;
  if (checking() || !Array.isArray(activeDoneIds) || activeDoneIds.length === 0) return;
  const ids = activeDoneIds.filter((id) => id && !hasPendingOverlay(view?.client, "bead", id));
  if (ids.length === 0) return;
  b.archiving = false;
  runOptimistic(view, evCx, {
    entities: ids.map((id) => ({
      entityType: "bead",
      entityId: id,
      apply: (bead) => (bead ? { ...bead, labels: addBeadLabel(bead.labels, "archived") } : bead),
      matchesServer: (bead) => Boolean(bead && Array.isArray(bead.labels) && bead.labels.includes("archived")),
    })),
    mutate: (sleepOpts) => view.client.archiveBeads(ids, sleepOpts),
    onSuccess: ({ result, registered }) => {
      const archivedCount = Number(result?.archived || 0);
      const errors = Array.isArray(result?.errors) ? result.errors : [];
      const errorIds = new Set(errors.map((e) => e?.id).filter(Boolean));
      const updatedBeads = result?.updatedBeads && typeof result.updatedBeads === "object"
        ? result.updatedBeads
        : {};
      for (const { spec, token } of registered) {
        if (errorIds.has(spec.entityId)) {
          clearPendingOverlay(view.client, "bead", spec.entityId, token);
        } else {
          const fresh = updatedBeads[spec.entityId];
          if (fresh && fresh.id) {
            spliceBeadIntoState(view.client, fresh);
          } else {
            commitOverlayInState(view.client, spec, token);
          }
          clearPendingOverlay(view.client, "bead", spec.entityId, token);
        }
      }
      if (errors.length === 0) {
        notify({
          title: "Archived done tasks",
          body: `Archived ${archivedCount} completed bead${archivedCount === 1 ? "" : "s"}`,
          level: "success",
        });
      } else if (archivedCount > 0) {
        notify({
          title: `Archived ${archivedCount}/${ids.length} tasks`,
          body: `${errors.length} failed: ${errors[0]?.error || "unknown error"}`,
          level: "warning",
        });
      } else {
        notify({
          title: "Failed to archive done tasks",
          body: errors[0]?.error || "Unknown error",
          level: "error",
        });
      }
    },
    notifyOnError: "Failed to archive done tasks",
  });
}

function renderTopToolbarRow(view, t, state, ctx) {
  const { rawCols, activeDoneIds, archiving, canArchiveDone, viewMode, activeProject } = ctx;
  const canLaunch = state.hubOnline;
  const canCreate = state.bdOnline;

  const modeBtn = (id, mode, label) => {
    const active = viewMode === mode;
    return div()
      .id(id)
      .px(9)
      .py(4)
      .rounded(5)
      .text_size(11)
      .font_medium()
      .tooltip(mode === "board" ? "Switch to Kanban column board view" : "Switch to compact list table view")
      .cursor_pointer()
      .when(active, (el) => el.bg(t.selected).text_color(t.foreground))
      .when(!active, (el) => el.text_color(t.muted).hover((s) => s.text_color(t.foreground)))
      .on_click((_e, evCx) => {
        view.board.viewMode = mode;
        evCx.notify();
      })
      .child(label);
  };

  return h_flex()
    .gap(10)
    .items_center()
    .child(svg(iconPath("board")).size(15).flex_none().text_color(t.accent))
    .child(div().text_size(14.5).font_semibold().child("Board"))
    .child(
      h_flex()
        .flex_wrap()
        .gap(6)
        .items_center()
        .children(
          ["Ready", "In Progress", "Awaiting merge", "Needs You", "Done"].map((colName) =>
            h_flex()
              .id(`board-stat-${colName}`)
              .px(6)
              .py(2)
              .gap(4)
              .items_center()
              .rounded(5)
              .bg(t.surface)
              .border_1()
              .border_color(t.border)
              .text_size(10.5)
              .child(div().size(6).rounded(3).bg(columnAccent(t, colName)))
              .child(div().text_color(t.muted).child(colName))
              .child(div().font_semibold().text_color(t.foreground).child(String(rawCols[colName].length))),
          ),
        ),
    )
    .child(div().flex_1())
    .when(viewMode === "list" && activeDoneIds.length > 0, (el) =>
      el.child(
        h_flex()
          .id("board-toolbar-archive-done")
          .h(28)
          .px(10)
          .gap(5)
          .flex_none()
          .items_center()
          .rounded(7)
          .border_1()
          .border_color(t.border)
          .bg(t.raised)
          .text_size(11.5)
          .font_medium()
          .text_color(canArchiveDone ? t.foreground : t.dim)
          .when(!canArchiveDone, (btn) =>
            btn.opacity(0.45).tooltip(!state.bdOnline ? "bd serve is unreachable" : "Archiving..."),
          )
          .when(canArchiveDone, (btn) =>
            btn
              .tooltip(`Hide ${activeDoneIds.length} visible closed beads by adding the archived label`)
              .cursor_pointer()
              .hover((s) => s.bg(t.hover).border_color(t.accent))
              .on_click((_e, evCx) => triggerArchiveDone(view, evCx, activeDoneIds)),
          )
          .child(archiving ? "Archiving..." : `Archive done (${activeDoneIds.length})`),
      ),
    )
    .child(
      h_flex()
        .id("board-view-toggle")
        .p(2)
        .gap(2)
        .flex_none()
        .rounded(7)
        .bg(t.background)
        .border_1()
        .border_color(t.border)
        .child(modeBtn("board-mode-board", "board", "Board"))
        .child(modeBtn("board-mode-list", "list", "List")),
    )
    .child(
      h_flex()
        .id("bd-plan-shepherd")
        .h(28)
        .px(10)
        .gap(5)
        .flex_none()
        .items_center()
        .rounded(7)
        .border_1()
        .border_color(t.border)
        .bg(t.raised)
        .text_size(11.5)
        .font_medium()
        .text_color(isShepherdBusy(view) ? t.dim : t.foreground)
        .when(isShepherdBusy(view), (el) => el.opacity(0.45))
        .when(!isShepherdBusy(view), (el) =>
          el
            .tooltip("Plan epic and beads with Shepherd")
            .cursor_pointer()
            .hover((s) => s.bg(t.hover).border_color(t.accent))
            .on_click((_e, evCx) =>
              summonShepherd(view, evCx, { workflow: "beads", project: activeProject }),
            ),
        )
        .child(svg(iconPath("teams")).size(12).flex_none().text_color(t.accent))
        .child("Plan with Shepherd"),
    )
    .child(
      h_flex()
        .id("board-btn-load-team")
        .h(28)
        .px(10)
        .gap(5)
        .flex_none()
        .items_center()
        .rounded(7)
        .border_1()
        .border_color(t.border)
        .bg(t.raised)
        .text_size(11.5)
        .font_medium()
        .text_color(canLaunch ? t.foreground : t.dim)
        .when(!canLaunch, (el) => el.opacity(0.45).tooltip(state.offlineReason || "team-hub is offline"))
        .when(canLaunch, (el) =>
          el
            .tooltip("Open Load Team Preset dialog to launch a team in Team, Lead, or Fanout mode")
            .cursor_pointer()
            .hover((s) => s.bg(t.hover))
            .on_click(() =>
              openOverlay({
                mod: "team",
                kind: "dialog",
                width: 660,
                height: 740,
                props: { role: "overlay", overlayKind: "load-team" },
              }),
            ),
        )
        .child(svg(iconPath("teams")).size(12).flex_none())
        .child("Load team"),
    )
    .when(hasHubFeature(state, "runbooks"), (el) =>
      el.child(
        h_flex()
          .id("board-btn-runbook")
          .h(28)
          .px(10)
          .gap(5)
          .flex_none()
          .items_center()
          .rounded(7)
          .border_1()
          .border_color(t.border)
          .bg(t.raised)
          .text_size(11.5)
          .font_medium()
          .text_color(canLaunch && canCreate ? t.foreground : t.dim)
          .when(!canLaunch || !canCreate, (btn) =>
            btn.opacity(0.45).tooltip(state.offlineReason || "team-hub or bd serve is offline"),
          )
          .when(canLaunch && canCreate, (btn) =>
            btn
              .tooltip("Open Runbook Launcher with dry-run preview (bugfix, audit-wave, release, or saved templates)")
              .cursor_pointer()
              .hover((s) => s.bg(t.hover).border_color(t.accent))
              .on_click(() =>
                openOverlay({
                  mod: "team",
                  kind: "dialog",
                  width: 720,
                  height: 760,
                  props: {
                    role: "overlay",
                    overlayKind: "runbook-launch",
                    project: activeProject || undefined,
                  },
                }),
              ),
          )
          .child(svg(iconPath("automations")).size(12).flex_none().text_color(t.accent))
          .child("Runbook"),
      ),
    )
    .child(
      h_flex()
        .id("board-btn-import-jira")
        .h(28)
        .px(10)
        .gap(5)
        .flex_none()
        .items_center()
        .rounded(7)
        .border_1()
        .border_color(t.border)
        .bg(t.raised)
        .text_size(11.5)
        .font_medium()
        .text_color(canCreate ? t.foreground : t.dim)
        .when(!canCreate, (el) => el.opacity(0.45).tooltip("bd serve is unreachable"))
        .when(canCreate, (el) =>
          el
            .tooltip("Import beads from Jira issues or JQL (preview then apply)")
            .cursor_pointer()
            .hover((s) => s.bg(t.hover).border_color(t.accent))
            .on_click(() =>
              openOverlay({
                mod: "team",
                kind: "dialog",
                width: 680,
                height: 680,
                props: {
                  role: "overlay",
                  overlayKind: "import-jira",
                  project: activeProject || undefined,
                },
              }),
            ),
        )
        .child(svg(iconPath("inbox")).size(12).flex_none().text_color(canCreate ? t.accent : t.dim))
        .child("Import from Jira"),
    )
    .child(
      h_flex()
        .id("board-btn-new-task")
        .h(28)
        .px(10)
        .gap(5)
        .flex_none()
        .items_center()
        .rounded(7)
        .bg(canCreate ? t.solid : t.raised)
        .text_size(11.5)
        .font_medium()
        .text_color(canCreate ? t.solid_foreground : t.dim)
        .when(!canCreate, (el) => el.opacity(0.45).tooltip("bd serve is unreachable"))
        .when(canCreate, (el) =>
          el
            .tooltip("Create a new task bead")
            .cursor_pointer()
            .hover((s) => s.opacity(0.9))
            .on_click(() =>
              openOverlay({
                mod: "team",
                kind: "dialog",
                width: 540,
                height: 490,
                props: { role: "overlay", overlayKind: "new-task" },
              }),
            ),
        )
        .child(svg(iconPath("plus")).size(12).flex_none())
        .child("New task"),
    )
    .child(refreshIconBtn(view, t, "board-btn-refresh", { tooltip: "Refresh board beads and runs" }));
}

function renderFilterRow(view, t, ctx) {
  const b = view.board;
  const { filterKey, archivedDoneCount, showArchived, activeAssignees } = ctx;
  const filterChip = (id, key, label, tooltip) =>
    pill(
      t,
      id,
      label,
      filterKey === key,
      (_e, evCx) => {
        b.filter = key;
        evCx.notify();
      },
      { bgInactive: t.raised, rounded: 6, tooltip },
    );

  return h_flex()
    .gap(8)
    .items_center()
    .child(
      h_flex()
        .flex_1()
        .min_w(0)
        .flex_wrap()
        .gap(5)
        .items_center()
        .child(filterChip("board-filter-all", SENTINELS.FILTER_ALL, "All", "Show all visible beads across assignees and statuses"))
        .child(filterChip("board-filter-asks-me", "asks_me", "Asks me", "Filter board to beads awaiting merge or operator input"))
        .child(filterChip("board-filter-unassigned", "unassigned", "Unassigned", "Filter board to beads with no assignee"))
        .when(archivedDoneCount > 0 || showArchived, (el) =>
          el.child(
            div()
              .id("board-filter-archived")
              .px(8)
              .py(4)
              .flex_none()
              .rounded(6)
              .border_1()
              .border_color(showArchived ? t.accent : t.border)
              .bg(showArchived ? t.selected : t.raised)
              .text_size(11)
              .font_medium()
              .text_color(showArchived ? t.foreground : t.muted)
              .tooltip(showArchived ? "Hide archived beads" : "Show archived done beads")
              .cursor_pointer()
              .hover((s) => s.bg(t.hover).text_color(t.foreground))
              .on_click((_e, evCx) => {
                b.showArchived = !Boolean(b.showArchived);
                if (b.showArchived && view?.client) {
                  requestClosedBeadsRefresh(view.client, { bumpVersionFn: bumpDataVersion, cx: evCx });
                }
                evCx.notify();
              })
              .child(`Archived (${archivedDoneCount})`),
          ),
        )
        .child(
          renderDropdown(t, {
            id: "board-filter-assignee-dropdown",
            open: Boolean(b.assigneeMenuOpen),
            onOpenChange: (next, evCx) => {
              b.assigneeMenuOpen = Boolean(next);
              evCx.notify();
            },
            triggerPrefix: "Assignee:",
            triggerLabel: filterKey.startsWith("assignee:")
              ? filterKey.slice("assignee:".length)
              : "All",
            compact: true,
            width: 220,
            tooltip: "Filter board beads by assignee",
            searchState: b.assigneeSearch,
            sections: [
              {
                heading: "ASSIGNEE",
                items: [
                  {
                    value: SENTINELS.FILTER_ALL,
                    label: "All assignees",
                    tooltip: "Show beads for all assignees",
                    active: !filterKey.startsWith("assignee:"),
                    onSelect: (evCx) => {
                      if (String(b.filter || "").startsWith("assignee:")) {
                        b.filter = SENTINELS.FILTER_ALL;
                      }
                      evCx.notify();
                    },
                  },
                  ...activeAssignees.map((name) => ({
                    value: name,
                    label: name,
                    tooltip: `Filter board to beads assigned to ${name}`,
                    active: filterKey === `assignee:${name}`,
                    onSelect: (evCx) => {
                      b.filter = `assignee:${name}`;
                      evCx.notify();
                    },
                  })),
                ],
              },
            ],
          }),
        ),
    )
    .child(
      h_flex()
        .id("board-search-box")
        .w(240)
        .h(28)
        .px(8)
        .gap(6)
        .flex_none()
        .items_center()
        .rounded(7)
        .border_1()
        .border_color(b.searchFocused ? t.accent : t.input)
        .bg(t.background)
        .child(svg(iconPath("search")).size(12).flex_none().text_color(t.dim))
        .child(
          Input.new(b.searchInput)
            .flex_1()
            .min_w(0)
            .text_size(12)
            .text_color(t.foreground),
        ),
    );
}

export function renderBoardToolbar(view, t, state, ctx) {
  const { projects, selectedProject } = ctx;
  return v_flex()
    .id("team-board-toolbar")
    .flex_none()
    .px(16)
    .py(10)
    .gap(8)
    .bg(t.chrome)
    .border_b(1)
    .border_color(t.border)
    .child(renderTopToolbarRow(view, t, state, ctx))
    .child(renderFilterRow(view, t, ctx))
    .when(projects.length > 0, (el) =>
      el.child(
        h_flex()
          .id("board-project-row")
          .items_center()
          .child(
            renderProjectDropdown(t, {
              id: "board-project-dropdown",
              open: Boolean(view.board.projectMenuOpen),
              selectedProject,
              projects,
              width: 240,
              tooltip: "Filter board beads by project",
              searchState: view.board.projectSearch,
              onOpenChange: (next, evCx) => {
                view.board.projectMenuOpen = Boolean(next);
                evCx.notify();
              },
              onSelect: (proj) => setShared(SHARED_KEYS.PROJECT, proj),
            }),
          ),
      ),
    );
}
