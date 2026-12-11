// Bulk exit confirmation overlay (confirm-bulk-exit).

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking, closeOverlay, notify, props, run, terminals } from "herdr";
import { makeSleepOpts, runHc } from "../../client_transport.js";
import { btn, bumpDataVersion } from "../ui.js";
import { partitionBulkTargets, removeSelectedAgents, truncateText } from "../helpers.js";
import { overlayShell } from "./shell.js";
import {
  countProgressDone,
  initProgressRows,
  renderBulkProgressRows,
  runBoundedBatch,
} from "./bulk_progress.js";
import { isDeadTerminalExitError, stopActiveTargetRuns } from "./terminal_dialogs.js";

export function executeBulkExit(view, cx, targets) {
  const ov = view?.overlayState;
  if (checking() || !ov || ov.busy) return;
  const rawList = Array.isArray(targets) ? targets : [];
  if (rawList.length === 0) return;

  const state = view?.client?.snapshot?.() || view?.client?.state || {};
  const allTerms = terminals() || [];
  const { resolved, excluded } = partitionBulkTargets(rawList, state, allTerms);

  const progress = initProgressRows(resolved, excluded, "Waiting...");
  ov.busy = true;
  ov.error = "";
  ov.results = null;
  ov.targetProgress = progress;
  cx.notify();

  cx.spawn(async (asyncCx) => {
    const sleepOpts = makeSleepOpts(asyncCx);
    const exitedKeys = new Set();
    try {
      await runBoundedBatch(resolved, 4, async (item, idx) => {
        progress[idx] = { ...progress[idx], status: "running", detail: "Exiting..." };
        asyncCx.notify();
        let shouldStopRuns = false;
        if (item.isLocal) {
          const killTarget = item.uiAddress || item.address;
          try {
            run("terminal.kill", { terminal: killTarget });
            if (item.address) exitedKeys.add(item.address);
            if (item.canonicalAddress) exitedKeys.add(item.canonicalAddress);
            progress[idx] = {
              name: item.name,
              address: item.address,
              status: "ok",
              ok: true,
              detail: "Exited via terminal.kill",
            };
          } catch (e) {
            progress[idx] = {
              name: item.name,
              address: item.address,
              status: "failed",
              ok: false,
              detail: String(e?.message || e || "terminal.kill failed"),
            };
          }
          shouldStopRuns = progress[idx].ok;
        } else {
          const hcTarget = item.hcTarget || item.address;
          let res = { code: 1, stdout: "", stderr: "" };
          try {
            res = await runHc(["kill", hcTarget], sleepOpts);
          } catch (e) {
            res = { code: 1, stdout: "", stderr: String(e?.message || e) };
          }
          const ok = res?.code === 0;
          const errMsg = ok
            ? ""
            : (res?.stderr || res?.stdout || `hc kill exited ${res?.code ?? "unknown"}`).trim();
          if (ok) {
            if (item.address) exitedKeys.add(item.address);
            if (item.canonicalAddress) exitedKeys.add(item.canonicalAddress);
          }
          progress[idx] = {
            name: item.name,
            address: item.address,
            status: ok ? "ok" : "failed",
            ok,
            detail: ok ? "Exited via hc kill" : errMsg,
          };
          shouldStopRuns = ok || isDeadTerminalExitError(res, errMsg);
        }
        if (shouldStopRuns) {
          await stopActiveTargetRuns(view, item, state, "stopped by operator", sleepOpts);
        }
        asyncCx.notify();
      });

      const results = [...progress];
      ov.results = results;
      if (exitedKeys.size > 0) {
        removeSelectedAgents(exitedKeys);
      }

      const okCount = results.filter((r) => r.status === "ok").length;
      const failCount = results.filter((r) => r.status === "failed").length;
      const exclCount = results.filter((r) => r.status === "excluded").length;
      const summaryBody = results
        .map((r) => `${r.name}: ${r.status === "ok" ? "exited" : r.detail}`)
        .join("; ");

      if (failCount === 0 && exclCount === 0) {
        notify({
          title: `Exited ${okCount} ${okCount === 1 ? "agent" : "agents"}`,
          body: truncateText(summaryBody, 140),
          level: "success",
        });
      } else if (okCount > 0) {
        notify({
          title: `Exited ${okCount}/${results.length} agents`,
          body: truncateText(summaryBody, 140),
          level: "warning",
        });
      } else {
        notify({
          title: `Failed exiting ${results.length} agents`,
          body: truncateText(summaryBody, 140),
          level: "error",
        });
      }
      if (failCount > 0 || exclCount > 0) {
        ov.error = results
          .filter((r) => !r.ok)
          .map((r) => `${r.name}: ${r.detail}`)
          .join("; ");
      }
      if (typeof view.refreshHubAfterMutation === "function") {
        void view.refreshHubAfterMutation(sleepOpts).catch(() => null);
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

export function initConfirmBulkExitOverlayState(_p, _cx, view) {
  view?.handle?.focus?.();
  return { kind: "confirm-bulk-exit", busy: false, error: "", results: null };
}

function renderBulkExitResultsView(view, t, results, p) {
  const okCount = results.filter((r) => r.status === "ok").length;
  const failCount = results.filter((r) => r.status === "failed").length;
  const exclCount = results.filter((r) => r.status === "excluded").length;
  const summaryText = `${okCount} exited, ${failCount} failed, ${exclCount} excluded`;
  const body = v_flex()
    .id("ov-bulk-exit-results-body").flex_1().min_h(0).gap(8)
    .child(div().id("ov-bulk-exit-results-summary").text_size(12).text_color(failCount > 0 ? t.blocked : (exclCount > 0 ? t.working : t.done)).child(summaryText))
    .child(
      v_flex()
        .id("ov-bulk-exit-results-list").flex_1().min_h(0).p(6).gap(4).rounded(7).bg(t.background).border_1().border_color(t.border).overflow_y_scrollbar()
        .children(
          results.map((r, idx) => {
            const badgeColor = r.status === "ok" ? t.done : (r.status === "excluded" ? t.working : t.blocked);
            const badgeLabel = r.status === "ok" ? "Exited" : (r.status === "excluded" ? "Excluded" : "Failed");
            return h_flex()
              .id(`ov-bulk-exit-result-${idx}`).flex_none().px(8).py(5).gap(8).items_center().rounded(6).bg(t.surface).border_1().border_color(t.border)
              .child(div().px(5).py(1).flex_none().rounded(4).bg(badgeColor + "22").text_size(10).font_semibold().text_color(badgeColor).child(badgeLabel))
              .child(div().min_w(80).truncate().text_size(12).font_semibold().child(r.name))
              .child(div().flex_1().min_w(0).truncate().text_size(10.5).text_color(r.ok ? t.dim : badgeColor).child(r.detail));
          }),
        ),
    );
  const footer = h_flex()
    .flex_none().justify_end()
    .child(btn(t, "ov-bulk-exit-close", "Close", { primary: true, px: 10, py: 5, textSize: 11, tooltip: "Close bulk exit results dialog", onClick: () => p.overlay && closeOverlay(p.overlay) }));
  return overlayShell(view, t, `Exit results (${results.length} agents)`, body, footer);
}

export function renderConfirmBulkExitOverlay(view, _cx, t, state, ov) {
  const p = props() || {};
  const targets = Array.isArray(p.targets) ? p.targets : [];
  const results = Array.isArray(ov.results) ? ov.results : null;
  if (results) {
    return renderBulkExitResultsView(view, t, results, p);
  }

  const { resolved, excluded } = partitionBulkTargets(targets, state, terminals() || []);
  const previewRows = [
    ...resolved.map((item) => ({
      name: item.name,
      address: item.address,
      tag: item.isLocal ? "Local" : "Remote",
      tagColor: item.isLocal ? t.accent : t.muted,
      detail: item.isLocal ? "terminal.kill" : "hc kill",
    })),
    ...excluded.map((item) => ({
      name: item.name,
      address: item.address || "",
      tag: "Excluded",
      tagColor: t.working,
      detail: item.reason,
    })),
  ];

  const liveProgress = Array.isArray(ov.targetProgress) ? ov.targetProgress : [];
  const progCounts = countProgressDone(liveProgress);
  const progressBox = ov.busy && liveProgress.length > 0
    ? renderBulkProgressRows(t, "ov-bulk-exit-progress", liveProgress, {
        rowPrefix: "ov-bulk-exit-progress-row",
        activeLabel: "Exiting...",
        okLabel: "Exited",
        maxH: 150,
      })
    : null;

  const body = v_flex()
    .id("ov-bulk-exit-body")
    .flex_1()
    .min_h(0)
    .gap(8)
    .child(
      div()
        .text_size(12)
        .text_color(t.muted)
        .child(
          excluded.length > 0
            ? `Exits ${resolved.length} resolved agent(s); ${excluded.length} unresolved target(s) will be excluded.`
            : `Exits ${resolved.length} selected agent(s) (local via terminal.kill, remote via hc kill).`,
        ),
    )
    .when(Boolean(progressBox), (el) => el.child(progressBox))
    .when(!progressBox, (el) =>
      el.child(
        v_flex()
          .id("ov-bulk-exit-list")
          .flex_1()
          .min_h(0)
          .p(6)
          .gap(4)
          .rounded(7)
          .bg(t.background)
          .border_1()
          .border_color(t.border)
          .overflow_y_scrollbar()
          .children(
            previewRows.map((item, idx) =>
              h_flex()
                .id(`ov-bulk-exit-row-${idx}`)
                .flex_none()
                .px(8)
                .py(5)
                .gap(8)
                .items_center()
                .rounded(6)
                .bg(t.surface)
                .border_1()
                .border_color(t.border)
                .child(
                  div()
                    .px(5)
                    .py(1)
                    .flex_none()
                    .rounded(4)
                    .bg(item.tagColor + "22")
                    .text_size(10)
                    .font_semibold()
                    .text_color(item.tagColor)
                    .child(item.tag),
                )
                .child(
                  div()
                    .flex_1()
                    .min_w(0)
                    .truncate()
                    .text_size(12)
                    .font_semibold()
                    .child(item.name),
                )
                .child(
                  div()
                    .flex_none()
                    .text_size(10.5)
                    .text_color(item.tag === "Excluded" ? t.working : t.dim)
                    .child(item.tag === "Excluded" ? item.detail : (item.address || item.detail)),
                ),
            ),
          ),
      ),
    )
    .when(Boolean(ov.error), (el) =>
      el.child(div().p(8).rounded(6).bg(t.blocked + "18").text_size(11.5).text_color(t.blocked).child(ov.error)),
    );

  const footer = h_flex()
    .flex_none()
    .justify_end()
    .gap(8)
    .child(
      btn(t, "ov-bulk-exit-cancel", "Cancel", {
        px: 9,
        py: 4,
        textSize: 11,
        tooltip: "Close dialog without exiting agents",
        onClick: () => p.overlay && closeOverlay(p.overlay),
      }),
    )
    .child(
      btn(
        t,
        "ov-bulk-exit-confirm",
        ov.busy
          ? `Exiting ${progCounts.done}/${progCounts.total || resolved.length}...`
          : `Exit ${resolved.length} ${resolved.length === 1 ? "agent" : "agents"}`,
        {
          danger: true,
          disabled: ov.busy || resolved.length === 0,
          icon: ov.busy ? "spinner" : null,
          px: 10,
          py: 5,
          textSize: 11.5,
          tooltip: "Exit all listed resolved agents",
          onClick: (_e, evCx) => executeBulkExit(view, evCx, targets),
        },
      ),
    );

  return overlayShell(view, t, `Exit ${targets.length} ${targets.length === 1 ? "agent" : "agents"}?`, body, footer);
}
