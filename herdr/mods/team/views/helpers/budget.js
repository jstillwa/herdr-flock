// Per-agent budget radar (turns, runtime, hops/max_hops; tokens/context/cost pending usage parsers).

import { checking, machines, notify } from "herdr";
import { requestHubRefresh, runOptimisticSend } from "../../client_optimistic.js";
import { isMachineOffline } from "./preflight.js";
import { isCanonicalTerminal, normalizeTerminalAddress } from "./queue.js";
import { parseTsMs, formatCompactRuntime, formatFullRuntime } from "./time.js";

export { formatCompactRuntime };

export const DEFAULT_BUDGET_THRESHOLDS = Object.freeze({
  turnsWarn: 20,
  turnsHigh: 40,
  runtimeWarnSec: 1800,
  runtimeHighSec: 3600,
  hopsWarnRatio: 0.75,
  hopsHighRatio: 1.0,
  contextWarnPct: 65,
  contextHighPct: 85,
});

export const HANDOFF_SUGGESTION_PROMPT =
  "Budget threshold reached: please record a concise progress update (files changed, verification status, next steps) via team beads comment or team complete --outcome review and conclude cleanly.";

function positiveIntOr(val, fallback) {
  const n = Number(val);
  return Number.isFinite(n) && n > 0 ? Math.floor(n) : fallback;
}

function positiveRatioOr(val, fallback) {
  const n = Number(val);
  return Number.isFinite(n) && n > 0 && n <= 1 ? n : fallback;
}

function positivePctOr(val, fallback) {
  const n = Number(val);
  return Number.isFinite(n) && n > 0 && n <= 100 ? n : fallback;
}

export function resolveBudgetThresholds(state = null, overrides = null) {
  const cfgBudget = state?.config?.budget && typeof state.config.budget === "object"
    ? state.config.budget
    : {};
  const ov = overrides && typeof overrides === "object" ? overrides : {};
  const turnsWarn = positiveIntOr(
    ov.turnsWarn ?? cfgBudget.turns_warn ?? cfgBudget.turnsWarn,
    DEFAULT_BUDGET_THRESHOLDS.turnsWarn,
  );
  const turnsHigh = Math.max(
    turnsWarn,
    positiveIntOr(
      ov.turnsHigh ?? cfgBudget.turns_high ?? cfgBudget.turnsHigh,
      DEFAULT_BUDGET_THRESHOLDS.turnsHigh,
    ),
  );
  const runtimeWarnSec = positiveIntOr(
    ov.runtimeWarnSec ?? cfgBudget.runtime_warn_sec ?? cfgBudget.runtimeWarnSec,
    DEFAULT_BUDGET_THRESHOLDS.runtimeWarnSec,
  );
  const runtimeHighSec = Math.max(
    runtimeWarnSec,
    positiveIntOr(
      ov.runtimeHighSec ?? cfgBudget.runtime_high_sec ?? cfgBudget.runtimeHighSec,
      DEFAULT_BUDGET_THRESHOLDS.runtimeHighSec,
    ),
  );
  const hopsWarnRatio = positiveRatioOr(
    ov.hopsWarnRatio ?? cfgBudget.hops_warn_ratio ?? cfgBudget.hopsWarnRatio,
    DEFAULT_BUDGET_THRESHOLDS.hopsWarnRatio,
  );
  const hopsHighRatio = Math.max(
    hopsWarnRatio,
    positiveRatioOr(
      ov.hopsHighRatio ?? cfgBudget.hops_high_ratio ?? cfgBudget.hopsHighRatio,
      DEFAULT_BUDGET_THRESHOLDS.hopsHighRatio,
    ),
  );
  const contextWarnPct = positivePctOr(
    ov.contextWarnPct ?? cfgBudget.context_warn_pct ?? cfgBudget.contextWarnPct,
    DEFAULT_BUDGET_THRESHOLDS.contextWarnPct,
  );
  const contextHighPct = Math.max(
    contextWarnPct,
    positivePctOr(
      ov.contextHighPct ?? cfgBudget.context_high_pct ?? cfgBudget.contextHighPct,
      DEFAULT_BUDGET_THRESHOLDS.contextHighPct,
    ),
  );
  return {
    turnsWarn,
    turnsHigh,
    runtimeWarnSec,
    runtimeHighSec,
    hopsWarnRatio,
    hopsHighRatio,
    contextWarnPct,
    contextHighPct,
  };
}

function finiteNonNeg(val) {
  if (typeof val === "number") return Number.isFinite(val) && val >= 0 ? val : null;
  if (typeof val !== "string" || val.trim() === "") return null;
  const n = Number(val);
  return Number.isFinite(n) && n >= 0 ? n : null;
}

