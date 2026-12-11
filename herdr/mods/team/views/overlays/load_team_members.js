// Team preset list and member roster card for Load Team overlay.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking, openOverlay, shared, setShared } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { pill, fieldLabel } from "../ui.js";
import { clearDropdownSearch, renderSearchInputBox } from "../dropdown.js";
import { formatModelWithThinking } from "../helpers.js";

const PRESET_SEARCH_MIN_ITEMS = 4;

export function renderTeamPresetList(ov, t, teams, selectedSlug) {
  const list = Array.isArray(teams) ? teams : [];
  const query = String(ov.teamSearchVal || "").trim().toLowerCase();
  const filteredTeams = list.filter((team) => {
    if (!query) return true;
    const hay = [
      team.name || "",
      team.slug || "",
      team.project || "",
      team.launch_mode || "",
      team.description || "",
    ]
      .join(" ")
      .toLowerCase();
    return hay.includes(query);
  });
  const showSearch = Boolean(ov.teamSearchInput) && (list.length > PRESET_SEARCH_MIN_ITEMS || Boolean(query));
  if (ov.teamSearchState) {
    ov.teamSearchState._onDropdownSubmit = (evCx) => {
      if (filteredTeams.length > 0) {
        ov.team = filteredTeams[0].slug;
        ov.teamMode = "";
        ov.machineDirty = false;
        evCx?.notify?.();
      }
    };
  }
  const estHeight =
    filteredTeams.reduce((sum, tm) => sum + (tm.description ? 56 : 36), 0) +
    Math.max(0, filteredTeams.length - 1) * 4 +
    4;
  const listHeight = Math.min(180, Math.max(44, estHeight));

  return v_flex()
    .flex_none()
    .gap(5)
    .child(
      h_flex()
        .items_center()
        .justify_between()
        .child(fieldLabel(t, "TEAM PRESET"))
        .when(list.length > 0, (el) =>
          el.child(
            div()
              .id("ov-team-preset-count")
              .text_size(10)
              .text_color(t.dim)
              .child(query ? `${filteredTeams.length} of ${list.length}` : `${list.length}`),
          ),
        ),
    )
    .when(showSearch, (el) =>
      el.child(
        renderSearchInputBox(t, "ov-team-search", ov.teamSearchInput).on_key_down((e, evCx) => {
          const k = String(e?.key || "").toLowerCase();
          if (k === "escape" && query) {
            clearDropdownSearch(ov.teamSearchState, ov.teamSearchInput, () => {
              ov.teamSearchVal = "";
            }, evCx);
            ov.teamSearchInput?.focus?.();
            evCx?.notify?.();
            evCx?.stop_propagation?.();
          }
        }),
      ),
    )
    .when(list.length === 0, (inner) =>
      inner.child(div().text_size(12).text_color(t.dim).child("No team presets available.")),
    )
    .when(list.length > 0 && filteredTeams.length === 0, (inner) =>
      inner.child(div().id("ov-team-preset-empty").text_size(11.5).text_color(t.dim).child("No matches")),
    )
    .when(filteredTeams.length > 0, (inner) =>
      inner.child(
        v_flex()
          .id("ov-team-preset-list")
          .flex_none()
          .h(listHeight)
          .gap(4)
          .pr(2)
          .overflow_y_scrollbar()
          .children(
            filteredTeams.map((team) => {
              const active = selectedSlug === team.slug;
              return v_flex()
                .id(`ov-team-${team.slug}`)
                .flex_none()
                .px(8)
                .py(5)
                .gap(2)
                .rounded(7)
                .border_1()
                .border_color(active ? t.accent : t.border)
                .bg(active ? t.selected : t.surface)
                .tooltip(`Select team preset ${team.name || team.slug}`)
                .cursor_pointer()
                .hover((s) => s.bg(t.hover))
                .on_click((_e, evCx) => {
                  ov.team = team.slug;
                  ov.teamMode = "";
                  ov.machineDirty = false;
                  evCx.notify();
                })
                .child(
                  h_flex()
                    .gap(6)
                    .items_center()
                    .child(div().flex_1().min_w(0).truncate().text_size(12).font_semibold().child(team.name || team.slug))
                    .when(Boolean(team.project), (el) =>
                      el.child(
                        div()
                          .px(5)
                          .py(1)
                          .rounded(4)
                          .bg(t.done + "20")
                          .text_size(10)
                          .font_medium()
                          .text_color(t.done)
                          .child(team.project),
                      ),
                    )
                    .child(
                      div()
                        .px(5)
                        .py(1)
                        .rounded(4)
                        .bg(t.accent + "20")
                        .text_size(10)
                        .text_color(t.accent)
                        .child(team.launch_mode || "lead"),
                    ),
                )
                .when(Boolean(team.description), (d) =>
                  d.child(div().text_size(10.5).text_color(t.muted).truncate().child(team.description)),
                );
            }),
          ),
      ),
    );
}

