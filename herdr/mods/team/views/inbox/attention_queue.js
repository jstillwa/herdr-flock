// Ranked Attention Queue toolbar, snooze state, Focus mode layout, and item wrapper.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { run, shared, setShared } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { btn, pill } from "../ui.js";
import { ATTENTION_FILTERS, formatPriority, priorityColor } from "../helpers.js";
import { renderAttentionEscalationControls } from "./attention_controls.js";
import { renderOutsideWebhooks } from "./outside_webhooks.js";
import { renderOpenQuestionCards } from "./ask_me.js";
import { renderBlockedPromptCards } from "./prompt_card.js";
import {
  renderFailedMessageCards,
  renderLaunchFailureCards,
  renderStalledRunCards,
  renderNeedsYouBeadCards,
  renderReviewBeadCards,
  renderChainEscalationCards,
} from "./bead_alerts.js";
import {
  renderStandaloneTriageCard,
  renderRuleProposalCard,
  renderRepoKnowledgeProposalCard,
} from "./copilot_cards.js";
import { renderMemoryUpkeepCard } from "./memory_upkeep_card.js";
import { renderStalledAgentQueueCard } from "./stalled_queue_card.js";
import {
  resolveTerminalReadTarget,
  scheduleLoadItemEvidence,
  renderTerminalTailEvidence,
  kindBadgeMeta,
  itemActorLabel,
  itemLabelSummary,
  itemMachineLabel,
  itemInlinePreview,
} from "./attention_evidence.js";
import { handleInboxKeyDown as handleQueueKeyDown, isAnyInboxInputFocused } from "./queue_keys.js";

export { isAnyInboxInputFocused, scheduleLoadItemEvidence };

const SNOOZE_DURATION_MS = 15 * 60 * 1000;

export function getSnoozedAttentionMap(ib) {
  const fromShared = shared(SHARED_KEYS.SNOOZED_ATTENTION);
  const base = fromShared && typeof fromShared === "object" && !Array.isArray(fromShared) ? fromShared : {};
  const local = ib?.snoozedUntilByKey && typeof ib.snoozedUntilByKey === "object" ? ib.snoozedUntilByKey : {};
  return { ...local, ...base };
}

function writeSnoozedAttentionMap(ib, nextMap) {
  if (ib) ib.snoozedUntilByKey = nextMap;
  setShared(SHARED_KEYS.SNOOZED_ATTENTION, nextMap);
}

export function isFocusModeEnabled(ib = null) {
  const s = shared(SHARED_KEYS.FOCUS_MODE);
  if (typeof s === "boolean") return s;
  return Boolean(ib?.focusMode);
}

export function setFocusModeEnabled(ib, enabled) {
  const next = Boolean(enabled);
  if (ib) ib.focusMode = next;
  setShared(SHARED_KEYS.FOCUS_MODE, next);
}

export function snoozeAttentionItem(view, evCx, item, visibleItems = [], durationMs = SNOOZE_DURATION_MS) {
  if (!item?.key) return;
  const ib = view.inbox;
  const curMap = getSnoozedAttentionMap(ib);
  const nextMap = { ...curMap, [item.key]: Date.now() + durationMs };
  writeSnoozedAttentionMap(ib, nextMap);

  const idx = Array.isArray(visibleItems) ? visibleItems.findIndex((it) => it?.key === item.key) : -1;
  if (idx >= 0 && visibleItems.length > 1) {
    const nextItem = visibleItems[idx + 1] || visibleItems[idx - 1];
    ib.selectedAttentionKey = nextItem?.key || "";
  } else {
    ib.selectedAttentionKey = "";
  }
  ib.askStatus = `Snoozed ${itemLabelSummary(item)} for 15m`;
  ib.askError = "";
  if (evCx && typeof evCx.notify === "function") evCx.notify();
}

export function unsnoozeAttentionItem(view, evCx, item) {
  if (!item?.key) return;
  const ib = view.inbox;
  const curMap = getSnoozedAttentionMap(ib);
  const nextMap = { ...curMap };
  delete nextMap[item.key];
  writeSnoozedAttentionMap(ib, nextMap);
  ib.askStatus = `Restored ${itemLabelSummary(item)} from snooze`;
  ib.askError = "";
  if (evCx && typeof evCx.notify === "function") evCx.notify();
}

