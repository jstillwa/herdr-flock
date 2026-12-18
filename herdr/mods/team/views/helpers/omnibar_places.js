// Omnibar Herdr Space places: the explicit `tab [shell|HARNESS] [SPACE]` launch verb,
// lower-ranked fuzzy SPACE resume rows, and their executor (resume never spawns).

import { checking, closeOverlay, shared } from "herdr";
import { SENTINELS, SHARED_KEYS } from "../../constants.js";
import { buildSpaceEntryIndex, machineKey, spaceEntryMatchesQuery, spaceFolderLabel, spaceTabWord } from "./space_index.js";
import {
  fetchKnownAgentsCached,
  getKnownAgentsState,
  launchTabInSpace,
  listInstalledAgents,
  resolveKnownAgentHarness,
  resumeSpace,
  shortLabel,
} from "./place_launch.js";

const MAX_TAB_ROWS = 8;
const MAX_SPACE_RESUME_ROWS = 5;
const MAX_HARNESS_FETCH_MACHINES = 2;

export function parseTabVerb(rest, raw) {
  const clean = String(rest || "").trim();
  const sp = clean.search(/\s/);
  const launchToken = sp < 0 ? clean : clean.slice(0, sp);
  const spaceQuery = sp < 0 ? "" : clean.slice(sp + 1).trim();
  return { verb: "tab", launchToken, spaceQuery, rest: clean, raw };
}

// Lazily builds the per-frame SpaceEntry index from snapshots already read for the omnibar.
export function createPlaceContext({ fleetIndexes = null, allTerminals = [], connectedMachines = [], cards = [], view = null } = {}) {
  let idx = null;
  return {
    view,
    getIndex() {
      if (!idx) {
        idx = Array.isArray(fleetIndexes?.spacesList)
          ? buildSpaceEntryIndex({
              spacesList: fleetIndexes.spacesList,
              allTerminals,
              panesList: fleetIndexes.panesList || [],
              connectedMachines,
              cards,
            })
          : { entries: [], byId: new Map(), spacesWithAgents: new Set() };
      }
      return idx;
    },
  };
}

function placeSubtitle(entry, extra) {
  const parts = [shortLabel(entry.machine, "local"), spaceFolderLabel(entry, "")];
  if (!entry.ready) parts.push(entry.offlineReason || "space machine is not ready");
  if (extra) parts.push(extra);
  return parts.join(" | ");
}

function findHarnessKey(client, machinesToCheck, token) {
  const q = String(token || "").toLowerCase();
  if (!q) return "";
  for (const m of machinesToCheck) {
    for (const it of listInstalledAgents(getKnownAgentsState(client, m).items)) {
      if (it.key.toLowerCase() === q || it.name.toLowerCase() === q) return it.key;
    }
  }
  return "";
}

function activeMachine() {
  const filter = String(shared(SHARED_KEYS.MACHINE_FILTER) || "").trim();
  return filter && filter !== SENTINELS.FILTER_ALL ? machineKey(filter) : "local";
}

// Deferred knownAgents discovery for a `tab HARNESS [SPACE]` query, called from the Omnibar input
// change handler and render (never from the pure suggestion builders): the active machine plus
// at most two machines of the ready TAB rows (never all remotes).
export function requestTabHarnessDiscovery(client, cx, parsed, suggestions = []) {
  const token = String(parsed?.launchToken || "").toLowerCase();
  if (checking() || parsed?.verb !== "tab" || !client || !cx || !token || token === "shell") return;
  const targets = new Set([activeMachine()]);
  for (const row of Array.isArray(suggestions) ? suggestions : []) {
    if (targets.size >= 1 + MAX_HARNESS_FETCH_MACHINES) break;
    if (row?.kind === "launch-tab" && row.placeMachine) targets.add(row.placeMachine);
  }
  for (const m of targets) fetchKnownAgentsCached(client, m, cx);
}

function buildTabRow(entry, launch) {
  const what = launch.kind === "agent" ? launch.harnessName : "shell";
  const base = {
    id: `omni-tab-${launch.kind}-${launch.harnessKey || "shell"}-${entry.safeId}`,
    kind: "launch-tab",
    placeMachine: entry.ready ? machineKey(entry.machine) : "",
    badge: "TAB",
    title: `Quick tab: ${what} in ${entry.name}`,
    fillText: `tab ${launch.kind === "agent" ? launch.harnessKey : "shell"} ${entry.name}`,
  };
  if (!entry.ready) {
    return { ...base, subtitle: placeSubtitle(entry, ""), action: { type: "place-unavailable", reason: entry.offlineReason } };
  }
  if (launch.unavailable) {
    return { ...base, subtitle: placeSubtitle(entry, launch.unavailable), action: { type: "place-unavailable", reason: launch.unavailable } };
  }
  return {
    ...base,
    subtitle: placeSubtitle(entry, "Quick tab (unmanaged)"),
    action: { type: "launch-tab", entry, kind: launch.kind, harnessKey: launch.harnessKey || "", harnessName: launch.harnessName || "" },
  };
}

