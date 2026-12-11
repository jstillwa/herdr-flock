// Reusable searchable model discovery dropdown and harness-aware thinking dropdown.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex, Popup, Input, InputState } from "gpui-base";
import { checking } from "herdr";
import { runTeamCli } from "../client_transport.js";
import { teamClientActions } from "../client_actions.js";
import { btn } from "./ui.js";
import { clearDropdownSearch, createDropdownSearchState } from "./dropdown.js";
import { iconPath } from "./helpers.js";

export const THINKING_BY_HARNESS = Object.freeze({
  pi: Object.freeze(["", "off", "minimal", "low", "medium", "high", "xhigh", "max"]),
  claude: Object.freeze(["", "low", "medium", "high", "xhigh", "max"]),
  agy: Object.freeze(["", "low", "medium", "high", "xhigh", "max"]),
  codex: Object.freeze(["", "low", "medium", "high", "xhigh"]),
});

export function thinkingLevelsForHarness(harness) {
  return [...(THINKING_BY_HARNESS[harness] || THINKING_BY_HARNESS.claude)];
}

export function normalizeModelMachine(machine) {
  const m = String(machine || "").trim();
  return (!m || m === "default") ? "local" : m;
}

export function createModelPickerState(prefix = "") {
  const state = {
    prefix,
    modelMenuOpen: false,
    thinkingMenuOpen: false,
    customMode: false,
    searchVal: "",
    catalogByKey: {},
    loadingKey: "",
    errorByKey: {},
    reqSeq: 0,
  };
  state.searchState = createDropdownSearchState({
    target: state,
    key: "searchVal",
    placeholder: "Search models...",
  });
  state.searchInput = state.searchState.input;
  return state;
}

export function ensureHarnessModelsLoaded(view, pickerState, cx, harness, machine = "local", opts = {}) {
  if (checking()) return;
  if (!pickerState || !cx || typeof cx.spawn !== "function") return;
  const force = Boolean(opts?.force);
  const normHarness = String(harness || "claude").trim() || "claude";
  const normMachine = normalizeModelMachine(machine);
  const key = `${normMachine}:${normHarness}`;
  if (!force && (pickerState.catalogByKey?.[key] || pickerState.loadingKey === key)) return;

  const mySeq = ++pickerState.reqSeq;
  pickerState.loadingKey = key;
  if (!pickerState.errorByKey) pickerState.errorByKey = {};
  pickerState.errorByKey[key] = "";
  cx.notify?.();

  const fetchModels = typeof view?.client?.listHarnessModels === "function"
    ? (h, o) => view.client.listHarnessModels(h, o)
    : (h, o) => teamClientActions.listHarnessModels.call({ runTeamCli }, h, o);

  cx.spawn(async (asyncCx) => {
    try {
      const res = await fetchModels(normHarness, { machine: normMachine, refresh: force });
      if (pickerState.reqSeq !== mySeq) return;
      if (pickerState.loadingKey === key) pickerState.loadingKey = "";
      if (res?.ok && res.data) {
        pickerState.catalogByKey[key] = res.data;
        pickerState.errorByKey[key] = String(res.data.error || "");
      } else {
        pickerState.errorByKey[key] = String(res?.error || "Failed to load models");
      }
    } catch (err) {
      if (pickerState.reqSeq !== mySeq) return;
      if (pickerState.loadingKey === key) pickerState.loadingKey = "";
      pickerState.errorByKey[key] = String(err?.message || err || "Failed to load models");
    } finally {
      asyncCx?.notify?.();
    }
  });
}

function renderPickerRow(t, rowId, { title, sublabel = "", badge = "", active = false, tooltip, onClick }) {
  return h_flex()
    .id(rowId).flex_none().px(8).py(5).gap(6).items_center().rounded(6)
    .bg(active ? t.selected : t.raised)
    .tooltip(tooltip).cursor_pointer().hover((s) => s.bg(t.hover)).on_click(onClick)
    .child(div().flex_none().w(12).text_size(11).font_semibold().text_color(t.accent).child(active ? "\u2713" : " "))
    .child(
      v_flex().flex_1().min_w(0).gap(1)
        .child(div().truncate().text_size(11.5).font_medium().text_color(t.foreground).child(title))
        .when(Boolean(sublabel), (el) => el.child(div().truncate().text_size(9.5).text_color(t.muted).child(sublabel))),
    )
    .when(Boolean(badge), (el) =>
      el.child(
        div().flex_none().max_w(88).truncate().px(5).py(1).rounded(4)
          .bg(t.accent + "1E").text_size(9.5).font_medium().text_color(t.accent).child(badge),
      ),
    );
}

