// Self-contained overlay registry mapping overlayKind -> { init, onMount?, render }.

import { div } from "gpui-kit";
import { props } from "herdr";
import { overlayShell } from "./shell.js";
import { initSpawnOverlayState, renderSpawnOverlay } from "./spawn.js";
import { initLoadTeamOverlayState, renderLoadTeamOverlay } from "./load_team.js";
import {
  initBeadDetailOverlayState,
  mountBeadDetailOverlay,
  renderBeadDetailOverlay,
} from "./bead_detail.js";
import { initCreateTempOverlayState, renderCreateTempOverlay } from "./create_temp.js";
import { initAddTeamAgentOverlayState, renderAddTeamAgentOverlay } from "./add_team_agent.js";
import { initTeamMemberOverlayState, renderTeamMemberOverlay } from "./team_member.js";
import {
  initMenuOverlayState,
  renderAgentMenuOverlay,
  renderBulkAgentMenuOverlay,
  renderBeadMenuOverlay,
} from "./menus.js";
import {
  initNewTaskOverlayState,
  initAskHumanOverlayState,
  initAddMemoryOverlayState,
  initConfirmDeleteBeadOverlayState,
  renderNewTaskOverlay,
  renderAskHumanOverlay,
  renderAddMemoryOverlay,
  renderConfirmDeleteBeadOverlay,
} from "./dialogs.js";
import {
  initRenameTerminalOverlayState,
  initSendCommandOverlayState,
  initConfirmAgentExitOverlayState,
  initConfirmTeamExitOverlayState,
  renderRenameTerminalOverlay,
  renderSendCommandOverlay,
  renderConfirmAgentExitOverlay,
  renderConfirmTeamExitOverlay,
} from "./terminal_dialogs.js";
import {
  initConfirmBulkExitOverlayState,
  renderConfirmBulkExitOverlay,
} from "./bulk_exit.js";
import {
  initReviewCockpitOverlayState,
  mountReviewCockpitOverlay,
  renderReviewCockpitOverlay,
} from "./review_cockpit.js";
import {
  initOmnibarOverlayState,
  renderOmnibarOverlay,
} from "./omnibar.js";
import {
  initBatchSteerOverlayState,
  renderBatchSteerOverlay,
} from "./batch_steer.js";
import {
  initSavedViewsOverlayState,
  renderSavedViewsOverlay,
} from "./saved_views.js";
import {
  initEscalationRulesOverlayState,
  renderEscalationRulesOverlay,
} from "./escalation_rules.js";
import {
  initAttentionCounterOverlayState,
  renderAttentionCounterOverlay,
} from "./attention_counter.js";
import {
  initRunbookLaunchOverlayState,
  mountRunbookLaunchOverlay,
  renderRunbookLaunchOverlay,
} from "./runbook_launch.js";
import {
  initSaveRunbookOverlayState,
  renderSaveRunbookOverlay,
} from "./save_runbook.js";
import {
  initImportJiraOverlayState,
  renderImportJiraOverlay,
} from "./import_jira.js";
import {
  initRestartLeadOverlayState,
  renderRestartLeadOverlay,
} from "./restart_lead.js";
import {
  initMoveAgentOverlayState,
  renderMoveAgentOverlay,
} from "./move_agent.js";
import {
  initUpgradeOverlayState,
  mountUpgradeOverlay,
  renderUpgradeOverlay,
} from "./upgrade.js";
import {
  initSpaceMenuOverlayState,
  mountSpaceMenuOverlay,
  renderSpaceMenuOverlay,
} from "./space_menu.js";

