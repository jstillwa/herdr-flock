// Config Studio view: state initialization, hydration, shared field helpers, and shell.

import { div } from "gpui-kit";
import { v_flex, h_flex, InputState, TextareaState } from "gpui-base";
import { checking, machines } from "herdr";
import {
  fieldLabel,
  inputBox,
  offlineBanner,
  refreshIconBtn,
  statusFeedbackBanner,
  panelHeader,
  bindField,
  setField,
  createAsyncHydrator,
} from "../ui.js";
import { collectAvailableMachines, renderConnectionsCard } from "./connections_card.js";
import { collectWtMachines, ensureWtEntry, renderEndpointsCard } from "./endpoints_card.js";
import { resolveShepherdConfig, buildShepherdDigest, renderShepherdCard } from "./shepherd_card.js";
import {
  resolveSummaryConfig,
  buildSummaryFieldsDigest,
  buildSummaryDigest,
  renderSummaryCard,
} from "./summary_card.js";
import { renderMaintenanceCard } from "./maintenance_card.js";
import { renderMergeQueueCard } from "./merge_queue_card.js";
import { renderUpdatesCard } from "./updates_card.js";
import { initEscalationEditorState, renderEscalationCard } from "./escalation_card.js";
import { createPathBrowseState } from "../path_picker.js";
import { createModelPickerState } from "../model_picker.js";

function bindCfgInput(cfgSt, key, placeholder, opts = {}) {
  const inp = InputState.new({
    placeholder,
    value: opts.initialValue || "",
  });
  return bindField(cfgSt, key, inp, {
    respectHydrating: true,
    focusKey: opts.focusKey || "",
    onDirty: (_next, st) => {
      if (opts.dirtyKey) st[opts.dirtyKey] = true;
      else if (opts.marksDirty) st.dirty = true;
      if (opts.errorKey) st[opts.errorKey] = "";
      else if (opts.marksDirty) st.error = "";
      if (opts.statusKey) st[opts.statusKey] = "";
      else if (opts.marksDirty) st.status = "";
    },
  });
}

function bindCfgTextarea(cfgSt, key, placeholder, rows = 3, opts = {}) {
  const ta = TextareaState.new({
    placeholder,
    value: opts.initialValue || "",
    rows,
  });
  ta.set_rows(rows);
  ta.set_soft_wrap(true);
  return bindField(cfgSt, key, ta, {
    respectHydrating: true,
    focusKey: opts.focusKey || "",
    onDirty: (_next, st) => {
      if (opts.dirtyKey) st[opts.dirtyKey] = true;
      if (opts.errorKey) st[opts.errorKey] = "";
      if (opts.statusKey) st[opts.statusKey] = "";
    },
  });
}

export function statusPill(t, label, tone = "neutral") {
  let color = t.muted;
  if (tone === "ok") color = t.done;
  else if (tone === "error") color = t.blocked;
  return div()
    .px(6)
    .py(2)
    .flex_none()
    .rounded(4)
    .bg(color + "22")
    .text_size(10)
    .font_semibold()
    .text_color(color)
    .child(label);
}

export const cfgFeedback = (t, id, err, ok) =>
  statusFeedbackBanner(t, id, err, ok, { mx: 0, mt: 0, py: 7, textSize: 11.5 });

export const cfgInputWrap = (t, id, inp, focused) =>
  inputBox(t, id, inp, { height: 32, px: 10, rounded: 7, textSize: 12, focused });

export function labeledField(t, label, inputEl) {
  return v_flex()
    .gap(4)
    .child(fieldLabel(t, label))
    .child(inputEl);
}

