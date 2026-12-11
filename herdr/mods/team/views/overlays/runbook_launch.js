// Launch Runbook & Dry-Run Preview overlay (runbook-launch).

import { div } from "gpui-kit";
import { v_flex, h_flex, InputState } from "gpui-base";
import { machines, closeOverlay, openOverlay, props, checking, notify, setShared } from "herdr";
import { makeSleepOpts } from "../../client_transport.js";
import { SHARED_KEYS } from "../../constants.js";
import {
  btn,
  bumpDataVersion,
  checkboxRow,
  bindField,
  fieldLabel,
  inputBox,
  setField,
  createAsyncHydrator,
} from "../ui.js";
import { createPathBrowseState, renderPathInput } from "../path_picker.js";
import {
  SEARCH_MIN_ITEMS,
  clearDropdownSearch,
  createDropdownSearchState,
  renderSearchInputBox,
} from "../dropdown.js";
import {
  collectMachineChoices,
  hasHubFeature,
  truncateText,
} from "../helpers.js";
import {
  overlayShell,
  bindRepoInput,
  resolveDefaultRepoForMachine,
  scheduleOverlayRepoSync,
  renderMachinePicker,
} from "./shell.js";
import { renderDryRunPreviewBox, renderRunbookLaunchSteps } from "./runbook_preview.js";

const RUNBOOK_MODES = [
  { id: "wave", label: "Wave", tip: "Create epic + bead DAG and run hub wave automation over bd ready" },
  { id: "lead", label: "Lead", tip: "Create epic + bead DAG and spawn team Lead agent" },
  { id: "team", label: "Team", tip: "Create epic + bead DAG and launch persistent team floor" },
  { id: "fanout", label: "Fanout", tip: "Create epic + bead DAG and fan out team members" },
];

export function initRunbookLaunchOverlayState(p, _cx, view) {
  const initialMachine = String(p?.machine || view?.client?.config?.default_machine || "local").trim() || "local";
  const defaultRepo = p?.repo ?? resolveDefaultRepoForMachine({ config: view?.client?.config }, initialMachine);
  const initialProject = String(p?.project || "").trim();
  const ov = {
    kind: "runbook-launch",
    runbook: String(p?.runbookSlug || "").trim(),
    lastRunbookSlug: "",
    searchVal: "",
    title: String(p?.title || "").trim(),
    project: initialProject,
    projectDirty: Boolean(initialProject),
    machine: initialMachine,
    machineDirty: Boolean(p?.machine),
    machineMenuOpen: false,
    repo: defaultRepo,
    repoDirty: Boolean(p?.repo),
    repoBrowse: createPathBrowseState(),
    mode: "",
    mergeInto: "main",
    autoMerge: false,
    maxConcurrentRuns: "",
    noWorktree: false,
    bypassPermissions: false,
    preview: null,
    previewSeq: 0,
    previewBusy: false,
    busy: false,
    error: "",
    status: "",
  };
  ov.searchState = createDropdownSearchState({ target: ov, key: "searchVal", placeholder: "Filter runbooks..." });
  ov.searchInput = ov.searchState.input;
  ov.machineSearch = createDropdownSearchState({ placeholder: "Search machines..." });
  ov.titleInput = bindField(ov, "title", InputState.new({ value: ov.title, placeholder: "Topic or title (e.g. Fix OAuth timeout)..." }));
  ov.projectInput = bindField(ov, "project", InputState.new({ value: initialProject, placeholder: "Optional project slug" }), {
    onDirty: () => { ov.projectDirty = true; },
  });
  ov.repoInput = bindRepoInput(ov, ov.repo);
  ov.mergeIntoInput = bindField(ov, "mergeInto", InputState.new({ value: "main", placeholder: "Target branch (e.g. main)" }));
  ov.maxRunsInput = bindField(ov, "maxConcurrentRuns", InputState.new({ value: "", placeholder: "Default" }));
  return ov;
}

