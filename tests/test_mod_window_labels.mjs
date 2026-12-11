import test from "node:test";
import assert from "node:assert/strict";
import {
  resetHerdrTestEnv,
  helpersMod,
  sidebarMod,
  inboxMod,
  terminalDialogsMod,
  TeamMod,
  createView,
  makeBaseIdentityCtx,
  makeBaseState,
  collectText,
  renderWithGuard,
} from "./_mod_test_helpers.mjs";

function runMaintenanceTick(sbView, env) {
  const everyTimers = env.timers.filter((t) => t.type === "every" && !t.canceled);
  if (everyTimers.length > 0) {
    for (const t of everyTimers) {
      t.fn(env.createCx());
    }
    return;
  }
  sbView.maybeSyncWindowLabels(env.createCx());
}

test("1. Herdr label target prefers named Tab over Space, and ignores unnamed auto names", () => {
  const env = resetHerdrTestEnv({
    spaces: [
      {
        id: "s1",
        index: 1,
        name: "herdr-app",
        named: false,
        folder: "/tmp/repo",
        machine: null,
        tabs: [
          { id: "tab-1", index: 1, name: "1", named: false, active: true },
          { id: "tab-2", index: 2, name: "API Tests", named: true, active: false },
        ],
      },
      {
        id: "s2",
        index: 2,
        name: "Billing Service",
        named: true,
        folder: "/tmp/billing",
        machine: null,
        tabs: [
          { id: "tab-3", index: 1, name: "1", named: false, active: true },
        ],
      },
    ],
    agents: [
      { address: "t1", space: "s1", space_name: "herdr-app", tab: "tab-1", tab_index: 1, tab_name: "1", status: "idle" },
      { address: "t2", space: "s1", space_name: "herdr-app", tab: "tab-2", tab_index: 2, tab_name: "API Tests", status: "working" },
      { address: "t3", space: "s2", space_name: "Billing Service", tab: "tab-3", tab_index: 1, tab_name: "1", status: "idle" },
    ],
    terminals: [
      { address: "t1", state: "live", name: "claude", labels: { "team.agent": "coder" } },
      { address: "t2", state: "live", name: "claude", labels: { "team.agent": "tester" } },
      { address: "t3", state: "live", name: "claude", labels: { "team.agent": "reviewer" } },
    ],
  });

  const state = makeBaseState({
    agentProfiles: [
      { slug: "coder", display_name: "Coder Profile", role: "Implementer" },
      { slug: "tester", display_name: "Tester Profile", role: "Tester" },
      { slug: "reviewer", display_name: "Reviewer Profile", role: "Reviewer" },
    ],
  });

  const cards = helpersMod.collectAgentCards(state, env.agents, env.terminals, { terminal: "t2" });
  const c1 = cards.find((c) => c.address === "t1");
  const c2 = cards.find((c) => c.address === "t2");
  const c3 = cards.find((c) => c.address === "t3");

  assert.equal(c1.herdrTarget.kind, "space");
  assert.equal(c1.herdrTarget.named, false);
  assert.equal(c1.displayName, "Coder Profile", "unnamed space/tab must not override profile display_name");

  assert.equal(c2.herdrTarget.kind, "tab");
  assert.equal(c2.herdrTarget.id, "tab-2");
  assert.equal(c2.herdrTarget.named, true);
  assert.equal(c2.displayName, "API Tests", "named tab must beat profile display_name");

  assert.equal(c3.herdrTarget.kind, "space");
  assert.equal(c3.herdrTarget.id, "s2");
  assert.equal(c3.herdrTarget.named, true);
  assert.equal(c3.displayName, "Billing Service", "named space must beat profile display_name when tab is unnamed");

  const ctx2 = helpersMod.resolveFocusedContext(state, env.agents, env.terminals, { terminal: "t2" }, "");
  assert.equal(ctx2.displayName, "API Tests");
});

