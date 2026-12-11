// Master-Detail Automations Studio shell: state init, templates, and tab/form dispatch.

import { div } from "gpui-kit";
import { v_flex, h_flex, InputState, TextareaState } from "gpui-base";
import { checking } from "herdr";
import { clearPendingOverlay, commitOverlayInState } from "../../client_optimistic.js";
import { makeSleepOpts } from "../../client_transport.js";
import { SENTINELS } from "../../constants.js";
import { hasHubFeature } from "../helpers.js";
import {
  btn,
  cancelBtn,
  pill,
  offlineBanner,
  statusFeedbackBanner,
  bindField,
  createAsyncHydrator,
  hasPendingOverlay,
  isBusyKey,
  projectOptimisticState,
  runBusyKey,
  runOptimistic,
} from "../ui.js";
import { createDropdownSearchState } from "../dropdown.js";
import { createTargetState } from "./target_section.js";
import { pickLeadAgentSlug, renderAutomationsList } from "./list.js";
import {
  buildScheduleSpecForSave,
  loadScheduleIntoEditor,
  saveSchedule,
  renderScheduleSettings,
  renderScheduleRunsTab,
} from "./schedule_form.js";
import { loadRuleIntoEditor, saveRule, renderRuleSettings } from "./rule_form.js";
import {
  loadWebhookIntoEditor,
  saveWebhook,
  rotateSelectedWebhookSecret,
  renderWebhookSecretBanner,
  renderWebhookSettings,
  renderWebhookEventsTab,
} from "./webhook_form.js";
import {
  DEFAULT_CHAIN_STEPS_JSON,
  loadChainIntoEditor,
  saveChain,
  triggerSelectedChain,
  renderChainSettings,
  renderChainRunsTab,
} from "./chain_form.js";

function bindAutoInput(st, valKey, placeholder, opts = {}) {
  const inp = InputState.new({ placeholder, value: opts.initialValue || "" });
  return bindField(st, valKey, inp, {
    respectHydrating: true,
    onDirty: opts.marksDirty === false ? null : (_next, s) => { s.dirty = true; s.confirmDiscard = false; s.error = ""; s.status = ""; },
  });
}

function bindAutoTextarea(st, valKey, placeholder, rows = 5) {
  const ta = TextareaState.new({ placeholder, value: "", rows });
  ta.set_rows(rows);
  ta.set_soft_wrap(true);
  return bindField(st, valKey, ta, {
    respectHydrating: true,
    onDirty: (_next, s) => { s.dirty = true; s.confirmDiscard = false; s.error = ""; s.status = ""; },
  });
}

export function initAutomationsState(view) {
  const st = {
    searchText: "", sectionFilter: SENTINELS.FILTER_ALL, newMenuOpen: false,
    selectedKind: "schedule", selectedId: "", prevSelectedKind: "", prevSelectedId: "",
    isNew: false, hasLoaded: false,
    dirty: false, rightTab: "settings", hydrating: false, lastLoadedDigest: "",
    busy: false, busyKeys: new Set(), loadSeq: 0, error: "", status: "",
    confirmDelete: false, confirmDiscard: false,
    schedEnabled: true, schedKind: "interval", weeklyDays: new Set(["fri"]),
    autoKind: "schedule", epicIdVal: "", mergeIntoVal: "", autoMerge: false, maxRunsVal: "",
    nameVal: "", specVal: "", intervalVal: "3600", tzVal: "UTC", promptVal: "",
    ruleEnabled: true, ruleScopeType: "global", ruleScopeMenuOpen: false,
    ruleNameVal: "", ruleScopeVal: "", rulePriorityVal: "100", ruleBodyVal: "",
    whEnabled: true, whRequireApproval: true, whCiLoop: false,
    whSlugVal: "", whNameVal: "", whCiMaxRetriesVal: "3", whFilterVal: "{}", whTemplateVal: "",
    chainEnabled: true, chainTrigger: "bead.review", chainMachine: "",
    chainNameVal: "", chainProjectVal: "", chainRepoVal: "",
    chainMaxHopsVal: "5", chainMaxCyclesVal: "2", chainStepsVal: DEFAULT_CHAIN_STEPS_JSON,
    revealedSecret: "", revealedSecretForId: "",
  };

  st.target = createTargetState(() => {
    if (st.hydrating) return;
    st.dirty = true;
    st.confirmDiscard = false;
    st.error = "";
    st.status = "";
  });
  st.ruleScopeSearch = createDropdownSearchState({ placeholder: "Search scope targets..." });
  st.searchInput = bindAutoInput(st, "searchText", "Search schedules, rules & webhooks...", { marksDirty: false });
  st.nameInput = bindAutoInput(st, "nameVal", "Automation name...");
  st.epicIdInput = bindAutoInput(st, "epicIdVal", "Epic bead ID (e.g. herdr-t7i)...");
  st.mergeIntoInput = bindAutoInput(st, "mergeIntoVal", "Target branch (e.g. main)...");
  st.maxRunsInput = bindAutoInput(st, "maxRunsVal", "Hub default");
  st.specInput = bindAutoInput(st, "specVal", "09:00");
  st.intervalInput = bindAutoInput(st, "intervalVal", "3600", { initialValue: "3600" });
  st.tzInput = bindAutoInput(st, "tzVal", "UTC", { initialValue: "UTC" });
  st.promptInput = bindAutoTextarea(st, "promptVal", "Mission instructions for this schedule...", 5);
  st.ruleNameInput = bindAutoInput(st, "ruleNameVal", "Rule name...");
  st.ruleScopeValInput = bindAutoInput(st, "ruleScopeVal", "Scope value...");
  st.rulePriorityInput = bindAutoInput(st, "rulePriorityVal", "100", { initialValue: "100" });
  st.ruleBodyInput = bindAutoTextarea(st, "ruleBodyVal", "Standing instructions injected into matching agents...", 6);
  st.whSlugInput = bindAutoInput(st, "whSlugVal", "github-events");
  st.whNameInput = bindAutoInput(st, "whNameVal", "Webhook name...");
  st.whCiMaxRetriesInput = bindAutoInput(st, "whCiMaxRetriesVal", "3", { initialValue: "3" });
  st.whFilterInput = bindAutoTextarea(st, "whFilterVal", '{"event":"github:check_run","action":"completed"}', 3);
  st.whTemplateInput = bindAutoTextarea(st, "whTemplateVal", "Inbound webhook '{{webhook}}' ({{event}}):\n\n{{payload}}", 4);
  st.chainNameInput = bindAutoInput(st, "chainNameVal", "Review -> Lint -> Verifier");
  st.chainProjectInput = bindAutoInput(st, "chainProjectVal", "project-slug (optional)");
  st.chainRepoInput = bindAutoInput(st, "chainRepoVal", "/path/to/repo (optional)");
  st.chainMaxHopsInput = bindAutoInput(st, "chainMaxHopsVal", "5", { initialValue: "5" });
  st.chainMaxCyclesInput = bindAutoInput(st, "chainMaxCyclesVal", "2", { initialValue: "2" });
  st.chainStepsInput = bindAutoTextarea(st, "chainStepsVal", DEFAULT_CHAIN_STEPS_JSON, 10);

  st._loadHydrator = createAsyncHydrator(
    (_view, kind, item, digest) => `${kind}::${item?.id || ""}::${digest}`,
    (viewArg, kind, item, _digest, opts = {}, _asyncCx = null) => {
      const loadOpts = opts && typeof opts === "object" && !("sleep" in opts) && !("notify" in opts) ? opts : {};
      if (kind === "rule") loadRuleIntoEditor(viewArg, item, false, loadOpts);
      else if (kind === "webhook") loadWebhookIntoEditor(viewArg, item, false, loadOpts);
      else if (kind === "chain") loadChainIntoEditor(viewArg, item, false, loadOpts);
      else loadScheduleIntoEditor(viewArg, item, false, loadOpts);
    },
  );
  view.auto = st;
  return st;
}

