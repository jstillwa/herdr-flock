// Team preset list pane and right-hand form/member roster editor.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { openOverlay, shared } from "herdr";
import { LAUNCH_MODES, SHARED_KEYS } from "../../constants.js";
import { btn, cancelBtn, pill, fieldLabel, inputBox, setField } from "../ui.js";
import { renderPathInput } from "../path_picker.js";
import { iconPath, truncateText, formatModelWithThinking } from "../helpers.js";
import { SEARCH_MIN_ITEMS, renderDropdown, buildAgentDropdownSections } from "../dropdown.js";
import { ensureMemberRoleInput, loadTeamIntoEditor, saveTeam, deleteTeam, cancelTeamEdit } from "./teams_tab.js";

export function renderTeamsListPane(view, t, st, teams) {
  return v_flex()
    .id("studio-teams-left")
    .w(268)
    .flex_none()
    .h_full()
    .min_h(0)
    .rounded(9)
    .border_1()
    .border_color(t.border)
    .bg(t.chrome)
    .child(
      h_flex()
        .flex_none()
        .px(12)
        .py(10)
        .justify_between()
        .border_b(1)
        .border_color(t.border)
        .child(div().text_size(12).font_semibold().child("Team Presets"))
        .child(div().text_size(11).text_color(t.dim).child(String(teams.length))),
    )
    .child(
      v_flex()
        .id("studio-teams-list-scroll")
        .flex_1()
        .min_h(0)
        .p(8)
        .gap(6)
        .overflow_y_scrollbar()
        .when(teams.length === 0, (el) =>
          el.child(div().p(12).text_size(11.5).text_color(t.dim).child("No team presets found.")),
        )
        .children(
          teams.map((tm) => {
            const active = !st.teamIsNew && st.teamSlug === tm.slug;
            const mCount = Array.isArray(tm.members) ? tm.members.length : 0;
            return v_flex()
              .id(`studio-team-card-${tm.slug}`)
              .flex_none()
              .p(9)
              .gap(4)
              .rounded(8)
              .border_1()
              .border_color(active ? t.accent : t.border)
              .bg(active ? t.selected : t.surface)
              .tooltip(`Edit team preset ${tm.name || tm.slug}`)
              .cursor_pointer()
              .hover((s) => s.bg(t.hover))
              .on_click((_e, evCx) => {
                loadTeamIntoEditor(view, tm, false);
                evCx.notify();
              })
              .child(
                h_flex()
                  .gap(6)
                  .items_center()
                  .child(
                    div()
                      .flex_1()
                      .min_w(0)
                      .truncate()
                      .text_size(12.5)
                      .font_semibold()
                      .child(tm.name || tm.slug),
                  )
                  .child(
                    div()
                      .px(5)
                      .py(1)
                      .rounded(4)
                      .bg(t.accent + "20")
                      .text_size(10)
                      .text_color(t.accent)
                      .child(tm.launch_mode || "lead"),
                  ),
              )
              .child(
                h_flex()
                  .gap(6)
                  .items_center()
                  .text_size(10.5)
                  .text_color(t.muted)
                  .child(div().text_color(t.dim).child(tm.slug))
                  .when(Boolean(tm.project), (inner) =>
                    inner.child(
                      div()
                        .px(5)
                        .py(1)
                        .rounded(4)
                        .bg(t.done + "1E")
                        .text_size(9.5)
                        .font_medium()
                        .text_color(t.done)
                        .child(tm.project),
                    ),
                  )
                  .child(div().flex_1())
                  .child(`${mCount} member${mCount === 1 ? "" : "s"}`),
              )
              .when(Boolean(tm.description), (inner) =>
                inner.child(
                  div()
                    .text_size(10.5)
                    .text_color(t.dim)
                    .truncate()
                    .child(truncateText(tm.description, 52)),
                ),
              );
          }),
        ),
    );
}

function markTeamFormDirty(st) {
  st.teamDirty = true;
  st.teamConfirmDiscard = false;
}

function formatMemberCustomSummary(existingOverride, prof) {
  if (!existingOverride) return "";
  const effHarness = existingOverride.harness || prof?.harness || "";
  const effModel = existingOverride.model || prof?.model || "";
  const effThinking = Object.prototype.hasOwnProperty.call(existingOverride, "thinking")
    ? existingOverride.thinking
    : (prof?.thinking || "");
  const summary = [effHarness, formatModelWithThinking(effModel, effThinking)].filter(Boolean).join(" / ");
  return summary ? `customized: ${summary}` : "customized";
}