function extractUsageMetrics(rawUsage) {
  const usage = rawUsage && typeof rawUsage === "object" && !Array.isArray(rawUsage) ? rawUsage : null;
  const tokens = finiteNonNeg(usage?.tokens);
  const newTokens = finiteNonNeg(usage?.new_tokens);
  const contextTokens = finiteNonNeg(usage?.context_tokens);
  const contextWindow = finiteNonNeg(usage?.context_window);
  const rawContextPct = finiteNonNeg(usage?.context_pct ?? usage?.contextPct);
  const contextPct = rawContextPct !== null ? Math.min(rawContextPct, 999) : null;
  const costUsd = finiteNonNeg(usage?.cost_usd ?? usage?.costUsd);
  const rawCompactions = finiteNonNeg(usage?.compactions);
  const compactions = rawCompactions !== null ? Math.floor(rawCompactions) : 0;
  const usageAvailable =
    tokens !== null ||
    newTokens !== null ||
    contextTokens !== null ||
    contextPct !== null ||
    costUsd !== null ||
    compactions > 0;
  return {
    tokens,
    newTokens,
    contextTokens,
    contextWindow,
    contextPct,
    costUsd,
    compactions,
    usageAvailable,
  };
}

function buildBudgetTooltip({
  turns,
  runtimeFullLabel,
  hasRun,
  hops,
  maxHops,
  usage,
  reasons,
  suggestionLabel,
}) {
  const { tokens, newTokens, contextTokens, contextWindow, contextPct, costUsd, compactions, usageAvailable } = usage;
  const usageSummaryParts = [];
  if (contextPct !== null) usageSummaryParts.push(`${Math.round(contextPct)}% ctx`);
  if (tokens !== null) usageSummaryParts.push(`${tokens} tok`);
  if (newTokens !== null && tokens === null) usageSummaryParts.push(`${newTokens} new tok`);
  if (contextTokens !== null && contextWindow !== null && contextWindow > 0) {
    usageSummaryParts.push(`${contextTokens}/${contextWindow} ctx tok`);
  } else if (contextTokens !== null) {
    usageSummaryParts.push(`${contextTokens} ctx tok`);
  }
  if (costUsd !== null) usageSummaryParts.push(`$${costUsd.toFixed(2)}`);
  if (compactions > 0) usageSummaryParts.push(`${compactions} ${compactions === 1 ? "compaction" : "compactions"}`);

  const tipParts = [
    `Turns: ${turns}`,
    `Runtime: ${runtimeFullLabel || "n/a"}`,
    `Hops: ${hasRun ? (maxHops && maxHops > 0 ? `${hops}/${maxHops}` : String(hops)) : "n/a"}`,
    usageAvailable
      ? `Usage: ${usageSummaryParts.join(", ")}`
      : "Tokens, context %, and cost: pending per-harness usage parsers",
  ];
  if (reasons.length > 0) {
    tipParts.push(`Threshold: ${reasons.join(", ")} (${suggestionLabel.toLowerCase()})`);
  }
  return `Budget radar \u2014 ${tipParts.join(" | ")}`;
}

