// Stalled runs, Needs You beads, Awaiting merge beads, and Waiting Parent cards for Inbox Ask Me.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { run, openOverlay, checking, terminals } from "herdr";
import {
  applyOptimisticBeadColumn,
  beadMatchesColumn,
  clearPendingOverlay,
  commitOverlayInState,
  spliceBeadIntoState,
  updateStateForBeadColumn,
} from "../../client_optimistic.js";
import {
  btn,
  bumpDataVersion,
  getBusySet,
  hasPendingOverlay,
  isBusyKey,
  renderCopyBtn,
  renderCopyableErrorBanner,
  runBusyKey,
  runOptimistic,
} from "../ui.js";
import {
  focusAgentInRoom,
  isMachineOffline,
  formatPriority,
  priorityColor,
  truncateText,
  formatShortTime,
  formatUnmergedCleanMessage,
  getIdentityContext,
  hasFailedLabel,
  hasHubFeature,
  hasNeedsHumanLabel,
  isCanonicalMachine,
  isCanonicalTerminal,
  machineDisplayLabel,
  routeForCanonicalTerminal,
} from "../helpers.js";
import { renderTriageProposalBlock, triggerShepherdTriage } from "./copilot_cards.js";

export {
  triggerRetryFailedMessage,
  triggerDismissFailedMessage,
  renderFailedMessageCards,
  renderLaunchFailureCards,
} from "./failed_cards.js";

export {
  triggerReviewMerge,
  triggerReviewApprove,
  scheduleLoadReviewDiff,
  toggleReviewDiff,
  openRequestChanges,
  submitRequestChanges,
  renderReviewBeadCards,
} from "./review_card.js";

export function triggerCleanStalledRun(view, evCx, r) {
  const ib = view.inbox;
  if (checking() || ib.askBusy || !r?.id) return;
  const forceYes = ib.confirmForceCleanRunId === r.id;
  ib.confirmMergeBeadId = "";
  ib.confirmMergeInfo = null;
  ib.confirmApproveBeadId = "";
  if (!forceYes) ib.confirmForceCleanRunId = "";
  runBusyKey(
    evCx,
    ib,
    `clean:${r.id}`,
    {
      setKey: "askBusyKeys",
      errorKey: "askError",
      statusKey: "askStatus",
      detachOnBgHost: true,
      client: view.client,
      onStart: () => bumpDataVersion(),
      onFinally: () => bumpDataVersion(),
    },
    async (_asyncCx, sleepOpts) => {
      try {
        const args = ["clean", r.id, "--json"];
        if (forceYes) args.push("--yes");
        const res = await view.client.runTeamCli(args);
        if (!res?.ok) {
          if (res?.data?.error === "unmerged_work" && !forceYes) {
            ib.confirmForceCleanRunId = r.id;
            ib.askError = await formatUnmergedCleanMessage(view, r, res.data);
          } else {
            if (forceYes) ib.confirmForceCleanRunId = "";
            ib.askError = res?.error || "Clean failed";
          }
          bumpDataVersion();
          return;
        }
        ib.confirmForceCleanRunId = "";
        ib.askStatus = `Cleaned worktree for ${r.id}`;
        bumpDataVersion();
        if (typeof view.refreshHubAfterMutation === "function") {
          await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
        } else {
          view.bumpRefresh();
        }
      } catch (e) {
        if (forceYes) ib.confirmForceCleanRunId = "";
        bumpDataVersion();
        throw e;
      }
    },
  );
}

