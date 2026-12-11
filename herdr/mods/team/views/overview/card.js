// Fleet Overview summary card renderer and card-level formatting helpers.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { agents, checking, focused, run, setShared, terminals } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { makeSleepOpts, runHc } from "../../client_transport.js";
import { btn, bumpDataVersion } from "../ui.js";
import {
  budgetToneColor,
  buildAgentTree,
  buildTargetFromCard,
  cardSelectionKey,
  clearSelectedAgents,
  collectChildrenByLeadAddr,
  computeAgentBudget,
  focusAgentInRoom,
  getSelectedAgentsSet,
  iconPath,
  isCardSelected,
  openBeadDetail,
  formatModelWithThinking,
  selectAgentRange,
  sendBudgetSuggestion,
  shortRoleLabel,
  toggleAgentSelection,
  truncateText,
} from "../helpers.js";
import { openAgentContextMenu, openBulkAgentContextMenu } from "../overlays/menus.js";
import { removeOverviewItem } from "./state.js";
import { formatClockHM, formatRelativeAge } from "../helpers/time.js";

export { formatRelativeAge };

function smallChip(t, label, opts = {}) {
  const { id = "", color = t.muted, bg = t.raised, border = t.border, tooltip = "", onClick = null } = opts;
  return div()
    .when(Boolean(id), (el) => el.id(id))
    .px(6).py(2).flex_none().rounded(4).bg(bg)
    .when(Boolean(border), (el) => el.border_1().border_color(border))
    .text_size(10).font_medium().text_color(color)
    .when(Boolean(tooltip), (el) => el.tooltip(tooltip))
    .when(typeof onClick === "function", (el) =>
      el
        .cursor_pointer()
        .hover((s) => s.bg(t.hover))
        .on_mouse_down("left", (_e, evCx) => evCx?.stop_propagation?.())
        .on_click(onClick),
    )
    .child(label);
}

function renderOverviewJournalChip(t, item, ov) {
  const journal = Array.isArray(item?.summary?.journal) ? item.summary.journal : [];
  if (journal.length === 0) return null;
  const previewLines = journal
    .slice(-3)
    .reverse()
    .map((entry) => {
      const hm = formatClockHM(entry?.ts);
      const txt = String(entry?.text || "").trim();
      return hm ? `${hm} ${txt}` : txt;
    })
    .filter(Boolean);
  const tooltip = previewLines.length > 0
    ? `${previewLines.join("\n")}\n\nClick to open Session Journal in Room Drawer`
    : "Open Session Journal in Room Drawer";
  return smallChip(t, `Journal ${journal.length}`, {
    id: `ov-summary-journal-${item.address}`,
    color: t.accent,
    bg: `${t.accent}1A`,
    border: `${t.accent}44`,
    tooltip,
    onClick: (_e, evCx) => {
      evCx?.stop_propagation?.();
      if (ov && ov.confirmStopAddr) {
        ov.confirmStopAddr = "";
        evCx?.notify?.();
      }
      setShared(SHARED_KEYS.DRAWER_TAB, "overview");
      focusAgentInRoom(item.address, evCx);
      run("layout.show", { id: "room-drawer" });
    },
  });
}

function summaryLine(t, label, text, valueColor = t.foreground) {
  return h_flex()
    .w_full().min_w(0).gap(6).items_start()
    .child(div().w(38).flex_none().text_size(11).font_semibold().text_color(t.dim).child(label))
    .child(div().flex_1().min_w(0).text_size(11.5).text_color(valueColor).child(text));
}