export function clearAllSnoozedAttention(view, evCx) {
  const ib = view.inbox;
  writeSnoozedAttentionMap(ib, {});
  ib.showSnoozed = false;
  ib.askStatus = "Cleared all snoozed items";
  if (evCx && typeof evCx.notify === "function") evCx.notify();
}

export function renderQueueFilterBar(view, t, {
  rankedAll,
  rankedFleet = [],
  visibleItems,
  snoozedItems,
  activeFilter,
  showSnoozed,
}) {
  const ib = view.inbox;
  const countsByCat = { all: rankedAll.length, decide: 0, review: 0, broken: 0, fleet: rankedFleet.length };
  for (const it of rankedAll) {
    if (it.category && countsByCat[it.category] !== undefined) {
      countsByCat[it.category] += 1;
    }
  }

  return h_flex()
    .id("inbox-queue-filter-bar")
    .flex_none()
    .flex_wrap()
    .px(10)
    .py(7)
    .gap(5)
    .items_center()
    .border_b(1)
    .border_color(t.border)
    .children(
      ATTENTION_FILTERS.map((f) => {
        const cnt = countsByCat[f.id] || 0;
        const label = cnt > 0 ? `${f.label} (${cnt})` : f.label;
        const tooltip = f.id === "fleet"
          ? "Inspect agent-owned reviews, failures, and stalled runs (excluded from Needs Human badge)"
          : (f.id === "all"
            ? "Show all items that require human operator attention"
            : `Filter Needs Human queue: ${f.label}`);
        return pill(
          t,
          `inbox-queue-filter-${f.id}`,
          label,
          !showSnoozed && activeFilter === f.id,
          (_e, evCx) => {
            ib.queueFilter = f.id;
            ib.showSnoozed = false;
            ib.queueLimit = DEFAULT_QUEUE_LIMIT;
            ib.queueHandle?.focus?.();
            evCx.notify();
          },
          {
            px: 7,
            py: 3,
            textSize: 10.5,
            tooltip,
          },
        );
      }),
    )
    .when(snoozedItems.length > 0, (el) =>
      el.child(
        pill(
          t,
          "inbox-queue-snoozed-toggle",
          `Snoozed (${snoozedItems.length})`,
          Boolean(showSnoozed),
          (_e, evCx) => {
            ib.showSnoozed = !ib.showSnoozed;
            ib.queueLimit = DEFAULT_QUEUE_LIMIT;
            ib.queueHandle?.focus?.();
            evCx.notify();
          },
          {
            px: 7,
            py: 3,
            textSize: 10.5,
            tooltip: showSnoozed ? "Return to active attention queue" : "View snoozed items",
          },
        ),
      ),
    )
    .when(Boolean(showSnoozed) && snoozedItems.length > 0, (el) =>
      el.child(
        btn(t, "inbox-queue-clear-snoozed", "Wake all", {
          px: 6,
          py: 3,
          textSize: 10,
          tooltip: "Restore all snoozed items back into the active queue",
          onClick: (_e, evCx) => clearAllSnoozedAttention(view, evCx),
        }),
      ),
    )
    .children(renderAttentionEscalationControls(view, t))
    .child(div().flex_1())
    .child(
      div()
        .id("inbox-queue-key-hint")
        .text_size(10)
        .text_color(t.dim)
        .child(`${visibleItems.length} shown | j/k 1-9 a r s`),
    );
}

export const DEFAULT_QUEUE_LIMIT = 15;

