// Optimistic mutation overlay store, pure render-time projection, and targeted commit/rollback helpers.

import { checking, shared, setShared, notify, terminals } from "herdr";
import { recordDiagEvent } from "./diag_log.js";
import { recordConfirmedBeadWrite } from "./client_beads.js";
import { SHARED_KEYS } from "./constants.js";
import { makeSleepOpts } from "./client_transport.js";
import { normalizeTerminalAddress } from "./views/helpers/identity.js";

const STAGE_LABELS = new Set([
  "stage:review",
  "stage:needs-human",
  "stage:failed",
  "review",
  "needs-human",
  "failed",
]);

export const OPTIMISTIC_BUCKETS = {
  bead: { stateKey: "beads", idOf: (b) => b?.id },
  question: { stateKey: "questions", idOf: (q) => q?.id },
  message: { stateKey: "messages", idOf: (m) => m?.id },
  automation: { stateKey: "automations", idOf: (a) => a?.id },
  contextRule: { stateKey: "contextRules", idOf: (r) => r?.id },
  webhook: { stateKey: "webhooks", idOf: (w) => w?.id },
  webhookEvent: { stateKey: "webhookEvents", idOf: (e) => e?.id },
  chain: { stateKey: "chains", idOf: (c) => c?.id },
  chainRun: { stateKey: "chainRuns", idOf: (c) => c?.id },
  note: { stateKey: "notes", idOf: (n) => n?.id },
  memory: { stateKey: "memories", idOf: (m) => m?.key || m?.id || m?.name },
  run: { stateKey: "runs", idOf: (r) => r?.id },
  copilotProposal: { stateKey: "copilotProposals", idOf: (p) => p?.id },
  mergeQueue: { stateKey: "mergeQueue", idOf: (q) => q?.id },
};

const PROJECTED_STATES = new WeakSet();
const DEFAULT_SETTLED_TTL_MS = 10000;

function isOverlayExpired(entry, now = Date.now()) {
  return Boolean(
    entry &&
    !entry.inFlight &&
    Number(entry.ttlMs) > 0 &&
    Number(entry.settledAt) > 0 &&
    now - Number(entry.settledAt) >= Number(entry.ttlMs),
  );
}

function findMatchingTerminalForKey(targetKey, allTerms, idCtx) {
  if (!targetKey || !Array.isArray(allTerms) || allTerms.length === 0) return null;
  let fallback = null;
  for (const term of allTerms) {
    const addr = String(term?.address || "").trim();
    if (!addr) continue;
    if (addr === targetKey) {
      if (term.state !== "finished") return term;
      if (!fallback) fallback = term;
      continue;
    }
    if (idCtx) {
      const norm = normalizeTerminalAddress(addr, idCtx);
      if (norm.ok && norm.canonical === targetKey) {
        if (term.state !== "finished") return term;
        if (!fallback) fallback = term;
      }
    }
  }
  return fallback;
}

export function promptMatchesServer(term, origTurn = null, origRawMsg = "") {
  if (!term || term.state === "finished") return true;
  const rep = term.report && typeof term.report === "object"
    ? term.report
    : (term.status && typeof term.status === "object" ? term.status : null);
  const rawSt = typeof term.status === "string"
    ? term.status
    : (term.status && typeof term.status === "object" ? term.status.state : "");
  const st = String(rawSt || rep?.state || "").trim().toLowerCase();
  if (st !== "blocked" && st !== "error") return true;
  if (origTurn !== null && origTurn !== undefined && typeof term.turn === "number" && term.turn > origTurn) {
    return true;
  }
  const msg = String(rep?.msg || "").trim();
  if (origRawMsg && msg && msg !== origRawMsg) return true;
  return false;
}

export function bumpDataVersion() {
  if (checking()) return;
  const ver = (Number(shared(SHARED_KEYS.DATA_VERSION)) || 0) + 1;
  setShared(SHARED_KEYS.DATA_VERSION, ver);
}

export function requestHubRefresh(view) {
  if (checking() || !view) return;
  if (typeof view.requestHubRefresh === "function") {
    view.requestHubRefresh();
  } else if (typeof view.bumpRefresh === "function") {
    view.bumpRefresh({ hubOnly: true });
  }
}

export function ensureOptimisticStore(client) {
  if (!client || typeof client !== "object") return null;
  if (!client._optimistic) {
    client._optimistic = {
      seq: 0,
      version: 0,
      buckets: new Map(),
    };
  }
  return client._optimistic;
}

