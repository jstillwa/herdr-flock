// Reusable native Popup dropdown and agent folder grouping helpers.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex, Popup, Input, InputState } from "gpui-base";
import { checking } from "herdr";
import { SENTINELS } from "../constants.js";
import { bindField } from "./ui.js";
import { iconPath, formatModelWithThinking } from "./helpers.js";

export const SEARCH_MIN_ITEMS = 8;

export function createDropdownSearchState(opts = {}) {
  const {
    placeholder = "Search...",
    value = "",
    target = null,
    key = "",
    onChange = null,
  } = opts || {};
  const state = target || { value: String(value || "") };
  const valueKey = target && key ? key : "value";
  if (state[valueKey] === undefined) state[valueKey] = String(value || "");
  const inp = InputState.new({ placeholder, value: String(state[valueKey] || "") });
  const bound = bindField(state, valueKey, inp, {
    onChange: (next, st, evCx) => {
      if (typeof onChange === "function") onChange(next, st, evCx);
    },
  });
  bound.on("submit", (_e, evCx) => {
    if (typeof state._onDropdownSubmit === "function") {
      state._onDropdownSubmit(evCx);
    }
  });
  if (target) {
    return {
      get value() {
        return String(state[valueKey] || "");
      },
      set value(v) {
        state[valueKey] = String(v ?? "");
      },
      input: bound,
      _target: state,
      _valueKey: valueKey,
      get _onDropdownSubmit() {
        return state._onDropdownSubmit;
      },
      set _onDropdownSubmit(fn) {
        state._onDropdownSubmit = fn;
      },
    };
  }
  state.input = bound;
  state._valueKey = valueKey;
  return state;
}

export function clearDropdownSearch(searchState, searchInput, onSearchChange, evCx) {
  if (searchState) {
    searchState.value = "";
    if (searchState.input && searchState.input.value() !== "") {
      searchState.input.set_value("");
    }
  } else if (searchInput && searchInput.value() !== "") {
    searchInput.set_value("");
  }
  if (typeof onSearchChange === "function") {
    onSearchChange("", evCx);
  }
}

export function countSectionItems(rawSections, rawItems) {
  if (Array.isArray(rawSections)) {
    let n = 0;
    for (const sec of rawSections) {
      if (Array.isArray(sec?.items)) n += sec.items.length;
    }
    return n;
  }
  return Array.isArray(rawItems) ? rawItems.length : 0;
}

export function filterDropdownSections(baseSections, rawQuery) {
  const q = String(rawQuery || "").trim().toLowerCase();
  const filteredSections = [];
  let totalItems = 0;
  for (const sec of baseSections || []) {
    const heading = String(sec?.heading || "");
    const headingMatches = Boolean(q) && heading.toLowerCase().includes(q);
    const items = (sec?.items || []).filter((it) => {
      if (!it) return false;
      if (!q || headingMatches) return true;
      const hay = [
        it.label || "",
        it.sublabel || "",
        it.value || "",
        it.badge || "",
        it.group || "",
        heading,
      ]
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });
    if (items.length > 0) {
      filteredSections.push({ heading, items });
      totalItems += items.length;
    }
  }
  return { filteredSections, totalItems, query: q };
}

export function renderSearchInputBox(t, id, searchInput, opts = {}) {
  const {
    height = 26,
    px = 8,
    gap = 6,
    rounded = 6,
    textSize = 11,
    iconSize = 11,
    margin = null,
    mb = null,
    flex1 = false,
  } = opts || {};
  return h_flex()
    .id(id)
    .h(height)
    .px(px)
    .gap(gap)
    .items_center()
    .rounded(rounded)
    .border_1()
    .border_color(t.input)
    .bg(t.background)
    .when(flex1, (el) => el.flex_1().min_w(0))
    .when(!flex1, (el) => el.flex_none())
    .when(margin !== null, (el) => el.m(margin))
    .when(mb !== null, (el) => el.mb(mb))
    .child(svg(iconPath("search")).size(iconSize).flex_none().text_color(t.dim))
    .child(
      Input.new(searchInput)
        .flex_1()
        .min_w(0)
        .text_size(textSize)
        .text_color(t.foreground),
    );
}

function sanitizeIdPart(raw) {
  const clean = String(raw ?? "")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "-")
    .replace(/^-+|-+$/g, "");
  return clean || "none";
}

