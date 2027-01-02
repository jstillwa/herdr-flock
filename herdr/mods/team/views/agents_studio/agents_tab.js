// Agents sub-tab and folder-grouped profile list for Agents & Teams Studio.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking, shared } from "herdr";
import { SHARED_KEYS, SENTINELS } from "../../constants.js";
import { formatGroupLabel, formatModelWithThinking } from "../helpers.js";
import {
  SEARCH_MIN_ITEMS,
  clearDropdownSearch,
  collectAgentFolders,
  groupProfilesByFolder,
  renderDropdown,
  renderSearchInputBox,
} from "../dropdown.js";
import { loadAgentIntoEditor, scheduleAgentLoad, renderAgentEditor } from "../agent_editor.js";
import { ensureHarnessModelsLoaded } from "../model_picker.js";
import { renderRoomodesPanel } from "./roomodes_panel.js";

export function syncHosts(view, cx) {
  if (checking()) return;
  const st = view.studio;
  if (!st || st.busy) return;
  st.busy = true;
  st.error = "";
  st.status = "";
  cx.notify();

  cx.spawn(async (asyncCx) => {
    const startedAt = Date.now();
    try {
      const aRes = await view.client.runTeamCli(["agents", "sync", "--json"]);
      if (!aRes?.ok) {
        const elapsedSec = ((Date.now() - startedAt) / 1000).toFixed(1);
        st.error = `agents sync failed after ${elapsedSec}s: ${aRes?.error || "unknown error"}`;
        return;
      }
      const tRes = await view.client.runTeamCli(["teams", "sync", "--json"]);
      const elapsedSec = ((Date.now() - startedAt) / 1000).toFixed(1);
      if (!tRes?.ok) {
        st.error = `agents synced, but teams sync failed after ${elapsedSec}s: ${tRes?.error || "unknown error"}`;
        return;
      }
      st.status = `Synced agents & teams to local config (~/.config/herdr-team/) in ${elapsedSec}s`;
      view.bumpRefresh();
    } catch (e) {
      const elapsedSec = ((Date.now() - startedAt) / 1000).toFixed(1);
      st.error = `Sync failed after ${elapsedSec}s: ${String(e?.message || e)}`;
    } finally {
      st.busy = false;
      asyncCx.notify();
    }
  });
}

export function folderSlug(name) {
  const clean = String(name || "")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
  return clean || "ungrouped";
}

