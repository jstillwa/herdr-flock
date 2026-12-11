// Machine, project, and offline-preflight collection helpers.

import { machines, notify } from "herdr";
import { SENTINELS } from "../../constants.js";
import {
  clearPendingOverlay,
  commitOverlayInState,
  runOptimistic,
  spliceBeadIntoState,
} from "../../client_optimistic.js";
import { isCanonicalMachine, routeForCanonicalMachine } from "./queue.js";

export const PROJECT_SLUG_RE = /^[a-z0-9-]{1,64}$/;

export function validateProjectSlug(project, { allowEmpty = false } = {}) {
  if (project === null || project === undefined) {
    if (allowEmpty) return "";
    throw new Error("Invalid project slug '' (must match ^[a-z0-9-]{1,64}$)");
  }
  if (typeof project !== "string") {
    throw new Error(`Invalid project slug '${String(project)}' (must be a string)`);
  }
  const cleaned = project.trim();
  if (!cleaned) {
    if (allowEmpty) return "";
    throw new Error("Invalid project slug '' (must match ^[a-z0-9-]{1,64}$)");
  }
  if (!PROJECT_SLUG_RE.test(cleaned)) {
    throw new Error(`Invalid project slug '${cleaned}' (must match ^[a-z0-9-]{1,64}$)`);
  }
  return cleaned;
}

export function isValidProjectSlug(project, { allowEmpty = false } = {}) {
  try {
    validateProjectSlug(project, { allowEmpty });
    return true;
  } catch {
    return false;
  }
}

export function computeProjectLabelPatch(existingLabels, project) {
  const cleanProj = validateProjectSlug(project, { allowEmpty: true });
  const targetLabel = cleanProj ? `project:${cleanProj}` : "";
  const seenExisting = new Set();
  const removeLabels = [];
  const seenRemove = new Set();
  for (const raw of Array.isArray(existingLabels) ? existingLabels : []) {
    const lbl = String(raw || "").trim();
    if (!lbl) continue;
    seenExisting.add(lbl);
    if (lbl.startsWith("project:") && lbl !== targetLabel && !seenRemove.has(lbl)) {
      seenRemove.add(lbl);
      removeLabels.push(lbl);
    }
  }
  const addLabels = targetLabel && !seenExisting.has(targetLabel) ? [targetLabel] : [];
  return { project: cleanProj, targetLabel, addLabels, removeLabels };
}

export function findBeadChildren(bead, allBeads = [], detail = null) {
  if (!bead || !bead.id) return [];
  const parentId = String(bead.id);
  const prefix = `${parentId}.`;
  const byId = new Map();
  for (const c of Array.isArray(allBeads) ? allBeads : []) {
    if (!c?.id || c.id === parentId) continue;
    if (c.parent_id === parentId || c.parent === parentId || String(c.id).startsWith(prefix)) {
      byId.set(c.id, c);
    }
  }
  for (const dep of Array.isArray(detail?.dependents) ? detail.dependents : []) {
    const depType = dep?.dependency_type || dep?.type || "";
    if (depType !== "parent-child") continue;
    const item = dep?.issue && typeof dep.issue === "object" ? dep.issue : dep;
    const cid = String(item?.id || dep?.issue_id || "").trim();
    if (!cid || cid === parentId || byId.has(cid)) continue;
    byId.set(
      cid,
      item && item.id
        ? item
        : {
            id: cid,
            title: dep?.title || cid,
            status: dep?.status || "open",
            ...(Array.isArray(dep?.labels) ? { labels: dep.labels } : {}),
          },
    );
  }
  return Array.from(byId.values()).sort((a, b) => String(a.id).localeCompare(String(b.id)));
}

export function applyOptimisticBeadProject(bead, project) {
  if (!bead) return bead;
  const cleanProj = validateProjectSlug(project, { allowEmpty: true });
  const targetLabel = cleanProj ? `project:${cleanProj}` : "";
  const nextLabels = (Array.isArray(bead.labels) ? bead.labels : []).filter(
    (l) => !String(l || "").startsWith("project:"),
  );
  if (targetLabel && !nextLabels.includes(targetLabel)) {
    nextLabels.push(targetLabel);
  }
  return { ...bead, labels: nextLabels };
}

export function beadMatchesProjectLabel(bead, project) {
  if (!bead) return false;
  const cleanProj = validateProjectSlug(project, { allowEmpty: true });
  const labels = Array.isArray(bead.labels) ? bead.labels : [];
  const projLabels = labels.filter((l) => String(l || "").startsWith("project:"));
  if (!cleanProj) return projLabels.length === 0;
  return projLabels.length === 1 && projLabels[0] === `project:${cleanProj}`;
}