function resolveRowLaunch(client, entry, harnessKey) {
  if (!harnessKey) return { kind: "shell" };
  const hit = resolveKnownAgentHarness(client, entry.machine, harnessKey);
  if (hit) return { kind: "agent", harnessKey: hit.key, harnessName: shortLabel(hit.name, hit.key) };
  const st = getKnownAgentsState(client, entry.machine);
  const harnessName = shortLabel(harnessKey, "agent");
  const machineName = shortLabel(entry.machine, "local");
  const unavailable = st.status === "ready"
    ? `${harnessName} is not installed on ${machineName}`
    : `Checking agents on ${machineName}...`;
  return { kind: "agent", harnessKey, harnessName, unavailable };
}

// `tab` alone or `tab shell X` opens shells; `tab HARNESS X` launches a known agent; any other
// first word is read as part of the space query (shell launch).
export function buildTabSuggestions(parsed, ctx) {
  const idx = ctx.getIndex();
  const client = ctx.view?.client || null;
  const token = String(parsed.launchToken || "").toLowerCase();
  let harnessKey = "";
  let spaceQuery = parsed.rest;
  if (token === "shell") {
    spaceQuery = parsed.spaceQuery;
  } else if (token) {
    const machinesToCheck = new Set([activeMachine(), ...idx.entries.map((e) => machineKey(e.machine))]);
    harnessKey = findHarnessKey(client, machinesToCheck, token);
    if (harnessKey) spaceQuery = parsed.spaceQuery;
  }
  const matches = idx.entries.filter((e) => spaceEntryMatchesQuery(e, spaceQuery)).slice(0, MAX_TAB_ROWS);
  return matches.map((entry) => buildTabRow(entry, resolveRowLaunch(client, entry, harnessKey)));
}

export function buildSpaceResumeSuggestions(q, ctx) {
  const query = String(q || "").trim();
  if (!query) return [];
  const items = [];
  for (const entry of ctx.getIndex().entries) {
    if (items.length >= MAX_SPACE_RESUME_ROWS) break;
    if (!spaceEntryMatchesQuery(entry, query)) continue;
    items.push({
      id: `omni-fz-space-${entry.safeId}`,
      kind: "resume-space",
      badge: "SPACE",
      title: `${entry.name} (${spaceTabWord(entry)})`,
      subtitle: placeSubtitle(entry, "Resume active tab"),
      fillText: `tab shell ${entry.name}`,
      action: { type: "resume-space", entry },
    });
  }
  return items;
}

function failPlaceAction(ov, cx, reason) {
  if (ov) ov.error = String(reason || "Action unavailable");
  cx?.notify?.();
  return true;
}

// Returns true when `act` is a place action (handled here, success or failure).
export function executeOmnibarPlaceAction(view, cx, act, { overlayId = "", state = null } = {}) {
  const type = act?.type;
  if (type !== "resume-space" && type !== "launch-tab" && type !== "place-unavailable") return false;
  if (checking()) return true;
  const ov = view?.overlayState || null;
  if (type === "place-unavailable") return failPlaceAction(ov, cx, act.reason);
  if (type === "resume-space") {
    const res = resumeSpace(view, cx, act.entry, state);
    if (!res?.ok) return failPlaceAction(ov, cx, res?.reason);
  } else {
    let opts = { kind: "shell" };
    if (act.kind === "agent") {
      const harness = resolveKnownAgentHarness(view?.client, act.entry?.machine, act.harnessKey);
      if (!harness) {
        const what = shortLabel(act.harnessName || act.harnessKey, "agent");
        return failPlaceAction(ov, cx, `${what} is not available on ${shortLabel(act.entry?.machine, "local")}`);
      }
      opts = { kind: "agent", harness, argv: harness.argv };
    }
    const res = launchTabInSpace(view, cx, act.entry, opts);
    if (!res?.ok) return failPlaceAction(ov, cx, res?.reason);
  }
  if (overlayId) closeOverlay(overlayId);
  return true;
}
