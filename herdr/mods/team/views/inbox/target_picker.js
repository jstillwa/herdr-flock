// Searchable target picker and quick-composer controls for the Inbox view.

import { div } from "gpui-kit";
import { v_flex, h_flex, Input } from "gpui-base";
import { agents, checking, terminals, focused, machines } from "herdr";
import { btn, renderCopyableErrorBanner, runOptimisticSend } from "../ui.js";
import { renderDropdown } from "../dropdown.js";
import {
  collectAgentCards,
  sortAgentCards,
  isMachineOffline,
  getIdentityContext,
  normalizeTerminalAddress,
} from "../helpers.js";
import { resolvePromptTerminalKey } from "./prompt_card.js";

export function getLiveTargets(state, opts = {}) {
  const liveAgents = opts?.liveAgents ?? (agents() || []);
  const allTerms = opts?.allTerms ?? (terminals() || []);
  const idCtx = getIdentityContext(state);
  const rawCards = Array.isArray(opts?.cards)
    ? opts.cards
    : collectAgentCards(state, liveAgents, allTerms, opts?.focusedInfo ?? focused());
  const cards = sortAgentCards({}, rawCards);
  const out = [];
  const seen = new Set();
  for (const c of cards) {
    if (c?.address && !seen.has(c.address)) {
      seen.add(c.address);
      out.push({
        address: c.address,
        canonicalAddress: c.canonicalAddress || resolvePromptTerminalKey(c, state),
        label: `${c.displayName} (${c.address})`,
        machine: c.machine,
        oscStatus: c.oscStatus,
        beadId: c.beadId || "",
      });
    }
  }
  for (const term of allTerms) {
    if (term?.state === "live" && term?.address && !seen.has(term.address)) {
      seen.add(term.address);
      const norm = idCtx ? normalizeTerminalAddress(term.address, idCtx) : null;
      const machine = norm?.ok && norm.machine
        ? (norm.isLocal ? "local" : (idCtx.machineToAlias?.[norm.machine] || norm.machine))
        : (term.address.includes("/") ? term.address.split("/")[0] : "local");
      out.push({
        address: term.address,
        canonicalAddress: norm?.ok ? norm.canonical : resolvePromptTerminalKey(term.address, state),
        label: term.name ? `${term.name} (${term.address})` : term.address,
        machine,
        oscStatus: term.status || "idle",
        beadId: term.labels?.["team.bead"] || "",
      });
    }
  }
  return out;
}

function findLiveTarget(targets, rawTarget, state) {
  if (!rawTarget) return targets[0] || null;
  const wantedKey = resolvePromptTerminalKey(rawTarget, state);
  return (
    targets.find(
      (x) =>
        x.address === rawTarget ||
        (wantedKey && resolvePromptTerminalKey(x, state) === wantedKey),
    ) || null
  );
}

function selectInboxTarget(ib, nextTarget, state) {
  if (!nextTarget?.address) return;
  if (!ib.composerDraftsByAddr) ib.composerDraftsByAddr = {};
  if (!ib.sendingAddrs) ib.sendingAddrs = new Set();
  const prevKey = ib.target ? resolvePromptTerminalKey(ib.target, state) : "";
  if (prevKey) {
    if (ib.composerText) ib.composerDraftsByAddr[prevKey] = ib.composerText;
    else delete ib.composerDraftsByAddr[prevKey];
  }
  const nextAddr = nextTarget.address;
  const nextKey = resolvePromptTerminalKey(nextTarget, state);
  const nextDraft = (nextKey ? ib.composerDraftsByAddr[nextKey] : "") || "";
  ib.target = nextAddr;
  ib.composerText = nextDraft;
  ib.sending = Boolean(nextKey && ib.sendingAddrs.has(nextKey));
  ib.composerError = "";
  ib.composerStatus = "";
  if (ib.composerInput && ib.composerInput.value() !== nextDraft) {
    ib.composerInput.set_value(nextDraft);
  }
}