function renderPickerTrigger(t, id, text, isActiveText, isOpen, tooltip, onClick) {
  return h_flex()
    .id(id).h(30).px(9).gap(6).items_center().rounded(6).border_1()
    .border_color(isOpen ? t.accent : t.border).bg(t.surface).text_size(11.5)
    .tooltip(tooltip).cursor_pointer().hover((s) => s.bg(t.hover).border_color(t.accent)).on_click(onClick)
    .child(div().flex_1().min_w(0).truncate().font_medium().text_color(isActiveText ? t.foreground : t.muted).child(text))
    .child(div().flex_none().text_size(10).text_color(t.dim).child(isOpen ? "\u25b4" : "\u25be"));
}

export function renderModelDropdown(t, {
  id, value = "", harness = "claude", machine = "local", pickerState, inputEl,
  allowBlank = false, blankLabel = "", placeholder = "Select model...",
  view = null, onSelect = null, tooltip = "",
}) {
  const normHarness = String(harness || "claude").trim() || "claude";
  const normMachine = normalizeModelMachine(machine);

  if (pickerState?.customMode) {
    return h_flex()
      .id(`${id}-custom-wrap`).gap(6).items_center()
      .child(div().flex_1().min_w(0).child(inputEl))
      .child(
        btn(t, `${id}-list-toggle`, "Pick from list", {
          h: 30, px: 8, textSize: 11,
          tooltip: "Switch back to discovered model list",
          onClick: (_e, evCx) => {
            if (checking()) return;
            pickerState.customMode = false;
            ensureHarnessModelsLoaded(view, pickerState, evCx, normHarness, normMachine);
            evCx?.notify?.();
          },
        }),
      );
  }

  const isOpen = Boolean(pickerState?.modelMenuOpen);
  const cleanValue = String(value || "").trim();
  const triggerText = cleanValue || (allowBlank && blankLabel ? blankLabel : placeholder);
  const triggerTip = tooltip || `Choose ${normHarness} model or enter a custom identifier`;

  const triggerEl = renderPickerTrigger(t, id, triggerText, Boolean(cleanValue), isOpen, triggerTip, (_e, evCx) => {
    if (checking() || !pickerState) return;
    const nextOpen = !pickerState.modelMenuOpen;
    pickerState.modelMenuOpen = nextOpen;
    if (nextOpen) {
      pickerState.searchInput?.focus?.();
      ensureHarnessModelsLoaded(view, pickerState, evCx, normHarness, normMachine);
    } else {
      clearDropdownSearch(pickerState.searchState, pickerState.searchInput, null, evCx);
      if (pickerState.searchState) pickerState.searchState._onDropdownSubmit = null;
    }
    evCx?.notify?.();
  });

  if (!isOpen) {
    if (pickerState?.searchState) pickerState.searchState._onDropdownSubmit = null;
    return Popup.new(`${id}-popup`, triggerEl).anchor("bottom_left");
  }

  if (globalThis.__HERDR_PERF_COUNTERS__) {
    globalThis.__HERDR_PERF_COUNTERS__.buildModelMenu =
      (globalThis.__HERDR_PERF_COUNTERS__.buildModelMenu || 0) + 1;
  }

  const key = `${normMachine}:${normHarness}`;
  const catalog = pickerState?.catalogByKey?.[key] || null;
  const isLoading = pickerState?.loadingKey === key;
  const errorMsg = pickerState?.errorByKey?.[key] || "";
  const query = String(pickerState?.searchVal || "").trim().toLowerCase();
  const rawModels = Array.isArray(catalog?.models) ? catalog.models : [];
  const filteredModels = rawModels.filter((m) => {
    if (!m?.id) return false;
    if (!query) return true;
    return `${m.id} ${m.label || ""} ${m.group || ""}`.toLowerCase().includes(query);
  });
  const showErrorBanner = !isLoading && Boolean(errorMsg);
  const blankText = blankLabel || "Inherit default";
  const showBlankRow = Boolean(allowBlank) && (!query || blankText.toLowerCase().includes(query) || "inherit default".includes(query));
  const rowCount = Math.max(1, (showErrorBanner ? 1 : 0) + (showBlankRow ? 1 : 0) + filteredModels.length);
  const listHeight = Math.min(260, Math.max(48, rowCount * 36 + 10));

  const closeModelMenu = (evCx) => {
    clearDropdownSearch(pickerState?.searchState, pickerState?.searchInput, null, evCx);
    if (pickerState?.searchState) pickerState.searchState._onDropdownSubmit = null;
    if (pickerState) pickerState.modelMenuOpen = false;
    evCx?.notify?.();
  };

  let enterPicked = false;
  const pickFirstModel = (evCx) => {
    if (enterPicked) return false;
    const hasFirst = showBlankRow || filteredModels.length > 0;
    if (!hasFirst) return false;
    enterPicked = true;
    const pickedId = showBlankRow ? "" : filteredModels[0].id;
    if (typeof onSelect === "function") onSelect(pickedId, evCx);
    closeModelMenu(evCx);
    return true;
  };
  if (pickerState?.searchState) {
    pickerState.searchState._onDropdownSubmit = (evCx) => {
      pickFirstModel(evCx);
    };
  }

  const menuEl = v_flex()
    .id(`${id}-menu`).w(320).rounded(8).border_1().border_color(t.border).bg(t.raised).shadow_lg().text_color(t.foreground)
    .on_mouse_down_out((_e, evCx) => {
      if (pickerState?.modelMenuOpen) closeModelMenu(evCx);
    })
    .on_key_down((e, evCx) => {
      const k = String(e?.key || "").toLowerCase();
      if (k === "escape") {
        if (query && pickerState?.searchInput) {
          clearDropdownSearch(pickerState.searchState, pickerState.searchInput, null, evCx);
          pickerState.searchInput.focus?.();
          evCx?.notify?.();
        } else {
          closeModelMenu(evCx);
        }
        evCx?.stop_propagation?.();
        return;
      }
      if (k === "enter") {
        if (pickFirstModel(evCx)) {
          evCx?.stop_propagation?.();
        }
      }
    })
    .child(
      h_flex()
        .id(`${id}-controls`).flex_none().p(6).gap(5).items_center().border_b(1).border_color(t.border)
        .child(
          h_flex()
            .id(`${id}-search`).flex_1().min_w(0).h(26).px(7).gap(5).items_center().rounded(6)
            .border_1().border_color(t.input).bg(t.background)
            .child(svg(iconPath("search")).size(11).flex_none().text_color(t.dim))
            .when(Boolean(pickerState?.searchInput), (el) =>
              el.child(Input.new(pickerState.searchInput).flex_1().min_w(0).text_size(11).text_color(t.foreground)),
            ),
        )
        .child(
          btn(t, `${id}-refresh`, isLoading ? "..." : "Refresh", {
            h: 26, px: 7, textSize: 10.5, disabled: isLoading,
            tooltip: `Re-discover ${normHarness} models`,
            onClick: (_e, evCx) => {
              if (checking()) return;
              ensureHarnessModelsLoaded(view, pickerState, evCx, normHarness, normMachine, { force: true });
            },
          }),
        )
        .child(
          btn(t, `${id}-custom-toggle`, "Custom...", {
            h: 26, px: 7, textSize: 10.5,
            tooltip: "Type an arbitrary model ID manually",
            onClick: (_e, evCx) => {
              if (checking() || !pickerState) return;
              pickerState.customMode = true;
              closeModelMenu(evCx);
            },
          }),
        ),
    )
    .child(
      v_flex()
        .id(`${id}-scroll`).h(listHeight).p(4).gap(2).overflow_y_scrollbar()
        .when(showErrorBanner, (el) =>
          el.child(div().id(`${id}-error`).px(8).py(6).text_size(11).text_color(t.blocked).child(errorMsg)),
        )
        .when(showBlankRow, (el) =>
          el.child(
            renderPickerRow(t, `${id}-item-blank`, {
              title: blankText, badge: "default", active: cleanValue === "",
              tooltip: "Clear override and inherit default model",
              onClick: (_e, evCx) => {
                if (checking()) return;
                if (typeof onSelect === "function") onSelect("", evCx);
                closeModelMenu(evCx);
              },
            }),
          ),
        )
        .when(isLoading && filteredModels.length === 0, (el) =>
          el.child(div().id(`${id}-loading`).p(10).text_size(11).text_color(t.dim).child(`Loading ${normHarness} models...`)),
        )
        .when(!isLoading && !errorMsg && !showBlankRow && filteredModels.length === 0, (el) =>
          el.child(div().id(`${id}-empty`).p(10).text_size(11).text_color(t.dim).child("No matches")),
        )
        .children(
          filteredModels.map((m, idx) => {
            const label = String(m.label || m.id);
            return renderPickerRow(t, `${id}-item-${idx}`, {
              title: label,
              sublabel: label !== m.id ? m.id : "",
              badge: m.group || "",
              active: cleanValue === m.id,
              tooltip: m.group ? `Select ${m.id} (${m.group})` : `Select model ${m.id}`,
              onClick: (_e, evCx) => {
                if (checking()) return;
                if (typeof onSelect === "function") onSelect(m.id, evCx);
                closeModelMenu(evCx);
              },
            });
          }),
        ),
    );

  return Popup.new(`${id}-popup`, triggerEl).anchor("bottom_left").content(menuEl);
}

