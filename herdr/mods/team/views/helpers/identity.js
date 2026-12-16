// Pure permanent core identity validation, normalization, route translation, and snapshot envelope helpers.

export const IDENTITY_VERSION = 1;
export const MIN_HUB_API_VERSION = 1;
export const CORE_PREFIX = "core:";
export const HUMAN_SENTINEL = "human";
export const SERVICE_SENDERS = new Set(["automation", "webhook", "watchdog"]);
const MAX_ID_LEN = 128;
const MAX_TERM_LEN = 64;
const VALIDATION_CACHE_MAX = 1024;
const _canonMachCache = new Map();
const _canonTermCache = new Map();
const _normTermCache = new WeakMap();

function isSafeAsciiId(str, maxLen) {
  const len = str.length;
  if (len === 0 || len > maxLen) return false;
  for (let i = 0; i < len; i += 1) {
    const c = str.charCodeAt(i);
    if (
      (c >= 65 && c <= 90) ||
      (c >= 97 && c <= 122) ||
      (c >= 48 && c <= 57) ||
      c === 46 ||
      c === 95 ||
      c === 45
    ) {
      continue;
    }
    return false;
  }
  return true;
}

export function makeIdentityError(message, code = "invalid_identity") {
  const err = new Error(message);
  err.code = code;
  return err;
}

export function isSafeCoreId(rawId) {
  if (typeof rawId !== "string") return false;
  if (!rawId || rawId.length > MAX_ID_LEN) return false;
  if (rawId.startsWith(CORE_PREFIX) || rawId === "local") return false;
  return isSafeAsciiId(rawId, MAX_ID_LEN);
}

export function isSafeTerminalId(termId) {
  if (typeof termId !== "string") return false;
  return isSafeAsciiId(termId, MAX_TERM_LEN);
}

export function isCanonicalMachine(value) {
  if (typeof value !== "string" || !value.startsWith(CORE_PREFIX)) return false;
  const cached = _canonMachCache.get(value);
  if (cached !== undefined) return cached;
  const ok = isSafeCoreId(value.slice(CORE_PREFIX.length));
  if (_canonMachCache.size >= VALIDATION_CACHE_MAX) _canonMachCache.clear();
  _canonMachCache.set(value, ok);
  return ok;
}

export function isCanonicalTerminal(value) {
  if (typeof value !== "string") return false;
  const cached = _canonTermCache.get(value);
  if (cached !== undefined) return cached;
  const idx = value.indexOf("/");
  const ok = idx > 0 && isCanonicalMachine(value.slice(0, idx)) && isSafeTerminalId(value.slice(idx + 1));
  if (_canonTermCache.size >= VALIDATION_CACHE_MAX) _canonTermCache.clear();
  _canonTermCache.set(value, ok);
  return ok;
}

export function parseCanonicalMachine(value) {
  if (!isCanonicalMachine(value)) {
    throw makeIdentityError(`Invalid canonical machine '${value}'; expected 'core:<id>'`, "invalid_identity");
  }
  return value.slice(CORE_PREFIX.length);
}

export function parseCanonicalTerminal(value) {
  if (!isCanonicalTerminal(value)) {
    throw makeIdentityError(
      `Invalid canonical terminal '${value}'; expected 'core:<id>/<terminal-id>'`,
      "invalid_identity",
    );
  }
  const idx = value.indexOf("/");
  return [value.slice(0, idx), value.slice(idx + 1)];
}

export function formatCanonicalMachine(coreId) {
  if (!isSafeCoreId(coreId)) {
    throw makeIdentityError(`Invalid raw core id '${coreId}'`, "invalid_identity");
  }
  return `${CORE_PREFIX}${coreId}`;
}

export function formatCanonicalTerminal(machineOrId, termId) {
  const mach = isCanonicalMachine(machineOrId) ? machineOrId : formatCanonicalMachine(machineOrId);
  if (!isSafeTerminalId(termId)) {
    throw makeIdentityError(`Invalid terminal id '${termId}'`, "invalid_identity");
  }
  return `${mach}/${termId}`;
}

