// Everyone / team messages & activity feed section for Inbox.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex, Input } from "gpui-base";
import { checking, terminals } from "herdr";
import { SENTINELS } from "../../constants.js";
import {
  btn,
  bumpDataVersion,
  getBusySet,
  hasPendingOverlay,
  isBusyKey,
  pill,
  renderCopyBtn,
  renderCopyableErrorBanner,
  renderMarkdownBox,
  runOptimistic,
  toggleExpandedKey,
  requestHubRefresh,
} from "../ui.js";
import {
  iconPath,
  formatShortTime,
  formatRepairReasons,
  getIdentityContext,
  buildLocalQueueContext,
  resolveLocalQueuedTarget,
  deliverQueuedMessage as deliverQueuedMsg,
} from "../helpers.js";
import { clearPendingOverlay, commitOverlayInState } from "../../client_optimistic.js";

function deliverQueuedMessage(view, evCx, state, m, toName, allTerms, idCtx) {
  const ib = view.inbox;
  if (
    checking() ||
    !state.hubOnline ||
    !m?.id ||
    isBusyKey(ib, m.id, "deliverBusyIds") ||
    hasPendingOverlay(view.client, "message", m.id)
  ) {
    return;
  }
  const hasSnapshot = typeof view.client?.snapshot === "function";
  const freshState = hasSnapshot ? view.client.snapshot() : state;
  const freshIdCtx = hasSnapshot ? getIdentityContext(freshState) : (getIdentityContext(freshState) || idCtx);
  const freshTerms = terminals() || allTerms || [];
  const target = resolveLocalQueuedTarget(m, freshTerms, freshState.runs, null, freshIdCtx);
  if (!freshIdCtx || target.unresolved) {
    ib.composerError = target.reason || freshState.identityError || "Cannot deliver: recipient identity is unresolved";
    ib.composerStatus = "";
    bumpDataVersion();
    evCx.notify();
    return;
  }
  const busySet = getBusySet(ib, "deliverBusyIds");
  runOptimistic(view, evCx, {
    entityType: "message",
    entityId: m.id,
    detachOnBgHost: true,
    apply: (msg) => (msg ? { ...msg, status: "delivered" } : msg),
    matchesServer: (srv) => !srv || srv.status === "delivered" || srv.status === "failed",
    errorTarget: ib,
    errorKey: "composerError",
    statusKey: "composerStatus",
    onOptimisticApplied: () => {
      busySet?.add(m.id);
      if (!ib.deliverActionById) ib.deliverActionById = {};
      ib.deliverActionById[m.id] = "deliver";
    },
    mutate: async (sleepOpts) => {
      await deliverQueuedMsg(view.client, m, target.localAddr, {
        ...sleepOpts,
        identityContext: freshIdCtx,
        canonicalKey: target.canonicalKey,
      });
      return { delivered: true };
    },
    onSuccess: async ({ registered, sleepOpts }) => {
      busySet?.delete(m.id);
      if (ib.deliverActionById) delete ib.deliverActionById[m.id];
      for (const { spec, token } of registered) {
        commitOverlayInState(view.client, spec, token);
        clearPendingOverlay(view.client, spec.entityType, spec.entityId, token);
      }
      ib.composerStatus = `Delivered queued message to ${toName}`;
      requestHubRefresh(view);
    },
    onRollback: (_err, errMsg) => {
      busySet?.delete(m.id);
      if (ib.deliverActionById) delete ib.deliverActionById[m.id];
      ib.composerError = errMsg;
    },
    notifyOnError: (errMsg) => ({
      title: `Failed to deliver message to ${toName}`,
      body: errMsg,
      level: "error",
    }),
  });
}

