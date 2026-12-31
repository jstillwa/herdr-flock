"""Unit and integration tests for merged-branch detection, worktree teardown, and `team clean`."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from herdr_team.commands.clean import clean_all_runs, clean_run
from herdr_team.commands.complete import complete_bead
from herdr_team.config import TeamConfig
from herdr_team.hub_client import HubClient
from herdr_team.hub_server import create_app
from herdr_team.worktrees import (
    create_worktree,
)
from tests._asgi import SyncASGITransport
from tests._clean_fixtures import (
    HUB_TOKEN,
    _branch_exists,
    _commit_file,
    _FakeHc,
    _init_git_repo,
)


def test_complete_bead_auto_teardown_clean_and_dirty_defaults(env: dict[str, Any]) -> None:
    repo = env["repo_dir"]
    base_commit = env["base_commit"]
    wt_root = env["wt_root"]
    hub = env["hub"]
    bd = env["bd"]
    hc: _FakeHc = env["hc"]
    hc.terminals.append({"address": "t0", "name": "lead", "state": "live", "status": "idle"})

    # Clean temp worktree -> auto-removed
    bd.issues["bd-a"] = {"id": "bd-a", "title": "A", "status": "open", "labels": [], "comments": []}
    wt_a = create_worktree(str(repo), str(wt_root), "bd-a", "runaaa111")
    run_a = hub.create_run_intent(
        "bd-a",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_a["worktree"],
        branch=wt_a["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t1",
        lead_addr="t0",
        is_temp=True,
    )
    hub.update_run(run_a["id"], status="running")
    res_a = complete_bead(
        bead_id="bd-a", hub_client=hub, bd_client=bd, outcome="done", run_id=run_a["id"], hc_runner=hc
    )
    assert res_a["run"]["worktree_kept"] is False
    assert res_a["teardown"]["worktree_removed"] is True
    assert not Path(wt_a["worktree"]).exists()
    assert not _branch_exists(repo, wt_a["branch"])

    # Dirty temp worktree -> retained by default (on_dirty)
    bd.issues["bd-b"] = {"id": "bd-b", "title": "B", "status": "open", "labels": [], "comments": []}
    wt_b = create_worktree(str(repo), str(wt_root), "bd-b", "runbbb222")
    (Path(wt_b["worktree"]) / "dirty.txt").write_text("dirty\n", encoding="utf-8")
    run_b = hub.create_run_intent(
        "bd-b",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_b["worktree"],
        branch=wt_b["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t2",
        lead_addr="t0",
        is_temp=True,
    )
    hub.update_run(run_b["id"], status="running")
    res_b = complete_bead(
        bead_id="bd-b", hub_client=hub, bd_client=bd, outcome="review", run_id=run_b["id"], hc_runner=hc
    )
    assert res_b["run"]["worktree_kept"] is True
    assert "teardown" not in res_b
    assert Path(wt_b["worktree"]).exists()

    # Clean worktree with unmerged commits -> retained by default
    bd.issues["bd-u"] = {"id": "bd-u", "title": "U", "status": "open", "labels": [], "comments": []}
    wt_u = create_worktree(str(repo), str(wt_root), "bd-u", "runuuu333")
    _commit_file(Path(wt_u["worktree"]), "committed.txt", "unmerged\n", "unmerged commit")
    run_u = hub.create_run_intent(
        "bd-u",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_u["worktree"],
        branch=wt_u["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="tu",
        lead_addr="t0",
        is_temp=True,
    )
    hub.update_run(run_u["id"], status="running")
    res_u = complete_bead(
        bead_id="bd-u", hub_client=hub, bd_client=bd, outcome="review", run_id=run_u["id"], hc_runner=hc
    )
    assert res_u["run"]["worktree_kept"] is True
    assert Path(wt_u["worktree"]).exists()


def test_complete_bead_teardown_flag_keep_worktree_and_error_isolation(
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
    hc.terminals.append({"address": "t0", "name": "lead", "state": "live", "status": "idle"})

    # --teardown on dirty worktree -> auto-commits, removes folder, keeps branch, notes branch in Lead notice
    bd.issues["bd-c"] = {"id": "bd-c", "title": "C", "status": "open", "labels": [], "comments": []}
    wt_c = create_worktree(str(repo), str(wt_root), "bd-c", "runccc333")
    (Path(wt_c["worktree"]) / "wip.txt").write_text("wip work\n", encoding="utf-8")
    run_c = hub.create_run_intent(
        "bd-c",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_c["worktree"],
        branch=wt_c["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t3",
        lead_addr="t0",
        is_temp=True,
    )
    hub.update_run(run_c["id"], status="running")
    rc_c = cli.main(
        ["complete", "bd-c", "--outcome", "review", "--run", run_c["id"], "--teardown", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_c == 0
    out_c = json.loads(capsys.readouterr().out)
    assert out_c["run"]["worktree_kept"] is False
    assert out_c["teardown"]["auto_committed"] is True
    assert out_c["teardown"]["branch_kept"] is True
    assert not Path(wt_c["worktree"]).exists()
    assert _branch_exists(repo, wt_c["branch"])
    msgs_c = hub.list_messages(bead_id="bd-c")
    assert len(msgs_c) == 1
    assert wt_c["branch"] in msgs_c[0]["body"]
    assert "preserved" in msgs_c[0]["body"]

    # --teardown on clean-with-unmerged-commits -> removes folder, preserves branch
    bd.issues["bd-cu"] = {"id": "bd-cu", "title": "CU", "status": "open", "labels": [], "comments": []}
    wt_cu = create_worktree(str(repo), str(wt_root), "bd-cu", "runcu444")
    _commit_file(Path(wt_cu["worktree"]), "feat.txt", "feat\n", "feat commit")
    run_cu = hub.create_run_intent(
        "bd-cu",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_cu["worktree"],
        branch=wt_cu["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="tcu",
        lead_addr="t0",
        is_temp=True,
    )
    hub.update_run(run_cu["id"], status="running")
    res_cu = complete_bead(
        bead_id="bd-cu",
        hub_client=hub,
        bd_client=bd,
        outcome="review",
        run_id=run_cu["id"],
        teardown=True,
        hc_runner=hc,
    )
    assert res_cu["run"]["worktree_kept"] is False
    assert res_cu["teardown"]["auto_committed"] is False
    assert res_cu["teardown"]["branch_kept"] is True
    assert not Path(wt_cu["worktree"]).exists()
    assert _branch_exists(repo, wt_cu["branch"])

    # --keep-worktree retains clean worktree
    bd.issues["bd-d"] = {"id": "bd-d", "title": "D", "status": "open", "labels": [], "comments": []}
    wt_d = create_worktree(str(repo), str(wt_root), "bd-d", "runddd444")
    run_d = hub.create_run_intent(
        "bd-d",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_d["worktree"],
        branch=wt_d["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t4",
        lead_addr="t0",
        is_temp=True,
    )
    hub.update_run(run_d["id"], status="running")
    rc_d = cli.main(
        ["complete", "bd-d", "--outcome", "done", "--run", run_d["id"], "--keep-worktree", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_d == 0
    out_d = json.loads(capsys.readouterr().out)
    assert out_d["run"]["worktree_kept"] is True
    assert Path(wt_d["worktree"]).exists()

    # Teardown error never aborts completion or Lead notice
    bd.issues["bd-e"] = {"id": "bd-e", "title": "E", "status": "open", "labels": [], "comments": []}
    run_e = hub.create_run_intent(
        "bd-e",
        "coder",
        "local",
        repo=str(repo),
        worktree=str(env["tmp_path"] / "broken-wt"),
        branch="bead/bd-e--fail",
        base_commit=base_commit,
        base_branch="main",
        terminal="t5",
        lead_addr="t0",
        is_temp=True,
    )
    hub.update_run(run_e["id"], status="running")

    def failing_runner(
        argv: list[str], *, input_text: str | None = None, cwd: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        del argv, input_text, cwd
        raise FileNotFoundError("simulated git missing")

    res_e = complete_bead(
        bead_id="bd-e",
        hub_client=hub,
        bd_client=bd,
        outcome="done",
        run_id=run_e["id"],
        teardown=True,
        hc_runner=hc,
        cmd_runner=failing_runner,
    )
    assert res_e["run"]["status"] == "completed"
    assert res_e["run"]["worktree_kept"] is True
    assert "teardown_error" in res_e
    assert len(hub.list_messages(bead_id="bd-e")) == 1


def test_detached_head_and_switched_branch_protects_recorded_branch_across_clean_and_complete(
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
    hc.terminals.append({"address": "t0", "name": "lead", "state": "live", "status": "idle"})

    # 1. Detached HEAD at base_commit with 2 unique commits on recorded branch
    bd.issues["bd-det1"] = {"id": "bd-det1", "title": "Det1", "status": "open", "labels": [], "comments": []}
    wt_det = create_worktree(str(repo), str(wt_root), "bd-det1", "rdet1111")
    wt_det_path = Path(wt_det["worktree"])
    _commit_file(wt_det_path, "u1.txt", "u1\n", "unique 1")
    _commit_file(wt_det_path, "u2.txt", "u2\n", "unique 2")
    subprocess.run(["git", "checkout", "--detach", base_commit], cwd=wt_det_path, check=True, capture_output=True)
    r_det = hub.create_run_intent(
        "bd-det1",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_det["worktree"],
        branch=wt_det["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-det1",
        lead_addr="t0",
        is_temp=True,
    )
    hub.update_run(r_det["id"], status="running")

    # 1a. complete auto-teardown (default) retains worktree and branch
    res_comp = complete_bead(
        bead_id="bd-det1",
        hub_client=hub,
        bd_client=bd,
        outcome="review",
        run_id=r_det["id"],
        hc_runner=hc,
    )
    assert res_comp["run"]["worktree_kept"] is True
    assert wt_det_path.exists()
    assert _branch_exists(repo, wt_det["branch"])

    # 1b. complete --teardown refuses detached HEAD and keeps worktree + branch
    res_td = complete_bead(
        bead_id="bd-det1",
        hub_client=hub,
        bd_client=bd,
        outcome="review",
        run_id=r_det["id"],
        teardown=True,
        hc_runner=hc,
    )
    assert res_td["run"]["worktree_kept"] is True
    assert "teardown_error" in res_td
    assert "detached HEAD" in res_td["teardown_error"]
    assert wt_det_path.exists()
    assert _branch_exists(repo, wt_det["branch"])

    # 1c. clean <id> without --yes refuses unmerged work and names unmerged commit count
    rc_clean_no_yes = cli.main(
        ["clean", r_det["id"], "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_clean_no_yes == 1
    err_no_yes = json.loads(capsys.readouterr().out)
    assert err_no_yes["error"] == "unmerged_work"
    assert err_no_yes["unmerged_commit_count"] == 2
    assert wt_det_path.exists()
    assert _branch_exists(repo, wt_det["branch"])

    # 1d. clean <id> --yes stops before forced removal because HEAD is detached
    rc_clean_yes = cli.main(
        ["clean", r_det["id"], "--yes", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_clean_yes == 1
    err_yes = json.loads(capsys.readouterr().out)
    assert err_yes["error"] == "worktree_remove_failed"
    assert hub.get_run(r_det["id"])["worktree_kept"] is True
    assert wt_det_path.exists()
    assert _branch_exists(repo, wt_det["branch"])

    # 1e. clean --all (even with closed bead and --yes) refuses forced removal when detached
    bd.issues["bd-det1"]["status"] = "closed"
    res_all_det = clean_all_runs(hub_client=hub, bd_client=bd, yes=True, hc_runner=hc)
    assert any(f["run_id"] == r_det["id"] and "detached HEAD" in f["error"] for f in res_all_det["failed"])
    assert wt_det_path.exists()
    assert _branch_exists(repo, wt_det["branch"])

    # 2. Clean merged branch whose worktree is detached HEAD -> complete auto-teardown refuses forced removal
    bd.issues["bd-det-mrg"] = {"id": "bd-det-mrg", "title": "DetMrg", "status": "open", "labels": [], "comments": []}
    wt_dm = create_worktree(str(repo), str(wt_root), "bd-det-mrg", "rdetm222")
    _commit_file(Path(wt_dm["worktree"]), "dm.txt", "dm\n", "merged commit")
    subprocess.run(["git", "merge", "--ff-only", wt_dm["branch"]], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "checkout", "--detach", base_commit], cwd=wt_dm["worktree"], check=True, capture_output=True)
    r_dm = hub.create_run_intent(
        "bd-det-mrg",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_dm["worktree"],
        branch=wt_dm["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-dm",
        lead_addr="t0",
        is_temp=True,
    )
    hub.update_run(r_dm["id"], status="running")
    res_dm = complete_bead(
        bead_id="bd-det-mrg",
        hub_client=hub,
        bd_client=bd,
        outcome="done",
        run_id=r_dm["id"],
        hc_runner=hc,
    )
    assert res_dm["run"]["worktree_kept"] is True
    assert "teardown_error" in res_dm
    assert "detached HEAD" in res_dm["teardown_error"]
    assert Path(wt_dm["worktree"]).exists()

    # 3. Worktree switched to another branch -> clean --yes refuses forced removal and keeps recorded branch
    bd.issues["bd-sw"] = {"id": "bd-sw", "title": "Switched", "status": "open", "labels": [], "comments": []}
    wt_sw = create_worktree(str(repo), str(wt_root), "bd-sw", "rsw33333")
    _commit_file(Path(wt_sw["worktree"]), "sw.txt", "sw\n", "recorded commit")
    subprocess.run(["git", "checkout", "-b", "other-branch"], cwd=wt_sw["worktree"], check=True, capture_output=True)
    r_sw = hub.create_run_intent(
        "bd-sw",
        "coder",
        "local",
        repo=str(repo),
        worktree=wt_sw["worktree"],
        branch=wt_sw["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-sw",
    )
    hub.update_run(r_sw["id"], status="completed", outcome="review")
    with pytest.raises(cli.CliError) as exc_sw:
        clean_run(target_id=r_sw["id"], hub_client=hub, yes=True, hc_runner=hc)
    assert exc_sw.value.payload["error"] == "worktree_remove_failed"
    assert "other-branch" in str(exc_sw.value)
    assert Path(wt_sw["worktree"]).exists()
    assert _branch_exists(repo, wt_sw["branch"])


def test_complete_bead_validates_run_ownership_and_uses_non_matching_env_run_only_for_attribution(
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
    hc: _FakeHc = env["hc"]
    hc.terminals.append({"address": "t0", "name": "lead", "state": "live", "status": "idle"})
    hc.terminals.append({"address": "t1", "name": "coder-a", "state": "live", "status": "idle"})
    hc.terminals.append({"address": "t2", "name": "hanno", "state": "live", "status": "idle"})

    lead_run = hub.create_run_intent("", "lead", "local", project="alpha", terminal="t0", is_temp=False)
    hub.update_run(lead_run["id"], status="running")

    # Bead A owns temp run_a (clean worktree + non-zero hops)
    bd.issues["bd-a"] = {
        "id": "bd-a",
        "title": "A",
        "status": "in_progress",
        "labels": ["project:alpha"],
        "comments": [],
    }
    wt_a = create_worktree(str(repo), str(wt_root), "bd-a", "runowner1")
    run_a = hub.create_run_intent(
        "bd-a",
        "coder",
        "local",
        project="alpha",
        repo=str(repo),
        worktree=wt_a["worktree"],
        branch=wt_a["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t1",
        lead_addr="t0",
        max_hops=5,
        is_temp=True,
    )
    hub.update_run(run_a["id"], status="running", hops=2)

    # Bead B has NO run in Hub
    bd.issues["bd-b"] = {
        "id": "bd-b",
        "title": "B",
        "status": "in_progress",
        "labels": ["project:alpha"],
        "comments": [],
    }

    # 1. Explicit --run bound to bd-a when completing bd-b -> error before any Board or Hub write
    rc_err_temp = cli.main(
        ["complete", "bd-b", "--outcome", "done", "--note", "Should not mutate", "--run", run_a["id"], "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_err_temp == 1
    err_temp = json.loads(capsys.readouterr().out)
    assert err_temp["error"] == "run_bead_mismatch"
    assert err_temp["run_id"] == run_a["id"]
    assert err_temp["run_bead_id"] == "bd-a"
    assert err_temp["bead_id"] == "bd-b"
    assert bd.issues["bd-b"]["status"] == "in_progress"
    assert bd.issues["bd-b"]["labels"] == ["project:alpha"]
    assert bd.issues["bd-b"]["comments"] == []
    assert hub.list_messages(bead_id="bd-b") == []
    assert hub.get_run(run_a["id"])["status"] == "running"
    assert hub.get_run(run_a["id"])["worktree_kept"] is True
    assert Path(wt_a["worktree"]).exists()

    # 2. Explicit --run on an unlinked persistent run (bead_id="") -> also rejected before Board write
    pers_unlinked = hub.create_run_intent(
        "", "hanno", "local", project="alpha", terminal="t2", lead_addr="t0", is_temp=False
    )
    hub.update_run(pers_unlinked["id"], status="running")

    rc_err_pers = cli.main(
        ["complete", "bd-b", "--outcome", "review", "--run", pers_unlinked["id"], "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_err_pers == 1
    err_pers = json.loads(capsys.readouterr().out)
    assert err_pers["error"] == "run_bead_mismatch"
    assert err_pers["run_bead_id"] == ""
    assert bd.issues["bd-b"]["labels"] == ["project:alpha"]
    assert hub.list_messages(bead_id="bd-b") == []

    # 3. TEAM_RUN_ID bound to bd-a, complete bd-b (no run) -> run_a untouched, used only for notice attribution
    monkeypatch.setenv("TEAM_RUN_ID", run_a["id"])
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    monkeypatch.delenv("TEAM_AGENT_NAME", raising=False)
    monkeypatch.delenv("TEAM_LEAD_ADDR", raising=False)

    rc_env_b = cli.main(
        [
            "complete",
            "bd-b",
            "--outcome",
            "done",
            "--note",
            "Child done",
            "--verify-cmd",
            "pytest -q",
            "--verify-exit-code",
            "0",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_env_b == 0
    out_env_b = json.loads(capsys.readouterr().out)
    assert out_env_b["bead_id"] == "bd-b"
    assert out_env_b["outcome"] == "done"
    assert out_env_b["run"] is None
    assert "teardown" not in out_env_b
    assert bd.issues["bd-b"]["status"] == "closed"
    assert bd.issues["bd-b"]["comments"] == [{"text": "Child done"}]

    # run_a and its worktree/hops are completely untouched
    persisted_a = hub.get_run(run_a["id"])
    assert persisted_a["status"] == "running"
    assert persisted_a["outcome"] is None
    assert persisted_a["ended_at"] is None
    assert persisted_a["worktree_kept"] is True
    assert persisted_a["hops"] == 2
    assert Path(wt_a["worktree"]).exists()
    assert _branch_exists(repo, wt_a["branch"])

    # Notice attributed to run_a's agent/lead/project without leaking run_a's branch
    msgs_b = hub.list_messages(bead_id="bd-b")
    assert len(msgs_b) == 1
    assert msgs_b[0]["to_addr"] == "core:local-core-1/t0"
    assert msgs_b[0]["from_agent"] == "coder"
    assert msgs_b[0]["project"] == "alpha"
    assert "coder completed bead bd-b (outcome: done). Child done" in msgs_b[0]["body"]
    assert wt_a["branch"] not in msgs_b[0]["body"]

    # 4. TEAM_RUN_ID bound to bd-a, complete bd-c (which owns run_c) -> updates/tears down run_c, leaves run_a untouched
    bd.issues["bd-c"] = {"id": "bd-c", "title": "C", "status": "open", "labels": [], "comments": []}
    wt_c = create_worktree(str(repo), str(wt_root), "bd-c", "runowner2")
    run_c = hub.create_run_intent(
        "bd-c",
        "reviewer",
        "local",
        project="alpha",
        repo=str(repo),
        worktree=wt_c["worktree"],
        branch=wt_c["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t3",
        lead_addr="t0",
        is_temp=True,
    )
    hub.update_run(run_c["id"], status="running")

    rc_env_c = cli.main(
        ["complete", "bd-c", "--outcome", "done", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_env_c == 0
    out_env_c = json.loads(capsys.readouterr().out)
    assert out_env_c["run"]["id"] == run_c["id"]
    assert out_env_c["run"]["status"] == "completed"
    assert out_env_c["run"]["worktree_kept"] is False
    assert out_env_c["teardown"]["worktree_removed"] is True
    assert not Path(wt_c["worktree"]).exists()
    assert hub.get_run(run_a["id"])["status"] == "running"
    assert Path(wt_a["worktree"]).exists()

    # 5. TEAM_RUN_ID on unlinked persistent run (bead_id="") -> updates board, leaves persistent run untouched, uses for attribution
    bd.issues["bd-d"] = {"id": "bd-d", "title": "D", "status": "open", "labels": [], "comments": []}
    monkeypatch.setenv("TEAM_RUN_ID", pers_unlinked["id"])
    rc_env_d = cli.main(
        ["complete", "bd-d", "--outcome", "review", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_env_d == 0
    out_env_d = json.loads(capsys.readouterr().out)
    assert out_env_d["run"] is None
    assert "stage:review" in bd.issues["bd-d"]["labels"]
    assert hub.get_run(pers_unlinked["id"])["status"] == "running"
    assert hub.get_run(pers_unlinked["id"])["bead_id"] == ""
    msgs_d = hub.list_messages(bead_id="bd-d")
    assert len(msgs_d) == 1
    assert msgs_d[0]["from_agent"] == "hanno"
    assert "hanno completed bead bd-d (outcome: review)." in msgs_d[0]["body"]

    # 6. TEAM_RUN_ID bound to bd-e with terminal="" and hops=3 -> completing bd-f leaves run_e hops=3 untouched
    bd.issues["bd-e"] = {"id": "bd-e", "title": "E", "status": "in_progress", "labels": [], "comments": []}
    bd.issues["bd-f"] = {"id": "bd-f", "title": "F", "status": "open", "labels": [], "comments": []}
    run_e = hub.create_run_intent(
        "bd-e", "coder", "local", project="alpha", terminal="", lead_addr="t0", max_hops=5, is_temp=True
    )
    hub.update_run(run_e["id"], status="running", hops=3)
    monkeypatch.setenv("TEAM_RUN_ID", run_e["id"])
    rc_env_f = cli.main(
        ["complete", "bd-f", "--outcome", "review", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_env_f == 0
    capsys.readouterr()
    assert hub.get_run(run_e["id"])["status"] == "running"
    assert hub.get_run(run_e["id"])["hops"] == 3


def test_complete_bead_honors_run_keep_worktree_policy_and_cli_overrides(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from tests._spawn_fixtures import FakeBeadsClient, ScriptedHcRunner

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("TEAM_IS_TEMP", raising=False)
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    monkeypatch.delenv("TEAM_RUN_ID", raising=False)
    monkeypatch.delenv("TEAM_AGENT_NAME", raising=False)
    monkeypatch.delenv("TEAM_LEAD_ADDR", raising=False)

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    wt_root = tmp_path / "worktrees"
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    teams_dir = tmp_path / "teams"
    teams_dir.mkdir(parents=True, exist_ok=True)

    (agents_dir / "keeper.md").write_text(
        "---\n"
        "slug: keeper\n"
        "name: Keeper\n"
        "harness: claude\n"
        "model: sonnet\n"
        "role: Implementer\n"
        "keep_worktree: always\n"
        "---\n\n"
        "Keep clean worktrees.\n",
        encoding="utf-8",
    )
    (agents_dir / "cleaner.md").write_text(
        "---\n"
        "slug: cleaner\n"
        "name: Cleaner\n"
        "harness: claude\n"
        "model: sonnet\n"
        "role: Implementer\n"
        "keep_worktree: on_dirty\n"
        "---\n\n"
        "Clean clean worktrees.\n",
        encoding="utf-8",
    )

    cfg = TeamConfig(
        default_machine="local",
        hub_machine="local",
        worktree_root=str(wt_root),
        default_repo=str(repo),
        agents_dir=str(agents_dir),
        teams_dir=str(teams_dir),
        max_concurrent_runs=8,
    )
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hub_machine="local",
        agents_dir=agents_dir,
        teams_dir=teams_dir,
        start_scheduler=False,
    )
    hub = HubClient("http://testserver", HUB_TOKEN, transport=SyncASGITransport(app))
    bd = FakeBeadsClient(
        {
            "bd-keep-review": {"title": "Profile always review"},
            "bd-keep-done": {"title": "Profile always done"},
            "bd-cli-always": {"title": "CLI spawn override always"},
            "bd-cli-dirty": {"title": "CLI spawn override on_dirty"},
            "bd-comp-keep": {"title": "CLI complete --keep-worktree"},
            "bd-comp-td": {"title": "CLI complete --teardown"},
            "bd-comp-td-keep": {"title": "CLI complete --teardown --keep-worktree"},
        }
    )
    hc = ScriptedHcRunner()

    try:
        # 1. Profile keep_worktree: always -> clean worktree kept after complete (review & done)
        for bid, outcome in (("bd-keep-review", "review"), ("bd-keep-done", "done")):
            assert (
                cli.main(
                    ["spawn", "keeper", bid, "--on", "local", "--repo", str(repo), "--json"],
                    cfg=cfg,
                    hub_client=hub,
                    bd_client=bd,
                    hc_runner=hc,
                    agent_dirs=[agents_dir],
                )
                == 0
            )
            spawn_out = json.loads(capsys.readouterr().out)
            run_id = spawn_out["run"]["id"]
            wt_path = Path(spawn_out["run"]["worktree"])
            branch = spawn_out["run"]["branch"]
            assert spawn_out["run"]["keep_worktree"] == "always"
            assert wt_path.exists()

            assert (
                cli.main(
                    ["complete", bid, "--outcome", outcome, "--run", run_id, "--json"],
                    cfg=cfg,
                    hub_client=hub,
                    bd_client=bd,
                    hc_runner=hc,
                )
                == 0
            )
            comp_out = json.loads(capsys.readouterr().out)
            assert comp_out["run"]["status"] == "completed"
            assert comp_out["run"]["keep_worktree"] == "always"
            assert comp_out["run"]["worktree_kept"] is True
            assert wt_path.exists()
            assert _branch_exists(repo, branch)

        # 2. Profile on_dirty + spawn --keep-worktree always -> clean worktree kept after complete
        assert (
            cli.main(
                [
                    "spawn",
                    "cleaner",
                    "bd-cli-always",
                    "--on",
                    "local",
                    "--repo",
                    str(repo),
                    "--keep-worktree",
                    "always",
                    "--json",
                ],
                cfg=cfg,
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc,
                agent_dirs=[agents_dir],
            )
            == 0
        )
        s_cli_always = json.loads(capsys.readouterr().out)
        assert s_cli_always["run"]["keep_worktree"] == "always"
        wt_cli_always = Path(s_cli_always["run"]["worktree"])

        assert (
            cli.main(
                ["complete", "bd-cli-always", "--outcome", "review", "--run", s_cli_always["run"]["id"], "--json"],
                cfg=cfg,
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc,
            )
            == 0
        )
        c_cli_always = json.loads(capsys.readouterr().out)
        assert c_cli_always["run"]["worktree_kept"] is True
        assert wt_cli_always.exists()

        # 3. Profile always + spawn --keep-worktree on_dirty -> clean worktree removed after complete
        assert (
            cli.main(
                [
                    "spawn",
                    "keeper",
                    "bd-cli-dirty",
                    "--on",
                    "local",
                    "--repo",
                    str(repo),
                    "--keep-worktree",
                    "on_dirty",
                    "--json",
                ],
                cfg=cfg,
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc,
                agent_dirs=[agents_dir],
            )
            == 0
        )
        s_cli_dirty = json.loads(capsys.readouterr().out)
        assert s_cli_dirty["run"]["keep_worktree"] == "on_dirty"
        wt_cli_dirty = Path(s_cli_dirty["run"]["worktree"])

        assert (
            cli.main(
                ["complete", "bd-cli-dirty", "--outcome", "review", "--run", s_cli_dirty["run"]["id"], "--json"],
                cfg=cfg,
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc,
            )
            == 0
        )
        c_cli_dirty = json.loads(capsys.readouterr().out)
        assert c_cli_dirty["run"]["worktree_kept"] is False
        assert not wt_cli_dirty.exists()

        # 4. Profile on_dirty + complete --keep-worktree -> CLI flag still overrides and keeps clean worktree
        assert (
            cli.main(
                ["spawn", "cleaner", "bd-comp-keep", "--on", "local", "--repo", str(repo), "--json"],
                cfg=cfg,
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc,
                agent_dirs=[agents_dir],
            )
            == 0
        )
        s_comp_keep = json.loads(capsys.readouterr().out)
        wt_comp_keep = Path(s_comp_keep["run"]["worktree"])
        assert (
            cli.main(
                [
                    "complete",
                    "bd-comp-keep",
                    "--outcome",
                    "done",
                    "--run",
                    s_comp_keep["run"]["id"],
                    "--keep-worktree",
                    "--json",
                ],
                cfg=cfg,
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc,
            )
            == 0
        )
        c_comp_keep = json.loads(capsys.readouterr().out)
        assert c_comp_keep["run"]["worktree_kept"] is True
        assert wt_comp_keep.exists()

        # 5. Profile always + complete --teardown -> explicit teardown removes worktree unless --keep-worktree is passed
        assert (
            cli.main(
                ["spawn", "keeper", "bd-comp-td", "--on", "local", "--repo", str(repo), "--json"],
                cfg=cfg,
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc,
                agent_dirs=[agents_dir],
            )
            == 0
        )
        s_td = json.loads(capsys.readouterr().out)
        wt_td = Path(s_td["run"]["worktree"])
        assert (
            cli.main(
                ["complete", "bd-comp-td", "--outcome", "done", "--run", s_td["run"]["id"], "--teardown", "--json"],
                cfg=cfg,
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc,
            )
            == 0
        )
        c_td = json.loads(capsys.readouterr().out)
        assert c_td["run"]["worktree_kept"] is False
        assert not wt_td.exists()

        assert (
            cli.main(
                ["spawn", "keeper", "bd-comp-td-keep", "--on", "local", "--repo", str(repo), "--json"],
                cfg=cfg,
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc,
                agent_dirs=[agents_dir],
            )
            == 0
        )
        s_td_keep = json.loads(capsys.readouterr().out)
        wt_td_keep = Path(s_td_keep["run"]["worktree"])
        assert (
            cli.main(
                [
                    "complete",
                    "bd-comp-td-keep",
                    "--outcome",
                    "done",
                    "--run",
                    s_td_keep["run"]["id"],
                    "--teardown",
                    "--keep-worktree",
                    "--json",
                ],
                cfg=cfg,
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc,
            )
            == 0
        )
        c_td_keep = json.loads(capsys.readouterr().out)
        assert c_td_keep["run"]["worktree_kept"] is True
        assert wt_td_keep.exists()
    finally:
        hub.close()
        app.state.store.close()


def test_auto_teardown_kills_live_temp_terminal_for_external_caller_only(
    env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = env["repo_dir"]
    base_commit = env["base_commit"]
    wt_root = env["wt_root"]
    hub = env["hub"]
    bd = env["bd"]
    hc: _FakeHc = env["hc"]
    hc.terminals.append({"address": "t0", "name": "lead", "state": "live", "status": "idle"})

    # 1. External caller (Lead t0) tears down a temp worktree run whose terminal is still live -> kills temp terminal
    monkeypatch.setenv("HC_TERMINAL_ID", "t0")
    monkeypatch.setenv("TEAM_RUN_ID", "lead-run-0")
    bd.issues["bd-ext"] = {"id": "bd-ext", "title": "Ext", "status": "open", "labels": [], "comments": []}
    wt_ext = create_worktree(str(repo), str(wt_root), "bd-ext", "runext111")
    run_ext = hub.create_run_intent(
        "bd-ext",
        "lint-fixer",
        "local",
        repo=str(repo),
        worktree=wt_ext["worktree"],
        branch=wt_ext["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-ext",
        lead_addr="t0",
        is_temp=True,
    )
    hub.update_run(run_ext["id"], status="running")
    hc.terminals.append(
        {
            "address": "t-ext",
            "name": "lint-fixer-bd-ext",
            "state": "live",
            "status": "working",
            "labels": {"team.run": run_ext["id"], "team.temp": "1"},
        }
    )

    res_ext = complete_bead(
        bead_id="bd-ext",
        hub_client=hub,
        bd_client=bd,
        outcome="done",
        run_id=run_ext["id"],
        hc_runner=hc,
    )
    assert res_ext["teardown"]["worktree_removed"] is True
    assert res_ext["teardown"]["terminal_killed"] is True
    assert "t-ext" in hc.killed

    # 2. Self-completion from inside the worker's own terminal -> removes worktree, MUST NOT self-kill
    bd.issues["bd-self"] = {"id": "bd-self", "title": "Self", "status": "open", "labels": [], "comments": []}
    wt_self = create_worktree(str(repo), str(wt_root), "bd-self", "runself222")
    run_self = hub.create_run_intent(
        "bd-self",
        "lint-fixer",
        "local",
        repo=str(repo),
        worktree=wt_self["worktree"],
        branch=wt_self["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-self",
        lead_addr="t0",
        is_temp=True,
    )
    hub.update_run(run_self["id"], status="running")
    hc.terminals.append(
        {
            "address": "t-self",
            "name": "lint-fixer-bd-self",
            "state": "live",
            "status": "working",
            "labels": {"team.run": run_self["id"], "team.temp": "1"},
        }
    )
    monkeypatch.setenv("HC_TERMINAL_ID", "t-self")
    monkeypatch.setenv("TEAM_RUN_ID", run_self["id"])

    res_self = complete_bead(
        bead_id="bd-self",
        hub_client=hub,
        bd_client=bd,
        outcome="done",
        run_id=run_self["id"],
        hc_runner=hc,
    )
    assert res_self["teardown"]["worktree_removed"] is True
    assert res_self["teardown"]["terminal_killed"] is False
    assert "t-self" not in hc.killed

    # 3. Terminal reused by a different team.run label -> MUST NOT kill
    monkeypatch.setenv("HC_TERMINAL_ID", "t0")
    monkeypatch.setenv("TEAM_RUN_ID", "lead-run-0")
    bd.issues["bd-reuse"] = {"id": "bd-reuse", "title": "Reuse", "status": "open", "labels": [], "comments": []}
    wt_reuse = create_worktree(str(repo), str(wt_root), "bd-reuse", "runreuse333")
    run_reuse = hub.create_run_intent(
        "bd-reuse",
        "lint-fixer",
        "local",
        repo=str(repo),
        worktree=wt_reuse["worktree"],
        branch=wt_reuse["branch"],
        base_commit=base_commit,
        base_branch="main",
        terminal="t-reuse",
        lead_addr="t0",
        is_temp=True,
    )
    hub.update_run(run_reuse["id"], status="running")
    hc.terminals.append(
        {
            "address": "t-reuse",
            "name": "other-worker",
            "state": "live",
            "status": "working",
            "labels": {"team.run": "completely-different-run", "team.temp": "1"},
        }
    )

    res_reuse = complete_bead(
        bead_id="bd-reuse",
        hub_client=hub,
        bd_client=bd,
        outcome="done",
        run_id=run_reuse["id"],
        hc_runner=hc,
    )
    assert res_reuse["teardown"]["worktree_removed"] is True
    assert res_reuse["teardown"]["terminal_killed"] is False
    assert "t-reuse" not in hc.killed

    # 4. Read-only temp worker (no worktree) closed externally with outcome=done -> kills live temp terminal
    bd.issues["bd-ro"] = {"id": "bd-ro", "title": "ReadOnly", "status": "open", "labels": [], "comments": []}
    run_ro = hub.create_run_intent(
        "bd-ro",
        "verifier",
        "local",
        repo=str(repo),
        worktree="",
        branch="",
        terminal="t-ro",
        lead_addr="t0",
        is_temp=True,
    )
    hub.update_run(run_ro["id"], status="running")
    hc.terminals.append(
        {
            "address": "t-ro",
            "name": "verifier-bd-ro",
            "state": "live",
            "status": "done",
            "labels": {"team.run": run_ro["id"], "team.temp": "1"},
        }
    )

    res_ro = complete_bead(
        bead_id="bd-ro",
        hub_client=hub,
        bd_client=bd,
        outcome="done",
        run_id=run_ro["id"],
        verify_cmd="true",
        verify_exit_code=0,
        hc_runner=hc,
    )
    assert res_ro["teardown"]["terminal_killed"] is True
    assert "t-ro" in hc.killed

