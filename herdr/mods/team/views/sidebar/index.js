// Left sidebar shell assembling navigation, filters, and the agent tree list.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import {
  agents,
  spaces,
  terminals,
  focused,
  machines,
  shared,
  setShared,
  setAgentOrder,
  setBadge,
  notify,
  openOverlay,
  playSound,
  settings,
  checking,
  window,
} from "herdr";
import { SHARED_KEYS, SENTINELS } from "../../constants.js";
import { btn, pill } from "../ui.js";
import {
  buildTargetFromCard,
  getCollapsedLeadsSet,
  getSelectedAgentsSet,
  isCardSelected,
  clearSelectedAgents,
  clearSidebarFilters,
  consumePendingSidebarFilters,
  normalizeStatus,
  isShepherdTerminal,
  findShepherdTerminal,
  resolveFocusedContext,
  isAttentionFirstEnabled,
  sortAgentCards,
  buildAgentTree,
  collectOrphanedLeadCards,
  collectChildrenByLeadAddr,
  collectMachines,
  isMachineOffline,
  truncateText,
  getEscalationConfig,
  isGloballySnoozed,
  isWithinQuietHours,
  runSidebarEscalations,
} from "../helpers.js";
import { resolveFleetIndexes } from "../helpers/fleet_indexes.js";
import {
  DEFAULT_SIDEBAR_LIMIT,
  renderCollapseTeamsButton,
  renderSidebarHeader,
  renderSidebarOfflineBanner,
  renderSidebarNav,
  renderSidebarActions,
  renderSidebarPager,
} from "./nav.js";
import { renderSidebarFilters } from "./filters.js";
import {
  cardMatchesSidebarFilters,
  computeSidebarStatusCounts,
  hasActiveSidebarFilters,
  normalizeSidebarScopeFilter,
  normalizeSidebarStatusFilter,
  projectFilteredTree,
} from "./filter_helpers.js";
import { renderAgentCard } from "./agent_card.js";
import {
  getCollapsedSpacesSet,
  groupSidebarRowsBySpace,
  isGroupBySpaceEnabled,
  renderSortSpacesButton,
  renderSpaceGroupHeader,
} from "./space_groups.js";

export { DEFAULT_SIDEBAR_LIMIT };

export { projectFilteredTree };

function resolveAttentionTargetName(m, state) {
  const slug = String(m?.to_agent || "").trim();
  if (slug) {
    const prof = (state?.agentProfiles || []).find((p) => p?.slug === slug);
    return prof?.display_name || slug;
  }
  return String(m?.to_addr || "").trim();
}

export function buildAttentionNotification(item, state) {
  if (!item || !item.notifiable) return null;
  const action = { name: "team.inbox" };
  if (item.kind === "question") {
    const q = item.question || {};
    return {
      title: q.agent ? `New question from ${q.agent}` : "New question",
      body: truncateText(q.question || q.id || "Operator answer needed", 120),
      level: "warning",
      action,
    };
  }
  if (item.kind === "webhook") {
    const ev = item.event || {};
    const name = ev.webhook_name || ev.webhook_slug || "Webhook";
    return {
      title: `Held webhook: ${name}`,
      body: truncateText(ev.rendered_prompt || ev.event_type || ev.payload_preview || ev.id || "Approval required", 120),
      level: "warning",
      action,
    };
  }
  if (item.kind === "failed_message") {
    const m = item.message || {};
    const toLabel = resolveAttentionTargetName(m, state);
    const err = String(m.last_error || "").trim();
    const errLabel = (
      err === "target terminal exited" ||
      err === "undeliverable: recipient exited" ||
      /\b(?:not_found|not found|no terminal|exited|finished)\b/i.test(err)
    )
      ? "undeliverable: recipient exited"
      : (err || m.body || m.id || "Message delivery failed");
    return {
      title: toLabel ? `Failed delivery to ${toLabel}` : "Failed delivery",
      body: truncateText(errLabel, 120),
      level: "error",
      action,
    };
  }
  if (item.kind === "launch_failure") {
    const f = item.launchFailure || {};
    const targetLabel = [f.agent, f.team].filter(Boolean).join(" / ") || f.terminal || "Agent";
    const lastLine = Array.isArray(f.lastLines) && f.lastLines.length > 0
      ? f.lastLines[f.lastLines.length - 1]
      : (f.summary || "Launch failed");
    return {
      title: `Launch failed: ${targetLabel}`,
      body: truncateText(lastLine, 120),
      level: "error",
      action,
    };
  }
  if (item.kind === "stalled_run") {
    const r = item.run || {};
    const titlePrefix = r.status === "launch_stalled" ? "Worker launch stalled" : "Worker crashed";
    return {
      title: r.agent ? `${titlePrefix}: ${r.agent}` : titlePrefix,
      body: truncateText(
        [r.bead_id || "", item.bead?.title || "", r.status || ""].filter(Boolean).join(" - "),
        120,
      ),
      level: "error",
      action,
    };
  }
  if (item.kind === "needs_you_bead" && item.isFailed) {
    const b = item.bead || {};
    return {
      title: `Task failed: ${b.id || item.beadId}`,
      body: truncateText(b.title || b.id || "Task marked failed", 120),
      level: "error",
      action,
    };
  }
  return null;
}

