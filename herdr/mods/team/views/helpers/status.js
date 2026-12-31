// Status, prompt parsing, and formatting helpers for the Herdr Team mod.

import { indexBy, collectAgentCards } from "./cards.js";
import {
  getIdentityContext,
  hasHubFeature,
  isCanonicalTerminal,
  normalizeTerminalAddress,
} from "./queue.js";
import { formatShortTime, formatDuration } from "./time.js";

export { formatShortTime, formatDuration };

export function iconPath(name) {
  return `mods/team/icons/${name}.svg`;
}

export function statusMeta(t, oscStatus, runStatus = "", extra = {}) {
  const subagentCount = Math.max(0, Number(extra?.subagentCount) || 0);
  const bgJobCount = Math.max(0, Number(extra?.bgJobCount) || 0);
  const beadOpen = Boolean(extra?.beadOpen);
  const activitySummary = String(extra?.activitySummary || "").trim();

  if (oscStatus === "orphaned" || extra?.isOrphaned) {
    return {
      key: "orphaned",
      label: "Orphaned",
      shortLabel: "Orphaned",
      color: t.blocked,
      rank: 5,
      activitySummary,
    };
  }
  if (
    oscStatus === "blocked" ||
    oscStatus === "error" ||
    runStatus === "launch_stalled" ||
    runStatus === "exited_unreported"
  ) {
    return {
      key: "blocked",
      label: runStatus === "launch_stalled"
        ? "Needs you (stalled)"
        : runStatus === "exited_unreported"
          ? "Needs you (exited)"
          : "Needs you",
      shortLabel: "Needs you",
      color: t.blocked,
      rank: 5,
      activitySummary,
    };
  }
  if (oscStatus === "working") {
    return {
      key: "working",
      label: "Working",
      shortLabel: "Working",
      color: t.working,
      rank: 4,
      activitySummary,
    };
  }
  if (subagentCount > 0) {
    const subLabel = `Subagents (${subagentCount})`;
    return {
      key: "subagents",
      label: subLabel,
      shortLabel: subLabel,
      color: t.accent,
      rank: 3.5,
      subagentCount,
      activitySummary,
    };
  }
  if (bgJobCount > 0) {
    return {
      key: "working",
      label: "Working (bg)",
      shortLabel: "Working (bg)",
      color: t.working,
      rank: 3.2,
      bgJobCount,
      activitySummary,
    };
  }
  if (beadOpen) {
    return {
      key: "waiting_bead",
      label: "Waiting (bead open)",
      shortLabel: "Waiting",
      color: t.muted,
      rank: 2.5,
      activitySummary,
    };
  }
  if (oscStatus === "done") {
    return {
      key: "done",
      label: "Done (unread)",
      shortLabel: "Done (unread)",
      color: t.done,
      rank: 2,
      activitySummary,
    };
  }
  return {
    key: "idle",
    label: "Idle",
    shortLabel: "Idle",
    color: t.idle || t.dim,
    rank: 1,
    activitySummary,
  };
}

export function resolveTerminalActivity(state, term) {
  if (!hasHubFeature(state, "activity")) {
    return { subagents: 0, bg_jobs: 0, summary: "", sources: [] };
  }
  const map = state?.terminalActivity;
  if (!map || typeof map !== "object") {
    return { subagents: 0, bg_jobs: 0, summary: "", sources: [] };
  }
  let canonAddr = "";
  if (term && typeof term === "object" && isCanonicalTerminal(term.canonicalAddress)) {
    canonAddr = term.canonicalAddress;
  } else {
    const rawAddr = typeof term === "string"
      ? term.trim()
      : String(term?.address || "").trim();
    if (isCanonicalTerminal(rawAddr)) {
      canonAddr = rawAddr;
    } else if (rawAddr) {
      const idCtx = getIdentityContext(state);
      if (idCtx) {
        const norm = normalizeTerminalAddress(rawAddr, idCtx);
        if (norm.ok && isCanonicalTerminal(norm.canonical)) {
          canonAddr = norm.canonical;
        }
      }
    }
  }
  const entry = canonAddr ? map[canonAddr] : null;
  if (!entry || typeof entry !== "object") {
    return { subagents: 0, bg_jobs: 0, summary: "", sources: [] };
  }
  return {
    subagents: Math.max(0, Number(entry.subagents) || 0),
    bg_jobs: Math.max(0, Number(entry.bg_jobs) || 0),
    summary: String(entry.summary || "").trim(),
    sources: Array.isArray(entry.sources) ? entry.sources : [],
  };
}

export function normalizeStatus(val) {
  if (typeof val === "string") return val.trim().toLowerCase();
  if (val && typeof val === "object") return String(val.state || "").trim().toLowerCase();
  return "";
}

const FINISHED_TEMP_RUN_STATUSES = new Set(["completed", "stopped_by_lead", "aborted"]);
const BG_SHELL_RUNNING_RE = /\b(\d+)\s+shells?\s+still\s+running\b/i;

