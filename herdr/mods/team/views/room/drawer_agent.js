// Agent profile / create-profile / link-terminal drawer tab for Room view.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { makeSleepOpts, runHc } from "../../client_transport.js";
import { btn, cancelBtn } from "../ui.js";
import {
  budgetToneColor,
  computeAgentBudget,
  computeEffectivePermissions,
  iconPath,
  sendBudgetSuggestion,
} from "../helpers.js";
import { cancelCurrentAgent, loadAgentIntoEditor, renderAgentEditor } from "../agent_editor.js";
import { collectAgentFolders, renderDropdown, buildAgentDropdownSections } from "../dropdown.js";
import { deriveAgentSlug, detectTerminalHarness, openAgentsStudio, openRoomAgentContextMenu } from "./context.js";

function renderAgentBudgetCard(view, t, state, ctx) {
  if (!ctx) return null;
  const budget = ctx.budget || computeAgentBudget(ctx, { state });
  const tone = budgetToneColor(t, budget.level);
  const hopsText = budget.hasRun
    ? (budget.maxHops && budget.maxHops > 0 ? `${budget.hops}/${budget.maxHops}` : String(budget.hops))
    : "n/a";
  const busy = Boolean(view.drawerBudgetBusy);
  const busyKind = view.drawerBudgetBusyKind || "";
  const targetKey = ctx.canonicalAddress || ctx.address || "";
  const budgetDismissToken = `${budget.level}:${budget.primarySuggestion || ""}`;
  const isSuggestionDismissed = Boolean(
    targetKey && view.budgetDismissedByKey?.[targetKey] === budgetDismissToken,
  );

  const sendAction = (evCx, kind) => {
    if (!view.budgetDismissedByKey) view.budgetDismissedByKey = {};
    const prevDismiss = targetKey ? view.budgetDismissedByKey[targetKey] : undefined;
    const targetName = ctx.displayName || ctx.address || "agent";
    sendBudgetSuggestion(view, evCx, state, ctx, kind, {
      detachOnBgHost: true,
      onStart: () => {
        view.drawerBudgetBusy = true;
        view.drawerBudgetBusyKind = kind;
        view.drawerBudgetError = "";
        view.drawerBudgetStatus = kind === "compact"
          ? `Sent /compact to ${targetName}`
          : `Requested handoff from ${targetName}`;
        if (targetKey) view.budgetDismissedByKey[targetKey] = budgetDismissToken;
      },
      onResult: (res) => {
        if (res.ok) {
          view.drawerBudgetStatus = res.status;
          view.drawerBudgetError = "";
        } else {
          if (targetKey && view.budgetDismissedByKey?.[targetKey] === budgetDismissToken) {
            if (prevDismiss === undefined) delete view.budgetDismissedByKey[targetKey];
            else view.budgetDismissedByKey[targetKey] = prevDismiss;
          }
          view.drawerBudgetError = res.error;
          view.drawerBudgetStatus = "";
        }
      },
      onFinally: () => {
        view.drawerBudgetBusy = false;
        view.drawerBudgetBusyKind = "";
      },
    });
  };

  return v_flex()
    .id("room-drawer-agent-budget")
    .flex_none()
    .px(8)
    .py(6)
    .gap(4)
    .rounded(6)
    .bg(budget.level !== "ok" ? `${tone}12` : t.background)
    .border_1()
    .border_color(budget.level !== "ok" ? `${tone}55` : t.border)
    .tooltip(budget.tooltip)
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .flex_wrap()
        .child(div().text_size(10).font_semibold().text_color(t.dim).child("BUDGET RADAR"))
        .child(
          div()
            .id("room-drawer-budget-turns")
            .px(5)
            .py(1)
            .rounded(4)
            .bg(t.surface)
            .border_1()
            .border_color(t.border)
            .text_size(10)
            .text_color(budget.turnsLevel !== "ok" ? budgetToneColor(t, budget.turnsLevel) : t.foreground)
            .child(`turns: ${budget.turns}`),
        )
        .child(
          div()
            .id("room-drawer-budget-runtime")
            .px(5)
            .py(1)
            .rounded(4)
            .bg(t.surface)
            .border_1()
            .border_color(t.border)
            .text_size(10)
            .text_color(budget.runtimeLevel !== "ok" ? budgetToneColor(t, budget.runtimeLevel) : t.foreground)
            .child(`runtime: ${budget.runtimeFullLabel || "n/a"}`),
        )
        .child(
          div()
            .id("room-drawer-budget-hops")
            .px(5)
            .py(1)
            .rounded(4)
            .bg(t.surface)
            .border_1()
            .border_color(t.border)
            .text_size(10)
            .text_color(budget.hopsLevel !== "ok" ? budgetToneColor(t, budget.hopsLevel) : t.foreground)
            .child(`hops: ${hopsText}`),
        )
        .when(budget.level !== "ok" && !isSuggestionDismissed, (el) =>
          el.child(
            div()
              .id("room-drawer-budget-suggestion")
              .px(5)
              .py(1)
              .rounded(4)
              .bg(`${tone}22`)
              .text_size(10)
              .font_semibold()
              .text_color(tone)
              .child(budget.suggestionLabel),
          ),
        ),
    )
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .flex_wrap()
        .child(
          div()
            .flex_1()
            .min_w(0)
            .truncate()
            .text_size(10)
            .text_color(t.dim)
            .child(
              budget.usageAvailable
                ? `tokens: ${budget.tokens ?? "n/a"} | ctx: ${budget.contextPct ?? "n/a"}%`
                : "tokens / ctx % / cost: pending per-harness usage parsers",
            ),
        )
        .when(budget.level !== "ok", (el) =>
          el
            .child(
              btn(
                t,
                "room-drawer-budget-compact",
                busy && busyKind === "compact" ? "Sending /compact..." : "Send /compact",
                {
                  primary: budget.primarySuggestion === "compact",
                  disabled: busy || !state.hubOnline,
                  loading: busy && busyKind === "compact",
                  px: 6,
                  py: 2,
                  textSize: 10,
                  tooltip: "Queue /compact via team send to compress context for this agent",
                  onClick: (_e, evCx) => sendAction(evCx, "compact"),
                },
              ),
            )
            .child(
              btn(
                t,
                "room-drawer-budget-handoff",
                busy && busyKind === "handoff" ? "Requesting..." : "Request handoff",
                {
                  primary: budget.primarySuggestion === "handoff",
                  disabled: busy || !state.hubOnline,
                  loading: busy && busyKind === "handoff",
                  px: 6,
                  py: 2,
                  textSize: 10,
                  tooltip: "Send a handoff request asking this agent to save state and wrap up cleanly",
                  onClick: (_e, evCx) => sendAction(evCx, "handoff"),
                },
              ),
            ),
        ),
    )
    .when(Boolean(view.drawerBudgetError || view.drawerBudgetStatus), (el) =>
      el.child(
        div()
          .text_size(10)
          .text_color(view.drawerBudgetError ? t.blocked : t.done)
          .child(view.drawerBudgetError || view.drawerBudgetStatus),
      ),
    );
}

