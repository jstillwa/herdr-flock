// Keyboard navigation handler (j/k, 1-9, a, r, s, enter, f, escape) for Inbox Attention Queue.

import { openOverlay, run } from "herdr";
import { getBusySet } from "../ui.js";
import {
  focusAgentInRoom,
  getIdentityContext,
  isMachineOffline,
  machineDisplayLabel,
  resolveSelectedAttentionItem,
} from "../helpers.js";
import { handleWebhookDecision } from "./outside_webhooks.js";
import { selectQuestion, selectQuestionOption, submitQuestionAnswer } from "./ask_me.js";
import { sendPromptKey, togglePromptReplyTarget } from "./prompt_card.js";
import { retryLaunchFailure } from "../overlays/shell.js";
import {
  openRequestChanges,
  toggleReviewDiff,
  triggerCleanStalledRun,
  triggerRetryFailedMessage,
  triggerReviewApprove,
} from "./bead_alerts.js";
import { triggerInterruptAndDeliver } from "./stalled_queue_card.js";
import { approveProposalAction, rejectProposalAction } from "./copilot_cards.js";

export function isAnyInboxInputFocused(ib) {
  if (!ib) return false;
  return Boolean(
    ib.msgSearchFocused ||
    ib.composerFocused ||
    ib.replyFocused ||
    ib.promptReplyFocused ||
    ib.multiCustomFocused ||
    ib.requestChangesFocused,
  );
}

function handleNumericShortcut(view, evCx, item, num, state) {
  const ib = view.inbox;
  if (item.kind === "question") {
    const opts = Array.isArray(item.question?.options) ? item.question.options : [];
    if (num - 1 >= opts.length) return false;
    selectQuestionOption(ib, item.question, num - 1);
    evCx.notify();
    return true;
  }
  if (item.kind === "prompt") {
    const pItem = item.promptItem;
    const detailEntry = ib.promptDetailsByAddr?.[pItem.address];
    const structured = detailEntry?.data;
    const structuredQs = Array.isArray(structured?.questions) ? structured.questions : [];
    if (structuredQs.length > 0) {
      let targetQi = Number.isInteger(structured?.current_tab) ? structured.current_tab : 0;
      if (targetQi < 0 || targetQi >= structuredQs.length) targetQi = 0;
      const sq = structuredQs[targetQi];
      const sqOpts = Array.isArray(sq?.options) ? sq.options : [];
      if (num - 1 >= sqOpts.length) return false;
      if (!ib.promptSelectionsByAddr) ib.promptSelectionsByAddr = {};
      if (!ib.promptSelectionsByAddr[pItem.address]) ib.promptSelectionsByAddr[pItem.address] = {};
      const byQ = ib.promptSelectionsByAddr[pItem.address];
      const prev = byQ[targetQi] || {};
      if (sq.multiSelect) {
        const nextSet = new Set(Array.isArray(prev.optionIndices) ? prev.optionIndices : []);
        if (nextSet.has(num - 1)) nextSet.delete(num - 1);
        else nextSet.add(num - 1);
        byQ[targetQi] = { ...prev, optionIndices: Array.from(nextSet).sort((a, b) => a - b) };
      } else {
        byQ[targetQi] = { optionIndex: num - 1, useCustom: false, customText: prev.customText || "" };
      }
      evCx.notify();
      return true;
    }
    const opts = Array.isArray(pItem?.prompt?.options) ? pItem.prompt.options : [];
    if (num - 1 >= opts.length) return false;
    sendPromptKey(view, evCx, pItem, String(num), `Selected prompt option ${num}: ${opts[num - 1]}`);
    return true;
  }
  void state;
  return false;
}

