// Domain mutation and query methods attached to TeamClient.prototype.

import { readTextFile } from "herdr";
import { DEFAULT_UPGRADE_REPO } from "./toml.js";
import {
  hasHubFeature,
  isCanonicalMachine,
  isCanonicalTerminal,
  normalizeMachineId,
  normalizeTerminalAddress,
} from "./views/helpers/queue.js";
import { parseJsonSafe, requireHubFeature } from "./client_transport.js";
import { teamClientStudioActions } from "./client_actions_studio.js";
import { teamClientInboxActions } from "./client_actions_inbox.js";
import { applyBeadProjectMutation } from "./views/helpers/preflight.js";

const STAGE_LABELS = ["stage:review", "stage:needs-human", "stage:failed"];
const LEGACY_STAGE_LABELS = ["review", "needs-human", "failed"];
const ALL_STAGE_LABELS = [...STAGE_LABELS, ...LEGACY_STAGE_LABELS];
const MOVE_TARGET_COLUMNS = new Set(["Ready", "In Progress", "Awaiting merge", "Review", "Needs You", "Done"]);

function isStageOrLegacyLabel(label) {
  const clean = String(label || "").trim();
  return clean.startsWith("stage:") || LEGACY_STAGE_LABELS.includes(clean);
}

function collectStageLabelsToRemove(labels, exclude = null) {
  if (!Array.isArray(labels)) {
    return ALL_STAGE_LABELS.filter((lbl) => lbl !== exclude);
  }
  const seen = new Set();
  const out = [];
  for (const raw of labels) {
    const lbl = String(raw || "").trim();
    if (lbl && lbl !== exclude && isStageOrLegacyLabel(lbl) && !seen.has(lbl)) {
      seen.add(lbl);
      out.push(lbl);
    }
  }
  return out;
}

function mergeStageRemoval(beadLabels, exclude = null) {
  const seen = new Set();
  const out = [];
  for (const raw of [...(Array.isArray(beadLabels) ? beadLabels : []), ...ALL_STAGE_LABELS]) {
    const lbl = String(raw || "").trim();
    if (lbl && lbl !== exclude && isStageOrLegacyLabel(lbl) && !seen.has(lbl)) {
      seen.add(lbl);
      out.push(lbl);
    }
  }
  out.push("archived");
  return out;
}

function normalizeMessageStatusBody(client, payload) {
  const body = { ...(payload || {}) };
  if (body.delivered_to !== undefined && body.delivered_to !== null) {
    const rawRecip = String(body.delivered_to).trim();
    if (isCanonicalTerminal(rawRecip)) {
      body.delivered_to = rawRecip;
    } else {
      const norm = normalizeTerminalAddress(rawRecip, client.state.identityContext);
      if (!norm.ok || !isCanonicalTerminal(norm.canonical)) {
        const err = new Error(norm.error || `delivered_to must be canonical 'core:<id>/<terminal-id>', got '${rawRecip}'`);
        err.code = norm.code || "invalid_identity";
        throw err;
      }
      body.delivered_to = norm.canonical;
    }
  }
  return body;
}

async function normalizeDurableTargetBody(client, payload, opts = {}) {
  const body = { ...(payload || {}) };
  if (body.machine !== undefined && body.machine !== null) {
    const rawMach = String(body.machine).trim();
    if (!rawMach) {
      body.machine = "";
    } else if (isCanonicalMachine(rawMach)) {
      body.machine = rawMach;
    } else {
      if (!client.state.identityContext && client.state.identityStatus === "pending") {
        await client.discoverIdentity(false, { throwOnError: false, ...opts }).catch(() => null);
      }
      const norm = normalizeMachineId(rawMach, client.state.identityContext);
      if (!norm.ok || !isCanonicalMachine(norm.canonical)) {
        const err = new Error(norm.error || `machine must be empty or canonical 'core:<id>', got '${rawMach}'`);
        err.code = norm.code || "invalid_identity";
        throw err;
      }
      body.machine = norm.canonical;
    }
  }
  return body;
}

