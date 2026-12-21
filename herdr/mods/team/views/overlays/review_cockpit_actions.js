// Action handlers and async diff/preview loaders for Review & Merge cockpit overlay.

import { closeOverlay, terminals, checking } from "herdr";
import { buildTeamSendArgs } from "../../client_contracts.js";
import {
  applyOptimisticBeadColumn,
  beadMatchesColumn,
  clearPendingOverlay,
  commitOverlayInState,
  spliceBeadIntoState,
  updateStateForBeadColumn,
} from "../../client_optimistic.js";
import { bumpDataVersion, getBusySet, runBusyKey, runOptimistic, requestHubRefresh } from "../ui.js";
import {
  getIdentityContext,
  isCanonicalTerminal,
  routeForCanonicalTerminal,
  indexLatestRunsByBead,
  parseUnifiedDiff,
  formatLineCommentBody,
  formatLineSteerMessage,
} from "../helpers.js";

export function resolveCockpitRun(state, beadId, runId) {
  const runs = Array.isArray(state?.runs) ? state.runs : [];
  if (runId) {
    const exact = runs.find((r) => r && r.id === runId);
    if (exact) return exact;
  }
  if (beadId) {
    return indexLatestRunsByBead(runs)[beadId] || null;
  }
  return null;
}

function resolveSteerTarget(state, linkedRun) {
  if (!linkedRun) return "";
  const rawTerm = String(linkedRun.terminal || "").trim();
  if (rawTerm) {
    const idCtx = getIdentityContext(state);
    const allTerms = terminals() || [];
    if (idCtx && isCanonicalTerminal(rawTerm)) {
      const route = routeForCanonicalTerminal(rawTerm, idCtx, allTerms);
      if (route?.ok && route.uiAddress) return route.uiAddress;
    } else if (!isCanonicalTerminal(rawTerm)) {
      return rawTerm;
    }
  }
  return String(linkedRun.agent || "").trim();
}

export function reloadReviewCockpit(view, cx) {
  if (checking()) return;
  const ov = view.overlayState;
  if (!ov || ov.kind !== "review-cockpit") return;
  const state = view.client.snapshot();
  const linkedRun = resolveCockpitRun(state, ov.beadId, ov.runId);
  const targetId = String(linkedRun?.id || ov.runId || ov.beadId || "").trim();
  const seq = (ov.loadSeq = (ov.loadSeq || 0) + 1);

  const canDiff = Boolean(linkedRun && (linkedRun.worktree || (linkedRun.repo && linkedRun.branch)));
  const canPreview = Boolean(targetId && linkedRun?.branch && linkedRun?.repo && typeof view.client?.runTeamCli === "function");

  ov.loadingDiff = canDiff;
  ov.loadingPreview = canPreview;
  ov.diffError = "";
  ov.previewError = "";
  if (canDiff || canPreview) bumpDataVersion();
  if (typeof cx?.notify === "function") cx.notify();
  if (!cx || typeof cx.spawn !== "function") return;

  if (canDiff) {
    cx.spawn(async (asyncCx) => {
      try {
        const bundle = await view.client.inspectRunDiffBundle(linkedRun);
        if (!ov || ov.loadSeq !== seq) return;
        if (!bundle?.ok) {
          ov.diffError = bundle?.error || "Failed to load git diff";
          if (bundle?.statusPorcelain) {
            const parsed = parseUnifiedDiff("", bundle.statusPorcelain);
            ov.diffBundle = bundle;
            ov.parsedDiff = parsed;
            const fileExists = ov.selectedFile === "__all__" || parsed.files.some((f) => f.path === ov.selectedFile);
            if (!fileExists) {
              ov.selectedFile = parsed.files.length > 0 ? parsed.files[0].path : "__all__";
              ov.selectedLine = null;
            }
          } else {
            ov.diffBundle = null;
            ov.parsedDiff = null;
          }
        } else {
          const parsed = parseUnifiedDiff(bundle.rawDiff || "", bundle.statusPorcelain || "");
          ov.diffBundle = bundle;
          ov.parsedDiff = parsed;
          const fileExists = ov.selectedFile === "__all__" || parsed.files.some((f) => f.path === ov.selectedFile);
          if (!fileExists) {
            ov.selectedFile = parsed.files.length > 0 ? parsed.files[0].path : "__all__";
            ov.selectedLine = null;
          }
        }
      } catch (e) {
        if (!ov || ov.loadSeq !== seq) return;
        ov.diffError = String(e?.message || e);
      } finally {
        if (ov && ov.loadSeq === seq) {
          ov.loadingDiff = false;
          bumpDataVersion();
          asyncCx.notify();
        }
      }
    });
  }

  if (canPreview) {
    cx.spawn(async (asyncCx) => {
      try {
        const res = await view.client.runTeamCli(["merge", targetId, "--dry-run", "--json"]);
        if (!ov || ov.loadSeq !== seq) return;
        if (res?.ok && res.data) {
          ov.mergePreview = res.data;
          ov.previewError = "";
        } else {
          ov.mergePreview = res?.data && typeof res.data === "object" ? res.data : null;
          ov.previewError = res?.error || "Merge preview failed";
        }
      } catch (e) {
        if (!ov || ov.loadSeq !== seq) return;
        ov.previewError = String(e?.message || e);
      } finally {
        if (ov && ov.loadSeq === seq) {
          ov.loadingPreview = false;
          bumpDataVersion();
          asyncCx.notify();
        }
      }
    });
  }
}

