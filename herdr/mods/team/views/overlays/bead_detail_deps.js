// Open-children, blockers, and dependents sections for Task Detail (bead-detail) overlay.

import { div } from "gpui-kit";
import { v_flex, h_flex, Input } from "gpui-base";
import { closeOverlay } from "herdr";
import { btn, fieldLabel } from "../ui.js";
import { openBeadDetail, findOpenChildren } from "../helpers.js";

export function collectOpenChildren(bead, detail, allBeads) {
  const openChildrenById = new Map();
  for (const c of findOpenChildren(bead, allBeads || [])) {
    if (c?.id) openChildrenById.set(c.id, c);
  }
  for (const dep of Array.isArray(detail?.dependents) ? detail.dependents : []) {
    const depType = dep?.dependency_type || dep?.type || "";
    if (depType !== "parent-child") continue;
    const item = dep?.issue && typeof dep.issue === "object" ? dep.issue : dep;
    const cid = item?.id || dep?.issue_id || "";
    const status = item?.status || dep?.status || "";
    if (!cid || cid === bead?.id || status === "closed") continue;
    if (!openChildrenById.has(cid)) {
      openChildrenById.set(cid, {
        id: cid,
        title: item?.title || dep?.title || cid,
        status: status || "open",
      });
    }
  }
  return Array.from(openChildrenById.values()).sort((a, b) =>
    String(a.id).localeCompare(String(b.id)),
  );
}

export function renderOpenChildrenSection(t, p, openChildren) {
  return v_flex()
    .id("ov-bead-open-children")
    .gap(5)
    .child(fieldLabel(t, `OPEN CHILDREN (${openChildren.length})`))
    .children(
      openChildren.map((c) =>
        h_flex()
          .id(`ov-bead-open-child-${c.id}`)
          .px(8)
          .py(6)
          .gap(8)
          .items_center()
          .rounded(6)
          .bg(t.surface)
          .border_1()
          .border_color(t.border)
          .tooltip(`Open child bead ${c.id}`)
          .cursor_pointer()
          .hover((s) => s.bg(t.hover).border_color(t.accent))
          .on_click(() => {
            if (p.overlay) closeOverlay(p.overlay);
            openBeadDetail(c.id);
          })
          .child(div().flex_none().text_size(11).font_semibold().text_color(t.accent).child(c.id))
          .child(
            div()
              .flex_none()
              .px(5)
              .py(1)
              .rounded(4)
              .bg(t.raised)
              .border_1()
              .border_color(t.border)
              .text_size(10)
              .text_color(t.muted)
              .child(c.status || "open"),
          )
          .child(div().flex_1().min_w(0).truncate().text_size(11.5).text_color(t.foreground).child(c.title || c.id)),
      ),
    );
}

export function normalizeDepList(rawList) {
  const byKey = new Map();
  for (const dep of Array.isArray(rawList) ? rawList : []) {
    if (!dep || typeof dep !== "object") continue;
    const depType = String(dep.dependency_type || dep.type || "blocks").trim() || "blocks";
    if (depType === "parent-child") continue;
    const item = dep.issue && typeof dep.issue === "object" ? dep.issue : dep;
    const id = String(item.id || dep.depends_on_id || dep.issue_id || "").trim();
    if (!id) continue;
    const key = `${id}::${depType}`;
    if (!byKey.has(key)) {
      byKey.set(key, {
        id,
        title: String(item.title || dep.title || id),
        status: String(item.status || dep.status || "open"),
        depType,
      });
    }
  }
  return Array.from(byKey.values()).sort((a, b) => {
    const aClosed = a.status === "closed" ? 1 : 0;
    const bClosed = b.status === "closed" ? 1 : 0;
    if (aClosed !== bClosed) return aClosed - bClosed;
    return a.id.localeCompare(b.id);
  });
}

export function collectBeadDependencies(bead, detail) {
  const rawDeps = Array.isArray(detail?.dependencies)
    ? detail.dependencies
    : (Array.isArray(bead?.dependencies) ? bead.dependencies : []);
  const rawDependents = Array.isArray(detail?.dependents)
    ? detail.dependents
    : (Array.isArray(bead?.dependents) ? bead.dependents : []);
  return {
    blockers: normalizeDepList(rawDeps),
    dependents: normalizeDepList(rawDependents),
  };
}

export function renderDepRowContent(t, d, isBlocker) {
  const closed = d.status === "closed";
  const statusColor = closed ? t.done : (isBlocker ? t.blocked : t.muted);
  return [
    div().flex_none().text_size(11).font_semibold().text_color(t.accent).child(d.id),
    div()
      .flex_none()
      .px(5)
      .py(1)
      .rounded(4)
      .bg(t.raised)
      .border_1()
      .border_color(t.border)
      .text_size(10)
      .text_color(t.muted)
      .child(d.depType),
    div()
      .flex_none()
      .px(5)
      .py(1)
      .rounded(4)
      .bg(closed ? t.done + "18" : t.raised)
      .border_1()
      .border_color(closed ? t.done + "50" : t.border)
      .text_size(10)
      .text_color(statusColor)
      .child(d.status || "open"),
    div().flex_1().min_w(0).truncate().text_size(11.5).text_color(t.foreground).child(d.title || d.id),
  ];
}

