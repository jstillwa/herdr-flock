// Restart Lead overlay and idempotent auto re-parenting for orphaned or live teams.

import { div } from "gpui-kit";
import { v_flex, h_flex, InputState } from "gpui-base";
import { checking, closeOverlay, machines, notify, openOverlay, props } from "herdr";
import { HARNESSES } from "../../constants.js";
import { bindField, btn, checkboxRow, fieldLabel, inputBox, pill, setField } from "../ui.js";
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
  buildTargetFromCard,
  collectMachineChoices,
} from "../helpers.js";
import { reparentLiveChildrenToLead } from "./restart_lead_reparent.js";

export { reparentLiveChildrenToLead };
import {
  bindRepoInput,
  getLaunchOfflineReasons,
  overlayOfflineWarning,
  overlayShell,
  probeOverlayRepo,
  renderLaunchOverlayFeedback,
  renderLaunchStepProgress,
  resolveDefaultRepoForMachine,
  runLaunchAndFocus,
} from "./shell.js";

function normalizeCardOrTarget(cardOrTarget) {
  if (!cardOrTarget || typeof cardOrTarget !== "object") return null;
  if (
    cardOrTarget.labels !== undefined ||
    cardOrTarget.profile !== undefined ||
    cardOrTarget.cwd !== undefined ||
    cardOrTarget.unresolvedRun !== undefined
  ) {
    return buildTargetFromCard(cardOrTarget);
  }
  return cardOrTarget;
}

export function openRestartLeadOverlay(cardOrTarget, teamChildren = [], _state = null) {
  const target = normalizeCardOrTarget(cardOrTarget);
  if (!target) return;
  openOverlay({
    mod: "team",
    kind: "dialog",
    width: 580,
    height: 640,
    props: {
      role: "overlay",
      overlayKind: "restart-lead",
      target,
      teamChildren: Array.isArray(teamChildren) ? teamChildren : [],
    },
  });
}

const RESUMABLE_HARNESSES = new Set(["claude", "pi", "codex", "agy"]);

export function hasRecoverableSessionForRestart(target = {}, baseProfile = null) {
  const targetAddr = String(target?.canonicalAddress || target?.address || target?.runId || "").trim();
  if (!targetAddr) return false;
  if (target?.hasRecoverableSession === false) return false;
  const rawHarness = String(target?.harness || target?.run?.harness || baseProfile?.harness || "").trim().toLowerCase();
  if (target?.hasRecoverableSession === true || target?.sessionId || target?.session_id) {
    return !rawHarness || RESUMABLE_HARNESSES.has(rawHarness);
  }
  return RESUMABLE_HARNESSES.has(rawHarness);
}