export function submitLineFeedback(view, evCx, state, bead, linkedRun, { requestChanges = false } = {}) {
  const ov = view.overlayState;
  const actionKey = requestChanges ? "req_changes" : "comment_steer";
  const busySet = getBusySet(ov, "busyKeys");
  if (checking() || ov.busy || busySet?.has("req_changes") || busySet?.has("comment_steer") || !ov.beadId) return;
  const rawText = String(ov.lineCommentText || ov.lineCommentInput?.value?.() || "");
  const cleanText = rawText.trim();
  if (!cleanText) {
    ov.error = requestChanges
      ? "Enter feedback describing the requested changes."
      : "Enter a comment for the selected line or review.";
    evCx.notify();
    return;
  }
  const beadId = ov.beadId;
  const selectedLine = ov.selectedLine;
  const commentBody = formatLineCommentBody(selectedLine, cleanText);
  const steerMsg = formatLineSteerMessage(beadId, selectedLine, cleanText);
  const steerTarget = resolveSteerTarget(state, linkedRun);
  const pendingCommentId = `pending-comment-${Date.now()}`;
  const createdAt = new Date().toISOString();

  const appendComment = (bItem) => {
    if (!bItem || !Array.isArray(bItem.comments)) return bItem;
    return {
      ...bItem,
      comments: [
        ...bItem.comments,
        { id: pendingCommentId, author: "human", text: commentBody, created_at: createdAt, _optimisticPending: true },
      ],
    };
  };

  runOptimistic(view, evCx, {
    entityType: "bead",
    entityId: beadId,
    apply: (bItem) => {
      const next = requestChanges && bead ? applyOptimisticBeadColumn(bItem, "In Progress") : bItem;
      return appendComment(next);
    },
    matchesServer: (bItem) => {
      if (requestChanges && bead) return beadMatchesColumn(bItem, "In Progress");
      return Boolean(
        Array.isArray(bItem?.comments) &&
        bItem.comments.some((c) => String(c?.text || c?.body || "").trim() === commentBody),
      );
    },
    applyState: requestChanges && bead
      ? (draft, clonedMeta) => updateStateForBeadColumn(draft, beadId, "In Progress", clonedMeta)
      : null,
    commitOpts: requestChanges && bead ? { column: "In Progress" } : {},
    detachOnBgHost: true,
    errorTarget: ov,
    errorKey: "error",
    statusKey: "status",
    notifyOnError: (errMsg) => ({
      title: requestChanges ? `Request changes failed (${beadId})` : `Comment failed (${beadId})`,
      body: errMsg,
      level: "error",
    }),
    onOptimisticApplied: () => {
      busySet?.add(actionKey);
      if ((ov.lineCommentText || "").trim() === cleanText) {
        ov.lineCommentText = "";
        if (ov.lineCommentInput && ov.lineCommentInput.value() !== "") {
          ov.lineCommentInput.set_value("");
        }
      }
      if (ov.selectedLine === selectedLine) {
        ov.selectedLine = null;
      }
    },
    mutate: async (sleepOpts) => {
      await view.client.addBeadComment(beadId, commentBody, "human", sleepOpts);
      let updatedBead = null;
      if (requestChanges && bead) {
        updatedBead = await view.client.moveBeadToColumn(bead, "In Progress", sleepOpts);
      }
      let steerNotice = "";
      if (steerTarget && typeof view.client.runTeamCli === "function") {
        const sendRes = await view.client
          .runTeamCli(buildTeamSendArgs({ to: steerTarget, body: steerMsg, mode: "steer", beadId }))
          .catch(() => null);
        if (sendRes?.ok) {
          const verb = sendRes.data?.queued ? "queued steer for" : "steered";
          steerNotice = ` and ${verb} ${linkedRun?.agent || steerTarget}`;
        }
      }
      return { updatedBead, steerNotice };
    },
    onSuccess: async ({ result, registered, sleepOpts }) => {
      busySet?.delete(actionKey);
      const [{ spec, token }] = registered;
      const updatedBead = result?.updatedBead;
      if (updatedBead && updatedBead.id === beadId && updatedBead.status) {
        spliceBeadIntoState(view.client, updatedBead, requestChanges ? { column: "In Progress" } : {});
      } else {
        commitOverlayInState(view.client, spec, token);
      }
      clearPendingOverlay(view.client, spec.entityType, spec.entityId, token);
      ov.status = requestChanges
        ? `Requested changes on ${beadId}${result?.steerNotice || ""}`
        : `Commented on ${beadId}${result?.steerNotice || ""}`;
      if (typeof view.refreshBeadAfterMutation === "function") {
        await view.refreshBeadAfterMutation(beadId, sleepOpts).catch(() => null);
      }
      requestHubRefresh(view);
    },
    onRollback: () => {
      busySet?.delete(actionKey);
      if (!(ov.lineCommentText || "").trim()) {
        ov.lineCommentText = rawText;
        if (ov.lineCommentInput && ov.lineCommentInput.value() !== rawText) {
          ov.lineCommentInput.set_value(rawText);
        }
      }
      if (!ov.selectedLine && selectedLine) {
        ov.selectedLine = selectedLine;
      }
    },
  });
}

