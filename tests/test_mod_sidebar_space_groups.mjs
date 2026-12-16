import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

import {
  MOD_ROOT,
  resetHerdrTestEnv,
  helpersMod,
  sidebarMod,
  lifecycleMod,
  findById,
  collectText,
  collectIdsByPrefix,
  makeBaseState as _makeBaseState,
  createView as _createView,
  renderWithGuard,
} from "./_mod_test_helpers.mjs";

const { SHARED_KEYS } = await import("../herdr/mods/team/constants.js");
const spaceGroupsMod = await import("../herdr/mods/team/views/sidebar/space_groups.js");
const filterHelpersMod = await import("../herdr/mods/team/views/sidebar/filter_helpers.js");

function makeBaseState(overrides = {}) {
  return _makeBaseState({
    apiVersion: 2,
    hubFeatures: ["activity"],
    ...overrides,
  });
}

function createView(role, propOverrides = {}, clientStateOverrides = null) {
  return _createView(role, propOverrides, clientStateOverrides, {
    configLoaded: true,
    hubToken: "hub-tok",
    bdToken: "bd-tok",
  });
}

function makeCard(overrides = {}) {
  const oscStatus = overrides.oscStatus || "idle";
  const statusKey = overrides.statusKey || (oscStatus === "blocked" ? "blocked" : (oscStatus === "working" ? "working" : "idle"));
  const rankMap = { blocked: 4, orphaned: 4, working: 3, subagents: 2, idle: 1 };
  return {
    address: overrides.address || "local/t-1",
    displayName: overrides.displayName || "Agent",
    machine: overrides.machine || "local",
    oscStatus,
    runStatus: overrides.runStatus || "",
    status: overrides.status || {
      key: statusKey,
      rank: overrides.rank ?? (rankMap[statusKey] ?? 1),
      label: statusKey,
      shortLabel: statusKey,
    },
    seq: overrides.seq ?? 0,
    focused: Boolean(overrides.focused),
    isLead: Boolean(overrides.isLead),
    isOrphanedLead: Boolean(overrides.isOrphanedLead),
    herdrTarget: overrides.herdrTarget ?? null,
    spaceKey: overrides.spaceKey || "",
    labels: overrides.labels || {},
    ...overrides,
  };
}

function makeRow(card, overrides = {}) {
  return {
    card,
    depth: overrides.depth ?? 0,
    isGroupLead: Boolean(overrides.isGroupLead),
    childCount: overrides.childCount ?? 0,
    parentAddress: overrides.parentAddress || "",
  };
}

