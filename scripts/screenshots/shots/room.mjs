import { GRAPHITE_THEME, renderNodeToHtml, wrapDesktopShell } from "../renderer.mjs";
import { sanitizeTree } from "../sanitize.mjs";
import { createView, setupEnv } from "./env.mjs";

const spaceIndexMod = await import("../../../herdr/mods/team/views/helpers/space_index.js");
const spacesLauncherMod = await import("../../../herdr/mods/team/views/sidebar/spaces_launcher.js");

function renderSimulatedTerminalHtml() {
  const t = GRAPHITE_THEME;
  return `
    <div style="width:100%;height:100%;display:flex;flex-direction:column;justify-content:space-between;font-family:'SF Mono',Menlo,Monaco,monospace;font-size:12px;line-height:1.5;color:${t.foreground};">
      <div style="display:flex;flex-direction:column;gap:8px;">
        <div style="color:${t.dim};">Claude Code v2.1.12 &middot; sonnet (high) &middot; /home/dev/work/.herdr-worktrees/acme-101-coder</div>
        <div style="color:${t.accent};font-weight:600;">&gt; Implement sliding-window rate limiting on POST /v1/token (acme-101)</div>
        <div style="color:${t.muted};">Reading <span style="color:${t.foreground};">src/api/routes/token.py</span> and <span style="color:${t.foreground};">tests/conftest.py</span>...</div>
        <div style="border-left:2px solid ${t.done};padding-left:10px;display:flex;flex-direction:column;gap:2px;">
          <div><span style="color:${t.done};font-weight:600;">Write</span> <span style="color:${t.foreground};">src/auth/rate_limit.py</span> <span style="color:${t.dim};">(64 lines)</span></div>
          <div style="color:${t.muted};">+ class SlidingWindowLimiter:</div>
          <div style="color:${t.muted};">+     def allow(self, key: str, limit: int = 100, window_s: int = 60) -&gt; tuple[bool, int]:</div>
          <div style="color:${t.muted};">+         now = self._clock()</div>
        </div>
        <div style="border-left:2px solid ${t.accent};padding-left:10px;display:flex;flex-direction:column;gap:2px;">
          <div><span style="color:${t.accent};font-weight:600;">Bash</span> <span style="color:${t.foreground};">uv run pytest tests/test_rate_limit.py -v</span></div>
          <div style="color:${t.muted};">tests/test_rate_limit.py::test_allows_burst_under_limit <span style="color:${t.done};">PASSED</span></div>
          <div style="color:${t.muted};">tests/test_rate_limit.py::test_returns_429_with_retry_after <span style="color:${t.done};">PASSED</span></div>
          <div style="color:${t.muted};">tests/test_rate_limit.py::test_resets_after_window_expires <span style="color:${t.done};">PASSED</span></div>
          <div style="color:${t.done};font-weight:600;">3 passed in 0.42s</div>
        </div>
        <div style="color:${t.foreground};">Running full auth regression suite and updating <span style="color:${t.accent};">acme-101</span> diff summary...</div>
      </div>
      <div style="display:flex;align-items:center;gap:8px;padding-top:8px;border-top:1px solid ${t.border};color:${t.dim};font-size:11px;">
        <span style="color:${t.working};">&#9679;</span>
        <span>Working (turn 3)</span>
        <span>&middot;</span>
        <span>branch: feat/acme-101-rate-limit</span>
        <span style="margin-left:auto;">bypass: on</span>
      </div>
    </div>
  `;
}

