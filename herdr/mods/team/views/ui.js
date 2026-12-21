// Canonical GPUI primitives, form field bindings, and deferred hydration helpers.

import { div, svg } from "gpui-kit";
import { h_flex, v_flex, Input, Textarea, TextView } from "gpui-base";
import { checking, notify } from "herdr";
import { makeSleepOpts } from "../client_transport.js";
import { recordDiagEvent } from "../diag_log.js";
import {
  bumpDataVersion,
  hasPendingOverlay,
  projectOptimisticEntity,
  projectOptimisticState,
  requestHubRefresh,
  runOptimistic,
  runOptimisticSend,
} from "../client_optimistic.js";
import { iconPath } from "./helpers.js";

export {
  bumpDataVersion,
  hasPendingOverlay,
  projectOptimisticEntity,
  projectOptimisticState,
  requestHubRefresh,
  runOptimistic,
  runOptimisticSend,
};

function resolveBtnColors(t, { primary, active, disabled, danger, showSpinner }) {
  if (danger) {
    return { borderCol: t.blocked, bgCol: `${t.blocked}22`, fgCol: t.blocked };
  }
  if (primary) {
    return { borderCol: t.solid, bgCol: t.solid, fgCol: t.solid_foreground };
  }
  const fgCol = disabled && !showSpinner ? t.dim : t.foreground;
  if (active) {
    return { borderCol: t.accent, bgCol: t.selected, fgCol };
  }
  return { borderCol: showSpinner ? t.working : t.border, bgCol: t.raised, fgCol };
}

export function btn(t, id, label, opts = {}) {
  const {
    primary = false, active = false, disabled = false, danger = false, onClick = null,
    tooltip = "", px = 10, py = 5, h = null, textSize = 11.5,
    icon = null, loading = false, rounded = 6, stopMouseDown = false,
  } = opts;
  const showSpinner = Boolean(loading || icon === "spinner");
  const { borderCol, bgCol, fgCol } = resolveBtnColors(t, { primary, active, disabled, danger, showSpinner });
  const effectiveIcon = showSpinner ? "spinner" : icon;
  const base = (h !== null || effectiveIcon)
    ? h_flex()
        .when(h !== null, (el) => el.h(h))
        .when(h === null, (el) => el.py(py))
        .px(px)
        .when(Boolean(effectiveIcon), (el) => el.gap(5))
        .items_center()
        .justify_center()
    : div().px(px).py(py);
  return base
    .id(id).flex_none().rounded(rounded).border_1().border_color(borderCol).bg(bgCol)
    .text_size(textSize).font_medium().text_color(fgCol)
    .when(Boolean(stopMouseDown), (el) => el.on_mouse_down("left", (_e, evCx) => evCx.stop_propagation()))
    .tooltip(tooltip || label)
    .when(Boolean(disabled), (el) => el.opacity(showSpinner ? 0.85 : 0.45))
    .when(!disabled && typeof onClick === "function", (el) =>
      el.cursor_pointer().hover((s) => s.opacity(0.9)).on_click(onClick),
    )
    .when(Boolean(effectiveIcon), (el) =>
      el.child(
        svg(iconPath(effectiveIcon))
          .size(12)
          .flex_none()
          .text_color(showSpinner && !primary && !danger ? t.working : fgCol)
          .when(showSpinner, (s) => s.spin(900)),
      ),
    )
    .child(label);
}

export function cancelBtn(t, id, opts = {}) {
  const {
    confirmDiscard = false,
    label = confirmDiscard ? "Discard?" : "Cancel",
    tooltip = confirmDiscard
      ? "Click again to discard unsaved changes"
      : "Cancel without saving",
    disabled = false,
    danger = Boolean(confirmDiscard),
    onClick = null,
    h = 28,
    px = 10,
    py = 5,
    textSize = 11.5,
  } = opts;
  return btn(t, id, label, {
    danger,
    disabled,
    h,
    px,
    py,
    textSize,
    tooltip,
    onClick,
  });
}

