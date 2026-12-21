// Shared git safety helpers for worktree clean, branch merge preview/exec, and unmerged-branch checks.

import { exec } from "herdr";
import { isMachineOffline } from "./preflight.js";
import { machineDisplayLabel } from "./queue.js";
import { isValidBranchName, resolveRunExecTarget } from "./git_refs.js";

export * from "./git_diff.js";
export { isValidBranchName, resolveRunExecTarget };

export async function formatUnmergedCleanMessage(view, run, data, cachedDiff = null) {
  let dirtyCount = data?.dirty_count ?? data?.dirty_files;
  if (dirtyCount == null && data?.dirty && run?.worktree) {
    const diff = cachedDiff || (
      typeof view?.client?.inspectRunDiff === "function"
        ? await view.client.inspectRunDiff(run).catch(() => null)
        : null
    );
    if (diff && typeof diff.statusPorcelain === "string" && diff.statusPorcelain.trim()) {
      dirtyCount = diff.statusPorcelain.split("\n").filter((l) => l.trim()).length;
    }
  }
  const commitCount = Number(data?.commit_count ?? 0) || 0;
  const dirtyText = dirtyCount != null
    ? `${dirtyCount} dirty file(s)`
    : (data?.dirty ? "uncommitted changes" : "0 dirty file(s)");
  return `Worktree for ${run?.id || "run"} has ${dirtyText} and ${commitCount} unmerged commit(s). Click "Confirm force clean" to remove (--yes).`;
}

export async function previewBranchMerge(run, identityCtx = null) {
  const branch = String(run?.branch || "").trim();
  const repo = String(run?.repo || "").trim();
  if (!isValidBranchName(branch)) {
    return {
      ok: false,
      error: `Refusing invalid branch name: "${branch || "(empty)"}"`,
    };
  }
  if (!repo) {
    return { ok: false, error: "No repository path linked to this run." };
  }
  const target = resolveRunExecTarget(run, identityCtx);
  if (!target.ok) {
    return { ok: false, error: target.error };
  }
  const opts = { cwd: repo, on: target.on, timeout: 15000 };
  const headRes = await exec("git", ["rev-parse", "--abbrev-ref", "HEAD"], opts);
  if (headRes.code !== 0) {
    return {
      ok: false,
      error: (headRes.stderr || headRes.stdout || "git rev-parse failed").trim(),
    };
  }
  const currentBranch = (headRes.stdout || "").trim() || "HEAD";
  const countRes = await exec("git", ["rev-list", "--count", `HEAD..${branch}`], opts);
  if (countRes.code !== 0) {
    return {
      ok: false,
      error: (countRes.stderr || countRes.stdout || "git rev-list failed").trim(),
    };
  }
  const commitCount = Number((countRes.stdout || "0").trim()) || 0;
  return {
    ok: true,
    branch,
    currentBranch,
    commitCount,
  };
}

export async function mergeBranch(run, branchOverride = "", identityCtx = null) {
  const branch = String(branchOverride || run?.branch || "").trim();
  const repo = String(run?.repo || "").trim();
  if (!isValidBranchName(branch)) {
    return {
      ok: false,
      error: `Refusing invalid branch name: "${branch || "(empty)"}"`,
    };
  }
  if (!repo) {
    return { ok: false, error: "No repository path linked to this run." };
  }
  const target = resolveRunExecTarget(run, identityCtx);
  if (!target.ok) {
    return { ok: false, error: target.error };
  }
  const res = await exec("git", ["merge", "--no-ff", "--", branch], {
    cwd: repo,
    on: target.on,
    timeout: 30000,
  });
  if (res.code !== 0) {
    return {
      ok: false,
      error: (res.stderr || res.stdout || "git merge failed").trim(),
    };
  }
  return { ok: true, branch, repo };
}

export async function checkLinkedBranchMergeState(run, connectedMachines = [], identityCtx = null) {
  const branch = String(run?.branch || "").trim();
  const repo = String(run?.repo || "").trim();
  if (!branch || !repo) {
    return { unmerged: false };
  }
  if (branch.startsWith("-")) {
    return {
      unmerged: true,
      branch,
      currentBranch: "HEAD",
      commitCount: 0,
      message: `Branch "${branch}" has an invalid leading "-"; merge status cannot be verified. Click "Confirm Approve & Close" to close anyway.`,
    };
  }
  if (run?.identity_state === "unresolved") {
    return {
      unmerged: true,
      branch,
      currentBranch: "HEAD",
      commitCount: 0,
      message: `Run identity is unresolved; cannot verify whether ${branch} is merged. Click "Confirm Approve & Close" to close anyway.`,
    };
  }
  if (isMachineOffline(run?.machine, connectedMachines, identityCtx)) {
    const machLabel = machineDisplayLabel(run?.machine, identityCtx) || run?.machine;
    return {
      unmerged: true,
      branch,
      currentBranch: "HEAD",
      commitCount: 0,
      message: `Machine ${machLabel} is offline; cannot verify whether ${branch} is merged. Click "Confirm Approve & Close" to close anyway.`,
    };
  }
  const target = resolveRunExecTarget(run, identityCtx);
  if (!target.ok) {
    return {
      unmerged: true,
      branch,
      currentBranch: "HEAD",
      commitCount: 0,
      message: `${target.error} Click "Confirm Approve & Close" to close anyway.`,
    };
  }
  const opts = { cwd: repo, on: target.on, timeout: 15000 };
  const refName = `refs/heads/${branch}`;
  const showRef = await exec("git", ["show-ref", "--verify", "--quiet", refName], opts);
  if (showRef.code !== 0) {
    if (showRef.code === 1 && !(showRef.stderr || "").trim() && !run.worktree_kept) {
      return { unmerged: false };
    }
    return {
      unmerged: true,
      branch,
      currentBranch: "HEAD",
      commitCount: 0,
      message: `Could not verify merge status for branch ${branch}. Click "Confirm Approve & Close" to close anyway.`,
    };
  }
  const headRes = await exec("git", ["rev-parse", "--abbrev-ref", "HEAD"], opts);
  const currentBranch = headRes.code === 0 ? ((headRes.stdout || "").trim() || "HEAD") : "HEAD";
  const ancRes = await exec("git", ["merge-base", "--is-ancestor", refName, "HEAD"], opts);
  if (ancRes.code === 0) {
    return { unmerged: false };
  }
  const countRes = await exec("git", ["rev-list", "--count", `HEAD..${branch}`], opts).catch(() => ({ code: 1, stdout: "0" }));
  const commitCount = countRes.code === 0 ? (Number((countRes.stdout || "0").trim()) || 0) : 0;
  return {
    unmerged: true,
    branch,
    currentBranch,
    commitCount,
    message: `Branch ${branch} is not merged into ${currentBranch} (${commitCount} commit(s) ahead). Click "Confirm Approve & Close" to close anyway.`,
  };
}
