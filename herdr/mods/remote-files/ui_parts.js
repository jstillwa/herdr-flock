// Reusable UI primitives and sub-panels for the remote-files viewer mod.

import { div } from "gpui-kit";
import { v_flex, h_flex, Popup } from "gpui-base";
import { formatBytes } from "./paths.js";

export function actionBtn(t, id, label, opts = {}) {
  const {
    primary = false,
    danger = false,
    disabled = false,
    active = false,
    px = 9,
    py = 4,
    h = 26,
    textSize = 11.5,
    tooltip = "",
    onClick = null,
  } = opts;
  let bg = t.raised;
  let fg = t.foreground;
  let border = t.border;
  if (primary) {
    bg = t.solid;
    fg = t.solid_foreground;
    border = t.solid;
  } else if (danger) {
    bg = `${t.blocked}22`;
    fg = t.blocked;
    border = t.blocked;
  } else if (active) {
    bg = t.selected;
    border = t.accent;
  }

  return h_flex()
    .id(String(id))
    .h(h)
    .px(px)
    .py(py)
    .flex_none()
    .items_center()
    .justify_center()
    .rounded(6)
    .border_1()
    .border_color(border)
    .bg(bg)
    .text_size(textSize)
    .font_medium()
    .text_color(disabled ? t.dim : fg)
    .when(disabled, (el) => el.opacity(0.5))
    .when(!disabled, (el) =>
      el
        .cursor_pointer()
        .hover((s) => s.bg(primary ? t.solid : t.hover).opacity(primary ? 0.9 : 1))
        .on_mouse_down("left", (_e, cx) => cx.stop_propagation())
        .on_click((e, cx) => {
          cx?.stop_propagation?.();
          if (typeof onClick === "function") onClick(e, cx);
        }),
    )
    .when(Boolean(tooltip), (el) => el.tooltip(tooltip))
    .child(label);
}

export function badgePill(t, id, text, color = t.muted, bg = t.surface, tooltip = "") {
  return div()
    .id(String(id))
    .flex_none()
    .px(6)
    .py(2)
    .rounded(5)
    .border_1()
    .border_color(t.border)
    .bg(bg)
    .text_size(10.5)
    .font_medium()
    .text_color(color)
    .when(Boolean(tooltip), (el) => el.tooltip(tooltip))
    .child(text);
}

export function renderMachinePopup(t, { id, machine, availableMachines, open, onToggle, onSelect, onClose }) {
  const trigger = h_flex()
    .id(`${id}-trigger`)
    .h(28)
    .px(9)
    .gap(5)
    .flex_none()
    .items_center()
    .rounded(6)
    .border_1()
    .border_color(open ? t.accent : t.border)
    .bg(t.raised)
    .text_size(11.5)
    .font_semibold()
    .text_color(machine ? t.accent : t.muted)
    .cursor_pointer()
    .tooltip("Select remote hc machine")
    .hover((s) => s.bg(t.hover))
    .on_mouse_down("left", (_e, cx) => cx.stop_propagation())
    .on_click((_e, cx) => {
      cx?.stop_propagation?.();
      if (typeof onToggle === "function") onToggle(cx);
    })
    .child(machine || "Select machine")
    .child(div().text_size(9.5).text_color(t.dim).child("v"));

  const rows = availableMachines.length > 0 ? availableMachines.length : 1;
  const listHeight = Math.max(44, Math.min(200, rows * 30 + 8));

  return Popup.new(`${id}-popup`, trigger)
    .anchor("bottom_left")
    .when(open, (el) =>
      el.content(
        v_flex()
          .id(`${id}-menu`)
          .w(220)
          .rounded(8)
          .border_1()
          .border_color(t.border)
          .bg(t.popover)
          .shadow_lg()
          .on_mouse_down("left", (_e, cx) => cx.stop_propagation())
          .on_mouse_down_out((_e, cx) => {
            if (typeof onClose === "function") onClose(cx);
          })
          .child(
            v_flex()
              .id(`${id}-scroll`)
              .h(listHeight)
              .p(4)
              .gap(2)
              .overflow_y_scrollbar()
              .when(availableMachines.length === 0, (list) =>
                list.child(
                  div()
                    .id(`${id}-empty`)
                    .p(8)
                    .text_size(11.5)
                    .text_color(t.dim)
                    .child("No remote machines connected"),
                ),
              )
              .when(availableMachines.length > 0, (list) =>
                list.children(
                  availableMachines.map((m, idx) =>
                    h_flex()
                      .id(`${id}-item-${idx}`)
                      .h(28)
                      .px(8)
                      .gap(6)
                      .flex_none()
                      .items_center()
                      .rounded(5)
                      .bg(m.name === machine ? t.selected : t.background)
                      .text_size(11.5)
                      .text_color(m.layout === "unavailable" ? t.dim : t.foreground)
                      .cursor_pointer()
                      .hover((s) => s.bg(t.hover))
                      .tooltip(`Switch remote host to ${m.name} (${m.layout})`)
                      .on_click((_e, cx) => {
                        if (typeof onSelect === "function") onSelect(m.name, cx);
                      })
                      .child(div().flex_1().min_w(0).truncate().child(m.name))
                      .when(m.layout !== "ready", (row) =>
                        row.child(div().text_size(10).text_color(t.dim).child(m.layout)),
                      ),
                  ),
                ),
              ),
          ),
      ),
    );
}

