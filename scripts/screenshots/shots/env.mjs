import "../../../tests/_herdr_loader.mjs";
import { defaultWindow, resetHerdrTestEnv } from "../../../tests/_herdr_loader.mjs";
import { GRAPHITE_THEME } from "../renderer.mjs";
import {
  buildDemoBeads,
  buildDemoMessages,
  buildDemoProfiles,
  buildDemoRuns,
  buildDemoTeams,
  buildDemoTerminalsAndAgents,
} from "./fixtures.mjs";

const mainMod = await import("../../../herdr/mods/team/main.js");
const TeamMod = mainMod.default;

export function buildDemoConfig() {
  return {
    bd_url: "http://192.0.2.10:8420",
    hub_url: "http://192.0.2.10:8421",
    bd_token_file: "~/.config/herdr-team/bd-token",
    hub_token_file: "~/.config/herdr-team/hub-token",
    default_machine: "dev-box-01",
    hub_machine: "dev-box-01",
    default_repo: "/home/dev/work/acme-api",
    worktree_root: "/home/dev/work/.herdr-worktrees",
    worktree_roots: {
      local: "~/.herdr/worktrees",
      "dev-box-01": "/home/dev/work/.herdr-worktrees",
    },
    repos: {
      local: "/home/dev/work/acme-api",
      "dev-box-01": "/home/dev/work/acme-api",
    },
    agents_dir: "~/.config/herdr-team/agents",
    teams_dir: "~/.config/herdr-team/teams",
    db_path: "~/.local/state/herdr-team/hub.db",
    max_concurrent_runs: 8,
    idle_watchdog_sec: 60,
    shepherd: {
      enabled: true,
      harness: "pi",
      model: "inception/mercury-3",
      thinking: "medium",
      machine: "dev-box-01",
      bypass_permissions: false,
      custom_prompt: "Prefer existing agents/ profiles and keep team rosters concise.",
    },
    summary: {
      enabled: true,
      api_url: "https://llm.example.test/v1/chat/completions",
      model: "",
      api_key_file: "~/.config/herdr-team/summary-key",
      api_key_env: "",
      auth_provider: "custom-provider",
      max_turns: 3,
      timeout_sec: 25,
      api_key_status: "loaded",
    },
  };
}

function buildDemoIdentityContext() {
  return {
    identityVersion: 1,
    ownCoreId: "demo-local-01",
    ownMachine: "core:demo-local-01",
    ownName: "demo-local-01",
    machinesById: {
      "core:demo-box-01": {
        coreId: "demo-box-01",
        canonicalMachine: "core:demo-box-01",
        alias: "dev-box-01",
        state: "connected",
        host: "",
        target: "",
        via: false,
      },
    },
    aliasToMachine: {
      "dev-box-01": "core:demo-box-01",
    },
    machineToAlias: {
      "core:demo-box-01": "dev-box-01",
    },
    discoveredAt: "2026-04-12T14:20:00Z",
  };
}

function buildDemoChains() {
  return [
    {
      id: "chain-qa-docs",
      name: "QA Pass -> Docs Sync",
      enabled: true,
      trigger_event: "bead.review",
      project: "acme-api",
      machine: "core:demo-box-01",
      repo: "/home/dev/work/acme-api",
      max_hops: 5,
      max_cycles: 2,
      steps: [
        {
          id: "qa",
          name: "QA pass",
          target_mode: "temp",
          agent: "reviewer",
          on_pass: "docs",
          on_fail: "escalate",
          prompt_template: "Verify bead {{bead_id}} tests and edge cases before docs sync.",
        },
        {
          id: "docs",
          name: "Docs sync",
          target_mode: "temp",
          agent: "docs",
          on_pass: "complete",
          on_fail: "escalate",
          prompt_template: "Update API documentation for completed bead {{bead_id}}.",
        },
      ],
      created_at: "2026-04-10T10:30:00Z",
      updated_at: "2026-04-12T14:15:00Z",
    },
  ];
}

