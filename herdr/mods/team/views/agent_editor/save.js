// Agent profile save, debounced auto-save, and delete flows.

import { checking } from "herdr";
import { makeSleepOpts } from "../../client_transport.js";
import { runBusy } from "../ui.js";
import {
  SLUG_RE,
  createAutoSaveBuckets,
  bucketForMode,
  validateEditorFormData,
} from "./form.js";
import { ROLE_MEMORY_CHAR_LIMIT, makeStateLoadedKey } from "./state_tabs.js";
import { loadAgentIntoEditor } from "./load.js";

export function saveCurrentAgent(view, cx, opts = {}) {
  if (checking()) return;
  const ed = opts?.ed || view?.agentEd;
  if (!ed || ed.busy || ed.converting) return;

  const isRaw = ed.mode === "raw";
  let formData = null;
  let rawText = "";
  if (isRaw) {
    rawText = (ed.rawEditorSynced && ed.rawEditor) ? ed.rawEditor.value() : ed.rawMarkdownVal;
  } else {
    const check = validateEditorFormData(ed);
    if (!check.ok) { ed.error = check.error; ed.status = ""; cx.notify(); return; }
    formData = check.data;
  }

  const myLoadSeq = ed.loadSeq || 0;
  const startIsNew = Boolean(ed.isNew);
  const startSlug = String(ed.slug || "").trim();
  runBusy(
    cx,
    ed,
    { isActive: () => (ed.loadSeq || 0) === myLoadSeq },
    async (_asyncCx, sleepOpts) => {
      let targetSlug = "";
      let payload = {};
      if (isRaw) {
        const conv = await view.client.convertAgentProfile(
          { mode: "from_markdown", markdown: rawText },
          sleepOpts,
        );
        const parsedSlug = String(conv?.profile?.slug || "").trim();
        targetSlug = startIsNew ? parsedSlug : (startSlug || parsedSlug);
        if (!SLUG_RE.test(targetSlug)) {
          throw new Error(`Invalid slug '${targetSlug}' (must match ^[a-z0-9-]{1,32}$)`);
        }
        payload = { markdown: rawText };
      } else {
        targetSlug = formData.slug;
        payload = { data: formData };
      }

      const savedAgent = await view.client.saveAgentProfile(targetSlug, payload, sleepOpts);
      const resolvedSaved = (savedAgent && savedAgent.slug) ? savedAgent : { ...(savedAgent || {}), slug: targetSlug };
      if (Array.isArray(view.client?.state?.agentProfiles) && resolvedSaved.slug) {
        const list = view.client.state.agentProfiles;
        const idx = list.findIndex((p) => p?.slug === resolvedSaved.slug);
        if (idx >= 0) list[idx] = resolvedSaved;
        else list.push(resolvedSaved);
        view.client.localMutationSeq = (view.client.localMutationSeq || 0) + 1;
      }
      if ((ed.loadSeq || 0) !== myLoadSeq) {
        if (typeof view.refreshHubAfterMutation === "function") {
          await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
        } else {
          view.bumpRefresh();
        }
        return;
      }
      ed.status = savedAgent?._mirrorWarning
        ? `Saved on hub (local mirror warning: ${savedAgent._mirrorWarning})`
        : "Saved & synced to hub + local";
      loadAgentIntoEditor(view, resolvedSaved, false, { ...opts, ed, preserveFeedback: true, preserveStateTabs: true });
      if (opts.onSaved) await opts.onSaved(resolvedSaved, sleepOpts);
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
  );
}

async function persistAutoSavePayload(view, ed, targetSlug, targetMode, sleepOpts) {
  if (targetMode === "memory") {
    const value = (ed.memoryEditorSynced && ed.memoryEditor) ? ed.memoryEditor.value() : ed.memoryVal;
    if (value.length > ROLE_MEMORY_CHAR_LIMIT) {
      throw new Error(
        `Role memory exceeds ${ROLE_MEMORY_CHAR_LIMIT} chars (${value.length}); rewrite tighter instead of appending.`,
      );
    }
    const saved = await view.client.saveAgentState(
      targetSlug,
      { project: "global", memory_md: value },
      sleepOpts,
    );
    return { kind: "memory", scope: "global", value, saved };
  }
  let payload;
  if (targetMode === "raw") {
    const rawText = (ed.rawEditorSynced && ed.rawEditor) ? ed.rawEditor.value() : ed.rawMarkdownVal;
    const conv = await view.client.convertAgentProfile(
      { mode: "from_markdown", markdown: rawText },
      sleepOpts,
    );
    const parsedSlug = String(conv?.profile?.slug || "").trim();
    if (parsedSlug && parsedSlug !== targetSlug) {
      throw new Error(`Slug in frontmatter ('${parsedSlug}') must match '${targetSlug}'`);
    }
    payload = { markdown: rawText };
  } else {
    const check = validateEditorFormData(ed);
    if (!check.ok) throw new Error(check.error);
    payload = { data: check.data };
  }
  const savedAgent = await view.client.saveAgentProfile(targetSlug, payload, sleepOpts);
  return { kind: targetMode, savedAgent };
}

export function scheduleAutoSave(view, cx, opts = {}) {
  if (checking() || !cx || typeof cx.spawn !== "function") return;
  const ed = opts?.ed || view?.agentEd;
  if (!ed || !opts.autoSave || ed.isNew || !ed.slug || ed.busy || ed.converting || ed.stateLoading || ed.stateLoadError) return;
  if (!ed.autoSaveBuckets) ed.autoSaveBuckets = createAutoSaveBuckets();
  const targetMode = ed.mode;
  const bucketKey = bucketForMode(targetMode);
  const bucket = ed.autoSaveBuckets[bucketKey];
  if (!bucket) return;
  const targetRev = bucket.rev;
  if (targetRev <= bucket.savedRev) return;
  if (bucket.scheduledRev === targetRev || bucket.failedRev === targetRev) return;

  const targetSlug = ed.slug;
  const mySeq = ++ed.autoSaveSeq;
  const myLoadSeq = ed.loadSeq || 0;
  bucket.scheduledRev = targetRev;

  cx.spawn(async (asyncCx) => {
    if (typeof asyncCx?.sleep === "function") {
      await asyncCx.sleep(600);
    }
    const curBucket = ed.autoSaveBuckets?.[bucketKey];
    if (
      ed.autoSaveSeq !== mySeq ||
      (ed.loadSeq || 0) !== myLoadSeq ||
      !curBucket ||
      curBucket.rev !== targetRev ||
      ed.isNew ||
      ed.slug !== targetSlug ||
      ed.mode !== targetMode ||
      ed.busy ||
      ed.converting
    ) {
      return;
    }

    const sleepOpts = makeSleepOpts(asyncCx);
    ed.busy = true;
    ed.error = "";
    asyncCx.notify();

    try {
      const res = await persistAutoSavePayload(view, ed, targetSlug, targetMode, sleepOpts);
      if ((ed.loadSeq || 0) !== myLoadSeq || ed.isNew || ed.slug !== targetSlug) {
        if (typeof view.refreshHubAfterMutation === "function") {
          await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
        } else {
          view.bumpRefresh();
        }
        return;
      }
      const liveBucket = ed.autoSaveBuckets?.[bucketKey];
      if (!liveBucket) {
        if (typeof view.refreshHubAfterMutation === "function") {
          await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
        } else {
          view.bumpRefresh();
        }
        return;
      }
      liveBucket.savedRev = Math.max(liveBucket.savedRev || 0, targetRev);
      const isLatestRev = liveBucket.rev === targetRev;
      if (res.kind === "memory") {
        if (isLatestRev) {
          ed.memoryVal = res.value;
          ed.memoryDirty = false;
          ed.memoryEditorSynced = true;
          if (!ed.memoryDirty) {
            ed.stateLoadedKey = makeStateLoadedKey(targetSlug, "global", res.saved);
          }
          ed.status = "Auto-saved & synced";
        }
      } else {
        const savedAgent = res.savedAgent;
        const resolvedSaved = (savedAgent && savedAgent.slug)
          ? savedAgent
          : { ...(savedAgent || {}), slug: targetSlug };
        if (Array.isArray(view.client?.state?.agentProfiles) && resolvedSaved.slug) {
          const list = view.client.state.agentProfiles;
          const idx = list.findIndex((p) => p?.slug === resolvedSaved.slug);
          if (idx >= 0) list[idx] = resolvedSaved;
          else list.push(resolvedSaved);
          view.client.localMutationSeq = (view.client.localMutationSeq || 0) + 1;
        }
        if (isLatestRev) {
          ed.status = savedAgent?._mirrorWarning
            ? `Auto-saved on hub (local mirror warning: ${savedAgent._mirrorWarning})`
            : "Auto-saved & synced";
          loadAgentIntoEditor(view, resolvedSaved, false, {
            ...opts,
            ed,
            preserveFeedback: true,
            preserveStateTabs: true,
          });
          if (opts.onSaved) await opts.onSaved(resolvedSaved, sleepOpts);
        }
      }
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    } catch (e) {
      if ((ed.loadSeq || 0) !== myLoadSeq || ed.isNew || ed.slug !== targetSlug) {
        return;
      }
      const liveBucket = ed.autoSaveBuckets?.[bucketKey];
      if (liveBucket) liveBucket.failedRev = targetRev;
      ed.error = String(e?.detail || e?.message || e);
    } finally {
      if ((ed.loadSeq || 0) === myLoadSeq) {
        ed.busy = false;
      }
      asyncCx.notify();
    }
  });
}

export function deleteCurrentAgent(view, cx, opts = {}) {
  if (checking()) return;
  const ed = opts?.ed || view?.agentEd;
  if (!ed || ed.busy || ed.isNew || !ed.slug) return;
  if (!ed.confirmDelete) { ed.confirmDelete = true; cx.notify(); return; }

  const slugToDelete = ed.slug;
  const myLoadSeq = ed.loadSeq || 0;
  ed.confirmDelete = false;
  runBusy(
    cx,
    ed,
    { isActive: () => (ed.loadSeq || 0) === myLoadSeq },
    async (_asyncCx, sleepOpts) => {
      await view.client.deleteAgentProfile(slugToDelete, sleepOpts);
      if ((ed.loadSeq || 0) !== myLoadSeq || ed.isNew || ed.slug !== slugToDelete) {
        if (typeof view.refreshHubAfterMutation === "function") {
          await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
        } else {
          view.bumpRefresh();
        }
        return;
      }
      if (ed.prevSlug === slugToDelete) ed.prevSlug = "";
      ed.status = `Deleted '${slugToDelete}' & synced`;
      if (opts.onDeleted) opts.onDeleted(slugToDelete);
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
  );
}

export function cancelCurrentAgent(view, cx, state, opts = {}) {
  if (checking()) return;
  const ed = opts?.ed || view?.agentEd;
  if (!ed || !ed.isNew || ed.busy || ed.converting) return;
  const isDirty = Boolean(ed.formDirty || ed.rawDirty || ed.memoryDirty);
  if (isDirty && !ed.confirmDiscard) {
    ed.confirmDiscard = true;
    cx?.notify?.();
    return;
  }

  if (ed.creatingForTerminal || opts.restorePrevious === false) {
    ed.creatingForTerminal = "";
    ed.drawerLinkError = "";
    ed.memoryDirty = false;
    loadAgentIntoEditor(view, null, false, { ...opts, ed });
    if (typeof opts.onCancel === "function") opts.onCancel(null);
    cx?.notify?.();
    return;
  }

  const snap = typeof view?.client?.snapshot === "function" ? view.client.snapshot() : null;
  const latestProfiles = Array.isArray(state?.agentProfiles) && state.agentProfiles.length > 0
    ? state.agentProfiles
    : (Array.isArray(snap?.agentProfiles)
      ? snap.agentProfiles
      : (Array.isArray(view?.client?.state?.agentProfiles) ? view.client.state.agentProfiles : []));
  const target = (ed.prevSlug && latestProfiles.find((p) => p.slug === ed.prevSlug))
    || latestProfiles[0]
    || null;
  ed.memoryDirty = false;
  loadAgentIntoEditor(view, target, false, { ...opts, ed });
  if (typeof opts.onCancel === "function") opts.onCancel(target);
  cx?.notify?.();
}
