// Shepherd Assistant configuration card for Config Studio.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking, terminals } from "herdr";
import { makeSleepOpts } from "../../client_transport.js";
import { HARNESSES } from "../../constants.js";
import { btn, bumpDataVersion, pill, checkboxRow, fieldLabel, textareaBox, setField } from "../ui.js";
import { findShepherdTerminal, summonShepherd, isShepherdBusy } from "../helpers.js";
import { thinkingLevelsForHarness, bypassHintForHarness } from "../agent_editor.js";
import { ensureHarnessModelsLoaded, renderModelDropdown, renderThinkingDropdown } from "../model_picker.js";
import { statusPill, cfgFeedback, cfgInputWrap, labeledField, cardShell } from "./index.js";

export function resolveShepherdConfig(state) {
  const src = state?.config?.shepherd || state?.hubSettings?.shepherd || {};
  return {
    harness: String(src.harness || "pi").trim() || "pi",
    model: String(src.model || "inception/mercury-3").trim() || "inception/mercury-3",
    thinking: String(src.thinking ?? "").trim(),
    machine: String(src.machine ?? "").trim(),
    bypass_permissions: Boolean(src.bypass_permissions),
    custom_prompt: String(src.custom_prompt ?? ""),
  };
}

export function buildShepherdDigest(state) {
  const sh = resolveShepherdConfig(state);
  return JSON.stringify([
    sh.harness,
    sh.model,
    sh.thinking,
    sh.machine,
    sh.bypass_permissions,
    sh.custom_prompt,
  ]);
}

export function runSaveShepherd(view, evCx) {
  if (checking()) return;
  const cfgSt = view.cfg;
  if (!cfgSt || cfgSt.shepherdBusy) return;

  const harness = String(cfgSt.shepherdHarness || "pi").trim() || "pi";
  const model = String(cfgSt.shepherdModelVal || "").trim();
  if (!model) {
    cfgSt.shepherdError = "SHEPHERD MODEL is required";
    cfgSt.shepherdStatus = "";
    evCx.notify();
    return;
  }
  const thinking = String(cfgSt.shepherdThinking || "").trim();
  const machine = String(cfgSt.shepherdMachine || "").trim();
  const bypass = Boolean(cfgSt.shepherdBypass);
  const customPrompt = String(cfgSt.shepherdPromptVal ?? "");

  const args = [
    "config",
    "set",
    "--shepherd-harness",
    harness,
    "--shepherd-model",
    model,
    "--shepherd-thinking",
    thinking || "default",
    "--shepherd-machine",
    machine || "default",
    bypass ? "--shepherd-bypass" : "--no-shepherd-bypass",
    `--shepherd-prompt=${customPrompt}`,
    "--json",
  ];

  cfgSt.shepherdBusy = true;
  cfgSt.shepherdError = "";
  cfgSt.shepherdStatus = "";
  evCx.notify();

  evCx.spawn(async (asyncCx) => {
    try {
      const res = await view.client.runTeamCli(args);
      if (!res?.ok) {
        cfgSt.shepherdError = res?.error || "Failed to save Shepherd configuration";
        return;
      }
      cfgSt.shepherdDirty = false;
      view.client.configLoaded = false;
      await view.client.loadConfig(true).catch(() => null);
      cfgSt.shepherdStatus = res.data?.hub_synced
        ? "Saved Shepherd settings and synced to team-hub."
        : "Saved Shepherd settings to ~/.config/herdr-team/config.toml.";
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(makeSleepOpts(asyncCx)).catch(() => null);
      }
      bumpDataVersion();
    } catch (e) {
      cfgSt.shepherdError = String(e?.detail || e?.message || e);
    } finally {
      cfgSt.shepherdBusy = false;
      bumpDataVersion();
      asyncCx.notify();
    }
  });
}

