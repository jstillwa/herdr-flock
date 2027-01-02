// Data client for the Herdr Team mod (sync engine + re-exports).

import { home, appHome, readTextFile, checking, spaces, panes } from "herdr";
import { expandHome, defaultConfig, parseConfigToml } from "./toml.js";
import {
  buildIdentityContext,
  buildSnapshotEnvelope,
  hasHubFeature,
  isCanonicalMachine,
  isCanonicalTerminal,
  routeForCanonicalMachine,
  routeForCanonicalTerminal,
} from "./views/helpers/identity.js";
import {
  parseJsonSafe,
  withTimeout,
  fetchJson as transportFetchJson,
  fetchSnapshot as transportFetchSnapshot,
  fetchUsage as transportFetchUsage,
  hubRequest as transportHubRequest,
  bdRequest as transportBdRequest,
  writeLocalMirrorFile as transportWriteLocalMirrorFile,
  runTeamCli as transportRunTeamCli,
  runHc as transportRunHc,
  runHcJson as transportRunHcJson,
  inspectRunDiff as transportInspectRunDiff,
  inspectRunDiffHunks as transportInspectRunDiffHunks,
  inspectRunDiffBundle as transportInspectRunDiffBundle,
} from "./client_transport.js";
import {
  buildFleetIndexes,
  buildStaticFleetIndexes,
  captureFleetStateRefs,
  computeTerminalsSignature,
  sameFleetStateRefs,
} from "./views/helpers/fleet_indexes.js";
import {
  teamClientRefreshMethods,
  POLL_INTERVAL_FALLBACK_MS,
  POLL_INTERVAL_SSE_MS,
  POLL_INTERVAL_DEGRADED_MS,
} from "./client_refresh.js";
import { teamClientActions } from "./client_actions.js";
import {
  createBeadCacheState,
  fetchAllReadyBeadsCompat,
} from "./client_beads.js";
import { projectOptimisticState } from "./client_optimistic.js";
import { createOverviewSummariesStore } from "./views/overview/state.js";
import { computeLocalErrorBackoffMs } from "./client_errors.js";
import { isTimeoutErrorMessage, recordDiagEvent } from "./diag_log.js";

export const BG_MAX_CONCURRENCY = 6;
const IDENTITY_DEFAULT_MAX_AGE_MS = 120000;
const BD_CONTEXT_CACHE_TTL_MS = 5 * 60 * 1000;

