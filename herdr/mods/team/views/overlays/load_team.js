// Load Team Preset overlay.

import { div } from "gpui-kit";
import { v_flex, h_flex, InputState } from "gpui-base";
import { machines, terminals, closeOverlay, props, run, shared, setShared } from "herdr";
import { SHARED_KEYS, LAUNCH_MODES } from "../../constants.js";
import { btn, checkboxRow, bindField, fieldLabel, inputBox, setField, createAsyncHydrator } from "../ui.js";
import { createDropdownSearchState, renderDropdown } from "../dropdown.js";
import { createPathBrowseState, renderPathInput } from "../path_picker.js";
import {
  indexBy,
  beadMatchesProject,
  collectMachineChoices,
  collectProjects,
} from "../helpers.js";
import { renderTeamPresetList, renderTeamRosterCard } from "./load_team_members.js";
import {
  overlayShell,
  overlayOfflineWarning,
  bindRepoInput,
  resolveDefaultRepoForMachine,
  scheduleOverlayRepoSync,
  syncOverlayDefaultRepo,
  probeOverlayRepo,
  getLaunchOfflineReasons,
  getLaunchPreflightChecks,
  resolveTeamLeadSlug,
  preflightNotice,
  renderMachinePicker,
  renderBeadPicker,
  runLaunchAndFocus,
  renderLaunchStepProgress,
  renderLaunchOverlayFeedback,
} from "./shell.js";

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

export function initLoadTeamOverlayState(p, _cx, view) {
  const initialMachineProp = String(p?.machine || "").trim();
  const initMachine = initialMachineProp || view?.client?.config?.default_machine || "local";
  const defaultRepo = p.repo ?? resolveDefaultRepoForMachine({ config: view?.client?.config }, initMachine);
  const initialProject = String(p?.project || "").trim();
  const initialTeamTitle = String(p?.title ?? p?.teamTitle ?? p?.teamName ?? "").trim();
  const ov = {
    kind: "load-team",
    team: p.teamSlug || "",
    lastTeamSlug: "",
    teamMode: "",
    teamSearchVal: "",
    teamTitle: initialTeamTitle,
    teamTitleDirty: Boolean(initialTeamTitle),
    initialMachineProp,
    machine: initialMachineProp || "",
    machineDirty: false,
    machineMenuOpen: false,
    project: initialProject,
    projectDirty: Boolean(initialProject),
    projectMenuOpen: false,
    bead: p.beadId ?? "",
    repo: defaultRepo,
    repoDirty: Boolean(p.repo),
    repoProbeSeq: 0,
    repoProbeKey: "",
    repoProbeStatus: "unknown",
    repoProbeMsg: "",
    repoBrowse: createPathBrowseState(),
    prompt: "",
    bypassPermissions: false,
    busy: false,
    error: "",
  };
  ov.teamSearchState = createDropdownSearchState({
    target: ov,
    key: "teamSearchVal",
    placeholder: "Search team presets...",
  });
  ov.teamSearchInput = ov.teamSearchState.input;
  ov.projectSearch = createDropdownSearchState({ placeholder: "Search projects..." });
  ov.machineSearch = createDropdownSearchState({ placeholder: "Search machines..." });
  ov.beadSearch = createDropdownSearchState({ placeholder: "Search beads..." });
  ov.teamTitleInput = bindField(
    ov,
    "teamTitle",
    InputState.new({
      value: initialTeamTitle,
      placeholder: "Optional team name (defaults to preset name)",
    }),
    {
      onDirty: () => {
        ov.teamTitleDirty = true;
      },
    },
  );
  ov.projectInput = bindField(
    ov,
    "project",
    InputState.new({
      value: initialProject,
      placeholder: "Optional project slug (pick existing or type new)",
    }),
    {
      onDirty: () => {
        ov.projectDirty = true;
      },
    },
  );
  ov.repoInput = bindRepoInput(ov, ov.repo);
  ov.promptInput = bindField(
    ov,
    "prompt",
    InputState.new({ placeholder: "Optional initial prompt (blank = standby ready for chat)..." }),
  );
  return ov;
}

