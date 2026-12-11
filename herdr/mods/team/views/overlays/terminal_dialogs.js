// Terminal action overlays (rename-terminal, send-command, confirm-agent-exit, confirm-team-exit).

import { div } from "gpui-kit";
import { v_flex, h_flex, Input, InputState } from "gpui-base";
import { checking, closeOverlay, notify, props, terminals } from "herdr";
import { makeSleepOpts, runHc } from "../../client_transport.js";
import { btn, bindField, bumpDataVersion } from "../ui.js";
import {
  partitionBulkTargets,
  syncExplicitRenameToHerdr,
} from "../helpers.js";
import { overlayShell } from "./shell.js";
import {
  countProgressDone,
  renderBulkProgressRows,
} from "./bulk_progress.js";
import {
  isDeadTerminalExitError,
  resolveActiveRunIdsForTarget,
  sendRawToTargets,
  stopActiveTargetRuns,
} from "./terminal_send.js";

export {
  isDeadTerminalExitError,
  resolveActiveRunIdsForTarget,
  sendRawToTargets,
  stopActiveTargetRuns,
};

export function submitRenameTerminal(view, cx) {
  const ov = view?.overlayState;
  if (checking() || !ov || ov.busy) return;
  const p = props() || {};
  const target = p.target || {};
  const addr = target.address || "";
  if (!addr) return;
  const ovId = p.overlay;
  const cleaned = String(ov.renameText ?? "").trim();

  ov.busy = true;
  ov.error = "";
  cx.notify();

  let closed = false;
  cx.spawn(async (asyncCx) => {
    try {
      const res = await runHc(["label", addr, "team.title=" + cleaned], makeSleepOpts(asyncCx));
      if (res?.code !== 0) {
        ov.error = (res?.stderr || res?.stdout || `hc label exited ${res?.code ?? "unknown"}`).trim();
        return;
      }
      syncExplicitRenameToHerdr({
        addr,
        newName: cleaned,
        state: view?.client?.snapshot ? view.client.snapshot() : view?.client?.state,
        client: view?.client || null,
      });
      if (view?.client) {
        view.client._stateSyncSeq = (view.client._stateSyncSeq || 0) + 1;
      }
      notify({
        title: cleaned ? "Terminal renamed" : "Terminal label reset",
        body: cleaned ? `${addr} -> ${cleaned}` : `${addr} restored to default name`,
        level: "success",
      });
      if (typeof view.refreshHubAfterMutation === "function") {
        void view.refreshHubAfterMutation().catch(() => null);
      } else {
        view.bumpRefresh();
      }
      if (ovId) {
        closed = true;
        closeOverlay(ovId);
      }
    } catch (e) {
      ov.error = String(e?.message || e);
    } finally {
      ov.busy = false;
      bumpDataVersion();
      if (!closed) asyncCx.notify();
    }
  });
}

export function submitSendCommand(view, cx) {
  const ov = view?.overlayState;
  if (checking() || !ov || ov.busy) return;
  const p = props() || {};
  const targets = Array.isArray(p.targets) ? p.targets : (p.target ? [p.target] : []);
  const text = String(ov.cmdText ?? "").trim();
  if (!text || targets.length === 0) return;
  sendRawToTargets(view, cx, targets, text, { overlayId: p.overlay, alwaysClose: false });
}

export function initRenameTerminalOverlayState(p, _cx, view) {
  const ov = {
    kind: "rename-terminal",
    renameText: p.initialName || "",
    busy: false,
    error: "",
  };
  ov.renameInput = bindField(
    ov,
    "renameText",
    InputState.new({
      value: ov.renameText,
      placeholder: "Terminal label (blank resets to default)",
    }),
  );
  ov.renameInput.on("submit", (_e, evCx) => {
    submitRenameTerminal(view, evCx);
  });
  ov.renameInput.focus();
  return ov;
}

export function initSendCommandOverlayState(_p, _cx, view) {
  const ov = {
    kind: "send-command",
    cmdText: "",
    busy: false,
    error: "",
  };
  ov.cmdInput = bindField(
    ov,
    "cmdText",
    InputState.new({
      value: "",
      placeholder: "e.g. /compact, /status, or any message...",
    }),
  );
  ov.cmdInput.on("submit", (_e, evCx) => {
    submitSendCommand(view, evCx);
  });
  ov.cmdInput.focus();
  return ov;
}