function renderCardActionButtons(t, item, st, view, { compact = false } = {}) {
  const ov = view?.overview || null;
  const isArmed = Boolean(ov && ov.confirmStopAddr === item.address);
  const isStopping = Boolean(ov && ov.stopBusyAddrs?.has(item.address));
  const px = compact ? 7 : 8;
  const py = compact ? 2 : 3;
  const textSize = compact ? 10 : 10.5;

  return h_flex()
    .gap(compact ? 4 : 5)
    .flex_none()
    .items_center()
    .child(
      btn(t, `ov-summary-open-${item.address}`, "Open Room", {
        primary: st?.key === "blocked",
        px,
        py,
        textSize,
        stopMouseDown: true,
        tooltip: "Focus this agent in Room",
        onClick: (_e, evCx) => {
          evCx?.stop_propagation?.();
          if (ov && ov.confirmStopAddr) {
            ov.confirmStopAddr = "";
            evCx?.notify?.();
          }
          focusAgentInRoom(item.address, evCx);
        },
      }),
    )
    .child(
      btn(t, `ov-summary-peek-${item.address}`, "Peek", {
        px,
        py,
        textSize,
        stopMouseDown: true,
        tooltip: "Preview recent terminal output without switching rooms",
        onClick: (_e, evCx) => {
          evCx?.stop_propagation?.();
          if (ov && ov.confirmStopAddr) {
            ov.confirmStopAddr = "";
            evCx?.notify?.();
          }
          run("terminal.peek", { terminal: item.address });
        },
      }),
    )
    .child(
      btn(
        t,
        `ov-summary-stop-${item.address}`,
        isStopping ? "Stopping..." : (isArmed ? "Confirm stop?" : "Stop"),
        {
          danger: isArmed || isStopping,
          disabled: isStopping,
          icon: isStopping ? "spinner" : null,
          px,
          py,
          textSize,
          stopMouseDown: true,
          tooltip: isArmed
            ? "Terminate this live terminal immediately with hc kill"
            : "Arm stopping this agent session with hc kill (click twice to confirm)",
          onClick: (_e, evCx) => {
            evCx?.stop_propagation?.();
            if (!ov || checking()) return;
            if (!ov.stopBusyAddrs) ov.stopBusyAddrs = new Set();
            if (ov.stopBusyAddrs.has(item.address)) return;
            if (ov.confirmStopAddr !== item.address) {
              ov.confirmStopAddr = item.address;
              evCx.notify();
              return;
            }
            ov.confirmStopAddr = "";
            ov.stopBusyAddrs.add(item.address);
            ov.error = "";
            evCx.notify();
            evCx.spawn(async (asyncCx) => {
              try {
                const res = await runHc(["kill", item.address], makeSleepOpts(asyncCx));
                if (res && res.code !== undefined && res.code !== 0) {
                  throw new Error((res.stderr || res.stdout || `hc kill exited ${res.code}`).trim());
                }
                removeOverviewItem(ov, item.address);
                if (typeof view?.refreshHubAfterMutation === "function") {
                  void view.refreshHubAfterMutation(makeSleepOpts(asyncCx)).catch(() => null);
                } else {
                  view?.bumpRefresh?.();
                }
              } catch (e) {
                ov.error = String(e?.detail || e?.message || e);
              } finally {
                ov.stopBusyAddrs.delete(item.address);
                if (ov.confirmStopAddr === item.address) ov.confirmStopAddr = "";
                bumpDataVersion();
                asyncCx.notify();
              }
            });
          },
        },
      ),
    );
}

function renderBeadChip(t, item, ov) {
  if (!item.beadId) return null;
  return smallChip(t, item.beadId, {
    id: `ov-summary-bead-${item.address}`,
    color: t.accent,
    bg: `${t.accent}20`,
    border: `${t.accent}55`,
    tooltip:
      item.beadTitle && item.beadTitle !== item.beadId
        ? item.beadTitle
        : `Inspect bead ${item.beadId} details`,
    onClick: (_e, evCx) => {
      evCx?.stop_propagation?.();
      if (ov && ov.confirmStopAddr) {
        ov.confirmStopAddr = "";
        evCx?.notify?.();
      }
      openBeadDetail(item.beadId);
    },
  });
}