export function cardShell(t, id, title, subtitle, headerRight, children) {
  return v_flex()
    .id(id)
    .flex_none()
    .p(14)
    .gap(10)
    .rounded(10)
    .border_1()
    .border_color(t.border)
    .bg(t.chrome)
    .child(
      h_flex()
        .gap(8)
        .items_center()
        .pb(6)
        .border_b(1)
        .border_color(t.border)
        .child(
          v_flex()
            .flex_1()
            .min_w(0)
            .gap(2)
            .child(div().text_size(13).font_semibold().child(title))
            .when(Boolean(subtitle), (el) =>
              el.child(div().text_size(11).text_color(t.dim).child(subtitle)),
            ),
        )
        .when(Boolean(headerRight), (el) => el.child(headerRight)),
    )
    .children(Array.isArray(children) ? children.filter(Boolean) : (children ? [children] : []));
}

export function buildConfigDigest(state) {
  const c = state?.config || {};
  const hs = state?.hubSettings || {};
  const wt = c.worktree_roots || {};
  const sh = resolveShepherdConfig(state);
  const wtMachs = collectWtMachines(state);
  const synced = Boolean(state?.hasSynced);
  return JSON.stringify([
    synced,
    state?.configLoaded !== false,
    c.bd_url || "",
    c.hub_url || "",
    c.default_machine || "",
    c.default_repo || "",
    c.worktree_root || "",
    wtMachs.map((m) => [m, wt[m] || ""]),
    hs.max_concurrent_runs ?? (synced ? (c.max_concurrent_runs ?? 8) : ""),
    hs.idle_watchdog_sec ?? (synced ? (c.idle_watchdog_sec ?? 60) : ""),
    sh.harness,
    sh.model,
    sh.thinking,
    sh.machine,
    sh.bypass_permissions,
    sh.custom_prompt,
    buildSummaryDigest(state),
  ]);
}

export function hydrateConfigInputs(cfgSt, state) {
  const c = state?.config || {};
  const hs = state?.hubSettings || {};
  const wt = c.worktree_roots || {};
  const sh = resolveShepherdConfig(state);
  cfgSt.hydrating = true;
  try {
    for (const m of collectWtMachines(state, cfgSt)) {
      const target = m === "local"
        ? (wt.local || c.worktree_root || "~/.herdr/worktrees")
        : (wt[m] || "");
      if (!cfgSt.wtInputs.has(m)) {
        ensureWtEntry(cfgSt, m, target);
      } else if (!cfgSt.dirty) {
        const entry = ensureWtEntry(cfgSt, m);
        if (entry.val !== target || entry.input.value() !== target) {
          entry.val = target;
          cfgSt.wtValues[m] = target;
          if (entry.input.value() !== target) {
            entry.input.set_value(target);
          }
        }
      }
    }
    if (!cfgSt.dirty) {
      setField(cfgSt, "bdUrl", cfgSt.bdUrlInput, c.bd_url || "http://127.0.0.1:8420");
      setField(cfgSt, "hubUrl", cfgSt.hubUrlInput, c.hub_url || "http://127.0.0.1:8421");
      cfgSt.defaultMachine = String(c.default_machine || "local");
      setField(cfgSt, "defaultRepo", cfgSt.defaultRepoInput, c.default_repo || "");
      const synced = Boolean(state?.hasSynced);
      const liveMax = hs.max_concurrent_runs ?? (synced ? (c.max_concurrent_runs ?? 8) : "");
      setField(cfgSt, "maxConcurrent", cfgSt.maxConcurrentInput, liveMax === "" ? "" : String(liveMax));
      const liveWatchdog = hs.idle_watchdog_sec ?? (synced ? (c.idle_watchdog_sec ?? 60) : "");
      setField(cfgSt, "idleWatchdog", cfgSt.idleWatchdogInput, liveWatchdog === "" ? "" : String(liveWatchdog));
      cfgSt.hydratedDigest = buildConfigDigest(state);
    }
    if (!cfgSt.shepherdDirty) {
      cfgSt.shepherdHarness = sh.harness;
      setField(cfgSt, "shepherdModelVal", cfgSt.shepherdModelInput, sh.model);
      cfgSt.shepherdThinking = sh.thinking;
      cfgSt.shepherdMachine = sh.machine;
      cfgSt.shepherdBypass = sh.bypass_permissions;
      setField(cfgSt, "shepherdPromptVal", cfgSt.shepherdPromptInput, sh.custom_prompt);
      cfgSt.shepherdHydratedDigest = buildShepherdDigest(state);
    }
    if (!cfgSt.summaryDirty && buildSummaryDigest(state) !== cfgSt.summaryHydratedDigest) {
      const sum = resolveSummaryConfig(state);
      const fieldsDigest = buildSummaryFieldsDigest(state);
      if (sum.api_key_status) {
        cfgSt.summaryApiKeyStatus = sum.api_key_status;
        cfgSt.summaryApiKeyStatusDigest = fieldsDigest;
      } else if (
        state?.summaryApiKeyStatus !== "env" ||
        fieldsDigest !== cfgSt.summaryApiKeyStatusDigest
      ) {
        cfgSt.summaryApiKeyStatus = state?.summaryApiKeyStatus || "unconfigured";
        cfgSt.summaryApiKeyStatusDigest = "";
      }
      cfgSt.summaryEnabled = sum.enabled;
      cfgSt.summaryBackgroundJournal = sum.background_journal;
      setField(cfgSt, "summaryApiUrlVal", cfgSt.summaryApiUrlInput, sum.api_url);
      setField(cfgSt, "summaryModelVal", cfgSt.summaryModelInput, sum.model);
      setField(cfgSt, "summaryAuthProviderVal", cfgSt.summaryAuthProviderInput, sum.auth_provider);
      setField(cfgSt, "summaryApiKeyFileVal", cfgSt.summaryApiKeyFileInput, sum.api_key_file);
      setField(cfgSt, "summaryApiKeyEnvVal", cfgSt.summaryApiKeyEnvInput, sum.api_key_env);
      setField(cfgSt, "summaryMaxTurnsVal", cfgSt.summaryMaxTurnsInput, String(sum.max_turns));
      cfgSt.summaryHydratedDigest = buildSummaryDigest(state);
    }
  } finally {
    cfgSt.hydrating = false;
  }
}

