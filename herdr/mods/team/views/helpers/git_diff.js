// Pure unified-diff parser and line-comment formatting helpers for the Review & Merge cockpit.

function unquoteGitPath(raw) {
  const clean = String(raw || "").trim();
  if (clean.length >= 2 && clean.startsWith('"') && clean.endsWith('"')) {
    return clean.slice(1, -1).replace(/\\"/g, '"').replace(/\\\\/g, "\\");
  }
  return clean;
}

export function parsePorcelainEntries(statusPorcelain = "") {
  const entries = [];
  for (const rawLine of String(statusPorcelain || "").split(/\r?\n/)) {
    const line = rawLine.replace(/\r$/, "");
    if (!line.trim()) continue;
    const xy = line.length >= 2 ? line.slice(0, 2) : "??";
    let rest = line.length >= 4 && line[2] === " " ? line.slice(3) : line.trim();
    if ((xy[0] === "R" || xy[1] === "R" || xy[0] === "C" || xy[1] === "C") && rest.includes(" -> ")) {
      rest = rest.split(" -> ").slice(-1)[0];
    }
    const path = unquoteGitPath(rest);
    if (!path) continue;
    entries.push({ path, code: xy.trim() || "M" });
  }
  return entries;
}

function stripDiffPrefix(rawPath) {
  const clean = unquoteGitPath(rawPath);
  if (clean === "/dev/null") return "";
  if (clean.startsWith("a/") || clean.startsWith("b/")) return clean.slice(2);
  return clean;
}

function parseDiffGitHeaderPaths(headerLine) {
  const rest = headerLine.slice("diff --git ".length).trim();
  const m = rest.match(/^"?a\/(.+?)"?\s+"?b\/(.+?)"?$/);
  if (m) return { oldPath: m[1], newPath: m[2] };
  const parts = rest.split(/\s+/);
  if (parts.length >= 2) {
    return {
      oldPath: stripDiffPrefix(parts[0]),
      newPath: stripDiffPrefix(parts.slice(1).join(" ")),
    };
  }
  return { oldPath: "", newPath: "" };
}

function applyDiffHeaderLine(curFile, line) {
  if (line.startsWith("\\") && curFile.hunks.length > 0) {
    curFile.hunks[curFile.hunks.length - 1].lines.push({
      kind: "meta",
      oldLine: null,
      newLine: null,
      lineNum: null,
      text: line,
      raw: line,
    });
    return;
  }
  if (line.startsWith("new file mode ")) {
    curFile.status = "A";
    return;
  }
  if (line.startsWith("deleted file mode ")) {
    curFile.status = "D";
    return;
  }
  if (line.startsWith("rename from ")) {
    curFile.status = "R";
    curFile.oldPath = unquoteGitPath(line.slice("rename from ".length));
    return;
  }
  if (line.startsWith("rename to ")) {
    curFile.status = "R";
    curFile.path = unquoteGitPath(line.slice("rename to ".length));
    return;
  }
  if (line.startsWith("Binary files ") && line.endsWith(" differ")) {
    curFile.binary = true;
    return;
  }
  if (line.startsWith("--- ")) {
    const p = stripDiffPrefix(line.slice(4));
    if (!p) curFile.status = "A";
    else if (!curFile.oldPath) curFile.oldPath = p;
    return;
  }
  if (line.startsWith("+++ ")) {
    const p = stripDiffPrefix(line.slice(4));
    if (!p) curFile.status = "D";
    else curFile.path = p;
  }
}

function appendHunkContentLine(ctx, line) {
  if (line.startsWith("+")) {
    const lineNum = ctx.curNew;
    ctx.curNew += 1;
    ctx.remNew = Math.max(0, ctx.remNew - 1);
    ctx.curFile.insertions += 1;
    ctx.curHunk.lines.push({ kind: "add", oldLine: null, newLine: lineNum, lineNum, text: line.slice(1), raw: line });
  } else if (line.startsWith("-")) {
    const lineNum = ctx.curOld;
    ctx.curOld += 1;
    ctx.remOld = Math.max(0, ctx.remOld - 1);
    ctx.curFile.deletions += 1;
    ctx.curHunk.lines.push({ kind: "del", oldLine: lineNum, newLine: null, lineNum, text: line.slice(1), raw: line });
  } else if (line.startsWith("\\")) {
    ctx.curHunk.lines.push({ kind: "meta", oldLine: null, newLine: null, lineNum: null, text: line, raw: line });
  } else {
    const oldN = ctx.curOld;
    const newN = ctx.curNew;
    ctx.curOld += 1;
    ctx.curNew += 1;
    ctx.remOld = Math.max(0, ctx.remOld - 1);
    ctx.remNew = Math.max(0, ctx.remNew - 1);
    ctx.curHunk.lines.push({
      kind: "ctx",
      oldLine: oldN,
      newLine: newN,
      lineNum: newN,
      text: line.startsWith(" ") ? line.slice(1) : line,
      raw: line,
    });
  }
  if (ctx.remOld === 0 && ctx.remNew === 0) ctx.curHunk = null;
}

export function parseUnifiedDiff(rawDiff = "", statusPorcelain = "") {
  const files = [];
  const ctx = { curFile: null, curHunk: null, curOld: 0, curNew: 0, remOld: 0, remNew: 0 };

  const ensureFile = (path, oldPath = "") => {
    const rec = {
      path: path || oldPath || "(unknown)",
      oldPath: oldPath || path || "",
      status: "M",
      binary: false,
      dirty: false,
      insertions: 0,
      deletions: 0,
      hunks: [],
    };
    files.push(rec);
    ctx.curFile = rec;
    ctx.curHunk = null;
    ctx.remOld = 0;
    ctx.remNew = 0;
    return rec;
  };

  const lines = String(rawDiff || "").split(/\r?\n/);
  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i];
    if (line.startsWith("diff --git ")) {
      const { oldPath, newPath } = parseDiffGitHeaderPaths(line);
      ensureFile(newPath || oldPath, oldPath);
      continue;
    }
    if (!ctx.curFile) {
      if (line.startsWith("--- ") || line.startsWith("@@ ")) ensureFile("diff");
      else continue;
    }
    const inActiveHunk = Boolean(ctx.curHunk && (ctx.remOld > 0 || ctx.remNew > 0));
    if (!inActiveHunk) {
      if (line.startsWith("@@ ")) {
        const hm = line.match(/^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$/);
        if (hm) {
          ctx.curOld = Number(hm[1]) || 0;
          ctx.remOld = hm[2] !== undefined ? Number(hm[2]) : 1;
          ctx.curNew = Number(hm[3]) || 0;
          ctx.remNew = hm[4] !== undefined ? Number(hm[4]) : 1;
          ctx.curHunk = { header: line, oldStart: ctx.curOld, newStart: ctx.curNew, lines: [] };
          ctx.curFile.hunks.push(ctx.curHunk);
          if (ctx.remOld === 0 && ctx.remNew === 0) ctx.curHunk = null;
          continue;
        }
      }
      if (!ctx.curHunk) applyDiffHeaderLine(ctx.curFile, line);
      continue;
    }
    if (line === "" && i === lines.length - 1) continue;
    appendHunkContentLine(ctx, line);
  }

  const byPath = new Map(files.map((f) => [f.path, f]));
  for (const entry of parsePorcelainEntries(statusPorcelain)) {
    const existing = byPath.get(entry.path);
    if (existing) {
      existing.dirty = true;
    } else {
      const added = {
        path: entry.path,
        oldPath: entry.path,
        status: entry.code === "??" ? "?" : entry.code.slice(0, 1) || "M",
        binary: false,
        dirty: true,
        insertions: 0,
        deletions: 0,
        hunks: [],
      };
      files.push(added);
      byPath.set(entry.path, added);
    }
  }

  let totalInsertions = 0;
  let totalDeletions = 0;
  for (const f of files) {
    totalInsertions += f.insertions;
    totalDeletions += f.deletions;
  }

  return {
    files,
    totalInsertions,
    totalDeletions,
  };
}