async function hubDurableRequest(client, method, path, payload, { feature = "", opts = {} } = {}) {
  if (feature) requireHubFeature(client.state, feature);
  const body = await normalizeDurableTargetBody(client, payload, opts);
  return client.hubRequest(method, path, { body, feature, opts });
}

function extractUpdatesPayload(data, defaultRepo = DEFAULT_UPGRADE_REPO) {
  if (!data || typeof data !== "object") return null;
  if (data.updates && typeof data.updates === "object" && !Array.isArray(data.updates)) {
    return data.updates;
  }
  if (Array.isArray(data.releases) || data.main || data.checked_at) {
    return {
      repo: data.repo || defaultRepo,
      checked_at: data.checked_at || "",
      releases: Array.isArray(data.releases) ? data.releases : [],
      main: data.main && typeof data.main === "object" ? data.main : null,
      unreleased_changelog: data.unreleased_changelog || "",
      last_error: data.last_error || "",
    };
  }
  return null;
}

function applyCliUpdateProbe(client, data) {
  const defaultRepo = client.config?.upgrade?.repo || DEFAULT_UPGRADE_REPO;
  const obj = data && typeof data === "object" ? data : null;
  if (obj) client.state.upgradeProbe = obj;
  const payload = extractUpdatesPayload(obj, defaultRepo);
  if (payload) client.state.updates = payload;
  if (obj?.server?.version) client.state.hubVersion = String(obj.server.version).trim();
  if (obj?.server?.git_sha) client.state.hubGitSha = String(obj.server.git_sha).trim();
  const cliVer = String(obj?.client?.cli_version || obj?.client?.version || "").trim();
  if (cliVer) {
    client.state.localModMeta = { ...(client.state.localModMeta || {}), cli_version: cliVer };
  }
  client.localMutationSeq += 1;
  return payload;
}

