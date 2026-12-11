// Ad-hoc team member launch override modal overlay.

import { div } from "gpui-kit";
import { v_flex, h_flex, InputState, TextareaState } from "gpui-base";
import { checking, closeOverlay, props, shared, setShared } from "herdr";
import { HARNESSES, SHARED_KEYS } from "../../constants.js";
import { btn, pill, checkboxRow, bindField, fieldLabel, inputBox, textareaBox, setField } from "../ui.js";
import { collectMachineChoices } from "../helpers.js";
import { bypassHintForHarness } from "../agent_editor/form.js";
import {
  createModelPickerState,
  thinkingLevelsForHarness,
  ensureHarnessModelsLoaded,
  renderModelDropdown,
  renderThinkingDropdown,
} from "../model_picker.js";
import { overlayShell } from "./shell.js";

function computeMemberOverrideDiff(ov) {
  const base = ov.baseProfile || null;
  const baseHarness = String(base?.harness || "claude");
  const baseModel = String(base?.model || "");
  const baseThinking = String(base?.thinking || "");
  const baseMachine = String(ov.memberMachine || "").trim() || "default";
  const baseRole = String(ov.memberRole || base?.role || "Member");
  const baseBypass = Boolean(base?.bypass_permissions);

  const diff = {};
  if (ov.harness && ov.harness !== baseHarness) diff.harness = ov.harness;
  const cleanModel = String((ov.modelInput ? ov.modelInput.value() : ov.model) || "").trim();
  if (cleanModel && cleanModel !== baseModel) diff.model = cleanModel;
  const cleanThinking = String(ov.thinking || "");
  if (cleanThinking !== baseThinking) diff.thinking = cleanThinking;
  if (Boolean(ov.bypassPermissions) !== baseBypass) diff.bypass_permissions = Boolean(ov.bypassPermissions);
  if (ov.machine && ov.machine !== baseMachine) diff.machine = ov.machine;
  const cleanRole = String((ov.roleInput ? ov.roleInput.value() : ov.role) || "").trim();
  if (cleanRole && cleanRole !== baseRole) diff.role = cleanRole;
  const cleanPrompt = String((ov.promptTextarea ? ov.promptTextarea.value() : ov.prompt) || "").trim();
  if (cleanPrompt) diff.prompt = cleanPrompt;
  return diff;
}

function writeMemberOverride(teamSlug, agentSlug, diffOrNull) {
  if (!teamSlug || !agentSlug) return;
  const currentAll = shared(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES) || {};
  const nextAll = { ...currentAll };
  const currentTeam = { ...(currentAll[teamSlug] || {}) };
  if (diffOrNull && Object.keys(diffOrNull).length > 0) {
    currentTeam[agentSlug] = diffOrNull;
    nextAll[teamSlug] = currentTeam;
  } else {
    delete currentTeam[agentSlug];
    if (Object.keys(currentTeam).length > 0) nextAll[teamSlug] = currentTeam;
    else delete nextAll[teamSlug];
  }
  setShared(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES, nextAll);
}

export function initTeamMemberOverlayState(ovProps = {}, _cx) {
  const teamSlug = String(ovProps.teamSlug || "").trim();
  const agentSlug = String(ovProps.agentSlug || "").trim();
  const base = ovProps.baseProfile || null;
  const allOv = shared(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES) || {};
  const existing = ovProps.existingOverride || allOv[teamSlug]?.[agentSlug] || null;
  const hasThinking = existing && Object.prototype.hasOwnProperty.call(existing, "thinking");

  const ov = {
    kind: "team-member-override",
    teamSlug,
    agentSlug,
    displayName: String(base?.display_name || base?.name || agentSlug),
    memberRole: String(ovProps.memberRole || ""),
    memberMachine: String(ovProps.memberMachine || ""),
    baseProfile: base,
    harness: String(existing?.harness || base?.harness || "claude"),
    model: String(existing?.model || base?.model || ""),
    thinking: hasThinking ? String(existing.thinking || "") : String(base?.thinking || ""),
    machine: String(existing?.machine || String(ovProps.memberMachine || "").trim() || "default"),
    bypassPermissions:
      existing && typeof existing.bypass_permissions === "boolean"
        ? existing.bypass_permissions
        : Boolean(base?.bypass_permissions),
    role: String(existing?.role || ovProps.memberRole || base?.role || "Member"),
    prompt: String(existing?.prompt || ""),
    dirty: false,
    modelPicker: createModelPickerState("ov-mem"),
  };
  const markDirty = { onDirty: () => { ov.dirty = true; } };
  ov.modelInput = bindField(ov, "model", InputState.new({ placeholder: "Model ID (e.g. sonnet)", value: ov.model }), markDirty);
  ov.roleInput = bindField(ov, "role", InputState.new({ placeholder: "Member role...", value: ov.role }), markDirty);
  ov.promptTextarea = bindField(
    ov,
    "prompt",
    TextareaState.new({ placeholder: "Extra launch instructions for this member...", value: ov.prompt, rows: 3 }),
    { normalizeNewlines: true, ...markDirty },
  );
  return ov;
}