export class TeamClient {
  constructor() {
    this.config = defaultConfig();
    this.bdToken = "";
    this.hubToken = "";
    this.configLoaded = false;
    this.inFlight = null;
    this.inFlightStartedAt = 0;
    this.refreshEpoch = 0;
    this.identityInFlight = null;
    this.identityInFlightStartedAt = 0;
    this.identityEpoch = 0;
    this.identityLoadedAt = 0;
    this._activeSleep = null;
    this.lastFetchAt = 0;
    this.lastFullRefreshCompletedAt = 0;
    this.lastDigest = "";
    this.hubEtag = null;
    this.hubEtagHubUrl = "";
    this.usageEtag = null;
    this.usageEtagHubUrl = null;
    this._lastUsageRefreshMs = 0;
    this._usageInFlight = null;
    this._localErrorStreak = 0;
    this._localErrorBackoffUntilMs = 0;
    this.hubRevision = null;
    this._hubFailStreak = 0;
    this._bdFailStreak = 0;
    this._hasSyncedHub = false;
    this._hasSyncedBd = false;
    this.lastTransientHubError = "";
    this.lastTransientBdError = "";
    this.lastTransientIdentityError = "";
    this._bdContextLoadedAt = 0;
    this._bdContextUrl = "";
    this._beadCache = createBeadCacheState();
    this.snapshotInFlight = null;
    this.snapshotEpoch = 0;
    this.sseConnected = false;
    this.sseInFlight = null;
    this.sseUnsupported = false;
    this.sseReconnectAttempt = 0;
    this.sseReconnectTimer = null;
    this._sseDebounceTimer = null;
    this._sseDebouncedRevision = null;
    this._lastSseRefreshAt = 0;
    this.sseHubUrl = "";
    this._sseSignal = null;
    this._sseStopped = false;
    this.localMutationSeq = 0;
    this._stateSyncSeq = 0;
    this._fleetIndexesCache = null;
    this._staticFleetCache = null;
    this._pendingMessageAcks = new Map();
    this._launchWatches = [];
    this._launchWatchSeq = 0;
    this._fullAgentStates = new Map();
    this._fullAgentProfiles = new Map();
    this._notesLoadedFull = false;
    this._notesFetchInFlight = null;
    this._overviewSummaries = createOverviewSummariesStore();
    this._optimistic = { seq: 0, version: 0, buckets: new Map() };
    this._bgQueue = [];
    this._bgWake = null;
    this._bgRunGen = 0;
    this._bgStopped = false;
    this._hasBgLoop = false;
    this.state = {
      beads: [],
      readyIds: new Set(),
      memories: [],
      runs: [],
      leases: [],
      assignments: [],
      attentionItems: [],
      messages: [],
      questions: [],
      automations: [],
      automationRuns: [],
      contextRules: [],
      webhooks: [],
      webhookEvents: [],
      chains: [],
      chainRuns: [],
      copilotProposals: [],
      notes: [],
      teams: [],
      runbooks: [],
      runbookRuns: [],
      agentProfiles: [],
      agentStates: [],
      handoffs: [],
      mergeQueue: [],
      runEvents: [],
      terminalActivity: {},
      terminalUsage: {},
      launchFailures: [],
      hubSettings: null,
      hubApiVersion: null,
      hubVersion: "",
      hubGitSha: "",
      hubFeatures: null,
      snapshotMode: "full",
      ackWatermarks: null,
      snapshotTruncated: null,
      hubIdentityVersion: null,
      hubCapabilities: [],
      localModMeta: null,
      updates: null,
      upgradeProbe: null,
      identityContext: null,
      identityStatus: "pending",
      identityError: "",
      bdContext: null,
      bdTokenLoaded: false,
      hubTokenLoaded: false,
      configLoaded: false,
      summaryApiKeyStatus: "unconfigured",
      hubOnline: true,
      bdOnline: true,
      hasSynced: false,
      offlineReason: "",
      localError: "",
      lastSyncMs: 0,
      config: this.config,
    };
  }

  snapshot() {
    const raw = {
      ...this.state,
      launchFailures: [...(this.state.launchFailures || [])],
      config: {
        ...this.config,
        worktree_roots: { ...(this.config.worktree_roots || {}) },
        repos: { ...(this.config.repos || {}) },
        shepherd: { ...(this.config.shepherd || defaultConfig().shepherd) },
        summary: { ...(this.config.summary || defaultConfig().summary) },
        upgrade: { ...(this.config.upgrade || defaultConfig().upgrade) },
      },
    };
    return projectOptimisticState(this, raw);
  }

  _wakeBgLoop() {
    if (typeof this._bgWake === "function") {
      const wake = this._bgWake;
      this._bgWake = null;
      wake();
    }
  }

  enqueueBgTask(taskFn) {
    if (typeof taskFn !== "function") return;
    this._bgQueue.push(taskFn);
    this._wakeBgLoop();
  }

  stopBgLoop() {
    this._bgStopped = true;
    this._hasBgLoop = false;
    this._bgRunGen = (this._bgRunGen || 0) + 1;
    const queued = this._bgQueue.splice(0);
    for (const entry of queued) {
      try {
        entry?.onCancel?.();
      } catch {
        // Cancellation callbacks must not abort loop teardown.
      }
    }
    this._bgQueue.length = 0;
    this._wakeBgLoop();
  }

  clearTransientCaches() {
    this._fleetIndexesCache = null;
    this._staticFleetCache = null;
    if (this._fullAgentStates instanceof Map) this._fullAgentStates.clear();
    if (this._fullAgentProfiles instanceof Map) this._fullAgentProfiles.clear();
    this._notesLoadedFull = false;
    this._notesStale = false;
    this._notesLoadedRevision = null;
    this._notesFetchInFlight = null;
    this._notesRetryAfterMs = 0;
    this._pendingMessageAcks?.clear?.();
    this._shellTailByAddr = {};
    this._windowLabelSync = null;
    this._overviewSummaries = createOverviewSummariesStore();
    this.lastDigest = "";
  }