export function syncSidebarAttention(view, state, attentionItems, cx = null, opts = {}) {
  if (checking() || !view || view.role !== "sidebar") return;
  const items = Array.isArray(attentionItems) ? attentionItems : [];
  const nextBadge = items.length > 0 ? String(items.length) : null;
  if (view.lastBadgeText !== nextBadge) {
    view.lastBadgeText = nextBadge;
    setBadge(nextBadge);
  }
  if (!state?.hasSynced) return;

  const notifiable = items.filter((it) => it && it.notifiable);
  const currentKeys = new Set(notifiable.map((it) => it.key));
  if (!(view.seenAttentionKeys instanceof Set)) {
    view.seenAttentionKeys = currentKeys;
    return;
  }

  runSidebarEscalations(view, state, items, cx, opts);

  const newItems = notifiable.filter((it) => !view.seenAttentionKeys.has(it.key));
  view.seenAttentionKeys = currentKeys;
  if (newItems.length === 0) return;

  const escCfg = getEscalationConfig();
  const globallySnoozed = isGloballySnoozed();
  const inQuietHours = escCfg.enabled && isWithinQuietHours(escCfg.quietHours);
  if (globallySnoozed || inQuietHours) {
    return;
  }

  const maxIndividual = newItems.length > 3 ? 2 : newItems.length;
  for (let i = 0; i < maxIndividual; i += 1) {
    const payload = buildAttentionNotification(newItems[i], state);
    if (payload) notify(payload);
  }
  if (newItems.length > 3) {
    const extra = newItems.length - 2;
    notify({
      title: `${extra} more attention items`,
      body: "Open Inbox to review all pending items.",
      level: "warning",
      action: { name: "team.inbox" },
    });
  }
  if (settings()?.sounds?.enabled !== false) {
    playSound("blocked");
  }
}

function renderSelectedAgentsChips(view, t, selectedCards) {
  return [
    div()
      .id("team-agents-selected-count")
      .px(5)
      .py(1)
      .rounded(4)
      .bg(t.accent + "22")
      .text_size(10)
      .font_semibold()
      .text_color(t.accent)
      .child(`${selectedCards.length} selected`),
    div()
      .id("team-agents-selected-steer")
      .px(5)
      .py(1)
      .rounded(4)
      .bg(t.accent)
      .text_size(10)
      .font_semibold()
      .text_color(t.solid_foreground)
      .cursor_pointer()
      .hover((s) => s.opacity(0.9))
      .tooltip("Open Batch Steer dialog to send or queue a message via team send")
      .on_click(() => {
        const targets = selectedCards.map(buildTargetFromCard).filter(Boolean);
        if (targets.length === 0) return;
        openOverlay({
          mod: "team",
          kind: "dialog",
          width: 620,
          height: 580,
          props: { role: "overlay", overlayKind: "batch-steer", targets },
        });
      })
      .child("Steer..."),
    div()
      .id("team-agents-selected-clear")
      .px(5)
      .py(1)
      .rounded(4)
      .bg(t.raised)
      .border_1()
      .border_color(t.border)
      .text_size(10)
      .text_color(t.muted)
      .cursor_pointer()
      .hover((s) => s.bg(t.hover).text_color(t.foreground))
      .tooltip("Clear selected agent cards (Esc)")
      .on_click((_e, evCx) => {
        clearSelectedAgents();
        if (view) view.agentSelectionAnchor = "";
        evCx.notify();
      })
      .child("Clear"),
  ];
}

