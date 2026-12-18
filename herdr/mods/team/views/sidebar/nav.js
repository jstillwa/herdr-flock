// Sidebar header, offline banner, navigation links, Shepherd status row, and launch actions.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { run, setShared, openOverlay } from "herdr";
import { SHARED_KEYS, SENTINELS } from "../../constants.js";
import { btn } from "../ui.js";
import { iconPath, summonShepherd, isShepherdBusy, openRoomView, openShellsView, setCollapsedLeads } from "../helpers.js";
import { computeUpdateBannerState, openUpgradeOverlay } from "../helpers/updates.js";

const NAV_VIEWS = [
  { id: "room", label: "Room", icon: "room", tooltip: "Room: live terminal, composer, and bead/agent drawer" },
  { id: "shells", label: "Shells", icon: "shells", tooltip: "Shells: live shell terminals and remote file links" },
  {
    id: "overview",
    label: "Overview",
    icon: "overview",
    tooltip: "Fleet Overview: live coding agent summaries",
  },
  { id: "board", label: "Board", icon: "board", tooltip: "Board: kanban and list task board" },
  { id: "inbox", label: "Inbox", icon: "inbox", tooltip: "Inbox: operator questions, prompts, and message feed" },
  { id: "automations", label: "Automations", icon: "automations", tooltip: "Automations: schedules, context rules, and webhooks" },
  { id: "memory", label: "Memory", icon: "memory", tooltip: "Memory: shared bd memory, hub notes, and agent state" },
  { id: "agents", label: "Agents", icon: "agents", tooltip: "Agents Studio: manage agent profiles and team presets" },
  { id: "temps", label: "Temps", icon: "temps", tooltip: "Temps: worker runs and worktree diffs" },
  { id: "timeline", label: "Timeline", icon: "timeline", tooltip: "Timeline: per-bead event thread" },
  { id: "config", label: "Config", icon: "config", tooltip: "Config: endpoints, defaults, and Shepherd settings" },
];

function badgeForView(id, counts, state) {
  if (id === "shells" && (counts?.liveShellCount || 0) > 0) return String(counts.liveShellCount);
  if (id === "overview" && (counts?.liveAgentCount || 0) > 0) return String(counts.liveAgentCount);
  if (id === "board" && counts.openBeads > 0) return String(counts.openBeads);
  if (id === "inbox" && counts.askMe > 0) return String(counts.askMe);
  if (id === "agents" && (state?.agentProfiles?.length || 0) > 0) return String(state.agentProfiles.length);
  if (id === "temps" && counts.activeRuns > 0) return String(counts.activeRuns);
  return "";
}

export function renderSidebarHeader(view, t, state, { topPad = 10, leftPad = 12, isDegraded = false, fillHeight = false } = {}) {
  const updateBanner = computeUpdateBannerState(state, state?.config || view?.client?.config, undefined, { includeChangelog: false });
  const base = fillHeight
    ? h_flex().id("team-sidebar-header").size_full().pl(leftPad).pr(12).bg(t.chrome).text_color(t.foreground)
    : h_flex().id("team-sidebar-header").flex_none().pt(topPad).pb(6).pl(leftPad).pr(12);
  return base
    .gap(8)
    .items_center()
    .border_b(1)
    .border_color(t.border)
    .child(
      div()
        .size(8)
        .flex_none()
        .rounded(4)
        .bg(isDegraded ? t.blocked : (t.ansi2 || t.done))
        .tooltip(isDegraded ? (state.offlineReason || "Hub or Beads offline") : "Connected to team-hub and bd serve"),
    )
    .child(div().flex_1().truncate().text_size(13.5).font_semibold().child("Herdr Team"))
    .when(updateBanner.available && !updateBanner.skipped, (el) =>
      el.child(
        h_flex()
          .id("team-sidebar-upgrade")
          .h(20)
          .px(6)
          .flex_none()
          .items_center()
          .rounded(10)
          .border_1()
          .border_color(`${t.accent}66`)
          .bg(`${t.accent}22`)
          .text_size(10)
          .font_semibold()
          .text_color(t.accent)
          .cursor_pointer()
          .hover((s) => s.bg(`${t.accent}33`))
          .tooltip(`Open Upgrade dialog and changelog (${updateBanner.label} available)`)
          .on_mouse_down("left", (_e, evCx) => evCx.stop_propagation())
          .on_click(() => openUpgradeOverlay())
          .child(updateBanner.badgeText),
      ),
    )
    .child(
      div()
        .id("team-sidebar-omnibar")
        .size(24)
        .flex_none()
        .flex()
        .items_center()
        .justify_center()
        .rounded(6)
        .text_color(t.muted)
        .cursor_pointer()
        .hover((s) => s.bg(t.hover).text_color(t.foreground))
        .tooltip("Open Team Omnibar (send, open, stop, spawn, filter, saved views)")
        .on_mouse_down("left", (_e, evCx) => evCx.stop_propagation())
        .on_click(() =>
          openOverlay({
            mod: "team",
            kind: "dialog",
            width: 640,
            height: 480,
            props: { role: "overlay", overlayKind: "omnibar" },
          }),
        )
        .child(svg(iconPath("search")).size(12).text_color(t.muted)),
    )
    .child(
      div()
        .id("team-sidebar-refresh")
        .size(24)
        .flex_none()
        .flex()
        .items_center()
        .justify_center()
        .rounded(6)
        .text_color(t.muted)
        .cursor_pointer()
        .hover((s) => s.bg(t.hover).text_color(t.foreground))
        .tooltip("Refresh beads, runs, and agents")
        .on_mouse_down("left", (_e, evCx) => evCx.stop_propagation())
        .on_click((_e, evCx) => view?.forceRefresh?.(evCx))
        .child(
          view?.refreshing
            ? svg(iconPath("spinner")).size(13).text_color(t.working).spin(900)
            : svg(iconPath("refresh")).size(13).text_color(t.muted),
        ),
    );
}