test("1. groupSidebarRowsBySpace preserves Team blocks under Lead space, groups standalones, and puts unspaced under No space", () => {
  const spacesList = [
    { id: "sp-alpha", name: "Alpha Repo", folder: "/work/alpha", machine: null },
    { id: "sp-beta", name: "", folder: "/work/beta-service", machine: null },
    { id: "sp-empty-name", name: "", folder: "", machine: null },
  ];

  const leadAlpha = makeCard({
    address: "local/t-lead",
    displayName: "Lead Alpha",
    isLead: true,
    oscStatus: "working",
    herdrTarget: { kind: "space", id: "sp-alpha", spaceId: "sp-alpha", name: "Alpha Repo" },
  });
  // Worker has a DIFFERENT spaceKey and machine, but MUST stay grouped with its depth-0 Lead!
  const workerAlpha = makeCard({
    address: "dev-box-01/t-worker",
    displayName: "Worker Alpha",
    machine: "dev-box-01",
    oscStatus: "blocked",
    spaceKey: "sp-beta",
  });
  const soloAlpha = makeCard({
    address: "local/t-solo-alpha",
    displayName: "Solo Alpha",
    oscStatus: "idle",
    spaceKey: "sp-alpha",
  });
  const soloBeta = makeCard({
    address: "local/t-solo-beta",
    displayName: "Solo Beta",
    oscStatus: "idle",
    labels: { "herdr.space": "sp-beta" },
  });
  const headless = makeCard({
    address: "local/t-headless",
    displayName: "Headless Run",
    oscStatus: "working",
  });
  const orphanedLead = makeCard({
    address: "local/t-orphan",
    displayName: "Orphan Lead",
    isLead: true,
    isOrphanedLead: true,
    statusKey: "orphaned",
  });
  const orphanKid = makeCard({
    address: "local/t-orphan-kid",
    displayName: "Orphan Kid",
    oscStatus: "idle",
    spaceKey: "sp-alpha",
  });

  // Verify resolveCardSpaceInfo priority and fallbacks
  const infoAlpha = spaceGroupsMod.resolveCardSpaceInfo(leadAlpha, spacesList);
  assert.equal(infoAlpha.key, "sp-alpha");
  assert.equal(infoAlpha.name, "Alpha Repo");
  assert.equal(infoAlpha.order, 0);
  assert.equal(infoAlpha.isRemote, false);

  const infoBeta = spaceGroupsMod.resolveCardSpaceInfo(soloBeta, spacesList);
  assert.equal(infoBeta.key, "sp-beta");
  assert.equal(infoBeta.name, "beta-service", "falls back to folder basename when space.name is blank");
  assert.equal(infoBeta.order, 1);

  const infoIdFallback = spaceGroupsMod.resolveCardSpaceInfo(
    makeCard({ spaceKey: "sp-empty-name" }),
    spacesList,
  );
  assert.equal(infoIdFallback.key, "sp-empty-name");
  assert.equal(infoIdFallback.name, "sp-empty-name", "falls back to space.id when name and folder are blank");

  // Priority: herdrTarget.spaceId > spaceKey > labels["herdr.space"]
  const priorityCard = makeCard({
    herdrTarget: { spaceId: "sp-alpha" },
    spaceKey: "sp-beta",
    labels: { "herdr.space": "sp-empty-name" },
  });
  assert.equal(spaceGroupsMod.resolveCardSpaceInfo(priorityCard, spacesList).key, "sp-alpha");

  const infoUnspaced = spaceGroupsMod.resolveCardSpaceInfo(headless, spacesList);
  assert.equal(infoUnspaced.key, spaceGroupsMod.UNSPACED_GROUP_KEY);
  assert.equal(infoUnspaced.name, "No space");
  assert.equal(infoUnspaced.order, Number.MAX_SAFE_INTEGER);
  assert.equal(infoUnspaced.space, null);

  const visibleRows = [
    makeRow(leadAlpha, { depth: 0, isGroupLead: true, childCount: 1 }),
    makeRow(workerAlpha, { depth: 1, parentAddress: leadAlpha.address }),
    makeRow(soloBeta, { depth: 0 }),
    makeRow(headless, { depth: 0 }),
    makeRow(soloAlpha, { depth: 0 }),
    makeRow(orphanedLead, { depth: 0, isGroupLead: true, childCount: 1 }),
    makeRow(orphanKid, { depth: 1, parentAddress: orphanedLead.address }),
  ];

  const groups = spaceGroupsMod.groupSidebarRowsBySpace(visibleRows, spacesList, { attentionFirst: false });
  assert.deepEqual(
    groups.map((g) => g.key),
    ["sp-alpha", "sp-beta", spaceGroupsMod.UNSPACED_GROUP_KEY],
  );
  // Alpha Space has Lead + Worker (kept intact!) + Solo Alpha
  assert.deepEqual(
    groups[0].rows.map((r) => r.card.address),
    ["local/t-lead", "dev-box-01/t-worker", "local/t-solo-alpha"],
  );
  assert.equal(groups[0].cardCount, 3);
  assert.equal(groups[0].attentionCount, 1);
  assert.equal(groups[0].workingCount, 1);

  // Beta Space has Solo Beta only (Worker Alpha stayed with its Lead in Alpha!)
  assert.deepEqual(groups[1].rows.map((r) => r.card.address), ["local/t-solo-beta"]);
  assert.equal(groups[1].cardCount, 1);

  // No space has Headless + Orphan Lead + Orphan Kid (kept together under orphan block)
  assert.deepEqual(
    groups[2].rows.map((r) => r.card.address),
    ["local/t-headless", "local/t-orphan", "local/t-orphan-kid"],
  );
  assert.equal(groups[2].name, "No space");
  assert.equal(groups[2].attentionCount, 1);
  assert.equal(groups[2].workingCount, 1);

  // Edge case: stray depth=1 row without preceding depth=0 becomes its own block
  const strayGroups = spaceGroupsMod.groupSidebarRowsBySpace(
    [makeRow(soloBeta, { depth: 1, parentAddress: "missing/lead" })],
    spacesList,
  );
  assert.equal(strayGroups.length, 1);
  assert.equal(strayGroups[0].key, "sp-beta");
});

