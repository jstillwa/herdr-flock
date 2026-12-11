import "./_herdr_loader.mjs";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { resetHerdrTestEnv as _baseResetHerdrTestEnv } from "./_herdr_loader.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
export const REPO_ROOT = path.resolve(__dirname, "..");
export const MOD_ROOT = path.join(REPO_ROOT, "herdr", "mods", "team");

export const helpersMod = await import("../herdr/mods/team/views/helpers.js");
export const tomlMod = await import("../herdr/mods/team/toml.js");
export const clientMod = await import("../herdr/mods/team/client.js");
export const transportMod = await import("../herdr/mods/team/client_transport.js");
export const sidebarMod = await import("../herdr/mods/team/views/sidebar/index.js");
export const boardMod = await import("../herdr/mods/team/views/board/index.js");
export const inboxMod = await import("../herdr/mods/team/views/inbox/index.js");
export const promptCardMod = await import("../herdr/mods/team/views/inbox/prompt_card.js");
export const roomMod = await import("../herdr/mods/team/views/room/index.js");
export const shellsMod = await import("../herdr/mods/team/views/shells/index.js");
export const drawerBeadMod = await import("../herdr/mods/team/views/room/drawer_bead.js");
export const tempsMod = await import("../herdr/mods/team/views/temps.js");
export const shellOverlayMod = await import("../herdr/mods/team/views/overlays/shell.js");
export const bulkExitMod = await import("../herdr/mods/team/views/overlays/bulk_exit.js");
export const terminalDialogsMod = await import("../herdr/mods/team/views/overlays/terminal_dialogs.js");
export const agentEdMod = await import("../herdr/mods/team/views/agent_editor.js");
export const studioMod = await import("../herdr/mods/team/views/agents_studio/index.js");
export const dropdownMod = await import("../herdr/mods/team/views/dropdown.js");
export const memoryMod = await import("../herdr/mods/team/views/memory.js");
export const roomHeaderMod = await import("../herdr/mods/team/views/room/header.js");
export const automationsMod = await import("../herdr/mods/team/views/automations/index.js");
export const configMod = await import("../herdr/mods/team/views/config/index.js");
export const overviewMod = await import("../herdr/mods/team/views/overview/index.js");
export const pathPickerMod = await import("../herdr/mods/team/views/path_picker.js");
export const uiMod = await import("../herdr/mods/team/views/ui.js");
export const gpuiBaseMod = await import("gpui-base");
export const lifecycleMod = await import("../herdr/mods/team/lifecycle.js");
export const mainMod = await import("../herdr/mods/team/main.js");
export const overlayRegistryMod = await import("../herdr/mods/team/views/overlays/registry.js");
export const panelsMod = {
  ...overviewMod,
  ...memoryMod,
  ...tempsMod,
  ...overlayRegistryMod,
  ...shellOverlayMod,
  ...bulkExitMod,
  ...terminalDialogsMod,
};

export const TeamMod = mainMod.default;

export function resetHerdrTestEnv(opts = {}) {
  mainMod._resetClientForTests?.();
  return _baseResetHerdrTestEnv(opts);
}

export function findById(node, targetId) {
  if (!node || typeof node !== "object") return null;
  if (node._id === targetId) return node;
  for (const child of node._children || []) {
    const found = findById(child, targetId);
    if (found) return found;
  }
  return null;
}

export function collectText(node, out = []) {
  if (node === null || node === undefined || typeof node === "boolean") return out;
  if (typeof node === "string" || typeof node === "number") {
    out.push(String(node));
    return out;
  }
  if (typeof node === "object") {
    if (node.tag === "TextView" && typeof node._props?.text === "string") {
      out.push(node._props.text);
    }
    for (const child of node._children || []) {
      collectText(child, out);
    }
  }
  return out;
}

export function makeBaseIdentityCtx(remoteAlias = "dev-box-01", extraMachines = null) {
  const machines = Array.isArray(extraMachines)
    ? extraMachines
    : [{ id: "B-remote", name: remoteAlias, state: "connected" }];
  return helpersMod.buildIdentityContext(
    { core: { id: "A-local", name: "mac-local" } },
    { machines },
  );
}

export function makeTestIdentityCtx(alias = "box", extraMachines = null) {
  const machines = Array.isArray(extraMachines)
    ? extraMachines
    : alias
      ? [{ id: "B-remote", name: alias, state: "connected" }]
      : [];
  return helpersMod.buildIdentityContext(
    { core: { id: "A-local", name: "mac-local" } },
    { machines },
  );
}

export function makeBaseState(overrides = {}) {
  return {
    beads: [],
    readyIds: new Set(),
    memories: [],
    runs: [],
    leases: [],
    assignments: [],
    handoffs: [],
    messages: [],
    questions: [],
    automations: [],
    automationRuns: [],
    contextRules: [],
    webhooks: [],
    webhookEvents: [],
    notes: [],
    teams: [],
    agentProfiles: [],
    agentStates: [],
    terminalActivity: {},
    launchFailures: [],
    hubSettings: { max_concurrent_runs: 8, active_runs: 0, active_temp_runs: 0 },
    bdContext: { backend: "dolt", database: "herdr", bd_version: "0.9.0" },
    bdTokenLoaded: true,
    hubTokenLoaded: true,
    hubOnline: true,
    bdOnline: true,
    hasSynced: true,
    offlineReason: "",
    lastSyncMs: Date.now(),
    config: tomlMod.defaultConfig(),
    ...overrides,
  };
}

