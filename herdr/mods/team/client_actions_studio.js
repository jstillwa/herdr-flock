// Agent profile, team preset, state, memory, fleet summary, model, and launch-watch methods for TeamClient.

import { checking, readTextFile } from "herdr";
import { AGENT_SLUG_RE } from "./constants.js";
import { expandHome } from "./toml.js";
import { requireHubFeature } from "./client_transport.js";
import { hubDurableRequest } from "./client_contracts.js";
import { isCanonicalMachine, routeForCanonicalMachine } from "./views/helpers/queue.js";

const SYNC_MANIFEST_NAME = ".herdr-sync.json";
export const MAX_FULL_AGENT_STATES = 32;

function setBoundedAgentState(client, key, rec) {
  if (!(client._fullAgentStates instanceof Map)) client._fullAgentStates = new Map();
  const cache = client._fullAgentStates;
  if (cache.has(key)) {
    cache.delete(key);
  }
  while (cache.size >= MAX_FULL_AGENT_STATES) cache.delete(cache.keys().next().value);
  cache.set(key, rec);
}

async function recordMirrorInSyncManifest(client, dir, filename) {
  if (checking()) return;
  const manifestPath = `${dir}/${SYNC_MANIFEST_NAME}`;
  const raw = await readTextFile(manifestPath).catch(() => null);
  let managed = [];
  if (raw !== null && raw !== undefined && String(raw).trim() !== "") {
    let parsed;
    try {
      parsed = JSON.parse(String(raw));
    } catch (e) {
      throw new Error(`Invalid sync manifest at ${manifestPath}: ${e?.message || e}`);
    }
    if (
      !parsed ||
      typeof parsed !== "object" ||
      Array.isArray(parsed) ||
      (parsed.managed !== undefined && (!Array.isArray(parsed.managed) || !parsed.managed.every((entry) => typeof entry === "string")))
    ) {
      throw new Error(`Invalid sync manifest structure at ${manifestPath}`);
    }
    managed = parsed.managed || [];
  }
  if (managed.includes(filename)) return;
  const updated = Array.from(new Set([...managed, filename])).sort();
  await client.writeLocalMirrorFile(manifestPath, `${JSON.stringify({ version: 1, managed: updated }, null, 2)}\n`);
}

async function _upsertAndMirror(
  client,
  { listKey, entity, fallbackSlug, label, dirConfigKey, defaultDir, ext, content = null },
) {
  const targetSlug = String(entity?.slug || fallbackSlug || "").trim();
  if (!AGENT_SLUG_RE.test(targetSlug)) {
    throw new Error(`Invalid ${label} slug '${targetSlug}'`);
  }
  const nextEntity = entity && typeof entity === "object"
    ? { ...entity, slug: targetSlug }
    : { slug: targetSlug };
  const list = Array.isArray(client.state[listKey]) ? [...client.state[listKey]] : [];
  const idx = list.findIndex((item) => item?.slug === targetSlug);
  if (idx >= 0) list[idx] = nextEntity;
  else list.push(nextEntity);
  client.state[listKey] = list;
  client.localMutationSeq += 1;

  if (typeof content === "string") {
    const dir = expandHome(client.config?.[dirConfigKey] || defaultDir).replace(/\/+$/, "");
    const filename = `${targetSlug}.${ext}`;
    try {
      await client.writeLocalMirrorFile(`${dir}/${filename}`, content);
      await recordMirrorInSyncManifest(client, dir, filename);
    } catch (mirrorErr) {
      nextEntity._mirrorWarning = String(mirrorErr?.message || mirrorErr);
    }
  }
  return nextEntity;
}

