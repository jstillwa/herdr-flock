// Room view coordinator: shared helpers re-export and Room Drawer dispatcher.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { machines, run, shared, setShared } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import {
  iconPath,
  isShepherdTerminal,
  resolveAgentShellTarget,
  truncateText,
} from "../helpers.js";
import { spawnAgentShellAndJump } from "../shells/actions.js";
import { scheduleAgentLoad, hasPendingAutoSave } from "../agent_editor.js";
import { getRoomContext } from "./context.js";
import { renderRoomHeader } from "./header.js";
import { submitRoomComposer, renderRoomComposer } from "./composer.js";
import { renderShepherdDrawerPane } from "./drawer_shepherd.js";
import { renderAgentDrawerTab } from "./drawer_agent.js";
import { renderBeadDrawerTab } from "./drawer_bead.js";
import { renderOverviewDrawerTab } from "./drawer_summary.js";
import { getAgentSummaryState, refreshAgentSummary } from "../overview/state.js";

export {
  renderRoomHeader,
  renderRoomComposer,
  submitRoomComposer,
};

function renderRoomDrawerHeader(view, t, state, ctx, { isShepherd, drawerTab, beadId, runRec }) {
  const tabBtn = (id, tabKey, label, tip) => {
    const active = drawerTab === tabKey;
    return div()
      .id(id)
      .px(7)
      .py(3)
      .rounded(5)
      .text_size(11)
      .font_medium()
      .tooltip(tip)
      .cursor_pointer()
      .when(active, (el) => el.bg(t.selected).text_color(t.foreground))
      .when(!active, (el) => el.text_color(t.muted).hover((s) => s.text_color(t.foreground)))
      .on_click(() => setShared(SHARED_KEYS.DRAWER_TAB, tabKey))
      .child(label);
  };

  const shellTarget = isShepherd
    ? { ok: false, reason: "Shepherd assistant selected" }
    : resolveAgentShellTarget(ctx, state, machines());
  const shellTooltip = shellTarget.ok
    ? (shellTarget.isLocal
      ? `Open shell space in ${shellTarget.folder} and switch to Shells room`
      : `Open shell space on ${shellTarget.displayMachine} in ${shellTarget.folder} and switch to Shells room`)
    : `Cannot open shell: ${shellTarget.reason}`;
  const overviewSummaryBusy = !isShepherd && drawerTab === "overview" && ctx
    ? getAgentSummaryState(view, ctx, state).busy
    : false;

  return h_flex()
    .id("room-drawer-header")
    .flex_none()
    .h(40)
    .px(10)
    .gap(4)
    .items_center()
    .border_b(1)
    .border_color(t.border)
    .when(isShepherd, (el) =>
      el
        .child(svg(iconPath("teams")).size(14).flex_none().text_color(t.accent))
        .child(div().text_size(12.5).font_semibold().child("Shepherd Assistant")),
    )
    .when(!isShepherd, (el) =>
      el.child(
        h_flex()
          .id("room-drawer-tabs")
          .p(2)
          .gap(2)
          .rounded(7)
          .bg(t.background)
          .border_1()
          .border_color(t.border)
          .child(tabBtn("room-drawer-tab-bead", "bead", "Bead", "View linked bead and git diff"))
          .child(tabBtn("room-drawer-tab-overview", "overview", "Overview", "View live Overview summary and session journal"))
          .child(tabBtn("room-drawer-tab-agent", "agent", "Agent", "Inspect or link agent profile")),
      ),
    )
    .child(div().flex_1())
    .child(
      div()
        .id("room-drawer-open-shell")
        .size(24)
        .flex()
        .items_center()
        .justify_center()
        .rounded(5)
        .tooltip(shellTooltip)
        .when(!shellTarget.ok, (el) => el.opacity(0.45))
        .when(shellTarget.ok, (el) =>
          el
            .cursor_pointer()
            .hover((s) => s.bg(t.hover).text_color(t.foreground))
            .on_click((_e, evCx) => {
              spawnAgentShellAndJump(ctx, state, view, evCx);
              evCx?.notify?.();
            }),
        )
        .child(
          svg(iconPath("room"))
            .size(12)
            .text_color(shellTarget.ok ? t.muted : t.dim),
        ),
    )
    .when(!isShepherd && drawerTab === "bead" && Boolean(runRec), (el) =>
      el.child(
        div()
          .id("room-drawer-refresh-diff")
          .size(24)
          .flex()
          .items_center()
          .justify_center()
          .rounded(5)
          .text_color(t.muted)
          .cursor_pointer()
          .hover((s) => s.bg(t.hover).text_color(t.foreground))
          .tooltip("Refresh bead detail and git diff")
          .on_click((_e, evCx) => view.refreshDrawerData(evCx, beadId, runRec, true))
          .child(
            view.drawerLoading
              ? svg(iconPath("spinner")).size(12).text_color(t.working).spin(900)
              : svg(iconPath("refresh")).size(12).text_color(t.muted),
          ),
      ),
    )
    .when(!isShepherd && drawerTab === "overview" && Boolean(ctx), (el) =>
      el.child(
        div()
          .id("room-drawer-refresh-overview")
          .size(24)
          .flex()
          .items_center()
          .justify_center()
          .rounded(5)
          .text_color(t.muted)
          .cursor_pointer()
          .hover((s) => s.bg(t.hover).text_color(t.foreground))
          .tooltip("Refresh Overview summary and session journal for this agent")
          .on_click((_e, evCx) => refreshAgentSummary(view, evCx, ctx.address || ctx.canonicalAddress, { force: false }))
          .child(
            overviewSummaryBusy
              ? svg(iconPath("spinner")).size(12).text_color(t.working).spin(900)
              : svg(iconPath("refresh")).size(12).text_color(t.muted),
          ),
      ),
    )
    .child(
      div()
        .id("room-drawer-close")
        .size(24)
        .flex()
        .items_center()
        .justify_center()
        .rounded(5)
        .text_color(t.muted)
        .tooltip("Close room drawer")
        .cursor_pointer()
        .hover((s) => s.bg(t.hover).text_color(t.foreground))
        .on_click(() => run("layout.hide", { id: "room-drawer" }))
        .child(svg(iconPath("close")).size(12).text_color(t.muted)),
    );
}

