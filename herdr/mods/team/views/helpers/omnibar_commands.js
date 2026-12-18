// Omnibar query parser, dynamic target matcher, suggestion builder, and command executor.

import {
  checking,
  closeOverlay,
  notify,
  openOverlay,
  run,
  setShared,
  shared,
  terminals,
} from "herdr";
import { SHARED_KEYS, SENTINELS } from "../../constants.js";
import { bumpDataVersion } from "../../client_optimistic.js";
import { collectAgentCards, buildTargetFromCard } from "./cards.js";
import { sortAgentCards } from "./cards_tree.js";
import { focusAgentInRoom, openBeadDetail } from "./focus.js";
import { openRoomView, openShellsView } from "../shells/actions.js";
import { collectMachines, collectProjects } from "./preflight.js";
import { getIdentityContext } from "./queue.js";
import { truncateText } from "./status.js";
import {
  applySavedView,
  captureCurrentViewSnapshot,
  formatSavedViewSummary,
  getSavedViews,
  upsertSavedView,
} from "./saved_views.js";
import { clearGlobalEscalationSnooze, setGlobalEscalationSnooze } from "./escalation.js";
import {
  buildSpaceResumeSuggestions,
  buildTabSuggestions,
  createPlaceContext,
  executeOmnibarPlaceAction,
  parseTabVerb,
} from "./omnibar_places.js";

const BUILTIN_VIEWS = [
  { id: "room", label: "Room", desc: "Focused live terminal, composer, and drawer" },
  { id: "shells", label: "Shells", desc: "Live shell terminals and remote file links" },
  { id: "overview", label: "Overview", desc: "Fleet Overview agent summaries" },
  { id: "board", label: "Board", desc: "Kanban & List task board" },
  { id: "inbox", label: "Inbox", desc: "Split Inbox (Ask me + Everyone)" },
  { id: "focus", label: "Focus Mode", desc: "Ranked Attention Queue focus mode" },
  { id: "automations", label: "Automations", desc: "Schedules, context rules, and webhooks" },
  { id: "memory", label: "Memory", desc: "Shared memory, notes, and agent state" },
  { id: "agents", label: "Agents Studio", desc: "Agent profiles and team presets" },
  { id: "temps", label: "Temps", desc: "Worker runs and worktrees" },
  { id: "timeline", label: "Timeline", desc: "Per-bead event thread" },
  { id: "config", label: "Config", desc: "Settings, Shepherd, and Escalation Rules" },
];

function stripQuotes(text) {
  const s = String(text || "").trim();
  if (s.length >= 2 && ((s.startsWith('"') && s.endsWith('"')) || (s.startsWith("'") && s.endsWith("'")))) {
    return s.slice(1, -1);
  }
  return s;
}

export function parseOmnibarQuery(raw) {
  const text = String(raw || "").trim();
  if (!text) return { verb: "", rest: "", raw: "" };
  const cleaned = text.startsWith(">") ? text.slice(1).trim() : text;
  const lower = cleaned.toLowerCase();

  if (lower.startsWith("save view ") || lower === "save view") {
    return { verb: "save-view", rest: cleaned.slice("save view".length).trim(), raw: cleaned };
  }

  const m = cleaned.match(/^([a-zA-Z_-]+)(?:\s+(.*))?$/);
  if (!m) return { verb: "", rest: cleaned, raw: cleaned };
  const cmd = m[1].toLowerCase();
  const rest = String(m[2] || "").trim();

  if (cmd === "send" || cmd === "steer") {
    let targetQuery = "";
    let message = "";
    let hasMessage = false;
    if (rest) {
      const qm = rest.match(/^(\S+)\s+(.+)$/);
      if (qm) {
        targetQuery = qm[1];
        message = stripQuotes(qm[2]);
        hasMessage = Boolean(message);
      } else {
        targetQuery = rest;
      }
    }
    return { verb: cmd, targetQuery, message, hasMessage, rest, raw: cleaned };
  }

  if (
    cmd === "open" || cmd === "focus" || cmd === "stop" || cmd === "kill" ||
    cmd === "view" || cmd === "go" || cmd === "saved" || cmd === "filter" ||
    cmd === "snooze" || cmd === "wake"
  ) {
    return { verb: cmd, rest, raw: cleaned };
  }

  if (cmd === "tab") return parseTabVerb(rest, cleaned);

  if (cmd === "spawn") {
    const sm = rest.match(/^(\S+)(?:\s+(?:on\s+)?(\S+))?/i);
    return {
      verb: "spawn",
      profileQuery: sm ? sm[1] : "",
      beadQuery: sm && sm[2] ? sm[2] : "",
      rest,
      raw: cleaned,
    };
  }

  return { verb: "", rest: cleaned, raw: cleaned };
}

