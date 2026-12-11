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

test("36. Hung fetch times out cleanly, forceRefresh breaks stale locks, and computeDigest tracks bead/folder changes", async () => {
  const env = resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  try {
    const view = createView("panel");
    view.client = new clientMod.TeamClient();

    // 36a. Hung fetch times out via asyncCx.sleep and clears inFlight + refreshing
    globalThis.fetch = () => new Promise(() => {});
    const cxHang = env.createCx();
    view.forceRefresh(cxHang, { timeoutMs: 25, overallTimeoutMs: 60 });
    assert.equal(view.refreshing, true);
    assert.ok(cxHang.notifyCount >= 1, "forceRefresh must notify immediately for spinner feedback");
    await env.flushSpawns();

    assert.equal(view.refreshing, false, "view.refreshing must reset to false after timeout");
    assert.equal(view.client.inFlight, null, "client.inFlight must clear after timeout");
    assert.equal(view.client.state.hasSynced, true);
    assert.equal(view.client.state.bdOnline, false);
    assert.equal(view.client.state.hubOnline, false);
    assert.match(view.client.state.offlineReason, /timed out/i);

    // 36b. Stale-lock recovery: wedged view.refreshing + wedged client.inFlight
    let releaseStaleFetch = null;
    const staleInFlight = new Promise((resolve) => {
      releaseStaleFetch = resolve;
    });
    view.client.inFlight = staleInFlight;
    view.client.inFlightStartedAt = Date.now() - 20000;
    const oldEpoch = view.client.refreshEpoch;

    view.refreshing = true;
    view.refreshingStartedAt = Date.now() - 20000;
    const prevVersion = Number(env.sharedMap.get("team.dataVersion")) || 0;

    globalThis.fetch = async (url) => {
      const u = String(url);
      let body = { items: [] };
      if (u.includes("/v0/beads/issues")) {
        body = {
          items: [
            {
              id: "bd-900",
              title: "Updated Title",
              status: "in_progress",
              assignee: "alice",
              priority: 1,
              parent: "bd-10",
              issue_type: "task",
              updated_at: "2026-01-01T00:00:00Z",
              labels: [],
            },
          ],
          has_more: false,
        };
      } else if (u.includes("/v0/beads/context")) {
        body = { backend: "dolt", database: "herdr" };
      } else if (u.includes("/settings")) {
        body = { max_concurrent_runs: 8 };
      }
      return {
        ok: true,
        status: 200,
        async text() {
          return JSON.stringify(body);
        },
      };
    };

    const cxRecover = env.createCx();
    view.forceRefresh(cxRecover);
    await env.flushSpawns();
    // Resolve the stale promise afterward; it must NOT clobber the newer refresh.
    releaseStaleFetch({ changed: false });
    await Promise.resolve();

    assert.ok(view.client.refreshEpoch > oldEpoch, "stale inFlight must bump refreshEpoch");
    assert.equal(view.refreshing, false, "view.refreshing must reset to false after recovery");
    assert.equal(view.client.inFlight, null);
    assert.equal(view.client.state.bdOnline, true);
    assert.equal(view.client.state.hubOnline, true);
    assert.equal(view.client.state.beads.length, 1);
    assert.equal(view.client.state.beads[0].assignee, "alice");
    assert.ok(
      (Number(env.sharedMap.get("team.dataVersion")) || 0) > prevVersion,
      "forceRefresh must bump team.dataVersion",
    );

    // 36c. computeDigest detects bead title, assignee, priority, parent, issue_type, and agent folder
    const c = view.client;
    c.state.agentProfiles = [{ slug: "coder", folder: "Eng" }];
    const d0 = c.computeDigest();

    c.state.beads[0].assignee = "bob";
    const dAssignee = c.computeDigest();
    assert.notEqual(dAssignee, d0, "digest must detect bead assignee change");

    c.state.beads[0].priority = 0;
    const dPriority = c.computeDigest();
    assert.notEqual(dPriority, dAssignee, "digest must detect bead priority change");

    c.state.beads[0].title = "Renamed Title";
    const dTitle = c.computeDigest();
    assert.notEqual(dTitle, dPriority, "digest must detect bead title change");

    c.state.beads[0].parent = "bd-20";
    const dParent = c.computeDigest();
    assert.notEqual(dParent, dTitle, "digest must detect bead parent change");

    c.state.beads[0].issue_type = "bug";
    const dType = c.computeDigest();
    assert.notEqual(dType, dParent, "digest must detect bead issue_type change");

    c.state.agentProfiles[0].folder = "QA";
    const dFolder = c.computeDigest();
    assert.notEqual(dFolder, dType, "digest must detect agent profile folder change");

    // 36d. refreshDrawerData recovers cleanly on hung fetch timeout
    globalThis.fetch = () => new Promise(() => {});
    const drawerView = createView("room-drawer");
    drawerView.client = c;
    drawerView.drawerTargetBeadId = "bd-900";
    drawerView.drawerLoading = true;
    drawerView.drawerLoadingStartedAt = Date.now() - 20000;
    drawerView.refreshDrawerData(env.createCx(), "bd-900", null, true, {
      timeoutMs: 25,
      overallTimeoutMs: 60,
    });
    assert.equal(drawerView.drawerLoading, true);
    await env.flushSpawns();
    assert.equal(drawerView.drawerLoading, false, "drawerLoading must reset after timeout");
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("37. Dropdown Popup has explicit non-zero scroll height, click-to-open, mouse_down_out dismiss, sequential syncHosts, and no stale poll sleep leak", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: "dev-box-01", layout: "ready" }],
  });

  // 37a. renderDropdown produces Popup with explicit numeric h() on scroll, trigger click, and mouse_down_out
  let openState = false;
  const sections = dropdownMod.buildAgentDropdownSections([
    { slug: "coder", display_name: "Coder", folder: "Engineering", harness: "claude", model: "sonnet", role: "Worker" },
    { slug: "qa", display_name: "QA", folder: "QA", harness: "codex", model: "gpt-5.3-codex", role: "Reviewer" },
  ]);
  const closedPopup = renderWithGuard(env, () =>
    dropdownMod.renderDropdown(env.theme, {
      id: "test-dd",
      open: openState,
      onOpenChange: (next) => {
        openState = next;
      },
      triggerLabel: "Pick agent",
      sections,
    }),
  );
  assert.equal(closedPopup.tag, "Popup");
  assert.equal(closedPopup._id, "test-dd-popup");
  const trig = findById(closedPopup, "test-dd");
  assert.ok(trig?._handlers?.click, "trigger must carry direct on_click");
  assert.equal(findById(closedPopup, "test-dd-menu"), null, "menu hidden when closed");

  trig._handlers.click({}, env.createCx());
  assert.equal(openState, true, "clicking trigger toggles openState to true");

  const openPopup = renderWithGuard(env, () =>
    dropdownMod.renderDropdown(env.theme, {
      id: "test-dd",
      open: openState,
      onOpenChange: (next) => {
        openState = next;
      },
      triggerLabel: "Pick agent",
      sections,
    }),
  );
  const menuEl = findById(openPopup, "test-dd-menu");
  const scrollEl = findById(openPopup, "test-dd-scroll");
  assert.ok(menuEl?._handlers?.mouse_down_out, "menuEl must carry on_mouse_down_out");
  assert.ok(scrollEl, "missing scroll container");
  const hCall = scrollEl._calls.find((c) => c[0] === "h");
  assert.ok(hCall && Number(hCall[1][0]) >= 44 && Number(hCall[1][0]) <= 260, "scroll must have explicit bounded height");
  assert.equal(scrollEl._calls.some((c) => c[0] === "flex_1"), false, "scroll must NOT use flex_1()");
  assert.equal(scrollEl._calls.some((c) => c[0] === "min_h"), false, "scroll must NOT use min_h(0)");

  menuEl._handlers.mouse_down_out({}, env.createCx());
  assert.equal(openState, false, "mouse_down_out dismisses open dropdown");

  // 37b. Live Folders dropdown in Agents Studio opens on click, sets folderVal, and closes on mouse_down_out
  const profiles = [
    { slug: "api-dev", folder: "Engineering", harness: "claude", model: "sonnet", role: "Backend" },
    { slug: "qa-bot", folder: "QA", harness: "codex", model: "gpt-5.3-codex", role: "QA" },
  ];
  const state = makeBaseState({ agentProfiles: profiles });
  env.sharedMap.set("team.studioTab", "agents");
  const panelView = createView("panel", {}, state);
  renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  await env.flushSpawns();

  const studioTree1 = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  findById(studioTree1, "studio-ed-folder-pick")._handlers.click({}, env.createCx());
  assert.equal(panelView.agentEd.folderMenuOpen, true);

  const studioTreeOpen = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  const folderScroll = findById(studioTreeOpen, "studio-ed-folder-pick-scroll");
  const folderH = folderScroll._calls.find((c) => c[0] === "h");
  assert.ok(folderH && Number(folderH[1][0]) >= 44);
  findById(studioTreeOpen, "studio-ed-folder-pick-item-qa")._handlers.click({}, env.createCx());
  assert.equal(panelView.agentEd.folderVal, "QA");
  assert.equal(panelView.agentEd.folderMenuOpen, false);

  findById(studioTree1, "studio-ed-folder-pick")._handlers.click({}, env.createCx());
  const studioTreeReopen = renderWithGuard(env, () =>
    studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state),
  );
  findById(studioTreeReopen, "studio-ed-folder-pick-menu")._handlers.mouse_down_out({}, env.createCx());
  assert.equal(panelView.agentEd.folderMenuOpen, false);

  // 37c. syncHosts executes agents sync THEN teams sync sequentially
  let activeCliCount = 0;
  let maxConcurrentCli = 0;
  const cliSeq = [];
  panelView.client.runTeamCli = async (args) => {
    activeCliCount += 1;
    maxConcurrentCli = Math.max(maxConcurrentCli, activeCliCount);
    cliSeq.push(args);
    await env.createCx().sleep(15);
    activeCliCount -= 1;
    return { ok: true, data: {} };
  };
  findById(studioTree1, "studio-btn-sync-hosts")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(maxConcurrentCli, 1, "syncHosts must run sequentially, never concurrently");
  assert.deepEqual(cliSeq, [
    ["agents", "sync", "--json"],
    ["teams", "sync", "--json"],
  ]);
  assert.match(panelView.studio.status, /Synced agents & teams .* in \d+\.\d+s/);

  // 37d. Foreground mutation never uses stale poll _activeSleep
  const origFetch = globalThis.fetch;
  try {
    let pollSleepCalls = 0;
    const client = new clientMod.TeamClient();
    client.configLoaded = true;
    client._activeSleep = (ms) => {
      pollSleepCalls += 1;
      return env.createCx().sleep(ms);
    };
    globalThis.fetch = async () => ({
      ok: true,
      status: 200,
      async text() {
        return JSON.stringify({ id: "r-ok", name: "Test", body: "Body" });
      },
    });
    await client.createContextRule({ name: "Test", body: "Body" });
    assert.equal(pollSleepCalls, 0, "foreground write must NOT use stale _activeSleep");
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("51. Fleet Overview handles cached->live refresh, reqSeq guard, merge/sort/filter, Open Room, Peek, Open Config, and Force", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: "dev-02", layout: "ready" }],
    agents: [
      { address: "local/t-done", status: "done", space_name: "Reviewer", app: "claude" },
      { address: "dev-02/t-need", status: "blocked", space_name: "Builder", app: "codex" },
    ],
    terminals: [
      {
        address: "local/t-done",
        name: "reviewer",
        state: "live",
        status: "done",
        turn: 5,
        cwd: "/tmp/repo-a",
        labels: { "team.agent": "reviewer", "team.project": "alpha", "team.bead": "bd-10" },
      },
      {
        address: "dev-02/t-need",
        name: "builder",
        state: "live",
        status: "blocked",
        turn: 9,
        cwd: "/tmp/repo-b",
        labels: { "team.agent": "builder", "team.project": "beta", "team.bead": "bd-20" },
      },
      {
        address: "local/t-oc",
        name: "standalone-oc",
        state: "live",
        program: { key: "opencode", name: "OpenCode", agent: false },
      },
    ],
  });

  const state = makeBaseState({
    beads: [
      { id: "bd-10", title: "Review auth PR", status: "in_progress", labels: ["review"] },
      { id: "bd-20", title: "Fix cache race", status: "blocked", labels: ["needs-human"] },
    ],
    agentProfiles: [
      { slug: "reviewer", display_name: "Reviewer", harness: "claude", model: "sonnet", role: "Reviewer" },
      { slug: "builder", display_name: "Builder", harness: "codex", model: "gpt-5.3-codex", role: "Worker" },
    ],
  });

  // 51a. Sidebar navigation includes Overview right below Room and switches team.view
  const sbView = createView("sidebar", {}, state);
  const sbTree = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  const navBox = findById(sbTree, "team-sidebar-nav");
  assert.ok(navBox, "missing team-sidebar-nav");
  const navIds = navBox._children.map((c) => c._id);
  assert.equal(navIds[0], "team-nav-room");
  assert.equal(navIds[1], "team-nav-shells");
  assert.equal(navIds[2], "team-nav-overview");
  const ovNav = findById(sbTree, "team-nav-overview");
  assert.ok(collectText(ovNav).includes("2"), "expected live agent count badge on Overview nav");
  ovNav._handlers.click({}, env.createCx());
  assert.equal(env.sharedMap.get("team.view"), "overview");

  // 51b. First render schedules --cached first, then live incremental refresh
  const panelView = createView("panel", {}, state);
  const cliCalls = [];
  let resolveLive = null;
  panelView.client.runTeamCli = async (args) => {
    cliCalls.push(args);
    if (args.includes("--cached")) {
      return {
        ok: true,
        data: {
          items: [
            {
              address: "t-done",
              name: "reviewer",
              where: "local",
              machine: "local",
              harness: "claude",
              status: "done",
              cwd: "/tmp/repo-a",
              task: "Cached task summary",
              done: "Cached done summary",
              now: "Waiting for next instruction",
              mode: "heuristic",
              cached: true,
              updated_at: new Date().toISOString(),
            },
          ],
          count: 1,
          cached_only: true,
          llm_configured: false,
          llm_model: "",
        },
      };
    }
    if (args.includes("--force")) {
      return {
        ok: true,
        data: {
          items: [
            {
              address: "local/t-done",
              name: "reviewer",
              where: "local",
              machine: "local",
              harness: "claude",
              status: "done",
              cwd: "/tmp/repo-a",
              task: "Forced task summary",
              done: "Reviewed PR",
              now: "Idle",
              mode: "llm",
              model: "cerebras/qwen-3.8-27b",
              cached: false,
              updated_at: new Date().toISOString(),
            },
          ],
          count: 1,
          llm_configured: true,
          llm_model: "cerebras/qwen-3.8-27b",
        },
      };
    }
    return new Promise((resolve) => {
      resolveLive = resolve;
    });
  };

  const treeInitial = renderWithGuard(env, () =>
    overviewMod.renderOverview(panelView, env.createCx(), env.theme, state),
  );
  assert.ok(findById(treeInitial, "team-panel-overview"));
  // Wait microtasks until --cached has applied and live incremental call is pending
  for (let i = 0; i < 10 && !resolveLive; i += 1) {
    await Promise.resolve();
  }
  assert.ok(resolveLive, "expected live getFleetSummaries call to start after --cached");
  assert.deepEqual(cliCalls[0], ["summary", "--json", "--cached"]);
  assert.equal(panelView.overview.itemsByAddr["local/t-done"]?.task, "Cached task summary");
  assert.deepEqual(cliCalls[1], ["summary", "--json"]);

  // Resolve live incremental call with bare "t-done" alias for "local/t-done" + remote + standalone opencode agent
  resolveLive({
    ok: true,
    data: {
      items: [
        {
          address: "t-done",
          name: "reviewer",
          where: "local",
          machine: "local",
          harness: "claude",
          status: "done",
          cwd: "/tmp/repo-a",
          task: "Audit auth changes",
          done: "Checked token refresh",
          now: "Waiting on feedback",
          mode: "heuristic",
          cached: true,
          updated_at: new Date().toISOString(),
        },
        {
          address: "dev-02/t-need",
          name: "builder",
          where: "dev-02",
          machine: "dev-02",
          harness: "codex",
          status: "blocked",
          cwd: "/tmp/repo-b",
          task: "Fix cache race",
          done: "Added lock repro",
          now: "Needs confirmation on migration",
          mode: "heuristic",
          cached: false,
          updated_at: new Date().toISOString(),
        },
        {
          address: "local/t-oc",
          name: "standalone-oc",
          where: "local",
          machine: "local",
          harness: "opencode",
          status: "working",
          cwd: "/tmp/oc-proj",
          task: "Refactor API client",
          done: "Updated endpoints",
          now: "Running tests",
          mode: "heuristic",
          cached: false,
          updated_at: new Date().toISOString(),
        },
      ],
      count: 3,
      llm_configured: false,
      llm_model: "",
    },
  });
  await env.flushSpawns();

  const listOverviewCardIds = (tree) => {
    const scroll = findById(tree, "ov-summary-list-scroll");
    const ids = [];
    const walk = (node) => {
      if (!node || typeof node !== "object") return;
      if (
        typeof node._id === "string"
        && node._id.startsWith("ov-summary-card-")
        && !node._id.startsWith("ov-summary-card-err-")
      ) {
        ids.push(node._id);
      }
      for (const child of node._children || []) walk(child);
    };
    walk(scroll);
    return ids;
  };

  // Render after live load: default is Herdr native agents() order (t-done, t-need) followed by non-agents() fallback (t-oc)
  const treeLoaded = renderWithGuard(env, () =>
    overviewMod.renderOverview(panelView, env.createCx(), env.theme, state),
  );
  assert.deepEqual(
    listOverviewCardIds(treeLoaded),
    [
      "ov-summary-card-local/t-done",
      "ov-summary-card-dev-02/t-need",
      "ov-summary-card-local/t-oc",
    ],
  );
  // Toggling "Attention first" switches Overview to urgency order (blocked > working > done), then toggling back restores native order
  const ovAttnToggle = findById(treeLoaded, "ov-sort-attention-toggle");
  assert.ok(ovAttnToggle?._handlers?.click, "expected ov-sort-attention-toggle");
  ovAttnToggle._handlers.click({}, env.createCx());
  assert.equal(env.sharedMap.get("team.attentionFirst"), true);
  const treeAttn = renderWithGuard(env, () =>
    overviewMod.renderOverview(panelView, env.createCx(), env.theme, state),
  );
  assert.deepEqual(
    listOverviewCardIds(treeAttn),
    [
      "ov-summary-card-dev-02/t-need",
      "ov-summary-card-local/t-oc",
      "ov-summary-card-local/t-done",
    ],
  );
  findById(treeAttn, "ov-sort-attention-toggle")._handlers.click({}, env.createCx());
  assert.equal(env.sharedMap.get("team.attentionFirst"), false);
  assert.equal(findById(treeLoaded, "ov-summary-card-t-done"), null, "bare alias must merge onto local/t-done without duplicate card");
  const doneText = collectText(findById(treeLoaded, "ov-summary-card-local/t-done")).join(" ");
  assert.ok(doneText.includes("Audit auth changes") && doneText.includes("Checked token refresh") && doneText.includes("Waiting on feedback"));
  const needText = collectText(findById(treeLoaded, "ov-summary-card-dev-02/t-need")).join(" ");
  assert.ok(needText.includes("Task:") && needText.includes("Fix cache race"));
  assert.ok(needText.includes("Done:") && needText.includes("Added lock repro"));
  assert.ok(needText.includes("Now:") && needText.includes("Needs confirmation on migration"));

  // Unconfigured banner -> Open Config switches view to config
  const unconfBanner = findById(treeLoaded, "ov-summary-unconfigured-banner");
  assert.ok(unconfBanner, "expected heuristic info banner when llm_configured is false");
  const openCfgBtn = findById(treeLoaded, "ov-summary-open-config");
  assert.ok(openCfgBtn?._handlers?.click);
  openCfgBtn._handlers.click({}, env.createCx());
  assert.equal(env.sharedMap.get("team.view"), "config");
  env.sharedMap.set("team.view", "overview");

  // Open Room routes through focusAgentInRoom (layout.select before agent.focus), Peek calls terminal.peek
  env.runCalls.length = 0;
  findById(treeLoaded, "ov-summary-open-dev-02/t-need")._handlers.click({}, env.createCx());
  assert.equal(env.runCalls[0].cmd, "layout.select");
  assert.equal(env.runCalls[1].cmd, "agent.focus");
  assert.deepEqual(env.runCalls[1].args, { terminal: "dev-02/t-need" });
  findById(treeLoaded, "ov-summary-peek-local/t-oc")._handlers.click({}, env.createCx());
  assert.equal(env.runCalls[2].cmd, "terminal.peek");
  assert.deepEqual(env.runCalls[2].args, { terminal: "local/t-oc" });

  // Filters: status, machine, project dropdown (non-zero Popup scroll height), and search
  findById(treeLoaded, "ov-filter-working")._handlers.click({}, env.createCx());
  const treeWorking = renderWithGuard(env, () =>
    overviewMod.renderOverview(panelView, env.createCx(), env.theme, state),
  );
  assert.deepEqual(
    listOverviewCardIds(treeWorking),
    ["ov-summary-card-local/t-oc"],
  );
  findById(treeWorking, "ov-filter-all")._handlers.click({}, env.createCx());

  findById(treeWorking, "ov-mach-dev-02")._handlers.click({}, env.createCx());
  const treeMach = renderWithGuard(env, () =>
    overviewMod.renderOverview(panelView, env.createCx(), env.theme, state),
  );
  assert.deepEqual(
    listOverviewCardIds(treeMach),
    ["ov-summary-card-dev-02/t-need"],
  );
  findById(treeMach, "ov-mach-all")._handlers.click({}, env.createCx());

  // Project dropdown Popup opens with explicit non-zero scroll height and filters by project
  findById(treeLoaded, "ov-summary-project-dropdown")._handlers.click({}, env.createCx());
  const treeProjOpen = renderWithGuard(env, () =>
    overviewMod.renderOverview(panelView, env.createCx(), env.theme, state),
  );
  const projScroll = findById(treeProjOpen, "ov-summary-project-dropdown-scroll");
  assert.ok(projScroll, "expected Popup scroll container");
  const projHeight = projScroll._calls.find(([m]) => m === "h")?.[1]?.[0];
  assert.ok(typeof projHeight === "number" && projHeight > 0, "Popup scroll height must be > 0");
  findById(treeProjOpen, "ov-summary-project-dropdown-item-alpha")._handlers.click({}, env.createCx());
  const treeProjFiltered = renderWithGuard(env, () =>
    overviewMod.renderOverview(panelView, env.createCx(), env.theme, state),
  );
  assert.deepEqual(
    listOverviewCardIds(treeProjFiltered),
    ["ov-summary-card-local/t-done"],
  );
  env.sharedMap.set("team.project", "all");

  // Search matches task/done/now text
  panelView.overview.searchInput.set_value("endpoints");
  panelView.overview.searchInput._emit("change", {}, env.createCx());
  const treeSearched = renderWithGuard(env, () =>
    overviewMod.renderOverview(panelView, env.createCx(), env.theme, state),
  );
  assert.deepEqual(
    listOverviewCardIds(treeSearched),
    ["ov-summary-card-local/t-oc"],
  );
  panelView.overview.searchInput.set_value("");
  panelView.overview.searchInput._emit("change", {}, env.createCx());

  // reqSeq stale-response guard: stale slower call must NOT overwrite newer Force response
  let resolveStale = null;
  let resolveNewForce = null;
  panelView.client.runTeamCli = async (args) => {
    cliCalls.push(args);
    if (args.includes("--force")) {
      return new Promise((r) => { resolveNewForce = r; });
    }
    return new Promise((r) => { resolveStale = r; });
  };
  findById(treeLoaded, "ov-summary-refresh")._handlers.click({}, env.createCx());
  findById(treeLoaded, "ov-summary-force")._handlers.click({}, env.createCx());
  for (let i = 0; i < 10 && (!resolveStale || !resolveNewForce); i += 1) {
    await Promise.resolve();
  }
  assert.ok(resolveStale && resolveNewForce, "expected both refresh and force calls to start");
  assert.deepEqual(cliCalls[cliCalls.length - 1], ["summary", "--json", "--force"]);

  resolveNewForce({
    ok: true,
    data: {
      items: [
        {
          address: "local/t-done",
          name: "reviewer",
          where: "local",
          machine: "local",
          harness: "claude",
          status: "done",
          task: "Fresh LLM task",
          done: "Fresh LLM done",
          now: "Fresh LLM now",
          mode: "llm",
          model: "cerebras/qwen-3.8-27b",
          cached: false,
          updated_at: new Date().toISOString(),
        },
      ],
      count: 1,
      llm_configured: true,
      llm_model: "cerebras/qwen-3.8-27b",
    },
  });
  await Promise.resolve();
  await Promise.resolve();
  resolveStale({
    ok: true,
    data: {
      items: [{ address: "local/t-done", task: "STALE TASK OVERWRITE" }],
      count: 1,
      llm_configured: false,
    },
  });
  await env.flushSpawns();
  assert.equal(panelView.overview.itemsByAddr["local/t-done"]?.task, "Fresh LLM task");
  assert.equal(panelView.overview.meta.llm_configured, true);

  // maybeAutoRefreshOverview respects 20s cooldown
  panelView.client.runTeamCli = async (args) => {
    cliCalls.push(args);
    return { ok: true, data: { items: [], count: 0 } };
  };
  const callsBeforeCooldown = cliCalls.length;
  panelView.overview.lastRefreshMs = Date.now();
  overviewMod.maybeAutoRefreshOverview(panelView, env.createCx());
  assert.equal(cliCalls.length, callsBeforeCooldown);
  panelView.overview.lastRefreshMs = Date.now() - 25000;
  overviewMod.maybeAutoRefreshOverview(panelView, env.createCx());
  await env.flushSpawns();
  assert.equal(cliCalls.length, callsBeforeCooldown + 1);
});