export function renderQueuePager(t, ib, shownCount, totalCount, hiddenCount, queueLimit) {
  return h_flex()
    .id("inbox-queue-pager")
    .flex_none()
    .px(9)
    .py(6)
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
            ? `Showing top ${shownCount} of ${totalCount} attention items (${hiddenCount} more)`
            : `Showing all ${totalCount} attention items`,
        ),
    )
    .when(hiddenCount > 0, (el) =>
      el.child(
        btn(t, "inbox-queue-show-more", `Show +${DEFAULT_QUEUE_LIMIT} more (${hiddenCount} left)`, {
          px: 8,
          py: 3,
          textSize: 10.5,
          tooltip: `Load ${DEFAULT_QUEUE_LIMIT} more attention items`,
          onClick: (_e, evCx) => {
            ib.queueLimit = queueLimit + DEFAULT_QUEUE_LIMIT;
            evCx.notify();
          },
        }),
      ),
    )
    .when(queueLimit > DEFAULT_QUEUE_LIMIT, (el) =>
      el.child(
        btn(t, "inbox-queue-reset-limit", `Top ${DEFAULT_QUEUE_LIMIT}`, {
          px: 8,
          py: 3,
          textSize: 10.5,
          tooltip: `Collapse visible attention items back to top ${DEFAULT_QUEUE_LIMIT}`,
          onClick: (_e, evCx) => {
            ib.queueLimit = DEFAULT_QUEUE_LIMIT;
            evCx.notify();
          },
        }),
      ),
    );
}

function renderSingleItemCoreCard(view, cx, t, state, connectedMachines, item, data, openBeadDetail) {
  if (item.kind === "question") {
    return renderOpenQuestionCards(view, t, state, [item.question], openBeadDetail, data)[0];
  }
  if (item.kind === "prompt") {
    return renderBlockedPromptCards(view, cx, t, connectedMachines, [item.promptItem], openBeadDetail)[0];
  }
  if (item.kind === "failed_message") {
    return renderFailedMessageCards(view, t, state, [item.message], {
      resolvePartyName: data.resolvePartyName,
      openBeadDetail,
    })[0];
  }
  if (item.kind === "launch_failure") {
    return renderLaunchFailureCards(view, t, state, [item.launchFailure], openBeadDetail)[0];
  }
  if (item.kind === "stalled_run") {
    const triageMap = item.triageProposal ? { [item.run.id]: item.triageProposal } : null;
    return renderStalledRunCards(view, t, state, connectedMachines, [item.run], data.beadsById, triageMap, {
      allTerms: data.allTerms,
      termsLookup: data.termsLookup,
    })[0];
  }
  if (item.kind === "stalled_agent_queue") {
    return renderStalledAgentQueueCard(view, t, state, connectedMachines, item, openBeadDetail, {
      allTerms: data.allTerms,
      termsLookup: data.termsLookup,
    });
  }
  if (item.kind === "copilot_triage") {
    return renderStandaloneTriageCard(view, t, state, item.proposal, openBeadDetail);
  }
  if (item.kind === "copilot_rule") {
    return renderRuleProposalCard(view, t, state, item.proposal, openBeadDetail);
  }
  if (item.kind === "copilot_memory_upkeep") {
    return renderMemoryUpkeepCard(view, t, state, item.proposal);
  }
  if (item.kind === "copilot_repo_knowledge") {
    return renderRepoKnowledgeProposalCard(view, t, state, item.proposal, openBeadDetail);
  }
  if (item.kind === "chain_escalation") {
    return renderChainEscalationCards(view, t, state, [item.chainRun], openBeadDetail)[0];
  }
  if (item.kind === "needs_you_bead") {
    return renderNeedsYouBeadCards(t, [item.bead], openBeadDetail, data.assignmentsByBead, view, {
      state,
      allTerms: data.allTerms,
      termsLookup: data.termsLookup,
    })[0];
  }
  if (item.kind === "review_bead") {
    return renderReviewBeadCards(
      view,
      t,
      state,
      connectedMachines,
      [item.bead],
      data.latestRunsByBead,
      openBeadDetail,
      data.assignmentsByBead,
      {
        allTerms: data.allTerms,
        termsByCanonical: data.termsByCanonical,
        runsByTerminal: data.runsByTerminal,
        profilesBySlug: data.profilesBySlug,
        latestHandoffsByBead: data.latestHandoffsByBead,
        latestMqByBead: data.latestMqByBead,
      },
    )[0];
  }
  return null;
}