export function renderStalledRunCards(view, t, state, connectedMachines, stalledRuns, beadsById, triageByRun = null, opts = null) {
  const ib = view.inbox;
  const idCtx = getIdentityContext(state);
  const termsLookup = opts?.termsLookup || opts?.allTerms || terminals() || [];
  const hasCopilot = hasHubFeature(state, "shepherd_copilot");
  return stalledRuns.map((r) => {
    const bead = r.bead_id ? (beadsById[r.bead_id] || null) : null;
    const triageProp = triageByRun ? (triageByRun[r.id] || null) : null;
    const triageBlock = triageProp ? renderTriageProposalBlock(view, t, state, triageProp) : null;
    const isUnresolved =
      r.identity_state === "unresolved" ||
      !isCanonicalMachine(r.machine) ||
      (Boolean(r.terminal) && !isCanonicalTerminal(r.terminal));
    const displayMachine = isUnresolved ? "unresolved" : machineDisplayLabel(r.machine, idCtx);
    const machineDown = isUnresolved || isMachineOffline(r.machine, connectedMachines, idCtx);
    const termRoute = !isUnresolved && r.terminal && idCtx
      ? routeForCanonicalTerminal(r.terminal, idCtx, termsLookup)
      : null;
    const peekTarget = termRoute?.ok ? termRoute.uiAddress : "";
    const canResume = state.hubOnline && (!r.bead_id || state.bdOnline) && (isUnresolved || !machineDown);
    const stallCopyText = [
      `[${r.status}] ${r.bead_id || "(ad-hoc)"} ${bead?.title || r.agent} (${displayMachine})`,
      `Agent: ${r.agent} | Run: ${r.id}${r.terminal ? " | Terminal: " + r.terminal : ""}`,
      r.error ? `Error: ${r.error}` : "",
    ].filter(Boolean).join("\n");
    return v_flex()
      .id(`inbox-run-${r.id}`)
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
          .items_center()
          .child(div().px(5).py(1).rounded(4).bg(t.blocked + "22").text_size(10).font_semibold().text_color(t.blocked).child(r.status))
          .child(div().text_size(11.5).font_semibold().text_color(t.accent).child(r.bead_id || "(ad-hoc)"))
          .child(div().text_size(11.5).text_color(t.foreground).truncate().child(bead?.title || r.agent))
          .child(div().ml_auto().px(5).py(1).rounded(4).bg(t.raised).text_size(10).text_color(isUnresolved ? t.working : t.muted).child(displayMachine))
          .child(
            renderCopyBtn(t, view, `inbox-run-copy-${r.id}`, stallCopyText, {
              tooltip: "Copy stalled run details to clipboard",
            }),
          ),
      )
      .child(div().text_size(11).text_color(t.muted).child(`Agent: ${r.agent} | Run: ${r.id}${r.terminal ? " | Terminal: " + r.terminal : ""}`))
      .child(
        h_flex()
          .gap(6)
          .when(Boolean(peekTarget), (el) =>
            el.child(
              btn(t, `inbox-run-peek-${r.id}`, "Peek", {
                px: 8,
                py: 4,
                textSize: 11,
                tooltip: "Peek at recent terminal output for this run",
                onClick: () => run("terminal.peek", { terminal: peekTarget }),
              }),
            ),
          )
          .child(
            btn(t, `inbox-run-resume-${r.id}`, "Resume", {
              primary: true,
              disabled: !canResume,
              px: 8,
              py: 4,
              textSize: 11,
              tooltip: "Open Spawn Agent dialog to resume this run",
              onClick: () =>
                openOverlay({
                  mod: "team",
                  kind: "dialog",
                  width: 580,
                  height: 740,
                  props: {
                    role: "overlay",
                    overlayKind: "spawn-agent",
                    beadId: r.bead_id || "",
                    agentSlug: r.agent,
                    machine: isUnresolved ? undefined : displayMachine,
                    repo: r.repo || undefined,
                  },
                }),
            }),
          )
          .when(Boolean(r.worktree_kept), (el) => {
            const confirmClean = ib.confirmForceCleanRunId === r.id;
            const cleanBusy = isBusyKey(ib, `clean:${r.id}`, "askBusyKeys");
            return el.child(
              btn(
                t,
                `inbox-run-clean-${r.id}`,
                cleanBusy ? "Cleaning..." : (confirmClean ? "Confirm force clean" : "Clean worktree"),
                {
                  danger: confirmClean,
                  disabled: Boolean(ib.askBusy) || cleanBusy || !state.hubOnline || isUnresolved || machineDown,
                  loading: cleanBusy,
                  px: 8,
                  py: 4,
                  textSize: 11,
                  tooltip: confirmClean
                    ? "Force remove worktree and branch even with uncommitted or unmerged changes (--yes)"
                    : "Remove kept git worktree for this finished run if clean",
                  onClick: (_e, evCx) => triggerCleanStalledRun(view, evCx, r),
                },
              ),
            );
          })
          .when(hasCopilot && !triageBlock, (el) =>
            el.child(
              btn(t, `inbox-run-triage-${r.id}`, isBusyKey(ib, `triage:${r.bead_id || r.id}`, "askBusyKeys") ? "Triaging..." : "Triage (Shepherd)", {
                disabled: Boolean(ib.askBusy) || isBusyKey(ib, `triage:${r.bead_id || r.id}`, "askBusyKeys") || !state.hubOnline,
                px: 8,
                py: 4,
                textSize: 11,
                tooltip: "Ask Shepherd to inspect logs and propose Retry, Reassign, or Split",
                onClick: (_e, evCx) => triggerShepherdTriage(view, evCx, state, { runId: r.id, beadId: r.bead_id || "" }),
              }),
            ),
          ),
      )
      .when(Boolean(triageBlock), (el) => el.child(triageBlock));
  });
}

