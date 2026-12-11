// Sidebar search box, status/scope pills, conditional machine/project filters, and inline Views menu.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex, Input } from "gpui-base";
import { openOverlay, setShared } from "herdr";
import { SHARED_KEYS, SENTINELS } from "../../constants.js";
import {
  applySavedView,
  clearSidebarFilters,
  formatSavedViewSummary,
  getSavedViews,
  iconPath,
  isMachineOffline,
  resolveActiveSavedView,
  saveQuickSavedView,
  suggestSavedViewName,
} from "../helpers.js";
import { btn } from "../ui.js";
import { SEARCH_MIN_ITEMS, renderDropdown, renderProjectDropdown } from "../dropdown.js";
import { SIDEBAR_SCOPE_FILTERS, SIDEBAR_STATUS_FILTERS } from "./filter_helpers.js";

function renderAgentSearchBox(view, t) {
  const hasQuery = Boolean(view.agentSearchText);
  return h_flex()
    .id("team-agent-search-box")
    .h(26)
    .px(8)
    .gap(6)
    .items_center()
    .rounded(7)
    .border_1()
    .border_color(view.agentSearchFocused ? t.accent : t.input)
    .bg(t.background)
    .child(svg(iconPath("search")).size(12).flex_none().text_color(t.dim))
    .child(
      Input.new(view.agentSearchInput)
        .flex_1()
        .min_w(0)
        .text_size(12)
        .text_color(t.foreground),
    )
    .when(hasQuery, (el) =>
      el.child(
        div()
          .id("team-agent-search-clear")
          .px(4)
          .py(1)
          .flex_none()
          .rounded(4)
          .text_size(10)
          .text_color(t.muted)
          .cursor_pointer()
          .hover((s) => s.bg(t.hover).text_color(t.foreground))
          .tooltip("Clear agent search query")
          .on_click((_e, evCx) => {
            view.agentSearchText = "";
            setShared(SHARED_KEYS.SIDEBAR_SEARCH, "");
            if (view.agentSearchInput && view.agentSearchInput.value() !== "") {
              view.agentSearchInput.set_value("");
            }
            evCx?.notify?.();
          })
          .child("x"),
      ),
    );
}

function renderStatusFilterPills(t, statusFilter, statusCounts) {
  const counts = statusCounts || { all: 0, attention: 0, working: 0, idle: 0 };
  return h_flex()
    .id("team-status-pills")
    .flex_wrap()
    .gap(3)
    .children(
      SIDEBAR_STATUS_FILTERS.map((f) => {
        const active = statusFilter === f.id;
        const count = f.id === SENTINELS.FILTER_ALL ? 0 : (counts[f.id] || 0);
        const label = count > 0 ? `${f.label} ${count}` : f.label;
        const isAttn = f.id === "attention";
        const isWork = f.id === "working";
        const activeBorder = isAttn ? t.blocked : (isWork ? t.working : t.accent);
        const activeText = isAttn ? t.blocked : (isWork ? t.working : t.foreground);
        const inactiveText = isAttn && count > 0 ? t.blocked : t.muted;
        return div()
          .id(`team-status-pill-${f.id}`)
          .px(6)
          .py(2)
          .rounded(5)
          .text_size(10)
          .font_medium()
          .tooltip(f.tip)
          .cursor_pointer()
          .when(active, (el) =>
            el.bg(t.selected).text_color(activeText).border_1().border_color(activeBorder),
          )
          .when(!active, (el) =>
            el
              .bg(t.raised)
              .text_color(inactiveText)
              .border_1()
              .border_color(t.border)
              .hover((s) => s.bg(t.hover).text_color(t.foreground)),
          )
          .on_click((_e, evCx) => {
            setShared(SHARED_KEYS.SIDEBAR_STATUS_FILTER, f.id);
            evCx?.notify?.();
          })
          .child(label);
      }),
    );
}

function renderScopeFilterPills(t, scopeFilter) {
  return h_flex()
    .id("team-scope-pills")
    .flex_wrap()
    .gap(3)
    .children(
      SIDEBAR_SCOPE_FILTERS.map((f) => {
        const active = scopeFilter === f.id;
        return div()
          .id(`team-scope-pill-${f.id}`)
          .px(6)
          .py(2)
          .rounded(5)
          .text_size(10)
          .font_medium()
          .tooltip(f.tip)
          .cursor_pointer()
          .when(active, (el) =>
            el.bg(t.selected).text_color(t.foreground).border_1().border_color(t.accent),
          )
          .when(!active, (el) =>
            el
              .bg(t.raised)
              .text_color(t.muted)
              .border_1()
              .border_color(t.border)
              .hover((s) => s.bg(t.hover).text_color(t.foreground)),
          )
          .on_click((_e, evCx) => {
            setShared(SHARED_KEYS.SIDEBAR_SCOPE_FILTER, f.id);
            evCx?.notify?.();
          })
          .child(f.label);
      }),
    );
}

