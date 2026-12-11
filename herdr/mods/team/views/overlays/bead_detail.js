// Task Detail (bead-detail) overlay.

import { div } from "gpui-kit";
import { v_flex, h_flex, Input, InputState } from "gpui-base";
import { machines, props, terminals, checking, closeOverlay } from "herdr";
import { makeSleepOpts } from "../../client_transport.js";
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
  bindField,
  bumpDataVersion,
  fieldLabel,
  projectOptimisticEntity,
  projectOptimisticState,
  renderMarkdownBox,
  toggleExpandedKey,
  runBusy,
  runOptimistic,
} from "../ui.js";
import { renderBeadThreadSection } from "../timeline/thread.js";
import { openTimelineForBead } from "../timeline/index.js";
import {
  indexAssignmentsByBead,
  indexLatestHandoffsByBead,
  isNewerRun,
  beadProjectSlug,
} from "../helpers/beads.js";
import {
  isMachineOffline,
  getOfflineReasons,
  priorityColor,
  formatShortTime,
  collectMachineChoices,
  findBeadChildren,
  getIdentityContext,
  isCanonicalMachine,
  isCanonicalTerminal,
  normalizeTerminalAddress,
  routeForCanonicalTerminal,
  hasHubFeature,
  findRunbookContextForEpic,
  computeRunbookPhaseProgress,
  renderRunbookProgressStrip,
} from "../helpers.js";
import {
  overlayShell,
  overlayOfflineWarning,
  renderLaunchStepProgress,
  renderLaunchOverlayFeedback,
} from "./shell.js";
import { createDropdownSearchState } from "../dropdown.js";
import { renderLatestHandoffSection, renderQuickLaunchSection, renderFooterActions } from "./bead_detail_actions.js";
import { initBeadProjectState, renderBeadDetailProjectControl } from "./bead_project.js";
import {
  collectOpenChildren,
  renderOpenChildrenSection,
  collectBeadDependencies,
  renderBlockersSection,
  renderDependentsSection,
} from "./bead_detail_deps.js";

export {
  renderLatestHandoffSection,
  renderQuickLaunchSection,
  renderFooterActions,
  collectOpenChildren,
  renderOpenChildrenSection,
  collectBeadDependencies,
  renderBlockersSection,
  renderDependentsSection,
};

export function initBeadDetailOverlayState(p) {
  const ov = {
    kind: "bead-detail",
    bead: p.beadId ?? "",
    beadDetail: null,
    detailSeq: 0,
    detailLoading: false,
    detailError: "",
    commentText: "",
    commentFocused: false,
    blockerInputText: "",
    blockerInputFocused: false,
    quickTeam: "",
    quickAgent: "",
    quickMachine: "",
    agentMenuOpen: false,
    teamMenuOpen: false,
    machineMenuOpen: false,
    confirmMergeBranch: "",
    confirmMergeInfo: null,
    beadRunEvents: null,
    threadCategory: "all",
    expandedKeys: new Set(),
    busy: false,
    error: "",
    status: "",
  };
  ov.commentInput = bindField(
    ov,
    "commentText",
    InputState.new({ placeholder: "Add a comment..." }),
    { focusKey: "commentFocused" },
  );
  ov.blockerInput = bindField(
    ov,
    "blockerInputText",
    InputState.new({ placeholder: "Add blocker bead ID..." }),
    { focusKey: "blockerInputFocused" },
  );
  ov.agentSearch = createDropdownSearchState({ placeholder: "Search agents..." });
  ov.teamSearch = createDropdownSearchState({ placeholder: "Search team presets..." });
  ov.machineSearch = createDropdownSearchState({ placeholder: "Search machines..." });
  initBeadProjectState(ov);
  return ov;
}