function matchAgentCard(cards, query) {
  const q = String(query || "").trim().toLowerCase();
  if (!q) return cards;
  const scored = [];
  for (const c of cards) {
    const addr = String(c.address || "").toLowerCase();
    const canon = String(c.canonicalAddress || "").toLowerCase();
    const slug = String(c.agentSlug || "").toLowerCase();
    const name = String(c.displayName || "").toLowerCase();
    let rank = 99;
    if (addr === q || canon === q || slug === q || name === q) rank = 0;
    else if (slug.startsWith(q) || name.startsWith(q) || addr.startsWith(q)) rank = 1;
    else if (name.includes(q) || slug.includes(q) || addr.includes(q) || String(c.beadId || "").toLowerCase().includes(q)) rank = 2;
    if (rank < 99) scored.push({ rank, card: c });
  }
  scored.sort((a, b) => a.rank - b.rank || String(a.card.displayName || "").localeCompare(String(b.card.displayName || "")));
  return scored.map((s) => s.card);
}

function matchBeads(beads, query) {
  const q = String(query || "").trim().toLowerCase();
  const list = Array.isArray(beads) ? beads : [];
  const scored = [];
  for (const b of list) {
    if (!b?.id) continue;
    const bid = String(b.id).toLowerCase();
    const title = String(b.title || "").toLowerCase();
    let rank = 99;
    if (!q) rank = b.status === "closed" ? 5 : 2;
    else if (bid === q) rank = 0;
    else if (bid.startsWith(q)) rank = 1;
    else if (title.includes(q) || bid.includes(q)) rank = b.status === "closed" ? 4 : 2;
    if (rank < 99) scored.push({ rank, bead: b });
  }
  scored.sort((a, b) => a.rank - b.rank || String(a.bead.id).localeCompare(String(b.bead.id)));
  return scored.slice(0, 8).map((s) => s.bead);
}

function matchProfiles(profiles, query) {
  const q = String(query || "").trim().toLowerCase();
  const list = Array.isArray(profiles) ? profiles : [];
  if (!q) return list.slice(0, 8);
  const scored = [];
  for (const p of list) {
    if (!p?.slug) continue;
    const slug = String(p.slug).toLowerCase();
    const name = String(p.display_name || "").toLowerCase();
    let rank = 99;
    if (slug === q || name === q) rank = 0;
    else if (slug.startsWith(q) || name.startsWith(q)) rank = 1;
    else if (slug.includes(q) || name.includes(q) || String(p.role || "").toLowerCase().includes(q)) rank = 2;
    if (rank < 99) scored.push({ rank, profile: p });
  }
  scored.sort((a, b) => a.rank - b.rank || String(a.profile.slug).localeCompare(String(b.profile.slug)));
  return scored.slice(0, 8).map((s) => s.profile);
}