function cancelQueuedMessage(view, evCx, state, m, toName) {
  const ib = view.inbox;
  if (
    checking() ||
    !state.hubOnline ||
    !m?.id ||
    isBusyKey(ib, m.id, "deliverBusyIds") ||
    hasPendingOverlay(view.client, "message", m.id)
  ) {
    return;
  }
  const busySet = getBusySet(ib, "deliverBusyIds");
  runOptimistic(view, evCx, {
    entityType: "message",
    entityId: m.id,
    detachOnBgHost: true,
    apply: () => null,
    matchesServer: (srv) => !srv,
    errorTarget: ib,
    errorKey: "composerError",
    statusKey: "composerStatus",
    onOptimisticApplied: () => {
      busySet?.add(m.id);
      if (!ib.deliverActionById) ib.deliverActionById = {};
      ib.deliverActionById[m.id] = "cancel";
    },
    mutate: (sleepOpts) => view.client.deleteMessage(m.id, sleepOpts),
    onSuccess: async ({ registered, sleepOpts }) => {
      busySet?.delete(m.id);
      if (ib.deliverActionById) delete ib.deliverActionById[m.id];
      for (const { spec, token } of registered) {
        commitOverlayInState(view.client, spec, token);
        clearPendingOverlay(view.client, spec.entityType, spec.entityId, token);
      }
      ib.composerStatus = `Cancelled queued message to ${toName}`;
      requestHubRefresh(view);
    },
    onRollback: (_err, errMsg) => {
      busySet?.delete(m.id);
      if (ib.deliverActionById) delete ib.deliverActionById[m.id];
      ib.composerError = errMsg;
    },
    notifyOnError: (errMsg) => ({
      title: `Failed to cancel message to ${toName}`,
      body: errMsg,
      level: "error",
    }),
  });
}

function renderMessageQueueActions(view, t, state, m, msgKey, toName, allTerms, idCtx, resolveQueuedTarget) {
  const ib = view.inbox;
  const isPendingSend = Boolean(m._optimisticPending);
  const msgStatus = isPendingSend ? "sending" : (m.status || "delivered");
  if (isPendingSend) {
    return h_flex().gap(6).items_center().child(
      btn(t, `inbox-msg-sending-${msgKey}`, "Sending...", {
        disabled: true,
        loading: true,
        px: 8,
        py: 4,
        textSize: 11,
        tooltip: "Sending message to terminal",
      }),
    );
  }
  if (msgStatus !== "queued" && msgStatus !== "delivering") return null;
  const rowBusy = isBusyKey(ib, m.id, "deliverBusyIds");
  const actionKind = ib.deliverActionById?.[m.id] || "";
  const isDelivering = rowBusy && actionKind !== "cancel";
  const isCancelling = rowBusy && actionKind === "cancel";
  const queuedTarget = resolveQueuedTarget(m);
  const deliveryBlocked = Boolean(queuedTarget && (queuedTarget.unresolved || !idCtx));
  const deliveringNow = msgStatus === "delivering";
  return h_flex()
    .gap(6)
    .items_center()
    .child(
      btn(t, `inbox-msg-deliver-${msgKey}`, (isDelivering || deliveringNow) ? "Delivering..." : "Deliver now", {
        disabled: rowBusy || deliveringNow || !state.hubOnline || deliveryBlocked,
        loading: isDelivering || deliveringNow,
        px: 8,
        py: 4,
        textSize: 11,
        tooltip: deliveringNow
          ? "Delivery is already in progress"
          : (deliveryBlocked
            ? (queuedTarget?.reason || state.identityError || "Recipient identity is unresolved")
            : "Deliver this queued message to the terminal immediately"),
        onClick: (_e, evCx) => deliverQueuedMessage(view, evCx, state, m, toName, allTerms, idCtx),
      }),
    )
    .child(
      btn(t, `inbox-cancel-${msgKey}`, isCancelling ? "Cancelling..." : "Cancel", {
        disabled: rowBusy || deliveringNow || !state.hubOnline,
        loading: isCancelling,
        px: 8,
        py: 4,
        textSize: 11,
        tooltip: deliveringNow
          ? "Cannot cancel while delivery is in progress"
          : "Remove this queued message without delivering",
        onClick: (_e, evCx) => cancelQueuedMessage(view, evCx, state, m, toName),
      }),
    );
}

