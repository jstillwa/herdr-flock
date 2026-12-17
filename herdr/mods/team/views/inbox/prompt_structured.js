// Structured multi-question terminal prompt card for Inbox.

import { div } from "gpui-kit";
import { v_flex, h_flex, Input } from "gpui-base";
import { checking, run } from "herdr";
import { promptMatchesServer, settlePendingOverlay } from "../../client_optimistic.js";
import { btn, hasPendingOverlay, renderCopyBtn, runOptimistic } from "../ui.js";
import { focusAgentInRoom } from "../helpers.js";

function buildAnswersPayload(structuredQuestions, addrSelections) {
  const answersPayload = [];
  for (let qi = 0; qi < structuredQuestions.length; qi += 1) {
    const sq = structuredQuestions[qi];
    const sel = addrSelections[qi];
    if (!sel) continue;
    const customTrimmed = sel.useCustom ? String(sel.customText || "").trim() : "";
    if (sq?.multiSelect) {
      const indices = Array.isArray(sel.optionIndices)
        ? [...sel.optionIndices].sort((a, b) => a - b)
        : [];
      if (indices.length > 0 || customTrimmed) {
        const entry = { index: qi };
        if (indices.length > 0) entry.option_indices = indices;
        if (customTrimmed) entry.custom_text = customTrimmed;
        answersPayload.push(entry);
      }
    } else if (customTrimmed) {
      answersPayload.push({ index: qi, custom_text: customTrimmed });
    } else if (Number.isInteger(sel.optionIndex)) {
      answersPayload.push({ index: qi, option_index: sel.optionIndex });
    }
  }
  return answersPayload;
}

function renderStructuredCustomRow(ib, t, item, sq, qi, sqOpts, qSel, qKey, isEditingCustom, isCustomActive, savedCustomText, canInteract) {
  return v_flex()
    .id(`inbox-prompt-custom-row-${item.address}-${qi}`)
    .px(8)
    .py(5)
    .gap(4)
    .rounded(6)
    .border_1()
    .border_color(isCustomActive ? t.accent : t.border)
    .bg(isCustomActive ? t.selected : t.raised)
    .when(!canInteract, (b) => b.opacity(0.45))
    .when(canInteract, (b) =>
      b
        .tooltip("Enter a custom answer")
        .cursor_pointer()
        .when(!isCustomActive, (oEl) => oEl.hover((s) => s.bg(t.hover)))
        .on_mouse_down("left", (_e, evCx) => evCx?.stop_propagation?.())
        .on_click((_e, evCx) => {
          evCx?.stop_propagation?.();
          if (!ib.promptSelectionsByAddr) ib.promptSelectionsByAddr = {};
          if (!ib.promptSelectionsByAddr[item.address]) ib.promptSelectionsByAddr[item.address] = {};
          const byQ = ib.promptSelectionsByAddr[item.address];
          const prev = byQ[qi] || {};
          const nextSel = { ...prev, useCustom: true, customText: prev.customText || "" };
          if (!sq.multiSelect) delete nextSel.optionIndex;
          byQ[qi] = nextSel;
          ib.multiCustomKey = qKey;
          if (ib.multiCustomInput) {
            ib.multiCustomInput.set_value(nextSel.customText);
            ib.multiCustomInput.focus();
          }
          evCx.notify();
        }),
    )
    .child(
      div()
        .text_size(11)
        .font_medium()
        .text_color(isCustomActive ? t.foreground : t.muted)
        .child(
          `${sq.multiSelect ? (isCustomActive ? "\u2612 " : "\u2610 ") : ""}${sq.custom_selector || (sqOpts.length + 1)}. Type something...`,
        ),
    )
    .when(isEditingCustom && Boolean(ib.multiCustomInput), (el) =>
      el.child(
        div()
          .id(`inbox-prompt-custom-input-wrap-${item.address}-${qi}`)
          .w_full()
          .min_w(0)
          .h(28)
          .px(8)
          .flex()
          .items_center()
          .rounded(5)
          .border_1()
          .border_color(ib.multiCustomFocused ? t.accent : t.input)
          .bg(t.background)
          .on_mouse_down("left", (_e, evCx) => {
            evCx?.stop_propagation?.();
            if (!ib.multiCustomFocused && ib.multiCustomInput) ib.multiCustomInput.focus();
          })
          .child(
            Input.new(ib.multiCustomInput)
              .flex_1()
              .min_w(0)
              .text_size(11)
              .text_color(t.foreground),
          ),
      ),
    )
    .when(!isEditingCustom && Boolean(qSel?.useCustom) && Boolean(savedCustomText), (el) =>
      el.child(
        div()
          .id(`inbox-prompt-custom-saved-${item.address}-${qi}`)
          .text_size(10.5)
          .text_color(t.accent)
          .child(`Custom: ${savedCustomText}`),
      ),
    );
}