export function setPendingOverlay(client, spec) {
  const store = ensureOptimisticStore(client);
  if (!store || !spec?.entityType || !spec?.entityId) return 0;
  const entityType = String(spec.entityType);
  const entityId = String(spec.entityId);
  let bucket = store.buckets.get(entityType);
  if (!bucket) {
    bucket = new Map();
    store.buckets.set(entityType, bucket);
  }
  const token = ++store.seq;
  store.version += 1;
  bucket.set(entityId, {
    token,
    entityType,
    entityId,
    inFlight: true,
    settledAt: 0,
    ttlMs: 0,
    apply: spec.apply || null,
    matchesServer: spec.matchesServer || null,
    applyState: spec.applyState || null,
    createIfMissing: Boolean(spec.createIfMissing),
    prependIfMissing: Boolean(spec.prependIfMissing),
    startedHubRevision: client.hubRevision ?? null,
  });
  return token;
}

export function settlePendingOverlay(client, entityType, entityId, token = null, opts = {}) {
  const store = client?._optimistic;
  if (!store) return false;
  const bucket = store.buckets.get(String(entityType));
  if (!bucket) return false;
  const entry = bucket.get(String(entityId));
  if (!entry) return false;
  if (token !== null && token !== undefined && entry.token !== token) return false;
  entry.inFlight = false;
  entry.settledAt = Number.isFinite(opts?.now) ? opts.now : Date.now();
  entry.ttlMs = Number(opts?.ttlMs) > 0 ? Number(opts.ttlMs) : DEFAULT_SETTLED_TTL_MS;
  store.version += 1;
  return true;
}

export function clearPendingOverlay(client, entityType, entityId, token = null) {
  const store = client?._optimistic;
  if (!store) return false;
  const bucket = store.buckets.get(String(entityType));
  if (!bucket) return false;
  const key = String(entityId);
  const entry = bucket.get(key);
  if (!entry) return false;
  if (token !== null && token !== undefined && entry.token !== token) return false;
  bucket.delete(key);
  if (bucket.size === 0) {
    store.buckets.delete(String(entityType));
  }
  store.version += 1;
  return true;
}

export function hasPendingOverlay(client, entityType, entityId = null, opts = null) {
  const store = client?._optimistic;
  if (!store) return false;
  const type = String(entityType);
  const bucket = store.buckets.get(type);
  if (!bucket || bucket.size === 0) return false;
  const now = Number.isFinite(opts?.now) ? opts.now : Date.now();
  const isEntryPending = (id, entry) => {
    if (!entry) return false;
    if (isOverlayExpired(entry, now)) return false;
    if (type === "prompt" && !entry.inFlight && typeof entry.matchesServer === "function") {
      const allTerms = Array.isArray(opts?.terminals)
        ? opts.terminals
        : (checking() ? [] : (terminals() || []));
      const idCtx = client?.state?.identityContext || null;
      const matchedTerm = findMatchingTerminalForKey(id, allTerms, idCtx);
      if (entry.matchesServer(matchedTerm, client?.state)) return false;
    }
    return true;
  };
  if (entityId === null || entityId === undefined) {
    for (const [id, entry] of bucket.entries()) {
      if (isEntryPending(id, entry)) return true;
    }
    return false;
  }
  const key = String(entityId);
  return isEntryPending(key, bucket.get(key));
}

export function reconcilePendingOverlays(client, entityTypes = null, opts = null) {
  const store = client?._optimistic;
  const state = client?.state;
  if (!store || !state || store.buckets.size === 0) return 0;
  let cleared = 0;
  const now = Number.isFinite(opts?.now) ? opts.now : Date.now();
  const filterSet = Array.isArray(entityTypes) ? new Set(entityTypes) : null;
  for (const [entityType, bucket] of Array.from(store.buckets.entries())) {
    if (filterSet && !filterSet.has(entityType)) continue;
    if (entityType === "prompt") {
      const allTerms = Array.isArray(opts?.terminals)
        ? opts.terminals
        : (checking() ? [] : (terminals() || []));
      const idCtx = state?.identityContext || null;
      for (const [entityId, entry] of Array.from(bucket.entries())) {
        if (isOverlayExpired(entry, now)) {
          bucket.delete(entityId);
          cleared += 1;
          continue;
        }
        if (typeof entry.matchesServer !== "function") continue;
        const matchedTerm = findMatchingTerminalForKey(entityId, allTerms, idCtx);
        if (entry.matchesServer(matchedTerm, state)) {
          bucket.delete(entityId);
          cleared += 1;
        }
      }
      if (bucket.size === 0) {
        store.buckets.delete(entityType);
      }
      continue;
    }
    const spec = OPTIMISTIC_BUCKETS[entityType];
    if (!spec) continue;
    const list = Array.isArray(state[spec.stateKey]) ? state[spec.stateKey] : [];
    const byId = new Map();
    for (const item of list) {
      const id = spec.idOf(item);
      if (id !== undefined && id !== null && id !== "") {
        byId.set(String(id), item);
      }
    }
    for (const [entityId, entry] of Array.from(bucket.entries())) {
      if (isOverlayExpired(entry, now)) {
        bucket.delete(entityId);
        cleared += 1;
        continue;
      }
      if (typeof entry.matchesServer !== "function") continue;
      const serverEntity = byId.get(entityId) ?? null;
      if (entry.matchesServer(serverEntity, state)) {
        bucket.delete(entityId);
        cleared += 1;
      }
    }
    if (bucket.size === 0) {
      store.buckets.delete(entityType);
    }
  }
  if (cleared > 0) store.version += 1;
  return cleared;
}

