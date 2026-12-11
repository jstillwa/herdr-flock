// Teams sub-tab state, persistence actions, and two-pane container.

import { h_flex, InputState } from "gpui-base";
import { checking, shared } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { setField, runBusy } from "../ui.js";
import { collectMachineChoices } from "../helpers.js";
import { renderTeamsListPane, renderTeamEditorPane } from "./team_form.js";

const SLUG_RE = /^[a-z0-9-]{1,32}$/;

export function ensureMemberRoleInput(st, idx) {
  if (st.memberRoleInputs[idx]) return st.memberRoleInputs[idx];
  const inp = InputState.new({ placeholder: "Role (e.g. Implementer)", value: "" });
  inp.on("change", (_e, evCx) => {
    const member = st.teamMembers[idx];
    if (!member) return;
    const next = inp.value();
    if (next === (member.role || "")) return;
    member.role = next;
    st.teamDirty = true;
    st.teamConfirmDiscard = false;
    st.teamError = "";
    st.teamStatus = "";
    evCx.notify();
  });
  st.memberRoleInputs[idx] = inp;
  return inp;
}

export function makeTeamLoadKey(team, isNew = false) {
  const tm = team || {};
  return `${tm.slug || ""}::${Boolean(isNew)}::${JSON.stringify(tm)}`;
}

export function loadTeamIntoEditor(view, team, isNew = false, opts = {}) {
  const st = view.studio;
  if (!st) return;
  if (!st.teamIsNew && st.teamSlug) {
    st.teamPrevSlug = st.teamSlug;
  }
  st._teamHydrator?.clear();
  st.teamLoadSeq = (st.teamLoadSeq || 0) + 1;
  st.teamBusy = false;
  st.teamIsNew = Boolean(isNew);
  st.teamHasLoaded = !isNew && Boolean(team?.slug);
  st.teamConfirmDelete = false;
  st.teamConfirmDiscard = false;
  st.teamDirty = false;
  if (!opts.preserveFeedback) {
    st.teamError = "";
    st.teamStatus = "";
  }

  if (isNew) {
    st.teamSlug = "";
    setField(st, "teamSlugVal", st.teamSlugInput, "");
    setField(st, "teamNameVal", st.teamNameInput, "");
    setField(st, "teamProjectVal", st.teamProjectInput, "");
    setField(st, "teamRepoVal", st.teamRepoInput, "");
    setField(st, "teamDescVal", st.teamDescInput, "");
    setField(st, "teamWhenVal", st.teamWhenInput, "");
    setField(st, "teamTagsVal", st.teamTagsInput, "");
    st.teamMachine = view?.client?.config?.default_machine || "local";
    st.teamLaunchMode = "lead";
    st.teamLead = "planner";
    st.teamLeadMenuOpen = false;
    st.teamAddMemberMenuOpen = false;
    st.teamMembers = [
      { agent: "planner", role: "Lead", count: 1, auto_spawn: true, machine: null, prompt: "" },
      { agent: "coder", role: "Implementer", count: 1, auto_spawn: false, machine: null, prompt: "" },
    ];
  } else {
    const tm = team || {};
    st.teamSlug = String(tm.slug || "");
    if (st.teamSlug) st.teamPrevSlug = st.teamSlug;
    setField(st, "teamSlugVal", st.teamSlugInput, st.teamSlug);
    setField(st, "teamNameVal", st.teamNameInput, tm.name || st.teamSlug);
    setField(st, "teamProjectVal", st.teamProjectInput, tm.project || "");
    setField(st, "teamRepoVal", st.teamRepoInput, tm.repo || "");
    setField(st, "teamDescVal", st.teamDescInput, tm.description || "");
    setField(st, "teamWhenVal", st.teamWhenInput, tm.when_to_use || "");
    setField(
      st,
      "teamTagsVal",
      st.teamTagsInput,
      Array.isArray(tm.tags) ? tm.tags.join(", ") : "",
    );
    st.teamMachine = tm.default_machine === null || tm.default_machine === undefined ? "" : String(tm.default_machine);
    st.teamLaunchMode =
      tm.launch_mode === "team" || tm.launch_mode === "fanout" || tm.launch_mode === "lead"
        ? tm.launch_mode
        : "lead";
    st.teamLead = tm.lead === null || tm.lead === undefined ? "" : String(tm.lead);
    st.teamLeadMenuOpen = false;
    st.teamAddMemberMenuOpen = false;
    st.teamMembers = (Array.isArray(tm.members) ? tm.members : []).map((m) => ({
      agent: String(m.agent || ""),
      role: String(m.role || ""),
      count: Math.max(1, Number(m.count) || 1),
      auto_spawn: Boolean(m.auto_spawn),
      machine: m.machine ?? null,
      prompt: String(m.prompt || ""),
    }));
  }

  for (let i = 0; i < st.teamMembers.length; i++) {
    const inp = ensureMemberRoleInput(st, i);
    const roleVal = st.teamMembers[i].role || "";
    if (inp.value() !== roleVal) {
      inp.set_value(roleVal);
    }
  }
}