export function mountBeadDetailOverlay(view, p, cx, makeSleepFn) {
  const ov = view.overlayState;
  if (!p?.beadId) {
    if (ov) ov.detailLoading = false;
    return;
  }
  if (checking()) return;
  const seq = ov ? (ov.detailSeq = (ov.detailSeq || 0) + 1) : 1;
  if (ov) {
    ov.detailLoading = true;
    ov.detailError = "";
  }
  cx.spawn(async (asyncCx) => {
    try {
      const sleepOpts = typeof makeSleepFn === "function"
        ? (() => {
            const s = makeSleepFn(asyncCx);
            return s ? { sleep: s } : {};
          })()
        : makeSleepOpts(asyncCx);
      const detail = await view.client.getBeadDetail(p.beadId, sleepOpts);
      if (!ov || ov.detailSeq !== seq) return;
      ov.beadDetail = detail || null;
      ov.detailError = "";
      ov.detailLoading = false;
      asyncCx.notify();
      if (detail && typeof view.client.getRunEvents === "function") {
        const runEvents = await view.client
          .getRunEvents({ beadId: p.beadId, limit: 150 }, sleepOpts)
          .catch(() => []);
        if (!ov || ov.detailSeq !== seq) return;
        ov.beadRunEvents = Array.isArray(runEvents) ? runEvents : [];
      }
    } catch (e) {
      if (!ov || ov.detailSeq !== seq) return;
      ov.beadDetail = null;
      ov.detailError = String(e?.detail || e?.message || e || `Failed to load bead ${p.beadId}`);
    } finally {
      if (ov && ov.detailSeq === seq) {
        ov.detailLoading = false;
        bumpDataVersion();
        asyncCx.notify();
      }
    }
  });
}

const MOVE_COLUMNS = [
  { col: "Ready", id: "ov-bead-move-ready", msg: "Moved to Ready" },
  { col: "In Progress", id: "ov-bead-move-prog", msg: "Moved to In Progress" },
  { col: "Awaiting merge", id: "ov-bead-move-review", msg: "Moved to Awaiting merge" },
  { col: "Needs You", id: "ov-bead-move-needs", msg: "Moved to Needs You" },
  { col: "Done", id: "ov-bead-move-done", msg: "Closed bead" },
];

function renderCommentsSection(view, ov, t, state, beadId, comments, runOptimisticBeadMutation) {
  return v_flex()
    .gap(5)
    .child(fieldLabel(t, `COMMENTS (${comments.length})`, { size: 11 }))
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(
          div()
            .id("ov-bead-comment-wrap")
            .flex_1()
            .min_w(0)
            .h(30)
            .px(8)
            .flex()
            .items_center()
            .rounded(6)
            .border_1()
            .border_color(ov.commentFocused ? t.accent : t.input)
            .bg(t.background)
            .child(Input.new(ov.commentInput).flex_1().min_w(0).text_size(11.5).text_color(t.foreground)),
        )
        .child(
          btn(t, "ov-bead-comment-submit", "Comment", {
            primary: true,
            disabled: !state.bdOnline || ov.busy || !(ov.commentText || "").trim(),
            px: 9,
            py: 4,
            textSize: 11,
            tooltip: "Post comment to this bead",
            onClick: (_e, evCx) => {
              const txt = (ov.commentText || "").trim();
              if (!txt) return;
              const pendingComment = {
                id: `pending-${Date.now()}`,
                author: "human",
                text: txt,
                created_at: new Date().toISOString(),
              };
              ov.commentText = "";
              ov.commentInput?.set_value?.("");
              runOptimisticBeadMutation(evCx, {
                apply: (b) => {
                  if (!b) return b;
                  const list = Array.isArray(b.comments) ? b.comments : [];
                  return { ...b, comments: [...list, pendingComment] };
                },
                matchesServer: (b) =>
                  Boolean(b && Array.isArray(b.comments) && b.comments.some((c) => (c?.text || c?.body) === txt)),
                mutate: (sleepOpts) => view.client.addBeadComment(beadId, txt, "human", sleepOpts),
                onRollback: () => {
                  if (!ov.commentText) {
                    ov.commentText = txt;
                    ov.commentInput?.set_value?.(txt);
                  }
                },
                successMsg: "Added comment",
              });
            },
          }),
        ),
    )
    .children(
      comments.map((c, idx) =>
        v_flex()
          .id(`ov-bead-c-${idx}`)
          .p(8)
          .gap(3)
          .rounded(6)
          .bg(t.surface)
          .border_1()
          .border_color(t.border)
          .child(
            h_flex()
              .justify_between()
              .child(div().text_size(11).font_semibold().text_color(t.accent).child(c.author || "agent"))
              .child(div().text_size(10).text_color(t.dim).child(formatShortTime(c.created_at))),
          )
          .child(
            renderMarkdownBox(t, {
              id: `ov-bead-comment-md-${beadId}-${c.id || idx}`,
              text: c.text || c.body || "",
              emptyText: "",
              expanded: ov.expandedKeys?.has(`comment:${c.id || idx}`),
              maxChars: 280,
              maxLines: 6,
              textSize: 12,
              textColor: t.foreground,
              onToggle: (evCx) => {
                if (!(ov.expandedKeys instanceof Set)) ov.expandedKeys = new Set();
                toggleExpandedKey(ov.expandedKeys, `comment:${c.id || idx}`, evCx);
              },
            }),
          ),
      ),
    );
}