export function projectOptimisticEntity(client, entityType, entity, rawState = null) {
  if (!entity || !client?._optimistic?.buckets?.size) return entity;
  const spec = OPTIMISTIC_BUCKETS[entityType];
  if (!spec) return entity;
  const bucket = client._optimistic.buckets.get(entityType);
  if (!bucket || bucket.size === 0) return entity;
  const id = spec.idOf(entity);
  if (id === undefined || id === null || id === "") return entity;
  const entry = bucket.get(String(id));
  if (!entry || typeof entry.apply !== "function") return entity;
  return entry.apply(entity, rawState || client.state || {});
}

export function projectOptimisticState(client, rawState, opts = null) {
  if (!rawState || typeof rawState !== "object") return rawState;
  if (PROJECTED_STATES.has(rawState)) return rawState;
  const store = client?._optimistic;
  if (!store || !store.buckets || store.buckets.size === 0) return rawState;

  const now = Number.isFinite(opts?.now) ? opts.now : Date.now();
  const next = { ...rawState };
  const clonedMeta = { readyIds: false, assignments: false };
  const applyStateQueue = [];

  for (const [entityType, bucket] of store.buckets.entries()) {
    if (!bucket || bucket.size === 0) continue;
    if (entityType === "prompt") {
      const allTerms = Array.isArray(opts?.terminals)
        ? opts.terminals
        : (checking() ? [] : (terminals() || []));
      const idCtx = rawState?.identityContext || null;
      const suppressed = new Set();
      for (const [entityId, entry] of bucket.entries()) {
        if (isOverlayExpired(entry, now)) {
          continue;
        }
        if (typeof entry.matchesServer === "function") {
          const matchedTerm = findMatchingTerminalForKey(entityId, allTerms, idCtx);
          if (entry.matchesServer(matchedTerm, rawState)) {
            continue;
          }
        }
        suppressed.add(entityId);
      }
      if (suppressed.size > 0) {
        next._optimisticPrompts = suppressed;
      }
      continue;
    }
    const spec = OPTIMISTIC_BUCKETS[entityType];
    if (!spec) continue;
    const srcList = Array.isArray(rawState[spec.stateKey]) ? rawState[spec.stateKey] : [];
    const seenIds = new Set();
    const outList = [];
    for (const item of srcList) {
      const rawId = spec.idOf(item);
      const id = rawId !== undefined && rawId !== null ? String(rawId) : "";
      const entry = id ? bucket.get(id) : null;
      if (id) seenIds.add(id);
      if (entry && typeof entry.apply === "function") {
        const projected = entry.apply(item, rawState);
        if (projected !== null && projected !== undefined) {
          outList.push(projected);
        }
      } else {
        outList.push(item);
      }
    }
    for (const [entityId, entry] of bucket.entries()) {
      if (entry.createIfMissing && !seenIds.has(entityId) && typeof entry.apply === "function") {
        const created = entry.apply(null, rawState);
        if (created !== null && created !== undefined) {
          if (entry.prependIfMissing) outList.unshift(created);
          else outList.push(created);
        }
      }
      if (typeof entry.applyState === "function") {
        applyStateQueue.push(entry.applyState);
      }
    }
    next[spec.stateKey] = outList;
  }

  for (const fn of applyStateQueue) {
    fn(next, clonedMeta);
  }

  PROJECTED_STATES.add(next);
  return next;
}