function resolveMessageCardStyle(t, msgKind, msgStatus, isPendingSend, isUnresolvedMsg) {
  const isInFlight = msgStatus === "queued" || msgStatus === "delivering" || isPendingSend;
  let kindColor = t.muted;
  let kindBg = t.raised;
  if (msgKind === "dispatch") {
    kindColor = t.done;
    kindBg = t.done + "20";
  } else if (msgKind === "report") {
    kindColor = t.accent;
    kindBg = t.accent + "20";
  } else if (msgKind === "note") {
    kindColor = t.dim;
  }
  let statusColor = t.dim;
  let statusBg = t.raised;
  let borderCol = t.border;
  if (isInFlight) {
    statusColor = t.working;
    statusBg = t.working + "22";
    borderCol = t.working + "55";
  } else if (msgStatus === "failed") {
    statusColor = t.blocked;
    statusBg = t.blocked + "22";
    borderCol = t.blocked + "55";
  }
  if (isUnresolvedMsg) {
    borderCol = t.working + "65";
  }
  return { kindColor, kindBg, statusColor, statusBg, borderCol };
}

function renderMessageCard(view, t, state, m, idx, {
  resolvePartyName,
  resolveQueuedTarget,
  allTerms,
  idCtx,
  openBeadDetail,
}) {
  const ib = view.inbox;
  const msgKey = m.id || idx;
  const fromName = resolvePartyName(m.from_addr, m.from_agent);
  const toName = resolvePartyName(m.to_addr, m.to_agent);
  const showAddrTag = fromName !== (m.from_addr || "") || toName !== (m.to_addr || "");
  const msgKind = m.kind || "request";
  const isPendingSend = Boolean(m._optimisticPending);
  const msgStatus = isPendingSend ? "sending" : (m.status || "delivered");
  const isUnresolvedMsg = m.identity_state === "unresolved";
  const repairReasons = isUnresolvedMsg ? formatRepairReasons(m) : "";
  const { kindColor, kindBg, statusColor, statusBg, borderCol } = resolveMessageCardStyle(
    t,
    msgKind,
    msgStatus,
    isPendingSend,
    isUnresolvedMsg,
  );
  const queueActions = renderMessageQueueActions(view, t, state, m, msgKey, toName, allTerms, idCtx, resolveQueuedTarget);

  return v_flex()
    .id(`inbox-msg-${msgKey}`)
    .flex_none()
    .p(9)
    .gap(5)
    .rounded(8)
    .border_1()
    .border_color(borderCol)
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
            .gap(5)
            .items_center()
            .child(div().text_size(11.5).font_semibold().text_color(t.foreground).child(`${fromName} -> ${toName}`))
            .when(showAddrTag, (el) =>
              el.child(div().text_size(10).text_color(t.dim).child(`(${m.from_addr || ""} -> ${m.to_addr || ""})`)),
            )
            .child(div().px(5).py(1).rounded(4).bg(kindBg).text_size(10).font_medium().text_color(kindColor).child(msgKind))
            .child(div().px(5).py(1).rounded(4).bg(statusBg).text_size(10).font_medium().text_color(statusColor).child(msgStatus))
            .when(isUnresolvedMsg, (el) =>
              el.child(
                div()
                  .id(`inbox-msg-unresolved-${msgKey}`)
                  .px(5).py(1).rounded(4).bg(t.working + "22")
                  .text_size(10).font_semibold().text_color(t.working)
                  .child("unresolved"),
              ),
            )
            .when(Boolean(m.bead_id), (el) =>
              el.child(
                div()
                  .id(`inbox-msg-${msgKey}-bead`)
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
                renderCopyBtn(t, view, `inbox-msg-copy-${msgKey}`, m.body || "", {
                  tooltip: "Copy message text to clipboard",
                }),
              ),
            ),
        ),
    )
    .child(
      renderMarkdownBox(t, {
        id: `inbox-msg-md-${msgKey}`,
        text: m.body || "",
        emptyText: "",
        expanded: ib.expandedIds?.has(`msg:${msgKey}`),
        maxChars: 280,
        maxLines: 6,
        textSize: 11.5,
        textColor: t.foreground,
        onToggle: (evCx) => {
          if (!(ib.expandedIds instanceof Set)) ib.expandedIds = new Set();
          toggleExpandedKey(ib.expandedIds, `msg:${msgKey}`, evCx);
        },
      }),
    )
    .when(isUnresolvedMsg && Boolean(repairReasons), (el) =>
      el.child(div().text_size(10.5).text_color(t.working).child(`Identity repair needed: ${repairReasons}`)),
    )
    .when(msgStatus === "failed" && Boolean(m.last_error), (el) => {
      const bouncedTarget = String(m.bounced_to || "").trim();
      const errText = bouncedTarget
        ? `${m.last_error} (bounced to ${resolvePartyName(bouncedTarget, m.from_agent)})`
        : String(m.last_error);
      return el.child(
        renderCopyableErrorBanner(t, view, `inbox-msg-err-${msgKey}`, errText, {
          compact: true,
          color: bouncedTarget ? t.muted : t.blocked,
          displayText: `Error: ${errText}`,
          copyText: errText,
          copyId: `inbox-msg-copy-err-${msgKey}`,
          tooltip: "Copy delivery error message to clipboard",
        }),
      );
    })
    .when(Boolean(queueActions), (el) => el.child(queueActions));
}

