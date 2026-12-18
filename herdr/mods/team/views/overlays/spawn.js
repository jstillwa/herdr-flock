// Spawn Agent Worker overlay.

import { div } from "gpui-kit";
import { v_flex, h_flex, InputState } from "gpui-base";
import { machines, closeOverlay, props, shared } from "herdr";
import { SHARED_KEYS, SENTINELS } from "../../constants.js";
import { btn, checkboxRow, bindField, inputBox, setField } from "../ui.js";
import { createPathBrowseState, renderPathInput } from "../path_picker.js";
import {
  applySpaceSelection,
  buildSpacePickerProps,
  evaluateOverlaySpaceBinding,
  initSpaceBindingState,
  spaceBindingArgs,
} from "../space_picker.js";
import {
  formatModelWithThinking,
  indexBy,
  beadMatchesProject,
  formatGroupLabel,
  collectMachineChoices,
} from "../helpers.js";
import { createDropdownSearchState, groupProfilesByFolder } from "../dropdown.js";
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
  preflightNotice,
  filterProfilesBySearchAndFolder,
  renderProfileFilterBar,
  renderMachinePicker,
  renderBeadPicker,
  runLaunchAndFocus,
  renderLaunchStepProgress,
  renderLaunchOverlayFeedback,
} from "./shell.js";

export function initSpawnOverlayState(p, cx, view) {
  const initMachine = p.machine || view?.client?.config?.default_machine || "local";
  const defaultRepo = p.repo ?? resolveDefaultRepoForMachine({ config: view?.client?.config }, initMachine);
  const ov = {
    kind: "spawn-agent",
    agent: p.agentSlug || "",
    bead: p.beadId ?? "",
    machine: p.machine || "",
    leadAddr: p.leadAddr || "",
    parentAddr: p.parentAddr || "",
    project: p.project || "",
    repo: defaultRepo,
    repoDirty: Boolean(p.repo),
    repoProbeSeq: 0,
    repoProbeKey: "",
    repoProbeStatus: "unknown",
    repoProbeMsg: "",
    repoBrowse: createPathBrowseState(),
    prompt: "",
    asLead: Boolean(p.asLead),
    bypassPermissions: false,
    busy: false,
    error: "",
    agentFilterVal: "",
    folderFilter: SENTINELS.ALL,
    folderFilterOpen: false,
    machineMenuOpen: false,
  };
  initSpaceBindingState(ov, p, view, cx);
  ov.agentFilterSearch = createDropdownSearchState({
    target: ov,
    key: "agentFilterVal",
    placeholder: "Search agent profiles...",
  });
  ov.agentFilterInput = ov.agentFilterSearch.input;
  ov.folderFilterSearch = createDropdownSearchState({ placeholder: "Search folders..." });
  ov.machineSearch = createDropdownSearchState({ placeholder: "Search machines..." });
  ov.beadSearch = createDropdownSearchState({ placeholder: "Search beads..." });
  ov.repoInput = bindRepoInput(ov, ov.repo);
  ov.promptInput = bindField(
    ov,
    "prompt",
    InputState.new({ placeholder: "Optional initial prompt (blank = standby ready for chat)..." }),
  );
  return ov;
}

function renderSpawnContextBadges(ov, t, hasProject, effectiveProject) {
  return h_flex()
    .id("ov-spawn-context-badges")
    .flex_none()
    .flex_wrap()
    .gap(6)
    .when(Boolean(ov.leadAddr), (inner) =>
      inner.child(
        h_flex()
          .id("ov-spawn-lead-badge")
          .px(8)
          .py(4)
          .items_center()
          .rounded(6)
          .bg(t.accent + "1C")
          .border_1()
          .border_color(t.accent + "50")
          .text_size(11)
          .font_semibold()
          .text_color(t.accent)
          .child(`Under Lead: ${ov.leadAddr}`),
      ),
    )
    .when(hasProject, (inner) =>
      inner.child(
        h_flex()
          .id("ov-spawn-project-badge")
          .px(8)
          .py(4)
          .items_center()
          .rounded(6)
          .bg(t.done + "1C")
          .border_1()
          .border_color(t.done + "50")
          .text_size(11)
          .font_semibold()
          .text_color(t.done)
          .child(`Project: ${effectiveProject}`),
      ),
    );
}

