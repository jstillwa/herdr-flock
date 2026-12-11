import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  clientMod,
  sidebarMod,
  panelsMod,
  makeBaseIdentityCtx,
  makeBaseState,
  createView,
  renderWithGuard,
  findById,
  collectText,
  assertNonEchoTooltips,
} from "./_mod_test_helpers.mjs";

const restartLeadMod = await import("../herdr/mods/team/views/overlays/restart_lead.js");

async function flushMicrotasks(n = 25) {
  for (let i = 0; i < n; i += 1) {
    await Promise.resolve();
  }
}

function buildOrphanedEastOfWestFixture({ leadLive = false } = {}) {
  const leadAddr = "dev-box-01/t-lead-0";
  const leadCanon = "core:B-remote/t-lead-0";
  const repo = "/work/eastofwest";
  const profiles = [
    {
      slug: "planner-neon",
      display_name: "Planner Neon",
      role: "Planner (Neon)",
      harness: "claude",
      model: "opus",
      thinking: "medium",
      default_machine: "dev-box-01",
    },
    {
      slug: "coder",
      display_name: "Coder",
      role: "Implementer",
      harness: "codex",
      model: "gpt-5.3-codex",
      default_machine: "dev-box-01",
    },
  ];
  const children = [
    { addr: "dev-box-01/t-w1", canon: "core:B-remote/t-w1", runId: "run-w1", bead: "eow-1", status: "working" },
    { addr: "dev-box-01/t-w2", canon: "core:B-remote/t-w2", runId: "run-w2", bead: "eow-2", status: "working" },
    { addr: "dev-box-01/t-w3", canon: "core:B-remote/t-w3", runId: "run-w3", bead: "eow-3", status: "idle" },
  ];
  const agents = [
    ...(leadLive ? [{ address: leadAddr, status: "idle", space_name: "Planner Neon" }] : []),
    ...children.map((c, idx) => ({ address: c.addr, status: c.status, space_name: `Worker ${idx + 1}` })),
  ];
  const terminals = [
    {
      address: leadAddr,
      state: leadLive ? "live" : "finished",
      exit_code: leadLive ? null : 0,
      status: "idle",
      cwd: repo,
      labels: {
        "team.agent": "planner-neon",
        "team.lead": "1",
        "team.persistent": "1",
        "team.project": "eastofwest",
        "team.harness": "claude",
        "team.model": "opus",
        "team.thinking": "medium",
        "team.title": "EastOfWest Lead",
      },
    },
    ...children.map((c) => ({
      address: c.addr,
      state: "live",
      status: c.status,
      turn: 3,
      cwd: `/work/.herdr-worktrees/${c.bead}`,
      labels: {
        "team.agent": "coder",
        "team.persistent": "1",
        "team.parent": leadCanon,
        "team.bead": c.bead,
        "team.run": c.runId,
        "team.project": "eastofwest",
      },
    })),
  ];
  const runs = [
    {
      id: "run-lead-0",
      agent: "planner-neon",
      machine: "core:B-remote",
      repo,
      project: "eastofwest",
      terminal: leadCanon,
      status: leadLive ? "running" : "completed",
      exit_code: leadLive ? null : 0,
      harness: "claude",
      model: "opus",
      thinking: "medium",
      is_temp: false,
    },
    ...children.map((c) => ({
      id: c.runId,
      agent: "coder",
      machine: "core:B-remote",
      repo,
      worktree: `/work/.herdr-worktrees/${c.bead}`,
      bead_id: c.bead,
      lead_addr: leadCanon,
      project: "eastofwest",
      terminal: c.canon,
      status: "running",
      is_temp: false,
    })),
    // Already completed and aborted runs pointing to old lead MUST stay untouched
    {
      id: "run-old-completed",
      agent: "coder",
      machine: "core:B-remote",
      repo,
      bead_id: "eow-old-1",
      lead_addr: leadCanon,
      project: "eastofwest",
      terminal: "core:B-remote/t-old-1",
      status: "completed",
      is_temp: true,
    },
    {
      id: "run-old-aborted",
      agent: "coder",
      machine: "core:B-remote",
      repo,
      bead_id: "eow-old-2",
      lead_addr: leadCanon,
      project: "eastofwest",
      terminal: "core:B-remote/t-old-2",
      status: "aborted",
      is_temp: true,
    },
  ];
  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    agentProfiles: profiles,
    teams: [],
    runs,
    beads: children.map((c) => ({ id: c.bead, title: `Task ${c.bead}`, status: "in_progress", labels: ["project:eastofwest"] })),
  });
  return { leadAddr, leadCanon, repo, children, agents, terminals, state };
}

