// Pure leaf terminal/shell classification and address normalization helpers.
// Zero imports from cards.js, focus.js, or shells/data.js to keep the module graph acyclic.

import { shared } from "herdr";
import { SHARED_KEYS } from "../../constants.js";

export const SHELL_PROGRAM_KEYS = new Set([
  "sh",
  "bash",
  "zsh",
  "fish",
  "pwsh",
  "dash",
  "nu",
  "ksh",
  "csh",
  "tcsh",
]);

export function isTerminalLive(t) {
  return Boolean(t && t.state !== "finished");
}

export function isShellProgram(term) {
  if (!term || !term.address) return false;
  const labels = term.labels || {};
  if (labels["team.shepherd"] === "1") return false;
  if (labels["team.shell"] === "1") return true;
  if (labels["team.run"] || labels["team.agent"] || labels["team.bead"]) return false;
  if (term.program?.agent) return false;
  if (term.program?.shell) return true;
  const key = String(term.program?.key || term.agent || "").trim().toLowerCase();
  return SHELL_PROGRAM_KEYS.has(key);
}

export function isShellTerminal(term) {
  return Boolean(term && term.state === "live" && isShellProgram(term));
}

export function matchesLocalNormalizedAddr(a, b) {
  const ca = String(a || "").trim();
  const cb = String(b || "").trim();
  if (!ca || !cb) return false;
  if (ca === cb) return true;
  const altA = ca.startsWith("local/")
    ? ca.slice("local/".length)
    : (!ca.includes("/") ? `local/${ca}` : "");
  return Boolean(altA && altA === cb);
}

export function isShellAddress(addr, allTerminals = [], opts = {}) {
  const clean = String(addr || "").trim();
  if (!clean) return false;
  const term = (allTerminals || []).find((t) => matchesLocalNormalizedAddr(clean, t?.address));
  if (!term) return false;
  return Boolean(opts?.includeExited ? isShellProgram(term) : isShellTerminal(term));
}

export function isRoomShellFocusAddr(addr, allTerminals = []) {
  const clean = String(addr || "").trim();
  if (!clean) return false;
  const activeRoom = String(shared(SHARED_KEYS.ROOM_ACTIVE_TERMINAL) || "").trim();
  if (activeRoom && matchesLocalNormalizedAddr(clean, activeRoom)) return true;
  return isShellAddress(clean, allTerminals, { includeExited: true });
}