export function saveTeam(view, cx) {
  if (checking()) return;
  const st = view.studio;
  if (!st || st.teamBusy) return;

  const slug = (st.teamIsNew ? st.teamSlugVal : st.teamSlug).trim();
  const name = (st.teamNameVal || "").trim();
  if (!SLUG_RE.test(slug)) {
    st.teamError = "Team slug must match ^[a-z0-9-]{1,32}$";
    st.teamStatus = "";
    cx.notify();
    return;
  }
  if (!name) {
    st.teamError = "Team name is required";
    st.teamStatus = "";
    cx.notify();
    return;
  }
  if (st.teamMembers.length === 0) {
    st.teamError = "Add at least one member agent to the roster";
    st.teamStatus = "";
    cx.notify();
    return;
  }

  const tags = (st.teamTagsVal || "")
    .split(",")
    .map((x) => x.trim())
    .filter(Boolean);

  const payload = {
    slug,
    name,
    project: (st.teamProjectVal || "").trim(),
    repo: (st.teamRepoVal || "").trim(),
    description: (st.teamDescVal || "").trim(),
    when_to_use: (st.teamWhenVal || "").trim(),
    default_machine: (st.teamMachine || "").trim() || null,
    launch_mode: st.teamLaunchMode || "lead",
    lead: (st.teamLead || "").trim() || null,
    members: st.teamMembers.map((m) => ({
      agent: m.agent,
      role: (m.role || "").trim() || "Member",
      count: Math.max(1, Number(m.count) || 1),
      auto_spawn: Boolean(m.auto_spawn),
      machine: m.machine || null,
      prompt: (m.prompt || "").trim(),
    })),
    tags,
  };

  const myLoadSeq = st.teamLoadSeq || 0;
  runBusy(
    cx,
    st,
    {
      busyKey: "teamBusy",
      errorKey: "teamError",
      statusKey: "teamStatus",
      isActive: () => (st.teamLoadSeq || 0) === myLoadSeq,
    },
    async (_asyncCx, sleepOpts) => {
      const saved = await view.client.saveTeamPreset(payload, sleepOpts);
      if ((st.teamLoadSeq || 0) !== myLoadSeq) {
        if (typeof view.refreshHubAfterMutation === "function") {
          await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
        } else {
          view.bumpRefresh();
        }
        return;
      }
      if (saved && saved.slug) {
        loadTeamIntoEditor(view, saved, false, { preserveFeedback: true });
      }
      st.teamStatus = saved?._mirrorWarning
        ? `Saved team preset on hub (local mirror warning: ${saved._mirrorWarning})`
        : "Saved & synced team preset";
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
  );
}

export function deleteTeam(view, cx, state) {
  if (checking()) return;
  const st = view.studio;
  if (!st || st.teamBusy || st.teamIsNew || !st.teamSlug) return;
  if (!st.teamConfirmDelete) {
    st.teamConfirmDelete = true;
    cx.notify();
    return;
  }

  const slugToDelete = st.teamSlug;
  const myLoadSeq = st.teamLoadSeq || 0;
  st.teamConfirmDelete = false;
  runBusy(
    cx,
    st,
    {
      busyKey: "teamBusy",
      errorKey: "teamError",
      statusKey: "teamStatus",
      isActive: () => (st.teamLoadSeq || 0) === myLoadSeq,
    },
    async (_asyncCx, sleepOpts) => {
      await view.client.deleteTeamPreset(slugToDelete, sleepOpts);
      if ((st.teamLoadSeq || 0) !== myLoadSeq || st.teamIsNew || st.teamSlug !== slugToDelete) {
        if (typeof view.refreshHubAfterMutation === "function") {
          await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
        } else {
          view.bumpRefresh();
        }
        return;
      }
      const snap = typeof view.client?.snapshot === "function" ? view.client.snapshot() : null;
      const latestTeams = Array.isArray(snap?.teams)
        ? snap.teams
        : (Array.isArray(view.client?.state?.teams) ? view.client.state.teams : (state.teams || []));
      const remaining = latestTeams.filter((tm) => tm.slug !== slugToDelete);
      if (st.teamPrevSlug === slugToDelete) st.teamPrevSlug = "";
      if (remaining.length > 0) {
        loadTeamIntoEditor(view, remaining[0], false, { preserveFeedback: true });
      } else {
        loadTeamIntoEditor(view, null, true, { preserveFeedback: true });
      }
      st.teamStatus = `Deleted team preset '${slugToDelete}' & synced`;
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
  );
}

export function cancelTeamEdit(view, cx, state) {
  if (checking()) return;
  const st = view.studio;
  if (!st || !st.teamIsNew || st.teamBusy) return;
  if (st.teamDirty && !st.teamConfirmDiscard) {
    st.teamConfirmDiscard = true;
    cx?.notify?.();
    return;
  }
  const snap = typeof view.client?.snapshot === "function" ? view.client.snapshot() : null;
  const latestTeams = Array.isArray(state?.teams) && state.teams.length > 0
    ? state.teams
    : (Array.isArray(snap?.teams)
      ? snap.teams
      : (Array.isArray(view.client?.state?.teams) ? view.client.state.teams : []));
  const target = (st.teamPrevSlug && latestTeams.find((tm) => tm.slug === st.teamPrevSlug))
    || latestTeams[0]
    || null;
  loadTeamIntoEditor(view, target, false);
  cx?.notify?.();
}

export function renderTeamsSubtab(view, cx, t, state) {
  const st = view.studio;
  const teams = state.teams || [];
  const profiles = state.agentProfiles || [];
  const machineChoices = collectMachineChoices(state, [st.teamMachine], true);

  const reqTeam = shared(SHARED_KEYS.STUDIO_SELECT_TEAM) || "";
  const reqTeamNonce = Number(shared(SHARED_KEYS.STUDIO_SELECT_TEAM_NONCE)) || 0;
  const reqTeamKey = reqTeam ? `${reqTeam}::${reqTeamNonce}` : "";
  let handledSelect = false;
  if (reqTeam && reqTeamKey !== st.lastTeamSelectReqKey && teams.length > 0) {
    const requestedTeam = teams.find((tm) => tm?.slug === reqTeam);
    if (requestedTeam) {
      st.lastTeamSelectReqKey = reqTeamKey;
      handledSelect = true;
      st._teamHydrator(cx, view, requestedTeam, false, { preserveFeedback: false });
    }
  }

  if (!handledSelect && !st.teamHasLoaded && !st.teamIsNew && !st.teamBusy && teams.length > 0) {
    st._teamHydrator(cx, view, teams[0], false, { preserveFeedback: true });
  }

  return h_flex()
    .id("studio-teams-panes")
    .flex_1()
    .min_h(0)
    .min_w(0)
    .p(12)
    .gap(12)
    .child(renderTeamsListPane(view, t, st, teams))
    .child(renderTeamEditorPane(view, t, state, st, profiles, machineChoices));
}