function buildFilterSuggestions(parsed, projects, machineList) {
  const items = [];
  const q = parsed.rest.toLowerCase();
  if (!q || "clear".startsWith(q) || "all".startsWith(q)) {
    items.push({
      id: "omni-filter-clear",
      kind: "filter",
      badge: "FILTER",
      title: "Clear project & machine filters",
      subtitle: "Show all projects and all machines",
      fillText: "filter clear",
      action: { type: "filter", project: SENTINELS.FILTER_ALL, machine: SENTINELS.FILTER_ALL },
    });
  }
  for (const proj of projects) {
    const token = `project:${proj}`;
    if (!q || token.toLowerCase().includes(q) || proj.toLowerCase().includes(q)) {
      items.push({
        id: `omni-filter-proj-${proj}`,
        kind: "filter",
        badge: "PROJECT",
        title: `Filter project:${proj}`,
        subtitle: "Scope Sidebar, Board, Overview, and Inbox to this project",
        fillText: `filter project:${proj}`,
        action: { type: "filter", project: proj },
      });
    }
  }
  for (const mach of machineList) {
    if (mach === SENTINELS.FILTER_ALL) continue;
    const token = `machine:${mach}`;
    if (!q || token.toLowerCase().includes(q) || mach.toLowerCase().includes(q)) {
      items.push({
        id: `omni-filter-mach-${mach}`,
        kind: "filter",
        badge: "MACHINE",
        title: `Filter machine:${mach}`,
        subtitle: "Scope Sidebar to this machine",
        fillText: `filter machine:${mach}`,
        action: { type: "filter", machine: mach },
      });
    }
  }
  return items;
}

function buildFuzzySuggestions(q, { cards, beads, viewsList }) {
  const items = [];
  for (const sv of viewsList) {
    if (!q || sv.name.toLowerCase().includes(q)) {
      items.push({
        id: `omni-fz-sv-${sv.id}`,
        kind: "saved-view",
        badge: "SAVED",
        title: `Saved view: ${sv.name}`,
        subtitle: formatSavedViewSummary(sv),
        fillText: `view ${sv.name}`,
        action: { type: "apply-saved-view", savedView: sv },
      });
    }
  }
  for (const c of matchAgentCard(cards, q).slice(0, q ? 5 : 3)) {
    items.push({
      id: `omni-fz-agent-${c.address}`,
      kind: "focus-agent",
      badge: "AGENT",
      title: `${c.displayName} (${c.address})`,
      subtitle: `${c.machine} | ${c.status?.label || c.oscStatus}${c.beadId ? ` | ${c.beadId}` : ""}`,
      fillText: `send ${c.agentSlug || c.address} `,
      action: { type: "focus-agent", address: c.canonicalAddress || c.address },
    });
  }
  for (const b of matchBeads(beads, q).slice(0, q ? 5 : 3)) {
    items.push({
      id: `omni-fz-bead-${b.id}`,
      kind: "open-bead",
      badge: "BEAD",
      title: `${b.id}: ${b.title || b.id}`,
      subtitle: `Open bead detail (${b.status || "open"})`,
      fillText: `open ${b.id}`,
      action: { type: "open-bead", beadId: b.id },
    });
  }
  const quickCmds = [
    {
      id: "omni-cmd-send-tpl",
      badge: "CMD",
      title: "send <agent> <message>",
      subtitle: "Queue or send a message via team send (Tab to complete)",
      fillText: "send ",
      action: { type: "fill", text: "send " },
    },
    {
      id: "omni-cmd-spawn-tpl",
      badge: "CMD",
      title: "spawn <profile> on <bead>",
      subtitle: "Launch an agent worker on a bead (Tab to complete)",
      fillText: "spawn ",
      action: { type: "fill", text: "spawn " },
    },
    {
      id: "omni-cmd-tab-tpl",
      badge: "CMD",
      title: "tab [shell|agent] <space>",
      subtitle: "Open a Quick tab (unmanaged) in an open Herdr Space (Tab to complete)",
      fillText: "tab ",
      action: { type: "fill", text: "tab " },
    },
    {
      id: "omni-cmd-esc",
      badge: "RULES",
      title: "Escalation Rules & Quiet Hours",
      subtitle: "Configure alert rules, quiet hours, outbound webhook, and snooze",
      fillText: "",
      action: { type: "open-overlay", overlayKind: "escalation-rules", width: 620, height: 620 },
    },
    {
      id: "omni-cmd-saved-views",
      badge: "VIEWS",
      title: "Manage Saved Views",
      subtitle: "Save or apply view + project + machine + filter presets",
      fillText: "",
      action: { type: "open-overlay", overlayKind: "saved-views", width: 560, height: 480 },
    },
    {
      id: "omni-cmd-counter",
      badge: "WIN",
      title: "Toggle Floating Attention Counter",
      subtitle: "Open keep-on-screen attention pill window",
      fillText: "",
      action: { type: "attention-window" },
    },
  ];
  for (const qc of quickCmds) {
    if (!q || qc.title.toLowerCase().includes(q) || qc.subtitle.toLowerCase().includes(q)) {
      items.push(qc);
    }
  }
  if (q) {
    for (const bv of BUILTIN_VIEWS) {
      if (bv.id.includes(q) || bv.label.toLowerCase().includes(q)) {
        items.push({
          id: `omni-fz-bv-${bv.id}`,
          kind: "view",
          badge: "VIEW",
          title: `Switch to ${bv.label}`,
          subtitle: bv.desc,
          fillText: `view ${bv.id}`,
          action: { type: "view", viewId: bv.id },
        });
      }
    }
  }
  return items.slice(0, 14);
}