test("2. groupSidebarRowsBySpace ordering respects attentionFirst=false (Herdr native order) vs attentionFirst=true (urgency first)", () => {
  const spacesList = [
    { id: "sp-idle", name: "Idle Space", machine: null },
    { id: "sp-work", name: "Working Space", machine: null },
    { id: "sp-blocked", name: "Blocked Space", machine: null },
  ];

  const idleCard = makeCard({ address: "local/t-idle", displayName: "Idle", oscStatus: "idle", spaceKey: "sp-idle" });
  const workCard = makeCard({ address: "local/t-work", displayName: "Work", oscStatus: "working", spaceKey: "sp-work" });
  // Lead is idle, nested worker is blocked -> entire sp-blocked group must count as attention!
  const leadInBlocked = makeCard({
    address: "local/t-lead-b",
    displayName: "Lead B",
    isLead: true,
    oscStatus: "idle",
    spaceKey: "sp-blocked",
  });
  const blockedKid = makeCard({
    address: "local/t-kid-b",
    displayName: "Blocked Kid",
    oscStatus: "blocked",
    spaceKey: "sp-blocked",
  });
  const idleHeadless = makeCard({ address: "local/t-none", displayName: "Headless", oscStatus: "idle" });

  const visibleRows = [
    makeRow(idleHeadless, { depth: 0 }),
    makeRow(leadInBlocked, { depth: 0, isGroupLead: true, childCount: 1 }),
    makeRow(blockedKid, { depth: 1, parentAddress: leadInBlocked.address }),
    makeRow(workCard, { depth: 0 }),
    makeRow(idleCard, { depth: 0 }),
  ];

  // attentionFirst = false -> strict spaces() native order, No space last
  const nativeGroups = spaceGroupsMod.groupSidebarRowsBySpace(visibleRows, spacesList, { attentionFirst: false });
  assert.deepEqual(
    nativeGroups.map((g) => g.key),
    ["sp-idle", "sp-work", "sp-blocked", spaceGroupsMod.UNSPACED_GROUP_KEY],
  );

  // attentionFirst = true -> attention space first, then working, then idle, with No space last among equal-urgency idle groups
  const urgentGroups = spaceGroupsMod.groupSidebarRowsBySpace(visibleRows, spacesList, { attentionFirst: true });
  assert.deepEqual(
    urgentGroups.map((g) => g.key),
    ["sp-blocked", "sp-work", "sp-idle", spaceGroupsMod.UNSPACED_GROUP_KEY],
  );
  assert.equal(urgentGroups[0].topCard.address, "local/t-kid-b");
});

