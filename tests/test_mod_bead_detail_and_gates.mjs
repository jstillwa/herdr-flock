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
  assertVisitedTooltips,
} from "./_mod_test_helpers.mjs";

test("48. Bead Detail MOVE TO & PRIORITY forward { sleep } and guard Done on open children, Automations switches schedules & webhooks cleanly on st.target, and renderAgentEditor isolates opts.ed", async () => {
  // 48a. Bead Detail MOVE TO loop + PRIORITY { sleep } forwarding + Done open-children guard
  const parentBead = { id: "bd-48", title: "Parent Task", status: "open", priority: 2, labels: [] };
  const openChild = { id: "bd-48.1", title: "Child Task", status: "open", parent: "bd-48", labels: [] };
  const envBd = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "bead-detail", modal: "bead-detail", beadId: "bd-48", overlay: "ov-bd-48" },
  });
  const bdState = makeBaseState({ beads: [parentBead, openChild] });
  const bdOv = createView("overlay", envBd.props, bdState);
  const moveCalls = [];
  const updateCalls = [];
  bdOv.client.moveBeadToColumn = async (bead, col, opts = {}) => {
    moveCalls.push({ beadId: bead.id, col, hasSleep: typeof opts.sleep === "function" });
    return { ...bead };
  };
  bdOv.client.updateBead = async (id, patch, opts = {}) => {
    updateCalls.push({ id, patch, hasSleep: typeof opts.sleep === "function" });
    return { ...parentBead, ...patch };
  };
  bdOv.client.getBeadDetail = async () => ({ ...parentBead, comments: [], dependents: [] });

  const bdTreeOpen = renderWithGuard(envBd, () => panelsMod.renderOverlay(bdOv, envBd.createCx(), envBd.theme, bdState));
  assert.equal(findById(bdTreeOpen, "ov-bead-move-done")._handlers.click, undefined, "Done must stay disabled when open children exist");
  findById(bdTreeOpen, "ov-bead-move-review")._handlers.click({}, envBd.createCx());
  await envBd.flushSpawns();
  assert.deepEqual(moveCalls, [{ beadId: "bd-48", col: "Awaiting merge", hasSleep: true }]);

  findById(bdTreeOpen, "ov-bead-prio-1")._handlers.click({}, envBd.createCx());
  await envBd.flushSpawns();
  assert.deepEqual(updateCalls, [{ id: "bd-48", patch: { priority: 1 }, hasSleep: true }]);

  // 48b. Webhook target edits via renderTargetSection + schedule<->webhook switching on shared st.target with zero render set_value()
  const envAuto = resetHerdrTestEnv();
  const autoState = makeBaseState({
    agentProfiles: [
      { slug: "planner", display_name: "Planner", role: "Lead", harness: "claude", model: "opus" },
      { slug: "coder", display_name: "Coder", role: "Worker", harness: "claude", model: "sonnet" },
    ],
    teams: [
      { slug: "core-team", name: "Core Team", project: "alpha", launch_mode: "lead", lead: "planner", members: [] },
    ],
    automations: [
      {
        id: "sched-48",
        name: "Daily Triage",
        enabled: true,
        schedule_kind: "daily",
        schedule_spec: "09:00",
        timezone: "UTC",
        target_mode: "temp",
        agent: "coder",
        machine: "local",
        project: "alpha",
        repo: "/repo/alpha",
        bypass_permissions: true,
        prompt: "Triage",
      },
    ],
    webhooks: [
      {
        id: "wh-48",
        slug: "gh-events",
        name: "GitHub Events",
        enabled: true,
        require_approval: true,
        target_mode: "persistent",
        agent: "planner",
        machine: "dev-01",
        project: "beta",
        repo: "/repo/beta",
        bypass_permissions: false,
        prompt_template: "Hook: {{payload}}",
      },
    ],
  });
  envAuto.sharedMap.set("team.view", "automations");
  const autoView = createView("panel", {}, autoState);
  const whUpdated = [];
  autoView.client.updateWebhook = async (id, payload) => {
    whUpdated.push({ id, payload });
    return { ...autoState.webhooks[0], ...payload };
  };

  renderWithGuard(envAuto, () => automationsMod.renderAutomations(autoView, envAuto.createCx(), envAuto.theme, autoState));
  await envAuto.flushSpawns();
  assert.equal(autoView.auto.selectedKind, "schedule");
  assert.equal(autoView.auto.target.mode, "temp");
  assert.equal(autoView.auto.target.agent, "coder");
  assert.equal(autoView.auto.target.projectVal, "alpha");

  const treeSched = renderWithGuard(envAuto, () => automationsMod.renderAutomations(autoView, envAuto.createCx(), envAuto.theme, autoState));
  findById(treeSched, "auto-list-wh-wh-48")._handlers.click({}, envAuto.createCx());
  const treeWh = renderWithGuard(envAuto, () => automationsMod.renderAutomations(autoView, envAuto.createCx(), envAuto.theme, autoState));
  assert.equal(autoView.auto.selectedKind, "webhook");
  assert.equal(autoView.auto.target.mode, "persistent");
  assert.equal(autoView.auto.target.agent, "planner");
  assert.equal(autoView.auto.target.projectVal, "beta");
  assert.equal(autoView.auto.target.repoInput.value(), "/repo/beta");

  // Edit webhook target via auto-wh-* controls -> Save -> switch back to schedule
  findById(treeWh, "auto-wh-mode-temp")._handlers.click({}, envAuto.createCx());
  const treeWhTemp = renderWithGuard(envAuto, () => automationsMod.renderAutomations(autoView, envAuto.createCx(), envAuto.theme, autoState));
  findById(treeWhTemp, "auto-wh-bypass")._handlers.click({}, envAuto.createCx());
  findById(treeWhTemp, "auto-btn-save")._handlers.click({}, envAuto.createCx());
  await envAuto.flushSpawns();
  assert.equal(whUpdated.length, 1);
  assert.equal(whUpdated[0].payload.target_mode, "temp");
  assert.equal(whUpdated[0].payload.bypass_permissions, true);

  findById(treeWhTemp, "auto-list-sched-sched-48")._handlers.click({}, envAuto.createCx());
  renderWithGuard(envAuto, () => automationsMod.renderAutomations(autoView, envAuto.createCx(), envAuto.theme, autoState));
  assert.equal(autoView.auto.selectedKind, "schedule");
  assert.equal(autoView.auto.target.agent, "coder");
  assert.equal(autoView.auto.target.projectInput.value(), "alpha");

  // 48c. renderAgentEditor with opts.ed isolates all actions from view.agentEd
  const envIso = resetHerdrTestEnv({ props: { role: "panel" } });
  const isoView = createView("panel", {}, autoState);
  const viewProfile = { slug: "planner", display_name: "Planner", harness: "claude", model: "opus", role: "Lead" };
  agentEdMod.loadAgentIntoEditor(isoView, viewProfile, false);
  const customOwner = { client: isoView.client };
  const customEd = agentEdMod.initAgentEditorState(customOwner, "custom");
  agentEdMod.loadAgentIntoEditor(customOwner, { slug: "coder", display_name: "Coder", harness: "claude", model: "sonnet", role: "Worker" }, false);
  const savedSlugs = [];
  isoView.client.saveAgentProfile = async (slug, payload) => {
    savedSlugs.push(slug);
    return { slug, ...(payload.data || {}), markdown: `---\nslug: ${slug}\n---\n` };
  };
  const isoTree = renderWithGuard(envIso, () =>
    agentEdMod.renderAgentEditor(isoView, envIso.createCx(), envIso.theme, autoState, { ed: customEd }),
  );
  findById(isoTree, "custom-ed-save")._handlers.click({}, envIso.createCx());
  await envIso.flushSpawns();
  assert.deepEqual(savedSlugs, ["coder"]);
  assert.equal(isoView.agentEd.slug, "planner", "view.agentEd must remain untouched when opts.ed is passed");
  findById(isoTree, "custom-ed-duplicate")._handlers.click({}, envIso.createCx());
  assert.equal(customEd.slug, "coder-copy");
  assert.equal(isoView.agentEd.slug, "planner");
});

