// Flock Timeline view: per-bead event thread built on run_events.

import { div } from "gpui-kit";
import { InputState, v_flex, h_flex } from "gpui-base";
import { checking, run, shared, setShared } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { makeSleepFn } from "../../client_transport.js";
import { bindField, btn, refreshIconBtn, offlineBanner, panelHeader } from "../ui.js";
import { createDropdownSearchState, renderDropdown } from "../dropdown.js";
import { renderBeadThreadSection } from "./thread.js";

const MAX_TIMELINE_BEADS_CACHED = 16;
const MAX_TIMELINE_EVENTS_PER_BEAD = 300;
const MAX_TIMELINE_EXPANDED_IDS = 256;
const UNSAFE_OBJECT_KEYS = new Set([
  "__proto__",
  "constructor",
  "prototype",
  "toString",
  "valueOf",
  "hasOwnProperty",
]);
const timelineOrderByMap = new WeakMap();

function setTimelineEventsCache(eventsByBead, key, items) {
  if (!eventsByBead || typeof eventsByBead !== "object") return;
  if (typeof key !== "string" || !key || UNSAFE_OBJECT_KEYS.has(key)) return;
  let order = timelineOrderByMap.get(eventsByBead);
  if (!order) {
    order = new Set(Object.keys(eventsByBead));
    timelineOrderByMap.set(eventsByBead, order);
  }
  const capped = Array.isArray(items) && items.length > MAX_TIMELINE_EVENTS_PER_BEAD
    ? items.slice(0, MAX_TIMELINE_EVENTS_PER_BEAD)
    : items;
  if (Object.hasOwn(eventsByBead, key)) delete eventsByBead[key];
  order.delete(key);
  eventsByBead[key] = capped;
  order.add(key);
  while (order.size > MAX_TIMELINE_BEADS_CACHED) {
    const oldest = order.values().next().value;
    order.delete(oldest);
    delete eventsByBead[oldest];
  }
}

function addTimelineExpandedId(expandedIds, id) {
  if (expandedIds.has(id)) expandedIds.delete(id);
  while (expandedIds.size >= MAX_TIMELINE_EXPANDED_IDS) {
    expandedIds.delete(expandedIds.values().next().value);
  }
  expandedIds.add(id);
}

export function initTimelineState() {
  const tl = {
    beadFilter: "",
    beadMenuOpen: false,
    beadSearchText: "",
    beadSearchInput: null,
    threadCategory: "all",
    threadSearchText: "",
    threadSearchInput: null,
    expandedIds: new Set(),
    selectedItemId: "",
    eventsByBead: {},
    loadedRevision: null,
    loading: false,
    loadSeq: 0,
    error: "",
  };
  tl.beadSearchState = createDropdownSearchState({
    target: tl,
    key: "beadSearchText",
    placeholder: "Search beads...",
  });
  tl.beadSearchInput = tl.beadSearchState.input;
  tl.threadSearchInput = bindField(tl, "threadSearchText", InputState.new({ placeholder: "Filter thread..." }));
  return tl;
}

export function openTimelineForBead(beadId) {
  const clean = String(beadId || "").trim();
  if (clean) {
    setShared(SHARED_KEYS.TIMELINE_BEAD, JSON.stringify({ beadId: clean }));
  }
  setShared(SHARED_KEYS.VIEW, "timeline");
  run("layout.select", { stack: "team-stage", child: "panel-stage" });
}

export function scheduleLoadTimelineEvents(view, cx, beadId = "", force = false) {
  if (checking() || view?._closed || !view?.timeline || !view?.client?.getRunEvents || typeof cx?.spawn !== "function") return;
  const tl = view.timeline;
  const key = String(beadId || "__all__");
  if (UNSAFE_OBJECT_KEYS.has(key)) return;
  if (!force && Object.hasOwn(tl.eventsByBead, key) && tl.eventsByBead[key] && tl.loadedRevision === view.client.hubRevision) {
    return;
  }
  const seq = ++tl.loadSeq;
  tl.loading = true;
  tl.error = "";
  cx.spawn(async (asyncCx) => {
    try {
      const sleep = makeSleepFn(asyncCx);
      const items = await view.client.getRunEvents(
        { beadId: beadId || "", limit: MAX_TIMELINE_EVENTS_PER_BEAD },
        sleep ? { sleep } : {},
      );
      if (view._closed || seq !== tl.loadSeq) return;
      setTimelineEventsCache(tl.eventsByBead, key, Array.isArray(items) ? items : []);
      tl.loadedRevision = view.client.hubRevision ?? tl.loadedRevision;
    } catch (e) {
      if (view._closed || seq !== tl.loadSeq) return;
      tl.error = String(e?.detail || e?.message || e || "Failed to load run events");
    } finally {
      if (seq === tl.loadSeq) {
        tl.loading = false;
        if (!view._closed) asyncCx.notify();
      }
    }
  });
}

