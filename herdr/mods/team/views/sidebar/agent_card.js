// Unified sidebar agent card renderer (depth 0 top-level/lead and depth 1 nested worker).

import { div, svg } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking, terminals } from "herdr";
import {
  budgetToneColor,
  cardSelectionKey,
  clearSelectedAgents,
  computeAgentBudget,
  computeHandoffInFlight,
  focusAgentInRoom,
  getIdentityContext,
  getSelectedAgentsSet,
  isCardSelected,
  selectAgentRange,
  toggleAgentSelection,
  toggleLeadCollapsed,
  iconPath,
  formatModelWithThinking,
  shortRoleLabel,
  statusMeta,
  truncateText,
} from "../helpers.js";
import { openAgentContextMenu, openBulkAgentContextMenu } from "../overlays/menus.js";
import { openRestartLeadOverlay } from "../overlays/restart_lead.js";

function renderCardPill(text, { bg, fg, textSize = 9.5, px = 4, py = 0.5, rounded = 4, truncate = false, medium = false, semibold = false, id = "", tooltip = "" } = {}) {
  const el = div().px(px).py(py).rounded(rounded).bg(bg).text_size(textSize).text_color(fg);
  if (id) el.id(id);
  if (truncate) el.min_w(0).truncate();
  else el.flex_none();
  if (semibold) el.font_semibold();
  else if (medium) el.font_medium();
  if (tooltip) el.tooltip(tooltip);
  return el.child(text);
}

function renderStatusIndicator(t, meta, extra = {}) {
  const wrap = (el) => (meta.activitySummary ? el.tooltip(meta.activitySummary) : el);
  if (meta.key === "orphaned" || meta.key === "blocked") {
    const isOrphan = meta.key === "orphaned";
    const badge = h_flex().px(5).h(16).flex_none().items_center().rounded(4)
      .bg(t.blocked + "26").text_size(isOrphan ? 9.5 : 10).font_semibold().text_color(t.blocked)
      .child(isOrphan ? "ORPHANED" : meta.shortLabel);
    if (isOrphan) badge.border_1().border_color(t.blocked + "66");
    if (extra?.badgeId) badge.id(extra.badgeId);
    return wrap(badge);
  }
  if (meta.key === "working" || meta.key === "subagents") {
    const col = meta.key === "working" ? t.working : (t.ansi6 || t.accent);
    const labelEl = div().text_size(10).text_color(col).child(meta.shortLabel);
    if (meta.key === "subagents") labelEl.font_semibold();
    return wrap(
      h_flex().gap(4).flex_none().items_center()
        .child(svg(iconPath("spinner")).size(11).flex_none().text_color(col).spin(900))
        .child(labelEl),
    );
  }
  const dotEl = meta.key === "waiting_bead"
    ? div().size(6).rounded(3).bg((t.working || t.muted) + "88").border(1).border_color(t.working || t.muted)
    : (meta.key === "done"
      ? div().size(6).rounded(3).bg(t.done)
      : div().size(6).rounded(3).border(1.5).border_color(t.idle || t.dim));
  const fg = meta.key === "waiting_bead" ? t.muted : (meta.key === "done" ? t.done : t.dim);
  return wrap(h_flex().gap(4).flex_none().items_center().child(dotEl).child(div().text_size(10).text_color(fg).child(meta.shortLabel)));
}

function summarizeCollapsedKids(t, hiddenKids, childCount) {
  let blockedKids = 0;
  let workingKids = 0;
  let subagentKids = 0;
  let doneKids = 0;
  for (const kid of hiddenKids) {
    const kMeta = statusMeta(t, kid.oscStatus, kid.runStatus, kid.statusExtra || {});
    if (kMeta.key === "blocked") blockedKids += 1;
    else if (kMeta.key === "working") workingKids += 1;
    else if (kMeta.key === "subagents") subagentKids += 1;
    else if (kMeta.key === "done") doneKids += 1;
  }
  const color = blockedKids > 0
    ? t.blocked
    : (workingKids > 0 ? t.working : (subagentKids > 0 ? (t.ansi6 || t.accent) : (doneKids > 0 ? t.done : t.accent)));
  const breakdownParts = [];
  if (workingKids > 0) breakdownParts.push(`${workingKids} working`);
  if (subagentKids > 0) breakdownParts.push(`${subagentKids} subagents`);
  if (blockedKids > 0) breakdownParts.push(`${blockedKids} needs you`);
  if (doneKids > 0) breakdownParts.push(`${doneKids} done`);
  const urgencySuffix = breakdownParts.length > 0 ? ` \u00b7 ${breakdownParts.join(" \u00b7 ")}` : "";
  return { color, text: `+${childCount} ${childCount === 1 ? "agent" : "agents"}${urgencySuffix}` };
}

