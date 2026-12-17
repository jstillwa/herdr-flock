// Awaiting-merge review cards renderer for Inbox Ask Me pane.

import { div } from "gpui-kit";
import { v_flex, h_flex, Input } from "gpui-base";
import { terminals } from "herdr";
import { btn, isBusyKey, renderCopyBtn, renderCopyableErrorBanner } from "../ui.js";
import {
  isMachineOffline,
  truncateText,
  openReviewCockpit,
  getIdentityContext,
  isCanonicalMachine,
  machineDisplayLabel,
  resolveWaitsOnLabel,
  indexAssignmentsByBead,
  indexLatestHandoffsByBead,
  indexLatestMergeQueueByBead,
  formatMergeQueueStatusLabel,
  isVerificationPassing,
} from "../helpers.js";
import {
  triggerReviewMerge,
  triggerReviewApprove,
  scheduleLoadReviewDiff,
  toggleReviewDiff,
  openRequestChanges,
  submitRequestChanges,
  triggerReviewQueueMerge,
} from "./review_card_actions.js";

export {
  triggerReviewMerge,
  triggerReviewApprove,
  scheduleLoadReviewDiff,
  toggleReviewDiff,
  openRequestChanges,
  submitRequestChanges,
};

function buildReviewCopyText(b, linkedRun, latestHandoff, ver, hasVerCmd, verPassed) {
  const parts = [`${b.id}: ${b.title || b.id}`];
  if (linkedRun) {
    parts.push(`Branch: ${linkedRun.branch || "none"} | Worktree: ${linkedRun.worktree || "none"}`);
  }
  if (latestHandoff) {
    if (hasVerCmd) {
      parts.push(`${verPassed ? "verified" : "verify failed"}: ${ver.cmd} (exit ${ver.exit_code ?? "?"})`);
    }
    if (latestHandoff.summary) parts.push(String(latestHandoff.summary));
    if (latestHandoff.next) parts.push(`Next: ${latestHandoff.next}`);
  }
  return parts.filter(Boolean).join("\n");
}

function renderReviewCardHeader(t, view, b, ownerLabel, diffCounts, waitsOnLabel, mqItem, mqLabel, mqBounced, runMachineLabel, isUnresolved, reviewCopyText, hasMergeBranch) {
  return h_flex()
    .gap(6)
    .items_center()
    .child(
      div()
        .px(5)
        .py(1)
        .rounded(4)
        .bg(t.done + "22")
        .text_size(10)
        .font_semibold()
        .text_color(t.done)
        .child(hasMergeBranch ? "AWAITING MERGE" : "READY FOR REVIEW"),
    )
    .child(div().text_size(11.5).font_semibold().text_color(t.accent).child(b.id))
    .when(Boolean(ownerLabel), (el) =>
      el.child(div().id(`inbox-review-owner-${b.id}`).px(5).py(1).rounded(4).bg(t.accent + "1E").text_size(10).font_semibold().text_color(t.accent).child(`owner: ${ownerLabel}`)),
    )
    .when(Boolean(diffCounts), (el) =>
      el.child(div().id(`inbox-review-stat-${b.id}`).px(5).py(1).rounded(4).bg(t.raised).text_size(10).font_semibold().text_color(t.foreground).child(`+${diffCounts.insertions} -${diffCounts.deletions}`)),
    )
    .child(div().id(`inbox-review-waits-on-${b.id}`).px(5).py(1).rounded(4).bg(t.done + "18").text_size(10).font_semibold().text_color(t.done).child(`waits on: ${waitsOnLabel}`))
    .when(Boolean(mqLabel), (el) => {
      const col = mqItem?.status === "merged" ? t.done : (mqBounced ? t.blocked : t.working);
      return el.child(div().id(`inbox-review-mq-${b.id}`).px(5).py(1).rounded(4).bg(col + "1E").text_size(10).font_semibold().text_color(col).child(mqLabel));
    })
    .child(div().flex_1())
    .when(Boolean(runMachineLabel), (el) =>
      el.child(div().px(5).py(1).rounded(4).bg(t.raised).text_size(10).text_color(isUnresolved ? t.working : t.muted).child(runMachineLabel)),
    )
    .child(
      renderCopyBtn(t, view, `inbox-review-copy-${b.id}`, reviewCopyText, {
        tooltip: "Copy review summary and handoff notes to clipboard",
      }),
    );
}

