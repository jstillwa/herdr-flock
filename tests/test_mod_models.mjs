import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import {
  resetHerdrTestEnv,
  clientMod,
  tomlMod,
  agentEdMod,
  studioMod,
  configMod,
  TeamMod,
  findById,
  collectText,
  getCallArgs,
  walkElements,
  assertDescriptiveTooltips,
  renderWithGuard,
  makeBaseState,
  createView,
} from "./_mod_test_helpers.mjs";

const modelPickerMod = await import("../herdr/mods/team/views/model_picker.js");

test("1. TeamClient.listHarnessModels invokes team models list --json with optional --harness/--on/--refresh", async () => {
  const env = resetHerdrTestEnv({
    execImpl: async (_cmd, args) => ({
      code: 0,
      stdout: JSON.stringify({
        harness: "pi",
        machine: "gpu-01",
        models: [{ id: "inception/mercury-3", label: "inception/mercury-3", group: "p1", thinking: true }],
        thinking_levels: ["", "off", "low", "high"],
        source: "pi --list-models",
        cached: false,
        updated_at: "2026-01-01T00:00:00Z",
        error: "",
      }),
      stderr: "",
    }),
  });
  const client = new clientMod.TeamClient();
  const res = await client.listHarnessModels("pi", { machine: "gpu-01", refresh: true });
  assert.equal(res.ok, true);
  assert.equal(res.error, "");
  assert.equal(res.data.models[0].id, "inception/mercury-3");
  assert.deepEqual(env.execCalls[0].args, ["models", "list", "--json", "--harness", "pi", "--on", "gpu-01", "--refresh"]);
});

test("2. renderModelDropdown loads models async, filters by search, refreshes, toggles Custom mode, and enforces Popup scroll height > 0", async () => {
  const env = resetHerdrTestEnv();
  const pickerState = modelPickerMod.createModelPickerState("test");
  const modelCalls = [];
  const fakeView = {
    client: {
      listHarnessModels: async (harness, opts) => {
        modelCalls.push({ harness, opts });
        return {
          ok: true,
          error: "",
          data: {
            harness,
            machine: opts.machine || "local",
            models: [
              { id: "claude-opus-4-6", label: "claude-opus-4-6", group: "anthropic", thinking: true },
              { id: "gpt-5.3-codex", label: "gpt-5.3-codex", group: "openai", thinking: true },
            ],
            thinking_levels: ["", "low", "high"],
            source: "cli",
            cached: false,
            updated_at: "2026-01-01T00:00:00Z",
            error: "",
          },
        };
      },
    },
  };
  let selectedVal = "claude-opus-4-6";
  const inputEl = { __isElement: true, tag: "fakeInput", _id: "test-model-input", _children: [], _handlers: {}, _calls: [] };
  const renderOnce = () => renderWithGuard(env, () =>
    modelPickerMod.renderModelDropdown(env.theme, {
      id: "test-model",
      value: selectedVal,
      harness: "pi",
      machine: "local",
      pickerState,
      inputEl,
      view: fakeView,
      onSelect: (v) => { selectedVal = v; },
    }),
  );

  // Closed render -> trigger click opens & spawns discovery
  const closedTree = renderOnce();
  assert.equal(findById(closedTree, "test-model-menu"), null);
  findById(closedTree, "test-model")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(modelCalls.length, 1);
  assert.equal(pickerState.modelMenuOpen, true);

  // Open popup checks: anchor bottom_left, scroll height > 0, search/refresh/custom/items, descriptive tooltips
  const openTree = renderOnce();
  assert.deepEqual(getCallArgs(openTree, "anchor"), ["bottom_left"]);
  const scrollEl = findById(openTree, "test-model-scroll");
  assert.ok(scrollEl, "missing scroll container");
  const hArgs = getCallArgs(scrollEl, "h");
  assert.ok(hArgs && Number(hArgs[0]) > 0, "scroll height must be > 0");
  assert.ok(findById(openTree, "test-model-search"));
  assert.ok(findById(openTree, "test-model-refresh"));
  assert.ok(findById(openTree, "test-model-custom-toggle"));
  assert.ok(findById(openTree, "test-model-item-0"));
  assert.ok(findById(openTree, "test-model-item-1"));
  assertDescriptiveTooltips(openTree, "renderModelDropdown open");

  // Search filter narrows rows
  pickerState.searchInput.set_value("codex");
  pickerState.searchInput._emit("change", {}, env.createCx());
  const filteredTree = renderOnce();
  assert.ok(findById(filteredTree, "test-model-item-0"));
  assert.equal(findById(filteredTree, "test-model-item-1"), null);
  assert.ok(collectText(findById(filteredTree, "test-model-item-0")).includes("gpt-5.3-codex"));

  // Selecting row updates value and closes menu
  findById(filteredTree, "test-model-item-0")._handlers.click({}, env.createCx());
  assert.equal(selectedVal, "gpt-5.3-codex");
  assert.equal(pickerState.modelMenuOpen, false);

  // Refresh button passes force/refresh: true
  const reopenedTrigger = renderOnce();
  findById(reopenedTrigger, "test-model")._handlers.click({}, env.createCx());
  const reopened = renderOnce();
  findById(reopened, "test-model-refresh")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(modelCalls.length, 2);
  assert.equal(modelCalls[1].opts.refresh, true);

  // Custom... toggle switches to customMode and shows Pick from list
  const beforeCustom = renderOnce();
  findById(beforeCustom, "test-model-custom-toggle")._handlers.click({}, env.createCx());
  assert.equal(pickerState.customMode, true);
  assert.equal(pickerState.modelMenuOpen, false);
  const customTree = renderOnce();
  assert.ok(findById(customTree, "test-model-input"));
  const listToggle = findById(customTree, "test-model-list-toggle");
  assert.ok(listToggle);
  assertDescriptiveTooltips(customTree, "renderModelDropdown custom");
  listToggle._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.equal(pickerState.customMode, false);

  // Outside click closes menu
  const openAgain = renderOnce();
  findById(openAgain, "test-model")._handlers.click({}, env.createCx());
  const openMenuTree = renderOnce();
  findById(openMenuTree, "test-model-menu")._handlers.mouse_down_out({}, env.createCx());
  assert.equal(pickerState.modelMenuOpen, false);
});

