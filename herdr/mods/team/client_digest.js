// Streaming dual-32-bit FNV-1a client state digest (zero intermediate arrays or JSON.stringify).

const FNV_OFFSET_1 = 0x811c9dc5;
const FNV_OFFSET_2 = 0x84222325;
const FNV_PRIME = 0x01000193;
const MAX_VALUE_DEPTH = 8;
const MAX_VALUE_NODES = 4096;
const MAX_ARRAY_LEN = 1024;

function createHasher(s1 = FNV_OFFSET_1, s2 = FNV_OFFSET_2) {
  return { h1: s1 | 0, h2: s2 | 0 };
}

function mixCode(h, code) {
  const lo = code & 0xff;
  h.h1 = Math.imul(h.h1 ^ lo, FNV_PRIME);
  h.h2 = Math.imul(h.h2 ^ (lo ^ 0x5a), FNV_PRIME);
  if (code > 0xff) {
    const hi = (code >>> 8) & 0xff;
    h.h1 = Math.imul(h.h1 ^ hi, FNV_PRIME);
    h.h2 = Math.imul(h.h2 ^ (hi ^ 0xa5), FNV_PRIME);
  }
}

function mixByte(h, b) {
  const v = b & 0xff;
  h.h1 = Math.imul(h.h1 ^ v, FNV_PRIME);
  h.h2 = Math.imul(h.h2 ^ (v ^ 0x5a), FNV_PRIME);
}

function mixString(h, str) {
  const len = str.length;
  mixInt(h, len);
  for (let i = 0; i < len; i += 1) {
    mixCode(h, str.charCodeAt(i));
  }
}

function mixInt(h, n) {
  const v = n | 0;
  mixByte(h, v);
  mixByte(h, v >>> 8);
  mixByte(h, v >>> 16);
  mixByte(h, v >>> 24);
}

function mixTagAndValue(h, val, depth = 0, seen = null, budget = null) {
  if (budget !== null) {
    if (budget.nodes <= 0) {
      mixByte(h, 0x0c);
      return;
    }
    budget.nodes -= 1;
  }
  if (val === undefined) {
    mixByte(h, 0x01);
    return;
  }
  if (val === null) {
    mixByte(h, 0x02);
    return;
  }
  const t = typeof val;
  if (t === "string") {
    mixByte(h, 0x03);
    mixString(h, val);
    return;
  }
  if (t === "number") {
    mixByte(h, 0x04);
    if (Number.isNaN(val)) {
      mixByte(h, 0x01);
    } else {
      mixByte(h, 0x00);
      mixString(h, String(val));
    }
    return;
  }
  if (t === "boolean") {
    mixByte(h, val ? 0x05 : 0x06);
    return;
  }
  if (t !== "object") {
    mixByte(h, 0x0a);
    return;
  }
  const activeBudget = budget || { nodes: MAX_VALUE_NODES - 1 };
  if (activeBudget.nodes < 0) {
    mixByte(h, 0x0c);
    return;
  }
  if (depth >= MAX_VALUE_DEPTH) {
    mixByte(h, 0x07);
    return;
  }
  const activeSeen = seen || new WeakSet();
  if (activeSeen.has(val)) {
    mixByte(h, 0x0b);
    return;
  }
  activeSeen.add(val);
  try {
    if (Array.isArray(val)) {
      mixByte(h, 0x08);
      mixInt(h, val.length);
      const limit = Math.min(val.length, MAX_ARRAY_LEN);
      if (val.length > MAX_ARRAY_LEN) mixByte(h, 0x0d);
      for (let i = 0; i < limit; i += 1) {
        if (activeBudget.nodes <= 0) {
          mixByte(h, 0x0c);
          break;
        }
        const v = val[i];
        mixTagAndValue(h, v, depth + 1, activeSeen, activeBudget);
      }
      return;
    }
    mixByte(h, 0x09);
    const keys = Object.keys(val).sort();
    mixInt(h, keys.length);
    for (let i = 0; i < keys.length; i += 1) {
      if (activeBudget.nodes <= 0) {
        mixByte(h, 0x0c);
        break;
      }
      const k = keys[i];
      const v = val[k];
      mixString(h, k);
      mixTagAndValue(h, v, depth + 1, activeSeen, activeBudget);
    }
  } finally {
    activeSeen.delete(val);
  }
}

