// Full-height Overview & Session Journal drawer tab for Room view.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { btn } from "../ui.js";
import { iconPath, statusMeta } from "../helpers.js";
import { formatClockHM, formatLocalDateTime, formatRelativeAge } from "../helpers/time.js";
import { clearAgentJournal, getAgentSummaryState, refreshAgentSummary } from "../overview/state.js";
import { detectTerminalHarness, openConfigView, openRoomAgentContextMenu } from "./context.js";

const DEFAULT_VISIBLE_JOURNAL = 6;
const JOURNAL_STATUS_TOOLTIP =
  "AI-generated session milestones (best-effort redaction). Auto-refreshes every 60s in background (20s in Overview) when enabled.";

function summaryChip(t, id, label, { color = t.muted, bg = t.raised, border = t.border, tooltip = "" } = {}) {
  return div()
    .when(Boolean(id), (el) => el.id(id))
    .px(5)
    .py(1)
    .flex_none()
    .rounded(4)
    .bg(bg)
    .when(Boolean(border), (el) => el.border_1().border_color(border))
    .text_size(10)
    .font_medium()
    .text_color(color)
    .when(Boolean(tooltip), (el) => el.tooltip(tooltip))
    .child(label);
}

function summaryRow(t, label, text, valueColor = t.foreground) {
  return h_flex()
    .w_full()
    .min_w(0)
    .gap(6)
    .items_start()
    .child(div().w(36).flex_none().text_size(10.5).font_semibold().text_color(t.dim).child(label))
    .child(div().flex_1().min_w(0).text_size(11).text_color(valueColor).child(text));
}

function resolveDrawerModeDisplay(sum, isRefreshing, t) {
  const modeLabel = sum
    ? (sum.mode === "llm" ? "LLM" : "Heuristic")
    : (isRefreshing ? "Summarizing..." : "Pending");
  const modeColor = sum?.mode === "llm" ? t.accent : (isRefreshing ? t.working : t.muted);
  const modeTooltip = sum
    ? (sum.mode === "llm"
      ? "Summarized by configured LLM model from recent conversation turns"
      : "Extracted locally from raw transcript without an LLM call (configure [summary] in Config for LLM mode)")
    : (isRefreshing
      ? "Generating Overview summary for this live session"
      : "No summary cached yet; click Refresh in the drawer header");
  return { modeLabel, modeColor, modeTooltip };
}

function renderOverviewIdentityStrip(view, t, state, ctx, st) {
  const stColor = st?.color || t.dim;
  const displayName = ctx.displayName || ctx.title || ctx.address;
  const harness = detectTerminalHarness(ctx);
  return h_flex()
    .id("room-drawer-overview-identity")
    .flex_none()
    .px(8)
    .py(5)
    .gap(6)
    .items_center()
    .rounded(6)
    .bg(t.surface)
    .border_1()
    .border_color(t.border)
    .tooltip("Right-click for agent actions")
    .on_mouse_down("right", (_e, evCx) => openRoomAgentContextMenu(view, ctx, state, evCx))
    .child(div().size(7).flex_none().rounded(4).bg(stColor).tooltip(st?.label || "Idle"))
    .child(div().flex_1().min_w(0).truncate().text_size(12).font_semibold().text_color(t.foreground).child(displayName))
    .child(summaryChip(t, "", ctx.machine || "local", { color: t.muted, bg: t.raised, border: t.border }))
    .when(Boolean(ctx.project), (el) =>
      el.child(summaryChip(t, "", ctx.project, { color: t.done, bg: `${t.done}20`, border: "" })),
    )
    .when(!ctx.project && Boolean(harness), (el) =>
      el.child(summaryChip(t, "", harness, { color: t.accent, bg: `${t.accent}20`, border: "" })),
    );
}

