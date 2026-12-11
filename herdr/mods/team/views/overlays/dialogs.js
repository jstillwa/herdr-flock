// Creation & confirmation dialog overlays (new-task, ask-human, add-memory, confirm-delete-bead).

import { div } from "gpui-kit";
import { v_flex, h_flex, Input, InputState } from "gpui-base";
import { checking, machines, terminals, closeOverlay, notify, props, shared } from "herdr";
import { makeSleepOpts } from "../../client_transport.js";
import {
  clearPendingOverlay,
  ensureOptimisticStore,
  spliceBeadIntoState,
  updateStateForBeadColumn,
} from "../../client_optimistic.js";
import { SHARED_KEYS, SENTINELS } from "../../constants.js";
import { btn, bindField, bumpDataVersion, fieldLabel, inputBox, runOptimistic } from "../ui.js";
import {
  collectProjects,
  beadMatchesProject,
  getOfflineReasons,
  isValidProjectSlug,
  priorityColor,
  truncateText,
} from "../helpers.js";
import {
  createDropdownSearchState,
  renderDropdown,
  renderProjectDropdown,
  buildAgentDropdownSections,
} from "../dropdown.js";
import { overlayShell, overlayOfflineWarning } from "./shell.js";

export function initNewTaskOverlayState(p = {}, _cx = null, _view = null) {
  const rawBoardProj = String(p?.project || shared(SHARED_KEYS.PROJECT) || "").trim();
  const initialProject =
    rawBoardProj && rawBoardProj !== SENTINELS.FILTER_ALL ? rawBoardProj : "";
  const ov = {
    kind: "new-task",
    title: "",
    desc: "",
    project: initialProject,
    newProjectMode: false,
    newProjectText: "",
    projectMenuOpen: false,
    priority: 2,
    issueType: "task",
    busy: false,
    error: "",
  };
  ov.titleInput = bindField(ov, "title", InputState.new({ placeholder: "Task title..." }));
  ov.descInput = bindField(ov, "desc", InputState.new({ placeholder: "Description (optional)..." }));
  ov.projectSearch = createDropdownSearchState({ placeholder: "Search projects..." });
  ov.newProjectInput = bindField(
    ov,
    "newProjectText",
    InputState.new({ placeholder: "New project slug (e.g. my-app)..." }),
  );
  ov.titleInput.focus();
  return ov;
}

export function initAskHumanOverlayState() {
  const ov = {
    kind: "ask-human",
    text: "",
    optionsText: "",
    busy: false,
    error: "",
  };
  ov.input = bindField(ov, "text", InputState.new({ placeholder: "Question for human operator..." }));
  ov.optionsInput = bindField(
    ov,
    "optionsText",
    InputState.new({ placeholder: "Options (comma-separated, optional)..." }),
  );
  ov.input.focus();
  return ov;
}

export function initAddMemoryOverlayState() {
  const ov = {
    kind: "add-memory",
    memStore: "bd",
    memKind: "note",
    memAgent: "human",
    memKey: "",
    memBody: "",
    agentMenuOpen: false,
    busy: false,
    error: "",
  };
  ov.memKeyInput = bindField(
    ov,
    "memKey",
    InputState.new({ placeholder: "Memory key or note title..." }),
  );
  ov.memBodyInput = bindField(ov, "memBody", InputState.new({ placeholder: "Content..." }));
  ov.memAgentSearch = createDropdownSearchState({ placeholder: "Search agents..." });
  ov.memKeyInput.focus();
  return ov;
}

export function initConfirmDeleteBeadOverlayState(_p, _cx, view) {
  view?.handle?.focus?.();
  return { kind: "confirm-delete-bead", busy: false, error: "" };
}

