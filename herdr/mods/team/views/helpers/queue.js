// Local-queue terminal matching and message delivery helpers (with identity re-exports).

import { runHc, parseJsonSafe } from "../../client_transport.js";
import { parseTsMs } from "./time.js";
import {
  makeIdentityError,
  isSafeTerminalId,
  isCanonicalMachine,
  isCanonicalTerminal,
  parseCanonicalTerminal,
  formatRepairReasons,
  normalizeTerminalAddress,
  routeForCanonicalTerminal,
} from "./identity.js";

export function resolveUiTerminalAddress(addr, idCtx = null, allTerminals = []) {
  const clean = String(addr || "").trim();
  if (!clean) return "";
  if (!isCanonicalTerminal(clean)) return clean;
  const route = routeForCanonicalTerminal(clean, idCtx || null, allTerminals || []);
  return route?.ok && route.uiAddress ? route.uiAddress : "";
}

export const MESSAGE_STATUS = Object.freeze({
  QUEUED: "queued",
  DELIVERING: "delivering",
  DELIVERED: "delivered",
  FAILED: "failed",
});

export const DEFAULT_MAX_ATTEMPTS = 12;
export const DEFAULT_BACKOFF_BASE_SEC = 5;
export const DEFAULT_BACKOFF_MAX_SEC = 300;
export const DEFAULT_MESSAGE_LEASE_SEC = 30;

const _BUSY_SEND_KINDS = new Set([
  "status_mismatch",
  "blocked",
  "busy",
  "draft_in_progress",
  "unfinished_draft",
  "unfinished-draft",
]);
const _DEAD_SEND_KINDS = new Set(["not_found", "terminal_not_found", "no_terminal", "exited", "finished"]);
const _DEAD_SEND_RE = /\b(?:not_found|not found|no terminal|exited|finished)\b/;
const _BUSY_SEND_SUBSTRINGS = [
  "status_mismatch",
  "status-mismatch",
  "not idle",
  "blocked",
  "busy",
  "unfinished draft",
  "unfinished-draft",
  "unfinished_draft",
  "draft_in_progress",
  "draft",
];

export function classifySendError(detail) {
  let obj = detail && typeof detail === "object" ? detail : null;
  if (!obj && typeof detail === "string") {
    const parsed = parseJsonSafe(detail);
    if (parsed && typeof parsed === "object") obj = parsed;
  }
  if (obj && obj.error && typeof obj.error === "object") {
    obj = obj.error;
  }
  const kind = obj ? String(obj.kind || "").trim().toLowerCase() : "";
  const msg = obj
    ? String(obj.message || obj.detail || obj.error || "").trim().toLowerCase()
    : String(detail || "").trim().toLowerCase();
  if (_DEAD_SEND_KINDS.has(kind) || _DEAD_SEND_RE.test(msg)) return "dead";
  if (_BUSY_SEND_KINDS.has(kind) || _BUSY_SEND_SUBSTRINGS.some((tok) => msg.includes(tok))) return "busy";
  return "error";
}

export function computeNextRetryAt(
  attempt,
  nowMs = Date.now(),
  baseSec = DEFAULT_BACKOFF_BASE_SEC,
  maxSec = DEFAULT_BACKOFF_MAX_SEC,
) {
  const n = Number(attempt) || 0;
  const base = Number(baseSec) || 0;
  const max = Number(maxSec) || 0;
  if (n <= 0 || base <= 0) return null;
  let delay = base * (2 ** (n - 1));
  if (max > 0) delay = Math.min(max, delay);
  if (delay <= 0) return null;
  return new Date(nowMs + delay * 1000).toISOString();
}

export function isRetryDeferred(msg, nowMs = Date.now()) {
  const raw = msg?.next_retry_at;
  if (!raw) return false;
  const retryMs = parseTsMs(raw);
  return retryMs !== null && retryMs > nowMs;
}

