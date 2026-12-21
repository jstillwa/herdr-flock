"""Unit and integration tests for merged-branch detection, worktree teardown, and `team clean`."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from herdr_team.commands.clean import clean_all_runs, clean_run
from herdr_team.commands.complete import complete_bead
from herdr_team.worktrees import (
    create_worktree,
    is_branch_merged,
    remove_worktree,
    teardown_worktree_preserve_branch,
)
from tests._clean_fixtures import (
    _branch_exists,
    _commit_file,
    _FakeHc,
    _init_git_repo,
    _init_repo_with_submodule,
)


def test_is_branch_merged_detects_merged_and_unmerged(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    base_commit = _init_git_repo(repo)
    wt_root = tmp_path / "wts"

    wt = create_worktree(str(repo), str(wt_root), "bd-1", "run111111")
    wt_path = Path(wt["worktree"])
    branch = wt["branch"]

    assert is_branch_merged(str(repo), branch, "main") is True

    _commit_file(wt_path, "feature.txt", "new work\n", "feature work")
    assert is_branch_merged(str(repo), branch, "main") is False
    assert is_branch_merged(str(repo), branch) is False

    subprocess.run(
        ["git", "merge", "--no-ff", branch, "-m", "merge feature"], cwd=repo, check=True, capture_output=True
    )
    assert is_branch_merged(str(repo), branch, "main") is True
    assert is_branch_merged(str(repo), branch) is True
    assert base_commit != ""


def test_is_branch_merged_rejects_special_refs_and_flags(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    head_sha = _init_git_repo(repo)
    wt = create_worktree(str(repo), str(tmp_path / "wts"), "bd-1", "run111111")
    subprocess.run(["git", "update-ref", "refs/heads/HEAD", head_sha], cwd=repo, check=True)
    subprocess.run(["git", "update-ref", "refs/heads/-main", head_sha], cwd=repo, check=True)

    spy_calls: list[list[str]] = []

    def spy_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del input_text, cwd
        spy_calls.append(list(argv))
        raise AssertionError(f"Unexpected command execution: {argv}")

    for special in ("", "HEAD", "FETCH_HEAD", "ORIG_HEAD", "MERGE_HEAD", "-main", "--all"):
        assert is_branch_merged(str(repo), special, "main", runner=spy_runner) is False

    assert is_branch_merged(str(repo), wt["branch"], "-main", runner=spy_runner) is False
    assert spy_calls == []
    assert is_branch_merged(str(repo), "refs/heads/does-not-exist", "main") is False
    assert is_branch_merged(str(tmp_path / "missing-repo"), wt["branch"], "main") is False


def test_teardown_worktree_preserve_branch_dirty_and_clean_merged(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    base_commit = _init_git_repo(repo)
    wt_root = tmp_path / "wts"

    wt_dirty = create_worktree(str(repo), str(wt_root), "bd-dirty", "runaaaa11")
    dirty_path = Path(wt_dirty["worktree"])
    (dirty_path / "wip.txt").write_text("uncommitted work\n", encoding="utf-8")

    res_dirty = teardown_worktree_preserve_branch(
        str(repo),
        wt_dirty["worktree"],
        wt_dirty["branch"],
        base_commit,
        base_branch="main",
    )
    assert res_dirty["worktree_removed"] is True
    assert res_dirty["auto_committed"] is True
    assert res_dirty["branch_kept"] is True
    assert res_dirty["branch_deleted"] is False
    assert res_dirty["commit_count"] >= 1
    assert res_dirty["branch"] == wt_dirty["branch"]
    assert res_dirty["errors"] == []
    assert not dirty_path.exists()
    assert _branch_exists(repo, wt_dirty["branch"])

    wt_clean = create_worktree(str(repo), str(wt_root), "bd-clean", "runbbbb22")
    clean_path = Path(wt_clean["worktree"])
    _commit_file(clean_path, "merged.txt", "merged work\n", "merged work")
    subprocess.run(["git", "merge", "--ff-only", wt_clean["branch"]], cwd=repo, check=True, capture_output=True)

    res_clean = teardown_worktree_preserve_branch(
        str(repo),
        wt_clean["worktree"],
        wt_clean["branch"],
        base_commit,
        base_branch="main",
    )
    assert res_clean["worktree_removed"] is True
    assert res_clean["auto_committed"] is False
    assert res_clean["branch_kept"] is False
    assert res_clean["branch_deleted"] is True
    assert res_clean["errors"] == []
    assert not clean_path.exists()
    assert not _branch_exists(repo, wt_clean["branch"])


def test_teardown_worktree_preserve_branch_missing_and_empty_repo(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    base_commit = _init_git_repo(repo)
    wt_root = tmp_path / "wts"

    wt_missing = create_worktree(str(repo), str(wt_root), "bd-miss", "runcccc33")
    shutil.rmtree(wt_missing["worktree"])
    res_miss = teardown_worktree_preserve_branch(
        str(repo),
        wt_missing["worktree"],
        wt_missing["branch"],
        base_commit,
        base_branch="main",
    )
    assert res_miss["worktree_removed"] is True
    assert res_miss["branch_deleted"] is False
    assert res_miss["branch_kept"] is True
    assert res_miss["auto_committed"] is False
    assert res_miss["errors"] == []
    assert _branch_exists(repo, wt_missing["branch"])

    res_empty_repo = teardown_worktree_preserve_branch(
        "",
        str(tmp_path / "gone-wt"),
        "bead/bd-empty",
        base_commit,
    )
    assert res_empty_repo["worktree_removed"] is True
    assert res_empty_repo["branch_kept"] is True
    assert res_empty_repo["errors"] == []

    res_bad_repo = teardown_worktree_preserve_branch(
        str(tmp_path / "nonexistent-repo"),
        str(tmp_path / "gone-wt"),
        "bead/bd-badrepo",
        base_commit,
    )
    assert res_bad_repo["worktree_removed"] is False
    assert res_bad_repo["branch_deleted"] is False
    assert res_bad_repo["branch_kept"] is True
    assert res_bad_repo["errors"]


def test_teardown_worktree_preserve_branch_rejects_detached_and_mismatch(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    base_commit = _init_git_repo(repo)
    wt = create_worktree(str(repo), str(tmp_path / "wts"), "bd-det", "rundet00")
    wt_path = Path(wt["worktree"])
    (wt_path / "dirty.txt").write_text("keep me\n", encoding="utf-8")

    # Wrong expected branch -> refused before touching worktree
    res_mismatch = teardown_worktree_preserve_branch(
        str(repo),
        wt["worktree"],
        "bead/other-branch",
        base_commit,
    )
    assert res_mismatch["worktree_removed"] is False
    assert res_mismatch["errors"]
    assert wt_path.exists()

    # Empty branch -> refused
    res_empty = teardown_worktree_preserve_branch(str(repo), wt["worktree"], "", base_commit)
    assert res_empty["worktree_removed"] is False
    assert res_empty["errors"]
    assert wt_path.exists()

    # Detached HEAD -> refused
    subprocess.run(["git", "checkout", "--detach", "HEAD"], cwd=wt_path, check=True, capture_output=True)
    res_det = teardown_worktree_preserve_branch(str(repo), wt["worktree"], wt["branch"], base_commit)
    assert res_det["worktree_removed"] is False
    assert "detached HEAD" in res_det["errors"][0]
    assert wt_path.exists()


def test_teardown_worktree_preserve_branch_git_author_fallback(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    base_commit = _init_git_repo(repo)
    wt = create_worktree(str(repo), str(tmp_path / "wts"), "bd-auth", "runauth0")
    wt_path = Path(wt["worktree"])
    (wt_path / "wip.txt").write_text("author fallback\n", encoding="utf-8")

    seen_cmds: list[list[str]] = []

    def no_ident_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        seen_cmds.append(list(argv))
        if argv[:3] == ["git", "var", "GIT_AUTHOR_IDENT"]:
            return subprocess.CompletedProcess(argv, 128, stdout="", stderr="fatal: unable to auto-detect email")
        return subprocess.run(argv, input=input_text, cwd=cwd, check=False, text=True, capture_output=True)

    res = teardown_worktree_preserve_branch(
        str(repo),
        wt["worktree"],
        wt["branch"],
        base_commit,
        base_branch="main",
        runner=no_ident_runner,
    )
    assert res["worktree_removed"] is True
    assert res["auto_committed"] is True
    assert res["branch_kept"] is True
    assert _branch_exists(repo, wt["branch"])
    commit_cmds = [c for c in seen_cmds if "commit" in c]
    assert commit_cmds
    assert "user.name=herdr-team" in commit_cmds[0]
    assert "user.email=herdr-team@local" in commit_cmds[0]


def test_teardown_worktree_preserve_branch_empty_base_commit_protects_unmerged(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    wt = create_worktree(str(repo), str(tmp_path / "wts"), "bd-emptybc", "runebc00")
    wt_path = Path(wt["worktree"])
    _commit_file(wt_path, "unmerged.txt", "keep branch\n", "unmerged work")

    res = teardown_worktree_preserve_branch(
        str(repo),
        wt["worktree"],
        wt["branch"],
        "",
        base_branch="main",
    )
    assert res["worktree_removed"] is True
    assert res["branch_kept"] is True
    assert res["branch_deleted"] is False
    assert _branch_exists(repo, wt["branch"])


def test_remove_worktree_refuses_unmerged_branch_and_unregistered_path(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    wt_root = tmp_path / "wts"

    # Unrelated git repo is not a registered worktree of repo
    other_repo = tmp_path / "other"
    _init_git_repo(other_repo)
    subprocess.run(["git", "checkout", "-b", "bead/fake"], cwd=other_repo, check=True, capture_output=True)
    res_unreg = remove_worktree(str(repo), str(other_repo), branch="bead/fake", force=True)
    assert res_unreg["worktree_removed"] is False
    assert res_unreg["branch_deleted"] is False
    assert "not a registered worktree" in res_unreg["errors"][0]
    assert other_repo.exists()

    # Main repo path itself must never be force-removed
    res_main = remove_worktree(str(repo), str(repo), branch="main", force=True)
    assert res_main["worktree_removed"] is False
    assert "main repository" in res_main["errors"][0]
    assert repo.exists()

    # Subdirectory of a valid worktree must be refused
    wt = create_worktree(str(repo), str(wt_root), "bd-sub", "rsub1111")
    sub = Path(wt["worktree"]) / "nested"
    sub.mkdir()
    res_sub = remove_worktree(str(repo), str(sub), branch=wt["branch"], force=True)
    assert res_sub["worktree_removed"] is False
    assert "subdirectory" in res_sub["errors"][0]
    assert Path(wt["worktree"]).exists()

    # Direct call with unmerged branch refuses deleting branch unless allow_unmerged_branch=True
    _commit_file(Path(wt["worktree"]), "u.txt", "u\n", "unmerged")
    res_unm = remove_worktree(
        str(repo),
        wt["worktree"],
        branch=wt["branch"],
        base_branch="main",
        force=True,
    )
    assert res_unm["worktree_removed"] is True
    assert res_unm["branch_deleted"] is False
    assert res_unm["branch_kept"] is True
    assert _branch_exists(repo, wt["branch"])

    # Merged into base_branch succeeds even when main repo HEAD is on an unrelated pre-merge branch (C-272)
    pre_merge_head = subprocess.run(
        ["git", "rev-parse", "main"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()
    wt_m = create_worktree(str(repo), str(wt_root), "bd-otherhead", "rother11")
    _commit_file(Path(wt_m["worktree"]), "m.txt", "m\n", "merged into main")
    subprocess.run(
        ["git", "merge", "--no-ff", wt_m["branch"], "-m", "merge"], cwd=repo, check=True, capture_output=True
    )
    subprocess.run(
        ["git", "checkout", "-b", "unrelated-main-head", pre_merge_head], cwd=repo, check=True, capture_output=True
    )
    anc_check = subprocess.run(
        ["git", "merge-base", "--is-ancestor", wt_m["branch"], "HEAD"], cwd=repo, check=False, capture_output=True
    )
    assert anc_check.returncode != 0, "unrelated-main-head must not already contain merged branch"
    res_m = remove_worktree(
        str(repo),
        wt_m["worktree"],
        branch=wt_m["branch"],
        base_branch="main",
        force=True,
    )
    assert res_m["worktree_removed"] is True
    assert res_m["branch_deleted"] is True
    assert not _branch_exists(repo, wt_m["branch"])


def test_git_template_isolates_inherited_git_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C-267: get_or_create_git_template strips GIT_DIR/GIT_WORK_TREE so canary repos are never mutated."""
    from tests._git_fixtures import get_or_create_git_template, sanitized_git_env, set_git_template_root

    canary = tmp_path / "canary"
    canary.mkdir()
    clean_env = sanitized_git_env()
    subprocess.run(["git", "init", "-b", "main"], cwd=canary, env=clean_env, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "canary@example.com"], cwd=canary, env=clean_env, check=True)
    subprocess.run(["git", "config", "user.name", "Canary"], cwd=canary, env=clean_env, check=True)
    (canary / "canary.txt").write_text("do not touch\n", encoding="utf-8")
    subprocess.run(["git", "add", "canary.txt"], cwd=canary, env=clean_env, check=True)
    subprocess.run(["git", "commit", "-m", "canary init"], cwd=canary, env=clean_env, check=True, capture_output=True)
    canary_head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=canary, env=clean_env, check=True, capture_output=True, text=True
    ).stdout.strip()

    monkeypatch.setenv("GIT_DIR", str(canary / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(canary))
    monkeypatch.setenv("GIT_INDEX_FILE", str(canary / ".git" / "index"))
    tpl_root = tmp_path / "tpl-root"
    set_git_template_root(tpl_root)
    try:
        tpl_dir, tpl_head = get_or_create_git_template({"unique_c267.txt": "template\n"})
        assert (tpl_dir / "unique_c267.txt").is_file()
        assert tpl_head != canary_head
    finally:
        set_git_template_root(tmp_path / "tpl-reset")

    after_head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=canary, env=clean_env, check=True, capture_output=True, text=True
    ).stdout.strip()
    after_status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=canary, env=clean_env, check=True, capture_output=True, text=True
    ).stdout
    assert after_head == canary_head
    assert after_status == ""
    assert not (canary / "unique_c267.txt").exists()


