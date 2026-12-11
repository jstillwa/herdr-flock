// Conditional Chain editor, save/trigger logic, settings form, and chain runs tab.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking } from "herdr";
import {
  btn,
  isBusyKey,
  pill,
  runBusyKey,
  toggleSwitch,
  fieldLabel,
  inputBox,
  textareaBox,
  setField,
} from "../ui.js";
import {
  formatShortTime,
  getIdentityContext,
  isCanonicalMachine,
  normalizeMachineId,
  collectMachineChoices,
  machineDisplayLabel,
} from "../helpers.js";

const CHAIN_TRIGGERS = [
  { id: "bead.review", label: "bead.review", tip: "Trigger automatically when a bead completes to review" },
  { id: "bead.done", label: "bead.done", tip: "Trigger automatically when a bead closes as done" },
  { id: "bead.failed", label: "bead.failed", tip: "Trigger automatically when a bead fails" },
  { id: "ci.failed", label: "ci.failed", tip: "Trigger on CI failure event" },
  { id: "manual", label: "manual", tip: "Run only when manually triggered" },
];

export const DEFAULT_CHAIN_STEPS_JSON = JSON.stringify(
  [
    {
      id: "review",
      name: "Review pass",
      target_mode: "temp",
      agent: "reviewer",
      on_pass: "lint",
      on_fail: "escalate",
      prompt_template: "Review bead {{bead_id}} (branch {{branch}}). Call team complete {{bead_id}} --outcome review when ready, or --outcome failed if changes are needed.",
    },
    {
      id: "lint",
      name: "Lint pass",
      target_mode: "temp",
      agent: "lint-fixer",
      on_pass: "verifier",
      on_fail: "escalate",
      prompt_template: "Run lint/format checks for bead {{bead_id}} (branch {{branch}}) and call team complete {{bead_id}} --outcome review.",
    },
    {
      id: "verifier",
      name: "Verifier gate",
      target_mode: "temp",
      agent: "verifier",
      on_pass: "complete",
      on_fail: "escalate",
      prompt_template: "Verify bead {{bead_id}} (branch {{branch}}) tests and acceptance criteria, then call team complete {{bead_id}} --outcome done --verify-cmd '<cmd>'.",
    },
  ],
  null,
  2,
);