export function buildIdentityContext(serverStatus, machineLs, discoveredAt = null) {
  if (!serverStatus || typeof serverStatus !== "object" || Array.isArray(serverStatus)) {
    throw makeIdentityError("hc server status did not return a JSON object", "identity_unavailable");
  }
  const core = serverStatus.core;
  if (!core || typeof core !== "object" || Array.isArray(core)) {
    throw makeIdentityError("hc server status missing 'core' object", "identity_unavailable");
  }
  const rawId = core.id;
  if (!isSafeCoreId(rawId)) {
    throw makeIdentityError(
      `hc server status returned missing or invalid core.id (${JSON.stringify(rawId)})`,
      "identity_unavailable",
    );
  }
  const ownCoreId = String(rawId);
  const ownMachine = formatCanonicalMachine(ownCoreId);
  const ownName = String(core.name || "").trim();

  if (!machineLs || typeof machineLs !== "object" || !Array.isArray(machineLs.machines)) {
    throw makeIdentityError("hc machine ls missing 'machines' list", "identity_unavailable");
  }

  const machinesById = {};
  const aliasToMachine = {};
  const machineToAlias = {};

  for (let idx = 0; idx < machineLs.machines.length; idx += 1) {
    const entry = machineLs.machines[idx];
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) {
      throw makeIdentityError(`hc machine ls entry[${idx}] must be an object`, "identity_unavailable");
    }
    const mIdRaw = entry.id;
    if (!isSafeCoreId(mIdRaw)) {
      throw makeIdentityError(
        `hc machine ls entry[${idx}] missing or invalid id (${JSON.stringify(mIdRaw)})`,
        "identity_unavailable",
      );
    }
    const mCoreId = String(mIdRaw);
    const mCanon = formatCanonicalMachine(mCoreId);
    if (mCanon === ownMachine) {
      throw makeIdentityError(
        `hc machine ls entry[${idx}] duplicates local core id '${ownCoreId}'`,
        "identity_unavailable",
      );
    }
    const aliasRaw = entry.name;
    if (typeof aliasRaw !== "string" || !aliasRaw.trim()) {
      throw makeIdentityError(`hc machine ls entry[${idx}] missing remote alias 'name'`, "identity_unavailable");
    }
    const alias = aliasRaw.trim();
    if (alias === "local" || alias.includes("/") || alias.startsWith(CORE_PREFIX)) {
      throw makeIdentityError(`hc machine ls entry[${idx}] has unsafe alias '${alias}'`, "identity_unavailable");
    }
    if (Object.prototype.hasOwnProperty.call(aliasToMachine, alias) && aliasToMachine[alias] !== mCanon) {
      throw makeIdentityError(
        `Ambiguous alias '${alias}' maps to multiple cores: ${aliasToMachine[alias]} and ${mCanon}`,
        "identity_unavailable",
      );
    }
    if (Object.prototype.hasOwnProperty.call(machinesById, mCanon) && machinesById[mCanon].alias !== alias) {
      throw makeIdentityError(
        `Duplicate core '${mCanon}' has conflicting aliases: ${machinesById[mCanon].alias} and ${alias}`,
        "identity_unavailable",
      );
    }

    machinesById[mCanon] = {
      coreId: mCoreId,
      canonicalMachine: mCanon,
      alias,
      state: String(entry.state || "").trim().toLowerCase(),
      host: String(entry.host || "").trim(),
      target: String(entry.target || "").trim(),
      via: Boolean(entry.via),
    };
    aliasToMachine[alias] = mCanon;
    machineToAlias[mCanon] = alias;
  }

  return {
    identityVersion: IDENTITY_VERSION,
    ownCoreId,
    ownMachine,
    ownName,
    machinesById,
    aliasToMachine,
    machineToAlias,
    discoveredAt: discoveredAt || new Date().toISOString(),
  };
}

export function getIdentityContext(state) {
  const ctx = state?.identityContext;
  if (!ctx || typeof ctx !== "object" || !isCanonicalMachine(ctx.ownMachine)) {
    return null;
  }
  return ctx;
}

export function formatRepairReasons(record) {
  const reasons = Array.isArray(record?.repair_reasons) ? record.repair_reasons.filter(Boolean) : [];
  if (reasons.length > 0) return reasons.join(", ");
  const repairs = Array.isArray(record?.identity_repairs) ? record.identity_repairs : [];
  const parts = repairs
    .filter((r) => r && r.status === "unresolved")
    .map((r) => `${r.field || "field"}:${r.reason || "unresolved"}`);
  return parts.join(", ");
}

export function machineDisplayLabel(canonicalOrRawMachine, identityCtx) {
  const clean = String(canonicalOrRawMachine || "").trim();
  if (!clean) return "";
  if (isCanonicalMachine(clean)) {
    if (identityCtx && isCanonicalMachine(identityCtx.ownMachine) && clean === identityCtx.ownMachine) {
      return "local";
    }
    const alias = identityCtx?.machineToAlias?.[clean];
    return alias || clean;
  }
  return clean;
}

