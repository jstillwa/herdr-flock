// Ask Me structured questions section and answer submission for Inbox.

import { div } from "gpui-kit";
import { v_flex, h_flex, Input } from "gpui-base";
import { checking, run } from "herdr";
import { clearPendingOverlay, commitOverlayInState } from "../../client_optimistic.js";
import { beadProjectSlug, hasNeedsHumanLabel } from "../helpers/beads.js";
import { focusAgentInRoom, getIdentityContext, truncateText } from "../helpers.js";
import { resolveQuestionTerminalContext } from "./attention_evidence.js";
import { btn, bumpDataVersion, hasPendingOverlay, renderCopyBtn, runOptimistic } from "../ui.js";

function getAskBusySet(ib) {
  if (!ib.askBusyQids) ib.askBusyQids = new Set();
  return ib.askBusyQids;
}

export function selectQuestionOption(ib, q, idx) {
  if (!ib || !q?.id) return;
  selectQuestion(ib, q.id);
  const chosenSet = ib.chosenByQid[q.id] || new Set();
  const nextSet = new Set(q.multi ? chosenSet : []);
  if (chosenSet.has(idx) && q.multi) nextSet.delete(idx);
  else if (chosenSet.has(idx) && !q.multi) nextSet.clear();
  else nextSet.add(idx);
  ib.chosenByQid[q.id] = nextSet;
}

export function selectQuestion(ib, nextQid) {
  if (!ib.replyDraftsByQid) ib.replyDraftsByQid = {};
  const prevQid = ib.selectedQid || "";
  if (prevQid && prevQid !== nextQid) {
    ib.replyDraftsByQid[prevQid] = ib.replyText || "";
  }
  const nextDraft = nextQid ? (ib.replyDraftsByQid[nextQid] || "") : "";
  ib.selectedQid = nextQid || "";
  ib.replyText = nextDraft;
  if (ib.replyInput && ib.replyInput.value() !== nextDraft) {
    ib.replyInput.set_value(nextDraft);
  }
}

function buildAnswerEntities(view, q, answerText, chosenIndices) {
  const hasBead = Boolean(q.bead_id && (view.client?.state?.beads || []).some((b) => b?.id === q.bead_id));
  const entities = [
    {
      entityType: "question",
      entityId: q.id,
      apply: (srv) => (srv
        ? {
            ...srv,
            status: "answered",
            answer: answerText,
            chosen: chosenIndices,
            answer_source: "hub",
          }
        : srv),
      matchesServer: (srv) => Boolean(!srv || (srv.status !== "pending" && srv.status !== "open")),
    },
  ];
  if (hasBead) {
    entities.push({
      entityType: "bead",
      entityId: q.bead_id,
      apply: (b) => (b
        ? {
            ...b,
            labels: (Array.isArray(b.labels) ? b.labels : []).filter(
              (lbl) => lbl !== "stage:needs-human" && lbl !== "needs-human",
            ),
          }
        : b),
      matchesServer: (b) => Boolean(!b || !hasNeedsHumanLabel(b.labels)),
      applyState: (draft, clonedMeta) => {
        if (
          Array.isArray(draft.assignments) &&
          draft.assignments.some((a) => a?.bead_id === q.bead_id && a.column === "Needs You")
        ) {
          if (!clonedMeta || !clonedMeta.assignments) {
            draft.assignments = draft.assignments.map((a) => ({ ...a }));
            if (clonedMeta) clonedMeta.assignments = true;
          }
          const hasActiveRun = Array.isArray(draft.runs) && draft.runs.some(
            (r) => r?.bead_id === q.bead_id && (r.status === "starting" || r.status === "running"),
          );
          for (const a of draft.assignments) {
            if (a?.bead_id === q.bead_id && a.column === "Needs You") {
              a.column = hasActiveRun ? "In Progress" : "Ready";
            }
          }
        }
      },
    });
  }
  return entities;
}

