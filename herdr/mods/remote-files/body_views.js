// Header, toolbar, upload bar, and body view renderers for remote-files.

import { div } from "gpui-kit";
import { v_flex, h_flex, Input, Editor, TextView } from "gpui-base";
import { home, machines, props, settings } from "herdr";
import {
  basenamePosix,
  defaultDownloadDest,
  dirnamePosix,
  formatBytes,
  isMarkdownPath,
  languageForPath,
} from "./paths.js";
import { actionBtn, badgePill, renderMachinePopup } from "./ui_parts.js";

const SPIN = ["|", "/", "-", "\\"];

export function renderViewerHeader(view, t) {
  const remoteMachines = machines().filter((m) => typeof m?.name === "string" && m.name.length > 0);
  const parentDir = dirnamePosix(view.path);
  const canUp = Boolean(view.machine && view.path && view.path !== "/");
  return h_flex()
    .id("rf-header")
    .flex_none()
    .px(12)
    .py(8)
    .gap(6)
    .items_center()
    .bg(t.chrome)
    .border_b(1)
    .border_color(t.border)
    .child(
      renderMachinePopup(t, {
        id: "rf-machine",
        machine: view.machine,
        availableMachines: remoteMachines,
        open: view.machineMenuOpen,
        onToggle: (cx) => {
          view.machineMenuOpen = !view.machineMenuOpen;
          cx?.notify?.();
        },
        onClose: (cx) => {
          view.machineMenuOpen = false;
          cx?.notify?.();
        },
        onSelect: (name, cx) => {
          view.machineMenuOpen = false;
          if (name !== view.machine) {
            view.loadRemote(cx, {
              machineOverride: name,
              pathOverride: view.pathInput?.value?.() || view.path,
            });
          } else {
            cx?.notify?.();
          }
        },
      }),
    )
    .child(
      div()
        .id("rf-path-wrap")
        .flex_1()
        .min_w(0)
        .on_mouse_down("left", (_e, cx) => cx.stop_propagation())
        .child(Input.new(view.pathInput)),
    )
    .child(
      actionBtn(t, "rf-go", "Open", {
        tooltip: "Open path on remote machine",
        disabled: view.loading || !view.machine,
        onClick: (_e, cx) => view.loadRemote(cx, { pathOverride: view.pathInput?.value?.() }),
      }),
    )
    .child(
      actionBtn(t, "rf-up", "Parent", {
        tooltip: `Browse parent folder (${parentDir})`,
        disabled: view.loading || !canUp,
        onClick: (_e, cx) => view.loadRemote(cx, { pathOverride: parentDir }),
      }),
    )
    .child(
      actionBtn(t, "rf-reload", "Reload", {
        tooltip: "Reload from remote machine",
        disabled: view.loading || !view.machine,
        onClick: (_e, cx) => view.loadRemote(cx, { pathOverride: view.path }),
      }),
    )
    .when(Boolean(props()?.overlay), (el) =>
      el.child(
        actionBtn(t, "rf-close", "Close", {
          tooltip: "Close Remote Files viewer (Esc)",
          onClick: () => view._closeSelf(),
        }),
      ),
    );
}

function resolveFileKindLabel(fileKind, filePath, isMd) {
  if (fileKind === "text") {
    return isMd ? "Markdown" : `Text (${languageForPath(filePath)})`;
  }
  if (fileKind === "binary") return "Binary";
  if (fileKind === "large") return "Large file";
  if (fileKind === "dir") return "Folder";
  if (fileKind === "missing") return "Not found";
  return "Remote";
}

