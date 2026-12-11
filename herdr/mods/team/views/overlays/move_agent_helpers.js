// Pure target resolution, mode metadata, repo hints, and CLI arg builders for move_agent overlay.

import { HARNESSES } from "../../constants.js";
import {
  buildTargetFromCard,
  isMachineOffline,
  normalizeStatus,
  normalizeTerminalAddress,
} from "../helpers.js";
import { resolveDefaultRepoForMachine } from "./shell.js";
import { isLocalLinux, isLocalMacOs } from "./preflight.js";

export const MOVE_MODE_META = Object.freeze({
  move: Object.freeze({
    titlePrefix: "Move Agent",
    submitLabel: "Move Agent",
    busyLabel: "Moving...",
    stepLabel: "Moving agent session...",
    isTeam: false,
    lockMachine: false,
    cliCommand: "move",
  }),
  "move-team": Object.freeze({
    titlePrefix: "Move Team",
    submitLabel: "Move Team",
    busyLabel: "Moving team...",
    stepLabel: "Moving team sessions...",
    isTeam: true,
    lockMachine: false,
    cliCommand: "move",
  }),
  switch: Object.freeze({
    titlePrefix: "Switch Harness",
    submitLabel: "Switch",
    busyLabel: "Switching...",
    stepLabel: "Switching agent session...",
    isTeam: false,
    lockMachine: true,
    cliCommand: "swap",
  }),
  resume: Object.freeze({
    titlePrefix: "Restart & Resume",
    submitLabel: "Resume",
    busyLabel: "Resuming...",
    stepLabel: "Resuming agent session...",
    isTeam: false,
    lockMachine: false,
    cliCommand: "resume",
  }),
});

export function getMoveModeMeta(mode) {
  return MOVE_MODE_META[mode] || MOVE_MODE_META.move;
}

