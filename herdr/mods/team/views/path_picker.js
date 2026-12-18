// Reusable local OS picker and remote directory browser for path inputs.

import { div } from "gpui-kit";
import { v_flex, h_flex, Popup } from "gpui-base";
import { checking, exec, pickFolder, pickFiles } from "herdr";
import { btn } from "./ui.js";
import { renderOpenSpacesDropdown, renderSpaceBindingHint } from "./space_picker.js";
import {
  SEARCH_MIN_ITEMS,
  clearDropdownSearch,
  createDropdownSearchState,
  filterDropdownSections,
  renderSearchInputBox,
} from "./dropdown.js";

export const REMOTE_LIST_SH = [
  't="$1"',
  'case "$t" in "~") t="$HOME" ;; "~/"*) t="$HOME/${t#~/}" ;; esac',
  'if [ -z "$t" ] || [ ! -d "$t" ]; then',
  '  d=""',
  '  if [ -n "$t" ]; then d="$(dirname -- "$t" 2>/dev/null || true)"; fi',
  '  if [ -n "$d" ] && [ -d "$d" ]; then t="$d"; else t="${HOME:-/}"; fi',
  "fi",
  'cd -- "$t" 2>/dev/null || cd -- "${HOME:-/}" || exit 1',
  'cwd="$(pwd -P 2>/dev/null || pwd)"',
  'par="$(dirname -- "$cwd")"',
  'printf \'CWD\\t%s\\0PARENT\\t%s\\0\' "$cwd" "$par"',
  "n=0",
  "for p in .[!.]* ..?* *; do",
  '  case "$p" in .|..) continue ;; esac',
  '  [ -d "$p" ] || continue',
  '  printf \'D\\t%s\\0\' "$p"',
  "  n=$((n + 1))",
  '  if [ "$n" -ge 200 ]; then break; fi',
  "done",
  'if [ "$2" = "file" ] && [ "$n" -lt 200 ]; then',
  "  for p in .[!.]* ..?* *; do",
  '    case "$p" in .|..) continue ;; esac',
  '    [ -f "$p" ] && [ ! -d "$p" ] || continue',
  '    printf \'F\\t%s\\0\' "$p"',
  "    n=$((n + 1))",
  '    if [ "$n" -ge 200 ]; then break; fi',
  "  done",
  "fi",
  "exit 0",
].join("\n");

export function createPathBrowseState() {
  return {
    openId: "",
    machine: "",
    cwd: "",
    parent: "",
    entries: [],
    loading: false,
    error: "",
    reqSeq: 0,
    searchState: createDropdownSearchState({ placeholder: "Filter folders & files..." }),
  };
}

export function isLocalTargetMachine(machine) {
  return !machine || machine === "local" || machine === "default";
}

function joinRemotePath(base, name) {
  const cleanBase = String(base || "");
  if (!cleanBase) return name;
  return cleanBase === "/" ? `/${name}` : `${cleanBase.replace(/\/+$/, "")}/${name}`;
}

export function parseRemoteBrowseOutput(stdout) {
  let cwd = "";
  let parent = "";
  const rawEntries = [];
  for (const part of String(stdout || "").split("\0")) {
    if (!part) continue;
    const tab = part.indexOf("\t");
    if (tab < 0) continue;
    const kind = part.slice(0, tab);
    const val = part.slice(tab + 1);
    if (kind === "CWD") cwd = val;
    else if (kind === "PARENT") parent = val;
    else if (kind === "D") rawEntries.push({ kind: "dir", name: val });
    else if (kind === "F") rawEntries.push({ kind: "file", name: val });
  }
  return { cwd, parent, entries: rawEntries.map((e) => ({ ...e, path: joinRemotePath(cwd, e.name) })) };
}