export function renderSidebarOfflineBanner(view, t, state) {
  return h_flex()
    .id("team-sidebar-offline-banner")
    .flex_none()
    .mx(8)
    .mt(8)
    .px(8)
    .py(6)
    .gap(6)
    .items_center()
    .rounded(7)
    .bg(t.blocked + "18")
    .border_1()
    .border_color(t.blocked + "55")
    .child(svg(iconPath("alert")).size(13).flex_none().text_color(t.blocked))
    .child(
      v_flex()
        .flex_1()
        .min_w(0)
        .child(div().text_size(11).font_semibold().text_color(t.blocked).child("Hub unreachable (stale snapshot)"))
        .when(Boolean(state.offlineReason), (inner) =>
          inner.child(div().text_size(10).text_color(t.muted).truncate().child(state.offlineReason)),
        ),
    )
    .child(
      div()
        .id("team-sidebar-retry")
        .px(6)
        .py(3)
        .flex_none()
        .rounded(5)
        .bg(t.raised)
        .text_size(10.5)
        .text_color(t.foreground)
        .tooltip("Retry connection")
        .cursor_pointer()
        .hover((s) => s.bg(t.hover))
        .on_click((_e, evCx) => view.forceRefresh(evCx))
        .child("Retry"),
    );
}

export function renderSidebarNav(view, t, state, {
  activeView,
  counts,
  shepherdTerm,
  shepherdDotColor,
  isShepherdActive,
}) {
  const items = [];
  for (const item of NAV_VIEWS) {
    if (item.id === "config") {
      const shepherdBusy = isShepherdBusy(view);
      items.push(
        h_flex()
          .id("sb-nav-shepherd")
          .min_w(46)
          .h(26)
          .px(6)
          .gap(4)
          .items_center()
          .justify_center()
          .rounded(6)
          .border_1()
          .border_color(isShepherdActive ? `${t.accent}66` : t.border)
          .bg(isShepherdActive ? t.selected : t.raised)
          .when(shepherdBusy, (el) => el.opacity(0.45))
          .when(!shepherdBusy, (el) => el.cursor_pointer())
          .when(!isShepherdActive && !shepherdBusy, (el) => el.text_color(t.muted).hover((s) => s.bg(t.hover).text_color(t.foreground)))
          .when(!isShepherdActive && shepherdBusy, (el) => el.text_color(t.dim))
          .tooltip(
            shepherdBusy
              ? "Shepherd operation in progress..."
              : (shepherdTerm ? `Shepherd: focus assistant (${shepherdTerm.address})` : "Shepherd: summon planning assistant"),
          )
          .when(!shepherdBusy, (el) => el.on_click((_e, evCx) => summonShepherd(view, evCx)))
          .child(
            shepherdBusy
              ? svg(iconPath("spinner")).size(13).flex_none().text_color(t.working).spin(900)
              : svg(iconPath("teams")).size(13).flex_none().text_color(isShepherdActive ? t.foreground : t.accent),
          )
          .child(
            div()
              .id("sb-nav-shepherd-dot")
              .size(6)
              .flex_none()
              .rounded(3)
              .bg(shepherdDotColor),
          ),
      );
    }
    const isSelected = activeView === item.id;
    const badge = badgeForView(item.id, counts, state);
    const isUrgent = item.id === "inbox" && counts.askMe > 0;
    const iconColor = isSelected ? t.foreground : (isUrgent ? t.blocked : t.muted);
    const borderCol = isSelected ? `${t.accent}66` : (isUrgent ? `${t.blocked}66` : t.border);
    const bgCol = isSelected ? t.selected : (isUrgent ? `${t.blocked}1A` : t.raised);
    items.push(
      h_flex()
        .id(`team-nav-${item.id}`)
        .min_w(46)
        .h(26)
        .px(6)
        .gap(4)
        .items_center()
        .justify_center()
        .rounded(6)
        .border_1()
        .border_color(borderCol)
        .bg(bgCol)
        .cursor_pointer()
        .when(!isSelected, (el) => el.hover((s) => s.bg(t.hover).text_color(t.foreground)))
        .tooltip(badge ? `${item.tooltip} (${badge})` : item.tooltip)
        .on_click((_e, evCx) => {
          if (item.id === "shells") {
            openShellsView(evCx, { view, state });
            return;
          }
          if (item.id === "room") {
            openRoomView(evCx, { view, state });
            return;
          }
          setShared(SHARED_KEYS.VIEW, item.id);
          run("layout.select", {
            stack: "team-stage",
            child: "panel-stage",
          });
        })
        .child(svg(iconPath(item.icon)).size(13).flex_none().text_color(iconColor))
        .when(Boolean(badge), (el) =>
          el.child(
            div()
              .text_size(10)
              .font_semibold()
              .text_color(isUrgent ? t.blocked : (isSelected ? t.foreground : t.muted))
              .child(badge),
          ),
        ),
    );
  }

  return h_flex()
    .id("team-sidebar-nav")
    .flex_none()
    .flex_wrap()
    .px(8)
    .py(5)
    .gap(4)
    .border_b(1)
    .border_color(t.border)
    .children(items);
}