export function renderAgentProfileCard(view, t, st, ed, p, showFolderTag = false) {
  const active = !ed?.isNew && ed?.slug === p.slug && !st.roomodesMode;
  const groups = Array.isArray(p.groups) ? p.groups : [];
  const folderName = String(p.folder || "").trim();
  return v_flex()
    .id(`studio-agent-card-${p.slug}`)
    .flex_none()
    .p(9)
    .gap(4)
    .rounded(8)
    .border_1()
    .border_color(active ? t.accent : t.border)
    .bg(active ? t.selected : t.surface)
    .tooltip(`Edit agent profile ${p.display_name || p.slug}`)
    .cursor_pointer()
    .hover((s) => s.bg(t.hover))
    .on_click((_e, evCx) => {
      st.roomodesMode = "";
      st.selectedAgentSlug = p.slug;
      loadAgentIntoEditor(view, p, false, { cx: evCx });
      evCx.notify();
    })
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(
          div()
            .flex_1()
            .min_w(0)
            .truncate()
            .text_size(12.5)
            .font_semibold()
            .child(p.display_name || p.slug),
        )
        .child(
          div()
            .max_w(110)
            .truncate()
            .px(5)
            .py(1)
            .rounded(4)
            .bg(t.accent + "20")
            .text_size(10)
            .font_medium()
            .text_color(t.accent)
            .child(p.role || "Agent"),
        )
        .when(Boolean(p.bypass_permissions), (inner) =>
          inner.child(
            div()
              .id(`studio-agent-card-${p.slug}-bypass`)
              .px(5)
              .py(1)
              .rounded(4)
              .bg(t.working + "22")
              .text_size(9.5)
              .font_semibold()
              .text_color(t.working)
              .child("bypass"),
          ),
        ),
    )
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .text_size(10.5)
        .text_color(t.muted)
        .child(div().text_color(t.dim).child(p.slug))
        .child(
          div()
            .flex_1()
            .min_w(0)
            .truncate()
            .child([p.harness, formatModelWithThinking(p.model, p.thinking)].filter(Boolean).join(" / ")),
        )
        .when(showFolderTag && Boolean(folderName), (inner) =>
          inner.child(
            div()
              .px(4)
              .py(1)
              .rounded(3)
              .bg(t.accent + "16")
              .text_size(9.5)
              .text_color(t.accent)
              .child(folderName),
          ),
        )
        .when(Boolean(p.default_machine), (inner) =>
          inner.child(
            div()
              .px(4)
              .py(1)
              .rounded(3)
              .bg(t.raised)
              .text_size(9.5)
              .text_color(t.muted)
              .child(p.default_machine),
          ),
        ),
    )
    .when(groups.length > 0, (inner) =>
      inner.child(
        h_flex()
          .flex_wrap()
          .gap(3)
          .children(
            groups.map((g, gIdx) => {
              const gName = Array.isArray(g) ? String(g[0] || "group") : String(g);
              return div()
                .id(`studio-agent-card-${p.slug}-g-${gIdx}`)
                .px(5)
                .py(1)
                .rounded(4)
                .bg(t.background)
                .border_1()
                .border_color(t.border)
                .text_size(9.5)
                .text_color(t.dim)
                .tooltip(formatGroupLabel(g))
                .child(gName);
            }),
          ),
      ),
    );
}

function renderAgentsListHeader(t, st, profiles, {
  existingFolders,
  folderCounts,
  ungroupedCount,
  folderFilterLabel,
}) {
  const query = String(st.agentSearchText || "").trim();
  const showSearch = Boolean(st.agentSearchInput) && (profiles.length > SEARCH_MIN_ITEMS || Boolean(query));
  return v_flex()
    .flex_none()
    .p(10)
    .gap(6)
    .border_b(1)
    .border_color(t.border)
    .child(
      h_flex()
        .justify_between()
        .items_center()
        .child(div().text_size(12).font_semibold().child("Agent Profiles"))
        .child(div().text_size(11).text_color(t.dim).child(String(profiles.length))),
    )
    .when(showSearch, (el) =>
      el.child(
        renderSearchInputBox(t, "studio-agent-search-box", st.agentSearchInput, {
          height: 28,
          textSize: 11.5,
          iconSize: 12,
        }).on_key_down((e, evCx) => {
          const k = String(e?.key || "").toLowerCase();
          if (k === "escape" && query) {
            clearDropdownSearch(st.agentSearchState, st.agentSearchInput, () => {
              st.agentSearchText = "";
            }, evCx);
            st.agentSearchInput?.focus?.();
            evCx?.notify?.();
            evCx?.stop_propagation?.();
          }
        }),
      ),
    )
    .child(
      renderDropdown(t, {
        id: "studio-agent-folder-filter",
        open: Boolean(st.agentFolderFilterOpen),
        onOpenChange: (next, evCx) => {
          st.agentFolderFilterOpen = Boolean(next);
          evCx.notify();
        },
        triggerPrefix: "Folder:",
        triggerLabel: folderFilterLabel,
        triggerWidth: "full",
        compact: true,
        width: 248,
        tooltip: "Filter agent profiles by folder",
        searchState: st.folderFilterSearch,
        sections: [
          {
            heading: "",
            items: [
              {
                value: SENTINELS.ALL,
                label: "All folders",
                badge: String(profiles.length),
                tooltip: "Show agent profiles from all folders",
                active: st.agentFilterFolder === SENTINELS.ALL,
                onSelect: (evCx) => {
                  st.agentFilterFolder = SENTINELS.ALL;
                  evCx.notify();
                },
              },
              ...existingFolders.map((f) => ({
                value: f,
                label: f,
                badge: String(folderCounts[f] || 0),
                tooltip: `Filter list to folder ${f}`,
                active: st.agentFilterFolder === f,
                onSelect: (evCx) => {
                  st.agentFilterFolder = f;
                  evCx.notify();
                },
              })),
              {
                value: SENTINELS.UNGROUPED,
                label: "Ungrouped",
                badge: String(ungroupedCount),
                tooltip: "Show agent profiles without a folder",
                active: st.agentFilterFolder === SENTINELS.UNGROUPED,
                onSelect: (evCx) => {
                  st.agentFilterFolder = SENTINELS.UNGROUPED;
                  evCx.notify();
                },
              },
            ],
          },
        ],
      }),
    );
}