test("55. Inbox & Bead Detail enforce two-step Clean, confirmed Merge with '--' and '-' rejection, safe Approve & Close, catch blocks, and checking() guards", async () => {
  // --- Part A: Inbox stalled Clean worktree + Review Merge + Review Approve & Close ---
  const env = resetHerdrTestEnv({
    terminals: [{ address: "local/t-live", state: "live", status: "idle" }],
  });
  const cliCalls = [];
  const gitCalls = [];
  let branchMerged = false;
  let gitThrowMsg = "";
  let cliThrowMsg = "";

  env.execImpl = async (cmd, args, opts) => {
    if (cmd === "git") {
      gitCalls.push({ args, cwd: opts?.cwd });
      if (gitThrowMsg) throw new Error(gitThrowMsg);
      if (args[0] === "status" && args[1] === "--porcelain") {
        return { code: 0, stdout: " M file1.js\n M file2.js\n?? file3.js\n", stderr: "" };
      }
      if (args[0] === "rev-parse" && args[1] === "--abbrev-ref") {
        return { code: 0, stdout: "main\n", stderr: "" };
      }
      if (args[0] === "rev-list" && args[1] === "--count") {
        return { code: 0, stdout: branchMerged ? "0\n" : "3\n", stderr: "" };
      }
      if (args[0] === "show-ref") {
        return { code: 0, stdout: "", stderr: "" };
      }
      if (args[0] === "merge-base") {
        return { code: branchMerged ? 0 : 1, stdout: "", stderr: "" };
      }
      if (args[0] === "merge") {
        branchMerged = true;
        return { code: 0, stdout: "Merge made by the 'ort' strategy.\n", stderr: "" };
      }
    }
    return { code: 0, stdout: "", stderr: "" };
  };

  const baseInboxState = makeBaseState({
    identityStatus: "ready",
    identityContext: makeBaseIdentityCtx("dev-box-01"),
    beads: [
      { id: "b-stalled", title: "Stalled task", status: "in_progress", labels: [] },
      { id: "b-rev", title: "Review feature", status: "in_progress", labels: ["review"] },
      { id: "b-bad", title: "Bad branch", status: "in_progress", labels: ["review"] },
    ],
    runs: [
      {
        id: "r-stalled",
        agent: "coder",
        bead_id: "b-stalled",
        machine: "core:A-local",
        lead_addr: "human",
        status: "launch_stalled",
        worktree: "/tmp/wt-stalled",
        worktree_kept: true,
        started_at: "2026-11-30T01:00:00Z",
      },
      {
        id: "r-rev",
        agent: "coder",
        bead_id: "b-rev",
        machine: "core:A-local",
        lead_addr: "human",
        status: "completed",
        repo: "/tmp/repo-main",
        worktree: "/tmp/wt-rev",
        branch: "feat/b-rev",
        worktree_kept: true,
        started_at: "2026-11-30T02:00:00Z",
      },
      {
        id: "r-bad",
        agent: "coder",
        bead_id: "b-bad",
        machine: "core:A-local",
        lead_addr: "human",
        status: "completed",
        repo: "/tmp/repo-main",
        worktree: "/tmp/wt-bad",
        branch: "-evil-flag",
        worktree_kept: true,
        started_at: "2026-11-30T02:00:00Z",
      },
    ],
  });

  const ibView = createView("panel", {}, baseInboxState);
  ibView.client.runTeamCli = async (args) => {
    cliCalls.push(args);
    if (cliThrowMsg) throw new Error(cliThrowMsg);
    if (args[0] === "clean" && args[1] === "r-stalled" && !args.includes("--yes")) {
      return {
        ok: false,
        error: "Worktree has uncommitted or unmerged changes",
        data: { error: "unmerged_work", run_id: "r-stalled", dirty: true, commit_count: 1 },
      };
    }
    return { ok: true, data: {} };
  };

  const ibTree1 = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, baseInboxState));
  assertVisitedTooltips(ibTree1, "inbox-unarmed");
  assert.ok(collectText(findById(ibTree1, "inbox-review-b-rev")).includes("AWAITING MERGE"));
  assert.equal(collectText(findById(ibTree1, "inbox-review-waits-on-b-rev")).join(""), "waits on: you");

  // checking() === true blocks clean, merge, approve
  env.checking = true;
  findById(ibTree1, "inbox-run-clean-r-stalled")._handlers.click({}, env.createCx());
  findById(ibTree1, "inbox-review-merge-b-rev")._handlers.click({}, env.createCx());
  findById(ibTree1, "inbox-review-approve-b-rev")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(cliCalls.length, 0);
  assert.equal(gitCalls.length, 0);
  env.checking = false;

  // 1. Inbox Clean: first click sends NO --yes -> unmerged_work arms Confirm force clean -> second click sends --yes
  findById(ibTree1, "inbox-run-clean-r-stalled")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(cliCalls[0], ["clean", "r-stalled", "--json"]);
  assert.equal(ibView.inbox.confirmForceCleanRunId, "r-stalled");
  assert.match(ibView.inbox.askError, /3 dirty file\(s\)/);
  assert.match(ibView.inbox.askError, /1 unmerged commit\(s\)/);

  const ibCleanArmed = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, baseInboxState));
  assertVisitedTooltips(ibCleanArmed, "inbox-clean-armed");
  assert.equal(collectText(findById(ibCleanArmed, "inbox-run-clean-r-stalled")).join(""), "Confirm force clean");
  assert.match(collectText(findById(ibCleanArmed, "inbox-ask-error")).join(""), /3 dirty file\(s\)/);

  findById(ibCleanArmed, "inbox-run-clean-r-stalled")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(cliCalls[1], ["clean", "r-stalled", "--json", "--yes"]);
  assert.equal(ibView.inbox.confirmForceCleanRunId, "");
  assert.equal(ibView.inbox.askStatus, "Cleaned worktree for r-stalled");

  // 2. Inbox Merge: rejects leading "-" branch without running git
  gitCalls.length = 0;
  findById(ibTree1, "inbox-review-merge-b-bad")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(gitCalls.length, 0);
  assert.match(ibView.inbox.askError, /Refusing invalid branch name/);

  // 3. Inbox Merge: first click previews "<branch> -> <current branch>" + commit count, second click passes "--" before branch
  const ibBeforeMerge = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, baseInboxState));
  findById(ibBeforeMerge, "inbox-review-merge-b-rev")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(gitCalls.some((c) => c.args[0] === "merge"), false, "first merge click must NOT run git merge");
  assert.equal(ibView.inbox.confirmMergeBeadId, "b-rev");
  assert.match(ibView.inbox.askStatus, /feat\/b-rev -> main \(3 commit\(s\)\)/);

  const ibMergeArmed = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, baseInboxState));
  assertVisitedTooltips(ibMergeArmed, "inbox-merge-armed");
  assert.equal(collectText(findById(ibMergeArmed, "inbox-review-merge-b-rev")).join(""), "Confirm merge (3)");
  assert.match(collectText(findById(ibMergeArmed, "inbox-review-merge-preview-b-rev")).join(""), /feat\/b-rev -> main \(3 commit\(s\)\)/);

  findById(ibMergeArmed, "inbox-review-merge-b-rev")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  const mergeCall = gitCalls.find((c) => c.args[0] === "merge");
  assert.ok(mergeCall, "second merge click must execute git merge");
  assert.deepEqual(mergeCall.args, ["merge", "--no-ff", "--", "feat/b-rev"]);
  assert.equal(ibView.inbox.confirmMergeBeadId, "");
  assert.match(ibView.inbox.askStatus, /Approve & Close/);

  // 4. Inbox Approve & Close: warns when unmerged and requires confirmation
  branchMerged = false;
  const ibBeforeApprove = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, baseInboxState));
  const cliCountBeforeApprove = cliCalls.length;
  findById(ibBeforeApprove, "inbox-review-approve-b-rev")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(cliCalls.length, cliCountBeforeApprove, "unmerged branch must block immediate close");
  assert.equal(ibView.inbox.confirmApproveBeadId, "b-rev");
  assert.match(ibView.inbox.askError, /feat\/b-rev is not merged into main/);

  const ibApproveArmed = renderWithGuard(env, () => inboxMod.renderInbox(ibView, env.createCx(), env.theme, baseInboxState));
  assertVisitedTooltips(ibApproveArmed, "inbox-approve-armed");
  assert.equal(collectText(findById(ibApproveArmed, "inbox-review-approve-b-rev")).join(""), "Confirm Approve & Close");

  findById(ibApproveArmed, "inbox-review-approve-b-rev")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(cliCalls[cliCalls.length - 1], ["complete", "b-rev", "--outcome", "done", "--json"]);
  assert.equal(ibView.inbox.askStatus, "Closed bead b-rev");

  // 5. Inbox failure catch path
  cliThrowMsg = "hub CLI failed";
  findById(ibBeforeApprove, "inbox-run-clean-r-stalled")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.match(ibView.inbox.askError, /hub CLI failed/);
  cliThrowMsg = "";

  // --- Part B: Bead Detail Overlay Merge Branch ---
  branchMerged = false;
  gitCalls.length = 0;
  env.props = { role: "overlay", overlayKind: "bead-detail", beadId: "b-rev", overlay: "ov-bd-rev" };
  const bdOv = createView("overlay", env.props, baseInboxState);
  bdOv.overlayState.beadDetail = { ...baseInboxState.beads[1], comments: [] };

  const bdTree1 = renderWithGuard(env, () => panelsMod.renderOverlay(bdOv, env.createCx(), env.theme, baseInboxState));
  assertVisitedTooltips(bdTree1, "bead-detail-unarmed");
  assert.equal(findById(bdTree1, "ov-bead-approve-close"), null, "Task Detail footer must not render Approve & Close");

  // checking() === true blocks bead-detail handlers
  env.checking = true;
  findById(bdTree1, "ov-bead-merge-branch")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(gitCalls.length, 0);
  env.checking = false;

  // Catch shows error inline and keeps overlay open
  gitThrowMsg = "git probe crashed";
  findById(bdTree1, "ov-bead-merge-branch")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.match(bdOv.overlayState.error, /git probe crashed/);
  assert.equal(env.closeOverlayCalls.length, 0);
  gitThrowMsg = "";

  // First click on Merge Branch previews without merging
  findById(bdTree1, "ov-bead-merge-branch")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(gitCalls.some((c) => c.args[0] === "merge"), false);
  assert.equal(bdOv.overlayState.confirmMergeBranch, "feat/b-rev");

  const bdMergeArmed = renderWithGuard(env, () => panelsMod.renderOverlay(bdOv, env.createCx(), env.theme, baseInboxState));
  assertVisitedTooltips(bdMergeArmed, "bead-detail-merge-armed");
  assert.equal(collectText(findById(bdMergeArmed, "ov-bead-merge-branch")).join(""), "Confirm merge (3)");
  assert.match(collectText(findById(bdMergeArmed, "ov-bead-merge-preview")).join(""), /feat\/b-rev -> main \(3 commit\(s\)\)/);

  // Second click runs git merge --no-ff -- feat/b-rev
  findById(bdMergeArmed, "ov-bead-merge-branch")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  const bdMergeCall = gitCalls.find((c) => c.args[0] === "merge");
  assert.deepEqual(bdMergeCall?.args, ["merge", "--no-ff", "--", "feat/b-rev"]);
  assert.match(bdOv.overlayState.status, /Click Done above to close b-rev/);

  // Leading "-" branch rejected in Bead Detail Merge Branch
  env.props = { role: "overlay", overlayKind: "bead-detail", beadId: "b-bad", overlay: "ov-bd-bad" };
  const bdBadOv = createView("overlay", env.props, baseInboxState);
  bdBadOv.overlayState.beadDetail = { ...baseInboxState.beads[2], comments: [] };
  gitCalls.length = 0;
  const bdBadTree = renderWithGuard(env, () => panelsMod.renderOverlay(bdBadOv, env.createCx(), env.theme, baseInboxState));
  findById(bdBadTree, "ov-bead-merge-branch")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(gitCalls.length, 0);
  assert.match(bdBadOv.overlayState.error, /Refusing invalid branch name/);
});