function renderAgentPermissionsCard(t, state, ctx, linkedProfile) {
  if (!ctx) return null;
  const perms = computeEffectivePermissions(ctx, linkedProfile, { config: state?.config });
  const isUnknown = perms.source === "unknown";
  const modeTone = perms.unsupportedNoCommand
    ? t.blocked
    : (isUnknown ? t.working : (perms.readOnly ? t.done : (perms.enforced ? t.accent : t.muted)));
  const flagsText = isUnknown
    ? "unknown (hub has no permission data)"
    : (perms.flags.length > 0 ? perms.flags.join(" ") : "default harness flags");
  const bypassText = perms.bypassLabel || (perms.bypass === null ? "bypass: ?" : (perms.bypass ? "bypass: on" : "bypass: off"));

  return v_flex()
    .id("room-drawer-agent-permissions")
    .flex_none()
    .px(8)
    .py(6)
    .gap(4)
    .rounded(6)
    .bg(t.background)
    .border_1()
    .border_color(perms.readOnly ? `${t.done}55` : (isUnknown ? `${t.working}55` : t.border))
    .tooltip(perms.tooltip)
    .child(
      h_flex()
        .gap(5)
        .items_center()
        .flex_wrap()
        .child(div().text_size(10).font_semibold().text_color(t.dim).child("EFFECTIVE PERMISSIONS"))
        .child(
          div()
            .id("room-drawer-perms-mode")
            .px(5)
            .py(1)
            .rounded(4)
            .bg(`${modeTone}22`)
            .text_size(10)
            .font_semibold()
            .text_color(modeTone)
            .child(perms.modeLabel),
        )
        .children(
          perms.groupLabels.map((lbl, idx) =>
            div()
              .id(`room-drawer-perms-grp-${idx}`)
              .px(5)
              .py(1)
              .rounded(4)
              .bg(t.surface)
              .border_1()
              .border_color(t.border)
              .text_size(10)
              .text_color(t.foreground)
              .child(lbl),
          ),
        ),
    )
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .flex_wrap()
        .child(
          div()
            .id("room-drawer-perms-flags")
            .flex_1()
            .min_w(0)
            .truncate()
            .text_size(10)
            .text_color(t.muted)
            .child(`flags: ${flagsText}`),
        )
        .child(
          div()
            .id("room-drawer-perms-bypass")
            .flex_none()
            .text_size(10)
            .text_color(perms.bypass !== false ? t.working : t.dim)
            .child(bypassText),
        )
        .when(Boolean(perms.worktreeMode), (el) =>
          el.child(
            div()
              .id("room-drawer-perms-worktree")
              .flex_none()
              .text_size(10)
              .text_color(t.dim)
              .child(perms.worktreeMode),
          ),
        ),
    );
}

