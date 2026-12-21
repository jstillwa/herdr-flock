// Save Finished Epic as Runbook Template overlay (save-runbook).

import { div } from "gpui-kit";
import { v_flex, h_flex, InputState } from "gpui-base";
import { closeOverlay, props, checking, notify } from "herdr";
import { AGENT_SLUG_RE } from "../../constants.js";
import { makeSleepOpts } from "../../client_transport.js";
import { btn, bindField, bumpDataVersion, fieldLabel, inputBox } from "../ui.js";
import { createDropdownSearchState, renderDropdown } from "../dropdown.js";
import { overlayShell } from "./shell.js";

function suggestRunbookSlug(raw) {
  return String(raw || "epic-template")
    .toLowerCase()
    .replace(/[^a-z0-9-]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 32) || "epic-template";
}

function formatRunbookGates(gates) {
  if (!Array.isArray(gates)) return "";
  return gates
    .map((g) => (typeof g === "string" ? g.trim() : String(g?.name || g?.kind || "").trim()))
    .filter(Boolean)
    .join(", ");
}

function formatRunbookExitCriteria(criteria) {
  if (!Array.isArray(criteria)) return "";
  return criteria.map((c) => String(c || "").trim()).filter(Boolean).join(" | ");
}

function buildEditRunbookPayload(ov) {
  const base = ov.editRunbook && typeof ov.editRunbook === "object" ? ov.editRunbook : {};
  const existingGates = new Map(
    (Array.isArray(base.gates) ? base.gates : [])
      .filter((g) => g && typeof g === "object" && g.name)
      .map((g) => [String(g.name).trim().toLowerCase(), g]),
  );
  const gates = String(ov.gatesText || "")
    .split(",")
    .map((g) => g.trim())
    .filter(Boolean)
    .map((name) => {
      const prev = existingGates.get(name.toLowerCase());
      return prev ? { ...prev, name } : name;
    });
  const exitCriteria = String(ov.exitCriteriaText || "")
    .split("|")
    .map((c) => c.trim())
    .filter(Boolean);
  const payload = {
    slug: ov.slug,
    name: String(ov.name || "").trim(),
    description: String(ov.description || "").trim(),
    team: String(ov.team || "coding").trim() || "coding",
    gates,
    exit_criteria: exitCriteria,
  };
  for (const key of [
    "when_to_use",
    "project",
    "repo",
    "default_machine",
    "launch_mode",
    "merge_into",
    "auto_merge",
    "max_concurrent_runs",
    "phases",
    "epic",
    "beads",
    "tags",
  ]) {
    if (base[key] !== undefined) payload[key] = base[key];
  }
  return payload;
}

function submitSaveRunbook(view, evCx, ov, ovId) {
  if (checking() || ov.busy) return;
  const activeOvId = ovId ?? props()?.overlay;
  ov.busy = true;
  ov.error = "";
  evCx.notify();
  let closed = false;
  evCx.spawn(async (asyncCx) => {
    try {
      if (ov.isEdit) {
        const payload = buildEditRunbookPayload(ov);
        const res = await view.client.updateRunbook(ov.slug, payload, makeSleepOpts(asyncCx));
        view.bumpRefresh();
        notify({
          title: "Updated runbook template",
          body: `Updated '${res?.slug || ov.slug}'`,
          level: "success",
        });
      } else {
        const gates = String(ov.gatesText || "").split(",").map((g) => g.trim()).filter(Boolean);
        const exitCriteria = String(ov.exitCriteriaText || "").split("|").map((c) => c.trim()).filter(Boolean);
        const payload = {
          epic_id: ov.epicId,
          slug: String(ov.slug || "").trim(),
          name: String(ov.name || "").trim(),
          team: String(ov.team || "coding").trim(),
          description: String(ov.description || "").trim(),
          gates,
          exit_criteria: exitCriteria,
        };
        const res = await view.client.saveRunbookFromEpic(payload, makeSleepOpts(asyncCx));
        view.bumpRefresh();
        notify({
          title: "Saved runbook template",
          body: `Saved '${res?.runbook?.slug || payload.slug}' from ${ov.epicId}`,
          level: "success",
        });
      }
      if (activeOvId) {
        closed = true;
        closeOverlay(activeOvId);
      }
    } catch (e) {
      ov.error = String(
        e?.detail || e?.message || e || (ov.isEdit ? "Failed to update runbook template" : "Failed to save runbook template"),
      );
    } finally {
      ov.busy = false;
      bumpDataVersion();
      if (!closed) asyncCx.notify();
    }
  });
}