def test_teardown_refuses_dirty_submodule_and_proceeds_when_clean(tmp_path: Path) -> None:
    repo, base_commit = _init_repo_with_submodule(tmp_path)
    wt_root = tmp_path / "wts"

    # 1. Dirty submodule with one modified tracked file and one untracked file -> refused, both survive
    wt_dirty = create_worktree(str(repo), str(wt_root), "bd-subdirty", "rsubd111")
    wt_dirty_path = Path(wt_dirty["worktree"])
    subprocess.run(
        ["git", "-c", "protocol.file.allow=always", "submodule", "update", "--init", "--recursive"],
        cwd=wt_dirty_path,
        check=True,
        capture_output=True,
    )
    mod_file = wt_dirty_path / "deps" / "sub" / "sub_tracked.txt"
    untracked_file = wt_dirty_path / "deps" / "sub" / "sub_untracked.txt"
    mod_file.write_text("modified in submodule\n", encoding="utf-8")
    untracked_file.write_text("untracked in submodule\n", encoding="utf-8")

    res_dirty = teardown_worktree_preserve_branch(
        str(repo),
        wt_dirty["worktree"],
        wt_dirty["branch"],
        base_commit,
        base_branch="main",
    )
    assert res_dirty["worktree_removed"] is False
    assert res_dirty["auto_committed"] is False
    assert res_dirty["branch_deleted"] is False
    assert res_dirty["branch_kept"] is True
    assert res_dirty["errors"]
    err_text = res_dirty["errors"][0]
    assert "deps/sub/sub_tracked.txt" in err_text
    assert "deps/sub/sub_untracked.txt" in err_text
    assert "deps/sub/sub_tracked.txt" in res_dirty["residual_paths"]
    assert "deps/sub/sub_untracked.txt" in res_dirty["residual_paths"]
    assert wt_dirty_path.exists()
    assert mod_file.read_text(encoding="utf-8") == "modified in submodule\n"
    assert untracked_file.read_text(encoding="utf-8") == "untracked in submodule\n"

    # 2. Mixed superproject dirty file + dirty submodule: superproject commits, teardown STILL refuses
    super_file = wt_dirty_path / "super_wip.txt"
    super_file.write_text("super wip\n", encoding="utf-8")
    res_mixed = teardown_worktree_preserve_branch(
        str(repo),
        wt_dirty["worktree"],
        wt_dirty["branch"],
        base_commit,
        base_branch="main",
    )
    assert res_mixed["worktree_removed"] is False
    assert res_mixed["auto_committed"] is True
    assert res_mixed["commit_count"] >= 1
    assert "deps/sub/sub_tracked.txt" in res_mixed["residual_paths"]
    assert "deps/sub/sub_untracked.txt" in res_mixed["residual_paths"]
    assert mod_file.read_text(encoding="utf-8") == "modified in submodule\n"
    assert untracked_file.read_text(encoding="utf-8") == "untracked in submodule\n"

    # 3. Clean the submodule -> teardown proceeds cleanly
    subprocess.run(["git", "checkout", "--", "sub_tracked.txt"], cwd=wt_dirty_path / "deps" / "sub", check=True)
    untracked_file.unlink()
    res_now_clean = teardown_worktree_preserve_branch(
        str(repo),
        wt_dirty["worktree"],
        wt_dirty["branch"],
        base_commit,
        base_branch="main",
    )
    assert res_now_clean["worktree_removed"] is True
    assert res_now_clean["errors"] == []
    assert not wt_dirty_path.exists()
    assert _branch_exists(repo, wt_dirty["branch"])

    # 4. Separate clean submodule worktree -> teardown proceeds
    wt_clean = create_worktree(str(repo), str(wt_root), "bd-subclean", "rsubc222")
    wt_clean_path = Path(wt_clean["worktree"])
    subprocess.run(
        ["git", "-c", "protocol.file.allow=always", "submodule", "update", "--init", "--recursive"],
        cwd=wt_clean_path,
        check=True,
        capture_output=True,
    )
    res_clean = teardown_worktree_preserve_branch(
        str(repo),
        wt_clean["worktree"],
        wt_clean["branch"],
        base_commit,
        base_branch="main",
    )
    assert res_clean["worktree_removed"] is True
    assert res_clean["errors"] == []
    assert not wt_clean_path.exists()