function renderEmptyAgentPane(t) {
  return v_flex()
    .id("room-drawer-agent-empty")
    .flex_1()
    .min_h(0)
    .p(16)
    .gap(10)
    .child(div().text_size(12.5).font_semibold().child("No agent terminal focused"))
    .child(
      div()
        .text_size(12)
        .text_color(t.muted)
        .child("Select or focus a terminal in the sidebar or room to inspect or link its agent profile."),
    )
    .child(
      h_flex().pt(6).child(
        btn(t, "room-drawer-agent-open-studio", "Open Agents Studio", {
          h: 28,
          px: 10,
          rounded: 7,
          tooltip: "Open Agents & Teams Studio to manage profiles",
          onClick: () => openAgentsStudio(),
        }),
      ),
    );
}

function renderLinkedAgentPane(view, cx, t, state, ctx, profiles, linkedProfile, linkedSlug, isHydratingLinked) {
  return v_flex()
    .id("room-drawer-agent-pane")
    .flex_1()
    .min_h(0)
    .p(10)
    .gap(8)
    .child(
      h_flex()
        .id("room-drawer-agent-linked-banner")
        .flex_none()
        .px(8)
        .py(6)
        .gap(6)
        .items_center()
        .rounded(6)
        .bg(t.surface)
        .border_1()
        .border_color(t.border)
        .tooltip("Right-click for agent actions")
        .on_mouse_down("right", (_e, evCx) => openRoomAgentContextMenu(view, ctx, state, evCx))
        .child(div().flex_none().text_size(12).font_semibold().text_color(t.foreground).child(linkedProfile.display_name || linkedSlug))
        .child(
          h_flex()
            .flex_none()
            .px(6)
            .h(18)
            .gap(4)
            .items_center()
            .rounded(4)
            .bg(t.raised)
            .border_1()
            .border_color(t.border)
            .text_size(10)
            .text_color(t.muted)
            .child(svg(iconPath("server")).size(9).flex_none())
            .child(ctx.machine),
        )
        .when(Boolean(ctx.project), (inner) =>
          inner.child(
            div()
              .id("room-drawer-agent-project-chip")
              .flex_none()
              .px(6)
              .py(1)
              .rounded(4)
              .bg(t.done + "20")
              .text_size(10)
              .font_medium()
              .text_color(t.done)
              .child(ctx.project),
          ),
        )
        .child(div().flex_1().min_w(0).truncate().text_size(10.5).text_color(t.dim).child(ctx.address))
        .when(isHydratingLinked, (inner) =>
          inner.child(div().id("room-drawer-agent-loading-chip").flex_none().text_size(10).text_color(t.dim).child("Loading...")),
        ),
    )
    .child(renderAgentBudgetCard(view, t, state, ctx))
    .child(renderAgentPermissionsCard(t, state, ctx, linkedProfile))
    .when(isHydratingLinked, (inner) =>
      inner.child(
        h_flex()
          .id("room-drawer-agent-loading")
          .flex_1()
          .min_h(0)
          .p(12)
          .items_center()
          .justify_center()
          .text_size(11.5)
          .text_color(t.dim)
          .child("Loading..."),
      ),
    )
    .when(!isHydratingLinked, (inner) =>
      inner.child(
        renderAgentEditor(view, cx, t, state, {
          compact: true,
          autoSave: true,
          project: ctx.project || "",
          existingFolders: collectAgentFolders(profiles),
        }),
      ),
    );
}

