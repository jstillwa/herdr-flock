// Room Send/Steer composer renderer and submission logic.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex, Input } from "gpui-base";
import { agents, checking, focused, machines, terminals } from "herdr";
import { resolveFleetIndexes } from "../helpers/fleet_indexes.js";
import {
  budgetToneColor,
  computeAgentBudget,
  iconPath,
  isShepherdTerminal,
  summonShepherd,
  isShepherdBusy,
  isMachineOffline,
  isCanonicalTerminal,
  sendBudgetSuggestion,
} from "../helpers.js";
import { btn, createAsyncHydrator, projectOptimisticState, runOptimisticSend } from "../ui.js";
import { buildTeamSendArgs } from "../../client_contracts.js";
import { getRoomContext, getActiveProjectFilter } from "./context.js";
import {
  collectQueuedMessagesForContext,
  renderQueuedStrip,
  resolveCanonicalTerminalKey,
} from "./queued_strip.js";

function ensureComposerBuckets(view) {
  if (!view.composerDraftsByAddr) view.composerDraftsByAddr = {};
  if (!view.composerSendingAddrs) view.composerSendingAddrs = new Set();
  if (!(view.composerSendingRefs instanceof Map)) view.composerSendingRefs = new Map();
  if (!view.budgetDismissedByKey) view.budgetDismissedByKey = {};
  if (!view._composerInputHydrator) {
    view._composerInputHydrator = createAsyncHydrator(
      (targetKey, text) => `${targetKey}\0${text}`,
      (targetKey, text) => {
        if ((view.composerLastTerminalKey || "__none__") !== targetKey) return;
        if ((view.composerText || "") !== text) return;
        if (view.composerInput && view.composerInput.value() !== text) {
          view.composerInput.set_value(text);
        }
      },
    );
  }
}

function updateComposerSendingState(view) {
  const activeKey = view.composerLastTerminalKey || view.composerLastTerminalAddr;
  view.sending = Boolean(activeKey && view.composerSendingAddrs.has(activeKey));
}

function acquireComposerSendLock(view, targetKey) {
  ensureComposerBuckets(view);
  const lockRef = { key: targetKey, released: false };
  if (targetKey) {
    let bucket = view.composerSendingRefs.get(targetKey);
    if (!bucket) {
      bucket = new Set();
      view.composerSendingRefs.set(targetKey, bucket);
    }
    bucket.add(lockRef);
    view.composerSendingAddrs.add(targetKey);
  }
  updateComposerSendingState(view);
  return {
    currentKey() {
      return lockRef.key;
    },
    release() {
      if (lockRef.released) return;
      lockRef.released = true;
      const curKey = lockRef.key;
      if (curKey) {
        const bucket = view.composerSendingRefs.get(curKey);
        if (bucket) {
          bucket.delete(lockRef);
          if (bucket.size === 0) {
            view.composerSendingRefs.delete(curKey);
            view.composerSendingAddrs.delete(curKey);
          }
        } else {
          view.composerSendingAddrs.delete(curKey);
        }
      }
      updateComposerSendingState(view);
    },
  };
}

function migrateComposerSendLocks(view, prevKey, nextKey) {
  if (!prevKey || !nextKey || prevKey === nextKey) return;
  const prevBucket = view.composerSendingRefs.get(prevKey);
  if (prevBucket && prevBucket.size > 0) {
    let nextBucket = view.composerSendingRefs.get(nextKey);
    if (!nextBucket) {
      nextBucket = new Set();
      view.composerSendingRefs.set(nextKey, nextBucket);
    }
    for (const ref of prevBucket) {
      ref.key = nextKey;
      nextBucket.add(ref);
    }
    view.composerSendingRefs.delete(prevKey);
  }
  if (view.composerSendingAddrs.has(prevKey)) {
    view.composerSendingAddrs.delete(prevKey);
    view.composerSendingAddrs.add(nextKey);
  }
}