export function buildOmnibarSuggestions(rawQuery, state, {
  liveAgents = [], allTerminals = [], focusedInfo = null,
  connectedMachines = [], savedViews = null, fleetIndexes = null, view = null,
} = {}) {
  const parsed = parseOmnibarQuery(rawQuery);
  const rawCards = Array.isArray(fleetIndexes?.cards) ? fleetIndexes.cards : collectAgentCards(state, liveAgents, allTerminals, focusedInfo);
  const cards = sortAgentCards({}, rawCards);
  const beads = Array.isArray(state?.beads) ? state.beads : [];
  const profiles = Array.isArray(state?.agentProfiles) ? state.agentProfiles : [];
  const viewsList = Array.isArray(savedViews) ? savedViews : getSavedViews();
  const projects = Array.isArray(fleetIndexes?.projects) ? fleetIndexes.projects : collectProjects(state, allTerminals);
  const machineList = collectMachines(connectedMachines, cards);
  const items = [];

  if (parsed.verb === "send" || parsed.verb === "steer") {
    const mode = parsed.verb === "steer" ? "steer" : "send";
    const matched = matchAgentCard(cards, parsed.targetQuery);
    if (parsed.hasMessage && matched.length > 0) {
      for (const c of matched.slice(0, 6)) {
        items.push({
          id: `omni-send-${mode}-${c.address}`,
          kind: "send",
          badge: mode === "steer" ? "STEER" : "SEND",
          title: `${mode === "steer" ? "Steer" : "Send to"} ${c.displayName} (${c.address})`,
          subtitle: `"${truncateText(parsed.message, 60)}"${c.beadId ? ` | ${c.beadId}` : ""}`,
          fillText: `${mode} ${c.agentSlug || c.address} "${parsed.message}"`,
          action: { type: "send", mode, target: buildTargetFromCard(c), message: parsed.message },
        });
      }
    } else {
      for (const c of matched.slice(0, 8)) {
        const slugOrAddr = c.agentSlug || c.address;
        items.push({
          id: `omni-pick-${mode}-${c.address}`,
          kind: "template",
          badge: mode === "steer" ? "STEER" : "SEND",
          title: `${c.displayName} (${c.address})`,
          subtitle: `${c.machine} | ${c.status?.label || c.oscStatus}${c.beadId ? ` | ${c.beadId}` : ""} -- Tab to complete message`,
          fillText: `${mode} ${slugOrAddr} `,
          action: { type: "fill", text: `${mode} ${slugOrAddr} ` },
        });
      }
    }
    return items;
  }

  if (parsed.verb === "open" || parsed.verb === "focus") {
    for (const b of matchBeads(beads, parsed.rest).slice(0, 5)) {
      items.push({
        id: `omni-open-bead-${b.id}`,
        kind: "open-bead",
        badge: "BEAD",
        title: `${b.id}: ${b.title || b.id}`,
        subtitle: `status: ${b.status || "open"}`,
        fillText: `open ${b.id}`,
        action: { type: "open-bead", beadId: b.id },
      });
    }
    for (const c of matchAgentCard(cards, parsed.rest).slice(0, 5)) {
      items.push({
        id: `omni-focus-agent-${c.address}`,
        kind: "focus-agent",
        badge: "AGENT",
        title: `Focus ${c.displayName} (${c.address})`,
        subtitle: `${c.machine}${c.beadId ? ` | ${c.beadId}` : ""}`,
        fillText: `open ${c.address}`,
        action: { type: "focus-agent", address: c.canonicalAddress || c.address },
      });
    }
    return items;
  }

  if (parsed.verb === "stop" || parsed.verb === "kill") {
    for (const c of matchAgentCard(cards, parsed.rest).slice(0, 8)) {
      items.push({
        id: `omni-stop-${c.address}`,
        kind: "stop-agent",
        badge: "STOP",
        title: `Stop ${c.displayName} (${c.address})`,
        subtitle: `Opens /exit confirmation (${c.machine}${c.beadId ? ` | ${c.beadId}` : ""})`,
        fillText: `stop ${c.address}`,
        action: { type: "stop-agent", target: buildTargetFromCard(c) },
      });
    }
    return items;
  }

  if (parsed.verb === "spawn") {
    const matchedProfiles = matchProfiles(profiles, parsed.profileQuery);
    const matchedBeads = parsed.beadQuery ? matchBeads(beads, parsed.beadQuery) : [];
    const targetBead = matchedBeads[0]?.id || "";
    for (const prof of matchedProfiles.slice(0, 6)) {
      items.push({
        id: `omni-spawn-${prof.slug}-${targetBead}`,
        kind: "spawn",
        badge: "SPAWN",
        title: `Spawn ${prof.display_name || prof.slug}${targetBead ? ` on ${targetBead}` : ""}`,
        subtitle: `${prof.harness || "claude"}${prof.model ? ` / ${prof.model}` : ""}`,
        fillText: `spawn ${prof.slug}${targetBead ? ` on ${targetBead}` : ""}`,
        action: { type: "spawn", agentSlug: prof.slug, beadId: targetBead },
      });
    }
    return items;
  }

  if (parsed.verb === "filter") {
    return buildFilterSuggestions(parsed, projects, machineList);
  }

  if (parsed.verb === "save-view") {
    const vName = parsed.rest || "Operator View";
    return [{
      id: "omni-save-view",
      kind: "save-view",
      badge: "SAVE",
      title: `Save current view as "${vName}"`,
      subtitle: "Captures active view, project, machine, and panel filters",
      fillText: `save view ${vName}`,
      action: { type: "save-view", name: vName },
    }];
  }

  if (parsed.verb === "view" || parsed.verb === "go" || parsed.verb === "saved") {
    const q = parsed.rest.toLowerCase();
    for (const sv of viewsList) {
      if (!q || sv.name.toLowerCase().includes(q) || sv.id.toLowerCase().includes(q)) {
        items.push({
          id: `omni-sv-${sv.id}`,
          kind: "saved-view",
          badge: "SAVED",
          title: `Saved view: ${sv.name}`,
          subtitle: formatSavedViewSummary(sv),
          fillText: `view ${sv.name}`,
          action: { type: "apply-saved-view", savedView: sv },
        });
      }
    }
    for (const bv of BUILTIN_VIEWS) {
      if (!q || bv.id.includes(q) || bv.label.toLowerCase().includes(q)) {
        items.push({
          id: `omni-bv-${bv.id}`,
          kind: "view",
          badge: "VIEW",
          title: `Open ${bv.label}`,
          subtitle: bv.desc,
          fillText: `view ${bv.id}`,
          action: { type: "view", viewId: bv.id },
        });
      }
    }
    return items;
  }

  if (parsed.verb === "snooze" || parsed.verb === "wake") return buildSnoozeSuggestions(parsed);

  const placeCtx = createPlaceContext({ fleetIndexes, allTerminals, connectedMachines, cards: rawCards, view });
  if (parsed.verb === "tab") return buildTabSuggestions(parsed, placeCtx);
  const q = parsed.raw.toLowerCase();
  return [...buildFuzzySuggestions(q, { cards, beads, viewsList }), ...buildSpaceResumeSuggestions(q, placeCtx)];
}