test("1. Orphaned team shows ORPHANED badge and one-click Restart lead in sidebar (never Working) and clears after restart", async () => {
  const { leadAddr, leadCanon, repo, children, agents, terminals, state } = buildOrphanedEastOfWestFixture({ leadLive: false });
  const newLeadAddr = "dev-box-01/t-lead-new";
  const newLeadCanon = "core:B-remote/t-lead-new";
  const hcCalls = [];
  const patchCalls = [];
  const cliCalls = [];

  const env = resetHerdrTestEnv({
    agents,
    terminals,
    hcImpl: async (args) => {
      hcCalls.push(args);
      if (args[0] === "ls" && args[1] === "--all") {
        return {
          code: 0,
          stdout: JSON.stringify({
            terminals: env.terminals.map((t) => ({ address: t.address, state: t.state })),
          }),
          stderr: "",
        };
      }
      if (args[0] === "get" && args[1] === newLeadAddr) {
        return { code: 0, stdout: JSON.stringify({ state: "live", status: "idle" }), stderr: "" };
      }
      return { code: 0, stdout: "{}", stderr: "" };
    },
  });

  const client = new clientMod.TeamClient();
  Object.assign(client.state, state);
  const hostCx = env.createCx();
  const bgLoopPromise = client._runBgLoop(hostCx);

  try {
    client.hubRequest = async (method, reqPath) => {
      if (method === "GET" && reqPath.startsWith("/runs")) {
        return { items: client.state.runs };
      }
      return {};
    };
    client.listHarnessModels = async () => ({ ok: true, data: { models: [] } });
    client.refreshHubAfterMutation = async () => {};
    client.updateRun = async (runId, patch) => {
      patchCalls.push({ runId, patch });
      const idx = client.state.runs.findIndex((r) => r.id === runId);
      if (idx >= 0) {
        client.state.runs[idx] = { ...client.state.runs[idx], ...patch };
        return client.state.runs[idx];
      }
      return { id: runId, ...patch };
    };
    client.runTeamCli = async (args) => {
      cliCalls.push(args);
      if (args[0] === "spawn" || args[0] === "resume") {
        const newLeadTerm = {
          address: newLeadAddr,
          state: "live",
          status: "idle",
          cwd: repo,
          labels: {
            "team.agent": "planner-neon",
            "team.lead": "1",
            "team.persistent": "1",
            "team.project": "eastofwest",
            "team.harness": "pi",
            "team.model": "anthropic/claude-sonnet-4-5",
            "team.thinking": "high",
            "team.title": "EastOfWest Lead",
          },
        };
        env.terminals.push(newLeadTerm);
        env.agents.push({ address: newLeadAddr, status: "idle", space_name: "EastOfWest Lead" });
        return {
          ok: true,
          code: 0,
          data: {
            terminal: newLeadCanon,
            run: {
              id: "run-lead-new",
              agent: "planner-neon",
              machine: "core:B-remote",
              repo,
              project: "eastofwest",
              terminal: newLeadCanon,
              status: "running",
              harness: "pi",
              model: "anthropic/claude-sonnet-4-5",
              thinking: "high",
              is_temp: false,
              bead_id: "",
              worktree: "",
            },
          },
        };
      }
      return { ok: true, code: 0, data: {} };
    };

    // 1a. Sidebar displays ORPHANED lead card + Restart lead button + nested children, and NEVER shows Working on the orphaned lead
    const sbView = createView("sidebar", {}, client.state, { clientInstance: client });
    const sbTree = renderWithGuard(env, () =>
      sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, client.snapshot()),
    );
    assertNonEchoTooltips(sbTree, "sidebar-orphaned");

    const orphanCard = findById(sbTree, `team-agent-card-${leadAddr}`);
    assert.ok(orphanCard, "expected orphaned lead card in sidebar");
    assert.equal(orphanCard._children.length, 2, "orphaned lead card must be strictly 2 lines");
    const orphanBadge = findById(sbTree, `team-orphan-badge-${leadAddr}`);
    assert.ok(orphanBadge, "expected visible ORPHANED badge");
    assert.deepEqual(collectText(orphanBadge), ["ORPHANED"]);
    const orphanCardText = collectText(orphanCard).join(" | ");
    assert.ok(!orphanCardText.includes("Working"), `orphaned team header must NOT show 'Working': ${orphanCardText}`);
    assert.ok(orphanCardText.includes("Lead exited (code 0)"), `expected exit summary: ${orphanCardText}`);
    for (const c of children) {
      assert.ok(findById(sbTree, `team-agent-tree-row-${c.addr}`), `expected ${c.addr} nested under orphaned lead`);
    }

    // 1b. Clicking Restart lead opens restart-lead overlay with profile, project, repo, machine, and live children
    const restartBtn = findById(sbTree, `team-orphan-restart-${leadAddr}`);
    assert.ok(restartBtn?._handlers?.click, "expected one-click Restart lead button");
    restartBtn._handlers.click({}, env.createCx());
    assert.equal(env.openOverlayCalls.length, 1);
    assert.equal(env.openOverlayCalls[0].props.overlayKind, "restart-lead");

    const ovProps = { ...env.openOverlayCalls[0].props, overlay: "ov-restart-1" };
    env.props = ovProps;
    const ovView = createView("overlay", ovProps, client.state, { clientInstance: client });
    const ovTree1 = renderWithGuard(env, () =>
      panelsMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
    );
    assertNonEchoTooltips(ovTree1, "restart-lead-overlay");
    assert.equal(env.setValueCallsDuringRender, 0, "zero render set_value()");

    const summaryText = collectText(findById(ovTree1, "ov-restart-lead-children-summary")).join(" ");
    assert.ok(summaryText.includes("3 live members"), `expected 3 live members summary, got ${summaryText}`);

    assert.equal(ovView.overlayState.resumeConversation, true, "claude orphaned lead defaults resumeConversation=true");
    const resumeRow = findById(ovTree1, "ov-restart-lead-resume");
    assert.ok(resumeRow?._handlers?.click, "expected Resume prior conversation checkbox");
    assert.ok(collectText(resumeRow).join(" ").includes("Resume prior conversation"));

    // 1c. Switch harness to pi + model + thinking
    const piBtn = findById(ovTree1, "ov-restart-lead-harness-pi");
    assert.ok(piBtn?._handlers?.click);
    piBtn._handlers.click({}, env.createCx());
    assert.equal(ovView.overlayState.harness, "pi");
    ovView.overlayState.model = "anthropic/claude-sonnet-4-5";
    ovView.overlayState.modelInput.set_value("anthropic/claude-sonnet-4-5");
    ovView.overlayState.thinking = "high";

    const ovTree2 = renderWithGuard(env, () =>
      panelsMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
    );
    const submitBtn = findById(ovTree2, "ov-restart-lead-submit");
    assert.ok(submitBtn?._handlers?.click);
    submitBtn._handlers.click({}, env.createCx());
    await flushMicrotasks();
    await env.flushSpawns();

    // Verify ONE resume call, no duplicate spawns, harness overrides applied
    const resumeCalls = cliCalls.filter((c) => c[0] === "resume");
    assert.equal(resumeCalls.length, 1, "must invoke team resume strictly ONCE when checkbox is checked");
    assert.equal(cliCalls.filter((c) => c[0] === "spawn").length, 0);
    assert.equal(cliCalls.filter((c) => c[0] === "stop").length, 0);
    const rs = resumeCalls[0];
    assert.equal(rs[1], leadCanon);
    assert.equal(rs[rs.indexOf("--on") + 1], "dev-box-01");
    assert.equal(rs[rs.indexOf("--repo") + 1], repo);
    assert.equal(rs[rs.indexOf("--override-harness") + 1], "pi");
    assert.equal(rs[rs.indexOf("--override-model") + 1], "anthropic/claude-sonnet-4-5");
    assert.equal(rs[rs.indexOf("--override-thinking") + 1], "high");
    assert.ok(!rs.some((a) => a.startsWith("eow-")), "restarted lead must NOT copy bead bindings");

    // Verify N=3 live children relabeled via hc label and N=3 active run rows updated via PATCH /runs/{id}
    const labelCalls = hcCalls.filter((c) => c[0] === "label");
    assert.equal(labelCalls.length, 3);
    for (const c of children) {
      assert.ok(
        labelCalls.some((args) => args[1] === c.addr && args[2] === `team.parent=${newLeadCanon}`),
        `expected hc label team.parent=${newLeadCanon} on ${c.addr}`,
      );
      const term = env.terminals.find((t) => t.address === c.addr);
      term.labels["team.parent"] = newLeadCanon;
    }
    assert.deepEqual(
      patchCalls.map((p) => p.runId).sort(),
      ["run-w1", "run-w2", "run-w3"],
    );
    assert.ok(patchCalls.every((p) => p.patch.lead_addr === newLeadCanon));

    // Verify completed and aborted runs were NOT touched
    assert.equal(client.state.runs.find((r) => r.id === "run-old-completed").lead_addr, leadCanon);
    assert.equal(client.state.runs.find((r) => r.id === "run-old-aborted").lead_addr, leadCanon);

    // 1d. Re-render sidebar: orphaned state is cleared and children nest under new live lead
    const sbTreeAfter = renderWithGuard(env, () =>
      sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, client.snapshot()),
    );
    assert.equal(findById(sbTreeAfter, `team-orphan-badge-${leadAddr}`), null, "orphaned badge must clear after restart");
    assert.equal(findById(sbTreeAfter, `team-orphan-restart-${leadAddr}`), null);
    assert.ok(findById(sbTreeAfter, `team-agent-card-${newLeadAddr}`), "new live lead card must appear");
    for (const c of children) {
      assert.ok(findById(sbTreeAfter, `team-agent-tree-row-${c.addr}`), `expected ${c.addr} nested under new live lead`);
    }
  } finally {
    client.stopBgLoop();
    await bgLoopPromise;
  }
});