function buildRunbookPayload(ov, selectedRb, effMode) {
  const parsedMax = Number.parseInt(String(ov.maxConcurrentRuns || "").trim(), 10);
  const payload = {
    title: String(ov.title || "").trim(),
    project: String(ov.project || "").trim(),
    repo: String(ov.repo || "").trim(),
    machine: String(ov.machine || "").trim() || "local",
    mode: effMode || selectedRb?.launch_mode || "wave",
    merge_into: String(ov.mergeInto || "").trim() || "main",
    auto_merge: Boolean(ov.autoMerge),
    no_worktree: Boolean(ov.noWorktree),
    bypass_permissions: Boolean(ov.bypassPermissions),
  };
  if (Number.isFinite(parsedMax) && parsedMax > 0) {
    payload.max_concurrent_runs = parsedMax;
  }
  return payload;
}

export function triggerRunbookPreview(view, evCx, ov, selectedRb, effMode) {
  if (checking() || !selectedRb?.slug) return;
  const seq = (ov.previewSeq = (ov.previewSeq || 0) + 1);
  const payload = buildRunbookPayload(ov, selectedRb, effMode);
  ov.previewBusy = true;
  ov.error = "";
  evCx.notify();
  evCx.spawn(async (asyncCx) => {
    try {
      const res = await view.client.previewRunbook(selectedRb.slug, payload, makeSleepOpts(asyncCx));
      if (ov.previewSeq !== seq) return;
      ov.preview = res || null;
    } catch (e) {
      if (ov.previewSeq !== seq) return;
      ov.error = String(e?.detail || e?.message || e || "Dry-run preview failed");
    } finally {
      if (ov.previewSeq === seq) {
        ov.previewBusy = false;
        bumpDataVersion();
        asyncCx.notify();
      }
    }
  });
}

export function mountRunbookLaunchOverlay(view, _p, cx, makeSleepFn) {
  const ov = view.overlayState;
  if (!ov || ov.kind !== "runbook-launch" || checking()) return;
  const state = view.client?.state || {};
  if (!state.hubOnline || !hasHubFeature(state, "runbooks")) return;
  const runbooks = state.runbooks || [];
  const selectedSlug = ov.runbook || runbooks[0]?.slug || "";
  const selectedRb = runbooks.find((r) => r.slug === selectedSlug) || null;
  if (!selectedRb) return;
  const seq = (ov.previewSeq = (ov.previewSeq || 0) + 1);
  ov.previewBusy = true;
  const payload = buildRunbookPayload(ov, selectedRb, ov.mode || selectedRb.launch_mode || "wave");
  cx.spawn(async (asyncCx) => {
    try {
      const sleepOpts = typeof makeSleepFn === "function"
        ? (() => {
            const s = makeSleepFn(asyncCx);
            return s ? { sleep: s } : {};
          })()
        : makeSleepOpts(asyncCx);
      const res = await view.client.previewRunbook(selectedRb.slug, payload, sleepOpts);
      if (ov.previewSeq !== seq) return;
      ov.preview = res || null;
    } catch (e) {
      if (ov.previewSeq !== seq) return;
      ov.error = String(e?.detail || e?.message || e || "Dry-run preview failed");
    } finally {
      if (ov.previewSeq === seq) {
        ov.previewBusy = false;
        bumpDataVersion();
        asyncCx.notify();
      }
    }
  });
}

function scheduleRunbookSync(ov, cx, rb) {
  if (!ov._rbHydrator) {
    ov._rbHydrator = createAsyncHydrator(
      (item) => `rb:${item?.slug || ""}:${item?.updated_at || ""}:${item?.name || ""}:${item?.team || ""}`,
      (item) => {
        if (!item) return;
        if (!ov.projectDirty) setField(ov, "project", ov.projectInput, item.project || "");
        setField(ov, "mergeInto", ov.mergeIntoInput, item.merge_into || "main");
        const mcr = item.max_concurrent_runs ? String(item.max_concurrent_runs) : "";
        setField(ov, "maxConcurrentRuns", ov.maxRunsInput, mcr);
      },
    );
  }
  ov._rbHydrator(cx, rb);
}