function handleAcceptShortcut(view, evCx, item, state, connectedMachines, data, openBeadDetail) {
  const ib = view.inbox;
  if (item.kind === "prompt") {
    const pItem = item.promptItem;
    const machineDown = isMachineOffline(pItem.machine, connectedMachines);
    if (machineDown) return true;
    sendPromptKey(view, evCx, pItem, "enter", "Allowed / submitted prompt (Enter)");
    return true;
  }
  if (item.kind === "question") {
    submitQuestionAnswer(view, evCx, item.question);
    return true;
  }
  if (item.kind === "webhook") {
    const ev = item.event;
    const whLabel = ev.webhook_name || ev.webhook_slug || "Webhook";
    handleWebhookDecision(view, evCx, state, ev, true, whLabel);
    return true;
  }
  if (item.kind === "review_bead") {
    triggerReviewApprove(view, evCx, state, connectedMachines, item.bead, item.run);
    return true;
  }
  if (item.kind === "failed_message") {
    const m = item.message;
    const toName = data.resolvePartyName(m.to_addr, m.to_agent);
    triggerRetryFailedMessage(view, evCx, state, m, toName);
    return true;
  }
  if (item.kind === "launch_failure") {
    const f = item.launchFailure;
    retryLaunchFailure(view, evCx, f, {
      focusRoom: false,
      onBusyChange: (busy) => {
        const set = getBusySet(ib, "askBusyKeys");
        if (set) {
          if (busy) set.add(`launch:${f.id}`);
          else set.delete(`launch:${f.id}`);
        }
      },
      onSuccess: () => { ib.askStatus = `Retried launch${f.agent ? ` for ${f.agent}` : ""}`; },
    });
    return true;
  }
  if (item.kind === "stalled_agent_queue") {
    triggerInterruptAndDeliver(view, evCx, state, item);
    return true;
  }
  if (item.kind === "stalled_run") {
    const r = item.run;
    const idCtx = getIdentityContext(state);
    const isUnresolved = r.identity_state === "unresolved";
    openOverlay({
      mod: "team",
      kind: "dialog",
      width: 580,
      height: 740,
      props: {
        role: "overlay",
        overlayKind: "spawn-agent",
        beadId: r.bead_id || "",
        agentSlug: r.agent,
        machine: isUnresolved ? undefined : machineDisplayLabel(r.machine, idCtx),
        repo: r.repo || undefined,
      },
    });
    return true;
  }
  if (item.kind === "copilot_repo_knowledge") {
    approveProposalAction(view, evCx, state, item.proposal);
    return true;
  }
  if (item.kind === "needs_you_bead" && item.beadId) {
    openBeadDetail(item.beadId);
    return true;
  }
  return false;
}

function handleSecondaryShortcut(view, evCx, item, state, data, openBeadDetail) {
  const ib = view.inbox;
  if (item.kind === "webhook") {
    const ev = item.event;
    const whLabel = ev.webhook_name || ev.webhook_slug || "Webhook";
    handleWebhookDecision(view, evCx, state, ev, false, whLabel);
    return true;
  }
  if (item.kind === "review_bead") {
    openRequestChanges(ib, item.beadId);
    evCx.notify();
    return true;
  }
  if (item.kind === "prompt") {
    togglePromptReplyTarget(ib, item.promptItem, state);
    if (ib.promptTargetAddr && ib.promptReplyInput) ib.promptReplyInput.focus();
    evCx.notify();
    return true;
  }
  if (item.kind === "question") {
    selectQuestion(ib, item.question.id);
    if (ib.replyInput) ib.replyInput.focus();
    evCx.notify();
    return true;
  }
  if (item.kind === "stalled_run") {
    if (item.run?.worktree_kept) {
      triggerCleanStalledRun(view, evCx, item.run);
    } else if (item.beadId) {
      openBeadDetail(item.beadId);
    }
    return true;
  }
  if (item.kind === "failed_message") {
    const m = item.message;
    const toName = data.resolvePartyName(m.to_addr, m.to_agent);
    triggerRetryFailedMessage(view, evCx, state, m, toName);
    return true;
  }
  if (item.kind === "launch_failure") {
    const f = item.launchFailure;
    retryLaunchFailure(view, evCx, f, {
      focusRoom: false,
      onBusyChange: (busy) => {
        const set = getBusySet(ib, "askBusyKeys");
        if (set) {
          if (busy) set.add(`launch:${f.id}`);
          else set.delete(`launch:${f.id}`);
        }
      },
      onSuccess: () => { ib.askStatus = `Retried launch${f.agent ? ` for ${f.agent}` : ""}`; },
    });
    return true;
  }
  if (item.kind === "copilot_repo_knowledge") {
    rejectProposalAction(view, evCx, state, item.proposal, "rejected");
    return true;
  }
  if (item.kind === "needs_you_bead" && item.beadId) {
    openBeadDetail(item.beadId);
    return true;
  }
  return false;
}

function handleEnterShortcut(view, evCx, item, state, data, openBeadDetail, resolveTerminalReadTarget) {
  if (item.kind === "prompt" && item.promptItem?.address) {
    focusAgentInRoom(item.promptItem.address, evCx);
    return true;
  }
  if (item.kind === "review_bead") {
    if (item.run?.worktree) {
      toggleReviewDiff(view, evCx, item.bead, item.run);
    } else if (item.beadId) {
      openBeadDetail(item.beadId);
    }
    return true;
  }
  const termsLookup = data?.termsByCanonical || data?.termsLookup || data?.allTerms || null;
  if (item.kind === "stalled_run" || item.kind === "stalled_agent_queue") {
    const readTarget = resolveTerminalReadTarget(item, state, termsLookup, data);
    if (readTarget) {
      run("terminal.peek", { terminal: readTarget });
      return true;
    }
  }
  if (item.beadId) {
    openBeadDetail(item.beadId);
    return true;
  }
  const fallbackTarget = resolveTerminalReadTarget(item, state, termsLookup, data);
  if (fallbackTarget) {
    run("terminal.peek", { terminal: fallbackTarget });
    return true;
  }
  return false;
}

