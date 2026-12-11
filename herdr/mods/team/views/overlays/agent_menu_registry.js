// Declarative registry and actions for agent and bulk agent context menus.

import { checking, closeOverlay, openOverlay, run } from "herdr";
import {
  buildTargetFromCard,
  getCollapsedLeadsSet,
  toggleLeadCollapsed,
  summonShepherd,
} from "../helpers.js";
import { openRestartLeadOverlay } from "./restart_lead.js";
import { openMoveAgentOverlay } from "./move_agent.js";
import { sendRawToTargets } from "./terminal_dialogs.js";
import {
  buildCloneTeamPayload,
  canCloneAgent,
  canCloneTeam,
  resolveUniqueTeamCloneSlug,
  runCloneAgent,
  runCloneTeam,
} from "./agent_menu_actions.js";

export {
  buildCloneTeamPayload,
  canCloneAgent,
  canCloneTeam,
  resolveUniqueTeamCloneSlug,
  runCloneAgent,
  runCloneTeam,
};

const DEFAULT_MENU_ITEMS = [
  {
    id: "ov-agent-menu-peek",
    section: "agent",
    group: "inspect",
    icon: "room",
    label: "Peek",
    tooltip: "Open live terminal peek window for this agent",
    when: (target) => !target?.isOrphanedLead,
    run: (_view, _cx, target, ctx) => {
      if (ctx?.ovId) closeOverlay(ctx.ovId);
      if (target?.address) run("terminal.peek", { terminal: target.address });
    },
  },
  {
    id: "ov-agent-menu-rename",
    section: "agent",
    group: "inspect",
    icon: "agents",
    label: "Rename...",
    tooltip: "Set or clear custom display label for this terminal",
    when: (target) => !target?.isOrphanedLead,
    run: (_view, _cx, target, ctx) => {
      if (ctx?.ovId) closeOverlay(ctx.ovId);
      openOverlay({
        mod: "team",
        kind: "dialog",
        width: 440,
        height: 210,
        props: {
          role: "overlay",
          overlayKind: "rename-terminal",
          target,
          initialName: target?.displayName || "",
        },
      });
    },
  },
  {
    id: "ov-agent-menu-clone",
    section: "agent",
    group: "inspect",
    icon: "plus",
    label: "Clone agent",
    tooltip: "Spawn a second persistent agent from this profile on the same machine and repo",
    when: (target, ctx) => !target?.isOrphanedLead && canCloneAgent(target, ctx),
    run: (view, cx, target, ctx) => runCloneAgent(view, cx, target, ctx),
  },
  {
    id: "ov-agent-menu-conclude",
    section: "agent",
    group: "command",
    icon: "check",
    label: "Send /conclude-task",
    tooltip: "Send /conclude-task command to this agent",
    when: (target) => !target?.isOrphanedLead,
    run: (view, cx, target, ctx) =>
      sendRawToTargets(view, cx, [target], "/conclude-task", { overlayId: ctx?.ovId, alwaysClose: false }),
  },
  {
    id: "ov-agent-menu-exit",
    section: "agent",
    group: "command",
    icon: "stop",
    danger: true,
    label: "Send /exit...",
    tooltip: "Confirm sending /exit to stop this agent terminal",
    when: (target) => !target?.isOrphanedLead,
    run: (_view, _cx, target, ctx) => {
      if (ctx?.ovId) closeOverlay(ctx.ovId);
      openOverlay({
        mod: "team",
        kind: "dialog",
        width: 460,
        height: 220,
        props: { role: "overlay", overlayKind: "confirm-agent-exit", target },
      });
    },
  },
  {
    id: "ov-agent-menu-cmd",
    section: "agent",
    group: "command",
    icon: "send",
    label: "Send command...",
    tooltip: "Open dialog to send a custom command or message",
    when: (target) => !target?.isOrphanedLead,
    run: (_view, _cx, target, ctx) => {
      if (ctx?.ovId) closeOverlay(ctx.ovId);
      openOverlay({
        mod: "team",
        kind: "dialog",
        width: 500,
        height: 240,
        props: {
          role: "overlay",
          overlayKind: "send-command",
          targets: [target],
          scopeLabel: ctx?.targetName || target?.displayName || target?.address || "Agent",
        },
      });
    },
  },
  {
    id: "ov-agent-menu-switch",
    section: "agent",
    group: "command",
    icon: "agents",
    label: "Switch harness...",
    tooltip: "Relaunch this agent in another harness while preserving its conversation",
    when: (target) =>
      !target?.isOrphanedLead &&
      !target?.isShepherd &&
      target?.labels?.["team.shepherd"] !== "1" &&
      target?.hasExplicitAgent !== false,
    run: (_view, _cx, target, ctx) => {
      if (ctx?.ovId) closeOverlay(ctx.ovId);
      openMoveAgentOverlay(target, ctx?.teamChildren || [], ctx?.state || null, { mode: "switch" });
    },
  },
  {
    id: "ov-agent-menu-resume",
    section: "agent",
    group: "command",
    icon: "refresh",
    label: "Restart & resume...",
    tooltip: "Restart and resume this agent conversation on its host or another machine",
    when: (target) =>
      !target?.isShepherd &&
      target?.labels?.["team.shepherd"] !== "1" &&
      target?.hasExplicitAgent !== false,
    run: (_view, _cx, target, ctx) => {
      if (ctx?.ovId) closeOverlay(ctx.ovId);
      openMoveAgentOverlay(target, ctx?.teamChildren || [], ctx?.state || null, { mode: "resume" });
    },
  },
  {
    id: "ov-agent-menu-move",
    section: "agent",
    group: "command",
    icon: "server",
    label: "Move to host...",
    tooltip: "Migrate this agent conversation session to another host or harness",
    when: (target) =>
      !target?.isOrphanedLead &&
      !target?.isShepherd &&
      target?.labels?.["team.shepherd"] !== "1" &&
      target?.hasExplicitAgent !== false,
    run: (_view, _cx, target, ctx) => {
      if (ctx?.ovId) closeOverlay(ctx.ovId);
      openMoveAgentOverlay(target, ctx?.teamChildren || [], ctx?.state || null, { mode: "move" });
    },
  },
  {
    id: "ov-agent-menu-add-agent",
    section: "team",
    icon: "plus",
    label: "Add agent to team...",
    tooltip: "Add a persistent teammate under this Lead",
    when: (target) => Boolean(target?.isLead && !target?.isOrphanedLead),
    run: (_view, _cx, target, ctx) => {
      const teamChildren = ctx?.teamChildren || [];
      if (ctx?.ovId) closeOverlay(ctx.ovId);
      openOverlay({
        mod: "team",
        kind: "dialog",
        width: 580,
        height: 640,
        props: {
          role: "overlay",
          overlayKind: "add-team-agent",
          leadTarget: target,
          existingAgents: [target?.agentSlug, ...teamChildren.map((c) => c.agentSlug || "")].filter(Boolean),
        },
      });
    },
  },
  {
    id: "ov-agent-menu-add-temp",
    section: "team",
    icon: "temps",
    label: "Add temp...",
    tooltip: "Spawn an ephemeral temp worker under this Lead",
    when: (target) => Boolean(target?.isLead && !target?.isOrphanedLead),
    run: (_view, _cx, target, ctx) => {
      if (ctx?.ovId) closeOverlay(ctx.ovId);
      openOverlay({
        mod: "team",
        kind: "dialog",
        width: 680,
        height: 820,
        props: {
          role: "overlay",
          overlayKind: "create-temp",
          leadTarget: target,
          machine: target?.machine,
          repo: target?.repo || undefined,
          project: target?.project || undefined,
          leadAddr: target?.address,
          parentAddr: target?.address,
        },
      });
    },
  },
  {
    id: "ov-agent-menu-shepherd-temp",
    section: "team",
    icon: "agents",
    label: "Draft temp with Shepherd",
    tooltip: "Ask Shepherd to design a temp worker under this Lead",
    when: (target) => Boolean(target?.isLead && !target?.isOrphanedLead),
    run: (view, cx, target, ctx) => {
      const ov = ctx?.ov;
      if (checking() || ov?.busy) return;
      if (ov) {
        ov.busy = true;
        ov.error = "";
      }
      cx.notify();
      summonShepherd(view, cx, {
        workflow: "temp_under_lead",
        leadAddr: target?.address || "",
        leadName: target?.displayName || "",
        project: target?.project || "",
        machine: target?.machine || "",
        repo: target?.repo || "",
        onComplete: (res) => {
          if (ov) ov.busy = false;
          if (res?.ok) {
            if (ctx?.ovId) {
              closeOverlay(ctx.ovId);
              return true;
            }
            return false;
          }
          if (ov) ov.error = res?.error || "Failed to summon Shepherd";
          return false;
        },
      });
    },
  },
  {
    id: "ov-agent-menu-toggle-collapse",
    section: "team",
    icon: "teams",
    label: (_target, ctx) =>
      ctx?.isCollapsed
        ? `Expand team (${(ctx?.teamChildren || []).length} hidden)`
        : `Collapse team (${(ctx?.teamChildren || []).length} workers)`,
    tooltip: (_target, ctx) =>
      ctx?.isCollapsed
        ? "Show hidden worker cards under this Lead in sidebar"
        : "Hide worker cards under this Lead in sidebar",
    when: (_target, ctx) => (ctx?.teamChildren || []).length > 0,
    run: (_view, _cx, target, ctx) => {
      if (target?.address) toggleLeadCollapsed(target.address);
      if (ctx?.ovId) closeOverlay(ctx.ovId);
    },
  },
  {
    id: "ov-agent-menu-clone-team",
    section: "team",
    icon: "teams",
    label: "Clone team to preset",
    tooltip: "Save this running Lead and its profile-backed workers as a new team preset without spawning",
    when: (target, ctx) => canCloneTeam(target, ctx),
    run: (view, cx, target, ctx) => runCloneTeam(view, cx, target, ctx),
  },
  {
    id: "ov-agent-menu-restart-lead",
    section: "team",
    icon: "refresh",
    label: "Restart lead...",
    tooltip: "Spawn a new lead with optional harness/model/thinking override and auto re-parent live children",
    when: (target) => Boolean(target?.isLead),
    run: (_view, _cx, target, ctx) => {
      if (ctx?.ovId) closeOverlay(ctx.ovId);
      openRestartLeadOverlay(target, ctx?.teamChildren || [], ctx?.state || null);
    },
  },
  {
    id: "ov-agent-menu-move-team",
    section: "team",
    icon: "server",
    label: "Move team to host...",
    tooltip: "Migrate this Lead and all live team workers to another host",
    when: (target, ctx) =>
      Boolean(
        target?.isLead &&
        !target?.isOrphanedLead &&
        !target?.isShepherd &&
        target?.labels?.["team.shepherd"] !== "1" &&
        (ctx?.teamChildren || []).length > 0,
      ),
    run: (_view, _cx, target, ctx) => {
      if (ctx?.ovId) closeOverlay(ctx.ovId);
      openMoveAgentOverlay(target, ctx?.teamChildren || [], ctx?.state || null, { mode: "move-team" });
    },
  },
  {
    id: "ov-agent-menu-team-conclude",
    section: "team",
    icon: "teams",
    label: "Send /conclude-task to team",
    tooltip: "Send /conclude-task to Lead and all team workers",
    when: (_target, ctx) => (ctx?.teamChildren || []).length > 0,
    run: (view, cx, _target, ctx) =>
      sendRawToTargets(view, cx, ctx?.allTeamTargets || [], "/conclude-task", {
        overlayId: ctx?.ovId,
        alwaysClose: false,
      }),
  },
  {
    id: "ov-agent-menu-team-cmd",
    section: "team",
    icon: "send",
    label: "Send command to team...",
    tooltip: "Open dialog to send a command to Lead and all team workers",
    when: (_target, ctx) => (ctx?.teamChildren || []).length > 0,
    run: (_view, _cx, _target, ctx) => {
      if (ctx?.ovId) closeOverlay(ctx.ovId);
      const allTeamTargets = ctx?.allTeamTargets || [];
      openOverlay({
        mod: "team",
        kind: "dialog",
        width: 500,
        height: 240,
        props: {
          role: "overlay",
          overlayKind: "send-command",
          targets: allTeamTargets,
          scopeLabel: `${ctx?.targetName || "Agent"} team (${allTeamTargets.length} agents)`,
        },
      });
    },
  },
  {
    id: "ov-agent-menu-team-exit",
    section: "team",
    icon: "alert",
    danger: true,
    label: "Shutdown team (/exit)...",
    tooltip: "Confirm sending /exit to all workers and Lead",
    when: (_target, ctx) => (ctx?.teamChildren || []).length > 0,
    run: (_view, _cx, target, ctx) => {
      if (ctx?.ovId) closeOverlay(ctx.ovId);
      openOverlay({
        mod: "team",
        kind: "dialog",
        width: 480,
        height: 300,
        props: {
          role: "overlay",
          overlayKind: "confirm-team-exit",
          target,
          teamChildren: ctx?.teamChildren || [],
        },
      });
    },
  },
  {
    id: "ov-bulk-agent-menu-steer",
    section: "bulk",
    group: "actions",
    icon: "send",
    label: "Batch steer (team send)...",
    tooltip: "Preview recipients, queue FIFO or steer immediately via team send, and inspect per-target results",
    when: () => true,
    run: (_view, _cx, targets, ctx) => {
      if (ctx?.ovId) closeOverlay(ctx.ovId);
      openOverlay({
        mod: "team",
        kind: "dialog",
        width: 620,
        height: 580,
        props: { role: "overlay", overlayKind: "batch-steer", targets },
      });
    },
  },
  {
    id: "ov-bulk-agent-menu-cmd",
    section: "bulk",
    group: "actions",
    icon: "send",
    label: "Send command...",
    tooltip: "Open dialog to send a custom command or chip to selected agents",
    when: () => true,
    run: (_view, _cx, targets, ctx) => {
      if (ctx?.ovId) closeOverlay(ctx.ovId);
      openOverlay({
        mod: "team",
        kind: "dialog",
        width: 500,
        height: 280,
        props: {
          role: "overlay",
          overlayKind: "send-command",
          targets,
          scopeLabel: ctx?.titleText || `${targets.length} agents`,
        },
      });
    },
  },
  {
    id: "ov-bulk-agent-menu-conclude",
    section: "bulk",
    group: "actions",
    icon: "check",
    label: "Send /conclude-task",
    tooltip: "Send /conclude-task command to all resolved selected agents",
    when: () => true,
    run: (view, cx, targets, ctx) =>
      sendRawToTargets(view, cx, targets, "/conclude-task", { overlayId: ctx?.ovId, alwaysClose: false }),
  },
  {
    id: "ov-bulk-agent-menu-exit",
    section: "bulk",
    group: "danger",
    icon: "stop",
    danger: true,
    label: "Exit...",
    tooltip: "Confirm exiting selected agents",
    when: () => true,
    run: (_view, _cx, targets, ctx) => {
      if (ctx?.ovId) closeOverlay(ctx.ovId);
      openOverlay({
        mod: "team",
        kind: "dialog",
        width: 500,
        height: 360,
        props: { role: "overlay", overlayKind: "confirm-bulk-exit", targets },
      });
    },
  },
];

