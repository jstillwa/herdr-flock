// Dynamic Omnibar overlay UI shell, keyboard navigation, and suggestion list.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex, Input, InputState } from "gpui-base";
import {
  agents,
  closeOverlay,
  focused,
  machines,
  openOverlay,
  props,
  terminals,
} from "herdr";
import { btn, bindField } from "../ui.js";
import {
  buildTargetFromCard,
  getSelectedAgentsSet,
  iconPath,
  isCardSelected,
} from "../helpers.js";
import { resolveFleetIndexes } from "../helpers/fleet_indexes.js";
import {
  parseOmnibarQuery,
  buildOmnibarSuggestions,
  executeOmnibarAction,
} from "../helpers/omnibar_commands.js";
import { requestTabHarnessDiscovery } from "../helpers/omnibar_places.js";
import { overlayShell } from "./shell.js";

export { parseOmnibarQuery, buildOmnibarSuggestions, executeOmnibarAction };

// `tab HARNESS` needs the knownAgents cache: deferred, cached, checking()-guarded discovery.
function requestOmnibarHarnessDiscovery(view, cx, query, suggestions = []) {
  requestTabHarnessDiscovery(view?.client, cx, parseOmnibarQuery(query), suggestions);
}

export function initOmnibarOverlayState(p, cx, view) {
  const ov = {
    kind: "omnibar",
    query: String(p?.initialQuery || ""),
    selectedIndex: 0,
    busy: false,
    error: "",
  };
  ov.queryInput = bindField(
    ov,
    "query",
    InputState.new({
      value: ov.query,
      placeholder: "send <agent> <msg> | open <bead|agent> | stop <agent> | spawn <profile> [on <bead>] | tab [shell|agent] <space> | view <name>",
    }),
    {
      onChange: (next, _state, evCx) => {
        ov.selectedIndex = 0;
        ov.error = "";
        requestOmnibarHarnessDiscovery(view, evCx, next);
      },
    },
  );
  ov.queryInput.focus();
  if (/^tab\s/i.test(ov.query)) requestOmnibarHarnessDiscovery(view, cx, ov.query);
  return ov;
}

// One FFI snapshot per frame; the pure suggestion builders never schedule discovery themselves.
function collectOmnibarSuggestions(view, cx, state, query) {
  const liveAgents = agents() || [];
  const allTerms = terminals() || [];
  const focusedInfo = focused();
  const fleetIndexes = resolveFleetIndexes(view, state, liveAgents, allTerms, focusedInfo);
  const suggestions = buildOmnibarSuggestions(query, state, {
    liveAgents, allTerminals: allTerms, focusedInfo, connectedMachines: machines() || [], fleetIndexes, view,
  });
  requestOmnibarHarnessDiscovery(view, cx, query, suggestions);
  return suggestions;
}

