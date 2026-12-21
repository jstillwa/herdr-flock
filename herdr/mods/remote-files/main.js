// Remote Files Herdr mod: view, edit/save, download, and upload remote files over hc.

import { View, div } from "gpui-kit";
import { v_flex, h_flex, InputState, EditorState } from "gpui-base";
import {
  checking,
  closeOverlay,
  focused,
  home,
  machines,
  pickFiles,
  pickFolder,
  props,
  settings,
  spaces,
  terminals,
  theme,
} from "herdr";
import {
  basenamePosix,
  defaultDownloadDest,
  dirnamePosix,
  formatBytes,
  isMarkdownPath,
  joinPosix,
  languageForPath,
  makeCopyPath,
  offsetForLineCol,
  resolveRemoteLinkPath,
} from "./paths.js";
import {
  downloadRemoteFile,
  makeSleepFn,
  readRemoteFileForView,
  saveRemoteTextFile,
  uploadLocalFile,
} from "./transfer.js";
import { actionBtn, renderConfirmBanner, renderTransferStrip } from "./ui_parts.js";
import {
  renderUploadBar,
  renderViewerBody,
  renderViewerHeader,
  renderViewerToolbar,
} from "./body_views.js";

function syntaxTheme(t) {
  return {
    keyword: t.ansi5,
    string: t.ansi2,
    comment: t.dim,
    function: t.ansi4,
    type: t.ansi3,
    number: t.ansi1,
    constant: t.ansi6,
  };
}

function getFocusedTerminalInfo() {
  const f = typeof focused === "function" ? focused() : null;
  const addr = String(f?.shown || f?.terminal || f?.agent || f?.address || "").trim();
  const term = addr && typeof terminals === "function" ? (terminals() || []).find((t) => t?.address === addr) : null;
  const cwd = String(f?.cwd || term?.cwd || "").trim();
  const slashIdx = addr.indexOf("/");
  const addrMachine = slashIdx > 0 ? addr.slice(0, slashIdx) : "";
  const remoteMachine = addrMachine && addrMachine !== "local" ? addrMachine : "";
  return {
    addr,
    cwd,
    remoteMachine,
    isLocal: Boolean(addr && !remoteMachine),
  };
}

function pickInitialMachine(propMachine, focusedInfo = null) {
  if (typeof propMachine === "string" && propMachine.trim()) return propMachine.trim();
  if (focusedInfo?.remoteMachine) return focusedInfo.remoteMachine;
  const activeSpace = spaces().find((s) => s.active && s.machine);
  if (activeSpace?.machine) return activeSpace.machine;
  const ready = machines().find((m) => m.name && m.layout === "ready");
  if (ready?.name) return ready.name;
  const anyRemote = machines().find((m) => m.name);
  return anyRemote?.name || "";
}

