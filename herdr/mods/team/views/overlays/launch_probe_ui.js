// Launch failed card and overlay feedback UI components.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { props } from "herdr";
import { btn, renderCopyBtn } from "../ui.js";
import { iconPath } from "../helpers.js";
import { retryLaunchFailure } from "./launch_probe.js";

function renderLaunchFailedFooter(t, id, busy, canRetry, onRetry, onDismiss) {
  if (typeof onRetry !== "function" && typeof onDismiss !== "function") return null;
  return h_flex()
    .gap(6)
    .items_center()
    .when(typeof onRetry === "function", (inner) =>
      inner.child(
        btn(t, `${id}-retry`, busy ? "Retrying..." : "Retry", {
          primary: true,
          disabled: busy || !canRetry,
          px: 8,
          py: 4,
          textSize: 11,
          tooltip: "Retry failed launch",
          onClick: onRetry,
        }),
      ),
    )
    .when(typeof onDismiss === "function", (inner) =>
      inner.child(
        btn(t, `${id}-dismiss`, "Dismiss", {
          disabled: busy,
          px: 8,
          py: 4,
          textSize: 11,
          tooltip: "Dismiss launch failure notice",
          onClick: onDismiss,
        }),
      ),
    );
}

export function renderLaunchFailedCard(t, opts = {}) {
  const {
    id = "launch-failed-card",
    view = null,
    title = "Launch failed",
    agent = "",
    team = "",
    beadId = "",
    machine = "",
    terminal = "",
    exitCode = null,
    reason = "",
    lastLines = [],
    summary = "",
    busy = false,
    canRetry = true,
    onRetry = null,
    onDismiss = null,
    onOpenBead = null,
  } = opts;
  const codeText = exitCode !== null && exitCode !== undefined ? `exit ${exitCode}` : (reason || "");
  const displayLines = Array.isArray(lastLines) && lastLines.length > 0
    ? lastLines
    : (summary ? [summary] : ["Agent terminal exited during launch. Check model and CLI flags."]);
  const metaParts = [
    team ? `team: ${team}` : "",
    agent ? `agent: ${agent}` : "",
    terminal ? `terminal: ${terminal}` : "",
    machine ? `machine: ${machine}` : "",
  ].filter(Boolean);
  const copySummaryText = [
    codeText ? `${title} (${codeText})` : title,
    metaParts.join(" | "),
    ...displayLines.map((line) => String(line)),
  ].filter(Boolean).join("\n");

  return v_flex()
    .id(id)
    .flex_none()
    .p(10)
    .gap(6)
    .rounded(8)
    .border_1()
    .border_color(t.blocked + "70")
    .bg(t.blocked + "14")
    .child(
      h_flex()
        .flex_wrap()
        .gap(6)
        .items_center()
        .child(svg(iconPath("alert")).size(13).flex_none().text_color(t.blocked))
        .child(
          div()
            .px(5)
            .py(1)
            .rounded(4)
            .bg(t.blocked + "24")
            .text_size(10)
            .font_semibold()
            .text_color(t.blocked)
            .child("LAUNCH FAILED"),
        )
        .child(div().text_size(11.5).font_semibold().text_color(t.foreground).child(title))
        .when(Boolean(codeText), (el) =>
          el.child(
            div()
              .px(5)
              .py(1)
              .rounded(4)
              .bg(t.raised)
              .text_size(10)
              .font_semibold()
              .text_color(t.blocked)
              .child(codeText),
          ),
        )
        .when(Boolean(beadId), (el) =>
          el.child(
            div()
              .id(`${id}-bead`)
              .px(5)
              .py(1)
              .rounded(4)
              .bg(t.background)
              .border_1()
              .border_color(t.border)
              .text_size(10)
              .font_semibold()
              .text_color(t.accent)
              .when(typeof onOpenBead === "function", (b) =>
                b.tooltip(`Open bead ${beadId}`).cursor_pointer().on_click(() => onOpenBead(beadId)),
              )
              .child(beadId),
          ),
        )
        .child(div().flex_1())
        .child(
          renderCopyBtn(t, view, `${id}-copy`, copySummaryText, {
            tooltip: "Copy launch failure summary and output lines to clipboard",
          }),
        ),
    )
    .when(metaParts.length > 0, (el) =>
      el.child(div().text_size(10.5).text_color(t.muted).truncate().child(metaParts.join(" | "))),
    )
    .child(
      v_flex()
        .id(`${id}-lines`)
        .p(7)
        .gap(2)
        .rounded(6)
        .bg(t.background)
        .border_1()
        .border_color(t.border)
        .children(
          displayLines.map((line, idx) =>
            div()
              .id(`${id}-line-${idx}`)
              .text_size(10.5)
              .text_color(t.blocked)
              .child(String(line)),
          ),
        ),
    )
    .when(typeof onRetry === "function" || typeof onDismiss === "function", (el) =>
      el.child(renderLaunchFailedFooter(t, id, busy, canRetry, onRetry, onDismiss)),
    );
}

