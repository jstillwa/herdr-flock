import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

import {
  MOD_ROOT,
  resetHerdrTestEnv,
  tomlMod,
  clientMod,
  transportMod,
  sidebarMod,
  configMod,
  lifecycleMod,
  overlayRegistryMod,
  TeamMod,
  findById,
  findAll,
  collectText,
  lastTooltip,
  assertNonEchoTooltips,
  makeBaseState,
  createView,
  renderWithGuard,
} from "./_mod_test_helpers.mjs";

const constantsMod = await import("../herdr/mods/team/constants.js");
const windowControlsMod = await import("../herdr/mods/team/views/window_controls.js");
const { SHARED_KEYS } = constantsMod;

function makeSampleUpdates(overrides = {}) {
  return {
    repo: "jstillwa/herdr-flock",
    checked_at: "2026-12-14T18:00:00Z",
    releases_etag: '"rel-etag-1"',
    main_etag: '"main-etag-1"',
    releases: [
      {
        tag_name: "v0.3.0",
        version: "0.3.0",
        name: "v0.3.0",
        published_at: "2026-12-10T00:00:00Z",
        body: "## v0.3.0 Highlights\n- Added Upgrade Available sidebar pill and dialog",
        html_url: "https://github.com/jstillwa/herdr-flock/releases/tag/v0.3.0",
      },
      {
        tag_name: "v0.2.1",
        version: "0.2.1",
        name: "v0.2.1",
        published_at: "2026-12-01T00:00:00Z",
        body: "## v0.2.1 Fixes\n- Fixed remote hub snapshot reconnect race",
        html_url: "https://github.com/jstillwa/herdr-flock/releases/tag/v0.2.1",
      },
    ],
    main: {
      sha: "abc1234567890def1234567890abcdef12345678",
      short_sha: "abc1234",
      message: "feat(upgrade): add upgrade dialog and sidebar pill",
      date: "2026-12-14T10:00:00Z",
      html_url: "https://github.com/jstillwa/herdr-flock/commit/abc1234567890def",
      commits: [
        {
          sha: "abc1234567890def1234567890abcdef12345678",
          short_sha: "abc1234",
          message: "feat(upgrade): add upgrade dialog and sidebar pill",
          author: "dev",
          date: "2026-12-14T10:00:00Z",
        },
        {
          sha: "def5678901234abc1234567890abcdef12345678",
          short_sha: "def5678",
          message: "fix(hub): preserve ETag on transient failure",
          author: "dev",
          date: "2026-12-13T09:00:00Z",
        },
      ],
    },
    unreleased_changelog:
      "## [Unreleased]\n- Upgrade Available banner with releases and main channels\n- Config Studio Updates card",
    last_error: "",
    ...overrides,
  };
}

function makeHubUpdatesEnvelope(updatesOverrides = {}, envelopeOverrides = {}) {
  return {
    hub_version: "0.2.0",
    hub_git_sha: "aaaa111",
    updates: makeSampleUpdates(updatesOverrides),
    ...envelopeOverrides,
  };
}

function makeUpgradeProbe(overrides = {}) {
  const sample = makeSampleUpdates();
  const base = {
    ok: true,
    channel: "releases",
    update_available: true,
    target_id: "v0.3.0",
    target_label: "v0.3.0",
    client_behind: true,
    mod_behind: true,
    cli_behind: true,
    hub_behind: true,
    skew_only: false,
    skipped: false,
    checked_at: sample.checked_at,
    releases: sample.releases,
    main: sample.main,
    unreleased_changelog: sample.unreleased_changelog,
    changelog:
      overrides.channel === "main"
        ? sample.main.commits
        : sample.releases.map((r) => ({
            tag_name: r.tag_name,
            name: r.name,
            published_at: r.published_at,
            body: r.body,
          })),
    client: {
      mode: "editable_git",
      repo_root: "/work/herdr-flock",
      version: "0.2.0",
      mod_version: "0.2.0",
      cli_version: "0.2.0",
      git_sha: "aaaa1111bbbb2222cccc3333dddd4444eeee5555",
      short_sha: "aaaa111",
      dirty: false,
      branch: "main",
      behind: true,
    },
    server: {
      version: "0.2.0",
      git_sha: "aaaa1111bbbb2222cccc3333dddd4444eeee5555",
      short_sha: "aaaa111",
      behind: true,
      reachable: true,
      machine: "dev-box-01",
    },
    hub_support: {
      supported: true,
      mode: "systemd_src",
      reason: "",
      manual_steps: [],
    },
  };
  return {
    ...base,
    ...overrides,
    client: { ...base.client, ...(overrides.client || {}) },
    server: { ...base.server, ...(overrides.server || {}) },
    hub_support: { ...base.hub_support, ...(overrides.hub_support || {}) },
  };
}

function isCheckboxChecked(node) {
  if (!node || typeof node !== "object") return false;
  const checkSvgs = findAll(
    node,
    (el) => el?.tag === "svg" && String(el._props?.path || "").includes("check"),
  );
  if (checkSvgs.length > 0) return true;
  const text = collectText(node).join(" ");
  return text.includes("[x]") || text.includes("[X]");
}

function createSleepTrackingCx(env, sleepCalls) {
  const baseCx = env.createCx();
  baseCx.sleep = (ms = 0) => {
    sleepCalls.push(Number(ms) || 0);
    return Promise.resolve();
  };
  baseCx.spawn = (fn) => {
    const asyncCx = createSleepTrackingCx(env, sleepCalls);
    const p = Promise.resolve().then(() => fn(asyncCx));
    env.spawns.push(p);
    return p;
  };
  return baseCx;
}

test("1. Config defaults and TOML parsing support [upgrade] section", () => {
  resetHerdrTestEnv();

  const defaults = tomlMod.defaultConfig();
  assert.deepEqual(defaults.upgrade, {
    channel: "releases",
    repo: "jstillwa/herdr-flock",
    auto_check: true,
    check_interval_hours: 6,
  });

  const parsed = tomlMod.parseConfigToml(`
hub_url = "http://127.0.0.1:8421"

[upgrade]
channel = "main"
repo = "acme/flock"
auto_check = false
check_interval_hours = 12
`);
  assert.deepEqual(parsed.upgrade, {
    channel: "main",
    repo: "acme/flock",
    auto_check: false,
    check_interval_hours: 12,
  });

  // Missing [upgrade] section preserves defaults.
  const emptyParsed = tomlMod.parseConfigToml('hub_url = "http://127.0.0.1:8421"\n');
  assert.deepEqual(emptyParsed.upgrade, {
    channel: "releases",
    repo: "jstillwa/herdr-flock",
    auto_check: true,
    check_interval_hours: 6,
  });
});

