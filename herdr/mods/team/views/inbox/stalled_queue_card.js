// Stalled-agent queued-messages Inbox card and Interrupt & deliver / Switch model / Dismiss actions.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking, run, shared, setShared, terminals } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { clearPendingOverlay, commitOverlayInState } from "../../client_optimistic.js";
import { runHc } from "../../client_transport.js";
import { btn, bumpDataVersion, getBusySet, hasPendingOverlay, isBusyKey, renderCopyBtn, renderCopyableErrorBanner, runOptimistic } from "../ui.js";
import { ensureHarnessModelsLoaded } from "../model_picker.js";
import {
  focusAgentInRoom,
  getIdentityContext,
  isCanonicalMachine,
  isCanonicalTerminal,
  isMachineOffline,
  machineDisplayLabel,
  routeForCanonicalTerminal,
  truncateText,
} from "../helpers.js";

function resolveStalledTerminalRoute(r, state, idCtx, allTerms) {
  const rawTerm = String(r?.terminal || "").trim();
  if (!rawTerm) return { ok: false, hcTarget: "", uiAddress: "", isUnresolved: false };
  const isUnresolved =
    r?.identity_state === "unresolved" ||
    (Boolean(r?.machine) && !isCanonicalMachine(r.machine)) ||
    !isCanonicalTerminal(rawTerm);
  if (isUnresolved) {
    return {
      ok: !r?.identity_state || r.identity_state !== "unresolved",
      hcTarget: r?.identity_state === "unresolved" ? "" : rawTerm,
      uiAddress: r?.identity_state === "unresolved" ? "" : rawTerm,
      isUnresolved: r?.identity_state === "unresolved",
    };
  }
  if (!idCtx) return { ok: false, hcTarget: "", uiAddress: "", isUnresolved: false };
  const route = routeForCanonicalTerminal(rawTerm, idCtx, allTerms);
  return {
    ok: Boolean(route?.ok && route.hcTarget),
    hcTarget: route?.hcTarget || "",
    uiAddress: route?.uiAddress || "",
    isUnresolved: false,
  };
}

function stalledRunMatchesServer(rid, srvRun, srvState) {
  const hasAttention = Array.isArray(srvState?.attentionItems) &&
    srvState.attentionItems.some((a) => String(a?.run_id || "") === rid);
  if (!srvRun) return !hasAttention;
  if (srvRun.stall_dismissed || !srvRun.stall_reason || srvRun.status !== "running") return true;
  return false;
}

export function triggerInterruptAndDeliver(view, evCx, state, item) {
  const ib = view.inbox;
  const r = item?.run;
  const rid = String(r?.id || "");
  if (checking() || !rid || isBusyKey(ib, `stalled:${rid}`, "askBusyKeys") || hasPendingOverlay(view.client, "run", rid)) {
    return;
  }
  const idCtx = getIdentityContext(state);
  const allTerms = terminals() || [];
  const route = resolveStalledTerminalRoute(r, state, idCtx, allTerms);
  if (!route.ok || !route.hcTarget) {
    ib.askError = "Cannot interrupt: terminal is unreachable or unresolved";
    bumpDataVersion();
    evCx?.notify?.();
    return;
  }

  const busySet = getBusySet(ib, "askBusyKeys");
  const prevAttentionKey = ib.selectedAttentionKey || "";

  runOptimistic(view, evCx, {
    entityType: "run",
    entityId: rid,
    detachOnBgHost: true,
    apply: (runRow) => (runRow ? { ...runRow, stall_dismissed: true } : runRow),
    applyState: (draft) => {
      if (Array.isArray(draft.attentionItems)) {
        draft.attentionItems = draft.attentionItems.filter((a) => String(a?.run_id || "") !== rid);
      }
    },
    matchesServer: (srvRun, srvState) => stalledRunMatchesServer(rid, srvRun, srvState),
    errorTarget: ib,
    errorKey: "askError",
    statusKey: "askStatus",
    onOptimisticApplied: () => {
      busySet?.add(`stalled:${rid}`);
      if (prevAttentionKey === `stalled_agent_queue:${rid}`) {
        ib.selectedAttentionKey = "";
      }
    },
    mutate: async (sleepOpts) => {
      let res = await runHc(["interrupt", "--json", route.hcTarget], sleepOpts);
      const errOut = String(res?.stderr || res?.stdout || "");
      if (res && res.code !== 0 && /unknown|unrecognized/i.test(errOut)) {
        res = await runHc(["keys", route.hcTarget, "esc"], sleepOpts);
      }
      if (!res || res.code !== 0) {
        throw new Error((res?.stderr || res?.stdout || `Interrupt failed (${res?.code ?? "error"})`).trim());
      }
      let deliverRes = null;
      if (state.hubOnline && typeof view.client?.deliverMessages === "function") {
        deliverRes = await view.client.deliverMessages(sleepOpts).catch(() => null);
      }
      return { res, deliverRes };
    },
    onSuccess: async ({ result, registered, sleepOpts }) => {
      busySet?.delete(`stalled:${rid}`);
      const deliveredIds = new Set(
        Array.isArray(result?.deliverRes?.delivered)
          ? result.deliverRes.delivered.map((m) => String(m?.id || "")).filter(Boolean)
          : [],
      );
      if (deliveredIds.size > 0 && Array.isArray(view.client?.state?.messages)) {
        view.client.state.messages = view.client.state.messages.map((m) =>
          (m && deliveredIds.has(String(m.id)) ? { ...m, status: "delivered" } : m),
        );
        view.client.localMutationSeq = (view.client.localMutationSeq || 0) + 1;
      }
      for (const { spec, token } of registered) {
        commitOverlayInState(view.client, spec, token);
        clearPendingOverlay(view.client, spec.entityType, spec.entityId, token);
      }
      const label = r.agent || route.uiAddress || rid;
      ib.askStatus = `Sent interrupt to ${label}; normal delivery will deliver queued messages`;
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh({ hubOnly: true });
      }
    },
    onRollback: (_err, errMsg) => {
      busySet?.delete(`stalled:${rid}`);
      if (prevAttentionKey === `stalled_agent_queue:${rid}`) {
        ib.selectedAttentionKey = prevAttentionKey;
      }
      ib.askError = errMsg;
    },
    notifyOnError: (errMsg) => ({
      title: `Failed to interrupt ${r.agent || rid}`,
      body: errMsg,
      level: "error",
    }),
  });
}

