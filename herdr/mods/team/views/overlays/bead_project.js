// Shared Project picker, validated 'New project...' input, and epic-children confirm for Task Detail and Board menu.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex, Input, InputState } from "gpui-base";
import { terminals } from "herdr";
import { bindField, btn, fieldLabel } from "../ui.js";
import {
  beadProjectSlug,
  collectProjects,
  iconPath,
  isValidProjectSlug,
  validateProjectSlug,
} from "../helpers.js";
import { runOptimisticBeadProject } from "../helpers/preflight.js";
import {
  clearDropdownSearch,
  createDropdownSearchState,
  renderDropdown,
} from "../dropdown.js";

export function initBeadProjectState(ov) {
  ov.projectMenuOpen = false;
  ov.projectSearchText = "";
  ov.newProjectMode = false;
  ov.newProjectText = "";
  ov.newProjectError = "";
  ov.pendingProjectChange = null;
  ov.projectSearchState = createDropdownSearchState({
    target: ov,
    key: "projectSearchText",
    placeholder: "Search projects...",
  });
  ov.projectSearchInput = ov.projectSearchState.input;
  ov.newProjectInput = bindField(
    ov,
    "newProjectText",
    InputState.new({ placeholder: "new-project-slug" }),
  );
}

export function collectBeadProjectChoices(state, allTerms, currentProject = "") {
  const set = new Set(collectProjects(state, allTerms));
  const cleanCurrent = String(currentProject || "").trim();
  if (cleanCurrent) set.add(cleanCurrent);
  return Array.from(set).sort();
}

export function selectBeadProject(
  view,
  ov,
  evCx,
  { bead, currentProject, children, targetProject, runMutation, onSuccess = null, closeOnApply = null, notifyOnResult = false },
) {
  const cleanTarget = validateProjectSlug(targetProject, { allowEmpty: true });
  const isEpicWithChildren =
    bead?.issue_type === "epic" && Array.isArray(children) && children.length > 0;
  const anyChildDiffers =
    isEpicWithChildren && children.some((c) => beadProjectSlug(c) !== cleanTarget);

  if (isEpicWithChildren && (cleanTarget !== currentProject || anyChildDiffers)) {
    ov.projectMenuOpen = false;
    ov.newProjectMode = false;
    ov.newProjectError = "";
    ov.pendingProjectChange = {
      targetProject: cleanTarget,
      targetLabel: cleanTarget || "(none)",
      childCount: children.length,
      children,
    };
    evCx.notify();
    return;
  }

  ov.projectMenuOpen = false;
  ov.newProjectMode = false;
  ov.newProjectError = "";
  ov.pendingProjectChange = null;
  const msg = cleanTarget ? `Set project to ${cleanTarget}` : "Cleared project";
  if (view?.client && typeof view.client.setBeadProject === "function") {
    runOptimisticBeadProject(view, evCx, ov, {
      bead,
      children: [],
      targetProject: cleanTarget,
      successMsg: msg,
      closeOnApply,
      notifyOnResult,
      onSuccess,
    });
    return;
  }
  runMutation(
    evCx,
    async (sleepOpts) => {
      await view.client.setBeadProject(bead, cleanTarget, sleepOpts);
      if (typeof onSuccess === "function") onSuccess(cleanTarget);
    },
    msg,
  );
}