test("2. renderSidebar is strictly side-effect free (zero hc/run/spawn calls even on label mismatch); onMount timer runs sync", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: null, layout: "ready" }],
    spaces: [
      {
        id: "s1",
        index: 1,
        name: "Auth Refactor",
        named: true,
        folder: "/tmp/repo",
        machine: null,
        tabs: [{ id: "tab-1", index: 1, name: "1", named: false, active: true }],
      },
      {
        id: "s2",
        index: 2,
        name: "other-repo",
        named: false,
        folder: "/tmp/other",
        machine: null,
        tabs: [{ id: "tab-2", index: 1, name: "1", named: false, active: true }],
      },
    ],
    agents: [
      { address: "t1", space: "s1", space_name: "Auth Refactor", tab: "tab-1", tab_index: 1, tab_name: "1", status: "idle" },
      { address: "t2", space: "s2", space_name: "other-repo", tab: "tab-2", tab_index: 1, tab_name: "1", status: "working" },
    ],
    terminals: [
      { address: "t1", state: "live", name: "coder", labels: { "team.agent": "coder" } },
      { address: "t2", state: "live", name: "lead", labels: { "team.agent": "planner", "team.lead": "1", "team.title": "Team Two" } },
    ],
  });

  const state = makeBaseState({
    agentProfiles: [
      { slug: "coder", display_name: "Coder", role: "Implementer" },
      { slug: "planner", display_name: "Planner", role: "Lead" },
    ],
  });

  // Render-only view: renderSidebar must perform ZERO hc, run, or spawn side effects
  const sbRenderOnly = createView("sidebar", {}, state);
  const tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbRenderOnly, env.createCx(), env.theme, state));
  assert.ok(collectText(tree).includes("Auth Refactor"));
  assert.ok(collectText(tree).includes("Team Two"));
  assert.equal(env.spawns.length, 0, "renderSidebar must not spawn sync work");
  assert.equal(env.hcCalls.length, 0, "renderSidebar must not call hc");
  assert.equal(env.runCalls.length, 0, "renderSidebar must not call run");

  // Live sidebar view with onMount timer registered (LOCAL_MAINTENANCE_INTERVAL_MS = 5000)
  const origRefreshAll = sbRenderOnly.client.refreshAll;
  const origEnsureEventStream = sbRenderOnly.client.ensureEventStream;
  env.props = { role: "sidebar" };
  sbRenderOnly.client.refreshAll = async () => ({ changed: false, state: sbRenderOnly.client.snapshot() });
  sbRenderOnly.client.ensureEventStream = () => null;
  const liveView = new TeamMod();
  liveView.maybeDrainLocalQueue = () => {};
  liveView.maybeAutoReconcileLocal = () => {};
  liveView.maybeProbeRecentLaunches = () => {};
  try {
    liveView.init(env.props, env.createCx());
    Object.assign(liveView.client.state, state);
    liveView.client.snapshot = () => ({ ...liveView.client.state, config: liveView.client.config });
    // Drop the infinite nextCommand() loop spawn from env.spawns before flushing timer work
    await new Promise((r) => env.nativeSetTimeout(r, 10));
    env.spawns.length = 0;
    env.hcCalls.length = 0;
    env.runCalls.length = 0;
    liveView.triggerRefresh = () => {};
    liveView.ensureEventStream = () => null;

    const timer = env.timers.find((t) => t.type === "every" && t.ms === 5000);
    assert.ok(timer, "sidebar onMount must register 5000ms maintenance timer");
    timer.fn(env.createCx());
    await env.flushSpawns();
  } finally {
    await liveView.close();
    sbRenderOnly.client.refreshAll = origRefreshAll;
    sbRenderOnly.client.ensureEventStream = origEnsureEventStream;
  }

  assert.equal(env.hcCalls.length, 1);
  assert.deepEqual(env.hcCalls[0].args, ["label", "t1", "team.title=Auth Refactor"]);
  assert.equal(env.runCalls.length, 1);
  assert.deepEqual(env.runCalls[0].cmd, "space.rename");
  assert.deepEqual(env.runCalls[0].args, { id: "s2", name: "Team Two" });
});

test("3. Two-way sync Herdr -> Flock: pushes named space/tab to team.title, handles renames and clears without feedback loops", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: null, layout: "ready" }],
    spaces: [
      {
        id: "s1",
        index: 1,
        name: "Auth Refactor",
        named: true,
        folder: "/tmp/repo",
        machine: null,
        tabs: [{ id: "tab-1", index: 1, name: "1", named: false, active: true }],
      },
    ],
    agents: [
      { address: "t1", space: "s1", space_name: "Auth Refactor", tab: "tab-1", tab_index: 1, tab_name: "1", status: "idle" },
    ],
    terminals: [
      { address: "t1", state: "live", name: "coder", labels: { "team.agent": "coder" } },
    ],
    hcImpl: async (args) => {
      if (args[0] === "label" && args[1] === "t1" && args[2].startsWith("team.title=")) {
        const val = args[2].slice("team.title=".length);
        if (val) env.terminals[0].labels["team.title"] = val;
        else delete env.terminals[0].labels["team.title"];
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const state = makeBaseState({
    agentProfiles: [{ slug: "coder", display_name: "Coder", role: "Implementer" }],
  });
  const sbView = createView("sidebar", {}, state);

  // Tick 1: Herdr space is named "Auth Refactor", terminal has no team.title -> pushes to_flock
  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.hcCalls.length, 1);
  assert.deepEqual(env.hcCalls[0].args, ["label", "t1", "team.title=Auth Refactor"]);
  assert.equal(env.runCalls.length, 0);
  assert.equal(env.terminals[0].labels["team.title"], "Auth Refactor");

  // Tick 2: Settled -> zero additional hc or run calls
  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.hcCalls.length, 1);
  assert.equal(env.runCalls.length, 0);

  // Tick 3: User renames the Tab in Herdr to "Payments" (tab takes precedence over space)
  env.spaces[0].tabs[0] = { id: "tab-1", index: 1, name: "Payments", named: true, active: true };
  const tree3 = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  assert.ok(collectText(tree3).includes("Payments"), "card displayName updates immediately on Herdr tab rename");
  assert.equal(env.hcCalls.length, 1, "renderSidebar itself performs no hc calls");
  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.hcCalls.length, 2);
  assert.deepEqual(env.hcCalls[1].args, ["label", "t1", "team.title=Payments"]);
  assert.equal(env.runCalls.length, 0);

  // Tick 4: Settled at "Payments" -> no loop
  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.hcCalls.length, 2);

  // Tick 5: User clears Tab name in Herdr -> falls back to Space name ("Auth Refactor")
  env.spaces[0].tabs[0] = { id: "tab-1", index: 1, name: "1", named: false, active: true };
  const tree5 = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  assert.ok(collectText(tree5).includes("Auth Refactor"), "clearing tab name falls back to named space");
  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.hcCalls.length, 3);
  assert.deepEqual(env.hcCalls[2].args, ["label", "t1", "team.title=Auth Refactor"]);

  // Tick 6: User clears Space name in Herdr too -> clears team.title and reverts to profile name
  env.spaces[0].named = false;
  env.spaces[0].name = "repo";
  const tree6 = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  assert.ok(collectText(tree6).includes("Coder"), "clearing space name falls back to profile display_name");
  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.hcCalls.length, 4);
  assert.deepEqual(env.hcCalls[3].args, ["label", "t1", "team.title="]);
  assert.equal(env.terminals[0].labels["team.title"], undefined);

  // Tick 7: Settled unnamed -> no more calls
  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.hcCalls.length, 4);
  assert.equal(env.runCalls.length, 0);
});

