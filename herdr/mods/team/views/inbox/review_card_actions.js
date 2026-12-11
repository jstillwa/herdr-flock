// Action handlers and diff loading for Inbox Awaiting-merge review cards.

import { checking, terminals } from "herdr";
import {
  applyOptimisticBeadColumn,
  beadMatchesColumn,
  clearPendingOverlay,
  commitOverlayInState,
  spliceBeadIntoState,
  updateStateForBeadColumn,
} from "../../client_optimistic.js";
import { getBusySet, runBusyKey, runOptimistic } from "../ui.js";
import {
  previewBranchMerge,
  mergeBranch,
  checkLinkedBranchMergeState,
  getIdentityContext,
  isCanonicalTerminal,
  routeForCanonicalTerminal,
  parseDiffStatCounts,
} from "../helpers.js";

function setAskAction(ib, key, action) {
  if (!ib.askActionByKey) ib.askActionByKey = {};
  ib.askActionByKey[key] = action;
}

function clearAskAction(ib, key) {
  if (ib.askActionByKey) delete ib.askActionByKey[key];
}

export function triggerReviewMerge(view, evCx, state, b, linkedRun) {
  const ib = view.inbox;
  if (checking() || ib.askBusy || !b?.id || !linkedRun?.branch || !linkedRun?.repo) return;
  const idCtx = getIdentityContext(state);
  const branch = String(linkedRun.branch).trim();
  const mergeArmed = Boolean(
    ib.confirmMergeBeadId === b.id &&
    ib.confirmMergeInfo &&
    ib.confirmMergeInfo.branch === branch,
  );
  const confirmInfo = mergeArmed ? ib.confirmMergeInfo : null;
  ib.confirmForceCleanRunId = "";
  ib.confirmApproveBeadId = "";
  if (!confirmInfo) {
    ib.confirmMergeBeadId = "";
    ib.confirmMergeInfo = null;
  }
  const key = `review:${b.id}`;
  runBusyKey(
    evCx,
    ib,
    key,
    {
      setKey: "askBusyKeys",
      errorKey: "askError",
      statusKey: "askStatus",
      onStart: () => setAskAction(ib, key, confirmInfo ? "merge" : "merge_preview"),
      onFinally: () => clearAskAction(ib, key),
    },
    async (_asyncCx, sleepOpts) => {
      try {
        if (!confirmInfo) {
          const preview = await previewBranchMerge(linkedRun, idCtx);
          if (!preview.ok) {
            ib.askError = preview.error;
            return;
          }
          ib.confirmMergeBeadId = b.id;
          ib.confirmMergeInfo = { beadId: b.id, ...preview };
          ib.askStatus = `Confirm merge: ${preview.branch} -> ${preview.currentBranch} (${preview.commitCount} commit(s)). Click Confirm merge to proceed.`;
          return;
        }
        const merged = await mergeBranch(linkedRun, branch, idCtx);
        ib.confirmMergeBeadId = "";
        ib.confirmMergeInfo = null;
        if (!merged.ok) {
          ib.askError = merged.error;
          return;
        }
        ib.askStatus = `Merged ${merged.branch} -> ${confirmInfo.currentBranch} in ${merged.repo}. Click Approve & Close to close ${b.id}.`;
        if (typeof view.refreshHubAfterMutation === "function") {
          await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
        } else {
          view.bumpRefresh();
        }
      } catch (e) {
        ib.confirmMergeBeadId = "";
        ib.confirmMergeInfo = null;
        throw e;
      }
    },
  );
}