function initialConfigNumbers(client) {
  if (!client?.state?.hasSynced) return { maxConcurrent: "", idleWatchdog: "" };
  const cfg = client.config || {};
  const hs = client.state.hubSettings || {};
  return {
    maxConcurrent: String(hs.max_concurrent_runs ?? cfg.max_concurrent_runs ?? 8),
    idleWatchdog: String(hs.idle_watchdog_sec ?? cfg.idle_watchdog_sec ?? 60),
  };
}

const CFG_DIRTY_DEFAULTS = Object.freeze({
  hydrating: false,
  dirty: false,
  shepherdDirty: false,
  summaryDirty: false,
  hydratedDigest: "",
  shepherdHydratedDigest: "",
  summaryHydratedDigest: "",
});

export function initConfigState(view) {
  const initCfg = view.client?.config || {};
  const initNums = initialConfigNumbers(view.client);
  const cfgSt = {
    ...CFG_DIRTY_DEFAULTS,
    busy: false,
    testing: false,
    identityRetrying: false,
    maintBusy: false,
    importing: false,
    shepherdBusy: false,
    summaryBusy: false,
    upgradeBusy: false,
    upgradeChecking: false,

    error: "",
    status: "",
    testError: "",
    testResult: null,
    maintError: "",
    maintStatus: "",
    rosterError: "",
    rosterStatus: "",
    shepherdError: "",
    shepherdStatus: "",
    summaryError: "",
    summaryStatus: "",
    upgradeError: "",
    upgradeStatus: "",

    bdUrl: "http://127.0.0.1:8420",
    hubUrl: "http://127.0.0.1:8421",
    defaultMachine: "local",
    defaultRepo: "",
    maxConcurrent: initNums.maxConcurrent,
    idleWatchdog: initNums.idleWatchdog,
    wtInputs: new Map(),
    wtValues: {},

    shepherdHarness: "pi",
    shepherdModelVal: "inception/mercury-3",
    shepherdThinking: "",
    shepherdMachine: "",
    shepherdBypass: false,
    shepherdPromptVal: "",

    summaryEnabled: true,
    summaryBackgroundJournal: true,
    summaryApiKeyStatus: "unconfigured",
    summaryApiKeyStatusDigest: "",
    summaryApiUrlVal: "",
    summaryModelVal: "",
    summaryAuthProviderVal: "",
    summaryApiKeyFileVal: "",
    summaryApiKeyEnvVal: "",
    summaryMaxTurnsVal: "3",

    rosterPath: "",
    rosterProjects: "",
    rosterMachine: "local",
    mqBusy: false,
    mqBusyKeys: new Set(),
    mqError: "",
    mqStatus: "",
    mqVerifyRepo: "",
    mqVerifyCmd: "",
    mqVerifyRepoFocused: false,
    mqVerifyCmdFocused: false,
    pathBrowse: createPathBrowseState(),
    shepherdModelPicker: createModelPickerState("cfg-shepherd"),
    summaryModelPicker: createModelPickerState("cfg-summary"),
    escalation: initEscalationEditorState(),

    bdUrlFocused: false,
    hubUrlFocused: false,
    defaultRepoFocused: false,
    maxConcurrentFocused: false,
    idleWatchdogFocused: false,
    shepherdModelFocused: false,
    shepherdPromptFocused: false,
    summaryApiUrlFocused: false,
    summaryModelFocused: false,
    summaryAuthProviderFocused: false,
    summaryApiKeyFileFocused: false,
    summaryApiKeyEnvFocused: false,
    summaryMaxTurnsFocused: false,
    rosterPathFocused: false,
    rosterProjectsFocused: false,
  };

  cfgSt.bdUrlInput = bindCfgInput(cfgSt, "bdUrl", "http://127.0.0.1:8420", {
    marksDirty: true,
    focusKey: "bdUrlFocused",
    initialValue: cfgSt.bdUrl,
  });
  cfgSt.hubUrlInput = bindCfgInput(cfgSt, "hubUrl", "http://127.0.0.1:8421", {
    marksDirty: true,
    focusKey: "hubUrlFocused",
    initialValue: cfgSt.hubUrl,
  });
  cfgSt.defaultRepoInput = bindCfgInput(cfgSt, "defaultRepo", "~/work/project", {
    marksDirty: true,
    focusKey: "defaultRepoFocused",
    initialValue: cfgSt.defaultRepo,
  });
  cfgSt.maxConcurrentInput = bindCfgInput(cfgSt, "maxConcurrent", "1-64", {
    marksDirty: true,
    focusKey: "maxConcurrentFocused",
    initialValue: cfgSt.maxConcurrent,
  });
  cfgSt.idleWatchdogInput = bindCfgInput(cfgSt, "idleWatchdog", "0-3600", {
    marksDirty: true,
    focusKey: "idleWatchdogFocused",
    initialValue: cfgSt.idleWatchdog,
  });
  const initWt = initCfg.worktree_roots || {};
  for (const m of collectWtMachines({ config: initCfg }, cfgSt)) {
    const val = m === "local" ? (initWt.local || initCfg.worktree_root || "~/.herdr/worktrees") : (initWt[m] || "");
    ensureWtEntry(cfgSt, m, val);
  }
  cfgSt.rosterPathInput = bindCfgInput(cfgSt, "rosterPath", "~/path/to/roster", {
    marksDirty: false,
    focusKey: "rosterPathFocused",
    initialValue: cfgSt.rosterPath,
  });
  cfgSt.rosterProjectsInput = bindCfgInput(
    cfgSt,
    "rosterProjects",
    "e.g. api-service,web-app (blank = all)",
    {
      marksDirty: false,
      focusKey: "rosterProjectsFocused",
      initialValue: "",
    },
  );
  cfgSt.mqVerifyRepoInput = bindCfgInput(cfgSt, "mqVerifyRepo", "/path/to/repo or default", {
    marksDirty: false,
    focusKey: "mqVerifyRepoFocused",
    initialValue: "",
  });
  cfgSt.mqVerifyCmdInput = bindCfgInput(cfgSt, "mqVerifyCmd", "pytest -q", {
    marksDirty: false,
    focusKey: "mqVerifyCmdFocused",
    initialValue: "",
  });
  cfgSt.shepherdModelInput = bindCfgInput(cfgSt, "shepherdModelVal", "inception/mercury-3", {
    dirtyKey: "shepherdDirty",
    errorKey: "shepherdError",
    statusKey: "shepherdStatus",
    focusKey: "shepherdModelFocused",
    initialValue: cfgSt.shepherdModelVal,
  });
  cfgSt.shepherdPromptInput = bindCfgTextarea(
    cfgSt,
    "shepherdPromptVal",
    "Optional extra instructions appended to Shepherd's Flock playbook...",
    3,
    {
      dirtyKey: "shepherdDirty",
      errorKey: "shepherdError",
      statusKey: "shepherdStatus",
      focusKey: "shepherdPromptFocused",
      initialValue: "",
    },
  );
  cfgSt.summaryApiUrlInput = bindCfgInput(
    cfgSt,
    "summaryApiUrlVal",
    "https://api.example.com/v1/chat/completions",
    {
      dirtyKey: "summaryDirty",
      errorKey: "summaryError",
      statusKey: "summaryStatus",
      focusKey: "summaryApiUrlFocused",
      initialValue: cfgSt.summaryApiUrlVal,
    },
  );
  cfgSt.summaryModelInput = bindCfgInput(
    cfgSt,
    "summaryModelVal",
    "Inherit Shepherd model (inception/mercury-3)",
    {
      dirtyKey: "summaryDirty",
      errorKey: "summaryError",
      statusKey: "summaryStatus",
      focusKey: "summaryModelFocused",
      initialValue: cfgSt.summaryModelVal,
    },
  );
  cfgSt.summaryAuthProviderInput = bindCfgInput(cfgSt, "summaryAuthProviderVal", "e.g. custom-provider", {
    dirtyKey: "summaryDirty",
    errorKey: "summaryError",
    statusKey: "summaryStatus",
    focusKey: "summaryAuthProviderFocused",
    initialValue: cfgSt.summaryAuthProviderVal,
  });
  cfgSt.summaryApiKeyFileInput = bindCfgInput(
    cfgSt,
    "summaryApiKeyFileVal",
    "~/.config/herdr-team/summary-key",
    {
      dirtyKey: "summaryDirty",
      errorKey: "summaryError",
      statusKey: "summaryStatus",
      focusKey: "summaryApiKeyFileFocused",
      initialValue: cfgSt.summaryApiKeyFileVal,
    },
  );
  cfgSt.summaryApiKeyEnvInput = bindCfgInput(cfgSt, "summaryApiKeyEnvVal", "SUMMARY_API_KEY", {
    dirtyKey: "summaryDirty",
    errorKey: "summaryError",
    statusKey: "summaryStatus",
    focusKey: "summaryApiKeyEnvFocused",
    initialValue: cfgSt.summaryApiKeyEnvVal,
  });
  cfgSt.summaryMaxTurnsInput = bindCfgInput(cfgSt, "summaryMaxTurnsVal", "3", {
    dirtyKey: "summaryDirty",
    errorKey: "summaryError",
    statusKey: "summaryStatus",
    focusKey: "summaryMaxTurnsFocused",
    initialValue: cfgSt.summaryMaxTurnsVal,
  });

  cfgSt._hydrateInputs = createAsyncHydrator(
    (st) => {
      const hasMissingWt = collectWtMachines(st, cfgSt).some((m) => !cfgSt.wtInputs.has(m));
      if (cfgSt.dirty && cfgSt.shepherdDirty && cfgSt.summaryDirty && !hasMissingWt) return "";
      return buildConfigDigest(st);
    },
    (st) => hydrateConfigInputs(cfgSt, st),
  );

  view.cfg = cfgSt;
  return cfgSt;
}

