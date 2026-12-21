import "./_herdr_loader.mjs";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import assert from "node:assert/strict";

import {
  REPO_ROOT,
  resetHerdrTestEnv,
  roomMod,
  overviewMod,
  mainMod,
  TeamMod,
  tomlMod,
  findById,
  collectText,
  lastTooltip,
  assertNonEchoTooltips,
  makeBaseIdentityCtx,
  makeBaseState,
  createView,
  renderWithGuard,
} from "./_mod_test_helpers.mjs";

const timeMod = await import("../herdr/mods/team/views/helpers/time.js");
const ovStateMod = await import("../herdr/mods/team/views/overview/state.js");

function findAllByPrefix(node, prefix, out = []) {
  if (!node || typeof node !== "object") return out;
  if (typeof node._id === "string" && node._id.startsWith(prefix)) out.push(node);
  for (const child of node._children || []) findAllByPrefix(child, prefix, out);
  return out;
}

function hasTextViewChild(node) {
  if (!node || typeof node !== "object") return false;
  if (node.tag === "TextView") return true;
  return (node._children || []).some((c) => hasTextViewChild(c));
}

test("55. 3-tab Room Drawer [Bead | Overview | Agent], full-height Overview+Journal, single header Refresh, and shared store", async () => {
  const layoutJson = JSON.parse(fs.readFileSync(path.join(REPO_ROOT, "herdr", "layouts", "team.json"), "utf8"));
  const findLayoutNode = (node, id) => {
    if (!node || typeof node !== "object") return null;
    if (node.id === id) return node;
    for (const c of node.children || []) {
      const found = findLayoutNode(c, id);
      if (found) return found;
    }
    return null;
  };
  const drawerLayout = findLayoutNode(layoutJson, "room-drawer");
  assert.ok(drawerLayout && drawerLayout.min >= 280, "room-drawer min width must be >= 280");

  const idCtx = makeBaseIdentityCtx("dev-02");
  const ownCore = idCtx.ownMachine;
  const remoteCore = "core:B-remote";

  const env = resetHerdrTestEnv({
    machines: [{ name: "dev-02", layout: "ready" }],
    agents: [
      { address: "local/t-linked", status: "working", space_name: "Coder" },
      { address: "dev-02/t-lead", status: "idle", space_name: "Floor Lead" },
      { address: "local/t-plain", status: "idle", space_name: "Plain Pi" },
    ],
    terminals: [
      {
        address: "local/t-linked",
        name: "coder",
        state: "live",
        status: "working",
        turn: 4,
        cwd: "/tmp/repo-a",
        labels: { "team.agent": "coder", "team.project": "alpha", "team.bead": "bd-1" },
      },
      {
        address: "dev-02/t-lead",
        name: "lead",
        state: "live",
        status: "idle",
        turn: 2,
        cwd: "/tmp/repo-b",
        labels: { "team.agent": "lead", "team.lead": "1", "team.project": "alpha" },
      },
      {
        address: "local/t-plain",
        name: "pi",
        state: "live",
        status: "idle",
        program: { key: "pi", name: "pi", agent: true },
        labels: {},
      },
    ],
    focused: { address: "local/t-linked", terminal: "local/t-linked" },
  });

  const origFetch = globalThis.fetch;
  globalThis.fetch = async () => ({
    ok: true,
    status: 200,
    async text() {
      return "{}";
    },
  });
  try {
    mainMod._resetClientForTests();
    const state = makeBaseState({
      identityContext: idCtx,
      identityStatus: "ready",
      hasSynced: true,
      beads: [{ id: "bd-1", title: "Add feature", status: "in_progress", labels: [] }],
      agentProfiles: [
        { slug: "coder", display_name: "Coder", harness: "claude", model: "sonnet", role: "Worker" },
        { slug: "lead", display_name: "Floor Lead", harness: "claude", model: "opus", role: "Lead" },
      ],
      config: {
        ...tomlMod.defaultConfig(),
        summary: { ...tomlMod.defaultConfig().summary, api_url: "https://llm.example.test/v1/chat/completions" },
      },
    });

    // (a) Overview tab starts passive (zero CLI calls), Agent tab has NO duplicate summary card
    env.sharedMap.set("team.drawerTab", "agent");
    const drawerView = createView("room-drawer", {}, state);
    const cliCalls = [];
    drawerView.client.runTeamCli = async (args) => {
      cliCalls.push(args);
      return { ok: true, data: { items: [], count: 0, llm_configured: true } };
    };

    const agentTabTree = renderWithGuard(env, () =>
      roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
    );
    await env.flushSpawns();
    assert.equal(findById(agentTabTree, "room-drawer-agent-summary"), null, "Agent tab must not embed summary card");
    assert.equal(findById(agentTabTree, "room-drawer-refresh-agent"), null, "Agent tab must not have summary refresh icon");
    assert.ok(findById(agentTabTree, "room-drawer-tab-bead"));
    assert.ok(findById(agentTabTree, "room-drawer-tab-overview"));
    assert.ok(findById(agentTabTree, "room-drawer-tab-agent"));

    // Switching to Overview tab renders SUMMARY + SESSION JOURNAL with zero render set_value()
    env.sharedMap.set("team.drawerTab", "overview");
    const initialOvTree = renderWithGuard(env, () =>
      roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
    );
    await env.flushSpawns();
    assert.equal(cliCalls.filter((a) => a[0] === "summary").length, 0);
    assert.ok(findById(initialOvTree, "room-drawer-overview-pane"));
    assert.ok(findById(initialOvTree, "room-drawer-agent-summary"));
    assert.equal(findById(initialOvTree, "room-drawer-summary-refresh"), null, "no duplicate inline Refresh button");
    assert.ok(findById(initialOvTree, "room-drawer-summary-force"));
    assert.ok(findById(initialOvTree, "room-drawer-refresh-overview"));
    assert.equal(collectText(findById(initialOvTree, "room-drawer-summary-mode")).join(""), "Pending");
    assert.match(
      collectText(findById(initialOvTree, "room-drawer-journal-empty")).join(" "),
      /Watching session -- brief milestones appear here after completed turns\./,
    );
    assert.equal(collectText(findById(initialOvTree, "room-drawer-journal-status")).join(""), "auto");
    assertNonEchoTooltips(initialOvTree, "room-drawer-overview-initial");

    // (b) Overview refresh populates Summary + Journal in shared store
    const nowMs = Date.now();
    const isoAgo = (sec) => new Date(nowMs - sec * 1000).toISOString();
    const panelView = createView("panel", {}, state);
    panelView.client.runTeamCli = async (args) => {
      cliCalls.push(args);
      if (args.includes("--cached")) {
        return { ok: true, data: { items: [], count: 0, cached_only: true, llm_configured: false } };
      }
      return {
        ok: true,
        data: {
          items: [
            {
              address: `${ownCore}/t-linked`,
              name: "coder",
              where: "local",
              machine: ownCore,
              harness: "claude",
              status: "working",
              task: "Build drawer summary",
              done: "Wired shared store",
              now: "Writing unit tests",
              mode: "llm",
              cached: true,
              updated_at: isoAgo(15),
              journal: [
                { ts: isoAgo(600), text: "Oldest step **should stay literal** `code`." },
                { ts: isoAgo(120), text: "Newest step verified tests." },
              ],
              journal_updated_at: isoAgo(15),
            },
            {
              address: `${remoteCore}/t-lead`,
              name: "lead",
              where: "dev-02",
              machine: remoteCore,
              harness: "claude",
              status: "idle",
              task: "Coordinate team sprint",
              done: "Assigned bd-1",
              now: "Waiting for PR review",
              mode: "llm",
              cached: false,
              updated_at: isoAgo(30),
              journal: [],
            },
          ],
          count: 2,
          llm_configured: true,
          llm_model: "inception/mercury-3",
          background_journal: true,
        },
      };
    };

    renderWithGuard(env, () => overviewMod.renderOverview(panelView, env.createCx(), env.theme, state));
    await env.flushSpawns();

    const ovDrawerTree = renderWithGuard(env, () =>
      roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
    );
    const sumText = collectText(findById(ovDrawerTree, "room-drawer-agent-summary")).join(" ");
    assert.ok(sumText.includes("Build drawer summary"));
    assert.ok(sumText.includes("Writing unit tests"));
    assert.equal(sumText.includes("Wired shared store"), false, "Done: must be omitted when journal.length > 0");
    assert.equal(collectText(findById(ovDrawerTree, "room-drawer-summary-mode")).join(""), "LLM");
    assert.equal(collectText(findById(ovDrawerTree, "room-drawer-summary-cached")).join(""), "Cached");

    // Journal renders newest-first, plain div() only (no TextView), HH:MM timestamp + full timestamp tooltip
    const row0 = findById(ovDrawerTree, "room-drawer-journal-row-0");
    const row1 = findById(ovDrawerTree, "room-drawer-journal-row-1");
    assert.ok(row0 && row1);
    assert.equal(hasTextViewChild(row0), false, "journal rows must never use Markdown TextView");
    assert.ok(collectText(row0).join(" ").includes("Newest step verified tests."));
    assert.ok(collectText(row1).join(" ").includes("Oldest step **should stay literal** `code`."));
    assert.match(lastTooltip(row0), /\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}/);

    // Lead with journal.length === 0 keeps Task:, Done:, and Now: visible in Overview tab
    env.focused = { address: "dev-02/t-lead", terminal: "dev-02/t-lead" };
    const leadOvTree = renderWithGuard(env, () =>
      roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
    );
    const leadSumText = collectText(findById(leadOvTree, "room-drawer-agent-summary")).join(" ");
    assert.ok(leadSumText.includes("Coordinate team sprint"));
    assert.ok(leadSumText.includes("Assigned bd-1"), "Done: must render when journal.length === 0");
    assert.ok(leadSumText.includes("Waiting for PR review"));

    // Empty Bead tab (Lead) shows 1-click "Open Overview & Journal" button instead of embedded summary card
    env.sharedMap.set("team.drawerTab", "bead");
    const leadBeadEmptyTree = renderWithGuard(env, () =>
      roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
    );
    assert.ok(findById(leadBeadEmptyTree, "room-drawer-empty"));
    assert.equal(findById(leadBeadEmptyTree, "room-drawer-agent-summary"), null);
    const openOvBtn = findById(leadBeadEmptyTree, "room-drawer-open-overview-btn");
    assert.ok(openOvBtn, "expected Open Overview & Journal button on empty Bead tab");
    openOvBtn._handlers.click({}, env.createCx());
    assert.equal(env.sharedMap.get("team.drawerTab"), "overview");

    // (c) Header Refresh on Overview tab calls --terminal <addr> and Force calls --terminal <addr> --force
    env.focused = { address: "local/t-linked", terminal: "local/t-linked" };
    env.sharedMap.set("team.drawerTab", "overview");
    const callsBefore = cliCalls.length;

    let resolveForce = null;
    drawerView.client.runTeamCli = async (args) => {
      cliCalls.push(args);
      if (args.includes("--force")) {
        return new Promise((r) => { resolveForce = r; });
      }
      return {
        ok: true,
        data: {
          items: [
            {
              address: `${ownCore}/t-linked`,
              name: "coder",
              where: "local",
              machine: ownCore,
              harness: "claude",
              status: "working",
              task: "Build drawer summary (refreshed)",
              done: "Wired shared store + tests",
              now: "Running pytest",
              mode: "llm",
              cached: false,
              updated_at: isoAgo(2),
              journal: [
                { ts: isoAgo(600), text: "Oldest step **should stay literal** `code`." },
                { ts: isoAgo(120), text: "Newest step verified tests." },
                { ts: isoAgo(2), text: "Refreshed single-agent milestone." },
              ],
              journal_updated_at: isoAgo(2),
            },
          ],
          count: 1,
          llm_configured: true,
          llm_model: "inception/mercury-3",
        },
      };
    };

    const treeForRefresh = renderWithGuard(env, () =>
      roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
    );
    findById(treeForRefresh, "room-drawer-refresh-overview")._handlers.click({}, env.createCx());
    await env.flushSpawns();
    assert.equal(cliCalls.length, callsBefore + 1);
    assert.deepEqual(cliCalls[cliCalls.length - 1], ["summary", "--json", "--terminal", "local/t-linked"]);

    const treeAfterRefresh = renderWithGuard(env, () =>
      roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
    );
    assert.ok(collectText(findById(treeAfterRefresh, "room-drawer-agent-summary")).join(" ").includes("Build drawer summary (refreshed)"));
    assert.equal(collectText(findById(treeAfterRefresh, "room-drawer-journal-title")).join(""), "SESSION JOURNAL (3)");

    // Inline Force button
    findById(treeAfterRefresh, "room-drawer-summary-force")._handlers.click({}, env.createCx());
    for (let i = 0; i < 10 && !resolveForce; i += 1) await Promise.resolve();
    assert.ok(resolveForce);
    assert.deepEqual(cliCalls[cliCalls.length - 1], ["summary", "--json", "--terminal", "local/t-linked", "--force"]);
    const busyTree = renderWithGuard(env, () =>
      roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
    );
    assert.ok(collectText(findById(busyTree, "room-drawer-summary-force")).join(" ").includes("Forcing..."));
    assert.ok(collectText(findById(busyTree, "room-drawer-journal-status")).join(" ").includes("Checking..."));

    resolveForce({
      ok: true,
      data: {
        items: [
          {
            address: `${ownCore}/t-linked`,
            name: "coder",
            where: "local",
            machine: ownCore,
            harness: "claude",
            status: "done",
            task: "Forced task update",
            done: "All checks green",
            now: "Ready for review",
            mode: "llm",
            cached: false,
            updated_at: isoAgo(1),
            journal: [
              { ts: isoAgo(600), text: "Step 1" },
              { ts: isoAgo(1), text: "Forced milestone." },
            ],
            journal_updated_at: isoAgo(1),
          },
        ],
        count: 1,
        llm_configured: true,
        llm_model: "inception/mercury-3",
      },
    });
    await env.flushSpawns();
    const treeAfterForce = renderWithGuard(env, () =>
      roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
    );
    assert.ok(collectText(findById(treeAfterForce, "room-drawer-agent-summary")).join(" ").includes("Forced task update"));

    // (d) Transient error + throttled preserve existing journal entries underneath with Retry CTA
    drawerView.client.runTeamCli = async (args) => {
      cliCalls.push(args);
      return { ok: false, error: "remote host dev-02 timed out" };
    };
    findById(treeAfterForce, "room-drawer-refresh-overview")._handlers.click({}, env.createCx());
    await env.flushSpawns();
    const errorTree = renderWithGuard(env, () =>
      roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
    );
    const errEl = findById(errorTree, "room-drawer-journal-error");
    assert.ok(errEl, "expected inline error strip on failure");
    assert.ok(collectText(errEl).join(" ").includes("remote host dev-02 timed out"));
    assert.ok(findById(errorTree, "room-drawer-journal-retry"), "expected Retry button");
    assert.ok(
      collectText(findById(errorTree, "room-drawer-journal-list")).join(" ").includes("Forced milestone."),
      "existing journal entries must remain visible underneath error strip",
    );

    mainMod._resetClientForTests();
    assert.deepEqual(drawerView.client._overviewSummaries.rawItems, []);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("56. Session Journal: formatClockHM, Show older (6->20), 2-click Clear, unlinked terminal switch reset, and unconfigured/manual states", async () => {
  // formatClockHM local HH:MM vs prior-day Mon D
  const baseNow = new Date(2026, 11, 9, 15, 30, 0).getTime();
  const sameDayIso = new Date(2026, 11, 9, 9, 5, 0).toISOString();
  const priorDayIso = new Date(2026, 11, 8, 22, 15, 0).toISOString();
  assert.equal(timeMod.formatClockHM(sameDayIso, baseNow), "09:05");
  assert.equal(timeMod.formatClockHM(priorDayIso, baseNow), "Dec 8");

  const env = resetHerdrTestEnv({
    agents: [
      { address: "local/t-u1", status: "idle", space_name: "Pi One" },
      { address: "local/t-u2", status: "idle", space_name: "Pi Two" },
    ],
    terminals: [
      { address: "local/t-u1", name: "pi-1", state: "live", status: "idle", program: { key: "pi", name: "pi", agent: true }, labels: {} },
      { address: "local/t-u2", name: "pi-2", state: "live", status: "idle", program: { key: "pi", name: "pi", agent: true }, labels: {} },
    ],
    focused: { address: "local/t-u1", terminal: "local/t-u1" },
  });
  mainMod._resetClientForTests();

  const state = makeBaseState({
    hasSynced: true,
    config: {
      ...tomlMod.defaultConfig(),
      summary: { ...tomlMod.defaultConfig().summary, api_url: "https://llm.example.test/v1/chat/completions", background_journal: true },
    },
  });
  env.sharedMap.set("team.drawerTab", "overview");
  const drawerView = createView("room-drawer", {}, state);

  const nowMs = Date.now();
  const entries10 = Array.from({ length: 10 }, (_, idx) => ({
    ts: new Date(nowMs - (10 - idx) * 60000).toISOString(),
    text: `Milestone #${idx + 1}`,
  }));
  const item1 = {
    address: "local/t-u1",
    name: "pi-1",
    status: "idle",
    task: "Task 1",
    done: "Done 1",
    now: "Now 1",
    mode: "llm",
    cached: false,
    updated_at: new Date(nowMs - 5000).toISOString(),
    journal: entries10,
    journal_updated_at: new Date(nowMs - 5000).toISOString(),
  };
  const item2 = {
    address: "local/t-u2",
    name: "pi-2",
    status: "idle",
    task: "Task 2",
    done: "Done 2",
    now: "Now 2",
    mode: "llm",
    cached: false,
    updated_at: new Date(nowMs - 5000).toISOString(),
    journal: [{ ts: new Date(nowMs - 2000).toISOString(), text: "Second terminal step" }],
    journal_updated_at: new Date(nowMs - 2000).toISOString(),
  };
  drawerView.client._overviewSummaries = {
    ...drawerView.client._overviewSummaries,
    loadedOnce: true,
    rawItems: [item1, item2],
    itemsByAddr: { "local/t-u1": item1, "local/t-u2": item2 },
    meta: { llm_configured: true, llm_model: "m", error: "", llm_error: "", background_journal: true, throttled: false, hasMeta: true },
  };

  // Shows 6 entries newest-first (Milestone #10 down to #5) + Show older (4)
  const tree6 = renderWithGuard(env, () =>
    roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
  );
  assert.equal(findAllByPrefix(tree6, "room-drawer-journal-row-").length, 6);
  assert.ok(collectText(findById(tree6, "room-drawer-journal-row-0")).join(" ").includes("Milestone #10"));
  const toggleBtn = findById(tree6, "room-drawer-journal-toggle-older");
  assert.equal(collectText(toggleBtn).join(""), "Show older (4)");
  toggleBtn._handlers.click({}, env.createCx());

  const tree10 = renderWithGuard(env, () =>
    roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
  );
  assert.equal(findAllByPrefix(tree10, "room-drawer-journal-row-").length, 10);
  assert.equal(collectText(findById(tree10, "room-drawer-journal-toggle-older")).join(""), "Show fewer");

  // Arm Clear on t-u1, then switch to unlinked t-u2 -> resets confirm & Show older cleanly
  const clearBtn1 = findById(tree10, "room-drawer-journal-clear");
  assert.equal(collectText(clearBtn1).join(""), "Clear");
  clearBtn1._handlers.click({}, env.createCx());
  const armedTree = renderWithGuard(env, () =>
    roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
  );
  assert.equal(collectText(findById(armedTree, "room-drawer-journal-clear")).join(""), "Confirm?");

  env.focused = { address: "local/t-u2", terminal: "local/t-u2" };
  const u2Tree = renderWithGuard(env, () =>
    roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
  );
  assert.equal(drawerView.journalShowOlder, false);
  assert.equal(drawerView.journalConfirmClearAddr, "");
  assert.equal(collectText(findById(u2Tree, "room-drawer-journal-clear")).join(""), "Clear");

  // 2-click Clear on t-u2 calls team summary --terminal local/t-u2 --clear-journal --json
  const cliCalls = [];
  drawerView.client.runTeamCli = async (args) => {
    cliCalls.push(args);
    return {
      ok: true,
      data: {
        items: [{ ...item2, journal: [], journal_updated_at: null }],
        count: 1,
        llm_configured: true,
      },
    };
  };
  findById(u2Tree, "room-drawer-journal-clear")._handlers.click({}, env.createCx());
  const armedU2 = renderWithGuard(env, () =>
    roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
  );
  assert.equal(collectText(findById(armedU2, "room-drawer-journal-clear")).join(""), "Confirm?");
  findById(armedU2, "room-drawer-journal-clear")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(cliCalls[0], ["summary", "--json", "--terminal", "local/t-u2", "--clear-journal"]);
  const clearedU2 = renderWithGuard(env, () =>
    roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
  );
  assert.equal(collectText(findById(clearedU2, "room-drawer-journal-title")).join(""), "SESSION JOURNAL (0)");

  // Auto-disabled (background_journal === false, 0 entries) -> manual status + off hint
  const manualState = makeBaseState({
    hasSynced: true,
    config: {
      ...tomlMod.defaultConfig(),
      summary: { ...tomlMod.defaultConfig().summary, api_url: "https://llm.example.test/v1/chat/completions", background_journal: false },
    },
  });
  drawerView.client._overviewSummaries.meta.background_journal = false;
  const manualTree = renderWithGuard(env, () =>
    roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, manualState),
  );
  assert.equal(collectText(findById(manualTree, "room-drawer-journal-status")).join(""), "manual");
  assert.match(
    collectText(findById(manualTree, "room-drawer-journal-empty")).join(" "),
    /Auto-journaling is off\. Click Refresh to record progress or enable in Config\./,
  );

  // LLM unconfigured -> "Session journal requires a summary LLM." + Configure LLM CTA switching to config
  mainMod._resetClientForTests();
  const unconfState = makeBaseState({ hasSynced: true });
  const unconfView = createView("room-drawer", {}, unconfState);
  const unconfTree = renderWithGuard(env, () =>
    roomMod.renderRoomDrawer(unconfView, env.createCx(), env.theme, unconfState),
  );
  assert.match(
    collectText(findById(unconfTree, "room-drawer-journal-unconfigured")).join(" "),
    /Session journal requires a summary LLM\./,
  );
  const cfgCta = findById(unconfTree, "room-drawer-journal-configure");
  assert.ok(cfgCta);
  cfgCta._handlers.click({}, env.createCx());
  assert.equal(env.sharedMap.get("team.view"), "config");
});

test("57. Sidebar 60s background timer (gated on background_journal + api_url, single-flight, checking guard) and Overview Journal N chip", async () => {
  const env = resetHerdrTestEnv({
    agents: [{ address: "local/t-bg", status: "working", space_name: "Worker" }],
    terminals: [{ address: "local/t-bg", name: "worker", state: "live", status: "working", cwd: "/tmp/repo" }],
    focused: { address: "local/t-bg", terminal: "local/t-bg" },
  });
  mainMod._resetClientForTests();
  env.sharedMap.set("team.view", "room");

  // 1) Disabled when background_journal === false or api_url === ""
  const offState = makeBaseState({
    hasSynced: true,
    config: {
      ...tomlMod.defaultConfig(),
      summary: { ...tomlMod.defaultConfig().summary, api_url: "https://llm.example.test/v1/chat/completions", background_journal: false },
    },
  });
  const sbView = createView("sidebar", {}, offState);
  const cliCalls = [];
  sbView.client.runTeamCli = async (args) => {
    cliCalls.push(args);
    return { ok: true, data: { items: [], count: 0, llm_configured: true } };
  };
  assert.equal(sbView.maybeBackgroundSummaryTick(env.createCx()), false);
  assert.equal(cliCalls.length, 0);

  sbView.client.config.summary.background_journal = true;
  sbView.client.config.summary.api_url = "";
  assert.equal(sbView.maybeBackgroundSummaryTick(env.createCx()), false);
  assert.equal(cliCalls.length, 0);

  // 2) checking() guard prevents background tick
  sbView.client.config.summary.api_url = "https://llm.example.test/v1/chat/completions";
  env.checking = true;
  assert.equal(sbView.maybeBackgroundSummaryTick(env.createCx()), false);
  env.checking = false;

  // 3) Enabled in Room -> calls team summary --json --background and honors 60s cooldown + single-flight lock
  let resolveBg = null;
  sbView.client.runTeamCli = async (args) => {
    cliCalls.push(args);
    return new Promise((r) => { resolveBg = r; });
  };
  assert.equal(sbView.maybeBackgroundSummaryTick(env.createCx()), true);
  for (let i = 0; i < 10 && !resolveBg; i += 1) await Promise.resolve();
  assert.equal(cliCalls.length, 1);
  assert.deepEqual(cliCalls[0], ["summary", "--json", "--background"]);

  // Single-flight guard blocks concurrent Overview or second sidebar tick while loading === true
  const panelView = createView("panel", {}, sbView.client.state, { clientInstance: sbView.client });
  overviewMod.maybeAutoRefreshOverview(panelView, env.createCx());
  sbView.maybeBackgroundSummaryTick(env.createCx());
  assert.equal(cliCalls.length, 1, "single-flight loading guard must block concurrent summary calls");

  const tsNow = new Date().toISOString();
  resolveBg({
    ok: true,
    data: {
      items: [
        {
          address: "local/t-bg",
          name: "worker",
          status: "working",
          task: "Implement journal",
          done: "Added UI",
          now: "Running tests",
          mode: "llm",
          cached: false,
          updated_at: tsNow,
          journal: [
            { ts: tsNow, text: "First milestone" },
            { ts: tsNow, text: "Second milestone" },
          ],
          journal_updated_at: tsNow,
        },
      ],
      count: 1,
      llm_configured: true,
      background_journal: true,
    },
  });
  await env.flushSpawns();

  // Immediately after completion, 60s cooldown in Room prevents re-firing; at 61s ago it fires
  sbView.maybeBackgroundSummaryTick(env.createCx());
  assert.equal(cliCalls.length, 1);
  sbView.client._overviewSummaries.lastRefreshMs = Date.now() - 61000;
  sbView.client.runTeamCli = async (args) => {
    cliCalls.push(args);
    return { ok: true, data: { items: [], count: 0, llm_configured: true } };
  };
  sbView.maybeBackgroundSummaryTick(env.createCx());
  await env.flushSpawns();
  assert.equal(cliCalls.length, 2);
  assert.deepEqual(cliCalls[1], ["summary", "--json", "--background"]);

  // 4) Overview Cards & Rows show Journal N chip with 3-line newest-first tooltip and jump to Drawer Overview tab
  sbView.client._overviewSummaries.itemsByAddr["local/t-bg"] = {
    address: "local/t-bg",
    name: "worker",
    status: "working",
    task: "Implement journal",
    done: "Added UI",
    now: "Running tests",
    mode: "llm",
    cached: false,
    updated_at: tsNow,
    journal: [
      { ts: tsNow, text: "Step A" },
      { ts: tsNow, text: "Step B" },
      { ts: tsNow, text: "Step C" },
      { ts: tsNow, text: "Step D" },
    ],
  };
  sbView.client._overviewSummaries.rawItems = [sbView.client._overviewSummaries.itemsByAddr["local/t-bg"]];
  panelView.overview.loadedOnce = true;

  for (const mode of ["cards", "rows"]) {
    panelView.overview.viewMode = mode;
    const ovTree = renderWithGuard(env, () =>
      overviewMod.renderOverview(panelView, env.createCx(), env.theme, sbView.client.snapshot()),
    );
    const jChip = findById(ovTree, "ov-summary-journal-local/t-bg");
    assert.ok(jChip, `expected Journal chip in ${mode} mode`);
    assert.equal(collectText(jChip).join(""), "Journal 4");
    const tip = String(lastTooltip(jChip) || "");
    assert.ok(tip.includes("Step D") && tip.includes("Step C") && tip.includes("Step B"));
    assert.equal(tip.includes("Step A"), false, "tooltip must preview latest 3 entries only");

    env.sharedMap.set("team.drawerTab", "bead");
    env.sharedMap.set("team.view", "overview");
    let stopped = false;
    const chipCx = {
      ...env.createCx(),
      stop_propagation() {
        stopped = true;
      },
    };
    jChip._handlers.click({}, chipCx);
    assert.equal(stopped, true, "Journal chip click must call stop_propagation");
    assert.equal(env.sharedMap.get("team.drawerTab"), "overview");
    assert.equal(env.sharedMap.get("team.view"), "room");
  }
});

test("58. Quality fix races: Clear+Refresh decoupling & epoch guards, late fleet refresh, and visible Overview vs hidden sidebar timers", async () => {
  let stopped = false;
  const pendingRejects = [];
  const env = resetHerdrTestEnv({
    agents: [
      { address: "local/t-r1", status: "working", space_name: "Worker 1" },
      { address: "local/t-r2", status: "idle", space_name: "Worker 2" },
    ],
    terminals: [
      { address: "local/t-r1", name: "w1", state: "live", status: "working", cwd: "/tmp/r1" },
      { address: "local/t-r2", name: "w2", state: "live", status: "idle", cwd: "/tmp/r2" },
    ],
    focused: { address: "local/t-r1", terminal: "local/t-r1" },
    nextCommandImpl: () => {
      if (stopped) return Promise.reject(new Error("stop"));
      return new Promise((_res, rej) => {
        pendingRejects.push(rej);
      });
    },
  });
  const stopCommands = () => {
    stopped = true;
    while (pendingRejects.length > 0) pendingRejects.shift()(new Error("stop"));
  };

  try {
    mainMod._resetClientForTests();
    const state = makeBaseState({
      hasSynced: true,
      config: {
        ...tomlMod.defaultConfig(),
        summary: {
          ...tomlMod.defaultConfig().summary,
          api_url: "https://llm.example.test/v1/chat/completions",
          background_journal: true,
        },
      },
    });
    const tsOld = new Date(Date.now() - 60000).toISOString();
    const tsNew = new Date().toISOString();

    const drawerView = createView("room-drawer", {}, state);
    const store = ovStateMod.ensureOverviewStore(drawerView.client);
    const seedItem1 = {
      address: "local/t-r1",
      name: "w1",
      status: "working",
      task: "Task 1",
      done: "Done 1",
      now: "Now 1",
      mode: "llm",
      updated_at: tsOld,
      journal: [{ ts: tsOld, text: "Stale milestone before clear" }],
      journal_updated_at: tsOld,
    };
    store.rawItems = [seedItem1];
    store.itemsByAddr = { "local/t-r1": seedItem1, "t-r1": seedItem1 };
    store.loadedOnce = true;

    // 1) clearAgentJournal racing an in-flight refreshAgentSummary cleans up busyByAddr cleanly
    let resolveSingleRefresh = null;
    drawerView.client.runTeamCli = async (args) => {
      if (args.includes("--clear-journal")) {
        return {
          ok: true,
          data: {
            items: [{ ...seedItem1, journal: [], journal_updated_at: null }],
            count: 1,
            llm_configured: true,
          },
        };
      }
      return new Promise((r) => {
        resolveSingleRefresh = r;
      });
    };

    ovStateMod.refreshAgentSummary(drawerView, env.createCx(), "local/t-r1", { force: false });
    for (let i = 0; i < 10 && !resolveSingleRefresh; i += 1) await Promise.resolve();
    assert.ok(resolveSingleRefresh, "expected single-agent refresh in flight");
    assert.equal(ovStateMod.getAgentSummaryState(drawerView, "local/t-r1", state).busy, true);

    // Clear arrives while single-agent refresh is still in flight (bumping reqSeqByAddr)
    ovStateMod.clearAgentJournal(drawerView, env.createCx(), "local/t-r1");
    for (let i = 0; i < 15; i += 1) await Promise.resolve();
    assert.equal(ovStateMod.getAgentSummaryState(drawerView, "local/t-r1", state).clearBusy, false);
    assert.deepEqual(ovStateMod.getAgentSummaryState(drawerView, "local/t-r1", state).summary.journal, []);

    // Now the stale single-agent refresh resolves; its finally block MUST still clear busyByAddr!
    resolveSingleRefresh({
      ok: true,
      data: {
        items: [{ ...seedItem1, journal: [{ ts: tsOld, text: "Stale single-agent revive" }] }],
        count: 1,
        llm_configured: true,
      },
    });
    await env.flushSpawns();
    assert.equal(
      ovStateMod.getAgentSummaryState(drawerView, "local/t-r1", state).busy,
      false,
      "busyByAddr must be cleaned up even when reqSeqByAddr was superseded by clearAgentJournal",
    );
    assert.deepEqual(
      ovStateMod.getAgentSummaryState(drawerView, "local/t-r1", state).summary.journal,
      [],
      "superseded single-agent refresh must not revive cleared journal",
    );

    // 2) Late fleet refreshOverviewSummaries started BEFORE clearAgentJournal must NOT restore cleared journal
    const panelView = createView("panel", {}, state, { clientInstance: drawerView.client });
    store.itemsByAddr["local/t-r1"] = { ...seedItem1 };
    store.rawItems = [store.itemsByAddr["local/t-r1"]];

    let resolveFleet = null;
    panelView.client.runTeamCli = async (args) => {
      if (args.includes("--clear-journal")) {
        return {
          ok: true,
          data: {
            items: [{ ...seedItem1, journal: [], journal_updated_at: null }],
            count: 1,
            llm_configured: true,
          },
        };
      }
      return new Promise((r) => {
        resolveFleet = r;
      });
    };

    ovStateMod.refreshOverviewSummaries(panelView, env.createCx(), { force: false });
    for (let i = 0; i < 10 && !resolveFleet; i += 1) await Promise.resolve();
    assert.ok(resolveFleet, "expected fleet refresh in flight");

    // Clear finishes while fleet refresh is still in flight (use microtask ticks, NOT flushSpawns, while resolveFleet is pending!)
    ovStateMod.clearAgentJournal(drawerView, env.createCx(), "local/t-r1");
    for (let i = 0; i < 15; i += 1) await Promise.resolve();
    assert.deepEqual(ovStateMod.getAgentSummaryState(drawerView, "local/t-r1", state).summary.journal, []);

    // Late fleet response resolves with pre-clear journal for t-r1 + fresh data for t-r2
    resolveFleet({
      ok: true,
      data: {
        items: [
          { ...seedItem1, task: "Task 1 updated", journal: [{ ts: tsOld, text: "Zombie pre-clear milestone" }] },
          {
            address: "local/t-r2",
            name: "w2",
            status: "idle",
            task: "Task 2",
            done: "Done 2",
            now: "Now 2",
            mode: "llm",
            updated_at: tsNew,
            journal: [{ ts: tsNew, text: "Worker 2 milestone" }],
          },
        ],
        count: 2,
        llm_configured: true,
      },
    });
    await env.flushSpawns();
    assert.equal(ovStateMod.getAgentSummaryState(drawerView, "local/t-r1", state).summary.task, "Task 1 updated");
    assert.deepEqual(
      ovStateMod.getAgentSummaryState(drawerView, "local/t-r1", state).summary.journal,
      [],
      "late fleet refresh started before clear must not resurrect cleared journal",
    );
    assert.equal(
      ovStateMod.getAgentSummaryState(drawerView, "local/t-r2", state).summary.journal.length,
      1,
      "other agents in the same fleet refresh must still update normally",
    );

    // Subsequent fleet refresh started AFTER clear DOES accept new post-clear milestones
    panelView.client.runTeamCli = async () => ({
      ok: true,
      data: {
        items: [{ ...seedItem1, journal: [{ ts: tsNew, text: "Fresh post-clear milestone" }] }],
        count: 1,
        llm_configured: true,
      },
    });
    ovStateMod.refreshOverviewSummaries(panelView, env.createCx(), { force: false });
    await env.flushSpawns();
    assert.equal(
      ovStateMod.getAgentSummaryState(drawerView, "local/t-r1", state).summary.journal[0].text,
      "Fresh post-clear milestone",
    );

    // 2b) clearAgentJournal surfaces data.error instead of silently clearing on backend error
    drawerView.client.runTeamCli = async () => ({
      ok: true,
      data: { items: [], error: "cache locked" },
    });
    ovStateMod.clearAgentJournal(drawerView, env.createCx(), "local/t-r1");
    await env.flushSpawns();
    assert.equal(ovStateMod.getAgentSummaryState(drawerView, "local/t-r1", state).error, "cache locked");
    assert.equal(
      ovStateMod.getAgentSummaryState(drawerView, "local/t-r1", state).summary.journal.length,
      1,
      "backend error during clear must preserve existing journal",
    );

    // 2c) Clear followed immediately by Refresh (Clear in-flight -> Refresh starts & resolves before Clear, AND after Clear)
    let resolveClearSlow = null;
    let resolveRefreshAfterClear = null;
    drawerView.client.runTeamCli = async (args) => {
      if (args.includes("--clear-journal")) {
        return new Promise((r) => {
          resolveClearSlow = r;
        });
      }
      return new Promise((r) => {
        resolveRefreshAfterClear = r;
      });
    };

    ovStateMod.clearAgentJournal(drawerView, env.createCx(), "local/t-r1");
    for (let i = 0; i < 10 && !resolveClearSlow; i += 1) await Promise.resolve();
    assert.ok(resolveClearSlow, "expected Clear request in flight");
    assert.deepEqual(
      ovStateMod.getAgentSummaryState(drawerView, "local/t-r1", state).summary.journal,
      [],
      "Clear must clear journal optimistically immediately",
    );

    // User immediately clicks Refresh while Clear is still in flight
    ovStateMod.refreshAgentSummary(drawerView, env.createCx(), "local/t-r1", { force: false });
    for (let i = 0; i < 10 && !resolveRefreshAfterClear; i += 1) await Promise.resolve();
    assert.ok(resolveRefreshAfterClear, "expected Refresh request in flight");
    assert.equal(ovStateMod.getAgentSummaryState(drawerView, "local/t-r1", state).clearBusy, true);
    assert.equal(ovStateMod.getAgentSummaryState(drawerView, "local/t-r1", state).busy, true);

    // Refresh resolves FIRST with stale pre-clear journal while Clear is still in flight
    resolveRefreshAfterClear({
      ok: true,
      data: {
        items: [{ ...seedItem1, task: "Task 1 post-clear", journal: [{ ts: tsOld, text: "Pre-clear stale entry" }] }],
        count: 1,
        llm_configured: true,
      },
    });
    for (let i = 0; i < 15; i += 1) await Promise.resolve();
    assert.equal(ovStateMod.getAgentSummaryState(drawerView, "local/t-r1", state).busy, false);
    assert.equal(ovStateMod.getAgentSummaryState(drawerView, "local/t-r1", state).summary.task, "Task 1 post-clear");
    assert.deepEqual(
      ovStateMod.getAgentSummaryState(drawerView, "local/t-r1", state).summary.journal,
      [],
      "Refresh resolving while Clear is in-flight must NOT resurrect stale journal",
    );

    // Clear now completes; Refresh must NOT have invalidated Clear's completion
    resolveClearSlow({
      ok: true,
      data: {
        items: [{ ...seedItem1, task: "Task 1 post-clear", journal: [], journal_updated_at: null }],
        count: 1,
        llm_configured: true,
      },
    });
    await env.flushSpawns();
    assert.equal(ovStateMod.getAgentSummaryState(drawerView, "local/t-r1", state).clearBusy, false);
    assert.deepEqual(ovStateMod.getAgentSummaryState(drawerView, "local/t-r1", state).summary.journal, []);

    // Also test Refresh resolving AFTER Clear completes when Refresh started during Clear
    let resolveClear2 = null;
    let resolveRefresh2 = null;
    store.itemsByAddr["local/t-r1"] = { ...seedItem1 };
    store.rawItems = [store.itemsByAddr["local/t-r1"]];
    drawerView.client.runTeamCli = async (args) => {
      if (args.includes("--clear-journal")) {
        return new Promise((r) => {
          resolveClear2 = r;
        });
      }
      return new Promise((r) => {
        resolveRefresh2 = r;
      });
    };
    ovStateMod.clearAgentJournal(drawerView, env.createCx(), "local/t-r1");
    for (let i = 0; i < 10 && !resolveClear2; i += 1) await Promise.resolve();
    ovStateMod.refreshAgentSummary(drawerView, env.createCx(), "local/t-r1", { force: false });
    for (let i = 0; i < 10 && !resolveRefresh2; i += 1) await Promise.resolve();

    resolveClear2({
      ok: true,
      data: { items: [{ ...seedItem1, journal: [], journal_updated_at: null }], count: 1, llm_configured: true },
    });
    for (let i = 0; i < 15; i += 1) await Promise.resolve();
    assert.equal(ovStateMod.getAgentSummaryState(drawerView, "local/t-r1", state).clearBusy, false);

    resolveRefresh2({
      ok: true,
      data: { items: [{ ...seedItem1, journal: [{ ts: tsOld, text: "Late stale entry" }] }], count: 1, llm_configured: true },
    });
    await env.flushSpawns();
    assert.equal(ovStateMod.getAgentSummaryState(drawerView, "local/t-r1", state).busy, false);
    assert.deepEqual(
      ovStateMod.getAgentSummaryState(drawerView, "local/t-r1", state).summary.journal,
      [],
      "Refresh started while Clear was in flight must NOT overwrite cleared journal after Clear finishes",
    );

    // 3) Visible Overview ROLES.panel.onMount runs WITHOUT --background even when background_journal=false; sidebar skips while visible
    env.timers.length = 0;
    env.sharedMap.set("team.view", "overview");
    const panelCliCalls = [];
    const visibleOffState = makeBaseState({
      hasSynced: true,
      config: {
        ...tomlMod.defaultConfig(),
        summary: {
          ...tomlMod.defaultConfig().summary,
          api_url: "https://llm.example.test/v1/chat/completions",
          background_journal: false,
        },
      },
    });
    drawerView.client.configLoaded = true;
    drawerView.client.state = visibleOffState;
    drawerView.client.config = visibleOffState.config;
    drawerView.client.snapshot = () => ({ ...drawerView.client.state, config: drawerView.client.config });
    drawerView.client._hasSidebar = true;
    drawerView.client.runTeamCli = async (args) => {
      panelCliCalls.push(args);
      return { ok: true, data: { items: [], count: 0, llm_configured: true } };
    };
    const sbCheckView = createView("sidebar", {}, visibleOffState, { clientInstance: drawerView.client });
    assert.equal(
      sbCheckView.maybeBackgroundSummaryTick(env.createCx()),
      false,
      "sidebar background tick must yield while Overview is visible",
    );

    env.props = { role: "panel" };
    const origFetch = globalThis.fetch;
    globalThis.fetch = async () => ({
      ok: true,
      status: 200,
      async text() {
        return "{}";
      },
    });
    const livePanel = new TeamMod();
    try {
      livePanel.init(env.props, env.createCx());
      stopCommands();
      await assert.rejects(() => env.flushSpawns(), { message: "stop" });
      const panelTimer = env.timers.find((t) => t.type === "every" && t.ms === 10000);
      assert.ok(panelTimer, "panel onMount must register 10000ms timer");
      const liveStore = ovStateMod.ensureOverviewStore(livePanel.client);
      liveStore.loadedOnce = true;
      liveStore.loading = false;
      liveStore.lastRefreshMs = Date.now() - 25000;

      panelTimer.fn(env.createCx());
      await env.flushSpawns();
      assert.equal(panelCliCalls.length, 1);
      assert.deepEqual(
        panelCliCalls[0],
        ["summary", "--json"],
        "visible Overview 20s tick must NOT pass --background so visible LLM summaries run when background_journal=false",
      );
    } finally {
      await livePanel.close();
      globalThis.fetch = origFetch;
    }
  } finally {
    stopCommands();
  }
});
