// Batch steering overlay routing multi-select agent messages and commands through `team send` (FIFO queue-safe).

import { div } from "gpui-kit";
import { v_flex, h_flex, Input, InputState } from "gpui-base";
import { checking, closeOverlay, notify, openOverlay, props, terminals } from "herdr";
import { btn, bindField, bumpDataVersion } from "../ui.js";
import { partitionBulkTargets, truncateText } from "../helpers.js";
import { overlayShell } from "./shell.js";
import {
  countProgressDone,
  initProgressRows,
  renderBulkProgressRows,
  runBoundedBatch,
} from "./bulk_progress.js";

export function sendBatchViaTeamSend(view, cx, targets, text, opts = {}) {
  const ov = view?.overlayState;
  if (checking() || !ov || ov.busy) return;
  const rawList = Array.isArray(targets) ? targets : [];
  const cleanText = String(text ?? "").trim();
  if (rawList.length === 0 || !cleanText) return;

  const mode = opts.mode === "steer" ? "steer" : "send";
  const state = view?.client?.snapshot?.() || view?.client?.state || {};
  const allTerms = terminals() || [];
  const { resolved, excluded } = partitionBulkTargets(rawList, state, allTerms);

  const ovId = opts.overlayId ?? props()?.overlay;
  const results = initProgressRows(resolved, excluded, "Waiting...");
  ov.busy = true;
  ov.error = "";
  ov.results = results;
  cx.notify();

  let closed = false;
  cx.spawn(async (asyncCx) => {
    let okCount = 0;
    let queuedCount = 0;
    let failedCount = 0;
    try {
      await runBoundedBatch(resolved, 4, async (item, idx) => {
        const target = item.target;
        const sendAddr = item.hcTarget || target.address;
        results[idx] = {
          ...results[idx],
          status: "running",
          detail: mode === "steer" ? "Steering..." : "Sending...",
        };
        asyncCx.notify();

        const cliArgs = [
          "send",
          sendAddr,
          cleanText,
          "--mode",
          mode,
          "--kind",
          "note",
          "--from",
          "human",
          "--json",
        ];
        if (target.beadId) cliArgs.push("--bead", String(target.beadId));
        if (target.project) cliArgs.push("--project", String(target.project));

        let res = { ok: false, error: "team send failed", data: null };
        try {
          res = await view.client.runTeamCli(cliArgs);
        } catch (e) {
          res = { ok: false, error: String(e?.message || e), data: null };
        }

        const isOk = Boolean(res?.ok);
        const isQueued = Boolean(isOk && res?.data?.queued);
        if (isOk) {
          okCount += 1;
          if (isQueued) queuedCount += 1;
        } else {
          failedCount += 1;
        }
        const detail = isOk
          ? (isQueued
            ? `Queued FIFO${res?.data?.message_id ? ` (${res.data.message_id})` : ""}`
            : (mode === "steer" ? "Steered" : "Delivered"))
          : String(res?.error || "team send failed").trim();

        results[idx] = {
          name: item.name,
          address: target.address || sendAddr,
          status: !isOk ? "failed" : (isQueued ? "queued" : "ok"),
          ok: isOk,
          queued: isQueued,
          detail,
        };
        asyncCx.notify();
      });

      const exclCount = excluded.length;
      const totalCount = results.length;
      const problemSummary = results
        .filter((r) => !r.ok)
        .map((r) => `${r.name}: ${r.detail}`)
        .join("; ");
      const preview = truncateText(cleanText, 64);

      if (failedCount === 0 && exclCount === 0) {
        const verb = queuedCount === okCount && okCount > 0
          ? "Queued"
          : (queuedCount > 0 ? `Sent (${queuedCount} queued)` : (mode === "steer" ? "Steered" : "Sent"));
        notify({
          title: `${verb} to ${totalCount} ${totalCount === 1 ? "agent" : "agents"}`,
          body: preview,
          level: "success",
        });
      } else if (okCount > 0) {
        notify({
          title: `Sent to ${okCount}/${totalCount} agents`,
          body: truncateText(problemSummary || preview, 140),
          level: "warning",
        });
      } else {
        notify({
          title: `Failed sending to ${totalCount} ${totalCount === 1 ? "agent" : "agents"}`,
          body: truncateText(problemSummary || preview, 140),
          level: "error",
        });
      }

      if (typeof view.refreshHubAfterMutation === "function") {
        void view.refreshHubAfterMutation().catch(() => null);
      } else {
        view.bumpRefresh();
      }
      if (opts.alwaysClose && failedCount === 0 && exclCount === 0 && ovId) {
        closed = true;
        closeOverlay(ovId);
      } else if (failedCount > 0 || exclCount > 0) {
        ov.error = problemSummary || `Failed sending to ${failedCount + exclCount} target(s)`;
      }
    } catch (e) {
      ov.error = String(e?.message || e);
    } finally {
      ov.busy = false;
      bumpDataVersion();
      if (!closed) asyncCx.notify();
    }
  });
}