export function triggerNeedsYouBeadAction(view, evCx, state, b, action) {
  const ib = view?.inbox;
  if (checking() || !ib || !view?.client || !b?.id || !state?.bdOnline) return;
  const busyKey = `needs:${b.id}`;
  if (ib.askBusy || isBusyKey(ib, busyKey, "askBusyKeys") || hasPendingOverlay(view.client, "bead", b.id)) return;
  if (action === "close" && ib.confirmCloseNeedsBeadId !== b.id) {
    ib.confirmCloseNeedsBeadId = b.id;
    ib.confirmMergeBeadId = "";
    ib.confirmMergeInfo = null;
    ib.confirmApproveBeadId = "";
    ib.confirmForceCleanRunId = "";
    evCx?.notify?.();
    return;
  }
  ib.confirmCloseNeedsBeadId = "";
  const targetCol = action === "close" ? "Done" : "Ready";
  const busySet = getBusySet(ib, "askBusyKeys");
  const prevAttentionKey = ib.selectedAttentionKey || "";
  runOptimistic(view, evCx, {
    entityType: "bead",
    entityId: b.id,
    detachOnBgHost: true,
    apply: (item) => applyOptimisticBeadColumn(item, targetCol),
    matchesServer: (item) => beadMatchesColumn(item, targetCol),
    applyState: (draft, clonedMeta) => updateStateForBeadColumn(draft, b.id, targetCol, clonedMeta),
    commitOpts: { column: targetCol },
    errorTarget: ib,
    errorKey: "askError",
    statusKey: "askStatus",
    onOptimisticApplied: () => {
      busySet?.add(busyKey);
      if (prevAttentionKey === `needs_you_bead:${b.id}` || prevAttentionKey === `crash:${b.id}`) {
        ib.selectedAttentionKey = "";
      }
    },
    mutate: (sleepOpts) => (action === "close"
      ? view.client.closeBead(b.id, "Closed from Inbox", sleepOpts)
      : view.client.moveBeadToColumn(b, "Ready", sleepOpts)),
    onSuccess: async ({ result, registered, sleepOpts }) => {
      busySet?.delete(busyKey);
      const [{ spec, token }] = registered;
      if (result && result.id === b.id && result.status) {
        spliceBeadIntoState(view.client, result, { column: targetCol });
      } else {
        commitOverlayInState(view.client, spec, token);
      }
      clearPendingOverlay(view.client, spec.entityType, spec.entityId, token);
      ib.askStatus = action === "close" ? `Closed ${b.id}` : `Moved ${b.id} to Ready`;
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
      busySet?.delete(busyKey);
      if (prevAttentionKey === `needs_you_bead:${b.id}` || prevAttentionKey === `crash:${b.id}`) {
        ib.selectedAttentionKey = prevAttentionKey;
      }
    },
    notifyOnError: (errMsg) => ({
      title: action === "close" ? `Close failed (${b.id})` : `Move to Ready failed (${b.id})`,
      body: errMsg,
      level: "error",
    }),
  });
}