function scheduleAnswerBdFallback(view, q, answerText, sleepOpts) {
  if (!q.bead_id || !view.client.state?.bdOnline) return;
  const bdTasks = [];
  if (typeof view.client.addBeadComment === "function") {
    bdTasks.push(
      view.client.addBeadComment(q.bead_id, `[Answer ${q.id}] ${answerText}`, "human", sleepOpts),
    );
  }
  if (typeof view.client.updateBead === "function") {
    bdTasks.push(
      view.client.updateBead(
        q.bead_id,
        { remove_labels: ["stage:needs-human", "needs-human"] },
        sleepOpts,
      ),
    );
  }
  if (bdTasks.length > 0) {
    void Promise.allSettled(bdTasks).then(() => {
      bumpDataVersion();
      view.refreshBeadAfterMutation?.(q.bead_id);
    });
  }
}

export function submitQuestionAnswer(view, cx, q) {
  const ib = view.inbox;
  const busySet = getAskBusySet(ib);
  if (checking() || !q?.id || busySet.has(q.id) || hasPendingOverlay(view.client, "question", q.id)) return;
  if (!ib.replyDraftsByQid) ib.replyDraftsByQid = {};
  const chosenSet = ib.chosenByQid[q.id] || new Set();
  const chosenIndices = Array.from(chosenSet).sort((a, b) => a - b);
  const options = Array.isArray(q.options) ? q.options : [];
  const chosenLabels = chosenIndices.map((idx) => options[idx]).filter((v) => v !== undefined);
  const rawDraft = ib.selectedQid === q.id ? (ib.replyText || "") : (ib.replyDraftsByQid[q.id] || "");
  const typed = rawDraft.trim();
  const answerText = typed || chosenLabels.join(", ");
  if (!answerText) {
    ib.askError = "Pick an option or enter a custom reply before submitting.";
    bumpDataVersion();
    cx.notify();
    return;
  }

  const prevChosen = new Set(chosenSet);
  const prevHadDraft = Object.prototype.hasOwnProperty.call(ib.replyDraftsByQid, q.id);
  const prevDraft = ib.replyDraftsByQid[q.id] || "";
  const prevSelectedQid = ib.selectedQid || "";
  const prevReplyText = ib.replyText || "";
  const prevAttentionKey = ib.selectedAttentionKey || "";
  const entities = buildAnswerEntities(view, q, answerText, chosenIndices);

  runOptimistic(view, cx, {
    entities,
    detachOnBgHost: true,
    errorTarget: ib,
    errorKey: "askError",
    statusKey: "askStatus",
    onOptimisticApplied: () => {
      busySet.add(q.id);
      delete ib.chosenByQid[q.id];
      if ((ib.replyDraftsByQid[q.id] || "").trim() === typed) {
        delete ib.replyDraftsByQid[q.id];
      }
      if (ib.selectedQid === q.id && (ib.replyText || "").trim() === typed) {
        ib.replyText = "";
        if (ib.replyInput && ib.replyInput.value() !== "") {
          ib.replyInput.set_value("");
        }
        ib.selectedQid = "";
      }
      if (ib.selectedAttentionKey === `question:${q.id}`) {
        ib.selectedAttentionKey = "";
      }
    },
    mutate: async (sleepOpts) => {
      return view.client.answerQuestion(
        q.id,
        {
          answer: answerText,
          chosen: chosenIndices,
          answer_source: "hub",
          sync_bd: true,
          deliver: true,
        },
        sleepOpts,
      );
    },
    onSuccess: async ({ result, registered, sleepOpts }) => {
      busySet.delete(q.id);
      for (const { spec, token } of registered) {
        commitOverlayInState(view.client, spec, token);
        clearPendingOverlay(view.client, spec.entityType, spec.entityId, token);
      }
      ib.askStatus = `Answered ${q.id}`;
      if (!result?.bd_sync_scheduled) {
        scheduleAnswerBdFallback(view, q, answerText, sleepOpts);
      }
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh({ hubOnly: true });
      }
    },
    onRollback: (err, errMsg, registered) => {
      busySet.delete(q.id);
      const isAlreadyAnswered = err?.status === 409 || /question_already_answered|\b409\b/i.test(errMsg);
      if (isAlreadyAnswered) {
        for (const { spec } of registered || []) {
          commitOverlayInState(view.client, spec);
        }
        ib.askError = "This question has already been answered.";
        if (typeof view.refreshHubAfterMutation === "function") {
          void view.refreshHubAfterMutation().catch(() => null);
        } else {
          view.bumpRefresh({ hubOnly: true });
        }
        return;
      }
      if (prevChosen.size > 0) ib.chosenByQid[q.id] = prevChosen;
      if (prevHadDraft) ib.replyDraftsByQid[q.id] = prevDraft;
      else if (rawDraft) ib.replyDraftsByQid[q.id] = rawDraft;
      if (prevSelectedQid === q.id || (!ib.selectedQid && rawDraft)) {
        ib.selectedQid = q.id;
        const restoreVal = prevSelectedQid === q.id ? prevReplyText : rawDraft;
        ib.replyText = restoreVal;
        if (ib.replyInput && ib.replyInput.value() !== restoreVal) {
          ib.replyInput.set_value(restoreVal);
        }
      }
      if (prevAttentionKey === `question:${q.id}`) {
        ib.selectedAttentionKey = prevAttentionKey;
      }
      ib.askError = errMsg;
    },
    notifyOnError: (errMsg, err) => {
      if (err?.status === 409 || /question_already_answered|\b409\b/i.test(errMsg)) return null;
      return { title: `Failed to answer ${q.id}`, body: errMsg, level: "error" };
    },
  });
}