function renderCreatingAgentPane(view, cx, t, state, ctx, profiles, ed, currentTermAddr, termTitle) {
  return v_flex()
    .id("room-drawer-agent-creating-pane")
    .flex_1()
    .min_h(0)
    .p(10)
    .gap(8)
    .child(
      h_flex()
        .id("room-drawer-agent-creating-banner")
        .flex_none()
        .px(8)
        .py(6)
        .gap(8)
        .items_center()
        .rounded(6)
        .bg(t.surface)
        .border_1()
        .border_color(t.border)
        .child(div().flex_1().min_w(0).truncate().text_size(11.5).font_semibold().text_color(t.foreground).child(`New profile for ${termTitle} (${ctx.address})`))
        .child(
          cancelBtn(t, "room-drawer-agent-cancel-create", {
            confirmDiscard: Boolean(ed?.confirmDiscard),
            disabled: Boolean(ed?.busy || ed?.converting),
            px: 8,
            py: 3,
            h: null,
            textSize: 11,
            tooltip: ed?.confirmDiscard
              ? "Click again to discard unsaved agent profile"
              : "Cancel creating agent profile",
            onClick: (_e, evCx) => cancelCurrentAgent(view, evCx, state, { ed, restorePrevious: false }),
          }),
        ),
    )
    .child(
      renderAgentEditor(view, cx, t, state, {
        compact: true,
        hideFooterCancel: true,
        project: ctx.project || "",
        existingFolders: collectAgentFolders(profiles),
        onSaved: async (saved, sleepOpts) => {
          if (!ed) return;
          ed.creatingForTerminal = "";
          ed.drawerLinkError = "";
          if (currentTermAddr && saved?.slug) {
            try {
              const res = await runHc(["label", currentTermAddr, `team.agent=${saved.slug}`], sleepOpts);
              if (res && typeof res.code === "number" && res.code !== 0) {
                ed.drawerLinkError = res.stderr || res.stdout || `Failed to label terminal (${res.code})`;
              }
            } catch (err) {
              ed.drawerLinkError = String(err?.message || err);
            }
          }
        },
      }),
    );
}