export function initSaveRunbookOverlayState(p, _cx, view) {
  const isEdit = Boolean(p?.mode === "edit" || p?.runbook || (!p?.epicId && p?.runbookSlug));
  const editRb = isEdit
    ? (p?.runbook || (view?.client?.state?.runbooks || []).find((r) => r?.slug === p?.runbookSlug) || null)
    : null;
  const epicId = isEdit ? "" : String(p?.epicId || "").trim();
  const initialSlug = isEdit
    ? String(editRb?.slug || p?.runbookSlug || "").trim()
    : suggestRunbookSlug(p?.suggestedSlug || p?.title || epicId || "epic-template");
  const initialName = isEdit
    ? String(editRb?.name || p?.title || initialSlug).trim()
    : String(p?.title || epicId || "Saved Runbook").trim();
  const defaultTeam = (view?.client?.state?.teams || [])[0]?.slug || "coding";
  const initialTeam = String((isEdit ? editRb?.team : p?.team) || defaultTeam).trim() || "coding";
  const initialGates = isEdit ? formatRunbookGates(editRb?.gates) : "review, lint, verify";
  const initialExit = isEdit ? formatRunbookExitCriteria(editRb?.exit_criteria) : "";
  const initialDesc = String((isEdit ? editRb?.description : p?.description) || "").trim();
  const ov = {
    kind: "save-runbook",
    isEdit,
    editRunbook: editRb,
    epicId,
    slug: initialSlug,
    name: initialName,
    team: initialTeam,
    teamMenuOpen: false,
    gatesText: initialGates,
    exitCriteriaText: initialExit,
    description: initialDesc,
    busy: false,
    error: "",
  };
  ov.slugInput = bindField(ov, "slug", InputState.new({ value: initialSlug, placeholder: "runbook-slug (a-z, 0-9, -)" }));
  ov.nameInput = bindField(ov, "name", InputState.new({ value: initialName, placeholder: "Template display name" }));
  ov.gatesInput = bindField(ov, "gatesText", InputState.new({ value: initialGates, placeholder: "review, lint, verify" }));
  ov.exitInput = bindField(ov, "exitCriteriaText", InputState.new({ value: initialExit, placeholder: "Optional pipe-separated criteria (A | B)" }));
  ov.descInput = bindField(ov, "description", InputState.new({ value: initialDesc, placeholder: "Optional description" }));
  ov.teamSearch = createDropdownSearchState({ placeholder: "Search team presets..." });
  return ov;
}

