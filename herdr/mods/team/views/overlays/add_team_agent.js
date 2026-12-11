// Add Agent to Team overlay.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking, machines, closeOverlay, notify, props } from "herdr";
import { SENTINELS } from "../../constants.js";
import { btn, checkboxRow } from "../ui.js";
import { formatModelWithThinking, isMachineOffline } from "../helpers.js";
import { createDropdownSearchState, groupProfilesByFolder } from "../dropdown.js";
import {
  overlayShell,
  overlayOfflineWarning,
  getLaunchOfflineReasons,
  filterProfilesBySearchAndFolder,
  renderProfileFilterBar,
  runLaunchAndFocus,
  renderLaunchStepProgress,
  renderLaunchOverlayFeedback,
} from "./shell.js";

export function initAddTeamAgentOverlayState(p, _cx, view) {
  const ov = {
    kind: "add-team-agent",
    agent: p.agentSlug || "",
    saveToPreset: true,
    bypassPermissions: false,
    busy: false,
    error: "",
    agentFilterVal: "",
    folderFilter: SENTINELS.ALL,
    folderFilterOpen: false,
  };
  ov.agentFilterSearch = createDropdownSearchState({
    target: ov,
    key: "agentFilterVal",
    placeholder: "Search agent profiles...",
  });
  ov.agentFilterInput = ov.agentFilterSearch.input;
  ov.folderFilterSearch = createDropdownSearchState({ placeholder: "Search folders..." });
  view?.handle?.focus?.();
  return ov;
}

function renderAddTeamProfilesSection(ov, t, profiles, filteredAddProfiles, groupedAddProfiles, existingAgents, selectedAgent) {
  const filterBar = profiles.length > 0 ? renderProfileFilterBar(t, "ov-add-team", profiles, ov) : null;
  if (ov.agentFilterSearch) {
    ov.agentFilterSearch._onDropdownSubmit = (evCx) => {
      if (filteredAddProfiles.length > 0) {
        ov.agent = filteredAddProfiles[0].slug;
        ov.error = "";
        evCx?.notify?.();
      }
    };
  }
  return v_flex()
    .id("ov-add-team-profiles")
    .gap(4)
    .child(div().text_size(11).font_semibold().text_color(t.dim).child("AGENT PROFILE"))
    .when(Boolean(filterBar), (el) => el.child(filterBar))
    .when(profiles.length === 0, (el) =>
      el.child(
        div()
          .p(10)
          .rounded(7)
          .bg(t.surface)
          .border_1()
          .border_color(t.border)
          .text_size(11.5)
          .text_color(t.dim)
          .child("No saved agent profiles available."),
      ),
    )
    .when(profiles.length > 0 && filteredAddProfiles.length === 0, (el) =>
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
      groupedAddProfiles.flatMap((grp, gIdx) => {
        const nodes = [];
        if (grp.label) {
          nodes.push(
            div()
              .id(`ov-add-team-folder-hdr-${gIdx}`)
              .pt(gIdx === 0 ? 2 : 6)
              .text_size(10)
              .font_semibold()
              .text_color(t.dim)
              .child(grp.label),
          );
        }
        for (const a of grp.items) {
          const active = selectedAgent === a.slug;
          const isLive = existingAgents.has(a.slug);
          const title = a.display_name && a.display_name !== a.slug
            ? `${a.display_name} (${a.slug})`
            : a.slug;
          const mh = [a.harness, formatModelWithThinking(a.model, a.thinking)].filter(Boolean).join(" / ");
          nodes.push(
            v_flex()
              .id(`ov-add-team-agent-${a.slug}`)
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
                ov.error = "";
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
                        .id(`ov-add-team-agent-${a.slug}-bypass`)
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
                  .when(isLive, (inner) =>
                    inner.child(
                      div()
                        .id(`ov-add-team-agent-${a.slug}-live`)
                        .px(5)
                        .py(1)
                        .rounded(4)
                        .bg(t.raised)
                        .border_1()
                        .border_color(t.border)
                        .text_size(9.5)
                        .text_color(t.muted)
                        .child("already live"),
                    ),
                  )
                  .child(div().flex_1())
                  .when(Boolean(mh), (inner) =>
                    inner.child(div().text_size(10.5).text_color(t.muted).child(mh)),
                  ),
              )
              .when(Boolean(a.description), (el) =>
                el.child(div().text_size(10.5).text_color(t.foreground).child(a.description)),
              ),
          );
        }
        return nodes;
      }),
    );
}