function renderUnlinkedIdentityCard(view, t, state, ctx, termTitle, detectedHarness) {
  return v_flex()
    .id("room-drawer-agent-identity-card")
    .p(10)
    .gap(6)
    .rounded(7)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .tooltip("Right-click for agent actions")
    .on_mouse_down("right", (_e, evCx) => openRoomAgentContextMenu(view, ctx, state, evCx))
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(div().flex_1().min_w(0).truncate().text_size(12.5).font_semibold().text_color(t.foreground).child(termTitle))
        .child(
          h_flex()
            .flex_none()
            .px(6)
            .h(18)
            .gap(4)
            .items_center()
            .rounded(4)
            .bg(t.raised)
            .border_1()
            .border_color(t.border)
            .text_size(10)
            .text_color(t.muted)
            .child(svg(iconPath("server")).size(9).flex_none())
            .child(ctx.machine),
        )
        .child(
          div()
            .flex_none()
            .px(6)
            .py(2)
            .rounded(4)
            .bg(t.accent + "22")
            .text_size(10)
            .font_semibold()
            .text_color(t.accent)
            .child(detectedHarness),
        ),
    )
    .child(div().min_w(0).truncate().text_size(11).text_color(t.muted).child(ctx.address))
    .when(Boolean(ctx.cwd), (inner) =>
      inner.child(div().min_w(0).truncate().text_size(10.5).text_color(t.dim).child(ctx.cwd)),
    );
}

