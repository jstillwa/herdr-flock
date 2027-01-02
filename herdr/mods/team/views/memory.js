// Memory view for the Herdr Team mod.

import { div, svg } from "gpui-kit";
import { InputState, v_flex, h_flex, Input } from "gpui-base";
import {
  agents,
  checking,
  terminals,
  focused,
  machines,
  run,
  shared,
  setShared,
  openOverlay,
} from "herdr";
import { makeSleepOpts } from "../client_transport.js";
import { bumpDataVersion, clearPendingOverlay, commitOverlayInState } from "../client_optimistic.js";
import { SHARED_KEYS, SENTINELS } from "../constants.js";
import {
  btn,
  pill,
  bindField,
  isBusyKey,
  projectOptimisticState,
  runBusyKey,
  runOptimistic,
  refreshIconBtn,
  offlineBanner,
  statusFeedbackBanner,
  panelHeader,
  renderMarkdownBox,
  toggleExpandedKey,
  requestHubRefresh,
} from "./ui.js";
import {
  iconPath,
  indexBy,
  resolveFocusedContext,
  collectProjects,
  beadMatchesProject,
  hasHubFeature,
  isMachineOffline,
  formatShortTime,
} from "./helpers.js";
import {
  createDropdownSearchState,
  renderDropdown,
  renderProjectDropdown,
  buildAgentDropdownSections,
} from "./dropdown.js";

export const DEFAULT_MEMORY_LIMIT = 40;

export function initMemoryState() {
  const memory = {
    ownerFilter: SENTINELS.FILTER_ALL,
    ownerMenuOpen: false,
    projectMenuOpen: false,
    project: SENTINELS.FILTER_ALL,
    kindFilter: SENTINELS.FILTER_ALL,
    searchText: "",
    searchFocused: false,
    displayLimit: DEFAULT_MEMORY_LIMIT,
    confirmDeleteUid: "",
    expandedUids: new Set(),
    busy: false,
    busyKeys: new Set(),
    error: "",
    status: "",
    searchInput: null,
  };
  memory.searchInput = bindField(memory, "searchText", InputState.new({ placeholder: "Search memory..." }), {
    focusKey: "searchFocused",
    onChange: () => {
      memory.displayLimit = DEFAULT_MEMORY_LIMIT;
    },
  });
  memory.ownerSearch = createDropdownSearchState({ placeholder: "Search owners..." });
  memory.projectSearch = createDropdownSearchState({ placeholder: "Search projects..." });
  return memory;
}

function collectUnifiedMemoryEntries(state) {
  const memories = state.memories || [];
  const notes = state.notes || [];
  const agentStates = state.agentStates || [];
  const unified = [];
  let stateEntryCount = 0;

  for (const s of agentStates) {
    const scope = s?.scope || "global";
    const agentSlug = s?.agent || "";
    if (!agentSlug || scope !== "global") continue;
    const hasFullMemory = typeof s?.memory_md === "string";
    const rawMemory = hasFullMemory ? s.memory_md : String(s?.memory_preview || "");
    const memoryTrunc = !hasFullMemory && Number(s?.memory_chars || 0) > rawMemory.length;
    if (rawMemory.trim() || s?.has_memory) {
      stateEntryCount += 1;
      unified.push({
        uid: `state-memory-global-${agentSlug}`,
        source: "agent-state",
        scope: "global",
        owner: agentSlug,
        ownerLabel: `${agentSlug} (global)`,
        kind: "agent-memory",
        title: `${agentSlug} Role Memory`,
        key: `global:${agentSlug}:memory`,
        content: memoryTrunc && !rawMemory.endsWith("...") ? `${rawMemory}...` : rawMemory,
        isSummary: !hasFullMemory,
        beadId: "",
        createdAt: s.updated_at || "",
      });
    }
  }
  for (let idx = 0; idx < memories.length; idx++) {
    const m = memories[idx];
    const key = String(m.key || m.id || m.name || `memory-${idx}`);
    const content = String(m.content ?? m.value ?? m.body ?? m.text ?? "");
    unified.push({
      uid: `bd-${key}-${idx}`,
      source: "bd",
      scope: "global",
      owner: "shared",
      ownerLabel: "shared (bd)",
      kind: "memory",
      title: key,
      key,
      content,
      beadId: "",
      createdAt: m.updated_at || m.created_at || "",
    });
  }
  for (const n of notes) {
    unified.push({
      uid: `note-${n.id}`,
      id: n.id,
      source: "hub",
      scope: "",
      owner: n.agent || "human",
      ownerLabel: n.agent || "human",
      kind: n.kind || "note",
      title: n.title || "(untitled note)",
      key: n.id,
      content: String(n.body || ""),
      beadId: n.bead_id || "",
      createdAt: n.created_at || "",
    });
  }
  return { unified, stateEntryCount, memories, notes, agentStates };
}

