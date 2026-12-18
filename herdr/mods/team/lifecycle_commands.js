// Sidebar palette/command routing (team.* commands) for the Team mod sidebar role.

import { checking, shared, setShared, run, openOverlay, terminals, agents, focused, notify } from "herdr";
import { SHARED_KEYS, SENTINELS } from "./constants.js";
import {
  focusAgentInRoom,
  openRoomView,
  openShellsView,
  summonShepherd,
  collectAgentCards,
  sortAgentCards,
  buildAgentTree,
  buildLeadLookup,
  findParentLeadCard,
  collectProjects,
  cardMatchesProject,
  resolveFocusedContext,
  collectBlockedPrompts,
  computeCounts,
  getSavedViews,
  applySavedView,
  getSelectedAgentsSet,
  getCollapsedLeadsSet,
  setCollapsedLeads,
  isCardSelected,
  buildTargetFromCard,
  bumpNavSeq,
} from "./views/helpers.js";
import { getIdentityContext } from "./views/helpers/queue.js";
import { resolveFleetIndexes } from "./views/helpers/fleet_indexes.js";
import { UPGRADE_OVERLAY_SPEC, openUpgradeOverlay } from "./views/helpers/updates.js";
import { sortHerdrSpaces } from "./views/sidebar/space_groups.js";
import { openSpacesLauncher } from "./views/sidebar/spaces_launcher.js";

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

// Opens the Spaces popup on the sidebar view; without a sidebar, falls back to Omnibar `tab ` mode.
function handleSpacesLauncherCommand(view, cx) {
  // Herdr exposes no sidebar-collapsed visibility getter, so only a mounted sidebar view opens the popup.
  if (view?.role === "sidebar" && view.spacesLauncherSearch) {
    const machineFilter = shared(SHARED_KEYS.MACHINE_FILTER) || SENTINELS.FILTER_ALL;
    openSpacesLauncher(view, cx, { machineFilter });
    return;
  }
  openOverlay({
    mod: "team",
    kind: "dialog",
    width: OVERLAY_COMMAND_SPECS.omnibar.width,
    height: OVERLAY_COMMAND_SPECS.omnibar.height,
    props: { role: "overlay", overlayKind: "omnibar", initialQuery: "tab " },
  });
}

export function handleSidebarCommand(cmd, view = null, cx = null) {
  if (checking()) return;
  if (cmd in SIDEBAR_AGENT_COMMANDS) {
    bumpNavSeq();
    setShared(SHARED_KEYS.VIEW, "agents");
    setShared(SHARED_KEYS.STUDIO_TAB, "agents");
    setShared(SHARED_KEYS.AGENT_EDITOR_MODE, SIDEBAR_AGENT_COMMANDS[cmd]);
    run("layout.select", { stack: "team-stage", child: "panel-stage" });
    return;
  }
  if (cmd === "agents-teams") {
    bumpNavSeq();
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
    bumpNavSeq();
    setShared(SHARED_KEYS.VIEW, "inbox");
    setShared(SHARED_KEYS.FOCUS_MODE, true);
    run("layout.select", { stack: "team-stage", child: "panel-stage" });
    return;
  }
  if (VIEW_COMMANDS.has(cmd)) {
    bumpNavSeq();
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
  if (cmd === "spaces-launcher" || cmd === "team.spaces-launcher") return handleSpacesLauncherCommand(view, cx);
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
