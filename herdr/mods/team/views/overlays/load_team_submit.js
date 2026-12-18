// Load Team Preset submit, preset-selection sync, and space-binding helpers (split from load_team.js).

import { shared, setShared } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { setField, createAsyncHydrator } from "../ui.js";
import { evaluateOverlaySpaceBinding, spaceBindingArgs } from "../space_picker.js";
import { resolveTeamLeadSlug, runLaunchAndFocus, scheduleOverlayRepoSync } from "./shell.js";

function scheduleOverlayProjectSync(ov, cx, nextProject) {
  if (!ov._projectHydrator) {
    ov._projectHydrator = createAsyncHydrator(
      (proj) => {
        const clean = String(proj ?? "");
        if (ov.project === clean && (!ov.projectInput || ov.projectInput.value() === clean)) {
          return "";
        }
        return `project:${clean}`;
      },
      (proj) => {
        if (!ov.projectDirty) {
          setField(ov, "project", ov.projectInput, proj);
        }
      },
    );
  }
  ov._projectHydrator(cx, nextProject);
}

function scheduleOverlayTeamTitleSync(ov, cx, nextTitle) {
  if (!ov._teamTitleHydrator) {
    ov._teamTitleHydrator = createAsyncHydrator(
      (title) => {
        const clean = String(title ?? "");
        if (ov.teamTitle === clean && (!ov.teamTitleInput || ov.teamTitleInput.value() === clean)) {
          return "";
        }
        return `teamTitle:${clean}`;
      },
      (title) => {
        if (!ov.teamTitleDirty) {
          setField(ov, "teamTitle", ov.teamTitleInput, title);
        }
      },
    );
  }
  ov._teamTitleHydrator(cx, nextTitle);
}

// Members a launch mode spawns: fanout runs the auto-spawn members (all members when none
// auto-spawn), team runs every member, and lead runs only the Lead.
export function collectActiveTeamMembers(preset, selectedMode) {
  const members = Array.isArray(preset?.members) ? preset.members.filter(Boolean) : [];
  if (selectedMode === "fanout") {
    const autoMembers = members.filter((m) => m.auto_spawn);
    return autoMembers.length > 0 ? autoMembers : members;
  }
  if (selectedMode === "team") return members;
  const leadSlug = resolveTeamLeadSlug(preset);
  return members.filter((m) => m.agent === leadSlug);
}

// Fanout spawns a Lead only without a target bead and when preset.lead is among the fanout
// members, matching the CLI's `_lead_spawn_on`.
function fanoutSpawnsLead(preset, selectedBead) {
  if (selectedBead || !preset?.lead) return false;
  return collectActiveTeamMembers(preset, "fanout").some((m) => m.agent === preset.lead);
}

// The Lead decides where `--space` lands, with the CLI's precedence: an explicit per-Lead
// machine override (not "default") wins, otherwise the selected `--on` machine.
function resolveLoadTeamLead(preset, selectedMode, selectedBead, teamOverrides, selectedMachine) {
  const leadSlug = resolveTeamLeadSlug(preset);
  if (!preset || !leadSlug) return { noLead: true, leadMachine: "" };
  if (selectedMode === "fanout" && !fanoutSpawnsLead(preset, selectedBead)) return { noLead: true, leadMachine: "" };
  const overrideMachine = String(teamOverrides?.[leadSlug]?.machine || "").trim();
  if (overrideMachine && overrideMachine !== "default") return { noLead: false, leadMachine: overrideMachine };
  return { noLead: false, leadMachine: selectedMachine };
}

export function evaluateLoadTeamSpaceBinding(view, ov, { preset, selectedMode, selectedBead, selectedMachine, teamOverrides }) {
  const { noLead, leadMachine } = resolveLoadTeamLead(preset, selectedMode, selectedBead, teamOverrides, selectedMachine);
  return evaluateOverlaySpaceBinding(view, ov, selectedMachine, { leadMachine, noLead });
}

export function syncLoadTeamPresetSelection(ov, cx, preset, state) {
  if (preset && preset.slug !== ov.lastTeamSlug) {
    const isFirstSync = !ov.lastTeamSlug;
    ov.lastTeamSlug = preset.slug;
    if (!ov.machineDirty) {
      if (isFirstSync && ov.initialMachineProp) {
        ov.machine = ov.initialMachineProp;
      } else {
        ov.machine = preset.default_machine || ov.initialMachineProp || state.config?.default_machine || "local";
      }
    }
    if (!ov.projectDirty) scheduleOverlayProjectSync(ov, cx, preset.project || "");
    if (!ov.teamTitleDirty) scheduleOverlayTeamTitleSync(ov, cx, preset.name || preset.slug || "");
    if (!ov.repoDirty) {
      const differsFromPreset = Boolean(
        preset.default_machine && ov.machine && ov.machine !== preset.default_machine,
      );
      const targetRepo = differsFromPreset
        ? (state.config?.repos?.[ov.machine] || preset.repo || state.config?.default_repo || "")
        : (preset.repo || state.config?.repos?.[ov.machine] || state.config?.default_repo || "");
      scheduleOverlayRepoSync(ov, cx, targetRepo);
    }
  } else if (!preset) {
    if (!ov.projectDirty && ov.project) scheduleOverlayProjectSync(ov, cx, "");
    if (!ov.teamTitleDirty && ov.teamTitle) scheduleOverlayTeamTitleSync(ov, cx, "");
  }
}

export function submitLoadTeamLaunch(view, evCx, ov, {
  selectedSlug,
  selectedBead,
  selectedMachine,
  selectedMode,
  effectiveProject,
  effectiveTeamTitle,
  preset,
}) {
  const args = ["teams", "launch", selectedSlug];
  if (selectedBead) args.push(selectedBead);
  args.push("--on", selectedMachine, "--mode", selectedMode);
  const cleanTitle = String(effectiveTeamTitle || "").trim();
  if (cleanTitle) args.push("--title", cleanTitle);
  const cleanProject = String(effectiveProject || "").trim();
  if (cleanProject) {
    args.push("--project", cleanProject);
  } else if (preset?.project) {
    args.push("--project", "");
  }
  const repo = (ov.repo || "").trim();
  if (repo) args.push("--repo", repo);
  if (ov.bypassPermissions) args.push("--bypass-permissions");
  const prompt = (ov.prompt || "").trim();
  if (prompt) args.push("--task", prompt);
  const overridesForTeam = (shared(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES) || {})[selectedSlug] || null;
  args.push(...spaceBindingArgs(evaluateLoadTeamSpaceBinding(view, ov, {
    preset, selectedMode, selectedBead, selectedMachine, teamOverrides: overridesForTeam || {},
  })));
  if (overridesForTeam && Object.keys(overridesForTeam).length > 0) {
    args.push("--member-overrides-json", JSON.stringify(overridesForTeam));
  }
  args.push("--json");
  runLaunchAndFocus(view, evCx, ov, args, {
    fallbackError: "Team launch failed",
    timeoutMs: 240000,
    spawnStepLabel: "Creating worktrees & spawning agents...",
    onSuccess: () => {
      if (overridesForTeam && Object.keys(overridesForTeam).length > 0) {
        const current = shared(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES) || {};
        if (current[selectedSlug]) {
          const next = { ...current };
          delete next[selectedSlug];
          setShared(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES, next);
        }
      }
    },
  });
}
