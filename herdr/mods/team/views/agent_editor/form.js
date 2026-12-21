// Form field builders, validation, and form renderer for the Agent Profile Editor.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { AGENT_SLUG_RE as SLUG_RE, HARNESSES } from "../../constants.js";
import { btn, pill, checkboxRow, fieldLabel, inputBox, textareaBox, setField } from "../ui.js";
import { collectMachineChoices } from "../helpers.js";
import { SEARCH_MIN_ITEMS, renderDropdown } from "../dropdown.js";
import {
  thinkingLevelsForHarness,
  ensureHarnessModelsLoaded,
  renderModelDropdown,
  renderThinkingDropdown,
} from "../model_picker.js";

export { thinkingLevelsForHarness };

export { SLUG_RE };
const AGENT_FOLDER_RE = /^[A-Za-z0-9 _&./-]{0,48}$/;
export const VALID_THINKING_LEVELS = ["", "off", "minimal", "low", "medium", "high", "xhigh", "max"];
export const KEEP_MODES = ["on_dirty", "always"];
export const GROUP_NAMES = ["read", "edit", "command", "mcp"];

export const edPill = (t, id, label, active, onClick, disabled = false, tooltip = "") =>
  pill(t, id, label, active, onClick, { disabled, tooltip });

export const edBtn = (t, id, label, primary, disabled, onClick, danger = false, tooltip = "") =>
  btn(t, id, label, { primary, disabled, danger, onClick, h: 28, tooltip });

export function createAutoSaveBuckets() {
  return {
    profile: { rev: 0, savedRev: 0, scheduledRev: 0, failedRev: 0 },
    memory: { rev: 0, savedRev: 0, scheduledRev: 0, failedRev: 0 },
  };
}

export function bucketForMode(mode) {
  if (mode === "memory") return "memory";
  return "profile";
}

export function markEditorEdited(ed, bucket = "profile") {
  if (!ed || ed._hydrating) return;
  if (!ed.autoSaveBuckets) ed.autoSaveBuckets = createAutoSaveBuckets();
  const key = bucket === "memory" ? "memory" : "profile";
  const b = ed.autoSaveBuckets[key];
  b.rev += 1;
  b.failedRev = 0;
}

export function hasPendingAutoSave(ed) {
  const buckets = ed?.autoSaveBuckets;
  if (!buckets) return false;
  return (
    (buckets.profile?.rev || 0) > (buckets.profile?.savedRev || 0) ||
    (buckets.memory?.rev || 0) > (buckets.memory?.savedRev || 0)
  );
}

export function markFormEdited(ed) {
  if (!ed || ed._hydrating) return;
  ed.formDirty = true;
  ed.confirmDiscard = false;
  markEditorEdited(ed, "profile");
  ed.error = "";
  ed.status = "";
}

const fieldBox = (t, label, childEl, gap = 3) =>
  v_flex().gap(gap).child(fieldLabel(t, label)).child(childEl);

const flexFieldBox = (t, label, childEl, gap = 3) =>
  v_flex().flex_1().min_w(0).gap(gap).child(fieldLabel(t, label)).child(childEl);

export function validateAgentFolder(raw) {
  if (raw === null || raw === undefined || raw === "") {
    return { ok: true, value: "" };
  }
  if (typeof raw !== "string") {
    return { ok: false, error: "Frontmatter field 'folder' must be a string" };
  }
  const val = raw.trim();
  if (!val) return { ok: true, value: "" };
  if (val.length > 48) {
    return { ok: false, error: `Invalid folder '${val}' (must be at most 48 characters)` };
  }
  if (val.includes("..")) {
    return { ok: false, error: `Invalid folder '${val}' (must not contain '..')` };
  }
  if (val.startsWith("/") || val.endsWith("/")) {
    return { ok: false, error: `Invalid folder '${val}' (must not start or end with '/')` };
  }
  if (!AGENT_FOLDER_RE.test(val)) {
    return {
      ok: false,
      error: `Invalid folder '${val}' (must match ^[A-Za-z0-9 _&./-]{0,48}$)`,
    };
  }
  return { ok: true, value: val };
}

export function bypassHintForHarness(harness) {
  if (harness === "claude") return "Passes --dangerously-skip-permissions";
  if (harness === "codex") return "Passes --dangerously-bypass-approvals-and-sandbox";
  if (harness === "agy") return "Passes --dangerously-skip-permissions";
  if (harness === "pi") return "No-op for pi (runs unrestricted by default)";
  return "";
}

