import { GRAPHITE_THEME, renderNodeToHtml, wrapDesktopShell } from "../renderer.mjs";
import { sanitizeTree } from "../sanitize.mjs";
import { createView, setupEnv } from "./env.mjs";

export function buildShot3Board() {
  const env = setupEnv({ viewId: "board", project: "acme-api" });
  const cx = env.createCx();
  const { view: sbView, state } = createView(env, "sidebar");
  const sbTree = sanitizeTree(sbView.render(cx));

  const { view: boardView } = createView(env, "panel", {}, state);
  const boardTree = sanitizeTree(boardView.render(cx));

  // Right-click Board Card Context Menu over acme-103 in Awaiting merge column
  const targetBead = state.beads.find((b) => b.id === "acme-103");
  const menuProps = {
    overlay: "ov-bead-menu",
    overlayKind: "bead-menu",
    bead: targetBead,
    liveTermAddr: "dev-box-01/rev-103",
    column: "Awaiting merge",
  };
  const { view: ovView } = createView(env, "overlay", menuProps, state);
  const prevProps = env.props;
  env.props = menuProps;
  const menuTree = sanitizeTree(ovView.render(cx));
  env.props = prevProps;

  const t = GRAPHITE_THEME;
  const overlayHtml = `
    <div style="position:absolute;left:835px;top:248px;width:256px;height:420px;border-radius:10px;border:1px solid ${t.border};box-shadow:0 18px 42px rgba(0,0,0,0.62);overflow:hidden;z-index:50;">
      ${renderNodeToHtml(menuTree)}
    </div>
  `;

  return wrapDesktopShell({
    sidebarHtml: renderNodeToHtml(sbTree),
    stageHtml: renderNodeToHtml(boardTree),
    overlayHtml,
  });
}

export function buildShot4Inbox() {
  const env = setupEnv({ viewId: "inbox", project: "acme-api" });
  const cx = env.createCx();
  const { view: sbView, state } = createView(env, "sidebar");
  const sbTree = sanitizeTree(sbView.render(cx));

  // Keep Inbox focused on the 2-question live prompt card + OUTSIDE / HELD WEBHOOKS
  // so both are cleanly visible without pushing actions below the fold.
  const recentIso = new Date(Date.now() - 180 * 1000).toISOString();
  const inboxBeads = [
    ...state.beads.map((b) => {
      if (b.id === "acme-104") return { ...b, status: "in_progress", labels: ["project:acme-api"], updated_at: recentIso };
      if (b.id === "acme-103") return { ...b, status: "in_progress", labels: ["project:acme-api", "security"] };
      return b;
    }),
    {
      id: "acme-109",
      title: "Backfill Redis fallback metrics",
      status: "in_progress",
      priority: 2,
      labels: ["project:acme-api", "stage:failed"],
      updated_at: recentIso,
    },
  ];
  const inboxRuns = [
    ...state.runs.map((r) => (
      r.id === "run-104" ? { ...r, started_at: recentIso, updated_at: recentIso } : r
    )),
    {
      id: "run-109",
      bead_id: "acme-109",
      agent: "coder",
      project: "acme-api",
      machine: "core:demo-box-01",
      terminal: "core:demo-box-01/coder-109",
      lead_addr: "core:demo-box-01/lead-01",
      status: "exited_unreported",
      worktree_kept: true,
      started_at: recentIso,
      updated_at: recentIso,
    },
  ];
  const inboxWebhookEvents = state.webhookEvents.map((ev) => (
    ev.id === "whev-1"
      ? {
          ...ev,
          rendered_prompt:
            "Inbound webhook 'github-ci' (workflow_run): CI failed on feat/acme-101-rate-limit.",
        }
      : ev
  ));
  const inboxState = { ...state, beads: inboxBeads, runs: inboxRuns, webhookEvents: inboxWebhookEvents };

  const { view: inboxView } = createView(env, "panel", {}, inboxState);
  inboxView.inbox.promptDetailsByAddr["dev-box-01/plan-104"] = {
    key: "dev-box-01/plan-104|2|Choose cache eviction and staging rollout strategy",
    loading: false,
    error: "",
    data: {
      current_tab: 1,
      answered: [true, false],
      questions: [
        {
          header: "Cache",
          question: "Which cache eviction policy should token-store use under memory pressure?",
          multiSelect: false,
          options: [
            { label: "LRU + TTL (Recommended)", description: "Evicts least-recently-used entries after 15m TTL." },
            { label: "LFU bounded", description: "Prioritizes hot tokens with higher CPU overhead." },
          ],
        },
        {
          header: "Rollout",
          question: "How should we roll out the new rate limiter to staging?",
          multiSelect: false,
          options: [
            { label: "Canary 10%", description: "Enable on 10% of API workers with instant rollback." },
            { label: "Shadow mode", description: "Log limit decisions without rejecting requests." },
          ],
        },
      ],
    },
  };
  inboxView.inbox.promptSelectionsByAddr["dev-box-01/plan-104"] = {
    0: { optionIndex: 0, useCustom: false, customText: "" },
    1: { useCustom: true, customText: "Canary 25% with Prometheus alert gate" },
  };
  inboxView.inbox.multiCustomKey = "dev-box-01/plan-104|1";
  inboxView.inbox.multiCustomFocused = true;
  inboxView.inbox.multiCustomInput.set_value("Canary 25% with Prometheus alert gate");
  inboxView.inbox.target = "dev-box-01/coder-101";

  const inboxTree = sanitizeTree(inboxView.render(cx));

  return wrapDesktopShell({
    sidebarHtml: renderNodeToHtml(sbTree),
    stageHtml: renderNodeToHtml(inboxTree),
  });
}

