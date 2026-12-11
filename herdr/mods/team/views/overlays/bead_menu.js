// Bead context menu overlay (bead-menu).

import { div, svg } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking, closeOverlay, props, notify, openOverlay } from "herdr";
import {
  addBeadLabel,
  applyOptimisticBeadColumn,
  beadMatchesColumn,
  removeBeadLabel,
  stripBeadStageLabels,
  updateStateForBeadColumn,
} from "../../client_optimistic.js";
import { runBusy, runOptimistic, projectOptimisticEntity } from "../ui.js";
import { isBeadArchived, beadProjectSlug } from "../helpers/beads.js";
import {
  openBeadDetail,
  focusAgentInRoom,
  hasOpenChildren,
  findBeadChildren,
  iconPath,
  priorityColor,
  truncateText,
} from "../helpers.js";
import { renderBeadMenuProjectSubmenu } from "./bead_project.js";

const BEAD_MENU_MOVE_COLS = [
  { col: "Ready", slug: "ready" },
  { col: "In Progress", slug: "in-progress" },
  { col: "Awaiting merge", slug: "review" },
  { col: "Needs You", slug: "needs-you" },
  { col: "Done", slug: "done" },
];

function renderBeadMoveAndPrioRows(view, ov, t, { bead, beadId, currentCol, currentPrio, currentProject, bdDisabled, hasOpenKids, runOptimisticMenuMutation, divider }) {
  return v_flex()
    .child(div().px(8).py(2).text_size(10).font_semibold().text_color(t.dim).child("MOVE TO"))
    .child(
      h_flex()
        .id("ov-bead-menu-move-row")
        .flex_wrap()
        .px(8)
        .py(3)
        .gap(4)
        .children(
          BEAD_MENU_MOVE_COLS.map(({ col, slug }) => {
            const active = currentCol === col;
            const isDone = col === "Done";
            const moveDisabled = bdDisabled || (isDone && hasOpenKids);
            return div()
              .id(`ov-bead-menu-move-${slug}`)
              .px(6)
              .py(3)
              .rounded(5)
              .border_1()
              .border_color(active ? t.accent : t.border)
              .bg(active ? t.selected : t.surface)
              .text_size(10.5)
              .font_medium()
              .text_color(moveDisabled ? t.dim : (active ? t.foreground : t.muted))
              .tooltip(isDone && hasOpenKids ? "Close open children first" : `Move bead to ${col}`)
              .when(moveDisabled, (b) => b.opacity(0.45))
              .when(!moveDisabled, (b) =>
                b
                  .cursor_pointer()
                  .hover((s) => s.bg(t.hover).text_color(t.foreground).border_color(t.accent))
                  .on_click((_e, evCx) =>
                    runOptimisticMenuMutation(evCx, {
                      apply: (bItem) => applyOptimisticBeadColumn(bItem, col),
                      matchesServer: (bItem) => beadMatchesColumn(bItem, col),
                      applyState: (draft, clonedMeta) => updateStateForBeadColumn(draft, beadId, col, clonedMeta),
                      commitOpts: { column: col },
                      mutate: (sleepOpts) => view.client.moveBeadToColumn(bead, col, sleepOpts),
                      notifyOnSuccess: { title: "Moved bead", body: `${beadId} -> ${col}`, level: "success" },
                      notifyOnError: `Failed to move ${beadId} to ${col}`,
                    }),
                  ),
              )
              .child(col);
          }),
        ),
    )
    .child(divider())
    .child(div().px(8).py(2).text_size(10).font_semibold().text_color(t.dim).child("PRIORITY"))
    .child(
      h_flex()
        .id("ov-bead-menu-prio-row")
        .px(8)
        .py(3)
        .gap(4)
        .children(
          [0, 1, 2, 3, 4].map((prio) => {
            const active = currentPrio === prio;
            const pc = priorityColor(t, prio);
            return div()
              .id(`ov-bead-menu-prio-${prio}`)
              .px(7)
              .py(3)
              .rounded(5)
              .border_1()
              .border_color(active ? pc : t.border)
              .bg(active ? pc + "24" : t.surface)
              .text_size(10.5)
              .font_semibold()
              .text_color(bdDisabled ? t.dim : (active ? pc : t.muted))
              .tooltip(`Set priority to P${prio}`)
              .when(bdDisabled, (b) => b.opacity(0.45))
              .when(!bdDisabled, (b) =>
                b
                  .cursor_pointer()
                  .hover((s) => s.bg(t.hover).border_color(pc))
                  .on_click((_e, evCx) =>
                    runOptimisticMenuMutation(evCx, {
                      apply: (bItem) => (bItem ? { ...bItem, priority: prio } : bItem),
                      matchesServer: (bItem) => Boolean(bItem && Number(bItem.priority) === Number(prio)),
                      mutate: (sleepOpts) => view.client.updateBead(beadId, { priority: prio }, sleepOpts),
                      notifyOnSuccess: { title: "Updated priority", body: `${beadId} -> P${prio}`, level: "success" },
                      notifyOnError: `Failed to set priority P${prio} on ${beadId}`,
                    }),
                  ),
              )
              .child(`P${prio}`);
          }),
        ),
    )
    .child(divider())
    .child(
      h_flex()
        .id("ov-bead-menu-move-project")
        .h(26)
        .px(8)
        .gap(6)
        .flex_none()
        .items_center()
        .rounded(6)
        .text_size(12)
        .text_color(bdDisabled ? t.dim : t.foreground)
        .tooltip(`Move bead to another project (current: ${currentProject || "(none)"})`)
        .when(bdDisabled, (el) => el.opacity(0.45))
        .when(!bdDisabled, (el) =>
          el
            .cursor_pointer()
            .hover((s) => s.bg(t.hover))
            .on_click((_e, evCx) => {
              ov.submenu = "project";
              ov.newProjectMode = false;
              ov.pendingProjectChange = null;
              ov.error = "";
              ov.projectSearchInput?.focus?.();
              evCx.notify();
            }),
        )
        .child(div().flex_1().min_w(0).truncate().child("Move to project"))
        .child(
          div()
            .flex_none()
            .max_w(84)
            .truncate()
            .px(5)
            .py(1)
            .rounded(4)
            .bg(t.raised)
            .text_size(10)
            .text_color(t.muted)
            .child(currentProject || "(none)"),
        )
        .child(div().flex_none().text_size(11).text_color(t.dim).child(">")),
    );
}