function evaluateBudgetLevels({ turns, runtimeSec, runtimeLabel, hops, maxHops, contextPct, thresholds }) {
  const turnsLevel = turns >= thresholds.turnsHigh
    ? "high"
    : (turns >= thresholds.turnsWarn ? "warn" : "ok");
  const runtimeLevel = runtimeSec === null
    ? "ok"
    : (runtimeSec >= thresholds.runtimeHighSec
      ? "high"
      : (runtimeSec >= thresholds.runtimeWarnSec ? "warn" : "ok"));
  let hopsLevel = "ok";
  if (hops !== null && maxHops && maxHops > 0) {
    const ratio = hops / maxHops;
    if (ratio >= thresholds.hopsHighRatio) hopsLevel = "high";
    else if (ratio >= thresholds.hopsWarnRatio) hopsLevel = "warn";
  }
  const contextLevel = contextPct === null
    ? "ok"
    : (contextPct >= thresholds.contextHighPct
      ? "high"
      : (contextPct >= thresholds.contextWarnPct ? "warn" : "ok"));

  const level = (turnsLevel === "high" || runtimeLevel === "high" || hopsLevel === "high" || contextLevel === "high")
    ? "high"
    : ((turnsLevel === "warn" || runtimeLevel === "warn" || hopsLevel === "warn" || contextLevel === "warn") ? "warn" : "ok");

  const reasons = [];
  if (turnsLevel === "high") reasons.push(`${turns} turns (>= ${thresholds.turnsHigh})`);
  else if (turnsLevel === "warn") reasons.push(`${turns} turns (>= ${thresholds.turnsWarn})`);
  if (runtimeLevel === "high") reasons.push(`${runtimeLabel} runtime (>= ${formatCompactRuntime(thresholds.runtimeHighSec)})`);
  else if (runtimeLevel === "warn") reasons.push(`${runtimeLabel} runtime (>= ${formatCompactRuntime(thresholds.runtimeWarnSec)})`);
  if (hopsLevel === "high") reasons.push(`${hops}/${maxHops} hops (cap reached)`);
  else if (hopsLevel === "warn") reasons.push(`${hops}/${maxHops} hops (near cap)`);
  if (contextLevel === "high") reasons.push(`${Math.round(contextPct)}% context (>= ${thresholds.contextHighPct}%)`);
  else if (contextLevel === "warn") reasons.push(`${Math.round(contextPct)}% context (>= ${thresholds.contextWarnPct}%)`);

  const suggestCompact = turnsLevel !== "ok" || runtimeLevel === "warn" || contextLevel !== "ok";
  const suggestHandoff = hopsLevel !== "ok" || runtimeLevel !== "ok" || turnsLevel === "high";
  const primarySuggestion = level === "ok"
    ? null
    : (hopsLevel !== "ok"
      ? "handoff"
      : (contextLevel !== "ok"
        ? "compact"
        : ((runtimeLevel === "high" || turnsLevel === "high") ? "handoff" : "compact")));
  const suggestionLabel = primarySuggestion === "compact"
    ? "Suggest /compact"
    : (primarySuggestion === "handoff" ? "Suggest handoff" : "");
  const shortSuggestion = primarySuggestion === "compact"
    ? "/compact"
    : (primarySuggestion === "handoff" ? "handoff" : "");

  return {
    turnsLevel,
    runtimeLevel,
    hopsLevel,
    contextLevel,
    level,
    reasons,
    suggestCompact,
    suggestHandoff,
    primarySuggestion,
    suggestionLabel,
    shortSuggestion,
  };
}

export function computeAgentBudget(target, opts = {}) {
  const item = target && typeof target === "object" ? target : {};
  const run = item.run && typeof item.run === "object" ? item.run : null;
  const term = item.term && typeof item.term === "object" ? item.term : null;
  const nowMs = Number.isFinite(opts?.nowMs) ? opts.nowMs : Date.now();
  const thresholds = opts?.resolvedThresholds || resolveBudgetThresholds(opts?.state || null, opts?.thresholds || null);

  const rawTurn = item.turn ?? term?.turn ?? run?.last_turn ?? 0;
  const parsedTurn = Number(rawTurn);
  const turns = Number.isFinite(parsedTurn) && parsedTurn > 0 ? Math.floor(parsedTurn) : 0;

  const startedAt = String(
    item.startedAt || run?.started_at || term?.started_at || term?.created_at || "",
  ).trim();
  const isRunLive = Boolean(run && (run.status === "starting" || run.status === "running"));
  const endedAt = String(
    item.endedAt || (!isRunLive && run?.ended_at ? run.ended_at : ""),
  ).trim();

  let runtimeSec = null;
  if (startedAt) {
    const startMs = parseTsMs(startedAt);
    const endMs = endedAt ? parseTsMs(endedAt) : nowMs;
    if (Number.isFinite(startMs) && Number.isFinite(endMs)) {
      runtimeSec = Math.max(0, Math.floor((endMs - startMs) / 1000));
    }
  }
  const runtimeLabel = formatCompactRuntime(runtimeSec);
  const runtimeFullLabel = formatFullRuntime(runtimeSec);

  const hasRun = Boolean(run);
  const hops = hasRun ? Math.max(0, Math.floor(Number(run.hops) || 0)) : null;
  const rawMaxHops = hasRun ? run.max_hops : null;
  const maxHops = rawMaxHops !== undefined && rawMaxHops !== null && rawMaxHops !== ""
    ? Math.max(0, Math.floor(Number(rawMaxHops) || 0))
    : null;
  const hopsLabel = !hasRun
    ? ""
    : (maxHops && maxHops > 0 ? `${hops}/${maxHops}` : (hops > 0 ? String(hops) : ""));

  const usage = extractUsageMetrics(item?.usage ?? run?.usage ?? null);
  const evaluation = evaluateBudgetLevels({
    turns,
    runtimeSec,
    runtimeLabel,
    hops,
    maxHops,
    contextPct: usage.contextPct,
    thresholds,
  });

  const compactParts = [];
  if (turns > 0 || hasRun || runtimeSec !== null) compactParts.push(`${turns}t`);
  if (runtimeLabel) compactParts.push(runtimeLabel);
  if (hopsLabel) compactParts.push(`${hopsLabel}h`);
  if (usage.contextPct !== null) compactParts.push(`${Math.round(usage.contextPct)}%`);
  const compactText = compactParts.join(" \u00b7 ");

  const hasData = turns > 0 || runtimeSec !== null || hasRun || usage.usageAvailable;
  const tooltip = buildBudgetTooltip({
    turns,
    runtimeFullLabel,
    hasRun,
    hops,
    maxHops,
    usage,
    reasons: evaluation.reasons,
    suggestionLabel: evaluation.suggestionLabel,
  });

  return {
    turns,
    startedAt,
    endedAt,
    runtimeSec,
    runtimeLabel,
    runtimeFullLabel,
    hasRun,
    hops,
    maxHops,
    hopsLabel,
    ...usage,
    thresholds,
    ...evaluation,
    compactText,
    hasData,
    tooltip,
  };
}