export function renderViewerToolbar(view, t) {
  const isText = view.fileKind === "text";
  const isMd = isText && isMarkdownPath(view.path);
  const busyTransfer = Boolean(view.transfer);
  const canDownload =
    Boolean(view.machine) &&
    !view.loading &&
    !busyTransfer &&
    (view.fileKind === "text" || view.fileKind === "binary" || view.fileKind === "large");
  const kindLabel = resolveFileKindLabel(view.fileKind, view.path, isMd);

  return h_flex()
    .id("rf-toolbar")
    .flex_none()
    .px(12)
    .py(6)
    .gap(6)
    .items_center()
    .bg(t.surface)
    .border_b(1)
    .border_color(t.border)
    .child(badgePill(t, "rf-kind-badge", kindLabel, t.muted, t.raised, "Detected file type"))
    .when(view.size !== null && view.fileKind !== "dir" && view.fileKind !== "missing", (el) =>
      el.child(
        badgePill(
          t,
          "rf-size-badge",
          formatBytes(view.size),
          t.dim,
          t.surface,
          view.sha256 ? `SHA-256: ${view.sha256}` : "Remote file size",
        ),
      ),
    )
    .when(Boolean(view.initialLine && view.path === view.initialPathForLine), (el) =>
      el.child(
        badgePill(
          t,
          "rf-line-badge",
          view.initialColumn ? `L${view.initialLine}:${view.initialColumn}` : `L${view.initialLine}`,
          t.accent,
          t.surface,
          "Line from clicked terminal link",
        ),
      ),
    )
    .when(view.dirty, (el) =>
      el.child(badgePill(t, "rf-dirty-badge", "Modified", t.working, `${t.working}18`, "Unsaved local edits")),
    )
    .when(isMd, (el) =>
      el
        .child(
          actionBtn(t, "rf-mode-rendered", "Rendered", {
            active: view.viewMode === "rendered",
            h: 24,
            px: 8,
            textSize: 11,
            tooltip: "View rendered Markdown",
            onClick: (_e, cx) => {
              view.viewMode = "rendered";
              cx?.notify?.();
            },
          }),
        )
        .child(
          actionBtn(t, "rf-mode-source", "Edit Source", {
            active: view.viewMode === "source",
            h: 24,
            px: 8,
            textSize: 11,
            tooltip: "Edit Markdown source",
            onClick: (_e, cx) => {
              view.viewMode = "source";
              view.editorState?.focus?.();
              cx?.notify?.();
            },
          }),
        ),
    )
    .when(isText && (!isMd || view.viewMode === "source"), (el) =>
      el.child(
        actionBtn(t, "rf-wrap-toggle", view.softWrap ? "Wrap: On" : "Wrap: Off", {
          active: view.softWrap,
          h: 24,
          px: 8,
          textSize: 11,
          tooltip: "Toggle soft line wrapping",
          onClick: (_e, cx) => {
            view.softWrap = !view.softWrap;
            view.editorState?.set_soft_wrap?.(view.softWrap);
            cx?.notify?.();
          },
        }),
      ),
    )
    .child(div().flex_1())
    .when(isText, (el) =>
      el.child(
        actionBtn(t, "rf-save", view.saving ? "Saving..." : "Save", {
          primary: view.dirty,
          disabled: !view.dirty || view.saving || view.loading || busyTransfer,
          h: 24,
          px: 10,
          textSize: 11,
          tooltip: "Save changes back to remote file (Cmd/Ctrl+S)",
          onClick: (_e, cx) => view.saveFile(cx),
        }),
      ),
    )
    .when(canDownload, (el) =>
      el
        .child(
          actionBtn(t, "rf-download", "Download", {
            h: 24,
            px: 9,
            textSize: 11,
            tooltip: `Download safely to ${defaultDownloadDest(home(), view.path)}`,
            onClick: (_e, cx) => view.startDownload(cx),
          }),
        )
        .child(
          actionBtn(t, "rf-download-to", "Save to...", {
            h: 24,
            px: 9,
            textSize: 11,
            tooltip: "Choose a local folder for download",
            onClick: (_e, cx) => view.pickDownloadFolderAndDownload(cx),
          }),
        ),
    )
    .child(
      actionBtn(t, "rf-upload", "Upload...", {
        disabled: !view.machine || view.loading || busyTransfer,
        h: 24,
        px: 9,
        textSize: 11,
        tooltip: "Pick a local file and upload safely to remote machine",
        onClick: (_e, cx) => view.pickFileForUpload(cx),
      }),
    );
}