export function isFinishedTempRun(runStatus, isPersistent = false) {
  if (isPersistent) return false;
  return FINISHED_TEMP_RUN_STATUSES.has(String(runStatus || "").trim().toLowerCase());
}

export function parseBgShellReport(term) {
  const report =
    term?.report && typeof term.report === "object"
      ? term.report
      : (term?.status && typeof term.status === "object" ? term.status : null);
  const msg = String(report?.msg || "").trim();
  if (!msg) return null;
  const m = BG_SHELL_RUNNING_RE.exec(msg);
  if (!m) return null;
  return { count: Math.max(1, Number(m[1]) || 1), msg };
}

export function parseTerminalPrompt(term) {
  const report =
    term?.report && typeof term.report === "object"
      ? term.report
      : (term?.status && typeof term.status === "object" ? term.status : null);
  const termStatus = normalizeStatus(term?.status) || normalizeStatus(report?.state);
  const kind = String(report?.kind || "").trim().toLowerCase();
  const msg = String(report?.msg || "").trim();
  const cleanMsg = msg.replace(/^(?:answer|question)\s*:\s*/i, "").trim();
  const fallbackKind = kind || (termStatus === "error" ? "error" : "blocked");

  if (cleanMsg.endsWith(")")) {
    let depth = 0;
    let openIdx = -1;
    for (let i = cleanMsg.length - 1; i >= 0; i -= 1) {
      const ch = cleanMsg[i];
      if (ch === ")") {
        depth += 1;
      } else if (ch === "(") {
        depth -= 1;
        if (depth === 0) {
          openIdx = i;
          break;
        }
      }
    }
    if (openIdx >= 0) {
      const inner = cleanMsg.slice(openIdx + 1, cleanMsg.length - 1);
      let rawOptions = null;
      if (inner.includes("\u00b7")) {
        rawOptions = inner.split("\u00b7");
      } else if (inner.includes(" | ")) {
        rawOptions = inner.split(" | ");
      }
      if (rawOptions) {
        const options = rawOptions.map((o) => o.trim()).filter(Boolean);
        if (options.length >= 2) {
          const promptText = cleanMsg.slice(0, openIdx).trim();
          const recommendedIdx = options.findIndex((o) => /\(recommended\)/i.test(o));
          return {
            kind: fallbackKind,
            promptText,
            options,
            recommendedIdx,
            rawMsg: msg,
          };
        }
      }
    }
  }

  return {
    kind: fallbackKind,
    promptText: cleanMsg,
    options: [],
    recommendedIdx: -1,
    rawMsg: msg,
  };
}

export function collectBlockedPrompts(state, liveAgents, allTerms, focusedInfo, opts = {}) {
  const closedBeadIds = new Set();
  for (const b of state?.beads || []) {
    if (b?.id && b.status === "closed") closedBeadIds.add(b.id);
  }
  const termsByAddr = indexBy(allTerms, (x) => x.address);
  const cards = Array.isArray(opts?.cards)
    ? opts.cards
    : collectAgentCards(state, liveAgents, allTerms, focusedInfo);
  const suppressedPrompts = state?._optimisticPrompts instanceof Set ? state._optimisticPrompts : null;
  const out = [];
  for (const card of cards) {
    if (card.oscStatus !== "blocked" && card.oscStatus !== "error") continue;
    if (card.beadId && closedBeadIds.has(card.beadId)) continue;
    if (suppressedPrompts && (suppressedPrompts.has(card.canonicalAddress) || suppressedPrompts.has(card.address))) {
      continue;
    }
    const term = termsByAddr[card.address] || null;
    const prompt = parseTerminalPrompt(term);
    if (!term && card.oscStatus === "error" && prompt.kind === "blocked") {
      prompt.kind = "error";
    }
    out.push({
      ...card,
      term,
      prompt,
    });
  }
  return out;
}

export function truncateText(str, maxLen) {
  if (!str) return "";
  const s = String(str);
  if (s.length <= maxLen) return s;
  return `${s.slice(0, Math.max(0, maxLen - 3))}...`;
}

export function formatModelWithThinking(model, thinking) {
  const m = String(model || "").trim();
  const th = String(thinking || "").trim();
  if (m && th) return `${m} (${th})`;
  return m || (th ? `(${th})` : "");
}

export function formatGroupLabel(entry) {
  if (typeof entry === "string") return entry;
  if (Array.isArray(entry) && entry.length >= 2 && entry[1] && typeof entry[1] === "object") {
    const name = String(entry[0] || "group");
    const opts = entry[1];
    if (opts.fileRegex) return `${name} (${opts.fileRegex})`;
    if (opts.description) return `${name}: ${opts.description}`;
    return name;
  }
  return String(entry || "");
}