function deleteMemoryEntry(view, mem, item, isBd, evCx) {
  runOptimistic(view, evCx, {
    entityType: isBd ? "memory" : "note",
    entityId: isBd ? item.key : item.id,
    apply: () => null,
    matchesServer: (e) => !e,
    errorTarget: mem,
    errorKey: "error",
    statusKey: "status",
    notifyOnError: (errMsg) => ({ title: `Failed to delete "${item.title}"`, body: errMsg, level: "error" }),
    mutate: (sleepOpts) => (isBd ? view.client.deleteMemory(item.key, sleepOpts) : view.client.deleteNote(item.id, sleepOpts)),
    onSuccess: async ({ registered, sleepOpts }) => {
      const [{ spec, token }] = registered;
      if (isBd) {
        if (Array.isArray(view.client?.state?.memories)) {
          view.client.state.memories = view.client.state.memories.filter((m) => (m?.key || m?.id || m?.name) !== item.key);
        } else {
          commitOverlayInState(view.client, spec, token);
        }
        clearPendingOverlay(view.client, spec.entityType, spec.entityId, token);
        view.bumpRefresh({ memoriesOnly: true });
      } else {
        if (Array.isArray(view.client?.state?.notes)) {
          view.client.state.notes = view.client.state.notes.filter((n) => n?.id !== item.id);
        } else {
          commitOverlayInState(view.client, spec, token);
        }
        clearPendingOverlay(view.client, spec.entityType, spec.entityId, token);
        requestHubRefresh(view);
      }
      mem.status = `Deleted "${item.title}"`;
    },
  });
}