function renderNewTaskProjectField(t, state, ov) {
  const projSet = new Set(collectProjects(state, terminals() || []));
  if (ov.project && isValidProjectSlug(ov.project)) {
    projSet.add(ov.project);
  }
  const projects = Array.from(projSet).sort();
  const rawNew = String(ov.newProjectText || "").trim();
  const effectiveProject = ov.newProjectMode ? rawNew : String(ov.project || "").trim();
  const projectValid = !effectiveProject || isValidProjectSlug(effectiveProject);
  const projectError = projectValid
    ? ""
    : "Project slug must match ^[a-z0-9-]{1,64}$ (lowercase letters, numbers, dashes).";

  const el = v_flex()
    .id("ov-task-project-section")
    .gap(4)
    .child(fieldLabel(t, "PROJECT", { size: 11 }))
    .when(!ov.newProjectMode, (sec) =>
      sec.child(
        h_flex()
          .gap(6)
          .items_start()
          .child(
            v_flex()
              .flex_1()
              .min_w(0)
              .child(
                renderProjectDropdown(t, {
                  id: "ov-task-project-dropdown",
                  open: Boolean(ov.projectMenuOpen),
                  selectedProject: ov.project || SENTINELS.FILTER_ALL,
                  projects,
                  width: 320,
                  triggerWidth: "full",
                  compact: false,
                  allLabel: "No project",
                  triggerPrefix: "",
                  tooltip: "Assign project label (or pick No project)",
                  searchState: ov.projectSearch,
                  minSearchItems: 0,
                  onOpenChange: (next, evCx) => {
                    ov.projectMenuOpen = Boolean(next);
                    evCx.notify();
                  },
                  onSelect: (proj, evCx) => {
                    ov.project = proj === SENTINELS.FILTER_ALL ? "" : proj;
                    evCx.notify();
                  },
                }),
              ),
          )
          .child(
            btn(t, "ov-task-project-new-btn", "+ New", {
              px: 9,
              h: 30,
              textSize: 11,
              tooltip: "Type a new project slug",
              onClick: (_e, evCx) => {
                ov.newProjectMode = true;
                ov.projectMenuOpen = false;
                ov.newProjectInput?.focus?.();
                evCx.notify();
              },
            }),
          ),
      ),
    )
    .when(Boolean(ov.newProjectMode), (sec) =>
      sec.child(
        h_flex()
          .gap(6)
          .items_center()
          .child(
            h_flex()
              .id("ov-task-project-new-wrap")
              .flex_1()
              .min_w(0)
              .h(30)
              .px(10)
              .items_center()
              .rounded(6)
              .border_1()
              .border_color(projectError ? t.blocked : t.input)
              .bg(t.background)
              .child(
                Input.new(ov.newProjectInput)
                  .flex_1()
                  .min_w(0)
                  .text_size(12)
                  .text_color(t.foreground),
              ),
          )
          .child(
            btn(t, "ov-task-project-pick-btn", "Pick existing", {
              px: 9,
              h: 30,
              textSize: 11,
              tooltip: "Choose from existing projects",
              onClick: (_e, evCx) => {
                ov.newProjectMode = false;
                ov.newProjectText = "";
                ov.newProjectInput?.set_value?.("");
                evCx.notify();
              },
            }),
          ),
      ),
    )
    .when(Boolean(projectError), (sec) =>
      sec.child(
        div()
          .id("ov-task-project-error")
          .text_size(10.5)
          .text_color(t.blocked)
          .child(projectError),
      ),
    );

  return { el, effectiveProject, projectValid, projectError };
}