function renderReviewCardDiffBox(t, view, b, evEntry) {
  const diffHunkLines = Array.isArray(evEntry?.hunks?.lines) ? evEntry.hunks.lines : [];
  const diffErr = evEntry?.error || evEntry?.diff?.error || evEntry?.hunks?.error || "";
  const fullDiffText = [evEntry?.diff?.diffStat || "", evEntry?.diff?.workingDiffStat || "", ...diffHunkLines]
    .filter(Boolean)
    .join("\n");
  return v_flex()
    .id(`inbox-review-diff-box-${b.id}`)
    .p(8)
    .gap(4)
    .rounded(6)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .when(Boolean(evEntry?.loading), (d) => d.child(div().text_size(10.5).text_color(t.dim).child("Loading git diff...")))
    .when(Boolean(diffErr), (d) =>
      d.child(
        renderCopyableErrorBanner(t, view, `inbox-review-diff-err-${b.id}`, diffErr, {
          compact: true,
          copyId: `inbox-review-diff-copy-err-${b.id}`,
          tooltip: "Copy git diff error to clipboard",
        }),
      ),
    )
    .when(Boolean(evEntry?.diff?.diffStat), (d) =>
      d.child(
        h_flex()
          .gap(6)
          .items_center()
          .child(div().flex_1().min_w(0).text_size(10.5).text_color(t.muted).child(evEntry.diff.diffStat))
          .when(Boolean(fullDiffText), (inner) =>
            inner.child(
              renderCopyBtn(t, view, `inbox-review-diff-copy-${b.id}`, fullDiffText, {
                tooltip: "Copy git diff evidence to clipboard",
              }),
            ),
          ),
      ),
    )
    .when(!evEntry?.diff?.diffStat && Boolean(fullDiffText), (d) =>
      d.child(
        h_flex()
          .justify_end()
          .child(
            renderCopyBtn(t, view, `inbox-review-diff-copy-${b.id}`, fullDiffText, {
              tooltip: "Copy git diff evidence to clipboard",
            }),
          ),
      ),
    )
    .when(Boolean(evEntry?.diff?.workingDiffStat), (d) => d.child(div().text_size(10.5).text_color(t.working).child(evEntry.diff.workingDiffStat)))
    .when(diffHunkLines.length > 0, (d) =>
      d.child(
        v_flex()
          .gap(1)
          .children(
            diffHunkLines.slice(0, 60).map((line, li) => {
              const col = line.startsWith("+") && !line.startsWith("+++")
                ? t.done
                : (line.startsWith("-") && !line.startsWith("---")
                  ? t.blocked
                  : (line.startsWith("@@") ? t.accent : t.muted));
              return div().id(`inbox-review-diff-line-${b.id}-${li}`).text_size(10).text_color(col).truncate().child(line || " ");
            }),
          )
          .when(diffHunkLines.length > 60 || evEntry?.hunks?.truncated, (inner) =>
            inner.child(div().text_size(10).text_color(t.dim).child("... (truncated; open Detail or Room drawer for full diff)")),
          ),
      ),
    )
    .when(!evEntry?.loading && !evEntry?.error && !evEntry?.diff?.error && !evEntry?.diff?.diffStat && diffHunkLines.length === 0, (d) =>
      d.child(div().text_size(10.5).text_color(t.dim).child("No diff changes recorded for this worktree.")),
    );
}

