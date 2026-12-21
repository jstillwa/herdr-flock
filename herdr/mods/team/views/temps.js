// Temps (worker runs) view for the Herdr Team mod.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { terminals, machines, openOverlay, checking } from "herdr";
import {
  btn,
  pill,
  isBusyKey,
  runBusyKey,
  refreshIconBtn,
  offlineBanner,
  statusFeedbackBanner,
  panelHeader,
} from "./ui.js";
import {
  budgetToneColor,
  computeAgentBudget,
  focusAgentInRoom,
  openReviewCockpit,
  indexBy,
  isMachineOffline,
  formatDuration,
  formatUnmergedCleanMessage,
  getIdentityContext,
  isCanonicalMachine,
  isCanonicalTerminal,
  machineDisplayLabel,
  normalizeTerminalAddress,
  routeForCanonicalMachine,
  routeForCanonicalTerminal,
  formatRepairReasons,
} from "./helpers.js";

export const DEFAULT_TEMPS_LIMIT = 40;

export function initTempsState() {
  return {
    filter: "actionable",
    displayLimit: DEFAULT_TEMPS_LIMIT,
    busy: false,
    busyKeys: new Set(),
    error: "",
    status: "",
    openDiffRunId: "",
    diffsByRunId: {},
    confirmForceClean: false,
    confirmForceCleanRunId: "",
    skippedDirtyCount: 0,
    skippedDirtyRunIds: [],
    cleanAttempted: false,
  };
}

function extractSkippedUnmergedRunIds(data) {
  const seen = new Set();
  const out = [];
  const pushId = (raw) => {
    const id = String(raw || "").trim();
    if (!id || seen.has(id)) return;
    seen.add(id);
    out.push(id);
  };
  if (Array.isArray(data?.skipped_unmerged_ids)) {
    for (const id of data.skipped_unmerged_ids) pushId(id);
    return out;
  }
  if (Array.isArray(data?.skipped)) {
    for (const entry of data.skipped) {
      if (entry?.reason === "unmerged_work") pushId(entry.run_id || entry.id);
    }
  }
  return out;
}

function runStatusColor(t, status) {
  if (status === "running" || status === "starting") return t.working;
  if (status === "launch_stalled" || status === "exited_unreported") return t.blocked;
  if (status === "completed") return t.done;
  return t.dim;
}

function runTempsAction(view, tp, evCx, busyKey, args, onSuccess, failLabel) {
  if (checking() || tp.busy) return;
  tp.confirmForceClean = false;
  tp.confirmForceCleanRunId = "";
  runBusyKey(evCx, tp, busyKey, async (_asyncCx, sleepOpts) => {
    const res = await view.client.runTeamCli(args);
    if (!res?.ok) {
      tp.error = res?.error || failLabel;
      return;
    }
    onSuccess(res);
    if (typeof view.refreshHubAfterMutation === "function") {
      await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
    } else {
      view.bumpRefresh();
    }
  });
}

function cleanTempRun(view, tp, evCx, run) {
  if (checking() || tp.busy || !run?.id) return;
  const forceYes = tp.confirmForceCleanRunId === run.id;
  tp.confirmForceClean = false;
  if (!forceYes) tp.confirmForceCleanRunId = "";
  runBusyKey(evCx, tp, `clean:${run.id}`, async (_asyncCx, sleepOpts) => {
    try {
      const args = ["clean", run.id, "--json"];
      if (forceYes) args.push("--yes");
      const res = await view.client.runTeamCli(args);
      if (!res?.ok) {
        if (res?.data?.error === "unmerged_work" && !forceYes) {
          tp.confirmForceCleanRunId = run.id;
          tp.error = await formatUnmergedCleanMessage(view, run, res.data, tp.diffsByRunId?.[run.id]);
        } else {
          if (forceYes) tp.confirmForceCleanRunId = "";
          tp.error = res?.error || "Clean worktree failed";
        }
        return;
      }
      tp.confirmForceCleanRunId = "";
      if (Array.isArray(tp.skippedDirtyRunIds) && tp.skippedDirtyRunIds.includes(run.id)) {
        tp.skippedDirtyRunIds = tp.skippedDirtyRunIds.filter((id) => id !== run.id);
        tp.skippedDirtyCount = tp.skippedDirtyRunIds.length;
      }
      tp.status = `Cleaned worktree for ${run.id}`;
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    } catch (e) {
      if (forceYes) tp.confirmForceCleanRunId = "";
      throw e;
    }
  });
}