  async _runBgLoop(asyncCx) {
    this._bgRunGen = (this._bgRunGen || 0) + 1;
    const myGen = this._bgRunGen;
    this._bgStopped = false;
    this._hasBgLoop = true;
    this._wakeBgLoop();
    let genActive = 0;
    const inFlight = new Set();
    const startTask = (task) => {
      genActive += 1;
      let taskPromise;
      try {
        taskPromise = Promise.resolve(task(asyncCx));
      } catch (err) {
        taskPromise = Promise.reject(err);
      }
      const tracked = taskPromise
        .catch(() => {
          // Tasks handle their own rollback and error notification.
        })
        .finally(() => {
          genActive -= 1;
          inFlight.delete(tracked);
          if (this._bgRunGen === myGen) this._wakeBgLoop();
        });
      inFlight.add(tracked);
    };
    try {
      while (!this._bgStopped && this._bgRunGen === myGen) {
        while (
          !this._bgStopped &&
          this._bgRunGen === myGen &&
          this._bgQueue.length > 0 &&
          genActive < BG_MAX_CONCURRENCY
        ) {
          const task = this._bgQueue.shift();
          if (typeof task === "function") {
            startTask(task);
          }
        }
        if (this._bgStopped || this._bgRunGen !== myGen) break;
        if (this._bgQueue.length === 0 || genActive >= BG_MAX_CONCURRENCY) {
          await new Promise((resolve) => {
            this._bgWake = resolve;
          });
          if (this._bgRunGen !== myGen) break;
        }
      }
    } finally {
      if (this._bgRunGen === myGen) {
        this._hasBgLoop = false;
      }
    }
  }

  getFleetIndexes(state, liveAgents, allTerminals, focusedInfo) {
    const targetState = state || this.state;
    const revKey = this.hubRevision === null || this.hubRevision === undefined ? "none" : String(this.hubRevision);
    const optVer = this._optimistic?.version || 0;
    const stateKey = `${revKey}\0${this.localMutationSeq || 0}\0${this._stateSyncSeq || 0}\0${optVer}`;
    const spacesList = (typeof spaces === "function" ? spaces() : []) || [];
    const panesList = (typeof panes === "function" ? panes() : []) || [];
    const termSig = computeTerminalsSignature(liveAgents, allTerminals, focusedInfo, {
      spaces: spacesList,
      panes: panesList,
    });
    const syncSeq = this._windowLabelSync?.seq || 0;
    const key = `${stateKey}\0${syncSeq}\0${termSig}`;
    let cached = this._fleetIndexesCache;
    if (!cached) {
      this._staticFleetCache = null;
    } else if (cached.key === key && sameFleetStateRefs(targetState, cached.refs)) {
      return cached.indexes;
    } else {
      this._fleetIndexesCache = null;
      cached = null;
    }
    let staticCached = this._staticFleetCache;
    let refs = null;
    let staticIndexes = null;
    if (staticCached && staticCached.stateKey === stateKey && sameFleetStateRefs(targetState, staticCached.refs)) {
      staticIndexes = staticCached.staticIndexes;
      refs = staticCached.refs;
    } else {
      this._staticFleetCache = null;
      staticCached = null;
      refs = captureFleetStateRefs(targetState);
      staticIndexes = buildStaticFleetIndexes(targetState);
      this._staticFleetCache = { stateKey, refs, staticIndexes };
    }
    const indexes = buildFleetIndexes(targetState, liveAgents, allTerminals, focusedInfo, {
      syncState: this._windowLabelSync || null,
      staticIndexes,
      spaces: spacesList,
      panes: panesList,
    });
    this._fleetIndexesCache = {
      key,
      refs,
      indexes,
    };
    return indexes;
  }

  hasFeature(name) {
    return hasHubFeature(this.state, name);
  }

  pollIntervalMs() {
    if (this._localErrorStreak > 0) {
      return computeLocalErrorBackoffMs(this._localErrorStreak);
    }
    if (!this.state.hubOnline || !this.state.bdOnline) {
      return POLL_INTERVAL_DEGRADED_MS;
    }
    return this.sseConnected ? POLL_INTERVAL_SSE_MS : POLL_INTERVAL_FALLBACK_MS;
  }

