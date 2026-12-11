// Queued-messages collection and strip UI for Room composer.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking, terminals } from "herdr";
import { clearPendingOverlay, commitOverlayInState } from "../../client_optimistic.js";
import { btn, bumpDataVersion, hasPendingOverlay, runOptimistic } from "../ui.js";
import {
  truncateText,
  getIdentityContext,
  isCanonicalTerminal,
  normalizeTerminalAddress,
  buildLocalQueueContext,
  resolveLocalQueuedTarget,
  deliverQueuedMessage,
} from "../helpers.js";

export function collectQueuedMessagesForContext(state, ctx) {
  if (!ctx?.address && !ctx?.canonicalAddress) return [];
  const idCtx = getIdentityContext(state);
  let ctxCanonical = isCanonicalTerminal(ctx?.canonicalAddress) ? ctx.canonicalAddress : "";
  if (!ctxCanonical && ctx?.address) {
    if (isCanonicalTerminal(ctx.address)) {
      ctxCanonical = ctx.address;
    } else if (idCtx) {
      const norm = normalizeTerminalAddress(ctx.address, idCtx);
      if (norm.ok && isCanonicalTerminal(norm.canonical)) {
        ctxCanonical = norm.canonical;
      }
    }
  }
  if (!ctxCanonical) return [];

  return (state?.messages || [])
    .filter((m) => {
      if (!m || m.identity_state === "unresolved") return false;
      if (m.status !== "queued" && m.status !== "delivering") return false;
      const toAddr = String(m.to_addr || "").trim();
      return Boolean(toAddr && toAddr === ctxCanonical);
    })
    .sort((a, b) => String(a.created_at || "").localeCompare(String(b.created_at || "")));
}

function ensureQueueBusySets(view) {
  if (!view.composerQueueBusyIds) view.composerQueueBusyIds = new Set();
  if (!view.composerQueueBusyAddrs) view.composerQueueBusyAddrs = new Set();
  if (!view.composerQueueActionById) view.composerQueueActionById = {};
}

export function resolveCanonicalTerminalKey(addrOrCtx, state) {
  if (!addrOrCtx) return "";
  const canonical = typeof addrOrCtx === "object" ? String(addrOrCtx.canonicalAddress || "").trim() : "";
  if (isCanonicalTerminal(canonical)) return canonical;
  const raw = typeof addrOrCtx === "object" ? String(addrOrCtx.address || "").trim() : String(addrOrCtx).trim();
  if (!raw) return "";
  if (isCanonicalTerminal(raw)) return raw;
  const idCtx = getIdentityContext(state);
  if (idCtx) {
    const norm = normalizeTerminalAddress(raw, idCtx);
    if (norm.ok && isCanonicalTerminal(norm.canonical)) return norm.canonical;
  }
  return raw;
}

function isSameComposerTarget(view, targetKey, targetAddr) {
  if (view.composerLastTerminalKey) {
    if (view.composerLastTerminalKey === targetKey) return true;
    return !isCanonicalTerminal(targetKey) && view.composerLastTerminalAddr === targetAddr;
  }
  return view.composerLastTerminalAddr === targetAddr;
}

function clearStripRowBusy(view, msgId, targetKey) {
  view.composerQueueBusyIds.delete(msgId);
  if (view.composerQueueActionById) delete view.composerQueueActionById[msgId];
  if (targetKey) view.composerQueueBusyAddrs.delete(targetKey);
  view.composerQueueBusyId = view.composerQueueBusyIds.size > 0
    ? Array.from(view.composerQueueBusyIds)[0]
    : "";
}