export function renderRankedQueueItem(view, cx, t, state, connectedMachines, item, idx, {
  selected,
  isSnoozed,
  visibleItems,
  data,
  openBeadDetail,
}) {
  const ib = view.inbox;
  const pNum = item.priorityNum ?? 2;
  const pCol = priorityColor(t, pNum);
  const coreCard = renderSingleItemCoreCard(view, cx, t, state, connectedMachines, item, data, openBeadDetail);
  const tailVisible = selected || Boolean(ib.expandedEvidenceKeys?.has?.(item.key));
  const tailEl = tailVisible ? renderTerminalTailEvidence(t, item, ib, view) : null;
  const termsLookup = data?.termsByCanonical || data?.termsLookup || data?.allTerms || null;
  const readTarget = resolveTerminalReadTarget(item, state, termsLookup, data);
  const canTail = Boolean(readTarget);
  const showHeaderPeek = Boolean(
    readTarget && item.kind !== "prompt" && item.kind !== "stalled_run" && item.kind !== "question",
  );

  return v_flex()
    .id(`inbox-queue-item-${idx}`)
    .flex_none()
    .p(selected ? 6 : 0)
    .gap(5)
    .rounded(9)
    .when(selected, (el) => el.border_1().border_color(t.accent).bg(t.accent + "0E"))
    .on_mouse_down("left", (_e, evCx) => {
      ib.selectedAttentionKey = item.key;
      ib.lastSelectedIdx = idx;
      ib.queueHandle?.focus?.();
      evCx.notify();
    })
    .child(
      h_flex()
        .px(selected ? 4 : 6)
        .pt(selected ? 2 : 4)
        .gap(5)
        .items_center()
        .child(
          div()
            .text_size(10.5)
            .font_semibold()
            .text_color(selected ? t.accent : t.dim)
            .child(selected ? `> #${idx + 1}` : `#${idx + 1}`),
        )
        .child(
          div()
            .px(5)
            .py(1)
            .rounded(4)
            .bg(pCol + "20")
            .text_size(9.5)
            .font_semibold()
            .text_color(pCol)
            .child(formatPriority(pNum)),
        )
        .when(Boolean(item.ageLabel), (el) =>
          el.child(div().text_size(10).text_color(t.dim).child(item.ageLabel)),
        )
        .when((item.dependentCount || 0) > 0, (el) =>
          el.child(
            div()
              .px(5)
              .py(1)
              .rounded(4)
              .bg(t.working + "22")
              .text_size(9.5)
              .font_semibold()
              .text_color(t.working)
              .child(`blocks ${item.dependentCount}`),
          ),
        )
        .child(div().flex_1())
        .when(showHeaderPeek, (el) =>
          el.child(
            btn(t, `inbox-queue-peek-${idx}`, "Peek", {
              px: 6,
              py: 2,
              textSize: 9.5,
              stopMouseDown: true,
              tooltip: "Peek at recent terminal output",
              onClick: () => run("terminal.peek", { terminal: readTarget }),
            }),
          ),
        )
        .when(canTail, (el) =>
          el.child(
            btn(t, `inbox-queue-tail-${idx}`, tailEl ? "Hide Tail" : "Tail", {
              px: 6,
              py: 2,
              textSize: 9.5,
              stopMouseDown: true,
              tooltip: "Read last 12 lines of terminal output inline",
              onClick: (_e, evCx) => {
                if (!(ib.expandedEvidenceKeys instanceof Set)) ib.expandedEvidenceKeys = new Set();
                if (tailEl) {
                  ib.expandedEvidenceKeys.delete(item.key);
                  delete ib.evidenceByKey[item.key];
                  evCx.notify();
                  return;
                }
                ib.selectedAttentionKey = item.key;
                ib.lastSelectedIdx = idx;
                ib.expandedEvidenceKeys.add(item.key);
                scheduleLoadItemEvidence(view, evCx, item, state, { force: true, termsLookup, data });
                evCx.notify();
              },
            }),
          ),
        )
        .child(
          btn(t, `inbox-queue-snooze-${idx}`, isSnoozed ? "Wake" : "Snooze", {
            px: 6,
            py: 2,
            textSize: 9.5,
            stopMouseDown: true,
            tooltip: isSnoozed ? "Restore item from snooze (s)" : "Snooze item for 15 minutes (s)",
            onClick: (_e, evCx) => {
              if (isSnoozed) unsnoozeAttentionItem(view, evCx, item);
              else snoozeAttentionItem(view, evCx, item, visibleItems);
            },
          }),
        ),
    )
    .when(Boolean(coreCard), (el) => el.child(coreCard))
    .when(Boolean(tailEl), (el) => el.child(tailEl));
}