const AGENT_MENU_REGISTRY = [...DEFAULT_MENU_ITEMS];

export function getAgentMenuItems() {
  return [...AGENT_MENU_REGISTRY];
}

export function unregisterAgentMenuItem(id) {
  const cleanId = String(id || "").trim();
  if (!cleanId) return false;
  const idx = AGENT_MENU_REGISTRY.findIndex((it) => it.id === cleanId);
  if (idx < 0) return false;
  AGENT_MENU_REGISTRY.splice(idx, 1);
  return true;
}

export function registerAgentMenuItem(item, opts = {}) {
  if (!item || !item.id || !item.section || typeof item.run !== "function") {
    throw new Error("registerAgentMenuItem requires { id, label, section, run }");
  }
  const normalized = {
    icon: "agents",
    danger: false,
    ...item,
  };
  const existingIdx = AGENT_MENU_REGISTRY.findIndex((it) => it.id === normalized.id);
  if (existingIdx >= 0) {
    AGENT_MENU_REGISTRY[existingIdx] = normalized;
  } else if (Number.isInteger(opts?.index) && opts.index >= 0 && opts.index <= AGENT_MENU_REGISTRY.length) {
    AGENT_MENU_REGISTRY.splice(opts.index, 0, normalized);
  } else {
    AGENT_MENU_REGISTRY.push(normalized);
  }
  return () => unregisterAgentMenuItem(normalized.id);
}

