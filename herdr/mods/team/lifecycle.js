// Role initializers, command routing, and async refresh/reconcile/drawer coordinators.

import { InputState } from "gpui-base";
import { checking, shared, setShared, terminals, agents, focused } from "herdr";
import { SHARED_KEYS } from "./constants.js";
import { bindField, getBusySet, runBusyKey, runOptimistic } from "./views/ui.js";
import {
  applyOptimisticBeadColumn,
  beadMatchesColumn,
  bumpDataVersion,
  clearPendingOverlay,
  commitOverlayInState,
  requestHubRefresh,
  spliceBeadIntoState,
  updateStateForBeadColumn,
} from "./client_optimistic.js";
import { createDropdownSearchState } from "./views/dropdown.js";
import { withTimeout, makeSleepFn } from "./client_transport.js";
import {
  REFRESH_EVICT_GRACE_MS,
  REFRESH_OVERALL_TIMEOUT_MS,
  resolveRefreshOverallTimeoutMs,
} from "./client_refresh.js";
import {
  focusAgentInRoom,
  saveQuickSavedView,
  createWindowLabelSyncState,
  maybeSyncWindowLabels as syncWindowLabelsPass,
} from "./views/helpers.js";
import { getIdentityContext, resolveUiTerminalAddress } from "./views/helpers/queue.js";
import { isTerminalLive, matchesLocalNormalizedAddr } from "./views/helpers/terminal_kind.js";
import { resolveFleetIndexes } from "./views/helpers/fleet_indexes.js";
import { maybeAutoReconcileLocal, maybeDrainLocalQueue, maybeProbeRecentLaunches, scheduleInspectPrompt } from "./lifecycle_queue.js";
import { handleSidebarCommand } from "./lifecycle_commands.js";
import { initBoardState } from "./views/board/index.js";
import { initOverviewState } from "./views/overview/index.js";
import { maybeAutoRefreshOverview } from "./views/overview/state.js";
import { initInboxState } from "./views/inbox/index.js";
import { initMemoryState } from "./views/memory.js";
import { initTempsState } from "./views/temps.js";
import { initAutomationsState } from "./views/automations/index.js";
import { initAgentEditorState } from "./views/agent_editor.js";
import { initStudioState } from "./views/agents_studio/index.js";
import { initConfigState } from "./views/config/index.js";
import { initTimelineState } from "./views/timeline/index.js";
import { initSpacesLauncherState } from "./views/sidebar/spaces_launcher.js";

export { handleSidebarCommand, makeSleepFn, maybeAutoReconcileLocal, maybeDrainLocalQueue, maybeProbeRecentLaunches, scheduleInspectPrompt };

export function initSidebarState(view) {
  view.agentSearchText = String(shared(SHARED_KEYS.SIDEBAR_SEARCH) || "");
  view.agentSearchFocused = false;
  view.sidebarProjectMenuOpen = false;
  view.sidebarMachineMenuOpen = false;
  view.sidebarSavedViewsMenuOpen = false;
  view.sidebarQuickSaveOpen = false;
  view.sidebarQuickSaveName = "";
  view.lastAppliedSidebarFiltersNonce = 0;
  view.lastAutoReconcileAt = 0;
  view.autoReconciling = false;
  view.drainingLocalQueue = false;
  view.lastLocalDrainAt = 0;
  view.probingLaunches = false;
  view.lastBadgeText = undefined;
  view.seenAttentionKeys = null;
  view.escalationFiredAt = new Map();
  view.windowLabelSync = view.client?._windowLabelSync || createWindowLabelSyncState();
  if (view.client) view.client._windowLabelSync = view.windowLabelSync;
  view.agentSearchInput = bindField(
    view,
    "agentSearchText",
    InputState.new({ value: view.agentSearchText, placeholder: "Search agents, status, role, bead..." }),
    {
      focusKey: "agentSearchFocused",
      onChange: (next) => {
        setShared(SHARED_KEYS.SIDEBAR_SEARCH, next);
      },
    },
  );
  view.sidebarQuickSaveInput = bindField(
    view,
    "sidebarQuickSaveName",
    InputState.new({ placeholder: "View name..." }),
  );
  view.sidebarQuickSaveInput.on("submit", (_e, evCx) => {
    saveQuickSavedView(view.sidebarQuickSaveName, view, evCx);
  });
  view.sidebarProjectSearch = createDropdownSearchState({ placeholder: "Search projects..." });
  view.sidebarMachineSearch = createDropdownSearchState({ placeholder: "Search machines..." });
  view.sidebarSavedViewsSearch = createDropdownSearchState({ placeholder: "Search saved views..." });
  initSpacesLauncherState(view);
}

