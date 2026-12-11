import test from "node:test";
import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { promisify } from "node:util";

import {
  nativeSetTimeout,
  resetHerdrTestEnv,
  loadGpuiKitElementMethods,
} from "./_herdr_loader.mjs";
import { findById, gpuiBaseMod } from "./_mod_test_helpers.mjs";

const execFileAsync = promisify(execFile);

const herdrMod = await import("herdr");
const gpuiKitMod = await import("gpui-kit");

test("1. Popup content is present in _children only when open and never duplicates on replace", () => {
  resetHerdrTestEnv({ validateElementMethods: false });
  const { div } = gpuiKitMod;
  const { Popup, Popover } = gpuiBaseMod;

  const trigger = div().id("dd-trigger").child("Open");
  const menu = div().id("dd-menu").child(div().id("dd-item").child("Pick"));

  // Closed via .when(false, ...)
  const closedPopup = Popup.new("dd-popup", trigger)
    .anchor("bottom_left")
    .when(false, (el) => el.content(menu));
  assert.ok(findById(closedPopup, "dd-trigger"));
  assert.equal(findById(closedPopup, "dd-menu"), null);
  assert.equal(findById(closedPopup, "dd-item"), null);

  // Closed explicitly via .open(false).content(menu)
  const explicitClosedPopup = Popup.new("dd-popup-2", trigger).open(false).content(menu);
  assert.ok(findById(explicitClosedPopup, "dd-trigger"));
  assert.equal(findById(explicitClosedPopup, "dd-item"), null);

  // Open via .when(true, el => el.content(menu))
  const openPopup = Popup.new("dd-popup-3", trigger)
    .anchor("bottom_left")
    .when(true, (el) => el.content(menu));
  assert.ok(findById(openPopup, "dd-trigger"));
  assert.ok(findById(openPopup, "dd-menu"));
  assert.ok(findById(openPopup, "dd-item"));

  // Replacing or clearing content does not retain stale children
  const menu2 = div().id("dd-menu-2").child("Second");
  const replacedPopup = Popup.new("dd-popup-4", trigger).content(menu).content(menu2);
  assert.equal(findById(replacedPopup, "dd-menu"), null);
  assert.ok(findById(replacedPopup, "dd-menu-2"));
  replacedPopup.content(null);
  assert.equal(findById(replacedPopup, "dd-menu-2"), null);

  // Popover continues to gate content on open(true)
  const closedPopover = Popover.new("pop-1").trigger(trigger).content(menu);
  assert.equal(findById(closedPopover, "dd-menu"), null);
  closedPopover.open(true);
  assert.ok(findById(closedPopover, "dd-menu"));
});

test("2. setTimeout throws by default, cx.sleep still works, and allowSetTimeout opts in per test", async () => {
  const env = resetHerdrTestEnv();
  assert.throws(
    () => setTimeout(() => {}, 0),
    /setTimeout is not available in the shell/,
  );

  // cx.sleep still resolves asynchronously while global setTimeout throws
  let woke = false;
  await env.createCx().sleep(5);
  woke = true;
  assert.equal(woke, true);

  // Opt-in per test via resetHerdrTestEnv({ allowSetTimeout: true })
  resetHerdrTestEnv({ allowSetTimeout: true });
  let timerFired = false;
  await new Promise((resolve) => {
    setTimeout(() => {
      timerFired = true;
      resolve();
    }, 1);
  });
  assert.equal(timerFired, true);

  // Subsequent reset reverts global setTimeout to throwing
  resetHerdrTestEnv();
  assert.throws(
    () => setTimeout(() => {}, 0),
    /setTimeout is not available in the shell/,
  );
});

test("3. window() and machines() match herdr.d.ts shapes and checking() semantics", () => {
  const env = resetHerdrTestEnv({
    machines: [
      { name: null, layout: "loading" },
      { name: "box-a", layout: "ready" },
      { name: "box-b", layout: "unavailable" },
    ],
  });

  const win = herdrMod.window();
  assert.deepEqual(win, {
    platform: "macos",
    titlebar: "system",
    buttons: false,
    maximized: false,
    fullscreen: false,
    active: true,
    visible: true,
  });

  // window() returns null during checking() and restores afterwards
  env.checking = true;
  assert.equal(herdrMod.checking(), true);
  assert.equal(herdrMod.window(), null);
  env.checking = false;
  assert.deepEqual(herdrMod.window(), win);

  // machines() returns valid entries and rejects invalid shapes/layouts
  assert.equal(herdrMod.machines().length, 3);
  assert.throws(
    () => resetHerdrTestEnv({ machines: ["local"] }),
    /Invalid herdr\.machines\(\)\[0\]/,
  );
  assert.throws(
    () => resetHerdrTestEnv({ machines: [{ name: "box", layout: "ok" }] }),
    /Invalid herdr\.machines\(\)\[0\]\.layout 'ok'/,
  );
  assert.throws(
    () => resetHerdrTestEnv({ machines: [{ name: "box" }] }),
    /Invalid herdr\.machines\(\)\[0\]\.layout 'undefined'/,
  );

  // Post-reset mutation is also validated on call
  const env2 = resetHerdrTestEnv();
  env2.machines = [{ name: "box", layout: "ok" }];
  assert.throws(() => herdrMod.machines(), /Invalid herdr\.machines\(\)\[0\]\.layout 'ok'/);
  env2.window = { platform: "plan9", titlebar: "system", buttons: false, maximized: false, fullscreen: false, active: true, visible: true };
  assert.throws(() => herdrMod.window(), /Invalid herdr\.window\(\)\.platform/);
});

