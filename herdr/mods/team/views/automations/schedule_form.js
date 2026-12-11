// Schedule editor, save logic, settings form, and run history tab.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking, terminals } from "herdr";
import { SCHEDULE_KINDS } from "../../constants.js";
import { btn, isBusyKey, pill, runBusyKey, toggleSwitch, checkboxRow, fieldLabel, inputBox, textareaBox, setField } from "../ui.js";
import { openBeadDetail, focusAgentInRoom, formatShortTime, getIdentityContext, hasHubFeature, isCanonicalMachine, isCanonicalTerminal, normalizeMachineId, routeForCanonicalTerminal } from "../helpers.js";
import { hydrateTargetState, renderTargetSection } from "./target_section.js";

const INTERVAL_PRESETS = [
  { id: "15m", label: "15m", sec: "900" },
  { id: "1h", label: "1h", sec: "3600" },
  { id: "6h", label: "6h", sec: "21600" },
  { id: "24h", label: "24h", sec: "86400" },
];

const TZ_PRESETS = [
  { id: "utc", label: "UTC" },
  { id: "la", label: "America/Los_Angeles" },
  { id: "ny", label: "America/New_York" },
];

const WEEKDAY_ORDER = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
const WEEKDAY_LABELS = {
  mon: "Mon",
  tue: "Tue",
  wed: "Wed",
  thu: "Thu",
  fri: "Fri",
  sat: "Sat",
  sun: "Sun",
};

export function parseWeeklySpec(raw) {
  const s = String(raw || "").trim();
  const atIdx = s.indexOf("@");
  if (atIdx < 0) {
    return { days: null, time: s };
  }
  const daysPart = s.slice(0, atIdx);
  const timePart = s.slice(atIdx + 1).trim();
  const days = new Set();
  for (const chunk of daysPart.split(",")) {
    const d = chunk.trim().toLowerCase();
    if (WEEKDAY_ORDER.includes(d)) days.add(d);
  }
  return { days, time: timePart };
}

export function buildScheduleSpecForSave(st) {
  const kind = st.schedKind || "interval";
  if (kind === "interval") return "";
  const raw = String(st.specVal || "").trim();
  if (kind === "weekly") {
    if (raw.includes("@")) return raw;
    const days = WEEKDAY_ORDER.filter((d) => st.weeklyDays && st.weeklyDays.has(d));
    const effDays = days.length > 0 ? days : ["fri"];
    const time = raw || "17:00";
    return `${effDays.join(",")}@${time}`;
  }
  return raw;
}

export function loadScheduleIntoEditor(view, auto, isNew = false, opts = {}) {
  const st = view.auto;
  if (!st) return;
  const src = auto || {};
  st.hydrating = true;
  try {
    if (!st.isNew && st.hasLoaded && st.selectedId) {
      st.prevSelectedKind = st.selectedKind;
      st.prevSelectedId = st.selectedId;
    }
    st._loadHydrator?.clear();
    st.loadSeq = (st.loadSeq || 0) + 1;
    st.busy = false;
    st.selectedKind = "schedule";
    st.isNew = Boolean(isNew);
    st.hasLoaded = !isNew && Boolean(src.id);
    st.selectedId = isNew ? "" : String(src.id || "");
    if (!isNew && st.selectedId) {
      st.prevSelectedKind = "schedule";
      st.prevSelectedId = st.selectedId;
    }
    if (isNew || st.rightTab === "events") st.rightTab = "settings";
    st.dirty = Boolean(opts.markDirty);
    st.confirmDelete = false;
    st.confirmDiscard = false;
    st.ruleScopeMenuOpen = false;
    st.revealedSecret = "";
    st.revealedSecretForId = "";
    if (!opts.preserveFeedback) {
      st.error = "";
      st.status = "";
    }

    st.schedEnabled = src.enabled !== undefined ? Boolean(src.enabled) : true;
    const rawAutoKind = String(src.kind || "schedule").trim().toLowerCase();
    st.autoKind = rawAutoKind === "wave" ? "wave" : "schedule";
    setField(st, "epicIdVal", st.epicIdInput, String(src.epic_id || ""));
    setField(st, "mergeIntoVal", st.mergeIntoInput, String(src.merge_into || ""));
    st.autoMerge = src.auto_merge !== undefined ? Boolean(src.auto_merge) : false;
    setField(
      st,
      "maxRunsVal",
      st.maxRunsInput,
      src.max_concurrent_runs !== undefined && src.max_concurrent_runs !== null ? String(src.max_concurrent_runs) : "",
    );

    const rawKind = String(src.schedule_kind || "interval").trim().toLowerCase();
    st.schedKind = SCHEDULE_KINDS.some((k) => k.id === rawKind) ? rawKind : "interval";

    const rawSpec = String(src.schedule_spec || "").trim();
    if (st.schedKind === "weekly") {
      const parsed = parseWeeklySpec(rawSpec);
      st.weeklyDays = parsed.days && parsed.days.size > 0 ? parsed.days : new Set(["fri"]);
      setField(st, "specVal", st.specInput, parsed.time || "17:00");
    } else {
      st.weeklyDays = new Set(["fri"]);
      setField(st, "specVal", st.specInput, rawSpec);
    }

    setField(st, "intervalVal", st.intervalInput, String(src.interval_sec || 3600));
    setField(st, "tzVal", st.tzInput, String(src.timezone || "UTC"));

    hydrateTargetState(st.target, src, {
      defaultMode: "temp",
      defaultAgent: opts.defaultAgent,
      defaultTeam: opts.defaultTeam,
    });

    setField(st, "nameVal", st.nameInput, String(src.name || ""));
    setField(st, "promptVal", st.promptInput, String(src.prompt || ""));

    st.lastLoadedDigest = isNew ? "" : JSON.stringify(src);
  } finally {
    st.hydrating = false;
  }
}

