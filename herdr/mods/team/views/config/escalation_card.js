// Escalation Rules, Quiet Hours, Global Snooze, and Outbound Webhook settings UI.

import { div } from "gpui-kit";
import { v_flex, h_flex, InputState } from "gpui-base";
import { checking } from "herdr";
import { makeSleepFn } from "../../client_transport.js";
import {
  btn,
  bumpDataVersion,
  pill,
  checkboxRow,
  bindField,
  setField,
  createAsyncHydrator,
  fieldLabel,
  inputBox,
  statusFeedbackBanner,
} from "../ui.js";
import {
  getEscalationConfig,
  saveEscalationConfig,
  getGlobalEscalationSnoozeUntil,
  setGlobalEscalationSnooze,
  clearGlobalEscalationSnooze,
  formatRemainingSnooze,
  isWithinQuietHours,
  parseClockMinutes,
  isValidOutboundWebhookUrl,
  dispatchEscalationWebhook,
} from "../helpers.js";

function bindEscInput(st, valKey, placeholder, initialValue = "", focusKey = "") {
  const inp = InputState.new({ placeholder, value: initialValue });
  return bindField(st, valKey, inp, {
    respectHydrating: true,
    focusKey,
    onDirty: (_next, s) => {
      s.dirty = true;
      s.error = "";
      s.status = "";
    },
  });
}

export function initEscalationEditorState(initialCfg = null) {
  const cfg = initialCfg || getEscalationConfig();
  const r0 = cfg.rules[0] || {};
  const r1 = cfg.rules[1] || {};
  const st = {
    hydrating: false,
    dirty: false,
    busy: false,
    testingWebhook: false,
    hydratedDigest: "",
    error: "",
    status: "",
    enabled: Boolean(cfg.enabled),
    quietEnabled: Boolean(cfg.quietHours?.enabled),
    quietStartVal: String(cfg.quietHours?.start || "22:00"),
    quietEndVal: String(cfg.quietHours?.end || "08:00"),
    allowCritical: cfg.quietHours?.allowCritical !== false,
    r0Enabled: r0.enabled !== false,
    r0MinAgeMinVal: String(Math.max(1, Math.round((r0.minAgeSec ?? 300) / 60))),
    r0MaxPriority: Number.isFinite(Number(r0.maxPriority)) ? Number(r0.maxPriority) : 1,
    r1Enabled: Boolean(r1.enabled),
    r1MinAgeMinVal: String(Math.max(1, Math.round((r1.minAgeSec ?? 900) / 60))),
    r1MaxPriority: Number.isFinite(Number(r1.maxPriority)) ? Number(r1.maxPriority) : 1,
    r1WebhookUrlVal: String(r1.webhookUrl || ""),
    quietStartFocused: false,
    quietEndFocused: false,
    r0MinAgeFocused: false,
    r1MinAgeFocused: false,
    r1WebhookUrlFocused: false,
  };

  st.quietStartInput = bindEscInput(st, "quietStartVal", "22:00", st.quietStartVal, "quietStartFocused");
  st.quietEndInput = bindEscInput(st, "quietEndVal", "08:00", st.quietEndVal, "quietEndFocused");
  st.r0MinAgeInput = bindEscInput(st, "r0MinAgeMinVal", "5", st.r0MinAgeMinVal, "r0MinAgeFocused");
  st.r1MinAgeInput = bindEscInput(st, "r1MinAgeMinVal", "15", st.r1MinAgeMinVal, "r1MinAgeFocused");
  st.r1WebhookUrlInput = bindEscInput(
    st,
    "r1WebhookUrlVal",
    "https://hooks.example.com/services/...",
    st.r1WebhookUrlVal,
    "r1WebhookUrlFocused",
  );
  st.hydratedDigest = JSON.stringify(cfg);

  st._hydrate = createAsyncHydrator(
    (c) => JSON.stringify(c),
    (c) => hydrateEscalationEditor(st, c),
  );
  return st;
}

