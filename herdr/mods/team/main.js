// Unified Herdr Team mod router and reactive coordinator.

import { View } from "gpui-kit";
import { v_flex } from "gpui-base";
import { checking, props, theme, shared, setShared, nextCommand } from "herdr";
import { SHARED_KEYS } from "./constants.js";
import { consumePendingViewFilters } from "./views/helpers/saved_views.js";
import { TeamClient } from "./client.js";
import { _resetDiagLogForTests, flushDiagLog, maybeFlushDiagLog, recordDiagEvent } from "./diag_log.js";
import {
  LOCAL_MAINTENANCE_INTERVAL_MS,
} from "./client_refresh.js";
import {
  makeSleepFn,
  initSidebarState,
  initComposerState,
  initDrawerState,
  initPanelState,
  handleSidebarCommand,
  triggerRefresh,
  ensureEventStream,
  maybeAutoReconcileLocal,
  maybeDrainLocalQueue,
  maybeProbeRecentLaunches,
  maybeRecoverExitedRoomShell,
  maybeSyncWindowLabels,
  maybeBackgroundSummaryTick,
  scheduleInspectPrompt,
  refreshDrawerData,
  completeActiveBead,
  cleanRunWorktree,
} from "./lifecycle.js";
import { renderSidebar } from "./views/sidebar/index.js";
import {
  renderPanelWindowHeader,
  renderSidebarTopHeader,
} from "./views/window_controls.js";
import {
  renderRoomHeader,
  renderRoomComposer,
  renderRoomDrawer,
  submitRoomComposer,
} from "./views/room/index.js";
import {
  initShellsListState,
  initShellsHeaderState,
  initShellsLinksState,
  initShellsStatusState,
  renderShellsList,
  renderShellsHeader,
  renderShellsLinks,
  renderShellsStatus,
} from "./views/shells/index.js";
import { renderBoard } from "./views/board/index.js";
import { renderOverview, maybeAutoRefreshOverview } from "./views/overview/index.js";
import { renderInbox } from "./views/inbox/index.js";
import { renderMemory } from "./views/memory.js";
import { renderTemps } from "./views/temps.js";
import { renderAutomations } from "./views/automations/index.js";
import { renderAgentsStudio } from "./views/agents_studio/index.js";
import { renderConfig } from "./views/config/index.js";
import { renderTimeline } from "./views/timeline/index.js";
import {
  initOverlayState,
  mountOverlay,
  renderOverlay,
} from "./views/overlays/registry.js";

let sharedClient = null;

function getClient() {
  if (!sharedClient) sharedClient = new TeamClient();
  return sharedClient;
}

export function _resetClientForTests() {
  _resetDiagLogForTests();
  if (sharedClient) {
    sharedClient.stopEventStream?.();
    sharedClient.stopBgLoop?.();
    sharedClient._optimistic = { seq: 0, version: 0, buckets: new Map() };
    sharedClient.clearTransientCaches?.();
    sharedClient._notesLoadedFull = false;
    sharedClient._notesStale = false;
    sharedClient._notesLoadedRevision = null;
    sharedClient._notesFetchInFlight = null;
    sharedClient._notesRetryAfterMs = 0;
    sharedClient._pendingMessageAcks = new Map();
    sharedClient._pendingRefreshScope = null;
    sharedClient._activeSidebar = null;
    sharedClient._sseReconnectDueAt = 0;
  }
}

const PANEL_VIEWS = {
  overview: renderOverview,
  inbox: renderInbox,
  automations: renderAutomations,
  memory: renderMemory,
  agents: renderAgentsStudio,
  temps: renderTemps,
  timeline: renderTimeline,
  config: renderConfig,
  board: renderBoard,
};

