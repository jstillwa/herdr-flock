// Blocked terminal prompt cards and key/reply dispatch for Inbox.

import { div } from "gpui-kit";
import { v_flex, h_flex, Input } from "gpui-base";
import { checking, run } from "herdr";
import { promptMatchesServer, settlePendingOverlay } from "../../client_optimistic.js";
import { runHc } from "../../client_transport.js";
import { btn, hasPendingOverlay, renderCopyBtn, runOptimistic } from "../ui.js";
import {
  focusAgentInRoom,
  isMachineOffline,
  getIdentityContext,
  isCanonicalTerminal,
  normalizeTerminalAddress,
} from "../helpers.js";
import { renderStructuredPromptCard } from "./prompt_structured.js";

function getPromptBusySet(ib) {
  if (!ib.promptBusyAddrs) ib.promptBusyAddrs = new Set();
  return ib.promptBusyAddrs;
}

export function resolvePromptTerminalKey(addrOrItem, state) {
  if (!addrOrItem) return "";
  const canonical = typeof addrOrItem === "object" ? String(addrOrItem.canonicalAddress || "").trim() : "";
  if (isCanonicalTerminal(canonical)) return canonical;
  const raw = typeof addrOrItem === "object" ? String(addrOrItem.address || "").trim() : String(addrOrItem).trim();
  if (!raw) return "";
  if (isCanonicalTerminal(raw)) return raw;
  const idCtx = getIdentityContext(state);
  if (idCtx) {
    const norm = normalizeTerminalAddress(raw, idCtx);
    if (norm.ok && isCanonicalTerminal(norm.canonical)) return norm.canonical;
  }
  return raw;
}

function getViewSnapshot(view) {
  return typeof view?.client?.snapshot === "function" ? view.client.snapshot() : null;
}

function isSamePromptTarget(ib, item, targetKey, state) {
  if (!ib.promptTargetAddr) return false;
  if (ib.promptTargetAddr === item?.address) return true;
  return Boolean(targetKey) && resolvePromptTerminalKey(ib.promptTargetAddr, state) === targetKey;
}

export function togglePromptReplyTarget(ib, item, state = null) {
  if (!ib.promptReplyDraftsByAddr) ib.promptReplyDraftsByAddr = {};
  const nextAddr = typeof item === "object" ? (item?.address || "") : String(item || "");
  const nextKey = resolvePromptTerminalKey(item, state);
  const prevAddr = ib.promptTargetAddr || "";
  const prevKey = prevAddr ? resolvePromptTerminalKey(prevAddr, state) : "";
  if (prevKey) {
    ib.promptReplyDraftsByAddr[prevKey] = ib.promptReplyText || "";
  }
  if (prevAddr && (prevAddr === nextAddr || (prevKey && prevKey === nextKey))) {
    ib.promptTargetAddr = "";
    ib.promptReplyText = "";
    if (ib.promptReplyInput && ib.promptReplyInput.value() !== "") {
      ib.promptReplyInput.set_value("");
    }
    return;
  }
  const nextDraft = (nextKey ? ib.promptReplyDraftsByAddr[nextKey] : "") || "";
  ib.promptTargetAddr = nextAddr;
  ib.promptReplyText = nextDraft;
  if (ib.promptReplyInput && ib.promptReplyInput.value() !== nextDraft) {
    ib.promptReplyInput.set_value(nextDraft);
  }
}