function applyStarterTemplate(view, templateId, state) {
  const defaultAgent = (state?.agentProfiles || [])[0]?.slug || "coder";
  const defaultTeam = (state?.teams || [])[0]?.slug || "";
  const leadAgent = pickLeadAgentSlug(state);
  const whTpl = "Inbound webhook '{{webhook}}' ({{event}}):\n\n{{payload}}";

  const schedPresets = {
    "new-schedule": [{ name: "", kind: "schedule", schedule_kind: "interval", interval_sec: 3600, timezone: "UTC", target_mode: "temp", agent: defaultAgent, enabled: true, prompt: "" }, { defaultAgent, defaultTeam }],
    "new-wave": [{ name: "", kind: "wave", epic_id: "", merge_into: "main", auto_merge: false, max_concurrent_runs: null, target_mode: "temp", agent: defaultAgent, enabled: true, prompt: "" }, { defaultAgent, defaultTeam }],
    "tpl-morning-triage": [{ name: "Morning Triage", schedule_kind: "weekdays", schedule_spec: "09:00", timezone: "America/Los_Angeles", target_mode: "persistent", agent: leadAgent, enabled: true, prompt: "Review open board beads, identify blockers or stalled runs, triage priorities, and post a brief morning plan." }, { markDirty: true, defaultAgent: leadAgent, defaultTeam }],
    "tpl-shepherd-digest": [{ name: "Shepherd Standup Digest", schedule_kind: "weekdays", schedule_spec: "09:00", timezone: "America/Los_Angeles", target_mode: "shepherd_digest", agent: "shepherd", enabled: true, prompt: "Standup digest of active/stalled runs, recent messages, and bead progress." }, { markDirty: true, defaultAgent: "shepherd", defaultTeam }],
    "tpl-weekly-memory-upkeep": [{ name: "Weekly Memory Upkeep", schedule_kind: "weekly", schedule_spec: "sun@18:00", timezone: "America/Los_Angeles", target_mode: hasHubFeature(state, "shepherd_copilot") ? "shepherd_memory_upkeep" : "temp", agent: hasHubFeature(state, "shepherd_copilot") ? "shepherd" : leadAgent, enabled: true, prompt: "Tighten global role memories, move project-specific rules to .agent/project/, and flag historical phrasing." }, { markDirty: true, defaultAgent: "shepherd", defaultTeam }],
    "tpl-friday-digest": [{ name: "Friday Digest", schedule_kind: "weekly", schedule_spec: "fri@17:00", timezone: "America/Los_Angeles", target_mode: hasHubFeature(state, "shepherd_copilot") ? "shepherd_digest" : "temp", agent: hasHubFeature(state, "shepherd_copilot") ? "shepherd" : leadAgent, enabled: true, prompt: "Summarize this week's closed beads, notable commits, and active handoffs into a concise Friday digest note." }, { markDirty: true, defaultAgent: leadAgent, defaultTeam }],
  };
  if (schedPresets[templateId]) {
    loadScheduleIntoEditor(view, schedPresets[templateId][0], true, schedPresets[templateId][1]);
    return;
  }
  if (templateId === "new-rule" || templateId === "tpl-house-style") {
    if (!hasHubFeature(state, "context_rules")) {
      view.auto.error = "Context rules require a hub advertising 'context_rules'";
      return;
    }
    const isHouse = templateId === "tpl-house-style";
    loadRuleIntoEditor(view, {
      name: isHouse ? "House Style" : "",
      scope_type: "global",
      scope_value: "",
      priority: isHouse ? 50 : 100,
      enabled: true,
      body: isHouse ? "Keep status updates and handoff prose concise. Run the project's test suite and verify all checks pass before calling team complete." : "",
    }, true, isHouse ? { markDirty: true } : {});
    return;
  }
  if (templateId === "new-webhook" || templateId === "tpl-inbound-webhook" || templateId === "tpl-github-ci-loop") {
    if (!hasHubFeature(state, "webhooks")) {
      view.auto.error = "Webhooks require a hub advertising 'webhooks'";
      return;
    }
    if (templateId === "tpl-github-ci-loop") {
      loadWebhookIntoEditor(view, {
        slug: "github-ci-loop",
        name: "GitHub CI Check Loop",
        enabled: true,
        require_approval: false,
        ci_loop: true,
        ci_max_retries: 3,
        payload_filter: {
          event: "github:check_run",
          action: "completed",
          "check_run.conclusion": ["failure", "timed_out", "action_required"],
        },
        target_mode: "persistent",
        agent: leadAgent,
        prompt_template: "",
      }, true, { markDirty: true, defaultAgent: leadAgent, defaultTeam });
      return;
    }
    const isTpl = templateId === "tpl-inbound-webhook";
    loadWebhookIntoEditor(view, {
      slug: isTpl ? "github-events" : "",
      name: isTpl ? "Inbound Webhook (Held)" : "",
      enabled: true,
      require_approval: true,
      target_mode: "persistent",
      agent: leadAgent,
      prompt_template: whTpl,
    }, true, { markDirty: isTpl, defaultAgent: leadAgent, defaultTeam });
    return;
  }
  if (templateId === "new-chain" || templateId === "tpl-review-chain") {
    if (!hasHubFeature(state, "chains")) {
      view.auto.error = "Conditional chains require a hub advertising 'chains'";
      return;
    }
    const isTpl = templateId === "tpl-review-chain";
    loadChainIntoEditor(view, {
      name: isTpl ? "Review -> Lint -> Verifier" : "",
      enabled: true,
      trigger_event: "bead.review",
      max_hops: 5,
      max_cycles: 2,
      steps: JSON.parse(DEFAULT_CHAIN_STEPS_JSON),
    }, true, { markDirty: isTpl });
  }
}

