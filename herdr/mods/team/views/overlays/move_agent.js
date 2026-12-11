// Move / resume / switch-harness agent dialog overlay (backed by `team move`, `team resume`, `team swap`).

import { div, svg } from "gpui-kit";
import { v_flex, h_flex, InputState } from "gpui-base";
import { agents, checking, closeOverlay, machines, notify, openOverlay, props, terminals } from "herdr";
import { HARNESSES } from "../../constants.js";
import { bindField, btn, checkboxRow, fieldLabel, inputBox, pill, setField } from "../ui.js";
import { createDropdownSearchState } from "../dropdown.js";
import { createPathBrowseState, renderPathInput } from "../path_picker.js";
import { bypassHintForHarness } from "../agent_editor/form.js";
import {
  createModelPickerState,
  ensureHarnessModelsLoaded,
  renderModelDropdown,
  renderThinkingDropdown,
  thinkingLevelsForHarness,
} from "../model_picker.js";
import {
  collectMachineChoices,
  getIdentityContext,
  iconPath,
  statusMeta,
} from "../helpers.js";
import {
  bindRepoInput,
  getLaunchOfflineReasons,
  overlayOfflineWarning,
  overlayShell,
  probeOverlayRepo,
  renderLaunchOverlayFeedback,
  renderLaunchStepProgress,
  renderMachinePicker,
  runLaunchAndFocus,
  syncOverlayDefaultRepo,
} from "./shell.js";
import {
  MOVE_MODE_META,
  buildMoveArgs,
  extractMovedEntries,
  getMoveModeMeta,
  normalizeCardOrTarget,
  pickDefaultSwitchHarness,
  pickDefaultTargetMachine,
  resolveMoveDefaultRepo,
  resolveRepoHint,
  resolveSourceStatusInfo,
} from "./move_agent_helpers.js";

export {
  buildMoveArgs,
  extractMovedEntries,
  getMoveModeMeta,
  pickDefaultSwitchHarness,
  pickDefaultTargetMachine,
};

export function openMoveAgentOverlay(cardOrTarget, teamChildren = [], _state = null, opts = {}) {
  const target = normalizeCardOrTarget(cardOrTarget);
  if (!target) return;
  const mode = MOVE_MODE_META[opts?.mode] ? opts.mode : (opts?.team ? "move-team" : "move");
  openOverlay({
    mod: "team",
    kind: "dialog",
    width: 600,
    height: 660,
    props: {
      role: "overlay",
      overlayKind: "move-agent",
      mode,
      target,
      teamChildren: Array.isArray(teamChildren) ? teamChildren : [],
      ...(opts?.machine ? { machine: opts.machine } : {}),
      ...(opts?.repo ? { repo: opts.repo } : {}),
      ...(opts?.harness ? { harness: opts.harness } : {}),
    },
  });
}

