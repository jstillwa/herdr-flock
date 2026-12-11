// Maintenance & Roster Import card for Config Studio.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking } from "herdr";
import { makeSleepOpts } from "../../client_transport.js";
import { btn, bumpDataVersion, pill, fieldLabel, setField } from "../ui.js";
import { renderPathInput } from "../path_picker.js";
import { cfgFeedback, cfgInputWrap, labeledField, cardShell } from "./index.js";
import { collectAvailableMachines } from "./connections_card.js";

export function runSyncAll(view, evCx) {
  if (checking()) return;
  const cfgSt = view.cfg;
  if (!cfgSt || cfgSt.maintBusy) return;
  cfgSt.maintBusy = true;
  cfgSt.maintError = "";
  cfgSt.maintStatus = "";
  evCx.notify();

  evCx.spawn(async (asyncCx) => {
    try {
      const [aRes, tRes] = await Promise.all([
        view.client.runTeamCli(["agents", "sync", "--json"]),
        view.client.runTeamCli(["teams", "sync", "--json"]),
      ]);
      if (!aRes.ok || !tRes.ok) {
        cfgSt.maintError = [
          !aRes.ok ? `agents sync: ${aRes.error}` : "",
          !tRes.ok ? `teams sync: ${tRes.error}` : "",
        ]
          .filter(Boolean)
          .join("; ");
      } else {
        cfgSt.maintStatus = "Synced agents & teams from team-hub.";
        view.bumpRefresh();
      }
    } catch (e) {
      cfgSt.maintError = String(e?.detail || e?.message || e);
    } finally {
      cfgSt.maintBusy = false;
      bumpDataVersion();
      asyncCx.notify();
    }
  });
}

export function runReconcileAll(view, evCx) {
  if (checking()) return;
  const cfgSt = view.cfg;
  if (!cfgSt || cfgSt.maintBusy) return;
  cfgSt.maintBusy = true;
  cfgSt.maintError = "";
  cfgSt.maintStatus = "";
  evCx.notify();

  evCx.spawn(async (asyncCx) => {
    try {
      const res = await view.client.runTeamCli(["reconcile", "--json"]);
      if (!res.ok) {
        cfgSt.maintError = res.error || "Reconcile failed";
      } else {
        const checked = res.data?.checked ?? 0;
        const exited = res.data?.exited_unreported?.length ?? 0;
        cfgSt.maintStatus = `Reconciled runs (${checked} checked, ${exited} exited_unreported).`;
        view.bumpRefresh();
      }
    } catch (e) {
      cfgSt.maintError = String(e?.detail || e?.message || e);
    } finally {
      cfgSt.maintBusy = false;
      bumpDataVersion();
      asyncCx.notify();
    }
  });
}

export function runRosterImport(view, evCx) {
  if (checking()) return;
  const cfgSt = view.cfg;
  if (!cfgSt || cfgSt.importing) return;
  const sourceDir = String(cfgSt.rosterPath || "").trim();
  if (!sourceDir) {
    cfgSt.rosterError = "SOURCE FOLDER is required";
    cfgSt.rosterStatus = "";
    evCx.notify();
    return;
  }
  const projects = String(cfgSt.rosterProjects || "").trim();
  const machine = cfgSt.rosterMachine || "local";

  cfgSt.importing = true;
  cfgSt.rosterError = "";
  cfgSt.rosterStatus = "";
  evCx.notify();

  evCx.spawn(async (asyncCx) => {
    try {
      const res = await view.client.importRoster(sourceDir, projects, machine, makeSleepOpts(asyncCx));
      if (!res.ok) {
        cfgSt.rosterError = res.error || "Roster import failed";
        return;
      }
      const d = res.data || {};
      const nAgents = Array.isArray(d.pushed_agents) ? d.pushed_agents.length : 0;
      const nTeams = Array.isArray(d.pushed_teams) ? d.pushed_teams.length : 0;
      const nStates = Array.isArray(d.pushed_states) ? d.pushed_states.length : 0;
      cfgSt.rosterStatus = `Imported & synced ${nAgents} agents, ${nTeams} teams, ${nStates} states.`;
      view.bumpRefresh();
    } catch (e) {
      cfgSt.rosterError = String(e?.detail || e?.message || e);
    } finally {
      cfgSt.importing = false;
      bumpDataVersion();
      asyncCx.notify();
    }
  });
}