export function hydrateEscalationEditor(st, cfg) {
  if (!st || st.dirty) return;
  const c = cfg || getEscalationConfig();
  const r0 = c.rules[0] || {};
  const r1 = c.rules[1] || {};
  st.hydrating = true;
  try {
    st.enabled = Boolean(c.enabled);
    st.quietEnabled = Boolean(c.quietHours?.enabled);
    st.allowCritical = c.quietHours?.allowCritical !== false;
    setField(st, "quietStartVal", st.quietStartInput, String(c.quietHours?.start || "22:00"));
    setField(st, "quietEndVal", st.quietEndInput, String(c.quietHours?.end || "08:00"));
    st.r0Enabled = r0.enabled !== false;
    setField(st, "r0MinAgeMinVal", st.r0MinAgeInput, String(Math.max(1, Math.round((r0.minAgeSec ?? 300) / 60))));
    st.r0MaxPriority = Number.isFinite(Number(r0.maxPriority)) ? Number(r0.maxPriority) : 1;
    st.r1Enabled = Boolean(r1.enabled);
    setField(st, "r1MinAgeMinVal", st.r1MinAgeInput, String(Math.max(1, Math.round((r1.minAgeSec ?? 900) / 60))));
    st.r1MaxPriority = Number.isFinite(Number(r1.maxPriority)) ? Number(r1.maxPriority) : 1;
    setField(st, "r1WebhookUrlVal", st.r1WebhookUrlInput, String(r1.webhookUrl || ""));
    st.hydratedDigest = JSON.stringify(c);
  } finally {
    st.hydrating = false;
  }
}

export function saveEscalationEditor(st, evCx) {
  if (checking() || !st) return false;
  const start = String(st.quietStartVal || "").trim();
  const end = String(st.quietEndVal || "").trim();
  if (st.quietEnabled && (parseClockMinutes(start) === null || parseClockMinutes(end) === null)) {
    st.error = "Quiet hours start and end must be valid 24h HH:MM times (e.g. 22:00 and 08:00)";
    st.status = "";
    evCx?.notify?.();
    return false;
  }
  const r0Min = Number.parseInt(String(st.r0MinAgeMinVal || "").trim(), 10);
  const r1Min = Number.parseInt(String(st.r1MinAgeMinVal || "").trim(), 10);
  if (!Number.isFinite(r0Min) || r0Min < 1 || r0Min > 1440) {
    st.error = "Sound & toast delay must be between 1 and 1440 minutes";
    st.status = "";
    evCx?.notify?.();
    return false;
  }
  if (!Number.isFinite(r1Min) || r1Min < 1 || r1Min > 1440) {
    st.error = "Webhook escalation delay must be between 1 and 1440 minutes";
    st.status = "";
    evCx?.notify?.();
    return false;
  }
  const whUrl = String(st.r1WebhookUrlVal || "").trim();
  if (st.r1Enabled && !isValidOutboundWebhookUrl(whUrl)) {
    st.error = "Enabled webhook rule requires an http:// or https:// URL";
    st.status = "";
    evCx?.notify?.();
    return false;
  }

  const prev = getEscalationConfig();
  const saved = saveEscalationConfig({
    enabled: Boolean(st.enabled),
    quietHours: {
      enabled: Boolean(st.quietEnabled),
      start: start || "22:00",
      end: end || "08:00",
      allowCritical: Boolean(st.allowCritical),
    },
    rules: [
      {
        ...(prev.rules[0] || {}),
        id: "rule-sound-toast",
        name: "Urgent blocked alert",
        enabled: Boolean(st.r0Enabled),
        categories: ["decide", "broken"],
        maxPriority: st.r0MaxPriority,
        minAgeSec: r0Min * 60,
        action: "sound_toast",
        cooldownSec: Math.max(60, r0Min * 60),
        webhookUrl: "",
      },
      {
        ...(prev.rules[1] || {}),
        id: "rule-outbound-webhook",
        name: "Stale escalation webhook",
        enabled: Boolean(st.r1Enabled),
        categories: ["decide", "broken"],
        maxPriority: st.r1MaxPriority,
        minAgeSec: r1Min * 60,
        action: "webhook",
        cooldownSec: Math.max(300, r1Min * 60),
        webhookUrl: whUrl,
      },
    ],
  });
  st.dirty = false;
  st.hydratedDigest = JSON.stringify(saved);
  st.error = "";
  st.status = "Saved escalation rules";
  evCx?.notify?.();
  return true;
}