function buildAgentCardClickHandlers(view, card, leadKids, visibleCards, selectedCards, isSelected, state = null) {
  const handleCardClick = (e, evCx) => {
    if (card?.isOrphanedLead) {
      openRestartLeadOverlay(card, leadKids, state);
      return;
    }
    const mods = e?.modifiers || {};
    const hasToggleMod = Boolean(mods.control || mods.platform);
    if (mods.shift) {
      let anchor = view?.agentSelectionAnchor || "";
      if (!anchor) {
        const currentSelected = getSelectedAgentsSet();
        const focusedCard = (visibleCards || []).find((c) => c.focused);
        const firstSelected = (visibleCards || []).find((c) => isCardSelected(currentSelected, c));
        anchor = cardSelectionKey(focusedCard || firstSelected || card);
      }
      if (view && !view.agentSelectionAnchor) view.agentSelectionAnchor = anchor;
      selectAgentRange(visibleCards, anchor, card, { additive: hasToggleMod });
      if (!checking()) view?.handle?.focus?.();
      evCx.notify();
      return;
    }
    if (hasToggleMod) {
      toggleAgentSelection(card);
      if (view) view.agentSelectionAnchor = cardSelectionKey(card);
      if (!checking()) view?.handle?.focus?.();
      evCx.notify();
      return;
    }
    if (getSelectedAgentsSet().size > 0) clearSelectedAgents();
    if (view) view.agentSelectionAnchor = cardSelectionKey(card);
    focusAgentInRoom(card.address, evCx, {
      identityContext: getIdentityContext(state),
      terminals: terminals() || [],
    });
  };

  const handleCardRightClick = (_e, evCx) => {
    evCx.stop_propagation();
    if (isSelected && Array.isArray(selectedCards) && selectedCards.length >= 2) {
      openBulkAgentContextMenu(selectedCards, state);
    } else {
      openAgentContextMenu(card, leadKids, state);
    }
  };

  return { handleCardClick, handleCardRightClick };
}

function renderCardBeadRow(t, card, opts = {}) {
  if (!card?.beadId) return null;
  const maxTitleChars = Number(opts?.maxTitleChars) || 34;
  const titleSize = Number(opts?.titleSize) || 10;
  const shortBeadTitle = card.bead?.title ? truncateText(card.bead.title, maxTitleChars) : "";
  const row = h_flex().id(`team-agent-bead-${card.address}`).gap(4).items_center().min_w(0);
  if (opts?.flex1) row.flex_1();
  row.child(renderCardPill(card.beadId, { bg: t.accent + "1C", fg: t.accent, rounded: 3, semibold: true }));
  if (shortBeadTitle) {
    row.child(div().flex_1().min_w(0).truncate().text_size(titleSize).text_color(t.muted).child(shortBeadTitle));
  }
  return row;
}

function renderAgentHandoffPill(t, card, handoffInFlight) {
  if (!handoffInFlight) return null;
  const hCol = handoffInFlight.tone === "blocked"
    ? t.blocked
    : (handoffInFlight.tone === "done" ? t.done : (handoffInFlight.tone === "accent" ? t.accent : t.working));
  return renderCardPill(handoffInFlight.label, {
    id: `team-agent-handoff-${card.address}`,
    bg: hCol + "22",
    fg: hCol,
    textSize: 9,
    py: 1,
    semibold: true,
    tooltip: handoffInFlight.tooltip,
  });
}

function renderBudgetChip(t, card, budget, budgetTone) {
  if (budget.level === "ok") return null;
  const label = [budget.compactText || `turn ${card.turn}`, budget.shortSuggestion].filter(Boolean).join(" \u00b7 ");
  return renderCardPill(label, {
    id: `team-agent-budget-${card.address}`,
    bg: budgetTone + "22",
    fg: budgetTone,
    textSize: 9,
    semibold: true,
  });
}