function renderAgentsSectionHeader(view, t, {
  selectedCards,
  countLabel,
  hasActiveFilters,
  attentionFirst,
  groupBySpace,
  collapsibleLeadAddrs = [],
  allTeamsCollapsed = false,
}) {
  return h_flex()
    .id("team-agents-section-header")
    .flex_none()
    .px(12)
    .pt(6)
    .pb(3)
    .gap(5)
    .items_center()
    .child(div().text_size(10.5).font_semibold().text_color(t.dim).child("AGENTS"))
    .child(
      h_flex()
        .gap(5)
        .items_center()
        .when(selectedCards.length > 0, (el) => el.children(renderSelectedAgentsChips(view, t, selectedCards)))
        .child(div().text_size(10.5).text_color(t.dim).child(countLabel)),
    )
    .when(hasActiveFilters, (el) =>
      el.child(
        div()
          .id("team-filters-clear")
          .px(5)
          .py(1)
          .flex_none()
          .rounded(4)
          .bg(t.raised)
          .border_1()
          .border_color(t.border)
          .text_size(9.5)
          .font_medium()
          .text_color(t.accent)
          .cursor_pointer()
          .hover((s) => s.bg(t.hover).border_color(t.accent))
          .tooltip("Reset all active sidebar filters and search")
          .on_click((_e, evCx) => clearSidebarFilters(view, evCx))
          .child("Clear filters"),
      ),
    )
    .child(div().flex_1())
    .child(
      pill(
        t,
        "team-group-by-space-toggle",
        "By space",
        groupBySpace,
        (_e, evCx) => {
          setShared(SHARED_KEYS.SIDEBAR_GROUP_BY_SPACE, !groupBySpace);
          if (evCx && typeof evCx.notify === "function") evCx.notify();
        },
        {
          px: 6,
          py: 2,
          textSize: 10,
          rounded: 4,
          tooltip: groupBySpace
            ? "Grouped by Herdr Space; click to show flat team list"
            : "Group agent and team cards by Herdr Space",
        },
      ),
    )
    .child(
      pill(
        t,
        "team-sort-attention-toggle",
        "Attention first",
        attentionFirst,
        (_e, evCx) => {
          setShared(SHARED_KEYS.ATTENTION_FIRST, !attentionFirst);
          if (evCx && typeof evCx.notify === "function") evCx.notify();
        },
        {
          px: 6,
          py: 2,
          textSize: 10,
          rounded: 4,
          tooltip: attentionFirst
            ? "Sorting by urgency and activity; click to restore Herdr native layout order"
            : "Sorting by Herdr native layout order; click to sort Needs you and Working agents first",
        },
      ),
    )
    .when(groupBySpace, (el) => el.child(renderSortSpacesButton(t)))
    .when(collapsibleLeadAddrs.length > 0, (el) =>
      el.child(renderCollapseTeamsButton(t, collapsibleLeadAddrs, allTeamsCollapsed)),
    );
}