function refreshHubOrBump(view, sleepOpts) {
  if (typeof view.refreshHubAfterMutation === "function") {
    return view.refreshHubAfterMutation(sleepOpts).catch(() => null);
  }
  view.bumpRefresh?.();
  return Promise.resolve(null);
}

function triggerRunNow(view, cx) {
  if (checking()) return;
  const st = view.auto;
  if (!st || st.busy || st.selectedKind !== "schedule" || st.isNew || !st.selectedId) return;
  const targetId = String(st.selectedId);
  const myLoadSeq = st.loadSeq || 0;
  runBusyKey(
    cx,
    st,
    `detail:schedule:${targetId}`,
    {
      isActive: () => (st.loadSeq || 0) === myLoadSeq,
    },
    async (_asyncCx, sleepOpts) => {
      const ar = await view.client.runAutomation(targetId, sleepOpts);
      if ((st.loadSeq || 0) !== myLoadSeq) {
        await refreshHubOrBump(view, sleepOpts);
        return;
      }
      const msg = ar?.status === "failed" ? `Run failed: ${ar.error || "error"}` : `Triggered run (${ar?.status || "ok"})`;
      if (ar?.status === "failed") st.error = msg;
      else st.status = msg;
      await refreshHubOrBump(view, sleepOpts);
    },
  );
}