const OVERLAY_REGISTRY = {
  "create-temp": {
    init: initCreateTempOverlayState,
    render: renderCreateTempOverlay,
  },
  "spawn-agent": {
    init: initSpawnOverlayState,
    render: renderSpawnOverlay,
  },
  "load-team": {
    init: initLoadTeamOverlayState,
    render: renderLoadTeamOverlay,
  },
  "add-team-agent": {
    init: initAddTeamAgentOverlayState,
    render: renderAddTeamAgentOverlay,
  },
  "team-member-override": {
    init: initTeamMemberOverlayState,
    render: renderTeamMemberOverlay,
  },
  "bead-detail": {
    init: initBeadDetailOverlayState,
    onMount: mountBeadDetailOverlay,
    render: renderBeadDetailOverlay,
  },
  "new-task": {
    init: initNewTaskOverlayState,
    render: renderNewTaskOverlay,
  },
  "ask-human": {
    init: initAskHumanOverlayState,
    render: renderAskHumanOverlay,
  },
  "add-memory": {
    init: initAddMemoryOverlayState,
    render: renderAddMemoryOverlay,
  },
  "agent-menu": {
    init: (p, cx, view) => initMenuOverlayState("agent-menu", p, cx, view),
    render: renderAgentMenuOverlay,
  },
  "agent-bulk-menu": {
    init: (p, cx, view) => initMenuOverlayState("agent-bulk-menu", p, cx, view),
    render: renderBulkAgentMenuOverlay,
  },
  "bead-menu": {
    init: (p, cx, view) => initMenuOverlayState("bead-menu", p, cx, view),
    render: renderBeadMenuOverlay,
  },
  "rename-terminal": {
    init: initRenameTerminalOverlayState,
    render: renderRenameTerminalOverlay,
  },
  "send-command": {
    init: initSendCommandOverlayState,
    render: renderSendCommandOverlay,
  },
  "confirm-agent-exit": {
    init: initConfirmAgentExitOverlayState,
    render: renderConfirmAgentExitOverlay,
  },
  "confirm-team-exit": {
    init: initConfirmTeamExitOverlayState,
    render: renderConfirmTeamExitOverlay,
  },
  "confirm-bulk-exit": {
    init: initConfirmBulkExitOverlayState,
    render: renderConfirmBulkExitOverlay,
  },
  "confirm-delete-bead": {
    init: initConfirmDeleteBeadOverlayState,
    render: renderConfirmDeleteBeadOverlay,
  },
  "review-cockpit": {
    init: initReviewCockpitOverlayState,
    onMount: mountReviewCockpitOverlay,
    render: renderReviewCockpitOverlay,
  },
  omnibar: {
    init: initOmnibarOverlayState,
    render: renderOmnibarOverlay,
  },
  "batch-steer": {
    init: initBatchSteerOverlayState,
    render: renderBatchSteerOverlay,
  },
  "saved-views": {
    init: initSavedViewsOverlayState,
    render: renderSavedViewsOverlay,
  },
  "escalation-rules": {
    init: initEscalationRulesOverlayState,
    render: renderEscalationRulesOverlay,
  },
  "attention-counter": {
    init: initAttentionCounterOverlayState,
    render: renderAttentionCounterOverlay,
  },
  "runbook-launch": {
    init: initRunbookLaunchOverlayState,
    onMount: mountRunbookLaunchOverlay,
    render: renderRunbookLaunchOverlay,
  },
  "save-runbook": {
    init: initSaveRunbookOverlayState,
    render: renderSaveRunbookOverlay,
  },
  "import-jira": {
    init: initImportJiraOverlayState,
    render: renderImportJiraOverlay,
  },
  "restart-lead": {
    init: initRestartLeadOverlayState,
    render: renderRestartLeadOverlay,
  },
  "move-agent": {
    init: initMoveAgentOverlayState,
    render: renderMoveAgentOverlay,
  },
  upgrade: {
    init: initUpgradeOverlayState,
    onMount: mountUpgradeOverlay,
    render: renderUpgradeOverlay,
  },
  "space-menu": {
    init: initSpaceMenuOverlayState,
    onMount: mountSpaceMenuOverlay,
    render: renderSpaceMenuOverlay,
  },
};

export function initOverlayState(kind, p, cx, view) {
  const entry = OVERLAY_REGISTRY[kind];
  if (entry && typeof entry.init === "function") {
    return entry.init(p || {}, cx, view);
  }
  return { kind: kind || "", busy: false, error: "", status: "" };
}

export function mountOverlay(view, p, cx, makeSleepFn) {
  const kind = p?.overlayKind || p?.modal || "";
  const entry = OVERLAY_REGISTRY[kind];
  if (entry && typeof entry.onMount === "function") {
    return entry.onMount(view, p, cx, makeSleepFn) || null;
  }
  return null;
}

export function renderOverlay(view, cx, t, state) {
  const p = props() || {};
  const kind = p.overlayKind || p.modal || "";
  const entry = OVERLAY_REGISTRY[kind];
  if (entry && typeof entry.render === "function") {
    if (!view.overlayState || view.overlayState.kind !== kind) {
      return overlayShell(
        view,
        t,
        "Team Overlay",
        div().text_size(12.5).text_color(t.muted).child("Overlay not initialized."),
      );
    }
    return entry.render(view, cx, t, state, view.overlayState);
  }
  return overlayShell(
    view,
    t,
    "Team Overlay",
    div().text_size(12.5).text_color(t.muted).child(`Unknown overlay: ${kind || "none"}`),
  );
}