function renderSidebarAgentList(view, t, state, {
  visibleRows,
  sortedCards,
  hasActiveFilters,
  collapsedLeads,
  childrenByLeadAddr,
  filteredKidsByLeadAddr,
  selectedAgents,
  selectedCards,
  visibleCards,
  handoffIndex,
  handoffNowMs,
  groupBySpace,
  spaceGroups,
  collapsedSpaces,
  multiMachine,
}) {
  const cardCtx = {
    collapsedLeads,
    childrenByLeadAddr,
    filteredKidsByLeadAddr,
    selectedAgents,
    selectedCards,
    visibleCards,
    view,
    state,
    handoffIndex,
    handoffNowMs,
  };
  const currentLimit = Math.max(DEFAULT_SIDEBAR_LIMIT, Number(view?.sidebarLimit) || DEFAULT_SIDEBAR_LIMIT);
  const listChildren = [];
  let totalCardRows = 0;
  let renderedCardRows = 0;
  if (groupBySpace && Array.isArray(spaceGroups) && spaceGroups.length > 0) {
    for (const group of spaceGroups) {
      const isCollapsed = collapsedSpaces instanceof Set && collapsedSpaces.has(group.key);
      if (isCollapsed) {
        listChildren.push(renderSpaceGroupHeader(t, group, { collapsed: true, multiMachine }));
        continue;
      }
      const groupLen = group.rows.length;
      totalCardRows += groupLen;
      if (renderedCardRows >= currentLimit && !group.hasFocused) continue;
      listChildren.push(renderSpaceGroupHeader(t, group, { collapsed: false, multiMachine }));
      for (const row of group.rows) {
        if (renderedCardRows < currentLimit || row.card?.focused) {
          listChildren.push(renderAgentCard(t, row, cardCtx));
          renderedCardRows += 1;
        }
      }
    }
  } else {
    totalCardRows = visibleRows.length;
    for (let i = 0; i < visibleRows.length; i += 1) {
      const row = visibleRows[i];
      if (renderedCardRows < currentLimit || row.card?.focused) {
        listChildren.push(renderAgentCard(t, row, cardCtx));
        renderedCardRows += 1;
      }
    }
  }
  const hiddenCardRows = Math.max(0, totalCardRows - renderedCardRows);
  if (hiddenCardRows > 0 || (totalCardRows > DEFAULT_SIDEBAR_LIMIT && currentLimit > DEFAULT_SIDEBAR_LIMIT)) {
    listChildren.push(renderSidebarPager(view, t, renderedCardRows, totalCardRows, hiddenCardRows, currentLimit));
  }

  return v_flex()
    .id("team-agent-list")
    .flex_1()
    .min_h(0)
    .px(8)
    .pb(8)
    .gap(3)
    .overflow_y_scrollbar()
    .when(visibleRows.length === 0, (el) =>
      el.child(
        sortedCards.length === 0
          ? div()
              .id("team-agent-list-empty")
              .px(8)
              .py(12)
              .text_size(11.5)
              .text_color(t.dim)
              .child("No live agents detected yet. Click + Add agent or Load team to spawn a worker.")
          : v_flex()
              .id("team-agent-list-empty")
              .px(8)
              .py(12)
              .gap(8)
              .items_start()
              .child(
                div()
                  .text_size(11.5)
                  .text_color(t.dim)
                  .child("No agents match the current filter."),
              )
              .when(hasActiveFilters, (inner) =>
                inner.child(
                  btn(t, "team-filters-empty-clear", "Clear filters", {
                    px: 8,
                    py: 3,
                    textSize: 10.5,
                    tooltip: "Clear all active sidebar filters and show every live agent",
                    onClick: (_e, evCx) => clearSidebarFilters(view, evCx),
                  }),
                ),
              ),
      ),
    )
    .children(listChildren);
}