function submitNewTask(view, evCx, ov, ovId, effectiveProject) {
  if (checking() || ov.busy) return;
  const cleanProject = String(effectiveProject || "").trim();
  if (cleanProject && !isValidProjectSlug(cleanProject)) return;
  const title = (ov.title || "").trim();
  if (!title) return;
  const desc = (ov.desc || "").trim();
  const labels = cleanProject ? [`project:${cleanProject}`] : undefined;
  const optimisticLabels = cleanProject ? [`project:${cleanProject}`] : [];
  const store = ensureOptimisticStore(view?.client);
  const pendingId = `pending-bead-${(store?.seq || 0) + 1}`;
  const existingIds = new Set(
    (Array.isArray(view?.client?.state?.beads) ? view.client.state.beads : []).map((b) => b?.id).filter(Boolean),
  );
  const optimisticBead = {
    id: pendingId, title, ...(desc ? { description: desc } : {}),
    priority: ov.priority, issue_type: ov.issueType, status: "open",
    labels: optimisticLabels, _optimisticPending: true,
  };
  let closed = false;
  ov.busy = true;
  ov.error = "";
  const started = runOptimistic(view, evCx, {
    entityType: "bead",
    entityId: pendingId,
    createIfMissing: true,
    prependIfMissing: true,
    detachOnBgHost: true,
    shouldNotify: () => !closed,
    errorTarget: ov,
    errorKey: "error",
    statusKey: "",
    notifyOnError: (errMsg) => ({ title: "Failed to create task", body: errMsg, level: "error" }),
    apply: (existing) => existing || optimisticBead,
    matchesServer: (_serverBead, rawState) =>
      Array.isArray(rawState?.beads) &&
      rawState.beads.some(
        (b) => b && b.id !== pendingId && !existingIds.has(b.id) &&
          String(b.title || "").trim() === title && beadMatchesProject(b, cleanProject),
      ),
    applyState: (draft, clonedMeta) => updateStateForBeadColumn(draft, pendingId, "Ready", clonedMeta),
    mutate: (sleepOpts) =>
      view.client.createBead(
        { title, description: desc || undefined, priority: ov.priority, issue_type: ov.issueType, labels },
        sleepOpts,
      ),
    onSuccess: ({ result: created, registered }) => {
      for (const { spec, token } of registered) {
        clearPendingOverlay(view.client, spec.entityType, spec.entityId, token);
      }
      if (created && created.id && view?.client) {
        const merged = {
          title, ...(desc ? { description: desc } : {}),
          priority: ov.priority, issue_type: ov.issueType, status: "open",
          labels: optimisticLabels, ...created,
        };
        if (typeof view.client.spliceBead === "function") view.client.spliceBead(merged, { column: "Ready" });
        else spliceBeadIntoState(view.client, merged, { column: "Ready" });
        if (view.client.state?.readyIds instanceof Set) view.client.state.readyIds.add(merged.id);
      }
      ov.busy = false;
      if (ovId && !ov._userClosed) {
        closed = true;
        closeOverlay(ovId);
      }
    },
    onRollback: () => { ov.busy = false; },
  });
  if (!started) ov.busy = false;
}