export async function applyBeadProjectMutation(client, beadOrId, project, opts = {}) {
  const cleanProj = validateProjectSlug(project, { allowEmpty: true });
  const isObj = Boolean(beadOrId && typeof beadOrId === "object");
  const id = String(isObj ? beadOrId.id : beadOrId || "").trim();
  if (!id) throw new Error("Missing bead id");
  const baseBead = isObj && Array.isArray(beadOrId.labels)
    ? beadOrId
    : await client.getBeadDetail(id, opts);
  const { addLabels, removeLabels } = computeProjectLabelPatch(baseBead?.labels, cleanProj);
  let updated = baseBead;
  if (addLabels.length > 0 || removeLabels.length > 0) {
    const patch = {};
    if (addLabels.length > 0) patch.add_labels = addLabels;
    if (removeLabels.length > 0) patch.remove_labels = removeLabels;
    updated = await client.updateBead(id, patch, opts);
  }
  const nextLabels = Array.isArray(updated?.labels)
    ? updated.labels
    : [
        ...(Array.isArray(baseBead?.labels) ? baseBead.labels : []).filter((l) => !removeLabels.includes(l)),
        ...addLabels,
      ];
  if (Array.isArray(client.state?.beads)) {
    const idx = client.state.beads.findIndex((b) => b?.id === id);
    if (idx >= 0) client.state.beads[idx] = { ...client.state.beads[idx], labels: nextLabels };
  }
  const updatedBeads = { [id]: updated && updated.id ? updated : { ...(baseBead || {}), id, labels: nextLabels } };
  const errors = [];
  if (Array.isArray(opts?.children) && opts.children.length > 0) {
    const seen = new Set([id]);
    const childTargets = [];
    for (const child of opts.children) {
      const cid = String(typeof child === "string" ? child : child?.id || "").trim();
      if (cid && !seen.has(cid)) {
        seen.add(cid);
        childTargets.push({ child, cid });
      }
    }
    const batchSize = Math.max(1, Number(opts.concurrency) || 6);
    for (let i = 0; i < childTargets.length; i += batchSize) {
      const batch = childTargets.slice(i, i + batchSize);
      const settled = await Promise.allSettled(
        batch.map(({ child }) =>
          applyBeadProjectMutation(client, child, cleanProj, { ...opts, children: undefined, collectResults: false }),
        ),
      );
      for (let j = 0; j < settled.length; j++) {
        const { cid } = batch[j];
        const res = settled[j];
        if (res.status === "fulfilled") {
          if (res.value && res.value.id) updatedBeads[res.value.id] = res.value;
        } else {
          errors.push({
            id: cid,
            error: String(res.reason?.detail || res.reason?.message || res.reason || "project update failed"),
          });
        }
      }
    }
  }
  client.localMutationSeq = (client.localMutationSeq || 0) + 1;
  if (opts?.collectResults) {
    return { updated, updatedBeads, errors };
  }
  if (errors.length > 0) {
    throw new Error(errors.map((e) => `${e.id}: ${e.error}`).join("; "));
  }
  return updated;
}

export function runOptimisticBeadProject(view, evCx, ov, {
  bead,
  children = [],
  targetProject,
  successMsg = "",
  closeOnApply = null,
  notifyOnResult = false,
  onSuccess = null,
}) {
  const beadId = String(bead?.id || "").trim();
  if (!beadId || !view?.client) return false;
  const cleanTarget = validateProjectSlug(targetProject, { allowEmpty: true });
  const targetBeads = [bead];
  const seen = new Set([beadId]);
  for (const c of Array.isArray(children) ? children : []) {
    const cid = String(c?.id || "").trim();
    if (cid && !seen.has(cid)) {
      seen.add(cid);
      targetBeads.push(c);
    }
  }
  const mutationSeq = (ov.detailSeq = (ov.detailSeq || 0) + 1);
  return runOptimistic(view, evCx, {
    entities: targetBeads.map((b) => ({
      entityType: "bead",
      entityId: b.id,
      apply: (cur) => applyOptimisticBeadProject(cur, cleanTarget),
      matchesServer: (cur) => beadMatchesProjectLabel(cur, cleanTarget),
    })),
    detachOnBgHost: true,
    skipFinallyNotify: true,
    errorTarget: ov,
    errorKey: "error",
    statusKey: "status",
    notifyOnError: (errMsg) => ({
      title: `Failed to set project for ${beadId}`,
      body: errMsg,
      level: "error",
    }),
    onOptimisticApplied: () => {
      if (typeof closeOnApply === "function") closeOnApply();
    },
    mutate: (sleepOpts) =>
      view.client.setBeadProject(bead, cleanTarget, {
        ...sleepOpts,
        children: targetBeads.slice(1),
        collectResults: true,
      }),
    onSuccess: async ({ result, registered }) => {
      const errors = Array.isArray(result?.errors) ? result.errors : [];
      const errorIds = new Set(errors.map((e) => e?.id).filter(Boolean));
      const updatedBeads = result?.updatedBeads && typeof result.updatedBeads === "object"
        ? result.updatedBeads
        : {};
      for (const { spec, token } of registered) {
        if (errorIds.has(spec.entityId)) {
          clearPendingOverlay(view.client, "bead", spec.entityId, token);
        } else {
          const fresh = updatedBeads[spec.entityId];
          if (fresh && fresh.id) {
            spliceBeadIntoState(view.client, fresh);
          } else {
            commitOverlayInState(view.client, spec, token);
          }
          clearPendingOverlay(view.client, "bead", spec.entityId, token);
        }
      }
      const parentUpdated = updatedBeads[beadId] || result?.updated;
      if (ov.detailSeq === mutationSeq && parentUpdated && parentUpdated.id === beadId && ov.beadDetail?.id === beadId) {
        ov.beadDetail = { ...ov.beadDetail, ...parentUpdated };
      }
      if (errors.length > 0) {
        const errText = `${errors.length} child update(s) failed: ${errors[0]?.error || "unknown error"}`;
        ov.error = errText;
        notify({
          title: `Updated ${beadId} (partial child failure)`,
          body: errText,
          level: "warning",
        });
      } else {
        if (successMsg) ov.status = successMsg;
        if (notifyOnResult) {
          notify({
            title: "Updated project",
            body: `${beadId} -> ${cleanTarget || "(none)"}${targetBeads.length > 1 ? ` (+${targetBeads.length - 1} children)` : ""}`,
            level: "success",
          });
        }
        if (typeof onSuccess === "function") onSuccess(cleanTarget);
      }
    },
  });
}

