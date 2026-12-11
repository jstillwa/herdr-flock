import { renderNodeToHtml, wrapDesktopShell } from "../renderer.mjs";
import { sanitizeTree } from "../sanitize.mjs";
import { createView, setupEnv } from "./env.mjs";

export function buildShot5AgentsStudio() {
  const env = setupEnv({ viewId: "agents" });
  env.sharedMap.set("team.studioTab", "agents");
  const cx = env.createCx();
  const { view: sbView, state } = createView(env, "sidebar");
  const sbTree = sanitizeTree(sbView.render(cx));

  const { view: studioView } = createView(env, "panel", {}, state);
  const coder = state.agentProfiles.find((p) => p.slug === "coder");
  const ed = studioView.agentEd;
  studioView.studio.selectedAgentSlug = "coder";
  ed.hasLoadedProfile = true;
  ed.isNew = false;
  ed.slug = "coder";
  ed.harness = coder.harness;
  ed.thinking = coder.thinking;
  ed.defaultMachine = "dev-box-01";
  ed.keepWorktree = coder.keep_worktree;
  ed.bypassPermissions = true;
  ed.groups = { read: true, edit: true, command: true, mcp: false };
  ed.slugVal = "coder";
  ed.displayNameVal = coder.display_name;
  ed.folderVal = coder.folder || "";
  ed.modelVal = coder.model;
  ed.roleVal = coder.role;
  ed.maxHopsVal = "20";
  ed.descriptionVal = coder.description;
  ed.whenToUseVal = coder.when_to_use;
  ed.roleDefVal = coder.role_definition;
  ed.bodyVal = coder.body;
  ed.customInstrVal = coder.custom_instructions;
  ed.displayNameInput.set_value(coder.display_name);
  ed.folderInput.set_value(coder.folder || "");
  ed.modelInput.set_value(coder.model);
  ed.roleInput.set_value(coder.role);
  ed.maxHopsInput.set_value("20");
  ed.descriptionInput.set_value(coder.description);
  ed.whenToUseInput.set_value(coder.when_to_use);
  ed.roleDefInput.set_value(coder.role_definition);
  ed.bodyInput.set_value(coder.body);
  ed.customInstrInput.set_value(coder.custom_instructions);

  const studioTree = sanitizeTree(studioView.render(cx), { highlightMachine: "dev-box-01" });

  return wrapDesktopShell({
    sidebarHtml: renderNodeToHtml(sbTree),
    stageHtml: renderNodeToHtml(studioTree),
  });
}

