// Failed delivery message cards and launch failure cards for Inbox Ask Me pane.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking } from "herdr";
import { clearPendingOverlay, commitOverlayInState } from "../../client_optimistic.js";
import {
  btn,
  getBusySet,
  hasPendingOverlay,
  isBusyKey,
  renderCopyBtn,
  renderCopyableErrorBanner,
  renderMarkdownBox,
  runOptimistic,
  toggleExpandedKey,
} from "../ui.js";
import { renderLaunchFailedCard, retryLaunchFailure } from "../overlays/shell.js";
import { formatFailedDeliveryError, formatShortTime } from "../helpers.js";

function mutateFailedMessage(view, evCx, state, m, toName, mode) {
  const ib = view.inbox;
  if (
    checking() ||
    !state.hubOnline ||
    !m?.id ||
    isBusyKey(ib, `failed_msg:${m.id}`, "askBusyKeys") ||
    hasPendingOverlay(view.client, "message", m.id)
  ) {
    return;
  }
  const isRetry = mode === "retry";
  const busySet = getBusySet(ib, "askBusyKeys");
  const prevAttentionKey = ib.selectedAttentionKey || "";
  const recipient = toName || m.to_addr || "recipient";
  runOptimistic(view, evCx, {
    entityType: "message",
    entityId: m.id,
    detachOnBgHost: true,
    apply: isRetry
      ? (msg) => (msg ? { ...msg, status: "queued", attempts: 0, last_error: "", next_retry_at: null } : msg)
      : () => null,
    matchesServer: isRetry ? (srv) => !srv || srv.status !== "failed" : (srv) => !srv,
    errorTarget: ib,
    errorKey: "askError",
    statusKey: "askStatus",
    onOptimisticApplied: () => {
      busySet?.add(`failed_msg:${m.id}`);
      if (prevAttentionKey === `failed_message:${m.id}`) {
        ib.selectedAttentionKey = "";
      }
    },
    mutate: (sleepOpts) =>
      isRetry
        ? view.client.updateMessageStatus(
            m.id,
            { status: "queued", attempts: 0, last_error: "", next_retry_at: null },
            sleepOpts,
          )
        : view.client.deleteMessage(m.id, sleepOpts),
    onSuccess: async ({ registered, sleepOpts }) => {
      busySet?.delete(`failed_msg:${m.id}`);
      for (const { spec, token } of registered) {
        commitOverlayInState(view.client, spec, token);
        clearPendingOverlay(view.client, spec.entityType, spec.entityId, token);
      }
      ib.askStatus = isRetry
        ? `Re-queued message to ${recipient}`
        : `Dismissed failed message to ${recipient}`;
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh({ hubOnly: true });
      }
    },
    onRollback: (_err, errMsg) => {
      busySet?.delete(`failed_msg:${m.id}`);
      if (prevAttentionKey === `failed_message:${m.id}`) {
        ib.selectedAttentionKey = prevAttentionKey;
      }
      ib.askError = errMsg;
    },
    notifyOnError: (errMsg) => ({
      title: isRetry ? "Failed to retry message" : "Failed to dismiss message",
      body: errMsg,
      level: "error",
    }),
  });
}

export function triggerRetryFailedMessage(view, evCx, state, m, toName) {
  mutateFailedMessage(view, evCx, state, m, toName, "retry");
}

export function triggerDismissFailedMessage(view, evCx, state, m, toName) {
  mutateFailedMessage(view, evCx, state, m, toName, "dismiss");
}

