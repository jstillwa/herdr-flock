// Bead detail, git diff summary, comments, and actions drawer tab for Room view.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { machines, openOverlay, setShared } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { btn, isBusyKey, projectOptimisticEntity, projectOptimisticState, renderMarkdownBox, toggleExpandedKey } from "../ui.js";
import { beadMatchesColumn } from "../../client_optimistic.js";
import { renderBeadThreadSection } from "../timeline/thread.js";
import { openTimelineForBead } from "../timeline/index.js";
import { indexLatestHandoffsByBead, isVerificationPassing } from "../helpers/beads.js";
import { isMachineOffline, formatPriority, hasNeedsYouLabel, getIdentityContext, isCanonicalMachine, indexAssignmentsByBead, openReviewCockpit, computeEffectivePermissions } from "../helpers.js";

function renderEmptyBeadPane(view, t, state, ctx) {
  return v_flex()
    .id("room-drawer-empty")
    .flex_1()
    .min_h(0)
    .p(12)
    .gap(10)
    .overflow_y_scrollbar()
    .child(div().text_size(12.5).font_semibold().child("No linked bead"))
    .child(
      div()
        .text_size(12)
        .text_color(t.muted)
        .child("The focused terminal was not spawned for a bead. Spawn a worker on a bead, load a saved team preset, or view this session's Overview & Journal."),
    )
    .child(
      h_flex()
        .pt(6)
        .gap(8)
        .flex_wrap()
        .when(Boolean(ctx), (el) =>
          el.child(
            btn(t, "room-drawer-open-overview-btn", "Open Overview & Journal", {
              h: 28,
              px: 10,
              rounded: 7,
              tooltip: "Open Overview drawer tab to view live summary and session journal",
              onClick: (_e, evCx) => {
                setShared(SHARED_KEYS.DRAWER_TAB, "overview");
                evCx?.notify?.();
              },
            }),
          ),
        )
        .child(
          btn(t, "room-drawer-spawn-btn", "Spawn agent", {
            primary: true,
            disabled: !state.hubOnline,
            h: 28,
            px: 10,
            rounded: 7,
            tooltip: "Open Spawn Agent dialog to launch a worker",
            onClick: () =>
              openOverlay({
                mod: "team",
                kind: "dialog",
                width: 580,
                height: 740,
                props: { role: "overlay", overlayKind: "spawn-agent" },
              }),
          }),
        )
        .child(
          btn(t, "room-drawer-team-btn", "Load team", {
            disabled: !state.hubOnline,
            h: 28,
            px: 10,
            rounded: 7,
            tooltip: "Open Load Team Preset dialog to launch a team in Team, Lead, or Fanout mode",
            onClick: () =>
              openOverlay({
                mod: "team",
                kind: "dialog",
                width: 660,
                height: 740,
                props: { role: "overlay", overlayKind: "load-team" },
              }),
          }),
        ),
    );
}