export const DEFAULT_FEED_LIMIT = 20;

function renderFeedPager(t, ib, shownCount, totalCount, hiddenCount, feedLimit) {
  return h_flex()
    .id("inbox-feed-pager")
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
            ? `Showing ${shownCount} latest of ${totalCount} messages (${hiddenCount} older hidden)`
            : `Showing all ${totalCount} messages`,
        ),
    )
    .when(hiddenCount > 0, (el) =>
      el.child(
        btn(t, "inbox-feed-show-more", `Show +${DEFAULT_FEED_LIMIT} more (${hiddenCount} left)`, {
          px: 8,
          py: 3,
          textSize: 10.5,
          tooltip: `Load ${DEFAULT_FEED_LIMIT} older messages`,
          onClick: (_e, evCx) => {
            ib.feedLimit = feedLimit + DEFAULT_FEED_LIMIT;
            evCx.notify();
          },
        }),
      ),
    )
    .when(feedLimit > DEFAULT_FEED_LIMIT, (el) =>
      el.child(
        btn(t, "inbox-feed-reset-limit", `Latest ${DEFAULT_FEED_LIMIT}`, {
          px: 8,
          py: 3,
          textSize: 10.5,
          tooltip: `Reset visible feed cap to ${DEFAULT_FEED_LIMIT} latest messages`,
          onClick: (_e, evCx) => {
            ib.feedLimit = DEFAULT_FEED_LIMIT;
            evCx.notify();
          },
        }),
      ),
    );
}

