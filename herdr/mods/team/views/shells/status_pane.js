// Offline and empty-state terminal slot replacement for the Shells room.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking, machines, shared, terminals } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { btn } from "../ui.js";
import { iconPath } from "../helpers/status.js";
import {
  collectRoomShells,
  getConfirmKillAddr,
  resolveSelectedShell,
  setConfirmKillAddr,
} from "./data.js";
import {
  getRoomAgentContext,
  resolveShellRoomNewTarget,
  selectShellInRoom,
  spawnAgentShellAndJump,
  stopShellAndAdvance,
  visibleShellOrder,
} from "./actions.js";

export function initShellsStatusState(view) {
  if (!view) return;
  if (typeof view.shellConfirmKillAddr !== "string") view.shellConfirmKillAddr = "";
}

function renderOfflineShellBanner(view, t, shell, allShells) {
  const isArmed = getConfirmKillAddr(view) === shell.address;
  return v_flex()
    .id("shells-status-root")
    .size_full()
    .min_h(0)
    .items_center()
    .justify_center()
    .p(24)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .rounded(10)
    .child(
      v_flex()
        .id("shells-offline-banner")
        .max_w(460)
        .p(16)
        .gap(10)
        .rounded(8)
        .bg(t.surface)
        .border_1()
        .border_color(`${t.blocked}66`)
        .child(
          h_flex()
            .gap(8)
            .items_center()
            .child(svg(iconPath("alert")).size(16).flex_none().text_color(t.blocked))
            .child(
              div()
                .text_size(14)
                .font_semibold()
                .text_color(t.blocked)
                .child(`Machine "${shell.machine}" is offline`),
            ),
        )
        .child(
          div()
            .text_size(12)
            .text_color(t.foreground)
            .child(`${shell.label} (${shell.address})${shell.cwd ? ` - ${shell.cwd}` : ""}`),
        )
        .child(
          div()
            .text_size(11.5)
            .text_color(t.muted)
            .child("This remote host is currently unreachable. Interactive PTY, Peek, and Links are disabled until it reconnects, or you can remove this stale shell."),
        )
        .child(
          h_flex()
            .pt(2)
            .gap(8)
            .child(
              btn(t, "shells-offline-stop", isArmed ? "Confirm stop?" : "Stop shell", {
                danger: true,
                h: 28,
                px: 10,
                textSize: 11.5,
                stopMouseDown: true,
                tooltip: isArmed
                  ? `Confirm removing offline shell ${shell.address}`
                  : `Remove stale shell ${shell.address} (click twice to confirm)`,
                onClick: (_e, evCx) => {
                  if (checking()) return;
                  if (getConfirmKillAddr(view) !== shell.address) {
                    setConfirmKillAddr(view, shell.address);
                    evCx?.notify?.();
                    return;
                  }
                  stopShellAndAdvance(shell, allShells, view, evCx);
                  evCx?.notify?.();
                },
              }),
            ),
        ),
    );
}

function renderEmptyShellPane(view, t, state, agentCtx, shellTarget, connectedMachines) {
  const newTarget = resolveShellRoomNewTarget(agentCtx, state, connectedMachines, shellTarget);
  return v_flex()
    .id("shells-status-root")
    .size_full()
    .min_h(0)
    .items_center()
    .justify_center()
    .p(24)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .rounded(10)
    .child(
      v_flex()
        .id("shells-empty-pane")
        .max_w(440)
        .p(16)
        .gap(10)
        .rounded(8)
        .bg(t.surface)
        .border_1()
        .border_color(t.border)
        .child(div().text_size(14).font_semibold().text_color(t.foreground).child("No live shells"))
        .child(
          div()
            .text_size(11.5)
            .text_color(t.muted)
            .child("Open a shell to run git commands, tests, or inspect a worktree without leaving Team mode."),
        )
        .child(
          h_flex().pt(2).child(
            btn(t, "shells-empty-open", "+ Open shell", {
              primary: true,
              h: 28,
              px: 12,
              textSize: 11.5,
              stopMouseDown: true,
              tooltip: newTarget.tooltip,
              onClick: (_e, evCx) => {
                if (checking()) return;
                spawnAgentShellAndJump(agentCtx, state, view, evCx, { fallbackToLocal: true });
              },
            }),
          ),
        ),
    );
}

export function renderShellsStatus(view, _cx, t, state) {
  initShellsStatusState(view);
  const allTerms = terminals() || [];
  const connectedMachines = machines();
  const agentCtx = getRoomAgentContext(state, view);
  const shellData = collectRoomShells(agentCtx, state, allTerms, connectedMachines);
  const shell = resolveSelectedShell(shellData.all, shared(SHARED_KEYS.SELECTED_SHELL));

  if (shell && shell.offline) {
    return renderOfflineShellBanner(view, t, shell, visibleShellOrder({ ...shellData, state }, view));
  }
  if (shellData.total === 0) {
    return renderEmptyShellPane(view, t, state, agentCtx, shellData.shellTarget, connectedMachines);
  }
  return v_flex()
    .id("shells-status-root")
    .size_full()
    .min_h(0)
    .items_center()
    .justify_center()
    .p(24)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .rounded(10)
    .child(
      btn(t, "shells-status-focus-btn", `Attach ${shell.label}`, {
        primary: true,
        h: 30,
        px: 12,
        textSize: 12,
        stopMouseDown: true,
        tooltip: `Attach live terminal for ${shell.address}`,
        onClick: (_e, evCx) => selectShellInRoom(shell, view, evCx),
      }),
    );
}
