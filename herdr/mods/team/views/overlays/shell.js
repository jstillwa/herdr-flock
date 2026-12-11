// Shared overlay shell, preflight checks, repo probing, and profile filters.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex, InputState } from "gpui-base";
import { checking, exec, home, machines, closeOverlay, props } from "herdr";
import { SENTINELS } from "../../constants.js";
import { bindField, setField, createAsyncHydrator } from "../ui.js";
import {
  formatPriority,
  iconPath,
  isMachineOffline,
} from "../helpers.js";
import {
  SEARCH_MIN_ITEMS,
  clearDropdownSearch,
  collectAgentFolders,
  renderDropdown,
  renderSearchInputBox,
} from "../dropdown.js";
import {
  getLaunchOfflineReasons,
  resolveTeamLeadSlug,
  getLaunchPreflightChecks,
  preflightNotice,
  isLocalMacOs,
  isLocalLinux,
} from "./preflight.js";

export {
  getLaunchOfflineReasons,
  resolveTeamLeadSlug,
  getLaunchPreflightChecks,
  preflightNotice,
};

export {
  buildLaunchFailureEntry,
  extractLaunchedEntries,
  resolveLaunchTargets,
  probeLaunchedTerminals,
  probeWatchedTerminalsOnce,
  checkImmediateLaunchCrash,
  runLaunchAndFocus,
  retryLaunchFailure,
} from "./launch_probe.js";

export {
  renderLaunchFailedCard,
  renderLaunchStepProgress,
  renderLaunchOverlayFeedback,
} from "./launch_probe_ui.js";

export function overlayShell(view, t, title, bodyEl, footerEl = null) {
  const ovId = props()?.overlay;
  return v_flex()
    .id("team-overlay-root")
    .track_focus(view.handle)
    .on_key_down((e, evCx) => {
      if (e.key === "escape" && ovId) {
        closeOverlay(ovId);
        evCx.stop_propagation();
      }
    })
    .size_full()
    .min_h(0)
    .p(16)
    .gap(12)
    .bg(t.popover)
    .text_color(t.foreground)
    .child(
      h_flex()
        .flex_none()
        .items_center()
        .justify_between()
        .child(div().text_size(15).font_semibold().child(title))
        .child(
          div()
            .id("team-overlay-close")
            .px(7)
            .py(3)
            .rounded(6)
            .text_size(11.5)
            .text_color(t.dim)
            .tooltip("Close dialog (Esc)")
            .cursor_pointer()
            .hover((s) => s.bg(t.hover).text_color(t.foreground))
            .on_click(() => ovId && closeOverlay(ovId))
            .child("Esc"),
        ),
    )
    .child(bodyEl)
    .when(Boolean(footerEl), (el) => el.child(footerEl));
}

export function overlayOfflineWarning(t, id, reasons) {
  if (!reasons || reasons.length === 0) return null;
  return h_flex()
    .id(id)
    .flex_none()
    .p(8)
    .gap(6)
    .items_center()
    .rounded(6)
    .bg(t.blocked + "1A")
    .border_1()
    .border_color(t.blocked + "55")
    .child(svg(iconPath("alert")).size(13).flex_none().text_color(t.blocked))
    .child(
      div()
        .flex_1()
        .text_size(11.5)
        .text_color(t.blocked)
        .child(`Offline: ${reasons.join("; ")}. Actions gated until reachable.`),
    );
}

export function bindRepoInput(ovState, initialRepo) {
  return bindField(
    ovState,
    "repo",
    InputState.new({
      value: initialRepo,
      placeholder: "~/work/project",
    }),
    {
      onDirty: () => {
        ovState.repoDirty = true;
      },
    },
  );
}

export function scheduleOverlayRepoSync(ovState, cx, nextRepo) {
  if (!ovState._repoHydrator) {
    ovState._repoHydrator = createAsyncHydrator(
      (repo) => {
        const clean = String(repo ?? "");
        if (ovState.repo === clean && (!ovState.repoInput || ovState.repoInput.value() === clean)) {
          return "";
        }
        return `repo:${clean}`;
      },
      (repo) => {
        if (!ovState.repoDirty) {
          setField(ovState, "repo", ovState.repoInput, repo);
        }
      },
    );
  }
  ovState._repoHydrator(cx, nextRepo);
}

export function resolveDefaultRepoForMachine(state, machine = "") {
  const cleanMachine = String(machine || "").trim();
  const repos = state?.config?.repos;
  if (cleanMachine && repos && typeof repos === "object" && repos[cleanMachine]) {
    return String(repos[cleanMachine]);
  }
  return String(state?.config?.default_repo || "");
}

