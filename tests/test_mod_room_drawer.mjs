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

test("11. Room drawer renders unlinked state for plain pi terminal without profile fallback", () => {
  const env = resetHerdrTestEnv({
    focused: { terminal: "local/t99" },
    terminals: [
      {
        address: "local/t99",
        state: "live",
        name: "pi",
        program: { key: "pi", name: "pi", agent: true },
        labels: {},
      },
    ],
  });
  env.sharedMap.set("team.drawerTab", "agent");

  const state = makeBaseState({
    agentProfiles: [
      { slug: "lotte", display_name: "Lotte", harness: "claude", model: "sonnet", role: "Worker" },
    ],
  });
  const view = createView("room-drawer", {}, state);
  const tree = renderWithGuard(env, () => roomMod.renderRoomDrawer(view, env.createCx(), env.theme, state));

  assert.ok(findById(tree, "room-drawer-agent-unlinked-pane"), "expected unlinked pane");
  assert.equal(findById(tree, "room-drawer-agent-linked-pane"), null);
  assert.equal(findById(tree, "room-drawer-agent-linked-banner"), null);

  const text = collectText(tree).join("\n");
  assert.ok(text.includes("This terminal is not linked to a saved agent profile yet."));
  assert.ok(!text.includes("Profile 'pi' was not found"));

  // Missing explicit team.agent label SHOULD report that specific slug missing
  env.terminals[0].labels = { "team.agent": "ghost" };
  const tree2 = renderWithGuard(env, () => roomMod.renderRoomDrawer(view, env.createCx(), env.theme, state));
  const text2 = collectText(tree2).join("\n");
  assert.ok(text2.includes("Profile 'ghost' was not found in agents/."));
});

