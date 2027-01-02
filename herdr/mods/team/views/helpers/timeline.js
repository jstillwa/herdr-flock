// Pure per-bead thread and handoff-in-flight helpers built on run_events.

import { indexBy } from "./cards.js";
import { formatShortTime, truncateText } from "./status.js";
import {
  HUMAN_SENTINEL,
  getIdentityContext,
  isCanonicalTerminal,
  normalizeTerminalAddress,
} from "./queue.js";
import { parseTsMs } from "./time.js";
import { payloadOf, mergeRunEvents } from "./run_events.js";

const BLOCKED_OSC = new Set(["blocked", "error"]);
const BLOCKED_RUN_STATUSES = new Set(["launch_stalled", "exited_unreported"]);
const RECENT_HANDOFF_MS = 30 * 60 * 1000;

function cmpAscii(a, b) {
  const sa = String(a || "");
  const sb = String(b || "");
  return sa < sb ? -1 : (sa > sb ? 1 : 0);
}

function buildActorResolver(state) {
  const idCtx = getIdentityContext(state);
  const normCache = new Map();
  const normCanon = (rawAddr) => {
    const addr = String(rawAddr || "").trim();
    if (!addr || !idCtx) return "";
    if (isCanonicalTerminal(addr)) return addr;
    if (normCache.has(addr)) return normCache.get(addr);
    const norm = normalizeTerminalAddress(addr, idCtx);
    const canon = norm.ok && norm.canonical ? norm.canonical : "";
    normCache.set(addr, canon);
    return canon;
  };
  const runs = state?.runs || [];
  const runsById = indexBy(runs, (r) => r.id);
  const runsByTerm = new Map();
  for (let i = 0; i < runs.length; i += 1) {
    const r = runs[i];
    const term = String(r?.terminal || "").trim();
    if (!term) continue;
    const key = normCanon(term) || term;
    const prev = runsByTerm.get(key);
    if (!prev || String(r.started_at || "") > String(prev.started_at || "")) {
      runsByTerm.set(key, r);
    }
  }
  const messagesById = indexBy(state?.messages || [], (m) => m.id);
  const profilesBySlug = indexBy(state?.agentProfiles || [], (p) => p.slug);

  const normalizeKey = (rawAddr) => {
    const addr = String(rawAddr || "").trim();
    if (!addr) return "";
    if (addr === HUMAN_SENTINEL) return HUMAN_SENTINEL;
    if (addr.startsWith("service:")) return addr;
    return normCanon(addr) || addr;
  };

  const resolveLabel = (rawAddr, fallbackSlug = "") => {
    const addr = String(rawAddr || "").trim();
    if (!addr && fallbackSlug) {
      return profilesBySlug[fallbackSlug]?.display_name || fallbackSlug;
    }
    if (!addr) return "system";
    if (addr === HUMAN_SENTINEL) return "You";
    if (addr.startsWith("service:")) return addr.slice("service:".length) || "service";
    const normKey = normalizeKey(addr);
    const run = runsByTerm.get(normKey) || runsByTerm.get(addr);
    const slug = fallbackSlug || run?.agent || "";
    if (slug) {
      return profilesBySlug[slug]?.display_name || slug;
    }
    const slash = addr.indexOf("/");
    return slash >= 0 ? addr.slice(slash + 1) : addr;
  };

  return { idCtx, runsById, runsByTerm, messagesById, profilesBySlug, normalizeKey, resolveLabel };
}

function resolveMessageSubEventMeta(subEvent, msgKind, fromActor, toActor, statusLabel) {
  switch (subEvent) {
    case "posted": {
      const badge = msgKind === "dispatch" ? "Dispatch" : (msgKind === "report" ? "Report" : "Message");
      return { badge, summary: `${fromActor} -> ${toActor} (${msgKind}, ${statusLabel})` };
    }
    case "delivered": {
      const badge = msgKind === "dispatch" ? "Dispatch ack" : (msgKind === "report" ? "Report delivered" : "Delivered");
      return { badge, summary: `Delivered ${msgKind} to ${toActor}` };
    }
    case "failed":
      return { badge: "Delivery failed", summary: `Failed ${msgKind} to ${toActor}` };
    case "requeued":
      return { badge: "Requeued", summary: `Requeued ${msgKind} for ${toActor}` };
    case "claimed":
      return { badge: "Claiming", summary: `Claiming: ${fromActor} -> ${toActor}` };
    default:
      return { badge: `Msg ${subEvent}`, summary: `Msg ${subEvent}: ${fromActor} -> ${toActor}` };
  }
}

