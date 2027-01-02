// Shared Agent Profile Editor (Form + Hub-converted Raw Markdown) for Room Drawer and Agents Studio.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex, InputState, TextareaState, Editor, EditorState } from "gpui-base";
import { checking, theme, settings, run, shared, setShared, openOverlay } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { makeSleepFn } from "../../client_transport.js";
import { bindField, btn, cancelBtn, setField, createAsyncHydrator } from "../ui.js";
import { iconPath } from "../helpers.js";
import { collectAgentFolders, createDropdownSearchState } from "../dropdown.js";
import { createModelPickerState } from "../model_picker.js";
import {
  createAutoSaveBuckets, bucketForMode, markEditorEdited,
  buildProfileDataFromEditor, validateEditorFormData, renderAgentFormFields,
} from "./form.js";
import {
  getStateHydrationKey, hydrateAgentStateForEditor,
  scheduleStateEditorSync, saveAgentStateTab, renderAgentStateTab,
} from "./state_tabs.js";
import {
  makeAgentLoadKey, applyProfileToForm, loadAgentIntoEditor, scheduleAgentLoad,
} from "./load.js";
import {
  saveCurrentAgent, scheduleAutoSave, deleteCurrentAgent, cancelCurrentAgent,
} from "./save.js";

export {
  makeAgentLoadKey,
  applyProfileToForm,
  loadAgentIntoEditor,
  scheduleAgentLoad,
  saveCurrentAgent,
  scheduleAutoSave,
  deleteCurrentAgent,
  cancelCurrentAgent,
};

const syntaxTheme = (t) => ({
  keyword: t.ansi5, string: t.ansi2, comment: t.dim,
  function: t.ansi4, type: t.ansi3, number: t.ansi1, constant: t.ansi6,
});

function markEditorDirty(ed, dirtyKey) {
  if (!ed || ed._hydrating) return;
  ed[dirtyKey] = true;
  ed.confirmDiscard = false;
  const bucket = dirtyKey === "memoryDirty" ? "memory" : "profile";
  markEditorEdited(ed, bucket);
  ed.error = "";
  ed.status = "";
}

function bindFieldInput(ed, valKey, placeholder) {
  return bindField(ed, valKey, InputState.new({ placeholder, value: "" }), {
    onDirty: (_next, st) => {
      if (valKey === "extraArgsVal") st.extraArgsDirty = true;
      markEditorDirty(st, "formDirty");
    },
  });
}

function bindFieldTextarea(ed, valKey, placeholder, rows) {
  const stateObj = TextareaState.new({ placeholder, value: "", rows });
  stateObj.set_rows(rows);
  stateObj.set_soft_wrap(true);
  return bindField(ed, valKey, stateObj, {
    onDirty: (_next, st) => markEditorDirty(st, "formDirty"),
  });
}

function bindMarkdownEditor(ed, valKey, dirtyKey, s, t) {
  const editorState = EditorState.new({
    language: "markdown", value: "", soft_wrap: true, line_numbers: true,
    readonly: false, font_family: s.font_family, font_size: 12, syntax: syntaxTheme(t),
  });
  return bindField(ed, valKey, editorState, {
    onDirty: (_next, st) => markEditorDirty(st, dirtyKey),
  });
}

function applyDirectModeSwitch(ed, nextMode, opts = {}) {
  const editorMap = {
    raw: ["rawMarkdownVal", ed.rawEditor, "rawEditorSynced"],
    memory: ["memoryVal", ed.memoryEditor, "memoryEditorSynced"],
  };
  const target = editorMap[nextMode];
  if (target && !ed[target[2]]) {
    const prevHydrating = Boolean(ed._hydrating);
    ed._hydrating = true;
    try {
      setField(ed, target[0], target[1], ed[target[0]] || "", { normalizeNewlines: true });
      ed[target[2]] = true;
    } finally {
      ed._hydrating = prevHydrating;
    }
  }
  const prevBucketKey = bucketForMode(ed.mode);
  ed.error = "";
  ed.mode = nextMode;
  ed.autoSaveSeq = (ed.autoSaveSeq || 0) + 1;
  if (ed.autoSaveBuckets?.[prevBucketKey]) {
    ed.autoSaveBuckets[prevBucketKey].scheduledRev = 0;
  }
  if (typeof opts.onSwitched === "function") opts.onSwitched(nextMode);
}