export function saveSchedule(view, cx, state) {
  if (checking()) return;
  const st = view.auto;
  if (!st || st.busy) return;

  const name = String(st.nameVal || "").trim();
  const prompt = String(st.promptVal || "").trim();
  const tgt = st.target;
  const targetMode = tgt.mode || "temp";
  const autoKind = st.autoKind === "wave" ? "wave" : "schedule";
  const epicId = String(st.epicIdVal || "").trim();
  const mergeInto = String(st.mergeIntoVal || "").trim();
  const schedKind = st.schedKind || "interval";
  const tz = String(st.tzVal || "").trim() || "UTC";

  if (!name) {
    st.error = "Name is required";
    cx.notify();
    return;
  }
  if (autoKind === "wave") {
    if (!epicId || /\s/.test(epicId)) {
      st.error = "Epic bead ID is required for wave automations";
      cx.notify();
      return;
    }
    if (!mergeInto || /\s/.test(mergeInto) || mergeInto === "HEAD" || mergeInto.startsWith("-")) {
      st.error = "Target merge_into branch name is required for wave automations";
      cx.notify();
      return;
    }
  } else if (!prompt) {
    st.error = "Mission prompt is required";
    cx.notify();
    return;
  }
  if (targetMode === "team" && !String(tgt.team || "").trim()) {
    st.error = "Select a team preset for team mode";
    cx.notify();
    return;
  }
  const isCopilotMode = targetMode === "shepherd_digest" || targetMode === "shepherd_memory_upkeep";
  if (autoKind !== "wave" && targetMode !== "team" && !isCopilotMode && !String(tgt.agent || "").trim()) {
    st.error = "Select an agent";
    cx.notify();
    return;
  }

  let maxConcurrentRuns = null;
  const rawMaxRuns = String(st.maxRunsVal || "").trim();
  if (autoKind === "wave" && rawMaxRuns) {
    const parsedMax = Number.parseInt(rawMaxRuns, 10);
    if (!Number.isFinite(parsedMax) || parsedMax < 1 || parsedMax > 64) {
      st.error = "Max concurrent runs must be an integer between 1 and 64";
      cx.notify();
      return;
    }
    maxConcurrentRuns = parsedMax;
  }

  const intervalNum = Number.parseInt(String(st.intervalVal || "3600").trim(), 10);
  if (autoKind === "schedule" && schedKind === "interval" && (!Number.isFinite(intervalNum) || intervalNum < 1)) {
    st.error = "Interval must be an integer >= 1 second";
    cx.notify();
    return;
  }

  const spec = buildScheduleSpecForSave(st);
  if (autoKind === "schedule" && schedKind !== "interval" && !spec) {
    st.error = schedKind === "cron" ? "Cron expression is required" : "Schedule time is required (HH:MM)";
    cx.notify();
    return;
  }

  const idCtx = getIdentityContext(state);
  const rawMachine = String(tgt.machine || "").trim();
  let machine = rawMachine;
  if (rawMachine) {
    if (isCanonicalMachine(rawMachine)) {
      machine = rawMachine;
    } else if (idCtx) {
      const normMach = normalizeMachineId(rawMachine, idCtx);
      if (!normMach.ok || !isCanonicalMachine(normMach.canonical)) {
        st.error = normMach.error || `Cannot resolve machine '${rawMachine}'`;
        cx.notify();
        return;
      }
      machine = normMach.canonical;
    } else if (state?.identityStatus === "unavailable") {
      st.error = state.identityError || "Desktop identity is unavailable; cannot save machine target";
      cx.notify();
      return;
    }
  }

  const defaultAgent = (state?.agentProfiles || [])[0]?.slug || "coder";
  const isCreate = Boolean(st.isNew || !st.selectedId);
  const includeMachine = isCreate || tgt.identityState !== "unresolved" || Boolean(machine);
  const hasWaveFeature = hasHubFeature(state, "wave_automations");
  const payload = {
    name,
    enabled: Boolean(st.schedEnabled),
    ...(autoKind === "wave" || hasWaveFeature
      ? {
          kind: autoKind,
          epic_id: autoKind === "wave" ? epicId : "",
          merge_into: autoKind === "wave" ? mergeInto : "",
          auto_merge: autoKind === "wave" ? Boolean(st.autoMerge) : false,
          max_concurrent_runs: autoKind === "wave" ? maxConcurrentRuns : null,
        }
      : {}),
    schedule_kind: schedKind,
    schedule_spec: spec,
    interval_sec: Number.isFinite(intervalNum) && intervalNum >= 1 ? intervalNum : 3600,
    timezone: tz,
    target_mode: targetMode,
    agent: targetMode === "team" ? (tgt.agent || defaultAgent) : (isCopilotMode ? "shepherd" : tgt.agent),
    team_slug: targetMode === "team" ? tgt.team : "",
    ...(includeMachine ? { machine: isCopilotMode ? "" : machine } : {}),
    project: String(tgt.projectVal || "").trim(),
    repo: targetMode === "shepherd_digest" ? "" : String(tgt.repoVal || "").trim(),
    bypass_permissions: targetMode === "persistent" || isCopilotMode ? false : Boolean(tgt.bypass),
    prompt,
  };

  const targetId = String(st.selectedId || "");
  const busyKey = `detail:schedule:${isCreate ? "new" : (targetId || "new")}`;
  const myLoadSeq = st.loadSeq || 0;
  runBusyKey(
    cx,
    st,
    busyKey,
    { isActive: () => (st.loadSeq || 0) === myLoadSeq },
    async (_asyncCx, sleepOpts) => {
      const saved = isCreate
        ? await view.client.createAutomation(payload, sleepOpts)
        : await view.client.updateAutomation(targetId, payload, sleepOpts);
      if ((st.loadSeq || 0) !== myLoadSeq) {
        if (typeof view.refreshHubAfterMutation === "function") {
          await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
        } else {
          view.bumpRefresh();
        }
        return;
      }
      loadScheduleIntoEditor(view, saved || payload, false, { preserveFeedback: true });
      st.status = `Saved schedule "${saved?.name || name}"`;
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
  );
}

function renderWaveScheduleBox(t, st, activeAuto) {
  return v_flex()
    .gap(8)
    .p(10)
    .rounded(8)
    .border_1()
    .border_color(t.border)
    .bg(t.surface)
    .child(
      h_flex()
        .gap(12)
        .items_end()
        .child(v_flex().flex_1().min_w(0).gap(4).child(fieldLabel(t, "EPIC BEAD ID", { size: 10 })).child(inputBox(t, "auto-wave-epic-input", st.epicIdInput)))
        .child(v_flex().w(170).gap(4).child(fieldLabel(t, "MERGE INTO BRANCH", { size: 10 })).child(inputBox(t, "auto-wave-merge-into-input", st.mergeIntoInput)))
        .child(v_flex().w(150).gap(4).child(fieldLabel(t, "MAX CONCURRENT RUNS", { size: 10 })).child(inputBox(t, "auto-wave-max-runs-input", st.maxRunsInput))),
    )
    .child(
      checkboxRow(
        t, "auto-wave-auto-merge", Boolean(st.autoMerge), "Auto-merge verified child branches and close on completion",
        (_e, evCx) => { st.autoMerge = !st.autoMerge; st.dirty = true; st.confirmDiscard = false; evCx.notify(); },
        { tooltip: "Require passing handoff verification before merging completed child branches" },
      ),
    )
    .when(Boolean(activeAuto), (inner) =>
      inner.child(h_flex().gap(14).pt(2).text_size(10.5).text_color(t.dim).child(`Last run: ${activeAuto.last_run_at ? formatShortTime(activeAuto.last_run_at) : "never"}`)),
    );
}

function renderRecurringScheduleBox(t, st, activeAuto, specLabel) {
  return v_flex()
    .gap(6)
    .p(10)
    .rounded(8)
    .border_1()
    .border_color(t.border)
    .bg(t.surface)
    .child(fieldLabel(t, "SCHEDULE TYPE", { size: 10 }))
    .child(
      h_flex()
        .flex_wrap()
        .gap(5)
        .children(
          SCHEDULE_KINDS.map((k) =>
            pill(
              t, `auto-sched-kind-${k.id}`, k.label, st.schedKind === k.id,
              (_e, evCx) => {
                const prev = st.schedKind;
                st.schedKind = k.id;
                st.dirty = true;
                st.confirmDiscard = false;
                if (k.id === "daily" || k.id === "weekdays" || k.id === "weekly") {
                  if (!String(st.specVal || "").trim() || prev === "cron" || prev === "interval") {
                    setField(st, "specVal", st.specInput, "09:00");
                  }
                } else if (k.id === "cron") {
                  if (!String(st.specVal || "").trim() || /^\d{2}:\d{2}$/.test(String(st.specVal || "").trim())) {
                    setField(st, "specVal", st.specInput, "0 9 * * 1-5");
                  }
                }
                evCx.notify();
              },
              { bgInactive: t.raised, tooltip: `Trigger on a ${k.label.toLowerCase()} cadence` },
            ),
          ),
        ),
    )
    .when(st.schedKind === "interval", (el) =>
      el.child(
        h_flex()
          .gap(10)
          .items_end()
          .child(v_flex().w(180).gap(4).child(fieldLabel(t, "INTERVAL (SECONDS)", { size: 10 })).child(inputBox(t, "auto-sched-interval-input", st.intervalInput)))
          .child(
            h_flex()
              .gap(5)
              .children(
                INTERVAL_PRESETS.map((p) =>
                  pill(
                    t, `auto-sched-preset-${p.id}`, p.label, String(st.intervalVal || "").trim() === p.sec,
                    (_e, evCx) => { setField(st, "intervalVal", st.intervalInput, p.sec); st.dirty = true; st.confirmDiscard = false; evCx.notify(); },
                    { bgInactive: t.raised, tooltip: `Set interval to ${p.label} (${p.sec}s)` },
                  ),
                ),
              ),
          ),
      ),
    )
    .when(st.schedKind === "weekly", (el) =>
      el.child(
        v_flex()
          .gap(4)
          .child(fieldLabel(t, "DAYS OF WEEK", { size: 10 }))
          .child(
            h_flex()
              .flex_wrap()
              .gap(5)
              .children(
                WEEKDAY_ORDER.map((day) => {
                  const active = st.weeklyDays.has(day);
                  return pill(
                    t, `auto-sched-day-${day}`, WEEKDAY_LABELS[day], active,
                    (_e, evCx) => {
                      if (st.weeklyDays.has(day) && st.weeklyDays.size > 1) st.weeklyDays.delete(day);
                      else st.weeklyDays.add(day);
                      st.dirty = true;
                      st.confirmDiscard = false;
                      evCx.notify();
                    },
                    { bgInactive: t.raised, tooltip: active ? `Remove ${WEEKDAY_LABELS[day]} from weekly schedule` : `Include ${WEEKDAY_LABELS[day]} in weekly schedule` },
                  );
                }),
              ),
          ),
      ),
    )
    .when(st.schedKind !== "interval", (el) =>
      el.child(
        h_flex()
          .gap(12)
          .items_end()
          .child(v_flex().w(190).gap(4).child(fieldLabel(t, specLabel, { size: 10 })).child(inputBox(t, "auto-sched-spec-input", st.specInput)))
          .child(
            v_flex()
              .flex_1()
              .min_w(0)
              .gap(4)
              .child(fieldLabel(t, "TIMEZONE", { size: 10 }))
              .child(
                h_flex()
                  .gap(6)
                  .items_center()
                  .child(v_flex().flex_1().min_w(0).child(inputBox(t, "auto-sched-tz-input", st.tzInput)))
                  .children(
                    TZ_PRESETS.map((tz) =>
                      pill(
                        t, `auto-sched-tz-${tz.id}`, tz.id === "utc" ? "UTC" : (tz.id === "la" ? "PT" : "ET"),
                        String(st.tzVal || "").trim() === tz.label,
                        (_e, evCx) => { setField(st, "tzVal", st.tzInput, tz.label); st.dirty = true; st.confirmDiscard = false; evCx.notify(); },
                        { bgInactive: t.raised, tooltip: `Set schedule timezone to ${tz.label}` },
                      ),
                    ),
                  ),
              ),
          ),
      ),
    )
    .when(Boolean(activeAuto), (inner) =>
      inner.child(
        h_flex()
          .gap(14)
          .pt(2)
          .text_size(10.5)
          .text_color(t.dim)
          .child(`Last run: ${activeAuto.last_run_at ? formatShortTime(activeAuto.last_run_at) : "never"}`)
          .child(`Next run: ${activeAuto.next_run_at ? formatShortTime(activeAuto.next_run_at) : "-"}`),
      ),
    );
}

export function renderScheduleSettings(_view, t, state, st) {
  const activeAuto = (state.automations || []).find((a) => a.id === st.selectedId) || null;
  const isWave = st.autoKind === "wave";
  const showKindToggle = hasHubFeature(state, "wave_automations") || isWave;
  const specLabel = st.schedKind === "cron" ? "CRON EXPRESSION" : "TIME (HH:MM)";

  return v_flex()
    .id("auto-sched-settings")
    .flex_1()
    .min_h(0)
    .p(16)
    .gap(12)
    .overflow_y_scrollbar()
    .child(
      h_flex()
        .gap(12)
        .items_end()
        .child(v_flex().flex_1().min_w(0).gap(4).child(fieldLabel(t, "NAME", { size: 10 })).child(inputBox(t, "auto-sched-name-input", st.nameInput)))
        .child(
          v_flex()
            .flex_none()
            .gap(4)
            .child(fieldLabel(t, "ENABLED", { size: 10 }))
            .child(
              toggleSwitch(
                t, "auto-sched-enabled", st.schedEnabled, st.schedEnabled ? "Enabled" : "Paused",
                (_e, evCx) => { st.schedEnabled = !st.schedEnabled; st.dirty = true; st.confirmDiscard = false; evCx.notify(); },
                { tooltip: st.schedEnabled ? "Pause this automation" : "Enable this automation" },
              ),
            ),
        ),
    )
    .when(showKindToggle, (el) =>
      el.child(
        h_flex()
          .gap(6)
          .items_center()
          .child(fieldLabel(t, "MODE", { size: 10 }))
          .child(pill(t, "auto-kind-schedule", "Schedule", !isWave, (_e, evCx) => { st.autoKind = "schedule"; st.dirty = true; st.confirmDiscard = false; evCx.notify(); }, { bgInactive: t.raised, tooltip: "Run on a recurring calendar or interval schedule" }))
          .child(pill(t, "auto-kind-wave", "Wave", isWave, (_e, evCx) => { st.autoKind = "wave"; st.dirty = true; st.confirmDiscard = false; evCx.notify(); }, { bgInactive: t.raised, tooltip: "Spawn ready children of an epic up to cap" })),
      ),
    )
    .when(isWave, (el) => el.child(renderWaveScheduleBox(t, st, activeAuto)))
    .when(!isWave, (el) => el.child(renderRecurringScheduleBox(t, st, activeAuto, specLabel)))
    .child(
      renderTargetSection(t, state, st.target, {
        idPrefix: "auto-sched",
        bypassLabel: isWave ? "Bypass permissions / sandbox on wave child launch" : "Bypass permissions / sandbox on scheduled launch",
        onDirty: () => { st.dirty = true; },
      }),
    )
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, isWave ? "EXTRA WORKER INSTRUCTIONS (OPTIONAL)" : "MISSION PROMPT", { size: 10 }))
        .child(textareaBox(t, "auto-sched-prompt-input", st.promptInput, 5, { minH: 88, rowPad: 16, pad: 7 })),
    );
}

