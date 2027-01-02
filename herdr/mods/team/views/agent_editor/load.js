// Agent profile hydration and form loading helpers.

import { HARNESSES } from "../../constants.js";
import { setField } from "../ui.js";
import {
  VALID_THINKING_LEVELS,
  KEEP_MODES,
  GROUP_NAMES,
  createAutoSaveBuckets,
  formatArgvText,
} from "./form.js";

function fastTextHash(str) {
  const s = String(str || "");
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return `${s.length}:${(h >>> 0).toString(16)}`;
}

export function makeAgentLoadKey(profile, isNew = false) {
  const p = profile || {};
  const slug = String(p.slug || p.name || "");
  const mdSource = typeof p.markdown === "string" && p.markdown
    ? p.markdown.replace(/\r\n/g, "\n")
    : JSON.stringify(p);
  return `${slug}::${Boolean(isNew)}::${fastTextHash(mdSource)}`;
}

function syncRawMarkdown(ed, md, { allowModeFallback = false } = {}) {
  ed.originalMarkdown = md;
  if (ed.mode === "raw" && md) {
    setField(ed, "rawMarkdownVal", ed.rawEditor, md, { normalizeNewlines: true });
    ed.rawEditorSynced = true;
  } else {
    if (allowModeFallback && ed.mode === "raw") ed.mode = "form";
    ed.rawMarkdownVal = md;
    ed.rawEditorSynced = false;
  }
}

function applyDetailFields(ed, profile, { onlyDefined = false } = {}) {
  const p = profile || {};
  const textFields = [
    ["role_definition", "roleDefVal", ed.roleDefInput],
    ["body", "bodyVal", ed.bodyInput],
    ["custom_instructions", "customInstrVal", ed.customInstrInput],
  ];
  for (const [srcKey, valKey, inp] of textFields) {
    if (!onlyDefined || p[srcKey] !== undefined) {
      setField(ed, valKey, inp, p[srcKey] || "", { normalizeNewlines: true });
    }
  }
  if (!onlyDefined || Array.isArray(p.extra_args)) {
    ed.extraArgsOrig = Array.isArray(p.extra_args) ? p.extra_args.map((a) => String(a)) : [];
    ed.extraArgsDirty = false;
    setField(ed, "extraArgsVal", ed.extraArgsInput, formatArgvText(ed.extraArgsOrig), { normalizeNewlines: true });
  }
}

