// Context Rule editor, save logic, and settings form.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking, terminals } from "herdr";
import { pill, runBusyKey, toggleSwitch, fieldLabel, inputBox, textareaBox, setField } from "../ui.js";
import { collectProjects } from "../helpers.js";
import {
  collectAgentFolders,
  renderDropdown,
  buildAgentDropdownSections,
} from "../dropdown.js";

const RULE_SCOPES = [
  { id: "global", label: "Global" },
  { id: "project", label: "Project" },
  { id: "folder", label: "Folder" },
  { id: "agent", label: "Agent" },
];

export function loadRuleIntoEditor(view, rule, isNew = false, opts = {}) {
  const st = view.auto;
  if (!st) return;
  const src = rule || {};
  st.hydrating = true;
  try {
    if (!st.isNew && st.hasLoaded && st.selectedId) {
      st.prevSelectedKind = st.selectedKind;
      st.prevSelectedId = st.selectedId;
    }
    st._loadHydrator?.clear();
    st.loadSeq = (st.loadSeq || 0) + 1;
    st.busy = false;
    st.selectedKind = "rule";
    st.isNew = Boolean(isNew);
    st.hasLoaded = !isNew && Boolean(src.id);
    st.selectedId = isNew ? "" : String(src.id || "");
    if (!isNew && st.selectedId) {
      st.prevSelectedKind = "rule";
      st.prevSelectedId = st.selectedId;
    }
    st.rightTab = "settings";
    st.dirty = Boolean(opts.markDirty);
    st.confirmDelete = false;
    st.confirmDiscard = false;
    st.ruleScopeMenuOpen = false;
    if (st.target) {
      st.target.agentMenuOpen = false;
      st.target.teamMenuOpen = false;
      st.target.projectMenuOpen = false;
    }
    st.revealedSecret = "";
    st.revealedSecretForId = "";
    if (!opts.preserveFeedback) {
      st.error = "";
      st.status = "";
    }

    st.ruleEnabled = src.enabled !== undefined ? Boolean(src.enabled) : true;
    const rawScope = String(src.scope_type || "global").trim().toLowerCase();
    st.ruleScopeType = RULE_SCOPES.some((s) => s.id === rawScope) ? rawScope : "global";

    setField(st, "ruleNameVal", st.ruleNameInput, String(src.name || ""));
    setField(
      st,
      "ruleScopeVal",
      st.ruleScopeValInput,
      st.ruleScopeType === "global" ? "" : String(src.scope_value || ""),
    );
    setField(st, "rulePriorityVal", st.rulePriorityInput, String(src.priority ?? 100));
    setField(st, "ruleBodyVal", st.ruleBodyInput, String(src.body || ""));

    st.lastLoadedDigest = isNew ? "" : JSON.stringify(src);
  } finally {
    st.hydrating = false;
  }
}