export function reassignBatchViaTeamAssign(view, cx, targets, beadId, opts = {}) {
  const ov = view?.overlayState;
  if (checking() || !ov || ov.busy) return;
  const rawList = Array.isArray(targets) ? targets : [];
  const cleanBead = String(beadId || "").trim();
  if (rawList.length === 0 || !cleanBead) return;

  const mode = opts.mode === "steer" ? "steer" : "send";
  const state = view?.client?.snapshot?.() || view?.client?.state || {};
  const allTerms = terminals() || [];
  const { resolved, excluded } = partitionBulkTargets(rawList, state, allTerms);

  const results = initProgressRows(resolved, excluded, "Waiting...");
  ov.busy = true;
  ov.error = "";
  ov.results = results;
  cx.notify();

  cx.spawn(async (asyncCx) => {
    let okCount = 0;
    let failedCount = 0;
    try {
      await runBoundedBatch(resolved, 4, async (item, idx) => {
        const target = item.target;
        const slug = String(target.agentSlug || "").trim();
        if (!slug) {
          results[idx] = {
            name: item.name,
            address: target.address || "",
            status: "excluded",
            ok: false,
            queued: false,
            detail: "Missing agent profile slug for team assign",
          };
          asyncCx.notify();
          return;
        }
        results[idx] = { ...results[idx], status: "running", detail: `Assigning ${cleanBead}...` };
        asyncCx.notify();
        const cliArgs = ["assign", slug, cleanBead, "--mode", mode, "--json"];
        if (target.project) cliArgs.push("--project", String(target.project));
        let res = { ok: false, error: "team assign failed", data: null };
        try {
          res = await view.client.runTeamCli(cliArgs);
        } catch (e) {
          res = { ok: false, error: String(e?.message || e), data: null };
        }
        const isOk = Boolean(res?.ok);
        const isQueued = Boolean(isOk && res?.data?.queued);
        if (isOk) okCount += 1;
        else failedCount += 1;
        results[idx] = {
          name: item.name,
          address: target.address || "",
          status: !isOk ? "failed" : (isQueued ? "queued" : "ok"),
          ok: isOk,
          queued: isQueued,
          detail: isOk
            ? (isQueued ? `Queued assign ${cleanBead}` : `Assigned ${cleanBead}`)
            : String(res?.error || "team assign failed").trim(),
        };
        asyncCx.notify();
      });
      const exclCount = results.filter((r) => r.status === "excluded").length;
      if (failedCount === 0 && exclCount === 0) {
        notify({
          title: `Reassigned ${cleanBead} to ${okCount} ${okCount === 1 ? "agent" : "agents"}`,
          level: "success",
        });
      } else {
        ov.error = results
          .filter((r) => !r.ok)
          .map((r) => `${r.name}: ${r.detail}`)
          .join("; ");
      }
      if (typeof view.refreshHubAfterMutation === "function") {
        void view.refreshHubAfterMutation().catch(() => null);
      } else {
        view.bumpRefresh();
      }
    } catch (e) {
      ov.error = String(e?.message || e);
    } finally {
      ov.busy = false;
      bumpDataVersion();
      asyncCx.notify();
    }
  });
}

export function initBatchSteerOverlayState(_p, _cx, view) {
  const ov = {
    kind: "batch-steer",
    mode: "send",
    msgText: "",
    reassignBeadText: "",
    busy: false,
    error: "",
    results: null,
  };
  ov.msgInput = bindField(
    ov,
    "msgText",
    InputState.new({
      value: "",
      placeholder: "Message or /command to send via team send (queues FIFO if busy)...",
    }),
  );
  ov.msgInput.on("submit", (_e, evCx) => {
    const p = props() || {};
    const targets = Array.isArray(p.targets) ? p.targets : [];
    sendBatchViaTeamSend(view, evCx, targets, ov.msgText, {
      mode: ov.mode,
      overlayId: p.overlay,
      alwaysClose: false,
    });
  });
  ov.reassignInput = bindField(
    ov,
    "reassignBeadText",
    InputState.new({
      value: "",
      placeholder: "Bead ID (optional reassign)...",
    }),
  );
  ov.msgInput.focus();
  return ov;
}