function renderSummaryCardBox(view, cx, t, ctx, sumState, st) {
  const { summary: sum, busy, busyForce, loading } = sumState;
  const isRefreshing = busy || (loading && !sum);
  const { modeLabel, modeColor, modeTooltip } = resolveDrawerModeDisplay(sum, isRefreshing, t);
  const ageText = formatRelativeAge(sum?.updated_at);
  const targetAddr = ctx.address || ctx.canonicalAddress || "";
  const journal = Array.isArray(sum?.journal) ? sum.journal : [];

  const stColor = st?.color || t.dim;
  const isUrgentNow = st?.key === "blocked" || st?.key === "working" || st?.key === "subagents";
  const taskText = String(sum?.task || "").trim() || "-";
  const doneText = String(sum?.done || "").trim() || "-";
  const nowText = String(sum?.now || "").trim() || "-";

  return v_flex()
    .id("room-drawer-agent-summary")
    .flex_none()
    .px(8)
    .py(8)
    .gap(6)
    .rounded(6)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .child(
      h_flex()
        .w_full()
        .min_w(0)
        .gap(4)
        .items_center()
        .child(div().flex_none().text_size(10).font_semibold().text_color(t.dim).child("SUMMARY"))
        .child(
          summaryChip(t, "room-drawer-summary-mode", modeLabel, {
            color: modeColor,
            bg: `${modeColor}1A`,
            border: "",
            tooltip: modeTooltip,
          }),
        )
        .when(Boolean(sum?.cached), (el) =>
          el.child(
            summaryChip(t, "room-drawer-summary-cached", "Cached", {
              color: t.muted,
              bg: t.raised,
              border: t.border,
              tooltip: "Reused cached summary because the session log has not changed (click Force to regenerate)",
            }),
          ),
        )
        .when(Boolean(ageText), (el) =>
          el.child(
            div()
              .id("room-drawer-summary-age")
              .flex_1()
              .min_w(0)
              .truncate()
              .text_size(10)
              .text_color(t.dim)
              .child(ageText),
          ),
        )
        .when(!ageText, (el) => el.child(div().flex_1()))
        .child(
          btn(
            t,
            "room-drawer-summary-force",
            busy && busyForce ? "Forcing..." : "Force",
            {
              disabled: busy || !targetAddr,
              icon: busy && busyForce ? "spinner" : null,
              px: 6,
              py: 2,
              textSize: 10,
              tooltip: "Force re-summarize this agent from its transcript without cache",
              onClick: (_e, evCx) => refreshAgentSummary(view, evCx || cx, targetAddr, { force: true }),
            },
          ),
        ),
    )
    .when(Boolean(sum), (el) =>
      el.child(
        v_flex()
          .id("room-drawer-summary-body")
          .gap(4)
          .child(summaryRow(t, "Task:", taskText, sum.task ? t.foreground : t.dim))
          .when(journal.length === 0, (inner) =>
            inner.child(summaryRow(t, "Done:", doneText, sum.done ? t.muted : t.dim)),
          )
          .child(
            summaryRow(
              t,
              "Now:",
              nowText,
              isUrgentNow && sum.now ? stColor : (sum.now ? t.foreground : t.dim),
            ),
          ),
      ),
    )
    .when(!sum, (el) =>
      el.child(
        div()
          .id("room-drawer-summary-empty")
          .text_size(10.5)
          .text_color(t.dim)
          .child(isRefreshing ? "Summarizing live session..." : "(no summary yet -- open Overview or click Refresh)"),
      ),
    );
}

function renderJournalHeaderStatus(t, { isRefreshing, bgJournalEnabled, journalUpdatedAt }) {
  if (isRefreshing) {
    return h_flex()
      .id("room-drawer-journal-status")
      .flex_none()
      .gap(4)
      .items_center()
      .tooltip(JOURNAL_STATUS_TOOLTIP)
      .child(svg(iconPath("spinner")).size(10).flex_none().text_color(t.working).spin(900))
      .child(div().text_size(10).text_color(t.dim).child("Checking..."));
  }
  const age = formatRelativeAge(journalUpdatedAt);
  const label = bgJournalEnabled ? (age ? `auto | ${age}` : "auto") : "manual";
  return div()
    .id("room-drawer-journal-status")
    .flex_none()
    .text_size(10)
    .text_color(t.dim)
    .tooltip(JOURNAL_STATUS_TOOLTIP)
    .child(label);
}