function resolveSidebarSpaceGrouping(visibleRows, machineOptions, { attentionFirst, t, spacesList = null }) {
  const groupBySpace = isGroupBySpaceEnabled();
  if (!groupBySpace) {
    return {
      groupBySpace: false,
      collapsedSpaces: new Set(),
      spaceGroups: [],
      multiMachine: false,
      orderedVisibleRows: visibleRows,
    };
  }
  const collapsedSpaces = getCollapsedSpacesSet();
  const effSpaces = Array.isArray(spacesList) ? spacesList : ((typeof spaces === "function" ? spaces() : []) || []);
  const spaceGroups = groupSidebarRowsBySpace(visibleRows, effSpaces, { attentionFirst, t });
  const distinctMachines = new Set(machineOptions || []);
  for (const g of spaceGroups) {
    if (g.machine) distinctMachines.add(g.machine);
  }
  const multiMachine = distinctMachines.size > 1;
  const orderedVisibleRows = spaceGroups.flatMap((g) => (collapsedSpaces.has(g.key) ? [] : g.rows));
  return { groupBySpace, collapsedSpaces, spaceGroups, multiMachine, orderedVisibleRows };
}

function resolveSidebarSpawnStatus(state, machineFilter, connectedMachines) {
  const isDegraded = !state.hubOnline || !state.bdOnline;
  const selectedSidebarMachine = machineFilter !== SENTINELS.FILTER_ALL ? machineFilter : "";
  const sidebarMachineOffline = selectedSidebarMachine ? isMachineOffline(selectedSidebarMachine, connectedMachines) : false;
  const canSpawnFromSidebar = state.hubOnline && !sidebarMachineOffline;
  const spawnDisabledReason = !state.hubOnline
    ? (state.offlineReason || "team-hub is offline")
    : (sidebarMachineOffline ? `Machine ${selectedSidebarMachine} is offline` : "");
  return { isDegraded, canSpawnFromSidebar, spawnDisabledReason };
}

function resolveShepherdDotColor(t, shepherdTerm, liveAgents) {
  if (!shepherdTerm) return t.dim;
  const shepherdAgent = (liveAgents || []).find((a) => a?.address === shepherdTerm.address) || null;
  const osc = normalizeStatus(shepherdAgent?.status) || normalizeStatus(shepherdTerm.status) || "idle";
  if (osc === "working") return t.working;
  if (osc === "blocked" || osc === "error") return t.blocked;
  return t.done || t.ansi2 || t.accent;
}

