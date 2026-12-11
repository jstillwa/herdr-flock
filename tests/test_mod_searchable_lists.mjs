import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  makeBaseState,
  createView,
  renderWithGuard,
  findById,
  collectText,
  collectIdsByPrefix,
  dropdownMod,
  pathPickerMod,
  sidebarMod,
  boardMod,
  overviewMod,
  memoryMod,
  studioMod,
  automationsMod,
  roomMod,
  panelsMod,
  shellOverlayMod,
} from "./_mod_test_helpers.mjs";

const modelPickerMod = await import("../herdr/mods/team/views/model_picker.js");

function makeProfiles(count = 12) {
  const folders = ["Engineering", "QA", "Ops"];
  const list = [];
  for (let i = 1; i <= count; i++) {
    const folder = i === count ? "" : folders[(i - 1) % folders.length];
    const slug = `agent-${String(i).padStart(2, "0")}`;
    list.push({
      slug,
      display_name: `Agent ${String(i).padStart(2, "0")}`,
      folder,
      harness: i % 2 === 0 ? "codex" : "claude",
      model: i % 2 === 0 ? "gpt-5.3-codex" : "sonnet",
      role: folder === "QA" ? "Reviewer" : "Implementer",
      description: `Profile for ${slug}`,
    });
  }
  return list;
}

function makeProjects(count = 12) {
  return Array.from({ length: count }, (_, i) => `proj-${String(i + 1).padStart(2, "0")}`);
}

function makeMachines(count = 10) {
  return Array.from({ length: count }, (_, i) => ({
    name: `node-${String(i + 1).padStart(2, "0")}`,
    layout: "ready",
  }));
}

