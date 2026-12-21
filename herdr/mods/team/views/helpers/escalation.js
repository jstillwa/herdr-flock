// Escalation rules, quiet hours, global/per-item snooze, and outbound webhook dispatch.

import { checking, notify, playSound, settings, shared, setShared } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { requestWithTimeout, makeSleepFn } from "../../client_transport.js";
import { rankAttentionItems, filterSnoozedAttentionItems, attentionTimestampMs } from "./attention.js";

const VALID_ACTIONS = new Set(["sound_toast", "toast", "webhook"]);
const VALID_CATEGORIES = new Set(["decide", "review", "broken"]);

export function defaultEscalationConfig() {
  return {
    enabled: true,
    quietHours: {
      enabled: false,
      start: "22:00",
      end: "08:00",
      allowCritical: true,
    },
    rules: [
      {
        id: "rule-sound-toast",
        name: "Urgent blocked alert",
        enabled: true,
        categories: ["decide", "broken"],
        maxPriority: 1,
        minAgeSec: 300,
        action: "sound_toast",
        cooldownSec: 300,
        webhookUrl: "",
      },
      {
        id: "rule-outbound-webhook",
        name: "Stale escalation webhook",
        enabled: false,
        categories: ["decide", "broken"],
        maxPriority: 1,
        minAgeSec: 900,
        action: "webhook",
        cooldownSec: 900,
        webhookUrl: "",
      },
    ],
  };
}

export function parseClockMinutes(hhmm) {
  const m = String(hhmm || "").trim().match(/^(\d{1,2}):(\d{2})$/);
  if (!m) return null;
  const hh = Number.parseInt(m[1], 10);
  const mm = Number.parseInt(m[2], 10);
  if (!Number.isInteger(hh) || !Number.isInteger(mm) || hh < 0 || hh > 23 || mm < 0 || mm > 59) {
    return null;
  }
  return hh * 60 + mm;
}