export function createView(role, propOverrides = {}, clientStateOverrides = null, opts = {}) {
  const env = globalThis.__HERDR_TEST_ENV__;
  const prevChecking = env.checking;
  const prevProps = env.props;
  env.checking = true;
  env.props = { role, ...propOverrides };
  const view = new TeamMod();
  if (opts.clientInstance) view.client = opts.clientInstance;
  const initCx = env.createCx();
  view.init(env.props, initCx);
  env.checking = prevChecking;
  env.props = prevProps;
  if (opts.clientInstance) view.client = opts.clientInstance;
  if (opts.configLoaded !== undefined) view.client.configLoaded = opts.configLoaded;
  if (opts.hubToken !== undefined) view.client.hubToken = opts.hubToken;
  if (opts.bdToken !== undefined) view.client.bdToken = opts.bdToken;
  if (clientStateOverrides) {
    if (opts.replaceState) {
      view.client.state = makeBaseState(clientStateOverrides);
    } else {
      Object.assign(view.client.state, clientStateOverrides);
    }
    view.client.snapshot = () => uiMod.projectOptimisticState(view.client, {
      ...view.client.state,
      config: {
        ...view.client.config,
        worktree_roots: { ...(view.client.config.worktree_roots || {}) },
        repos: { ...(view.client.config.repos || {}) },
      },
    });
  }
  return view;
}

export function renderWithGuard(env, fn) {
  const beforeCalls = env.setValueCalls;
  env.inRender = true;
  try {
    return fn();
  } finally {
    env.inRender = false;
    assert.equal(
      env.setValueCallsDuringRender,
      0,
      `Expected 0 synchronous set_value() calls during render(), got ${env.setValueCallsDuringRender}: ${JSON.stringify(env.renderSetValueTraces)}`,
    );
    assert.equal(
      env.setValueCalls - beforeCalls,
      0,
      "Expected zero set_value() calls inside renderWithGuard",
    );
  }
}

export function walkJsFiles(dir) {
  const out = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) out.push(...walkJsFiles(full));
    else if (entry.isFile() && entry.name.endsWith(".js")) out.push(full);
  }
  return out.sort();
}


export function collectIdsByPrefix(node, prefix, out = []) {
  if (!node || typeof node !== "object") return out;
  if (typeof node._id === "string" && node._id.startsWith(prefix)) {
    out.push(node._id);
  }
  for (const child of node._children || []) {
    collectIdsByPrefix(child, prefix, out);
  }
  return out;
}

export function findAll(node, pred, out = []) {
  if (!node || typeof node !== "object") return out;
  if (pred(node)) out.push(node);
  for (const child of node._children || []) {
    findAll(child, pred, out);
  }
  return out;
}

export function walkElements(node, out = []) {
  if (!node || typeof node !== "object") return out;
  if (node.__isElement) out.push(node);
  for (const child of node._children || []) {
    walkElements(child, out);
  }
  return out;
}

export function getCallArgs(node, methodName) {
  for (const [name, args] of node?._calls || []) {
    if (name === methodName) return args;
  }
  return null;
}

export function lastTooltip(node) {
  const tipCalls = (node?._calls || []).filter(([m]) => m === "tooltip");
  return tipCalls.length > 0 ? tipCalls[tipCalls.length - 1][1]?.[0] : "";
}

export function assertVisitedTooltips(root, label) {
  let visitedClickables = 0;
  const issues = [];
  const walk = (node, p) => {
    if (!node || typeof node !== "object") return;
    if (typeof node._handlers?.click === "function") {
      visitedClickables += 1;
      const tip = lastTooltip(node);
      if (typeof tip !== "string" || !tip.trim()) {
        issues.push(`${p} (${node._id || node.tag}): missing tooltip`);
      }
    }
    for (let i = 0; i < (node._children || []).length; i += 1) {
      walk(node._children[i], `${p}>${node._children[i]?._id || i}`);
    }
  };
  walk(root, label);
  assert.ok(visitedClickables > 0, `expected visitedClickables > 0 in ${label}`);
  assert.deepEqual(issues, [], `tooltip check failed for ${label}: ${issues.join("; ")}`);
}

export function assertNonEchoTooltips(root, label, { allowPipe = false } = {}) {
  const issues = [];
  let visited = 0;
  const walk = (node, pathStr) => {
    if (!node || typeof node !== "object") return;
    if (typeof node._handlers?.click === "function") {
      visited += 1;
      const tip = String(lastTooltip(node) || "").trim();
      if (!tip) {
        issues.push(`${pathStr} (${node._id || node.tag}): missing tooltip`);
      } else if (!(allowPipe && tip.includes("|"))) {
        const rawLabel = collectText(node).join(" ").replace(/\s+/g, " ").trim();
        const cleanTip = tip.toLowerCase().trim();
        const cleanLabel = rawLabel.toLowerCase().trim();
        const strippedLabel = cleanLabel
          .replace(/^(?:\u2713|\u25b8|\u25be|\u2610|\u2612|\[x\]|\[ \])\s*/i, "")
          .replace(/\s*(?:\u25b4|\u25be)$/i, "")
          .trim();
        if (cleanLabel && (cleanTip === cleanLabel || (strippedLabel && cleanTip === strippedLabel))) {
          issues.push(`${pathStr} (${node._id || node.tag}): tooltip "${tip}" echoes label "${rawLabel}"`);
        }
      }
    }
    for (let i = 0; i < (node._children || []).length; i += 1) {
      walk(node._children[i], `${pathStr}>${node._children[i]?._id || node._children[i]?.tag || i}`);
    }
  };
  walk(root, label);
  assert.ok(visited > 0, `expected clickable controls in ${label}`);
  assert.deepEqual(issues, [], `Tooltip check failed in ${label}:\n${issues.join("\n")}`);
}

export const assertDescriptiveTooltips = assertNonEchoTooltips;
