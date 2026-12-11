import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

import { resetHerdrTestEnv } from "./_herdr_loader.mjs";

const mainMod = await import("../herdr/mods/team/main.js");
const helpersMod = await import("../herdr/mods/team/views/helpers.js");
const TeamMod = mainMod.default;

const CORE_A = "core:A-local-1";
const CORE_B = "core:B-remote-2";

function makeIdentityCtx(remoteAlias = "remote-box") {
  return helpersMod.buildIdentityContext(
    { core: { id: "A-local-1", name: "mac-local" } },
    { machines: [{ id: "B-remote-2", name: remoteAlias, state: "connected" }] },
  );
}

function makeIdentityHcImpl(lsHandler, opts = {}) {
  const remoteAlias = opts.remoteAlias || "remote-box";
  return async (args) => {
    if (args?.[0] === "server" && args?.[1] === "status") {
      if (opts.failStatus) return { code: 1, stdout: "", stderr: "hc daemon offline" };
      return {
        code: 0,
        stdout: JSON.stringify(opts.serverStatus ?? { core: { id: "A-local-1", name: "mac-local" } }),
        stderr: "",
      };
    }
    if (args?.[0] === "machine" && args?.[1] === "ls") {
      return {
        code: 0,
        stdout: JSON.stringify(
          opts.machineLs ?? { machines: [{ id: "B-remote-2", name: remoteAlias, state: "connected" }] },
        ),
        stderr: "",
      };
    }
    if (args?.[0] === "ls") {
      return lsHandler(args);
    }
    return { code: 0, stdout: "", stderr: "" };
  };
}

function createSidebarView(clientStateOverrides = null) {
  const env = globalThis.__HERDR_TEST_ENV__;
  const prevChecking = env.checking;
  const prevProps = env.props;
  env.checking = true;
  env.props = { role: "sidebar" };
  const view = new TeamMod();
  view.init(env.props, env.createCx());
  env.checking = prevChecking;
  env.props = prevProps;
  view.client.configLoaded = true;
  view.client.hubToken = "tok";
  view.client.identityLoadedAt = Date.now();
  if (clientStateOverrides) {
    Object.assign(view.client.state, clientStateOverrides);
    view.client.snapshot = () => ({
      ...view.client.state,
      config: {
        ...view.client.config,
        worktree_roots: { ...(view.client.config.worktree_roots || {}) },
        repos: { ...(view.client.config.repos || {}) },
      },
    });
  }
  return view;
}

function withMockFetch(fn) {
  const fetchCalls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    fetchCalls.push({
      url,
      method: init?.method || "GET",
      body: init?.body ? JSON.parse(init.body) : null,
    });
    return { ok: true, status: 200, text: async () => JSON.stringify({ checked: 1 }) };
  };
  return Promise.resolve()
    .then(() => fn(fetchCalls))
    .finally(() => {
      globalThis.fetch = origFetch;
    });
}

test("new run younger than 60s missing from terminals() cache triggers no hc or POST", async () => {
  const env = resetHerdrTestEnv({
    terminals: [{ address: "t1", state: "live" }],
  });
  const sbView = createSidebarView({
    hubOnline: true,
    identityStatus: "ready",
    identityContext: makeIdentityCtx(),
    runs: [
      {
        id: "run-young-17s",
        machine: CORE_A,
        terminal: `${CORE_A}/t2j`,
        status: "running",
        started_at: new Date(Date.now() - 17000).toISOString(),
      },
    ],
  });

  await withMockFetch(async (fetchCalls) => {
    sbView.maybeAutoReconcileLocal(env.createCx());
    await env.flushSpawns();
    assert.equal(env.hcCalls.length, 0);
    assert.equal(fetchCalls.length, 0);
  });
});