export function initComposerState(view) {
  view.sendMode = "send";
  view.composerText = "";
  view.composerDraftsByAddr = {};
  view.composerFocused = false;
  if (!checking()) setShared(SHARED_KEYS.COMPOSER_FOCUSED, false);
  view.composerError = "";
  view.composerStatus = "";
  view.composerCanSwitchSteer = null;
  view.composerQueueBusyId = "";
  view.composerQueueBusyIds = new Set();
  view.composerQueueBusyAddrs = new Set();
  view.composerLastTerminalAddr = null;
  view.composerLastTerminalKey = null;
  view.sending = false;
  view.composerSendingAddrs = new Set();
  view.composerInput = InputState.new({ placeholder: "Message agent..." });
  view.composerInput.on("change", (_e, evCx) => {
    const next = view.composerInput.value();
    if (next === view.composerText) return;
    view.composerText = next;
    const key = view.composerLastTerminalKey || view.composerLastTerminalAddr;
    if (key) {
      if (!view.composerDraftsByAddr) view.composerDraftsByAddr = {};
      view.composerDraftsByAddr[key] = next;
    }
    view.composerStatus = "";
    evCx.notify();
  });
  view.composerInput.on("focus", (_e, evCx) => {
    view.composerFocused = true;
    if (!checking()) setShared(SHARED_KEYS.COMPOSER_FOCUSED, true);
    evCx.notify();
  });
  view.composerInput.on("blur", (_e, evCx) => {
    view.composerFocused = false;
    if (!checking()) setShared(SHARED_KEYS.COMPOSER_FOCUSED, false);
    evCx.notify();
  });
  view.composerInput.on("submit", (_e, evCx) => {
    view.submitComposer(evCx);
  });
}

export function initDrawerState(view) {
  view.drawerTargetBeadId = "";
  view.drawerTargetRunId = "";
  view.drawerTargetTerminalAddr = "";
  view.drawerBeadId = "";
  view.drawerBeadDetail = null;
  view.drawerDiffRunId = "";
  view.drawerDiff = null;
  view.drawerLoading = false;
  view.drawerLoadingStartedAt = 0;
  view.drawerSeq = 0;
  view.drawerBusy = false;
  view.drawerBusyKeys = new Set();
  view.drawerError = "";
  view.confirmForceClean = false;
  view.journalShowOlder = false;
  view.journalConfirmClearAddr = "";
  view.linkProfileMenuOpen = false;
  view.linkProfileSearch = createDropdownSearchState({ placeholder: "Search agent profiles..." });
  view.drawerExpandedKeys = new Set();
  view.shellTailByAddr = {};
  initAgentEditorState(view, "drawer");
}

export function initPanelState(view, cx = null) {
  view.overview = initOverviewState(view);
  view.board = initBoardState();
  view.inbox = initInboxState(view, cx);
  view.memory = initMemoryState();
  view.temps = initTempsState();
  view.timeline = initTimelineState();
  initAgentEditorState(view, "studio");
  initStudioState(view);
  initAutomationsState(view);
  initConfigState(view);
}

export function ensureEventStream(view, cx, opts = {}) {
  if (checking() || view?.role !== "sidebar") return null;
  return view.client.ensureEventStream(cx, {
    ...opts,
    onChange: (_res, streamCx) => {
      bumpDataVersion();
      if (typeof streamCx?.notify === "function") streamCx.notify();
    },
  });
}

const USAGE_POLL_INTERVAL_MS = 30000;

function maybeRefreshUsage(view, cx, now = Date.now()) {
  if (checking() || view?.role !== "sidebar") return;
  const client = view.client;
  if (!client?.state?.hasSynced || client._usageInFlight) return;
  if (now - (client._lastUsageRefreshMs || 0) < USAGE_POLL_INTERVAL_MS) return;
  if (!cx || typeof cx.spawn !== "function") return;
  client._lastUsageRefreshMs = now;
  cx.spawn(async (asyncCx) => {
    try {
      const sleepFn = makeSleepFn(asyncCx);
      const res = await client.refreshUsage(sleepFn ? { sleep: sleepFn } : {});
      if (res?.changed) {
        bumpDataVersion();
        asyncCx.notify();
      }
    } catch {
      // Usage telemetry is non-critical; local errors are recorded on client.state.
    }
  });
}