export function triggerCockpitMerge(view, evCx, ovId, linkedRun, { closeAfter = false } = {}) {
  const ov = view.overlayState;
  const wantedAction = closeAfter ? "merge_close" : "merge";
  const busySet = getBusySet(ov, "busyKeys");
  if (checking() || ov.busy || busySet?.has("merge") || busySet?.has("merge_close")) return;
  const targetId = String(linkedRun?.id || ov.runId || ov.beadId || "").trim();
  if (!targetId) {
    ov.error = "No run or bead target to merge.";
    evCx.notify();
    return;
  }
  const armed = ov.confirmMergeAction === wantedAction;
  let closed = false;

  runBusyKey(
    evCx,
    ov,
    wantedAction,
    {
      setKey: "busyKeys",
      errorKey: "error",
      statusKey: "status",
      detachOnBgHost: true,
      client: view.client,
      shouldNotify: () => !closed,
      notifyOnError: (errMsg) => ({
        title: `${closeAfter ? "Merge + Close" : "Merge"} failed (${ov.beadId || targetId})`,
        body: errMsg,
        level: "error",
      }),
      onStart: () => {
        ov.mergeStep = armed ? "merge" : "preview";
      },
      onFinally: () => {
        ov.mergeStep = "";
      },
    },
    async (asyncCx, sleepOpts) => {
      try {
        if (!armed) {
          const prevRes = await view.client.runTeamCli(["merge", targetId, "--dry-run", "--json"]);
          if (!prevRes?.ok || !prevRes.data) {
            throw new Error(prevRes?.error || "Merge preview failed");
          }
          ov.mergePreview = prevRes.data;
          const blockers = Array.isArray(prevRes.data.blockers) ? prevRes.data.blockers : [];
          const onlyDirtyWt = blockers.length === 1 && blockers[0]?.code === "dirty_worktree";
          if (blockers.length > 0 && !onlyDirtyWt) {
            ov.confirmMergeAction = "";
            ov.confirmDirtyWorktree = false;
            throw new Error(blockers.map((b) => b.message).join(" "));
          }
          ov.confirmDirtyWorktree = onlyDirtyWt;
          ov.confirmMergeAction = wantedAction;
          const p = prevRes.data;
          ov.status = onlyDirtyWt
            ? `Worktree has uncommitted changes; click Confirm to merge committed branch ${p.branch} -> ${p.into_branch} (${p.commit_count} commit(s)) with --yes.`
            : `Confirm ${closeAfter ? "Merge + Close" : "Merge"}: ${p.branch} -> ${p.into_branch} (${p.commit_count} commit(s)).`;
          return;
        }

        const args = ["merge", targetId, "--json"];
        if (closeAfter) args.push("--close");
        if (ov.confirmDirtyWorktree) args.push("--yes");
        const res = await view.client.runTeamCli(args);
        ov.confirmMergeAction = "";
        ov.confirmDirtyWorktree = false;
        if (!res?.ok) {
          throw new Error(res?.error || "Merge failed");
        }
        const data = res.data || {};
        if (closeAfter && ov.beadId && typeof view.refreshBeadAfterMutation === "function") {
          await view.refreshBeadAfterMutation(ov.beadId, sleepOpts).catch(() => null);
        }
        requestHubRefresh(view);
        if (closeAfter) {
          if (data.closed === false) {
            reloadReviewCockpit(view, asyncCx);
            throw new Error(
              data.verification_gate?.reason ||
              `Merged ${data.branch}, but ${ov.beadId} stayed in ${data.outcome || "review"}.`,
            );
          }
          if (ovId) {
            closed = true;
            closeOverlay(ovId);
          }
          return;
        }
        ov.status = `Merged ${data.branch || linkedRun?.branch} -> ${data.into_branch || "HEAD"}.`;
        reloadReviewCockpit(view, asyncCx);
      } catch (e) {
        ov.confirmMergeAction = "";
        ov.confirmDirtyWorktree = false;
        throw e;
      }
    },
  );
}