const ROLES = {
  "sidebar-top": {
    render: (view, cx, t, state) => renderSidebarTopHeader(view, cx, t, state),
  },
  sidebar: {
    init: (view, p) => {
      initSidebarState(view);
      view.noHeader = Boolean(p?.noHeader);
    },
    onCommand: (cmd, view, cx) => handleSidebarCommand(cmd, view, cx),
    onMount: (view, cx) => {
      return cx.timer.every(LOCAL_MAINTENANCE_INTERVAL_MS, (timerCx) => {
        if (checking()) return;
        view.triggerRefresh(timerCx, false);
        view.ensureEventStream(timerCx);
        maybeFlushDiagLog(timerCx);
        view.maybeAutoReconcileLocal(timerCx);
        view.maybeDrainLocalQueue(timerCx);
        view.maybeProbeRecentLaunches(timerCx);
        view.maybeRecoverExitedRoomShell(timerCx);
        view.maybeSyncWindowLabels(timerCx);
        view.maybeBackgroundSummaryTick(timerCx);
      });
    },
    render: (view, cx, t, state) => renderSidebar(view, cx, t, state),
  },
  "room-header": {
    render: (view, cx, t, state) => renderRoomHeader(view, cx, t, state),
  },
  "room-composer": {
    init: (view) => initComposerState(view),
    focus: (view) => {
      if (view.composerInput) view.composerInput.focus();
      else view.handle.focus();
    },
    render: (view, cx, t, state) => renderRoomComposer(view, cx, t, state),
  },
  "room-drawer": {
    init: (view) => initDrawerState(view),
    render: (view, cx, t, state) => renderRoomDrawer(view, cx, t, state),
  },
  "shells-list": {
    init: (view) => initShellsListState(view),
    focus: (view) => {
      if (view.shellsList?.searchInput) view.shellsList.searchInput.focus();
      else view.handle.focus();
    },
    render: (view, cx, t, state) => renderShellsList(view, cx, t, state),
  },
  "shells-header": {
    init: (view) => initShellsHeaderState(view),
    render: (view, cx, t, state) => renderShellsHeader(view, cx, t, state),
  },
  "shells-status": {
    init: (view) => initShellsStatusState(view),
    render: (view, cx, t, state) => renderShellsStatus(view, cx, t, state),
  },
  "shells-links": {
    init: (view) => initShellsLinksState(view),
    render: (view, cx, t, state) => renderShellsLinks(view, cx, t, state),
  },
  "panel-header": {
    render: (view, cx, t, state) => renderPanelWindowHeader(view, cx, t, state),
  },
  panel: {
    init: (view, _p, cx) => initPanelState(view, cx),
    focus: (view) => {
      if (shared(SHARED_KEYS.VIEW) === "inbox" && view.inbox?.queueHandle) {
        view.inbox.queueHandle.focus();
      } else {
        view.handle.focus();
      }
    },
    onMount: (view, cx) => {
      return cx.timer.every(10000, (timerCx) => {
        if (checking()) return;
        if (shared(SHARED_KEYS.VIEW) === "overview") {
          maybeAutoRefreshOverview(view, timerCx, { cooldownMs: 20000 });
        }
      });
    },
    render: (view, cx, t, state) => {
      consumePendingViewFilters(view, cx);
      const viewId = shared(SHARED_KEYS.VIEW) || "board";
      const renderFn = PANEL_VIEWS[viewId] || renderBoard;
      return renderFn(view, cx, t, state);
    },
  },
  overlay: {
    init: (view, p, cx) => {
      const ovKind = p.overlayKind || p.modal || "";
      view.overlayState = initOverlayState(ovKind, p, cx, view);
    },
    onMount: (view, cx, p) => mountOverlay(view, p, cx, makeSleepFn),
    render: (view, cx, t, state) => renderOverlay(view, cx, t, state),
    rawRender: true,
  },
};

