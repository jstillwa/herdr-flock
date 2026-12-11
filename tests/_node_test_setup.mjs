import path from "node:path";
import { clearTimeout as nativeClearTimeout, setTimeout as nativeSetTimeout } from "node:timers";

export const DEFAULT_NODE_TEST_TIMEOUT_MS = 20_000;
export const DEFAULT_NODE_FILE_TIMEOUT_MS = 60_000;

function parsePositiveMs(rawValue, fallbackMs) {
  if (rawValue === undefined || rawValue === null || String(rawValue).trim() === "") {
    return fallbackMs;
  }
  const n = Number(rawValue);
  return Number.isFinite(n) && n > 0 ? n : fallbackMs;
}

export function isNodeTestExecution() {
  if (process.env.HERDR_NODE_TEST_WATCHDOG === "0") return false;
  if (process.env.HERDR_NODE_TEST_WATCHDOG === "1") return true;
  if (Boolean(process.env.NODE_TEST_CONTEXT) || process.execArgv.includes("--test")) {
    return true;
  }
  const entry = process.argv[1] || "";
  return /(?:^|[/\\])test_[^/\\]*\.mjs$/.test(entry);
}

function countResources(resources) {
  const counts = new Map();
  for (const kind of resources) {
    counts.set(kind, (counts.get(kind) || 0) + 1);
  }
  return counts;
}

function diffAddedResources(beforeCounts, afterResources) {
  const afterCounts = countResources(afterResources);
  const added = [];
  for (const [kind, afterN] of afterCounts.entries()) {
    const beforeN = beforeCounts.get(kind) || 0;
    for (let i = 0; i < afterN - beforeN; i += 1) {
      added.push(kind);
    }
  }
  return added;
}

function getActiveHandles() {
  return typeof process.getActiveResourcesInfo === "function"
    ? process.getActiveResourcesInfo()
    : [];
}

function getFileLabel() {
  const entry = process.argv[1];
  if (!entry) return "<unknown-test-file>";
  const rel = path.relative(process.cwd(), entry);
  return rel && !rel.startsWith("..") ? rel : entry;
}

export async function installNodeTestWatchdog() {
  if (globalThis.__HERDR_NODE_TEST_WATCHDOG_INSTALLED__) {
    return globalThis.__HERDR_NODE_TEST_WATCHDOG_INSTALLED__;
  }
  if (!isNodeTestExecution()) {
    return null;
  }

  const testTimeoutMs = parsePositiveMs(process.env.HERDR_NODE_TEST_TIMEOUT_MS, DEFAULT_NODE_TEST_TIMEOUT_MS);
  const fileTimeoutMs = parsePositiveMs(process.env.HERDR_NODE_FILE_TIMEOUT_MS, DEFAULT_NODE_FILE_TIMEOUT_MS);
  const fileLabel = getFileLabel();

  const { default: test } = await import("node:test");

  const activeTests = [];
  const suspectTests = [];
  let lastTestName = null;
  let suiteCompleted = false;

  const fileWatchdog = nativeSetTimeout(() => {
    const handles = getActiveHandles();
    const currentName = activeTests.length > 0
      ? activeTests[activeTests.length - 1].name
      : null;
    const suspectNames = suspectTests.map((s) => `${s.name} (+${s.added.join(",")})`);
    const attributedName =
      currentName
      || (suspectTests.length > 0 ? suspectTests[suspectTests.length - 1].name : null)
      || lastTestName
      || "<top-level>";
    const suspectSuffix = suspectNames.length > 0 ? `; open-handle suspects: [${suspectNames.join(", ")}]` : "";
    const phase = currentName
      ? "during test"
      : suiteCompleted
        ? "after suite finished (leaked open handle)"
        : "during suite setup/teardown";
    process.stderr.write(
      `[herdr-file-watchdog] File watchdog expired after ${fileTimeoutMs}ms in ${fileLabel} ${phase} (test: "${attributedName}"${suspectSuffix}). Open handles: ${JSON.stringify(handles)}\n`,
    );
    process.exit(1);
  }, fileTimeoutMs);
  if (typeof fileWatchdog.unref === "function") {
    fileWatchdog.unref();
  }

  test.beforeEach((t) => {
    const testName = t.fullName || t.name || "<unnamed-test>";
    lastTestName = testName;
    const beforeCounts = countResources(getActiveHandles());
    const timer = nativeSetTimeout(() => {
      const handles = getActiveHandles();
      process.stderr.write(
        `[herdr-test-timeout] Test "${testName}" (${fileLabel}) timed out after ${testTimeoutMs}ms. Open handles: ${JSON.stringify(handles)}\n`,
      );
      process.exit(1);
    }, testTimeoutMs);
    activeTests.push({ ctx: t, name: testName, timer, beforeCounts });
  });

  test.afterEach((t) => {
    const testName = t.fullName || t.name || "<unnamed-test>";
    let idx = activeTests.findIndex((entry) => entry.ctx === t);
    if (idx === -1) {
      idx = activeTests.length - 1;
    }
    const entry = idx >= 0 ? activeTests.splice(idx, 1)[0] : null;
    if (entry) {
      nativeClearTimeout(entry.timer);
      const added = diffAddedResources(entry.beforeCounts, getActiveHandles());
      if (added.length > 0) {
        suspectTests.push({ name: entry.name, added });
      }
    }
    lastTestName = testName;
  });

  test.after(() => {
    suiteCompleted = true;
  });

  const state = {
    testTimeoutMs,
    fileTimeoutMs,
    fileLabel,
    fileWatchdog,
  };
  globalThis.__HERDR_NODE_TEST_WATCHDOG_INSTALLED__ = state;
  return state;
}

await installNodeTestWatchdog();