test("1. renderDropdown enforces >8 search threshold, auto-focus on open, label+group filtering, grouping, Enter/Esc, and No matches", () => {
  const env = resetHerdrTestEnv({ validateElementMethods: "auto" });
  const shortSearch = dropdownMod.createDropdownSearchState({ placeholder: "Filter short..." });
  let shortOpen = false;
  let picked = "";

  const shortItems = Array.from({ length: 8 }, (_, i) => ({
    value: `short-${i + 1}`,
    label: `Short ${i + 1}`,
    onSelect: () => {
      picked = `short-${i + 1}`;
    },
  }));

  const renderShort = () =>
    renderWithGuard(env, () =>
      dropdownMod.renderDropdown(env.theme, {
        id: "dd-short",
        open: shortOpen,
        onOpenChange: (next) => {
          shortOpen = Boolean(next);
        },
        triggerLabel: picked || "Pick",
        searchState: shortSearch,
        items: shortItems,
      }),
    );

  // Short list (<= 8 items) opens without rendering search box or auto-focusing search input
  findById(renderShort(), "dd-short")._handlers.click({}, env.createCx());
  assert.equal(shortOpen, true);
  assert.equal(shortSearch.input.is_focused(), false);
  const shortOpenTree = renderShort();
  assert.equal(findById(shortOpenTree, "dd-short-search-wrap"), null);
  assert.ok(findById(shortOpenTree, "dd-short-item-short-8"));

  // Long folder-grouped list (> 8 items) renders search box, auto-focuses on open, preserves grouping, and handles Enter/Esc
  const profiles = makeProfiles(10);
  const longSearch = dropdownMod.createDropdownSearchState({ placeholder: "Search agents..." });
  let longOpen = false;
  let selectedAgent = "";
  const renderLong = () =>
    renderWithGuard(env, () =>
      dropdownMod.renderDropdown(env.theme, {
        id: "dd-long",
        open: longOpen,
        onOpenChange: (next) => {
          longOpen = Boolean(next);
        },
        triggerLabel: selectedAgent || "Select agent",
        searchState: longSearch,
        sections: dropdownMod.buildAgentDropdownSections(profiles, {
          selectedValue: selectedAgent,
          onSelect: (slug) => {
            selectedAgent = slug;
          },
        }),
      }),
    );

  findById(renderLong(), "dd-long")._handlers.click({}, env.createCx());
  assert.equal(longOpen, true);
  assert.equal(longSearch.input.is_focused(), true, "search input must auto-focus on open");

  let longOpenTree = renderLong();
  assert.ok(findById(longOpenTree, "dd-long-search-wrap"), "search box required for >8 items");
  const allMenuText = collectText(findById(longOpenTree, "dd-long-menu")).join(" ");
  assert.ok(allMenuText.includes("Engineering") && allMenuText.includes("QA") && allMenuText.includes("Ungrouped"));

  // Case-insensitive substring filter by folder/group keeps folder heading preserved
  longSearch.input.set_value("QA");
  longSearch.input._emit("change", {}, env.createCx());
  longOpenTree = renderLong();
  const filteredText = collectText(findById(longOpenTree, "dd-long-menu")).join(" ");
  assert.ok(filteredText.includes("QA"), "folder group heading must stay visible when matching");
  assert.ok(findById(longOpenTree, "dd-long-item-agent-02"));
  assert.equal(findById(longOpenTree, "dd-long-item-agent-01"), null);

  // Zero matches shows 'No matches' while keeping search box visible
  longSearch.input.set_value("zzz-no-hit");
  longSearch.input._emit("change", {}, env.createCx());
  longOpenTree = renderLong();
  assert.ok(findById(longOpenTree, "dd-long-search-wrap"));
  assert.equal(collectText(findById(longOpenTree, "dd-long-empty")).join(""), "No matches");

  // First Escape clears non-empty query, keeps menu open & focused, and stops propagation
  const escCx1 = env.createCx();
  findById(longOpenTree, "dd-long-menu")._handlers.key_down({ key: "Escape" }, escCx1);
  assert.equal(escCx1.stopped, true);
  assert.equal(longOpen, true, "Esc with active query must clear query without closing");
  assert.equal(longSearch.value, "");
  assert.equal(longSearch.input.value(), "");
  assert.equal(longSearch.input.is_focused(), true);

  // Type query and press Enter (via submit on InputState) -> picks first matching item and closes menu
  longSearch.input.set_value("agent-05");
  longSearch.input._emit("change", {}, env.createCx());
  longOpenTree = renderLong();
  assert.ok(findById(longOpenTree, "dd-long-item-agent-05"));
  longSearch.input._emit("submit", {}, env.createCx());
  assert.equal(selectedAgent, "agent-05");
  assert.equal(longOpen, false);
  assert.equal(longSearch.value, "");

  // Reopen, filter via menu key_down Enter -> picks first match
  findById(renderLong(), "dd-long")._handlers.click({}, env.createCx());
  longSearch.input.set_value("ops");
  longSearch.input._emit("change", {}, env.createCx());
  longOpenTree = renderLong();
  const enterCx = env.createCx();
  findById(longOpenTree, "dd-long-menu")._handlers.key_down({ key: "Enter" }, enterCx);
  assert.equal(enterCx.stopped, true);
  assert.equal(selectedAgent, "agent-03");
  assert.equal(longOpen, false);

  // Reopen with empty query -> Escape closes menu
  findById(renderLong(), "dd-long")._handlers.click({}, env.createCx());
  longOpenTree = renderLong();
  const escCx2 = env.createCx();
  findById(longOpenTree, "dd-long-menu")._handlers.key_down({ key: "Escape" }, escCx2);
  assert.equal(escCx2.stopped, true);
  assert.equal(longOpen, false);
});