test("run with empty terminal address triggers no POST even when older than 60s", async () => {
  const env = resetHerdrTestEnv({
    terminals: [{ address: "t1", state: "live" }],
  });
  const sbView = createSidebarView({
    hubOnline: true,
    identityStatus: "ready",
    identityContext: makeIdentityCtx(),
    runs: [
      {
        id: "run-empty-term",
        machine: CORE_A,
        terminal: "   ",
        status: "starting",
        started_at: new Date(Date.now() - 120000).toISOString(),
      },
    ],
  });

  await withMockFetch(async (fetchCalls) => {
    sbView.maybeAutoReconcileLocal(env.createCx());
    await env.flushSpawns();
    assert.equal(env.hcCalls.length, 0);
    assert.equal(fetchCalls.length, 0);
  });
});

test("empty terminals() cache never triggers POST", async () => {
  const env = resetHerdrTestEnv({
    terminals: [],
  });
  const sbView = createSidebarView({
    hubOnline: true,
    identityStatus: "ready",
    identityContext: makeIdentityCtx(),
    runs: [
      {
        id: "run-old-empty-cache",
        machine: CORE_A,
        terminal: `${CORE_A}/t99`,
        status: "running",
        started_at: new Date(Date.now() - 120000).toISOString(),
      },
    ],
  });

  await withMockFetch(async (fetchCalls) => {
    sbView.maybeAutoReconcileLocal(env.createCx());
    await env.flushSpawns();
    assert.equal(env.hcCalls.length, 0);
    assert.equal(fetchCalls.length, 0);
  });
});

test("older exited run posts fresh local canonical snapshot including young run present in hc ls", async () => {
  const env = resetHerdrTestEnv({
    terminals: [{ address: "local/t99", state: "finished", exit_code: 1 }],
    hcImpl: makeIdentityHcImpl(async (args) => {
      assert.deepEqual(args, ["ls", "--json"]);
      return {
        code: 0,
        stdout: JSON.stringify({
          machines: [{ name: "remote-box", state: "connected" }],
          terminals: [
            { address: "t99", state: "finished", exit_code: 1 },
            { address: "t2j", state: "live", status: "working" },
            { address: "remote-box/t5", state: "live", status: "idle" },
          ],
        }),
        stderr: "",
      };
    }),
  });
  const sbView = createSidebarView({
    hubOnline: true,
    identityStatus: "ready",
    identityContext: makeIdentityCtx(),
    runs: [
      {
        id: "run-old-exited",
        machine: CORE_A,
        terminal: `${CORE_A}/t99`,
        status: "running",
        started_at: new Date(Date.now() - 120000).toISOString(),
      },
      {
        id: "run-young-17s",
        machine: CORE_A,
        terminal: `${CORE_A}/t2j`,
        status: "running",
        started_at: new Date(Date.now() - 17000).toISOString(),
      },
    ],
  });

  await withMockFetch(async (fetchCalls) => {
    sbView.maybeAutoReconcileLocal(env.createCx());
    await env.flushSpawns();
    assert.equal(env.hcCalls.filter((c) => c.args[0] === "ls").length, 1);
    assert.equal(fetchCalls.length, 1);
    assert.match(fetchCalls[0].url, /\/reconcile$/);
    assert.equal(fetchCalls[0].body.identity_version, 1);
    assert.equal(fetchCalls[0].body.observer_machine, CORE_A);
    assert.equal(fetchCalls[0].body.local_machine, CORE_A);
    assert.ok(typeof fetchCalls[0].body.captured_at === "string" && fetchCalls[0].body.captured_at.length > 0);
    assert.deepEqual(fetchCalls[0].body.complete_machines, [CORE_A]);
    assert.deepEqual(
      fetchCalls[0].body.terminals.map((t) => ({ address: t.address, machine: t.machine })),
      [
        { address: `${CORE_A}/t99`, machine: CORE_A },
        { address: `${CORE_A}/t2j`, machine: CORE_A },
      ],
    );
    assert.deepEqual(fetchCalls[0].body.machines, []);
    assert.equal(sbView.autoReconciling, false);
  });
});