function renderBeadDrawerHeader(t, detail, beadId, stateLabel, ownerLabel, assignment, perms) {
  return v_flex()
    .gap(6)
    .child(div().text_size(13.5).font_semibold().text_color(t.foreground).child(detail?.title || beadId))
    .child(
      h_flex()
        .flex_wrap()
        .gap(5)
        .items_center()
        .when(Boolean(detail?.title && detail.title !== beadId), (inner) =>
          inner.child(
            div()
              .id("room-drawer-bead-id")
              .px(6)
              .py(2)
              .rounded(4)
              .bg(t.accent + "20")
              .text_size(10.5)
              .font_semibold()
              .text_color(t.accent)
              .child(beadId),
          ),
        )
        .child(
          div()
            .id("room-drawer-bead-state")
            .px(6)
            .py(2)
            .rounded(4)
            .bg(t.raised)
            .border_1()
            .border_color(t.border)
            .text_size(10.5)
            .text_color(t.foreground)
            .child(stateLabel),
        )
        .when(Boolean(ownerLabel), (inner) =>
          inner.child(
            div()
              .id("room-drawer-bead-owner")
              .px(6)
              .py(2)
              .rounded(4)
              .bg(t.accent + "20")
              .text_size(10.5)
              .font_semibold()
              .text_color(t.accent)
              .child(`owner: ${ownerLabel}`),
          ),
        )
        .when(
          Boolean(assignment?.escalation_stage && assignment.escalation_stage !== "none" && assignment.lease_status === "active"),
          (inner) =>
            inner.child(
              div()
                .id("room-drawer-bead-breaker")
                .px(6)
                .py(2)
                .rounded(4)
                .bg(t.blocked + "20")
                .text_size(10.5)
                .font_semibold()
                .text_color(t.blocked)
                .tooltip(`Lease breaker escalation (${assignment.breaker_reason || "breaker"})`)
                .child(`breaker: ${assignment.escalation_stage}`),
            ),
        )
        .when(Boolean(perms.restricted || perms.source === "unknown"), (inner) => {
          const permTone = perms.source === "unknown"
            ? t.working
            : (perms.readOnly ? t.done : (perms.enforced ? t.accent : t.muted));
          return inner.child(
            div()
              .id("room-drawer-bead-permissions")
              .px(6)
              .py(2)
              .rounded(4)
              .bg(permTone + "20")
              .text_size(10.5)
              .font_semibold()
              .text_color(permTone)
              .tooltip(perms.tooltip)
              .child(`perms: ${perms.modeLabel}`),
          );
        })
        .child(
          div()
            .px(6)
            .py(2)
            .rounded(4)
            .bg(t.accent + "20")
            .text_size(10.5)
            .font_semibold()
            .text_color(t.accent)
            .child(formatPriority(detail?.priority)),
        )
        .children(
          (detail?.labels || []).map((lbl) => {
            const isAlert = hasNeedsYouLabel([lbl]);
            return div()
              .px(6)
              .py(2)
              .rounded(4)
              .bg(isAlert ? t.blocked + "22" : t.surface)
              .border_1()
              .border_color(t.border)
              .text_size(10.5)
              .text_color(isAlert ? t.blocked : t.muted)
              .child(lbl);
          }),
        ),
    );
}

function renderBeadDrawerDescription(view, t, beadId, detail) {
  return v_flex()
    .gap(4)
    .child(div().text_size(10.5).font_semibold().text_color(t.dim).child("DESCRIPTION"))
    .child(
      div()
        .p(8)
        .rounded(6)
        .bg(t.background)
        .border_1()
        .border_color(t.border)
        .child(
          renderMarkdownBox(t, {
            id: `room-drawer-desc-md-${beadId}`,
            text: detail?.description || "",
            emptyText: "No description provided.",
            expanded: view.drawerExpandedKeys?.has(`desc:${beadId}`),
            maxChars: 360,
            maxLines: 8,
            textSize: 11.5,
            textColor: t.foreground,
            onToggle: (evCx) => {
              if (!(view.drawerExpandedKeys instanceof Set)) view.drawerExpandedKeys = new Set();
              toggleExpandedKey(view.drawerExpandedKeys, `desc:${beadId}`, evCx);
            },
          }),
        ),
    );
}

function renderBeadDrawerGitDiff(view, t, runRec, diff) {
  return v_flex()
    .gap(5)
    .child(
      h_flex()
        .justify_between()
        .items_center()
        .child(div().text_size(10.5).font_semibold().text_color(t.dim).child("GIT DIFF SUMMARY"))
        .child(
          div()
            .text_size(10.5)
            .text_color(t.muted)
            .child(
              diff
                ? `${diff.commitCount} commit(s)${diff.dirty ? " + dirty" : ""}`
                : (view.drawerLoading ? "Loading..." : ""),
            ),
        ),
    )
    .child(
      v_flex()
        .p(8)
        .gap(5)
        .rounded(6)
        .bg(t.background)
        .border_1()
        .border_color(t.border)
        .text_size(11)
        .child(
          div()
            .text_color(t.muted)
            .child(`base: ${runRec.base_branch || "HEAD"} @ ${(runRec.base_commit || "").slice(0, 8) || "unknown"}`),
        )
        .child(div().text_color(t.dim).truncate().child(runRec.worktree || "no worktree"))
        .when(Boolean(diff?.error), (d) => d.child(div().text_color(t.blocked).child(diff.error)))
        .when(Boolean(diff?.statusPorcelain), (d) =>
          d.child(
            v_flex()
              .gap(2)
              .pt(4)
              .child(div().text_size(10).font_semibold().text_color(t.dim).child("WORKING TREE"))
              .child(div().text_size(10.5).text_color(t.foreground).child(diff.statusPorcelain)),
          ),
        )
        .when(Boolean(diff?.diffStat), (d) =>
          d.child(
            v_flex()
              .gap(2)
              .pt(4)
              .child(div().text_size(10).font_semibold().text_color(t.dim).child("COMMITTED DIFF STAT"))
              .child(div().text_size(10.5).text_color(t.foreground).child(diff.diffStat)),
          ),
        )
        .when(Boolean(diff && !diff.error && !diff.statusPorcelain && !diff.diffStat), (d) =>
          d.child(div().text_color(t.dim).child("Clean working tree, no commits ahead of base.")),
        ),
    );
}