function formatRunEventThreadEntry(ev, resolver) {
  const p = payloadOf(ev);
  const run = ev.run_id ? resolver.runsById[ev.run_id] || null : null;
  const kind = String(ev.kind || "");
  const beadId = String(ev.bead_id || p.bead_id || run?.bead_id || "").trim();
  const agentSlug = String(ev.agent || p.agent || run?.agent || "").trim();
  const terminal = String(ev.terminal || p.terminal || run?.terminal || "").trim();
  const actor = resolver.resolveLabel(terminal, agentSlug);
  const ts = String(ev.ts || "");

  if (kind === "run.status") {
    const fromSt = p.from_status || "new";
    const toSt = String(p.to_status || "unknown");
    const isBlocked = BLOCKED_RUN_STATUSES.has(toSt);
    const tone = isBlocked ? "blocked" : (toSt === "completed" ? "done" : (toSt === "running" ? "working" : "muted"));
    return {
      id: `ev-${ev.id}`,
      ts,
      tsMs: parseTsMs(ts),
      kind,
      category: isBlocked ? "blocked" : "lifecycle",
      badge: toSt === "completed" ? "Completed" : (isBlocked ? "Run alert" : "Run status"),
      actor,
      target: "",
      summary: `${actor}: ${fromSt} -> ${toSt}`,
      detail: p.exit_code !== undefined && p.exit_code !== null ? `exit_code=${p.exit_code}` : "",
      tone,
      runId: ev.run_id || "",
      beadId,
      terminal,
    };
  }

  if (kind === "run.osc_status") {
    const fromOsc = p.from_osc_status || "idle";
    const toOsc = String(p.to_osc_status || "idle");
    const isBlocked = BLOCKED_OSC.has(toOsc);
    const turnStr = p.turn !== undefined && p.turn !== null ? ` (turn ${p.turn})` : "";
    return {
      id: `ev-${ev.id}`,
      ts,
      tsMs: parseTsMs(ts),
      kind,
      category: isBlocked ? "blocked" : "lifecycle",
      badge: isBlocked ? "Blocked" : "Activity",
      actor,
      target: "",
      summary: `${actor}: ${fromOsc} -> ${toOsc}${turnStr}`,
      detail: "",
      tone: isBlocked ? "blocked" : (toOsc === "working" ? "working" : (toOsc === "done" ? "done" : "muted")),
      runId: ev.run_id || "",
      beadId,
      terminal,
    };
  }

  if (kind === "watchdog.notice") {
    const nk = String(p.notice_kind || "notice");
    const turnStr = p.turn !== undefined && p.turn !== null ? ` at turn ${p.turn}` : "";
    return {
      id: `ev-${ev.id}`,
      ts,
      tsMs: parseTsMs(ts),
      kind,
      category: "blocked",
      badge: `Watchdog (${nk})`,
      actor,
      target: resolver.resolveLabel(run?.lead_addr || ""),
      summary: `Watchdog ${nk} notice for ${actor}${turnStr}`,
      detail: p.exit_code !== undefined && p.exit_code !== null ? `exit_code=${p.exit_code}` : "",
      tone: "blocked",
      runId: ev.run_id || "",
      beadId,
      terminal,
    };
  }

  if (kind.startsWith("message.")) {
    const msgId = String(p.message_id || "");
    const msg = msgId ? resolver.messagesById[msgId] || null : null;
    const msgKind = String(p.kind || msg?.kind || "note");
    const fromAddr = String(p.from_addr || msg?.from_addr || "");
    const toAddr = String(p.to_addr || msg?.to_addr || "");
    const fromActor = resolver.resolveLabel(fromAddr, msg?.from_agent || "");
    const toActor = resolver.resolveLabel(toAddr, msg?.to_agent || "");
    const bodyPreview = msg?.body ? truncateText(String(msg.body).replace(/\s+/g, " ").trim(), 160) : "";
    const subEvent = kind.slice("message.".length);
    const category = subEvent === "failed"
      ? "blocked"
      : (msgKind === "dispatch" ? "dispatch" : (msgKind === "report" ? "report" : "message"));

    const { badge, summary } = resolveMessageSubEventMeta(subEvent, msgKind, fromActor, toActor, p.status || msg?.status || "queued");

    const detailParts = [];
    if (p.last_error || msg?.last_error) detailParts.push(`Error: ${p.last_error || msg?.last_error}`);
    if (bodyPreview) detailParts.push(bodyPreview);
    const tone = subEvent === "failed"
      ? "blocked"
      : (subEvent === "delivered" ? "done" : (msgKind === "dispatch" ? "accent" : "working"));

    return {
      id: `ev-${ev.id}`,
      ts,
      tsMs: parseTsMs(ts),
      kind,
      category,
      badge,
      actor: fromActor,
      target: toActor,
      summary,
      detail: detailParts.join(" | "),
      tone,
      runId: ev.run_id || msg?.run_id || "",
      beadId: beadId || String(msg?.bead_id || ""),
      terminal: toAddr || terminal,
      messageId: msgId,
    };
  }

  if (kind === "handoff.created") {
    const outcome = String(p.outcome || "review");
    const files = Array.isArray(p.files) ? p.files : [];
    const verOk = Boolean(p.verification_passed);
    const detailParts = [];
    if (files.length > 0) detailParts.push(`Files: ${files.join(", ")}`);
    if (p.verification_cmd) {
      detailParts.push(`Verify (${verOk ? "pass" : `exit ${p.verification_exit_code ?? "?"}`}): ${p.verification_cmd}`);
    }
    if (p.next) detailParts.push(`Next: ${p.next}`);
    return {
      id: `ev-${ev.id}`,
      ts,
      tsMs: parseTsMs(ts),
      kind,
      category: "handoff",
      badge: `Handoff (${outcome})`,
      actor,
      target: resolver.resolveLabel(run?.lead_addr || ""),
      summary: `${actor} submitted handoff (${outcome})`,
      detail: detailParts.join(" | "),
      tone: outcome === "done" && verOk ? "done" : "accent",
      runId: ev.run_id || "",
      beadId,
      terminal,
      handoffId: String(p.handoff_id || ""),
    };
  }

  return {
    id: `ev-${ev.id}`,
    ts,
    tsMs: parseTsMs(ts),
    kind,
    category: "lifecycle",
    badge: kind || "Event",
    actor,
    target: "",
    summary: `${kind} (${actor})`,
    detail: Object.keys(p).length ? JSON.stringify(p) : "",
    tone: "muted",
    runId: ev.run_id || "",
    beadId,
    terminal,
  };
}