export {
  IDENTITY_VERSION,
  MIN_HUB_API_VERSION,
  CORE_PREFIX,
  HUMAN_SENTINEL,
  SERVICE_SENDERS,
  isSafeCoreId,
  isSafeTerminalId,
  isCanonicalMachine,
  isCanonicalTerminal,
  parseCanonicalMachine,
  parseCanonicalTerminal,
  formatCanonicalMachine,
  formatCanonicalTerminal,
  buildIdentityContext,
  getIdentityContext,
  formatRepairReasons,
  machineDisplayLabel,
  normalizeMachineId,
  normalizeTerminalAddress,
  routeForCanonicalMachine,
  routeForCanonicalTerminal,
  hasHubFeature,
  buildSnapshotEnvelope,
} from "./identity.js";

export function buildLocalQueueContext(allTerms = [], runs = [], identityCtx = null) {
  const termsByCanonical = new Map();
  const localTermByCanonical = new Map();
  const remoteTermCanonicalSet = new Set();

  for (const term of allTerms || []) {
    const addr = String(term?.address || "").trim();
    if (!addr) continue;
    const norm = normalizeTerminalAddress(addr, identityCtx);
    if (!norm.ok || !norm.canonical) continue;

    const prev = termsByCanonical.get(norm.canonical);
    if (!prev || (prev.state !== "live" && term.state === "live")) {
      termsByCanonical.set(norm.canonical, term);
    }

    if (norm.isLocal) {
      const prevLocal = localTermByCanonical.get(norm.canonical);
      if (!prevLocal || (prevLocal.term.state !== "live" && term.state === "live")) {
        localTermByCanonical.set(norm.canonical, {
          term,
          bare: norm.terminalId,
          canonical: norm.canonical,
          uiAddress: addr,
        });
      }
    } else {
      remoteTermCanonicalSet.add(norm.canonical);
    }
  }

  const runById = new Map();
  for (const r of runs || []) {
    if (r?.id) runById.set(String(r.id), r);
  }

  return {
    identityCtx,
    termsByCanonical,
    localTermByCanonical,
    remoteTermCanonicalSet,
    runById,
  };
}

function unresolvedRecipient(reason) {
  return {
    isLocal: false,
    canonicalKey: "",
    machine: "",
    bare: "",
    localAddr: null,
    uiAddress: null,
    term: null,
    unresolved: true,
    reason,
  };
}

export function resolveLocalQueuedTarget(
  msg,
  allTerms = [],
  runs = [],
  precomputedCtx = null,
  identityCtx = null,
) {
  const effIdentityCtx = identityCtx || precomputedCtx?.identityCtx || null;
  if (!msg || typeof msg !== "object") {
    return unresolvedRecipient("Missing message");
  }
  if (msg.identity_state === "unresolved") {
    const reasons = formatRepairReasons(msg);
    return unresolvedRecipient(reasons ? `Unresolved recipient identity (${reasons})` : "Unresolved recipient identity");
  }

  const toAddr = String(msg.to_addr || "").trim();
  if (!toAddr) {
    return unresolvedRecipient("Missing recipient address");
  }

  const norm = normalizeTerminalAddress(toAddr, effIdentityCtx, {
    allowHuman: true,
    isPersisted: true,
  });
  if (!norm.ok) {
    return unresolvedRecipient(norm.error || `Unresolved recipient '${toAddr}'`);
  }

  if (norm.isSentinel) {
    return {
      isLocal: false,
      canonicalKey: norm.canonical,
      machine: "",
      bare: "",
      localAddr: null,
      uiAddress: null,
      term: null,
      unresolved: true,
      reason: `Cannot deliver terminal message to sentinel '${toAddr}'`,
    };
  }

  if (!effIdentityCtx || !isCanonicalMachine(effIdentityCtx.ownMachine)) {
    return {
      isLocal: false,
      canonicalKey: norm.canonical,
      machine: norm.machine,
      bare: norm.terminalId,
      localAddr: null,
      uiAddress: null,
      term: null,
      unresolved: true,
      reason: "Desktop identity is unavailable",
    };
  }

  const ctx = precomputedCtx || buildLocalQueueContext(allTerms, runs, effIdentityCtx);
  if (norm.isLocal) {
    const entry = ctx.localTermByCanonical.get(norm.canonical) || null;
    const term = entry?.term || null;
    return {
      isLocal: true,
      canonicalKey: norm.canonical,
      machine: norm.machine,
      bare: norm.terminalId,
      localAddr: norm.terminalId,
      uiAddress: entry?.uiAddress || norm.terminalId,
      term,
      unresolved: false,
      reason: "",
    };
  }

  const remoteTerm = ctx.termsByCanonical.get(norm.canonical) || null;
  return {
    isLocal: false,
    canonicalKey: norm.canonical,
    machine: norm.machine,
    bare: norm.terminalId,
    localAddr: null,
    uiAddress: remoteTerm?.address || norm.uiAddress || null,
    term: remoteTerm,
    unresolved: false,
    reason: "",
  };
}