function deleteSelected(view, cx, state) {
  if (checking()) return;
  const st = view.auto;
  if (!st || st.busy || st.isNew || !st.selectedId) return;
  const targetId = st.selectedId;
  const targetKind = st.selectedKind;
  const detailKey = `detail:${targetKind}:${targetId}`;
  if (isBusyKey(st, detailKey)) return;
  if (!st.confirmDelete) { st.confirmDelete = true; cx.notify(); return; }

  const myLoadSeq = st.loadSeq || 0;
  st.confirmDelete = false;
  runBusyKey(
    cx,
    st,
    detailKey,
    {
      isActive: () => (st.loadSeq || 0) === myLoadSeq,
    },
    async (_asyncCx, sleepOpts) => {
      if (targetKind === "rule") await view.client.deleteContextRule(targetId, sleepOpts);
      else if (targetKind === "webhook") await view.client.deleteWebhook(targetId, sleepOpts);
      else if (targetKind === "chain") await view.client.deleteChain(targetId, sleepOpts);
      else await view.client.deleteAutomation(targetId, sleepOpts);

      if ((st.loadSeq || 0) !== myLoadSeq || st.isNew || st.selectedKind !== targetKind || st.selectedId !== targetId) {
        await refreshHubOrBump(view, sleepOpts);
        return;
      }
      if (st.prevSelectedKind === targetKind && st.prevSelectedId === targetId) {
        st.prevSelectedKind = "";
        st.prevSelectedId = "";
      }
      Object.assign(st, { confirmDelete: false, confirmDiscard: false, selectedId: "", hasLoaded: false, isNew: false, dirty: false, lastLoadedDigest: "", revealedSecret: "", revealedSecretForId: "" });
      const snap = typeof view.client?.snapshot === "function" ? view.client.snapshot() : (view.client?.state || state);
      const remAutos = (snap?.automations || []).filter((a) => !(targetKind === "schedule" && a.id === targetId));
      const remRules = (snap?.contextRules || []).filter((r) => !(targetKind === "rule" && r.id === targetId));
      const remWebhooks = (snap?.webhooks || []).filter((w) => !(targetKind === "webhook" && w.id === targetId));
      const remChains = (snap?.chains || []).filter((c) => !(targetKind === "chain" && c.id === targetId));
      if (remAutos.length > 0) loadScheduleIntoEditor(view, remAutos[0], false, { preserveFeedback: true });
      else if (remRules.length > 0) loadRuleIntoEditor(view, remRules[0], false, { preserveFeedback: true });
      else if (remWebhooks.length > 0) loadWebhookIntoEditor(view, remWebhooks[0], false, { preserveFeedback: true });
      else if (remChains.length > 0) loadChainIntoEditor(view, remChains[0], false, { preserveFeedback: true });
      st.status = `Deleted ${targetKind === "rule" ? "context rule" : (targetKind === "webhook" ? "webhook" : (targetKind === "chain" ? "chain" : "schedule"))}`;
      await refreshHubOrBump(view, sleepOpts);
    },
  );
}

function duplicateSelected(view, st) {
  if (st.selectedKind === "rule") {
    loadRuleIntoEditor(view, {
      name: `${st.ruleNameVal || "Rule"} (Copy)`, enabled: st.ruleEnabled,
      scope_type: st.ruleScopeType, scope_value: st.ruleScopeVal,
      priority: Number.parseInt(st.rulePriorityVal || "100", 10) || 100, body: st.ruleBodyVal,
    }, true, { markDirty: true });
  } else if (st.selectedKind === "webhook") {
    loadWebhookIntoEditor(view, {
      slug: st.whSlugVal ? `${st.whSlugVal}-copy` : "", name: `${st.whNameVal || "Webhook"} (Copy)`,
      enabled: st.whEnabled, require_approval: st.whRequireApproval, ci_loop: st.whCiLoop,
      ci_max_retries: Number.parseInt(st.whCiMaxRetriesVal || "3", 10) || 3,
      payload_filter: st.whFilterVal,
      target_mode: st.target.mode,
      agent: st.target.agent, team_slug: st.target.team, machine: st.target.machine, project: st.target.projectVal,
      repo: st.target.repoVal, bypass_permissions: st.target.bypass, prompt_template: st.whTemplateVal,
    }, true, { markDirty: true });
  } else if (st.selectedKind === "chain") {
    loadChainIntoEditor(view, {
      name: `${st.chainNameVal || "Chain"} (Copy)`, enabled: st.chainEnabled,
      trigger_event: st.chainTrigger, project: st.chainProjectVal, machine: st.chainMachine,
      repo: st.chainRepoVal,
      max_hops: Number.parseInt(st.chainMaxHopsVal || "5", 10) || 5,
      max_cycles: Number.parseInt(st.chainMaxCyclesVal || "2", 10) || 2,
      steps: st.chainStepsVal,
    }, true, { markDirty: true });
  } else {
    const parsedMax = Number.parseInt(String(st.maxRunsVal || "").trim(), 10);
    loadScheduleIntoEditor(view, {
      name: `${st.nameVal || (st.autoKind === "wave" ? "Wave" : "Schedule")} (Copy)`,
      enabled: st.schedEnabled,
      kind: st.autoKind || "schedule",
      epic_id: st.epicIdVal || "",
      merge_into: st.mergeIntoVal || "",
      auto_merge: Boolean(st.autoMerge),
      max_concurrent_runs: Number.isFinite(parsedMax) && parsedMax > 0 ? parsedMax : null,
      schedule_kind: st.schedKind, schedule_spec: buildScheduleSpecForSave(st),
      interval_sec: Number.parseInt(st.intervalVal || "3600", 10) || 3600, timezone: st.tzVal,
      target_mode: st.target.mode, agent: st.target.agent, team_slug: st.target.team,
      machine: st.target.machine, project: st.target.projectVal, repo: st.target.repoVal,
      bypass_permissions: st.target.bypass, prompt: st.promptVal,
    }, true, { markDirty: true });
  }
}