export function loadChainIntoEditor(view, chain, isNew = false, opts = {}) {
  const st = view.auto;
  if (!st) return;
  const src = chain || {};
  st.hydrating = true;
  try {
    if (!st.isNew && st.hasLoaded && st.selectedId) {
      st.prevSelectedKind = st.selectedKind;
      st.prevSelectedId = st.selectedId;
    }
    st._loadHydrator?.clear();
    st.loadSeq = (st.loadSeq || 0) + 1;
    st.busy = false;
    st.selectedKind = "chain";
    st.isNew = Boolean(isNew);
    st.hasLoaded = !isNew && Boolean(src.id);
    st.selectedId = isNew ? "" : String(src.id || "");
    if (!isNew && st.selectedId) {
      st.prevSelectedKind = "chain";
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

    st.chainEnabled = src.enabled !== undefined ? Boolean(src.enabled) : true;
    st.chainTrigger = String(src.trigger_event || "bead.review");
    st.chainMachine = String(src.machine || "");

    setField(st, "chainNameVal", st.chainNameInput, String(src.name || ""));
    setField(st, "chainProjectVal", st.chainProjectInput, String(src.project || ""));
    setField(st, "chainRepoVal", st.chainRepoInput, String(src.repo || ""));
    setField(st, "chainMaxHopsVal", st.chainMaxHopsInput, String(src.max_hops ?? 5));
    setField(st, "chainMaxCyclesVal", st.chainMaxCyclesInput, String(src.max_cycles ?? 2));
    const stepsText = Array.isArray(src.steps)
      ? JSON.stringify(src.steps, null, 2)
      : (typeof src.steps === "string" && src.steps.trim() ? src.steps : DEFAULT_CHAIN_STEPS_JSON);
    setField(st, "chainStepsVal", st.chainStepsInput, stepsText);

    st.lastLoadedDigest = isNew ? "" : JSON.stringify(src);
  } finally {
    st.hydrating = false;
  }
}

export function saveChain(view, cx, state) {
  if (checking()) return;
  const st = view.auto;
  if (!st || st.busy) return;

  const name = String(st.chainNameVal || "").trim();
  if (!name) {
    st.error = "Chain name is required";
    cx.notify();
    return;
  }
  const maxHops = Number.parseInt(String(st.chainMaxHopsVal || "5").trim(), 10);
  if (!Number.isFinite(maxHops) || maxHops < 1 || maxHops > 50) {
    st.error = "Max hops must be between 1 and 50";
    cx.notify();
    return;
  }
  const maxCycles = Number.parseInt(String(st.chainMaxCyclesVal || "2").trim(), 10);
  if (!Number.isFinite(maxCycles) || maxCycles < 1 || maxCycles > 20) {
    st.error = "Max cycles must be between 1 and 20";
    cx.notify();
    return;
  }
  let steps;
  try {
    steps = JSON.parse(String(st.chainStepsVal || "[]"));
  } catch (err) {
    st.error = `Invalid steps JSON: ${err?.message || err}`;
    cx.notify();
    return;
  }
  if (!Array.isArray(steps) || steps.length === 0) {
    st.error = "Steps must be a non-empty JSON array";
    cx.notify();
    return;
  }

  const idCtx = getIdentityContext(state);
  const rawMachine = String(st.chainMachine || "").trim();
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
    }
  }

  const isCreate = Boolean(st.isNew || !st.selectedId);
  const targetId = String(st.selectedId || "");
  const myLoadSeq = st.loadSeq || 0;
  const payload = {
    name,
    enabled: Boolean(st.chainEnabled),
    trigger_event: st.chainTrigger || "bead.review",
    project: String(st.chainProjectVal || "").trim(),
    machine,
    repo: String(st.chainRepoVal || "").trim(),
    max_hops: maxHops,
    max_cycles: maxCycles,
    steps,
  };

  const busyKey = `detail:chain:${isCreate ? "new" : (targetId || "new")}`;
  runBusyKey(
    cx,
    st,
    busyKey,
    { isActive: () => (st.loadSeq || 0) === myLoadSeq },
    async (_asyncCx, sleepOpts) => {
      if (isCreate) {
        const created = await view.client.createChain(payload, sleepOpts);
        if ((st.loadSeq || 0) !== myLoadSeq) {
          if (typeof view.refreshHubAfterMutation === "function") {
            await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
          } else {
            view.bumpRefresh();
          }
          return;
        }
        loadChainIntoEditor(view, created || payload, false, { preserveFeedback: true });
        st.status = `Created chain "${created?.name || name}"`;
      } else {
        const updated = await view.client.updateChain(targetId, payload, sleepOpts);
        if ((st.loadSeq || 0) !== myLoadSeq) {
          if (typeof view.refreshHubAfterMutation === "function") {
            await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
          } else {
            view.bumpRefresh();
          }
          return;
        }
        loadChainIntoEditor(view, updated || payload, false, { preserveFeedback: true });
        st.status = `Saved chain "${updated?.name || name}"`;
      }
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
  );
}