function formatQuestionCopyText(q) {
  const parts = [String(q?.question || "").trim()].filter(Boolean);
  const options = Array.isArray(q?.options) ? q.options : [];
  if (options.length > 0) {
    parts.push(
      options
        .map((opt, idx) => `${idx + 1}. ${q?.recommended === idx ? `${opt} (Recommended)` : String(opt)}`)
        .join("\n"),
    );
  }
  return parts.join("\n");
}

function formatQuestionOriginLabel(q, termCtx) {
  const qAgent = String(q?.agent || "").trim();
  if (termCtx?.live) {
    const baseName = termCtx.displayName || qAgent || termCtx.uiAddress;
    const machPart = termCtx.machine ? ` @ ${termCtx.machine}` : "";
    const statusPart = termCtx.status ? ` (${termCtx.status})` : "";
    if (termCtx.isFallbackLead && qAgent) {
      return `${qAgent} (exited) -> Lead ${baseName}${machPart}${statusPart}`;
    }
    if (qAgent && termCtx.termAgent && qAgent !== termCtx.termAgent) {
      return `${qAgent} via ${baseName}${machPart}${statusPart}`;
    }
    if (qAgent && !baseName.toLowerCase().includes(qAgent.toLowerCase())) {
      return `${qAgent} / ${baseName}${machPart}${statusPart}`;
    }
    return `${baseName}${machPart}${statusPart}`;
  }
  if (termCtx?.hasTerminal) {
    const machPart = termCtx.machine ? ` @ ${termCtx.machine}` : "";
    return `${qAgent || "agent"}${machPart} (exited)`;
  }
  return qAgent;
}

function renderQuestionContextButtons(t, state, q, termCtx, openBeadDetail, ctx) {
  const idCtx = getIdentityContext(state);
  const allTerms = Array.isArray(ctx?.allTerms) ? ctx.allTerms : null;
  const items = [];
  if (termCtx?.live && termCtx.uiAddress) {
    const label = termCtx.displayName || termCtx.uiAddress;
    items.push(
      btn(t, `inbox-q-peek-${q.id}`, "Peek", {
        px: 7,
        py: 4,
        textSize: 10.5,
        tooltip: `Peek at recent terminal output from ${label}`,
        onClick: () => run("terminal.peek", { terminal: termCtx.uiAddress }),
      }),
    );
    items.push(
      btn(t, `inbox-q-room-${q.id}`, "Open Room", {
        px: 7,
        py: 4,
        textSize: 10.5,
        tooltip: `Open ${label} in Room`,
        onClick: (_e, evCx) => {
          focusAgentInRoom(termCtx.uiAddress, evCx, {
            identityContext: idCtx,
            ...(allTerms ? { terminals: allTerms } : {}),
          });
        },
      }),
    );
  }
  if (q.bead_id && typeof openBeadDetail === "function") {
    items.push(
      btn(t, `inbox-q-detail-${q.id}`, "Detail", {
        px: 7,
        py: 4,
        textSize: 10.5,
        tooltip: `Inspect bead ${q.bead_id} description, comments, and handoffs`,
        onClick: () => openBeadDetail(q.bead_id),
      }),
    );
  }
  return items;
}