export function collectAgentFolders(profiles) {
  const seen = new Set();
  for (const p of profiles || []) {
    const f = String(p?.folder || "").trim();
    if (f) seen.add(f);
  }
  return Array.from(seen).sort((a, b) => a.localeCompare(b));
}

export function groupProfilesByFolder(profiles) {
  const list = Array.isArray(profiles) ? profiles : [];
  if (list.length === 0) return [];

  const byFolder = new Map();
  const ungrouped = [];
  let hasNamedFolder = false;

  for (const p of list) {
    const folder = String(p?.folder || "").trim();
    if (folder) {
      hasNamedFolder = true;
      if (!byFolder.has(folder)) byFolder.set(folder, []);
      byFolder.get(folder).push(p);
    } else {
      ungrouped.push(p);
    }
  }

  if (!hasNamedFolder) {
    return [{ folder: "", label: "", items: [...list] }];
  }

  const out = [];
  const sortedNames = Array.from(byFolder.keys()).sort((a, b) => a.localeCompare(b));
  for (const name of sortedNames) {
    out.push({ folder: name, label: name, items: byFolder.get(name) });
  }
  if (ungrouped.length > 0) {
    out.push({ folder: "", label: "Ungrouped", items: ungrouped });
  }
  return out;
}

export function buildAgentDropdownSections(profiles, opts = {}) {
  const {
    includeNone = false,
    noneLabel = "(none)",
    includeHuman = false,
    selectedValue = "",
    selectedSet = null,
    searchQuery = "",
    onSelect = null,
    existingSet = null,
  } = opts || {};

  const query = String(searchQuery || "").trim().toLowerCase();
  const isSelected = (val) => (selectedSet ? selectedSet.has(val) : selectedValue === val);
  const pick = (slug, evCx) => {
    if (typeof onSelect === "function") onSelect(slug, evCx);
  };

  const sections = [];
  const specialItems = [];
  if (includeNone) {
    const hay = `${noneLabel} none`.toLowerCase();
    if (!query || hay.includes(query)) {
      specialItems.push({
        value: "",
        label: noneLabel,
        sublabel: "",
        badge: "",
        tooltip: "Clear selection (none)",
        active: isSelected(""),
        onSelect: (evCx) => pick("", evCx),
      });
    }
  }
  if (includeHuman) {
    const hay = "human operator".toLowerCase();
    if (!query || hay.includes(query)) {
      specialItems.push({
        value: "human",
        label: "human",
        sublabel: "Operator / human note",
        badge: "Human",
        tooltip: "Assign or attribute to human operator",
        active: isSelected("human"),
        onSelect: (evCx) => pick("human", evCx),
      });
    }
  }
  if (specialItems.length > 0) {
    sections.push({ heading: "", items: specialItems });
  }

  const filtered = (profiles || []).filter((p) => {
    if (!p?.slug) return false;
    if (!query) return true;
    const hay = [
      p.slug,
      p.display_name || "",
      p.role || "",
      p.harness || "",
      p.model || "",
      p.folder || "",
    ]
      .join(" ")
      .toLowerCase();
    return hay.includes(query);
  });

  const groups = groupProfilesByFolder(filtered);
  for (const grp of groups) {
    sections.push({
      heading: grp.label,
      items: grp.items.map((p) => {
        const hasDisplay = p.display_name && p.display_name !== p.slug;
        const label = hasDisplay ? `${p.display_name} (${p.slug})` : p.slug;
        const sublabel = [p.harness, formatModelWithThinking(p.model, p.thinking)].filter(Boolean).join(" / ");
        const isLive = existingSet ? existingSet.has(p.slug) : false;
        const badge = isLive ? `${p.role || "Agent"} (live)` : (p.role || "");
        return {
          value: p.slug,
          label,
          sublabel,
          badge,
          tooltip: `Select agent ${label}`,
          active: isSelected(p.slug),
          onSelect: (evCx) => pick(p.slug, evCx),
        };
      }),
    });
  }

  return sections;
}

