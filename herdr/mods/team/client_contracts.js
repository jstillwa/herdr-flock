// Shared cross-boundary Desktop -> Hub/CLI contract builders.

import { isCanonicalMachine, normalizeMachineId } from "./views/helpers/identity.js";
import { requireHubFeature } from "./client_transport.js";

export async function normalizeDurableTargetBody(client, payload, opts = {}) {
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

export async function hubDurableRequest(client, method, path, payload, { feature = "", opts = {} } = {}) {
  if (feature) requireHubFeature(client.state, feature);
  const body = await normalizeDurableTargetBody(client, payload, opts);
  return client.hubRequest(method, path, { body, feature, opts });
}

export function buildTeamSendArgs({
  to,
  body,
  mode = "send",
  kind = "request",
  from = "human",
  beadId = "",
  runId = "",
} = {}) {
  const args = ["send", "--mode", mode, "--kind", kind, "--from", from, "--json"];
  if (beadId) args.push("--bead", String(beadId));
  if (runId) args.push("--run", String(runId));
  args.push("--", String(to ?? ""), String(body ?? ""));
  return args;
}
