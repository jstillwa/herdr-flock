// Endpoints, defaults, and dynamic [worktree_roots] card for Config Studio.

import { div } from "gpui-kit";
import { v_flex, h_flex, InputState } from "gpui-base";
import { checking, machines } from "herdr";
import { makeSleepOpts } from "../../client_transport.js";
import { btn, bumpDataVersion, pill, fieldLabel, setField } from "../ui.js";
import { renderPathInput } from "../path_picker.js";
import {
  statusPill,
  cfgFeedback,
  cfgInputWrap,
  labeledField,
  cardShell,
  buildConfigDigest,
  hydrateConfigInputs,
} from "./index.js";

export function collectWtMachines(state, cfgSt = null) {
  const seen = new Set(["local"]);
  const out = ["local"];
  const wt = state?.config?.worktree_roots || {};
  for (const k of Object.keys(wt)) {
    const clean = String(k || "").trim();
    if (clean && !seen.has(clean)) {
      seen.add(clean);
      out.push(clean);
    }
  }
  for (const m of machines() || []) {
    const name = typeof m === "string" ? m : m?.name;
    const clean = String(name || "").trim();
    if (clean && !seen.has(clean)) {
      seen.add(clean);
      out.push(clean);
    }
  }
  if (cfgSt?.wtInputs) {
    for (const k of cfgSt.wtInputs.keys()) {
      if (k && !seen.has(k)) {
        seen.add(k);
        out.push(k);
      }
    }
  }
  return out;
}

export function ensureWtEntry(cfgSt, machineName, initialValue = "") {
  if (cfgSt.wtInputs.has(machineName)) {
    return cfgSt.wtInputs.get(machineName);
  }
  const initVal = String(initialValue ?? "");
  const entry = {
    val: initVal,
    focused: false,
    input: null,
  };
  const inp = InputState.new({
    placeholder: machineName === "local" ? "~/.herdr/worktrees" : "/path/to/worktrees",
    value: initVal,
  });
  inp.on("change", (_e, evCx) => {
    const next = inp.value();
    if (next === entry.val) return;
    entry.val = next;
    cfgSt.wtValues[machineName] = next;
    if (!cfgSt.hydrating) {
      cfgSt.dirty = true;
      cfgSt.error = "";
      cfgSt.status = "";
    }
    evCx.notify();
  });
  inp.on("focus", (_e, evCx) => {
    entry.focused = true;
    evCx.notify();
  });
  inp.on("blur", (_e, evCx) => {
    entry.focused = false;
    evCx.notify();
  });
  entry.input = inp;
  cfgSt.wtInputs.set(machineName, entry);
  cfgSt.wtValues[machineName] = initVal;
  return entry;
}

