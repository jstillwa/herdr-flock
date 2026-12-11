// Context menu overlays (agent-menu, agent-bulk-menu, and bead-menu).

import { div, svg } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { closeOverlay, props, shared, terminals } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { getCollapsedLeadsSet, iconPath, partitionBulkTargets } from "../helpers.js";
import { renderBeadMenuOverlay } from "./bead_menu.js";
import { initBeadProjectState } from "./bead_project.js";
import {
  buildCloneTeamPayload,
  canCloneAgent,
  canCloneTeam,
  estimateAgentMenuHeight,
  estimateBulkAgentMenuHeight,
  getAgentMenuItems,
  getVisibleMenuItems,
  openAgentContextMenu,
  openBulkAgentContextMenu,
  registerAgentMenuItem,
  resolveUniqueTeamCloneSlug,
  runCloneAgent,
  runCloneTeam,
  unregisterAgentMenuItem,
} from "./agent_menu_registry.js";

export {
  renderBeadMenuOverlay,
  buildCloneTeamPayload,
  canCloneAgent,
  canCloneTeam,
  estimateAgentMenuHeight,
  estimateBulkAgentMenuHeight,
  getAgentMenuItems,
  getVisibleMenuItems,
  openAgentContextMenu,
  openBulkAgentContextMenu,
  registerAgentMenuItem,
  resolveUniqueTeamCloneSlug,
  runCloneAgent,
  runCloneTeam,
  unregisterAgentMenuItem,
};

export function initMenuOverlayState(kind, _p, _cx, view) {
  view?.handle?.focus?.();
  const ov = { kind, busy: false, error: "" };
  if (kind === "bead-menu") {
    ov.submenu = "";
    initBeadProjectState(ov);
  }
  return ov;
}

function makeAgentMenuRow(t, ov) {
  return (id, iconName, label, danger, onClick, tooltip = "") =>
    h_flex()
      .id(id)
      .h(26)
      .px(8)
      .gap(8)
      .items_center()
      .rounded(6)
      .text_size(12)
      .text_color(ov.busy ? t.dim : (danger ? t.blocked : t.foreground))
      .tooltip(tooltip || `${label} (agent action)`)
      .when(!ov.busy, (el) =>
        el
          .cursor_pointer()
          .hover((s) => s.bg(danger ? t.blocked + "18" : t.hover))
          .on_click(onClick),
      )
      .child(
        svg(iconPath(iconName || "agents"))
          .size(13)
          .flex_none()
          .text_color(ov.busy ? t.dim : (danger ? t.blocked : t.muted)),
      )
      .child(div().flex_1().min_w(0).truncate().child(label));
}

function resolveMenuItemField(val, target, ctx) {
  return typeof val === "function" ? val(target, ctx) : val;
}

function renderRegistryRows(view, menuRow, items, target, ctx, opts = {}) {
  const divider = opts.divider || null;
  const groupFn = typeof opts.groupOf === "function" ? opts.groupOf : null;
  const out = [];
  let prevGroup = null;
  for (const item of items) {
    const grp = groupFn ? groupFn(item) : null;
    if (divider && prevGroup !== null && grp !== null && grp !== prevGroup) {
      out.push(divider());
    }
    prevGroup = grp;
    const labelText = String(resolveMenuItemField(item.label, target, ctx) || item.id);
    const tipRaw = item.tooltip !== undefined
      ? resolveMenuItemField(item.tooltip, target, ctx)
      : "";
    const tipText = tipRaw && tipRaw !== labelText ? tipRaw : `${labelText} (agent action)`;
    out.push(
      menuRow(
        item.id,
        item.icon || "agents",
        labelText,
        Boolean(item.danger),
        (_e, evCx) => item.run(view, evCx, target, ctx),
        tipText,
      ),
    );
  }
  return out;
}

function renderAgentTeamSection(view, t, { target, teamChildren, teamItems, menuCtx, divider, menuRow }) {
  return v_flex()
    .child(divider())
    .child(
      div()
        .px(8)
        .py(2)
        .text_size(10)
        .font_semibold()
        .text_color(t.dim)
        .child(teamChildren.length > 0 ? `TEAM (${teamChildren.length + 1} AGENTS)` : "TEAM"),
    )
    .children(renderRegistryRows(view, menuRow, teamItems, target, menuCtx));
}