function buildOverviewItemHandlers(item, { view = null, state = null, filteredItems = [], selectedItems = [] } = {}) {
  const ov = view?.overview || null;
  const onClick = (e, evCx) => {
    const mods = e?.modifiers || {};
    const hasToggleMod = Boolean(mods.control || mods.platform);
    const hasShiftMod = Boolean(mods.shift);
    if (hasShiftMod) {
      let anchor = ov?.selectionAnchor || "";
      if (!anchor) {
        const curSel = getSelectedAgentsSet();
        const firstSel = (filteredItems || []).find((x) => isCardSelected(curSel, x));
        anchor = cardSelectionKey(firstSel || item);
      }
      if (ov && !ov.selectionAnchor) ov.selectionAnchor = anchor;
      selectAgentRange(filteredItems, anchor, item, { additive: hasToggleMod });
      if (!checking()) view?.handle?.focus?.();
      evCx?.notify?.();
      return;
    }
    if (hasToggleMod) {
      toggleAgentSelection(item);
      if (ov) ov.selectionAnchor = cardSelectionKey(item);
      if (!checking()) view?.handle?.focus?.();
      evCx?.notify?.();
      return;
    }
    if (getSelectedAgentsSet().size > 0) {
      clearSelectedAgents();
      if (ov) ov.selectionAnchor = cardSelectionKey(item);
      evCx?.notify?.();
    }
  };
  const onRightClick = (_e, evCx) => {
    evCx?.stop_propagation?.();
    const selSet = getSelectedAgentsSet();
    if (isCardSelected(selSet, item) && Array.isArray(selectedItems) && selectedItems.length >= 2) {
      openBulkAgentContextMenu(selectedItems, state);
      return;
    }
    const target = buildTargetFromCard(item);
    if (!target) return;
    let teamChildren = [];
    if (target.isLead && typeof view?.client?.getFleetIndexes === "function") {
      const idx = view.client.getFleetIndexes(state, agents() || [], terminals() || [], focused());
      const byLead = collectChildrenByLeadAddr(buildAgentTree(idx?.cards || [], { skipRollup: true }));
      teamChildren = byLead[target.address] || [];
    }
    openAgentContextMenu(target, teamChildren, state, { isCollapsed: false });
  };
  return { onClick, onRightClick };
}

function renderSelectionBadge(t, item, isSelected) {
  if (!isSelected) return null;
  return h_flex()
    .id(`ov-summary-selected-${item.address}`)
    .size(14)
    .flex_none()
    .items_center()
    .justify_center()
    .rounded(4)
    .bg(t.accent)
    .child(svg(iconPath("check")).size(9).text_color(t.solid_foreground));
}

function renderOverviewCardHeader(t, item, st, stColor, view, isSelected = false) {
  return h_flex()
    .w_full().min_w(0).gap(6).items_center()
    .when(isSelected, (el) => el.child(renderSelectionBadge(t, item, true)))
    .child(div().size(8).flex_none().rounded(4).bg(stColor))
    .child(smallChip(t, st?.label || "Idle", { color: stColor, bg: `${stColor}22`, border: "" }))
    .child(
      div()
        .flex_1().min_w(0).truncate().text_size(12.5).font_semibold().text_color(t.foreground)
        .child(item.displayName || item.where || item.address),
    )
    .child(renderCardActionButtons(t, item, st, view));
}