export function pill(t, id, label, active, onClick, opts = {}) {
  const {
    disabled = false, bgInactive = t.surface,
    px = 8, py = 4, textSize = 11, rounded = 5, tooltip = "",
  } = opts;
  return div()
    .id(id).px(px).py(py).flex_none().rounded(rounded).border_1()
    .border_color(active ? t.accent : t.border)
    .bg(active ? t.selected : bgInactive)
    .text_size(textSize).font_medium()
    .text_color(disabled ? t.dim : (active ? t.foreground : t.muted))
    .tooltip(tooltip || label)
    .when(Boolean(disabled), (el) => el.opacity(0.45))
    .when(!disabled && typeof onClick === "function", (el) =>
      el.cursor_pointer().hover((s) => s.bg(t.hover).text_color(t.foreground)).on_click(onClick),
    )
    .child(label);
}

export function toggleSwitch(t, id, checked, label, onToggle, opts = {}) {
  const { disabled = false, labelColor = null, tooltip = "" } = opts;
  const sw = h_flex()
    .id(id).w(32).h(18).p(2).flex_none().items_center().justify_between().rounded(9).border_1()
    .border_color(checked ? t.done : t.border)
    .bg(checked ? `${t.done}33` : t.background)
    .tooltip(tooltip || label || (checked ? "Disable" : "Enable"))
    .when(Boolean(disabled), (el) => el.opacity(0.45))
    .when(!disabled && typeof onToggle === "function", (el) =>
      el.cursor_pointer().hover((s) => s.border_color(t.accent)).on_click(onToggle),
    )
    .when(Boolean(checked), (el) => el.child(div().flex_1()).child(div().size(12).rounded(6).bg(t.done)))
    .when(!checked, (el) => el.child(div().size(12).rounded(6).bg(t.dim)).child(div().flex_1()));
  if (!label) return sw;
  return h_flex()
    .h(30).px(8).gap(8).items_center().rounded(6).border_1().border_color(t.border).bg(t.surface)
    .child(sw)
    .child(div().text_size(11).font_medium().text_color(labelColor || (checked ? t.done : t.dim)).child(label));
}

export function checkboxRow(t, id, checked, label, onToggle, opts = {}) {
  const {
    boxId = `${id}-box`, hint = "", hintId = "", accent = null, boxSize = 16,
    px = 9, py = 7, rounded = 6, bgInactive = t.surface, bgActive = null,
    labelColor = t.foreground, fontMedium = true, tooltip = "",
  } = opts;
  const tone = accent || t.working;
  const activeBg = bgActive || `${tone}12`;
  const iconSize = boxSize <= 15 ? 10 : 11;
  const box = div()
    .id(boxId).size(boxSize).flex_none().flex().items_center().justify_center()
    .rounded(4).border_1()
    .border_color(checked ? tone : t.input)
    .bg(checked ? tone : t.background)
    .when(Boolean(checked), (inner) =>
      inner.child(svg(iconPath("check")).size(iconSize).flex_none().text_color(t.solid_foreground)),
    );
  const textEl = hint
    ? v_flex().flex_1().min_w(0).gap(1)
        .child(div().text_size(11.5).font_medium().text_color(t.foreground).child(label))
        .child(div().when(Boolean(hintId), (el) => el.id(hintId)).text_size(10.5).text_color(checked ? tone : t.dim).child(hint))
    : div().flex_1().min_w(0).text_size(11.5)
        .when(Boolean(fontMedium), (el) => el.font_medium())
        .text_color(labelColor).child(label);
  return h_flex()
    .id(id).px(px).py(py).gap(8).items_center().rounded(rounded).border_1()
    .border_color(checked ? `${tone}70` : t.border)
    .bg(checked ? activeBg : bgInactive)
    .tooltip(tooltip || label)
    .cursor_pointer().hover((s) => s.bg(t.hover)).on_click(onToggle)
    .child(box).child(textEl);
}

export function fieldLabel(t, text, opts = {}) {
  const { size = 10.5, color = t.dim } = opts;
  return div().text_size(size).font_semibold().text_color(color).child(text);
}

export function inputBox(t, id, stateObj, opts = {}) {
  const { height = 30, width = null, px = 8, rounded = 6, textSize = 11.5, focused = false } = opts;
  return h_flex()
    .id(id).h(height).px(px).items_center().rounded(rounded).border_1()
    .border_color(focused ? t.accent : t.input).bg(t.background)
    .when(typeof width === "number", (el) => el.w(width))
    .child(Input.new(stateObj).flex_1().min_w(0).text_size(textSize).text_color(t.foreground));
}

