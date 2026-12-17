// Two-pane Inbox shell, data derivation, and bottom composer.

import { div, svg } from "gpui-kit";
import { InputState, ScrollHandle, v_flex, h_flex, Input } from "gpui-base";
import {
  agents,
  terminals,
  focused,
  machines,
  shared,
  setShared,
} from "herdr";
import { SHARED_KEYS, SENTINELS } from "../../constants.js";
import {
  bindField,
  btn,
  createAsyncHydrator,
  isBusyKey,
  offlineBanner,
  pill,
  projectOptimisticState,
  refreshIconBtn,
  renderCopyBtn,
  renderCopyableErrorBanner,
  statusFeedbackBanner,
} from "../ui.js";
import { createDropdownSearchState } from "../dropdown.js";
import {
  classifyBead,
  hasNeedsHumanLabel,
  operatorMustActOnWaitingParent,
  resolveBeadOwnership,
} from "../helpers/beads.js";
import {
  openBeadDetail,
  iconPath,
  rankAttentionItems,
  filterSnoozedAttentionItems,
  filterAttentionByCategory,
  resolveSelectedAttentionItem,
  beadMatchesProject,
  hasHubFeature,
  isCanonicalTerminal,
  normalizeTerminalAddress,
} from "../helpers.js";
import { resolveFleetIndexes } from "../helpers/fleet_indexes.js";
import { submitQuestionAnswer } from "./ask_me.js";
import { renderOutsideWebhooks } from "./outside_webhooks.js";
import { resolvePromptTerminalKey } from "./prompt_card.js";
import { getLiveTargets, submitInboxComposer, renderInboxComposer } from "./target_picker.js";

export { getLiveTargets, submitInboxComposer };
import {
  renderWaitingParentsSection,
  submitRequestChanges,
} from "./bead_alerts.js";
import {
  DEFAULT_QUEUE_LIMIT,
  getSnoozedAttentionMap,
  isFocusModeEnabled,
  setFocusModeEnabled,
  scheduleLoadItemEvidence,
  renderQueueFilterBar,
  renderQueuePager,
  renderRankedQueueItem,
  renderFocusModePanes,
  handleInboxKeyDown,
} from "./attention_queue.js";

export { DEFAULT_QUEUE_LIMIT };
import { renderEveryoneFeed } from "./everyone_feed.js";
import { renderLatestDigestCard, triggerShepherdDigest } from "./copilot_cards.js";

function submitSelectedReplyFromInput(view, inbox, evCx) {
  const qid = inbox.selectedQid;
  if (!qid) return;
  const q = (view.client.snapshot().questions || []).find((item) => item?.id === qid);
  if (q) submitQuestionAnswer(view, evCx, q);
}