test("3. renderModelDropdown allowBlank, checking() guard, and monotonic reqSeq stale response guard", async () => {
  const env = resetHerdrTestEnv();
  const pickerState = modelPickerMod.createModelPickerState("blank");
  let resolvers = [];
  const fakeView = {
    client: {
      listHarnessModels: () => new Promise((resolve) => { resolvers.push(resolve); }),
    },
  };
  let chosen = "custom-model";
  const treeClosed = renderWithGuard(env, () =>
    modelPickerMod.renderModelDropdown(env.theme, {
      id: "sum-model",
      value: chosen,
      harness: "pi",
      pickerState,
      inputEl: null,
      allowBlank: true,
      blankLabel: "Inherit Shepherd model (inception/mercury-3)",
      view: fakeView,
      onSelect: (v) => { chosen = v; },
    }),
  );

  // checking() blocks fetch & open
  env.checking = true;
  findById(treeClosed, "sum-model")._handlers.click({}, env.createCx());
  assert.equal(pickerState.modelMenuOpen, false);
  assert.equal(resolvers.length, 0);
  env.checking = false;

  // Monotonic reqSeq drops stale response
  modelPickerMod.ensureHarnessModelsLoaded(fakeView, pickerState, env.createCx(), "pi", "local");
  modelPickerMod.ensureHarnessModelsLoaded(fakeView, pickerState, env.createCx(), "claude", "local");
  await Promise.resolve();
  assert.equal(resolvers.length, 2);
  resolvers[0]({ ok: true, error: "", data: { harness: "pi", models: [{ id: "stale-pi", label: "stale-pi", group: "p", thinking: false }] } });
  await Promise.resolve();
  assert.equal(pickerState.catalogByKey["local:pi"], undefined);
  resolvers[1]({ ok: true, error: "", data: { harness: "claude", models: [{ id: "opus", label: "opus", group: "alias", thinking: true }] } });
  await env.flushSpawns();
  assert.equal(pickerState.catalogByKey["local:claude"].models[0].id, "opus");

  // allowBlank item clears value
  pickerState.modelMenuOpen = true;
  const openBlank = renderWithGuard(env, () =>
    modelPickerMod.renderModelDropdown(env.theme, {
      id: "sum-model",
      value: chosen,
      harness: "claude",
      pickerState,
      inputEl: null,
      allowBlank: true,
      blankLabel: "Inherit Shepherd model (inception/mercury-3)",
      view: fakeView,
      onSelect: (v) => { chosen = v; },
    }),
  );
  const blankRow = findById(openBlank, "sum-model-item-blank");
  assert.ok(blankRow);
  assert.ok(collectText(blankRow).includes("Inherit Shepherd model (inception/mercury-3)"));
  blankRow._handlers.click({}, env.createCx());
  assert.equal(chosen, "");
});

