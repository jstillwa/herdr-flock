// Shepherd copilot cards for Inbox: triage proposals, proposed context rules, and standup digests.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking, shared, setShared } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { btn, isBusyKey, renderCopyBtn, renderMarkdownBox, runBusyKey, toggleExpandedKey } from "../ui.js";
import { formatShortTime, hasHubFeature } from "../helpers.js";

export function approveProposalAction(view, evCx, state, proposal, opts = {}) {
  const ib = view.inbox;
  if (checking() || ib.askBusy || !state.hubOnline || !proposal?.id) return;
  runBusyKey(
    evCx,
    ib,
    `proposal:${proposal.id}`,
    { setKey: "askBusyKeys", errorKey: "askError", statusKey: "askStatus" },
    async (_asyncCx, sleepOpts) => {
      const body = {};
      if (opts.action) body.action = opts.action;
      if (opts.targetAgent) body.target_agent = opts.targetAgent;
      const res = await view.client.approveCopilotProposal(
        proposal.id,
        body,
        sleepOpts,
      );
      const effAct = res?.proposal?.recommended_action || opts.action || proposal.recommended_action || "approved";
      if (proposal.kind === "context_rule") {
        ib.askStatus = `Approved standing context rule "${proposal.title}"`;
      } else if (proposal.kind === "repo_knowledge") {
        const sha = res?.executed?.commit ? ` (${String(res.executed.commit).slice(0, 12)})` : "";
        ib.askStatus = `Applied repo knowledge "${proposal.title}"${sha}`;
      } else {
        ib.askStatus = `Approved Shepherd triage (${effAct}) for ${proposal.bead_id || proposal.run_id || proposal.id}`;
      }
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
  );
}

export function rejectProposalAction(view, evCx, state, proposal, status = "dismissed") {
  const ib = view.inbox;
  if (checking() || ib.askBusy || !state.hubOnline || !proposal?.id) return;
  runBusyKey(
    evCx,
    ib,
    `proposal:${proposal.id}`,
    { setKey: "askBusyKeys", errorKey: "askError", statusKey: "askStatus" },
    async (_asyncCx, sleepOpts) => {
      await view.client.rejectCopilotProposal(
        proposal.id,
        { status },
        sleepOpts,
      );
      ib.askStatus = status === "rejected"
        ? `Rejected proposal "${proposal.title}"`
        : `Dismissed proposal "${proposal.title}"`;
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
  );
}

export function triggerShepherdTriage(view, evCx, state, { runId = "", beadId = "" } = {}) {
  const ib = view.inbox;
  if (checking() || ib.askBusy || !state.hubOnline || (!runId && !beadId)) return;
  runBusyKey(
    evCx,
    ib,
    `triage:${beadId || runId}`,
    { setKey: "askBusyKeys", errorKey: "askError", statusKey: "askStatus" },
    async (_asyncCx, sleepOpts) => {
      const prop = await view.client.runShepherdTriage(
        { run_id: runId, bead_id: beadId },
        sleepOpts,
      );
      ib.askStatus = `Shepherd proposed ${prop?.recommended_action || "triage"} for ${beadId || runId}`;
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
  );
}

export function triggerShepherdDigest(view, evCx, state, project = "") {
  const ib = view.inbox;
  if (checking() || ib.askBusy || !state.hubOnline) return;
  runBusyKey(
    evCx,
    ib,
    "digest",
    { setKey: "askBusyKeys", errorKey: "askError", statusKey: "askStatus" },
    async (_asyncCx, sleepOpts) => {
      const note = await view.client.generateShepherdDigest(
        { project: project || "" },
        sleepOpts,
      );
      ib.askStatus = `Generated ${note?.title || "Shepherd Digest"}`;
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
  );
}

function renderTriageActionsRow(view, t, state, proposal, { rec, isInfoOnly, canSplit, altAgent, canAct }) {
  return h_flex()
    .flex_wrap()
    .gap(5)
    .when(!isInfoOnly, (el) =>
      el.child(
        btn(t, `inbox-triage-approve-retry-${proposal.id}`, "Approve Retry", {
          primary: rec === "retry",
          disabled: !canAct,
          px: 7,
          py: 3,
          textSize: 10.5,
          tooltip: "Approve Shepherd retry: release stale lease and re-dispatch agent",
          onClick: (_e, evCx) => approveProposalAction(view, evCx, state, proposal, { action: "retry" }),
        }),
      ),
    )
    .when(!isInfoOnly && Boolean(altAgent), (el) =>
      el.child(
        btn(t, `inbox-triage-approve-reassign-${proposal.id}`, `Approve Reassign -> ${altAgent}`, {
          primary: rec === "reassign",
          disabled: !canAct,
          px: 7,
          py: 3,
          textSize: 10.5,
          tooltip: `Approve Shepherd reassign to ${altAgent}`,
          onClick: (_e, evCx) =>
            approveProposalAction(view, evCx, state, proposal, { action: "reassign", targetAgent: altAgent }),
        }),
      ),
    )
    .when(!isInfoOnly && canSplit, (el) =>
      el.child(
        btn(t, `inbox-triage-approve-split-${proposal.id}`, "Approve Split", {
          primary: rec === "split",
          disabled: !canAct,
          px: 7,
          py: 3,
          textSize: 10.5,
          tooltip: "Approve Shepherd split: create child subtasks under this bead",
          onClick: (_e, evCx) => approveProposalAction(view, evCx, state, proposal, { action: "split" }),
        }),
      ),
    )
    .child(
      btn(t, `inbox-triage-dismiss-${proposal.id}`, "Dismiss", {
        disabled: !canAct,
        px: 7,
        py: 3,
        textSize: 10.5,
        tooltip: "Dismiss this Shepherd triage proposal without executing",
        onClick: (_e, evCx) => rejectProposalAction(view, evCx, state, proposal, "dismissed"),
      }),
    );
}

export function renderTriageProposalBlock(view, t, state, proposal) {
  if (!proposal || proposal.status !== "pending") return null;
  const ib = view.inbox;
  const rec = String(proposal.recommended_action || "retry").toLowerCase();
  const payload = proposal.payload || {};
  const hasBead = Boolean(proposal.bead_id || payload.bead_id);
  const canSplit = hasBead;
  const isInfoOnly = rec === "info" || !hasBead;
  const altAgent = String(payload.target_agent || "").trim();
  const escLine = String(
    proposal.escalation_note ||
      (proposal.escalated_at && proposal.lead_question
        ? `Lead (${proposal.lead_addr || "lead"}) did not answer: ${proposal.lead_question}`
        : ""),
  ).trim();
  const canAct = state.hubOnline && !ib.askBusy && !isBusyKey(ib, `proposal:${proposal.id}`, "askBusyKeys");
  const expKey = `triage-log:${proposal.id}`;
  const isExpanded = Boolean(ib.expandedIds?.has(expKey));
  const triageCopyText = [
    proposal.title || "",
    proposal.summary || "",
    escLine,
    proposal.log_excerpt || "",
  ].filter(Boolean).join("\n\n");

  return v_flex()
    .id(`inbox-triage-proposal-${proposal.id}`)
    .p(8)
    .gap(6)
    .rounded(7)
    .bg(t.background)
    .border_1()
    .border_color(t.accent + "55")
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
            .bg(t.accent + "22")
            .text_size(9.5)
            .font_semibold()
            .text_color(t.accent)
            .child(`SHEPHERD TRIAGE: ${rec.toUpperCase()}`),
        )
        .when(Boolean(proposal.contains_untrusted), (el) =>
          el.child(
            div()
              .id(`inbox-triage-untrusted-${proposal.id}`)
              .px(5)
              .py(1)
              .rounded(4)
              .bg(t.working + "22")
              .text_size(9.5)
              .font_semibold()
              .text_color(t.working)
              .child("UNTRUSTED LOGS"),
          ),
        )
        .child(div().flex_1())
        .child(div().text_size(9.5).text_color(t.dim).child(formatShortTime(proposal.created_at)))
        .child(
          renderCopyBtn(t, view, `inbox-triage-copy-${proposal.id}`, triageCopyText, {
            tooltip: "Copy Shepherd triage summary and log excerpt to clipboard",
          }),
        ),
    )
    .when(Boolean(proposal.summary), (el) =>
      el.child(div().text_size(11).text_color(t.foreground).child(proposal.summary)),
    )
    .when(Boolean(escLine), (el) =>
      el.child(
        div()
          .id(`inbox-triage-escalation-${proposal.id}`)
          .px(6)
          .py(4)
          .rounded(5)
          .bg(t.working + "16")
          .border_1()
          .border_color(t.working + "44")
          .text_size(10.5)
          .text_color(t.working)
          .child(escLine),
      ),
    )
    .when(Boolean(proposal.log_excerpt), (el) =>
      el.child(
        renderMarkdownBox(t, {
          id: `inbox-triage-log-${proposal.id}`,
          text: proposal.log_excerpt,
          emptyText: "",
          expanded: isExpanded,
          maxChars: 220,
          maxLines: 5,
          textSize: 10.5,
          textColor: t.muted,
          onToggle: (evCx) => {
            if (!(ib.expandedIds instanceof Set)) ib.expandedIds = new Set();
            toggleExpandedKey(ib.expandedIds, expKey, evCx);
          },
        }),
      ),
    )
    .child(renderTriageActionsRow(view, t, state, proposal, { rec, isInfoOnly, canSplit, altAgent, canAct }));
}

export function renderStandaloneTriageCard(view, t, state, proposal, openBeadDetail) {
  const block = renderTriageProposalBlock(view, t, state, proposal);
  return v_flex()
    .id(`inbox-copilot-triage-${proposal.id}`)
    .flex_none()
    .p(10)
    .gap(6)
    .rounded(8)
    .border_1()
    .border_color(t.blocked + "55")
    .bg(t.surface)
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(
          div()
            .px(5)
            .py(1)
            .rounded(4)
            .bg(t.blocked + "22")
            .text_size(10)
            .font_semibold()
            .text_color(t.blocked)
            .child("TRIAGE"),
        )
        .child(div().text_size(11.5).font_semibold().text_color(t.foreground).truncate().child(proposal.title))
        .when(Boolean(proposal.bead_id), (el) =>
          el.child(
            div()
              .id(`inbox-copilot-triage-bead-${proposal.id}`)
              .ml_auto()
              .px(5)
              .py(1)
              .rounded(4)
              .bg(t.background)
              .border_1()
              .border_color(t.border)
              .text_size(10)
              .text_color(t.accent)
              .cursor_pointer()
              .tooltip(`Open bead ${proposal.bead_id}`)
              .on_click(() => openBeadDetail(proposal.bead_id))
              .child(proposal.bead_id),
          ),
        ),
    )
    .when(Boolean(block), (el) => el.child(block));
}

export function renderRuleProposalCard(view, t, state, proposal, openBeadDetail) {
  if (!proposal) return null;
  const ib = view.inbox;
  const payload = proposal.payload || {};
  const scopeType = String(payload.scope_type || "global");
  const scopeVal = String(payload.scope_value || "");
  const scopeLbl = scopeType === "global" || !scopeVal ? scopeType : `${scopeType}:${scopeVal}`;
  const canAct = state.hubOnline && !ib.askBusy && !isBusyKey(ib, `proposal:${proposal.id}`, "askBusyKeys");
  const expKey = `rule-prop:${proposal.id}`;
  const ruleText = String(payload.body || proposal.summary || proposal.title || "");

  return v_flex()
    .id(`inbox-copilot-rule-${proposal.id}`)
    .flex_none()
    .p(10)
    .gap(6)
    .rounded(8)
    .border_1()
    .border_color(t.accent + "60")
    .bg(t.surface)
    .child(
      h_flex()
        .flex_wrap()
        .gap(6)
        .items_center()
        .child(
          div()
            .px(5)
            .py(1)
            .rounded(4)
            .bg(t.accent + "22")
            .text_size(10)
            .font_semibold()
            .text_color(t.accent)
            .child("PROPOSED RULE"),
        )
        .child(
          div()
            .px(5)
            .py(1)
            .rounded(4)
            .bg(t.raised)
            .text_size(10)
            .text_color(t.muted)
            .child(scopeLbl),
        )
        .when(Boolean(proposal.contains_untrusted), (el) =>
          el.child(
            div()
              .px(5)
              .py(1)
              .rounded(4)
              .bg(t.working + "22")
              .text_size(9.5)
              .font_semibold()
              .text_color(t.working)
              .child("UNTRUSTED SOURCE"),
          ),
        )
        .child(div().text_size(11.5).font_semibold().text_color(t.foreground).truncate().child(proposal.title))
        .child(div().flex_1())
        .when(Boolean(proposal.bead_id), (el) =>
          el.child(
            div()
              .id(`inbox-copilot-rule-bead-${proposal.id}`)
              .px(5)
              .py(1)
              .rounded(4)
              .bg(t.background)
              .border_1()
              .border_color(t.border)
              .text_size(10)
              .text_color(t.accent)
              .cursor_pointer()
              .tooltip(`Open retro bead ${proposal.bead_id}`)
              .on_click(() => openBeadDetail(proposal.bead_id))
              .child(proposal.bead_id),
          ),
        )
        .child(
          renderCopyBtn(t, view, `inbox-rule-copy-${proposal.id}`, ruleText, {
            tooltip: "Copy proposed context rule markdown to clipboard",
          }),
        ),
    )
    .child(
      renderMarkdownBox(t, {
        id: `inbox-copilot-rule-md-${proposal.id}`,
        text: String(payload.body || proposal.summary || ""),
        emptyText: "",
        expanded: Boolean(ib.expandedIds?.has(expKey)),
        maxChars: 240,
        maxLines: 5,
        textSize: 11,
        textColor: t.foreground,
        onToggle: (evCx) => {
          if (!(ib.expandedIds instanceof Set)) ib.expandedIds = new Set();
          toggleExpandedKey(ib.expandedIds, expKey, evCx);
        },
      }),
    )
    .child(
      h_flex()
        .gap(6)
        .child(
          btn(t, `inbox-rule-approve-${proposal.id}`, "Approve Rule", {
            primary: true,
            disabled: !canAct,
            px: 8,
            py: 4,
            textSize: 11,
            tooltip: "Approve and activate this standing context rule on team-hub",
            onClick: (_e, evCx) => approveProposalAction(view, evCx, state, proposal),
          }),
        )
        .child(
          btn(t, `inbox-rule-reject-${proposal.id}`, "Reject", {
            disabled: !canAct,
            px: 8,
            py: 4,
            textSize: 11,
            tooltip: "Reject this proposed context rule without activating it",
            onClick: (_e, evCx) => rejectProposalAction(view, evCx, state, proposal, "rejected"),
          }),
        ),
    );
}

function knowledgeHoldBadgeLabel(payload) {
  const reason = String(payload?.reason || "").trim();
  if (reason === "contradiction") return "CONTRADICTION";
  if (reason === "dirty_tree") return "DIRTY TREE";
  if (reason === "wrong_branch" || reason === "detached_head") return "WRONG BRANCH";
  if (reason === "repo_unavailable") return "REPO UNAVAILABLE";
  return "HELD";
}

export function renderRepoKnowledgeProposalCard(view, t, state, proposal, openBeadDetail) {
  if (!proposal) return null;
  const ib = view.inbox;
  const payload = proposal.payload || {};
  const targetPath = String(payload.path || "");
  const holdBadge = knowledgeHoldBadgeLabel(payload);
  const isContradiction = Boolean(payload.contradiction || payload.reason === "contradiction");
  const canAct = state.hubOnline && !ib.askBusy && !isBusyKey(ib, `proposal:${proposal.id}`, "askBusyKeys");
  const expKey = `rk-prop:${proposal.id}`;
  const previewText = String(payload.diff_preview || payload.markdown || proposal.summary || "");

  return v_flex()
    .id(`inbox-copilot-knowledge-${proposal.id}`)
    .flex_none()
    .p(10)
    .gap(6)
    .rounded(8)
    .border_1()
    .border_color((isContradiction ? t.working : t.accent) + "70")
    .bg(t.surface)
    .child(
      h_flex()
        .flex_wrap()
        .gap(6)
        .items_center()
        .child(
          div()
            .px(5)
            .py(1)
            .rounded(4)
            .bg(t.accent + "22")
            .text_size(10)
            .font_semibold()
            .text_color(t.accent)
            .child("REPO KNOWLEDGE"),
        )
        .child(
          div()
            .id(`inbox-knowledge-reason-${proposal.id}`)
            .px(5)
            .py(1)
            .rounded(4)
            .bg((isContradiction ? t.working : t.muted) + "22")
            .text_size(9.5)
            .font_semibold()
            .text_color(isContradiction ? t.working : t.muted)
            .child(holdBadge),
        )
        .when(Boolean(targetPath), (el) =>
          el.child(
            div()
              .id(`inbox-knowledge-path-${proposal.id}`)
              .px(5)
              .py(1)
              .rounded(4)
              .bg(t.raised)
              .text_size(10)
              .text_color(t.foreground)
              .child(targetPath),
          ),
        )
        .child(div().flex_1())
        .when(Boolean(proposal.bead_id), (el) =>
          el.child(
            div()
              .id(`inbox-copilot-knowledge-bead-${proposal.id}`)
              .px(5)
              .py(1)
              .rounded(4)
              .bg(t.background)
              .border_1()
              .border_color(t.border)
              .text_size(10)
              .text_color(t.accent)
              .cursor_pointer()
              .tooltip(`Open bead ${proposal.bead_id}`)
              .on_click(() => openBeadDetail(proposal.bead_id))
              .child(proposal.bead_id),
          ),
        )
        .child(
          renderCopyBtn(t, view, `inbox-knowledge-copy-${proposal.id}`, previewText || proposal.summary || proposal.title || "", {
            tooltip: "Copy repo knowledge proposal text to clipboard",
          }),
        ),
    )
    .when(Boolean(proposal.summary), (el) =>
      el.child(div().text_size(11.5).font_semibold().text_color(t.foreground).child(proposal.summary)),
    )
    .child(
      renderMarkdownBox(t, {
        id: `inbox-copilot-knowledge-md-${proposal.id}`,
        text: previewText,
        emptyText: "",
        expanded: Boolean(ib.expandedIds?.has(expKey)),
        maxChars: 280,
        maxLines: 6,
        textSize: 10.5,
        textColor: t.foreground,
        onToggle: (evCx) => {
          if (!(ib.expandedIds instanceof Set)) ib.expandedIds = new Set();
          toggleExpandedKey(ib.expandedIds, expKey, evCx);
        },
      }),
    )
    .child(
      h_flex()
        .gap(6)
        .child(
          btn(t, `inbox-knowledge-apply-${proposal.id}`, "Apply", {
            primary: true,
            disabled: !canAct,
            px: 8,
            py: 4,
            textSize: 11,
            tooltip: "Write and commit this repo knowledge change to .agent/project/",
            onClick: (_e, evCx) => approveProposalAction(view, evCx, state, proposal),
          }),
        )
        .child(
          btn(t, `inbox-knowledge-reject-${proposal.id}`, "Reject", {
            disabled: !canAct,
            px: 8,
            py: 4,
            textSize: 11,
            tooltip: "Reject this repo knowledge proposal without modifying the repository",
            onClick: (_e, evCx) => rejectProposalAction(view, evCx, state, proposal, "rejected"),
          }),
        ),
    );
}

export function selectLatestDigestNote(state, selectedProject = "") {
  const cleanProj = String(selectedProject || "").trim();
  const isFiltered = Boolean(cleanProj && cleanProj !== "all");
  const digests = (state?.notes || []).filter((n) => n && n.kind === "digest");
  if (!digests.length) return null;
  if (isFiltered) {
    const projMatch = digests.find(
      (n) => n.bead_id === `project:${cleanProj}` || String(n.title || "").includes(`(${cleanProj})`),
    );
    if (projMatch) return projMatch;
  }
  return digests[0];
}

export function renderLatestDigestCard(view, t, state, { selectedProject = "" } = {}) {
  if (!hasHubFeature(state, "shepherd_copilot")) return null;
  const digest = selectLatestDigestNote(state, selectedProject);
  if (!digest) return null;
  const ib = view.inbox;
  const expKey = `digest:${digest.id}`;
  const isExpanded = Boolean(ib.expandedIds?.has(expKey));
  const cleanProj = selectedProject && selectedProject !== "all" ? selectedProject : "";

  return v_flex()
    .id("inbox-digest-card")
    .flex_none()
    .mx(10)
    .mt(8)
    .p(10)
    .gap(6)
    .rounded(8)
    .border_1()
    .border_color(t.accent + "55")
    .bg(t.surface)
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(
          div()
            .px(5)
            .py(1)
            .rounded(4)
            .bg(t.accent + "22")
            .text_size(9.5)
            .font_semibold()
            .text_color(t.accent)
            .child("SHEPHERD DIGEST"),
        )
        .when(Boolean(digest.contains_untrusted), (el) =>
          el.child(
            div()
              .id("inbox-digest-untrusted-badge")
              .px(5)
              .py(1)
              .rounded(4)
              .bg(t.working + "22")
              .text_size(9.5)
              .font_semibold()
              .text_color(t.working)
              .child("CONTAINS UNTRUSTED"),
          ),
        )
        .child(div().flex_1().min_w(0).truncate().text_size(11.5).font_semibold().child(digest.title || "Shepherd Digest"))
        .child(div().text_size(10).text_color(t.dim).child(formatShortTime(digest.created_at)))
        .child(
          renderCopyBtn(t, view, "inbox-digest-copy", String(digest.body || digest.title || ""), {
            tooltip: "Copy Shepherd digest markdown to clipboard",
          }),
        )
        .child(
          btn(t, "inbox-digest-refresh", isBusyKey(ib, "digest", "askBusyKeys") ? "Refreshing..." : "Refresh", {
            px: 6,
            py: 2,
            textSize: 10,
            disabled: !state.hubOnline || Boolean(ib.askBusy) || isBusyKey(ib, "digest", "askBusyKeys"),
            tooltip: "Generate a fresh Shepherd standup digest",
            onClick: (_e, evCx) => triggerShepherdDigest(view, evCx, state, cleanProj),
          }),
        )
        .child(
          btn(t, "inbox-digest-memory", "Memory", {
            px: 6,
            py: 2,
            textSize: 10,
            tooltip: "Open Memory view to inspect all digests and retro decisions",
            onClick: () => {
              setShared(SHARED_KEYS.VIEW, "memory");
            },
          }),
        ),
    )
    .child(
      renderMarkdownBox(t, {
        id: "inbox-digest-md",
        text: String(digest.body || ""),
        emptyText: "",
        expanded: isExpanded,
        maxChars: 340,
        maxLines: 8,
        textSize: 11,
        textColor: t.foreground,
        onToggle: (evCx) => {
          if (!(ib.expandedIds instanceof Set)) ib.expandedIds = new Set();
          toggleExpandedKey(ib.expandedIds, expKey, evCx);
        },
      }),
    );
}