export const teamClientActions = {
  async getBeadDetail(id, opts = {}) {
    return this.bdRequest(
      "GET",
      `/v0/beads/issues/${encodeURIComponent(id)}?include_comments=true&include_dependents=true`,
      { opts },
    );
  },

  async createBead({
    title,
    issue_type = "task",
    description = undefined,
    priority = undefined,
    labels = undefined,
    assignee = undefined,
    parent_id = undefined,
  } = {}, opts = {}) {
    const body = { actor: "herdr-team", title, issue_type };
    if (description !== undefined && description !== "") body.description = description;
    if (priority !== undefined && priority !== null) body.priority = priority;
    if (Array.isArray(labels) && labels.length > 0) body.labels = labels;
    if (assignee) body.assignee = assignee;
    if (parent_id) body.parent_id = parent_id;
    return this.bdRequest("POST", "/v0/beads/issues", { body, opts });
  },

  async updateBead(id, patch, opts = {}) {
    const nextPatch = { ...(patch || {}) };
    if (nextPatch.status !== undefined && nextPatch.status !== null && String(nextPatch.status).trim() !== "") {
      const addSet = new Set(Array.isArray(nextPatch.add_labels) ? nextPatch.add_labels : []);
      const mergedRemove = Array.isArray(nextPatch.remove_labels) ? [...nextPatch.remove_labels] : [];
      for (const lbl of ALL_STAGE_LABELS) {
        if (!addSet.has(lbl) && !mergedRemove.includes(lbl)) {
          mergedRemove.push(lbl);
        }
      }
      nextPatch.remove_labels = mergedRemove;
    }
    return this.bdRequest("PATCH", `/v0/beads/issues/${encodeURIComponent(id)}`, {
      body: { actor: "herdr-team", patch: nextPatch },
      opts,
    });
  },

  async closeBead(id, reason = undefined, opts = {}) {
    const body = { actor: "herdr-team" };
    if (reason) body.reason = reason;
    const closed = await this.bdRequest("POST", `/v0/beads/issues/${encodeURIComponent(id)}:close`, {
      body,
      opts,
    });
    const removeLabels = collectStageLabelsToRemove(closed?.labels);
    if (removeLabels.length > 0) {
      return this.updateBead(id, { remove_labels: removeLabels }, opts);
    }
    return closed;
  },

  async reopenBead(id, reason = undefined, opts = {}) {
    const body = { actor: "herdr-team" };
    if (reason) body.reason = reason;
    const reopened = await this.bdRequest("POST", `/v0/beads/issues/${encodeURIComponent(id)}:reopen`, {
      body,
      opts,
    });
    if (!opts?.skipStageCleanup) {
      const removeLabels = collectStageLabelsToRemove(reopened?.labels);
      if (removeLabels.length > 0) {
        return this.updateBead(id, { remove_labels: removeLabels }, opts);
      }
    }
    return reopened;
  },

  async moveBeadToColumn(bead, targetCol, opts = {}) {
    if (!bead || !bead.id) throw new Error("Missing bead id");
    if (!MOVE_TARGET_COLUMNS.has(targetCol)) {
      throw new Error(`Unsupported target column: ${targetCol}`);
    }
    const beadId = bead.id;
    if (targetCol === "Done") {
      return this.closeBead(beadId, "Closed from Board", opts);
    }
    if (bead.status === "closed") {
      await this.reopenBead(beadId, undefined, { ...opts, skipStageCleanup: true });
    }
    if (targetCol === "Ready") {
      return this.updateBead(beadId, {
        status: "open",
        remove_labels: mergeStageRemoval(bead.labels),
      }, opts);
    }
    if (targetCol === "In Progress") {
      return this.updateBead(beadId, {
        status: "in_progress",
        remove_labels: mergeStageRemoval(bead.labels),
      }, opts);
    }
    if (targetCol === "Awaiting merge" || targetCol === "Review") {
      return this.updateBead(beadId, {
        status: "in_progress",
        add_labels: ["stage:review"],
        remove_labels: mergeStageRemoval(bead.labels, "stage:review"),
      }, opts);
    }
    return this.updateBead(beadId, {
      add_labels: ["stage:needs-human"],
      remove_labels: mergeStageRemoval(bead.labels, "stage:needs-human"),
    }, opts);
  },

  async archiveBeads(beadIds, opts = {}) {
    const ids = Array.from(
      new Set(
        (Array.isArray(beadIds) ? beadIds : [])
          .map((x) => String(x || "").trim())
          .filter(Boolean),
      ),
    );
    if (ids.length === 0) return { archived: 0, errors: [], updatedBeads: {} };
    await this.loadConfig(false);
    let archived = 0;
    const errors = [];
    const updatedBeads = {};
    const batchSize = 6;
    for (let i = 0; i < ids.length; i += batchSize) {
      const batch = ids.slice(i, i + batchSize);
      const settled = await Promise.allSettled(
        batch.map((id) => this.updateBead(id, { add_labels: ["archived"] }, opts)),
      );
      for (let j = 0; j < settled.length; j++) {
        if (settled[j].status === "fulfilled") {
          archived += 1;
          const val = settled[j].value;
          if (val && val.id) {
            updatedBeads[val.id] = val;
          }
        } else {
          errors.push({
            id: batch[j],
            error: String(settled[j].reason?.message || settled[j].reason || "archive failed"),
          });
        }
      }
    }
    return { archived, errors, updatedBeads };
  },

  async unarchiveBead(beadId, opts = {}) {
    if (!beadId) throw new Error("Missing bead id");
    return this.updateBead(beadId, { remove_labels: ["archived"] }, opts);
  },

  async setBeadProject(beadOrId, project, opts = {}) {
    return applyBeadProjectMutation(this, beadOrId, project, opts);
  },

  async deleteBead(beadId, opts = {}) {
    if (!beadId) throw new Error("Missing bead id");
    return this.bdRequest("POST", "/v0/beads/issues:delete", {
      body: { ids: [beadId], actor: "operator", force: true },
      opts,
    });
  },

  async addBeadComment(id, text, author = "human", opts = {}) {
    return this.bdRequest("POST", `/v0/beads/issues/${encodeURIComponent(id)}/comments`, {
      body: { author, text },
      opts,
    });
  },

  async addBeadDependency(id, dependsOnId, depType = "blocks", opts = {}) {
    const issueId = String(id || "").trim();
    const blockerId = String(dependsOnId || "").trim();
    if (!issueId || !blockerId) throw new Error("Missing bead id or blocker id");
    const rawType = String(depType || "blocks").trim() || "blocks";
    const normType = (rawType === "blocked-by" || rawType === "depends-on") ? "blocks" : rawType;
    return this.bdRequest("POST", "/v0/beads/dependencies:add", {
      body: {
        actor: "herdr-team",
        edges: [{ issue_id: issueId, depends_on_id: blockerId, type: normType }],
      },
      opts,
    });
  },

  async removeBeadDependency(id, dependsOnId, opts = {}) {
    const issueId = String(id || "").trim();
    const blockerId = String(dependsOnId || "").trim();
    if (!issueId || !blockerId) throw new Error("Missing bead id or blocker id");
    return this.bdRequest("POST", "/v0/beads/dependencies:remove", {
      body: {
        actor: "herdr-team",
        issue_id: issueId,
        depends_on_id: blockerId,
      },
      opts,
    });
  },

  async createAutomation(payload, opts = {}) {
    return hubDurableRequest(this, "POST", "/automations", payload, { opts });
  },

  async updateAutomation(id, patch, opts = {}) {
    return hubDurableRequest(this, "PATCH", `/automations/${encodeURIComponent(id)}`, patch, { opts });
  },

  async deleteAutomation(id, opts = {}) {
    return this.hubRequest("DELETE", `/automations/${encodeURIComponent(id)}`, { opts });
  },

  async runAutomation(id, opts = {}) {
    return this.hubRequest("POST", `/automations/${encodeURIComponent(id)}/run`, { opts });
  },

  async createContextRule(payload, opts = {}) {
    return this.hubRequest("POST", "/context-rules", { body: payload, feature: "context_rules", opts });
  },

  async updateContextRule(id, patch, opts = {}) {
    return this.hubRequest("PATCH", `/context-rules/${encodeURIComponent(id)}`, {
      body: patch,
      feature: "context_rules",
      opts,
    });
  },

  async deleteContextRule(id, opts = {}) {
    return this.hubRequest("DELETE", `/context-rules/${encodeURIComponent(id)}`, {
      feature: "context_rules",
      opts,
    });
  },

  async createWebhook(payload, opts = {}) {
    return hubDurableRequest(this, "POST", "/webhooks", payload, { feature: "webhooks", opts });
  },

  async updateWebhook(wid, patch, opts = {}) {
    return hubDurableRequest(this, "PATCH", `/webhooks/${encodeURIComponent(wid)}`, patch, {
      feature: "webhooks",
      opts,
    });
  },

  async rotateWebhookSecret(wid, opts = {}) {
    return this.hubRequest("POST", `/webhooks/${encodeURIComponent(wid)}/rotate-secret`, {
      feature: "webhooks",
      opts,
    });
  },

  async deleteWebhook(wid, opts = {}) {
    return this.hubRequest("DELETE", `/webhooks/${encodeURIComponent(wid)}`, {
      feature: "webhooks",
      opts,
    });
  },

  async approveWebhookEvent(eid, opts = {}) {
    return this.hubRequest("POST", `/webhook-events/${encodeURIComponent(eid)}/approve`, {
      feature: "webhooks",
      opts,
    });
  },

  async rejectWebhookEvent(eid, opts = {}) {
    return this.hubRequest("POST", `/webhook-events/${encodeURIComponent(eid)}/reject`, {
      feature: "webhooks",
      opts,
    });
  },

  async createChain(payload, opts = {}) {
    return hubDurableRequest(this, "POST", "/chains", payload, { feature: "chains", opts });
  },

  async updateChain(cid, patch, opts = {}) {
    return hubDurableRequest(this, "PATCH", `/chains/${encodeURIComponent(cid)}`, patch, {
      feature: "chains",
      opts,
    });
  },

  async deleteChain(cid, opts = {}) {
    return this.hubRequest("DELETE", `/chains/${encodeURIComponent(cid)}`, {
      feature: "chains",
      opts,
    });
  },

  async triggerChain(cid, payload = {}, opts = {}) {
    return this.hubRequest("POST", `/chains/${encodeURIComponent(cid)}/trigger`, {
      body: payload || {},
      feature: "chains",
      opts,
    });
  },

  async advanceChainRun(crId, payload, opts = {}) {
    return this.hubRequest("POST", `/chain-runs/${encodeURIComponent(crId)}/advance`, {
      body: payload,
      feature: "chains",
      opts,
    });
  },

  async stopChainRun(crId, opts = {}) {
    return this.hubRequest("POST", `/chain-runs/${encodeURIComponent(crId)}/stop`, {
      feature: "chains",
      opts,
    });
  },

  async deliverMessageNow(msgId, opts = {}) {
    return this.hubRequest("POST", `/messages/${encodeURIComponent(msgId)}/deliver`, { opts });
  },

  async deliverMessages(opts = {}) {
    return this.hubRequest("POST", "/messages/deliver", { opts });
  },

  async claimMessage(msgId, payload = {}, opts = {}) {
    return this.hubRequest("POST", `/messages/${encodeURIComponent(msgId)}/claim`, {
      body: payload || {},
      opts,
    });
  },

  async ackMessage(msgId, payload = {}, opts = {}) {
    return this.hubRequest("POST", `/messages/${encodeURIComponent(msgId)}/ack`, {
      body: normalizeMessageStatusBody(this, payload),
      opts,
    });
  },

  async updateMessageStatus(msgId, patch, opts = {}) {
    return this.hubRequest("PATCH", `/messages/${encodeURIComponent(msgId)}`, {
      body: normalizeMessageStatusBody(this, patch),
      opts,
    });
  },

  async deleteMessage(msgId, opts = {}) {
    return this.hubRequest("DELETE", `/messages/${encodeURIComponent(msgId)}`, { opts });
  },

  async updateRun(runId, patch, opts = {}) {
    return this.hubRequest("PATCH", `/runs/${encodeURIComponent(runId)}`, {
      body: patch || {},
      opts,
    });
  },

  async stopRun(runId, payload = {}, opts = {}) {
    const cleanId = String(runId || "").trim();
    if (!cleanId) return null;
    const rawPayload = payload && typeof payload === "object" ? payload : {};
    return this.hubRequest("POST", `/runs/${encodeURIComponent(cleanId)}/stop`, {
      body: {
        ...rawPayload,
        reason: rawPayload.reason || "stopped by operator",
      },
      opts,
    });
  },

  async createNote(payload, opts = {}) {
    return this.hubRequest("POST", "/notes", { body: payload, opts });
  },

  async deleteNote(id, opts = {}) {
    return this.hubRequest("DELETE", `/notes/${encodeURIComponent(id)}`, { opts });
  },

  async approveCopilotProposal(id, payload = {}, opts = {}) {
    return this.hubRequest("POST", `/copilot/proposals/${encodeURIComponent(id)}/approve`, {
      body: payload || {},
      feature: "shepherd_copilot",
      opts,
    });
  },

  async rejectCopilotProposal(id, payload = {}, opts = {}) {
    return this.hubRequest("POST", `/copilot/proposals/${encodeURIComponent(id)}/reject`, {
      body: payload || {},
      feature: "shepherd_copilot",
      opts,
    });
  },

  async runShepherdTriage(payload = {}, opts = {}) {
    return this.hubRequest("POST", "/shepherd/triage", {
      body: payload || {},
      feature: "shepherd_copilot",
      opts,
    });
  },

  async generateShepherdDigest(payload = {}, opts = {}) {
    return this.hubRequest("POST", "/shepherd/digest", {
      body: payload || {},
      feature: "shepherd_copilot",
      opts,
    });
  },

  async runShepherdRetro(payload = {}, opts = {}) {
    return this.hubRequest("POST", "/shepherd/retro", {
      body: payload || {},
      feature: "shepherd_copilot",
      opts,
    });
  },

  async runShepherdMemoryUpkeep(payload = {}, opts = {}) {
    return this.hubRequest("POST", "/shepherd/memory-upkeep", {
      body: payload || {},
      feature: "shepherd_copilot",
      opts,
    });
  },

  async actMemoryUpkeepItem(id, payload = {}, opts = {}) {
    return this.hubRequest("POST", `/copilot/proposals/${encodeURIComponent(id)}/memory-upkeep/item`, {
      body: payload || {},
      feature: "shepherd_copilot",
      opts,
    });
  },

  async logMessage({
    from_addr = "human",
    to_addr,
    from_agent = "",
    to_agent = "",
    project = "",
    kind = "note",
    mode = "steer",
    bead_id = "",
    run_id = "",
    body,
    status = undefined,
    delivered = undefined,
    last_error = "",
  } = {}, opts = {}) {
    try {
      if (!to_addr || !String(body || "").trim()) return null;
      await this.loadConfig(false);
      if (!this.state.identityContext && this.state.identityStatus === "pending") {
        await this.discoverIdentity(false, { throwOnError: false, ...opts }).catch(() => null);
      }
      const idCtx = this.state.identityContext;
      const normFrom = normalizeTerminalAddress(from_addr, idCtx, {
        allowHuman: true,
        allowServiceSenders: true,
      });
      const normTo = normalizeTerminalAddress(to_addr, idCtx, {
        allowHuman: true,
      });
      if (!normFrom.ok || !normTo.ok) {
        return null;
      }
      const cleanStatus = String(status ?? "").trim()
        || (delivered === undefined ? "delivered" : (delivered ? "delivered" : "failed"));
      return await this.hubRequest("POST", "/messages", {
        body: {
          from_addr: normFrom.canonical,
          to_addr: normTo.canonical,
          from_agent: String(from_agent || ""),
          to_agent: String(to_agent || ""),
          project: String(project || ""),
          kind,
          mode,
          bead_id: bead_id || "",
          run_id: run_id || "",
          body: String(body),
          status: cleanStatus,
          last_error: String(last_error || ""),
        },
        opts,
      });
    } catch {
      return null;
    }
  },

  async enqueueMergeQueue(payload = {}, opts = {}) {
    return this.hubRequest("POST", "/merge-queue", {
      body: payload,
      feature: "merge_queue",
      opts,
    });
  },

  async processMergeQueue(payload = {}, opts = {}) {
    return this.hubRequest("POST", "/merge-queue/process", {
      body: payload,
      feature: "merge_queue",
      opts,
    });
  },

  async retryMergeQueue(itemId, payload = {}, opts = {}) {
    return this.hubRequest("POST", `/merge-queue/${encodeURIComponent(itemId)}/retry`, {
      body: payload,
      feature: "merge_queue",
      opts,
    });
  },

  async cancelMergeQueue(itemId, opts = {}) {
    return this.hubRequest("POST", `/merge-queue/${encodeURIComponent(itemId)}/cancel`, {
      feature: "merge_queue",
      opts,
    });
  },

  async setRepoVerifyCmd(repo, cmd = null, opts = {}) {
    return this.hubRequest("PATCH", "/settings", {
      body: { repo_verify_cmds: { [repo]: cmd } },
      feature: "merge_queue",
      opts,
    });
  },

  async getRunEvents({ beadId = "", runId = "", kind = "", sinceId = null, limit = 200 } = {}, opts = {}) {
    if (!hasHubFeature(this.state, "run_events") || !this.state.hubOnline) return [];
    await this.loadConfig(false);
    if (!this.hubToken) return [];
    const params = [];
    if (beadId) params.push(`bead_id=${encodeURIComponent(String(beadId))}`);
    if (runId) params.push(`run_id=${encodeURIComponent(String(runId))}`);
    if (kind) params.push(`kind=${encodeURIComponent(String(kind))}`);
    if (sinceId !== null && sinceId !== undefined) {
      params.push(`since_id=${encodeURIComponent(String(sinceId))}`);
    }
    if (limit) params.push(`limit=${encodeURIComponent(String(limit))}`);
    const qs = params.length > 0 ? `?${params.join("&")}` : "";
    try {
      const res = await this.hubRequest("GET", `/run-events${qs}`, { opts });
      return Array.isArray(res?.items) ? res.items : [];
    } catch (err) {
      if (err?.status === 404) return [];
      throw err;
    }
  },

  async checkForUpdates(force = true, opts = {}) {
    if (this.state.hubOnline && hasHubFeature(this.state, "updates")) {
      const reqOpts = { ...opts, timeoutMs: Number(opts?.timeoutMs) > 0 ? Number(opts.timeoutMs) : 45000 };
      const res = await this.hubRequest("POST", "/updates/check", {
        body: { force: Boolean(force) },
        feature: "updates",
        opts: reqOpts,
      });
      if (res && typeof res === "object") {
        if (res.hub_version) this.state.hubVersion = String(res.hub_version).trim();
        if (res.hub_git_sha) this.state.hubGitSha = String(res.hub_git_sha).trim();
        const payload = res.updates && typeof res.updates === "object" && !Array.isArray(res.updates)
          ? res.updates
          : res;
        this.state.updates = payload;
        this.localMutationSeq += 1;
        return payload;
      }
      return this.state.updates;
    }
    const args = ["upgrade", "check", "--json", ...(force ? ["--force"] : [])];
    const res = await this.runTeamCli(args, opts);
    if (!res.ok) {
      throw new Error(res.error || "Update check failed");
    }
    const payload = applyCliUpdateProbe(this, res.data) || {
      repo: this.config?.upgrade?.repo || DEFAULT_UPGRADE_REPO,
      checked_at: "",
      releases: [],
      main: null,
      unreleased_changelog: "",
      last_error: "",
    };
    this.state.updates = payload;
    return payload;
  },

  async probeUpgradeDetails(opts = {}) {
    const args = ["upgrade", "check", "--json"];
    if (opts?.force) args.push("--force");
    if (opts?.channel) args.push("--channel", String(opts.channel));
    const res = await this.runTeamCli(args, opts);
    if (res.ok && res.data && typeof res.data === "object") {
      applyCliUpdateProbe(this, res.data);
    }
    return res;
  },

  async runUpgrade(req = {}, opts = {}) {
    const { client = false, server = false, channel = "", ref = "", dryRun = false } = req || {};
    const args = ["upgrade"];
    if (client && server) args.push("--all");
    else if (server) args.push("--server");
    else if (client) args.push("--client");
    if (channel) args.push("--channel", String(channel));
    if (ref) args.push("--ref", String(ref));
    if (dryRun) args.push("--dry-run");
    args.push("--json");
    return this.runTeamCli(args, opts);
  },

  async pollUpgradeStatus(opts = {}) {
    const statusFile = String(opts?.statusFile || "").trim();
    if (statusFile) {
      const raw = await readTextFile(statusFile).catch(() => null);
      const parsed = parseJsonSafe(raw);
      if (parsed && typeof parsed === "object" && typeof parsed.status === "string" && parsed.status.trim()) {
        return { ok: true, code: 0, data: parsed, stdout: raw || "", stderr: "" };
      }
    }
    const args = ["upgrade", "status", "--json"];
    if (statusFile) args.push("--status-file", statusFile);
    return this.runTeamCli(args, opts);
  },

  ...teamClientStudioActions,
  ...teamClientInboxActions,
};