export function formatLineCommentBody(selectedLine, commentText) {
  const comment = String(commentText || "").trim();
  if (!comment) return "";
  if (!selectedLine || !selectedLine.file) {
    return `Review comment:\n${comment}`;
  }
  const loc = selectedLine.lineNum != null
    ? `${selectedLine.file}:${selectedLine.lineNum}`
    : selectedLine.file;
  const sideLabel = selectedLine.kind === "add"
    ? "+"
    : (selectedLine.kind === "del" ? "-" : "ctx");
  const snippet = String(selectedLine.text || "").trim().slice(0, 140);
  if (snippet) {
    return `Review comment on \`${loc}\` (${sideLabel}):\n> ${snippet}\n\n${comment}`;
  }
  return `Review comment on \`${loc}\` (${sideLabel}):\n\n${comment}`;
}

export function formatLineSteerMessage(beadId, selectedLine, commentText) {
  const comment = String(commentText || "").trim();
  if (!comment) return "";
  const bid = String(beadId || "").trim() || "bead";
  if (!selectedLine || !selectedLine.file) {
    return `Review comment on ${bid}: ${comment}`;
  }
  const loc = selectedLine.lineNum != null
    ? `${selectedLine.file}:${selectedLine.lineNum}`
    : selectedLine.file;
  return `Review comment on ${bid} (${loc}): ${comment}`;
}