export function testEscalationWebhook(st, evCx) {
  if (checking() || !st || st.testingWebhook) return;
  const url = String(st.r1WebhookUrlVal || "").trim();
  if (!isValidOutboundWebhookUrl(url)) {
    st.error = "Enter a valid http:// or https:// webhook URL before testing";
    st.status = "";
    evCx?.notify?.();
    return;
  }
  st.testingWebhook = true;
  st.error = "";
  st.status = "";
  evCx?.notify?.();

  evCx.spawn(async (asyncCx) => {
    try {
      await dispatchEscalationWebhook(
        url,
        {
          event: "herdr.escalation.test",
          timestamp: new Date().toISOString(),
          message: "Test escalation webhook from Herdr Team",
        },
        { sleep: makeSleepFn(asyncCx) },
      );
      st.status = "Test webhook delivered";
    } catch (e) {
      st.error = `Webhook test failed: ${String(e?.message || e)}`;
    } finally {
      st.testingWebhook = false;
      bumpDataVersion();
      asyncCx.notify();
    }
  });
}

function renderPrioritySelector(t, idPrefix, selectedPri, onSelect) {
  return h_flex()
    .gap(4)
    .items_center()
    .children(
      [0, 1, 2, 3, 4].map((pNum) =>
        pill(
          t,
          `${idPrefix}-p${pNum}`,
          `<= P${pNum}`,
          selectedPri === pNum,
          (_e, evCx) => onSelect(pNum, evCx),
          {
            px: 6,
            py: 2,
            textSize: 10,
            rounded: 4,
            tooltip: `Match attention items with priority P${pNum} or higher urgency`,
          },
        ),
      ),
    );
}

function renderEscalationHeader(t, st, idPrefix) {
  return h_flex()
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
        .child(div().text_size(13).font_semibold().child("Escalation Rules & Quiet Hours"))
        .child(div().text_size(11).text_color(t.dim).child("Sound, toast, and outbound webhook rules with quiet hours and global snooze")),
    )
    .child(
      pill(
        t,
        `${idPrefix}-enabled-toggle`,
        st.enabled ? "Enabled" : "Disabled",
        st.enabled,
        (_e, evCx) => { st.enabled = !st.enabled; st.dirty = true; evCx.notify(); },
        { px: 8, py: 3, textSize: 10.5, tooltip: st.enabled ? "Disable all escalation rule triggers" : "Enable escalation rule triggers" },
      ),
    );
}

function renderEscalationSnoozeBar(t, st, idPrefix, snoozeRem, inQuiet) {
  return h_flex()
    .id(`${idPrefix}-snooze-bar`)
    .p(8)
    .gap(6)
    .flex_wrap()
    .items_center()
    .rounded(7)
    .bg(t.surface)
    .border_1()
    .border_color(snoozeRem ? t.working + "55" : t.border)
    .child(
      div()
        .text_size(11)
        .font_semibold()
        .text_color(snoozeRem ? t.working : (inQuiet ? t.accent : t.foreground))
        .child(snoozeRem ? `Global snooze active (${snoozeRem} remaining)` : (inQuiet ? "Quiet hours active now" : "Escalations active")),
    )
    .child(div().flex_1())
    .child(
      btn(t, `${idPrefix}-snooze-15m`, "Snooze 15m", {
        px: 7, py: 3, textSize: 10.5, tooltip: "Pause all escalation alerts globally for 15 minutes",
        onClick: (_e, evCx) => {
          if (checking()) return;
          setGlobalEscalationSnooze(15 * 60 * 1000);
          st.status = "Escalations snoozed for 15m";
          st.error = "";
          evCx.notify();
        },
      }),
    )
    .child(
      btn(t, `${idPrefix}-snooze-1h`, "Snooze 1h", {
        px: 7, py: 3, textSize: 10.5, tooltip: "Pause all escalation alerts globally for 1 hour",
        onClick: (_e, evCx) => {
          if (checking()) return;
          setGlobalEscalationSnooze(60 * 60 * 1000);
          st.status = "Escalations snoozed for 1h";
          st.error = "";
          evCx.notify();
        },
      }),
    )
    .when(Boolean(snoozeRem), (el) =>
      el.child(
        btn(t, `${idPrefix}-snooze-wake`, "Wake", {
          primary: true, px: 7, py: 3, textSize: 10.5, tooltip: "Cancel global snooze and resume escalation alerts",
          onClick: (_e, evCx) => {
            if (checking()) return;
            clearGlobalEscalationSnooze();
            st.status = "Global snooze cleared";
            st.error = "";
            evCx.notify();
          },
        }),
      ),
    );
}