export function cancelAutomationCreate(view, cx, state) {
  if (checking()) return;
  const st = view.auto;
  if (!st || !st.isNew) return;
  const detailKey = `detail:${st.selectedKind}:new`;
  if (st.busy || isBusyKey(st, detailKey)) return;
  if (st.dirty && !st.confirmDiscard) {
    st.confirmDiscard = true;
    cx?.notify?.();
    return;
  }

  const hasRules = hasHubFeature(state, "context_rules");
  const hasWebhooks = hasHubFeature(state, "webhooks");
  const hasChains = hasHubFeature(state, "chains");
  const snap = typeof view.client?.snapshot === "function" ? view.client.snapshot() : null;
  const autos = Array.isArray(state?.automations) ? state.automations : (snap?.automations || []);
  const rules = hasRules ? (Array.isArray(state?.contextRules) ? state.contextRules : (snap?.contextRules || [])) : [];
  const webhooks = hasWebhooks ? (Array.isArray(state?.webhooks) ? state.webhooks : (snap?.webhooks || [])) : [];
  const chains = hasChains ? (Array.isArray(state?.chains) ? state.chains : (snap?.chains || [])) : [];

  let prevItem = null;
  let prevKind = "";
  if (st.prevSelectedKind === "rule" && st.prevSelectedId) {
    prevItem = rules.find((r) => r.id === st.prevSelectedId) || null;
    if (prevItem) prevKind = "rule";
  } else if (st.prevSelectedKind === "webhook" && st.prevSelectedId) {
    prevItem = webhooks.find((w) => w.id === st.prevSelectedId) || null;
    if (prevItem) prevKind = "webhook";
  } else if (st.prevSelectedKind === "chain" && st.prevSelectedId) {
    prevItem = chains.find((c) => c.id === st.prevSelectedId) || null;
    if (prevItem) prevKind = "chain";
  } else if (st.prevSelectedKind === "schedule" && st.prevSelectedId) {
    prevItem = autos.find((a) => a.id === st.prevSelectedId) || null;
    if (prevItem) prevKind = "schedule";
  }

  if (!prevItem) {
    if (autos.length > 0) { prevItem = autos[0]; prevKind = "schedule"; }
    else if (rules.length > 0) { prevItem = rules[0]; prevKind = "rule"; }
    else if (webhooks.length > 0) { prevItem = webhooks[0]; prevKind = "webhook"; }
    else if (chains.length > 0) { prevItem = chains[0]; prevKind = "chain"; }
  }

  if (prevKind === "rule") loadRuleIntoEditor(view, prevItem, false);
  else if (prevKind === "webhook") loadWebhookIntoEditor(view, prevItem, false, { explicitSelect: true });
  else if (prevKind === "chain") loadChainIntoEditor(view, prevItem, false);
  else if (prevKind === "schedule") loadScheduleIntoEditor(view, prevItem, false);
  else {
    st._loadHydrator?.clear();
    st.loadSeq = (st.loadSeq || 0) + 1;
    st.busy = false;
    st.isNew = false;
    st.hasLoaded = false;
    st.selectedId = "";
    st.dirty = false;
    st.confirmDiscard = false;
    st.confirmDelete = false;
    st.error = "";
    st.status = "";
    st.lastLoadedDigest = "";
    st.revealedSecret = "";
    st.revealedSecretForId = "";
  }
  cx?.notify?.();
}

const TOGGLE_META = {
  rule: { entityType: "contextRule", label: "rule", editorKey: "ruleEnabled" },
  webhook: { entityType: "webhook", label: "webhook", editorKey: "whEnabled" },
  chain: { entityType: "chain", label: "chain", editorKey: "chainEnabled" },
  schedule: { entityType: "automation", label: "schedule", editorKey: "schedEnabled" },
};

function toggleItemEnabled(view, st, kind, item, evCx, hubDown) {
  evCx.stop_propagation();
  const meta = TOGGLE_META[kind] || TOGGLE_META.schedule;
  const targetId = item?.id;
  if (
    checking() ||
    st.busy ||
    hubDown ||
    !targetId ||
    hasPendingOverlay(view?.client, meta.entityType, targetId)
  ) {
    return;
  }
  const prevEnabled = Boolean(item.enabled);
  const nextEnabled = !prevEnabled;
  const myLoadSeq = st.loadSeq || 0;

  runOptimistic(view, evCx, {
    entityType: meta.entityType,
    entityId: targetId,
    apply: (rec) => (rec ? { ...rec, enabled: nextEnabled } : rec),
    matchesServer: (rec) => Boolean(rec) && Boolean(rec.enabled) === nextEnabled,
    errorTarget: st,
    errorKey: "error",
    statusKey: "status",
    isActive: () => (st.loadSeq || 0) === myLoadSeq,
    notifyOnError: (errMsg) => ({
      title: `Failed to ${nextEnabled ? "enable" : "pause"} ${meta.label}`,
      body: errMsg,
      level: "error",
    }),
    onOptimisticApplied: () => {
      if ((st.loadSeq || 0) === myLoadSeq && !st.dirty && st.selectedKind === kind && st.selectedId === targetId) {
        st[meta.editorKey] = nextEnabled;
      }
    },
    onRollback: () => {
      if ((st.loadSeq || 0) === myLoadSeq && !st.dirty && st.selectedKind === kind && st.selectedId === targetId) {
        st[meta.editorKey] = prevEnabled;
      }
    },
    mutate: (sleepOpts) => {
      if (kind === "rule") return view.client.updateContextRule(targetId, { enabled: nextEnabled }, sleepOpts);
      if (kind === "webhook") return view.client.updateWebhook(targetId, { enabled: nextEnabled }, sleepOpts);
      if (kind === "chain") return view.client.updateChain(targetId, { enabled: nextEnabled }, sleepOpts);
      return view.client.updateAutomation(targetId, { enabled: nextEnabled }, sleepOpts);
    },
    onSuccess: async ({ result: upd, registered, sleepOpts }) => {
      const [{ spec, token }] = registered;
      const updated = upd || { ...item, enabled: nextEnabled };
      const listKey = kind === "rule"
        ? "contextRules"
        : (kind === "webhook" ? "webhooks" : (kind === "chain" ? "chains" : "automations"));
      if (Array.isArray(view.client?.state?.[listKey])) {
        const idx = view.client.state[listKey].findIndex((x) => x?.id === targetId);
        if (idx >= 0) view.client.state[listKey][idx] = { ...view.client.state[listKey][idx], ...updated };
      } else {
        commitOverlayInState(view.client, spec, token);
      }
      clearPendingOverlay(view.client, spec.entityType, spec.entityId, token);
      if ((st.loadSeq || 0) === myLoadSeq) {
        if (st.selectedKind === kind && st.selectedId === targetId && !st.dirty) {
          if (kind === "rule") loadRuleIntoEditor(view, updated, false, { preserveFeedback: true });
          else if (kind === "webhook") loadWebhookIntoEditor(view, updated, false, { preserveFeedback: true, preserveSecret: true });
          else if (kind === "chain") loadChainIntoEditor(view, updated, false, { preserveFeedback: true });
          else loadScheduleIntoEditor(view, updated, false, { preserveFeedback: true });
        }
        st.status = `${nextEnabled ? "Enabled" : "Paused"} ${meta.label} "${item.name || targetId}"`;
      }
      await refreshHubOrBump(view, sleepOpts);
    },
  });
}