export default class TeamMod extends View {
  init(_props, cx) {
    const p = props() || {};
    this.role = p.role || "sidebar";
    this.handle = cx.focus_handle();
    this.client = getClient();

    this.refreshing = false;
    this.refreshingStartedAt = 0;
    this.refreshSeq = 0;
    this.lastRefreshNonce = Number(shared(SHARED_KEYS.REFRESH_NONCE)) || 0;
    this._mountTask = null;
    this._cmdTask = null;
    this._closed = false;

    const roleCtrl = ROLES[this.role] || ROLES.sidebar;
    if (typeof roleCtrl.init === "function") {
      roleCtrl.init(this, p, cx);
    }

    // Guard all exec, hc, fetch, readTextFile, and timers during `herdr-app check`.
    if (checking()) return;

    if (this.role === "sidebar") {
      this.client._activeSidebar = this;
      this.client._sseStopped = false;
    }

    this._cmdTask = cx.spawn(async (asyncCx) => {
      if (this._closed) return;
      if (this.role === "sidebar" && typeof this.client?._runBgLoop === "function") {
        void this.client._runBgLoop(asyncCx);
      }
      for (;;) {
        if (this._closed) break;
        const cmd = await nextCommand();
        if (this._closed) break;
        if (cmd === "focus") {
          if (typeof roleCtrl.focus === "function") roleCtrl.focus(this);
          else this.handle.focus();
        } else if (cmd === "refresh") {
          this.forceRefresh(asyncCx);
        } else if (typeof roleCtrl.onCommand === "function") {
          roleCtrl.onCommand(cmd, this, asyncCx);
        }
        asyncCx.notify();
      }
    });

    if (this.role === "sidebar") {
      this.client._hasSidebar = true;
      this.triggerRefresh(cx, true);
    } else if (!this.client.state.hasSynced && !this.client.inFlight && !this.client._hasSidebar) {
      this.triggerRefresh(cx, true);
    }
    if (typeof roleCtrl.onMount === "function") {
      this._mountTask = roleCtrl.onMount(this, cx, p) || null;
    }
  }

  submitComposer(cx) {
    submitRoomComposer(this, cx, this.client.snapshot());
  }

  bumpRefresh(opts = null) {
    if (checking()) return;
    if (this.client) {
      if (opts && typeof opts === "object" && opts.hubOnly) {
        if (!this.client._pendingRefreshScope) {
          this.client._pendingRefreshScope = { hubOnly: true };
        }
      } else if (opts && typeof opts === "object" && opts.memoriesOnly) {
        if (!this.client._pendingRefreshScope) {
          this.client._pendingRefreshScope = { memoriesOnly: true };
        }
      } else if (opts && typeof opts === "object" && opts.beadId) {
        const prev = this.client._pendingRefreshScope;
        if (!prev) {
          this.client._pendingRefreshScope = {
            beadIds: [opts.beadId],
            hubAlso: Boolean(opts.hubAlso),
          };
        } else if (Array.isArray(prev.beadIds)) {
          if (!prev.beadIds.includes(opts.beadId)) prev.beadIds.push(opts.beadId);
          if (opts.hubAlso) prev.hubAlso = true;
        } else if (prev.hubOnly) {
          this.client._pendingRefreshScope = {
            beadIds: [opts.beadId],
            hubAlso: true,
          };
        }
      } else {
        this.client._pendingRefreshScope = { full: true };
      }
    }
    const next = (Number(shared(SHARED_KEYS.REFRESH_NONCE)) || 0) + 1;
    setShared(SHARED_KEYS.REFRESH_NONCE, next);
  }

  forceRefresh(cx, opts = {}) {
    if (checking()) return;
    this.triggerRefresh(cx, true, { refreshIdentity: true, ...opts });
  }

  triggerHubRefresh(cx) {
    if (checking() || !cx || typeof cx.spawn !== "function") return;
    cx.spawn(async (asyncCx) => {
      const sleepFn = makeSleepFn(asyncCx);
      try {
        await this.client.refreshHubResource(sleepFn ? { sleep: sleepFn } : {});
      } catch {
        // Connectivity recorded on client.state.
      } finally {
        asyncCx.notify();
      }
    });
  }