export function initInboxState(view, cx = null) {
  const inbox = {
    queueHandle: cx && typeof cx.focus_handle === "function" ? cx.focus_handle() : null,
    queueScroll: ScrollHandle && typeof ScrollHandle.new === "function" ? ScrollHandle.new() : null,
    focusMode: false,
    queueFilter: "all",
    queueLimit: DEFAULT_QUEUE_LIMIT,
    showSnoozed: false,
    selectedAttentionKey: "",
    lastSelectedIdx: 0,
    snoozedUntilByKey: {},
    evidenceByKey: {},
    expandedEvidenceKeys: new Set(),
    expandedDiffBeadIds: new Set(),
    requestChangesBeadId: "",
    requestChangesText: "",
    requestChangesDraftsByBead: {},
    requestChangesFocused: false,
    msgFilter: SENTINELS.FILTER_ALL, copiedKey: "", copiedSeq: 0,
    msgSearchText: "",
    msgSearchFocused: false,
    composerText: "",
    composerDraftsByAddr: {},
    composerFocused: false,
    sendMode: "send",
    target: "",
    targetMenuOpen: false,
    targetSearchText: "",
    targetSearchInput: null,
    expandedIds: new Set(),
    composerError: "",
    composerStatus: "",
    sending: false,
    sendingAddrs: new Set(),
    deliverBusy: false,
    deliverBusyIds: new Set(),
    deliverActionById: {},
    selectedQid: "",
    chosenByQid: {},
    replyText: "",
    replyDraftsByQid: {},
    replyFocused: false,
    askBusy: false,
    askBusyKeys: new Set(),
    askActionByKey: {},
    askBusyQids: new Set(),
    askStatus: "",
    askError: "",
    confirmForceCleanRunId: "",
    confirmMergeBeadId: "",
    confirmMergeInfo: null,
    confirmApproveBeadId: "",
    promptReplyText: "",
    promptReplyDraftsByAddr: {},
    promptReplyFocused: false,
    promptBusyAddrs: new Set(),
    promptTargetAddr: "",
    promptError: "",
    promptStatus: "",
    multiCustomKey: "",
    multiCustomFocused: false,
    promptDetailsByAddr: {},
    promptSelectionsByAddr: {},
    promptInspectPending: new Set(),
    promptInspectSeq: {},
    msgSearchInput: null,
    composerInput: null,
    replyInput: null,
    promptReplyInput: null,
    multiCustomInput: null,
    requestChangesInput: null,
    _replyHydrator: null,
  };
  inbox.requestChangesInput = bindField(inbox, "requestChangesText", InputState.new({ placeholder: "Describe requested changes..." }), {
    focusKey: "requestChangesFocused",
    onChange: (next, st) => {
      if (st.requestChangesBeadId) {
        if (!st.requestChangesDraftsByBead) st.requestChangesDraftsByBead = {};
        st.requestChangesDraftsByBead[st.requestChangesBeadId] = next;
      }
    },
  });
  inbox.requestChangesInput.on("submit", (_e, evCx) => {
    const bid = inbox.requestChangesBeadId;
    if (!bid) return;
    const snap = view.client.snapshot();
    const bead = (snap.beads || []).find((b) => b?.id === bid);
    const fleetIndexes = resolveFleetIndexes(view, snap, agents() || [], terminals() || [], focused());
    if (bead) {
      submitRequestChanges(view, evCx, snap, bead, fleetIndexes.latestRunsByBead[bid] || null);
    }
  });
  inbox.msgSearchInput = bindField(inbox, "msgSearchText", InputState.new({ placeholder: "Filter messages..." }), {
    focusKey: "msgSearchFocused",
  });
  inbox.targetSearchState = createDropdownSearchState({
    target: inbox,
    key: "targetSearchText",
    placeholder: "Search targets...",
  });
  inbox.targetSearchInput = inbox.targetSearchState.input;
  inbox.composerInput = bindField(inbox, "composerText", InputState.new({ placeholder: "Message terminal..." }), {
    focusKey: "composerFocused",
    onChange: (next, st) => {
      if (st.target) {
        if (!st.composerDraftsByAddr) st.composerDraftsByAddr = {};
        const key = resolvePromptTerminalKey(st.target, view.client.snapshot());
        if (key) st.composerDraftsByAddr[key] = next;
      }
    },
  });
  inbox.composerInput.on("submit", (_e, evCx) => {
    submitInboxComposer(view, evCx, view.client.snapshot());
  });
  inbox.replyInput = bindField(inbox, "replyText", InputState.new({ placeholder: "Custom reply..." }), {
    focusKey: "replyFocused",
    onChange: (next, st) => {
      if (st.selectedQid) {
        if (!st.replyDraftsByQid) st.replyDraftsByQid = {};
        st.replyDraftsByQid[st.selectedQid] = next;
      }
    },
  });
  inbox.replyInput.on("submit", (_e, evCx) => submitSelectedReplyFromInput(view, inbox, evCx));
  inbox._replyHydrator = createAsyncHydrator(
    (qid, text) => `${qid}\0${text}`,
    (qid, text) => {
      if ((inbox.selectedQid || "__none__") !== qid) return;
      if ((inbox.replyText || "") !== text) return;
      if (inbox.replyInput && inbox.replyInput.value() !== text) {
        inbox.replyInput.set_value(text);
      }
    },
  );
  inbox.promptReplyInput = bindField(inbox, "promptReplyText", InputState.new({ value: "", placeholder: "Custom reply or key text..." }), {
    focusKey: "promptReplyFocused",
    onChange: (next, st) => {
      if (st.promptTargetAddr) {
        if (!st.promptReplyDraftsByAddr) st.promptReplyDraftsByAddr = {};
        const key = resolvePromptTerminalKey(st.promptTargetAddr, view.client.snapshot());
        if (key) st.promptReplyDraftsByAddr[key] = next;
      }
    },
  });
  inbox.multiCustomInput = InputState.new({
    value: "",
    placeholder: "Type your own answer...",
  });
  inbox.multiCustomInput.on("change", (_e, evCx) => {
    const key = String(inbox.multiCustomKey || "");
    const sep = key.lastIndexOf("|");
    if (sep <= 0) return;
    const addr = key.slice(0, sep);
    const qi = Number(key.slice(sep + 1));
    if (!addr || !Number.isInteger(qi) || qi < 0) return;
    if (!inbox.promptSelectionsByAddr) inbox.promptSelectionsByAddr = {};
    if (!inbox.promptSelectionsByAddr[addr]) inbox.promptSelectionsByAddr[addr] = {};
    const prev = inbox.promptSelectionsByAddr[addr][qi] || {};
    inbox.promptSelectionsByAddr[addr][qi] = {
      ...prev,
      useCustom: true,
      customText: inbox.multiCustomInput.value(),
    };
    evCx.notify();
  });
  inbox.multiCustomInput.on("focus", (_e, evCx) => {
    inbox.multiCustomFocused = true;
    evCx.notify();
  });
  inbox.multiCustomInput.on("blur", (_e, evCx) => {
    inbox.multiCustomFocused = false;
    evCx.notify();
  });
  return inbox;
}

