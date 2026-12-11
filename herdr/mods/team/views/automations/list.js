// Left-hand list pane and label formatters for Automations Studio.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex, Input } from "gpui-base";
import { SENTINELS } from "../../constants.js";
import { hasPendingOverlay, isBusyKey, pill, toggleSwitch } from "../ui.js";
import { getIdentityContext, hasHubFeature, iconPath, machineDisplayLabel, truncateText } from "../helpers.js";
import { renderDropdown } from "../dropdown.js";

export function formatFallbackScheduleLabel(a) {
  if (String(a?.kind || "schedule").toLowerCase() === "wave") {
    return a?.epic_id ? `Wave: ${a.epic_id}` : "Wave";
  }
  const kind = String(a?.schedule_kind || "interval").toLowerCase();
  const spec = String(a?.schedule_spec || "").trim();
  const tz = String(a?.timezone || "UTC").trim() || "UTC";
  if (kind === "interval") {
    const sec = Math.max(1, Number(a?.interval_sec) || 3600);
    if (sec % 3600 === 0) return `Every ${sec / 3600}h`;
    if (sec % 60 === 0) return `Every ${sec / 60}m`;
    return `Every ${sec}s`;
  }
  if (kind === "daily") return `Daily at ${spec || "09:00"} (${tz})`;
  if (kind === "weekdays") return `Weekdays at ${spec || "09:00"} (${tz})`;
  if (kind === "weekly") return `Weekly ${spec} (${tz})`;
  if (kind === "cron") return `Cron: ${spec} (${tz})`;
  return `${kind}: ${spec}`;
}

export function scheduleTargetLabel(a, idCtx = null) {
  const mode = String(a?.target_mode || "temp").toLowerCase();
  if (mode === "shepherd_digest") return "shepherd:digest";
  if (mode === "shepherd_memory_upkeep") return "shepherd:memory-upkeep";
  const base = mode === "team" ? `team:${a?.team_slug || "?"}` : `${mode}:${a?.agent || "?"}`;
  const mach = String(a?.machine || "").trim();
  return mach ? `${base}@${machineDisplayLabel(mach, idCtx)}` : base;
}

export function webhookTargetLabel(w, idCtx = null) {
  const mode = String(w?.target_mode || "persistent").toLowerCase();
  const base = mode === "team" ? `team:${w?.team_slug || "?"}` : `${mode}:${w?.agent || "?"}`;
  const mach = String(w?.machine || "").trim();
  return mach ? `${base}@${machineDisplayLabel(mach, idCtx)}` : base;
}

export function ruleScopeLabel(r) {
  const stype = String(r?.scope_type || "global").toLowerCase();
  if (stype === "global" || !r?.scope_value) return "global";
  return `${stype}:${r.scope_value}`;
}

export function pickLeadAgentSlug(state) {
  const profiles = state?.agentProfiles || [];
  const lead = profiles.find((p) => /lead|orchestrator/i.test(String(p?.role || "")));
  if (lead?.slug) return lead.slug;
  const planner = profiles.find((p) => p?.slug === "planner");
  if (planner?.slug) return planner.slug;
  return profiles[0]?.slug || "coder";
}

function renderListSectionHeader(t, id, label, topPad) {
  return h_flex()
    .id(id)
    .px(6)
    .pt(topPad)
    .pb(2)
    .justify_between()
    .child(div().text_size(10).font_semibold().text_color(t.dim).child(label));
}

function renderListEmpty(t, id, text) {
  return div().id(id).px(8).py(6).text_size(11).text_color(t.dim).child(text);
}

function renderListItemCard(t, {
  id,
  switchId,
  selected,
  enabled,
  title,
  disabled,
  onSelect,
  onToggle,
  topRightBadge,
  bottomRow,
}) {
  return v_flex()
    .id(id)
    .flex_none()
    .p(8)
    .gap(5)
    .rounded(7)
    .border_1()
    .border_color(selected ? t.accent : t.border)
    .bg(selected ? t.selected : t.surface)
    .tooltip(`Edit ${title}`)
    .cursor_pointer()
    .hover((s) => s.bg(selected ? t.selected : t.hover))
    .on_click(onSelect)
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(toggleSwitch(t, switchId, enabled, "", onToggle, { disabled, tooltip: enabled ? "Pause automation" : "Enable automation" }))
        .child(
          div()
            .flex_1()
            .min_w(0)
            .truncate()
            .text_size(12)
            .font_semibold()
            .text_color(enabled ? t.foreground : t.muted)
            .child(title),
        )
        .when(Boolean(topRightBadge), (inner) => inner.child(topRightBadge)),
    )
    .child(bottomRow);
}

