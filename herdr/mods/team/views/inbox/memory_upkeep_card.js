// Inbox Shepherd Weekly Memory Upkeep Digest card with per-role/doc Apply/Skip and diff view.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking } from "herdr";
import { btn, isBusyKey, renderCopyBtn, renderCopyableErrorBanner, runBusyKey, toggleExpandedKey } from "../ui.js";
import { formatShortTime } from "../helpers.js";

function statusColor(t, status) {
  if (status === "applied") return t.done;
  if (status === "failed") return t.blocked;
  if (status === "skipped") return t.muted;
  return t.accent;
}

function actUpkeepItemAction(view, evCx, state, proposal, { itemType, key, action }) {
  const ib = view.inbox;
  if (checking() || ib.askBusy || !state.hubOnline || !proposal?.id || !key) return;
  runBusyKey(
    evCx,
    ib,
    `upkeep_item:${proposal.id}:${itemType}:${key}`,
    { setKey: "askBusyKeys", errorKey: "askError", statusKey: "askStatus" },
    async (_asyncCx, sleepOpts) => {
      const res = await view.client.actMemoryUpkeepItem(
        proposal.id,
        { item_type: itemType, key, action },
        sleepOpts,
      );
      if (res?.proposal && Array.isArray(view.client?.state?.copilotProposals)) {
        view.client.state.copilotProposals = view.client.state.copilotProposals.map((p) =>
          p?.id === proposal.id ? res.proposal : p,
        );
        view.client.localMutationSeq = (view.client.localMutationSeq || 0) + 1;
      }
      const verb = action === "apply" ? "Applied" : "Skipped";
      const label = itemType === "role" ? `role ${key}` : key;
      ib.askStatus = `${verb} memory upkeep for ${label}`;
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
  );
}

function dismissUpkeepCard(view, evCx, state, proposal) {
  const ib = view.inbox;
  if (checking() || ib.askBusy || !state.hubOnline || !proposal?.id) return;
  runBusyKey(
    evCx,
    ib,
    `upkeep:${proposal.id}`,
    { setKey: "askBusyKeys", errorKey: "askError", statusKey: "askStatus" },
    async (_asyncCx, sleepOpts) => {
      await view.client.rejectCopilotProposal(
        proposal.id,
        { status: "dismissed" },
        sleepOpts,
      );
      ib.askStatus = `Dismissed "${proposal.title || "Memory Upkeep"}"`;
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
  );
}

function renderDiffBox(t, id, diffText) {
  const lines = String(diffText || "").split(/\r?\n/);
  const visible = lines.slice(0, 80);
  const truncated = lines.length > visible.length;
  return v_flex()
    .id(id)
    .p(7)
    .gap(2)
    .rounded(6)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .children(
      visible.map((line, idx) => {
        let color = t.muted;
        if (line.startsWith("+") && !line.startsWith("+++")) color = t.done;
        else if (line.startsWith("-") && !line.startsWith("---")) color = t.blocked;
        else if (line.startsWith("@@")) color = t.accent;
        return div()
          .id(`${id}-line-${idx}`)
          .text_size(10)
          .text_color(color)
          .child(line || " ");
      }),
    )
    .when(truncated, (el) =>
      el.child(div().text_size(9.5).text_color(t.dim).child(`... (${lines.length - visible.length} more diff line(s))`)),
    );
}

function renderRoleRow(view, t, state, proposal, roleEntry) {
  const ib = view.inbox;
  const agent = String(roleEntry?.agent || "");
  const status = String(roleEntry?.status || "pending");
  const isPending = status === "pending";
  const rowBusy = Boolean(ib.askBusy) || isBusyKey(ib, `upkeep_item:${proposal.id}:role:${agent}`, "askBusyKeys") || isBusyKey(ib, `upkeep:${proposal.id}`, "askBusyKeys");
  const canAct = state.hubOnline && !rowBusy && isPending;
  const diffKey = `upkeep-role-diff:${proposal.id}:${agent}`;
  const diffOpen = Boolean(ib.expandedIds?.has(diffKey));
  const origLen = roleEntry?.original_chars ?? String(roleEntry?.original_md || "").length;
  const propLen = roleEntry?.proposed_chars ?? String(roleEntry?.proposed_md || "").length;
  const limit = roleEntry?.char_limit || 4000;
  const promos = Array.isArray(roleEntry?.project_promotions) ? roleEntry.project_promotions : [];
  const promoResults = Array.isArray(roleEntry?.promotion_results) ? roleEntry.promotion_results : [];
  const stCol = statusColor(t, status);

  return v_flex()
    .id(`inbox-upkeep-role-${proposal.id}-${agent}`)
    .p(8)
    .gap(5)
    .rounded(7)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .child(
      h_flex()
        .flex_wrap()
        .gap(6)
        .items_center()
        .child(div().text_size(11.5).font_semibold().text_color(t.foreground).child(`Role: ${agent}`))
        .child(
          div()
            .px(5)
            .py(1)
            .rounded(4)
            .bg(stCol + "22")
            .text_size(9.5)
            .font_semibold()
            .text_color(stCol)
            .child(status.toUpperCase()),
        )
        .child(div().text_size(10).text_color(t.dim).child(`${origLen} -> ${propLen} / ${limit} chars`))
        .when(promos.length > 0, (el) =>
          el.child(
            div()
              .px(5)
              .py(1)
              .rounded(4)
              .bg(t.working + "22")
              .text_size(9.5)
              .font_semibold()
              .text_color(t.working)
              .child(`+${promos.length} .agent/project/`),
          ),
        )
        .child(div().flex_1())
        .child(
          renderCopyBtn(
            t,
            view,
            `inbox-upkeep-role-copy-${proposal.id}-${agent}`,
            String(roleEntry?.proposed_md || roleEntry?.diff || roleEntry?.summary || ""),
            { tooltip: `Copy proposed memory update for role ${agent} to clipboard` },
          ),
        ),
    )
    .when(Boolean(roleEntry?.summary), (el) =>
      el.child(div().text_size(10.5).text_color(t.muted).child(String(roleEntry.summary))),
    )
    .when(Boolean(roleEntry?.error), (el) =>
      el.child(
        renderCopyableErrorBanner(t, view, `inbox-upkeep-role-err-${proposal.id}-${agent}`, String(roleEntry.error), {
          compact: true,
          copyId: `inbox-upkeep-role-copy-err-${proposal.id}-${agent}`,
          tooltip: `Copy error for role ${agent} to clipboard`,
        }),
      ),
    )
    .when(promoResults.length > 0, (el) =>
      el.child(
        div()
          .text_size(10)
          .text_color(t.dim)
          .child(
            promoResults
              .map((pr) => `${pr.target_path || ".agent/project/"}: ${pr.status}${pr.commit ? ` (${pr.commit})` : (pr.reason ? ` (${pr.reason})` : "")}`)
              .join(" | "),
          ),
      ),
    )
    .child(
      h_flex()
        .flex_wrap()
        .gap(5)
        .when(Boolean(roleEntry?.diff), (el) =>
          el.child(
            btn(t, `inbox-upkeep-role-diff-btn-${proposal.id}-${agent}`, diffOpen ? "Hide Diff" : "Diff", {
              px: 7,
              py: 3,
              textSize: 10.5,
              tooltip: `Toggle unified diff for role ${agent}`,
              onClick: (_e, evCx) => {
                if (!(ib.expandedIds instanceof Set)) ib.expandedIds = new Set();
                toggleExpandedKey(ib.expandedIds, diffKey, evCx);
              },
            }),
          ),
        )
        .when(isPending, (el) =>
          el
            .child(
              btn(t, `inbox-upkeep-role-apply-${proposal.id}-${agent}`, "Apply", {
                primary: true,
                disabled: !canAct,
                px: 7,
                py: 3,
                textSize: 10.5,
                tooltip: `Rewrite global role memory for ${agent} and promote project lines`,
                onClick: (_e, evCx) =>
                  actUpkeepItemAction(view, evCx, state, proposal, {
                    itemType: "role",
                    key: agent,
                    action: "apply",
                  }),
              }),
            )
            .child(
              btn(t, `inbox-upkeep-role-skip-${proposal.id}-${agent}`, "Skip", {
                disabled: !canAct,
                px: 7,
                py: 3,
                textSize: 10.5,
                tooltip: `Skip proposed rewrite for ${agent}`,
                onClick: (_e, evCx) =>
                  actUpkeepItemAction(view, evCx, state, proposal, {
                    itemType: "role",
                    key: agent,
                    action: "skip",
                  }),
              }),
            ),
        ),
    )
    .when(diffOpen && Boolean(roleEntry?.diff), (el) =>
      el.child(renderDiffBox(t, `inbox-upkeep-role-diff-${proposal.id}-${agent}`, roleEntry.diff)),
    );
}

function renderDocRow(view, t, state, proposal, docEntry) {
  const ib = view.inbox;
  const docId = String(docEntry?.id || "");
  const docPath = String(docEntry?.path || docId);
  const status = String(docEntry?.status || "pending");
  const isPending = status === "pending";
  const rowBusy = Boolean(ib.askBusy) || isBusyKey(ib, `upkeep_item:${proposal.id}:doc:${docId}`, "askBusyKeys") || isBusyKey(ib, `upkeep:${proposal.id}`, "askBusyKeys");
  const canAct = state.hubOnline && !rowBusy && isPending;
  const diffKey = `upkeep-doc-diff:${proposal.id}:${docId}`;
  const diffOpen = Boolean(ib.expandedIds?.has(diffKey));
  const findings = Array.isArray(docEntry?.findings) ? docEntry.findings : [];
  const stCol = statusColor(t, status);

  return v_flex()
    .id(`inbox-upkeep-doc-${proposal.id}-${docId}`)
    .p(8)
    .gap(5)
    .rounded(7)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .child(
      h_flex()
        .flex_wrap()
        .gap(6)
        .items_center()
        .child(div().text_size(11).font_semibold().text_color(t.foreground).child(docPath))
        .child(
          div()
            .px(5)
            .py(1)
            .rounded(4)
            .bg(stCol + "22")
            .text_size(9.5)
            .font_semibold()
            .text_color(stCol)
            .child(status.toUpperCase()),
        )
        .child(div().text_size(10).text_color(t.dim).child(`${findings.length} historical line(s)`))
        .child(div().flex_1())
        .child(
          renderCopyBtn(
            t,
            view,
            `inbox-upkeep-doc-copy-${proposal.id}-${docId}`,
            String(docEntry?.diff || docEntry?.summary || ""),
            { tooltip: `Copy proposed rewrite for ${docPath} to clipboard` },
          ),
        ),
    )
    .when(Boolean(docEntry?.summary), (el) =>
      el.child(div().text_size(10.5).text_color(t.muted).child(String(docEntry.summary))),
    )
    .when(Boolean(docEntry?.error), (el) =>
      el.child(
        renderCopyableErrorBanner(t, view, `inbox-upkeep-doc-err-${proposal.id}-${docId}`, String(docEntry.error), {
          compact: true,
          copyId: `inbox-upkeep-doc-copy-err-${proposal.id}-${docId}`,
          tooltip: `Copy error for ${docPath} to clipboard`,
        }),
      ),
    )
    .child(
      h_flex()
        .flex_wrap()
        .gap(5)
        .when(Boolean(docEntry?.diff), (el) =>
          el.child(
            btn(t, `inbox-upkeep-doc-diff-btn-${proposal.id}-${docId}`, diffOpen ? "Hide Diff" : "Diff", {
              px: 7,
              py: 3,
              textSize: 10.5,
              tooltip: `Toggle unified diff for ${docPath}`,
              onClick: (_e, evCx) => {
                if (!(ib.expandedIds instanceof Set)) ib.expandedIds = new Set();
                toggleExpandedKey(ib.expandedIds, diffKey, evCx);
              },
            }),
          ),
        )
        .when(isPending, (el) =>
          el
            .child(
              btn(t, `inbox-upkeep-doc-apply-${proposal.id}-${docId}`, "Apply", {
                primary: true,
                disabled: !canAct,
                px: 7,
                py: 3,
                textSize: 10.5,
                tooltip: `Apply current-truth rewrite to ${docPath}`,
                onClick: (_e, evCx) =>
                  actUpkeepItemAction(view, evCx, state, proposal, {
                    itemType: "doc",
                    key: docId,
                    action: "apply",
                  }),
              }),
            )
            .child(
              btn(t, `inbox-upkeep-doc-skip-${proposal.id}-${docId}`, "Skip", {
                disabled: !canAct,
                px: 7,
                py: 3,
                textSize: 10.5,
                tooltip: `Skip proposed rewrite for ${docPath}`,
                onClick: (_e, evCx) =>
                  actUpkeepItemAction(view, evCx, state, proposal, {
                    itemType: "doc",
                    key: docId,
                    action: "skip",
                  }),
              }),
            ),
        ),
    )
    .when(diffOpen && Boolean(docEntry?.diff), (el) =>
      el.child(renderDiffBox(t, `inbox-upkeep-doc-diff-${proposal.id}-${docId}`, docEntry.diff)),
    );
}

export function renderMemoryUpkeepCard(view, t, state, proposal) {
  if (!proposal) return null;
  const ib = view.inbox;
  const payload = proposal.payload || {};
  const roles = Array.isArray(payload.roles) ? payload.roles : [];
  const docRewrites = Array.isArray(payload.doc_rewrites) ? payload.doc_rewrites : [];
  const canDismiss = state.hubOnline && !ib.askBusy && !isBusyKey(ib, `upkeep:${proposal.id}`, "askBusyKeys");
  const upkeepCopyText = [
    proposal.title || "Weekly Memory Upkeep Digest",
    proposal.summary ? String(proposal.summary) : "",
    ...roles.map((r) => `Role ${r.agent}: ${r.summary || ""}`),
    ...docRewrites.map((d) => `Doc ${d.path || d.id}: ${d.summary || ""}`),
  ].filter(Boolean).join("\n");

  return v_flex()
    .id(`inbox-copilot-memory-upkeep-${proposal.id}`)
    .flex_none()
    .p(10)
    .gap(7)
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
            .text_size(9.5)
            .font_semibold()
            .text_color(t.accent)
            .child("MEMORY UPKEEP DIGEST"),
        )
        .child(
          div()
            .flex_1()
            .min_w(0)
            .truncate()
            .text_size(11.5)
            .font_semibold()
            .text_color(t.foreground)
            .child(proposal.title || "Weekly Memory Upkeep Digest"),
        )
        .child(div().text_size(10).text_color(t.dim).child(formatShortTime(proposal.created_at)))
        .child(
          renderCopyBtn(t, view, `inbox-upkeep-copy-${proposal.id}`, upkeepCopyText, {
            tooltip: "Copy memory upkeep digest summary to clipboard",
          }),
        )
        .child(
          btn(t, `inbox-upkeep-dismiss-${proposal.id}`, "Dismiss", {
            disabled: !canDismiss,
            px: 7,
            py: 3,
            textSize: 10,
            tooltip: "Dismiss this weekly memory upkeep digest without applying remaining changes",
            onClick: (_e, evCx) => dismissUpkeepCard(view, evCx, state, proposal),
          }),
        ),
    )
    .when(Boolean(proposal.summary), (el) =>
      el.child(div().text_size(11).text_color(t.muted).child(String(proposal.summary))),
    )
    .children(roles.map((r) => renderRoleRow(view, t, state, proposal, r)))
    .when(docRewrites.length > 0, (el) =>
      el
        .child(div().pt(2).text_size(10).font_semibold().text_color(t.dim).child("PROJECT DOC REWRITES (.agent/project/)"))
        .children(docRewrites.map((d) => renderDocRow(view, t, state, proposal, d))),
    );
}
