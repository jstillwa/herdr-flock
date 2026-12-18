import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

import {
  REPO_ROOT,
  resetHerdrTestEnv,
  helpersMod,
  clientMod,
  sidebarMod,
  inboxMod,
  roomMod,
  terminalDialogsMod,
  TeamMod,
  findById,
  collectText,
  getCallArgs,
  lastTooltip,
  assertVisitedTooltips,
  assertNonEchoTooltips,
  makeBaseIdentityCtx,
  makeBaseState,
  createView,
  renderWithGuard,
} from "./_mod_test_helpers.mjs";

const constantsMod = await import("../herdr/mods/team/constants.js");
const roomContextMod = await import("../herdr/mods/team/views/room/context.js");

function findLayoutNode(node, targetId) {
  if (!node || typeof node !== "object") return null;
  if (node.id === targetId) return node;
  for (const child of node.children || []) {
    const hit = findLayoutNode(child, targetId);
    if (hit) return hit;
  }
  return null;
}

function findNodePathById(node, targetId, trail = []) {
  if (!node || typeof node !== "object") return null;
  const nextTrail = [...trail, node];
  if (node._id === targetId) return nextTrail;
  for (const child of node._children || []) {
    const found = findNodePathById(child, targetId, nextTrail);
    if (found) return found;
  }
  return null;
}

function dispatchBubbledMouseDown(root, targetId, button, env) {
  const pathNodes = findNodePathById(root, targetId);
  assert.ok(pathNodes && pathNodes.length > 0, `expected #${targetId} in rendered tree`);
  const cx = env.createCx();
  for (let i = pathNodes.length - 1; i >= 0; i -= 1) {
    const handler = pathNodes[i]?._handlers?.[`mouse_down:${button}`];
    if (typeof handler === "function") {
      handler({}, cx);
      if (cx.stopped) break;
    }
  }
  return cx;
}