test("4. Two-way sync Flock -> Herdr: herdr-gqm launch title & Rename Terminal push to Herdr space or named tab", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: null, layout: "ready" }],
    spaces: [
      {
        id: "s1",
        index: 1,
        name: "herdr-app",
        named: false,
        folder: "/tmp/repo",
        machine: null,
        tabs: [{ id: "tab-1", index: 1, name: "1", named: false, active: true }],
      },
    ],
    agents: [
      { address: "t1", space: "s1", space_name: "herdr-app", tab: "tab-1", tab_index: 1, tab_name: "1", status: "working" },
    ],
    terminals: [
      // Simulates herdr-gqm setting lead's team.title at launch while space is still unnamed
      { address: "t1", state: "live", name: "lead", labels: { "team.agent": "planner", "team.lead": "1", "team.title": "Phoenix Team" } },
    ],
    hcImpl: async (args) => {
      if (args[0] === "label" && args[1] === "t1" && args[2].startsWith("team.title=")) {
        const val = args[2].slice("team.title=".length);
        if (val) env.terminals[0].labels["team.title"] = val;
        else delete env.terminals[0].labels["team.title"];
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const state = makeBaseState({
    agentProfiles: [{ slug: "planner", display_name: "Planner", role: "Lead" }],
  });
  const sbView = createView("sidebar", {}, state);

  // Tick 1: pushes "Phoenix Team" -> space.rename
  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.runCalls.length, 1);
  assert.deepEqual(env.runCalls[0], { cmd: "space.rename", args: { id: "s1", name: "Phoenix Team" }, at: 0 });
  assert.equal(env.hcCalls.length, 0);

  // Tick 2 before Herdr applies space.rename (pendingDir='to_herdr'): must NOT spam or revert team.title
  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.runCalls.length, 1, "pending to_herdr must not re-fire run on next tick");
  assert.equal(env.hcCalls.length, 0, "pending to_herdr must not revert team.title");

  // Herdr applies space.rename
  env.spaces[0].named = true;
  env.spaces[0].name = "Phoenix Team";
  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.runCalls.length, 1);
  assert.equal(env.hcCalls.length, 0);

  // Now user opens Rename Terminal overlay and renames to "Phoenix v2" (pushes immediately on save)
  const prevProps = env.props;
  env.props = {
    role: "overlay",
    overlayKind: "rename-terminal",
    overlay: "ov-rename-1",
    target: { address: "t1", displayName: "Phoenix Team" },
  };
  const renameView = createView("overlay", env.props, state);
  renameView.overlayState.renameText = "Phoenix v2";
  terminalDialogsMod.submitRenameTerminal(renameView, env.createCx());
  await env.flushSpawns();
  env.props = prevProps;

  assert.equal(env.hcCalls.length, 1);
  assert.deepEqual(env.hcCalls[0].args, ["label", "t1", "team.title=Phoenix v2"]);
  assert.equal(env.runCalls.length, 2);
  assert.deepEqual(env.runCalls[1].cmd, "space.rename");
  assert.deepEqual(env.runCalls[1].args, { id: "s1", name: "Phoenix v2" });
  env.spaces[0].name = "Phoenix v2";

  // Next maintenance tick sees settled "Phoenix v2" -> zero loop calls
  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.hcCalls.length, 1);
  assert.equal(env.runCalls.length, 2);

  // Now user names the Tab in Herdr -> subsequent Rename Terminal targets tab.rename instead of space.rename
  env.spaces[0].tabs[0] = { id: "tab-1", index: 1, name: "Lead Tab", named: true, active: true };
  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.hcCalls.length, 2);
  assert.deepEqual(env.hcCalls[1].args, ["label", "t1", "team.title=Lead Tab"]);

  env.props = {
    role: "overlay",
    overlayKind: "rename-terminal",
    overlay: "ov-rename-2",
    target: { address: "t1", displayName: "Lead Tab" },
  };
  const renameTabView = createView("overlay", env.props, state);
  renameTabView.overlayState.renameText = "";
  terminalDialogsMod.submitRenameTerminal(renameTabView, env.createCx());
  await env.flushSpawns();
  env.props = prevProps;

  assert.equal(env.hcCalls.length, 3);
  assert.deepEqual(env.hcCalls[2].args, ["label", "t1", "team.title="]);
  assert.equal(env.runCalls.length, 3);
  assert.equal(env.runCalls[2].cmd, "tab.rename");
  assert.deepEqual(env.runCalls[2].args, { id: "tab-1", name: "" });
});