export function sendPromptKey(view, cx, item, key, labelText) {
  if (checking()) return;
  const ib = view.inbox;
  const busySet = getPromptBusySet(ib);
  const addr = item?.address;
  const snap = getViewSnapshot(view);
  const targetKey = resolvePromptTerminalKey(item, snap);
  if (!addr || !targetKey || busySet.has(targetKey) || hasPendingOverlay(view.client, "prompt", targetKey)) return;

  const origTurn = item.term?.turn ?? item.turn ?? null;
  const origRawMsg = item.prompt?.rawMsg || "";
  const prevAttentionKey = ib.selectedAttentionKey || "";

  runOptimistic(view, cx, {
    entityType: "prompt",
    entityId: targetKey,
    detachOnBgHost: true,
    matchesServer: (term) => promptMatchesServer(term, origTurn, origRawMsg),
    errorTarget: ib,
    errorKey: "promptError",
    statusKey: "promptStatus",
    onOptimisticApplied: () => {
      busySet.add(targetKey);
      if (
        prevAttentionKey === `prompt:${targetKey}` ||
        prevAttentionKey === `prompt:${addr}`
      ) {
        ib.selectedAttentionKey = "";
      }
    },
    mutate: async (sleepOpts) => {
      const res = await runHc(["keys", addr, String(key)], sleepOpts);
      if (!res || res.code !== 0) {
        throw new Error((res?.stderr || res?.stdout || `Failed to send key ${key}`).trim());
      }
      await view.client.logMessage({
        from_addr: "human",
        to_addr: addr,
        to_agent: item.agentSlug || "",
        project: item.project || "",
        kind: "note",
        mode: "steer",
        bead_id: item.beadId || "",
        run_id: item.run?.id || "",
        body: labelText,
        status: "delivered",
      }, sleepOpts).catch(() => null);
      return res;
    },
    onSuccess: async ({ registered, sleepOpts }) => {
      busySet.delete(targetKey);
      for (const { spec, token } of registered) {
        settlePendingOverlay(view.client, spec.entityType, spec.entityId, token, { ttlMs: 10000 });
      }
      ib.promptStatus = `Sent "${labelText}" to ${item.displayName || addr}`;
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh({ hubOnly: true });
      }
    },
    onRollback: (_err, errMsg) => {
      busySet.delete(targetKey);
      if (
        prevAttentionKey === `prompt:${targetKey}` ||
        prevAttentionKey === `prompt:${addr}`
      ) {
        ib.selectedAttentionKey = prevAttentionKey;
      }
      ib.promptError = errMsg;
    },
    notifyOnError: (errMsg) => ({
      title: `Failed to answer prompt (${item.displayName || addr})`,
      body: errMsg,
      level: "error",
    }),
  });
}