export function initRestartLeadOverlayState(p = {}, _cx, view) {
  const target = p.target || {};
  const state = view?.client?.snapshot?.() || view?.client?.state || {};
  const profiles = Array.isArray(state.agentProfiles) ? state.agentProfiles : [];
  const agentSlug = String(target.agentSlug || "").trim();
  const baseProfile = profiles.find((pr) => pr?.slug === agentSlug) || null;
  const machine = String(
    target.machine || baseProfile?.default_machine || state.config?.default_machine || "local",
  ).trim() || "local";
  const repo = String(target.repo || resolveDefaultRepoForMachine(state, machine) || "").trim();
  const harness = String(target.harness || baseProfile?.harness || "claude").trim() || "claude";
  const model = String(target.model || baseProfile?.model || "").trim();
  const thinking = String(target.thinking ?? baseProfile?.thinking ?? "").trim();
  const canResume = hasRecoverableSessionForRestart(target, baseProfile);

  const ov = {
    kind: "restart-lead",
    target,
    teamChildren: Array.isArray(p.teamChildren) ? p.teamChildren : [],
    agentSlug,
    baseProfile,
    project: String(target.project || "").trim(),
    machine,
    repo,
    repoDirty: Boolean(target.repo),
    repoProbeSeq: 0,
    repoProbeKey: "",
    repoProbeStatus: "unknown",
    repoProbeMsg: "",
    repoBrowse: createPathBrowseState(),
    sourceHarness: String(target.harness || baseProfile?.harness || "").trim().toLowerCase(),
    sourceModel: model,
    sourceThinking: thinking,
    canResume,
    resumeConversation: canResume,
    resumeDirty: false,
    harness,
    model,
    modelDirty: false,
    thinking,
    bypassPermissions: Boolean(target.bypassPermissions ?? baseProfile?.bypass_permissions),
    title: String(target.displayName || "").trim(),
    role: String(target.role || baseProfile?.role || "Lead").trim() || "Lead",
    oldLeadAddr: String(target.canonicalAddress || target.address || "").trim(),
    oldLeadRawAddr: String(target.address || "").trim(),
    oldLeadRunId: String(target.runId || target.run?.id || "").trim(),
    isOrphanedLead: Boolean(target.isOrphanedLead),
    modelPicker: createModelPickerState("ov-restart-lead"),
    busy: false,
    error: "",
    launchFailure: null,
    launchStep: null,
  };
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

export function buildRestartLeadSpawnArgs(ov, state = null) {
  const cleanAgent = String(ov.agentSlug || "").trim() || "lead";
  const cleanRepo = String(ov.repo || "").trim();
  const cleanProject = String(ov.project || "").trim();
  const cleanTitle = String(ov.title || "").trim();
  const cleanHarness = String(ov.harness || "claude").trim();
  const cleanModel = String((ov.modelInput ? ov.modelInput.value() : ov.model) || "").trim();
  const cleanThinking = String(ov.thinking || "").trim();
  const profiles = Array.isArray(state?.agentProfiles) ? state.agentProfiles : [];
  const base = ov.baseProfile || (ov.agentSlug ? profiles.find((pr) => pr?.slug === ov.agentSlug) || null : null);

  const args = [
    "spawn",
    cleanAgent,
    "--persistent",
    "--as-lead",
    "--on",
    ov.machine || "local",
  ];
  if (cleanRepo) args.push("--repo", cleanRepo);
  if (cleanProject) args.push("--project", cleanProject);
  if (cleanTitle && cleanTitle !== cleanAgent && cleanTitle !== base?.display_name) {
    args.push("--title", cleanTitle);
  }
  if (ov.bypassPermissions) args.push("--bypass-permissions");

  if (base) {
    const baseHarness = String(base.harness || "claude").trim();
    const baseModel = String(base.model || "").trim();
    const baseThinking = String(base.thinking || "").trim();
    if (cleanHarness && cleanHarness !== baseHarness) {
      args.push("--override-harness", cleanHarness);
      if (cleanModel) args.push("--override-model", cleanModel);
      if (cleanThinking) args.push("--override-thinking", cleanThinking);
    } else {
      if (cleanModel && cleanModel !== baseModel) {
        args.push("--override-model", cleanModel);
      }
      if (cleanThinking !== baseThinking) {
        args.push("--override-thinking", cleanThinking);
      }
    }
  } else {
    args.push("--harness", cleanHarness);
    if (cleanModel) args.push("--model", cleanModel);
    if (ov.role) args.push("--role", ov.role);
    if (cleanThinking) args.push("--thinking", cleanThinking);
  }
  args.push("--json");
  return args;
}

export function buildRestartLeadResumeArgs(ov, state = null) {
  const targetAddr = String(ov.oldLeadAddr || ov.oldLeadRawAddr || ov.oldLeadRunId || "").trim();
  const cleanRepo = String(ov.repo || "").trim();
  const cleanTitle = String(ov.title || "").trim();
  const cleanHarness = String(ov.harness || "").trim().toLowerCase();
  const cleanModel = String((ov.modelInput ? ov.modelInput.value() : ov.model) || "").trim();
  const cleanThinking = String(ov.thinking || "").trim();
  const profiles = Array.isArray(state?.agentProfiles) ? state.agentProfiles : [];
  const base = ov.baseProfile || (ov.agentSlug ? profiles.find((pr) => pr?.slug === ov.agentSlug) || null : null);
  const srcHarness = String(ov.sourceHarness || ov.target?.harness || base?.harness || "").trim().toLowerCase();
  const srcModel = String(ov.sourceModel || ov.target?.model || base?.model || "").trim();
  const srcThinking = String(ov.sourceThinking ?? ov.target?.thinking ?? base?.thinking ?? "").trim();

  const args = [
    "resume",
    targetAddr,
    "--on",
    ov.machine || "local",
  ];
  if (cleanRepo) args.push("--repo", cleanRepo);
  if (cleanTitle && cleanTitle !== ov.agentSlug && cleanTitle !== base?.display_name) {
    args.push("--title", cleanTitle);
  }
  if (ov.bypassPermissions) args.push("--bypass-permissions");

  const harnessChanged = Boolean(cleanHarness && srcHarness && cleanHarness !== srcHarness);
  if (harnessChanged) {
    args.push("--override-harness", cleanHarness);
    if (cleanModel) args.push("--override-model", cleanModel);
    if (cleanThinking) args.push("--override-thinking", cleanThinking);
  } else {
    if (cleanModel && cleanModel !== srcModel) {
      args.push("--override-model", cleanModel);
    }
    if (cleanThinking !== srcThinking) {
      args.push("--override-thinking", cleanThinking);
    }
  }
  args.push("--json");
  return args;
}

function submitRestartLead(view, evCx, ov, ovId, state = null) {
  const effState = state || view?.client?.snapshot?.() || view?.client?.state || {};
  const cleanModel = String((ov.modelInput ? ov.modelInput.value() : ov.model) || "").trim();
  const profiles = Array.isArray(effState.agentProfiles) ? effState.agentProfiles : [];
  const base = ov.baseProfile || (ov.agentSlug ? profiles.find((pr) => pr?.slug === ov.agentSlug) || null : null);
  const targetAddr = String(ov.oldLeadAddr || ov.oldLeadRawAddr || ov.oldLeadRunId || "").trim();
  const useResume = Boolean(ov.resumeConversation && targetAddr);
  const refHarness = useResume
    ? (ov.sourceHarness || String(base?.harness || "claude").trim())
    : String(base?.harness || "claude").trim();
  const harnessChanged = !base || ov.harness !== refHarness;
  if (harnessChanged && !cleanModel) {
    ov.error = "Model is required when changing harness or restarting without a saved profile.";
    evCx?.notify?.();
    return;
  }

  const args = useResume ? buildRestartLeadResumeArgs(ov, effState) : buildRestartLeadSpawnArgs(ov, effState);
  const oldLeadTargets = [ov.oldLeadAddr, ov.oldLeadRawAddr].filter(Boolean);
  const stopOldTarget = !useResume && !ov.isOrphanedLead ? (ov.oldLeadRunId || ov.oldLeadAddr || ov.oldLeadRawAddr) : "";

  runLaunchAndFocus(view, evCx, ov, args, {
    fallbackError: useResume ? "Failed to resume lead" : "Failed to restart lead",
    spawnStepLabel: useResume ? "Resuming lead session..." : "Spawning restarted lead...",
    overlayId: ovId,
    detachOnBgHost: true,
    onSuccess: async (res, _asyncCx, sleepOpts) => {
      const newLeadAddr = String(
        res?.data?.terminal || res?.data?.lead_terminal || res?.data?.run?.terminal || "",
      ).trim();
      const newRun = res?.data?.run || null;
      if (newRun && Array.isArray(view?.client?.state?.runs)) {
        if (!view.client.state.runs.some((r) => r?.id === newRun.id)) {
          view.client.state.runs = [newRun, ...view.client.state.runs];
        }
      }

      const reparent = await reparentLiveChildrenToLead({
        client: view.client,
        oldLeadTargets,
        newLeadAddr,
        sleepOpts,
      });

      if (stopOldTarget && stopOldTarget !== newLeadAddr) {
        await view.client.runTeamCli([
          "stop",
          stopOldTarget,
          "--reason",
          "Lead restarted",
          "--json",
        ]).catch(() => null);
      }

      if (typeof view?.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view?.bumpRefresh?.();
      }

      const cliReparented = res?.data?.reparented || {};
      const moved = Math.max(
        reparent.reparentedTerminals.length,
        reparent.reparentedRuns.length,
        Array.isArray(cliReparented.reparented_terminals) ? cliReparented.reparented_terminals.length : 0,
        Array.isArray(cliReparented.reparented_runs) ? cliReparented.reparented_runs.length : 0,
      );
      const skipNote = reparent.skippedExited.length > 0
        ? ` (${reparent.skippedExited.length} exited member skipped)`
        : "";
      const errNote = reparent.errors.length > 0
        ? ` (${reparent.errors.length} re-parent warning)`
        : "";
      notify({
        title: `${useResume ? "Resumed" : "Restarted"} lead ${ov.agentSlug || "lead"}`,
        body: `Re-parented ${moved} live member(s) onto ${reparent.newLeadCanonical || newLeadAddr}${skipNote}${errNote}`,
        level: reparent.errors.length > 0 ? "warning" : "success",
      });
    },
  });
}

function renderRestartContextCard(ov, t) {
  const kids = Array.isArray(ov.teamChildren) ? ov.teamChildren : [];
  const namesPreview = kids.slice(0, 5).map((k) => k.displayName || k.agentSlug || k.address).join(", ");
  const extraCount = kids.length > 5 ? ` +${kids.length - 5} more` : "";
  const targetAddr = String(ov.oldLeadAddr || ov.oldLeadRawAddr || ov.oldLeadRunId || "").trim();
  const useResume = Boolean(ov.resumeConversation && targetAddr);
  return v_flex()
    .id("ov-restart-lead-context")
    .flex_none()
    .p(10)
    .gap(5)
    .rounded(8)
    .border_1()
    .border_color(t.border)
    .bg(t.surface)
    .child(
      h_flex()
        .gap(6)
        .flex_wrap()
        .items_center()
        .child(div().text_size(12).font_semibold().text_color(t.foreground).child(ov.title || ov.agentSlug || "Lead"))
        .when(Boolean(ov.agentSlug), (el) =>
          el.child(div().px(5).py(1).rounded(4).bg(t.accent + "20").text_size(10).text_color(t.accent).child(ov.agentSlug)),
        )
        .when(Boolean(ov.project), (el) =>
          el.child(div().px(5).py(1).rounded(4).bg(t.done + "1E").text_size(10).text_color(t.done).child(ov.project)),
        )
        .child(div().px(5).py(1).rounded(4).bg(t.raised).text_size(10).text_color(t.muted).child(ov.machine)),
    )
    .child(
      div()
        .id("ov-restart-lead-children-summary")
        .text_size(11)
        .text_color(kids.length > 0 ? t.foreground : t.muted)
        .child(
          kids.length > 0
            ? `Auto re-parent: ${kids.length} live ${kids.length === 1 ? "member" : "members"} (${namesPreview}${extraCount}) -- no members respawned.`
            : "No live members currently attached to this lead.",
        ),
    )
    .child(
      div()
        .id("ov-restart-lead-context-subtext")
        .text_size(10)
        .text_color(t.dim)
        .child(
          useResume
            ? "Resumes the prior conversation in place, preserves bead binding, and retargets queued messages and questions."
            : "Bead, run, and worktree bindings are not copied to the restarted lead.",
        ),
    );
}

function renderResumeConversationControl(t, ov) {
  const targetAddr = String(ov.oldLeadAddr || ov.oldLeadRawAddr || ov.oldLeadRunId || "").trim();
  const disabled = !targetAddr;
  if (disabled) {
    return h_flex()
      .id("ov-restart-lead-resume")
      .px(9)
      .py(7)
      .gap(8)
      .items_center()
      .rounded(6)
      .border_1()
      .border_color(t.border)
      .bg(t.surface)
      .opacity(0.45)
      .tooltip("No prior lead session address available to resume")
      .child(
        div()
          .id("ov-restart-lead-resume-box")
          .size(16)
          .flex_none()
          .rounded(4)
          .border_1()
          .border_color(t.input)
          .bg(t.background),
      )
      .child(
        v_flex()
          .flex_1()
          .min_w(0)
          .gap(1)
          .child(div().text_size(11.5).font_medium().text_color(t.dim).child("Resume prior conversation"))
          .child(
            div()
              .id("ov-restart-lead-resume-hint")
              .text_size(10.5)
              .text_color(t.dim)
              .child("No prior lead session address available to resume"),
          ),
      );
  }
  return checkboxRow(
    t,
    "ov-restart-lead-resume",
    Boolean(ov.resumeConversation),
    "Resume prior conversation",
    (_e, evCx) => {
      if (checking() || ov.busy) return;
      ov.resumeConversation = !ov.resumeConversation;
      ov.resumeDirty = true;
      evCx.notify();
    },
    {
      boxId: "ov-restart-lead-resume-box",
      hintId: "ov-restart-lead-resume-hint",
      hint: ov.resumeConversation
        ? "Restarts the lead using team resume to preserve its prior conversation"
        : "Starts a fresh lead session without resuming prior conversation",
      tooltip: "Toggle resuming the lead's prior conversation via team resume",
    },
  );
}

function renderRestartRuntimeFields(view, t, ov, selectedMachine) {
  const labeled = (lbl, childEl, gap = 3) => v_flex().gap(gap).child(fieldLabel(t, lbl)).child(childEl);
  return v_flex()
    .gap(10)
    .child(
      labeled(
        "HARNESS",
        h_flex().flex_wrap().gap(5).children(
          HARNESSES.map((h) =>
            pill(t, `ov-restart-lead-harness-${h}`, h, ov.harness === h, (_e, evCx) => {
              if (checking() || ov.busy) return;
              const prevHarness = ov.harness;
              ov.harness = h;
              if (ov.thinking && !thinkingLevelsForHarness(h).includes(ov.thinking)) ov.thinking = "";
              if (h !== prevHarness) {
                if (ov.baseProfile && h === ov.baseProfile.harness && !ov.modelDirty) {
                  setField(ov, "model", ov.modelInput, ov.baseProfile.model || "");
                } else {
                  setField(ov, "model", ov.modelInput, "");
                  ov.modelDirty = false;
                }
              }
              ensureHarnessModelsLoaded(view, ov.modelPicker, evCx, h, selectedMachine);
              evCx.notify();
            }, { tooltip: `Restart lead using ${h} harness` }),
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
              id: "ov-restart-lead-model",
              value: ov.model,
              harness: ov.harness,
              machine: selectedMachine,
              pickerState: ov.modelPicker,
              inputEl: inputBox(t, "ov-restart-lead-model-input", ov.modelInput),
              allowBlank: false,
              placeholder: "Select model...",
              view,
              tooltip: "Choose model for the restarted lead or enter a custom ID",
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
              id: "ov-restart-lead-thinking",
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
              tooltip: "Choose thinking effort for the restarted lead",
            }),
          ).w(170).flex_none(),
        ),
    )
    .child(
      labeled(
        "BYPASS PERMISSIONS / SANDBOX",
        checkboxRow(t, "ov-restart-lead-bypass", ov.bypassPermissions, "Bypass permissions / sandbox", (_e, evCx) => {
          if (checking() || ov.busy) return;
          ov.bypassPermissions = !ov.bypassPermissions;
          evCx.notify();
        }, {
          boxId: "ov-restart-lead-bypass-box",
          hintId: "ov-restart-lead-bypass-hint",
          hint: bypassHintForHarness(ov.harness),
          tooltip: "Toggle permission and sandbox bypass for the restarted lead",
        }),
        4,
      ),
    )
    .child(
      labeled(
        "CONVERSATION",
        renderResumeConversationControl(t, ov),
        4,
      ),
    );
}

