// Shared Target Mode / Agent / Team / Machine / Project / Repo / Bypass state and renderer.

import { div } from "gpui-kit";
import { v_flex, h_flex, InputState } from "gpui-base";
import { terminals } from "herdr";
import { TARGET_MODES } from "../../constants.js";
import {
  pill,
  checkboxRow,
  fieldLabel,
  inputBox,
  bindField,
  setField,
} from "../ui.js";
import {
  collectProjects,
  collectMachineChoices,
  formatRepairReasons,
  getIdentityContext,
  hasHubFeature,
  isCanonicalMachine,
  machineDisplayLabel,
  routeForCanonicalMachine,
} from "../helpers.js";
import {
  SEARCH_MIN_ITEMS,
  createDropdownSearchState,
  renderDropdown,
  buildAgentDropdownSections,
} from "../dropdown.js";
import { createPathBrowseState, renderPathInput } from "../path_picker.js";

export function createTargetState(onDirty) {
  const target = {
    mode: "temp",
    agent: "coder",
    team: "",
    machine: "",
    identityState: "canonical",
    repairReasons: "",
    bypass: false,
    projectVal: "",
    repoVal: "",
    agentMenuOpen: false,
    teamMenuOpen: false,
    projectMenuOpen: false,
    machineMenuOpen: false,
    agentSearchVal: "",
    repoBrowse: createPathBrowseState(),
  };
  target.agentSearchState = createDropdownSearchState({
    target,
    key: "agentSearchVal",
    placeholder: "Search agents...",
  });
  target.agentSearchInput = target.agentSearchState.input;
  target.teamSearch = createDropdownSearchState({ placeholder: "Search team presets..." });
  target.projectSearch = createDropdownSearchState({ placeholder: "Search projects..." });
  target.machineSearch = createDropdownSearchState({ placeholder: "Search machines..." });
  target.projectInput = bindField(
    target,
    "projectVal",
    InputState.new({ placeholder: "project-slug (optional)", value: "" }),
    {
      onDirty: () => {
        if (typeof onDirty === "function") onDirty();
      },
    },
  );
  target.repoInput = bindField(
    target,
    "repoVal",
    InputState.new({ placeholder: "/path/to/repo (optional)", value: "" }),
    {
      onDirty: () => {
        if (typeof onDirty === "function") onDirty();
      },
    },
  );
  return target;
}

export function hydrateTargetState(target, src = {}, opts = {}) {
  if (!target) return;
  const defaultMode = opts.defaultMode || "temp";
  const rawMode = String(src.target_mode || defaultMode).trim().toLowerCase();
  target.mode = TARGET_MODES.some((m) => m.id === rawMode) ? rawMode : defaultMode;
  target.agent = String(src.agent || opts.defaultAgent || "coder");
  target.team = String(src.team_slug || opts.defaultTeam || "");
  target.machine = String(src.machine || "");
  target.identityState = String(src.identity_state || "canonical");
  target.repairReasons = formatRepairReasons(src);
  target.bypass = Boolean(src.bypass_permissions);
  target.agentMenuOpen = false;
  target.teamMenuOpen = false;
  target.projectMenuOpen = false;
  setField(target, "agentSearchVal", target.agentSearchInput, "");
  setField(target, "projectVal", target.projectInput, String(src.project || ""));
  setField(target, "repoVal", target.repoInput, String(src.repo || ""));
}