function renderMemoryCard(view, t, state, item, focusedCtx) {
  const mem = view.memory;
  const isBd = item.source === "bd";
  const isAgentState = item.source === "agent-state";
  const badgeColor = isAgentState ? t.working : (isBd ? t.accent : t.done);
  const badgeLabel = isAgentState ? "agent state" : (isBd ? "bd memory" : "hub note");
  const sendBusy = isBusyKey(mem, `send:${item.uid}`);
  const delBusy = isBusyKey(mem, `del:${item.uid}`);
  const canDelete = !isAgentState && !delBusy && (isBd ? state.bdOnline : state.hubOnline);
  const confirmDelete = mem.confirmDeleteUid === item.uid;
  const targetDown = focusedCtx ? isMachineOffline(focusedCtx.machine, machines()) : false;
  const canSend = !sendBusy && Boolean(focusedCtx?.address) && state.hubOnline && !targetDown;

  return v_flex()
    .id(`memory-item-${item.uid}`)
    .flex_none()
    .p(10)
    .gap(6)
    .rounded(8)
    .border_1()
    .border_color(t.border)
    .bg(t.surface)
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(
          div()
            .px(5)
            .py(1)
            .rounded(4)
            .bg(badgeColor + "22")
            .text_size(10)
            .font_semibold()
            .text_color(badgeColor)
            .child(badgeLabel),
        )
        .child(
          div()
            .px(5)
            .py(1)
            .rounded(4)
            .bg(t.raised)
            .text_size(10)
            .text_color(t.muted)
            .child(item.ownerLabel),
        )
        .child(
          div()
            .px(5)
            .py(1)
            .rounded(4)
            .bg(t.background)
            .border_1()
            .border_color(t.border)
            .text_size(10)
            .text_color(t.muted)
            .child(item.kind),
        )
        .when(Boolean(item.beadId), (el) =>
          el.child(div().text_size(10.5).font_semibold().text_color(t.accent).child(item.beadId)),
        )
        .child(div().flex_1())
        .when(Boolean(item.createdAt), (el) =>
          el.child(div().text_size(10).text_color(t.dim).child(formatShortTime(item.createdAt))),
        ),
    )
    .child(div().text_size(12.5).font_semibold().child(item.title))
    .child(
      div()
        .p(7)
        .rounded(6)
        .bg(t.background)
        .border_1()
        .border_color(t.border)
        .child(
          renderMarkdownBox(t, {
            id: `memory-md-${item.uid}`,
            text: item.content,
            emptyText: "(empty)",
            expanded: mem.expandedUids?.has(item.uid),
            maxChars: 240,
            maxLines: 6,
            textSize: 11.5,
            textColor: t.foreground,
            onToggle: (evCx) => {
              if (!(mem.expandedUids instanceof Set)) mem.expandedUids = new Set();
              const willExpand = !mem.expandedUids.has(item.uid);
              toggleExpandedKey(mem.expandedUids, item.uid, evCx);
              if (
                willExpand &&
                item.isSummary &&
                !checking() &&
                typeof view.client?.getAgentState === "function"
              ) {
                evCx.spawn(async (asyncCx) => {
                  try {
                    await view.client.getAgentState(item.owner, makeSleepOpts(asyncCx));
                    requestHubRefresh(view);
                  } catch {
                    // Keep preview content if full state fetch fails.
                  } finally {
                    asyncCx.notify();
                  }
                });
              }
            },
          }),
        ),
    )
    .child(
      h_flex()
        .gap(6)
        .child(
          btn(t, `mem-send-${item.uid}`, sendBusy ? "Sending..." : (focusedCtx ? `Send to ${focusedCtx.displayName}` : "Send to agent"), {
            primary: true,
            disabled: !canSend,
            px: 9,
            py: 4,
            textSize: 11,
            tooltip: !focusedCtx
              ? "Focus a live agent terminal in Room or Sidebar first"
              : (!state.hubOnline ? "team-hub is offline" : `Inject this ${item.kind} into ${focusedCtx.displayName}'s active turn`),
            onClick: (_e, evCx) => {
              if (checking()) return;
              runBusyKey(evCx, mem, `send:${item.uid}`, async (_asyncCx, sleepOpts) => {
                let fullContent = item.content;
                if (item.isSummary && typeof view.client?.getAgentState === "function") {
                  const fullRec = await view.client.getAgentState(
                    item.owner,
                    sleepOpts,
                  );
                  fullContent = String(fullRec?.memory_md || item.content || "");
                }
                const payload = `[${item.kind}: ${item.title}] ${fullContent}`;
                const args = [
                  "send",
                  focusedCtx.address,
                  payload,
                  "--mode",
                  "steer",
                  "--kind",
                  "note",
                  "--from",
                  "human",
                  "--json",
                ];
                if (item.beadId) args.push("--bead", item.beadId);
                const res = await view.client.runTeamCli(args);
                if (!res.ok) mem.error = res.error || "Send failed";
                else {
                  mem.status = `Sent "${item.title}" to ${focusedCtx.address}`;
                  requestHubRefresh(view);
                }
              });
            },
          }),
        )
        .when(isAgentState, (el) =>
          el.child(
            btn(t, `mem-edit-${item.uid}`, "Edit in Studio", {
              px: 9,
              py: 4,
              textSize: 11,
              tooltip: "Open this agent's role memory editor in Agents Studio",
              onClick: () => {
                const nextNonce = (Number(shared(SHARED_KEYS.STUDIO_SELECT_NONCE)) || 0) + 1;
                setShared(SHARED_KEYS.STUDIO_SELECT_NONCE, nextNonce);
                setShared(SHARED_KEYS.STUDIO_SELECT_AGENT, item.owner);
                setShared(SHARED_KEYS.AGENT_EDITOR_MODE, "memory");
                setShared(SHARED_KEYS.STUDIO_TAB, "agents");
                setShared(SHARED_KEYS.VIEW, "agents");
                run("layout.select", { stack: "team-stage", child: "panel-stage" });
              },
            }),
          ),
        )
        .when(!isAgentState, (el) =>
          el
            .child(
              btn(t, `mem-del-${item.uid}`, confirmDelete ? "Confirm delete" : "Delete", {
                danger: confirmDelete,
                disabled: !canDelete,
                px: 9,
                py: 4,
                textSize: 11,
                tooltip: confirmDelete
                  ? (isBd ? "Confirm permanent deletion of this shared bd memory key" : "Confirm permanent deletion of this hub note")
                  : (isBd ? "Delete this shared bd memory key (click twice to confirm)" : "Delete this hub note (click twice to confirm)"),
                onClick: (_e, evCx) => {
                  if (checking() || delBusy) return;
                  if (mem.confirmDeleteUid !== item.uid) {
                    mem.confirmDeleteUid = item.uid;
                    mem.error = "";
                    mem.status = "";
                    evCx.notify();
                    return;
                  }
                  mem.confirmDeleteUid = "";
                  deleteMemoryEntry(view, mem, item, isBd, evCx);
                },
              }),
            )
            .when(confirmDelete, (inner) =>
              inner.child(
                btn(t, `mem-del-cancel-${item.uid}`, "Cancel", {
                  disabled: delBusy,
                  px: 9,
                  py: 4,
                  textSize: 11,
                  tooltip: "Cancel deleting this memory entry",
                  onClick: (_e, evCx) => {
                    mem.confirmDeleteUid = "";
                    evCx.notify();
                  },
                }),
              ),
            ),
        ),
    );
}

