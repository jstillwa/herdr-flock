// Pure path, URI, language, and formatting helpers for remote-files.

const LANG_MAP = {
  ts: "js",
  tsx: "js",
  mts: "js",
  cts: "js",
  jsx: "js",
  mjs: "js",
  cjs: "js",
  js: "js",
  py: "python",
  pyi: "python",
  rs: "rust",
  go: "go",
  sh: "bash",
  bash: "bash",
  zsh: "bash",
  toml: "yaml",
  yaml: "yaml",
  yml: "yaml",
  json: "json",
  jsonc: "json",
  md: "markdown",
  markdown: "markdown",
  mdx: "markdown",
  mkd: "markdown",
  html: "html",
  htm: "html",
  svelte: "html",
  vue: "html",
  css: "css",
  scss: "css",
  sql: "sql",
  c: "c",
  h: "c",
  cc: "cpp",
  cpp: "cpp",
  hpp: "cpp",
  java: "java",
  rb: "ruby",
  txt: "txt",
};

const MARKDOWN_EXTS = new Set(["md", "markdown", "mdx", "mkd"]);

export function validateRemoteMachine(machine) {
  const m = String(machine ?? "").trim();
  if (!m) return { ok: false, error: "Remote machine is required" };
  if (m.startsWith("-")) return { ok: false, error: `Invalid machine name '${m}'` };
  if (/[\0\r\n]/.test(m)) return { ok: false, error: "Invalid control character in machine name" };
  return { ok: true, machine: m };
}

