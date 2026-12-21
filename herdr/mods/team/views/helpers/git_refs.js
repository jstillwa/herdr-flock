// Pure git ref validation and run execution-target resolution helpers (leaf layer).

import { isCanonicalMachine, routeForCanonicalMachine } from "./identity.js";

const DISALLOWED_BRANCH_REFS = new Set(["HEAD", "FETCH_HEAD", "ORIG_HEAD", "MERGE_HEAD"]);

export function isValidBranchName(branch) {
  const clean = String(branch || "").trim();
  if (!clean || clean.startsWith("-") || DISALLOWED_BRANCH_REFS.has(clean)) return false;
  if (clean.includes("..") || clean.includes("//") || clean.startsWith("/") || clean.endsWith("/")) return false;
  if (clean.endsWith(".") || clean.endsWith(".lock")) return false;
  if (/[\s~^:?*[\\\x00-\x1f\x7f]/.test(clean)) return false;
  return true;
}

export function resolveRunExecTarget(run, identityCtx = null, opts = {}) {
  const requireWorktree = opts?.requireWorktree;
  if (requireWorktree !== undefined) {
    if (!run || (requireWorktree && !run.worktree) || (!requireWorktree && !run.worktree && !(run.repo && run.branch))) {
      return {
        ok: false,
        on: null,
        error: requireWorktree ? "No worktree recorded for run" : "No worktree or branch recorded for run",
      };
    }
  }
  if (run?.identity_state === "unresolved") {
    return { ok: false, on: null, error: "Run identity is unresolved; repair before running git operations." };
  }
  const mach = String(run?.machine || "").trim();
  if (isCanonicalMachine(mach)) {
    const route = routeForCanonicalMachine(mach, identityCtx);
    if (!route.ok) {
      return { ok: false, on: null, error: route.error || `Machine ${mach} is unreachable.` };
    }
    return { ok: true, on: route.on };
  }
  if (identityCtx) {
    return { ok: false, on: null, error: `Run machine '${mach || "local"}' is unresolved.` };
  }
  return { ok: true, on: !mach || mach === "local" ? null : mach };
}