function renderAddTeamLeadCard(t, { leadName, leadAddr, machine, machineDown, project, leadRepo }) {
  return v_flex()
    .id("ov-add-team-lead-card")
    .flex_none()
    .p(9)
    .gap(5)
    .rounded(7)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(div().text_size(11).font_semibold().text_color(t.dim).child("TARGET LEAD"))
        .child(div().text_size(12).font_semibold().text_color(t.foreground).child(leadName))
        .when(Boolean(leadAddr), (el) =>
          el.child(div().text_size(10.5).text_color(t.dim).child(leadAddr)),
        )
        .child(div().flex_1())
        .child(
          div()
            .px(5)
            .py(1)
            .rounded(4)
            .bg(t.raised)
            .text_size(10)
            .text_color(machineDown ? t.blocked : t.muted)
            .child(machineDown ? `${machine} (offline)` : machine),
        )
        .when(Boolean(project), (el) =>
          el.child(
            div()
              .px(5)
              .py(1)
              .rounded(4)
              .bg(t.done + "1E")
              .text_size(10)
              .font_medium()
              .text_color(t.done)
              .child(project),
          ),
        ),
    )
    .child(
      div()
        .truncate()
        .text_size(10.5)
        .text_color(leadRepo ? t.muted : t.blocked)
        .child(leadRepo ? `Repo: ${leadRepo}` : "Repo: missing (Lead has no repo/cwd)"),
    );
}

async function notifyLeadNewTeammate(view, sleepOpts, opts) {
  const {
    selectedAgent,
    newAddr,
    newRunId,
    leadAddr,
    leadName,
    leadAgent,
    leadRunId,
    project,
    actionVerb = "Added",
  } = opts;
  const noteBody = `[kind=note: terminal, do not reply with ack] ${actionVerb} persistent teammate ${selectedAgent} (${newAddr || selectedAgent}). Use team assign ${selectedAgent} <bead_id> to delegate work.`;
  const sendArgs = [
    "send",
    "--mode",
    "send",
    "--kind",
    "note",
    "--from",
    "human",
    ...(leadRunId ? ["--run", leadRunId] : []),
    "--json",
    "--",
    leadAddr,
    noteBody,
  ];
  let sendRes = { ok: false, data: null, error: "" };
  try {
    sendRes = await view.client.runTeamCli(sendArgs);
  } catch (e) {
    sendRes = { ok: false, data: null, error: String(e?.message || e || "Failed to notify Lead") };
  }

  if (sendRes?.ok) {
    const queued = Boolean(sendRes.data?.queued);
    notify({
      title: `${actionVerb} ${selectedAgent} to team`,
      body: queued
        ? `Queued notification for ${leadName} (busy)`
        : (newAddr ? `${newAddr} under ${leadName}` : `Under ${leadName}`),
      level: "success",
    });
    return;
  }

  const sendErr = String(sendRes?.error || sendRes?.data?.detail || "Failed to notify Lead").trim();
  await view.client.logMessage({
    from_addr: "human",
    to_addr: leadAddr,
    to_agent: leadAgent || "",
    project,
    kind: "note",
    mode: "send",
    run_id: newRunId || leadRunId || "",
    body: noteBody,
    status: "failed",
    last_error: sendErr,
  }, sleepOpts).catch(() => null);
  notify({
    title: `${actionVerb} ${selectedAgent} to team (Lead notification failed)`,
    body: sendErr,
    level: "warning",
  });
}

