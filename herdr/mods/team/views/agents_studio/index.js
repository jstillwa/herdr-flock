// Agents & Teams Studio entrypoint, state initialization, and top header.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex, InputState, EditorState } from "gpui-base";
import { theme, settings, shared, setShared } from "herdr";
import { SHARED_KEYS, SENTINELS } from "../../constants.js";
import {
  btn,
  refreshIconBtn,
  offlineBanner,
  statusFeedbackBanner,
  bindField,
  createAsyncHydrator,
} from "../ui.js";
import { createPathBrowseState } from "../path_picker.js";
import { createDropdownSearchState } from "../dropdown.js";
import { hasHubFeature, iconPath, summonShepherd, isShepherdBusy } from "../helpers.js";
import { loadAgentIntoEditor } from "../agent_editor.js";
import { syncHosts, renderAgentsSubtab } from "./agents_tab.js";
import { openExportRoomodes } from "./roomodes_panel.js";
import {
  ensureMemberRoleInput,
  loadTeamIntoEditor,
  makeTeamLoadKey,
  renderTeamsSubtab,
} from "./teams_tab.js";

export function syntaxTheme(t) {
  return {
    keyword: t.ansi5,
    string: t.ansi2,
    comment: t.dim,
    function: t.ansi4,
    type: t.ansi3,
    number: t.ansi1,
    constant: t.ansi6,
  };
}

export function bindStudioInput(obj, valKey, placeholder, onEdit = null) {
  const inp = InputState.new({ placeholder, value: "" });
  return bindField(obj, valKey, inp, {
    onChange: onEdit ? (next) => onEdit(next) : null,
  });
}

export function initStudioState(view) {
  const t = theme();
  const s = settings();

  const st = {
    busy: false,
    error: "",
    status: "",

    agentSearchText: "",
    agentFilterFolder: SENTINELS.ALL,
    agentFolderFilterOpen: false,
    collapsedFolders: new Set(),
    selectedAgentSlug: "",
    lastSelectReqKey: "",
    lastTeamSelectReqKey: "",

    roomodesMode: "",
    roomodesYaml: "",
    roomodesHarness: "claude",
    roomodesModel: "sonnet",

    teamHasLoaded: false,
    teamIsNew: false,
    teamDirty: false,
    teamBusy: false,
    teamLoadSeq: 0,
    teamError: "",
    teamStatus: "",
    teamConfirmDelete: false,
    teamConfirmDiscard: false,
    teamSlug: "",
    teamPrevSlug: "",
    teamSlugVal: "",
    teamNameVal: "",
    teamProjectVal: "",
    teamRepoVal: "",
    teamDescVal: "",
    teamWhenVal: "",
    teamTagsVal: "",
    teamMachine: view?.client?.config?.default_machine || "local",
    teamMachineMenuOpen: false,
    teamLaunchMode: "lead",
    teamLead: "planner",
    teamLeadMenuOpen: false,
    teamAddMemberMenuOpen: false,
    teamAddMemberSearch: "",
    teamMembers: [],
    memberRoleInputs: [],
    repoBrowse: createPathBrowseState(),
  };

  st.agentSearchState = createDropdownSearchState({
    target: st,
    key: "agentSearchText",
    placeholder: "Filter agents...",
  });
  st.agentSearchInput = st.agentSearchState.input;
  st.folderFilterSearch = createDropdownSearchState({ placeholder: "Search folders..." });
  st.teamLeadSearch = createDropdownSearchState({ placeholder: "Search lead agents..." });
  st.teamAddMemberSearchState = createDropdownSearchState({
    target: st,
    key: "teamAddMemberSearch",
    placeholder: "Search agents...",
  });
  st.teamAddMemberSearchInput = st.teamAddMemberSearchState.input;
  st.teamMachineSearch = createDropdownSearchState({ placeholder: "Search machines..." });
  st.roomodesModelInput = bindStudioInput(st, "roomodesModel", "sonnet");
  st.roomodesModelInput.set_value("sonnet");

  st.roomodesEditor = bindField(
    st,
    "roomodesYaml",
    EditorState.new({
      language: "yaml",
      value: "",
      soft_wrap: true,
      line_numbers: true,
      readonly: false,
      font_family: s.font_family,
      font_size: 12,
      syntax: syntaxTheme(t),
    }),
  );
  st._teamHydrator = createAsyncHydrator(
    (_view, team, isNew = false) => makeTeamLoadKey(team, isNew),
    (viewArg, team, isNew = false, opts = {}, _asyncCx = null) => {
      const loadOpts = opts && typeof opts === "object" && !("sleep" in opts) && !("notify" in opts) ? opts : {};
      loadTeamIntoEditor(viewArg, team, isNew, loadOpts);
    },
  );

  const markTeamDirty = () => {
    st.teamDirty = true;
    st.teamConfirmDiscard = false;
    st.teamError = "";
    st.teamStatus = "";
  };
  st.teamSlugInput = bindStudioInput(st, "teamSlugVal", "team-slug (a-z, 0-9, -)", markTeamDirty);
  st.teamNameInput = bindStudioInput(st, "teamNameVal", "Team Display Name", markTeamDirty);
  st.teamProjectInput = bindStudioInput(st, "teamProjectVal", "project-slug (optional)", markTeamDirty);
  st.teamRepoInput = bindStudioInput(st, "teamRepoVal", "/path/to/repo (optional)", markTeamDirty);
  st.teamDescInput = bindStudioInput(st, "teamDescVal", "Short team description...", markTeamDirty);
  st.teamWhenInput = bindStudioInput(st, "teamWhenVal", "When to launch this team preset...", markTeamDirty);
  st.teamTagsInput = bindStudioInput(st, "teamTagsVal", "Comma-separated tags (optional)", markTeamDirty);

  for (let i = 0; i < 12; i++) {
    ensureMemberRoleInput(st, i);
  }

  view.studio = st;
  return st;
}