function renderSpawnProfilesSection(ov, t, listProfiles, filteredProfiles, groupedProfiles, selectedAgent) {
  const filterBar = renderProfileFilterBar(t, "ov-spawn", listProfiles, ov);
  if (ov.agentFilterSearch) {
    ov.agentFilterSearch._onDropdownSubmit = (evCx) => {
      if (filteredProfiles.length > 0) {
        ov.agent = filteredProfiles[0].slug;
        evCx?.notify?.();
      }
    };
  }
  return v_flex()
    .gap(4)
    .child(div().text_size(11).font_semibold().text_color(t.dim).child("AGENT PROFILE"))
    .when(Boolean(filterBar), (el) => el.child(filterBar))
    .when(filteredProfiles.length === 0, (el) =>
      el.child(
        div()
          .p(10)
          .rounded(7)
          .bg(t.surface)
          .border_1()
          .border_color(t.border)
          .text_size(11.5)
          .text_color(t.dim)
          .child("No matches"),
      ),
    )
    .children(
      groupedProfiles.flatMap((grp, gIdx) => {
        const nodes = [];
        if (grp.label) {
          nodes.push(
            div()
              .id(`ov-spawn-folder-hdr-${gIdx}`)
              .pt(gIdx === 0 ? 2 : 6)
              .text_size(10)
              .font_semibold()
              .text_color(t.dim)
              .child(grp.label),
          );
        }
        for (const a of grp.items) {
          const active = selectedAgent === a.slug;
          const groups = Array.isArray(a.groups) ? a.groups : [];
          const title = a.display_name && a.display_name !== a.slug
            ? `${a.display_name} (${a.slug})`
            : a.slug;
          nodes.push(
            v_flex()
              .id(`ov-spawn-agent-${a.slug}`)
              .px(8)
              .py(6)
              .gap(3)
              .rounded(7)
              .border_1()
              .border_color(active ? t.accent : t.border)
              .bg(active ? t.selected : t.surface)
              .tooltip(`Select agent ${title}`)
              .cursor_pointer()
              .hover((s) => s.bg(t.hover))
              .on_click((_e, evCx) => {
                ov.agent = a.slug;
                evCx.notify();
              })
              .child(
                h_flex()
                  .gap(6)
                  .items_center()
                  .child(div().text_size(12).font_semibold().child(title))
                  .child(
                    div()
                      .px(5)
                      .py(1)
                      .rounded(4)
                      .bg(t.accent + "22")
                      .text_size(10)
                      .font_medium()
                      .text_color(t.accent)
                      .child(a.role || "Agent"),
                  )
                  .when(Boolean(a.bypass_permissions), (inner) =>
                    inner.child(
                      div()
                        .id(`ov-spawn-agent-${a.slug}-bypass`)
                        .px(5)
                        .py(1)
                        .rounded(4)
                        .bg(t.working + "22")
                        .text_size(9.5)
                        .font_semibold()
                        .text_color(t.working)
                        .child("bypass"),
                    ),
                  )
                  .child(div().flex_1())
                  .child(
                    div()
                      .text_size(10.5)
                      .text_color(t.muted)
                      .child([a.harness, formatModelWithThinking(a.model, a.thinking)].filter(Boolean).join(" / ")),
                  ),
              )
              .when(Boolean(a.description), (el) =>
                el.child(div().text_size(10.5).text_color(t.foreground).child(a.description)),
              )
              .when(Boolean(a.when_to_use), (el) =>
                el.child(div().text_size(10).text_color(t.muted).child(`When to use: ${a.when_to_use}`)),
              )
              .when(groups.length > 0, (el) =>
                el.child(
                  h_flex()
                    .flex_wrap()
                    .gap(4)
                    .children(
                      groups.map((g, grpIdx) =>
                        div()
                          .id(`ov-spawn-agent-${a.slug}-grp-${grpIdx}`)
                          .px(5)
                          .py(1)
                          .rounded(4)
                          .bg(t.background)
                          .border_1()
                          .border_color(t.border)
                          .text_size(9.5)
                          .text_color(t.muted)
                          .child(formatGroupLabel(g)),
                      ),
                    ),
                ),
              ),
          );
        }
        return nodes;
      }),
    );
}