function renderStructuredQuestionBox(view, t, item, sq, qi, addrSelections, structured, canInteract) {
  const ib = view.inbox;
  const sqOpts = Array.isArray(sq.options) ? sq.options : [];
  const isAnswered = Boolean(structured?.answered?.[qi]);
  const isCurrent = !isAnswered && structured?.current_tab === qi;
  const qSel = addrSelections[qi] || null;
  const qKey = `${item.address}|${qi}`;
  const isEditingCustom = ib.multiCustomKey === qKey;
  const isCustomActive = Boolean(qSel?.useCustom) || isEditingCustom;
  const savedCustomText = String(qSel?.customText || "").trim();
  const selectedSet = new Set(
    sq.multiSelect && Array.isArray(qSel?.optionIndices) ? qSel.optionIndices : [],
  );

  return v_flex()
    .id(`inbox-prompt-${item.address}-q-${qi}`)
    .p(8)
    .gap(6)
    .rounded(7)
    .border_1()
    .border_color(isCurrent ? t.accent + "70" : t.border)
    .bg(t.background)
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(
          div()
            .px(6)
            .py(1)
            .rounded(4)
            .bg(t.raised)
            .border_1()
            .border_color(t.border)
            .text_size(10)
            .font_semibold()
            .text_color(t.foreground)
            .child(sq.header || `Q${qi + 1}`),
        )
        .when(isAnswered, (el) =>
          el.child(div().px(5).py(1).rounded(4).bg(t.done + "22").text_size(10).font_semibold().text_color(t.done).child("Answered")),
        )
        .when(!isAnswered && isCurrent, (el) =>
          el.child(div().px(5).py(1).rounded(4).bg(t.accent + "22").text_size(10).font_semibold().text_color(t.accent).child("Current")),
        )
        .when(Boolean(sq.multiSelect), (el) =>
          el.child(div().text_size(10).text_color(t.dim).child("multi-select")),
        ),
    )
    .child(div().text_size(11.5).text_color(t.foreground).child(sq.question || ""))
    .child(
      v_flex()
        .gap(4)
        .children(
          sqOpts.map((opt, oi) => {
            const optLabel = String(opt?.label || `Option ${oi + 1}`);
            const optDesc = String(opt?.description || "").trim();
            const isSelected = sq.multiSelect
              ? selectedSet.has(oi)
              : (!qSel?.useCustom && qSel?.optionIndex === oi);
            const prefix = sq.multiSelect ? (isSelected ? "\u2612 " : "\u2610 ") : "";
            return v_flex()
              .id(`inbox-prompt-${item.address}-q-${qi}-opt-${oi}`)
              .px(8)
              .py(5)
              .gap(2)
              .rounded(6)
              .border_1()
              .border_color(isSelected ? t.accent : t.border)
              .bg(isSelected ? t.selected : t.raised)
              .when(!canInteract, (b) => b.opacity(0.45))
              .when(canInteract, (b) =>
                b
                  .tooltip(`Select option ${oi + 1}: ${optLabel}`)
                  .cursor_pointer()
                  .when(!isSelected, (oEl) => oEl.hover((s) => s.bg(t.hover)))
                  .on_mouse_down("left", (_e, evCx) => evCx?.stop_propagation?.())
                  .on_click((_e, evCx) => {
                    evCx?.stop_propagation?.();
                    if (!ib.promptSelectionsByAddr) ib.promptSelectionsByAddr = {};
                    if (!ib.promptSelectionsByAddr[item.address]) ib.promptSelectionsByAddr[item.address] = {};
                    const byQ = ib.promptSelectionsByAddr[item.address];
                    if (sq.multiSelect) {
                      const next = new Set(selectedSet);
                      if (next.has(oi)) next.delete(oi);
                      else next.add(oi);
                      const sorted = Array.from(next).sort((a, b) => a - b);
                      if (sorted.length > 0 || qSel?.useCustom) byQ[qi] = { ...(qSel || {}), optionIndices: sorted };
                      else delete byQ[qi];
                    } else {
                      byQ[qi] = qSel?.optionIndex === oi && !qSel?.useCustom
                        ? { useCustom: false, customText: qSel?.customText || "" }
                        : { optionIndex: oi, useCustom: false, customText: qSel?.customText || "" };
                      if (ib.multiCustomKey === qKey) ib.multiCustomKey = "";
                    }
                    evCx.notify();
                  }),
              )
              .child(
                div()
                  .text_size(11)
                  .font_medium()
                  .text_color(isSelected ? t.foreground : t.muted)
                  .child(`${prefix}${opt?.selector || (oi + 1)}. ${optLabel}`),
              )
              .when(Boolean(optDesc), (dEl) =>
                dEl.child(div().text_size(10).text_color(t.dim).child(optDesc)),
              );
          }),
        )
        .child(
          renderStructuredCustomRow(
            ib, t, item, sq, qi, sqOpts, qSel, qKey, isEditingCustom, isCustomActive, savedCustomText, canInteract,
          ),
        ),
    );
}