function renderSimulatedShepherdTerminalHtml() {
  const t = GRAPHITE_THEME;
  return `
    <div style="width:100%;height:100%;display:flex;flex-direction:column;justify-content:space-between;font-family:'SF Mono',Menlo,Monaco,monospace;font-size:11.8px;line-height:1.48;color:${t.foreground};">
      <div style="display:flex;flex-direction:column;gap:8px;">
        <div style="color:${t.dim};">pi &middot; inception/mercury-3 &middot; /home/dev/work/acme-api &middot; team.shepherd=1</div>
        <div style="color:${t.accent};font-weight:600;">&gt; Design a new acme-qa team for automated API regression and flaky-test triage.</div>
        <div style="border-left:2px solid ${t.accent};padding-left:10px;display:flex;flex-direction:column;gap:2px;">
          <div><span style="color:${t.accent};font-weight:600;">Bash</span> <span style="color:${t.foreground};">team agents list --json &amp;&amp; team teams list --json</span></div>
          <div style="color:${t.muted};">Found 5 saved profiles: orchestrator, coder, reviewer, planner, docs</div>
          <div style="color:${t.muted};">Found 2 saved teams: acme-core (team), acme-review-sprint (fanout)</div>
        </div>
        <div style="color:${t.foreground};">I inspected your existing roster and <span style="color:${t.accent};">acme-api</span> workspace. Before I write any profiles or save <span style="color:${t.done};">teams/acme-qa.yaml</span>, let's clarify 3 details:</div>
        <div style="border-left:2px solid ${t.done};padding-left:10px;display:flex;flex-direction:column;gap:5px;">
          <div><span style="color:${t.done};font-weight:600;">1. Launch mode:</span> Should <span style="color:${t.foreground};">acme-qa</span> run as a persistent <span style="color:${t.accent};">team</span> floor (recommended for continuous triage) or <span style="color:${t.accent};">fanout</span> per bead?</div>
          <div><span style="color:${t.done};font-weight:600;">2. Members:</span> Reuse <span style="color:${t.foreground};">orchestrator</span> (Lead) + <span style="color:${t.foreground};">reviewer</span>, and add a new <span style="color:${t.foreground};">qa-runner</span> profile (<span style="color:${t.muted};">claude / sonnet, edit: ^tests/.*</span>)?</div>
          <div><span style="color:${t.done};font-weight:600;">3. Target machine &amp; bypass:</span> Default to <span style="color:${t.foreground};">dev-box-01</span> with <span style="color:${t.muted};">bypass_permissions: false</span> (recommended)?</div>
        </div>
        <div style="color:${t.muted};">Reply with your choices (or say <span style="color:${t.done};font-weight:600;">"go"</span> once I show the final summary) to create the preset.</div>
      </div>
      <div style="display:flex;align-items:center;gap:8px;padding-top:8px;border-top:1px solid ${t.border};color:${t.dim};font-size:11px;">
        <span style="color:${t.done};">&#9679;</span>
        <span>Idle (turn 2)</span>
        <span>&middot;</span>
        <span>/grill-me gate active (no mutations until "go")</span>
        <span style="margin-left:auto;">dev-box-01/shepherd</span>
      </div>
    </div>
  `;
}