function renderReviewCardActions(view, t, state, connectedMachines, ib, b, linkedRun, flags, openBeadDetail) {
  const {
    hasMergeBranch, canMerge, canApprove, machineDown, isUnresolved, mergeArmed, approveArmed, diffExpanded, reqChangesOpen,
    hasMergeQueue, mqItem, mqActive, mqBounced, cardBusy, mergePreviewBusy, mergeExecBusy, mergingNow, approvingNow, queuingNow,
  } = flags;
  const showQueueMerge = (hasMergeBranch || mqActive || mqBounced) && hasMergeQueue && typeof view.client?.enqueueMergeQueue === "function";
  return h_flex()
    .flex_wrap()
    .gap(6)
    .when(Boolean(linkedRun?.worktree || (linkedRun?.repo && linkedRun?.branch)), (el) =>
      el.child(btn(t, `inbox-review-cockpit-${b.id}`, "Review", { disabled: machineDown || isUnresolved, px: 8, py: 4, textSize: 11, tooltip: `Open Review & Merge cockpit for ${b.id}`, onClick: () => openReviewCockpit(b.id, linkedRun?.id || "") })),
    )
    .when(Boolean(linkedRun?.worktree), (el) =>
      el.child(btn(t, `inbox-review-diff-${b.id}`, diffExpanded ? "Hide Diff" : "Diff", { disabled: machineDown || isUnresolved, px: 8, py: 4, textSize: 11, tooltip: diffExpanded ? "Hide inline git diff" : "Inspect inline git diff for this review", onClick: (_e, evCx) => toggleReviewDiff(view, evCx, b, linkedRun) })),
    )
    .when(hasMergeBranch, (el) =>
      el.child(
        btn(
          t,
          `inbox-review-merge-${b.id}`,
          mergeExecBusy
            ? "Merging branch..."
            : (mergePreviewBusy
              ? "Checking merge..."
              : (mergeArmed ? `Confirm merge (${ib.confirmMergeInfo.commitCount})` : "Merge Branch")),
          {
            disabled: !canMerge,
            loading: mergingNow,
            px: 8,
            py: 4,
            textSize: 11,
            tooltip: mergeArmed
              ? `Confirm git merge --no-ff ${ib.confirmMergeInfo.branch} into ${ib.confirmMergeInfo.currentBranch} (${ib.confirmMergeInfo.commitCount} commit(s))`
              : `Preview and confirm merging ${linkedRun.branch} into current branch`,
            onClick: (_e, evCx) => triggerReviewMerge(view, evCx, state, b, linkedRun),
          },
        ),
      ),
    )
    .when(showQueueMerge, (el) =>
      el.child(
        btn(
          t,
          `inbox-review-queue-${b.id}`,
          queuingNow
            ? (mqBounced ? "Re-queuing..." : "Queuing...")
            : (mqActive ? `Queued (${mqItem?.phase || "queued"})` : (mqBounced ? "Retry Queue" : "Queue Merge")),
          {
            disabled: !canMerge || mqActive,
            loading: queuingNow,
            px: 8,
            py: 4,
            textSize: 11,
            tooltip: mqActive ? `Merge queue status: ${mqItem?.status}/${mqItem?.phase}` : "Enqueue onto hub-serialized merge queue (rebase -> verify -> fast-forward)",
            onClick: (_e, evCx) => triggerReviewQueueMerge(view, evCx, b, linkedRun, mqItem),
          },
        ),
      ),
    )
    .child(
      btn(t, `inbox-review-req-changes-${b.id}`, reqChangesOpen ? "Cancel changes" : "Request changes", {
        disabled: !state.hubOnline || !state.bdOnline || cardBusy,
        px: 8,
        py: 4,
        textSize: 11,
        tooltip: linkedRun?.terminal
          ? "Request changes: comment on bead, return to In Progress, and steer worker"
          : "Request changes: comment on bead and return to In Progress",
        onClick: (_e, evCx) => {
          openRequestChanges(ib, b.id);
          evCx.notify();
        },
      }),
    )
    .child(
      btn(
        t,
        `inbox-review-approve-${b.id}`,
        approvingNow
          ? "Checking & closing..."
          : (approveArmed ? "Confirm Approve & Close" : "Approve & Close"),
        {
          primary: !approveArmed,
          danger: approveArmed,
          disabled: !canApprove,
          loading: approvingNow,
          px: 8,
          py: 4,
          textSize: 11,
          tooltip: approveArmed ? "Branch is unmerged; click to close bead without merging" : "Approve work and close this bead as done",
          onClick: (_e, evCx) => triggerReviewApprove(view, evCx, state, connectedMachines, b, linkedRun),
        },
      ),
    )
    .child(btn(t, `inbox-review-detail-${b.id}`, "Detail", { px: 8, py: 4, textSize: 11, tooltip: `Open ${b.id} detail and action dialog`, onClick: () => openBeadDetail(b.id) }));
}