export function initMoveAgentOverlayState(p = {}, _cx, view) {
  const target = normalizeCardOrTarget(p.target) || {};
  const teamChildren = Array.isArray(p.teamChildren) ? p.teamChildren : [];
  const rawMode = p.mode || (p.team ? "move-team" : "move");
  const mode = MOVE_MODE_META[rawMode] ? rawMode : "move";
  const modeMeta = getMoveModeMeta(mode);
  const state = view?.client?.snapshot?.() || view?.client?.state || {};
  const idCtx = getIdentityContext(state);
  const profiles = Array.isArray(state.agentProfiles) ? state.agentProfiles : [];
  const agentSlug = String(target.agentSlug || "").trim();
  const baseProfile = profiles.find((pr) => pr?.slug === agentSlug) || null;
  const sourceMachine = String(
    target.machine || baseProfile?.default_machine || state.config?.default_machine || "local",
  ).trim() || "local";
  const connectedMachines = machines() || [];
  const machineChoices = collectMachineChoices(state, [p.machine, sourceMachine]);
  const machine = p.machine
    ? String(p.machine).trim()
    : (mode === "switch" || mode === "resume"
      ? sourceMachine
      : pickDefaultTargetMachine(sourceMachine, machineChoices, connectedMachines, idCtx));
  const { sourceCwd, oscStatus, runStatus, sourceWorking } = resolveSourceStatusInfo(
    target,
    teamChildren,
    modeMeta,
    idCtx,
    terminals() || [],
    agents() || [],
  );
  const repo = p.repo !== undefined
    ? String(p.repo || "").trim()
    : resolveMoveDefaultRepo(state, sourceMachine, target.repo, sourceCwd, machine);
  const rawSrcHarness = String(target.harness || baseProfile?.harness || "").trim().toLowerCase();
  const requestedHarness = String(p.harness || "").trim().toLowerCase();
  let harness;
  if (HARNESSES.includes(requestedHarness)) {
    harness = requestedHarness;
  } else if (mode === "switch") {
    harness = pickDefaultSwitchHarness(rawSrcHarness);
  } else {
    harness = HARNESSES.includes(rawSrcHarness)
      ? rawSrcHarness
      : (HARNESSES.includes(baseProfile?.harness) ? baseProfile.harness : "claude");
  }
  const sourceModel = String(target.model || baseProfile?.model || "").trim();
  const model = harness === rawSrcHarness
    ? sourceModel
    : (baseProfile && harness === baseProfile.harness ? String(baseProfile.model || "").trim() : "");
  const sourceThinking = String(target.thinking ?? baseProfile?.thinking ?? "").trim();
  const thinking = harness === rawSrcHarness ? sourceThinking : "";

  const ov = {
    kind: "move-agent",
    mode,
    target,
    teamChildren,
    agentSlug,
    baseProfile,
    project: String(target.project || "").trim(),
    beadId: String(target.beadId || "").trim(),
    title: String(target.displayName || "").trim(),
    sourceAddress: String(target.canonicalAddress || target.address || target.runId || "").trim(),
    sourceRawAddr: String(target.address || "").trim(),
    sourceMachine,
    sourceCwd,
    sourceOscStatus: oscStatus,
    sourceRunStatus: runStatus,
    sourceWorking,
    sourceHarness: rawSrcHarness,
    sourceModel,
    sourceThinking,
    machine,
    machineMenuOpen: false,
    machineSearchVal: "",
    machineSearch: null,
    repo,
    repoDirty: Boolean(p.repo),
    repoProbeSeq: 0,
    repoProbeKey: "",
    repoProbeStatus: "unknown",
    repoProbeMsg: "",
    repoBrowse: createPathBrowseState(),
    harness,
    model,
    modelDirty: false,
    thinking,
    bypassPermissions: Boolean(target.bypassPermissions ?? baseProfile?.bypass_permissions),
    force: false,
    modelPicker: createModelPickerState("ov-move-agent"),
    busy: false,
    error: "",
    launchFailure: null,
    launchStep: null,
  };
  ov.machineSearch = createDropdownSearchState({
    target: ov,
    key: "machineSearchVal",
    placeholder: "Search machines...",
  });
  ov.repoInput = bindRepoInput(ov, ov.repo);
  ov.modelInput = bindField(
    ov,
    "model",
    InputState.new({ placeholder: "Model ID (e.g. opus, sonnet)", value: ov.model }),
    { onDirty: () => { ov.modelDirty = true; } },
  );
  view?.handle?.focus?.();
  return ov;
}