// Add agent and the Spaces launcher trigger form one split button: the 28px trigger is joined to
// Add agent's right edge so it stays usable (team-hub offline) while Add agent is disabled.
function renderAddAgentButton(t, { machineProp, canSpawnFromSidebar, spawnDisabledReason, split }) {
  return h_flex()
    .id("team-btn-add-agent")
    .flex_1()
    .h(26)
    .px(split ? 6 : 8)
    .gap(split ? 4 : 5)
    .items_center()
    .justify_center()
    .when(!split, (el) => el.rounded(7))
    .bg(canSpawnFromSidebar ? t.solid : t.raised)
    .text_color(canSpawnFromSidebar ? t.solid_foreground : t.dim)
    .text_size(11.5)
    .font_medium()
    .when(!canSpawnFromSidebar, (el) => el.opacity(0.45).tooltip(spawnDisabledReason))
    .when(canSpawnFromSidebar, (el) =>
      el
        .tooltip("Open Spawn Agent dialog to launch a new agent worker")
        .cursor_pointer()
        .hover((s) => s.opacity(0.9))
        .on_click(() =>
          openOverlay({
            mod: "team",
            kind: "dialog",
            width: 580,
            height: 740,
            props: { role: "overlay", overlayKind: "spawn-agent", machine: machineProp },
          }),
        ),
    )
    .child(svg(iconPath("plus")).size(12).flex_none().text_color(canSpawnFromSidebar ? t.solid_foreground : t.dim))
    .child("Add agent");
}