export function renderRoomStage({
  env,
  state,
  drawerTab = "bead",
  composerText = "",
  highlightMachine = "",
  isShepherd = false,
  llmConfigured = true,
  journalCount = 8,
}) {
  const t = GRAPHITE_THEME;
  const cx = env.createCx();

  const { view: hdrView } = createView(env, "room-header", {}, state);
  const hdrTree = sanitizeTree(hdrView.render(cx), { highlightMachine });

  const { view: compView } = createView(env, "room-composer", {}, state);
  if (composerText) {
    compView.composerText = composerText;
    compView.composerInput.set_value(composerText);
  }
  const compTree = sanitizeTree(compView.render(cx), { highlightMachine });

  const { view: drwView } = createView(env, "room-drawer", {}, state);
  drwView.drawerTargetBeadId = isShepherd ? "" : "acme-101";
  drwView.drawerTargetRunId = isShepherd ? "" : "run-101";
  drwView.drawerTargetTerminalAddr = isShepherd ? "dev-box-01/shepherd" : "dev-box-01/coder-101";
  drwView.drawerBeadId = "acme-101";
  drwView.drawerBeadDetail = state.beads.find((b) => b.id === "acme-101");
  drwView.drawerDiffRunId = "run-101";
  drwView.drawerDiff = {
    worktree: "/home/dev/work/.herdr-worktrees/acme-101-coder",
    base_branch: "main",
    base_commit: "a4f9c21b9d83",
    commitCount: 2,
    dirty: true,
    statusPorcelain: " M src/auth/rate_limit.py\n M tests/test_rate_limit.py",
    diffStat: " src/auth/rate_limit.py   | 64 +++++++++++++++++++++++\n tests/test_rate_limit.py | 42 +++++++++++++++\n 2 files changed, 106 insertions(+)",
    error: "",
  };
  if (drawerTab === "overview") {
    const nowMs = Date.now();
    const isoAgo = (sec) => new Date(nowMs - sec * 1000).toISOString();
    const allJournal = [
      { ts: isoAgo(1800), text: "Read token route handlers and existing auth middleware tests." },
      { ts: isoAgo(1420), text: "Designed SlidingWindowLimiter with per-key deque bucket eviction." },
      { ts: isoAgo(1050), text: "Implemented SlidingWindowLimiter in src/auth/rate_limit.py (64 lines)." },
      { ts: isoAgo(760), text: "Wired 429 Retry-After response headers on POST /v1/token." },
      { ts: isoAgo(480), text: "Added 3 burst, 429 header, and window-expiry tests in tests/test_rate_limit.py." },
      { ts: isoAgo(240), text: "Fixed boundary off-by-one when window timestamp equals cutoff." },
      { ts: isoAgo(95), text: "Verified 3 rate-limit tests pass in 0.42s via pytest." },
      { ts: isoAgo(12), text: "Running full auth regression suite before updating acme-101 diff." },
    ];
    const coderSum = {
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
      mode: llmConfigured ? "llm" : "heuristic",
      cached: false,
      updated_at: isoAgo(12),
      journal: llmConfigured ? allJournal.slice(-journalCount) : [],
      journal_updated_at: llmConfigured ? isoAgo(12) : null,
    };
    drwView.client._overviewSummaries = {
      ...drwView.client._overviewSummaries,
      loadedOnce: true,
      rawItems: llmConfigured ? [coderSum] : [],
      itemsByAddr: llmConfigured ? { "dev-box-01/coder-101": coderSum } : {},
      meta: {
        llm_configured: Boolean(llmConfigured),
        llm_model: llmConfigured ? "inception/mercury-3" : "",
        error: "",
        llm_error: "",
        background_journal: true,
        throttled: false,
        hasMeta: true,
      },
    };
  }
  if (drawerTab === "agent") {
    const coderProfile = state.agentProfiles.find((p) => p.slug === "coder");
    drwView.agentEd.hasLoadedProfile = true;
    drwView.agentEd.slug = "coder";
    drwView.agentEd.harness = coderProfile.harness;
    drwView.agentEd.thinking = coderProfile.thinking;
    drwView.agentEd.defaultMachine = "dev-box-01";
    drwView.agentEd.bypassPermissions = true;
    drwView.agentEd.groups = { read: true, edit: true, command: true, mcp: false };
    drwView.agentEd.slugVal = "coder";
    drwView.agentEd.displayNameVal = coderProfile.display_name;
    drwView.agentEd.folderVal = coderProfile.folder || "";
    drwView.agentEd.modelVal = coderProfile.model;
    drwView.agentEd.roleVal = coderProfile.role;
    drwView.agentEd.descriptionVal = coderProfile.description;
    drwView.agentEd.whenToUseVal = coderProfile.when_to_use;
    drwView.agentEd.roleDefVal = coderProfile.role_definition;
    drwView.agentEd.bodyVal = coderProfile.body;
    drwView.agentEd.maxHopsVal = "20";
    drwView.agentEd.displayNameInput.set_value(coderProfile.display_name);
    drwView.agentEd.folderInput.set_value(coderProfile.folder || "");
    drwView.agentEd.modelInput.set_value(coderProfile.model);
    drwView.agentEd.roleInput.set_value(coderProfile.role);
    drwView.agentEd.maxHopsInput.set_value("20");
    drwView.agentEd.descriptionInput.set_value(coderProfile.description);
    drwView.agentEd.whenToUseInput.set_value(coderProfile.when_to_use);
    drwView.agentEd.roleDefInput.set_value(coderProfile.role_definition);
    drwView.agentEd.bodyInput.set_value(coderProfile.body);
  }
  const drwTree = sanitizeTree(drwView.render(cx), { highlightMachine });

  const hdrHtml = renderNodeToHtml(hdrTree);
  const compHtml = renderNodeToHtml(compTree, { placeholderMap: {} });
  const drwHtml = renderNodeToHtml(drwTree);
  const termHtml = isShepherd ? renderSimulatedShepherdTerminalHtml() : renderSimulatedTerminalHtml();
  const hasQueuedStrip = !isShepherd && compHtml.includes('id="rm-queued-strip"');
  const compHeight = isShepherd ? 104 : (hasQueuedStrip ? 128 : 82);

  return `
    <div style="width:100%;height:100%;padding:0;display:flex;flex-direction:column;gap:0;overflow:hidden;">
      <div style="height:74px;flex:none;overflow:hidden;">${hdrHtml}</div>
      <div style="flex:1;min-height:0;padding:8px;display:flex;flex-direction:row;gap:8px;overflow:hidden;">
        <div style="flex:1;min-width:0;height:100%;display:flex;flex-direction:column;gap:8px;overflow:hidden;">
          <div style="flex:1;min-height:0;background:${t.background};border:1px solid ${t.border};border-radius:10px;padding:14px 14px;overflow:hidden;">${termHtml}</div>
          <div style="height:${compHeight}px;flex:none;border-radius:8px;overflow:hidden;border:1px solid ${t.border};">${compHtml}</div>
        </div>
        <div style="width:360px;flex:none;height:100%;border-radius:8px;overflow:hidden;border:1px solid ${t.border};">
          ${drwHtml}
        </div>
      </div>
    </div>
  `;
}