export function openAgentModelPicker(view, evCx, state, item) {
  if (checking()) return;
  const r = item?.run || {};
  const agentSlug = String(r.agent || "").trim();
  const profile = agentSlug
    ? (state?.agentProfiles || []).find((p) => p?.slug === agentSlug) || null
    : null;

  if (profile) {
    setShared(SHARED_KEYS.STUDIO_SELECT_AGENT, profile.slug);
    setShared(SHARED_KEYS.STUDIO_SELECT_NONCE, Date.now());
    setShared(SHARED_KEYS.VIEW, "agents");
    setShared(SHARED_KEYS.STUDIO_TAB, "agents");
    setShared(SHARED_KEYS.AGENT_EDITOR_MODE, "form");
    if (view.agentEd) {
      view.agentEd.pendingOpenModelPicker = true;
      if (
        !view.agentEd.isNew &&
        view.agentEd.hasLoadedProfile &&
        view.agentEd.slug === profile.slug &&
        view.agentEd.modelPicker
      ) {
        view.agentEd.pendingOpenModelPicker = false;
        view.agentEd.modelPicker.modelMenuOpen = true;
        ensureHarnessModelsLoaded(
          view,
          view.agentEd.modelPicker,
          evCx,
          profile.harness || "claude",
          profile.default_machine || "local",
        );
      }
    }
    run("layout.select", { stack: "team-stage", child: "panel-stage" });
    evCx?.notify?.();
    return;
  }

  const idCtx = getIdentityContext(state);
  const allTerms = terminals() || [];
  const route = resolveStalledTerminalRoute(r, state, idCtx, allTerms);
  if (route.uiAddress) {
    setShared(SHARED_KEYS.DRAWER_TAB, "agent");
    focusAgentInRoom(route.uiAddress, evCx, { identityContext: idCtx, terminals: allTerms });
    run("layout.show", { id: "room-drawer" });
  }
}

