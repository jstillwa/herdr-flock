// Review & Merge cockpit overlay: file list, hunk diff viewer, line comments -> steer, overlap warning, and shared `team merge`.

import { div } from "gpui-kit";
import { v_flex, h_flex, Input, InputState } from "gpui-base";
import { closeOverlay, props } from "herdr";
import { btn, isBusyKey, projectOptimisticState } from "../ui.js";
import {
  renderOverlapBanner,
  renderFilesSidebar,
  renderHunkDiffPane,
} from "./review_cockpit_diff.js";
import {
  openBeadDetail,
  truncateText,
  getIdentityContext,
  isCanonicalMachine,
  machineDisplayLabel,
  indexLatestHandoffsByBead,
  indexLatestMergeQueueByBead,
  formatMergeQueueStatusLabel,
  indexAssignmentsByBead,
  isVerificationPassing,
} from "../helpers.js";
import { overlayShell } from "./shell.js";
import {
  resolveCockpitRun,
  reloadReviewCockpit,
  submitLineFeedback,
  triggerCockpitMerge,
  triggerCockpitQueueAction,
} from "./review_cockpit_actions.js";

export { reloadReviewCockpit };

export function initReviewCockpitOverlayState(p) {
  const ov = {
    kind: "review-cockpit",
    beadId: String(p?.beadId || "").trim(),
    runId: String(p?.runId || "").trim(),
    loadSeq: 0,
    loadingDiff: false,
    loadingPreview: false,
    diffError: "",
    previewError: "",
    diffBundle: null,
    parsedDiff: null,
    mergePreview: null,
    selectedFile: "",
    selectedLine: null,
    showAllLines: false,
    lineCommentText: "",
    lineCommentFocused: false,
    confirmMergeAction: "",
    confirmDirtyWorktree: false,
    mergeStep: "",
    queueStep: "",
    busy: false,
    busyKeys: new Set(),
    error: "",
    status: "",
  };
  ov.lineCommentInput = InputState.new({
    placeholder: "Comment on selected line (or general feedback)...",
  });
  ov.lineCommentInput.on("change", (_e, evCx) => {
    ov.lineCommentText = ov.lineCommentInput.value();
    evCx.notify();
  });
  ov.lineCommentInput.on("focus", (_e, evCx) => {
    ov.lineCommentFocused = true;
    evCx.notify();
  });
  ov.lineCommentInput.on("blur", (_e, evCx) => {
    ov.lineCommentFocused = false;
    evCx.notify();
  });
  return ov;
}

export function mountReviewCockpitOverlay(view, _p, cx) {
  reloadReviewCockpit(view, cx);
}

function selectCockpitMergeQueueItem(mergeQueue, linkedRun, beadId, mqByBead) {
  if (linkedRun?.id) {
    let latest = null;
    for (const q of mergeQueue || []) {
      if (!q || q.run_id !== linkedRun.id) continue;
      if (!latest || String(q.created_at || "") > String(latest.created_at || "")) {
        latest = q;
      }
    }
    return latest;
  }
  return beadId ? (mqByBead[beadId] || null) : null;
}

function renderCockpitMetaStrip(view, t, ov, { beadId, bead, ownerLabel, branchText, verPassed, hasVerCmd, ver, machLabel, mqBadgeLabel, mqBadgeColor, anyMergeBusy }) {
  return h_flex()
    .id("ov-cockpit-meta-strip")
    .flex_none()
    .flex_wrap()
    .gap(6)
    .items_center()
    .child(div().text_size(12).font_semibold().text_color(t.accent).child(beadId || "(no bead)"))
    .when(Boolean(bead?.title), (el) =>
      el.child(div().text_size(12).font_medium().text_color(t.foreground).truncate().child(truncateText(bead.title, 64))),
    )
    .when(Boolean(ownerLabel), (el) =>
      el.child(div().px(5).py(1).rounded(4).bg(t.accent + "1E").text_size(10).font_semibold().text_color(t.accent).child(`agent: ${ownerLabel}`)),
    )
    .child(div().px(5).py(1).rounded(4).bg(t.raised).text_size(10).text_color(t.muted).child(branchText))
    .child(
      div()
        .id("ov-cockpit-verify-badge")
        .px(5)
        .py(1)
        .rounded(4)
        .bg((verPassed ? t.done : t.working) + "18")
        .text_size(10)
        .font_semibold()
        .text_color(verPassed ? t.done : t.working)
        .child(hasVerCmd ? `${verPassed ? "verified" : "verify failed"}: ${truncateText(ver.cmd, 32)} (exit ${ver.exit_code ?? "?"})` : "unverified"),
    )
    .when(Boolean(machLabel), (el) =>
      el.child(div().px(5).py(1).rounded(4).bg(t.surface).text_size(10).text_color(t.dim).child(machLabel)),
    )
    .when(Boolean(mqBadgeLabel), (el) =>
      el.child(div().id("ov-cockpit-mq-badge").px(5).py(1).rounded(4).bg(mqBadgeColor + "1E").text_size(10).font_semibold().text_color(mqBadgeColor).child(mqBadgeLabel)),
    )
    .child(div().flex_1())
    .child(
      btn(t, "ov-cockpit-refresh", ov.loadingDiff || ov.loadingPreview ? "Refreshing..." : "Refresh", {
        disabled: ov.loadingDiff || ov.loadingPreview || anyMergeBusy,
        loading: ov.loadingDiff || ov.loadingPreview,
        px: 8,
        py: 3,
        textSize: 10.5,
        tooltip: "Reload git diff and merge safety preview",
        onClick: (_e, evCx) => reloadReviewCockpit(view, evCx),
      }),
    );
}

