import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { execFileSync } from "node:child_process";

import {
  REPO_ROOT,
  MOD_ROOT,
  resetHerdrTestEnv,
  helpersMod,
  tomlMod,
  clientMod,
  transportMod,
  sidebarMod,
  boardMod,
  inboxMod,
  promptCardMod,
  roomMod,
  drawerBeadMod,
  tempsMod,
  shellOverlayMod,
  bulkExitMod,
  terminalDialogsMod,
  agentEdMod,
  studioMod,
  dropdownMod,
  memoryMod,
  roomHeaderMod,
  automationsMod,
  configMod,
  overviewMod,
  pathPickerMod,
  uiMod,
  gpuiBaseMod,
  lifecycleMod,
  mainMod,
  overlayRegistryMod,
  panelsMod,
  TeamMod,
  findById,
  collectText,
  collectIdsByPrefix,
  makeBaseIdentityCtx,
  makeBaseState,
  createView,
  renderWithGuard,
  walkJsFiles,
} from "./_mod_test_helpers.mjs";


test("86. Config load states, offlineBanner + Retry, team-hub metadata wrapping, concise core IDs with canonical tooltips, and identity error recovery", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: "dev-box-01", layout: "ready" }],
    hcImpl: async (args) => {
      if (args[0] === "server" && args[1] === "status") {
        return {
          code: 0,
          stdout: JSON.stringify({ core: { id: "ce2468512d3d100ac0b430573ebf9e63", name: "mac-studio" } }),
          stderr: "",
        };
      }
      if (args[0] === "machine" && args[1] === "ls") {
        return {
          code: 0,
          stdout: JSON.stringify({
            machines: [{ id: "fe9876543210abcdef1234567890abcd", name: "dev-box-01", state: "connected" }],
          }),
          stderr: "",
        };
      }
      return { code: 0, stdout: "{}", stderr: "" };
    },
  });

  // 1. Pre-sync load state: no false Online pills, no literal "v-", no bare dashes, no fallback Max Concurrent Runs (8)
  const preSyncState = makeBaseState({
    hasSynced: false,
    configLoaded: false,
    bdOnline: true,
    hubOnline: true,
    bdTokenLoaded: false,
    hubTokenLoaded: false,
    bdContext: null,
    hubSettings: null,
    identityStatus: "pending",
    identityContext: null,
  });
  const cfgView = createView("panel", {}, preSyncState);
  const preTree = renderWithGuard(env, () =>
    configMod.renderConfig(cfgView, env.createCx(), env.theme, preSyncState),
  );
  await env.flushSpawns();

  assert.equal(findById(preTree, "config-offline-banner"), null, "offlineBanner must not render before first sync");
  const connText = collectText(findById(preTree, "config-card-connections")).join(" | ");
  const bdVerPre = collectText(findById(preTree, "config-bd-version")).join("");
  assert.ok(!connText.includes("Online"), `pre-sync must not show Online pill: ${connText}`);
  assert.equal(bdVerPre, "checking...", `pre-sync must not show literal v-: ${bdVerPre}`);
  assert.ok(!connText.includes("backend/db: -"), `pre-sync must not show bare dash for backend/db: ${connText}`);
  assert.ok(!connText.includes("temp slots: -"), `pre-sync must not show bare dash for temp slots: ${connText}`);
  assert.ok(connText.includes("Checking..."), `pre-sync must show Checking... pill: ${connText}`);
  assert.ok(connText.includes("checking..."), `pre-sync must show explicit checking text: ${connText}`);
  assert.ok(connText.includes("desktop: discovering..."), `expected discovering... text: ${connText}`);

  assert.equal(cfgView.cfg.maxConcurrentInput.value(), "", "Endpoints must not show fallback 8 before first sync");
  const card2PreText = collectText(findById(preTree, "config-card-settings")).join(" | ");
  assert.ok(card2PreText.includes("Syncing..."), "Endpoints header should show Syncing... before first sync");

  // 2. Post-sync with v-prefixed bd_version + missing fields + long 32-char core IDs
  const longLocalCore = "core:ce2468512d3d100ac0b430573ebf9e63";
  const longRemoteCore = "core:fe9876543210abcdef1234567890abcd";
  const idCtx = helpersMod.buildIdentityContext(
    { core: { id: "ce2468512d3d100ac0b430573ebf9e63", name: "mac-studio" } },
    { machines: [{ id: "fe9876543210abcdef1234567890abcd", name: "dev-box-01", state: "connected" }] },
  );

  const syncedVPrefixState = makeBaseState({
    hasSynced: true,
    configLoaded: true,
    bdOnline: true,
    hubOnline: true,
    bdContext: { backend: "", database: "", bd_version: "v1.4.2" },
    hubSettings: {
      hub_machine: longRemoteCore,
      hub_display_name: "dev-box-01",
      max_concurrent_runs: 16,
      idle_watchdog_sec: 120,
      active_runs: 3,
      active_temp_runs: 2,
    },
    identityStatus: "ready",
    identityContext: idCtx,
  });
  const syncedTree = renderWithGuard(env, () =>
    configMod.renderConfig(cfgView, env.createCx(), env.theme, syncedVPrefixState),
  );
  await env.flushSpawns();

  assert.equal(cfgView.cfg.maxConcurrentInput.value(), "16", "Endpoints hydrates live hub value post-sync");
  const verText = collectText(findById(syncedTree, "config-bd-version")).join("");
  assert.equal(verText, "v1.4.2", "must not double-prefix version starting with v");
  const bdCardText = collectText(findById(syncedTree, "config-status-bd")).join(" | ");
  assert.ok(bdCardText.includes("backend/db: unknown"), `missing backend/db when online should read unknown: ${bdCardText}`);

  const hubMeta = findById(syncedTree, "config-hub-meta");
  assert.ok(hubMeta, "missing config-hub-meta");
  assert.ok(hubMeta._calls.some(([m]) => m === "flex_wrap"), "team-hub metadata row must wrap");

  const hostNode = findById(syncedTree, "config-hub-host");
  const hostText = collectText(hostNode).join("");
  assert.equal(hostText, "host: dev-box-01", "host must render concise alias without 32-char hash");
  const hostTip = hostNode._calls.find(([m]) => m === "tooltip")?.[1]?.[0] || "";
  assert.ok(hostTip.includes(longRemoteCore), `host tooltip must carry full canonical core ID, got ${hostTip}`);

  const deskNode = findById(syncedTree, "config-hub-desktop");
  const deskText = collectText(deskNode).join("");
  assert.equal(deskText, "desktop: mac-studio", "desktop must render concise machine name without 32-char hash");
  const deskTip = deskNode._calls.find(([m]) => m === "tooltip")?.[1]?.[0] || "";
  assert.ok(deskTip.includes(longLocalCore), `desktop tooltip must carry full canonical core ID, got ${deskTip}`);

  // Unaliased canonical host falls back to truncated core:xxxxxx... with full canonical tooltip
  const unaliasedState = makeBaseState({
    ...syncedVPrefixState,
    hubSettings: {
      ...syncedVPrefixState.hubSettings,
      hub_machine: "core:abcd1234567890abcdef1234567890ef",
      hub_display_name: "",
    },
    identityContext: { ...idCtx, machineToAlias: {} },
  });
  const unaliasedTree = renderWithGuard(env, () =>
    configMod.renderConfig(cfgView, env.createCx(), env.theme, unaliasedState),
  );
  const unaliasedHost = findById(unaliasedTree, "config-hub-host");
  assert.equal(collectText(unaliasedHost).join(""), "host: core:abcd12...");
  assert.equal(
    unaliasedHost._calls.find(([m]) => m === "tooltip")?.[1]?.[0],
    "core:abcd1234567890abcdef1234567890ef",
  );

  // 3. Offline state when synced & unreachable: renders offlineBanner above #config-scroll with Retry, keeps inputs editable, shows unavailable labels
  let forceRefreshCalls = 0;
  cfgView.forceRefresh = () => {
    forceRefreshCalls += 1;
  };
  const offlineState = makeBaseState({
    hasSynced: true,
    configLoaded: true,
    bdOnline: false,
    hubOnline: false,
    offlineReason: "team-hub unreachable (ECONNREFUSED); bd serve unreachable (timeout)",
    bdContext: null,
    hubSettings: null,
    identityStatus: "unavailable",
    identityError: "hc daemon down",
    identityContext: null,
  });
  const offTree = renderWithGuard(env, () =>
    configMod.renderConfig(cfgView, env.createCx(), env.theme, offlineState),
  );
  const panelRoot = findById(offTree, "team-panel-config");
  const bannerIdx = panelRoot._children.findIndex((c) => c?._id === "config-offline-banner");
  const scrollIdx = panelRoot._children.findIndex((c) => c?._id === "config-scroll");
  assert.ok(bannerIdx >= 0 && scrollIdx > bannerIdx, "offlineBanner must appear directly above #config-scroll");
  assert.ok(
    collectText(findById(offTree, "config-offline-banner")).join(" ").includes("ECONNREFUSED"),
    "offlineBanner must surface offlineReason",
  );
  findById(offTree, "config-offline-banner-retry")._handlers.click({}, env.createCx());
  assert.equal(forceRefreshCalls, 1, "offlineBanner Retry must trigger forceRefresh");

  const offBdText = collectText(findById(offTree, "config-status-bd")).join(" | ");
  assert.ok(offBdText.includes("version unavailable"));
  assert.ok(offBdText.includes("backend/db: unavailable"));
  assert.ok(!offBdText.includes("v-"));
  const offHubText = collectText(findById(offTree, "config-status-hub")).join(" | ");
  assert.ok(offHubText.includes("temp slots: unavailable"));
  assert.ok(offHubText.includes("desktop: unavailable"));

  // Config inputs remain editable while offline
  assert.ok(findById(offTree, "config-bd-url-wrap"));
  assert.ok(findById(offTree, "config-btn-save"));
  cfgView.cfg.bdUrlInput.set_value("http://127.0.0.1:9999");
  cfgView.cfg.bdUrlInput._emit("change", {}, env.createCx());
  assert.equal(cfgView.cfg.bdUrl, "http://127.0.0.1:9999");

  // Identity error row surfaces actionable message + working Retry button and bumps DATA_VERSION on success & error
  const idErrRow = findById(offTree, "config-identity-error-row");
  assert.ok(idErrRow, "expected config-identity-error-row when identityStatus === unavailable");
  assert.ok(collectText(idErrRow).join(" ").includes("hc daemon down"));
  const idRetryBtn = findById(offTree, "config-btn-retry-identity");
  assert.ok(idRetryBtn, "expected config-btn-retry-identity");
  const verBeforeRetryOk = Number(env.sharedMap.get("team.dataVersion")) || 0;
  idRetryBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(cfgView.client.state.identityStatus, "ready");
  assert.equal(cfgView.client.state.identityContext.ownMachine, longLocalCore);
  assert.ok(
    (Number(env.sharedMap.get("team.dataVersion")) || 0) > verBeforeRetryOk,
    "DATA_VERSION must advance when runRetryIdentity settles on success",
  );

  // runRetryIdentity failure/error paths still advance DATA_VERSION and clear identityRetrying
  const origDiscover = cfgView.client.discoverIdentity;
  cfgView.client.discoverIdentity = async () => {
    cfgView.client.state.identityStatus = "unavailable";
    cfgView.client.state.identityError = "retry still unavailable";
    cfgView.client.state.identityContext = null;
    return null;
  };
  const verBeforeRetryFail = Number(env.sharedMap.get("team.dataVersion")) || 0;
  const connMod = await import("../herdr/mods/team/views/config/connections_card.js");
  connMod.runRetryIdentity(cfgView, env.createCx());
  await env.flushSpawns();
  assert.equal(cfgView.cfg.identityRetrying, false);
  assert.ok(
    (Number(env.sharedMap.get("team.dataVersion")) || 0) > verBeforeRetryFail,
    "DATA_VERSION must advance when runRetryIdentity settles on unavailable",
  );

  cfgView.client.discoverIdentity = async () => {
    throw new Error("identity probe threw");
  };
  const verBeforeRetryErr = Number(env.sharedMap.get("team.dataVersion")) || 0;
  connMod.runRetryIdentity(cfgView, env.createCx());
  await env.flushSpawns();
  assert.equal(cfgView.cfg.identityRetrying, false);
  assert.ok(
    (Number(env.sharedMap.get("team.dataVersion")) || 0) > verBeforeRetryErr,
    "DATA_VERSION must advance when runRetryIdentity throws",
  );
  cfgView.client.discoverIdentity = origDiscover;

  // runTestConnections advances DATA_VERSION on success, non-ok fallback, and thrown error
  cfgView.client.refreshAll = async () => ({ changed: false, state: cfgView.client.snapshot() });
  cfgView.client.testConfigConnections = async () => ({
    ok: true,
    data: { ok: true, bd: { ok: true }, hub: { ok: true }, machines: { ok: true, items: [] } },
  });
  const verBeforeTestOk = Number(env.sharedMap.get("team.dataVersion")) || 0;
  connMod.runTestConnections(cfgView, env.createCx());
  await env.flushSpawns();
  assert.equal(cfgView.cfg.testing, false);
  assert.ok(
    (Number(env.sharedMap.get("team.dataVersion")) || 0) > verBeforeTestOk,
    "DATA_VERSION must advance when runTestConnections succeeds",
  );

  cfgView.client.testConfigConnections = async () => ({ ok: false, error: "probe failed", data: null });
  const verBeforeTestEarly = Number(env.sharedMap.get("team.dataVersion")) || 0;
  connMod.runTestConnections(cfgView, env.createCx());
  await env.flushSpawns();
  assert.equal(cfgView.cfg.testing, false);
  assert.ok(
    (Number(env.sharedMap.get("team.dataVersion")) || 0) > verBeforeTestEarly,
    "DATA_VERSION must advance when runTestConnections settles with error payload",
  );

  cfgView.client.testConfigConnections = async () => {
    throw new Error("probe socket hung");
  };
  const verBeforeTestThrow = Number(env.sharedMap.get("team.dataVersion")) || 0;
  connMod.runTestConnections(cfgView, env.createCx());
  await env.flushSpawns();
  assert.equal(cfgView.cfg.testing, false);
  assert.ok(
    (Number(env.sharedMap.get("team.dataVersion")) || 0) > verBeforeTestThrow,
    "DATA_VERSION must advance when runTestConnections throws",
  );

  // runSaveConfig advances DATA_VERSION on success, !res.ok early return, and thrown error
  cfgView.cfg.bdUrl = "http://127.0.0.1:8420";
  cfgView.cfg.hubUrl = "http://127.0.0.1:8421";
  cfgView.cfg.maxConcurrent = "8";
  cfgView.cfg.idleWatchdog = "60";
  const saveBtn = findById(offTree, "config-btn-save");
  cfgView.client.saveConfigSettings = async () => ({ ok: true, data: { saved: "config.toml", hub_synced: true } });
  const verBeforeSaveOk = Number(env.sharedMap.get("team.dataVersion")) || 0;
  saveBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.ok(
    (Number(env.sharedMap.get("team.dataVersion")) || 0) > verBeforeSaveOk,
    "DATA_VERSION must advance when runSaveConfig succeeds",
  );

  cfgView.client.saveConfigSettings = async () => ({ ok: false, error: "invalid setting", data: null });
  const verBeforeSaveEarly = Number(env.sharedMap.get("team.dataVersion")) || 0;
  saveBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(cfgView.cfg.error, "invalid setting");
  assert.ok(
    (Number(env.sharedMap.get("team.dataVersion")) || 0) > verBeforeSaveEarly,
    "DATA_VERSION must advance when runSaveConfig returns early on !res.ok",
  );

  cfgView.client.saveConfigSettings = async () => {
    throw new Error("save crashed");
  };
  const verBeforeSaveErr = Number(env.sharedMap.get("team.dataVersion")) || 0;
  saveBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(cfgView.cfg.error, "save crashed");
  assert.ok(
    (Number(env.sharedMap.get("team.dataVersion")) || 0) > verBeforeSaveErr,
    "DATA_VERSION must advance when runSaveConfig throws",
  );

  // Every clickable in Config (including new Retry buttons) carries a descriptive tooltip
  let visitedClickables = 0;
  const missingTooltips = [];
  const stack = [offTree];
  while (stack.length > 0) {
    const cur = stack.pop();
    if (!cur || typeof cur !== "object") continue;
    if (typeof cur._handlers?.click === "function") {
      visitedClickables += 1;
      const tips = (cur._calls || []).filter(([m]) => m === "tooltip");
      const tip = tips.length ? tips[tips.length - 1][1]?.[0] : "";
      if (!String(tip || "").trim()) missingTooltips.push(cur._id || cur.tag || "(no-id)");
    }
    for (const ch of cur._children || []) stack.push(ch);
  }
  assert.ok(visitedClickables > 0);
  assert.deepEqual(missingTooltips, []);
});
