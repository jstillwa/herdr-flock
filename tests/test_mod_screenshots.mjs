import "./_node_test_setup.mjs";
import assert from "node:assert/strict";
import path from "node:path";
import test from "node:test";
import { resolveChromeBin } from "../scripts/screenshots/renderer.mjs";
import { assertSanitized, loadLeakConfig, sanitizeText } from "../scripts/screenshots/sanitize.mjs";
import { SHOTS, loadLeakConfig as reexportedLoadLeakConfig } from "../scripts/render_doc_screenshots.mjs";

test("resolveChromeBin honors CHROME_BIN file path override", () => {
  const custom = "/opt/custom-chrome/chrome";
  const found = resolveChromeBin({
    env: { CHROME_BIN: custom, PATH: "" },
    platform: "linux",
    existsSync: (p) => p === custom,
    accessSync: () => {},
  });
  assert.equal(found, custom);
});

test("resolveChromeBin resolves bare CHROME_BIN command name via PATH", () => {
  const expected = path.join("/usr/local/bin", "chromium");
  const found = resolveChromeBin({
    env: { CHROME_BIN: "chromium", PATH: `/bin${path.delimiter}/usr/local/bin` },
    platform: "linux",
    existsSync: (p) => p === expected,
    accessSync: () => {},
  });
  assert.equal(found, expected);
});

test("resolveChromeBin fails loudly when explicit CHROME_BIN is missing", () => {
  assert.throws(
    () =>
      resolveChromeBin({
        env: { CHROME_BIN: "/nonexistent/chrome", PATH: "" },
        platform: "linux",
        existsSync: () => false,
        accessSync: () => {},
      }),
    /CHROME_BIN/,
  );
});

test("resolveChromeBin discovers fixed Linux paths and falls back to PATH", () => {
  const fixed = resolveChromeBin({
    env: { PATH: "" },
    platform: "linux",
    existsSync: (p) => p === "/usr/bin/chromium",
    accessSync: () => {},
  });
  assert.equal(fixed, "/usr/bin/chromium");

  const viaPath = resolveChromeBin({
    env: { PATH: `/opt/bin${path.delimiter}/usr/local/bin` },
    platform: "linux",
    existsSync: (p) => p === path.join("/opt/bin", "google-chrome-stable"),
    accessSync: () => {},
  });
  assert.equal(viaPath, path.join("/opt/bin", "google-chrome-stable"));
});

test("resolveChromeBin skips non-executable candidates and throws if none found", () => {
  assert.throws(
    () =>
      resolveChromeBin({
        env: { PATH: "/usr/bin" },
        platform: "linux",
        existsSync: (p) => p === "/usr/bin/google-chrome",
        accessSync: () => {
          throw new Error("EACCES");
        },
      }),
    /Google Chrome\/Chromium executable not found/,
  );
});

test("screenshot module exports and all 12 shot builders produce sanitized HTML", () => {
  assert.equal(reexportedLoadLeakConfig, loadLeakConfig);
  assert.equal(typeof sanitizeText, "function");
  assert.equal(SHOTS.length, 12);

  for (const shot of SHOTS) {
    const html = shot.build();
    assert.ok(html.includes("<!doctype html>"), `${shot.name} missing doctype`);
    assertSanitized(html, shot.name);
  }
});