test("5. Remote spaces/tabs (machine/ prefix) respect layout readiness and match panes() + canonical addresses", async () => {
  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const env = resetHerdrTestEnv({
    machines: [
      { name: null, layout: "ready" },
      { name: "dev-box-01", layout: "loading" },
    ],
    spaces: [
      {
        id: "dev-box-01/s9",
        index: 1,
        name: "api-repo",
        named: false,
        folder: "/home/dev/api-repo",
        machine: "dev-box-01",
        tabs: [
          { id: "dev-box-01/tab-2", index: 1, name: "1", named: false, active: true },
        ],
      },
    ],
    // Omit from agents() to verify panes() + canonical address resolution
    agents: [],
    panes: [
      { pane: "dev-box-01/p1", terminal: "dev-box-01/t50", tab: "dev-box-01/tab-2", title: "claude", name: null },
    ],
    terminals: [
      { address: "dev-box-01/t50", state: "live", name: "lead", program: { key: "claude", agent: true }, labels: { "team.agent": "planner", "team.lead": "1", "team.title": "Remote Team" } },
    ],
  });

  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: idCtx,
    agentProfiles: [{ slug: "planner", display_name: "Planner", role: "Lead" }],
  });
  const sbView = createView("sidebar", {}, state);

  // While dev-box-01 layout is "loading", do NOT emit space.rename
  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.runCalls.length, 0, "must wait while remote machine layout is loading");

  // Once dev-box-01 layout becomes "ready", pushes space.rename with machine/ prefix
  env.machines[1].layout = "ready";
  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.runCalls.length, 1);
  assert.equal(env.runCalls[0].cmd, "space.rename");
  assert.deepEqual(env.runCalls[0].args, { id: "dev-box-01/s9", name: "Remote Team" });

  // Simulate remote tab named in Herdr -> pushes to_flock via dev-box-01/t50
  env.spaces[0].named = true;
  env.spaces[0].name = "Remote Team";
  env.spaces[0].tabs[0] = { id: "dev-box-01/tab-2", index: 1, name: "Remote Tab", named: true, active: true };
  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.hcCalls.length, 1);
  assert.deepEqual(env.hcCalls[0].args, ["label", "dev-box-01/t50", "team.title=Remote Tab"]);
});

test("6. Two Herdr agents in one space skip sync either way; headless hc terminals without Herdr panes never sync; named tabs sync 1-to-1", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: null, layout: "ready" }],
    spaces: [
      {
        id: "s1",
        index: 1,
        name: "herdr-app",
        named: false,
        folder: "/tmp/repo",
        machine: null,
        tabs: [
          { id: "tab-1", index: 1, name: "1", named: false, active: true },
          { id: "tab-2", index: 2, name: "2", named: false, active: false },
        ],
      },
    ],
    agents: [
      { address: "t-lead", space: "s1", space_name: "herdr-app", tab: "tab-1", tab_index: 1, tab_name: "1", status: "idle" },
      { address: "t-work", space: "s1", space_name: "herdr-app", tab: "tab-2", tab_index: 2, tab_name: "2", status: "working" },
    ],
    terminals: [
      { address: "t-lead", state: "live", name: "lead", labels: { "team.agent": "planner", "team.lead": "1", "team.title": "Alpha Flock" } },
      { address: "t-work", state: "live", name: "coder", labels: { "team.agent": "coder", "team.parent": "t-lead", "team.title": "Coder" } },
      // Team-spawned headless hc terminal not in any Herdr pane/space
      { address: "t-hc-only", state: "live", name: "tester", program: { key: "claude", agent: true }, labels: { "team.agent": "tester", "team.parent": "t-lead", "team.title": "Tester" } },
    ],
    hcImpl: async (args) => {
      if (args[0] === "label") {
        const t = env.terminals.find((x) => x.address === args[1]);
        if (t && args[2].startsWith("team.title=")) {
          const val = args[2].slice("team.title=".length);
          if (val) t.labels["team.title"] = val;
          else delete t.labels["team.title"];
        }
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const state = makeBaseState({
    agentProfiles: [
      { slug: "planner", display_name: "Planner", role: "Lead" },
      { slug: "coder", display_name: "Coder", role: "Implementer" },
      { slug: "tester", display_name: "Tester", role: "Tester" },
    ],
  });
  const sbView = createView("sidebar", {}, state);

  // Two Herdr agents map to s1 (both tabs unnamed) -> skip sync completely; t-hc-only has no target -> never syncs
  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.runCalls.length, 0, "two Herdr agents in one space must not sync Flock -> Herdr");
  assert.equal(env.hcCalls.length, 0, "two Herdr agents in one space must not sync Herdr -> Flock");

  // Even when the user names s1 in Herdr, both still map to s1 -> still no sync either way, no team-name prefix on workers
  env.spaces[0].named = true;
  env.spaces[0].name = "Shared Workspace";
  const cards = helpersMod.collectAgentCards(state, env.agents, env.terminals, { terminal: "t-lead" }, { syncState: sbView.windowLabelSync });
  assert.equal(cards.find((c) => c.address === "t-lead").displayName, "Alpha Flock");
  assert.equal(cards.find((c) => c.address === "t-work").displayName, "Coder");
  assert.equal(cards.find((c) => c.address === "t-hc-only").herdrTarget, null);

  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.runCalls.length, 0, "shared space must not sync Flock -> Herdr even when space is named");
  assert.equal(env.hcCalls.length, 0, "shared space must not sync Herdr -> Flock even when space is named");

  // Once tab-2 is named, t-work uniquely owns tab-2 and t-lead uniquely owns s1 -> 1-to-1 sync resumes per target
  env.spaces[0].tabs[1] = { id: "tab-2", index: 2, name: "Auth Backend", named: true, active: false };
  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.hcCalls.length, 1);
  assert.deepEqual(env.hcCalls[0].args, ["label", "t-work", "team.title=Auth Backend"]);
  assert.equal(env.runCalls.length, 1);
  assert.deepEqual(env.runCalls[0].cmd, "space.rename");
  assert.deepEqual(env.runCalls[0].args, { id: "s1", name: "Alpha Flock" });
  assert.equal(env.terminals[1].labels["team.title"], "Auth Backend");
  assert.equal(env.terminals[2].labels["team.title"], "Tester");
});