function resolveNeedsLiveRoomAddr(assignment, idCtx, termsLookup) {
  if (!assignment?.terminal_live || !assignment.terminal) return "";
  const raw = String(assignment.terminal).trim();
  if (!raw) return "";
  if (!isCanonicalTerminal(raw)) return raw;
  if (!idCtx) return "";
  const route = routeForCanonicalTerminal(raw, idCtx, termsLookup || []);
  return route?.ok && route.uiAddress ? route.uiAddress : "";
}

function renderNeedsYouCardActions(t, view, effState, b, { liveRoomAddr, idCtx, allTerms, canMutate, bdOnline, cardBusy, closeArmed, openBeadDetail }) {
  return h_flex()
    .flex_wrap()
    .gap(6)
    .items_center()
    .when(Boolean(liveRoomAddr), (el) =>
      el.child(
        btn(t, `inbox-needs-room-${b.id}`, "Open Room", {
          px: 8,
          py: 4,
          textSize: 11,
          tooltip: `Focus live agent terminal ${liveRoomAddr} in Room`,
          onClick: (_e, evCx) =>
            focusAgentInRoom(liveRoomAddr, evCx, {
              identityContext: idCtx,
              terminals: Array.isArray(allTerms) ? allTerms : (terminals() || []),
            }),
        }),
      ),
    )
    .when(canMutate, (el) =>
      el.child(
        btn(t, `inbox-needs-ready-${b.id}`, cardBusy ? "Updating..." : "Move to Ready", {
          primary: true,
          disabled: cardBusy || !bdOnline,
          px: 8,
          py: 4,
          textSize: 11,
          tooltip: `Clear stage labels on ${b.id} and return it to Ready`,
          onClick: (_e, evCx) => triggerNeedsYouBeadAction(view, evCx, effState || {}, b, "ready"),
        }),
      ),
    )
    .when(canMutate, (el) =>
      el.child(
        btn(t, `inbox-needs-close-${b.id}`, closeArmed ? "Confirm Close" : "Close", {
          danger: closeArmed,
          disabled: cardBusy || !bdOnline,
          px: 8,
          py: 4,
          textSize: 11,
          tooltip: closeArmed
            ? `Confirm closing ${b.id} as done from Inbox`
            : `Close ${b.id} as done (click twice to confirm)`,
          onClick: (_e, evCx) => triggerNeedsYouBeadAction(view, evCx, effState || {}, b, "close"),
        }),
      ),
    )
    .child(
      btn(t, `inbox-needs-open-${b.id}`, "Open Detail", {
        px: 8,
        py: 4,
        textSize: 11,
        tooltip: `Open ${b.id} detail and action dialog`,
        onClick: () => openBeadDetail(b.id),
      }),
    );
}

