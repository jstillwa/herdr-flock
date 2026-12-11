// Fleet Summary (Overview) LLM configuration card for Config Studio.

import { div } from "gpui-kit";
import { h_flex } from "gpui-base";
import { checking } from "herdr";
import { makeSleepOpts } from "../../client_transport.js";
import { btn, bumpDataVersion, checkboxRow, setField } from "../ui.js";
import { renderPathInput } from "../path_picker.js";
import { renderModelDropdown } from "../model_picker.js";
import { statusPill, cfgFeedback, cfgInputWrap, labeledField, cardShell } from "./index.js";

export function resolveSummaryConfig(state) {
  const src = state?.config?.summary || {};
  const parsedTurns = Number(src.max_turns);
  return {
    enabled: src.enabled !== false,
    background_journal: src.background_journal !== false,
    api_url: String(src.api_url ?? "").trim(),
    model: String(src.model ?? "").trim(),
    api_key_file: String(src.api_key_file ?? "").trim(),
    api_key_env: String(src.api_key_env ?? "").trim(),
    auth_provider: String(src.auth_provider ?? "").trim(),
    max_turns: Number.isFinite(parsedTurns) && parsedTurns >= 1 ? parsedTurns : 3,
    api_key_status: String(src.api_key_status || "").trim(),
  };
}

export function buildSummaryFieldsDigest(state) {
  const sum = resolveSummaryConfig(state);
  return JSON.stringify([
    sum.enabled,
    sum.background_journal,
    sum.api_url,
    sum.model,
    sum.api_key_file,
    sum.api_key_env,
    sum.auth_provider,
    sum.max_turns,
  ]);
}

export function buildSummaryDigest(state) {
  const sum = resolveSummaryConfig(state);
  const keyStatus = sum.api_key_status || state?.summaryApiKeyStatus || "unconfigured";
  return JSON.stringify([
    sum.enabled,
    sum.background_journal,
    sum.api_url,
    sum.model,
    sum.api_key_file,
    sum.api_key_env,
    sum.auth_provider,
    sum.max_turns,
    keyStatus,
  ]);
}

function isValidHttpUrl(raw) {
  if (!raw.startsWith("http://") && !raw.startsWith("https://")) return false;
  try {
    const parsed = new URL(raw);
    return (parsed.protocol === "http:" || parsed.protocol === "https:") && Boolean(parsed.hostname);
  } catch {
    return false;
  }
}

