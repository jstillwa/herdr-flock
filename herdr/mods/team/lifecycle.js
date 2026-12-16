// Role initializers, command routing, and async refresh/reconcile/drawer coordinators.

import { InputState } from "gpui-base";
import { checking, shared, setShared, run, openOverlay, terminals, agents, focused, notify } from "herdr";
import { SHARED_KEYS, SENTINELS } from "./constants.js";
import { bindField, getBusySet, runBusyKey, runOptimistic } from "./views/ui.js";
import {
  applyOptimisticBeadColumn,
  beadMatchesColumn,
  clearPendingOverlay,
  commitOverlayInState,
  spliceBeadIntoState,
  updateStateForBeadColumn,
} from "./client_optimistic.js";
import { createDropdownSearchState } from "./views/dropdown.js";
import { withTimeout, makeSleepFn } from "./client_transport.js";
import {
  focusAgentInRoom,
  openRoomView,
  openShellsView,
  summonShepherd,
  collectAgentCards,
  sortAgentCards,
  buildLeadLookup,
  findParentLeadCard,
  collectProjects,
  cardMatchesProject,
  resolveFocusedContext,
  collectBlockedPrompts,
  computeCounts,
  getSavedViews,
  applySavedView,
  saveQuickSavedView,
  getSelectedAgentsSet,
  getCollapsedLeadsSet,
  setCollapsedLeads,
  isCardSelected,
  buildTargetFromCard,
  createWindowLabelSyncState,
  maybeSyncWindowLabels as syncWindowLabelsPass,
} from "./views/helpers.js";
import { getIdentityContext, resolveUiTerminalAddress } from "./views/helpers/queue.js";
import { isTerminalLive, matchesLocalNormalizedAddr } from "./views/helpers/terminal_kind.js";
import { resolveFleetIndexes } from "./views/helpers/fleet_indexes.js";
import { maybeAutoReconcileLocal, maybeDrainLocalQueue, maybeProbeRecentLaunches, scheduleInspectPrompt } from "./lifecycle_queue.js";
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
import { UPGRADE_OVERLAY_SPEC, openUpgradeOverlay } from "./views/helpers/updates.js";
import { sortHerdrSpaces } from "./views/sidebar/space_groups.js";

export { makeSleepFn, maybeAutoReconcileLocal, maybeDrainLocalQueue, maybeProbeRecentLaunches, scheduleInspectPrompt };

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

const VIEW_COMMANDS = new Set([
  "overview",
  "board",
  "inbox",
  "automations",
  "memory",
  "agents",
  "temps",
  "timeline",
  "config",
]);

const SIDEBAR_AGENT_COMMANDS = {
  agents: "form",
  "agents-raw": "raw",
  "agents-memory": "memory",
};

const OVERLAY_COMMAND_SPECS = {
  "new-task": { width: 540, height: 490 },
  omnibar: { width: 640, height: 480 },
  "saved-views": { width: 560, height: 480 },
  "escalation-rules": { width: 620, height: 620 },
  upgrade: UPGRADE_OVERLAY_SPEC,
};

function handleSidebarBatchSteerCommand(view) {
  const state = view?.client?.snapshot ? view.client.snapshot() : {};
  const selectedSet = getSelectedAgentsSet();
  const cards = collectAgentCards(state, agents() || [], terminals() || [], focused());
  const targets = cards
    .filter((c) => isCardSelected(selectedSet, c))
    .map(buildTargetFromCard)
    .filter(Boolean);
  if (targets.length === 0) {
    notify({
      level: "info",
      title: "Batch Steer",
      body: "Ctrl/Cmd-click or Shift-click agent cards in Sidebar or Overview first.",
    });
    return;
  }
  openOverlay({
    mod: "team",
    kind: "dialog",
    width: 620,
    height: 580,
    props: { role: "overlay", overlayKind: "batch-steer", targets },
  });
}