def test_teardown_refuses_dirty_submodule_even_with_ignore_all(
    env: dict[str, Any],
    tmp_path: Path,
) -> None:
    sub_repo, sub_base = _init_repo_with_submodule(tmp_path / "ignored", ignore_all=True)
    wt_root = tmp_path / "ignored_wts"
    hub = env["hub"]
    bd = env["bd"]
    hc: _FakeHc = env["hc"]

    wt = create_worktree(str(sub_repo), str(wt_root), "bd-subign", "rsign111")
    wt_path = Path(wt["worktree"])
    subprocess.run(
        ["git", "-c", "protocol.file.allow=always", "submodule", "update", "--init", "--recursive"],
        cwd=wt_path,
        check=True,
        capture_output=True,
    )
    subprocess.run(["git", "config", "diff.ignoreSubmodules", "all"], cwd=wt_path, check=True)
    mod_file = wt_path / "deps" / "sub" / "sub_tracked.txt"
    untracked_file = wt_path / "deps" / "sub" / "sub_untracked.txt"
    mod_file.write_text("changed despite ignore=all\n", encoding="utf-8")
    untracked_file.write_text("untracked despite ignore=all\n", encoding="utf-8")

    bd.issues["bd-subign"] = {"id": "bd-subign", "title": "Subign", "status": "open", "labels": [], "comments": []}
    run = hub.create_run_intent(
        "bd-subign",
        "coder",
        "local",
        repo=str(sub_repo),
        worktree=wt["worktree"],
        branch=wt["branch"],
        base_commit=sub_base,
        base_branch="main",
        terminal="t-subign",
        lead_addr="t0",
        is_temp=True,
    )
    hub.update_run(run["id"], status="running")

    # complete_bead --teardown refuses removal, keeps worktree_kept=True, and does NOT notify Lead of teardown success
    res_comp = complete_bead(
        bead_id="bd-subign",
        hub_client=hub,
        bd_client=bd,
        outcome="review",
        run_id=run["id"],
        teardown=True,
        hc_runner=hc,
    )
    assert res_comp["run"]["worktree_kept"] is True
    assert res_comp["teardown"]["worktree_removed"] is False
    assert "teardown_error" in res_comp
    assert "deps/sub/sub_tracked.txt" in res_comp["teardown_error"]
    assert "deps/sub/sub_untracked.txt" in res_comp["teardown_error"]
    msgs = hub.list_messages(bead_id="bd-subign")
    assert len(msgs) == 1
    assert "Worktree torn down" not in msgs[0]["body"]
    assert mod_file.read_text(encoding="utf-8") == "changed despite ignore=all\n"
    assert untracked_file.read_text(encoding="utf-8") == "untracked despite ignore=all\n"

    # clean_run --keep-branches also refuses and leaves files intact
    with pytest.raises(cli.CliError) as exc_clean:
        clean_run(target_id=run["id"], hub_client=hub, keep_branches=True, hc_runner=hc)
    assert exc_clean.value.payload["error"] == "worktree_remove_failed"
    assert hub.get_run(run["id"])["worktree_kept"] is True
    assert wt_path.exists()
    assert mod_file.exists()
    assert untracked_file.exists()