test("2. reparentLiveChildrenToLead is idempotent, skips exited members, and preserves completed/aborted runs", async () => {
  const { leadCanon, children, terminals, state } = buildOrphanedEastOfWestFixture({ leadLive: false });
  const newLeadCanon = "core:B-remote/t-lead-new";
  // Simulate member #2 (t-w2) having exited meanwhile (not live in fresh hc ls)
  const freshTerminals = terminals.map((t) =>
    t.address === "dev-box-01/t-w2" ? { address: t.address, state: "finished" } : { address: t.address, state: t.state },
  );
  // Also simulate member #3 (t-w3) exiting right as hc label runs
  const hcCalls = [];
  const patchCalls = [];
  const client = new clientMod.TeamClient();
  Object.assign(client.state, state);
  client.hubRequest = async (method, reqPath) => {
    if (method === "GET" && reqPath.startsWith("/runs")) {
      return { items: client.state.runs };
    }
    return {};
  };
  client.updateRun = async (runId, patch) => {
    patchCalls.push({ runId, patch });
    const idx = client.state.runs.findIndex((r) => r.id === runId);
    if (idx >= 0) {
      client.state.runs[idx] = { ...client.state.runs[idx], ...patch };
      return client.state.runs[idx];
    }
    return { id: runId, ...patch };
  };

  const runHcMock = async (args) => {
    hcCalls.push(args);
    if (args[0] === "ls") {
      return { code: 0, stdout: JSON.stringify({ terminals: freshTerminals }), stderr: "" };
    }
    if (args[0] === "label" && args[1] === "dev-box-01/t-w3") {
      return { code: 1, stdout: "", stderr: "terminal dev-box-01/t-w3 exited" };
    }
    if (args[0] === "label" && args[1] === "dev-box-01/t-w1") {
      const term = terminals.find((t) => t.address === "dev-box-01/t-w1");
      term.labels["team.parent"] = newLeadCanon;
    }
    return { code: 0, stdout: "{}", stderr: "" };
  };

  const res1 = await restartLeadMod.reparentLiveChildrenToLead({
    client,
    oldLeadTargets: [leadCanon],
    newLeadAddr: newLeadCanon,
    allTerminals: terminals,
    runHcFn: runHcMock,
  });

  // Only t-w1 succeeded; t-w2 (exited before ls) and t-w3 (exited during label) were skipped cleanly
  assert.deepEqual(res1.reparentedTerminals, ["core:B-remote/t-w1"]);
  assert.deepEqual(res1.reparentedRuns, ["run-w1"]);
  assert.equal(res1.skippedExited.sort().join(","), "core:B-remote/t-w2,core:B-remote/t-w3");
  assert.deepEqual(res1.errors, []);
  assert.deepEqual(patchCalls.map((p) => p.runId), ["run-w1"]);
  assert.equal(client.state.runs.find((r) => r.id === "run-old-completed").lead_addr, leadCanon);
  assert.equal(client.state.runs.find((r) => r.id === "run-old-aborted").lead_addr, leadCanon);

  // Second run on t-w1 (already reparented; t-w2/t-w3 finished in terminals & fresh hc ls) is completely idempotent
  terminals.find((t) => t.address === "dev-box-01/t-w2").state = "finished";
  terminals.find((t) => t.address === "dev-box-01/t-w3").state = "finished";
  freshTerminals.find((t) => t.address === "dev-box-01/t-w3").state = "finished";
  hcCalls.length = 0;
  patchCalls.length = 0;
  const res2 = await restartLeadMod.reparentLiveChildrenToLead({
    client,
    oldLeadTargets: [leadCanon],
    newLeadAddr: newLeadCanon,
    allTerminals: terminals,
    runHcFn: runHcMock,
  });
  assert.deepEqual(res2.reparentedTerminals, []);
  assert.deepEqual(res2.reparentedRuns, []);
  assert.equal(hcCalls.filter((c) => c[0] === "label").length, 0);
  assert.equal(patchCalls.length, 0);
});