function renderBeadMenuBottomActions(view, ov, { ovId, bead, beadId, isArchived, isClosed, bdDisabled, hasOpenKids, runOptimisticMenuMutation, divider, menuRow }) {
  return v_flex()
    .child(
      menuRow("ov-bead-menu-spawn", "agents", "Spawn Agent on Bead", {
        disabled: Boolean(ov.busy) || !beadId,
        tooltip: "Open Spawn Agent dialog prefilled with this bead",
        onClick: () => {
          if (ovId) closeOverlay(ovId);
          openOverlay({
            mod: "team",
            kind: "dialog",
            width: 580,
            height: 740,
            props: { role: "overlay", overlayKind: "spawn-agent", beadId },
          });
        },
      }),
    )
    .child(
      menuRow("ov-bead-menu-load-team", "teams", "Load Team on Bead", {
        disabled: Boolean(ov.busy) || !beadId,
        tooltip: "Open Load Team Preset dialog prefilled with this bead",
        onClick: () => {
          if (ovId) closeOverlay(ovId);
          openOverlay({
            mod: "team",
            kind: "dialog",
            width: 660,
            height: 740,
            props: { role: "overlay", overlayKind: "load-team", beadId },
          });
        },
      }),
    )
    .child(divider())
    .when(isArchived, (el) =>
      el.child(
        menuRow("ov-bead-menu-unarchive", "refresh", "Unarchive", {
          disabled: bdDisabled,
          tooltip: "Remove archived label so bead appears in Done column",
          onClick: (_e, evCx) =>
            runOptimisticMenuMutation(evCx, {
              apply: (bItem) => (bItem ? { ...bItem, labels: removeBeadLabel(bItem.labels, "archived") } : bItem),
              matchesServer: (bItem) => Boolean(bItem && !isBeadArchived(bItem)),
              mutate: (sleepOpts) => view.client.unarchiveBead(beadId, sleepOpts),
              notifyOnSuccess: { title: "Unarchived bead", body: beadId, level: "success" },
              notifyOnError: `Failed to unarchive ${beadId}`,
            }),
        }),
      ),
    )
    .when(!isArchived, (el) => {
      const archiveBlocked = !isClosed && hasOpenKids;
      return el.child(
        menuRow("ov-bead-menu-archive", "check", isClosed ? "Archive" : "Close & Archive", {
          disabled: bdDisabled || archiveBlocked,
          tooltip: archiveBlocked
            ? "Close open children first"
            : (isClosed ? "Add archived label to hide bead from Board" : "Close bead and add archived label"),
          onClick: (_e, evCx) =>
            runOptimisticMenuMutation(evCx, {
              apply: (bItem) =>
                bItem
                  ? {
                      ...bItem,
                      status: "closed",
                      labels: addBeadLabel(stripBeadStageLabels(bItem.labels), "archived"),
                    }
                  : bItem,
              matchesServer: (bItem) => Boolean(bItem && bItem.status === "closed" && isBeadArchived(bItem)),
              applyState: (draft, clonedMeta) => updateStateForBeadColumn(draft, beadId, "Done", clonedMeta),
              commitOpts: { column: "Done" },
              mutate: async (sleepOpts) => {
                if (!isClosed) {
                  await view.client.closeBead(beadId, "Archived from Board", sleepOpts);
                }
                return view.client.updateBead(beadId, { add_labels: ["archived"] }, sleepOpts);
              },
              notifyOnSuccess: {
                title: isClosed ? "Archived bead" : "Closed & archived bead",
                body: beadId,
                level: "success",
              },
              notifyOnError: `Failed to archive ${beadId}`,
            }),
        }),
      );
    })
    .child(
      menuRow("ov-bead-menu-delete", "alert", "Delete Bead...", {
        danger: true,
        disabled: Boolean(ov.busy) || !beadId,
        tooltip: "Open confirmation to permanently delete this bead",
        onClick: () => {
          if (ovId) closeOverlay(ovId);
          openOverlay({
            mod: "team",
            kind: "dialog",
            width: 440,
            height: 230,
            props: {
              role: "overlay",
              overlayKind: "confirm-delete-bead",
              bead: { id: beadId, title: bead.title || beadId, status: bead.status || "open" },
            },
          });
        },
      }),
    );
}