function submitStructuredPromptAnswers(view, evCx, item, structured, answersPayload, busyKey) {
  const ib = view.inbox;
  if (!ib.promptBusyAddrs) ib.promptBusyAddrs = new Set();
  const targetAddr = item.address;
  const targetName = item.displayName || targetAddr;
  if (
    checking() ||
    ib.promptBusyAddrs.has(busyKey) ||
    hasPendingOverlay(view.client, "prompt", busyKey) ||
    answersPayload.length === 0
  ) {
    return;
  }
  const payloadCopy = answersPayload.map((a) => ({ ...a }));
  const prevSelections = ib.promptSelectionsByAddr?.[targetAddr]
    ? JSON.parse(JSON.stringify(ib.promptSelectionsByAddr[targetAddr]))
    : null;
  const prevDetails = ib.promptDetailsByAddr?.[targetAddr] || null;
  const prevCustomKey = String(ib.multiCustomKey || "");
  const prevCustomVal = ib.multiCustomInput ? ib.multiCustomInput.value() : "";
  const prevAttentionKey = ib.selectedAttentionKey || "";
  const origTurn = item.term?.turn ?? item.turn ?? null;
  const origRawMsg = item.prompt?.rawMsg || "";

  runOptimistic(view, evCx, {
    entityType: "prompt",
    entityId: busyKey,
    detachOnBgHost: true,
    matchesServer: (term) => promptMatchesServer(term, origTurn, origRawMsg),
    errorTarget: ib,
    errorKey: "promptError",
    statusKey: "promptStatus",
    onOptimisticApplied: () => {
      ib.promptBusyAddrs.add(busyKey);
      if (ib.promptSelectionsByAddr) delete ib.promptSelectionsByAddr[targetAddr];
      if (String(ib.multiCustomKey || "").startsWith(`${targetAddr}|`)) {
        ib.multiCustomKey = "";
        if (ib.multiCustomInput && ib.multiCustomInput.value() !== "") {
          ib.multiCustomInput.set_value("");
        }
      }
      if (
        prevAttentionKey === `prompt:${busyKey}` ||
        prevAttentionKey === `prompt:${targetAddr}`
      ) {
        ib.selectedAttentionKey = "";
      }
    },
    mutate: async () => {
      const submitOpts = { beadId: item.beadId || "", project: item.project || "" };
      if (structured?.prompt_id) submitOpts.promptId = structured.prompt_id;
      const res = await view.client.submitTerminalPromptAnswers(
        targetAddr,
        payloadCopy,
        submitOpts,
      );
      if (!res || !res.ok) {
        throw new Error(res?.error || "Failed to submit answers");
      }
      return res;
    },
    onSuccess: async ({ result, registered, sleepOpts }) => {
      ib.promptBusyAddrs.delete(busyKey);
      for (const { spec, token } of registered) {
        settlePendingOverlay(view.client, spec.entityType, spec.entityId, token, { ttlMs: 10000 });
      }
      if (ib.promptDetailsByAddr) delete ib.promptDetailsByAddr[targetAddr];
      ib.promptStatus = result.data?.summary
        ? `Submitted answers to ${targetName}: ${result.data.summary}`
        : `Submitted ${payloadCopy.length} answer(s) to ${targetName}`;
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh({ hubOnly: true });
      }
    },
    onRollback: (_err, errMsg) => {
      ib.promptBusyAddrs.delete(busyKey);
      if (!ib.promptSelectionsByAddr) ib.promptSelectionsByAddr = {};
      if (prevSelections) ib.promptSelectionsByAddr[targetAddr] = prevSelections;
      if (prevDetails) {
        if (!ib.promptDetailsByAddr) ib.promptDetailsByAddr = {};
        ib.promptDetailsByAddr[targetAddr] = prevDetails;
      }
      if (prevCustomKey.startsWith(`${targetAddr}|`) && !ib.multiCustomKey) {
        ib.multiCustomKey = prevCustomKey;
        if (ib.multiCustomInput && ib.multiCustomInput.value() !== prevCustomVal) {
          ib.multiCustomInput.set_value(prevCustomVal);
        }
      }
      if (
        prevAttentionKey === `prompt:${busyKey}` ||
        prevAttentionKey === `prompt:${targetAddr}`
      ) {
        ib.selectedAttentionKey = prevAttentionKey;
      }
      ib.promptError = errMsg;
    },
    notifyOnError: (errMsg) => ({
      title: `Failed to submit answers to ${targetName}`,
      body: errMsg,
      level: "error",
    }),
  });
}