function renderRunbookSelector(ov, t, runbooks, selectedSlug, view) {
  const list = Array.isArray(runbooks) ? runbooks : [];
  const q = String(ov.searchVal || "").trim().toLowerCase();
  const filtered = q
    ? list.filter((r) =>
        `${r.slug} ${r.name || ""} ${r.description || ""} ${r.team || ""}`.toLowerCase().includes(q),
      )
    : list;
  const showSearch = Boolean(ov.searchInput) && (list.length > SEARCH_MIN_ITEMS || Boolean(q));
  if (ov.searchState) {
    ov.searchState._onDropdownSubmit = (evCx) => {
      if (filtered.length > 0) {
        const rb = filtered[0];
        ov.runbook = rb.slug;
        ov.mode = rb.launch_mode || "wave";
        ov.autoMerge = Boolean(rb.auto_merge);
        ov.preview = null;
        triggerRunbookPreview(view, evCx, ov, rb, ov.mode);
      }
    };
  }
  const estHeight =
    filtered.reduce((sum, rb) => sum + (rb.description ? 50 : 36), 0) +
    Math.max(0, filtered.length - 1) * 4 +
    4;
  const listHeight = Math.min(140, Math.max(40, estHeight));

  return v_flex()
    .flex_none()
    .gap(5)
    .child(fieldLabel(t, "RUNBOOK TEMPLATE", { size: 11 }))
    .when(showSearch, (el) =>
      el.child(
        renderSearchInputBox(t, "ov-rb-search-wrap", ov.searchInput).on_key_down((e, evCx) => {
          const k = String(e?.key || "").toLowerCase();
          if (k === "escape" && q) {
            clearDropdownSearch(ov.searchState, ov.searchInput, () => {
              ov.searchVal = "";
            }, evCx);
            ov.searchInput?.focus?.();
            evCx?.notify?.();
            evCx?.stop_propagation?.();
          }
        }),
      ),
    )
    .child(
      v_flex()
        .id("ov-rb-list")
        .flex_none()
        .h(listHeight)
        .gap(4)
        .pr(2)
        .overflow_y_scrollbar()
        .when(filtered.length === 0, (el) =>
          el.child(div().p(8).text_size(11).text_color(t.dim).child("No matches")),
        )
        .children(
          filtered.map((rb) => {
            const active = rb.slug === selectedSlug;
            const beadCount = Array.isArray(rb.beads) ? rb.beads.length : 0;
            return h_flex()
              .id(`ov-rb-item-${rb.slug}`)
              .flex_none()
              .px(9)
              .py(6)
              .gap(8)
              .items_center()
              .rounded(6)
              .border_1()
              .border_color(active ? t.accent : t.border)
              .bg(active ? t.selected : t.surface)
              .tooltip(rb.description || `Select runbook ${rb.name || rb.slug}`)
              .cursor_pointer()
              .on_click((_e, evCx) => {
                ov.runbook = rb.slug;
                ov.mode = rb.launch_mode || "wave";
                ov.autoMerge = Boolean(rb.auto_merge);
                ov.preview = null;
                triggerRunbookPreview(view, evCx, ov, rb, ov.mode);
              })
              .child(
                v_flex()
                  .flex_1()
                  .min_w(0)
                  .gap(2)
                  .child(div().text_size(12).font_semibold().truncate().child(rb.name || rb.slug))
                  .when(Boolean(rb.description), (d) =>
                    d.child(div().text_size(10.5).text_color(t.muted).truncate().child(truncateText(rb.description, 68))),
                  ),
              )
              .child(div().px(5).py(1).rounded(4).bg(t.raised).text_size(10).text_color(t.muted).child(`team:${rb.team || "coding"}`))
              .child(div().px(5).py(1).rounded(4).bg(t.accent + "20").text_size(10).text_color(t.accent).child(`${beadCount} beads`))
              .child(
                btn(t, `ov-rb-edit-${rb.slug}`, "Edit", {
                  px: 7,
                  py: 2,
                  textSize: 10.5,
                  stopMouseDown: true,
                  tooltip: `Edit runbook template ${rb.name || rb.slug}`,
                  onClick: (_e, evCx) => {
                    evCx?.stop_propagation?.();
                    openOverlay({
                      mod: "team",
                      kind: "dialog",
                      width: 560,
                      height: 580,
                      props: {
                        role: "overlay",
                        overlayKind: "save-runbook",
                        mode: "edit",
                        runbook: rb,
                        runbookSlug: rb.slug,
                      },
                    });
                  },
                }),
              );
          }),
        ),
    );
}