function computeInboxData(view, cx, state, liveAgents, allTerms, opts = {}) {
  const rawProject = shared(SHARED_KEYS.PROJECT) || SENTINELS.FILTER_ALL;
  const focusedInfo = opts?.focusedInfo !== undefined ? opts.focusedInfo : focused();
  const fleetIndexes = opts?.fleetIndexes || resolveFleetIndexes(view, state, liveAgents, allTerms, focusedInfo);
  const activeProjects = fleetIndexes.projects;
  const selectedProject = rawProject !== SENTINELS.FILTER_ALL && activeProjects.includes(rawProject)
    ? rawProject
    : SENTINELS.FILTER_ALL;
  const isProjectFiltered = Boolean(selectedProject && selectedProject !== SENTINELS.FILTER_ALL);

  const {
    idCtx,
    runsByBead,
    latestRunsByBead,
    runsByTerminal,
    assignmentsByBead,
    profilesBySlug,
    openChildrenByParent,
    reviewCtx,
    addrInfo,
    resolveDisplayName,
    matchesProject,
    termsByCanonical,
  } = fleetIndexes;
  const termsLookup = termsByCanonical instanceof Map && termsByCanonical.size > 0 ? termsByCanonical : allTerms;
  const latestHandoffsByBead = typeof fleetIndexes.getLatestHandoffsByBead === "function"
    ? fleetIndexes.getLatestHandoffsByBead()
    : null;
  const latestMqByBead = typeof fleetIndexes.getLatestMergeQueueByBead === "function"
    ? fleetIndexes.getLatestMergeQueueByBead()
    : null;
  const beadsById = fleetIndexes.getBeadsByIdObj();
  const allBeads = state.beads || [];
  const attentionItems = fleetIndexes.getAttentionItems(selectedProject);
  const fleetAttentionItems = typeof fleetIndexes.getFleetAttentionItems === "function"
    ? fleetIndexes.getFleetAttentionItems(selectedProject)
    : [];
  const depCounts = fleetIndexes.getDepCounts();
  const rankedHuman = rankAttentionItems(attentionItems, state, { depCounts });
  const rankedFleetAll = rankAttentionItems(fleetAttentionItems, state, { depCounts });
  const snoozedMap = getSnoozedAttentionMap(view.inbox);
  const { active: activeRanked, snoozed: snoozedHuman } = filterSnoozedAttentionItems(
    rankedHuman,
    snoozedMap,
  );
  const { active: activeFleet, snoozed: snoozedFleet } = filterSnoozedAttentionItems(
    rankedFleetAll,
    snoozedMap,
  );
  const snoozedItems = [...snoozedHuman, ...snoozedFleet];
  const openQuestions = [];
  for (const item of rankedHuman) {
    if (item.kind === "question") openQuestions.push(item.question);
  }
  if (openQuestions.length > 0 && !openQuestions.some((q) => q.id === view.inbox.selectedQid)) {
    const ib = view.inbox;
    if (!ib.replyDraftsByQid) ib.replyDraftsByQid = {};
    if (ib.selectedQid) ib.replyDraftsByQid[ib.selectedQid] = ib.replyText || "";
    const nextQid = openQuestions[0].id;
    const nextDraft = ib.replyDraftsByQid[nextQid] || "";
    ib.selectedQid = nextQid;
    ib.replyText = nextDraft;
    if (ib._replyHydrator && ib.replyInput && ib.replyInput.value() !== nextDraft) {
      ib._replyHydrator(cx, nextQid, nextDraft);
    }
  } else if (openQuestions.length === 0 && view.inbox.selectedQid) {
    const ib = view.inbox;
    if (!ib.replyDraftsByQid) ib.replyDraftsByQid = {};
    ib.replyDraftsByQid[ib.selectedQid] = ib.replyText || "";
    ib.selectedQid = "";
    ib.replyText = "";
    if (ib._replyHydrator && ib.replyInput && ib.replyInput.value() !== "") {
      ib._replyHydrator(cx, "__none__", "");
    }
  }

  const waitingParentBeads = [];
  const fleetWaitingParentBeads = [];
  for (const b of allBeads) {
    if (!b || b.status === "closed") continue;
    if (!beadMatchesProject(b, selectedProject)) continue;
    const openKids = openChildrenByParent.get(String(b.id)) || [];
    if (openKids.length === 0) continue;
    const col = assignmentsByBead[b.id]?.column || classifyBead(b, state.readyIds, runsByBead[b.id] || null);
    if (
      (col === "Needs You" || col === "Awaiting merge") &&
      operatorMustActOnWaitingParent(b, openKids, state, reviewCtx)
    ) {
      const entry = { bead: b, col, openChildren: openKids };
      if (hasNeedsHumanLabel(b.labels) || resolveBeadOwnership(b, state, reviewCtx).explicitHuman) {
        waitingParentBeads.push(entry);
      } else {
        fleetWaitingParentBeads.push(entry);
      }
    }
  }

  const askCount = activeRanked.length;
  const fleetCount = activeFleet.length;

  const projectMessages = (state.messages || []).filter((m) => {
    if (!isProjectFiltered) return true;
    if (m.project) return m.project === selectedProject;
    if (m.bead_id) return matchesProject(selectedProject, m.bead_id, "");
    return matchesProject(selectedProject, "", "", m.to_addr || "") || matchesProject(selectedProject, "", "", m.from_addr || "");
  });

  const partyNameCache = new Map();
  const resolvePartyName = (addr, agentSlug) => {
    const cleanAddr = String(addr || "").trim();
    const cleanAgent = String(agentSlug || "").trim();
    const cacheKey = `${cleanAddr}\0${cleanAgent}`;
    const cached = partyNameCache.get(cacheKey);
    if (cached !== undefined) return cached;
    let resolved;
    if (cleanAddr === "human" || cleanAgent === "human") resolved = "You";
    else if (cleanAgent) resolved = resolveDisplayName(cleanAgent, cleanAgent);
    else {
      let info = addrInfo[cleanAddr] || null;
      if (!info && idCtx && !isCanonicalTerminal(cleanAddr)) {
        const norm = normalizeTerminalAddress(cleanAddr, idCtx);
        if (norm.ok && norm.canonical) info = addrInfo[norm.canonical] || null;
      }
      resolved = info?.displayName || cleanAddr || "unknown";
    }
    partyNameCache.set(cacheKey, resolved);
    return resolved;
  };

  return {
    selectedProject, isProjectFiltered, beadsById, latestRunsByBead, runsByTerminal,
    assignmentsByBead, profilesBySlug, allTerms, termsLookup, termsByCanonical,
    latestHandoffsByBead, latestMqByBead,
    rankedAll: activeRanked, rankedFleet: activeFleet, snoozedItems, openQuestions,
    waitingParentBeads, fleetWaitingParentBeads,
    askCount, fleetCount, projectMessages, resolvePartyName,
  };
}