export function renderMaintenanceCard(view, t, state, { cfgSt, connectedMachines }) {
  const cfg = state.config || {};
  const maintFeedback = cfgFeedback(t, "config-maint-feedback", cfgSt.maintError, cfgSt.maintStatus);
  const rosterFeedback = cfgFeedback(t, "config-roster-feedback", cfgSt.rosterError, cfgSt.rosterStatus);

  return cardShell(
    t,
    "config-card-maintenance",
    "Maintenance & Roster Import",
    "Sync profiles/presets from team-hub, reconcile orphaned runs, or import an agent roster",
    null,
    [
      h_flex()
        .gap(8)
        .flex_wrap()
        .child(
          btn(t, "config-btn-sync-all", cfgSt.maintBusy ? "Working..." : "Sync Agents & Teams", {
            disabled: !state.hubOnline || cfgSt.maintBusy,
            icon: cfgSt.maintBusy ? "spinner" : null,
            onClick: (_e, evCx) => runSyncAll(view, evCx),
            tooltip: !state.hubOnline
              ? "team-hub is offline"
              : "Download agent profiles and team presets from team-hub to local disk",
          }),
        )
        .child(
          btn(t, "config-btn-reconcile", cfgSt.maintBusy ? "Working..." : "Reconcile Runs", {
            disabled: !state.hubOnline || cfgSt.maintBusy,
            icon: cfgSt.maintBusy ? "spinner" : null,
            onClick: (_e, evCx) => runReconcileAll(view, evCx),
            tooltip: !state.hubOnline
              ? "team-hub is offline"
              : "Sync hub run statuses against live terminals and heal false exits",
          }),
        ),
      maintFeedback,
      v_flex()
        .id("config-import-roster-box")
        .p(10)
        .gap(8)
        .rounded(8)
        .bg(t.surface)
        .border_1()
        .border_color(t.border)
        .child(div().text_size(12).font_semibold().child("Import Roster"))
        .child(
          h_flex()
            .gap(12)
            .flex_wrap()
            .child(
              div()
                .flex_1()
                .min_w(240)
                .child(
                  labeledField(
                    t,
                    "SOURCE FOLDER",
                    renderPathInput(t, {
                      id: "config-roster-path",
                      inputEl: cfgInputWrap(t, "config-roster-path-wrap", cfgSt.rosterPathInput, cfgSt.rosterPathFocused),
                      browseState: cfgSt.pathBrowse,
                      machine: "local",
                      initialPath: cfgSt.rosterPath,
                      mode: "folder",
                      onSelect: (chosen) => {
                        setField(cfgSt, "rosterPath", cfgSt.rosterPathInput, chosen);
                        cfgSt.rosterError = "";
                        cfgSt.rosterStatus = "";
                      },
                    }),
                  ),
                ),
            )
            .child(
              div()
                .flex_1()
                .min_w(240)
                .child(
                  labeledField(
                    t,
                    "PROJECTS FILTER (OPTIONAL)",
                    cfgInputWrap(t, "config-roster-proj-wrap", cfgSt.rosterProjectsInput, cfgSt.rosterProjectsFocused),
                  ),
                ),
            ),
        )
        .child(
          h_flex()
            .gap(10)
            .items_center()
            .flex_wrap()
            .child(fieldLabel(t, "TARGET MACHINE"))
            .child(
              h_flex()
                .gap(6)
                .children(
                  collectAvailableMachines(connectedMachines, [
                    cfg.default_machine,
                    cfgSt.rosterMachine,
                  ]).map((m) =>
                    pill(
                      t,
                      `config-roster-mach-${m}`,
                      m,
                      cfgSt.rosterMachine === m,
                      (_e, evCx) => {
                        if (checking()) return;
                        cfgSt.rosterMachine = m;
                        evCx.notify();
                      },
                      { bgInactive: t.raised, py: 3, tooltip: `Import agent states scoped to machine ${m}` },
                    ),
                  ),
                ),
            )
            .child(div().flex_1())
            .child(
              btn(t, "config-btn-import-roster", cfgSt.importing ? "Importing..." : "Import & Sync", {
                primary: true,
                disabled: !state.hubOnline || cfgSt.importing || !(cfgSt.rosterPath || "").trim(),
                icon: cfgSt.importing ? "spinner" : null,
                onClick: (_e, evCx) => runRosterImport(view, evCx),
                tooltip: !state.hubOnline
                  ? "team-hub is offline"
                  : "Import agent profiles, teams, and states from folder and sync to hub",
              }),
            ),
        )
        .when(Boolean(rosterFeedback), (el) => el.child(rosterFeedback)),
    ].filter(Boolean),
  );
}
