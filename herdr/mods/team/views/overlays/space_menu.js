// Canonical pointer popup for one Herdr Space: Resume active tab, Quick tab (unmanaged)
// native launches, and Managed Flock launch dialogs prefilled for the space.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking, closeOverlay, openOverlay, props } from "herdr";
import { iconPath, truncateText } from "../helpers.js";
import {
  fetchKnownAgentsCached,
  getKnownAgentsState,
  getLastHarness,
  launchTabInSpace,
  listInstalledAgents,
  openManagedLaunchForSpace,
  resumeSpace,
  shortLabel,
} from "../helpers/place_launch.js";
import { sanitizeSpaceGroupId, spaceFolderLabel } from "../helpers/space_index.js";

const SPACE_MENU_WIDTH = 260;
const MENU_ROW_H = 26;
const MENU_HEADING_H = 20;
const MENU_DIVIDER_H = 7;
const MENU_HEADER_H = 46;
const MENU_PAD_H = 16;
const MENU_ERROR_H = 44;
const MAX_MENU_AGENTS = 6;
// Fixed-height agent list: up to MAX_MENU_AGENTS rows, or one status row while loading.
const AGENT_LIST_H = MAX_MENU_AGENTS * MENU_ROW_H;

const MANAGED_ACTIONS = Object.freeze([
  Object.freeze({ kind: "spawn-agent", icon: "plus", label: "Spawn Flock agent...", tip: "Open Spawn Agent prefilled with this space's machine and folder (managed by team-hub)" }),
  Object.freeze({ kind: "load-team", icon: "teams", label: "Load team here...", tip: "Open Load Team Preset prefilled with this space's machine and folder (managed by team-hub)" }),
  Object.freeze({ kind: "create-temp", icon: "agents", label: "Create temp agent...", tip: "Open Create Temp Agent prefilled with this space's machine and folder (managed by team-hub)" }),
]);

function orderedInstalledAgents(client, machine) {
  const st = getKnownAgentsState(client, machine);
  const installed = listInstalledAgents(st.items);
  const last = getLastHarness(machine);
  if (last) {
    const idx = installed.findIndex((it) => it.key === last.key);
    if (idx > 0) installed.unshift(installed.splice(idx, 1)[0]);
  }
  return { status: st.status, agents: installed.slice(0, MAX_MENU_AGENTS), lastKey: last?.key || "" };
}

// Height never depends on discovery state: agents loading after open can never clip the
// Managed Flock rows, and an inline error always has headroom.
const SPACE_MENU_HEIGHT = MENU_PAD_H + MENU_HEADER_H + 3 * MENU_DIVIDER_H + 2 * MENU_HEADING_H +
  (2 + MANAGED_ACTIONS.length) * MENU_ROW_H + AGENT_LIST_H + MENU_ERROR_H;

// Opens the shared space-menu popup at the pointer for a SpaceEntry from space_index.js.
export function openSpaceMenu(spaceEntry) {
  if (checking() || !spaceEntry || !spaceEntry.id) return false;
  openOverlay({
    mod: "team",
    kind: "popup",
    at: "pointer",
    width: SPACE_MENU_WIDTH,
    height: SPACE_MENU_HEIGHT,
    props: { role: "overlay", overlayKind: "space-menu", spaceEntry: { ...spaceEntry } },
  });
  return true;
}

export function initSpaceMenuOverlayState(_p, _cx, view) {
  view?.handle?.focus?.();
  return { kind: "space-menu", error: "" };
}

export function mountSpaceMenuOverlay(view, p, cx) {
  const entry = p?.spaceEntry;
  if (checking() || !entry?.id) return null;
  fetchKnownAgentsCached(view?.client, entry.machine, cx);
  return null;
}

function menuRow(t, { id, icon, label, enabled, tooltip, onClick }) {
  return h_flex()
    .id(id)
    .h(MENU_ROW_H)
    .px(8)
    .gap(8)
    .items_center()
    .rounded(6)
    .text_size(12)
    .text_color(enabled ? t.foreground : t.dim)
    .tooltip(tooltip)
    .when(!enabled, (el) => el.opacity(0.55))
    .when(enabled, (el) => el.cursor_pointer().hover((s) => s.bg(t.hover)).on_click(onClick))
    .child(svg(iconPath(icon)).size(13).flex_none().text_color(enabled ? t.muted : t.dim))
    .child(div().flex_1().min_w(0).truncate().child(label));
}

function sectionHeading(t, id, label) {
  return div().id(id).px(8).pt(2).h(MENU_HEADING_H).text_size(10).font_semibold().text_color(t.dim).child(label);
}

function renderMenuHeader(t, entry) {
  const folderText = spaceFolderLabel(entry);
  return v_flex()
    .id("ov-space-menu-header")
    .px(8)
    .py(4)
    .gap(1)
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(div().flex_1().min_w(0).truncate().text_size(12).font_semibold().text_color(t.foreground).child(entry.name || entry.id))
        .when(Boolean(entry.isRemote), (el) =>
          el.child(div().flex_none().px(4).rounded(3).bg(t.raised).border_1().border_color(t.border).text_size(9.5).text_color(t.muted).child(shortLabel(entry.machine, "local"))),
        ),
    )
    .child(div().truncate().text_size(10.5).text_color(t.dim).child(truncateText(folderText, 60)));
}