function buildDemoAutomations() {
  return [
    {
      id: "auto-triage",
      name: "Morning Triage",
      agent: "orchestrator",
      team_slug: "",
      target_mode: "persistent",
      machine: "core:demo-box-01",
      project: "acme-api",
      repo: "/home/dev/work/acme-api",
      schedule_kind: "weekdays",
      schedule_spec: "09:00",
      interval_sec: 3600,
      timezone: "America/Los_Angeles",
      schedule_label: "Weekdays at 09:00 (America/Los_Angeles)",
      bypass_permissions: false,
      enabled: true,
      prompt:
        "Review open board beads, identify blockers or stalled runs, triage priorities, and post a brief morning plan.",
      last_run_at: "2026-04-12T16:00:00Z",
      next_run_at: "2026-04-13T16:00:00Z",
      updated_at: "2026-04-12T16:00:00Z",
    },
    {
      id: "auto-digest",
      name: "Friday Digest",
      agent: "docs",
      team_slug: "",
      target_mode: "temp",
      machine: "core:demo-box-01",
      project: "acme-api",
      repo: "/home/dev/work/acme-api",
      schedule_kind: "weekly",
      schedule_spec: "fri@17:00",
      interval_sec: 3600,
      timezone: "America/Los_Angeles",
      schedule_label: "Fri at 17:00 (America/Los_Angeles)",
      bypass_permissions: false,
      enabled: true,
      prompt:
        "Summarize this week's closed beads, notable commits, and active handoffs into a concise Friday digest note.",
      last_run_at: "2026-04-10T23:00:00Z",
      next_run_at: "2026-04-17T23:00:00Z",
      updated_at: "2026-04-10T23:00:00Z",
    },
  ];
}

function buildDemoContextRules() {
  return [
    {
      id: "rule-style",
      name: "House Style & Test Gate",
      enabled: true,
      scope_type: "global",
      scope_value: "",
      priority: 50,
      body: "Keep status updates concise. Run pytest and verify all checks pass before calling team complete.",
      created_at: "2026-04-10T10:00:00Z",
      updated_at: "2026-04-10T10:00:00Z",
    },
    {
      id: "rule-api",
      name: "Acme API Security Checks",
      enabled: true,
      scope_type: "project",
      scope_value: "acme-api",
      priority: 100,
      body: "Never log bearer tokens or raw secrets. Validate all input slugs at HTTP boundaries.",
      created_at: "2026-04-10T10:05:00Z",
      updated_at: "2026-04-10T10:05:00Z",
    },
    {
      id: "rule-qa",
      name: "QA Regression Checklist",
      enabled: true,
      scope_type: "folder",
      scope_value: "QA & Review",
      priority: 120,
      body: "Verify negative test cases and edge-case status codes before marking review complete.",
      created_at: "2026-04-10T10:10:00Z",
      updated_at: "2026-04-10T10:10:00Z",
    },
  ];
}

function buildDemoWebhooks() {
  return [
    {
      id: "wh-gh-ci",
      slug: "github-ci",
      name: "GitHub CI Failures",
      enabled: true,
      has_secret: true,
      secret_configured: true,
      require_approval: true,
      target_mode: "persistent",
      agent: "orchestrator",
      team_slug: "",
      project: "acme-api",
      machine: "core:demo-box-01",
      repo: "/home/dev/work/acme-api",
      bypass_permissions: false,
      prompt_template: "Inbound webhook '{{webhook}}' ({{event}}):\n\n{{payload}}",
      held_count: 1,
      hook_path: "/hooks/github-ci",
      last_triggered_at: "2026-04-12T14:24:00Z",
      created_at: "2026-04-10T10:20:00Z",
      updated_at: "2026-04-12T14:24:00Z",
    },
  ];
}