function renderLoadTeamBody(ov, t, {
  preset,
  profilesBySlug,
  teamOverrides,
  selectedMode,
  teamMachines,
  selectedMachine,
  connectedMachines,
  configRepos,
  defaultRepoFallback,
  projects,
  effectiveProject,
  orderedBeads,
  selectedBead,
}) {
  return v_flex()
    .gap(6)
    .when(Boolean(preset), (inner) =>
      inner.child(renderTeamRosterCard(t, preset, profilesBySlug, teamOverrides, selectedMachine)),
    )
    .child(
      h_flex()
        .gap(16)
        .child(
          v_flex()
            .gap(4)
            .child(fieldLabel(t, "MODE", { size: 11 }))
            .child(
              h_flex()
                .gap(6)
                .children(
                  LAUNCH_MODES.map((opt) => {
                    const active = selectedMode === opt.id;
                    return div()
                      .id(`ov-team-mode-${opt.id}`)
                      .px(9)
                      .py(4)
                      .rounded(6)
                      .border_1()
                      .border_color(active ? t.accent : t.border)
                      .bg(active ? t.selected : t.surface)
                      .text_size(11.5)
                      .tooltip(opt.tip)
                      .cursor_pointer()
                      .on_click((_e, evCx) => {
                        ov.teamMode = opt.id;
                        evCx.notify();
                      })
                      .child(opt.label);
                  }),
                ),
            )
            .child(
              div()
                .text_size(10)
                .text_color(t.dim)
                .child(
                  selectedMode === "team"
                    ? "All persistent agents"
                    : selectedMode === "lead"
                      ? "Lead only"
                      : "Bead fanout",
                ),
            ),
        )
        .child(
          v_flex()
            .gap(4)
            .child(fieldLabel(t, "MACHINE", { size: 11 }))
            .child(
              renderMachinePicker(t, "ov-team-machine", teamMachines, selectedMachine, connectedMachines, (m, evCx) => {
                ov.machine = m;
                ov.machineDirty = true;
                if (!ov.repoDirty) {
                  const nextRepo =
                    configRepos?.[m] ||
                    (preset?.default_machine === m ? preset?.repo : "") ||
                    defaultRepoFallback;
                  if (nextRepo) scheduleOverlayRepoSync(ov, evCx, nextRepo);
                }
                evCx.notify();
              }, {
                open: ov.machineMenuOpen,
                onOpenChange: (next, evCx) => {
                  ov.machineMenuOpen = Boolean(next);
                  evCx.notify();
                },
                searchState: ov.machineSearch,
              }),
            ),
        ),
    )
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "TEAM NAME (OPTIONAL)", { size: 11 }))
        .child(
          inputBox(t, "ov-team-title-wrap", ov.teamTitleInput, {
            height: 30,
            px: 10,
            rounded: 7,
            textSize: 12,
          }),
        ),
    )
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "PROJECT (OPTIONAL)", { size: 11 }))
        .child(
          h_flex()
            .gap(6)
            .items_center()
            .child(
              v_flex()
                .flex_1()
                .min_w(0)
                .child(
                  inputBox(t, "ov-team-project-wrap", ov.projectInput, {
                    height: 30,
                    px: 10,
                    rounded: 7,
                    textSize: 12,
                  }),
                ),
            )
            .when(projects.length > 0, (inner) =>
              inner.child(
                renderDropdown(t, {
                  id: "ov-team-project-dropdown",
                  open: Boolean(ov.projectMenuOpen),
                  onOpenChange: (next, evCx) => {
                    ov.projectMenuOpen = Boolean(next);
                    evCx.notify();
                  },
                  triggerLabel: "Pick",
                  width: 220,
                  tooltip: "Choose an existing project slug or clear project",
                  searchState: ov.projectSearch,
                  items: [
                    {
                      value: "",
                      label: "(none)",
                      tooltip: "Clear project slug to launch without a project",
                      active: !effectiveProject,
                      onSelect: (evCx) => {
                        setField(ov, "project", ov.projectInput, "");
                        ov.projectDirty = true;
                        evCx.notify();
                      },
                    },
                    ...projects.map((proj) => ({
                      value: proj,
                      label: proj,
                      tooltip: `Set launch project to ${proj}`,
                      active: effectiveProject === proj,
                      onSelect: (evCx) => {
                        setField(ov, "project", ov.projectInput, proj);
                        ov.projectDirty = true;
                        evCx.notify();
                      },
                    })),
                  ],
                }),
              ),
            ),
        ),
    )
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "WORKSPACE / REPO", { size: 11 }))
        .child(
          renderPathInput(t, {
            id: "ov-team-repo",
            inputEl: inputBox(t, "ov-team-repo-wrap", ov.repoInput, { height: 30, px: 10, rounded: 7, textSize: 12 }),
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
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "INITIAL PROMPT (OPTIONAL)", { size: 11 }))
        .child(inputBox(t, "ov-team-prompt-wrap", ov.promptInput, { height: 30, px: 10, rounded: 7, textSize: 12 })),
    )
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "PERMISSIONS / SANDBOX", { size: 11 }))
        .child(
          checkboxRow(
            t,
            "ov-team-bypass-checkbox",
            ov.bypassPermissions,
            "Bypass permissions / sandbox (override all team members)",
            (_e, evCx) => {
              ov.bypassPermissions = !ov.bypassPermissions;
              evCx.notify();
            },
            {
              boxId: "ov-team-bypass-box",
              hintId: "ov-team-bypass-hint",
              hint: ov.bypassPermissions
                ? "Override active -- launches all spawned team members with bypass enabled"
                : "Off by default -- follows each agent's saved config",
              tooltip: "Toggle permission/sandbox bypass override for all team members",
            },
          ),
        ),
    )
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "TARGET BEAD (OPTIONAL)", { size: 11 }))
        .child(
          renderBeadPicker(
            t,
            "ov-team-bead",
            orderedBeads,
            selectedBead,
            (bid, evCx) => {
              ov.bead = bid;
              evCx.notify();
            },
            {
              noneLabel: "None (ad-hoc -- team creates & tracks beads)",
              noneSublabel: "Standby / mission mode",
              searchState: ov.beadSearch,
            },
          ),
        ),
    );
}