function renderTempRunActions(
  view,
  t,
  r,
  tp,
  { termLive, openRoomAddr, displayMachine, isUnresolved, machineDown, diffOpen, canResume, canClean },
) {
  const confirmClean = tp.confirmForceCleanRunId === r.id;
  return h_flex()
    .gap(6)
    .when(termLive, (el) =>
      el.child(
        btn(t, `temps-room-${r.id}`, "Open Room", {
          primary: true,
          px: 9,
          py: 4,
          textSize: 11,
          tooltip: "Focus this worker terminal in Room",
          onClick: (_e, evCx) => focusAgentInRoom(openRoomAddr, evCx),
        }),
      ),
    )
    .when(Boolean(r.worktree), (el) =>
      el.child(
        btn(t, `temps-diff-${r.id}`, diffOpen ? "Hide Diff" : "Diff", {
          disabled: isUnresolved || machineDown,
          px: 9,
          py: 4,
          textSize: 11,
          tooltip: isUnresolved
            ? "Diff disabled: run identity is unresolved"
            : (diffOpen
              ? "Collapse the git status and diff preview"
              : "Inspect uncommitted changes and commits ahead in this checkout"),
          onClick: (_e, evCx) => {
            if (checking() || isUnresolved) return;
            if (diffOpen) {
              tp.openDiffRunId = "";
              evCx.notify();
              return;
            }
            tp.openDiffRunId = r.id;
            evCx.notify();
            evCx.spawn(async (asyncCx) => {
              try {
                const d = await view.client.inspectRunDiff(r);
                tp.diffsByRunId[r.id] = d;
              } catch (e) {
                tp.diffsByRunId[r.id] = { error: String(e?.message || e) };
              }
              asyncCx.notify();
            });
          },
        }),
      ),
    )
    .when(Boolean(r.worktree || (r.repo && r.branch)), (el) =>
      el.child(
        btn(t, `temps-review-${r.id}`, "Review", {
          disabled: isUnresolved || machineDown,
          px: 9,
          py: 4,
          textSize: 11,
          tooltip: isUnresolved
            ? "Review disabled: run identity is unresolved"
            : "Open Review & Merge cockpit with hunks, line comments, and overlap warnings",
          onClick: () => openReviewCockpit(r.bead_id || "", r.id),
        }),
      ),
    )
    .child(
      btn(t, `temps-resume-${r.id}`, "Resume", {
        disabled: !canResume,
        px: 9,
        py: 4,
        textSize: 11,
        tooltip: "Open spawn dialog prefilled with this run's bead, agent, and machine",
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
    .when(Boolean(r.worktree_kept) && r.status !== "starting" && r.status !== "running", (el) => {
      const rowCleanBusy = isBusyKey(tp, `clean:${r.id}`);
      return el.child(
        btn(
          t,
          `temps-clean-${r.id}`,
          rowCleanBusy ? "Cleaning..." : (confirmClean ? "Confirm force clean" : "Clean worktree"),
          {
            danger: confirmClean,
            disabled: !canClean,
            loading: rowCleanBusy,
            px: 9,
            py: 4,
            textSize: 11,
            tooltip: isUnresolved
              ? "Clean disabled: run identity is unresolved (repair identity before cleaning)"
              : (confirmClean
                ? "Force remove worktree and branch even with uncommitted or unmerged changes (--yes)"
                : "Remove this run's checkout directory and branch if clean"),
            onClick: (_e, evCx) => cleanTempRun(view, tp, evCx, r),
          },
        ),
      );
    });
}

function renderTempDiffBox(t, r, diff) {
  return v_flex()
    .id(`temps-diff-box-${r.id}`)
    .p(8)
    .gap(4)
    .rounded(6)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .text_size(11)
    .when(!diff, (inner) => inner.child(div().text_color(t.dim).child("Inspecting worktree diff...")))
    .when(Boolean(diff?.error), (inner) => inner.child(div().text_color(t.blocked).child(diff.error)))
    .when(Boolean(diff && !diff.error), (inner) =>
      inner
        .child(
          div()
            .text_color(t.muted)
            .child(
              `${diff.commitCount} commit(s) ahead of ${(diff.base_commit || "").slice(0, 8) || "base"}${diff.dirty ? " + uncommitted changes" : ""}`,
            ),
        )
        .when(Boolean(diff.statusPorcelain), (d) =>
          d.child(div().text_color(t.foreground).child(diff.statusPorcelain)),
        )
        .when(Boolean(diff.diffStat), (d) =>
          d.child(div().text_color(t.foreground).child(diff.diffStat)),
        )
        .when(Boolean(diff.workingDiffStat), (d) =>
          d.child(div().text_color(t.muted).child(diff.workingDiffStat)),
        )
        .when(!diff.statusPorcelain && !diff.diffStat && !diff.workingDiffStat, (d) =>
          d.child(div().text_color(t.dim).child("Clean worktree with no changes.")),
        ),
    );
}

function renderTempRunCard(
  view,
  t,
  state,
  r,
  beadsById,
  liveTermsByCanonical,
  connectedMachines,
  idCtx,
  allTerms,
) {
  const tp = view.temps;
  const bead = r.bead_id ? beadsById[r.bead_id] : null;
  const stColor = runStatusColor(t, r.status);
  const duration = formatDuration(r.started_at, r.ended_at);
  const repairReasons = formatRepairReasons(r);
  const isUnresolved =
    r.identity_state === "unresolved" ||
    !isCanonicalMachine(r.machine) ||
    (Boolean(r.terminal) && !isCanonicalTerminal(r.terminal));
  const termRoute = !isUnresolved && r.terminal && idCtx
    ? routeForCanonicalTerminal(r.terminal, idCtx, allTerms)
    : null;
  const machRoute = !isUnresolved && r.machine && idCtx
    ? routeForCanonicalMachine(r.machine, idCtx)
    : null;
  const liveTerm = !isUnresolved && r.terminal ? (liveTermsByCanonical[r.terminal] || null) : null;
  const termLive = Boolean(
    liveTerm &&
    termRoute?.ok &&
    termRoute?.uiAddress,
  );
  const budget = computeAgentBudget(
    {
      turn: liveTerm?.turn ?? r.last_turn ?? 0,
      run: r,
      term: liveTerm,
      startedAt: r.started_at,
      endedAt: r.ended_at,
    },
    { state },
  );
  const budgetTone = budgetToneColor(t, budget.level);
  const showBudgetPill = (r.status === "starting" || r.status === "running") && budget.level !== "ok";
  const openRoomAddr = termLive ? termRoute.uiAddress : "";
  const displayMachine = isUnresolved
    ? (r.machine ? `${r.machine} (unresolved)` : "unresolved")
    : machineDisplayLabel(r.machine, idCtx);
  const machineDown =
    isUnresolved ||
    (idCtx && machRoute ? !machRoute.reachable : false) ||
    isMachineOffline(r.machine, connectedMachines, idCtx);
  const diffOpen = tp.openDiffRunId === r.id;
  const diff = tp.diffsByRunId[r.id] || null;
  const canResume = state.hubOnline && (!r.bead_id || state.bdOnline) && (isUnresolved || !machineDown);
  const cleanBusy = Boolean(tp.busy) || isBusyKey(tp, `clean:${r.id}`) || isBusyKey(tp, "clean-all") || isBusyKey(tp, "force-clean-all");
  const canClean =
    Boolean(r.worktree_kept) &&
    r.status !== "starting" &&
    r.status !== "running" &&
    state.hubOnline &&
    !isUnresolved &&
    !machineDown &&
    !cleanBusy;

  return v_flex()
    .id(`temps-run-${r.id}`)
    .flex_none()
    .p(10)
    .gap(6)
    .rounded(8)
    .border_1()
    .border_color(isUnresolved ? t.working + "70" : t.border)
    .bg(t.surface)
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(
          div().px(5).py(1).rounded(4).bg(t.raised).border_1().border_color(t.border)
            .text_size(10).text_color(isUnresolved ? t.working : t.muted).child(displayMachine),
        )
        .when(isUnresolved, (el) =>
          el.child(
            div()
              .id(`temps-run-unresolved-${r.id}`)
              .px(5).py(1).rounded(4).bg(t.working + "22")
              .text_size(10).font_semibold().text_color(t.working)
              .child("needs identity repair"),
          ),
        )
        .child(div().text_size(11.5).font_semibold().text_color(t.accent).child(r.bead_id || "(ad-hoc)"))
        .child(
          div().flex_1().min_w(0).truncate().text_size(12).font_medium()
            .child(bead?.title || r.bead_id || "Ad-hoc standby run"),
        )
        .child(
          div().px(5).py(1).rounded(4).bg(t.accent + "20")
            .text_size(10).text_color(t.accent).child(r.agent),
        )
        .child(
          div().px(6).py(1).rounded(4).bg(stColor + "22")
            .text_size(10).font_semibold().text_color(stColor).child(r.status),
        )
        .when(showBudgetPill, (el) =>
          el.child(
            div()
              .id(`temps-budget-${r.id}`)
              .px(6)
              .py(1)
              .rounded(4)
              .bg(`${budgetTone}22`)
              .text_size(10)
              .font_semibold()
              .text_color(budgetTone)
              .tooltip(budget.tooltip)
              .child(budget.suggestionLabel),
          ),
        ),
    )
    .child(
      h_flex()
        .flex_wrap()
        .gap(10)
        .text_size(10.5)
        .text_color(t.muted)
        .child(`run: ${r.id}`)
        .when(Boolean(duration), (el) => el.child(`duration: ${duration}`))
        .when(budget.turns > 0 || r.status === "running" || r.status === "starting", (el) =>
          el.child(`turns: ${budget.turns}`),
        )
        .when(Boolean(budget.hopsLabel), (el) => el.child(`hops: ${budget.hopsLabel}`))
        .when(Boolean(r.outcome), (el) => el.child(`outcome: ${r.outcome}`))
        .when(Boolean(r.branch), (el) => el.child(`branch: ${r.branch}`))
        .child(`worktree: ${r.worktree_kept ? "kept" : "cleaned"}`),
    )
    .when(isUnresolved && Boolean(repairReasons), (el) =>
      el.child(div().text_size(10.5).text_color(t.working).truncate().child(`repair: ${repairReasons}`)),
    )
    .when(Boolean(r.worktree), (el) =>
      el.child(div().text_size(10.5).text_color(t.dim).truncate().child(r.worktree)),
    )
    .child(
      renderTempRunActions(view, t, r, tp, {
        termLive,
        openRoomAddr,
        displayMachine,
        isUnresolved,
        machineDown,
        diffOpen,
        canResume,
        canClean,
      }),
    )
    .when(diffOpen, (el) => el.child(renderTempDiffBox(t, r, diff)));
}

function renderTempsHeaderActions(view, t, state, tp, cleanableWtCount) {
  const pinnedIds = Array.isArray(tp.skippedDirtyRunIds) ? tp.skippedDirtyRunIds : [];
  const showForceClean = pinnedIds.length > 0;
  const forceCount = pinnedIds.length;
  const cleanAllLoading = isBusyKey(tp, "clean-all");
  const forceCleanAllLoading = isBusyKey(tp, "force-clean-all");
  const cleanAllBusy = Boolean(tp.busy) || cleanAllLoading || forceCleanAllLoading;
  const reconcileBusy = Boolean(tp.busy) || isBusyKey(tp, "reconcile");
  const actions = [
    btn(t, "temps-btn-clean-all", cleanAllLoading ? "Cleaning..." : `Clean finished (${cleanableWtCount})`, {
      disabled: cleanAllBusy || !state.hubOnline || cleanableWtCount === 0,
      loading: cleanAllLoading,
      px: 9,
      py: 4,
      textSize: 11,
      tooltip: "Remove clean, merged, and closed-bead worktrees on disk (skips live and dirty runs)",
      onClick: (_e, evCx) =>
        runTempsAction(
          view,
          tp,
          evCx,
          "clean-all",
          ["clean", "--all", "--json"],
          (res) => {
            const c = res.data?.counts || {};
            const cleaned = Number(c.cleaned) || 0;
            const dirty = Number(c.skipped_unmerged) || 0;
            const live = Number(c.skipped_live) || 0;
            const failed = Number(c.failed) || 0;
            const nextPinned = extractSkippedUnmergedRunIds(res.data);
            tp.skippedDirtyRunIds = nextPinned;
            tp.skippedDirtyCount = nextPinned.length;
            tp.cleanAttempted = true;
            tp.status = `Cleaned ${cleaned} worktree(s) (${dirty} dirty/unmerged, ${live} live, ${failed} failed)`;
            if (dirty > 0 && nextPinned.length === 0) {
              tp.error = "CLI did not return skipped run IDs; clean remaining worktrees individually or upgrade team CLI.";
            }
          },
          "Clean finished failed",
        ),
    }),
  ];
  if (showForceClean) {
    actions.push(
      btn(
        t,
        "temps-btn-force-clean-all",
        forceCleanAllLoading
          ? "Force cleaning..."
          : (tp.confirmForceClean ? `Confirm force clean (${forceCount})?` : `Force clean (${forceCount})`),
        {
          danger: true,
          disabled: cleanAllBusy || !state.hubOnline,
          loading: forceCleanAllLoading,
          px: 9,
          py: 4,
          textSize: 11,
          tooltip: tp.confirmForceClean
            ? `Confirm permanent deletion of the ${forceCount} previously skipped dirty/unmerged worktree(s) (--yes)`
            : `Remove the ${forceCount} previously skipped dirty/unmerged worktree(s) with --yes (click twice to confirm)`,
          onClick: (_e, evCx) => {
            if (checking() || cleanAllBusy) return;
            if (!tp.confirmForceClean) {
              tp.confirmForceClean = true;
              tp.confirmForceCleanRunId = "";
              evCx.notify();
              return;
            }
            const targetIds = pinnedIds.slice();
            if (targetIds.length === 0) return;
            tp.confirmForceClean = false;
            tp.confirmForceCleanRunId = "";
            runBusyKey(evCx, tp, "force-clean-all", async (_asyncCx, sleepOpts) => {
              let cleaned = 0;
              let failed = 0;
              const remaining = [];
              const errors = [];
              for (const runId of targetIds) {
                try {
                  const res = await view.client.runTeamCli(["clean", runId, "--yes", "--json"]);
                  if (res?.ok) cleaned += 1;
                  else {
                    failed += 1;
                    remaining.push(runId);
                    if (res?.error) errors.push(`${runId}: ${res.error}`);
                  }
                } catch (err) {
                  failed += 1;
                  remaining.push(runId);
                  errors.push(`${runId}: ${err?.message || err}`);
                }
              }
              tp.skippedDirtyRunIds = remaining;
              tp.skippedDirtyCount = remaining.length;
              tp.cleanAttempted = remaining.length > 0;
              tp.status = `Force cleaned ${cleaned} worktree(s) (${failed} failed)`;
              if (errors.length > 0) tp.error = errors.join("; ");
              if (typeof view.refreshHubAfterMutation === "function") {
                await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
              } else {
                view.bumpRefresh();
              }
            });
          },
        },
      ),
    );
  }
  actions.push(
    btn(t, "temps-btn-reconcile", reconcileBusy ? "Reconciling..." : "Reconcile now", {
      primary: true,
      disabled: reconcileBusy || !state.hubOnline,
      loading: reconcileBusy,
      px: 9,
      py: 4,
      textSize: 11,
      tooltip: "Sync hub run statuses against live terminals and heal false exits",
      onClick: (_e, evCx) =>
        runTempsAction(
          view,
          tp,
          evCx,
          "reconcile",
          ["reconcile", "--json"],
          (res) => {
            const exited = res.data?.exited_unreported?.length || 0;
            tp.status = `Reconciled (${res.data?.checked || 0} checked, ${exited} exited_unreported)`;
          },
          "Reconcile failed",
        ),
    }),
    refreshIconBtn(view, t, "temps-btn-refresh", {
      tooltip: "Refresh worker runs and worktree status",
      onClick: (_e, evCx) => {
        tp.confirmForceClean = false;
        tp.confirmForceCleanRunId = "";
        view.forceRefresh(evCx);
      },
    }),
  );
  return actions;
}

function renderTempsPager(t, tp, shownCount, totalCount, hiddenCount, displayLimit) {
  return h_flex()
    .id("temps-list-pager")
    .flex_none()
    .px(10)
    .py(7)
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
            ? `Showing ${shownCount} of ${totalCount} runs (${hiddenCount} remaining)`
            : `Showing all ${totalCount} runs`,
        ),
    )
    .when(hiddenCount > 0, (el) =>
      el.child(
        btn(t, "temps-show-more", `Show +${DEFAULT_TEMPS_LIMIT} more (${hiddenCount} remaining)`, {
          px: 8,
          py: 3,
          textSize: 10.5,
          tooltip: `Load ${DEFAULT_TEMPS_LIMIT} more worker runs into the list`,
          onClick: (_e, evCx) => {
            tp.displayLimit = displayLimit + DEFAULT_TEMPS_LIMIT;
            evCx.notify();
          },
        }),
      ),
    )
    .when(displayLimit > DEFAULT_TEMPS_LIMIT, (el) =>
      el.child(
        btn(t, "temps-reset-limit", `Latest ${DEFAULT_TEMPS_LIMIT}`, {
          px: 8,
          py: 3,
          textSize: 10.5,
          tooltip: `Collapse visible worker runs back to the latest ${DEFAULT_TEMPS_LIMIT}`,
          onClick: (_e, evCx) => {
            tp.displayLimit = DEFAULT_TEMPS_LIMIT;
            evCx.notify();
          },
        }),
      ),
    );
}

