// Left Shell List rail for the Shells room: search, machine filters, grouping, + New, and 2-click Stop.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex, Input, InputState, Popup } from "gpui-base";
import { agents, checking, focused, machines, shared, terminals } from "herdr";
import { SENTINELS, SHARED_KEYS } from "../../constants.js";
import { bindField, btn, pill } from "../ui.js";
import { renderDropdown } from "../dropdown.js";
import { resolveFleetIndexes } from "../helpers/fleet_indexes.js";
import { collectMachines, isMachineOffline } from "../helpers/preflight.js";
import { iconPath } from "../helpers/status.js";
import { openRemoteFilesFromShell } from "../room/shell_links.js";
import {
  collectRoomShells,
  collectShellMachines,
  filterShells,
  getConfirmKillAddr,
  groupShells,
  resolveSelectedShell,
  setConfirmKillAddr,
  shellStatusColor,
} from "./data.js";
import {
  getRoomAgentContext,
  resolveShellRoomNewTarget,
  selectShellInRoom,
  spawnAgentShellAndJump,
  spawnCustomShellAndJump,
  stopShellAndAdvance,
} from "./actions.js";

const GROUP_OPTIONS = [
  { value: "agent", label: "Agent", sublabel: "Pin focused agent shells on top", tooltip: "Group shells under FOR <FOCUSED AGENT> and OTHER LIVE SHELLS" },
  { value: "machine", label: "Machine", sublabel: "Group by local and remote host", tooltip: "Group shells by host machine" },
  { value: "folder", label: "Folder", sublabel: "Flat list sorted by folder path", tooltip: "Show a flat list sorted by working folder" },
];

export function initShellsListState(view) {
  if (!view) return null;
  if (typeof view.shellConfirmKillAddr !== "string") view.shellConfirmKillAddr = "";

  const ls = {
    searchText: "",
    searchFocused: false,
    machineFilter: SENTINELS.FILTER_ALL,
    groupBy: "agent",
    groupMenuOpen: false,
    machineMenuOpen: false,
    newMenuOpen: false,
    newMachine: "local",
    newFolder: "",
    newFolderFocused: false,
  };
  ls.searchInput = bindField(
    ls,
    "searchText",
    InputState.new({ placeholder: "Search shells..." }),
    { focusKey: "searchFocused" },
  );
  ls.newFolderInput = bindField(
    ls,
    "newFolder",
    InputState.new({ placeholder: "Folder path (optional)..." }),
    { focusKey: "newFolderFocused" },
  );
  view.shellsList = ls;
  return ls;
}

export function ensureShellsListState(view) {
  if (!view) return initShellsListState({});
  if (typeof view.shellConfirmKillAddr !== "string") view.shellConfirmKillAddr = "";
  if (!view.shellsList) return initShellsListState(view);
  return view.shellsList;
}