function renderCardRightExtras(t, { handoffPill, budgetChip, stallBadge, fallbackDimText = "" }) {
  const row = h_flex().gap(4).items_center().flex_none();
  let count = 0;
  for (const el of [handoffPill, budgetChip, stallBadge]) {
    if (el) {
      row.child(el);
      count += 1;
    }
  }
  if (count === 0 && fallbackDimText) {
    row.child(div().flex_none().text_size(9.5).text_color(t.dim).child(fallbackDimText));
    count += 1;
  }
  return count > 0 ? row : null;
}

function renderCardHeaderRow(t, row, card, { isChild, isCollapsed, collapsedSummary, selectionCheck, meta }) {
  const hasCollapsedInfo = Boolean(isCollapsed && collapsedSummary);
  const toggleBorder = hasCollapsedInfo ? collapsedSummary.color + "66" : t.border;
  const toggleBg = hasCollapsedInfo ? collapsedSummary.color + "22" : t.raised;
  const toggleFg = hasCollapsedInfo ? collapsedSummary.color : t.muted;
  const toggleHoverBg = hasCollapsedInfo ? collapsedSummary.color + "33" : t.hover;
  const toggleTip = hasCollapsedInfo ? `${collapsedSummary.text} \u00b7 Expand team workers` : "Collapse team workers";

  return h_flex()
    .gap(isChild ? 4 : 5)
    .items_center()
    .min_w(0)
    .when(Boolean(selectionCheck), (el) => el.child(selectionCheck))
    .child(div().flex_1().min_w(0).truncate().text_size(isChild ? 11.5 : 12).font_semibold().text_color(t.foreground).child(card.displayName))
    .when(!isChild && row.childCount > 0, (el) =>
      el.child(
        div()
          .id(`team-lead-toggle-${card.address}`)
          .px(5).py(1).flex_none().rounded(4).border_1().border_color(toggleBorder).bg(toggleBg)
          .text_size(10).font_semibold().text_color(toggleFg).cursor_pointer()
          .hover((s) => s.bg(toggleHoverBg).text_color(hasCollapsedInfo ? toggleFg : t.foreground))
          .tooltip(toggleTip)
          .on_mouse_down("left", (_e, evCx) => evCx.stop_propagation())
          .on_click((_e, evCx) => {
            evCx.stop_propagation();
            toggleLeadCollapsed(card.address);
            evCx.notify();
          })
          .child(isCollapsed ? `> ${row.childCount}` : `v ${row.childCount}`),
      ),
    )
    .child(renderStatusIndicator(t, meta, { badgeId: !isChild && card.isOrphanedLead ? `team-orphan-badge-${card.address}` : "" }));
}

function renderOrphanedLeadFooterRow(t, row, card, leadKids, isCollapsed, collapsedSummary, state) {
  const exitSuffix = (card.orphanedExitCode !== null && card.orphanedExitCode !== undefined)
    ? ` (code ${card.orphanedExitCode})`
    : "";
  const liveCount = row.childCount > 0 ? row.childCount : (card.orphanedChildCount || 0);
  const statusInfo = isCollapsed
    ? collapsedSummary.text
    : `Lead exited${exitSuffix} \u00b7 ${liveCount} live ${liveCount === 1 ? "agent" : "agents"}`;
  return h_flex()
    .gap(6).items_center().min_w(0)
    .child(div().flex_1().min_w(0).truncate().text_size(10).text_color(t.blocked).child(statusInfo))
    .child(
      h_flex()
        .id(`team-orphan-restart-${card.address}`)
        .flex_none().px(7).py(2).rounded(5).bg(t.accent)
        .text_size(10).font_semibold().text_color(t.solid_foreground).cursor_pointer()
        .hover((s) => s.opacity(0.9))
        .tooltip("Spawn a new lead with the same profile, project, repo, and machine and auto re-parent live children")
        .on_mouse_down("left", (_e, evCx) => evCx.stop_propagation())
        .on_click((_e, evCx) => {
          evCx.stop_propagation();
          openRestartLeadOverlay(card, leadKids, state);
        })
        .child("Restart lead"),
    );
}