export function renderNewTaskOverlay(view, _cx, t, state, ov) {
  const ovId = props()?.overlay;
  const bdDown = !state.bdOnline;
  const { el: projectField, effectiveProject, projectValid, projectError } = renderNewTaskProjectField(t, state, ov);
  const canCreate = Boolean((ov.title || "").trim() && projectValid && !ov.busy && !bdDown);
  const warnBanner = overlayOfflineWarning(t, "ov-task-offline", bdDown ? ["bd serve is unreachable"] : []);

  const body = v_flex()
    .id("ov-task-body")
    .flex_1()
    .min_h(0)
    .gap(10)
    .overflow_y_scrollbar()
    .when(Boolean(warnBanner), (el) => el.child(warnBanner))
    .child(fieldLabel(t, "TITLE", { size: 11 }))
    .child(inputBox(t, "ov-task-title-wrap", ov.titleInput, { height: 34, px: 10, rounded: 7, textSize: 12.5 }))
    .child(fieldLabel(t, "DESCRIPTION", { size: 11 }))
    .child(inputBox(t, "ov-task-desc-wrap", ov.descInput, { height: 34, px: 10, rounded: 7, textSize: 12 }))
    .child(projectField)
    .child(
      h_flex()
        .gap(18)
        .child(
          v_flex()
            .gap(4)
            .child(fieldLabel(t, "PRIORITY", { size: 11 }))
            .child(
              h_flex()
                .gap(5)
                .children(
                  [0, 1, 2, 3, 4].map((p) => {
                    const active = ov.priority === p;
                    const pc = priorityColor(t, p);
                    return div()
                      .id(`ov-new-task-prio-${p}`)
                      .px(8)
                      .py(4)
                      .rounded(5)
                      .border_1()
                      .border_color(active ? pc : t.border)
                      .bg(active ? pc + "24" : t.surface)
                      .text_size(11.5)
                      .font_semibold()
                      .text_color(active ? pc : t.muted)
                      .tooltip(`Set priority to P${p}`)
                      .cursor_pointer()
                      .on_click((_e, evCx) => {
                        ov.priority = p;
                        evCx.notify();
                      })
                      .child(`P${p}`);
                  }),
                ),
            ),
        )
        .child(
          v_flex()
            .gap(4)
            .child(fieldLabel(t, "TYPE", { size: 11 }))
            .child(
              h_flex()
                .gap(5)
                .children(
                  ["task", "bug", "feature"].map((tp) => {
                    const active = ov.issueType === tp;
                    return div()
                      .id(`ov-new-task-type-${tp}`)
                      .px(8)
                      .py(4)
                      .rounded(5)
                      .border_1()
                      .border_color(active ? t.accent : t.border)
                      .bg(active ? t.selected : t.surface)
                      .text_size(11.5)
                      .tooltip(`Set issue type to ${tp}`)
                      .cursor_pointer()
                      .on_click((_e, evCx) => {
                        ov.issueType = tp;
                        evCx.notify();
                      })
                      .child(tp);
                  }),
                ),
            ),
        ),
    )
    .when(Boolean(ov.error), (el) =>
      el.child(div().p(8).rounded(6).bg(t.blocked + "18").text_size(11.5).text_color(t.blocked).child(ov.error)),
    );

  const footer = h_flex()
    .flex_none()
    .justify_end()
    .gap(8)
    .child(btn(t, "ov-task-cancel", "Cancel", { px: 9, py: 4, textSize: 11, tooltip: "Close dialog without creating task", onClick: () => { ov._userClosed = true; if (ovId) closeOverlay(ovId); } }))
    .child(
      btn(t, "ov-task-create", ov.busy ? "Creating..." : "Create", {
        primary: true,
        disabled: !canCreate,
        icon: ov.busy ? "spinner" : null,
        px: 9,
        py: 4,
        textSize: 11,
        tooltip: projectError || "Create new task bead in Dolt",
        onClick: (_e, evCx) => {
          if (!canCreate) return;
          submitNewTask(view, evCx, ov, ovId, effectiveProject);
        },
      }),
    );

  return overlayShell(view, t, "New Task", body, footer);
}

