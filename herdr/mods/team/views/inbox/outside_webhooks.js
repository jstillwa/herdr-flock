// Outside / Held Webhooks approval section for Inbox Ask Me pane.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking } from "herdr";
import { btn, isBusyKey, renderCopyBtn, renderCopyableErrorBanner, runBusyKey } from "../ui.js";
import { formatShortTime, hasHubFeature, truncateText } from "../helpers.js";

export function handleWebhookDecision(view, evCx, state, ev, approve, whLabel) {
  const ib = view.inbox;
  if (checking() || ib.askBusy || !state.hubOnline || !ev?.id) return;
  const key = `wh:${ev.id}`;
  runBusyKey(
    evCx,
    ib,
    key,
    {
      setKey: "askBusyKeys",
      errorKey: "askError",
      statusKey: "askStatus",
      onStart: () => {
        if (!ib.askActionByKey) ib.askActionByKey = {};
        ib.askActionByKey[key] = approve ? "approve" : "reject";
      },
      onFinally: () => {
        if (ib.askActionByKey) delete ib.askActionByKey[key];
      },
    },
    async (_asyncCx, sleepOpts) => {
      if (approve) {
        const res = await view.client.approveWebhookEvent(ev.id, sleepOpts);
        ib.askStatus = res?.terminal
          ? `Approved & dispatched ${whLabel} to ${res.terminal}`
          : `Approved & dispatched ${whLabel}`;
      } else {
        await view.client.rejectWebhookEvent(ev.id, sleepOpts);
        ib.askStatus = `Rejected webhook event ${ev.id}`;
      }
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
  );
}

function renderHeldWebhookActions(view, t, state, ev, whLabel, rowBusy, actKind, canDecide) {
  return h_flex()
    .gap(6)
    .items_center()
    .child(
      btn(
        t,
        `inbox-wh-approve-${ev.id}`,
        rowBusy && actKind !== "reject" ? "Running..." : "Approve & Run",
        {
          primary: true,
          disabled: !canDecide,
          px: 8,
          py: 4,
          textSize: 11,
          tooltip: "Approve webhook payload and dispatch to target agent",
          onClick: (_e, evCx) => handleWebhookDecision(view, evCx, state, ev, true, whLabel),
        },
      ),
    )
    .child(
      btn(t, `inbox-wh-reject-${ev.id}`, rowBusy && actKind === "reject" ? "Rejecting..." : "Reject", {
        disabled: !canDecide,
        px: 8,
        py: 4,
        textSize: 11,
        tooltip: "Reject and discard this held webhook event",
        onClick: (_e, evCx) => handleWebhookDecision(view, evCx, state, ev, false, whLabel),
      }),
    );
}

function renderSingleHeldWebhookCard(view, t, state, ev) {
  const ib = view.inbox;
  const cardKey = `wh:${ev.id}`;
  const rowBusy = Boolean(ib.askBusy) || isBusyKey(ib, cardKey, "askBusyKeys");
  const actKind = ib.askActionByKey?.[cardKey] || "";
  const canDecide = state.hubOnline && !rowBusy;
  const whLabel = ev.webhook_name || ev.webhook_slug || "Webhook";
  const fullPayload = String(ev.rendered_prompt || ev.payload_preview || "").trim();
  const preview = truncateText(fullPayload || "(empty payload)", 260);
  const copyText = fullPayload || whLabel;
  const evErr = String(ev.last_error || ev.error || "").trim();

  return v_flex()
    .id(`inbox-wh-card-${ev.id}`)
    .flex_none()
    .p(10)
    .gap(7)
    .rounded(8)
    .border_1()
    .border_color(t.working + "75")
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
                .bg(t.working + "22")
                .text_size(10)
                .font_semibold()
                .text_color(t.working)
                .child("held"),
            )
            .child(div().text_size(12).font_semibold().text_color(t.foreground).child(whLabel))
            .when(Boolean(ev.webhook_slug), (inner) =>
              inner.child(
                div()
                  .px(5)
                  .py(1)
                  .rounded(4)
                  .bg(t.raised)
                  .text_size(10)
                  .text_color(t.muted)
                  .child(`/hooks/${ev.webhook_slug}`),
              ),
            )
            .when(Boolean(ev.event_type), (inner) =>
              inner.child(
                div()
                  .px(5)
                  .py(1)
                  .rounded(4)
                  .bg(t.accent + "20")
                  .text_size(10)
                  .font_medium()
                  .text_color(t.accent)
                  .child(ev.event_type),
              ),
            )
            .when(Boolean(ev.escalated), (inner) =>
              inner.child(
                div()
                  .px(5)
                  .py(1)
                  .rounded(4)
                  .bg(t.blocked + "24")
                  .text_size(10)
                  .font_semibold()
                  .text_color(t.blocked)
                  .child("escalated"),
              ),
            )
            .when(Boolean(ev.bead_id), (inner) =>
              inner.child(div().text_size(10.5).font_medium().text_color(t.accent).child(ev.bead_id)),
            )
            .when(Number(ev.retry_count) > 0, (inner) =>
              inner.child(div().text_size(10).text_color(t.dim).child(`retry ${ev.retry_count}`)),
            ),
        )
        .child(
          h_flex()
            .flex_none()
            .gap(5)
            .items_center()
            .child(div().text_size(10).text_color(t.dim).child(formatShortTime(ev.received_at)))
            .child(
              renderCopyBtn(t, view, `inbox-wh-copy-${ev.id}`, copyText, {
                tooltip: "Copy held webhook payload and details to clipboard",
              }),
            ),
        ),
    )
    .child(
      div()
        .p(7)
        .rounded(6)
        .bg(t.background)
        .border_1()
        .border_color(t.border)
        .text_size(11)
        .text_color(t.muted)
        .child(preview),
    )
    .when(Boolean(evErr), (inner) =>
      inner.child(
        renderCopyableErrorBanner(t, view, `inbox-wh-err-${ev.id}`, evErr, {
          compact: true,
          copyId: `inbox-wh-copy-err-${ev.id}`,
          tooltip: "Copy webhook error message to clipboard",
        }),
      ),
    )
    .child(renderHeldWebhookActions(view, t, state, ev, whLabel, rowBusy, actKind, canDecide));
}

export function renderOutsideWebhooks(view, t, state, heldWebhookEvents) {
  if (!hasHubFeature(state, "webhooks")) return null;
  if (!heldWebhookEvents || heldWebhookEvents.length === 0) return null;

  return v_flex()
    .id("inbox-outside-webhooks")
    .flex_none()
    .gap(7)
    .child(
      div()
        .text_size(10.5)
        .font_semibold()
        .text_color(t.working)
        .child(`OUTSIDE / HELD WEBHOOKS (${heldWebhookEvents.length})`),
    )
    .children(heldWebhookEvents.map((ev) => renderSingleHeldWebhookCard(view, t, state, ev)));
}
