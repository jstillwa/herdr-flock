// Quick-launch and footer action sections for Task Detail (bead-detail) overlay.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { closeOverlay, checking, openOverlay } from "herdr";
import { btn, fieldLabel, isBusyKey, runBusyKey } from "../ui.js";
import {
  focusAgentInRoom,
  openReviewCockpit,
  isVerificationPassing,
  truncateText,
  previewBranchMerge,
  mergeBranch,
} from "../helpers.js";
import { renderDropdown, buildAgentDropdownSections } from "../dropdown.js";
import { renderMachinePicker, runLaunchAndFocus } from "./shell.js";

export function renderLatestHandoffSection(t, latestHandoff) {
  if (!latestHandoff) return null;
  const ver = latestHandoff.verification || {};
  const verPassed = isVerificationPassing(latestHandoff);
  const hasVerCmd = Boolean(typeof ver.cmd === "string" && ver.cmd.trim());
  const files = Array.isArray(latestHandoff.files) ? latestHandoff.files : [];
  const artifacts = Array.isArray(latestHandoff.artifacts) ? latestHandoff.artifacts : [];
  return v_flex()
    .id("ov-bead-handoff")
    .gap(5)
    .child(fieldLabel(t, "LATEST HANDOFF", { size: 11 }))
    .child(
      v_flex()
        .p(8)
        .gap(5)
        .rounded(6)
        .bg(t.surface)
        .border_1()
        .border_color(t.border)
        .child(
          h_flex()
            .flex_wrap()
            .gap(6)
            .items_center()
            .child(
              div()
                .px(5)
                .py(1)
                .rounded(4)
                .bg(t.raised)
                .border_1()
                .border_color(t.border)
                .text_size(10.5)
                .text_color(t.foreground)
                .child(`outcome: ${latestHandoff.outcome || "review"}`),
            )
            .child(
              div()
                .id("ov-bead-handoff-verify")
                .px(5)
                .py(1)
                .rounded(4)
                .bg((verPassed ? t.done : t.working) + "18")
                .text_size(10.5)
                .font_semibold()
                .text_color(verPassed ? t.done : t.working)
                .child(
                  hasVerCmd
                    ? `${verPassed ? "verified" : "verify failed"}: ${ver.cmd} (exit ${ver.exit_code ?? "?"})`
                    : "unverified",
                ),
            ),
        )
        .when(files.length > 0, (d) =>
          d.child(div().text_size(11).text_color(t.foreground).child(`Files: ${files.join(", ")}`)),
        )
        .when(artifacts.length > 0, (d) =>
          d.child(div().text_size(11).text_color(t.muted).child(`Artifacts: ${artifacts.join(", ")}`)),
        )
        .when(Boolean(latestHandoff.next), (d) =>
          d.child(div().text_size(11).text_color(t.muted).child(`Next: ${latestHandoff.next}`)),
        ),
    );
}