test("7. Inbox uses Herdr named space/tab, hc failure cools down, and checking() guards sync side effects", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: null, layout: "ready" }],
    spaces: [
      {
        id: "s1",
        index: 1,
        name: "Release Prep",
        named: true,
        folder: "/tmp/repo",
        machine: null,
        tabs: [{ id: "tab-1", index: 1, name: "1", named: false, active: true }],
      },
    ],
    agents: [
      { address: "t1", space: "s1", space_name: "Release Prep", tab: "tab-1", tab_index: 1, tab_name: "1", status: "blocked" },
    ],
    terminals: [
      {
        address: "t1",
        state: "live",
        status: "blocked",
        name: "claude",
        report: { state: "blocked", kind: "question", msg: "Ship release? (Yes | No)" },
        labels: { "team.agent": "coder" },
      },
    ],
    hcImpl: async () => ({ code: 1, stdout: "", stderr: "transient hc error" }),
  });
  const state = makeBaseState({
    agentProfiles: [{ slug: "coder", display_name: "Coder", role: "Implementer" }],
    messages: [
      { id: "m1", from_addr: "t1", to_addr: "human", body: "Ready", status: "delivered", created_at: "2026-12-01T00:00:00Z" },
    ],
  });

  // Inbox renders "Release Prep" from Herdr space even before hc label succeeds
  env.sharedMap.set("team.view", "inbox");
  const inboxView = createView("panel", {}, state);
  const inboxTree = renderWithGuard(env, () => inboxMod.renderInbox(inboxView, env.createCx(), env.theme, state));
  const inboxText = collectText(inboxTree).join(" ");
  assert.ok(inboxText.includes("Release Prep"), "Inbox must display user-named Herdr label");

  // Failed hc label respects cooldown (no spin loop across back-to-back ticks)
  const sbView = createView("sidebar", {}, state);
  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.hcCalls.length, 1);

  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.hcCalls.length, 1, "failed hc label must not retry immediately without cooldown");

  // checking() mode prevents all side effects
  env.checking = true;
  const syncRes = helpersMod.syncExplicitRenameToHerdr({
    addr: "t1",
    newName: "Should Not Run",
    state,
    client: sbView.client,
  });
  assert.equal(syncRes.synced, false);
  assert.equal(env.runCalls.length, 0);
  const cards = helpersMod.collectAgentCards(state, env.agents, env.terminals, null);
  const synced = helpersMod.maybeSyncWindowLabels(sbView, env.createCx(), cards, state);
  assert.equal(synced, false);
  assert.equal(env.hcCalls.length, 1);
  assert.equal(env.runCalls.length, 0);
});