export function renderSaveRunbookOverlay(view, _cx, t, state, ov) {
  const ovId = props()?.overlay;
  const teams = state.teams || [];
  const slugValid = AGENT_SLUG_RE.test(String(ov.slug || "").trim());
  const canSave = ov.isEdit
    ? Boolean(slugValid && state.hubOnline && !ov.busy)
    : Boolean(ov.epicId && slugValid && state.hubOnline && state.bdOnline && !ov.busy);

  const body = v_flex()
    .id("ov-save-rb-body")
    .flex_1()
    .min_h(0)
    .gap(8)
    .overflow_y_scrollbar()
    .child(
      div()
        .id("ov-save-rb-source-banner")
        .p(8)
        .rounded(6)
        .bg(t.surface)
        .border_1()
        .border_color(t.border)
        .text_size(11.5)
        .text_color(t.foreground)
        .child(
          ov.isEdit
            ? `Editing Runbook: ${ov.slug || "(none)"} (slug is immutable)`
            : `Source Epic: ${ov.epicId || "(none)"}`,
        ),
    )
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "TEMPLATE SLUG", { size: 11 }))
        .when(ov.isEdit, (el) =>
          el.child(
            h_flex()
              .id("ov-save-rb-slug-readonly")
              .h(30)
              .px(10)
              .items_center()
              .rounded(7)
              .bg(t.surface)
              .border_1()
              .border_color(t.border)
              .text_size(12)
              .text_color(t.muted)
              .tooltip("Runbook slug cannot be changed when editing")
              .child(ov.slug || "(none)"),
          ),
        )
        .when(!ov.isEdit, (el) =>
          el.child(inputBox(t, "ov-save-rb-slug-wrap", ov.slugInput, { height: 30, px: 10, rounded: 7, textSize: 12 })),
        ),
    )
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "TEMPLATE NAME", { size: 11 }))
        .child(inputBox(t, "ov-save-rb-name-wrap", ov.nameInput, { height: 30, px: 10, rounded: 7, textSize: 12 })),
    )
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "TEAM PRESET", { size: 11 }))
        .child(
          renderDropdown(t, {
            id: "ov-save-rb-team-dropdown",
            open: Boolean(ov.teamMenuOpen),
            onOpenChange: (next, evCx) => {
              ov.teamMenuOpen = Boolean(next);
              evCx.notify();
            },
            triggerLabel: ov.team || "coding",
            width: 280,
            tooltip: "Select team preset bound to this runbook template",
            searchState: ov.teamSearch,
            items: (teams.length > 0 ? teams : [{ slug: "coding", name: "Coding Team" }, { slug: "review", name: "Review Team" }]).map((tm) => ({
              value: tm.slug,
              label: tm.name || tm.slug,
              tooltip: `Bind team preset ${tm.slug}`,
              active: ov.team === tm.slug,
              onSelect: (evCx) => {
                ov.team = tm.slug;
                evCx.notify();
              },
            })),
          }),
        ),
    )
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "GATES (COMMA-SEPARATED)", { size: 11 }))
        .child(inputBox(t, "ov-save-rb-gates-wrap", ov.gatesInput, { height: 30, px: 10, rounded: 7, textSize: 12 })),
    )
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "EXIT CRITERIA (PIPE-SEPARATED, OPTIONAL)", { size: 11 }))
        .child(inputBox(t, "ov-save-rb-exit-wrap", ov.exitInput, { height: 30, px: 10, rounded: 7, textSize: 12 })),
    )
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "DESCRIPTION (OPTIONAL)", { size: 11 }))
        .child(inputBox(t, "ov-save-rb-desc-wrap", ov.descInput, { height: 30, px: 10, rounded: 7, textSize: 12 })),
    )
    .when(Boolean(ov.error), (el) =>
      el.child(div().id("ov-save-rb-error").p(8).rounded(6).bg(t.blocked + "20").text_size(11.5).text_color(t.blocked).child(ov.error)),
    );

  const footer = h_flex()
    .flex_none()
    .gap(8)
    .justify_end()
    .child(
      btn(t, "ov-save-rb-cancel", "Cancel", {
        px: 10,
        py: 5,
        textSize: 11.5,
        tooltip: "Cancel without saving runbook template",
        onClick: () => ovId && closeOverlay(ovId),
      }),
    )
    .child(
      btn(t, "ov-save-rb-submit", ov.busy ? "Saving..." : (ov.isEdit ? "Save Changes" : "Save Template"), {
        primary: true, disabled: !canSave, icon: ov.busy ? "spinner" : null, px: 11, py: 5, textSize: 11.5,
        tooltip: ov.isEdit
          ? "Save changes to this runbook template"
          : "Extract this epic's bead tree and dependencies into a reusable runbook template",
        onClick: (_e, evCx) => submitSaveRunbook(view, evCx, ov, ovId),
      }),
    );

  return overlayShell(
    view,
    t,
    ov.isEdit ? "Edit Runbook Template" : "Save Epic as Runbook Template",
    body,
    footer,
  );
}