function renderRestartLeadFooter(view, t, ov, ovId, offlineReasons, state) {
  const canRestart = Boolean(!ov.busy && offlineReasons.length === 0);
  const stepBox = renderLaunchStepProgress(t, ov, "ov-restart-lead");
  const targetAddr = String(ov.oldLeadAddr || ov.oldLeadRawAddr || ov.oldLeadRunId || "").trim();
  const useResume = Boolean(ov.resumeConversation && targetAddr);
  const submitLabel = ov.busy ? (useResume ? "Resuming..." : "Restarting...") : (useResume ? "Resume Lead" : "Restart Lead");
  return v_flex()
    .flex_none()
    .gap(8)
    .when(Boolean(stepBox), (el) => el.child(stepBox))
    .child(
      h_flex()
        .flex_none()
        .justify_end()
        .gap(8)
        .child(
          btn(t, "ov-restart-lead-cancel", "Cancel", {
            px: 9,
            py: 4,
            textSize: 11,
            tooltip: "Close dialog without restarting lead",
            onClick: () => ovId && closeOverlay(ovId),
          }),
        )
        .child(
          btn(t, "ov-restart-lead-submit", submitLabel, {
            primary: true,
            disabled: !canRestart,
            icon: ov.busy ? "spinner" : "refresh",
            px: 9,
            py: 4,
            textSize: 11,
            tooltip: offlineReasons.join("; ") || (
              useResume
                ? "Resume lead session and auto re-parent live children"
                : "Spawn restarted lead and auto re-parent live children"
            ),
            onClick: (_e, evCx) => {
              if (checking() || ov.busy || !canRestart) return;
              submitRestartLead(view, evCx, ov, ovId, state);
            },
          }),
        ),
    );
}

