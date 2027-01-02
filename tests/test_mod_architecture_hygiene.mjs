import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

import { REPO_ROOT } from "./_mod_test_helpers.mjs";

const TEAM_MOD_ROOT = path.join(REPO_ROOT, "herdr", "mods", "team");
const REMOTE_FILES_MOD_ROOT = path.join(REPO_ROOT, "herdr", "mods", "remote-files");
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
    "client_errors.js",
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

const REGEX_PREV_KEYWORDS = new Set([
  "return", "throw", "case", "in", "of", "typeof", "void", "delete", "await", "yield", "new", "else", "do",
]);

function scanJsCode(source, { maskStrings = false } = {}) {
  const out = [];
  const tplBraceStack = [];
  let i = 0;
  let prevChar = "";
  let prevWord = "";
  const canStartRegex = () =>
    !prevChar || "([{,;:?=!&|^~+-*%<>".includes(prevChar) || REGEX_PREV_KEYWORDS.has(prevWord);

  const readTemplateChunk = () => {
    while (i < source.length) {
      const ch = source[i];
      if (ch === "\\") {
        out.push(maskStrings ? "  " : source.slice(i, i + 2));
        i += 2;
        continue;
      }
      if (ch === "`") {
        out.push("`");
        i += 1;
        prevChar = "`";
        prevWord = "";
        return;
      }
      if (ch === "$" && source[i + 1] === "{") {
        out.push("${");
        tplBraceStack.push(0);
        i += 2;
        prevChar = "{";
        prevWord = "";
        return;
      }
      out.push(ch === "\n" ? "\n" : (maskStrings ? " " : ch));
      i += 1;
    }
  };

  while (i < source.length) {
    const ch = source[i];
    const next = source[i + 1];
    if (ch === "/" && next === "/") {
      while (i < source.length && source[i] !== "\n") {
        out.push(" ");
        i += 1;
      }
      continue;
    }
    if (ch === "/" && next === "*") {
      out.push("  ");
      i += 2;
      while (i < source.length && !(source[i] === "*" && source[i + 1] === "/")) {
        out.push(source[i] === "\n" ? "\n" : " ");
        i += 1;
      }
      if (i < source.length) {
        out.push("  ");
        i += 2;
      }
      continue;
    }
    if (ch === "'" || ch === '"') {
      const q = ch;
      out.push(q);
      i += 1;
      while (i < source.length) {
        const sc = source[i];
        if (sc === "\\") {
          out.push(maskStrings ? "  " : source.slice(i, i + 2));
          i += 2;
          continue;
        }
        if (sc === q) {
          out.push(q);
          i += 1;
          break;
        }
        out.push(sc === "\n" ? "\n" : (maskStrings ? " " : sc));
        i += 1;
      }
      prevChar = q;
      prevWord = "";
      continue;
    }
    if (ch === "`") {
      out.push("`");
      i += 1;
      readTemplateChunk();
      continue;
    }
    if (ch === "/" && canStartRegex()) {
      out.push(maskStrings ? " " : ch);
      i += 1;
      let inClass = false;
      while (i < source.length) {
        const rc = source[i];
        if (rc === "\\") {
          out.push(maskStrings ? "  " : source.slice(i, i + 2));
          i += 2;
          continue;
        }
        if (rc === "[") inClass = true;
        else if (rc === "]") inClass = false;
        else if (rc === "/" && !inClass) {
          out.push(maskStrings ? " " : rc);
          i += 1;
          while (i < source.length && /[A-Za-z]/.test(source[i])) {
            out.push(maskStrings ? " " : source[i]);
            i += 1;
          }
          break;
        }
        out.push(rc === "\n" ? "\n" : (maskStrings ? " " : rc));
        i += 1;
      }
      prevChar = ")";
      prevWord = "";
      continue;
    }
    if (tplBraceStack.length > 0) {
      if (ch === "{") {
        tplBraceStack[tplBraceStack.length - 1] += 1;
      } else if (ch === "}") {
        if (tplBraceStack[tplBraceStack.length - 1] === 0) {
          tplBraceStack.pop();
          out.push("}");
          i += 1;
          readTemplateChunk();
          continue;
        }
        tplBraceStack[tplBraceStack.length - 1] -= 1;
      }
    }
    out.push(ch);
    if (!/\s/.test(ch)) {
      if (/[A-Za-z0-9_$]/.test(ch)) {
        const start = i;
        while (i + 1 < source.length && /[A-Za-z0-9_$]/.test(source[i + 1])) {
          i += 1;
          out.push(source[i]);
        }
        prevWord = source.slice(start, i + 1);
        prevChar = source[i];
      } else {
        prevChar = ch;
        prevWord = "";
      }
    }
    i += 1;
  }
  return out.join("");
}