export function triggerRefresh(view, cx, force = false, opts = {}) {
  if (checking()) return;
  const now = Date.now();
  maybeRefreshUsage(view, cx, now);
  if (!force && typeof view.client?.isPollDue === "function" && !view.client.isPollDue(now)) {
    return;
  }
  if (view.refreshing) {
    const ageMs = now - (view.refreshingStartedAt || 0);
    const activeTimeoutMs = Number(view.refreshingTimeoutMs) > 0
      ? Number(view.refreshingTimeoutMs)
      : (Number(view.client?.inFlightTimeoutMs) > 0 ? Number(view.client.inFlightTimeoutMs) : REFRESH_OVERALL_TIMEOUT_MS);
    const evictAfterMs = activeTimeoutMs + REFRESH_EVICT_GRACE_MS;
    if (!force && ageMs < evictAfterMs) return;
    if (force && ageMs < evictAfterMs && opts?.fromRender) return;
  }
  const seq = ++view.refreshSeq;
  view.refreshing = true;
  view.refreshingStartedAt = now;
  view.refreshingTimeoutMs = resolveRefreshOverallTimeoutMs(opts);
  if (force && !opts?.fromRender && typeof cx?.notify === "function") {
    cx.notify();
  }
  cx.spawn(async (asyncCx) => {
    try {
      const sleepFn = makeSleepFn(asyncCx);
      const res = await view.client.refreshAll(force, {
        ...(sleepFn ? { sleep: sleepFn } : {}),
        ...(opts?.timeoutMs ? { timeoutMs: opts.timeoutMs } : {}),
        ...(opts?.overallTimeoutMs ? { overallTimeoutMs: opts.overallTimeoutMs } : {}),
        ...(opts?.refreshIdentity ? { refreshIdentity: true } : {}),
      });
      const shouldBump = Boolean(res?.changed) || (Boolean(force) && !opts?.fromRender);
      if (seq === view.refreshSeq && shouldBump) {
        const epoch = Number(res?.epoch);
        const alreadyBumped =
          Number.isFinite(epoch) &&
          epoch > 0 &&
          view.client?._lastDataVersionEpoch === epoch;
        if (!alreadyBumped) {
          if (view.client && Number.isFinite(epoch) && epoch > 0) {
            view.client._lastDataVersionEpoch = epoch;
          }
          bumpDataVersion();
        }
      }
      if (view.role === "sidebar") {
        ensureEventStream(view, asyncCx);
      }
    } catch {
      // Offline state is recorded on client.state.
    } finally {
      if (seq === view.refreshSeq) {
        view.refreshing = false;
        view.refreshingTimeoutMs = 0;
      }
      asyncCx.notify();
    }
  });
}

export function refreshDrawerData(view, cx, beadId, runRec, force, opts = {}) {
  if (checking()) return;
  if (!beadId && !runRec) return;
  const now = Date.now();
  if (view.drawerLoading) {
    const ageMs = now - (view.drawerLoadingStartedAt || 0);
    if (!force && !opts?.restart && ageMs < 15000) return;
  }
  const seq = ++view.drawerSeq;
  view.drawerLoading = true;
  view.drawerLoadingStartedAt = now;
  if (force && typeof cx?.notify === "function") cx.notify();
  cx.spawn(async (asyncCx) => {
    const sleepFn = makeSleepFn(asyncCx);
    const overallTimeoutMs = Number(opts?.overallTimeoutMs) > 0 ? Number(opts.overallTimeoutMs) : 15000;
    const reqTimeoutMs = Number(opts?.timeoutMs) > 0 ? Number(opts.timeoutMs) : undefined;
    try {
      const tasks = [];
      if (beadId) {
        tasks.push(
          view.client
            .getBeadDetail(beadId, {
              ...(sleepFn ? { sleep: sleepFn } : {}),
              ...(reqTimeoutMs ? { timeoutMs: reqTimeoutMs } : {}),
            })
            .then((detail) => {
              if (seq === view.drawerSeq && view.drawerTargetBeadId === beadId) {
                view.drawerBeadId = beadId;
                view.drawerBeadDetail = detail;
              }
            })
            .catch(() => null),
        );
      }
      if (runRec && runRec.worktree) {
        tasks.push(
          view.client
            .inspectRunDiff(runRec)
            .then((diff) => {
              if (seq === view.drawerSeq && view.drawerTargetRunId === (runRec.id || "")) {
                view.drawerDiffRunId = runRec.id || "";
                view.drawerDiff = diff;
              }
            })
            .catch(() => null),
        );
      }
      await withTimeout(Promise.allSettled(tasks), overallTimeoutMs, "refreshDrawerData", sleepFn).catch(() => null);
      if (seq === view.drawerSeq && force) view.bumpRefresh();
    } finally {
      if (seq === view.drawerSeq) view.drawerLoading = false;
      asyncCx.notify();
    }
  });
}

