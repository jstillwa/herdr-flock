// Global role memory tab synchronization, budget validation, saving, and rendering.

import { div } from "gpui-kit";
import { v_flex, h_flex, Editor } from "gpui-base";
import { checking } from "herdr";
import { makeSleepOpts } from "../../client_transport.js";
import { setField, runBusy } from "../ui.js";
import { createAutoSaveBuckets } from "./form.js";

export const ROLE_MEMORY_CHAR_LIMIT = 4000;

export function isSummarizedAgentState(rec) {
  return Boolean(
    rec &&
    rec.summarized &&
    typeof rec.memory_md !== "string",
  );
}

export function makeStateLoadedKey(slug, scope, rec) {
  const effScope = scope || "global";
  if (isSummarizedAgentState(rec)) {
    return `${slug}::${effScope}::${rec?.updated_at || ""}::summary:${rec?.memory_chars || 0}`;
  }
  return `${slug}::${effScope}::${rec?.updated_at || ""}::${(rec?.memory_md || "").length}`;
}

export function resolveStateScope(ed, state, _opts = {}) {
  const list = Array.isArray(state?.agentStates) ? state.agentStates : [];
  const slugChanged = ed.slug !== ed.stateAgentSlug;
  const rec = list.find((s) => s?.agent === ed.slug && (s?.scope || "global") === "global") || null;
  return { scope: "global", rec, slugChanged };
}

export function syncAgentStateEditors(ed, state, opts = {}) {
  if (!ed || ed.isNew || !ed.slug) return;
  const resolved = resolveStateScope(ed, state, opts);
  const scope = "global";
  const slugChanged = resolved.slugChanged;
  const rec = (
    opts?.loadedRec &&
    opts.loadedRec.agent === ed.slug &&
    (opts.loadedRec.scope || "global") === "global"
  )
    ? opts.loadedRec
    : resolved.rec;

  if (slugChanged) {
    ed.stateAgentSlug = ed.slug;
    ed.memoryDirty = false;
    ed.stateLoadedKey = "";
    ed.stateLoading = false;
    ed.stateLoadError = "";
    ed.stateLoadFailedKey = "";
    ed.stateScope = scope;
  } else if (ed.stateScope !== scope) {
    ed.stateScope = scope;
    ed.stateLoadedKey = "";
    ed.stateLoading = false;
    ed.stateLoadError = "";
    ed.stateLoadFailedKey = "";
  }

  const key = makeStateLoadedKey(ed.slug, scope, rec);
  if (isSummarizedAgentState(rec)) {
    if (slugChanged) {
      ed.memoryEditorSynced = false;
    }
    if (!ed.memoryDirty) {
      ed.stateLoadedKey = key;
    }
    return;
  }

  const keyChanged = ed.stateLoadedKey !== key;

  const prevHydrating = Boolean(ed._hydrating);
  ed._hydrating = true;
  try {
    if (!ed.memoryDirty) {
      const nextMemory = String(rec?.memory_md || "").replace(/\r\n/g, "\n");
      if (ed.mode === "memory") {
        if (keyChanged || !ed.memoryEditorSynced) {
          setField(ed, "memoryVal", ed.memoryEditor, nextMemory, { normalizeNewlines: true });
          ed.memoryEditorSynced = true;
        }
      } else if (keyChanged && ed.memoryVal !== nextMemory) {
        ed.memoryVal = nextMemory;
        ed.memoryEditorSynced = false;
      }
    }
  } finally {
    ed._hydrating = prevHydrating;
  }

  if (!ed.memoryDirty) {
    ed.stateLoadedKey = key;
  }
}

