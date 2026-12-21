// Agent profile, team preset, state, memory, fleet summary, model, and launch-watch methods for TeamClient.

import { checking } from "herdr";
import { expandHome } from "./toml.js";
import { requireHubFeature } from "./client_transport.js";
import { hubDurableRequest } from "./client_contracts.js";
import { isCanonicalMachine, routeForCanonicalMachine } from "./views/helpers/queue.js";

const SAFE_SLUG_RE = /^[a-z0-9-]{1,32}$/;

export const teamClientStudioActions = {
  async convertAgentProfile({ mode, data, markdown } = {}, opts = {}) {
    if (checking()) return { markdown: "", profile: null };
    const body = { mode };
    if (data !== undefined) body.data = data;
    if (markdown !== undefined) body.markdown = markdown;
    return this.hubRequest("POST", "/agents/convert", { body, feature: "agents_convert", opts });
  },

  async saveAgentProfile(slug, { markdown = undefined, data = undefined } = {}, opts = {}) {
    const cleanInputSlug = String(slug || "").trim();
    if (!SAFE_SLUG_RE.test(cleanInputSlug)) {
      throw new Error(`Invalid agent slug '${cleanInputSlug}'`);
    }
    const body = markdown !== undefined && markdown !== null ? { markdown } : (data || {});
    const res = await this.hubRequest("PUT", `/agents/${encodeURIComponent(cleanInputSlug)}`, { body, opts });
    const agent = res?.agent || res;
    const targetSlug = String(agent?.slug || cleanInputSlug).trim();
    if (!SAFE_SLUG_RE.test(targetSlug)) {
      throw new Error(`Invalid agent slug '${targetSlug}'`);
    }
    const nextAgent = agent && typeof agent === "object"
      ? { ...agent, slug: targetSlug }
      : { slug: targetSlug };
    const list = Array.isArray(this.state.agentProfiles) ? [...this.state.agentProfiles] : [];
    const idx = list.findIndex((p) => p?.slug === targetSlug);
    if (idx >= 0) list[idx] = nextAgent;
    else list.push(nextAgent);
    this.state.agentProfiles = list;
    this.localMutationSeq += 1;

    const canonicalMd = typeof nextAgent?.markdown === "string"
      ? nextAgent.markdown
      : (typeof markdown === "string" ? markdown : null);
    if (canonicalMd !== null) {
      const dir = expandHome(this.config?.agents_dir || "~/.config/herdr-team/agents").replace(/\/+$/, "");
      try {
        await this.writeLocalMirrorFile(`${dir}/${targetSlug}.md`, canonicalMd);
      } catch (mirrorErr) {
        nextAgent._mirrorWarning = String(mirrorErr?.message || mirrorErr);
      }
    }
    return nextAgent;
  },

  async deleteAgentProfile(slug, opts = {}) {
    const cleanSlug = String(slug || "").trim();
    if (!SAFE_SLUG_RE.test(cleanSlug)) {
      throw new Error(`Invalid agent slug '${cleanSlug}'`);
    }
    const res = await this.hubRequest("DELETE", `/agents/${encodeURIComponent(cleanSlug)}`, { opts });
    if (Array.isArray(this.state.agentProfiles)) {
      this.state.agentProfiles = this.state.agentProfiles.filter((p) => p?.slug !== cleanSlug);
    }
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
    if (!SAFE_SLUG_RE.test(cleanInputSlug)) {
      throw new Error(`Invalid team slug '${cleanInputSlug}'`);
    }
    const res = await this.hubRequest("POST", "/teams", { body: payload, opts });
    const targetSlug = String(res?.slug || cleanInputSlug).trim();
    if (!SAFE_SLUG_RE.test(targetSlug)) {
      throw new Error(`Invalid team slug '${targetSlug}'`);
    }
    const nextTeam = res && typeof res === "object" ? { ...res, slug: targetSlug } : { slug: targetSlug };
    const list = Array.isArray(this.state.teams) ? [...this.state.teams] : [];
    const idx = list.findIndex((t) => t?.slug === targetSlug);
    if (idx >= 0) list[idx] = nextTeam;
    else list.push(nextTeam);
    this.state.teams = list;
    this.localMutationSeq += 1;

    const canonicalYaml = typeof nextTeam?.yaml === "string" ? nextTeam.yaml : null;
    if (canonicalYaml !== null) {
      const dir = expandHome(this.config?.teams_dir || "~/.config/herdr-team/teams").replace(/\/+$/, "");
      try {
        await this.writeLocalMirrorFile(`${dir}/${targetSlug}.yaml`, canonicalYaml);
      } catch (mirrorErr) {
        nextTeam._mirrorWarning = String(mirrorErr?.message || mirrorErr);
      }
    }
    return nextTeam;
  },

  async deleteTeamPreset(slug, opts = {}) {
    const cleanSlug = String(slug || "").trim();
    if (!SAFE_SLUG_RE.test(cleanSlug)) {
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
    if (!SAFE_SLUG_RE.test(cleanInputSlug)) {
      throw new Error(`Invalid runbook slug '${cleanInputSlug}'`);
    }
    const res = await this.hubRequest("POST", "/runbooks", { body: payload, feature: "runbooks", opts });
    const targetSlug = String(res?.slug || cleanInputSlug).trim();
    const nextRb = res && typeof res === "object" ? { ...res, slug: targetSlug } : { slug: targetSlug };
    const list = Array.isArray(this.state.runbooks) ? [...this.state.runbooks] : [];
    const idx = list.findIndex((r) => r?.slug === targetSlug);
    if (idx >= 0) list[idx] = nextRb;
    else list.push(nextRb);
    this.state.runbooks = list;
    this.localMutationSeq += 1;
    if (typeof nextRb.yaml === "string") {
      const dir = expandHome(this.config?.runbooks_dir || "~/.config/herdr-team/runbooks").replace(/\/+$/, "");
      try {
        await this.writeLocalMirrorFile(`${dir}/${targetSlug}.yaml`, nextRb.yaml);
      } catch (mirrorErr) {
        nextRb._mirrorWarning = String(mirrorErr?.message || mirrorErr);
      }
    }
    return nextRb;
  },

  async updateRunbook(slug, payload = {}, opts = {}) {
    requireHubFeature(this.state, "runbooks");
    const cleanSlug = String(slug || "").trim();
    if (!SAFE_SLUG_RE.test(cleanSlug)) {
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
    const nextRb = res && typeof res === "object" ? { ...res, slug: cleanSlug } : { slug: cleanSlug };
    const list = Array.isArray(this.state.runbooks) ? [...this.state.runbooks] : [];
    const idx = list.findIndex((r) => r?.slug === cleanSlug);
    if (idx >= 0) list[idx] = nextRb;
    else list.push(nextRb);
    this.state.runbooks = list;
    this.localMutationSeq += 1;
    if (typeof nextRb.yaml === "string") {
      const dir = expandHome(this.config?.runbooks_dir || "~/.config/herdr-team/runbooks").replace(/\/+$/, "");
      try {
        await this.writeLocalMirrorFile(`${dir}/${cleanSlug}.yaml`, nextRb.yaml);
      } catch (mirrorErr) {
        nextRb._mirrorWarning = String(mirrorErr?.message || mirrorErr);
      }
    }
    return nextRb;
  },

  async deleteRunbook(slug, opts = {}) {
    requireHubFeature(this.state, "runbooks");
    const cleanSlug = String(slug || "").trim();
    if (!SAFE_SLUG_RE.test(cleanSlug)) {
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
    return res;
  },

  async getAgentState(agent, project = "global", opts = {}) {
    const rec = await this.hubRequest("GET", `/agent-state/${encodeURIComponent(agent)}?project=global`, { opts });
    if (rec && rec.agent) {
      if (!this._fullAgentStates) this._fullAgentStates = new Map();
      this._fullAgentStates.set(`global::${rec.agent}`, rec);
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
      if (!this._fullAgentStates) this._fullAgentStates = new Map();
      this._fullAgentStates.set(`global::${saved.agent}`, saved);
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