function renderMemberCountControls(t, st, m, idx) {
  return h_flex()
    .gap(4)
    .flex_none()
    .items_center()
    .child(
      div()
        .id(`studio-team-mem-dec-${idx}`)
        .size(22)
        .flex()
        .items_center()
        .justify_center()
        .rounded(4)
        .border_1()
        .border_color(t.border)
        .bg(t.raised)
        .tooltip("Decrease member count")
        .cursor_pointer()
        .on_click((_e, evCx) => {
          m.count = Math.max(1, (m.count || 1) - 1);
          markTeamFormDirty(st);
          evCx.notify();
        })
        .child("-"),
    )
    .child(div().w(24).text_center().text_size(11.5).child(`x${m.count || 1}`))
    .child(
      div()
        .id(`studio-team-mem-inc-${idx}`)
        .size(22)
        .flex()
        .items_center()
        .justify_center()
        .rounded(4)
        .border_1()
        .border_color(t.border)
        .bg(t.raised)
        .tooltip("Increase member count")
        .cursor_pointer()
        .on_click((_e, evCx) => {
          m.count = (m.count || 1) + 1;
          markTeamFormDirty(st);
          evCx.notify();
        })
        .child("+"),
    );
}

function renderTeamMemberRow(t, st, m, idx, profiles = []) {
  const roleInp = st.memberRoleInputs[idx] || null;
  const teamSlug = String((st.teamIsNew ? st.teamSlugVal : st.teamSlug) || st.teamSlugVal || "").trim();
  const allOverrides = shared(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES) || {};
  const existingOverride = teamSlug ? (allOverrides[teamSlug]?.[m.agent] || null) : null;
  const prof = (profiles || []).find((p) => p.slug === m.agent) || null;
  const customBadgeText = formatMemberCustomSummary(existingOverride, prof);

  return h_flex()
    .id(`studio-team-member-row-${idx}`)
    .p(7)
    .gap(8)
    .items_center()
    .rounded(7)
    .border_1()
    .border_color(existingOverride ? t.accent + "70" : t.border)
    .bg(t.surface)
    .child(
      div()
        .id(`studio-team-mem-name-${idx}`)
        .w(96)
        .flex_none()
        .px(4)
        .py(2)
        .rounded(5)
        .truncate()
        .text_size(12)
        .font_semibold()
        .text_color(t.accent)
        .tooltip(`Customize ad-hoc harness, model, thinking, or prompt for ${m.agent} on launch`)
        .cursor_pointer()
        .hover((s) => s.bg(t.hover))
        .on_click(() =>
          openOverlay({
            mod: "team",
            kind: "dialog",
            width: 580,
            height: 640,
            props: {
              role: "overlay",
              overlayKind: "team-member-override",
              teamSlug: st.teamSlugVal || st.teamSlug || "",
              agentSlug: m.agent,
              memberRole: m.role,
              memberMachine: m.machine || "",
              baseProfile: prof,
              existingOverride,
            },
          }),
        )
        .child(m.agent),
    )
    .when(Boolean(existingOverride), (el) =>
      el.child(
        div()
          .id(`studio-team-mem-custom-${idx}`)
          .max_w(160)
          .flex_none()
          .truncate()
          .px(5)
          .py(1)
          .rounded(4)
          .bg(t.accent + "22")
          .text_size(9.5)
          .font_semibold()
          .text_color(t.accent)
          .child(customBadgeText),
      ),
    )
    .child(
      div()
        .flex_1()
        .min_w(0)
        .when(Boolean(roleInp), (el) => el.child(inputBox(t, `studio-team-mem-role-${idx}`, roleInp, { height: 28 })))
        .when(!roleInp, (el) =>
          el.child(
            div()
              .id(`studio-team-mem-role-${idx}`)
              .h(28)
              .px(8)
              .flex()
              .items_center()
              .rounded(6)
              .border_1()
              .border_color(t.border)
              .bg(t.background)
              .text_size(11.5)
              .text_color(m.role ? t.foreground : t.dim)
              .child(m.role || "Role (e.g. Implementer)"),
          ),
        ),
    )
    .child(renderMemberCountControls(t, st, m, idx))
    .child(
      pill(
        t,
        `studio-team-mem-auto-${idx}`,
        m.auto_spawn ? "auto_spawn: on" : "auto_spawn: off",
        Boolean(m.auto_spawn),
        (_e, evCx) => {
          m.auto_spawn = !m.auto_spawn;
          markTeamFormDirty(st);
          evCx.notify();
        },
        {
          tooltip: m.auto_spawn
            ? "Disable auto_spawn when launching this team"
            : "Enable auto_spawn when launching this team",
        },
      ),
    )
    .child(
      div()
        .id(`studio-team-mem-rm-${idx}`)
        .size(24)
        .flex()
        .items_center()
        .justify_center()
        .rounded(5)
        .text_color(t.muted)
        .cursor_pointer()
        .hover((s) => s.bg(t.blocked + "22").text_color(t.blocked))
        .tooltip("Remove member")
        .on_click((_e, evCx) => {
          st.teamMembers.splice(idx, 1);
          for (let k = idx; k < st.teamMembers.length; k++) {
            ensureMemberRoleInput(st, k).set_value(st.teamMembers[k].role || "");
          }
          markTeamFormDirty(st);
          evCx.notify();
        })
        .child(svg(iconPath("close")).size(11)),
    );
}