export function runSaveConfig(view, evCx, state) {
  if (checking()) return;
  const cfgSt = view.cfg;
  if (!cfgSt || cfgSt.busy) return;

  const bdUrl = String(cfgSt.bdUrl || "").trim();
  const hubUrl = String(cfgSt.hubUrl || "").trim();
  const defRepo = String(cfgSt.defaultRepo || "").trim();
  const maxRaw = String(cfgSt.maxConcurrent || "").trim();
  const wdRaw = String(cfgSt.idleWatchdog || "").trim();

  if (!bdUrl || (!bdUrl.startsWith("http://") && !bdUrl.startsWith("https://"))) {
    cfgSt.error = "BD SERVE URL must start with http:// or https://";
    cfgSt.status = "";
    evCx.notify();
    return;
  }
  if (!hubUrl || (!hubUrl.startsWith("http://") && !hubUrl.startsWith("https://"))) {
    cfgSt.error = "TEAM HUB URL must start with http:// or https://";
    cfgSt.status = "";
    evCx.notify();
    return;
  }
  const maxNum = Number.parseInt(maxRaw, 10);
  if (!/^\d+$/.test(maxRaw) || !Number.isFinite(maxNum) || maxNum < 1 || maxNum > 64) {
    cfgSt.error = "MAX CONCURRENT RUNS must be an integer between 1 and 64";
    cfgSt.status = "";
    evCx.notify();
    return;
  }
  const wdNum = Number.parseInt(wdRaw, 10);
  if (!/^\d+$/.test(wdRaw) || !Number.isFinite(wdNum) || wdNum < 0 || wdNum > 3600) {
    cfgSt.error = "IDLE WATCHDOG SEC must be an integer between 0 and 3600";
    cfgSt.status = "";
    evCx.notify();
    return;
  }

  const args = [
    "--bd-url",
    bdUrl,
    "--hub-url",
    hubUrl,
    "--default-machine",
    cfgSt.defaultMachine || "local",
    "--default-repo",
    defRepo,
    "--max-concurrent-runs",
    String(maxNum),
    "--idle-watchdog-sec",
    String(wdNum),
  ];
  const wtPairs = [];
  const wtRemovals = [];
  const prevRoots = state?.config?.worktree_roots || {};
  for (const m of collectWtMachines(state, cfgSt)) {
    if (!cfgSt.wtInputs.has(m)) continue;
    const val = String(cfgSt.wtValues[m] ?? "").trim();
    if (val) wtPairs.push(`${m}=${val}`);
    else if (prevRoots[m]) wtRemovals.push(m);
  }
  if (wtPairs.length > 0) args.push("--worktree-root-machine", ...wtPairs);
  if (wtRemovals.length > 0) args.push("--remove-worktree-root-machine", ...wtRemovals);

  cfgSt.busy = true;
  cfgSt.error = "";
  cfgSt.status = "";
  evCx.notify();

  evCx.spawn(async (asyncCx) => {
    try {
      const res = await view.client.saveConfigSettings(args, makeSleepOpts(asyncCx));
      if (!res.ok) {
        if (res.data?.saved) {
          cfgSt.dirty = false;
          cfgSt.hydratedDigest = buildConfigDigest(view.client.snapshot());
          cfgSt.error = "";
          const note = res.error ? ` (${res.error})` : " (team-hub offline; live settings not synced)";
          cfgSt.status = `Saved config to ${res.data.saved}${note}.`;
          return;
        }
        cfgSt.error = res.error || "Failed to save configuration";
        return;
      }
      cfgSt.dirty = false;
      cfgSt.hydratedDigest = buildConfigDigest(view.client.snapshot());
      cfgSt.status = res.data?.hub_synced
        ? "Saved config and synced live hub settings."
        : "Saved config to ~/.config/herdr-team/config.toml.";
    } catch (e) {
      cfgSt.error = String(e?.detail || e?.message || e);
    } finally {
      cfgSt.busy = false;
      bumpDataVersion();
      asyncCx.notify();
    }
  });
}

function endpointsHeaderPill(t, cfgSt, state) {
  if (cfgSt.dirty) return statusPill(t, "Unsaved edits", true, true);
  return !state?.hasSynced ? statusPill(t, "Syncing...", false, true) : null;
}

