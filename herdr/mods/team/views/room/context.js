// Shared room context helpers for Room header, composer, and drawer.

import { agents, terminals, focused, shared, setShared, run } from "herdr";
import { SHARED_KEYS, SENTINELS } from "../../constants.js";
import {
  buildAgentTree,
  collectChildrenByLeadAddr,
  isShepherdTerminal,
  resolveFocusedContext,
} from "../helpers.js";
import { resolveFleetIndexes } from "../helpers/fleet_indexes.js";
import { openAgentContextMenu } from "../overlays/menus.js";

export function getRoomContext(state, view = null, preloaded = null) {
  const liveAgents = preloaded?.liveAgents !== undefined ? preloaded.liveAgents : agents();
  const allTerms = preloaded?.allTerms !== undefined ? preloaded.allTerms : terminals();
  const rawFocused = preloaded?.focusedInfo !== undefined ? preloaded.focusedInfo : focused();
  const fleetIndexes = preloaded?.fleetIndexes || resolveFleetIndexes(view, state, liveAgents, allTerms, rawFocused);
  const syncState = view?.client?._windowLabelSync || null;
  return resolveFocusedContext(
    state,
    liveAgents,
    allTerms,
    rawFocused,
    shared(SHARED_KEYS.SELECTED_TERMINAL),
    {
      preferSelected: true,
      cards: fleetIndexes.cards,
      fleetIndexes,
      ...(syncState ? { syncState } : {}),
    },
  );
}

export function deriveAgentSlug(raw) {
  const cleaned = String(raw || "")
    .toLowerCase()
    .replace(/[^a-z0-9-]+/g, "-")
    .replace(/-+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 32)
    .replace(/-+$/g, "");
  return cleaned || "agent";
}

export function detectTerminalHarness(ctx) {
  const raw = `${ctx?.harness || ""} ${ctx?.program?.key || ""} ${ctx?.program?.name || ""} ${ctx?.title || ""} ${ctx?.displayName || ""}`.toLowerCase();
  if (raw.includes("antigravity") || /\bagy\b/.test(raw) || ctx?.harness === "agy") return "agy";
  if (/\bpi\b/.test(raw) || raw.includes("pi-coding") || ctx?.harness === "pi") return "pi";
  if (raw.includes("codex")) return "codex";
  if (raw.includes("claude")) return "claude";
  return "claude";
}

export function openAgentsStudio() {
  setShared(SHARED_KEYS.VIEW, "agents");
  setShared(SHARED_KEYS.STUDIO_TAB, "agents");
  run("layout.select", { stack: "team-stage", child: "panel-stage" });
}

export function openConfigView() {
  setShared(SHARED_KEYS.VIEW, "config");
  run("layout.select", { stack: "team-stage", child: "panel-stage" });
}

export function getActiveProjectFilter() {
  const raw = shared(SHARED_KEYS.PROJECT) || SENTINELS.FILTER_ALL;
  return raw && raw !== SENTINELS.FILTER_ALL ? String(raw) : "";
}

export function getShepherdDisplayInfo(state, ctx) {
  const cfg = state?.config?.shepherd || state?.hubSettings?.shepherd || {};
  const labels = ctx?.labels || {};
  const harness = labels["team.harness"] || ctx?.harness || cfg.harness || "pi";
  const model = labels["team.model"] || ctx?.model || cfg.model || "inception/mercury-3";
  const hasLabelRuntime = Boolean(labels["team.harness"] || labels["team.model"]);
  const thinking = hasLabelRuntime
    ? (labels["team.thinking"] || "")
    : (ctx?.thinking || cfg.thinking || "");
  const machine = cfg.machine || ctx?.machine || "";
  const bypassPermissions = Boolean(cfg.bypass_permissions);
  return { harness, model, thinking, machine, bypassPermissions };
}

export function openRoomAgentContextMenu(view, ctx, state, evCx = null) {
  if (!ctx || isShepherdTerminal(ctx)) return false;
  evCx?.stop_propagation?.();
  let teamChildren = [];
  if (ctx.isLead) {
    const liveAgents = agents() || [];
    const allTerms = terminals() || [];
    const focusedInfo = focused();
    const cards = resolveFleetIndexes(view, state, liveAgents, allTerms, focusedInfo).cards;
    const byLead = collectChildrenByLeadAddr(buildAgentTree(cards, { skipRollup: true }));
    teamChildren = byLead[ctx.address] || [];
  }
  openAgentContextMenu(ctx, teamChildren, state);
  return true;
}