export function submitPromptCustomReply(view, cx, item) {
  if (checking()) return;
  const ib = view.inbox;
  const busySet = getPromptBusySet(ib);
  const snap = getViewSnapshot(view);
  const addr = item?.address;
  const targetKey = resolvePromptTerminalKey(item, snap);
  const rawText = (!ib.promptTargetAddr || isSamePromptTarget(ib, item, targetKey, snap))
    ? (ib.promptReplyText || ib.promptReplyInput?.value?.() || "")
    : (ib.promptReplyDraftsByAddr?.[targetKey] || "");
  const text = rawText.trim();
  if (!addr || !targetKey || !text || busySet.has(targetKey) || hasPendingOverlay(view.client, "prompt", targetKey)) return;

  if (!ib.promptReplyDraftsByAddr) ib.promptReplyDraftsByAddr = {};
  const prevTargetAddr = ib.promptTargetAddr || "";
  const prevReplyText = ib.promptReplyText || "";
  const prevHadDraft = Object.prototype.hasOwnProperty.call(ib.promptReplyDraftsByAddr, targetKey);
  const prevDraft = ib.promptReplyDraftsByAddr[targetKey] || "";
  const prevAttentionKey = ib.selectedAttentionKey || "";
  const origTurn = item.term?.turn ?? item.turn ?? null;
  const origRawMsg = item.prompt?.rawMsg || "";

  runOptimistic(view, cx, {
    entityType: "prompt",
    entityId: targetKey,
    detachOnBgHost: true,
    matchesServer: (term) => promptMatchesServer(term, origTurn, origRawMsg),
    errorTarget: ib,
    errorKey: "promptError",
    statusKey: "promptStatus",
    onOptimisticApplied: () => {
      busySet.add(targetKey);
      if ((ib.promptReplyDraftsByAddr[targetKey] || "").trim() === text) {
        delete ib.promptReplyDraftsByAddr[targetKey];
      }
      const latestSnap = getViewSnapshot(view);
      if (isSamePromptTarget(ib, item, targetKey, latestSnap)) {
        if ((ib.promptReplyText || "").trim() === text) {
          ib.promptReplyText = "";
          if (ib.promptReplyInput && ib.promptReplyInput.value() !== "") {
            ib.promptReplyInput.set_value("");
          }
          ib.promptTargetAddr = "";
        }
      } else if (!ib.promptTargetAddr && (ib.promptReplyText || "").trim() === text) {
        ib.promptReplyText = "";
        if (ib.promptReplyInput && ib.promptReplyInput.value() !== "") {
          ib.promptReplyInput.set_value("");
        }
      }
      if (
        prevAttentionKey === `prompt:${targetKey}` ||
        prevAttentionKey === `prompt:${addr}`
      ) {
        ib.selectedAttentionKey = "";
      }
    },
    mutate: async (sleepOpts) => {
      let res = { code: 1, stdout: "", stderr: "" };
      try {
        res = await runHc(["send", "--force", "--", addr, text], sleepOpts);
      } catch (e) {
        res = { code: 1, stdout: "", stderr: String(e?.message || e) };
      }
      const ok = Boolean(res && res.code === 0);
      const errMsg = ok ? "" : (res?.stderr || res?.stdout || "Failed to send reply").trim();
      await view.client.logMessage({
        from_addr: "human",
        to_addr: addr,
        to_agent: item.agentSlug || "",
        project: item.project || "",
        kind: "note",
        mode: "steer",
        bead_id: item.beadId || "",
        run_id: item.run?.id || "",
        body: text,
        status: ok ? "delivered" : "failed",
        last_error: errMsg,
      }, sleepOpts).catch(() => null);
      if (!ok) {
        throw new Error(errMsg);
      }
      return res;
    },
    onSuccess: async ({ registered, sleepOpts }) => {
      busySet.delete(targetKey);
      for (const { spec, token } of registered) {
        settlePendingOverlay(view.client, spec.entityType, spec.entityId, token, { ttlMs: 10000 });
      }
      ib.promptStatus = `Sent reply to ${item.displayName || addr}`;
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh({ hubOnly: true });
      }
    },
    onRollback: (_err, errMsg) => {
      busySet.delete(targetKey);
      if (prevHadDraft) ib.promptReplyDraftsByAddr[targetKey] = prevDraft;
      else ib.promptReplyDraftsByAddr[targetKey] = rawText;
      if (
        !ib.promptTargetAddr ||
        isSamePromptTarget(ib, item, targetKey, getViewSnapshot(view))
      ) {
        ib.promptTargetAddr = prevTargetAddr || addr;
        const restoreVal = prevTargetAddr ? (prevReplyText || rawText) : rawText;
        ib.promptReplyText = restoreVal;
        if (ib.promptReplyInput && ib.promptReplyInput.value() !== restoreVal) {
          ib.promptReplyInput.set_value(restoreVal);
        }
      }
      if (
        prevAttentionKey === `prompt:${targetKey}` ||
        prevAttentionKey === `prompt:${addr}`
      ) {
        ib.selectedAttentionKey = prevAttentionKey;
      }
      ib.promptError = errMsg;
    },
    notifyOnError: (errMsg) => ({
      title: `Failed to reply to ${item.displayName || addr}`,
      body: errMsg,
      level: "error",
    }),
  });
}