function syncComposerTargetState(view, addr, targetKey, { isRender = false, cx = null } = {}) {
  const prevAddr = view.composerLastTerminalAddr;
  const prevKey = view.composerLastTerminalKey ?? prevAddr;
  if (prevKey !== null && prevKey !== undefined && prevKey !== targetKey) {
    if (prevAddr === addr && addr && prevKey && targetKey) {
      if (!(targetKey in view.composerDraftsByAddr)) {
        view.composerDraftsByAddr[targetKey] = view.composerText || view.composerDraftsByAddr[prevKey] || "";
      }
      delete view.composerDraftsByAddr[prevKey];
      migrateComposerSendLocks(view, prevKey, targetKey);
      if (view.composerQueueBusyAddrs && view.composerQueueBusyAddrs.has(prevKey)) {
        view.composerQueueBusyAddrs.delete(prevKey);
        view.composerQueueBusyAddrs.add(targetKey);
      }
      view.composerLastTerminalKey = targetKey;
      view.composerLastTerminalAddr = addr;
      return;
    }
    if (prevKey) view.composerDraftsByAddr[prevKey] = view.composerText || "";
    const nextDraft = targetKey ? (view.composerDraftsByAddr[targetKey] || "") : "";
    view.composerText = nextDraft;
    if (isRender) {
      view.composerStatus = "";
      view.composerError = "";
      view.composerCanSwitchSteer = false;
    }
    view.composerLastTerminalKey = targetKey;
    view.composerLastTerminalAddr = addr;
    view._composerInputHydrator.clear();
    if (view.composerInput && view.composerInput.value() !== nextDraft) {
      if (isRender) {
        view._composerInputHydrator(cx, targetKey || "__none__", nextDraft);
      } else {
        view.composerInput.set_value(nextDraft);
      }
    }
    return;
  }

  view.composerLastTerminalKey = targetKey;
  view.composerLastTerminalAddr = addr;
  if (targetKey) {
    if (prevKey === null || prevKey === undefined) {
      if (view.composerText && !(targetKey in view.composerDraftsByAddr)) {
        view.composerDraftsByAddr[targetKey] = view.composerText;
      } else if (targetKey in view.composerDraftsByAddr) {
        view.composerText = view.composerDraftsByAddr[targetKey] || "";
        if (view.composerInput && view.composerInput.value() !== view.composerText) {
          if (isRender) view._composerInputHydrator(cx, targetKey, view.composerText);
          else view.composerInput.set_value(view.composerText);
        }
      } else {
        view.composerDraftsByAddr[targetKey] = view.composerText || "";
      }
    } else {
      view.composerDraftsByAddr[targetKey] = view.composerText || "";
    }
  }
}

function isDeliveryErrorMessage(msg) {
  const text = String(msg || "").trim();
  if (!text) return false;
  return !/offline|unreachable|no target terminal|unresolved|timed out|timeout|econnrefused|network|cancel|delete/i.test(
    text,
  );
}