def test_no_repo_wide_prune_after_unrelated_failure_and_verify_deregistration(
    env: dict[str, Any],
) -> None:
    repo = env["repo_dir"]
    base_commit = env["base_commit"]
    wt_root = env["wt_root"]
    hub = env["hub"]
    hc: _FakeHc = env["hc"]

    # Create a separate stale (missing-on-disk) worktree that a repo-wide prune WOULD drop
    wt_stale = create_worktree(str(repo), str(wt_root), "bd-stale", "rstale11")
    shutil.rmtree(wt_stale["worktree"])

    # Create target worktree whose removal fails with an unrelated permission error
    wt_target = create_worktree(str(repo), str(wt_root), "bd-perm", "rperm222")
    run_target = hub.create_run_intent(
        "bd-perm",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_target["worktree"],
        branch=wt_target["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-perm",
    )
    hub.update_run(run_target["id"], status="completed", outcome="done")

    seen_cmds: list[list[str]] = []

    def unrelated_fail_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        seen_cmds.append(list(argv))
        if argv[:3] == ["git", "worktree", "remove"]:
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="error: permission denied")
        return subprocess.run(argv, input=input_text, cwd=cwd, check=False, text=True, capture_output=True)

    with pytest.raises(cli.CliError) as exc_info:
        clean_run(
            target_id=run_target["id"],
            hub_client=hub,
            yes=True,
            hc_runner=hc,
            cmd_runner=unrelated_fail_runner,
        )
    assert exc_info.value.payload["error"] == "worktree_remove_failed"
    assert not any(cmd[:3] == ["git", "worktree", "prune"] for cmd in seen_cmds)
    assert Path(wt_target["worktree"]).exists()
    persisted = hub.get_run(run_target["id"])
    assert persisted["worktree_kept"] is True
    assert persisted["worktree_dir_kept"] is True

    # Stale worktree registration must remain untouched because prune never ran
    wt_list_out = subprocess.run(
        ["git", "worktree", "list", "--porcelain"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert Path(wt_stale["worktree"]).name in wt_list_out
    assert Path(wt_target["worktree"]).name in wt_list_out

    # Successful prune (rc=0) must NOT mark worktree_removed=True if list --porcelain still lists the exact path
    def sticky_porcelain_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        if argv[:3] == ["git", "worktree", "remove"]:
            return subprocess.CompletedProcess(
                argv,
                128,
                stdout="",
                stderr=f"fatal: '{wt_stale['worktree']}' is not a working tree",
            )
        if argv[:3] == ["git", "worktree", "prune"]:
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if argv[:4] == ["git", "worktree", "list", "--porcelain"]:
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout=f"worktree {repo}\nHEAD {base_commit}\nbranch refs/heads/main\n\nworktree {wt_stale['worktree']}\nHEAD {base_commit}\nbranch refs/heads/{wt_stale['branch']}\n",
                stderr="",
            )
        return subprocess.run(argv, input=input_text, cwd=cwd, check=False, text=True, capture_output=True)

    res_sticky = remove_worktree(
        str(repo),
        wt_stale["worktree"],
        branch=wt_stale["branch"],
        missing_on_disk=True,
        allow_unmerged_branch=True,
        runner=sticky_porcelain_runner,
    )
    assert res_sticky["worktree_removed"] is False
    assert res_sticky["branch_deleted"] is False
    assert any("still registered" in err for err in res_sticky["errors"])

    # Same verification holds for _missing_worktree_teardown via teardown_worktree_preserve_branch
    res_td_sticky = teardown_worktree_preserve_branch(
        str(repo),
        wt_stale["worktree"],
        wt_stale["branch"],
        base_commit,
        base_branch="main",
        runner=sticky_porcelain_runner,
    )
    assert res_td_sticky["worktree_removed"] is False
    assert any("still registered" in err for err in res_td_sticky["errors"])


def test_branch_delete_failure_keeps_retention_and_records_dir_and_branch_separately(
    env: dict[str, Any],
) -> None:
    repo = env["repo_dir"]
    base_commit = env["base_commit"]
    wt_root = env["wt_root"]
    hub = env["hub"]
    bd = env["bd"]
    hc: _FakeHc = env["hc"]
    hc.terminals.append({"address": "t0", "name": "lead", "state": "live", "status": "idle"})

    def fail_branch_delete_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        if argv[:2] == ["git", "branch"] and any(f in argv for f in ("-D", "-d")):
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="error: injected branch delete failure")
        return subprocess.run(argv, input=input_text, cwd=cwd, check=False, text=True, capture_output=True)

    # 1. clean_run: directory removed, injected branch deletion fails -> worktree_kept=True, worktree_dir_kept=False, branch_kept=True
    wt1 = create_worktree(str(repo), str(wt_root), "bd-brfail1", "rbrf1111")
    _commit_file(Path(wt1["worktree"]), "f1.txt", "1\n", "c1")
    r1 = hub.create_run_intent(
        "bd-brfail1",
        "coder",
        "local",
        project="p-brfail",
        repo=str(repo),
        worktree=wt1["worktree"],
        branch=wt1["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-br1",
    )
    hub.update_run(r1["id"], status="completed", outcome="review")

    with pytest.raises(cli.CliError) as exc1:
        clean_run(target_id=r1["id"], hub_client=hub, yes=True, hc_runner=hc, cmd_runner=fail_branch_delete_runner)
    assert exc1.value.payload["error"] == "branch_delete_failed"
    assert not Path(wt1["worktree"]).exists()
    assert _branch_exists(repo, wt1["branch"])
    run1_after = hub.get_run(r1["id"])
    assert run1_after["worktree_kept"] is True
    assert run1_after["worktree_dir_kept"] is False
    assert run1_after["branch_kept"] is True

    # Retry clean_run without injected failure -> deletes branch and clears all retention flags
    res1_retry = clean_run(target_id=r1["id"], hub_client=hub, yes=True, hc_runner=hc)
    assert res1_retry["run"]["worktree_kept"] is False
    assert res1_retry["run"]["worktree_dir_kept"] is False
    assert res1_retry["run"]["branch_kept"] is False
    assert not _branch_exists(repo, wt1["branch"])

    # 2. clean_all_runs: directory removed, injected branch deletion fails -> in failed[], retention kept on run
    wt2 = create_worktree(str(repo), str(wt_root), "bd-brfail2", "rbrf2222")
    _commit_file(Path(wt2["worktree"]), "f2.txt", "2\n", "c2")
    subprocess.run(["git", "merge", "--ff-only", wt2["branch"]], cwd=repo, check=True, capture_output=True)
    r2 = hub.create_run_intent(
        "bd-brfail2",
        "coder",
        "local",
        project="p-brfail",
        repo=str(repo),
        worktree=wt2["worktree"],
        branch=wt2["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-br2",
    )
    hub.update_run(r2["id"], status="completed", outcome="done")

    res_all = clean_all_runs(
        hub_client=hub,
        bd_client=bd,
        project="p-brfail",
        hc_runner=hc,
        cmd_runner=fail_branch_delete_runner,
    )
    assert res_all["counts"]["failed"] == 1
    assert res_all["failed"][0]["run_id"] == r2["id"]
    assert not Path(wt2["worktree"]).exists()
    assert _branch_exists(repo, wt2["branch"])
    run2_after = hub.get_run(r2["id"])
    assert run2_after["worktree_kept"] is True
    assert run2_after["worktree_dir_kept"] is False
    assert run2_after["branch_kept"] is True

    # 3. complete_bead auto-teardown: merged branch deletion fails -> worktree_kept=True, worktree_dir_kept=False, branch_kept=True
    bd.issues["bd-brfail3"] = {"id": "bd-brfail3", "title": "BF3", "status": "open", "labels": [], "comments": []}
    wt3 = create_worktree(str(repo), str(wt_root), "bd-brfail3", "rbrf3333")
    _commit_file(Path(wt3["worktree"]), "f3.txt", "3\n", "c3")
    subprocess.run(["git", "merge", "--ff-only", wt3["branch"]], cwd=repo, check=True, capture_output=True)
    r3 = hub.create_run_intent(
        "bd-brfail3",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt3["worktree"],
        branch=wt3["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-br3",
        lead_addr="t0",
        is_temp=True,
    )
    hub.update_run(r3["id"], status="running")

    res_comp = complete_bead(
        bead_id="bd-brfail3",
        hub_client=hub,
        bd_client=bd,
        outcome="done",
        run_id=r3["id"],
        hc_runner=hc,
        cmd_runner=fail_branch_delete_runner,
    )
    assert res_comp["run"]["worktree_kept"] is True
    assert res_comp["run"]["worktree_dir_kept"] is False
    assert res_comp["run"]["branch_kept"] is True
    assert "teardown_error" in res_comp
    assert "injected branch delete failure" in res_comp["teardown_error"]
    msgs = hub.list_messages(bead_id="bd-brfail3")
    assert len(msgs) == 1
    assert "branch cleanup failed" in msgs[0]["body"]

    # 4. --keep-branches records directory cleaned (worktree_dir_kept=False) and branch kept (branch_kept=True)
    wt4 = create_worktree(str(repo), str(wt_root), "bd-kbsep", "rkbsep44")
    (Path(wt4["worktree"]) / "wip.txt").write_text("wip\n", encoding="utf-8")
    r4 = hub.create_run_intent(
        "bd-kbsep",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt4["worktree"],
        branch=wt4["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-br4",
    )
    hub.update_run(r4["id"], status="completed", outcome="review")
    res_kb = clean_run(target_id=r4["id"], hub_client=hub, keep_branches=True, hc_runner=hc)
    assert res_kb["run"]["worktree_kept"] is False
    assert res_kb["run"]["worktree_dir_kept"] is False
    assert res_kb["run"]["branch_kept"] is True