test("2. Constants, mod.json palette entry, and lifecycle handleSidebarCommand('upgrade')", () => {
  const env = resetHerdrTestEnv();

  assert.equal(SHARED_KEYS.SKIPPED_UPDATE_ID, "team.skippedUpdateId");
  assert.equal(SHARED_KEYS.UPGRADE_CHANNEL, "team.upgradeChannel");

  const modJsonPath = path.join(MOD_ROOT, "mod.json");
  const modJson = JSON.parse(fs.readFileSync(modJsonPath, "utf8"));
  const upgradeCmd = (modJson.palette || []).find((entry) => entry?.command === "team.upgrade");
  assert.ok(upgradeCmd, "expected mod.json palette to include command 'team.upgrade'");
  assert.equal(upgradeCmd.group, "Team");
  assert.ok(typeof upgradeCmd.title === "string" && upgradeCmd.title.trim().length > 0);
  assert.ok(typeof upgradeCmd.words === "string" && upgradeCmd.words.trim().length > 0);

  const view = createView("sidebar", {}, makeBaseState());

  // No-op when checking() is true.
  env.checking = true;
  lifecycleMod.handleSidebarCommand("upgrade", view, env.createCx());
  assert.equal(env.openOverlayCalls.length, 0, "upgrade command must no-op when checking() is true");

  // Opens upgrade dialog overlay when checking() is false.
  env.checking = false;
  lifecycleMod.handleSidebarCommand("upgrade", view, env.createCx());
  assert.equal(env.openOverlayCalls.length, 1);
  assert.deepEqual(env.openOverlayCalls[0], {
    mod: "team",
    kind: "dialog",
    width: 660,
    height: 580,
    props: { role: "overlay", overlayKind: "upgrade" },
  });
});

test("3. TeamClient hydrates hubVersion, hubGitSha, and feature-gated updates; snapshot() shallow-clones config.upgrade", async () => {
  resetHerdrTestEnv();
  const client = new clientMod.TeamClient();
  client.configLoaded = true;

  const sampleUpdates = makeSampleUpdates();

  // Without 'updates' feature, updates stays null while hubVersion/hubGitSha still hydrate.
  await client.applyHubSnapshot({
    api_version: 1,
    revision: 10,
    features: ["snapshot"],
    hub_version: "0.2.0",
    hub_git_sha: "1111aaaa2222bbbb",
    updates: sampleUpdates,
  });
  assert.equal(client.state.hubVersion, "0.2.0");
  assert.equal(client.state.hubGitSha, "1111aaaa2222bbbb");
  assert.equal(client.state.updates, null, "state.updates must be gated by hub feature 'updates'");

  // With 'updates' feature, state.updates hydrates from snap.updates.
  await client.applyHubSnapshot({
    api_version: 1,
    revision: 11,
    features: ["snapshot", "updates"],
    hub_version: "0.3.0",
    hub_git_sha: "abc1234567890def",
    updates: sampleUpdates,
  });
  assert.equal(client.state.hubVersion, "0.3.0");
  assert.equal(client.state.hubGitSha, "abc1234567890def");
  assert.deepEqual(client.state.updates, sampleUpdates);

  // client.snapshot() shallow-clones config.upgrade so mutations do not alias client.config.upgrade.
  client.config.upgrade = {
    channel: "main",
    repo: "acme/flock",
    auto_check: false,
    check_interval_hours: 12,
  };
  const snap = client.snapshot();
  assert.deepEqual(snap.config.upgrade, client.config.upgrade);
  assert.notEqual(snap.config.upgrade, client.config.upgrade, "snapshot() must shallow-clone config.upgrade");
});

test("4. TeamClient.loadConfig() hydrates state.localModMeta from mod.json and install-meta.json via readTextFile and never in render()", async () => {
  const env = resetHerdrTestEnv();
  const appHomeDir = `${env.home}/.config/herdr-app`;
  const modJsonPath = `${appHomeDir}/mods/team/mod.json`;
  const installMetaPath = `${appHomeDir}/mods/team/install-meta.json`;

  env.files.set(modJsonPath, JSON.stringify({ version: "0.2.0", hub_api_version: 1 }));
  env.files.set(
    installMetaPath,
    JSON.stringify({
      version: "0.2.0",
      cli_version: "0.2.0",
      git_sha: "aaaa1111bbbb2222",
      short_sha: "aaaa111",
      installed_at: "2026-12-14T10:00:00Z",
    }),
  );

  const readPaths = [];
  const baseRead = env.readTextFileImpl;
  env.readTextFileImpl = async (p) => {
    readPaths.push(p);
    return baseRead(p);
  };

  const client = new clientMod.TeamClient();
  await client.loadConfig(true);

  assert.ok(readPaths.includes(modJsonPath), `expected loadConfig() to read ${modJsonPath}`);
  assert.ok(readPaths.includes(installMetaPath), `expected loadConfig() to read ${installMetaPath}`);
  assert.ok(client.state.localModMeta && typeof client.state.localModMeta === "object", "expected state.localModMeta");
  assert.equal(client.state.localModMeta.version, "0.2.0");
  assert.equal(client.state.localModMeta.git_sha, "aaaa1111bbbb2222");

  // Missing install-meta.json falls back cleanly to mod.json.
  env.files.delete(installMetaPath);
  const clientFallback = new clientMod.TeamClient();
  await clientFallback.loadConfig(true);
  assert.equal(clientFallback.state.localModMeta?.version, "0.2.0");

  // render() must never invoke readTextFile for localModMeta.
  readPaths.length = 0;
  const state = makeBaseState({
    hubOnline: true,
    hubVersion: "0.2.0",
    localModMeta: client.state.localModMeta,
    updates: makeSampleUpdates(),
  });
  const view = createView("sidebar", {}, state);
  view.client.config = state.config;
  renderWithGuard(env, () => sidebarMod.renderSidebar(view, env.createCx(), env.theme, state));
  assert.equal(readPaths.length, 0, "render() must never call readTextFile for localModMeta");
});