function renderSpawnLaunchFields(ov, t, state, {
  machineChoices,
  selectedMachine,
  connectedMachines,
  orderedBeads,
  selectedBead,
  spacePicker,
}) {
  return v_flex()
    .gap(8)
    .child(
      h_flex()
        .gap(16)
        .child(
          v_flex()
            .gap(4)
            .child(div().text_size(11).font_semibold().text_color(t.dim).child("ROLE"))
            .child(
              h_flex()
                .gap(6)
                .children(
                  [
                    { isLead: false, label: "Worker" },
                    { isLead: true, label: "Lead" },
                  ].map((opt) => {
                    const active = Boolean(ov.asLead) === opt.isLead;
                    return div()
                      .id(`ov-spawn-role-${opt.isLead ? "lead" : "worker"}`)
                      .px(9)
                      .py(4)
                      .rounded(6)
                      .border_1()
                      .border_color(active ? t.accent : t.border)
                      .bg(active ? t.selected : t.surface)
                      .text_size(11.5)
                      .tooltip(opt.isLead ? "Launch as team Lead" : "Launch as Worker")
                      .cursor_pointer()
                      .hover((s) => s.bg(t.hover))
                      .on_click((_e, evCx) => {
                        ov.asLead = opt.isLead;
                        evCx.notify();
                      })
                      .child(opt.label);
                  }),
                ),
            ),
        )
        .child(
          v_flex()
            .gap(4)
            .child(div().text_size(11).font_semibold().text_color(t.dim).child("MACHINE"))
            .child(
              renderMachinePicker(t, "ov-spawn-machine", machineChoices, selectedMachine, connectedMachines, (m, evCx) => {
                ov.machine = m;
                if (!ov.repoDirty) {
                  const nextRepo = resolveDefaultRepoForMachine(state, m);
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
        .child(div().text_size(11).font_semibold().text_color(t.dim).child("WORKSPACE / REPO"))
        .child(
          renderPathInput(t, {
            id: "ov-spawn-repo",
            inputEl: inputBox(t, "ov-spawn-repo-wrap", ov.repoInput, { height: 30, px: 10, rounded: 7, textSize: 12 }),
            browseState: ov.repoBrowse,
            machine: selectedMachine,
            initialPath: ov.repo,
            mode: "folder",
            onSelect: (chosen) => {
              setField(ov, "repo", ov.repoInput, chosen);
              ov.repoDirty = true;
              ov.repoProbeKey = "";
            },
            spacePicker,
          }),
        ),
    )
    .child(
      v_flex()
        .gap(4)
        .child(div().text_size(11).font_semibold().text_color(t.dim).child("INITIAL PROMPT (OPTIONAL)"))
        .child(inputBox(t, "ov-spawn-prompt-wrap", ov.promptInput, { height: 30, px: 10, rounded: 7, textSize: 12 })),
    )
    .child(
      v_flex()
        .gap(4)
        .child(div().text_size(11).font_semibold().text_color(t.dim).child("PERMISSIONS / SANDBOX"))
        .child(
          checkboxRow(
            t,
            "ov-spawn-bypass-checkbox",
            ov.bypassPermissions,
            "Bypass permissions / sandbox (override for this launch)",
            (_e, evCx) => {
              ov.bypassPermissions = !ov.bypassPermissions;
              evCx.notify();
            },
            {
              boxId: "ov-spawn-bypass-box",
              hintId: "ov-spawn-bypass-hint",
              hint: ov.bypassPermissions
                ? "Override active -- launches this agent with bypass enabled"
                : "Off by default -- follows this agent's saved config",
              tooltip: "Toggle permission/sandbox bypass override for this launch",
            },
          ),
        ),
    )
    .child(
      v_flex()
        .gap(4)
        .child(div().text_size(11).font_semibold().text_color(t.dim).child("TARGET BEAD (OPTIONAL)"))
        .child(
          renderBeadPicker(
            t,
            "ov-spawn-bead",
            orderedBeads,
            selectedBead,
            (bid, evCx) => {
              ov.bead = bid;
              evCx.notify();
            },
            {
              noneLabel: "None (ad-hoc / standby)",
              noneSublabel: "Launch directly in repo without claiming a bead",
              showPriority: true,
              searchState: ov.beadSearch,
            },
          ),
        ),
    );
}

function evaluateSpawnSpaceBinding(view, ov, selectedMachine) {
  return evaluateOverlaySpaceBinding(view, ov, selectedMachine, {
    leadAddr: ov.asLead ? "" : (ov.leadAddr || ov.parentAddr),
  });
}

function buildSpawnCliArgs(view, ov, { selectedAgent, selectedBead, selectedMachine, effectiveProject }) {
  const args = ["spawn", selectedAgent];
  if (selectedBead) args.push(selectedBead);
  args.push("--on", selectedMachine);
  if (effectiveProject) args.push("--project", effectiveProject);
  if (ov.leadAddr) args.push("--lead", ov.leadAddr);
  if (ov.parentAddr) args.push("--parent", ov.parentAddr);
  const repo = (ov.repo || "").trim();
  if (repo) args.push("--repo", repo);
  const spaceArgs = spaceBindingArgs(evaluateSpawnSpaceBinding(view, ov, selectedMachine));
  args.push(...spaceArgs);
  // A space-bound standalone spawn pins `--lead human` so an ambient $HC_TERMINAL_ID never makes it a subordinate.
  if (spaceArgs.length > 0 && !ov.leadAddr && !ov.parentAddr && !ov.asLead) args.push("--lead", "human");
  if (ov.asLead) args.push("--as-lead");
  if (ov.bypassPermissions) args.push("--bypass-permissions");
  const prompt = (ov.prompt || "").trim();
  if (prompt) args.push("--task", prompt);
  args.push("--json");
  return args;
}

export function renderSpawnOverlay(view, cx, t, state, ov) {
  const ovId = props()?.overlay;
  const profiles = state.agentProfiles || [];
  const explicitProject = String(ov.project || "").trim();
  const sharedProject = shared(SHARED_KEYS.PROJECT) || SENTINELS.FILTER_ALL;
  const effectiveProject = explicitProject || (sharedProject !== SENTINELS.FILTER_ALL ? sharedProject : "");
  const hasProject = Boolean(effectiveProject);
  const hasLeadParent = Boolean(ov.leadAddr || ov.parentAddr);
  const openBeads = (state.beads || []).filter((b) => b.status !== "closed");
  const orderedBeads = hasProject
    ? [
        ...openBeads.filter((b) => beadMatchesProject(b, effectiveProject)),
        ...openBeads.filter((b) => !beadMatchesProject(b, effectiveProject)),
      ]
    : openBeads;
  const selectedAgent = ov.agent || profiles[0]?.slug || "coder";
  const machineChoices = collectMachineChoices(state, [ov.machine]);
  const selectedBead = ov.bead || "";
  const selectedMachine = ov.machine || state.config?.default_machine || machineChoices[0] || "local";
  syncOverlayDefaultRepo(ov, cx, state, selectedMachine);
  probeOverlayRepo(cx, ov, String(ov.repo || "").trim(), selectedMachine);
  const connectedMachines = machines();
  const offlineReasons = getLaunchOfflineReasons(state, selectedBead, selectedMachine, connectedMachines);
  const warnBanner = overlayOfflineWarning(t, "ov-spawn-offline", offlineReasons);

  const listProfiles = profiles.length
    ? profiles
    : [
        { slug: "coder", display_name: "coder", role: "Implementer", harness: "claude", model: "sonnet", groups: [] },
        { slug: "planner", display_name: "planner", role: "Lead", harness: "claude", model: "opus", groups: [] },
        { slug: "reviewer", display_name: "reviewer", role: "Reviewer", harness: "codex", model: "o3", groups: [] },
      ];
  const filteredProfiles = filterProfilesBySearchAndFolder(listProfiles, ov);
  const groupedProfiles = groupProfilesByFolder(filteredProfiles);
  const profilesBySlug = indexBy(listProfiles, (p) => p.slug);
  const preflight = getLaunchPreflightChecks(state, {
    machine: selectedMachine,
    repo: ov.repo,
    mode: ov.asLead ? "lead" : "worker",
    preset: null,
    agentSlug: selectedAgent,
    profilesBySlug,
    beadId: selectedBead,
    prompt: ov.prompt,
    repoProbeKey: ov.repoProbeKey,
    repoProbeStatus: ov.repoProbeStatus,
    repoProbeMsg: ov.repoProbeMsg,
  });
  const canSpawn = Boolean(
    selectedAgent && !ov.busy && offlineReasons.length === 0 && preflight.blockers.length === 0,
  );
  const preflightBox = preflightNotice(t, "ov-spawn-preflight", preflight.blockers, preflight.warnings);

  const body = v_flex()
    .id("ov-spawn-body")
    .flex_1()
    .min_h(0)
    .gap(8)
    .overflow_y_scrollbar()
    .when(Boolean(warnBanner), (el) => el.child(warnBanner))
    .when(hasLeadParent || hasProject, (el) => el.child(renderSpawnContextBadges(ov, t, hasProject, effectiveProject)))
    .child(renderSpawnProfilesSection(ov, t, listProfiles, filteredProfiles, groupedProfiles, selectedAgent))
    .child(
      renderSpawnLaunchFields(ov, t, state, {
        machineChoices,
        selectedMachine,
        connectedMachines,
        orderedBeads,
        selectedBead,
        spacePicker: buildSpacePickerProps(ov, {
          selectedMachine,
          connectedMachines,
          binding: evaluateSpawnSpaceBinding(view, ov, selectedMachine),
          onSelectSpace: (entry, evCx) => applySpaceSelection(ov, entry, evCx),
        }),
      }),
    )
    .when(
      Boolean(
        ov.launchFailure ||
        ov.error ||
        (state.launchFailures || []).some(
          (f) => f && !f.team && f.agent === selectedAgent && (!selectedBead || f.beadId === selectedBead),
        ),
      ),
      (el) =>
        el.child(
          renderLaunchOverlayFeedback(view, t, ov, state, {
            idPrefix: "ov-spawn",
            persistentFailures: (state.launchFailures || []).filter(
              (f) => f && !f.team && f.agent === selectedAgent && (!selectedBead || f.beadId === selectedBead),
            ),
            canRetry: !ov.busy && offlineReasons.length === 0 && preflight.blockers.length === 0,
            overlayId: ovId,
            showLaunchStep: false,
          }),
        ),
    );

  const footerButtons = h_flex()
    .flex_none()
    .justify_end()
    .gap(8)
    .child(
      btn(t, "ov-spawn-cancel", "Cancel", {
        px: 9,
        py: 4,
        textSize: 11,
        tooltip: "Close dialog without spawning",
        onClick: () => ovId && closeOverlay(ovId),
      }),
    )
    .child(
      btn(t, "ov-spawn-submit", ov.busy ? "Spawning..." : "Spawn agent", {
        primary: true,
        disabled: !canSpawn,
        icon: ov.busy ? "spinner" : null,
        px: 9,
        py: 4,
        textSize: 11,
        tooltip: [...offlineReasons, ...preflight.blockers].join("; ") || "Spawn worker terminal on selected machine",
        onClick: (_e, evCx) => {
          const args = buildSpawnCliArgs(view, ov, { selectedAgent, selectedBead, selectedMachine, effectiveProject });
          runLaunchAndFocus(view, evCx, ov, args, { fallbackError: "Spawn failed" });
        },
      }),
    );

  const stepBox = renderLaunchStepProgress(t, ov, "ov-spawn");
  const footer = v_flex()
    .flex_none()
    .gap(8)
    .when(Boolean(stepBox), (el) => el.child(stepBox))
    .when(Boolean(preflightBox), (el) => el.child(preflightBox))
    .child(footerButtons);

  return overlayShell(view, t, "Spawn Agent Worker", body, footer);
}