test("3. Live lead card right-click offers Restart lead..., stops old lead only after new lead succeeds, and aborts cleanly on crash", async () => {
  const { leadAddr, leadCanon, repo, agents, terminals, state } = buildOrphanedEastOfWestFixture({ leadLive: true });
  const env = resetHerdrTestEnv({
    agents,
    terminals,
    hcImpl: async (args) => {
      if (args[0] === "ls" && args[1] === "--all") {
        return {
          code: 0,
          stdout: JSON.stringify({ terminals: env.terminals.map((t) => ({ address: t.address, state: t.state })) }),
          stderr: "",
        };
      }
      if (args[0] === "get" && args[1] === "dev-box-01/t-lead-crashed") {
        return { code: 0, stdout: JSON.stringify({ state: "finished", exit_code: 1 }), stderr: "" };
      }
      if (args[0] === "get" && args[1] === "dev-box-01/t-lead-2") {
        return { code: 0, stdout: JSON.stringify({ state: "live", status: "idle" }), stderr: "" };
      }
      return { code: 0, stdout: "{}", stderr: "" };
    },
  });

  const client = new clientMod.TeamClient();
  Object.assign(client.state, state);
  const hostCx = env.createCx();
  const bgLoopPromise = client._runBgLoop(hostCx);

  try {
    const cliCalls = [];
    const patchCalls = [];
    let spawnBehavior = "crash";
    client.hubRequest = async (method, reqPath) => {
      if (method === "GET" && reqPath.startsWith("/runs")) {
        return { items: client.state.runs };
      }
      return {};
    };
    client.listHarnessModels = async () => ({ ok: true, data: { models: [] } });
    client.refreshHubAfterMutation = async () => {};
    client.updateRun = async (runId, patch) => {
      patchCalls.push({ runId, patch });
      return { id: runId, ...patch };
    };
    client.runTeamCli = async (args) => {
      cliCalls.push(args);
      if (args[0] === "spawn") {
        const addr = spawnBehavior === "crash" ? "core:B-remote/t-lead-crashed" : "core:B-remote/t-lead-2";
        return {
          ok: true,
          code: 0,
          data: { terminal: addr, run: { id: "run-lead-2", terminal: addr, agent: "planner-neon" } },
        };
      }
      return { ok: true, code: 0, data: {} };
    };

    const sbView = createView("sidebar", {}, client.state, { clientInstance: client });
    const sbTree = renderWithGuard(env, () =>
      sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, client.snapshot()),
    );
    const liveLeadCard = findById(sbTree, `team-agent-card-${leadAddr}`);
    assert.ok(liveLeadCard);
    assert.equal(findById(sbTree, `team-orphan-badge-${leadAddr}`), null, "live lead must not show ORPHANED badge");
    liveLeadCard._handlers["mouse_down:right"]({}, env.createCx());
    assert.equal(env.openOverlayCalls.length, 1);

    const menuProps = { ...env.openOverlayCalls[0].props, overlay: "ov-live-lead-menu" };
    env.props = menuProps;
    const menuView = createView("overlay", menuProps, client.state, { clientInstance: client });
    const menuTree = renderWithGuard(env, () =>
      panelsMod.renderOverlay(menuView, env.createCx(), env.theme, client.snapshot()),
    );
    const restartRow = findById(menuTree, "ov-agent-menu-restart-lead");
    assert.ok(restartRow?._handlers?.click, "Restart lead... must appear in live lead right-click menu");

    restartRow._handlers.click({}, env.createCx());
    assert.equal(env.openOverlayCalls.length, 2);
    assert.equal(env.openOverlayCalls[1].props.overlayKind, "restart-lead");

    // 3a. Crashed new lead does NOT re-parent children or stop old live lead
    const ovProps = { ...env.openOverlayCalls[1].props, overlay: "ov-restart-live" };
    env.props = ovProps;
    const ovView = createView("overlay", ovProps, client.state, { clientInstance: client });
    const ovTree0 = renderWithGuard(env, () =>
      panelsMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
    );
    assert.equal(ovView.overlayState.resumeConversation, true);
    // Toggle Resume prior conversation OFF to test fresh spawn + delayed stop path
    findById(ovTree0, "ov-restart-lead-resume")._handlers.click({}, env.createCx());
    assert.equal(ovView.overlayState.resumeConversation, false);
    const ovTree = renderWithGuard(env, () =>
      panelsMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
    );
    findById(ovTree, "ov-restart-lead-submit")._handlers.click({}, env.createCx());
    await flushMicrotasks();
    await env.flushSpawns();
    assert.equal(patchCalls.length, 0, "crashed new lead must not re-parent runs");
    assert.equal(cliCalls.filter((c) => c[0] === "stop").length, 0, "crashed new lead must not stop old live lead");

    // 3b. Successful new lead re-parents children AND stops old live lead
    spawnBehavior = "ok";
    cliCalls.length = 0;
    findById(ovTree, "ov-restart-lead-submit")._handlers.click({}, env.createCx());
    await flushMicrotasks();
    await env.flushSpawns();
    assert.equal(patchCalls.length, 3);
    assert.equal(cliCalls.filter((c) => c[0] === "spawn").length, 1);
    assert.ok(
      cliCalls.some((c) => c[0] === "stop" && c[1] === "run-lead-0"),
      `expected team stop for old live lead, got ${JSON.stringify(cliCalls)}`,
    );
  } finally {
    client.stopBgLoop();
    await bgLoopPromise;
  }
});