function matchesThreadCategory(item, category) {
  if (!category || category === "all") return true;
  if (category === "messages") {
    return item.category === "dispatch" || item.category === "report" || item.category === "message";
  }
  if (category === "lifecycle") return item.category === "lifecycle" || item.category === "automation";
  if (category === "blocked") return item.category === "blocked";
  if (category === "handoffs") return item.category === "handoff" || item.category === "report" || item.category === "dispatch";
  return item.category === category;
}

export function buildBeadThread(
  state,
  beadId,
  { runEvents = null, category = "all", search = "" } = {},
) {
  const cleanBead = String(beadId || "").trim();
  if (!cleanBead) {
    return {
      beadId: "",
      items: [],
      totalCount: 0,
      countsByCategory: { all: 0, lifecycle: 0, messages: 0, blocked: 0, handoffs: 0 },
      hasRunEvents: false,
    };
  }
  const resolver = buildActorResolver(state);
  const beadRunIds = new Set(
    (state?.runs || [])
      .filter((r) => r?.bead_id === cleanBead && r?.id)
      .map((r) => String(r.id)),
  );
  const mergedEvents = mergeRunEvents(state?.runEvents || [], runEvents || []);
  const matchingEvents = mergedEvents.filter((ev) => {
    const p = payloadOf(ev);
    const evBead = String(ev.bead_id || p.bead_id || "").trim();
    if (evBead === cleanBead) return true;
    if (ev.run_id && beadRunIds.has(String(ev.run_id))) return true;
    return false;
  });

  const allItems = [];
  const seenMsgEvents = new Set();
  const seenHandoffIds = new Set();

  for (const ev of matchingEvents) {
    const entry = formatRunEventThreadEntry(ev, resolver);
    if (entry.messageId) seenMsgEvents.add(entry.messageId);
    if (entry.handoffId) seenHandoffIds.add(entry.handoffId);
    allItems.push(entry);
  }

  for (const q of state?.questions || []) {
    if (q?.bead_id !== cleanBead) continue;
    const actor = resolver.resolveLabel(q.terminal || "", q.agent || "");
    allItems.push({
      id: `q-ask-${q.id}`,
      ts: String(q.created_at || ""),
      tsMs: parseTsMs(q.created_at),
      kind: "question.asked",
      category: q.status === "pending" ? "blocked" : "message",
      badge: q.status === "pending" ? "Question (open)" : "Question",
      actor,
      target: "You",
      summary: `${actor} asked: ${truncateText(q.question || "", 120)}`,
      detail: Array.isArray(q.options) && q.options.length ? `Options: ${q.options.join(" / ")}` : "",
      tone: q.status === "pending" ? "blocked" : "accent",
      runId: q.run_id || "",
      beadId: cleanBead,
      terminal: q.terminal || "",
    });
    if (q.status === "answered" && q.answered_at) {
      const inTerminal = q.answer_source === "terminal";
      allItems.push({
        id: `q-ans-${q.id}`,
        ts: String(q.answered_at || ""),
        tsMs: parseTsMs(q.answered_at),
        kind: "question.answered",
        category: "message",
        badge: inTerminal ? "Answered in terminal" : "Answered",
        actor: "You",
        target: actor,
        summary: inTerminal
          ? `You answered ${actor} in terminal`
          : `You answered ${actor}: ${truncateText(q.answer || "(chosen option)", 120)}`,
        detail: "",
        tone: "done",
        runId: q.run_id || "",
        beadId: cleanBead,
        terminal: q.terminal || "",
      });
    }
  }

  for (const h of state?.handoffs || []) {
    if (h?.bead_id !== cleanBead || seenHandoffIds.has(String(h.id || ""))) continue;
    const ver = h.verification || {};
    const verOk = Boolean(String(ver.cmd || "").trim()) && ver.exit_code === 0;
    const actor = resolver.resolveLabel("", h.agent || "");
    const details = [];
    if (Array.isArray(h.files) && h.files.length) details.push(`Files: ${h.files.join(", ")}`);
    if (ver.cmd) details.push(`Verify (${verOk ? "pass" : `exit ${ver.exit_code ?? "?"}`}): ${ver.cmd}`);
    if (h.next) details.push(`Next: ${h.next}`);
    allItems.push({
      id: `handoff-${h.id}`,
      ts: String(h.created_at || ""),
      tsMs: parseTsMs(h.created_at),
      kind: "handoff.created",
      category: "handoff",
      badge: `Handoff (${h.outcome || "review"})`,
      actor,
      target: "",
      summary: `${actor} submitted handoff (${h.outcome || "review"})`,
      detail: details.join(" | "),
      tone: h.outcome === "done" && verOk ? "done" : "accent",
      runId: h.run_id || "",
      beadId: cleanBead,
      terminal: "",
    });
  }

  if (matchingEvents.length === 0) {
    for (const r of state?.runs || []) {
      if (r?.bead_id !== cleanBead) continue;
      const actor = resolver.resolveLabel(r.terminal || "", r.agent || "");
      allItems.push({
        id: `run-start-${r.id}`,
        ts: String(r.started_at || ""),
        tsMs: parseTsMs(r.started_at),
        kind: "run.status",
        category: "lifecycle",
        badge: "Run started",
        actor,
        target: "",
        summary: `${actor} started (${r.status || "starting"})`,
        detail: r.branch ? `branch: ${r.branch}` : "",
        tone: "working",
        runId: r.id,
        beadId: cleanBead,
        terminal: r.terminal || "",
      });
      if (r.ended_at) {
        const isErr = BLOCKED_RUN_STATUSES.has(r.status);
        allItems.push({
          id: `run-end-${r.id}`,
          ts: String(r.ended_at || ""),
          tsMs: parseTsMs(r.ended_at),
          kind: "run.status",
          category: isErr ? "blocked" : "lifecycle",
          badge: isErr ? "Run alert" : "Run ended",
          actor,
          target: "",
          summary: `${actor} ended (${r.status}${r.outcome ? `: ${r.outcome}` : ""})`,
          detail: "",
          tone: isErr ? "blocked" : "done",
          runId: r.id,
          beadId: cleanBead,
          terminal: r.terminal || "",
        });
      }
    }
    for (const m of state?.messages || []) {
      if (m?.bead_id !== cleanBead || seenMsgEvents.has(String(m.id || ""))) continue;
      const fromActor = resolver.resolveLabel(m.from_addr || "", m.from_agent || "");
      const toActor = resolver.resolveLabel(m.to_addr || "", m.to_agent || "");
      const msgKind = String(m.kind || "note");
      allItems.push({
        id: `msg-${m.id}`,
        ts: String(m.created_at || ""),
        tsMs: parseTsMs(m.created_at),
        kind: "message.posted",
        category: msgKind === "dispatch" ? "dispatch" : (msgKind === "report" ? "report" : "message"),
        badge: msgKind === "dispatch" ? "Dispatch" : (msgKind === "report" ? "Report" : "Message"),
        actor: fromActor,
        target: toActor,
        summary: `${fromActor} -> ${toActor} (${msgKind}, ${m.status || "delivered"})`,
        detail: truncateText(String(m.body || "").replace(/\s+/g, " ").trim(), 160),
        tone: m.status === "failed" ? "blocked" : (m.status === "delivered" ? "done" : "working"),
        runId: m.run_id || "",
        beadId: cleanBead,
        terminal: m.to_addr || "",
        messageId: m.id,
      });
    }
  }

  allItems.sort((a, b) => {
    const ta = a.tsMs ?? 0;
    const tb = b.tsMs ?? 0;
    if (ta !== tb) return ta - tb;
    return cmpAscii(a.id, b.id);
  });

  const countsByCategory = {
    all: allItems.length,
    lifecycle: allItems.filter((x) => matchesThreadCategory(x, "lifecycle")).length,
    messages: allItems.filter((x) => matchesThreadCategory(x, "messages")).length,
    blocked: allItems.filter((x) => matchesThreadCategory(x, "blocked")).length,
    handoffs: allItems.filter((x) => matchesThreadCategory(x, "handoffs")).length,
  };

  const q = String(search || "").trim().toLowerCase();
  const filtered = allItems.filter((item) => {
    if (!matchesThreadCategory(item, category)) return false;
    if (!q) return true;
    return (
      String(item.summary || "").toLowerCase().includes(q) ||
      String(item.detail || "").toLowerCase().includes(q) ||
      String(item.actor || "").toLowerCase().includes(q) ||
      String(item.target || "").toLowerCase().includes(q) ||
      String(item.badge || "").toLowerCase().includes(q)
    );
  });

  return {
    beadId: cleanBead,
    items: filtered,
    totalCount: allItems.length,
    countsByCategory,
    hasRunEvents: matchingEvents.length > 0,
  };
}

