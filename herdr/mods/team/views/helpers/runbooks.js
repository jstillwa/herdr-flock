// Runbook lookup, phase progress computation, and Plan > Build > Review > Verify strip UI.

import { div } from "gpui-kit";
import { h_flex } from "gpui-base";
import { FAILED_LABELS, NEEDS_HUMAN_LABELS, REVIEW_LABELS } from "../../constants.js";

const DEFAULT_PHASES = [
  { id: "plan", label: "Plan" },
  { id: "build", label: "Build" },
  { id: "review", label: "Review" },
  { id: "verify", label: "Verify" },
];

export function extractRunbookSlugFromLabels(labels) {
  for (const raw of Array.isArray(labels) ? labels : []) {
    const s = String(raw || "").trim();
    if (s.startsWith("runbook:")) {
      const slug = s.slice("runbook:".length).trim();
      if (slug) return slug;
    }
  }
  return "";
}

export function findRunbookContextForEpic(epicBead, state) {
  const epicId = String(epicBead?.id || "").trim();
  if (!epicId) return { runbookRun: null, runbook: null, slug: "" };
  const runs = Array.isArray(state?.runbookRuns) ? state.runbookRuns : [];
  const runbookRun = runs.find((r) => r && r.epic_id === epicId) || null;
  const labelSlug = extractRunbookSlugFromLabels(epicBead?.labels);
  const slug = String(runbookRun?.runbook_slug || labelSlug || "").trim();
  const runbooks = Array.isArray(state?.runbooks) ? state.runbooks : [];
  const runbook = slug ? (runbooks.find((rb) => rb && rb.slug === slug) || null) : null;
  return { runbookRun, runbook, slug };
}

function collectEpicDescendants(epicId, allBeads) {
  const byId = new Map();
  for (const b of Array.isArray(allBeads) ? allBeads : []) {
    if (b && b.id) byId.set(b.id, b);
  }
  const subtree = new Set([epicId]);
  const out = [];
  let changed = true;
  while (changed) {
    changed = false;
    for (const [bid, b] of byId.entries()) {
      if (subtree.has(bid)) continue;
      const parentVal = String(b.parent_id || b.parent || "").trim();
      const dottedParent = !parentVal && bid.includes(".") ? bid.slice(0, bid.lastIndexOf(".")) : "";
      if ((parentVal && subtree.has(parentVal)) || (dottedParent && subtree.has(dottedParent))) {
        subtree.add(bid);
        out.push(b);
        changed = true;
      }
    }
  }
  return out;
}

export function computeRunbookPhaseProgress(epicBead, allBeads, runbookRun = null, runbook = null) {
  const rawPhases =
    (Array.isArray(runbookRun?.phases) && runbookRun.phases.length > 0 && runbookRun.phases) ||
    (Array.isArray(runbook?.phases) && runbook.phases.length > 0 && runbook.phases) ||
    DEFAULT_PHASES;
  const phases = rawPhases
    .map((p) => ({
      id: String(p?.id || "").trim().toLowerCase(),
      label: String(p?.label || p?.id || "").trim(),
    }))
    .filter((p) => Boolean(p.id));

  const epicId = String(epicBead?.id || "").trim();
  const children = epicId ? collectEpicDescendants(epicId, allBeads) : [];
  const buckets = new Map(phases.map((p) => [p.id, []]));
  let hasPhaseLabels = false;
  for (const child of children) {
    let phaseId = "";
    for (const rawLbl of Array.isArray(child?.labels) ? child.labels : []) {
      const lbl = String(rawLbl || "").trim();
      if (lbl.startsWith("phase:")) {
        phaseId = lbl.slice("phase:".length).trim().toLowerCase();
        hasPhaseLabels = true;
        break;
      }
    }
    if (phaseId && buckets.has(phaseId)) {
      buckets.get(phaseId).push(child);
    }
  }

  const stages = phases.map((p) => {
    const items = buckets.get(p.id) || [];
    const total = items.length;
    const done = items.filter((b) => String(b.status || "").toLowerCase() === "closed").length;
    const blocked = items.filter((b) => {
      const st = String(b.status || "").toLowerCase();
      if (st === "blocked") return true;
      return (Array.isArray(b.labels) ? b.labels : []).some((l) => {
        const clean = String(l || "").trim();
        return NEEDS_HUMAN_LABELS.has(clean) || FAILED_LABELS.has(clean);
      });
    }).length;
    const active = items.filter((b) => {
      const st = String(b.status || "").toLowerCase();
      if (st === "in_progress") return true;
      return (Array.isArray(b.labels) ? b.labels : []).some((l) =>
        REVIEW_LABELS.has(String(l || "").trim()),
      );
    }).length;
    let status = "pending";
    if (total > 0 && done === total) status = "done";
    else if (blocked > 0) status = "blocked";
    else if (active > 0 || done > 0) status = "active";
    return {
      id: p.id,
      label: p.label,
      total,
      done,
      active,
      blocked,
      status,
    };
  });

  return {
    stages,
    hasPhaseLabels,
    totalChildren: children.length,
  };
}

export function renderRunbookProgressStrip(t, idPrefix, stages, opts = {}) {
  const list = Array.isArray(stages) ? stages : [];
  if (list.length === 0) return null;
  const compact = Boolean(opts?.compact);
  return h_flex()
    .id(idPrefix)
    .flex_wrap()
    .gap(compact ? 3 : 5)
    .items_center()
    .children(
      list.flatMap((stage, idx) => {
        const color = stage.status === "done"
          ? t.done
          : (stage.status === "blocked"
            ? t.blocked
            : (stage.status === "active" ? t.working : t.dim));
        const countStr = stage.total > 0 ? ` ${stage.done}/${stage.total}` : "";
        const pillEl = div()
          .id(`${idPrefix}-phase-${stage.id}`)
          .px(compact ? 4 : 6)
          .py(compact ? 1 : 2)
          .rounded(4)
          .bg(stage.status === "pending" ? t.raised : color + "22")
          .when(stage.status === "pending", (el) => el.border_1().border_color(t.border))
          .text_size(compact ? 9.5 : 10.5)
          .font_semibold()
          .text_color(color)
          .tooltip(`${stage.label} phase: ${stage.done}/${stage.total} closed (${stage.status})`)
          .child(`${stage.label}${countStr}`);
        if (idx === 0) return [pillEl];
        const sep = div()
          .text_size(compact ? 9.5 : 10.5)
          .text_color(t.dim)
          .child(">");
        return [sep, pillEl];
      }),
    );
}