export function syncOverlayDefaultRepo(ovState, cx, state, machine = "") {
  const targetMachine = String(machine || ovState?.machine || state?.config?.default_machine || "").trim();
  const cfgRepo = resolveDefaultRepoForMachine(state, targetMachine);
  if (!ovState.repoDirty && ovState.repoInput && cfgRepo && ovState.repo !== cfgRepo) {
    scheduleOverlayRepoSync(ovState, cx, cfgRepo);
  }
}

export function probeOverlayRepo(cx, ovState, repo, machine, opts = {}) {
  if (checking()) return;
  const cleanRepo = String(repo || "").trim();
  const cleanMachine = String(machine || "").trim() || "local";
  const resetProbe = () => {
    ovState.repoProbeSeq = (ovState.repoProbeSeq || 0) + 1;
    ovState.repoProbeKey = "";
    ovState.repoProbeStatus = "unknown";
    ovState.repoProbeMsg = "";
  };
  if (!cleanRepo) {
    resetProbe();
    return;
  }
  const localIsMac = isLocalMacOs();
  const localIsLinux = isLocalLinux();
  if (cleanMachine !== "local" && cleanRepo.startsWith("/Users/")) {
    resetProbe();
    return;
  }
  if (cleanMachine === "local" && localIsMac && cleanRepo.startsWith("/home/")) {
    resetProbe();
    return;
  }
  if (cleanMachine === "local" && !localIsMac && localIsLinux && cleanRepo.startsWith("/Users/")) {
    resetProbe();
    return;
  }
  if (cleanMachine !== "local" && (cleanRepo === "~" || cleanRepo.startsWith("~/"))) {
    resetProbe();
    return;
  }
  if (isMachineOffline(cleanMachine, machines())) {
    resetProbe();
    return;
  }

  const key = `${cleanMachine}|${cleanRepo}`;
  if (ovState.repoProbeKey === key) return;

  const mySeq = (ovState.repoProbeSeq = (ovState.repoProbeSeq || 0) + 1);
  ovState.repoProbeKey = key;
  ovState.repoProbeStatus = "checking";
  ovState.repoProbeMsg = "";

  let resolvedPath = cleanRepo;
  if (cleanMachine === "local") {
    if (resolvedPath === "~") {
      resolvedPath = home();
    } else if (resolvedPath.startsWith("~/")) {
      resolvedPath = `${home()}/${resolvedPath.slice(2)}`;
    }
  }

  const debounceMs = Number.isFinite(opts?.debounceMs) ? Math.max(0, Number(opts.debounceMs)) : 250;
  cx.spawn(async (asyncCx) => {
    try {
      if (debounceMs > 0 && typeof asyncCx?.sleep === "function") {
        await asyncCx.sleep(debounceMs);
      }
      if (ovState.repoProbeSeq !== mySeq || ovState.repoProbeKey !== key) return;
      const res = await exec("test", ["-d", resolvedPath], {
        on: cleanMachine === "local" ? null : cleanMachine,
        timeout: 4000,
      });
      if (ovState.repoProbeSeq !== mySeq || ovState.repoProbeKey !== key) return;
      const stderr = String(res?.stderr || "").trim();
      if (res?.code === 0) {
        ovState.repoProbeStatus = "exists";
        ovState.repoProbeMsg = "";
      } else if (res?.code === 1 && !stderr) {
        ovState.repoProbeStatus = "missing";
        ovState.repoProbeMsg = "";
      } else {
        ovState.repoProbeStatus = "error";
        ovState.repoProbeMsg = stderr || String(res?.stdout || "").trim() || `exit ${res?.code ?? "unknown"}`;
      }
    } catch (e) {
      if (ovState.repoProbeSeq !== mySeq || ovState.repoProbeKey !== key) return;
      ovState.repoProbeStatus = "error";
      ovState.repoProbeMsg = String(e?.message || e || "probe failed").trim();
    }
    asyncCx.notify();
  });
}