function renderQuestionReplyActions(view, t, state, q, chosenSet, isSelected, isBusy, termCtx, openBeadDetail, ctx) {
  const ib = view.inbox;
  const ctxBtns = renderQuestionContextButtons(t, state, q, termCtx, openBeadDetail, ctx);
  if (isSelected) {
    return h_flex()
      .gap(6)
      .items_center()
      .child(
        div()
          .id(`inbox-q-input-wrap-${q.id}`)
          .flex_1()
          .min_w(0)
          .h(30)
          .px(8)
          .flex()
          .items_center()
          .rounded(6)
          .border_1()
          .border_color(ib.replyFocused ? t.accent : t.input)
          .bg(t.background)
          .child(
            Input.new(ib.replyInput)
              .flex_1()
              .min_w(0)
              .text_size(11.5)
              .text_color(t.foreground),
          ),
      )
      .child(
        btn(t, `inbox-q-answer-${q.id}`, isBusy ? "Sending..." : "Answer", {
          primary: true,
          disabled: isBusy || !state.hubOnline,
          px: 8,
          py: 4,
          textSize: 11,
          tooltip: "Submit selected option or custom reply to answer this question",
          onClick: (_e, evCx) => submitQuestionAnswer(view, evCx, q),
        }),
      )
      .children(ctxBtns);
  }
  return h_flex()
    .gap(6)
    .items_center()
    .child(
      btn(t, `inbox-q-select-${q.id}`, "Reply...", {
        px: 8,
        py: 4,
        textSize: 11,
        tooltip: "Open custom reply input for this question",
        onClick: (_e, evCx) => {
          selectQuestion(ib, q.id);
          evCx.notify();
        },
      }),
    )
    .when(chosenSet.size > 0, (inner) =>
      inner.child(
        btn(t, `inbox-q-quick-answer-${q.id}`, isBusy ? "Sending..." : "Answer", {
          primary: true,
          disabled: isBusy || !state.hubOnline,
          px: 8,
          py: 4,
          textSize: 11,
          tooltip: "Submit selected option(s) to answer this question",
          onClick: (_e, evCx) => {
            selectQuestion(ib, q.id);
            submitQuestionAnswer(view, evCx, q);
          },
        }),
      ),
    )
    .when(ctxBtns.length > 0, (inner) => inner.child(div().flex_1()).children(ctxBtns));
}