export function getStateHydrationKey(ed, state, opts = {}) {
  if (!ed || ed.isNew || !ed.slug) return "";
  const { rec, slugChanged } = resolveStateScope(ed, state, opts);
  const isMemoryTab = ed.mode === "memory";
  const summaryKey = `${ed.slug}::global::${rec?.updated_at || ""}`;
  if (isMemoryTab && isSummarizedAgentState(rec)) {
    if (ed.stateLoadFailedKey === summaryKey) return "";
    return `fetch::${summaryKey}::memory`;
  }
  const baseKey = makeStateLoadedKey(ed.slug, "global", rec);
  const activeNeedsSync = ed.mode === "memory" && !ed.memoryDirty && !ed.memoryEditorSynced;
  if (!slugChanged && ed.stateScope === "global" && ed.stateLoadedKey === baseKey && !activeNeedsSync) return "";
  return `${baseKey}::${ed.mode}::${activeNeedsSync ? "sync" : "meta"}`;
}

export async function hydrateAgentStateForEditor(view, ed, state, opts = {}, asyncCx = null) {
  if (!ed || ed.isNew || !ed.slug) return;
  const { rec, slugChanged } = resolveStateScope(ed, state, opts);
  if (ed.mode === "memory" && isSummarizedAgentState(rec) && typeof view?.client?.getAgentState === "function") {
    const myLoadSeq = ed.loadSeq || 0;
    const myScopeSeq = ed.stateScopeSeq || 0;
    const targetSlug = ed.slug;
    const summaryKey = `${targetSlug}::global::${rec?.updated_at || ""}`;
    if (slugChanged || ed.stateAgentSlug !== targetSlug || ed.stateScope !== "global") {
      syncAgentStateEditors(ed, state, opts);
    }
    ed.stateLoading = true;
    ed.stateLoadError = "";
    asyncCx?.notify?.();
    try {
      const fullRec = await view.client.getAgentState(
        targetSlug,
        "global",
        makeSleepOpts(asyncCx),
      );
      if (
        (ed.loadSeq || 0) !== myLoadSeq ||
        (ed.stateScopeSeq || 0) !== myScopeSeq ||
        ed.isNew ||
        ed.slug !== targetSlug
      ) {
        return;
      }
      ed.stateLoading = false;
      ed.stateLoadError = "";
      ed.stateLoadFailedKey = "";
      syncAgentStateEditors(ed, view.client?.state || state, { ...opts, loadedRec: fullRec });
    } catch (err) {
      if (
        (ed.loadSeq || 0) !== myLoadSeq ||
        (ed.stateScopeSeq || 0) !== myScopeSeq ||
        ed.isNew ||
        ed.slug !== targetSlug
      ) {
        return;
      }
      ed.stateLoading = false;
      ed.stateLoadFailedKey = summaryKey;
      ed.stateLoadError = String(err?.message || err || "Failed to load role memory");
    }
    return;
  }
  syncAgentStateEditors(ed, state, opts);
}

export function scheduleStateEditorSync(view, cx, state, opts = {}) {
  const ed = opts?.ed || view?.agentEd;
  if (!ed || !ed._stateHydrator) return;
  ed._stateHydrator(cx, state, opts);
}