function renderBeadDrawerHandoff(t, latestHandoff) {
  const ver = latestHandoff.verification || {};
  const verPassed = isVerificationPassing(latestHandoff);
  const hasVerCmd = Boolean(typeof ver.cmd === "string" && ver.cmd.trim());
  const files = Array.isArray(latestHandoff.files) ? latestHandoff.files : [];
  const artifacts = Array.isArray(latestHandoff.artifacts) ? latestHandoff.artifacts : [];
  return v_flex()
    .id("room-drawer-handoff")
    .gap(5)
    .child(div().text_size(10.5).font_semibold().text_color(t.dim).child("HANDOFF"))
    .child(
      v_flex()
        .p(8)
        .gap(4)
        .rounded(6)
        .bg(t.background)
        .border_1()
        .border_color(t.border)
        .text_size(11)
        .child(
          h_flex()
            .flex_wrap()
            .gap(5)
            .items_center()
            .child(
              div()
                .px(5)
                .py(1)
                .rounded(4)
                .bg(t.raised)
                .text_size(10)
                .text_color(t.foreground)
                .child(latestHandoff.outcome || "review"),
            )
            .child(
              div()
                .id("room-drawer-handoff-verify")
                .px(5)
                .py(1)
                .rounded(4)
                .bg((verPassed ? t.done : t.working) + "18")
                .text_size(10)
                .font_semibold()
                .text_color(verPassed ? t.done : t.working)
                .child(
                  hasVerCmd
                    ? `${verPassed ? "verified" : "verify failed"}: ${ver.cmd} (exit ${ver.exit_code ?? "?"})`
                    : "unverified",
                ),
            ),
        )
        .when(files.length > 0, (d) =>
          d.child(div().text_color(t.foreground).child(`Files: ${files.join(", ")}`)),
        )
        .when(artifacts.length > 0, (d) =>
          d.child(div().text_color(t.muted).child(`Artifacts: ${artifacts.join(", ")}`)),
        )
        .when(Boolean(latestHandoff.next), (d) =>
          d.child(div().text_color(t.muted).child(`Next: ${latestHandoff.next}`)),
        ),
    );
}

function renderBeadDrawerComments(view, t, beadId, comments) {
  return v_flex()
    .gap(5)
    .child(div().text_size(10.5).font_semibold().text_color(t.dim).child(`COMMENTS (${comments.length})`))
    .when(comments.length === 0, (inner) =>
      inner.child(div().text_size(11.5).text_color(t.dim).child("No comments yet.")),
    )
    .children(
      comments.map((c, idx) =>
        v_flex()
          .id(`room-comment-${c.id || idx}`)
          .p(8)
          .gap(3)
          .rounded(6)
          .bg(t.background)
          .border_1()
          .border_color(t.border)
          .child(
            h_flex()
              .justify_between()
              .child(div().text_size(10.5).font_semibold().text_color(t.accent).child(c.author || "agent"))
              .child(div().text_size(10).text_color(t.dim).child(String(c.created_at || "").slice(0, 19).replace("T", " "))),
          )
          .child(
            renderMarkdownBox(t, {
              id: `room-comment-md-${beadId}-${c.id || idx}`,
              text: c.text || c.body || "",
              emptyText: "",
              expanded: view.drawerExpandedKeys?.has(`comment:${beadId}:${c.id || idx}`),
              maxChars: 280,
              maxLines: 6,
              textSize: 11.5,
              textColor: t.foreground,
              onToggle: (evCx) => {
                if (!(view.drawerExpandedKeys instanceof Set)) view.drawerExpandedKeys = new Set();
                toggleExpandedKey(view.drawerExpandedKeys, `comment:${beadId}:${c.id || idx}`, evCx);
              },
            }),
          ),
      ),
    );
}