export function triggerDismissStalledQueue(view, evCx, state, item) {
  const ib = view.inbox;
  const r = item?.run;
  const rid = String(r?.id || "");
  if (checking() || !rid || isBusyKey(ib, `stalled:${rid}`, "askBusyKeys") || hasPendingOverlay(view.client, "run", rid)) {
    return;
  }
  const rawPrev = shared(SHARED_KEYS.DISMISSED_STALL_RUNS);
  const prevList = Array.isArray(rawPrev) ? rawPrev.map(String) : [];
  const nextList = Array.from(new Set([...prevList, rid]));
  const prevAttentionKey = ib.selectedAttentionKey || "";

  if (!state.hubOnline || typeof view.client?.updateRun !== "function") {
    setShared(SHARED_KEYS.DISMISSED_STALL_RUNS, nextList);
    if (prevAttentionKey === `stalled_agent_queue:${rid}`) {
      ib.selectedAttentionKey = "";
    }
    ib.askStatus = `Dismissed stall notice for ${r.agent || rid}`;
    ib.askError = "";
    bumpDataVersion();
    evCx?.notify?.();
    return;
  }

  const busySet = getBusySet(ib, "askBusyKeys");
  runOptimistic(view, evCx, {
    entityType: "run",
    entityId: rid,
    detachOnBgHost: true,
    apply: (runRow) => (runRow ? { ...runRow, stall_dismissed: true } : runRow),
    applyState: (draft) => {
      if (Array.isArray(draft.attentionItems)) {
        draft.attentionItems = draft.attentionItems.filter((a) => String(a?.run_id || "") !== rid);
      }
    },
    matchesServer: (srvRun, srvState) => stalledRunMatchesServer(rid, srvRun, srvState),
    errorTarget: ib,
    errorKey: "askError",
    statusKey: "askStatus",
    onOptimisticApplied: () => {
      busySet?.add(`stalled:${rid}`);
      setShared(SHARED_KEYS.DISMISSED_STALL_RUNS, nextList);
      if (prevAttentionKey === `stalled_agent_queue:${rid}`) {
        ib.selectedAttentionKey = "";
      }
    },
    mutate: (sleepOpts) => view.client.updateRun(rid, { stall_dismissed: true }, sleepOpts),
    onSuccess: async ({ registered, sleepOpts }) => {
      busySet?.delete(`stalled:${rid}`);
      for (const { spec, token } of registered) {
        commitOverlayInState(view.client, spec, token);
        clearPendingOverlay(view.client, spec.entityType, spec.entityId, token);
      }
      ib.askStatus = `Dismissed stall notice for ${r.agent || rid}`;
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh({ hubOnly: true });
      }
    },
    onRollback: (_err, errMsg) => {
      busySet?.delete(`stalled:${rid}`);
      setShared(SHARED_KEYS.DISMISSED_STALL_RUNS, prevList);
      if (prevAttentionKey === `stalled_agent_queue:${rid}`) {
        ib.selectedAttentionKey = prevAttentionKey;
      }
      ib.askError = errMsg;
    },
    notifyOnError: (errMsg) => ({
      title: `Failed to dismiss stall notice (${r.agent || rid})`,
      body: errMsg,
      level: "error",
    }),
  });
}

function buildStalledQueueCopyText(r, item, displayMachine, queuedMsgs) {
  const parts = [
    `Stalled: model API errors (${r.agent || r.id})`,
    `Agent: ${r.agent || "worker"} | Run: ${r.id}${r.terminal ? " | Terminal: " + r.terminal : ""} | Machine: ${displayMachine}`,
    item.stallDetail ? `Detail: ${item.stallDetail}` : "",
  ];
  for (const qm of queuedMsgs) {
    const body = String(qm?.body || "").trim();
    if (body) parts.push(body);
  }
  return parts.filter(Boolean).join("\n");
}