function renderFolderSectionNodes(view, t, st, ed, sec, showFolderHeaders, query) {
  const nodes = [];
  if (showFolderHeaders && sec.folderLabel) {
    nodes.push(
      h_flex()
        .id(`studio-folder-row-${sec.fSlug}`)
        .flex_none()
        .gap(4)
        .items_center()
        .child(
          h_flex()
            .id(`studio-folder-hdr-${sec.fSlug}`)
            .flex_1()
            .min_w(0)
            .h(24)
            .px(6)
            .gap(5)
            .items_center()
            .rounded(5)
            .bg(t.background)
            .border_1()
            .border_color(t.border)
            .tooltip(sec.isCollapsed ? `Expand ${sec.folderLabel}` : `Collapse ${sec.folderLabel}`)
            .cursor_pointer()
            .hover((s) => s.bg(t.hover).border_color(t.accent))
            .on_click((_e, evCx) => {
              if (st.collapsedFolders.has(sec.folderKey)) {
                st.collapsedFolders.delete(sec.folderKey);
              } else {
                st.collapsedFolders.add(sec.folderKey);
              }
              evCx.notify();
            })
            .child(
              div()
                .flex_none()
                .text_size(10)
                .text_color(t.dim)
                .child(sec.isCollapsed ? "\u25b8" : "\u25be"),
            )
            .child(
              div()
                .flex_1()
                .min_w(0)
                .truncate()
                .text_size(10.5)
                .font_semibold()
                .text_color(t.muted)
                .child(sec.folderLabel),
            )
            .child(
              div()
                .flex_none()
                .px(5)
                .py(1)
                .rounded(4)
                .bg(t.raised)
                .text_size(9.5)
                .text_color(t.dim)
                .child(String(sec.items.length)),
            ),
        )
        .child(
          div()
            .id(`studio-folder-new-${sec.fSlug}`)
            .size(24)
            .flex_none()
            .flex()
            .items_center()
            .justify_center()
            .rounded(5)
            .border_1()
            .border_color(t.border)
            .bg(t.raised)
            .text_size(11.5)
            .font_semibold()
            .text_color(t.muted)
            .cursor_pointer()
            .hover((s) => s.bg(t.hover).text_color(t.foreground).border_color(t.accent))
            .tooltip(sec.folderName ? `New agent in ${sec.folderName}` : "New ungrouped agent")
            .on_click((_e, evCx) => {
              st.roomodesMode = "";
              loadAgentIntoEditor(view, { folder: sec.folderName }, true);
              evCx.notify();
            })
            .child("+"),
        ),
    );
  }
  if (!sec.isCollapsed) {
    for (const p of sec.items) {
      nodes.push(renderAgentProfileCard(view, t, st, ed, p, Boolean(query)));
    }
  }
  return nodes;
}