export function normalizeMachineId(rawMachine, identityCtx, opts = {}) {
  const clean = String(rawMachine || "").trim();
  const allowEmpty = Boolean(opts?.allowEmpty);
  const isPersisted = Boolean(opts?.isPersisted);

  if (!clean && allowEmpty) {
    return { ok: true, canonical: "", isLocal: false, displayLabel: "", unresolved: false, code: "", error: "" };
  }
  if (!clean && isPersisted) {
    return {
      ok: false,
      canonical: "",
      isLocal: false,
      displayLabel: "",
      unresolved: true,
      code: "identity_unresolved",
      error: "Unresolved missing machine identity",
    };
  }
  if (isCanonicalMachine(clean)) {
    const isLocal = Boolean(identityCtx && isCanonicalMachine(identityCtx.ownMachine) && clean === identityCtx.ownMachine);
    return {
      ok: true,
      canonical: clean,
      isLocal,
      displayLabel: machineDisplayLabel(clean, identityCtx),
      unresolved: false,
      code: "",
      error: "",
    };
  }
  if (clean.startsWith(CORE_PREFIX)) {
    return {
      ok: false,
      canonical: "",
      isLocal: false,
      displayLabel: clean,
      unresolved: true,
      code: "invalid_identity",
      error: `Malformed canonical machine '${clean}'`,
    };
  }
  if (isPersisted) {
    return {
      ok: false,
      canonical: "",
      isLocal: false,
      displayLabel: clean || "unresolved",
      unresolved: true,
      code: "identity_unresolved",
      error: `Unresolved legacy machine '${clean}'`,
    };
  }
  if (!identityCtx || !isCanonicalMachine(identityCtx.ownMachine)) {
    return {
      ok: false,
      canonical: "",
      isLocal: false,
      displayLabel: clean || "",
      unresolved: true,
      code: "identity_unavailable",
      error: "Desktop identity is unavailable",
    };
  }
  if (!clean || clean === "local") {
    return {
      ok: true,
      canonical: identityCtx.ownMachine,
      isLocal: true,
      displayLabel: "local",
      unresolved: false,
      code: "",
      error: "",
    };
  }
  if (Object.prototype.hasOwnProperty.call(identityCtx.aliasToMachine || {}, clean)) {
    return {
      ok: true,
      canonical: identityCtx.aliasToMachine[clean],
      isLocal: false,
      displayLabel: clean,
      unresolved: false,
      code: "",
      error: "",
    };
  }
  return {
    ok: false,
    canonical: "",
    isLocal: false,
    displayLabel: clean,
    unresolved: true,
    code: "invalid_identity",
    error: `Unknown or unresolvable machine '${clean}' on observer ${identityCtx.ownMachine}`,
  };
}

function failTermNorm(code, error, overrides = {}) {
  return {
    ok: false,
    canonical: "",
    machine: "",
    terminalId: "",
    uiAddress: "",
    isLocal: false,
    unresolved: true,
    isSentinel: false,
    code,
    error,
    ...overrides,
  };
}