function collectTargetMachineOptions(state, currentMachine, idCtx, mode) {
  const cur = String(currentMachine || "").trim();
  const anyTip = mode === "persistent"
    ? "Match persistent terminals on any machine (unrestricted)"
    : "Use launch-time machine policy (profile/team/config default)";

  if (idCtx) {
    const out = [];
    const seen = new Set();
    const pushOpt = (value, label, tooltip) => {
      if (seen.has(value)) return;
      seen.add(value);
      out.push({ value, label, tooltip });
    };
    pushOpt(idCtx.ownMachine, "local", `Run target on local core (${idCtx.ownMachine})`);
    const remoteBindings = Object.values(idCtx.machinesById || {}).sort((a, b) =>
      String(a.alias || "").localeCompare(String(b.alias || "")),
    );
    for (const b of remoteBindings) {
      pushOpt(
        b.canonicalMachine,
        b.alias,
        `Run target on ${b.alias} (${b.canonicalMachine})`,
      );
    }
    if (cur && !seen.has(cur)) {
      if (isCanonicalMachine(cur)) {
        pushOpt(
          cur,
          machineDisplayLabel(cur, idCtx),
          `Saved canonical core ${cur} (unpaired on this client)`,
        );
      } else {
        pushOpt(
          cur,
          `${cur} (unresolved)`,
          `Unresolved legacy selector '${cur}'`,
        );
      }
    }
    pushOpt("", "default", anyTip);
    return out;
  }

  if (state?.identityStatus === "unavailable") {
    const out = [];
    if (cur) {
      out.push({
        value: cur,
        label: isCanonicalMachine(cur) ? cur : `${cur} (unresolved)`,
        tooltip: isCanonicalMachine(cur) ? `Saved canonical core ${cur}` : `Unresolved selector '${cur}'`,
      });
    }
    out.push({ value: "", label: "default", tooltip: anyTip });
    return out;
  }

  return collectMachineChoices(state, [cur], true).map((m) => ({
    value: m,
    label: m || "default",
    tooltip: m ? `Run target on machine ${m}` : anyTip,
  }));
}

function renderTargetModeSelector(t, target, idPrefix, allowedModes, markDirty) {
  return h_flex()
    .gap(6)
    .items_center()
    .children(
      allowedModes.map((m) =>
        pill(
          t,
          `${idPrefix}-mode-${m.id}`,
          m.label,
          target.mode === m.id,
          (_e, evCx) => {
            target.mode = m.id;
            markDirty();
            evCx.notify();
          },
          {
            bgInactive: t.raised,
            tooltip: m.id === "team"
              ? "Launch a saved team preset"
              : (m.id === "shepherd_digest"
                ? "Generate a Shepherd Markdown standup digest note from runs, messages, and beads"
                : (m.id === "shepherd_memory_upkeep"
                  ? "Run weekly Shepherd memory tightening pass across role memories and .agent/project/ docs"
                  : (m.id === "persistent" ? "Route to a persistent agent session" : "Spawn an ephemeral temp worker"))),
          },
        ),
      ),
    );
}

function renderTargetPrincipalField(t, target, idPrefix, availAgents, teams, agentTriggerLabel, teamTriggerLabel, markDirty) {
  if (target.mode === "team") {
    return v_flex()
      .gap(4)
      .child(fieldLabel(t, "TEAM PRESET", { size: 10 }))
      .child(
        renderDropdown(t, {
          id: `${idPrefix}-team-dropdown`,
          open: Boolean(target.teamMenuOpen),
          onOpenChange: (next, evCx) => { target.teamMenuOpen = Boolean(next); evCx.notify(); },
          triggerLabel: teamTriggerLabel,
          triggerWidth: 320,
          width: 340,
          tooltip: "Select target team preset",
          emptyText: "No team presets configured.",
          searchState: target.teamSearch,
          items: teams.map((tm) => ({
            value: tm.slug,
            label: tm.name ? `${tm.name} (${tm.slug})` : tm.slug,
            sublabel: tm.project ? `project: ${tm.project}` : "",
            badge: tm.launch_mode || "lead",
            tooltip: `Select team preset ${tm.name || tm.slug}`,
            active: target.team === tm.slug,
            onSelect: (evCx) => { target.team = tm.slug; markDirty(); evCx.notify(); },
          })),
        }),
      );
  }
  return v_flex()
    .gap(4)
    .child(fieldLabel(t, "AGENT", { size: 10 }))
    .child(
      renderDropdown(t, {
        id: `${idPrefix}-agent-dropdown`,
        open: Boolean(target.agentMenuOpen),
        onOpenChange: (next, evCx) => { target.agentMenuOpen = Boolean(next); evCx.notify(); },
        triggerLabel: agentTriggerLabel,
        triggerWidth: 320,
        width: 340,
        tooltip: "Select target agent profile",
        searchState: target.agentSearchState,
        searchInput: target.agentSearchInput,
        searchValue: target.agentSearchVal,
        sections: buildAgentDropdownSections(availAgents, {
          selectedValue: target.agent,
          onSelect: (slug, evCx) => { target.agent = slug; markDirty(); evCx.notify(); },
        }),
      }),
    );
}