function submitRunbookLaunch(view, evCx, ov, selectedRb, effMode, ovId) {
  if (checking() || ov.busy || !selectedRb?.slug) return;
  const activeOvId = ovId ?? props()?.overlay;
  const payload = buildRunbookPayload(ov, selectedRb, effMode);
  const plannedCount = Array.isArray(ov.preview?.beads)
    ? ov.preview.beads.length
    : (Array.isArray(selectedRb?.beads) ? selectedRb.beads.length : 0);
  ov.busy = true;
  ov.error = "";
  ov.launchStep = {
    index: 1,
    total: 3,
    label: plannedCount > 0 ? `Creating epic & ${plannedCount} beads...` : "Creating epic & bead DAG...",
  };
  evCx.notify();
  let closed = false;
  evCx.spawn(async (asyncCx) => {
    try {
      const res = await view.client.launchRunbook(selectedRb.slug, payload, makeSleepOpts(asyncCx));
      ov.launchStep = { index: 2, total: 3, label: `Starting ${effMode} & syncing board...` };
      asyncCx.notify();
      view.bumpRefresh();
      setShared(SHARED_KEYS.VIEW, "board");
      ov.launchStep = { index: 3, total: 3, label: res?.epic_id ? `Launched ${res.epic_id}` : "Done" };
      notify({
        title: `Launched runbook ${selectedRb.slug}`,
        body: `Created epic ${res?.epic_id || ""} (${(res?.beads || []).length} beads)`,
        level: "success",
      });
      if (activeOvId) {
        closed = true;
        closeOverlay(activeOvId);
      }
    } catch (e) {
      ov.error = String(e?.detail || e?.message || e || "Runbook launch failed");
    } finally {
      ov.busy = false;
      ov.launchStep = null;
      bumpDataVersion();
      if (!closed) asyncCx.notify();
    }
  });
}