test("8. Concurrent rename keeps first change and emits one notify() toast naming both values from timer/spawn path", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: null, layout: "ready" }],
    spaces: [
      {
        id: "s1",
        index: 1,
        name: "Initial",
        named: true,
        folder: "/tmp/repo",
        machine: null,
        tabs: [{ id: "tab-1", index: 1, name: "1", named: false, active: true }],
      },
    ],
    agents: [
      { address: "t1", space: "s1", space_name: "Initial", tab: "tab-1", tab_index: 1, tab_name: "1", status: "idle" },
    ],
    terminals: [
      { address: "t1", state: "live", name: "coder", labels: { "team.agent": "coder", "team.title": "Initial" } },
    ],
    hcImpl: async (args) => {
      if (args[0] === "label" && args[1] === "t1" && args[2].startsWith("team.title=")) {
        const val = args[2].slice("team.title=".length);
        if (val) env.terminals[0].labels["team.title"] = val;
        else delete env.terminals[0].labels["team.title"];
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const state = makeBaseState({
    agentProfiles: [{ slug: "coder", display_name: "Coder", role: "Implementer" }],
  });
  const sbView = createView("sidebar", {}, state);

  // Baseline settled at "Initial"
  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.notifyCalls.length, 0);

  // A. First change is Flock ("Flock First") -> pending to_herdr; before Herdr settles, Herdr concurrently changes to "Herdr Concurrent"
  env.terminals[0].labels["team.title"] = "Flock First";
  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.runCalls.length, 1);
  assert.deepEqual(env.runCalls[0].args, { id: "s1", name: "Flock First" });
  assert.equal(env.notifyCalls.length, 0);

  // Concurrent Herdr rename arrives while to_herdr is still pending
  env.spaces[0].name = "Herdr Concurrent";
  // renderSidebar must NOT emit a toast
  renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  assert.equal(env.notifyCalls.length, 0, "renderSidebar must never emit conflict toast");

  // Timer tick enforces first-change-wins ("Flock First") and emits ONE toast naming both values
  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.runCalls.length, 2);
  assert.deepEqual(env.runCalls[1].args, { id: "s1", name: "Flock First" });
  assert.equal(env.hcCalls.length, 0);
  assert.equal(env.notifyCalls.length, 1);
  assert.equal(env.notifyCalls[0].level, "warning");
  assert.ok(env.notifyCalls[0].body.includes("Flock First"));
  assert.ok(env.notifyCalls[0].body.includes("Herdr Concurrent"));

  // Next tick before Herdr settles must NOT emit a duplicate toast
  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.notifyCalls.length, 1, "must not duplicate toast for same collision");

  // Settle at "Flock First"
  env.spaces[0].name = "Flock First";
  runMaintenanceTick(sbView, env);
  await env.flushSpawns();

  // B. Simultaneous changes in the same tick interval -> emits ONE toast naming both values
  env.terminals[0].labels["team.title"] = "Flock Side";
  env.spaces[0].name = "Herdr Side";
  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.notifyCalls.length, 2);
  assert.ok(env.notifyCalls[1].body.includes("Flock Side"));
  assert.ok(env.notifyCalls[1].body.includes("Herdr Side"));
  assert.equal(env.runCalls.length, 3);
  assert.deepEqual(env.runCalls[2].args, { id: "s1", name: "Flock Side" });
});

test("9. Multi-tab space with 2 unnamed tabs: Rename Terminal promotes to tab.rename on own tab only and isolates sibling displayName", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: null, layout: "ready" }],
    spaces: [
      {
        id: "s1",
        index: 1,
        name: "herdr-app",
        named: false,
        folder: "/tmp/repo",
        machine: null,
        tabs: [
          { id: "tab-1", index: 1, name: "1", named: false, active: true },
          { id: "tab-2", index: 2, name: "2", named: false, active: false },
        ],
      },
    ],
    agents: [
      { address: "t1", space: "s1", space_name: "herdr-app", tab: "tab-1", tab_index: 1, tab_name: "1", status: "idle" },
      { address: "t2", space: "s1", space_name: "herdr-app", tab: "tab-2", tab_index: 2, tab_name: "2", status: "working" },
    ],
    terminals: [
      { address: "t1", state: "live", name: "coder", labels: { "team.agent": "coder" } },
      { address: "t2", state: "live", name: "tester", labels: { "team.agent": "tester" } },
    ],
    hcImpl: async (args) => {
      if (args[0] === "label") {
        const t = env.terminals.find((x) => x.address === args[1]);
        if (t && args[2].startsWith("team.title=")) {
          const val = args[2].slice("team.title=".length);
          if (val) t.labels["team.title"] = val;
          else delete t.labels["team.title"];
        }
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const state = makeBaseState({
    agentProfiles: [
      { slug: "coder", display_name: "Coder Profile", role: "Implementer" },
      { slug: "tester", display_name: "Tester Profile", role: "Tester" },
    ],
  });
  const sbView = createView("sidebar", {}, state);
  const seqBefore = sbView.client._stateSyncSeq || 0;

  // Prime FleetIndexes cache before renaming
  const beforeIdx = sbView.client.getFleetIndexes(state, env.agents, env.terminals, { terminal: "t1" });
  assert.equal(beforeIdx.cards.find((c) => c.address === "t1").displayName, "Coder Profile");
  assert.equal(beforeIdx.cards.find((c) => c.address === "t2").displayName, "Tester Profile");

  const prevProps = env.props;
  env.props = {
    role: "overlay",
    overlayKind: "rename-terminal",
    overlay: "ov-rename-tab-only",
    target: { address: "t1", displayName: "Coder Profile" },
  };
  const renameView = createView("overlay", env.props, state);
  renameView.overlayState.renameText = "Auth Tab";
  terminalDialogsMod.submitRenameTerminal(renameView, env.createCx());
  await env.flushSpawns();
  env.props = prevProps;

  // Must target tab.rename for tab-1 ONLY (never space.rename)
  assert.equal(env.runCalls.length, 1);
  assert.equal(env.runCalls[0].cmd, "tab.rename");
  assert.deepEqual(env.runCalls[0].args, { id: "tab-1", name: "Auth Tab" });
  assert.ok((sbView.client._stateSyncSeq || 0) > seqBefore, "submitRenameTerminal must bump _stateSyncSeq");

  // Sibling t2 stays untouched immediately and after Herdr applies tab-1 rename
  const midIdx = sbView.client.getFleetIndexes(state, env.agents, env.terminals, { terminal: "t1" });
  assert.equal(midIdx.cards.find((c) => c.address === "t1").displayName, "Auth Tab");
  assert.equal(midIdx.cards.find((c) => c.address === "t2").displayName, "Tester Profile");

  env.spaces[0].tabs[0] = { id: "tab-1", index: 1, name: "Auth Tab", named: true, active: true };
  runMaintenanceTick(sbView, env);
  await env.flushSpawns();
  assert.equal(env.runCalls.length, 1);
  assert.equal(env.hcCalls.length, 1, "only the initial submit hc label call should have run");

  const afterIdx = sbView.client.getFleetIndexes(state, env.agents, env.terminals, { terminal: "t1" });
  assert.equal(afterIdx.cards.find((c) => c.address === "t1").displayName, "Auth Tab");
  assert.equal(afterIdx.cards.find((c) => c.address === "t2").displayName, "Tester Profile");
});