function renderUnlinkedAgentPane(view, cx, t, state, ctx, profiles, ed, currentTermAddr, linkedSlug) {
  const termTitle = ctx.title || ctx.displayName || ctx.address;
  const detectedHarness = detectTerminalHarness(ctx);

  return v_flex()
    .id("room-drawer-agent-unlinked-pane")
    .flex_1()
    .min_h(0)
    .child(
      v_flex()
        .id("room-drawer-agent-unlinked-scroll")
        .flex_1()
        .min_h(0)
        .p(12)
        .gap(12)
        .overflow_y_scrollbar()
        .child(renderUnlinkedIdentityCard(view, t, state, ctx, termTitle, detectedHarness))
        .child(renderAgentBudgetCard(view, t, state, ctx))
        .child(renderAgentPermissionsCard(t, state, ctx, null))
        .child(
          div()
            .text_size(12)
            .text_color(t.muted)
            .child(
              linkedSlug
                ? `Profile '${linkedSlug}' was not found in agents/.`
                : "This terminal is not linked to a saved agent profile yet.",
            ),
        )
        .when(Boolean(ed?.drawerLinkError), (inner) =>
          inner.child(
            h_flex()
              .id("room-drawer-agent-link-error")
              .px(8)
              .py(6)
              .gap(6)
              .items_center()
              .rounded(6)
              .bg(t.blocked + "18")
              .border_1()
              .border_color(t.blocked + "50")
              .child(svg(iconPath("alert")).size(12).flex_none().text_color(t.blocked))
              .child(div().flex_1().min_w(0).text_size(11).text_color(t.blocked).child(ed.drawerLinkError)),
          ),
        )
        .child(
          btn(t, "room-drawer-agent-create-btn", "Create profile for this agent", {
            primary: true,
            disabled: !state.hubOnline,
            h: 28,
            px: 10,
            rounded: 7,
            tooltip: "Create a new saved agent profile prefilled from this terminal",
            onClick: (_e, evCx) => {
              const slug = deriveAgentSlug(linkedSlug || termTitle || ctx.address);
              const harness = detectedHarness;
              const model = harness === "codex"
                ? "gpt-5.3-codex"
                : (harness === "agy" ? "gemini-4-neon-high" : "sonnet");
              const defaultMachine = ctx.machine === "local" ? null : ctx.machine;
              loadAgentIntoEditor(
                view,
                {
                  slug,
                  display_name: termTitle || slug,
                  harness,
                  model,
                  role: "Worker",
                  default_machine: defaultMachine,
                },
                true,
              );
              if (ed) {
                ed.creatingForTerminal = currentTermAddr;
                ed.drawerLinkError = "";
              }
              evCx.notify();
            },
          }),
        )
        .child(
          v_flex()
            .gap(6)
            .pt(4)
            .child(div().text_size(10.5).font_semibold().text_color(t.dim).child("LINK EXISTING PROFILE TO THIS TERMINAL"))
            .when(profiles.length === 0, (inner) =>
              inner.child(div().text_size(11.5).text_color(t.dim).child("No saved agent profiles yet.")),
            )
            .when(profiles.length > 0, (inner) =>
              inner.child(
                renderDropdown(t, {
                  id: "room-drawer-link-dropdown",
                  open: Boolean(view.linkProfileMenuOpen),
                  onOpenChange: (next, evCx) => {
                    view.linkProfileMenuOpen = Boolean(next);
                    evCx.notify();
                  },
                  triggerLabel: "Link to existing profile...",
                  triggerWidth: "full",
                  disabled: Boolean(ed?.busy),
                  width: 280,
                  tooltip: "Choose an existing agent profile to link to this terminal",
                  searchState: view.linkProfileSearch,
                  sections: buildAgentDropdownSections(profiles, {
                    onSelect: (slug, evCx) => {
                      const p = profiles.find((x) => x.slug === slug);
                      if (!p || !currentTermAddr || !ed || ed.busy) return;
                      ed.busy = true;
                      ed.drawerLinkError = "";
                      evCx.notify();
                      evCx.spawn(async (asyncCx) => {
                        try {
                          const res = await runHc(
                            ["label", currentTermAddr, `team.agent=${p.slug}`],
                            makeSleepOpts(asyncCx),
                          );
                          if (res && typeof res.code === "number" && res.code !== 0) {
                            ed.drawerLinkError = res.stderr || res.stdout || `Failed to label terminal (${res.code})`;
                            return;
                          }
                          ed.drawerLinkError = "";
                          ed.creatingForTerminal = "";
                          loadAgentIntoEditor(view, p, false);
                          if (typeof view.refreshHubAfterMutation === "function") {
                            await view.refreshHubAfterMutation().catch(() => null);
                          } else {
                            view.bumpRefresh();
                          }
                        } catch (err) {
                          ed.drawerLinkError = String(err?.message || err);
                        } finally {
                          ed.busy = false;
                          asyncCx.notify();
                        }
                      });
                    },
                  }),
                }),
              ),
            ),
        ),
    )
    .child(
      h_flex()
        .id("room-drawer-agent-unlinked-footer")
        .flex_none()
        .p(12)
        .border_t(1)
        .border_color(t.border)
        .child(
          btn(t, "room-drawer-agent-open-studio", "Open Agents Studio", {
            h: 28,
            px: 10,
            rounded: 7,
            tooltip: "Open Agents & Teams Studio to manage profiles",
            onClick: () => openAgentsStudio(),
          }),
        ),
    );
}

export function renderAgentDrawerTab(view, cx, t, state, ctx, {
  ed,
  profiles,
  currentTermAddr,
  linkedSlug,
  linkedProfile,
  isCreating,
  isHydratingLinked,
}) {
  if (!ctx) return renderEmptyAgentPane(t);
  if (linkedProfile) {
    return renderLinkedAgentPane(view, cx, t, state, ctx, profiles, linkedProfile, linkedSlug, isHydratingLinked);
  }
  if (isCreating) {
    const termTitle = ctx.title || ctx.displayName || ctx.address;
    return renderCreatingAgentPane(view, cx, t, state, ctx, profiles, ed, currentTermAddr, termTitle);
  }
  return renderUnlinkedAgentPane(view, cx, t, state, ctx, profiles, ed, currentTermAddr, linkedSlug);
}
