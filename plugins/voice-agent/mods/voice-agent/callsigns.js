// Pure callsign assignment, normalization, TTS formatting, and roster helpers.

export const CALLSIGN_POOL = [
  "Alpha", "Bravo", "Delta", "Echo", "Fox",
  "Golf", "Hotel", "India", "Juliet", "Kilo",
  "Lima", "Metro", "Nova", "Oscar", "Papa",
  "Quebec", "Romeo", "Sierra", "Tango", "Uniform",
  "Victor", "Whiskey", "Xray", "Yankee", "Zulu",
];

const MAX_TAG_LEN = 16;
const CONSONANT_ACRONYM_RE = /^[BCDFGHJKLMNPQRSTVWXYZ]{2,4}$/;

export function normalizeTag(raw) {
  const cleaned = String(raw ?? "")
    .replace(/[^A-Za-z0-9 -]/g, "")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, MAX_TAG_LEN)
    .trim();
  if (!cleaned) return "";
  if (/[a-z]/.test(cleaned) && cleaned === cleaned.toLowerCase()) {
    return cleaned.replace(/\b[a-z]/g, (ch) => ch.toUpperCase());
  }
  return cleaned;
}

export function callsignKey(raw) {
  return String(raw ?? "").replace(/[\s.-]+/g, "").toLowerCase();
}

export function validateTag(raw, address, resolvedTags = {}) {
  const tag = normalizeTag(raw);
  if (!tag) {
    return { ok: false, tag: "", error: "Callsign cannot be empty" };
  }
  const needle = callsignKey(tag);
  for (const [otherAddr, otherCode] of Object.entries(resolvedTags ?? {})) {
    if (otherAddr === address) continue;
    if (callsignKey(otherCode) === needle) {
      return { ok: false, tag, error: `"${tag}" is already used by ${otherAddr}` };
    }
  }
  return { ok: true, tag, error: null };
}

export function mapsEqual(a, b) {
  const left = a && typeof a === "object" ? a : {};
  const right = b && typeof b === "object" ? b : {};
  const leftKeys = Object.keys(left);
  const rightKeys = Object.keys(right);
  if (leftKeys.length !== rightKeys.length) return false;
  for (const key of leftKeys) {
    if (left[key] !== right[key]) return false;
  }
  return true;
}

function nextPoolWord(used) {
  for (let round = 1; round < 1000; round += 1) {
    const suffix = round === 1 ? "" : ` ${round}`;
    for (const base of CALLSIGN_POOL) {
      const candidate = `${base}${suffix}`;
      if (!used.has(callsignKey(candidate))) return candidate;
    }
  }
  return `Agent ${used.size + 1}`;
}

export function syncCallsigns(agentList, customTags = {}, autoTags = {}) {
  const list = Array.isArray(agentList) ? agentList : [];
  const custom = customTags && typeof customTags === "object" ? customTags : {};
  const auto = autoTags && typeof autoTags === "object" ? autoTags : {};

  const seenAddrs = new Set();
  const liveAddrs = [];
  for (const agent of list) {
    const addr = agent?.address;
    if (!addr || seenAddrs.has(addr)) continue;
    seenAddrs.add(addr);
    liveAddrs.push(addr);
  }

  const used = new Set();
  const resolved = {};
  const nextAuto = {};

  // 1. Reserve valid custom overrides first so auto words never collide with them.
  for (const addr of liveAddrs) {
    const norm = normalizeTag(custom[addr]);
    const key = callsignKey(norm);
    if (norm && key && !used.has(key)) {
      resolved[addr] = norm;
      used.add(key);
    }
  }

  // 2. Preserve existing auto tags for live agents so callsigns do not shift on open/close.
  for (const addr of liveAddrs) {
    if (resolved[addr]) continue;
    const prev = normalizeTag(auto[addr]);
    const key = callsignKey(prev);
    if (prev && key && !used.has(key)) {
      resolved[addr] = prev;
      nextAuto[addr] = prev;
      used.add(key);
    }
  }

  // 3. Assign fresh pool words to any remaining live agents.
  for (const addr of liveAddrs) {
    if (resolved[addr]) continue;
    const word = nextPoolWord(used);
    resolved[addr] = word;
    nextAuto[addr] = word;
    used.add(callsignKey(word));
  }

  return {
    resolved,
    nextAuto,
    changed: !mapsEqual(auto, nextAuto),
  };
}

export function formatSpokenCallsign(code) {
  const clean = normalizeTag(code);
  if (!clean) return "";
  if (CONSONANT_ACRONYM_RE.test(clean)) {
    return `${clean.split("").join(" ")}.`;
  }
  const spaced = clean
    .replace(/([A-Za-z])(\d)/g, "$1 $2")
    .replace(/(\d)([A-Za-z])/g, "$1 $2")
    .replace(/\s+/g, " ")
    .trim();
  return `${spaced}.`;
}

export function formatSpokenSentences(text, code, chunksFn, maxChars = 6000) {
  const raw = String(text ?? "").trim();
  if (!raw) return [];
  const prefix = formatSpokenCallsign(code);
  if (!prefix) return chunksFn(raw.slice(0, maxChars));
  const budget = Math.max(0, maxChars - prefix.length - 1);
  const body = raw.slice(0, budget).trim();
  if (!body) return [];
  return chunksFn(`${prefix} ${body}`);
}

export function buildRosterPayload(agentList, resolvedTags = {}, defaultTarget = null, updatedAt = Date.now()) {
  const list = Array.isArray(agentList) ? agentList : [];
  const tags = resolvedTags && typeof resolvedTags === "object" ? resolvedTags : {};
  const agents = list
    .filter((a) => a?.address)
    .map((a) => ({
      address: a.address,
      code: tags[a.address] ?? "",
      space_name: a.space_name ?? "",
      tab_name: a.tab_name ?? "",
      program: a.program?.name ?? a.app ?? "",
    }));
  const core = {
    default_target: defaultTarget ?? null,
    agents,
  };
  return {
    payload: { updated_at: updatedAt, ...core },
    signature: JSON.stringify(core),
  };
}