export function initConfirmAgentExitOverlayState(_p, _cx, view) {
  view?.handle?.focus?.();
  return { kind: "confirm-agent-exit", busy: false, error: "" };
}

export function initConfirmTeamExitOverlayState(_p, _cx, view) {
  view?.handle?.focus?.();
  return { kind: "confirm-team-exit", busy: false, error: "" };
}

export function renderRenameTerminalOverlay(view, _cx, t, _state, ov) {
  const p = props() || {};
  const target = p.target || {};
  const addr = target.address || "";

  const body = v_flex()
    .id("ov-rename-body")
    .flex_1()
    .min_h(0)
    .gap(8)
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(div().text_size(11.5).text_color(t.muted).child("Terminal:"))
        .child(
          div()
            .px(6)
            .py(2)
            .rounded(5)
            .bg(t.raised)
            .border_1()
            .border_color(t.border)
            .text_size(11)
            .text_color(t.foreground)
            .child(addr || "unknown"),
        ),
    )
    .child(
      div()
        .id("ov-rename-input-wrap")
        .h(34)
        .px(10)
        .flex()
        .items_center()
        .rounded(7)
        .border_1()
        .border_color(t.input)
        .bg(t.background)
        .child(Input.new(ov.renameInput).flex_1().min_w(0).text_size(12.5).text_color(t.foreground)),
    )
    .child(
      div()
        .text_size(11)
        .text_color(t.dim)
        .child("Leave blank to clear custom label and restore default name."),
    )
    .when(Boolean(ov.error), (el) =>
      el.child(div().p(8).rounded(6).bg(t.blocked + "18").text_size(11.5).text_color(t.blocked).child(ov.error)),
    );

  const footer = h_flex()
    .flex_none()
    .justify_end()
    .gap(8)
    .child(btn(t, "ov-rename-cancel", "Cancel", { px: 9, py: 4, textSize: 11, tooltip: "Close dialog without renaming terminal", onClick: () => p.overlay && closeOverlay(p.overlay) }))
    .child(
      btn(t, "ov-rename-save", ov.busy ? "Saving..." : "Save", {
        primary: true,
        disabled: ov.busy || !addr,
        icon: ov.busy ? "spinner" : null,
        px: 9,
        py: 4,
        textSize: 11,
        tooltip: "Save custom label on this terminal and sync its Herdr tab or space name",
        onClick: (_e, evCx) => submitRenameTerminal(view, evCx),
      }),
    );

  return overlayShell(view, t, "Rename Terminal", body, footer);
}