function buildMemoryOwnerMenu(state, mem, ownerSlugs, ownerFilter) {
  const profileSlugs = new Set((state.agentProfiles || []).map((p) => p.slug));
  const extraOwners = ownerSlugs.filter((slug) => !profileSlugs.has(slug));
  const specialSection = {
    heading: "",
    items: [
      {
        value: SENTINELS.FILTER_ALL,
        label: "All",
        tooltip: "Show memory entries across all owners",
        active: ownerFilter === SENTINELS.FILTER_ALL,
        onSelect: (evCx) => { mem.ownerFilter = SENTINELS.FILTER_ALL; mem.displayLimit = DEFAULT_MEMORY_LIMIT; evCx.notify(); },
      },
      {
        value: "shared",
        label: "Shared (bd)",
        tooltip: "Show shared bd memory keys only",
        active: ownerFilter === "shared",
        onSelect: (evCx) => { mem.ownerFilter = "shared"; mem.displayLimit = DEFAULT_MEMORY_LIMIT; evCx.notify(); },
      },
    ],
  };
  const agentSections = buildAgentDropdownSections(state.agentProfiles || [], {
    selectedValue: ownerFilter,
    onSelect: (slug, evCx) => { mem.ownerFilter = slug; mem.displayLimit = DEFAULT_MEMORY_LIMIT; evCx.notify(); },
  });
  const extraSection = extraOwners.length
    ? [
        {
          heading: "Other owners",
          items: extraOwners.map((slug) => ({
            value: slug,
            label: slug,
            tooltip: `Filter entries owned by ${slug}`,
            active: ownerFilter === slug,
            onSelect: (evCx) => { mem.ownerFilter = slug; mem.displayLimit = DEFAULT_MEMORY_LIMIT; evCx.notify(); },
          })),
        },
      ]
    : [];
  const ownerLabel = ownerFilter === SENTINELS.FILTER_ALL
    ? "All"
    : (ownerFilter === "shared" ? "Shared (bd)" : ownerFilter);
  return { ownerLabel, sections: [specialSection, ...agentSections, ...extraSection] };
}

function resetNotesCache(client) {
  if (!client) return;
  client._notesLoadedFull = false;
  client._notesStale = false;
  client._notesRetryAfterMs = 0;
}

function triggerMemoryRefresh(view, mem, evCx) {
  mem.confirmDeleteUid = "";
  resetNotesCache(view?.client);
  view.forceRefresh(evCx);
}