test("10. Named space shared by multiple untitled cards never bleeds space name onto sibling cards (!isTargetOwner)", () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: null, layout: "ready" }],
    spaces: [
      {
        id: "s1",
        index: 1,
        name: "Renamed Space",
        named: true,
        folder: "/tmp/repo",
        machine: null,
        tabs: [
          { id: "tab-1", index: 1, name: "1", named: false, active: true },
          { id: "tab-2", index: 2, name: "2", named: false, active: false },
        ],
      },
    ],
    agents: [
      { address: "t1", space: "s1", space_name: "Renamed Space", tab: "tab-1", tab_index: 1, tab_name: "1", status: "idle" },
      { address: "t2", space: "s1", space_name: "Renamed Space", tab: "tab-2", tab_index: 2, tab_name: "2", status: "idle" },
    ],
    terminals: [
      { address: "t1", state: "live", name: "coder-one", labels: { "team.agent": "coder" } },
      { address: "t2", state: "live", name: "tester-two", labels: { "team.agent": "tester" } },
    ],
  });

  const state = makeBaseState({
    agentProfiles: [
      { slug: "coder", display_name: "Coder Profile", role: "Implementer" },
      { slug: "tester", display_name: "Tester Profile", role: "Tester" },
    ],
  });

  const cards = helpersMod.collectAgentCards(state, env.agents, env.terminals, { terminal: "t1" });
  assert.equal(cards.find((c) => c.address === "t1").displayName, "Coder Profile");
  assert.equal(cards.find((c) => c.address === "t2").displayName, "Tester Profile");

  // Even if one sibling gets an explicit team.title, the untitled sibling still never inherits the shared space name
  env.terminals[0].labels["team.title"] = "Custom One";
  const cardsAfter = helpersMod.collectAgentCards(state, env.agents, env.terminals, { terminal: "t1" });
  assert.equal(cardsAfter.find((c) => c.address === "t1").displayName, "Custom One");
  assert.equal(cardsAfter.find((c) => c.address === "t2").displayName, "Tester Profile");
});

test("11. Split-pane tab shared by 2 agent cards skips Herdr rename on explicit Rename Terminal (both unnamed and named tab)", () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: null, layout: "ready" }],
    spaces: [
      {
        id: "s1",
        index: 1,
        name: "herdr-app",
        named: false,
        folder: "/tmp/repo",
        machine: null,
        tabs: [
          { id: "tab-1", index: 1, name: "1", named: false, active: true },
        ],
      },
    ],
    agents: [
      { address: "t1", space: "s1", space_name: "herdr-app", tab: "tab-1", tab_index: 1, tab_name: "1", status: "idle" },
      { address: "t2", space: "s1", space_name: "herdr-app", tab: "tab-1", tab_index: 1, tab_name: "1", status: "working" },
    ],
    terminals: [
      { address: "t1", state: "live", name: "pane-left", labels: { "team.agent": "coder" } },
      { address: "t2", state: "live", name: "pane-right", labels: { "team.agent": "tester" } },
    ],
  });
  const state = makeBaseState({
    agentProfiles: [
      { slug: "coder", display_name: "Coder Profile", role: "Implementer" },
      { slug: "tester", display_name: "Tester Profile", role: "Tester" },
    ],
  });

  // Case A: split-pane under unnamed tab (target starts as space, must NOT space.rename or tab.rename)
  const resUnnamed = helpersMod.syncExplicitRenameToHerdr({
    addr: "t1",
    newName: "Left Pane",
    state,
  });
  assert.equal(resUnnamed.synced, false);
  assert.equal(env.runCalls.length, 0);

  // Case B: split-pane under already-named tab (target is tab, must NOT tab.rename)
  env.spaces[0].tabs[0] = { id: "tab-1", index: 1, name: "Shared Tab", named: true, active: true };
  const resNamed = helpersMod.syncExplicitRenameToHerdr({
    addr: "t1",
    newName: "Left Pane",
    state,
  });
  assert.equal(resNamed.synced, false);
  assert.equal(resNamed.target.kind, "tab");
  assert.equal(env.runCalls.length, 0);
});