export function addBeadLabel(labels, label) {
  const clean = String(label || "").trim();
  const list = Array.isArray(labels) ? [...labels] : [];
  if (clean && !list.includes(clean)) list.push(clean);
  return list;
}

export function removeBeadLabel(labels, label) {
  const clean = String(label || "").trim();
  return (Array.isArray(labels) ? labels : []).filter((l) => l !== clean);
}

export function stripBeadStageLabels(labels, keep = null) {
  return (Array.isArray(labels) ? labels : []).filter((l) => {
    if (l === keep) return true;
    return !STAGE_LABELS.has(l) && !String(l || "").startsWith("stage:");
  });
}

export function hasAnyStageLabel(labels) {
  return (Array.isArray(labels) ? labels : []).some(
    (l) => STAGE_LABELS.has(l) || String(l || "").startsWith("stage:"),
  );
}

export function applyOptimisticBeadColumn(bead, targetCol) {
  if (!bead) return bead;
  const labels = Array.isArray(bead.labels) ? bead.labels : [];
  if (targetCol === "Done") {
    return { ...bead, status: "closed", labels: stripBeadStageLabels(labels) };
  }
  if (targetCol === "Ready") {
    return { ...bead, status: "open", labels: stripBeadStageLabels(labels) };
  }
  if (targetCol === "In Progress") {
    return { ...bead, status: "in_progress", labels: stripBeadStageLabels(labels) };
  }
  if (targetCol === "Awaiting merge" || targetCol === "Review") {
    return {
      ...bead,
      status: "in_progress",
      labels: addBeadLabel(stripBeadStageLabels(labels, "stage:review"), "stage:review"),
    };
  }
  if (targetCol === "Needs You") {
    return {
      ...bead,
      status: bead.status === "closed" ? "open" : bead.status,
      labels: addBeadLabel(stripBeadStageLabels(labels, "stage:needs-human"), "stage:needs-human"),
    };
  }
  return bead;
}

export function beadMatchesColumn(bead, targetCol) {
  if (!bead) return false;
  const labels = Array.isArray(bead.labels) ? bead.labels : [];
  if (targetCol === "Done") return bead.status === "closed";
  if (targetCol === "Ready") return bead.status === "open" && !hasAnyStageLabel(labels);
  if (targetCol === "In Progress") return bead.status === "in_progress" && !hasAnyStageLabel(labels);
  if (targetCol === "Awaiting merge" || targetCol === "Review") {
    return bead.status === "in_progress" && (labels.includes("stage:review") || labels.includes("review"));
  }
  if (targetCol === "Needs You") {
    return bead.status !== "closed" && (labels.includes("stage:needs-human") || labels.includes("needs-human"));
  }
  return false;
}

export function updateStateForBeadColumn(draft, beadId, targetCol, clonedMeta = null) {
  if (!draft || !beadId || !targetCol) return;
  if (draft.readyIds instanceof Set) {
    if (!clonedMeta || !clonedMeta.readyIds) {
      draft.readyIds = new Set(draft.readyIds);
      if (clonedMeta) clonedMeta.readyIds = true;
    }
    if (targetCol === "Ready") draft.readyIds.add(beadId);
    else draft.readyIds.delete(beadId);
  }
  if (Array.isArray(draft.assignments) && draft.assignments.some((a) => a?.bead_id === beadId)) {
    if (!clonedMeta || !clonedMeta.assignments) {
      draft.assignments = draft.assignments.map((a) => ({ ...a }));
      if (clonedMeta) clonedMeta.assignments = true;
    }
    for (const a of draft.assignments) {
      if (a?.bead_id === beadId) {
        a.column = targetCol;
      }
    }
  }
}

export function spliceBeadIntoState(client, bead, opts = {}) {
  if (!client?.state || !bead?.id) return false;
  if (!Array.isArray(client.state.beads)) client.state.beads = [];
  const list = client.state.beads;
  const idx = list.findIndex((b) => b?.id === bead.id);
  let mutated = false;
  if (idx >= 0) {
    list[idx] = bead;
    mutated = true;
  } else if (opts?.insertIfMissing !== false) {
    list.push(bead);
    mutated = true;
  }
  if (mutated) {
    recordConfirmedBeadWrite(client, bead, opts);
  }
  if (opts?.column) {
    updateStateForBeadColumn(client.state, bead.id, opts.column);
  } else if (bead.status === "closed") {
    updateStateForBeadColumn(client.state, bead.id, "Done");
  }
  client.localMutationSeq = (client.localMutationSeq || 0) + 1;
  reconcilePendingOverlays(client, ["bead"]);
  return true;
}

