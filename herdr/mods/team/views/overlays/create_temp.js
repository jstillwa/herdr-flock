// Create Temp Agent overlay.

import { div } from "gpui-kit";
import { v_flex, h_flex, InputState, Editor } from "gpui-base";
import { checking, machines, closeOverlay, notify, props, shared } from "herdr";
import { SHARED_KEYS, SENTINELS } from "../../constants.js";
import { btn, pill, bindField, fieldLabel, inputBox, setField } from "../ui.js";
import { createDropdownSearchState } from "../dropdown.js";
import { createPathBrowseState, renderPathInput } from "../path_picker.js";
import {
  applySpaceSelection,
  buildSpacePickerProps,
  evaluateOverlaySpaceBinding,
  initSpaceBindingState,
  spaceBindingArgs,
} from "../space_picker.js";
import { ensureHarnessModelsLoaded } from "../model_picker.js";
import {
  initAgentEditorState,
  loadAgentIntoEditor,
  renderAgentFormFields,
  switchAgentEditorMode,
  buildProfileDataFromEditor,
} from "../agent_editor.js";
import {
  beadMatchesProject,
  collectMachineChoices,
} from "../helpers.js";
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
  renderMachinePicker,
  renderBeadPicker,
  runLaunchAndFocus,
  renderLaunchStepProgress,
  renderLaunchOverlayFeedback,
} from "./shell.js";

const TEMP_SLUG_RE = /^[a-z0-9-]{1,32}$/;

function deriveTempSlug(ed) {
  const rawSlug = String(ed?.slugVal || "").trim();
  if (rawSlug) return rawSlug;
  const rawBase = String(ed?.displayNameVal || "").trim() || String(ed?.roleVal || "").trim();
  const cleaned = rawBase
    .toLowerCase()
    .replace(/[^a-z0-9-]+/g, "-")
    .replace(/-+/g, "-")
    .replace(/^-+|-+$/g, "");
  if (!cleaned) return "temp-worker";
  const prefixed = cleaned.startsWith("temp-") ? cleaned : `temp-${cleaned}`;
  const trimmed = prefixed.slice(0, 32).replace(/-+$/g, "");
  return trimmed || "temp-worker";
}

export function initCreateTempOverlayState(p, cx, view) {
  const defaultMachine = p.machine || view?.client?.config?.default_machine || "local";
  const defaultRepo = p.repo ?? resolveDefaultRepoForMachine({ config: view?.client?.config }, defaultMachine);
  const ov = {
    kind: "create-temp",
    bead: p.beadId ?? "",
    machine: p.machine || "",
    machineDirty: false,
    leadAddr: p.leadAddr || "",
    parentAddr: p.parentAddr || "",
    project: p.project || "",
    leadTarget: p.leadTarget || null,
    repo: defaultRepo,
    repoDirty: Boolean(p.repo),
    repoProbeSeq: 0,
    repoProbeKey: "",
    repoProbeStatus: "unknown",
    repoProbeMsg: "",
    repoBrowse: createPathBrowseState(),
    task: "",
    noWorktree: false,
    machineMenuOpen: false,
    beadPickerOpen: false,
    busy: false,
    error: "",
  };
  initSpaceBindingState(ov, p, view, cx);
  ov.machineSearch = createDropdownSearchState({ placeholder: "Search machines..." });
  ov.beadSearch = createDropdownSearchState({ placeholder: "Search beads..." });
  ov.repoInput = bindRepoInput(ov, ov.repo);
  ov.taskInput = bindField(
    ov,
    "task",
    InputState.new({ placeholder: "Optional initial task / prompt (blank = standby ready for chat)..." }),
  );
  initAgentEditorState(ov, "ov-temp", { defaultMachine });
  loadAgentIntoEditor(
    ov,
    {
      slug: "",
      name: "",
      display_name: "",
      harness: "claude",
      model: "sonnet",
      thinking: "",
      role: "Temp",
      default_machine: defaultMachine,
      keep_worktree: "on_dirty",
      max_hops: 20,
      bypass_permissions: false,
      groups: ["read", "edit", "command"],
      extra_args: [],
      description: "",
      when_to_use: "",
      role_definition: "",
      body: "",
      custom_instructions: "",
    },
    true,
    { defaultMachine },
  );
  view?.handle?.focus?.();
  return ov;
}

