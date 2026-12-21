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

test("53. renderPathInput supports local folder/file OS pickers, remote POSIX sh browse popup with reqSeq guard, and renders Browse buttons on all 9 path inputs", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: "dev-02", layout: "ready" }],
  });

  // 53a. Local folder mode (cancel = no-op, select = updates input + dirty)
  const localBrowseState = pathPickerMod.createPathBrowseState();
  const localInp = gpuiBaseMod.InputState.new({ value: "" });
  let localSelected = "";
  let localDirty = false;
  const renderLocal = () =>
    renderWithGuard(env, () =>
      pathPickerMod.renderPathInput(env.theme, {
        id: "test-local-dir",
        inputEl: uiMod.inputBox(env.theme, "test-local-dir-wrap", localInp),
        browseState: localBrowseState,
        machine: "local",
        initialPath: localSelected,
        mode: "folder",
        onSelect: (chosen) => {
          localSelected = chosen;
          localInp.set_value(chosen);
          localDirty = true;
        },
      }),
    );

  const localTree1 = renderLocal();
  const localBrowseBtn = findById(localTree1, "test-local-dir-browse");
  assert.ok(localBrowseBtn, "expected local Browse button");
  assert.equal(
    localBrowseBtn._calls.find(([m]) => m === "tooltip")?.[1]?.[0],
    "Browse for folder on local",
  );

  // Cancel returns null -> safe no-op
  env.pickFolderResult = null;
  localBrowseBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(env.pickFolderCalls.length, 1);
  assert.equal(localSelected, "");
  assert.equal(localDirty, false);

  // Selection updates input + dirty flag
  env.pickFolderResult = "/Users/test/work/my-repo";
  localBrowseBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(env.pickFolderCalls.length, 2);
  assert.equal(localSelected, "/Users/test/work/my-repo");
  assert.equal(localInp.value(), "/Users/test/work/my-repo");
  assert.equal(localDirty, true);

  // 53b. Local file mode (pickFiles with multiple: false)
  const fileBrowseState = pathPickerMod.createPathBrowseState();
  const fileInp = gpuiBaseMod.InputState.new({ value: "" });
  let fileSelected = "";
  env.pickFilesResult = ["/Users/test/.config/herdr-team/summary-key"];
  const fileTree = renderWithGuard(env, () =>
    pathPickerMod.renderPathInput(env.theme, {
      id: "test-local-file",
      inputEl: uiMod.inputBox(env.theme, "test-local-file-wrap", fileInp),
      browseState: fileBrowseState,
      machine: "local",
      initialPath: "",
      mode: "file",
      onSelect: (chosen) => {
        fileSelected = chosen;
        fileInp.set_value(chosen);
      },
    }),
  );
  const fileBrowseBtn = findById(fileTree, "test-local-file-browse");
  assert.ok(fileBrowseBtn);
  assert.equal(
    fileBrowseBtn._calls.find(([m]) => m === "tooltip")?.[1]?.[0],
    "Browse for file on local",
  );
  fileBrowseBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(env.pickFilesCalls.length, 1);
  assert.deepEqual(env.pickFilesCalls[0], { prompt: "Select file", multiple: false });
  assert.equal(fileSelected, "/Users/test/.config/herdr-team/summary-key");
  assert.equal(fileInp.value(), "/Users/test/.config/herdr-team/summary-key");

  // 53c. Remote mode (machine: "dev-02")
  const remoteBrowseState = pathPickerMod.createPathBrowseState();
  const remoteInp = gpuiBaseMod.InputState.new({ value: "" });
  let remoteSelected = "";
  env.execImpl = async (cmd, args, opts) => {
    if (cmd === "sh") {
      const target = args?.[3] || "";
      if (target === "/home/dev/work") {
        return {
          code: 0,
          stdout: "CWD\t/home/dev/work\0PARENT\t/home/dev\0D\therdr-app\0D\tdocs\0",
          stderr: "",
        };
      }
      return {
        code: 0,
        stdout: "CWD\t/home/dev\0PARENT\t/home\0D\twork\0D\tlogs\0",
        stderr: "",
      };
    }
    return { code: 0, stdout: "", stderr: "" };
  };

  const renderRemote = () =>
    renderWithGuard(env, () =>
      pathPickerMod.renderPathInput(env.theme, {
        id: "test-remote",
        inputEl: uiMod.inputBox(env.theme, "test-remote-wrap", remoteInp),
        browseState: remoteBrowseState,
        machine: "dev-02",
        initialPath: remoteSelected,
        mode: "folder",
        onSelect: (chosen) => {
          remoteSelected = chosen;
          remoteInp.set_value(chosen);
        },
      }),
    );

  const remoteTreeClosed = renderRemote();
  const remoteBrowseBtn = findById(remoteTreeClosed, "test-remote-browse");
  assert.ok(remoteBrowseBtn);
  assert.equal(
    remoteBrowseBtn._calls.find(([m]) => m === "tooltip")?.[1]?.[0],
    "Browse folders on dev-02",
  );

  // Open remote browser
  remoteBrowseBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(env.execCalls.length, 1);
  assert.equal(env.execCalls[0].cmd, "sh");
  assert.equal(env.execCalls[0].opts?.on, "dev-02");

  const remoteTreeOpen = renderRemote();
  assert.ok(findById(remoteTreeOpen, "test-remote-browse-popup"));
  const remoteScroll = findById(remoteTreeOpen, "test-remote-browse-scroll");
  assert.ok(remoteScroll);
  const scrollH = remoteScroll._calls.find(([m]) => m === "h")?.[1]?.[0];
  assert.ok(typeof scrollH === "number" && scrollH > 0, `expected explicit non-zero scroll height, got ${scrollH}`);

  // Navigate into subdirectory "work"
  findById(remoteTreeOpen, "test-remote-browse-entry-0")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(remoteBrowseState.cwd, "/home/dev/work");

  const remoteTreeSub = renderRemote();
  assert.ok(collectText(findById(remoteTreeSub, "test-remote-browse-entry-0")).includes("herdr-app"));

  // Navigate Up back to /home/dev
  findById(remoteTreeSub, "test-remote-browse-up")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(remoteBrowseState.cwd, "/home/dev");

  // Stale reqSeq guard: slow first request discarded when newer request finishes first
  let resolveSlow;
  let callNum = 0;
  env.execImpl = async () => {
    callNum += 1;
    if (callNum === 1) {
      return new Promise((resolve) => {
        resolveSlow = resolve;
      });
    }
    return {
      code: 0,
      stdout: "CWD\t/home/dev/fresh\0PARENT\t/home/dev\0D\tnewest\0",
      stderr: "",
    };
  };
  const remoteTreeForSeq = renderRemote();
  findById(remoteTreeForSeq, "test-remote-browse-home")._handlers.click({}, env.createCx());
  findById(remoteTreeForSeq, "test-remote-browse-home")._handlers.click({}, env.createCx());
  for (let i = 0; i < 6; i += 1) await Promise.resolve();
  assert.equal(remoteBrowseState.cwd, "/home/dev/fresh");
  resolveSlow({
    code: 0,
    stdout: "CWD\t/home/dev/stale\0PARENT\t/home/dev\0D\told\0",
    stderr: "",
  });
  await env.flushSpawns();
  assert.equal(remoteBrowseState.cwd, "/home/dev/fresh", "stale exec completion must be ignored");

  // Click Select this folder -> sets input and closes popup
  const remoteTreeReady = renderRemote();
  findById(remoteTreeReady, "test-remote-browse-select")._handlers.click({}, env.createCx());
  assert.equal(remoteSelected, "/home/dev/fresh");
  assert.equal(remoteInp.value(), "/home/dev/fresh");
  assert.equal(remoteBrowseState.openId, "");

  // 53c-2. Real /bin/sh execution of REMOTE_LIST_SH (folder, file, spaces, empty dir -> exit 0)
  if (fs.existsSync("/bin/sh")) {
    const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), "herdr-browse-"));
    try {
      fs.mkdirSync(path.join(tmpRoot, "alpha"));
      fs.mkdirSync(path.join(tmpRoot, "my repo"));
      fs.mkdirSync(path.join(tmpRoot, "empty dir"));
      fs.writeFileSync(path.join(tmpRoot, "secret.key"), "k", "utf8");
      fs.writeFileSync(path.join(tmpRoot, "notes.txt"), "n", "utf8");

      const folderOut = execFileSync(
        "/bin/sh",
        ["-c", pathPickerMod.REMOTE_LIST_SH, "browse", tmpRoot, "folder"],
        { encoding: "utf8" },
      );
      const folderParsed = pathPickerMod.parseRemoteBrowseOutput(folderOut);
      assert.equal(folderParsed.cwd, fs.realpathSync(tmpRoot));
      assert.deepEqual(
        folderParsed.entries.map((e) => `${e.kind}:${e.name}`),
        ["dir:alpha", "dir:empty dir", "dir:my repo"],
      );

      const fileOut = execFileSync(
        "/bin/sh",
        ["-c", pathPickerMod.REMOTE_LIST_SH, "browse", tmpRoot, "file"],
        { encoding: "utf8" },
      );
      const fileParsed = pathPickerMod.parseRemoteBrowseOutput(fileOut);
      assert.deepEqual(
        fileParsed.entries.map((e) => `${e.kind}:${e.name}`),
        ["dir:alpha", "dir:empty dir", "dir:my repo", "file:notes.txt", "file:secret.key"],
      );

      const emptyOut = execFileSync(
        "/bin/sh",
        ["-c", pathPickerMod.REMOTE_LIST_SH, "browse", path.join(tmpRoot, "empty dir"), "file"],
        { encoding: "utf8" },
      );
      const emptyParsed = pathPickerMod.parseRemoteBrowseOutput(emptyOut);
      assert.equal(emptyParsed.cwd, fs.realpathSync(path.join(tmpRoot, "empty dir")));
      assert.deepEqual(emptyParsed.entries, []);
    } finally {
      fs.rmSync(tmpRoot, { recursive: true, force: true });
    }
  }

  // 53c-3. Remote file-mode selection, empty dir, error display, x close, mouse_down_out, and shared browseState switch
  const rFileState = pathPickerMod.createPathBrowseState();
  const rFileInp = gpuiBaseMod.InputState.new({ value: "" });
  let rFileChosen = "";
  env.execImpl = async () => ({
    code: 0,
    stdout: "CWD\t/home/dev/keys\0PARENT\t/home/dev\0D\tarchive\0F\tapi.key\0",
    stderr: "",
  });
  const renderRFile = () =>
    renderWithGuard(env, () =>
      pathPickerMod.renderPathInput(env.theme, {
        id: "test-rfile",
        inputEl: uiMod.inputBox(env.theme, "test-rfile-wrap", rFileInp),
        browseState: rFileState,
        machine: "dev-02",
        initialPath: "",
        mode: "file",
        onSelect: (chosen) => {
          rFileChosen = chosen;
          rFileInp.set_value(chosen);
        },
      }),
    );
  const rFileClosed = renderRFile();
  const rFileBtn = findById(rFileClosed, "test-rfile-browse");
  assert.equal(rFileBtn._calls.find(([m]) => m === "tooltip")?.[1]?.[0], "Browse files on dev-02");
  rFileBtn._handlers.click({}, env.createCx());
  await env.flushSpawns();
  const rFileOpen = renderRFile();
  findById(rFileOpen, "test-rfile-browse-entry-1")._handlers.click({}, env.createCx());
  assert.equal(rFileChosen, "/home/dev/keys/api.key");
  assert.equal(rFileInp.value(), "/home/dev/keys/api.key");
  assert.equal(rFileState.openId, "");

  // Empty dir display + x close + on_mouse_down_out
  env.execImpl = async () => ({ code: 0, stdout: "CWD\t/home/dev/empty\0PARENT\t/home/dev\0", stderr: "" });
  findById(renderRFile(), "test-rfile-browse")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  const rEmptyTree = renderRFile();
  assert.ok(findById(rEmptyTree, "test-rfile-browse-empty"));
  findById(rEmptyTree, "test-rfile-browse-close")._handlers.click({}, env.createCx());
  assert.equal(rFileState.openId, "");

  findById(renderRFile(), "test-rfile-browse")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  const rOutTree = renderRFile();
  findById(rOutTree, "test-rfile-browse-menu")._handlers.mouse_down_out({}, env.createCx());
  assert.equal(rFileState.openId, "");

  // Shared browseState switch across machines/IDs clears stale cwd/entries & disables Select on error
  const sharedBrowse = pathPickerMod.createPathBrowseState();
  const slotAInp = gpuiBaseMod.InputState.new({ value: "" });
  const slotBInp = gpuiBaseMod.InputState.new({ value: "" });
  env.execImpl = async () => ({
    code: 0,
    stdout: "CWD\t/home/dev02/repo\0PARENT\t/home/dev02\0D\tsrc\0",
    stderr: "",
  });
  const treeSlotA = renderWithGuard(env, () =>
    pathPickerMod.renderPathInput(env.theme, {
      id: "slot-a",
      inputEl: uiMod.inputBox(env.theme, "slot-a-wrap", slotAInp),
      browseState: sharedBrowse,
      machine: "dev-02",
      initialPath: "",
      mode: "folder",
      onSelect: () => {},
    }),
  );
  findById(treeSlotA, "slot-a-browse")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(sharedBrowse.cwd, "/home/dev02/repo");
  assert.equal(sharedBrowse.entries.length, 1);

  env.execImpl = async () => ({ code: 1, stdout: "", stderr: "ssh unreachable" });
  const renderSlotB = () =>
    renderWithGuard(env, () =>
      pathPickerMod.renderPathInput(env.theme, {
        id: "slot-b",
        inputEl: uiMod.inputBox(env.theme, "slot-b-wrap", slotBInp),
        browseState: sharedBrowse,
        machine: "dev-03",
        initialPath: "",
        mode: "folder",
        onSelect: () => {},
      }),
    );
  findById(renderSlotB(), "slot-b-browse")._handlers.click({}, env.createCx());
  assert.equal(sharedBrowse.cwd, "");
  assert.deepEqual(sharedBrowse.entries, []);
  await env.flushSpawns();
  const treeSlotBErr = renderSlotB();
  assert.ok(collectText(findById(treeSlotBErr, "slot-b-browse-error")).join(" ").includes("ssh unreachable"));
  const selectErrBtn = findById(treeSlotBErr, "slot-b-browse-select");
  assert.ok(selectErrBtn);
  assert.equal(selectErrBtn._handlers.click, undefined, "Select this folder must be disabled on error");

  // 53d. Verify all 9 Browse buttons render across the mod
  const fullState = makeBaseState({
    agentProfiles: [{ slug: "coder", display_name: "Coder", role: "Implementer", harness: "claude", model: "sonnet", groups: ["read", "edit"] }],
    teams: [{ slug: "core", name: "Core Team", launch_mode: "lead", default_machine: "local", repo: "/Users/test/work/core", members: [{ agent: "coder", role: "Impl", count: 1 }] }],
    automations: [{ id: "a1", name: "Daily", enabled: true, schedule_kind: "daily", schedule_spec: "09:00", target_mode: "temp", agent: "coder", prompt: "go" }],
    webhooks: [{ id: "w1", slug: "gh", name: "GH", enabled: true, require_approval: true, target_mode: "persistent", agent: "coder", prompt_template: "{{payload}}" }],
    config: {
      ...tomlMod.defaultConfig(),
      worktree_roots: { local: "~/.herdr/worktrees", "dev-02": "/home/dev/wt" },
    },
  });

  // 1. Load Team
  env.props = { role: "overlay", overlayKind: "load-team" };
  const ltView = createView("overlay", { overlayKind: "load-team" }, fullState);
  const ltTree = renderWithGuard(env, () => panelsMod.renderOverlay(ltView, env.createCx(), env.theme, fullState));
  assert.ok(findById(ltTree, "ov-team-repo-browse"));

  // 2. Spawn Agent
  env.props = { role: "overlay", overlayKind: "spawn-agent" };
  const spView = createView("overlay", { overlayKind: "spawn-agent" }, fullState);
  const spTree = renderWithGuard(env, () => panelsMod.renderOverlay(spView, env.createCx(), env.theme, fullState));
  assert.ok(findById(spTree, "ov-spawn-repo-browse"));

  // 3. Create Temp
  env.props = { role: "overlay", overlayKind: "create-temp" };
  const ctView = createView("overlay", { overlayKind: "create-temp" }, fullState);
  const ctTree = renderWithGuard(env, () => panelsMod.renderOverlay(ctView, env.createCx(), env.theme, fullState));
  assert.ok(findById(ctTree, "ov-temp-repo-browse"));

  // 4. Agents & Teams Studio -> Teams tab
  env.sharedMap.set("team.studioTab", "teams");
  const stView = createView("panel", {}, fullState);
  const stTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(stView, env.createCx(), env.theme, fullState));
  await env.flushSpawns();
  assert.ok(findById(stTree, "studio-team-repo-browse"));

  // 5. Automations (Schedule & Webhook)
  const autoView = createView("panel", {}, fullState);
  const autoSchedTree = renderWithGuard(env, () => automationsMod.renderAutomations(autoView, env.createCx(), env.theme, fullState));
  await env.flushSpawns();
  const autoSchedTree2 = renderWithGuard(env, () => automationsMod.renderAutomations(autoView, env.createCx(), env.theme, fullState));
  assert.ok(findById(autoSchedTree2, "auto-sched-repo-browse") || findById(autoSchedTree, "auto-sched-repo-browse"));
  findById(autoSchedTree2, "auto-list-wh-w1")._handlers.click({}, env.createCx());
  const autoWhTree = renderWithGuard(env, () => automationsMod.renderAutomations(autoView, env.createCx(), env.theme, fullState));
  assert.ok(findById(autoWhTree, "auto-wh-repo-browse"));

  // 6, 7, 8, 9. Config (Default Repo, Worktree Roots, Summary API Key File, Roster Source)
  const cfgView = createView("panel", {}, fullState);
  const cfgTree = renderWithGuard(env, () => configMod.renderConfig(cfgView, env.createCx(), env.theme, fullState));
  await env.flushSpawns();
  assert.ok(findById(cfgTree, "config-def-repo-browse"));
  assert.ok(findById(cfgTree, "config-wt-local-browse"));
  assert.ok(findById(cfgTree, "config-wt-dev-02-browse"));
  assert.ok(findById(cfgTree, "cfg-summary-api-key-file-browse"));
  assert.ok(findById(cfgTree, "config-roster-path-browse"));

  // 53e. "default" / unset machine resolves to remote state.config.default_machine in Automations and Studio Teams
  const remoteDefaultState = makeBaseState({
    ...fullState,
    automations: [{ id: "a-def", name: "DefaultMach", enabled: true, schedule_kind: "daily", schedule_spec: "09:00", target_mode: "temp", agent: "coder", machine: "", prompt: "go" }],
    teams: [{ slug: "core-unset", name: "Core Unset", launch_mode: "lead", default_machine: null, repo: "", members: [{ agent: "coder", role: "Impl", count: 1 }] }],
    config: {
      ...tomlMod.defaultConfig(),
      default_machine: "dev-02",
    },
  });
  const autoDefView = createView("panel", {}, remoteDefaultState);
  renderWithGuard(env, () => automationsMod.renderAutomations(autoDefView, env.createCx(), env.theme, remoteDefaultState));
  await env.flushSpawns();
  const autoDefTree = renderWithGuard(env, () => automationsMod.renderAutomations(autoDefView, env.createCx(), env.theme, remoteDefaultState));
  const autoDefBrowse = findById(autoDefTree, "auto-sched-repo-browse");
  assert.equal(autoDefBrowse._calls.find(([m]) => m === "tooltip")?.[1]?.[0], "Browse folders on dev-02");

  env.sharedMap.set("team.studioTab", "teams");
  const stDefView = createView("panel", {}, remoteDefaultState);
  renderWithGuard(env, () => studioMod.renderAgentsStudio(stDefView, env.createCx(), env.theme, remoteDefaultState));
  await env.flushSpawns();
  const stDefTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(stDefView, env.createCx(), env.theme, remoteDefaultState));
  const stDefBrowse = findById(stDefTree, "studio-team-repo-browse");
  assert.equal(stDefBrowse._calls.find(([m]) => m === "tooltip")?.[1]?.[0], "Browse folders on dev-02");
});