function loadRemoteEntries(browseState, machine, startPath, mode, cx) {
  if (checking() || !browseState || !cx || typeof cx.spawn !== "function") return;
  const reqSeq = ++browseState.reqSeq;
  clearDropdownSearch(browseState.searchState, null, null, cx);
  browseState.loading = true;
  browseState.error = "";
  cx.notify();

  cx.spawn(async (asyncCx) => {
    try {
      const res = await exec("sh", ["-c", REMOTE_LIST_SH, "browse", String(startPath || ""), mode], {
        on: machine,
        timeout: 8000,
      });
      if (browseState.reqSeq !== reqSeq) return;
      if (!res || res.code !== 0) {
        browseState.error = String(res?.stderr || "").trim() || `Browse failed (exit ${res?.code ?? "unknown"})`;
        browseState.loading = false;
        asyncCx.notify();
        return;
      }
      const parsed = parseRemoteBrowseOutput(res.stdout || "");
      browseState.cwd = parsed.cwd;
      browseState.parent = parsed.parent;
      browseState.entries = parsed.entries;
      browseState.error = "";
      browseState.loading = false;
      if (parsed.entries.length > SEARCH_MIN_ITEMS && browseState.openId) {
        browseState.searchState?.input?.focus?.();
      }
      asyncCx.notify();
    } catch (e) {
      if (browseState.reqSeq !== reqSeq) return;
      browseState.error = String(e?.message || e || "Remote browse failed");
      browseState.loading = false;
      asyncCx.notify();
    }
  });
}

function renderRemoteBrowseEntryRow(t, { id, browseState, machine, mode, onSelect, closeBrowse }, entry, idx) {
  const isDir = entry.kind === "dir";
  const rowTip = isDir ? `Open folder ${entry.name}` : `Select file ${entry.name}`;
  return h_flex()
    .id(`${id}-browse-entry-${idx}`)
    .h(26).px(8).gap(6).flex_none().items_center().rounded(5)
    .cursor_pointer().hover((s) => s.bg(t.hover)).tooltip(rowTip)
    .on_click((_e, evCx) => {
      if (isDir) {
        loadRemoteEntries(browseState, machine, entry.path, mode, evCx);
      } else {
        if (typeof onSelect === "function") onSelect(entry.path, evCx);
        if (typeof closeBrowse === "function") closeBrowse(evCx);
        else {
          browseState.openId = "";
          evCx.notify();
        }
      }
    })
    .child(
      div().flex_none().px(4).py(1).rounded(3)
        .bg(isDir ? `${t.accent}22` : t.surface)
        .text_size(9.5).font_semibold().text_color(isDir ? t.accent : t.muted)
        .child(isDir ? "dir" : "file"),
    )
    .child(div().flex_1().min_w(0).truncate().text_size(11.5).text_color(t.foreground).child(entry.name));
}