function triggerDeliverStripMessage(view, evCx, state, m, {
  allTerms,
  idCtx,
  ctxCanonical,
  targetKey,
  targetAddr,
  targetName,
  identityBlocked,
}) {
  ensureQueueBusySets(view);
  if (
    checking() ||
    view.composerQueueBusyIds.has(m.id) ||
    hasPendingOverlay(view.client, "message", m.id) ||
    m.status === "delivering" ||
    m._optimisticPending ||
    !state.hubOnline ||
    identityBlocked
  ) {
    return;
  }
  const hasSnapshot = typeof view.client?.snapshot === "function";
  const freshState = hasSnapshot ? view.client.snapshot() : state;
  const freshIdCtx = hasSnapshot ? getIdentityContext(freshState) : (getIdentityContext(freshState) || idCtx);
  const freshTerms = terminals() || allTerms;
  const freshTarget = resolveLocalQueuedTarget(
    m,
    freshTerms,
    freshState.runs,
    null,
    freshIdCtx,
  );
  if (
    !freshIdCtx ||
    freshTarget.unresolved ||
    !ctxCanonical ||
    freshTarget.canonicalKey !== ctxCanonical
  ) {
    view.composerError = freshTarget.reason || "Cannot deliver: target identity is unresolved or changed";
    view.composerCanSwitchSteer = false;
    view.composerStatus = "";
    bumpDataVersion();
    evCx.notify();
    return;
  }
  runOptimistic(view, evCx, {
    entityType: "message",
    entityId: m.id,
    detachOnBgHost: true,
    apply: (msg) => (msg ? { ...msg, status: "delivered" } : msg),
    matchesServer: (srv) => !srv || srv.status === "delivered" || srv.status === "failed",
    onOptimisticApplied: () => {
      view.composerQueueBusyIds.add(m.id);
      view.composerQueueActionById[m.id] = "deliver";
      if (targetKey) view.composerQueueBusyAddrs.add(targetKey);
      view.composerQueueBusyId = m.id;
      view.composerError = "";
      view.composerCanSwitchSteer = false;
      view.composerStatus = "";
    },
    mutate: async (sleepOpts) => {
      await deliverQueuedMessage(
        view.client,
        m,
        freshTarget.localAddr,
        {
          ...sleepOpts,
          identityContext: freshIdCtx,
          canonicalKey: freshTarget.canonicalKey,
        },
      );
      return { delivered: true };
    },
    onSuccess: async ({ registered, sleepOpts }) => {
      clearStripRowBusy(view, m.id, targetKey);
      for (const { spec, token } of registered) {
        commitOverlayInState(view.client, spec, token);
        clearPendingOverlay(view.client, spec.entityType, spec.entityId, token);
      }
      if (isSameComposerTarget(view, targetKey, targetAddr)) {
        view.composerStatus = `Delivered queued message to ${targetName}`;
      }
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh({ hubOnly: true });
      }
    },
    onRollback: (_err, errMsg) => {
      clearStripRowBusy(view, m.id, targetKey);
      if (isSameComposerTarget(view, targetKey, targetAddr)) {
        view.composerError = errMsg;
        view.composerCanSwitchSteer = false;
      }
    },
    notifyOnError: (errMsg) => ({
      title: `Failed to deliver message to ${targetName}`,
      body: errMsg,
      level: "error",
    }),
  });
}

function triggerCancelStripMessage(view, evCx, state, m, { targetKey, targetAddr }) {
  ensureQueueBusySets(view);
  if (
    checking() ||
    view.composerQueueBusyIds.has(m.id) ||
    hasPendingOverlay(view.client, "message", m.id) ||
    m.status === "delivering" ||
    m._optimisticPending ||
    !state.hubOnline
  ) {
    return;
  }
  runOptimistic(view, evCx, {
    entityType: "message",
    entityId: m.id,
    detachOnBgHost: true,
    apply: () => null,
    matchesServer: (srv) => !srv,
    onOptimisticApplied: () => {
      view.composerQueueBusyIds.add(m.id);
      view.composerQueueActionById[m.id] = "cancel";
      if (targetKey) view.composerQueueBusyAddrs.add(targetKey);
      view.composerQueueBusyId = m.id;
      view.composerError = "";
      view.composerCanSwitchSteer = false;
      view.composerStatus = "";
    },
    mutate: (sleepOpts) => view.client.deleteMessage(m.id, sleepOpts),
    onSuccess: async ({ registered, sleepOpts }) => {
      clearStripRowBusy(view, m.id, targetKey);
      for (const { spec, token } of registered) {
        commitOverlayInState(view.client, spec, token);
        clearPendingOverlay(view.client, spec.entityType, spec.entityId, token);
      }
      if (isSameComposerTarget(view, targetKey, targetAddr)) {
        view.composerStatus = "Cancelled queued message";
      }
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh({ hubOnly: true });
      }
    },
    onRollback: (_err, errMsg) => {
      clearStripRowBusy(view, m.id, targetKey);
      if (isSameComposerTarget(view, targetKey, targetAddr)) {
        view.composerError = errMsg;
        view.composerCanSwitchSteer = false;
      }
    },
    notifyOnError: (errMsg) => ({
      title: "Failed to cancel queued message",
      body: errMsg,
      level: "error",
    }),
  });
}

