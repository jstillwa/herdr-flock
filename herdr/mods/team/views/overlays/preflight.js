// Launch offline checks, preflight validation, and preflight notice banner.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { home, window } from "herdr";
import { PROJECT_SLUG_RE } from "../../constants.js";
import {
  iconPath,
  isMachineOffline,
  getIdentityContext,
  machineDisplayLabel,
} from "../helpers.js";

export function isLocalMacOs() {
  const plat = String(window()?.platform || "").toLowerCase();
  if (plat === "linux" || plat === "windows") return false;
  if (plat === "macos") {
    return !String(home() || "").startsWith("/home/");
  }
  return String(home() || "").startsWith("/Users/");
}

export function isLocalLinux() {
  const plat = String(window()?.platform || "").toLowerCase();
  if (plat === "linux") return true;
  return String(home() || "").startsWith("/home/");
}

export function getLaunchOfflineReasons(state, selectedBead, selectedMachine, connectedMachines, extraMachines = []) {
  const reasons = [];
  if (!state.hubOnline) reasons.push("team-hub is unreachable");
  if (selectedBead && !state.bdOnline) reasons.push("bd serve is unreachable");
  const seen = new Set();
  for (const raw of [selectedMachine, ...(Array.isArray(extraMachines) ? extraMachines : [])]) {
    const m = String(raw || "").trim();
    if (!m || seen.has(m)) continue;
    seen.add(m);
    if (isMachineOffline(m, connectedMachines)) {
      reasons.push(`machine "${m}" is offline`);
    }
  }
  return reasons;
}

export function resolveTeamLeadSlug(preset) {
  if (!preset) return "";
  if (preset.lead) return preset.lead;
  const members = Array.isArray(preset.members) ? preset.members : [];
  for (const m of members) {
    const role = String(m?.role || "").trim().toLowerCase();
    if (role === "orchestrator" || m?.agent === "orchestrator") {
      return m.agent;
    }
  }
  return members[0]?.agent || "";
}