function renderOverviewCardMeta(t, item, view, state = null) {
  const ov = view?.overview || null;
  const budget = item.budget || computeAgentBudget(item, { state });
  const harnessModel = [
    item.harness,
    formatModelWithThinking(item.model, item.thinking),
  ]
    .filter(Boolean)
    .join(" / ");
  const hasMeta = Boolean(
    item.machine || harnessModel || item.role || item.project || item.beadId || budget.hasData,
  );
  if (!hasMeta) return null;
  const shortRole = shortRoleLabel(item.role);
  const budgetTone = budgetToneColor(t, budget.level);
  const budgetDismissToken = `${budget.level}:${budget.primarySuggestion || ""}`;
  const isBudgetDismissed = Boolean(ov?.budgetDismissedByAddr?.[item.address] === budgetDismissToken);
  const budgetSentKind = ov?.budgetSentByAddr?.[item.address] || "";
  const triggerBudget = (evCx, kind) => {
    if (!view || !ov || ov.stopBusyAddrs?.has(item.address)) return;
    if (!ov.budgetDismissedByAddr) ov.budgetDismissedByAddr = {};
    if (!ov.budgetSentByAddr) ov.budgetSentByAddr = {};
    const prevDismiss = ov.budgetDismissedByAddr[item.address];
    sendBudgetSuggestion(view, evCx, state || view.client?.snapshot?.(), item, kind, {
      detachOnBgHost: true,
      onStart: () => {
        ov.error = "";
        ov.budgetDismissedByAddr[item.address] = budgetDismissToken;
        ov.budgetSentByAddr[item.address] = kind;
      },
      onResult: (res) => {
        if (!res.ok) {
          if (ov.budgetDismissedByAddr?.[item.address] === budgetDismissToken) {
            if (prevDismiss === undefined) delete ov.budgetDismissedByAddr[item.address];
            else ov.budgetDismissedByAddr[item.address] = prevDismiss;
          }
          if (ov.budgetSentByAddr) delete ov.budgetSentByAddr[item.address];
          ov.error = res.error;
        }
      },
    });
  };

  return h_flex()
    .w_full()
    .min_w(0)
    .gap(5)
    .items_center()
    .flex_wrap()
    .when(Boolean(item.machine), (el) =>
      el.child(smallChip(t, item.machine, { color: t.muted, bg: t.raised })),
    )
    .when(Boolean(harnessModel), (el) =>
      el.child(smallChip(t, harnessModel, { color: t.muted, bg: t.background })),
    )
    .when(Boolean(shortRole), (el) =>
      el.child(smallChip(t, shortRole, { color: t.dim, bg: t.background })),
    )
    .when(Boolean(item.project), (el) =>
      el.child(
        smallChip(t, item.project, {
          color: t.accent,
          bg: `${t.accent}18`,
          border: `${t.accent}44`,
        }),
      ),
    )
    .when(Boolean(item.beadId), (el) => el.child(renderBeadChip(t, item, ov)))
    .when(budget.turns > 0 || budget.hasRun, (el) =>
      el.child(
        smallChip(t, `turn ${budget.turns}`, {
          id: `ov-budget-turns-${item.address}`,
          color: budget.turnsLevel !== "ok" ? budgetToneColor(t, budget.turnsLevel) : t.dim,
          bg: budget.turnsLevel !== "ok" ? `${budgetToneColor(t, budget.turnsLevel)}18` : t.background,
          border: budget.turnsLevel !== "ok" ? `${budgetToneColor(t, budget.turnsLevel)}55` : t.border,
          tooltip: budget.tooltip,
        }),
      ),
    )
    .when(Boolean(budget.runtimeLabel), (el) =>
      el.child(
        smallChip(t, budget.runtimeLabel, {
          id: `ov-budget-runtime-${item.address}`,
          color: budget.runtimeLevel !== "ok" ? budgetToneColor(t, budget.runtimeLevel) : t.dim,
          bg: budget.runtimeLevel !== "ok" ? `${budgetToneColor(t, budget.runtimeLevel)}18` : t.background,
          border: budget.runtimeLevel !== "ok" ? `${budgetToneColor(t, budget.runtimeLevel)}55` : t.border,
          tooltip: budget.tooltip,
        }),
      ),
    )
    .when(Boolean(budget.hopsLabel), (el) =>
      el.child(
        smallChip(t, `hops ${budget.hopsLabel}`, {
          id: `ov-budget-hops-${item.address}`,
          color: budget.hopsLevel !== "ok" ? budgetToneColor(t, budget.hopsLevel) : t.dim,
          bg: budget.hopsLevel !== "ok" ? `${budgetToneColor(t, budget.hopsLevel)}18` : t.background,
          border: budget.hopsLevel !== "ok" ? `${budgetToneColor(t, budget.hopsLevel)}55` : t.border,
          tooltip: budget.tooltip,
        }),
      ),
    )
    .when(budget.level !== "ok" && !isBudgetDismissed, (el) =>
      el.child(
        smallChip(t, budget.suggestionLabel, {
          id: `ov-budget-suggest-${item.address}`,
          color: budgetTone,
          bg: `${budgetTone}22`,
          border: `${budgetTone}66`,
          tooltip: `${budget.tooltip} -- click to ${budget.primarySuggestion === "compact" ? "queue /compact" : "request handoff"}`,
          onClick: (_e, evCx) => triggerBudget(evCx, budget.primarySuggestion),
        }),
      ),
    )
    .when(budget.level !== "ok" && isBudgetDismissed && Boolean(budgetSentKind), (el) =>
      el.child(
        smallChip(t, budgetSentKind === "compact" ? "Sent /compact" : "Sent handoff", {
          id: `ov-budget-sent-${item.address}`,
          color: t.done,
          bg: `${t.done}1E`,
          border: `${t.done}55`,
          tooltip: `Dispatched ${budgetSentKind === "compact" ? "/compact" : "handoff request"} to ${item.displayName || item.address}`,
        }),
      ),
    );
}

