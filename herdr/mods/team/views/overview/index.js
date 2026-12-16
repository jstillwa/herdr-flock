// Fleet Overview panel shell: header, banners, filter toolbar, and summary card list.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex, Input } from "gpui-base";
import { agents, terminals, focused, machines, checking, shared, setShared, run, openOverlay } from "herdr";
import { SHARED_KEYS, SENTINELS } from "../../constants.js";
import { btn, pill, statusFeedbackBanner, panelHeader } from "../ui.js";
import { SEARCH_MIN_ITEMS, renderDropdown, renderProjectDropdown } from "../dropdown.js";
import {
  buildTargetFromCard,
  clearSelectedAgents,
  getSelectedAgentsSet,
  iconPath,
  cardMatchesProject,
  isAttentionFirstEnabled,
  isCardSelected,
} from "../helpers.js";
import { resolveFleetIndexes } from "../helpers/fleet_indexes.js";
import {
  DEFAULT_OVERVIEW_LIMIT,
  initOverviewState,
  refreshOverviewSummaries,
  maybeAutoRefreshOverview,
  mergeOverviewItems,
  matchesStatusFilter,
  matchesSearch,
} from "./state.js";
import { renderOverviewCard, renderOverviewRow } from "./card.js";

export { DEFAULT_OVERVIEW_LIMIT, initOverviewState, refreshOverviewSummaries, maybeAutoRefreshOverview };

const STATUS_FILTERS = [
  { id: SENTINELS.FILTER_ALL, label: "All", tip: "Show all live agent sessions regardless of activity" },
  { id: "needs_you", label: "Needs you", tip: "Show agents blocked on input, errors, or stalled launches" },
  { id: "working", label: "Working", tip: "Show agents actively running commands or subagents" },
  { id: "done", label: "Done", tip: "Show agents that finished their last turn with unread output" },
  { id: "idle", label: "Idle", tip: "Show agents waiting at a prompt or paused with an open bead" },
];

function renderOverviewHeader(view, t, ov, totalCount, counts) {
  const subtitle = `${totalCount} agent${totalCount === 1 ? "" : "s"} \u00b7 ${counts.needsYou} needs you \u00b7 ${counts.working} working \u00b7 ${counts.done} done \u00b7 ${counts.idle} idle`;
  const modePillLabel = ov.meta.llm_configured
    ? (ov.meta.llm_model || "LLM")
    : "Heuristic mode";
  const viewMode = ov.viewMode === "rows" ? "rows" : "cards";

  const viewBtn = (id, mode, label) => {
    const active = viewMode === mode;
    return div()
      .id(id)
      .px(8)
      .py(3)
      .rounded(5)
      .text_size(10.5)
      .font_medium()
      .tooltip(mode === "cards" ? "Switch to 2-column summary card grid" : "Switch to compact single-row list view")
      .cursor_pointer()
      .when(active, (el) => el.bg(t.selected).text_color(t.foreground))
      .when(!active, (el) => el.text_color(t.muted).hover((s) => s.text_color(t.foreground)))
      .on_click((_e, evCx) => {
        ov.viewMode = mode;
        ov.confirmStopAddr = "";
        evCx.notify();
      })
      .child(label);
  };

  return panelHeader(
    t,
    "overview",
    "Fleet Overview",
    subtitle,
    [
      h_flex()
        .id("ov-view-toggle")
        .p(2)
        .gap(2)
        .flex_none()
        .rounded(6)
        .bg(t.background)
        .border_1()
        .border_color(t.border)
        .child(viewBtn("ov-view-cards", "cards", "Cards"))
        .child(viewBtn("ov-view-rows", "rows", "Rows")),
      div()
        .id("ov-summary-mode-pill")
        .px(8).py(3).flex_none().rounded(5)
        .bg(ov.meta.llm_configured ? `${t.accent}22` : t.raised)
        .border_1().border_color(ov.meta.llm_configured ? `${t.accent}55` : t.border)
        .text_size(10.5).font_medium()
        .text_color(ov.meta.llm_configured ? t.accent : t.muted)
        .child(modePillLabel),
      btn(t, "ov-summary-force", ov.loading && ov.loadingStage === "force" ? "Forcing..." : "Force", {
        disabled: ov.loading && ov.loadingStage === "force",
        icon: ov.loading && ov.loadingStage === "force" ? "spinner" : null,
        px: 9, py: 4, textSize: 11,
        tooltip: "Force re-summarize all live agents",
        onClick: (_e, evCx) => refreshOverviewSummaries(view, evCx, { force: true, agentCount: totalCount }),
      }),
      div()
        .id("ov-summary-refresh")
        .size(28).flex_none().flex().items_center().justify_center()
        .rounded(7).border_1().border_color(t.border).bg(t.raised).text_color(t.muted)
        .cursor_pointer().hover((s) => s.bg(t.hover).text_color(t.foreground))
        .tooltip("Refresh agent summaries (uses cache for unchanged logs)")
        .on_click((_e, evCx) => refreshOverviewSummaries(view, evCx, { force: false, agentCount: totalCount }))
        .child(
          ov.loading
            ? svg(iconPath("spinner")).size(13).text_color(t.working).spin(900)
            : svg(iconPath("refresh")).size(13),
        ),
    ],
    { id: "ov-summary-header" },
  );
}