function renderShepherdHeaderActions(view, t, shepherdTerm) {
  const busy = isShepherdBusy(view);
  return h_flex()
    .gap(6)
    .items_center()
    .child(
      statusPill(
        t,
        shepherdTerm ? `Online (${shepherdTerm.address})` : "Offline",
        Boolean(shepherdTerm),
        !shepherdTerm,
      ),
    )
    .child(
      btn(t, "cfg-shepherd-open", busy ? "Summoning..." : "Open Shepherd", {
        disabled: busy,
        icon: busy ? "spinner" : null,
        tooltip: "Focus or launch the Shepherd architect terminal",
        onClick: (_e, evCx) => summonShepherd(view, evCx),
      }),
    )
    .child(
      btn(t, "cfg-shepherd-restart", "Restart", {
        disabled: busy,
        icon: busy ? "spinner" : null,
        tooltip: "Restart Shepherd terminal to apply updated settings",
        onClick: (_e, evCx) => summonShepherd(view, evCx, { restart: true }),
      }),
    );
}

function renderShepherdModelThinkingRow(view, t, cfgSt, shepherdTargetMachine) {
  return h_flex()
    .gap(12)
    .flex_wrap()
    .child(
      div()
        .flex_1()
        .min_w(240)
        .child(
          labeledField(
            t,
            "MODEL",
            renderModelDropdown(t, {
              id: "cfg-shepherd-model",
              value: cfgSt.shepherdModelVal,
              harness: cfgSt.shepherdHarness,
              machine: shepherdTargetMachine,
              pickerState: cfgSt.shepherdModelPicker,
              inputEl: cfgInputWrap(t, "cfg-shepherd-model-input", cfgSt.shepherdModelInput, cfgSt.shepherdModelFocused),
              allowBlank: false,
              placeholder: "inception/mercury-3",
              view,
              tooltip: "Choose Shepherd model from harness catalog or enter a custom ID",
              onSelect: (chosen, evCx) => {
                cfgSt.hydrating = true;
                try {
                  setField(cfgSt, "shepherdModelVal", cfgSt.shepherdModelInput, chosen);
                } finally {
                  cfgSt.hydrating = false;
                }
                cfgSt.shepherdDirty = true;
                cfgSt.shepherdError = "";
                cfgSt.shepherdStatus = "";
                evCx?.notify?.();
              },
            }),
          ),
        ),
    )
    .child(
      v_flex()
        .flex_1()
        .min_w(240)
        .gap(4)
        .child(fieldLabel(t, "THINKING / EFFORT"))
        .child(
          renderThinkingDropdown(t, {
            id: "cfg-shepherd-thinking",
            value: cfgSt.shepherdThinking || "",
            harness: cfgSt.shepherdHarness,
            open: Boolean(cfgSt.shepherdModelPicker?.thinkingMenuOpen),
            onOpenChange: (next, evCx) => {
              if (cfgSt.shepherdModelPicker) cfgSt.shepherdModelPicker.thinkingMenuOpen = Boolean(next);
              evCx?.notify?.();
            },
            onSelect: (lvl, evCx) => {
              if (checking()) return;
              cfgSt.shepherdThinking = lvl;
              cfgSt.shepherdDirty = true;
              cfgSt.shepherdError = "";
              cfgSt.shepherdStatus = "";
              evCx?.notify?.();
            },
            tooltip: "Choose Shepherd thinking / reasoning effort level",
          }),
        ),
    );
}

function renderShepherdRuntimeFields(t, cfgSt, shepherdMachineList) {
  return v_flex()
    .gap(10)
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "MACHINE"))
        .child(
          h_flex()
            .id("cfg-shepherd-machine-pills")
            .flex_wrap()
            .gap(6)
            .children(
              shepherdMachineList.map((m) =>
                pill(
                  t,
                  `cfg-shepherd-machine-${m || "default"}`,
                  m || "default",
                  (cfgSt.shepherdMachine || "") === m,
                  (_e, evCx) => {
                    if (checking()) return;
                    cfgSt.shepherdMachine = m;
                    cfgSt.shepherdDirty = true;
                    cfgSt.shepherdError = "";
                    cfgSt.shepherdStatus = "";
                    evCx.notify();
                  },
                  {
                    px: 9,
                    rounded: 6,
                    textSize: 11.5,
                    tooltip: m ? `Run Shepherd on machine ${m}` : "Use config default machine for Shepherd",
                  },
                ),
              ),
            ),
        ),
    )
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "PERMISSIONS / SANDBOX"))
        .child(
          checkboxRow(
            t,
            "cfg-shepherd-bypass",
            cfgSt.shepherdBypass,
            "Bypass permissions / sandbox",
            (_e, evCx) => {
              if (checking()) return;
              cfgSt.shepherdBypass = !cfgSt.shepherdBypass;
              cfgSt.shepherdDirty = true;
              cfgSt.shepherdError = "";
              cfgSt.shepherdStatus = "";
              evCx.notify();
            },
            {
              boxId: "cfg-shepherd-bypass-box",
              hintId: "cfg-shepherd-bypass-hint",
              hint: bypassHintForHarness(cfgSt.shepherdHarness),
              tooltip: "Toggle Shepherd permission and sandbox bypass flags",
            },
          ),
        ),
    )
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "EXTRA SHEPHERD INSTRUCTIONS (OPTIONAL)"))
        .child(
          textareaBox(t, "cfg-shepherd-prompt-input", cfgSt.shepherdPromptInput, 3, {
            minHeight: 76,
            pad: 8,
            rounded: 7,
            textSize: 12,
            focused: cfgSt.shepherdPromptFocused,
          }),
        ),
    );
}