  triggerBeadsRefresh(cx, beadIds, hubAlso = false) {
    if (checking() || !cx || typeof cx.spawn !== "function") return;
    cx.spawn(async (asyncCx) => {
      const sleepFn = makeSleepFn(asyncCx);
      const reqOpts = sleepFn ? { sleep: sleepFn } : {};
      try {
        const tasks = beadIds.map((id) => this.client.refreshBead(id, reqOpts).catch(() => null));
        if (hubAlso) {
          tasks.push(this.client.refreshHubResource(reqOpts).catch(() => null));
        }
        await Promise.allSettled(tasks);
      } finally {
        asyncCx.notify();
      }
    });
  }

  triggerMemoriesRefresh(cx) {
    if (checking() || !cx || typeof cx.spawn !== "function") return;
    cx.spawn(async (asyncCx) => {
      const sleepFn = makeSleepFn(asyncCx);
      try {
        await this.client.refreshMemories(sleepFn ? { sleep: sleepFn } : {});
      } catch {
        // Connectivity recorded on client.state.
      } finally {
        asyncCx.notify();
      }
    });
  }

  refreshBeadAfterMutation(beadId, opts = {}) {
    if (checking()) return Promise.resolve(null);
    this.bumpRefresh({ beadId, hubAlso: Boolean(opts?.hubAlso) });
    return Promise.resolve(null);
  }

  requestHubRefresh() {
    if (checking()) return;
    this.bumpRefresh({ hubOnly: true });
  }

  triggerRefresh(cx, force = false, opts = {}) {
    triggerRefresh(this, cx, force, opts);
  }

  ensureEventStream(cx, opts = {}) {
    return ensureEventStream(this, cx, opts);
  }

  async close() {
    this._closed = true;
    if (this._cmdTask && typeof this._cmdTask.cancel === "function") {
      this._cmdTask.cancel();
      this._cmdTask = null;
    }
    if (this._mountTask && typeof this._mountTask.cancel === "function") {
      this._mountTask.cancel();
      this._mountTask = null;
    }
    if (this.timeline) {
      this.timeline.loadSeq = (this.timeline.loadSeq || 0) + 1;
      this.timeline.eventsByBead = {};
      this.timeline.expandedIds?.clear?.();
    }
    this.composerDraftsByAddr = {};
    if (this.role === "sidebar") {
      const ownsClientLifecycle =
        !this.client._activeSidebar || this.client._activeSidebar === this;
      if (ownsClientLifecycle) {
        this.client._activeSidebar = null;
        this.client._hasSidebar = false;
        this.client.stopEventStream();
        if (typeof this.client.stopBgLoop === "function") {
          this.client.stopBgLoop();
        }
        if (typeof this.client.clearTransientCaches === "function") {
          this.client.clearTransientCaches();
        }
      }
      await flushDiagLog().catch(() => null);
    }
  }

  maybeAutoReconcileLocal(cx) {
    maybeAutoReconcileLocal(this, cx);
  }

  maybeDrainLocalQueue(cx) {
    maybeDrainLocalQueue(this, cx);
  }

  maybeProbeRecentLaunches(cx) {
    maybeProbeRecentLaunches(this, cx);
  }

  maybeRecoverExitedRoomShell(cx) {
    return maybeRecoverExitedRoomShell(this, cx);
  }

  maybeSyncWindowLabels(cx) {
    return maybeSyncWindowLabels(this, cx);
  }

  maybeBackgroundSummaryTick(cx) {
    return maybeBackgroundSummaryTick(this, cx);
  }

  scheduleInspectPrompt(cx, item, force = false) {
    scheduleInspectPrompt(this, cx, item, force);
  }