function renderDetailHeader(view, t, state, st, { activeTitle, selectedRunCount, selectedWebhookEventCount, selectedChainRunCount, hubDown }) {
  const isWave = st.selectedKind === "schedule" && st.autoKind === "wave";
  const kindColor = st.selectedKind === "rule"
    ? t.working
    : (st.selectedKind === "webhook" ? (t.ansi6 || t.done) : (st.selectedKind === "chain" ? t.done : t.accent));
  const kindLabel = st.selectedKind === "rule"
    ? "Rule"
    : (st.selectedKind === "webhook" ? "Webhook" : (st.selectedKind === "chain" ? "Chain" : (isWave ? "Wave" : "Schedule")));
  const tabPill = (id, key, label, tooltip) =>
    pill(t, id, label, st.rightTab === key, (_e, evCx) => { st.rightTab = key; evCx.notify(); }, { bgInactive: t.raised, tooltip });
  const headerBtn = (id, label, primary, disabled, onClick, opts = {}) =>
    btn(t, id, label, { primary, disabled, onClick, textSize: 11, ...opts });
  const detailKey = `detail:${st.selectedKind}:${st.isNew ? "new" : (st.selectedId || "new")}`;
  const detailBusy = Boolean(st.busy) || isBusyKey(st, detailKey);

  return h_flex()
    .id("auto-detail-header")
    .flex_none().h(48).px(16).gap(8).items_center().bg(t.chrome).border_b(1).border_color(t.border)
    .child(div().px(6).py(2).rounded(4).bg(kindColor + "22").text_size(10).font_semibold().text_color(kindColor).child(kindLabel))
    .child(div().flex_1().min_w(0).truncate().text_size(13.5).font_semibold().child(activeTitle))
    .when(Boolean(st.dirty), (inner) =>
      inner.child(div().id("auto-dirty-badge").px(6).py(2).rounded(4).bg(t.working + "22").text_size(10).font_semibold().text_color(t.working).child("Unsaved")),
    )
    .when(st.selectedKind === "schedule", (inner) =>
      inner.child(
        h_flex().gap(4)
          .child(tabPill("auto-tab-settings", "settings", "Settings", "Edit schedule configuration"))
          .child(tabPill("auto-tab-runs", "runs", `Runs (${selectedRunCount})`, "View run history for this schedule")),
      ),
    )
    .when(st.selectedKind === "webhook", (inner) =>
      inner.child(
        h_flex().gap(4)
          .child(tabPill("auto-tab-settings", "settings", "Settings", "Edit webhook configuration"))
          .child(tabPill("auto-tab-events", "events", `Events (${selectedWebhookEventCount})`, "View inbound webhook events")),
      ),
    )
    .when(st.selectedKind === "chain", (inner) =>
      inner.child(
        h_flex().gap(4)
          .child(tabPill("auto-tab-settings", "settings", "Settings", "Edit conditional chain configuration"))
          .child(tabPill("auto-tab-runs", "runs", `Runs (${selectedChainRunCount})`, "View chain execution history")),
      ),
    )
    .when(st.selectedKind === "schedule" && !st.isNew && Boolean(st.selectedId), (inner) =>
      inner.child(headerBtn("auto-btn-run-now", detailBusy ? "Running..." : "Run now", false, detailBusy || hubDown, (_e, evCx) => triggerRunNow(view, evCx), { icon: detailBusy ? "spinner" : null, tooltip: "Trigger this schedule immediately" })),
    )
    .when(st.selectedKind === "chain" && !st.isNew && Boolean(st.selectedId), (inner) =>
      inner.child(headerBtn("auto-btn-trigger-chain", detailBusy ? "Triggering..." : "Trigger", false, detailBusy || hubDown, (_e, evCx) => triggerSelectedChain(view, evCx), { icon: detailBusy ? "spinner" : null, tooltip: "Start a manual run of this chain" })),
    )
    .when(st.selectedKind === "webhook" && !st.isNew && Boolean(st.selectedId), (inner) =>
      inner.child(headerBtn("auto-btn-rotate-secret", detailBusy ? "Rotating..." : "Rotate Secret", false, detailBusy || hubDown, (_e, evCx) => rotateSelectedWebhookSecret(view, evCx), { icon: detailBusy ? "spinner" : null, tooltip: "Generate a new webhook signing secret (invalidates previous secret)" })),
    )
    .when(!st.isNew && Boolean(st.selectedId), (inner) =>
      inner.child(headerBtn("auto-btn-duplicate", "Duplicate", false, detailBusy, (_e, evCx) => { duplicateSelected(view, st); evCx.notify(); }, { tooltip: "Create an unsaved copy of this item" })),
    )
    .when(!st.isNew && Boolean(st.selectedId), (inner) =>
      inner.child(headerBtn("auto-btn-delete", st.confirmDelete ? "Confirm Delete" : "Delete", false, detailBusy || hubDown, (_e, evCx) => deleteSelected(view, evCx, state), {
        danger: st.confirmDelete,
        tooltip: st.confirmDelete ? "Click again to permanently delete this item" : "Delete this item from team-hub",
      })),
    )
    .when(st.isNew, (inner) =>
      inner.child(
        cancelBtn(t, "auto-btn-cancel", {
          confirmDiscard: Boolean(st.confirmDiscard),
          disabled: detailBusy,
          h: null,
          textSize: 11,
          tooltip: st.confirmDiscard
            ? "Click again to discard unsaved automation"
            : "Cancel creating item and restore previous selection",
          onClick: (_e, evCx) => cancelAutomationCreate(view, evCx, state),
        }),
      ),
    )
    .child(
      headerBtn("auto-btn-save", detailBusy ? "Saving..." : (st.isNew ? "Create" : "Save"), true, detailBusy || hubDown, (_e, evCx) => {
        if (st.selectedKind === "rule") saveRule(view, evCx);
        else if (st.selectedKind === "webhook") saveWebhook(view, evCx, state);
        else if (st.selectedKind === "chain") saveChain(view, evCx, state);
        else saveSchedule(view, evCx, state);
      }, { icon: detailBusy ? "spinner" : null, tooltip: st.isNew ? "Create this item on team-hub" : "Save changes to team-hub" }),
    );
}