function renderJournalEntriesSection(view, cx, t, targetAddr, rawJournal, sumState) {
  const newestFirst = [...rawJournal].reverse();
  const expanded = Boolean(view.journalShowOlder);
  const visibleEntries = expanded ? newestFirst : newestFirst.slice(0, DEFAULT_VISIBLE_JOURNAL);
  const olderCount = Math.max(0, newestFirst.length - DEFAULT_VISIBLE_JOURNAL);
  const isArmed = Boolean(targetAddr && view.journalConfirmClearAddr === targetAddr);
  const clearBusy = Boolean(sumState.clearBusy);

  return v_flex()
    .gap(7)
    .child(
      v_flex()
        .id("room-drawer-journal-list")
        .gap(6)
        .children(
          visibleEntries.map((entry, idx) => {
            const hm = formatClockHM(entry?.ts) || "--:--";
            const fullTs = formatLocalDateTime(entry?.ts);
            const text = String(entry?.text || "").trim();
            return h_flex()
              .id(`room-drawer-journal-row-${idx}`)
              .w_full()
              .min_w(0)
              .gap(6)
              .items_start()
              .when(Boolean(fullTs), (rowEl) => rowEl.tooltip(fullTs))
              .child(div().w(36).flex_none().text_size(10).text_color(t.dim).child(hm))
              .child(div().flex_1().min_w(0).text_size(11).text_color(t.foreground).child(text));
          }),
        ),
    )
    .child(
      h_flex()
        .id("room-drawer-journal-footer")
        .w_full()
        .min_w(0)
        .pt(2)
        .gap(6)
        .items_center()
        .when(olderCount > 0, (footerEl) =>
          footerEl.child(
            btn(
              t,
              "room-drawer-journal-toggle-older",
              expanded ? "Show fewer" : `Show older (${olderCount})`,
              {
                px: 7,
                py: 2,
                textSize: 10,
                tooltip: expanded
                  ? `Show only the latest ${DEFAULT_VISIBLE_JOURNAL} journal entries`
                  : `Show ${olderCount} older journal entries`,
                onClick: (_e, evCx) => {
                  view.journalShowOlder = !view.journalShowOlder;
                  evCx?.notify?.();
                },
              },
            ),
          ),
        )
        .child(div().flex_1())
        .child(
          btn(
            t,
            "room-drawer-journal-clear",
            clearBusy ? "Clearing..." : (isArmed ? "Confirm?" : "Clear"),
            {
              danger: isArmed || clearBusy,
              disabled: clearBusy || !targetAddr,
              icon: clearBusy ? "spinner" : null,
              px: 7,
              py: 2,
              textSize: 10,
              tooltip: isArmed
                ? "Click again to clear all session journal entries for this terminal"
                : "Clear session journal entries for this terminal (click twice to confirm)",
              onClick: (_e, evCx) => {
                if (!targetAddr || clearBusy) return;
                if (view.journalConfirmClearAddr !== targetAddr) {
                  view.journalConfirmClearAddr = targetAddr;
                  evCx?.notify?.();
                  return;
                }
                view.journalConfirmClearAddr = "";
                view.journalShowOlder = false;
                clearAgentJournal(view, evCx || cx, targetAddr);
              },
            },
          ),
        ),
    );
}

