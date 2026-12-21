import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

import { REPO_ROOT } from "./_mod_test_helpers.mjs";

const TEAM_MOD_ROOT = path.join(REPO_ROOT, "herdr", "mods", "team");
const STAGE_LABELS_PY = path.join(REPO_ROOT, "src", "herdr_team", "core", "stage_labels.py");

function walkJs(dir) {
  const out = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) out.push(...walkJs(full));
    else if (entry.name.endsWith(".js")) out.push(full);
  }
  return out.sort();
}

function stripJsComments(source) {
  return source
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .replace(/(^|[^:\\])\/\/.*$/gm, "$1");
}

function parseRelativeImports(source, fromFile) {
  const clean = stripJsComments(source);
  const deps = [];
  const re = /(?:import|export)\s+(?:[\s\S]*?\s+from\s+)?["'](\.[^"']+)["']/g;
  let m;
  while ((m = re.exec(clean)) !== null) {
    let target = path.resolve(path.dirname(fromFile), m[1]);
    if (!target.endsWith(".js")) target += ".js";
    deps.push(path.relative(TEAM_MOD_ROOT, target).split(path.sep).join("/"));
  }
  return Array.from(new Set(deps));
}

function buildImportGraph() {
  const files = walkJs(TEAM_MOD_ROOT);
  const graph = new Map();
  for (const file of files) {
    const rel = path.relative(TEAM_MOD_ROOT, file).split(path.sep).join("/");
    const src = fs.readFileSync(file, "utf8");
    graph.set(rel, parseRelativeImports(src, file));
  }
  return graph;
}

function findSccs(graph) {
  let index = 0;
  const indices = new Map();
  const low = new Map();
  const onStack = new Set();
  const stack = [];
  const sccs = [];

  const strong = (v) => {
    indices.set(v, index);
    low.set(v, index);
    index += 1;
    stack.push(v);
    onStack.add(v);
    for (const w of graph.get(v) || []) {
      if (!graph.has(w)) continue;
      if (!indices.has(w)) {
        strong(w);
        low.set(v, Math.min(low.get(v), low.get(w)));
      } else if (onStack.has(w)) {
        low.set(v, Math.min(low.get(v), indices.get(w)));
      }
    }
    if (low.get(v) === indices.get(v)) {
      const comp = [];
      let w;
      do {
        w = stack.pop();
        onStack.delete(w);
        comp.push(w);
      } while (w !== v);
      if (comp.length > 1) sccs.push(comp.sort());
    }
  };

  for (const node of graph.keys()) {
    if (!indices.has(node)) strong(node);
  }
  return sccs;
}

test("team mod client/transport/leaf import graph is acyclic and strictly layered (F-087)", () => {
  const graph = buildImportGraph();
  const sccs = findSccs(graph);
  const protectedNode = (rel) =>
    !rel.includes("/") ||
    rel === "views/helpers/git_refs.js" ||
    rel === "views/helpers/identity.js";

  const badSccs = sccs.filter((comp) => comp.some(protectedNode));
  assert.deepEqual(
    badSccs,
    [],
    `unexpected ESM import cycles touching client/transport/leaf layers: ${JSON.stringify(badSccs)}`,
  );

  const leafAllowed = {
    "constants.js": new Set(),
    "views/helpers/identity.js": new Set(),
    "views/helpers/git_refs.js": new Set(["views/helpers/identity.js"]),
  };
  for (const [rel, allowed] of Object.entries(leafAllowed)) {
    const deps = graph.get(rel) || [];
    for (const dep of deps) {
      assert.ok(allowed.has(dep), `${rel} must remain a leaf module; forbidden import: ${dep}`);
    }
  }

  const transportAllowed = new Set([
    "diag_log.js",
    "views/helpers/identity.js",
    "views/helpers/git_refs.js",
  ]);
  for (const dep of graph.get("client_transport.js") || []) {
    assert.ok(
      transportAllowed.has(dep),
      `client_transport.js must not import ${dep} (allowed: ${Array.from(transportAllowed).join(", ")})`,
    );
  }
});