export function triggerSelectedChain(view, cx) {
  if (checking()) return;
  const st = view.auto;
  if (!st || st.busy || st.selectedKind !== "chain" || st.isNew || !st.selectedId) return;
  const targetId = String(st.selectedId);
  const myLoadSeq = st.loadSeq || 0;
  runBusyKey(
    cx,
    st,
    `detail:chain:${targetId}`,
    { isActive: () => (st.loadSeq || 0) === myLoadSeq },
    async (_asyncCx, sleepOpts) => {
      const cr = await view.client.triggerChain(targetId, {}, sleepOpts);
      if ((st.loadSeq || 0) !== myLoadSeq) {
        if (typeof view.refreshHubAfterMutation === "function") {
          await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
        } else {
          view.bumpRefresh();
        }
        return;
      }
      st.status = `Started chain run ${cr?.id || ""} at step '${cr?.current_step_id || ""}'`;
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
  );
}

export function renderChainSettings(_view, t, state, st) {
  const idCtx = getIdentityContext(state);
  const machinesList = collectMachineChoices(state, [st.chainMachine], true);

  return v_flex()
    .id("auto-chain-settings")
    .flex_1()
    .min_h(0)
    .p(16)
    .gap(12)
    .overflow_y_scrollbar()
    .child(
      h_flex()
        .gap(12)
        .items_end()
        .child(
          v_flex()
            .flex_1()
            .min_w(0)
            .gap(4)
            .child(fieldLabel(t, "CHAIN NAME", { size: 10 }))
            .child(inputBox(t, "auto-chain-name-input", st.chainNameInput)),
        )
        .child(
          v_flex()
            .flex_none()
            .gap(4)
            .child(fieldLabel(t, "ENABLED", { size: 10 }))
            .child(
              toggleSwitch(
                t,
                "auto-chain-enabled",
                st.chainEnabled,
                st.chainEnabled ? "Enabled" : "Paused",
                (_e, evCx) => {
                  st.chainEnabled = !st.chainEnabled;
                  st.dirty = true;
                  st.confirmDiscard = false;
                  evCx.notify();
                },
                { tooltip: st.chainEnabled ? "Pause this conditional chain" : "Enable this conditional chain" },
              ),
            ),
        ),
    )
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "TRIGGER EVENT", { size: 10 }))
        .child(
          h_flex()
            .flex_wrap()
            .gap(6)
            .children(
              CHAIN_TRIGGERS.map((tr) =>
                pill(
                  t,
                  `auto-chain-trig-${tr.id}`,
                  tr.label,
                  st.chainTrigger === tr.id,
                  (_e, evCx) => {
                    st.chainTrigger = tr.id;
                    st.dirty = true;
                    st.confirmDiscard = false;
                    evCx.notify();
                  },
                  { bgInactive: t.raised, tooltip: tr.tip },
                ),
              ),
            ),
        ),
    )
    .child(
      h_flex()
        .gap(12)
        .items_end()
        .child(
          v_flex()
            .w(120)
            .gap(4)
            .child(fieldLabel(t, "MAX HOPS", { size: 10 }))
            .child(inputBox(t, "auto-chain-max-hops-input", st.chainMaxHopsInput)),
        )
        .child(
          v_flex()
            .w(120)
            .gap(4)
            .child(fieldLabel(t, "MAX CYCLES", { size: 10 }))
            .child(inputBox(t, "auto-chain-max-cycles-input", st.chainMaxCyclesInput)),
        )
        .child(
          v_flex()
            .flex_1()
            .min_w(0)
            .gap(4)
            .child(fieldLabel(t, "PROJECT (OPTIONAL)", { size: 10 }))
            .child(inputBox(t, "auto-chain-project-input", st.chainProjectInput)),
        )
        .child(
          v_flex()
            .flex_1()
            .min_w(0)
            .gap(4)
            .child(fieldLabel(t, "REPO (OPTIONAL)", { size: 10 }))
            .child(inputBox(t, "auto-chain-repo-input", st.chainRepoInput)),
        ),
    )
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "DEFAULT MACHINE", { size: 10 }))
        .child(
          h_flex()
            .flex_wrap()
            .gap(5)
            .children(
              machinesList.map((m) => {
                const label = m ? (machineDisplayLabel(m, idCtx) || m) : "default";
                return pill(
                  t,
                  `auto-chain-mach-${m || "default"}`,
                  label,
                  (st.chainMachine || "") === m,
                  (_e, evCx) => {
                    st.chainMachine = m;
                    st.dirty = true;
                    st.confirmDiscard = false;
                    evCx.notify();
                  },
                  { bgInactive: t.raised, tooltip: m ? `Run chain steps on ${label}` : "Use step/profile default machine" },
                );
              }),
            ),
        ),
    )
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "CONDITIONAL STEPS (JSON)", { size: 10 }))
        .child(textareaBox(t, "auto-chain-steps-input", st.chainStepsInput, 10, { minH: 180, rowPad: 16, pad: 7 }))
        .child(
          div()
            .text_size(10.5)
            .text_color(t.dim)
            .child("Each step: {id, name, target_mode, agent|team_slug, on_pass, on_fail, prompt_template}. Terminal targets: complete, escalate, stop."),
        ),
    );
}