test("42. Cross-Harness 6-State Agent Status: Lead Flock rollup, pi/claude subagents, bg jobs, waiting_bead vs review/closed, Room header spinner, collapsed Lead badge, and missing activity feature resilience with zero render set_value()", async () => {
  const leadAddr = "dev-box-01/t200";
  const w1Addr = "dev-box-01/t201";
  const w2Addr = "dev-box-01/t202";
  const piAddr = "local/t203";
  const bgAddr = "dev-box-01/t204";
  const beadWorkerAddr = "dev-box-01/t205";

  const env = resetHerdrTestEnv({
    agents: [
      { address: leadAddr, status: "done", space_name: "Michael" },
      { address: w1Addr, status: "working", space_name: "Ilsa" },
      { address: w2Addr, status: "working", space_name: "Greta" },
      { address: piAddr, status: "idle", space_name: "PiSolo" },
      { address: bgAddr, status: "done", space_name: "BgWorker" },
      { address: beadWorkerAddr, status: "done", space_name: "BeadWorker" },
    ],
    terminals: [
      {
        address: leadAddr,
        state: "live",
        status: "done",
        turn: 10,
        labels: { "team.agent": "michael", "team.lead": "1", "team.title": "Michael", "team.project": "herdr" },
      },
      {
        address: w1Addr,
        state: "live",
        status: "working",
        turn: 2,
        labels: { "team.agent": "ilsa", "team.parent": leadAddr, "team.title": "Ilsa", "team.project": "herdr" },
      },
      {
        address: w2Addr,
        state: "live",
        status: "working",
        turn: 3,
        labels: { "team.agent": "greta", "team.parent": leadAddr, "team.title": "Greta", "team.project": "herdr" },
      },
      {
        address: piAddr,
        state: "live",
        status: "idle",
        turn: 4,
        program: { key: "pi", name: "Pi", agent: true },
        labels: { "team.title": "PiSolo" },
      },
      {
        address: bgAddr,
        state: "live",
        status: "done",
        turn: 5,
        program: { key: "claude", name: "Claude", agent: true },
        labels: { "team.title": "BgWorker" },
      },
      {
        address: beadWorkerAddr,
        state: "live",
        status: "done",
        turn: 6,
        labels: { "team.agent": "konrad", "team.bead": "b-open", "team.title": "BeadWorker" },
      },
    ],
  });

  const openBead = { id: "b-open", title: "Active bead", status: "in_progress", labels: [] };
  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    beads: [openBead],
    agentProfiles: [
      { slug: "michael", display_name: "Michael", role: "Orchestrator" },
      { slug: "ilsa", display_name: "Ilsa", role: "Implementer" },
      { slug: "greta", display_name: "Greta", role: "Reviewer" },
      { slug: "konrad", display_name: "Konrad", role: "Tester" },
    ],
    terminalActivity: {
      "core:A-local/t203": { subagents: 1, bg_jobs: 0, summary: "pi subagent", sources: ["pi_subagents"] },
      "core:B-remote/t204": { subagents: 0, bg_jobs: 1, summary: "procs: pytest", sources: ["os_ps"] },
    },
  });

  const sbView = createView("sidebar", {}, state);
  const sbTree = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );

  // 1) Lead with oscStatus="done" + 2 working Flock children -> Subagents (2) with accent spinner
  const leadCard = findById(sbTree, `team-agent-card-${leadAddr}`);
  assert.ok(leadCard);
  const leadTexts = collectText(leadCard);
  assert.ok(leadTexts.includes("Subagents (2)"), `Expected Subagents (2), got: ${JSON.stringify(leadTexts)}`);
  assert.ok(!leadTexts.includes("Done (unread)"), "Lead must NOT show Done (unread) while Flock workers are working");

  // Room header on Lead also renders Subagents (2) with spinner
  env.focused = { agent: leadAddr, terminal: leadAddr };
  const rmView = createView("room-header", {}, state);
  const rmTree = renderWithGuard(env, () =>
    roomMod.renderRoomHeader(rmView, env.createCx(), env.theme, state),
  );
  const rmPill = findById(rmTree, "room-hdr-status-pill");
  assert.ok(rmPill);
  assert.ok(collectText(rmPill).includes("Subagents (2)"));
  const hasSpinner = rmPill._children.some((c) => c?.tag === "svg");
  assert.equal(hasSpinner, true, "Room header Subagents pill should include spinner");

  // 2) Standalone agent with oscStatus="idle" + terminalActivity subagents: 1 -> Subagents (1)
  const piCard = findById(sbTree, `team-agent-card-${piAddr}`);
  assert.ok(piCard);
  assert.ok(collectText(piCard).includes("Subagents (1)"));

  // 3) Standalone agent with oscStatus="done" + bg_jobs: 1 -> Working (bg)
  const bgCard = findById(sbTree, `team-agent-card-${bgAddr}`);
  assert.ok(bgCard);
  assert.ok(collectText(bgCard).includes("Working (bg)"));

  // 4) Worker with oscStatus="done", 0 subagents, and open in_progress bead -> Waiting
  const beadCard = findById(sbTree, `team-agent-card-${beadWorkerAddr}`);
  assert.ok(beadCard);
  assert.ok(collectText(beadCard).includes("Waiting"));
  assert.ok(!collectText(beadCard).includes("Done (unread)"));

  // Once bead gets "review" label -> Done (unread)
  state.beads[0] = { ...openBead, labels: ["review"] };
  const sbReviewTree = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  assert.ok(collectText(findById(sbReviewTree, `team-agent-card-${beadWorkerAddr}`)).includes("Done (unread)"));

  // Once bead is "closed" -> Done (unread)
  state.beads[0] = { ...openBead, status: "closed", labels: [] };
  const sbClosedTree = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  assert.ok(collectText(findById(sbClosedTree, `team-agent-card-${beadWorkerAddr}`)).includes("Done (unread)"));

  // 5) Collapsed Lead summary includes subagents children alongside working children
  env.agents[1].status = "idle";
  env.terminals[1].status = "idle";
  env.agents[2].status = "idle";
  env.terminals[2].status = "idle";
  state.terminalActivity["core:B-remote/t201"] = { subagents: 1, bg_jobs: 0, summary: "pi subagent" };
  env.sharedMap.set("team.collapsedLeads", [leadAddr]);
  const sbCollapsedTree = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  const collapsedToggle = findById(sbCollapsedTree, `team-lead-toggle-${leadAddr}`);
  assert.ok(collapsedToggle);
  assert.deepEqual(collectText(collapsedToggle), ["> 2"]);
  const toggleColor = collapsedToggle._calls.find(([m]) => m === "text_color")?.[1]?.[0];
  assert.equal(toggleColor, env.theme.ansi6 || env.theme.accent);
  const toggleTip = collapsedToggle._calls.find(([m]) => m === "tooltip")?.[1]?.[0] || "";
  assert.ok(toggleTip.includes("1 subagents"), `expected subagents breakdown in tooltip, got ${toggleTip}`);
  assert.ok(toggleTip.includes("Expand team workers"));

  // 6) refreshAll clears terminalActivity cleanly when snapshot lacks 'activity' feature
  const origFetch = globalThis.fetch;
  try {
    const client = new clientMod.TeamClient();
    client.configLoaded = true;
    client.bdToken = "bd-tok";
    client.hubToken = "hub-tok";
    client.state.terminalActivity = { stale: { subagents: 2 } };

    globalThis.fetch = async (url) => {
      const u = String(url);
      if (u.includes("/snapshot")) {
        return {
          ok: true,
          status: 200,
          async text() {
            return JSON.stringify({
              revision: 1,
              api_version: 1,
              features: ["snapshot"],
              activity: { ignored: { subagents: 3 } },
            });
          },
        };
      }
      if (u.includes("/v0/beads/issues")) {
        return { ok: true, status: 200, async text() { return JSON.stringify({ items: [], has_more: false }); } };
      }
      if (u.includes("/v0/beads/context")) {
        return { ok: true, status: 200, async text() { return JSON.stringify({ backend: "dolt", database: "herdr" }); } };
      }
      return { ok: true, status: 200, async text() { return JSON.stringify({ items: [] }); } };
    };

    await client.refreshAll(true);
    assert.equal(client.state.hubOnline, true, "missing activity feature must NOT mark hubOnline = false");
    assert.equal(client.state.offlineReason, "");
    assert.deepEqual(client.state.terminalActivity, {});
    assert.equal(client.hasFeature("activity"), false);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("42b. Completed temp worker with lingering background shell does not show Working or roll up into Lead Subagents (N); active worker with bg shell shows Working (bg)", () => {
  const leadAddr = "dev-box-01/t300";
  const completedBgAddr = "dev-box-01/t301";
  const completedTurnAddr = "dev-box-01/t302";
  const activeBgAddr = "dev-box-01/t303";

  const env = resetHerdrTestEnv({
    agents: [
      { address: leadAddr, status: "done", space_name: "Chonkie" },
      { address: completedBgAddr, status: "working", space_name: "LintFixer" },
      { address: completedTurnAddr, status: "working", space_name: "FinishingTemp" },
      { address: activeBgAddr, status: "working", space_name: "ActiveBg" },
    ],
    terminals: [
      {
        address: leadAddr,
        state: "live",
        status: "done",
        turn: 112,
        labels: { "team.agent": "planner-neon", "team.lead": "1", "team.persistent": "1", "team.title": "Chonkie", "team.project": "chonkie" },
      },
      {
        address: completedBgAddr,
        state: "live",
        status: "working",
        report: { app: "claude-code", state: "working", msg: "1 shell still running" },
        turn: 0,
        labels: { "team.agent": "lint-fixer", "team.parent": leadAddr, "team.bead": "herdr-n79z", "team.run": "run-n79z", "team.temp": "1", "team.project": "chonkie" },
      },
      {
        address: completedTurnAddr,
        state: "live",
        status: "working",
        turn: 0,
        labels: { "team.agent": "implementer", "team.parent": leadAddr, "team.bead": "herdr-done2", "team.run": "run-done2", "team.temp": "1", "team.project": "chonkie" },
      },
      {
        address: activeBgAddr,
        state: "live",
        status: "working",
        report: { app: "claude-code", state: "working", msg: "2 shells still running" },
        turn: 3,
        labels: { "team.agent": "test-engineer", "team.parent": leadAddr, "team.bead": "herdr-open", "team.run": "run-open", "team.temp": "1", "team.project": "chonkie" },
      },
    ],
  });

  const baseRuns = [
    { id: "run-n79z", bead_id: "herdr-n79z", agent: "lint-fixer", machine: "core:B-remote", terminal: "core:B-remote/t301", lead_addr: "core:B-remote/t300", status: "completed", outcome: "review", is_temp: true, project: "chonkie" },
    { id: "run-done2", bead_id: "herdr-done2", agent: "implementer", machine: "core:B-remote", terminal: "core:B-remote/t302", lead_addr: "core:B-remote/t300", status: "completed", outcome: "done", is_temp: true, project: "chonkie" },
    { id: "run-open", bead_id: "herdr-open", agent: "test-engineer", machine: "core:B-remote", terminal: "core:B-remote/t303", lead_addr: "core:B-remote/t300", status: "running", outcome: null, is_temp: true, project: "chonkie" },
  ];
  const state = makeBaseState({
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    beads: [
      { id: "herdr-n79z", title: "CVE fix", status: "closed", labels: ["project:chonkie"] },
      { id: "herdr-done2", title: "Finished bead", status: "closed", labels: ["project:chonkie"] },
      { id: "herdr-open", title: "Running test suite", status: "in_progress", labels: ["project:chonkie"] },
    ],
    runs: baseRuns,
    agentProfiles: [
      { slug: "planner-neon", display_name: "Planner Neon", role: "Orchestrator" },
      { slug: "lint-fixer", display_name: "Lint Fixer", role: "Lint Fixer" },
      { slug: "implementer", display_name: "Implementer", role: "Implementer" },
      { slug: "test-engineer", display_name: "Test Engineer", role: "Test Engineer" },
    ],
  });

  const sbView = createView("sidebar", {}, state);
  const sbTree = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );

  // 1) Completed temp worker with "1 shell still running" must NOT show Working; renders Done (unread)
  const completedBgCard = findById(sbTree, `team-agent-card-${completedBgAddr}`);
  assert.ok(completedBgCard);
  const completedBgTexts = collectText(completedBgCard);
  assert.ok(completedBgTexts.includes("Done (unread)"), `Expected Done (unread) for completed bg-shell temp worker, got: ${JSON.stringify(completedBgTexts)}`);
  assert.ok(!completedBgTexts.includes("Working"), `Completed bg-shell temp worker must NOT show Working, got: ${JSON.stringify(completedBgTexts)}`);

  // 2) Active temp worker with "2 shells still running" shows Working (bg), NOT Working
  const activeBgCard = findById(sbTree, `team-agent-card-${activeBgAddr}`);
  assert.ok(activeBgCard);
  const activeBgTexts = collectText(activeBgCard);
  assert.ok(activeBgTexts.includes("Working (bg)"), `Expected Working (bg) for active bg-shell worker, got: ${JSON.stringify(activeBgTexts)}`);

  // 3) Lead rolls up ONLY the 1 active running worker (t303), ignoring both completed temp workers (t301, t302) -> Subagents (1)
  const leadCard = findById(sbTree, `team-agent-card-${leadAddr}`);
  assert.ok(leadCard);
  const leadTexts = collectText(leadCard);
  assert.ok(leadTexts.includes("Subagents (1)"), `Expected Subagents (1) from active worker only, got: ${JSON.stringify(leadTexts)}`);

  // 4) Once active worker also completes, Lead drops Subagents (1) and shows Done (unread)
  state.runs = baseRuns.map((r) => (r.id === "run-open" ? { ...r, status: "completed", outcome: "done" } : r));
  state.beads[2] = { ...state.beads[2], status: "closed" };
  const sbDoneTree = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );
  const leadDoneTexts = collectText(findById(sbDoneTree, `team-agent-card-${leadAddr}`));
  assert.ok(leadDoneTexts.includes("Done (unread)"), `Expected Done (unread) once all temp runs completed, got: ${JSON.stringify(leadDoneTexts)}`);
  assert.ok(!leadDoneTexts.some((txt) => txt.startsWith("Subagents")), `Lead must NOT show Subagents once all temp runs completed, got: ${JSON.stringify(leadDoneTexts)}`);
});