export function renderConfirmBanner(t, confirm, handlers) {
  if (!confirm) return null;
  const actions = [];
  if (confirm.kind === "save-conflict") {
    actions.push(
      actionBtn(t, "rf-confirm-overwrite", "Overwrite", {
        danger: true,
        tooltip: "Overwrite remote file with your edits",
        onClick: (_e, cx) => handlers.onConfirmOverwriteSave(cx),
      }),
      actionBtn(t, "rf-confirm-reload", "Reload remote", {
        tooltip: "Discard local edits and reload from remote",
        onClick: (_e, cx) => handlers.onReloadDiscard(cx),
      }),
    );
  } else if (confirm.kind === "discard-edits") {
    actions.push(
      actionBtn(t, "rf-confirm-discard", "Discard & Reload", {
        danger: true,
        tooltip: "Discard unsaved edits and load from remote",
        onClick: (_e, cx) => handlers.onConfirmDiscard(cx),
      }),
    );
  } else if (confirm.kind === "download-exists") {
    actions.push(
      actionBtn(t, "rf-confirm-dl-overwrite", "Overwrite", {
        danger: true,
        tooltip: "Replace existing local file",
        onClick: (_e, cx) => handlers.onDownloadConfirmOverwrite(cx),
      }),
      actionBtn(t, "rf-confirm-dl-copy", "Save as copy", {
        primary: true,
        tooltip: "Save with a numbered suffix without overwriting",
        onClick: (_e, cx) => handlers.onDownloadAsCopy(cx),
      }),
      actionBtn(t, "rf-confirm-dl-folder", "Choose folder...", {
        tooltip: "Pick a different destination folder on this machine",
        onClick: (_e, cx) => handlers.onDownloadPickFolder(cx),
      }),
    );
  } else if (confirm.kind === "upload-exists") {
    actions.push(
      actionBtn(t, "rf-confirm-ul-overwrite", "Overwrite remote", {
        danger: true,
        tooltip: "Replace existing file on the remote machine",
        onClick: (_e, cx) => handlers.onUploadConfirmOverwrite(cx),
      }),
    );
  }
  actions.push(
    actionBtn(t, "rf-confirm-cancel", "Cancel", {
      tooltip: "Cancel confirmation",
      onClick: (_e, cx) => handlers.onCancelConfirm(cx),
    }),
  );

  return h_flex()
    .id("rf-confirm-banner")
    .flex_none()
    .px(12)
    .py(8)
    .gap(8)
    .items_center()
    .bg(`${t.working}18`)
    .border_b(1)
    .border_color(t.working)
    .on_mouse_down("left", (_e, cx) => cx.stop_propagation())
    .child(div().flex_1().min_w(0).text_size(12).font_medium().text_color(t.foreground).child(confirm.message))
    .children(actions);
}

export function renderTransferStrip(t, transfer, onCancel) {
  if (!transfer) return null;
  const total = Number(transfer.totalBytes) || 0;
  const done = Number(transfer.bytesDone) || 0;
  const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0;
  const verb = transfer.phase === "upload" ? "Uploading" : "Downloading";
  const chunkInfo =
    transfer.totalChunks > 1 ? ` (chunk ${transfer.chunk}/${transfer.totalChunks})` : "";
  const label = `${verb} ${transfer.name || ""}... ${formatBytes(done)} / ${formatBytes(total)} (${pct}%)${chunkInfo}`;

  return v_flex()
    .id("rf-transfer-strip")
    .flex_none()
    .px(12)
    .py(8)
    .gap(6)
    .bg(t.surface)
    .border_b(1)
    .border_color(t.border)
    .on_mouse_down("left", (_e, cx) => cx.stop_propagation())
    .child(
      h_flex()
        .gap(8)
        .items_center()
        .child(div().flex_1().min_w(0).truncate().text_size(11.5).text_color(t.foreground).child(label))
        .child(
          actionBtn(t, "rf-transfer-cancel", "Cancel", {
            h: 22,
            px: 8,
            textSize: 10.5,
            tooltip: "Cancel active transfer and discard temp file",
            onClick: (_e, cx) => onCancel(cx),
          }),
        ),
    )
    .child(
      div()
        .id("rf-transfer-progress")
        .w_full()
        .h(4)
        .rounded(2)
        .bg(t.raised)
        .overflow_hidden()
        .child(div().id("rf-transfer-fill").h_full().w(`${pct}%`).rounded(2).bg(t.accent)),
    );
}