export function buildShot1RoomBeadDrawer() {
  const env = setupEnv({ viewId: "room", drawerTab: "bead" });
  const cx = env.createCx();
  const { view: sbView, state } = createView(env, "sidebar");
  const sbTree = sanitizeTree(sbView.render(cx));
  const stageHtml = renderRoomStage({ env, state, drawerTab: "bead" });
  return wrapDesktopShell({ sidebarHtml: renderNodeToHtml(sbTree), stageHtml });
}

export function buildShot2RoomAgentDrawer() {
  const env = setupEnv({ viewId: "room", drawerTab: "agent" });
  const cx = env.createCx();
  const { view: sbView, state } = createView(env, "sidebar");
  const sbTree = sanitizeTree(sbView.render(cx));
  const stageHtml = renderRoomStage({ env, state, drawerTab: "agent", highlightMachine: "dev-box-01" });

  // Right-click Agent Context Menu popup over Floor Lead card
  const menuProps = {
    overlay: "ov-agent-menu",
    overlayKind: "agent-menu",
    target: {
      address: "dev-box-01/lead-01",
      displayName: "Floor Lead",
      agentSlug: "orchestrator",
      beadId: "",
      runId: "run-lead-01",
      isLead: true,
      machine: "dev-box-01",
      project: "acme-api",
      repo: "/home/dev/work/acme-api",
    },
    teamChildren: [
      { address: "dev-box-01/coder-101", displayName: "Coder", agentSlug: "coder", beadId: "acme-101", runId: "run-101" },
      { address: "dev-box-01/rev-103", displayName: "Reviewer", agentSlug: "reviewer", beadId: "acme-103", runId: "run-103" },
      { address: "dev-box-01/docs-105", displayName: "Tech Writer", agentSlug: "docs", beadId: "acme-105", runId: "" },
      { address: "dev-box-01/plan-104", displayName: "Planner", agentSlug: "planner", beadId: "acme-104", runId: "run-104" },
    ],
    isCollapsed: false,
  };
  const { view: ovView } = createView(env, "overlay", menuProps, state);
  const prevProps = env.props;
  env.props = menuProps;
  const menuTree = sanitizeTree(ovView.render(cx));
  env.props = prevProps;

  const t = GRAPHITE_THEME;
  const overlayHtml = `
    <div style="position:absolute;left:226px;top:270px;width:248px;height:597px;border-radius:10px;border:1px solid ${t.border};box-shadow:0 18px 42px rgba(0,0,0,0.62);overflow:hidden;z-index:50;">
      ${renderNodeToHtml(menuTree)}
    </div>
  `;

  return wrapDesktopShell({ sidebarHtml: renderNodeToHtml(sbTree), stageHtml, overlayHtml });
}