function pushMapList(map, key, val) {
  if (!key) return;
  let arr = map.get(key);
  if (!arr) {
    arr = [];
    map.set(key, arr);
  }
  arr.push(val);
}

function setMaxMs(map, key, ms) {
  const prev = map.get(key);
  if (ms !== null && (prev === undefined || ms > prev)) map.set(key, ms);
}

const objEntries = (v) => (v && typeof v === "object" && !Array.isArray(v) ? Object.entries(v) : []);

export function buildHandoffInFlightIndex(state) {
  if (globalThis.__HERDR_PERF_COUNTERS__) {
    globalThis.__HERDR_PERF_COUNTERS__.buildHandoffInFlightIndex =
      (globalThis.__HERDR_PERF_COUNTERS__.buildHandoffInFlightIndex || 0) + 1;
  }
  const idCtx = getIdentityContext(state);
  const normCache = new Map();
  const normalizeCached = (rawAddr) => {
    const clean = String(rawAddr || "").trim();
    if (!clean) return { clean: "", ok: false, canonical: "" };
    const cached = normCache.get(clean);
    if (cached !== undefined) return cached;
    let res;
    if (!idCtx || clean === HUMAN_SENTINEL || clean.startsWith("service:")) {
      res = { clean, ok: false, canonical: "" };
    } else {
      const norm = normalizeTerminalAddress(clean, idCtx);
      res = { clean, ok: Boolean(norm.ok), canonical: norm.ok ? norm.canonical : "" };
    }
    normCache.set(clean, res);
    return res;
  };

  const msgsByRawAddr = new Map();
  const msgsByCanonAddr = new Map();
  const msgsByRunId = new Map();
  const messages = Array.isArray(state?.messages) ? state.messages : [];
  for (let i = 0; i < messages.length; i += 1) {
    const m = messages[i];
    if (!m) continue;
    const isHandoffKind = m.kind === "dispatch" || m.kind === "report";
    if (!isHandoffKind && m.status !== "queued" && m.status !== "delivering" && m.status !== "failed") {
      continue;
    }
    const fromNorm = normalizeCached(m.from_addr);
    const toNorm = normalizeCached(m.to_addr);
    const runId = String(m.run_id || "").trim();
    const entry = {
      msg: m,
      orderIdx: i,
      createdMs: parseTsMs(m.created_at) ?? 0,
      fromClean: fromNorm.clean,
      fromCanon: fromNorm.canonical,
      toClean: toNorm.clean,
      toCanon: toNorm.canonical,
      runId,
    };
    if (fromNorm.clean && fromNorm.clean !== HUMAN_SENTINEL) {
      pushMapList(msgsByRawAddr, fromNorm.clean, entry);
      if (fromNorm.canonical) pushMapList(msgsByCanonAddr, fromNorm.canonical, entry);
    }
    if (toNorm.clean && toNorm.clean !== HUMAN_SENTINEL && toNorm.clean !== fromNorm.clean) {
      pushMapList(msgsByRawAddr, toNorm.clean, entry);
    }
    if (toNorm.canonical && toNorm.canonical !== fromNorm.canonical) {
      pushMapList(msgsByCanonAddr, toNorm.canonical, entry);
    }
    if (runId) {
      pushMapList(msgsByRunId, runId, entry);
    }
  }

  const handoffFirstByRunId = new Map();
  const handoffFirstByBeadId = new Map();
  const handoffs = Array.isArray(state?.handoffs) ? state.handoffs : [];
  for (let i = 0; i < handoffs.length; i += 1) {
    const h = handoffs[i];
    if (!h) continue;
    if (h.run_id && !handoffFirstByRunId.has(h.run_id)) {
      handoffFirstByRunId.set(h.run_id, { handoff: h, idx: i });
    }
    if (h.bead_id && !handoffFirstByBeadId.has(h.bead_id)) {
      handoffFirstByBeadId.set(h.bead_id, { handoff: h, idx: i });
    }
  }

  const maxWorkingOscMsByTerm = new Map();
  const maxPostedMsByRawFrom = new Map();
  const wm = state?.ackWatermarks;
  if (wm && typeof wm === "object" && !Array.isArray(wm)) {
    for (const [k, ts] of objEntries(wm.working_osc_by_term)) {
      setMaxMs(maxWorkingOscMsByTerm, idCtx && k ? normalizeCached(k).canonical || k : k, parseTsMs(ts));
    }
    for (const [k, ts] of objEntries(wm.posted_by_from)) {
      setMaxMs(maxPostedMsByRawFrom, k, parseTsMs(ts));
    }
  }
  const runEvents = Array.isArray(state?.runEvents) ? state.runEvents : [];
  for (let i = 0; i < runEvents.length; i += 1) {
    const ev = runEvents[i];
    if (!ev || (ev.kind !== "run.osc_status" && ev.kind !== "message.posted")) continue;
    const evMs = parseTsMs(ev.ts);
    if (evMs === null) continue;
    const p = payloadOf(ev);
    if (ev.kind === "run.osc_status" && p.to_osc_status === "working") {
      const evTerm = ev.terminal || p.terminal || "";
      setMaxMs(maxWorkingOscMsByTerm, idCtx && evTerm ? normalizeCached(evTerm).canonical || evTerm : evTerm, evMs);
    } else if (ev.kind === "message.posted") {
      setMaxMs(maxPostedMsByRawFrom, p.from_addr, evMs);
    }
  }

  return {
    idCtx,
    normalizeCached,
    msgsByRawAddr,
    msgsByCanonAddr,
    msgsByRunId,
    handoffFirstByRunId,
    handoffFirstByBeadId,
    maxWorkingOscMsByTerm,
    maxPostedMsByRawFrom,
  };
}