function formatStructuredPromptCopyText(structuredQuestions) {
  return (structuredQuestions || [])
    .map((sq, qi) => {
      const hdr = sq?.header ? `[${sq.header}] ` : `Q${qi + 1}: `;
      const qLine = `${hdr}${sq?.question || ""}`.trim();
      const opts = Array.isArray(sq?.options) ? sq.options : [];
      const optLines = opts.map(
        (opt, oi) => `  ${opt?.selector || (oi + 1)}. ${opt?.label || ""}${opt?.description ? ` - ${opt.description}` : ""}`.trimEnd(),
      );
      return [qLine, ...optLines].filter(Boolean).join("\n");
    })
    .filter(Boolean)
    .join("\n\n");
}

function renderStructuredHeaderRight(view, t, item, detailEntry, structuredQuestions) {
  return h_flex()
    .gap(5)
    .items_center()
    .child(
      renderCopyBtn(t, view, `inbox-prompt-copy-${item.address}`, formatStructuredPromptCopyText(structuredQuestions), {
        tooltip: "Copy prompt questions and options to clipboard",
      }),
    )
    .child(
      btn(
        t,
        `inbox-prompt-${item.address}-refresh`,
        detailEntry?.loading ? "..." : "Refresh",
        {
          disabled: Boolean(detailEntry?.loading),
          px: 8,
          py: 4,
          textSize: 11,
          tooltip: "Re-inspect terminal for updated prompt questions",
          onClick: (_e, evCx) => {
            if (typeof view.scheduleInspectPrompt === "function") {
              view.scheduleInspectPrompt(evCx, item, true);
              evCx.notify();
            }
          },
        },
      ),
    );
}