function prepareSidebarModel(view, cx, t, state) {
  const activeView = shared(SHARED_KEYS.VIEW) || "room";
  const machineFilter = shared(SHARED_KEYS.MACHINE_FILTER) || SENTINELS.FILTER_ALL;
  const selectedProject = shared(SHARED_KEYS.PROJECT) || SENTINELS.FILTER_ALL;
  const statusFilter = normalizeSidebarStatusFilter(shared(SHARED_KEYS.SIDEBAR_STATUS_FILTER));
  const scopeFilter = normalizeSidebarScopeFilter(shared(SHARED_KEYS.SIDEBAR_SCOPE_FILTER));
  const query = (view.agentSearchText || "").trim().toLowerCase();

  const liveAgents = agents();
  const allTerminals = terminals();
  const focusedInfo = focused();
  const connectedMachines = machines();

  const attentionFirst = isAttentionFirstEnabled();
  const fleetIndexes = resolveFleetIndexes(view, state, liveAgents, allTerminals, focusedInfo);
  const allCards = fleetIndexes.cards;
  const sortedCards = sortAgentCards(t, allCards, { attentionFirst });

  const shepherdTerm = findShepherdTerminal(allTerminals);
  const shepherdDotColor = resolveShepherdDotColor(t, shepherdTerm, liveAgents);
  const focusedCtx = resolveFocusedContext(
    state,
    liveAgents,
    allTerminals,
    focusedInfo,
    shared(SHARED_KEYS.SELECTED_TERMINAL),
    { cards: allCards, fleetIndexes },
  );
  const isShepherdActive = activeView === "room" && isShepherdTerminal(focusedCtx);

  const machineOptions = collectMachines(connectedMachines, sortedCards);
  const projects = fleetIndexes.projects;
  const effectiveProject = selectedProject !== SENTINELS.FILTER_ALL && projects.includes(selectedProject)
    ? selectedProject
    : SENTINELS.FILTER_ALL;

  const collapsedLeads = getCollapsedLeadsSet();
  const orphanedLeads = collectOrphanedLeadCards(allCards, state, allTerminals, { idCtx: fleetIndexes.idCtx, termsByCanonical: fleetIndexes.termsByCanonical, t });
  const statusCounts = computeSidebarStatusCounts(sortedCards, orphanedLeads, { scopeFilter, machineFilter, effectiveProject, query });
  const filteredCards = sortedCards.filter((card) =>
    cardMatchesSidebarFilters(card, { statusFilter, scopeFilter, machineFilter, effectiveProject, query }),
  );
  const hasActiveFilters = hasActiveSidebarFilters(view, { statusFilter, scopeFilter, machineFilter, effectiveProject });

  const allTreeRows = buildAgentTree(sortedCards, { skipRollup: true });
  const { treeRows, filteredKidsByLeadAddr, orphanChildrenByAddr } = projectFilteredTree(
    allTreeRows,
    filteredCards,
    {
      orphanedLeads,
      statusFilter,
      scopeFilter,
      machineFilter,
      effectiveProject,
      query,
      attentionFirst,
      t,
    },
  );
  const childrenByLeadAddr = {
    ...collectChildrenByLeadAddr(allTreeRows),
    ...orphanChildrenByAddr,
  };
  const collapsibleLeadAddrs = treeRows
    .filter((row) => row.depth === 0 && row.childCount > 0 && row.card?.address)
    .map((row) => row.card.address);
  const allTeamsCollapsed = collapsibleLeadAddrs.length > 0 &&
    collapsibleLeadAddrs.every((addr) => collapsedLeads.has(addr));
  const visibleRows = treeRows.filter(
    (row) => !(row.depth === 1 && row.parentAddress && collapsedLeads.has(row.parentAddress)),
  );
  const spaceGrouping = resolveSidebarSpaceGrouping(visibleRows, machineOptions, {
    attentionFirst,
    t,
    spacesList: fleetIndexes.spacesList,
  });
  const visibleCards = spaceGrouping.orderedVisibleRows.map((r) => r.card);
  const orphanOnlyRows = treeRows.filter((r) => r.card?.isOrphanedLead && r.childCount === 0).length;
  const matchedCount = filteredCards.length + orphanOnlyRows;
  const countLabel = hasActiveFilters ? `${matchedCount}/${allCards.length}` : String(allCards.length);

  const selectedAgents = getSelectedAgentsSet();
  const selectedCards = sortedCards.filter((c) => isCardSelected(selectedAgents, c));
  const handoffNowMs = Date.now();
  const handoffIndex = spaceGrouping.orderedVisibleRows.length > 0 ? fleetIndexes.getHandoffInFlightIndex() : null;
  setAgentOrder(visibleCards.filter((c) => !c.isOrphanedLead).map((c) => c.address));

  const attentionItems = fleetIndexes.getAttentionItems(SENTINELS.FILTER_ALL);
  syncSidebarAttention(view, state, attentionItems, cx, {
    getDepCounts: () => fleetIndexes.getDepCounts(),
  });

  const counts = {
    ...fleetIndexes.getCounts(SENTINELS.FILTER_ALL),
    liveAgentCount: allCards.length,
  };
  const spawnStatus = resolveSidebarSpawnStatus(state, machineFilter, connectedMachines);

  return {
    activeView,
    machineFilter,
    statusFilter,
    scopeFilter,
    attentionFirst,
    ...spaceGrouping,
    sortedCards,
    shepherdTerm,
    shepherdDotColor,
    isShepherdActive,
    machineOptions,
    projects,
    effectiveProject,
    connectedMachines,
    collapsedLeads,
    collapsibleLeadAddrs,
    allTeamsCollapsed,
    statusCounts,
    hasActiveFilters,
    filteredKidsByLeadAddr,
    childrenByLeadAddr,
    visibleRows,
    visibleCards,
    countLabel,
    selectedAgents,
    selectedCards,
    handoffNowMs,
    handoffIndex,
    counts,
    ...spawnStatus,
  };
}