export function budgetToneColor(t, level) {
  if (level === "high") return t.blocked;
  if (level === "warn") return t.working;
  return t.dim || t.muted;
}

export function sendBudgetSuggestion(view, cx, state, target, kind, opts = {}) {
  if (checking() || !view?.client) return false;
  const addr = String(target?.address || "").trim();
  const targetName = String(target?.displayName || addr || "agent").trim();
  const machine = String(target?.machine || "").trim();
  const onResult = typeof opts?.onResult === "function" ? opts.onResult : null;

  if (!addr) {
    onResult?.({ ok: false, error: "No target terminal selected" });
    return false;
  }
  if (!state?.hubOnline) {
    onResult?.({ ok: false, error: "team-hub is offline -- wait for reconnect before sending" });
    return false;
  }
  if (machine && isMachineOffline(machine, machines())) {
    onResult?.({ ok: false, error: `Machine ${machine} is offline` });
    return false;
  }

  const isCompact = kind === "compact";
  const body = isCompact ? "/compact" : HANDOFF_SUGGESTION_PROMPT;
  const beadId = String(target?.beadId || target?.run?.bead_id || "").trim();
  const runId = String(target?.run?.id || target?.runId || "").trim();
  let canonicalAddr = String(target?.canonicalAddress || "").trim();
  if (!canonicalAddr && isCanonicalTerminal(target?.run?.terminal)) {
    canonicalAddr = String(target.run.terminal).trim();
  }
  if (!canonicalAddr) {
    const idCtx = state?.identityContext || view.client?.state?.identityContext;
    if (idCtx) {
      const norm = normalizeTerminalAddress(addr, idCtx);
      if (norm?.ok && norm.canonical) canonicalAddr = norm.canonical;
    }
  }
  const toAddr = canonicalAddr || addr;
  const args = [
    "send",
    addr,
    body,
    "--mode",
    "send",
    "--kind",
    "request",
    "--from",
    "human",
    "--json",
  ];
  if (beadId) args.push("--bead", beadId);
  if (runId) args.push("--run", runId);

  return runOptimisticSend(view, cx, {
    toAddr,
    toAgent: String(target?.agentSlug || target?.run?.agent || ""),
    project: String(target?.project || ""),
    kind: "request",
    mode: "send",
    beadId,
    runId,
    body,
    detachOnBgHost: Boolean(opts?.detachOnBgHost),
    onOptimisticApplied: () => {
      if (typeof opts?.onStart === "function") opts.onStart();
    },
    mutate: async () => {
      const res = await view.client.runTeamCli(args);
      if (!res?.ok) {
        throw new Error(res?.error || `Failed to send ${isCompact ? "/compact" : "handoff request"}`);
      }
      return res;
    },
    onSuccess: async ({ result, sleepOpts, asyncCx }) => {
      const queued = Boolean(result.data?.queued);
      const statusText = isCompact
        ? (queued
          ? `Queued /compact for ${targetName} (delivers when idle)`
          : `Sent /compact to ${targetName}`)
        : (queued
          ? `Queued handoff request for ${targetName} (delivers when idle)`
          : `Requested handoff from ${targetName}`);
      onResult?.({ ok: true, queued, status: statusText }, asyncCx);
      notify({ title: targetName, body: statusText, level: "success" });
      if (typeof opts?.onFinally === "function") opts.onFinally(asyncCx);
      requestHubRefresh(view);
    },
    onRollback: (_err, errMsg) => {
      onResult?.({ ok: false, error: errMsg });
      if (typeof opts?.onFinally === "function") opts.onFinally();
    },
    notifyOnError: (errMsg) => ({
      title: `Budget action failed (${targetName})`,
      body: errMsg,
      level: "error",
    }),
  });
}