function renderNewShellPopup(view, t, ls, shellTarget, connectedMachines, state) {
  const triggerEl = div()
    .id("shells-new-custom-btn")
    .h(24)
    .px(6)
    .flex()
    .items_center()
    .justify_center()
    .rounded(5)
    .bg(t.raised)
    .border_1()
    .border_color(ls.newMenuOpen ? t.accent : t.border)
    .text_size(10.5)
    .text_color(t.muted)
    .cursor_pointer()
    .hover((s) => s.bg(t.hover).text_color(t.foreground))
    .tooltip("Open a new shell on a chosen machine and folder")
    .on_mouse_down("left", (_e, evCx) => evCx.stop_propagation())
    .on_click((_e, evCx) => {
      if (checking()) return;
      ls.newMenuOpen = !ls.newMenuOpen;
      if (ls.newMenuOpen) {
        if (!ls.newFolder) {
          ls.newMachine = shellTarget.ok && !shellTarget.isLocal ? shellTarget.displayMachine : "local";
        } else if (ls.newMachine !== "local" && isMachineOffline(ls.newMachine, connectedMachines)) {
          ls.newMachine = "local";
        }
      }
      evCx?.notify?.();
    })
    .child(svg(iconPath("server")).size(11).text_color(t.muted));

  if (!ls.newMenuOpen) return triggerEl;

  const machineNames = collectMachines(connectedMachines, []).filter((m) => m !== SENTINELS.FILTER_ALL);
  if (!machineNames.includes("local")) machineNames.unshift("local");
  const visibleMachines = machineNames.slice(0, 6);
  const popupH = 166;

  const menuEl = v_flex()
    .id("shells-new-popup")
    .w(248)
    .h(popupH)
    .p(10)
    .gap(8)
    .rounded(8)
    .bg(t.popover)
    .border_1()
    .border_color(t.border)
    .shadow_md()
    .on_mouse_down("left", (_e, evCx) => evCx.stop_propagation())
    .on_mouse_down_out((_e, evCx) => {
      ls.newMenuOpen = false;
      evCx?.notify?.();
    })
    .child(div().text_size(11).font_semibold().text_color(t.foreground).child("Open shell on machine"))
    .child(
      h_flex()
        .flex_wrap()
        .gap(4)
        .children(
          visibleMachines.map((m) => {
            const offline = m !== "local" && isMachineOffline(m, connectedMachines);
            const active = ls.newMachine === m;
            return pill(
              t,
              `shells-new-mach-${m}`,
              offline ? `${m} (offline)` : m,
              active,
              offline
                ? null
                : (_e, evCx) => {
                    ls.newMachine = m;
                    if (!ls.newFolder && state?.config?.repos?.[m]) {
                      ls.newFolder = state.config.repos[m];
                    }
                    evCx?.notify?.();
                  },
              {
                px: 6,
                py: 2,
                textSize: 10,
                disabled: offline,
                tooltip: offline ? `Machine "${m}" is offline` : `Target machine ${m}`,
              },
            );
          }),
        ),
    )
    .child(
      div()
        .h(28)
        .px(8)
        .flex()
        .items_center()
        .rounded(6)
        .bg(t.background)
        .border_1()
        .border_color(ls.newFolderFocused ? t.accent : t.border)
        .child(Input.new(ls.newFolderInput).flex_1().text_size(11)),
    )
    .child(
      h_flex()
        .gap(6)
        .justify_end()
        .child(
          btn(t, "shells-new-popup-cancel", "Cancel", {
            h: 24,
            px: 8,
            textSize: 10.5,
            tooltip: "Cancel launching a custom shell",
            onClick: (_e, evCx) => {
              ls.newMenuOpen = false;
              evCx?.notify?.();
            },
          }),
        )
        .child(
          btn(t, "shells-new-popup-submit", "Open shell", {
            primary: true,
            h: 24,
            px: 10,
            textSize: 10.5,
            tooltip: `Start a new shell on ${ls.newMachine}`,
            onClick: (_e, evCx) => {
              if (checking()) return;
              const targetMachine = ls.newMachine || "local";
              const targetFolder = String(ls.newFolder || "").trim();
              ls.newMenuOpen = false;
              spawnCustomShellAndJump({ machine: targetMachine, folder: targetFolder }, view, evCx);
            },
          }),
        ),
    );

  return Popup.new("shells-new-popup-wrap", triggerEl)
    .anchor("bottom_left")
    .open(true)
    .content(menuEl);
}