export function renderFocusQueueRow(view, t, state, item, idx, { selected, assignmentsByBead = null }) {
  const ib = view.inbox;
  const badge = kindBadgeMeta(t, item);
  const pNum = item.priorityNum ?? 2;
  const pCol = priorityColor(t, pNum);
  const actor = itemActorLabel(item, state, assignmentsByBead);
  const mach = itemMachineLabel(item, state, assignmentsByBead);
  const preview = itemInlinePreview(item, ib);

  return h_flex()
    .id(`inbox-focus-row-${idx}`)
    .flex_none()
    .px(9)
    .py(7)
    .gap(6)
    .items_center()
    .rounded(7)
    .border_1()
    .border_color(selected ? t.accent : t.border)
    .bg(selected ? t.selected : t.surface)
    .cursor_pointer()
    .hover((s) => s.bg(t.hover))
    .tooltip(`Select item #${idx + 1}: ${actor}`)
    .on_click((_e, evCx) => {
      ib.selectedAttentionKey = item.key;
      ib.lastSelectedIdx = idx;
      ib.queueHandle?.focus?.();
      evCx.notify();
    })
    .child(div().w(12).flex_none().text_size(11).font_semibold().text_color(selected ? t.accent : t.dim).child(selected ? ">" : " "))
    .child(
      div()
        .flex_none()
        .px(4)
        .py(1)
        .rounded(4)
        .bg(pCol + "22")
        .text_size(9.5)
        .font_semibold()
        .text_color(pCol)
        .child(formatPriority(pNum)),
    )
    .child(
      div()
        .flex_none()
        .px(5)
        .py(1)
        .rounded(4)
        .bg(badge.color + "22")
        .text_size(9.5)
        .font_semibold()
        .text_color(badge.color)
        .child(badge.label),
    )
    .child(div().flex_none().max_w(130).truncate().text_size(11.5).font_semibold().text_color(t.foreground).child(actor))
    .when(Boolean(mach), (el) =>
      el.child(div().flex_none().text_size(10).text_color(t.muted).child(mach)),
    )
    .when(Boolean(item.ageLabel), (el) =>
      el.child(div().flex_none().text_size(10).text_color(t.dim).child(item.ageLabel)),
    )
    .when((item.dependentCount || 0) > 0, (el) =>
      el.child(
        div()
          .flex_none()
          .px(4)
          .py(1)
          .rounded(4)
          .bg(t.working + "20")
          .text_size(9.5)
          .font_semibold()
          .text_color(t.working)
          .child(`+${item.dependentCount} dep`),
      ),
    )
    .when(Boolean(preview), (el) =>
      el.child(div().flex_1().min_w(0).truncate().text_size(10.5).text_color(t.muted).child(`| ${preview}`)),
    );
}

function focusEmptyStateMessage(isSnoozed, activeFilter) {
  if (isSnoozed) return "No snoozed items.";
  if (activeFilter === "fleet") return "No fleet or agent alerts right now.";
  return "All clear - nothing needs human attention in this filter.";
}