export function renderUploadBar(view, t) {
  if (!view.uploadDraft) return null;
  const sameTarget = view.uploadDraft.dirDest === view.uploadDraft.replaceDest;
  return v_flex()
    .id("rf-upload-bar")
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
        .child(
          div()
            .flex_none()
            .text_size(11.5)
            .font_semibold()
            .text_color(t.foreground)
            .child(`Upload ${view.uploadDraft.localName} ->`),
        )
        .child(div().id("rf-upload-dest-wrap").flex_1().min_w(0).child(Input.new(view.uploadDestInput)))
        .when(!sameTarget, (el) =>
          el
            .child(
              actionBtn(t, "rf-upload-preset-dir", "Into folder", {
                h: 24,
                px: 8,
                textSize: 10.5,
                tooltip: `Set destination to ${view.uploadDraft.dirDest}`,
                onClick: (_e, cx) => {
                  view._setUploadDestValue(view.uploadDraft.dirDest);
                  cx?.notify?.();
                },
              }),
            )
            .child(
              actionBtn(t, "rf-upload-preset-replace", "Replace current", {
                h: 24,
                px: 8,
                textSize: 10.5,
                tooltip: `Set destination to ${view.uploadDraft.replaceDest}`,
                onClick: (_e, cx) => {
                  view._setUploadDestValue(view.uploadDraft.replaceDest);
                  cx?.notify?.();
                },
              }),
            ),
        )
        .child(
          actionBtn(t, "rf-upload-go", "Start Upload", {
            primary: true,
            disabled: Boolean(view.transfer),
            h: 24,
            px: 10,
            textSize: 11,
            tooltip: "Upload file in verified 4 MB chunks",
            onClick: (_e, cx) => view.executeUpload(cx),
          }),
        )
        .child(
          actionBtn(t, "rf-upload-cancel", "Cancel", {
            h: 24,
            px: 8,
            textSize: 11,
            tooltip: "Cancel upload setup",
            onClick: (_e, cx) => {
              view.uploadDraft = null;
              cx?.notify?.();
            },
          }),
        ),
    );
}