export function runSaveSummary(view, evCx) {
  if (checking()) return;
  const cfgSt = view.cfg;
  if (!cfgSt || cfgSt.summaryBusy) return;

  const apiUrl = String(cfgSt.summaryApiUrlVal ?? "").trim();
  if (apiUrl && !isValidHttpUrl(apiUrl)) {
    cfgSt.summaryError = "API URL must be a valid http:// or https:// URL";
    cfgSt.summaryStatus = "";
    evCx.notify();
    return;
  }

  const model = String(cfgSt.summaryModelVal ?? "").trim();

  const maxTurnsRaw = String(cfgSt.summaryMaxTurnsVal ?? "").trim();
  const maxTurnsNum = Number.parseInt(maxTurnsRaw, 10);
  if (!/^\d+$/.test(maxTurnsRaw) || !Number.isFinite(maxTurnsNum) || maxTurnsNum < 1 || maxTurnsNum > 10) {
    cfgSt.summaryError = "MAX TURNS must be an integer between 1 and 10";
    cfgSt.summaryStatus = "";
    evCx.notify();
    return;
  }

  const authProvider = String(cfgSt.summaryAuthProviderVal ?? "").trim();
  if (authProvider && !/^[A-Za-z0-9_.-]{1,64}$/.test(authProvider)) {
    cfgSt.summaryError = "AUTH PROVIDER must be 1-64 alphanumeric/._- characters";
    cfgSt.summaryStatus = "";
    evCx.notify();
    return;
  }

  const apiKeyFile = String(cfgSt.summaryApiKeyFileVal ?? "").trim();
  const apiKeyEnv = String(cfgSt.summaryApiKeyEnvVal ?? "").trim();
  if (apiKeyEnv && !/^[A-Za-z_][A-Za-z0-9_]*$/.test(apiKeyEnv)) {
    cfgSt.summaryError = "API KEY ENV VAR must be a valid environment variable name";
    cfgSt.summaryStatus = "";
    evCx.notify();
    return;
  }

  const args = [
    "config",
    "set",
    cfgSt.summaryEnabled ? "--summary-enabled" : "--no-summary-enabled",
    "--summary-api-url",
    apiUrl,
    "--summary-model",
    model,
    "--summary-auth-provider",
    authProvider,
    "--summary-api-key-file",
    apiKeyFile,
    "--summary-api-key-env",
    apiKeyEnv,
    "--summary-max-turns",
    String(maxTurnsNum),
    "--summary-background-journal",
    cfgSt.summaryBackgroundJournal !== false ? "true" : "false",
    "--json",
  ];

  cfgSt.summaryBusy = true;
  cfgSt.summaryError = "";
  cfgSt.summaryStatus = "";
  evCx.notify();

  evCx.spawn(async (asyncCx) => {
    try {
      const res = await view.client.runTeamCli(args);
      if (!res?.ok) {
        cfgSt.summaryError = res?.error || "Failed to save Fleet Summary configuration";
        return;
      }
      cfgSt.summaryDirty = false;
      const savedSummary = res.data?.config?.summary || res.data?.summary || null;
      const nextKeyStatus = savedSummary?.api_key_status || "";
      if (nextKeyStatus) {
        cfgSt.summaryApiKeyStatus = nextKeyStatus;
        cfgSt.summaryApiKeyStatusDigest = buildSummaryFieldsDigest({
          config: { summary: savedSummary },
        });
      } else {
        cfgSt.summaryApiKeyStatusDigest = "";
      }
      view.client.configLoaded = false;
      await view.client.loadConfig(true).catch(() => null);
      cfgSt.summaryStatus = "Saved Fleet Summary settings to ~/.config/herdr-team/config.toml.";
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(makeSleepOpts(asyncCx)).catch(() => null);
      }
      bumpDataVersion();
    } catch (e) {
      cfgSt.summaryError = String(e?.detail || e?.message || e);
    } finally {
      cfgSt.summaryBusy = false;
      bumpDataVersion();
      asyncCx.notify();
    }
  });
}

function summaryKeyStatusPill(t, keyStatus, enabled) {
  if (!enabled || keyStatus === "unconfigured" || !keyStatus) {
    return statusPill(t, "Heuristic mode", true, true);
  }
  if (keyStatus === "loaded") {
    return statusPill(t, "Key loaded", true, false);
  }
  if (keyStatus === "env") {
    return statusPill(t, "Key via env", true, true);
  }
  return statusPill(t, "Key missing", false, false);
}

function summaryFieldCol(t, label, id, inp, focused, opts = {}) {
  const wrap = labeledField(t, label, cfgInputWrap(t, id, inp, focused));
  if (opts.width) return div().w(opts.width).flex_none().child(wrap);
  return div().flex_1().min_w(opts.minW || 220).child(wrap);
}