test("older exited run does NOT post when fresh hc ls still omits a young addressed local run", async () => {
  const env = resetHerdrTestEnv({
    terminals: [{ address: "local/t99", state: "finished", exit_code: 1 }],
    hcImpl: makeIdentityHcImpl(async () => ({
      code: 0,
      stdout: JSON.stringify({
        machines: [],
        terminals: [{ address: "t99", state: "finished", exit_code: 1 }],
      }),
      stderr: "",
    })),
  });
  const sbView = createSidebarView({
    hubOnline: true,
    identityStatus: "ready",
    identityContext: makeIdentityCtx(),
    runs: [
      {
        id: "run-old-exited",
        machine: CORE_A,
        terminal: `${CORE_A}/t99`,
        status: "running",
        started_at: new Date(Date.now() - 120000).toISOString(),
      },
      {
        id: "run-young-17s",
        machine: CORE_A,
        terminal: `${CORE_A}/t2j`,
        status: "running",
        started_at: new Date(Date.now() - 17000).toISOString(),
      },
    ],
  });

  await withMockFetch(async (fetchCalls) => {
    sbView.maybeAutoReconcileLocal(env.createCx());
    await env.flushSpawns();
    assert.equal(env.hcCalls.filter((c) => c.args[0] === "ls").length, 1);
    assert.equal(fetchCalls.length, 0);
    assert.equal(sbView.autoReconciling, false);
  });
});

test("stale cache saying older run is missing does NOT post when fresh hc ls shows it live", async () => {
  const env = resetHerdrTestEnv({
    terminals: [{ address: "t1", state: "live" }],
    hcImpl: makeIdentityHcImpl(async () => ({
      code: 0,
      stdout: JSON.stringify({
        machines: [],
        terminals: [
          { address: "t1", state: "live" },
          { address: "t99", state: "live" },
        ],
      }),
      stderr: "",
    })),
  });
  const sbView = createSidebarView({
    hubOnline: true,
    identityStatus: "ready",
    identityContext: makeIdentityCtx(),
    runs: [
      {
        id: "run-old-live-in-hc",
        machine: CORE_A,
        terminal: `${CORE_A}/t99`,
        status: "running",
        started_at: new Date(Date.now() - 120000).toISOString(),
      },
    ],
  });

  await withMockFetch(async (fetchCalls) => {
    sbView.maybeAutoReconcileLocal(env.createCx());
    await env.flushSpawns();
    assert.equal(env.hcCalls.filter((c) => c.args[0] === "ls").length, 1);
    assert.equal(fetchCalls.length, 0);
    assert.equal(sbView.autoReconciling, false);
  });
});

test("hc failure or empty local terminals in hc ls never posts to /reconcile", async () => {
  const envFail = resetHerdrTestEnv({
    terminals: [{ address: "local/t99", state: "finished" }],
    hcImpl: makeIdentityHcImpl(async () => ({ code: 1, stdout: "", stderr: "hc down" })),
  });
  const viewFail = createSidebarView({
    hubOnline: true,
    identityStatus: "ready",
    identityContext: makeIdentityCtx(),
    runs: [
      {
        id: "run-old",
        machine: CORE_A,
        terminal: `${CORE_A}/t99`,
        status: "running",
        started_at: new Date(Date.now() - 120000).toISOString(),
      },
    ],
  });

  await withMockFetch(async (fetchCalls) => {
    viewFail.maybeAutoReconcileLocal(envFail.createCx());
    await envFail.flushSpawns();
    assert.equal(fetchCalls.length, 0);
    assert.equal(viewFail.autoReconciling, false);
  });

  const envRemoteOnly = resetHerdrTestEnv({
    terminals: [{ address: "local/t99", state: "finished" }],
    hcImpl: makeIdentityHcImpl(async () => ({
      code: 0,
      stdout: JSON.stringify({
        machines: [{ name: "remote-box", state: "connected" }],
        terminals: [{ address: "remote-box/t5", state: "live" }],
      }),
      stderr: "",
    })),
  });
  const viewRemoteOnly = createSidebarView({
    hubOnline: true,
    identityStatus: "ready",
    identityContext: makeIdentityCtx(),
    runs: [
      {
        id: "run-old",
        machine: CORE_A,
        terminal: `${CORE_A}/t99`,
        status: "running",
        started_at: new Date(Date.now() - 120000).toISOString(),
      },
    ],
  });

  await withMockFetch(async (fetchCalls) => {
    viewRemoteOnly.maybeAutoReconcileLocal(envRemoteOnly.createCx());
    await envRemoteOnly.flushSpawns();
    assert.equal(fetchCalls.length, 0);
    assert.equal(viewRemoteOnly.autoReconciling, false);
  });
});