function buildSnoozeSuggestions(parsed) {
  if (parsed.verb === "wake") {
    return [{
      id: "omni-wake",
      kind: "wake",
      badge: "ALERT",
      title: "Wake escalation alerts",
      subtitle: "Clear global escalation snooze immediately",
      fillText: "wake",
      action: { type: "wake" },
    }];
  }
  const mins = Number.parseInt(parsed.rest || "15", 10);
  const effMins = Number.isFinite(mins) && mins >= 1 ? Math.min(1440, mins) : 15;
  return [{
    id: `omni-snooze-${effMins}`,
    kind: "snooze",
    badge: "SNOOZE",
    title: `Snooze escalation alerts for ${effMins}m`,
    subtitle: "Pause sound, toast, and webhook escalations globally",
    fillText: `snooze ${effMins}`,
    action: { type: "snooze", minutes: effMins },
  }];
}

function executeOmnibarViewAction(view, cx, act) {
  if (act.viewId === "focus") {
    setShared(SHARED_KEYS.VIEW, "inbox");
    setShared(SHARED_KEYS.FOCUS_MODE, true);
    run("layout.select", { stack: "team-stage", child: "panel-stage" });
  } else if (act.viewId === "room") {
    openRoomView(cx, { view });
  } else if (act.viewId === "shells") {
    openShellsView(cx, { view });
  } else {
    setShared(SHARED_KEYS.VIEW, act.viewId);
    run("layout.select", { stack: "team-stage", child: "panel-stage" });
  }
}