  isPollDue(now = Date.now()) {
    if (!this.state.hasSynced) return true;
    const last = Math.max(this.lastFetchAt || 0, this.lastFullRefreshCompletedAt || 0);
    return now - last >= this.pollIntervalMs();
  }

  async loadConfig(force = false) {
    if (this.configLoaded && !force) return this.config;
    const rawCfg = await readTextFile(`${home()}/.config/herdr-team/config.toml`).catch(() => null);
    this.config = parseConfigToml(rawCfg);
    const sumCfg = this.config.summary || defaultConfig().summary;
    const sumKeyFile = String(sumCfg.api_key_file || "").trim();
    const sumKeyEnv = String(sumCfg.api_key_env || "").trim();
    const sumAuthProvider = String(sumCfg.auth_provider || "").trim();
    const modDir = `${appHome()}/mods/team`;
    const [bdTok, hubTok, sumKeyRaw, authJsonRaw, modJsonRaw, installMetaRaw] = await Promise.all([
      readTextFile(expandHome(this.config.bd_token_file)).catch(() => null),
      readTextFile(expandHome(this.config.hub_token_file)).catch(() => null),
      sumKeyFile ? readTextFile(expandHome(sumKeyFile)).catch(() => null) : Promise.resolve(null),
      (!sumKeyFile && !sumKeyEnv && sumAuthProvider)
        ? readTextFile(expandHome("~/.pi/agent/auth.json")).catch(() => null)
        : Promise.resolve(null),
      readTextFile(`${modDir}/mod.json`).catch(() => null),
      readTextFile(`${modDir}/install-meta.json`).catch(() => null),
    ]);
    const modJson = parseJsonSafe(modJsonRaw);
    const installMeta = parseJsonSafe(installMetaRaw);
    const manifestVer = modJson && typeof modJson === "object" ? String(modJson.version || "").trim() : "";
    const installVer = installMeta && typeof installMeta === "object" ? String(installMeta.version || "").trim() : "";
    const installStale = Boolean(manifestVer && installVer && installVer !== manifestVer);
    const prevCliVer = String(this.state.localModMeta?.cli_version || "").trim();
    const mergedMeta = {};
    if (installMeta && typeof installMeta === "object") {
      if (installStale) {
        if (installMeta.cli_version) mergedMeta.cli_version = String(installMeta.cli_version).trim();
      } else {
        Object.assign(mergedMeta, installMeta);
      }
    }
    const finalVer = (installStale ? manifestVer : String(mergedMeta.version || manifestVer || "")).trim();
    if (finalVer) mergedMeta.version = finalVer;
    if (!mergedMeta.cli_version && prevCliVer) mergedMeta.cli_version = prevCliVer;
    if (mergedMeta.git_sha && !mergedMeta.short_sha) mergedMeta.short_sha = String(mergedMeta.git_sha).slice(0, 7);
    this.state.localModMeta = Object.keys(mergedMeta).length > 0 ? mergedMeta : null;
    this.bdToken = (bdTok || "").trim();
    this.hubToken = (hubTok || "").trim();
    this.state.bdTokenLoaded = Boolean(this.bdToken);
    this.state.hubTokenLoaded = Boolean(this.hubToken);
    if (sumKeyFile) {
      this.state.summaryApiKeyStatus = String(sumKeyRaw || "").trim() ? "loaded" : "missing";
    } else if (sumKeyEnv) {
      this.state.summaryApiKeyStatus = "env";
    } else if (sumAuthProvider) {
      const parsedAuth = parseJsonSafe(authJsonRaw);
      const entry = parsedAuth && typeof parsedAuth === "object" ? parsedAuth[sumAuthProvider] : null;
      const hasKey = Boolean(entry && typeof entry === "object" && typeof entry.key === "string" && entry.key.trim());
      this.state.summaryApiKeyStatus = hasKey ? "loaded" : "missing";
    } else {
      this.state.summaryApiKeyStatus = "unconfigured";
    }
    this.state.config = this.config;
    this.configLoaded = true;
    this.state.configLoaded = true;
    this._stateSyncSeq += 1;
    return this.config;
  }

  bdUrl(path) {
    return `${this.config.bd_url.replace(/\/+$/, "")}${path}`;
  }