function renderPromptHeader(t, item, { badgeLabel, badgeColor, openBeadDetail, extraRight = null }) {
  return h_flex()
    .gap(6)
    .items_start()
    .child(
      h_flex()
        .flex_1()
        .min_w(0)
        .flex_wrap()
        .gap(6)
        .items_center()
        .child(
          div()
            .px(5)
            .py(1)
            .rounded(4)
            .bg(badgeColor + "22")
            .text_size(10)
            .font_semibold()
            .text_color(badgeColor)
            .child(badgeLabel),
        )
        .child(div().text_size(12).font_semibold().child(item.displayName || item.address))
        .child(
          div()
            .px(5)
            .py(1)
            .rounded(4)
            .bg(t.raised)
            .text_size(10)
            .text_color(t.muted)
            .child(item.machine || "local"),
        )
        .when(Boolean(item.project), (el) =>
          el.child(div().px(5).py(1).rounded(4).bg(t.done + "1C").text_size(10).text_color(t.done).child(item.project)),
        )
        .when(Boolean(item.beadId), (el) =>
          el.child(
            div()
              .id(`inbox-prompt-bead-${item.address}`)
              .px(5)
              .py(1)
              .rounded(4)
              .bg(t.raised)
              .border_1()
              .border_color(t.border)
              .text_size(10.5)
              .font_semibold()
              .text_color(t.accent)
              .tooltip(`Open bead ${item.beadId}`)
              .cursor_pointer()
              .on_mouse_down("left", (_e, evCx) => evCx?.stop_propagation?.())
              .on_click(() => openBeadDetail(item.beadId))
              .child(item.beadId),
          ),
        ),
    )
    .child(
      h_flex()
        .flex_none()
        .gap(6)
        .items_center()
        .child(div().text_size(10).text_color(t.dim).child(item.address))
        .when(Boolean(extraRight), (el) => el.child(extraRight)),
    );
}

function renderPromptReplyRow(view, t, item, isBusy, canInteract) {
  const ib = view.inbox;
  return h_flex()
    .gap(6)
    .items_center()
    .child(
      div()
        .id(`inbox-prompt-reply-wrap-${item.address}`)
        .flex_1()
        .min_w(0)
        .h(30)
        .px(8)
        .flex()
        .items_center()
        .rounded(6)
        .border_1()
        .border_color(ib.promptReplyFocused ? t.accent : t.input)
        .bg(t.background)
        .on_mouse_down("left", (_e, evCx) => {
          evCx?.stop_propagation?.();
          if (!ib.promptReplyFocused && ib.promptReplyInput) ib.promptReplyInput.focus();
        })
        .child(
          Input.new(ib.promptReplyInput)
            .flex_1()
            .min_w(0)
            .text_size(11.5)
            .text_color(t.foreground),
        ),
    )
    .child(
      btn(t, `inbox-prompt-${item.address}-reply-send`, isBusy ? "Sending..." : "Send", {
        primary: true,
        disabled: !canInteract || !(ib.promptReplyText || "").trim(),
        px: 8,
        py: 4,
        textSize: 11,
        tooltip: "Send custom reply directly to this terminal",
        onClick: (_e, evCx) => submitPromptCustomReply(view, evCx, item),
      }),
    );
}

function formatPromptCopyText(prompt) {
  const parts = [String(prompt?.promptText || "Waiting for input in terminal.").trim()].filter(Boolean);
  const options = Array.isArray(prompt?.options) ? prompt.options : [];
  if (options.length > 0) {
    const recIdx = typeof prompt?.recommendedIdx === "number" ? prompt.recommendedIdx : -1;
    parts.push(
      options
        .map((opt, idx) => {
          const text = String(opt);
          const suffix = idx === recIdx && !/\(recommended\)/i.test(text) ? " (Recommended)" : "";
          return `${idx + 1}. ${text}${suffix}`;
        })
        .join("\n"),
    );
  }
  return parts.join("\n");
}