export function normalizeTerminalAddress(rawAddr, identityCtx, opts = {}) {
  const allowEmpty = Boolean(opts?.allowEmpty);
  const allowHuman = Boolean(opts?.allowHuman);
  const allowServiceSenders = Boolean(opts?.allowServiceSenders);
  const isPersisted = Boolean(opts?.isPersisted);
  const canCache = Boolean(
    !allowEmpty &&
    !allowHuman &&
    !allowServiceSenders &&
    !isPersisted &&
    typeof rawAddr === "string" &&
    identityCtx &&
    typeof identityCtx === "object",
  );
  let ctxCache = null;
  if (canCache) {
    ctxCache = _normTermCache.get(identityCtx);
    if (ctxCache) {
      const hit = ctxCache.get(rawAddr);
      if (hit !== undefined) return hit;
    } else {
      ctxCache = new Map();
      _normTermCache.set(identityCtx, ctxCache);
    }
  }
  const cacheReturn = (res) => {
    if (ctxCache) {
      if (ctxCache.size >= VALIDATION_CACHE_MAX) ctxCache.clear();
      ctxCache.set(rawAddr, Object.freeze(res));
    }
    return res;
  };
  const clean = String(rawAddr || "").trim();

  if (!clean) {
    if (allowEmpty) {
      return {
        ok: true,
        canonical: "",
        machine: "",
        terminalId: "",
        uiAddress: "",
        isLocal: false,
        unresolved: false,
        isSentinel: false,
        code: "",
        error: "",
      };
    }
    return cacheReturn(
      failTermNorm(isPersisted ? "identity_unresolved" : "invalid_identity", "Terminal address is required"),
    );
  }
  if (clean === HUMAN_SENTINEL) {
    if (allowHuman) {
      return {
        ok: true,
        canonical: HUMAN_SENTINEL,
        machine: "",
        terminalId: "",
        uiAddress: HUMAN_SENTINEL,
        isLocal: false,
        unresolved: false,
        isSentinel: true,
        code: "",
        error: "",
      };
    }
    return cacheReturn(
      failTermNorm("invalid_identity", "Sentinel 'human' is not allowed for this terminal field", { isSentinel: true }),
    );
  }
  if (SERVICE_SENDERS.has(clean)) {
    if (allowServiceSenders) {
      return {
        ok: true,
        canonical: clean,
        machine: "",
        terminalId: "",
        uiAddress: clean,
        isLocal: false,
        unresolved: false,
        isSentinel: true,
        code: "",
        error: "",
      };
    }
    return cacheReturn(
      failTermNorm("invalid_identity", `Service sentinel '${clean}' is not allowed for this terminal field`, { isSentinel: true }),
    );
  }
  if (isCanonicalTerminal(clean)) {
    const [mach, termId] = parseCanonicalTerminal(clean);
    const hasCtx = Boolean(identityCtx && isCanonicalMachine(identityCtx.ownMachine));
    const isLocal = Boolean(hasCtx && mach === identityCtx.ownMachine);
    let uiAddress = "";
    if (hasCtx) {
      if (isLocal) uiAddress = termId;
      else if (identityCtx.machineToAlias?.[mach]) uiAddress = `${identityCtx.machineToAlias[mach]}/${termId}`;
    }
    return cacheReturn({
      ok: true,
      canonical: clean,
      machine: mach,
      terminalId: termId,
      uiAddress,
      isLocal,
      unresolved: false,
      isSentinel: false,
      code: "",
      error: "",
    });
  }
  if (clean.startsWith(CORE_PREFIX)) {
    return cacheReturn(failTermNorm("invalid_identity", `Malformed canonical terminal '${clean}'`));
  }
  if (isPersisted) {
    return failTermNorm("identity_unresolved", `Unresolved legacy terminal reference '${clean}'`);
  }
  if (!identityCtx || !isCanonicalMachine(identityCtx.ownMachine)) {
    return cacheReturn(failTermNorm("identity_unavailable", "Desktop identity is unavailable"));
  }
  if (!clean.includes("/")) {
    if (!isSafeTerminalId(clean)) {
      return cacheReturn(failTermNorm("invalid_identity", `Invalid terminal identifier '${clean}'`));
    }
    return cacheReturn({
      ok: true,
      canonical: `${identityCtx.ownMachine}/${clean}`,
      machine: identityCtx.ownMachine,
      terminalId: clean,
      uiAddress: clean,
      isLocal: true,
      unresolved: false,
      isSentinel: false,
      code: "",
      error: "",
    });
  }

  const slashIdx = clean.indexOf("/");
  const prefix = clean.slice(0, slashIdx);
  const termId = clean.slice(slashIdx + 1);
  if (!prefix || !isSafeTerminalId(termId)) {
    return cacheReturn(failTermNorm("invalid_identity", `Invalid terminal address '${clean}'`));
  }
  if (prefix === "local") {
    return cacheReturn({
      ok: true,
      canonical: `${identityCtx.ownMachine}/${termId}`,
      machine: identityCtx.ownMachine,
      terminalId: termId,
      uiAddress: termId,
      isLocal: true,
      unresolved: false,
      isSentinel: false,
      code: "",
      error: "",
    });
  }
  if (Object.prototype.hasOwnProperty.call(identityCtx.aliasToMachine || {}, prefix)) {
    const mach = identityCtx.aliasToMachine[prefix];
    return cacheReturn({
      ok: true,
      canonical: `${mach}/${termId}`,
      machine: mach,
      terminalId: termId,
      uiAddress: `${prefix}/${termId}`,
      isLocal: false,
      unresolved: false,
      isSentinel: false,
      code: "",
      error: "",
    });
  }
  return cacheReturn(
    failTermNorm(
      "invalid_identity",
      `Unknown machine prefix '${prefix}' in '${clean}' on observer ${identityCtx.ownMachine}`,
    ),
  );
}