function renderOverviewProgressBanner(t, ov, totalCount) {
  if (!ov?.loading) return null;
  const n = Math.max(Number(ov.loadingAgentCount) || 0, Number(totalCount) || 0);
  const agentStr = n > 0 ? ` ${n} agent${n === 1 ? "" : "s"}` : " agents";
  const stageText = ov.loadingStage === "cached"
    ? "Loading cached summaries..."
    : (ov.loadingStage === "force"
      ? `Force re-summarizing${agentStr}...`
      : `Summarizing${agentStr}...`);
  const elapsedSec = ov.loadingStartedAt > 0
    ? Math.max(0, Math.floor((Date.now() - ov.loadingStartedAt) / 1000))
    : 0;
  const fullLabel = elapsedSec >= 1 && ov.loadingStage !== "cached"
    ? `${stageText} (${elapsedSec}s)`
    : stageText;
  return h_flex()
    .id("ov-summary-progress-banner")
    .flex_none().mx(16).mt(8).px(10).py(6).gap(7).items_center()
    .rounded(6).border_1().border_color(`${t.working}45`).bg(`${t.working}14`)
    .child(svg(iconPath("spinner")).size(12).flex_none().text_color(t.working).spin(900))
    .child(div().text_size(11).font_medium().text_color(t.foreground).child(fullLabel));
}

function renderOverviewBanner(t, ov) {
  if (!ov.loadedOnce || ov.meta.llm_configured) return null;
  return h_flex()
    .id("ov-summary-unconfigured-banner")
    .flex_none().mx(16).mt(10).px(10).py(7).gap(8).items_center()
    .rounded(7).border_1().border_color(`${t.accent}50`).bg(`${t.accent}14`)
    .child(
      div()
        .flex_1().min_w(0).text_size(11.5).text_color(t.foreground)
        .child("Using local transcript extraction. Configure [summary] in Config for LLM summaries."),
    )
    .child(
      btn(t, "ov-summary-open-config", "Open Config", {
        px: 9, py: 3, textSize: 11,
        tooltip: "Switch to Config panel to set up LLM summary provider and model",
        onClick: (_e, evCx) => {
          if (ov.confirmStopAddr) {
            ov.confirmStopAddr = "";
            evCx?.notify?.();
          }
          setShared(SHARED_KEYS.VIEW, "config");
          run("layout.select", { stack: "team-stage", child: "panel-stage" });
        },
      }),
    );
}

