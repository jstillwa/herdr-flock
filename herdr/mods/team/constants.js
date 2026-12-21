// Canonical shared() keys, sentinels, and bounded enum registries for Herdr Team mod.

export const SHARED_KEYS = Object.freeze({
  VIEW: "team.view",
  PROJECT: "team.project",
  SELECTED_TERMINAL: "team.selectedTerminal",
  ROOM_ACTIVE_TERMINAL: "team.roomActiveTerminal",
  COMPOSER_FOCUSED: "team.composer_focused",
  SELECTED_SHELL: "team.selectedShell",
  SHELL_LINKS_OPEN: "team.shellLinksOpen",
  SHELL_CONFIRM_KILL: "team.shellConfirmKill",
  SHELL_TAIL_VERSION: "team.shellTailVersion",
  SELECTED_AGENTS: "team.selectedAgents",
  MACHINE_FILTER: "team.machineFilter",
  COLLAPSED_LEADS: "team.collapsedLeads",
  DRAWER_TAB: "team.drawerTab",
  STUDIO_TAB: "team.studioTab",
  AGENT_EDITOR_MODE: "team.agentEditorMode",
  STUDIO_SELECT_AGENT: "team.studioSelectAgent",
  STUDIO_SELECT_NONCE: "team.studioSelectNonce",
  STUDIO_SELECT_TEAM: "team.studioSelectTeam",
  STUDIO_SELECT_TEAM_NONCE: "team.studioSelectTeamNonce",
  REFRESH_NONCE: "team.refreshNonce",
  DATA_VERSION: "team.dataVersion",
  TEAM_LAUNCH_OVERRIDES: "team.launchOverrides",
  ATTENTION_FIRST: "team.attentionFirst",
  SHEPHERD_BUSY: "team.shepherdBusy",
  FOCUS_MODE: "team.focusMode",
  SNOOZED_ATTENTION: "team.snoozedAttention",
  SAVED_VIEWS: "team.savedViews",
  ACTIVE_SAVED_VIEW_ID: "team.activeSavedViewId",
  PENDING_VIEW_FILTERS: "team.pendingViewFilters",
  SIDEBAR_STATUS_FILTER: "team.sidebarStatusFilter",
  SIDEBAR_SCOPE_FILTER: "team.sidebarScopeFilter",
  SIDEBAR_SEARCH: "team.sidebarSearch",
  SIDEBAR_GROUP_BY_SPACE: "team.sidebarGroupBySpace",
  COLLAPSED_SPACES: "team.collapsedSpaces",
  LAST_HARNESS_BY_MACHINE: "team.lastHarnessByMachine",
  OTHER_SPACES_EXPANDED: "team.otherSpacesExpanded",
  NAV_SEQ: "team.navSeq",
  ESCALATION_CONFIG: "team.escalationConfig",
  ESCALATION_SNOOZE_UNTIL: "team.escalationSnoozeUntil",
  TIMELINE_BEAD: "team.timelineBead",
  DISMISSED_STALL_RUNS: "team.dismissedStallRuns",
  SKIPPED_UPDATE_ID: "team.skippedUpdateId",
  UPGRADE_CHANNEL: "team.upgradeChannel",
});

export const SENTINELS = Object.freeze({
  ALL: "__all__",
  UNGROUPED: "__ungrouped__",
  FILTER_ALL: "all",
});

export const HARNESSES = Object.freeze(["claude", "codex", "pi", "agy"]);

export const LAUNCH_MODES = Object.freeze([
  Object.freeze({ id: "team", label: "Team", tip: "All persistent agents" }),
  Object.freeze({ id: "lead", label: "Lead", tip: "Lead only" }),
  Object.freeze({ id: "fanout", label: "Fanout", tip: "Bead fanout" }),
]);

export const SCHEDULE_KINDS = Object.freeze([
  Object.freeze({ id: "interval", label: "Interval" }),
  Object.freeze({ id: "daily", label: "Daily" }),
  Object.freeze({ id: "weekdays", label: "Weekdays" }),
  Object.freeze({ id: "weekly", label: "Weekly" }),
  Object.freeze({ id: "cron", label: "Cron" }),
]);

export const TARGET_MODES = Object.freeze([
  Object.freeze({ id: "persistent", label: "Persistent" }),
  Object.freeze({ id: "temp", label: "Temp" }),
  Object.freeze({ id: "team", label: "Team" }),
  Object.freeze({ id: "shepherd_digest", label: "Digest" }),
  Object.freeze({ id: "shepherd_memory_upkeep", label: "Memory Upkeep" }),
]);

export const AGENT_SLUG_RE = /^[a-z0-9-]{1,32}$/;
export const PROJECT_SLUG_RE = /^[a-z0-9-]{1,64}$/;

export const STAGE_REVIEW = "stage:review";
export const STAGE_FAILED = "stage:failed";
export const STAGE_NEEDS_HUMAN = "stage:needs-human";
export const STAGE_LABELS = Object.freeze([STAGE_REVIEW, STAGE_FAILED, STAGE_NEEDS_HUMAN]);
export const LEGACY_STAGE_LABELS = Object.freeze(["review", "failed", "needs-human"]);
export const ALL_STAGE_LABELS = Object.freeze([...STAGE_LABELS, ...LEGACY_STAGE_LABELS]);
export const ALL_STAGE_LABELS_SET = new Set(ALL_STAGE_LABELS);
export const NEEDS_HUMAN_LABELS = new Set([STAGE_NEEDS_HUMAN, "needs-human"]);
export const FAILED_LABELS = new Set([STAGE_FAILED, "failed"]);
export const REVIEW_LABELS = new Set([STAGE_REVIEW, "review"]);
const LEGACY_STAGE_LABELS_SET = new Set(LEGACY_STAGE_LABELS);

export function isStageLabel(label) {
  const clean = String(label || "").trim();
  return clean.startsWith("stage:") || LEGACY_STAGE_LABELS_SET.has(clean);
}