export function renderThinkingDropdown(t, {
  id, value = "", harness = "claude", open = false, onOpenChange = null, onSelect = null, tooltip = "",
}) {
  const normHarness = String(harness || "claude").trim() || "claude";
  const cleanValue = String(value || "").trim();
  const isOpen = Boolean(open);

  const triggerEl = renderPickerTrigger(
    t, id, cleanValue || "default", Boolean(cleanValue), isOpen,
    tooltip || `Choose thinking effort for ${normHarness}`,
    (_e, evCx) => {
      if (checking()) return;
      if (typeof onOpenChange === "function") onOpenChange(!isOpen, evCx);
    },
  );

  if (!isOpen) {
    return Popup.new(`${id}-popup`, triggerEl).anchor("bottom_left");
  }

  if (globalThis.__HERDR_PERF_COUNTERS__) {
    globalThis.__HERDR_PERF_COUNTERS__.buildThinkingMenu =
      (globalThis.__HERDR_PERF_COUNTERS__.buildThinkingMenu || 0) + 1;
  }

  const baseLevels = thinkingLevelsForHarness(normHarness);
  const levels = cleanValue && !baseLevels.includes(cleanValue) ? [...baseLevels, cleanValue] : baseLevels;
  const listHeight = Math.min(240, Math.max(44, levels.length * 30 + 8));

  const menuEl = v_flex()
    .id(`${id}-menu`).w(180).rounded(8).border_1().border_color(t.border).bg(t.raised).shadow_lg().text_color(t.foreground)
    .on_mouse_down_out((_e, evCx) => {
      if (isOpen && typeof onOpenChange === "function") onOpenChange(false, evCx);
    })
    .child(
      v_flex()
        .id(`${id}-scroll`).h(listHeight).p(4).gap(2).overflow_y_scrollbar()
        .children(
          levels.map((lvl) => {
            const itemLabel = lvl || "default";
            return renderPickerRow(t, `${id}-item-${itemLabel}`, {
              title: itemLabel,
              active: cleanValue === lvl,
              tooltip: lvl ? `Set thinking level to ${lvl}` : "Use harness default thinking level",
              onClick: (_e, evCx) => {
                if (checking()) return;
                if (typeof onSelect === "function") onSelect(lvl, evCx);
                if (typeof onOpenChange === "function") onOpenChange(false, evCx);
              },
            });
          }),
        ),
    );

  return Popup.new(`${id}-popup`, triggerEl).anchor("bottom_left").content(menuEl);
}