export function renderSidebarActions(t, { machineFilter, canSpawnFromSidebar, spawnDisabledReason, spacesLauncherEl = null }) {
  const machineProp = machineFilter !== SENTINELS.FILTER_ALL ? machineFilter : undefined;
  const split = Boolean(spacesLauncherEl);
  const addAgentBtn = renderAddAgentButton(t, { machineProp, canSpawnFromSidebar, spawnDisabledReason, split });
  return h_flex()
    .id("team-sidebar-actions")
    .flex_none()
    .px(8)
    .py(6)
    .gap(6)
    .child(
      split
        ? h_flex()
            .id("team-add-agent-split")
            .flex_1()
            .h(26)
            .gap(0)
            .items_center()
            .rounded(7)
            .overflow_hidden()
            .child(addAgentBtn)
            .child(spacesLauncherEl)
        : addAgentBtn,
    )
    .child(
      h_flex()
        .id("team-btn-load-team")
        .flex_1()
        .h(26)
        .px(8)
        .gap(5)
        .items_center()
        .justify_center()
        .rounded(7)
        .border_1()
        .border_color(t.border)
        .bg(t.raised)
        .text_color(canSpawnFromSidebar ? t.foreground : t.dim)
        .text_size(11.5)
        .font_medium()
        .when(!canSpawnFromSidebar, (el) => el.opacity(0.45).tooltip(spawnDisabledReason))
        .when(canSpawnFromSidebar, (el) =>
          el
            .tooltip("Open Load Team Preset dialog to launch a team in Team, Lead, or Fanout mode")
            .cursor_pointer()
            .hover((s) => s.bg(t.hover))
            .on_click(() =>
              openOverlay({
                mod: "team",
                kind: "dialog",
                width: 660,
                height: 740,
                props: { role: "overlay", overlayKind: "load-team", machine: machineProp },
              }),
            ),
        )
        .child(svg(iconPath("teams")).size(12).flex_none().text_color(canSpawnFromSidebar ? t.foreground : t.dim))
        .child("Load team"),
    );
}

export function renderCollapseTeamsButton(t, collapsibleLeadAddrs, allTeamsCollapsed) {
  const count = collapsibleLeadAddrs.length;
  return div()
    .id("team-collapse-all-leads")
    .flex_none()
    .px(5)
    .py(2)
    .rounded(4)
    .bg(allTeamsCollapsed ? t.selected : t.raised)
    .border_1()
    .border_color(allTeamsCollapsed ? `${t.accent}88` : t.border)
    .text_size(10)
    .font_medium()
    .text_color(allTeamsCollapsed ? t.foreground : t.muted)
    .cursor_pointer()
    .hover((s) => s.bg(t.hover).text_color(t.foreground))
    .tooltip(
      allTeamsCollapsed
        ? `Expand all ${count} collapsed agent team${count === 1 ? "" : "s"}`
        : `Collapse all ${count} agent team${count === 1 ? "" : "s"} to show Leads only`,
    )
    .on_click((_e, evCx) => {
      setCollapsedLeads(allTeamsCollapsed ? [] : collapsibleLeadAddrs);
      evCx?.notify?.();
    })
    .child(allTeamsCollapsed ? "Expand teams" : "Collapse teams");
}

export const DEFAULT_SIDEBAR_LIMIT = 40;

export function renderSidebarPager(view, t, shownCount, totalCount, hiddenCount, currentLimit) {
  return h_flex()
    .id("team-sidebar-pager")
    .flex_none()
    .mt(4)
    .px(6)
    .py(5)
    .gap(5)
    .items_center()
    .rounded(6)
    .bg(t.surface)
    .border_1()
    .border_color(t.border)
    .child(
      div()
        .flex_1()
        .min_w(0)
        .truncate()
        .text_size(9.5)
        .text_color(t.muted)
        .child(hiddenCount > 0 ? `${shownCount}/${totalCount} shown` : `All ${totalCount}`),
    )
    .when(hiddenCount > 0, (el) =>
      el.child(
        btn(t, "team-sidebar-show-more", `+${Math.min(DEFAULT_SIDEBAR_LIMIT, hiddenCount)} more`, {
          px: 6,
          py: 2,
          textSize: 9.5,
          tooltip: `Show ${Math.min(DEFAULT_SIDEBAR_LIMIT, hiddenCount)} more agent cards in Sidebar`,
          onClick: (_e, evCx) => {
            if (view) view.sidebarLimit = currentLimit + DEFAULT_SIDEBAR_LIMIT;
            evCx?.notify?.();
          },
        }),
      ),
    )
    .when(currentLimit > DEFAULT_SIDEBAR_LIMIT, (el) =>
      el.child(
        btn(t, "team-sidebar-reset-limit", `Top ${DEFAULT_SIDEBAR_LIMIT}`, {
          px: 6,
          py: 2,
          textSize: 9.5,
          tooltip: `Collapse Sidebar list back to top ${DEFAULT_SIDEBAR_LIMIT} agents`,
          onClick: (_e, evCx) => {
            if (view) view.sidebarLimit = DEFAULT_SIDEBAR_LIMIT;
            evCx?.notify?.();
          },
        }),
      ),
    );
}