export function getVisibleMenuItems(section, target, ctx = {}, items = AGENT_MENU_REGISTRY) {
  return (items || []).filter((item) => {
    if (!item || item.section !== section) return false;
    if (typeof item.when === "function" && !item.when(target, ctx)) return false;
    return true;
  });
}

export function estimateAgentMenuHeight(target = {}, teamChildren = [], state = null) {
  const kids = Array.isArray(teamChildren) ? teamChildren : [];
  const ctx = { target, teamChildren: kids, state };
  const agentItems = getVisibleMenuItems("agent", target, ctx);
  const teamItems = (Boolean(target?.isLead) || kids.length > 0)
    ? getVisibleMenuItems("team", target, ctx)
    : [];
  let agentGroups = 0;
  let lastGroup = null;
  for (const it of agentItems) {
    const g = it.group || "inspect";
    if (g !== lastGroup) {
      agentGroups += 1;
      lastGroup = g;
    }
  }
  const headerH = target?.address ? 40 : 24;
  const dividerCount = (agentItems.length > 0 ? 1 : 0) + Math.max(0, agentGroups - 1) + (teamItems.length > 0 ? 1 : 0);
  const teamHeaderH = teamItems.length > 0 ? 18 : 0;
  const rowsH = (agentItems.length + teamItems.length) * 26;
  return 24 + headerH + dividerCount * 7 + teamHeaderH + rowsH;
}