export function renderTemps(view, _cx, t, state) {
  const tp = view.temps;
  const runs = state.runs || [];
  const beadsById = indexBy(state.beads, (b) => b.id);
  const idCtx = getIdentityContext(state);
  const allTerms = terminals() || [];
  const liveTermsByCanonical = {};
  const termsByCanonicalMap = new Map();
  for (const term of allTerms) {
    if (!term?.address) continue;
    if (idCtx) {
      const norm = normalizeTerminalAddress(term.address, idCtx);
      if (norm.ok && norm.canonical) {
        const prev = termsByCanonicalMap.get(norm.canonical);
        if (!prev || (prev.state !== "live" && term.state === "live")) {
          termsByCanonicalMap.set(norm.canonical, term);
        }
        if (term.state === "live") liveTermsByCanonical[norm.canonical] = term;
      }
    } else if (term.state === "live" && isCanonicalTerminal(term.address)) {
      liveTermsByCanonical[term.address] = term;
    }
  }
  const connectedMachines = machines();

  const isLiveRun = (r) => r.status === "starting" || r.status === "running";
  const isFailedRun = (r) =>
    r.status === "launch_stalled" || r.status === "exited_unreported" || r.status === "aborted";
  let actionableCount = 0;
  let activeCount = 0;
  let worktreesCount = 0;
  let failedCount = 0;
  const filterKey = tp.filter || "actionable";
  const filtered = [];
  for (let i = 0; i < runs.length; i += 1) {
    const r = runs[i];
    const live = isLiveRun(r);
    const failed = isFailedRun(r);
    const wt = !live && r.worktree_kept === true;
    const bead = failed && !live && r.worktree_kept !== true && r.bead_id ? beadsById[r.bead_id] : null;
    const actionable = live || r.worktree_kept === true || (failed && Boolean(bead && bead.status !== "closed"));
    if (live) activeCount += 1;
    if (failed) failedCount += 1;
    if (wt) worktreesCount += 1;
    if (actionable) actionableCount += 1;
    const matches = filterKey === "actionable"
      ? actionable
      : (filterKey === "active" ? live : (filterKey === "worktrees" ? wt : (filterKey === "failed" ? failed : true)));
    if (matches) filtered.push(r);
  }
  const displayLimit = Math.max(DEFAULT_TEMPS_LIMIT, Number(tp.displayLimit) || DEFAULT_TEMPS_LIMIT);
  const visibleRuns = filtered.length > displayLimit ? filtered.slice(0, displayLimit) : filtered;
  const hiddenCount = Math.max(0, filtered.length - visibleRuns.length);

  const feedback = statusFeedbackBanner(t, "temps-feedback", tp.error, tp.status);

  const filterChip = (id, key, label, tooltip) =>
    pill(
      t,
      id,
      label,
      filterKey === key,
      (_e, evCx) => {
        tp.filter = key;
        tp.displayLimit = DEFAULT_TEMPS_LIMIT;
        tp.confirmForceClean = false;
        tp.confirmForceCleanRunId = "";
        evCx.notify();
      },
      { bgInactive: t.raised, py: 3, tooltip },
    );

  const filterSpecs = [
    ["actionable", `Actionable (${actionableCount})`, "Show live runs, unfinished failures, and runs retaining disk checkouts"],
    ["active", `Active (${activeCount})`, "Show sessions that are currently starting or running"],
    ["worktrees", `Worktrees (${worktreesCount})`, "Show finished or stalled runs that still keep a checkout on disk"],
    ["failed", `Failed (${failedCount})`, "Show runs that stalled on launch, exited unexpectedly, or aborted"],
    ["history", `History (${runs.length})`, "Show every recorded worker run including cleaned entries"],
  ];

  return v_flex()
    .id("team-panel-temps")
    .size_full()
    .min_h(0)
    .bg(t.canvas)
    .text_color(t.foreground)
    .child(
      panelHeader(
        t,
        "temps",
        "Temps",
        `${actionableCount} actionable / ${runs.length} worker runs`,
        renderTempsHeaderActions(view, t, state, tp, worktreesCount),
      ),
    )
    .child(
      h_flex()
        .id("temps-filter-bar")
        .flex_none()
        .px(16)
        .py(8)
        .gap(6)
        .items_center()
        .bg(t.chrome)
        .border_b(1)
        .border_color(t.border)
        .children(filterSpecs.map(([key, label, tip]) => filterChip(`temps-filter-${key}`, key, label, tip))),
    )
    .when(!state.hubOnline, (el) =>
      el.child(
        offlineBanner(
          t,
          "temps-offline-banner",
          state.offlineReason || "team-hub is unreachable",
          (_e, evCx) => view.forceRefresh(evCx),
        ),
      ),
    )
    .when(Boolean(feedback), (el) => el.child(feedback))
    .child(
      v_flex()
        .id("temps-list-scroll")
        .flex_1()
        .min_h(0)
        .p(14)
        .gap(8)
        .overflow_y_scrollbar()
        .when(filtered.length === 0, (el) =>
          el.child(
            div().p(14).rounded(8).bg(t.surface).border_1().border_color(t.border)
              .text_size(12).text_color(t.dim).child("No worker runs match the current filter."),
          ),
        )
        .children(
          visibleRuns.map((r) =>
            renderTempRunCard(
              view, t, state, r, beadsById, liveTermsByCanonical, connectedMachines, idCtx, termsByCanonicalMap.size > 0 ? termsByCanonicalMap : allTerms,
            ),
          ),
        )
        .when(filtered.length > DEFAULT_TEMPS_LIMIT, (el) =>
          el.child(renderTempsPager(t, tp, visibleRuns.length, filtered.length, hiddenCount, displayLimit)),
        ),
    );
}