export function renderBlockersSection(view, ov, t, p, state, beadId, blockers, runOptimisticBeadMutation) {
  const trimmedInput = (ov.blockerInputText || "").trim();
  const canAdd = Boolean(state.bdOnline && !ov.busy && trimmedInput && trimmedInput !== beadId);
  const depItemId = (dep) => {
    const item = dep?.issue && typeof dep.issue === "object" ? dep.issue : dep;
    return String(item?.id || dep?.depends_on_id || dep?.issue_id || "").trim();
  };
  return v_flex()
    .id("ov-bead-blockers")
    .gap(5)
    .child(fieldLabel(t, `BLOCKERS (${blockers.length})`, { size: 11 }))
    .children(
      blockers.map((d) =>
        h_flex()
          .id(`ov-bead-blocker-row-${d.id}`)
          .gap(6)
          .items_center()
          .child(
            h_flex()
              .id(`ov-bead-blocker-${d.id}`)
              .flex_1()
              .min_w(0)
              .px(8)
              .py(6)
              .gap(6)
              .items_center()
              .rounded(6)
              .bg(t.surface)
              .border_1()
              .border_color(t.border)
              .tooltip(`Open blocker bead ${d.id}`)
              .cursor_pointer()
              .hover((s) => s.bg(t.hover).border_color(t.accent))
              .on_click(() => {
                if (p.overlay) closeOverlay(p.overlay);
                openBeadDetail(d.id);
              })
              .children(renderDepRowContent(t, d, true)),
          )
          .child(
            btn(t, `ov-bead-dep-rm-${d.id}`, "Remove", {
              disabled: !state.bdOnline || ov.busy,
              px: 7,
              py: 4,
              textSize: 10.5,
              tooltip: `Remove dependency on ${d.id}`,
              onClick: (_e, evCx) =>
                runOptimisticBeadMutation(evCx, {
                  apply: (b) => {
                    if (!b) return b;
                    const deps = Array.isArray(b.dependencies) ? b.dependencies : [];
                    return {
                      ...b,
                      dependencies: deps.filter((dep) => depItemId(dep) !== d.id),
                    };
                  },
                  matchesServer: (b) =>
                    Boolean(b && !(Array.isArray(b.dependencies) && b.dependencies.some((dep) => depItemId(dep) === d.id))),
                  mutate: (sleepOpts) => view.client.removeBeadDependency(beadId, d.id, sleepOpts),
                  successMsg: `Removed dependency on ${d.id}`,
                }),
            }),
          ),
      ),
    )
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(
          div()
            .id("ov-bead-dep-input-wrap")
            .flex_1()
            .min_w(0)
            .h(30)
            .px(8)
            .flex()
            .items_center()
            .rounded(6)
            .border_1()
            .border_color(ov.blockerInputFocused ? t.accent : t.input)
            .bg(t.background)
            .child(Input.new(ov.blockerInput).flex_1().min_w(0).text_size(11.5).text_color(t.foreground)),
        )
        .child(
          btn(t, "ov-bead-dep-add-submit", "Add blocker", {
            disabled: !canAdd,
            px: 9,
            py: 4,
            textSize: 11,
            tooltip: `Add blocking dependency for ${beadId}`,
            onClick: (_e, evCx) => {
              const depId = (ov.blockerInputText || "").trim();
              if (!depId || depId === beadId) return;
              const targetObj = (state.beads || []).find((x) => x?.id === depId) || null;
              ov.blockerInputText = "";
              ov.blockerInput?.set_value?.("");
              runOptimisticBeadMutation(evCx, {
                apply: (b) => {
                  if (!b) return b;
                  const deps = Array.isArray(b.dependencies) ? b.dependencies : [];
                  if (deps.some((dep) => depItemId(dep) === depId)) return b;
                  return {
                    ...b,
                    dependencies: [
                      ...deps,
                      {
                        dependency_type: "blocks",
                        depends_on_id: depId,
                        issue: targetObj || { id: depId, title: depId, status: "open" },
                      },
                    ],
                  };
                },
                matchesServer: (b) =>
                  Boolean(b && Array.isArray(b.dependencies) && b.dependencies.some((dep) => depItemId(dep) === depId)),
                mutate: (sleepOpts) => view.client.addBeadDependency(beadId, depId, "blocks", sleepOpts),
                onRollback: () => {
                  if (!ov.blockerInputText) {
                    ov.blockerInputText = depId;
                    ov.blockerInput?.set_value?.(depId);
                  }
                },
                successMsg: `Added blocker ${depId}`,
              });
            },
          }),
        ),
    );
}

export function renderDependentsSection(t, p, dependents) {
  return v_flex()
    .id("ov-bead-dependents")
    .gap(5)
    .child(fieldLabel(t, `DEPENDENTS (${dependents.length})`, { size: 11 }))
    .children(
      dependents.map((d) =>
        h_flex()
          .id(`ov-bead-dependent-${d.id}`)
          .px(8)
          .py(6)
          .gap(6)
          .items_center()
          .rounded(6)
          .bg(t.surface)
          .border_1()
          .border_color(t.border)
          .tooltip(`Open dependent bead ${d.id}`)
          .cursor_pointer()
          .hover((s) => s.bg(t.hover).border_color(t.accent))
          .on_click(() => {
            if (p.overlay) closeOverlay(p.overlay);
            openBeadDetail(d.id);
          })
          .children(renderDepRowContent(t, d, false)),
      ),
    );
}
