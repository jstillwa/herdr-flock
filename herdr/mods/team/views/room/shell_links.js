// File-path link extraction and direct Remote Files opener for Room drawer Shells peek.

import { checking, openOverlay } from "herdr";

const FILE_URI_RE = /^file:\/\/([^/]*)(\/.*)$/i;
const DIAG_LINE_RE = /^(.*?)(?:#L(\d+)(?:C(\d+)|(?:-L?|\.\.)\d+)?|:(\d+)(?::(\d+)|-\d+)?)$/i;
const LINK_TOKEN_RE =
  /(^|[\s"'`(\[:=])((?:file:\/\/[^\s"'`<>()[\]]+|(?:\/[A-Za-z0-9._@+-]{2,}|~\/[A-Za-z0-9._@+-]+|\.\.?\/[A-Za-z0-9._@+-]+)(?:\/[A-Za-z0-9._@+-]+)*\/?|[A-Za-z0-9._-]+\/[A-Za-z0-9._/-]+\.[A-Za-z][A-Za-z0-9]*)(?::\d+(?::\d+|-\d+)?|#L\d+(?:C\d+|(?:-L?|\.\.)\d+)?)?)/gi;

function normalizePosix(rawPath) {
  const input = String(rawPath || "");
  if (!input) return "";
  const isAbs = input.startsWith("/");
  const stack = [];
  for (const seg of input.split("/")) {
    if (!seg || seg === ".") continue;
    if (seg === "..") {
      if (stack.length > 0 && stack[stack.length - 1] !== "..") {
        stack.pop();
      } else if (!isAbs) {
        stack.push("..");
      }
    } else {
      stack.push(seg);
    }
  }
  if (isAbs) return "/" + stack.join("/");
  return stack.join("/") || ".";
}

function joinPosix(base, rel) {
  const b = String(base || "");
  const r = String(rel || "");
  if (!b) return normalizePosix(r);
  if (!r) return b;
  if (r.startsWith("/")) return normalizePosix(r);
  const combined = b.endsWith("/") ? `${b}${r}` : `${b}/${r}`;
  if (combined.startsWith("~/")) {
    const rest = normalizePosix(combined.slice(2));
    return rest === "." ? "~" : `~/${rest}`;
  }
  return normalizePosix(combined);
}

function decodeFileUri(raw) {
  const m = FILE_URI_RE.exec(raw);
  if (!m) return "";
  let decoded = m[2];
  try {
    decoded = decodeURIComponent(m[2]);
  } catch {
    decoded = m[2];
  }
  if (/^\/[A-Za-z]:\//.test(decoded)) return decoded.slice(1);
  return decoded;
}

function trimTrailingPunctuation(token) {
  let out = String(token || "");
  while (out.length > 1) {
    const last = out[out.length - 1];
    if (last === "," || last === ";" || last === "." || last === ":" || last === "'" || last === '"' || last === ")" || last === "]") {
      out = out.slice(0, -1);
      continue;
    }
    break;
  }
  return out;
}

export function resolveShellFilePath(rawToken, cwd = "") {
  const cleaned = trimTrailingPunctuation(String(rawToken || "").trim());
  if (!cleaned) return { path: "", line: null, column: null };

  let candidate = cleaned;
  let line = null;
  let column = null;

  if (/^file:\/\//i.test(candidate)) {
    candidate = decodeFileUri(candidate);
    if (!candidate) return { path: "", line: null, column: null };
  } else {
    const dm = DIAG_LINE_RE.exec(candidate);
    if (dm && dm[1]) {
      candidate = dm[1];
      const rawLine = dm[2] || dm[4];
      const rawCol = dm[3] || dm[5];
      if (rawLine) {
        const nLine = Number(rawLine);
        if (Number.isFinite(nLine) && nLine >= 1) line = Math.floor(nLine);
      }
      if (line !== null && rawCol) {
        const nCol = Number(rawCol);
        if (Number.isFinite(nCol) && nCol >= 1) column = Math.floor(nCol);
      }
    }
  }

  if (!candidate || /[\0\r\n]/.test(candidate)) {
    return { path: "", line: null, column: null };
  }
  if (candidate === "~" || candidate.startsWith("~/")) {
    if (candidate === "~") return { path: "~", line, column };
    const rest = normalizePosix(candidate.slice(2));
    return { path: rest === "." ? "~" : `~/${rest}`, line, column };
  }
  if (candidate.startsWith("/")) {
    return { path: normalizePosix(candidate), line, column };
  }
  const cleanCwd = String(cwd || "").trim();
  if (cleanCwd && (cleanCwd.startsWith("/") || cleanCwd === "~" || cleanCwd.startsWith("~/"))) {
    return { path: joinPosix(cleanCwd, candidate), line, column };
  }
  return { path: normalizePosix(candidate), line, column };
}

export function parseLineFileLinks(lineText, cwd = "") {
  const text = String(lineText ?? "");
  if (!text) return [{ kind: "text", text: "" }];

  const segments = [];
  let cursor = 0;
  LINK_TOKEN_RE.lastIndex = 0;
  let m;

  while ((m = LINK_TOKEN_RE.exec(text)) !== null) {
    const prefix = m[1] || "";
    const fullMatch = m[2] || "";
    const tokenStart = m.index + prefix.length;

    // Avoid matching inside URLs (e.g. https://host:8080/path.js) or // comments or user@host/path.
    const charBefore = tokenStart > 0 ? text[tokenStart - 1] : "";
    const wsIdx = text.lastIndexOf(" ", tokenStart - 1);
    const tabIdx = text.lastIndexOf("\t", tokenStart - 1);
    const wordStart = Math.max(wsIdx, tabIdx) + 1;
    const wordBefore = text.slice(wordStart, tokenStart);
    if (
      charBefore === "/" ||
      wordBefore.includes("://")
    ) {
      continue;
    }
    if (
      !fullMatch.startsWith("/") &&
      !fullMatch.startsWith("~/") &&
      !fullMatch.startsWith("./") &&
      !fullMatch.startsWith("../") &&
      !/^file:\/\//i.test(fullMatch) &&
      /[A-Za-z0-9_@-]/.test(charBefore)
    ) {
      continue;
    }

    const raw = trimTrailingPunctuation(fullMatch);
    if (!raw || /^https?:\/\//i.test(raw)) continue;

    // Skip bare slash-separated words with no dot-extension or explicit prefix, and skip root "/".
    if (raw === "/") continue;

    const resolved = resolveShellFilePath(raw, cwd);
    if (!resolved.path) continue;

    if (tokenStart > cursor) {
      segments.push({ kind: "text", text: text.slice(cursor, tokenStart) });
    }
    segments.push({
      kind: "link",
      raw,
      path: resolved.path,
      line: resolved.line,
      column: resolved.column,
    });
    cursor = tokenStart + raw.length;
    LINK_TOKEN_RE.lastIndex = cursor;
  }

  if (cursor < text.length) {
    segments.push({ kind: "text", text: text.slice(cursor) });
  }
  return segments.length > 0 ? segments : [{ kind: "text", text }];
}

export function openRemoteFilesFromShell(shell, targetPath, opts = {}) {
  if (checking()) return false;
  if (!shell || shell.isLocal || shell.offline) return false;
  const machine = String(shell.machine || "").trim();
  const cleanPath = String(targetPath || "").trim();
  if (!machine || !cleanPath) return false;

  openOverlay({
    mod: "remote-files",
    kind: "window",
    key: "remote-files",
    width: 840,
    height: 640,
    props: {
      machine,
      path: cleanPath,
      raw: typeof opts.raw === "string" ? opts.raw : cleanPath,
      cwd: shell.cwd || null,
      terminal: shell.peekAddress || shell.address || null,
      line: typeof opts.line === "number" ? opts.line : null,
      column: typeof opts.column === "number" ? opts.column : null,
    },
  });
  return true;
}