export function getPendingAckMap(client) {
  if (!client._pendingMessageAcks) {
    client._pendingMessageAcks = new Map();
  }
  return client._pendingMessageAcks;
}

async function ackWithRetry(client, msgId, payload, opts = {}) {
  const sleepOpts = typeof opts?.sleep === "function" ? { sleep: opts.sleep } : {};
  const maxRetries = Math.max(1, Number(opts?.ackRetries) || 3);
  const pendingMap = getPendingAckMap(client);
  let lastErr = null;
  for (let i = 0; i < maxRetries; i++) {
    try {
      const acked = await client.ackMessage(msgId, payload, sleepOpts);
      pendingMap.delete(msgId);
      return acked;
    } catch (err) {
      if (err?.status === 400 || err?.status === 404 || err?.status === 409) {
        pendingMap.delete(msgId);
        throw err;
      }
      lastErr = err;
    }
  }
  pendingMap.set(msgId, payload);
  throw lastErr;
}

export async function flushPendingLocalAcks(client, opts = {}) {
  const sleepOpts = typeof opts?.sleep === "function" ? { sleep: opts.sleep } : {};
  const pendingMap = getPendingAckMap(client);
  if (pendingMap.size === 0) return false;
  let mutated = false;
  for (const [msgId, payload] of Array.from(pendingMap.entries())) {
    if (payload?.status === MESSAGE_STATUS.DELIVERED && !isCanonicalTerminal(payload?.delivered_to)) {
      pendingMap.delete(msgId);
      continue;
    }
    try {
      await client.ackMessage(msgId, payload, sleepOpts);
      pendingMap.delete(msgId);
      mutated = true;
    } catch (err) {
      if (err?.status === 400 || err?.status === 404 || err?.status === 409) {
        pendingMap.delete(msgId);
      }
    }
  }
  return mutated;
}

function buildReleaseAckPayload(claimToken, claimed, msg, errMsg, maxAttempts) {
  const kind = classifySendError(errMsg);
  if (kind === "dead") {
    return {
      status: MESSAGE_STATUS.FAILED,
      claim_token: claimToken,
      last_error: errMsg,
      max_attempts: maxAttempts,
      consume_attempt: true,
      next_retry_at: null,
    };
  }
  if (kind === "busy") {
    return {
      status: MESSAGE_STATUS.QUEUED,
      claim_token: claimToken,
      last_error: errMsg,
      max_attempts: maxAttempts,
      consume_attempt: false,
      next_retry_at: null,
    };
  }
  const attemptsNow = Number(claimed?.attempts) || (Number(msg?.attempts) || 0) + 1;
  const nextRetry = (maxAttempts > 0 && attemptsNow >= maxAttempts)
    ? null
    : computeNextRetryAt(attemptsNow);
  return {
    status: MESSAGE_STATUS.QUEUED,
    claim_token: claimToken,
    last_error: errMsg,
    max_attempts: maxAttempts,
    consume_attempt: true,
    next_retry_at: nextRetry,
  };
}

function isClaimTargetMatching(claimedToAddr, expectedCanonical, expectedAliases, idCtx) {
  const raw = String(claimedToAddr || "").trim();
  if (!raw) return true;
  if (expectedCanonical) {
    if (raw === expectedCanonical) return true;
    if (idCtx) {
      const norm = normalizeTerminalAddress(raw, idCtx, { isPersisted: true });
      if (norm.ok && norm.canonical === expectedCanonical) return true;
    }
    return false;
  }
  if (expectedAliases.has(raw)) return true;
  if (idCtx) {
    const norm = normalizeTerminalAddress(raw, idCtx, { isPersisted: true });
    if (norm.ok && expectedAliases.has(norm.canonical)) return true;
  }
  return false;
}