function _normalizeEffectivePermissions(raw, run = null) {
  if (!raw || typeof raw !== "object") return null;
  const source = String(raw.source || "default");
  const restricted = Boolean(raw.restricted);
  const enforced = Boolean(raw.enforced);
  const readOnly = Boolean(raw.read_only ?? raw.readOnly);
  const bypass = raw.bypass === null
    ? null
    : (raw.bypass === undefined ? (source === "unknown" ? null : false) : Boolean(raw.bypass));
  const worktreeMode = raw.worktree_mode || raw.worktreeMode || (
    run?.worktree
      ? (run.branch ? `worktree (${run.branch})` : "worktree")
      : (readOnly ? "no worktree (no edit)" : (run ? "no worktree" : ""))
  );
  return {
    harness: String(raw.harness || ""),
    source,
    restricted,
    enforced,
    read: raw.read !== undefined ? Boolean(raw.read) : true,
    edit: raw.edit !== undefined ? Boolean(raw.edit) : true,
    command: raw.command !== undefined ? Boolean(raw.command) : true,
    mcp: raw.mcp !== undefined ? Boolean(raw.mcp) : true,
    readOnly,
    unsupportedNoCommand: Boolean(raw.unsupported_no_command ?? raw.unsupportedNoCommand),
    bypass,
    bypassLabel: String(
      raw.bypass_label ?? raw.bypassLabel ?? (bypass === null ? "bypass: ?" : (bypass ? "bypass: on" : "bypass: off")),
    ),
    editFileRegex: String(raw.edit_file_regex ?? raw.editFileRegex ?? ""),
    groupNames: Array.isArray(raw.group_names ?? raw.groupNames) ? (raw.group_names ?? raw.groupNames) : [],
    groupLabels: Array.isArray(raw.group_labels ?? raw.groupLabels) ? (raw.group_labels ?? raw.groupLabels) : ["all defaults"],
    flags: Array.isArray(raw.flags) ? raw.flags : [],
    modeLabel: String(raw.mode_label ?? raw.modeLabel ?? "Unrestricted"),
    worktreeMode: String(worktreeMode || ""),
    tooltip: String(raw.tooltip || ""),
  };
}

export function computeEffectivePermissions(ctx, profile = null) {
  const prof = profile || ctx?.profile || null;
  const run = ctx?.run || null;
  const canonical = _normalizeEffectivePermissions(
    run?.effective_permissions || prof?.effective_permissions || ctx?.effective_permissions,
    run,
  );
  if (canonical) return canonical;
  const harness = String(ctx?.labels?.["team.harness"] || run?.harness || ctx?.harness || prof?.harness || "")
    .trim()
    .toLowerCase();
  const worktreeMode = run?.worktree
    ? (run.branch ? `worktree (${run.branch})` : "worktree")
    : (run ? "no worktree" : "");
  const modeLabel = "Unknown (hub has no permission data)";
  const tooltipParts = [
    `Mode: ${modeLabel}`,
    "Enforcement: unknown",
    "Groups (unknown): unknown",
    "Flags: unknown",
    "Bypass: ?",
  ];
  if (worktreeMode) tooltipParts.push(`Worktree: ${worktreeMode}`);
  return {
    harness,
    source: "unknown",
    restricted: false,
    enforced: false,
    read: null,
    edit: null,
    command: null,
    mcp: null,
    readOnly: false,
    unsupportedNoCommand: false,
    bypass: null,
    bypassLabel: "bypass: ?",
    editFileRegex: "",
    groupNames: [],
    groupLabels: ["unknown"],
    flags: [],
    modeLabel,
    worktreeMode,
    tooltip: tooltipParts.join(" | "),
  };
}

const ROLE_ABBREVS = {
  orchestrator: "Lead",
  implementer: "Impl",
  reviewer: "Rev",
  planner: "Plan",
  engineer: "Eng",
  developer: "Dev",
  architect: "Arch",
  specialist: "Spec",
  coordinator: "Coord",
  researcher: "Res",
  assistant: "Asst",
  verifier: "Ver",
  security: "Sec",
  quality: "QA",
};

export function shortRoleLabel(role, { compact = false } = {}) {
  const raw = String(role || "").trim();
  if (!raw) return "";
  let clean = raw
    .replace(/\s*\([^)]*\)/g, " ")
    .replace(/\s+(?:\u2014|\u2013|--|-|:)\s+.*$/, "")
    .replace(/\s+/g, " ")
    .trim();
  if (!clean) clean = raw;
  const maxLen = compact ? 10 : 12;
  if (compact || clean.length > maxLen) {
    clean = clean
      .split(/\s+/)
      .filter(Boolean)
      .map((word) => ROLE_ABBREVS[word.toLowerCase()] || word)
      .join(" ");
  }
  return clean.length > maxLen ? truncateText(clean, maxLen) : clean;
}

const DEAD_DELIVERY_ERR_RE = /\b(?:not_found|not found|no terminal|exited|finished)\b/i;

export function formatFailedDeliveryError(rawError, opts = {}) {
  const err = String(rawError || "").trim();
  if (!err) return "";
  const lower = err.toLowerCase();
  if (
    lower === "target terminal exited" ||
    lower === "undeliverable: recipient exited"
  ) {
    return "undeliverable: recipient exited";
  }
  if (DEAD_DELIVERY_ERR_RE.test(lower)) {
    return opts?.compact
      ? "undeliverable: recipient exited"
      : `undeliverable: recipient exited (${err})`;
  }
  return err;
}