function renderMachineFilter(view, t, { machineOptions, machineFilter, connectedMachines }) {
  if (machineOptions.length <= 2 && machineFilter === SENTINELS.FILTER_ALL) {
    return null;
  }
  if (machineOptions.length > SEARCH_MIN_ITEMS) {
    return renderDropdown(t, {
      id: "team-machine-dropdown",
      open: Boolean(view.sidebarMachineMenuOpen),
      onOpenChange: (next, evCx) => {
        view.sidebarMachineMenuOpen = Boolean(next);
        evCx.notify();
      },
      triggerPrefix: "Machine:",
      triggerLabel: machineFilter === SENTINELS.FILTER_ALL ? "All" : machineFilter,
      triggerWidth: "full",
      compact: true,
      width: 220,
      tooltip: "Filter sidebar agents by machine",
      searchState: view.sidebarMachineSearch,
      items: machineOptions.map((m) => {
        const mOffline = m !== SENTINELS.FILTER_ALL && isMachineOffline(m, connectedMachines);
        const label = m === SENTINELS.FILTER_ALL ? "All" : (mOffline ? `${m} (offline)` : m);
        return {
          value: m,
          label,
          badge: mOffline ? "offline" : "",
          tooltip: m === SENTINELS.FILTER_ALL
            ? "Show agents across all machines"
            : (mOffline ? `Filter agents on ${m} (currently offline)` : `Filter agents on ${m}`),
          active: machineFilter === m,
          onSelect: () => setShared(SHARED_KEYS.MACHINE_FILTER, m),
        };
      }),
    });
  }
  return h_flex()
    .id("team-machine-pills")
    .flex_wrap()
    .gap(3)
    .children(
      machineOptions.map((m) => {
        const active = machineFilter === m;
        const mOffline = m !== SENTINELS.FILTER_ALL && isMachineOffline(m, connectedMachines);
        const label = m === SENTINELS.FILTER_ALL ? "All" : (mOffline ? `${m} (off)` : m);
        return div()
          .id(`team-machine-pill-${m}`)
          .px(6)
          .py(2)
          .rounded(5)
          .text_size(10)
          .font_medium()
          .tooltip(
            m === SENTINELS.FILTER_ALL
              ? "Show agents across all machines"
              : (mOffline ? `Filter agents on ${m} (currently offline)` : `Filter agents on ${m}`),
          )
          .cursor_pointer()
          .when(active, (el) =>
            el.bg(t.selected).text_color(mOffline ? t.blocked : t.foreground).border_1().border_color(mOffline ? t.blocked : t.accent),
          )
          .when(!active, (el) =>
            el
              .bg(t.raised)
              .text_color(mOffline ? t.blocked : t.muted)
              .border_1()
              .border_color(t.border)
              .hover((s) => s.bg(t.hover).text_color(t.foreground)),
          )
          .on_click(() => setShared(SHARED_KEYS.MACHINE_FILTER, m))
          .child(label);
      }),
    );
}

function renderSavedViewsQuickSaveFooter(view, t) {
  if (!view.sidebarQuickSaveOpen || !view.sidebarQuickSaveInput) return null;
  return h_flex()
    .id("team-saved-views-quick-save-bar")
    .flex_none()
    .p(6)
    .gap(5)
    .items_center()
    .border_t(1)
    .border_color(t.border)
    .bg(t.surface)
    .child(
      h_flex()
        .id("team-saved-views-quick-save-input-wrap")
        .flex_1()
        .min_w(0)
        .h(26)
        .px(7)
        .items_center()
        .rounded(6)
        .border_1()
        .border_color(t.input)
        .bg(t.background)
        .child(Input.new(view.sidebarQuickSaveInput).flex_1().min_w(0).text_size(11).text_color(t.foreground)),
    )
    .child(
      btn(t, "team-saved-views-quick-save-submit", "Save", {
        primary: true,
        h: 24,
        px: 8,
        textSize: 10.5,
        tooltip: "Save current view and sidebar filters",
        onClick: (_e, evCx) => saveQuickSavedView(view.sidebarQuickSaveName, view, evCx),
      }),
    )
    .child(
      btn(t, "team-saved-views-quick-save-cancel", "Cancel", {
        h: 24,
        px: 7,
        textSize: 10.5,
        tooltip: "Cancel inline quick-save",
        onClick: (_e, evCx) => {
          view.sidebarQuickSaveOpen = false;
          evCx?.notify?.();
        },
      }),
    );
}