export function renderViewerBody(view, t) {
  if (view.loading) {
    return v_flex()
      .id("rf-body-loading")
      .flex_1()
      .min_h(0)
      .items_center()
      .justify_center()
      .gap(8)
      .child(div().text_size(14).text_color(t.accent).frames(SPIN, 100).child(SPIN[0]))
      .child(div().text_size(12.5).text_color(t.muted).child(`Loading ${view.pendingLoad?.path || view.path} from ${view.pendingLoad?.machine || view.machine}...`));
  }

  if (view.fileKind === "error") {
    return v_flex()
      .id("rf-body-error")
      .flex_1()
      .min_h(0)
      .p(24)
      .gap(12)
      .items_start()
      .child(div().text_size(14).font_semibold().text_color(t.blocked).child("Unable to open remote path"))
      .child(div().text_size(12).text_color(t.muted).child(view.errorMsg || "Unknown error"))
      .child(
        actionBtn(t, "rf-retry", "Retry", {
          primary: true,
          tooltip: "Retry loading remote path",
          onClick: (_e, cx) => view.loadRemote(cx, { pathOverride: view.path, force: true }),
        }),
      );
  }

  if (view.fileKind === "missing") {
    return v_flex()
      .id("rf-body-missing")
      .flex_1()
      .min_h(0)
      .p(24)
      .gap(12)
      .items_start()
      .child(div().text_size(14).font_semibold().text_color(t.foreground).child("File does not exist on remote"))
      .child(div().text_size(12).text_color(t.muted).child(`${view.machine}:${view.path}`))
      .child(
        h_flex()
          .gap(8)
          .child(
            actionBtn(t, "rf-create-new", "Create new text file", {
              primary: true,
              tooltip: "Open empty editor and save to create this remote file",
              onClick: (_e, cx) => view.createNewTextFile(cx),
            }),
          )
          .child(
            actionBtn(t, "rf-upload-here", "Upload local file here...", {
              tooltip: "Pick a local file to upload to this remote path",
              onClick: (_e, cx) => view.pickFileForUpload(cx),
            }),
          ),
      );
  }

  if (view.fileKind === "dir") {
    const parent = dirnamePosix(view.path);
    return v_flex()
      .id("rf-body-dir")
      .flex_1()
      .min_h(0)
      .overflow_y_scrollbar()
      .p(8)
      .gap(2)
      .when(view.path !== "/", (el) =>
        el.child(
          h_flex()
            .id("rf-dir-up")
            .h(28)
            .px(10)
            .gap(8)
            .items_center()
            .rounded(6)
            .cursor_pointer()
            .hover((s) => s.bg(t.hover))
            .tooltip(`Go to parent folder (${parent})`)
            .on_click((_e, cx) => view.loadRemote(cx, { pathOverride: parent }))
            .child(badgePill(t, "rf-dir-up-tag", "dir", t.accent, `${t.accent}18`))
            .child(div().text_size(12).text_color(t.foreground).child("..")),
        ),
      )
      .when(view.dirEntries.length === 0, (el) =>
        el.child(div().id("rf-dir-empty").p(12).text_size(12).text_color(t.dim).child("Empty directory.")),
      )
      .children(
        view.dirEntries.map((entry, idx) =>
          h_flex()
            .id(`rf-dir-entry-${idx}`)
            .h(28)
            .px(10)
            .gap(8)
            .flex_none()
            .items_center()
            .rounded(6)
            .cursor_pointer()
            .hover((s) => s.bg(t.hover))
            .tooltip(entry.kind === "dir" ? `Open folder ${entry.path}` : `Open file ${entry.path}`)
            .on_click((_e, cx) => view.loadRemote(cx, { pathOverride: entry.path }))
            .child(
              badgePill(
                t,
                `rf-dir-tag-${idx}`,
                entry.kind === "dir" ? "dir" : "file",
                entry.kind === "dir" ? t.accent : t.muted,
                entry.kind === "dir" ? `${t.accent}18` : t.surface,
              ),
            )
            .child(div().flex_1().min_w(0).truncate().text_size(12).text_color(t.foreground).child(entry.name)),
        ),
      );
  }

  if (view.fileKind === "binary" || view.fileKind === "large") {
    const headline =
      view.fileKind === "binary"
        ? "Binary file (no text preview)"
        : `Large file (${formatBytes(view.size)}) - download to inspect locally`;
    return v_flex()
      .id("rf-body-binary")
      .flex_1()
      .min_h(0)
      .p(24)
      .gap(12)
      .items_start()
      .child(div().text_size(14).font_semibold().text_color(t.foreground).child(headline))
      .child(div().text_size(12).text_color(t.muted).child(`Path: ${view.machine}:${view.path}`))
      .when(view.size !== null, (el) =>
        el.child(div().text_size(12).text_color(t.muted).child(`Size: ${formatBytes(view.size)} (${view.size} bytes)`)),
      )
      .when(Boolean(view.sha256), (el) =>
        el.child(div().text_size(11.5).text_color(t.dim).child(`SHA-256: ${view.sha256}`)),
      )
      .child(
        h_flex()
          .gap(8)
          .pt(4)
          .child(
            actionBtn(t, "rf-bin-download", `Download to ${basenamePosix(view.path)}`, {
              primary: true,
              disabled: Boolean(view.transfer),
              tooltip: `Download safely in 4 MB verified chunks to ${defaultDownloadDest(home(), view.path)}`,
              onClick: (_e, cx) => view.startDownload(cx),
            }),
          )
          .child(
            actionBtn(t, "rf-bin-download-to", "Save to folder...", {
              disabled: Boolean(view.transfer),
              tooltip: "Choose destination folder on this machine",
              onClick: (_e, cx) => view.pickDownloadFolderAndDownload(cx),
            }),
          )
          .child(
            actionBtn(t, "rf-bin-upload", "Upload replacement...", {
              disabled: Boolean(view.transfer),
              tooltip: "Upload a local file to this remote machine",
              onClick: (_e, cx) => view.pickFileForUpload(cx),
            }),
          ),
      );
  }

  if (view.fileKind === "text") {
    const currentText = view.editorState ? view.editorState.value() : view.loadedText || "";
    if (isMarkdownPath(view.path) && view.viewMode === "rendered") {
      return v_flex()
        .id("rf-body-markdown")
        .flex_1()
        .min_h(0)
        .overflow_y_scrollbar()
        .p(16)
        .bg(t.background)
        .child(
          TextView.markdown("rf-markdown-view", currentText || "*Empty markdown file*")
            .raw_html(false)
            .selectable(true)
            .w_full()
            .text_size(13)
            .text_color(t.foreground),
        );
    }
    const font = settings() || {};
    return div()
      .id("rf-body-editor")
      .flex_1()
      .min_h(0)
      .bg(t.background)
      .child(
        Editor.new(view.editorState)
          .font_family(font.font_family || "monospace")
          .text_size(12.5)
          .size_full(),
      );
  }

  return v_flex()
    .id("rf-body-idle")
    .flex_1()
    .min_h(0)
    .items_center()
    .justify_center()
    .child(div().text_size(12.5).text_color(t.dim).child("Choose a remote machine and path above."));
}