function renderRemoteBrowsePopupContent(t, { id, browseState, machine, mode, onSelect }) {
  const entries = Array.isArray(browseState?.entries) ? browseState.entries : [];
  const baseSections = [
    {
      heading: "",
      items: entries.map((entry) => ({
        entry,
        label: entry?.name || "",
        badge: entry?.kind || "",
      })),
    },
  ];
  const { filteredSections, query } = filterDropdownSections(
    baseSections,
    browseState?.searchState?.value || "",
  );
  const filteredEntries = (filteredSections[0]?.items || []).map((it) => it.entry);
  const showSearch =
    Boolean(browseState?.searchState?.input) &&
    !browseState?.loading &&
    !browseState?.error &&
    (entries.length > SEARCH_MIN_ITEMS || Boolean(query));
  const rows = browseState?.loading || browseState?.error || filteredEntries.length === 0 ? 1 : filteredEntries.length;
  const listHeight = Math.max(56, Math.min(220, rows * 28 + 8));
  const atRoot = !browseState?.parent || browseState.parent === browseState.cwd;
  const navBtn = (btnId, label, tip, disabledBtn, onClick) =>
    btn(t, btnId, label, { px: 7, py: 2, h: 22, textSize: 10.5, rounded: 4, disabled: disabledBtn, tooltip: tip, onClick });

  const closeBrowse = (evCx) => {
    clearDropdownSearch(browseState.searchState, null, null, evCx);
    if (browseState.searchState) browseState.searchState._onDropdownSubmit = null;
    browseState.openId = "";
    evCx?.notify?.();
  };

  let enterPicked = false;
  const pickFirstEntry = (evCx) => {
    if (enterPicked || browseState?.loading || browseState?.error || filteredEntries.length === 0) return false;
    enterPicked = true;
    const first = filteredEntries[0];
    if (first.kind === "dir") {
      loadRemoteEntries(browseState, machine, first.path, mode, evCx);
    } else {
      if (typeof onSelect === "function") onSelect(first.path, evCx);
      closeBrowse(evCx);
    }
    return true;
  };
  if (browseState?.searchState) {
    browseState.searchState._onDropdownSubmit = (evCx) => {
      pickFirstEntry(evCx);
    };
  }

  return v_flex()
    .id(`${id}-browse-menu`).w(340).rounded(8).border_1().border_color(t.border)
    .bg(t.raised).shadow_lg().text_color(t.foreground)
    .on_mouse_down_out((_e, evCx) => {
      if (browseState.openId === id) {
        closeBrowse(evCx);
      }
    })
    .on_key_down((e, evCx) => {
      const k = String(e?.key || "").toLowerCase();
      if (k === "escape") {
        if (query && browseState?.searchState?.input) {
          clearDropdownSearch(browseState.searchState, null, null, evCx);
          browseState.searchState.input.focus?.();
          evCx?.notify?.();
        } else {
          closeBrowse(evCx);
        }
        evCx?.stop_propagation?.();
        return;
      }
      if (k === "enter") {
        if (pickFirstEntry(evCx)) {
          evCx?.stop_propagation?.();
        }
      }
    })
    .child(
      h_flex().id(`${id}-browse-hdr`).flex_none().px(8).py(6).gap(4).items_center().border_b(1).border_color(t.border)
        .child(
          div().id(`${id}-browse-cwd`).flex_1().min_w(0).truncate()
            .text_size(11).font_medium().text_color(t.foreground)
            .child(browseState.cwd || (browseState.loading ? "Loading..." : "~")),
        )
        .child(navBtn(`${id}-browse-home`, "~", "Go to home directory", Boolean(browseState.loading), (_e, evCx) =>
          loadRemoteEntries(browseState, machine, "", mode, evCx)))
        .child(navBtn(`${id}-browse-up`, "..", "Go to parent directory", Boolean(browseState.loading || atRoot), (_e, evCx) =>
          loadRemoteEntries(browseState, machine, browseState.parent || "/", mode, evCx)))
        .child(navBtn(`${id}-browse-close`, "x", "Close folder browser", false, (_e, evCx) => {
          closeBrowse(evCx);
        })),
    )
    .when(showSearch, (el) =>
      el.child(
        renderSearchInputBox(t, `${id}-browse-search-wrap`, browseState.searchState.input, {
          margin: 6,
          mb: 2,
        }),
      ),
    )
    .child(
      v_flex().id(`${id}-browse-scroll`).h(listHeight).p(4).gap(2).overflow_y_scrollbar()
        .when(Boolean(browseState.loading), (el) =>
          el.child(div().id(`${id}-browse-loading`).p(8).text_size(11).text_color(t.dim).child("Loading...")))
        .when(!browseState.loading && Boolean(browseState.error), (el) =>
          el.child(div().id(`${id}-browse-error`).p(8).text_size(11).text_color(t.blocked).child(browseState.error)))
        .when(!browseState.loading && !browseState.error && entries.length === 0, (el) =>
          el.child(div().id(`${id}-browse-empty`).p(8).text_size(11).text_color(t.dim).child("Empty directory.")))
        .when(!browseState.loading && !browseState.error && entries.length > 0 && filteredEntries.length === 0, (el) =>
          el.child(div().id(`${id}-browse-empty`).p(8).text_size(11).text_color(t.dim).child("No matches")))
        .when(!browseState.loading && !browseState.error && filteredEntries.length > 0, (el) =>
          el.children(filteredEntries.map((entry, idx) =>
            renderRemoteBrowseEntryRow(t, { id, browseState, machine, mode, onSelect, closeBrowse }, entry, idx)))),
    )
    .when(mode === "folder", (el) =>
      el.child(
        h_flex().id(`${id}-browse-footer`).flex_none().px(8).py(6).justify_end().border_t(1).border_color(t.border)
          .child(
            btn(t, `${id}-browse-select`, "Select this folder", {
              primary: true, h: 24, px: 9, textSize: 11,
              disabled: Boolean(browseState.loading || browseState.error || !browseState.cwd),
              tooltip: "Use current remote folder",
              onClick: (_e, evCx) => {
                if (typeof onSelect === "function" && browseState.cwd) onSelect(browseState.cwd, evCx);
                closeBrowse(evCx);
              },
            }),
          ),
      ),
    );
}