test("2. renderModelDropdown auto-focuses search, filters by label+group, picks first match on Enter, clears/closes on Esc, and shows No matches", async () => {
  const env = resetHerdrTestEnv({ validateElementMethods: "auto" });
  const pickerState = modelPickerMod.createModelPickerState("mdl");
  let chosen = "claude-opus-4-6";
  const fakeView = {
    client: {
      listHarnessModels: async (harness) => ({
        ok: true,
        error: "",
        data: {
          harness,
          machine: "local",
          models: [
            { id: "claude-opus-4-6", label: "Claude Opus", group: "anthropic", thinking: true },
            { id: "gpt-5.3-codex", label: "GPT Codex", group: "openai", thinking: true },
            { id: "gemini-3-pro", label: "Gemini Pro", group: "google", thinking: false },
          ],
          thinking_levels: ["", "low", "high"],
        },
      }),
    },
  };

  const renderOnce = () =>
    renderWithGuard(env, () =>
      modelPickerMod.renderModelDropdown(env.theme, {
        id: "mdl-dd",
        value: chosen,
        harness: "pi",
        machine: "local",
        pickerState,
        inputEl: null,
        view: fakeView,
        onSelect: (v) => {
          chosen = v;
        },
      }),
    );

  findById(renderOnce(), "mdl-dd")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(pickerState.modelMenuOpen, true);
  assert.equal(pickerState.searchInput.is_focused(), true);

  // Filter by group ('google') -> shows No matches on bad query -> Esc clears -> Enter picks first match
  pickerState.searchInput.set_value("nomatch-xyz");
  pickerState.searchInput._emit("change", {}, env.createCx());
  let openTree = renderOnce();
  assert.equal(collectText(findById(openTree, "mdl-dd-empty")).join(""), "No matches");

  findById(openTree, "mdl-dd-menu")._handlers.key_down({ key: "Escape" }, env.createCx());
  assert.equal(pickerState.modelMenuOpen, true);
  assert.equal(pickerState.searchVal, "");

  pickerState.searchInput.set_value("openai");
  pickerState.searchInput._emit("change", {}, env.createCx());
  openTree = renderOnce();
  pickerState.searchInput._emit("submit", {}, env.createCx());
  assert.equal(chosen, "gpt-5.3-codex");
  assert.equal(pickerState.modelMenuOpen, false);

  // Second open + Esc when empty closes
  findById(renderOnce(), "mdl-dd")._handlers.click({}, env.createCx());
  openTree = renderOnce();
  findById(openTree, "mdl-dd-menu")._handlers.key_down({ key: "Escape" }, env.createCx());
  assert.equal(pickerState.modelMenuOpen, false);
});