function renderEscalationQuietHoursBox(t, st, idPrefix) {
  return v_flex()
    .id(`${idPrefix}-quiet-box`)
    .p(9)
    .gap(7)
    .rounded(7)
    .bg(t.surface)
    .border_1()
    .border_color(t.border)
    .child(
      checkboxRow(
        t, `${idPrefix}-quiet-enabled`, Boolean(st.quietEnabled),
        "Quiet hours (suppress non-critical sound, toast, and webhook escalations)",
        (_e, evCx) => { st.quietEnabled = !st.quietEnabled; st.dirty = true; evCx.notify(); },
        { tooltip: "Enable scheduled quiet hours window" },
      ),
    )
    .child(
      h_flex()
        .gap(8)
        .items_center()
        .child(v_flex().w(110).gap(3).child(fieldLabel(t, "START (24H)")).child(inputBox(t, `${idPrefix}-quiet-start`, st.quietStartInput, { height: 28, px: 8, textSize: 11.5, focused: st.quietStartFocused })))
        .child(v_flex().w(110).gap(3).child(fieldLabel(t, "END (24H)")).child(inputBox(t, `${idPrefix}-quiet-end`, st.quietEndInput, { height: 28, px: 8, textSize: 11.5, focused: st.quietEndFocused })))
        .child(
          div().flex_1().pt(14).child(
            checkboxRow(
              t, `${idPrefix}-quiet-critical`, Boolean(st.allowCritical), "Allow P0 critical",
              (_e, evCx) => { st.allowCritical = !st.allowCritical; st.dirty = true; evCx.notify(); },
              { tooltip: "Still trigger rules for P0 critical items during quiet hours" },
            ),
          ),
        ),
    );
}

function renderEscalationRuleZeroBox(t, st, idPrefix) {
  return v_flex()
    .id(`${idPrefix}-rule-0`)
    .p(9)
    .gap(7)
    .rounded(7)
    .bg(t.surface)
    .border_1()
    .border_color(t.border)
    .child(
      checkboxRow(
        t, `${idPrefix}-r0-enabled`, Boolean(st.r0Enabled), "Rule 1: Sound + Toast when blocked",
        (_e, evCx) => { st.r0Enabled = !st.r0Enabled; st.dirty = true; evCx.notify(); },
        { tooltip: "Trigger sound and toast notification when an urgent item stays blocked" },
      ),
    )
    .child(
      h_flex()
        .gap(8)
        .flex_wrap()
        .items_center()
        .child(div().text_size(11).text_color(t.muted).child("After (min):"))
        .child(div().w(68).child(inputBox(t, `${idPrefix}-r0-min`, st.r0MinAgeInput, { height: 28, px: 8, textSize: 11.5, focused: st.r0MinAgeFocused })))
        .child(div().text_size(11).text_color(t.muted).child("Priority:"))
        .child(renderPrioritySelector(t, `${idPrefix}-r0-pri`, st.r0MaxPriority, (pNum, evCx) => { st.r0MaxPriority = pNum; st.dirty = true; evCx.notify(); })),
    );
}