export function renderStalledAgentQueueCard(view, t, state, connectedMachines, item, openBeadDetail, opts = null) {
  const ib = view.inbox;
  const r = item?.run || {};
  const idCtx = getIdentityContext(state);
  const termsLookup = opts?.termsLookup || opts?.allTerms || terminals() || [];
  const isUnresolved =
    r.identity_state === "unresolved" ||
    (Boolean(r.machine) && !isCanonicalMachine(r.machine)) ||
    (Boolean(r.terminal) && !isCanonicalTerminal(r.terminal));
  const displayMachine = isUnresolved ? "unresolved" : (machineDisplayLabel(r.machine, idCtx) || r.machine || "local");
  const machineDown = isUnresolved || isMachineOffline(r.machine, connectedMachines, idCtx);
  const route = resolveStalledTerminalRoute(r, state, idCtx, termsLookup);
  const cardBusy = isBusyKey(ib, `stalled:${r.id}`, "askBusyKeys") || hasPendingOverlay(view.client, "run", r.id);
  const canInterrupt = !cardBusy && !machineDown && Boolean(route.ok && route.hcTarget);
  const hasProfile = Boolean(r.agent && (state?.agentProfiles || []).some((p) => p?.slug === r.agent));
  const canSwitchModel = Boolean(hasProfile || route.uiAddress);
  const waitingLabel = item.summary || `${item.queuedCount || 1} messages waiting`;
  const queuedMsgs = Array.isArray(item.queuedMessages) ? item.queuedMessages : [];
  const firstPreview = queuedMsgs[0]?.body
    ? truncateText(String(queuedMsgs[0].body).replace(/\s+/g, " ").trim(), 100)
    : "";
  const copyText = buildStalledQueueCopyText(r, item, displayMachine, queuedMsgs);

  return v_flex()
    .id(`inbox-stalled-queue-${r.id}`)
    .flex_none()
    .p(10)
    .gap(6)
    .rounded(8)
    .border_1()
    .border_color(t.blocked + "65")
    .bg(t.surface)
    .child(
      h_flex()
        .flex_wrap()
        .gap(6)
        .items_center()
        .child(
          div()
            .id(`inbox-stalled-badge-${r.id}`)
            .px(5)
            .py(1)
            .rounded(4)
            .bg(t.blocked + "22")
            .text_size(10)
            .font_semibold()
            .text_color(t.blocked)
            .child("Stalled: model API errors"),
        )
        .child(div().text_size(12).font_semibold().text_color(t.foreground).child(r.agent || r.id))
        .child(
          div()
            .id(`inbox-stalled-waiting-${r.id}`)
            .px(5)
            .py(1)
            .rounded(4)
            .bg(t.working + "22")
            .text_size(10)
            .font_semibold()
            .text_color(t.working)
            .child(waitingLabel),
        )
        .when(Boolean(r.bead_id), (el) =>
          el.child(
            div()
              .id(`inbox-stalled-bead-${r.id}`)
              .px(5)
              .py(1)
              .rounded(4)
              .bg(t.raised)
              .border_1()
              .border_color(t.border)
              .text_size(10)
              .font_semibold()
              .text_color(t.accent)
              .tooltip(`Open bead ${r.bead_id}`)
              .cursor_pointer()
              .on_click(() => openBeadDetail(r.bead_id))
              .child(r.bead_id),
          ),
        )
        .child(div().ml_auto().px(5).py(1).rounded(4).bg(t.raised).text_size(10).text_color(t.muted).child(displayMachine))
        .child(
          renderCopyBtn(t, view, `inbox-stalled-copy-${r.id}`, copyText, {
            tooltip: "Copy stall details and queued message text to clipboard",
          }),
        ),
    )
    .child(
      div()
        .text_size(11)
        .text_color(t.muted)
        .child(`Agent: ${r.agent || "worker"} | Run: ${r.id}${r.terminal ? " | Terminal: " + r.terminal : ""}`),
    )
    .when(Boolean(item.stallDetail), (el) =>
      el.child(
        renderCopyableErrorBanner(t, view, `inbox-stalled-detail-${r.id}`, item.stallDetail, {
          compact: true,
          copyId: `inbox-stalled-copy-err-${r.id}`,
          tooltip: "Copy stall error detail to clipboard",
        }),
      ),
    )
    .when(Boolean(firstPreview), (el) =>
      el.child(
        div()
          .id(`inbox-stalled-preview-${r.id}`)
          .text_size(11)
          .text_color(t.muted)
          .child(`Next queued: ${firstPreview}`),
      ),
    )
    .child(
      h_flex()
        .gap(6)
        .flex_wrap()
        .child(
          btn(t, `inbox-stalled-interrupt-${r.id}`, "Interrupt & deliver", {
            primary: true,
            disabled: !canInterrupt,
            px: 8,
            py: 4,
            textSize: 11,
            tooltip: "Send interrupt (Esc / harness stop) to this stalled terminal so queued messages can deliver",
            onClick: (_e, evCx) => triggerInterruptAndDeliver(view, evCx, state, item),
          }),
        )
        .child(
          btn(t, `inbox-stalled-switch-model-${r.id}`, "Switch model", {
            disabled: cardBusy || !canSwitchModel,
            px: 8,
            py: 4,
            textSize: 11,
            tooltip: "Open the agent model picker to switch this agent to another model",
            onClick: (_e, evCx) => openAgentModelPicker(view, evCx, state, item),
          }),
        )
        .child(
          btn(t, `inbox-stalled-dismiss-${r.id}`, "Dismiss", {
            disabled: cardBusy,
            px: 8,
            py: 4,
            textSize: 11,
            tooltip: "Dismiss this stalled-agent queued-messages alert",
            onClick: (_e, evCx) => triggerDismissStalledQueue(view, evCx, state, item),
          }),
        ),
    );
}
