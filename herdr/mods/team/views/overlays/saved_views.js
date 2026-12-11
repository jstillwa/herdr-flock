// Saved Views overlay: save current view + filters, apply saved views, or delete them.

import { div } from "gpui-kit";
import { v_flex, h_flex, Input, InputState } from "gpui-base";
import { checking, closeOverlay, notify, props, setShared, shared } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { btn, bindField } from "../ui.js";
import {
  getSavedViews,
  captureCurrentViewSnapshot,
  upsertSavedView,
  deleteSavedView,
  applySavedView,
  clearSidebarFilters,
  formatSavedViewSummary,
  resolveActiveSavedView,
} from "../helpers.js";
import { hasActiveSidebarFilters } from "../sidebar/filter_helpers.js";
import { overlayShell } from "./shell.js";

export function initSavedViewsOverlayState(p, _cx, view) {
  const ov = {
    kind: "saved-views",
    nameText: String(p?.initialName || ""),
    error: "",
    status: "",
  };
  ov.nameInput = bindField(
    ov,
    "nameText",
    InputState.new({
      value: ov.nameText,
      placeholder: "Name for current view & filters...",
    }),
  );
  ov.nameInput.on("submit", (_e, evCx) => {
    submitSaveCurrentView(view, evCx, ov);
  });
  ov.nameInput.focus();
  return ov;
}

export function submitSaveCurrentView(view, evCx, ov) {
  if (checking()) return;
  const cleanName = String(ov?.nameText || "").trim();
  if (!cleanName) {
    if (ov) ov.error = "Enter a name for this saved view";
    evCx?.notify?.();
    return;
  }
  const snap = captureCurrentViewSnapshot(cleanName, view);
  const { saved } = upsertSavedView(snap);
  if (!saved) {
    ov.error = "Failed to save view";
    evCx?.notify?.();
    return;
  }
  setShared(SHARED_KEYS.ACTIVE_SAVED_VIEW_ID, saved.id);
  ov.error = "";
  ov.status = `Saved "${saved.name}" (${formatSavedViewSummary(saved)})`;
  ov.nameText = "";
  if (ov.nameInput && ov.nameInput.value() !== "") {
    ov.nameInput.set_value("");
  }
  notify({
    title: `Saved view: ${saved.name}`,
    body: formatSavedViewSummary(saved),
    level: "success",
  });
  evCx?.notify?.();
}

function renderCurrentStateCard(view, t, ov, previewSnap, hasFilters, activeSv) {
  return v_flex()
    .gap(5)
    .p(8)
    .rounded(7)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(
          div()
            .flex_1()
            .min_w(0)
            .truncate()
            .text_size(11)
            .font_semibold()
            .text_color(t.muted)
            .child(`Current state: ${formatSavedViewSummary(previewSnap)}`),
        )
        .when(hasFilters || Boolean(activeSv), (el) =>
          el.child(
            btn(t, "ov-saved-views-reset", "Reset filters", {
              px: 7,
              py: 2,
              textSize: 10,
              tooltip: "Reset all sidebar filters and clear the active saved view",
              onClick: (_e, evCx) => {
                clearSidebarFilters(view, evCx);
                ov.error = "";
                ov.status = "Reset sidebar filters";
                evCx?.notify?.();
              },
            }),
          ),
        ),
    )
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(
          div()
            .id("ov-saved-view-input-wrap")
            .flex_1()
            .min_w(0)
            .h(30)
            .px(8)
            .flex()
            .items_center()
            .rounded(6)
            .border_1()
            .border_color(t.input)
            .bg(t.surface)
            .child(Input.new(ov.nameInput).flex_1().min_w(0).text_size(12).text_color(t.foreground)),
        )
        .child(
          btn(t, "ov-saved-view-save", "Save current", {
            primary: true,
            disabled: !String(ov.nameText || "").trim(),
            px: 9,
            py: 4,
            textSize: 11,
            tooltip: "Save current view, project, machine, and sidebar/panel filters",
            onClick: (_e, evCx) => submitSaveCurrentView(view, evCx, ov),
          }),
        ),
    );
}

