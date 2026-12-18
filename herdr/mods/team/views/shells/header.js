// Slim Shell Header for the Shells room: metadata, clickable remote cwd, Links, Peek, List toggle, 2-click Stop.

import { div, svg } from "gpui-kit";
import { h_flex } from "gpui-base";
import { agents, checking, focused, machines, openOverlay, run, setShared, shared, terminals } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { btn } from "../ui.js";
import { resolveFleetIndexes } from "../helpers/fleet_indexes.js";
import { peekTerminal } from "../helpers/focus.js";
import { MANAGED_OVERLAY_SPECS } from "../helpers/place_launch.js";
import { buildSpaceEntryIndex, resolveSpaceEntry } from "../helpers/space_index.js";
import { openSpaceMenu } from "../overlays/space_menu.js";
import { iconPath } from "../helpers/status.js";
import { renderWindowCaptionButtons } from "../window_controls.js";
import { openRemoteFilesFromShell } from "../room/shell_links.js";
import {
  collectRoomShells,
  getConfirmKillAddr,
  resolveSelectedShell,
  scheduleLoadShellTail,
  setConfirmKillAddr,
  shellStatusColor,
} from "./data.js";
import { stopShellAndAdvance, visibleShellOrder } from "./actions.js";

export function initShellsHeaderState(view) {
  if (!view) return;
  if (typeof view.shellConfirmKillAddr !== "string") view.shellConfirmKillAddr = "";
}

function renderHeaderCwd(t, shell, canOpenRemote) {
  if (!shell.cwd) return null;
  if (canOpenRemote) {
    return div()
      .id(`shells-hdr-cwd-${shell.address}`)
      .min_w(0)
      .truncate()
      .text_size(11.5)
      .text_color(t.accent)
      .underline()
      .cursor_pointer()
      .hover((s) => s.bg(t.hover))
      .tooltip(`Open ${shell.cwd} on ${shell.machine} in Remote Files`)
      .on_mouse_down("left", (_e, evCx) => evCx.stop_propagation())
      .on_click((_e, evCx) => {
        evCx?.stop_propagation?.();
        openRemoteFilesFromShell(shell, shell.cwd, { raw: shell.cwd });
      })
      .child(shell.cwd);
  }
  return div()
    .id(`shells-hdr-cwd-${shell.address}`)
    .min_w(0)
    .truncate()
    .text_size(11.5)
    .text_color(t.muted)
    .tooltip(shell.offline ? `Machine "${shell.machine}" is offline (${shell.cwd})` : shell.cwd)
    .child(shell.cwd);
}

function renderListToggleBtn(t) {
  return btn(t, "shells-hdr-list-toggle", "List", {
    icon: "drawer",
    h: 26,
    px: 8,
    stopMouseDown: true,
    tooltip: "Toggle left Shell List rail",
    onClick: () => {
      if (!checking()) run("layout.toggle", { id: "shells-list" });
    },
  });
}

// Resolves the shell's open Herdr Space at click time from the render-frame snapshots
// (no extra FFI reads during render).
function openShellNewAgentMenu(shell, snapshot) {
  if (checking()) return;
  const spaceId = String(shell.spaceId || "").trim();
  const entry = spaceId
    ? resolveSpaceEntry(buildSpaceEntryIndex(snapshot), spaceId, shell.isLocal ? "" : shell.machine)
    : null;
  if (entry && openSpaceMenu(entry)) return;
  const spec = MANAGED_OVERLAY_SPECS["spawn-agent"];
  openOverlay({
    mod: "team",
    kind: "dialog",
    width: spec.width,
    height: spec.height,
    props: {
      role: "overlay",
      overlayKind: "spawn-agent",
      machine: shell.isLocal ? "local" : (shell.machine || "local"),
      ...(shell.cwd ? { repo: shell.cwd } : {}),
    },
  });
}

function renderNewAgentBtn(t, shell, snapshot) {
  const spaced = Boolean(String(shell.spaceId || "").trim());
  return btn(t, "shells-hdr-new-agent", "+ Agent", {
    h: 26,
    px: 8,
    stopMouseDown: true,
    tooltip: spaced
      ? "Start an agent or shell in this shell's Herdr Space (Quick tab or Managed Flock)"
      : `Spawn a Flock agent on ${shell.machine || "local"} in ${shell.cwd || "this shell's folder"}`,
    onClick: () => openShellNewAgentMenu(shell, snapshot),
  });
}