function submitMoveAgent(view, evCx, ov, ovId) {
  const modeMeta = getMoveModeMeta(ov.mode);
  const targetAddr = String(ov.sourceAddress || ov.sourceRawAddr || "").trim();
  if (!targetAddr) {
    ov.error = "Missing source terminal address.";
    evCx?.notify?.();
    return;
  }
  const cleanModel = String((ov.modelInput ? ov.modelInput.value() : ov.model) || "").trim();
  const harnessChanged = Boolean(ov.harness && ov.harness !== ov.sourceHarness);
  if (harnessChanged && !cleanModel) {
    ov.error = "Model is required when changing harness.";
    evCx?.notify?.();
    return;
  }

  const args = buildMoveArgs(ov);
  const stepLabel = ov.sourceWorking && !ov.force
    ? "Waiting for active turn to finish..."
    : modeMeta.stepLabel;
  const actionNoun = ov.mode === "switch" ? "switch harness" : (ov.mode === "resume" ? "resume agent" : "move agent");
  const fallbackError = modeMeta.isTeam ? "Failed to move team" : `Failed to ${actionNoun}`;

  runLaunchAndFocus(view, evCx, ov, args, {
    fallbackError,
    spawnStepLabel: stepLabel,
    overlayId: ovId,
    detachOnBgHost: true,
    notifyOnError: (errMsg) => ({ title: fallbackError, body: errMsg, level: "error" }),
    extractTerminals: (res) => extractMovedEntries(res),
    extractTerminal: (res) =>
      String(res?.data?.terminal || res?.data?.lead?.terminal || res?.data?.run?.terminal || "").trim(),
    onSuccess: async (res, _asyncCx, sleepOpts) => {
      if (typeof view?.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view?.bumpRefresh?.();
      }
      const data = res?.data || {};
      const destMach = String(data?.destination?.machine || ov.machine || "local").trim();
      const newTerminal = String(data?.terminal || data?.lead?.terminal || "").trim();
      const agentLabel = ov.title || ov.agentSlug || "agent";
      if (data?.team) {
        const count = Number(data?.moved_count) || (1 + (Array.isArray(data?.children) ? data.children.length : 0));
        notify({
          title: `Moved team (${count} agents)`,
          body: `${ov.title || ov.agentSlug || "Team"} -> ${destMach} (${newTerminal})`,
          level: "success",
        });
        return;
      }
      const modeLabel = String(data?.destination?.mode || "native").trim();
      const reparentErrs = data?.reparented?.errors?.length || 0;
      const reparentNote = reparentErrs > 0 ? ` (${reparentErrs} re-parent warning)` : "";
      const toastLevel = reparentErrs > 0 ? "warning" : "success";
      if (ov.mode === "switch") {
        const destHarness = String(data?.destination?.harness || ov.harness || "").trim();
        notify({
          title: `Switched ${agentLabel}`,
          body: `Now running ${destHarness} (${modeLabel}) -> ${newTerminal}${reparentNote}`,
          level: toastLevel,
        });
      } else if (ov.mode === "resume") {
        notify({
          title: `Resumed ${agentLabel}`,
          body: `Resumed on ${destMach} (${modeLabel}) -> ${newTerminal}${reparentNote}`,
          level: toastLevel,
        });
      } else {
        notify({
          title: `Moved ${agentLabel}`,
          body: `Resumed on ${destMach} (${modeLabel}) -> ${newTerminal}${reparentNote}`,
          level: toastLevel,
        });
      }
    },
  });
}

function resolveContextNotice(ov) {
  if (ov.mode === "switch") {
    return `Converts and relaunches conversation on ${ov.sourceMachine}; local worktrees and uncommitted files stay in place.`;
  }
  if (ov.mode === "resume") {
    if (ov.target?.isOrphanedLead) {
      return `Restarts and resumes Lead conversation on ${ov.machine || ov.sourceMachine} and re-parents live workers.`;
    }
    return `Restarts and resumes conversation on ${ov.machine || ov.sourceMachine}; source worktrees and uncommitted files stay on ${ov.sourceMachine}.`;
  }
  return `Migrates conversation session only; source worktrees and uncommitted files stay on ${ov.sourceMachine}.`;
}