export function textareaBox(t, id, stateObj, rows = 5, opts = {}) {
  const { minHeight = null, minH = 46, rowPad = 14, pad = 6, rounded = 6, textSize = 11.5, focused = false } = opts;
  const box = div().id(id).p(pad).rounded(rounded).border_1()
    .border_color(focused ? t.accent : t.input).bg(t.background);
  if (typeof minHeight === "number") {
    return box.min_h(minHeight).child(Textarea.new(stateObj).w_full().text_size(textSize).text_color(t.foreground));
  }
  const height = Math.max(minH, rows * 20 + rowPad);
  return box.h(height).child(Textarea.new(stateObj).size_full().text_size(textSize).text_color(t.foreground));
}

export function refreshIconBtn(view, t, id, opts = {}) {
  const { tooltip = "Refresh current view", onClick = null } = opts;
  return div()
    .id(id).size(28).flex_none().flex().items_center().justify_center().rounded(7).border_1()
    .border_color(t.border).bg(t.raised).text_color(t.muted).cursor_pointer()
    .hover((s) => s.bg(t.hover).text_color(t.foreground))
    .tooltip(tooltip)
    .on_click(onClick || ((_e, evCx) => view.forceRefresh(evCx)))
    .child(
      view.refreshing
        ? svg(iconPath("spinner")).size(13).text_color(t.working).spin(900)
        : svg(iconPath("refresh")).size(13),
    );
}

export function offlineBanner(t, id, message, onRetry = null, extraRight = null) {
  return h_flex()
    .id(id).flex_none().mx(16).mt(10).px(10).py(7).gap(8).items_center().rounded(7).border_1()
    .bg(`${t.blocked}1A`).border_color(`${t.blocked}55`)
    .child(svg(iconPath("alert")).size(13).flex_none().text_color(t.blocked))
    .child(div().flex_1().min_w(0).truncate().text_size(11.5).text_color(t.blocked).child(message))
    .when(Boolean(extraRight), (el) => el.child(extraRight))
    .when(Boolean(onRetry), (el) =>
      el.child(
        div().id(`${id}-retry`).px(8).py(3).flex_none().rounded(5).bg(t.raised)
          .text_size(11).tooltip("Retry connection").cursor_pointer().on_click(onRetry).child("Retry"),
      ),
    );
}

export function statusFeedbackBanner(t, id, errorText, statusText, opts = {}) {
  if (!errorText && !statusText) return null;
  const { mx = 16, mt = 8, py = 6, textSize = 11 } = opts;
  const color = errorText ? t.blocked : t.done;
  return h_flex()
    .id(id).flex_none().mx(mx).mt(mt).px(10).py(py).gap(6).items_center().rounded(6).border_1()
    .bg(`${color}18`).border_color(`${color}50`).text_size(textSize).text_color(color)
    .child(errorText || statusText);
}

export function panelHeader(t, icon, title, subtitle, actions = [], opts = {}) {
  const id = opts.id || `team-panel-hdr-${title.toLowerCase()}`;
  return h_flex()
    .id(id).flex_none().h(44).px(16).gap(10).items_center()
    .bg(t.chrome).border_b(1).border_color(t.border)
    .child(svg(iconPath(icon)).size(15).flex_none().text_color(t.accent))
    .child(div().text_size(14.5).font_semibold().child(title))
    .when(Boolean(subtitle), (el) => el.child(div().text_size(11.5).text_color(t.dim).child(subtitle)))
    .child(div().flex_1())
    .children(actions);
}

export function bindField(state, key, input, opts = {}) {
  const { normalizeNewlines = false, focusKey = "", respectHydrating = false, onDirty = null, onChange = null } = opts;
  input.on("change", (_e, evCx) => {
    let next = input.value();
    if (normalizeNewlines) next = String(next ?? "").replace(/\r\n/g, "\n");
    if (next === state[key]) return;
    state[key] = next;
    if ((!respectHydrating || !state.hydrating) && typeof onDirty === "function") onDirty(next, state);
    if (typeof onChange === "function") onChange(next, state, evCx);
    evCx.notify();
  });
  if (focusKey) {
    input.on("focus", (_e, evCx) => {
      state[focusKey] = true;
      evCx.notify();
    });
    input.on("blur", (_e, evCx) => {
      state[focusKey] = false;
      evCx.notify();
    });
  }
  return input;
}

