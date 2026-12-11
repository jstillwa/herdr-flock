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


test("77. Compact sidebar icon rail, two-line worker cards, and short role pills", () => {
  // 76a. shortRoleLabel strips parentheticals, dash/colon suffixes, and abbreviates long roles
  assert.equal(helpersMod.shortRoleLabel("Planner (Neon) \u2014 plan author"), "Planner");
  assert.equal(helpersMod.shortRoleLabel("Planner (Neon) \u2014 plan author", { compact: true }), "Plan");
  assert.equal(helpersMod.shortRoleLabel("Quality Reviewer"), "QA Rev");
  assert.equal(helpersMod.shortRoleLabel("Security Reviewer", { compact: true }), "Sec Rev");
  assert.equal(helpersMod.shortRoleLabel("Implementer"), "Implementer");
  assert.equal(helpersMod.shortRoleLabel("Implementer", { compact: true }), "Impl");
  assert.equal(helpersMod.shortRoleLabel("Orchestrator - floor lead", { compact: true }), "Lead");
  assert.equal(helpersMod.shortRoleLabel("VeryLongCustomRoleName"), "VeryLongC...");
  assert.equal(helpersMod.shortRoleLabel(""), "");

  // 76b. Sidebar renders nav as a wrapping icon rail with all 10 destinations, badges, Shepherd dot, and tooltips
  const env = resetHerdrTestEnv({
    agents: [
      { address: "local/t-lead", status: "working", space_name: "Lead", app: "claude" },
      { address: "local/t-w1", status: "working", space_name: "Coder", app: "codex" },
      { address: "local/t-w2", status: "done", space_name: "QA", app: "pi" },
    ],
    terminals: [
      {
        address: "local/t-lead",
        name: "lead",
        state: "live",
        status: "working",
        turn: 4,
        labels: { "team.agent": "planner", "team.lead": "1", "team.project": "alpha" },
      },
      {
        address: "local/t-w1",
        name: "coder",
        state: "live",
        status: "working",
        turn: 7,
        labels: { "team.agent": "coder", "team.parent": "local/t-lead", "team.project": "alpha", "team.bead": "b-1", "team.persistent": "1" },
      },
      {
        address: "local/t-w2",
        name: "qa",
        state: "live",
        status: "done",
        turn: 2,
        labels: { "team.agent": "qa", "team.parent": "local/t-lead", "team.project": "alpha" },
      },
    ],
    focused: { agent: "local/t-lead", terminal: "local/t-lead" },
  });

  const state = makeBaseState({
    agentProfiles: [
      { slug: "planner", display_name: "Lead Planner", role: "Planner (Neon) \u2014 plan author", harness: "claude", model: "opus" },
      { slug: "coder", display_name: "Code Implementer", role: "Implementer (GPT) \u2014 writes fixes", harness: "codex", model: "gpt-5.3-codex" },
      { slug: "qa", display_name: "Quality Reviewer", role: "Quality Reviewer", harness: "pi", model: "sonnet" },
    ],
    beads: [
      { id: "b-1", title: "Tighten sidebar density", status: "in_progress", labels: ["project:alpha"] },
    ],
    questions: [
      { id: "q-1", bead_id: "b-1", agent: "coder", question: "Ship?", options: ["Yes", "No"], status: "open" },
    ],
    runs: [
      { id: "r-w1", agent: "coder", bead_id: "b-1", machine: "local", terminal: "local/t-w1", status: "running", is_temp: false },
      { id: "r-w2", agent: "qa", bead_id: "", machine: "local", terminal: "local/t-w2", status: "running", is_temp: true },
    ],
  });

  const sbView = createView("sidebar", {}, state);
  const tree = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );

  const nav = findById(tree, "team-sidebar-nav");
  assert.ok(nav, "missing team-sidebar-nav");
  assert.equal(nav.tag, "h_flex", "icon rail must be an h_flex container");
  assert.ok(nav._calls.some(([m]) => m === "flex_wrap"), "icon rail must wrap cleanly");
  assert.deepEqual(
    nav._children.map((c) => c._id),
    [
      "team-nav-room",
      "team-nav-shells",
      "team-nav-overview",
      "team-nav-board",
      "team-nav-inbox",
      "team-nav-automations",
      "team-nav-memory",
      "team-nav-agents",
      "team-nav-temps",
      "team-nav-timeline",
      "sb-nav-shepherd",
      "team-nav-config",
    ],
  );
  // Icon rail carries counts cleanly and keeps descriptive non-echo tooltips
  assert.ok(collectText(findById(tree, "team-nav-overview")).includes("3"));
  assert.ok(collectText(findById(tree, "team-nav-board")).includes("1"));
  assert.ok(collectText(findById(tree, "team-nav-inbox")).includes("1"));
  assert.ok(collectText(findById(tree, "team-nav-agents")).includes("3"));
  assert.ok(collectText(findById(tree, "team-nav-temps")).includes("2"));
  assert.ok(findById(tree, "sb-nav-shepherd-dot"));
  const navBoardTip = findById(tree, "team-nav-board")._calls.find(([m]) => m === "tooltip")?.[1]?.[0] || "";
  assert.ok(navBoardTip.includes("Board"), `expected descriptive tooltip on team-nav-board, got ${navBoardTip}`);

  // Clicking an icon rail tile switches view
  findById(tree, "team-nav-overview")._handlers.click({}, env.createCx());
  assert.equal(env.sharedMap.get("team.view"), "overview");
  assert.equal(env.runCalls[0].cmd, "layout.select");
  assert.equal(env.runCalls[0].args.child, "panel-stage");

  // 76c. Depth-0 Lead card is strictly 2 lines: Line 1 has name + 'v 2' toggle + status; Line 2 has [machine] [project] [Planner] (no model/harness, no 3rd footer)
  const leadCard = findById(tree, "team-agent-card-local/t-lead");
  assert.equal(leadCard._children.length, 2, "Lead card must be strictly 2 lines");
  const leadTexts = collectText(leadCard);
  assert.ok(leadTexts.includes("Planner"), `expected shortened role 'Planner' on Lead card, got ${JSON.stringify(leadTexts)}`);
  assert.ok(leadTexts.includes("v 2"), `expected 'v 2' toggle on Lead Line 1, got ${JSON.stringify(leadTexts)}`);
  assert.ok(!leadTexts.some((s) => s.includes("plan author")), "Lead role pill must not include verbose dash suffix");
  assert.ok(!leadTexts.some((s) => s.includes("opus") || s.includes("claude")), "Lead card face drops model/harness");
  const leadTip = leadCard._calls.find(([m]) => m === "tooltip")?.[1]?.[0] || "";
  assert.ok(leadTip.includes("Planner (Neon)") && leadTip.includes("opus / claude"), `Lead tooltip keeps full role & model/harness: ${leadTip}`);

  // 76d. Depth-1 bead-bound worker card is strictly 2 lines: Line 1 = name + status; Line 2 = bead ID + short title (hides role/temp pills, kept in tooltip)
  const w1Row = findById(tree, "team-agent-tree-row-local/t-w1");
  assert.ok(w1Row, "expected tree row wrapper for depth-1 worker");
  const w1Card = findById(tree, "team-agent-card-local/t-w1");
  assert.ok(w1Card, "expected worker card");
  assert.equal(w1Card.tag, "v_flex", "worker card must stack Line 1 and Line 2");
  assert.equal(w1Card._children.length, 2, "bead-bound worker card must have strictly 2 lines");
  assert.deepEqual(collectText(w1Card._children[0]), ["Code Implementer", "Working"], "Line 1 holds name and status indicator");
  const w1BeadRow = findById(w1Card, "team-agent-bead-local/t-w1");
  assert.ok(w1BeadRow, "depth-1 bead-bound worker must render visible bead row on Line 2");
  const w1BeadTexts = collectText(w1BeadRow);
  assert.ok(w1BeadTexts.includes("b-1"), `expected bead ID b-1 in worker card, got ${JSON.stringify(w1BeadTexts)}`);
  assert.ok(
    w1BeadTexts.some((s) => s.includes("Tighten sidebar density")),
    `expected bead title in worker card, got ${JSON.stringify(w1BeadTexts)}`,
  );
  const w1Texts = collectText(w1Card);
  assert.ok(!w1Texts.includes("Implementer"), "bead-bound worker card hides redundant role pill");
  assert.ok(!w1Texts.includes("team"), "bead-bound worker card hides redundant team/temp pill");
  assert.ok(!w1Texts.some((s) => s.includes("turn 7")), "worker card omits turn footer text");
  const w1Tip = w1Card._calls.find(([m]) => m === "tooltip")?.[1]?.[0] || "";
  assert.ok(w1Tip.includes("Implementer (GPT)"), `worker tooltip must keep full role, got ${w1Tip}`);
  assert.ok(w1Tip.includes("team"), `worker tooltip must keep team/temp badge info, got ${w1Tip}`);
  assert.ok(w1Tip.includes("b-1"), `worker tooltip must include bead id, got ${w1Tip}`);
  assert.ok(w1Tip.includes("turn 7"), `worker tooltip must include turn, got ${w1Tip}`);

  // Standby worker (no bead): Line 1 = name + status; Line 2 = [shortRole] [temp] + subtle turn N
  const w2Card = findById(tree, "team-agent-card-local/t-w2");
  assert.equal(w2Card.tag, "v_flex");
  assert.equal(w2Card._children.length, 2, "standby worker card stays compact 2-row card");
  assert.deepEqual(collectText(w2Card._children[0]), ["Quality Reviewer", "Done (unread)"], "standby worker Line 1 has name + status");
  const w2Line2Texts = collectText(w2Card._children[1]);
  assert.ok(w2Line2Texts.includes("QA Rev"), `expected short role 'QA Rev', got ${JSON.stringify(w2Line2Texts)}`);
  assert.ok(w2Line2Texts.includes("temp"), `expected 'temp' pill, got ${JSON.stringify(w2Line2Texts)}`);
  assert.ok(w2Line2Texts.includes("turn 2"), `expected subtle 'turn 2' on standby Line 2, got ${JSON.stringify(w2Line2Texts)}`);

  // Multi-select + right-click continue to work on two-line worker cards
  w1Card._handlers.click({ modifiers: { control: true } }, env.createCx());
  assert.deepEqual(env.sharedMap.get("team.selectedAgents"), ["local/t-w1"]);
  const rCx = env.createCx();
  w2Card._handlers["mouse_down:right"]({}, rCx);
  assert.equal(rCx.stopped, true);
  assert.equal(env.openOverlayCalls[0].props.overlayKind, "agent-menu");
});