export function renderConfig(view, cx, t, state) {
  const cfgSt = view.cfg;
  if (!cfgSt) {
    return div().p(16).text_size(12).text_color(t.dim).child("Config state not initialized.");
  }

  const digest = buildConfigDigest(state);
  const shDigest = buildShepherdDigest(state);
  const sumDigest = buildSummaryDigest(state);
  const hasMissingWt = collectWtMachines(state, cfgSt).some((m) => !cfgSt.wtInputs.has(m));
  const needsMain = !cfgSt.dirty && digest !== cfgSt.hydratedDigest;
  const needsShepherd = !cfgSt.shepherdDirty && shDigest !== cfgSt.shepherdHydratedDigest;
  const needsSummary = !cfgSt.summaryDirty && sumDigest !== cfgSt.summaryHydratedDigest;
  if (needsMain || needsShepherd || needsSummary || hasMissingWt) {
    cfgSt._hydrateInputs(cx, state);
  }

  const cfg = state.config || {};
  const connectedMachines = machines();
  const machineList = collectAvailableMachines(connectedMachines, [cfg.default_machine]);
  const sharedCtx = { cfgSt, connectedMachines, machineList };
  const mqCard = renderMergeQueueCard(view, t, state, sharedCtx);
  const escCard = renderEscalationCard(view, cx, t);
  const isOffline = Boolean(state?.hasSynced && (!state.bdOnline || !state.hubOnline));
  const offlineMsg = state?.offlineReason || (
    !state?.hubOnline && !state?.bdOnline
      ? "team-hub and bd serve are unreachable"
      : (!state?.hubOnline ? "team-hub is unreachable" : "bd serve is unreachable")
  );

  return v_flex()
    .id("team-panel-config")
    .size_full()
    .min_h(0)
    .bg(t.canvas)
    .text_color(t.foreground)
    .child(
      panelHeader(
        t,
        "config",
        "Config",
        "~/.config/herdr-team/config.toml",
        [
          refreshIconBtn(view, t, "config-btn-refresh", {
            tooltip: "Reload config and probe services",
            onClick: (_e, evCx) => {
              if (checking()) return;
              view.client.configLoaded = false;
              view.forceRefresh(evCx);
            },
          }),
        ],
        { id: "config-header" },
      ),
    )
    .when(isOffline, (el) =>
      el.child(
        offlineBanner(
          t,
          "config-offline-banner",
          offlineMsg,
          (_e, evCx) => {
            if (checking()) return;
            view.client.configLoaded = false;
            view.forceRefresh(evCx);
          },
        ),
      ),
    )
    .child(
      v_flex()
        .id("config-scroll")
        .flex_1()
        .min_h(0)
        .p(16)
        .gap(14)
        .overflow_y_scrollbar()
        .child(renderConnectionsCard(view, t, state, sharedCtx))
        .child(renderUpdatesCard(view, t, state, sharedCtx))
        .child(renderEndpointsCard(view, t, state, sharedCtx))
        .child(renderShepherdCard(view, t, state, sharedCtx))
        .child(renderSummaryCard(view, t, state, sharedCtx))
        .when(Boolean(escCard), (el) => el.child(escCard))
        .when(Boolean(mqCard), (el) => el.child(mqCard))
        .child(renderMaintenanceCard(view, t, state, sharedCtx)),
    );
}
