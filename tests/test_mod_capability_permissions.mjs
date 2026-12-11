import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  helpersMod,
  roomMod,
  lifecycleMod,
  agentEdMod as agentEditorMod,
  findById,
  collectText,
  renderWithGuard,
} from "./_mod_test_helpers.mjs";

function makeTestIdentityCtx() {
  return helpersMod.buildIdentityContext(
    { core: { id: "m1", name: "local" } },
    { machines: [] },
  );
}

function getStyleArg(node, prop) {
  const found = (node?._calls || []).find(([name]) => name === prop);
  return found ? found[1][0] : undefined;
}

test("1. computeEffectivePermissions reads canonical Python effective_permissions and falls back to honest unknown", () => {
  const fromRun = helpersMod.computeEffectivePermissions({
    harness: "claude",
    run: {
      harness: "claude",
      worktree: "",
      effective_permissions: {
        harness: "claude",
        source: "run",
        restricted: true,
        enforced: true,
        read: true,
        edit: false,
        command: false,
        mcp: false,
        read_only: true,
        unsupported_no_command: false,
        bypass: true,
        bypass_label: "bypass: overridden (dontAsk)",
        edit_file_regex: "",
        group_names: ["read"],
        group_labels: ["read"],
        flags: [
          "--permission-mode dontAsk",
          "--allowedTools Read,Grep,Glob,Bash(team:*),Bash(hc:*)",
          "--disallowedTools Edit,Write,NotebookEdit,mcp__*",
        ],
        mode_label: "Read-only (team CLI)",
        worktree_mode: "no worktree (no edit)",
        tooltip: "Mode: Read-only (team CLI) | Enforcement: enforced | Groups (run): read",
      },
    },
  });
  assert.equal(fromRun.restricted, true);
  assert.equal(fromRun.enforced, true);
  assert.equal(fromRun.readOnly, true);
  assert.equal(fromRun.modeLabel, "Read-only (team CLI)");
  assert.equal(fromRun.bypassLabel, "bypass: overridden (dontAsk)");
  assert.equal(fromRun.worktreeMode, "no worktree (no edit)");
  assert.deepEqual(fromRun.flags, [
    "--permission-mode dontAsk",
    "--allowedTools Read,Grep,Glob,Bash(team:*),Bash(hc:*)",
    "--disallowedTools Edit,Write,NotebookEdit,mcp__*",
  ]);

  const fromProfile = helpersMod.computeEffectivePermissions(
    {
      harness: "pi",
      run: { harness: "pi", worktree: "/tmp/wt", branch: "bead/bd-1" },
    },
    {
      harness: "pi",
      effective_permissions: {
        harness: "pi",
        source: "profile",
        restricted: true,
        enforced: false,
        read: true,
        edit: true,
        command: true,
        mcp: true,
        read_only: false,
        unsupported_no_command: false,
        bypass: false,
        bypass_label: "bypass: off",
        edit_file_regex: "",
        group_names: ["read"],
        group_labels: ["read"],
        flags: [],
        mode_label: "Advisory (prompt only)",
        worktree_mode: "",
        tooltip: "Mode: Advisory (prompt only)",
      },
    },
  );
  assert.equal(fromProfile.restricted, true);
  assert.equal(fromProfile.enforced, false);
  assert.equal(fromProfile.modeLabel, "Advisory (prompt only)");
  assert.equal(fromProfile.worktreeMode, "worktree (bead/bd-1)");

  // Missing hub effective_permissions MUST report honest unknown state (never bypass: off / Unrestricted)
  const unknown = helpersMod.computeEffectivePermissions({
    harness: "claude",
    run: { harness: "claude", worktree: "/tmp/wt", branch: "bead/bd-2" },
  });
  assert.equal(unknown.source, "unknown");
  assert.equal(unknown.bypass, null);
  assert.equal(unknown.bypassLabel, "bypass: ?");
  assert.equal(unknown.modeLabel, "Unknown (hub has no permission data)");
  assert.equal(unknown.restricted, false);
  assert.equal(unknown.enforced, false);
  assert.equal(unknown.readOnly, false);
  assert.equal(unknown.worktreeMode, "worktree (bead/bd-2)");
  assert.deepEqual(unknown.groupLabels, ["unknown"]);
  assert.deepEqual(unknown.flags, []);
  assert.ok(unknown.tooltip.includes("Unknown (hub has no permission data)"));
  assert.ok(unknown.tooltip.includes("Bypass: ?"));
});