export function buildShot7Config() {
  const env = setupEnv({ viewId: "config" });
  const cx = env.createCx();
  const { view: sbView, state } = createView(env, "sidebar");
  const sbTree = sanitizeTree(sbView.render(cx));

  const { view: cfgView } = createView(env, "panel", {}, state);
  const cfg = cfgView.cfg;
  const sh = state.config.shepherd;
  cfg.bdUrl = state.config.bd_url;
  cfg.hubUrl = state.config.hub_url;
  cfg.defaultMachine = "dev-box-01";
  cfg.defaultRepo = state.config.default_repo;
  cfg.maxConcurrent = "8";
  cfg.idleWatchdog = "60";
  const wtRoots = state.config.worktree_roots || {};
  const wtEntries = [
    ["local", wtRoots.local || "~/.herdr/worktrees"],
    ["dev-box-01", wtRoots["dev-box-01"] || "/home/dev/work/.herdr-worktrees"],
  ];
  for (const [m, val] of wtEntries) {
    let entry = cfg.wtInputs.get(m);
    if (!entry) {
      entry = {
        val,
        focused: false,
        input: env.__makeTextState("input", {
          placeholder: m === "local" ? "~/.herdr/worktrees" : "/path/to/worktrees",
          value: val,
        }),
      };
      cfg.wtInputs.set(m, entry);
    } else {
      entry.val = val;
      entry.input.set_value(val);
    }
    cfg.wtValues[m] = val;
  }
  cfg.shepherdHarness = sh.harness;
  cfg.shepherdModelVal = sh.model;
  cfg.shepherdThinking = sh.thinking;
  cfg.shepherdMachine = sh.machine;
  cfg.shepherdBypass = Boolean(sh.bypass_permissions);
  cfg.shepherdPromptVal = sh.custom_prompt;

  const sum = state.config.summary;
  cfg.summaryEnabled = Boolean(sum.enabled);
  cfg.summaryApiKeyStatus = sum.api_key_status || "loaded";
  cfg.summaryApiKeyStatusDigest = JSON.stringify([
    cfg.summaryEnabled,
    sum.api_url,
    sum.model,
    sum.api_key_file,
    sum.api_key_env,
    sum.auth_provider,
    sum.max_turns,
  ]);
  cfg.summaryApiUrlVal = sum.api_url;
  cfg.summaryModelVal = sum.model;
  cfg.summaryAuthProviderVal = sum.auth_provider;
  cfg.summaryApiKeyFileVal = sum.api_key_file;
  cfg.summaryApiKeyEnvVal = sum.api_key_env;
  cfg.summaryMaxTurnsVal = String(sum.max_turns);
  cfg.summaryHydratedDigest = JSON.stringify([
    cfg.summaryEnabled,
    sum.api_url,
    sum.model,
    sum.api_key_file,
    sum.api_key_env,
    sum.auth_provider,
    sum.max_turns,
    cfg.summaryApiKeyStatus,
  ]);

  cfg.rosterPath = "/home/dev/work/acme-roster";
  cfg.rosterProjects = "acme-api,acme-web";
  cfg.rosterMachine = "dev-box-01";
  cfg.shepherdHydratedDigest = JSON.stringify([
    sh.harness,
    sh.model,
    sh.thinking,
    sh.machine,
    sh.bypass_permissions,
    sh.custom_prompt,
  ]);
  cfg.hydratedDigest = JSON.stringify([
    state.config.bd_url,
    state.config.hub_url,
    state.config.default_machine,
    state.config.default_repo,
    state.config.worktree_root,
    wtEntries.map(([m]) => [m, wtRoots[m] || ""]),
    8,
    60,
    sh.harness,
    sh.model,
    sh.thinking,
    sh.machine,
    sh.bypass_permissions,
    sh.custom_prompt,
    cfg.summaryHydratedDigest,
  ]);

  cfg.bdUrlInput.set_value(cfg.bdUrl);
  cfg.hubUrlInput.set_value(cfg.hubUrl);
  cfg.defaultRepoInput.set_value(cfg.defaultRepo);
  cfg.maxConcurrentInput.set_value(cfg.maxConcurrent);
  cfg.idleWatchdogInput.set_value(cfg.idleWatchdog);
  cfg.shepherdModelInput.set_value(cfg.shepherdModelVal);
  cfg.shepherdPromptInput.set_value(cfg.shepherdPromptVal);
  cfg.summaryApiUrlInput.set_value(cfg.summaryApiUrlVal);
  cfg.summaryModelInput.set_value(cfg.summaryModelVal);
  cfg.summaryAuthProviderInput.set_value(cfg.summaryAuthProviderVal);
  cfg.summaryApiKeyFileInput.set_value(cfg.summaryApiKeyFileVal);
  cfg.summaryApiKeyEnvInput.set_value(cfg.summaryApiKeyEnvVal);
  cfg.summaryMaxTurnsInput.set_value(cfg.summaryMaxTurnsVal);
  cfg.rosterPathInput.set_value(cfg.rosterPath);
  cfg.rosterProjectsInput.set_value(cfg.rosterProjects);

  const cfgTree = sanitizeTree(cfgView.render(cx), { highlightMachine: "dev-box-01" });

  // Scroll #config-scroll cleanly to the top of the Shepherd Assistant card with zero chopped partial card above it.
  const extraScript = `<script>
    const sc = document.getElementById("config-scroll");
    const shCard = document.getElementById("config-card-shepherd");
    if (sc && shCard) {
      sc.scrollTop = Math.max(0, shCard.offsetTop - sc.offsetTop - 11);
    }
  </script>`;

  return wrapDesktopShell({
    sidebarHtml: renderNodeToHtml(sbTree),
    stageHtml: renderNodeToHtml(cfgTree),
    extraScript,
  });
}

export function buildShot10Automations() {
  const env = setupEnv({ viewId: "automations", project: "acme-api" });
  const cx = env.createCx();
  const { view: sbView, state } = createView(env, "sidebar");
  const sbTree = sanitizeTree(sbView.render(cx));

  const { view: autoView } = createView(env, "panel", {}, state);
  const triage = state.automations.find((a) => a.id === "auto-triage");
  const st = autoView.auto;
  st.selectedKind = "schedule";
  st.selectedId = triage.id;
  st.hasLoaded = true;
  st.isNew = false;
  st.dirty = false;
  st.rightTab = "settings";
  st.schedEnabled = true;
  st.schedKind = triage.schedule_kind;
  st.target.mode = triage.target_mode;
  st.target.agent = triage.agent;
  st.target.machine = triage.machine;
  st.target.bypass = false;
  st.nameVal = triage.name;
  st.specVal = triage.schedule_spec;
  st.intervalVal = String(triage.interval_sec);
  st.tzVal = triage.timezone;
  st.target.projectVal = triage.project;
  st.target.repoVal = triage.repo;
  st.promptVal = triage.prompt;
  st.lastLoadedDigest = JSON.stringify(triage);

  st.nameInput.set_value(st.nameVal);
  st.specInput.set_value(st.specVal);
  st.intervalInput.set_value(st.intervalVal);
  st.tzInput.set_value(st.tzVal);
  st.target.projectInput.set_value(st.target.projectVal);
  st.target.repoInput.set_value(st.target.repoVal);
  st.promptInput.set_value(st.promptVal);

  const autoTree = sanitizeTree(autoView.render(cx), { highlightMachine: "dev-box-01" });

  return wrapDesktopShell({
    sidebarHtml: renderNodeToHtml(sbTree),
    stageHtml: renderNodeToHtml(autoTree),
  });
}
