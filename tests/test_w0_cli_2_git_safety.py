"""Regression tests for Wave 0 CLI-2 git worktree and ref safety (INV-CLI-04)."""

from __future__ import annotations

import ast
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from herdr_team._memory_upkeep_apply import _apply_doc_rewrite
from herdr_team._repo_knowledge_git import commit_allowed_files
from herdr_team._worktree_merge import execute_git_merge, validate_merge_branch
from herdr_team._worktree_probe import (
    GIT_STATUS_PORCELAIN_ALL,
    WorktreeError,
    probe_worktree_status,
    qualify_local_branch_ref,
)
from herdr_team._worktree_removal import (
    inspect_branch_status,
    remove_worktree,
    teardown_worktree_preserve_branch,
)
from herdr_team.config import TeamConfig
from herdr_team.hub.store_core import HubStore
from herdr_team.hub_client import HubClient
from herdr_team.hub_server import create_app
from herdr_team.merge_queue import process_merge_queue_item
from tests._asgi import SyncASGITransport
from tests._clean_fixtures import _init_repo_with_submodule
from tests._git_fixtures import copy_git_template
from tests._hc_fixtures import RealisticHcRunner

REPO_ROOT = Path(__file__).resolve().parent.parent


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo_with_file(repo: Path, filename: str = "app.py", content: str = "v1\n") -> str:
    copy_git_template(repo, files={filename: content})
    return _git(repo, "rev-parse", "HEAD")


def _make_worker_worktree(repo: Path, wt: Path, branch: str, base_commit: str) -> None:
    _git(repo, "worktree", "add", "-b", branch, str(wt), base_commit)