async function releaseRetargetedClaim(client, msgId, claimToken, maxAttempts, opts) {
  await ackWithRetry(
    client,
    msgId,
    {
      status: MESSAGE_STATUS.QUEUED,
      claim_token: String(claimToken || ""),
      last_error: "retargeted during claim",
      max_attempts: maxAttempts,
      consume_attempt: false,
      next_retry_at: null,
    },
    opts,
  ).catch(() => null);
}

export async function failQueuedMessage(client, msg, targetAliases, reason, opts = {}) {
  const sleepOpts = typeof opts?.sleep === "function" ? { sleep: opts.sleep } : {};
  const maxAttempts = opts?.maxAttempts ?? DEFAULT_MAX_ATTEMPTS;
  const leaseSec = Number(opts?.leaseSec) > 0 ? Number(opts.leaseSec) : 10;
  const idCtx = opts?.identityContext || client?.state?.identityContext || null;
  const expectedToAddr = String(msg?.to_addr || "").trim();
  const cleanAliases = Array.isArray(targetAliases)
    ? targetAliases.map((a) => String(a || "").trim()).filter(Boolean)
    : [];
  const expectedToAddrs = Array.from(new Set([...(expectedToAddr ? [expectedToAddr] : []), ...cleanAliases]));
  const expectedAliasSet = new Set(expectedToAddrs);
  const claimed = await client.claimMessage(
    msg.id,
    {
      owner: opts?.owner || "desktop",
      lease_sec: leaseSec,
      require_fifo: true,
      ...(cleanAliases.length > 0 ? { target_aliases: cleanAliases } : {}),
      ...(expectedToAddrs.length > 0 ? { expected_to_addrs: expectedToAddrs } : {}),
    },
    sleepOpts,
  );
  const claimToken = String(claimed?.claim_token || "");
  if (!isClaimTargetMatching(claimed?.to_addr, expectedToAddr, expectedAliasSet, idCtx)) {
    await releaseRetargetedClaim(client, msg.id, claimToken, maxAttempts, opts);
    return { failed: false, skipped: true, retargeted: true, status: MESSAGE_STATUS.QUEUED };
  }
  return ackWithRetry(
    client,
    msg.id,
    {
      status: MESSAGE_STATUS.FAILED,
      claim_token: claimToken,
      last_error: String(reason || "target terminal exited"),
      max_attempts: maxAttempts,
      consume_attempt: true,
      next_retry_at: null,
    },
    opts,
  );
}