export function renderTeamRosterCard(t, preset, profilesBySlug, teamOverrides = {}, selectedMachine = "") {
  const hasOverrides = Object.keys(teamOverrides).length > 0;
  return v_flex()
    .px(8)
    .py(5)
    .gap(3)
    .rounded(7)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .child(
      h_flex()
        .items_center()
        .justify_between()
        .child(fieldLabel(t, "MEMBER ROSTER"))
        .when(hasOverrides, (el) =>
          el.child(
            pill(
              t,
              "ov-team-reset-overrides",
              "Reset overrides",
              false,
              (_e, evCx) => {
                if (checking()) return;
                const current = shared(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES) || {};
                if (current[preset.slug]) {
                  const next = { ...current };
                  delete next[preset.slug];
                  setShared(SHARED_KEYS.TEAM_LAUNCH_OVERRIDES, next);
                }
                evCx.notify();
              },
              {
                px: 6,
                py: 2,
                textSize: 10,
                tooltip: "Clear all ad-hoc member overrides for this team",
              },
            ),
          ),
        ),
    )
    .children(
      (preset.members || []).map((m, idx) => {
        const prof = profilesBySlug[m.agent] || null;
        const memberOv = teamOverrides[m.agent] || null;
        const effHarness = memberOv?.harness || prof?.harness || "";
        const effModel = memberOv?.model || prof?.model || "";
        const effThinking =
          memberOv && Object.prototype.hasOwnProperty.call(memberOv, "thinking")
            ? memberOv.thinking
            : (prof?.thinking || "");
        const effBypass =
          memberOv && typeof memberOv.bypass_permissions === "boolean"
            ? memberOv.bypass_permissions
            : Boolean(prof?.bypass_permissions);
        const effRole = memberOv?.role || m.role || prof?.role || "Member";
        const ovMachine = String(memberOv?.machine || "").trim();
        const effMachine = (ovMachine && ovMachine !== "default")
          ? ovMachine
          : (selectedMachine || String(m.machine || "").trim() || preset?.default_machine || "local");
        const hasMachineOverride = Boolean(ovMachine && ovMachine !== "default");
        const mh = [effHarness, formatModelWithThinking(effModel, effThinking)].filter(Boolean).join(" / ");
        return h_flex()
          .id(`ov-team-member-${idx}`)
          .gap(6)
          .px(7)
          .py(4)
          .items_center()
          .rounded(6)
          .bg(t.surface)
          .border_1()
          .border_color(memberOv ? t.accent + "70" : t.border)
          .text_size(11.5)
          .tooltip(`Click to customize ${m.agent} harness, model, thinking, or prompt for this launch`)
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
                teamSlug: preset.slug,
                agentSlug: m.agent,
                memberRole: m.role || "",
                memberMachine: m.machine || "",
                baseProfile: prof,
                existingOverride: memberOv,
              },
            }),
          )
          .child(div().flex_none().font_semibold().child(m.agent))
          .child(
            div()
              .max_w(220)
              .truncate()
              .px(5)
              .py(1)
              .rounded(4)
              .bg(t.accent + "20")
              .text_size(10)
              .text_color(t.accent)
              .child(effRole),
          )
          .child(div().flex_none().text_color(t.dim).child(`x${m.count || 1}`))
          .when(effBypass, (el) =>
            el.child(
              div()
                .id(`ov-team-member-${idx}-bypass`)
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
          .when(Boolean(memberOv), (el) =>
            el.child(
              div()
                .id(`ov-team-member-${idx}-custom`)
                .px(5)
                .py(1)
                .rounded(4)
                .bg(t.accent + "24")
                .text_size(9.5)
                .font_semibold()
                .text_color(t.accent)
                .child("customized"),
            ),
          )
          .when(Boolean(effMachine), (el) =>
            el.child(
              div()
                .id(`ov-team-member-${idx}-machine`)
                .px(5)
                .py(1)
                .rounded(4)
                .bg(hasMachineOverride ? t.accent + "20" : t.background)
                .border_1()
                .border_color(hasMachineOverride ? t.accent + "50" : t.border)
                .text_size(9.5)
                .font_medium()
                .text_color(hasMachineOverride ? t.accent : t.muted)
                .child(effMachine),
            ),
          )
          .when(Boolean(mh), (mhEl) =>
            mhEl.child(div().ml_auto().flex_none().text_size(10.5).text_color(t.muted).child(mh)),
          );
      }),
    );
}