function computeDeliveredHandoffChip(idx, card, cardRunId, cardBeadId, relatedMsgs, nowMs) {
  const idCtx = idx.idCtx;
  const rawRunHandoff = cardRunId ? idx.handoffFirstByRunId.get(cardRunId) : null;
  const handoffByRun = rawRunHandoff &&
    (!cardBeadId || !rawRunHandoff.handoff.bead_id || rawRunHandoff.handoff.bead_id === cardBeadId)
    ? rawRunHandoff
    : null;
  const rawBeadHandoff = cardBeadId ? idx.handoffFirstByBeadId.get(cardBeadId) : null;
  const handoffByBead = rawBeadHandoff &&
    (!cardRunId || !rawBeadHandoff.handoff.run_id || rawBeadHandoff.handoff.run_id === cardRunId)
    ? rawBeadHandoff
    : null;
  let latestHandoff = null;
  if (handoffByRun && handoffByBead) {
    latestHandoff = handoffByRun.idx <= handoffByBead.idx ? handoffByRun.handoff : handoffByBead.handoff;
  } else {
    latestHandoff = (handoffByRun || handoffByBead)?.handoff || null;
  }
  if (!latestHandoff && card.run?.handoff && typeof card.run.handoff === "object") {
    latestHandoff = card.run.handoff;
  }
  if (!latestHandoff) return null;

  const handoffMs = parseTsMs(latestHandoff.created_at);
  if (handoffMs === null || nowMs - handoffMs > RECENT_HANDOFF_MS) return null;

  const recentDelivered = relatedMsgs.find((x) => {
    if (x.msg.status !== "delivered") return false;
    if (x.msg.kind !== "report") return false;
    if (x.direction !== "out") return false;
    if (latestHandoff.run_id && x.msg.run_id && x.msg.run_id !== latestHandoff.run_id) return false;
    if (latestHandoff.bead_id && x.msg.bead_id !== latestHandoff.bead_id) return false;
    const ms = parseTsMs(x.msg.delivered_at || x.msg.created_at);
    return ms !== null && nowMs - ms <= RECENT_HANDOFF_MS;
  });

  const delivMs = parseTsMs(recentDelivered?.msg?.delivered_at || recentDelivered?.msg?.created_at || latestHandoff.created_at);
  let recipientKey = "";
  if (recentDelivered) {
    recipientKey = idCtx ? (recentDelivered.entry.toCanon || recentDelivered.msg.to_addr) : recentDelivered.msg.to_addr;
  } else {
    const rawLead = String(card.run?.lead_addr || "").trim();
    if (rawLead && rawLead !== HUMAN_SENTINEL) {
      recipientKey = idCtx ? (idx.normalizeCached(rawLead).canonical || rawLead) : rawLead;
    }
  }
  if (recipientKey === HUMAN_SENTINEL) recipientKey = "";

  let isAcked = false;
  if (delivMs !== null && recipientKey) {
    const oscMs = idx.maxWorkingOscMsByTerm.get(recipientKey);
    if (oscMs !== undefined && oscMs !== null && oscMs > delivMs) {
      isAcked = true;
    } else if (recentDelivered) {
      const postedMs = idx.maxPostedMsByRawFrom.get(recentDelivered.msg.to_addr);
      if (postedMs !== undefined && postedMs > delivMs) {
        isAcked = true;
      }
    }
  }

  const chipState = isAcked ? "acked" : "delivered";
  const beadRef = recentDelivered?.msg?.bead_id || latestHandoff.bead_id || cardBeadId;
  return {
    state: chipState,
    label: `handoff: ${chipState}`,
    tone: chipState === "acked" ? "done" : "accent",
    direction: recentDelivered?.direction || "out",
    messageId: recentDelivered?.msg?.id || "",
    beadId: beadRef,
    tooltip: chipState === "acked"
      ? `Handoff delivered and acknowledged by recipient (${beadRef || "run"})`
      : `Handoff delivered, awaiting recipient ack (${beadRef || "run"})`,
  };
}