function handleSidebarFocusLeadCommand(view, cx) {
  const state = view?.client?.snapshot ? view.client.snapshot() : {};
  const liveAgents = agents() || [];
  const allTerms = terminals() || [];
  const focusedInfo = focused();
  const idCtx = getIdentityContext(state);
  const allCards = collectAgentCards(state, liveAgents, allTerms, focusedInfo);
  const leadCards = sortAgentCards({}, allCards.filter((c) => c.isLead));
  if (leadCards.length === 0) {
    notify({ level: "info", title: "Focus Lead", body: "No live Lead agent found" });
    return;
  }
  const activeView = shared(SHARED_KEYS.VIEW) || "room";
  const focusedCtx = resolveFocusedContext(state, liveAgents, allTerms, focusedInfo, shared(SHARED_KEYS.SELECTED_TERMINAL));
  const { leadsByAddr, leadsByCanonical, leadsByProject } = buildLeadLookup(allCards);

  let targetLead = null;
  if (focusedCtx && !focusedCtx.isLead) {
    targetLead = findParentLeadCard(focusedCtx, leadsByAddr, leadsByProject, leadsByCanonical);
  }
  if (!targetLead) {
    const selectedProject = shared(SHARED_KEYS.PROJECT) || SENTINELS.FILTER_ALL;
    const activeProjects = collectProjects(state, allTerms);
    const effectiveProject = selectedProject !== SENTINELS.FILTER_ALL && activeProjects.includes(selectedProject)
      ? selectedProject
      : SENTINELS.FILTER_ALL;
    const projectLeads = effectiveProject !== SENTINELS.FILTER_ALL
      ? leadCards.filter((c) => cardMatchesProject(c, effectiveProject))
      : leadCards;
    const pool = projectLeads.length > 0 ? projectLeads : leadCards;
    const focusedIdx = activeView === "room" && focusedCtx?.isLead
      ? pool.findIndex((c) =>
          (c.canonicalAddress && focusedCtx.canonicalAddress && c.canonicalAddress === focusedCtx.canonicalAddress) ||
          c.address === focusedCtx.address,
        )
      : -1;
    targetLead = focusedIdx >= 0 ? pool[(focusedIdx + 1) % pool.length] : pool[0];
  }
  focusAgentInRoom(targetLead.canonicalAddress || targetLead.address, cx, { identityContext: idCtx, terminals: allTerms });
}

function handleSidebarNextAttentionCommand(view, cx) {
  const state = view?.client?.snapshot ? view.client.snapshot() : {};
  const liveAgents = agents() || [];
  const allTerms = terminals() || [];
  const focusedInfo = focused();
  const idCtx = getIdentityContext(state);
  const activeProjects = collectProjects(state, allTerms);
  const selectedProject = shared(SHARED_KEYS.PROJECT) || SENTINELS.FILTER_ALL;
  const effectiveProject = selectedProject !== SENTINELS.FILTER_ALL && activeProjects.includes(selectedProject)
    ? selectedProject
    : SENTINELS.FILTER_ALL;
  const blockedCards = sortAgentCards({}, collectBlockedPrompts(state, liveAgents, allTerms, focusedInfo))
    .filter((c) => effectiveProject === SENTINELS.FILTER_ALL || cardMatchesProject(c, effectiveProject));
  const counts = computeCounts(state, liveAgents, allTerms);
  const hasInboxOnlyItems = (counts.askMe || 0) > blockedCards.length;

  if (blockedCards.length > 0) {
    const activeView = shared(SHARED_KEYS.VIEW) || "room";
    const focusedCtx = resolveFocusedContext(state, liveAgents, allTerms, focusedInfo, shared(SHARED_KEYS.SELECTED_TERMINAL));
    const focusedIdx = activeView === "room" && focusedCtx
      ? blockedCards.findIndex((c) =>
          (c.canonicalAddress && focusedCtx.canonicalAddress && c.canonicalAddress === focusedCtx.canonicalAddress) ||
          c.address === focusedCtx.address,
        )
      : -1;
    if (focusedIdx >= 0 && blockedCards.length === 1 && hasInboxOnlyItems) {
      setShared(SHARED_KEYS.VIEW, "inbox");
      run("layout.select", { stack: "team-stage", child: "panel-stage" });
      return;
    }
    const nextCard = focusedIdx >= 0 ? blockedCards[(focusedIdx + 1) % blockedCards.length] : blockedCards[0];
    focusAgentInRoom(nextCard.canonicalAddress || nextCard.address, cx, { identityContext: idCtx, terminals: allTerms });
    return;
  }
  if ((counts.askMe || 0) > 0) {
    setShared(SHARED_KEYS.VIEW, "inbox");
    run("layout.select", { stack: "team-stage", child: "panel-stage" });
    return;
  }
  notify({ level: "info", title: "Attention", body: "No agents or Inbox items need your attention" });
}