async function performModeConversion(view, ed, nextMode, seq, reqPayload, opts = {}, sleepFn = null) {
  try {
    const conv = await view.client.convertAgentProfile(reqPayload, sleepFn ? { sleep: sleepFn } : {});
    if (ed.convertSeq !== seq) return;
    const prevHydrating = Boolean(ed._hydrating);
    ed._hydrating = true;
    try {
      if (nextMode === "raw") {
        const nextMd = String(conv?.markdown ?? "").replace(/\r\n/g, "\n");
        setField(ed, "rawMarkdownVal", ed.rawEditor, nextMd, { normalizeNewlines: true });
        ed.rawEditorSynced = true;
        ed.rawDirty = ed.formDirty;
        ed.error = "";
        ed.mode = "raw";
        ed.autoSaveSeq = (ed.autoSaveSeq || 0) + 1;
        if (ed.autoSaveBuckets?.profile) {
          ed.autoSaveBuckets.profile.scheduledRev = 0;
        }
      } else {
        const profile = conv?.profile;
        if (!profile || typeof profile !== "object") {
          throw new Error("Hub /agents/convert did not return a profile object");
        }
        applyProfileToForm(ed, profile);
        ed.formDirty = ed.rawDirty;
        applyDirectModeSwitch(ed, nextMode, {});
      }
    } finally {
      ed._hydrating = prevHydrating;
    }
    if (typeof opts.onSwitched === "function") opts.onSwitched(nextMode);
  } catch (e) {
    if (ed.convertSeq !== seq) return;
    ed.error = String(e?.detail || e?.message || e);
    if (typeof opts.onError === "function") opts.onError(ed.error);
  } finally {
    if (ed.convertSeq === seq) {
      ed.converting = false;
      ed.pendingMode = "";
    }
  }
}

function planModeSwitch(view, ed, nextMode, opts = {}) {
  if (!ed || nextMode === ed.mode) return { action: "noop" };
  if (nextMode === "memory" && (ed.isNew || !ed.slug)) return { action: "noop" };
  if (ed.converting && ed.pendingMode === nextMode) return { action: "noop" };

  if (nextMode === "raw" && (ed.formDirty || !ed.rawMarkdownVal)) {
    const check = validateEditorFormData(ed, opts);
    if (!check.ok) {
      ed.error = check.error;
      ed.status = "";
      if (typeof opts.onError === "function") opts.onError(ed.error);
      return { action: "error" };
    }
    if (!view?.client?.convertAgentProfile) {
      ed.error = "Hub client convertAgentProfile unavailable";
      if (typeof opts.onError === "function") opts.onError(ed.error);
      return { action: "error" };
    }
    return { action: "convert", reqPayload: { mode: "to_markdown", data: check.data } };
  }

  if (ed.mode === "raw" && nextMode !== "raw" && ed.rawDirty) {
    if (!view?.client?.convertAgentProfile) {
      ed.error = "Hub client convertAgentProfile unavailable";
      if (typeof opts.onError === "function") opts.onError(ed.error);
      return { action: "error" };
    }
    const raw = (ed.rawEditorSynced && ed.rawEditor) ? ed.rawEditor.value() : ed.rawMarkdownVal;
    return { action: "convert", reqPayload: { mode: "from_markdown", markdown: raw } };
  }

  return { action: "direct" };
}