export function computeHandoffInFlight(card, state, nowMs = Date.now(), prebuiltIndex = null) {
  if (!card || !state) return null;
  const idx = prebuiltIndex || buildHandoffInFlightIndex(state);
  const idCtx = idx.idCtx;
  const cardRawAddr = String(card.address || "");
  const cardCanon = String(
    card.canonicalAddress ||
    (card.address && idCtx ? idx.normalizeCached(card.address).canonical : "") ||
    card.address ||
    "",
  ).trim();
  const cardRunId = String(card.run?.id || card.unresolvedRun?.id || "").trim();
  const cardBeadId = String(card.beadId || "").trim();
  const canMatchCanon = Boolean(idCtx && isCanonicalTerminal(cardCanon));

  const seenOrderIdx = new Set();
  const matchedEntries = [];
  const collectBucket = (bucket) => {
    if (!bucket) return;
    for (let i = 0; i < bucket.length; i += 1) {
      const entry = bucket[i];
      if (seenOrderIdx.has(entry.orderIdx)) continue;
      seenOrderIdx.add(entry.orderIdx);
      matchedEntries.push(entry);
    }
  };
  if (cardCanon && cardCanon !== HUMAN_SENTINEL) {
    collectBucket(idx.msgsByRawAddr.get(cardCanon));
  }
  if (cardRawAddr && cardRawAddr !== HUMAN_SENTINEL && cardRawAddr !== cardCanon) {
    collectBucket(idx.msgsByRawAddr.get(cardRawAddr));
  }
  if (canMatchCanon) {
    collectBucket(idx.msgsByCanonAddr.get(cardCanon));
  }
  if (cardRunId) {
    collectBucket(idx.msgsByRunId.get(cardRunId));
  }

  const matchesPreNorm = (clean, canon) => {
    if (!clean || clean === HUMAN_SENTINEL) return false;
    if (cardCanon && clean === cardCanon) return true;
    if (cardRawAddr && clean === cardRawAddr) return true;
    if (canMatchCanon && canon === cardCanon) return true;
    return false;
  };

  const relatedMsgs = [];
  for (let i = 0; i < matchedEntries.length; i += 1) {
    const entry = matchedEntries[i];
    const isSender = matchesPreNorm(entry.fromClean, entry.fromCanon) ||
      Boolean(cardRunId && entry.msg.run_id === cardRunId);
    const isTarget = !isSender && matchesPreNorm(entry.toClean, entry.toCanon);
    if (!isSender && !isTarget) continue;
    relatedMsgs.push({
      msg: entry.msg,
      entry,
      direction: isSender ? "out" : "in",
    });
  }

  relatedMsgs.sort((a, b) => (b.entry.createdMs - a.entry.createdMs) || (a.entry.orderIdx - b.entry.orderIdx));

  const queued = relatedMsgs.find((x) => x.msg.status === "queued" || x.msg.status === "delivering");
  if (queued) {
    const st = queued.msg.status === "delivering" ? "delivering" : "queued";
    const kindWord = queued.msg.kind === "dispatch" ? "dispatch" : "handoff";
    return {
      state: st,
      label: st === "delivering" ? `${kindWord}: sending` : `${kindWord}: queued`,
      tone: "working",
      direction: queued.direction,
      messageId: queued.msg.id,
      beadId: queued.msg.bead_id || cardBeadId,
      tooltip: `${queued.msg.kind || "handoff"} ${st} (${queued.direction === "out" ? "outbound" : "inbound"}) \u2014 ${formatShortTime(queued.msg.created_at)}`,
    };
  }

  const failed = relatedMsgs.find((x) => {
    if (x.msg.status !== "failed") return false;
    const ms = parseTsMs(x.msg.created_at);
    return ms === null || nowMs - ms <= RECENT_HANDOFF_MS;
  });
  if (failed) {
    return {
      state: "failed",
      label: "handoff: failed",
      tone: "blocked",
      direction: failed.direction,
      messageId: failed.msg.id,
      beadId: failed.msg.bead_id || cardBeadId,
      tooltip: `Delivery failed: ${failed.msg.last_error || "unknown error"}`,
    };
  }

  return computeDeliveredHandoffChip(idx, card, cardRunId, cardBeadId, relatedMsgs, nowMs);
}