// Machine switches (picker or Spaces dropdown) also refresh the agent editor's model catalog.
function applyTempMachine(view, ov, state, m, evCx, { syncRepo = true } = {}) {
  ov.machine = m;
  ov.machineDirty = true;
  if (ov.agentEd) {
    ov.agentEd.defaultMachine = m;
    ensureHarnessModelsLoaded(view, ov.agentEd.modelPicker, evCx, ov.agentEd.harness, m);
  }
  if (syncRepo && !ov.repoDirty) {
    const nextRepo = resolveDefaultRepoForMachine(state, m);
    if (nextRepo) scheduleOverlayRepoSync(ov, evCx, nextRepo);
  }
  evCx?.notify?.();
}

function evaluateTempSpaceBinding(view, ov, selectedMachine, leadAddr) {
  return evaluateOverlaySpaceBinding(view, ov, selectedMachine, { leadAddr });
}

function renderLaunchCard(view, ov, t, state, {
  machineChoices,
  selectedMachine,
  connectedMachines,
  selectedBead,
  selectedBeadObj,
  projectBeads,
  spacePicker,
}) {
  return v_flex()
    .id("ov-create-temp-launch-card")
    .flex_none()
    .p(10)
    .gap(8)
    .rounded(8)
    .border_1()
    .border_color(t.border)
    .bg(t.surface)
    .child(div().text_size(11).font_semibold().text_color(t.foreground).child("Launch Target"))
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "MACHINE"))
        .child(
          renderMachinePicker(
            t,
            "ov-create-temp-machine",
            machineChoices,
            selectedMachine,
            connectedMachines,
            (m, evCx) => applyTempMachine(view, ov, state, m, evCx),
            {
              px: 8,
              py: 4,
              rounded: 5,
              textSize: 11,
              gap: 5,
              inactiveBg: t.background,
              open: ov.machineMenuOpen,
              onOpenChange: (next, evCx) => {
                ov.machineMenuOpen = Boolean(next);
                evCx.notify();
              },
              searchState: ov.machineSearch,
            },
          ),
        ),
    )
    .child(
      v_flex()
        .gap(3)
        .child(fieldLabel(t, "WORKSPACE / REPO"))
        .child(
          renderPathInput(t, {
            id: "ov-temp-repo",
            inputEl: inputBox(t, "ov-repo-input", ov.repoInput, { height: 30, px: 8, rounded: 6, textSize: 11.5 }),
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
        .child(fieldLabel(t, "WORKTREE"))
        .child(
          h_flex()
            .flex_wrap()
            .gap(5)
            .child(
              pill(t, "ov-create-temp-wt-isolated", "Isolated worktree", !ov.noWorktree, (_e, evCx) => {
                ov.noWorktree = false;
                evCx.notify();
              }, { tooltip: "Create an isolated git worktree for this temp agent" }),
            )
            .child(
              pill(t, "ov-create-temp-wt-direct", "Direct in repo (--no-worktree)", Boolean(ov.noWorktree), (_e, evCx) => {
                ov.noWorktree = true;
                evCx.notify();
              }, { tooltip: "Run directly in the workspace repo without a worktree" }),
            ),
        ),
    )
    .child(
      v_flex()
        .gap(4)
        .child(
          h_flex()
            .id("ov-create-temp-bead-toggle")
            .px(8)
            .py(5)
            .gap(6)
            .items_center()
            .rounded(6)
            .border_1()
            .border_color(t.border)
            .bg(t.background)
            .tooltip(ov.beadPickerOpen ? "Hide bead picker" : "Choose optional target bead")
            .cursor_pointer()
            .hover((s) => s.bg(t.hover))
            .on_click((_e, evCx) => {
              ov.beadPickerOpen = !ov.beadPickerOpen;
              if (ov.beadPickerOpen && projectBeads.length > 8) {
                ov.beadSearch?.input?.focus?.();
              }
              evCx.notify();
            })
            .child(fieldLabel(t, "TARGET BEAD (OPTIONAL)"))
            .child(
              div()
                .flex_1()
                .min_w(0)
                .truncate()
                .text_size(11)
                .text_color(selectedBead ? t.accent : t.muted)
                .child(
                  selectedBead
                    ? `${selectedBead}${selectedBeadObj?.title ? ` - ${selectedBeadObj.title}` : ""}`
                    : "None (ad-hoc)",
                ),
            )
            .child(div().text_size(10.5).text_color(t.dim).child(ov.beadPickerOpen ? "Hide" : "Choose")),
        )
        .when(Boolean(ov.beadPickerOpen), (el) =>
          el.child(
            v_flex()
              .id("ov-create-temp-bead-list")
              .child(
                renderBeadPicker(
                  t,
                  "ov-create-temp-bead",
                  projectBeads,
                  selectedBead,
                  (bid, evCx) => {
                    ov.bead = bid;
                    evCx.notify();
                  },
                  {
                    noneLabel: "None (ad-hoc)",
                    noneSublabel: "Launch directly without claiming a bead",
                    px: 8,
                    py: 4,
                    rounded: 5,
                    textSize: 11,
                    gap: 3,
                    inactiveBg: t.background,
                    showPriority: true,
                    searchState: ov.beadSearch,
                  },
                ),
              ),
          ),
        ),
    )
    .child(
      v_flex()
        .gap(3)
        .child(fieldLabel(t, "INITIAL TASK / PROMPT (OPTIONAL)"))
        .child(inputBox(t, "ov-task-input", ov.taskInput, { height: 30, px: 8, rounded: 6, textSize: 11.5 })),
    );
}

function renderCreateTempSubheader(view, ov, ed, t, { leadAddr, leadDisplayName, leadTarget, hasProject, effectiveProject }) {
  const modeTab = (id, key, label) => {
    const active = ed?.mode === key;
    return div()
      .id(id)
      .px(9)
      .py(3)
      .rounded(5)
      .text_size(11)
      .font_medium()
      .tooltip(`Switch to ${label} editor`)
      .cursor_pointer()
      .when(active, (el) => el.bg(t.selected).text_color(t.foreground))
      .when(!active, (el) => el.text_color(t.muted).hover((s) => s.text_color(t.foreground)))
      .on_click((_e, evCx) => {
        if (!ed || ov.busy) return;
        switchAgentEditorMode(view, evCx, ed, key, {
          fallbackSlug: deriveTempSlug(ed),
          onError: (msg) => {
            ov.error = msg;
          },
          onSwitched: () => {
            ov.error = "";
          },
        });
      })
      .child(label);
  };

  return h_flex()
    .id("ov-create-temp-subheader")
    .flex_none()
    .gap(8)
    .items_center()
    .justify_between()
    .child(
      h_flex()
        .id("ov-create-temp-context")
        .flex_1()
        .min_w(0)
        .flex_wrap()
        .gap(6)
        .items_center()
        .when(Boolean(leadAddr || leadTarget.displayName), (el) =>
          el.child(
            h_flex()
              .id("ov-create-temp-lead-badge")
              .px(8)
              .py(3)
              .items_center()
              .rounded(6)
              .bg(t.accent + "1C")
              .border_1()
              .border_color(t.accent + "50")
              .text_size(11)
              .font_semibold()
              .text_color(t.accent)
              .child(leadAddr ? `Under Lead: ${leadDisplayName} (${leadAddr})` : `Under Lead: ${leadDisplayName}`),
          ),
        )
        .when(hasProject, (el) =>
          el.child(
            h_flex()
              .id("ov-create-temp-project-badge")
              .px(8)
              .py(3)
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
        ),
    )
    .child(
      h_flex()
        .id("ov-temp-ed-mode-switch")
        .flex_none()
        .p(2)
        .gap(2)
        .rounded(7)
        .bg(t.background)
        .border_1()
        .border_color(t.border)
        .child(modeTab("ov-temp-ed-mode-form", "form", "Form"))
        .child(modeTab("ov-temp-ed-mode-raw", "raw", "Raw Markdown")),
    );
}

function submitCreateTemp(view, evCx, ov, ed, opts) {
  const {
    ovId,
    selectedBead,
    selectedMachine,
    leadAddr,
    parentAddr,
    leadDisplayName,
    effectiveProject,
  } = opts;
  ov.error = "";
  ed.error = "";

  const isRaw = ed.mode === "raw";
  let rawMarkdown = "";
  let formData = null;
  if (isRaw) {
    rawMarkdown = (ed.rawEditorSynced && ed.rawEditor) ? ed.rawEditor.value() : ed.rawMarkdownVal;
  } else {
    const resolvedSlug = deriveTempSlug(ed);
    if (!TEMP_SLUG_RE.test(resolvedSlug)) {
      ov.error = "Slug must match ^[a-z0-9-]{1,32}$ (lowercase letters, numbers, dashes)";
      evCx.notify();
      return;
    }
    if (!(ed.modelVal || "").trim()) {
      ov.error = "Model is required";
      evCx.notify();
      return;
    }
    if (!(ed.roleVal || "").trim()) {
      ov.error = "Role is required";
      evCx.notify();
      return;
    }
    const hopsRaw = (ed.maxHopsVal || "20").trim();
    if (!/^\d+$/.test(hopsRaw)) {
      ov.error = "Max Hops must be a non-negative integer";
      evCx.notify();
      return;
    }
    formData = buildProfileDataFromEditor({ ...ed, isNew: true, slugVal: resolvedSlug });
  }

  runLaunchAndFocus(
    view,
    evCx,
    ov,
    async (_asyncCx, sleepOpts) => {
      const conv = await view.client.convertAgentProfile(
        isRaw
          ? { mode: "from_markdown", markdown: rawMarkdown }
          : { mode: "to_markdown", data: formData },
        sleepOpts,
      );
      const profile = conv?.profile || (isRaw ? null : formData);
      const canonicalMarkdown = String(conv?.markdown || (isRaw ? rawMarkdown : ""));
      if (!profile?.slug || !canonicalMarkdown.trim()) {
        throw new Error("Hub /agents/convert returned an invalid agent profile");
      }
      const repo = String(ov.repo || "").trim();
      const task = String(ov.task || "").trim();
      const spaceArgs = spaceBindingArgs(evaluateTempSpaceBinding(view, ov, selectedMachine, leadAddr));
      // A space-bound standalone temp pins `--lead human` so an ambient $HC_TERMINAL_ID never makes it a subordinate.
      const standaloneSpaceArgs = spaceArgs.length > 0 && !leadAddr && !parentAddr && !ov.asLead ? ["--lead", "human"] : [];
      const args = [
        "spawn",
        profile.slug,
        ...(selectedBead ? [selectedBead] : []),
        "--profile-markdown",
        canonicalMarkdown,
        "--on",
        selectedMachine,
        "--repo",
        repo,
        ...(leadAddr ? ["--lead", leadAddr] : []),
        ...(parentAddr ? ["--parent", parentAddr] : []),
        ...(effectiveProject ? ["--project", effectiveProject] : []),
        ...(task ? ["--task", task] : []),
        ...(ov.noWorktree ? ["--no-worktree"] : []),
        ...spaceArgs,
        ...standaloneSpaceArgs,
        ...(profile.bypass_permissions ? ["--bypass-permissions"] : []),
        "--json",
      ];
      return { args, meta: { profile } };
    },
    {
      fallbackError: "Failed to spawn temp",
      spawnStepLabel: "Spawning temp agent...",
      fallbackToRoom: false,
      overlayId: ovId,
      onSuccess: (_res, _asyncCx, _sleepOpts, meta) => {
        const profile = meta?.profile;
        notify({
          title: `Spawned temp ${profile?.display_name || profile?.slug || "agent"}`,
          body: leadAddr ? `Under ${leadDisplayName}` : selectedMachine,
          level: "success",
        });
      },
    },
  );
}

function renderCreateTempFooter(view, t, ov, ed, opts) {
  const { ovId, canSpawn, disabledReason, selectedBead, selectedMachine, leadAddr, parentAddr, leadDisplayName, effectiveProject } = opts;
  const stepBox = renderLaunchStepProgress(t, ov, "ov-create-temp");
  const footerButtons = h_flex()
    .flex_none().justify_end().gap(8)
    .child(btn(t, "ov-create-temp-cancel", "Cancel", { px: 9, py: 4, textSize: 11, tooltip: "Close dialog without creating temp agent", onClick: () => ovId && closeOverlay(ovId) }))
    .child(
      btn(t, "ov-create-temp-submit", ov.busy ? "Spawning..." : "Spawn Temp", {
        primary: true, disabled: !canSpawn, icon: ov.busy ? "spinner" : null, px: 9, py: 4, textSize: 11,
        tooltip: disabledReason || "Spawn ephemeral temp worker with this agent definition",
        onClick: (_e, evCx) => {
          if (checking() || ov.busy || !canSpawn || !ed) return;
          submitCreateTemp(view, evCx, ov, ed, { ovId, selectedBead, selectedMachine, leadAddr, parentAddr, leadDisplayName, effectiveProject });
        },
      }),
    );
  return v_flex().flex_none().gap(8).when(Boolean(stepBox), (el) => el.child(stepBox)).child(footerButtons);
}

export function renderCreateTempOverlay(view, cx, t, state, ov) {
  const p = props() || {};
  const ovId = p.overlay;
  const ed = ov.agentEd;

  const leadTarget = ov.leadTarget || p.leadTarget || {};
  const leadAddr = String(ov.leadAddr || leadTarget.address || p.leadAddr || "").trim();
  const parentAddr = String(ov.parentAddr || leadAddr || p.parentAddr || "").trim();
  const leadDisplayName = String(leadTarget.displayName || leadAddr || "Lead").trim();

  const explicitProject = String(ov.project || leadTarget.project || p.project || "").trim();
  const sharedProject = shared(SHARED_KEYS.PROJECT) || SENTINELS.FILTER_ALL;
  const effectiveProject = explicitProject || (sharedProject !== SENTINELS.FILTER_ALL ? sharedProject : "");
  const hasProject = Boolean(effectiveProject);

  const selectedBead = String(ov.bead || "").trim();
  const selectedMachine = ov.machine || p.machine || state.config?.default_machine || "local";
  if (ed && ed.defaultMachine !== selectedMachine) {
    ed.defaultMachine = selectedMachine;
  }
  syncOverlayDefaultRepo(ov, cx, state, selectedMachine);
  const connectedMachines = machines();
  const machineChoices = collectMachineChoices(state, [ov.machine, p.machine]);

  probeOverlayRepo(cx, ov, String(ov.repo || "").trim(), selectedMachine);

  const projectBeads = ov.beadPickerOpen
    ? (state.beads || []).filter(
        (b) => b.status !== "closed" && (!hasProject || beadMatchesProject(b, effectiveProject)),
      )
    : [];
  const selectedBeadObj = selectedBead
    ? (state.beads || []).find((b) => b.id === selectedBead) || null
    : null;

  const offlineReasons = getLaunchOfflineReasons(state, selectedBead, selectedMachine, connectedMachines);
  const warnBanner = overlayOfflineWarning(t, "ov-create-temp-offline", offlineReasons);

  const previewSlug = ed ? deriveTempSlug(ed) : "temp-worker";
  const preflight = getLaunchPreflightChecks(state, {
    machine: selectedMachine,
    repo: ov.repo,
    mode: "worker",
    preset: null,
    agentSlug: previewSlug,
    profilesBySlug: { [previewSlug]: { slug: previewSlug, harness: ed?.harness || "claude" } },
    beadId: selectedBead,
    prompt: ov.task,
    repoProbeKey: ov.repoProbeKey,
    repoProbeStatus: ov.repoProbeStatus,
    repoProbeMsg: ov.repoProbeMsg,
  });
  const preflightBox = preflightNotice(
    t,
    "ov-create-temp-preflight",
    preflight.blockers,
    preflight.warnings,
  );
  const canSpawn = Boolean(
    ed &&
    !ov.busy &&
    !ed.converting &&
    offlineReasons.length === 0 &&
    preflight.blockers.length === 0,
  );
  const disabledReason = [...offlineReasons, ...preflight.blockers].join("; ");
  const errText = ov.error || ed?.error || "";

  const body = v_flex()
    .id("ov-create-temp-body")
    .flex_1()
    .min_h(0)
    .gap(10)
    .child(renderCreateTempSubheader(view, ov, ed, t, { leadAddr, leadDisplayName, leadTarget, hasProject, effectiveProject }))
    .when(Boolean(warnBanner), (el) => el.child(warnBanner))
    .child(
      v_flex()
        .id("ov-create-temp-scroll")
        .flex_1()
        .min_h(0)
        .gap(12)
        .pr(4)
        .overflow_y_scrollbar()
        .child(
          renderLaunchCard(view, ov, t, state, {
            machineChoices,
            selectedMachine,
            connectedMachines,
            selectedBead,
            selectedBeadObj,
            projectBeads,
            spacePicker: buildSpacePickerProps(ov, {
              selectedMachine,
              connectedMachines,
              binding: evaluateTempSpaceBinding(view, ov, selectedMachine, leadAddr),
              onSelectSpace: (entry, evCx) => applySpaceSelection(ov, entry, evCx, {
                onMachineChange: (m, mCx) => applyTempMachine(view, ov, state, m, mCx, { syncRepo: false }),
              }),
            }),
          }),
        )
        .child(
          v_flex()
            .id("ov-create-temp-agent-section")
            .flex_none()
            .p(10)
            .gap(8)
            .rounded(8)
            .border_1()
            .border_color(t.border)
            .bg(t.surface)
            .child(
              div()
                .text_size(11)
                .font_semibold()
                .text_color(t.foreground)
                .child("Agent Definition (ephemeral -- not saved to agents/)"),
            )
            .when(Boolean(ed) && ed.mode === "form", (el) =>
              el.child(renderAgentFormFields(ed, t, { view, hideDefaultMachine: true, hideFolder: true, state })),
            )
            .when(Boolean(ed) && ed.mode === "raw", (el) =>
              el.child(
                div()
                  .id("ov-temp-ed-raw-container")
                  .h(380)
                  .min_h(380)
                  .w_full()
                  .rounded(7)
                  .overflow_hidden()
                  .border_1()
                  .border_color(t.border)
                  .bg(t.background)
                  .child(Editor.new(ed.rawEditor).size_full()),
              ),
            ),
        )
        .when(Boolean(preflightBox), (el) => el.child(preflightBox))
        .when(Boolean(ov.launchFailure), (el) =>
          el.child(
            renderLaunchOverlayFeedback(view, t, ov, state, {
              idPrefix: "ov-create-temp",
              overlayId: ovId,
              showLaunchStep: false,
            }),
          ),
        )
        .when(!ov.launchFailure && Boolean(errText), (el) =>
          el.child(
            div()
              .id("ov-create-temp-error")
              .p(8)
              .rounded(6)
              .bg(t.blocked + "18")
              .border_1()
              .border_color(t.blocked + "50")
              .text_size(11.5)
              .text_color(t.blocked)
              .child(errText),
          ),
        ),
    );

  const footer = renderCreateTempFooter(view, t, ov, ed, {
    ovId, canSpawn, disabledReason, selectedBead, selectedMachine, leadAddr, parentAddr, leadDisplayName, effectiveProject,
  });

  return overlayShell(view, t, "Create Temp Agent", body, footer);
}