export function applyProfileToForm(ed, profile) {
  const p = profile || {};
  const slug = String(p.slug || p.name || "").trim();
  ed.slug = slug;
  ed.harness = HARNESSES.includes(p.harness) ? p.harness : "claude";
  const rawThinking = p.thinking ?? p.effort ?? p.reasoning_effort ?? "";
  const cleanThinking = typeof rawThinking === "string" ? rawThinking.trim().toLowerCase() : "";
  ed.thinking = VALID_THINKING_LEVELS.includes(cleanThinking) ? cleanThinking : "";
  ed.defaultMachine = p.default_machine === null || p.default_machine === undefined ? "" : String(p.default_machine);
  ed.keepWorktree = KEEP_MODES.includes(p.keep_worktree) ? p.keep_worktree : "on_dirty";
  ed.policy = p.policy || "none";
  ed.bypassPermissions = Boolean(p.bypass_permissions ?? p.bypassPermissions);
  ed.enforceGroups = Boolean(p.enforce_groups ?? p.enforceGroups);

  const grpState = { read: false, edit: false, command: false, mcp: false };
  let editRegex = "";
  let editDesc = "";
  const extraEditOpts = {};
  const groupOptsByName = {};
  for (const g of Array.isArray(p.groups) ? p.groups : []) {
    if (typeof g === "string") {
      if (GROUP_NAMES.includes(g)) grpState[g] = true;
    } else if (Array.isArray(g) && g.length === 2 && typeof g[0] === "string") {
      const [name, rawOpts] = g;
      const gOpts = rawOpts && typeof rawOpts === "object" ? rawOpts : {};
      if (GROUP_NAMES.includes(name)) grpState[name] = true;
      if (name === "edit") {
        editRegex = String(gOpts.fileRegex || "");
        editDesc = String(gOpts.description || "");
        for (const [k, v] of Object.entries(gOpts)) {
          if (k !== "fileRegex" && k !== "description") extraEditOpts[k] = v;
        }
      } else {
        groupOptsByName[name] = { ...gOpts };
      }
    }
  }
  ed.groups = grpState;
  ed.extraEditOpts = extraEditOpts;
  ed.groupOptsByName = groupOptsByName;

  ed.folderMenuOpen = false;
  if (ed.modelPicker) {
    ed.modelPicker.modelMenuOpen = false;
    ed.modelPicker.thinkingMenuOpen = false;
  }
  const normPairs = [
    ["slugVal", ed.slugInput, slug], ["displayNameVal", ed.displayNameInput, p.display_name || p.name || slug],
    ["folderVal", ed.folderInput, p.folder || ""], ["modelVal", ed.modelInput, p.model || "sonnet"],
    ["roleVal", ed.roleInput, p.role || "Worker"], ["maxHopsVal", ed.maxHopsInput, String(p.max_hops ?? 20)],
    ["editRegexVal", ed.editRegexInput, editRegex], ["editDescVal", ed.editDescInput, editDesc],
    ["descriptionVal", ed.descriptionInput, p.description || ""], ["whenToUseVal", ed.whenToUseInput, p.when_to_use || ""],
  ];
  const prevHydrating = Boolean(ed._hydrating);
  ed._hydrating = true;
  try {
    for (const [k, inp, val] of normPairs) setField(ed, k, inp, val, { normalizeNewlines: true });
    applyDetailFields(ed, p);
  } finally {
    ed._hydrating = prevHydrating;
  }
}

const NEW_AGENT_DEFAULTS = {
  slug: "", display_name: "", folder: "", harness: "claude", model: "sonnet",
  thinking: "", role: "Worker", keep_worktree: "on_dirty", max_hops: 20,
  bypass_permissions: false, enforce_groups: false, groups: ["read", "edit", "command"], extra_args: [],
  description: "", when_to_use: "", role_definition: "", body: "", custom_instructions: "",
};

