"""Unit and integration tests for merged-branch detection, worktree teardown, and `team clean`."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from herdr_team.commands.clean import clean_run
from herdr_team.worktrees import (
    create_worktree,
)
from tests._clean_fixtures import (
    _branch_exists,
    _commit_file,
    _FakeHc,
    _filter_hc_ls_terminals,
)


def test_clean_run_live_guard_merged_and_missing_unmerged(env: dict[str, Any]) -> None:
    repo = env["repo_dir"]
    base_commit = env["base_commit"]
    wt_root = env["wt_root"]
    hub = env["hub"]
    hc: _FakeHc = env["hc"]

    wt_live = create_worktree(str(repo), str(wt_root), "bd-live", "runlive11")
    run_live = hub.create_run_intent(
        "bd-live",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_live["worktree"],
        branch=wt_live["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-live",
    )
    hub.update_run(run_live["id"], status="running")
    hc.terminals.append({"address": "t-live", "name": "coder", "state": "live", "status": "working"})

    with pytest.raises(cli.CliError) as exc_info:
        clean_run(target_id=run_live["id"], hub_client=hub, hc_runner=hc)
    assert exc_info.value.payload["error"] == "terminal_still_live"

    # Merged branch cleans without --yes
    wt_mrg = create_worktree(str(repo), str(wt_root), "bd-mrg", "runmrg22")
    _commit_file(Path(wt_mrg["worktree"]), "mrg.txt", "merged\n", "mrg")
    subprocess.run(["git", "merge", "--ff-only", wt_mrg["branch"]], cwd=repo, check=True, capture_output=True)
    run_mrg = hub.create_run_intent(
        "bd-mrg",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_mrg["worktree"],
        branch=wt_mrg["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-mrg",
    )
    hub.update_run(run_mrg["id"], status="completed", outcome="done")
    res_mrg = clean_run(target_id=run_mrg["id"], hub_client=hub, yes=False, hc_runner=hc)
    assert res_mrg["run"]["worktree_kept"] is False
    assert not _branch_exists(repo, wt_mrg["branch"])

    # Missing worktree on disk with unmerged branch must NOT delete unmerged branch unless --yes
    wt_miss = create_worktree(str(repo), str(wt_root), "bd-missunm", "runmu33")
    _commit_file(Path(wt_miss["worktree"]), "save.txt", "save\n", "save commit")
    shutil.rmtree(wt_miss["worktree"])
    run_miss = hub.create_run_intent(
        "bd-missunm",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_miss["worktree"],
        branch=wt_miss["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-mu",
    )
    hub.update_run(run_miss["id"], status="completed", outcome="review")
    res_miss = clean_run(target_id=run_miss["id"], hub_client=hub, yes=False, hc_runner=hc)
    assert res_miss["run"]["worktree_kept"] is False
    assert _branch_exists(repo, wt_miss["branch"])


def test_clean_run_keep_branches_and_cli(
    env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = env["repo_dir"]
    base_commit = env["base_commit"]
    wt_root = env["wt_root"]
    cfg = env["cfg"]
    hub = env["hub"]
    hc: _FakeHc = env["hc"]

    wt_api = create_worktree(str(repo), str(wt_root), "bd-kb1", "runkb111")
    (Path(wt_api["worktree"]) / "wip1.txt").write_text("wip1\n", encoding="utf-8")
    r_api = hub.create_run_intent(
        "bd-kb1",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_api["worktree"],
        branch=wt_api["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-kb1",
    )
    hub.update_run(r_api["id"], status="completed", outcome="review")

    res_api = clean_run(target_id=r_api["id"], hub_client=hub, keep_branches=True, hc_runner=hc)
    assert res_api["run"]["worktree_kept"] is False
    assert res_api["removal"]["auto_committed"] is True
    assert res_api["removal"]["branch_kept"] is True
    assert not Path(wt_api["worktree"]).exists()
    assert _branch_exists(repo, wt_api["branch"])

    wt_cli = create_worktree(str(repo), str(wt_root), "bd-kb2", "runkb222")
    (Path(wt_cli["worktree"]) / "wip2.txt").write_text("wip2\n", encoding="utf-8")
    r_cli = hub.create_run_intent(
        "bd-kb2",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_cli["worktree"],
        branch=wt_cli["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-kb2",
    )
    hub.update_run(r_cli["id"], status="completed", outcome="review")

    rc = cli.main(
        ["clean", r_cli["id"], "--keep-branches", "--json"],
        cfg=cfg,
        hub_client=hub,
        hc_runner=hc,
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["run"]["worktree_kept"] is False
    assert out["removal"]["auto_committed"] is True
    assert out["removal"]["branch_kept"] is True
    assert not Path(wt_cli["worktree"]).exists()
    assert _branch_exists(repo, wt_cli["branch"])


def test_clean_single_target_dry_run_no_mutations_and_preview(
    env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = env["repo_dir"]
    base_commit = env["base_commit"]
    wt_root = env["wt_root"]
    cfg = env["cfg"]
    hub = env["hub"]
    bd = env["bd"]

    class _RecordingHc:
        def __init__(self, terminals: list[dict[str, Any]] | None = None) -> None:
            self.terminals = list(terminals or [])
            self.calls: list[list[str]] = []

        def __call__(
            self,
            argv: list[str],
            *,
            input_text: str | None = None,
            cwd: str | None = None,
        ) -> subprocess.CompletedProcess[str]:
            del input_text, cwd
            self.calls.append(list(argv))
            if argv[:3] == ["hc", "server", "status"]:
                return subprocess.CompletedProcess(
                    argv, 0, stdout=json.dumps({"core": {"id": "local-core-1", "name": "local"}}), stderr=""
                )
            if argv[:3] == ["hc", "machine", "ls"]:
                return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"machines": []}), stderr="")
            if argv[:2] == ["hc", "ls"]:
                sanitized = _filter_hc_ls_terminals(self.terminals, argv)
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    stdout=json.dumps({"machines": [], "terminals": sanitized}),
                    stderr="",
                )
            if argv[:2] == ["hc", "get"]:
                target = argv[2] if len(argv) > 2 else ""
                for term in self.terminals:
                    if term.get("address") == target:
                        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(term), stderr="")
                return subprocess.CompletedProcess(
                    argv,
                    3,
                    stdout="",
                    stderr=json.dumps({"error": {"kind": "not_found", "message": f'no terminal "{target}"'}}),
                )
            raise AssertionError(f"Unexpected mutating hc call during dry-run: {argv}")

    git_calls: list[list[str]] = []
    mutating_git_prefixes = (
        ["git", "worktree", "remove"],
        ["git", "worktree", "prune"],
        ["git", "branch", "-D"],
        ["git", "branch", "-d"],
        ["git", "add"],
        ["git", "commit"],
        ["git", "checkout"],
    )

    def recording_cmd_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        git_calls.append(list(argv))
        for prefix in mutating_git_prefixes:
            if argv[: len(prefix)] == prefix:
                raise AssertionError(f"Unexpected mutating git call during dry-run: {argv}")
        return subprocess.run(argv, input=input_text, cwd=cwd, check=False, text=True, capture_output=True)

    update_run_calls: list[tuple[str, dict[str, Any]]] = []
    orig_update_run = hub.update_run

    def spy_update_run(run_id: str, **fields: Any) -> dict[str, Any]:
        update_run_calls.append((run_id, dict(fields)))
        return orig_update_run(run_id, **fields)

    def fail_if_called(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"Destructive helper called during dry-run: args={args} kwargs={kwargs}")

    # Create a dirty + unmerged run (1 commit, 2 dirty files)
    wt_dirty = create_worktree(str(repo), str(wt_root), "bd-dry1", "rdry1000")
    wt_dirty_path = Path(wt_dirty["worktree"])
    _commit_file(wt_dirty_path, "committed.txt", "committed\n", "unmerged work")
    (wt_dirty_path / "dirty1.txt").write_text("wip1\n", encoding="utf-8")
    (wt_dirty_path / "dirty2.txt").write_text("wip2\n", encoding="utf-8")
    r_dirty = hub.create_run_intent(
        "bd-dry1",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_dirty["worktree"],
        branch=wt_dirty["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-dry1",
    )
    hub.update_run(r_dirty["id"], status="completed", outcome="review")

    # Create a clean merged run
    wt_merged = create_worktree(str(repo), str(wt_root), "bd-dry2", "rdry2000")
    _commit_file(Path(wt_merged["worktree"]), "merged.txt", "merged\n", "merged work")
    subprocess.run(["git", "merge", "--ff-only", wt_merged["branch"]], cwd=repo, check=True, capture_output=True)
    r_merged = hub.create_run_intent(
        "bd-dry2",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_merged["worktree"],
        branch=wt_merged["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-dry2",
    )
    hub.update_run(r_merged["id"], status="completed", outcome="done")

    # Create a live terminal run
    wt_live = create_worktree(str(repo), str(wt_root), "bd-dry3", "rdry3000")
    r_live = hub.create_run_intent(
        "bd-dry3",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_live["worktree"],
        branch=wt_live["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-drylive",
    )
    hub.update_run(r_live["id"], status="running")

    # Create a missing-on-disk unmerged run
    wt_miss = create_worktree(str(repo), str(wt_root), "bd-dry4", "rdry4000")
    _commit_file(Path(wt_miss["worktree"]), "save.txt", "save\n", "save commit")
    shutil.rmtree(wt_miss["worktree"])
    r_miss = hub.create_run_intent(
        "bd-dry4",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_miss["worktree"],
        branch=wt_miss["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-drymiss",
    )
    hub.update_run(r_miss["id"], status="completed", outcome="review")

    hc = _RecordingHc([{"address": "t-drylive", "name": "coder", "state": "live", "status": "working"}])

    # Guard destructive helpers and hub/bd mutations after fixture setup
    monkeypatch.setattr("herdr_team.commands.clean.remove_worktree", fail_if_called)
    monkeypatch.setattr("herdr_team.commands.clean.teardown_worktree_preserve_branch", fail_if_called)
    monkeypatch.setattr(hub, "update_run", spy_update_run)
    for bd_method in ("add_label", "remove_label", "add_comment", "close_issue"):
        monkeypatch.setattr(bd, bd_method, fail_if_called)

    # 1. Dirty/unmerged without --yes (JSON)
    rc = cli.main(
        ["clean", r_dirty["id"], "--dry-run", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        cmd_runner=recording_cmd_runner,
    )
    assert rc == 0
    out_no_yes = json.loads(capsys.readouterr().out)
    assert out_no_yes["dry_run"] is True
    assert out_no_yes["worktree"] == wt_dirty["worktree"]
    assert out_no_yes["branch"] == wt_dirty["branch"]
    assert out_no_yes["dirty_file_count"] == 2
    assert out_no_yes["unmerged_commit_count"] == 1
    assert out_no_yes["would_remove_worktree"] is False
    assert out_no_yes["would_keep_worktree"] is True
    assert out_no_yes["would_delete_branch"] is False
    assert out_no_yes["would_keep_branch"] is True
    assert out_no_yes["reason"] == "unmerged_work"
    assert wt_dirty_path.exists()
    assert _branch_exists(repo, wt_dirty["branch"])
    assert hub.get_run(r_dirty["id"])["worktree_kept"] is True

    # 2. Dirty/unmerged without --yes (human text)
    rc_txt = cli.main(
        ["clean", r_dirty["id"], "--dry-run"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        cmd_runner=recording_cmd_runner,
    )
    assert rc_txt == 0
    txt = capsys.readouterr().out
    assert wt_dirty["worktree"] in txt
    assert wt_dirty["branch"] in txt
    assert "dirty_file_count: 2" in txt
    assert "unmerged_commit_count: 1" in txt
    assert "would_remove_worktree: False" in txt
    assert "would_keep_worktree: True" in txt
    assert "would_delete_branch: False" in txt
    assert "would_keep_branch: True" in txt

    # 3. Dirty/unmerged WITH --yes (must NOT delete anything!)
    rc_yes = cli.main(
        ["clean", r_dirty["id"], "--dry-run", "--yes", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        cmd_runner=recording_cmd_runner,
    )
    assert rc_yes == 0
    out_yes = json.loads(capsys.readouterr().out)
    assert out_yes["dry_run"] is True
    assert out_yes["worktree"] == wt_dirty["worktree"]
    assert out_yes["branch"] == wt_dirty["branch"]
    assert out_yes["dirty_file_count"] == 2
    assert out_yes["unmerged_commit_count"] == 1
    assert out_yes["would_remove_worktree"] is True
    assert out_yes["would_keep_worktree"] is False
    assert out_yes["would_delete_branch"] is True
    assert out_yes["would_keep_branch"] is False
    assert out_yes["reason"] == "forced"
    assert wt_dirty_path.exists()
    assert _branch_exists(repo, wt_dirty["branch"])
    assert hub.get_run(r_dirty["id"])["worktree_kept"] is True

    # 4. Dirty/unmerged with --keep-branches
    rc_kb = cli.main(
        ["clean", r_dirty["id"], "--dry-run", "--keep-branches", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        cmd_runner=recording_cmd_runner,
    )
    assert rc_kb == 0
    out_kb = json.loads(capsys.readouterr().out)
    assert out_kb["would_remove_worktree"] is True
    assert out_kb["would_auto_commit"] is True
    assert out_kb["would_delete_branch"] is False
    assert out_kb["would_keep_branch"] is True
    assert out_kb["reason"] == "keep_branches"

    # 5. Clean merged worktree (resolving by bead_id as well)
    rc_mrg = cli.main(
        ["clean", "bd-dry2", "--dry-run", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        cmd_runner=recording_cmd_runner,
    )
    assert rc_mrg == 0
    out_mrg = json.loads(capsys.readouterr().out)
    assert out_mrg["dirty_file_count"] == 0
    assert out_mrg["unmerged_commit_count"] == 0
    assert out_mrg["merged"] is True
    assert out_mrg["would_remove_worktree"] is True
    assert out_mrg["would_delete_branch"] is True
    assert out_mrg["reason"] == "merged"
    assert Path(wt_merged["worktree"]).exists()
    assert _branch_exists(repo, wt_merged["branch"])

    # 6. Live terminal with --yes still previews without deleting or raising
    rc_live = cli.main(
        ["clean", r_live["id"], "--dry-run", "--yes", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        cmd_runner=recording_cmd_runner,
    )
    assert rc_live == 0
    out_live = json.loads(capsys.readouterr().out)
    assert out_live["would_remove_worktree"] is False
    assert out_live["would_keep_worktree"] is True
    assert out_live["would_delete_branch"] is False
    assert out_live["would_keep_branch"] is True
    assert out_live["reason"] == "live_terminal"

    # 7. Missing worktree on disk (without --yes keeps branch; with --yes deletes branch)
    rc_miss = cli.main(
        ["clean", r_miss["id"], "--dry-run", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        cmd_runner=recording_cmd_runner,
    )
    assert rc_miss == 0
    out_miss = json.loads(capsys.readouterr().out)
    assert out_miss["worktree_exists"] is False
    assert out_miss["would_remove_worktree"] is True
    assert out_miss["would_delete_branch"] is False
    assert out_miss["would_keep_branch"] is True
    assert out_miss["reason"] == "missing_on_disk"

    rc_miss_yes = cli.main(
        ["clean", r_miss["id"], "--dry-run", "--yes", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        cmd_runner=recording_cmd_runner,
    )
    assert rc_miss_yes == 0
    out_miss_yes = json.loads(capsys.readouterr().out)
    assert out_miss_yes["would_remove_worktree"] is True
    assert out_miss_yes["would_delete_branch"] is True
    assert out_miss_yes["would_keep_branch"] is False

    assert update_run_calls == []
    assert git_calls  # read-only git calls were made
    assert all(c[:2] in (["hc", "ls"], ["hc", "get"], ["hc", "server"], ["hc", "machine"]) for c in hc.calls)


def test_clean_single_target_rejects_all_only_flags_before_side_effects(
    env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = env["cfg"]
    hub = env["hub"]
    bd = env["bd"]
    hc_calls: list[list[str]] = []
    git_calls: list[list[str]] = []

    def fail_hc(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        hc_calls.append(list(argv))
        raise AssertionError(f"hc called before flag validation: {argv}")

    def fail_cmd(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        git_calls.append(list(argv))
        raise AssertionError(f"cmd called before flag validation: {argv}")

    def fail_hub(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"hub called before flag validation: {args} {kwargs}")

    monkeypatch.setattr(hub, "get_run", fail_hub)
    monkeypatch.setattr(hub, "list_runs", fail_hub)

    for flag_args in (
        ["--machine", "local"],
        ["--project", "alpha"],
        ["--machine", ""],
        ["--project", ""],
        ["--machine", "local", "--dry-run"],
    ):
        rc = cli.main(
            ["clean", "some-run-id", *flag_args, "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=fail_hc,
            cmd_runner=fail_cmd,
        )
        assert rc == 2
        err = json.loads(capsys.readouterr().out)
        assert err["error"] == "invalid_args"
        assert "--all" in err["message"]

    assert hc_calls == []
    assert git_calls == []

    # Also verify clear error without --json
    rc_plain = cli.main(
        ["clean", "some-run-id", "--project", "alpha"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=fail_hc,
        cmd_runner=fail_cmd,
    )
    assert rc_plain == 2
    assert "--machine and --project can only be used with --all" in capsys.readouterr().err


def test_clean_run_refuses_completed_and_failed_runs_with_live_terminals_real_hc_shape(
    env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = env["repo_dir"]
    base_commit = env["base_commit"]
    wt_root = env["wt_root"]
    cfg = env["cfg"]
    hub = env["hub"]
    hc: _FakeHc = env["hc"]

    # 1. Completed run whose recorded terminal is still live (real hc ls omits labels; hc get has labels)
    wt_comp = create_worktree(str(repo), str(wt_root), "bd-complive", "rclv1111")
    r_comp = hub.create_run_intent(
        "bd-complive",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_comp["worktree"],
        branch=wt_comp["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-comp-live",
    )
    hub.update_run(r_comp["id"], status="completed", outcome="done")
    hc.terminals.append(
        {
            "address": "t-comp-live",
            "name": "coder",
            "state": "live",
            "status": "idle",
            "cwd": "/tmp/elsewhere",
            "labels": {"team.run": r_comp["id"]},
        }
    )

    rc_comp = cli.main(["clean", r_comp["id"], "--yes", "--json"], cfg=cfg, hub_client=hub, hc_runner=hc)
    assert rc_comp == 1
    out_comp = json.loads(capsys.readouterr().out)
    assert out_comp["error"] == "terminal_still_live"
    assert out_comp["terminal"] == "core:local-core-1/t-comp-live"
    assert Path(wt_comp["worktree"]).exists()
    assert _branch_exists(repo, wt_comp["branch"])
    assert hub.get_run(r_comp["id"])["worktree_kept"] is True

    # 2. Exited-unreported run whose recorded terminal is empty/stale, but live terminal carries team.run label
    wt_fail = create_worktree(str(repo), str(wt_root), "bd-faillive", "rflv2222")
    r_fail = hub.create_run_intent(
        "bd-faillive",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_fail["worktree"],
        branch=wt_fail["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="",
    )
    hub.update_run(r_fail["id"], status="exited_unreported", outcome="failed")
    hc.terminals.append(
        {
            "address": "t-rebound",
            "name": "coder",
            "state": "live",
            "status": "idle",
            "cwd": "/tmp/elsewhere",
            "labels": {"team.run": r_fail["id"]},
        }
    )

    with pytest.raises(cli.CliError) as exc_fail:
        clean_run(target_id=r_fail["id"], hub_client=hub, yes=True, hc_runner=hc)
    assert exc_fail.value.payload["error"] == "terminal_still_live"
    assert exc_fail.value.payload["terminal"] == "core:local-core-1/t-rebound"
    assert Path(wt_fail["worktree"]).exists()

    # 3. Completed run whose recorded terminal finished, but another live terminal has cwd inside worktree
    wt_cwd = create_worktree(str(repo), str(wt_root), "bd-cwdlive", "rcwd3333")
    sub_dir = Path(wt_cwd["worktree"]) / "nested"
    sub_dir.mkdir()
    r_cwd = hub.create_run_intent(
        "bd-cwdlive",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_cwd["worktree"],
        branch=wt_cwd["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-finished",
    )
    hub.update_run(r_cwd["id"], status="completed", outcome="done")
    hc.terminals.append(
        {
            "address": "t-finished",
            "name": "coder",
            "state": "finished",
            "status": "exited",
            "cwd": str(sub_dir),
            "labels": {"team.run": r_cwd["id"]},
        }
    )
    hc.terminals.append(
        {
            "address": "t-visitor",
            "name": "zsh",
            "state": "live",
            "cwd": str(sub_dir),
            "labels": {},
        }
    )

    with pytest.raises(cli.CliError) as exc_cwd:
        clean_run(target_id=r_cwd["id"], hub_client=hub, yes=True, hc_runner=hc)
    assert exc_cwd.value.payload["error"] == "terminal_still_live"
    assert exc_cwd.value.payload["terminal"] == "core:local-core-1/t-visitor"
    assert Path(wt_cwd["worktree"]).exists()

    # 4. Sibling directory prefix (wt-1 vs wt-10) and remote machine with same path do NOT false-positive,
    #    and a terminal whose hc get label shows a DIFFERENT owner is safe to clean when cwd is elsewhere.
    wt_safe = create_worktree(str(repo), str(wt_root), "bd-safe", "rsafe444")
    sibling_dir = Path(f"{wt_safe['worktree']}-other")
    sibling_dir.mkdir(parents=True, exist_ok=True)
    r_safe = hub.create_run_intent(
        "bd-safe",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_safe["worktree"],
        branch=wt_safe["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-reused",
    )
    hub.update_run(r_safe["id"], status="completed", outcome="done")
    hc.terminals.append(
        {
            "address": "t-reused",
            "name": "coder",
            "state": "live",
            "status": "idle",
            "cwd": str(sibling_dir),
            "labels": {"team.run": "some-other-run"},
        }
    )
    hc.terminals.append(
        {
            "address": "remote-box/t9",
            "name": "zsh",
            "state": "live",
            "cwd": wt_safe["worktree"],
            "labels": {},
        }
    )

    res_safe = clean_run(target_id=r_safe["id"], hub_client=hub, hc_runner=hc)
    assert res_safe["run"]["worktree_kept"] is False
    assert not Path(wt_safe["worktree"]).exists()