test("foreign canonical runs, legacy local runs, and failed discovery never trigger auto-reconcile POST", async () => {
  const env = resetHerdrTestEnv({
    terminals: [{ address: "t1", state: "live" }],
    hcImpl: makeIdentityHcImpl(async () => ({
      code: 0,
      stdout: JSON.stringify({ machines: [], terminals: [{ address: "t1", state: "live" }] }),
      stderr: "",
    })),
  });
  const sbView = createSidebarView({
    hubOnline: true,
    identityStatus: "ready",
    identityContext: makeIdentityCtx(),
    runs: [
      {
        id: "run-foreign",
        machine: CORE_B,
        terminal: `${CORE_B}/t99`,
        status: "running",
        started_at: new Date(Date.now() - 120000).toISOString(),
      },
      {
        id: "run-legacy-local",
        machine: "local",
        terminal: "local/t99",
        status: "running",
        started_at: new Date(Date.now() - 120000).toISOString(),
      },
      {
        id: "run-unresolved",
        machine: CORE_A,
        terminal: `${CORE_A}/t99`,
        identity_state: "unresolved",
        status: "running",
        started_at: new Date(Date.now() - 120000).toISOString(),
      },
    ],
  });

  await withMockFetch(async (fetchCalls) => {
    sbView.maybeAutoReconcileLocal(env.createCx());
    await env.flushSpawns();
    assert.equal(env.hcCalls.length, 0);
    assert.equal(fetchCalls.length, 0);
  });

  // Discovery failure disables auto-reconcile even for own canonical run
  const envNoId = resetHerdrTestEnv({
    terminals: [{ address: "t1", state: "live" }],
    hcImpl: makeIdentityHcImpl(async () => ({ code: 0, stdout: "{}", stderr: "" }), { failStatus: true }),
  });
  const noIdView = createSidebarView({
    hubOnline: true,
    identityStatus: "unavailable",
    identityError: "hc daemon offline",
    identityContext: null,
    runs: [
      {
        id: "run-own-missing-id",
        machine: CORE_A,
        terminal: `${CORE_A}/t99`,
        status: "running",
        started_at: new Date(Date.now() - 120000).toISOString(),
      },
    ],
  });
  await withMockFetch(async (fetchCalls) => {
    noIdView.maybeAutoReconcileLocal(envNoId.createCx());
    await envNoId.flushSpawns();
    assert.equal(fetchCalls.length, 0);
  });
});