function renderBeadProjectConfirm(
  view,
  ov,
  t,
  { idPrefix, bead, disabled, runMutation, onSuccess = null, closeOnApply = null, notifyOnResult = false },
) {
  const pending = ov.pendingProjectChange;
  if (!pending) return null;
  return v_flex()
    .id(`${idPrefix}-confirm`)
    .p(8)
    .gap(6)
    .rounded(6)
    .bg(t.working + "18")
    .border_1()
    .border_color(t.working + "50")
    .child(
      div()
        .text_size(11)
        .font_medium()
        .text_color(t.foreground)
        .child(
          `Apply project "${pending.targetLabel}" to ${pending.childCount} child bead(s) too?`,
        ),
    )
    .child(
      h_flex()
        .flex_wrap()
        .gap(5)
        .child(
          btn(t, `${idPrefix}-confirm-self`, "Only this epic", {
            primary: true,
            disabled,
            px: 8,
            py: 4,
            textSize: 10.5,
            tooltip: `Apply project "${pending.targetLabel}" only to ${bead.id}`,
            onClick: (_e, evCx) => {
              const target = pending.targetProject;
              ov.pendingProjectChange = null;
              const msg = target ? `Set project to ${target}` : "Cleared project";
              if (view?.client && typeof view.client.setBeadProject === "function") {
                runOptimisticBeadProject(view, evCx, ov, {
                  bead,
                  children: [],
                  targetProject: target,
                  successMsg: msg,
                  closeOnApply,
                  notifyOnResult,
                  onSuccess,
                });
                return;
              }
              runMutation(
                evCx,
                async (sleepOpts) => {
                  await view.client.setBeadProject(bead, target, sleepOpts);
                  if (typeof onSuccess === "function") onSuccess(target);
                },
                msg,
              );
            },
          }),
        )
        .child(
          btn(
            t,
            `${idPrefix}-confirm-children`,
            `Epic + ${pending.childCount} children`,
            {
              disabled,
              px: 8,
              py: 4,
              textSize: 10.5,
              tooltip: `Apply project "${pending.targetLabel}" to ${bead.id} and ${pending.childCount} child bead(s)`,
              onClick: (_e, evCx) => {
                const target = pending.targetProject;
                const kids = pending.children;
                ov.pendingProjectChange = null;
                const msg = target
                  ? `Set project to ${target} (+${kids.length} children)`
                  : `Cleared project (+${kids.length} children)`;
                if (view?.client && typeof view.client.setBeadProject === "function") {
                  runOptimisticBeadProject(view, evCx, ov, {
                    bead,
                    children: kids,
                    targetProject: target,
                    successMsg: msg,
                    closeOnApply,
                    notifyOnResult,
                    onSuccess,
                  });
                  return;
                }
                runMutation(
                  evCx,
                  async (sleepOpts) => {
                    await view.client.setBeadProject(bead, target, {
                      ...sleepOpts,
                      children: kids,
                    });
                    if (typeof onSuccess === "function") onSuccess(target);
                  },
                  msg,
                );
              },
            },
          ),
        )
        .child(
          btn(t, `${idPrefix}-confirm-cancel`, "Cancel", {
            disabled,
            px: 8,
            py: 4,
            textSize: 10.5,
            tooltip: "Cancel project change",
            onClick: (_e, evCx) => {
              ov.pendingProjectChange = null;
              evCx.notify();
            },
          }),
        ),
    );
}

function renderNewProjectInputRow(
  view,
  ov,
  t,
  { idPrefix, bead, currentProject, children, disabled, runMutation, onSuccess = null, closeOnApply = null, notifyOnResult = false },
) {
  const raw = String(ov.newProjectText || "").trim();
  const valid = Boolean(raw && isValidProjectSlug(raw));
  const invalidNonEmpty = Boolean(raw && !valid);
  const resetNewInput = () => {
    ov.newProjectText = "";
    ov.newProjectInput?.set_value?.("");
    ov.newProjectError = "";
  };
  return v_flex()
    .id(`${idPrefix}-new-box`)
    .gap(5)
    .child(
      h_flex()
        .gap(5)
        .items_center()
        .child(
          div()
            .id(`${idPrefix}-new-wrap`)
            .flex_1()
            .min_w(0)
            .h(28)
            .px(8)
            .flex()
            .items_center()
            .rounded(6)
            .border_1()
            .border_color(invalidNonEmpty ? t.blocked : t.input)
            .bg(t.background)
            .child(
              Input.new(ov.newProjectInput)
                .flex_1()
                .min_w(0)
                .text_size(11)
                .text_color(t.foreground),
            ),
        )
        .child(
          btn(t, `${idPrefix}-new-apply`, "Apply", {
            primary: true,
            disabled: disabled || !valid,
            px: 8,
            py: 4,
            textSize: 10.5,
            tooltip: valid
              ? `Assign project ${raw}`
              : "Enter a valid project slug (^[a-z0-9-]{1,64}$)",
            onClick: (_e, evCx) => {
              if (!valid) return;
              selectBeadProject(view, ov, evCx, {
                bead,
                currentProject,
                children,
                targetProject: raw,
                runMutation,
                closeOnApply,
                notifyOnResult,
                onSuccess: (applied) => {
                  resetNewInput();
                  if (typeof onSuccess === "function") onSuccess(applied);
                },
              });
              if (ov.pendingProjectChange) {
                resetNewInput();
              }
            },
          }),
        )
        .child(
          btn(t, `${idPrefix}-new-cancel`, "Cancel", {
            disabled,
            px: 7,
            py: 4,
            textSize: 10.5,
            tooltip: "Cancel creating new project",
            onClick: (_e, evCx) => {
              ov.newProjectMode = false;
              resetNewInput();
              evCx.notify();
            },
          }),
        ),
    )
    .when(invalidNonEmpty || Boolean(ov.newProjectError), (el) =>
      el.child(
        div()
          .id(`${idPrefix}-new-error`)
          .text_size(10.5)
          .text_color(t.blocked)
          .child(ov.newProjectError || "Project slug must match ^[a-z0-9-]{1,64}$"),
      ),
    );
}