function renderMemoryHeaderActions(view, t, state, mem, { canAdd, hasCopilot, isProjectFiltered, selectedProject }) {
  return [
    ...(hasCopilot
      ? [
          btn(t, "memory-btn-upkeep", isBusyKey(mem, "upkeep") ? "Running upkeep..." : "Memory Upkeep", {
            disabled: !state.hubOnline || isBusyKey(mem, "upkeep"),
            icon: isBusyKey(mem, "upkeep") ? "spinner" : null,
            onClick: (_e, evCx) => {
              if (checking() || !state.hubOnline) return;
              runBusyKey(evCx, mem, "upkeep", async (_asyncCx, sleepOpts) => {
                const res = await view.client.runShepherdMemoryUpkeep(
                  { project: isProjectFiltered ? selectedProject : "" },
                  sleepOpts,
                );
                mem.status = res?.proposal
                  ? `Memory upkeep digest posted to Inbox (${res.summary || res.proposal.id})`
                  : (res?.summary || "All role memories and .agent/project/ docs are current.");
                requestHubRefresh(view);
              });
            },
            tooltip: "Run Shepherd memory tightening pass and post digest card to Inbox",
            px: 9,
            py: 4,
            textSize: 11,
          }),
        ]
      : []),
    btn(t, "memory-btn-add", "+ Add memory", {
      primary: true,
      disabled: !canAdd,
      onClick: () =>
        openOverlay({
          mod: "team",
          kind: "dialog",
          width: 540,
          height: 460,
          props: { role: "overlay", overlayKind: "add-memory" },
        }),
      tooltip: !canAdd ? "Both team-hub and bd serve are unreachable" : "Create a new shared bd memory or hub note",
      px: 9,
      py: 4,
      textSize: 11,
    }),
    refreshIconBtn(view, t, "memory-btn-refresh", {
      tooltip: "Refresh agent states, bd memories, and hub notes",
      onClick: (_e, evCx) => triggerMemoryRefresh(view, mem, evCx),
    }),
  ];
}

function renderMemoryFiltersBar(t, mem, ownerMenu, kindFilter, projects, selectedProject, focusedCtx) {
  return v_flex()
    .id("memory-filters-bar")
    .flex_none()
    .px(16)
    .py(8)
    .gap(6)
    .bg(t.chrome)
    .border_b(1)
    .border_color(t.border)
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(div().text_size(10.5).font_semibold().text_color(t.dim).child("WHOSE MEMORY"))
        .child(
          renderDropdown(t, {
            id: "mem-owner-dropdown",
            open: Boolean(mem.ownerMenuOpen),
            onOpenChange: (next, evCx) => { mem.ownerMenuOpen = next; evCx.notify(); },
            triggerLabel: ownerMenu.ownerLabel,
            compact: true,
            width: 280,
            tooltip: "Filter memory entries by owner or agent",
            searchState: mem.ownerSearch,
            sections: ownerMenu.sections,
          }),
        )
        .child(div().flex_1())
        .child(
          h_flex()
            .id("memory-search-box")
            .w(220)
            .h(26)
            .px(8)
            .gap(6)
            .flex_none()
            .items_center()
            .rounded(6)
            .border_1()
            .border_color(mem.searchFocused ? t.accent : t.input)
            .bg(t.background)
            .child(svg(iconPath("search")).size(12).flex_none().text_color(t.dim))
            .child(Input.new(mem.searchInput).flex_1().min_w(0).text_size(11.5).text_color(t.foreground)),
        ),
    )
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(div().text_size(10.5).font_semibold().text_color(t.dim).child("KIND"))
        .child(
          h_flex()
            .flex_wrap()
            .gap(4)
            .children(
              [
                { k: SENTINELS.FILTER_ALL, label: "All" },
                { k: "agent-memory", label: "agent-memory" },
                { k: "memory", label: "memory" },
                { k: "note", label: "note" },
                { k: "decision", label: "decision" },
                { k: "pattern", label: "pattern" },
              ].map((entry) =>
                pill(
                  t,
                  `mem-kind-${entry.k}`,
                  entry.label,
                  kindFilter === entry.k,
                  (_e, evCx) => { mem.kindFilter = entry.k; mem.displayLimit = DEFAULT_MEMORY_LIMIT; evCx.notify(); },
                  {
                    bgInactive: t.raised,
                    py: 3,
                    textSize: 10.5,
                    tooltip: entry.k === SENTINELS.FILTER_ALL ? "Show all memory and note kinds" : `Filter to ${entry.label} entries`,
                  },
                ),
              ),
            ),
        )
        .child(div().flex_1())
        .child(div().text_size(10.5).text_color(focusedCtx ? t.muted : t.dim).child(focusedCtx ? `Target agent: ${focusedCtx.address}` : "Target agent: none focused")),
    )
    .when(projects.length > 0, (el) =>
      el.child(
        h_flex()
          .id("memory-project-row")
          .items_center()
          .child(
            renderProjectDropdown(t, {
              id: "mem-project-dropdown",
              open: Boolean(mem.projectMenuOpen),
              selectedProject,
              projects,
              width: 220,
              tooltip: "Filter memory entries by project scope",
              searchState: mem.projectSearch,
              onOpenChange: (next, evCx) => { mem.projectMenuOpen = Boolean(next); evCx.notify(); },
              onSelect: (proj, evCx) => { mem.project = proj; mem.displayLimit = DEFAULT_MEMORY_LIMIT; evCx.notify(); },
            }),
          ),
      ),
    );
}

