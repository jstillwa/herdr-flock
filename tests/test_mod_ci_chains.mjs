import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  helpersMod,
  automationsMod,
  inboxMod,
  findById,
  collectText,
  renderWithGuard,
  assertVisitedTooltips,
  createView as _createView,
} from "./_mod_test_helpers.mjs";

const createView = (_env, role, state) => _createView(role, {}, state);

test("1. TeamClient applies chains/chainRuns gated on feature and enforces chains actions", async () => {
  const env = resetHerdrTestEnv();
  const { TeamClient } = await import("../herdr/mods/team/client.js");
  const client = new TeamClient();
  client.configLoaded = true;
  client.hubToken = "tok";

  await client.applyHubSnapshot({
    api_version: 1,
    features: ["snapshot", "webhooks", "chains"],
    chains: [{ id: "c1", name: "Review Chain", trigger_event: "bead.review", steps: [] }],
    chain_runs: [{ id: "cr1", chain_id: "c1", status: "halted", bead_id: "herdr-1" }],
  });
  assert.equal(client.state.chains.length, 1);
  assert.equal(client.state.chainRuns.length, 1);

  const requests = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, opts) => {
    requests.push({ url, method: opts?.method || "GET", body: opts?.body ? JSON.parse(opts.body) : null });
    return { status: 200, ok: true, text: async () => JSON.stringify({ id: "cr1", status: "stopped" }) };
  };
  try {
    await client.stopChainRun("cr1");
    assert.equal(requests.length, 1);
    assert.equal(requests[0].method, "POST");
    assert.ok(requests[0].url.endsWith("/chain-runs/cr1/stop"));

    await client.applyHubSnapshot({
      api_version: 1,
      features: ["snapshot"],
      chains: [{ id: "c2" }],
      chain_runs: [{ id: "cr2" }],
    });
    assert.deepEqual(client.state.chains, []);
    assert.deepEqual(client.state.chainRuns, []);
    await assert.rejects(() => client.stopChainRun("cr1"), /unavailable/i);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("2. Automations Studio renders CI loop webhook fields, chains editor, and tooltips with zero render set_value()", async () => {
  const env = resetHerdrTestEnv();
  const cx = env.createCx();

  const chainRec = {
    id: "ch1",
    name: "Review -> Lint -> Verifier",
    enabled: true,
    trigger_event: "bead.review",
    project: "herdr",
    machine: "",
    repo: "",
    max_hops: 5,
    max_cycles: 2,
    steps: [
      { id: "review", agent: "reviewer", on_pass: "lint", on_fail: "escalate" },
      { id: "lint", agent: "lint-fixer", on_pass: "verifier", on_fail: "escalate" },
      { id: "verifier", agent: "verifier", on_pass: "complete", on_fail: "escalate" },
    ],
  };
  const whRec = {
    id: "wh1",
    slug: "gh-ci",
    name: "GitHub CI",
    enabled: true,
    require_approval: false,
    ci_loop: true,
    ci_max_retries: 3,
    payload_filter: { event: "github:check_run", action: "completed" },
    target_mode: "persistent",
    agent: "coder",
  };
  const view = createView(env, "panel", {
    hubOnline: true,
    hubApiVersion: 1,
    hubFeatures: ["snapshot", "context_rules", "webhooks", "chains"],
    webhooks: [whRec],
    webhookEvents: [
      {
        id: "ev1",
        webhook_id: "wh1",
        status: "held",
        escalated: true,
        bead_id: "herdr-77",
        retry_count: 4,
        event_type: "github:check_run",
        payload_preview: "failed",
        received_at: "2026-12-03T00:00:00Z",
      },
    ],
    chains: [chainRec],
    chainRuns: [
      {
        id: "cr1",
        chain_id: "ch1",
        chain_name: "Review -> Lint -> Verifier",
        bead_id: "herdr-77",
        status: "running",
        current_step_id: "lint",
        hops: 1,
        max_hops: 5,
        history: [{ step_id: "review", verdict: "pass", next: "lint" }],
        started_at: "2026-12-03T00:00:00Z",
      },
    ],
  });
  const state = view.client.state;

  let tree = renderWithGuard(env, () => automationsMod.renderAutomations(view, cx, env.theme, state));
  await env.flushSpawns();
  const whRow = findById(tree, "auto-list-wh-wh1");
  assert.ok(whRow, "expected webhook list item");
  whRow._handlers.click({}, cx);
  tree = renderWithGuard(env, () => automationsMod.renderAutomations(view, cx, env.theme, state));
  assert.ok(findById(tree, "auto-wh-ci-loop"), "expected CI loop checkbox");
  assert.ok(findById(tree, "auto-wh-ci-retries-input"), "expected CI max retries input");
  assert.ok(findById(tree, "auto-wh-filter-input"), "expected payload filter textarea");
  assertVisitedTooltips(tree, "automations-webhook-settings");

  const evTab = findById(tree, "auto-tab-events");
  assert.ok(evTab);
  evTab._handlers.click({}, cx);
  tree = renderWithGuard(env, () => automationsMod.renderAutomations(view, cx, env.theme, state));
  const evText = collectText(findById(tree, "auto-wh-event-row-ev1")).join(" ");
  assert.ok(evText.includes("escalated"), "expected escalated badge in webhook events tab");
  assert.ok(evText.includes("herdr-77"), "expected bead_id in webhook events tab");

  const chRow = findById(tree, "auto-list-chain-ch1");
  assert.ok(chRow, "expected chain list item");
  chRow._handlers.click({}, cx);
  tree = renderWithGuard(env, () => automationsMod.renderAutomations(view, cx, env.theme, state));
  assert.ok(findById(tree, "auto-chain-name-input"), "expected chain name input");
  assert.ok(findById(tree, "auto-chain-max-hops-input"), "expected max hops input");
  assert.ok(findById(tree, "auto-chain-max-cycles-input"), "expected max cycles input");
  assert.ok(findById(tree, "auto-chain-steps-input"), "expected chain steps textarea");
  assertVisitedTooltips(tree, "automations-chain-settings");

  const runsTab = findById(tree, "auto-tab-runs");
  assert.ok(runsTab);
  runsTab._handlers.click({}, cx);
  tree = renderWithGuard(env, () => automationsMod.renderAutomations(view, cx, env.theme, state));
  assert.ok(findById(tree, "auto-chain-run-pass-cr1"), "expected Pass Step button");
  assert.ok(findById(tree, "auto-chain-run-stop-cr1"), "expected Stop button");
  assertVisitedTooltips(tree, "automations-chain-runs");
});

test("3. Attention Queue & Inbox include escalated chain_runs (deduped) and escalated held CI webhooks", async () => {
  const env = resetHerdrTestEnv();
  const cx = env.createCx();

  const stopped = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, opts) => {
    stopped.push({ url, method: opts?.method || "GET" });
    return { status: 200, ok: true, text: async () => JSON.stringify({ id: "cr-halt", status: "stopped" }) };
  };
  try {
    const view = createView(env, "panel", {
      hubOnline: true,
      hubApiVersion: 1,
      hubFeatures: ["snapshot", "webhooks", "chains"],
      beads: [
        { id: "herdr-88", title: "Broken chain bead", status: "in_progress", labels: ["stage:needs-human"], priority: 1 },
      ],
      readyIds: new Set(),
      webhooks: [{ id: "wh1", slug: "gh-ci", name: "GitHub CI", project: "" }],
      webhookEvents: [
        {
          id: "ev-esc",
          webhook_id: "wh1",
          webhook_slug: "gh-ci",
          webhook_name: "GitHub CI",
          status: "held",
          escalated: true,
          bead_id: "herdr-89",
          retry_count: 3,
          event_type: "github:check_run",
          rendered_prompt: "CI check pytest failed",
          received_at: "2026-12-03T01:00:00Z",
        },
      ],
      chainRuns: [
        {
          id: "cr-halt",
          chain_id: "ch1",
          chain_name: "Review -> Lint -> Verifier",
          bead_id: "herdr-88",
          status: "halted",
          current_step_id: "review",
          hops: 4,
          max_hops: 5,
          error: "max_cycles_exceeded: step 'review' visited 2/2 times",
          started_at: "2026-12-03T00:50:00Z",
          ended_at: "2026-12-03T01:05:00Z",
        },
      ],
    });
    view.client.configLoaded = true;
    view.client.hubToken = "tok";
    const state = view.client.state;

    const items = helpersMod.collectAttentionItems(state, [], []);
    assert.equal(items.length, 2, "expected 1 escalated webhook + 1 deduped chain_escalation (not duplicate needs_you_bead)");
    assert.ok(items.some((i) => i.kind === "webhook" && i.beadId === "herdr-89"));
    assert.ok(items.some((i) => i.kind === "chain_escalation" && i.beadId === "herdr-88"));

    const tree = renderWithGuard(env, () => inboxMod.renderInbox(view, cx, env.theme, state));
    const whCard = findById(tree, "inbox-wh-card-ev-esc");
    assert.ok(whCard);
    assert.ok(collectText(whCard).join(" ").includes("escalated"));

    const chCard = findById(tree, "inbox-chain-esc-cr-halt");
    assert.ok(chCard);
    assert.ok(collectText(chCard).join(" ").includes("max_cycles_exceeded"));

    const dismissBtn = findById(tree, "inbox-chain-dismiss-cr-halt");
    assert.ok(dismissBtn);
    dismissBtn._handlers.click({}, cx);
    await env.flushSpawns();
    assert.equal(stopped.length, 1);
    assert.ok(stopped[0].url.endsWith("/chain-runs/cr-halt/stop"));
  } finally {
    globalThis.fetch = origFetch;
  }
});