function isDrawerOnBead(view, beadId) {
  return Boolean(view && beadId && view.drawerTargetBeadId === beadId);
}

export function completeActiveBead(view, cx, beadId, outcome) {
  if (checking() || view.drawerBusy || !beadId) return;
  const busySet = getBusySet(view, "drawerBusyKeys");
  const reviewKey = `complete:review:${beadId}`;
  const doneKey = `complete:done:${beadId}`;
  if (busySet && (busySet.has(reviewKey) || busySet.has(doneKey))) return;

  if (outcome === "review") {
    runOptimistic(view, cx, {
      entityType: "bead",
      entityId: beadId,
      apply: (b) => applyOptimisticBeadColumn(b, "Awaiting merge"),
      matchesServer: (b) => beadMatchesColumn(b, "Awaiting merge"),
      applyState: (draft, clonedMeta) => updateStateForBeadColumn(draft, beadId, "Awaiting merge", clonedMeta),
      commitOpts: { column: "Awaiting merge" },
      detachOnBgHost: true,
      errorTarget: view,
      errorKey: "drawerError",
      notifyOnError: (errMsg) => ({
        title: `Failed to complete ${beadId}`,
        body: errMsg,
        level: "error",
      }),
      onOptimisticApplied: () => {
        getBusySet(view, "drawerBusyKeys")?.add(reviewKey);
      },
      mutate: async (sleepOpts) => {
        const res = await view.client.runTeamCli(["complete", beadId, "--outcome", "review", "--json"]);
        if (!res?.ok) {
          throw new Error(res?.error || "Failed to update bead");
        }
        const fresh = await view.client
          .getBeadDetail(beadId, sleepOpts)
          .catch(() => null);
        return { res, fresh };
      },
      onSuccess: async ({ result, registered, sleepOpts }) => {
        view.drawerBusyKeys?.delete(reviewKey);
        const [{ spec, token }] = registered;
        const fresh = result?.fresh;
        if (fresh && fresh.id === beadId) {
          if (isDrawerOnBead(view, beadId)) {
            view.drawerBeadId = beadId;
            view.drawerBeadDetail = fresh;
          }
          spliceBeadIntoState(view.client, fresh, { column: "Awaiting merge" });
        } else {
          commitOverlayInState(view.client, spec, token);
        }
        clearPendingOverlay(view.client, spec.entityType, spec.entityId, token);
        requestHubRefresh(view);
      },
      onRollback: () => {
        view.drawerBusyKeys?.delete(reviewKey);
      },
    });
    return;
  }

  runBusyKey(
    cx,
    view,
    doneKey,
    {
      setKey: "drawerBusyKeys",
      errorKey: "drawerError",
      statusKey: "",
      detachOnBgHost: true,
      client: view.client,
      notifyOnError: (errMsg) => ({
        title: `Approve & Close failed (${beadId})`,
        body: errMsg,
        level: "error",
      }),
    },
    async (_asyncCx, sleepOpts) => {
      const res = await view.client.runTeamCli(["complete", beadId, "--outcome", outcome, "--json"]);
      if (!res.ok) {
        if (isDrawerOnBead(view, beadId)) {
          view.drawerError = res.error || "Failed to update bead";
        }
        return;
      }
      if (outcome === "done" && res.data?.outcome && res.data.outcome !== "done") {
        if (isDrawerOnBead(view, beadId)) {
          view.drawerError =
            res.data?.verification_gate?.reason ||
            `Passing verification required for done; ${beadId} landed in ${res.data.outcome}.`;
        }
      }
      const fresh = await view.client
        .getBeadDetail(beadId, sleepOpts)
        .catch(() => (isDrawerOnBead(view, beadId) ? view.drawerBeadDetail : null));
      if (isDrawerOnBead(view, beadId)) {
        view.drawerBeadId = beadId;
        view.drawerBeadDetail = fresh;
      }
      if (fresh && fresh.id && typeof view.client?.spliceBead === "function") {
        view.client.spliceBead(fresh);
      }
      requestHubRefresh(view);
    },
  );
}