async function switchModeAsync(view, ed, nextMode, opts = {}, sleepFn = null) {
  const plan = planModeSwitch(view, ed, nextMode, opts);
  if (plan.action === "noop" || plan.action === "error") return;
  if (plan.action === "direct") {
    ed.convertSeq = (ed.convertSeq || 0) + 1;
    ed.converting = false;
    ed.pendingMode = "";
    applyDirectModeSwitch(ed, nextMode, opts);
    return;
  }
  if (checking()) return;
  const seq = (ed.convertSeq || 0) + 1;
  ed.convertSeq = seq;
  ed.converting = true;
  ed.pendingMode = nextMode;
  ed.error = "";
  ed.status = "";
  await performModeConversion(view, ed, nextMode, seq, plan.reqPayload, opts, sleepFn);
}

export function switchMode(view, cx, ed, nextMode, opts = {}) {
  const plan = planModeSwitch(view, ed, nextMode, opts);
  if (plan.action === "noop") return;
  if (plan.action === "error") { cx?.notify?.(); return; }
  if (plan.action === "direct") {
    ed.convertSeq = (ed.convertSeq || 0) + 1;
    ed.converting = false;
    ed.pendingMode = "";
    applyDirectModeSwitch(ed, nextMode, opts);
    cx?.notify?.();
    return;
  }
  if (checking() || !cx || typeof cx.spawn !== "function") return;
  const seq = (ed.convertSeq || 0) + 1;
  ed.convertSeq = seq;
  ed.converting = true;
  ed.pendingMode = nextMode;
  ed.error = "";
  ed.status = "";
  cx.notify();

  cx.spawn(async (asyncCx) => {
    await performModeConversion(view, ed, nextMode, seq, plan.reqPayload, opts, makeSleepFn(asyncCx));
    if (ed.convertSeq === seq) asyncCx.notify();
  });
}

export function switchAgentEditorMode(view, cx, ed, nextMode, opts = {}) {
  return switchMode(view, cx, ed, nextMode, opts);
}