test("2. Room drawer Agent & Bead tabs surface advisory vs enforced permissions and Agent Editor round-trips enforce_groups", async () => {
  const idCtx = makeTestIdentityCtx();

  const reviewerProfile = {
    slug: "reviewer",
    display_name: "Reviewer",
    role: "Reviewer",
    harness: "codex",
    model: "gpt-5.3-codex",
    thinking: "high",
    bypass_permissions: true,
    enforce_groups: true,
    groups: ["read", "command"],
    effective_permissions: {
      harness: "codex",
      source: "profile",
      restricted: true,
      enforced: true,
      read: true,
      edit: false,
      command: true,
      mcp: false,
      read_only: true,
      unsupported_no_command: false,
      bypass: true,
      bypass_label: "bypass: approvals only",
      edit_file_regex: "",
      group_names: ["read", "command"],
      group_labels: ["read", "command"],
      flags: ["--sandbox read-only", "-a never"],
      mode_label: "Read + Command (no edit)",
      worktree_mode: "no worktree (no edit)",
      tooltip: "Mode: Read + Command (no edit) | Enforcement: enforced | Groups (profile): read, command | Flags: --sandbox read-only -a never | Bypass: on | Worktree: no worktree (no edit)",
    },
    markdown: "---\nslug: reviewer\nharness: codex\nmodel: gpt-5.3-codex\nrole: Reviewer\nbypass_permissions: true\nenforce_groups: true\ngroups:\n  - read\n  - command\n---\n",
  };

  const env = resetHerdrTestEnv({
    machines: [],
    terminals: [
      {
        address: "local/t-rev",
        name: "reviewer-bd-ro",
        state: "live",
        status: "idle",
        turn: 3,
        cwd: "/repo",
        labels: {
          "team.agent": "reviewer",
          "team.run": "run-rev",
          "team.bead": "bd-ro",
          "team.harness": "codex",
          "team.model": "gpt-5.3-codex",
          "team.bypass": "1",
          "team.groups": "read,command",
          "team.enforce_groups": "1",
          "team.readonly": "1",
        },
      },
      {
        address: "local/t-unlinked",
        name: "inline-reader",
        state: "live",
        status: "idle",
        turn: 1,
        cwd: "/repo",
        labels: {
          "team.run": "run-inline",
          "team.harness": "claude",
          "team.groups": "read",
          "team.enforce_groups": "1",
          "team.readonly": "1",
        },
      },
    ],
    agents: [
      { address: "local/t-rev", focused: true, status: "idle", app: "codex" },
      { address: "local/t-unlinked", focused: false, status: "idle", app: "claude" },
    ],
    focused: { agent: "local/t-rev", terminal: "local/t-rev" },
  });

  const state = {
    hubOnline: true,
    bdOnline: true,
    identityContext: idCtx,
    config: { default_machine: "local", repos: { local: "/repo" }, enforce_capability_groups: false },
    beads: [
      { id: "bd-ro", title: "Audit permissions", status: "in_progress", priority: 2, labels: [] },
    ],
    runs: [
      {
        id: "run-rev",
        bead_id: "bd-ro",
        agent: "reviewer",
        machine: "core:m1",
        terminal: "core:m1/t-rev",
        status: "running",
        repo: "/repo",
        worktree: "",
        branch: "",
        worktree_kept: false,
        harness: "codex",
        model: "gpt-5.3-codex",
        bypass_permissions: true,
        enforce_groups: true,
        groups: ["read", "command"],
        effective_permissions: {
          harness: "codex",
          source: "run",
          restricted: true,
          enforced: true,
          read: true,
          edit: false,
          command: true,
          mcp: false,
          read_only: true,
          unsupported_no_command: false,
          bypass: true,
          bypass_label: "bypass: approvals only",
          edit_file_regex: "",
          group_names: ["read", "command"],
          group_labels: ["read", "command"],
          flags: ["--sandbox read-only", "-a never"],
          mode_label: "Read + Command (no edit)",
          worktree_mode: "no worktree (no edit)",
          tooltip: "Mode: Read + Command (no edit) | Enforcement: enforced | Groups (run): read, command | Flags: --sandbox read-only -a never | Bypass: on | Worktree: no worktree (no edit)",
        },
      },
      {
        id: "run-inline",
        bead_id: "",
        agent: "inline-reader",
        machine: "core:m1",
        terminal: "core:m1/t-unlinked",
        status: "running",
        repo: "/repo",
        worktree: "",
        branch: "",
        worktree_kept: false,
        harness: "claude",
        model: "sonnet",
        bypass_permissions: false,
        enforce_groups: true,
        groups: ["read"],
        effective_permissions: {
          harness: "claude",
          source: "run",
          restricted: true,
          enforced: true,
          read: true,
          edit: false,
          command: false,
          mcp: false,
          read_only: true,
          unsupported_no_command: false,
          bypass: false,
          bypass_label: "bypass: off",
          edit_file_regex: "",
          group_names: ["read"],
          group_labels: ["read"],
          flags: [
            "--permission-mode dontAsk",
            "--allowedTools Read,Grep,Glob,Bash(team:*),Bash(hc:*)",
            "--disallowedTools Edit,Write,NotebookEdit,mcp__*",
          ],
          mode_label: "Read-only (team CLI)",
          worktree_mode: "no worktree (no edit)",
          tooltip: "Mode: Read-only (team CLI) | Enforcement: enforced | Groups (run): read",
        },
      },
    ],
    agentProfiles: [reviewerProfile],
    agentState: [],
    handoffs: [],
    assignments: [],
    activity: {},
    messages: [],
    questions: [],
    features: { assignments: false, handoffs: false, leases: false },
  };

  const client = {
    state,
    config: state.config,
    hubOnline: true,
    bdOnline: true,
    async inspectBead() {
      return state.beads[0];
    },
    async convertAgentProfile() {
      return { markdown: reviewerProfile.markdown, profile: reviewerProfile };
    },
  };

  const drawerView = {
    role: "room-drawer",
    client,
    drawerBeadId: "",
    drawerBeadDetail: null,
    drawerDiffRunId: "",
    drawerDiff: null,
    drawerLoading: false,
    drawerBusy: false,
    drawerError: "",
    bumpRefresh() {},
    syncRoomDrawerTarget() {},
  };
  lifecycleMod.initDrawerState(drawerView);

  // Bead tab shows perms chip for enforced run
  env.sharedMap.set("team.drawerTab", "bead");
  const beadTree = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
  const beadPerms = findById(beadTree, "room-drawer-bead-permissions");
  assert.ok(beadPerms, "expected room-drawer-bead-permissions chip on Bead tab");
  assert.ok(collectText(beadPerms).join("").includes("Read + Command (no edit)"));

  // Agent tab (linked profile) shows EFFECTIVE PERMISSIONS card + enforce_groups checkbox
  env.sharedMap.set("team.drawerTab", "agent");
  renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
  await env.flushSpawns();
  const linkedTree = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
  const permsCard = findById(linkedTree, "room-drawer-agent-permissions");
  assert.ok(permsCard, "expected room-drawer-agent-permissions on linked Agent tab");
  assert.equal(collectText(findById(linkedTree, "room-drawer-perms-mode")).join(""), "Read + Command (no edit)");
  assert.ok(collectText(findById(linkedTree, "room-drawer-perms-flags")).join("").includes("--sandbox read-only -a never"));
  assert.equal(collectText(findById(linkedTree, "room-drawer-perms-bypass")).join(""), "bypass: approvals only");
  assert.equal(collectText(findById(linkedTree, "room-drawer-perms-worktree")).join(""), "no worktree (no edit)");

  const enforceBox = findById(linkedTree, `${drawerView.agentEd.prefix}-ed-enforce-groups-checkbox`);
  assert.ok(enforceBox, "expected enforce_groups checkbox in Agent Editor");
  assert.equal(drawerView.agentEd.enforceGroups, true);
  assert.equal(agentEditorMod.buildProfileDataFromEditor(drawerView.agentEd).enforce_groups, true);

  // Switch to unlinked inline Claude read-only terminal -> still shows EFFECTIVE PERMISSIONS card with Team CLI carve-out
  env.agents[0].focused = false;
  env.agents[1].focused = true;
  env.focused = { agent: "local/t-unlinked", terminal: "local/t-unlinked" };
  const unlinkedTree = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
  assert.ok(findById(unlinkedTree, "room-drawer-agent-unlinked-pane"));
  assert.ok(findById(unlinkedTree, "room-drawer-agent-permissions"), "expected permissions card on unlinked tab");
  assert.equal(collectText(findById(unlinkedTree, "room-drawer-perms-mode")).join(""), "Read-only (team CLI)");
  assert.ok(
    collectText(findById(unlinkedTree, "room-drawer-perms-flags"))
      .join("")
      .includes("--permission-mode dontAsk --allowedTools Read,Grep,Glob,Bash(team:*),Bash(hc:*) --disallowedTools Edit,Write,NotebookEdit,mcp__*"),
  );
});