function resolveModeDisplay(sum, loading, t) {
  const modeLabel = sum
    ? (sum.mode === "llm" ? "LLM" : "Heuristic")
    : (loading ? "Summarizing..." : "Pending");
  const modeTooltip = sum
    ? (sum.mode === "llm"
      ? "Summarized by configured LLM model from recent conversation turns"
      : "Extracted locally from raw transcript without an LLM call (configure [summary] in Config for LLM mode)")
    : (loading
      ? "Generating summary for this live session"
      : "Waiting for initial summary");
  const modeColor = sum?.mode === "llm" ? t.accent : t.muted;
  return { modeLabel, modeTooltip, modeColor };
}

export function renderOverviewRow(
  t,
  item,
  { loading = false, view = null, state = null, isSelected = false, filteredItems = [], selectedItems = [] } = {},
) {
  const ov = view?.overview || null;
  const budget = item.budget || computeAgentBudget(item, { state });
  const budgetTone = budgetToneColor(t, budget.level);
  const st = item.status;
  const stColor = st?.color || t.dim;
  const isUrgentNow = st?.key === "blocked" || st?.key === "working" || st?.key === "subagents";
  const sum = item.summary || null;
  const taskRaw = String(sum?.task || "").trim();
  const doneRaw = String(sum?.done || "").trim();
  const nowRaw = String(sum?.now || "").trim();
  const inlineSummary = taskRaw && nowRaw
    ? `${taskRaw} \u2014 ${nowRaw}`
    : (nowRaw || taskRaw || "(no summary yet)");
  const summaryTooltipParts = [
    taskRaw ? `Task: ${taskRaw}` : "",
    doneRaw ? `Done: ${doneRaw}` : "",
    nowRaw ? `Now: ${nowRaw}` : "",
    item.cwd || "",
  ].filter(Boolean);

  const { modeLabel, modeTooltip, modeColor } = resolveModeDisplay(sum, loading, t);
  const ageText = formatRelativeAge(sum?.updated_at);
  const cardError = String(sum?.error || sum?.llm_error || "").trim();
  const shortRole = shortRoleLabel(item.role, { compact: true });
  const journalChip = renderOverviewJournalChip(t, item, ov);
  const { onClick, onRightClick } = buildOverviewItemHandlers(item, { view, state, filteredItems, selectedItems });

  const isStopping = Boolean(view?.overview?.stopBusyAddrs?.has(item.address));
  return h_flex()
    .id(`ov-summary-card-${item.address}`)
    .w_full()
    .min_w(0)
    .px(10)
    .py(5)
    .gap(7)
    .items_center()
    .rounded(7)
    .border_1()
    .border_color(isSelected ? t.accent : (st?.key === "blocked" ? `${t.blocked}66` : t.border))
    .bg(isSelected ? `${t.accent}22` : t.surface)
    .when(isStopping, (el) => el.opacity(0.55))
    .tooltip("Ctrl/Cmd-click to select, Shift-click for range, right-click for actions")
    .on_mouse_down("right", onRightClick)
    .on_click(onClick)
    .when(isSelected, (el) => el.child(renderSelectionBadge(t, item, true)))
    .child(div().size(7).flex_none().rounded(4).bg(stColor))
    .child(smallChip(t, st?.shortLabel || st?.label || "Idle", { color: stColor, bg: `${stColor}22`, border: "" }))
    .child(
      h_flex()
        .w(210)
        .flex_none()
        .min_w(0)
        .gap(5)
        .items_center()
        .child(
          div()
            .flex_1()
            .min_w(0)
            .truncate()
            .text_size(12)
            .font_semibold()
            .text_color(t.foreground)
            .child(item.displayName || item.where || item.address),
        )
        .when(Boolean(item.machine), (el) =>
          el.child(smallChip(t, item.machine, { color: t.muted, bg: t.raised })),
        )
        .when(Boolean(shortRole), (el) =>
          el.child(smallChip(t, shortRole, { color: t.dim, bg: t.background })),
        ),
    )
    .when(Boolean(item.beadId), (el) => el.child(renderBeadChip(t, item, ov)))
    .child(
      div()
        .flex_1()
        .min_w(0)
        .truncate()
        .text_size(11.5)
        .text_color(isUrgentNow && nowRaw ? stColor : ((taskRaw || nowRaw) ? t.foreground : t.dim))
        .when(summaryTooltipParts.length > 0, (el) => el.tooltip(summaryTooltipParts.join("\n")))
        .child(inlineSummary),
    )
    .when(Boolean(cardError), (el) =>
      el.child(
        div()
          .id(`ov-summary-card-err-${item.address}`)
          .max_w(160)
          .flex_none()
          .truncate()
          .text_size(10)
          .text_color(t.blocked)
          .tooltip(cardError)
          .child(truncateText(cardError, 28)),
      ),
    )
    .when(budget.hasData, (el) =>
      el.child(
        smallChip(
          t,
          budget.level !== "ok"
            ? [budget.compactText, budget.shortSuggestion].filter(Boolean).join(" \u00b7 ")
            : budget.compactText,
          {
            id: `ov-budget-${item.address}`,
            color: budget.level !== "ok" ? budgetTone : t.dim,
            bg: budget.level !== "ok" ? `${budgetTone}1E` : t.background,
            border: budget.level !== "ok" ? `${budgetTone}55` : t.border,
            tooltip: budget.tooltip,
          },
        ),
      ),
    )
    .when(Boolean(journalChip), (el) => el.child(journalChip))
    .child(
      smallChip(t, modeLabel, {
        id: `ov-summary-mode-${item.address}`,
        color: modeColor,
        bg: `${modeColor}1A`,
        border: "",
        tooltip: modeTooltip,
      }),
    )
    .when(Boolean(sum?.cached), (el) =>
      el.child(
        smallChip(t, "Cached", {
          id: `ov-summary-cached-${item.address}`,
          color: t.muted,
          bg: t.raised,
          border: t.border,
          tooltip: "Reused cached summary because the session log has not changed (click Force to regenerate)",
        }),
      ),
    )
    .when(Boolean(ageText), (el) =>
      el.child(div().flex_none().text_size(10).text_color(t.dim).child(ageText)),
    )
    .child(renderCardActionButtons(t, item, st, view, { compact: true }));
}