function renderOverviewMachineFilter(t, ov, machineFilter, machineOptions) {
  const selectMachine = (m, evCx) => {
    ov.machineFilter = m;
    ov.displayLimit = DEFAULT_OVERVIEW_LIMIT;
    ov.confirmStopAddr = "";
    evCx.notify();
  };
  if (machineOptions.length > SEARCH_MIN_ITEMS) {
    return renderDropdown(t, {
      id: "ov-machine-dropdown",
      open: Boolean(ov.machineMenuOpen),
      onOpenChange: (next, evCx) => {
        ov.machineMenuOpen = Boolean(next);
        evCx.notify();
      },
      triggerPrefix: "Machine:",
      triggerLabel: machineFilter === SENTINELS.FILTER_ALL ? "All machines" : machineFilter,
      compact: true,
      width: 220,
      tooltip: "Filter overview cards by machine",
      searchState: ov.machineSearch,
      items: machineOptions.map((m) => ({
        value: m,
        label: m === SENTINELS.FILTER_ALL ? "All machines" : m,
        tooltip: m === SENTINELS.FILTER_ALL
          ? "Show live agents across every connected host"
          : `Filter overview cards to agents running on ${m}`,
        active: machineFilter === m,
        onSelect: (evCx) => selectMachine(m, evCx),
      })),
    });
  }
  return h_flex()
    .id("ov-summary-machine-pills")
    .gap(5)
    .items_center()
    .flex_wrap()
    .children(
      machineOptions.map((m) =>
        pill(
          t,
          `ov-mach-${m}`,
          m === SENTINELS.FILTER_ALL ? "All machines" : m,
          machineFilter === m,
          (_e, evCx) => selectMachine(m, evCx),
          {
            bgInactive: t.raised,
            rounded: 6,
            tooltip: m === SENTINELS.FILTER_ALL
              ? "Show live agents across every connected host"
              : `Filter overview cards to agents running on ${m}`,
          },
        ),
      ),
    );
}

