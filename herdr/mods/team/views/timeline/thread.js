// Filterable vertical per-bead thread view built on run_events.

import { div } from "gpui-kit";
import { v_flex, h_flex, Input } from "gpui-base";
import { pill, btn } from "../ui.js";
import { buildBeadThread } from "../helpers/timeline.js";
import { formatShortTime } from "../helpers/status.js";
import { focusAgentInRoom, openBeadDetail } from "../helpers/focus.js";
import { getIdentityContext, isCanonicalTerminal, routeForCanonicalTerminal } from "../helpers/queue.js";

const THREAD_CATEGORIES = [
  { id: "all", label: "All", tip: "Show all events for this bead" },
  { id: "lifecycle", label: "Lifecycle", tip: "Run status and OSC activity transitions" },
  { id: "messages", label: "Messages", tip: "Dispatch, report, question, and note messages" },
  { id: "blocked", label: "Blocked", tip: "Blocked spans, watchdog alerts, and failed deliveries" },
  { id: "handoffs", label: "Handoffs", tip: "Completion handoffs, dispatches, and reports" },
];

function toneColor(t, tone) {
  if (tone === "blocked") return t.blocked;
  if (tone === "working") return t.working;
  if (tone === "done") return t.done;
  if (tone === "accent") return t.accent;
  return t.muted;
}