function submitLoadTeamLaunch(view, evCx, ov, {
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

function renderLoadTeamFooter(view, ov, t, {
  ovId,
  selectedSlug,
  preset,
  selectedBead,
  selectedMachine,
  selectedMode,
  effectiveProject,
  effectiveTeamTitle,
  canLaunch,
  offlineReasons,
  preflight,
}) {
  const preflightBox = preflightNotice(t, "ov-team-preflight", preflight.blockers, preflight.warnings);
  const footerButtons = h_flex()
    .flex_none()
    .gap(8)
    .items_center()
    .child(
      btn(t, "ov-team-manage-studio", "Manage Teams in Studio", {
        px: 9,
        py: 4,
        textSize: 11,
        tooltip: "Open Agents & Teams Studio to edit team presets",
        onClick: () => {
          setShared(SHARED_KEYS.VIEW, "agents");
          setShared(SHARED_KEYS.STUDIO_TAB, "teams");
          run("layout.select", { stack: "team-stage", child: "panel-stage" });
          if (ovId) closeOverlay(ovId);
        },
      }),
    )
    .child(div().flex_1())
    .child(
      btn(t, "ov-team-cancel", "Cancel", {
        px: 9,
        py: 4,
        textSize: 11,
        tooltip: "Close dialog without launching team",
        onClick: () => ovId && closeOverlay(ovId),
      }),
    )
    .child(
      btn(t, "ov-team-launch", ov.busy ? "Launching..." : "Launch Team", {
        primary: true,
        disabled: !canLaunch,
        icon: ov.busy ? "spinner" : null,
        px: 9,
        py: 4,
        textSize: 11,
        tooltip: [...offlineReasons, ...preflight.blockers].join("; ") || "Launch selected team preset on target machine",
        onClick: (_e, evCx) =>
          submitLoadTeamLaunch(view, evCx, ov, {
            selectedSlug,
            selectedBead,
            selectedMachine,
            selectedMode,
            effectiveProject,
            effectiveTeamTitle,
            preset,
          }),
      }),
    );

  const stepBox = renderLaunchStepProgress(t, ov, "ov-team");
  return v_flex()
    .flex_none()
    .gap(8)
    .when(Boolean(stepBox), (el) => el.child(stepBox))
    .when(Boolean(preflightBox), (el) => el.child(preflightBox))
    .child(footerButtons);
}

function syncLoadTeamPresetSelection(ov, cx, preset, state) {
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

export function renderLoadTeamOverlay(view, cx, t, state, ov) {
  const teams = state.teams || [];
  const profiles = state.agentProfiles || [];
  const profilesBySlug = indexBy(profiles, (p) => p.slug);

  const openBeads = (state.beads || []).filter((b) => b.status !== "closed");
  const selectedSlug = ov.team || teams[0]?.slug || "";
  const preset = teams.find((x) => x.slug === selectedSlug) || null;
  syncLoadTeamPresetSelection(ov, cx, preset, state);
  const rawProject = ov.projectDirty
    ? ov.project
    : (ov._projectHydrator?.isPending() ? (preset?.project || "") : (ov.project || preset?.project || ""));
  const effectiveProject = String(rawProject || "").trim();
  const rawTeamTitle = ov.teamTitleDirty
    ? ov.teamTitle
    : (ov._teamTitleHydrator?.isPending()
        ? (preset?.name || preset?.slug || "")
        : (ov.teamTitle || preset?.name || preset?.slug || ""));
  const effectiveTeamTitle = String(rawTeamTitle || "").trim();
  const projects = collectProjects(state, terminals() || []);
  const orderedBeads = effectiveProject
    ? [
        ...openBeads.filter((b) => beadMatchesProject(b, effectiveProject)),
        ...openBeads.filter((b) => !beadMatchesProject(b, effectiveProject)),
      ]
    : openBeads;
  const teamMachines = collectMachineChoices(state, [ov.machine, preset?.default_machine, props()?.machine]);
  const selectedBead = ov.bead || "";
  const selectedMachine =
    ov.machine || preset?.default_machine || props()?.machine || state.config?.default_machine || teamMachines[0] || "local";
  if (!preset) {
    syncOverlayDefaultRepo(ov, cx, state, selectedMachine);
  }
  const selectedMode = ov.teamMode || preset?.launch_mode || "lead";
  const allOverrides = shared(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES) || {};
  const teamOverrides = selectedSlug ? (allOverrides[selectedSlug] || {}) : {};
  const overrideMachines = [];
  if (preset) {
    const members = Array.isArray(preset.members) ? preset.members : [];
    const leadSlug = resolveTeamLeadSlug(preset);
    const activeMembers =
      selectedMode === "fanout"
        ? (members.some((m) => m.auto_spawn) ? members.filter((m) => m.auto_spawn) : members)
        : (selectedMode === "team"
            ? members
            : members.filter((m) => m?.agent === leadSlug));
    for (const m of activeMembers) {
      const ovM = String(teamOverrides?.[m?.agent]?.machine || "").trim();
      if (ovM && ovM !== "default") overrideMachines.push(ovM);
    }
  }
  const connectedMachines = machines();
  const offlineReasons = getLaunchOfflineReasons(
    state,
    selectedBead,
    selectedMachine,
    connectedMachines,
    overrideMachines,
  );
  probeOverlayRepo(cx, ov, String(ov.repo || "").trim(), selectedMachine);

  const preflight = getLaunchPreflightChecks(state, {
    machine: selectedMachine,
    repo: ov.repo,
    project: effectiveProject,
    teamTitle: effectiveTeamTitle,
    mode: selectedMode,
    preset,
    agentSlug: "",
    profilesBySlug,
    memberOverrides: teamOverrides,
    beadId: selectedBead,
    prompt: ov.prompt,
    repoProbeKey: ov.repoProbeKey,
    repoProbeStatus: ov.repoProbeStatus,
    repoProbeMsg: ov.repoProbeMsg,
  });

  const canLaunch = Boolean(
    selectedSlug &&
    !ov.busy &&
    offlineReasons.length === 0 &&
    preflight.blockers.length === 0,
  );
  const warnBanner = overlayOfflineWarning(t, "ov-team-offline", offlineReasons);
  const ovId = props()?.overlay;
  const persistentFailures = (state.launchFailures || []).filter((f) => f && f.team === selectedSlug);
  const feedbackEl = renderLaunchOverlayFeedback(view, t, ov, state, {
    idPrefix: "ov-team", persistentFailures,
    canRetry: !ov.busy && offlineReasons.length === 0 && preflight.blockers.length === 0,
    overlayId: ovId, showLaunchStep: false,
  });

  const pinnedTop = v_flex()
    .id("ov-team-pinned-top")
    .flex_none()
    .gap(6)
    .when(Boolean(warnBanner), (el) => el.child(warnBanner))
    .child(renderTeamPresetList(ov, t, teams, selectedSlug));

  const body = v_flex()
    .id("ov-team-body")
    .flex_1()
    .min_h(0)
    .gap(6)
    .overflow_y_scrollbar()
    .child(
      renderLoadTeamBody(ov, t, {
        preset,
        profilesBySlug,
        teamOverrides,
        selectedMode,
        teamMachines,
        selectedMachine,
        connectedMachines,
        configRepos: state.config?.repos || {},
        defaultRepoFallback: state.config?.default_repo || "",
        projects,
        effectiveProject,
        orderedBeads,
        selectedBead,
      }),
    )
    .when(Boolean(feedbackEl), (el) => el.child(feedbackEl));

  const content = v_flex()
    .flex_1()
    .min_h(0)
    .gap(8)
    .child(pinnedTop)
    .child(body);

  const footer = renderLoadTeamFooter(view, ov, t, {
    ovId,
    selectedSlug,
    preset,
    selectedBead,
    selectedMachine,
    selectedMode,
    effectiveProject,
    effectiveTeamTitle,
    canLaunch,
    offlineReasons,
    preflight,
  });

  return overlayShell(view, t, "Load Team Preset", content, footer);
}
