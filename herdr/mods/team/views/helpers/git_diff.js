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

export function parseUnifiedDiff(rawDiff = "", statusPorcelain = "") {
  const files = [];
  let curFile = null;
  let curHunk = null;
  let curOld = 0;
  let curNew = 0;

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
    curFile = rec;
    curHunk = null;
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
    if (!curFile) {
      if (line.startsWith("--- ") || line.startsWith("@@ ")) {
        ensureFile("diff");
      } else {
        continue;
      }
    }
    if (line.startsWith("new file mode ")) {
      curFile.status = "A";
      continue;
    }
    if (line.startsWith("deleted file mode ")) {
      curFile.status = "D";
      continue;
    }
    if (line.startsWith("rename from ")) {
      curFile.status = "R";
      curFile.oldPath = unquoteGitPath(line.slice("rename from ".length));
      continue;
    }
    if (line.startsWith("rename to ")) {
      curFile.status = "R";
      curFile.path = unquoteGitPath(line.slice("rename to ".length));
      continue;
    }
    if (line.startsWith("Binary files ") && line.endsWith(" differ")) {
      curFile.binary = true;
      continue;
    }
    if (line.startsWith("--- ")) {
      const p = stripDiffPrefix(line.slice(4));
      if (!p) curFile.status = "A";
      else if (!curFile.oldPath) curFile.oldPath = p;
      continue;
    }
    if (line.startsWith("+++ ")) {
      const p = stripDiffPrefix(line.slice(4));
      if (!p) {
        curFile.status = "D";
      } else {
        curFile.path = p;
      }
      continue;
    }
    if (line.startsWith("@@ ")) {
      const hm = line.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$/);
      if (hm) {
        curOld = Number(hm[1]) || 0;
        curNew = Number(hm[2]) || 0;
        curHunk = {
          header: line,
          oldStart: curOld,
          newStart: curNew,
          lines: [],
        };
        curFile.hunks.push(curHunk);
        continue;
      }
    }
    if (!curHunk) continue;
    if (line === "" && i === lines.length - 1) continue;

    if (line.startsWith("+")) {
      const lineNum = curNew;
      curNew += 1;
      curFile.insertions += 1;
      curHunk.lines.push({
        kind: "add",
        oldLine: null,
        newLine: lineNum,
        lineNum,
        text: line.slice(1),
        raw: line,
      });
    } else if (line.startsWith("-")) {
      const lineNum = curOld;
      curOld += 1;
      curFile.deletions += 1;
      curHunk.lines.push({
        kind: "del",
        oldLine: lineNum,
        newLine: null,
        lineNum,
        text: line.slice(1),
        raw: line,
      });
    } else if (line.startsWith("\\")) {
      curHunk.lines.push({
        kind: "meta",
        oldLine: null,
        newLine: null,
        lineNum: null,
        text: line,
        raw: line,
      });
    } else {
      const oldN = curOld;
      const newN = curNew;
      curOld += 1;
      curNew += 1;
      curHunk.lines.push({
        kind: "ctx",
        oldLine: oldN,
        newLine: newN,
        lineNum: newN,
        text: line.startsWith(" ") ? line.slice(1) : line,
        raw: line,
      });
    }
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