function renderAgentsListPane(view, t, st, ed, profiles, listCtx) {
  const { folderSections, showFolderHeaders, filtered, query } = listCtx;
  if (st.agentSearchState) {
    st.agentSearchState._onDropdownSubmit = (evCx) => {
      if (filtered.length > 0) {
        st.roomodesMode = "";
        st.selectedAgentSlug = filtered[0].slug;
        loadAgentIntoEditor(view, filtered[0], false, { cx: evCx });
        evCx?.notify?.();
      }
    };
  }
  return v_flex()
    .id("studio-agents-left")
    .w(268)
    .flex_none()
    .h_full()
    .min_h(0)
    .rounded(9)
    .border_1()
    .border_color(t.border)
    .bg(t.chrome)
    .child(renderAgentsListHeader(t, st, profiles, listCtx))
    .child(
      v_flex()
        .id("studio-agents-list-scroll")
        .flex_1()
        .min_h(0)
        .p(8)
        .gap(6)
        .overflow_y_scrollbar()
        .when(filtered.length === 0, (el) =>
          el.child(
            div()
              .p(12)
              .text_size(11.5)
              .text_color(t.dim)
              .child(profiles.length === 0 ? "No agent profiles found on hub." : "No matches"),
          ),
        )
        .children(
          folderSections.flatMap((sec) =>
            renderFolderSectionNodes(view, t, st, ed, sec, showFolderHeaders, query),
          ),
        ),
    );
}

function hasExternalProfileEdit(target, ed) {
  const mdChanged = Boolean(
    target.markdown &&
    ed.originalMarkdown &&
    target.markdown.replace(/\r\n/g, "\n") !== ed.originalMarkdown,
  );
  const hashChanged = Boolean(
    target.content_hash &&
    ed.originalContentHash &&
    String(target.content_hash) !== ed.originalContentHash,
  );
  return mdChanged || hashChanged;
}