  hubUrl(path) {
    return `${this.config.hub_url.replace(/\/+$/, "")}${path}`;
  }

  async fetchJson(url, token, options = {}) {
    return transportFetchJson(url, token, options, this._activeSleep);
  }

  async hubRequest(method, path, { body = undefined, feature = "", opts = {} } = {}) {
    return transportHubRequest(this, method, path, { body, feature, opts });
  }

  async bdRequest(method, path, { body = undefined, opts = {} } = {}) {
    return transportBdRequest(this, method, path, { body, opts });
  }

  async fetchSnapshot(options = {}) {
    const featuresKnown = Array.isArray(this.state.hubFeatures);
    const optimisticHot = !featuresKnown;
    const snapPath = (optimisticHot || this.hasFeature("snapshot_hot"))
      ? "/snapshot?view=hot"
      : "/snapshot";
    try {
      return await transportFetchSnapshot(
        this.hubUrl(snapPath),
        this.hubToken,
        this.hubEtag,
        options,
        this._activeSleep,
      );
    } catch (err) {
      if (optimisticHot && (err?.status === 400 || err?.status === 422)) {
        return transportFetchSnapshot(
          this.hubUrl("/snapshot"),
          this.hubToken,
          this.hubEtag,
          options,
          this._activeSleep,
        );
      }
      throw err;
    }
  }

  async fetchUsage(options = {}) {
    return transportFetchUsage(
      this.hubUrl("/usage"),
      this.hubToken,
      this.usageEtag,
      options,
      this._activeSleep,
    );
  }

  async writeLocalMirrorFile(path, content) {
    return transportWriteLocalMirrorFile(path, content);
  }

  async runTeamCli(args, opts = {}) {
    return transportRunTeamCli(args, opts);
  }

  async inspectRunDiff(run) {
    return transportInspectRunDiff(run, this.state.identityContext);
  }

  async inspectRunDiffHunks(run, opts = {}) {
    return transportInspectRunDiffHunks(run, this.state.identityContext, opts);
  }

  async inspectRunDiffBundle(run, opts = {}) {
    return transportInspectRunDiffBundle(run, this.state.identityContext, opts);
  }

  async discoverIdentity(force = false, opts = {}) {
    if (checking()) return this.state.identityContext;
    const now = Date.now();
    const maxAgeMs = Number(opts?.maxAgeMs) >= 0 ? Number(opts.maxAgeMs) : IDENTITY_DEFAULT_MAX_AGE_MS;
    const staleMs = Number(opts?.staleMs) >= 0 ? Number(opts.staleMs) : 15000;
    if (this.identityInFlight) {
      const ageMs = now - (this.identityInFlightStartedAt || 0);
      const shouldEvict = Boolean(opts?.forceEvict) || ageMs >= staleMs;
      if (!shouldEvict) return this.identityInFlight;
      this.identityEpoch += 1;
      this.identityInFlight = null;
    }
    if (
      !force &&
      this.state.identityContext &&
      this.state.identityStatus === "ready" &&
      now - this.identityLoadedAt < maxAgeMs
    ) {
      return this.state.identityContext;
    }

    const myEpoch = ++this.identityEpoch;
    const sleepFn = typeof opts?.sleep === "function" ? opts.sleep : (this._activeSleep || null);
    const timeoutMs = Number(opts?.timeoutMs) > 0 ? Number(opts.timeoutMs) : 15000;
    const reqOpts = { timeoutMs, ...(sleepFn ? { sleep: sleepFn } : {}) };
    this.identityInFlightStartedAt = now;
    if (this.state.identityStatus !== "ready") {
      this.state.identityStatus = "pending";
      this.state.identityError = "";
    }

    const runDiscovery = (async () => {
      try {
        const [statusJson, machineLsJson] = await withTimeout(
          Promise.all([
            transportRunHcJson(["server", "status", "--json"], reqOpts),
            transportRunHcJson(["machine", "ls", "--json"], reqOpts),
          ]),
          timeoutMs,
          "hc identity discovery",
          sleepFn,
        );
        if (myEpoch !== this.identityEpoch) return this.state.identityContext;
        const ctx = buildIdentityContext(statusJson, machineLsJson);
        this.state.identityContext = ctx;
        this.state.identityStatus = "ready";
        this.state.identityError = "";
        this.lastTransientIdentityError = "";
        this.identityLoadedAt = Date.now();
        this._stateSyncSeq += 1;
        return ctx;
      } catch (err) {
        if (myEpoch !== this.identityEpoch) return this.state.identityContext;
        const errMsg = String(err?.message || err || "Desktop identity discovery failed");
        const isTimeout = isTimeoutErrorMessage(errMsg);
        recordDiagEvent({
          level: "warn",
          event: isTimeout ? "identity_timeout" : "identity_error",
          command: "hc identity discovery",
          timeout_ms: isTimeout ? timeoutMs : undefined,
          error: isTimeout ? "timeout" : "identity_unavailable",
          detail: errMsg,
        });
        const hasValidCached = Boolean(
          this.state.identityContext && this.state.identityStatus === "ready",
        );
        if (hasValidCached && !opts?.clearOnError) {
          this.lastTransientIdentityError = errMsg;
          if (opts?.throwOnError) throw err;
          return this.state.identityContext;
        }
        this.state.identityContext = null;
        this.state.identityStatus = "unavailable";
        this.state.identityError = errMsg;
        this.identityLoadedAt = 0;
        this._stateSyncSeq += 1;
        if (opts?.throwOnError) throw err;
        return null;
      }
    })();

    this.identityInFlight = runDiscovery;
    try {
      return await runDiscovery;
    } finally {
      if (myEpoch === this.identityEpoch) {
        this.identityInFlight = null;
      }
    }
  }