function renderSingleReviewBeadCard(view, t, state, connectedMachines, b, sharedCtx) {
  const { ib, idCtx, allTerms, termsByCanonical, runsByTerminal, profilesBySlug, latestRunsByBead, resolvedAssignments, latestHandoffsByBead, latestMqByBead, hasMergeQueue, openBeadDetail } = sharedCtx;
  const linkedRun = latestRunsByBead[b.id] || null;
  const latestHandoff = latestHandoffsByBead[b.id] || null;
  const mqItem = latestMqByBead[b.id] || null;
  const mqLabel = mqItem ? formatMergeQueueStatusLabel(mqItem) : "";
  const mqActive = Boolean(mqItem && (mqItem.status === "queued" || mqItem.status === "processing"));
  const mqBounced = Boolean(mqItem && mqItem.status === "bounced");
  const ver = latestHandoff?.verification || null;
  const verPassed = isVerificationPassing(latestHandoff);
  const hasVerCmd = Boolean(ver && typeof ver.cmd === "string" && ver.cmd.trim());
  const assignment = resolvedAssignments[b.id] || null;
  const waitRun = linkedRun || (assignment?.lead_addr ? { lead_addr: assignment.lead_addr, terminal: assignment.terminal, agent: assignment.run_agent } : null);
  const effectiveMachine = assignment?.machine || linkedRun?.machine || "";
  const isUnresolved = Boolean((assignment?.identity_state || linkedRun?.identity_state) === "unresolved" || (effectiveMachine && !isCanonicalMachine(effectiveMachine)));
  const machineDown = effectiveMachine ? (isUnresolved || isMachineOffline(effectiveMachine, connectedMachines, idCtx)) : false;
  const reviewKey = `review:${b.id}`;
  const cardBusy = Boolean(ib.askBusy) || isBusyKey(ib, reviewKey, "askBusyKeys");
  const actKind = ib.askActionByKey?.[reviewKey] || "";
  const mergePreviewBusy = cardBusy && actKind === "merge_preview";
  const mergeExecBusy = cardBusy && actKind === "merge";
  const mergingNow = mergePreviewBusy || mergeExecBusy;
  const approvingNow = cardBusy && actKind === "approve";
  const reqSendingNow = cardBusy && actKind === "req_changes";
  const queuingNow = cardBusy && actKind === "queue";
  const hasMergeBranch = Boolean(linkedRun?.branch && linkedRun?.repo);
  const canMerge = hasMergeBranch && !machineDown && !cardBusy;
  const canApprove = state.hubOnline && state.bdOnline && !cardBusy;
  const mergeArmed = Boolean(linkedRun?.branch && ib.confirmMergeBeadId === b.id && ib.confirmMergeInfo && ib.confirmMergeInfo.branch === linkedRun.branch);
  const approveArmed = ib.confirmApproveBeadId === b.id;
  const runMachineLabel = effectiveMachine ? (isUnresolved ? "unresolved" : machineDisplayLabel(effectiveMachine, idCtx)) : "";
  const ownerLabel = assignment ? (assignment.owner || "") : (b.assignee || linkedRun?.agent || "");
  const waitsOnLabel = resolveWaitsOnLabel(waitRun, { idCtx, terms: allTerms, termsByCanonical, runs: state?.runs, runsByTerminal, agentProfiles: state?.agentProfiles, profilesBySlug });
  const evEntry = ib.evidenceByKey?.[`review_bead:${b.id}`] || null;
  const diffCounts = evEntry?.diffCounts || null;
  const diffExpanded = Boolean(ib.expandedDiffBeadIds?.has?.(b.id));
  const reqChangesOpen = ib.requestChangesBeadId === b.id;
  const reviewCopyText = buildReviewCopyText(b, linkedRun, latestHandoff, ver, hasVerCmd, verPassed);

  return v_flex()
    .id(`inbox-review-${b.id}`)
    .flex_none()
    .p(10)
    .gap(6)
    .rounded(8)
    .border_1()
    .border_color(t.done + "60")
    .bg(t.surface)
    .child(renderReviewCardHeader(t, view, b, ownerLabel, diffCounts, waitsOnLabel, mqItem, mqLabel, mqBounced, runMachineLabel, isUnresolved, reviewCopyText, hasMergeBranch))
    .child(div().text_size(12).font_medium().child(truncateText(b.title || b.id, 90)))
    .when(Boolean(linkedRun), (el) =>
      el.child(div().text_size(10.5).text_color(t.muted).truncate().child(`Branch: ${linkedRun.branch || "none"} | Worktree: ${linkedRun.worktree || "none"}`)),
    )
    .when(Boolean(latestHandoff), (el) =>
      el
        .child(
          h_flex()
            .flex_wrap()
            .gap(5)
            .items_center()
            .child(
              div()
                .id(`inbox-review-verify-${b.id}`)
                .px(5)
                .py(1)
                .rounded(4)
                .bg((verPassed ? t.done : t.working) + "18")
                .text_size(10)
                .font_semibold()
                .text_color(verPassed ? t.done : t.working)
                .child(hasVerCmd ? `${verPassed ? "verified" : "verify failed"}: ${truncateText(ver.cmd, 40)} (exit ${ver.exit_code ?? "?"})` : "unverified"),
            )
            .when(Array.isArray(latestHandoff.files) && latestHandoff.files.length > 0, (inner) =>
              inner.child(div().text_size(10).text_color(t.muted).child(`${latestHandoff.files.length} file(s)`)),
            ),
        )
        .when(Boolean(latestHandoff.next), (inner) => inner.child(div().text_size(10.5).text_color(t.muted).truncate().child(`Next: ${latestHandoff.next}`))),
    )
    .when(mergeArmed, (el) =>
      el.child(
        div()
          .id(`inbox-review-merge-preview-${b.id}`)
          .text_size(11)
          .font_medium()
          .text_color(t.working)
          .child(`Merge preview: ${ib.confirmMergeInfo.branch} -> ${ib.confirmMergeInfo.currentBranch} (${ib.confirmMergeInfo.commitCount} commit(s))`),
      ),
    )
    .when(diffExpanded, (el) => el.child(renderReviewCardDiffBox(t, view, b, evEntry)))
    .when(reqChangesOpen && Boolean(ib.requestChangesInput), (el) =>
      el.child(
        h_flex()
          .id(`inbox-review-req-row-${b.id}`)
          .gap(6)
          .items_center()
          .child(
            div()
              .id(`inbox-review-req-wrap-${b.id}`)
              .flex_1()
              .min_w(0)
              .h(28)
              .px(8)
              .flex()
              .items_center()
              .rounded(6)
              .border_1()
              .border_color(ib.requestChangesFocused ? t.accent : t.input)
              .bg(t.background)
              .on_mouse_down("left", (_e, evCx) => { evCx?.stop_propagation?.(); if (!ib.requestChangesFocused) ib.requestChangesInput?.focus?.(); })
              .child(Input.new(ib.requestChangesInput).flex_1().min_w(0).text_size(11).text_color(t.foreground)),
          )
          .child(
            btn(t, `inbox-review-req-send-${b.id}`, reqSendingNow ? "Sending..." : "Send changes", {
              primary: true,
              disabled: cardBusy || !state.hubOnline || !state.bdOnline || !(ib.requestChangesText || "").trim(),
              loading: reqSendingNow,
              px: 8,
              py: 4,
              textSize: 11,
              tooltip: linkedRun?.terminal
                ? "Comment requested changes on bead, return to In Progress, and steer agent"
                : "Comment requested changes on bead and return to In Progress",
              onClick: (_e, evCx) => submitRequestChanges(view, evCx, state, b, linkedRun),
            }),
          )
          .child(
            btn(t, `inbox-review-req-cancel-${b.id}`, "Cancel", {
              px: 7,
              py: 4,
              textSize: 11,
              tooltip: "Close request changes input",
              onClick: (_e, evCx) => { openRequestChanges(ib, b.id); evCx.notify(); },
            }),
          ),
      ),
    )
    .child(
      renderReviewCardActions(
        view,
        t,
        state,
        connectedMachines,
        ib,
        b,
        linkedRun,
        { hasMergeBranch, canMerge, canApprove, machineDown, isUnresolved, mergeArmed, approveArmed, diffExpanded, reqChangesOpen, hasMergeQueue, mqItem, mqActive, mqBounced, cardBusy, mergePreviewBusy, mergeExecBusy, mergingNow, approvingNow, queuingNow },
        openBeadDetail,
      ),
    );
}