export function renderAskHumanOverlay(view, _cx, t, state, ov) {
  const p = props() || {};
  const ovId = p.overlay;
  const beadId = p.beadId || "";
  const offlineReasons = getOfflineReasons(state, "", machines());
  const canSubmit = Boolean((ov.text || "").trim() && !ov.busy && offlineReasons.length === 0);
  const warnBanner = overlayOfflineWarning(t, "ov-ask-offline", offlineReasons);

  const body = v_flex()
    .id("ov-ask-body")
    .flex_1()
    .min_h(0)
    .gap(8)
    .overflow_y_scrollbar()
    .when(Boolean(warnBanner), (el) => el.child(warnBanner))
    .child(div().text_size(12).text_color(t.muted).child(`Post a structured question for bead ${beadId}:`))
    .child(inputBox(t, "ov-ask-input-wrap", ov.input, { height: 36, px: 10, rounded: 8, textSize: 12.5 }))
    .child(fieldLabel(t, "OPTIONS (COMMA-SEPARATED, OPTIONAL)", { size: 11 }))
    .child(inputBox(t, "ov-ask-options-wrap", ov.optionsInput, { height: 32, px: 10, rounded: 8, textSize: 12 }))
    .when(Boolean(ov.error), (el) =>
      el.child(div().text_size(11.5).text_color(t.blocked).child(ov.error)),
    );

  const footer = h_flex()
    .flex_none()
    .justify_end()
    .gap(8)
    .child(btn(t, "ov-ask-cancel", "Cancel", { px: 9, py: 4, textSize: 11, tooltip: "Close dialog without posting question", onClick: () => ovId && closeOverlay(ovId) }))
    .child(
      btn(t, "ov-ask-submit", ov.busy ? "Posting..." : "Ask", {
        primary: true,
        disabled: !canSubmit,
        px: 9,
        py: 4,
        textSize: 11,
        tooltip: "Post blocking question to Inbox for this bead",
        onClick: (_e, evCx) => {
          if (checking() || ov.busy || !canSubmit) return;
          ov.busy = true;
          ov.error = "";
          evCx.notify();
          let closed = false;
          evCx.spawn(async (asyncCx) => {
            try {
              const args = ["ask", beadId, (ov.text || "").trim(), "--json"];
              const rawOpts = (ov.optionsText || "").trim();
              if (rawOpts) {
                for (const opt of rawOpts.split(",")) {
                  const cleanOpt = opt.trim();
                  if (cleanOpt) args.push("--option", cleanOpt);
                }
              }
              const res = await view.client.runTeamCli(args);
              if (!res.ok) {
                ov.error = res.error || "Failed to post question";
                return;
              }
              if (typeof view.refreshBeadAfterMutation === "function") {
                await view.refreshBeadAfterMutation(beadId, makeSleepOpts(asyncCx)).catch(() => null);
              }
              if (typeof view.refreshHubAfterMutation === "function") {
                await view.refreshHubAfterMutation(makeSleepOpts(asyncCx)).catch(() => null);
              } else {
                view.bumpRefresh();
              }
              if (ovId) {
                closed = true;
                closeOverlay(ovId);
              }
            } catch (e) {
              ov.error = String(e?.message || e);
            } finally {
              ov.busy = false;
              bumpDataVersion();
              if (!closed) asyncCx.notify();
            }
          });
        },
      }),
    );

  return overlayShell(view, t, `Ask Human (${beadId})`, body, footer);
}