function renderMoveContextCard(ov, t, modeMeta) {
  const kids = Array.isArray(ov.teamChildren) ? ov.teamChildren : [];
  const st = statusMeta(t, ov.sourceOscStatus, ov.sourceRunStatus, {});
  const namesPreview = kids.slice(0, 4).map((k) => k.displayName || k.agentSlug || k.address).join(", ");
  const extraCount = kids.length > 4 ? ` +${kids.length - 4} more` : "";
  const cwdText = ov.sourceCwd || ov.target?.repo || "(unknown cwd)";
  const runtimeLabel = [ov.sourceHarness, ov.sourceModel, ov.sourceThinking ? `(${ov.sourceThinking})` : ""]
    .filter(Boolean)
    .join(" / ");

  return v_flex()
    .id("ov-move-agent-context").flex_none().p(10).gap(5).rounded(8)
    .border_1().border_color(t.border).bg(t.surface)
    .child(
      h_flex().gap(6).flex_wrap().items_center()
        .child(div().text_size(12).font_semibold().text_color(t.foreground).child(ov.title || ov.agentSlug || "Agent"))
        .when(Boolean(ov.agentSlug), (el) =>
          el.child(div().px(5).py(1).rounded(4).bg(t.accent + "20").text_size(10).text_color(t.accent).child(ov.agentSlug)),
        )
        .when(Boolean(ov.project), (el) =>
          el.child(div().px(5).py(1).rounded(4).bg(t.done + "1E").text_size(10).text_color(t.done).child(ov.project)),
        )
        .child(div().px(5).py(1).rounded(4).bg(t.raised).text_size(10).text_color(t.muted).child(ov.sourceMachine))
        .child(
          div().id("ov-move-agent-source-status").px(5).py(1).rounded(4)
            .bg((st?.color || t.dim) + "22").text_size(10).font_semibold().text_color(st?.color || t.dim)
            .child(ov.sourceWorking ? "Working" : (st?.shortLabel || "Idle")),
        )
        .when(Boolean(ov.beadId), (el) =>
          el.child(
            div().id("ov-move-agent-bead").px(5).py(1).rounded(4)
              .bg(t.accent + "18").text_size(10).font_semibold().text_color(t.accent).child(ov.beadId),
          ),
        ),
    )
    .child(
      h_flex().gap(5).items_center().min_w(0)
        .child(div().flex_none().text_size(10.5).font_semibold().text_color(t.dim).child("Source:"))
        .child(
          div().id("ov-move-agent-source-cwd").flex_1().min_w(0).truncate().text_size(11)
            .text_color(t.muted).tooltip(`${ov.sourceMachine}: ${cwdText}`).child(`${ov.sourceMachine}: ${cwdText}`),
        )
        .when(Boolean(runtimeLabel), (el) =>
          el.child(div().flex_none().text_size(10).text_color(t.dim).child(runtimeLabel)),
        ),
    )
    .when(modeMeta.isTeam, (el) =>
      el.child(
        div().id("ov-move-agent-team-summary").text_size(11).text_color(t.foreground)
          .child(`Migrating Lead + ${kids.length} live ${kids.length === 1 ? "worker" : "workers"} (${namesPreview}${extraCount}).`),
      ),
    )
    .child(
      h_flex().id("ov-move-agent-session-notice").mt(2).px(8).py(5).gap(6).items_center().rounded(6)
        .bg(t.working + "14").border_1().border_color(t.working + "45")
        .child(svg(iconPath("alert")).size(12).flex_none().text_color(t.working))
        .child(
          div().flex_1().min_w(0).text_size(10.5).text_color(t.foreground)
            .child(resolveContextNotice(ov)),
        ),
    );
}