function renderBeadSummarySection(view, ov, t, state, bead, beadId, detail, hasOpenKids, runBeadMutation, runOptimisticBeadMutation) {
  const labels = Array.isArray(bead.labels) ? bead.labels : [];
  const currentProject = beadProjectSlug(bead);
  const children = findBeadChildren(bead, state.beads, detail);
  const assignment = indexAssignmentsByBead(state)[beadId] || null;
  const owner = assignment ? (assignment.owner || "") : (bead.assignee || "");
  const stateLabel = assignment
    ? (assignment.state && assignment.state.replace(/_/g, " ") !== String(assignment.column || "").toLowerCase()
      ? `${assignment.column} (${assignment.state})`
      : assignment.column)
    : (bead.status || "open");
  return v_flex()
    .gap(10)
    .child(div().text_size(14.5).font_semibold().child(bead.title || bead.id))
    .child(
      h_flex()
        .flex_wrap()
        .gap(6)
        .items_center()
        .child(div().id("ov-bead-state-badge").px(6).py(2).rounded(4).bg(t.surface).border_1().border_color(t.border).text_size(11).child(stateLabel))
        .when(Boolean(bead.issue_type), (inner) =>
          inner.child(div().px(6).py(2).rounded(4).bg(t.raised).text_size(11).text_color(t.muted).child(bead.issue_type)),
        )
        .when(Boolean(owner), (inner) =>
          inner.child(div().id("ov-bead-owner-badge").px(6).py(2).rounded(4).bg(t.accent + "20").text_size(11).text_color(t.accent).child(`owner: ${owner}`)),
        )
        .when(Boolean(assignment?.drift?.includes("assignee_mismatch") && bead.assignee), (inner) =>
          inner.child(div().id("ov-bead-bd-assignee-badge").px(6).py(2).rounded(4).bg(t.working + "20").text_size(11).text_color(t.working).child(`bd: ${bead.assignee}`)),
        )
        .when(Boolean(assignment?.escalation_stage && assignment.escalation_stage !== "none" && assignment.lease_status === "active"), (inner) =>
          inner.child(
            div()
              .id("ov-bead-breaker-badge")
              .px(6)
              .py(2)
              .rounded(4)
              .bg(t.blocked + "20")
              .text_size(11)
              .text_color(t.blocked)
              .tooltip(`Lease breaker escalation (${assignment.breaker_reason || "breaker"})`)
              .child(`breaker: ${assignment.escalation_stage}`),
          ),
        )
        .children(
          labels.map((l, idx) =>
            div()
              .id(`ov-bead-lbl-${idx}`)
              .px(6)
              .py(2)
              .rounded(4)
              .bg(t.raised)
              .text_size(11)
              .text_color(t.muted)
              .child(l),
          ),
        ),
    )
    .child(
      renderBeadDetailProjectControl(view, ov, t, state, {
        bead,
        currentProject,
        children,
        runBeadMutation,
      }),
    )
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "DESCRIPTION"))
        .child(
          div()
            .p(10)
            .rounded(6)
            .bg(t.background)
            .border_1()
            .border_color(t.border)
            .child(
              renderMarkdownBox(t, {
                id: `ov-bead-desc-md-${beadId}`,
                text: bead.description || "",
                emptyText: "No description.",
                expanded: ov.expandedKeys?.has("desc"),
                maxChars: 360,
                maxLines: 8,
                textSize: 12,
                textColor: t.foreground,
                onToggle: (evCx) => {
                  if (!(ov.expandedKeys instanceof Set)) ov.expandedKeys = new Set();
                  toggleExpandedKey(ov.expandedKeys, "desc", evCx);
                },
              }),
            ),
        ),
    )
    .child(
      h_flex()
        .gap(16)
        .flex_wrap()
        .child(
          v_flex()
            .gap(4)
            .child(fieldLabel(t, "PRIORITY"))
            .child(
              h_flex()
                .gap(4)
                .children(
                  [0, 1, 2, 3, 4].map((prio) => {
                    const active = Number(bead.priority ?? 2) === prio;
                    const pc = priorityColor(t, prio);
                    return div()
                      .id(`ov-bead-prio-${prio}`)
                      .px(7)
                      .py(3)
                      .rounded(5)
                      .border_1()
                      .border_color(active ? pc : t.border)
                      .bg(active ? pc + "24" : t.surface)
                      .text_size(11)
                      .font_semibold()
                      .text_color(active ? pc : t.muted)
                      .tooltip(`Set priority to P${prio}`)
                      .when(state.bdOnline, (b) =>
                        b.cursor_pointer().on_click((_e, evCx) =>
                          runOptimisticBeadMutation(evCx, {
                            apply: (bItem) => (bItem ? { ...bItem, priority: prio } : bItem),
                            matchesServer: (bItem) => Boolean(bItem && Number(bItem.priority) === Number(prio)),
                            mutate: (sleepOpts) => view.client.updateBead(beadId, { priority: prio }, sleepOpts),
                            successMsg: `Set priority to P${prio}`,
                          }),
                        ),
                      )
                      .child(`P${prio}`);
                  }),
                ),
            ),
        )
        .child(
          v_flex()
            .gap(4)
            .child(fieldLabel(t, "MOVE TO"))
            .child(
              h_flex()
                .flex_wrap()
                .gap(5)
                .children(
                  MOVE_COLUMNS.map(({ col, id, msg }) => {
                    const isDone = col === "Done";
                    return btn(t, id, col, {
                      disabled: !state.bdOnline || (isDone && hasOpenKids),
                      px: 9,
                      py: 4,
                      textSize: 11,
                      tooltip: isDone && hasOpenKids ? "Close open children first" : `Move bead to ${col} column`,
                      onClick: (_e, evCx) =>
                        runOptimisticBeadMutation(evCx, {
                          apply: (bItem) => applyOptimisticBeadColumn(bItem, col),
                          matchesServer: (bItem) => beadMatchesColumn(bItem, col),
                          applyState: (draft, clonedMeta) => updateStateForBeadColumn(draft, beadId, col, clonedMeta),
                          commitOpts: { column: col },
                          mutate: (sleepOpts) => view.client.moveBeadToColumn(bead, col, sleepOpts),
                          successMsg: msg,
                        }),
                    });
                  }),
                ),
            ),
        ),
    );
}

