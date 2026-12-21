"""Unit and integration tests for merged-branch detection, worktree teardown, and `team clean`."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from herdr_team.commands.clean import clean_all_runs, clean_run
from herdr_team.commands.complete import complete_bead
from herdr_team.herdr import HerdrError, hc_ls
from herdr_team.worktrees import (
    create_worktree,
    teardown_worktree_preserve_branch,
)
from tests._clean_fixtures import (
    _branch_exists,
    _commit_file,
    _FakeHc,
)


def test_clean_all_runs_dry_run_and_safe_mode(
    env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = env["repo_dir"]
    base_commit = env["base_commit"]
    wt_root = env["wt_root"]
    cfg = env["cfg"]
    hub = env["hub"]
    bd = env["bd"]
    hc: _FakeHc = env["hc"]

    wt_live = create_worktree(str(repo), str(wt_root), "bd-live", "r1live00")
    r_live = hub.create_run_intent(
        "bd-live",
        "coder",
        "local",
        project="alpha",
        repo=str(repo),
        worktree=wt_live["worktree"],
        branch=wt_live["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-live",
    )
    hub.update_run(r_live["id"], status="running")
    hc.terminals.append({"address": "t-live", "name": "coder", "state": "live", "status": "working"})

    # Missing worktree whose branch has unmerged commits -> pruned, branch preserved
    wt_miss = create_worktree(str(repo), str(wt_root), "bd-miss", "r2miss00")
    _commit_file(Path(wt_miss["worktree"]), "keep.txt", "keep\n", "unmerged")
    shutil.rmtree(wt_miss["worktree"])
    r_miss = hub.create_run_intent(
        "bd-miss",
        "coder",
        "local",
        project="alpha",
        repo=str(repo),
        worktree=wt_miss["worktree"],
        branch=wt_miss["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-miss",
    )
    hub.update_run(r_miss["id"], status="completed", outcome="review")

    wt_clean = create_worktree(str(repo), str(wt_root), "bd-clean", "r3cln000")
    r_clean = hub.create_run_intent(
        "bd-clean",
        "coder",
        "local",
        project="alpha",
        repo=str(repo),
        worktree=wt_clean["worktree"],
        branch=wt_clean["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-cln",
    )
    hub.update_run(r_clean["id"], status="completed", outcome="review")

    wt_mrg = create_worktree(str(repo), str(wt_root), "bd-mrg", "r4mrg000")
    _commit_file(Path(wt_mrg["worktree"]), "m.txt", "m\n", "m")
    subprocess.run(["git", "merge", "--ff-only", wt_mrg["branch"]], cwd=repo, check=True, capture_output=True)
    r_mrg = hub.create_run_intent(
        "bd-mrg",
        "coder",
        "local",
        project="alpha",
        repo=str(repo),
        worktree=wt_mrg["worktree"],
        branch=wt_mrg["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-mrg",
    )
    hub.update_run(r_mrg["id"], status="completed", outcome="done")

    wt_closed = create_worktree(str(repo), str(wt_root), "bd-closed", "r5cls000")
    _commit_file(Path(wt_closed["worktree"]), "c.txt", "c\n", "c")
    r_closed = hub.create_run_intent(
        "bd-closed",
        "coder",
        "local",
        project="alpha",
        repo=str(repo),
        worktree=wt_closed["worktree"],
        branch=wt_closed["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-cls",
    )
    hub.update_run(r_closed["id"], status="completed", outcome="done")

    wt_dirty = create_worktree(str(repo), str(wt_root), "bd-dirty", "r6drt000")
    (Path(wt_dirty["worktree"]) / "dirty.txt").write_text("wip\n", encoding="utf-8")
    r_dirty = hub.create_run_intent(
        "bd-dirty",
        "coder",
        "local",
        project="beta",
        repo=str(repo),
        worktree=wt_dirty["worktree"],
        branch=wt_dirty["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-drt",
    )
    hub.update_run(r_dirty["id"], status="completed", outcome="review")

    rc_dry = cli.main(["clean", "--all", "--dry-run", "--json"], cfg=cfg, hub_client=hub, bd_client=bd, hc_runner=hc)
    assert rc_dry == 0
    dry_out = json.loads(capsys.readouterr().out)
    assert dry_out["counts"]["would_clean"] == 4
    assert dry_out["counts"]["skipped_live"] == 1
    assert dry_out["counts"]["skipped_unmerged"] == 1
    assert dry_out["skipped_unmerged_ids"] == [r_dirty["id"]]
    assert dry_out["skipped_dirty_ids"] == [r_dirty["id"]]
    assert Path(wt_clean["worktree"]).exists()
    assert hub.get_run(r_clean["id"])["worktree_kept"] is True

    rc_safe = cli.main(["clean", "--all", "--json"], cfg=cfg, hub_client=hub, bd_client=bd, hc_runner=hc)
    assert rc_safe == 0
    safe_out = json.loads(capsys.readouterr().out)
    assert safe_out["counts"]["cleaned"] == 4
    assert safe_out["counts"]["skipped_live"] == 1
    assert safe_out["counts"]["skipped_unmerged"] == 1
    assert safe_out["skipped_unmerged_ids"] == [r_dirty["id"]]
    assert safe_out["skipped_dirty_ids"] == [r_dirty["id"]]
    assert _branch_exists(repo, wt_miss["branch"])
    assert not Path(wt_clean["worktree"]).exists()
    assert not Path(wt_mrg["worktree"]).exists()
    assert not _branch_exists(repo, wt_mrg["branch"])
    assert not Path(wt_closed["worktree"]).exists()
    assert _branch_exists(repo, wt_closed["branch"])
    closed_item = next(item for item in safe_out["cleaned"] if item["run_id"] == r_closed["id"])
    assert closed_item["branch_kept"] is True
    assert closed_item["unmerged_commit_count"] == 1
    assert closed_item["removal"]["branch_deleted"] is False
    assert Path(wt_dirty["worktree"]).exists()


def test_clean_all_runs_skips_live_completed_terminal(env: dict[str, Any]) -> None:
    repo = env["repo_dir"]
    base_commit = env["base_commit"]
    wt_root = env["wt_root"]
    hub = env["hub"]
    bd = env["bd"]
    hc: _FakeHc = env["hc"]

    # Completed run whose PTY is still live -> must be skipped
    wt_comp_live = create_worktree(str(repo), str(wt_root), "bd-clive", "rcomp001")
    r_comp_live = hub.create_run_intent(
        "bd-clive",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_comp_live["worktree"],
        branch=wt_comp_live["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-comp-live",
    )
    hub.update_run(r_comp_live["id"], status="completed", outcome="done")
    hc.terminals.append({"address": "t-comp-live", "name": "coder", "state": "live", "status": "idle"})

    # Completed run whose old terminal was reused by a DIFFERENT active run -> allowed to clean
    wt_reused = create_worktree(str(repo), str(wt_root), "bd-reused", "rcomp002")
    r_old = hub.create_run_intent(
        "bd-reused",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_reused["worktree"],
        branch=wt_reused["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-shared",
    )
    hub.update_run(r_old["id"], status="completed", outcome="done")
    r_new = hub.create_run_intent(
        "bd-new",
        "coder",
        "local",
        repo=str(repo),
        worktree="",
        branch="",
        base_commit="",
        base_branch="",
        terminal="t-shared",
        worktree_kept=False,
    )
    hub.update_run(r_new["id"], status="running")
    hc.terminals.append({"address": "t-shared", "name": "coder", "state": "live", "status": "working"})

    res = clean_all_runs(hub_client=hub, bd_client=bd, hc_runner=hc)
    assert res["counts"]["skipped_live"] == 1
    assert res["skipped"][0]["run_id"] == r_comp_live["id"]
    assert res["counts"]["cleaned"] == 1
    assert res["cleaned"][0]["run_id"] == r_old["id"]
    assert Path(wt_comp_live["worktree"]).exists()


def test_clean_all_runs_keep_branches_yes_and_filters(
    env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = env["repo_dir"]
    base_commit = env["base_commit"]
    wt_root = env["wt_root"]
    cfg = env["cfg"]
    hub = env["hub"]
    bd = env["bd"]
    hc: _FakeHc = env["hc"]

    wt_dirty = create_worktree(str(repo), str(wt_root), "bd-d1", "rd100000")
    (Path(wt_dirty["worktree"]) / "dirty.txt").write_text("wip\n", encoding="utf-8")
    r_dirty = hub.create_run_intent(
        "bd-d1",
        "coder",
        "core:local-core-1",
        project="beta",
        repo=str(repo),
        worktree=wt_dirty["worktree"],
        branch=wt_dirty["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="core:local-core-1/t-d1",
    )
    hub.update_run(r_dirty["id"], status="completed", outcome="review")

    res_wrong_mach = clean_all_runs(hub_client=hub, bd_client=bd, machine="remote-box", hc_runner=hc)
    assert res_wrong_mach["counts"]["total_candidates"] == 0

    rc_keep = cli.main(
        ["clean", "--all", "--keep-branches", "--project", "beta", "--machine", "local", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_keep == 0
    keep_out = json.loads(capsys.readouterr().out)
    assert keep_out["counts"]["cleaned"] == 1
    assert keep_out["cleaned"][0]["removal"]["auto_committed"] is True
    assert keep_out["cleaned"][0]["removal"]["branch_kept"] is True
    assert _branch_exists(repo, wt_dirty["branch"])

    wt_force = create_worktree(str(repo), str(wt_root), "bd-f1", "rf100000")
    (Path(wt_force["worktree"]) / "force.txt").write_text("force\n", encoding="utf-8")
    r_force = hub.create_run_intent(
        "bd-f1",
        "coder",
        "local",
        project="beta",
        repo=str(repo),
        worktree=wt_force["worktree"],
        branch=wt_force["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-f1",
    )
    hub.update_run(r_force["id"], status="completed", outcome="failed")

    rc_yes = cli.main(
        ["clean", "--all", "--yes", "--project", "beta", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_yes == 0
    assert json.loads(capsys.readouterr().out)["counts"]["cleaned"] == 1
    assert not _branch_exists(repo, wt_force["branch"])


def test_clean_all_runs_failure_isolation_human_output_and_cli_args(
    env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = env["repo_dir"]
    base_commit = env["base_commit"]
    wt_root = env["wt_root"]
    cfg = env["cfg"]
    hub = env["hub"]
    bd = env["bd"]
    hc: _FakeHc = env["hc"]

    wt_ok = create_worktree(str(repo), str(wt_root), "bd-ok", "r8ok0000")
    r_ok = hub.create_run_intent(
        "bd-ok",
        "coder",
        "local",
        project="gamma",
        repo=str(repo),
        worktree=wt_ok["worktree"],
        branch=wt_ok["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-ok",
    )
    hub.update_run(r_ok["id"], status="completed", outcome="done")

    r_bad = hub.create_run_intent(
        "bd-bad",
        "coder",
        "remote-broken",
        project="gamma",
        repo="/nonexistent/repo",
        worktree="/nonexistent/wt",
        branch="bead/bad",
        base_commit=base_commit,
        base_branch="main",
        terminal="remote-broken/t-bad",
    )
    hub.update_run(r_bad["id"], status="completed", outcome="done")

    def mixed_runner(
        argv: list[str], *, input_text: str | None = None, cwd: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        if "remote-broken" in argv:
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="ssh connection refused")
        return subprocess.run(argv, input=input_text, cwd=cwd, check=False, text=True, capture_output=True)

    res_mixed = clean_all_runs(hub_client=hub, bd_client=bd, project="gamma", hc_runner=hc, cmd_runner=mixed_runner)
    assert res_mixed["counts"]["cleaned"] == 1
    assert res_mixed["counts"]["failed"] == 1
    assert res_mixed["cleaned"][0]["run_id"] == r_ok["id"]
    assert res_mixed["failed"][0]["run_id"] == r_bad["id"]

    wt_human = create_worktree(str(repo), str(wt_root), "bd-hum", "r9hum000")
    r_human = hub.create_run_intent(
        "bd-hum",
        "coder",
        "local",
        project="delta",
        repo=str(repo),
        worktree=wt_human["worktree"],
        branch=wt_human["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-hum",
    )
    hub.update_run(r_human["id"], status="completed", outcome="done")

    rc_human = cli.main(["clean", "--all", "--project", "delta"], cfg=cfg, hub_client=hub, bd_client=bd, hc_runner=hc)
    assert rc_human == 0
    human_text = capsys.readouterr().out
    assert "Cleaned 1, skipped 0 (0 live, 0 dirty/unmerged), failed 0" in human_text
    assert r_human["id"] in human_text

    rc_neither = cli.main(["clean", "--json"], cfg=cfg, hub_client=hub, hc_runner=hc)
    assert rc_neither == 2
    assert json.loads(capsys.readouterr().out)["error"] == "missing_target"

    rc_both = cli.main(["clean", r_human["id"], "--all", "--json"], cfg=cfg, hub_client=hub, hc_runner=hc)
    assert rc_both == 2
    assert json.loads(capsys.readouterr().out)["error"] == "invalid_args"


def test_closed_bead_unmerged_branch_clean_all_without_and_with_yes(
    env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = env["repo_dir"]
    base_commit = env["base_commit"]
    wt_root = env["wt_root"]
    cfg = env["cfg"]
    hub = env["hub"]
    bd = env["bd"]
    hc: _FakeHc = env["hc"]

    # Closed bead with 2 unmerged commits on recorded branch
    bd.issues["bd-cls-unm"] = {
        "id": "bd-cls-unm",
        "title": "Closed Unmerged",
        "status": "closed",
        "labels": [],
        "comments": [],
    }
    wt_cls = create_worktree(str(repo), str(wt_root), "bd-cls-unm", "rcls1111")
    _commit_file(Path(wt_cls["worktree"]), "c1.txt", "1\n", "commit 1")
    _commit_file(Path(wt_cls["worktree"]), "c2.txt", "2\n", "commit 2")
    r_cls = hub.create_run_intent(
        "bd-cls-unm",
        "coder",
        "local",
        project="p-closed",
        repo=str(repo),
        worktree=wt_cls["worktree"],
        branch=wt_cls["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-cls1",
    )
    hub.update_run(r_cls["id"], status="completed", outcome="done")

    # Closed bead with missing worktree on disk + 1 unmerged commit
    bd.issues["bd-cls-miss"] = {
        "id": "bd-cls-miss",
        "title": "Closed Missing",
        "status": "closed",
        "labels": [],
        "comments": [],
    }
    wt_miss = create_worktree(str(repo), str(wt_root), "bd-cls-miss", "rcls2222")
    _commit_file(Path(wt_miss["worktree"]), "m1.txt", "1\n", "missing commit 1")
    shutil.rmtree(wt_miss["worktree"])
    r_miss = hub.create_run_intent(
        "bd-cls-miss",
        "coder",
        "local",
        project="p-closed",
        repo=str(repo),
        worktree=wt_miss["worktree"],
        branch=wt_miss["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-cls2",
    )
    hub.update_run(r_miss["id"], status="completed", outcome="done")

    # Closed bead with merged branch -> both worktree and branch removed
    bd.issues["bd-cls-mrg"] = {
        "id": "bd-cls-mrg",
        "title": "Closed Merged",
        "status": "closed",
        "labels": [],
        "comments": [],
    }
    wt_mrg = create_worktree(str(repo), str(wt_root), "bd-cls-mrg", "rcls3333")
    _commit_file(Path(wt_mrg["worktree"]), "ok.txt", "ok\n", "merged commit")
    subprocess.run(
        ["git", "merge", "--no-ff", wt_mrg["branch"], "-m", "merge closed"], cwd=repo, check=True, capture_output=True
    )
    r_mrg = hub.create_run_intent(
        "bd-cls-mrg",
        "coder",
        "local",
        project="p-closed",
        repo=str(repo),
        worktree=wt_mrg["worktree"],
        branch=wt_mrg["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-cls3",
    )
    hub.update_run(r_mrg["id"], status="completed", outcome="done")

    # Dry-run without --yes: names unmerged commit counts and shows branches will be kept
    rc_dry = cli.main(
        ["clean", "--all", "--dry-run", "--project", "p-closed"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_dry == 0
    dry_txt = capsys.readouterr().out
    assert "2 unmerged commits" in dry_txt
    assert "1 unmerged commit" in dry_txt
    assert Path(wt_cls["worktree"]).exists()
    assert _branch_exists(repo, wt_cls["branch"])
    assert _branch_exists(repo, wt_miss["branch"])
    assert _branch_exists(repo, wt_mrg["branch"])

    # Real clean --all without --yes: removes worktree folders, keeps unmerged branches, deletes merged branch
    rc_clean = cli.main(
        ["clean", "--all", "--project", "p-closed"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_clean == 0
    clean_txt = capsys.readouterr().out
    assert "2 unmerged commits" in clean_txt
    assert "1 unmerged commit" in clean_txt
    assert not Path(wt_cls["worktree"]).exists()
    assert _branch_exists(repo, wt_cls["branch"])
    assert _branch_exists(repo, wt_miss["branch"])
    assert not Path(wt_mrg["worktree"]).exists()
    assert not _branch_exists(repo, wt_mrg["branch"])

    # Explicit --yes removes clean worktree AND unmerged branch
    bd.issues["bd-cls-force"] = {
        "id": "bd-cls-force",
        "title": "Closed Force",
        "status": "closed",
        "labels": [],
        "comments": [],
    }
    wt_frc = create_worktree(str(repo), str(wt_root), "bd-cls-force", "rcls4444")
    _commit_file(Path(wt_frc["worktree"]), "f.txt", "f\n", "unmerged force")
    r_frc = hub.create_run_intent(
        "bd-cls-force",
        "coder",
        "local",
        project="p-closed",
        repo=str(repo),
        worktree=wt_frc["worktree"],
        branch=wt_frc["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-cls4",
    )
    hub.update_run(r_frc["id"], status="completed", outcome="done")

    rc_yes = cli.main(
        ["clean", "--all", "--yes", "--project", "p-closed", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_yes == 0
    yes_out = json.loads(capsys.readouterr().out)
    assert yes_out["counts"]["cleaned"] == 1
    assert not Path(wt_frc["worktree"]).exists()
    assert not _branch_exists(repo, wt_frc["branch"])


def test_clean_all_checks_label_and_cwd_ownership_on_real_hc_shape(env: dict[str, Any]) -> None:
    repo = env["repo_dir"]
    base_commit = env["base_commit"]
    wt_root = env["wt_root"]
    hub = env["hub"]
    bd = env["bd"]
    hc: _FakeHc = env["hc"]

    # Completed run with empty recorded terminal, owned via label on live terminal (only visible via hc ls --label / hc get)
    wt_lbl = create_worktree(str(repo), str(wt_root), "bd-all-lbl", "ralllbl1")
    r_lbl = hub.create_run_intent(
        "bd-all-lbl",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_lbl["worktree"],
        branch=wt_lbl["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="",
    )
    hub.update_run(r_lbl["id"], status="completed", outcome="done")
    hc.terminals.append(
        {
            "address": "t-all-lbl",
            "state": "live",
            "status": "idle",
            "cwd": "/tmp/other",
            "labels": {"team.run": r_lbl["id"]},
        }
    )

    # Completed run with finished recorded terminal, occupied by live shell whose cwd in hc ls is inside worktree
    wt_fg = create_worktree(str(repo), str(wt_root), "bd-all-fg", "rallfg22")
    r_fg = hub.create_run_intent(
        "bd-all-fg",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_fg["worktree"],
        branch=wt_fg["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-fg-dead",
    )
    hub.update_run(r_fg["id"], status="completed", outcome="done")
    hc.terminals.append(
        {
            "address": "t-fg-live",
            "state": "live",
            "cwd": wt_fg["worktree"],
            "labels": {},
        }
    )

    # Reused recorded terminal whose hc get foreground.cwd is still inside worktree -> still skipped
    wt_fg2 = create_worktree(str(repo), str(wt_root), "bd-all-fg2", "rallfg33")
    r_fg2 = hub.create_run_intent(
        "bd-all-fg2",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_fg2["worktree"],
        branch=wt_fg2["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-reused-fg",
    )
    hub.update_run(r_fg2["id"], status="completed", outcome="done")
    hc.terminals.append(
        {
            "address": "t-reused-fg",
            "state": "live",
            "cwd": "/tmp/other",
            "foreground": {"cwd": wt_fg2["worktree"]},
            "labels": {"team.run": "other-run"},
        }
    )

    res = clean_all_runs(hub_client=hub, bd_client=bd, yes=True, hc_runner=hc)
    assert res["counts"]["skipped_live"] == 3
    assert res["counts"]["cleaned"] == 0
    assert Path(wt_lbl["worktree"]).exists()
    assert Path(wt_fg["worktree"]).exists()
    assert Path(wt_fg2["worktree"]).exists()


def test_clean_aborts_fail_closed_on_bad_or_indeterminate_hc_snapshots(
    env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = env["repo_dir"]
    base_commit = env["base_commit"]
    wt_root = env["wt_root"]
    cfg = env["cfg"]
    hub = env["hub"]
    bd = env["bd"]

    wt = create_worktree(str(repo), str(wt_root), "bd-badhc", "rbadhc11")
    run = hub.create_run_intent(
        "bd-badhc",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt["worktree"],
        branch=wt["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-badhc",
    )
    hub.update_run(run["id"], status="completed", outcome="done")

    bad_responses = [
        subprocess.CompletedProcess(["hc", "ls"], 0, stdout="", stderr=""),
        subprocess.CompletedProcess(["hc", "ls"], 0, stdout="   \n", stderr=""),
        subprocess.CompletedProcess(["hc", "ls"], 0, stdout="{not-json", stderr=""),
        subprocess.CompletedProcess(["hc", "ls"], 0, stdout="[]", stderr=""),
        subprocess.CompletedProcess(["hc", "ls"], 0, stdout="null", stderr=""),
        subprocess.CompletedProcess(["hc", "ls"], 0, stdout="{}", stderr=""),
        subprocess.CompletedProcess(["hc", "ls"], 0, stdout=json.dumps({"machines": []}), stderr=""),
        subprocess.CompletedProcess(["hc", "ls"], 0, stdout=json.dumps({"terminals": None}), stderr=""),
        subprocess.CompletedProcess(["hc", "ls"], 0, stdout=json.dumps({"terminals": {}}), stderr=""),
        subprocess.CompletedProcess(["hc", "ls"], 1, stdout="", stderr="daemon not running"),
    ]

    for resp in bad_responses:

        def bad_hc(
            argv: list[str], *, _resp: subprocess.CompletedProcess[str] = resp, **_: Any
        ) -> subprocess.CompletedProcess[str]:
            if argv[:3] == ["hc", "server", "status"]:
                return subprocess.CompletedProcess(
                    argv, 0, stdout=json.dumps({"core": {"id": "local-core-1", "name": "local"}}), stderr=""
                )
            if argv[:3] == ["hc", "machine", "ls"]:
                return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"machines": []}), stderr="")
            return _resp

        # Direct hc_ls rejects every malformed/empty/missing-terminals snapshot
        with pytest.raises(HerdrError):
            hc_ls(all_terminals=True, runner=bad_hc)

        # Single-run destructive clean refuses and preserves worktree & branch
        rc = cli.main(
            ["clean", run["id"], "--yes", "--json"],
            cfg=cfg,
            hub_client=hub,
            hc_runner=bad_hc,
        )
        assert rc == 1
        out = json.loads(capsys.readouterr().out)
        assert out["error"] == "indeterminate_snapshot"
        assert Path(wt["worktree"]).exists()
        assert _branch_exists(repo, wt["branch"])
        assert hub.get_run(run["id"])["worktree_kept"] is True

        # Bulk clean --all --yes also aborts without touching candidates
        with pytest.raises(cli.CliError) as exc_all:
            clean_all_runs(hub_client=hub, bd_client=bd, yes=True, hc_runner=bad_hc)
        assert exc_all.value.payload["error"] == "indeterminate_snapshot"
        assert Path(wt["worktree"]).exists()
        assert _branch_exists(repo, wt["branch"])

    # Indeterminate hc get response when inspecting a live recorded terminal also aborts fail-closed
    def bad_get_hc(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if argv[:3] == ["hc", "server", "status"]:
            return subprocess.CompletedProcess(
                argv, 0, stdout=json.dumps({"core": {"id": "local-core-1", "name": "local"}}), stderr=""
            )
        if argv[:3] == ["hc", "machine", "ls"]:
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"machines": []}), stderr="")
        if argv[:2] == ["hc", "ls"]:
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout=json.dumps({"machines": [], "terminals": [{"address": "t-badhc", "state": "live"}]}),
                stderr="",
            )
        if argv[:2] == ["hc", "get"]:
            return subprocess.CompletedProcess(argv, 0, stdout="{broken", stderr="")
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="unexpected")

    with pytest.raises(cli.CliError) as exc_get:
        clean_run(target_id=run["id"], hub_client=hub, yes=True, hc_runner=bad_get_hc)
    assert exc_get.value.payload["error"] == "indeterminate_snapshot"
    assert Path(wt["worktree"]).exists()
    assert _branch_exists(repo, wt["branch"])


def test_keep_branches_and_bulk_cleanup_avoid_redundant_full_diffs(
    env: dict[str, Any],
) -> None:
    repo = env["repo_dir"]
    base_commit = env["base_commit"]
    wt_root = env["wt_root"]
    hub = env["hub"]
    bd = env["bd"]
    hc: _FakeHc = env["hc"]

    diff_cmds: list[list[str]] = []

    def spy_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        # Track full diff rendering commands (exclude `git diff --cached --quiet` staging check)
        if argv[:2] == ["git", "diff"] and "--quiet" not in argv:
            diff_cmds.append(list(argv))
        return subprocess.run(argv, input=input_text, cwd=cwd, check=False, text=True, capture_output=True)

    # 1. Direct teardown_worktree_preserve_branch on dirty worktree computes ZERO full diffs
    wt_td = create_worktree(str(repo), str(wt_root), "bd-nodiff-td", "rnd11111")
    (Path(wt_td["worktree"]) / "wip.txt").write_text("wip\n", encoding="utf-8")
    diff_cmds.clear()
    res_td = teardown_worktree_preserve_branch(
        str(repo),
        wt_td["worktree"],
        wt_td["branch"],
        base_commit,
        base_branch="main",
        runner=spy_runner,
    )
    assert res_td["worktree_removed"] is True
    assert res_td["auto_committed"] is True
    assert diff_cmds == []

    # 2. clean_all_runs --keep-branches computes ZERO full diffs
    wt_bulk = create_worktree(str(repo), str(wt_root), "bd-nodiff-bulk", "rnd22222")
    (Path(wt_bulk["worktree"]) / "wip2.txt").write_text("wip2\n", encoding="utf-8")
    r_bulk = hub.create_run_intent(
        "bd-nodiff-bulk",
        "coder",
        "local",
        project="p-nodiff",
        repo=str(repo),
        worktree=wt_bulk["worktree"],
        branch=wt_bulk["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-nd2",
    )
    hub.update_run(r_bulk["id"], status="completed", outcome="review")
    diff_cmds.clear()
    res_bulk = clean_all_runs(
        hub_client=hub,
        bd_client=bd,
        project="p-nodiff",
        keep_branches=True,
        hc_runner=hc,
        cmd_runner=spy_runner,
    )
    assert res_bulk["counts"]["cleaned"] == 1
    assert diff_cmds == []

    # 3. complete_bead --teardown computes ZERO full diffs
    bd.issues["bd-nodiff-comp"] = {
        "id": "bd-nodiff-comp",
        "title": "NDC",
        "status": "open",
        "labels": [],
        "comments": [],
    }
    wt_comp = create_worktree(str(repo), str(wt_root), "bd-nodiff-comp", "rnd33333")
    (Path(wt_comp["worktree"]) / "wip3.txt").write_text("wip3\n", encoding="utf-8")
    r_comp = hub.create_run_intent(
        "bd-nodiff-comp",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_comp["worktree"],
        branch=wt_comp["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-nd3",
        is_temp=True,
    )
    hub.update_run(r_comp["id"], status="running")
    diff_cmds.clear()
    res_comp = complete_bead(
        bead_id="bd-nodiff-comp",
        hub_client=hub,
        bd_client=bd,
        outcome="review",
        run_id=r_comp["id"],
        teardown=True,
        hc_runner=hc,
        cmd_runner=spy_runner,
    )
    assert res_comp["teardown"]["worktree_removed"] is True
    assert diff_cmds == []

    # 4. clean_run --dry-run and refused clean_run compute ZERO full diffs; clean_run --keep-branches renders at most once for output
    wt_single = create_worktree(str(repo), str(wt_root), "bd-nodiff-single", "rnd44444")
    (Path(wt_single["worktree"]) / "wip4.txt").write_text("wip4\n", encoding="utf-8")
    r_single = hub.create_run_intent(
        "bd-nodiff-single",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_single["worktree"],
        branch=wt_single["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-nd4",
    )
    hub.update_run(r_single["id"], status="completed", outcome="review")

    diff_cmds.clear()
    preview = clean_run(
        target_id=r_single["id"], hub_client=hub, dry_run=True, keep_branches=True, hc_runner=hc, cmd_runner=spy_runner
    )
    assert preview["would_auto_commit"] is True
    assert diff_cmds == []

    with pytest.raises(cli.CliError):
        clean_run(target_id=r_single["id"], hub_client=hub, hc_runner=hc, cmd_runner=spy_runner)
    assert diff_cmds == []

    res_single = clean_run(
        target_id=r_single["id"],
        hub_client=hub,
        keep_branches=True,
        hc_runner=hc,
        cmd_runner=spy_runner,
    )
    assert res_single["removal"]["worktree_removed"] is True
    assert res_single["diff"] is not None
    # Exactly one inspect_diff pass (4 git diff calls: unstaged, staged, --stat, ...HEAD), never 2x or 3x
    assert len(diff_cmds) == 4