function renderDropdownTrigger(t, { id, isOpen, disabled, triggerLabel, placeholder, triggerPrefix, triggerBadge, triggerWidth, compact, tooltip, activeSearchInput, rawSearchValue, minSearchItems, rawSections, rawItems, onOpenChange, closeDropdown }) {
  const triggerText = String(triggerLabel || "").trim() || placeholder;
  const triggerTip = tooltip || (triggerPrefix
    ? `Choose ${triggerPrefix.replace(/:$/, "").toLowerCase()} (current: ${triggerText})`
    : `Choose option (current: ${triggerText})`);
  return h_flex()
    .id(id)
    .h(compact ? 26 : 30)
    .px(8)
    .gap(6)
    .flex_none()
    .items_center()
    .rounded(6)
    .border_1()
    .border_color(isOpen ? t.accent : t.border)
    .bg(t.surface)
    .text_size(compact ? 11 : 11.5)
    .tooltip(triggerTip)
    .when(triggerWidth === "full", (el) => el.w_full())
    .when(typeof triggerWidth === "number", (el) => el.w(triggerWidth))
    .when(disabled, (el) => el.opacity(0.45))
    .when(!disabled, (el) =>
      el
        .cursor_pointer()
        .hover((s) => s.bg(t.hover).border_color(t.accent))
        .on_click((_e, evCx) => {
          if (checking()) return;
          if (!isOpen) {
            if (activeSearchInput) {
              const rawCount = countSectionItems(rawSections, rawItems);
              const hasQuery = Boolean(String(rawSearchValue || "").trim());
              if (rawCount > minSearchItems || hasQuery) activeSearchInput.focus?.();
            }
            if (typeof onOpenChange === "function") onOpenChange(true, evCx);
          } else {
            closeDropdown(evCx);
          }
        }),
    )
    .when(Boolean(triggerPrefix), (el) => el.child(div().flex_none().text_size(compact ? 10.5 : 11).font_medium().text_color(t.dim).child(triggerPrefix)))
    .child(div().when(Boolean(triggerWidth), (el) => el.flex_1().min_w(0)).truncate().font_medium().text_color(disabled ? t.dim : (triggerLabel ? t.foreground : t.muted)).child(triggerText))
    .when(Boolean(triggerBadge), (el) => el.child(div().flex_none().px(5).py(1).rounded(4).bg(t.accent + "22").text_size(10).font_semibold().text_color(t.accent).child(String(triggerBadge))))
    .child(div().flex_none().text_size(10).text_color(t.dim).child(isOpen ? "\u25b4" : "\u25be"));
}

function buildDropdownMenuItems(t, id, filteredSections, multi, closeDropdown) {
  const seenItemIds = new Set();
  const nextItemId = (val, idx) => {
    const base = `${id}-item-${sanitizeIdPart(val)}`;
    if (!seenItemIds.has(base)) { seenItemIds.add(base); return base; }
    const dedup = `${base}-${idx}`;
    seenItemIds.add(dedup);
    return dedup;
  };
  let itemIdx = 0;
  let hasSublabels = false;
  let headingCount = 0;
  const menuChildren = [];
  for (let sIdx = 0; sIdx < filteredSections.length; sIdx++) {
    const sec = filteredSections[sIdx];
    if (sec.heading) {
      headingCount += 1;
      menuChildren.push(div().id(`${id}-sec-${sIdx}`).flex_none().px(8).pt(sIdx === 0 ? 3 : 6).pb(2).text_size(10).font_semibold().text_color(t.dim).child(sec.heading));
    }
    for (const item of sec.items) {
      if (item?.sublabel) hasSublabels = true;
      const rowId = nextItemId(item.value, itemIdx++);
      const rowDisabled = Boolean(item.disabled);
      const isActive = Boolean(item.active);
      menuChildren.push(
        h_flex()
          .id(rowId)
          .flex_none()
          .px(8)
          .py(5)
          .gap(7)
          .items_center()
          .rounded(6)
          .bg(isActive ? t.selected : t.raised)
          .tooltip(item.tooltip || item.sublabel || (item.label ? `Select ${item.label}` : `Select ${String(item.value ?? "")}`))
          .when(rowDisabled, (el) => el.opacity(0.45))
          .when(!rowDisabled, (el) =>
            el.cursor_pointer().hover((s) => s.bg(t.hover)).on_click((_e, evCx) => {
              if (typeof item.onSelect === "function") item.onSelect(evCx);
              if (!multi && !item.keepOpen) closeDropdown(evCx);
            }),
          )
          .when(multi, (el) => el.child(div().flex_none().w(22).text_size(10.5).font_semibold().text_color(isActive ? t.done : t.dim).child(isActive ? "[x]" : "[ ]")))
          .when(!multi, (el) => el.child(div().flex_none().w(12).text_size(11).font_semibold().text_color(t.accent).child(isActive ? "\u2713" : " ")))
          .child(
            v_flex()
              .flex_1()
              .min_w(0)
              .gap(1)
              .child(div().truncate().text_size(11.5).font_medium().text_color(t.foreground).child(item.label || String(item.value ?? "")))
              .when(Boolean(item.sublabel), (inner) => inner.child(div().truncate().text_size(10).text_color(t.muted).child(item.sublabel))),
          )
          .when(Boolean(item.badge), (el) => el.child(div().flex_none().max_w(96).truncate().px(5).py(1).rounded(4).bg(t.accent + "1E").text_size(9.5).font_medium().text_color(t.accent).child(item.badge))),
      );
    }
  }
  return { menuChildren, hasSublabels, headingCount };
}