function renderMemoryPager(t, mem, shownCount, totalCount, hiddenCount, displayLimit) {
  return h_flex()
    .id("memory-list-pager")
    .flex_none()
    .px(10)
    .py(7)
    .gap(8)
    .items_center()
    .rounded(8)
    .bg(t.surface)
    .border_1()
    .border_color(t.border)
    .child(
      div()
        .flex_1()
        .text_size(10.5)
        .text_color(t.muted)
        .child(
          hiddenCount > 0
            ? `Showing ${shownCount} of ${totalCount} entries (${hiddenCount} remaining)`
            : `Showing all ${totalCount} entries`,
        ),
    )
    .when(hiddenCount > 0, (el) =>
      el.child(
        btn(t, "memory-show-more", `Show +${DEFAULT_MEMORY_LIMIT} more (${hiddenCount} remaining)`, {
          px: 8,
          py: 3,
          textSize: 10.5,
          tooltip: `Load ${DEFAULT_MEMORY_LIMIT} more memory entries into the list`,
          onClick: (_e, evCx) => {
            mem.displayLimit = displayLimit + DEFAULT_MEMORY_LIMIT;
            evCx.notify();
          },
        }),
      ),
    )
    .when(displayLimit > DEFAULT_MEMORY_LIMIT, (el) =>
      el.child(
        btn(t, "memory-reset-limit", `Latest ${DEFAULT_MEMORY_LIMIT}`, {
          px: 8,
          py: 3,
          textSize: 10.5,
          tooltip: `Collapse visible memory entries back to the latest ${DEFAULT_MEMORY_LIMIT}`,
          onClick: (_e, evCx) => {
            mem.displayLimit = DEFAULT_MEMORY_LIMIT;
            evCx.notify();
          },
        }),
      ),
    );
}

function maybeLoadFullNotes(view, cx, state) {
  const client = view?.client;
  if (
    checking() ||
    state?.snapshotMode !== "hot" ||
    !client ||
    (client._notesLoadedFull && !client._notesStale) ||
    client._notesFetchInFlight ||
    Date.now() < (client._notesRetryAfterMs || 0) ||
    typeof client.getNotes !== "function"
  ) {
    return;
  }
  let req;
  try {
    req = Promise.resolve(client.getNotes({ limit: 200 }));
  } catch (err) {
    req = Promise.reject(err);
  }
  client._notesFetchInFlight = req;
  const finish = async (notifyCx) => {
    let ok = false;
    try {
      await req;
      client._notesStale = false;
      client._notesRetryAfterMs = 0;
      bumpDataVersion();
      ok = true;
    } catch {
      client._notesRetryAfterMs = Date.now() + 30000;
    } finally {
      if (client._notesFetchInFlight === req) {
        client._notesFetchInFlight = null;
      }
      if (ok && typeof notifyCx?.notify === "function") notifyCx.notify();
    }
  };
  if (cx && typeof cx.spawn === "function") {
    cx.spawn((asyncCx) => finish(asyncCx));
  } else {
    finish(cx);
  }
}

