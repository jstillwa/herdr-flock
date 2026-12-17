// Inline evidence loaders (terminal tail, review diff) and compact item summary helpers.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking, terminals } from "herdr";
import { makeSleepOpts, runHc } from "../../client_transport.js";
import {
  formatFailedDeliveryError,
  truncateText,
  getIdentityContext,
  isCanonicalTerminal,
  machineDisplayLabel,
  parseCanonicalTerminal,
  routeForCanonicalTerminal,
} from "../helpers.js";
import { scheduleLoadReviewDiff } from "./bead_alerts.js";
import { renderCopyBtn, renderCopyableErrorBanner } from "../ui.js";

function findLiveTerminalByRawAddr(rawAddr, state, termsLookup) {
  const clean = String(rawAddr || "").trim();
  if (!clean) return null;
  const idCtx = getIdentityContext(state);
  const allTerms = termsLookup != null ? termsLookup : (terminals() || []);
  if (isCanonicalTerminal(clean)) {
    const route = idCtx ? routeForCanonicalTerminal(clean, idCtx, allTerms) : null;
    if (!route?.ok || !route.term || route.term.state === "finished") return null;
    const term = route.term;
    const mach = machineDisplayLabel(route.machine, idCtx) || route.machine || "";
    return {
      live: true,
      uiAddress: route.uiAddress,
      canonical: clean,
      term,
      displayName: String(term.name || term.labels?.["team.agent"] || route.uiAddress).trim(),
      termAgent: String(term.labels?.["team.agent"] || "").trim(),
      machine: mach,
      status: String(term.status || "live").trim().toLowerCase(),
    };
  }
  const iter = allTerms instanceof Map ? allTerms.values() : (Array.isArray(allTerms) ? allTerms : []);
  let matched = null;
  for (const term of iter) {
    if (!term || term.state === "finished") continue;
    const addr = String(term.address || "").trim();
    if (addr === clean) {
      matched = term;
      break;
    }
  }
  if (!matched) return null;
  const slashIdx = clean.indexOf("/");
  const mach = slashIdx > 0 ? clean.slice(0, slashIdx) : "local";
  return {
    live: true,
    uiAddress: String(matched.address || clean).trim(),
    canonical: "",
    term: matched,
    displayName: String(matched.name || matched.labels?.["team.agent"] || clean).trim(),
    termAgent: String(matched.labels?.["team.agent"] || "").trim(),
    machine: mach,
    status: String(matched.status || "live").trim().toLowerCase(),
  };
}

export function resolveQuestionTerminalContext(q, state, ctx = null) {
  if (!q) {
    return { live: false, uiAddress: "", displayName: "", termAgent: "", machine: "", status: "", isFallbackLead: false, hasTerminal: false };
  }
  const termsLookup = ctx?.termsByCanonical || ctx?.termsLookup || ctx?.allTerms || null;
  const primary = String(q.terminal || "").trim();
  const leadAddr = String(q.lead_addr || "").trim();
  const latestRun = q.bead_id && ctx?.latestRunsByBead ? ctx.latestRunsByBead[q.bead_id] : null;
  const runTerm = String(latestRun?.terminal || "").trim();

  const candidates = [];
  if (primary) candidates.push({ addr: primary, isFallbackLead: false });
  if (leadAddr && leadAddr !== primary) candidates.push({ addr: leadAddr, isFallbackLead: true });
  if (runTerm && runTerm !== primary && runTerm !== leadAddr) candidates.push({ addr: runTerm, isFallbackLead: false });

  for (const cand of candidates) {
    const resolved = findLiveTerminalByRawAddr(cand.addr, state, termsLookup);
    if (resolved) {
      return { ...resolved, isFallbackLead: cand.isFallbackLead, hasTerminal: true };
    }
  }

  let machine = "";
  const idCtx = getIdentityContext(state);
  const rawMachSource = primary || leadAddr || "";
  if (isCanonicalTerminal(rawMachSource)) {
    const [mach] = parseCanonicalTerminal(rawMachSource);
    machine = machineDisplayLabel(mach, idCtx) || mach || "";
  } else if (rawMachSource.includes("/")) {
    machine = rawMachSource.split("/")[0];
  }
  return {
    live: false,
    uiAddress: "",
    canonical: isCanonicalTerminal(primary) ? primary : "",
    displayName: "",
    termAgent: "",
    machine,
    status: primary || leadAddr ? "exited" : "",
    isFallbackLead: false,
    hasTerminal: Boolean(primary || leadAddr),
  };
}