export function renderNeedsYouBeadCards(t, needsYouBeads, openBeadDetail, assignmentsByBead = null, view = null, opts = null) {
  const ib = view?.inbox || null;
  const effState = opts?.state || view?.client?.state || null;
  const idCtx = effState ? getIdentityContext(effState) : null;
  const termsLookup = opts?.termsLookup || opts?.allTerms || null;
  const canMutate = Boolean(view?.client && ib);
  const bdOnline = effState ? effState.bdOnline !== false : true;
  return needsYouBeads.map((b) => {
    const assignment = assignmentsByBead ? assignmentsByBead[b.id] : null;
    const ownerLabel = assignment ? (assignment.owner || "") : (b.assignee || "");
    const stateLabel = assignment?.state ? String(assignment.state).replace(/_/g, " ") : "";
    const liveRoomAddr = resolveNeedsLiveRoomAddr(assignment, idCtx, termsLookup);
    const busyKey = `needs:${b.id}`;
    const cardBusy = Boolean(ib && (ib.askBusy || isBusyKey(ib, busyKey, "askBusyKeys") || (view?.client && hasPendingOverlay(view.client, "bead", b.id))));
    const closeArmed = Boolean(ib && ib.confirmCloseNeedsBeadId === b.id);
    const needsCopyText = [
      `[${formatPriority(b.priority)}] ${b.id}: ${b.title || b.id}`,
      ownerLabel ? `owner: ${ownerLabel}` : "",
      stateLabel ? `state: ${stateLabel}` : "",
      b.description ? String(b.description).trim() : "",
    ].filter(Boolean).join("\n");
    return v_flex()
      .id(`inbox-needs-${b.id}`)
      .flex_none()
      .p(10)
      .gap(6)
      .rounded(8)
      .border_1()
      .border_color(t.blocked + "50")
      .bg(t.surface)
      .child(
        h_flex()
          .gap(6)
          .items_center()
          .child(
            div()
              .px(5)
              .py(1)
              .rounded(4)
              .bg(priorityColor(t, b.priority) + "22")
              .text_size(10)
              .font_semibold()
              .text_color(priorityColor(t, b.priority))
              .child(formatPriority(b.priority)),
          )
          .child(div().text_size(11.5).font_semibold().text_color(t.accent).child(b.id))
          .child(
            div()
              .px(5)
              .py(1)
              .rounded(4)
              .bg(t.blocked + "20")
              .text_size(10)
              .font_semibold()
              .text_color(t.blocked)
              .child(hasFailedLabel(b.labels) && !hasNeedsHumanLabel(b.labels) ? "FAILED" : "NEEDS HUMAN"),
          )
          .when(Boolean(ownerLabel), (el) =>
            el.child(
              div()
                .id(`inbox-needs-owner-${b.id}`)
                .px(5)
                .py(1)
                .rounded(4)
                .bg(t.accent + "1E")
                .text_size(10)
                .font_semibold()
                .text_color(t.accent)
                .child(`owner: ${ownerLabel}`),
            ),
          )
          .when(Boolean(stateLabel), (el) =>
            el.child(
              div()
                .id(`inbox-needs-state-${b.id}`)
                .px(5)
                .py(1)
                .rounded(4)
                .bg(t.raised)
                .text_size(10)
                .text_color(t.muted)
                .child(stateLabel),
            ),
          )
          .child(div().flex_1())
          .child(
            renderCopyBtn(t, view, `inbox-needs-copy-${b.id}`, needsCopyText, {
              tooltip: "Copy bead alert details to clipboard",
            }),
          ),
      )
      .child(div().text_size(12).font_medium().child(truncateText(b.title || b.id, 90)))
      .when(Array.isArray(b.labels) && b.labels.length > 0, (el) =>
        el.child(
          h_flex()
            .flex_wrap()
            .gap(5)
            .items_center()
            .children(
              b.labels.map((lbl, idx) =>
                div().id(`inbox-needs-${b.id}-lbl-${idx}`).px(5).py(1).rounded(4).bg(t.raised).text_size(10).text_color(t.muted).child(lbl),
              ),
            ),
        ),
      )
      .child(
        renderNeedsYouCardActions(t, view, effState, b, {
          liveRoomAddr,
          idCtx,
          allTerms: opts?.allTerms,
          canMutate,
          bdOnline,
          cardBusy,
          closeArmed,
          openBeadDetail,
        }),
      );
  });
}