  async ensureIdentityContext(opts = {}) {
    if (checking()) {
      const err = new Error("Identity discovery skipped during check mode");
      err.code = "identity_unavailable";
      throw err;
    }
    const ctx = await this.discoverIdentity(Boolean(opts?.force), {
      ...opts,
      throwOnError: true,
    });
    if (!ctx || !isCanonicalMachine(ctx.ownMachine)) {
      const err = new Error(this.state.identityError || "Desktop identity is unavailable");
      err.code = "identity_unavailable";
      throw err;
    }
    return ctx;
  }

  buildSnapshotEnvelope(terminalsList, machinesList, idCtx, opts = {}) {
    return buildSnapshotEnvelope(terminalsList, machinesList, idCtx, opts);
  }

  async fetchAllReadyBeads(options = {}) {
    return fetchAllReadyBeadsCompat(this, options);
  }

  async fetchBdContext(force = false, options = {}) {
    const now = Date.now();
    const currentBdUrl = this.bdUrl("");
    if (this._bdContextUrl && this._bdContextUrl !== currentBdUrl) {
      this._bdContextLoadedAt = 0;
    }
    this._bdContextUrl = currentBdUrl;
    if (
      !force &&
      this.state.bdContext &&
      this._bdContextLoadedAt > 0 &&
      now - this._bdContextLoadedAt < BD_CONTEXT_CACHE_TTL_MS
    ) {
      return this.state.bdContext;
    }
    const ctx = await this.bdRequest("GET", "/v0/beads/context", { opts: options });
    this._bdContextLoadedAt = Date.now();
    return ctx;
  }

  async saveConfigSettings(args, opts = {}) {
    const cliArgs = ["config", "set", ...(Array.isArray(args) ? args : []), "--sync-hub", "--json"];
    const res = await this.runTeamCli(cliArgs);
    if (res.ok || res.data?.saved) {
      this.configLoaded = false;
      await this.refreshAll(true, opts);
    }
    return res;
  }

  async updateHubSettings(patch, opts = {}) {
    const res = await this.hubRequest("POST", "/settings", { body: patch || {}, opts });
    this.state.hubSettings = res;
    this.localMutationSeq += 1;
    return res;
  }

  async testConfigConnections() {
    return this.runTeamCli(["config", "test", "--json"]);
  }