function renderLeftHeader(view, t, state, st, onApplyTemplate) {
  const hasRules = hasHubFeature(state, "context_rules");
  const hasWebhooks = hasHubFeature(state, "webhooks");
  const hasChains = hasHubFeature(state, "chains");
  const autos = state.automations || [];
  const rules = hasRules ? (state.contextRules || []) : [];
  const webhooks = hasWebhooks ? (state.webhooks || []) : [];
  const chains = hasChains ? (state.chains || []) : [];
  const tpl = (value, label, sublabel) => ({
    value,
    label,
    sublabel,
    onSelect: (evCx) => { onApplyTemplate(value); evCx.notify(); },
  });
  const countParts = [`${autos.length} schedules`];
  if (hasRules) countParts.push(`${rules.length} rules`);
  if (hasWebhooks) countParts.push(`${webhooks.length} webhooks`);
  if (hasChains) countParts.push(`${chains.length} chains`);
  const blankItems = [tpl("new-schedule", "New Schedule", "Blank recurring mission")];
  if (hasHubFeature(state, "wave_automations")) {
    blankItems.push(tpl("new-wave", "New Wave", "Spawn ready epic children up to cap"));
  }
  if (hasRules) blankItems.push(tpl("new-rule", "New Context Rule", "Standing agent instructions"));
  if (hasWebhooks) blankItems.push(tpl("new-webhook", "New Webhook", "Inbound HTTP trigger"));
  if (hasChains) blankItems.push(tpl("new-chain", "New Chain", "Conditional workflow chain"));
  const templateItems = [
    tpl("tpl-morning-triage", "Morning Triage", "Weekdays 09:00 | persistent Lead"),
    tpl("tpl-shepherd-digest", "Shepherd Standup Digest", "Weekdays 09:00 | runs + messages + beads"),
    tpl("tpl-weekly-memory-upkeep", "Weekly Memory Upkeep", "Weekly sun@18:00 | role memory + .agent/project/"),
    tpl("tpl-friday-digest", "Friday Digest", "Weekly fri@17:00 | closed beads summary"),
  ];
  if (hasRules) templateItems.push(tpl("tpl-house-style", "House Style Rule", "Global Context Rule \u00b7 concise + test gate"));
  if (hasWebhooks) {
    templateItems.push(tpl("tpl-inbound-webhook", "Inbound Webhook (Held)", "Require Inbox approval \u00b7 persistent Lead"));
    templateItems.push(tpl("tpl-github-ci-loop", "GitHub CI Check Loop", "check_run failure -> owning agent (3 retries)"));
  }
  if (hasChains) {
    templateItems.push(tpl("tpl-review-chain", "Review -> Lint -> Verifier", "on bead.review -> conditional chain"));
  }

  return h_flex()
    .id("auto-left-header")
    .flex_none().h(48).px(12).gap(8).items_center().border_b(1).border_color(t.border)
    .child(svg(iconPath("automations")).size(14).flex_none().text_color(t.accent))
    .child(
      v_flex().flex_1().min_w(0).gap(1)
        .child(div().text_size(13.5).font_semibold().child("Automations"))
        .child(div().text_size(10).text_color(t.dim).child(countParts.join(" \u00b7 "))),
    )
    .child(
      renderDropdown(t, {
        id: "auto-new-dropdown",
        open: Boolean(st.newMenuOpen),
        onOpenChange: (next, evCx) => { st.newMenuOpen = Boolean(next); evCx.notify(); },
        triggerLabel: "+ New",
        compact: true,
        width: 260,
        tooltip: "Create a blank schedule, rule, webhook, or starter template",
        sections: [
          {
            heading: "",
            items: blankItems,
          },
          {
            heading: "STARTER TEMPLATES",
            items: templateItems,
          },
        ],
      }),
    )
    .child(
      div()
        .id("auto-btn-refresh")
        .size(26).flex_none().flex().items_center().justify_center()
        .rounded(6).border_1().border_color(t.border).bg(t.raised).text_color(t.muted)
        .cursor_pointer().hover((s) => s.bg(t.hover).text_color(t.foreground))
        .tooltip("Refresh schedules, context rules, and webhooks").on_click((_e, evCx) => view.forceRefresh(evCx))
        .child(
          view.refreshing
            ? svg(iconPath("spinner")).size(12).text_color(t.working).spin(900)
            : svg(iconPath("refresh")).size(12),
        ),
    );
}