test("57. TeamClient paginates /v0/beads/ready beyond 100 items and guards repeated cursors and page caps", async () => {
  resetHerdrTestEnv();
  const origFetch = globalThis.fetch;
  try {
    const client = new clientMod.TeamClient();
    client.configLoaded = true;
    client.bdToken = "bd-tok";
    client.hubToken = "hub-tok";

    const readyRequests = [];
    globalThis.fetch = async (url) => {
      const u = String(url);
      if (u.includes("/v0/beads/ready")) {
        readyRequests.push(u);
        const parsed = new URL(u);
        const cursor = parsed.searchParams.get("cursor");
        if (!cursor) {
          return {
            ok: true,
            status: 200,
            async text() {
              return JSON.stringify({
                items: [{ id: "b-1" }, { id: "b-100" }],
                has_more: true,
                next_cursor: "ready-p2",
              });
            },
          };
        }
        if (cursor === "ready-p2") {
          return {
            ok: true,
            status: 200,
            async text() {
              return JSON.stringify({
                items: [{ id: "b-101" }, { id: "b-150" }],
                has_more: false,
                next_cursor: null,
              });
            },
          };
        }
        throw new Error(`Unexpected ready cursor: ${cursor}`);
      }
      if (u.includes("/v0/beads/issues")) {
        return {
          ok: true,
          status: 200,
          async text() {
            return JSON.stringify({
              items: [
                { id: "b-1", status: "open", labels: [] },
                { id: "b-101", status: "open", labels: [] },
                { id: "b-150", status: "open", labels: [] },
              ],
              has_more: false,
            });
          },
        };
      }
      if (u.includes("/snapshot")) {
        return {
          ok: true,
          status: 200,
          headers: { get: () => '"rev-1"' },
          async text() {
            return JSON.stringify({ revision: 1, agents: [{ slug: "coder" }] });
          },
        };
      }
      return { ok: true, status: 200, async text() { return JSON.stringify({}); } };
    };

    await client.refreshAll(true);
    assert.equal(readyRequests.length, 2);
    assert.equal(client.state.readyIds.has("b-1"), true);
    assert.equal(client.state.readyIds.has("b-101"), true);
    assert.equal(client.state.readyIds.has("b-150"), true);
    assert.equal(helpersMod.classifyBead({ id: "b-101", status: "open", labels: [] }, client.state.readyIds), "Ready");

    // Repeated cursor stops cleanly without looping.
    let repeatCalls = 0;
    globalThis.fetch = async () => {
      repeatCalls += 1;
      if (repeatCalls > 2) throw new Error("repeated cursor looped");
      return {
        ok: true,
        status: 200,
        async text() {
          return JSON.stringify({
            items: [{ id: `rep-${repeatCalls}` }],
            has_more: true,
            next_cursor: "same-cur",
          });
        },
      };
    };
    const { fetchPaginatedBdItems } = await import("../herdr/mods/team/client_beads.js");
    const repRes = await fetchPaginatedBdItems(client, "/v0/beads/issues", "all=true&limit=1000");
    assert.equal(repeatCalls, 2);
    assert.deepEqual(repRes.items.map((i) => i.id), ["rep-1", "rep-2"]);

    // Page cap stops at 50 pages even when cursors keep changing.
    let capCalls = 0;
    globalThis.fetch = async () => {
      capCalls += 1;
      return {
        ok: true,
        status: 200,
        async text() {
          return JSON.stringify({
            items: [{ id: `cap-${capCalls}` }],
            has_more: true,
            next_cursor: `cur-${capCalls}`,
          });
        },
      };
    };
    const cappedReady = await client.fetchAllReadyBeads();
    assert.equal(capCalls, 50);
    assert.equal(cappedReady.length, 50);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("62. Menus stay open with inline error on failure, guard parent beads, dialogs catch/capture ovId, and Shepherd toasts use body", async () => {
  // 61a. Agent menu keeps overlay open with inline error when Shepherd summon or sendRawToTargets fails
  const envAgentMenu = resetHerdrTestEnv({
    props: {
      role: "overlay",
      overlayKind: "agent-menu",
      overlay: "ov-agent-menu-fail",
      target: {
        address: "local/t500",
        displayName: "Lead",
        agentSlug: "michael",
        isLead: true,
        machine: "local",
        project: "herdr-app",
        repo: "/tmp/repo",
      },
      teamChildren: [{ address: "local/t501", displayName: "Worker" }],
    },
    hcImpl: async () => ({ code: 1, stdout: "", stderr: "delivery failed" }),
  });
  const menuState = makeBaseState({});
  const agentMenuView = createView("overlay", envAgentMenu.props, menuState);
  let shepherdMode = "error-res";
  const shepherdCalls = [];
  agentMenuView.client.runTeamCli = async (args) => {
    shepherdCalls.push(args);
    if (shepherdMode === "throw") {
      throw new Error("cli crashed");
    }
    return { ok: false, error: "shepherd unavailable" };
  };
  agentMenuView.client.logMessage = async () => null;

  const agentTree1 = renderWithGuard(envAgentMenu, () =>
    panelsMod.renderOverlay(agentMenuView, envAgentMenu.createCx(), envAgentMenu.theme, menuState),
  );

  // checking() blocks Shepherd summon from Agent Menu
  envAgentMenu.checking = true;
  findById(agentTree1, "ov-agent-menu-shepherd-temp")._handlers.click({}, envAgentMenu.createCx());
  await envAgentMenu.flushSpawns();
  assert.equal(shepherdCalls.length, 0);
  envAgentMenu.checking = false;

  // Failing Shepherd summon (ok: false) keeps menu open, sets ov.error, and passes body in notify
  findById(agentTree1, "ov-agent-menu-shepherd-temp")._handlers.click({}, envAgentMenu.createCx());
  await envAgentMenu.flushSpawns();
  assert.equal(envAgentMenu.closeOverlayCalls.length, 0, "agent menu must stay open on Shepherd failure");
  assert.equal(agentMenuView.overlayState.busy, false);
  assert.equal(agentMenuView.overlayState.error, "shepherd unavailable");
  assert.equal(envAgentMenu.notifyCalls[0].body, "shepherd unavailable");
  assert.equal(envAgentMenu.notifyCalls[0].message, undefined);

  const agentTreeErr = renderWithGuard(envAgentMenu, () =>
    panelsMod.renderOverlay(agentMenuView, envAgentMenu.createCx(), envAgentMenu.theme, menuState),
  );
  assert.equal(collectText(findById(agentTreeErr, "ov-agent-menu-error")).join(""), "shepherd unavailable");

  // Throwing Shepherd summon keeps menu open with caught error and uses body in notify
  shepherdMode = "throw";
  findById(agentTreeErr, "ov-agent-menu-shepherd-temp")._handlers.click({}, envAgentMenu.createCx());
  await envAgentMenu.flushSpawns();
  assert.equal(envAgentMenu.closeOverlayCalls.length, 0);
  assert.equal(agentMenuView.overlayState.error, "cli crashed");
  assert.equal(envAgentMenu.notifyCalls[1].body, "cli crashed");
  assert.equal(envAgentMenu.notifyCalls[1].message, undefined);

  // Failing Send /conclude-task keeps Agent Menu open and renders ov-agent-menu-error
  findById(agentTreeErr, "ov-agent-menu-conclude")._handlers.click({}, envAgentMenu.createCx());
  await envAgentMenu.flushSpawns();
  assert.equal(envAgentMenu.closeOverlayCalls.length, 0);
  assert.match(agentMenuView.overlayState.error, /delivery failed/);
  const agentTreeSendErr = renderWithGuard(envAgentMenu, () =>
    panelsMod.renderOverlay(agentMenuView, envAgentMenu.createCx(), envAgentMenu.theme, menuState),
  );
  assert.match(collectText(findById(agentTreeSendErr, "ov-agent-menu-error")).join(""), /delivery failed/);

  // 61b. Bead menu disables Done and Close & Archive for parent with open child
  const parentBead = { id: "bd-parent", title: "Parent epic", status: "open", priority: 2, labels: [] };
  const openChild = { id: "bd-parent.1", title: "Open child", status: "open", priority: 2, labels: [] };
  const closedChild = { id: "bd-parent.1", title: "Closed child", status: "closed", priority: 2, labels: [] };

  const envBeadMenuOpenChild = resetHerdrTestEnv({
    props: {
      role: "overlay",
      overlayKind: "bead-menu",
      overlay: "ov-bead-menu-parent",
      bead: parentBead,
      column: "In Progress",
    },
  });
  const parentOpenState = makeBaseState({ beads: [parentBead, openChild] });
  const beadMenuView1 = createView("overlay", envBeadMenuOpenChild.props, parentOpenState);
  const beadTreeOpenChild = renderWithGuard(envBeadMenuOpenChild, () =>
    panelsMod.renderOverlay(beadMenuView1, envBeadMenuOpenChild.createCx(), envBeadMenuOpenChild.theme, parentOpenState),
  );
  const doneBtnBlocked = findById(beadTreeOpenChild, "ov-bead-menu-move-done");
  const archiveBtnBlocked = findById(beadTreeOpenChild, "ov-bead-menu-archive");
  const readyBtnEnabled = findById(beadTreeOpenChild, "ov-bead-menu-move-ready");
  assert.equal(doneBtnBlocked?._handlers?.click, undefined, "Done must be disabled for parent with open child");
  assert.equal(doneBtnBlocked?._calls?.find(([m]) => m === "tooltip")?.[1]?.[0], "Close open children first");
  assert.equal(archiveBtnBlocked?._handlers?.click, undefined, "Close & Archive must be disabled for parent with open child");
  assert.equal(archiveBtnBlocked?._calls?.find(([m]) => m === "tooltip")?.[1]?.[0], "Close open children first");
  assert.ok(readyBtnEnabled?._handlers?.click, "non-Done move should remain enabled");

  // Once child is closed, Done and Close & Archive become enabled
  const parentClosedChildState = makeBaseState({ beads: [parentBead, closedChild] });
  const beadTreeClosedChild = renderWithGuard(envBeadMenuOpenChild, () =>
    panelsMod.renderOverlay(beadMenuView1, envBeadMenuOpenChild.createCx(), envBeadMenuOpenChild.theme, parentClosedChildState),
  );
  assert.ok(findById(beadTreeClosedChild, "ov-bead-menu-move-done")?._handlers?.click);
  assert.ok(findById(beadTreeClosedChild, "ov-bead-menu-archive")?._handlers?.click);

  // Already-closed parent with open child can still be Archived (only Close & Archive is blocked)
  const closedParent = { ...parentBead, status: "closed" };
  const closedParentState = makeBaseState({ beads: [closedParent, openChild] });
  const envClosedParent = resetHerdrTestEnv({
    props: {
      role: "overlay",
      overlayKind: "bead-menu",
      overlay: "ov-bead-menu-closed-parent",
      bead: closedParent,
      column: "Done",
    },
  });
  const closedParentView = createView("overlay", envClosedParent.props, closedParentState);
  const closedParentTree = renderWithGuard(envClosedParent, () =>
    panelsMod.renderOverlay(closedParentView, envClosedParent.createCx(), envClosedParent.theme, closedParentState),
  );
  assert.ok(findById(closedParentTree, "ov-bead-menu-archive")?._handlers?.click);

  // 61c. Dialogs (new-task, ask-human, add-memory): capture ovId before await, skip post-close notify, catch errors
  const envTask = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "new-task", overlay: "ov-new-task-1" },
  });
  const taskState = makeBaseState({});
  const taskView = createView("overlay", envTask.props, taskState);
  taskView.overlayState.title = "My task";
  let resolveCreateBead;
  let rejectNextCreate = false;
  taskView.client.createBead = () => {
    if (rejectNextCreate) return Promise.reject(new Error("dolt write failed"));
    return new Promise((r) => { resolveCreateBead = r; });
  };
  const taskTree = renderWithGuard(envTask, () =>
    panelsMod.renderOverlay(taskView, envTask.createCx(), envTask.theme, taskState),
  );
  findById(taskTree, "ov-task-create")._handlers.click({}, envTask.createCx());
  await Promise.resolve();
  await Promise.resolve();
  const notifiesAtStart = envTask.notifyCount;
  // Mutate props().overlay while async call is in flight to verify pre-await capture
  envTask.props.overlay = "mutated-after-spawn";
  resolveCreateBead({ id: "bd-new" });
  await envTask.flushSpawns();
  assert.equal(envTask.closeOverlayCalls.length, 1);
  assert.equal(envTask.closeOverlayCalls[0].id, "ov-new-task-1");
  assert.equal(envTask.notifyCount, notifiesAtStart, "must not call asyncCx.notify() after closeOverlay");

  // Failed createBead keeps overlay open with ov.error
  rejectNextCreate = true;
  findById(taskTree, "ov-task-create")._handlers.click({}, envTask.createCx());
  await envTask.flushSpawns();
  assert.equal(envTask.closeOverlayCalls.length, 1);
  assert.equal(taskView.overlayState.error, "dolt write failed");
  assert.equal(taskView.overlayState.busy, false);

  // ask-human catch & pre-await ovId
  const envAsk = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "ask-human", overlay: "ov-ask-1", beadId: "bd-1" },
  });
  const askView = createView("overlay", envAsk.props, taskState);
  askView.overlayState.text = "Proceed?";
  askView.client.runTeamCli = async () => {
    throw new Error("ask cli failed");
  };
  const askTree = renderWithGuard(envAsk, () =>
    panelsMod.renderOverlay(askView, envAsk.createCx(), envAsk.theme, taskState),
  );
  findById(askTree, "ov-ask-submit")._handlers.click({}, envAsk.createCx());
  await envAsk.flushSpawns();
  assert.equal(envAsk.closeOverlayCalls.length, 0);
  assert.equal(askView.overlayState.error, "ask cli failed");
  assert.equal(askView.overlayState.busy, false);

  // add-memory catch & pre-await ovId
  const envMemDlg = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "add-memory", overlay: "ov-mem-1" },
  });
  const memDlgView = createView("overlay", envMemDlg.props, taskState);
  memDlgView.overlayState.memBody = "Remember this";
  memDlgView.client.putMemory = async () => {
    throw new Error("bd memory failed");
  };
  const memDlgTree = renderWithGuard(envMemDlg, () =>
    panelsMod.renderOverlay(memDlgView, envMemDlg.createCx(), envMemDlg.theme, taskState),
  );
  findById(memDlgTree, "ov-mem-save")._handlers.click({}, envMemDlg.createCx());
  await envMemDlg.flushSpawns();
  assert.equal(envMemDlg.closeOverlayCalls.length, 0);
  assert.equal(memDlgView.overlayState.error, "bd memory failed");
  assert.equal(memDlgView.overlayState.busy, false);

  // 61d. memory.js Send catches rejected runTeamCli and guards checking()
  const envMemPanel = resetHerdrTestEnv({
    terminals: [
      { address: "local/t10", state: "live", status: "idle", labels: { "team.agent": "coder" } },
    ],
  });
  const memPanelState = makeBaseState({
    agentProfiles: [{ slug: "coder", display_name: "Coder", harness: "claude", model: "sonnet", role: "Worker" }],
    notes: [{ id: "n-1", agent: "coder", kind: "note", title: "Tip", body: "Check tests" }],
  });
  const memPanelView = createView("panel", {}, memPanelState);
  let memSendCalls = 0;
  memPanelView.client.runTeamCli = async () => {
    memSendCalls += 1;
    throw new Error("send exploded");
  };
  const memTree = renderWithGuard(envMemPanel, () =>
    memoryMod.renderMemory(memPanelView, envMemPanel.createCx(), envMemPanel.theme, memPanelState),
  );
  envMemPanel.checking = true;
  findById(memTree, "mem-send-note-n-1")._handlers.click({}, envMemPanel.createCx());
  await envMemPanel.flushSpawns();
  assert.equal(memSendCalls, 0);
  envMemPanel.checking = false;

  findById(memTree, "mem-send-note-n-1")._handlers.click({}, envMemPanel.createCx());
  await envMemPanel.flushSpawns();
  assert.equal(memSendCalls, 1);
  assert.equal(memPanelView.memory.busy, false);
  assert.equal(memPanelView.memory.error, "send exploded");

  // 61e. team_member.js skips evCx.notify() after closeOverlay(ovId)
  const envTm = resetHerdrTestEnv({
    props: {
      role: "overlay",
      overlayKind: "team-member-override",
      overlay: "ov-tm-close",
      teamSlug: "core",
      agentSlug: "coder",
      baseProfile: { slug: "coder", harness: "claude", model: "sonnet", role: "Worker" },
    },
  });
  const tmView = createView("overlay", envTm.props, memPanelState);
  const tmTree = renderWithGuard(envTm, () =>
    panelsMod.renderOverlay(tmView, envTm.createCx(), envTm.theme, memPanelState),
  );
  const tmCxApply = envTm.createCx();
  findById(tmTree, "ov-mem-apply")._handlers.click({}, tmCxApply);
  assert.equal(envTm.closeOverlayCalls.length, 1);
  assert.equal(envTm.notifyCount, 0, "Apply must not call notify() after closeOverlay");

  const tmCxReset = envTm.createCx();
  findById(tmTree, "ov-mem-reset")._handlers.click({}, tmCxReset);
  assert.equal(envTm.closeOverlayCalls.length, 2);
  assert.equal(envTm.notifyCount, 0, "Reset must not call notify() after closeOverlay");

  // 61f. Room header stopShepherdSession passes body (not message) on ok:false and catch
  const envRoomHdr = resetHerdrTestEnv({});
  const roomHdrView = createView("panel", {}, makeBaseState({}));
  let stopThrow = false;
  roomHdrView.client.runTeamCli = async () => {
    if (stopThrow) throw new Error("stop crashed");
    return { ok: false, error: "stop failed" };
  };
  roomHeaderMod.stopShepherdSession(roomHdrView, envRoomHdr.createCx());
  await envRoomHdr.flushSpawns();
  assert.equal(envRoomHdr.notifyCalls[0].body, "stop failed");
  assert.equal(envRoomHdr.notifyCalls[0].message, undefined);

  stopThrow = true;
  roomHeaderMod.stopShepherdSession(roomHdrView, envRoomHdr.createCx());
  await envRoomHdr.flushSpawns();
  assert.equal(envRoomHdr.notifyCalls[1].body, "stop crashed");
  assert.equal(envRoomHdr.notifyCalls[1].message, undefined);

  // 61g. runTeamCli skips exec when checking() is true, and bead-detail Close guards missing ovId
  const envChk = resetHerdrTestEnv({ checking: true });
  const chkClient = new clientMod.TeamClient();
  const chkCli = await chkClient.runTeamCli(["status"]);
  assert.equal(chkCli.ok, false);
  assert.equal(envChk.execCalls.length, 0);

  const envBdNoId = resetHerdrTestEnv({
    props: { role: "overlay", overlayKind: "bead-detail", overlay: "", beadId: "bd-1" },
  });
  const bdState = makeBaseState({ beads: [{ id: "bd-1", title: "One", status: "open" }] });
  const bdView = createView("overlay", envBdNoId.props, bdState);
  const bdTree = renderWithGuard(envBdNoId, () =>
    panelsMod.renderOverlay(bdView, envBdNoId.createCx(), envBdNoId.theme, bdState),
  );
  findById(bdTree, "ov-bead-close")._handlers.click({}, envBdNoId.createCx());
  assert.equal(envBdNoId.closeOverlayCalls.length, 0);
});