function executeOmnibarSend(view, cx, ov, act, overlayId) {
  if (ov.busy) return;
  const tgt = act.target || {};
  const addr = String(tgt.canonicalAddress || tgt.address || "").trim();
  const msg = String(act.message || "").trim();
  if (!addr || !msg) return;
  ov.busy = true;
  ov.error = "";
  cx?.notify?.();
  let closed = false;
  cx.spawn(async (asyncCx) => {
    try {
      const args = [
        "send",
        tgt.address || addr,
        msg,
        "--mode",
        act.mode === "steer" ? "steer" : "send",
        "--kind",
        "note",
        "--from",
        "human",
        "--json",
      ];
      if (tgt.beadId) args.push("--bead", String(tgt.beadId));
      if (tgt.project) args.push("--project", String(tgt.project));
      const res = await view.client.runTeamCli(args);
      if (!res?.ok) {
        ov.error = res?.error || "team send failed";
        return;
      }
      notify({
        title: res?.data?.queued ? `Queued for ${tgt.displayName || addr}` : `Sent to ${tgt.displayName || addr}`,
        body: truncateText(msg, 80),
        level: "success",
      });
      view.bumpRefresh();
      if (overlayId) {
        closed = true;
        closeOverlay(overlayId);
      }
    } catch (e) {
      ov.error = String(e?.message || e);
    } finally {
      ov.busy = false; bumpDataVersion();
      if (!closed) asyncCx.notify();
    }
  });
}