function renderTargetMachineField(t, state, target, idPrefix, machineOptions, markDirty) {
  return v_flex()
    .gap(4)
    .child(fieldLabel(t, "MACHINE", { size: 10 }))
    .child(
      machineOptions.length > SEARCH_MIN_ITEMS
        ? renderDropdown(t, {
            id: `${idPrefix}-machine-dropdown`,
            open: Boolean(target.machineMenuOpen),
            onOpenChange: (next, evCx) => { target.machineMenuOpen = Boolean(next); evCx.notify(); },
            triggerLabel: (machineOptions.find((o) => o.value === (target.machine || ""))?.label) || target.machine || "default",
            compact: true,
            width: 240,
            tooltip: "Select target machine",
            searchState: target.machineSearch,
            items: machineOptions.map((opt) => ({
              value: opt.value,
              label: opt.label,
              tooltip: opt.tooltip,
              active: (target.machine || "") === opt.value,
              onSelect: (evCx) => { target.machine = opt.value; markDirty(); evCx.notify(); },
            })),
          })
        : h_flex()
            .flex_wrap()
            .gap(5)
            .children(
              machineOptions.map((opt) =>
                pill(t, `${idPrefix}-mach-${opt.value || "default"}`, opt.label, (target.machine || "") === opt.value, (_e, evCx) => {
                  target.machine = opt.value;
                  markDirty();
                  evCx.notify();
                }, { bgInactive: t.raised, tooltip: opt.tooltip }),
              ),
            ),
    )
    .when(target.identityState === "unresolved", (el) =>
      el.child(
        div()
          .id(`${idPrefix}-mach-unresolved`)
          .px(8)
          .py(5)
          .rounded(6)
          .border_1()
          .border_color(t.working + "70")
          .bg(t.working + "16")
          .text_size(10.5)
          .text_color(t.working)
          .child(`Unresolved legacy machine target (${target.repairReasons || "needs repair"}). Dispatch is disabled until repaired via 'team config identity-repair'.`),
      ),
    )
    .when(target.identityState !== "unresolved" && isCanonicalMachine(target.machine), (el) =>
      el.child(div().id(`${idPrefix}-mach-canonical`).text_size(10).text_color(t.dim).child(`Pinned core ID: ${target.machine}`)),
    )
    .when(state?.identityStatus === "unavailable", (el) =>
      el.child(div().id(`${idPrefix}-mach-id-unavailable`).text_size(10).text_color(t.blocked).child(`Desktop identity unavailable: ${state.identityError || "hc discovery failed"}`)),
    );
}

function renderTargetProjectRepoRow(t, target, idPrefix, mode, projects, browseMachine, markDirty) {
  return h_flex()
    .gap(10)
    .items_end()
    .child(
      v_flex()
        .flex_1()
        .min_w(0)
        .gap(4)
        .child(fieldLabel(t, "PROJECT", { size: 10 }))
        .child(
          h_flex()
            .gap(6)
            .items_center()
            .child(v_flex().flex_1().min_w(0).child(inputBox(t, `${idPrefix}-project-input`, target.projectInput)))
            .when(projects.length > 0, (inner) =>
              inner.child(
                renderDropdown(t, {
                  id: `${idPrefix}-project-dropdown`,
                  open: Boolean(target.projectMenuOpen),
                  onOpenChange: (next, evCx) => { target.projectMenuOpen = Boolean(next); evCx.notify(); },
                  triggerLabel: "Pick",
                  compact: true,
                  width: 220,
                  tooltip: "Pick a known project slug",
                  searchState: target.projectSearch,
                  items: [
                    {
                      value: "",
                      label: "(none)",
                      tooltip: "Clear project value",
                      active: !String(target.projectVal || "").trim(),
                      onSelect: (evCx) => { setField(target, "projectVal", target.projectInput, ""); markDirty(); evCx.notify(); },
                    },
                    ...projects.map((p) => ({
                      value: p,
                      label: p,
                      tooltip: `Set project to ${p}`,
                      active: String(target.projectVal || "").trim() === p,
                      onSelect: (evCx) => { setField(target, "projectVal", target.projectInput, p); markDirty(); evCx.notify(); },
                    })),
                  ],
                }),
              ),
            ),
        ),
    )
    .when(mode !== "shepherd_digest", (el) =>
      el.child(
        v_flex()
          .flex_1()
          .min_w(0)
          .gap(4)
          .child(fieldLabel(t, "REPO", { size: 10 }))
          .child(
            renderPathInput(t, {
              id: `${idPrefix}-repo`,
              inputEl: inputBox(t, `${idPrefix}-repo-input`, target.repoInput),
              browseState: target.repoBrowse,
              machine: browseMachine,
              initialPath: target.repoVal,
              mode: "folder",
              onSelect: (chosen) => { setField(target, "repoVal", target.repoInput, chosen); markDirty(); },
            }),
          ),
      ),
    );
}