function renderQuickTabRows(view, t, entry, ov, closeMenu) {
  const ready = Boolean(entry.ready);
  const notReady = entry.offlineReason || "Space machine is not ready";
  const spaceName = entry.name || entry.id;
  const launch = (evCx, opts) => {
    if (checking()) return;
    const res = launchTabInSpace(view, evCx, entry, opts);
    if (!res?.ok) {
      ov.error = res?.reason || "Tab launch failed";
      evCx?.notify?.();
      return;
    }
    closeMenu();
  };
  const rows = [
    menuRow(t, {
      id: "ov-space-menu-shell",
      icon: "shells",
      label: "Open shell here",
      enabled: ready,
      tooltip: ready ? `Open a new unmanaged shell tab in ${spaceName}` : `Shell unavailable: ${notReady}`,
      onClick: (_e, evCx) => launch(evCx, { kind: "shell" }),
    }),
  ];
  const known = orderedInstalledAgents(view?.client, entry.machine);
  let statusText = "";
  if (known.status === "unavailable") statusText = "Agent discovery unavailable";
  else if (known.status === "error") statusText = "Agent discovery failed";
  else if (known.status !== "ready") statusText = "Checking agents...";
  else if (known.agents.length === 0) statusText = "No installed agents found";
  const agentRows = known.agents.map((agent, idx) => {
    const name = shortLabel(agent.name, agent.key);
    return menuRow(t, {
      id: `ov-space-menu-agent-${idx}-${sanitizeSpaceGroupId(agent.key)}`,
      icon: "agents",
      label: agent.key === known.lastKey ? `${name} (last used)` : name,
      enabled: ready,
      tooltip: ready ? `Start ${name} in a new unmanaged tab in ${spaceName}` : `Agent launch unavailable: ${notReady}`,
      onClick: (_e, evCx) => launch(evCx, { kind: "agent", harness: agent, argv: agent.run }),
    });
  });
  if (statusText) {
    agentRows.push(div().id("ov-space-menu-agents-status").px(8).h(MENU_ROW_H).flex().items_center().text_size(11).text_color(t.dim).child(statusText));
  }
  rows.push(v_flex().id("ov-space-menu-agents").flex_none().h(AGENT_LIST_H).overflow_y_scrollbar().children(agentRows));
  return rows;
}

function renderManagedRows(t, entry, state, closeMenu) {
  let reason = "";
  if (!state?.hubOnline) reason = state?.offlineReason || "team-hub is offline";
  else if (!entry.ready) reason = entry.offlineReason || "Space machine is not ready";
  return MANAGED_ACTIONS.map((action) =>
    menuRow(t, {
      id: `ov-space-menu-${action.kind}`,
      icon: action.icon,
      label: action.label,
      enabled: !reason,
      tooltip: reason ? `Unavailable: ${reason}` : action.tip,
      onClick: () => {
        if (checking()) return;
        if (openManagedLaunchForSpace(action.kind, entry)) closeMenu();
      },
    }),
  );
}

export function renderSpaceMenuOverlay(view, _cx, t, state, ov) {
  const p = props() || {};
  const ovId = p.overlay;
  const entry = p.spaceEntry && typeof p.spaceEntry === "object" && p.spaceEntry.id ? p.spaceEntry : null;
  const closeMenu = () => {
    if (ovId) closeOverlay(ovId);
  };
  const divider = () => div().mx(4).my(3).h(1).bg(t.border);
  const root = v_flex()
    .id("ov-space-menu-root")
    .track_focus(view.handle)
    .on_key_down((e, evCx) => {
      if (e.key === "escape") {
        closeMenu();
        evCx.stop_propagation();
      }
    })
    .w(SPACE_MENU_WIDTH)
    .h(SPACE_MENU_HEIGHT)
    .p(6)
    .bg(t.popover)
    .text_color(t.foreground);
  if (!entry) return root.child(div().p(8).text_size(11.5).text_color(t.muted).child("Herdr Space unavailable."));

  const canResume = Boolean(entry.activeTerminalAddr);
  return root
    .child(renderMenuHeader(t, entry))
    .child(divider())
    .child(
      menuRow(t, {
        id: "ov-space-menu-resume",
        icon: "room",
        label: "Resume active tab",
        enabled: canResume,
        tooltip: canResume
          ? `Focus the active tab terminal of ${entry.name || entry.id} without starting anything`
          : "No live terminal in this space's active tab",
        onClick: (_e, evCx) => {
          if (checking()) return;
          const res = resumeSpace(view, evCx, entry, state);
          if (res?.ok) closeMenu();
        },
      }),
    )
    .child(divider())
    .child(sectionHeading(t, "ov-space-menu-quick-heading", "Quick tab (unmanaged)"))
    .children(renderQuickTabRows(view, t, entry, ov, closeMenu))
    .child(divider())
    .child(sectionHeading(t, "ov-space-menu-managed-heading", "Managed Flock"))
    .children(renderManagedRows(t, entry, state, closeMenu))
    .when(Boolean(ov?.error), (el) =>
      el.child(div().id("ov-space-menu-error").mx(6).mt(4).p(6).rounded(5).bg(t.blocked + "18").text_size(10.5).text_color(t.blocked).child(ov.error)),
    );
}