export function renderSendCommandOverlay(view, _cx, t, state, ov) {
  const p = props() || {};
  const targets = Array.isArray(p.targets) ? p.targets : (p.target ? [p.target] : []);
  const { resolved, excluded } = partitionBulkTargets(targets, state, terminals() || []);
  const scopeLabel = p.scopeLabel || (targets[0]?.displayName || targets[0]?.address || "Agent");
  const isTeam = targets.length > 1;
  const addrPreview = targets.map((x) => x.address).filter(Boolean).join(", ");
  const chips = ["/conclude-task", "/exit", "/compact", "/status"];
  const canSend = Boolean((ov.cmdText || "").trim() && !ov.busy && resolved.length > 0);
  const results = Array.isArray(ov.results) ? ov.results : [];
  const prog = countProgressDone(results);
  const progressBox = renderBulkProgressRows(t, "ov-cmd-results", results, {
    rowPrefix: "ov-cmd-result",
    activeLabel: "Sending...",
    okLabel: "Sent",
    maxH: 130,
  });

  const body = v_flex()
    .id("ov-cmd-body")
    .flex_1()
    .min_h(0)
    .gap(8)
    .child(
      v_flex()
        .gap(2)
        .child(
          h_flex()
            .gap(6)
            .items_center()
            .child(div().text_size(11.5).text_color(t.muted).child("Target:"))
            .child(div().text_size(12).font_semibold().text_color(t.foreground).child(scopeLabel)),
        )
        .when(isTeam && Boolean(addrPreview), (el) =>
          el.child(div().truncate().text_size(10.5).text_color(t.dim).child(addrPreview)),
        ),
    )
    .when(excluded.length > 0 && results.length === 0, (el) =>
      el.child(
        v_flex()
          .id("ov-cmd-excluded")
          .p(7)
          .gap(3)
          .rounded(6)
          .bg(t.working + "18")
          .border_1()
          .border_color(t.working + "55")
          .child(
            div()
              .text_size(10.5)
              .font_semibold()
              .text_color(t.working)
              .child(`Excluded (${excluded.length}):`),
          )
          .children(
            excluded.map((item, idx) =>
              div()
                .id(`ov-cmd-excluded-${idx}`)
                .text_size(10.5)
                .text_color(t.working)
                .child(`${item.name}: ${item.reason}`),
            ),
          ),
      ),
    )
    .child(
      div()
        .id("ov-cmd-input-wrap")
        .h(34)
        .px(10)
        .flex()
        .items_center()
        .rounded(7)
        .border_1()
        .border_color(t.input)
        .bg(t.background)
        .child(Input.new(ov.cmdInput).flex_1().min_w(0).text_size(12.5).text_color(t.foreground)),
    )
    .child(
      h_flex()
        .flex_wrap()
        .gap(5)
        .items_center()
        .children(
          chips.map((chip, idx) =>
            div()
              .id(`ov-cmd-chip-${idx}`)
              .px(7)
              .py(3)
              .rounded(5)
              .border_1()
              .border_color(t.border)
              .bg(t.surface)
              .text_size(11)
              .text_color(t.muted)
              .tooltip(`Fill command ${chip}`)
              .cursor_pointer()
              .hover((s) => s.bg(t.hover).text_color(t.foreground).border_color(t.accent))
              .on_click((_e, evCx) => {
                ov.cmdText = chip;
                ov.cmdInput.set_value(chip);
                ov.cmdInput.focus();
                evCx.notify();
              })
              .child(chip),
          ),
        ),
    )
    .when(Boolean(progressBox), (el) => el.child(progressBox))
    .when(Boolean(ov.error), (el) =>
      el.child(div().p(8).rounded(6).bg(t.blocked + "18").text_size(11.5).text_color(t.blocked).child(ov.error)),
    );

  const footer = h_flex()
    .flex_none()
    .justify_end()
    .gap(8)
    .child(btn(t, "ov-cmd-cancel", "Cancel", { px: 9, py: 4, textSize: 11, tooltip: "Close dialog without sending command", onClick: () => p.overlay && closeOverlay(p.overlay) }))
    .child(
      btn(t, "ov-cmd-send", ov.busy ? `Sending ${prog.done}/${prog.total || resolved.length}...` : "Send", {
        primary: true,
        disabled: !canSend,
        icon: ov.busy ? "spinner" : null,
        px: 9,
        py: 4,
        textSize: 11,
        tooltip: "Send command text to target terminal(s)",
        onClick: (_e, evCx) => submitSendCommand(view, evCx),
      }),
    );

  return overlayShell(view, t, "Send Command", body, footer);
}

function renderTeamExitList(t, allTargets) {
  return v_flex()
    .id("ov-team-exit-list")
    .flex_1()
    .min_h(0)
    .p(6)
    .gap(4)
    .rounded(7)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .overflow_y_scrollbar()
    .children(
      allTargets.map((item, idx) =>
        h_flex()
          .id(`ov-team-exit-row-${idx}`)
          .flex_none()
          .px(8)
          .py(5)
          .gap(8)
          .items_center()
          .rounded(6)
          .bg(t.surface)
          .border_1()
          .border_color(t.border)
          .child(
            div()
              .px(5)
              .py(1)
              .flex_none()
              .rounded(4)
              .bg(item.roleTag === "Lead" ? t.accent + "22" : t.raised)
              .text_size(10)
              .font_semibold()
              .text_color(item.roleTag === "Lead" ? t.accent : t.muted)
              .child(item.roleTag),
          )
          .child(
            div()
              .flex_1()
              .min_w(0)
              .truncate()
              .text_size(12)
              .font_semibold()
              .child(item.displayName || item.address),
          )
          .child(div().flex_none().text_size(10.5).text_color(t.dim).child(item.address)),
      ),
    );
}