export function renderAgentsSubtab(view, cx, t, state) {
  const st = view.studio;
  const ed = view.agentEd;
  const profiles = state.agentProfiles || [];
  const query = (st.agentSearchText || "").trim().toLowerCase();
  const existingFolders = collectAgentFolders(profiles);
  const folderCounts = {};
  let ungroupedCount = 0;
  for (const p of profiles) {
    const f = String(p?.folder || "").trim();
    if (f) folderCounts[f] = (folderCounts[f] || 0) + 1;
    else ungroupedCount += 1;
  }
  const activeFolderFilter = st.agentFilterFolder || SENTINELS.ALL;
  if (
    activeFolderFilter !== SENTINELS.ALL &&
    activeFolderFilter !== SENTINELS.UNGROUPED &&
    !existingFolders.includes(activeFolderFilter)
  ) {
    st.agentFilterFolder = SENTINELS.ALL;
  }

  const reqAgent = shared(SHARED_KEYS.STUDIO_SELECT_AGENT) || "";
  const reqNonce = Number(shared(SHARED_KEYS.STUDIO_SELECT_NONCE)) || 0;
  const reqKey = reqAgent ? `${reqAgent}::${reqNonce}` : "";
  if (reqAgent && reqKey !== st.lastSelectReqKey && profiles.length > 0) {
    const requested = profiles.find((p) => p.slug === reqAgent);
    if (requested) {
      st.lastSelectReqKey = reqKey;
      st.roomodesMode = "";
      st.selectedAgentSlug = requested.slug;
      scheduleAgentLoad(view, cx, requested, false, {
        onLoaded: () => {
          if (ed) {
            ed.stateAgentSlug = requested.slug;
            ed.stateScope = "global";
            ed.memoryDirty = false;
            ed.stateLoadedKey = "";
          }
          if (ed && ed.pendingOpenModelPicker && ed.modelPicker) {
            ed.pendingOpenModelPicker = false;
            ed.modelPicker.modelMenuOpen = true;
            ensureHarnessModelsLoaded(
              view,
              ed.modelPicker,
              cx,
              requested.harness || "claude",
              requested.default_machine || "local",
            );
            cx?.notify?.();
          }
        },
      });
    }
  }

  if (ed && !ed.isNew && profiles.length > 0) {
    const target = profiles.find((p) => p.slug === (st.selectedAgentSlug || ed.slug)) || profiles[0];
    if (target) {
      if (!ed.hasLoadedProfile) {
        st.selectedAgentSlug = target.slug;
        scheduleAgentLoad(view, cx, target, false);
      } else if (
        target.slug === ed.slug &&
        !ed.busy &&
        !ed.converting &&
        !ed.formDirty &&
        !ed.rawDirty &&
        hasExternalProfileEdit(target, ed)
      ) {
        scheduleAgentLoad(view, cx, target, false, { preserveFeedback: true });
      }
    }
  }

  const filtered = profiles.filter((p) => {
    const pFolder = String(p?.folder || "").trim();
    if (st.agentFilterFolder === SENTINELS.UNGROUPED) {
      if (pFolder) return false;
    } else if (st.agentFilterFolder !== SENTINELS.ALL) {
      if (pFolder !== st.agentFilterFolder) return false;
    }
    if (!query) return true;
    const hay = [
      p.slug,
      p.display_name,
      p.role,
      p.harness,
      p.model,
      p.thinking || "",
      p.folder || "",
      p.default_machine || "",
      p.description || "",
    ]
      .join(" ")
      .toLowerCase();
    return hay.includes(query);
  });

  const grouped = groupProfilesByFolder(filtered);
  const showFolderHeaders = existingFolders.length > 0 || st.agentFilterFolder !== SENTINELS.ALL;
  const seenFolderSlugs = new Set();
  const folderSections = grouped.map((grp, idx) => {
    const folderName = grp.folder;
    const folderLabel = grp.label || (showFolderHeaders ? "Ungrouped" : "");
    const folderKey = folderName || SENTINELS.UNGROUPED;
    let fSlug = folderSlug(folderLabel || folderKey);
    if (seenFolderSlugs.has(fSlug)) fSlug = `${fSlug}-${idx}`;
    seenFolderSlugs.add(fSlug);
    const isCollapsed = showFolderHeaders && st.collapsedFolders.has(folderKey);
    return { folderName, folderLabel, folderKey, fSlug, isCollapsed, items: grp.items };
  });

  const folderFilterLabel = st.agentFilterFolder === SENTINELS.ALL
    ? "All folders"
    : (st.agentFilterFolder === SENTINELS.UNGROUPED ? "Ungrouped" : st.agentFilterFolder);

  return h_flex()
    .id("studio-agents-panes")
    .flex_1()
    .min_h(0)
    .min_w(0)
    .p(12)
    .gap(12)
    .child(
      renderAgentsListPane(view, t, st, ed, profiles, {
        existingFolders,
        folderCounts,
        ungroupedCount,
        folderSections,
        showFolderHeaders,
        folderFilterLabel,
        filtered,
        query,
      }),
    )
    .child(
      v_flex()
        .id("studio-agents-right")
        .flex_1()
        .min_w(0)
        .h_full()
        .min_h(0)
        .rounded(9)
        .border_1()
        .border_color(t.border)
        .bg(t.chrome)
        .when(Boolean(st.roomodesMode), (el) => el.child(renderRoomodesPanel(view, t, state)))
        .when(!st.roomodesMode, (el) =>
          el.child(
            v_flex()
              .flex_1()
              .min_h(0)
              .p(14)
              .child(
                renderAgentEditor(view, cx, t, state, {
                  compact: false,
                  existingFolders,
                  onSaved: (saved) => { st.selectedAgentSlug = saved.slug; },
                  onCancel: (restored) => { st.selectedAgentSlug = restored?.slug || ""; },
                  onDeleted: (deletedSlug) => {
                    const snap = typeof view.client?.snapshot === "function" ? view.client.snapshot() : null;
                    const latestProfiles = Array.isArray(snap?.agentProfiles)
                      ? snap.agentProfiles
                      : (Array.isArray(view.client?.state?.agentProfiles) ? view.client.state.agentProfiles : profiles);
                    const remaining = latestProfiles.filter((p) => p.slug !== deletedSlug);
                    if (remaining.length > 0) {
                      st.selectedAgentSlug = remaining[0].slug;
                      loadAgentIntoEditor(view, remaining[0], false, { preserveFeedback: true });
                    } else {
                      st.selectedAgentSlug = "";
                      loadAgentIntoEditor(view, null, true, { preserveFeedback: true });
                    }
                  },
                }),
              ),
          ),
        ),
    );
}
