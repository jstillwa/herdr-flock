// Reusable Open Spaces dropdown for launch dialogs plus the shared spaceBinding helper
// (single owner of the boundSpace -> `--space` decision for Spawn, Load Team, Create Temp).

import { div } from "gpui-kit";
import { panes, spaces, terminals } from "herdr";
import { setField } from "./ui.js";
import { createDropdownSearchState, renderDropdown } from "./dropdown.js";
import { getCliSupportsSpace, probeCliSupportsSpace } from "./helpers/place_launch.js";
import {
  buildSpaceEntryIndex,
  cleanStr,
  createSpaceBinding,
  launchMachineKey,
  spaceFolderLabel,
} from "./helpers/space_index.js";

export { createSpaceBinding };

const SPACE_BARE_ID_RE = /^[A-Za-z0-9_-]{1,64}$/;
// Matches the CLI's machine grammar, including canonical `core:<id>` machine ids.
const SPACE_MACHINE_RE = /^[A-Za-z0-9._:-]{1,128}$/;

function normalizeRepo(raw) {
  let clean = cleanStr(raw).replace(/\\/g, "/");
  while (clean.length > 1 && clean.endsWith("/")) clean = clean.slice(0, -1);
  return clean;
}

export function createSpacePickerState() {
  return { open: false, searchState: createDropdownSearchState({ placeholder: "Search open spaces..." }) };
}

function dropped(reason) {
  return { active: false, qualifiedSpaceId: "", dropReason: `Space binding dropped: ${reason}` };
}

// Pure: never rewrites repo/machine. Active only for a matching repo + machine, a standalone
// (non-subordinate) launch, a Lead on the same machine, and a CLI with --space support.
// cliSupportsSpace: true / false from the probe, null while it is pending or failed (fails
// closed), and undefined when the caller does not gate on the CLI.
export function evaluateSpaceBinding(boundSpace, opts = {}) {
  const bound = createSpaceBinding(boundSpace);
  if (!bound) return { active: false, qualifiedSpaceId: "", dropReason: "" };
  const { repo = "", machine = "", leadAddr = "", leadMachine = "", noLead = false, cliSupportsSpace } = opts || {};
  if (normalizeRepo(repo) !== normalizeRepo(bound.repo)) return dropped("repo changed");
  const target = launchMachineKey(machine);
  if (target !== bound.machine) return dropped(`machine changed to ${target}`);
  if (cleanStr(leadAddr)) {
    return {
      active: false,
      qualifiedSpaceId: "",
      dropReason: "Subordinate agent stays headless (space binding not applied)",
    };
  }
  if (noLead) return dropped("this launch has no Lead to place");
  if (cleanStr(leadMachine) && launchMachineKey(leadMachine) !== target) {
    return dropped(`Lead launches on ${launchMachineKey(leadMachine)}`);
  }
  if (!SPACE_BARE_ID_RE.test(bound.bareId) || !SPACE_MACHINE_RE.test(bound.machine)) {
    return dropped("unsupported space id");
  }
  if (cliSupportsSpace === false) {
    return { active: false, qualifiedSpaceId: "", dropReason: "Upgrade team CLI for exact --space placement" };
  }
  if (cliSupportsSpace === null) {
    return { active: false, qualifiedSpaceId: "", dropReason: "Checking team CLI for --space support..." };
  }
  return { active: true, qualifiedSpaceId: `${bound.machine}/${bound.bareId}`, dropReason: "" };
}

// Shared launch-dialog init: boundSpace from props, picker state, and the CLI --space probe.
export function initSpaceBindingState(ov, p, view, cx) {
  ov.boundSpace = createSpaceBinding(p?.boundSpace);
  ov.spacePicker = createSpacePickerState();
  probeCliSupportsSpace(view, cx);
  return ov;
}

// Evaluates a launch dialog's binding against its repo, the target machine, and the probed CLI.
export function evaluateOverlaySpaceBinding(view, ov, machine, extra = {}) {
  return evaluateSpaceBinding(ov?.boundSpace, {
    ...extra,
    repo: ov?.repo,
    machine,
    cliSupportsSpace: getCliSupportsSpace(view),
  });
}

export function spaceBindingArgs(evalResult) {
  return evalResult?.active && evalResult.qualifiedSpaceId ? ["--space", evalResult.qualifiedSpaceId] : [];
}