export function renderRunbookLaunchOverlay(view, cx, t, state, ov) {
  const ovId = props()?.overlay;
  const runbooks = state.runbooks || [];
  const selectedSlug = ov.runbook || runbooks[0]?.slug || "";
  const selectedRb = runbooks.find((r) => r.slug === selectedSlug) || null;
  if (selectedRb && selectedRb.slug !== ov.lastRunbookSlug) {
    ov.lastRunbookSlug = selectedRb.slug;
    if (!ov.mode) ov.mode = selectedRb.launch_mode || "wave";
    ov.autoMerge = Boolean(selectedRb.auto_merge);
    if (!ov.repoDirty && selectedRb.repo) scheduleOverlayRepoSync(ov, cx, selectedRb.repo);
    scheduleRunbookSync(ov, cx, selectedRb);
  }

  const effMode = ov.mode || selectedRb?.launch_mode || "wave";
  const machineChoices = collectMachineChoices(state, [ov.machine, selectedRb?.default_machine]);
  const selectedMachine = ov.machine || selectedRb?.default_machine || machineChoices[0] || "local";
  const connectedMachines = machines();
  const hasRunbooks = hasHubFeature(state, "runbooks");
  const canSubmit = Boolean(
    hasRunbooks &&
    state.hubOnline &&
    state.bdOnline &&
    selectedRb &&
    !ov.busy &&
    !(ov.preview?.blockers?.length > 0),
  );

  const previewBox = renderDryRunPreviewBox(t, ov, ov.preview);
  const pinnedTop = v_flex()
    .id("ov-rb-pinned-top")
    .flex_none()
    .gap(6)
    .when(!hasRunbooks, (el) =>
      el.child(
        div()
          .id("ov-rb-unsupported")
          .p(10)
          .rounded(6)
          .bg(t.blocked + "20")
          .text_size(11.5)
          .text_color(t.blocked)
          .child("Runbooks require team-hub with 'runbooks' feature enabled."),
      ),
    )
    .child(renderRunbookSelector(ov, t, runbooks, selectedSlug, view));

  const body = v_flex()
    .id("ov-rb-body")
    .flex_1()
    .min_h(0)
    .gap(8)
    .overflow_y_scrollbar()
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "TITLE / TOPIC", { size: 11 }))
        .child(inputBox(t, "ov-rb-title-wrap", ov.titleInput, { height: 30, px: 10, rounded: 7, textSize: 12 })),
    )
    .child(
      h_flex()
        .gap(12)
        .child(
          v_flex()
            .flex_1()
            .min_w(0)
            .gap(4)
            .child(fieldLabel(t, "PROJECT (OPTIONAL)", { size: 11 }))
            .child(inputBox(t, "ov-rb-project-wrap", ov.projectInput, { height: 30, px: 10, rounded: 7, textSize: 12 })),
        )
        .child(
          v_flex()
            .flex_1()
            .min_w(0)
            .gap(4)
            .child(fieldLabel(t, "MODE", { size: 11 }))
            .child(
              h_flex()
                .gap(5)
                .children(
                  RUNBOOK_MODES.map((m) => {
                    const active = effMode === m.id;
                    return div()
                      .id(`ov-rb-mode-${m.id}`)
                      .px(8)
                      .py(4)
                      .rounded(6)
                      .border_1()
                      .border_color(active ? t.accent : t.border)
                      .bg(active ? t.selected : t.surface)
                      .text_size(11)
                      .tooltip(m.tip)
                      .cursor_pointer()
                      .on_click((_e, evCx) => {
                        ov.mode = m.id;
                        evCx.notify();
                      })
                      .child(m.label);
                  }),
                ),
            ),
        ),
    )
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "MACHINE", { size: 11 }))
        .child(
          renderMachinePicker(t, "ov-rb-machine", machineChoices, selectedMachine, connectedMachines, (m, evCx) => {
            ov.machine = m;
            ov.machineDirty = true;
            if (!ov.repoDirty) {
              const nextRepo = state.config?.repos?.[m] || state.config?.default_repo || "";
              if (nextRepo) scheduleOverlayRepoSync(ov, evCx, nextRepo);
            }
            evCx.notify();
          }, {
            open: ov.machineMenuOpen,
            onOpenChange: (next, evCx) => {
              ov.machineMenuOpen = Boolean(next);
              evCx.notify();
            },
            searchState: ov.machineSearch,
          }),
        ),
    )
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "WORKSPACE / REPO", { size: 11 }))
        .child(
          renderPathInput(t, {
            id: "ov-rb-repo",
            inputEl: inputBox(t, "ov-rb-repo-wrap", ov.repoInput, { height: 30, px: 10, rounded: 7, textSize: 12 }),
            browseState: ov.repoBrowse,
            machine: selectedMachine,
            initialPath: ov.repo,
            mode: "folder",
            onSelect: (chosen) => {
              setField(ov, "repo", ov.repoInput, chosen);
              ov.repoDirty = true;
            },
          }),
        ),
    )
    .when(effMode === "wave", (el) =>
      el.child(
        h_flex()
          .gap(12)
          .child(
            v_flex()
              .flex_1()
              .min_w(0)
              .gap(4)
              .child(fieldLabel(t, "MERGE INTO BRANCH", { size: 11 }))
              .child(inputBox(t, "ov-rb-merge-wrap", ov.mergeIntoInput, { height: 30, px: 10, rounded: 7, textSize: 12 })),
          )
          .child(
            v_flex()
              .w(150)
              .gap(4)
              .child(fieldLabel(t, "MAX CONCURRENT", { size: 11 }))
              .child(inputBox(t, "ov-rb-max-runs-wrap", ov.maxRunsInput, { height: 30, px: 10, rounded: 7, textSize: 12 })),
          ),
      ),
    )
    .child(
      h_flex()
        .flex_wrap()
        .gap(14)
        .when(effMode === "wave", (row) =>
          row.child(
            checkboxRow(
              t,
              "ov-rb-automerge-checkbox",
              ov.autoMerge,
              "Auto-merge verified branches",
              (_e, evCx) => { ov.autoMerge = !ov.autoMerge; evCx.notify(); },
              { boxId: "ov-rb-automerge-box", tooltip: "Automatically merge verified child branches into target branch" },
            ),
          ),
        )
        .child(
          checkboxRow(
            t,
            "ov-rb-nowt-checkbox",
            ov.noWorktree,
            "No worktrees",
            (_e, evCx) => { ov.noWorktree = !ov.noWorktree; evCx.notify(); },
            { boxId: "ov-rb-nowt-box", tooltip: "Run directly in repo instead of creating isolated git worktrees" },
          ),
        )
        .child(
          checkboxRow(
            t,
            "ov-rb-bypass-checkbox",
            ov.bypassPermissions,
            "Bypass permissions",
            (_e, evCx) => { ov.bypassPermissions = !ov.bypassPermissions; evCx.notify(); },
            { boxId: "ov-rb-bypass-box", tooltip: "Pass permission bypass override to spawned workers" },
          ),
        ),
    )
    .when(Boolean(previewBox), (el) => el.child(previewBox))
    .when(Boolean(ov.error), (el) =>
      el.child(div().id("ov-rb-error").p(8).rounded(6).bg(t.blocked + "20").text_size(11.5).text_color(t.blocked).child(ov.error)),
    );

  const stepBox = renderRunbookLaunchSteps(t, ov);
  const footerButtons = h_flex()
    .flex_none()
    .gap(8)
    .items_center()
    .child(
      btn(t, "ov-rb-preview-btn", ov.previewBusy ? "Previewing..." : "Dry-Run Preview", {
        disabled: !hasRunbooks || !state.hubOnline || !selectedRb || ov.previewBusy || ov.busy,
        icon: ov.previewBusy ? "spinner" : null,
        px: 10,
        py: 5,
        textSize: 11.5,
        tooltip: "Compute dry-run preview of agents, machines, slots, worktrees, gates, and bead DAG",
        onClick: (_e, evCx) => triggerRunbookPreview(view, evCx, ov, selectedRb, effMode),
      }),
    )
    .child(div().flex_1())
    .child(
      btn(t, "ov-rb-cancel", "Cancel", {
        px: 10,
        py: 5,
        textSize: 11.5,
        tooltip: "Close runbook launcher without creating beads",
        onClick: () => ovId && closeOverlay(ovId),
      }),
    )
    .child(
      btn(t, "ov-rb-launch-btn", ov.busy ? "Launching..." : "Launch Runbook", {
        primary: true, disabled: !canSubmit, icon: ov.busy ? "spinner" : null, px: 11, py: 5, textSize: 11.5,
        tooltip: "Create epic + bead dependency tree and start runbook execution",
        onClick: (_e, evCx) => submitRunbookLaunch(view, evCx, ov, selectedRb, effMode, ovId),
      }),
    );

  const footer = v_flex()
    .flex_none()
    .gap(8)
    .when(Boolean(stepBox), (el) => el.child(stepBox))
    .child(footerButtons);

  const content = v_flex()
    .id("ov-rb-content")
    .flex_1()
    .min_h(0)
    .gap(8)
    .child(pinnedTop)
    .child(body);

  return overlayShell(view, t, "Launch Runbook", content, footer);
}