function buildOptimisticBeadRunner(view, ov, beadId) {
  return (evCx, { apply, matchesServer, applyState = null, commitOpts = {}, mutate, onRollback = null, successMsg }) => {
    if (!beadId) return;
    const mutationSeq = (ov.detailSeq = (ov.detailSeq || 0) + 1);
    runOptimistic(view, evCx, {
      entityType: "bead", entityId: beadId, apply, matchesServer, applyState, commitOpts,
      detachOnBgHost: true, skipFinallyNotify: true, errorTarget: ov, errorKey: "error", statusKey: "status", onRollback,
      notifyOnError: (errMsg) => ({ title: `Failed to update ${beadId}`, body: errMsg, level: "error" }),
      mutate,
      onSuccess: async ({ result, registered, sleepOpts }) => {
        const [{ spec, token }] = registered;
        const fresh = await view.client.getBeadDetail(beadId, sleepOpts).catch(() => null);
        const chosen = fresh && fresh.id === beadId && matchesServer(fresh) ? fresh : (result && result.id === beadId ? result : null);
        if (ov.detailSeq === mutationSeq) {
          if (chosen) ov.beadDetail = fresh && fresh.id === beadId ? { ...fresh, ...chosen } : chosen;
          else if (ov.beadDetail?.id === beadId && typeof spec.apply === "function") ov.beadDetail = spec.apply(ov.beadDetail, view.client.state);
          ov.detailLoading = false; ov.detailError = "";
        }
        if (chosen && chosen.status) spliceBeadIntoState(view.client, chosen, commitOpts);
        else commitOverlayInState(view.client, spec, token);
        clearPendingOverlay(view.client, spec.entityType, spec.entityId, token);
        if (successMsg) ov.status = successMsg;
      },
    });
  };
}