function renderTeamMembersSection(t, st, profiles) {
  return v_flex()
    .gap(6)
    .child(
      h_flex()
        .justify_between()
        .child(div().text_size(10.5).font_semibold().text_color(t.dim).child(`MEMBER ROSTER (${st.teamMembers.length})`))
        .child(div().text_size(10.5).text_color(t.dim).child("Adjust role, count, and auto_spawn")),
    )
    .when(st.teamMembers.length === 0, (el) =>
      el.child(div().p(8).rounded(6).bg(t.surface).text_size(11.5).text_color(t.dim).child("No members yet. Add agents below.")),
    )
    .children(st.teamMembers.map((m, idx) => renderTeamMemberRow(t, st, m, idx, profiles)))
    .child(
      h_flex()
        .gap(8)
        .items_center()
        .child(
          renderDropdown(t, {
            id: "studio-team-add-member-dropdown",
            open: Boolean(st.teamAddMemberMenuOpen),
            onOpenChange: (next, evCx) => {
              st.teamAddMemberMenuOpen = Boolean(next);
              evCx.notify();
            },
            triggerLabel: "+ Add member",
            width: 300,
            tooltip: "Choose an agent profile to add to this team roster",
            searchState: st.teamAddMemberSearchState,
            searchInput: st.teamAddMemberSearchInput,
            searchValue: st.teamAddMemberSearch,
            emptyText: "No matches",
            sections: buildAgentDropdownSections(profiles, {
              onSelect: (slug, evCx) => {
                const p = profiles.find((x) => x.slug === slug);
                const nextIdx = st.teamMembers.length;
                const role = p?.role || "Member";
                st.teamMembers.push({
                  agent: slug,
                  role,
                  count: 1,
                  auto_spawn: false,
                  machine: null,
                  prompt: "",
                });
                ensureMemberRoleInput(st, nextIdx).set_value(role);
                markTeamFormDirty(st);
                evCx.notify();
              },
            }),
          }),
        ),
    );
}