export function renderOmnibarOverlay(view, _cx, t, state, ov) {
  const ovId = props()?.overlay;
  const suggestions = collectOmnibarSuggestions(view, _cx, state, ov.query);
  const selectedIdx = suggestions.length > 0
    ? Math.max(0, Math.min(suggestions.length - 1, Number(ov.selectedIndex) || 0))
    : -1;
  const selectedItem = selectedIdx >= 0 ? suggestions[selectedIdx] : null;
  const selectedCount = getSelectedAgentsSet().size;

  const onKeyDown = (e, evCx) => {
    const key = String(e?.key || "").toLowerCase();
    if (key === "escape" && ovId) {
      closeOverlay(ovId);
      evCx.stop_propagation();
      return;
    }
    if (key === "down" || (key === "n" && e?.modifiers?.control)) {
      if (suggestions.length > 0) {
        ov.selectedIndex = (selectedIdx + 1) % suggestions.length;
        evCx.stop_propagation();
        evCx.notify();
      }
      return;
    }
    if (key === "up" || (key === "p" && e?.modifiers?.control)) {
      if (suggestions.length > 0) {
        ov.selectedIndex = (selectedIdx - 1 + suggestions.length) % suggestions.length;
        evCx.stop_propagation();
        evCx.notify();
      }
      return;
    }
    if (key === "tab" && selectedItem?.fillText) {
      ov.query = selectedItem.fillText;
      ov.selectedIndex = 0;
      if (ov.queryInput && ov.queryInput.value() !== ov.query) {
        ov.queryInput.set_value(ov.query);
      }
      ov.queryInput?.focus?.();
      evCx.stop_propagation();
      evCx.notify();
      return;
    }
    if (key === "enter" && selectedItem) {
      evCx.stop_propagation();
      executeOmnibarAction(view, evCx, selectedItem, { overlayId: ovId, state });
    }
  };

  const body = v_flex()
    .id("ov-omnibar-body")
    .flex_1()
    .min_h(0)
    .gap(8)
    .on_key_down(onKeyDown)
    .child(
      h_flex()
        .id("ov-omnibar-input-wrap")
        .h(36)
        .px(10)
        .gap(8)
        .items_center()
        .rounded(8)
        .border_1()
        .border_color(t.accent)
        .bg(t.background)
        .child(svg(iconPath("search")).size(14).flex_none().text_color(t.accent))
        .child(Input.new(ov.queryInput).flex_1().min_w(0).text_size(13).text_color(t.foreground)),
    )
    .when(Boolean(ov.error), (el) =>
      el.child(
        div()
          .id("ov-omnibar-error")
          .p(7)
          .rounded(6)
          .bg(t.blocked + "18")
          .text_size(11)
          .text_color(t.blocked)
          .child(ov.error),
      ),
    )
    .child(
      v_flex()
        .id("ov-omnibar-list")
        .flex_1()
        .min_h(0)
        .gap(4)
        .overflow_y_scrollbar()
        .when(suggestions.length === 0, (el) =>
          el.child(
            div()
              .id("ov-omnibar-empty")
              .p(12)
              .rounded(7)
              .bg(t.surface)
              .border_1()
              .border_color(t.border)
              .text_size(11.5)
              .text_color(t.dim)
              .child("No matching targets or commands."),
          ),
        )
        .children(
          suggestions.map((item, idx) => {
            const active = idx === selectedIdx;
            return h_flex()
              .id(`ov-omnibar-item-${idx}`)
              .flex_none()
              .px(10)
              .py(7)
              .gap(8)
              .items_center()
              .rounded(7)
              .border_1()
              .border_color(active ? t.accent : t.border)
              .bg(active ? t.selected : t.surface)
              .cursor_pointer()
              .hover((s) => s.bg(t.hover))
              .tooltip(`Run: ${item.title}`)
              .on_click((_e, evCx) => executeOmnibarAction(view, evCx, item, { overlayId: ovId, state }))
              .child(
                div()
                  .px(5)
                  .py(1)
                  .flex_none()
                  .rounded(4)
                  .bg(t.accent + "22")
                  .text_size(9.5)
                  .font_semibold()
                  .text_color(t.accent)
                  .child(item.badge),
              )
              .child(
                v_flex()
                  .flex_1()
                  .min_w(0)
                  .gap(1)
                  .child(div().truncate().text_size(12).font_semibold().text_color(t.foreground).child(item.title))
                  .child(div().truncate().text_size(10.5).text_color(t.muted).child(item.subtitle)),
              );
          }),
        ),
    );

  const footer = h_flex()
    .flex_none()
    .justify_between()
    .items_center()
    .child(
      div()
        .text_size(10.5)
        .text_color(t.dim)
        .child("Up/Down select | Tab complete | Enter run | Esc close"),
    )
    .child(
      h_flex()
        .gap(6)
        .when(selectedCount > 0, (el) =>
          el.child(
            btn(t, "ov-omnibar-batch-steer", `Batch steer (${selectedCount})`, {
              px: 8,
              py: 4,
              textSize: 10.5,
              tooltip: "Open Batch Steer dialog for currently selected agents",
              onClick: () => {
                const selectedSet = getSelectedAgentsSet();
                const allCards = resolveFleetIndexes(view, state, agents() || [], terminals() || [], focused()).cards;
                const targets = allCards
                  .filter((c) => isCardSelected(selectedSet, c))
                  .map(buildTargetFromCard)
                  .filter(Boolean);
                if (ovId) closeOverlay(ovId);
                openOverlay({
                  mod: "team",
                  kind: "dialog",
                  width: 620,
                  height: 580,
                  props: { role: "overlay", overlayKind: "batch-steer", targets },
                });
              },
            }),
          ),
        )
        .child(
          btn(t, "ov-omnibar-run", ov.busy ? "Running..." : "Run", {
            primary: true,
            disabled: ov.busy || !selectedItem,
            px: 10,
            py: 4,
            textSize: 11,
            tooltip: "Execute selected omnibar command",
            onClick: (_e, evCx) => selectedItem && executeOmnibarAction(view, evCx, selectedItem, { overlayId: ovId, state }),
          }),
        ),
    );

  return overlayShell(view, t, "Team Omnibar", body, footer);
}