function mixBeadsOrderIndependent(h, beads) {
  const list = Array.isArray(beads) ? beads : [];
  mixByte(h, 0x20);
  mixInt(h, list.length);
  let x1 = 0;
  let x2 = 0;
  let s1 = 0;
  let s2 = 0;
  const item = createHasher();
  for (let i = 0; i < list.length; i += 1) {
    const b = list[i];
    item.h1 = FNV_OFFSET_1;
    item.h2 = FNV_OFFSET_2;
    mixTagAndValue(item, b?.id || "");
    mixTagAndValue(item, b?.status || "");
    mixTagAndValue(item, b?.updated_at || "");
    mixTagAndValue(item, b?.assignee || "");
    mixTagAndValue(item, b?.title || "");
    mixTagAndValue(item, b?.parent || b?.parent_id || "");
    mixTagAndValue(item, b?.issue_type || "");
    mixTagAndValue(item, b?.priority ?? "");
    const labels = Array.isArray(b?.labels) ? b.labels : null;
    mixInt(item, labels ? labels.length : 0);
    if (labels) {
      const limit = Math.min(labels.length, MAX_ARRAY_LEN);
      for (let j = 0; j < limit; j += 1) {
        mixTagAndValue(item, labels[j]);
      }
    }
    x1 = (x1 ^ item.h1) | 0;
    x2 = (x2 ^ item.h2) | 0;
    s1 = (s1 + item.h1) | 0;
    s2 = (s2 + item.h2) | 0;
  }
  mixInt(h, x1);
  mixInt(h, x2);
  mixInt(h, s1);
  mixInt(h, s2);
}

function mixReadyIds(h, readyIds) {
  mixByte(h, 0x21);
  if (!readyIds) {
    mixInt(h, 0);
    return;
  }
  let count = 0;
  let x1 = 0;
  let x2 = 0;
  let s1 = 0;
  let s2 = 0;
  const item = createHasher();
  for (const id of readyIds) {
    count += 1;
    item.h1 = FNV_OFFSET_1;
    item.h2 = FNV_OFFSET_2;
    mixTagAndValue(item, id);
    x1 = (x1 ^ item.h1) | 0;
    x2 = (x2 ^ item.h2) | 0;
    s1 = (s1 + item.h1) | 0;
    s2 = (s2 + item.h2) | 0;
  }
  mixInt(h, count);
  mixInt(h, x1);
  mixInt(h, x2);
  mixInt(h, s1);
  mixInt(h, s2);
}

function mixMemories(h, memories) {
  const list = Array.isArray(memories) ? memories : [];
  mixByte(h, 0x22);
  mixInt(h, list.length);
  for (let i = 0; i < list.length; i += 1) {
    const m = list[i];
    mixTagAndValue(h, m?.key || m?.id || m?.name || "");
    mixTagAndValue(h, m?.updated_at || "");
    mixTagAndValue(h, m?.content ?? m?.value ?? m?.body ?? m?.text ?? "");
  }
}

function mixTerminalUsage(h, usage) {
  mixByte(h, 0x23);
  if (!usage || typeof usage !== "object") {
    mixInt(h, 0);
    return;
  }
  const keys = Object.keys(usage).sort();
  mixInt(h, keys.length);
  for (let i = 0; i < keys.length; i += 1) {
    const k = keys[i];
    const u = usage[k];
    mixString(h, k);
    mixTagAndValue(h, u?.tokens);
    mixTagAndValue(h, u?.new_tokens);
    mixTagAndValue(h, u?.context_tokens);
    mixTagAndValue(h, u?.context_window);
    mixTagAndValue(h, u?.context_pct);
    mixTagAndValue(h, u?.compactions);
  }
}

function mixTerminalActivity(h, activity) {
  mixByte(h, 0x2b);
  if (!activity || typeof activity !== "object") {
    mixInt(h, 0);
    return;
  }
  const keys = Object.keys(activity).sort();
  mixInt(h, keys.length);
  for (let i = 0; i < keys.length; i += 1) {
    const k = keys[i];
    const a = activity[k];
    mixString(h, k);
    mixTagAndValue(h, a?.status);
    mixTagAndValue(h, a?.updated_at);
    mixTagAndValue(h, a?.last_active_at);
    mixTagAndValue(h, a?.idle);
    mixTagAndValue(h, a?.subagents);
    mixTagAndValue(h, a?.bg_jobs);
    mixTagAndValue(h, a?.summary);
    mixTagAndValue(h, a?.sources);
  }
}

function mixAgentProfiles(h, profiles) {
  const list = Array.isArray(profiles) ? profiles : [];
  mixByte(h, 0x24);
  mixInt(h, list.length);
  for (let i = 0; i < list.length; i += 1) {
    const p = list[i];
    mixTagAndValue(h, p?.slug || "");
    mixTagAndValue(h, p?.folder || "");
    mixTagAndValue(h, p?.updated_at || "");
    mixTagAndValue(h, p?.harness || "");
    mixTagAndValue(h, p?.model || "");
    mixTagAndValue(h, p?.display_name || "");
    mixTagAndValue(h, p?.role || "");
  }
}