function renderSummaryEndpointRow(view, t, cfgSt, { inheritLabel, summaryHarness, summaryMachine }) {
  return h_flex()
    .gap(12)
    .flex_wrap()
    .child(
      summaryFieldCol(
        t,
        "API URL (OPENAI-COMPATIBLE)",
        "cfg-summary-api-url",
        cfgSt.summaryApiUrlInput,
        cfgSt.summaryApiUrlFocused,
        { minW: 260 },
      ),
    )
    .child(
      div()
        .flex_1()
        .min_w(220)
        .child(
          labeledField(
            t,
            "MODEL (OPTIONAL -- INHERITS SHEPHERD)",
            renderModelDropdown(t, {
              id: "cfg-summary-model",
              value: cfgSt.summaryModelVal,
              harness: summaryHarness,
              machine: summaryMachine,
              pickerState: cfgSt.summaryModelPicker,
              inputEl: cfgInputWrap(
                t,
                "cfg-summary-model-input",
                cfgSt.summaryModelInput,
                cfgSt.summaryModelFocused,
              ),
              allowBlank: true,
              blankLabel: inheritLabel,
              placeholder: inheritLabel,
              view,
              tooltip: "Choose Fleet Summary model override or inherit Shepherd model",
              onSelect: (chosen, evCx) => {
                cfgSt.hydrating = true;
                try {
                  setField(cfgSt, "summaryModelVal", cfgSt.summaryModelInput, chosen);
                } finally {
                  cfgSt.hydrating = false;
                }
                cfgSt.summaryDirty = true;
                cfgSt.summaryError = "";
                cfgSt.summaryStatus = "";
                evCx?.notify?.();
              },
            }),
          ),
        ),
    );
}

function renderSummaryAuthRows(t, cfgSt) {
  return [
    h_flex()
      .gap(12)
      .flex_wrap()
      .child(
        summaryFieldCol(
          t,
          "AUTH PROVIDER (~/.PI/AGENT/AUTH.JSON)",
          "cfg-summary-auth-provider",
          cfgSt.summaryAuthProviderInput,
          cfgSt.summaryAuthProviderFocused,
        ),
      )
      .child(
        div()
          .flex_1()
          .min_w(220)
          .child(
            labeledField(
              t,
              "API KEY FILE (0600)",
              renderPathInput(t, {
                id: "cfg-summary-api-key-file",
                inputEl: cfgInputWrap(
                  t,
                  "cfg-summary-api-key-file",
                  cfgSt.summaryApiKeyFileInput,
                  cfgSt.summaryApiKeyFileFocused,
                ),
                browseState: cfgSt.pathBrowse,
                machine: "local",
                initialPath: cfgSt.summaryApiKeyFileVal,
                mode: "file",
                onSelect: (chosen) => {
                  setField(cfgSt, "summaryApiKeyFileVal", cfgSt.summaryApiKeyFileInput, chosen);
                  cfgSt.summaryDirty = true;
                  cfgSt.summaryError = "";
                  cfgSt.summaryStatus = "";
                },
              }),
            ),
          ),
      ),
    h_flex()
      .gap(12)
      .flex_wrap()
      .child(
        summaryFieldCol(
          t,
          "API KEY ENV VAR",
          "cfg-summary-api-key-env",
          cfgSt.summaryApiKeyEnvInput,
          cfgSt.summaryApiKeyEnvFocused,
        ),
      )
      .child(
        summaryFieldCol(
          t,
          "MAX TURNS (1-10)",
          "cfg-summary-max-turns",
          cfgSt.summaryMaxTurnsInput,
          cfgSt.summaryMaxTurnsFocused,
          { width: 180 },
        ),
      ),
  ];
}

function backgroundJournalHint(cfgSt) {
  const apiUrl = String(cfgSt.summaryApiUrlVal || "").trim();
  const dest = apiUrl ? `Sends redacted turns to ${apiUrl}` : "Requires an API URL above";
  return `Auto-updates Room Drawer journal every 60s (20s in Overview). ${dest} (best-effort redaction).`;
}

function backgroundJournalTooltip(cfgSt) {
  const apiUrl = String(cfgSt.summaryApiUrlVal || "").trim();
  const dest = apiUrl || "configured summary LLM endpoint";
  return `Auto-record brief session milestones in the background while Herdr is open. Sends recent turns to ${dest} using best-effort secret redaction (not a confidentiality guarantee).`;
}