export function resolveTerminalReadTarget(item, state, termsLookup = null, ctx = null) {
  if (!item) return "";
  if (item.kind === "prompt" && item.promptItem?.address) {
    return item.promptItem.address;
  }
  if ((item.kind === "stalled_run" || item.kind === "stalled_agent_queue") && item.run?.terminal) {
    const raw = String(item.run.terminal).trim();
    if (!raw) return "";
    if (!isCanonicalTerminal(raw)) return raw;
    const idCtx = getIdentityContext(state);
    const allTerms = termsLookup != null ? termsLookup : (terminals() || []);
    const route = idCtx ? routeForCanonicalTerminal(raw, idCtx, allTerms) : null;
    return route?.ok ? route.uiAddress : "";
  }
  if (item.kind === "question" && item.question) {
    const qCtx = resolveQuestionTerminalContext(item.question, state, {
      ...(ctx || {}),
      termsLookup: termsLookup != null ? termsLookup : (ctx?.termsByCanonical || ctx?.termsLookup || ctx?.allTerms || null),
    });
    return qCtx.live ? qCtx.uiAddress : "";
  }
  if (item.kind === "review_bead" && item.run?.terminal) {
    const resolved = findLiveTerminalByRawAddr(item.run.terminal, state, termsLookup);
    return resolved?.uiAddress || "";
  }
  if (item.kind === "needs_you_bead" && item.beadId) {
    const assigned = ctx?.assignmentsByBead?.[item.beadId] || null;
    const run = item.run || ctx?.latestRunsByBead?.[item.beadId] || null;
    for (const raw of [assigned?.terminal, run?.terminal]) {
      const resolved = findLiveTerminalByRawAddr(raw, state, termsLookup);
      if (resolved?.uiAddress) return resolved.uiAddress;
    }
    return "";
  }
  if (item.kind === "failed_message" && item.message) {
    for (const raw of [item.message.to_addr, item.message.from_addr]) {
      const resolved = findLiveTerminalByRawAddr(raw, state, termsLookup);
      if (resolved?.uiAddress) return resolved.uiAddress;
    }
    return "";
  }
  return "";
}

export function scheduleLoadItemEvidence(view, cx, item, state, { force = false, termsLookup = null, data = null } = {}) {
  if (checking() || !item?.key) return;
  const ib = view.inbox;
  if (!ib.evidenceByKey) ib.evidenceByKey = {};

  if (item.kind === "review_bead" && item.bead && item.run?.worktree) {
    const wantHunks = Boolean(ib.expandedDiffBeadIds?.has?.(item.bead.id));
    scheduleLoadReviewDiff(view, cx, item.bead, item.run, wantHunks);
    return;
  }

  const effTerms = termsLookup != null ? termsLookup : (data?.termsByCanonical || data?.termsLookup || data?.allTerms || null);
  const readAddr = resolveTerminalReadTarget(item, state, effTerms, data);
  if (!readAddr) return;
  const entry = ib.evidenceByKey[item.key] || {};
  const now = Date.now();
  if (entry.loading || (!force && entry.fetchedAt && now - entry.fetchedAt < 15000)) return;
  const seq = (entry.seq || 0) + 1;
  ib.evidenceByKey[item.key] = { ...entry, loading: true, seq };
  if (!cx || typeof cx.spawn !== "function") return;

  cx.spawn(async (asyncCx) => {
    try {
      const res = await runHc(["read", readAddr], makeSleepOpts(asyncCx));
      const raw = typeof res === "string"
        ? res
        : (res?.code === undefined || res.code === 0 ? String(res?.stdout ?? "") : "");
      const lines = raw
        .split(/\r?\n/)
        .map((l) => l.trimEnd())
        .filter((l) => l.trim().length > 0);
      const tailLines = lines.slice(-12);
      if (ib.evidenceByKey[item.key]?.seq === seq) {
        ib.evidenceByKey[item.key] = {
          ...ib.evidenceByKey[item.key],
          loading: false,
          tailLines,
          fetchedAt: Date.now(),
          error: res && typeof res === "object" && res.code && res.code !== 0
            ? (res.stderr || `hc read exited ${res.code}`).trim()
            : "",
        };
      }
    } catch (e) {
      if (ib.evidenceByKey[item.key]?.seq === seq) {
        ib.evidenceByKey[item.key] = {
          ...ib.evidenceByKey[item.key],
          loading: false,
          error: String(e?.message || e),
          fetchedAt: Date.now(),
        };
      }
    } finally {
      asyncCx.notify();
    }
  });
}