export function renderLaunchStepProgress(t, ov, idPrefix = "ov") {
  const step = ov?.launchStep;
  if (!ov?.busy || !step) return null;
  const idx = Number(step.index) || 1;
  const labels = ["Spawn", "Verify", "Focus"];
  return v_flex()
    .id(`${idPrefix}-launch-step`)
    .flex_none()
    .p(9)
    .gap(6)
    .rounded(7)
    .border_1()
    .border_color(t.accent + "55")
    .bg(t.accent + "14")
    .child(
      h_flex()
        .gap(7)
        .items_center()
        .child(svg(iconPath("spinner")).size(12).flex_none().text_color(t.working).spin(900))
        .child(
          div()
            .flex_1()
            .min_w(0)
            .text_size(11.5)
            .font_semibold()
            .text_color(t.foreground)
            .child(`Step ${idx}/${step.total || 3}: ${step.label || "Working..."}`),
        ),
    )
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .children(
          labels.map((lbl, i) => {
            const stepNum = i + 1;
            const done = idx > stepNum;
            const active = idx === stepNum;
            const col = done ? t.done : (active ? t.working : t.dim);
            return h_flex()
              .id(`${idPrefix}-launch-step-pill-${stepNum}`)
              .px(6)
              .py(2)
              .gap(4)
              .items_center()
              .rounded(4)
              .bg(active ? t.working + "22" : (done ? t.done + "18" : t.raised))
              .border_1()
              .border_color(active ? t.working + "55" : (done ? t.done + "45" : t.border))
              .text_size(10)
              .font_semibold()
              .text_color(col)
              .child(`${stepNum}. ${lbl}`);
          }),
        ),
    );
}

export function renderLaunchOverlayFeedback(view, t, ov, state, opts = {}) {
  const {
    idPrefix = "ov",
    persistentFailures = [],
    canRetry = true,
    overlayId = props()?.overlay,
    showLaunchStep = true,
  } = opts;
  if (showLaunchStep) {
    const stepBox = renderLaunchStepProgress(t, ov, idPrefix);
    if (stepBox) return stepBox;
  }
  if (ov?.launchFailure) {
    const lf = ov.launchFailure;
    const first = Array.isArray(lf.entries) && lf.entries.length > 0 ? lf.entries[0] : {};
    return renderLaunchFailedCard(t, {
      id: `${idPrefix}-launch-failed`,
      view,
      title: lf.title || "Launch failed",
      agent: lf.entries?.length === 1 ? first.agent : "",
      team: first.team || "",
      beadId: first.beadId || "",
      machine: first.machine || "",
      terminal: lf.entries?.length === 1 ? first.terminal : "",
      exitCode: lf.entries?.length === 1 ? first.exitCode : null,
      reason: lf.entries?.length === 1 ? first.reason : "",
      lastLines: lf.lastLines || [],
      summary: lf.summary || ov.error || "",
      busy: Boolean(ov.busy),
      canRetry: Boolean(canRetry && typeof ov.retryLaunch === "function"),
      onRetry: typeof ov.retryLaunch === "function"
        ? (_e, evCx) => ov.retryLaunch(evCx)
        : null,
      onDismiss: (_e, evCx) => {
        if (Array.isArray(ov._activeFailureIds)) {
          view?.client?.clearLaunchFailuresByIds?.(ov._activeFailureIds);
          ov._activeFailureIds = [];
        }
        ov.launchFailure = null;
        ov.error = "";
        evCx.notify();
      },
    });
  }
  const list = Array.isArray(persistentFailures) ? persistentFailures : [];
  if (list.length > 0 && !ov?.error) {
    return v_flex()
      .id(`${idPrefix}-launch-failures`)
      .flex_none()
      .gap(6)
      .children(
        list.map((f, idx) =>
          renderLaunchFailedCard(t, {
            id: `${idPrefix}-launch-failed-${idx}`,
            view,
            title: f.agent ? `Launch failed: ${f.agent}` : "Launch failed",
            agent: f.agent || "",
            team: f.team || "",
            beadId: f.beadId || "",
            machine: f.machine || "",
            terminal: f.terminal || "",
            exitCode: f.exitCode,
            reason: f.reason || "",
            lastLines: f.lastLines || [],
            summary: f.summary || "",
            busy: Boolean(ov?.busy),
            canRetry: Boolean(canRetry && state?.hubOnline !== false),
            onRetry: (_e, evCx) =>
              retryLaunchFailure(view, evCx, f, {
                ov,
                overlayId,
                focusRoom: true,
              }),
            onDismiss: (_e, evCx) => {
              view?.client?.dismissLaunchFailure?.(f.id);
              view?.bumpRefresh?.();
              evCx.notify();
            },
          }),
        ),
      );
  }
  if (ov?.error) {
    return div()
      .id(`${idPrefix}-error`)
      .p(8)
      .rounded(6)
      .bg(t.blocked + "18")
      .text_size(11.5)
      .text_color(t.blocked)
      .child(ov.error);
  }
  return null;
}