test("4. renderThinkingDropdown lists exact harness thinking levels with computed scroll height > 0", () => {
  const env = resetHerdrTestEnv();
  let open = true;
  let val = "";
  const cases = [
    ["pi", ["default", "off", "minimal", "low", "medium", "high", "xhigh", "max"]],
    ["claude", ["default", "low", "medium", "high", "xhigh", "max"]],
    ["agy", ["default", "low", "medium", "high", "xhigh", "max"]],
    ["codex", ["default", "low", "medium", "high", "xhigh"]],
  ];
  for (const [harness, expected] of cases) {
    const tree = renderWithGuard(env, () =>
      modelPickerMod.renderThinkingDropdown(env.theme, {
        id: "think-dd",
        value: val,
        harness,
        open,
        onOpenChange: (next) => { open = next; },
        onSelect: (next) => { val = next; },
      }),
    );
    const scroll = findById(tree, "think-dd-scroll");
    assert.ok(Number(getCallArgs(scroll, "h")[0]) > 0);
    for (const lbl of expected) {
      assert.ok(findById(tree, `think-dd-item-${lbl}`), `${harness} missing ${lbl}`);
    }
    assertDescriptiveTooltips(tree, `renderThinkingDropdown ${harness}`);
  }
  const codexTree = renderWithGuard(env, () =>
    modelPickerMod.renderThinkingDropdown(env.theme, {
      id: "think-dd",
      value: val,
      harness: "codex",
      open: true,
      onOpenChange: (next) => { open = next; },
      onSelect: (next) => { val = next; },
    }),
  );
  assert.equal(findById(codexTree, "think-dd-item-max"), null);
  findById(codexTree, "think-dd-item-high")._handlers.click({}, env.createCx());
  assert.equal(val, "high");
  assert.equal(open, false);
});

test("5. Agent Editor adopts modelPicker, renderModelDropdown, renderThinkingDropdown, and zero render set_value()", async () => {
  const profiles = [
    {
      slug: "alpha-lead",
      display_name: "Alpha Lead",
      harness: "claude",
      model: "opus",
      thinking: "",
      role: "Lead",
      markdown: "---\nslug: alpha-lead\nname: Alpha Lead\nharness: claude\nmodel: opus\nrole: Lead\n---\n",
    },
  ];
  const env = resetHerdrTestEnv({
    execImpl: async (_cmd, args) => {
      if (args[0] === "models") {
        return {
          code: 0,
          stdout: JSON.stringify({
            harness: args[args.indexOf("--harness") + 1],
            machine: "local",
            models: [{ id: "gpt-5.3-codex", label: "gpt-5.3-codex", group: "gpt", thinking: true }],
            thinking_levels: ["", "low", "medium", "high", "xhigh"],
            source: "cli",
            cached: false,
            updated_at: "2026-01-01T00:00:00Z",
            error: "",
          }),
          stderr: "",
        };
      }
      return { code: 0, stdout: "{}", stderr: "" };
    },
  });
  env.sharedMap.set("team.studioTab", "agents");
  const state = makeBaseState({ agentProfiles: profiles });
  const panelView = createView("panel", {}, state);
  assert.ok(panelView.agentEd.modelPicker, "expected ed.modelPicker initialized in init()");

  renderWithGuard(env, () => studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state));
  await env.flushSpawns();
  const tree1 = renderWithGuard(env, () => studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state));
  assert.ok(findById(tree1, "studio-ed-model"));
  assert.ok(findById(tree1, "studio-ed-thinking"));
  assertDescriptiveTooltips(findById(tree1, "studio-agent-editor"), "Agent Editor form");

  // Switch harness to codex triggers ensureHarnessModelsLoaded
  findById(tree1, "studio-ed-harness-codex")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  assert.ok(env.execCalls.some((c) => c.args.includes("models") && c.args.includes("codex")));

  // Open model dropdown and select gpt-5.3-codex
  const tree2 = renderWithGuard(env, () => studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state));
  findById(tree2, "studio-ed-model")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  const treeOpenModel = renderWithGuard(env, () => studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state));
  findById(treeOpenModel, "studio-ed-model-item-0")._handlers.click({}, env.createCx());
  assert.equal(panelView.agentEd.modelVal, "gpt-5.3-codex");
  assert.equal(panelView.agentEd.modelInput.value(), "gpt-5.3-codex");

  // Open thinking dropdown and select high
  const tree3 = renderWithGuard(env, () => studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state));
  findById(tree3, "studio-ed-thinking")._handlers.click({}, env.createCx());
  const treeOpenThink = renderWithGuard(env, () => studioMod.renderAgentsStudio(panelView, env.createCx(), env.theme, state));
  findById(treeOpenThink, "studio-ed-thinking-item-high")._handlers.click({}, env.createCx());
  assert.equal(panelView.agentEd.thinking, "high");
  assert.equal(agentEdMod.buildProfileDataFromEditor(panelView.agentEd).model, "gpt-5.3-codex");
  assert.equal(agentEdMod.buildProfileDataFromEditor(panelView.agentEd).thinking, "high");
});