export function renderTerminalTailEvidence(t, item, ib, view = null) {
  if (!item?.key) return null;
  const ev = ib?.evidenceByKey?.[item.key];
  if (!ev) return null;
  if (!ev.loading && !ev.error && (!Array.isArray(ev.tailLines) || ev.tailLines.length === 0)) return null;
  const tailText = Array.isArray(ev.tailLines) ? ev.tailLines.join("\n") : "";
  const copyView = view || (ib ? { inbox: ib } : null);
  return v_flex()
    .id(`inbox-evidence-tail-${item.key}`)
    .p(7)
    .gap(2)
    .rounded(6)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .justify_between()
        .child(
          div()
            .text_size(9.5)
            .font_semibold()
            .text_color(t.dim)
            .child(ev.loading ? "TERMINAL EVIDENCE (reading...)" : "TERMINAL EVIDENCE (last lines)"),
        )
        .when(Boolean(tailText), (el) =>
          el.child(
            renderCopyBtn(t, copyView, `inbox-evidence-copy-${item.key}`, tailText, {
              tooltip: "Copy terminal output tail to clipboard",
            }),
          ),
        ),
    )
    .when(Boolean(ev.error), (el) =>
      el.child(
        renderCopyableErrorBanner(t, copyView, `inbox-evidence-err-${item.key}`, ev.error, {
          compact: true,
          copyId: `inbox-evidence-copy-err-${item.key}`,
          tooltip: "Copy terminal read error to clipboard",
        }),
      ),
    )
    .children(
      (ev.tailLines || []).map((line, li) =>
        div()
          .id(`inbox-evidence-tail-${item.key}-l-${li}`)
          .text_size(10)
          .text_color(t.muted)
          .truncate()
          .child(line),
      ),
    );
}

export function kindBadgeMeta(t, item) {
  if (!item) return { label: "ITEM", color: t.muted };
  if (item.kind === "prompt") {
    const k = item.promptItem?.prompt?.kind;
    if (item.promptItem?.oscStatus === "error" || k === "error") return { label: "ERROR", color: t.blocked };
    if (k === "question") return { label: "QUESTION", color: t.accent };
    if (k === "permission" || k === "approval") return { label: "PERMISSION", color: t.working };
    return { label: "BLOCKED", color: t.blocked };
  }
  if (item.kind === "question") return { label: "QUESTION", color: t.blocked };
  if (item.kind === "webhook") return { label: "WEBHOOK", color: t.working };
  if (item.kind === "launch_failure" || item.kind === "stalled_run" || item.kind === "chain_escalation") return { label: "BROKEN", color: t.blocked };
  if (item.kind === "stalled_agent_queue") return { label: "STALLED", color: t.blocked };
  if (item.kind === "copilot_triage") return { label: "TRIAGE", color: t.blocked };
  if (item.kind === "copilot_rule") return { label: "RULE", color: t.accent };
  if (item.kind === "copilot_memory_upkeep") return { label: "MEMORY UPKEEP", color: t.accent };
  if (item.kind === "copilot_repo_knowledge") return { label: "KNOWLEDGE", color: t.accent };
  if (item.kind === "failed_message") return { label: "FAILED MSG", color: t.blocked };
  if (item.kind === "needs_you_bead") return { label: item.isFailed ? "BROKEN" : "NEEDS HUMAN", color: t.blocked };
  if (item.kind === "review_bead") return { label: "REVIEW", color: t.done };
  return { label: "ITEM", color: t.muted };
}

export function itemActorLabel(item, state, assignmentsByBead = null) {
  if (!item) return "";
  if (item.kind === "prompt") return item.promptItem?.displayName || item.promptItem?.address || "Agent";
  if (item.kind === "question") return item.question?.agent || item.beadId || "Question";
  if (item.kind === "webhook") return item.event?.webhook_name || item.event?.webhook_slug || "Webhook";
  if (item.kind === "launch_failure") return item.launchFailure?.agent || item.beadId || "Agent";
  if (item.kind === "stalled_run" || item.kind === "stalled_agent_queue") return item.run?.agent || item.beadId || "Worker";
  if (item.kind === "failed_message") return item.message?.to_agent || item.message?.to_addr || "Delivery";
  if (item.kind === "chain_escalation") return item.chainRun?.chain_name || item.beadId || "Chain";
  if (item.kind === "copilot_triage" || item.kind === "copilot_rule" || item.kind === "copilot_memory_upkeep" || item.kind === "copilot_repo_knowledge") {
    return item.proposal?.agent || item.beadId || "Shepherd";
  }
  if (item.kind === "review_bead" || item.kind === "needs_you_bead") {
    const assigned = item.beadId && assignmentsByBead ? assignmentsByBead[item.beadId] : null;
    if (assigned?.owner && item.beadId) return `${item.beadId} (${assigned.owner})`;
    return item.beadId || item.run?.agent || "Bead";
  }
  return item.beadId || state?.config?.default_machine || "item";
}