function renderCardSecondRow(t, row, card, { isChild, shortRole, handoffInFlight, budget, budgetTone, stallBadge }) {
  const handoffPill = renderAgentHandoffPill(t, card, handoffInFlight);
  const budgetChip = renderBudgetChip(t, card, budget, budgetTone);
  const beadRow = (isChild || row.childCount === 0)
    ? renderCardBeadRow(t, card, { flex1: true, maxTitleChars: 34, titleSize: 10 })
    : null;
  if (beadRow) {
    const rightExtras = renderCardRightExtras(t, { handoffPill, budgetChip, stallBadge });
    return h_flex().min_w(0).gap(4).items_center().child(beadRow).when(Boolean(rightExtras), (el) => el.child(rightExtras));
  }

  const turnText = (isChild || row.childCount === 0)
    ? ((budget.runtimeLabel || budget.hopsLabel) ? budget.compactText : `turn ${card.turn}`)
    : "";
  const rightExtras = renderCardRightExtras(t, { handoffPill, budgetChip, stallBadge, fallbackDimText: turnText });
  const rowEl = h_flex().min_w(0).gap(4).items_center();

  if (isChild) {
    if (shortRole) rowEl.child(renderCardPill(shortRole, { bg: t.accent + "20", fg: t.accent, textSize: 9, truncate: true }));
    rowEl.child(renderCardPill(card.isPersistent ? "team" : "temp", {
      bg: card.isPersistent ? t.done + "1E" : t.raised,
      fg: card.isPersistent ? t.done : t.muted,
      textSize: 9,
      px: 3,
      medium: true,
    }));
  } else {
    if (card.machine) rowEl.child(renderCardPill(card.machine, { bg: t.raised, fg: t.muted }));
    if (card.project) rowEl.child(renderCardPill(card.project, { bg: t.done + "1E", fg: t.done }));
    if (shortRole || card.role) rowEl.child(renderCardPill(shortRole || card.role, { bg: t.accent + "20", fg: t.accent, truncate: true }));
  }
  return rowEl.child(div().flex_1()).when(Boolean(rightExtras), (el) => el.child(rightExtras));
}

function buildStallBadge(t, card) {
  const isStalled = card.run?.stall_reason === "provider_error" && (card.runStatus === "running" || card.run?.status === "running");
  if (!isStalled) return null;
  return renderCardPill("Stalled: model API errors", {
    id: `team-agent-stall-${card.address}`,
    bg: t.blocked + "22",
    fg: t.blocked,
    px: 5,
    py: 1,
    semibold: true,
    tooltip: card.run?.stall_detail || "Stalled retrying model API errors",
  });
}

function buildCardTooltip(card, row, { isChild, isSelected, mh, beadText, budget }) {
  if (isChild) {
    const detailStr = [
      card.role || "",
      card.isPersistent ? "team" : "temp",
      card.machine || "",
      mh || "",
      beadText || card.address,
      card.beadId ? card.address : "",
      `turn ${card.turn}`,
      budget.runtimeLabel ? `runtime ${budget.runtimeFullLabel || budget.runtimeLabel}` : "",
      budget.hopsLabel ? `hops ${budget.hopsLabel}` : "",
      budget.level !== "ok" ? budget.suggestionLabel : "",
    ].filter(Boolean).join(" \u00b7 ");
    return isSelected
      ? `Selected: ${card.displayName} (${detailStr}) \u2014 Ctrl/Cmd-click to toggle, right-click for bulk menu`
      : `Focus ${card.displayName} in Room (${detailStr})`;
  }
  const isManaged = Boolean(card.run || card.labels?.["team.run"] || card.labels?.["team.agent"]);
  const depth0RoleKind = card.isLead ? "lead" : (card.isPersistent ? "team" : (isManaged ? "temp" : ""));
  const detailStr = [
    card.role || "",
    depth0RoleKind,
    card.machine || "",
    card.project || "",
    mh || "",
    beadText || "",
    card.address || "",
    `turn ${card.turn}`,
  ].filter(Boolean).join(" \u00b7 ");
  const tipBase = card.isOrphanedLead
    ? `Orphaned team: ${card.displayName} exited while ${row.childCount} member(s) kept running (${detailStr}). Click Restart lead to recover.`
    : (isSelected
      ? `Selected: ${card.displayName} (${detailStr}) \u2014 Ctrl/Cmd-click to toggle, right-click for bulk menu`
      : `Focus ${card.displayName} in Room (${detailStr}) \u2014 Ctrl/Cmd-click to select, right-click for menu`);
  return budget.hasData ? `${tipBase} \u2014 ${budget.tooltip}` : tipBase;
}