function renderBatchModeBtn(t, ov, id, mode, label, tip) {
  const active = (ov.mode || "send") === mode;
  return div()
    .id(id)
    .px(8)
    .py(3)
    .rounded(5)
    .text_size(11)
    .font_medium()
    .tooltip(tip)
    .cursor_pointer()
    .when(active, (el) => el.bg(t.selected).text_color(t.foreground))
    .when(!active, (el) => el.text_color(t.muted).hover((s) => s.text_color(t.foreground)))
    .on_click((_e, evCx) => {
      ov.mode = mode;
      evCx.notify();
    })
    .child(label);
}

function renderBatchRecipientsList(t, targets, resolved, excluded) {
  return v_flex()
    .id("ov-batch-recipients")
    .max_h(120)
    .p(6)
    .gap(3)
    .rounded(7)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .overflow_y_scrollbar()
    .when(targets.length === 0, (el) =>
      el.child(div().text_size(11).text_color(t.dim).child("No agents selected.")),
    )
    .children([
      ...resolved.map((item, idx) => {
        const tgt = item.target || {};
        return h_flex()
          .id(`ov-batch-recipient-${idx}`)
          .gap(6)
          .items_center()
          .text_size(11)
          .child(
            div()
              .px(5)
              .py(1)
              .rounded(4)
              .bg(t.done + "20")
              .text_size(9.5)
              .font_semibold()
              .text_color(t.done)
              .child("Ready"),
          )
          .child(div().font_semibold().text_color(t.foreground).child(item.name))
          .when(Boolean(tgt.machine), (el) =>
            el.child(div().text_size(10).text_color(t.muted).child(tgt.machine)),
          )
          .when(Boolean(tgt.beadId), (el) =>
            el.child(div().text_size(10).text_color(t.accent).child(tgt.beadId)),
          )
          .child(div().flex_1().min_w(0).truncate().text_size(10).text_color(t.dim).child(item.hcTarget));
      }),
      ...excluded.map((item, idx) =>
        h_flex()
          .id(`ov-batch-excluded-${idx}`)
          .gap(6)
          .items_center()
          .text_size(11)
          .child(
            div()
              .px(5)
              .py(1)
              .rounded(4)
              .bg(t.working + "20")
              .text_size(9.5)
              .font_semibold()
              .text_color(t.working)
              .child("Excluded"),
          )
          .child(div().font_semibold().text_color(t.foreground).child(item.name))
          .child(div().flex_1().min_w(0).truncate().text_size(10).text_color(t.working).child(item.reason)),
      ),
    ]);
}

function renderBatchSteerFooter(view, t, ov, ovId, targets, resolved, results, canSend, prog) {
  return h_flex()
    .flex_none()
    .justify_between()
    .gap(8)
    .child(
      btn(t, "ov-batch-steer-stop", "Stop all...", {
        danger: true,
        disabled: ov.busy || targets.length === 0,
        px: 9,
        py: 4,
        textSize: 11,
        tooltip: "Open batch exit confirmation for selected agents",
        onClick: () => {
          if (ovId) closeOverlay(ovId);
          openOverlay({
            mod: "team",
            kind: "dialog",
            width: 500,
            height: 360,
            props: {
              role: "overlay",
              overlayKind: "confirm-bulk-exit",
              targets,
            },
          });
        },
      }),
    )
    .child(
      h_flex()
        .gap(8)
        .child(
          btn(t, "ov-batch-steer-cancel", results.length > 0 ? "Done" : "Cancel", {
            px: 9,
            py: 4,
            textSize: 11,
            tooltip: "Close batch steering dialog",
            onClick: () => ovId && closeOverlay(ovId),
          }),
        )
        .child(
          btn(
            t,
            "ov-batch-steer-send",
            ov.busy
              ? `Sending ${prog.done}/${prog.total || resolved.length}...`
              : ((ov.mode || "send") === "steer"
                ? `Steer ${resolved.length}`
                : `Send to ${resolved.length}`),
            {
              primary: true,
              disabled: !canSend,
              icon: ov.busy ? "spinner" : null,
              px: 10,
              py: 4,
              textSize: 11,
              tooltip: "Dispatch message to resolved targets via team send",
              onClick: (_e, evCx) =>
                sendBatchViaTeamSend(view, evCx, targets, ov.msgText, {
                  mode: ov.mode,
                  overlayId: ovId,
                  alwaysClose: false,
                }),
            },
          ),
        ),
    );
}