export function renderScheduleRunsTab(t, state, st, { onTriggerRunNow }) {
  const runs = (state.automationRuns || []).filter((r) => r.automation_id === st.selectedId);
  const hubDown = !state.hubOnline;
  const idCtx = getIdentityContext(state);
  const allTerms = terminals() || [];

  return v_flex()
    .id("auto-sched-runs-tab")
    .flex_1()
    .min_h(0)
    .p(16)
    .gap(8)
    .overflow_y_scrollbar()
    .when(runs.length === 0, (el) =>
      el.child(
        v_flex()
          .id("auto-runs-empty")
          .p(16)
          .gap(10)
          .rounded(8)
          .border_1()
          .border_color(t.border)
          .bg(t.surface)
          .child(
            div()
              .text_size(12)
              .text_color(t.dim)
              .child("No runs recorded for this schedule yet."),
          )
          .when(!st.isNew && Boolean(st.selectedId), (inner) =>
            inner.child(
              h_flex().child(
                btn(t, "auto-runs-empty-trigger", "Run now", {
                  primary: true,
                  disabled: Boolean(st.busy) || isBusyKey(st, `detail:schedule:${st.selectedId || "new"}`) || hubDown,
                  textSize: 11,
                  tooltip: "Trigger this schedule immediately",
                  onClick: (_e, evCx) => onTriggerRunNow(evCx),
                }),
              ),
            ),
          ),
      ),
    )
    .children(
      runs.map((r) => {
        const statusRaw = String(r.status || "triggered").toLowerCase();
        const isOk = statusRaw === "succeeded" || statusRaw === "ok";
        const isFail = statusRaw === "failed";
        const stColor = isFail ? t.blocked : (isOk ? t.done : t.working);
        const stLabel = isOk ? "ok" : statusRaw;
        const trigSource = String(r.trigger_source || "schedule");
        return v_flex()
          .id(`auto-run-row-${r.id}`)
          .flex_none().p(10).gap(6).rounded(8).border_1().border_color(t.border).bg(t.surface)
          .child(
            h_flex().gap(6).items_center()
              .child(div().px(6).py(1).rounded(4).bg(stColor + "22").text_size(10).font_semibold().text_color(stColor).child(stLabel))
              .child(div().px(6).py(1).rounded(4).bg(t.raised).border_1().border_color(t.border).text_size(10).text_color(t.muted).child(trigSource))
              .when(Boolean(r.run_id), (el) => el.child(div().text_size(10.5).text_color(t.dim).child(`run: ${r.run_id}`)))
              .child(div().flex_1())
              .child(div().text_size(10.5).text_color(t.dim).child(formatShortTime(r.started_at))),
          )
          .when(Boolean(r.error || r.summary), (el) =>
            el.child(div().text_size(11.5).text_color(r.error ? t.blocked : t.foreground).child(r.error || r.summary)),
          )
          .when(Boolean(r.terminal || r.bead_id), (el) => {
            const termUi = r.terminal && isCanonicalTerminal(r.terminal)
              ? (idCtx ? routeForCanonicalTerminal(r.terminal, idCtx, allTerms).uiAddress : "")
              : (r.identity_state === "unresolved" ? "" : r.terminal);
            return el.child(
              h_flex().gap(6)
                .when(Boolean(termUi), (inner) =>
                  inner.child(btn(t, `auto-run-open-room-${r.id}`, "Open Room", { primary: true, textSize: 11, tooltip: "Focus this run terminal in Room view", onClick: (_e, evCx) => focusAgentInRoom(termUi, evCx) })),
                )
                .when(Boolean(r.bead_id), (inner) =>
                  inner.child(
                    btn(t, `auto-run-open-bead-${r.id}`, `Open Bead (${r.bead_id})`, {
                      textSize: 11,
                      tooltip: `Open detail dialog for bead ${r.bead_id}`,
                      onClick: () => openBeadDetail(r.bead_id),
                    }),
                  ),
                ),
            );
          });
      }),
    );
}