export function renderAgentCard(
  t,
  row,
  {
    collapsedLeads,
    childrenByLeadAddr,
    filteredKidsByLeadAddr,
    selectedAgents = null,
    selectedCards = [],
    visibleCards = [],
    view = null,
    state = null,
    handoffIndex = null,
    handoffNowMs = null,
  },
) {
  const card = row.card;
  const isChild = row.depth === 1;
  const isCollapsed = !isChild && row.childCount > 0 && collapsedLeads.has(card.address);
  const isSelected = isCardSelected(selectedAgents, card);
  const leadKids = !isChild && card.isLead ? (childrenByLeadAddr[card.address] || []) : [];
  const meta = statusMeta(t, card.oscStatus, card.runStatus, card.statusExtra || {});
  const stallBadge = buildStallBadge(t, card);
  const budget = card.budget || computeAgentBudget(card);
  const budgetTone = budgetToneColor(t, budget.level);
  const handoffInFlight = computeHandoffInFlight(
    card,
    state || view?.client?.state || {},
    Number.isFinite(handoffNowMs) ? handoffNowMs : Date.now(),
    handoffIndex,
  );
  const mh = [formatModelWithThinking(card.model, card.thinking), card.harness].filter(Boolean).join(" / ");
  const beadText = card.beadId
    ? `${card.beadId}${card.bead?.title ? " " + truncateText(card.bead.title, 32) : ""}`
    : "";
  const { handleCardClick, handleCardRightClick } = buildAgentCardClickHandlers(
    view, card, leadKids, visibleCards, selectedCards, isSelected, state,
  );
  const shortRole = shortRoleLabel(card.role);
  const selectionCheck = isSelected
    ? h_flex().id(`team-agent-selected-${card.address}`).size(14).flex_none().items_center().justify_center().rounded(4).bg(t.accent)
        .child(svg(iconPath("check")).size(9).text_color(t.solid_foreground))
    : null;
  const collapsedSummary = isCollapsed
    ? summarizeCollapsedKids(t, filteredKidsByLeadAddr[card.address] || [], row.childCount)
    : null;
  const cardTooltip = buildCardTooltip(card, row, { isChild, isSelected, mh, beadText, budget });

  const borderColor = !isChild && card.isOrphanedLead ? t.blocked + "88" : (isSelected || card.focused ? t.accent : t.border);
  const bgColor = !isChild && card.isOrphanedLead ? t.blocked + "10" : (isSelected ? t.accent + "22" : (card.focused ? t.selected : t.surface));

  const cardEl = v_flex()
    .id(`team-agent-card-${card.address}`)
    .flex_none().gap(2).border_1().border_color(borderColor).bg(bgColor)
    .tooltip(cardTooltip).cursor_pointer().hover((s) => s.bg(t.hover))
    .on_mouse_down("right", handleCardRightClick)
    .on_click(handleCardClick)
    .child(renderCardHeaderRow(t, row, card, { isChild, isCollapsed, collapsedSummary, selectionCheck, meta }))
    .child(
      !isChild && card.isOrphanedLead
        ? renderOrphanedLeadFooterRow(t, row, card, leadKids, isCollapsed, collapsedSummary, state)
        : renderCardSecondRow(t, row, card, { isChild, shortRole, handoffInFlight, budget, budgetTone, stallBadge }),
    );
  if (isChild) cardEl.px(6).py(4).rounded(6);
  else cardEl.p(6).rounded(8);

  if (isChild) {
    return v_flex()
      .id(`team-agent-tree-row-${card.address}`)
      .flex_none().ml(10).pl(6).border_l(2).border_color(isSelected || card.focused ? t.accent : t.border)
      .child(cardEl);
  }
  if (isCollapsed) {
    return v_flex()
      .id(`team-agent-lead-group-${card.address}`)
      .flex_none()
      .child(cardEl)
      .child(div().id(`team-agent-collapsed-stack-${card.address}`).h(3).mx(8).rounded_b(4).bg(t.border));
  }
  return cardEl;
}
