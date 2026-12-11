// Bounded parallel batch execution and live per-target progress row renderer.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { iconPath } from "../helpers.js";

export async function runBoundedBatch(items, concurrency, workerFn) {
  const list = Array.isArray(items) ? items : [];
  if (list.length === 0) return [];
  const cap = Math.max(1, Math.min(list.length, Number(concurrency) || 4));
  const out = new Array(list.length);
  let nextIdx = 0;

  async function worker() {
    while (true) {
      const idx = nextIdx;
      nextIdx += 1;
      if (idx >= list.length) break;
      out[idx] = await workerFn(list[idx], idx);
    }
  }

  const workers = [];
  for (let i = 0; i < cap; i++) {
    workers.push(worker());
  }
  await Promise.all(workers);
  return out;
}

export function initProgressRows(resolved, excluded, waitingDetail = "Waiting...") {
  const rows = [];
  for (const item of Array.isArray(resolved) ? resolved : []) {
    rows.push({
      name: item.name,
      address: item.target?.address || item.address || item.hcTarget || "",
      status: "pending",
      ok: false,
      queued: false,
      detail: waitingDetail,
    });
  }
  for (const item of Array.isArray(excluded) ? excluded : []) {
    rows.push({
      name: item.name,
      address: item.address || "",
      status: "excluded",
      ok: false,
      queued: false,
      detail: item.reason,
    });
  }
  return rows;
}

export function countProgressDone(rows) {
  const list = Array.isArray(rows) ? rows : [];
  const resolvedRows = list.filter((r) => r && r.status !== "excluded");
  const done = resolvedRows.filter((r) => r.status !== "pending" && r.status !== "running").length;
  return { done, total: resolvedRows.length };
}

function progressBadgeMeta(t, status, activeLabel = "Working...", okLabel = "Sent") {
  if (status === "running") return { label: activeLabel, color: t.working, spin: true };
  if (status === "pending") return { label: "Waiting", color: t.muted, spin: false };
  if (status === "queued") return { label: "Queued", color: t.accent, spin: false };
  if (status === "ok") return { label: okLabel, color: t.done, spin: false };
  if (status === "excluded") return { label: "Excluded", color: t.working, spin: false };
  return { label: "Failed", color: t.blocked, spin: false };
}

export function renderBulkProgressRows(t, idPrefix, rows, opts = {}) {
  const list = Array.isArray(rows) ? rows : [];
  if (list.length === 0) return null;
  const activeLabel = opts.activeLabel || "Sending...";
  const okLabel = opts.okLabel || "Sent";
  const maxH = opts.maxH ?? 130;

  return v_flex()
    .id(idPrefix)
    .max_h(maxH)
    .p(6)
    .gap(3)
    .rounded(6)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .overflow_y_scrollbar()
    .children(
      list.map((r, idx) => {
        const meta = progressBadgeMeta(t, r.status, activeLabel, okLabel);
        return h_flex()
          .id(`${opts.rowPrefix || idPrefix.replace(/s$/, "")}-${idx}`)
          .flex_none()
          .gap(6)
          .items_center()
          .text_size(10.5)
          .child(
            h_flex()
              .px(5)
              .py(1)
              .gap(4)
              .flex_none()
              .items_center()
              .rounded(4)
              .bg(meta.color + "22")
              .text_color(meta.color)
              .font_semibold()
              .when(meta.spin, (el) =>
                el.child(svg(iconPath("spinner")).size(9.5).flex_none().text_color(meta.color).spin(900)),
              )
              .child(meta.label),
          )
          .child(div().font_semibold().text_color(t.foreground).child(r.name))
          .child(div().flex_1().min_w(0).truncate().text_color(r.status === "failed" ? t.blocked : t.muted).child(r.detail));
      }),
    );
}