function buildSplitQueueChildren(view, cx, t, state, connectedMachines, {
  visibleItems,
  selectedItem,
  selectedIdx = 0,
  isSnoozed,
  data,
}) {
  const ib = view.inbox;
  const baseLimit = Math.max(DEFAULT_QUEUE_LIMIT, Number(ib?.queueLimit) || DEFAULT_QUEUE_LIMIT);
  const effLimit = selectedIdx >= baseLimit ? selectedIdx + 1 : baseLimit;
  const renderCount = Math.min(visibleItems.length, effLimit);
  const children = [];
  const scrollIndexByKey = new Map();
  for (let i = 0; i < renderCount; i += 1) {
    const item = visibleItems[i];
    if (item.kind === "webhook") {
      const whEvents = [];
      const whKeys = [];
      while (i < renderCount && visibleItems[i].kind === "webhook") {
        whEvents.push(visibleItems[i].event);
        whKeys.push(visibleItems[i].key);
        i += 1;
      }
      i -= 1;
      const whEl = renderOutsideWebhooks(view, t, state, whEvents);
      if (whEl) {
        const childIdx = children.length;
        for (const k of whKeys) scrollIndexByKey.set(k, childIdx);
        children.push(whEl);
      }
      continue;
    }
    const childIdx = children.length;
    scrollIndexByKey.set(item.key, childIdx);
    children.push(
      renderRankedQueueItem(view, cx, t, state, connectedMachines, item, i, {
        selected: Boolean(selectedItem && selectedItem.key === item.key),
        isSnoozed,
        visibleItems,
        data,
        openBeadDetail,
      }),
    );
  }
  const hiddenCount = Math.max(0, visibleItems.length - renderCount);
  if (hiddenCount > 0 || (visibleItems.length > DEFAULT_QUEUE_LIMIT && effLimit > DEFAULT_QUEUE_LIMIT)) {
    children.push(renderQueuePager(t, ib, renderCount, visibleItems.length, hiddenCount, effLimit));
  }
  return { children, scrollIndexByKey };
}