test("91. Sidebar depth-0 and nested worker cards render distinguishing task names and visible bead ID + short title", () => {
  const leadAddr = "local/t-lead";
  const childA = "local/t-c1";
  const childB = "local/t-c2";
  const childDotted = "local/t-c3";
  const soloA = "local/t-s1";
  const soloB = "local/t-s2";
  const soloDotted = "local/t-s4";
  const customSolo = "local/t-s3";

  const env = resetHerdrTestEnv({
    agents: [
      { address: leadAddr, status: "idle", space_name: "Lead" },
      { address: childA, status: "working", space_name: "Worker" },
      { address: childB, status: "working", space_name: "Worker" },
      { address: childDotted, status: "working", space_name: "Worker" },
      { address: soloA, status: "working", space_name: "Worker" },
      { address: soloB, status: "idle", space_name: "Worker" },
      { address: soloDotted, status: "working", space_name: "Worker" },
      { address: customSolo, status: "idle", space_name: "Worker" },
    ],
    terminals: [
      {
        address: leadAddr,
        name: "planner-lead",
        state: "live",
        status: "idle",
        labels: { "team.agent": "planner", "team.lead": "1", "team.title": "Team Alpha", "team.project": "alpha" },
      },
      {
        address: childA,
        name: "implementer-b-101",
        state: "live",
        status: "working",
        labels: { "team.agent": "implementer", "team.parent": leadAddr, "team.bead": "b-101", "team.project": "alpha" },
      },
      {
        address: childB,
        name: "implementer-b-102",
        state: "live",
        status: "working",
        // Legacy worker that had bare display_name stamped onto team.title
        labels: { "team.agent": "implementer", "team.parent": leadAddr, "team.bead": "b-102", "team.title": "Implementer", "team.project": "alpha" },
      },
      {
        address: childDotted,
        name: "implementer-herdr-t7i-31",
        state: "live",
        status: "working",
        labels: { "team.agent": "implementer", "team.parent": leadAddr, "team.bead": "herdr-t7i.31", "team.project": "alpha" },
      },
      {
        address: soloA,
        name: "implementer-b-201",
        state: "live",
        status: "working",
        labels: { "team.agent": "implementer", "team.bead": "b-201", "team.project": "beta" },
      },
      {
        address: soloB,
        name: "implementer-b-202",
        state: "live",
        status: "idle",
        labels: { "team.agent": "implementer", "team.bead": "b-202", "team.title": "Implementer", "team.project": "beta" },
      },
      {
        address: soloDotted,
        name: "implementer-herdr-t7i-29-4",
        state: "live",
        status: "working",
        labels: { "team.agent": "implementer", "team.bead": "herdr-t7i.29.4", "team.title": "Implementer", "team.project": "beta" },
      },
      {
        address: customSolo,
        name: "implementer-b-203",
        state: "live",
        status: "idle",
        labels: { "team.agent": "implementer", "team.bead": "b-203", "team.title": "Custom Auth Fix", "team.project": "beta" },
      },
    ],
    focused: { agent: leadAddr, terminal: leadAddr },
  });

  const state = makeBaseState({
    agentProfiles: [
      { slug: "planner", display_name: "Planner", role: "Orchestrator", harness: "claude", model: "opus" },
      { slug: "implementer", display_name: "Implementer", role: "Implementer", harness: "codex", model: "gpt-5.3-codex" },
    ],
    beads: [
      { id: "b-101", title: "Fix pre-sync Config pills", status: "in_progress", labels: ["project:alpha"] },
      { id: "b-102", title: "Wrap team-hub metadata row", status: "in_progress", labels: ["project:alpha"] },
      { id: "herdr-t7i.31", title: "Config load and worker cards", status: "in_progress", labels: ["project:alpha"] },
      { id: "b-201", title: "Add offlineBanner to Config", status: "in_progress", labels: ["project:beta"] },
      { id: "b-202", title: "Distinguish sidebar workers", status: "open", labels: ["project:beta"] },
      { id: "herdr-t7i.29.4", title: "Stepped progress UX", status: "in_progress", labels: ["project:beta"] },
      { id: "b-203", title: "Token auth cleanup", status: "open", labels: ["project:beta"] },
    ],
  });

  const sbView = createView("sidebar", {}, state);
  const tree = renderWithGuard(env, () =>
    sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state),
  );

  // Nested (isChild) cards render unique titles (including hc hyphenated dotted bead names) + visible bead ID & short bead title
  const c1Text = collectText(findById(tree, `team-agent-card-${childA}`)).join(" | ");
  const c2Text = collectText(findById(tree, `team-agent-card-${childB}`)).join(" | ");
  const c3Text = collectText(findById(tree, `team-agent-card-${childDotted}`)).join(" | ");
  assert.ok(c1Text.includes("implementer-b-101"), `nested worker must show distinct name: ${c1Text}`);
  assert.ok(c1Text.includes("b-101"), `nested worker must show bead ID: ${c1Text}`);
  assert.ok(c1Text.includes("Fix pre-sync Config pills"), `nested worker must show bead title: ${c1Text}`);
  assert.ok(c2Text.includes("implementer-b-102"), `legacy bare team.title must not hide bead slug: ${c2Text}`);
  assert.ok(c2Text.includes("b-102"), `nested worker must show bead ID: ${c2Text}`);
  assert.ok(c2Text.includes("Wrap team-hub metadata row"), `nested worker must show bead title: ${c2Text}`);
  assert.ok(c3Text.includes("implementer-herdr-t7i-31"), `dotted sub-bead worker must match hyphenated term.name: ${c3Text}`);
  assert.ok(c3Text.includes("herdr-t7i.31"), `dotted sub-bead worker must show bead ID: ${c3Text}`);
  assert.ok(c3Text.includes("Config load and worker cards"), `dotted sub-bead worker must show bead title: ${c3Text}`);

  // Depth-0 (ungrouped) cards render unique titles (including multi-dot epic sub-beads) + prominent bead row
  const s1Text = collectText(findById(tree, `team-agent-card-${soloA}`)).join(" | ");
  const s2Text = collectText(findById(tree, `team-agent-card-${soloB}`)).join(" | ");
  const s4Text = collectText(findById(tree, `team-agent-card-${soloDotted}`)).join(" | ");
  const s3Text = collectText(findById(tree, `team-agent-card-${customSolo}`)).join(" | ");
  assert.ok(s1Text.includes("implementer-b-201") && s1Text.includes("b-201") && s1Text.includes("Add offlineBanner to Config"));
  assert.ok(s2Text.includes("implementer-b-202") && s2Text.includes("b-202") && s2Text.includes("Distinguish sidebar workers"));
  assert.ok(s4Text.includes("implementer-herdr-t7i-29-4") && s4Text.includes("herdr-t7i.29.4") && s4Text.includes("Stepped progress UX"));
  assert.ok(s3Text.includes("Custom Auth Fix") && s3Text.includes("b-203") && s3Text.includes("Token auth cleanup"));
  assert.ok(findById(tree, `team-agent-bead-${childA}`));
  assert.ok(findById(tree, `team-agent-bead-${soloA}`));
  const s1Card = findById(tree, `team-agent-card-${soloA}`);
  assert.equal(s1Card._children.length, 2, "bead-bound standalone depth-0 card must be strictly 2 lines");
  assert.deepEqual(collectText(s1Card._children[0]), ["implementer-b-201", "Working"]);
  assert.ok(!collectText(s1Card).includes("beta"), "bead-bound standalone card hides project pill from face");
  const s1Tip = s1Card._calls.find(([m]) => m === "tooltip")?.[1]?.[0] || "";
  assert.ok(s1Tip.includes("beta") && s1Tip.includes("gpt-5.3-codex / codex"), `standalone tooltip retains metadata: ${s1Tip}`);

  // User-named Herdr tab/space label still wins over term.name when there is no custom team.title, while bead context stays visible
  const envNamed = resetHerdrTestEnv({
    spaces: [
      { id: "sp-1", name: "User Tab Focus", named: true, machine: null, tabs: [{ id: "tb-1", name: "User Tab Focus", named: true, index: 0 }] },
    ],
    panes: [{ id: "pn-1", terminal: childDotted, tab: "tb-1" }],
    agents: [
      { address: leadAddr, status: "idle", space_name: "Lead" },
      { address: childDotted, status: "working", space_name: "User Tab Focus", tab: "tb-1", space: "sp-1" },
    ],
    terminals: [
      {
        address: leadAddr,
        name: "planner-lead",
        state: "live",
        status: "idle",
        labels: { "team.agent": "planner", "team.lead": "1", "team.title": "Team Alpha", "team.project": "alpha" },
      },
      {
        address: childDotted,
        name: "implementer-herdr-t7i-31",
        state: "live",
        status: "working",
        labels: { "team.agent": "implementer", "team.parent": leadAddr, "team.bead": "herdr-t7i.31", "team.project": "alpha" },
      },
    ],
    focused: { agent: leadAddr, terminal: leadAddr },
  });
  const sbNamed = createView("sidebar", {}, state);
  const namedTree = renderWithGuard(envNamed, () =>
    sidebarMod.renderSidebar(sbNamed, envNamed.createCx(), envNamed.theme, state),
  );
  const namedCardText = collectText(findById(namedTree, `team-agent-card-${childDotted}`)).join(" | ");
  assert.ok(namedCardText.includes("User Tab Focus"), `user-named Herdr tab must win: ${namedCardText}`);
  assert.ok(namedCardText.includes("herdr-t7i.31"), `bead ID must still render on card: ${namedCardText}`);
  assert.ok(namedCardText.includes("Config load and worker cards"), `bead title must still render on card: ${namedCardText}`);
});