function renderMoveTargetSection(view, cx, t, state, ov, machineChoices, selectedMachine, connectedMachines, modeMeta) {
  const preserveSameHostRepo = ov.mode === "resume" && selectedMachine === ov.sourceMachine && Boolean(ov.repo);
  if (!modeMeta.lockMachine && !preserveSameHostRepo) {
    syncOverlayDefaultRepo(ov, cx, state, selectedMachine);
  }
  const cleanRepo = String(ov.repo || "").trim();
  probeOverlayRepo(cx, ov, cleanRepo, selectedMachine);
  const repoHint = resolveRepoHint(ov, selectedMachine, cleanRepo);
  const hintColor = repoHint?.tone === "warn" ? t.working : (repoHint?.tone === "ok" ? t.done : t.dim);

  return v_flex()
    .gap(10)
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, modeMeta.lockMachine ? "HOST MACHINE (LOCKED)" : "TARGET MACHINE"))
        .when(modeMeta.lockMachine, (el) =>
          el.child(
            h_flex()
              .id("ov-move-agent-machine-locked")
              .h(30).px(9).gap(6).items_center().rounded(6)
              .border_1().border_color(t.border).bg(t.surface)
              .tooltip("Locked to source host for harness switch; use Move to host... to migrate hosts")
              .child(svg(iconPath("server")).size(12).flex_none().text_color(t.muted))
              .child(div().flex_1().min_w(0).truncate().text_size(11.5).font_medium().text_color(t.foreground).child(selectedMachine))
              .child(div().px(5).py(1).rounded(4).bg(t.raised).text_size(9.5).text_color(t.dim).child("current host")),
          ),
        )
        .when(!modeMeta.lockMachine, (el) =>
          el.child(
            renderMachinePicker(
              t, "ov-move-agent-machine", machineChoices, selectedMachine, connectedMachines,
              (nextMachine, evCx) => {
                if (checking() || ov.busy) return;
                ov.machine = nextMachine;
                ov.repoProbeKey = "";
                ov.repoProbeStatus = "unknown";
                ov.repoProbeMsg = "";
                if (!ov.repoDirty) {
                  const nextRepo = resolveMoveDefaultRepo(
                    state, ov.sourceMachine, ov.target?.repo, ov.sourceCwd, nextMachine,
                  );
                  setField(ov, "repo", ov.repoInput, nextRepo);
                }
                ensureHarnessModelsLoaded(view, ov.modelPicker, evCx, ov.harness, nextMachine);
                evCx?.notify?.();
              },
              {
                open: Boolean(ov.machineMenuOpen),
                onOpenChange: (next, evCx) => { ov.machineMenuOpen = Boolean(next); evCx?.notify?.(); },
                searchState: ov.machineSearch,
              },
            ),
          ),
        ),
    )
    .child(
      v_flex()
        .gap(3)
        .child(fieldLabel(t, modeMeta.lockMachine ? "WORKSPACE / REPO" : "DESTINATION WORKSPACE / REPO"))
        .child(
          renderPathInput(t, {
            id: "ov-move-agent-repo",
            inputEl: inputBox(t, "ov-move-agent-repo-input", ov.repoInput, { height: 30, px: 8, rounded: 6, textSize: 11.5 }),
            browseState: ov.repoBrowse,
            machine: selectedMachine,
            initialPath: ov.repo,
            mode: "folder",
            onSelect: (chosen) => {
              setField(ov, "repo", ov.repoInput, chosen);
              ov.repoDirty = true;
              ov.repoProbeKey = "";
            },
          }),
        )
        .when(Boolean(repoHint), (el) =>
          el.child(div().id("ov-move-agent-repo-hint").text_size(10.5).text_color(hintColor).child(repoHint.text)),
        ),
    );
}

function renderHarnessSelector(view, t, ov, selectedMachine, modeMeta) {
  const isSwitch = ov.mode === "switch";
  const labelText = isSwitch
    ? "TARGET HARNESS"
    : (modeMeta.isTeam ? "LEAD HARNESS OVERRIDE (OPTIONAL)" : "HARNESS OVERRIDE (OPTIONAL)");
  const pillsRow = h_flex().flex_wrap().gap(5).children(
    HARNESSES.map((h) =>
      pill(t, `ov-move-agent-harness-${h}`, h, ov.harness === h, (_e, evCx) => {
        if (checking() || ov.busy) return;
        const prevHarness = ov.harness;
        ov.harness = h;
        if (ov.thinking && !thinkingLevelsForHarness(h).includes(ov.thinking)) ov.thinking = "";
        if (h !== prevHarness) {
          if (h === ov.sourceHarness && !ov.modelDirty) {
            setField(ov, "model", ov.modelInput, ov.sourceModel || "");
          } else if (ov.baseProfile && h === ov.baseProfile.harness && !ov.modelDirty) {
            setField(ov, "model", ov.modelInput, ov.baseProfile.model || "");
          } else {
            setField(ov, "model", ov.modelInput, "");
            ov.modelDirty = false;
          }
        }
        ensureHarnessModelsLoaded(view, ov.modelPicker, evCx, h, selectedMachine);
        evCx.notify();
      }, { tooltip: `${isSwitch ? "Switch" : "Move"} session using ${h} harness` }),
    ),
  );
  const block = v_flex()
    .gap(5)
    .child(
      h_flex().gap(6).items_center()
        .child(fieldLabel(t, labelText))
        .when(isSwitch && Boolean(ov.sourceHarness), (el) =>
          el.child(
            div().px(5).py(1).rounded(4).bg(t.raised).text_size(9.5).text_color(t.muted)
              .child(`from ${ov.sourceHarness}`),
          ),
        ),
    )
    .child(pillsRow)
    .when(isSwitch && ov.harness === "agy", (el) =>
      el.child(
        div().id("ov-move-agent-agy-note").text_size(10).text_color(t.dim)
          .child("agy uses a generated context markdown file fallback (--prompt-interactive)."),
      ),
    );
  if (!isSwitch) return block;
  return block
    .id("ov-move-agent-harness-highlight")
    .p(9).rounded(8).border_1().border_color(t.accent + "66").bg(t.accent + "0E");
}