test("3. Room drawer Agent & Bead tabs render unknown permission state with distinct non-green styling when hub omits effective_permissions", () => {
  const idCtx = makeTestIdentityCtx();
  const env = resetHerdrTestEnv({
    machines: [],
    terminals: [
      {
        address: "local/t-legacy",
        name: "legacy-worker",
        state: "live",
        status: "idle",
        turn: 1,
        cwd: "/repo",
        labels: {
          "team.run": "run-legacy",
          "team.bead": "bd-legacy",
          "team.harness": "claude",
        },
      },
    ],
    agents: [
      { address: "local/t-legacy", focused: true, status: "idle", app: "claude" },
    ],
    focused: { agent: "local/t-legacy", terminal: "local/t-legacy" },
  });

  const state = {
    hubOnline: true,
    bdOnline: true,
    identityContext: idCtx,
    config: { default_machine: "local", repos: { local: "/repo" } },
    beads: [
      { id: "bd-legacy", title: "Legacy run without effective_permissions", status: "in_progress", priority: 2, labels: [] },
    ],
    runs: [
      {
        id: "run-legacy",
        bead_id: "bd-legacy",
        agent: "legacy-worker",
        machine: "core:m1",
        terminal: "core:m1/t-legacy",
        status: "running",
        repo: "/repo",
        worktree: "",
        branch: "",
        worktree_kept: false,
        harness: "claude",
        model: "sonnet",
      },
    ],
    agentProfiles: [],
    agentState: [],
    handoffs: [],
    assignments: [],
    activity: {},
    messages: [],
    questions: [],
    features: { assignments: false, handoffs: false, leases: false },
  };

  const client = {
    state,
    config: state.config,
    hubOnline: true,
    bdOnline: true,
    async inspectBead() {
      return state.beads[0];
    },
  };

  const drawerView = {
    role: "room-drawer",
    client,
    drawerBeadId: "",
    drawerBeadDetail: null,
    drawerDiffRunId: "",
    drawerDiff: null,
    drawerLoading: false,
    drawerBusy: false,
    drawerError: "",
    bumpRefresh() {},
    syncRoomDrawerTarget() {},
  };
  lifecycleMod.initDrawerState(drawerView);

  env.sharedMap.set("team.drawerTab", "bead");
  const beadTree = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
  const beadPerms = findById(beadTree, "room-drawer-bead-permissions");
  assert.ok(beadPerms, "expected room-drawer-bead-permissions badge for unknown permission state");
  assert.equal(collectText(beadPerms).join(""), "perms: Unknown (hub has no permission data)");
  assert.equal(getStyleArg(beadPerms, "text_color"), env.theme.working);
  assert.notEqual(getStyleArg(beadPerms, "text_color"), env.theme.done);

  env.sharedMap.set("team.drawerTab", "agent");
  const agentTree = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
  const permsCard = findById(agentTree, "room-drawer-agent-permissions");
  assert.ok(permsCard, "expected room-drawer-agent-permissions card for unknown state");
  const modeChip = findById(agentTree, "room-drawer-perms-mode");
  assert.equal(collectText(modeChip).join(""), "Unknown (hub has no permission data)");
  assert.equal(getStyleArg(modeChip, "text_color"), env.theme.working);
  assert.notEqual(getStyleArg(modeChip, "text_color"), env.theme.done);
  assert.equal(collectText(findById(agentTree, "room-drawer-perms-grp-0")).join(""), "unknown");
  assert.ok(collectText(findById(agentTree, "room-drawer-perms-flags")).join("").includes("unknown (hub has no permission data)"));
  const bypassNode = findById(agentTree, "room-drawer-perms-bypass");
  assert.equal(collectText(bypassNode).join(""), "bypass: ?");
  assert.equal(getStyleArg(bypassNode, "text_color"), env.theme.working);
  assert.notEqual(getStyleArg(permsCard, "border_color"), `${env.theme.done}55`);
});