function renderOverviewToolbar(t, ov, {
  statusFilter,
  machineFilter,
  machineOptions,
  projects,
  activeProject,
  attentionFirst,
  selectedItems = [],
}) {
  return v_flex()
    .id("ov-summary-toolbar")
    .flex_none()
    .px(16)
    .py(8)
    .gap(8)
    .bg(t.chrome)
    .border_b(1)
    .border_color(t.border)
    .child(
      h_flex()
        .gap(8)
        .items_center()
        .flex_wrap()
        .child(
          h_flex()
            .id("ov-summary-status-pills")
            .gap(5)
            .items_center()
            .flex_wrap()
            .children(
              STATUS_FILTERS.map((f) =>
                pill(t, `ov-filter-${f.id}`, f.label, statusFilter === f.id, (_e, evCx) => {
                  ov.filter = f.id;
                  ov.displayLimit = DEFAULT_OVERVIEW_LIMIT;
                  ov.confirmStopAddr = "";
                  evCx.notify();
                }, { bgInactive: t.raised, rounded: 6, tooltip: f.tip }),
              ),
            ),
        )
        .child(renderOverviewMachineFilter(t, ov, machineFilter, machineOptions))
        .when(projects.length > 0, (el) =>
          el.child(
            renderProjectDropdown(t, {
              id: "ov-summary-project-dropdown",
              open: Boolean(ov.projectMenuOpen),
              selectedProject: activeProject,
              projects,
              width: 220,
              searchState: ov.projectSearch,
              onOpenChange: (next, evCx) => {
                ov.projectMenuOpen = Boolean(next);
                evCx.notify();
              },
              onSelect: (proj, evCx) => {
                ov.displayLimit = DEFAULT_OVERVIEW_LIMIT;
                setShared(SHARED_KEYS.PROJECT, proj);
                if (evCx && typeof evCx.notify === "function") evCx.notify();
              },
            }),
          ),
        )
        .child(
          pill(
            t,
            "ov-sort-attention-toggle",
            "Attention first",
            attentionFirst,
            (_e, evCx) => {
              ov.confirmStopAddr = "";
              setShared(SHARED_KEYS.ATTENTION_FIRST, !attentionFirst);
              if (evCx && typeof evCx.notify === "function") evCx.notify();
            },
            {
              bgInactive: t.raised,
              rounded: 6,
              tooltip: attentionFirst
                ? "Sorting by urgency and activity; click to restore Herdr native layout order"
                : "Sorting by Herdr native layout order; click to sort Needs you and Working agents first",
            },
          ),
        )
        .when(selectedItems.length > 0, (el) =>
          el
            .child(
              div()
                .id("ov-selected-count")
                .px(7)
                .py(3)
                .rounded(5)
                .bg(t.accent + "22")
                .text_size(10.5)
                .font_semibold()
                .text_color(t.accent)
                .child(`${selectedItems.length} selected`),
            )
            .child(
              btn(t, "ov-selected-steer", "Batch steer...", {
                primary: true,
                px: 8,
                py: 3,
                textSize: 10.5,
                tooltip: "Send or queue a steering message to selected agents via team send",
                onClick: () => {
                  const targets = selectedItems.map(buildTargetFromCard).filter(Boolean);
                  if (targets.length === 0) return;
                  openOverlay({
                    mod: "team",
                    kind: "dialog",
                    width: 620,
                    height: 580,
                    props: { role: "overlay", overlayKind: "batch-steer", targets },
                  });
                },
              }),
            )
            .child(
              btn(t, "ov-selected-exit", "Exit...", {
                danger: true,
                px: 8,
                py: 3,
                textSize: 10.5,
                tooltip: "Confirm stopping selected agent terminals",
                onClick: () => {
                  const targets = selectedItems.map(buildTargetFromCard).filter(Boolean);
                  if (targets.length === 0) return;
                  openOverlay({
                    mod: "team",
                    kind: "dialog",
                    width: 500,
                    height: 360,
                    props: { role: "overlay", overlayKind: "confirm-bulk-exit", targets },
                  });
                },
              }),
            )
            .child(
              btn(t, "ov-selected-clear", "Clear", {
                px: 7,
                py: 3,
                textSize: 10.5,
                tooltip: "Clear selected agent cards (Esc)",
                onClick: (_e, evCx) => {
                  clearSelectedAgents();
                  ov.selectionAnchor = "";
                  evCx.notify();
                },
              }),
            ),
        )
        .child(div().flex_1())
        .child(
          h_flex()
            .id("ov-summary-search")
            .w(240).h(28).px(8).gap(6).flex_none().items_center().rounded(7)
            .border_1().border_color(ov.searchFocused ? t.accent : t.input).bg(t.background)
            .child(svg(iconPath("search")).size(12).flex_none().text_color(t.dim))
            .child(Input.new(ov.searchInput).flex_1().min_w(0).text_size(12).text_color(t.foreground)),
        ),
    );
}

function buildOverviewRows(t, filtered, opts) {
  const rows = [];
  const selSet = opts?.selectedSet || new Set();
  for (let i = 0; i < filtered.length; i += 2) {
    const rowIdx = i / 2;
    const leftItem = filtered[i];
    const rightItem = filtered[i + 1] || null;
    const left = renderOverviewCard(t, leftItem, {
      ...opts,
      isSelected: isCardSelected(selSet, leftItem),
    });
    const right = rightItem
      ? renderOverviewCard(t, rightItem, {
          ...opts,
          isSelected: isCardSelected(selSet, rightItem),
        })
      : div().flex_1().min_w(0);
    rows.push(
      h_flex()
        .id(`ov-summary-row-${rowIdx}`)
        .w_full()
        .gap(10)
        .items_stretch()
        .child(left)
        .child(right),
    );
  }
  return rows;
}