test("5. TeamClient.checkForUpdates(true) unwraps hub envelope, falls back to canonical CLI probe otherwise, and runTeamCli applies long timeout to upgrade", async () => {
  const env = resetHerdrTestEnv();
  const origFetch = globalThis.fetch;

  try {
    const client = new clientMod.TeamClient();
    client.configLoaded = true;
    client.hubToken = "hub-tok";
    client.state.hubOnline = true;
    client.state.hubFeatures = ["snapshot", "updates"];

    const hubEnvelope = makeHubUpdatesEnvelope({}, { hub_version: "0.2.5", hub_git_sha: "beef999" });
    const fetchCalls = [];
    globalThis.fetch = async (url, init = {}) => {
      fetchCalls.push({
        url: String(url),
        method: init.method || "GET",
        body: init.body ? JSON.parse(init.body) : null,
      });
      return {
        ok: true,
        status: 200,
        headers: { get: () => null },
        text: async () => JSON.stringify(hubEnvelope),
      };
    };

    assert.equal(typeof client.checkForUpdates, "function", "expected TeamClient.prototype.checkForUpdates");

    // Online + hub advertises 'updates' -> POST /updates/check with { force: true } and unwraps .updates envelope
    const hubRes = await client.checkForUpdates(true);
    assert.ok(hubRes, "expected checkForUpdates(true) to return update payload");
    const postCall = fetchCalls.find((c) => c.method === "POST" && c.url.endsWith("/updates/check"));
    assert.ok(postCall, "expected POST /updates/check when hub is online and supports 'updates'");
    assert.deepEqual(postCall.body, { force: true });
    assert.equal(env.execCalls.length, 0, "must not invoke CLI when hub handles /updates/check");
    assert.equal(client.state.hubVersion, "0.2.5", "expected hubVersion to update from POST /updates/check envelope");
    assert.equal(client.state.hubGitSha, "beef999", "expected hubGitSha to update from POST /updates/check envelope");
    assert.equal(
      client.state.updates?.releases?.[0]?.tag_name,
      "v0.3.0",
      "expected client.state.updates to unwrap .updates from hub envelope",
    );
    assert.equal(
      client.state.updates?.updates,
      undefined,
      "client.state.updates must hold unwrapped updates payload, not nested envelope",
    );

    // Hub lacks 'updates' feature -> falls back to runTeamCli(["upgrade", "check", "--json", "--force"]) with canonical probe payload
    fetchCalls.length = 0;
    env.execCalls.length = 0;
    client.state.hubFeatures = ["snapshot"];
    const fallbackProbe = makeUpgradeProbe({ checked_at: "2026-12-14T19:00:00Z" });
    env.execImpl = async () => ({
      code: 0,
      stdout: JSON.stringify(fallbackProbe),
      stderr: "",
    });
    await client.checkForUpdates(true);
    assert.equal(fetchCalls.length, 0, "must not POST /updates/check when hub lacks 'updates' feature");
    assert.equal(env.execCalls.length, 1);
    const featFallbackArgs = env.execCalls[0].args;
    assert.equal(featFallbackArgs[0], "upgrade");
    assert.equal(featFallbackArgs[1], "check");
    assert.ok(featFallbackArgs.includes("--json"), "fallback CLI must pass --json");
    assert.ok(featFallbackArgs.includes("--force"), "fallback CLI must pass --force when force=true");
    assert.equal(client.state.updates?.checked_at, "2026-12-14T19:00:00Z");
    assert.equal(client.state.updates?.releases?.[0]?.tag_name, "v0.3.0");

    // Hub offline (even with 'updates' feature cached) -> falls back to CLI
    fetchCalls.length = 0;
    env.execCalls.length = 0;
    client.state.hubOnline = false;
    client.state.hubFeatures = ["snapshot", "updates"];
    await client.checkForUpdates(true);
    assert.equal(fetchCalls.length, 0, "must not POST /updates/check when hub is offline");
    assert.equal(env.execCalls.length, 1);
    assert.equal(env.execCalls[0].args[0], "upgrade");
    assert.equal(env.execCalls[0].args[1], "check");
    assert.ok(env.execCalls[0].args.includes("--json"));
    assert.ok(env.execCalls[0].args.includes("--force"));

    // Timeout contract: upgrade --all uses long timeout (>= 240000ms), upgrade check uses standard 60000ms
    env.execCalls.length = 0;
    env.execImpl = async () => ({ code: 0, stdout: "{}", stderr: "" });
    await transportMod.runTeamCli(["upgrade", "--all", "--json"]);
    assert.ok(
      env.execCalls[0].opts.timeout >= 240000,
      `expected upgrade --all timeout >= 240000ms, got ${env.execCalls[0].opts.timeout}`,
    );

    env.execCalls.length = 0;
    await transportMod.runTeamCli(["upgrade", "check", "--json"]);
    assert.equal(
      env.execCalls[0].opts.timeout,
      60000,
      `expected upgrade check timeout === 60000ms, got ${env.execCalls[0].opts.timeout}`,
    );
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("6. Sidebar header upgrade pill renders on releases channel in both renderSidebar and frameless renderSidebarTopHeader", () => {
  const env = resetHerdrTestEnv();
  const state = makeBaseState({
    hubOnline: true,
    hubVersion: "0.2.0",
    localModMeta: { version: "0.2.0", git_sha: "aaaa1111bbbb2222" },
    updates: makeSampleUpdates(),
    config: {
      ...tomlMod.defaultConfig(),
      upgrade: {
        channel: "releases",
        repo: "jstillwa/herdr-flock",
        auto_check: true,
        check_interval_hours: 6,
      },
    },
  });

  const view = createView("sidebar", {}, state);
  view.client.config = state.config;
  const tree = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(view, env.createCx(), env.theme, state),
  );

  const pill = findById(tree, "team-sidebar-upgrade");
  assert.ok(pill, "expected #team-sidebar-upgrade pill when latest release v0.3.0 > installed 0.2.0");

  const pillText = collectText(pill).join(" ").replace(/\s+/g, " ").trim();
  assert.ok(
    pillText.includes("Upgrade v0.3.0"),
    `expected pill text to include 'Upgrade v0.3.0', got ${JSON.stringify(pillText)}`,
  );

  const tip = String(lastTooltip(pill) || "").trim();
  assert.ok(tip.length > 0, "expected #team-sidebar-upgrade to have a non-empty tooltip");
  assert.notEqual(
    tip.toLowerCase(),
    pillText.toLowerCase(),
    `expected non-echo tooltip on #team-sidebar-upgrade, got ${JSON.stringify(tip)}`,
  );

  // Stops left mouse_down propagation inside window_drag header.
  assert.equal(typeof pill._handlers["mouse_down:left"], "function", "expected left mouse_down handler on upgrade pill");
  const mdCx = env.createCx();
  pill._handlers["mouse_down:left"]({}, mdCx);
  assert.equal(mdCx.stopped, true, "expected upgrade pill to stop left mouse_down propagation");

  // Clicking opens the 'upgrade' overlay.
  assert.equal(typeof pill._handlers.click, "function", "expected click handler on upgrade pill");
  pill._handlers.click({}, env.createCx());
  assert.equal(env.openOverlayCalls.length, 1);
  assert.equal(env.openOverlayCalls[0].props?.overlayKind, "upgrade");

  // Also appears in frameless renderSidebarTopHeader (role: "sidebar-top").
  env.openOverlayCalls.length = 0;
  const topView = createView("sidebar-top", {}, state);
  topView.client.config = state.config;
  const topTree = renderWithGuard(env, () =>
    windowControlsMod.renderSidebarTopHeader(topView, env.createCx(), env.theme, state),
  );
  const topPill = findById(topTree, "team-sidebar-upgrade");
  assert.ok(topPill, "expected #team-sidebar-upgrade in frameless renderSidebarTopHeader");
  assert.ok(
    collectText(topPill).join(" ").includes("Upgrade v0.3.0"),
    "expected frameless header pill to display 'Upgrade v0.3.0'",
  );
});

test("7. Sidebar header upgrade pill handles main channel SHA, Hub-only skew, SKIPPED_UPDATE_ID suppression, and up-to-date hiding", () => {
  // 7a. main channel: differs from localModMeta.git_sha -> renders "Upgrade <short_sha>"
  const env1 = resetHerdrTestEnv();
  const mainState = makeBaseState({
    hubOnline: true,
    hubVersion: "0.2.0",
    hubGitSha: "aaaa1111bbbb2222",
    localModMeta: { version: "0.2.0", git_sha: "aaaa1111bbbb2222" },
    updates: makeSampleUpdates(),
    config: {
      ...tomlMod.defaultConfig(),
      upgrade: {
        channel: "main",
        repo: "jstillwa/herdr-flock",
        auto_check: true,
        check_interval_hours: 6,
      },
    },
  });
  const viewMain = createView("sidebar", {}, mainState);
  viewMain.client.config = mainState.config;
  const treeMain = renderWithGuard(env1, () =>
    sidebarMod.renderSidebar(viewMain, env1.createCx(), env1.theme, mainState),
  );
  const mainPill = findById(treeMain, "team-sidebar-upgrade");
  assert.ok(mainPill, "expected #team-sidebar-upgrade on main channel when remote SHA differs");
  const mainText = collectText(mainPill).join(" ").replace(/\s+/g, " ").trim();
  assert.ok(
    mainText.includes("Upgrade abc1234"),
    `expected main channel pill to include 'Upgrade abc1234', got ${JSON.stringify(mainText)}`,
  );

  // Skip suppression on main channel (<short_sha>)
  env1.sharedMap.set("team.skippedUpdateId", "abc1234");
  const treeMainSkipped = renderWithGuard(env1, () =>
    sidebarMod.renderSidebar(viewMain, env1.createCx(), env1.theme, mainState),
  );
  assert.equal(
    findById(treeMainSkipped, "team-sidebar-upgrade"),
    null,
    "expected #team-sidebar-upgrade to be suppressed when SKIPPED_UPDATE_ID matches main short_sha",
  );

  // 7b. Client/Hub skew: local mod already on 0.3.0 (matching latest), hubVersion is 0.2.0 -> "Upgrade Hub"
  const env2 = resetHerdrTestEnv();
  const skewState = makeBaseState({
    hubOnline: true,
    hubVersion: "0.2.0",
    localModMeta: { version: "0.3.0", git_sha: "abc1234567890def" },
    updates: makeSampleUpdates(),
    config: {
      ...tomlMod.defaultConfig(),
      upgrade: {
        channel: "releases",
        repo: "jstillwa/herdr-flock",
        auto_check: true,
        check_interval_hours: 6,
      },
    },
  });
  const viewSkew = createView("sidebar", {}, skewState);
  viewSkew.client.config = skewState.config;
  const treeSkew = renderWithGuard(env2, () =>
    sidebarMod.renderSidebar(viewSkew, env2.createCx(), env2.theme, skewState),
  );
  const skewPill = findById(treeSkew, "team-sidebar-upgrade");
  assert.ok(skewPill, "expected #team-sidebar-upgrade when hub lags behind local mod");
  const skewText = collectText(skewPill).join(" ").replace(/\s+/g, " ").trim();
  assert.ok(
    skewText.includes("Upgrade Hub"),
    `expected hub-skew pill to include 'Upgrade Hub', got ${JSON.stringify(skewText)}`,
  );

  // 7c. Skip suppression on releases channel ("v0.3.0")
  const env3 = resetHerdrTestEnv();
  env3.sharedMap.set("team.skippedUpdateId", "v0.3.0");
  const relState = makeBaseState({
    hubOnline: true,
    hubVersion: "0.2.0",
    localModMeta: { version: "0.2.0", git_sha: "aaaa1111bbbb2222" },
    updates: makeSampleUpdates(),
    config: {
      ...tomlMod.defaultConfig(),
      upgrade: {
        channel: "releases",
        repo: "jstillwa/herdr-flock",
        auto_check: true,
        check_interval_hours: 6,
      },
    },
  });
  const viewRel = createView("sidebar", {}, relState);
  viewRel.client.config = relState.config;
  const treeRelSkipped = renderWithGuard(env3, () =>
    sidebarMod.renderSidebar(viewRel, env3.createCx(), env3.theme, relState),
  );
  assert.equal(
    findById(treeRelSkipped, "team-sidebar-upgrade"),
    null,
    "expected #team-sidebar-upgrade to be suppressed when SKIPPED_UPDATE_ID === 'v0.3.0'",
  );

  // 7d. Up-to-date: localModMeta.version === "0.3.0" AND hubVersion === "0.3.0" (no SKIPPED_UPDATE_ID) -> hidden
  const env4 = resetHerdrTestEnv();
  const upToDateState = makeBaseState({
    hubOnline: true,
    hubVersion: "0.3.0",
    localModMeta: { version: "0.3.0", git_sha: "abc1234567890def" },
    updates: makeSampleUpdates(),
    config: {
      ...tomlMod.defaultConfig(),
      upgrade: {
        channel: "releases",
        repo: "jstillwa/herdr-flock",
        auto_check: true,
        check_interval_hours: 6,
      },
    },
  });
  const viewUpToDate = createView("sidebar", {}, upToDateState);
  viewUpToDate.client.config = upToDateState.config;
  const treeUpToDate = renderWithGuard(env4, () =>
    sidebarMod.renderSidebar(viewUpToDate, env4.createCx(), env4.theme, upToDateState),
  );
  assert.equal(
    findById(treeUpToDate, "team-sidebar-upgrade"),
    null,
    "expected #team-sidebar-upgrade NOT to render when both client and hub are up to date",
  );
});

test("8. Config Studio Updates card displays versions, switches channel, checks updates, opens dialog, clears skip, and passes tooltip + render guards", async () => {
  const env = resetHerdrTestEnv();
  env.sharedMap.set("team.skippedUpdateId", "v0.3.0");

  // CLI version comes from local metadata / local probe, never inside Hub /snapshot updates.
  const state = makeBaseState({
    hubOnline: true,
    hubVersion: "0.2.0",
    localModMeta: { version: "0.2.0", cli_version: "0.2.0", git_sha: "aaaa1111bbbb2222" },
    upgradeProbe: makeUpgradeProbe(),
    updates: makeSampleUpdates(),
    config: {
      ...tomlMod.defaultConfig(),
      upgrade: {
        channel: "releases",
        repo: "jstillwa/herdr-flock",
        auto_check: true,
        check_interval_hours: 6,
      },
    },
  });

  const panelView = createView("panel", {}, state, { configLoaded: true, hubToken: "hub-tok" });
  panelView.client.config = state.config;

  const checkCalls = [];
  panelView.client.checkForUpdates = async (force) => {
    checkCalls.push(force);
    return state.updates;
  };
  panelView.client.refreshAll = async () => ({ changed: false, state });
  env.execImpl = async () => ({
    code: 0,
    stdout: JSON.stringify({ saved: true }),
    stderr: "",
  });

  const tree = renderWithGuard(env, () =>
    configMod.renderConfig(panelView, env.createCx(), env.theme, state),
  );
  await env.flushSpawns();

  assertNonEchoTooltips(tree, "config-updates");

  const card = findById(tree, "cfg-card-updates");
  assert.ok(card, "expected #cfg-card-updates in Config Studio");
  const cardText = collectText(card).join(" ");
  assert.match(cardText, /Mod/i, "expected Mod version label in #cfg-card-updates");
  assert.match(cardText, /CLI/i, "expected CLI version label in #cfg-card-updates");
  assert.match(cardText, /Hub/i, "expected Hub version label in #cfg-card-updates");
  assert.ok(cardText.includes("0.2.0"), "expected installed version 0.2.0 in #cfg-card-updates");

  // Channel pills: releases and main
  const relPill = findById(card, "cfg-updates-channel-releases");
  const mainPill = findById(card, "cfg-updates-channel-main");
  assert.ok(relPill, "expected #cfg-updates-channel-releases pill");
  assert.ok(mainPill && typeof mainPill._handlers?.click === "function", "expected clickable #cfg-updates-channel-main pill");

  mainPill._handlers.click({}, env.createCx());
  await env.flushSpawns();
  const cfgSetCall = env.execCalls.find(
    (c) =>
      Array.isArray(c.args) &&
      c.args[0] === "config" &&
      c.args[1] === "set" &&
      c.args.includes("--upgrade-channel") &&
      c.args[c.args.indexOf("--upgrade-channel") + 1] === "main" &&
      c.args.includes("--json"),
  );
  assert.ok(
    cfgSetCall,
    `expected team config set --upgrade-channel main --json, got ${JSON.stringify(env.execCalls)}`,
  );
  assert.equal(
    env.sharedMap.get("team.upgradeChannel"),
    "main",
    "expected clicking main channel pill to update SHARED_KEYS.UPGRADE_CHANNEL",
  );

  // Check now button triggers checkForUpdates(true)
  const checkBtn = findById(card, "cfg-updates-check");
  assert.ok(checkBtn && typeof checkBtn._handlers?.click === "function", "expected clickable #cfg-updates-check");
  checkBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(checkCalls, [true], "expected #cfg-updates-check to call checkForUpdates(true)");

  // Open Upgrade... opens upgrade overlay
  const openBtn = findById(card, "cfg-updates-open");
  assert.ok(openBtn && typeof openBtn._handlers?.click === "function", "expected clickable #cfg-updates-open");
  openBtn._handlers.click({}, env.createCx());
  assert.ok(
    env.openOverlayCalls.some((c) => c.props?.overlayKind === "upgrade"),
    "expected #cfg-updates-open to open 'upgrade' overlay",
  );

  // Clear skip button appears when SKIPPED_UPDATE_ID is set and clears it on click
  const clearSkipBtn = findById(card, "cfg-updates-clear-skip");
  assert.ok(
    clearSkipBtn && typeof clearSkipBtn._handlers?.click === "function",
    "expected clickable #cfg-updates-clear-skip when SKIPPED_UPDATE_ID is set",
  );
  clearSkipBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.ok(
    !env.sharedMap.get("team.skippedUpdateId"),
    `expected #cfg-updates-clear-skip to clear SKIPPED_UPDATE_ID, got ${JSON.stringify(env.sharedMap.get("team.skippedUpdateId"))}`,
  );
});

test("9. Upgrade dialog onMount probes CLI (guarding checking()) and renders multi-release and main changelogs", async () => {
  // 9a. checking() === true skips onMount CLI probe
  const envChk = resetHerdrTestEnv({ checking: true });
  const chkProps = { role: "overlay", overlay: "ov-up-chk", overlayKind: "upgrade" };
  envChk.props = chkProps;
  const chkView = new TeamMod();
  chkView.init(chkProps, envChk.createCx());
  overlayRegistryMod.mountOverlay(chkView, chkProps, envChk.createCx(), lifecycleMod.makeSleepFn);
  await envChk.flushSpawns();
  assert.equal(envChk.execCalls.length, 0, "upgrade overlay onMount must skip CLI probe while checking() is true");

  // 9b. Releases channel: onMount invokes team upgrade check --json and renders ALL skipped releases (v0.3.0 AND v0.2.1)
  const envRel = resetHerdrTestEnv();
  const relProbe = makeUpgradeProbe({ channel: "releases" });
  envRel.execImpl = async (_cmd, args) => {
    if (args[0] === "upgrade" && args[1] === "check") {
      return { code: 0, stdout: JSON.stringify(relProbe), stderr: "" };
    }
    return { code: 0, stdout: "{}", stderr: "" };
  };
  const relState = makeBaseState({
    hubOnline: true,
    hubVersion: "0.2.0",
    localModMeta: { version: "0.2.0", git_sha: "aaaa1111bbbb2222" },
    updates: makeSampleUpdates(),
  });
  const relProps = { role: "overlay", overlay: "ov-up-rel", overlayKind: "upgrade" };
  envRel.props = relProps;
  const relView = createView("overlay", relProps, relState);
  relView.client.config = relState.config;

  overlayRegistryMod.mountOverlay(relView, relProps, envRel.createCx(), lifecycleMod.makeSleepFn);
  await envRel.flushSpawns();

  const probeCall = envRel.execCalls.find(
    (c) => Array.isArray(c.args) && c.args[0] === "upgrade" && c.args[1] === "check" && c.args.includes("--json"),
  );
  assert.ok(probeCall, `expected onMount to run team upgrade check --json, got ${JSON.stringify(envRel.execCalls)}`);

  const relTree = renderWithGuard(envRel, () =>
    overlayRegistryMod.renderOverlay(relView, envRel.createCx(), envRel.theme, relState),
  );
  assertNonEchoTooltips(relTree, "upgrade-overlay");

  const relChangelog = findById(relTree, "ov-upgrade-changelog");
  assert.ok(relChangelog, "expected #ov-upgrade-changelog in upgrade dialog");
  const relChangelogText = collectText(relChangelog).join(" ");
  assert.ok(relChangelogText.includes("v0.3.0"), "expected v0.3.0 in releases changelog pane");
  assert.ok(relChangelogText.includes("Added Upgrade Available sidebar pill"), "expected v0.3.0 notes in changelog pane");
  assert.ok(relChangelogText.includes("v0.2.1"), "expected skipped release v0.2.1 in releases changelog pane");
  assert.ok(relChangelogText.includes("Fixed remote hub snapshot reconnect race"), "expected v0.2.1 notes in changelog pane");

  // 9c. Main channel: renders commit messages + short SHAs AND top-level unreleased_changelog lines
  const envMain = resetHerdrTestEnv();
  const mainProbe = makeUpgradeProbe({
    channel: "main",
    target_id: "abc1234",
    target_label: "abc1234",
  });
  envMain.execImpl = async (_cmd, args) => {
    if (args[0] === "upgrade" && args[1] === "check") {
      return { code: 0, stdout: JSON.stringify(mainProbe), stderr: "" };
    }
    return { code: 0, stdout: "{}", stderr: "" };
  };
  const mainState = makeBaseState({
    hubOnline: true,
    hubVersion: "0.2.0",
    localModMeta: { version: "0.2.0", git_sha: "aaaa1111bbbb2222" },
    updates: makeSampleUpdates(),
    config: {
      ...tomlMod.defaultConfig(),
      upgrade: {
        channel: "main",
        repo: "jstillwa/herdr-flock",
        auto_check: true,
        check_interval_hours: 6,
      },
    },
  });
  const mainProps = { role: "overlay", overlay: "ov-up-main", overlayKind: "upgrade" };
  envMain.props = mainProps;
  const mainView = createView("overlay", mainProps, mainState);
  mainView.client.config = mainState.config;

  overlayRegistryMod.mountOverlay(mainView, mainProps, envMain.createCx(), lifecycleMod.makeSleepFn);
  await envMain.flushSpawns();

  const mainTree = renderWithGuard(envMain, () =>
    overlayRegistryMod.renderOverlay(mainView, envMain.createCx(), envMain.theme, mainState),
  );
  const mainChangelog = findById(mainTree, "ov-upgrade-changelog");
  assert.ok(mainChangelog, "expected #ov-upgrade-changelog on main channel");
  const mainChangelogText = collectText(mainChangelog).join(" ");
  assert.ok(mainChangelogText.includes("abc1234"), "expected commit short SHA abc1234 in main changelog pane");
  assert.ok(
    mainChangelogText.includes("feat(upgrade): add upgrade dialog and sidebar pill"),
    "expected commit message in main changelog pane",
  );
  assert.ok(mainChangelogText.includes("def5678"), "expected second commit short SHA def5678 in main changelog pane");
  assert.ok(
    mainChangelogText.includes("Upgrade Available banner with releases and main channels"),
    "expected unreleased_changelog lines in main changelog pane",
  );
});

test("10. Upgrade dialog target checkboxes pre-check lagging targets, guard dirty checkout and unsupported hub, and handle #ov-upgrade-skip", async () => {
  // 10a. Both behind -> both pre-checked; clicking #ov-upgrade-skip sets SKIPPED_UPDATE_ID and closes overlay
  const envBoth = resetHerdrTestEnv();
  const bothProbe = makeUpgradeProbe();
  envBoth.execImpl = async () => ({ code: 0, stdout: JSON.stringify(bothProbe), stderr: "" });
  const bothState = makeBaseState({
    hubOnline: true,
    hubVersion: "0.2.0",
    localModMeta: { version: "0.2.0", git_sha: "aaaa1111bbbb2222" },
    updates: makeSampleUpdates(),
  });
  const bothProps = { role: "overlay", overlay: "ov-up-both", overlayKind: "upgrade" };
  envBoth.props = bothProps;
  const bothView = createView("overlay", bothProps, bothState);
  bothView.client.config = bothState.config;
  overlayRegistryMod.mountOverlay(bothView, bothProps, envBoth.createCx(), lifecycleMod.makeSleepFn);
  await envBoth.flushSpawns();

  const bothTree = renderWithGuard(envBoth, () =>
    overlayRegistryMod.renderOverlay(bothView, envBoth.createCx(), envBoth.theme, bothState),
  );
  const clientChkBoth = findById(bothTree, "ov-upgrade-target-client");
  const serverChkBoth = findById(bothTree, "ov-upgrade-target-server");
  assert.ok(clientChkBoth, "expected #ov-upgrade-target-client");
  assert.ok(serverChkBoth, "expected #ov-upgrade-target-server");
  assert.equal(isCheckboxChecked(clientChkBoth), true, "expected client target pre-checked when client is behind");
  assert.equal(isCheckboxChecked(serverChkBoth), true, "expected server target pre-checked when server is behind");

  const skipBtn = findById(bothTree, "ov-upgrade-skip");
  assert.ok(skipBtn && typeof skipBtn._handlers?.click === "function", "expected clickable #ov-upgrade-skip");
  skipBtn._handlers.click({}, envBoth.createCx());
  await envBoth.flushSpawns();
  assert.equal(envBoth.sharedMap.get("team.skippedUpdateId"), "v0.3.0");
  assert.ok(
    envBoth.closeOverlayCalls.some((c) => c.id === "ov-up-both"),
    "expected #ov-upgrade-skip to close the overlay",
  );

  // 10b. Hub-only skew -> pre-checks server ONLY (client unchecked)
  const envSkew = resetHerdrTestEnv();
  const skewProbe = makeUpgradeProbe({
    client_behind: false,
    mod_behind: false,
    cli_behind: false,
    hub_behind: true,
    skew_only: true,
    client: {
      version: "0.3.0",
      mod_version: "0.3.0",
      cli_version: "0.3.0",
      behind: false,
    },
    server: {
      version: "0.2.0",
      behind: true,
    },
  });
  envSkew.execImpl = async () => ({ code: 0, stdout: JSON.stringify(skewProbe), stderr: "" });
  const skewState = makeBaseState({
    hubOnline: true,
    hubVersion: "0.2.0",
    localModMeta: { version: "0.3.0", git_sha: "abc1234567890def" },
    updates: makeSampleUpdates(),
  });
  const skewProps = { role: "overlay", overlay: "ov-up-skew", overlayKind: "upgrade" };
  envSkew.props = skewProps;
  const skewView = createView("overlay", skewProps, skewState);
  skewView.client.config = skewState.config;
  overlayRegistryMod.mountOverlay(skewView, skewProps, envSkew.createCx(), lifecycleMod.makeSleepFn);
  await envSkew.flushSpawns();

  const skewTree = renderWithGuard(envSkew, () =>
    overlayRegistryMod.renderOverlay(skewView, envSkew.createCx(), envSkew.theme, skewState),
  );
  assert.equal(
    isCheckboxChecked(findById(skewTree, "ov-upgrade-target-client")),
    false,
    "expected client target unchecked when only Hub is behind",
  );
  assert.equal(
    isCheckboxChecked(findById(skewTree, "ov-upgrade-target-server")),
    true,
    "expected server target pre-checked when Hub is behind",
  );

  // 10c. Dirty client checkout -> dirty warning shown and #ov-upgrade-target-client disabled
  const envDirty = resetHerdrTestEnv();
  const dirtyProbe = makeUpgradeProbe({
    client: {
      dirty: true,
    },
  });
  envDirty.execImpl = async () => ({ code: 0, stdout: JSON.stringify(dirtyProbe), stderr: "" });
  const dirtyProps = { role: "overlay", overlay: "ov-up-dirty", overlayKind: "upgrade" };
  envDirty.props = dirtyProps;
  const dirtyView = createView("overlay", dirtyProps, bothState);
  dirtyView.client.config = bothState.config;
  overlayRegistryMod.mountOverlay(dirtyView, dirtyProps, envDirty.createCx(), lifecycleMod.makeSleepFn);
  await envDirty.flushSpawns();

  const dirtyTree = renderWithGuard(envDirty, () =>
    overlayRegistryMod.renderOverlay(dirtyView, envDirty.createCx(), envDirty.theme, bothState),
  );
  const dirtyText = collectText(dirtyTree).join(" ");
  assert.match(dirtyText, /dirty|uncommitted/i, "expected dirty-checkout warning when client.dirty is true");
  const dirtyClientChk = findById(dirtyTree, "ov-upgrade-target-client");
  assert.ok(dirtyClientChk, "expected #ov-upgrade-target-client to render in disabled state");
  assert.equal(isCheckboxChecked(dirtyClientChk), false, "dirty client target must not be pre-checked");
  if (typeof dirtyClientChk._handlers?.click === "function") {
    dirtyClientChk._handlers.click({}, envDirty.createCx());
    const afterClickTree = renderWithGuard(envDirty, () =>
      overlayRegistryMod.renderOverlay(dirtyView, envDirty.createCx(), envDirty.theme, bothState),
    );
    assert.equal(
      isCheckboxChecked(findById(afterClickTree, "ov-upgrade-target-client")),
      false,
      "clicking disabled dirty client target must not check it",
    );
  }

  // 10d. Unsupported hub_support -> disables #ov-upgrade-target-server and renders manual upgrade guide steps
  const envManual = resetHerdrTestEnv();
  const manualProbe = makeUpgradeProbe({
    hub_support: {
      supported: false,
      mode: "manual",
      reason: "Hub runs in an unmanaged container",
      manual_steps: [
        "SSH into the hub host",
        "Run uv tool upgrade herdr-team",
        "Restart the team-hub service",
      ],
    },
  });
  envManual.execImpl = async () => ({ code: 0, stdout: JSON.stringify(manualProbe), stderr: "" });
  const manualProps = { role: "overlay", overlay: "ov-up-manual", overlayKind: "upgrade" };
  envManual.props = manualProps;
  const manualView = createView("overlay", manualProps, bothState);
  manualView.client.config = bothState.config;
  overlayRegistryMod.mountOverlay(manualView, manualProps, envManual.createCx(), lifecycleMod.makeSleepFn);
  await envManual.flushSpawns();

  const manualTree = renderWithGuard(envManual, () =>
    overlayRegistryMod.renderOverlay(manualView, envManual.createCx(), envManual.theme, bothState),
  );
  const manualText = collectText(manualTree).join(" ");
  assert.match(manualText, /manual|SSH into the hub host|uv tool upgrade/i, "expected manual upgrade guide steps");
  const manualServerChk = findById(manualTree, "ov-upgrade-target-server");
  assert.ok(manualServerChk, "expected #ov-upgrade-target-server to render in disabled state");
  assert.equal(isCheckboxChecked(manualServerChk), false, "unsupported server target must not be pre-checked");
  if (typeof manualServerChk._handlers?.click === "function") {
    manualServerChk._handlers.click({}, envManual.createCx());
    const afterClickTree = renderWithGuard(envManual, () =>
      overlayRegistryMod.renderOverlay(manualView, envManual.createCx(), envManual.theme, bothState),
    );
    assert.equal(
      isCheckboxChecked(findById(afterClickTree, "ov-upgrade-target-server")),
      false,
      "clicking disabled unsupported server target must not check it",
    );
  }
});

test("11. Upgrade dialog #ov-upgrade-run executes upgrade, displays step log, polls handed_off via asyncCx.sleep, and keeps overlay open on error", async () => {
  // 11a. Synchronous completion: both targets checked -> invokes upgrade --all --channel releases --json (or server then client) and displays step log
  const envSync = resetHerdrTestEnv();
  const probe = makeUpgradeProbe({ channel: "releases" });
  const upgradeRunCalls = [];
  envSync.execImpl = async (_cmd, args) => {
    if (args[0] === "upgrade" && args[1] === "check") {
      return { code: 0, stdout: JSON.stringify(probe), stderr: "" };
    }
    if (args[0] === "upgrade") {
      upgradeRunCalls.push([...args]);
      return {
        code: 0,
        stdout: JSON.stringify({
          ok: true,
          status: "completed",
          target: "v0.3.0",
          error: "",
          steps: [
            { name: "server", target: "server", ok: true, status: "ok", message: "Upgraded team-hub to v0.3.0" },
            { name: "client", target: "client", ok: true, status: "ok", message: "Upgraded local CLI and Herdr mod to v0.3.0" },
          ],
        }),
        stderr: "",
      };
    }
    return { code: 0, stdout: "{}", stderr: "" };
  };
  const state = makeBaseState({
    hubOnline: true,
    hubVersion: "0.2.0",
    localModMeta: { version: "0.2.0", git_sha: "aaaa1111bbbb2222" },
    updates: makeSampleUpdates(),
  });
  const syncProps = { role: "overlay", overlay: "ov-up-run-sync", overlayKind: "upgrade" };
  envSync.props = syncProps;
  const syncView = createView("overlay", syncProps, state);
  syncView.client.config = state.config;
  overlayRegistryMod.mountOverlay(syncView, syncProps, envSync.createCx(), lifecycleMod.makeSleepFn);
  await envSync.flushSpawns();

  const beforeRunTree = renderWithGuard(envSync, () =>
    overlayRegistryMod.renderOverlay(syncView, envSync.createCx(), envSync.theme, state),
  );
  const runBtn = findById(beforeRunTree, "ov-upgrade-run");
  assert.ok(runBtn && typeof runBtn._handlers?.click === "function", "expected clickable #ov-upgrade-run");
  runBtn._handlers.click({}, envSync.createCx());
  await envSync.flushSpawns();

  assert.ok(upgradeRunCalls.length >= 1, "expected #ov-upgrade-run to invoke team upgrade");
  const invokedAll = upgradeRunCalls.some(
    (args) =>
      args[0] === "upgrade" &&
      args.includes("--all") &&
      args.includes("--channel") &&
      args[args.indexOf("--channel") + 1] === "releases" &&
      args.includes("--json"),
  );
  const invokedServerThenClient =
    upgradeRunCalls.length >= 2 &&
    upgradeRunCalls[0].some((a) => a === "--server" || a === "server") &&
    upgradeRunCalls[1].some((a) => a === "--client" || a === "client") &&
    upgradeRunCalls[0].includes("--json") &&
    upgradeRunCalls[1].includes("--json");
  assert.ok(
    invokedAll || invokedServerThenClient,
    `expected --all --channel releases --json (or server then client), got ${JSON.stringify(upgradeRunCalls)}`,
  );

  const afterSyncTree = renderWithGuard(envSync, () =>
    overlayRegistryMod.renderOverlay(syncView, envSync.createCx(), envSync.theme, state),
  );
  assertNonEchoTooltips(afterSyncTree, "upgrade-overlay-run");
  const afterSyncText = collectText(afterSyncTree).join(" ");
  assert.ok(
    afterSyncText.includes("Upgraded team-hub to v0.3.0") || afterSyncText.includes("Upgraded local CLI"),
    `expected step log messages in rendered overlay, got ${JSON.stringify(afterSyncText)}`,
  );

  // 11b. Handed-off upgrade: polls team upgrade status --json via asyncCx.sleep (NEVER setTimeout) until completed
  const envPoll = resetHerdrTestEnv();
  // Confirm setTimeout throws in this test env so any accidental setTimeout usage fails loudly.
  assert.throws(() => globalThis.setTimeout(() => {}, 10), /setTimeout is not available/);

  const statusCalls = [];
  const sleepCalls = [];
  envPoll.execImpl = async (_cmd, args) => {
    if (args[0] === "upgrade" && args[1] === "check") {
      return { code: 0, stdout: JSON.stringify(probe), stderr: "" };
    }
    if (args[0] === "upgrade" && args[1] === "status") {
      statusCalls.push([...args]);
      if (statusCalls.length === 1) {
        return {
          code: 0,
          stdout: JSON.stringify({
            status: "running",
            ok: true,
            target: "v0.3.0",
            steps: [{ name: "server", ok: true, status: "running", message: "Restarting team-hub" }],
            error: "",
            status_file: "/tmp/herdr-upgrade-status.json",
          }),
          stderr: "",
        };
      }
      return {
        code: 0,
        stdout: JSON.stringify({
          status: "completed",
          ok: true,
          target: "v0.3.0",
          steps: [
            { name: "server", ok: true, status: "ok", message: "Hub restarted on v0.3.0" },
            { name: "client", ok: true, status: "ok", message: "Client upgraded to v0.3.0" },
          ],
          error: "",
          status_file: "/tmp/herdr-upgrade-status.json",
        }),
        stderr: "",
      };
    }
    if (args[0] === "upgrade") {
      return {
        code: 0,
        stdout: JSON.stringify({
          ok: true,
          handed_off: true,
          status_file: "/tmp/herdr-upgrade-status.json",
          status: "running",
          target: "v0.3.0",
          steps: [{ name: "handoff", ok: true, status: "running", message: "Handed off upgrade worker" }],
          error: "",
        }),
        stderr: "",
      };
    }
    return { code: 0, stdout: "{}", stderr: "" };
  };

  const pollProps = { role: "overlay", overlay: "ov-up-run-poll", overlayKind: "upgrade" };
  envPoll.props = pollProps;
  const pollView = createView("overlay", pollProps, state);
  pollView.client.config = state.config;
  overlayRegistryMod.mountOverlay(
    pollView,
    pollProps,
    createSleepTrackingCx(envPoll, sleepCalls),
    lifecycleMod.makeSleepFn,
  );
  await envPoll.flushSpawns();

  const pollTreeBefore = renderWithGuard(envPoll, () =>
    overlayRegistryMod.renderOverlay(pollView, envPoll.createCx(), envPoll.theme, state),
  );
  const pollRunBtn = findById(pollTreeBefore, "ov-upgrade-run");
  assert.ok(pollRunBtn && typeof pollRunBtn._handlers?.click === "function", "expected clickable #ov-upgrade-run");

  pollRunBtn._handlers.click({}, createSleepTrackingCx(envPoll, sleepCalls));
  await envPoll.flushSpawns();

  assert.ok(statusCalls.length >= 2, `expected polling team upgrade status --json until completed, got ${statusCalls.length} calls`);
  for (const args of statusCalls) {
    assert.equal(args[0], "upgrade");
    assert.equal(args[1], "status");
    assert.ok(args.includes("--json"), "upgrade status poll must pass --json");
  }
  assert.ok(sleepCalls.length >= 1, "expected polling loop to wait via asyncCx.sleep (not setTimeout)");

  const pollTreeAfter = renderWithGuard(envPoll, () =>
    overlayRegistryMod.renderOverlay(pollView, envPoll.createCx(), envPoll.theme, state),
  );
  const pollTextAfter = collectText(pollTreeAfter).join(" ");
  assert.match(
    pollTextAfter,
    /complet|upgraded|Hub restarted on v0\.3\.0/i,
    `expected completion state after handed-off poll finished, got ${JSON.stringify(pollTextAfter)}`,
  );

  // 11c. Failure path: team upgrade returns { ok: false, code: 1, error: "..." } -> keeps overlay open and displays error inline
  const envErr = resetHerdrTestEnv();
  envErr.execImpl = async (_cmd, args) => {
    if (args[0] === "upgrade" && args[1] === "check") {
      return { code: 0, stdout: JSON.stringify(probe), stderr: "" };
    }
    if (args[0] === "upgrade") {
      return {
        code: 1,
        stdout: JSON.stringify({
          ok: false,
          code: 1,
          error: "Hub restart failed: permission denied",
        }),
        stderr: "",
      };
    }
    return { code: 0, stdout: "{}", stderr: "" };
  };

  const errProps = { role: "overlay", overlay: "ov-up-run-err", overlayKind: "upgrade" };
  envErr.props = errProps;
  const errView = createView("overlay", errProps, state);
  errView.client.config = state.config;
  overlayRegistryMod.mountOverlay(errView, errProps, envErr.createCx(), lifecycleMod.makeSleepFn);
  await envErr.flushSpawns();

  const errTreeBefore = renderWithGuard(envErr, () =>
    overlayRegistryMod.renderOverlay(errView, envErr.createCx(), envErr.theme, state),
  );
  const errRunBtn = findById(errTreeBefore, "ov-upgrade-run");
  assert.ok(errRunBtn && typeof errRunBtn._handlers?.click === "function", "expected clickable #ov-upgrade-run");

  errRunBtn._handlers.click({}, envErr.createCx());
  await envErr.flushSpawns();

  assert.equal(envErr.closeOverlayCalls.length, 0, "overlay must stay open when team upgrade fails");
  const errTreeAfter = renderWithGuard(envErr, () =>
    overlayRegistryMod.renderOverlay(errView, envErr.createCx(), envErr.theme, state),
  );
  const errTextAfter = collectText(errTreeAfter).join(" ");
  assert.ok(
    errTextAfter.includes("Hub restart failed: permission denied"),
    `expected inline error message in rendered overlay, got ${JSON.stringify(errTextAfter)}`,
  );
});