export function renderSpaceBindingHint(t, id, evalResult) {
  const reason = cleanStr(evalResult?.dropReason);
  if (!reason || evalResult?.active) return null;
  return div()
    .id(id)
    .px(8)
    .py(4)
    .rounded(6)
    .bg(`${t.working}14`)
    .border_1()
    .border_color(`${t.working}50`)
    .text_size(10.5)
    .text_color(t.working)
    .child(reason);
}

// Sections: THIS MACHINE (active space first) and OTHER MACHINES (unready/offline disabled).
export function collectOpenSpaceChoices(spaceEntryIndex, selectedMachine, onSelectSpace) {
  const entries = Array.isArray(spaceEntryIndex?.entries) ? spaceEntryIndex.entries : [];
  const target = launchMachineKey(selectedMachine);
  const here = [];
  const other = [];
  for (const entry of entries) {
    const folderText = spaceFolderLabel(entry, " (cwd fallback; folder only)");
    const item = {
      value: entry.id,
      label: entry.name || entry.id,
      sublabel: folderText,
      badge: entry.ready ? (entry.isRemote ? entry.machine : "") : (entry.offline ? "offline" : "loading"),
      disabled: !entry.ready,
      tooltip: entry.ready
        ? `Use ${entry.name || entry.id} on ${entry.machine}: ${folderText}`
        : `Unavailable: ${entry.offlineReason || "space machine is not ready"}`,
      onSelect: (evCx) => {
        if (typeof onSelectSpace === "function") onSelectSpace(entry, evCx);
      },
    };
    if (entry.machine === target) {
      if (entry.active) here.unshift(item);
      else here.push(item);
    } else {
      other.push(item);
    }
  }
  const sections = [];
  if (here.length > 0) sections.push({ heading: "THIS MACHINE", items: here });
  if (other.length > 0) sections.push({ heading: "OTHER MACHINES", items: other });
  return sections;
}

// Accepts pre-fetched snapshot arrays and builds items only while the picker is open.
export function renderOpenSpacesDropdown(t, {
  id, pickerState, selectedMachine, disabled = false, spacesList = null, allTerminals = null,
  panesList = null, connectedMachines = null, onSelectSpace = null,
}) {
  const isOpen = Boolean(pickerState?.open) && !disabled;
  const sections = isOpen
    ? collectOpenSpaceChoices(
        buildSpaceEntryIndex({ spacesList, allTerminals, panesList, connectedMachines }),
        selectedMachine,
        onSelectSpace,
      )
    : [];
  return renderDropdown(t, {
    id,
    open: isOpen,
    onOpenChange: (next, evCx) => {
      if (pickerState) pickerState.open = Boolean(next);
      evCx?.notify?.();
    },
    triggerLabel: "Spaces",
    compact: false,
    width: 340,
    disabled,
    tooltip: "Fill machine and repo from an open Herdr Space (binds the launch to that space)",
    searchState: pickerState?.searchState || null,
    sections,
    emptyText: "No open Herdr Spaces",
  });
}

// Builds the renderPathInput `spacePicker` prop; reads spaces()/panes() (and terminals() when
// not supplied) once, and only while the picker is open.
export function buildSpacePickerProps(ov, { selectedMachine, connectedMachines, allTerminals = null, binding, onSelectSpace }) {
  const pickerState = ov?.spacePicker || null;
  const open = Boolean(pickerState?.open);
  return {
    pickerState,
    selectedMachine,
    connectedMachines: connectedMachines || [],
    spacesList: open ? (spaces() || []) : null,
    panesList: open ? (panes() || []) : null,
    allTerminals: open ? (Array.isArray(allTerminals) ? allTerminals : (terminals() || [])) : null,
    binding,
    onSelectSpace,
  };
}

// Applies a picked SpaceEntry to a launch overlay: repo, machine, and boundSpace together.
export function applySpaceSelection(ov, entry, evCx, { onMachineChange = null } = {}) {
  if (!ov || !entry) return;
  const repo = cleanStr(entry.effectiveFolder);
  if (repo) {
    setField(ov, "repo", ov.repoInput, repo);
    ov.repoDirty = true;
    ov.repoProbeKey = "";
  }
  const prevMachine = ov.machine;
  ov.machine = entry.machine || "local";
  ov.machineDirty = true;
  ov.boundSpace = createSpaceBinding(entry);
  if (typeof onMachineChange === "function" && prevMachine !== ov.machine) onMachineChange(ov.machine, evCx);
  evCx?.notify?.();
}