export async function deliverQueuedMessage(client, msg, localAddr, opts = {}) {
  const sleepOpts = typeof opts?.sleep === "function" ? { sleep: opts.sleep } : {};
  const idCtx = opts?.identityContext || client?.state?.identityContext || null;

  if (!msg || typeof msg !== "object") {
    throw makeIdentityError("Missing queued message", "invalid_identity");
  }
  if (msg.identity_state === "unresolved") {
    throw makeIdentityError(
      `Cannot deliver unresolved message ${msg.id || ""}: ${formatRepairReasons(msg) || "identity_unresolved"}`,
      "identity_unresolved",
    );
  }
  if (!idCtx || !isCanonicalMachine(idCtx.ownMachine)) {
    throw makeIdentityError(
      String(client?.state?.identityError || "Desktop identity is unavailable"),
      "identity_unavailable",
    );
  }

  const rawToAddr = String(msg.to_addr || "").trim();
  const explicitKey = String(opts?.canonicalKey || "").trim();
  let canonicalKey = "";
  if (rawToAddr) {
    if (!isCanonicalTerminal(rawToAddr)) {
      throw makeIdentityError(
        `Cannot deliver message ${msg.id || ""}: unresolved recipient '${rawToAddr}'`,
        "identity_unresolved",
      );
    }
    if (explicitKey && explicitKey !== rawToAddr) {
      throw makeIdentityError(
        `Recipient key mismatch before send ('${explicitKey}' != '${rawToAddr}')`,
        "invalid_identity",
      );
    }
    canonicalKey = rawToAddr;
  } else if (explicitKey && isCanonicalTerminal(explicitKey)) {
    canonicalKey = explicitKey;
  } else if (localAddr && isSafeTerminalId(String(localAddr))) {
    canonicalKey = `${idCtx.ownMachine}/${String(localAddr)}`;
  } else {
    throw makeIdentityError("Missing or unresolved recipient identity", "identity_unresolved");
  }

  const [targetMach, targetTermId] = parseCanonicalTerminal(canonicalKey);

  if (localAddr) {
    const cleanLocalAddr = String(localAddr).trim();
    if (targetMach !== idCtx.ownMachine) {
      throw makeIdentityError(
        `Refusing local delivery for remote target ${canonicalKey} on observer ${idCtx.ownMachine}`,
        "invalid_identity",
      );
    }
    if (cleanLocalAddr !== targetTermId) {
      throw makeIdentityError(
        `Refusing mismatched local terminal '${cleanLocalAddr}' for ${canonicalKey}`,
        "invalid_identity",
      );
    }

    const pendingMap = getPendingAckMap(client);
    if (pendingMap.has(msg.id)) {
      const pendingPayload = pendingMap.get(msg.id);
      await ackWithRetry(client, msg.id, pendingPayload, opts);
      return { delivered: true, local: true, ackOnly: true, deliveredTo: canonicalKey };
    }

    const claimed = await client.claimMessage(
      msg.id,
      {
        owner: "desktop",
        lease_sec: Number(opts?.leaseSec) > 0 ? Number(opts.leaseSec) : DEFAULT_MESSAGE_LEASE_SEC,
        require_fifo: Boolean(opts?.requireFifo),
        expected_to_addrs: [canonicalKey],
        ...(Array.isArray(opts?.targetAliases) && opts.targetAliases.length > 0
          ? { target_aliases: opts.targetAliases }
          : {}),
      },
      sleepOpts,
    );
    const claimToken = String(claimed?.claim_token || "");
    const maxAttempts = opts?.maxAttempts ?? DEFAULT_MAX_ATTEMPTS;
    if (!isClaimTargetMatching(claimed?.to_addr, canonicalKey, new Set([canonicalKey]), idCtx)) {
      await releaseRetargetedClaim(client, msg.id, claimToken, maxAttempts, opts);
      return { delivered: false, skipped: true, retargeted: true, local: true };
    }
    const bodyText = String(claimed?.body ?? msg?.body ?? "");
    const sendTimeoutMs = Number(opts?.sendTimeoutMs) > 0
      ? Number(opts.sendTimeoutMs)
      : (Number(opts?.timeoutMs) > 0 ? Number(opts.timeoutMs) : 15000);

    let sendRes;
    try {
      sendRes = await runHc(["send", "--", cleanLocalAddr, bodyText], {
        ...sleepOpts,
        timeoutMs: sendTimeoutMs,
        label: `hc send ${cleanLocalAddr}`,
      });
    } catch (sendErr) {
      const errMsg = String(sendErr?.message || sendErr || "Local delivery failed");
      const releasePayload = buildReleaseAckPayload(claimToken, claimed, msg, errMsg, maxAttempts);
      await ackWithRetry(client, msg.id, releasePayload, opts).catch(() => null);
      throw sendErr;
    }

    if (!sendRes || sendRes.code !== 0) {
      const errMsg = (sendRes?.stderr || sendRes?.stdout || "Local delivery failed").trim();
      const releasePayload = buildReleaseAckPayload(claimToken, claimed, msg, errMsg, maxAttempts);
      await ackWithRetry(client, msg.id, releasePayload, opts).catch(() => null);
      throw new Error(errMsg);
    }

    const ackPayload = {
      status: MESSAGE_STATUS.DELIVERED,
      claim_token: claimToken,
      delivered_to: canonicalKey,
      last_error: "",
    };
    await ackWithRetry(client, msg.id, ackPayload, opts);
    return { delivered: true, local: true, deliveredTo: canonicalKey };
  }

  if (targetMach === idCtx.ownMachine) {
    throw makeIdentityError(
      `Refusing remote hub delivery for local target ${canonicalKey} without local terminal address`,
      "invalid_identity",
    );
  }
  await client.deliverMessageNow(msg.id, sleepOpts);
  return { delivered: true, local: false, deliveredTo: canonicalKey };
}