export function buildShotRoomOverviewDrawer({ llmConfigured = true, journalCount = 8 } = {}) {
  const env = setupEnv({ viewId: "room", drawerTab: "overview" });
  const cx = env.createCx();
  const { view: sbView, state } = createView(env, "sidebar");
  const sbTree = sanitizeTree(sbView.render(cx));
  const nextState = llmConfigured
    ? state
    : { ...state, config: { ...state.config, summary: { ...state.config.summary, api_url: "", api_key_status: "unconfigured" } } };
  const stageHtml = renderRoomStage({
    env,
    state: nextState,
    drawerTab: "overview",
    llmConfigured,
    journalCount,
  });
  return wrapDesktopShell({ sidebarHtml: renderNodeToHtml(sbTree), stageHtml });
}

export function buildShot9Shepherd() {
  const env = setupEnv({
    viewId: "room",
    focusedAddr: "dev-box-01/shepherd",
    project: "acme-api",
    drawerTab: "bead",
  });
  const cx = env.createCx();
  const { view: sbView, state } = createView(env, "sidebar");
  const sbTree = sanitizeTree(sbView.render(cx));
  const stageHtml = renderRoomStage({ env, state, isShepherd: true });
  return wrapDesktopShell({
    sidebarHtml: renderNodeToHtml(sbTree),
    stageHtml,
    statusRight: "dev-box-01/shepherd  |  pi / inception/mercury-3  |  7 live terminals",
  });
}