export function renderSummaryCard(view, t, state, { cfgSt }) {
  const resolved = resolveSummaryConfig(state);
  const fieldsDigest = buildSummaryFieldsDigest(state);
  const hasVerifiedStatus = Boolean(
    cfgSt.summaryApiKeyStatus &&
    cfgSt.summaryApiKeyStatusDigest &&
    cfgSt.summaryApiKeyStatusDigest === fieldsDigest &&
    state?.summaryApiKeyStatus === "env",
  );
  const keyStatus =
    resolved.api_key_status ||
    (hasVerifiedStatus ? cfgSt.summaryApiKeyStatus : "") ||
    state?.summaryApiKeyStatus ||
    cfgSt.summaryApiKeyStatus ||
    "unconfigured";
  const shepModel = String(cfgSt.shepherdModelVal || state?.config?.shepherd?.model || "inception/mercury-3").trim() || "inception/mercury-3";
  const inheritLabel = `Inherit Shepherd model (${shepModel})`;
  const summaryHarness = cfgSt.shepherdHarness || "pi";
  const summaryMachine = cfgSt.shepherdMachine || state?.config?.default_machine || "local";
  const feedback = cfgFeedback(t, "config-summary-feedback", cfgSt.summaryError, cfgSt.summaryStatus);

  return cardShell(
    t,
    "cfg-summary-card",
    "Fleet Summary (Overview)",
    "Configure optional OpenAI-compatible LLM summarization for the Overview panel (never sends raw secrets)",
    div()
      .id("cfg-summary-key-status")
      .child(summaryKeyStatusPill(t, keyStatus, cfgSt.summaryEnabled)),
    [
      checkboxRow(
        t,
        "cfg-summary-enabled",
        cfgSt.summaryEnabled,
        "Enabled",
        (_e, evCx) => {
          if (checking()) return;
          cfgSt.summaryEnabled = !cfgSt.summaryEnabled;
          cfgSt.summaryDirty = true;
          cfgSt.summaryError = "";
          cfgSt.summaryStatus = "";
          evCx.notify();
        },
        {
          boxId: "cfg-summary-enabled-box",
          hintId: "cfg-summary-enabled-hint",
          hint: "When unchecked or unconfigured, Overview uses local transcript extraction.",
          tooltip: "Enable or disable LLM summarization in Overview",
        },
      ),
      checkboxRow(
        t,
        "cfg-summary-background-journal",
        cfgSt.summaryBackgroundJournal !== false,
        "Background session journal",
        (_e, evCx) => {
          if (checking()) return;
          cfgSt.summaryBackgroundJournal = cfgSt.summaryBackgroundJournal === false;
          cfgSt.summaryDirty = true;
          cfgSt.summaryError = "";
          cfgSt.summaryStatus = "";
          evCx.notify();
        },
        {
          boxId: "cfg-summary-background-journal-box",
          hintId: "cfg-summary-background-journal-hint",
          hint: backgroundJournalHint(cfgSt),
          tooltip: backgroundJournalTooltip(cfgSt),
        },
      ),
      renderSummaryEndpointRow(view, t, cfgSt, { inheritLabel, summaryHarness, summaryMachine }),
      ...renderSummaryAuthRows(t, cfgSt),
      feedback,
      h_flex()
        .gap(8)
        .items_center()
        .child(
          div()
            .flex_1()
            .text_size(11)
            .text_color(t.dim)
            .child("Key lookup order: API Key File -> API Key Env Var -> Auth Provider"),
        )
        .child(
          btn(t, "cfg-summary-save", cfgSt.summaryBusy ? "Saving..." : "Save Summary", {
            primary: true,
            disabled: cfgSt.summaryBusy,
            icon: cfgSt.summaryBusy ? "spinner" : null,
            tooltip: "Save Fleet Summary settings to config.toml",
            onClick: (_e, evCx) => runSaveSummary(view, evCx),
          }),
        ),
    ].filter(Boolean),
  );
}