export function submitInboxComposer(view, cx, state) {
  const ib = view.inbox;
  if (checking()) return;
  if (!ib.sendingAddrs) ib.sendingAddrs = new Set();
  if (!ib.composerDraftsByAddr) ib.composerDraftsByAddr = {};
  const rawMsg = ib.composerText || "";
  const msg = rawMsg.trim();
  if (!msg) return;

  const targets = getLiveTargets(state);
  const selected = findLiveTarget(targets, ib.target, state);
  if (!selected) {
    ib.composerError = ib.target
      ? `Target ${ib.target} is no longer live -- select another target`
      : "No live target terminal available";
    cx.notify();
    return;
  }
  const targetAddr = selected.address;
  const targetKey = resolvePromptTerminalKey(selected, state);
  if (!ib.target) ib.target = targetAddr;
  if (ib.sendingAddrs.has(targetKey)) return;
  if (!state.hubOnline) {
    ib.composerError = "team-hub is offline -- wait for reconnect before sending";
    cx.notify();
    return;
  }
  if (isMachineOffline(selected.machine, machines())) {
    ib.composerError = `Machine ${selected.machine} is offline`;
    cx.notify();
    return;
  }

  const mode = ib.sendMode === "steer" ? "steer" : "send";
  const isStillOnTarget = () => {
    if (!ib.target) return false;
    if (ib.target === targetAddr) return true;
    return resolvePromptTerminalKey(ib.target, state) === targetKey;
  };
  const toAddr = selected.canonicalAddress || targetKey;

  const started = runOptimisticSend(view, cx, {
    toAddr,
    project: state?.selectedProject || "",
    kind: "request",
    mode,
    beadId: selected.beadId || "",
    body: msg,
    detachOnBgHost: true,
    onOptimisticApplied: () => {
      ib.sendingAddrs.add(targetKey);
      ib.sending = true;
      if ((ib.composerDraftsByAddr[targetKey] || "").trim() === msg) {
        delete ib.composerDraftsByAddr[targetKey];
      }
      if (isStillOnTarget() && (ib.composerText || "").trim() === msg) {
        ib.composerText = "";
        if (ib.composerInput && ib.composerInput.value() !== "") {
          ib.composerInput.set_value("");
        }
      }
      ib.composerError = "";
      ib.composerStatus = "";
    },
    mutate: async () => {
      const args = ["send", targetAddr, msg, "--mode", mode, "--kind", "request", "--from", "human", "--json"];
      if (selected.beadId) args.push("--bead", selected.beadId);
      const res = await view.client.runTeamCli(args);
      if (!res?.ok) {
        const errCode = res?.data?.error || "";
        const errText = (errCode === "busy" || /busy|status_mismatch/i.test(res?.error || ""))
          ? "Target busy/unread -- retry or switch to Steer"
          : (res?.error || "Send failed");
        const err = new Error(errText);
        err.data = res?.data;
        throw err;
      }
      return res;
    },
    onSuccess: async ({ result, sleepOpts }) => {
      ib.sendingAddrs.delete(targetKey);
      const activeKey = ib.target ? resolvePromptTerminalKey(ib.target, state) : "";
      ib.sending = Boolean(activeKey && ib.sendingAddrs.has(activeKey));
      const curDraft = (ib.composerDraftsByAddr[targetKey] || "").trim();
      if (!curDraft || curDraft === msg) {
        delete ib.composerDraftsByAddr[targetKey];
      }
      if (isStillOnTarget()) {
        ib.composerError = "";
        ib.composerStatus = result.data?.queued ? "Queued for delivery when idle" : "";
      }
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
    onRollback: (_err, errMsg) => {
      ib.sendingAddrs.delete(targetKey);
      const activeKey = ib.target ? resolvePromptTerminalKey(ib.target, state) : "";
      ib.sending = Boolean(activeKey && ib.sendingAddrs.has(activeKey));
      if (isStillOnTarget()) {
        if (!(ib.composerText || "").trim()) {
          ib.composerText = rawMsg;
          ib.composerDraftsByAddr[targetKey] = rawMsg;
          if (ib.composerInput && ib.composerInput.value() !== rawMsg) {
            ib.composerInput.set_value(rawMsg);
          }
        }
        ib.composerError = errMsg;
        ib.composerStatus = "";
      } else if (!(ib.composerDraftsByAddr[targetKey] || "").trim()) {
        ib.composerDraftsByAddr[targetKey] = rawMsg;
      }
    },
    notifyOnError: (errMsg) => (isStillOnTarget()
      ? null
      : { title: `Send failed (${selected.label || targetAddr})`, body: errMsg, level: "error" }),
  });
  if (!started) {
    ib.sendingAddrs.delete(targetKey);
    const activeKey = ib.target ? resolvePromptTerminalKey(ib.target, state) : "";
    ib.sending = Boolean(activeKey && ib.sendingAddrs.has(activeKey));
  }
}

export function renderInboxComposer(view, t, state, connectedMachines, opts = {}) {
  const ib = view.inbox;
  if (!ib.composerDraftsByAddr) ib.composerDraftsByAddr = {};
  if (!ib.sendingAddrs) ib.sendingAddrs = new Set();
  const targets = getLiveTargets(state, opts);
  if (!ib.target && targets.length > 0) {
    ib.target = targets[0].address;
  }
  const activeTarget = ib.target ? findLiveTarget(targets, ib.target, state) : null;
  const activeKey = activeTarget
    ? resolvePromptTerminalKey(activeTarget, state)
    : (ib.target ? resolvePromptTerminalKey(ib.target, state) : "");
  const missingTarget = Boolean(ib.target) && !activeTarget;
  if (activeKey) {
    ib.composerDraftsByAddr[activeKey] = ib.composerText || "";
  }
  const targetMachineDown = activeTarget ? isMachineOffline(activeTarget.machine, connectedMachines) : false;
  const isSending = Boolean(activeTarget && activeKey && ib.sendingAddrs.has(activeKey));
  ib.sending = isSending;
  const canSendMsg = Boolean(activeTarget) && state.hubOnline && !targetMachineDown &&
    !isSending && Boolean((ib.composerText || "").trim());
  const targetLabel = activeTarget
    ? activeTarget.label
    : missingTarget
      ? (targets.length > 0 ? `${ib.target} (offline -- select target)` : `${ib.target} (offline)`)
      : "No live terminals";

  const modePill = (id, mode, label) => {
    const active = (ib.sendMode || "send") === mode;
    return div()
      .id(id).px(8).py(3).rounded(5).text_size(11).font_medium()
      .tooltip(mode === "steer" ? "Inject steering message immediately into the active turn" : "Send message when agent is idle (queues FIFO if busy)")
      .cursor_pointer()
      .when(active, (el) => el.bg(t.selected).text_color(t.foreground))
      .when(!active, (el) => el.text_color(t.muted).hover((s) => s.text_color(t.foreground)))
      .on_click((_e, evCx) => {
        ib.sendMode = mode;
        if (mode === "steer" && ib.composerError && ib.composerError.includes("Steer")) {
          ib.composerError = "";
        }
        evCx.notify();
      })
      .child(label);
  };

  return v_flex()
    .id("inbox-composer-box")
    .flex_none().p(10).gap(6).border_t(1).border_color(t.border)
    .when(Boolean(ib.composerError), (el) =>
      el.child(
        renderCopyableErrorBanner(t, view, "inbox-composer-error", ib.composerError, {
          copyId: "inbox-composer-error-copy",
          tooltip: "Copy composer error message to clipboard",
        }),
      ),
    )
    .when(Boolean(ib.composerStatus), (el) =>
      el.child(
        h_flex().id("inbox-composer-status").p(6).gap(6).items_center().rounded(6).bg(t.done + "18").border_1().border_color(t.done + "50")
          .child(div().flex_1().min_w(0).truncate().text_size(11).text_color(t.done).child(ib.composerStatus)),
      ),
    )
    .child(
      h_flex().gap(6).items_center()
        .child(
          renderDropdown(t, {
            id: "inbox-target-dropdown",
            open: Boolean(ib.targetMenuOpen),
            onOpenChange: (next, evCx) => {
              ib.targetMenuOpen = Boolean(next);
              evCx.notify();
            },
            triggerPrefix: "To:",
            triggerLabel: targetLabel,
            triggerBadge: missingTarget ? "offline" : "",
            compact: true,
            width: 320,
            disabled: targets.length === 0,
            searchState: ib.targetSearchState,
            searchInput: ib.targetSearchInput,
            searchValue: ib.targetSearchText,
            emptyText: "No matching live terminals.",
            tooltip: targets.length > 0
              ? (missingTarget ? "Selected target is no longer live; choose a live target" : "Search and select target terminal")
              : "No live terminals",
            sections: ib.targetMenuOpen
              ? [
                  {
                    heading: "LIVE TERMINALS",
                    items: targets.map((tgt) => ({
                      value: tgt.address,
                      label: tgt.label,
                      sublabel: [tgt.machine, tgt.beadId].filter(Boolean).join(" | "),
                      badge: tgt.oscStatus || "",
                      tooltip: `Select target ${tgt.label}`,
                      active: Boolean(activeTarget && activeTarget.address === tgt.address),
                      onSelect: () => selectInboxTarget(ib, tgt, state),
                    })),
                  },
                ]
              : [],
          }),
        )
        .child(div().flex_1())
        .child(
          h_flex().p(2).gap(2).rounded(6).bg(t.background).border_1().border_color(t.border)
            .child(modePill("inbox-mode-send", "send", "Send"))
            .child(modePill("inbox-mode-steer", "steer", "Steer")),
        ),
    )
    .child(
      h_flex().gap(6).items_center()
        .child(
          div()
            .id("inbox-composer-input-wrap")
            .flex_1().min_w(0).h(30).px(8).flex().items_center().rounded(7).border_1()
            .border_color(ib.composerFocused ? t.accent : t.input).bg(t.background)
            .child(Input.new(ib.composerInput).flex_1().min_w(0).text_size(12).text_color(t.foreground)),
        )
        .child(
          btn(t, "inbox-composer-send", isSending ? "Sending..." : ((ib.sendMode || "send") === "steer" ? "Steer" : "Send"), {
            primary: true,
            disabled: !canSendMsg,
            loading: isSending,
            px: 8,
            py: 4,
            textSize: 11,
            tooltip: (ib.sendMode || "send") === "steer"
              ? "Inject steering message immediately into the active turn"
              : "Send message to selected terminal (queues FIFO if busy)",
            onClick: (_e, evCx) => submitInboxComposer(view, evCx, state),
          }),
        ),
    );
}