export function renderEndpointsCard(view, t, state, { cfgSt, machineList }) {
  return cardShell(
    t,
    "config-card-settings",
    "Endpoints, Defaults & Worktree Roots",
    "Updates ~/.config/herdr-team/config.toml and syncs live hub settings to team-hub",
    endpointsHeaderPill(t, cfgSt, state),
    [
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
                "BD SERVE URL",
                cfgInputWrap(t, "config-bd-url-wrap", cfgSt.bdUrlInput, cfgSt.bdUrlFocused),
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
                "TEAM HUB URL",
                cfgInputWrap(t, "config-hub-url-wrap", cfgSt.hubUrlInput, cfgSt.hubUrlFocused),
              ),
            ),
        ),
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "DEFAULT MACHINE"))
        .child(
          h_flex()
            .id("config-default-machine-pills")
            .flex_wrap()
            .gap(6)
            .children(
              machineList.map((m) =>
                pill(
                  t,
                  `config-def-mach-${m}`,
                  m,
                  cfgSt.defaultMachine === m,
                  (_e, evCx) => {
                    if (checking()) return;
                    cfgSt.defaultMachine = m;
                    cfgSt.dirty = true;
                    cfgSt.error = "";
                    cfgSt.status = "";
                    evCx.notify();
                  },
                  { px: 9, rounded: 6, textSize: 11.5, tooltip: `Set default target machine to ${m}` },
                ),
              ),
            ),
        ),
      h_flex()
        .gap(12)
        .flex_wrap()
        .child(
          div()
            .flex_1()
            .min_w(260)
            .child(
              labeledField(
                t,
                "DEFAULT REPO",
                renderPathInput(t, {
                  id: "config-def-repo",
                  inputEl: cfgInputWrap(t, "config-def-repo-wrap", cfgSt.defaultRepoInput, cfgSt.defaultRepoFocused),
                  browseState: cfgSt.pathBrowse,
                  machine: cfgSt.defaultMachine,
                  initialPath: cfgSt.defaultRepo,
                  mode: "folder",
                  onSelect: (chosen) => {
                    setField(cfgSt, "defaultRepo", cfgSt.defaultRepoInput, chosen);
                    cfgSt.dirty = true;
                    cfgSt.error = "";
                    cfgSt.status = "";
                  },
                }),
              ),
            ),
        )
        .child(
          div()
            .w(210)
            .flex_none()
            .child(
              labeledField(
                t,
                "MAX CONCURRENT RUNS (1-64)",
                cfgInputWrap(t, "config-max-conc-wrap", cfgSt.maxConcurrentInput, cfgSt.maxConcurrentFocused),
              ),
            ),
        )
        .child(
          div()
            .w(210)
            .flex_none()
            .child(
              labeledField(
                t,
                "IDLE WATCHDOG SEC (0=OFF)",
                cfgInputWrap(t, "config-idle-watchdog-wrap", cfgSt.idleWatchdogInput, cfgSt.idleWatchdogFocused),
              ),
            ),
        ),
      v_flex()
        .gap(6)
        .child(fieldLabel(t, "WORKTREE ROOTS"))
        .child(
          h_flex()
            .gap(12)
            .flex_wrap()
            .children(
              collectWtMachines(state, cfgSt)
                .map((m) => {
                  const entry = cfgSt.wtInputs.get(m);
                  if (!entry) return null;
                  return div()
                    .flex_1()
                    .min_w(240)
                    .child(
                      labeledField(
                        t,
                        m,
                        renderPathInput(t, {
                          id: `config-wt-${m}`,
                          inputEl: cfgInputWrap(t, `config-wt-${m}-wrap`, entry.input, entry.focused),
                          browseState: cfgSt.pathBrowse,
                          machine: m,
                          initialPath: entry.val,
                          mode: "folder",
                          onSelect: (chosen) => {
                            const clean = String(chosen ?? "");
                            entry.val = clean;
                            cfgSt.wtValues[m] = clean;
                            if (entry.input && entry.input.value() !== clean) entry.input.set_value(clean);
                            cfgSt.dirty = true;
                            cfgSt.error = "";
                            cfgSt.status = "";
                          },
                        }),
                      ),
                    );
                })
                .filter(Boolean),
            ),
        ),
      cfgFeedback(t, "config-save-feedback", cfgSt.error, cfgSt.status),
      h_flex()
        .gap(8)
        .justify_end()
        .child(
          btn(t, "config-btn-reset", "Reset", {
            disabled: cfgSt.busy,
            tooltip: "Discard unsaved edits and reload saved config values",
            onClick: (_e, evCx) => {
              if (checking()) return;
              cfgSt.dirty = false;
              cfgSt._hydrateInputs.clear();
              cfgSt.error = "";
              cfgSt.status = "";
              hydrateConfigInputs(cfgSt, state);
              evCx.notify();
            },
          }),
        )
        .child(
          btn(t, "config-btn-save", cfgSt.busy ? "Saving..." : "Save & Apply", {
            primary: true, disabled: cfgSt.busy, icon: cfgSt.busy ? "spinner" : null,
            tooltip: "Write endpoints and defaults to config.toml and sync settings to team-hub",
            onClick: (_e, evCx) => runSaveConfig(view, evCx, state),
          }),
        ),
    ].filter(Boolean),
  );
}