function renderSingleFailedMessageCard(view, t, state, m, { resolvePartyName, openBeadDetail }) {
  const ib = view.inbox;
  const fromName = resolvePartyName(m.from_addr, m.from_agent);
  const toName = resolvePartyName(m.to_addr, m.to_agent);
  const canAct = state.hubOnline && !isBusyKey(ib, `failed_msg:${m.id}`, "askBusyKeys") && !hasPendingOverlay(view.client, "message", m.id);
  const errText = formatFailedDeliveryError(m.last_error);
  return v_flex()
    .id(`inbox-failed-msg-${m.id}`)
    .flex_none()
    .p(10)
    .gap(6)
    .rounded(8)
    .border_1()
    .border_color(t.blocked + "60")
    .bg(t.surface)
    .child(
      h_flex()
        .gap(6)
        .items_start()
        .child(
          h_flex()
            .flex_1()
            .min_w(0)
            .flex_wrap()
            .gap(6)
            .items_center()
            .child(
              div()
                .px(5)
                .py(1)
                .rounded(4)
                .bg(t.blocked + "22")
                .text_size(10)
                .font_semibold()
                .text_color(t.blocked)
                .child("FAILED DELIVERY"),
            )
            .child(div().text_size(11.5).font_semibold().text_color(t.foreground).child(`${fromName} -> ${toName}`))
            .when(Boolean(m.kind), (el) =>
              el.child(
                div()
                  .px(5)
                  .py(1)
                  .rounded(4)
                  .bg(t.raised)
                  .text_size(10)
                  .text_color(t.muted)
                  .child(m.kind),
              ),
            )
            .when(Boolean(m.bead_id), (el) =>
              el.child(
                div()
                  .id(`inbox-failed-msg-${m.id}-bead`)
                  .px(5)
                  .py(1)
                  .rounded(4)
                  .bg(t.background)
                  .border_1()
                  .border_color(t.border)
                  .text_size(10)
                  .font_semibold()
                  .text_color(t.accent)
                  .tooltip(`Open bead ${m.bead_id}`)
                  .cursor_pointer()
                  .on_click(() => openBeadDetail(m.bead_id))
                  .child(m.bead_id),
              ),
            ),
        )
        .child(
          h_flex()
            .flex_none()
            .gap(5)
            .items_center()
            .child(div().text_size(10).text_color(t.dim).child(formatShortTime(m.created_at)))
            .when(Boolean(String(m.body || "").trim()), (el) =>
              el.child(
                renderCopyBtn(t, view, `inbox-failed-msg-copy-${m.id}`, m.body || "", {
                  tooltip: "Copy failed message body to clipboard",
                }),
              ),
            ),
        ),
    )
    .child(
      renderMarkdownBox(t, {
        id: `inbox-failed-msg-md-${m.id}`,
        text: m.body || "",
        emptyText: "",
        expanded: ib.expandedIds?.has(`failed:${m.id}`),
        maxChars: 180,
        maxLines: 5,
        textSize: 11.5,
        textColor: t.foreground,
        onToggle: (evCx) => {
          if (!(ib.expandedIds instanceof Set)) ib.expandedIds = new Set();
          toggleExpandedKey(ib.expandedIds, `failed:${m.id}`, evCx);
        },
      }),
    )
    .when(Boolean(errText), (el) =>
      el.child(
        renderCopyableErrorBanner(t, view, `inbox-failed-msg-err-${m.id}`, errText, {
          compact: true,
          displayText: `Error: ${errText}`,
          copyText: errText,
          copyId: `inbox-failed-msg-copy-err-${m.id}`,
          tooltip: "Copy delivery error message to clipboard",
        }),
      ),
    )
    .child(
      h_flex()
        .gap(6)
        .child(
          btn(t, `inbox-failed-retry-${m.id}`, "Retry", {
            primary: true,
            disabled: !canAct,
            px: 8,
            py: 4,
            textSize: 11,
            tooltip: "Re-queue this failed message for delivery",
            onClick: (_e, evCx) => triggerRetryFailedMessage(view, evCx, state, m, toName),
          }),
        )
        .child(
          btn(t, `inbox-failed-dismiss-${m.id}`, "Dismiss", {
            disabled: !canAct,
            px: 8,
            py: 4,
            textSize: 11,
            tooltip: "Dismiss and delete this failed delivery record",
            onClick: (_e, evCx) => triggerDismissFailedMessage(view, evCx, state, m, toName),
          }),
        ),
    );
}

export function renderFailedMessageCards(view, t, state, failedMessages, {
  resolvePartyName,
  openBeadDetail,
}) {
  if (!Array.isArray(failedMessages) || failedMessages.length === 0) return [];
  return failedMessages.map((m) => renderSingleFailedMessageCard(view, t, state, m, { resolvePartyName, openBeadDetail }));
}

export function renderLaunchFailureCards(view, t, state, launchFailures, openBeadDetail) {
  if (!Array.isArray(launchFailures) || launchFailures.length === 0) return [];
  const ib = view.inbox;
  return launchFailures.map((f) =>
    renderLaunchFailedCard(t, {
      id: `inbox-launch-failed-${f.id}`,
      view,
      title: f.agent ? `Launch failed: ${f.agent}` : "Launch failed",
      agent: f.agent || "",
      team: f.team || "",
      beadId: f.beadId || "",
      machine: f.machine || "",
      terminal: f.terminal || "",
      exitCode: f.exitCode,
      reason: f.reason || "",
      lastLines: f.lastLines || [],
      summary: f.summary || "",
      busy: Boolean(ib.askBusy) || isBusyKey(ib, `launch:${f.id}`, "askBusyKeys"),
      canRetry: Boolean(state.hubOnline),
      onOpenBead: openBeadDetail,
      onRetry: (_e, evCx) =>
        retryLaunchFailure(view, evCx, f, {
          focusRoom: false,
          onBusyChange: (busy) => {
            const set = getBusySet(ib, "askBusyKeys");
            if (set) {
              if (busy) set.add(`launch:${f.id}`);
              else set.delete(`launch:${f.id}`);
            }
          },
          onSuccess: () => {
            ib.askStatus = `Retried launch${f.agent ? ` for ${f.agent}` : ""}`;
          },
        }),
      onDismiss: (_e, evCx) => {
        if (checking() || ib.askBusy || isBusyKey(ib, `launch:${f.id}`, "askBusyKeys")) return;
        view.client.dismissLaunchFailure(f.id);
        ib.askStatus = "Dismissed launch failure notice";
        if (typeof view.refreshHubAfterMutation === "function") {
          void view.refreshHubAfterMutation().catch(() => null);
        } else {
          view.bumpRefresh();
        }
        evCx.notify();
      },
    }),
  );
}