test("6. Config Shepherd & Summary cards adopt model & thinking dropdowns with zero render set_value() and descriptive tooltips", async () => {
  const env = resetHerdrTestEnv({
    machines: [{ name: "gpu-01", layout: "ready" }],
    execImpl: async (_cmd, args) => {
      if (args[0] === "models") {
        return {
          code: 0,
          stdout: JSON.stringify({
            harness: args[args.indexOf("--harness") + 1],
            machine: "local",
            models: [{ id: "inception/mercury-3", label: "inception/mercury-3", group: "p", thinking: true }],
            thinking_levels: ["", "low", "high"],
            source: "cli",
            cached: false,
            updated_at: "2026-01-01T00:00:00Z",
            error: "",
          }),
          stderr: "",
        };
      }
      return { code: 0, stdout: "{}", stderr: "" };
    },
  });
  const state = makeBaseState({
    config: {
      ...tomlMod.defaultConfig(),
      summary: { enabled: true, api_url: "https://llm.example.com/v1/chat/completions", model: "", api_key_file: "", api_key_env: "SUMMARY_KEY", auth_provider: "", max_turns: 3, timeout_sec: 25 },
    },
  });
  const panelView = createView("panel", {}, state);
  assert.ok(panelView.cfg.shepherdModelPicker);
  assert.ok(panelView.cfg.summaryModelPicker);

  const cfgTree = renderWithGuard(env, () => configMod.renderConfig(panelView, env.createCx(), env.theme, state));
  assert.ok(findById(cfgTree, "cfg-shepherd-model"));
  assert.ok(findById(cfgTree, "cfg-shepherd-thinking"));
  assert.ok(findById(cfgTree, "cfg-summary-model"));
  assertDescriptiveTooltips(findById(cfgTree, "config-card-shepherd"), "Shepherd card");
  assertDescriptiveTooltips(findById(cfgTree, "cfg-summary-card"), "Summary card");

  // Open summary model dropdown -> blank inherit row present
  findById(cfgTree, "cfg-summary-model")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  const cfgOpenSum = renderWithGuard(env, () => configMod.renderConfig(panelView, env.createCx(), env.theme, state));
  const blankRow = findById(cfgOpenSum, "cfg-summary-model-item-blank");
  assert.ok(blankRow);
  assert.ok(collectText(blankRow).includes("Inherit Shepherd model (inception/mercury-3)"));

  // Select model then clear back to blank
  findById(cfgOpenSum, "cfg-summary-model-item-0")._handlers.click({}, env.createCx());
  assert.equal(panelView.cfg.summaryModelVal, "inception/mercury-3");
  assert.equal(panelView.cfg.summaryDirty, true);
  findById(cfgOpenSum, "cfg-summary-model")._handlers.click({}, env.createCx());
  const cfgOpenSum2 = renderWithGuard(env, () => configMod.renderConfig(panelView, env.createCx(), env.theme, state));
  findById(cfgOpenSum2, "cfg-summary-model-item-blank")._handlers.click({}, env.createCx());
  assert.equal(panelView.cfg.summaryModelVal, "");
});