export function routeForCanonicalMachine(canonicalMachine, identityCtx) {
  const clean = String(canonicalMachine || "").trim();
  if (!isCanonicalMachine(clean)) {
    return {
      ok: false,
      on: null,
      isLocal: false,
      reachable: false,
      displayLabel: clean || "",
      code: "invalid_identity",
      error: `routeForCanonicalMachine requires canonical 'core:<id>', got '${clean}'`,
    };
  }
  if (!identityCtx || !isCanonicalMachine(identityCtx.ownMachine)) {
    return {
      ok: false,
      on: null,
      isLocal: false,
      reachable: false,
      displayLabel: clean,
      code: "identity_unavailable",
      error: "Desktop identity is unavailable",
    };
  }
  if (clean === identityCtx.ownMachine) {
    return { ok: true, on: null, isLocal: true, reachable: true, displayLabel: "local", code: "", error: "" };
  }
  const binding = identityCtx.machinesById?.[clean];
  if (!binding) {
    return {
      ok: false,
      on: null,
      isLocal: false,
      reachable: false,
      displayLabel: clean,
      code: "unreachable_machine",
      error: `Machine ${clean} is not paired with observer ${identityCtx.ownMachine}`,
    };
  }
  if (binding.state && binding.state !== "connected") {
    return {
      ok: false,
      on: binding.alias,
      isLocal: false,
      reachable: false,
      displayLabel: binding.alias,
      code: "unreachable_machine",
      error: `Machine ${clean} (alias '${binding.alias}') is ${binding.state}`,
    };
  }
  return {
    ok: true,
    on: binding.alias,
    isLocal: false,
    reachable: true,
    displayLabel: binding.alias,
    code: "",
    error: "",
  };
}

export function routeForCanonicalTerminal(canonicalTerminal, identityCtx, allTerms = []) {
  const clean = String(canonicalTerminal || "").trim();
  if (!isCanonicalTerminal(clean)) {
    return {
      ok: false,
      canonical: "",
      machine: "",
      terminalId: "",
      uiAddress: "",
      hcTarget: "",
      isLocal: false,
      reachable: false,
      code: "invalid_identity",
      error: `Invalid canonical terminal '${clean}'`,
    };
  }
  const [mach, termId] = parseCanonicalTerminal(clean);
  const machRoute = routeForCanonicalMachine(mach, identityCtx);
  if (!machRoute.ok) {
    return {
      ok: false,
      canonical: clean,
      machine: mach,
      terminalId: termId,
      uiAddress: "",
      hcTarget: "",
      isLocal: machRoute.isLocal,
      reachable: false,
      code: machRoute.code,
      error: machRoute.error,
    };
  }

  let matchedTerm = null;
  if (allTerms instanceof Map) {
    matchedTerm = allTerms.get(clean) || null;
  } else {
    for (const term of allTerms || []) {
      const addr = String(term?.address || "").trim();
      if (!addr) continue;
      const norm = normalizeTerminalAddress(addr, identityCtx);
      if (!norm.ok || norm.canonical !== clean) continue;
      if (!matchedTerm || (matchedTerm.state !== "live" && term.state === "live")) {
        matchedTerm = term;
      }
    }
  }

  const hcTarget = machRoute.isLocal ? termId : `${machRoute.on}/${termId}`;
  const uiAddress = String(matchedTerm?.address || "").trim() || hcTarget;
  return {
    ok: true,
    canonical: clean,
    machine: mach,
    terminalId: termId,
    uiAddress,
    hcTarget,
    isLocal: machRoute.isLocal,
    reachable: true,
    term: matchedTerm,
    code: "",
    error: "",
  };
}

export function hasHubFeature(state, featureName) {
  if (!state || !featureName) return false;
  const apiVer = state.hubApiVersion;
  if (apiVer !== null && apiVer !== undefined && Number(apiVer) < MIN_HUB_API_VERSION) {
    return false;
  }
  if (Array.isArray(state.hubFeatures)) {
    return state.hubFeatures.includes(featureName);
  }
  if (apiVer !== null && apiVer !== undefined) {
    return false;
  }
  return true;
}