test("63. runBusy and bead_menu runMenuMutation detach onto host bgLoop and notifyOnError when overlay closes mid-flight", async () => {
  const beadMenuMod = await import("../herdr/mods/team/views/overlays/bead_menu.js");
  const { closeOverlay } = await import("herdr");
  const env = resetHerdrTestEnv({
    props: {
      role: "overlay",
      overlayKind: "bead-menu",
      overlay: "ov-bead-menu-detach",
      bead: { id: "bd-detach-1", title: "Detach Menu Test", status: "open", priority: 2, labels: [] },
      column: "Ready",
    },
  });
  const state = makeBaseState({
    beads: [{ id: "bd-detach-1", title: "Detach Menu Test", status: "open", priority: 2, labels: [] }],
  });
  const client = new clientMod.TeamClient();
  Object.assign(client.state, state);
  const hostCx = env.createCx();
  const bgLoopPromise = client._runBgLoop(hostCx);

  try {
    const doomedCx = {
      ...env.createCx(),
      spawn() {
        throw new Error("must run on bg loop");
      },
    };

    // 63a. uiMod.runBusy with detachOnBgHost + notifyOnError runs on bgLoop and emits toast on failure
    const busyTarget = { busy: false, error: "", status: "" };
    let rejectBusy;
    const ver0 = Number(env.sharedMap.get("team.dataVersion")) || 0;
    const started = uiMod.runBusy(
      doomedCx,
      busyTarget,
      {
        detachOnBgHost: true,
        client,
        notifyOnError: (errMsg) => ({ title: "Busy failed", body: errMsg, level: "error" }),
      },
      () => new Promise((_, reject) => { rejectBusy = reject; }),
    );
    assert.equal(started, true);
    assert.equal(busyTarget.busy, true);
    for (let i = 0; i < 8 && typeof rejectBusy !== "function"; i += 1) {
      await Promise.resolve();
    }
    rejectBusy(new Error("bg task exploded"));
    for (let i = 0; i < 12 && (env.notifyCalls.length === 0 || busyTarget.busy); i += 1) {
      await Promise.resolve();
    }
    assert.equal(busyTarget.busy, false);
    assert.equal(busyTarget.error, "bg task exploded");
    assert.equal(env.notifyCalls.at(-1)?.level, "error");
    assert.equal(env.notifyCalls.at(-1)?.title, "Busy failed");
    assert.equal(env.notifyCalls.at(-1)?.body, "bg task exploded");
    assert.ok((Number(env.sharedMap.get("team.dataVersion")) || 0) > ver0);

    // 63b. bead_menu buildMenuMutationRunner detaches onto bgLoop and notifies error if menu closes mid-flight
    const ov = { busy: false, error: "", status: "" };
    const view = { client, refreshBeadAfterMutation: async () => null };
    const runMenuMutation = beadMenuMod.buildMenuMutationRunner(view, ov, "bd-detach-1", "ov-bead-menu-detach");
    let rejectMenu;
    const prevNotifies = env.notifyCalls.length;
    const ver1 = Number(env.sharedMap.get("team.dataVersion")) || 0;

    runMenuMutation(
      doomedCx,
      () => new Promise((_, reject) => { rejectMenu = reject; }),
      { title: "Updated project", body: "bd-detach-1 -> alpha", level: "success" },
    );
    assert.equal(ov.busy, true);
    closeOverlay("ov-bead-menu-detach");
    for (let i = 0; i < 8 && typeof rejectMenu !== "function"; i += 1) {
      await Promise.resolve();
    }
    rejectMenu(new Error("bd serve timeout"));
    for (let i = 0; i < 12 && (env.notifyCalls.length === prevNotifies || ov.busy); i += 1) {
      await Promise.resolve();
    }
    assert.equal(ov.busy, false);
    assert.equal(ov.error, "bd serve timeout");
    assert.equal(env.notifyCalls.at(-1)?.level, "error");
    assert.match(env.notifyCalls.at(-1)?.title || "", /bd-detach-1/);
    assert.match(env.notifyCalls.at(-1)?.body || "", /bd serve timeout/);
    assert.ok((Number(env.sharedMap.get("team.dataVersion")) || 0) > ver1);
  } finally {
    client.stopBgLoop();
    await bgLoopPromise;
  }
});