function renderCockpitCommentBar(view, t, state, ov, beadId, bead, linkedRun, hasCommentText, { commentSteerBusy, reqChangesBusy, anyFeedbackBusy }) {
  return v_flex()
    .id("ov-cockpit-comment-bar")
    .flex_none()
    .p(8)
    .gap(6)
    .rounded(7)
    .bg(t.surface)
    .border_1()
    .border_color(t.border)
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(
          div()
            .id("ov-cockpit-selected-line")
            .text_size(10.5)
            .font_medium()
            .text_color(ov.selectedLine ? t.accent : t.dim)
            .truncate()
            .child(
              ov.selectedLine
                ? `Line: ${ov.selectedLine.file}:${ov.selectedLine.lineNum ?? "?"} (${ov.selectedLine.kind}) ${truncateText(ov.selectedLine.text || "", 48)}`
                : "General review feedback (click a diff line above to attach file:line)",
            ),
        )
        .when(Boolean(ov.selectedLine), (el) =>
          el.child(
            btn(t, "ov-cockpit-clear-line", "Clear", {
              px: 6,
              py: 2,
              textSize: 10,
              tooltip: "Clear selected diff line target",
              onClick: (_e, evCx) => { ov.selectedLine = null; evCx.notify(); },
            }),
          ),
        ),
    )
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(
          div()
            .id("ov-cockpit-comment-wrap")
            .flex_1()
            .min_w(0)
            .h(30)
            .px(8)
            .flex()
            .items_center()
            .rounded(6)
            .border_1()
            .border_color(ov.lineCommentFocused ? t.accent : t.input)
            .bg(t.background)
            .child(Input.new(ov.lineCommentInput).flex_1().min_w(0).text_size(11.5).text_color(t.foreground)),
        )
        .child(
          btn(t, "ov-cockpit-comment-steer", commentSteerBusy ? "Sending..." : "Comment -> Steer", {
            primary: true,
            disabled: anyFeedbackBusy || !beadId || !state.bdOnline || !hasCommentText,
            loading: commentSteerBusy,
            px: 9,
            py: 4,
            textSize: 11,
            tooltip: "Post line comment to bead and send steer message to agent",
            onClick: (_e, evCx) => submitLineFeedback(view, evCx, state, bead, linkedRun, { requestChanges: false }),
          }),
        )
        .child(
          btn(t, "ov-cockpit-req-changes", reqChangesBusy ? "Requesting..." : "Request changes", {
            disabled: anyFeedbackBusy || !beadId || !state.bdOnline || !hasCommentText,
            loading: reqChangesBusy,
            px: 9,
            py: 4,
            textSize: 11,
            tooltip: "Post feedback, move bead to In Progress, and steer worker",
            onClick: (_e, evCx) => submitLineFeedback(view, evCx, state, bead, linkedRun, { requestChanges: true }),
          }),
        ),
    );
}