export function renderAddMemoryOverlay(view, _cx, t, state, ov) {
  const ovId = props()?.overlay;
  const isBd = ov.memStore === "bd";
  const storeOffline = isBd ? !state.bdOnline : !state.hubOnline;
  const warnBanner = overlayOfflineWarning(
    t,
    "ov-mem-offline",
    storeOffline ? [isBd ? "bd serve is unreachable" : "team-hub is unreachable"] : [],
  );
  const canSave = Boolean(!storeOffline && !ov.busy && (ov.memBody || "").trim());
  const profiles = state.agentProfiles || [];

  const body = v_flex()
    .id("ov-mem-body")
    .flex_1()
    .min_h(0)
    .gap(8)
    .overflow_y_scrollbar()
    .when(Boolean(warnBanner), (el) => el.child(warnBanner))
    .child(fieldLabel(t, "STORE", { size: 11 }))
    .child(
      h_flex()
        .gap(6)
        .children(
          [
            { k: "bd", label: "Shared (bd memory)" },
            { k: "note", label: "Hub note" },
          ].map((opt) => {
            const active = ov.memStore === opt.k;
            return div()
              .id(`ov-mem-store-${opt.k}`)
              .px(9)
              .py(4)
              .rounded(6)
              .border_1()
              .border_color(active ? t.accent : t.border)
              .bg(active ? t.selected : t.surface)
              .text_size(11.5)
              .tooltip(`Save to ${opt.label}`)
              .cursor_pointer()
              .on_click((_e, evCx) => {
                ov.memStore = opt.k;
                evCx.notify();
              })
              .child(opt.label);
          }),
        ),
    )
    .when(!isBd, (el) =>
      el
        .child(fieldLabel(t, "KIND", { size: 11 }))
        .child(
          h_flex()
            .gap(6)
            .children(
              ["note", "decision", "pattern"].map((k) => {
                const active = ov.memKind === k;
                return div()
                  .id(`ov-mem-kind-${k}`)
                  .px(8)
                  .py(4)
                  .rounded(6)
                  .border_1()
                  .border_color(active ? t.accent : t.border)
                  .bg(active ? t.selected : t.surface)
                  .text_size(11.5)
                  .tooltip(`Set note kind to ${k}`)
                  .cursor_pointer()
                  .on_click((_e, evCx) => {
                    ov.memKind = k;
                    evCx.notify();
                  })
                  .child(k);
              }),
            ),
        )
        .child(fieldLabel(t, "AGENT", { size: 11 }))
        .child(
          renderDropdown(t, {
            id: "ov-mem-agent-dropdown",
            open: Boolean(ov.agentMenuOpen),
            onOpenChange: (next, evCx) => {
              ov.agentMenuOpen = Boolean(next);
              evCx.notify();
            },
            triggerPrefix: "Agent:",
            triggerLabel: ov.memAgent || "human",
            width: 300,
            tooltip: "Select agent owner for this hub note",
            searchState: ov.memAgentSearch,
            sections: buildAgentDropdownSections(profiles, {
              includeHuman: true,
              selectedValue: ov.memAgent || "human",
              onSelect: (slug, evCx) => {
                ov.memAgent = slug;
                evCx.notify();
              },
            }),
          }),
        ),
    )
    .child(fieldLabel(t, isBd ? "MEMORY KEY (OPTIONAL)" : "NOTE TITLE", { size: 11 }))
    .child(inputBox(t, "ov-mem-key-wrap", ov.memKeyInput, { height: 32, px: 10, rounded: 7, textSize: 12 }))
    .child(fieldLabel(t, "CONTENT", { size: 11 }))
    .child(inputBox(t, "ov-mem-body-wrap", ov.memBodyInput, { height: 36, px: 10, rounded: 7, textSize: 12 }))
    .when(Boolean(ov.error), (el) =>
      el.child(div().p(8).rounded(6).bg(t.blocked + "18").text_size(11.5).text_color(t.blocked).child(ov.error)),
    );

  const footer = h_flex()
    .flex_none()
    .justify_end()
    .gap(8)
    .child(btn(t, "ov-mem-cancel", "Cancel", { px: 9, py: 4, textSize: 11, tooltip: "Close dialog without saving", onClick: () => ovId && closeOverlay(ovId) }))
    .child(
      btn(t, "ov-mem-save", ov.busy ? "Saving..." : "Save", {
        primary: true,
        disabled: !canSave,
        px: 9,
        py: 4,
        textSize: 11,
        tooltip: isBd ? "Save key-value entry to shared bd memory" : "Save note to team-hub",
        onClick: (_e, evCx) => {
          if (checking() || ov.busy || !canSave) return;
          ov.busy = true;
          ov.error = "";
          evCx.notify();
          let closed = false;
          evCx.spawn(async (asyncCx) => {
            const sleepOpts = makeSleepOpts(asyncCx);
            try {
              const keyVal = (ov.memKey || "").trim();
              const bodyVal = (ov.memBody || "").trim();
              if (isBd) {
                await view.client.putMemory(keyVal || null, bodyVal, sleepOpts);
                view.bumpRefresh({ memoriesOnly: true });
              } else {
                await view.client.createNote({
                  title: keyVal,
                  body: bodyVal,
                  kind: ov.memKind,
                  agent: ov.memAgent,
                }, sleepOpts);
                if (typeof view.refreshHubAfterMutation === "function") {
                  await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
                } else {
                  view.bumpRefresh();
                }
              }
              if (ovId) {
                closed = true;
                closeOverlay(ovId);
              }
            } catch (e) {
              ov.error = String(e?.message || e);
            } finally {
              ov.busy = false; bumpDataVersion();
              if (!closed) asyncCx.notify();
            }
          });
        },
      }),
    );

  return overlayShell(view, t, "Add Memory / Note", body, footer);
}