export function renderBeadDetailProjectControl(
  view,
  ov,
  t,
  state,
  { bead, currentProject, children, runBeadMutation },
) {
  const allTerms = terminals() || [];
  const projects = collectBeadProjectChoices(state, allTerms, currentProject);
  const disabled = !state.bdOnline || Boolean(ov.busy);
  const cleanSearch = String(ov.projectSearchText || "").trim();
  const showQuickCreate = Boolean(
    cleanSearch && !projects.includes(cleanSearch) && isValidProjectSlug(cleanSearch),
  );

  const actionItems = [
    {
      value: "",
      label: "(none)",
      sublabel: "Clear project label",
      tooltip: "Clear project label from this bead",
      active: !currentProject,
      onSelect: (evCx) =>
        selectBeadProject(view, ov, evCx, {
          bead,
          currentProject,
          children,
          targetProject: "",
          runMutation: runBeadMutation,
        }),
    },
    {
      value: "__new__",
      label: "New project...",
      sublabel: "Enter a new project slug",
      tooltip: "Enter a new project slug",
      active: Boolean(ov.newProjectMode),
      onSelect: (evCx) => {
        ov.newProjectMode = true;
        ov.newProjectError = "";
        ov.pendingProjectChange = null;
        evCx.notify();
      },
    },
  ];
  if (showQuickCreate) {
    actionItems.push({
      value: `__new_${cleanSearch}`,
      label: `New project "${cleanSearch}"...`,
      sublabel: `Set project to ${cleanSearch}`,
      tooltip: `Assign new project ${cleanSearch}`,
      active: false,
      onSelect: (evCx) =>
        selectBeadProject(view, ov, evCx, {
          bead,
          currentProject,
          children,
          targetProject: cleanSearch,
          runMutation: runBeadMutation,
        }),
    });
  }

  const sections = [{ heading: "", items: actionItems }];
  if (projects.length > 0) {
    sections.push({
      heading: "PROJECTS",
      items: projects.map((proj) => ({
        value: proj,
        label: proj,
        tooltip: `Assign bead to project ${proj}`,
        active: currentProject === proj,
        onSelect: (evCx) =>
          selectBeadProject(view, ov, evCx, {
            bead,
            currentProject,
            children,
            targetProject: proj,
            runMutation: runBeadMutation,
          }),
      })),
    });
  }

  return v_flex()
    .id("ov-bead-project-section")
    .gap(5)
    .child(fieldLabel(t, "PROJECT"))
    .child(
      h_flex()
        .flex_wrap()
        .gap(6)
        .items_center()
        .child(
          renderDropdown(t, {
            id: "ov-bead-project-dropdown",
            open: Boolean(ov.projectMenuOpen),
            onOpenChange: (next, evCx) => {
              ov.projectMenuOpen = Boolean(next);
              evCx.notify();
            },
            triggerLabel: currentProject || "(none)",
            compact: true,
            disabled,
            width: 240,
            tooltip: `Assign project (current: ${currentProject || "(none)"})`,
            searchState: ov.projectSearchState,
            minSearchItems: 0,
            emptyText: "No matches",
            sections,
          }),
        ),
    )
    .when(Boolean(ov.newProjectMode), (el) =>
      el.child(
        renderNewProjectInputRow(view, ov, t, {
          idPrefix: "ov-bead-project",
          bead,
          currentProject,
          children,
          disabled,
          runMutation: runBeadMutation,
        }),
      ),
    )
    .when(Boolean(ov.pendingProjectChange), (el) =>
      el.child(
        renderBeadProjectConfirm(view, ov, t, {
          idPrefix: "ov-bead-project",
          bead,
          disabled,
          runMutation: runBeadMutation,
        }),
      ),
    );
}