export function renderEveryoneFeed(view, t, state, {
  allTerms,
  projectMessages,
  resolvePartyName,
  openBeadDetail,
}) {
  const idCtx = getIdentityContext(state);
  let queueCtx = null;
  const resolveQueuedTarget = (m) => {
    if (!queueCtx) queueCtx = buildLocalQueueContext(allTerms, [], idCtx);
    return resolveLocalQueuedTarget(m, allTerms, [], queueCtx, idCtx);
  };

  const ib = view.inbox;
  const msgFilter = ib.msgFilter || SENTINELS.FILTER_ALL;
  let queuedCount = 0;
  for (let i = 0; i < projectMessages.length; i += 1) {
    if (projectMessages[i]?.status === "queued") queuedCount += 1;
  }
  const msgQuery = (ib.msgSearchText || "").trim().toLowerCase();
  const filteredMessages = (msgFilter === SENTINELS.FILTER_ALL && !msgQuery)
    ? projectMessages
    : projectMessages.filter((m) => {
      if (msgFilter === "queued" && m.status !== "queued") return false;
      if (msgFilter === "dispatches" && m.kind !== "dispatch") return false;
      if (msgFilter === "reports" && m.kind !== "report") return false;
      if (!msgQuery) return true;
      const fromName = resolvePartyName(m.from_addr, m.from_agent);
      const toName = resolvePartyName(m.to_addr, m.to_agent);
      return [
        fromName, toName, m.from_agent || "", m.to_agent || "",
        m.from_addr || "", m.to_addr || "", m.bead_id || "",
        m.kind || "", m.mode || "", m.status || "", m.project || "", m.body || "",
      ]
        .join(" ")
        .toLowerCase()
        .includes(msgQuery);
    });
  const feedLimit = Math.max(DEFAULT_FEED_LIMIT, Number(ib.feedLimit) || DEFAULT_FEED_LIMIT);
  const visibleMessages = filteredMessages.length > feedLimit
    ? filteredMessages.slice(0, feedLimit)
    : filteredMessages;
  const hiddenCount = Math.max(0, filteredMessages.length - visibleMessages.length);

  const msgFilterPill = (filterKey, label, tooltip) =>
    pill(
      t,
      `inbox-msg-filter-${filterKey}`,
      label,
      msgFilter === filterKey,
      (_e, evCx) => {
        ib.msgFilter = filterKey;
        ib.feedLimit = DEFAULT_FEED_LIMIT;
        evCx.notify();
      },
      { bgInactive: t.raised, py: 3, textSize: 10.5, tooltip },
    );

  return [
    v_flex()
      .flex_none()
      .px(12)
      .py(8)
      .gap(6)
      .border_b(1)
      .border_color(t.border)
      .child(
        h_flex()
          .gap(8)
          .items_center()
          .child(div().text_size(12.5).font_semibold().child("Everyone"))
          .child(
            h_flex()
              .id("inbox-msg-search-box")
              .flex_1()
              .min_w(0)
              .h(26)
              .px(8)
              .gap(6)
              .items_center()
              .rounded(6)
              .border_1()
              .border_color(ib.msgSearchFocused ? t.accent : t.input)
              .bg(t.background)
              .child(svg(iconPath("search")).size(12).flex_none().text_color(t.dim))
              .child(
                Input.new(ib.msgSearchInput)
                  .flex_1()
                  .min_w(0)
                  .text_size(11.5)
                  .text_color(t.foreground),
              ),
          ),
      )
      .child(
        h_flex()
          .id("inbox-msg-filter-row")
          .gap(5)
          .items_center()
          .child(msgFilterPill(SENTINELS.FILTER_ALL, "All", "Show all routed messages"))
          .child(msgFilterPill("queued", `Queued (${queuedCount})`, "Filter feed to queued messages awaiting delivery"))
          .child(msgFilterPill("dispatches", "Dispatches", "Filter feed to task dispatch messages"))
          .child(msgFilterPill("reports", "Reports", "Filter feed to agent completion reports")),
      ),
    v_flex()
      .id("inbox-messages-scroll")
      .flex_1()
      .min_h(0)
      .p(10)
      .gap(7)
      .overflow_y_scrollbar()
      .when(filteredMessages.length === 0, (el) =>
        el.child(
          div()
            .p(14)
            .rounded(8)
            .bg(t.surface)
            .border_1()
            .border_color(t.border)
            .text_size(12)
            .text_color(t.dim)
            .child(
              msgQuery || msgFilter !== SENTINELS.FILTER_ALL
                ? "No messages match filter."
                : "No routed messages yet.",
            ),
        ),
      )
      .children(
        visibleMessages.map((m, idx) =>
          renderMessageCard(view, t, state, m, idx, {
            resolvePartyName,
            resolveQueuedTarget,
            allTerms,
            idCtx,
            openBeadDetail,
          }),
        ),
      )
      .when(hiddenCount > 0 || (filteredMessages.length > DEFAULT_FEED_LIMIT && feedLimit > DEFAULT_FEED_LIMIT), (el) =>
        el.child(
          renderFeedPager(t, ib, visibleMessages.length, filteredMessages.length, hiddenCount, feedLimit),
        ),
      ),
  ];
}