def _commit_in(cwd: Path, filename: str, content: str, message: str) -> str:
    target = cwd / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _git(cwd, "add", filename)
    _git(cwd, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", message)
    return _git(cwd, "rev-parse", "HEAD")


def _real_git_with_verify_hook(hook_fn: Any) -> Any:
    def _runner(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if argv and argv[0] != "git" and any("pytest -q" in part for part in argv):
            hook_fn()
            return subprocess.CompletedProcess(argv, 0, "ok\n", "")
        return subprocess.run(
            argv,
            cwd=kw.get("cwd"),
            input=kw.get("input_text"),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )

    return _runner


# ---------------------------------------------------------------------------
# F-004: Config-immune git status --porcelain --untracked-files=all
# ---------------------------------------------------------------------------


def test_f004_static_all_porcelain_probes_specify_untracked_mode() -> None:
    """Every git status --porcelain invocation in src/herdr_team/ must pass --untracked-files=all|no."""
    offenders: list[str] = []
    for path in sorted((REPO_ROOT / "src" / "herdr_team").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.List, ast.Tuple)):
                continue
            elems = [elt.value for elt in node.elts if isinstance(elt, ast.Constant) and isinstance(elt.value, str)]
            if "status" in elems and "--porcelain" in elems:
                has_explicit = any(tok in ("--untracked-files=all", "--untracked-files=no") for tok in elems)
                if not has_explicit:
                    rel = path.relative_to(REPO_ROOT).as_posix()
                    offenders.append(f"{rel}:{node.lineno}: {elems}")
    assert offenders == [], "git status --porcelain missing explicit --untracked-files mode:\n" + "\n".join(offenders)


def test_f004_probe_and_clean_preserve_untracked_when_config_hides_them(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = tmp_path / "repo"
    wt = tmp_path / "wt-untracked"
    base_sha = _init_repo_with_file(repo)
    _git(repo, "config", "status.showUntrackedFiles", "no")
    _make_worker_worktree(repo, wt, "bead/f004-clean", base_sha)
    untracked = wt / "new.py"
    untracked.write_text("print('keep me')\n", encoding="utf-8")

    # Sanity check: raw git status without --untracked-files=all hides new.py.
    assert _git(wt, "status", "--porcelain") == ""

    status = probe_worktree_status(
        str(wt),
        base_sha,
        run_checked=lambda argv, **kw: _git(Path(kw["cwd"]), *argv[1:]),
    )
    assert status["dirty"] is True
    assert status["dirty_file_count"] == 1
    assert "new.py" in status["status_porcelain"]

    # team clean (without --yes) must refuse to delete the dirty worktree.
    hc = RealisticHcRunner()
    app = create_app(
        db_path=tmp_path / "f004-clean.db",
        hub_token="f004-token",
        hub_machine="local",
        hc_runner=hc.hub_runner,
        start_scheduler=False,
    )
    store: HubStore = app.state.store
    try:
        with HubClient("http://testserver", "f004-token", transport=SyncASGITransport(app)) as hub:
            run = hub.create_run_intent(
                bead_id="bd-f004",
                agent="coder",
                machine="local",
                project="alpha",
                repo=str(repo),
                branch="bead/f004-clean",
                base_branch="main",
                base_commit=base_sha,
                worktree=str(wt),
                terminal="t1",
                lead_addr="human",
                is_temp=True,
            )
            hub.update_run(run["id"], status="completed")
            rc = cli.main(
                ["clean", run["id"], "--json"],
                cfg=TeamConfig(),
                hub_client=hub,
                hc_runner=hc,
            )
            assert rc != 0
            err_payload = json.loads(capsys.readouterr().out)
            assert err_payload["error"] == "unmerged_work"
            assert err_payload.get("dirty") is True or "dirty" in str(err_payload).lower()
            assert untracked.is_file()
            assert untracked.read_text(encoding="utf-8") == "print('keep me')\n"
    finally:
        store.close()


def test_f004_teardown_residual_submodule_untracked_hidden_by_config(tmp_path: Path) -> None:
    repo, base_sha = _init_repo_with_submodule(tmp_path, ignore_all=True)
    wt = tmp_path / "wt-sub"
    _git(repo, "config", "status.showUntrackedFiles", "no")
    _make_worker_worktree(repo, wt, "bead/f004-sub", base_sha)
    _git(wt, "-c", "protocol.file.allow=always", "submodule", "update", "--init", "--recursive")
    _git(wt / "deps" / "sub", "config", "status.showUntrackedFiles", "no")
    sub_untracked = wt / "deps" / "sub" / "sub_new.txt"
    sub_untracked.write_text("keep submodule file\n", encoding="utf-8")
    assert _git(wt / "deps" / "sub", "status", "--porcelain") == ""

    res = teardown_worktree_preserve_branch(
        str(repo),
        str(wt),
        "bead/f004-sub",
        base_sha,
        base_branch="main",
    )
    assert res["worktree_removed"] is False
    assert res["residual_paths"]
    assert any("sub_new.txt" in p for p in res["residual_paths"])
    assert sub_untracked.is_file()


def test_f004_teardown_commits_untracked_file_even_when_config_hides_them(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    wt = tmp_path / "wt-teardown"
    base_sha = _init_repo_with_file(repo)
    _git(repo, "config", "status.showUntrackedFiles", "no")
    _make_worker_worktree(repo, wt, "bead/f004-td", base_sha)
    (wt / "notes.md").write_text("important wip\n", encoding="utf-8")

    res = teardown_worktree_preserve_branch(
        str(repo),
        str(wt),
        "bead/f004-td",
        base_sha,
        base_branch="main",
    )
    assert res["worktree_removed"] is True
    assert res["auto_committed"] is True
    assert res["branch_kept"] is True
    assert "important wip" in _git(repo, "show", "refs/heads/bead/f004-td:notes.md")


def test_f004_merge_queue_rejects_dirty_repo_with_hidden_untracked_and_status_error(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    wt = tmp_path / "wt-mq"
    base_sha = _init_repo_with_file(repo)
    _git(repo, "config", "status.showUntrackedFiles", "no")
    _make_worker_worktree(repo, wt, "bead/f004-mq", base_sha)
    _commit_in(wt, "feat.py", "ok = True\n", "worker commit")
    (repo / "secret_untracked.py").write_text("do not lose\n", encoding="utf-8")

    store = HubStore(tmp_path / "mq.db")
    try:
        code, item = store.enqueue_merge_queue_item(
            repo=str(repo),
            branch="bead/f004-mq",
            base_branch="main",
            worktree=str(wt),
            verify_cmd="none",
            allow_unverified=True,
        )
        assert code == 201
        status, claimed = store.claim_specific_merge_queue_item(item["id"])
        assert status == "ok" and claimed is not None
        token = claimed.pop("_claim_token")

        res = process_merge_queue_item(store, claimed, claim_token=token)
        assert res["status"] == "bounced"
        assert res["error_code"] == "dirty_repo"
        assert (repo / "secret_untracked.py").is_file()
    finally:
        store.close()


def test_f004_merge_queue_fails_closed_when_repo_status_exits_nonzero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    wt = tmp_path / "wt-mq-err"
    base_sha = _init_repo_with_file(repo)
    _make_worker_worktree(repo, wt, "bead/f004-err", base_sha)
    _commit_in(wt, "feat.py", "ok = True\n", "worker commit")

    import herdr_team.merge_queue as mq_mod

    orig_run_cmd = mq_mod._run_cmd

    def _failing_status(argv: list[str], **kw: Any) -> Any:
        if argv == list(GIT_STATUS_PORCELAIN_ALL) and kw.get("cwd") == str(repo):
            return subprocess.CompletedProcess(argv, 128, "", "fatal: index corrupt")
        return orig_run_cmd(argv, **kw)

    monkeypatch.setattr(mq_mod, "_run_cmd", _failing_status)

    store = HubStore(tmp_path / "mq-err.db")
    try:
        code, item = store.enqueue_merge_queue_item(
            repo=str(repo),
            branch="bead/f004-err",
            base_branch="main",
            worktree=str(wt),
            verify_cmd="none",
            allow_unverified=True,
        )
        assert code == 201
        status, claimed = store.claim_specific_merge_queue_item(item["id"])
        assert status == "ok" and claimed is not None
        token = claimed.pop("_claim_token")

        res = process_merge_queue_item(store, claimed, claim_token=token)
        assert res["status"] == "bounced"
        assert res["error_code"] == "repo_inspect_failed"
    finally:
        store.close()


# ---------------------------------------------------------------------------
# F-040 & F-103: Canonical refs/heads/<branch> qualification (no tag shadowing)
# ---------------------------------------------------------------------------


def test_qualify_local_branch_ref_and_validate_merge_branch() -> None:
    assert qualify_local_branch_ref("main") == "refs/heads/main"
    assert qualify_local_branch_ref("refs/heads/bead/1") == "refs/heads/bead/1"
    for bad in ("", "HEAD", "-main", "refs/tags/main", "refs/remotes/origin/main", "a..b", "a.lock", "a@{1}"):
        with pytest.raises(WorktreeError):
            qualify_local_branch_ref(bad)
    assert validate_merge_branch("bead/ok-1") == "bead/ok-1"
    with pytest.raises(WorktreeError):
        validate_merge_branch("refs/heads/main")


def test_f040_tag_cannot_shadow_base_branch_in_inspect_or_remove(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    wt = tmp_path / "wt-f040"
    base_sha = _init_repo_with_file(repo)
    _make_worker_worktree(repo, wt, "bead/f040", base_sha)
    worker_sha = _commit_in(wt, "unmerged.py", "precious = 1\n", "unmerged worker commit")

    # Create a tag named "release" pointing at worker_sha while refs/heads/release lags at base_sha.
    _git(repo, "branch", "release", base_sha)
    _git(repo, "tag", "release", worker_sha)

    status = inspect_branch_status(str(repo), "bead/f040", base_branch="release", base_commit=base_sha)
    assert status["branch_exists"] is True
    assert status["merged"] is False
    assert status["unmerged_commit_count"] == 1

    rem = remove_worktree(
        str(repo),
        str(wt),
        branch="bead/f040",
        base_branch="release",
        force=True,
    )
    assert rem["worktree_removed"] is True
    assert rem["branch_deleted"] is False
    assert rem["branch_kept"] is True
    assert _git(repo, "rev-parse", "refs/heads/bead/f040") == worker_sha


def test_f040_tag_only_base_does_not_mark_branch_merged(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    wt = tmp_path / "wt-f040-tagonly"
    base_sha = _init_repo_with_file(repo)
    _make_worker_worktree(repo, wt, "bead/f040-only", base_sha)
    worker_sha = _commit_in(wt, "work.py", "x = 1\n", "work")

    # No refs/heads/ghost exists; only refs/tags/ghost pointing at worker_sha.
    _git(repo, "tag", "ghost", worker_sha)
    status = inspect_branch_status(str(repo), "bead/f040-only", base_branch="ghost", base_commit=base_sha)
    assert status["branch_exists"] is True
    assert status["merged"] is False
    assert status["unmerged_commit_count"] == 1


def test_f103_execute_git_merge_uses_refs_heads_not_colliding_tag(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    wt = tmp_path / "wt-f103"
    base_sha = _init_repo_with_file(repo)
    _make_worker_worktree(repo, wt, "feat-tag", base_sha)
    branch_sha = _commit_in(wt, "from_branch.py", "ok = True\n", "branch commit")

    # Create a separate commit tagged with the exact same short name "feat-tag".
    _git(repo, "checkout", "--detach", base_sha)
    tag_sha = _commit_in(repo, "from_tag.py", "wrong = True\n", "tag commit")
    _git(repo, "tag", "feat-tag", tag_sha)
    _git(repo, "checkout", "main")

    res = execute_git_merge(str(repo), "feat-tag")
    assert res["ok"] is True
    assert (repo / "from_branch.py").is_file()
    assert not (repo / "from_tag.py").exists()
    # Second parent must be branch_sha, not tag_sha.
    assert _git(repo, "rev-parse", "HEAD^2") == branch_sha


# ---------------------------------------------------------------------------
# F-064: Atomic CAS update-ref preserves concurrent commits on worker branch
# ---------------------------------------------------------------------------


def test_f064_concurrent_commit_on_non_checked_out_worker_branch_is_preserved(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    wt = tmp_path / "wt-f064"
    base_sha = _init_repo_with_file(repo)
    _make_worker_worktree(repo, wt, "bead/f064", base_sha)
    initial_worker_sha = _commit_in(wt, "part1.py", "a = 1\n", "part 1")
    # Remove worker checkout so sync falls through to the non-checked-out branch update path.
    _git(repo, "worktree", "remove", str(wt))

    concurrent_sha_holder: dict[str, str] = {}

    def _advance_worker_branch() -> None:
        # Advance refs/heads/bead/f064 concurrently during verification.
        tmp_wt = tmp_path / "wt-concurrent"
        _git(repo, "worktree", "add", str(tmp_wt), "bead/f064")
        concurrent_sha_holder["sha"] = _commit_in(tmp_wt, "part2.py", "b = 2\n", "concurrent part 2")
        _git(repo, "worktree", "remove", str(tmp_wt))

    store = HubStore(tmp_path / "mq-f064.db")
    try:
        code, item = store.enqueue_merge_queue_item(
            repo=str(repo),
            branch="bead/f064",
            base_branch="main",
            worktree="",
            verify_cmd="pytest -q",
        )
        assert code == 201
        status, claimed = store.claim_specific_merge_queue_item(item["id"])
        assert status == "ok" and claimed is not None
        token = claimed.pop("_claim_token")

        res = process_merge_queue_item(
            store,
            claimed,
            claim_token=token,
            cmd_runner=_real_git_with_verify_hook(_advance_worker_branch),
        )
        assert res["status"] == "merged"
        assert res["worktree_not_synced"] is True
        concurrent_sha = concurrent_sha_holder["sha"]
        assert concurrent_sha != initial_worker_sha
        # Newer commit must remain intact at refs/heads/bead/f064.
        assert _git(repo, "rev-parse", "refs/heads/bead/f064") == concurrent_sha
        assert "part2.py" in _git(repo, "show", "--name-only", "--pretty=", "refs/heads/bead/f064")
    finally:
        store.close()


# ---------------------------------------------------------------------------
# F-065: Checkout switch during verification cannot redirect fast-forward
# ---------------------------------------------------------------------------


def test_f065_checkout_switch_during_verification_does_not_redirect_ff(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    wt = tmp_path / "wt-f065"
    base_sha = _init_repo_with_file(repo)
    _git(repo, "branch", "other", base_sha)
    _make_worker_worktree(repo, wt, "bead/f065", base_sha)
    _commit_in(wt, "feature.py", "done = True\n", "feature commit")

    def _switch_checkout() -> None:
        # Switch main repo HEAD from main to other (at same base_sha) during verification.
        _git(repo, "checkout", "other")

    store = HubStore(tmp_path / "mq-f065.db")
    try:
        code, item = store.enqueue_merge_queue_item(
            repo=str(repo),
            branch="bead/f065",
            base_branch="main",
            worktree=str(wt),
            verify_cmd="pytest -q",
        )
        assert code == 201
        status, claimed = store.claim_specific_merge_queue_item(item["id"])
        assert status == "ok" and claimed is not None
        token = claimed.pop("_claim_token")

        res = process_merge_queue_item(
            store,
            claimed,
            claim_token=token,
            cmd_runner=_real_git_with_verify_hook(_switch_checkout),
        )
        assert res["status"] == "merged"
        assert _git(repo, "rev-parse", "refs/heads/other") == base_sha
        assert _git(repo, "rev-parse", "refs/heads/main") == res["merge_commit"]
        assert res["merge_commit"] != base_sha
    finally:
        store.close()


def test_f065_dirty_repo_added_during_verification_bounces_before_ff(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    wt = tmp_path / "wt-f065-dirty"
    base_sha = _init_repo_with_file(repo)
    _git(repo, "config", "status.showUntrackedFiles", "no")
    _make_worker_worktree(repo, wt, "bead/f065-dirty", base_sha)
    _commit_in(wt, "feature.py", "done = True\n", "feature commit")

    def _dirty_repo() -> None:
        (repo / "late_untracked.py").write_text("oops\n", encoding="utf-8")

    store = HubStore(tmp_path / "mq-f065-dirty.db")
    try:
        code, item = store.enqueue_merge_queue_item(
            repo=str(repo),
            branch="bead/f065-dirty",
            base_branch="main",
            worktree=str(wt),
            verify_cmd="pytest -q",
        )
        assert code == 201
        status, claimed = store.claim_specific_merge_queue_item(item["id"])
        assert status == "ok" and claimed is not None
        token = claimed.pop("_claim_token")

        res = process_merge_queue_item(
            store,
            claimed,
            claim_token=token,
            cmd_runner=_real_git_with_verify_hook(_dirty_repo),
        )
        assert res["status"] == "bounced"
        assert res["error_code"] == "dirty_repo"
        assert _git(repo, "rev-parse", "refs/heads/main") == base_sha
        assert (repo / "late_untracked.py").is_file()
    finally:
        store.close()


# ---------------------------------------------------------------------------
# C-248: team merge --queue --into <base> requires checked-out target branch
# ---------------------------------------------------------------------------


def test_c248_team_merge_queue_into_requires_checked_out_base(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    wt = tmp_path / "wt-c248"
    base_sha = _init_repo_with_file(repo)
    _git(repo, "checkout", "-b", "develop", base_sha)
    _make_worker_worktree(repo, wt, "bead/c248", base_sha)
    _commit_in(wt, "feature.py", "x = 1\n", "feature")

    token = "c248-token"
    app = create_app(
        db_path=tmp_path / "c248.db",
        hub_token=token,
        hub_machine="local",
        start_scheduler=False,
    )
    store: HubStore = app.state.store
    try:
        with HubClient("http://testserver", token, transport=SyncASGITransport(app)) as hub:
            run = hub.create_run_intent(
                bead_id="bd-c248",
                agent="coder",
                machine="local",
                project="alpha",
                repo=str(repo),
                branch="bead/c248",
                base_branch="main",
                base_commit=base_sha,
                worktree=str(wt),
                terminal="t1",
                lead_addr="human",
                is_temp=True,
            )
            hub.update_run(run["id"], status="completed")

            rc = cli.main(
                ["merge", run["id"], "--queue", "--into", "main", "--allow-unverified", "--json"],
                cfg=TeamConfig(),
                hub_client=hub,
            )
            assert rc == 0
            items = hub.list_merge_queue(run_id=run["id"])
            assert len(items) == 1
            assert items[0]["require_checked_out_base"] is True

            status, claimed = store.claim_specific_merge_queue_item(items[0]["id"])
            assert status == "ok" and claimed is not None
            claim_tok = claimed.pop("_claim_token")

            res = process_merge_queue_item(store, claimed, claim_token=claim_tok)
            assert res["status"] == "bounced"
            assert res["error_code"] == "branch_mismatch"
            assert _git(repo, "rev-parse", "refs/heads/main") == base_sha
            assert _git(repo, "rev-parse", "refs/heads/develop") == base_sha
    finally:
        store.close()


# ---------------------------------------------------------------------------
# C-123: _apply_doc_rewrite fails closed on dirty/staged/failing git status
# ---------------------------------------------------------------------------


def test_c123_apply_doc_rewrite_does_not_commit_staged_edits_or_status_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    rel = ".agent/project/REF/REF-Doc.md"
    _init_repo_with_file(repo, rel, "# Doc\n\nold\n")
    doc_path = repo / rel
    head_before = _git(repo, "rev-parse", "HEAD")

    # 1. Operator has already staged an edit to the same doc.
    staged_content = "# Doc\n\noperator staged\n"
    doc_path.write_text(staged_content, encoding="utf-8")
    _git(repo, "add", rel)
    res_staged = _apply_doc_rewrite(
        {"repo": str(repo), "path": rel, "original_md": staged_content, "proposed_md": "# Doc\n\nproposed\n"},
        integration_branch="main",
    )
    assert res_staged["commit"] == ""
    assert _git(repo, "rev-parse", "HEAD") == head_before

    # 2. Clean repo, but git status exits non-zero -> must fail closed and NOT auto-commit.
    _git(repo, "reset", "HEAD", "--", rel)
    _git(repo, "checkout", "--", rel)
    orig_content = doc_path.read_text(encoding="utf-8")

    import herdr_team._memory_upkeep_apply as upkeep_mod

    orig_run_git = upkeep_mod._run_git

    def _fail_status(repo_dir: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
        if args and args[0] == "status":
            return subprocess.CompletedProcess(["git", *args], 128, "", "fatal: status failed")
        return orig_run_git(repo_dir, args)

    monkeypatch.setattr(upkeep_mod, "_run_git", _fail_status)
    res_err = _apply_doc_rewrite(
        {"repo": str(repo), "path": rel, "original_md": orig_content, "proposed_md": "# Doc\n\nproposed\n"},
        integration_branch="main",
    )
    assert res_err["commit"] == ""
    assert _git(repo, "rev-parse", "HEAD") == head_before


# ---------------------------------------------------------------------------
# C-125: commit_allowed_files wraps write_repo_files inside rollback try
# ---------------------------------------------------------------------------


def test_c125_commit_allowed_files_rolls_back_partial_write_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    existing_rel = ".agent/project/REF/REF-Existing.md"
    new_rel = ".agent/project/REF/REF-New.md"
    _init_repo_with_file(repo, existing_rel, "original-content\n")

    import herdr_team._repo_knowledge_git as rk_mod

    def _partial_write(repo_path: str, files: dict[str, str], **kw: Any) -> None:
        root = Path(repo_path)
        (root / existing_rel).write_text(files[existing_rel], encoding="utf-8")
        (root / new_rel).write_text("partial", encoding="utf-8")
        raise rk_mod.WorktreeError("disk full on second file")

    orig_write = rk_mod.write_repo_files
    calls = {"n": 0}

    def _write_wrapper(repo_path: str, files: dict[str, str], **kw: Any) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            _partial_write(repo_path, files, **kw)
            return
        orig_write(repo_path, files, **kw)

    monkeypatch.setattr(rk_mod, "write_repo_files", _write_wrapper)

    with pytest.raises(WorktreeError, match="disk full on second file"):
        commit_allowed_files(
            str(repo),
            {existing_rel: "updated-content\n", new_rel: "new-content\n"},
            {existing_rel: "original-content\n", new_rel: None},
            commit_message="docs(agent): partial write test",
        )

    assert (repo / existing_rel).read_text(encoding="utf-8") == "original-content\n"
    assert not (repo / new_rel).exists()