function renderCockpitFooter(view, t, state, ov, ovId, beadId, linkedRun, preview, { canMerge, canQueueMerge, hasMergeQueue, mqActive, mqBounced, mqItem, mergeArmed, mergeCloseArmed, mergeBusy, mergeCloseBusy, queueBusy }) {
  return h_flex()
    .flex_none()
    .gap(8)
    .items_center()
    .child(
      btn(
        t,
        "ov-cockpit-merge",
        mergeBusy
          ? (ov.mergeStep === "merge" ? "Merging branch..." : "Checking merge...")
          : (mergeArmed ? `Confirm merge (${preview?.commit_count ?? 0})` : "Merge..."),
        {
          disabled: !canMerge,
          loading: mergeBusy,
          danger: mergeArmed && ov.confirmDirtyWorktree,
          px: 9,
          py: 4,
          textSize: 11,
          tooltip: mergeArmed
            ? `Execute team merge for ${linkedRun?.branch} into ${preview?.into_branch || "HEAD"}`
            : "Preview and confirm merging branch into repository",
          onClick: (_e, evCx) => triggerCockpitMerge(view, evCx, ovId, linkedRun, { closeAfter: false }),
        },
      ),
    )
    .child(
      btn(
        t,
        "ov-cockpit-merge-close",
        mergeCloseBusy
          ? (ov.mergeStep === "merge" ? "Merging & closing..." : "Checking merge...")
          : (mergeCloseArmed ? `Confirm Merge + Close (${preview?.commit_count ?? 0})` : "Merge + Close"),
        {
          primary: true,
          danger: mergeCloseArmed && ov.confirmDirtyWorktree,
          disabled: !canMerge || !beadId || !state.bdOnline,
          loading: mergeCloseBusy,
          px: 9,
          py: 4,
          textSize: 11,
          tooltip: mergeCloseArmed
            ? "Confirm merging branch and completing bead as done (enforces verification gate)"
            : "Preview, merge branch, and close bead if verification passes",
          onClick: (_e, evCx) => triggerCockpitMerge(view, evCx, ovId, linkedRun, { closeAfter: true }),
        },
      ),
    )
    .when(hasMergeQueue && typeof view.client?.enqueueMergeQueue === "function", (el) =>
      el.child(
        btn(
          t,
          "ov-cockpit-queue-merge",
          queueBusy
            ? (ov.queueStep === "retry" ? "Re-queuing..." : "Queuing...")
            : (mqActive ? `Queued (${mqItem?.phase || "queued"})` : (mqBounced ? "Retry Queue" : "Queue Merge")),
          {
            disabled: !canQueueMerge,
            loading: queueBusy,
            px: 9,
            py: 4,
            textSize: 11,
            tooltip: mqActive ? `Already in merge queue (${mqItem?.status}/${mqItem?.phase})` : "Enqueue onto hub-serialized merge queue (rebase -> verify -> fast-forward)",
            onClick: (_e, evCx) => triggerCockpitQueueAction(view, evCx, linkedRun, beadId, mqItem),
          },
        ),
      ),
    )
    .child(div().flex_1())
    .when(Boolean(beadId), (el) =>
      el.child(
        btn(t, "ov-cockpit-detail", "Detail", {
          px: 9,
          py: 4,
          textSize: 11,
          tooltip: `Open Task Detail dialog for ${beadId}`,
          onClick: () => {
            if (ovId) closeOverlay(ovId);
            openBeadDetail(beadId);
          },
        }),
      ),
    )
    .child(
      btn(t, "ov-cockpit-close", "Close", {
        px: 9,
        py: 4,
        textSize: 11,
        tooltip: "Close Review & Merge cockpit",
        onClick: () => ovId && closeOverlay(ovId),
      }),
    );
}