export function renderBeadThreadSection(view, cx, t, state, opts = {}) {
  const {
    beadId = "",
    runEvents = null,
    category = "all",
    search = "",
    searchInput = null,
    expandedIds = null,
    selectedItemId = "",
    onSelectCategory = null,
    onToggleExpand = null,
    onSelectItem = null,
    onOpenTimeline = null,
    idPrefix = "tl-thread",
    compact = false,
    maxItems = 0,
    loading = false,
  } = opts || {};

  const thread = buildBeadThread(state, beadId, { runEvents, category, search });
  const items = maxItems > 0 && thread.items.length > maxItems
    ? thread.items.slice(thread.items.length - maxItems)
    : thread.items;
  const hiddenCount = Math.max(0, thread.items.length - items.length);

  const idCtx = getIdentityContext(state);

  const resolveFocusableAddr = (rawAddr) => {
    const addr = String(rawAddr || "").trim();
    if (!addr || addr === "human" || addr.startsWith("service:")) return "";
    if (isCanonicalTerminal(addr)) {
      if (!idCtx) return "";
      const route = routeForCanonicalTerminal(addr, idCtx);
      return route.ok ? route.uiAddress : "";
    }
    return addr;
  };

  return v_flex()
    .id(`${idPrefix}-root`)
    .gap(compact ? 6 : 8)
    .child(
      h_flex()
        .flex_wrap()
        .gap(5)
        .items_center()
        .children(
          THREAD_CATEGORIES.map((cat) => {
            const count = thread.countsByCategory?.[cat.id] ?? 0;
            const lbl = count > 0 || cat.id === "all" ? `${cat.label} (${count})` : cat.label;
            return pill(
              t,
              `${idPrefix}-cat-${cat.id}`,
              lbl,
              category === cat.id,
              (_e, evCx) => {
                if (typeof onSelectCategory === "function") onSelectCategory(cat.id, evCx);
              },
              { tooltip: cat.tip },
            );
          }),
        )
        .when(Boolean(searchInput), (el) =>
          el.child(
            div()
              .id(`${idPrefix}-search-wrap`)
              .w(180)
              .h(26)
              .px(8)
              .flex()
              .items_center()
              .rounded(6)
              .border_1()
              .border_color(t.input)
              .bg(t.background)
              .child(Input.new(searchInput).flex_1().min_w(0).text_size(11).text_color(t.foreground)),
          ),
        )
        .when(Boolean(onOpenTimeline) && Boolean(beadId), (el) =>
          el
            .child(div().flex_1())
            .child(
              btn(t, `${idPrefix}-open-timeline`, "Open Timeline", {
                px: 8,
                py: 3,
                textSize: 10.5,
                tooltip: `Open Flock Timeline view filtered to ${beadId}`,
                onClick: (_e, evCx) => onOpenTimeline(beadId, evCx),
              }),
            ),
        ),
    )
    .when(loading && items.length === 0, (el) =>
      el.child(
        div()
          .id(`${idPrefix}-loading`)
          .p(10)
          .rounded(6)
          .bg(t.surface)
          .border_1()
          .border_color(t.border)
          .text_size(11.5)
          .text_color(t.dim)
          .child(`Loading run events for ${beadId}...`),
      ),
    )
    .when(!loading && items.length === 0, (el) =>
      el.child(
        div()
          .id(`${idPrefix}-empty`)
          .p(10)
          .rounded(6)
          .bg(t.surface)
          .border_1()
          .border_color(t.border)
          .text_size(11.5)
          .text_color(t.dim)
          .child(
            beadId
              ? (thread.totalCount > 0
                ? "No thread events match the active filter."
                : `No run events recorded for ${beadId} yet.`)
              : "Select a bead to inspect its event thread.",
          ),
      ),
    )
    .when(hiddenCount > 0, (el) =>
      el.child(
        div()
          .id(`${idPrefix}-truncated`)
          .text_size(10.5)
          .text_color(t.dim)
          .child(`Showing latest ${items.length} of ${thread.items.length} events (open Timeline for full thread).`),
      ),
    )
    .when(items.length > 0, (el) =>
      el.child(
        v_flex()
          .id(`${idPrefix}-list`)
          .gap(compact ? 4 : 6)
          .children(
            items.map((item) => {
              const col = toneColor(t, item.tone);
              const isExpanded = Boolean(expandedIds && expandedIds.has(item.id));
              const isSelected = Boolean(selectedItemId && selectedItemId === item.id);
              const focusAddr = resolveFocusableAddr(item.terminal);
              const hasDetail = Boolean(item.detail);
              return v_flex()
                .id(`${idPrefix}-item-${item.id}`)
                .p(compact ? 6 : 8)
                .gap(3)
                .rounded(6)
                .border_1()
                .border_color(isSelected ? t.accent : t.border)
                .bg(isSelected ? t.selected : t.surface)
                .tooltip(hasDetail ? "Click to expand event details" : `${item.badge}: ${item.summary}`)
                .cursor_pointer()
                .hover((s) => s.bg(t.hover))
                .on_click((_e, evCx) => {
                  if (typeof onSelectItem === "function") onSelectItem(item, evCx);
                  if (hasDetail && typeof onToggleExpand === "function") onToggleExpand(item.id, evCx);
                })
                .child(
                  h_flex()
                    .gap(6)
                    .items_center()
                    .child(div().size(7).flex_none().rounded(3.5).bg(col))
                    .child(
                      div()
                        .px(5)
                        .py(1)
                        .flex_none()
                        .rounded(4)
                        .bg(col + "22")
                        .text_size(9.5)
                        .font_semibold()
                        .text_color(col)
                        .child(item.badge),
                    )
                    .child(
                      div()
                        .flex_1()
                        .min_w(0)
                        .truncate()
                        .text_size(compact ? 11 : 11.5)
                        .font_medium()
                        .text_color(t.foreground)
                        .child(item.summary),
                    )
                    .child(
                      div()
                        .flex_none()
                        .text_size(10)
                        .text_color(t.dim)
                        .child(formatShortTime(item.ts)),
                    ),
                )
                .when(hasDetail && (!compact || isExpanded), (inner) =>
                  inner.child(
                    div()
                      .id(`${idPrefix}-detail-${item.id}`)
                      .pl(13)
                      .text_size(10.5)
                      .text_color(t.muted)
                      .when(!isExpanded, (d) => d.truncate())
                      .child(item.detail),
                  ),
                )
                .when(isExpanded && (focusAddr || item.beadId), (inner) =>
                  inner.child(
                    h_flex()
                      .pl(13)
                      .pt(2)
                      .gap(6)
                      .when(Boolean(focusAddr), (btns) =>
                        btns.child(
                          btn(t, `${idPrefix}-focus-${item.id}`, "Focus Agent", {
                            px: 7,
                            py: 2,
                            textSize: 10,
                            tooltip: `Focus ${item.actor || focusAddr} in Room`,
                            onClick: (e, evCx) => {
                              e?.stop_propagation?.();
                              focusAgentInRoom(focusAddr, evCx);
                            },
                          }),
                        ),
                      )
                      .when(Boolean(item.beadId) && !beadId, (btns) =>
                        btns.child(
                          btn(t, `${idPrefix}-bead-${item.id}`, item.beadId, {
                            px: 7,
                            py: 2,
                            textSize: 10,
                            tooltip: `Open Task Detail for ${item.beadId}`,
                            onClick: (e, evCx) => {
                              e?.stop_propagation?.();
                              openBeadDetail(item.beadId);
                            },
                          }),
                        ),
                      ),
                  ),
                );
            }),
          ),
      ),
    );
}