function collectTimelineBeadChoices(state) {
  const beadsById = new Map();
  for (const b of state?.beads || []) {
    if (b?.id) beadsById.set(b.id, b);
  }
  const activeIds = [];
  const otherIds = [];
  const seen = new Set();

  for (const r of state?.runs || []) {
    const bid = String(r?.bead_id || "").trim();
    if (!bid || seen.has(bid)) continue;
    seen.add(bid);
    if (r.status === "running" || r.status === "starting" || r.status === "launch_stalled" || r.status === "exited_unreported") {
      activeIds.push(bid);
    } else {
      otherIds.push(bid);
    }
  }
  for (const ev of state?.runEvents || []) {
    const bid = String(ev?.bead_id || ev?.payload_data?.bead_id || "").trim();
    if (!bid || seen.has(bid)) continue;
    seen.add(bid);
    otherIds.push(bid);
  }
  for (const b of state?.beads || []) {
    if (!b?.id || seen.has(b.id)) continue;
    seen.add(b.id);
    if (b.status === "in_progress" || b.status === "blocked") activeIds.push(b.id);
    else if (otherIds.length < 40) otherIds.push(b.id);
  }

  return { beadsById, activeIds, otherIds, allIds: [...activeIds, ...otherIds] };
}

function buildBeadDropdownSections(view, cx, tl, { beadsById, activeIds, otherIds }) {
  const makeBeadOption = (bid) => {
    const b = beadsById.get(bid);
    return {
      value: bid,
      label: bid,
      sublabel: b?.title || "",
      selected: tl.beadFilter === bid,
      onSelect: (evCx) => {
        tl.beadFilter = bid;
        tl.beadMenuOpen = false;
        tl.selectedItemId = "";
        scheduleLoadTimelineEvents(view, evCx || cx, bid, false);
        evCx?.notify?.();
      },
    };
  };

  const sections = [
    {
      heading: "",
      items: [
        {
          value: "",
          label: "All beads",
          sublabel: "Show full flock timeline",
          selected: !tl.beadFilter,
          onSelect: (evCx) => {
            tl.beadFilter = "";
            tl.beadMenuOpen = false;
            tl.selectedItemId = "";
            evCx?.notify?.();
          },
        },
      ],
    },
  ];
  if (activeIds.length > 0) {
    sections.push({ heading: "Active", items: activeIds.map(makeBeadOption) });
  }
  if (otherIds.length > 0) {
    sections.push({ heading: "Recent", items: otherIds.map(makeBeadOption) });
  }
  return sections;
}