export function executeOmnibarAction(view, cx, item, { overlayId = "", state: explicitState = null } = {}) {
  if (checking() || !item?.action) return;
  const ov = view.overlayState;
  const act = item.action;

  if (act.type === "fill") {
    ov.query = act.text || "";
    ov.selectedIndex = 0;
    ov.error = "";
    if (ov.queryInput && ov.queryInput.value() !== ov.query) {
      ov.queryInput.set_value(ov.query);
    }
    ov.queryInput?.focus?.();
    cx?.notify?.();
    return;
  }

  if (act.type === "send") {
    executeOmnibarSend(view, cx, ov, act, overlayId);
    return;
  }

  if (executeOmnibarPlaceAction(view, cx, act, { overlayId, state: explicitState })) return;

  if (overlayId) closeOverlay(overlayId);

  if (act.type === "open-bead") {
    openBeadDetail(act.beadId);
  } else if (act.type === "focus-agent") {
    const state = explicitState || view?.client?.snapshot?.() || view?.client?.state || {};
    focusAgentInRoom(act.address, cx, {
      identityContext: getIdentityContext(state),
      terminals: terminals() || [],
    });
  } else if (act.type === "stop-agent") {
    openOverlay({
      mod: "team",
      kind: "dialog",
      width: 460,
      height: 220,
      props: { role: "overlay", overlayKind: "confirm-agent-exit", target: act.target },
    });
  } else if (act.type === "spawn") {
    const mach = shared(SHARED_KEYS.MACHINE_FILTER) || SENTINELS.FILTER_ALL;
    openOverlay({
      mod: "team",
      kind: "dialog",
      width: 580,
      height: 740,
      props: {
        role: "overlay",
        overlayKind: "spawn-agent",
        agentSlug: act.agentSlug || "",
        beadId: act.beadId || "",
        machine: mach !== SENTINELS.FILTER_ALL ? mach : undefined,
      },
    });
  } else if (act.type === "filter") {
    if (act.project !== undefined) setShared(SHARED_KEYS.PROJECT, act.project);
    if (act.machine !== undefined) setShared(SHARED_KEYS.MACHINE_FILTER, act.machine);
    notify({
      title: "Filter updated",
      body: [
        act.project !== undefined ? `project=${act.project}` : "",
        act.machine !== undefined ? `machine=${act.machine}` : "",
      ].filter(Boolean).join(", "),
      level: "info",
    });
  } else if (act.type === "view") {
    executeOmnibarViewAction(view, cx, act);
  } else if (act.type === "apply-saved-view") {
    applySavedView(act.savedView, view, cx);
  } else if (act.type === "save-view") {
    const snap = captureCurrentViewSnapshot(act.name, view);
    const { saved } = upsertSavedView(snap);
    if (saved) {
      setShared(SHARED_KEYS.ACTIVE_SAVED_VIEW_ID, saved.id);
      notify({ title: `Saved view: ${saved.name}`, body: formatSavedViewSummary(saved), level: "success" });
    }
  } else if (act.type === "snooze") {
    const mins = Number(act.minutes) || 15;
    setGlobalEscalationSnooze(mins * 60 * 1000);
    notify({ title: `Snoozed alerts for ${mins}m`, level: "info" });
  } else if (act.type === "wake") {
    clearGlobalEscalationSnooze();
    notify({ title: "Escalation alerts resumed", level: "info" });
  } else if (act.type === "open-overlay") {
    openOverlay({
      mod: "team",
      kind: "dialog",
      width: act.width || 560,
      height: act.height || 480,
      props: { role: "overlay", overlayKind: act.overlayKind },
    });
  } else if (act.type === "attention-window") {
    openOverlay({
      mod: "team",
      kind: "window",
      key: "team-attention-pill",
      keep: true,
      width: 260,
      height: 88,
      props: { role: "overlay", overlayKind: "attention-counter" },
    });
  }
}