export function initAgentEditorState(owner, prefix = "agent", opts = {}) {
  const t = theme();
  const s = settings();
  const ed = {
    prefix, slug: "", prevSlug: "", isNew: false, hasLoadedProfile: false, mode: "form", lastSharedMode: "",
    formDirty: false, rawDirty: false, originalMarkdown: "", originalContentHash: "",
    profileLoading: false, profileLoadError: "", busy: false, converting: false,
    pendingMode: "", convertSeq: 0, error: "", status: "", confirmDelete: false, confirmDiscard: false,
    autoSaveBuckets: createAutoSaveBuckets(),
    autoSaveSeq: 0, loadSeq: 0, stateScopeSeq: 0, _hydrating: false,
    lastTerminalAddr: "", creatingForTerminal: "", drawerLinkError: "", rawEditorSynced: true,
    memoryEditorSynced: true, stateScope: "global", stateAgentSlug: "",
    memoryDirty: false, stateLoadedKey: "",
    stateLoading: false, stateLoadError: "", stateLoadFailedKey: "",
    memoryVal: "", harness: "claude", thinking: "",
    defaultMachine: owner?.client?.config?.default_machine || opts?.defaultMachine || "local", keepWorktree: "on_dirty",
    policy: "none", bypassPermissions: false, enforceGroups: false, groups: { read: true, edit: true, command: true, mcp: false },
    extraEditOpts: {}, groupOptsByName: {}, slugVal: "", displayNameVal: "", folderVal: "",
    folderMenuOpen: false,
    machineMenuOpen: false,
    modelVal: "", roleVal: "", maxHopsVal: "20", editRegexVal: "",
    editDescVal: "", extraArgsVal: "", extraArgsOrig: [], extraArgsDirty: false, descriptionVal: "", whenToUseVal: "", roleDefVal: "",
    bodyVal: "", customInstrVal: "", rawMarkdownVal: "",
  };
  const fields = [
    ["slugInput", "slugVal", "agent-slug (a-z, 0-9, -)"], ["displayNameInput", "displayNameVal", "Display Name"],
    ["folderInput", "folderVal", "e.g. Engineering, QA, Docs"], ["modelInput", "modelVal", "sonnet / gpt-5.3-codex / gemini-4-neon-high"],
    ["roleInput", "roleVal", "Implementer / Lead / Reviewer"], ["maxHopsInput", "maxHopsVal", "20"],
    ["editRegexInput", "editRegexVal", "e.g. \\.(md|json)$"], ["editDescInput", "editDescVal", "Restriction description"],
    ["extraArgsInput", "extraArgsVal", "--flag1 --flag2"], ["descriptionInput", "descriptionVal", "Short summary of what this agent does..."],
  ];
  for (const [prop, valKey, ph] of fields) ed[prop] = bindFieldInput(ed, valKey, ph);
  const textareas = [
    ["whenToUseInput", "whenToUseVal", "When should a lead or user delegate to this agent?", 2],
    ["roleDefInput", "roleDefVal", "Primary role definition for system prompt...", 3],
    ["bodyInput", "bodyVal", "Markdown instructions / workflow rules...", 5],
    ["customInstrInput", "customInstrVal", "Additional custom instructions...", 3],
  ];
  for (const [prop, valKey, ph, rows] of textareas) ed[prop] = bindFieldTextarea(ed, valKey, ph, rows);

  ed.rawEditor = bindMarkdownEditor(ed, "rawMarkdownVal", "rawDirty", s, t);
  ed.memoryEditor = bindMarkdownEditor(ed, "memoryVal", "memoryDirty", s, t);
  ed.modelPicker = createModelPickerState(prefix);
  ed.folderSearch = createDropdownSearchState({ placeholder: "Search folders..." });
  ed.machineSearch = createDropdownSearchState({ placeholder: "Search machines..." });

  ed._loadHydrator = createAsyncHydrator(
    (_owner, profile, isNew = false) => makeAgentLoadKey(profile, isNew),
    (ownerArg, profile, isNew = false, loadOpts = {}, asyncCx = null) => {
      loadAgentIntoEditor(ownerArg, profile, isNew, { ...loadOpts, cx: loadOpts?.cx || asyncCx });
      if (loadOpts.onLoaded) loadOpts.onLoaded(profile);
    },
  );
  ed._stateHydrator = createAsyncHydrator(
    (state, opts = {}) => getStateHydrationKey(ed, state, opts),
    (state, opts = {}, asyncCx = null) => hydrateAgentStateForEditor(owner, ed, state, opts, asyncCx),
  );
  ed._modeHydrator = createAsyncHydrator(
    (sharedMode) => sharedMode,
    async (sharedMode, viewArg, state, opts = {}, asyncCx = null) => {
      await switchModeAsync(viewArg, ed, sharedMode, opts, makeSleepFn(asyncCx));
      if (!ed.isNew && ed.slug) await hydrateAgentStateForEditor(viewArg, ed, state, opts, asyncCx);
    },
  );

  if (owner) owner.agentEd = ed;
  return ed;
}