function findUnusedNamedImports(source) {
  const noComments = scanJsCode(source, { maskStrings: false });
  const importRe = /\bimport\s+(?:[A-Za-z$_][A-Za-z0-9$_]*\s*,\s*)?\{([^}]*)\}\s+from\s+["'][^"']+["'];?/g;
  const imports = [];
  let masked = "";
  let cursor = 0;
  let m;
  while ((m = importRe.exec(noComments)) !== null) {
    masked += noComments.slice(cursor, m.index);
    masked += " ".repeat(m[0].length);
    cursor = m.index + m[0].length;
    for (const part of m[1].split(",")) {
      const cleaned = part.trim();
      if (!cleaned) continue;
      const asParts = cleaned.split(/\s+as\s+/);
      const localName = (asParts[1] || asParts[0]).trim();
      if (/^[A-Za-z$_][A-Za-z0-9$_]*$/.test(localName)) {
        imports.push(localName);
      }
    }
  }
  masked += noComments.slice(cursor);
  const bodyCode = scanJsCode(masked, { maskStrings: true });
  return imports.filter((name) => !new RegExp(`\\b${name}\\b`).test(bodyCode));
}

function findIdenticalTernaryArms(source) {
  const rawNoComments = scanJsCode(source, { maskStrings: false });
  const code = scanJsCode(source, { maskStrings: true });
  const hits = [];
  const normalizeExpr = (expr) => expr.replace(/\s+/g, " ").trim();
  const readArm = (startIdx, stopOnColon) => {
    let paren = 0;
    let bracket = 0;
    let brace = 0;
    let idx = startIdx;
    while (idx < code.length) {
      const ch = code[idx];
      if (ch === "(") paren += 1;
      else if (ch === ")") {
        if (paren === 0) break;
        paren -= 1;
      } else if (ch === "[") bracket += 1;
      else if (ch === "]") {
        if (bracket === 0) break;
        bracket -= 1;
      } else if (ch === "{") brace += 1;
      else if (ch === "}") {
        if (brace === 0) break;
        brace -= 1;
      } else if (paren === 0 && bracket === 0 && brace === 0) {
        if (stopOnColon && ch === ":") break;
        if (stopOnColon && ch === "?" && code[idx + 1] !== "." && code[idx + 1] !== "?") {
          return { nested: true, endIdx: idx };
        }
        if (!stopOnColon && (ch === "," || ch === ";" || ch === ":" || ch === ")" || ch === "]" || ch === "}")) {
          break;
        }
        if (!stopOnColon && ch === "?" && code[idx + 1] !== "." && code[idx + 1] !== "?") {
          return { nested: true, endIdx: idx };
        }
      }
      idx += 1;
    }
    return { nested: false, endIdx: idx, text: rawNoComments.slice(startIdx, idx) };
  };

  for (let i = 0; i < code.length; i += 1) {
    if (code[i] !== "?") continue;
    if (code[i - 1] === "?" || code[i + 1] === "?" || code[i + 1] === ".") continue;
    const trueArm = readArm(i + 1, true);
    if (trueArm.nested || code[trueArm.endIdx] !== ":") continue;
    const falseArm = readArm(trueArm.endIdx + 1, false);
    if (falseArm.nested) continue;
    const tNorm = normalizeExpr(trueArm.text);
    const fNorm = normalizeExpr(falseArm.text);
    if (tNorm && tNorm === fNorm) {
      const line = code.slice(0, i).split("\n").length;
      hits.push({ line, expr: tNorm });
    }
  }
  return hits;
}