export const teamClientStudioActions = {
  async convertAgentProfile({ mode, data, markdown } = {}, opts = {}) {
    if (checking()) return { markdown: "", profile: null };
    const body = { mode };
    if (data !== undefined) body.data = data;
    if (markdown !== undefined) body.markdown = markdown;
    return this.hubRequest("POST", "/agents/convert", { body, feature: "agents_convert", opts });
  },

  async getAgent(slug, opts = {}) {
    const cleanSlug = String(slug || "").trim();
    if (!AGENT_SLUG_RE.test(cleanSlug)) {
      throw new Error(`Invalid agent slug '${cleanSlug}'`);
    }
    const startMutSeq = this.localMutationSeq || 0;
    const res = await this.hubRequest("GET", `/agents/${encodeURIComponent(cleanSlug)}`, { opts });
    const raw = res?.agent || res;
    if (raw && typeof raw === "object" && !Array.isArray(raw)) {
      if ((this.localMutationSeq || 0) !== startMutSeq) {
        return raw;
      }
      const list = Array.isArray(this.state.agentProfiles) ? [...this.state.agentProfiles] : [];
      const idx = list.findIndex((p) => p?.slug === cleanSlug);
      const existingHash = idx >= 0 ? list[idx]?.content_hash : "";
      const full = {
        ...raw,
        slug: typeof raw.slug === "string" && raw.slug ? raw.slug : cleanSlug,
        ...(raw.content_hash ? {} : (existingHash ? { content_hash: existingHash } : {})),
      };
      if (!this._fullAgentProfiles) this._fullAgentProfiles = new Map();
      const cache = this._fullAgentProfiles;
      if (cache.has(cleanSlug)) {
        cache.delete(cleanSlug);
      } else {
        while (cache.size >= 64) cache.delete(cache.keys().next().value);
      }
      cache.set(cleanSlug, full);
      if (idx >= 0) {
        list[idx] = full;
        this.state.agentProfiles = list;
        this._stateSyncSeq = (this._stateSyncSeq || 0) + 1;
      }
      return full;
    }
    return raw;
  },

  async saveAgentProfile(slug, { markdown = undefined, data = undefined } = {}, opts = {}) {
    const cleanInputSlug = String(slug || "").trim();
    if (!AGENT_SLUG_RE.test(cleanInputSlug)) {
      throw new Error(`Invalid agent slug '${cleanInputSlug}'`);
    }
    const body = markdown !== undefined && markdown !== null ? { markdown } : (data || {});
    const res = await this.hubRequest("PUT", `/agents/${encodeURIComponent(cleanInputSlug)}`, { body, opts });
    const agent = res?.agent || res;
    const canonicalMd = typeof agent?.markdown === "string"
      ? agent.markdown
      : (typeof markdown === "string" ? markdown : null);
    const saved = await _upsertAndMirror(this, {
      listKey: "agentProfiles",
      entity: agent,
      fallbackSlug: cleanInputSlug,
      label: "agent",
      dirConfigKey: "agents_dir",
      defaultDir: "~/.config/herdr-team/agents",
      ext: "md",
      content: canonicalMd,
    });
    this._fullAgentProfiles?.delete(cleanInputSlug);
    if (saved?.slug && saved.slug !== cleanInputSlug) this._fullAgentProfiles?.delete(saved.slug);
    return saved;
  },

  async deleteAgentProfile(slug, opts = {}) {
    const cleanSlug = String(slug || "").trim();
    if (!AGENT_SLUG_RE.test(cleanSlug)) {
      throw new Error(`Invalid agent slug '${cleanSlug}'`);
    }
    const res = await this.hubRequest("DELETE", `/agents/${encodeURIComponent(cleanSlug)}`, { opts });
    if (Array.isArray(this.state.agentProfiles)) {
      this.state.agentProfiles = this.state.agentProfiles.filter((p) => p?.slug !== cleanSlug);
    }
    this._fullAgentProfiles?.delete(cleanSlug);
    this.localMutationSeq += 1;
    const syncRes = await this.runTeamCli(["agents", "sync", "--json"]);
    if (!syncRes.ok) {
      throw new Error(`Deleted on hub, but local sync failed: ${syncRes.error}`);
    }
    return res;
  },

  async exportRoomodes(opts = {}) {
    return this.hubRequest("GET", "/agents/export-roomodes", { feature: "agents_convert", opts });
  },

  async importRoomodes(yaml, defaultHarness = "claude", defaultModel = "sonnet", opts = {}) {
    const res = await this.hubRequest("POST", "/agents/import-roomodes", {
      body: {
        yaml,
        default_harness: defaultHarness || "claude",
        default_model: defaultModel || "sonnet",
      },
      feature: "agents_convert",
      opts,
    });
    const syncRes = await this.runTeamCli(["agents", "sync", "--json"]);
    if (!syncRes.ok) {
      throw new Error(`Imported on hub, but local sync failed: ${syncRes.error}`);
    }
    this.localMutationSeq += 1;
    return res;
  },

  async saveTeamPreset(payload, opts = {}) {
    const cleanInputSlug = String(payload?.slug || "").trim();
    if (!AGENT_SLUG_RE.test(cleanInputSlug)) {
      throw new Error(`Invalid team slug '${cleanInputSlug}'`);
    }
    const res = await this.hubRequest("POST", "/teams", { body: payload, opts });
    const canonicalYaml = typeof res?.yaml === "string" ? res.yaml : null;
    return _upsertAndMirror(this, {
      listKey: "teams",
      entity: res,
      fallbackSlug: cleanInputSlug,
      label: "team",
      dirConfigKey: "teams_dir",
      defaultDir: "~/.config/herdr-team/teams",
      ext: "yaml",
      content: canonicalYaml,
    });
  },

  async deleteTeamPreset(slug, opts = {}) {
    const cleanSlug = String(slug || "").trim();
    if (!AGENT_SLUG_RE.test(cleanSlug)) {
      throw new Error(`Invalid team slug '${cleanSlug}'`);
    }
    const res = await this.hubRequest("DELETE", `/teams/${encodeURIComponent(cleanSlug)}`, { opts });
    if (Array.isArray(this.state.teams)) {
      this.state.teams = this.state.teams.filter((t) => t?.slug !== cleanSlug);
    }
    this.localMutationSeq += 1;
    const syncRes = await this.runTeamCli(["teams", "sync", "--json"]);
    if (!syncRes.ok) {
      throw new Error(`Deleted team on hub, but local sync failed: ${syncRes.error}`);
    }
    return res;
  },

  async previewRunbook(slug, payload = {}, opts = {}) {
    return hubDurableRequest(this, "POST", `/runbooks/${encodeURIComponent(slug)}/preview`, payload || {}, {
      feature: "runbooks",
      opts,
    });
  },

  async launchRunbook(slug, payload = {}, opts = {}) {
    return hubDurableRequest(this, "POST", `/runbooks/${encodeURIComponent(slug)}/launch`, payload || {}, {
      feature: "runbooks",
      opts,
    });
  },

  async saveRunbookFromEpic(payload = {}, opts = {}) {
    const res = await this.hubRequest("POST", "/runbooks/from-epic", {
      body: payload || {},
      feature: "runbooks",
      opts,
    });
    const savedRb = res?.runbook;
    if (savedRb && savedRb.slug) {
      const list = Array.isArray(this.state.runbooks) ? [...this.state.runbooks] : [];
      const idx = list.findIndex((r) => r?.slug === savedRb.slug);
      if (idx >= 0) list[idx] = savedRb;
      else list.push(savedRb);
      this.state.runbooks = list;
      this.localMutationSeq += 1;
    }
    return res;
  },

  async saveRunbook(payload = {}, opts = {}) {
    requireHubFeature(this.state, "runbooks");
    const cleanInputSlug = String(payload?.slug || "").trim();
    if (!AGENT_SLUG_RE.test(cleanInputSlug)) {
      throw new Error(`Invalid runbook slug '${cleanInputSlug}'`);
    }
    const res = await this.hubRequest("POST", "/runbooks", { body: payload, feature: "runbooks", opts });
    const canonicalYaml = typeof res?.yaml === "string" ? res.yaml : null;
    return _upsertAndMirror(this, {
      listKey: "runbooks",
      entity: res,
      fallbackSlug: cleanInputSlug,
      label: "runbook",
      dirConfigKey: "runbooks_dir",
      defaultDir: "~/.config/herdr-team/runbooks",
      ext: "yaml",
      content: canonicalYaml,
    });
  },

  async updateRunbook(slug, payload = {}, opts = {}) {
    requireHubFeature(this.state, "runbooks");
    const cleanSlug = String(slug || "").trim();
    if (!AGENT_SLUG_RE.test(cleanSlug)) {
      throw new Error(`Invalid runbook slug '${cleanSlug}'`);
    }
    const body = payload && typeof payload === "object"
      ? { ...payload, ...(payload.slug === undefined ? { slug: cleanSlug } : {}) }
      : { slug: cleanSlug };
    const res = await this.hubRequest("PUT", `/runbooks/${encodeURIComponent(cleanSlug)}`, {
      body,
      feature: "runbooks",
      opts,
    });
    const canonicalYaml = typeof res?.yaml === "string" ? res.yaml : null;
    return _upsertAndMirror(this, {
      listKey: "runbooks",
      entity: res && typeof res === "object" ? { ...res, slug: cleanSlug } : { slug: cleanSlug },
      fallbackSlug: cleanSlug,
      label: "runbook",
      dirConfigKey: "runbooks_dir",
      defaultDir: "~/.config/herdr-team/runbooks",
      ext: "yaml",
      content: canonicalYaml,
    });
  },

  async deleteRunbook(slug, opts = {}) {
    requireHubFeature(this.state, "runbooks");
    const cleanSlug = String(slug || "").trim();
    if (!AGENT_SLUG_RE.test(cleanSlug)) {
      throw new Error(`Invalid runbook slug '${cleanSlug}'`);
    }
    const res = await this.hubRequest("DELETE", `/runbooks/${encodeURIComponent(cleanSlug)}`, {
      feature: "runbooks",
      opts,
    });
    if (Array.isArray(this.state.runbooks)) {
      this.state.runbooks = this.state.runbooks.filter((r) => r?.slug !== cleanSlug);
    }
    this.localMutationSeq += 1;
    const syncRes = await this.runTeamCli(["runbooks", "sync", "--json"]);
    if (!syncRes.ok) {
      throw new Error(`Deleted runbook on hub, but local sync failed: ${syncRes.error}`);
    }
    return res;
  },

  async getAgentState(agent, opts = {}) {
    const rec = await this.hubRequest("GET", `/agent-state/${encodeURIComponent(agent)}?project=global`, { opts });
    if (rec && rec.agent) {
      setBoundedAgentState(this, `global::${rec.agent}`, rec);
      const list = Array.isArray(this.state.agentStates) ? [...this.state.agentStates] : [];
      const idx = list.findIndex((s) => (s.scope || "global") === "global" && s.agent === rec.agent);
      if (idx >= 0) list[idx] = rec;
      else list.push(rec);
      this.state.agentStates = list;
    }
    return rec;
  },

  async saveAgentState(
    agent,
    {
      memory_md = "",
    } = {},
    opts = {},
  ) {
    const body = { project: "global", memory_md: String(memory_md ?? "") };
    const saved = await this.hubRequest("PUT", `/agent-state/${encodeURIComponent(agent)}`, { body, opts });
    if (saved && saved.agent) {
      setBoundedAgentState(this, `global::${saved.agent}`, saved);
      const list = Array.isArray(this.state.agentStates) ? [...this.state.agentStates] : [];
      const idx = list.findIndex((s) => (s.scope || "global") === "global" && s.agent === saved.agent);
      if (idx >= 0) list[idx] = saved;
      else list.push(saved);
      this.state.agentStates = list;
      this.localMutationSeq += 1;
    }
    return saved;
  },

  async putMemory(key, value, opts = {}) {
    const body = { content: value };
    if (key) body.key = key;
    return this.bdRequest("POST", "/v0/beads/memories", { body, opts });
  },

  async deleteMemory(key, opts = {}) {
    return this.bdRequest("DELETE", `/v0/beads/memories/${encodeURIComponent(key)}`, { opts });
  },

  async getFleetSummaries(opts = {}) {
    const terminal = String(opts.terminal || "").trim();
    const args = [
      "summary",
      "--json",
      ...(terminal ? ["--terminal", terminal] : []),
      ...(opts.cached ? ["--cached"] : []),
      ...(opts.force ? ["--force"] : []),
      ...(opts.background ? ["--background"] : []),
      ...(opts.clearJournal ? ["--clear-journal"] : []),
    ];
    const res = await this.runTeamCli(args);
    return {
      ok: Boolean(res?.ok),
      data: res?.data || null,
      error: res?.ok ? "" : (res?.error || "Failed to load fleet summaries"),
    };
  },

  async listHarnessModels(harness, opts = {}) {
    const h = String(harness || "").trim();
    let machine = String(opts?.machine || opts?.on || "").trim();
    if (isCanonicalMachine(machine)) {
      const route = routeForCanonicalMachine(machine, this.state.identityContext);
      if (!route.ok) {
        return { ok: false, data: null, error: route.error || `Machine ${machine} is unreachable` };
      }
      machine = route.on || "local";
    }
    const refresh = Boolean(opts?.refresh || opts?.force);
    const args = [
      "models",
      "list",
      "--json",
      ...(h ? ["--harness", h] : []),
      ...(machine && machine !== "default" ? ["--on", machine] : []),
      ...(refresh ? ["--refresh"] : []),
    ];
    const res = await this.runTeamCli(args);
    return {
      ok: Boolean(res?.ok),
      data: res?.data || null,
      error: res?.ok ? String(res?.data?.error || "") : (res?.error || res?.data?.error || "Failed to list harness models"),
    };
  },

  registerLaunchWatches(entries, opts = {}) {
    if (!Array.isArray(entries) || entries.length === 0) return;
    const now = Date.now();
    const watchWindowMs = Number(opts?.watchWindowMs) > 0 ? Number(opts.watchWindowMs) : 60000;
    const maxProbes = Number(opts?.maxProbes) > 0 ? Number(opts.maxProbes) : 12;
    this.pruneAndGetLaunchWatches(now);
    const byTarget = new Map(this._launchWatches.map((w) => [w.hcTarget, w]));
    for (const entry of entries) {
      const hcTarget = String(entry?.hcTarget || "").trim();
      if (!hcTarget) continue;
      this._launchWatchSeq += 1;
      byTarget.set(hcTarget, {
        id: `watch:${now}:${this._launchWatchSeq}:${hcTarget}`,
        hcTarget,
        uiAddress: String(entry.uiAddress || hcTarget),
        canonical: String(entry.canonical || ""),
        agent: String(entry.agent || ""),
        runId: String(entry.runId || ""),
        beadId: String(entry.beadId || ""),
        project: String(entry.project || ""),
        team: String(entry.team || opts?.team || ""),
        machine: String(entry.machine || ""),
        retryArgs: Array.isArray(opts?.retryArgs) ? [...opts.retryArgs] : null,
        overlayKind: String(opts?.overlayKind || ""),
        createdAt: now,
        expiresAt: now + watchWindowMs,
        probesRemaining: maxProbes,
      });
    }
    this._launchWatches = Array.from(byTarget.values());
  },

  pruneAndGetLaunchWatches(now = Date.now()) {
    this._launchWatches = (this._launchWatches || []).filter(
      (w) => w && w.hcTarget && w.probesRemaining > 0 && now <= w.expiresAt,
    );
    return [...this._launchWatches];
  },

  removeLaunchWatch(watchId) {
    this._launchWatches = (this._launchWatches || []).filter((w) => w && w.id !== watchId);
  },

  tickLaunchWatch(watchId, now = Date.now()) {
    const next = [];
    for (const w of this._launchWatches || []) {
      if (!w) continue;
      if (w.id === watchId) {
        const remaining = (w.probesRemaining || 0) - 1;
        if (remaining > 0 && now <= w.expiresAt) {
          next.push({ ...w, probesRemaining: remaining });
        }
      } else {
        next.push(w);
      }
    }
    this._launchWatches = next;
  },

  recordLaunchFailures(failures) {
    if (!Array.isArray(failures) || failures.length === 0) return;
    const existing = Array.isArray(this.state.launchFailures) ? [...this.state.launchFailures] : [];
    const keyOf = (f) => String(f?.canonicalTerminal || f?.terminal || f?.id || "");
    const replacedKeys = new Set(failures.map(keyOf).filter(Boolean));
    const kept = existing.filter((f) => !replacedKeys.has(keyOf(f)));
    const next = [...failures, ...kept].slice(0, 20);
    this.state.launchFailures = next;
    this.localMutationSeq += 1;
  },

  dismissLaunchFailure(failureId) {
    if (!failureId) return;
    const prev = Array.isArray(this.state.launchFailures) ? this.state.launchFailures : [];
    const next = prev.filter((f) => f && f.id !== failureId);
    if (next.length !== prev.length) {
      this.state.launchFailures = next;
      this.localMutationSeq += 1;
    }
  },

  clearLaunchFailuresByIds(ids) {
    const idSet = ids instanceof Set ? ids : new Set(Array.isArray(ids) ? ids : []);
    if (idSet.size === 0) return;
    const prev = Array.isArray(this.state.launchFailures) ? this.state.launchFailures : [];
    const next = prev.filter((f) => f && !idSet.has(f.id));
    if (next.length !== prev.length) {
      this.state.launchFailures = next;
      this.localMutationSeq += 1;
    }
  },
};