test("3. path_picker remote folder/file browser hides search on <=8 entries and enables searchable filter + Enter/Esc on >8 entries", async () => {
  const shortEntries = Array.from({ length: 5 }, (_, i) => `D\tdir-${i + 1}`).join("\0");
  const longEntries = Array.from({ length: 12 }, (_, i) => `D\trepo-${String(i + 1).padStart(2, "0")}`).join("\0");
  let mode = "short";
  const env = resetHerdrTestEnv({
    validateElementMethods: "auto",
    execImpl: async (_cmd, args) => {
      const target = args?.[3] || "";
      if (target.endsWith("repo-09")) {
        return { code: 0, stdout: "CWD\t/home/dev/repo-09\0PARENT\t/home/dev\0D\tsrc\0", stderr: "" };
      }
      const body = mode === "short" ? shortEntries : longEntries;
      return { code: 0, stdout: `CWD\t/home/dev\0PARENT\t/home\0${body}\0`, stderr: "" };
    },
  });

  const browseState = pathPickerMod.createPathBrowseState();
  const fakeInput = { __isElement: true, tag: "fakeInput", _id: "repo-in", _children: [], _handlers: {}, _calls: [] };
  let pickedPath = "";
  const renderBrowse = () =>
    renderWithGuard(env, () =>
      pathPickerMod.renderPathInput(env.theme, {
        id: "rp-test",
        inputEl: fakeInput,
        browseState,
        machine: "dev-box",
        initialPath: "/home/dev",
        mode: "folder",
        onSelect: (p) => {
          pickedPath = p;
        },
      }),
    );

  // <= 8 entries: no search bar
  findById(renderBrowse(), "rp-test-browse")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  let tree = renderBrowse();
  assert.equal(findById(tree, "rp-test-browse-search-wrap"), null);

  // Close and switch to > 8 entries
  findById(tree, "rp-test-browse-close")._handlers.click({}, env.createCx());
  mode = "long";
  findById(renderBrowse(), "rp-test-browse")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(browseState.searchState.input.is_focused(), true);

  tree = renderBrowse();
  assert.ok(findById(tree, "rp-test-browse-search-wrap"));

  // Filter to zero -> 'No matches' -> Esc clears -> filter 'repo-09' -> Enter navigates into repo-09
  browseState.searchState.input.set_value("missing-folder");
  browseState.searchState.input._emit("change", {}, env.createCx());
  tree = renderBrowse();
  assert.equal(collectText(findById(tree, "rp-test-browse-empty")).join(""), "No matches");

  findById(tree, "rp-test-browse-menu")._handlers.key_down({ key: "Escape" }, env.createCx());
  assert.equal(browseState.openId, "rp-test");
  assert.equal(browseState.searchState.value, "");

  // Parent path segments ('dev' in '/home/dev') must not match entry names unless in entry name/kind
  browseState.searchState.input.set_value("dev");
  browseState.searchState.input._emit("change", {}, env.createCx());
  tree = renderBrowse();
  assert.equal(collectText(findById(tree, "rp-test-browse-empty")).join(""), "No matches");

  // Filter with whitespace + uppercase -> Enter navigates into repo-09
  browseState.searchState.input.set_value("  REPO-09  ");
  browseState.searchState.input._emit("change", {}, env.createCx());
  tree = renderBrowse();
  browseState.searchState.input._emit("submit", {}, env.createCx());
  await env.flushSpawns();
  assert.equal(browseState.cwd, "/home/dev/repo-09");
  assert.equal(browseState.searchState.value, "");

  // Select folder button sets pickedPath and closes
  tree = renderBrowse();
  findById(tree, "rp-test-browse-select")._handlers.click({}, env.createCx());
  assert.equal(pickedPath, "/home/dev/repo-09");
  assert.equal(browseState.openId, "");

  // Reopen, Esc when empty closes popup; Browse toggle while open clears search
  findById(renderBrowse(), "rp-test-browse")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  tree = renderBrowse();
  findById(tree, "rp-test-browse-menu")._handlers.key_down({ key: "Escape" }, env.createCx());
  assert.equal(browseState.openId, "");

  findById(renderBrowse(), "rp-test-browse")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  browseState.searchState.input.set_value("repo-03");
  browseState.searchState.input._emit("change", {}, env.createCx());
  findById(renderBrowse(), "rp-test-browse")._handlers.click({}, env.createCx());
  assert.equal(browseState.openId, "");
  assert.equal(browseState.searchState.value, "");

  // File mode: filtering and clicking a file selects it and clears search
  let pickedFile = "";
  const fileEntries = Array.from({ length: 10 }, (_, i) => `F\tconfig-${String(i + 1).padStart(2, "0")}.toml`).join("\0");
  env.execImpl = async () => ({ code: 0, stdout: `CWD\t/home/dev\0PARENT\t/home\0${fileEntries}\0`, stderr: "" });
  const renderFileBrowse = () =>
    renderWithGuard(env, () =>
      pathPickerMod.renderPathInput(env.theme, {
        id: "rp-file-test",
        inputEl: fakeInput,
        browseState,
        machine: "dev-box",
        initialPath: "/home/dev",
        mode: "file",
        onSelect: (p) => {
          pickedFile = p;
        },
      }),
    );
  findById(renderFileBrowse(), "rp-file-test-browse")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  browseState.searchState.input.set_value("config-07");
  browseState.searchState.input._emit("change", {}, env.createCx());
  const fileTree = renderFileBrowse();
  findById(fileTree, "rp-file-test-browse-entry-0")._handlers.click({}, env.createCx());
  assert.equal(pickedFile, "/home/dev/config-07.toml");
  assert.equal(browseState.openId, "");
  assert.equal(browseState.searchState.value, "");
});