export function triggerReviewApprove(view, evCx, state, connectedMachines, b, linkedRun) {
  const ib = view.inbox;
  if (checking() || ib.askBusy || !b?.id) return;
  const idCtx = getIdentityContext(state);
  const forceApprove = ib.confirmApproveBeadId === b.id;
  ib.confirmForceCleanRunId = "";
  ib.confirmMergeBeadId = "";
  ib.confirmMergeInfo = null;
  if (!forceApprove) ib.confirmApproveBeadId = "";
  const key = `review:${b.id}`;
  runBusyKey(
    evCx,
    ib,
    key,
    {
      setKey: "askBusyKeys",
      errorKey: "askError",
      statusKey: "askStatus",
      onStart: () => setAskAction(ib, key, "approve"),
      onFinally: () => clearAskAction(ib, key),
    },
    async (_asyncCx, sleepOpts) => {
      try {
        if (!forceApprove && linkedRun?.branch && linkedRun?.repo) {
          const mergeState = await checkLinkedBranchMergeState(linkedRun, connectedMachines, idCtx);
          if (mergeState.unmerged) {
            ib.confirmApproveBeadId = b.id;
            ib.askError = mergeState.message;
            return;
          }
        }
        const res = await view.client.runTeamCli(["complete", b.id, "--outcome", "done", "--json"]);
        ib.confirmApproveBeadId = "";
        if (!res?.ok) {
          ib.askError = res?.error || "Approve failed";
          return;
        }
        if (res?.data?.outcome && res.data.outcome !== "done") {
          ib.askError =
            res.data?.verification_gate?.reason ||
            `Passing verification required for done; ${b.id} landed in ${res.data.outcome}.`;
          if (typeof view.refreshBeadAfterMutation === "function") {
            await view.refreshBeadAfterMutation(b.id, sleepOpts).catch(() => null);
          }
          if (typeof view.refreshHubAfterMutation === "function") {
            await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
          } else {
            view.bumpRefresh();
          }
          return;
        }
        ib.askStatus = `Closed bead ${b.id}`;
        if (typeof view.refreshBeadAfterMutation === "function") {
          await view.refreshBeadAfterMutation(b.id, sleepOpts).catch(() => null);
        }
        if (typeof view.refreshHubAfterMutation === "function") {
          await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
        } else {
          view.bumpRefresh();
        }
      } catch (e) {
        ib.confirmApproveBeadId = "";
        throw e;
      }
    },
  );
}

export function scheduleLoadReviewDiff(view, cx, b, linkedRun, includeHunks = false) {
  if (checking() || !b?.id || !linkedRun?.worktree) return;
  const ib = view.inbox;
  if (!ib.evidenceByKey) ib.evidenceByKey = {};
  const key = `review_bead:${b.id}`;
  const entry = ib.evidenceByKey[key] || {};
  const now = Date.now();
  const hasDiff = Boolean(entry.diff) && (now - (entry.fetchedAt || 0) < 30000);
  const hasHunks = !includeHunks || (Boolean(entry.hunks) && (now - (entry.hunksFetchedAt || 0) < 30000));
  if (entry.loading || (hasDiff && hasHunks)) return;
  const seq = (entry.seq || 0) + 1;
  ib.evidenceByKey[key] = { ...entry, loading: true, seq };
  if (!cx || typeof cx.spawn !== "function") return;
  cx.spawn(async (asyncCx) => {
    try {
      const diff = hasDiff
        ? entry.diff
        : (typeof view.client?.inspectRunDiff === "function"
          ? await view.client.inspectRunDiff(linkedRun)
          : null);
      let hunks = entry.hunks || null;
      let hunksFetchedAt = entry.hunksFetchedAt || 0;
      if (includeHunks && !hasHunks && typeof view.client?.inspectRunDiffHunks === "function") {
        hunks = await view.client.inspectRunDiffHunks(linkedRun, { maxLines: 140 });
        hunksFetchedAt = Date.now();
      }
      if (ib.evidenceByKey[key]?.seq === seq) {
        ib.evidenceByKey[key] = {
          ...ib.evidenceByKey[key],
          loading: false,
          diff,
          diffCounts: parseDiffStatCounts(diff),
          hunks,
          fetchedAt: hasDiff ? entry.fetchedAt : Date.now(),
          hunksFetchedAt,
        };
      }
    } catch (e) {
      if (ib.evidenceByKey[key]?.seq === seq) {
        ib.evidenceByKey[key] = {
          ...ib.evidenceByKey[key],
          loading: false,
          error: String(e?.message || e),
        };
      }
    } finally {
      asyncCx.notify();
    }
  });
}