function renderTeamFormFields(t, state, st, profiles, machineChoices) {
  return v_flex()
    .id("studio-team-form-scroll")
    .flex_1()
    .min_h(0)
    .gap(10)
    .pr(4)
    .overflow_y_scrollbar()
    .child(
      h_flex()
        .gap(8)
        .child(
          v_flex()
            .flex_1()
            .min_w(0)
            .gap(3)
            .child(fieldLabel(t, "SLUG"))
            .when(st.teamIsNew, (inner) =>
              inner.child(inputBox(t, "studio-team-slug-input", st.teamSlugInput)),
            )
            .when(!st.teamIsNew, (inner) =>
              inner.child(
                div()
                  .id("studio-team-slug-pill")
                  .h(30)
                  .px(9)
                  .flex()
                  .items_center()
                  .rounded(6)
                  .border_1()
                  .border_color(t.border)
                  .bg(t.surface)
                  .text_size(11.5)
                  .font_semibold()
                  .text_color(t.accent)
                  .child(st.teamSlug || "(none)"),
              ),
            ),
        )
        .child(
          v_flex()
            .flex_1()
            .min_w(0)
            .gap(3)
            .child(fieldLabel(t, "NAME"))
            .child(inputBox(t, "studio-team-name-input", st.teamNameInput)),
        ),
    )
    .child(
      h_flex()
        .gap(8)
        .child(
          v_flex()
            .flex_1()
            .min_w(0)
            .gap(3)
            .child(fieldLabel(t, "PROJECT SLUG"))
            .child(inputBox(t, "studio-team-project-input", st.teamProjectInput)),
        )
        .child(
          v_flex()
            .flex_1()
            .min_w(0)
            .gap(3)
            .child(fieldLabel(t, "WORKSPACE / REPO"))
            .child(
              renderPathInput(t, {
                id: "studio-team-repo",
                inputEl: inputBox(t, "studio-team-repo-input", st.teamRepoInput),
                browseState: st.repoBrowse,
                machine: st.teamMachine || state?.config?.default_machine || "local",
                initialPath: st.teamRepoVal,
                mode: "folder",
                onSelect: (chosen) => {
                  setField(st, "teamRepoVal", st.teamRepoInput, chosen);
                  markTeamFormDirty(st);
                  st.teamError = "";
                  st.teamStatus = "";
                },
              }),
            ),
        ),
    )
    .child(
      v_flex()
        .gap(3)
        .child(fieldLabel(t, "DESCRIPTION"))
        .child(inputBox(t, "studio-team-desc-input", st.teamDescInput)),
    )
    .child(
      v_flex()
        .gap(3)
        .child(fieldLabel(t, "WHEN TO USE"))
        .child(inputBox(t, "studio-team-when-input", st.teamWhenInput)),
    )
    .child(
      h_flex()
        .flex_wrap()
        .gap(14)
        .child(
          v_flex()
            .gap(4)
            .child(div().text_size(10.5).font_semibold().text_color(t.dim).child("DEFAULT MACHINE"))
            .child(
              machineChoices.length > SEARCH_MIN_ITEMS
                ? renderDropdown(t, {
                    id: "studio-team-machine-dropdown",
                    open: Boolean(st.teamMachineMenuOpen),
                    onOpenChange: (next, evCx) => {
                      st.teamMachineMenuOpen = Boolean(next);
                      evCx.notify();
                    },
                    triggerLabel: st.teamMachine || "unset",
                    compact: true,
                    width: 240,
                    tooltip: "Select default launch machine",
                    searchState: st.teamMachineSearch,
                    items: machineChoices.map((m) => ({
                      value: m,
                      label: m || "unset",
                      tooltip: m ? `Set default launch machine to ${m}` : "Clear default machine override",
                      active: st.teamMachine === m,
                      onSelect: (evCx) => {
                        st.teamMachine = m;
                        markTeamFormDirty(st);
                        evCx.notify();
                      },
                    })),
                  })
                : h_flex()
                    .gap(5)
                    .children(
                      machineChoices.map((m) =>
                        pill(t, `studio-team-mach-${m || "unset"}`, m || "unset", st.teamMachine === m, (_e, evCx) => {
                          st.teamMachine = m;
                          markTeamFormDirty(st);
                          evCx.notify();
                        }, { tooltip: m ? `Set default launch machine to ${m}` : "Clear default machine override" }),
                      ),
                    ),
            ),
        )
        .child(
          v_flex()
            .gap(4)
            .child(div().text_size(10.5).font_semibold().text_color(t.dim).child("LAUNCH MODE"))
            .child(
              h_flex()
                .gap(5)
                .children(
                  LAUNCH_MODES.map((lm) =>
                    pill(t, `studio-team-mode-${lm.id}`, lm.label, st.teamLaunchMode === lm.id, (_e, evCx) => {
                      st.teamLaunchMode = lm.id;
                      markTeamFormDirty(st);
                      evCx.notify();
                    }, { tooltip: lm.tip }),
                  ),
                ),
            )
            .child(
              div()
                .text_size(10)
                .text_color(t.dim)
                .child(
                  st.teamLaunchMode === "team"
                    ? "All persistent agents"
                    : st.teamLaunchMode === "lead"
                      ? "Lead only"
                      : "Bead fanout",
                ),
            ),
        ),
    )
    .child(
      v_flex()
        .gap(4)
        .child(div().text_size(10.5).font_semibold().text_color(t.dim).child("LEAD AGENT"))
        .child(
          renderDropdown(t, {
            id: "studio-team-lead-dropdown",
            open: Boolean(st.teamLeadMenuOpen),
            onOpenChange: (next, evCx) => {
              st.teamLeadMenuOpen = Boolean(next);
              evCx.notify();
            },
            triggerPrefix: "Lead:",
            triggerLabel: st.teamLead || "(none)",
            width: 300,
            tooltip: "Select the Lead agent profile for this team",
            searchState: st.teamLeadSearch,
            sections: buildAgentDropdownSections(profiles, {
              includeNone: true,
              noneLabel: "(none)",
              selectedValue: st.teamLead || "",
              onSelect: (slug, evCx) => {
                st.teamLead = slug;
                markTeamFormDirty(st);
                evCx.notify();
              },
            }),
          }),
        ),
    )
    .child(renderTeamMembersSection(t, st, profiles))
    .child(
      v_flex()
        .gap(3)
        .child(fieldLabel(t, "TAGS (COMMA-SEPARATED)"))
        .child(inputBox(t, "studio-team-tags-input", st.teamTagsInput)),
    );
}

