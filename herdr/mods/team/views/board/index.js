// Board view shell (state partitioning and layout dispatch).

import { InputState, v_flex } from "gpui-base";
import { agents, terminals, focused, shared, openOverlay } from "herdr";
import { SHARED_KEYS, SENTINELS } from "../../constants.js";
import { bindField, offlineBanner, projectOptimisticState } from "../ui.js";
import { createDropdownSearchState } from "../dropdown.js";
import {
  openBeadDetail,
  partitionBeads,
  isBeadArchived,
  isQuestionOpen,
  beadMatchesProject,
  isCanonicalTerminal,
  machineDisplayLabel,
  normalizeTerminalAddress,
  routeForCanonicalTerminal,
} from "../helpers.js";
import { resolveFleetIndexes } from "../helpers/fleet_indexes.js";
import { renderBoardToolbar } from "./toolbar.js";
import { renderBoardKanban } from "./kanban.js";
import { renderBoardList } from "./list_view.js";

export { openBeadDetail };

export function initBoardState() {
  const board = {
    viewMode: "board",
    filter: SENTINELS.FILTER_ALL,
    searchText: "",
    searchFocused: false,
    showArchived: false,
    archiving: false,
    assigneeMenuOpen: false,
    projectMenuOpen: false,
    searchInput: null,
  };
  board.searchInput = bindField(board, "searchText", InputState.new({ placeholder: "Search tasks..." }), {
    focusKey: "searchFocused",
  });
  board.assigneeSearch = createDropdownSearchState({ placeholder: "Search assignees..." });
  board.projectSearch = createDropdownSearchState({ placeholder: "Search projects..." });
  return board;
}

export function openBoardCardMenu(bead, liveTermAddr = "", colName = "") {
  if (!bead || !bead.id) return;
  openOverlay({
    mod: "team",
    kind: "popup",
    at: "pointer",
    width: 256,
    height: 420,
    props: {
      role: "overlay",
      overlayKind: "bead-menu",
      bead: {
        id: bead.id,
        title: bead.title || bead.id,
        status: bead.status || "open",
        priority: bead.priority ?? 2,
        labels: Array.isArray(bead.labels) ? [...bead.labels] : [],
        assignee: bead.assignee || "",
      },
      liveTermAddr: liveTermAddr || "",
      column: colName || "",
    },
  });
}

function buildBoardTerminalContext(allTerms, liveAgents, assignmentsByBead, runsByBead, idCtx, fleetIndexes) {
  const blockedBeadSet = new Set();
  const termsByAddr = {};
  const liveTermsByCanonicalMap = new Map();
  const liveTermByBead = {};
  for (const term of allTerms) {
    if (!term?.address) continue;
    termsByAddr[term.address] = term;
    if (term.state === "live") {
      if (idCtx) {
        const norm = normalizeTerminalAddress(term.address, idCtx);
        if (norm.ok && norm.canonical) liveTermsByCanonicalMap.set(norm.canonical, term);
      }
      const bid = term.labels?.["team.bead"];
      if (bid && !liveTermByBead[bid]) liveTermByBead[bid] = term.address;
    }
  }
  for (const a of liveAgents) {
    if (a.status === "blocked" || a.status === "error") {
      const norm = idCtx ? normalizeTerminalAddress(a.address, idCtx) : null;
      const term = termsByAddr[a.address] || (norm?.ok ? liveTermsByCanonicalMap.get(norm.canonical) : null);
      const bid = term?.labels?.["team.bead"];
      if (bid) blockedBeadSet.add(bid);
    }
  }
  for (const row of Object.values(assignmentsByBead)) {
    if (row?.bead_id && row.terminal_live && (row.terminal_status === "blocked" || row.terminal_status === "error")) {
      blockedBeadSet.add(row.bead_id);
    }
  }
  const termsLookup = fleetIndexes.termsByCanonical instanceof Map && fleetIndexes.termsByCanonical.size > 0
    ? fleetIndexes.termsByCanonical
    : liveTermsByCanonicalMap;
  const liveTermForBead = (beadId) => {
    const assigned = assignmentsByBead[beadId] || null;
    if (assigned?.terminal_live && isCanonicalTerminal(assigned.terminal) && idCtx) {
      const route = routeForCanonicalTerminal(assigned.terminal, idCtx, termsLookup);
      if (route.ok && route.uiAddress) return route.uiAddress;
    }
    const run = runsByBead[beadId] || null;
    if (run && run.identity_state !== "unresolved" && isCanonicalTerminal(run.terminal) && idCtx) {
      const liveTerm = liveTermsByCanonicalMap.get(run.terminal);
      if (liveTerm) {
        const route = routeForCanonicalTerminal(run.terminal, idCtx, termsLookup);
        if (route.ok && route.uiAddress) return route.uiAddress;
      }
    }
    return liveTermByBead[beadId] || "";
  };
  return { blockedBeadSet, liveTermForBead };
}