test("team and remote-files mods have no removed legacy APIs, unused named imports, or identical ternary arms (F-016, F-017, F-080, F-081)", () => {
  const roots = [TEAM_MOD_ROOT, REMOTE_FILES_MOD_ROOT];
  const deadApiHits = [];
  const unusedImportHits = [];
  const identicalTernaryHits = [];

  for (const root of roots) {
    for (const file of walkJs(root)) {
      const rel = path.relative(REPO_ROOT, file).split(path.sep).join("/");
      const src = fs.readFileSync(file, "utf8");
      const noComments = scanJsCode(src, { maskStrings: false });

      if (/\b(?:_fetchPaginatedBdItems|fetchAllBeads|fetchAllBeadsCompat|edBtn)\b/.test(noComments)) {
        deadApiHits.push(rel);
      }
      const unused = findUnusedNamedImports(src);
      if (unused.length > 0) {
        unusedImportHits.push(`${rel}: ${unused.join(", ")}`);
      }
      const dupTernaries = findIdenticalTernaryArms(src);
      for (const hit of dupTernaries) {
        identicalTernaryHits.push(`${rel}:${hit.line}: ${hit.expr}`);
      }
    }
  }

  assert.deepEqual(deadApiHits, [], `removed legacy APIs reappeared: ${deadApiHits.join(", ")}`);
  assert.deepEqual(unusedImportHits, [], `unused named JS imports found: ${unusedImportHits.join("; ")}`);
  assert.deepEqual(identicalTernaryHits, [], `identical ternary arms found: ${identicalTernaryHits.join("; ")}`);
});

test("statusPill, btn, actionBtn, and joinPosix honor explicit tone/variant contracts (F-019, F-079, F-080, F-093)", async () => {
  const { statusPill } = await import("../herdr/mods/team/views/config/index.js");
  const { btn } = await import("../herdr/mods/team/views/ui.js");
  const { actionBtn } = await import("../herdr/mods/remote-files/ui_parts.js");
  const { joinPosix } = await import("../herdr/mods/remote-files/paths.js");

  const t = {
    done: "#00ff00",
    blocked: "#ff0000",
    muted: "#888888",
    solid: "#112233",
    solid_foreground: "#ffffff",
    accent: "#3366ff",
    selected: "#223344",
    raised: "#111111",
    border: "#444444",
    working: "#ffaa00",
    foreground: "#eeeeee",
    dim: "#666666",
    hover: "#333333",
  };
  const callArg = (el, name) => el._calls.find(([m]) => m === name)?.[1]?.[0];

  assert.equal(callArg(statusPill(t, "OK", "ok"), "text_color"), t.done);
  assert.equal(callArg(statusPill(t, "Err", "error"), "text_color"), t.blocked);
  assert.equal(callArg(statusPill(t, "Idle", "neutral"), "text_color"), t.muted);
  assert.equal(callArg(statusPill(t, "Default"), "text_color"), t.muted);

  const activeDisabledBtn = btn(t, "b1", "Active Disabled", { active: true, disabled: true });
  assert.equal(callArg(activeDisabledBtn, "border_color"), t.accent);
  assert.equal(callArg(activeDisabledBtn, "bg"), t.selected);
  assert.equal(callArg(activeDisabledBtn, "text_color"), t.dim);

  const dangerBtn = btn(t, "b2", "Danger", { danger: true, primary: true, active: true });
  assert.equal(callArg(dangerBtn, "border_color"), t.blocked);
  assert.equal(callArg(dangerBtn, "text_color"), t.blocked);

  const actPrimary = actionBtn(t, "a1", "Save", { primary: true, danger: true, active: true });
  assert.equal(callArg(actPrimary, "bg"), t.solid);
  assert.equal(callArg(actPrimary, "text_color"), t.solid_foreground);
  const actActive = actionBtn(t, "a2", "Mode", { active: true });
  assert.equal(callArg(actActive, "bg"), t.selected);
  assert.equal(callArg(actActive, "border_color"), t.accent);
  assert.equal(callArg(actActive, "text_color"), t.foreground);

  assert.equal(joinPosix("/srv/app", "docs/../README.md"), "/srv/app/README.md");
  assert.equal(joinPosix("/srv/app", "/etc/hosts"), "/etc/hosts");
  assert.equal(joinPosix("~/work", "notes/./a.md"), "~/work/notes/a.md");
});