export function renderRestartLeadOverlay(view, cx, t, state, ov) {
  const ovId = props()?.overlay;
  if (!ov.baseProfile && ov.agentSlug && Array.isArray(state?.agentProfiles)) {
    const found = state.agentProfiles.find((pr) => pr?.slug === ov.agentSlug) || null;
    if (found) ov.baseProfile = found;
  }
  const connectedMachines = machines();
  const machineChoices = collectMachineChoices(state, [ov.machine]);
  const selectedMachine = ov.machine || machineChoices[0] || "local";
  probeOverlayRepo(cx, ov, String(ov.repo || "").trim(), selectedMachine);
  const offlineReasons = getLaunchOfflineReasons(state, "", selectedMachine, connectedMachines);
  const warnBanner = overlayOfflineWarning(t, "ov-restart-lead-offline", offlineReasons);

  const body = v_flex()
    .id("ov-restart-lead-body")
    .flex_1()
    .min_h(0)
    .gap(10)
    .overflow_y_scrollbar()
    .when(Boolean(warnBanner), (el) => el.child(warnBanner))
    .child(renderRestartContextCard(ov, t))
    .child(
      v_flex()
        .gap(3)
        .child(fieldLabel(t, "WORKSPACE / REPO"))
        .child(
          renderPathInput(t, {
            id: "ov-restart-lead-repo",
            inputEl: inputBox(t, "ov-restart-lead-repo-input", ov.repoInput, { height: 30, px: 8, rounded: 6, textSize: 11.5 }),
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
        ),
    )
    .child(renderRestartRuntimeFields(view, t, ov, selectedMachine))
    .when(Boolean(ov.launchFailure || ov.error), (el) =>
      el.child(
        renderLaunchOverlayFeedback(view, t, ov, state, {
          idPrefix: "ov-restart-lead",
          overlayId: ovId,
          showLaunchStep: false,
        }),
      ),
    );

  const footer = renderRestartLeadFooter(view, t, ov, ovId, offlineReasons, state);
  const title = `Restart Lead: ${ov.title || ov.agentSlug || ov.oldLeadRawAddr || "Lead"}`;
  return overlayShell(view, t, title, body, footer);
}