export function submitRoomComposer(view, cx, state) {
  if (checking()) return;
  ensureComposerBuckets(view);
  const ctx = getRoomContext(state, view);
  const addr = ctx?.address || "";
  const targetKey = resolveCanonicalTerminalKey(ctx, state);
  syncComposerTargetState(view, addr, targetKey, { isRender: false });

  if (targetKey && view.composerSendingAddrs.has(targetKey)) return;
  const rawDraft = view.composerText || "";
  const msg = rawDraft.trim();
  if (!msg) return;

  if (!addr) {
    view.composerError = "No target terminal selected";
    view.composerStatus = "";
    view.composerCanSwitchSteer = false;
    cx.notify();
    return;
  }
  if (!state.hubOnline) {
    view.composerError = "team-hub is offline -- wait for reconnect before sending";
    view.composerStatus = "";
    view.composerCanSwitchSteer = false;
    cx.notify();
    return;
  }
  if (isMachineOffline(ctx.machine, machines())) {
    view.composerError = `Machine ${ctx.machine} is offline`;
    view.composerStatus = "";
    view.composerCanSwitchSteer = false;
    cx.notify();
    return;
  }

  const mode = view.sendMode === "steer" ? "steer" : "send";
  const beadId = ctx.beadId || "";
  const runId = ctx.run?.id || "";
  const targetName = ctx.displayName || addr;
  let sendLock = null;
  const isStillOnTarget = () => {
    const effKey = sendLock ? sendLock.currentKey() : targetKey;
    return (
      view.composerLastTerminalKey === effKey ||
      (!isCanonicalTerminal(effKey) && view.composerLastTerminalAddr === addr)
    );
  };

  const started = runOptimisticSend(view, cx, {
    toAddr: targetKey,
    toAgent: ctx.agentSlug || "",
    project: ctx.project || "",
    kind: "request",
    mode,
    beadId,
    runId,
    body: msg,
    detachOnBgHost: true,
    onOptimisticApplied: () => {
      sendLock = acquireComposerSendLock(view, targetKey);
      if ((view.composerDraftsByAddr[targetKey] || "").trim() === msg) {
        delete view.composerDraftsByAddr[targetKey];
      }
      if ((view.composerText || "").trim() === msg) {
        view.composerText = "";
        if (view.composerInput && view.composerInput.value() !== "") {
          view.composerInput.set_value("");
        }
      }
      view.composerError = "";
      view.composerStatus = "";
      view.composerCanSwitchSteer = false;
    },
    mutate: async () => {
      const args = buildTeamSendArgs({ to: addr, body: msg, mode, kind: "request", from: "human", beadId, runId });
      const res = await view.client.runTeamCli(args);
      if (!res?.ok) {
        const err = new Error(res?.error || "Send failed");
        err.data = res?.data;
        throw err;
      }
      return res;
    },
    onSuccess: async ({ result, sleepOpts }) => {
      sendLock?.release();
      if (isStillOnTarget()) {
        view.composerError = "";
        view.composerCanSwitchSteer = false;
        if (result.data?.queued) {
          view.composerStatus = `Queued for ${targetName} (delivers automatically when idle)`;
        } else if (mode === "steer") {
          view.composerStatus = `Steered ${targetName}`;
        } else {
          view.composerStatus = `Sent to ${targetName}`;
        }
      }
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
    onRollback: (_err, errMsg) => {
      const effKey = sendLock ? sendLock.currentKey() : targetKey;
      sendLock?.release();
      if (isStillOnTarget()) {
        if (!(view.composerText || "").trim()) {
          view.composerText = rawDraft;
          view.composerDraftsByAddr[effKey] = rawDraft;
          if (view.composerInput && view.composerInput.value() !== rawDraft) {
            view.composerInput.set_value(rawDraft);
          }
        }
        view.composerError = errMsg;
        view.composerStatus = "";
        view.composerCanSwitchSteer = mode === "send" && isDeliveryErrorMessage(errMsg);
      } else if (!(view.composerDraftsByAddr[effKey] || "").trim()) {
        view.composerDraftsByAddr[effKey] = rawDraft;
      }
    },
    notifyOnError: (errMsg) => (isStillOnTarget()
      ? null
      : { title: `Send failed (${targetName})`, body: errMsg, level: "error" }),
  });
  if (!started) {
    sendLock?.release();
    updateComposerSendingState(view);
  }
}

function renderComposerModePill(view, t, mode, id, value, label) {
  const active = mode === value;
  return div()
    .id(id)
    .px(9)
    .py(4)
    .rounded(5)
    .text_size(11)
    .font_medium()
    .tooltip(value === "steer" ? "Inject steering message immediately into the active turn" : "Send message when agent is idle (queues FIFO if busy)")
    .cursor_pointer()
    .when(active, (el) => el.bg(t.selected).text_color(t.foreground))
    .when(!active, (el) => el.text_color(t.muted).hover((s) => s.text_color(t.foreground)))
    .on_click((_e, evCx) => {
      view.sendMode = value;
      if (value === "steer" && view.composerError && view.composerError.includes("Steer")) {
        view.composerError = "";
        view.composerCanSwitchSteer = false;
      }
      evCx.notify();
    })
    .child(label);
}

function renderComposerShepherdBar(view, t, shepherdBusy, activeProject) {
  const starterChip = (id, label, workflow, project = "") =>
    div()
      .id(id)
      .px(8)
      .py(3)
      .flex_none()
      .rounded(5)
      .border_1()
      .border_color(t.border)
      .bg(t.surface)
      .text_size(10.5)
      .font_medium()
      .text_color(shepherdBusy ? t.dim : t.foreground)
      .tooltip(`Ask Shepherd: ${label}`)
      .when(!shepherdBusy, (el) =>
        el
          .cursor_pointer()
          .hover((s) => s.bg(t.hover).border_color(t.accent))
          .on_click((_e, evCx) => summonShepherd(view, evCx, { workflow, project })),
      )
      .child(label);

  return h_flex()
    .id("rm-shepherd-starters")
    .flex_none()
    .gap(6)
    .items_center()
    .child(div().text_size(10.5).font_semibold().text_color(t.dim).child("/grill-me"))
    .child(starterChip("rm-shepherd-start-team", "Design a Team", "team"))
    .child(starterChip("rm-shepherd-start-agent", "Design Agent / Temp", "agent"))
    .child(
      starterChip(
        "rm-shepherd-start-beads",
        activeProject ? `Plan & Add Beads (${activeProject})` : "Plan & Add Beads",
        "beads",
        activeProject,
      ),
    );
}

function renderComposerBudgetBanner(view, t, state, ctx, addr, targetKey, budget, budgetDismissToken, isSending) {
  const budgetTone = budgetToneColor(t, budget.level);
  const triggerBudgetAction = (evCx, kind) => {
    if (checking() || !ctx || isSending) return;
    const prevDismiss = targetKey ? view.budgetDismissedByKey[targetKey] : undefined;
    const targetName = ctx.displayName || addr;
    let sendLock = null;
    sendBudgetSuggestion(view, evCx, state, { ...ctx, canonicalAddress: targetKey }, kind, {
      detachOnBgHost: true,
      onStart: () => {
        sendLock = acquireComposerSendLock(view, targetKey);
        if (targetKey) {
          view.budgetDismissedByKey[targetKey] = budgetDismissToken;
        }
        view.composerError = "";
        view.composerStatus = kind === "compact"
          ? `Sent /compact to ${targetName}`
          : `Requested handoff from ${targetName}`;
      },
      onResult: (res) => {
        const effKey = sendLock ? sendLock.currentKey() : targetKey;
        const stillOnTarget =
          view.composerLastTerminalKey === effKey ||
          (!isCanonicalTerminal(effKey) && view.composerLastTerminalAddr === addr);
        if (!res.ok && targetKey && view.budgetDismissedByKey[targetKey] === budgetDismissToken) {
          if (prevDismiss === undefined) delete view.budgetDismissedByKey[targetKey];
          else view.budgetDismissedByKey[targetKey] = prevDismiss;
        }
        if (stillOnTarget) {
          if (res.ok) {
            view.composerStatus = res.status;
            view.composerError = "";
          } else {
            view.composerError = res.error;
            view.composerStatus = "";
          }
        }
      },
      onFinally: () => {
        sendLock?.release();
      },
    });
  };

  return h_flex()
    .id("room-budget-banner")
    .flex_none()
    .px(8)
    .py(4)
    .gap(6)
    .items_center()
    .rounded(6)
    .bg(`${budgetTone}16`)
    .border_1()
    .border_color(`${budgetTone}55`)
    .child(svg(iconPath("alert")).size(12).flex_none().text_color(budgetTone))
    .child(
      div()
        .flex_1()
        .min_w(0)
        .truncate()
        .text_size(11)
        .text_color(budgetTone)
        .tooltip(budget.tooltip)
        .child(`Budget radar: ${budget.reasons.join(", ")} \u2014 ${budget.suggestionLabel.toLowerCase()}`),
    )
    .child(
      btn(t, "room-budget-compact", "Send /compact", {
        primary: budget.primarySuggestion === "compact",
        disabled: isSending,
        px: 7,
        py: 2,
        textSize: 10,
        tooltip: "Queue /compact via team send to compress context for this agent",
        onClick: (_e, evCx) => triggerBudgetAction(evCx, "compact"),
      }),
    )
    .child(
      btn(t, "room-budget-handoff", "Request handoff", {
        primary: budget.primarySuggestion === "handoff",
        disabled: isSending,
        px: 7,
        py: 2,
        textSize: 10,
        tooltip: "Send a handoff request asking this agent to save state and wrap up cleanly",
        onClick: (_e, evCx) => triggerBudgetAction(evCx, "handoff"),
      }),
    )
    .child(
      btn(t, "room-budget-dismiss", "Dismiss", {
        px: 6,
        py: 2,
        textSize: 10,
        tooltip: "Dismiss this budget threshold suggestion for the current level",
        onClick: (_e, evCx) => {
          if (checking()) return;
          if (targetKey) view.budgetDismissedByKey[targetKey] = budgetDismissToken;
          evCx.notify();
        },
      }),
    );
}

function renderComposerErrorRow(view, t, showSwitchToSteer) {
  return h_flex()
    .id("room-composer-error")
    .px(8)
    .py(4)
    .gap(8)
    .items_center()
    .rounded(6)
    .bg(t.blocked + "18")
    .border_1()
    .border_color(t.blocked + "50")
    .child(svg(iconPath("alert")).size(12).flex_none().text_color(t.blocked))
    .child(div().flex_1().min_w(0).truncate().text_size(11).text_color(t.blocked).child(view.composerError))
    .when(showSwitchToSteer, (inner) =>
      inner.child(
        div()
          .id("room-composer-switch-steer")
          .px(7)
          .py(2)
          .flex_none()
          .rounded(5)
          .bg(t.raised)
          .border_1()
          .border_color(t.border)
          .text_size(10.5)
          .font_medium()
          .text_color(t.foreground)
          .tooltip("Switch send mode to Steer")
          .cursor_pointer()
          .hover((s) => s.bg(t.hover))
          .on_click((_e, evCx) => {
            view.sendMode = "steer";
            view.composerError = "";
            view.composerCanSwitchSteer = false;
            evCx.notify();
          })
          .child("Switch to Steer"),
      ),
    );
}

function renderComposerInputRow(view, t, state, mode, modeHintText, modeHintColor, addr, targetChipLabel, canSend, offline, isSending) {
  return h_flex()
    .gap(8)
    .items_center()
    .child(
      h_flex()
        .id("room-composer-mode")
        .p(2)
        .gap(2)
        .flex_none()
        .rounded(7)
        .bg(t.background)
        .border_1()
        .border_color(t.border)
        .child(renderComposerModePill(view, t, mode, "room-mode-send", "send", "Send"))
        .child(renderComposerModePill(view, t, mode, "room-mode-steer", "steer", "Steer")),
    )
    .child(div().id("room-composer-mode-hint").flex_none().text_size(10.5).text_color(modeHintColor).child(modeHintText))
    .child(
      div()
        .id("room-composer-target")
        .flex_none()
        .px(7)
        .py(3)
        .rounded(5)
        .bg(t.raised)
        .border_1()
        .border_color(addr ? `${t.accent}55` : t.border)
        .text_size(10.5)
        .font_medium()
        .text_color(addr ? t.foreground : t.dim)
        .tooltip(addr ? `Draft target: ${targetChipLabel} (${addr})` : "No target terminal selected")
        .child(addr ? `to: ${targetChipLabel}` : "to: none"),
    )
    .child(
      div()
        .id("room-composer-input-wrap")
        .flex_1()
        .min_w(0)
        .h(32)
        .px(10)
        .flex()
        .items_center()
        .rounded(8)
        .border_1()
        .border_color(view.composerFocused ? t.accent : t.input)
        .bg(t.background)
        .child(Input.new(view.composerInput).flex_1().min_w(0).text_size(12.5).text_color(t.foreground)),
    )
    .child(
      h_flex()
        .id("room-composer-submit")
        .h(32)
        .px(12)
        .gap(6)
        .flex_none()
        .items_center()
        .rounded(8)
        .border_1()
        .border_color(isSending ? t.working : t.surface)
        .bg(canSend ? t.solid : t.raised)
        .text_color(canSend ? t.solid_foreground : (isSending ? t.foreground : t.dim))
        .text_size(12)
        .font_medium()
        .tooltip(canSend ? (mode === "steer" ? "Inject steering message immediately into the active turn" : "Send message when agent is idle (queues FIFO if busy)") : (offline ? "Target offline or unreachable" : "Enter a message to send"))
        .when(!canSend, (el) => el.opacity(isSending ? 0.85 : 0.5))
        .when(canSend, (el) =>
          el.cursor_pointer().hover((s) => s.opacity(0.9)).on_click((_e, evCx) => submitRoomComposer(view, evCx, state)),
        )
        .child(
          svg(iconPath(isSending ? "spinner" : "send"))
            .size(12)
            .flex_none()
            .text_color(isSending ? t.working : (canSend ? t.solid_foreground : t.dim))
            .when(isSending, (s) => s.spin(900)),
        )
        .child(isSending ? "Sending..." : (mode === "steer" ? "Steer" : "Send")),
    );
}
export function renderRoomComposer(view, cx, t, rawState) {
  const state = projectOptimisticState(view?.client, rawState);
  ensureComposerBuckets(view);
  const liveAgents = agents() || [];
  const allTerms = terminals() || [];
  const focusedInfo = focused();
  const fleetIndexes = resolveFleetIndexes(view, state, liveAgents, allTerms, focusedInfo);
  const ctx = getRoomContext(state, view, { liveAgents, allTerms, focusedInfo, fleetIndexes });
  const isShepherd = Boolean(ctx && isShepherdTerminal(ctx));
  const shepherdBusy = isShepherdBusy(view);
  const activeProject = getActiveProjectFilter();
  const addr = ctx?.address || "";
  const targetKey = resolveCanonicalTerminalKey(ctx, state);
  syncComposerTargetState(view, addr, targetKey, { isRender: true, cx });

  const machineDown = ctx ? isMachineOffline(ctx.machine, machines()) : false;
  const offline = !state.hubOnline || !addr || machineDown;
  const mode = view.sendMode === "steer" ? "steer" : "send";
  const isSending = Boolean(targetKey && view.composerSendingAddrs.has(targetKey));
  view.sending = isSending;
  const canSend = !offline && !isSending && Boolean((view.composerText || "").trim());
  const targetChipLabel = ctx?.displayName || addr || "none";
  const queuedMsgs = collectQueuedMessagesForContext(state, ctx, allTerms);
  const visibleQueued = queuedMsgs.slice(0, 5);
  const isWorkingOrBlocked = ctx?.oscStatus === "working" || ctx?.oscStatus === "blocked";
  const modeHintText = mode === "steer"
    ? "Sends immediately"
    : (isWorkingOrBlocked ? "Queues FIFO (delivers when idle)" : "Delivers now (queues if busy)");
  const modeHintColor = mode === "send" && isWorkingOrBlocked ? t.working : t.dim;

  const hasExtraRows = isShepherd || visibleQueued.length > 0 || Boolean(view.composerError) || Boolean(view.composerStatus);
  const budget = ctx && !isShepherd ? (ctx.budget || computeAgentBudget(ctx, { state })) : null;
  const budgetDismissToken = budget ? `${budget.level}:${budget.primarySuggestion || ""}` : "";
  const showBudgetBanner = Boolean(
    budget &&
    budget.level !== "ok" &&
    addr &&
    !machineDown &&
    state.hubOnline &&
    view.budgetDismissedByKey?.[targetKey] !== budgetDismissToken,
  );
  const showSwitchToSteer =
    mode === "send" &&
    !offline &&
    view.composerCanSwitchSteer !== false &&
    isDeliveryErrorMessage(view.composerError);

  return v_flex()
    .id("team-room-composer")
    .size_full()
    .px(12)
    .py(isShepherd || visibleQueued.length > 0 || showBudgetBanner ? 5 : 8)
    .gap(isShepherd || visibleQueued.length > 0 || showBudgetBanner ? 5 : 6)
    .overflow_y_scrollbar()
    .when(!hasExtraRows && !showBudgetBanner, (el) => el.justify_center())
    .bg(t.chrome)
    .border_t(1)
    .border_color(t.border)
    .when(showBudgetBanner, (el) =>
      el.child(renderComposerBudgetBanner(view, t, state, ctx, addr, targetKey, budget, budgetDismissToken, isSending)),
    )
    .when(isShepherd, (el) => el.child(renderComposerShepherdBar(view, t, shepherdBusy, activeProject)))
    .when(visibleQueued.length > 0, (el) => el.child(renderQueuedStrip(view, t, state, ctx, queuedMsgs, visibleQueued)))
    .when(Boolean(view.composerError), (el) => el.child(renderComposerErrorRow(view, t, showSwitchToSteer)))
    .when(Boolean(view.composerStatus), (el) =>
      el.child(
        h_flex()
          .id("room-composer-status")
          .px(8)
          .py(4)
          .gap(6)
          .items_center()
          .rounded(6)
          .bg(t.done + "18")
          .border_1()
          .border_color(t.done + "50")
          .child(svg(iconPath("check")).size(12).flex_none().text_color(t.done))
          .child(div().flex_1().min_w(0).truncate().text_size(11).text_color(t.done).child(view.composerStatus)),
      ),
    )
    .child(renderComposerInputRow(view, t, state, mode, modeHintText, modeHintColor, addr, targetChipLabel, canSend, offline, isSending));
}