function renderSessionJournalCard(view, cx, t, state, ctx, sumState) {
  const sum = sumState.summary;
  const meta = sumState.meta || {};
  const targetAddr = ctx.address || ctx.canonicalAddress || "";
  const rawJournal = Array.isArray(sum?.journal) ? sum.journal : [];
  const hasBackendMeta = Boolean(meta.hasMeta || sumState.loadedOnce || sum);
  const configEnabled = state?.config?.summary?.enabled !== false;
  const configHasUrl = Boolean(String(state?.config?.summary?.api_url || "").trim());
  const llmConfigured = hasBackendMeta
    ? (Boolean(meta.llm_configured) && configEnabled)
    : (configEnabled && configHasUrl);
  const bgJournalEnabled =
    llmConfigured &&
    state?.config?.summary?.background_journal !== false &&
    meta.background_journal !== false;
  const isRefreshing = sumState.busy || (sumState.loading && !sum);
  const cardError = String(sumState.error || sum?.error || sum?.llm_error || "").trim();
  const throttled = Boolean(meta.throttled);

  return v_flex()
    .id("room-drawer-journal-card")
    .flex_none()
    .px(8)
    .py(8)
    .gap(7)
    .rounded(6)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .child(
      h_flex()
        .w_full()
        .min_w(0)
        .gap(6)
        .items_center()
        .child(
          div()
            .id("room-drawer-journal-title")
            .flex_none()
            .text_size(10)
            .font_semibold()
            .text_color(t.dim)
            .child(`SESSION JOURNAL (${rawJournal.length})`),
        )
        .child(div().flex_1())
        .child(
          renderJournalHeaderStatus(t, {
            isRefreshing,
            bgJournalEnabled,
            journalUpdatedAt: sum?.journal_updated_at || sum?.updated_at,
          }),
        ),
    )
    .when(Boolean(cardError || throttled), (el) =>
      el.child(
        h_flex()
          .id("room-drawer-journal-error")
          .px(6)
          .py(5)
          .gap(6)
          .items_center()
          .rounded(5)
          .bg(`${t.blocked}18`)
          .border_1()
          .border_color(`${t.blocked}45`)
          .child(svg(iconPath("alert")).size(11).flex_none().text_color(t.blocked))
          .child(
            div()
              .flex_1()
              .min_w(0)
              .text_size(10.5)
              .text_color(t.blocked)
              .child(cardError || "Summary rate limit reached (throttled); showing saved entries."),
          )
          .child(
            btn(t, "room-drawer-journal-retry", "Retry", {
              disabled: sumState.busy || !targetAddr,
              px: 6,
              py: 2,
              textSize: 10,
              tooltip: "Retry refreshing summary and session journal",
              onClick: (_e, evCx) => refreshAgentSummary(view, evCx || cx, targetAddr, { force: false }),
            }),
          ),
      ),
    )
    .when(!llmConfigured, (el) =>
      el.child(
        h_flex()
          .id("room-drawer-journal-unconfigured")
          .gap(8)
          .items_center()
          .flex_wrap()
          .child(
            div()
              .flex_1()
              .min_w(140)
              .text_size(11)
              .text_color(t.muted)
              .child("Session journal requires a summary LLM."),
          )
          .child(
            btn(t, "room-drawer-journal-configure", "Configure LLM", {
              primary: true,
              px: 8,
              py: 3,
              textSize: 10.5,
              tooltip: "Open Config Studio to set up the Fleet Summary LLM endpoint",
              onClick: () => openConfigView(),
            }),
          ),
      ),
    )
    .when(llmConfigured && rawJournal.length === 0, (el) =>
      el.child(
        div()
          .id("room-drawer-journal-empty")
          .text_size(11)
          .text_color(t.dim)
          .child(
            bgJournalEnabled
              ? "Watching session -- brief milestones appear here after completed turns."
              : "Auto-journaling is off. Click Refresh to record progress or enable in Config.",
          ),
      ),
    )
    .when(rawJournal.length > 0, (el) =>
      el.child(renderJournalEntriesSection(view, cx, t, targetAddr, rawJournal, sumState)),
    );
}

export function renderOverviewDrawerTab(view, cx, t, state, ctx) {
  if (!ctx) {
    return v_flex()
      .id("room-drawer-overview-empty")
      .flex_1()
      .min_h(0)
      .p(16)
      .gap(10)
      .child(div().text_size(12.5).font_semibold().child("No agent terminal focused"))
      .child(
        div()
          .text_size(12)
          .text_color(t.muted)
          .child("Select or focus a terminal in the sidebar or room to inspect its live summary and session journal."),
      );
  }
  const sumState = getAgentSummaryState(view, ctx, state);
  const st = statusMeta(t, ctx.oscStatus, ctx.runStatus, ctx.statusExtra || {});
  return v_flex()
    .id("room-drawer-overview-pane")
    .flex_1()
    .min_h(0)
    .p(10)
    .gap(8)
    .overflow_y_scrollbar()
    .child(renderOverviewIdentityStrip(view, t, state, ctx, st))
    .child(renderSummaryCardBox(view, cx, t, ctx, sumState, st))
    .child(renderSessionJournalCard(view, cx, t, state, ctx, sumState));
}