function renderProjectOptionRow(t, id, label, active, bdDisabled, tooltip, onClick) {
  return h_flex()
    .id(id)
    .h(26)
    .px(8)
    .gap(7)
    .flex_none()
    .items_center()
    .rounded(6)
    .bg(active ? t.selected : t.background)
    .text_size(11.5)
    .text_color(bdDisabled ? t.dim : t.foreground)
    .tooltip(tooltip)
    .when(bdDisabled, (el) => el.opacity(0.45))
    .when(!bdDisabled, (el) => el.cursor_pointer().hover((s) => s.bg(t.hover)).on_click(onClick))
    .child(div().flex_none().w(12).text_size(11).font_semibold().text_color(t.accent).child(active ? "\u2713" : " "))
    .child(div().flex_1().min_w(0).truncate().child(label));
}

function buildSubmenuPicker(view, ov, { bead, currentProject, children, rawQuery, filteredProjects, showQuickCreate, matches, bdDisabled, wrapMenuMutation, closeOnApply = null, notifyOnResult = false }) {
  let submenuEnterPicked = false;
  return (evCx) => {
    if (submenuEnterPicked || bdDisabled || ov.pendingProjectChange) return false;
    const pick = (targetProject) => {
      submenuEnterPicked = true;
      selectBeadProject(view, ov, evCx, { bead, currentProject, children, targetProject, runMutation: wrapMenuMutation, closeOnApply, notifyOnResult });
      return true;
    };
    if (filteredProjects.length > 0) return pick(filteredProjects[0]);
    if (showQuickCreate) return pick(rawQuery);
    if (matches("(none) clear")) return pick("");
    return false;
  };
}

function renderBeadProjectSubmenuList(view, ov, t, { bead, beadId, currentProject, children, rawQuery, filteredProjects, showQuickCreate, matches, bdDisabled, wrapMenuMutation, closeOnApply = null, notifyOnResult = false, divider }) {
  const selectProj = (targetProject) => (_e, evCx) =>
    selectBeadProject(view, ov, evCx, { bead, currentProject, children, targetProject, runMutation: wrapMenuMutation, closeOnApply, notifyOnResult });

  return v_flex()
    .gap(2)
    .child(
      h_flex()
        .id("ov-bead-menu-project-search-wrap")
        .flex_none()
        .mx(4)
        .my(2)
        .h(26)
        .px(8)
        .gap(6)
        .items_center()
        .rounded(6)
        .border_1()
        .border_color(t.input)
        .bg(t.background)
        .child(svg(iconPath("search")).size(11).flex_none().text_color(t.dim))
        .child(Input.new(ov.projectSearchInput).flex_1().min_w(0).text_size(11).text_color(t.foreground)),
    )
    .when(matches("(none) clear"), (inner) =>
      inner.child(renderProjectOptionRow(t, "ov-bead-menu-project-none", "(none)", !currentProject, bdDisabled, "Clear project label", selectProj(""))),
    )
    .when(matches("new project...") || Boolean(ov.newProjectMode), (inner) =>
      inner.child(
        renderProjectOptionRow(t, "ov-bead-menu-project-new", "New project...", Boolean(ov.newProjectMode), bdDisabled, "Enter a new project slug", (_e, evCx) => {
          ov.newProjectMode = true;
          ov.newProjectError = "";
          evCx.notify();
        }),
      ),
    )
    .when(showQuickCreate, (inner) =>
      inner.child(renderProjectOptionRow(t, `ov-bead-menu-project-new-${rawQuery}`, `New project "${rawQuery}"...`, false, bdDisabled, `Move bead to new project ${rawQuery}`, selectProj(rawQuery))),
    )
    .when(Boolean(ov.newProjectMode), (inner) =>
      inner.child(
        div()
          .px(6)
          .py(3)
          .child(renderNewProjectInputRow(view, ov, t, { idPrefix: "ov-bead-menu-project", bead, currentProject, children, disabled: bdDisabled, runMutation: wrapMenuMutation, closeOnApply, notifyOnResult })),
      ),
    )
    .child(divider())
    .children(
      filteredProjects.map((proj) =>
        renderProjectOptionRow(t, `ov-bead-menu-project-item-${proj}`, proj, currentProject === proj, bdDisabled, `Move bead to project ${proj}`, selectProj(proj)),
      ),
    )
    .when(filteredProjects.length === 0 && !matches("(none)") && !matches("new project...") && !showQuickCreate, (inner) =>
      inner.child(div().id("ov-bead-menu-project-empty").px(8).py(6).text_size(11).text_color(t.dim).child("No matches")),
    );
}