export function saveRule(view, cx) {
  if (checking()) return;
  const st = view.auto;
  if (!st || st.busy) return;

  const name = String(st.ruleNameVal || "").trim();
  const body = String(st.ruleBodyVal || "").trim();
  const scopeType = st.ruleScopeType || "global";
  const scopeValue = scopeType === "global" ? "" : String(st.ruleScopeVal || "").trim();
  const priority = Number.parseInt(String(st.rulePriorityVal || "100").trim(), 10);

  if (!name) {
    st.error = "Rule name is required";
    cx.notify();
    return;
  }
  if (!body) {
    st.error = "Standing instructions body is required";
    cx.notify();
    return;
  }
  if (scopeType !== "global" && !scopeValue) {
    st.error = `Scope value is required when scope is '${scopeType}'`;
    cx.notify();
    return;
  }
  if (!Number.isFinite(priority)) {
    st.error = "Priority must be an integer";
    cx.notify();
    return;
  }

  const payload = {
    name,
    enabled: Boolean(st.ruleEnabled),
    scope_type: scopeType,
    scope_value: scopeValue,
    priority,
    body,
  };

  const isCreate = Boolean(st.isNew || !st.selectedId);
  const targetId = String(st.selectedId || "");
  const busyKey = `detail:rule:${isCreate ? "new" : (targetId || "new")}`;
  const myLoadSeq = st.loadSeq || 0;
  runBusyKey(
    cx,
    st,
    busyKey,
    { isActive: () => (st.loadSeq || 0) === myLoadSeq },
    async (_asyncCx, sleepOpts) => {
      const saved = isCreate
        ? await view.client.createContextRule(payload, sleepOpts)
        : await view.client.updateContextRule(targetId, payload, sleepOpts);
      if ((st.loadSeq || 0) !== myLoadSeq) {
        if (typeof view.refreshHubAfterMutation === "function") {
          await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
        } else {
          view.bumpRefresh();
        }
        return;
      }
      loadRuleIntoEditor(view, saved || payload, false, { preserveFeedback: true });
      st.status = `Saved context rule "${saved?.name || name}"`;
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
  );
}

export function renderRuleSettings(t, state, st) {
  const allTerms = terminals() || [];
  const projects = collectProjects(state, allTerms);
  const folders = collectAgentFolders(state.agentProfiles || []);
  const profiles = state.agentProfiles || [];

  let scopeSections = [];
  if (st.ruleScopeType === "project") {
    scopeSections = [
      {
        heading: "Projects",
        items: projects.map((p) => ({
          value: p,
          label: p,
          tooltip: `Scope rule to project ${p}`,
          active: String(st.ruleScopeVal || "").trim() === p,
          onSelect: (evCx) => {
            setField(st, "ruleScopeVal", st.ruleScopeValInput, p);
            st.dirty = true; st.confirmDiscard = false;
            evCx.notify();
          },
        })),
      },
    ];
  } else if (st.ruleScopeType === "folder") {
    scopeSections = [
      {
        heading: "Agent Folders",
        items: folders.map((f) => ({
          value: f,
          label: f,
          tooltip: `Scope rule to agent folder ${f}`,
          active: String(st.ruleScopeVal || "").trim() === f,
          onSelect: (evCx) => {
            setField(st, "ruleScopeVal", st.ruleScopeValInput, f);
            st.dirty = true; st.confirmDiscard = false;
            evCx.notify();
          },
        })),
      },
    ];
  } else if (st.ruleScopeType === "agent") {
    scopeSections = buildAgentDropdownSections(profiles, {
      selectedValue: String(st.ruleScopeVal || "").trim(),
      onSelect: (slug, evCx) => {
        setField(st, "ruleScopeVal", st.ruleScopeValInput, slug);
        st.dirty = true; st.confirmDiscard = false;
        evCx.notify();
      },
    });
  }

  return v_flex()
    .id("auto-rule-settings")
    .flex_1()
    .min_h(0)
    .p(16)
    .gap(12)
    .overflow_y_scrollbar()
    .child(
      h_flex()
        .gap(12)
        .items_end()
        .child(
          v_flex()
            .flex_1()
            .min_w(0)
            .gap(4)
            .child(fieldLabel(t, "RULE NAME", { size: 10 }))
            .child(inputBox(t, "auto-rule-name-input", st.ruleNameInput)),
        )
        .child(
          v_flex()
            .w(110)
            .gap(4)
            .child(fieldLabel(t, "PRIORITY", { size: 10 }))
            .child(inputBox(t, "auto-rule-priority-input", st.rulePriorityInput)),
        )
        .child(
          v_flex()
            .flex_none()
            .gap(4)
            .child(fieldLabel(t, "ENABLED", { size: 10 }))
            .child(
              toggleSwitch(
                t,
                "auto-rule-enabled",
                st.ruleEnabled,
                st.ruleEnabled ? "Enabled" : "Paused",
                (_e, evCx) => {
                  st.ruleEnabled = !st.ruleEnabled;
                  st.dirty = true; st.confirmDiscard = false;
                  evCx.notify();
                },
                { tooltip: st.ruleEnabled ? "Pause this context rule" : "Enable this context rule" },
              ),
            ),
        ),
    )
    .child(
      v_flex()
        .gap(8)
        .p(10)
        .rounded(8)
        .border_1()
        .border_color(t.border)
        .bg(t.surface)
        .child(fieldLabel(t, "SCOPE", { size: 10 }))
        .child(
          h_flex()
            .gap(6)
            .children(
              RULE_SCOPES.map((sc) =>
                pill(
                  t,
                  `auto-rule-scope-${sc.id}`,
                  sc.label,
                  st.ruleScopeType === sc.id,
                  (_e, evCx) => {
                    st.ruleScopeType = sc.id;
                    if (sc.id === "global") {
                      setField(st, "ruleScopeVal", st.ruleScopeValInput, "");
                    }
                    st.ruleScopeMenuOpen = false;
                    st.dirty = true; st.confirmDiscard = false;
                    evCx.notify();
                  },
                  { bgInactive: t.raised, tooltip: `Inject this rule at ${sc.label.toLowerCase()} scope` },
                ),
              ),
            ),
        )
        .when(st.ruleScopeType !== "global", (el) =>
          el.child(
            v_flex()
              .gap(4)
              .child(fieldLabel(t, `${st.ruleScopeType.toUpperCase()} VALUE`, { size: 10 }))
              .child(
                h_flex()
                  .gap(8)
                  .items_center()
                  .child(
                    v_flex()
                      .flex_1()
                      .min_w(0)
                      .child(inputBox(t, "auto-rule-scope-val-input", st.ruleScopeValInput)),
                  )
                  .child(
                    renderDropdown(t, {
                      id: "auto-rule-scope-dropdown",
                      open: Boolean(st.ruleScopeMenuOpen),
                      onOpenChange: (next, evCx) => {
                        st.ruleScopeMenuOpen = Boolean(next);
                        evCx.notify();
                      },
                      triggerLabel: `Pick ${st.ruleScopeType}`,
                      width: 280,
                      tooltip: `Choose a ${st.ruleScopeType} scope target`,
                      emptyText: `No known ${st.ruleScopeType}s yet.`,
                      searchState: st.ruleScopeSearch,
                      sections: scopeSections,
                    }),
                  ),
              ),
          ),
        ),
    )
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "STANDING INSTRUCTIONS", { size: 10 }))
        .child(textareaBox(t, "auto-rule-body-input", st.ruleBodyInput, 6, { minH: 88, rowPad: 16, pad: 7 }))
        .child(
          div()
            .text_size(10.5)
            .text_color(t.dim)
            .child("Injected automatically into matching agents' system prompt on spawn"),
        ),
    );
}