export function renderAgentsStudio(view, cx, t, state) {
  const st = view.studio;
  if (!st) {
    return div().p(16).text_size(12).text_color(t.dim).child("Studio not initialized.");
  }

  const studioTab = shared(SHARED_KEYS.STUDIO_TAB) === "teams" ? "teams" : "agents";
  const hubDown = !state.hubOnline;

  const tabBtn = (id, key, label) => {
    const active = studioTab === key;
    return div()
      .id(id)
      .px(10)
      .py(4)
      .rounded(5)
      .text_size(11.5)
      .font_medium()
      .tooltip(key === "agents" ? "Manage saved agent profiles" : "Manage saved team presets")
      .cursor_pointer()
      .when(active, (el) => el.bg(t.selected).text_color(t.foreground))
      .when(!active, (el) => el.text_color(t.muted).hover((s) => s.text_color(t.foreground)))
      .on_click(() => setShared(SHARED_KEYS.STUDIO_TAB, key))
      .child(label);
  };

  return v_flex()
    .id("team-panel-agents-studio")
    .size_full()
    .min_h(0)
    .bg(t.canvas)
    .text_color(t.foreground)
    .child(
      h_flex()
        .id("studio-header")
        .flex_none()
        .h(44)
        .px(16)
        .gap(10)
        .items_center()
        .bg(t.chrome)
        .border_b(1)
        .border_color(t.border)
        .child(svg(iconPath("agents")).size(15).flex_none().text_color(t.accent))
        .child(div().text_size(14.5).font_semibold().child("Agents & Teams"))
        .child(
          h_flex()
            .id("studio-subtabs")
            .p(2)
            .gap(2)
            .rounded(7)
            .bg(t.background)
            .border_1()
            .border_color(t.border)
            .child(tabBtn("studio-tab-agents", "agents", "Agents"))
            .child(tabBtn("studio-tab-teams", "teams", "Teams")),
        )
        .child(div().flex_1())
        .when(studioTab === "agents", (el) => {
          const hasAgentsConvert = hasHubFeature(state, "agents_convert");
          return el
            .child(
              btn(t, "st-shepherd-agent", "Draft with Shepherd", {
                disabled: isShepherdBusy(view),
                h: 28,
                tooltip: "Start /grill-me workflow with Shepherd to draft a new agent profile",
                onClick: (_e, evCx) => summonShepherd(view, evCx, { workflow: "agent" }),
              }),
            )
            .child(
              btn(t, "studio-btn-new-agent", "+ New agent", {
                primary: true,
                disabled: hubDown,
                h: 28,
                tooltip: "Open blank agent profile editor",
                onClick: (_e, evCx) => {
                  st.roomodesMode = "";
                  const prefillFolder =
                    st.agentFilterFolder &&
                    st.agentFilterFolder !== SENTINELS.ALL &&
                    st.agentFilterFolder !== SENTINELS.UNGROUPED
                      ? st.agentFilterFolder
                      : "";
                  loadAgentIntoEditor(view, prefillFolder ? { folder: prefillFolder } : null, true);
                  evCx.notify();
                },
              }),
            )
            .when(hasAgentsConvert, (row) =>
              row
                .child(
                  btn(t, "studio-btn-import-roomodes", "Import .roomodes", {
                    disabled: hubDown || st.busy,
                    h: 28,
                    tooltip: "Paste Roo Code .roomodes YAML to import agent profiles",
                    onClick: (_e, evCx) => {
                      st.roomodesYaml = "";
                      st.roomodesEditor.set_value("");
                      st.roomodesMode = "import";
                      st.error = "";
                      st.status = "";
                      evCx.notify();
                    },
                  }),
                )
                .child(
                  btn(t, "studio-btn-export-roomodes", "Export .roomodes", {
                    disabled: hubDown || st.busy,
                    h: 28,
                    tooltip: "Export saved agent profiles as Roo Code .roomodes YAML",
                    onClick: (_e, evCx) => openExportRoomodes(view, evCx),
                  }),
                ),
            );
        })
        .when(studioTab === "teams", (el) =>
          el
            .child(
              btn(t, "st-shepherd-team", "Design with Shepherd", {
                disabled: isShepherdBusy(view),
                h: 28,
                tooltip: "Start /grill-me workflow with Shepherd to design a team preset",
                onClick: (_e, evCx) => summonShepherd(view, evCx, { workflow: "team" }),
              }),
            )
            .child(
              btn(t, "studio-btn-new-team", "+ New team", {
                primary: true,
                disabled: hubDown,
                h: 28,
                tooltip: "Open blank team preset editor",
                onClick: (_e, evCx) => {
                  loadTeamIntoEditor(view, null, true);
                  evCx.notify();
                },
              }),
            ),
        )
        .child(
          btn(t, "studio-btn-sync-hosts", st.busy ? "Syncing..." : "Sync hosts", {
            disabled: hubDown || st.busy,
            h: 28,
            tooltip: "Download agent profiles and team presets from team-hub to local disk",
            onClick: (_e, evCx) => syncHosts(view, evCx),
          }),
        )
        .child(refreshIconBtn(view, t, "studio-btn-refresh", { tooltip: "Refresh agent profiles and team presets from hub" })),
    )
    .when(hubDown, (el) =>
      el.child(
        offlineBanner(
          t,
          "studio-offline-banner",
          state.offlineReason || "team-hub is unreachable",
          (_e, evCx) => view.forceRefresh(evCx),
        ),
      ),
    )
    .when(Boolean(st.error || st.status), (el) =>
      el.child(statusFeedbackBanner(t, "studio-feedback-banner", st.error, st.status)),
    )
    .when(studioTab === "agents", (el) => el.child(renderAgentsSubtab(view, cx, t, state)))
    .when(studioTab === "teams", (el) => el.child(renderTeamsSubtab(view, cx, t, state)));
}