export function buildBaseState(overrides = {}) {
  return {
    beads: buildDemoBeads(),
    readyIds: new Set(["acme-102", "acme-107"]),
    memories: [
      { key: "rate_limit_window", content: "Token endpoint uses 60s sliding window with Redis-free in-memory ring buffer." },
    ],
    runs: buildDemoRuns(),
    messages: buildDemoMessages(),
    questions: [],
    chains: buildDemoChains(),
    chainRuns: [],
    automations: buildDemoAutomations(),
    automationRuns: [
      {
        id: "ar-1",
        automation_id: "auto-triage",
        status: "succeeded",
        trigger_source: "schedule",
        run_id: "run-lead-01",
        terminal: "dev-box-01/lead-01",
        bead_id: "acme-100",
        summary: "Triaged 5 open beads and prioritized acme-101 and acme-103.",
        error: "",
        started_at: "2026-04-12T16:00:02Z",
        ended_at: "2026-04-12T16:00:18Z",
      },
    ],
    contextRules: buildDemoContextRules(),
    webhooks: buildDemoWebhooks(),
    webhookEvents: [
      {
        id: "whev-1",
        webhook_id: "wh-gh-ci",
        webhook_slug: "github-ci",
        webhook_name: "GitHub CI Failures",
        status: "held",
        source_ip: "192.0.2.10",
        event_type: "workflow_run",
        headers: { "x-github-event": "workflow_run", "content-type": "application/json" },
        payload_preview:
          '{"action":"completed","conclusion":"failure","repository":"acme/acme-api","workflow":"ci-pytest"}',
        rendered_prompt:
          "Inbound webhook 'github-ci' (workflow_run): CI workflow 'ci-pytest' failed on acme/acme-api branch feat/acme-101-rate-limit (test_rate_limit_burst).",
        run_id: "",
        terminal: "",
        summary: "",
        error: "",
        received_at: "2026-04-12T14:24:00Z",
        decided_at: null,
      },
    ],
    terminalActivity: {
      "core:demo-box-01/lead-01": { subagents: 1, bg_jobs: 0, summary: "1 claude subagent", sources: ["claude_jsonl"] },
    },
    notes: [],
    teams: buildDemoTeams(),
    agentProfiles: buildDemoProfiles(),
    agentStates: [
      { scope: "global", agent: "coder", memory_md: "- Keep SQLite WAL enabled across test fixtures.", updated_at: "2026-04-12T14:20:00Z" },
    ],
    hubSettings: {
      hub_machine: "dev-box-01",
      max_concurrent_runs: 8,
      idle_watchdog_sec: 60,
      active_runs: 4,
      active_temp_runs: 2,
      shepherd: {
        enabled: true,
        harness: "pi",
        model: "inception/mercury-3",
        thinking: "medium",
        machine: "dev-box-01",
        bypass_permissions: false,
        custom_prompt: "Prefer existing agents/ profiles and keep team rosters concise.",
      },
    },
    bdContext: {
      backend: "dolt",
      database: "acme_beads",
      bd_version: "0.9.4",
    },
    identityStatus: "ready",
    identityError: "",
    identityContext: buildDemoIdentityContext(),
    bdTokenLoaded: true,
    hubTokenLoaded: true,
    hubOnline: true,
    bdOnline: true,
    hasSynced: true,
    offlineReason: "",
    lastSyncMs: Date.now(),
    config: buildDemoConfig(),
    ...overrides,
  };
}

export function setupEnv({
  viewId = "room",
  project = "all",
  focusedAddr = "dev-box-01/coder-101",
  collapsedLeads = ["local/lead-docs"],
  drawerTab = "bead",
} = {}) {
  const { terminals, agents, focused, machines } = buildDemoTerminalsAndAgents({ focusedAddr });
  const env = resetHerdrTestEnv({
    agents,
    terminals,
    focused,
    machines,
    theme: { ...GRAPHITE_THEME },
    home: "/home/dev",
    window: { ...defaultWindow(), platform: "macos", fullscreen: false },
  });
  const origMakeTextState = env.__makeTextState;
  env.__makeTextState = (kind, opts = {}) => {
    const st = origMakeTextState(kind, opts);
    st._placeholder = String(opts?.placeholder ?? "");
    return st;
  };
  env.sharedMap.set("team.view", viewId);
  env.sharedMap.set("team.machineFilter", "all");
  env.sharedMap.set("team.project", project);
  env.sharedMap.set("team.selectedTerminal", focusedAddr);
  env.sharedMap.set("team.collapsedLeads", collapsedLeads);
  env.sharedMap.set("team.drawerTab", drawerTab);
  return env;
}

export function createView(env, role, propOverrides = {}, stateOverrides = {}) {
  const prevChecking = env.checking;
  const prevProps = env.props;
  env.checking = true;
  env.props = { role, ...propOverrides };
  const view = new TeamMod();
  view.init(env.props, env.createCx());
  env.checking = prevChecking;
  env.props = prevProps;

  const state = buildBaseState(stateOverrides);
  view.client.config = state.config;
  view.client.state = state;
  view.client.snapshot = () => ({
    ...view.client.state,
    config: {
      ...view.client.config,
      worktree_roots: { ...(view.client.config.worktree_roots || {}) },
      repos: { ...(view.client.config.repos || {}) },
    },
  });
  return { view, state };
}