export function saveAgentStateTab(view, cx, _kind = "memory", opts = {}) {
  if (checking()) return;
  const ed = opts?.ed || view?.agentEd;
  if (!ed || ed.busy || ed.stateLoading || ed.stateLoadError || ed.isNew || !ed.slug) return;
  const slug = ed.slug;
  const value = (ed.memoryEditorSynced && ed.memoryEditor) ? ed.memoryEditor.value() : ed.memoryVal;
  if (value.length > ROLE_MEMORY_CHAR_LIMIT) {
    ed.error = `Role memory exceeds ${ROLE_MEMORY_CHAR_LIMIT} chars (${value.length}); rewrite tighter instead of appending.`;
    ed.status = "";
    cx?.notify?.();
    return;
  }

  const bucketKey = "memory";
  const targetRev = ed.autoSaveBuckets?.[bucketKey]?.rev || 0;
  const myLoadSeq = ed.loadSeq || 0;
  const myScopeSeq = ed.stateScopeSeq || 0;

  runBusy(
    cx,
    ed,
    {
      isActive: () => (
        (ed.loadSeq || 0) === myLoadSeq &&
        (ed.stateScopeSeq || 0) === myScopeSeq &&
        !ed.isNew &&
        ed.slug === slug
      ),
    },
    async (_asyncCx, sleepOpts) => {
      const saved = await view.client.saveAgentState(
        slug,
        { project: "global", memory_md: value },
        sleepOpts,
      );
      if (
        (ed.loadSeq || 0) !== myLoadSeq ||
        (ed.stateScopeSeq || 0) !== myScopeSeq ||
        ed.isNew ||
        ed.slug !== slug
      ) {
        view.bumpRefresh();
        return;
      }
      if (!ed.autoSaveBuckets) ed.autoSaveBuckets = createAutoSaveBuckets();
      const b = ed.autoSaveBuckets[bucketKey];
      if (b) {
        b.savedRev = Math.max(b.savedRev || 0, targetRev);
        b.failedRev = 0;
      }
      ed.memoryVal = value;
      if (!b || b.rev === targetRev) ed.memoryDirty = false;
      ed.memoryEditorSynced = true;
      if (!ed.memoryDirty) {
        ed.stateLoadedKey = makeStateLoadedKey(slug, "global", saved);
      }
      ed.status = `Saved role memory for ${slug}`;
      view.bumpRefresh();
    },
  );
}

export function renderAgentStateTab(ed, t, _state, opts = {}) {
  const pfx = ed.prefix;
  const compact = Boolean(opts.compact);
  const currentText = (ed.memoryEditorSynced && ed.memoryEditor)
    ? String(ed.memoryEditor.value() || "")
    : String(ed.memoryVal || "");
  const charCount = currentText.length;
  const overBudget = charCount > ROLE_MEMORY_CHAR_LIMIT;

  return v_flex()
    .flex_1()
    .min_h(0)
    .gap(8)
    .child(
      h_flex()
        .id(`${pfx}-ed-scope-bar`)
        .flex_none()
        .gap(8)
        .items_center()
        .child(
          div()
            .id(`${pfx}-ed-memory-scope-pill`)
            .px(6)
            .py(2)
            .rounded(4)
            .bg(t.raised)
            .border_1()
            .border_color(t.border)
            .text_size(10.5)
            .font_semibold()
            .text_color(t.muted)
            .child("global"),
        )
        .child(
          div()
            .flex_1()
            .min_w(0)
            .truncate()
            .text_size(10.5)
            .text_color(t.dim)
            .child("Current cross-project operating knowledge; rewrite whole, never append."),
        )
        .child(
          div()
            .id(`${pfx}-ed-memory-budget`)
            .flex_none()
            .text_size(10.5)
            .font_semibold()
            .text_color(overBudget ? t.blocked : t.dim)
            .child(`${charCount} / ${ROLE_MEMORY_CHAR_LIMIT} chars`),
        )
        .when(Boolean(ed.stateLoading), (el) =>
          el.child(div().id(`${pfx}-ed-state-loading`).text_size(11).text_color(t.dim).child("Loading full memory...")),
        ),
    )
    .when(Boolean(ed.stateLoadError), (el) =>
      el.child(
        div()
          .id(`${pfx}-ed-state-load-error`)
          .px(8)
          .py(6)
          .rounded(6)
          .border_1()
          .bg(t.blocked + "18")
          .border_color(t.blocked + "50")
          .text_size(11)
          .text_color(t.blocked)
          .child(ed.stateLoadError),
      ),
    )
    .child(
      div()
        .id(`${pfx}-ed-memory-container`)
        .flex_1()
        .min_h(compact ? 300 : 360)
        .w_full()
        .rounded(7)
        .overflow_hidden()
        .border_1()
        .border_color(t.border)
        .bg(t.background)
        .child(Editor.new(ed.memoryEditor).size_full()),
    );
}
