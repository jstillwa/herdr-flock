// Bulk and single target raw terminal send + active run stop helpers.

import { checking, closeOverlay, notify, props, terminals } from "herdr";
import { makeSleepOpts, parseJsonSafe, runHc } from "../../client_transport.js";
import { bumpDataVersion } from "../ui.js";
import {
  classifySendError,
  getIdentityContext,
  isCanonicalTerminal,
  normalizeTerminalAddress,
  partitionBulkTargets,
  truncateText,
} from "../helpers.js";
import { initProgressRows, runBoundedBatch } from "./bulk_progress.js";

function extractHcSendError(res) {
  const stderr = String(res?.stderr || "").trim();
  const stdout = String(res?.stdout || "").trim();
  for (const raw of [stderr, stdout]) {
    if (!raw) continue;
    const parsed = parseJsonSafe(raw);
    if (parsed && typeof parsed === "object") {
      const errObj = parsed.error && typeof parsed.error === "object" ? parsed.error : parsed;
      const msg = String(
        errObj.message || errObj.detail || (typeof errObj.error === "string" ? errObj.error : "") || "",
      ).trim();
      if (msg) return msg;
    }
  }
  return stderr || stdout || `hc send exited ${res?.code ?? "unknown"}`;
}

export function isDeadTerminalExitError(res, errMsg = "") {
  if (classifySendError(errMsg) === "dead") return true;
  for (const raw of [res?.stderr, res?.stdout]) {
    if (raw && classifySendError(String(raw)) === "dead") return true;
  }
  return false;
}

function isStoppableRunStatus(status) {
  return status === "running" || status === "starting";
}

export function resolveActiveRunIdsForTarget(item, state) {
  const snapRuns = Array.isArray(state?.runs) ? state.runs : [];
  const idCtx = getIdentityContext(state);
  const runIds = new Set();

  const explicitId = String(item?.target?.runId || item?.target?.run?.id || "").trim();
  if (explicitId) {
    const matched = snapRuns.find((r) => String(r?.id || "").trim() === explicitId);
    if (matched) {
      if (isStoppableRunStatus(matched.status)) {
        runIds.add(explicitId);
      }
    } else {
      const inlineStatus = String(item?.target?.run?.status || item?.target?.runStatus || "").trim();
      if (!inlineStatus || isStoppableRunStatus(inlineStatus)) {
        runIds.add(explicitId);
      }
    }
  }

  const addrCandidates = new Set();
  for (const raw of [item?.canonicalAddress, item?.address, item?.target?.canonicalAddress, item?.target?.address]) {
    const clean = String(raw || "").trim();
    if (!clean) continue;
    addrCandidates.add(clean);
    if (idCtx && !isCanonicalTerminal(clean)) {
      const norm = normalizeTerminalAddress(clean, idCtx);
      if (norm.ok && norm.canonical) addrCandidates.add(norm.canonical);
    }
  }

  if (addrCandidates.size > 0) {
    for (const r of snapRuns) {
      const rid = String(r?.id || "").trim();
      const rTerm = String(r?.terminal || "").trim();
      if (!rid || !rTerm || !isStoppableRunStatus(r.status)) continue;
      if (addrCandidates.has(rTerm)) {
        runIds.add(rid);
        continue;
      }
      if (idCtx && !isCanonicalTerminal(rTerm)) {
        const norm = normalizeTerminalAddress(rTerm, idCtx);
        if (norm.ok && norm.canonical && addrCandidates.has(norm.canonical)) {
          runIds.add(rid);
        }
      }
    }
  }

  return Array.from(runIds);
}

export async function stopActiveTargetRuns(view, item, state, reason, sleepOpts, opts = {}) {
  const client = view?.client;
  if (typeof client?.stopRun !== "function") return;
  const latestState = client.snapshot?.() || client.state || state;
  const runIds = resolveActiveRunIdsForTarget(item, latestState);
  if (runIds.length === 0) return;
  if (!opts?.skipLoadConfig && typeof client.loadConfig === "function") {
    await client.loadConfig(false).catch(() => null);
  }
  if (!client.hubToken) return;
  await Promise.allSettled(
    runIds.map((runId) => client.stopRun(runId, { reason }, sleepOpts).catch(() => null)),
  );
}