test("47. Room drawer linked agent removes Save button, auto-saves form & handoff via asyncCx.sleep(600) with sleep forwarding, debounces rapid edits, avoids error spin-loops, and preserves concurrent edits", async () => {
  const profiles = [
    {
      slug: "coder",
      display_name: "Coder",
      harness: "claude",
      model: "sonnet",
      thinking: "medium",
      role: "Implementer",
      markdown: "---\nslug: coder\nname: Coder\nharness: claude\nmodel: sonnet\nthinking: medium\nrole: Implementer\n---\n\nCode cleanly.\n",
    },
  ];
  const env = resetHerdrTestEnv({
    terminals: [
      { address: "local/t1", state: "live", status: "idle", labels: { "team.agent": "coder", "team.project": "proj-a" } },
    ],
    focused: { agent: "local/t1" },
  });
  env.sharedMap.set("team.drawerTab", "agent");

  const state = makeBaseState({
    agentProfiles: profiles,
    agentStates: [
      { scope: "global", agent: "coder", memory_md: "initial memory" },
    ],
  });
  const drawerView = createView("room-drawer", {}, state);

  const pendingSleeps = [];
  const createDebouncedCx = () => {
    const cx = env.createCx();
    const origSpawn = cx.spawn;
    cx.spawn = (fn) =>
      origSpawn((asyncCx) => {
        const wrappedAsyncCx = {
          ...asyncCx,
          sleep(ms) {
            let resolve;
            const p = new Promise((r) => {
              resolve = r;
            });
            pendingSleeps.push({ ms, resolve });
            return p;
          },
        };
        return fn(wrappedAsyncCx);
      });
    return cx;
  };

  const tick = () => env.createCx().sleep(0);

  const resolveNextSleep = async () => {
    await tick();
    const item = pendingSleeps.shift();
    assert.ok(item, "expected a pending asyncCx.sleep call");
    item.resolve();
    await tick();
    await tick();
    return item.ms;
  };

  const saveAgentCalls = [];
  drawerView.client.saveAgentProfile = async (slug, payload, opts = {}) => {
    saveAgentCalls.push({ slug, payload, hasSleep: typeof opts.sleep === "function" });
    const nextModel = payload.data?.model || "sonnet";
    const nextThinking = payload.data?.thinking ?? "medium";
    const updated = {
      ...profiles[0],
      ...(payload.data || {}),
      slug,
      markdown: `---\nslug: ${slug}\nharness: claude\nmodel: ${nextModel}\nthinking: ${nextThinking}\nrole: Implementer\n---\n`,
    };
    drawerView.client.state.agentProfiles = [updated];
    state.agentProfiles = [updated];
    return updated;
  };

  const saveStateCalls = [];
  drawerView.client.saveAgentState = async (agent, payload, opts = {}) => {
    saveStateCalls.push({ agent, payload, hasSleep: typeof opts.sleep === "function" });
    return {
      scope: "global",
      agent,
      memory_md: payload.memory_md ?? "initial memory",
      updated_at: "2026-04-14T00:00:00Z",
    };
  };

  // 47a. Initial render hydrates linked agent with zero render set_value(), NO Save button, and shows Auto-saved
  renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
  await env.flushSpawns();
  const treeLinked = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
  assert.equal(findById(treeLinked, "drawer-ed-save"), null, "linked room agent must not render Save button");
  assert.equal(findById(treeLinked, "drawer-ed-save-state"), null, "linked room agent must not render Save state button");
  assert.equal(findById(treeLinked, "drawer-ed-mode-handoff"), null, "Handoff tab must not be rendered");
  const statusEl = findById(treeLinked, "drawer-ed-autosave-status");
  assert.ok(statusEl, "expected drawer-ed-autosave-status indicator");
  assert.ok(collectText(statusEl).join(" ").includes("Auto-saved"));
  assert.equal(drawerView.agentEd.autoSaveBuckets.profile.rev, 0);
  assert.equal(drawerView.agentEd.autoSaveBuckets.memory.rev, 0);
  assert.equal(pendingSleeps.length, 0, "initial load must NOT trigger auto-save");

  // 47b. Rapid back-to-back edits debounce to only the latest revision via asyncCx.sleep(600)
  drawerView.agentEd.modelInput.set_value("opus-1");
  drawerView.agentEd.modelInput._emit("change", {}, env.createCx());
  assert.equal(drawerView.agentEd.autoSaveBuckets.profile.rev, 1);

  const treePending1 = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, createDebouncedCx(), env.theme, state));
  await tick();
  assert.ok(collectText(findById(treePending1, "drawer-ed-autosave-status")).join(" ").includes("Pending save..."));
  assert.equal(pendingSleeps.length, 1);
  assert.equal(pendingSleeps[0].ms, 600);

  // Second edit arrives before sleep(600) resolves
  findById(treePending1, "drawer-ed-thinking")._handlers.click({}, env.createCx());
  const treePendingThinkOpen = renderWithGuard(env, () =>
    roomMod.renderRoomDrawer(drawerView, createDebouncedCx(), env.theme, state),
  );
  findById(treePendingThinkOpen, "drawer-ed-thinking-item-high")._handlers.click({}, env.createCx());
  assert.equal(drawerView.agentEd.autoSaveBuckets.profile.rev, 2);
  renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, createDebouncedCx(), env.theme, state));
  await tick();
  assert.equal(pendingSleeps.length, 2);

  // Resolve first timer (stale rev 1 -> no save!)
  await resolveNextSleep();
  assert.equal(saveAgentCalls.length, 0, "stale revision timer must not save");

  // Resolve second timer (latest rev 2 -> saves once with sleep forwarded!)
  await resolveNextSleep();
  await env.flushSpawns();
  assert.equal(saveAgentCalls.length, 1);
  assert.equal(saveAgentCalls[0].slug, "coder");
  assert.equal(saveAgentCalls[0].payload.data.model, "opus-1");
  assert.equal(saveAgentCalls[0].payload.data.thinking, "high");
  assert.equal(saveAgentCalls[0].hasSleep, true);
  assert.equal(drawerView.agentEd.formDirty, false);
  assert.equal(drawerView.agentEd.status, "Auto-saved & synced");

  const treeAfterSave = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, createDebouncedCx(), env.theme, state));
  await tick();
  assert.ok(collectText(findById(treeAfterSave, "drawer-ed-autosave-status")).join(" ").includes("Auto-saved"));
  assert.equal(pendingSleeps.length, 0);

  // 47c. Validation failure sets autoSaveFailedRev without spin-looping until editRevision advances
  drawerView.agentEd.modelInput.set_value("");
  drawerView.agentEd.modelInput._emit("change", {}, env.createCx());
  renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, createDebouncedCx(), env.theme, state));
  await tick();
  assert.equal(pendingSleeps.length, 1);
  await resolveNextSleep();
  await env.flushSpawns();

  assert.equal(saveAgentCalls.length, 1, "invalid form must not call saveAgentProfile");
  assert.equal(drawerView.agentEd.autoSaveBuckets.profile.failedRev, drawerView.agentEd.autoSaveBuckets.profile.rev);
  assert.match(drawerView.agentEd.error, /Model is required/);
  const treeFailed = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, createDebouncedCx(), env.theme, state));
  await tick();
  assert.ok(collectText(findById(treeFailed, "drawer-ed-autosave-status")).join(" ").includes("Auto-save failed"));
  assert.equal(pendingSleeps.length, 0, "failed revision must not spin-loop on subsequent render");

  // Fixing model advances editRevision and succeeds
  drawerView.agentEd.modelInput.set_value("opus-2");
  drawerView.agentEd.modelInput._emit("change", {}, env.createCx());
  renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, createDebouncedCx(), env.theme, state));
  await tick();
  assert.equal(pendingSleeps.length, 1);
  await resolveNextSleep();
  await env.flushSpawns();
  assert.equal(saveAgentCalls.length, 2);
  assert.equal(saveAgentCalls[1].payload.data.model, "opus-2");
  assert.equal(drawerView.agentEd.error, "");

  // 47d. Concurrent typing during an in-flight save preserves newer edit and schedules trailing save
  let resolveInFlight;
  drawerView.client.saveAgentProfile = async (slug, payload, opts = {}) => {
    saveAgentCalls.push({ slug, payload, hasSleep: typeof opts.sleep === "function" });
    return new Promise((r) => {
      resolveInFlight = () => r({
        ...profiles[0],
        ...(payload.data || {}),
        slug,
        markdown: `---\nslug: ${slug}\nmodel: ${payload.data?.model}\n---\n`,
      });
    });
  };
  drawerView.agentEd.modelInput.set_value("opus-3");
  drawerView.agentEd.modelInput._emit("change", {}, env.createCx());
  renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, createDebouncedCx(), env.theme, state));
  await tick();
  await resolveNextSleep();
  assert.equal(drawerView.agentEd.busy, true);

  // User types "opus-4" while HTTP PUT for "opus-3" is still in flight
  drawerView.agentEd.modelInput.set_value("opus-4");
  drawerView.agentEd.modelInput._emit("change", {}, env.createCx());
  resolveInFlight();
  await env.flushSpawns();
  assert.equal(drawerView.agentEd.modelVal, "opus-4", "concurrent edit must NOT be overwritten");
  assert.equal(drawerView.agentEd.formDirty, true);

  // Trailing render schedules one more auto-save for "opus-4"
  renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, createDebouncedCx(), env.theme, state));
  await tick();
  assert.equal(pendingSleeps.length, 1);
  await resolveNextSleep();
  assert.equal(drawerView.agentEd.busy, true);
  resolveInFlight();
  await env.flushSpawns();
  assert.equal(saveAgentCalls[saveAgentCalls.length - 1].payload.data.model, "opus-4");
  assert.equal(drawerView.agentEd.formDirty, false);

  // 47e. Memory tab in Room drawer hides Save Memory button and auto-saves via saveAgentState with sleep
  findById(treeAfterSave, "drawer-ed-mode-memory")._handlers.click({}, env.createCx());
  const treeMemory = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, createDebouncedCx(), env.theme, state));
  await env.flushSpawns();
  assert.equal(findById(treeMemory, "drawer-ed-save-state"), null, "memory in autoSave drawer must not render Save button");
  assert.ok(findById(treeMemory, "drawer-ed-autosave-status"));
  assert.equal(pendingSleeps.length, 0, "opening memory tab must not trigger auto-save");

  drawerView.agentEd.memoryEditor.set_value("Updated memory notes");
  drawerView.agentEd.memoryEditor._emit("change", {}, env.createCx());
  renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, createDebouncedCx(), env.theme, state));
  await tick();
  assert.equal(pendingSleeps.length, 1);
  await resolveNextSleep();
  await env.flushSpawns();
  assert.equal(saveStateCalls.length, 1);
  assert.equal(saveStateCalls[0].agent, "coder");
  assert.equal(saveStateCalls[0].payload.project, "global");
  assert.equal(saveStateCalls[0].payload.memory_md, "Updated memory notes");
  assert.equal(saveStateCalls[0].hasSleep, true);
  assert.equal(drawerView.agentEd.memoryDirty, false);
  assert.equal(drawerView.agentEd.status, "Auto-saved & synced");

  // 47f. Mode switch before 600ms keeps profile bucket dirty without false memory auto-save, and switching back auto-saves Form
  findById(treeAfterSave, "drawer-ed-mode-form")._handlers.click({}, env.createCx());
  const treeBackToForm = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, createDebouncedCx(), env.theme, state));
  await env.flushSpawns();
  const profileSavesBeforeSwitch = saveAgentCalls.length;
  const stateSavesBeforeSwitch = saveStateCalls.length;
  drawerView.client.saveAgentProfile = async (slug, payload, opts = {}) => {
    saveAgentCalls.push({ slug, payload, hasSleep: typeof opts.sleep === "function" });
    const nextModel = payload.data?.model || "sonnet";
    const updated = {
      ...profiles[0],
      ...(payload.data || {}),
      slug,
      markdown: `---\nslug: ${slug}\nharness: claude\nmodel: ${nextModel}\nthinking: high\nrole: Implementer\n---\n`,
    };
    drawerView.client.state.agentProfiles = [updated];
    state.agentProfiles = [updated];
    return updated;
  };
  drawerView.agentEd.modelInput.set_value("opus-5");
  drawerView.agentEd.modelInput._emit("change", {}, env.createCx());
  renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, createDebouncedCx(), env.theme, state));
  await tick();
  assert.equal(pendingSleeps.length, 1);

  // Switch to Memory before 600ms fires
  findById(treeBackToForm, "drawer-ed-mode-memory")._handlers.click({}, env.createCx());
  const treeMemoryMid = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, createDebouncedCx(), env.theme, state));
  await tick();
  await resolveNextSleep();
  await env.flushSpawns();
  assert.equal(saveAgentCalls.length, profileSavesBeforeSwitch, "cancelled Form timer must not save after mode switch");
  assert.equal(saveStateCalls.length, stateSavesBeforeSwitch, "clean Memory tab must not falsely auto-save");
  assert.equal(drawerView.agentEd.formDirty, true, "Form must remain dirty when switching away to Memory");
  assert.ok(
    drawerView.agentEd.autoSaveBuckets.profile.rev > drawerView.agentEd.autoSaveBuckets.profile.savedRev,
    "profile bucket must remain pending",
  );

  // Switch back to Form -> immediately schedules auto-save and clears formDirty
  findById(treeMemoryMid, "drawer-ed-mode-form")._handlers.click({}, env.createCx());
  renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, createDebouncedCx(), env.theme, state));
  await tick();
  assert.equal(pendingSleeps.length, 1, "switching back to dirty Form must immediately schedule auto-save");
  await resolveNextSleep();
  await env.flushSpawns();
  assert.equal(saveAgentCalls.length, profileSavesBeforeSwitch + 1);
  assert.equal(saveAgentCalls[saveAgentCalls.length - 1].payload.data.model, "opus-5");
  assert.equal(drawerView.agentEd.formDirty, false);

  // 47g. Switching to another agent while an auto-save is in flight isolates loadSeq (success & failure)
  const reviewerProfile = {
    slug: "reviewer",
    display_name: "Reviewer",
    harness: "claude",
    model: "haiku",
    thinking: "low",
    role: "Reviewer",
    markdown: "---\nslug: reviewer\nname: Reviewer\nharness: claude\nmodel: haiku\nthinking: low\nrole: Reviewer\n---\n\nReview carefully.\n",
  };
  profiles.push(reviewerProfile);
  state.agentProfiles = [...profiles];

  let settleInFlightSuccess;
  drawerView.client.saveAgentProfile = async (slug, payload, opts = {}) => {
    saveAgentCalls.push({ slug, payload, hasSleep: typeof opts.sleep === "function" });
    return new Promise((r) => {
      settleInFlightSuccess = () => r({
        ...profiles[0],
        ...(payload.data || {}),
        slug,
        markdown: `---\nslug: ${slug}\nmodel: ${payload.data?.model}\n---\n`,
      });
    });
  };
  drawerView.agentEd.modelInput.set_value("opus-6");
  drawerView.agentEd.modelInput._emit("change", {}, env.createCx());
  renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, createDebouncedCx(), env.theme, state));
  await tick();
  await resolveNextSleep();
  assert.equal(drawerView.agentEd.busy, true);

  // Switch to reviewer before coder's save settles
  env.terminals[0].labels["team.agent"] = "reviewer";
  agentEdMod.loadAgentIntoEditor(drawerView, reviewerProfile, false);
  assert.equal(drawerView.agentEd.slug, "reviewer");
  assert.equal(drawerView.agentEd.busy, false);

  // Coder's stale save resolves successfully -> must NOT corrupt reviewer's state
  settleInFlightSuccess();
  await env.flushSpawns();
  assert.equal(drawerView.agentEd.slug, "reviewer");
  assert.equal(drawerView.agentEd.autoSaveBuckets.profile.savedRev, 0);
  assert.equal(drawerView.agentEd.status, "");
  assert.equal(drawerView.agentEd.error, "");
  assert.equal(drawerView.agentEd.busy, false);

  // Reviewer's very first edit (rev === 1) auto-saves cleanly; test stale failure too
  let rejectInFlightFailure;
  drawerView.client.saveAgentProfile = async (slug, payload, opts = {}) => {
    saveAgentCalls.push({ slug, payload, hasSleep: typeof opts.sleep === "function" });
    if (slug === "reviewer" && payload.data?.model === "sonnet-rev") {
      return {
        ...reviewerProfile,
        ...(payload.data || {}),
        slug,
        markdown: `---\nslug: ${slug}\nmodel: ${payload.data?.model}\n---\n`,
      };
    }
    return new Promise((_r, rej) => {
      rejectInFlightFailure = () => rej(new Error("stale reviewer failure"));
    });
  };
  drawerView.agentEd.modelInput.set_value("sonnet-rev");
  drawerView.agentEd.modelInput._emit("change", {}, env.createCx());
  assert.equal(drawerView.agentEd.autoSaveBuckets.profile.rev, 1);
  renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, createDebouncedCx(), env.theme, state));
  await tick();
  await resolveNextSleep();
  await env.flushSpawns();
  assert.equal(saveAgentCalls[saveAgentCalls.length - 1].slug, "reviewer");
  assert.equal(saveAgentCalls[saveAgentCalls.length - 1].payload.data.model, "sonnet-rev");
  assert.equal(drawerView.agentEd.formDirty, false);
  assert.equal(drawerView.agentEd.status, "Auto-saved & synced");

  // Start another in-flight save on reviewer, switch back to coder before it rejects
  drawerView.agentEd.modelInput.set_value("haiku-fail");
  drawerView.agentEd.modelInput._emit("change", {}, env.createCx());
  renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, createDebouncedCx(), env.theme, state));
  await tick();
  await resolveNextSleep();
  assert.equal(drawerView.agentEd.busy, true);

  env.terminals[0].labels["team.agent"] = "coder";
  agentEdMod.loadAgentIntoEditor(drawerView, profiles[0], false);
  assert.equal(drawerView.agentEd.slug, "coder");
  assert.equal(drawerView.agentEd.busy, false);

  // Start a new save on coder so busy === true, then settle reviewer's stale failure
  let settleCoderAfter;
  drawerView.client.saveAgentProfile = async (slug, payload, opts = {}) => {
    saveAgentCalls.push({ slug, payload, hasSleep: typeof opts.sleep === "function" });
    return new Promise((r) => {
      settleCoderAfter = () => r({
        ...profiles[0],
        ...(payload.data || {}),
        slug,
        markdown: `---\nslug: ${slug}\nmodel: ${payload.data?.model}\n---\n`,
      });
    });
  };
  drawerView.agentEd.modelInput.set_value("opus-7");
  drawerView.agentEd.modelInput._emit("change", {}, env.createCx());
  renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, createDebouncedCx(), env.theme, state));
  await tick();
  await resolveNextSleep();
  assert.equal(drawerView.agentEd.busy, true);

  rejectInFlightFailure();
  await tick();
  await tick();
  assert.equal(drawerView.agentEd.slug, "coder");
  assert.equal(drawerView.agentEd.autoSaveBuckets.profile.savedRev, 0);
  assert.equal(drawerView.agentEd.autoSaveBuckets.profile.failedRev, 0);
  assert.equal(drawerView.agentEd.error, "");
  assert.equal(drawerView.agentEd.status, "");
  assert.equal(drawerView.agentEd.busy, true, "stale save failure must not clear new agent busy flag");

  settleCoderAfter();
  await env.flushSpawns();
  assert.equal(drawerView.agentEd.busy, false);
  assert.equal(drawerView.agentEd.status, "Auto-saved & synced");

  // 47h. Unlinked terminal Create Profile keeps explicit Create Profile button (drawer-ed-save)
  const envUnlinked = resetHerdrTestEnv({
    terminals: [{ address: "local/t2", state: "live", status: "idle", program: { key: "claude" } }],
    focused: { agent: "local/t2" },
  });
  envUnlinked.sharedMap.set("team.drawerTab", "agent");
  const unlinkedState = makeBaseState({ agentProfiles: profiles });
  const unlinkedView = createView("room-drawer", {}, unlinkedState);
  const treeUnlinked = renderWithGuard(envUnlinked, () => roomMod.renderRoomDrawer(unlinkedView, envUnlinked.createCx(), envUnlinked.theme, unlinkedState));
  findById(treeUnlinked, "room-drawer-agent-create-btn")._handlers.click({}, envUnlinked.createCx());
  const treeCreating = renderWithGuard(envUnlinked, () => roomMod.renderRoomDrawer(unlinkedView, envUnlinked.createCx(), envUnlinked.theme, unlinkedState));
  const createBtn = findById(treeCreating, "drawer-ed-save");
  assert.ok(createBtn, "creating new profile in drawer must keep explicit Create Profile button");
  assert.ok(collectText(createBtn).join(" ").includes("Create Profile"));
});