function renderEditorFooter(view, ed, t, state, opts, isStateTab, canSave, hubDown, isDirty) {
  const pfx = ed.prefix;
  const compact = Boolean(opts.compact);
  const autoSave = Boolean(opts.autoSave) && !ed.isNew;
  const cancelDisabled = Boolean(ed.busy || ed.converting);
  const openStudioBtn = () =>
    btn(t, `${pfx}-ed-open-studio`, "Open Studio", {
      h: 28,
      tooltip: "Open Agents Studio panel",
      onClick: () => {
        setShared(SHARED_KEYS.VIEW, "agents");
        setShared(SHARED_KEYS.STUDIO_TAB, "agents");
        run("layout.select", { stack: "team-stage", child: "panel-stage" });
      },
    });

  const autoSaveLabel = ed.busy
    ? "Saving..."
    : (ed.error ? "Auto-save failed" : (isDirty ? "Pending save..." : "Auto-saved"));
  const autoSaveColor = ed.busy
    ? t.working
    : (ed.error ? t.blocked : (isDirty ? t.working : t.done));
  const autoSaveSubtext = isStateTab
    ? "Global role memory (injected whole on spawn)"
    : "Applies on next spawn";

  return h_flex()
    .id(`${pfx}-ed-footer`)
    .flex_none().pt(6).gap(6).items_center().border_t(1).border_color(t.border)
    .when(autoSave, (el) =>
      el
        .child(
          h_flex()
            .id(`${pfx}-ed-autosave-status`)
            .flex_1().min_w(0).gap(6).items_center()
            .child(div().flex_none().text_size(11).font_semibold().text_color(autoSaveColor).child(autoSaveLabel))
            .child(div().flex_1().min_w(0).truncate().text_size(10.5).text_color(t.dim).child(autoSaveSubtext)),
        )
        .when(compact, (inner) => inner.child(openStudioBtn())),
    )
    .when(!autoSave && isStateTab, (el) =>
      el
        .child(btn(t, `${pfx}-ed-save-state`, ed.busy ? "Saving..." : "Save Memory", {
          primary: true,
          disabled: !canSave,
          h: 28,
          tooltip: "Save global role memory",
          onClick: (_e, evCx) => saveAgentStateTab(view, evCx, "memory", opts),
        }))
        .child(div().flex_1().min_w(0).truncate().text_size(10.5).text_color(t.dim).child("Global role memory (injected whole on spawn)"))
        .when(compact, (inner) => inner.child(openStudioBtn())),
    )
    .when(!autoSave && !isStateTab && compact, (el) =>
      el
        .child(btn(t, `${pfx}-ed-save`, ed.busy ? "Saving..." : (ed.isNew ? "Create Profile" : "Save & Sync"), {
          primary: true,
          disabled: !canSave,
          h: 28,
          tooltip: ed.isNew ? "Create and sync agent profile" : "Save changes and sync to hub",
          onClick: (_e, evCx) => saveCurrentAgent(view, evCx, opts),
        }))
        .when(ed.isNew && !opts.hideFooterCancel, (inner) =>
          inner.child(
            cancelBtn(t, `${pfx}-ed-cancel`, {
              confirmDiscard: Boolean(ed.confirmDiscard),
              disabled: cancelDisabled,
              tooltip: ed.confirmDiscard
                ? "Click again to discard unsaved agent profile"
                : "Cancel creating agent profile",
              onClick: (_e, evCx) => cancelCurrentAgent(view, evCx, state, opts),
            }),
          ),
        )
        .child(div().flex_1().min_w(0).truncate().text_size(10.5).text_color(t.dim).child("Applies on next spawn"))
        .child(openStudioBtn()),
    )
    .when(!autoSave && !isStateTab && !compact, (el) =>
      el
        .child(btn(t, `${pfx}-ed-save`, ed.busy ? "Saving..." : "Save & Sync", {
          primary: true,
          disabled: !canSave,
          h: 28,
          tooltip: "Save changes and sync to hub",
          onClick: (_e, evCx) => saveCurrentAgent(view, evCx, opts),
        }))
        .when(ed.isNew, (inner) =>
          inner.child(
            cancelBtn(t, `${pfx}-ed-cancel`, {
              confirmDiscard: Boolean(ed.confirmDiscard),
              disabled: cancelDisabled,
              tooltip: ed.confirmDiscard
                ? "Click again to discard unsaved agent profile"
                : "Cancel creating agent profile and restore previous selection",
              onClick: (_e, evCx) => cancelCurrentAgent(view, evCx, state, opts),
            }),
          ),
        )
        .child(btn(t, `${pfx}-ed-duplicate`, "Duplicate", {
          disabled: ed.busy || ed.converting,
          h: 28,
          tooltip: "Clone this profile into a new unsaved agent",
          onClick: (_e, evCx) => {
            const data = buildProfileDataFromEditor(ed);
            const baseSlug = (data.slug || "agent").replace(/-copy$/, "");
            const nextSlug = `${baseSlug}-copy`.slice(0, 32);
            loadAgentIntoEditor(view, { ...data, slug: nextSlug, name: nextSlug, display_name: `${data.display_name || baseSlug} Copy` }, true, opts);
            ed.formDirty = true;
            ed.status = `Cloned into unsaved '${nextSlug}'`;
            evCx.notify();
          },
        }))
        .child(btn(t, `${pfx}-ed-delete`, ed.confirmDelete ? "Confirm Delete?" : "Delete", {
          disabled: ed.isNew || hubDown || ed.busy || ed.converting || !ed.slug,
          danger: ed.confirmDelete,
          h: 28,
          tooltip: ed.confirmDelete ? "Click again to permanently delete agent" : "Delete this agent profile",
          onClick: (_e, evCx) => deleteCurrentAgent(view, evCx, opts),
        }))
        .child(div().flex_1())
        .child(btn(t, `${pfx}-ed-spawn`, "Spawn", {
          disabled: ed.isNew || hubDown || !ed.slug,
          h: 28,
          tooltip: "Open spawn dialog for this agent",
          onClick: () => openOverlay({
            mod: "team", kind: "dialog", width: 580, height: 740,
            props: { role: "overlay", overlayKind: "spawn-agent", agentSlug: ed.slug, machine: ed.defaultMachine || undefined },
          }),
        })),
    );
}

