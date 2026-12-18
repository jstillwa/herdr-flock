// Split Spaces quick-launch trigger beside Add agent with a fixed-height searchable popup
// listing every open Herdr Space (resume, + [LastHarness], + Shell, and ... -> space-menu).

import { div, svg } from "gpui-kit";
import { v_flex, h_flex, Popup } from "gpui-base";
import { checking } from "herdr";
import { SENTINELS } from "../../constants.js";
import { iconPath, truncateText } from "../helpers.js";
import { clearDropdownSearch, createDropdownSearchState, renderSearchInputBox } from "../dropdown.js";
import {
  fetchKnownAgentsCached,
  getLastHarness,
  launchTabInSpace,
  resolveKnownAgentHarness,
  resumeSpace,
  shortLabel,
} from "../helpers/place_launch.js";
import { spaceEntryMatchesQuery, spaceFolderLabel, spaceStatusColor, spaceTabWord } from "../helpers/space_index.js";
import { openSpaceMenu } from "../overlays/space_menu.js";

const SPACES_LAUNCHER_MAX_ROWS = 20;
const POPUP_WIDTH = 348;
const ROW_H = 40;
const MAX_LIST_H = 260;

export function initSpacesLauncherState(view) {
  view.spacesLauncherOpen = false;
  view.spacesLauncherSearch = createDropdownSearchState({ placeholder: "Search open spaces..." });
}

// Opens the popup and loads knownAgents only for the filtered (or local) machine; remote
// machines load on demand from space-menu.
export function openSpacesLauncher(view, cx, { machineFilter = SENTINELS.FILTER_ALL } = {}) {
  if (checking() || !view) return;
  const machine = machineFilter && machineFilter !== SENTINELS.FILTER_ALL ? machineFilter : "local";
  view.spacesLauncherOpen = true;
  view.spacesLauncherSearch?.input?.focus?.();
  fetchKnownAgentsCached(view.client, machine, cx);
  cx?.notify?.();
}

function closeSpacesLauncher(view, cx) {
  if (!view) return;
  view.spacesLauncherOpen = false;
  if (view.spacesLauncherSearch) clearDropdownSearch(view.spacesLauncherSearch, null, null, cx);
  cx?.notify?.();
}

function smallButton(t, { id, label, enabled, tooltip, onClick }) {
  return div()
    .id(id)
    .flex_none()
    .h(22)
    .px(6)
    .flex()
    .items_center()
    .rounded(5)
    .border_1()
    .border_color(t.border)
    .bg(t.surface)
    .text_size(10.5)
    .font_medium()
    .text_color(enabled ? t.foreground : t.dim)
    .tooltip(tooltip)
    .when(!enabled, (el) => el.opacity(0.5))
    .when(enabled, (el) =>
      el.cursor_pointer().hover((s) => s.bg(t.hover).border_color(t.accent)).on_click((_e, evCx) => {
        evCx?.stop_propagation?.();
        if (checking()) return;
        onClick(evCx);
      }),
    )
    .child(label);
}

function renderLauncherRow(view, t, entry) {
  const rowId = `team-spaces-launcher-row-${entry.safeId}`;
  const spaceName = entry.name || entry.id;
  const notReady = entry.offlineReason || "Space machine is not ready";
  const last = getLastHarness(entry.machine);
  const folderText = spaceFolderLabel(entry);
  const tabWord = spaceTabWord(entry);
  const dotColor = spaceStatusColor(t, entry, t.done);

  const resumeRegion = v_flex()
    .id(`${rowId}-resume`)
    .flex_1()
    .min_w(0)
    .px(4)
    .py(2)
    .gap(1)
    .rounded(5)
    .cursor_pointer()
    .hover((s) => s.bg(t.hover))
    .tooltip(`Resume the active tab of Herdr Space ${spaceName} (never starts a process)`)
    .on_click((_e, evCx) => {
      if (checking()) return;
      closeSpacesLauncher(view, evCx);
      resumeSpace(view, evCx, entry, view?.client?.state || null);
    })
    .child(
      h_flex()
        .min_w(0)
        .gap(5)
        .items_center()
        .child(div().size(6).flex_none().rounded(3).bg(dotColor))
        .child(div().min_w(0).truncate().text_size(11.5).font_medium().text_color(t.foreground).child(spaceName))
        .when(Boolean(entry.isRemote), (el) =>
          el.child(div().flex_none().px(4).rounded(3).bg(t.raised).border_1().border_color(t.border).text_size(9).text_color(t.muted).child(shortLabel(entry.machine, "local"))),
        )
        .child(div().flex_none().text_size(9.5).text_color(t.dim).child(tabWord)),
    )
    .child(div().min_w(0).truncate().text_size(9.5).text_color(t.muted).child(truncateText(folderText, 48)));

  return h_flex()
    .id(rowId)
    .flex_none()
    .h(ROW_H)
    .px(2)
    .gap(4)
    .items_center()
    .rounded(6)
    .child(resumeRegion)
    .when(Boolean(last), (el) =>
      el.child(
        smallButton(t, {
          id: `${rowId}-harness`,
          label: `+ ${last.name}`,
          enabled: entry.ready,
          tooltip: entry.ready
            ? `Quick tab (unmanaged): start ${last.name} in ${spaceName}`
            : `Launch unavailable: ${notReady}`,
          onClick: (evCx) => {
            closeSpacesLauncher(view, evCx);
            const harness = resolveKnownAgentHarness(view?.client, entry.machine, last.key);
            if (!harness) {
              openSpaceMenu(entry);
              return;
            }
            launchTabInSpace(view, evCx, entry, { kind: "agent", harness, argv: harness.argv });
          },
        }),
      ),
    )
    .child(
      smallButton(t, {
        id: `${rowId}-shell`,
        label: "+ Shell",
        enabled: entry.ready,
        tooltip: entry.ready ? `Quick tab (unmanaged): open a shell tab in ${spaceName}` : `Shell unavailable: ${notReady}`,
        onClick: (evCx) => {
          closeSpacesLauncher(view, evCx);
          launchTabInSpace(view, evCx, entry, { kind: "shell" });
        },
      }),
    )
    .child(
      smallButton(t, {
        id: `${rowId}-more`,
        label: "...",
        enabled: true,
        tooltip: `More actions for ${spaceName}: installed agents and Managed Flock launches`,
        onClick: (evCx) => {
          closeSpacesLauncher(view, evCx);
          openSpaceMenu(entry);
        },
      }),
    );
}