function renderPromptOptionsBlock(view, t, item, options, recIdx, canInteract) {
  return v_flex()
    .gap(6)
    .child(
      h_flex()
        .flex_wrap()
        .gap(5)
        .children(
          options.map((opt, idx) => {
            const isRec = idx === recIdx;
            return div()
              .id(`inbox-prompt-${item.address}-opt-${idx}`)
              .px(8)
              .py(4)
              .rounded(6)
              .border_1()
              .border_color(isRec ? t.accent : t.border)
              .bg(isRec ? t.accent + "1E" : t.raised)
              .text_size(11)
              .font_medium()
              .text_color(isRec ? t.foreground : t.muted)
              .when(!canInteract, (b) => b.opacity(0.45))
              .when(canInteract, (b) =>
                b
                  .tooltip(`Send option ${idx + 1}: ${opt}`)
                  .cursor_pointer()
                  .hover((s) => s.bg(t.hover).text_color(t.foreground))
                  .on_mouse_down("left", (_e, evCx) => evCx?.stop_propagation?.())
                  .on_click((_e, evCx) =>
                    sendPromptKey(view, evCx, item, String(idx + 1), `Selected prompt option ${idx + 1}: ${opt}`),
                  ),
              )
              .child(`${idx + 1}. ${opt}`);
          }),
        ),
    )
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(
          btn(t, `inbox-prompt-${item.address}-enter`, "Submit / Enter", {
            disabled: !canInteract,
            px: 8,
            py: 4,
            textSize: 11,
            tooltip: "Send Enter key to submit the terminal prompt",
            onClick: (_e, evCx) => sendPromptKey(view, evCx, item, "enter", "Sent Enter to prompt"),
          }),
        )
        .child(
          btn(t, `inbox-prompt-${item.address}-esc`, "Cancel (Esc)", {
            disabled: !canInteract,
            px: 8,
            py: 4,
            textSize: 11,
            tooltip: "Send Escape key to cancel the terminal prompt",
            onClick: (_e, evCx) => sendPromptKey(view, evCx, item, "esc", "Sent Esc to prompt"),
          }),
        ),
    );
}