export function submitAddTeamAgent(view, evCx, ov, opts) {
  const {
    ovId,
    selectedAgent,
    selectedProfile,
    machine,
    leadRepo,
    leadAddr = "",
    leadName = "",
    leadAgent = "",
    leadRunId = "",
    project = "",
    asLead = false,
    notifyLead = true,
    actionVerb = "Added",
    bypassPermissions = Boolean(ov?.bypassPermissions),
    detachOnBgHost = false,
    notifyOnError = null,
    matchingPreset = null,
    presetMembers = [],
    alreadyInPreset = false,
  } = opts;
  const cleanLeadAddr = String(leadAddr || "").trim();
  const cleanRepo = String(leadRepo || "").trim();
  const args = [
    "spawn",
    selectedAgent,
    "--persistent",
    ...(asLead && !cleanLeadAddr ? ["--as-lead"] : []),
    "--on",
    machine,
    ...(cleanRepo ? ["--repo", cleanRepo] : []),
    ...(cleanLeadAddr ? ["--lead", cleanLeadAddr, "--parent", cleanLeadAddr] : []),
    ...(project ? ["--project", project] : []),
    ...(bypassPermissions ? ["--bypass-permissions"] : []),
    "--json",
  ];
  runLaunchAndFocus(view, evCx, ov, args, {
    fallbackError: opts.fallbackError || "Failed to add agent",
    spawnStepLabel: opts.spawnStepLabel || "Spawning persistent teammate...",
    focusRoom: Boolean(opts.focusRoom),
    overlayId: ovId,
    detachOnBgHost: Boolean(detachOnBgHost),
    notifyOnError,
    onSuccess: async (res, _asyncCx, sleepOpts) => {
      const newAddr = res.data?.terminal || res.data?.run?.terminal || "";
      const newRunId = res.data?.run?.id || "";

      if (matchingPreset && ov?.saveToPreset && !alreadyInPreset) {
        const nextMembers = [
          ...presetMembers,
          {
            agent: selectedAgent,
            role: selectedProfile?.role || "Member",
            count: 1,
            auto_spawn: true,
            machine: null,
            prompt: "",
          },
        ];
        try {
          await view.client.saveTeamPreset({
            ...matchingPreset,
            members: nextMembers,
          }, sleepOpts);
        } catch {
          // Best-effort preset save
        }
      }

      if (cleanLeadAddr && notifyLead) {
        await notifyLeadNewTeammate(view, sleepOpts, {
          selectedAgent,
          newAddr,
          newRunId,
          leadAddr: cleanLeadAddr,
          leadName: leadName || cleanLeadAddr,
          leadAgent,
          leadRunId,
          project,
          actionVerb,
        });
      } else {
        notify({
          title: `${actionVerb} ${selectedAgent}`,
          body: newAddr ? `${newAddr} (${machine})` : machine,
          level: "success",
        });
      }
    },
  });
}

function renderAddTeamFooter(view, t, ov, opts) {
  const { ovId, canAdd, disabledReason } = opts;
  const stepBox = renderLaunchStepProgress(t, ov, "ov-add-team");
  const footerButtons = h_flex()
    .flex_none().justify_end().gap(8)
    .child(btn(t, "ov-add-team-cancel", "Cancel", { px: 9, py: 4, textSize: 11, tooltip: "Close dialog without adding teammate", onClick: () => ovId && closeOverlay(ovId) }))
    .child(
      btn(t, "ov-add-team-submit", ov.busy ? "Adding..." : "Add to Team", {
        primary: true, disabled: !canAdd, icon: ov.busy ? "spinner" : null, px: 9, py: 4, textSize: 11,
        tooltip: disabledReason || "Spawn persistent teammate under this Lead and notify Lead",
        onClick: (_e, evCx) => {
          if (checking() || ov.busy || !canAdd) return;
          submitAddTeamAgent(view, evCx, ov, opts);
        },
      }),
    );
  return v_flex().flex_none().gap(8).when(Boolean(stepBox), (el) => el.child(stepBox)).child(footerButtons);
}