function renderMemberOverrideFields(view, t, ov, machineChoices) {
  const effectiveMachine = ov.machine === "default" ? "local" : ov.machine;
  const labeled = (lbl, childEl, gap = 3) => v_flex().gap(gap).child(fieldLabel(t, lbl)).child(childEl);

  return v_flex()
    .gap(10)
    .child(
      labeled(
        "HARNESS",
        h_flex().flex_wrap().gap(5).children(
          HARNESSES.map((h) =>
            pill(t, `ov-mem-harness-${h}`, h, ov.harness === h, (_e, evCx) => {
              if (checking()) return;
              ov.harness = h;
              if (ov.thinking && !thinkingLevelsForHarness(h).includes(ov.thinking)) ov.thinking = "";
              ov.dirty = true;
              ensureHarnessModelsLoaded(view, ov.modelPicker, evCx, h, effectiveMachine);
              evCx.notify();
            }, { tooltip: `Override harness to ${h} for this launch` }),
          ),
        ),
        4,
      ),
    )
    .child(
      h_flex()
        .gap(8)
        .child(
          labeled(
            "MODEL",
            renderModelDropdown(t, {
              id: "ov-mem-model",
              value: ov.model,
              harness: ov.harness,
              machine: effectiveMachine,
              pickerState: ov.modelPicker,
              inputEl: inputBox(t, "ov-mem-model-input", ov.modelInput),
              allowBlank: false,
              placeholder: "Select model...",
              view,
              tooltip: "Choose ad-hoc model override from harness catalog or enter a custom ID",
              onSelect: (chosen, evCx) => {
                setField(ov, "model", ov.modelInput, chosen);
                ov.dirty = true;
                evCx?.notify?.();
              },
            }),
          ).flex_1().min_w(0),
        )
        .child(
          labeled(
            "THINKING / EFFORT",
            renderThinkingDropdown(t, {
              id: "ov-mem-thinking",
              value: ov.thinking || "",
              harness: ov.harness,
              open: Boolean(ov.modelPicker?.thinkingMenuOpen),
              onOpenChange: (next, evCx) => {
                if (ov.modelPicker) ov.modelPicker.thinkingMenuOpen = Boolean(next);
                evCx?.notify?.();
              },
              onSelect: (lvl, evCx) => {
                ov.thinking = lvl;
                ov.dirty = true;
                evCx?.notify?.();
              },
              tooltip: "Choose ad-hoc thinking effort override for this harness",
            }),
          ).w(170).flex_none(),
        ),
    )
    .child(
      labeled(
        "MACHINE",
        h_flex().flex_wrap().gap(5).children(
          machineChoices.map((m) =>
            pill(t, `ov-mem-machine-${m}`, m, ov.machine === m, (_e, evCx) => {
              if (checking()) return;
              ov.machine = m;
              ov.dirty = true;
              evCx.notify();
            }, { tooltip: m === "default" ? "Use team or agent profile default machine" : `Override launch machine to ${m}` }),
          ),
        ),
        4,
      ),
    )
    .child(
      labeled(
        "BYPASS PERMISSIONS / SANDBOX",
        checkboxRow(t, "ov-mem-bypass", ov.bypassPermissions, "Bypass permissions / sandbox", (_e, evCx) => {
          if (checking()) return;
          ov.bypassPermissions = !ov.bypassPermissions;
          ov.dirty = true;
          evCx.notify();
        }, {
          boxId: "ov-mem-bypass-box",
          hintId: "ov-mem-bypass-hint",
          hint: bypassHintForHarness(ov.harness),
          tooltip: "Toggle permission and sandbox bypass override for this member",
        }),
        4,
      ),
    )
    .child(labeled("ROLE OVERRIDE", inputBox(t, "ov-mem-role-input", ov.roleInput)))
    .child(labeled("EXTRA LAUNCH PROMPT (OPTIONAL)", textareaBox(t, "ov-mem-prompt-input", ov.promptTextarea, 3)));
}

export function renderTeamMemberOverlay(view, _cx, t, state, ovState) {
  const ov = ovState || view.overlayState;
  const ovId = props()?.overlay;
  const rawMachines = collectMachineChoices(state, [ov.machine === "default" ? "" : ov.machine]);
  const machineChoices = ["default", ...rawMachines.filter((m) => m !== "default")];

  const subtitle = `Ad-hoc overrides for launching team ${ov.teamSlug || "preset"} (saved profile unchanged)`;
  const body = v_flex()
    .id("ov-mem-body")
    .flex_1()
    .min_h(0)
    .gap(10)
    .overflow_y_scrollbar()
    .child(div().text_size(11).text_color(t.muted).child(subtitle))
    .child(renderMemberOverrideFields(view, t, ov, machineChoices));

  const footer = h_flex()
    .flex_none()
    .gap(8)
    .items_center()
    .child(
      btn(t, "ov-mem-reset", "Reset to profile", {
        px: 9, py: 4, textSize: 11,
        tooltip: "Clear ad-hoc overrides and restore saved profile defaults",
        onClick: (_e, evCx) => {
          if (checking()) return;
          writeMemberOverride(ov.teamSlug, ov.agentSlug, null);
          if (ovId) closeOverlay(ovId);
          else evCx?.notify?.();
        },
      }),
    )
    .child(div().flex_1())
    .child(
      btn(t, "ov-mem-cancel", "Cancel", {
        px: 9, py: 4, textSize: 11,
        tooltip: "Discard changes and close member customization dialog",
        onClick: () => ovId && closeOverlay(ovId),
      }),
    )
    .child(
      btn(t, "ov-mem-apply", "Apply for launch", {
        primary: true, px: 9, py: 4, textSize: 11,
        tooltip: "Save ad-hoc overrides in memory for the next team launch",
        onClick: (_e, evCx) => {
          if (checking()) return;
          writeMemberOverride(ov.teamSlug, ov.agentSlug, computeMemberOverrideDiff(ov));
          if (ovId) closeOverlay(ovId);
          else evCx?.notify?.();
        },
      }),
    );

  const title = `Customize Member: ${ov.displayName || ov.agentSlug} (${ov.agentSlug})`;
  return overlayShell(view, t, title, body, footer);
}
