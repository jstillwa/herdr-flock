import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  helpersMod,
  inboxMod,
  automationsMod,
  findById,
  collectText,
  walkElements,
  renderWithGuard,
  assertVisitedTooltips,
  createView as _createView,
} from "./_mod_test_helpers.mjs";

const createView = (_env, role, state) => _createView(role, {}, state);

test("1. TeamClient gates copilotProposals on shepherd_copilot feature and forwards sleep", async () => {
  const env = resetHerdrTestEnv();
  const { TeamClient } = await import("../herdr/mods/team/client.js");
  const client = new TeamClient();
  client.configLoaded = true;
  client.hubToken = "tok";

  await client.applyHubSnapshot({
    api_version: 1,
    features: ["snapshot"],
    copilot_proposals: [{ id: "cop-1", kind: "triage", status: "pending" }],
  });
  assert.deepEqual(client.state.copilotProposals, []);
  await assert.rejects(
    () => client.approveCopilotProposal("cop-1", {}),
    /shepherd_copilot/,
  );

  await client.applyHubSnapshot({
    api_version: 1,
    features: ["snapshot", "shepherd_copilot"],
    copilot_proposals: [{ id: "cop-1", kind: "triage", status: "pending" }],
  });
  assert.equal(client.state.copilotProposals.length, 1);

  const calls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    calls.push({ url: String(url), method: init?.method, body: init?.body });
    return { ok: true, status: 200, text: async () => JSON.stringify({ ok: true }) };
  };
  try {
    await client.approveCopilotProposal("cop-1", { action: "retry" });
    await client.generateShepherdDigest({ project: "alpha" });
    assert.equal(calls.length, 2);
    assert.match(calls[0].url, /\/copilot\/proposals\/cop-1\/approve$/);
    assert.match(calls[1].url, /\/shepherd\/digest$/);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("2. Inbox renders Shepherd Digest Markdown card, triage Retry/Reassign/Split approvals, and Proposed Rule cards with untrusted badges", async () => {
  const env = resetHerdrTestEnv();
  const fetchCalls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    fetchCalls.push({ url: String(url), method: init?.method || "GET", body: init?.body });
    return {
      ok: true,
      status: 200,
      text: async () => JSON.stringify({ proposal: { id: "cop-triage-1", status: "approved", recommended_action: "reassign" } }),
    };
  };
  try {

  const view = createView(env, "panel", {
    hubOnline: true,
    bdOnline: true,
    hubApiVersion: 1,
    hubFeatures: ["snapshot", "context_rules", "shepherd_copilot"],
    beads: [
      { id: "bd-10", title: "Stalled task", status: "in_progress", labels: ["project:alpha"], priority: 1 },
      { id: "bd-9", title: "Closed retro task", status: "closed", labels: ["project:alpha"], priority: 2 },
      { id: "bd-11", title: "Closed knowledge task", status: "closed", labels: ["project:alpha"], priority: 2 },
    ],
    runs: [
      {
        id: "run-1",
        bead_id: "bd-10",
        agent: "coder",
        machine: "core:11111111111111111111111111111111",
        project: "alpha",
        status: "exited_unreported",
        terminal: "core:11111111111111111111111111111111/t1",
        started_at: "2026-12-03T00:00:00+00:00",
        updated_at: "2026-12-03T00:02:00+00:00",
      },
    ],
    notes: [
      {
        id: "note-dig-1",
        agent: "shepherd",
        kind: "digest",
        title: "Shepherd Digest (alpha)",
        body: "## Shepherd Digest\n- **Runs:** 1 crashed\n<script>alert(1)</script>",
        bead_id: "project:alpha",
        contains_untrusted: true,
        untrusted_sources: ["webhook"],
        created_at: "2026-12-03T00:03:00+00:00",
      },
    ],
    copilotProposals: [
      {
        id: "cop-triage-1",
        kind: "triage",
        status: "pending",
        project: "alpha",
        bead_id: "bd-10",
        run_id: "run-1",
        agent: "coder",
        title: "Triage bd-10: propose reassign",
        summary: "Coder hit repeated loop on bd-10; propose reassigning to planner.",
        recommended_action: "reassign",
        payload: { bead_id: "bd-10", run_id: "run-1", agent: "coder", target_agent: "planner" },
        log_excerpt: "Terminal log [UNTRUSTED terminal_log]:\n```text\nLoop on t1\n```",
        untrusted_sources: ["terminal_log"],
        contains_untrusted: true,
        created_at: "2026-12-03T00:02:30+00:00",
      },
      {
        id: "cop-rule-1",
        kind: "context_rule",
        status: "pending",
        project: "alpha",
        bead_id: "bd-9",
        agent: "coder",
        title: "Post-stall guard (bd-9)",
        summary: "Run targeted pytest before completing.",
        recommended_action: "create_rule",
        payload: { name: "Post-stall guard (bd-9)", scope_type: "project", scope_value: "alpha", priority: 90, body: "Run targeted pytest before completing." },
        untrusted_sources: ["webhook"],
        contains_untrusted: true,
        created_at: "2026-12-03T00:01:00+00:00",
      },
      {
        id: "cop-rk-1",
        kind: "repo_knowledge",
        status: "pending",
        project: "alpha",
        bead_id: "bd-11",
        agent: "coder",
        title: "Update .agent/project/REF/REF-Cache.md",
        summary: "Contradiction held for approval: update TTL rule",
        recommended_action: "apply_repo_knowledge",
        payload: {
          path: ".agent/project/REF/REF-Cache.md",
          reason: "contradiction",
          contradiction: true,
          markdown: "- Cache entries expire after 120s.",
          diff_preview: "--- a/.agent/project/REF/REF-Cache.md\n+++ b/.agent/project/REF/REF-Cache.md\n-- Cache entries expire after 60s.\n+- Cache entries expire after 120s.",
        },
        contains_untrusted: false,
        created_at: "2026-12-03T00:01:30+00:00",
      },
    ],
  });
  view.client.configLoaded = true;
  view.client.hubToken = "tok";

  const items = helpersMod.collectAttentionItems(view.client.state, [], []);
  assert.ok(items.some((it) => it.kind === "copilot_triage" && it.proposal?.id === "cop-triage-1"));
  assert.ok(items.some((it) => it.kind === "copilot_rule" && it.proposal?.id === "cop-rule-1"));
  assert.ok(items.some((it) => it.kind === "copilot_repo_knowledge" && it.proposal?.id === "cop-rk-1"));
  assert.ok(!items.some((it) => it.kind === "stalled_run"), "agent stalled_run belongs in Fleet, not default Needs Human");

  const itemsWithFleet = helpersMod.collectAttentionItems(view.client.state, [], [], { includeFleet: true });
  assert.ok(itemsWithFleet.some((it) => it.kind === "stalled_run" && it.audience === "fleet" && it.triageProposal?.id === "cop-triage-1"));

  const tree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.state));
  assertVisitedTooltips(tree, "inbox-copilot");

  const digestCard = findById(tree, "inbox-digest-card");
  assert.ok(digestCard, "expected Shepherd Digest card in Inbox");
  assert.ok(findById(tree, "inbox-digest-untrusted-badge"), "expected CONTAINS UNTRUSTED badge on digest");
  const digestMd = walkElements(digestCard).find((el) => el.tag === "TextView" && el._props?.mode === "markdown");
  assert.ok(digestMd, "expected TextView.markdown in digest card");
  assert.ok(
    (digestMd._calls || []).some(([m, a]) => m === "raw_html" && a[0] === false),
    "raw HTML must be disabled via raw_html(false) on digest markdown",
  );

  const triageBlock = findById(tree, "inbox-triage-proposal-cop-triage-1");
  assert.ok(triageBlock, "expected triage proposal block on stalled run card");
  assert.ok(findById(triageBlock, "inbox-triage-untrusted-cop-triage-1"), "expected UNTRUSTED LOGS badge");

  const btnReassign = findById(triageBlock, "inbox-triage-approve-reassign-cop-triage-1");
  assert.ok(btnReassign && findById(triageBlock, "inbox-triage-approve-retry-cop-triage-1"));
  assert.ok(findById(triageBlock, "inbox-triage-approve-split-cop-triage-1"));
  assert.ok(findById(triageBlock, "inbox-triage-dismiss-cop-triage-1"));

  btnReassign._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(fetchCalls.length, 1);
  assert.match(fetchCalls[0].url, /\/copilot\/proposals\/cop-triage-1\/approve$/);
  const sentBody = JSON.parse(fetchCalls[0].body);
  assert.equal(sentBody.action, "reassign");
  assert.equal(sentBody.target_agent, "planner");

  const ruleApprove = findById(tree, "inbox-rule-approve-cop-rule-1");
  assert.ok(ruleApprove, "expected Approve Rule button on proposed rule card");
  ruleApprove._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(fetchCalls.length, 2);
  assert.match(fetchCalls[1].url, /\/copilot\/proposals\/cop-rule-1\/approve$/);

  const rkCard = findById(tree, "inbox-copilot-knowledge-cop-rk-1");
  assert.ok(rkCard, "expected REPO KNOWLEDGE proposal card in Inbox");
  assert.equal(collectText(findById(rkCard, "inbox-knowledge-reason-cop-rk-1")).join(""), "CONTRADICTION");
  assert.equal(collectText(findById(rkCard, "inbox-knowledge-path-cop-rk-1")).join(""), ".agent/project/REF/REF-Cache.md");
  const rkApply = findById(rkCard, "inbox-knowledge-apply-cop-rk-1");
  const rkReject = findById(rkCard, "inbox-knowledge-reject-cop-rk-1");
  assert.ok(rkApply && rkReject, "expected Apply and Reject buttons on REPO KNOWLEDGE card");

  rkApply._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(fetchCalls.length, 3);
  assert.match(fetchCalls[2].url, /\/copilot\/proposals\/cop-rk-1\/approve$/);

  rkReject._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(fetchCalls.length, 4);
  assert.match(fetchCalls[3].url, /\/copilot\/proposals\/cop-rk-1\/reject$/);
  assert.equal(JSON.parse(fetchCalls[3].body).status, "rejected");

  // checking() must block clicks
  env.checking = true;
  findById(tree, "inbox-btn-digest")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(fetchCalls.length, 4);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("3. Automations Studio supports shepherd_digest target mode without requiring agent/team", async () => {
  const env = resetHerdrTestEnv();
  const createdPayloads = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    if (String(url).endsWith("/automations") && init?.method === "POST") {
      createdPayloads.push(JSON.parse(init.body));
      return {
        ok: true,
        status: 201,
        text: async () => JSON.stringify({ id: "auto-dig-1", ...createdPayloads[0] }),
      };
    }
    return { ok: true, status: 200, text: async () => "{}" };
  };
  try {

  const view = createView(env, "panel", {
    hubOnline: true,
    hubApiVersion: 1,
    hubFeatures: ["snapshot", "context_rules", "webhooks", "chains", "shepherd_copilot"],
    automations: [],
    agentProfiles: [{ slug: "coder", display_name: "Coder" }],
    teams: [],
  });
  view.client.configLoaded = true;
  view.client.hubToken = "tok";

  // Select Digest mode and save
  view.auto.selectedKind = "schedule";
  view.auto.isNew = true;
  view.auto.nameVal = "Standup Digest";
  view.auto.promptVal = "Summarize flock status";
  view.auto.schedKind = "weekdays";
  view.auto.specVal = "09:00";
  view.auto.target.mode = "shepherd_digest";
  view.auto.target.agent = "";
  view.auto.target.projectVal = "alpha";

  const tree = renderWithGuard(env, () => automationsMod.renderAutomations(view, env.createCx(), env.theme, view.client.state));
  assert.ok(findById(tree, "auto-sched-mode-shepherd_digest"), "expected Digest target mode pill");
  assert.equal(findById(tree, "auto-sched-agent-dropdown"), null, "agent dropdown hidden in Digest mode");

  const saveBtn = findById(tree, "auto-btn-save");
  saveBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(createdPayloads.length, 1);
  assert.equal(createdPayloads[0].target_mode, "shepherd_digest");
  assert.equal(createdPayloads[0].agent, "shepherd");
  assert.equal(createdPayloads[0].project, "alpha");
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("4. Inbox renders Memory Upkeep Digest card with per-role Apply/Skip, Diff view, doc rewrites, and Dismiss", async () => {
  const env = resetHerdrTestEnv();
  const fetchCalls = [];
  const origFetch = globalThis.fetch;
  const makeProposal = (coderStatus = "pending", reviewerStatus = "pending", docStatus = "pending") => ({
    id: "cop-upkeep-1",
    kind: "memory_upkeep",
    status: "pending",
    project: "alpha",
    agent: "shepherd",
    title: "Weekly Memory Upkeep Digest (alpha)",
    summary: "2 role document(s) tightened; 1 .agent/project/ doc(s) flagged",
    recommended_action: "review_upkeep",
    created_at: "2026-12-03T01:00:00+00:00",
    payload: {
      project: "alpha",
      repo: "/tmp/repo-alpha",
      roles: [
        {
          agent: "coder",
          status: coderStatus,
          original_chars: 120,
          proposed_chars: 48,
          char_limit: 4000,
          summary: "Merged duplicate and moved alpha check to .agent/project/",
          diff: "--- a/role/coder.md\n+++ b/role/coder.md\n@@ -1,2 +1,1 @@\n-Old dated line (2026-11-30)\n+Check edge cases cleanly.",
          project_promotions: [{ target_path: ".agent/project/REF/REF-Alpha.md", content: "- Run make check." }],
        },
        {
          agent: "reviewer",
          status: reviewerStatus,
          original_chars: 80,
          proposed_chars: 40,
          char_limit: 4000,
          summary: "Removed historical phrasing",
          diff: "--- a/role/reviewer.md\n+++ b/role/reviewer.md\n@@ -1,2 +1,1 @@\n-Previously used old linter\n+Verify test coverage.",
          project_promotions: [],
        },
      ],
      doc_rewrites: [
        {
          id: "doc-1",
          path: ".agent/project/REF/REF-Sample.md",
          status: docStatus,
          summary: "1 historically phrased line(s) flagged",
          findings: [{ line_number: 3, reasons: ["decision date '2026-11-30'"] }],
          diff: "--- a/.agent/project/REF/REF-Sample.md\n+++ b/.agent/project/REF/REF-Sample.md\n@@ -3,1 +3,1 @@\n-Validate (2026-11-30).\n+Validate.",
        },
      ],
    },
  });

  globalThis.fetch = async (url, init) => {
    const u = String(url);
    const body = init?.body ? JSON.parse(init.body) : {};
    fetchCalls.push({ url: u, method: init?.method || "GET", body });
    if (u.endsWith("/memory-upkeep/item")) {
      const next = makeProposal(
        body.item_type === "role" && body.key === "coder" ? "applied" : "pending",
        body.item_type === "role" && body.key === "reviewer" ? "skipped" : "pending",
        body.item_type === "doc" && body.key === "doc-1" ? "applied" : "pending",
      );
      return { ok: true, status: 200, text: async () => JSON.stringify({ proposal: next, item: { status: body.action === "apply" ? "applied" : "skipped" } }) };
    }
    return { ok: true, status: 200, text: async () => JSON.stringify({ proposal: { id: "cop-upkeep-1", status: "dismissed" } }) };
  };

  try {
    const view = createView(env, "panel", {
      hubOnline: true,
      bdOnline: true,
      hubApiVersion: 1,
      hubFeatures: ["snapshot", "context_rules", "shepherd_copilot"],
      beads: [],
      runs: [],
      notes: [],
      copilotProposals: [makeProposal()],
    });
    view.client.configLoaded = true;
    view.client.hubToken = "tok";

    const items = helpersMod.collectAttentionItems(view.client.state, [], []);
    assert.ok(items.some((it) => it.kind === "copilot_memory_upkeep" && it.proposal?.id === "cop-upkeep-1"));

    let tree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.state));
    assertVisitedTooltips(tree, "inbox-memory-upkeep");

    const card = findById(tree, "inbox-copilot-memory-upkeep-cop-upkeep-1");
    assert.ok(card, "expected single Memory Upkeep Digest card in Inbox");
    assert.ok(findById(card, "inbox-upkeep-role-cop-upkeep-1-coder"));
    assert.ok(findById(card, "inbox-upkeep-role-cop-upkeep-1-reviewer"));
    assert.ok(findById(card, "inbox-upkeep-doc-cop-upkeep-1-doc-1"));

    // Toggle Diff view for coder
    assert.equal(findById(tree, "inbox-upkeep-role-diff-cop-upkeep-1-coder"), null);
    findById(card, "inbox-upkeep-role-diff-btn-cop-upkeep-1-coder")._handlers.click({}, env.createCx());
    tree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.state));
    const diffBox = findById(tree, "inbox-upkeep-role-diff-cop-upkeep-1-coder");
    assert.ok(diffBox, "expected expanded unified diff box for coder");
    assert.ok(collectText(diffBox).join("\n").includes("+Check edge cases cleanly."));

    // Click Apply on coder
    findById(tree, "inbox-upkeep-role-apply-cop-upkeep-1-coder")._handlers.click({}, env.createCx());
    await env.flushSpawns();
    assert.equal(fetchCalls.length, 1);
    assert.match(fetchCalls[0].url, /\/copilot\/proposals\/cop-upkeep-1\/memory-upkeep\/item$/);
    assert.deepEqual(fetchCalls[0].body, { item_type: "role", key: "coder", action: "apply" });

    // Click Skip on reviewer
    tree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.state));
    assert.equal(findById(tree, "inbox-upkeep-role-apply-cop-upkeep-1-coder"), null, "applied role hides Apply button");
    findById(tree, "inbox-upkeep-role-skip-cop-upkeep-1-reviewer")._handlers.click({}, env.createCx());
    await env.flushSpawns();
    assert.equal(fetchCalls.length, 2);
    assert.deepEqual(fetchCalls[1].body, { item_type: "role", key: "reviewer", action: "skip" });

    // Click Apply on doc-1
    tree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.state));
    findById(tree, "inbox-upkeep-doc-apply-cop-upkeep-1-doc-1")._handlers.click({}, env.createCx());
    await env.flushSpawns();
    assert.equal(fetchCalls.length, 3);
    assert.deepEqual(fetchCalls[2].body, { item_type: "doc", key: "doc-1", action: "apply" });

    // Click Dismiss on card
    findById(tree, "inbox-upkeep-dismiss-cop-upkeep-1")._handlers.click({}, env.createCx());
    await env.flushSpawns();
    assert.equal(fetchCalls.length, 4);
    assert.match(fetchCalls[3].url, /\/copilot\/proposals\/cop-upkeep-1\/reject$/);
    assert.equal(fetchCalls[3].body.status, "dismissed");

    // checking() blocks clicks
    env.checking = true;
    findById(tree, "inbox-upkeep-dismiss-cop-upkeep-1")._handlers.click({}, env.createCx());
    await env.flushSpawns();
    assert.equal(fetchCalls.length, 4);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("5. Automations Studio supports weekly shepherd_memory_upkeep target mode", async () => {
  const env = resetHerdrTestEnv();
  const createdPayloads = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    if (String(url).endsWith("/automations") && init?.method === "POST") {
      createdPayloads.push(JSON.parse(init.body));
      return {
        ok: true,
        status: 201,
        text: async () => JSON.stringify({ id: "auto-upkeep-1", ...createdPayloads[0] }),
      };
    }
    return { ok: true, status: 200, text: async () => "{}" };
  };
  try {
    const view = createView(env, "panel", {
      hubOnline: true,
      hubApiVersion: 1,
      hubFeatures: ["snapshot", "context_rules", "webhooks", "chains", "shepherd_copilot"],
      automations: [],
      agentProfiles: [{ slug: "coder", display_name: "Coder" }],
      teams: [],
    });
    view.client.configLoaded = true;
    view.client.hubToken = "tok";

    view.auto.selectedKind = "schedule";
    view.auto.isNew = true;
    view.auto.nameVal = "Weekly Memory Upkeep";
    view.auto.promptVal = "Tighten role memories";
    view.auto.schedKind = "weekly";
    view.auto.weeklyDays = new Set(["sun"]);
    view.auto.specVal = "18:00";
    view.auto.target.mode = "shepherd_memory_upkeep";
    view.auto.target.agent = "";
    view.auto.target.projectVal = "alpha";
    view.auto.target.repoVal = "/tmp/repo-alpha";

    const tree = renderWithGuard(env, () => automationsMod.renderAutomations(view, env.createCx(), env.theme, view.client.state));
    assert.ok(findById(tree, "auto-sched-mode-shepherd_memory_upkeep"), "expected Memory Upkeep target mode pill");
    assert.equal(findById(tree, "auto-sched-agent-dropdown"), null, "agent dropdown hidden in Memory Upkeep mode");
    assert.ok(findById(tree, "auto-sched-repo-input"), "repo input remains visible in Memory Upkeep mode");

    findById(tree, "auto-btn-save")._handlers.click({}, env.createCx());
    await env.flushSpawns();
    assert.equal(createdPayloads.length, 1);
    assert.equal(createdPayloads[0].target_mode, "shepherd_memory_upkeep");
    assert.equal(createdPayloads[0].agent, "shepherd");
    assert.equal(createdPayloads[0].schedule_kind, "weekly");
    assert.equal(createdPayloads[0].schedule_spec, "sun@18:00");
    assert.equal(createdPayloads[0].repo, "/tmp/repo-alpha");
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("6. Inbox hides lead-targeted and info-only triage cards, and renders escalation line on escalated cards", () => {
  const env = resetHerdrTestEnv();
  const view = createView(env, "panel", {
    hubOnline: true,
    bdOnline: true,
    hubApiVersion: 1,
    hubFeatures: ["snapshot", "shepherd_copilot"],
    beads: [
      { id: "bd-lead", title: "Lead handling", status: "in_progress", labels: ["project:alpha"], priority: 1 },
      { id: "bd-esc", title: "Lead timed out", status: "in_progress", labels: ["project:alpha"], priority: 1 },
    ],
    copilotProposals: [
      {
        id: "cop-lead-only",
        kind: "triage",
        status: "pending",
        target_audience: "lead",
        lead_addr: "core:11111111111111111111111111111111/t0",
        project: "alpha",
        bead_id: "bd-lead",
        run_id: "run-lead",
        agent: "coder",
        title: "Triage bd-lead: propose retry",
        summary: "Lead has not dismissed yet.",
        recommended_action: "retry",
        payload: { bead_id: "bd-lead", run_id: "run-lead", agent: "coder" },
        created_at: "2026-12-03T00:01:00+00:00",
      },
      {
        id: "cop-adhoc-info",
        kind: "triage",
        status: "pending",
        target_audience: "operator",
        project: "alpha",
        bead_id: "",
        run_id: "run-adhoc",
        agent: "researcher",
        title: "Info run-adhoc: ended",
        summary: "Informational only.",
        recommended_action: "info",
        payload: { bead_id: "", run_id: "run-adhoc", agent: "researcher" },
        created_at: "2026-12-03T00:01:30+00:00",
      },
      {
        id: "cop-escalated",
        kind: "triage",
        status: "pending",
        target_audience: "operator",
        lead_addr: "core:11111111111111111111111111111111/t0",
        lead_question: "Triage bd-esc: approve retry|reassign|split or dismiss",
        escalated_at: "2026-12-03T00:35:00+00:00",
        escalation_note: "Escalated after 1805s (window 1800s): lead (core:1111/t0) did not answer: Triage bd-esc",
        project: "alpha",
        bead_id: "bd-esc",
        run_id: "run-esc",
        agent: "coder",
        title: "Triage bd-esc: propose retry",
        summary: "Worker stopped on bd-esc.",
        recommended_action: "retry",
        payload: { bead_id: "bd-esc", run_id: "run-esc", agent: "coder", target_agent: "planner" },
        created_at: "2026-12-03T00:02:00+00:00",
      },
    ],
  });
  view.client.configLoaded = true;
  view.client.hubToken = "tok";

  const items = helpersMod.collectAttentionItems(view.client.state, [], []);
  const triageIds = items.filter((it) => it.kind === "copilot_triage").map((it) => it.proposal?.id);
  assert.deepEqual(triageIds, ["cop-escalated"]);

  const tree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, view.client.state));
  const escEl = findById(tree, "inbox-triage-escalation-cop-escalated");
  assert.ok(escEl, "expected escalation line on escalated triage card");
  assert.match(collectText(escEl).join(" "), /did not answer/);
  assert.equal(findById(tree, "inbox-copilot-triage-cop-lead-only"), null);
  assert.equal(findById(tree, "inbox-copilot-triage-cop-adhoc-info"), null);
});