test("12. Named Herdr tab syncs to agent card displayName + team.title over launch/stale team.title and survives sidebar remount", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: null, layout: "ready" }],
    spaces: [
      {
        id: "s1",
        index: 1,
        name: "herdr-app",
        named: false,
        folder: "/tmp/repo",
        machine: null,
        tabs: [
          { id: "tab-1", index: 1, name: "Auth Flow", named: true, active: true },
        ],
      },
    ],
    agents: [
      { address: "t1", space: "s1", space_name: "herdr-app", tab: "tab-1", tab_index: 1, tab_name: "Auth Flow", status: "working" },
    ],
    terminals: [
      {
        address: "t1",
        state: "live",
        name: "coder",
        labels: { "team.agent": "coder", "team.title": "Launch Stale Title" },
      },
    ],
    hcImpl: async (args) => {
      if (args[0] === "label" && args[1] === "t1" && args[2].startsWith("team.title=")) {
        env.terminals[0].labels["team.title"] = args[2].slice("team.title=".length);
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });
  const state = makeBaseState({
    agentProfiles: [{ slug: "coder", display_name: "Coder Profile", role: "Implementer" }],
  });

  // Fresh boot (!effPrev): displayName and first sync prefer named Herdr tab over launch/stale team.title
  const sbView1 = createView("sidebar", {}, state);
  const tree1 = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView1, env.createCx(), env.theme, state));
  assert.ok(collectText(tree1).includes("Auth Flow"), "initial render must display named Herdr tab");
  assert.ok(!collectText(tree1).includes("Launch Stale Title"));

  runMaintenanceTick(sbView1, env);
  await env.flushSpawns();
  assert.equal(env.hcCalls.length, 1);
  assert.deepEqual(env.hcCalls[0].args, ["label", "t1", "team.title=Auth Flow"]);
  assert.equal(env.runCalls.length, 0, "must not overwrite named Herdr tab with stale team.title");
  assert.equal(env.terminals[0].labels["team.title"], "Auth Flow");

  // Layout switch / sidebar remount (e.g. main -> team) preserves _windowLabelSync on shared client
  const sbView2 = createView("sidebar", {}, state);
  assert.equal(sbView2.windowLabelSync, sbView1.windowLabelSync, "remounted sidebar must reuse client._windowLabelSync");

  // Subsequent Herdr tab rename after remount syncs to Flock cleanly
  env.spaces[0].tabs[0] = { id: "tab-1", index: 1, name: "Billing UI", named: true, active: true };
  runMaintenanceTick(sbView2, env);
  await env.flushSpawns();
  assert.equal(env.hcCalls.length, 2);
  assert.deepEqual(env.hcCalls[1].args, ["label", "t1", "team.title=Billing UI"]);
  assert.equal(env.runCalls.length, 0);

  // Explicit Flock rename after remount pushes to Herdr and survives another remount without reverting
  const prevProps = env.props;
  env.props = {
    role: "overlay",
    overlayKind: "rename-terminal",
    overlay: "ov-rename-remount",
    target: { address: "t1", displayName: "Billing UI" },
  };
  const renameView = createView("overlay", env.props, state);
  renameView.overlayState.renameText = "Flock Override";
  terminalDialogsMod.submitRenameTerminal(renameView, env.createCx());
  await env.flushSpawns();
  env.props = prevProps;
  assert.equal(env.runCalls.length, 1);
  assert.equal(env.runCalls[0].cmd, "tab.rename");
  assert.deepEqual(env.runCalls[0].args, { id: "tab-1", name: "Flock Override" });

  const sbView3 = createView("sidebar", {}, state);
  runMaintenanceTick(sbView3, env);
  await env.flushSpawns();
  assert.equal(env.hcCalls.length, 3, "remount after Flock rename must not revert team.title to old Herdr tab");
});

test("13. resolveHerdrLabelTarget falls back to term.labels['herdr.tab'] / ['herdr.space'] with remote machine prefix qualification", () => {
  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const env = resetHerdrTestEnv({
    machines: [
      { name: null, layout: "ready" },
      { name: "dev-box-01", layout: "ready" },
    ],
    spaces: [
      {
        id: "s1",
        index: 1,
        name: "local-repo",
        named: false,
        folder: "/tmp/repo",
        machine: null,
        tabs: [{ id: "tab-7", index: 1, name: "Local Label Tab", named: true, active: true }],
      },
      {
        id: "dev-box-01/s9",
        index: 1,
        name: "remote-repo",
        named: false,
        folder: "/home/dev/repo",
        machine: "dev-box-01",
        tabs: [{ id: "dev-box-01/tab-2", index: 1, name: "Remote Label Tab", named: true, active: true }],
      },
    ],
    agents: [],
    panes: [],
    terminals: [
      {
        address: "t1",
        state: "live",
        name: "claude",
        program: { key: "claude", agent: true },
        labels: { "team.agent": "coder", "herdr.tab": "tab-7", "herdr.space": "s1" },
      },
      {
        address: "dev-box-01/t50",
        state: "live",
        name: "claude",
        program: { key: "claude", agent: true },
        labels: { "team.agent": "coder", "herdr.tab": "tab-2", "herdr.space": "s9" },
      },
    ],
  });

  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: idCtx,
    agentProfiles: [{ slug: "coder", display_name: "Coder Profile", role: "Implementer" }],
  });

  const cards = helpersMod.collectAgentCards(state, env.agents, env.terminals, null);
  const localCard = cards.find((c) => c.address === "t1");
  const remoteCard = cards.find((c) => c.address === "dev-box-01/t50");

  assert.equal(localCard.herdrTarget?.kind, "tab");
  assert.equal(localCard.herdrTarget?.id, "tab-7");
  assert.equal(localCard.displayName, "Local Label Tab");

  assert.equal(remoteCard.herdrTarget?.kind, "tab");
  assert.equal(remoteCard.herdrTarget?.id, "dev-box-01/tab-2");
  assert.equal(remoteCard.displayName, "Remote Label Tab");
});