export function renderAgentMenuOverlay(view, _cx, t, state, ov) {
  const p = props() || {};
  const ovId = p.overlay;
  const target = p.target || {};
  const teamChildren = Array.isArray(p.teamChildren) ? p.teamChildren : [];
  const allTeamTargets = target.isOrphanedLead ? [...teamChildren] : [...teamChildren, target];
  const targetName = target.displayName || target.address || "Agent";
  const hasSharedCollapsed = Array.isArray(shared(SHARED_KEYS.COLLAPSED_LEADS));
  const isCollapsed = hasSharedCollapsed
    ? getCollapsedLeadsSet().has(target.address)
    : Boolean(p.isCollapsed);

  const menuCtx = {
    ov,
    ovId,
    state,
    target,
    targetName,
    teamChildren,
    allTeamTargets,
    isCollapsed,
  };
  const agentItems = getVisibleMenuItems("agent", target, menuCtx);
  const teamItems = (Boolean(target.isLead) || teamChildren.length > 0)
    ? getVisibleMenuItems("team", target, menuCtx)
    : [];

  const divider = () => div().mx(4).my(3).h(1).bg(t.border);
  const menuRow = makeAgentMenuRow(t, ov);

  return v_flex()
    .id("ov-agent-menu-root")
    .track_focus(view.handle)
    .on_key_down((e, evCx) => {
      if (e.key === "escape" && ovId) {
        closeOverlay(ovId);
        evCx.stop_propagation();
      }
    })
    .size_full()
    .min_h(0)
    .p(6)
    .bg(t.popover)
    .text_color(t.foreground)
    .child(
      v_flex()
        .px(8)
        .py(4)
        .gap(1)
        .child(div().truncate().text_size(12).font_semibold().text_color(t.foreground).child(targetName))
        .when(Boolean(target.address), (el) =>
          el.child(div().truncate().text_size(10.5).text_color(t.dim).child(target.address)),
        ),
    )
    .when(agentItems.length > 0, (el) => el.child(divider()))
    .children(
      renderRegistryRows(view, menuRow, agentItems, target, menuCtx, {
        divider,
        groupOf: (it) => it.group || "inspect",
      }),
    )
    .when(teamItems.length > 0, (el) =>
      el.child(renderAgentTeamSection(view, t, { target, teamChildren, teamItems, menuCtx, divider, menuRow })),
    )
    .when(Boolean(ov.error), (el) =>
      el.child(
        div()
          .id("ov-agent-menu-error")
          .mx(6)
          .mt(4)
          .p(6)
          .rounded(5)
          .bg(t.blocked + "18")
          .text_size(10.5)
          .text_color(t.blocked)
          .child(ov.error),
      ),
    );
}

export function renderBulkAgentMenuOverlay(view, _cx, t, state, ov) {
  const p = props() || {};
  const ovId = p.overlay;
  const targets = Array.isArray(p.targets) ? p.targets : [];
  const { resolved, excluded } = partitionBulkTargets(targets, state, terminals() || []);
  const titleText = `${targets.length} ${targets.length === 1 ? "agent" : "agents"}`;
  const namesPreview = targets
    .slice(0, 3)
    .map((x) => x.displayName || x.address || "Agent")
    .join(", ") + (targets.length > 3 ? ", ..." : "");
  const subtitleText = excluded.length > 0
    ? `${resolved.length} ready, ${excluded.length} unresolved`
    : namesPreview;
  const results = Array.isArray(ov.results) ? ov.results : [];

  const bulkCtx = { ov, ovId, state, targets, resolved, excluded, titleText };
  const bulkItems = getVisibleMenuItems("bulk", targets, bulkCtx);
  const divider = () => div().mx(4).my(3).h(1).bg(t.border);
  const menuRow = makeAgentMenuRow(t, ov);

  return v_flex()
    .id("ov-bulk-agent-menu-root")
    .track_focus(view.handle)
    .on_key_down((e, evCx) => {
      if (e.key === "escape" && ovId) {
        closeOverlay(ovId);
        evCx.stop_propagation();
      }
    })
    .size_full()
    .min_h(0)
    .p(6)
    .bg(t.popover)
    .text_color(t.foreground)
    .child(
      v_flex()
        .px(8)
        .py(4)
        .gap(1)
        .child(
          div()
            .id("ov-bulk-agent-menu-title")
            .truncate()
            .text_size(12)
            .font_semibold()
            .text_color(t.foreground)
            .child(titleText),
        )
        .when(Boolean(subtitleText), (el) =>
          el.child(
            div()
              .truncate()
              .text_size(10.5)
              .text_color(excluded.length > 0 ? t.working : t.dim)
              .child(subtitleText),
          ),
        ),
    )
    .when(bulkItems.length > 0, (el) => el.child(divider()))
    .children(
      renderRegistryRows(view, menuRow, bulkItems, targets, bulkCtx, {
        divider,
        groupOf: (it) => it.group || "actions",
      }),
    )
    .when(results.length > 0, (el) =>
      el.child(
        v_flex()
          .id("ov-bulk-agent-menu-results")
          .mx(6)
          .mt(4)
          .p(5)
          .gap(2)
          .rounded(5)
          .bg(t.background)
          .border_1()
          .border_color(t.border)
          .children(
            results.map((r, idx) =>
              div()
                .id(`ov-bulk-agent-menu-result-${idx}`)
                .truncate()
                .text_size(10)
                .text_color(r.ok ? t.done : (r.status === "excluded" ? t.working : t.blocked))
                .child(`${r.name}: ${r.detail}`),
            ),
          ),
      ),
    )
    .when(Boolean(ov.error), (el) =>
      el.child(
        div()
          .id("ov-bulk-agent-menu-error")
          .mx(6)
          .mt(4)
          .p(6)
          .rounded(5)
          .bg(t.blocked + "18")
          .text_size(10.5)
          .text_color(t.blocked)
          .child(ov.error),
      ),
    );
}