test("team mod registries are single-definition and match Python stage_labels.py (F-083, F-084, F-086, F-088)", async () => {
  const files = walkJs(TEAM_MOD_ROOT);
  const slugReMatches = [];
  const stageDefMatches = [];
  const gitHelperDefMatches = [];
  const resolveDiffMatches = [];

  for (const file of files) {
    const rel = path.relative(TEAM_MOD_ROOT, file).split(path.sep).join("/");
    const clean = stripJsComments(fs.readFileSync(file, "utf8"));

    if (rel !== "constants.js") {
      if (/\/\^\[a-z0-9-\]\{1,(?:32|64)\}\$\//.test(clean)) {
        slugReMatches.push(rel);
      }
      if (
        /\b(?:STAGE_LABELS|LEGACY_STAGE_LABELS|ALL_STAGE_LABELS|NEEDS_HUMAN_LABELS|FAILED_LABELS|REVIEW_LABELS)\s*=\s*(?:new Set|\[|Object\.freeze)/.test(clean) ||
        /(?:includes|has)\(\s*["']stage:(?:review|needs-human|failed)["']\s*\)/.test(clean) ||
        /(?:add_labels|remove_labels)\s*:\s*\[[^\]]*["']stage:(?:review|needs-human|failed)["']/.test(clean) ||
        /\[\s*["']stage:(?:review|needs-human|failed)["']/.test(clean)
      ) {
        stageDefMatches.push(rel);
      }
    }
    if (rel !== "views/helpers/git_refs.js") {
      if (/\bfunction\s+(?:isValidBranchName|resolveRunExecTarget)\b/.test(clean)) {
        gitHelperDefMatches.push(rel);
      }
    }
    if (/\bresolveDiffExecTarget\b/.test(clean)) {
      resolveDiffMatches.push(rel);
    }
  }

  assert.deepEqual(slugReMatches, [], `slug regex literals must live only in constants.js: ${slugReMatches.join(", ")}`);
  assert.deepEqual(stageDefMatches, [], `stage label definitions/checks must live only in constants.js: ${stageDefMatches.join(", ")}`);
  assert.deepEqual(gitHelperDefMatches, [], `isValidBranchName/resolveRunExecTarget must live only in views/helpers/git_refs.js: ${gitHelperDefMatches.join(", ")}`);
  assert.deepEqual(resolveDiffMatches, [], `resolveDiffExecTarget must not reappear: ${resolveDiffMatches.join(", ")}`);

  const constantsMod = await import("../herdr/mods/team/constants.js");
  const pySrc = fs.readFileSync(STAGE_LABELS_PY, "utf8");
  const pyReview = pySrc.match(/STAGE_REVIEW\s*=\s*"([^"]+)"/)?.[1];
  const pyFailed = pySrc.match(/STAGE_FAILED\s*=\s*"([^"]+)"/)?.[1];
  const pyNeedsHuman = pySrc.match(/STAGE_NEEDS_HUMAN\s*=\s*"([^"]+)"/)?.[1];
  const pyLegacy = pySrc.match(/LEGACY_STAGE_LABELS\s*=\s*\(([^)]+)\)/)?.[1]
    ?.match(/"([^"]+)"/g)
    ?.map((s) => s.slice(1, -1));

  assert.equal(constantsMod.STAGE_REVIEW, pyReview);
  assert.equal(constantsMod.STAGE_FAILED, pyFailed);
  assert.equal(constantsMod.STAGE_NEEDS_HUMAN, pyNeedsHuman);
  assert.deepEqual([...constantsMod.LEGACY_STAGE_LABELS], pyLegacy);

  const studioSrc = stripJsComments(
    fs.readFileSync(path.join(TEAM_MOD_ROOT, "client_actions_studio.js"), "utf8"),
  );
  const mirrorCalls = studioSrc.match(/writeLocalMirrorFile\s*\(/g) || [];
  assert.equal(
    mirrorCalls.length,
    2,
    "client_actions_studio.js must route mirror writes strictly through _upsertAndMirror and recordMirrorInSyncManifest",
  );
});