export function renderReviewBeadCards(
  view,
  t,
  state,
  connectedMachines,
  reviewBeads,
  latestRunsByBead,
  openBeadDetail,
  assignmentsByBead = null,
  opts = null,
) {
  const sharedCtx = {
    ib: view.inbox,
    idCtx: getIdentityContext(state),
    allTerms: opts?.allTerms !== undefined ? opts.allTerms : (terminals() || []),
    termsByCanonical: opts?.termsByCanonical instanceof Map ? opts.termsByCanonical : null,
    runsByTerminal: opts?.runsByTerminal || null,
    profilesBySlug: opts?.profilesBySlug || null,
    latestRunsByBead,
    resolvedAssignments: assignmentsByBead || indexAssignmentsByBead(state),
    latestHandoffsByBead: opts?.latestHandoffsByBead || indexLatestHandoffsByBead(state?.handoffs),
    latestMqByBead: opts?.latestMqByBead || indexLatestMergeQueueByBead(state?.mergeQueue),
    hasMergeQueue: Boolean(Array.isArray(state?.hubFeatures) && state.hubFeatures.includes("merge_queue")),
    openBeadDetail,
  };
  return reviewBeads.map((b) => renderSingleReviewBeadCard(view, t, state, connectedMachines, b, sharedCtx));
}