function renderSingleBlockedPromptCard(view, cx, t, connectedMachines, item, openBeadDetail) {
  const ib = view.inbox;
  const busySet = getPromptBusySet(ib);
  const snap = getViewSnapshot(view);
  if (item.oscStatus === "blocked" && typeof view.scheduleInspectPrompt === "function") {
    view.scheduleInspectPrompt(cx, item, false);
  }
  const prompt = item.prompt || { kind: "blocked", promptText: "", options: [], recommendedIdx: -1 };
  const options = Array.isArray(prompt.options) ? prompt.options : [];
  const recIdx = typeof prompt.recommendedIdx === "number" ? prompt.recommendedIdx : -1;
  const machineDown = isMachineOffline(item.machine, connectedMachines);
  const targetKey = resolvePromptTerminalKey(item, snap);
  const isBusy = busySet.has(targetKey);
  const canInteract = !isBusy && !machineDown;
  const isReplyOpen = isSamePromptTarget(ib, item, targetKey, snap);

  const detailEntry = ib.promptDetailsByAddr?.[item.address] || null;
  const structured = detailEntry?.data || null;
  const structuredQuestions = Array.isArray(structured?.questions) ? structured.questions : [];

  if (structuredQuestions.length > 0) {
    return renderStructuredPromptCard(view, t, item, {
      prompt,
      detailEntry,
      structured,
      structuredQuestions,
      isBusy,
      canInteract,
      isReplyOpen,
      openBeadDetail,
      renderHeader: renderPromptHeader,
      renderReplyRow: renderPromptReplyRow,
      sendPromptKey,
      toggleReplyTarget: togglePromptReplyTarget,
      targetKey,
    });
  }

  const badgeLabel = (item.oscStatus === "error" || prompt.kind === "error")
    ? "ERROR"
    : prompt.kind === "question"
      ? "QUESTION"
      : (prompt.kind === "permission" || prompt.kind === "approval")
        ? "PERMISSION"
        : "BLOCKED";
  const badgeColor = badgeLabel === "QUESTION"
    ? t.accent
    : badgeLabel === "PERMISSION"
      ? t.working
      : t.blocked;

  return v_flex()
    .id(`inbox-agent-blocked-${item.address}`)
    .flex_none()
    .p(10)
    .gap(7)
    .rounded(8)
    .border_1()
    .border_color(isReplyOpen ? t.accent : t.blocked + "65")
    .bg(t.surface)
    .child(
      renderPromptHeader(t, item, {
        badgeLabel,
        badgeColor,
        openBeadDetail,
        extraRight: renderCopyBtn(t, view, `inbox-prompt-copy-${item.address}`, formatPromptCopyText(prompt), {
          tooltip: "Copy prompt text and options to clipboard",
        }),
      }),
    )
    .child(div().text_size(12).text_color(t.foreground).child(prompt.promptText || "Waiting for input in terminal."))
    .when(Boolean(detailEntry?.loading) && item.oscStatus === "blocked", (el) =>
      el.child(div().text_size(10.5).text_color(t.dim).child("Loading full questions...")),
    )
    .when(options.length > 0, (el) => el.child(renderPromptOptionsBlock(view, t, item, options, recIdx, canInteract)))
    .when(options.length === 0, (el) =>
      el.child(
        h_flex()
          .gap(6)
          .items_center()
          .child(
            btn(t, `inbox-prompt-${item.address}-allow`, "Allow / Enter", {
              primary: true,
              disabled: !canInteract,
              px: 8,
              py: 4,
              textSize: 11,
              tooltip: "Send Enter to allow the requested tool action",
              onClick: (_e, evCx) => sendPromptKey(view, evCx, item, "enter", "Allowed prompt (Enter)"),
            }),
          )
          .child(
            btn(t, `inbox-prompt-${item.address}-deny`, "Deny / Esc", {
              disabled: !canInteract,
              px: 8,
              py: 4,
              textSize: 11,
              tooltip: "Send Escape to deny the requested tool action",
              onClick: (_e, evCx) => sendPromptKey(view, evCx, item, "esc", "Denied prompt (Esc)"),
            }),
          ),
      ),
    )
    .when(isReplyOpen, (el) => el.child(renderPromptReplyRow(view, t, item, isBusy, canInteract)))
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(
          btn(t, `inbox-blocked-room-${item.address}`, "Open Room", {
            primary: options.length > 0,
            px: 8,
            py: 4,
            textSize: 11,
            tooltip: "Focus this terminal in Room view",
            onClick: (_e, evCx) => focusAgentInRoom(item.address, evCx),
          }),
        )
        .child(
          btn(t, `inbox-blocked-peek-${item.address}`, "Peek", {
            px: 8,
            py: 4,
            textSize: 11,
            tooltip: "Peek at recent terminal output",
            onClick: () => run("terminal.peek", { terminal: item.address }),
          }),
        )
        .child(
          btn(
            t,
            isReplyOpen ? `inbox-prompt-${item.address}-reply-close` : `inbox-prompt-${item.address}-reply-toggle`,
            isReplyOpen ? "Hide reply" : "Reply...",
            {
              px: 8,
              py: 4,
              textSize: 11,
              tooltip: isReplyOpen ? "Hide custom reply input" : "Open custom reply input for this terminal",
              onClick: (_e, evCx) => {
                togglePromptReplyTarget(ib, item, snap);
                evCx.notify();
              },
            },
          ),
        ),
    );
}

export function renderBlockedPromptCards(view, cx, t, connectedMachines, blockedPrompts, openBeadDetail) {
  return blockedPrompts.map((item) =>
    renderSingleBlockedPromptCard(view, cx, t, connectedMachines, item, openBeadDetail),
  );
}