export function renderMemory(view, cx, t, rawState) {
  const state = projectOptimisticState(view?.client, rawState);
  maybeLoadFullNotes(view, cx, state);
  const mem = view.memory;
  const { unified, stateEntryCount, memories, notes, agentStates } = collectUnifiedMemoryEntries(state);
  const selectedProject = mem.project || SENTINELS.FILTER_ALL;
  const isProjectFiltered = Boolean(selectedProject && selectedProject !== SENTINELS.FILTER_ALL);
  const allTerms = terminals() || [];
  const projects = collectProjects(state, allTerms);
  const beadsById = indexBy(state.beads, (b) => b.id);

  const ownerSet = new Set();
  for (const p of state.agentProfiles || []) { if (p?.slug) ownerSet.add(p.slug); }
  for (const n of notes) { if (n?.agent) ownerSet.add(n.agent); }
  for (const s of agentStates) { if (s?.agent && (s?.scope || "global") === "global") ownerSet.add(s.agent); }
  const ownerSlugs = Array.from(ownerSet).sort();

  const ownerFilter = mem.ownerFilter || SENTINELS.FILTER_ALL;
  const kindFilter = mem.kindFilter || SENTINELS.FILTER_ALL;
  const query = (mem.searchText || "").trim().toLowerCase();
  const filterSig = `${ownerFilter}\0${kindFilter}\0${selectedProject}\0${query}`;
  if (mem._lastFilterSig !== undefined && mem._lastFilterSig !== filterSig) {
    mem.displayLimit = DEFAULT_MEMORY_LIMIT;
  }
  mem._lastFilterSig = filterSig;

  const filtered = unified.filter((item) => {
    if (isProjectFiltered && item.source === "hub" && item.beadId) {
      const linkedBead = beadsById[item.beadId];
      if (linkedBead && !beadMatchesProject(linkedBead, selectedProject)) return false;
    }
    if (ownerFilter === "shared" && item.source !== "bd") return false;
    if (ownerFilter !== SENTINELS.FILTER_ALL && ownerFilter !== "shared" && item.owner !== ownerFilter) return false;
    if (kindFilter !== SENTINELS.FILTER_ALL && item.kind !== kindFilter) return false;
    if (!query) return true;
    return [item.title, item.content, item.ownerLabel, item.kind, item.beadId, item.scope || ""].join(" ").toLowerCase().includes(query);
  });
  const displayLimit = Math.max(DEFAULT_MEMORY_LIMIT, Number(mem.displayLimit) || DEFAULT_MEMORY_LIMIT);
  const visibleItems = filtered.length > displayLimit ? filtered.slice(0, displayLimit) : filtered;
  const hiddenCount = Math.max(0, filtered.length - visibleItems.length);

  const focusedCtx = resolveFocusedContext(state, agents(), allTerms, focused(), shared(SHARED_KEYS.SELECTED_TERMINAL));
  const canAdd = state.hubOnline || state.bdOnline;
  const hasCopilot = hasHubFeature(state, "shepherd_copilot");
  const feedback = statusFeedbackBanner(t, "memory-feedback", mem.error, mem.status);
  const ownerMenu = buildMemoryOwnerMenu(state, mem, ownerSlugs, ownerFilter);
  const headerActions = renderMemoryHeaderActions(view, t, state, mem, { canAdd, hasCopilot, isProjectFiltered, selectedProject });

  return v_flex()
    .id("team-panel-memory")
    .size_full()
    .min_h(0)
    .bg(t.canvas)
    .text_color(t.foreground)
    .child(panelHeader(t, "memory", "Memory", `${stateEntryCount} role memories, ${memories.length} memories, ${notes.length} notes`, headerActions))
    .child(renderMemoryFiltersBar(t, mem, ownerMenu, kindFilter, projects, selectedProject, focusedCtx))
    .when(!state.hubOnline || !state.bdOnline, (el) =>
      el.child(offlineBanner(t, "memory-offline-banner", state.offlineReason || "team-hub or bd serve is offline", (_e, evCx) => triggerMemoryRefresh(view, mem, evCx))),
    )
    .when(Boolean(feedback), (el) => el.child(feedback))
    .child(
      v_flex()
        .id("memory-list-scroll")
        .flex_1()
        .min_h(0)
        .p(14)
        .gap(8)
        .overflow_y_scrollbar()
        .when(filtered.length === 0, (el) =>
          el.child(div().p(14).rounded(8).bg(t.surface).border_1().border_color(t.border).text_size(12).text_color(t.dim).child("No memories or notes match the current filter.")),
        )
        .children(visibleItems.map((item) => renderMemoryCard(view, t, state, item, focusedCtx)))
        .when(filtered.length > DEFAULT_MEMORY_LIMIT, (el) =>
          el.child(renderMemoryPager(t, mem, visibleItems.length, filtered.length, hiddenCount, displayLimit)),
        ),
    );
}