  syncRoomDrawerTarget(cx, beadId, runRec, terminalAddr = "") {
    if (checking()) return;
    const runId = runRec?.id || "";
    const cleanAddr = String(terminalAddr || "");
    const beadOrRunChanged = beadId !== this.drawerTargetBeadId || runId !== this.drawerTargetRunId;
    const termChanged = cleanAddr !== (this.drawerTargetTerminalAddr || "");
    if (!beadOrRunChanged && !termChanged) return;
    this.drawerTargetBeadId = beadId;
    this.drawerTargetRunId = runId;
    this.drawerTargetTerminalAddr = cleanAddr;
    this.drawerError = "";
    this.confirmForceClean = false;
    this.shellConfirmKillAddr = "";
    if (termChanged) {
      this.journalShowOlder = false;
      this.journalConfirmClearAddr = "";
    }
    if (beadOrRunChanged) {
      this.refreshDrawerData(cx, beadId, runRec, false, { restart: true });
    } else if (!beadId && !runId) {
      this.drawerSeq = (this.drawerSeq || 0) + 1;
      this.drawerLoading = false;
    }
  }

  refreshDrawerData(cx, beadId, runRec, force, opts = {}) {
    refreshDrawerData(this, cx, beadId, runRec, force, opts);
  }

  completeActiveBead(cx, beadId, outcome) {
    completeActiveBead(this, cx, beadId, outcome);
  }

  cleanRunWorktree(cx, runId, forceYes) {
    cleanRunWorktree(this, cx, runId, forceYes);
  }

  render(cx) {
    void shared(SHARED_KEYS.DATA_VERSION);
    const nonce = Number(shared(SHARED_KEYS.REFRESH_NONCE)) || 0;
    if (!checking()) {
      if (this.role === "sidebar") this.client._hasSidebar = true;
      if (nonce !== this.lastRefreshNonce) {
        this.lastRefreshNonce = nonce;
        const handled = Number(this.client._handledRefreshNonce) || 0;
        const isPollOwner = this.role === "sidebar" || !this.client._hasSidebar;
        if (isPollOwner && handled < nonce) {
          this.client._handledRefreshNonce = nonce;
          const scope = this.client._pendingRefreshScope || null;
          this.client._pendingRefreshScope = null;
          if (scope?.hubOnly && typeof this.client?.refreshHubResource === "function") {
            this.triggerHubRefresh(cx);
          } else if (scope?.memoriesOnly && typeof this.client?.refreshMemories === "function") {
            this.triggerMemoriesRefresh(cx);
          } else if (
            Array.isArray(scope?.beadIds) &&
            scope.beadIds.length > 0 &&
            typeof this.client?.refreshBead === "function"
          ) {
            this.triggerBeadsRefresh(cx, scope.beadIds, Boolean(scope.hubAlso));
          } else {
            this.triggerRefresh(cx, true, { fromRender: true });
          }
        }
      }
    }

    const t = theme();
    const state = this.client.snapshot();
    const roleCtrl = ROLES[this.role] || ROLES.sidebar;
    const renderStart = checking() ? 0 : Date.now();
    const content = roleCtrl.render(this, cx, t, state);
    if (renderStart > 0) {
      const elapsed = Date.now() - renderStart;
      if (elapsed >= 35) {
        const target = this.role === "panel" ? `panel:${shared(SHARED_KEYS.VIEW) || "board"}` : this.role;
        const lastMap = this.client._lastSlowRenderAt || (this.client._lastSlowRenderAt = Object.create(null));
        const now = renderStart + elapsed;
        if (now - (lastMap[target] || 0) >= 2000) {
          lastMap[target] = now;
          recordDiagEvent({
            level: "warn",
            event: "render_slow",
            target,
            duration_ms: elapsed,
          });
        }
      }
    }

    if (roleCtrl.rawRender) return content;

    return v_flex()
      .id(`team-role-${this.role}`)
      .size_full()
      .min_h(0)
      .track_focus(this.handle)
      .child(content);
  }
}