test("4. Resume prior conversation checkbox defaults by harness and toggles between team resume and team spawn", async () => {
  const { leadAddr, leadCanon, repo, agents, terminals, state } = buildOrphanedEastOfWestFixture({ leadLive: true });
  const env = resetHerdrTestEnv({
    agents,
    terminals,
    hcImpl: async (args) => {
      if (args[0] === "ls" && args[1] === "--all") {
        return {
          code: 0,
          stdout: JSON.stringify({ terminals: env.terminals.map((t) => ({ address: t.address, state: t.state })) }),
          stderr: "",
        };
      }
      if (args[0] === "get" && args[1] === "dev-box-01/t-lead-resumed") {
        return { code: 0, stdout: JSON.stringify({ state: "live", status: "idle" }), stderr: "" };
      }
      return { code: 0, stdout: "{}", stderr: "" };
    },
  });

  // 4a. Default checks for supported vs non-recoverable harnesses
  for (const h of ["claude", "pi", "codex", "agy"]) {
    assert.equal(
      restartLeadMod.hasRecoverableSessionForRestart({ address: leadAddr, canonicalAddress: leadCanon, harness: h }),
      true,
      `expected ${h} to default resumeConversation=true`,
    );
  }
  assert.equal(
    restartLeadMod.hasRecoverableSessionForRestart({ address: leadAddr, canonicalAddress: leadCanon, harness: "opencode" }),
    false,
  );
  assert.equal(
    restartLeadMod.hasRecoverableSessionForRestart({ address: "", canonicalAddress: "", harness: "claude" }),
    false,
  );

  const client = new clientMod.TeamClient();
  Object.assign(client.state, state);
  const hostCx = env.createCx();
  const bgLoopPromise = client._runBgLoop(hostCx);

  try {
    const cliCalls = [];
    client.hubRequest = async (method, reqPath) => {
      if (method === "GET" && reqPath.startsWith("/runs")) {
        return { items: client.state.runs };
      }
      return {};
    };
    client.listHarnessModels = async () => ({ ok: true, data: { models: [] } });
    client.refreshHubAfterMutation = async () => {};
    client.updateRun = async (runId, patch) => ({ id: runId, ...patch });
    client.runTeamCli = async (args) => {
      cliCalls.push(args);
      return {
        ok: true,
        code: 0,
        data: {
          terminal: "core:B-remote/t-lead-resumed",
          run: { id: "run-lead-resumed", terminal: "core:B-remote/t-lead-resumed", agent: "planner-neon" },
        },
      };
    };

    const ovProps = {
      role: "overlay",
      overlayKind: "restart-lead",
      overlay: "ov-toggle-1",
      target: {
        address: leadAddr,
        canonicalAddress: leadCanon,
        agentSlug: "planner-neon",
        displayName: "EastOfWest Lead",
        machine: "dev-box-01",
        repo,
        project: "eastofwest",
        harness: "claude",
        model: "opus",
        thinking: "medium",
        runId: "run-lead-0",
        isLead: true,
        isOrphanedLead: false,
      },
      teamChildren: [],
    };
    env.props = ovProps;
    const ovView = createView("overlay", ovProps, client.state, { clientInstance: client });
    const treeDefault = renderWithGuard(env, () =>
      panelsMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
    );
    assertNonEchoTooltips(treeDefault, "restart-lead-resume-default");
    assert.equal(ovView.overlayState.resumeConversation, true);
    assert.deepEqual(collectText(findById(treeDefault, "ov-restart-lead-submit")), ["Resume Lead"]);
    assert.deepEqual(
      collectText(findById(treeDefault, "ov-restart-lead-context-subtext")),
      ["Resumes the prior conversation in place, preserves bead binding, and retargets queued messages and questions."],
    );

    // Toggle OFF -> switches to Restart Lead (spawn)
    findById(treeDefault, "ov-restart-lead-resume")._handlers.click({}, env.createCx());
    assert.equal(ovView.overlayState.resumeConversation, false);
    const treeUnchecked = renderWithGuard(env, () =>
      panelsMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
    );
    assert.deepEqual(collectText(findById(treeUnchecked, "ov-restart-lead-submit")), ["Restart Lead"]);
    assert.deepEqual(
      collectText(findById(treeUnchecked, "ov-restart-lead-context-subtext")),
      ["Bead, run, and worktree bindings are not copied to the restarted lead."],
    );
    const spawnArgs = restartLeadMod.buildRestartLeadSpawnArgs(ovView.overlayState, client.snapshot());
    assert.equal(spawnArgs[0], "spawn");

    // Toggle back ON -> switches to Resume Lead (resume) and submit calls `team resume` without redundant `team stop`
    findById(treeUnchecked, "ov-restart-lead-resume")._handlers.click({}, env.createCx());
    assert.equal(ovView.overlayState.resumeConversation, true);
    const treeChecked = renderWithGuard(env, () =>
      panelsMod.renderOverlay(ovView, env.createCx(), env.theme, client.snapshot()),
    );
    assert.deepEqual(
      collectText(findById(treeChecked, "ov-restart-lead-context-subtext")),
      ["Resumes the prior conversation in place, preserves bead binding, and retargets queued messages and questions."],
    );
    findById(treeChecked, "ov-restart-lead-submit")._handlers.click({}, env.createCx());
    await flushMicrotasks();
    await env.flushSpawns();

    // Missing targetAddr disables Resume checkbox cleanly with explicit hint and no click handler
    const noTargetProps = {
      ...ovProps,
      overlay: "ov-toggle-no-target",
      target: { ...ovProps.target, address: "", canonicalAddress: "", runId: "" },
    };
    env.props = noTargetProps;
    const noTargetView = createView("overlay", noTargetProps, client.state, { clientInstance: client });
    const treeNoTarget = renderWithGuard(env, () =>
      panelsMod.renderOverlay(noTargetView, env.createCx(), env.theme, client.snapshot()),
    );
    assertNonEchoTooltips(treeNoTarget, "restart-lead-no-target");
    const disabledResumeRow = findById(treeNoTarget, "ov-restart-lead-resume");
    assert.equal(disabledResumeRow?._handlers?.click, undefined);
    assert.deepEqual(
      collectText(findById(treeNoTarget, "ov-restart-lead-resume-hint")),
      ["No prior lead session address available to resume"],
    );
    assert.deepEqual(
      collectText(findById(treeNoTarget, "ov-restart-lead-context-subtext")),
      ["Bead, run, and worktree bindings are not copied to the restarted lead."],
    );

    assert.equal(cliCalls.filter((c) => c[0] === "resume").length, 1);
    assert.equal(cliCalls.filter((c) => c[0] === "spawn").length, 0);
    assert.equal(cliCalls.filter((c) => c[0] === "stop").length, 0);
    const resumeCmd = cliCalls.find((c) => c[0] === "resume");
    assert.equal(resumeCmd[1], leadCanon);
    assert.equal(resumeCmd[resumeCmd.indexOf("--on") + 1], "dev-box-01");
    assert.equal(resumeCmd[resumeCmd.indexOf("--repo") + 1], repo);
  } finally {
    client.stopBgLoop();
    await bgLoopPromise;
  }
});