test("7. renderModelDropdown displays refresh error banner even when cached models are present", async () => {
  const env = resetHerdrTestEnv();
  const pickerState = modelPickerMod.createModelPickerState("err-cached");
  let failRefresh = false;
  const fakeView = {
    client: {
      listHarnessModels: async () => {
        if (failRefresh) {
          return { ok: false, error: "refresh timed out", data: null };
        }
        return {
          ok: true,
          error: "",
          data: {
            harness: "pi",
            machine: "local",
            models: [{ id: "inception/mercury-3", label: "inception/mercury-3", group: "p", thinking: true }],
          },
        };
      },
    },
  };
  const renderOnce = () => renderWithGuard(env, () =>
    modelPickerMod.renderModelDropdown(env.theme, {
      id: "err-model",
      value: "inception/mercury-3",
      harness: "pi",
      machine: "local",
      pickerState,
      inputEl: null,
      view: fakeView,
    }),
  );

  // Initial load succeeds and caches 1 model
  const closed = renderOnce();
  findById(closed, "err-model")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  const okTree = renderOnce();
  assert.ok(findById(okTree, "err-model-item-0"));
  assert.equal(findById(okTree, "err-model-error"), null);

  // Failing refresh keeps cached model rows AND shows error banner
  failRefresh = true;
  findById(okTree, "err-model-refresh")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  const errTree = renderOnce();
  assert.ok(findById(errTree, "err-model-item-0"), "cached model should remain visible");
  const errBanner = findById(errTree, "err-model-error");
  assert.ok(errBanner, "refresh error banner must be visible even with cached models");
  assert.match(collectText(errBanner).join(" "), /refresh timed out/);

  // Subsequent successful refresh clears the error banner
  failRefresh = false;
  findById(errTree, "err-model-refresh")._handlers.click({}, env.createCx());
  await env.flushSpawns();
  const recoveredTree = renderOnce();
  assert.equal(findById(recoveredTree, "err-model-error"), null);
});

test("listHarnessModels passes --on local explicitly and normalizeModelMachine keeps default vs local distinct (F-014)", async () => {
  const env = resetHerdrTestEnv({
    execImpl: async () => ({
      code: 0,
      stdout: JSON.stringify({ harness: "pi", models: [] }),
      stderr: "",
    }),
  });
  const client = new clientMod.TeamClient();
  client.state.identityContext = {
    ownMachine: "core:local-1",
    machines: { "core:local-1": { id: "local-1", alias: "local", isLocal: true } },
    aliases: { local: "core:local-1" },
  };
  await client.listHarnessModels("pi", { machine: "local" });
  await client.listHarnessModels("pi", { machine: "core:local-1" });
  await client.listHarnessModels("pi", { machine: "default" });
  await client.listHarnessModels("pi", {});

  assert.deepEqual(env.execCalls[0].args, ["models", "list", "--json", "--harness", "pi", "--on", "local"]);
  assert.deepEqual(env.execCalls[1].args, ["models", "list", "--json", "--harness", "pi", "--on", "local"]);
  assert.deepEqual(env.execCalls[2].args, ["models", "list", "--json", "--harness", "pi"]);
  assert.deepEqual(env.execCalls[3].args, ["models", "list", "--json", "--harness", "pi"]);

  assert.equal(modelPickerMod.normalizeModelMachine(""), "default");
  assert.equal(modelPickerMod.normalizeModelMachine("default"), "default");
  assert.equal(modelPickerMod.normalizeModelMachine("local"), "local");
  assert.notEqual(
    modelPickerMod.normalizeModelMachine("local"),
    modelPickerMod.normalizeModelMachine("default"),
  );
});