export function renderMachinePicker(t, idPrefix, machineChoices, selectedMachine, connectedMachines, onSelect, opts = {}) {
  const {
    showOffline = true,
    px = 9,
    py = 4,
    rounded = 6,
    textSize = 11.5,
    gap = 6,
    inactiveBg = t.surface,
    open = false,
    onOpenChange = null,
    searchState = null,
    dropdownWidth = 240,
  } = opts;
  const list = Array.isArray(machineChoices) ? machineChoices : [];
  if (list.length > SEARCH_MIN_ITEMS && typeof onOpenChange === "function") {
    const selDown = showOffline && isMachineOffline(selectedMachine, connectedMachines);
    const triggerLabel = selectedMachine
      ? (selDown ? `${selectedMachine} (offline)` : selectedMachine)
      : "Select machine...";
    return renderDropdown(t, {
      id: `${idPrefix}-dropdown`,
      open: Boolean(open),
      onOpenChange,
      triggerLabel,
      compact: true,
      width: dropdownWidth,
      tooltip: "Select target machine",
      searchState,
      items: list.map((m) => {
        const mDown = showOffline && isMachineOffline(m, connectedMachines);
        return {
          value: m,
          label: mDown ? `${m} (offline)` : m,
          badge: mDown ? "offline" : "",
          tooltip: mDown ? `Machine ${m} is offline` : `Select machine ${m}`,
          active: selectedMachine === m,
          onSelect: (evCx) => onSelect(m, evCx),
        };
      }),
    });
  }
  return h_flex()
    .flex_wrap()
    .gap(gap)
    .children(
      list.map((m) => {
        const active = selectedMachine === m;
        const mDown = showOffline && isMachineOffline(m, connectedMachines);
        return div()
          .id(`${idPrefix}-${m}`)
          .px(px)
          .py(py)
          .flex_none()
          .rounded(rounded)
          .border_1()
          .border_color(active ? (mDown ? t.blocked : t.accent) : t.border)
          .bg(active ? t.selected : inactiveBg)
          .text_size(textSize)
          .text_color(mDown ? t.blocked : (active ? t.foreground : t.muted))
          .tooltip(mDown ? `Machine ${m} is offline` : `Select machine ${m}`)
          .cursor_pointer()
          .hover((s) => s.bg(t.hover).text_color(t.foreground))
          .on_click((_e, evCx) => onSelect(m, evCx))
          .child(mDown ? `${m} (offline)` : m);
      }),
    );
}

export function renderBeadPicker(t, idPrefix, orderedBeads, selectedBead, onSelect, opts = {}) {
  const {
    noneLabel = "None (ad-hoc)",
    noneSublabel = "",
    px = 9,
    py = 5,
    rounded = 6,
    textSize = 11.5,
    gap = 4,
    inactiveBg = t.surface,
    showPriority = false,
    limit = 15,
    searchState = null,
  } = opts;
  const rawList = Array.isArray(orderedBeads) ? orderedBeads : [];
  const rawQuery = String(searchState?.value || "");
  const query = rawQuery.trim().toLowerCase();
  const showSearch = Boolean(searchState?.input) && (rawList.length > SEARCH_MIN_ITEMS || Boolean(query));
  const filtered = query
    ? rawList.filter((b) =>
        `${b?.id || ""} ${b?.title || ""} ${b?.project || ""} ${b?.status || ""}`.toLowerCase().includes(query),
      )
    : rawList;
  const visibleBeads = filtered.slice(0, limit);
  if (searchState) {
    searchState._onDropdownSubmit = (evCx) => {
      if (visibleBeads.length > 0) {
        onSelect(visibleBeads[0].id, evCx);
      }
    };
  }
  return v_flex()
    .gap(gap)
    .on_key_down((e, evCx) => {
      const k = String(e?.key || "").toLowerCase();
      if (k === "escape" && query && searchState?.input) {
        clearDropdownSearch(searchState, null, null, evCx);
        searchState.input.focus?.();
        evCx?.notify?.();
        evCx?.stop_propagation?.();
      } else if (k === "enter" && query && visibleBeads.length > 0) {
        onSelect(visibleBeads[0].id, evCx);
        evCx?.stop_propagation?.();
      }
    })
    .when(showSearch, (el) =>
      el.child(renderSearchInputBox(t, `${idPrefix}-search-wrap`, searchState.input)),
    )
    .child(
      h_flex()
        .id(`${idPrefix}-none`)
        .px(px)
        .py(py)
        .gap(8)
        .items_center()
        .rounded(rounded)
        .border_1()
        .border_color(!selectedBead ? t.accent : t.border)
        .bg(!selectedBead ? t.selected : inactiveBg)
        .text_size(textSize)
        .tooltip("No target bead (ad-hoc)")
        .cursor_pointer()
        .hover((s) => s.bg(t.hover))
        .on_click((_e, evCx) => onSelect("", evCx))
        .child(div().font_semibold().text_color(!selectedBead ? t.accent : t.foreground).child(noneLabel))
        .when(Boolean(noneSublabel), (el) =>
          el.child(div().flex_1().min_w(0).truncate().text_size(10.5).text_color(t.dim).child(noneSublabel)),
        ),
    )
    .when(query && visibleBeads.length === 0, (el) =>
      el.child(
        div()
          .id(`${idPrefix}-empty`)
          .px(px)
          .py(py)
          .text_size(11)
          .text_color(t.dim)
          .child("No matches"),
      ),
    )
    .children(
      visibleBeads.map((b) => {
        const active = selectedBead === b.id;
        return h_flex()
          .id(`${idPrefix}-${b.id}`)
          .px(px)
          .py(py)
          .gap(8)
          .items_center()
          .rounded(rounded)
          .border_1()
          .border_color(active ? t.accent : t.border)
          .bg(active ? t.selected : inactiveBg)
          .text_size(textSize)
          .tooltip(`Select bead ${b.id}${b.title ? `: ${b.title}` : ""}`)
          .cursor_pointer()
          .hover((s) => s.bg(t.hover))
          .on_click((_e, evCx) => onSelect(b.id, evCx))
          .child(div().font_semibold().text_color(t.accent).child(b.id))
          .child(div().flex_1().min_w(0).truncate().child(b.title || b.id))
          .when(Boolean(showPriority), (el) =>
            el.child(div().text_size(Math.max(10, textSize - 1)).text_color(t.dim).child(formatPriority(b.priority))),
          );
      }),
    );
}