export function renderTargetSection(t, state, target, { idPrefix, bypassLabel, onDirty }) {
  const markDirty = () => { if (typeof onDirty === "function") onDirty(); };
  const profiles = state.agentProfiles || [];
  const availAgents = profiles.length ? profiles : [{ slug: "coder" }, { slug: "planner" }, { slug: "reviewer" }];
  const teams = state.teams || [];
  const idCtx = getIdentityContext(state);
  const mode = target.mode;
  const machineOptions = collectTargetMachineOptions(state, target.machine, idCtx, mode);
  const projects = collectProjects(state, terminals() || []);

  const rawBrowseTarget = String(target.machine || state?.config?.default_machine || "local").trim() || "local";
  let browseMachine = rawBrowseTarget;
  if (isCanonicalMachine(rawBrowseTarget)) {
    const route = routeForCanonicalMachine(rawBrowseTarget, idCtx);
    browseMachine = route.ok ? (route.on || "local") : (route.displayLabel || rawBrowseTarget);
  }

  const selectedAgentProf = availAgents.find((p) => p.slug === target.agent) || null;
  const agentTriggerLabel = selectedAgentProf?.display_name
    ? `${selectedAgentProf.display_name} (${selectedAgentProf.slug})`
    : (target.agent || "Select agent...");
  const selectedTeamObj = teams.find((tm) => tm.slug === target.team) || null;
  const teamTriggerLabel = selectedTeamObj?.name
    ? `${selectedTeamObj.name} (${selectedTeamObj.slug})`
    : (target.team || "Select team preset...");

  const allowedModes = idPrefix === "auto-sched" && hasHubFeature(state, "shepherd_copilot")
    ? TARGET_MODES
    : TARGET_MODES.filter((m) => m.id !== "shepherd_digest" && m.id !== "shepherd_memory_upkeep");
  const isCopilotMode = mode === "shepherd_digest" || mode === "shepherd_memory_upkeep";

  return v_flex()
    .gap(8)
    .p(10)
    .rounded(8)
    .border_1()
    .border_color(t.border)
    .bg(t.surface)
    .child(fieldLabel(t, "TARGET MODE", { size: 10 }))
    .child(renderTargetModeSelector(t, target, idPrefix, allowedModes, markDirty))
    .when(!isCopilotMode, (el) => el.child(renderTargetPrincipalField(t, target, idPrefix, availAgents, teams, agentTriggerLabel, teamTriggerLabel, markDirty)))
    .when(!isCopilotMode, (el) => el.child(renderTargetMachineField(t, state, target, idPrefix, machineOptions, markDirty)))
    .child(renderTargetProjectRepoRow(t, target, idPrefix, mode, projects, browseMachine, markDirty))
    .when(mode !== "persistent" && !isCopilotMode, (el) =>
      el.child(
        checkboxRow(
          t,
          `${idPrefix}-bypass`,
          target.bypass,
          bypassLabel,
          (_e, evCx) => { target.bypass = !target.bypass; markDirty(); evCx.notify(); },
          {
            boxId: `${idPrefix}-bypass-box`,
            boxSize: 15,
            py: 6,
            bgInactive: t.background,
            labelColor: target.bypass ? t.working : t.foreground,
            fontMedium: false,
            tooltip: "Toggle permission/sandbox bypass for launched target",
          },
        ),
      ),
    );
}