function runChainAction(view, evCx, st, crId, fn) {
  if (checking() || st.busy) return;
  const myLoadSeq = st.loadSeq || 0;
  runBusyKey(
    evCx,
    st,
    `chain_run:${crId}`,
    { isActive: () => (st.loadSeq || 0) === myLoadSeq },
    async (_asyncCx, sleepOpts) => {
      const msg = await fn(sleepOpts);
      if ((st.loadSeq || 0) !== myLoadSeq) {
        if (typeof view.refreshHubAfterMutation === "function") {
          await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
        } else {
          view.bumpRefresh();
        }
        return;
      }
      st.status = msg;
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
  );
}

export function renderChainRunsTab(view, t, state, st) {
  const runs = (state.chainRuns || []).filter((r) => r.chain_id === st.selectedId);
  const hubDown = !state.hubOnline;

  return v_flex()
    .id("auto-chain-runs-tab")
    .flex_1()
    .min_h(0)
    .p(16)
    .gap(8)
    .overflow_y_scrollbar()
    .when(runs.length === 0, (el) =>
      el.child(
        v_flex()
          .id("auto-chain-runs-empty")
          .p(16)
          .gap(8)
          .rounded(8)
          .border_1()
          .border_color(t.border)
          .bg(t.surface)
          .child(
            div()
              .text_size(12)
              .text_color(t.dim)
              .child("No chain executions recorded yet."),
          ),
      ),
    )
    .children(
      runs.map((cr) => {
        const statusRaw = String(cr.status || "running").toLowerCase();
        const isRunning = statusRaw === "running";
        const isDone = statusRaw === "completed";
        const isBad = statusRaw === "escalated" || statusRaw === "halted" || statusRaw === "failed";
        const stColor = isDone ? t.done : (isBad ? t.blocked : (isRunning ? t.working : t.muted));
        const histSummary = (cr.history || [])
          .map((h) => `${h.step_id}:${h.verdict}->${h.next}`)
          .join(" | ");
        return v_flex()
          .id(`auto-chain-run-row-${cr.id}`)
          .flex_none()
          .p(10)
          .gap(6)
          .rounded(8)
          .border_1()
          .border_color(isBad ? t.blocked + "70" : t.border)
          .bg(t.surface)
          .child(
            h_flex()
              .gap(6)
              .items_center()
              .child(
                div()
                  .px(6)
                  .py(1)
                  .rounded(4)
                  .bg(stColor + "22")
                  .text_size(10)
                  .font_semibold()
                  .text_color(stColor)
                  .child(statusRaw),
              )
              .when(Boolean(cr.bead_id), (inner) =>
                inner.child(div().text_size(11).font_semibold().text_color(t.accent).child(cr.bead_id)),
              )
              .child(div().text_size(10.5).text_color(t.muted).child(`step: ${cr.current_step_id || "-"}`))
              .child(div().text_size(10.5).text_color(t.dim).child(`hops ${cr.hops ?? 0}/${cr.max_hops ?? 5}`))
              .child(div().flex_1())
              .child(div().text_size(10.5).text_color(t.dim).child(formatShortTime(cr.started_at))),
          )
          .when(Boolean(histSummary), (inner) =>
            inner.child(div().text_size(10.5).text_color(t.muted).child(histSummary)),
          )
          .when(Boolean(cr.error), (inner) =>
            inner.child(div().text_size(11).text_color(t.blocked).child(cr.error)),
          )
          .when(isRunning, (inner) => {
            const crBusy = Boolean(st.busy) || isBusyKey(st, `chain_run:${cr.id}`);
            return inner.child(
              h_flex()
                .gap(6)
                .child(
                  btn(t, `auto-chain-run-pass-${cr.id}`, "Pass Step", {
                    primary: true,
                    disabled: crBusy || hubDown,
                    textSize: 11,
                    tooltip: "Advance current step with pass verdict",
                    onClick: (_e, evCx) =>
                      runChainAction(view, evCx, st, cr.id, async (sleepOpts) => {
                        const upd = await view.client.advanceChainRun(cr.id, { verdict: "pass" }, sleepOpts);
                        return `Advanced ${cr.id} -> ${upd?.status || "ok"}`;
                      }),
                  }),
                )
                .child(
                  btn(t, `auto-chain-run-fail-${cr.id}`, "Fail Step", {
                    disabled: crBusy || hubDown,
                    textSize: 11,
                    tooltip: "Advance current step with fail verdict",
                    onClick: (_e, evCx) =>
                      runChainAction(view, evCx, st, cr.id, async (sleepOpts) => {
                        const upd = await view.client.advanceChainRun(cr.id, { verdict: "fail" }, sleepOpts);
                        return `Advanced ${cr.id} -> ${upd?.status || "ok"}`;
                      }),
                  }),
                )
                .child(
                  btn(t, `auto-chain-run-stop-${cr.id}`, "Stop", {
                    danger: true,
                    disabled: crBusy || hubDown,
                    textSize: 11,
                    tooltip: "Stop this active chain run",
                    onClick: (_e, evCx) =>
                      runChainAction(view, evCx, st, cr.id, async (sleepOpts) => {
                        await view.client.stopChainRun(cr.id, sleepOpts);
                        return `Stopped chain run ${cr.id}`;
                      }),
                  }),
                ),
            );
          });
      }),
    );
}