function renderDropdownMenu(t, { id, width, isOpen, multi, emptyText, activeSearchInput, searchState, onSearchChange, showSearchBox, query: q, totalItems, filteredSections, closeDropdown, pickFirstMatch, footerEl = null }) {
  const { menuChildren, hasSublabels, headingCount } = buildDropdownMenuItems(t, id, filteredSections, multi, closeDropdown);
  const rowH = hasSublabels ? 40 : 30;
  const listHeight = Math.min(260, Math.max(44, totalItems * rowH + headingCount * 22 + 12));
  return v_flex()
    .id(`${id}-menu`)
    .w(width)
    .rounded(8)
    .border_1()
    .border_color(t.border)
    .bg(t.raised)
    .shadow_lg()
    .text_color(t.foreground)
    .on_mouse_down_out((_e, evCx) => {
      if (isOpen) closeDropdown(evCx);
    })
    .on_key_down((e, evCx) => {
      const key = String(e?.key || "").toLowerCase();
      if (key === "escape") {
        if (q && activeSearchInput) {
          clearDropdownSearch(searchState, activeSearchInput, onSearchChange, evCx);
          activeSearchInput.focus?.();
          evCx?.notify?.();
        } else {
          closeDropdown(evCx);
        }
        evCx?.stop_propagation?.();
        return;
      }
      if (key === "enter" && pickFirstMatch(evCx)) evCx?.stop_propagation?.();
    })
    .when(showSearchBox, (el) => el.child(renderSearchInputBox(t, `${id}-search-wrap`, activeSearchInput, { margin: 6, mb: 2 })))
    .child(
      v_flex()
        .id(`${id}-scroll`)
        .h(listHeight)
        .p(4)
        .gap(2)
        .overflow_y_scrollbar()
        .when(totalItems === 0, (el) => el.child(div().id(`${id}-empty`).p(10).text_size(11).text_color(t.dim).child(emptyText)))
        .children(menuChildren),
    )
    .when(multi, (el) =>
      el.child(
        h_flex()
          .id(`${id}-footer`)
          .flex_none()
          .px(8)
          .py(6)
          .justify_end()
          .border_t(1)
          .border_color(t.border)
          .child(div().id(`${id}-done`).px(10).py(3).rounded(5).bg(t.solid).text_size(11).font_medium().text_color(t.solid_foreground).tooltip("Close selection menu").cursor_pointer().hover((s) => s.opacity(0.9)).on_click((_e, evCx) => closeDropdown(evCx)).child("Done")),
      ),
    )
    .when(Boolean(footerEl), (el) => el.child(footerEl));
}