function renderLauncherMenu(view, t, spaceEntryIndex) {
  const query = String(view.spacesLauncherSearch?.value || "");
  const entries = Array.isArray(spaceEntryIndex?.entries) ? spaceEntryIndex.entries : [];
  const filtered = query ? entries.filter((e) => spaceEntryMatchesQuery(e, query)) : entries;
  const shown = filtered.slice(0, SPACES_LAUNCHER_MAX_ROWS);
  const hiddenCount = filtered.length - shown.length;
  const listHeight = Math.min(MAX_LIST_H, Math.max(44, shown.length * (ROW_H + 2) + 8));
  return v_flex()
    .id("team-spaces-launcher-menu")
    .w(POPUP_WIDTH)
    .rounded(8)
    .border_1()
    .border_color(t.border)
    .bg(t.raised)
    .shadow_lg()
    .text_color(t.foreground)
    .on_mouse_down_out((_e, evCx) => closeSpacesLauncher(view, evCx))
    .on_key_down((e, evCx) => {
      if (String(e?.key || "").toLowerCase() === "escape") {
        closeSpacesLauncher(view, evCx);
        evCx?.stop_propagation?.();
      }
    })
    .child(renderSearchInputBox(t, "team-spaces-launcher-search", view.spacesLauncherSearch?.input, { margin: 6, mb: 2 }))
    .child(
      v_flex()
        .id("team-spaces-launcher-scroll")
        .h(listHeight)
        .p(4)
        .gap(2)
        .overflow_y_scrollbar()
        .when(shown.length === 0, (el) =>
          el.child(div().id("team-spaces-launcher-empty").p(10).text_size(11).text_color(t.dim).child(entries.length === 0 ? "No open Herdr Spaces" : "No spaces match")),
        )
        .children(shown.map((entry) => renderLauncherRow(view, t, entry))),
    )
    .when(hiddenCount > 0, (el) =>
      el.child(
        div()
          .id("team-spaces-launcher-more-hint")
          .flex_none()
          .px(10)
          .py(4)
          .border_t(1)
          .border_color(t.border)
          .text_size(10)
          .text_color(t.dim)
          .child(`Type to filter ${hiddenCount} more spaces...`),
      ),
    );
}

export function renderSpacesLauncher(view, t, { spaceEntryIndex = null, machineFilter = SENTINELS.FILTER_ALL } = {}) {
  const isOpen = Boolean(view?.spacesLauncherOpen);
  // Right half of the Add agent split button (sidebar/nav.js): 28px wide, joined by a left border.
  const trigger = h_flex()
    .id("team-btn-spaces-launcher")
    .flex_none()
    .w(28)
    .h(26)
    .gap(2)
    .items_center()
    .justify_center()
    .border_l(1)
    .border_color(isOpen ? t.accent : t.border)
    .bg(isOpen ? t.hover : t.raised)
    .text_color(t.foreground)
    .cursor_pointer()
    .hover((s) => s.bg(t.hover))
    .tooltip("Spaces: resume or quick-launch a shell or agent tab in any open Herdr Space (works offline)")
    .on_click((_e, evCx) => {
      if (checking()) return;
      if (view?.spacesLauncherOpen) closeSpacesLauncher(view, evCx);
      else openSpacesLauncher(view, evCx, { machineFilter });
    })
    .child(svg(iconPath("shells")).size(12).flex_none().text_color(t.muted))
    .child(div().flex_none().text_size(9.5).text_color(t.dim).child(isOpen ? "^" : "v"));
  const popup = Popup.new("team-spaces-launcher-popup", trigger).anchor("bottom_left");
  if (!isOpen || !view) return popup;
  return popup.content(renderLauncherMenu(view, t, spaceEntryIndex));
}