export function renderOverviewCard(
  t,
  item,
  { loading = false, view = null, state = null, isSelected = false, filteredItems = [], selectedItems = [] } = {},
) {
  const st = item.status;
  const stColor = st?.color || t.dim;
  const isUrgentNow = st?.key === "blocked" || st?.key === "working" || st?.key === "subagents";
  const sum = item.summary || null;

  const taskText = String(sum?.task || "").trim() || "(no summary yet)";
  const doneText = String(sum?.done || "").trim() || "-";
  const nowText = String(sum?.now || "").trim() || "-";

  const { modeLabel, modeTooltip, modeColor } = resolveModeDisplay(sum, loading, t);
  const ageText = formatRelativeAge(sum?.updated_at);
  const cardError = String(sum?.error || sum?.llm_error || "").trim();
  const whereText = item.where && item.where !== item.machine ? item.where : item.machine;
  const footerPath = [whereText, item.cwd].filter(Boolean).join(" \u00b7 ");
  const journalChip = renderOverviewJournalChip(t, item, view?.overview || null);
  const metaRow = renderOverviewCardMeta(t, item, view, state);
  const { onClick, onRightClick } = buildOverviewItemHandlers(item, { view, state, filteredItems, selectedItems });

  const isStopping = Boolean(view?.overview?.stopBusyAddrs?.has(item.address));
  return v_flex()
    .id(`ov-summary-card-${item.address}`)
    .flex_1().min_w(0).p(11).gap(7).rounded(9)
    .border_1().border_color(isSelected ? t.accent : (st?.key === "blocked" ? `${t.blocked}66` : t.border))
    .bg(isSelected ? `${t.accent}22` : t.surface)
    .when(isStopping, (el) => el.opacity(0.55))
    .tooltip("Ctrl/Cmd-click to select, Shift-click for range, right-click for actions")
    .on_mouse_down("right", onRightClick)
    .on_click(onClick)
    .child(
      v_flex()
        .w_full().min_w(0).gap(5)
        .child(renderOverviewCardHeader(t, item, st, stColor, view, isSelected))
        .when(Boolean(metaRow), (el) => el.child(metaRow)),
    )
    .child(
      v_flex()
        .flex_1().min_w(0).gap(4).p(8).rounded(6).bg(t.background).border_1().border_color(t.border)
        .child(summaryLine(t, "Task:", taskText, sum?.task ? t.foreground : t.dim))
        .child(summaryLine(t, "Done:", doneText, sum?.done ? t.muted : t.dim))
        .child(summaryLine(t, "Now:", nowText, isUrgentNow && sum?.now ? stColor : (sum?.now ? t.foreground : t.dim))),
    )
    .child(
      h_flex()
        .w_full().min_w(0).gap(6).items_center()
        .child(div().flex_1().min_w(0).truncate().text_size(10.5).text_color(t.dim).child(footerPath || item.address))
        .when(Boolean(journalChip), (el) => el.child(journalChip))
        .child(
          smallChip(t, modeLabel, {
            id: `ov-summary-mode-${item.address}`,
            color: modeColor, bg: `${modeColor}1A`, border: "", tooltip: modeTooltip,
          }),
        )
        .when(Boolean(sum?.cached), (el) =>
          el.child(
            smallChip(t, "Cached", {
              id: `ov-summary-cached-${item.address}`,
              color: t.muted, bg: t.raised, border: t.border,
              tooltip: "Reused cached summary because the session log has not changed (click Force to regenerate)",
            }),
          ),
        )
        .when(Boolean(ageText), (el) => el.child(div().flex_none().text_size(10.5).text_color(t.dim).child(ageText))),
    )
    .when(Boolean(cardError), (el) =>
      el.child(
        div()
          .id(`ov-summary-card-err-${item.address}`)
          .text_size(10.5)
          .text_color(t.blocked)
          .child(cardError),
      ),
    );
}