function renderSavedViewsDropdown(view, t, { hasActiveFilters }) {
  const savedViews = getSavedViews();
  const { view: activeSv, modified: activeModified } = resolveActiveSavedView(savedViews, view);
  const triggerLabel = activeSv
    ? (activeModified ? `${activeSv.name}*` : activeSv.name)
    : (savedViews.length > 0 ? `${savedViews.length} saved` : "Save / apply...");
  const triggerBadge = activeSv ? (activeModified ? "edited" : "active") : "";

  const actionItems = [
    {
      value: "__quick_save__",
      label: "+ Save current view...",
      sublabel: "Save view and filters inline",
      tooltip: "Quick-save current view and sidebar filters inline",
      keepOpen: true,
      onSelect: (evCx) => {
        const suggested = suggestSavedViewName(view);
        view.sidebarQuickSaveOpen = true;
        view.sidebarQuickSaveName = suggested;
        if (view.sidebarQuickSaveInput) {
          view.sidebarQuickSaveInput.set_value(suggested);
          view.sidebarQuickSaveInput.focus?.();
        }
        evCx?.notify?.();
      },
    },
  ];
  if (activeSv) {
    actionItems.push({
      value: "__update_active__",
      label: `Update "${activeSv.name}"`,
      sublabel: "Overwrite active view with current filters",
      tooltip: `Overwrite saved view "${activeSv.name}" with current filters`,
      onSelect: (evCx) => saveQuickSavedView(activeSv.name, view, evCx),
    });
  }
  if (hasActiveFilters || activeSv) {
    actionItems.push({
      value: "__reset_filters__",
      label: "Reset filters",
      sublabel: "Clear status, scope, project, machine, and search",
      tooltip: "Reset all sidebar filters and clear active saved view",
      onSelect: (evCx) => clearSidebarFilters(view, evCx),
    });
  }
  actionItems.push({
    value: "__manage__",
    label: "Manage views...",
    sublabel: "Edit slots #1-#3 or delete saved views",
    tooltip: "Open Saved Views manager dialog",
    onSelect: () =>
      openOverlay({
        mod: "team",
        kind: "dialog",
        width: 560,
        height: 480,
        props: { role: "overlay", overlayKind: "saved-views" },
      }),
  });

  const sections = [];
  if (savedViews.length > 0) {
    sections.push({
      heading: "SAVED VIEWS",
      items: savedViews.map((sv, idx) => {
        const isCurrent = Boolean(activeSv && activeSv.id === sv.id);
        return {
          value: sv.id,
          label: idx < 3 ? `#${idx + 1} ${sv.name}` : sv.name,
          sublabel: formatSavedViewSummary(sv),
          badge: isCurrent ? (activeModified ? "edited" : "active") : "",
          active: isCurrent && !activeModified,
          tooltip: `Apply saved view "${sv.name}"`,
          onSelect: (evCx) => applySavedView(sv, view, evCx),
        };
      }),
    });
  }
  sections.push({ heading: "ACTIONS", items: actionItems });

  return renderDropdown(t, {
    id: "team-saved-views-dropdown",
    open: Boolean(view.sidebarSavedViewsMenuOpen),
    onOpenChange: (next, evCx) => {
      view.sidebarSavedViewsMenuOpen = Boolean(next);
      if (!next) view.sidebarQuickSaveOpen = false;
      evCx.notify();
    },
    triggerPrefix: "Views:",
    triggerLabel,
    triggerBadge,
    triggerWidth: "full",
    compact: true,
    width: 244,
    tooltip: "Apply, quick-save, or reset a view + filter preset",
    searchState: view.sidebarSavedViewsSearch,
    sections,
    footerEl: renderSavedViewsQuickSaveFooter(view, t),
  });
}

export function renderSidebarFilters(view, t, {
  statusFilter = SENTINELS.FILTER_ALL,
  statusCounts = null,
  scopeFilter = SENTINELS.FILTER_ALL,
  hasActiveFilters = false,
  machineOptions,
  machineFilter,
  connectedMachines,
  projects,
  effectiveProject,
}) {
  const machineEl = renderMachineFilter(view, t, { machineOptions, machineFilter, connectedMachines });
  const showProject = projects.length > 1 || effectiveProject !== SENTINELS.FILTER_ALL;

  return v_flex()
    .id("team-sidebar-filters")
    .flex_none()
    .px(8)
    .pb(5)
    .gap(4)
    .border_b(1)
    .border_color(t.border)
    .child(renderAgentSearchBox(view, t))
    .child(renderStatusFilterPills(t, statusFilter, statusCounts))
    .child(renderScopeFilterPills(t, scopeFilter))
    .when(Boolean(machineEl), (el) => el.child(machineEl))
    .when(showProject, (el) =>
      el.child(
        renderProjectDropdown(t, {
          id: "team-project-dropdown",
          open: Boolean(view.sidebarProjectMenuOpen),
          selectedProject: effectiveProject,
          projects,
          triggerWidth: "full",
          width: 220,
          tooltip: "Filter sidebar agents by project",
          searchState: view.sidebarProjectSearch,
          onOpenChange: (next, evCx) => {
            view.sidebarProjectMenuOpen = Boolean(next);
            evCx.notify();
          },
          onSelect: (proj) => setShared(SHARED_KEYS.PROJECT, proj),
        }),
      ),
    )
    .child(renderSavedViewsDropdown(view, t, { hasActiveFilters }));
}