  async inspectTerminalPrompt(addr, cwd = "", machine = "") {
    let effAddr = String(addr || "").trim();
    let effMachine = String(machine || "").trim();
    const idCtx = this.state.identityContext;
    if (isCanonicalTerminal(effAddr)) {
      const route = routeForCanonicalTerminal(effAddr, idCtx);
      if (!route.ok) {
        return { ok: false, code: 1, data: null, error: route.error };
      }
      effAddr = route.hcTarget;
    }
    if (isCanonicalMachine(effMachine)) {
      const routeM = routeForCanonicalMachine(effMachine, idCtx);
      if (!routeM.ok) {
        return { ok: false, code: 1, data: null, error: routeM.error };
      }
      effMachine = routeM.on || "";
    }
    return this.runTeamCli([
      "prompt",
      "inspect",
      effAddr,
      ...(cwd ? ["--cwd", String(cwd)] : []),
      ...(effMachine ? ["--on", effMachine] : []),
      "--json",
    ]);
  }

  async submitTerminalPromptAnswers(addr, answers, { beadId = "", project = "", promptId = "" } = {}) {
    let effAddr = String(addr || "").trim();
    if (isCanonicalTerminal(effAddr)) {
      const route = routeForCanonicalTerminal(effAddr, this.state.identityContext);
      if (!route.ok) {
        return { ok: false, code: 1, data: null, error: route.error };
      }
      effAddr = route.hcTarget;
    }
    return this.runTeamCli([
      "prompt",
      "answer",
      effAddr,
      "--answers-json",
      JSON.stringify(Array.isArray(answers) ? answers : []),
      ...(promptId ? ["--prompt-id", String(promptId)] : []),
      ...(beadId ? ["--bead", String(beadId)] : []),
      ...(project ? ["--project", String(project)] : []),
      "--json",
    ]);
  }

  async importRoster(sourceDir, projects, machine, opts = {}) {
    const cleanProjects = String(projects || "").trim();
    const cleanMachine = String(machine || "").trim() || "local";
    const res = await this.runTeamCli([
      "import-roster",
      String(sourceDir || "").trim(),
      ...(cleanProjects ? ["--projects", cleanProjects] : []),
      "--machine",
      cleanMachine,
      "--sync-hub",
      "--json",
    ]);
    if (res.ok) await this.refreshAll(true, opts);
    return res;
  }

  async getTeamAgents() {
    const res = await this.runTeamCli(["agents", "list", "--json"]);
    if (res.ok && Array.isArray(res.data)) {
      const prevJson = JSON.stringify(this.state.agentProfiles || []);
      const nextJson = JSON.stringify(res.data);
      this.state.agentProfiles = res.data;
      if (prevJson !== nextJson) this.localMutationSeq += 1;
      return res.data;
    }
    return this.state.agentProfiles;
  }

  async triggerReconcile(opts = {}) {
    await this.loadConfig(false);
    const idCtx = await this.ensureIdentityContext(opts);
    let snapshot = {};
    try {
      const res = await transportRunHc(["ls", "--all", "--json"], {
        timeoutMs: opts?.timeoutMs,
        sleep: opts?.sleep || null,
      });
      if (res.code === 0) snapshot = parseJsonSafe(res.stdout) || {};
    } catch {
      snapshot = {};
    }
    if (!Array.isArray(snapshot.terminals) || snapshot.terminals.length === 0) {
      return null;
    }
    const envelope = this.buildSnapshotEnvelope(
      snapshot.terminals,
      Array.isArray(snapshot.machines) ? snapshot.machines : [],
      idCtx,
    );
    return this.hubRequest("POST", "/reconcile", { body: envelope, opts });
  }

  async reconcileSnapshot(terminalsList, machinesList, opts = {}) {
    if (!Array.isArray(terminalsList) || terminalsList.length === 0) return null;
    const cleanOpts = opts && typeof opts === "object" ? opts : {};
    await this.loadConfig(false);
    if (!this.hubToken) return null;
    try {
      const idCtx = await this.ensureIdentityContext(cleanOpts);
      const envelope = this.buildSnapshotEnvelope(
        terminalsList,
        Array.isArray(machinesList) ? machinesList : [],
        idCtx,
        {
          complete: cleanOpts.complete !== false,
          completeMachines: Array.isArray(cleanOpts.completeMachines) ? cleanOpts.completeMachines : null,
        },
      );
      return await this.hubRequest("POST", "/reconcile", { body: envelope, opts: cleanOpts });
    } catch {
      return null;
    }
  }
}

Object.assign(TeamClient.prototype, teamClientRefreshMethods, teamClientActions);