function buildDemoSpacesForShot12(env) {
  const demoSpaces = [
    {
      id: "dev-box-01/sp-acme-api",
      name: "acme-api",
      named: true,
      folder: "/home/dev/work/acme-api",
      machine: "dev-box-01",
      branch: "feat/acme-101-rate-limit",
      active: true,
      tabs: [
        { id: "dev-box-01/tb-api-1", index: 1, name: "Floor Lead", named: true, active: true },
        { id: "dev-box-01/tb-api-2", index: 2, name: "pytest-watch", named: true, active: false },
        { id: "dev-box-01/tb-api-3", index: 3, name: "zsh", named: false, active: false },
      ],
    },
    {
      id: "sp-acme-web",
      name: "acme-web",
      named: true,
      folder: "/home/dev/work/acme-web",
      machine: null,
      branch: "main",
      active: false,
      tabs: [
        { id: "tb-web-1", index: 1, name: "Docs Lead", named: true, active: true },
        { id: "tb-web-2", index: 2, name: "dev-server", named: true, active: false },
      ],
    },
    {
      id: "sp-acme-marketing",
      name: "acme-marketing",
      named: true,
      folder: "/home/dev/work/acme-marketing",
      machine: null,
      branch: "redesign",
      active: false,
      tabs: [{ id: "tb-mkt-1", index: 1, name: "zsh", named: false, active: true }],
    },
    {
      id: "dev-box-01/sp-acme-infra",
      name: "acme-infra",
      named: true,
      folder: "/home/dev/work/acme-infra",
      machine: "dev-box-01",
      branch: "main",
      active: false,
      tabs: [
        { id: "dev-box-01/tb-infra-1", index: 1, name: "bash", named: false, active: true },
        { id: "dev-box-01/tb-infra-2", index: 2, name: "logs", named: true, active: false },
      ],
    },
  ];
  env.spaces = demoSpaces;
  env.terminals.push(
    {
      address: "local/shell-mkt",
      name: "zsh",
      state: "live",
      status: "idle",
      cwd: "/home/dev/work/acme-marketing",
      space: "sp-acme-marketing",
      tab: "tb-mkt-1",
      program: { key: "zsh", name: "zsh", shell: true, agent: false },
      labels: {},
    },
    {
      address: "dev-box-01/shell-infra",
      name: "bash",
      state: "live",
      status: "working",
      cwd: "/home/dev/work/acme-infra",
      space: "dev-box-01/sp-acme-infra",
      tab: "dev-box-01/tb-infra-1",
      program: { key: "bash", name: "bash", shell: true, agent: false },
      labels: {},
    },
  );
  for (const term of env.terminals) {
    if (term.address === "dev-box-01/lead-01") {
      term.space = "dev-box-01/sp-acme-api";
      term.tab = "dev-box-01/tb-api-1";
      term.labels = { ...term.labels, "herdr.space": "sp-acme-api" };
    } else if (term.address === "local/lead-docs") {
      term.space = "sp-acme-web";
      term.tab = "tb-web-1";
      term.labels = { ...term.labels, "herdr.space": "sp-acme-web" };
    }
  }
  for (const ag of env.agents) {
    if (ag.address === "dev-box-01/lead-01") {
      ag.space = "dev-box-01/sp-acme-api";
      ag.tab = "dev-box-01/tb-api-1";
    } else if (ag.address === "local/lead-docs") {
      ag.space = "sp-acme-web";
      ag.tab = "tb-web-1";
    }
  }
  env.panes = [
    { pane: "p-api-1", tab: "dev-box-01/tb-api-1", terminal: "dev-box-01/lead-01" },
    { pane: "p-web-1", tab: "tb-web-1", terminal: "local/lead-docs" },
    { pane: "p-mkt-1", tab: "tb-mkt-1", terminal: "local/shell-mkt" },
    { pane: "p-infra-1", tab: "dev-box-01/tb-infra-1", terminal: "dev-box-01/shell-infra" },
  ];
}

export function buildShot12SpacesQuickLaunch() {
  const env = setupEnv({ viewId: "room", drawerTab: "bead" });
  buildDemoSpacesForShot12(env);
  env.sharedMap.set("team.sidebarGroupBySpace", true);
  env.sharedMap.set("team.otherSpacesExpanded", true);
  env.sharedMap.set("team.lastHarnessByMachine", {
    local: { key: "claude", name: "Claude" },
    "dev-box-01": { key: "pi", name: "Pi" },
  });

  const cx = env.createCx();
  const { view: sbView, state } = createView(env, "sidebar");
  const sbTree = sanitizeTree(sbView.render(cx));
  const stageHtml = renderRoomStage({ env, state, drawerTab: "bead" });

  const spaceEntryIndex = spaceIndexMod.buildSpaceEntryIndex({
    spacesList: env.spaces,
    allTerminals: env.terminals,
    panesList: env.panes,
    connectedMachines: env.machines,
    cards: sbView.client.getFleetIndexes(state, env.agents, env.terminals, env.focused).cards,
  });
  sbView.spacesLauncherOpen = true;
  const popupWrap = spacesLauncherMod.renderSpacesLauncher(sbView, GRAPHITE_THEME, {
    spaceEntryIndex,
    machineFilter: "all",
  });
  const popupContent = sanitizeTree(popupWrap?._props?.content);
  const t = GRAPHITE_THEME;
  const overlayHtml = `
    <div style="position:absolute;left:288px;top:164px;width:348px;border-radius:10px;border:1px solid ${t.border};box-shadow:0 18px 44px rgba(0,0,0,0.68);overflow:hidden;z-index:50;">
      ${renderNodeToHtml(popupContent)}
    </div>
  `;

  return wrapDesktopShell({
    sidebarHtml: renderNodeToHtml(sbTree),
    stageHtml,
    overlayHtml,
    statusRight: "dev-box-01 | acme-api | 9 live terminals | 4 open spaces",
  });
}