export function handleSidebarCommand(cmd, view = null, cx = null) {
  if (checking()) return;
  if (cmd in SIDEBAR_AGENT_COMMANDS) {
    setShared(SHARED_KEYS.VIEW, "agents");
    setShared(SHARED_KEYS.STUDIO_TAB, "agents");
    setShared(SHARED_KEYS.AGENT_EDITOR_MODE, SIDEBAR_AGENT_COMMANDS[cmd]);
    run("layout.select", { stack: "team-stage", child: "panel-stage" });
    return;
  }
  if (cmd === "agents-teams") {
    setShared(SHARED_KEYS.VIEW, "agents");
    setShared(SHARED_KEYS.STUDIO_TAB, "teams");
    run("layout.select", { stack: "team-stage", child: "panel-stage" });
    return;
  }
  if (cmd === "room") {
    openRoomView(cx, { view });
    return;
  }
  if (cmd === "shells" || cmd === "drawer-shell") {
    openShellsView(cx, { view });
    return;
  }
  if (cmd === "drawer-agent" || cmd === "drawer-bead") {
    setShared(SHARED_KEYS.DRAWER_TAB, cmd === "drawer-agent" ? "agent" : "bead");
    openRoomView(cx, { view });
    run("layout.show", { id: "room-drawer" });
    return;
  }
  if (cmd === "focus") {
    setShared(SHARED_KEYS.VIEW, "inbox");
    setShared(SHARED_KEYS.FOCUS_MODE, true);
    run("layout.select", { stack: "team-stage", child: "panel-stage" });
    return;
  }
  if (VIEW_COMMANDS.has(cmd)) {
    setShared(SHARED_KEYS.VIEW, cmd);
    run("layout.select", { stack: "team-stage", child: "panel-stage" });
    return;
  }
  if (cmd === "spawn" || cmd === "load-team" || cmd === "runbook") {
    const machineFilter = shared(SHARED_KEYS.MACHINE_FILTER) || SENTINELS.FILTER_ALL;
    const projectFilter = shared(SHARED_KEYS.PROJECT) || SENTINELS.FILTER_ALL;
    const machine = machineFilter !== SENTINELS.FILTER_ALL ? machineFilter : undefined;
    const meta = cmd === "spawn"
      ? { width: 580, height: 740, overlayKind: "spawn-agent", extra: {} }
      : (cmd === "load-team"
        ? { width: 660, height: 740, overlayKind: "load-team", extra: {} }
        : { width: 720, height: 760, overlayKind: "runbook-launch", extra: { project: projectFilter !== SENTINELS.FILTER_ALL ? projectFilter : undefined } });
    openOverlay({ mod: "team", kind: "dialog", width: meta.width, height: meta.height, props: { role: "overlay", overlayKind: meta.overlayKind, machine, ...meta.extra } });
    return;
  }
  if (cmd === "upgrade" || cmd === "team.upgrade") {
    openUpgradeOverlay();
    return;
  }
  const normOvCmd = cmd === "save-view" ? "saved-views" : cmd;
  const simpleOv = OVERLAY_COMMAND_SPECS[normOvCmd];
  if (simpleOv) {
    openOverlay({ mod: "team", kind: "dialog", width: simpleOv.width, height: simpleOv.height, props: { role: "overlay", overlayKind: normOvCmd } });
    return;
  }
  if (cmd === "saved-view-1" || cmd === "saved-view-2" || cmd === "saved-view-3") {
    const slotIdx = Number(cmd.slice(-1)) - 1;
    const saved = getSavedViews()[slotIdx] || null;
    if (!saved) {
      notify({ level: "info", title: `Saved View #${slotIdx + 1}`, body: `No saved view in slot #${slotIdx + 1}. Use Team: Saved Views to save one.` });
      return;
    }
    applySavedView(saved, view, cx);
    return;
  }
  if (cmd === "batch-steer") return handleSidebarBatchSteerCommand(view);
  if (cmd === "attention-window") {
    openOverlay({ mod: "team", kind: "window", key: "team-attention-pill", keep: true, width: 260, height: 88, props: { role: "overlay", overlayKind: "attention-counter" } });
    return;
  }
  if (cmd === "shepherd") return summonShepherd(view, cx);
  if (cmd === "focus-lead") return handleSidebarFocusLeadCommand(view, cx);
  if (cmd === "next-attention") return handleSidebarNextAttentionCommand(view, cx);
  if (cmd === "group-by-space" || cmd === "team.group-by-space") {
    setShared(SHARED_KEYS.SIDEBAR_GROUP_BY_SPACE, !Boolean(shared(SHARED_KEYS.SIDEBAR_GROUP_BY_SPACE)));
    cx?.notify?.();
    return;
  }
  if (cmd === "sort-spaces-az" || cmd === "team.sort-spaces-az") {
    sortHerdrSpaces("name", { cx });
    return;
  }
  if (cmd === "sort-spaces-activity" || cmd === "team.sort-spaces-activity") {
    const state = view?.client?.snapshot ? view.client.snapshot() : {};
    const cards = resolveFleetIndexes(view, state, agents() || [], terminals() || [], focused()).cards;
    sortHerdrSpaces("activity", { cx, cards });
    return;
  }
  if (cmd === "toggle-collapse-teams" || cmd === "team.toggle-collapse-teams") {
    const state = view?.client?.snapshot ? view.client.snapshot() : {};
    const cards = resolveFleetIndexes(view, state, agents() || [], terminals() || [], focused()).cards;
    const rows = buildAgentTree(cards, { skipRollup: true });
    const leadAddrs = rows.filter((r) => r.depth === 0 && r.childCount > 0 && r.card?.address).map((r) => r.card.address);
    const collapsed = getCollapsedLeadsSet();
    const allCollapsed = leadAddrs.length > 0 && leadAddrs.every((addr) => collapsed.has(addr));
    setCollapsedLeads(allCollapsed ? [] : leadAddrs);
    cx?.notify?.();
    return;
  }
}