export function toggleReviewDiff(view, evCx, b, linkedRun) {
  const ib = view.inbox;
  if (!(ib.expandedDiffBeadIds instanceof Set)) ib.expandedDiffBeadIds = new Set();
  if (ib.expandedDiffBeadIds.has(b.id)) {
    ib.expandedDiffBeadIds.delete(b.id);
    evCx.notify();
    return;
  }
  ib.expandedDiffBeadIds.add(b.id);
  scheduleLoadReviewDiff(view, evCx, b, linkedRun, true);
  evCx.notify();
}

export function openRequestChanges(ib, beadId) {
  if (!ib || !beadId) return;
  if (!ib.requestChangesDraftsByBead) ib.requestChangesDraftsByBead = {};
  if (ib.requestChangesBeadId && ib.requestChangesBeadId !== beadId) {
    ib.requestChangesDraftsByBead[ib.requestChangesBeadId] = ib.requestChangesText || "";
  }
  if (ib.requestChangesBeadId === beadId) {
    ib.requestChangesDraftsByBead[beadId] = ib.requestChangesText || "";
    ib.requestChangesBeadId = "";
    ib.requestChangesText = "";
    if (ib.requestChangesInput && ib.requestChangesInput.value() !== "") {
      ib.requestChangesInput.set_value("");
    }
    return;
  }
  const nextDraft = ib.requestChangesDraftsByBead[beadId] || "";
  ib.requestChangesBeadId = beadId;
  ib.requestChangesText = nextDraft;
  if (ib.requestChangesInput) {
    if (ib.requestChangesInput.value() !== nextDraft) {
      ib.requestChangesInput.set_value(nextDraft);
    }
    ib.requestChangesInput.focus();
  }
}