export function estimateBulkAgentMenuHeight(targets = [], state = null) {
  const list = Array.isArray(targets) ? targets : [];
  const bulkItems = getVisibleMenuItems("bulk", list, { targets: list, state });
  const hasDanger = bulkItems.some((it) => it.group === "danger");
  return 78 + (hasDanger ? 7 : 0) + bulkItems.length * 26;
}

function normalizeMenuTarget(cardOrTarget) {
  if (!cardOrTarget || typeof cardOrTarget !== "object") return null;
  if (
    cardOrTarget.labels !== undefined ||
    cardOrTarget.profile !== undefined ||
    cardOrTarget.cwd !== undefined ||
    cardOrTarget.unresolvedRun !== undefined
  ) {
    return buildTargetFromCard(cardOrTarget);
  }
  return cardOrTarget;
}

export function openAgentContextMenu(cardOrTarget, teamChildren = [], state = null, opts = {}) {
  const target = normalizeMenuTarget(cardOrTarget);
  if (!target) return;
  const kids = Array.isArray(teamChildren) ? teamChildren : [];
  const isCollapsed = opts?.isCollapsed !== undefined
    ? Boolean(opts.isCollapsed)
    : (kids.length > 0 && getCollapsedLeadsSet().has(target.address));
  openOverlay({
    mod: "team",
    kind: "popup",
    at: "pointer",
    width: 248,
    height: estimateAgentMenuHeight(target, kids, state),
    props: {
      role: "overlay",
      overlayKind: "agent-menu",
      target,
      teamChildren: kids,
      isCollapsed,
    },
  });
}

export function openBulkAgentContextMenu(selectedCards = [], state = null) {
  const targets = (Array.isArray(selectedCards) ? selectedCards : [])
    .map(normalizeMenuTarget)
    .filter(Boolean);
  if (targets.length === 0) return;
  openOverlay({
    mod: "team",
    kind: "popup",
    at: "pointer",
    width: 256,
    height: estimateBulkAgentMenuHeight(targets, state),
    props: {
      role: "overlay",
      overlayKind: "agent-bulk-menu",
      targets,
    },
  });
}