export function setField(state, key, input, val, opts = {}) {
  const raw = String(val ?? "");
  const clean = opts.normalizeNewlines ? raw.replace(/\r\n/g, "\n") : raw;
  if (state[key] === clean && (!input || input.value() === clean)) return;
  state[key] = clean;
  if (input && input.value() !== clean) input.set_value(clean);
}

export function createAsyncHydrator(getKey, applyFn) {
  let seq = 0;
  let pendingKey = null;
  let inSyncApply = false;
  const schedule = (cx, ...args) => {
    if (checking() || !cx || typeof cx.spawn !== "function") return;
    const key = getKey(...args);
    if (key === null || key === undefined || key === false || key === "") return;
    if (pendingKey === key) return;
    const mySeq = ++seq;
    pendingKey = key;
    cx.spawn(async (asyncCx) => {
      if (mySeq !== seq) return;
      try {
        inSyncApply = true;
        let res;
        try {
          res = applyFn(...args, asyncCx);
        } finally {
          inSyncApply = false;
        }
        if (res && typeof res.then === "function") {
          await res;
        }
      } catch (e) {
        recordDiagEvent({
          level: "error",
          event: "hydrate_error",
          target: String(key),
          detail: String(e?.message || e || "Hydration failed"),
        });
      } finally {
        if (mySeq === seq) {
          pendingKey = null;
          if (asyncCx && typeof asyncCx.notify === "function") asyncCx.notify();
        }
      }
    });
  };
  schedule.clear = () => {
    if (!inSyncApply) seq += 1;
    pendingKey = null;
  };
  schedule.isPending = () => pendingKey !== null;
  return schedule;
}

function runWithLock(cx, target, opts, fn, lockOps) {
  const {
    errorKey = "error",
    statusKey = "status",
    diagKey = "",
    isActive = null,
    onStart = null,
    onFinally = null,
    shouldNotify = null,
    detachOnBgHost = false,
    client = null,
    notifyOnError = null,
  } = opts || {};
  if (checking() || !target) return false;
  const canBg = Boolean(
    detachOnBgHost &&
    client?._hasBgLoop &&
    typeof client?.enqueueBgTask === "function",
  );
  if (!canBg && (!cx || typeof cx.spawn !== "function")) return false;
  if (!lockOps.acquire()) return false;
  if (errorKey) target[errorKey] = "";
  if (statusKey) target[statusKey] = "";
  if (typeof onStart === "function") onStart();
  if (typeof cx?.notify === "function") cx.notify();
  const runTask = async (asyncCx) => {
    const sleepOpts = makeSleepOpts(asyncCx);
    try {
      await fn(asyncCx, sleepOpts);
    } catch (e) {
      const errMsg = String(e?.detail || e?.message || e || "Action failed");
      recordDiagEvent({
        level: "error",
        event: "ui_action_error",
        target: diagKey || errorKey || "",
        command: diagKey || "",
        detail: errMsg,
      });
      if (errorKey && (!isActive || isActive())) {
        target[errorKey] = errMsg;
      }
      if (notifyOnError) {
        const note = typeof notifyOnError === "function"
          ? notifyOnError(errMsg, e)
          : {
              title: typeof notifyOnError === "string" ? notifyOnError : "Action failed",
              body: errMsg,
              level: "error",
            };
        if (note) notify(note);
      }
    } finally {
      lockOps.release(!isActive || isActive());
      if (typeof onFinally === "function") onFinally(asyncCx);
      bumpDataVersion();
      if (!shouldNotify || shouldNotify()) {
        asyncCx?.notify?.();
      }
    }
  };
  if (canBg) {
    client.enqueueBgTask(runTask);
    return true;
  }
  cx.spawn(runTask);
  return true;
}

export function runBusy(cx, target, opts, fn) {
  if (typeof opts === "function") {
    fn = opts;
    opts = {};
  }
  const busyKey = opts?.busyKey || "busy";
  const diagKey = opts?.diagKey || busyKey;
  return runWithLock(cx, target, { ...opts, diagKey }, fn, {
    acquire: () => {
      if (target[busyKey]) return false;
      target[busyKey] = true;
      return true;
    },
    release: (active) => {
      if (active) target[busyKey] = false;
    },
  });
}