export function renderBeadMenuProjectSubmenu(
  view,
  ov,
  t,
  state,
  { bead, beadId, currentProject, children, bdDisabled, runMenuMutation, closeOnApply = null, divider },
) {
  const projects = collectBeadProjectChoices(state, terminals() || [], currentProject);
  const rawQuery = String(ov.projectSearchText || "").trim();
  const query = rawQuery.toLowerCase();
  const matches = (text) => !query || String(text || "").toLowerCase().includes(query);
  const filteredProjects = projects.filter((proj) => matches(proj));
  const showQuickCreate = Boolean(rawQuery && !projects.includes(rawQuery) && isValidProjectSlug(rawQuery));
  const notifyOnResult = true;

  const wrapMenuMutation = (evCx, fn, msg) => {
    const label = String(msg || "").startsWith("Set project to ")
      ? String(msg).slice("Set project to ".length)
      : (String(msg || "").startsWith("Cleared project") ? "(none)" : String(msg || ""));
    return runMenuMutation(evCx, fn, { title: "Updated project", body: `${beadId} -> ${label}`, level: "success" });
  };

  const pickFirstSubmenuMatch = buildSubmenuPicker(view, ov, {
    bead, currentProject, children, rawQuery, filteredProjects, showQuickCreate, matches, bdDisabled, wrapMenuMutation, closeOnApply, notifyOnResult,
  });
  if (ov.projectSearchState) {
    ov.projectSearchState._onDropdownSubmit = (evCx) => { pickFirstSubmenuMatch(evCx); };
  }

  return v_flex()
    .id("ov-bead-menu-project-submenu")
    .gap(2)
    .on_key_down((e, evCx) => {
      const k = String(e?.key || "").toLowerCase();
      if (k === "escape") {
        if (rawQuery && ov.projectSearchInput) {
          clearDropdownSearch(ov.projectSearchState, ov.projectSearchInput, null, evCx);
          ov.projectSearchInput.focus?.();
        } else {
          ov.submenu = "";
          ov.newProjectMode = false;
          ov.pendingProjectChange = null;
        }
        evCx?.notify?.();
        evCx?.stop_propagation?.();
        return;
      }
      if (k === "enter" && pickFirstSubmenuMatch(evCx)) evCx?.stop_propagation?.();
    })
    .child(
      h_flex()
        .id("ov-bead-menu-project-back")
        .h(26)
        .px(8)
        .gap(6)
        .flex_none()
        .items_center()
        .rounded(6)
        .text_size(11.5)
        .font_semibold()
        .text_color(t.accent)
        .tooltip("Back to bead actions")
        .cursor_pointer()
        .hover((s) => s.bg(t.hover))
        .on_click((_e, evCx) => {
          ov.submenu = "";
          ov.newProjectMode = false;
          ov.pendingProjectChange = null;
          evCx.notify();
        })
        .child("< Back")
        .child(div().flex_1())
        .child(div().text_size(10).text_color(t.dim).child(currentProject || "(none)")),
    )
    .child(divider())
    .when(Boolean(ov.pendingProjectChange), (el) =>
      el.child(div().px(4).py(2).child(renderBeadProjectConfirm(view, ov, t, { idPrefix: "ov-bead-menu-project", bead, disabled: bdDisabled, runMutation: wrapMenuMutation, closeOnApply, notifyOnResult }))),
    )
    .when(!ov.pendingProjectChange, (el) =>
      el.child(renderBeadProjectSubmenuList(view, ov, t, {
        bead, beadId, currentProject, children, rawQuery, filteredProjects, showQuickCreate, matches, bdDisabled, wrapMenuMutation, closeOnApply, notifyOnResult, divider,
      })),
    );
}