test("73. mod.json palette entries, existing lifecycle commands, and next-attention/spawn/shepherd/focus-lead", async () => {
  // 1) mod.json palette schema & completeness
  const modJsonRaw = fs.readFileSync(path.join(MOD_ROOT, "mod.json"), "utf8");
  const modJson = JSON.parse(modJsonRaw);
  assert.equal(modJson.place, "none");
  assert.equal(modJson.focusable, true);
  assert.ok(Array.isArray(modJson.palette) && modJson.palette.length > 0, "mod.json must declare palette entries");

  const expectedCmds = [
    "room",
    "shells",
    "overview",
    "board",
    "inbox",
    "automations",
    "memory",
    "agents",
    "agents-raw",
    "agents-memory",
    "agents-teams",
    "temps",
    "config",
    "drawer-agent",
    "drawer-bead",
    "load-team",
    "new-task",
    "refresh",
    "next-attention",
    "focus",
    "spawn",
    "shepherd",
    "focus-lead",
  ];
  const seenCommands = new Set();
  for (const entry of modJson.palette) {
    assert.equal(typeof entry.title, "string");
    assert.ok(entry.title.trim().length > 0, "palette entry title must be non-empty");
    assert.equal(typeof entry.command, "string");
    assert.ok(entry.command.startsWith("team."), `command must be namespaced under team.: ${entry.command}`);
    assert.ok(entry.command.slice(5).trim().length > 0);
    assert.equal(entry.args, undefined, `mod command ${entry.command} must not declare args`);
    assert.ok(entry.group && entry.group !== "Recent", `invalid palette group on ${entry.command}`);
    assert.equal(typeof entry.words, "string");
    assert.ok(!seenCommands.has(entry.command), `duplicate palette command: ${entry.command}`);
    seenCommands.add(entry.command);
  }
  for (const sub of expectedCmds) {
    assert.ok(seenCommands.has(`team.${sub}`), `missing palette entry for team.${sub}`);
  }

  // 2) TeamMod nextCommand() routing forwards (cmd, view, cx) on sidebar role
  const cmdQueue = [];
  let resolveNextCmd = null;
  let rejectNextCmd = null;
  let stopped = false;
  const pushCommand = (cmd) => {
    if (resolveNextCmd) {
      const r = resolveNextCmd;
      resolveNextCmd = null;
      rejectNextCmd = null;
      r(cmd);
    } else {
      cmdQueue.push(cmd);
    }
  };
  const stopCommands = () => {
    stopped = true;
    if (rejectNextCmd) {
      const rej = rejectNextCmd;
      resolveNextCmd = null;
      rejectNextCmd = null;
      rej(new Error("stop"));
    }
  };
  const env = resetHerdrTestEnv({
    props: { role: "sidebar" },
    nextCommandImpl: () => {
      if (stopped) return Promise.reject(new Error("stop"));
      if (cmdQueue.length > 0) return Promise.resolve(cmdQueue.shift());
      return new Promise((resolve, reject) => {
        resolveNextCmd = resolve;
        rejectNextCmd = reject;
      });
    },
  });
  const modView = new TeamMod();
  const idCtx = makeBaseIdentityCtx("dev-box-01");
  const baseState = makeBaseState({
    identityContext: idCtx,
    identityStatus: "ready",
    agentProfiles: [
      { slug: "orchestrator", display_name: "Floor Lead", role: "orchestrator" },
      { slug: "coder", display_name: "Coder", role: "coder" },
    ],
    beads: [
      { id: "b-1", title: "Fix bug", status: "in_progress", labels: ["project:proj-a"] },
      { id: "b-2", title: "Review me", status: "open", assignee: "human", labels: ["project:proj-a", "stage:review"] },
    ],
    runs: [
      {
        id: "r-lead-a",
        agent: "orchestrator",
        machine: "core:A-local",
        terminal: "core:A-local/t-lead-a",
        project: "proj-a",
        is_temp: false,
        status: "running",
      },
      {
        id: "r-lead-b",
        agent: "orchestrator",
        machine: "core:B-remote",
        terminal: "core:B-remote/t-lead-b",
        project: "proj-b",
        is_temp: false,
        status: "running",
      },
      {
        id: "r-worker-a",
        bead_id: "b-1",
        agent: "coder",
        machine: "core:A-local",
        terminal: "core:A-local/t-worker-a",
        lead_addr: "core:A-local/t-lead-a",
        project: "proj-a",
        is_temp: true,
        status: "running",
      },
    ],
  });
  const origRefreshAll = modView.client ? modView.client.refreshAll : null;
  modView.init({}, env.createCx());
  const prevRefreshAll = origRefreshAll || modView.client.refreshAll.bind(modView.client);
  const prevRunTeamCli = modView.client.runTeamCli.bind(modView.client);
  const prevState = modView.client.state;
  try {
    modView.client.state = baseState;
    modView.client.refreshAll = async () => ({ changed: false });
    modView.client.runTeamCli = async () => ({ ok: true, data: {} });

    env.agents = [
      { address: "t-lead-a", status: "idle" },
      { address: "dev-box-01/t-lead-b", status: "idle" },
      { address: "t-worker-a", status: "blocked" },
    ];
    env.terminals = [
      {
        address: "t-lead-a",
        name: "lead-a",
        state: "live",
        status: "idle",
        labels: { "team.lead": "1", "team.agent": "orchestrator", "team.project": "proj-a" },
      },
      {
        address: "dev-box-01/t-lead-b",
        name: "lead-b",
        state: "live",
        status: "idle",
        labels: { "team.lead": "1", "team.agent": "orchestrator", "team.project": "proj-b" },
      },
      {
        address: "t-worker-a",
        name: "worker-a",
        state: "live",
        status: "blocked",
        report: { state: "blocked", kind: "permission", msg: "Allow edit?" },
        labels: {
          "team.run": "r-worker-a",
          "team.agent": "coder",
          "team.bead": "b-1",
          "team.project": "proj-a",
          "team.parent": "t-lead-a",
        },
      },
    ];
    env.focused = { agent: "t-worker-a", terminal: "t-worker-a" };

    await Promise.resolve();

    // Existing command via nextCommand: board, drawer-agent, agents-raw, agents-teams, load-team, new-task
    pushCommand("board");
    await env.createCx().sleep(0);
    assert.equal(env.sharedMap.get("team.view"), "board");
    assert.deepEqual(env.runCalls.at(-1), {
      cmd: "layout.select",
      args: { stack: "team-stage", child: "panel-stage" },
      at: env.runCalls.at(-1).at,
    });

    pushCommand("drawer-agent");
    await env.createCx().sleep(0);
    assert.equal(env.sharedMap.get("team.view"), "room");
    assert.equal(env.sharedMap.get("team.drawerTab"), "agent");
    assert.ok(env.runCalls.some((c) => c.cmd === "layout.show" && c.args.id === "room-drawer"));

    pushCommand("agents-raw");
    await env.createCx().sleep(0);
    assert.equal(env.sharedMap.get("team.view"), "agents");
    assert.equal(env.sharedMap.get("team.studioTab"), "agents");
    assert.equal(env.sharedMap.get("team.agentEditorMode"), "raw");

    pushCommand("agents-teams");
    await env.createCx().sleep(0);
    assert.equal(env.sharedMap.get("team.studioTab"), "teams");

    // spawn command honors machine filter
    env.sharedMap.set("team.machineFilter", "dev-box-01");
    pushCommand("spawn");
    await env.createCx().sleep(0);
    const spawnOv = env.openOverlayCalls.at(-1);
    assert.equal(spawnOv.props.overlayKind, "spawn-agent");
    assert.equal(spawnOv.props.machine, "dev-box-01");
    env.sharedMap.set("team.machineFilter", "all");

    // focus-lead from focused worker jumps to its parent Lead (t-lead-a)
    env.runCalls.length = 0;
    pushCommand("focus-lead");
    await env.createCx().sleep(0);
    assert.equal(env.sharedMap.get("team.view"), "room");
    assert.equal(env.sharedMap.get("team.selectedTerminal"), "t-lead-a");
    assert.equal(env.runCalls[0].cmd, "layout.select");
    assert.equal(env.runCalls[1].cmd, "agent.focus");
    assert.equal(env.runCalls[1].args.terminal, "t-lead-a");

    // focus-lead while already in Room on t-lead-a cycles to remote Lead dev-box-01/t-lead-b
    env.focused = { agent: "t-lead-a", terminal: "t-lead-a" };
    env.runCalls.length = 0;
    pushCommand("focus-lead");
    await env.createCx().sleep(0);
    assert.equal(env.sharedMap.get("team.selectedTerminal"), "dev-box-01/t-lead-b");
    assert.equal(env.runCalls[1].args.terminal, "dev-box-01/t-lead-b");

    // next-attention focuses live blocked terminal t-worker-a first
    env.focused = { agent: "t-lead-a", terminal: "t-lead-a" };
    env.runCalls.length = 0;
    pushCommand("next-attention");
    await env.createCx().sleep(0);
    assert.equal(env.sharedMap.get("team.view"), "room");
    assert.equal(env.sharedMap.get("team.selectedTerminal"), "t-worker-a");
    assert.equal(env.runCalls[1].args.terminal, "t-worker-a");

    // next-attention when already focused on sole blocked terminal and Inbox has remaining items -> switches to inbox
    env.focused = { agent: "t-worker-a", terminal: "t-worker-a" };
    env.runCalls.length = 0;
    pushCommand("next-attention");
    await env.createCx().sleep(0);
    assert.equal(env.sharedMap.get("team.view"), "inbox");
    assert.deepEqual(env.runCalls.at(-1).args, { stack: "team-stage", child: "panel-stage" });

    // shepherd command: spawns `shepherd ensure --json` when absent, then reuses when live
    let cliCalls = [];
    let shepDone = null;
    const shepPromise = new Promise((resolve) => {
      shepDone = resolve;
    });
    modView.client.runTeamCli = async (args) => {
      cliCalls.push(args);
      queueMicrotask(shepDone);
      return { ok: true, data: { terminal_addr: "t-shep" } };
    };
    pushCommand("shepherd");
    await shepPromise;
    await env.createCx().sleep(0);
    assert.deepEqual(cliCalls, [["shepherd", "ensure", "--json"]]);
    assert.equal(env.sharedMap.get("team.selectedTerminal"), "t-shep");

    cliCalls = [];
    env.terminals.push({
      address: "t-shep",
      name: "shepherd",
      state: "live",
      status: "idle",
      labels: { "team.shepherd": "1", "team.persistent": "1" },
    });
    env.runCalls.length = 0;
    pushCommand("shepherd");
    await env.createCx().sleep(0);
    assert.equal(cliCalls.length, 0, "live shepherd must be reused without spawning CLI");
    assert.equal(env.sharedMap.get("team.selectedTerminal"), "t-shep");
    assert.equal(env.runCalls[1].args.terminal, "t-shep");

    // Empty attention and no Lead notify cleanly without switching view
    env.agents = [];
    env.terminals = [];
    env.focused = {};
    modView.client.state = makeBaseState({ identityContext: idCtx, identityStatus: "ready" });
    env.notifyCalls.length = 0;
    env.runCalls.length = 0;
    lifecycleMod.handleSidebarCommand("focus-lead", modView, env.createCx());
    lifecycleMod.handleSidebarCommand("next-attention", modView, env.createCx());
    assert.equal(env.runCalls.length, 0);
    assert.equal(env.notifyCalls.length, 2);
    assert.match(env.notifyCalls[0].body, /No live Lead/i);
    assert.match(env.notifyCalls[1].body, /No agents or Inbox items/i);

    // checking() mode must be a strict no-op
    env.checking = true;
    env.runCalls.length = 0;
    env.openOverlayCalls.length = 0;
    lifecycleMod.handleSidebarCommand("board", modView, env.createCx());
    lifecycleMod.handleSidebarCommand("spawn", modView, env.createCx());
    assert.equal(env.runCalls.length, 0);
    assert.equal(env.openOverlayCalls.length, 0);
  } finally {
    stopCommands();
    await env.flushSpawns({ allowRejections: true });
    modView.client.state = prevState;
    modView.client.refreshAll = prevRefreshAll;
    modView.client.runTeamCli = prevRunTeamCli;
  }
});