test("reconcileSnapshot and triggerReconcile never post empty terminals and honor asyncCx.sleep timeout", async () => {
  const env = resetHerdrTestEnv({
    terminals: [{ address: "local/t99", state: "finished" }],
    hcImpl: makeIdentityHcImpl(async () => ({
      code: 0,
      stdout: JSON.stringify({ terminals: [{ address: "t99", state: "finished" }] }),
      stderr: "",
    })),
  });
  const sbView = createSidebarView({
    hubOnline: true,
    identityStatus: "ready",
    identityContext: makeIdentityCtx(),
    runs: [
      {
        id: "run-old",
        machine: CORE_A,
        terminal: `${CORE_A}/t99`,
        status: "running",
        started_at: new Date(Date.now() - 120000).toISOString(),
      },
    ],
  });

  await withMockFetch(async (fetchCalls) => {
    assert.equal(await sbView.client.reconcileSnapshot([], [], { completeMachines: [CORE_A] }), null);
    assert.equal(await sbView.client.reconcileSnapshot(null, [], { completeMachines: [CORE_A] }), null);
    assert.equal(fetchCalls.length, 0);
  });

  // triggerReconcile with empty hc output skips POST
  env.hcImpl = makeIdentityHcImpl(async () => ({ code: 0, stdout: JSON.stringify({ terminals: [] }), stderr: "" }));
  await withMockFetch(async (fetchCalls) => {
    assert.equal(await sbView.client.triggerReconcile(), null);
    assert.equal(fetchCalls.length, 0);
  });

  // Hung fetch times out cleanly via asyncCx.sleep even when global setTimeout throws
  env.hcImpl = makeIdentityHcImpl(async () => ({
    code: 0,
    stdout: JSON.stringify({ terminals: [{ address: "t99", state: "finished" }] }),
    stderr: "",
  }));
  const origSetTimeout = globalThis.setTimeout;
  const origFetch = globalThis.fetch;
  globalThis.setTimeout = () => {
    throw new Error("setTimeout is not available in the shell");
  };
  globalThis.fetch = () => new Promise(() => {});
  try {
    let sleepCalls = 0;
    const cx = env.createCx();
    const origSpawn = cx.spawn;
    cx.spawn = (fn) =>
      origSpawn((asyncCx) => {
        asyncCx.sleep = () => {
          sleepCalls += 1;
          return Promise.resolve();
        };
        return fn(asyncCx);
      });
    sbView.maybeAutoReconcileLocal(cx);
    await env.flushSpawns();
    assert.ok(sleepCalls >= 1, "expected asyncCx.sleep to be invoked");
    assert.equal(sbView.autoReconciling, false);

    await assert.rejects(
      () => sbView.client.triggerReconcile({ sleep: () => Promise.resolve(), timeoutMs: 25 }),
      /timed out after 25ms/,
    );
  } finally {
    globalThis.setTimeout = origSetTimeout;
    globalThis.fetch = origFetch;
  }
});

test("live local run with stale lease heartbeat triggers auto-reconcile renewal", async () => {
  const env = resetHerdrTestEnv({
    terminals: [{ address: "t1", state: "live", status: "working", turn: 2 }],
    hcImpl: makeIdentityHcImpl(async () => ({
      code: 0,
      stdout: JSON.stringify({
        machines: [],
        terminals: [{ address: "t1", state: "live", status: "working", turn: 2 }],
      }),
      stderr: "",
    })),
  });
  const now = Date.now();
  const sbView = createSidebarView({
    hubOnline: true,
    identityStatus: "ready",
    identityContext: makeIdentityCtx(),
    runs: [
      {
        id: "run-live-lease",
        bead_id: "bd-lease-1",
        machine: CORE_A,
        terminal: `${CORE_A}/t1`,
        status: "running",
        started_at: new Date(now - 180000).toISOString(),
      },
    ],
    leases: [
      {
        bead_id: "bd-lease-1",
        run_id: "run-live-lease",
        agent: "coder",
        status: "active",
        lease_sec: 300,
        heartbeat: new Date(now - 150000).toISOString(),
        expires_at: new Date(now + 150000).toISOString(),
      },
    ],
  });

  await withMockFetch(async (fetchCalls) => {
    sbView.maybeAutoReconcileLocal(env.createCx());
    await env.flushSpawns();
    assert.equal(fetchCalls.length, 1);
    assert.match(fetchCalls[0].url, /\/reconcile$/);
    assert.equal(fetchCalls[0].body.terminals[0].address, `${CORE_A}/t1`);
  });
});