function renderBeadDrawerActions(view, t, state, beadId, runRec, idCtx, runUnresolved, canClean) {
  const reviewBusy = isBusyKey(view, `complete:review:${beadId}`, "drawerBusyKeys");
  const doneBusy = isBusyKey(view, `complete:done:${beadId}`, "drawerBusyKeys");
  const anyCompleteBusy = reviewBusy || doneBusy || isBusyKey(view, `complete:${beadId}`, "drawerBusyKeys");
  const cleanBusy = runRec ? isBusyKey(view, `clean:${runRec.id}`, "drawerBusyKeys") : false;
  return v_flex()
    .id("room-drawer-actions")
    .flex_none()
    .p(12)
    .gap(6)
    .border_t(1)
    .border_color(t.border)
    .child(
      h_flex()
        .gap(6)
        .child(
          btn(t, "room-act-review", reviewBusy ? "Marking review..." : "Complete -> Awaiting merge", {
            disabled: Boolean(view.drawerBusy) || anyCompleteBusy || !state.hubOnline || !state.bdOnline,
            loading: reviewBusy,
            h: 28,
            px: 10,
            rounded: 7,
            tooltip: "Mark bead awaiting merge by the Lead",
            onClick: (_e, evCx) => view.completeActiveBead(evCx, beadId, "review"),
          }),
        )
        .child(
          btn(t, "room-act-done", doneBusy ? "Checking & closing..." : "Approve & Close", {
            primary: true,
            disabled: Boolean(view.drawerBusy) || anyCompleteBusy || !state.hubOnline || !state.bdOnline,
            loading: doneBusy,
            h: 28,
            px: 10,
            rounded: 7,
            tooltip: "Approve work and close this bead as done",
            onClick: (_e, evCx) => view.completeActiveBead(evCx, beadId, "done"),
          }),
        ),
    )
    .child(
      h_flex()
        .gap(6)
        .child(
          btn(t, "room-act-ask", "Ask human", {
            disabled: Boolean(view.drawerBusy) || !state.hubOnline || !state.bdOnline,
            h: 28,
            px: 10,
            rounded: 7,
            tooltip: "Send a blocking question to the human operator",
            onClick: () =>
              openOverlay({
                mod: "team",
                kind: "dialog",
                width: 500,
                height: 360,
                props: { role: "overlay", overlayKind: "ask-human", beadId },
              }),
          }),
        )
        .when(Boolean(runRec && (runRec.worktree || (runRec.repo && runRec.branch))), (inner) =>
          inner.child(
            btn(t, "room-act-review-cockpit", "Review & Merge", {
              disabled: runUnresolved || isMachineOffline(runRec.machine, machines(), idCtx),
              h: 28,
              px: 10,
              rounded: 7,
              tooltip: "Open Review & Merge cockpit for this run",
              onClick: () => openReviewCockpit(beadId, runRec.id),
            }),
          ),
        )
        .when(canClean, (inner) =>
          inner.child(
            btn(
              t,
              "room-act-clean",
              cleanBusy ? "Cleaning..." : (view.confirmForceClean ? "Force clean (--yes)" : "Clean worktree"),
              {
                disabled: Boolean(view.drawerBusy) || cleanBusy || !state.hubOnline || runUnresolved || isMachineOffline(runRec.machine, machines(), idCtx),
                loading: cleanBusy,
                h: 28,
                px: 10,
                rounded: 7,
                tooltip: view.confirmForceClean
                  ? "Force delete run worktree even with uncommitted changes"
                  : "Remove run worktree after verifying clean git state",
                onClick: (_e, evCx) => view.cleanRunWorktree(evCx, runRec.id, Boolean(view.confirmForceClean)),
              },
            ),
          ),
        ),
    );
}