export function renderShepherdCard(view, t, state, { cfgSt, connectedMachines }) {
  const cfg = state.config || {};
  const shepherdTerm = findShepherdTerminal(terminals());
  const shepherdMachineList = [""];
  const seenShepMach = new Set([""]);
  for (const m of [
    "local",
    ...connectedMachines.map((x) => x?.name).filter(Boolean),
    cfg.default_machine,
    cfgSt.shepherdMachine,
  ]) {
    if (m && !seenShepMach.has(m)) {
      seenShepMach.add(m);
      shepherdMachineList.push(m);
    }
  }
  const shepherdTargetMachine = cfgSt.shepherdMachine || cfg.default_machine || "local";
  const shepherdFeedback = cfgFeedback(t, "config-shepherd-feedback", cfgSt.shepherdError, cfgSt.shepherdStatus);

  return cardShell(
    t,
    "config-card-shepherd",
    "Shepherd Assistant",
    "Configure the singleton Flock architect assistant (defaults: pi / inception/mercury-3)",
    renderShepherdHeaderActions(view, t, shepherdTerm),
    [
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "HARNESS"))
        .child(
          h_flex()
            .id("cfg-shepherd-harness-pills")
            .flex_wrap()
            .gap(6)
            .children(
              HARNESSES.map((h) =>
                pill(
                  t,
                  `cfg-shepherd-harness-${h}`,
                  h,
                  cfgSt.shepherdHarness === h,
                  (_e, evCx) => {
                    if (checking()) return;
                    cfgSt.shepherdHarness = h;
                    const supported = thinkingLevelsForHarness(h);
                    if (cfgSt.shepherdThinking && !supported.includes(cfgSt.shepherdThinking)) {
                      cfgSt.shepherdThinking = "";
                    }
                    cfgSt.shepherdDirty = true;
                    cfgSt.shepherdError = "";
                    cfgSt.shepherdStatus = "";
                    ensureHarnessModelsLoaded(view, cfgSt.shepherdModelPicker, evCx, h, shepherdTargetMachine);
                    evCx.notify();
                  },
                  { px: 9, rounded: 6, textSize: 11.5, tooltip: `Run Shepherd with ${h} harness` },
                ),
              ),
            ),
        ),
      renderShepherdModelThinkingRow(view, t, cfgSt, shepherdTargetMachine),
      renderShepherdRuntimeFields(t, cfgSt, shepherdMachineList),
      shepherdFeedback,
      h_flex()
        .gap(8)
        .items_center()
        .child(
          div()
            .flex_1()
            .text_size(11)
            .text_color(t.dim)
            .child("Restart Shepherd to apply changes to a running session"),
        )
        .child(
          btn(t, "cfg-shepherd-save", cfgSt.shepherdBusy ? "Saving..." : "Save Shepherd", {
            primary: true,
            disabled: cfgSt.shepherdBusy,
            icon: cfgSt.shepherdBusy ? "spinner" : null,
            tooltip: "Save Shepherd settings to config.toml and sync to team-hub",
            onClick: (_e, evCx) => runSaveShepherd(view, evCx),
          }),
        ),
    ].filter(Boolean),
  );
}