export function commitOverlayInState(client, spec, token = null) {
  if (!client?.state || !spec?.entityType || !spec?.entityId) return false;
  const store = client._optimistic;
  const bucket = store?.buckets?.get(spec.entityType);
  const entry = bucket?.get(String(spec.entityId));
  if (token !== null && entry && entry.token !== token) return false;
  const bucketSpec = OPTIMISTIC_BUCKETS[spec.entityType];
  if (!bucketSpec) return false;

  const list = Array.isArray(client.state[bucketSpec.stateKey]) ? client.state[bucketSpec.stateKey] : [];
  let found = false;
  const nextList = [];
  for (const item of list) {
    const rawId = bucketSpec.idOf(item);
    const id = rawId !== undefined && rawId !== null ? String(rawId) : "";
    if (id === String(spec.entityId)) {
      found = true;
      if (typeof spec.apply === "function") {
        const applied = spec.apply(item, client.state);
        if (applied !== null && applied !== undefined) nextList.push(applied);
      } else {
        nextList.push(item);
      }
    } else {
      nextList.push(item);
    }
  }
  if (!found && spec.createIfMissing && typeof spec.apply === "function") {
    const created = spec.apply(null, client.state);
    if (created !== null && created !== undefined) {
      if (spec.prependIfMissing) nextList.unshift(created);
      else nextList.push(created);
    }
  }
  client.state[bucketSpec.stateKey] = nextList;
  if (typeof spec.applyState === "function") {
    spec.applyState(client.state);
  }
  client.localMutationSeq = (client.localMutationSeq || 0) + 1;
  return true;
}

export function runOptimistic(view, cx, opts = {}) {
  if (checking()) return false;
  const client = view?.client;
  if (!client) return false;
  const canBg = Boolean(
    opts.detachOnBgHost &&
    client._hasBgLoop &&
    typeof client.enqueueBgTask === "function",
  );
  if (!canBg && (!cx || typeof cx.spawn !== "function")) return false;

  const specs = Array.isArray(opts.entities)
    ? opts.entities
    : (opts.entityId
        ? [
            {
              entityType: opts.entityType || "bead",
              entityId: opts.entityId,
              apply: opts.apply,
              matchesServer: opts.matchesServer,
              applyState: opts.applyState,
              createIfMissing: opts.createIfMissing,
              prependIfMissing: opts.prependIfMissing,
              commitOpts: opts.commitOpts,
            },
          ]
        : []);
  if (specs.length === 0 || typeof opts.mutate !== "function") return false;

  const registered = specs.map((spec) => ({
    spec,
    token: setPendingOverlay(client, spec),
  }));

  if (opts.errorTarget) {
    if (opts.errorKey) opts.errorTarget[opts.errorKey] = "";
    if (opts.statusKey) opts.errorTarget[opts.statusKey] = "";
  }

  if (typeof opts.onOptimisticApplied === "function") {
    opts.onOptimisticApplied(registered);
  }
  bumpDataVersion();
  if (typeof cx?.notify === "function") cx.notify();

  const runTask = async (asyncCx) => {
    const sleepOpts = makeSleepOpts(asyncCx);
    try {
      const result = await opts.mutate(sleepOpts, asyncCx);
      if (typeof opts.onSuccess === "function") {
        await opts.onSuccess({ result, registered, sleepOpts, asyncCx });
      } else {
        for (const { spec, token } of registered) {
          if (spec.entityType === "bead") {
            if (result && result.id === spec.entityId && result.status) {
              spliceBeadIntoState(client, result, spec.commitOpts || {});
            } else {
              commitOverlayInState(client, spec, token);
            }
          } else {
            commitOverlayInState(client, spec, token);
          }
          clearPendingOverlay(client, spec.entityType, spec.entityId, token);
        }
      }
      bumpDataVersion();
      if (opts.notifyOnSuccess) {
        const msg = typeof opts.notifyOnSuccess === "function"
          ? opts.notifyOnSuccess(result)
          : opts.notifyOnSuccess;
        if (msg) notify(msg);
      }
    } catch (err) {
      for (const { spec, token } of registered) {
        clearPendingOverlay(client, spec.entityType, spec.entityId, token);
      }
      const errMsg = String(err?.detail || err?.message || err || "Action failed");
      recordDiagEvent({
        level: "error",
        event: "optimistic_action_error",
        target: registered[0]?.spec ? `${registered[0].spec.entityType}:${registered[0].spec.entityId}` : "",
        detail: errMsg,
      });
      if (opts.errorTarget && opts.errorKey && (!opts.isActive || opts.isActive())) {
        opts.errorTarget[opts.errorKey] = errMsg;
      }
      if (typeof opts.onRollback === "function") {
        opts.onRollback(err, errMsg, registered);
      }
      if (opts.notifyOnError) {
        const note = typeof opts.notifyOnError === "function"
          ? opts.notifyOnError(errMsg, err)
          : {
              title: typeof opts.notifyOnError === "string" ? opts.notifyOnError : "Action failed",
              body: errMsg,
              level: "error",
            };
        if (note) notify(note);
      }
      bumpDataVersion();
    } finally {
      if (!opts.skipFinallyNotify && (!opts.shouldNotify || opts.shouldNotify())) {
        asyncCx?.notify?.();
      }
    }
  };

  if (canBg) {
    client.enqueueBgTask(runTask);
    return true;
  }
  cx.spawn(runTask);
  return true;
}