export function renderAutomations(view, cx, t, rawState) {
  const state = projectOptimisticState(view?.client, rawState);
  const st = view.auto;
  if (!st) {
    return div().p(16).text_size(12).text_color(t.dim).child("Automations state not initialized.");
  }
  const hasRules = hasHubFeature(state, "context_rules");
  const hasWebhooks = hasHubFeature(state, "webhooks");
  const hasChains = hasHubFeature(state, "chains");
  const autos = state.automations || [];
  const rules = hasRules ? (state.contextRules || []) : [];
  const webhooks = hasWebhooks ? (state.webhooks || []) : [];
  const chains = hasChains ? (state.chains || []) : [];
  const autoRuns = state.automationRuns || [];
  const webhookEvents = hasWebhooks ? (state.webhookEvents || []) : [];
  const chainRuns = hasChains ? (state.chainRuns || []) : [];
  const hubDown = !state.hubOnline;
  const featureBlocked = (st.selectedKind === "rule" && !hasRules)
    || (st.selectedKind === "webhook" && !hasWebhooks)
    || (st.selectedKind === "chain" && !hasChains);

  // Asynchronous hydration guard: NEVER call .set_value(...) synchronously in render().
  const activeDetailKey = `detail:${st.selectedKind}:${st.isNew ? "new" : (st.selectedId || "new")}`;
  if (!st.isNew && !st.busy && !isBusyKey(st, activeDetailKey)) {
    const selectedRec = st.selectedId
      ? (st.selectedKind === "rule"
        ? rules.find((r) => r.id === st.selectedId)
        : (st.selectedKind === "webhook"
          ? webhooks.find((w) => w.id === st.selectedId)
          : (st.selectedKind === "chain"
            ? chains.find((c) => c.id === st.selectedId)
            : autos.find((a) => a.id === st.selectedId))))
      : null;
    if (selectedRec && !st.dirty) {
      const digest = JSON.stringify(selectedRec);
      if (digest !== st.lastLoadedDigest) {
        st._loadHydrator(cx, view, st.selectedKind, selectedRec, digest, {
          preserveFeedback: true,
          preserveSecret: true,
        });
      }
    } else if (!selectedRec && !st.dirty && (autos.length > 0 || rules.length > 0 || webhooks.length > 0 || chains.length > 0)) {
      if (autos.length > 0) st._loadHydrator(cx, view, "schedule", autos[0], JSON.stringify(autos[0]), {});
      else if (rules.length > 0) st._loadHydrator(cx, view, "rule", rules[0], JSON.stringify(rules[0]), {});
      else if (webhooks.length > 0) st._loadHydrator(cx, view, "webhook", webhooks[0], JSON.stringify(webhooks[0]), {});
      else st._loadHydrator(cx, view, "chain", chains[0], JSON.stringify(chains[0]), {});
    }
  }

  const activeTitle = st.isNew
    ? (st.selectedKind === "rule" ? "New Context Rule" : (st.selectedKind === "webhook" ? "New Webhook" : (st.selectedKind === "chain" ? "New Chain" : (st.autoKind === "wave" ? "New Wave" : "New Schedule"))))
    : (st.selectedKind === "rule" ? (st.ruleNameVal || "Context Rule") : (st.selectedKind === "webhook" ? (st.whNameVal || st.whSlugVal || "Webhook") : (st.selectedKind === "chain" ? (st.chainNameVal || "Chain") : (st.nameVal || (st.autoKind === "wave" ? "Wave" : "Schedule")))));
  const selectedRunCount = st.selectedKind === "schedule" && st.selectedId ? autoRuns.filter((r) => r.automation_id === st.selectedId).length : 0;
  const selectedWebhookEventCount = st.selectedKind === "webhook" && st.selectedId ? webhookEvents.filter((ev) => ev.webhook_id === st.selectedId).length : 0;
  const selectedChainRunCount = st.selectedKind === "chain" && st.selectedId ? chainRuns.filter((cr) => cr.chain_id === st.selectedId).length : 0;

  return h_flex()
    .id("team-panel-automations")
    .size_full().min_h(0).bg(t.canvas).text_color(t.foreground)
    .child(
      renderAutomationsList(view, t, state, st, {
        onApplyTemplate: (templateId) => applyStarterTemplate(view, templateId, state),
        onSelectSchedule: (a) => loadScheduleIntoEditor(view, a, false),
        onSelectRule: (r) => loadRuleIntoEditor(view, r, false),
        onSelectWebhook: (w) => loadWebhookIntoEditor(view, w, false, { explicitSelect: true }),
        onSelectChain: (c) => loadChainIntoEditor(view, c, false),
        onToggleEnabled: (kind, item, evCx) => toggleItemEnabled(view, st, kind, item, evCx, hubDown),
      }),
    )
    .child(
      v_flex()
        .id("auto-right-pane")
        .flex_1().min_w(0).h_full().min_h(0).bg(t.canvas)
        .when(hubDown, (el) => el.child(offlineBanner(t, "auto-offline-banner", state.offlineReason || "team-hub is unreachable")))
        .when(!st.hasLoaded && !st.isNew, (el) =>
          el.child(
            v_flex()
              .id("auto-empty-detail")
              .flex_1().items_center().justify_center().p(24).gap(12)
              .child(div().text_size(14).font_semibold().child("No automation, rule, or webhook selected"))
              .child(div().text_size(12).text_color(t.muted).child("Pick an item on the left or create a Schedule, Context Rule, or Webhook from + New."))
              .child(
                h_flex().gap(8)
                  .child(btn(t, "auto-empty-new-sched", "+ New Schedule", { primary: true, textSize: 11, tooltip: "Create a new recurring schedule", onClick: (_e, evCx) => { applyStarterTemplate(view, "new-schedule", state); evCx.notify(); } }))
                  .when(hasRules, (row) =>
                    row.child(btn(t, "auto-empty-new-rule", "+ New Context Rule", { textSize: 11, tooltip: "Create a new standing context rule", onClick: (_e, evCx) => { applyStarterTemplate(view, "new-rule", state); evCx.notify(); } })),
                  )
                  .when(hasWebhooks, (row) =>
                    row.child(btn(t, "auto-empty-new-webhook", "+ New Webhook", { textSize: 11, tooltip: "Create a new inbound HTTP webhook", onClick: (_e, evCx) => { applyStarterTemplate(view, "new-webhook", state); evCx.notify(); } })),
                  )
                  .when(hasChains, (row) =>
                    row.child(btn(t, "auto-empty-new-chain", "+ New Chain", { textSize: 11, tooltip: "Create a new conditional workflow chain", onClick: (_e, evCx) => { applyStarterTemplate(view, "new-chain", state); evCx.notify(); } })),
                  ),
              ),
          ),
        )
        .when((st.hasLoaded || st.isNew) && featureBlocked, (el) =>
          el.child(
            v_flex()
              .id("auto-feature-unavailable")
              .flex_1().items_center().justify_center().p(24).gap(10)
              .child(div().text_size(13.5).font_semibold().child("Feature unavailable on connected hub"))
              .child(
                div()
                  .text_size(12)
                  .text_color(t.muted)
                  .child(
                    st.selectedKind === "rule"
                      ? "This hub does not advertise 'context_rules'. Upgrade team-hub to manage context rules."
                      : (st.selectedKind === "chain"
                        ? "This hub does not advertise 'chains'. Upgrade team-hub to manage conditional chains."
                        : "This hub does not advertise 'webhooks'. Upgrade team-hub to manage webhooks."),
                  ),
              ),
          ),
        )
        .when((st.hasLoaded || st.isNew) && !featureBlocked, (el) =>
          el
            .child(renderDetailHeader(view, t, state, st, { activeTitle, selectedRunCount, selectedWebhookEventCount, selectedChainRunCount, hubDown }))
            .when(Boolean(st.error || st.status), (inner) => inner.child(statusFeedbackBanner(t, "auto-feedback", st.error, st.status, { mt: 10, textSize: 11.5 })))
            .when(
              st.selectedKind === "webhook" && Boolean(st.revealedSecret) && (!st.revealedSecretForId || !st.selectedId || st.revealedSecretForId === st.selectedId),
              (inner) => inner.child(renderWebhookSecretBanner(t, state, st)),
            )
            .when(st.selectedKind === "schedule" && st.rightTab === "settings", (inner) => inner.child(renderScheduleSettings(view, t, state, st)))
            .when(st.selectedKind === "schedule" && st.rightTab === "runs", (inner) =>
              inner.child(renderScheduleRunsTab(t, state, st, { onTriggerRunNow: (evCx) => triggerRunNow(view, evCx) })),
            )
            .when(st.selectedKind === "rule", (inner) => inner.child(renderRuleSettings(t, state, st)))
            .when(st.selectedKind === "webhook" && st.rightTab === "settings", (inner) => inner.child(renderWebhookSettings(view, t, state, st)))
            .when(st.selectedKind === "webhook" && st.rightTab === "events", (inner) => inner.child(renderWebhookEventsTab(view, t, state, st)))
            .when(st.selectedKind === "chain" && st.rightTab === "settings", (inner) => inner.child(renderChainSettings(view, t, state, st)))
            .when(st.selectedKind === "chain" && st.rightTab === "runs", (inner) => inner.child(renderChainRunsTab(view, t, state, st))),
        ),
    );
}