test("3. Sidebar renders By space toggle, space headers, collapse persistence with urgency indicator, visual setAgentOrder, and space search", () => {
  const env = resetHerdrTestEnv({
    validateElementMethods: "auto",
    machines: [{ name: null, layout: "ready" }],
    spaces: [
      { id: "sp-fe", name: "Frontend", named: true, folder: "/work/fe", machine: null, tabs: [] },
      { id: "sp-be", name: "Backend", named: true, folder: "/work/be", machine: null, tabs: [] },
    ],
    agents: [
      { address: "local/t-be-lead", status: "idle", space: "sp-be", space_index: 1 },
      { address: "local/t-be-kid", status: "blocked", space: "sp-be", space_index: 1 },
      { address: "local/t-fe-solo", status: "working", space: "sp-fe", space_index: 0 },
      { address: "local/t-headless", status: "idle" },
    ],
    terminals: [
      {
        address: "local/t-be-lead",
        name: "be-lead",
        state: "live",
        status: "idle",
        space: "sp-be",
        labels: { "team.agent": "lead", "team.lead": "1", "team.title": "Backend Lead" },
      },
      {
        address: "local/t-be-kid",
        name: "be-kid",
        state: "live",
        status: "blocked",
        space: "sp-be",
        labels: { "team.agent": "coder", "team.parent": "local/t-be-lead", "team.title": "Backend Worker" },
      },
      {
        address: "local/t-fe-solo",
        name: "fe-solo",
        state: "live",
        status: "working",
        space: "sp-fe",
        program: { key: "claude", name: "Claude", agent: true },
        labels: { "team.title": "Frontend Solo" },
      },
      {
        address: "local/t-headless",
        name: "headless",
        state: "live",
        status: "idle",
        program: { key: "pi", name: "Pi", agent: true },
        labels: { "team.title": "Headless Agent" },
      },
    ],
  });
  const state = makeBaseState({
    agentProfiles: [
      { slug: "lead", display_name: "Backend Lead", role: "Orchestrator" },
      { slug: "coder", display_name: "Backend Worker", role: "Implementer" },
    ],
  });
  const sbView = createView("sidebar", {}, state);

  // Default: flat list (no space headers), toggle pill exists right before Attention first
  let tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  assert.equal(env.setValueCallsDuringRender, 0);
  const toggleBtn = findById(tree, "team-group-by-space-toggle");
  const attnBtn = findById(tree, "team-sort-attention-toggle");
  assert.ok(toggleBtn, "expected #team-group-by-space-toggle pill");
  assert.ok(attnBtn, "expected #team-sort-attention-toggle pill");
  const offTip = (toggleBtn._calls || []).find(([m]) => m === "tooltip")?.[1]?.[0] || "";
  assert.match(offTip, /Group agent and team cards by Herdr Space/);
  const hdrChildren = findById(tree, "team-agents-section-header")._children;
  const toggleIdx = hdrChildren.findIndex((c) => c?._id === "team-group-by-space-toggle");
  const attnIdx = hdrChildren.findIndex((c) => c?._id === "team-sort-attention-toggle");
  assert.ok(toggleIdx >= 0 && attnIdx > toggleIdx, "By space pill must appear right before Attention first");
  assert.equal(collectIdsByPrefix(tree, "team-space-group-").length, 0);

  // Click toggle -> enables SIDEBAR_GROUP_BY_SPACE
  const cx1 = env.createCx();
  toggleBtn._handlers.click({}, cx1);
  assert.equal(env.sharedMap.get(SHARED_KEYS.SIDEBAR_GROUP_BY_SPACE), true);
  assert.equal(cx1.notifyCount, 1);

  // Render grouped (attentionFirst=false -> Frontend, Backend, No space)
  tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  const feHdr = findById(tree, "team-space-group-sp-fe");
  const beHdr = findById(tree, "team-space-group-sp-be");
  const noneHdr = findById(tree, "team-space-group-__no_space__");
  assert.ok(feHdr && beHdr && noneHdr, "expected headers for Frontend, Backend, and No space");
  const onTip = (findById(tree, "team-group-by-space-toggle")._calls || []).find(([m]) => m === "tooltip")?.[1]?.[0] || "";
  assert.match(onTip, /Grouped by Herdr Space/);
  for (const hdr of [feHdr, beHdr, noneHdr]) {
    const hdrTip = (hdr._calls || []).find(([m]) => m === "tooltip")?.[1]?.[0] || "";
    assert.ok(hdrTip.length > 10 && /collapse/i.test(hdrTip), `expected descriptive tooltip on ${hdr._id}`);
  }
  assert.match(collectText(feHdr).join(" "), /v.*Frontend.*1/);
  assert.match(collectText(beHdr).join(" "), /v.*Backend.*2/);
  assert.match(collectText(noneHdr).join(" "), /v.*No space.*1/);
  assert.deepEqual(env.agentOrder, [
    "local/t-fe-solo",
    "local/t-be-lead",
    "local/t-be-kid",
    "local/t-headless",
  ]);

  // Collapse Backend space (which has a blocked worker) -> hides Backend cards, shows urgency count, excludes from setAgentOrder
  const cx2 = env.createCx();
  beHdr._handlers.click({}, cx2);
  assert.deepEqual(env.sharedMap.get(SHARED_KEYS.COLLAPSED_SPACES), ["sp-be"]);
  assert.equal(cx2.notifyCount, 1);

  tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  const beCollapsedHdr = findById(tree, "team-space-group-sp-be");
  const beCollapsedText = collectText(beCollapsedHdr).join(" ");
  assert.match(beCollapsedText, />.*Backend/, "collapsed space shows '>' chevron");
  assert.match(beCollapsedText, /1!/, "collapsed space with urgent agent surfaces urgency badge");
  assert.equal(findById(tree, "team-agent-card-local/t-be-lead"), null);
  assert.equal(findById(tree, "team-agent-card-local/t-be-kid"), null);
  assert.ok(findById(tree, "team-agent-card-local/t-fe-solo"));
  assert.ok(findById(tree, "team-agent-card-local/t-headless"));
  assert.deepEqual(env.agentOrder, ["local/t-fe-solo", "local/t-headless"]);

  // Verify space name search matches agents in that space
  assert.equal(
    filterHelpersMod.cardMatchesSidebarSearch(
      makeCard({ herdrTarget: { name: "Frontend" }, spaceKey: "sp-fe" }),
      "frontend",
    ),
    true,
  );
  assert.equal(
    filterHelpersMod.cardMatchesSidebarSearch(
      makeCard({ herdrTarget: null, spaceKey: "sp-be" }),
      "sp-be",
    ),
    true,
  );
  sbView.agentSearchText = "Frontend";
  tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  assert.ok(findById(tree, "team-agent-card-local/t-fe-solo"));
  assert.equal(findById(tree, "team-agent-card-local/t-headless"), null);
});