export function triggerCockpitQueueAction(view, evCx, linkedRun, beadId, mqItem) {
  const ov = view.overlayState;
  const busySet = getBusySet(ov, "busyKeys");
  if (checking() || ov.busy || busySet?.has("queue")) return;
  const targetId = String(linkedRun?.id || ov.runId || beadId || "").trim();
  if (!targetId) {
    ov.error = "No run or bead target to queue.";
    evCx.notify();
    return;
  }
  const isRetry = mqItem && (mqItem.status === "bounced" || mqItem.status === "cancelled");
  runBusyKey(
    evCx,
    ov,
    "queue",
    {
      setKey: "busyKeys",
      errorKey: "error",
      statusKey: "status",
      detachOnBgHost: true,
      client: view.client,
      notifyOnError: (errMsg) => ({
        title: `Queue merge failed (${beadId || targetId})`,
        body: errMsg,
        level: "error",
      }),
      onStart: () => {
        ov.queueStep = isRetry ? "retry" : "enqueue";
      },
      onFinally: () => {
        ov.queueStep = "";
      },
    },
    async (_asyncCx, sleepOpts) => {
      if (isRetry) {
        const res = await view.client.retryMergeQueue(mqItem.id, {}, sleepOpts);
        ov.status = `Re-queued ${res?.branch || linkedRun?.branch || targetId} in merge queue.`;
      } else {
        const res = await view.client.enqueueMergeQueue(
          { target_id: targetId, close_on_merge: Boolean(beadId) },
          sleepOpts,
        );
        ov.status = `Queued ${res?.branch || linkedRun?.branch || targetId} -> ${res?.base_branch || "main"} in merge queue.`;
      }
      requestHubRefresh(view);
    },
  );
}