export function buildGroupsFromEditor(ed) {
  const groups = [];
  for (const g of GROUP_NAMES) {
    if (!ed.groups[g]) continue;
    if (g === "edit") {
      const regex = (ed.editRegexVal || "").trim();
      const desc = (ed.editDescVal || "").trim();
      const extra = ed.extraEditOpts && typeof ed.extraEditOpts === "object" ? { ...ed.extraEditOpts } : {};
      if (regex || desc || Object.keys(extra).length > 0) {
        const opts = { ...extra };
        if (regex) opts.fileRegex = regex;
        if (desc) opts.description = desc;
        groups.push(["edit", opts]);
      } else {
        groups.push("edit");
      }
    } else if (ed.groupOptsByName && ed.groupOptsByName[g] && Object.keys(ed.groupOptsByName[g]).length > 0) {
      groups.push([g, ed.groupOptsByName[g]]);
    } else {
      groups.push(g);
    }
  }
  return groups;
}

export function formatArgvText(args) {
  if (!Array.isArray(args) || args.length === 0) return "";
  return args.map((raw) => {
    const token = String(raw ?? "");
    if (token.length > 0 && /^[^\s"'\\]+$/.test(token)) return token;
    return `"${token.replace(/\\/g, "\\\\").replace(/"/g, '\\"')}"`;
  }).join(" ");
}

export function parseArgvText(text) {
  const src = String(text ?? "");
  const args = [];
  let cur = "";
  let inToken = false;
  let quote = "";
  for (let i = 0; i < src.length; i += 1) {
    const ch = src[i];
    if (quote === "'") {
      if (ch === "'") quote = "";
      else cur += ch;
      continue;
    }
    if (quote === '"') {
      if (ch === '"') {
        quote = "";
        continue;
      }
      if (ch === "\\") {
        if (i + 1 >= src.length) {
          return { ok: false, error: "Extra args has a trailing backslash" };
        }
        const next = src[i + 1];
        if (next === "\\" || next === '"') {
          cur += next;
        } else {
          cur += ch + next;
        }
        i += 1;
        continue;
      }
      cur += ch;
      continue;
    }
    if (/\s/.test(ch)) {
      if (inToken) {
        args.push(cur);
        cur = "";
        inToken = false;
      }
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      inToken = true;
      continue;
    }
    if (ch === "\\") {
      if (i + 1 >= src.length) {
        return { ok: false, error: "Extra args has a trailing backslash" };
      }
      cur += src[i + 1];
      i += 1;
      inToken = true;
      continue;
    }
    cur += ch;
    inToken = true;
  }
  if (quote) {
    return { ok: false, error: "Extra args has an unclosed quote" };
  }
  if (inToken) args.push(cur);
  return { ok: true, args };
}

export function buildProfileDataFromEditor(ed) {
  const slug = (ed.isNew ? ed.slugVal : ed.slug).trim();
  const displayName = (ed.displayNameVal || "").trim() || slug;
  const maxHopsNum = Number((ed.maxHopsVal || "20").trim());
  let extraArgs;
  if (!ed.extraArgsDirty && Array.isArray(ed.extraArgsOrig)) {
    extraArgs = [...ed.extraArgsOrig];
  } else {
    const parsedArgs = parseArgvText(ed.extraArgsVal || "");
    extraArgs = parsedArgs.ok ? parsedArgs.args : [];
  }

  return {
    slug,
    name: displayName,
    display_name: displayName,
    harness: ed.harness || "claude",
    model: (ed.modelVal || "").trim(),
    thinking: (ed.thinking || "").trim().toLowerCase(),
    role: (ed.roleVal || "").trim(),
    folder: (ed.folderVal || "").trim(),
    description: (ed.descriptionVal || "").trim(),
    role_definition: (ed.roleDefVal || "").trim(),
    when_to_use: (ed.whenToUseVal || "").trim(),
    groups: buildGroupsFromEditor(ed),
    custom_instructions: (ed.customInstrVal || "").trim(),
    default_machine: (ed.defaultMachine || "").trim() || null,
    keep_worktree: ed.keepWorktree || "on_dirty",
    max_hops: Number.isFinite(maxHopsNum) ? Math.floor(maxHopsNum) : 20,
    policy: ed.policy || "none",
    bypass_permissions: Boolean(ed.bypassPermissions),
    enforce_groups: Boolean(ed.enforceGroups),
    extra_args: extraArgs,
    body: (ed.bodyVal || "").trim(),
  };
}

export function validateEditorFormData(ed, opts = {}) {
  const data = buildProfileDataFromEditor(ed);
  if (!data.slug && opts.fallbackSlug) {
    const fallback = String(opts.fallbackSlug).trim();
    data.slug = fallback;
    if (!data.display_name) data.display_name = fallback;
    if (!data.name) data.name = fallback;
  }
  if (!SLUG_RE.test(data.slug)) {
    return {
      ok: false,
      error: "Slug must match ^[a-z0-9-]{1,32}$ (lowercase letters, numbers, dashes)",
    };
  }
  if (!data.model) {
    return { ok: false, error: "Model is required" };
  }
  if (!data.role) {
    return { ok: false, error: "Role is required" };
  }
  const hopsRaw = (ed.maxHopsVal || "20").trim();
  if (!/^\d+$/.test(hopsRaw)) {
    return { ok: false, error: "Max Hops must be a non-negative integer" };
  }
  const folderCheck = validateAgentFolder(data.folder);
  if (!folderCheck.ok) {
    return { ok: false, error: folderCheck.error };
  }
  if (ed.extraArgsDirty || !Array.isArray(ed.extraArgsOrig)) {
    const parsedArgs = parseArgvText(ed.extraArgsVal || "");
    if (!parsedArgs.ok) {
      return { ok: false, error: parsedArgs.error };
    }
    data.extra_args = parsedArgs.args;
  }
  data.folder = folderCheck.value;
  return { ok: true, data };
}

function renderAgentIdentityFields(ed, t, { hideFolder, existingFolders }) {
  const pfx = ed.prefix;
  const setFolderChoice = (val, evCx) => {
    const prevHydrating = Boolean(ed._hydrating);
    ed._hydrating = true;
    try {
      ed.folderVal = val;
      ed.folderInput.set_value(val);
    } finally {
      ed._hydrating = prevHydrating;
    }
    markFormEdited(ed);
    evCx.notify();
  };

  return v_flex()
    .gap(10)
    .child(
      h_flex()
        .gap(8)
        .items_end()
        .child(
          flexFieldBox(
            t,
            "SLUG",
            ed.isNew
              ? inputBox(t, `${pfx}-ed-slug-input`, ed.slugInput)
              : div()
                  .id(`${pfx}-ed-slug-pill`)
                  .h(30).px(9).flex().items_center().rounded(6)
                  .border_1().border_color(t.border).bg(t.surface)
                  .text_size(11.5).font_semibold().text_color(t.accent)
                  .child(ed.slug || "(none)"),
          ),
        )
        .child(flexFieldBox(t, "DISPLAY NAME", inputBox(t, `${pfx}-ed-name-input`, ed.displayNameInput))),
    )
    .when(!hideFolder, (el) =>
      el.child(
        fieldBox(
          t,
          "FOLDER (OPTIONAL)",
          h_flex()
            .gap(6)
            .items_center()
            .child(div().flex_1().min_w(0).child(inputBox(t, `${pfx}-ed-folder-input`, ed.folderInput)))
            .child(
              renderDropdown(t, {
                id: `${pfx}-ed-folder-pick`,
                open: Boolean(ed.folderMenuOpen),
                onOpenChange: (next, evCx) => {
                  ed.folderMenuOpen = Boolean(next);
                  evCx.notify();
                },
                triggerLabel: "Folders",
                tooltip: "Choose existing folder or ungrouped",
                width: 220,
                searchState: ed.folderSearch,
                sections: [
                  {
                    heading: "EXISTING FOLDERS",
                    items: [
                      {
                        value: "",
                        label: "(Ungrouped)",
                        tooltip: "Clear folder assignment",
                        active: !(ed.folderVal || "").trim(),
                        onSelect: (evCx) => setFolderChoice("", evCx),
                      },
                      ...existingFolders.map((f) => ({
                        value: f,
                        label: f,
                        tooltip: `Assign agent to folder ${f}`,
                        active: (ed.folderVal || "").trim() === f,
                        onSelect: (evCx) => setFolderChoice(f, evCx),
                      })),
                    ],
                  },
                ],
              }),
            ),
        ),
      ),
    );
}

function renderAgentHarnessModelFields(ed, t, opts) {
  const pfx = ed.prefix;
  return v_flex()
    .gap(10)
    .child(
      fieldBox(
        t,
        "HARNESS",
        h_flex().flex_wrap().gap(5).children(
          HARNESSES.map((h) =>
            edPill(t, `${pfx}-ed-harness-${h}`, h, ed.harness === h, (_e, evCx) => {
              ed.harness = h;
              if (ed.thinking && !thinkingLevelsForHarness(h).includes(ed.thinking)) {
                ed.thinking = "";
              }
              markFormEdited(ed);
              ensureHarnessModelsLoaded(opts.view, ed.modelPicker, evCx, h, ed.defaultMachine || "local");
              evCx.notify();
            }, false, `Use ${h} coding harness`),
          ),
        ),
        4,
      ),
    )
    .child(
      h_flex()
        .gap(8)
        .child(
          flexFieldBox(
            t,
            "MODEL",
            renderModelDropdown(t, {
              id: `${pfx}-ed-model`,
              value: ed.modelVal,
              harness: ed.harness,
              machine: ed.defaultMachine || "local",
              pickerState: ed.modelPicker,
              inputEl: inputBox(t, `${pfx}-ed-model-input`, ed.modelInput),
              allowBlank: false,
              placeholder: "Select model...",
              view: opts.view,
              tooltip: "Choose agent model from harness catalog or enter a custom ID",
              onSelect: (chosen, evCx) => {
                const prevHydrating = Boolean(ed._hydrating);
                ed._hydrating = true;
                try {
                  setField(ed, "modelVal", ed.modelInput, chosen);
                } finally {
                  ed._hydrating = prevHydrating;
                }
                markFormEdited(ed);
                evCx?.notify?.();
              },
            }),
          ),
        )
        .child(flexFieldBox(t, "ROLE", inputBox(t, `${pfx}-ed-role-input`, ed.roleInput))),
    )
    .child(
      fieldBox(
        t,
        "THINKING / EFFORT",
        renderThinkingDropdown(t, {
          id: `${pfx}-ed-thinking`,
          value: ed.thinking || "",
          harness: ed.harness,
          open: Boolean(ed.modelPicker?.thinkingMenuOpen),
          onOpenChange: (next, evCx) => {
            if (ed.modelPicker) ed.modelPicker.thinkingMenuOpen = Boolean(next);
            evCx?.notify?.();
          },
          onSelect: (lvl, evCx) => {
            ed.thinking = lvl;
            markFormEdited(ed);
            evCx?.notify?.();
          },
          tooltip: "Choose thinking / reasoning effort level for this harness",
        }),
        4,
      ),
    )
    .child(
      fieldBox(
        t,
        "PERMISSIONS / SANDBOX",
        checkboxRow(
          t,
          `${pfx}-ed-bypass-checkbox`,
          ed.bypassPermissions,
          "Bypass permissions / sandbox",
          (_e, evCx) => {
            ed.bypassPermissions = !ed.bypassPermissions;
            markFormEdited(ed);
            evCx.notify();
          },
          {
            boxId: `${pfx}-ed-bypass-box`,
            hintId: `${pfx}-ed-bypass-hint`,
            hint: bypassHintForHarness(ed.harness),
            tooltip: "Toggle permission and sandbox bypass flags for this agent",
          },
        ),
        4,
      ),
    );
}

function renderAgentRuntimeFields(ed, t, { hideDefaultMachine, machineChoices }) {
  const pfx = ed.prefix;
  return v_flex()
    .gap(10)
    .child(
      h_flex()
        .flex_wrap()
        .gap(12)
        .items_end()
        .when(!hideDefaultMachine, (el) =>
          el.child(
            fieldBox(
              t,
              "DEFAULT MACHINE",
              machineChoices.length > SEARCH_MIN_ITEMS
                ? renderDropdown(t, {
                    id: `${pfx}-ed-machine-dropdown`,
                    open: Boolean(ed.machineMenuOpen),
                    onOpenChange: (next, evCx) => {
                      ed.machineMenuOpen = Boolean(next);
                      evCx.notify();
                    },
                    triggerLabel: ed.defaultMachine || "unset",
                    compact: true,
                    width: 220,
                    tooltip: "Select default launch machine",
                    searchState: ed.machineSearch,
                    items: machineChoices.map((m) => ({
                      value: m,
                      label: m || "unset",
                      tooltip: m ? `Default launch machine: ${m}` : "No default machine override",
                      active: ed.defaultMachine === m,
                      onSelect: (evCx) => {
                        ed.defaultMachine = m;
                        markFormEdited(ed);
                        evCx.notify();
                      },
                    })),
                  })
                : h_flex().gap(5).children(
                    machineChoices.map((m) =>
                      edPill(t, `${pfx}-ed-mach-${m || "unset"}`, m || "unset", ed.defaultMachine === m, (_e, evCx) => {
                        ed.defaultMachine = m;
                        markFormEdited(ed);
                        evCx.notify();
                      }, false, m ? `Default launch machine: ${m}` : "No default machine override"),
                    ),
                  ),
              4,
            ),
          ),
        )
        .child(
          fieldBox(
            t,
            "KEEP WORKTREE",
            h_flex().gap(5).children(
              KEEP_MODES.map((km) =>
                edPill(t, `${pfx}-ed-keep-${km}`, km, ed.keepWorktree === km, (_e, evCx) => {
                  ed.keepWorktree = km;
                  markFormEdited(ed);
                  evCx.notify();
                }, false, km === "always" ? "Always retain worktree after run" : "Keep worktree only when dirty"),
              ),
            ),
            4,
          ),
        )
        .child(v_flex().w(84).gap(3).child(fieldLabel(t, "MAX HOPS")).child(inputBox(t, `${pfx}-ed-hops-input`, ed.maxHopsInput))),
    )
    .child(
      v_flex()
        .gap(5)
        .child(fieldLabel(t, "TOOL GROUPS"))
        .child(
          h_flex().flex_wrap().gap(5).children(
            GROUP_NAMES.map((g) =>
              edPill(t, `${pfx}-ed-grp-${g}`, g, Boolean(ed.groups[g]), (_e, evCx) => {
                ed.groups[g] = !ed.groups[g];
                markFormEdited(ed);
                evCx.notify();
              }, false, `Toggle ${g} tool group permission`),
            ),
          ),
        )
        .when(Boolean(ed.groups.edit), (inner) =>
          inner.child(
            h_flex()
              .pt(2)
              .gap(8)
              .child(flexFieldBox(t, "EDIT FILEREGEX (OPTIONAL)", inputBox(t, `${pfx}-ed-edit-regex`, ed.editRegexInput, { height: 28 })))
              .child(flexFieldBox(t, "RESTRICTION DESCRIPTION", inputBox(t, `${pfx}-ed-edit-desc`, ed.editDescInput, { height: 28 }))),
          ),
        )
        .child(
          checkboxRow(
            t,
            `${pfx}-ed-enforce-groups-checkbox`,
            ed.enforceGroups,
            "Enforce capability groups at harness boundary",
            (_e, evCx) => {
              ed.enforceGroups = !ed.enforceGroups;
              markFormEdited(ed);
              evCx.notify();
            },
            {
              boxId: `${pfx}-ed-enforce-groups-box`,
              hintId: `${pfx}-ed-enforce-groups-hint`,
              hint: "Enforces groups via harness flags (off = prompt text only); omitting mcp disables MCP",
              tooltip: "Toggle opt-in enforcement of tool groups via harness CLI flags and no-worktree spawn",
            },
          ),
        ),
    );
}

export function renderAgentFormFields(ed, t, opts = {}) {
  const pfx = ed.prefix;
  const hideDefaultMachine = Boolean(opts.hideDefaultMachine);
  const hideFolder = Boolean(opts.hideFolder);
  const existingFolders = Array.isArray(opts.existingFolders) ? opts.existingFolders : [];
  const machineChoices = collectMachineChoices(opts.state, [ed.defaultMachine], true);

  return v_flex()
    .id(`${pfx}-ed-form-fields`)
    .gap(10)
    .child(renderAgentIdentityFields(ed, t, { hideFolder, existingFolders }))
    .child(renderAgentHarnessModelFields(ed, t, opts))
    .child(renderAgentRuntimeFields(ed, t, { hideDefaultMachine, machineChoices }))
    .child(fieldBox(t, "EXTRA ARGS (SHELL-QUOTED)", inputBox(t, `${pfx}-ed-extra-args`, ed.extraArgsInput, { height: 28 })))
    .child(fieldBox(t, "DESCRIPTION", inputBox(t, `${pfx}-ed-desc-input`, ed.descriptionInput)))
    .child(fieldBox(t, "WHEN TO USE", textareaBox(t, `${pfx}-ed-when-input`, ed.whenToUseInput, 2)))
    .child(fieldBox(t, "ROLE DEFINITION", textareaBox(t, `${pfx}-ed-roledef-input`, ed.roleDefInput, 3)))
    .child(fieldBox(t, "INSTRUCTIONS / BODY", textareaBox(t, `${pfx}-ed-body-input`, ed.bodyInput, 5)))
    .child(fieldBox(t, "CUSTOM INSTRUCTIONS", textareaBox(t, `${pfx}-ed-custom-input`, ed.customInstrInput, 3)));
}