test("Branchless stage:review bead renders READY FOR REVIEW, waits on: you, and hides Merge Branch / Queue Merge", () => {
  const env = resetHerdrTestEnv();
  const state = makeBaseState({
    hasSynced: true,
    hubOnline: true,
    bdOnline: true,
    hubFeatures: ["merge_queue"],
    beads: [
      {
        id: "b-plan-only",
        title: "Review launch plan",
        status: "open",
        priority: 0,
        assignee: "human",
        labels: ["stage:review"],
      },
    ],
    runs: [],
    handoffs: [
      {
        id: "ho-plan",
        bead_id: "b-plan-only",
        outcome: "review",
        next: "Review local launch plan before resuming release.",
        files: [".project/Plans/PLAN.md"],
        verification: { cmd: "markdownlint PLAN.md", exit_code: 0 },
        created_at: "2026-12-14T07:03:27Z",
      },
    ],
  });

  const view = createView("panel", {}, state);
  view.client.enqueueMergeQueue = async () => ({ ok: true });
  const tree = renderWithGuard(env, () => inboxMod.renderInbox(view, env.createCx(), env.theme, state));
  const card = findById(tree, "inbox-review-b-plan-only");
  assert.ok(card, "expected review card for branchless bead");
  const cardText = collectText(card);
  assert.ok(cardText.includes("READY FOR REVIEW"), `expected READY FOR REVIEW badge, got ${JSON.stringify(cardText)}`);
  assert.ok(!cardText.includes("AWAITING MERGE"), "branchless review card must not say AWAITING MERGE");
  assert.equal(collectText(findById(card, "inbox-review-waits-on-b-plan-only")).join(""), "waits on: you");
  assert.equal(findById(card, "inbox-review-merge-b-plan-only"), null, "Merge Branch must be hidden without a branch");
  assert.equal(findById(card, "inbox-review-queue-b-plan-only"), null, "Queue Merge must be hidden without a branch");
  assert.ok(findById(card, "inbox-review-approve-b-plan-only"), "Approve & Close must remain visible");
  assert.ok(findById(card, "inbox-review-detail-b-plan-only"), "Detail must remain visible");
  const reqBtn = findById(card, "inbox-review-req-changes-b-plan-only");
  assert.ok(reqBtn, "Request changes must remain visible");
  const reqTip = reqBtn._calls.find(([m]) => m === "tooltip")?.[1]?.[0] || "";
  assert.equal(reqTip, "Request changes: comment on bead and return to In Progress");
});