export function getLaunchPreflightChecks(state, opts) {
  const {
    machine = "",
    repo = "",
    project = "",
    teamTitle = "",
    mode = "lead",
    preset = null,
    agentSlug = "",
    profilesBySlug = {},
    memberOverrides = null,
    beadId = "",
    prompt = "",
    repoProbeKey = "",
    repoProbeStatus = "unknown",
    repoProbeMsg = "",
  } = opts || {};

  const effProfiles = { ...(profilesBySlug || {}) };
  if (memberOverrides && typeof memberOverrides === "object") {
    for (const [slug, ov] of Object.entries(memberOverrides)) {
      if (!ov || typeof ov !== "object") continue;
      const base = effProfiles[slug] || { slug };
      effProfiles[slug] = {
        ...base,
        harness: ov.harness || base.harness,
        model: ov.model || base.model,
        thinking: Object.prototype.hasOwnProperty.call(ov, "thinking") ? ov.thinking : base.thinking,
        bypass_permissions:
          typeof ov.bypass_permissions === "boolean" ? ov.bypass_permissions : base.bypass_permissions,
        role: ov.role || base.role,
      };
    }
  }

  const blockers = [];
  const warnings = [];
  const cleanRepo = String(repo || "").trim();
  const cleanProject = String(project || "").trim();
  const cleanTeamTitle = String(teamTitle || "").trim();
  const cleanMachine = String(machine || "").trim() || "local";
  const cleanPrompt = String(prompt || "").trim();
  const cleanBead = String(beadId || "").trim();
  const runs = Array.isArray(state?.runs) ? state.runs : [];
  const activeRuns = runs.filter((r) => r.status === "starting" || r.status === "running");

  if (cleanTeamTitle && !/^[ -~]{1,60}$/.test(cleanTeamTitle)) {
    blockers.push("Team name must be 1-60 printable ASCII characters.");
  }

  if (cleanProject && !PROJECT_SLUG_RE.test(cleanProject)) {
    blockers.push("Project slug must match ^[a-z0-9-]{1,64}$ (lowercase letters, numbers, dashes).");
  }

  if (!cleanRepo) {
    blockers.push("Workspace / Repo path is required.");
  } else if (cleanMachine !== "local" && (cleanRepo === "~" || cleanRepo.startsWith("~/"))) {
    blockers.push(
      `Use an absolute path (e.g. /home/...) instead of '~' on remote machine '${cleanMachine}'.`,
    );
  }
  if (cleanBead) {
    const existing = activeRuns.find((r) => r.bead_id === cleanBead);
    if (existing) {
      const machLabel = machineDisplayLabel(existing.machine, getIdentityContext(state)) || existing.machine || "unknown";
      blockers.push(`Bead ${cleanBead} already has an active run (${existing.agent} on ${machLabel}).`);
    }
  }

  let hasOsMismatch = false;
  const localIsMac = isLocalMacOs();
  const localIsLinux = isLocalLinux();
  if (cleanMachine !== "local" && cleanRepo.startsWith("/Users/")) {
    hasOsMismatch = true;
    warnings.push(
      `Path '${cleanRepo}' looks like a macOS path, but Machine is '${cleanMachine}' (Linux). Switch Machine to 'local' or set a path on '${cleanMachine}'.`,
    );
  } else if (cleanMachine === "local" && localIsMac && cleanRepo.startsWith("/home/")) {
    hasOsMismatch = true;
    warnings.push(
      `Path '${cleanRepo}' looks like a Linux path, but Machine is 'local' (macOS). Switch Machine to a remote host or set a local path.`,
    );
  } else if (cleanMachine === "local" && !localIsMac && localIsLinux && cleanRepo.startsWith("/Users/")) {
    hasOsMismatch = true;
    warnings.push(
      `Path '${cleanRepo}' looks like a macOS path, but Machine is 'local' (Linux). Switch Machine or set a local path.`,
    );
  }

  if (!hasOsMismatch && cleanRepo && repoProbeKey === `${cleanMachine}|${cleanRepo}`) {
    if (repoProbeStatus === "missing") {
      warnings.push(
        `Folder '${cleanRepo}' does not exist on ${cleanMachine} -- folder will be created on launch.`,
      );
    } else if (repoProbeStatus === "error" && repoProbeMsg) {
      warnings.push(
        `Could not verify folder '${cleanRepo}' on ${cleanMachine}: ${repoProbeMsg}`,
      );
    }
  }

  const activeTempCount =
    state?.hubSettings?.active_temp_runs ??
    runs.filter((r) => (r.status === "starting" || r.status === "running") && r.is_temp !== false).length;
  const maxRuns = state?.hubSettings?.max_concurrent_runs || state?.config?.max_concurrent_runs || 8;
  const consumesTempCap = preset ? mode === "fanout" : mode !== "lead";
  if (consumesTempCap) {
    let neededSlots = 1;
    if (preset && mode === "fanout") {
      const members = Array.isArray(preset.members) ? preset.members : [];
      const autoMembers = members.filter((m) => m.auto_spawn);
      const spawned = autoMembers.length > 0 ? autoMembers : members;
      neededSlots = spawned.reduce((sum, m) => sum + (Number(m?.count) || 1), 0) || 1;
    }
    if (activeTempCount + neededSlots > maxRuns) {
      warnings.push(
        `Launch needs ${neededSlots} temp slot(s) (${activeTempCount}/${maxRuns} active); hub cap is ${maxRuns}. Reconcile finished runs or raise max_concurrent_runs in Config.`,
      );
    }
  }

  if (preset) {
    const missing = [];
    for (const m of preset.members || []) {
      const slug = m?.agent;
      if (slug && !profilesBySlug?.[slug] && !missing.includes(slug)) {
        missing.push(slug);
      }
    }
    if (missing.length > 0) {
      warnings.push(`Missing saved agent profile(s): ${missing.join(", ")}.`);
    }
  }

  if (preset?.default_machine && machine && machine !== preset.default_machine) {
    warnings.push(
      `Preset '${preset.name}' defaults to '${preset.default_machine}' (currently set to '${machine}').`,
    );
  }

  const targetSlugs = [];
  if (preset) {
    if (mode === "fanout") {
      const members = Array.isArray(preset.members) ? preset.members : [];
      const autoMembers = members.filter((m) => m.auto_spawn);
      const spawned = autoMembers.length > 0 ? autoMembers : members;
      for (const m of spawned) {
        if (m?.agent && !targetSlugs.includes(m.agent)) targetSlugs.push(m.agent);
      }
    } else if (mode === "team") {
      for (const m of preset.members || []) {
        if (m?.agent && !targetSlugs.includes(m.agent)) targetSlugs.push(m.agent);
      }
    } else {
      const leadSlug = resolveTeamLeadSlug(preset);
      if (leadSlug) targetSlugs.push(leadSlug);
    }
  } else if (agentSlug) {
    targetSlugs.push(agentSlug);
  }
  for (const slug of targetSlugs) {
    const prof = effProfiles?.[slug];
    const memberPrompt = String(memberOverrides?.[slug]?.prompt || "").trim();
    if (prof?.harness === "agy" && !cleanBead && !cleanPrompt && !memberPrompt) {
      warnings.push(
        `${slug} uses agy (no system-prompt flag); enter an Initial Prompt to inject role/memory context, or leave blank for plain standby.`,
      );
    }
  }

  return { blockers, warnings };
}

export function preflightNotice(t, id, blockers, warnings) {
  const bList = Array.isArray(blockers) ? blockers : [];
  const wList = Array.isArray(warnings) ? warnings : [];
  if (bList.length === 0 && wList.length === 0) return null;
  return v_flex()
    .id(id)
    .flex_none()
    .gap(6)
    .when(bList.length > 0, (el) =>
      el.child(
        v_flex()
          .id(`${id}-blockers`)
          .p(8)
          .gap(4)
          .rounded(6)
          .bg(t.blocked + "18")
          .border_1()
          .border_color(t.blocked + "60")
          .child(
            h_flex()
              .gap(6)
              .items_center()
              .child(svg(iconPath("alert")).size(12).flex_none().text_color(t.blocked))
              .child(div().text_size(11).font_semibold().text_color(t.blocked).child("Launch blocked")),
          )
          .children(
            bList.map((msg, idx) =>
              div()
                .id(`${id}-blocker-${idx}`)
                .text_size(11)
                .text_color(t.blocked)
                .child(`- ${msg}`),
            ),
          ),
      ),
    )
    .when(wList.length > 0, (el) =>
      el.child(
        v_flex()
          .id(`${id}-warnings`)
          .p(8)
          .gap(4)
          .rounded(6)
          .bg(t.working + "16")
          .border_1()
          .border_color(t.working + "60")
          .child(
            h_flex()
              .gap(6)
              .items_center()
              .child(svg(iconPath("alert")).size(12).flex_none().text_color(t.working))
              .child(div().text_size(11).font_semibold().text_color(t.working).child("Pre-flight warnings")),
          )
          .children(
            wList.map((msg, idx) =>
              div()
                .id(`${id}-warning-${idx}`)
                .text_size(11)
                .text_color(t.working)
                .child(`- ${msg}`),
            ),
          ),
      ),
    );
}