export function buildShot11Overview() {
  const env = setupEnv({ viewId: "overview", project: "all" });
  const standaloneTerm = {
    address: "local/standalone-01",
    name: "API Schema Audit",
    state: "live",
    status: "working",
    turn: 5,
    cwd: "/home/dev/work/acme-web",
    program: { key: "opencode", name: "OpenCode", agent: true },
    labels: {},
  };
  env.terminals.push(standaloneTerm);
  env.agents.push({
    address: standaloneTerm.address,
    status: standaloneTerm.status,
    app: standaloneTerm.program.key,
    focused: false,
    seq: 90,
    program: standaloneTerm.program,
  });

  const cx = env.createCx();
  const { view: sbView, state } = createView(env, "sidebar");
  const sbTree = sanitizeTree(sbView.render(cx));

  const { view: ovView } = createView(env, "panel", {}, state);
  const nowMs = Date.now();
  const isoAgo = (sec) => new Date(nowMs - sec * 1000).toISOString();
  const summaryItems = [
    {
      address: "dev-box-01/plan-104",
      name: "Planner",
      machine: "dev-box-01",
      where: "dev-box-01",
      harness: "agy",
      status: "blocked",
      cwd: "/home/dev/work/.herdr-worktrees/acme-104-planner",
      task: "Select cache eviction policy and staging rollout plan for token store.",
      done: "Benchmarked LRU + TTL and LFU bounded hit rates under burst load.",
      now: "Waiting for operator choice on eviction strategy and canary percentage.",
      mode: "llm",
      cached: false,
      updated_at: isoAgo(18),
      journal: [{ ts: isoAgo(120), text: "Benchmarked LRU + TTL and LFU bounded hit rates under burst load." }],
    },
    {
      address: "dev-box-01/coder-101",
      name: "Coder",
      machine: "dev-box-01",
      where: "dev-box-01",
      harness: "claude",
      status: "working",
      cwd: "/home/dev/work/.herdr-worktrees/acme-101-coder",
      task: "Add sliding-window rate limiting on POST /v1/token with 429 headers.",
      done: "Implemented SlidingWindowLimiter and added three passing pytest checks.",
      now: "Running full auth integration suite before updating bead diff summary.",
      mode: "llm",
      cached: false,
      updated_at: isoAgo(12),
      journal: [
        { ts: isoAgo(480), text: "Added 3 burst, 429 header, and window-expiry pytest checks." },
        { ts: isoAgo(95), text: "Verified 3 rate-limit tests pass in 0.42s via pytest." },
        { ts: isoAgo(12), text: "Running full auth integration suite before updating diff." },
      ],
    },
    {
      address: "local/standalone-01",
      name: "API Schema Audit",
      machine: "local",
      where: "local",
      harness: "opencode",
      status: "working",
      cwd: "/home/dev/work/acme-web",
      task: "Audit OpenAPI response types against frontend TypeScript client models.",
      done: "Fixed mismatched 429 error payload fields in src/api/client.ts.",
      now: "Running npm typecheck across workspace packages.",
      mode: "llm",
      cached: false,
      updated_at: isoAgo(25),
    },
    {
      address: "dev-box-01/lead-01",
      name: "Floor Lead",
      machine: "dev-box-01",
      where: "dev-box-01",
      harness: "claude",
      status: "idle",
      cwd: "/home/dev/work/acme-api",
      task: "Coordinate Auth & Resilience Milestone across acme-api workers.",
      done: "Dispatched acme-101 to Coder and acme-103 OAuth check to Reviewer.",
      now: "Monitoring active Coder and Planner workers for completion.",
      mode: "llm",
      cached: true,
      updated_at: isoAgo(95),
    },
    {
      address: "dev-box-01/rev-103",
      name: "Reviewer",
      machine: "dev-box-01",
      where: "dev-box-01",
      harness: "codex",
      status: "done",
      cwd: "/home/dev/work/acme-api",
      task: "Review OAuth callback redirect allowlist validation in acme-103.",
      done: "Verified 14 negative redirect_uri tests and marked acme-103 ready for review.",
      now: "Waiting for next instruction.",
      mode: "llm",
      cached: true,
      updated_at: isoAgo(160),
    },
    {
      address: "dev-box-01/docs-105",
      name: "Tech Writer",
      machine: "dev-box-01",
      where: "dev-box-01",
      harness: "pi",
      status: "idle",
      cwd: "/home/dev/work/acme-api",
      task: "Document 429 Retry-After headers and /v1/health fields in docs/API.md.",
      done: "Drafted endpoint schema table and health check curl examples.",
      now: "Waiting for acme-101 final header names before committing docs.",
      mode: "heuristic",
      cached: true,
      updated_at: isoAgo(240),
    },
    {
      address: "local/coder-102",
      name: "Coder (Tests)",
      machine: "local",
      where: "local",
      harness: "claude",
      status: "done",
      cwd: "/home/dev/work/acme-web",
      task: "Write SQLite busy-timeout retry tests for acme-102.",
      done: "Added lock-contention test fixtures and backoff assertions.",
      now: "Waiting for acme-101 rate-limit merge before final run.",
      mode: "llm",
      cached: true,
      updated_at: isoAgo(110),
    },
    {
      address: "local/lead-docs",
      name: "Docs Lead",
      machine: "local",
      where: "local",
      harness: "claude",
      status: "idle",
      cwd: "/home/dev/work/acme-web",
      task: "Track acme-web release checklist and test coverage updates.",
      done: "Confirmed SQLite retry test bead acme-102 is ready for pickup.",
      now: "Idle with no active workers running.",
      mode: "llm",
      cached: true,
      updated_at: isoAgo(420),
    },
  ];
  const byAddr = {};
  for (const it of summaryItems) {
    byAddr[it.address] = it;
    if (it.address.startsWith("local/")) byAddr[it.address.slice(6)] = it;
  }
  ovView.overview.loadedOnce = true;
  ovView.overview.loading = false;
  ovView.overview.rawItems = summaryItems;
  ovView.overview.itemsByAddr = byAddr;
  ovView.overview.meta = { llm_configured: true, llm_model: "inception/mercury-3", error: "", llm_error: "" };
  const ovTree = sanitizeTree(ovView.render(cx));
  return wrapDesktopShell({ sidebarHtml: renderNodeToHtml(sbTree), stageHtml: renderNodeToHtml(ovTree), statusRight: "dev-box-01  |  all projects  |  8 live terminals" });
}