test("4. Optional element method validation checks against gpui-kit.d.ts and respects opt-out/missing file", () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "herdr-dts-test-"));
  const fakeDts = path.join(tmpDir, "gpui-kit.d.ts");
  fs.writeFileSync(
    fakeDts,
    [
      'declare module "gpui-kit" {',
      "  export interface NativeElement {",
      "    id<Self extends Element>(this: Self, id: string): Self;",
      "    bg<Self extends Element>(this: Self, color: string): Self;",
      "    child<Self extends Element>(this: Self, child: unknown): Self;",
      "    hover<Self extends Element>(this: Self, declare: (el: NativeElement) => void): Self;",
      "  }",
      "}",
      "",
    ].join("\n"),
    "utf8",
  );

  try {
    const parsed = loadGpuiKitElementMethods(fakeDts);
    assert.deepEqual([...parsed].sort(), ["bg", "child", "hover", "id"]);

    resetHerdrTestEnv({
      validateElementMethods: true,
      gpuiKitDtsPath: fakeDts,
    });
    const el = gpuiKitMod.div().id("ok").bg("#111111").hover((s) => s.bg("#222222"));
    assert.equal(el._id, "ok");

    assert.throws(
      () => gpuiKitMod.div().not_a_real_gpui_method(123),
      /Unknown gpui-kit element method 'not_a_real_gpui_method' on <div>/,
    );
    assert.throws(
      () => gpuiKitMod.div().hover((s) => s.nope_style()),
      /Unknown gpui-kit element method 'nope_style' on <hover>/,
    );

    // Explicit opt-out disables method validation even when dts is provided
    resetHerdrTestEnv({
      validateElementMethods: false,
      gpuiKitDtsPath: fakeDts,
    });
    assert.doesNotThrow(() => gpuiKitMod.div().not_a_real_gpui_method(123));

    // Explicit validateElementMethods: true fails if gpui-kit.d.ts cannot be located
    const prevAppHome = process.env.HERDR_APP_HOME;
    const prevDtsEnv = process.env.HERDR_GPUI_KIT_DTS;
    try {
      process.env.HERDR_APP_HOME = path.join(tmpDir, "missing-app-home");
      delete process.env.HERDR_GPUI_KIT_DTS;
      assert.throws(
        () => resetHerdrTestEnv({ validateElementMethods: true }),
        /gpui-kit\.d\.ts not found/,
      );
      // "auto" skips validation gracefully when gpui-kit.d.ts is absent
      assert.doesNotThrow(() => resetHerdrTestEnv({ validateElementMethods: "auto" }));
      assert.doesNotThrow(() => gpuiKitMod.div().arbitrary_when_no_dts());
    } finally {
      if (prevAppHome === undefined) delete process.env.HERDR_APP_HOME;
      else process.env.HERDR_APP_HOME = prevAppHome;
      if (prevDtsEnv === undefined) delete process.env.HERDR_GPUI_KIT_DTS;
      else process.env.HERDR_GPUI_KIT_DTS = prevDtsEnv;
    }
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test("5. Strict child() and children() reject null, undefined, boolean, number, and plain objects", () => {
  resetHerdrTestEnv({ validateElementMethods: false });
  const { div } = gpuiKitMod;

  assert.doesNotThrow(() => div().child("ok").child(div().child("nested")).children([div(), "text"]));

  for (const bad of [null, undefined, false, true, 0, 42, { notAnElement: true }]) {
    assert.throws(
      () => div().child(bad),
      /child\(value\) expects an element, a string, or an entity/,
    );
    assert.throws(
      () => div().children([div(), bad]),
      /child\(value\) expects an element, a string, or an entity/,
    );
  }
});

const RUN_HANG_PROBE = process.env.HERDR_TEST_HANG_PROBE === "1";
const RUN_LEAK_PROBE = process.env.HERDR_TEST_LEAK_PROBE === "1";

test(
  "6. deliberately hanging promise test (skip unless HERDR_TEST_HANG_PROBE=1)",
  { skip: !RUN_HANG_PROBE },
  async () => {
    await new Promise(() => {});
  },
);

test(
  "7. deliberately leaking handle test (skip unless HERDR_TEST_LEAK_PROBE=1)",
  { skip: !RUN_LEAK_PROBE },
  () => {
    nativeSetTimeout(() => {}, 60_000);
  },
);

test("8. per-test timeout fires fast and prints test name plus open handles", async () => {
  const harnessPath = path.resolve("tests", "test_mod_harness.mjs");
  const childEnv = {
    ...process.env,
    HERDR_TEST_HANG_PROBE: "1",
    HERDR_TEST_LEAK_PROBE: "0",
    HERDR_NODE_TEST_TIMEOUT_MS: "150",
    HERDR_NODE_FILE_TIMEOUT_MS: "5000",
  };
  delete childEnv.NODE_TEST_CONTEXT;
  let exitCode = 0;
  let combined = "";
  try {
    const res = await execFileAsync(
      process.execPath,
      ["--test", "--test-name-pattern=deliberately hanging promise test", harnessPath],
      {
        env: childEnv,
        timeout: 5000,
      },
    );
    combined = `${res.stdout}\n${res.stderr}`;
  } catch (err) {
    assert.notEqual(err.killed, true, `Child timed out externally instead of failing fast: ${err.message}`);
    exitCode = typeof err.code === "number" ? err.code : 1;
    combined = `${err.stdout || ""}\n${err.stderr || ""}`;
  }
  assert.notEqual(exitCode, 0);
  assert.match(combined, /\[herdr-test-timeout\]/);
  assert.match(combined, /deliberately hanging promise test/);
  assert.match(combined, /Open handles:\s*\[/);
});

test("9. whole-file watchdog fires on leaked open handle and names offending test", async () => {
  const harnessPath = path.resolve("tests", "test_mod_harness.mjs");
  const childEnv = {
    ...process.env,
    HERDR_TEST_HANG_PROBE: "0",
    HERDR_TEST_LEAK_PROBE: "1",
    HERDR_NODE_TEST_TIMEOUT_MS: "5000",
    HERDR_NODE_FILE_TIMEOUT_MS: "150",
  };
  delete childEnv.NODE_TEST_CONTEXT;
  let exitCode = 0;
  let combined = "";
  try {
    const res = await execFileAsync(
      process.execPath,
      ["--test", "--test-name-pattern=deliberately leaking handle test", harnessPath],
      {
        env: childEnv,
        timeout: 5000,
      },
    );
    combined = `${res.stdout}\n${res.stderr}`;
  } catch (err) {
    assert.notEqual(err.killed, true, `Child timed out externally instead of failing fast: ${err.message}`);
    exitCode = typeof err.code === "number" ? err.code : 1;
    combined = `${err.stdout || ""}\n${err.stderr || ""}`;
  }
  assert.notEqual(exitCode, 0);
  assert.match(combined, /\[herdr-file-watchdog\]/);
  assert.match(combined, /deliberately leaking handle test/);
  assert.match(combined, /Open handles:\s*\[[^\]]*"Timeout"/);
});

test("10. Strict element proxy validates colors on bg, border_color, text_color, hover, and entities", () => {
  const env = resetHerdrTestEnv({
    validateElementMethods: false,
    theme: {
      appearance: "dark",
      is_dark: true,
      colors: {
        accent: "#5b8af5",
        blocked: "#ef5350",
        shortHex: "#abc",
        nested: { deep: "#224466" },
      },
    },
  });
  const { div, svg } = gpuiKitMod;
  const { Input, InputState, Popover } = gpuiBaseMod;
  const cx = env.createCx();
  const colors = cx.theme().colors;

  // Valid hex literals, theme colors (including nested cx.theme().colors), and theme + hex suffix
  assert.doesNotThrow(() => {
    div()
      .border(1)
      .bg("#101014")
      .border_color("#10101418")
      .text_color("#fff")
      .hover((s) => s.bg(colors.accent).border_color(colors.nested.deep).text_color(colors.blocked + "18"));
    div().bg(colors.shortHex + "80").border_color(colors.blocked + "55").text_color(colors.accent);
    svg("icon.svg").text_color(colors.accent);
    Input.new(InputState.new()).bg(colors.accent).border_color(colors.blocked + "18").text_color("#101014");
    Popover.new("p").bg("#101014").border_color(colors.nested.deep);
  });

  // Rejected color forms throw TypeError naming file, method, and bad value
  for (const bad of ["transparent", "none", "inherit", "red", "#12", "#1234", "101014", colors.blocked + "zz", colors.blocked + "18ff", null, undefined]) {
    for (const method of ["bg", "border_color", "text_color"]) {
      assert.throws(
        () => div()[method](bad),
        (err) =>
          err instanceof TypeError
          && err.message.includes("test_mod_harness.mjs")
          && err.message.includes(`${method}()`)
          && err.message.includes(String(bad)),
        `Expected ${method}(${String(bad)}) to throw TypeError with file, method, and value`,
      );
      assert.throws(
        () => div().hover((s) => s[method](bad)),
        (err) => err instanceof TypeError && err.message.includes(`${method}()`) && err.message.includes("test_mod_harness.mjs"),
      );
    }
    assert.throws(
      () => Input.new(InputState.new()).text_color(bad),
      (err) => err instanceof TypeError && err.message.includes("text_color()") && err.message.includes("test_mod_harness.mjs"),
    );
  }
});