export function renderBeadDrawerTab(view, t, rawState, ctx, beadId, runRec) {
  const state = projectOptimisticState(view?.client, rawState);
  if (!beadId) return renderEmptyBeadPane(view, t, state, ctx);

  const rawDetail = (beadId && view.drawerBeadId === beadId && view.drawerBeadDetail) || ctx?.bead || null;
  const detail = projectOptimisticEntity(view?.client, "bead", rawDetail, state)
    || (state.beads || []).find((b) => b && b.id === beadId)
    || rawDetail;
  const assignment = indexAssignmentsByBead(state)[beadId] || ctx?.assignment || null;
  const ownerLabel = assignment ? (assignment.owner || "") : (detail?.assignee || runRec?.agent || "");
  const stateLabel = assignment
    ? (assignment.state && assignment.state.replace(/_/g, " ") !== String(assignment.column || "").toLowerCase()
      ? `${assignment.column} (${assignment.state})`
      : assignment.column)
    : (detail
      ? (beadMatchesColumn(detail, "Awaiting merge")
        ? "Awaiting merge"
        : (beadMatchesColumn(detail, "Needs You") ? "Needs You" : (detail.status || "open")))
      : "open");
  const comments = Array.isArray(detail?.comments) ? detail.comments : [];
  const diff = runRec && view.drawerDiffRunId === runRec.id ? view.drawerDiff : null;
  const latestHandoffsByBead = indexLatestHandoffsByBead(state?.handoffs);
  const latestHandoff = latestHandoffsByBead[beadId] || null;
  const idCtx = getIdentityContext(state);
  const runUnresolved = Boolean(runRec && (runRec.identity_state === "unresolved" || !isCanonicalMachine(runRec.machine)));
  const perms = computeEffectivePermissions(
    ctx ? { ...ctx, run: ctx.run || runRec } : (runRec ? { run: runRec } : null),
    null,
  );
  const canClean = Boolean(
    runRec &&
    !runUnresolved &&
    runRec.worktree_kept &&
    runRec.status !== "starting" &&
    runRec.status !== "running",
  );

  return v_flex()
    .flex_1()
    .min_h(0)
    .child(
      v_flex()
        .id("room-drawer-scroll")
        .flex_1()
        .min_h(0)
        .p(12)
        .gap(12)
        .overflow_y_scrollbar()
        .child(renderBeadDrawerHeader(t, detail, beadId, stateLabel, ownerLabel, assignment, perms))
        .child(renderBeadDrawerDescription(view, t, beadId, detail))
        .when(Boolean(runRec), (inner) => inner.child(renderBeadDrawerGitDiff(view, t, runRec, diff)))
        .when(Boolean(latestHandoff), (inner) => inner.child(renderBeadDrawerHandoff(t, latestHandoff)))
        .child(
          v_flex()
            .id("room-drawer-thread")
            .gap(5)
            .child(div().text_size(10.5).font_semibold().text_color(t.dim).child("RECENT THREAD"))
            .child(
              renderBeadThreadSection(view, null, t, state, {
                beadId,
                category: "all",
                expandedIds: view.drawerExpandedKeys,
                compact: true,
                maxItems: 5,
                idPrefix: "room-drawer-thread",
                onToggleExpand: (id, evCx) => {
                  if (!(view.drawerExpandedKeys instanceof Set)) view.drawerExpandedKeys = new Set();
                  toggleExpandedKey(view.drawerExpandedKeys, id, evCx);
                },
                onOpenTimeline: (bid) => openTimelineForBead(bid, "thread"),
              }),
            ),
        )
        .child(renderBeadDrawerComments(view, t, beadId, comments)),
    )
    .when(Boolean(view.drawerError), (el) =>
      el.child(
        div()
          .flex_none()
          .mx(12)
          .mb(6)
          .p(6)
          .rounded(6)
          .bg(t.blocked + "18")
          .border_1()
          .border_color(t.blocked + "50")
          .text_size(11)
          .text_color(t.blocked)
          .child(view.drawerError),
      ),
    )
    .child(renderBeadDrawerActions(view, t, state, beadId, runRec, idCtx, runUnresolved, canClean));
}