export function renderAddTeamAgentOverlay(view, _cx, t, state, ov) {
  const p = props() || {};
  const ovId = p.overlay;
  const leadTarget = p.leadTarget || {};
  const leadName = leadTarget.displayName || leadTarget.address || "Lead";
  const leadAddr = String(leadTarget.address || "").trim();
  const machine = String(leadTarget.machine || state.config?.default_machine || "local").trim() || "local";
  const project = String(leadTarget.project || "").trim();
  const leadRepo = String(leadTarget.repo || "").trim();
  const existingAgents = new Set(Array.isArray(p.existingAgents) ? p.existingAgents.filter(Boolean) : []);

  const profiles = state.agentProfiles || [];
  const filteredAddProfiles = filterProfilesBySearchAndFolder(profiles, ov);
  const groupedAddProfiles = groupProfilesByFolder(filteredAddProfiles);
  const firstUnadded = profiles.find((prof) => prof?.slug && !existingAgents.has(prof.slug));
  const selectedAgent = ov.agent || firstUnadded?.slug || profiles[0]?.slug || "";
  const selectedProfile = profiles.find((prof) => prof?.slug === selectedAgent) || null;

  const connectedMachines = machines();
  const machineDown = isMachineOffline(machine, connectedMachines);
  const offlineReasons = getLaunchOfflineReasons(state, "", machine, connectedMachines);
  const warnBanner = overlayOfflineWarning(t, "ov-add-team-offline", offlineReasons);

  const matchingPreset = project
    ? (state.teams || []).find((tm) => tm.project === project || tm.slug === project) || null
    : null;
  const presetMembers = Array.isArray(matchingPreset?.members) ? matchingPreset.members : [];
  const alreadyInPreset = Boolean(
    matchingPreset && selectedAgent && presetMembers.some((m) => m?.agent === selectedAgent),
  );
  const showSaveToPreset = Boolean(matchingPreset && selectedAgent && !alreadyInPreset);

  const canAdd = Boolean(selectedAgent && !ov.busy && state.hubOnline && !machineDown && leadRepo && leadAddr);
  const disabledReason = [
    ...offlineReasons,
    !leadRepo ? "Lead workspace repo/cwd is missing" : "",
    !selectedAgent ? "Select an agent profile" : "",
  ]
    .filter(Boolean)
    .join("; ");

  const body = v_flex()
    .id("ov-add-team-body")
    .flex_1()
    .min_h(0)
    .gap(10)
    .overflow_y_scrollbar()
    .when(Boolean(warnBanner), (el) => el.child(warnBanner))
    .child(renderAddTeamLeadCard(t, { leadName, leadAddr, machine, machineDown, project, leadRepo }))
    .child(renderAddTeamProfilesSection(ov, t, profiles, filteredAddProfiles, groupedAddProfiles, existingAgents, selectedAgent))
    .child(
      checkboxRow(
        t,
        "ov-add-team-bypass-checkbox",
        ov.bypassPermissions,
        "Bypass permissions / sandbox (override)",
        (_e, evCx) => {
          ov.bypassPermissions = !ov.bypassPermissions;
          evCx.notify();
        },
        {
          boxId: "ov-add-team-bypass-box",
          hintId: "ov-add-team-bypass-hint",
          hint: ov.bypassPermissions
            ? "Override active -- launches this agent with bypass enabled"
            : "Off by default -- follows this agent's saved config",
          tooltip: "Toggle permission/sandbox bypass override for this teammate",
        },
      ),
    )
    .when(showSaveToPreset, (el) =>
      el.child(
        checkboxRow(
          t,
          "ov-add-team-save-preset",
          ov.saveToPreset,
          `Also save '${selectedAgent}' to team preset '${matchingPreset.name}'`,
          (_e, evCx) => {
            ov.saveToPreset = !ov.saveToPreset;
            evCx.notify();
          },
          {
            boxId: "ov-add-team-save-preset-box",
            accent: t.accent,
            bgActive: t.selected,
            tooltip: `Toggle saving ${selectedAgent} into team preset ${matchingPreset.name}`,
          },
        ),
      ),
    )
    .when(Boolean(ov.launchFailure || ov.error), (el) =>
      el.child(
        renderLaunchOverlayFeedback(view, t, ov, state, {
          idPrefix: "ov-add-team",
          overlayId: ovId,
          showLaunchStep: false,
        }),
      ),
    );

  const footer = renderAddTeamFooter(view, t, ov, {
    ovId, canAdd, disabledReason, selectedAgent, selectedProfile, machine, leadRepo, leadAddr, leadName,
    leadAgent: leadTarget.agentSlug || "", leadRunId: leadTarget.run?.id || leadTarget.runId || "",
    project, matchingPreset, presetMembers, alreadyInPreset,
  });

  return overlayShell(view, t, `Add Agent to ${leadName}'s Team`, body, footer);
}
