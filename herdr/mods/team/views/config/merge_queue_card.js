// Merge Queue & Repo Verification Commands card for Config Studio.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking } from "herdr";
import { clearPendingOverlay, commitOverlayInState } from "../../client_optimistic.js";
import {
  btn,
  bumpDataVersion,
  hasPendingOverlay,
  isBusyKey,
  projectOptimisticState,
  runBusyKey,
  runOptimistic,
  setField,
} from "../ui.js";
import { truncateText, formatMergeQueueStatusLabel, iconPath } from "../helpers.js";
import { cfgFeedback, cfgInputWrap, labeledField, cardShell } from "./index.js";

function formatElapsedSec(startedMs, nowMs = Date.now()) {
  const sec = Math.max(0, Math.floor((nowMs - Number(startedMs || nowMs)) / 1000));
  if (sec < 60) return `${sec}s`;
  const mins = Math.floor(sec / 60);
  const rem = sec % 60;
  return `${mins}m ${rem}s`;
}

function runProcessNext(view, evCx, cfgSt, activeTargetId = "") {
  if (checking() || cfgSt.mqBusy) return;
  let ticker = null;
  const startedAt = Date.now();
  cfgSt.mqProcessStartedAt = startedAt;
  cfgSt.mqProcessTargetId = activeTargetId || "";
  const started = runBusyKey(
    evCx,
    cfgSt,
    "process",
    {
      setKey: "mqBusyKeys",
      errorKey: "mqError",
      statusKey: "mqStatus",
      onFinally: () => {
        if (ticker && typeof ticker.cancel === "function") ticker.cancel();
        ticker = null;
        cfgSt.mqProcessStartedAt = 0;
        cfgSt.mqProcessTargetId = "";
      },
    },
    async (_asyncCx, sleepOpts) => {
      const res = await view.client.processMergeQueue({}, sleepOpts);
      if (res?.processed && res?.item) {
        cfgSt.mqStatus = `Processed ${res.item.branch}: ${res.item.status} (${res.item.phase}).`;
      } else {
        cfgSt.mqStatus = `Merge queue idle (${res?.reason || "empty"}).`;
      }
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
  );
  if (started && !checking() && evCx?.timer && typeof evCx.timer.every === "function") {
    ticker = evCx.timer.every(1000, (timerCx) => {
      if (checking() || !isBusyKey(cfgSt, "process", "mqBusyKeys")) {
        ticker?.cancel?.();
        return;
      }
      bumpDataVersion();
      timerCx?.notify?.();
    });
  }
}

function runRetryItem(view, evCx, cfgSt, item) {
  const itemId = item?.id;
  if (checking() || cfgSt.mqBusy || !itemId || hasPendingOverlay(view?.client, "mergeQueue", itemId)) return;
  runOptimistic(view, evCx, {
    entityType: "mergeQueue",
    entityId: itemId,
    apply: (q) => (q ? { ...q, status: "queued", phase: "queued", error: "" } : q),
    matchesServer: (q) => Boolean(q) && (q.status === "queued" || q.status === "processing" || q.status === "merged"),
    errorTarget: cfgSt,
    errorKey: "mqError",
    statusKey: "mqStatus",
    notifyOnError: (errMsg) => ({
      title: `Failed to retry ${item.branch || itemId}`,
      body: errMsg,
      level: "error",
    }),
    mutate: (sleepOpts) => view.client.retryMergeQueue(itemId, {}, sleepOpts),
    onSuccess: async ({ result, registered, sleepOpts }) => {
      const [{ spec, token }] = registered;
      const list = view.client?.state?.mergeQueue;
      if (Array.isArray(list)) {
        const idx = list.findIndex((q) => q?.id === itemId);
        if (idx >= 0) {
          list[idx] = {
            ...list[idx],
            ...(result || {}),
            status: result?.status || "queued",
            phase: result?.phase || "queued",
            error: "",
          };
        }
      } else {
        commitOverlayInState(view.client, spec, token);
      }
      clearPendingOverlay(view.client, spec.entityType, spec.entityId, token);
      cfgSt.mqStatus = `Re-queued ${result?.branch || item.branch || itemId}.`;
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
  });
}

function runCancelItem(view, evCx, cfgSt, item) {
  const itemId = item?.id;
  if (checking() || cfgSt.mqBusy || !itemId || hasPendingOverlay(view?.client, "mergeQueue", itemId)) return;
  runOptimistic(view, evCx, {
    entityType: "mergeQueue",
    entityId: itemId,
    apply: (q) => (q ? { ...q, status: "cancelled", phase: "cancelled" } : q),
    matchesServer: (q) => Boolean(q) && q.status === "cancelled",
    errorTarget: cfgSt,
    errorKey: "mqError",
    statusKey: "mqStatus",
    notifyOnError: (errMsg) => ({
      title: `Failed to cancel ${item.branch || itemId}`,
      body: errMsg,
      level: "error",
    }),
    mutate: (sleepOpts) => view.client.cancelMergeQueue(itemId, sleepOpts),
    onSuccess: async ({ result, registered, sleepOpts }) => {
      const [{ spec, token }] = registered;
      const list = view.client?.state?.mergeQueue;
      if (Array.isArray(list)) {
        const idx = list.findIndex((q) => q?.id === itemId);
        if (idx >= 0) {
          list[idx] = {
            ...list[idx],
            ...(result || {}),
            status: result?.status || "cancelled",
            phase: result?.phase || "cancelled",
          };
        }
      } else {
        commitOverlayInState(view.client, spec, token);
      }
      clearPendingOverlay(view.client, spec.entityType, spec.entityId, token);
      cfgSt.mqStatus = `Cancelled ${result?.branch || item.branch || itemId}.`;
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
  });
}

function saveRepoVerifyCmd(view, evCx, cfgSt, repoOverride = null, clear = false) {
  if (checking() || cfgSt.mqBusy) return;
  const repo = String(repoOverride ?? cfgSt.mqVerifyRepo ?? "").trim();
  const cmd = clear ? null : String(cfgSt.mqVerifyCmd ?? "").trim();
  if (!repo) {
    cfgSt.mqError = "Repo path (or 'default') is required.";
    cfgSt.mqStatus = "";
    evCx.notify();
    return;
  }
  if (!clear && !cmd) {
    cfgSt.mqError = "Verification command is required.";
    cfgSt.mqStatus = "";
    evCx.notify();
    return;
  }
  const busyKey = clear ? `verify-clear:${repo}` : "verify-save";
  runBusyKey(
    evCx,
    cfgSt,
    busyKey,
    { setKey: "mqBusyKeys", errorKey: "mqError", statusKey: "mqStatus" },
    async (_asyncCx, sleepOpts) => {
      const res = await view.client.setRepoVerifyCmd(repo, cmd, sleepOpts);
      if (res?.repo_verify_cmds && view.client?.state?.hubSettings) {
        view.client.state.hubSettings.repo_verify_cmds = res.repo_verify_cmds;
      }
      if (!clear) {
        setField(cfgSt, "mqVerifyCmd", cfgSt.mqVerifyCmdInput, "");
      }
      cfgSt.mqStatus = clear
        ? `Cleared verify command for ${repo}.`
        : `Saved verify command for ${repo}.`;
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
  );
}

function renderMergeQueueItemRow(view, t, state, cfgSt, item, { processBusy, activeTargetId }) {
  const isRowProcessing = item.status === "processing" || (processBusy && item.id === activeTargetId);
  const col = item.status === "merged"
    ? t.done
    : (item.status === "bounced" ? t.blocked : (item.status === "cancelled" ? t.dim : t.working));
  const canRetry = item.status === "bounced" || item.status === "cancelled";
  const canCancel = item.status === "queued" || item.status === "bounced";
  const rowBusy = Boolean(cfgSt.mqBusy)
    || isBusyKey(cfgSt, `item:${item.id}`, "mqBusyKeys")
    || hasPendingOverlay(view?.client, "mergeQueue", item.id);
  const rowStartedMs = cfgSt.mqProcessStartedAt > 0
    ? cfgSt.mqProcessStartedAt
    : (Date.parse(item.started_at || item.updated_at || "") || 0);
  const rowElapsed = isRowProcessing && rowStartedMs > 0 ? formatElapsedSec(rowStartedMs) : "";
  return v_flex()
    .id(`config-mq-item-${item.id}`)
    .p(8).gap(4).rounded(6).bg(t.surface).border_1().border_color(isRowProcessing ? t.working : t.border)
    .child(
      h_flex()
        .gap(6).items_center()
        .child(div().px(5).py(1).rounded(4).bg(col + "22").text_size(10).font_semibold().text_color(col).child(formatMergeQueueStatusLabel(item)))
        .when(isRowProcessing, (r) =>
          r.child(
            h_flex()
              .id(`config-mq-elapsed-${item.id}`)
              .px(6).py(1).gap(4).items_center().rounded(4).bg(t.working + "22")
              .text_size(10).font_semibold().text_color(t.working)
              .child(svg(iconPath("spinner")).size(10).flex_none().text_color(t.working).spin(900))
              .child(rowElapsed ? `Running ${rowElapsed}` : "Running..."),
          ),
        )
        .when(Boolean(item.bead_id), (r) => r.child(div().text_size(11).font_semibold().text_color(t.accent).child(String(item.bead_id))))
        .child(div().text_size(11).text_color(t.foreground).truncate().flex_1().child(`${item.branch} -> ${item.base_branch}`))
        .when(canRetry, (r) =>
          r.child(btn(t, `config-mq-retry-${item.id}`, rowBusy ? "Retrying..." : "Retry", {
            disabled: !state.hubOnline || rowBusy, px: 7, py: 2, textSize: 10.5,
            tooltip: `Re-queue ${item.branch} in the merge queue`, onClick: (_e, evCx) => runRetryItem(view, evCx, cfgSt, item),
          })),
        )
        .when(canCancel, (r) =>
          r.child(btn(t, `config-mq-cancel-${item.id}`, rowBusy ? "Cancelling..." : "Cancel", {
            disabled: !state.hubOnline || rowBusy, px: 7, py: 2, textSize: 10.5,
            tooltip: `Cancel merge queue entry for ${item.branch}`, onClick: (_e, evCx) => runCancelItem(view, evCx, cfgSt, item),
          })),
        ),
    )
    .when(Boolean(item.error), (r) =>
      r.child(div().text_size(10.5).text_color(t.blocked).child(truncateText(`${item.error}${item.bounced_to ? ` (bounced to ${item.bounced_to})` : ""}`, 140))),
    );
}

export function renderMergeQueueCard(view, t, rawState, { cfgSt }) {
  const state = projectOptimisticState(view?.client, rawState);
  const hasMergeQueue = Boolean(
    Array.isArray(state?.hubFeatures) && state.hubFeatures.includes("merge_queue"),
  );
  if (!hasMergeQueue) return null;

  const items = Array.isArray(state?.mergeQueue) ? state.mergeQueue : [];
  const verifyCmds = state?.hubSettings?.repo_verify_cmds && typeof state.hubSettings.repo_verify_cmds === "object"
    ? state.hubSettings.repo_verify_cmds
    : {};
  const verifyEntries = Object.entries(verifyCmds).sort(([a], [b]) => a.localeCompare(b));
  const queuedCount = items.filter((q) => q && (q.status === "queued" || q.status === "processing")).length;
  const mqFeedback = cfgFeedback(t, "config-mq-feedback", cfgSt.mqError, cfgSt.mqStatus);
  const processBusy = Boolean(cfgSt.mqBusy) || isBusyKey(cfgSt, "process", "mqBusyKeys");
  const verifySaveBusy = Boolean(cfgSt.mqBusy) || isBusyKey(cfgSt, "verify-save", "mqBusyKeys");
  const nextQueuedItem = items.find((q) => q && q.status === "processing")
    || items.find((q) => q && q.status === "queued")
    || null;
  const activeTargetId = processBusy
    ? (items.find((q) => q && q.status === "processing")?.id || cfgSt.mqProcessTargetId || nextQueuedItem?.id || "")
    : (items.find((q) => q && q.status === "processing")?.id || "");
  const processElapsed = processBusy && cfgSt.mqProcessStartedAt > 0
    ? formatElapsedSec(cfgSt.mqProcessStartedAt)
    : "";

  return cardShell(
    t,
    "config-card-merge-queue",
    "Worktree Merge Queue",
    "Serialized per-repo rebase -> verification -> fast-forward queue and repo verification commands",
    queuedCount > 0 ? `${queuedCount} active` : null,
    [
      h_flex()
        .gap(8)
        .items_center()
        .child(
          btn(
            t,
            "config-mq-process-btn",
            processBusy
              ? (processElapsed ? `Processing... ${processElapsed}` : "Processing...")
              : "Process Next",
            {
              disabled: !state.hubOnline || processBusy || queuedCount === 0,
              icon: processBusy ? "spinner" : null,
              onClick: (_e, evCx) => runProcessNext(view, evCx, cfgSt, nextQueuedItem?.id || ""),
              tooltip: "Process the next ready item in the hub merge queue",
            },
          ),
        ),
      v_flex()
        .id("config-mq-verify-box")
        .p(10)
        .gap(8)
        .rounded(8)
        .bg(t.surface)
        .border_1()
        .border_color(t.border)
        .child(div().text_size(12).font_semibold().child("Repo Verification Commands"))
        .child(
          h_flex()
            .gap(10)
            .flex_wrap()
            .child(
              div()
                .flex_1()
                .min_w(200)
                .child(
                  labeledField(
                    t,
                    "REPO PATH (OR 'default')",
                    cfgInputWrap(t, "config-mq-repo-wrap", cfgSt.mqVerifyRepoInput, cfgSt.mqVerifyRepoFocused),
                  ),
                ),
            )
            .child(
              div()
                .flex_1()
                .min_w(240)
                .child(
                  labeledField(
                    t,
                    "VERIFY COMMAND",
                    cfgInputWrap(t, "config-mq-cmd-wrap", cfgSt.mqVerifyCmdInput, cfgSt.mqVerifyCmdFocused),
                  ),
                ),
            )
            .child(
              div()
                .pt(14)
                .child(
                  btn(t, "config-mq-verify-save", verifySaveBusy ? "Saving..." : "Save", {
                    primary: true,
                    disabled: !state.hubOnline || verifySaveBusy,
                    icon: verifySaveBusy ? "spinner" : null,
                    tooltip: "Save repo verification command in team-hub settings",
                    onClick: (_e, evCx) => saveRepoVerifyCmd(view, evCx, cfgSt),
                  }),
                ),
            ),
        )
        .when(verifyEntries.length > 0, (el) =>
          el.child(
            v_flex()
              .gap(4)
              .children(
                verifyEntries.map(([repo, cmd], idx) => {
                  const clearBusy = Boolean(cfgSt.mqBusy) || isBusyKey(cfgSt, `verify-clear:${repo}`, "mqBusyKeys");
                  return h_flex()
                    .id(`config-mq-verify-row-${idx}`)
                    .gap(8)
                    .items_center()
                    .px(8)
                    .py(5)
                    .rounded(6)
                    .bg(t.background)
                    .child(div().text_size(11).font_medium().text_color(t.foreground).truncate().child(String(repo)))
                    .child(div().text_size(11).text_color(t.accent).flex_1().truncate().child(String(cmd ?? "")))
                    .child(
                      btn(t, `config-mq-verify-clear-${idx}`, clearBusy ? "Clearing..." : "Clear", {
                        disabled: !state.hubOnline || clearBusy,
                        icon: clearBusy ? "spinner" : null,
                        px: 7,
                        py: 2,
                        textSize: 10.5,
                        tooltip: `Clear verification command for ${repo}`,
                        onClick: (_e, evCx) => saveRepoVerifyCmd(view, evCx, cfgSt, repo, true),
                      }),
                    );
                }),
              ),
          ),
        ),
      v_flex()
        .id("config-mq-items-box")
        .gap(6)
        .when(items.length === 0, (el) =>
          el.child(div().text_size(11.5).text_color(t.dim).child("No merge queue entries yet.")),
        )
        .when(items.length > 0, (el) =>
          el.children(items.slice(0, 20).map((item) => renderMergeQueueItemRow(view, t, state, cfgSt, item, { processBusy, activeTargetId }))),
        ),
      mqFeedback,
    ].filter(Boolean),
  );
}