function renderLeftControls(t, state, st) {
  const hasRules = hasHubFeature(state, "context_rules");
  const hasWebhooks = hasHubFeature(state, "webhooks");
  const hasChains = hasHubFeature(state, "chains");
  const autos = state.automations || [];
  const rules = hasRules ? (state.contextRules || []) : [];
  const webhooks = hasWebhooks ? (state.webhooks || []) : [];
  const chains = hasChains ? (state.chains || []) : [];
  const filterPill = (id, key, label, tooltip) =>
    pill(t, id, label, st.sectionFilter === key, (_e, evCx) => {
      st.sectionFilter = key;
      evCx.notify();
    }, { bgInactive: t.raised, tooltip });

  return v_flex()
    .id("auto-left-controls")
    .flex_none().p(10).gap(8).border_b(1).border_color(t.border)
    .child(
      h_flex()
        .id("auto-search-input")
        .h(28).px(8).gap(6).items_center().rounded(6).border_1().border_color(t.input).bg(t.background)
        .child(svg(iconPath("search")).size(12).flex_none().text_color(t.dim))
        .child(Input.new(st.searchInput).flex_1().min_w(0).text_size(11.5).text_color(t.foreground)),
    )
    .child(
      h_flex().flex_wrap().gap(5)
        .child(filterPill("auto-filter-all", SENTINELS.FILTER_ALL, "All", "Show all schedules, rules, and webhooks"))
        .child(filterPill("auto-filter-schedules", "schedules", `Schedules (${autos.length})`, "Filter list to recurring schedules"))
        .when(hasRules, (el) =>
          el.child(filterPill("auto-filter-rules", "rules", `Rules (${rules.length})`, "Filter list to context rules")),
        )
        .when(hasWebhooks, (el) =>
          el.child(filterPill("auto-filter-webhooks", "webhooks", `Webhooks (${webhooks.length})`, "Filter list to inbound webhooks")),
        )
        .when(hasChains, (el) =>
          el.child(filterPill("auto-filter-chains", "chains", `Chains (${chains.length})`, "Filter list to conditional chains")),
        ),
    );
}

function renderTargetBadge(t, label) {
  return div()
    .flex_none()
    .px(5)
    .py(1)
    .rounded(4)
    .bg(t.accent + "20")
    .text_size(9.5)
    .font_medium()
    .text_color(t.accent)
    .child(label);
}

function renderSchedulesListSection(t, client, st, filteredAutos, idCtx, hubDown, onSelectSchedule, onToggleEnabled) {
  return v_flex()
    .gap(6)
    .child(renderListSectionHeader(t, "auto-sec-hdr-schedules", `SCHEDULES (${filteredAutos.length})`, 2))
    .when(filteredAutos.length === 0, (inner) => inner.child(renderListEmpty(t, "auto-sec-empty-schedules", "No schedules match.")))
    .children(
      filteredAutos.map((a) => {
        const isUnresolved = a.identity_state === "unresolved";
        const isWave = String(a.kind || "schedule").toLowerCase() === "wave";
        const repairBadge = isUnresolved
          ? div().id(`auto-list-sched-unresolved-${a.id}`).flex_none().px(5).py(1).rounded(4).bg(t.working + "26").text_size(9.5).font_semibold().text_color(t.working).child("needs repair")
          : (isWave ? div().id(`auto-list-wave-badge-${a.id}`).flex_none().px(5).py(1).rounded(4).bg(t.accent + "22").text_size(9.5).font_semibold().text_color(t.accent).child("wave") : null);
        return renderListItemCard(t, {
          id: `auto-list-sched-${a.id}`,
          switchId: `auto-switch-sched-${a.id}`,
          selected: !st.isNew && st.selectedKind === "schedule" && st.selectedId === a.id,
          enabled: Boolean(a.enabled),
          title: a.name || a.id,
          disabled: Boolean(st.busy) || isBusyKey(st, `toggle:schedule:${a.id}`) || hasPendingOverlay(client, "automation", a.id) || hubDown,
          topRightBadge: repairBadge,
          onSelect: (_e, evCx) => { onSelectSchedule(a); evCx.notify(); },
          onToggle: (_e, evCx) => onToggleEnabled("schedule", a, evCx),
          bottomRow: h_flex()
            .gap(6)
            .items_center()
            .child(div().flex_1().min_w(0).truncate().text_size(10.5).text_color(t.muted).child(a.schedule_label || formatFallbackScheduleLabel(a)))
            .child(renderTargetBadge(t, scheduleTargetLabel(a, idCtx))),
        });
      }),
    );
}