function renderOverviewPager(t, ov, shownCount, totalCount, hiddenCount, displayLimit) {
  return h_flex()
    .id("ov-summary-pager")
    .flex_none()
    .px(10)
    .py(7)
    .gap(8)
    .items_center()
    .rounded(8)
    .bg(t.surface)
    .border_1()
    .border_color(t.border)
    .child(
      div()
        .flex_1()
        .text_size(10.5)
        .text_color(t.muted)
        .child(
          hiddenCount > 0
            ? `Showing ${shownCount} of ${totalCount} agents (${hiddenCount} remaining)`
            : `Showing all ${totalCount} agents`,
        ),
    )
    .when(hiddenCount > 0, (el) =>
      el.child(
        btn(t, "ov-show-more", `Show +${DEFAULT_OVERVIEW_LIMIT} more (${hiddenCount} remaining)`, {
          px: 8,
          py: 3,
          textSize: 10.5,
          tooltip: `Load ${DEFAULT_OVERVIEW_LIMIT} more agent cards into Overview`,
          onClick: (_e, evCx) => {
            ov.displayLimit = displayLimit + DEFAULT_OVERVIEW_LIMIT;
            evCx.notify();
          },
        }),
      ),
    )
    .when(displayLimit > DEFAULT_OVERVIEW_LIMIT, (el) =>
      el.child(
        btn(t, "ov-reset-limit", `First ${DEFAULT_OVERVIEW_LIMIT}`, {
          px: 8,
          py: 3,
          textSize: 10.5,
          tooltip: `Collapse visible agents back to the first ${DEFAULT_OVERVIEW_LIMIT}`,
          onClick: (_e, evCx) => {
            ov.displayLimit = DEFAULT_OVERVIEW_LIMIT;
            evCx.notify();
          },
        }),
      ),
    );
}