export function loadAgentIntoEditor(owner, profile, isNew = false, opts = {}) {
  const ed = opts?.ed || owner?.agentEd || (owner?.mode && owner?.slugInput ? owner : null);
  if (!ed) return;
  if (!ed.isNew && ed.hasLoadedProfile && ed.slug) {
    ed.prevSlug = ed.slug;
  }
  ed._loadHydrator?.clear();
  ed._modeHydrator?.clear();
  ed._stateHydrator?.clear();
  ed.convertSeq = (ed.convertSeq || 0) + 1;
  ed.loadSeq = (ed.loadSeq || 0) + 1;
  ed.stateScopeSeq = (ed.stateScopeSeq || 0) + 1;
  ed.busy = false;
  ed.converting = false;
  ed.pendingMode = "";

  const defaults = {
    ...NEW_AGENT_DEFAULTS,
    default_machine: owner?.client?.config?.default_machine || opts?.defaultMachine || "local",
  };
  const source = isNew ? (profile ? { ...defaults, ...profile } : defaults) : (profile || {});
  const nextSlug = String(source.slug || source.name || "").trim();
  const isDifferentAgent = Boolean(isNew) || !ed.hasLoadedProfile || ed.slug !== nextSlug;
  const resetAllBuckets = isDifferentAgent || (!opts.preserveFeedback && !opts.preserveStateTabs);

  ed.isNew = Boolean(isNew);
  ed.hasLoadedProfile = !isNew && Boolean(profile?.slug);
  if (ed.hasLoadedProfile && nextSlug) {
    ed.prevSlug = nextSlug;
  }
  ed.confirmDelete = false;
  ed.confirmDiscard = false;
  if (isDifferentAgent && ed.modelPicker) {
    ed.modelPicker.customMode = false;
  }
  if (!ed.autoSaveBuckets) ed.autoSaveBuckets = createAutoSaveBuckets();
  if (resetAllBuckets) {
    ed.autoSaveBuckets = createAutoSaveBuckets();
  } else {
    ed.autoSaveBuckets.profile = { rev: 0, savedRev: 0, scheduledRev: 0, failedRev: 0 };
    if (!ed.memoryDirty) {
      ed.autoSaveBuckets.memory = { rev: 0, savedRev: 0, scheduledRev: 0, failedRev: 0 };
    }
  }
  ed.autoSaveSeq = (ed.autoSaveSeq || 0) + 1;
  if (!opts.preserveFeedback) { ed.error = ""; ed.status = ""; }

  const needsFullFetch = Boolean(
    !isNew &&
    source?.summarized === true &&
    !source?.markdown &&
    nextSlug &&
    typeof owner?.client?.getAgent === "function",
  );
  ed.originalContentHash = isNew ? "" : String(source?.content_hash || "");
  ed.profileLoading = needsFullFetch;
  ed.profileLoadError = "";

  const prevHydrating = Boolean(ed._hydrating);
  ed._hydrating = true;
  try {
    applyProfileToForm(ed, source);

    const md = typeof source.markdown === "string" ? source.markdown.replace(/\r\n/g, "\n") : "";
    syncRawMarkdown(ed, md, { allowModeFallback: !needsFullFetch });
  } finally {
    ed._hydrating = prevHydrating;
  }
  ed.formDirty = false;
  ed.rawDirty = false;

  if (needsFullFetch) {
    const reqLoadSeq = ed.loadSeq;
    const isCurrent = () => ed.loadSeq === reqLoadSeq && !ed.isNew && ed.slug === nextSlug;
    const loadFull = async (notifyCx) => {
      try {
        const full = await owner.client.getAgent(nextSlug);
        if (!isCurrent()) return;
        ed.profileLoading = false;
        ed.profileLoadError = "";
        hydrateFullProfileIntoEditor(ed, full, nextSlug, reqLoadSeq);
      } catch (err) {
        if (!isCurrent()) return;
        ed.profileLoading = false;
        ed.profileLoadError = String(err?.message || "Failed to load full agent profile");
      } finally {
        if (isCurrent() && typeof notifyCx?.notify === "function") notifyCx.notify();
      }
    };
    if (opts?.cx && typeof opts.cx.spawn === "function") {
      opts.cx.spawn((asyncCx) => loadFull(asyncCx));
    } else {
      loadFull(opts?.cx || null);
    }
  }
}

function hydrateFullProfileIntoEditor(ed, full, expectedSlug, expectedLoadSeq) {
  if (!full || typeof full !== "object") return;
  if (
    ed.loadSeq !== expectedLoadSeq ||
    ed.isNew ||
    ed.slug !== expectedSlug ||
    ed.formDirty ||
    ed.rawDirty ||
    ed.memoryDirty ||
    ed.extraArgsDirty
  ) {
    return;
  }
  const prevHydrating = Boolean(ed._hydrating);
  ed._hydrating = true;
  try {
    ed.originalContentHash = String(full.content_hash || ed.originalContentHash || "");
    if (full.policy !== undefined) {
      ed.policy = full.policy || "none";
    }
    if (typeof full.markdown === "string") {
      syncRawMarkdown(ed, full.markdown.replace(/\r\n/g, "\n"));
    }
    applyDetailFields(ed, full, { onlyDefined: true });
  } finally {
    ed._hydrating = prevHydrating;
  }
}

export function scheduleAgentLoad(owner, cx, profile, isNew = false, opts = {}) {
  const ed = owner?.agentEd;
  if (ed && ed._loadHydrator) ed._loadHydrator(cx, owner, profile, isNew, opts);
}