test("4. Overlays (Spawn, Add Agent, Load Team, Bead Project/Menu) align search threshold, folder grouping, machine/bead pickers, and Enter/Esc", () => {
  // 4a. Short lists hide search in Spawn, Add Agent, Load Team
  {
    const env = resetHerdrTestEnv({ validateElementMethods: "auto" });
    const shortProfiles = makeProfiles(4);
    const shortTeams = Array.from({ length: 4 }, (_, i) => ({ slug: `team-${i + 1}`, name: `Team ${i + 1}`, launch_mode: "lead" }));
    const shortBeads = Array.from({ length: 4 }, (_, i) => ({ id: `bd-${i + 1}`, title: `Task ${i + 1}`, status: "open", priority: 1, labels: [] }));
    const shortState = makeBaseState({ agentProfiles: shortProfiles, teams: shortTeams, beads: shortBeads });

    env.props = { role: "overlay", overlay: "ov-sp-short", overlayKind: "spawn-agent" };
    const spView = createView("overlay", env.props, shortState);
    const spTree = renderWithGuard(env, () => panelsMod.renderOverlay(spView, env.createCx(), env.theme, shortState));
    assert.equal(findById(spTree, "ov-spawn-agent-search"), null);
    assert.equal(findById(spTree, "ov-spawn-bead-search-wrap"), null);
    assert.ok(findById(spTree, "ov-spawn-machine-local"));

    env.props = { role: "overlay", overlay: "ov-lt-short", overlayKind: "load-team" };
    const ltView = createView("overlay", env.props, shortState);
    const ltTree = renderWithGuard(env, () => panelsMod.renderOverlay(ltView, env.createCx(), env.theme, shortState));
    assert.equal(findById(ltTree, "ov-team-search"), null);
    assert.equal(findById(ltTree, "ov-team-bead-search-wrap"), null);
  }

  // 4b. Long lists enable search in Spawn (profiles, >8 machines, >8 beads) and Add Agent (folder-grouped)
  {
    const env = resetHerdrTestEnv({ validateElementMethods: "auto", machines: makeMachines(10) });
    const longProfiles = makeProfiles(12);
    const longBeads = Array.from({ length: 18 }, (_, i) => ({
      id: `bd-${String(i + 1).padStart(2, "0")}`,
      title: i === 16 ? "Needle target bead" : `Task ${i + 1}`,
      status: "open",
      priority: 1,
      labels: [],
    }));
    const longState = makeBaseState({ agentProfiles: longProfiles, beads: longBeads });

    env.props = { role: "overlay", overlay: "ov-sp-long", overlayKind: "spawn-agent" };
    const spView = createView("overlay", env.props, longState);
    let spTree = renderWithGuard(env, () => panelsMod.renderOverlay(spView, env.createCx(), env.theme, longState));
    assert.ok(findById(spTree, "ov-spawn-agent-search"));
    assert.ok(findById(spTree, "ov-spawn-machine-dropdown"), ">8 machines should render searchable dropdown");
    assert.ok(findById(spTree, "ov-spawn-bead-search-wrap"), ">8 beads should render bead search");

    // Machine dropdown filters & picks on Enter
    findById(spTree, "ov-spawn-machine-dropdown")._handlers.click({}, env.createCx());
    assert.equal(spView.overlayState.machineSearch.input.is_focused(), true);
    spView.overlayState.machineSearch.input.set_value("node-09");
    spView.overlayState.machineSearch.input._emit("change", {}, env.createCx());
    spTree = renderWithGuard(env, () => panelsMod.renderOverlay(spView, env.createCx(), env.theme, longState));
    spView.overlayState.machineSearch.input._emit("submit", {}, env.createCx());
    assert.equal(spView.overlayState.machine, "node-09");

    // Bead search finds bead beyond limit=15 and selects on Enter
    spView.overlayState.beadSearch.input.set_value("Needle");
    spView.overlayState.beadSearch.input._emit("change", {}, env.createCx());
    spTree = renderWithGuard(env, () => panelsMod.renderOverlay(spView, env.createCx(), env.theme, longState));
    assert.ok(findById(spTree, "ov-spawn-bead-bd-17"));
    spView.overlayState.beadSearch.input._emit("submit", {}, env.createCx());
    assert.equal(spView.overlayState.bead, "bd-17");

    // Profile filter keeps folder grouping and Enter picks first match
    spView.overlayState.agentFilterInput.set_value("QA");
    spView.overlayState.agentFilterInput._emit("change", {}, env.createCx());
    spTree = renderWithGuard(env, () => panelsMod.renderOverlay(spView, env.createCx(), env.theme, longState));
    assert.ok(findById(spTree, "ov-spawn-folder-hdr-0"));
    assert.ok(collectText(findById(spTree, "ov-spawn-folder-hdr-0")).join("").includes("QA"));
    spView.overlayState.agentFilterInput._emit("submit", {}, env.createCx());
    assert.equal(spView.overlayState.agent, "agent-02");

    // Add Agent overlay shows search and folder headers for >8 profiles
    env.props = {
      role: "overlay",
      overlay: "ov-at-long",
      overlayKind: "add-team-agent",
      leadTarget: { address: "local/t1", machine: "local", repo: "/repo" },
    };
    const atView = createView("overlay", env.props, longState);
    let atTree = renderWithGuard(env, () => panelsMod.renderOverlay(atView, env.createCx(), env.theme, longState));
    assert.ok(findById(atTree, "ov-add-team-agent-search"));
    atView.overlayState.agentFilterInput.set_value("Ops");
    atView.overlayState.agentFilterInput._emit("change", {}, env.createCx());
    atTree = renderWithGuard(env, () => panelsMod.renderOverlay(atView, env.createCx(), env.theme, longState));
    assert.ok(collectText(findById(atTree, "ov-add-team-folder-hdr-0")).join("").includes("Ops"));
    atView.overlayState.agentFilterInput._emit("submit", {}, env.createCx());
    assert.equal(atView.overlayState.agent, "agent-03");
  }

  // 4c. Bead Menu project submenu auto-focuses search, clears on Esc, and returns on second Esc
  {
    const env = resetHerdrTestEnv({ validateElementMethods: "auto" });
    const projects = makeProjects(10);
    const beads = projects.map((p, i) => ({
      id: `bm-${i + 1}`,
      title: `Task ${i + 1}`,
      status: "open",
      priority: 1,
      labels: [`project:${p}`],
    }));
    env.props = {
      role: "overlay",
      overlay: "ov-bm-s",
      overlayKind: "bead-menu",
      bead: beads[0],
      liveTermAddr: "",
      column: "Ready",
    };
    const state = makeBaseState({ beads });
    const menuView = createView("overlay", env.props, state);
    let tree = renderWithGuard(env, () => panelsMod.renderOverlay(menuView, env.createCx(), env.theme, state));
    findById(tree, "ov-bead-menu-move-project")._handlers.click({}, env.createCx());
    assert.equal(menuView.overlayState.projectSearchInput.is_focused(), true);

    menuView.overlayState.projectSearchInput.set_value("NOMATCH!");
    menuView.overlayState.projectSearchInput._emit("change", {}, env.createCx());
    tree = renderWithGuard(env, () => panelsMod.renderOverlay(menuView, env.createCx(), env.theme, state));
    assert.equal(collectText(findById(tree, "ov-bead-menu-project-empty")).join(""), "No matches");

    findById(tree, "ov-bead-menu-project-submenu")._handlers.key_down({ key: "Escape" }, env.createCx());
    assert.equal(menuView.overlayState.submenu, "project");
    assert.equal(menuView.overlayState.projectSearchText, "");

    tree = renderWithGuard(env, () => panelsMod.renderOverlay(menuView, env.createCx(), env.theme, state));
    findById(tree, "ov-bead-menu-project-submenu")._handlers.key_down({ key: "Escape" }, env.createCx());
    assert.equal(menuView.overlayState.submenu, "");
  }
});