export function runOptimisticSend(view, cx, opts = {}) {
  if (checking()) return false;
  const client = view?.client;
  if (!client || typeof opts.mutate !== "function") return false;
  const store = ensureOptimisticStore(client);
  const pendingId = `pending-msg-${(store?.seq || 0) + 1}`;
  const toAddr = String(opts.toAddr || "").trim();
  const body = String(opts.body || "").trim();
  if (!toAddr || !body) return false;
  const existingIds = new Set(
    (Array.isArray(client.state?.messages) ? client.state.messages : [])
      .map((m) => m?.id)
      .filter(Boolean),
  );
  const createdAt = opts.createdAt || new Date().toISOString();
  const buildBaseMsg = (overrides = {}) => ({
    id: pendingId,
    from_addr: opts.fromAddr || "human",
    from_agent: opts.fromAgent || "human",
    to_addr: toAddr,
    to_agent: String(opts.toAgent || ""),
    project: String(opts.project || ""),
    kind: opts.kind || "request",
    mode: opts.mode === "steer" ? "steer" : "send",
    status: "queued",
    bead_id: String(opts.beadId || ""),
    run_id: String(opts.runId || ""),
    body,
    created_at: createdAt,
    ...overrides,
  });
  const matchesServer = (_serverEntity, rawState) => {
    const msgs = Array.isArray(rawState?.messages) ? rawState.messages : [];
    return msgs.some(
      (m) =>
        m &&
        m.id !== pendingId &&
        !existingIds.has(m.id) &&
        String(m.to_addr || "").trim() === toAddr &&
        String(m.body || "").trim() === body,
    );
  };

  return runOptimistic(view, cx, {
    entityType: "message",
    entityId: pendingId,
    createIfMissing: true,
    prependIfMissing: true,
    detachOnBgHost: Boolean(opts.detachOnBgHost),
    notifyOnError: opts.notifyOnError,
    shouldNotify: opts.shouldNotify,
    skipFinallyNotify: opts.skipFinallyNotify,
    apply: (existing) => existing || buildBaseMsg({ _optimisticPending: true }),
    matchesServer,
    onOptimisticApplied: opts.onOptimisticApplied,
    mutate: opts.mutate,
    onSuccess: async ({ result, registered, sleepOpts, asyncCx }) => {
      const [{ token }] = registered;
      if (client.state && !matchesServer(null, client.state)) {
        const srvMsg = result?.data?.message && typeof result.data.message === "object"
          ? result.data.message
          : null;
        const queued = result?.data?.queued !== undefined
          ? Boolean(result.data.queued)
          : Boolean(srvMsg?.status === "queued");
        const committed = buildBaseMsg({
          ...(srvMsg || {}),
          id: srvMsg?.id || pendingId,
          status: srvMsg?.status || (queued ? "queued" : "delivered"),
        });
        delete committed._optimisticPending;
        const curMsgs = Array.isArray(client.state?.messages) ? client.state.messages : [];
        const filtered = curMsgs.filter((m) => m && m.id !== pendingId && m.id !== committed.id);
        client.state.messages = [committed, ...filtered];
        client.localMutationSeq = (client.localMutationSeq || 0) + 1;
      }
      clearPendingOverlay(client, "message", pendingId, token);
      if (typeof opts.onSuccess === "function") {
        await opts.onSuccess({ result, sleepOpts, asyncCx });
      }
    },
    onRollback: opts.onRollback,
  });
}