export function buildSnapshotEnvelope(terminalsList, machinesList, idCtx, opts = {}) {
  if (!idCtx || !isCanonicalMachine(idCtx.ownMachine)) {
    throw makeIdentityError("Desktop identity is unavailable", "identity_unavailable");
  }
  if (!Array.isArray(terminalsList)) {
    throw makeIdentityError("Snapshot terminals must be an array", "invalid_identity");
  }
  const rawMachines = Array.isArray(machinesList) ? machinesList : [];
  const enrichedMachines = [];
  const connectedRemoteIds = [];

  for (let idx = 0; idx < rawMachines.length; idx += 1) {
    const entry = rawMachines[idx];
    let mName = "";
    let mState = "";
    let mIdRaw = "";
    let extra = {};
    if (entry && typeof entry === "object" && !Array.isArray(entry)) {
      mName = String(entry.name || "").trim();
      mState = String(entry.state || "").trim().toLowerCase();
      mIdRaw = String(entry.id || entry.machine || "").trim();
      extra = entry;
    } else if (typeof entry === "string" && entry.trim()) {
      mName = entry.trim();
      extra = { name: mName };
    } else {
      throw makeIdentityError(`Invalid snapshot machines[${idx}] entry`, "invalid_identity");
    }

    let canon = "";
    if (mIdRaw) {
      canon = isCanonicalMachine(mIdRaw) ? mIdRaw : `core:${mIdRaw}`;
      if (!isCanonicalMachine(canon)) {
        throw makeIdentityError(`Invalid snapshot machine id '${mIdRaw}'`, "invalid_identity");
      }
      if (mName && idCtx.aliasToMachine?.[mName] && idCtx.aliasToMachine[mName] !== canon) {
        throw makeIdentityError(`Snapshot alias '${mName}' disagrees with discovered binding`, "identity_rebound");
      }
    } else if (mName && idCtx.aliasToMachine?.[mName]) {
      canon = idCtx.aliasToMachine[mName];
    } else {
      throw makeIdentityError(
        `Snapshot machine alias '${mName}' has no core ID binding on ${idCtx.ownMachine}`,
        "identity_unavailable",
      );
    }

    const binding = idCtx.machinesById?.[canon];
    const effState = mState || binding?.state || "";
    enrichedMachines.push({
      ...extra,
      id: canon,
      machine: canon,
      name: mName || binding?.alias || "",
      state: effState,
    });
    if ((!effState || effState === "connected") && !connectedRemoteIds.includes(canon)) {
      connectedRemoteIds.push(canon);
    }
  }

  const enrichedTerminals = [];
  for (let idx = 0; idx < terminalsList.length; idx += 1) {
    const term = terminalsList[idx];
    if (!term || typeof term !== "object" || Array.isArray(term)) {
      throw makeIdentityError(`Snapshot terminals[${idx}] must be an object`, "invalid_identity");
    }
    const norm = normalizeTerminalAddress(term.address, idCtx);
    if (!norm.ok) {
      throw makeIdentityError(norm.error || `Invalid snapshot terminal '${term.address}'`, norm.code || "invalid_identity");
    }
    if (term.machine) {
      const rawMach = String(term.machine).trim();
      const machCanon = isCanonicalMachine(rawMach)
        ? rawMach
        : (rawMach === "local" ? idCtx.ownMachine : idCtx.aliasToMachine?.[rawMach] || "");
      if (!machCanon || machCanon !== norm.machine) {
        throw makeIdentityError(
          `Snapshot terminals[${idx}] machine '${term.machine}' disagrees with address '${term.address}'`,
          "invalid_identity",
        );
      }
    }
    enrichedTerminals.push({
      ...term,
      address: norm.canonical,
      machine: norm.machine,
    });
  }

  let effComplete = [];
  if (Array.isArray(opts?.completeMachines)) {
    for (const cm of opts.completeMachines) {
      if (!isCanonicalMachine(cm)) {
        throw makeIdentityError(`complete_machines entry '${cm}' must be canonical 'core:<id>'`, "invalid_identity");
      }
      if (!effComplete.includes(cm)) effComplete.push(cm);
    }
  } else if (opts?.complete === false) {
    effComplete = [];
  } else {
    effComplete = [idCtx.ownMachine, ...connectedRemoteIds];
  }

  return {
    identity_version: IDENTITY_VERSION,
    observer_machine: idCtx.ownMachine,
    local_machine: idCtx.ownMachine,
    captured_at: opts?.capturedAt || new Date().toISOString(),
    complete_machines: effComplete,
    machines: enrichedMachines,
    terminals: enrichedTerminals,
  };
}
