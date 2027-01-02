// Terminal/agent/space/pane signature for revision-keyed FleetIndexes cache reuse.

import { panes, shared, spaces } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { normalizeStatus } from "./status.js";

const SIG_LABEL_KEYS = [
  "team.agent", "team.title", "team.project", "team.lead", "team.parent", "team.bead",
  "team.run", "team.role", "team.model", "team.harness", "team.thinking", "team.persistent",
  "team.temp", "team.bypass", "team.shell", "team.shepherd", "herdr.space", "herdr.tab",
];

function serializeLabels(labels) {
  if (!labels || typeof labels !== "object") return "";
  let out = "";
  for (let i = 0; i < SIG_LABEL_KEYS.length; i += 1) {
    const k = SIG_LABEL_KEYS[i];
    const v = labels[k];
    if (v !== undefined && v !== null && v !== "") {
      out += (out ? "\x1f" : "") + i + "=" + v;
    }
  }
  return out;
}

export function compactSigText(msg) {
  const str = String(msg ?? "");
  if (!str) return "";
  let hash = 0x811c9dc5;
  if (str.length > 4096) {
    for (let i = 0; i < 2048; i += 1) {
      hash ^= str.charCodeAt(i);
      hash = Math.imul(hash, 0x01000193);
    }
    for (let i = str.length - 2048; i < str.length; i += 1) {
      hash ^= str.charCodeAt(i);
      hash = Math.imul(hash, 0x01000193);
    }
    const lenStr = String(str.length);
    for (let i = 0; i < lenStr.length; i += 1) {
      hash ^= lenStr.charCodeAt(i);
      hash = Math.imul(hash, 0x01000193);
    }
  } else {
    for (let i = 0; i < str.length; i += 1) {
      hash ^= str.charCodeAt(i);
      hash = Math.imul(hash, 0x01000193);
    }
  }
  const prefix = str.length > 64 ? str.slice(0, 64) : str;
  return `${prefix}:${str.length}:${(hash >>> 0).toString(16)}`;
}

export function computeTerminalsSignature(liveAgents, allTerminals, focusedInfo, opts = null) {
  const terms = Array.isArray(allTerminals) ? allTerminals : [];
  const agentsList = Array.isArray(liveAgents) ? liveAgents : [];
  let out =
    (focusedInfo?.agent || "") +
    "\x1d" + (focusedInfo?.terminal || "") +
    "\x1d" + (shared(SHARED_KEYS.SELECTED_TERMINAL) || "") +
    "\x1d" + (shared(SHARED_KEYS.ROOM_ACTIVE_TERMINAL) || "") +
    "\x1d" + ((shared(SHARED_KEYS.VIEW) || "room") === "room" ? "room" : "other") +
    "\x1d" + terms.length +
    "\x1d" + agentsList.length;

  for (let i = 0; i < terms.length; i += 1) {
    const term = terms[i];
    if (!term) {
      out += "\x1d";
      continue;
    }
    const prog = term.program;
    const labels = term.labels;
    const isPlainShell = Boolean(
      prog?.shell &&
      !prog?.agent &&
      (!labels || (!labels["team.run"] && !labels["team.agent"] && !labels["team.bead"] && !labels["team.shepherd"])),
    );
    if (isPlainShell) {
      out += "\x1dS\x1e" +
        (term.address || "") + "\x1e" +
        (term.state || "") + "\x1e" +
        (labels?.["team.project"] || "") + "\x1e" +
        (labels?.["team.shell"] || "");
      continue;
    }
    const rep = term.report && typeof term.report === "object"
      ? term.report
      : (term.status && typeof term.status === "object" ? term.status : null);
    out += "\x1d" +
      (term.address || "") + "\x1e" +
      (term.state || "") + "\x1e" +
      (term.machine || "") + "\x1e" +
      normalizeStatus(term.status) + "\x1e" +
      (rep ? (rep.state || "") + ":" + (rep.kind || "") + ":" + compactSigText(rep.msg) : "") + "\x1e" +
      (term.name || "") + "\x1e" +
      (term.cwd || "") + "\x1e" +
      (term.turn ?? "") + "\x1e" +
      (term.started_at || "") + "\x1e" +
      (term.created_at || "") + "\x1e" +
      (term.pinned ? "1" : "0") + "\x1e" +
      (term.space_index ?? "") + "\x1e" +
      (term.tab_index ?? "") + "\x1e" +
      (term.pane_index ?? "") + "\x1e" +
      (term.space || "") + "\x1e" +
      (term.tab || "") + "\x1e" +
      (term.pane || "") + "\x1e" +
      (prog?.agent ? "1" : "0") + "\x1e" +
      (prog?.shell ? "1" : "0") + "\x1e" +
      (prog?.key || "") + "\x1e" +
      (prog?.name || "") + "\x1e" +
      serializeLabels(labels);
  }
  for (let i = 0; i < agentsList.length; i += 1) {
    const a = agentsList[i];
    if (!a) {
      out += "\x1d";
      continue;
    }
    const prog = a.program;
    out += "\x1d" +
      (a.address || "") + "\x1e" +
      normalizeStatus(a.status) + "\x1e" +
      (a.focused ? "1" : "0") + "\x1e" +
      (a.seq ?? "") + "\x1e" +
      (a.pinned ? "1" : "0") + "\x1e" +
      (a.space_index ?? "") + "\x1e" +
      (a.tab_index ?? "") + "\x1e" +
      (a.pane_index ?? "") + "\x1e" +
      (a.space || "") + "\x1e" +
      (a.tab || "") + "\x1e" +
      (a.pane || "") + "\x1e" +
      (a.space_name || "") + "\x1e" +
      (a.title || "") + "\x1e" +
      (a.app || "") + "\x1e" +
      (prog?.key || "") + "\x1e" +
      (prog?.name || "");
  }
  const spacesList = opts?.spaces !== undefined
    ? (opts.spaces || [])
    : ((typeof spaces === "function" ? spaces() : []) || []);
  out += "\x1d" + spacesList.length;
  for (let i = 0; i < spacesList.length; i += 1) {
    const sp = spacesList[i];
    if (!sp) {
      out += "\x1d";
      continue;
    }
    out += "\x1d" + (sp.id || "") + ":" + (sp.named ? 1 : 0) + ":" + (sp.name || "") + ":" +
      (sp.folder || "") + ":" + (sp.machine || "") + ":" + (sp.active ? 1 : 0) + ":" + (sp.branch || "") + ":";
    const tabs = Array.isArray(sp.tabs) ? sp.tabs : [];
    let wroteTab = false;
    for (let j = 0; j < tabs.length; j += 1) {
      const tb = tabs[j];
      if (!tb) continue;
      if (wroteTab) out += ",";
      wroteTab = true;
      out += (tb.id || "") + ":" + (tb.named ? 1 : 0) + ":" + (tb.name || "") + ":" + (tb.active ? 1 : 0);
    }
  }
  const panesList = opts?.panes !== undefined
    ? (opts.panes || [])
    : ((typeof panes === "function" ? panes() : []) || []);
  out += "\x1d" + panesList.length;
  for (let i = 0; i < panesList.length; i += 1) {
    const p = panesList[i];
    if (!p?.terminal) continue;
    out += "\x1d" + p.terminal + ":" + (p.tab || "");
  }
  return out;
}