const toolbarPill = (id, label, color) =>
  div().id(id).px(6).py(2).rounded(4).bg(color + "22").text_size(10).font_semibold().text_color(color).child(label);

export function renderAgentEditor(view, cx, t, state, opts = {}) {
  const ed = opts.ed || view.agentEd;
  if (!ed) return div().text_size(12).text_color(t.dim).child("Agent editor not initialized.");

  const compact = Boolean(opts.compact);
  const pfx = ed.prefix;
  if (ed.mode === "handoff") ed.mode = "form";
  if ((ed.isNew || !ed.slug) && ed.mode === "memory") ed.mode = "form";

  if (!compact) {
    const sharedMode = shared(SHARED_KEYS.AGENT_EDITOR_MODE);
    const validShared = sharedMode === "form" || sharedMode === "raw" || (sharedMode === "memory" && !ed.isNew && Boolean(ed.slug));
    if (validShared && sharedMode !== ed.lastSharedMode) {
      ed.lastSharedMode = sharedMode;
      if (sharedMode !== ed.mode) ed._modeHydrator(cx, sharedMode, view, state, opts);
    }
  }
  if (!ed.isNew && ed.slug) scheduleStateEditorSync(view, cx, state, { ...opts, ed });

  const isStateTab = ed.mode === "memory";
  const activeBucketKey = bucketForMode(ed.mode);
  const activeBucket = ed.autoSaveBuckets?.[activeBucketKey] || { rev: 0, savedRev: 0, scheduledRev: 0, failedRev: 0 };
  const dirty = ed.mode === "raw" ? ed.rawDirty : (ed.mode === "memory" ? ed.memoryDirty : ed.formDirty);
  const isDirty = Boolean(dirty || activeBucket.rev > activeBucket.savedRev);
  const hubDown = !state.hubOnline;
  const stateUnavailable = isStateTab && (Boolean(ed.stateLoading) || Boolean(ed.stateLoadError));
  const profileUnavailable = Boolean(ed.profileLoading) || Boolean(ed.profileLoadError);
  const canSave = !hubDown && !ed.busy && !ed.converting && !stateUnavailable && !profileUnavailable;

  if (
    opts.autoSave &&
    !ed.isNew &&
    ed.slug &&
    state.hubOnline &&
    !ed.busy &&
    !ed.converting &&
    !stateUnavailable &&
    !profileUnavailable &&
    activeBucket.rev > activeBucket.savedRev &&
    activeBucket.scheduledRev !== activeBucket.rev &&
    activeBucket.failedRev !== activeBucket.rev &&
    !checking()
  ) {
    scheduleAutoSave(view, cx, { ...opts, ed });
  }

  const modeTab = (id, key, label) => {
    const active = ed.mode === key;
    return div()
      .id(id).px(9).py(3).rounded(5).text_size(11).font_medium()
      .tooltip(`Switch to ${label} tab`)
      .cursor_pointer()
      .when(active, (el) => el.bg(t.selected).text_color(t.foreground))
      .when(!active, (el) => el.text_color(t.muted).hover((s) => s.text_color(t.foreground)))
      .on_click((_e, evCx) => switchMode(view, evCx, ed, key, {
        ...opts,
        onSwitched: (mode) => {
          if (!compact) { ed.lastSharedMode = mode; setShared(SHARED_KEYS.AGENT_EDITOR_MODE, mode); }
        },
      }))
      .child(label);
  };

  const feedbackBanner = (id, icon, color, text) =>
    h_flex()
      .id(id).flex_none().px(8).py(6).gap(6).items_center().rounded(6)
      .border_1().bg(color + "18").border_color(color + "50")
      .child(svg(iconPath(icon)).size(12).flex_none().text_color(color))
      .child(div().flex_1().min_w(0).text_size(11).text_color(color).child(text));

  return v_flex()
    .id(`${pfx}-agent-editor`).flex_1().min_h(0).min_w(0).gap(8)
    .child(
      h_flex().id(`${pfx}-ed-toolbar`).flex_none().gap(8).items_center().justify_between()
        .child(
          h_flex().id(`${pfx}-ed-mode-switch`).p(2).gap(2).rounded(7).bg(t.background).border_1().border_color(t.border)
            .child(modeTab(`${pfx}-ed-mode-form`, "form", "Form"))
            .child(modeTab(`${pfx}-ed-mode-raw`, "raw", "Raw Markdown"))
            .when(!ed.isNew && Boolean(ed.slug), (el) =>
              el.child(modeTab(`${pfx}-ed-mode-memory`, "memory", "Memory")),
            ),
        )
        .child(
          h_flex().gap(6).items_center()
            .when(ed.converting, (el) => el.child(toolbarPill(`${pfx}-ed-converting`, "Converting...", t.accent)))
            .when(ed.isNew, (el) => el.child(toolbarPill(`${pfx}-ed-new-badge`, "New Agent", t.accent)))
            .when(dirty, (el) => el.child(toolbarPill(`${pfx}-ed-dirty-badge`, "Unsaved", t.working))),
        ),
    )
    .when(Boolean(ed.error || ed.profileLoadError), (el) => el.child(feedbackBanner(`${pfx}-ed-error`, "alert", t.blocked, ed.error || ed.profileLoadError)))
    .when(Boolean(ed.status) && !ed.error && !ed.profileLoadError, (el) => el.child(feedbackBanner(`${pfx}-ed-status`, "check", t.done, ed.status)))
    .when(ed.mode === "raw", (el) =>
      el.child(div().id(`${pfx}-ed-raw-container`).flex_1().min_h(compact ? 320 : 360).w_full()
        .rounded(7).overflow_hidden().border_1().border_color(t.border).bg(t.background)
        .child(Editor.new(ed.rawEditor).size_full())),
    )
    .when(isStateTab, (el) => el.child(renderAgentStateTab(ed, t, state, opts)))
    .when(ed.mode === "form", (el) =>
      el.child(v_flex().id(`${pfx}-ed-form-scroll`).flex_1().min_h(0).pr(4).overflow_y_scrollbar()
        .child(renderAgentFormFields(ed, t, { ...opts, view, cx, state, existingFolders: opts.existingFolders || collectAgentFolders(state?.agentProfiles || []) }))),
    )
    .child(renderEditorFooter(view, ed, t, state, { ...opts, ed }, isStateTab, canSave, hubDown, isDirty));
}