export function submitRequestChanges(view, evCx, state, b, linkedRun) {
  const ib = view.inbox;
  if (checking() || ib.askBusy || !b?.id) return;
  const key = `review:${b.id}`;
  const busySet = getBusySet(ib, "askBusyKeys");
  if (busySet?.has(key)) return;
  const rawFeedback = String(ib.requestChangesText || ib.requestChangesInput?.value?.() || "");
  const feedback = rawFeedback.trim();
  if (!feedback) {
    ib.askError = "Enter feedback describing the requested changes.";
    evCx.notify();
    return;
  }

  const commentText = `Changes requested: ${feedback}`;
  const pendingCommentId = `pending-comment-${Date.now()}`;
  const createdAt = new Date().toISOString();

  runOptimistic(view, evCx, {
    entityType: "bead",
    entityId: b.id,
    apply: (beadItem) => {
      const moved = applyOptimisticBeadColumn(beadItem, "In Progress");
      if (!moved || !Array.isArray(moved.comments)) return moved;
      return {
        ...moved,
        comments: [
          ...moved.comments,
          { id: pendingCommentId, author: "human", text: commentText, created_at: createdAt, _optimisticPending: true },
        ],
      };
    },
    matchesServer: (beadItem) => beadMatchesColumn(beadItem, "In Progress"),
    applyState: (draft, clonedMeta) => updateStateForBeadColumn(draft, b.id, "In Progress", clonedMeta),
    commitOpts: { column: "In Progress" },
    detachOnBgHost: true,
    errorTarget: ib,
    errorKey: "askError",
    statusKey: "askStatus",
    notifyOnError: (errMsg) => ({
      title: `Request changes failed (${b.id})`,
      body: errMsg,
      level: "error",
    }),
    onOptimisticApplied: () => {
      busySet?.add(key);
      setAskAction(ib, key, "req_changes");
      if (ib.requestChangesDraftsByBead) delete ib.requestChangesDraftsByBead[b.id];
      if (ib.requestChangesBeadId === b.id) {
        ib.requestChangesBeadId = "";
        ib.requestChangesText = "";
        if (ib.requestChangesInput && ib.requestChangesInput.value() !== "") {
          ib.requestChangesInput.set_value("");
        }
      }
    },
    mutate: async (sleepOpts) => {
      await view.client.addBeadComment(b.id, commentText, "human", sleepOpts);
      const updatedBead = await view.client.moveBeadToColumn(b, "In Progress", sleepOpts);
      let routedNotice = "";
      if (linkedRun?.terminal && typeof view.client.runTeamCli === "function") {
        const idCtx = getIdentityContext(state);
        const allTerms = terminals() || [];
        const termRoute = idCtx && isCanonicalTerminal(linkedRun.terminal)
          ? routeForCanonicalTerminal(linkedRun.terminal, idCtx, allTerms)
          : null;
        const target = termRoute?.ok ? termRoute.uiAddress : (!isCanonicalTerminal(linkedRun.terminal) ? linkedRun.terminal : "");
        if (target) {
          const sendRes = await view.client
            .runTeamCli(["send", target, `Changes requested on ${b.id}: ${feedback}`, "--bead", b.id, "--json"])
            .catch(() => null);
          if (sendRes?.ok) {
            routedNotice = ` and notified ${linkedRun.agent || target}`;
          }
        }
      }
      return { updatedBead, routedNotice };
    },
    onSuccess: async ({ result, registered, sleepOpts }) => {
      busySet?.delete(key);
      clearAskAction(ib, key);
      const [{ spec, token }] = registered;
      const updatedBead = result?.updatedBead;
      if (updatedBead && updatedBead.id === b.id && updatedBead.status) {
        spliceBeadIntoState(view.client, updatedBead, { column: "In Progress" });
      } else {
        commitOverlayInState(view.client, spec, token);
      }
      clearPendingOverlay(view.client, spec.entityType, spec.entityId, token);
      ib.askStatus = `Requested changes on ${b.id}${result?.routedNotice || ""}`;
      if (typeof view.refreshBeadAfterMutation === "function") {
        await view.refreshBeadAfterMutation(b.id, sleepOpts).catch(() => null);
      }
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
    onRollback: () => {
      busySet?.delete(key);
      clearAskAction(ib, key);
      if (!ib.requestChangesDraftsByBead) ib.requestChangesDraftsByBead = {};
      if (!(ib.requestChangesDraftsByBead[b.id] || "").trim()) {
        ib.requestChangesDraftsByBead[b.id] = rawFeedback;
      }
      if (!ib.requestChangesBeadId) {
        ib.requestChangesBeadId = b.id;
        ib.requestChangesText = rawFeedback;
        if (ib.requestChangesInput && ib.requestChangesInput.value() !== rawFeedback) {
          ib.requestChangesInput.set_value(rawFeedback);
        }
      }
    },
  });
}

export function triggerReviewQueueMerge(view, evCx, b, linkedRun, mqItem) {
  const ib = view.inbox;
  if (checking() || ib.askBusy) return;
  const targetId = String(linkedRun?.id || b?.id || "").trim();
  if (!targetId) return;
  const isRetry = mqItem && (mqItem.status === "bounced" || mqItem.status === "cancelled");
  const key = `review:${b.id}`;
  runBusyKey(
    evCx,
    ib,
    key,
    {
      setKey: "askBusyKeys",
      errorKey: "askError",
      statusKey: "askStatus",
      onStart: () => setAskAction(ib, key, "queue"),
      onFinally: () => clearAskAction(ib, key),
    },
    async (_asyncCx, sleepOpts) => {
      if (isRetry) {
        await view.client.retryMergeQueue(mqItem.id, {}, sleepOpts);
        ib.askStatus = `Re-queued ${b.id} in merge queue.`;
      } else {
        await view.client.enqueueMergeQueue({ target_id: targetId, close_on_merge: true }, sleepOpts);
        ib.askStatus = `Queued ${b.id} (${linkedRun?.branch || "branch"}) in hub merge queue.`;
      }
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
  );
}