export function buildBeadMutationRunner(view, ov, beadId) {
  return (evCx, fn, successMsg) => {
    let mutationSeq = 0;
    runBusy(
      evCx,
      ov,
      {
        onStart: () => {
          mutationSeq = (ov.detailSeq = (ov.detailSeq || 0) + 1);
        },
        detachOnBgHost: true,
        client: view.client,
        notifyOnError: (errMsg) => ({
          title: `Failed to update ${beadId || "bead"}`,
          body: errMsg,
          level: "error",
        }),
      },
      async (_asyncCx, sleepOpts) => {
        await fn(sleepOpts);
        const fresh = await view.client.getBeadDetail(beadId, sleepOpts).catch(() => ov.beadDetail);
        if (ov.detailSeq === mutationSeq) {
          ov.beadDetail = fresh;
          ov.detailLoading = false;
          ov.detailError = "";
        }
        if (fresh && fresh.id === beadId) {
          spliceBeadIntoState(view.client, fresh);
        }
        if (successMsg) ov.status = successMsg;
        bumpDataVersion();
      },
    );
  };
}

export function renderBeadDetailOverlay(view, _cx, t, rawState, ov) {
  const state = projectOptimisticState(view?.client, rawState);
  const p = props() || {};
  const ovId = p.overlay;
  const beadId = p.beadId || ov.bead || "";
  const rawDetail = ov.beadDetail?.id === beadId ? ov.beadDetail : null;
  const detail = projectOptimisticEntity(view?.client, "bead", rawDetail, state);
  const bead = detail || (state.beads || []).find((b) => b.id === beadId) || null;
  const comments = Array.isArray(bead?.comments) ? bead.comments : [];

  const openChildren = collectOpenChildren(bead, detail, state.beads);
  const hasOpenKids = openChildren.length > 0;
  const { blockers, dependents } = collectBeadDependencies(bead, detail);

  const profiles = state.agentProfiles || [];
  const availAgents = profiles.length ? profiles : [{ slug: "coder" }, { slug: "planner" }, { slug: "reviewer" }];
  const teams = state.teams || [];
  const selectedAgent = ov.quickAgent || profiles[0]?.slug || "coder";
  const selectedTeam = ov.quickTeam || teams[0]?.slug || "";
  const selectedTeamObj = teams.find((tm) => tm.slug === selectedTeam) || null;
  const machineChoices = collectMachineChoices(state, [ov.quickMachine]);
  const selectedMachine = ov.quickMachine || state.config?.default_machine || machineChoices[0] || "local";
  const connectedMachines = machines();
  const offlineReasons = getOfflineReasons(state, selectedMachine, connectedMachines);
  const canSpawn = state.hubOnline && state.bdOnline && !isMachineOffline(selectedMachine, connectedMachines) && !ov.busy;

  const idCtx = getIdentityContext(state);
  const assignment = indexAssignmentsByBead(state)[beadId] || null;
  const latestHandoffsByBead = indexLatestHandoffsByBead(state.handoffs);
  const latestHandoff = latestHandoffsByBead[beadId] || null;
  let linkedRun = null;
  for (const r of state.runs || []) {
    if (r?.bead_id !== beadId) continue;
    if (!linkedRun || isNewerRun(r, linkedRun)) linkedRun = r;
  }
  const activeRun =
    linkedRun &&
    (linkedRun.status === "starting" ||
      linkedRun.status === "running" ||
      linkedRun.status === "launch_stalled" ||
      linkedRun.status === "exited_unreported")
      ? linkedRun
      : null;
  let liveTermAddr = "";
  const canRouteAssigned = Boolean(assignment?.terminal_live && isCanonicalTerminal(assignment.terminal) && idCtx);
  const canRouteActiveRun = Boolean(
    activeRun &&
    activeRun.identity_state !== "unresolved" &&
    isCanonicalTerminal(activeRun.terminal) &&
    idCtx,
  );
  if (canRouteAssigned || canRouteActiveRun) {
    const allTerms = terminals() || [];
    if (canRouteAssigned) {
      const route = routeForCanonicalTerminal(assignment.terminal, idCtx, allTerms);
      if (route.ok && route.uiAddress) liveTermAddr = route.uiAddress;
    }
    if (!liveTermAddr && canRouteActiveRun) {
      const hasLiveTerm = allTerms.some((term) => {
        if (term?.state !== "live" || !term?.address) return false;
        const norm = normalizeTerminalAddress(term.address, idCtx);
        return norm.ok && norm.canonical === activeRun.terminal;
      });
      if (hasLiveTerm) {
        const route = routeForCanonicalTerminal(activeRun.terminal, idCtx, allTerms);
        if (route.ok && route.uiAddress) liveTermAddr = route.uiAddress;
      }
    }
  }
  const linkedUnresolved = Boolean(linkedRun && (linkedRun.identity_state === "unresolved" || !isCanonicalMachine(linkedRun.machine)));
  const canMerge = Boolean(linkedRun?.branch && linkedRun?.repo) && !linkedUnresolved && !isMachineOffline(linkedRun?.machine, connectedMachines, idCtx) && !ov.busy;
  const mergeArmed = Boolean(
    linkedRun?.branch &&
    ov.confirmMergeBranch === linkedRun.branch &&
    ov.confirmMergeInfo,
  );
  const warnBanner = overlayOfflineWarning(t, "ov-bead-offline", offlineReasons);

  const runBeadMutation = buildBeadMutationRunner(view, ov, beadId);

  const runOptimisticBeadMutation = buildOptimisticBeadRunner(view, ov, beadId);

  const body = v_flex()
    .id("ov-bead-body")
    .flex_1()
    .min_h(0)
    .gap(10)
    .overflow_y_scrollbar()
    .when(Boolean(warnBanner), (el) => el.child(warnBanner))
    .when(!bead && Boolean(ov.detailLoading), (el) =>
      el.child(div().id("ov-bead-loading").text_size(12.5).text_color(t.dim).child(`Loading bead ${beadId}...`)),
    )
    .when(!bead && !ov.detailLoading && Boolean(ov.detailError), (el) =>
      el.child(
        div()
          .id("ov-bead-load-error")
          .p(10)
          .rounded(6)
          .bg(t.blocked + "18")
          .border_1()
          .border_color(t.blocked + "50")
          .text_size(12)
          .text_color(t.blocked)
          .child(ov.detailError),
      ),
    )
    .when(!bead && !ov.detailLoading && !ov.detailError, (el) =>
      el.child(
        div()
          .id("ov-bead-not-found")
          .p(10)
          .rounded(6)
          .bg(t.surface)
          .border_1()
          .border_color(t.border)
          .text_size(12)
          .text_color(t.muted)
          .child(beadId ? `Bead ${beadId} not found.` : "No bead specified."),
      ),
    )
    .when(Boolean(bead), (el) => {
      const isEpic = bead.issue_type === "epic";
      const rbCtx = isEpic ? findRunbookContextForEpic(bead, state) : { runbookRun: null, runbook: null, slug: "" };
      const rbProgress = isEpic ? computeRunbookPhaseProgress(bead, state.beads || [], rbCtx.runbookRun, rbCtx.runbook) : null;
      const showRbStrip = Boolean(isEpic && (rbCtx.slug || rbProgress?.hasPhaseLabels));
      return el
        .child(renderBeadSummarySection(view, ov, t, state, bead, beadId, detail, hasOpenKids, runBeadMutation, runOptimisticBeadMutation))
        .when(showRbStrip, (inner) =>
          inner.child(
            v_flex()
              .id("ov-bead-runbook-progress")
              .p(8)
              .gap(5)
              .rounded(6)
              .bg(t.surface)
              .border_1()
              .border_color(t.border)
              .child(fieldLabel(t, rbCtx.slug ? `RUNBOOK PROGRESS (${rbCtx.slug})` : "PHASE PROGRESS", { size: 11 }))
              .child(renderRunbookProgressStrip(t, "ov-bead-rb-strip", rbProgress.stages)),
          ),
        )
        .when(hasOpenKids, (inner) => inner.child(renderOpenChildrenSection(t, p, openChildren)))
        .child(renderBlockersSection(view, ov, t, p, state, beadId, blockers, runOptimisticBeadMutation))
        .when(dependents.length > 0, (inner) => inner.child(renderDependentsSection(t, p, dependents)))
        .when(Boolean(latestHandoff), (inner) => inner.child(renderLatestHandoffSection(t, latestHandoff)))
        .child(
          v_flex()
            .id("ov-bead-thread-section")
            .gap(5)
            .child(fieldLabel(t, "THREAD & RUN EVENTS", { size: 11 }))
            .child(
              renderBeadThreadSection(view, _cx, t, state, {
                beadId,
                runEvents: ov.beadRunEvents,
                category: ov.threadCategory || "all",
                expandedIds: ov.expandedKeys,
                compact: true,
                maxItems: 25,
                loading: ov.detailLoading && !ov.beadRunEvents,
                idPrefix: "ov-bead-thread",
                onSelectCategory: (cat, evCx) => {
                  ov.threadCategory = cat;
                  evCx.notify();
                },
                onToggleExpand: (id, evCx) => {
                  if (!(ov.expandedKeys instanceof Set)) ov.expandedKeys = new Set();
                  toggleExpandedKey(ov.expandedKeys, id, evCx);
                },
                onOpenTimeline: (bid) => {
                  if (ovId) closeOverlay(ovId);
                  openTimelineForBead(bid, "thread");
                },
              }),
            ),
        )
        .child(
          renderQuickLaunchSection(view, ov, t, {
            beadId,
            machineChoices,
            selectedMachine,
            availAgents,
            selectedAgent,
            teams,
            selectedTeam,
            selectedTeamObj,
            canSpawn,
          }),
        )
        .child(renderCommentsSection(view, ov, t, state, beadId, comments, runOptimisticBeadMutation));
    })
    .when(Boolean(mergeArmed), (el) =>
      el.child(
        div()
          .id("ov-bead-merge-preview")
          .p(8)
          .rounded(6)
          .bg(t.working + "18")
          .border_1()
          .border_color(t.working + "50")
          .text_size(11.5)
          .text_color(t.working)
          .child(
            `Confirm merge: ${ov.confirmMergeInfo.branch} -> ${ov.confirmMergeInfo.currentBranch} (${ov.confirmMergeInfo.commitCount} commit(s)). Click Confirm merge to proceed.`,
          ),
      ),
    )
    .when(Boolean(ov.status), (el) =>
      el.child(div().id("ov-bead-status").p(8).rounded(6).bg(t.done + "18").text_size(11.5).text_color(t.done).child(ov.status)),
    )
    .when(
      Boolean(ov.launchFailure || ov.error || (state.launchFailures || []).some((f) => f && f.beadId === beadId)),
      (el) =>
        el.child(
          renderLaunchOverlayFeedback(view, t, ov, state, {
            idPrefix: "ov-bead",
            persistentFailures: (state.launchFailures || []).filter((f) => f && f.beadId === beadId),
            overlayId: ovId,
            showLaunchStep: false,
          }),
        ),
    );

  const stepBox = renderLaunchStepProgress(t, ov, "ov-bead");
  const footerActions = renderFooterActions(view, ov, t, state, {
    ovId,
    beadId,
    bead,
    liveTermAddr,
    linkedRun,
    canMerge,
    hasOpenKids,
    idCtx,
    canSaveTemplate: Boolean(bead?.issue_type === "epic" && hasHubFeature(state, "runbooks")),
  });
  const footer = stepBox
    ? v_flex().flex_none().gap(8).child(stepBox).child(footerActions)
    : footerActions;

  return overlayShell(view, t, `Task Detail: ${beadId}`, body, footer);
}