export function renderStructuredPromptCard(view, t, item, {
  prompt,
  detailEntry,
  structured,
  structuredQuestions,
  isBusy,
  canInteract,
  isReplyOpen,
  openBeadDetail,
  renderHeader,
  renderReplyRow,
  sendPromptKey,
  toggleReplyTarget,
  targetKey = "",
}) {
  const ib = view.inbox;
  const busyKey = targetKey || item.address;
  const snap = typeof view.client?.snapshot === "function" ? view.client.snapshot() : null;
  const addrSelections = ib.promptSelectionsByAddr?.[item.address] || {};
  const answersPayload = buildAnswersPayload(structuredQuestions, addrSelections);
  const multiBadgeLabel = prompt.kind === "question" || structuredQuestions.length > 1
    ? `QUESTION (${structuredQuestions.length})`
    : "PROMPT";

  return v_flex()
    .id(`inbox-agent-blocked-${item.address}`)
    .flex_none()
    .p(10)
    .gap(8)
    .rounded(8)
    .border_1()
    .border_color(isReplyOpen ? t.accent : t.accent + "75")
    .bg(t.surface)
    .child(
      renderHeader(t, item, {
        badgeLabel: multiBadgeLabel,
        badgeColor: t.accent,
        openBeadDetail,
        extraRight: renderStructuredHeaderRight(view, t, item, detailEntry, structuredQuestions),
      }),
    )
    .children(
      structuredQuestions.map((sq, qi) =>
        renderStructuredQuestionBox(view, t, item, sq, qi, addrSelections, structured, canInteract),
      ),
    )
    .when(isReplyOpen, (el) => el.child(renderReplyRow(view, t, item, isBusy, canInteract)))
    .child(
      h_flex()
        .flex_wrap()
        .gap(6)
        .items_center()
        .child(
          btn(
            t,
            `inbox-prompt-${item.address}-submit-answers`,
            isBusy ? "Submitting..." : `Submit answers (${answersPayload.length}/${structuredQuestions.length})`,
            {
              primary: true,
              disabled: !canInteract || answersPayload.length === 0,
              px: 8,
              py: 4,
              textSize: 11,
              tooltip: "Submit all selected answers to the terminal prompt",
              onClick: (_e, evCx) =>
                submitStructuredPromptAnswers(view, evCx, item, structured, answersPayload, busyKey),
            },
          ),
        )
        .child(
          btn(t, `inbox-prompt-${item.address}-enter`, "Submit / Enter", {
            disabled: !canInteract,
            px: 8,
            py: 4,
            textSize: 11,
            tooltip: "Send Enter key to submit the prompt",
            onClick: (_e, evCx) => sendPromptKey(view, evCx, item, "enter", "Sent Enter to prompt"),
          }),
        )
        .child(
          btn(t, `inbox-prompt-${item.address}-esc`, "Cancel (Esc)", {
            disabled: !canInteract,
            px: 8,
            py: 4,
            textSize: 11,
            tooltip: "Send Escape key to cancel the prompt",
            onClick: (_e, evCx) => sendPromptKey(view, evCx, item, "esc", "Sent Esc to prompt"),
          }),
        )
        .child(
          btn(t, `inbox-blocked-room-${item.address}`, "Open Room", {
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
                if (typeof toggleReplyTarget === "function") toggleReplyTarget(ib, item, snap);
                else ib.promptTargetAddr = isReplyOpen ? "" : item.address;
                evCx.notify();
              },
            },
          ),
        ),
    );
}