function notifySendSummary(results, cleanText, sent, failed, exclCount) {
  const totalCount = results.length;
  const problemSummary = results
    .filter((r) => !r.ok)
    .map((r) => `${r.name}: ${r.detail}`)
    .join("; ");
  const targetLabel = totalCount === 1
    ? results[0].name
    : `${totalCount} agents`;
  const preview = truncateText(cleanText, 64);
  if (failed === 0 && exclCount === 0) {
    notify({ title: `Sent to ${targetLabel}`, body: preview, level: "success" });
  } else if (sent > 0) {
    notify({
      title: `Sent to ${sent}/${totalCount} agents`,
      body: truncateText(problemSummary || preview, 140),
      level: "warning",
    });
  } else {
    notify({
      title: `Failed sending to ${targetLabel}`,
      body: truncateText(problemSummary || preview, 140),
      level: "error",
    });
  }
  return problemSummary;
}

export function sendRawToTargets(view, cx, targets, text, opts = {}) {
  const ov = view?.overlayState;
  if (checking() || !ov || ov.busy) return;
  const rawList = Array.isArray(targets) ? targets : [];
  const cleanText = String(text ?? "").trim();
  if (rawList.length === 0 || !cleanText) return;
  const isExitCmd = /^\/exit(?:\s|$)/i.test(cleanText);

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
    const sleepOpts = makeSleepOpts(asyncCx);
    let sent = 0;
    let failed = 0;
    try {
      if (isExitCmd && resolved.length > 0 && typeof view?.client?.loadConfig === "function") {
        await view.client.loadConfig(false).catch(() => null);
      }

      const sendOne = async (item, idx) => {
        const target = item.target;
        const sendAddr = item.hcTarget || target.address;
        results[idx] = { ...results[idx], status: "running", detail: "Sending..." };
        asyncCx.notify();
        let res = { code: 1, stdout: "", stderr: "" };
        try {
          res = await runHc(["send", "--", sendAddr, cleanText], sleepOpts);
        } catch (e) {
          res = { code: 1, stdout: "", stderr: String(e?.message || e) };
        }
        const ok = res?.code === 0;
        const rawErrMsg = ok ? "" : extractHcSendError(res);
        const isDeadExit = isExitCmd && !ok && isDeadTerminalExitError(res, rawErrMsg);
        const effOk = ok || isDeadExit;
        const errMsg = effOk ? "" : rawErrMsg;
        if (effOk) {
          sent += 1;
        } else {
          failed += 1;
        }
        results[idx] = {
          name: item.name,
          address: target.address || sendAddr,
          status: effOk ? "ok" : "failed",
          ok: effOk,
          detail: effOk ? (isDeadExit ? "Already exited" : "Sent") : errMsg,
        };
        asyncCx.notify();

        const postTasks = [];
        if (isExitCmd && effOk) {
          const client = view?.client;
          if (typeof client?.stopRun === "function") {
            const latestState = client.snapshot?.() || client.state || state;
            const runIds = resolveActiveRunIdsForTarget(item, latestState);
            if (runIds.length > 0 && client.hubToken) {
              for (const runId of runIds) {
                postTasks.push(
                  client.stopRun(runId, { reason: "stopped via /exit" }, sleepOpts).catch(() => null),
                );
              }
            }
          }
        }
        postTasks.push(
          view.client.logMessage({
            from_addr: "human",
            to_addr: target.address || sendAddr,
            to_agent: target.agentSlug || target.to_agent || "",
            project: target.project || "",
            kind: "note",
            mode: "steer",
            bead_id: target.beadId || "",
            run_id: target.runId || target.run?.id || "",
            body: cleanText,
            status: effOk ? "delivered" : "failed",
            last_error: errMsg,
          }, sleepOpts).catch(() => null),
        );
        await Promise.allSettled(postTasks);
      };

      if (opts.leadLast && resolved.length > 1) {
        await runBoundedBatch(resolved.slice(0, -1), 4, (item, idx) => sendOne(item, idx));
        await sendOne(resolved[resolved.length - 1], resolved.length - 1);
      } else {
        await runBoundedBatch(resolved, 4, (item, idx) => sendOne(item, idx));
      }

      const exclCount = excluded.length;
      const problemSummary = notifySendSummary(results, cleanText, sent, failed, exclCount);

      if (typeof view.refreshHubAfterMutation === "function") {
        void view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
      if ((opts.alwaysClose || (failed === 0 && exclCount === 0)) && ovId) {
        closed = true;
        closeOverlay(ovId);
      } else if (failed > 0 || exclCount > 0) {
        ov.error = problemSummary || `Failed sending to ${failed + exclCount} target(s)`;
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
