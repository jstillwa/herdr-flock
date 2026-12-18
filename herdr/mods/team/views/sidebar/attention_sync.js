// Sidebar attention badge, OS notification payloads, and escalation sync for new attention items.

import { checking, notify, playSound, setBadge, settings } from "herdr";
import {
  getEscalationConfig,
  isGloballySnoozed,
  isWithinQuietHours,
  runSidebarEscalations,
  truncateText,
} from "../helpers.js";

function resolveAttentionTargetName(m, state) {
  const slug = String(m?.to_agent || "").trim();
  if (slug) {
    const prof = (state?.agentProfiles || []).find((p) => p?.slug === slug);
    return prof?.display_name || slug;
  }
  return String(m?.to_addr || "").trim();
}

export function buildAttentionNotification(item, state) {
  if (!item || !item.notifiable) return null;
  const action = { name: "team.inbox" };
  if (item.kind === "question") {
    const q = item.question || {};
    return {
      title: q.agent ? `New question from ${q.agent}` : "New question",
      body: truncateText(q.question || q.id || "Operator answer needed", 120),
      level: "warning",
      action,
    };
  }
  if (item.kind === "webhook") {
    const ev = item.event || {};
    const name = ev.webhook_name || ev.webhook_slug || "Webhook";
    return {
      title: `Held webhook: ${name}`,
      body: truncateText(ev.rendered_prompt || ev.event_type || ev.payload_preview || ev.id || "Approval required", 120),
      level: "warning",
      action,
    };
  }
  if (item.kind === "failed_message") {
    const m = item.message || {};
    const toLabel = resolveAttentionTargetName(m, state);
    const err = String(m.last_error || "").trim();
    const errLabel = (
      err === "target terminal exited" ||
      err === "undeliverable: recipient exited" ||
      /\b(?:not_found|not found|no terminal|exited|finished)\b/i.test(err)
    )
      ? "undeliverable: recipient exited"
      : (err || m.body || m.id || "Message delivery failed");
    return {
      title: toLabel ? `Failed delivery to ${toLabel}` : "Failed delivery",
      body: truncateText(errLabel, 120),
      level: "error",
      action,
    };
  }
  if (item.kind === "launch_failure") {
    const f = item.launchFailure || {};
    const targetLabel = [f.agent, f.team].filter(Boolean).join(" / ") || f.terminal || "Agent";
    const lastLine = Array.isArray(f.lastLines) && f.lastLines.length > 0
      ? f.lastLines[f.lastLines.length - 1]
      : (f.summary || "Launch failed");
    return {
      title: `Launch failed: ${targetLabel}`,
      body: truncateText(lastLine, 120),
      level: "error",
      action,
    };
  }
  if (item.kind === "stalled_run") {
    const r = item.run || {};
    const titlePrefix = r.status === "launch_stalled" ? "Worker launch stalled" : "Worker crashed";
    return {
      title: r.agent ? `${titlePrefix}: ${r.agent}` : titlePrefix,
      body: truncateText(
        [r.bead_id || "", item.bead?.title || "", r.status || ""].filter(Boolean).join(" - "),
        120,
      ),
      level: "error",
      action,
    };
  }
  if (item.kind === "needs_you_bead" && item.isFailed) {
    const b = item.bead || {};
    return {
      title: `Task failed: ${b.id || item.beadId}`,
      body: truncateText(b.title || b.id || "Task marked failed", 120),
      level: "error",
      action,
    };
  }
  return null;
}

export function syncSidebarAttention(view, state, attentionItems, cx = null, opts = {}) {
  if (checking() || !view || view.role !== "sidebar") return;
  const items = Array.isArray(attentionItems) ? attentionItems : [];
  const nextBadge = items.length > 0 ? String(items.length) : null;
  if (view.lastBadgeText !== nextBadge) {
    view.lastBadgeText = nextBadge;
    setBadge(nextBadge);
  }
  if (!state?.hasSynced) return;

  const notifiable = items.filter((it) => it && it.notifiable);
  const currentKeys = new Set(notifiable.map((it) => it.key));
  if (!(view.seenAttentionKeys instanceof Set)) {
    view.seenAttentionKeys = currentKeys;
    return;
  }

  runSidebarEscalations(view, state, items, cx, opts);

  const newItems = notifiable.filter((it) => !view.seenAttentionKeys.has(it.key));
  view.seenAttentionKeys = currentKeys;
  if (newItems.length === 0) return;

  const escCfg = getEscalationConfig();
  const globallySnoozed = isGloballySnoozed();
  const inQuietHours = escCfg.enabled && isWithinQuietHours(escCfg.quietHours);
  if (globallySnoozed || inQuietHours) {
    return;
  }

  const maxIndividual = newItems.length > 3 ? 2 : newItems.length;
  for (let i = 0; i < maxIndividual; i += 1) {
    const payload = buildAttentionNotification(newItems[i], state);
    if (payload) notify(payload);
  }
  if (newItems.length > 3) {
    const extra = newItems.length - 2;
    notify({
      title: `${extra} more attention items`,
      body: "Open Inbox to review all pending items.",
      level: "warning",
      action: { name: "team.inbox" },
    });
  }
  if (settings()?.sounds?.enabled !== false) {
    playSound("blocked");
  }
}