export function normalizePosixPath(rawPath) {
  const input = String(rawPath ?? "");
  if (!input) return "";
  const isAbs = input.startsWith("/");
  const parts = input.split("/");
  const stack = [];
  for (const seg of parts) {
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

export function basenamePosix(filePath) {
  const s = String(filePath ?? "").replace(/\/+$/, "");
  if (!s) return "";
  const idx = s.lastIndexOf("/");
  return idx >= 0 ? s.slice(idx + 1) : s;
}

export function dirnamePosix(filePath) {
  const s = String(filePath ?? "").replace(/\/+$/, "");
  if (!s || s === "/") return "/";
  const idx = s.lastIndexOf("/");
  if (idx < 0) return ".";
  if (idx === 0) return "/";
  return s.slice(0, idx);
}

export function joinPosix(base, rel) {
  const b = String(base ?? "");
  const r = String(rel ?? "");
  if (!b) return r;
  if (!r) return b;
  if (r.startsWith("/")) return normalizePosixPath(r);
  const combined = b.endsWith("/") ? `${b}${r}` : `${b}/${r}`;
  if (combined.startsWith("~/")) {
    const rest = normalizePosixPath(combined.slice(2));
    return rest === "." ? "~" : `~/${rest}`;
  }
  if (combined.startsWith("/")) return normalizePosixPath(combined);
  return normalizePosixPath(combined);
}

function stripDiagnosticSuffix(raw, hasLine) {
  if (!hasLine) return raw;
  // Strip #L5, #L5-L12, #L5-12, #L5C2, :5, :5:10, :5-12
  return raw
    .replace(/#L\d+(?:C\d+|(?:-L?|\.\.)\d+)?$/i, "")
    .replace(/:\d+(?::\d+|-\d+)?$/, "");
}

function decodeFileUri(raw) {
  const m = /^file:\/\/([^/]*)(\/.*)$/i.exec(raw);
  if (!m) return null;
  let decoded;
  try {
    decoded = decodeURIComponent(m[2]);
  } catch {
    decoded = m[2];
  }
  // Windows drive URI like file:///C:/foo -> C:/foo
  if (/^\/[A-Za-z]:\//.test(decoded)) {
    return decoded.slice(1);
  }
  return decoded;
}

export function resolveRemoteLinkPath(link, source) {
  if (!link || typeof link !== "object") {
    return { path: "", line: null, column: null };
  }
  const line = typeof link.line === "number" && Number.isFinite(link.line) && link.line >= 1 ? Math.floor(link.line) : null;
  const column =
    line !== null && typeof link.column === "number" && Number.isFinite(link.column) && link.column >= 1
      ? Math.floor(link.column)
      : null;

  let candidate = typeof link.path === "string" && link.path ? link.path : String(link.raw ?? "");
  candidate = candidate.trim();
  if (!candidate) return { path: "", line, column };

  if (/^file:\/\//i.test(candidate)) {
    const uriPath = decodeFileUri(candidate);
    if (!uriPath) return { path: "", line: null, column: null };
    candidate = uriPath;
  } else if (link.path == null) {
    candidate = stripDiagnosticSuffix(candidate, line !== null);
  }

  if (/[\0\r\n]/.test(candidate)) {
    return { path: "", line: null, column: null };
  }

  // Windows drive path stays verbatim
  if (/^[A-Za-z]:[\\/]/.test(candidate)) {
    return { path: candidate, line, column };
  }

  // Tilde path stays tilde-prefixed (remote shell expands $HOME)
  if (candidate === "~" || candidate.startsWith("~/")) {
    if (candidate === "~") return { path: "~", line, column };
    const rest = normalizePosixPath(candidate.slice(2));
    return { path: rest === "." ? "~" : `~/${rest}`, line, column };
  }

  // Absolute POSIX path
  if (candidate.startsWith("/")) {
    return { path: normalizePosixPath(candidate), line, column };
  }

  // Relative POSIX path: resolve against source.cwd when present
  const cwd = typeof source?.cwd === "string" ? source.cwd.trim() : "";
  if (cwd && (cwd.startsWith("/") || cwd === "~" || cwd.startsWith("~/"))) {
    return { path: joinPosix(cwd, candidate), line, column };
  }
  return { path: normalizePosixPath(candidate), line, column };
}

export function extensionOfPath(filePath) {
  const base = basenamePosix(filePath);
  const dot = base.lastIndexOf(".");
  if (dot <= 0 || dot === base.length - 1) return "";
  return base.slice(dot + 1).toLowerCase();
}

export function isMarkdownPath(filePath) {
  return MARKDOWN_EXTS.has(extensionOfPath(filePath));
}

export function languageForPath(filePath) {
  const ext = extensionOfPath(filePath);
  if (!ext) return "txt";
  return LANG_MAP[ext] ?? ext;
}

export function formatBytes(bytes) {
  const n = Number(bytes);
  if (!Number.isFinite(n) || n < 0) return "0 B";
  if (n < 1024) return `${Math.floor(n)} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

export function defaultDownloadDest(homeDir, remotePath, subFolder = "Downloads") {
  const h = String(homeDir || "").replace(/\/+$/, "");
  const name = basenamePosix(remotePath) || "download";
  if (!h) return `${subFolder}/${name}`;
  return `${h}/${subFolder}/${name}`;
}

export function makeCopyPath(destPath, copyIndex = 1) {
  const dir = dirnamePosix(destPath);
  const base = basenamePosix(destPath);
  const dot = base.lastIndexOf(".");
  const stem = dot > 0 ? base.slice(0, dot) : base;
  const ext = dot > 0 ? base.slice(dot) : "";
  const nextName = `${stem} (${copyIndex})${ext}`;
  return dir === "/" ? `/${nextName}` : dir === "." ? nextName : `${dir}/${nextName}`;
}

export function offsetForLineCol(text, line, column = null) {
  const str = String(text ?? "");
  if (!line || line < 1) return 0;
  let curLine = 1;
  let idx = 0;
  while (curLine < line && idx < str.length) {
    const nl = str.indexOf("\n", idx);
    if (nl < 0) {
      idx = str.length;
      break;
    }
    idx = nl + 1;
    curLine += 1;
  }
  if (curLine < line) return str.length;
  if (column && column > 1) {
    const nextNl = str.indexOf("\n", idx);
    const lineEnd = nextNl < 0 ? str.length : nextNl;
    return Math.min(lineEnd, idx + (column - 1));
  }
  return idx;
}