function renderRulesListSection(t, client, st, filteredRules, hasPrev, hubDown, onSelectRule, onToggleEnabled) {
  return v_flex()
    .gap(6)
    .child(renderListSectionHeader(t, "auto-sec-hdr-rules", `CONTEXT RULES (${filteredRules.length})`, hasPrev ? 8 : 2))
    .when(filteredRules.length === 0, (inner) => inner.child(renderListEmpty(t, "auto-sec-empty-rules", "No context rules match.")))
    .children(
      filteredRules.map((r) =>
        renderListItemCard(t, {
          id: `auto-list-rule-${r.id}`,
          switchId: `auto-switch-rule-${r.id}`,
          selected: !st.isNew && st.selectedKind === "rule" && st.selectedId === r.id,
          enabled: Boolean(r.enabled),
          title: r.name || r.id,
          disabled: Boolean(st.busy) || isBusyKey(st, `toggle:rule:${r.id}`) || hasPendingOverlay(client, "contextRule", r.id) || hubDown,
          onSelect: (_e, evCx) => { onSelectRule(r); evCx.notify(); },
          onToggle: (_e, evCx) => onToggleEnabled("rule", r, evCx),
          bottomRow: h_flex()
            .gap(6)
            .items_center()
            .child(div().px(5).py(1).rounded(4).bg(t.working + "22").text_size(9.5).font_medium().text_color(t.working).child(ruleScopeLabel(r)))
            .child(div().px(5).py(1).rounded(4).bg(t.raised).text_size(9.5).text_color(t.muted).child(`P${r.priority ?? 100}`))
            .child(div().flex_1().min_w(0).truncate().text_size(10).text_color(t.dim).child(truncateText(r.body || "", 48))),
        }),
      ),
    );
}

function renderWebhooksListSection(t, client, st, filteredWebhooks, hasPrev, idCtx, hubDown, onSelectWebhook, onToggleEnabled) {
  return v_flex()
    .gap(6)
    .child(renderListSectionHeader(t, "auto-sec-hdr-webhooks", `WEBHOOKS (${filteredWebhooks.length})`, hasPrev ? 8 : 2))
    .when(filteredWebhooks.length === 0, (inner) => inner.child(renderListEmpty(t, "auto-sec-empty-webhooks", "No webhooks match.")))
    .children(
      filteredWebhooks.map((w) => {
        const heldCount = Number(w.held_count) || 0;
        const isUnresolved = w.identity_state === "unresolved";
        const heldBadge = heldCount > 0 ? div().id(`auto-list-wh-held-${w.id}`).flex_none().px(5).py(1).rounded(4).bg(t.working + "26").text_size(9.5).font_semibold().text_color(t.working).child(`${heldCount} held`) : null;
        const repairBadge = isUnresolved ? div().id(`auto-list-wh-unresolved-${w.id}`).flex_none().px(5).py(1).rounded(4).bg(t.working + "26").text_size(9.5).font_semibold().text_color(t.working).child("needs repair") : null;
        const topRightBadge = (heldBadge && repairBadge) ? h_flex().gap(4).items_center().child(repairBadge).child(heldBadge) : (repairBadge || heldBadge);
        return renderListItemCard(t, {
          id: `auto-list-wh-${w.id}`,
          switchId: `auto-switch-wh-${w.id}`,
          selected: !st.isNew && st.selectedKind === "webhook" && st.selectedId === w.id,
          enabled: Boolean(w.enabled),
          title: w.name || w.slug || w.id,
          disabled: Boolean(st.busy) || isBusyKey(st, `toggle:webhook:${w.id}`) || hasPendingOverlay(client, "webhook", w.id) || hubDown,
          onSelect: (_e, evCx) => { onSelectWebhook(w); evCx.notify(); },
          onToggle: (_e, evCx) => onToggleEnabled("webhook", w, evCx),
          topRightBadge,
          bottomRow: h_flex()
            .gap(6)
            .items_center()
            .child(div().flex_1().min_w(0).truncate().text_size(10.5).text_color(t.muted).child(`/hooks/${w.slug || ""}`))
            .child(renderTargetBadge(t, webhookTargetLabel(w, idCtx))),
        });
      }),
    );
}