export function maybeRecoverExitedRoomShell(view, cx) {
  if (checking()) return false;
  if ((shared(SHARED_KEYS.VIEW) || "room") !== "room") return false;
  const activeShell = String(shared(SHARED_KEYS.ROOM_ACTIVE_TERMINAL) || "").trim();
  if (!activeShell) {
    if (view) view._roomShellMissingTicks = 0;
    return false;
  }
  const allTerms = terminals() || [];
  const state = view?.client?.snapshot ? view.client.snapshot() : {};
  const idCtx = getIdentityContext(state);
  const checkAddr = resolveUiTerminalAddress(activeShell, idCtx, allTerms);
  const term = checkAddr
    ? allTerms.find((t) => matchesLocalNormalizedAddr(checkAddr, t?.address))
    : null;
  if (term) {
    if (view) view._roomShellMissingTicks = 0;
    if (isTerminalLive(term)) return false;
  } else {
    const missingTicks = (view?._roomShellMissingTicks || 0) + 1;
    if (view) view._roomShellMissingTicks = missingTicks;
    if (missingTicks < 2) return false;
    if (view) view._roomShellMissingTicks = 0;
  }
  setShared(SHARED_KEYS.ROOM_ACTIVE_TERMINAL, "");
  const selAgent = String(shared(SHARED_KEYS.SELECTED_TERMINAL) || "").trim();
  if (selAgent && !shared(SHARED_KEYS.COMPOSER_FOCUSED)) {
    focusAgentInRoom(selAgent, cx, { identityContext: idCtx, terminals: allTerms });
  }
  cx?.notify?.();
  return true;
}

export function maybeSyncWindowLabels(view, cx) {
  if (checking() || view?.role !== "sidebar") return false;
  const state = view.client?.snapshot ? view.client.snapshot() : {};
  const liveAgents = agents() || [];
  const allTerminals = terminals() || [];
  const focusedInfo = focused();
  const cards = resolveFleetIndexes(view, state, liveAgents, allTerminals, focusedInfo).cards;
  return syncWindowLabelsPass(view, cx, cards, state, { allTerminals });
}

export function maybeBackgroundSummaryTick(view, cx) {
  if (checking() || view?.role !== "sidebar") return false;
  if (shared(SHARED_KEYS.VIEW) === "overview") return false;
  const sumCfg = view.client?.config?.summary || view.client?.state?.config?.summary || {};
  if (sumCfg.enabled === false || sumCfg.background_journal === false) return false;
  if (!String(sumCfg.api_url || "").trim()) return false;
  maybeAutoRefreshOverview(view, cx, { background: true, cooldownMs: 60000 });
  return true;
}

export function cleanRunWorktree(view, cx, runId, forceYes) {
  if (checking() || view.drawerBusy || !runId) return;
  runBusyKey(
    cx,
    view,
    `clean:${runId}`,
    {
      setKey: "drawerBusyKeys",
      errorKey: "drawerError",
      statusKey: "",
      detachOnBgHost: true,
      client: view.client,
      notifyOnError: (errMsg) => ({
        title: "Clean worktree failed",
        body: errMsg,
        level: "error",
      }),
    },
    async (_asyncCx, sleepOpts) => {
      const args = ["clean", runId, "--json"];
      if (forceYes) args.push("--yes");
      const res = await view.client.runTeamCli(args);
      if (!res.ok) {
        if (res.data?.error === "unmerged_work") {
          view.confirmForceClean = true;
          view.drawerError = "Worktree has uncommitted or unmerged changes. Click Force clean (--yes) to remove.";
        } else {
          view.drawerError = res.error || "Failed to clean worktree";
        }
        return;
      }
      view.confirmForceClean = false;
      view.drawerDiff = null;
      requestHubRefresh(view);
    },
  );
}