export function handleInboxKeyDown(view, evCx, e, {
  state,
  connectedMachines,
  visibleItems,
  scrollIndexByKey,
  data,
  openBeadDetail,
  isFocusModeEnabled,
  setFocusModeEnabled,
  snoozeAttentionItem,
  unsnoozeAttentionItem,
  resolveTerminalReadTarget,
}) {
  const ib = view.inbox;
  if (!e) return;
  const mods = e.modifiers || {};
  if (mods.control || mods.alt || mods.platform || mods.meta || mods.function) return;
  const rawKey = String(e.key || e.keystroke || "").toLowerCase();
  if (!rawKey) return;

  if (isAnyInboxInputFocused(ib)) {
    if (rawKey === "escape") {
      ib.msgSearchInput?.blur?.();
      ib.composerInput?.blur?.();
      ib.replyInput?.blur?.();
      ib.promptReplyInput?.blur?.();
      ib.multiCustomInput?.blur?.();
      ib.requestChangesInput?.blur?.();
      ib.queueHandle?.focus?.();
      evCx.stop_propagation();
      evCx.notify();
    }
    return;
  }

  if (rawKey === "f") {
    setFocusModeEnabled(ib, !isFocusModeEnabled(ib));
    evCx.stop_propagation();
    evCx.notify();
    return;
  }

  if (rawKey === "escape") {
    let handled = false;
    if (ib.requestChangesBeadId) {
      ib.requestChangesBeadId = "";
      handled = true;
    } else if (ib.promptTargetAddr) {
      ib.promptTargetAddr = "";
      handled = true;
    } else if (isFocusModeEnabled(ib)) {
      setFocusModeEnabled(ib, false);
      handled = true;
    }
    if (handled) {
      evCx.stop_propagation();
      evCx.notify();
    }
    return;
  }

  const list = Array.isArray(visibleItems) ? visibleItems : [];
  if (list.length === 0) return;

  const { item: currentItem, index: currentIdx } = resolveSelectedAttentionItem(
    list,
    ib.selectedAttentionKey,
    ib.lastSelectedIdx,
  );

  if (rawKey === "j" || rawKey === "down" || rawKey === "arrowdown") {
    const nextIdx = Math.min(list.length - 1, Math.max(0, currentIdx) + 1);
    const nextItem = list[nextIdx];
    ib.selectedAttentionKey = nextItem.key;
    ib.lastSelectedIdx = nextIdx;
    const scrollIdx = scrollIndexByKey?.get?.(nextItem.key) ?? nextIdx;
    ib.queueScroll?.scroll_to_item?.(scrollIdx);
    evCx.stop_propagation();
    evCx.notify();
    return;
  }

  if (rawKey === "k" || rawKey === "up" || rawKey === "arrowup") {
    const nextIdx = Math.max(0, Math.max(0, currentIdx) - 1);
    const nextItem = list[nextIdx];
    ib.selectedAttentionKey = nextItem.key;
    ib.lastSelectedIdx = nextIdx;
    const scrollIdx = scrollIndexByKey?.get?.(nextItem.key) ?? nextIdx;
    ib.queueScroll?.scroll_to_item?.(scrollIdx);
    evCx.stop_propagation();
    evCx.notify();
    return;
  }

  if (!currentItem) return;

  if (/^[1-9]$/.test(rawKey)) {
    if (handleNumericShortcut(view, evCx, currentItem, Number(rawKey), state)) {
      evCx.stop_propagation();
    }
    return;
  }

  if (rawKey === "s") {
    if (ib.showSnoozed) unsnoozeAttentionItem(view, evCx, currentItem);
    else snoozeAttentionItem(view, evCx, currentItem, list);
    evCx.stop_propagation();
    return;
  }

  if (rawKey === "a") {
    if (handleAcceptShortcut(view, evCx, currentItem, state, connectedMachines, data, openBeadDetail)) {
      evCx.stop_propagation();
    }
    return;
  }

  if (rawKey === "r") {
    if (handleSecondaryShortcut(view, evCx, currentItem, state, data, openBeadDetail)) {
      evCx.stop_propagation();
    }
    return;
  }

  if (rawKey === "enter" || rawKey === "return") {
    if (handleEnterShortcut(view, evCx, currentItem, state, data, openBeadDetail, resolveTerminalReadTarget)) {
      evCx.stop_propagation();
    }
  }
}