function renderMoveRuntimeSection(view, t, ov, selectedMachine, modeMeta) {
  const labeled = (lbl, childEl, gap = 3) => v_flex().gap(gap).child(fieldLabel(t, lbl)).child(childEl);
  return v_flex()
    .gap(10)
    .child(renderHarnessSelector(view, t, ov, selectedMachine, modeMeta))
    .child(
      h_flex()
        .gap(8)
        .child(
          labeled(
            "MODEL",
            renderModelDropdown(t, {
              id: "ov-move-agent-model",
              value: ov.model,
              harness: ov.harness,
              machine: selectedMachine,
              pickerState: ov.modelPicker,
              inputEl: inputBox(t, "ov-move-agent-model-input", ov.modelInput),
              allowBlank: false,
              placeholder: "Select model...",
              view,
              tooltip: "Choose target model or enter a custom ID",
              onSelect: (chosen, evCx) => {
                setField(ov, "model", ov.modelInput, chosen);
                ov.modelDirty = true;
                evCx?.notify?.();
              },
            }),
          ).flex_1().min_w(0),
        )
        .child(
          labeled(
            "THINKING / EFFORT",
            renderThinkingDropdown(t, {
              id: "ov-move-agent-thinking",
              value: ov.thinking || "",
              harness: ov.harness,
              open: Boolean(ov.modelPicker?.thinkingMenuOpen),
              onOpenChange: (next, evCx) => {
                if (ov.modelPicker) ov.modelPicker.thinkingMenuOpen = Boolean(next);
                evCx?.notify?.();
              },
              onSelect: (lvl, evCx) => {
                ov.thinking = lvl;
                evCx?.notify?.();
              },
              tooltip: "Choose thinking effort for target session",
            }),
          ).w(170).flex_none(),
        ),
    )
    .when(modeMeta.isTeam, (el) =>
      el.child(
        div()
          .id("ov-move-agent-team-runtime-note")
          .text_size(10.5)
          .text_color(t.dim)
          .child("Harness, model, and thinking overrides apply to the Lead; workers keep their own runtime."),
      ),
    )
    .child(
      labeled(
        "BYPASS PERMISSIONS / SANDBOX",
        checkboxRow(t, "ov-move-agent-bypass", ov.bypassPermissions, "Bypass permissions / sandbox", (_e, evCx) => {
          if (checking() || ov.busy) return;
          ov.bypassPermissions = !ov.bypassPermissions;
          evCx.notify();
        }, {
          boxId: "ov-move-agent-bypass-box",
          hintId: "ov-move-agent-bypass-hint",
          hint: bypassHintForHarness(ov.harness),
          tooltip: "Toggle permission and sandbox bypass for relaunched session",
        }),
        4,
      ),
    );
}