export function renderQuickLaunchSection(view, ov, t, {
  beadId,
  machineChoices,
  selectedMachine,
  availAgents,
  selectedAgent,
  teams,
  selectedTeam,
  selectedTeamObj,
  canSpawn,
}) {
  const spawnBusy = Boolean(ov.busy && ov.launchStep);
  return v_flex()
    .p(10)
    .gap(7)
    .rounded(7)
    .bg(t.surface)
    .border_1()
    .border_color(t.border)
    .child(fieldLabel(t, "ASSIGNEE & LAUNCH"))
    .child(
      h_flex()
        .flex_wrap()
        .gap(5)
        .items_center()
        .child(div().text_size(11).text_color(t.muted).child("Machine:"))
        .child(
          renderMachinePicker(
            t,
            "ov-bead-mach",
            machineChoices,
            selectedMachine,
            [],
            (m, evCx) => {
              ov.quickMachine = m;
              evCx.notify();
            },
            {
              showOffline: false,
              px: 7,
              py: 3,
              rounded: 5,
              textSize: 11,
              gap: 5,
              inactiveBg: t.raised,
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
      h_flex()
        .flex_wrap()
        .gap(6)
        .items_center()
        .child(div().text_size(11).text_color(t.muted).child("Agent:"))
        .child(
          renderDropdown(t, {
            id: "ov-bead-agent-dropdown",
            open: Boolean(ov.agentMenuOpen),
            onOpenChange: (next, evCx) => {
              ov.agentMenuOpen = Boolean(next);
              evCx.notify();
            },
            triggerLabel: selectedAgent,
            compact: true,
            width: 280,
            tooltip: "Select agent profile to spawn on this bead",
            searchState: ov.agentSearch,
            sections: buildAgentDropdownSections(availAgents, {
              selectedValue: selectedAgent,
              onSelect: (slug, evCx) => {
                ov.quickAgent = slug;
                evCx.notify();
              },
            }),
          }),
        )
        .child(
          btn(t, "ov-bead-spawn-btn", spawnBusy ? "Spawning..." : `Spawn on ${selectedMachine}`, {
            primary: true, disabled: !canSpawn, icon: spawnBusy ? "spinner" : null, px: 9, py: 4, textSize: 11,
            tooltip: `Spawn ${selectedAgent} on ${selectedMachine} for ${beadId}`,
            onClick: (_e, evCx) => runLaunchAndFocus(view, evCx, ov, ["spawn", selectedAgent, beadId, "--on", selectedMachine, "--json"], { fallbackError: "Spawn failed", spawnStepLabel: `Spawning ${selectedAgent}...` }),
          }),
        ),
    )
    .when(teams.length > 0, (inner) =>
      inner.child(
        h_flex()
          .flex_wrap()
          .gap(6)
          .items_center()
          .child(div().text_size(11).text_color(t.muted).child("Load Team Preset:"))
          .child(
            renderDropdown(t, {
              id: "ov-bead-team-dropdown",
              open: Boolean(ov.teamMenuOpen),
              onOpenChange: (next, evCx) => {
                ov.teamMenuOpen = Boolean(next);
                evCx.notify();
              },
              triggerLabel: selectedTeamObj ? (selectedTeamObj.name || selectedTeamObj.slug) : selectedTeam,
              compact: true,
              width: 280,
              tooltip: "Select team preset to launch for this bead",
              searchState: ov.teamSearch,
              sections: [
                {
                  heading: "TEAM PRESETS",
                  items: teams.map((tm) => ({
                    value: tm.slug,
                    label: tm.name || tm.slug,
                    sublabel: tm.description ? truncateText(tm.description, 44) : tm.slug,
                    badge: tm.launch_mode || "lead",
                    tooltip: `Select team preset ${tm.name || tm.slug}`,
                    active: selectedTeam === tm.slug,
                    onSelect: (evCx) => {
                      ov.quickTeam = tm.slug;
                      evCx.notify();
                    },
                  })),
                },
              ],
            }),
          )
          .child(
            btn(t, "ov-bead-launch-team", spawnBusy ? "Launching..." : "Launch Team", {
              disabled: !canSpawn || !selectedTeam, icon: spawnBusy ? "spinner" : null, px: 9, py: 4, textSize: 11,
              tooltip: `Launch team preset ${selectedTeam} on ${selectedMachine} for ${beadId}`,
              onClick: (_e, evCx) => runLaunchAndFocus(view, evCx, ov, ["teams", "launch", selectedTeam, beadId, "--on", selectedMachine, "--json"], { fallbackError: "Team launch failed", spawnStepLabel: `Launching team ${selectedTeam}...` }),
            }),
          ),
      ),
    );
}

export function renderFooterActions(view, ov, t, _state, {
  ovId,
  beadId,
  bead = null,
  liveTermAddr,
  linkedRun,
  canMerge,
  hasOpenKids,
  idCtx,
  canSaveTemplate = false,
}) {
  const mergeArmed = Boolean(
    linkedRun?.branch &&
    ov.confirmMergeBranch === linkedRun.branch &&
    ov.confirmMergeInfo,
  );
  const mergingBusy = isBusyKey(ov, "merge", "busyKeys");
  const mergeStep = ov.mergeStep || "";
  return h_flex()
    .flex_none()
    .gap(8)
    .items_center()
    .when(Boolean(liveTermAddr), (el) =>
      el.child(
        btn(t, "ov-bead-open-room", "Open Room", {
          px: 9,
          py: 4,
          textSize: 11,
          tooltip: "Focus live terminal working on this bead in Room",
          onClick: (_e, evCx) => {
            focusAgentInRoom(liveTermAddr, evCx);
            if (ovId) closeOverlay(ovId);
          },
        }),
      ),
    )
    .when(canSaveTemplate, (el) =>
      el.child(
        btn(t, "ov-bead-save-runbook", "Save as Template", {
          px: 9,
          py: 4,
          textSize: 11,
          tooltip: "Save this epic and its bead dependency tree as a reusable runbook template",
          onClick: () =>
            openOverlay({
              mod: "team",
              kind: "dialog",
              width: 560,
              height: 540,
              props: {
                role: "overlay",
                overlayKind: "save-runbook",
                epicId: beadId,
                title: bead?.title || "",
                description: bead?.description || "",
              },
            }),
        }),
      ),
    )
    .when(Boolean(linkedRun?.worktree || (linkedRun?.branch && linkedRun?.repo)), (el) =>
      el.child(
        btn(t, "ov-bead-review-cockpit", "Review & Merge", {
          disabled: !canMerge && !linkedRun?.worktree,
          px: 9,
          py: 4,
          textSize: 11,
          tooltip: "Open Review & Merge cockpit with file list, hunks, line comments, and overlap warnings",
          onClick: () => openReviewCockpit(beadId, linkedRun?.id || ""),
        }),
      ),
    )
    .when(Boolean(linkedRun?.branch && linkedRun?.repo), (el) =>
      el.child(
        btn(
          t,
          "ov-bead-merge-branch",
          mergingBusy
            ? (mergeStep === "merge" ? "Merging branch..." : "Checking merge...")
            : (mergeArmed ? `Confirm merge (${ov.confirmMergeInfo.commitCount})` : "Merge Branch"),
          {
            disabled: !canMerge || mergingBusy,
            loading: mergingBusy,
            px: 9,
            py: 4,
            textSize: 11,
            tooltip: mergeArmed
              ? `Confirm git merge --no-ff ${ov.confirmMergeInfo.branch} into ${ov.confirmMergeInfo.currentBranch} (${ov.confirmMergeInfo.commitCount} commit(s))`
              : (linkedRun?.branch
                ? `Preview and confirm merging ${linkedRun.branch} into current branch`
                : "No branch linked to merge"),
            onClick: (_e, evCx) => {
              if (checking() || ov.busy || mergingBusy) return;
              const branch = String(linkedRun?.branch || "").trim();
              const confirmInfo = mergeArmed ? ov.confirmMergeInfo : null;
              if (!confirmInfo) {
                ov.confirmMergeBranch = "";
                ov.confirmMergeInfo = null;
              }
              runBusyKey(
                evCx,
                ov,
                "merge",
                {
                  setKey: "busyKeys",
                  errorKey: "error",
                  statusKey: "status",
                  detachOnBgHost: true,
                  client: view.client,
                  notifyOnError: (errMsg) => ({
                    title: `Merge failed (${beadId})`,
                    body: errMsg,
                    level: "error",
                  }),
                  onStart: () => {
                    ov.mergeStep = confirmInfo ? "merge" : "preview";
                  },
                  onFinally: () => {
                    ov.mergeStep = "";
                  },
                },
                async (_asyncCx, sleepOpts) => {
                  try {
                    if (!confirmInfo) {
                      const preview = await previewBranchMerge(linkedRun, idCtx);
                      if (!preview.ok) {
                        throw new Error(preview.error);
                      }
                      ov.confirmMergeBranch = branch;
                      ov.confirmMergeInfo = preview;
                      return;
                    }
                    const merged = await mergeBranch(linkedRun, branch, idCtx);
                    ov.confirmMergeBranch = "";
                    ov.confirmMergeInfo = null;
                    if (!merged.ok) {
                      throw new Error(merged.error);
                    }
                    ov.status = `Merged ${merged.branch} -> ${confirmInfo.currentBranch}. Click Done above to close ${beadId}.`;
                    if (typeof view.refreshHubAfterMutation === "function") {
                      await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
                    } else {
                      view.bumpRefresh();
                    }
                  } catch (e) {
                    ov.confirmMergeBranch = "";
                    ov.confirmMergeInfo = null;
                    throw e;
                  }
                },
              );
            },
          },
        ),
      ),
    )
    .child(div().flex_1())
    .when(hasOpenKids, (el) =>
      el.child(
        div()
          .id("ov-bead-open-children-note")
          .text_size(11)
          .text_color(t.muted)
          .child("Close open children first"),
      ),
    )
    .child(btn(t, "ov-bead-close", "Close", { px: 9, py: 4, textSize: 11, tooltip: "Close bead detail dialog", onClick: () => ovId && closeOverlay(ovId) }));
}