function renderChainsListSection(t, client, st, filteredChains, hasPrev, hubDown, onSelectChain, onToggleEnabled) {
  return v_flex()
    .gap(6)
    .child(renderListSectionHeader(t, "auto-sec-hdr-chains", `CHAINS (${filteredChains.length})`, hasPrev ? 8 : 2))
    .when(filteredChains.length === 0, (inner) => inner.child(renderListEmpty(t, "auto-sec-empty-chains", "No conditional chains match.")))
    .children(
      filteredChains.map((c) => {
        const stepsSummary = (c.steps || []).map((s) => s.id).join(" -> ");
        return renderListItemCard(t, {
          id: `auto-list-chain-${c.id}`,
          switchId: `auto-switch-chain-${c.id}`,
          selected: !st.isNew && st.selectedKind === "chain" && st.selectedId === c.id,
          enabled: Boolean(c.enabled),
          title: c.name || c.id,
          disabled: Boolean(st.busy) || isBusyKey(st, `toggle:chain:${c.id}`) || hasPendingOverlay(client, "chain", c.id) || hubDown,
          onSelect: (_e, evCx) => { onSelectChain(c); evCx.notify(); },
          onToggle: (_e, evCx) => onToggleEnabled("chain", c, evCx),
          bottomRow: h_flex()
            .gap(6)
            .items_center()
            .child(div().px(5).py(1).rounded(4).bg(t.done + "22").text_size(9.5).font_medium().text_color(t.done).child(c.trigger_event || "bead.review"))
            .child(div().flex_1().min_w(0).truncate().text_size(10).text_color(t.dim).child(stepsSummary || `${c.max_hops ?? 5} hops`)),
        });
      }),
    );
}

export function renderAutomationsList(view, t, state, st, {
  onApplyTemplate,
  onSelectSchedule,
  onSelectRule,
  onSelectWebhook,
  onSelectChain,
  onToggleEnabled,
}) {
  const hasRules = hasHubFeature(state, "context_rules");
  const hasWebhooks = hasHubFeature(state, "webhooks");
  const hasChains = hasHubFeature(state, "chains");
  const hubDown = !state.hubOnline;
  const idCtx = getIdentityContext(state);
  const q = String(st.searchText || "").trim().toLowerCase();
  const matches = (parts) => !q || parts.map((x) => x || "").join(" ").toLowerCase().includes(q);

  const filteredAutos = (state.automations || []).filter((a) =>
    matches([a.name, a.kind, a.epic_id, a.agent, a.team_slug, a.schedule_label, a.schedule_kind, a.project, a.prompt]),
  );
  const filteredRules = (hasRules ? (state.contextRules || []) : []).filter((r) =>
    matches([r.name, r.scope_type, r.scope_value, r.body]),
  );
  const filteredWebhooks = (hasWebhooks ? (state.webhooks || []) : []).filter((w) =>
    matches([w.name, w.slug, w.agent, w.team_slug, w.project, w.prompt_template]),
  );
  const filteredChains = (hasChains ? (state.chains || []) : []).filter((c) => {
    const stepStr = (c.steps || []).map((s) => `${s.id} ${s.agent || s.team_slug || ""}`).join(" ");
    return matches([c.name, c.trigger_event, c.project, stepStr]);
  });

  const effFilter =
    (st.sectionFilter === "rules" && !hasRules)
    || (st.sectionFilter === "webhooks" && !hasWebhooks)
    || (st.sectionFilter === "chains" && !hasChains)
      ? SENTINELS.FILTER_ALL
      : st.sectionFilter;
  const showSchedules = effFilter === SENTINELS.FILTER_ALL || effFilter === "schedules";
  const showRules = hasRules && (effFilter === SENTINELS.FILTER_ALL || effFilter === "rules");
  const showWebhooks = hasWebhooks && (effFilter === SENTINELS.FILTER_ALL || effFilter === "webhooks");
  const showChains = hasChains && (effFilter === SENTINELS.FILTER_ALL || effFilter === "chains");

  return v_flex()
    .id("auto-left-pane")
    .w(320)
    .flex_none()
    .h_full()
    .min_h(0)
    .bg(t.chrome)
    .border_r(1)
    .border_color(t.border)
    .child(renderLeftHeader(view, t, state, st, onApplyTemplate))
    .child(renderLeftControls(t, state, st))
    .child(
      v_flex()
        .id("auto-left-scroll")
        .flex_1()
        .min_h(0)
        .p(8)
        .gap(6)
        .overflow_y_scrollbar()
        .when(showSchedules, (el) => el.child(renderSchedulesListSection(t, view?.client, st, filteredAutos, idCtx, hubDown, onSelectSchedule, onToggleEnabled)))
        .when(showRules, (el) => el.child(renderRulesListSection(t, view?.client, st, filteredRules, showSchedules, hubDown, onSelectRule, onToggleEnabled)))
        .when(showWebhooks, (el) => el.child(renderWebhooksListSection(t, view?.client, st, filteredWebhooks, showSchedules || showRules, idCtx, hubDown, onSelectWebhook, onToggleEnabled)))
        .when(showChains, (el) => el.child(renderChainsListSection(t, view?.client, st, filteredChains, showSchedules || showRules || showWebhooks, hubDown, onSelectChain, onToggleEnabled))),
    );
}