export function getBusySet(target, setKey = "busyKeys") {
  if (!target || typeof target !== "object") return null;
  if (!(target[setKey] instanceof Set)) {
    target[setKey] = new Set();
  }
  return target[setKey];
}

export function isBusyKey(target, itemKey, setKey = "busyKeys") {
  if (!target || !itemKey) return false;
  const set = target[setKey];
  return set instanceof Set ? set.has(itemKey) : false;
}

export function runBusyKey(cx, target, itemKey, opts, fn) {
  if (typeof opts === "function") {
    fn = opts;
    opts = {};
  }
  if (!itemKey) return false;
  const setKey = opts?.setKey || "busyKeys";
  const diagKey = opts?.diagKey || String(itemKey);
  let set = null;
  return runWithLock(cx, target, { ...opts, diagKey }, fn, {
    acquire: () => {
      set = getBusySet(target, setKey);
      if (!set || set.has(itemKey)) return false;
      set.add(itemKey);
      return true;
    },
    release: () => {
      set?.delete(itemKey);
    },
  });
}

export function toggleExpandedKey(store, key, evCx = null) {
  if (!(store instanceof Set) || !key) return;
  if (store.has(key)) store.delete(key);
  else store.add(key);
  if (evCx && typeof evCx.notify === "function") evCx.notify();
}

export function truncateMarkdownPreview(raw, maxChars = 240, maxLines = 6) {
  const str = String(raw ?? "");
  const safeChars = Math.max(0, Number(maxChars) || 0);
  const safeLines = Math.max(0, Number(maxLines) || 0);
  // Bounded prefix avoids scanning/splitting entire multi-KB bodies per card in QuickJS.
  const maxScan = safeChars + safeLines + 2;
  const head = str.length > maxScan ? str.slice(0, maxScan) : str;
  const lines = head.split(/\r?\n/);
  const lineClipped = lines.length > safeLines;
  let clipped = lineClipped ? lines.slice(0, safeLines).join("\n") : head;
  const charClipped = clipped.length > safeChars || (!lineClipped && str.length > head.length);
  if (charClipped) {
    clipped = clipped.slice(0, Math.max(0, safeChars - 3)).trimEnd();
  }
  if (!lineClipped && !charClipped) return { text: str, truncated: false };
  const suffix = charClipped ? "..." : "\n...";
  let fences = 0;
  for (let idx = clipped.indexOf("```"); idx !== -1; idx = clipped.indexOf("```", idx + 3)) {
    fences += 1;
  }
  if (fences % 2 === 1) {
    return { text: `${clipped}${suffix}\n\`\`\``, truncated: true };
  }
  return { text: `${clipped}${suffix}`, truncated: true };
}

export function renderMarkdownBox(t, opts = {}) {
  const {
    id,
    text = "",
    emptyText = "",
    expanded = false,
    onToggle = null,
    maxChars = 240,
    maxLines = 6,
    textSize = 11.5,
    textColor = t.foreground,
  } = opts || {};
  const raw = String(text ?? "");
  if (!raw.trim()) {
    return div()
      .id(id)
      .text_size(textSize)
      .text_color(t.dim)
      .child(emptyText);
  }
  const { text: preview, truncated } = truncateMarkdownPreview(raw, maxChars, maxLines);
  const isExpanded = Boolean(expanded);
  const display = truncated && !isExpanded ? preview : raw;
  const mdEl = TextView.markdown(id, display)
    .raw_html(false)
    .selectable(true)
    .w_full()
    .text_size(textSize)
    .text_color(textColor);

  if (!truncated) return mdEl;

  return v_flex()
    .id(`${id}-wrap`)
    .w_full()
    .gap(4)
    .child(mdEl)
    .child(
      h_flex().child(
        div()
          .id(`${id}-toggle`)
          .px(6)
          .py(2)
          .rounded(4)
          .bg(t.raised)
          .border_1()
          .border_color(t.border)
          .text_size(10.5)
          .font_medium()
          .text_color(t.accent)
          .tooltip(isExpanded ? "Collapse full markdown text" : `Expand full text (${raw.length} chars)`)
          .cursor_pointer()
          .hover((s) => s.bg(t.hover).border_color(t.accent))
          .on_click((_e, evCx) => {
            if (typeof onToggle === "function") onToggle(evCx);
          })
          .child(isExpanded ? "Show less" : "Show more"),
      ),
    );
}