test("4. Remote spaces match via herdrTarget.spaceId or machine/spaceKey and display host chip when multi-machine", () => {
  const remoteSpaces = [
    { id: "sp-local", name: "Local App", named: true, machine: null, tabs: [] },
    { id: "dev-box-01/sp-r1", name: "Remote API", named: true, machine: "dev-box-01", tabs: [] },
  ];

  // Match via herdrTarget.spaceId
  const viaTarget = spaceGroupsMod.resolveCardSpaceInfo(
    makeCard({
      address: "dev-box-01/t-1",
      machine: "dev-box-01",
      herdrTarget: { spaceId: "dev-box-01/sp-r1", name: "Remote API", machine: "dev-box-01" },
    }),
    remoteSpaces,
  );
  assert.equal(viaTarget.key, "dev-box-01/sp-r1");
  assert.equal(viaTarget.name, "Remote API");
  assert.equal(viaTarget.machine, "dev-box-01");
  assert.equal(viaTarget.isRemote, true);

  // Match via bare spaceKey + card.machine
  const viaBareKey = spaceGroupsMod.resolveCardSpaceInfo(
    makeCard({
      address: "dev-box-01/t-2",
      machine: "dev-box-01",
      spaceKey: "sp-r1",
    }),
    remoteSpaces,
  );
  assert.equal(viaBareKey.key, "dev-box-01/sp-r1");
  assert.equal(viaBareKey.isRemote, true);

  // Match via labels["herdr.space"] bare suffix when machine matches
  const viaLabel = spaceGroupsMod.resolveCardSpaceInfo(
    makeCard({
      address: "dev-box-01/t-3",
      machine: "dev-box-01",
      labels: { "herdr.space": "sp-r1" },
    }),
    remoteSpaces,
  );
  assert.equal(viaLabel.key, "dev-box-01/sp-r1");

  // Local card with bare "sp-r1" MUST NOT match dev-box-01/sp-r1
  const wrongMachine = spaceGroupsMod.resolveCardSpaceInfo(
    makeCard({
      address: "local/t-local",
      machine: "local",
      spaceKey: "sp-r1",
    }),
    remoteSpaces,
  );
  assert.equal(wrongMachine.key, spaceGroupsMod.UNSPACED_GROUP_KEY);

  // Render header in multi-machine vs single-machine sidebar
  const env = resetHerdrTestEnv({
    validateElementMethods: "auto",
    machines: [
      { name: null, layout: "ready" },
      { name: "dev-box-01", layout: "ready" },
    ],
    spaces: remoteSpaces,
    agents: [
      { address: "local/t-l1", status: "idle", space: "sp-local" },
      { address: "dev-box-01/t-r1", status: "working", space: "sp-r1" },
    ],
    terminals: [
      {
        address: "local/t-l1",
        name: "local-agent",
        state: "live",
        status: "idle",
        space: "sp-local",
        program: { key: "claude", name: "Claude", agent: true },
      },
      {
        address: "dev-box-01/t-r1",
        name: "remote-agent",
        state: "live",
        status: "working",
        space: "sp-r1",
        program: { key: "codex", name: "Codex", agent: true },
      },
    ],
  });
  env.sharedMap.set(SHARED_KEYS.SIDEBAR_GROUP_BY_SPACE, true);
  const state = makeBaseState();
  const sbView = createView("sidebar", {}, state);

  const tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  const remoteHdr = findById(tree, "team-space-group-dev-box-01-sp-r1");
  assert.ok(remoteHdr, "expected remote space group header");
  const remoteHdrText = collectText(remoteHdr).join(" ");
  assert.match(remoteHdrText, /Remote API/);
  assert.match(remoteHdrText, /dev-box-01/, "multi-machine sidebar displays host chip on remote space header");

  const localHdr = findById(tree, "team-space-group-sp-local");
  assert.ok(localHdr);
  assert.doesNotMatch(collectText(localHdr).join(" "), /dev-box-01/);
});