export function renderBoard(view, _cx, t, rawState) {
  const state = projectOptimisticState(view?.client, rawState);
  const b = view.board;
  b.showArchived = Boolean(b.showArchived);
  b.archiving = Boolean(b.archiving);
  const showArchived = b.showArchived;
  const archiving = b.archiving;

  const allBeads = state.beads || [];
  const liveAgents = agents() || [];
  const allTerms = terminals() || [];
  const focusedInfo = focused();
  const fleetIndexes = resolveFleetIndexes(view, state, liveAgents, allTerms, focusedInfo);
  const {
    idCtx,
    runsByBead,
    latestRunsByBead,
    assignmentsByBead,
    projects,
  } = fleetIndexes;
  const rawProject = shared(SHARED_KEYS.PROJECT) || SENTINELS.FILTER_ALL;
  const selectedProject = rawProject !== SENTINELS.FILTER_ALL && projects.includes(rawProject)
    ? rawProject
    : SENTINELS.FILTER_ALL;

  const openQSet = new Set();
  for (const q of state.questions || []) {
    if (isQuestionOpen(q) && q.bead_id) openQSet.add(q.bead_id);
  }

  const { blockedBeadSet, liveTermForBead } = buildBoardTerminalContext(
    allTerms,
    liveAgents,
    assignmentsByBead,
    runsByBead,
    idCtx,
    fleetIndexes,
  );

  const boardPart = typeof fleetIndexes.getBoardPartition === "function"
    ? fleetIndexes.getBoardPartition(selectedProject, showArchived)
    : null;
  const projectBeads = boardPart
    ? boardPart.projectBeads
    : allBeads.filter((b) => beadMatchesProject(b, selectedProject));
  const archivedDoneCount = boardPart
    ? boardPart.archivedDoneCount
    : projectBeads.filter((b) => b?.status === "closed" && isBeadArchived(b)).length;
  const visibleProjectBeads = boardPart
    ? boardPart.visibleProjectBeads
    : (showArchived
      ? projectBeads
      : projectBeads.filter((b) => !(b?.status === "closed" && isBeadArchived(b))));

  const rawCols = boardPart
    ? boardPart.rawCols
    : partitionBeads(visibleProjectBeads, state.readyIds, runsByBead, assignmentsByBead);

  const beadOwner = (bead) => {
    const a = bead?.id ? assignmentsByBead[bead.id] : null;
    if (a) return String(a.owner || "");
    const r = bead?.id ? (runsByBead[bead.id] || latestRunsByBead[bead.id] || null) : null;
    return String(bead?.assignee || r?.agent || "");
  };

  const assigneeSet = new Set();
  for (const b of projectBeads) {
    if (b?.status !== "closed") {
      const owner = beadOwner(b);
      if (owner) assigneeSet.add(owner);
    }
  }
  const activeAssignees = Array.from(assigneeSet).sort();

  const filterKey = b.filter || SENTINELS.FILTER_ALL;
  const query = (b.searchText || "").trim().toLowerCase();
  const attentionItems = fleetIndexes.getAttentionItems(selectedProject);
  const attentionBeadIds = new Set(attentionItems.map((it) => it.beadId).filter(Boolean));

  const matchesFilter = (bead) => {
    const run = runsByBead[bead.id] || null;
    const assigned = assignmentsByBead[bead.id] || null;
    const owner = beadOwner(bead);
    if (filterKey === "asks_me") {
      if (bead.status === "closed") return false;
      if (!attentionBeadIds.has(bead.id)) return false;
    } else if (filterKey === "unassigned") {
      if (owner) return false;
    } else if (filterKey.startsWith("assignee:")) {
      const target = filterKey.slice("assignee:".length);
      if (owner !== target) return false;
    }
    if (!query) return true;
    const hay = [
      bead.id,
      bead.title || "",
      bead.description || "",
      bead.assignee || "",
      owner,
      ...(Array.isArray(bead.labels) ? bead.labels : []),
      assigned?.state || "",
      assigned?.terminal || "",
      run?.machine ? machineDisplayLabel(run.machine, idCtx) : "",
      run?.machine || "",
      run?.agent || "",
    ]
      .join(" ")
      .toLowerCase();
    return hay.includes(query);
  };

  const isUnfiltered = filterKey === SENTINELS.FILTER_ALL && !query;
  const filteredCols = isUnfiltered
    ? { ...rawCols, Done: [...(rawCols["Done"] || [])] }
    : partitionBeads(
      visibleProjectBeads.filter(matchesFilter),
      state.readyIds,
      runsByBead,
      assignmentsByBead,
    );
  const doneSorted = isUnfiltered && boardPart
    ? boardPart.doneSorted
    : [...(filteredCols["Done"] || [])].sort((a, b) => {
      const ta = String(a?.updated_at || a?.closed_at || "");
      const tb = String(b?.updated_at || b?.closed_at || "");
      return tb < ta ? -1 : (tb > ta ? 1 : 0);
    });
  const filteredDoneTotal = doneSorted.length;
  const activeDoneIds = isUnfiltered && boardPart
    ? boardPart.activeDoneIds
    : doneSorted.filter((b) => b?.id && !isBeadArchived(b)).map((b) => b.id);
  filteredCols["Done"] = doneSorted.slice(0, 50);

  const isDegraded = !state.hubOnline || !state.bdOnline;
  const canArchiveDone = state.bdOnline && !archiving && activeDoneIds.length > 0;
  const activeProject = selectedProject !== SENTINELS.FILTER_ALL ? selectedProject : "";
  const viewMode = b.viewMode === "list" ? "list" : "board";

  const ctx = {
    idCtx,
    rawCols,
    filteredCols,
    filteredDoneTotal,
    runsByBead,
    latestRunsByBead,
    assignmentsByBead,
    allTerms,
    runs: state.runs,
    agentProfiles: state.agentProfiles,
    state,
    liveTermForBead,
    openQSet,
    blockedBeadSet,
    activeDoneIds,
    archivedDoneCount,
    showArchived,
    archiving,
    canArchiveDone,
    activeAssignees,
    filterKey,
    projects,
    selectedProject,
    activeProject,
    viewMode,
    openBeadDetail,
    openBoardCardMenu,
  };

  return v_flex()
    .id("team-board-root")
    .size_full()
    .min_h(0)
    .bg(t.canvas)
    .text_color(t.foreground)
    .child(renderBoardToolbar(view, t, state, ctx))
    .when(isDegraded, (el) =>
      el.child(
        offlineBanner(
          t,
          "board-offline-banner",
          state.offlineReason || "team-hub or bd serve is offline (showing stale snapshot)",
          (_e, evCx) => view.forceRefresh(evCx),
        ),
      ),
    )
    .when(viewMode === "board", (el) => el.child(renderBoardKanban(view, t, state, ctx)))
    .when(viewMode === "list", (el) => el.child(renderBoardList(t, ctx)));
}