export function collectMachines(connectedMachines, cards) {
  const out = [SENTINELS.FILTER_ALL, "local"];
  const seen = new Set(out);
  for (const m of connectedMachines || []) {
    if (m?.name && !seen.has(m.name)) {
      seen.add(m.name);
      out.push(m.name);
    }
  }
  for (const c of cards || []) {
    if (c?.machine && !seen.has(c.machine)) {
      seen.add(c.machine);
      out.push(c.machine);
    }
  }
  return out;
}

export function collectMachineChoices(state, extra = [], includeUnset = false) {
  const out = [];
  const seen = new Set();
  const add = (name) => {
    const clean = String(name || "").trim();
    if (!clean || seen.has(clean)) return;
    seen.add(clean);
    out.push(clean);
  };
  for (const m of machines() || []) {
    if (typeof m === "string") add(m);
    else if (m?.name) add(m.name);
  }
  add(state?.config?.default_machine);
  for (const x of extra || []) {
    add(x);
  }
  add("local");
  if (includeUnset) out.push("");
  return out;
}

export function collectProjects(state, allTerminals = []) {
  const out = new Set();
  const addSlug = (val) => {
    const s = String(val || "").trim();
    if (!s || s === "global" || s === SENTINELS.FILTER_ALL) return;
    out.add(s);
  };
  for (const tm of state?.teams || []) {
    addSlug(tm?.project);
  }
  for (const b of state?.beads || []) {
    for (const lbl of Array.isArray(b?.labels) ? b.labels : []) {
      if (typeof lbl === "string" && lbl.startsWith("project:")) {
        addSlug(lbl.slice("project:".length));
      }
    }
  }
  for (const r of state?.runs || []) {
    addSlug(r?.project);
  }
  for (const term of allTerminals || []) {
    addSlug(term?.labels?.["team.project"]);
  }
  return Array.from(out).sort();
}

export function collectActiveAgentProjects(cards = []) {
  const out = new Set();
  for (const card of cards || []) {
    const s = String(card?.project || "").trim();
    if (!s || s === "global" || s === SENTINELS.FILTER_ALL) continue;
    out.add(s);
  }
  return Array.from(out).sort();
}

export function isMachineOffline(machine, connectedMachines, identityCtx = null) {
  if (!machine || machine === "local") return false;
  let targetAlias = machine;
  if (isCanonicalMachine(machine)) {
    const route = routeForCanonicalMachine(machine, identityCtx);
    if (!route.ok) return true;
    if (route.isLocal) return false;
    targetAlias = route.displayLabel;
  }
  const entry = (connectedMachines || []).find((m) => m?.name === targetAlias);
  return Boolean(entry && entry.layout === "unavailable");
}

export function getOfflineReasons(state, selectedMachine, connectedMachines) {
  const reasons = [];
  if (!state.hubOnline) reasons.push("team-hub is unreachable");
  if (!state.bdOnline) reasons.push("bd serve is unreachable");
  if (selectedMachine && isMachineOffline(selectedMachine, connectedMachines)) {
    reasons.push(`machine "${selectedMachine}" is offline`);
  }
  return reasons;
}