function renderSavedViewRow(view, t, ov, sv, idx, { ovId, activeSv, activeModified }) {
  const isActive = Boolean(activeSv && activeSv.id === sv.id);
  const badgeText = isActive ? (activeModified ? "Edited" : "Active") : "";
  const badgeColor = activeModified ? t.working : t.done;

  return h_flex()
    .id(`ov-saved-view-row-${idx}`)
    .flex_none()
    .p(8)
    .gap(8)
    .items_center()
    .rounded(7)
    .bg(isActive ? t.selected : t.surface)
    .border_1()
    .border_color(isActive ? t.accent : t.border)
    .child(
      v_flex()
        .flex_1()
        .min_w(0)
        .gap(2)
        .child(
          h_flex()
            .gap(6)
            .items_center()
            .child(div().text_size(12).font_semibold().text_color(t.foreground).child(sv.name))
            .when(idx < 3, (el) =>
              el.child(
                div()
                  .px(4)
                  .py(1)
                  .rounded(4)
                  .bg(t.accent + "20")
                  .text_size(9.5)
                  .font_semibold()
                  .text_color(t.accent)
                  .child(`#${idx + 1}`),
              ),
            )
            .when(Boolean(badgeText), (el) =>
              el.child(
                div()
                  .id(`ov-saved-view-active-${idx}`)
                  .px(5)
                  .py(1)
                  .rounded(4)
                  .bg(badgeColor + "22")
                  .text_size(9.5)
                  .font_semibold()
                  .text_color(badgeColor)
                  .child(badgeText),
              ),
            ),
        )
        .child(
          div()
            .truncate()
            .text_size(10.5)
            .text_color(t.muted)
            .child(formatSavedViewSummary(sv)),
        ),
    )
    .child(
      btn(t, `ov-saved-view-apply-${idx}`, "Apply", {
        primary: true,
        px: 8,
        py: 4,
        textSize: 11,
        tooltip: `Switch to saved view "${sv.name}"`,
        onClick: (_e, evCx) => {
          applySavedView(sv, view, evCx);
          if (ovId) closeOverlay(ovId);
        },
      }),
    )
    .child(
      btn(t, `ov-saved-view-delete-${idx}`, "Delete", {
        danger: true,
        px: 7,
        py: 4,
        textSize: 10.5,
        tooltip: `Remove saved view "${sv.name}"`,
        onClick: (_e, evCx) => {
          if (checking()) return;
          deleteSavedView(sv.id);
          ov.status = `Removed "${sv.name}"`;
          ov.error = "";
          evCx.notify();
        },
      }),
    );
}

export function renderSavedViewsOverlay(view, _cx, t, _state, ov) {
  const p = props() || {};
  const ovId = p.overlay;
  const savedViews = getSavedViews();
  const previewSnap = captureCurrentViewSnapshot("Current", view);
  const { view: activeSv, modified: activeModified } = resolveActiveSavedView(savedViews, view);
  const hasFilters = hasActiveSidebarFilters(view, {
    machineFilter: shared(SHARED_KEYS.MACHINE_FILTER) || "all",
    effectiveProject: shared(SHARED_KEYS.PROJECT) || "all",
  });

  const body = v_flex()
    .id("ov-saved-views-body")
    .flex_1()
    .min_h(0)
    .gap(10)
    .child(renderCurrentStateCard(view, t, ov, previewSnap, hasFilters, activeSv))
    .when(Boolean(ov.error), (el) =>
      el.child(
        div()
          .id("ov-saved-views-error")
          .p(7)
          .rounded(6)
          .bg(t.blocked + "18")
          .text_size(11)
          .text_color(t.blocked)
          .child(ov.error),
      ),
    )
    .when(Boolean(ov.status), (el) =>
      el.child(
        div()
          .id("ov-saved-views-status")
          .p(7)
          .rounded(6)
          .bg(t.done + "18")
          .text_size(11)
          .text_color(t.done)
          .child(ov.status),
      ),
    )
    .child(
      v_flex()
        .id("ov-saved-views-list")
        .flex_1()
        .min_h(0)
        .gap(5)
        .overflow_y_scrollbar()
        .when(savedViews.length === 0, (el) =>
          el.child(
            div()
              .id("ov-saved-views-empty")
              .p(12)
              .rounded(7)
              .bg(t.surface)
              .border_1()
              .border_color(t.border)
              .text_size(11.5)
              .text_color(t.dim)
              .child("No saved views yet. Enter a name above to bookmark the current view and filters."),
          ),
        )
        .children(
          savedViews.map((sv, idx) =>
            renderSavedViewRow(view, t, ov, sv, idx, { ovId, activeSv, activeModified }),
          ),
        ),
    );

  const footer = h_flex()
    .flex_none()
    .justify_between()
    .items_center()
    .child(
      div()
        .text_size(10.5)
        .text_color(t.dim)
        .child("Slots #1-#3 map to team.saved-view-1..3 commands."),
    )
    .child(
      btn(t, "ov-saved-views-close", "Close", {
        px: 9,
        py: 4,
        textSize: 11,
        tooltip: "Close Saved Views dialog",
        onClick: () => ovId && closeOverlay(ovId),
      }),
    );

  return overlayShell(view, t, "Saved Views", body, footer);
}