export function renderTeamEditorPane(view, t, state, st, profiles, machineChoices) {
  const hubDown = !state.hubOnline;
  return v_flex()
    .id("studio-teams-right")
    .flex_1()
    .min_w(0)
    .h_full()
    .min_h(0)
    .p(14)
    .gap(10)
    .rounded(9)
    .border_1()
    .border_color(t.border)
    .bg(t.chrome)
    .child(
      h_flex()
        .flex_none()
        .gap(8)
        .items_center()
        .child(
          div()
            .text_size(13.5)
            .font_semibold()
            .child(st.teamIsNew ? "New Team Preset" : `Team Preset: ${st.teamSlug}`),
        )
        .when(st.teamDirty, (el) =>
          el.child(
            div()
              .px(6)
              .py(2)
              .rounded(4)
              .bg(t.working + "22")
              .text_size(10)
              .font_semibold()
              .text_color(t.working)
              .child("Unsaved"),
          ),
        ),
    )
    .when(Boolean(st.teamError), (el) =>
      el.child(
        h_flex()
          .id("studio-team-error")
          .flex_none()
          .px(8)
          .py(6)
          .gap(6)
          .items_center()
          .rounded(6)
          .bg(t.blocked + "18")
          .border_1()
          .border_color(t.blocked + "50")
          .child(svg(iconPath("alert")).size(12).flex_none().text_color(t.blocked))
          .child(div().flex_1().text_size(11).text_color(t.blocked).child(st.teamError)),
      ),
    )
    .when(Boolean(st.teamStatus) && !st.teamError, (el) =>
      el.child(
        h_flex()
          .id("studio-team-status")
          .flex_none()
          .px(8)
          .py(6)
          .gap(6)
          .items_center()
          .rounded(6)
          .bg(t.done + "18")
          .border_1()
          .border_color(t.done + "50")
          .child(svg(iconPath("check")).size(12).flex_none().text_color(t.done))
          .child(div().flex_1().text_size(11).text_color(t.done).child(st.teamStatus)),
      ),
    )
    .child(renderTeamFormFields(t, state, st, profiles, machineChoices))
    .child(
      h_flex()
        .id("studio-team-footer")
        .flex_none()
        .pt(8)
        .gap(8)
        .items_center()
        .border_t(1)
        .border_color(t.border)
        .child(
          btn(t, "studio-team-save", st.teamBusy ? "Saving..." : "Save & Sync", {
            primary: true,
            disabled: hubDown || st.teamBusy,
            h: 28,
            tooltip: "Save team preset to team-hub and sync to local disk",
            onClick: (_e, evCx) => saveTeam(view, evCx),
          }),
        )
        .when(st.teamIsNew, (el) =>
          el.child(
            cancelBtn(t, "studio-team-cancel", {
              confirmDiscard: Boolean(st.teamConfirmDiscard),
              disabled: Boolean(st.teamBusy),
              tooltip: st.teamConfirmDiscard
                ? "Click again to discard unsaved team preset"
                : "Cancel creating new team preset and restore previous selection",
              onClick: (_e, evCx) => cancelTeamEdit(view, evCx, state),
            }),
          ),
        )
        .child(
          btn(t, "studio-team-launch", "Launch Team", {
            disabled: st.teamIsNew || hubDown || !st.teamSlug,
            h: 28,
            tooltip: "Open Load Team Preset dialog to launch this team",
            onClick: () =>
              openOverlay({
                mod: "team",
                kind: "dialog",
                width: 660,
                height: 740,
                props: {
                  role: "overlay",
                  overlayKind: "load-team",
                  teamSlug: st.teamSlug,
                  machine: st.teamMachine || undefined,
                },
              }),
          }),
        )
        .child(div().flex_1())
        .child(
          btn(
            t,
            "studio-team-delete",
            st.teamConfirmDelete ? "Confirm Delete?" : "Delete",
            {
              disabled: st.teamIsNew || hubDown || st.teamBusy || !st.teamSlug,
              danger: st.teamConfirmDelete,
              h: 28,
              tooltip: st.teamConfirmDelete
                ? "Click again to permanently delete this team preset"
                : "Delete this team preset from team-hub",
              onClick: (_e, evCx) => deleteTeam(view, evCx, state),
            },
          ),
        ),
    );
}
