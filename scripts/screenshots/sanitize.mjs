import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "..", "..");

function escapeRegExp(str) {
  return str.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

export function loadLeakConfig() {
  const sanitizeMap = [];
  const forbiddenPatterns = [
    /\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d+\.\d+\b/,
  ];

  const addForbidden = (term) => {
    const clean = String(term ?? "").trim();
    if (!clean) return;
    forbiddenPatterns.push(new RegExp(escapeRegExp(clean), "i"));
  };

  const envTerms = process.env.HERDR_DOC_DENYLIST || "";
  if (envTerms.trim()) {
    for (const item of envTerms.split(/[\r\n,]+/)) {
      addForbidden(item);
    }
  }

  const fileCandidates = [
    process.env.HERDR_DOC_DENYLIST_FILE,
    path.join(REPO_ROOT, ".project", "doc-denylist.json"),
    path.join(REPO_ROOT, ".project", "doc-denylist.txt"),
  ].filter(Boolean);

  for (const filePath of fileCandidates) {
    if (!fs.existsSync(filePath)) continue;
    const raw = fs.readFileSync(filePath, "utf8");
    if (filePath.endsWith(".json")) {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) {
        for (const item of parsed) addForbidden(item);
      } else if (parsed && typeof parsed === "object") {
        for (const item of parsed.forbidden || []) addForbidden(item);
        for (const pair of parsed.replace || []) {
          if (Array.isArray(pair) && pair.length >= 2) {
            sanitizeMap.push([String(pair[0]), String(pair[1])]);
          }
        }
      }
    } else {
      for (const line of raw.split(/\r?\n/)) {
        const trimmed = line.trim();
        if (!trimmed || trimmed.startsWith("#")) continue;
        addForbidden(trimmed);
      }
    }
  }

  return { sanitizeMap, forbiddenPatterns };
}

const { sanitizeMap: SANITIZE_MAP, forbiddenPatterns: FORBIDDEN_PATTERNS } = loadLeakConfig();

export function sanitizeText(str) {
  let out = String(str ?? "");
  for (const [from, to] of SANITIZE_MAP) {
    out = out.replaceAll(from, to);
  }
  return out;
}

export function assertSanitized(html, label) {
  for (const re of FORBIDDEN_PATTERNS) {
    const m = html.match(re);
    if (m) {
      throw new Error(`Sanitization check failed for ${label}: matched ${re} (${m[0]})`);
    }
  }
}

export function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

// Sanitize GPUI tree text children in-place using any externally loaded SANITIZE_MAP.
export function sanitizeTree(node, ctx = {}) {
  if (!node || typeof node !== "object" || !node.__isElement) return node;

  if (node._props && typeof node._props.text === "string") {
    node._props.text = sanitizeText(node._props.text);
  }
  for (let i = 0; i < node._children.length; i++) {
    const c = node._children[i];
    if (typeof c === "string") {
      node._children[i] = sanitizeText(c);
    } else if (c && typeof c === "object") {
      sanitizeTree(c, ctx);
    }
  }
  return node;
}