export function buildMenuMutationRunner(view, ov, beadId, ovId) {
  return (evCx, fn, notifyOpts = null) => {
    if (!beadId) return;
    let closed = false;
    runBusy(
      evCx,
      ov,
      {
        statusKey: "",
        shouldNotify: () => !closed,
        detachOnBgHost: true,
        client: view.client,
        notifyOnError: (errMsg) => ({
          title: `Failed to update ${beadId}`,
          body: errMsg,
          level: "error",
        }),
      },
      async (_asyncCx, sleepOpts) => {
        const res = await fn(sleepOpts);
        if (res && res.id === beadId && typeof view.client?.spliceBead === "function") {
          view.client.spliceBead(res);
        } else if (typeof view.refreshBeadAfterMutation === "function") {
          await view.refreshBeadAfterMutation(beadId, sleepOpts).catch(() => null);
        }
        if (notifyOpts) notify(notifyOpts);
        if (ovId) {
          closed = true;
          closeOverlay(ovId);
        }
      },
    );
  };
}

export function renderBeadMenuOverlay(view, _cx, t, state, ov) {
  const p = props() || {};
  const ovId = p.overlay;
  const rawBead = p.bead || {};
  const foundBead = (rawBead.id && (state?.beads || []).find((b) => b.id === rawBead.id)) || rawBead;
  const bead = projectOptimisticEntity(view?.client, "bead", foundBead, state);
  const beadId = bead.id || "";
  const liveTermAddr = String(p.liveTermAddr || "").trim();
  const currentCol = String(p.column || "");
  const currentPrio = Number(bead.priority ?? 2);
  const isArchived = isBeadArchived(bead);
  const isClosed = bead.status === "closed";
  const currentProject = beadProjectSlug(bead);
  const children = findBeadChildren(bead, state?.beads);
  const hasOpenKids = Boolean(beadId && hasOpenChildren(bead, state?.beads));
  const bdDisabled = !state?.bdOnline || Boolean(ov.busy) || !beadId;

  const divider = () => div().mx(4).my(3).h(1).flex_none().bg(t.border);
  const menuRow = (id, iconName, label, { danger = false, disabled = false, tooltip = "", onClick }) =>
    h_flex()
      .id(id)
      .h(26)
      .px(8)
      .gap(8)
      .flex_none()
      .items_center()
      .rounded(6)
      .text_size(12)
      .text_color(disabled ? t.dim : (danger ? t.blocked : t.foreground))
      .tooltip(tooltip || label)
      .when(disabled, (el) => el.opacity(0.45))
      .when(!disabled, (el) =>
        el
          .cursor_pointer()
          .hover((s) => s.bg(danger ? t.blocked + "18" : t.hover))
          .on_click(onClick),
      )
      .child(
        svg(iconPath(iconName))
          .size(13)
          .flex_none()
          .text_color(disabled ? t.dim : (danger ? t.blocked : t.muted)),
      )
      .child(div().flex_1().min_w(0).truncate().child(label));

  const runMenuMutation = buildMenuMutationRunner(view, ov, beadId, ovId);

  const runOptimisticMenuMutation = (evCx, optConfig) => {
    if (checking() || !beadId) return;
    runOptimistic(view, evCx, {
      entityType: "bead",
      entityId: beadId,
      ...optConfig,
      detachOnBgHost: true,
      skipFinallyNotify: true,
      onOptimisticApplied: () => {
        if (ovId) closeOverlay(ovId);
      },
    });
  };

  return v_flex()
    .id("ov-bead-menu-root")
    .track_focus(view.handle)
    .on_key_down((e, evCx) => {
      if (e.key === "escape") {
        if (ov.pendingProjectChange) {
          ov.pendingProjectChange = null;
          evCx.notify();
        } else if (ov.newProjectMode) {
          ov.newProjectMode = false;
          evCx.notify();
        } else if (ov.submenu === "project") {
          ov.submenu = "";
          evCx.notify();
        } else if (ovId) {
          closeOverlay(ovId);
        }
        evCx.stop_propagation();
      }
    })
    .size_full()
    .min_h(0)
    .p(6)
    .bg(t.popover)
    .text_color(t.foreground)
    .child(
      v_flex()
        .flex_none()
        .px(8)
        .py(4)
        .gap(1)
        .child(div().truncate().text_size(11.5).font_semibold().text_color(t.accent).child(beadId || "Bead"))
        .child(
          div()
            .truncate()
            .text_size(11.5)
            .font_medium()
            .text_color(t.foreground)
            .child(truncateText(bead.title || beadId || "Task", 44)),
        ),
    )
    .child(divider())
    .child(
      v_flex()
        .id("ov-bead-menu-body")
        .flex_1()
        .min_h(0)
        .overflow_y_scrollbar()
        .when(ov.submenu === "project", (el) =>
          el.child(
            renderBeadMenuProjectSubmenu(view, ov, t, state, {
              bead,
              beadId,
              currentProject,
              children,
              bdDisabled,
              runMenuMutation, closeOnApply: () => ovId && closeOverlay(ovId), divider,
            }),
          ),
        )
        .when(ov.submenu !== "project", (el) =>
          el
            .child(
              menuRow("ov-bead-menu-open-detail", "board", "Open Detail", {
                disabled: Boolean(ov.busy) || !beadId,
                tooltip: "Open full bead detail and launch dialog",
                onClick: () => {
                  if (ovId) closeOverlay(ovId);
                  openBeadDetail(beadId);
                },
              }),
            )
            .when(Boolean(liveTermAddr), (inner) =>
              inner.child(
                menuRow("ov-bead-menu-open-room", "room", "Open Room", {
                  disabled: Boolean(ov.busy),
                  tooltip: "Focus live terminal working on this bead in Room",
                  onClick: (_e, evCx) => {
                    if (ovId) closeOverlay(ovId);
                    focusAgentInRoom(liveTermAddr, evCx);
                  },
                }),
              ),
            )
            .child(divider())
            .child(
              renderBeadMoveAndPrioRows(view, ov, t, {
                bead,
                beadId,
                currentCol,
                currentPrio,
                currentProject,
                bdDisabled,
                hasOpenKids,
                runOptimisticMenuMutation,
                divider,
              }),
            )
            .child(divider())
            .child(
              renderBeadMenuBottomActions(view, ov, {
                ovId,
                bead,
                beadId,
                isArchived,
                isClosed,
                bdDisabled,
                hasOpenKids,
                runOptimisticMenuMutation,
                divider,
                menuRow,
              }),
            ),
        )
        .when(Boolean(ov.error), (el) =>
          el.child(
            div()
              .id("ov-bead-menu-error")
              .mx(6)
              .mt(4)
              .p(6)
              .rounded(5)
              .bg(t.blocked + "18")
              .text_size(10.5)
              .text_color(t.blocked)
              .child(ov.error),
          ),
        ),
    );
}