export function filterProfilesBySearchAndFolder(profiles, ovState) {
  const folder = ovState.folderFilter || SENTINELS.ALL;
  const q = String(ovState.agentFilterVal || "").trim().toLowerCase();
  return (profiles || []).filter((p) => {
    const pFolder = String(p?.folder || "").trim();
    if (folder === SENTINELS.UNGROUPED) {
      if (pFolder) return false;
    } else if (folder !== SENTINELS.ALL) {
      if (pFolder !== folder) return false;
    }
    if (!q) return true;
    const hay = [
      p.slug,
      p.display_name || "",
      p.role || "",
      p.harness || "",
      p.model || "",
      p.folder || "",
      p.description || "",
    ]
      .join(" ")
      .toLowerCase();
    return hay.includes(q);
  });
}

export function renderProfileFilterBar(t, idPrefix, profiles, ovState) {
  const list = Array.isArray(profiles) ? profiles : [];
  const folders = collectAgentFolders(list);
  const query = String(ovState.agentFilterVal || "").trim();
  const showSearch = Boolean(ovState.agentFilterInput) && (list.length > SEARCH_MIN_ITEMS || Boolean(query));
  if (!showSearch && folders.length === 0) return null;
  const activeFolder = ovState.folderFilter || SENTINELS.ALL;
  const folderLabel =
    activeFolder === SENTINELS.ALL
      ? "All folders"
      : activeFolder === SENTINELS.UNGROUPED
        ? "Ungrouped"
        : activeFolder;
  return h_flex()
    .id(`${idPrefix}-filter-bar`)
    .gap(6)
    .items_center()
    .when(showSearch, (el) =>
      el.child(
        renderSearchInputBox(t, `${idPrefix}-agent-search`, ovState.agentFilterInput, {
          flex1: true,
        }).on_key_down((e, evCx) => {
          const k = String(e?.key || "").toLowerCase();
          if (k === "escape" && query) {
            clearDropdownSearch(ovState.agentFilterSearch, ovState.agentFilterInput, () => {
              ovState.agentFilterVal = "";
            }, evCx);
            ovState.agentFilterInput?.focus?.();
            evCx?.notify?.();
            evCx?.stop_propagation?.();
          }
        }),
      ),
    )
    .when(folders.length > 0 || showSearch, (el) =>
      el.child(
        renderDropdown(t, {
          id: `${idPrefix}-folder-filter`,
          open: Boolean(ovState.folderFilterOpen),
          onOpenChange: (next, evCx) => {
            ovState.folderFilterOpen = Boolean(next);
            evCx.notify();
          },
          triggerPrefix: "Folder:",
          triggerLabel: folderLabel,
          compact: true,
          width: 220,
          tooltip: "Filter agent profiles by folder",
          searchState: ovState.folderFilterSearch || null,
          sections: [
            {
              heading: "",
              items: [
                {
                  value: SENTINELS.ALL,
                  label: "All folders",
                  tooltip: "Show agent profiles from all folders",
                  active: activeFolder === SENTINELS.ALL,
                  onSelect: (evCx) => {
                    ovState.folderFilter = SENTINELS.ALL;
                    evCx.notify();
                  },
                },
                ...folders.map((f) => ({
                  value: f,
                  label: f,
                  tooltip: `Filter list to folder ${f}`,
                  active: activeFolder === f,
                  onSelect: (evCx) => {
                    ovState.folderFilter = f;
                    evCx.notify();
                  },
                })),
                {
                  value: SENTINELS.UNGROUPED,
                  label: "Ungrouped",
                  tooltip: "Show agent profiles without a folder",
                  active: activeFolder === SENTINELS.UNGROUPED,
                  onSelect: (evCx) => {
                    ovState.folderFilter = SENTINELS.UNGROUPED;
                    evCx.notify();
                  },
                },
              ],
            },
          ],
        }),
      ),
    );
}