function renderConfirmExitOverlay(view, t, ov, {
  overlayId,
  idPrefix,
  title,
  description,
  extraBody = null,
  targets,
  canSend,
  confirmLabel,
  cancelTooltip,
  confirmTooltip,
  leadLast = false,
}) {
  const body = v_flex()
    .id(`${idPrefix}-body`)
    .flex_1()
    .min_h(0)
    .gap(8)
    .child(div().text_size(12).text_color(t.muted).child(description))
    .when(Boolean(extraBody), (el) => el.child(extraBody))
    .when(Boolean(ov.error), (el) =>
      el.child(
        div()
          .id(`${idPrefix}-error`)
          .p(8)
          .rounded(6)
          .bg(t.blocked + "18")
          .text_size(11.5)
          .text_color(t.blocked)
          .child(ov.error),
      ),
    );

  const footer = h_flex()
    .flex_none()
    .justify_end()
    .gap(8)
    .child(
      btn(t, `${idPrefix}-cancel`, "Cancel", {
        px: 9,
        py: 4,
        textSize: 11,
        tooltip: cancelTooltip,
        onClick: () => overlayId && closeOverlay(overlayId),
      }),
    )
    .child(
      btn(t, `${idPrefix}-confirm`, confirmLabel, {
        danger: true,
        disabled: !canSend,
        icon: ov.busy ? "spinner" : null,
        px: 10,
        py: 5,
        textSize: 11.5,
        tooltip: confirmTooltip,
        onClick: (_e, evCx) =>
          sendRawToTargets(view, evCx, targets, "/exit", {
            overlayId,
            alwaysClose: false,
            ...(leadLast ? { leadLast: true } : {}),
          }),
      }),
    );

  return overlayShell(view, t, title, body, footer);
}

export function renderConfirmAgentExitOverlay(view, _cx, t, _state, ov) {
  const p = props() || {};
  const target = p.target || {};
  const addr = target.address || "";
  const targetName = target.displayName || addr || "Agent";
  return renderConfirmExitOverlay(view, t, ov, {
    overlayId: p.overlay,
    idPrefix: "ov-agent-exit",
    title: `Send /exit to ${targetName}?`,
    description: `Sends raw /exit to ${targetName}${addr ? ` (${addr})` : ""} to stop this terminal session.`,
    extraBody: target.beadId
      ? div().text_size(11.5).text_color(t.accent).child(`Linked bead: ${target.beadId}`)
      : null,
    targets: [target],
    canSend: Boolean(addr && !ov.busy),
    confirmLabel: ov.busy ? "Sending /exit..." : "Send /exit",
    cancelTooltip: "Close dialog without stopping this agent",
    confirmTooltip: "Confirm sending /exit to stop this agent terminal",
  });
}

export function renderConfirmTeamExitOverlay(view, _cx, t, _state, ov) {
  const p = props() || {};
  const target = p.target || {};
  const teamChildren = Array.isArray(p.teamChildren) ? p.teamChildren : [];
  const allTargets = [
    ...teamChildren.map((c) => ({ ...c, roleTag: "Worker" })),
    { ...target, roleTag: "Lead" },
  ].filter((x) => x.address);
  const leadName = target.displayName || target.address || "Lead";
  const teamResults = Array.isArray(ov.results) ? ov.results : [];
  const teamProg = countProgressDone(teamResults);
  const teamProgressBox = (ov.busy || Boolean(ov.error)) && teamResults.length > 0
    ? renderBulkProgressRows(t, "ov-team-exit-progress", teamResults, {
        rowPrefix: "ov-team-exit-progress-row",
        activeLabel: "Sending /exit...",
        okLabel: "Sent",
        maxH: 150,
      })
    : null;
  return renderConfirmExitOverlay(view, t, ov, {
    overlayId: p.overlay,
    idPrefix: "ov-team-exit",
    title: `Shut down ${leadName} team?`,
    description: `Sends raw /exit to ${teamChildren.length} worker(s) first, then Lead ${leadName}.`,
    extraBody: teamProgressBox || renderTeamExitList(t, allTargets),
    targets: allTargets,
    canSend: !ov.busy && allTargets.length > 0,
    confirmLabel: ov.busy
      ? `Sending /exit (${teamProg.done}/${teamProg.total || allTargets.length})...`
      : `Send /exit to all (${allTargets.length})`,
    cancelTooltip: "Close dialog without shutting down team",
    confirmTooltip: "Send /exit to all listed team terminals",
    leadLast: true,
  });
}