export function renderReviewCockpitOverlay(view, _cx, t, rawState, ov) {
  const state = projectOptimisticState(view?.client, rawState);
  const p = props() || {};
  const ovId = p.overlay;
  const beadId = ov.beadId || p.beadId || "";
  const bead = (state.beads || []).find((b) => b && b.id === beadId) || null;
  const linkedRun = resolveCockpitRun(state, beadId, ov.runId);
  const assignment = beadId ? indexAssignmentsByBead(state)[beadId] : null;
  const latestHandoff = beadId ? indexLatestHandoffsByBead(state?.handoffs)[beadId] : null;
  const ver = latestHandoff?.verification || null;
  const verPassed = isVerificationPassing(latestHandoff);
  const hasVerCmd = Boolean(ver && typeof ver.cmd === "string" && ver.cmd.trim());
  const idCtx = getIdentityContext(state);
  const ownerLabel = assignment?.owner || linkedRun?.agent || bead?.assignee || "";
  const rawMachine = assignment?.machine || linkedRun?.machine || "";
  const machLabel = rawMachine ? (isCanonicalMachine(rawMachine) ? machineDisplayLabel(rawMachine, idCtx) : rawMachine) : "";

  const preview = ov.mergePreview;
  const hasMergeQueue = Boolean(Array.isArray(state?.hubFeatures) && state.hubFeatures.includes("merge_queue"));
  const mqByBead = indexLatestMergeQueueByBead(state?.mergeQueue);
  const mqItem = selectCockpitMergeQueueItem(state?.mergeQueue, linkedRun, beadId, mqByBead);
  const mqActive = Boolean(mqItem && (mqItem.status === "queued" || mqItem.status === "processing"));
  const mqBounced = Boolean(mqItem && mqItem.status === "bounced");
  const mqBadgeLabel = mqItem ? formatMergeQueueStatusLabel(mqItem) : "";
  const mqBadgeColor = mqItem?.status === "merged" ? t.done : (mqItem?.status === "bounced" ? t.blocked : t.working);
  const branchText = linkedRun?.branch
    ? `${linkedRun.branch} -> ${preview?.into_branch || linkedRun.base_branch || "HEAD"}${preview ? ` (${preview.commit_count} commit(s))` : ""}`
    : "(no branch)";
  const overlapFiles = new Set((preview?.overlaps || []).map((item) => item?.file).filter(Boolean));
  const mergeArmed = ov.confirmMergeAction === "merge";
  const mergeCloseArmed = ov.confirmMergeAction === "merge_close";
  const mergeBusy = isBusyKey(ov, "merge", "busyKeys");
  const mergeCloseBusy = isBusyKey(ov, "merge_close", "busyKeys");
  const anyMergeBusy = Boolean(ov.busy) || mergeBusy || mergeCloseBusy;
  const commentSteerBusy = isBusyKey(ov, "comment_steer", "busyKeys");
  const reqChangesBusy = isBusyKey(ov, "req_changes", "busyKeys");
  const anyFeedbackBusy = Boolean(ov.busy) || commentSteerBusy || reqChangesBusy;
  const queueBusy = isBusyKey(ov, "queue", "busyKeys");
  const canMerge = Boolean((linkedRun?.id || beadId) && linkedRun?.branch && linkedRun?.repo && !anyMergeBusy);
  const canQueueMerge = Boolean(
    hasMergeQueue
    && typeof view.client?.enqueueMergeQueue === "function"
    && Boolean((linkedRun?.id || beadId) && linkedRun?.branch && linkedRun?.repo)
    && !ov.busy
    && !queueBusy
    && !mqActive,
  );
  const hasCommentText = Boolean((ov.lineCommentText || "").trim());

  const body = v_flex()
    .id("ov-cockpit-body")
    .flex_1()
    .min_h(0)
    .gap(8)
    .child(renderCockpitMetaStrip(view, t, ov, { beadId, bead, ownerLabel, branchText, verPassed, hasVerCmd, ver, machLabel, mqBadgeLabel, mqBadgeColor, anyMergeBusy }))
    .when(Boolean(mqBounced && mqItem?.error), (el) =>
      el.child(
        div()
          .id("ov-cockpit-mq-bounce")
          .flex_none()
          .p(7)
          .rounded(6)
          .bg(t.blocked + "18")
          .text_size(11)
          .text_color(t.blocked)
          .child(`Merge queue bounced: ${mqItem.error}${mqItem.bounced_to ? ` (bounced to ${mqItem.bounced_to})` : ""}`),
      ),
    )
    .when(Boolean(renderOverlapBanner(t, preview)), (el) => el.child(renderOverlapBanner(t, preview)))
    .when(Boolean(preview?.blockers?.length > 0), (el) =>
      el.child(
        v_flex()
          .id("ov-cockpit-blockers")
          .flex_none()
          .p(8)
          .gap(2)
          .rounded(6)
          .bg(t.blocked + "18")
          .border_1()
          .border_color(t.blocked + "55")
          .children(preview.blockers.map((b, i) => div().id(`ov-cockpit-blocker-${i}`).text_size(11).text_color(t.blocked).child(b.message))),
      ),
    )
    .child(
      h_flex()
        .id("ov-cockpit-split")
        .flex_1()
        .min_h(0)
        .gap(8)
        .child(renderFilesSidebar(t, ov, ov.parsedDiff, overlapFiles))
        .child(renderHunkDiffPane(t, ov, ov.parsedDiff)),
    )
    .child(renderCockpitCommentBar(view, t, state, ov, beadId, bead, linkedRun, hasCommentText, { commentSteerBusy, reqChangesBusy, anyFeedbackBusy }))
    .when(Boolean(ov.error || ov.status || ov.previewError), (el) =>
      el.child(
        div()
          .id("ov-cockpit-feedback")
          .flex_none()
          .p(7)
          .rounded(6)
          .bg((ov.error ? t.blocked : (ov.status ? t.done : t.working)) + "18")
          .text_size(11)
          .text_color(ov.error ? t.blocked : (ov.status ? t.done : t.working))
          .child(ov.error || ov.status || ov.previewError),
      ),
    );

  const footer = renderCockpitFooter(view, t, state, ov, ovId, beadId, linkedRun, preview, {
    canMerge, canQueueMerge, hasMergeQueue, mqActive, mqBounced, mqItem, mergeArmed, mergeCloseArmed, mergeBusy, mergeCloseBusy, queueBusy,
  });
  return overlayShell(view, t, `Review & Merge: ${beadId || linkedRun?.id || "Diff"}`, body, footer);
}
