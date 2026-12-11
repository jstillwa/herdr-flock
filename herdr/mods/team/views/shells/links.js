// Collapsible Links/Output strip for the Shells room (hc read + parseLineFileLinks -> Remote Files).

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking, machines, run, setShared, shared, terminals } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { btn } from "../ui.js";
import { openRemoteFilesFromShell, parseLineFileLinks } from "../room/shell_links.js";
import {
  collectRoomShells,
  getShellTailStore,
  resolveSelectedShell,
  scheduleLoadShellTail,
} from "./data.js";

export function initShellsLinksState(view) {
  if (!view) return;
  if (typeof view.shellConfirmKillAddr !== "string") view.shellConfirmKillAddr = "";
}

function renderLinksLine(t, shell, line, lineIdx, canClickLinks) {
  const lineId = `shells-links-line-${shell.address}-${lineIdx}`;
  if (!canClickLinks) {
    return div()
      .id(lineId)
      .min_w(0)
      .text_size(11)
      .text_color(t.muted)
      .child(line);
  }
  const segments = parseLineFileLinks(line, shell.cwd);
  const hasLinks = segments.some((s) => s.kind === "link");
  if (!hasLinks) {
    return div()
      .id(lineId)
      .min_w(0)
      .text_size(11)
      .text_color(t.muted)
      .child(line);
  }
  return h_flex()
    .id(lineId)
    .min_w(0)
    .flex_wrap()
    .items_center()
    .children(
      segments.map((seg, segIdx) => {
        if (seg.kind !== "link") {
          return div().text_size(11).text_color(t.muted).child(seg.text);
        }
        const tip = seg.line
          ? `Open ${seg.path}:${seg.line} on ${shell.machine} in Remote Files`
          : `Open ${seg.path} on ${shell.machine} in Remote Files`;
        return div()
          .id(`shells-links-link-${shell.address}-${lineIdx}-${segIdx}`)
          .text_size(11)
          .text_color(t.accent)
          .underline()
          .cursor_pointer()
          .hover((s) => s.bg(t.hover))
          .tooltip(tip)
          .on_mouse_down("left", (_e, evCx) => evCx.stop_propagation())
          .on_click((_e, evCx) => {
            evCx?.stop_propagation?.();
            openRemoteFilesFromShell(shell, seg.path, {
              raw: seg.raw,
              line: seg.line,
              column: seg.column,
            });
          })
          .child(seg.raw);
      }),
    );
}

export function renderShellsLinks(view, _cx, t, state) {
  initShellsLinksState(view);
  void shared(SHARED_KEYS.SHELL_TAIL_VERSION);
  const shellData = collectRoomShells(null, state, terminals() || [], machines());
  const shell = resolveSelectedShell(shellData.all, shared(SHARED_KEYS.SELECTED_SHELL));

  if (!shell) {
    return v_flex()
      .id("shells-links-root")
      .size_full()
      .min_h(0)
      .p(10)
      .bg(t.chrome)
      .border_1()
      .border_color(t.border)
      .rounded(8)
      .child(div().text_size(11).text_color(t.dim).child("Select an online shell to view output links."));
  }

  const canOpenRemote = !shell.isLocal && !shell.offline && Boolean(shell.machine);
  const tailStore = getShellTailStore(view);
  const tailEntry = tailStore[shell.address] || null;
  const tailLines = Array.isArray(tailEntry?.lines) ? tailEntry.lines : [];

  return v_flex()
    .id("shells-links-root")
    .size_full()
    .min_h(0)
    .p(10)
    .gap(6)
    .bg(t.chrome)
    .border_1()
    .border_color(t.border)
    .rounded(8)
    .text_color(t.foreground)
    .child(
      h_flex()
        .flex_none()
        .gap(8)
        .items_center()
        .child(
          div()
            .flex_1()
            .min_w(0)
            .truncate()
            .text_size(10.5)
            .font_semibold()
            .text_color(t.dim)
            .child(
              tailEntry?.loading
                ? `LINKS / OUTPUT (${shell.address} - reading...)`
                : `LINKS / OUTPUT (${shell.address} - last ${tailLines.length} lines)`,
            ),
        )
        .child(
          btn(t, "shells-links-refresh", "Refresh", {
            h: 22,
            px: 8,
            textSize: 10.5,
            disabled: Boolean(shell.offline || tailEntry?.loading),
            stopMouseDown: true,
            tooltip: shell.offline ? `Machine "${shell.machine}" is offline` : "Refresh terminal output and links",
            onClick: (_e, evCx) => scheduleLoadShellTail(view, evCx, shell, { force: true }),
          }),
        )
        .child(
          btn(t, "shells-links-hide", "Hide", {
            h: 22,
            px: 8,
            textSize: 10.5,
            stopMouseDown: true,
            tooltip: "Collapse Links and Output strip",
            onClick: (_e, evCx) => {
              if (checking()) return;
              setShared(SHARED_KEYS.SHELL_LINKS_OPEN, false);
              run("layout.hide", { id: "shells-links" });
              evCx?.notify?.();
            },
          }),
        ),
    )
    .child(
      v_flex()
        .id("shells-links-scroll")
        .flex_1()
        .min_h(0)
        .p(8)
        .gap(3)
        .rounded(6)
        .bg(t.background)
        .border_1()
        .border_color(t.border)
        .overflow_y_scrollbar()
        .when(Boolean(shell.offline), (el) =>
          el.child(div().text_size(11).text_color(t.blocked).child(`Machine "${shell.machine}" is offline.`)),
        )
        .when(!shell.offline && Boolean(tailEntry?.error), (el) =>
          el.child(div().text_size(11).text_color(t.blocked).child(tailEntry.error)),
        )
        .when(!shell.offline && !tailEntry?.loading && !tailEntry?.error && tailLines.length === 0, (el) =>
          el.child(
            div()
              .text_size(11)
              .text_color(t.dim)
              .child(tailEntry ? "No visible terminal output." : "Click Refresh to load recent shell lines and clickable file links."),
          ),
        )
        .children(tailLines.map((line, li) => renderLinksLine(t, shell, line, li, canOpenRemote))),
    );
}