function renderHeaderActions(view, t, shell, allShells, { linksOpen, isArmed, peekDisabled, canOpenRemote, snapshot }) {
  const linksTip = peekDisabled
    ? `Machine "${shell.machine}" is offline`
    : (linksOpen
      ? "Hide Links and Output strip"
      : (canOpenRemote ? "Show output and clickable remote file links" : "Show terminal output strip"));
  const peekTip = peekDisabled
    ? `Machine "${shell.machine}" is offline`
    : `Open interactive peek overlay for ${shell.address}`;
  const killTip = isArmed
    ? `Confirm terminating shell terminal ${shell.address}`
    : `Close shell terminal ${shell.address} (click twice to confirm)`;

  return h_flex()
    .flex_none()
    .gap(6)
    .items_center()
    .child(renderNewAgentBtn(t, shell, snapshot))
    .child(
      btn(t, "shells-hdr-links", linksOpen ? "Hide links" : "Links", {
        active: linksOpen,
        disabled: peekDisabled,
        h: 26,
        px: 8,
        stopMouseDown: true,
        tooltip: linksTip,
        onClick: (_e, evCx) => {
          if (checking()) return;
          const next = !linksOpen;
          setShared(SHARED_KEYS.SHELL_LINKS_OPEN, next);
          run(next ? "layout.show" : "layout.hide", { id: "shells-links" });
          if (next) scheduleLoadShellTail(view, evCx, shell, { force: false });
          evCx?.notify?.();
        },
      }),
    )
    .child(
      btn(t, "shells-hdr-peek", "Peek", {
        disabled: peekDisabled,
        h: 26,
        px: 8,
        stopMouseDown: true,
        tooltip: peekTip,
        onClick: (_e, evCx) => {
          if (checking()) return;
          setConfirmKillAddr(view, "");
          peekTerminal(shell.peekAddress);
          evCx?.notify?.();
        },
      }),
    )
    .child(renderListToggleBtn(t))
    .child(
      btn(t, "shells-hdr-stop", isArmed ? "Confirm stop?" : "Stop", {
        danger: isArmed,
        h: 26,
        px: 8,
        stopMouseDown: true,
        tooltip: killTip,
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
    );
}

export function renderShellsHeader(view, _cx, t, state) {
  initShellsHeaderState(view);
  const allTerms = terminals() || [];
  const connectedMachines = machines();
  const fleetIndexes = resolveFleetIndexes(view, state, agents() || [], allTerms, focused());
  const snapshot = {
    spacesList: fleetIndexes.spacesList,
    allTerminals: allTerms,
    panesList: fleetIndexes.panesList,
    connectedMachines,
    cards: fleetIndexes.cards,
  };
  const shellData = collectRoomShells(null, state, allTerms, connectedMachines, {
    agentCards: fleetIndexes.cards,
    fleetIndexes,
  });
  const shell = resolveSelectedShell(shellData.all, shared(SHARED_KEYS.SELECTED_SHELL));
  const linksOpen = Boolean(shared(SHARED_KEYS.SHELL_LINKS_OPEN));
  const captionBtns = renderWindowCaptionButtons(t);

  if (!shell) {
    return h_flex()
      .id("shells-header-root")
      .size_full()
      .pl(12)
      .pr(captionBtns ? 4 : 12)
      .gap(8)
      .items_center()
      .bg(t.chrome)
      .border_b(1)
      .border_color(t.border)
      .text_color(t.foreground)
      .text_size(12)
      .child(div().flex_1().text_color(t.dim).child("No live shell selected. Click + New in the Shell List to start one."))
      .child(renderListToggleBtn(t))
      .when(Boolean(captionBtns), (el) => el.child(captionBtns));
  }

  const peekDisabled = shell.offline || !shell.peekAddress;
  const canOpenRemote = !shell.isLocal && !shell.offline && Boolean(shell.machine);
  const isArmed = getConfirmKillAddr(view) === shell.address;
  const statusColor = shell.offline ? t.blocked : shellStatusColor(t, shell.status);

  return h_flex()
    .id("shells-header-root")
    .size_full()
    .pl(12)
    .pr(captionBtns ? 4 : 12)
    .gap(8)
    .items_center()
    .bg(t.chrome)
    .border_b(1)
    .border_color(t.border)
    .text_color(t.foreground)
    .text_size(12)
    .child(
      h_flex()
        .flex_1()
        .min_w(0)
        .overflow_hidden()
        .gap(7)
        .items_center()
        .child(div().id("shells-hdr-status-dot").size(8).flex_none().rounded(4).bg(statusColor))
        .child(div().id("shells-hdr-title").flex_none().max_w(260).truncate().font_semibold().text_size(13).child(shell.label))
        .child(
          h_flex()
            .id("shells-hdr-machine")
            .flex_none()
            .px(6)
            .h(20)
            .gap(4)
            .items_center()
            .rounded(5)
            .bg(shell.offline ? `${t.blocked}1A` : t.raised)
            .border_1()
            .border_color(shell.offline ? `${t.blocked}55` : t.border)
            .text_size(10.5)
            .text_color(shell.offline ? t.blocked : t.muted)
            .child(svg(iconPath("server")).size(10).flex_none().text_color(shell.offline ? t.blocked : t.muted))
            .child(shell.offline ? `${shell.machine} (offline)` : shell.machine),
        )
        .child(
          div()
            .id("shells-hdr-program")
            .flex_none()
            .px(6)
            .py(2)
            .rounded(5)
            .bg(t.surface)
            .border_1()
            .border_color(t.border)
            .text_size(10.5)
            .text_color(t.muted)
            .child(shell.shellName),
        )
        .child(div().flex_none().text_size(10.5).text_color(t.dim).child(shell.address))
        .when(Boolean(shell.cwd), (el) => el.child(renderHeaderCwd(t, shell, canOpenRemote))),
    )
    .child(renderHeaderActions(view, t, shell, visibleShellOrder({ ...shellData, state }, view), { linksOpen, isArmed, peekDisabled, canOpenRemote, snapshot }))
    .when(Boolean(captionBtns), (el) => el.child(captionBtns));
}