export function triggerDismissChainEscalation(view, evCx, state, cr) {
  const ib = view.inbox;
  if (
    checking() ||
    !state.hubOnline ||
    !cr?.id ||
    isBusyKey(ib, `chain:${cr.id}`, "askBusyKeys") ||
    hasPendingOverlay(view.client, "chainRun", cr.id)
  ) {
    return;
  }
  const busySet = getBusySet(ib, "askBusyKeys");
  const prevAttentionKey = ib.selectedAttentionKey || "";
  runOptimistic(view, evCx, {
    entityType: "chainRun",
    entityId: cr.id,
    detachOnBgHost: true,
    apply: (item) => (item ? { ...item, status: "stopped" } : item),
    matchesServer: (srv) => !srv || (srv.status !== "escalated" && srv.status !== "halted"),
    errorTarget: ib,
    errorKey: "askError",
    statusKey: "askStatus",
    onOptimisticApplied: () => {
      busySet?.add(`chain:${cr.id}`);
      if (prevAttentionKey === `chain_escalation:${cr.id}`) {
        ib.selectedAttentionKey = "";
      }
    },
    mutate: (sleepOpts) => view.client.stopChainRun(cr.id, sleepOpts),
    onSuccess: async ({ registered, sleepOpts }) => {
      busySet?.delete(`chain:${cr.id}`);
      for (const { spec, token } of registered) {
        commitOverlayInState(view.client, spec, token);
        clearPendingOverlay(view.client, spec.entityType, spec.entityId, token);
      }
      ib.askStatus = `Dismissed chain escalation for ${cr.chain_name || cr.id}`;
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh({ hubOnly: true });
      }
    },
    onRollback: (_err, errMsg) => {
      busySet?.delete(`chain:${cr.id}`);
      if (prevAttentionKey === `chain_escalation:${cr.id}`) {
        ib.selectedAttentionKey = prevAttentionKey;
      }
      ib.askError = errMsg;
    },
    notifyOnError: (errMsg) => ({
      title: "Failed to dismiss chain escalation",
      body: errMsg,
      level: "error",
    }),
  });
}

export function renderChainEscalationCards(view, t, state, chainRuns, openBeadDetail) {
  const ib = view.inbox;
  return (chainRuns || []).map((cr) => {
    const chainName = cr.chain_name || cr.chain_id || "Chain";
    const chainCopyText = [
      `[${cr.status || "escalated"}] ${chainName}${cr.bead_id ? ` (${cr.bead_id})` : ""} hops ${cr.hops ?? 0}/${cr.max_hops ?? 5}`,
      cr.error ? `Error: ${cr.error}` : "",
    ].filter(Boolean).join("\n");
    return v_flex()
      .id(`inbox-chain-esc-${cr.id}`)
      .flex_none()
      .p(10)
      .gap(6)
      .rounded(8)
      .border_1()
      .border_color(t.blocked + "75")
      .bg(t.surface)
      .child(
        h_flex()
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
              .child(String(cr.status || "escalated")),
          )
          .child(div().text_size(12).font_semibold().text_color(t.foreground).child(chainName))
          .when(Boolean(cr.bead_id), (el) =>
            el.child(div().text_size(11).font_semibold().text_color(t.accent).child(cr.bead_id)),
          )
          .child(div().text_size(10.5).text_color(t.dim).child(`hops ${cr.hops ?? 0}/${cr.max_hops ?? 5}`))
          .child(div().flex_1())
          .child(div().text_size(10).text_color(t.dim).child(formatShortTime(cr.ended_at || cr.started_at)))
          .child(
            renderCopyBtn(t, view, `inbox-chain-copy-${cr.id}`, chainCopyText, {
              tooltip: "Copy chain escalation details to clipboard",
            }),
          ),
      )
      .when(Boolean(cr.error), (el) =>
        el.child(
          renderCopyableErrorBanner(t, view, `inbox-chain-err-${cr.id}`, cr.error, {
            compact: true,
            copyId: `inbox-chain-copy-err-${cr.id}`,
            tooltip: "Copy chain escalation error message to clipboard",
          }),
        ),
      )
      .child(
        h_flex()
          .gap(6)
          .when(Boolean(cr.bead_id), (el) =>
            el.child(
              btn(t, `inbox-chain-open-${cr.id}`, "Open Bead", {
                px: 8,
                py: 4,
                textSize: 11,
                tooltip: `Open bead ${cr.bead_id} detail`,
                onClick: () => openBeadDetail(cr.bead_id),
              }),
            ),
          )
          .child(
            btn(t, `inbox-chain-dismiss-${cr.id}`, isBusyKey(ib, `chain:${cr.id}`, "askBusyKeys") ? "Dismissing..." : "Dismiss", {
              disabled: isBusyKey(ib, `chain:${cr.id}`, "askBusyKeys") || hasPendingOverlay(view.client, "chainRun", cr.id) || !state.hubOnline,
              px: 8,
              py: 4,
              textSize: 11,
              tooltip: "Stop/dismiss this escalated chain run from Inbox",
              onClick: (_e, evCx) => triggerDismissChainEscalation(view, evCx, state, cr),
            }),
          ),
      );
  });
}