test("5. Saved Views capture/apply/match/summarize groupBySpace with legacy compatibility, and team.group-by-space command toggles grouping", () => {
  const env = resetHerdrTestEnv({ validateElementMethods: "auto" });
  env.sharedMap.set(SHARED_KEYS.VIEW, "room");
  env.sharedMap.set(SHARED_KEYS.SIDEBAR_GROUP_BY_SPACE, true);

  // Capture includes groupBySpace
  const snap = helpersMod.captureCurrentViewSnapshot("Space Grouped");
  assert.equal(snap.filters.groupBySpace, true);
  assert.match(helpersMod.formatSavedViewSummary(snap), /\bby-space\b/);
  assert.equal(helpersMod.savedViewMatchesCurrentState(snap), true);

  // Toggling SIDEBAR_GROUP_BY_SPACE marks view as modified (no longer matches)
  env.sharedMap.set(SHARED_KEYS.SIDEBAR_GROUP_BY_SPACE, false);
  assert.equal(helpersMod.savedViewMatchesCurrentState(snap), false);

  // Applying saved view restores SIDEBAR_GROUP_BY_SPACE = true
  helpersMod.applySavedView(snap, null, env.createCx());
  assert.equal(env.sharedMap.get(SHARED_KEYS.SIDEBAR_GROUP_BY_SPACE), true);
  assert.equal(helpersMod.savedViewMatchesCurrentState(snap), true);

  // Legacy saved view without groupBySpace: normalize omits it, matches cleanly, apply does not clobber current setting
  const legacy = helpersMod.normalizeSavedView({
    id: "legacy-1",
    name: "Legacy View",
    view: "room",
    project: "all",
    machine: "all",
    filters: { attentionFirst: false },
  });
  assert.equal("groupBySpace" in legacy.filters, false);
  assert.doesNotMatch(helpersMod.formatSavedViewSummary(legacy), /\bby-space\b/);
  assert.equal(helpersMod.savedViewMatchesCurrentState(legacy), true);
  helpersMod.applySavedView(legacy, null, env.createCx());
  assert.equal(env.sharedMap.get(SHARED_KEYS.SIDEBAR_GROUP_BY_SPACE), true, "legacy saved view preserves current groupBySpace");

  // Palette entry in mod.json
  const modJson = JSON.parse(fs.readFileSync(path.join(MOD_ROOT, "mod.json"), "utf8"));
  const paletteEntry = (modJson.palette || []).find((p) => p.command === "team.group-by-space");
  assert.ok(paletteEntry, "mod.json must include team.group-by-space palette command");
  assert.equal(paletteEntry.title, "Team: Toggle Group by Space");
  assert.equal(paletteEntry.group, "Team");

  // lifecycle handleSidebarCommand toggles SIDEBAR_GROUP_BY_SPACE and calls cx.notify()
  const cxA = env.createCx();
  lifecycleMod.handleSidebarCommand("group-by-space", null, cxA);
  assert.equal(env.sharedMap.get(SHARED_KEYS.SIDEBAR_GROUP_BY_SPACE), false);
  assert.equal(cxA.notifyCount, 1);

  const cxB = env.createCx();
  lifecycleMod.handleSidebarCommand("team.group-by-space", null, cxB);
  assert.equal(env.sharedMap.get(SHARED_KEYS.SIDEBAR_GROUP_BY_SPACE), true);
  assert.equal(cxB.notifyCount, 1);
});