test("5. Board, Sidebar, Overview, Memory, Agents Studio, Room Drawer, and Automations enable search >8 and hide search <=8", () => {
  const longProfiles = makeProfiles(12);
  const longProjects = makeProjects(10);
  const longBeads = longProjects.map((proj, i) => ({
    id: `bd-${i + 1}`,
    title: `Bead ${i + 1}`,
    status: "open",
    priority: 1,
    assignee: `agent-${String(i + 1).padStart(2, "0")}`,
    labels: [`project:${proj}`],
  }));

  // Long state (>8 entries across profiles, projects, assignees, machines)
  {
    const env = resetHerdrTestEnv({ validateElementMethods: "auto", machines: makeMachines(10) });
    const longState = makeBaseState({
      agentProfiles: longProfiles,
      beads: longBeads,
      teams: [{ slug: "t1", name: "Team 1", launch_mode: "lead", lead: "agent-01", members: [] }],
    });

    const panelView = createView("panel", {}, longState);
    const sbView = createView("sidebar", {}, longState);

    // Sidebar: project dropdown & machine dropdown have search
    findById(renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, longState)), "team-project-dropdown")._handlers.click({}, env.createCx());
    assert.equal(sbView.sidebarProjectSearch.input.is_focused(), true);
    let sbTree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, longState));
    assert.ok(findById(sbTree, "team-project-dropdown-search-wrap"));
    assert.ok(findById(sbTree, "team-machine-dropdown"));
    sbView.sidebarProjectSearch.input.set_value("proj-09");
    sbView.sidebarProjectSearch.input._emit("change", {}, env.createCx());
    sbTree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, longState));
    sbView.sidebarProjectSearch.input._emit("submit", {}, env.createCx());
    assert.equal(env.sharedMap.get("team.project"), "proj-09");
    env.sharedMap.set("team.project", "all");

    // Board: assignee & project dropdowns have search
    let bdTree = renderWithGuard(env, () => boardMod.renderBoard(panelView, env.createCx(), env.theme, longState));
    findById(bdTree, "board-filter-assignee-dropdown")._handlers.click({}, env.createCx());
    assert.equal(panelView.board.assigneeSearch.input.is_focused(), true);
    bdTree = renderWithGuard(env, () => boardMod.renderBoard(panelView, env.createCx(), env.theme, longState));
    assert.ok(findById(bdTree, "board-filter-assignee-dropdown-search-wrap"));
    panelView.board.assigneeSearch.input.set_value("agent-08");
    panelView.board.assigneeSearch.input._emit("change", {}, env.createCx());
    bdTree = renderWithGuard(env, () => boardMod.renderBoard(panelView, env.createCx(), env.theme, longState));
    panelView.board.assigneeSearch.input._emit("submit", {}, env.createCx());
    assert.equal(panelView.board.filter, "assignee:agent-08");

    findById(bdTree, "board-project-dropdown")._handlers.click({}, env.createCx());
    bdTree = renderWithGuard(env, () => boardMod.renderBoard(panelView, env.createCx(), env.theme, longState));
    assert.ok(findById(bdTree, "board-project-dropdown-search-wrap"));

    // Overview: project & machine dropdowns have search
    let ovTree = renderWithGuard(env, () => overviewMod.renderOverview(panelView, env.createCx(), env.theme, longState));
    assert.ok(findById(ovTree, "ov-machine-dropdown"));
    findById(ovTree, "ov-summary-project-dropdown")._handlers.click({}, env.createCx());
    ovTree = renderWithGuard(env, () => overviewMod.renderOverview(panelView, env.createCx(), env.theme, longState));
    assert.ok(findById(ovTree, "ov-summary-project-dropdown-search-wrap"));

    // Memory: owner & project dropdowns have search
    let memTree = renderWithGuard(env, () => memoryMod.renderMemory(panelView, env.createCx(), env.theme, longState));
    findById(memTree, "mem-owner-dropdown")._handlers.click({}, env.createCx());
    memTree = renderWithGuard(env, () => memoryMod.renderMemory(panelView, env.createCx(), env.theme, longState));
    assert.ok(findById(memTree, "mem-owner-dropdown-search-wrap"));
    findById(memTree, "mem-project-dropdown")._handlers.click({}, env.createCx());
    memTree = renderWithGuard(env, () => memoryMod.renderMemory(panelView, env.createCx(), env.theme, longState));
    assert.ok(findById(memTree, "mem-project-dropdown-search-wrap"));

    // Agents Studio: team Lead dropdown & Add Member dropdown have search + folder grouping
    env.sharedMap.set("team.studioTab", "teams");
    panelView.studio.teamIsNew = true;
    let stTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, longState));
    findById(stTree, "studio-team-lead-dropdown")._handlers.click({}, env.createCx());
    assert.equal(panelView.studio.teamLeadSearch.input.is_focused(), true);
    stTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, longState));
    assert.ok(findById(stTree, "studio-team-lead-dropdown-search-wrap"));
    panelView.studio.teamLeadSearch.input.set_value("QA");
    panelView.studio.teamLeadSearch.input._emit("change", {}, env.createCx());
    stTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, longState));
    assert.ok(collectText(findById(stTree, "studio-team-lead-dropdown-menu")).join(" ").includes("QA"));
    panelView.studio.teamLeadSearch.input._emit("submit", {}, env.createCx());
    assert.equal(panelView.studio.teamLead, "agent-02");

    // Agents Studio left profile list: >8 profiles renders studio-agent-search-box
    env.sharedMap.set("team.studioTab", "agents");
    stTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, longState));
    assert.ok(findById(stTree, "studio-agent-search-box"));

    // Room Drawer link dropdown
    env.sharedMap.set("team.drawerTab", "agent");
    const drawerView = createView("room-drawer", {}, longState);
    env.terminals = [{ address: "local/t1", state: "live", status: "idle", name: "pi", labels: {} }];
    env.focused = { terminal: "local/t1" };
    let drTree = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, longState));
    findById(drTree, "room-drawer-link-dropdown")._handlers.click({}, env.createCx());
    drTree = renderWithGuard(env, () => roomMod.renderRoomDrawer(drawerView, env.createCx(), env.theme, longState));
    assert.ok(findById(drTree, "room-drawer-link-dropdown-search-wrap"));

    // Automations agent dropdown
    panelView.auto.selectedKind = "schedule";
    panelView.auto.isNew = true;
    panelView.auto.target.mode = "temp";
    let auTree = renderWithGuard(env, () => automationsMod.renderAutomations(panelView, env.createCx(), env.theme, longState));
    findById(auTree, "auto-sched-agent-dropdown")._handlers.click({}, env.createCx());
    auTree = renderWithGuard(env, () => automationsMod.renderAutomations(panelView, env.createCx(), env.theme, longState));
    assert.ok(findById(auTree, "auto-sched-agent-dropdown-search-wrap"));
    assert.ok(collectIdsByPrefix(auTree, "auto-sched-agent-dropdown-item-").length >= 12);
  }

  // Short state (<=8 entries) hides search boxes across Board, Sidebar, Agents Studio, and Room Drawer
  {
    const env = resetHerdrTestEnv({ validateElementMethods: "auto" });
    const shortProfiles = makeProfiles(3);
    const shortBeads = [
      { id: "bd-1", title: "One", status: "open", priority: 1, assignee: "agent-01", labels: ["project:alpha"] },
      { id: "bd-2", title: "Two", status: "open", priority: 1, assignee: "agent-02", labels: ["project:beta"] },
    ];
    const shortState = makeBaseState({ agentProfiles: shortProfiles, beads: shortBeads });
    const panelView = createView("panel", {}, shortState);
    const sbView = createView("sidebar", {}, shortState);

    findById(renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, shortState)), "team-project-dropdown")._handlers.click({}, env.createCx());
    const sbTree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, shortState));
    assert.equal(findById(sbTree, "team-project-dropdown-search-wrap"), null);
    assert.equal(findById(sbTree, "team-machine-dropdown"), null);

    let bdTree = renderWithGuard(env, () => boardMod.renderBoard(panelView, env.createCx(), env.theme, shortState));
    findById(bdTree, "board-filter-assignee-dropdown")._handlers.click({}, env.createCx());
    findById(bdTree, "board-project-dropdown")._handlers.click({}, env.createCx());
    bdTree = renderWithGuard(env, () => boardMod.renderBoard(panelView, env.createCx(), env.theme, shortState));
    assert.equal(findById(bdTree, "board-filter-assignee-dropdown-search-wrap"), null);
    assert.equal(findById(bdTree, "board-project-dropdown-search-wrap"), null);

    env.sharedMap.set("team.studioTab", "agents");
    let stTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, shortState));
    assert.equal(findById(stTree, "studio-agent-search-box"), null);
    env.sharedMap.set("team.studioTab", "teams");
    panelView.studio.teamIsNew = true;
    stTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, shortState));
    findById(stTree, "studio-team-lead-dropdown")._handlers.click({}, env.createCx());
    stTree = renderWithGuard(env, () => studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, shortState));
    assert.equal(findById(stTree, "studio-team-lead-dropdown-search-wrap"), null);
  }
});