export function renderWaitingParentsSection(t, waitingParentBeads, openBeadDetail, view = null) {
  if (!waitingParentBeads || waitingParentBeads.length === 0) return null;

  return v_flex()
    .id("inbox-waiting-parents")
    .flex_none()
    .mt(4)
    .pt(8)
    .gap(6)
    .border_t(1)
    .border_color(t.border)
    .child(
      div()
        .text_size(10.5)
        .font_semibold()
        .text_color(t.dim)
        .child(`WAITING ON OPEN CHILDREN (${waitingParentBeads.length})`),
    )
    .children(
      waitingParentBeads.map(({ bead: b, openChildren }) => {
        const waitCopyText = [
          `${b.id}: ${b.title || b.id}`,
          ...openChildren.map((child) => `- ${child.id}: ${child.title || child.id}`),
        ].join("\n");
        return v_flex()
          .id(`inbox-wait-${b.id}`)
          .flex_none()
          .p(10)
          .gap(6)
          .rounded(8)
          .border_1()
          .border_color(t.border)
          .bg(t.background)
          .child(
            h_flex()
              .gap(6)
              .items_center()
              .child(div().text_size(11.5).font_semibold().text_color(t.muted).child(b.id))
              .child(
                div()
                  .ml_auto()
                  .px(6)
                  .py(1)
                  .rounded(4)
                  .bg(t.surface)
                  .border_1()
                  .border_color(t.border)
                  .text_size(10)
                  .text_color(t.muted)
                  .child(`${openChildren.length} open child(ren)`),
              )
              .child(
                renderCopyBtn(t, view, `inbox-wait-copy-${b.id}`, waitCopyText, {
                  tooltip: "Copy waiting parent bead and open children to clipboard",
                }),
              ),
          )
          .child(div().text_size(12).font_medium().text_color(t.foreground).child(truncateText(b.title || b.id, 90)))
          .child(
            h_flex()
              .flex_wrap()
              .gap(5)
              .children(
                openChildren.map((child) =>
                  div()
                    .id(`inbox-wait-child-${b.id}-${child.id}`)
                    .px(7)
                    .py(3)
                    .rounded(6)
                    .border_1()
                    .border_color(t.border)
                    .bg(t.surface)
                    .text_size(11)
                    .text_color(t.accent)
                    .tooltip(`Open child bead ${child.id}`)
                    .cursor_pointer()
                    .hover((s) => s.bg(t.hover).border_color(t.accent))
                    .on_click(() => openBeadDetail(child.id))
                    .child(`${child.id} ${truncateText(child.title || child.id, 30)}`),
                ),
              ),
          )
          .child(
            h_flex().gap(6).child(
              btn(t, `inbox-wait-open-${b.id}`, "Open Parent", {
                px: 8,
                py: 4,
                textSize: 11,
                tooltip: `Open parent bead ${b.id} details dialog`,
                onClick: () => openBeadDetail(b.id),
              }),
            ),
          );
      }),
    );
}