test("4. _normalizeEffectivePermissions preserves tri-state bypass: null for hub payloads (source: unknown and source: labels)", () => {
  // Direct normalization checks: explicit bypass: null and omitted bypass_label fallback
  const hubUnknown = helpersMod.computeEffectivePermissions({
    harness: "",
    run: {
      harness: "",
      worktree: "",
      effective_permissions: {
        harness: "",
        source: "unknown",
        restricted: false,
        enforced: false,
        read: true,
        edit: true,
        command: true,
        mcp: true,
        read_only: false,
        unsupported_no_command: false,
        bypass: null,
        edit_file_regex: "",
        group_names: [],
        group_labels: [],
        flags: [],
        mode_label: "Unknown (no launch data)",
        worktree_mode: "no worktree",
        tooltip: "Mode: Unknown (no launch data) | Bypass: unknown | Worktree: no worktree",
      },
    },
  });
  assert.equal(hubUnknown.source, "unknown");
  assert.equal(hubUnknown.bypass, null);
  assert.equal(hubUnknown.bypassLabel, "bypass: ?");

  const hubUnknownUndefined = helpersMod.computeEffectivePermissions({
    run: {
      effective_permissions: {
        source: "unknown",
        mode_label: "Unknown (no launch data)",
      },
    },
  });
  assert.equal(hubUnknownUndefined.bypass, null);
  assert.equal(hubUnknownUndefined.bypassLabel, "bypass: ?");

  const hubLabels = helpersMod.computeEffectivePermissions({
    harness: "claude",
    run: {
      harness: "claude",
      worktree: "",
      effective_permissions: {
        harness: "claude",
        source: "labels",
        restricted: true,
        enforced: true,
        read: true,
        edit: false,
        command: false,
        mcp: false,
        read_only: true,
        unsupported_no_command: false,
        bypass: null,
        edit_file_regex: "",
        group_names: ["read"],
        group_labels: ["read"],
        flags: [
          "--permission-mode dontAsk",
          "--allowedTools Read,Grep,Glob,Bash(team:*),Bash(hc:*)",
          "--disallowedTools Edit,Write,NotebookEdit,mcp__*",
        ],
        mode_label: "Read-only (team CLI)",
        worktree_mode: "no worktree (no edit)",
        tooltip: "Mode: Read-only (team CLI) | Enforcement: enforced | Groups (labels): read | Bypass: unknown",
      },
    },
  });
  assert.equal(hubLabels.source, "labels");
  assert.equal(hubLabels.bypass, null);
  assert.equal(hubLabels.bypassLabel, "bypass: ?");

  // Room drawer Agent tab renders t.working (not t.dim) for perms.bypass === null on both source: unknown and source: labels
  const idCtx = makeTestIdentityCtx();
  const env = resetHerdrTestEnv({
    machines: [],
    terminals: [
      {
        address: "local/t-unknown",
        name: "mystery-agent",
        state: "live",
        status: "idle",
        turn: 1,
        cwd: "/repo",
        labels: { "team.run": "run-unknown" },
      },
      {
        address: "local/t-labels",
        name: "labeled-ro",
        state: "live",
        status: "idle",
        turn: 2,
        cwd: "/repo",
        labels: {
          "team.run": "run-labels",
          "team.harness": "claude",
          "team.groups": "read",
          "team.enforce_groups": "1",
        },
      },
    ],
    agents: [
      { address: "local/t-unknown", focused: true, status: "idle", app: "claude" },
      { address: "local/t-labels", focused: false, status: "idle", app: "claude" },
    ],
    focused: { agent: "local/t-unknown", terminal: "local/t-unknown" },
  });

  const state = {
    hubOnline: true,
    bdOnline: true,
    identityContext: idCtx,
    config: { default_machine: "local", repos: { local: "/repo" } },
    beads: [],
    runs: [
      {
        id: "run-unknown",
        bead_id: "",
        agent: "mystery-agent",
        machine: "core:m1",
        terminal: "core:m1/t-unknown",
        status: "running",
        repo: "/repo",
        worktree: "",
        branch: "",
        harness: "",
        effective_permissions: {
          harness: "",
          source: "unknown",
          restricted: false,
          enforced: false,
          read: true,
          edit: true,
          command: true,
          mcp: true,
          read_only: false,
          unsupported_no_command: false,
          bypass: null,
          bypass_label: "bypass: ?",
          edit_file_regex: "",
          group_names: [],
          group_labels: [],
          flags: [],
          mode_label: "Unknown (no launch data)",
          worktree_mode: "no worktree",
          tooltip: "Mode: Unknown (no launch data) | Bypass: unknown | Worktree: no worktree",
        },
      },
      {
        id: "run-labels",
        bead_id: "",
        agent: "labeled-ro",
        machine: "core:m1",
        terminal: "core:m1/t-labels",
        status: "running",
        repo: "/repo",
        worktree: "",
        branch: "",
        harness: "claude",
        effective_permissions: {
          harness: "claude",
          source: "labels",
          restricted: true,
          enforced: true,
          read: true,
          edit: false,
          command: false,
          mcp: false,
          read_only: true,
          unsupported_no_command: false,
          bypass: null,
          bypass_label: "bypass: ?",
          edit_file_regex: "",
          group_names: ["read"],
          group_labels: ["read"],
          flags: [
            "--permission-mode dontAsk",
            "--allowedTools Read,Grep,Glob,Bash(team:*),Bash(hc:*)",
            "--disallowedTools Edit,Write,NotebookEdit,mcp__*",
          ],
          mode_label: "Read-only (team CLI)",
          worktree_mode: "no worktree (no edit)",
          tooltip: "Mode: Read-only (team CLI) | Enforcement: enforced | Groups (labels): read | Bypass: unknown",
        },
      },
    ],
    agentProfiles: [],
    agentState: [],
    handoffs: [],
    assignments: [],
    activity: {},
    messages: [],
    questions: [],
    features: { assignments: false, handoffs: false, leases: false },
  };

  const drawerView = {
    role: "room-drawer",
    client: { state, config: state.config, hubOnline: true, bdOnline: true },
    drawerBeadId: "",
    drawerBeadDetail: null,
    drawerDiffRunId: "",
    drawerDiff: null,
    drawerLoading: false,
    drawerBusy: false,
    drawerError: "",
    bumpRefresh() {},
    syncRoomDrawerTarget() {},
  };
  lifecycleMod.initDrawerState(drawerView);
  env.sharedMap.set("team.drawerTab", "agent");

  // 1) Hub payload with source: 'unknown' and bypass: null
  const unknownTree = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
  const unknownBypass = findById(unknownTree, "room-drawer-perms-bypass");
  assert.equal(collectText(unknownBypass).join(""), "bypass: ?");
  assert.equal(getStyleArg(unknownBypass, "text_color"), env.theme.working);

  // 2) Hub payload with source: 'labels' and bypass: null
  env.agents[0].focused = false;
  env.agents[1].focused = true;
  env.focused = { agent: "local/t-labels", terminal: "local/t-labels" };
  const labelsTree = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, state));
  const labelsBypass = findById(labelsTree, "room-drawer-perms-bypass");
  assert.equal(collectText(labelsBypass).join(""), "bypass: ?");
  assert.equal(getStyleArg(labelsBypass, "text_color"), env.theme.working);
  assert.notEqual(getStyleArg(labelsBypass, "text_color"), env.theme.dim);
  assert.equal(collectText(findById(labelsTree, "room-drawer-perms-mode")).join(""), "Read-only (team CLI)");
});