function getCopyStateHost(view) {
  if (!view || typeof view !== "object") return null;
  if (view.inbox && typeof view.inbox === "object") return view.inbox;
  if (view.overlayState && typeof view.overlayState === "object") return view.overlayState;
  return view;
}

export function renderCopyBtn(t, view, id, text, opts = {}) {
  const {
    tooltip = "Copy text to clipboard",
    compact = true,
    label = "",
  } = opts || {};
  const rawText = String(text ?? "");
  const cleanText = rawText.trim();
  if (!cleanText) return null;

  const copyHost = getCopyStateHost(view);
  const isCopied = Boolean(copyHost && copyHost.copiedKey === id);
  const fgCol = isCopied ? t.done : t.muted;
  const bgCol = isCopied ? `${t.done}22` : t.raised;
  const borderCol = isCopied ? `${t.done}60` : t.border;
  const iconName = isCopied ? "check" : "copy";
  const iconSz = compact ? 11 : 12;
  const boxH = compact ? 20 : 24;
  const radius = compact ? 4 : 5;

  return h_flex()
    .id(id)
    .flex_none()
    .items_center()
    .justify_center()
    .rounded(radius)
    .border_1()
    .border_color(borderCol)
    .bg(bgCol)
    .when(Boolean(label), (el) =>
      el.h(boxH).px(6).gap(4).text_size(compact ? 10 : 10.5).font_medium().text_color(fgCol),
    )
    .when(!label, (el) => el.size(boxH))
    .child(svg(iconPath(iconName)).size(iconSz).flex_none().text_color(fgCol))
    .when(Boolean(label), (el) => el.child(isCopied ? "Copied" : label))
    .tooltip(isCopied ? "Copied to clipboard" : tooltip)
    .on_mouse_down("left", (_e, evCx) => evCx?.stop_propagation?.())
    .cursor_pointer()
    .when(!isCopied, (el) => el.hover((s) => s.bg(t.hover).border_color(t.accent)))
    .on_click((_e, evCx) => {
      evCx?.stop_propagation?.();
      if (checking() || !cleanText) return;
      if (typeof evCx?.write_to_clipboard === "function") {
        evCx.write_to_clipboard(rawText);
      }
      if (copyHost) {
        const seq = (copyHost.copiedSeq = (Number(copyHost.copiedSeq) || 0) + 1);
        copyHost.copiedKey = id;
        evCx?.notify?.();
        if (typeof evCx?.spawn === "function") {
          evCx.spawn(async (asyncCx) => {
            if (checking()) return;
            if (typeof asyncCx?.sleep === "function") {
              await asyncCx.sleep(1800);
            }
            if (copyHost.copiedSeq === seq && copyHost.copiedKey === id) {
              copyHost.copiedKey = "";
              asyncCx?.notify?.();
            }
          });
        }
      } else {
        evCx?.notify?.();
      }
    });
}

export function renderCopyableErrorBanner(t, view, id, errorText, opts = {}) {
  const raw = String(errorText ?? "");
  if (!raw.trim()) return null;
  const {
    compact = false,
    mx = 0,
    mt = 0,
    p = compact ? 5 : 7,
    rounded = compact ? 5 : 6,
    textSize = compact ? 10.5 : 11,
    color = t.blocked,
    showIcon = true,
    displayText = raw,
    copyText = raw,
    tooltip = "Copy error message to clipboard",
    copyId = `${id}-copy`,
  } = opts || {};

  const copyBtn = renderCopyBtn(t, view, copyId, copyText, {
    tooltip,
    compact: true,
  });

  return h_flex()
    .id(id)
    .flex_none()
    .when(mx > 0, (el) => el.mx(mx))
    .when(mt > 0, (el) => el.mt(mt))
    .p(p)
    .gap(6)
    .items_center()
    .rounded(rounded)
    .bg(`${color}18`)
    .border_1()
    .border_color(`${color}50`)
    .when(showIcon, (el) =>
      el.child(svg(iconPath("alert")).size(compact ? 11 : 12).flex_none().text_color(color)),
    )
    .child(div().flex_1().min_w(0).text_size(textSize).text_color(color).child(displayText))
    .when(Boolean(copyBtn), (el) => el.child(copyBtn));
}