export function isValidOutboundWebhookUrl(rawUrl) {
  const clean = String(rawUrl || "").trim();
  if (!clean) return false;
  try {
    const parsed = new URL(clean);
    return parsed.protocol === "https:" || parsed.protocol === "http:";
  } catch {
    return /^https?:\/\/[^\s/$.?#].[^\s]*$/i.test(clean);
  }
}

export function normalizeEscalationRule(raw, idx = 0) {
  const defaults = defaultEscalationConfig().rules;
  const fallback = defaults[idx] || defaults[0];
  if (!raw || typeof raw !== "object") return { ...fallback };
  const id = String(raw.id || "").trim() || `rule-${idx + 1}`;
  const name = String(raw.name || "").trim() || fallback.name || `Rule ${idx + 1}`;
  const enabled = raw.enabled !== undefined ? Boolean(raw.enabled) : Boolean(fallback.enabled);
  const rawCats = Array.isArray(raw.categories) ? raw.categories : fallback.categories;
  const categories = rawCats
    .map((c) => String(c || "").trim().toLowerCase())
    .filter((c) => VALID_CATEGORIES.has(c));
  const rawPri = Number(raw.maxPriority);
  const maxPriority = Number.isFinite(rawPri) ? Math.max(0, Math.min(4, Math.round(rawPri))) : fallback.maxPriority;
  const rawAge = Number(raw.minAgeSec);
  const minAgeSec = Number.isFinite(rawAge) ? Math.max(0, Math.min(86400, Math.round(rawAge))) : fallback.minAgeSec;
  const rawCooldown = Number(raw.cooldownSec);
  const cooldownSec = Number.isFinite(rawCooldown)
    ? Math.max(30, Math.min(86400, Math.round(rawCooldown)))
    : fallback.cooldownSec;
  const action = VALID_ACTIONS.has(raw.action) ? raw.action : fallback.action;
  const webhookUrl = String(raw.webhookUrl || "").trim();

  return {
    id,
    name,
    enabled,
    categories: categories.length > 0 ? Array.from(new Set(categories)) : ["decide", "broken"],
    maxPriority,
    minAgeSec,
    action,
    cooldownSec,
    webhookUrl,
  };
}

export function normalizeEscalationConfig(raw) {
  const def = defaultEscalationConfig();
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return def;
  const rawQh = raw.quietHours && typeof raw.quietHours === "object" ? raw.quietHours : {};
  const start = parseClockMinutes(rawQh.start) !== null ? String(rawQh.start).trim() : def.quietHours.start;
  const end = parseClockMinutes(rawQh.end) !== null ? String(rawQh.end).trim() : def.quietHours.end;
  const rawRules = Array.isArray(raw.rules) && raw.rules.length > 0 ? raw.rules : def.rules;
  const seen = new Set();
  const rules = [];
  for (let i = 0; i < rawRules.length; i += 1) {
    const norm = normalizeEscalationRule(rawRules[i], i);
    if (seen.has(norm.id)) continue;
    seen.add(norm.id);
    rules.push(norm);
  }
  return {
    enabled: raw.enabled !== undefined ? Boolean(raw.enabled) : true,
    quietHours: {
      enabled: Boolean(rawQh.enabled),
      start,
      end,
      allowCritical: rawQh.allowCritical !== undefined ? Boolean(rawQh.allowCritical) : true,
    },
    rules,
  };
}

export function getEscalationConfig() {
  return normalizeEscalationConfig(shared(SHARED_KEYS.ESCALATION_CONFIG));
}

export function saveEscalationConfig(cfg) {
  const norm = normalizeEscalationConfig(cfg);
  setShared(SHARED_KEYS.ESCALATION_CONFIG, norm);
  return norm;
}

export function getGlobalEscalationSnoozeUntil(nowMs = Date.now()) {
  const raw = Number(shared(SHARED_KEYS.ESCALATION_SNOOZE_UNTIL));
  if (!Number.isFinite(raw) || raw <= nowMs) return 0;
  return raw;
}

export function isGloballySnoozed(nowMs = Date.now()) {
  return getGlobalEscalationSnoozeUntil(nowMs) > nowMs;
}

export function setGlobalEscalationSnooze(durationMs, nowMs = Date.now()) {
  const ms = Math.max(60 * 1000, Number(durationMs) || 15 * 60 * 1000);
  const until = nowMs + ms;
  setShared(SHARED_KEYS.ESCALATION_SNOOZE_UNTIL, until);
  return until;
}

export function clearGlobalEscalationSnooze() {
  setShared(SHARED_KEYS.ESCALATION_SNOOZE_UNTIL, 0);
}

export function formatRemainingSnooze(untilMs, nowMs = Date.now()) {
  const diffSec = Math.max(0, Math.ceil((Number(untilMs) - nowMs) / 1000));
  if (diffSec <= 0) return "";
  const min = Math.ceil(diffSec / 60);
  if (min < 60) return `${min}m`;
  const hr = Math.floor(min / 60);
  const remMin = min % 60;
  return remMin > 0 ? `${hr}h ${remMin}m` : `${hr}h`;
}

export function isWithinQuietHours(quietHours, nowDateOrMs = Date.now()) {
  if (!quietHours || !quietHours.enabled) return false;
  const startMin = parseClockMinutes(quietHours.start);
  const endMin = parseClockMinutes(quietHours.end);
  if (startMin === null || endMin === null || startMin === endMin) return false;
  const d = nowDateOrMs instanceof Date ? nowDateOrMs : new Date(nowDateOrMs);
  const nowMin = d.getHours() * 60 + d.getMinutes();
  if (startMin < endMin) {
    return nowMin >= startMin && nowMin < endMin;
  }
  return nowMin >= startMin || nowMin < endMin;
}

export function evaluateEscalationRules(rankedItems, config, opts = {}) {
  const cfg = normalizeEscalationConfig(config);
  const nowMs = Number.isFinite(opts?.nowMs) ? opts.nowMs : Date.now();
  const nowDate = opts?.nowDate instanceof Date ? opts.nowDate : new Date(nowMs);
  if (!cfg.enabled) {
    return { alerts: [], suppressedReason: "disabled", inQuietHours: false, globallySnoozed: false };
  }

  const snoozeUntil = Number.isFinite(opts?.globalSnoozeUntil)
    ? Number(opts.globalSnoozeUntil)
    : getGlobalEscalationSnoozeUntil(nowMs);
  const globallySnoozed = snoozeUntil > nowMs;
  if (globallySnoozed) {
    return { alerts: [], suppressedReason: "snoozed", inQuietHours: false, globallySnoozed: true };
  }

  const inQuietHours = isWithinQuietHours(cfg.quietHours, nowDate);
  const snoozedMap = opts?.snoozedMap ?? shared(SHARED_KEYS.SNOOZED_ATTENTION);
  const { active } = filterSnoozedAttentionItems(rankedItems || [], snoozedMap, nowMs);
  const lastFired = opts?.lastFiredMap instanceof Map ? opts.lastFiredMap : new Map();

  const alerts = [];
  for (const item of active) {
    if (!item?.key) continue;
    const ts = item.timestampMs ?? attentionTimestampMs(item);
    if (!Number.isFinite(ts) || ts <= 0) continue;
    const ageSec = Math.max(0, Math.floor((nowMs - ts) / 1000));
    const priority = Number.isFinite(Number(item.priorityNum)) ? Number(item.priorityNum) : 2;
    const category = item.category || "decide";

    if (inQuietHours && !(cfg.quietHours.allowCritical && priority <= 0)) {
      continue;
    }

    for (const rule of cfg.rules) {
      if (!rule.enabled) continue;
      if (Array.isArray(rule.categories) && rule.categories.length > 0 && !rule.categories.includes(category)) {
        continue;
      }
      if (priority > rule.maxPriority) continue;
      if (ageSec < rule.minAgeSec) continue;
      if (rule.action === "webhook" && !isValidOutboundWebhookUrl(rule.webhookUrl)) continue;

      const fireKey = `${rule.id}::${item.key}`;
      const prevAt = Number(lastFired.get(fireKey) || 0);
      if (prevAt > 0 && nowMs - prevAt < rule.cooldownSec * 1000) continue;

      lastFired.set(fireKey, nowMs);
      alerts.push({
        fireKey,
        rule,
        item,
        ageSec,
        priority,
        category,
      });
    }
  }

  return {
    alerts,
    suppressedReason: alerts.length === 0 && inQuietHours ? "quiet_hours" : "",
    inQuietHours,
    globallySnoozed: false,
  };
}

export function buildEscalationWebhookPayload(alert, nowMs = Date.now()) {
  const { rule, item, ageSec, priority, category } = alert;
  return {
    event: "herdr.escalation",
    timestamp: new Date(nowMs).toISOString(),
    rule: {
      id: rule.id,
      name: rule.name,
      min_age_sec: rule.minAgeSec,
      max_priority: rule.maxPriority,
    },
    item: {
      key: item.key,
      kind: item.kind,
      category,
      priority,
      age_sec: ageSec,
      bead_id: item.beadId || "",
      project: item.project || "",
      title: item.bead?.title || item.question?.question || item.promptItem?.displayName || item.key,
    },
  };
}

export async function dispatchEscalationWebhook(url, payload, opts = {}) {
  if (checking()) return { ok: false, error: "Skipped during check mode" };
  if (!isValidOutboundWebhookUrl(url)) {
    return { ok: false, error: "Webhook URL must start with http:// or https://" };
  }
  await requestWithTimeout(url.trim(), "", {
    method: "POST",
    body: payload,
    redactUrlPath: true,
    expectJson: false,
    timeoutMs: Number(opts?.timeoutMs) > 0 ? Number(opts.timeoutMs) : 10000,
    ...(opts?.sleep ? { sleep: opts.sleep } : {}),
  });
  return { ok: true, error: "" };
}

function formatAgeLabel(ageSec) {
  const min = Math.max(1, Math.floor(ageSec / 60));
  if (min < 60) return `${min}m`;
  const hr = Math.floor(min / 60);
  return `${hr}h ${min % 60}m`;
}

export function runSidebarEscalations(view, state, attentionItems, cx = null, opts = {}) {
  if (checking() || !view || view.role !== "sidebar") return { alerts: [] };
  if (!state?.hasSynced) return { alerts: [] };
  if (!(view.escalationFiredAt instanceof Map)) {
    view.escalationFiredAt = new Map();
  }
  const list = Array.isArray(attentionItems) ? attentionItems : [];
  if (list.length === 0) return { alerts: [] };
  const nowMs = Number.isFinite(opts?.nowMs) ? opts.nowMs : Date.now();
  const cfg = opts?.config ? normalizeEscalationConfig(opts.config) : getEscalationConfig();
  if (!cfg.enabled) {
    return { alerts: [], suppressedReason: "disabled", inQuietHours: false, globallySnoozed: false };
  }
  const snoozeUntil = Number.isFinite(opts?.globalSnoozeUntil)
    ? Number(opts.globalSnoozeUntil)
    : getGlobalEscalationSnoozeUntil(nowMs);
  if (snoozeUntil > nowMs) {
    return { alerts: [], suppressedReason: "snoozed", inQuietHours: false, globallySnoozed: true };
  }
  const depCounts = typeof opts?.getDepCounts === "function" ? opts.getDepCounts() : opts?.depCounts;
  const ranked = rankAttentionItems(list, state, { nowMs, depCounts });
  const evalRes = evaluateEscalationRules(ranked, cfg, {
    nowMs,
    lastFiredMap: view.escalationFiredAt,
    globalSnoozeUntil: opts?.globalSnoozeUntil,
    snoozedMap: opts?.snoozedMap,
  });

  let playedSound = false;
  for (const alert of evalRes.alerts) {
    const { rule, item, ageSec, priority } = alert;
    const subject = item.beadId
      ? `${item.beadId}${item.bead?.title ? ` (${item.bead.title})` : ""}`
      : (item.question?.agent || item.promptItem?.displayName || item.key);
    if (rule.action === "sound_toast" || rule.action === "toast") {
      notify({
        title: `Escalation [P${priority}]: ${rule.name}`,
        body: `${subject} blocked for ${formatAgeLabel(ageSec)}`,
        level: priority === 0 ? "error" : "warning",
        action: { name: "team.focus" },
      });
      if (rule.action === "sound_toast" && !playedSound && settings()?.sounds?.enabled !== false) {
        playedSound = true;
        playSound("blocked");
      }
    } else if (rule.action === "webhook" && cx && typeof cx.spawn === "function") {
      const payload = buildEscalationWebhookPayload(alert, nowMs);
      cx.spawn(async (asyncCx) => {
        try {
          await dispatchEscalationWebhook(rule.webhookUrl, payload, {
            sleep: makeSleepFn(asyncCx),
          });
          view.lastEscalationWebhookError = "";
        } catch (e) {
          view.lastEscalationWebhookError = String(e?.message || e);
        } finally {
          asyncCx.notify();
        }
      });
    }
  }
  return evalRes;
}