export function renderSidebar(view, cx, t, state) {
  consumePendingSidebarFilters(view, cx);
  const win = window();
  const topPad = win?.platform === "macos" && !win?.fullscreen ? 34 : 10;
  const m = prepareSidebarModel(view, cx, t, state);

  return v_flex()
    .id("team-sidebar-root")
    .size_full()
    .min_h(0)
    .bg(t.chrome)
    .text_color(t.foreground)
    .text_size(12.5)
    .on_key_down((e, evCx) => {
      if (e?.key === "escape" && getSelectedAgentsSet().size > 0) {
        clearSelectedAgents();
        if (view) view.agentSelectionAnchor = "";
        evCx.stop_propagation();
        evCx.notify();
      }
    })
    .when(!view?.noHeader, (el) =>
      el.child(renderSidebarHeader(view, t, state, { topPad, isDegraded: m.isDegraded })),
    )
    .when(m.isDegraded, (el) => el.child(renderSidebarOfflineBanner(view, t, state)))
    .when(state.identityStatus === "unavailable" && Boolean(state.identityError), (el) =>
      el.child(
        div()
          .id("sidebar-identity-error-banner")
          .flex_none()
          .mx(8)
          .mt(4)
          .px(8)
          .py(5)
          .rounded(6)
          .bg(t.blocked + "1A")
          .border_1()
          .border_color(t.blocked + "55")
          .text_size(10.5)
          .text_color(t.blocked)
          .child(`Identity unavailable: ${state.identityError}`),
      ),
    )
    .child(
      renderSidebarNav(view, t, state, {
        activeView: m.activeView,
        counts: m.counts,
        shepherdTerm: m.shepherdTerm,
        shepherdDotColor: m.shepherdDotColor,
        isShepherdActive: m.isShepherdActive,
      }),
    )
    .child(
      renderSidebarActions(t, {
        machineFilter: m.machineFilter,
        canSpawnFromSidebar: m.canSpawnFromSidebar,
        spawnDisabledReason: m.spawnDisabledReason,
      }),
    )
    .child(
      renderSidebarFilters(view, t, {
        statusFilter: m.statusFilter,
        statusCounts: m.statusCounts,
        scopeFilter: m.scopeFilter,
        hasActiveFilters: m.hasActiveFilters,
        machineOptions: m.machineOptions,
        machineFilter: m.machineFilter,
        connectedMachines: m.connectedMachines,
        projects: m.projects,
        effectiveProject: m.effectiveProject,
      }),
    )
    .child(
      renderAgentsSectionHeader(view, t, {
        selectedCards: m.selectedCards,
        countLabel: m.countLabel,
        hasActiveFilters: m.hasActiveFilters,
        attentionFirst: m.attentionFirst,
        groupBySpace: m.groupBySpace,
        collapsibleLeadAddrs: m.collapsibleLeadAddrs,
        allTeamsCollapsed: m.allTeamsCollapsed,
      }),
    )
    .child(
      renderSidebarAgentList(view, t, state, {
        visibleRows: m.visibleRows,
        sortedCards: m.sortedCards,
        hasActiveFilters: m.hasActiveFilters,
        collapsedLeads: m.collapsedLeads,
        childrenByLeadAddr: m.childrenByLeadAddr,
        filteredKidsByLeadAddr: m.filteredKidsByLeadAddr,
        selectedAgents: m.selectedAgents,
        selectedCards: m.selectedCards,
        visibleCards: m.visibleCards,
        handoffIndex: m.handoffIndex,
        handoffNowMs: m.handoffNowMs,
        groupBySpace: m.groupBySpace,
        spaceGroups: m.spaceGroups,
        collapsedSpaces: m.collapsedSpaces,
        multiMachine: m.multiMachine,
      }),
    );
}