function renderMoveAgentFooter(view, t, ov, ovId, offlineReasons, modeMeta) {
  const canMove = Boolean(!ov.busy && offlineReasons.length === 0);
  const stepBox = renderLaunchStepProgress(t, ov, "ov-move-agent");
  const idleIcon = ov.mode === "switch" ? "agents" : (ov.mode === "resume" ? "refresh" : "server");
  const submitTooltip = offlineReasons.join("; ") || (
    ov.mode === "switch"
      ? "Convert session and relaunch agent into the selected harness"
      : (ov.mode === "resume"
        ? "Restart and resume agent session"
        : (modeMeta.isTeam ? "Migrate Lead and live team workers to target host" : "Migrate agent session to target host"))
  );
  return v_flex()
    .flex_none().gap(8)
    .when(Boolean(stepBox), (el) => el.child(stepBox))
    .child(
      h_flex()
        .flex_none().justify_end().gap(8)
        .child(
          btn(t, "ov-move-agent-cancel", "Cancel", {
            px: 9, py: 4, textSize: 11, tooltip: "Close dialog without changes",
            onClick: () => ovId && closeOverlay(ovId),
          }),
        )
        .child(
          btn(t, "ov-move-agent-submit", ov.busy ? modeMeta.busyLabel : modeMeta.submitLabel, {
            primary: true, disabled: !canMove, icon: ov.busy ? "spinner" : idleIcon,
            px: 9, py: 4, textSize: 11, tooltip: submitTooltip,
            onClick: (_e, evCx) => {
              if (checking() || ov.busy || !canMove) return;
              submitMoveAgent(view, evCx, ov, ovId);
            },
          }),
        ),
    );
}

export function renderMoveAgentOverlay(view, cx, t, state, ov) {
  const ovId = props()?.overlay;
  const modeMeta = getMoveModeMeta(ov.mode);
  if (!ov.baseProfile && ov.agentSlug && Array.isArray(state?.agentProfiles)) {
    const found = state.agentProfiles.find((pr) => pr?.slug === ov.agentSlug) || null;
    if (found) ov.baseProfile = found;
  }
  const connectedMachines = machines() || [];
  const machineChoices = collectMachineChoices(state, [ov.machine, ov.sourceMachine]);
  const selectedMachine = ov.machine || machineChoices[0] || "local";
  const offlineReasons = getLaunchOfflineReasons(
    state, ov.beadId, selectedMachine, connectedMachines, [ov.sourceMachine],
  );
  const warnBanner = overlayOfflineWarning(t, "ov-move-agent-offline", offlineReasons);
  const forceActionVerb = ov.mode === "switch" ? "Switch" : (ov.mode === "resume" ? "Resume" : "Move");

  const targetSection = renderMoveTargetSection(
    view, cx, t, state, ov, machineChoices, selectedMachine, connectedMachines, modeMeta,
  );
  const runtimeSection = renderMoveRuntimeSection(view, t, ov, selectedMachine, modeMeta);

  const body = v_flex()
    .id("ov-move-agent-body").flex_1().min_h(0).gap(10).overflow_y_scrollbar()
    .when(Boolean(warnBanner), (el) => el.child(warnBanner))
    .child(renderMoveContextCard(ov, t, modeMeta))
    .child(ov.mode === "switch" ? runtimeSection : targetSection)
    .child(ov.mode === "switch" ? targetSection : runtimeSection)
    .when(Boolean(ov.sourceWorking), (el) =>
      el.child(
        v_flex().gap(4).child(fieldLabel(t, "ACTIVE TURN")).child(
          checkboxRow(t, "ov-move-agent-force", ov.force, `${forceActionVerb} now (interrupt active turn)`, (_e, evCx) => {
            if (checking() || ov.busy) return;
            ov.force = !ov.force;
            evCx.notify();
          }, {
            boxId: "ov-move-agent-force-box",
            hintId: "ov-move-agent-force-hint",
            hint: "Source is working. Leave unchecked to wait cleanly for the active turn to finish (--force when checked).",
            accent: t.working,
            tooltip: "Pass --force to skip waiting for active working turn to go idle",
          }),
        ),
      ),
    )
    .when(Boolean(ov.launchFailure || ov.error), (el) =>
      el.child(renderLaunchOverlayFeedback(view, t, ov, state, {
        idPrefix: "ov-move-agent", overlayId: ovId, showLaunchStep: false,
      })),
    );

  const footer = renderMoveAgentFooter(view, t, ov, ovId, offlineReasons, modeMeta);
  const title = `${modeMeta.titlePrefix}: ${ov.title || ov.agentSlug || ov.sourceRawAddr || "Agent"}`;
  return overlayShell(view, t, title, body, footer);
}