test("6. sortHerdrSpaces plans per-machine space.move batches (A-Z and Activity), skips unready machines, and wires Sidebar + Palette", () => {
  const env = resetHerdrTestEnv();
  const spacesList = [
    { id: "sp-z", name: "Zebra", machine: null, status: "idle", tabs: [] },
    { id: "sp-a", name: "Alpha", machine: null, status: "working", tabs: [] },
    { id: "box/sp-c", name: "Gamma", machine: "box", status: "idle", tabs: [] },
    { id: "box/sp-b", name: "Beta", machine: "box", status: "blocked", tabs: [] },
    { id: "box/sp-a", name: "Alpha", machine: "box", status: "idle", tabs: [] },
    { id: "offline/sp-2", name: "Zulu", machine: "offline", status: "idle", tabs: [] },
    { id: "offline/sp-1", name: "Apex", machine: "offline", status: "idle", tabs: [] },
  ];
  const machinesList = [
    { name: null, layout: "ready" },
    { name: "box", layout: "ready" },
    { name: "offline", layout: "loading" },
  ];

  // A-Z sort stays within each ready machine's block and leaves unready machine untouched
  const applyMoves = (list, moves) => {
    const ids = list.map((s) => s.id);
    for (const mv of moves) {
      const from = ids.indexOf(mv.id);
      assert.ok(from >= 0);
      ids.splice(mv.index - 1, 0, ids.splice(from, 1)[0]);
    }
    return ids;
  };
  const azMoves = spaceGroupsMod.planSpaceSortMoves(spacesList, "name", { machinesList });
  assert.deepEqual(applyMoves(spacesList, azMoves), [
    "sp-a",
    "sp-z",
    "box/sp-a",
    "box/sp-b",
    "box/sp-c",
    "offline/sp-2",
    "offline/sp-1",
  ]);
  // Already sorted list emits 0 moves
  const sortedSpaces = applyMoves(spacesList, azMoves).map((id) => spacesList.find((s) => s.id === id));
  assert.deepEqual(spaceGroupsMod.planSpaceSortMoves(sortedSpaces, "name", { machinesList }), []);

  // Activity sort puts blocked > working > idle within each machine, then A-Z
  const actMoves = spaceGroupsMod.planSpaceSortMoves(spacesList, "activity", { machinesList });
  assert.deepEqual(applyMoves(spacesList, actMoves), [
    "sp-a", // working
    "sp-z", // idle
    "box/sp-b", // blocked
    "box/sp-a", // idle A
    "box/sp-c", // idle G
    "offline/sp-2",
    "offline/sp-1",
  ]);

  // checking() mode skips all space.move calls
  env.spaces = spacesList;
  env.machines = machinesList;
  env.checking = true;
  const skipped = spaceGroupsMod.sortHerdrSpaces("name");
  assert.equal(skipped.skipped, true);
  assert.equal(env.runCalls.length, 0);
  env.checking = false;

  // Sidebar shows #team-sort-spaces-az only when By space is enabled, and clicking it runs space.move
  env.terminals = [{ address: "t1", state: "live", status: "idle", space: "sp-z", program: { key: "pi", agent: true }, labels: {} }];
  env.agents = [{ address: "t1", status: "idle", focused: true, space: "sp-z" }];
  env.focused = { agent: "t1", terminal: "t1" };
  const state = makeBaseState();
  const sbView = createView("sidebar", {}, state);

  env.sharedMap.set(SHARED_KEYS.SIDEBAR_GROUP_BY_SPACE, false);
  let tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  assert.equal(findById(tree, "team-sort-spaces-az"), null, "A-Z button hidden when By space is off");

  env.sharedMap.set(SHARED_KEYS.SIDEBAR_GROUP_BY_SPACE, true);
  tree = renderWithGuard(env, () => sidebarMod.renderSidebar(sbView, env.createCx(), env.theme, state));
  const sortBtn = findById(tree, "team-sort-spaces-az");
  assert.ok(sortBtn, "A-Z button rendered when By space is on");
  const tip = (sortBtn._calls || []).find(([m]) => m === "tooltip")?.[1]?.[0] || "";
  assert.match(tip, /Sort Herdr Spaces A-Z/);

  env.runCalls.length = 0;
  sortBtn._handlers.click({}, env.createCx());
  const moveCalls = env.runCalls.filter((c) => c.cmd === "space.move");
  assert.equal(moveCalls.length, azMoves.length);
  assert.deepEqual(moveCalls.map((c) => c.args), azMoves);

  // Palette entries + handleSidebarCommand wiring
  const modJson = JSON.parse(fs.readFileSync(path.join(MOD_ROOT, "mod.json"), "utf8"));
  assert.ok((modJson.palette || []).some((p) => p.command === "team.sort-spaces-az"));
  assert.ok((modJson.palette || []).some((p) => p.command === "team.sort-spaces-activity"));

  env.runCalls.length = 0;
  lifecycleMod.handleSidebarCommand("team.sort-spaces-activity", sbView, env.createCx());
  assert.deepEqual(
    env.runCalls.filter((c) => c.cmd === "space.move").map((c) => c.args),
    actMoves,
  );
});