function inboxEmptyStateMessage({ showSnoozed, isFleetView, askCount, fleetCount }) {
  if (showSnoozed) return "No snoozed items.";
  if (isFleetView) return "No fleet or agent alerts right now.";
  if (askCount === 0) {
    return fleetCount > 0
      ? `Nothing needs human attention right now. (${fleetCount} agent alert(s) in Fleet)`
      : "Nothing needs human attention right now.";
  }
  return "No Needs Human items match this filter.";
}

export function renderInbox(view, cx, t, rawState) {
  const state = projectOptimisticState(view?.client, rawState);
  const ib = view.inbox;
  const connectedMachines = machines();
  const liveAgents = agents() || [];
  const allTerms = terminals() || [];
  const focusedInfo = focused();
  const fleetIndexes = resolveFleetIndexes(view, state, liveAgents, allTerms, focusedInfo);
  const allCards = fleetIndexes.cards;
  const data = computeInboxData(view, cx, state, liveAgents, allTerms, { fleetIndexes, focusedInfo });
  const isDegraded = !state.hubOnline || !state.bdOnline;

  const focusMode = isFocusModeEnabled(ib);
  const showSnoozed = Boolean(ib.showSnoozed) && data.snoozedItems.length > 0;
  if (ib.showSnoozed && data.snoozedItems.length === 0) ib.showSnoozed = false;
  const activeFilter = ib.queueFilter || "all";
  const isFleetView = !showSnoozed && activeFilter === "fleet";
  const visibleItems = showSnoozed
    ? data.snoozedItems
    : (isFleetView ? data.rankedFleet : filterAttentionByCategory(data.rankedAll, activeFilter));
  const { item: selectedItem, index: selectedIdx } = resolveSelectedAttentionItem(
    visibleItems,
    ib.selectedAttentionKey,
    ib.lastSelectedIdx,
  );
  if (selectedItem) {
    ib.selectedAttentionKey = selectedItem.key;
    ib.lastSelectedIdx = selectedIdx;
    if (focusMode) {
      scheduleLoadItemEvidence(view, cx, selectedItem, state, {
        termsLookup: data.termsByCanonical || data.allTerms,
        data,
      });
    }
  } else {
    ib.selectedAttentionKey = "";
    ib.lastSelectedIdx = 0;
  }

  const digestCard = renderLatestDigestCard(view, t, state, {
    selectedProject: data.selectedProject,
  });
  const hasCopilot = hasHubFeature(state, "shepherd_copilot");

  const splitQueue = focusMode
    ? { children: [], scrollIndexByKey: new Map(visibleItems.map((it, idx) => [it.key, idx])) }
    : buildSplitQueueChildren(view, cx, t, state, connectedMachines, { visibleItems, selectedItem, selectedIdx, isSnoozed: showSnoozed, data });

  return v_flex()
    .id("team-inbox-root")
    .when(Boolean(ib.queueHandle), (el) => el.track_focus(ib.queueHandle))
    .on_key_down((e, evCx) =>
      handleInboxKeyDown(view, evCx, e, {
        state,
        connectedMachines,
        visibleItems,
        scrollIndexByKey: splitQueue.scrollIndexByKey,
        data,
        openBeadDetail,
      }),
    )
    .size_full().min_h(0).bg(t.canvas).text_color(t.foreground)
    .child(
      h_flex()
        .id("team-inbox-header")
        .flex_none().h(44).px(16).gap(10).items_center().bg(t.chrome).border_b(1).border_color(t.border)
        .child(svg(iconPath("inbox")).size(15).flex_none().text_color(t.accent))
        .child(div().text_size(14.5).font_semibold().child("Inbox"))
        .child(
          div().px(7).py(2).rounded(6).bg(data.askCount > 0 ? t.blocked + "22" : t.surface)
            .text_size(11).font_semibold().text_color(data.askCount > 0 ? t.blocked : t.muted)
            .child(`Needs Human: ${data.askCount}`),
        )
        .child(div().px(7).py(2).rounded(6).bg(t.surface).text_size(11).text_color(t.muted).child(`Everyone: ${data.projectMessages.length}`))
        .when(data.isProjectFiltered, (el) =>
          el.child(
            div().id("inbox-project-filter-chip").px(7).py(2).rounded(6).bg(t.done + "20").border_1().border_color(t.done + "55")
              .text_size(11).font_medium().text_color(t.done).cursor_pointer().tooltip("Click to clear project filter")
              .on_click(() => setShared(SHARED_KEYS.PROJECT, SENTINELS.FILTER_ALL))
              .child(`Project: ${data.selectedProject} (x)`),
          ),
        )
        .child(div().flex_1())
        .when(hasCopilot, (el) =>
          el.child(
            btn(t, "inbox-btn-digest", isBusyKey(ib, "digest", "askBusyKeys") ? "Digest..." : "Digest", {
              px: 8,
              py: 4,
              textSize: 11,
              disabled: !state.hubOnline || Boolean(ib.askBusy) || isBusyKey(ib, "digest", "askBusyKeys"),
              tooltip: "Generate a Shepherd standup digest from runs, messages, and beads",
              onClick: (_e, evCx) =>
                triggerShepherdDigest(
                  view,
                  evCx,
                  state,
                  data.isProjectFiltered ? data.selectedProject : "",
                ),
            }),
          ),
        )
        .child(
          pill(
            t,
            "inbox-focus-mode-toggle",
            focusMode ? "Focus: On" : "Focus",
            focusMode,
            (_e, evCx) => {
              setFocusModeEnabled(ib, !focusMode);
              ib.queueHandle?.focus?.();
              evCx.notify();
            },
            {
              px: 8,
              py: 4,
              textSize: 11,
              tooltip: focusMode
                ? "Exit Focus mode and show Everyone feed (f)"
                : "Enter distraction-free Focus mode for the ranked Attention Queue (f)",
            },
          ),
        )
        .child(
          refreshIconBtn(view, t, "inbox-btn-refresh", {
            tooltip: "Refresh inbox questions, prompts, and feed",
            onClick: (_e, evCx) => {
              ib.confirmForceCleanRunId = "";
              ib.confirmMergeBeadId = "";
              ib.confirmMergeInfo = null;
              ib.confirmApproveBeadId = "";
              view.forceRefresh(evCx);
            },
          }),
        ),
    )
    .when(isDegraded, (el) =>
      el.child(offlineBanner(t, "inbox-offline-banner", state.offlineReason || "team-hub or bd serve is offline", (_e, evCx) => view.forceRefresh(evCx), renderCopyBtn(t, view, "inbox-offline-error-copy", state.offlineReason || "team-hub or bd serve is offline", { tooltip: "Copy offline error message to clipboard" }))),
    )
    .when(focusMode, (el) =>
      el.child(
        renderFocusModePanes(view, cx, t, state, connectedMachines, {
          rankedAll: data.rankedAll,
          rankedFleet: data.rankedFleet,
          visibleItems,
          snoozedItems: data.snoozedItems,
          selectedItem,
          selectedIdx,
          data,
          openBeadDetail,
        }),
      ),
    )
    .when(!focusMode, (el) =>
      el.child(
        h_flex()
          .id("team-inbox-panes")
          .flex_1().min_h(0).min_w(0).p(12).gap(12)
          .child(
            v_flex()
              .id("inbox-ask-pane")
              .flex_1().min_w(0).h_full().min_h(0).rounded(9).border_1().border_color(t.border).bg(t.chrome)
              .child(
                h_flex().flex_none().px(12).py(9).justify_between().items_center().border_b(1).border_color(t.border)
                  .child(div().text_size(12.5).font_semibold().child(isFleetView ? "Fleet alerts" : "Needs Human"))
                  .child(div().text_size(11).text_color(t.dim).child(isFleetView ? `${data.fleetCount} alert(s)` : `${data.askCount} item(s)`)),
              )
              .child(
                renderQueueFilterBar(view, t, {
                  rankedAll: data.rankedAll,
                  rankedFleet: data.rankedFleet,
                  visibleItems,
                  snoozedItems: data.snoozedItems,
                  activeFilter,
                  showSnoozed,
                }),
              )
              .when(Boolean(ib.askError), (inner) => inner.child(renderCopyableErrorBanner(t, view, "inbox-ask-error", ib.askError, { mx: 10, mt: 8 })))
              .when(Boolean(ib.askStatus), (inner) => inner.child(statusFeedbackBanner(t, "inbox-ask-status", "", ib.askStatus, { mx: 10, mt: 8, py: 7 })))
              .when(Boolean(ib.promptError), (inner) => inner.child(renderCopyableErrorBanner(t, view, "inbox-prompt-error", ib.promptError, { mx: 10, mt: 8 })))
              .when(Boolean(ib.promptStatus), (inner) => inner.child(statusFeedbackBanner(t, "inbox-prompt-status", "", ib.promptStatus, { mx: 10, mt: 8, py: 7 })))
              .when(Boolean(digestCard), (inner) => inner.child(digestCard))
              .child(
                v_flex()
                  .id("inbox-ask-scroll")
                  .flex_1().min_h(0).p(10).gap(8).overflow_y_scrollbar()
                  .when(Boolean(ib.queueScroll), (inner) => inner.track_scroll(ib.queueScroll))
                  .when(visibleItems.length === 0, (inner) =>
                    inner.child(
                      div().p(14).rounded(8).bg(t.surface).border_1().border_color(t.border).text_size(12).text_color(t.dim)
                        .child(inboxEmptyStateMessage({ showSnoozed, isFleetView, askCount: data.askCount, fleetCount: data.fleetCount })),
                    ),
                  )
                  .children(splitQueue.children)
                  .when(!showSnoozed && activeFilter === "all" && data.waitingParentBeads.length > 0, (inner) =>
                    inner.child(renderWaitingParentsSection(t, data.waitingParentBeads, openBeadDetail, view)),
                  )
                  .when(isFleetView && data.fleetWaitingParentBeads.length > 0, (inner) =>
                    inner.child(renderWaitingParentsSection(t, data.fleetWaitingParentBeads, openBeadDetail, view)),
                  ),
              ),
          )
          .child(
            v_flex()
              .id("inbox-everyone-pane")
              .flex_1().min_w(0).h_full().min_h(0).rounded(9).border_1().border_color(t.border).bg(t.chrome)
              .children(
                renderEveryoneFeed(view, t, state, {
                  allTerms,
                  projectMessages: data.projectMessages,
                  resolvePartyName: data.resolvePartyName,
                  openBeadDetail,
                }),
              )
              .child(renderInboxComposer(view, t, state, connectedMachines, { liveAgents, allTerms, cards: allCards, focusedInfo })),
          ),
      ),
    );
}