function renderSingleQuestionCard(view, t, state, q, openBeadDetail, ctx = null) {
  const ib = view.inbox;
  const busySet = getAskBusySet(ib);
  const options = Array.isArray(q.options) ? q.options : [];
  const chosenSet = ib.chosenByQid[q.id] || new Set();
  const isSelected = ib.selectedQid === q.id;
  const isBusy = busySet.has(q.id);
  const copyText = formatQuestionCopyText(q);
  const termCtx = resolveQuestionTerminalContext(q, state, ctx);
  const originLabel = formatQuestionOriginLabel(q, termCtx);
  const bead = q.bead_id
    ? (ctx?.beadsById?.[q.bead_id] || (state?.beads || []).find((b) => b?.id === q.bead_id) || null)
    : null;
  const beadTitle = String(bead?.title || "").trim();
  const projectSlug = bead ? beadProjectSlug(bead) : String(ctx?.latestRunsByBead?.[q.bead_id]?.project || "").trim();
  return v_flex()
    .id(`inbox-q-${q.id}`)
    .flex_none()
    .p(10)
    .gap(7)
    .rounded(8)
    .border_1()
    .border_color(isSelected ? t.accent : t.blocked + "70")
    .bg(t.surface)
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(
          div()
            .px(5)
            .py(1)
            .rounded(4)
            .bg(t.blocked + "22")
            .text_size(10)
            .font_semibold()
            .text_color(t.blocked)
            .tooltip("Async agent question submitted via team ask (agent may be idle rather than blocked in a terminal prompt)")
            .child("QUESTION"),
        )
        .when(Boolean(q.bead_id), (el) =>
          el.child(
            div()
              .id(`inbox-q-bead-${q.id}`)
              .px(6)
              .py(1)
              .rounded(4)
              .bg(t.raised)
              .border_1()
              .border_color(t.border)
              .text_size(10.5)
              .font_semibold()
              .text_color(t.accent)
              .tooltip(`Open bead ${q.bead_id}`)
              .cursor_pointer()
              .on_click(() => openBeadDetail(q.bead_id))
              .child(q.bead_id),
          ),
        )
        .when(Boolean(projectSlug), (el) =>
          el.child(
            div()
              .id(`inbox-q-project-${q.id}`)
              .px(5)
              .py(1)
              .rounded(4)
              .bg(t.done + "18")
              .text_size(10)
              .font_medium()
              .text_color(t.done)
              .child(projectSlug),
          ),
        )
        .when(Boolean(originLabel), (el) =>
          el.child(
            div()
              .id(`inbox-q-origin-${q.id}`)
              .flex_1()
              .min_w(0)
              .truncate()
              .text_size(11)
              .font_medium()
              .text_color(termCtx.live ? t.muted : t.dim)
              .child(originLabel),
          ),
        )
        .when(!originLabel, (el) => el.child(div().flex_1()))
        .child(div().text_size(10).text_color(t.dim).child(q.multi ? "multi-select" : "single-select"))
        .when(Boolean(copyText), (el) =>
          el.child(
            renderCopyBtn(t, view, `inbox-q-copy-${q.id}`, copyText, {
              tooltip: "Copy question text and options to clipboard",
            }),
          ),
        ),
    )
    .when(Boolean(beadTitle), (el) =>
      el.child(
        div()
          .id(`inbox-q-bead-title-${q.id}`)
          .text_size(11)
          .text_color(t.muted)
          .truncate()
          .child(truncateText(beadTitle, 110)),
      ),
    )
    .child(div().text_size(12.5).text_color(t.foreground).child(q.question))
    .when(options.length > 0, (el) =>
      el.child(
        h_flex()
          .flex_wrap()
          .gap(5)
          .children(
            options.map((opt, idx) => {
              const selected = chosenSet.has(idx);
              const isRec = q.recommended === idx;
              const label = isRec ? `${opt} (Recommended)` : String(opt);
              return div()
                .id(`inbox-q-${q.id}-opt-${idx}`)
                .px(8)
                .py(4)
                .rounded(6)
                .border_1()
                .border_color(selected ? t.accent : (isRec ? t.done : t.border))
                .bg(selected ? t.selected : t.raised)
                .text_size(11)
                .font_medium()
                .text_color(selected ? t.foreground : (isRec ? t.done : t.muted))
                .tooltip(`Select option: ${label}`)
                .cursor_pointer()
                .hover((s) => s.bg(t.hover).text_color(t.foreground))
                .on_click((_e, evCx) => {
                  selectQuestionOption(ib, q, idx);
                  evCx.notify();
                })
                .child(label);
            }),
          ),
      ),
    )
    .child(renderQuestionReplyActions(view, t, state, q, chosenSet, isSelected, isBusy, termCtx, openBeadDetail, ctx));
}

export function renderOpenQuestionCards(view, t, state, openQuestions, openBeadDetail, ctx = null) {
  return openQuestions.map((q) => renderSingleQuestionCard(view, t, state, q, openBeadDetail, ctx));
}