export function ensureEventStream(view, cx, opts = {}) {
  if (checking() || view?.role !== "sidebar") return null;
  return view.client.ensureEventStream(cx, {
    ...opts,
    onChange: (_res, streamCx) => {
      const ver = (Number(shared(SHARED_KEYS.DATA_VERSION)) || 0) + 1;
      setShared(SHARED_KEYS.DATA_VERSION, ver);
      if (typeof streamCx?.notify === "function") streamCx.notify();
    },
  });
}

export function triggerRefresh(view, cx, force = false, opts = {}) {
  if (checking()) return;
  const now = Date.now();
  if (!force && typeof view.client?.isPollDue === "function" && !view.client.isPollDue(now)) {
    return;
  }
  if (view.refreshing) {
    const ageMs = now - (view.refreshingStartedAt || 0);
    if (!force && ageMs < 26000) return;
    if (force && ageMs < 26000 && opts?.fromRender) return;
  }
  const seq = ++view.refreshSeq;
  view.refreshing = true;
  view.refreshingStartedAt = now;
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
          const ver = (Number(shared(SHARED_KEYS.DATA_VERSION)) || 0) + 1;
          setShared(SHARED_KEYS.DATA_VERSION, ver);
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
          if (view.drawerTargetBeadId === beadId) {
            view.drawerBeadId = beadId;
            view.drawerBeadDetail = fresh;
          }
          spliceBeadIntoState(view.client, fresh, { column: "Awaiting merge" });
        } else {
          commitOverlayInState(view.client, spec, token);
        }
        clearPendingOverlay(view.client, spec.entityType, spec.entityId, token);
        if (typeof view.refreshHubAfterMutation === "function") {
          await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
        } else {
          view.bumpRefresh?.();
        }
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
        view.drawerError = res.error || "Failed to update bead";
        return;
      }
      if (outcome === "done" && res.data?.outcome && res.data.outcome !== "done") {
        view.drawerError =
          res.data?.verification_gate?.reason ||
          `Passing verification required for done; ${beadId} landed in ${res.data.outcome}.`;
      }
      const fresh = await view.client
        .getBeadDetail(beadId, sleepOpts)
        .catch(() => view.drawerBeadDetail);
      view.drawerBeadDetail = fresh;
      if (fresh && fresh.id && typeof view.client?.spliceBead === "function") {
        view.client.spliceBead(fresh);
      }
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh?.();
      }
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
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh?.();
      }
    },
  );
}