export function renderOverview(view, cx, t, state) {
  const ov = view.overview;
  if (!ov) {
    return div().p(16).text_size(12).text_color(t.dim).child("Overview state not initialized.");
  }

  if (!checking() && !ov.loadedOnce && !ov.loading) {
    refreshOverviewSummaries(view, cx, { initial: true, fromRender: true });
  }

  const allTerms = terminals() || [];
  const liveAgents = agents() || [];
  const focusedInfo = focused();
  const fleetIndexes = resolveFleetIndexes(view, state, liveAgents, allTerms, focusedInfo);
  const allItems = mergeOverviewItems(
    t,
    state,
    ov,
    liveAgents,
    allTerms,
    focusedInfo,
    { fleetIndexes },
  );
  const connectedMachines = machines() || [];

  const counts = { needsYou: 0, working: 0, done: 0, idle: 0 };
  const projectSet = new Set(fleetIndexes.projects);
  const machineSet = new Set(["local"]);
  for (const m of connectedMachines) {
    if (m?.name) machineSet.add(m.name);
  }
  for (const it of allItems) {
    const k = it.status?.key || "idle";
    if (k === "blocked") counts.needsYou += 1;
    else if (k === "working" || k === "subagents") counts.working += 1;
    else if (k === "done") counts.done += 1;
    else counts.idle += 1;
    if (it.project) projectSet.add(it.project);
    if (it.machine) machineSet.add(it.machine);
  }

  const projects = Array.from(projectSet).sort((a, b) => a.localeCompare(b));
  const machineOptions = [
    SENTINELS.FILTER_ALL,
    "local",
    ...Array.from(machineSet)
      .filter((m) => m !== "local")
      .sort((a, b) => a.localeCompare(b)),
  ];
  const rawProject = shared(SHARED_KEYS.PROJECT) || SENTINELS.FILTER_ALL;
  const activeProject = rawProject !== SENTINELS.FILTER_ALL && projects.includes(rawProject)
    ? rawProject
    : SENTINELS.FILTER_ALL;
  const statusFilter = ov.filter || SENTINELS.FILTER_ALL;
  const machineFilter = ov.machineFilter || SENTINELS.FILTER_ALL;
  const query = String(ov.searchText || "").trim().toLowerCase();
  const attentionFirst = isAttentionFirstEnabled();

  const filtered = allItems.filter((it) => {
    if (!matchesStatusFilter(it, statusFilter)) return false;
    if (machineFilter !== SENTINELS.FILTER_ALL && it.machine !== machineFilter) return false;
    if (!cardMatchesProject(it, activeProject)) return false;
    return matchesSearch(it, query);
  });

  const selectedSet = getSelectedAgentsSet();
  const selectedItems = allItems.filter((it) => isCardSelected(selectedSet, it));

  const errParts = [];
  for (const msg of [ov.error, ov.meta.error, ov.meta.llm_error]) {
    const clean = String(msg || "").trim();
    if (clean && !errParts.includes(clean)) errParts.push(clean);
  }
  const errorBanner = statusFeedbackBanner(t, "ov-summary-error-banner", errParts.join(" | "), "");
  const progressBanner = renderOverviewProgressBanner(t, ov, allItems.length);
  const unconfBanner = renderOverviewBanner(t, ov);

  const viewMode = ov.viewMode === "rows" ? "rows" : "cards";
  const displayLimit = Math.max(DEFAULT_OVERVIEW_LIMIT, Number(ov.displayLimit) || DEFAULT_OVERVIEW_LIMIT);
  const visibleFiltered = filtered.length > displayLimit ? filtered.slice(0, displayLimit) : filtered;
  const hiddenCount = Math.max(0, filtered.length - visibleFiltered.length);
  const renderOpts = {
    loading: ov.loading,
    view,
    state,
    selectedSet,
    filteredItems: visibleFiltered,
    selectedItems,
  };
  const listChildren = viewMode === "rows"
    ? visibleFiltered.map((it) =>
        renderOverviewRow(t, it, {
          ...renderOpts,
          isSelected: isCardSelected(selectedSet, it),
        }),
      )
    : buildOverviewRows(t, visibleFiltered, renderOpts);

  return v_flex()
    .id("team-panel-overview")
    .size_full().min_h(0).bg(t.canvas).text_color(t.foreground)
    .on_key_down((e, evCx) => {
      if (e?.key === "escape" && getSelectedAgentsSet().size > 0) {
        clearSelectedAgents();
        ov.selectionAnchor = "";
        evCx.stop_propagation();
        evCx.notify();
      }
    })
    .child(renderOverviewHeader(view, t, ov, allItems.length, counts))
    .when(Boolean(progressBanner), (el) => el.child(progressBanner))
    .when(Boolean(unconfBanner), (el) => el.child(unconfBanner))
    .when(Boolean(errorBanner), (el) => el.child(errorBanner))
    .child(renderOverviewToolbar(t, ov, { statusFilter, machineFilter, machineOptions, projects, activeProject, attentionFirst, selectedItems }))
    .child(
      v_flex()
        .id("ov-summary-list-scroll")
        .flex_1().min_h(0).p(14).gap(viewMode === "rows" ? 4 : 10).overflow_y_scrollbar()
        .when(filtered.length === 0, (el) =>
          el.child(
            div()
              .id("ov-summary-empty")
              .p(16).rounded(8).bg(t.surface).border_1().border_color(t.border)
              .text_size(12).text_color(t.dim)
              .child(
                allItems.length === 0
                  ? (ov.loading ? "Scanning live coding agents..." : "No live coding agents detected.")
                  : "No live coding agents match the current filter.",
              ),
          ),
        )
        .children(listChildren)
        .when(filtered.length > DEFAULT_OVERVIEW_LIMIT, (el) =>
          el.child(renderOverviewPager(t, ov, visibleFiltered.length, filtered.length, hiddenCount, displayLimit)),
        ),
    );
}