// `spacePicker` (launch dialogs only): props from buildSpacePickerProps() in space_picker.js.
export function renderPathInput(t, {
  id, inputEl, browseState, machine, initialPath, mode = "folder", disabled = false, tooltip = "", onSelect,
  spacePicker = null,
}) {
  const isLocal = isLocalTargetMachine(machine);
  const tip = tooltip || (
    mode === "file"
      ? (isLocal ? "Browse for file on local" : `Browse files on ${machine}`)
      : (isLocal ? "Browse for folder on local" : `Browse folders on ${machine}`)
  );
  const isOpen = !isLocal && !disabled && Boolean(
    browseState && browseState.openId === id && browseState.machine === machine,
  );

  const browseBtn = btn(t, `${id}-browse`, "Browse", {
    disabled, px: 9, py: 5, h: 30, textSize: 11, tooltip: tip,
    onClick: (_e, evCx) => {
      if (checking() || disabled) return;
      if (isLocal) {
        evCx.spawn(async (asyncCx) => {
          try {
            const res = mode === "file"
              ? await pickFiles({ prompt: "Select file", multiple: false })
              : await pickFolder({ prompt: "Select folder" });
            const chosen = Array.isArray(res) ? res[0] : res;
            if (chosen && typeof chosen === "string") {
              if (typeof onSelect === "function") onSelect(chosen, asyncCx);
              asyncCx.notify();
            }
          } catch (_err) {
            // Keep existing value if picker fails or is cancelled
          }
        });
        return;
      }
      if (!browseState) return;
      if (browseState.openId === id && browseState.machine === machine) {
        clearDropdownSearch(browseState.searchState, null, null, evCx);
        if (browseState.searchState) browseState.searchState._onDropdownSubmit = null;
        browseState.openId = "";
        evCx.notify();
        return;
      }
      if (browseState.openId !== id || browseState.machine !== machine) {
        browseState.cwd = "";
        browseState.parent = "";
        browseState.entries = [];
        browseState.error = "";
      }
      browseState.openId = id;
      browseState.machine = machine;
      loadRemoteEntries(browseState, machine, initialPath || "", mode, evCx);
    },
  });

  const browseControl = isLocal
    ? browseBtn
    : Popup.new(`${id}-browse-popup`, browseBtn)
        .anchor("bottom_right")
        .when(isOpen, (el) =>
          el.content(renderRemoteBrowsePopupContent(t, { id, browseState, machine, mode, onSelect })),
        );

  const row = h_flex().gap(6).items_center().child(div().flex_1().min_w(0).child(inputEl)).child(browseControl);
  if (!spacePicker) return row;
  const hint = renderSpaceBindingHint(t, `${id}-space-hint`, spacePicker.binding);
  return v_flex()
    .gap(4)
    .child(row.child(renderOpenSpacesDropdown(t, { ...spacePicker, id: `${id}-spaces`, disabled })))
    .when(Boolean(hint), (el) => el.child(hint));
}