export function renderRoomDrawer(view, cx, t, state) {
  const ctx = getRoomContext(state, view);
  const isShepherd = Boolean(ctx && isShepherdTerminal(ctx));
  const beadId = ctx?.beadId || "";
  const runRec = ctx?.run || null;
  const rawTab = shared(SHARED_KEYS.DRAWER_TAB);
  const drawerTab = rawTab === "agent" ? "agent" : (rawTab === "overview" ? "overview" : "bead");
  const currentTermAddr = ctx?.address || "";

  if (!isShepherd) {
    view.syncRoomDrawerTarget(cx, beadId, runRec, currentTermAddr);
  }

  const ed = view.agentEd;
  const profiles = state.agentProfiles || [];
  if (ed && currentTermAddr !== ed.lastTerminalAddr) {
    ed.lastTerminalAddr = currentTermAddr;
    ed.creatingForTerminal = "";
    ed.drawerLinkError = "";
    ed._loadHydrator?.clear();
  }

  const linkedSlug = ctx?.labels?.["team.agent"] || ctx?.run?.agent || "";
  const linkedProfile = linkedSlug ? (profiles.find((p) => p.slug === linkedSlug) || null) : null;
  const isCreating = Boolean(ctx && !linkedProfile && ed && ed.creatingForTerminal === currentTermAddr);

  if (drawerTab === "agent" && !isShepherd && ed && linkedProfile) {
    const sameSlug = !ed.isNew && ed.hasLoadedProfile && ed.slug === linkedProfile.slug;
    const dirty = ed.formDirty || ed.rawDirty || ed.memoryDirty || hasPendingAutoSave(ed);
    const mdChanged = Boolean(
      linkedProfile.markdown &&
      ed.originalMarkdown &&
      linkedProfile.markdown.replace(/\r\n/g, "\n") !== ed.originalMarkdown,
    );
    const hashChanged = Boolean(
      linkedProfile.content_hash &&
      ed.originalContentHash &&
      String(linkedProfile.content_hash) !== ed.originalContentHash,
    );
    if (!sameSlug || (!dirty && (mdChanged || hashChanged))) {
      scheduleAgentLoad(view, cx, linkedProfile, false, { preserveFeedback: sameSlug });
    }
  }

  const isHydratingLinked = Boolean(
    ed &&
    linkedProfile &&
    ed._loadHydrator?.isPending() &&
    (!ed.hasLoadedProfile || ed.isNew || ed.slug !== linkedProfile.slug),
  );

  return v_flex()
    .id("team-room-drawer")
    .size_full()
    .min_h(0)
    .bg(t.chrome)
    .border_l(1)
    .border_color(t.border)
    .text_color(t.foreground)
    .text_size(12)
    .child(renderRoomDrawerHeader(view, t, state, ctx, { isShepherd, drawerTab, beadId, runRec }))
    .when(!isShepherd && runRec?.stall_reason === "provider_error" && runRec?.status === "running", (el) =>
      el.child(
        v_flex()
          .id("room-drawer-stall-banner")
          .flex_none()
          .mx(10)
          .mt(8)
          .p(7)
          .gap(3)
          .rounded(6)
          .bg(t.blocked + "18")
          .border_1()
          .border_color(t.blocked + "55")
          .child(
            div()
              .id("room-drawer-stall-badge")
              .text_size(10.5)
              .font_semibold()
              .text_color(t.blocked)
              .child("Stalled: model API errors"),
          )
          .when(Boolean(runRec.stall_detail), (inner) =>
            inner.child(
              div()
                .id("room-drawer-stall-detail")
                .text_size(10.5)
                .text_color(t.muted)
                .child(truncateText(runRec.stall_detail, 140)),
            ),
          ),
      ),
    )
    .when(isShepherd, (el) => el.child(renderShepherdDrawerPane(view, t, state, ctx)))
    .when(!isShepherd && drawerTab === "agent", (el) =>
      el.child(
        renderAgentDrawerTab(view, cx, t, state, ctx, {
          ed,
          profiles,
          currentTermAddr,
          linkedSlug,
          linkedProfile,
          isCreating,
          isHydratingLinked,
        }),
      ),
    )
    .when(!isShepherd && drawerTab === "overview", (el) =>
      el.child(renderOverviewDrawerTab(view, cx, t, state, ctx)),
    )
    .when(!isShepherd && drawerTab === "bead", (el) =>
      el.child(renderBeadDrawerTab(view, t, state, ctx, beadId, runRec)),
    );
}