export function renderQueuedStrip(view, t, state, ctx, queuedMsgs, visibleQueued) {
  ensureQueueBusySets(view);
  const targetAddr = ctx?.address || "";
  const targetName = ctx?.displayName || targetAddr;
  const allTerms = terminals() || [];
  const idCtx = getIdentityContext(state);
  let ctxCanonical = isCanonicalTerminal(ctx?.canonicalAddress) ? ctx.canonicalAddress : "";
  if (!ctxCanonical && ctx?.address && idCtx) {
    const norm = normalizeTerminalAddress(ctx.address, idCtx);
    if (norm.ok && isCanonicalTerminal(norm.canonical)) ctxCanonical = norm.canonical;
  }
  const targetKey = ctxCanonical || resolveCanonicalTerminalKey(ctx, state) || targetAddr;
  const queueCtx = buildLocalQueueContext(allTerms, state.runs, idCtx);

  return v_flex()
    .id("rm-queued-strip")
    .flex_none()
    .p(6)
    .gap(4)
    .rounded(6)
    .bg(t.working + "12")
    .border_1()
    .border_color(t.working + "45")
    .child(
      h_flex()
        .id("rm-queued-strip-hdr")
        .gap(6)
        .items_center()
        .child(
          div()
            .flex_1()
            .min_w(0)
            .truncate()
            .text_size(10.5)
            .font_semibold()
            .text_color(t.working)
            .child(`Queued for ${ctx.displayName} (${queuedMsgs.length}) -- delivers automatically when idle`),
        )
        .when(queuedMsgs.length > visibleQueued.length, (inner) =>
          inner.child(
            div()
              .id("rm-queued-more")
              .flex_none()
              .text_size(10)
              .text_color(t.dim)
              .child(`+${queuedMsgs.length - visibleQueued.length} more`),
          ),
        ),
    )
    .children(
      visibleQueued.map((m, idx) => {
        const sender = m.from_agent || (m.from_addr === "human" ? "human" : m.from_addr) || "human";
        const msgKind = m.kind || "request";
        const isPendingSend = Boolean(m._optimisticPending);
        const isDeliveringMsg = m.status === "delivering";
        const rowBusyId = view.composerQueueBusyIds.has(m.id);
        const rowAction = view.composerQueueActionById?.[m.id] || "";
        const isCancelling = rowBusyId && rowAction === "cancel";
        const isDelivering = isDeliveringMsg || (rowBusyId && rowAction !== "cancel");
        const isRowBusy = rowBusyId || isDeliveringMsg || isPendingSend || hasPendingOverlay(view.client, "message", m.id);
        const target = resolveLocalQueuedTarget(m, allTerms, state.runs, queueCtx, idCtx);
        const identityBlocked = Boolean(
          target.unresolved || !idCtx || !ctxCanonical || target.canonicalKey !== ctxCanonical,
        );
        const disabled = isRowBusy || !state.hubOnline || identityBlocked;
        const bodyPreview = truncateText(String(m.body || "").replace(/\s+/g, " ").trim(), 90);
        return h_flex()
          .id(`rm-queued-msg-${m.id}`)
          .px(6)
          .py(3)
          .gap(6)
          .items_center()
          .rounded(5)
          .bg(t.surface)
          .border_1()
          .border_color(t.border)
          .child(
            div()
              .id(`rm-queued-pos-${m.id}`)
              .flex_none()
              .px(4)
              .py(1)
              .rounded(4)
              .bg(t.working + "22")
              .text_size(9.5)
              .font_semibold()
              .text_color(t.working)
              .child(`#${idx + 1}`),
          )
          .child(
            div()
              .id(`rm-queued-sender-${m.id}`)
              .flex_none()
              .text_size(10.5)
              .font_semibold()
              .text_color(t.foreground)
              .child(sender),
          )
          .child(
            div()
              .id(`rm-queued-body-${m.id}`)
              .flex_1()
              .min_w(0)
              .truncate()
              .text_size(10.5)
              .text_color(t.muted)
              .child(bodyPreview),
          )
          .child(
            div()
              .id(`rm-queued-kind-${m.id}`)
              .flex_none()
              .px(5)
              .py(1)
              .rounded(4)
              .bg(t.raised)
              .text_size(9.5)
              .text_color(t.dim)
              .child(msgKind),
          )
          .child(
            btn(
              t,
              `rm-queued-deliver-${m.id}`,
              isPendingSend ? "Sending..." : (isDelivering ? "Delivering..." : "Deliver now"),
              {
                disabled,
                loading: isPendingSend || isDelivering,
                px: 6,
                py: 2,
                textSize: 10,
                rounded: 4,
                tooltip: isPendingSend
                  ? "Sending message to terminal..."
                  : (isDeliveringMsg
                    ? "Delivery is already in progress"
                    : (identityBlocked
                      ? (target.reason || state.identityError || "Cannot deliver: recipient identity is unresolved")
                      : "Deliver this queued message to the terminal immediately")),
                onClick: (_e, evCx) =>
                  triggerDeliverStripMessage(view, evCx, state, m, {
                    allTerms,
                    idCtx,
                    ctxCanonical,
                    targetKey,
                    targetAddr,
                    targetName,
                    identityBlocked,
                  }),
              },
            ),
          )
          .child(
            btn(t, `rm-queued-cancel-${m.id}`, isCancelling ? "Cancelling..." : "Cancel", {
              disabled,
              loading: isCancelling,
              px: 6,
              py: 2,
              textSize: 10,
              rounded: 4,
              tooltip: isPendingSend
                ? "Cannot cancel while sending"
                : (isDeliveringMsg
                  ? "Cannot cancel while delivery is in progress"
                  : "Remove this queued message without delivering"),
              onClick: (_e, evCx) =>
                triggerCancelStripMessage(view, evCx, state, m, { targetKey, targetAddr }),
            }),
          );
      }),
    );
}