export function renderDropdown(t, opts = {}) {
  const {
    id, open = false, onOpenChange = null, triggerLabel = "", placeholder = "Select...",
    triggerPrefix = "", triggerBadge = "", width = 280, triggerWidth = null, compact = false,
    disabled = false, tooltip = "", searchState = null, searchInput = null, searchValue = undefined,
    onSearchChange = null, minSearchItems = SEARCH_MIN_ITEMS, sections: rawSections = null,
    items: rawItems = null, multi = false, emptyText = "No matches", footerEl = null,
  } = opts || {};

  const activeSearchInput = searchState?.input || searchInput || null;
  const rawSearchValue = searchState ? searchState.value : (searchValue !== undefined ? searchValue : (activeSearchInput ? activeSearchInput.value() : ""));
  const closeDropdown = (evCx) => {
    clearDropdownSearch(searchState, activeSearchInput, onSearchChange, evCx);
    if (searchState) searchState._onDropdownSubmit = null;
    if (typeof onOpenChange === "function") onOpenChange(false, evCx);
  };
  const isOpen = Boolean(open) && !disabled;
  const triggerEl = renderDropdownTrigger(t, {
    id, isOpen, disabled, triggerLabel, placeholder, triggerPrefix, triggerBadge, triggerWidth,
    compact, tooltip, activeSearchInput, rawSearchValue, minSearchItems, rawSections, rawItems, onOpenChange, closeDropdown,
  });
  if (!isOpen) {
    if (searchState) searchState._onDropdownSubmit = null;
    return Popup.new(`${id}-popup`, triggerEl).anchor("bottom_left");
  }
  if (globalThis.__HERDR_PERF_COUNTERS__) {
    globalThis.__HERDR_PERF_COUNTERS__.buildDropdownMenu = (globalThis.__HERDR_PERF_COUNTERS__.buildDropdownMenu || 0) + 1;
  }
  const baseSections = Array.isArray(rawSections) ? rawSections : (Array.isArray(rawItems) ? [{ heading: "", items: rawItems }] : []);
  const rawTotalItems = countSectionItems(baseSections, null);
  const { filteredSections, totalItems, query } = filterDropdownSections(baseSections, rawSearchValue);
  const showSearchBox = Boolean(activeSearchInput) && (rawTotalItems > minSearchItems || Boolean(query));

  let firstSelectable = null;
  for (const sec of filteredSections) {
    for (const it of sec.items) { if (it && !it.disabled) { firstSelectable = it; break; } }
    if (firstSelectable) break;
  }
  let enterPicked = false;
  const pickFirstMatch = (evCx) => {
    if (enterPicked || !firstSelectable) return false;
    enterPicked = true;
    if (typeof firstSelectable.onSelect === "function") firstSelectable.onSelect(evCx);
    if (!multi) closeDropdown(evCx);
    return true;
  };
  if (searchState) searchState._onDropdownSubmit = (evCx) => { pickFirstMatch(evCx); };

  const menuEl = renderDropdownMenu(t, {
    id, width, isOpen, multi, emptyText, activeSearchInput, searchState, onSearchChange,
    showSearchBox, query, totalItems, filteredSections, closeDropdown, pickFirstMatch, footerEl,
  });
  return Popup.new(`${id}-popup`, triggerEl).anchor("bottom_left").content(menuEl);
}

export function renderProjectDropdown(t, opts = {}) {
  const {
    id = "project-dropdown",
    open = false,
    selectedProject = SENTINELS.FILTER_ALL,
    projects = [],
    onOpenChange = null,
    onSelect = null,
    width = 220,
    triggerWidth = null,
    compact = true,
    allLabel = "All",
    triggerPrefix = "Project:",
    tooltip = "",
    searchState = null,
    searchInput = null,
    searchValue = undefined,
    onSearchChange = null,
    minSearchItems = SEARCH_MIN_ITEMS,
    emptyText = "No matches",
  } = opts || {};

  const list = Array.isArray(projects) ? projects : [];
  const active = selectedProject || SENTINELS.FILTER_ALL;
  const triggerLabel = active === SENTINELS.FILTER_ALL ? allLabel : active;

  return renderDropdown(t, {
    id,
    open: Boolean(open),
    onOpenChange,
    triggerPrefix,
    triggerLabel,
    compact,
    width,
    triggerWidth,
    tooltip: tooltip || "Filter by project",
    searchState,
    searchInput,
    searchValue,
    onSearchChange,
    minSearchItems,
    emptyText,
    sections: [
      {
        heading: "",
        items: [
          {
            value: SENTINELS.FILTER_ALL,
            label: allLabel,
            tooltip: "Show items from all projects",
            active: active === SENTINELS.FILTER_ALL,
            onSelect: (evCx) => {
              if (typeof onSelect === "function") onSelect(SENTINELS.FILTER_ALL, evCx);
            },
          },
          ...list.map((proj) => ({
            value: proj,
            label: proj,
            tooltip: `Filter to project ${proj}`,
            active: active === proj,
            onSelect: (evCx) => {
              if (typeof onSelect === "function") onSelect(proj, evCx);
            },
          })),
        ],
      },
    ],
  });
}
