// Pure helpers for normalizing and merging hub run_events records.

import { parseTsMs } from "./time.js";

export function payloadOf(ev) {
  if (ev?.payload_data && typeof ev.payload_data === "object") return ev.payload_data;
  if (typeof ev?.payload === "string" && ev.payload.trim()) {
    try {
      const parsed = JSON.parse(ev.payload);
      if (parsed && typeof parsed === "object") return parsed;
    } catch {
      return {};
    }
  }
  return {};
}

export function mergeRunEvents(snapshotEvents = [], extraEvents = []) {
  const snap = Array.isArray(snapshotEvents) ? snapshotEvents : [];
  const extra = Array.isArray(extraEvents) ? extraEvents : [];
  if (extra.length === 0) {
    if (snap.length === 0) return [];
    let sortedUnique = true;
    let prevId = 0;
    for (let i = 0; i < snap.length; i += 1) {
      const ev = snap[i];
      const n = Number(ev?.id);
      if (!ev || typeof ev !== "object" || !Number.isFinite(n) || n <= prevId) {
        sortedUnique = false;
        break;
      }
      prevId = n;
    }
    if (sortedUnique) return snap;
  }
  const byKey = new Map();
  const add = (ev) => {
    if (!ev || typeof ev !== "object") return;
    const key = ev.id !== undefined && ev.id !== null && ev.id !== ""
      ? `id:${ev.id}`
      : `raw:${ev.run_id || ""}:${ev.ts || ""}:${ev.kind || ""}`;
    const prev = byKey.get(key);
    byKey.set(key, prev ? { ...prev, ...ev } : ev);
  };
  for (const ev of snap) add(ev);
  for (const ev of extra) add(ev);

  const list = Array.from(byKey.values());
  list.sort((a, b) => {
    const aId = Number(a.id);
    const bId = Number(b.id);
    if (Number.isFinite(aId) && Number.isFinite(bId) && aId !== bId && aId > 0 && bId > 0) {
      return aId - bId;
    }
    const ta = parseTsMs(a.ts) ?? 0;
    const tb = parseTsMs(b.ts) ?? 0;
    if (ta !== tb) return ta - tb;
    const ka = String(a.kind || "");
    const kb = String(b.kind || "");
    return ka < kb ? -1 : (ka > kb ? 1 : 0);
  });
  return list;
}