function renderEscalationRuleOneBox(t, st, idPrefix) {
  return v_flex()
    .id(`${idPrefix}-rule-1`)
    .p(9)
    .gap(7)
    .rounded(7)
    .bg(t.surface)
    .border_1()
    .border_color(t.border)
    .child(
      checkboxRow(
        t, `${idPrefix}-r1-enabled`, Boolean(st.r1Enabled), "Rule 2: Outbound Webhook when stale",
        (_e, evCx) => { st.r1Enabled = !st.r1Enabled; st.dirty = true; evCx.notify(); },
        { tooltip: "Send an outbound HTTP POST webhook when an urgent item remains blocked past threshold" },
      ),
    )
    .child(
      h_flex()
        .gap(8)
        .flex_wrap()
        .items_center()
        .child(div().text_size(11).text_color(t.muted).child("After (min):"))
        .child(div().w(68).child(inputBox(t, `${idPrefix}-r1-min`, st.r1MinAgeInput, { height: 28, px: 8, textSize: 11.5, focused: st.r1MinAgeFocused })))
        .child(div().text_size(11).text_color(t.muted).child("Priority:"))
        .child(renderPrioritySelector(t, `${idPrefix}-r1-pri`, st.r1MaxPriority, (pNum, evCx) => { st.r1MaxPriority = pNum; st.dirty = true; evCx.notify(); })),
    )
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(
          div().flex_1().min_w(0).child(
            inputBox(t, `${idPrefix}-r1-url`, st.r1WebhookUrlInput, { height: 28, px: 8, textSize: 11.5, focused: st.r1WebhookUrlFocused }),
          ),
        )
        .child(
          btn(t, `${idPrefix}-test-webhook`, st.testingWebhook ? "Testing..." : "Test", {
            disabled: st.testingWebhook, px: 8, py: 4, textSize: 10.5,
            tooltip: "Send a test JSON POST payload to the configured outbound webhook URL",
            onClick: (_e, evCx) => testEscalationWebhook(st, evCx),
          }),
        ),
    );
}

export function renderEscalationEditorContent(t, st, cx, { idPrefix = "esc", showHeader = true } = {}) {
  const liveCfg = getEscalationConfig();
  const digest = JSON.stringify(liveCfg);
  if (!st.dirty && digest !== st.hydratedDigest && typeof st._hydrate === "function") {
    st._hydrate(cx, liveCfg);
  }
  const snoozeUntil = getGlobalEscalationSnoozeUntil();
  const snoozeRem = snoozeUntil > 0 ? formatRemainingSnooze(snoozeUntil) : "";
  const inQuiet = isWithinQuietHours({ enabled: st.quietEnabled, start: st.quietStartVal, end: st.quietEndVal });
  const feedbackEl = statusFeedbackBanner(t, `${idPrefix}-feedback`, st.error, st.status, { mx: 0, mt: 0, py: 7, textSize: 11 });

  return v_flex()
    .id(`${idPrefix}-root`)
    .gap(10)
    .when(showHeader, (el) => el.child(renderEscalationHeader(t, st, idPrefix)))
    .child(renderEscalationSnoozeBar(t, st, idPrefix, snoozeRem, inQuiet))
    .child(renderEscalationQuietHoursBox(t, st, idPrefix))
    .child(renderEscalationRuleZeroBox(t, st, idPrefix))
    .child(renderEscalationRuleOneBox(t, st, idPrefix))
    .when(Boolean(feedbackEl), (el) => el.child(feedbackEl))
    .child(
      h_flex()
        .justify_end()
        .gap(8)
        .child(
          btn(t, `${idPrefix}-save-btn`, "Save rules", {
            primary: true, px: 10, py: 5, textSize: 11,
            tooltip: "Save escalation rules and quiet hours",
            onClick: (_e, evCx) => saveEscalationEditor(st, evCx),
          }),
        ),
    );
}

export function renderEscalationCard(view, cx, t) {
  const escSt = view.cfg?.escalation;
  if (!escSt) return null;
  return v_flex()
    .id("config-card-escalations")
    .flex_none()
    .p(14)
    .gap(10)
    .rounded(10)
    .border_1()
    .border_color(t.border)
    .bg(t.chrome)
    .child(renderEscalationEditorContent(t, escSt, cx, { idPrefix: "cfg-esc", showHeader: true }));
}