export function normalizeCardOrTarget(cardOrTarget) {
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

function findMatchingEntry(list, rawAddr, canonAddr, idCtx) {
  const cleanRaw = String(rawAddr || "").trim();
  const cleanCanon = String(canonAddr || "").trim();
  for (const item of Array.isArray(list) ? list : []) {
    const addr = String(item?.address || "").trim();
    if (!addr) continue;
    if ((cleanRaw && addr === cleanRaw) || (cleanCanon && addr === cleanCanon)) {
      return item;
    }
    if (cleanCanon && idCtx) {
      const norm = normalizeTerminalAddress(addr, idCtx);
      if (norm?.ok && norm.canonical === cleanCanon) return item;
    }
  }
  return null;
}

export function pickDefaultTargetMachine(sourceMachine, machineChoices, connectedMachines, idCtx = null) {
  const list = Array.isArray(machineChoices) ? machineChoices : [];
  const src = String(sourceMachine || "").trim();
  for (const m of list) {
    if (!m || m === src) continue;
    if (!isMachineOffline(m, connectedMachines, idCtx)) {
      return m;
    }
  }
  if (list.includes("local") && !isMachineOffline("local", connectedMachines, idCtx)) {
    return "local";
  }
  return list[0] || "local";
}

export function pickDefaultSwitchHarness(sourceHarness) {
  const clean = String(sourceHarness || "").trim().toLowerCase();
  return HARNESSES.find((h) => h !== clean) || "claude";
}

export function resolveMoveDefaultRepo(state, sourceMachine, targetRepo, sourceCwd, destMachine) {
  const cleanDest = String(destMachine || "").trim() || "local";
  if (cleanDest === sourceMachine) {
    const sameHostRepo = String(sourceCwd || targetRepo || "").trim();
    if (sameHostRepo) return sameHostRepo;
  }
  const cfgRepo = resolveDefaultRepoForMachine(state, cleanDest);
  return cfgRepo || "";
}

export function resolveSourceStatusInfo(target, teamChildren, modeMeta, idCtx, allTerms, liveAgents) {
  const matchedTerm = findMatchingEntry(allTerms, target.address, target.canonicalAddress, idCtx);
  const matchedAgent = findMatchingEntry(liveAgents, target.address, target.canonicalAddress, idCtx);
  const sourceCwd = String(
    target.cwd || matchedTerm?.cwd || target.run?.worktree || target.repo || "",
  ).trim();
  const oscStatus =
    normalizeStatus(target.oscStatus) ||
    normalizeStatus(matchedAgent?.status) ||
    normalizeStatus(matchedTerm?.status) ||
    "idle";
  const runStatus = String(target.runStatus || target.run?.status || "").trim();

  let anyChildWorking = false;
  if (modeMeta.isTeam) {
    for (const kid of teamChildren) {
      const kidTerm = findMatchingEntry(allTerms, kid?.address, kid?.canonicalAddress, idCtx);
      const kidAgent = findMatchingEntry(liveAgents, kid?.address, kid?.canonicalAddress, idCtx);
      const kidStatus =
        normalizeStatus(kid?.oscStatus) ||
        normalizeStatus(kidAgent?.status) ||
        normalizeStatus(kidTerm?.status) ||
        "";
      if (kidStatus === "working") {
        anyChildWorking = true;
        break;
      }
    }
  }
  const sourceWorking = oscStatus === "working" || (modeMeta.isTeam && anyChildWorking);
  return { sourceCwd, oscStatus, runStatus, sourceWorking };
}

export function extractMovedEntries(res) {
  const data = res?.data;
  if (!data || typeof data !== "object") return [];
  const entries = [];
  const seen = new Set();
  const pushEntry = (item, fallbackProject = "") => {
    const term = String(
      item?.terminal || item?.destination?.terminal || item?.run?.terminal || "",
    ).trim();
    if (!term || seen.has(term)) return;
    seen.add(term);
    const runObj = item?.run && typeof item.run === "object" ? item.run : {};
    entries.push({
      rawTerminal: term,
      agent: String(item?.destination?.agent || runObj.agent || data.agent || ""),
      runId: String(item?.destination?.run_id || runObj.id || ""),
      beadId: String(item?.bead_id || runObj.bead_id || ""),
      project: String(item?.project || runObj.project || fallbackProject || ""),
      machine: String(item?.destination?.machine || runObj.machine || ""),
      team: data.team ? String(item?.project || data.project || "team") : "",
    });
  };
  if (data.team) {
    if (data.lead) pushEntry(data.lead, data.project || "");
    if (Array.isArray(data.children)) {
      for (const child of data.children) pushEntry(child, data.project || "");
    }
    if (entries.length > 0) return entries;
  }
  pushEntry(data, data.project || "");
  return entries;
}

export function buildMoveArgs(ov) {
  const modeMeta = getMoveModeMeta(ov.mode);
  const targetAddr = String(ov.sourceAddress || ov.sourceRawAddr || "").trim();
  const destMachine = String(ov.machine || "local").trim() || "local";
  const cleanRepo = String((ov.repoInput ? ov.repoInput.value() : ov.repo) || "").trim();
  const cleanHarness = String(ov.harness || "").trim();
  const cleanModel = String((ov.modelInput ? ov.modelInput.value() : ov.model) || "").trim();
  const cleanThinking = String(ov.thinking || "").trim();
  const srcHarness = String(ov.sourceHarness || "").trim();
  const srcModel = String(ov.sourceModel || "").trim();
  const srcThinking = String(ov.sourceThinking || "").trim();
  const harnessChanged = Boolean(cleanHarness && cleanHarness !== srcHarness);

  const isSwap = modeMeta.cliCommand === "swap";
  const args = isSwap
    ? ["swap", targetAddr, "--harness", cleanHarness || srcHarness || "claude"]
    : [modeMeta.cliCommand, targetAddr, "--on", destMachine];

  if (!isSwap) {
    if (modeMeta.isTeam) args.push("--team");
    if (cleanRepo) args.push("--repo", cleanRepo);
    if (harnessChanged) args.push("--override-harness", cleanHarness);
  }

  if (cleanModel && (harnessChanged || cleanModel !== srcModel)) {
    args.push(isSwap ? "--model" : "--override-model", cleanModel);
  }
  if (harnessChanged ? cleanThinking !== "" : cleanThinking !== srcThinking) {
    args.push(isSwap ? "--thinking" : "--override-thinking", cleanThinking);
  }

  if (isSwap && cleanRepo) args.push("--repo", cleanRepo);
  if (ov.bypassPermissions) args.push("--bypass-permissions");
  if (ov.force) args.push("--force");
  args.push("--json");
  return args;
}

export function resolveRepoHint(ov, selectedMachine, cleanRepo) {
  if (!cleanRepo) {
    return { text: "Optional if destination host has a default_repo configured.", tone: "dim" };
  }
  const localIsMac = isLocalMacOs();
  const localIsLinux = isLocalLinux();
  if (selectedMachine !== "local" && cleanRepo.startsWith("/Users/")) {
    return {
      text: `Path '${cleanRepo}' looks like macOS, but target host is '${selectedMachine}'.`,
      tone: "warn",
    };
  }
  if (selectedMachine === "local" && localIsMac && cleanRepo.startsWith("/home/")) {
    return {
      text: `Path '${cleanRepo}' looks like Linux, but target host is 'local' (macOS).`,
      tone: "warn",
    };
  }
  if (selectedMachine === "local" && !localIsMac && localIsLinux && cleanRepo.startsWith("/Users/")) {
    return {
      text: `Path '${cleanRepo}' looks like macOS, but target host is 'local' (Linux).`,
      tone: "warn",
    };
  }
  if (ov.repoProbeKey === `${selectedMachine}|${cleanRepo}`) {
    if (ov.repoProbeStatus === "missing") {
      return {
        text: `Folder does not exist on ${selectedMachine} -- will be created on ${getMoveModeMeta(ov.mode).cliCommand}.`,
        tone: "warn",
      };
    }
    if (ov.repoProbeStatus === "error" && ov.repoProbeMsg) {
      return { text: `Could not verify folder on ${selectedMachine}: ${ov.repoProbeMsg}`, tone: "warn" };
    }
    if (ov.repoProbeStatus === "exists") {
      return { text: `Verified folder exists on ${selectedMachine}.`, tone: "ok" };
    }
  }
  return null;
}