export function renderConfirmDeleteBeadOverlay(view, _cx, t, state, ov) {
  const p = props() || {};
  const bead = p.bead || { id: p.beadId || "", title: "" };
  const beadId = bead.id || p.beadId || "";
  const bdDown = !state?.bdOnline;
  const warnBanner = overlayOfflineWarning(t, "ov-del-bead-offline", bdDown ? ["bd serve is unreachable"] : []);
  const canDelete = Boolean(!bdDown && !ov.busy && beadId);

  const body = v_flex()
    .id("ov-del-bead-body")
    .flex_1()
    .min_h(0)
    .gap(8)
    .when(Boolean(warnBanner), (el) => el.child(warnBanner))
    .when(Boolean(bead.title), (el) =>
      el.child(
        div()
          .p(8)
          .rounded(6)
          .bg(t.surface)
          .border_1()
          .border_color(t.border)
          .text_size(12)
          .font_medium()
          .text_color(t.foreground)
          .child(bead.title),
      ),
    )
    .child(div().text_size(12).text_color(t.muted).child("This permanently removes the bead from Dolt."))
    .when(Boolean(ov.error), (el) =>
      el.child(
        div()
          .id("ov-del-bead-error")
          .p(8)
          .rounded(6)
          .bg(t.blocked + "18")
          .text_size(11.5)
          .text_color(t.blocked)
          .child(ov.error),
      ),
    );

  const footer = h_flex()
    .flex_none()
    .justify_end()
    .gap(8)
    .child(btn(t, "ov-del-bead-cancel", "Cancel", { px: 9, py: 4, textSize: 11, tooltip: "Cancel and keep this bead", onClick: () => p.overlay && closeOverlay(p.overlay) }))
    .child(
      div()
        .id("ov-del-bead-confirm")
        .px(10)
        .py(5)
        .flex_none()
        .rounded(6)
        .border_1()
        .border_color(t.blocked)
        .bg(t.blocked)
        .text_size(11.5)
        .font_semibold()
        .text_color(t.solid_foreground)
        .tooltip("Permanently delete bead from Dolt")
        .when(!canDelete, (el) => el.opacity(0.45))
        .when(canDelete, (el) =>
          el
            .cursor_pointer()
            .hover((s) => s.opacity(0.9))
            .on_click((_e, evCx) => {
              if (checking() || ov.busy || !beadId) return;
              ov.busy = true;
              ov.error = "";
              evCx.notify();
              let closed = false;
              evCx.spawn(async (asyncCx) => {
                try {
                  await view.client.deleteBead(beadId, makeSleepOpts(asyncCx));
                  if (Array.isArray(view.client?.state?.beads)) {
                    view.client.state.beads = view.client.state.beads.filter((b) => b?.id !== beadId);
                  }
                  if (view.client?.state?.readyIds instanceof Set) {
                    view.client.state.readyIds.delete(beadId);
                  }
                  notify({
                    title: "Deleted bead",
                    body: `${beadId}${bead.title ? `: ${truncateText(bead.title, 48)}` : ""}`,
                    level: "success",
                  });
                  bumpDataVersion();
                  if (p.overlay) {
                    closed = true;
                    closeOverlay(p.overlay);
                  }
                } catch (e) {
                  ov.error = String(e?.message || e);
                } finally {
                  ov.busy = false;
                  bumpDataVersion();
                  if (!closed) asyncCx.notify();
                }
              });
            }),
        )
        .child(ov.busy ? "Deleting..." : "Delete Bead"),
    );

  return overlayShell(view, t, `Delete bead ${beadId}?`, body, footer);
}