function mixHubCollections(h, s) {
  const msgs = Array.isArray(s.messages) ? s.messages : [];
  mixByte(h, 0x25);
  mixInt(h, msgs.length);
  for (let i = 0; i < msgs.length; i += 1) {
    const m = msgs[i];
    mixTagAndValue(h, m?.id);
    mixTagAndValue(h, m?.status || "delivered");
  }

  const assigns = Array.isArray(s.assignments) ? s.assignments : [];
  mixByte(h, 0x26);
  mixInt(h, assigns.length);
  for (let i = 0; i < assigns.length; i += 1) {
    const a = assigns[i];
    mixTagAndValue(h, a?.bead_id || "");
    mixTagAndValue(h, a?.owner || "");
    mixTagAndValue(h, a?.column || "");
    mixTagAndValue(h, a?.state || "");
    mixTagAndValue(h, a?.run_id || "");
    mixTagAndValue(h, a?.terminal || "");
    mixTagAndValue(h, a?.lease_status || "");
    mixTagAndValue(h, a?.escalation_stage || "");
  }

  const mq = Array.isArray(s.mergeQueue) ? s.mergeQueue : [];
  mixByte(h, 0x27);
  mixInt(h, mq.length);
  for (let i = 0; i < mq.length; i += 1) {
    const q = mq[i];
    mixTagAndValue(h, q?.id);
    mixTagAndValue(h, q?.status || "");
    mixTagAndValue(h, q?.phase || "");
    mixTagAndValue(h, q?.updated_at || "");
  }

  const att = Array.isArray(s.attentionItems) ? s.attentionItems : [];
  mixByte(h, 0x28);
  mixInt(h, att.length);
  for (let i = 0; i < att.length; i += 1) {
    const a = att[i];
    mixTagAndValue(h, a?.id || "");
    mixTagAndValue(h, a?.queued_count || 0);
  }

  const ev = Array.isArray(s.runEvents) ? s.runEvents : [];
  mixByte(h, 0x29);
  mixInt(h, ev.length);
  mixTagAndValue(h, ev[0]?.id || 0);

  const runs = Array.isArray(s.runs) ? s.runs : [];
  mixByte(h, 0x2a);
  mixInt(h, runs.length);
  for (let i = 0; i < runs.length; i += 1) {
    const r = runs[i];
    mixTagAndValue(h, r?.id || "");
    mixTagAndValue(h, r?.status || "");
    mixTagAndValue(h, r?.updated_at || "");
  }
}

function fmix32(x) {
  let v = x | 0;
  v ^= v >>> 16;
  v = Math.imul(v, 0x85ebca6b);
  v ^= v >>> 13;
  v = Math.imul(v, 0xc2b2ae35);
  v ^= v >>> 16;
  return (v >>> 0).toString(16).padStart(8, "0");
}

export function computeFastClientDigest(client) {
  const s = client?.state || {};
  const h = createHasher();

  mixByte(h, 0x10);
  mixTagAndValue(h, Boolean(s.hubOnline));
  mixTagAndValue(h, Boolean(s.bdOnline));
  mixTagAndValue(h, s.localError || "");
  mixTagAndValue(h, s.offlineReason || "");
  mixTagAndValue(h, client?.hubRevision ?? null);
  mixTagAndValue(h, client?.hubEtag ?? null);
  mixTagAndValue(h, client?.localMutationSeq || 0);
  // Do not hash client._stateSyncSeq: client_refresh increments it after digest changes.
  mixTagAndValue(h, client?._optimistic?.version || 0);

  mixByte(h, 0x11);
  mixTagAndValue(h, s.hubApiVersion ?? null);
  mixTagAndValue(h, s.hubVersion || "");
  mixTagAndValue(h, s.hubGitSha || "");
  mixTagAndValue(h, s.hubFeatures, 0);
  mixTagAndValue(h, s.localModMeta?.version || "");
  mixTagAndValue(h, s.localModMeta?.git_sha || "");
  mixTagAndValue(h, s.updates?.checked_at || "");
  mixTagAndValue(h, s.updates?.releases?.[0]?.tag_name || "");
  mixTagAndValue(h, s.updates?.main?.sha || "");
  mixTagAndValue(h, s.updates?.last_error || "");
  mixTagAndValue(h, Boolean(s.bdTokenLoaded));
  mixTagAndValue(h, Boolean(s.hubTokenLoaded));
  mixTagAndValue(h, s.summaryApiKeyStatus || "");
  mixTagAndValue(h, s.identityStatus || "");
  mixTagAndValue(h, s.identityError || "");
  mixTagAndValue(h, s.identityContext?.ownMachine || "");
  mixTagAndValue(h, s.identityContext?.aliasToMachine || null, 0);

  mixByte(h, 0x12);
  mixTagAndValue(h, s.config || null, 0);
  mixByte(h, 0x13);
  mixTagAndValue(h, s.bdContext || null, 0);

  mixBeadsOrderIndependent(h, s.beads);
  mixReadyIds(h, s.readyIds);
  mixMemories(h, s.memories);
  mixTerminalUsage(h, s.terminalUsage);
  mixTerminalActivity(h, s.terminalActivity);
  if (!client?.hubEtag) {
    mixByte(h, 0x14);
    mixTagAndValue(h, s.hubSettings || null, 0);
    mixAgentProfiles(h, s.agentProfiles);
    mixHubCollections(h, s);
  }

  return fmix32(h.h1) + fmix32(h.h2);
}