function pickInitialPath(p, chosenMachine, focusedInfo) {
  const explicitRaw =
    typeof p?.path === "string" && p.path.trim()
      ? p.path.trim()
      : (typeof p?.args?.path === "string" && p.args.path.trim() ? p.args.path.trim() : "");

  const focusedCwdForMachine =
    focusedInfo?.cwd &&
    !focusedInfo.isLocal &&
    (!chosenMachine || !focusedInfo.remoteMachine || focusedInfo.remoteMachine === chosenMachine)
      ? focusedInfo.cwd
      : "";

  const activeSpaceFolder =
    spaces()
      .find((s) => s.active && s.machine && (!chosenMachine || s.machine === chosenMachine) && typeof s.folder === "string" && s.folder.trim())
      ?.folder?.trim() || "";

  const baseCwd =
    (typeof p?.cwd === "string" && p.cwd.trim()) ||
    focusedCwdForMachine ||
    activeSpaceFolder ||
    "";

  let propLine = typeof p?.line === "number" ? p.line : null;
  let propCol = typeof p?.column === "number" ? p.column : null;

  if (explicitRaw) {
    if (p?.raw !== undefined && (explicitRaw.startsWith("/") || explicitRaw === "~" || explicitRaw.startsWith("~/"))) {
      return { path: explicitRaw, line: propLine, column: propCol, explicit: true };
    }
    let cleanRaw = explicitRaw;
    if (propLine === null && !/^file:\/\//i.test(cleanRaw)) {
      const dm = /^(.*?)(?:#L(\d+)(?:C(\d+)|(?:-L?|\.\.)\d+)?|:(\d+)(?::(\d+)|-\d+)?)$/i.exec(cleanRaw);
      if (dm && dm[1]) {
        cleanRaw = dm[1];
        const rawLine = dm[2] || dm[4];
        const rawCol = dm[3] || dm[5];
        if (rawLine) {
          const nLine = Number(rawLine);
          if (Number.isFinite(nLine) && nLine >= 1) propLine = Math.floor(nLine);
        }
        if (propLine !== null && rawCol) {
          const nCol = Number(rawCol);
          if (Number.isFinite(nCol) && nCol >= 1) propCol = Math.floor(nCol);
        }
      }
    }
    const resolved = resolveRemoteLinkPath(
      { kind: "file", raw: cleanRaw, path: null, line: propLine, column: propCol },
      { cwd: baseCwd },
    );
    return {
      path: resolved.path || cleanRaw,
      line: resolved.line ?? propLine,
      column: resolved.column ?? propCol,
      explicit: true,
    };
  }

  if (focusedCwdForMachine) {
    return { path: focusedCwdForMachine, line: null, column: null, explicit: false };
  }
  if (activeSpaceFolder) {
    return { path: activeSpaceFolder, line: null, column: null, explicit: false };
  }
  return { path: "~", line: null, column: null, explicit: false };
}

export default class RemoteFilesView extends View {
  init(_props, cx) {
    const rawArgProps =
      typeof _props === "string" && _props.trim()
        ? { path: _props.trim() }
        : (_props && typeof _props === "object" ? _props : {});
    const p = { ...rawArgProps, ...(props() || {}) };
    const focusedInfo = getFocusedTerminalInfo();
    this.machine = pickInitialMachine(p.machine, focusedInfo);
    const initial = pickInitialPath(p, this.machine, focusedInfo);
    this.path = initial.path;
    this.initialLine = initial.line;
    this.initialColumn = initial.column;
    this.initialPathForLine = this.path;
    this.lineApplied = false;

    this.pathVal = this.path;
    this.uploadDestVal = "";
    this.machineMenuOpen = false;
    this.loading = false;
    this.saving = false;
    this.fileKind = "idle"; // idle | text | dir | binary | large | missing | error
    this.viewMode = isMarkdownPath(this.path) ? "rendered" : "source";
    this.softWrap = isMarkdownPath(this.path);
    this.size = null;
    this.sha256 = "";
    this.loadedText = null;
    this.dirty = false;
    this.dirEntries = [];
    this.errorMsg = "";
    this.statusMsg = "";
    this.pendingConfirm = null;
    this.pendingLoad = null;
    this.uploadDraft = null;
    this.transfer = null;
    this.loadSeq = 0;
    this.opSeq = 0;
    this._hydrating = false;

    this.focusHandle = cx.focus_handle();
    this.pathInput = InputState.new({ placeholder: "/remote/path/to/file", value: this.path });
    this.pathInput.on("change", (_ev, evCx) => {
      if (this._hydrating) return;
      this.pathVal = this.pathInput.value();
      evCx?.notify?.();
    });
    this.pathInput.on("submit", (_ev, evCx) => {
      this.loadRemote(evCx, { pathOverride: this.pathInput.value() });
    });

    this.uploadDestInput = InputState.new({ placeholder: "/remote/destination/path", value: "" });
    this.uploadDestInput.on("change", (_ev, evCx) => {
      if (this._hydrating) return;
      this.uploadDestVal = this.uploadDestInput.value();
      evCx?.notify?.();
    });
    this.uploadDestInput.on("submit", (_ev, evCx) => {
      this.executeUpload(evCx);
    });

    this.editorState = this._makeEditorState(languageForPath(this.path), "", this.softWrap);

    if (!initial.explicit && !checking()) {
      this.pathInput.focus?.();
    }

    if (!checking() && this.machine) {
      this.loadRemote(cx, { pathOverride: this.path });
    }
  }

  _makeEditorState(language, value, softWrap) {
    const t = theme();
    const s = settings() || {};
    const ed = EditorState.new({
      language,
      value,
      readonly: false,
      line_numbers: true,
      soft_wrap: Boolean(softWrap),
      font_family: s.font_family || "monospace",
      font_size: 12.5,
      syntax: syntaxTheme(t),
    });
    ed.on("change", (_ev, evCx) => {
      if (this._hydrating) return;
      const cur = ed.value();
      this.dirty = this.loadedText === null ? cur.length > 0 : cur !== this.loadedText;
      this.statusMsg = "";
      this.errorMsg = "";
      evCx?.notify?.();
    });
    return ed;
  }

  _setPathInputValue(val) {
    this.pathVal = val;
    this._hydrating = true;
    try {
      this.pathInput?.set_value(val);
    } finally {
      this._hydrating = false;
    }
  }

  _setUploadDestValue(val) {
    this.uploadDestVal = val;
    this._hydrating = true;
    try {
      this.uploadDestInput?.set_value(val);
    } finally {
      this._hydrating = false;
    }
  }

  async close() {
    if (this.transfer) this.transfer.cancelled = true;
    try {
      this.editorState?.release?.();
    } catch {
      // ignore
    }
    try {
      this.pathInput?.release?.();
    } catch {
      // ignore
    }
    try {
      this.uploadDestInput?.release?.();
    } catch {
      // ignore
    }
  }

  loadRemote(cx, { machineOverride = null, pathOverride = null, force = false } = {}) {
    if (checking()) return;
    const nextMachine = String(machineOverride ?? this.machine ?? "").trim();
    const nextPath = String(pathOverride ?? this.pathVal ?? this.path ?? "").trim() || "~";
    if (this.dirty && !force) {
      this.pendingConfirm = {
        kind: "discard-edits",
        nextMachine,
        nextPath,
        message:
          nextMachine && nextMachine !== this.machine
            ? `You have unsaved edits. Discard changes and switch to ${nextMachine}?`
            : "You have unsaved edits. Discard changes and load from remote?",
      };
      cx?.notify?.();
      return;
    }
    if (!nextMachine) {
      this.fileKind = "error";
      this.errorMsg = "Select a remote hc machine first.";
      cx?.notify?.();
      return;
    }

    const seq = ++this.loadSeq;
    this.pendingLoad = { machine: nextMachine, path: nextPath };
    this.loading = true;
    this.errorMsg = "";
    this.statusMsg = "";
    this.pendingConfirm = null;
    cx?.notify?.();

    cx.spawn(async (asyncCx) => {
      try {
        const res = await readRemoteFileForView(nextMachine, nextPath, {
          sleep: makeSleepFn(asyncCx),
        });
        if (this.loadSeq !== seq) return;
        this.loading = false;
        this.pendingLoad = null;
        if (!res || res.skipped) return;

        if (!res.ok) {
          this.machine = nextMachine;
          this.path = nextPath;
          this._setPathInputValue(nextPath);
          this.fileKind = "error";
          this.loadedText = null;
          this.dirEntries = [];
          this.size = null;
          this.sha256 = "";
          this.dirty = false;
          this.errorMsg = res.error || "Failed to read remote path";
          asyncCx.notify();
          return;
        }

        const resolved = res.resolvedPath || nextPath;
        this.machine = nextMachine;
        this.path = resolved;
        this._setPathInputValue(resolved);
        this.size = res.size ?? null;
        this.sha256 = res.sha256 || "";
        this.dirty = false;

        if (res.kind === "text") {
          this.fileKind = "text";
          this.loadedText = res.text;
          this.dirEntries = [];
          const isMd = isMarkdownPath(resolved);
          this.viewMode = isMd ? "rendered" : "source";
          this.softWrap = isMd;
          this.editorState?.release?.();
          this.editorState = this._makeEditorState(languageForPath(resolved), res.text, this.softWrap);
          if (!this.lineApplied && this.initialLine && typeof this.editorState.set_selected_range === "function") {
            const pos = offsetForLineCol(res.text, this.initialLine, this.initialColumn);
            this.editorState.set_selected_range({ start: pos, end: pos });
            this.lineApplied = true;
          }
        } else if (res.kind === "dir") {
          this.fileKind = "dir";
          this.loadedText = null;
          this.dirEntries = res.entries || [];
          this.errorMsg = res.error || "";
        } else if (res.kind === "binary" || res.kind === "large" || res.kind === "missing") {
          this.fileKind = res.kind;
          this.loadedText = null;
          this.dirEntries = [];
        }
      } catch (e) {
        if (this.loadSeq !== seq) return;
        this.loading = false;
        this.pendingLoad = null;
        this.machine = nextMachine;
        this.path = nextPath;
        this._setPathInputValue(nextPath);
        this.fileKind = "error";
        this.loadedText = null;
        this.dirEntries = [];
        this.size = null;
        this.sha256 = "";
        this.dirty = false;
        this.errorMsg = String(e?.message || e || "Failed to load remote file");
      } finally {
        if (this.loadSeq === seq) asyncCx.notify();
      }
    });
  }

  createNewTextFile(cx) {
    if (checking()) return;
    this.fileKind = "text";
    this.loadedText = null;
    this.sha256 = "";
    this.size = 0;
    this.dirty = true;
    this.viewMode = "source";
    this.pendingConfirm = null;
    this.errorMsg = "";
    this.statusMsg = "Editing new file (not saved yet)";
    this.editorState?.release?.();
    this.editorState = this._makeEditorState(languageForPath(this.path), "", isMarkdownPath(this.path));
    this.editorState.focus?.();
    cx?.notify?.();
  }

  saveFile(cx, { forceOverwrite = false } = {}) {
    if (
      checking() ||
      this.saving ||
      this.loading ||
      this.fileKind !== "text" ||
      !this.machine ||
      (!this.dirty && !forceOverwrite)
    ) {
      return;
    }
    const newText = this.editorState ? this.editorState.value() : "";
    const machine = this.machine;
    const targetPath = this.path;
    const expectedText = this.loadedText;
    const expectedSha256 = this.sha256;
    const loadSeq = this.loadSeq;
    const seq = ++this.opSeq;

    this.saving = true;
    this.errorMsg = "";
    this.statusMsg = "";
    this.pendingConfirm = null;
    cx?.notify?.();

    cx.spawn(async (asyncCx) => {
      try {
        const res = await saveRemoteTextFile(machine, targetPath, newText, {
          expectedText,
          expectedSha256,
          forceOverwrite,
          reqSeq: seq,
          sleep: makeSleepFn(asyncCx),
        });
        if (res?.skipped) return;
        const sameDoc =
          this.loadSeq === loadSeq &&
          this.machine === machine &&
          this.path === targetPath &&
          this.fileKind === "text";
        if (!sameDoc) {
          if (!res?.ok) {
            this.errorMsg = res?.error || "Save failed";
          } else {
            this.statusMsg = `Saved to ${machine}:${targetPath} (${formatBytes(res.size)})`;
          }
          return;
        }
        if (res?.conflict) {
          this.pendingConfirm = { kind: "save-conflict", message: res.error };
        } else if (!res?.ok) {
          this.errorMsg = res?.error || "Save failed";
        } else {
          this.loadedText = newText;
          const curText = this.editorState ? this.editorState.value() : newText;
          this.dirty = curText !== newText;
          this.size = res.size;
          this.sha256 = res.sha256 || "";
          this.statusMsg = `Saved to ${machine}:${targetPath} (${formatBytes(res.size)})`;
        }
      } catch (e) {
        this.errorMsg = String(e?.message || e || "Save failed");
      } finally {
        this.saving = false;
        asyncCx.notify();
      }
    });
  }

  startDownload(cx, { destOverride = null, overwrite = false } = {}) {
    if (checking() || this.transfer || !this.machine) return;
    const dest = destOverride || defaultDownloadDest(home(), this.path);
    const machine = this.machine;
    const remotePath = this.path;
    const transfer = {
      phase: "download",
      name: basenamePosix(remotePath),
      bytesDone: 0,
      totalBytes: this.size ?? 0,
      chunk: 0,
      totalChunks: 0,
      cancelled: false,
    };
    this.transfer = transfer;
    this.errorMsg = "";
    this.statusMsg = "";
    this.pendingConfirm = null;
    cx?.notify?.();

    cx.spawn(async (asyncCx) => {
      try {
        const res = await downloadRemoteFile(machine, remotePath, dest, {
          overwrite,
          sleep: makeSleepFn(asyncCx),
          onProgress: (prog) => {
            if (this.transfer !== transfer) return;
            Object.assign(transfer, prog);
            asyncCx.notify();
          },
          isCancelled: () => Boolean(transfer.cancelled),
        });
        if (this.transfer === transfer) this.transfer = null;
        if (res?.skipped) return;
        if (res?.exists) {
          this.pendingConfirm = {
            kind: "download-exists",
            dest: res.dest,
            copyIndex: 1,
            message: `File already exists at ${res.dest}`,
          };
        } else if (res?.cancelled) {
          this.statusMsg = "Download cancelled (no partial file left)";
        } else if (!res?.ok) {
          this.errorMsg = res?.error || "Download failed";
        } else {
          this.statusMsg = `Downloaded ${res.path} (${formatBytes(res.size)}, SHA-256 verified)`;
        }
      } catch (e) {
        if (this.transfer === transfer) this.transfer = null;
        this.errorMsg = String(e?.message || e || "Download failed");
      } finally {
        asyncCx.notify();
      }
    });
  }

  pickDownloadFolderAndDownload(cx) {
    if (checking() || this.transfer) return;
    cx.spawn(async (asyncCx) => {
      try {
        const folder = await pickFolder({ prompt: "Save download into folder" });
        if (!folder) return;
        const dest = joinPosix(folder, basenamePosix(this.path) || "download");
        this.startDownload(asyncCx, { destOverride: dest, overwrite: false });
      } catch (e) {
        this.errorMsg = String(e?.message || e || "Folder picker failed");
        asyncCx.notify();
      }
    });
  }

  pickFileForUpload(cx) {
    if (checking() || this.transfer || !this.machine) return;
    cx.spawn(async (asyncCx) => {
      try {
        const picked = await pickFiles({ prompt: "Choose local file to upload", multiple: false });
        const localSrc = Array.isArray(picked) ? picked[0] : null;
        if (!localSrc) return;
        const localName = basenamePosix(localSrc);
        let defaultDest = this.path;
        if (this.fileKind === "dir") {
          defaultDest = joinPosix(this.path, localName);
        } else if (this.fileKind !== "missing") {
          defaultDest = joinPosix(dirnamePosix(this.path), localName);
        }
        this.uploadDraft = {
          localSrc,
          localName,
          dirDest: joinPosix(this.fileKind === "dir" ? this.path : dirnamePosix(this.path), localName),
          replaceDest: this.fileKind === "dir" ? joinPosix(this.path, localName) : this.path,
        };
        this._setUploadDestValue(defaultDest);
        this.pendingConfirm = null;
        this.errorMsg = "";
        asyncCx.notify();
      } catch (e) {
        this.errorMsg = String(e?.message || e || "File picker failed");
        asyncCx.notify();
      }
    });
  }

  executeUpload(cx, { overwrite = false, destOverride = null } = {}) {
    if (checking() || this.transfer || !this.uploadDraft || !this.machine) return;
    const remoteDest = String(destOverride ?? this.uploadDestVal ?? this.uploadDraft.dirDest ?? "").trim();
    if (!remoteDest) {
      this.errorMsg = "Remote destination path is required.";
      cx?.notify?.();
      return;
    }
    const localSrc = this.uploadDraft.localSrc;
    const machine = this.machine;
    const transfer = {
      phase: "upload",
      name: this.uploadDraft.localName,
      bytesDone: 0,
      totalBytes: 0,
      chunk: 0,
      totalChunks: 0,
      cancelled: false,
    };
    this.transfer = transfer;
    this.errorMsg = "";
    this.statusMsg = "";
    this.pendingConfirm = null;
    cx?.notify?.();

    cx.spawn(async (asyncCx) => {
      try {
        const res = await uploadLocalFile(machine, localSrc, remoteDest, {
          overwrite,
          sleep: makeSleepFn(asyncCx),
          onProgress: (prog) => {
            if (this.transfer !== transfer) return;
            Object.assign(transfer, prog);
            asyncCx.notify();
          },
          isCancelled: () => Boolean(transfer.cancelled),
        });
        if (this.transfer === transfer) this.transfer = null;
        if (res?.skipped) return;
        if (res?.exists) {
          this.pendingConfirm = {
            kind: "upload-exists",
            dest: res.dest,
            message: `Remote file already exists at ${res.dest}`,
          };
        } else if (res?.cancelled) {
          this.statusMsg = "Upload cancelled (no partial file left)";
        } else if (!res?.ok) {
          this.errorMsg = res?.error || "Upload failed";
        } else {
          this.uploadDraft = null;
          this.statusMsg = `Uploaded to ${machine}:${res.path} (${formatBytes(res.size)}, SHA-256 verified)`;
          if (res.path === this.path && !this.dirty) {
            this.loadRemote(asyncCx, { pathOverride: res.path, force: true });
          }
        }
      } catch (e) {
        if (this.transfer === transfer) this.transfer = null;
        this.errorMsg = String(e?.message || e || "Upload failed");
      } finally {
        asyncCx.notify();
      }
    });
  }

  _closeSelf() {
    const ov = props()?.overlay;
    if (ov) closeOverlay(ov);
  }

  render() {
    const t = theme();
    const confirmEl = renderConfirmBanner(t, this.pendingConfirm, {
      onConfirmOverwriteSave: (cx) => this.saveFile(cx, { forceOverwrite: true }),
      onReloadDiscard: (cx) => this.loadRemote(cx, { pathOverride: this.path, force: true }),
      onConfirmDiscard: (cx) =>
        this.loadRemote(cx, {
          machineOverride: this.pendingConfirm?.nextMachine,
          pathOverride: this.pendingConfirm?.nextPath,
          force: true,
        }),
      onDownloadConfirmOverwrite: (cx) =>
        this.startDownload(cx, { destOverride: this.pendingConfirm?.dest, overwrite: true }),
      onDownloadAsCopy: (cx) => {
        const nextDest = makeCopyPath(this.pendingConfirm?.dest || "", this.pendingConfirm?.copyIndex || 1);
        this.startDownload(cx, { destOverride: nextDest, overwrite: false });
      },
      onDownloadPickFolder: (cx) => this.pickDownloadFolderAndDownload(cx),
      onUploadConfirmOverwrite: (cx) =>
        this.executeUpload(cx, { overwrite: true, destOverride: this.pendingConfirm?.dest }),
      onCancelConfirm: (cx) => {
        this.pendingConfirm = null;
        cx?.notify?.();
      },
    });
    const transferEl = renderTransferStrip(t, this.transfer, (cx) => {
      if (this.transfer) this.transfer.cancelled = true;
      cx?.notify?.();
    });

    return v_flex()
      .id("remote-files-root")
      .track_focus(this.focusHandle)
      .on_key_down((e, cx) => {
        const key = String(e?.key || "").toLowerCase();
        if (key === "escape") {
          if (this.machineMenuOpen) {
            this.machineMenuOpen = false;
            cx?.notify?.();
          } else if (this.pendingConfirm) {
            this.pendingConfirm = null;
            cx?.notify?.();
          } else if (this.uploadDraft) {
            this.uploadDraft = null;
            cx?.notify?.();
          } else {
            this._closeSelf();
          }
          cx?.stop_propagation?.();
        } else if (key === "s" && (e?.modifiers?.platform || e?.modifiers?.control)) {
          this.saveFile(cx);
          cx?.stop_propagation?.();
        }
      })
      .size_full()
      .min_h(0)
      .overflow_hidden()
      .bg(t.background)
      .text_color(t.foreground)
      .child(renderViewerHeader(this, t))
      .child(renderViewerToolbar(this, t))
      .when(Boolean(this.uploadDraft), (el) => el.child(renderUploadBar(this, t)))
      .when(Boolean(confirmEl), (el) => el.child(confirmEl))
      .when(Boolean(transferEl), (el) => el.child(transferEl))
      .when(Boolean(this.errorMsg && this.fileKind !== "error"), (el) =>
        el.child(
          h_flex()
            .id("rf-error-banner")
            .flex_none()
            .px(12)
            .py(6)
            .gap(8)
            .items_center()
            .bg(`${t.blocked}18`)
            .border_b(1)
            .border_color(t.blocked)
            .on_mouse_down("left", (_e, cx) => cx.stop_propagation())
            .child(div().flex_1().min_w(0).text_size(11.5).text_color(t.blocked).child(this.errorMsg))
            .child(
              actionBtn(t, "rf-err-dismiss", "Dismiss", {
                h: 20,
                px: 6,
                textSize: 10,
                tooltip: "Dismiss error banner",
                onClick: (_e, cx) => {
                  this.errorMsg = "";
                  cx?.notify?.();
                },
              }),
            ),
        ),
      )
      .when(Boolean(this.statusMsg), (el) =>
        el.child(
          h_flex()
            .id("rf-status-banner")
            .flex_none()
            .px(12)
            .py(5)
            .gap(8)
            .items_center()
            .bg(`${t.done}14`)
            .border_b(1)
            .border_color(t.border)
            .on_mouse_down("left", (_e, cx) => cx.stop_propagation())
            .child(div().flex_1().min_w(0).truncate().text_size(11.5).text_color(t.done).child(this.statusMsg)),
        ),
      )
      .child(
        v_flex()
          .id("rf-body-wrap")
          .flex_1()
          .min_h(0)
          .on_mouse_down("left", (_e, cx) => cx.stop_propagation())
          .child(renderViewerBody(this, t)),
      );
  }
}