export function itemLabelSummary(item) {
  if (!item) return "item";
  if (item.beadId) return item.beadId;
  if (item.kind === "prompt") return item.promptItem?.displayName || item.promptItem?.address || "prompt";
  if (item.kind === "webhook") return item.event?.webhook_name || item.event?.webhook_slug || "webhook";
  if (item.kind === "chain_escalation") return item.chainRun?.chain_name || item.chainRun?.id || "chain";
  if (item.kind === "copilot_triage" || item.kind === "copilot_rule" || item.kind === "copilot_memory_upkeep" || item.kind === "copilot_repo_knowledge") {
    return item.proposal?.title || item.proposal?.id || "proposal";
  }
  if (item.kind === "stalled_agent_queue") {
    return item.run?.agent ? `${item.run.agent} (${item.summary || "stalled"})` : (item.summary || "stalled");
  }
  if (item.kind === "question") return item.question?.id || "question";
  return item.id || "item";
}

export function itemMachineLabel(item, state, assignmentsByBead = null) {
  const idCtx = getIdentityContext(state);
  if (item.kind === "prompt") return item.promptItem?.machine || "local";
  if (item.kind === "question") {
    const rawTerm = String(item.question?.terminal || item.question?.lead_addr || "").trim();
    if (isCanonicalTerminal(rawTerm)) {
      const [mach] = parseCanonicalTerminal(rawTerm);
      return machineDisplayLabel(mach, idCtx) || mach || "";
    }
    if (rawTerm.includes("/")) return rawTerm.split("/")[0];
  }
  const assigned = item.beadId && assignmentsByBead ? assignmentsByBead[item.beadId] : null;
  if (assigned?.identity_state === "unresolved") return "unresolved";
  const rawMach = item.run?.machine || assigned?.machine || item.launchFailure?.machine || "";
  if (!rawMach) return "";
  return machineDisplayLabel(rawMach, idCtx) || rawMach;
}

export function itemInlinePreview(item, ib) {
  if (!item) return "";
  const ev = ib?.evidenceByKey?.[item.key];
  if (item.kind === "prompt") {
    const p = item.promptItem?.prompt;
    if (Array.isArray(p?.options) && p.options.length > 0) {
      const opts = p.options.slice(0, 3).map((o, i) => `${i + 1} ${o}${i === p.recommendedIdx ? "*" : ""}`);
      return truncateText(opts.join("  "), 72);
    }
    if (ev?.tailLines?.length) {
      return truncateText(ev.tailLines[ev.tailLines.length - 1], 72);
    }
    return truncateText(p?.promptText || "Waiting for input", 72);
  }
  if (item.kind === "question") {
    const q = item.question || {};
    if (Array.isArray(q.options) && q.options.length > 0) {
      const opts = q.options.slice(0, 3).map((o, i) => `${i + 1} ${o}${q.recommended === i ? "*" : ""}`);
      return truncateText(`${q.question} | ${opts.join("  ")}`, 78);
    }
    return truncateText(q.question || "", 72);
  }
  if (item.kind === "webhook") {
    return truncateText(item.event?.rendered_prompt || item.event?.event_type || item.event?.payload_preview || "", 72);
  }
  if (item.kind === "review_bead") {
    const dc = ev?.diffCounts;
    const stat = dc ? `+${dc.insertions} -${dc.deletions}` : "";
    return truncateText([stat, item.bead?.title || ""].filter(Boolean).join(" | "), 72);
  }
  if (item.kind === "launch_failure") {
    const code = item.launchFailure?.exitCode;
    const prefix = code !== null && code !== undefined ? `exit ${code}` : "exited";
    return truncateText(`${prefix}: ${item.launchFailure?.summary || ""}`, 72);
  }
  if (item.kind === "stalled_agent_queue") {
    return truncateText(`${item.summary || "messages waiting"} | ${item.stallDetail || "Stalled: model API errors"}`, 72);
  }
  if (item.kind === "stalled_run") {
    if (ev?.tailLines?.length) {
      return truncateText(`${item.run?.status}: ${ev.tailLines[ev.tailLines.length - 1]}`, 72);
    }
    return truncateText(`${item.run?.status || "stalled"} | ${item.bead?.title || item.run?.id || ""}`, 72);
  }
  if (item.kind === "failed_message") {
    const formatted = formatFailedDeliveryError(item.message?.last_error, { compact: true });
    if (formatted === "undeliverable: recipient exited") return formatted;
    return truncateText(formatted || item.message?.body || "", 72);
  }
  if (item.kind === "chain_escalation") {
    return truncateText(item.chainRun?.error || `${item.chainRun?.status}: ${item.chainRun?.current_step_id || ""}`, 72);
  }
  if (item.kind === "copilot_triage") {
    return truncateText(`${item.proposal?.recommended_action || "triage"}: ${item.proposal?.summary || ""}`, 72);
  }
  if (item.kind === "copilot_rule" || item.kind === "copilot_memory_upkeep") {
    return truncateText(item.proposal?.summary || item.proposal?.title || "", 72);
  }
  if (item.kind === "copilot_repo_knowledge") {
    return truncateText(item.proposal?.payload?.path || item.proposal?.summary || item.proposal?.title || "", 72);
  }
  return truncateText(item.bead?.title || "", 72);
}