export function renderFocusModePanes(view, cx, t, state, connectedMachines, {
  rankedAll,
  rankedFleet = [],
  visibleItems,
  snoozedItems,
  selectedItem,
  selectedIdx,
  data,
  openBeadDetail,
}) {
  const ib = view.inbox;
  const isSnoozed = Boolean(ib.showSnoozed);
  const activeFilter = ib.queueFilter || "all";
  let detailBody = null;
  if (selectedItem) {
    if (selectedItem.kind === "webhook") {
      detailBody = renderOutsideWebhooks(view, t, state, [selectedItem.event]);
    } else {
      detailBody = renderRankedQueueItem(view, cx, t, state, connectedMachines, selectedItem, selectedIdx, {
        selected: true,
        isSnoozed,
        visibleItems,
        data,
        openBeadDetail,
      });
    }
  }

  return h_flex()
    .id("inbox-focus-panes")
    .flex_1()
    .min_h(0)
    .min_w(0)
    .p(12)
    .gap(12)
    .child(
      v_flex()
        .id("inbox-focus-list-pane")
        .flex_1()
        .min_w(0)
        .h_full()
        .min_h(0)
        .rounded(9)
        .border_1()
        .border_color(t.border)
        .bg(t.chrome)
        .child(
          renderQueueFilterBar(view, t, {
            rankedAll,
            rankedFleet,
            visibleItems,
            snoozedItems,
            activeFilter,
            showSnoozed: isSnoozed,
          }),
        )
        .child(
          v_flex()
            .id("inbox-focus-list-scroll")
            .flex_1()
            .min_h(0)
            .p(8)
            .gap(5)
            .overflow_y_scrollbar()
            .when(Boolean(ib.queueScroll), (el) => el.track_scroll(ib.queueScroll))
            .when(visibleItems.length === 0, (el) =>
              el.child(
                div()
                  .id("inbox-focus-empty")
                  .p(14)
                  .rounded(8)
                  .bg(t.surface)
                  .border_1()
                  .border_color(t.border)
                  .text_size(12)
                  .text_color(t.dim)
                  .child(focusEmptyStateMessage(isSnoozed, activeFilter)),
              ),
            )
            .children(
              visibleItems.map((item, idx) =>
                renderFocusQueueRow(view, t, state, item, idx, {
                  selected: Boolean(selectedItem && selectedItem.key === item.key),
                  assignmentsByBead: data.assignmentsByBead,
                }),
              ),
            ),
        ),
    )
    .child(
      v_flex()
        .id("inbox-focus-detail-pane")
        .flex_1()
        .min_w(0)
        .h_full()
        .min_h(0)
        .rounded(9)
        .border_1()
        .border_color(t.border)
        .bg(t.chrome)
        .child(
          h_flex()
            .flex_none()
            .px(12)
            .py(9)
            .justify_between()
            .items_center()
            .border_b(1)
            .border_color(t.border)
            .child(
              div()
                .text_size(12.5)
                .font_semibold()
                .child(selectedItem ? `Focus: ${itemLabelSummary(selectedItem)}` : "Focus: No item selected"),
            )
            .child(
              div()
                .text_size(10.5)
                .text_color(t.dim)
                .child(visibleItems.length > 0 ? `${selectedIdx + 1} / ${visibleItems.length}` : "0 / 0"),
            ),
        )
        .child(
          v_flex()
            .id("inbox-focus-detail-scroll")
            .flex_1()
            .min_h(0)
            .p(10)
            .gap(8)
            .overflow_y_scrollbar()
            .when(Boolean(detailBody), (el) => el.child(detailBody))
            .when(!detailBody, (el) =>
              el.child(
                v_flex()
                  .p(16)
                  .gap(8)
                  .rounded(8)
                  .bg(t.surface)
                  .border_1()
                  .border_color(t.border)
                  .child(div().text_size(12.5).font_semibold().text_color(t.foreground).child("Queue clear"))
                  .child(
                    div()
                      .text_size(11.5)
                      .text_color(t.muted)
                      .child("Select an item or press f to return to Split Inbox."),
                  )
                  .child(
                    h_flex().gap(6).child(
                      btn(t, "inbox-focus-exit-empty", "Exit Focus (f)", {
                        px: 9,
                        py: 4,
                        textSize: 11,
                        tooltip: "Return to Split Inbox view (f)",
                        onClick: (_e, evCx) => {
                          setFocusModeEnabled(ib, false);
                          evCx.notify();
                        },
                      }),
                    ),
                  ),
              ),
            ),
        )
        .child(
          h_flex()
            .id("inbox-focus-shortcuts-bar")
            .flex_none()
            .px(12)
            .py(7)
            .gap(10)
            .items_center()
            .border_t(1)
            .border_color(t.border)
            .bg(t.surface)
            .text_size(10.5)
            .text_color(t.muted)
            .child("j/k move")
            .child("1-9 option")
            .child("a accept/approve")
            .child("r reject/reply/changes")
            .child("s snooze")
            .child("enter open")
            .child("f split"),
        ),
    );
}

export function handleInboxKeyDown(view, evCx, e, ctx) {
  return handleQueueKeyDown(view, evCx, e, {
    ...ctx,
    isFocusModeEnabled,
    setFocusModeEnabled,
    snoozeAttentionItem,
    unsnoozeAttentionItem,
    resolveTerminalReadTarget,
  });
}