test("Deliverable 1A: sendRawToTargets treats dead-terminal /exit errors as satisfied, stops active runs on /exit, and preserves boundary failure guards", async () => {
  const origFetch = globalThis.fetch;
  globalThis.fetch = async () => ({
    ok: true,
    status: 200,
    headers: { get: () => null },
    text: async () => "{}",
    json: async () => ({}),
  });

  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const hcResponses = new Map();
  const env = resetHerdrTestEnv({
    terminals: [
      { address: "t1nt", name: "worker-1", state: "live", status: "idle" },
      { address: "t2", name: "worker-2", state: "live", status: "working" },
      { address: "t3", name: "worker-3", state: "live", status: "idle" },
      { address: "t1", name: "lead-1", state: "live", status: "idle", labels: { "team.lead": "1" } },
    ],
    hcImpl: async (args) => {
      if (args[0] === "send") {
        const addr = args[2];
        const handler = hcResponses.get(addr);
        if (typeof handler === "function") return handler(args);
        if (handler) return handler;
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  try {
    // 1. confirm-agent-exit on finished terminal JSON -> delivered, no error, closes dialog, stops active run
    hcResponses.set("t1nt", {
      code: 1,
      stdout: JSON.stringify({
        error: {
          hint: "hc read t1nt",
          kind: "finished",
          message: "t1nt has finished",
        },
      }),
      stderr: "",
    });

    const state1 = makeBaseState({
      identityStatus: "ready",
      identityContext: idCtx,
      runs: [
        {
          id: "run-active-1",
          agent: "coder",
          machine: "core:A-local",
          terminal: "core:A-local/t1nt",
          bead_id: "b-1",
          project: "alpha",
          status: "running",
        },
      ],
    });
    const ovProps1 = {
      role: "overlay",
      overlay: "ov-agent-exit-1",
      overlayKind: "confirm-agent-exit",
      target: {
        address: "t1nt",
        displayName: "Worker 1",
        agentSlug: "coder",
        project: "alpha",
        beadId: "b-1",
        runId: "run-active-1",
      },
    };
    env.props = ovProps1;
    const view1 = createView("overlay", ovProps1, state1, {
      configLoaded: true,
      hubToken: "tok-hub",
    });

    const fetchCalls1 = [];
    view1.client.fetchJson = async (url, _tok, reqOpts = {}) => {
      fetchCalls1.push({ url, method: reqOpts.method || "GET", body: reqOpts.body });
      return { ok: true };
    };

    const tree1 = renderWithGuard(env, () =>
      terminalDialogsMod.renderConfirmAgentExitOverlay(
        view1,
        env.createCx(),
        env.theme,
        state1,
        view1.overlayState,
      ),
    );
    const confirmBtn1 = findById(tree1, "ov-agent-exit-confirm");
    assert.ok(confirmBtn1?._handlers?.click, "expected clickable #ov-agent-exit-confirm");
    confirmBtn1._handlers.click({}, env.createCx());
    await env.flushSpawns();

    const msgPosts1 = fetchCalls1.filter((c) => c.method === "POST" && c.url.endsWith("/messages"));
    assert.equal(msgPosts1.length, 1);
    assert.equal(msgPosts1[0].body.status, "delivered");
    assert.equal(msgPosts1[0].body.body, "/exit");
    assert.equal(view1.overlayState.error, "");
    assert.ok(
      env.closeOverlayCalls.some((c) => c.id === "ov-agent-exit-1"),
      "expected confirm-agent-exit overlay to close when target already finished",
    );
    assert.equal(typeof clientMod.TeamClient.prototype.stopRun, "function", "expected TeamClient.prototype.stopRun");
    assert.ok(
      fetchCalls1.some((c) => c.method === "POST" && c.url.endsWith("/runs/run-active-1/stop")),
      "expected POST /runs/run-active-1/stop for active run on /exit",
    );
    await view1.client.stopRun("run-direct-stop");
    assert.ok(
      fetchCalls1.some((c) => c.method === "POST" && c.url.endsWith("/runs/run-direct-stop/stop")),
      "expected direct stopRun() to call POST /runs/run-direct-stop/stop",
    );

    // 2. confirm-team-exit: dead-terminal strings ("terminal not found", "terminal exited") + live Lead (code: 0)
    env.closeOverlayCalls.length = 0;
    hcResponses.set("t2", { code: 1, stdout: "", stderr: "terminal not found" });
    hcResponses.set("t3", { code: 1, stdout: "", stderr: "terminal exited" });
    hcResponses.set("t1", { code: 0, stdout: "", stderr: "" });

    const state2 = makeBaseState({
      identityStatus: "ready",
      identityContext: idCtx,
      runs: [
        {
          id: "run-canon-starting",
          agent: "coder",
          machine: "core:A-local",
          terminal: "core:A-local/t2",
          status: "starting",
        },
        {
          id: "run-already-done",
          agent: "reviewer",
          machine: "core:A-local",
          terminal: "core:A-local/t3",
          status: "completed",
        },
        {
          id: "run-lead-running",
          agent: "orchestrator",
          machine: "core:A-local",
          terminal: "core:A-local/t1",
          status: "running",
        },
      ],
    });
    const ovProps2 = {
      role: "overlay",
      overlay: "ov-team-exit-1",
      overlayKind: "confirm-team-exit",
      target: { address: "t1", displayName: "Lead 1", agentSlug: "orchestrator", runId: "run-lead-running" },
      teamChildren: [
        // Omitted runId on t2 verifies canonical terminal matching against state.runs
        { address: "t2", displayName: "Worker 2", agentSlug: "coder" },
        { address: "t3", displayName: "Worker 3", agentSlug: "reviewer" },
      ],
    };
    env.props = ovProps2;
    const view2 = createView("overlay", ovProps2, state2, {
      configLoaded: true,
      hubToken: "tok-hub",
    });
    const fetchCalls2 = [];
    view2.client.fetchJson = async (url, _tok, reqOpts = {}) => {
      fetchCalls2.push({ url, method: reqOpts.method || "GET", body: reqOpts.body });
      return { ok: true };
    };

    const tree2 = renderWithGuard(env, () =>
      terminalDialogsMod.renderConfirmTeamExitOverlay(
        view2,
        env.createCx(),
        env.theme,
        state2,
        view2.overlayState,
      ),
    );
    findById(tree2, "ov-team-exit-confirm")._handlers.click({}, env.createCx());
    await env.flushSpawns();

    const msgPosts2 = fetchCalls2.filter((c) => c.method === "POST" && c.url.endsWith("/messages"));
    assert.equal(msgPosts2.length, 3);
    assert.deepEqual(
      msgPosts2.map((c) => c.body.status),
      ["delivered", "delivered", "delivered"],
    );
    assert.equal(view2.overlayState.error, "");
    assert.ok(env.closeOverlayCalls.some((c) => c.id === "ov-team-exit-1"));
    assert.ok(
      fetchCalls2.some((c) => c.method === "POST" && c.url.endsWith("/runs/run-canon-starting/stop")),
      "expected POST /runs/run-canon-starting/stop matched by canonical terminal",
    );
    assert.ok(
      fetchCalls2.some((c) => c.method === "POST" && c.url.endsWith("/runs/run-lead-running/stop")),
      "expected POST /runs/run-lead-running/stop when hc send /exit succeeds (code 0)",
    );
    assert.equal(
      fetchCalls2.some((c) => c.method === "POST" && c.url.endsWith("/runs/run-already-done/stop")),
      false,
      "inactive completed run must not call /stop",
    );

    // 3a. Boundary guard: non-dead error ("pane busy") on "/exit" reports error and keeps dialog open
    env.closeOverlayCalls.length = 0;
    hcResponses.set("t1nt", { code: 1, stdout: "", stderr: "pane busy" });
    const ovProps3 = {
      role: "overlay",
      overlay: "ov-agent-exit-busy",
      overlayKind: "confirm-agent-exit",
      target: { address: "t1nt", displayName: "Worker 1", agentSlug: "coder", runId: "run-active-1" },
    };
    env.props = ovProps3;
    const view3 = createView("overlay", ovProps3, state1, {
      configLoaded: true,
      hubToken: "tok-hub",
    });
    const fetchCalls3 = [];
    view3.client.fetchJson = async (url, _tok, reqOpts = {}) => {
      fetchCalls3.push({ url, method: reqOpts.method || "GET", body: reqOpts.body });
      return { ok: true };
    };
    const tree3 = renderWithGuard(env, () =>
      terminalDialogsMod.renderConfirmAgentExitOverlay(
        view3,
        env.createCx(),
        env.theme,
        state1,
        view3.overlayState,
      ),
    );
    findById(tree3, "ov-agent-exit-confirm")._handlers.click({}, env.createCx());
    await env.flushSpawns();

    assert.match(view3.overlayState.error, /pane busy/);
    assert.equal(env.closeOverlayCalls.length, 0, "dialog must stay open on non-dead error");
    const msgPosts3 = fetchCalls3.filter((c) => c.method === "POST" && c.url.endsWith("/messages"));
    assert.equal(msgPosts3[0]?.body?.status, "failed");
    assert.equal(
      fetchCalls3.some((c) => c.method === "POST" && c.url.includes("/runs/")),
      false,
      "live transient failure on /exit must not call stopRun()",
    );

    // 3b. Boundary guard: non-/exit text ("/compact") to dead terminal still reports failure
    env.closeOverlayCalls.length = 0;
    hcResponses.set("t1nt", { code: 1, stdout: "", stderr: "terminal not found" });
    const ovProps4 = {
      role: "overlay",
      overlay: "ov-send-compact",
      overlayKind: "send-command",
      target: { address: "t1nt", displayName: "Worker 1", agentSlug: "coder", runId: "run-active-1" },
    };
    env.props = ovProps4;
    const view4 = createView("overlay", ovProps4, state1, {
      configLoaded: true,
      hubToken: "tok-hub",
    });
    const fetchCalls4 = [];
    view4.client.fetchJson = async (url, _tok, reqOpts = {}) => {
      fetchCalls4.push({ url, method: reqOpts.method || "GET", body: reqOpts.body });
      return { ok: true };
    };
    terminalDialogsMod.sendRawToTargets(view4, env.createCx(), [ovProps4.target], "/compact", {
      overlayId: "ov-send-compact",
      alwaysClose: false,
    });
    await env.flushSpawns();

    assert.match(view4.overlayState.error, /terminal not found/);
    assert.equal(env.closeOverlayCalls.length, 0);
    const msgPosts4 = fetchCalls4.filter((c) => c.method === "POST" && c.url.endsWith("/messages"));
    assert.equal(msgPosts4[0]?.body?.status, "failed");
    assert.equal(
      fetchCalls4.some((c) => c.method === "POST" && c.url.includes("/runs/")),
      false,
    );
  } finally {
    await env.flushSpawns();
    globalThis.fetch = origFetch;
  }
});

test("Deliverable 1B: collectAttentionItems filters failed /exit notes and exited-recipient Watchdog reports while keeping normal failed requests, worker reports, non-exited Watchdog failures, and prose notes", () => {
  const env = resetHerdrTestEnv({
    terminals: [
      { address: "t1", name: "lead", state: "live", status: "idle", labels: { "team.agent": "planner", "team.project": "alpha" } },
    ],
  });

  const state = makeBaseState({
    hasSynced: true,
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    messages: [
      {
        id: "m-exit-raw",
        from_addr: "human",
        to_addr: "core:A-local/t9",
        to_agent: "coder",
        project: "alpha",
        kind: "note",
        mode: "steer",
        status: "failed",
        bounced_to: "",
        last_error: "target terminal exited",
        body: "/exit",
        created_at: "2026-12-10T01:00:00Z",
      },
      {
        id: "m-exit-prefixed",
        from_addr: "core:A-local/t1",
        to_addr: "core:A-local/t9",
        from_agent: "planner",
        to_agent: "coder",
        project: "alpha",
        kind: "note",
        mode: "steer",
        status: "failed",
        bounced_to: "",
        last_error: "undeliverable: recipient exited",
        body: "[kind=note: terminal, do not reply with ack] /exit",
        created_at: "2026-12-10T01:01:00Z",
      },
      {
        id: "m-watchdog-sender",
        from_addr: "watchdog",
        from_agent: "watchdog",
        to_addr: "core:A-local/t9",
        to_agent: "planner",
        project: "alpha",
        kind: "report",
        mode: "send",
        status: "failed",
        bounced_to: "",
        last_error: "undeliverable: recipient exited",
        body: "Automated alert summary",
        created_at: "2026-12-10T01:02:00Z",
      },
      {
        id: "m-watchdog-alerts-body",
        from_addr: "core:A-local/t0",
        to_addr: "core:A-local/t9",
        to_agent: "planner",
        project: "alpha",
        kind: "report",
        mode: "send",
        status: "failed",
        bounced_to: "",
        last_error: "target terminal exited",
        body: "[kind=report: terminal, do not reply with ack] Watchdog (11 alerts):\n- implementer silent on turn 0",
        created_at: "2026-12-10T01:03:00Z",
      },
      {
        id: "m-watchdog-colon-body",
        from_addr: "core:A-local/t0",
        to_addr: "core:A-local/t9",
        to_agent: "planner",
        project: "alpha",
        kind: "report",
        mode: "send",
        status: "failed",
        bounced_to: "",
        last_error: "undeliverable: recipient exited",
        body: "[kind=report: terminal, do not reply with ack] Watchdog: worker idle with open request",
        created_at: "2026-12-10T01:04:00Z",
      },
      {
        id: "m-human-request",
        from_addr: "human",
        from_agent: "human",
        to_addr: "core:A-local/t9",
        to_agent: "coder",
        project: "alpha",
        kind: "request",
        mode: "send",
        status: "failed",
        bounced_to: "",
        last_error: "target terminal exited",
        body: "Check status",
        created_at: "2026-12-10T01:05:00Z",
      },
      {
        id: "m-worker-report",
        from_addr: "core:A-local/t2",
        from_agent: "coder",
        to_addr: "core:A-local/t1nt",
        to_agent: "planner",
        project: "alpha",
        kind: "report",
        mode: "send",
        status: "failed",
        bounced_to: "",
        last_error: "undeliverable: recipient exited",
        body: "[kind=report: terminal, do not reply with ack] Completed b-1, ready for review",
        created_at: "2026-12-10T01:06:00Z",
      },
      {
        id: "m-watchdog-timeout",
        from_addr: "watchdog",
        from_agent: "watchdog",
        to_addr: "core:A-local/t1nt",
        to_agent: "planner",
        project: "alpha",
        kind: "report",
        mode: "send",
        status: "failed",
        bounced_to: "",
        last_error: "hc send timed out after 10000ms",
        body: "Watchdog: worker stalled",
        created_at: "2026-12-10T01:07:00Z",
      },
      {
        id: "m-prose-note",
        from_addr: "human",
        from_agent: "human",
        to_addr: "core:A-local/t1nt",
        to_agent: "coder",
        project: "alpha",
        kind: "note",
        mode: "steer",
        status: "failed",
        bounced_to: "",
        last_error: "target terminal exited",
        body: "Do not /exit until tests pass",
        created_at: "2026-12-10T01:08:00Z",
      },
      {
        id: "m-watchdog-bounce",
        from_addr: "watchdog",
        from_agent: "watchdog",
        to_addr: "core:A-local/t1nt",
        to_agent: "planner",
        project: "alpha",
        kind: "report",
        mode: "send",
        status: "failed",
        bounced_to: "",
        last_error: "undeliverable: recipient exited",
        body: "[kind=report: terminal, do not reply with ack] Delivery failed: recipient coder exited before request...",
        created_at: "2026-12-10T01:09:00Z",
      },
      {
        id: "m-exit-busy",
        from_addr: "human",
        from_agent: "human",
        to_addr: "core:A-local/t1nt",
        to_agent: "coder",
        project: "alpha",
        kind: "note",
        mode: "steer",
        status: "failed",
        bounced_to: "",
        last_error: "pane busy",
        body: "/exit",
        created_at: "2026-12-10T01:10:00Z",
      },
    ],
  });

  const humanItems = helpersMod.collectAttentionItems(state, env.agents, env.terminals);
  assert.deepEqual(
    humanItems.map((it) => it.id),
    [
      "failed_message:m-human-request",
      "failed_message:m-prose-note",
      "failed_message:m-exit-busy",
    ],
  );
  const allItems = helpersMod.collectAttentionItems(state, env.agents, env.terminals, { includeFleet: true });
  assert.deepEqual(
    allItems.map((it) => it.id),
    [
      "failed_message:m-human-request",
      "failed_message:m-worker-report",
      "failed_message:m-watchdog-timeout",
      "failed_message:m-prose-note",
      "failed_message:m-watchdog-bounce",
      "failed_message:m-exit-busy",
    ],
  );
  assert.equal(helpersMod.computeCounts(state, env.agents, env.terminals, allItems).askMe, 3);

  const ibView = createView("panel", {}, state);
  const ibTree = renderWithGuard(env, () =>
    inboxMod.renderInbox(ibView, env.createCx(), env.theme, state),
  );
  assert.equal(findById(ibTree, "inbox-failed-msg-m-exit-raw"), null);
  assert.equal(findById(ibTree, "inbox-failed-msg-m-exit-prefixed"), null);
  assert.equal(findById(ibTree, "inbox-failed-msg-m-watchdog-sender"), null);
  assert.equal(findById(ibTree, "inbox-failed-msg-m-watchdog-alerts-body"), null);
  assert.equal(findById(ibTree, "inbox-failed-msg-m-watchdog-colon-body"), null);
  // Default Needs Human shows only human-party failed messages
  assert.ok(findById(ibTree, "inbox-failed-msg-m-human-request"));
  assert.ok(findById(ibTree, "inbox-failed-msg-m-prose-note"));
  assert.ok(findById(ibTree, "inbox-failed-msg-m-exit-busy"));
  assert.equal(findById(ibTree, "inbox-failed-msg-m-worker-report"), null);
  assert.equal(findById(ibTree, "inbox-failed-msg-m-watchdog-timeout"), null);
  assert.equal(findById(ibTree, "inbox-failed-msg-m-watchdog-bounce"), null);

  // Opt-in Fleet view shows agent-to-agent failed messages while still dropping ignorable /exit & Watchdog noise
  findById(ibTree, "inbox-queue-filter-fleet")._handlers.click({}, env.createCx());
  const ibFleetTree = renderWithGuard(env, () =>
    inboxMod.renderInbox(ibView, env.createCx(), env.theme, state),
  );
  assert.equal(findById(ibFleetTree, "inbox-failed-msg-m-exit-raw"), null);
  assert.equal(findById(ibFleetTree, "inbox-failed-msg-m-watchdog-sender"), null);
  assert.ok(findById(ibFleetTree, "inbox-failed-msg-m-worker-report"));
  assert.ok(findById(ibFleetTree, "inbox-failed-msg-m-watchdog-timeout"));
  assert.ok(findById(ibFleetTree, "inbox-failed-msg-m-watchdog-bounce"));
});

test("Deliverable 2A: SHARED_KEYS.ROOM_ACTIVE_TERMINAL and renderRoomHeader agent + companion shell tabs (parent, Herdr pane->tab->space, space fallback, and folder matching)", () => {
  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const env = resetHerdrTestEnv({
    machines: [
      { name: null, layout: "ready" },
      { name: "dev-box-01", layout: "ready" },
    ],
    spaces: [
      {
        id: "sp-agent-1",
        name: "CoderSpace",
        named: true,
        machine: null,
        tabs: [
          { id: "tab-1", name: "Agent", index: 0, named: true },
          { id: "tab-2", name: "Shell", index: 1, named: false },
        ],
      },
      {
        id: "sp-other",
        name: "OtherSpace",
        named: false,
        machine: null,
        tabs: [
          { id: "tab-other", name: "Other", index: 0, named: false },
        ],
      },
    ],
    panes: [
      { pane: "pane-agent-1", terminal: "t1", tab: "tab-1" },
      { pane: "pane-parent", terminal: "t-shell-parent", tab: "tab-other" },
      { pane: "pane-shell-tab", terminal: "t-shell-pane-tab", tab: "tab-2" },
      { pane: "pane-cwd", terminal: "t-shell-cwd", tab: "tab-other" },
      { pane: "pane-other-tab", terminal: "t-shell-other-pane", tab: "tab-other" },
    ],
    agents: [
      { address: "t1", status: "working", space: "sp-agent-1", space_name: "CoderSpace", tab: "tab-1", tab_index: 0, tab_name: "Agent" },
    ],
    terminals: [
      {
        address: "t1",
        name: "coder-b1",
        state: "live",
        status: "working",
        cwd: "/workspace/.herdr/worktrees/run-1",
        program: { key: "claude", name: "Claude Code", shell: false, agent: true },
        labels: {
          "team.run": "run-1",
          "team.bead": "b-1",
          "team.agent": "coder",
        },
      },
      // (a) Matches by labels["team.parent"] even in different space (tab-other -> sp-other) and cwd
      {
        address: "t-shell-parent",
        name: "parent-shell",
        state: "live",
        cwd: "/var/tmp/logs",
        program: { key: "bash", name: "bash", shell: true, agent: false },
        labels: { "team.parent": "core:A-local/t1" },
      },
      // (b0) Matches by pure pane.terminal -> pane.tab -> space.tabs resolution after cd /tmp with empty labels and no term.space
      {
        address: "t-shell-pane-tab",
        name: "pane-tab-shell",
        state: "live",
        cwd: "/tmp",
        program: { key: "zsh", name: "zsh", shell: true, agent: false },
        labels: {},
      },
      // (b1) Matches by same machine + term.space fallback even after cd to /tmp
      {
        address: "t-shell-space-prop",
        name: "space-prop-shell",
        state: "live",
        space: "sp-agent-1",
        space_name: "CoderSpace",
        cwd: "/tmp",
        program: { key: "zsh", name: "zsh", shell: true, agent: false },
        labels: {},
      },
      // (b2) Matches by same machine + labels["herdr.space"] fallback even after cd to /tmp
      {
        address: "t-shell-space-label",
        name: "space-label-shell",
        state: "live",
        cwd: "/tmp",
        program: { key: "zsh", name: "zsh", shell: true, agent: false },
        labels: { "herdr.space": "sp-agent-1" },
      },
      // (c) Matches by same machine + cwd inside agent's worktree folder
      {
        address: "t-shell-cwd",
        name: "cwd-shell",
        state: "live",
        cwd: "/workspace/.herdr/worktrees/run-1/packages/ui",
        program: { key: "fish", name: "fish", shell: true, agent: false },
        labels: {},
      },
      // Excluded: same machine, placed in tab-other (sp-other) via pane, /tmp cwd, empty labels
      {
        address: "t-shell-other-pane",
        name: "other-pane-shell",
        state: "live",
        cwd: "/tmp",
        program: { key: "zsh", name: "zsh", shell: true, agent: false },
        labels: {},
      },
      // Excluded: remote machine even with identical space/cwd strings
      {
        address: "dev-box-01/t-shell-remote",
        name: "remote-shell",
        state: "live",
        space: "sp-agent-1",
        cwd: "/workspace/.herdr/worktrees/run-1",
        program: { key: "bash", name: "bash", shell: true, agent: false },
        labels: { "herdr.space": "sp-agent-1" },
      },
      // Excluded: same machine, unrelated space and unrelated cwd
      {
        address: "t-shell-unrelated",
        name: "unrelated-shell",
        state: "live",
        cwd: "/workspace/other-repo",
        program: { key: "zsh", name: "zsh", shell: true, agent: false },
        labels: {},
      },
      // Excluded: finished shell
      {
        address: "t-shell-finished",
        name: "dead-shell",
        state: "finished",
        cwd: "/workspace/.herdr/worktrees/run-1",
        program: { key: "zsh", name: "zsh", shell: true, agent: false },
        labels: {},
      },
    ],
    focused: { address: "t1", agent: "t1", terminal: "t1" },
  });
  env.sharedMap.set("team.selectedTerminal", "t1");
  env.sharedMap.set("team.view", "room");

  const state = makeBaseState({
    identityContext: idCtx,
    identityStatus: "ready",
    agentProfiles: [{ slug: "coder", display_name: "Coder One", harness: "claude", model: "sonnet", role: "Worker" }],
    beads: [{ id: "b-1", title: "Room Tabs Bead", status: "in_progress", priority: 2 }],
    runs: [
      {
        id: "run-1",
        bead_id: "b-1",
        agent: "coder",
        machine: "core:A-local",
        terminal: "core:A-local/t1",
        repo: "/workspace/repo",
        worktree: "/workspace/.herdr/worktrees/run-1",
        worktree_kept: true,
        status: "running",
      },
    ],
  });

  const hdrView = createView("room-header", {}, state);
  const roomCtx = roomContextMod.getRoomContext(state, hdrView);
  const shellData = helpersMod.collectRoomShells(roomCtx, state, env.terminals, env.machines);
  const matchingAddrs = shellData.matching.map((s) => s.address);
  assert.ok(
    matchingAddrs.includes("t-shell-pane-tab"),
    "collectRoomShells must include t-shell-pane-tab in matching via pane.terminal -> pane.tab -> space.tabs",
  );
  assert.equal(
    matchingAddrs.includes("t-shell-other-pane"),
    false,
    "collectRoomShells must exclude t-shell-other-pane placed in sp-other",
  );

  const hdrTree = renderWithGuard(env, () =>
    roomMod.renderRoomHeader(hdrView, env.createCx(), env.theme, state),
  );

  assert.equal(constantsMod.SHARED_KEYS.ROOM_ACTIVE_TERMINAL, "team.roomActiveTerminal");
  assert.ok(findById(hdrTree, "room-tab-agent"), "expected #room-tab-agent");
  for (const addr of ["t-shell-parent", "t-shell-pane-tab", "t-shell-space-prop", "t-shell-space-label", "t-shell-cwd"]) {
    assert.ok(findById(hdrTree, `room-tab-shell-${addr}`), `expected companion tab for ${addr}`);
    assert.ok(findById(hdrTree, `room-tab-shell-close-${addr}`), `expected close button for ${addr}`);
  }
  assert.ok(findById(hdrTree, "room-tab-new-shell"), "expected #room-tab-new-shell");
  assertVisitedTooltips(hdrTree, "room-header-companion-tabs-2a");
  assertNonEchoTooltips(hdrTree, "room-header-companion-tabs-2a");

  assert.equal(findById(hdrTree, "room-tab-shell-t-shell-other-pane"), null, "other-space pane shell must be excluded");
  assert.equal(findById(hdrTree, "room-tab-shell-dev-box-01/t-shell-remote"), null, "remote machine shell must be excluded");
  assert.equal(findById(hdrTree, "room-tab-shell-t-shell-unrelated"), null, "unrelated shell must be excluded");
  assert.equal(findById(hdrTree, "room-tab-shell-t-shell-finished"), null, "finished shell must be excluded");
});

test("Deliverable 2B: Room shell tab switching preserves owning agent context across Room & Sidebar, stops window_drag propagation, spawns + Shell in Room, and closes active shell back to agent", async () => {
  const origFetch = globalThis.fetch;
  globalThis.fetch = async () => ({
    ok: true,
    status: 200,
    headers: { get: () => null },
    text: async () => JSON.stringify({ items: [], diff: {} }),
    json: async () => ({ items: [], diff: {} }),
  });

  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const env = resetHerdrTestEnv({
    spaces: [
      {
        id: "sp-agent-1",
        name: "CoderSpace",
        named: false,
        machine: null,
        tabs: [
          { id: "tab-1", name: "Coder One", index: 0, named: true },
          { id: "tab-2", name: "Shell", index: 1, named: false },
        ],
      },
    ],
    panes: [
      { pane: "pane-agent-1", terminal: "t1", tab: "tab-1" },
      { pane: "pane-shell-1", terminal: "t-shell-1", tab: "tab-2" },
    ],
    agents: [
      { address: "t1", status: "working", space: "sp-agent-1", space_name: "CoderSpace", tab: "tab-1", tab_index: 0, tab_name: "Coder One" },
    ],
    terminals: [
      {
        address: "t1",
        name: "coder-b1",
        state: "live",
        status: "working",
        cwd: "/workspace/.herdr/worktrees/run-1",
        program: { key: "claude", name: "Claude Code", shell: false, agent: true },
        labels: {
          "team.title": "Coder One",
          "team.run": "run-1",
          "team.bead": "b-1",
          "team.agent": "coder",
        },
      },
      {
        address: "t-shell-1",
        name: "companion-zsh",
        state: "live",
        cwd: "/tmp",
        program: { key: "zsh", name: "zsh", shell: true, agent: false },
        labels: {},
      },
    ],
    focused: { address: "t1", agent: "t1", terminal: "t1" },
  });
  env.sharedMap.set("team.selectedTerminal", "t1");
  env.sharedMap.set("team.view", "room");

  try {
    const state = makeBaseState({
      identityContext: idCtx,
      identityStatus: "ready",
      agentProfiles: [
        {
          slug: "coder",
          display_name: "Coder One",
          harness: "claude",
          model: "sonnet",
          role: "Implementer",
          markdown: "---\nslug: coder\nname: Coder One\nharness: claude\nmodel: sonnet\nrole: Implementer\n---\n",
        },
      ],
      beads: [{ id: "b-1", title: "Preserve Context Bead", status: "in_progress", priority: 2 }],
      runs: [
        {
          id: "run-1",
          bead_id: "b-1",
          agent: "coder",
          machine: "core:A-local",
          terminal: "core:A-local/t1",
          repo: "/workspace/repo",
          worktree: "/workspace/.herdr/worktrees/run-1",
          worktree_kept: true,
          status: "running",
        },
      ],
      messages: [
        {
          id: "m-q1",
          from_addr: "human",
          to_addr: "core:A-local/t1",
          kind: "request",
          status: "queued",
          attempts: 0,
          body: "Queued for owning agent",
          created_at: "2026-12-10T02:00:00Z",
        },
      ],
    });

    const hdrView = createView("room-header", {}, state);
    const drawerView = createView("room-drawer", {}, state);
    const composerView = createView("room-composer", {}, state);
    const sidebarView = createView("sidebar", {}, state);

    // 1. Verify tooltips + mouse_down:left stop_propagation on all Room tab controls inside window_drag header
    const hdrTreeInitial = renderWithGuard(env, () =>
      roomMod.renderRoomHeader(hdrView, env.createCx(), env.theme, state),
    );
    assertVisitedTooltips(hdrTreeInitial, "room-header-with-tabs");
    assertNonEchoTooltips(hdrTreeInitial, "room-header-with-tabs");

    for (const tabId of [
      "room-tab-agent",
      "room-tab-shell-t-shell-1",
      "room-tab-shell-close-t-shell-1",
      "room-tab-new-shell",
    ]) {
      const tabEl = findById(hdrTreeInitial, tabId);
      assert.ok(tabEl, `expected #${tabId}`);
      const downFn = tabEl._handlers?.["mouse_down:left"];
      assert.equal(typeof downFn, "function", `#${tabId} must handle mouse_down:left inside window_drag header`);
      const mCx = env.createCx();
      downFn({}, mCx);
      assert.equal(mCx.stopped, true, `#${tabId} mouse_down:left must call stop_propagation()`);
    }

    // Click companion shell tab -> preserves selectedTerminal="t1", sets roomActiveTerminal, layout.select before agent.focus
    const shellTab = findById(hdrTreeInitial, "room-tab-shell-t-shell-1");
    assert.ok(shellTab?._handlers?.click, "expected clickable #room-tab-shell-t-shell-1");

    env.runCalls.length = 0;
    shellTab._handlers.click({}, env.createCx());

    assert.equal(env.sharedMap.get("team.selectedTerminal"), "t1");
    assert.equal(env.sharedMap.get("team.roomActiveTerminal"), "t-shell-1");
    assert.equal(env.sharedMap.get("team.view"), "room");

    const selectIdx = env.runCalls.findIndex(
      (c) => c.cmd === "layout.select" && c.args?.stack === "team-stage" && c.args?.child === "room-stage",
    );
    const focusIdx = env.runCalls.findIndex(
      (c) => c.cmd === "agent.focus" && c.args?.terminal === "t-shell-1",
    );
    assert.ok(selectIdx >= 0, "expected layout.select room-stage on shell tab click");
    assert.ok(focusIdx > selectIdx, "expected layout.select room-stage strictly before agent.focus");

    // 2. While Herdr reports the shell terminal as focused, Room views & Sidebar remain anchored to agent "t1"
    env.focused = { terminal: "t-shell-1", agent: null };

    const roomCtx = roomContextMod.getRoomContext(state, hdrView);
    assert.ok(roomCtx, "expected getRoomContext to resolve owning agent");
    assert.equal(roomCtx.address, "t1");
    assert.equal(roomCtx.displayName, "Coder One");
    assert.equal(roomCtx.beadId, "b-1");
    assert.equal(roomCtx.profile?.slug, "coder");

    const hdrTreeOnShell = renderWithGuard(env, () =>
      roomMod.renderRoomHeader(hdrView, env.createCx(), env.theme, state),
    );
    const hdrText = collectText(hdrTreeOnShell).join(" ");
    assert.ok(hdrText.includes("Coder One"), "Room header must still display owning agent name");
    assert.ok(findById(hdrTreeOnShell, "room-hdr-bead-chip"), "Room header must still display owning agent bead chip");
    assert.ok(findById(hdrTreeOnShell, "room-tab-agent"));
    assert.ok(findById(hdrTreeOnShell, "room-tab-shell-t-shell-1"));

    env.sharedMap.set("team.drawerTab", "bead");
    const drBeadTree = renderWithGuard(env, () =>
      roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
    );
    assert.equal(drawerView.drawerTargetTerminalAddr, "t1");
    assert.equal(drawerView.drawerTargetBeadId, "b-1");
    assert.ok(collectText(drBeadTree).join(" ").includes("b-1"));

    env.sharedMap.set("team.drawerTab", "agent");
    renderWithGuard(env, () =>
      roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state),
    );
    await env.flushSpawns();
    assert.equal(drawerView.agentEd.slug, "coder", "Room drawer Agent tab must remain anchored to owning agent profile");

    const compTree = renderWithGuard(env, () =>
      roomMod.renderRoomComposer(composerView, env.createCx(), env.theme, state),
    );
    assert.equal(composerView.composerLastTerminalAddr, "t1");
    assert.ok(findById(compTree, "rm-queued-deliver-m-q1"), "Room composer must keep queued messages for owning agent t1");

    const sbTree = renderWithGuard(env, () =>
      sidebarMod.renderSidebar(sidebarView, env.createCx(), env.theme, state),
    );
    const sbCardT1 = findById(sbTree, "team-agent-card-t1");
    assert.ok(sbCardT1, "expected #team-agent-card-t1 in Sidebar");
    assert.deepEqual(
      getCallArgs(sbCardT1, "bg"),
      [env.theme.selected],
      "owning agent card #team-agent-card-t1 must remain focused in Sidebar while companion shell tab is active",
    );
    assert.equal(findById(sbTree, "team-agent-card-t-shell-1"), null, "shell must not appear as an agent card");

    // 3. Clicking #room-tab-agent clears team.roomActiveTerminal ("") and focuses agent "t1" in room-stage
    env.runCalls.length = 0;
    findById(hdrTreeOnShell, "room-tab-agent")._handlers.click({}, env.createCx());
    assert.equal(env.sharedMap.get("team.roomActiveTerminal"), "");
    assert.equal(env.sharedMap.get("team.selectedTerminal"), "t1");
    assert.equal(env.sharedMap.get("team.view"), "room");
    const agSelectIdx = env.runCalls.findIndex(
      (c) => c.cmd === "layout.select" && c.args?.stack === "team-stage" && c.args?.child === "room-stage",
    );
    const agFocusIdx = env.runCalls.findIndex(
      (c) => c.cmd === "agent.focus" && c.args?.terminal === "t1",
    );
    assert.ok(agSelectIdx >= 0);
    assert.ok(agFocusIdx > agSelectIdx);
    env.focused = { address: "t1", agent: "t1", terminal: "t1" };

    // 4. Clicking #room-tab-new-shell spawns tab.new in the agent's explicit Herdr Space (INV-1) without leaving Room,
    // then focuses new shell on 120ms tick
    const hdrTreeOnAgent = renderWithGuard(env, () =>
      roomMod.renderRoomHeader(hdrView, env.createCx(), env.theme, state),
    );
    env.runCalls.length = 0;
    env.timers.length = 0;
    findById(hdrTreeOnAgent, "room-tab-new-shell")._handlers.click({}, env.createCx());

    assert.equal(env.sharedMap.get("team.view"), "room", "+ Shell in Room must not switch team.view away from room");
    assert.equal(
      env.runCalls.some((c) => c.cmd === "layout.select" && c.args?.child === "shells-stage"),
      false,
      "+ Shell in Room must not jump to shells-stage",
    );
    assert.deepEqual(
      env.runCalls.find((c) => c.cmd === "tab.new")?.args,
      { space: "sp-agent-1", folder: "/workspace/.herdr/worktrees/run-1", focus: false },
    );

    env.spaces.push({
      id: "sp-new",
      name: "ShellSpace",
      named: false,
      machine: null,
      tabs: [{ id: "tab-new", name: "zsh", index: 0, named: false }],
    });
    env.panes.push({ pane: "pane-shell-new", terminal: "t-shell-new", tab: "tab-new" });
    env.terminals.push({
      address: "t-shell-new",
      name: "spawned-shell",
      state: "live",
      cwd: "/workspace/.herdr/worktrees/run-1",
      program: { key: "zsh", name: "zsh", shell: true, agent: false },
      labels: {},
    });
    env.runCalls.length = 0;
    env.runAfterTimers(120);

    assert.equal(env.sharedMap.get("team.selectedTerminal"), "t1");
    assert.equal(env.sharedMap.get("team.roomActiveTerminal"), "t-shell-new");
    assert.equal(env.sharedMap.get("team.view"), "room");
    const newSelectIdx = env.runCalls.findIndex(
      (c) => c.cmd === "layout.select" && c.args?.stack === "team-stage" && c.args?.child === "room-stage",
    );
    const newFocusIdx = env.runCalls.findIndex(
      (c) => c.cmd === "agent.focus" && c.args?.terminal === "t-shell-new",
    );
    assert.ok(newSelectIdx >= 0, "expected layout.select room-stage on 120ms new-shell focus");
    assert.ok(newFocusIdx > newSelectIdx, "expected layout.select before agent.focus for new shell");

    // 5. Clicking #room-tab-shell-close-t-shell-new stops propagation, never focuses closed shell, kills shell, and restores Room focus to owning agent "t1"
    env.focused = { terminal: "t-shell-new", agent: null };
    env.runCalls.length = 0;
    const hdrTreeWithNew = renderWithGuard(env, () =>
      roomMod.renderRoomHeader(hdrView, env.createCx(), env.theme, state),
    );
    const closeNewBtn = findById(hdrTreeWithNew, "room-tab-shell-close-t-shell-new");
    assert.ok(closeNewBtn?._handlers?.click, "expected clickable #room-tab-shell-close-t-shell-new");
    const closeClickCx = env.createCx();
    closeNewBtn._handlers.click({}, closeClickCx);
    assert.equal(
      closeClickCx.stopped,
      true,
      "clicking #room-tab-shell-close-t-shell-new must call stop_propagation()",
    );

    // Support either 1-click close or 2-click armed confirmation
    if (!env.runCalls.some((c) => c.cmd === "terminal.kill" && c.args?.terminal === "t-shell-new")) {
      const hdrTreeArmed = renderWithGuard(env, () =>
        roomMod.renderRoomHeader(hdrView, env.createCx(), env.theme, state),
      );
      const closeArmedCx = env.createCx();
      findById(hdrTreeArmed, "room-tab-shell-close-t-shell-new")._handlers.click({}, closeArmedCx);
      assert.equal(
        closeArmedCx.stopped,
        true,
        "confirming #room-tab-shell-close-t-shell-new must call stop_propagation()",
      );
    }

    assert.equal(
      env.runCalls.some((c) => c.cmd === "agent.focus" && c.args?.terminal === "t-shell-new"),
      false,
      "closing #room-tab-shell-close-t-shell-new must not trigger agent.focus to the closed shell",
    );
    assert.ok(
      env.runCalls.some((c) => c.cmd === "terminal.kill" && c.args?.terminal === "t-shell-new"),
      "expected terminal.kill for closed shell tab",
    );
    assert.equal(env.sharedMap.get("team.selectedTerminal"), "t1");
    assert.equal(env.sharedMap.get("team.roomActiveTerminal") || "", "");
    assert.ok(
      env.runCalls.some((c) => c.cmd === "agent.focus" && c.args?.terminal === "t1"),
      "closing active shell tab must restore focus to owning agent t1",
    );

    // 6. Right-clicking #room-tab-shell-... must NOT bubble into opening agent-menu
    env.openOverlayCalls.length = 0;
    dispatchBubbledMouseDown(hdrTreeInitial, "room-tab-shell-t-shell-1", "right", env);
    dispatchBubbledMouseDown(hdrTreeInitial, "room-tab-shell-close-t-shell-1", "right", env);
    assert.equal(
      env.openOverlayCalls.some((c) => c?.props?.overlayKind === "agent-menu"),
      false,
      "right-clicking companion shell tab controls must never open agent-menu",
    );

    // 7. External Ctrl-D shell exit: t-shell-1 transitions to state="finished" while focused and roomActiveTerminal="t-shell-1"
    env.sharedMap.set("team.selectedTerminal", "t1");
    env.sharedMap.set("team.roomActiveTerminal", "t-shell-1");
    env.focused = { terminal: "t-shell-1", agent: null };
    const shellTerm1 = env.terminals.find((term) => term.address === "t-shell-1");
    assert.ok(shellTerm1, "expected t-shell-1 in env.terminals");
    shellTerm1.state = "finished";

    const roomCtxAfterCtrlD = roomContextMod.getRoomContext(state, hdrView);
    assert.ok(roomCtxAfterCtrlD, "expected getRoomContext to resolve owning agent after Ctrl-D shell exit");
    assert.equal(
      roomCtxAfterCtrlD.address,
      "t1",
      "Ctrl-D finished companion shell must never hijack getRoomContext away from t1",
    );

    const hdrTreeAfterCtrlD = renderWithGuard(env, () =>
      roomMod.renderRoomHeader(hdrView, env.createCx(), env.theme, state),
    );
    assert.equal(findById(hdrTreeAfterCtrlD, "room-tab-shell-t-shell-1"), null);
    env.runCalls.length = 0;
    findById(hdrTreeAfterCtrlD, "room-tab-agent")._handlers.click({}, env.createCx());
    assert.equal(env.sharedMap.get("team.selectedTerminal"), "t1");
    assert.equal(env.sharedMap.get("team.roomActiveTerminal") || "", "");
    assert.ok(
      env.runCalls.some((c) => c.cmd === "agent.focus" && c.args?.terminal === "t1"),
      "clicking #room-tab-agent after Ctrl-D shell exit must focus owning agent t1",
    );
  } finally {
    await env.flushSpawns();
    globalThis.fetch = origFetch;
  }
});

test("Deliverable 3A: herdr/layouts/team.json frameless chrome keeps titlebar none and places window_drag header blocks at the top of every surface", () => {
  const layoutPath = path.join(REPO_ROOT, "herdr", "layouts", "team.json");
  const layout = JSON.parse(fs.readFileSync(layoutPath, "utf8"));

  assert.equal(layout.titlebar, "none");

  // 1. Sidebar top drag strip above team-sidebar
  const sidebar = findLayoutNode(layout, "sidebar");
  assert.ok(sidebar, "expected sidebar in team.json");
  assert.equal(sidebar.type, "column");
  const sidebarTop = sidebar.children?.[0];
  assert.ok(sidebarTop, "expected first child in sidebar");
  assert.equal(sidebarTop.id, "sidebar-top");
  assert.equal(sidebarTop.window_drag, true);
  assert.equal(sidebarTop.content?.mod, "team");
  assert.equal(sidebarTop.content?.props?.role, "sidebar-top");
  assert.ok(findLayoutNode(sidebar, "team-sidebar"), "expected team-sidebar below sidebar-top");

  // 2. room-stage: room-header sits at top of room-stage spanning full width above room-main and room-drawer
  const roomStage = findLayoutNode(layout, "room-stage");
  assert.ok(roomStage, "expected room-stage in team.json");
  assert.equal(roomStage.type, "column");
  const roomHeader = roomStage.children?.[0];
  assert.ok(roomHeader, "expected first child in room-stage");
  assert.equal(roomHeader.id, "room-header");
  assert.equal(roomHeader.window_drag, true);
  assert.equal(roomHeader.content?.props?.role, "room-header");

  const roomRest = { id: "__room_rest__", children: (roomStage.children || []).slice(1) };
  const roomMain = findLayoutNode(roomRest, "room-main");
  const roomDrawer = findLayoutNode(roomRest, "room-drawer");
  assert.ok(roomMain, "expected room-main below room-header");
  assert.ok(roomDrawer, "expected room-drawer preserved below room-header");
  assert.equal(findLayoutNode(roomMain, "room-header"), null, "room-header must not remain nested inside room-main");

  // 3. shells-stage: shells-header sits at top of shells-stage spanning full width above shells-list and shells-main
  const shellsStage = findLayoutNode(layout, "shells-stage");
  assert.ok(shellsStage, "expected shells-stage in team.json");
  assert.equal(shellsStage.type, "column");
  const shellsHeader = shellsStage.children?.[0];
  assert.ok(shellsHeader, "expected first child in shells-stage");
  assert.equal(shellsHeader.id, "shells-header");
  assert.equal(shellsHeader.window_drag, true);
  assert.equal(shellsHeader.content?.props?.role, "shells-header");

  const shellsRest = { id: "__shells_rest__", children: (shellsStage.children || []).slice(1) };
  const shellsList = findLayoutNode(shellsRest, "shells-list");
  const shellsMain = findLayoutNode(shellsRest, "shells-main");
  assert.ok(shellsList, "expected shells-list preserved below shells-header");
  assert.ok(shellsMain, "expected shells-main below shells-header");
  assert.equal(findLayoutNode(shellsMain, "shells-header"), null, "shells-header must not remain nested inside shells-main");

  // 4. panel-stage: panel-header sits at top of panel-stage above panel
  const panelStage = findLayoutNode(layout, "panel-stage");
  assert.ok(panelStage, "expected panel-stage in team.json");
  assert.equal(panelStage.type, "column");
  const panelHeader = panelStage.children?.[0];
  assert.ok(panelHeader, "expected first child in panel-stage");
  assert.equal(panelHeader.id, "panel-header");
  assert.equal(panelHeader.window_drag, true);
  assert.equal(panelHeader.content?.mod, "team");
  assert.equal(panelHeader.content?.props?.role, "panel-header");
  const panelRest = { id: "__panel_rest__", children: (panelStage.children || []).slice(1) };
  const panelBlock = findLayoutNode(panelRest, "panel");
  assert.ok(panelBlock, "expected panel block below panel-header");
  assert.equal(panelBlock.content?.props?.role, "panel");

  // 5. TeamMod registers sidebar-top and panel-header without falling back to full sidebar
  const env = resetHerdrTestEnv();
  const sbTopView = createView("sidebar-top", {}, makeBaseState());
  const sbTopTree = renderWithGuard(env, () => sbTopView.render(env.createCx()));
  assert.ok(sbTopTree);
  assert.equal(findById(sbTopTree, "team-agent-list"), null, "sidebar-top role must not fall back to full sidebar");

  const panelHdrView = createView("panel-header", {}, makeBaseState());
  const panelHdrTree = renderWithGuard(env, () => panelHdrView.render(env.createCx()));
  assert.ok(panelHdrTree);
  assert.equal(findById(panelHdrTree, "team-agent-list"), null, "panel-header role must not fall back to full sidebar");
});

test("Deliverable 3B: Window caption buttons render on Windows/Linux across room-header, shells-header, and panel-header (not sidebar-top), stop mouse_down propagation, dispatch window commands, toggle Maximize/Restore tooltip, and hide on macOS or null window", async () => {
  const origFetch = globalThis.fetch;
  globalThis.fetch = async () => ({
    ok: true,
    status: 200,
    headers: { get: () => null },
    text: async () => "{}",
    json: async () => ({}),
  });

  const makeWin = (platform, buttons, maximized = false) => ({
    platform,
    titlebar: "none",
    buttons,
    maximized,
    fullscreen: false,
    active: true,
    visible: true,
  });

  const env = resetHerdrTestEnv({
    window: makeWin("windows", true, false),
    agents: [{ address: "t1", status: "idle" }],
    terminals: [
      {
        address: "t1",
        name: "coder-1",
        state: "live",
        status: "idle",
        cwd: "/workspace/repo",
        program: { key: "claude", name: "Claude Code", shell: false, agent: true },
        labels: { "team.agent": "coder" },
      },
      {
        address: "t10",
        name: "zsh-1",
        state: "live",
        cwd: "/workspace/repo",
        program: { key: "zsh", name: "zsh", shell: true, agent: false },
      },
    ],
    focused: { address: "t1", agent: "t1", terminal: "t1" },
  });
  env.sharedMap.set("team.selectedTerminal", "t1");
  env.sharedMap.set("team.selectedShell", "t10");
  env.sharedMap.set("team.view", "board");

  try {
    const state = makeBaseState({
      identityContext: makeBaseIdentityCtx("dev-box-01"),
      identityStatus: "ready",
      agentProfiles: [{ slug: "coder", display_name: "Coder", harness: "claude", model: "sonnet", role: "Worker" }],
    });

    const roles = ["room-header", "shells-header", "panel-header"];
    const views = Object.fromEntries(roles.map((r) => [r, createView(r, {}, state)]));
    const sbTopView = createView("sidebar-top", {}, state);

    for (const platform of ["windows", "linux"]) {
      env.window = makeWin(platform, true, false);

      // sidebar-top on Windows/Linux must NOT duplicate caption buttons (only right-hand stage headers carry them)
      const sbTopTree = renderWithGuard(env, () => sbTopView.render(env.createCx()));
      assert.equal(findById(sbTopTree, "team-agent-list"), null, `sidebar-top (${platform}) must not fall back to full sidebar`);
      assert.equal(findById(sbTopTree, "team-win-minimize"), null, `sidebar-top (${platform}) must not render #team-win-minimize`);
      assert.equal(findById(sbTopTree, "team-win-maximize"), null, `sidebar-top (${platform}) must not render #team-win-maximize`);
      assert.equal(findById(sbTopTree, "team-win-close"), null, `sidebar-top (${platform}) must not render #team-win-close`);

      for (const role of roles) {
        env.window = makeWin(platform, true, false);
        const tree = renderWithGuard(env, () => views[role].render(env.createCx()));
        assert.equal(findById(tree, "team-agent-list"), null, `${role} (${platform}) must not fall back to ROLES.sidebar`);
        const minBtn = findById(tree, "team-win-minimize");
        const maxBtn = findById(tree, "team-win-maximize");
        const closeBtn = findById(tree, "team-win-close");
        assert.ok(minBtn, `${role} (${platform}): expected #team-win-minimize`);
        assert.ok(maxBtn, `${role} (${platform}): expected #team-win-maximize`);
        assert.ok(closeBtn, `${role} (${platform}): expected #team-win-close`);

        assertVisitedTooltips(tree, `${role}-${platform}`);
        assertNonEchoTooltips(tree, `${role}-${platform}`);

        // Each button must stop left mouse_down propagation so clicking caption buttons never drags the window
        for (const [btnId, btnEl] of [
          ["team-win-minimize", minBtn],
          ["team-win-maximize", maxBtn],
          ["team-win-close", closeBtn],
        ]) {
          const downFn = btnEl._handlers?.["mouse_down:left"];
          assert.equal(typeof downFn, "function", `${role} (${platform}): ${btnId} must handle mouse_down:left`);
          const mCx = env.createCx();
          downFn({}, mCx);
          assert.equal(mCx.stopped, true, `${role} (${platform}): ${btnId} mouse_down:left must call stop_propagation()`);
        }

        assert.match(lastTooltip(maxBtn), /Maximize/);

        env.runCalls.length = 0;
        minBtn._handlers.click({}, env.createCx());
        maxBtn._handlers.click({}, env.createCx());
        closeBtn._handlers.click({}, env.createCx());
        assert.deepEqual(
          env.runCalls.map((c) => c.cmd),
          ["window.minimize", "window.maximize", "window.close"],
          `${role} (${platform}): caption clicks must dispatch window commands`,
        );

        // Maximized=true switches #team-win-maximize tooltip to "Restore"
        env.window = makeWin(platform, true, true);
        const maxTree = renderWithGuard(env, () => views[role].render(env.createCx()));
        assertVisitedTooltips(maxTree, `${role}-${platform}-maximized`);
        assertNonEchoTooltips(maxTree, `${role}-${platform}-maximized`);
        const restoreBtn = findById(maxTree, "team-win-maximize");
        assert.ok(restoreBtn);
        assert.match(lastTooltip(restoreBtn), /Restore/);
      }
    }

    // Empty-state room-header (no agent focused) and shells-header (no shell selected) also keep caption buttons on Windows
    env.window = makeWin("windows", true, false);
    env.agents = [];
    env.terminals = [];
    env.focused = null;
    env.sharedMap.set("team.selectedTerminal", "");
    env.sharedMap.set("team.selectedShell", "");
    for (const role of ["room-header", "shells-header"]) {
      const emptyTree = renderWithGuard(env, () => views[role].render(env.createCx()));
      assert.ok(findById(emptyTree, "team-win-minimize"), `${role} empty state must still render #team-win-minimize`);
      assert.ok(findById(emptyTree, "team-win-maximize"), `${role} empty state must still render #team-win-maximize`);
      assert.ok(findById(emptyTree, "team-win-close"), `${role} empty state must still render #team-win-close`);
      assertVisitedTooltips(emptyTree, `${role}-empty-windows`);
      assertNonEchoTooltips(emptyTree, `${role}-empty-windows`);
    }

    // Hidden when buttons=false (macOS), env.window === null, or checking() === true
    const hiddenCases = [
      { label: "macos buttons=false", window: makeWin("macos", false, false), checking: false },
      { label: "window=null", window: null, checking: false },
      { label: "checking=true", window: makeWin("windows", true, false), checking: true },
    ];
    for (const hc of hiddenCases) {
      env.window = hc.window;
      env.checking = hc.checking;
      for (const role of roles) {
        const tree = renderWithGuard(env, () => views[role].render(env.createCx()));
        assert.equal(findById(tree, "team-agent-list"), null, `${role} (${hc.label}) must not fall back to ROLES.sidebar`);
        assert.equal(findById(tree, "team-win-minimize"), null, `${role} (${hc.label}): minimize must be hidden`);
        assert.equal(findById(tree, "team-win-maximize"), null, `${role} (${hc.label}): maximize must be hidden`);
        assert.equal(findById(tree, "team-win-close"), null, `${role} (${hc.label}): close must be hidden`);
      }
    }
    env.checking = false;
  } finally {
    env.checking = false;
    await env.flushSpawns();
    globalThis.fetch = origFetch;
  }
});