export function renderBatchSteerOverlay(view, _cx, t, state, ov) {
  const p = props() || {};
  const ovId = p.overlay;
  const targets = Array.isArray(p.targets) ? p.targets : [];
  const { resolved, excluded } = partitionBulkTargets(targets, state, terminals() || []);
  const chips = ["/compact", "/conclude-task", "/status"];
  const canSend = Boolean((ov.msgText || "").trim() && !ov.busy && resolved.length > 0);
  const canReassign = Boolean((ov.reassignBeadText || "").trim() && !ov.busy && resolved.length > 0);
  const results = Array.isArray(ov.results) ? ov.results : [];
  const prog = countProgressDone(results);
  const progressBox = renderBulkProgressRows(t, "ov-batch-steer-results", results, {
    rowPrefix: "ov-batch-steer-result",
    activeLabel: (ov.mode || "send") === "steer" ? "Steering..." : "Sending...",
    okLabel: "Sent",
    maxH: 130,
  });

  const body = v_flex()
    .id("ov-batch-steer-body")
    .flex_1()
    .min_h(0)
    .gap(8)
    .child(
      h_flex()
        .gap(8)
        .items_center()
        .child(
          div()
            .text_size(11.5)
            .font_semibold()
            .text_color(t.muted)
            .child(`Recipients: ${resolved.length} ready${excluded.length > 0 ? `, ${excluded.length} excluded` : ""}`),
        )
        .child(div().flex_1())
        .child(
          h_flex()
            .p(2)
            .gap(2)
            .rounded(6)
            .bg(t.background)
            .border_1()
            .border_color(t.border)
            .child(renderBatchModeBtn(t, ov, "ov-batch-mode-send", "send", "Queue (FIFO)", "Send via team send --mode send (queues FIFO if busy)"))
            .child(renderBatchModeBtn(t, ov, "ov-batch-mode-steer", "steer", "Steer now", "Send via team send --mode steer (interrupt/inject immediately)")),
        ),
    )
    .child(renderBatchRecipientsList(t, targets, resolved, excluded))
    .child(
      div()
        .id("ov-batch-steer-input-wrap")
        .h(34)
        .px(10)
        .flex()
        .items_center()
        .rounded(7)
        .border_1()
        .border_color(t.input)
        .bg(t.background)
        .child(Input.new(ov.msgInput).flex_1().min_w(0).text_size(12.5).text_color(t.foreground)),
    )
    .child(
      h_flex()
        .flex_wrap()
        .gap(5)
        .items_center()
        .children(
          chips.map((chip, idx) =>
            div()
              .id(`ov-batch-chip-${idx}`)
              .px(7)
              .py(3)
              .rounded(5)
              .border_1()
              .border_color(t.border)
              .bg(t.surface)
              .text_size(11)
              .text_color(t.muted)
              .tooltip(`Insert ${chip} into batch message`)
              .cursor_pointer()
              .hover((s) => s.bg(t.hover).text_color(t.foreground).border_color(t.accent))
              .on_click((_e, evCx) => {
                ov.msgText = chip;
                ov.msgInput.set_value(chip);
                ov.msgInput.focus();
                evCx.notify();
              })
              .child(chip),
          ),
        ),
    )
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(
          div()
            .id("ov-batch-reassign-wrap")
            .flex_1()
            .min_w(0)
            .h(28)
            .px(8)
            .flex()
            .items_center()
            .rounded(6)
            .border_1()
            .border_color(t.input)
            .bg(t.background)
            .child(Input.new(ov.reassignInput).flex_1().min_w(0).text_size(11.5).text_color(t.foreground)),
        )
        .child(
          btn(t, "ov-batch-reassign-btn", "Reassign bead", {
            disabled: !canReassign,
            px: 8,
            py: 4,
            textSize: 11,
            tooltip: "Delegate entered bead ID to selected agent profile(s) via team assign",
            onClick: (_e, evCx) =>
              reassignBatchViaTeamAssign(view, evCx, targets, ov.reassignBeadText, { mode: ov.mode }),
          }),
        ),
    )
    .when(Boolean(progressBox), (el) => el.child(progressBox))
    .when(Boolean(ov.error), (el) =>
      el.child(
        div()
          .id("ov-batch-steer-error")
          .p(7)
          .rounded(6)
          .bg(t.blocked + "18")
          .text_size(11)
          .text_color(t.blocked)
          .child(ov.error),
      ),
    );

  const footer = renderBatchSteerFooter(view, t, ov, ovId, targets, resolved, results, canSend, prog);
  return overlayShell(view, t, `Batch Steer (${targets.length} selected)`, body, footer);
}