function renderShellRowCwd(t, shell, canOpenRemote) {
  if (!shell.cwd) {
    return div()
      .text_size(10)
      .text_color(t.dim)
      .child("(no folder)");
  }
  if (!canOpenRemote) {
    return div()
      .min_w(0)
      .truncate()
      .text_size(10)
      .text_color(t.muted)
      .tooltip(shell.offline ? `Machine "${shell.machine}" is offline (${shell.cwd})` : shell.cwd)
      .child(shell.cwd);
  }
  return div()
    .id(`shells-row-cwd-${shell.address}`)
    .min_w(0)
    .truncate()
    .text_size(10)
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

function renderShellListRow(view, t, shell, allShells, { isSelected, isArmed }) {
  const canOpenRemote = !shell.isLocal && !shell.offline && Boolean(shell.machine);
  const statusColor = shell.offline ? t.blocked : shellStatusColor(t, shell.status);
  const rowTip = shell.offline
    ? `Inspect offline shell ${shell.label} on ${shell.machine}`
    : `Focus live shell ${shell.label} (${shell.address})`;
  const killTip = isArmed
    ? `Confirm terminating shell terminal ${shell.address}`
    : `Close shell terminal ${shell.address} (click twice to confirm)`;

  return v_flex()
    .id(`shells-row-${shell.address}`)
    .px(8)
    .py(7)
    .gap(4)
    .rounded(6)
    .border_1()
    .border_color(isSelected ? t.accent : (shell.offline ? `${t.blocked}44` : t.border))
    .bg(isSelected ? t.selected : t.surface)
    .cursor_pointer()
    .when(!isSelected, (el) => el.hover((s) => s.bg(t.hover)))
    .tooltip(rowTip)
    .on_click((_e, evCx) => selectShellInRoom(shell, view, evCx))
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(div().size(7).flex_none().rounded(4).bg(statusColor))
        .child(
          div()
            .flex_1()
            .min_w(0)
            .truncate()
            .text_size(11.5)
            .font_semibold()
            .text_color(t.foreground)
            .child(shell.label),
        )
        .child(
          div()
            .flex_none()
            .px(4)
            .py(1)
            .rounded(4)
            .bg(t.background)
            .border_1()
            .border_color(t.border)
            .text_size(9.5)
            .text_color(t.muted)
            .child(shell.shellName),
        )
        .child(
          div()
            .flex_none()
            .px(4)
            .py(1)
            .rounded(4)
            .bg(shell.offline ? `${t.blocked}1A` : t.raised)
            .border_1()
            .border_color(shell.offline ? `${t.blocked}55` : t.border)
            .text_size(9.5)
            .text_color(shell.offline ? t.blocked : t.muted)
            .child(shell.offline ? `${shell.machine} (offline)` : shell.machine),
        ),
    )
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(div().flex_1().min_w(0).child(renderShellRowCwd(t, shell, canOpenRemote)))
        .child(
          btn(t, `shells-row-stop-${shell.address}`, isArmed ? "Confirm stop?" : "Stop", {
            danger: isArmed,
            h: 20,
            px: 6,
            textSize: 9.5,
            stopMouseDown: true,
            tooltip: killTip,
            onClick: (_e, evCx) => {
              evCx?.stop_propagation?.();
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
    )
    .when(Boolean(shell.ownerName) && !shell.matchesAgent, (el) =>
      el.child(
        div()
          .text_size(9.5)
          .text_color(t.dim)
          .truncate()
          .child(`Agent: ${shell.ownerName}`),
      ),
    );
}

function renderMachineFilterControl(t, ls, machineOptions, allShells) {
  if (machineOptions.length <= 1) return null;
  if (machineOptions.length <= 7) {
    return h_flex()
      .id("shells-machine-filters")
      .flex_none()
      .flex_wrap()
      .gap(4)
      .children(
        machineOptions.map((m) => {
          const isAll = m === SENTINELS.FILTER_ALL;
          const offline = !isAll && allShells.some((s) => s.machine === m && s.offline);
          const active = ls.machineFilter === m;
          const label = isAll ? "All" : (offline ? `${m} (off)` : m);
          return pill(
            t,
            `shells-machine-pill-${m}`,
            label,
            active,
            (_e, evCx) => {
              ls.machineFilter = m;
              evCx?.notify?.();
            },
            {
              px: 6,
              py: 2,
              textSize: 10,
              tooltip: isAll ? "Show shells from all machines" : `Filter shells to machine ${m}`,
            },
          );
        }),
      );
  }
  return renderDropdown(t, {
    id: "shells-machine-dropdown",
    open: Boolean(ls.machineMenuOpen),
    onOpenChange: (next, evCx) => {
      ls.machineMenuOpen = Boolean(next);
      evCx?.notify?.();
    },
    triggerPrefix: "Host:",
    triggerLabel: ls.machineFilter === SENTINELS.FILTER_ALL ? "All" : ls.machineFilter,
    triggerWidth: "full",
    compact: true,
    width: 228,
    tooltip: "Filter shells by host machine",
    sections: [
      {
        heading: "MACHINES",
        items: machineOptions.map((m) => ({
          value: m,
          label: m === SENTINELS.FILTER_ALL ? "All machines" : m,
          active: ls.machineFilter === m,
          tooltip: m === SENTINELS.FILTER_ALL ? "Show shells from all machines" : `Filter to ${m}`,
          onSelect: (evCx) => {
            ls.machineFilter = m;
            evCx?.notify?.();
          },
        })),
      },
    ],
  });
}

function renderShellsListToolbar(view, t, ls, shellData, agentCtx, connectedMachines, machineOptions, state) {
  const currentGroupLabel = GROUP_OPTIONS.find((g) => g.value === ls.groupBy)?.label || "Agent";
  const newTarget = resolveShellRoomNewTarget(agentCtx, state, connectedMachines, shellData.shellTarget);
  const newShellTip = newTarget.tooltip;

  return v_flex()
    .id("shells-list-toolbar")
    .flex_none()
    .p(8)
    .gap(6)
    .border_b(1)
    .border_color(t.border)
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(div().text_size(11).font_semibold().text_color(t.dim).child("SHELLS"))
        .child(
          div()
            .id("shells-list-count")
            .px(5)
            .py(1)
            .rounded(4)
            .bg(t.raised)
            .text_size(10)
            .font_semibold()
            .text_color(t.muted)
            .child(String(shellData.total)),
        )
        .child(div().flex_1())
        .child(
          btn(t, "shells-new-btn", "+ New", {
            primary: true,
            h: 24,
            px: 8,
            textSize: 10.5,
            stopMouseDown: true,
            tooltip: newShellTip,
            onClick: (_e, evCx) => {
              if (checking()) return;
              spawnAgentShellAndJump(agentCtx, state, view, evCx, { fallbackToLocal: true });
            },
          }),
        )
        .child(renderNewShellPopup(view, t, ls, shellData.shellTarget, connectedMachines, state)),
    )
    .child(
      h_flex()
        .id("shells-search-box")
        .h(28)
        .px(8)
        .gap(6)
        .items_center()
        .rounded(6)
        .bg(t.background)
        .border_1()
        .border_color(ls.searchFocused ? t.accent : t.border)
        .child(svg(iconPath("search")).size(11).flex_none().text_color(t.dim))
        .child(Input.new(ls.searchInput).flex_1().text_size(11))
        .when(Boolean(ls.searchText), (el) =>
          el.child(
            div()
              .id("shells-search-clear")
              .px(4)
              .py(1)
              .rounded(4)
              .text_size(10)
              .text_color(t.muted)
              .cursor_pointer()
              .hover((s) => s.bg(t.hover).text_color(t.foreground))
              .tooltip("Clear shell search filter")
              .on_click((_e, evCx) => {
                ls.searchText = "";
                ls.searchInput?.set_value?.("");
                evCx?.notify?.();
              })
              .child("x"),
          ),
        ),
    )
    .child(renderMachineFilterControl(t, ls, machineOptions, shellData.all))
    .child(
      renderDropdown(t, {
        id: "shells-group-dropdown",
        open: Boolean(ls.groupMenuOpen),
        onOpenChange: (next, evCx) => {
          ls.groupMenuOpen = Boolean(next);
          evCx?.notify?.();
        },
        triggerPrefix: "Group:",
        triggerLabel: currentGroupLabel,
        triggerWidth: "full",
        compact: true,
        width: 236,
        tooltip: `Group shells (current: ${currentGroupLabel})`,
        sections: [
          {
            heading: "GROUP SHELLS BY",
            items: GROUP_OPTIONS.map((opt) => ({
              ...opt,
              active: ls.groupBy === opt.value,
              onSelect: (evCx) => {
                ls.groupBy = opt.value;
                evCx?.notify?.();
              },
            })),
          },
        ],
      }),
    );
}

function renderShellsListBody(view, t, sections, shellData, selectedShell, confirmKillAddr, hasVisible, visibleOrder) {
  return v_flex()
    .id("shells-list-scroll")
    .flex_1()
    .min_h(0)
    .p(8)
    .gap(10)
    .overflow_y_scrollbar()
    .when(!hasVisible, (el) =>
      el.child(
        div()
          .id("shells-list-empty")
          .p(10)
          .rounded(6)
          .bg(t.surface)
          .border_1()
          .border_color(t.border)
          .text_size(11)
          .text_color(t.muted)
          .child(
            shellData.total === 0
              ? "No live shells open. Click + New above to start one."
              : "No live shells match the current filter.",
          ),
      ),
    )
    .children(
      sections.map((sec) =>
        v_flex()
          .id(`shells-section-${sec.id}`)
          .gap(5)
          .child(
            h_flex()
              .gap(5)
              .items_center()
              .child(
                div()
                  .text_size(10)
                  .font_semibold()
                  .text_color(sec.offline ? t.blocked : t.dim)
                  .child(sec.title),
              )
              .child(div().text_size(10).text_color(t.dim).child(String(sec.shells.length))),
          )
          .children(
            sec.shells.map((s) =>
              renderShellListRow(view, t, s, visibleOrder, {
                isSelected: Boolean(selectedShell && selectedShell.address === s.address),
                isArmed: confirmKillAddr === s.address,
              }),
            ),
          ),
      ),
    );
}

export function renderShellsList(view, _cx, t, state) {
  const ls = ensureShellsListState(view);
  const allTerms = terminals() || [];
  const liveAgents = agents() || [];
  const focusedInfo = focused();
  const connectedMachines = machines();
  const fleetIndexes = resolveFleetIndexes(view, state, liveAgents, allTerms, focusedInfo);
  const agentCtx = getRoomAgentContext(state, view, { liveAgents, allTerms, focusedInfo, fleetIndexes });
  const shellData = collectRoomShells(agentCtx, state, allTerms, connectedMachines, {
    agentCards: fleetIndexes.cards,
    fleetIndexes,
  });
  const selectedShell = resolveSelectedShell(shellData.all, shared(SHARED_KEYS.SELECTED_SHELL));
  const machineOptions = collectShellMachines(shellData.all);
  if (ls.machineFilter !== SENTINELS.FILTER_ALL && !machineOptions.includes(ls.machineFilter)) {
    ls.machineFilter = SENTINELS.FILTER_ALL;
  }

  const filtered = filterShells(shellData.all, {
    query: ls.searchText,
    machineFilter: ls.machineFilter,
  });
  const sections = groupShells(filtered, ls.groupBy, agentCtx);
  const orderedVisible = sections.flatMap((sec) => sec.shells);
  const confirmKillAddr = getConfirmKillAddr(view);

  return v_flex()
    .id("shells-list-root")
    .size_full()
    .min_h(0)
    .bg(t.chrome)
    .border_1()
    .border_color(t.border)
    .rounded(10)
    .text_color(t.foreground)
    .on_key_down((e, evCx) => {
      if (ls.searchFocused || ls.newFolderFocused || orderedVisible.length === 0) return;
      const curIdx = selectedShell ? orderedVisible.findIndex((s) => s.address === selectedShell.address) : 0;
      if (e.key === "down" || e.key === "j") {
        const next = orderedVisible[Math.min(orderedVisible.length - 1, Math.max(0, curIdx) + 1)];
        if (next) selectShellInRoom(next, view, evCx);
        evCx.stop_propagation();
      } else if (e.key === "up" || e.key === "k") {
        const prev = orderedVisible[Math.max(0, (curIdx < 0 ? 0 : curIdx) - 1)];
        if (prev) selectShellInRoom(prev, view, evCx);
        evCx.stop_propagation();
      } else if (e.key === "enter" && selectedShell) {
        selectShellInRoom(selectedShell, view, evCx);
        evCx.stop_propagation();
      }
    })
    .child(renderShellsListToolbar(view, t, ls, shellData, agentCtx, connectedMachines, machineOptions, state))
    .child(renderShellsListBody(view, t, sections, shellData, selectedShell, confirmKillAddr, orderedVisible.length > 0, orderedVisible));
}