export function renderTimeline(view, cx, t, state) {
  const tl = view.timeline || (view.timeline = initTimelineState());

  // Consume external jump request (e.g. from Bead Detail, Room Drawer, or Sidebar card)
  const pendingJumpRaw = shared(SHARED_KEYS.TIMELINE_BEAD);
  if (pendingJumpRaw && !checking()) {
    setShared(SHARED_KEYS.TIMELINE_BEAD, "");
    let nextBead = String(pendingJumpRaw);
    if (nextBead.startsWith("{")) {
      try {
        const parsed = JSON.parse(nextBead);
        nextBead = String(parsed?.beadId || "");
      } catch {
        // Treat raw string as beadId
      }
    }
    if (nextBead) {
      tl.beadFilter = nextBead;
      tl.selectedItemId = "";
      scheduleLoadTimelineEvents(view, cx, nextBead, true);
    }
  }

  const needChoices = Boolean(tl.beadMenuOpen || !tl.beadFilter);
  const choices = needChoices ? collectTimelineBeadChoices(state) : null;
  const effectiveThreadBead = tl.beadFilter || choices?.allIds?.[0] || "";
  const beadDropdownSections = tl.beadMenuOpen && choices
    ? buildBeadDropdownSections(view, cx, tl, choices)
    : [];

  return v_flex()
    .id("team-timeline-view")
    .size_full()
    .min_h(0)
    .bg(t.canvas)
    .text_color(t.foreground)
    .child(
      panelHeader(
        t,
        "timeline",
        "Flock Timeline",
        effectiveThreadBead
          ? `${effectiveThreadBead} \u00b7 Per-bead event thread`
          : "Per-bead event thread",
        [
          renderDropdown(t, {
            id: "tl-bead-filter",
            open: Boolean(tl.beadMenuOpen),
            onOpenChange: (next, evCx) => {
              tl.beadMenuOpen = next;
              evCx.notify();
            },
            triggerPrefix: "Bead:",
            triggerLabel: tl.beadFilter || "All beads",
            compact: true,
            width: 300,
            searchState: tl.beadSearchState,
            searchInput: tl.beadSearchInput,
            searchValue: tl.beadSearchText,
            sections: beadDropdownSections,
            tooltip: "Filter timeline and thread by bead",
          }),
          refreshIconBtn(
            {
              refreshing: Boolean(view.refreshing || tl.loading),
              forceRefresh: (evCx) => view.forceRefresh(evCx),
            },
            t,
            "tl-refresh",
            {
              tooltip: "Refresh timeline and run events",
              onClick: (_e, evCx) => {
                scheduleLoadTimelineEvents(view, evCx, tl.beadFilter, true);
                view.forceRefresh(evCx);
              },
            },
          ),
        ],
      ),
    )
    .when(!state.hubOnline, (el) =>
      el.child(
        offlineBanner(
          t,
          "tl-offline-banner",
          state.offlineReason || "team-hub is unreachable",
          (_e, evCx) => view.forceRefresh(evCx),
        ),
      ),
    )
    .when(Boolean(tl.error), (el) =>
      el.child(
        div()
          .id("tl-error-banner")
          .mx(14)
          .mt(8)
          .p(8)
          .rounded(6)
          .bg(t.blocked + "18")
          .border_1()
          .border_color(t.blocked + "50")
          .text_size(11.5)
          .text_color(t.blocked)
          .child(tl.error),
      ),
    )
    .child(
      v_flex()
        .id("tl-scroll-body")
        .flex_1()
        .min_h(0)
        .p(14)
        .gap(14)
        .overflow_y_scrollbar()
        .child(
          v_flex()
            .id("tl-thread-panel")
            .gap(8)
            .child(
              h_flex()
                .gap(8)
                .items_center()
                .child(
                  div()
                    .text_size(12)
                    .font_semibold()
                    .text_color(t.foreground)
                    .child(effectiveThreadBead ? `Bead Thread: ${effectiveThreadBead}` : "Bead Thread"),
                )
                .when(Boolean(tl.beadFilter), (hdr) =>
                  hdr.child(
                    btn(t, "tl-clear-bead", "Show All Beads", {
                      px: 7,
                      py: 2,
                      textSize: 10,
                      tooltip: "Clear bead filter to show all beads",
                      onClick: (_e, evCx) => {
                        tl.beadFilter = "";
                        evCx.notify();
                      },
                    }),
                  ),
                ),
            )
            .child(
              renderBeadThreadSection(view, cx, t, state, {
                beadId: effectiveThreadBead,
                runEvents: Object.hasOwn(tl.eventsByBead, effectiveThreadBead) ? (tl.eventsByBead[effectiveThreadBead] || null) : null,
                category: tl.threadCategory,
                search: tl.threadSearchText,
                searchInput: tl.threadSearchInput,
                expandedIds: tl.expandedIds,
                selectedItemId: tl.selectedItemId,
                loading: tl.loading,
                onSelectCategory: (cat, evCx) => {
                  tl.threadCategory = cat;
                  evCx.notify();
                },
                onToggleExpand: (id, evCx) => {
                  if (tl.expandedIds.has(id)) tl.expandedIds.delete(id);
                  else addTimelineExpandedId(tl.expandedIds, id);
                  evCx.notify();
                },
                onSelectItem: (item, evCx) => {
                  tl.selectedItemId = item.id;
                  evCx.notify();
                },
                idPrefix: "tl-thread",
              }),
            ),
        ),
    );
}
