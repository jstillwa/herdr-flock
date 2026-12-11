"""Integration tests for spawn, rollback, preflight, trust, harness argv, and reconciler adoption."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest

from herdr_team import cli
from herdr_team.hub_server import create_app
from tests._asgi import SyncASGITransport
from tests._hc_fixtures import RealisticHcRunner
from tests._spawn_fixtures import (
    AGENTS_DIR,
    HUB_TOKEN,
    TEAMS_DIR,
    ScriptedHcRunner,
)


def test_hc_run_failure_triggers_full_rollback_and_frees_slot(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    repo_dir = env_setup["repo_dir"]

    hc.run_rc = 1
    hc.run_error = "simulated hc run failure"
    rc = cli.main(
        ["spawn", "coder", "bd-1", "--on", "local", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc == 1
    err = json.loads(capsys.readouterr().out)
    assert err["rolled_back"] is True
    aborted_run_id = err["run_id"]

    # Run marked aborted in team-hub
    run_row = hub.get_run(aborted_run_id)
    assert run_row["status"] == "aborted"
    assert run_row["outcome"] == "aborted"

    # Bead released & agent label removed
    assert bd.release_calls == ["bd-1"]
    assert bd.issues["bd-1"]["status"] == "open"
    assert bd.issues["bd-1"]["assignee"] is None
    assert "agent:coder" not in bd.issues["bd-1"]["labels"]

    # Worktree directory and branch removed
    expected_wt = env_setup["wt_root"] / "repo" / f"bd-1--{aborted_run_id[:6]}"
    assert not expected_wt.exists()
    branches = subprocess.run(
        ["git", "branch", "--list", f"bead/bd-1--{aborted_run_id[:6]}"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert branches == ""

    # Slot freed: retry on same bead now succeeds
    hc.run_rc = 0
    rc_retry = cli.main(
        ["spawn", "coder", "bd-1", "--on", "local", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_retry == 0
    retry_out = json.loads(capsys.readouterr().out)
    assert retry_out["run"]["status"] == "running"
    assert retry_out["run"]["id"] != aborted_run_id


def test_claim_issue_failure_rolls_back_worktree_branch_and_run(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    repo_dir = env_setup["repo_dir"]

    bd.fail_on_claim = True
    rc = cli.main(
        ["spawn", "coder", "bd-1", "--on", "local", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc == 1
    err = json.loads(capsys.readouterr().out)
    assert err["rolled_back"] is True
    aborted_run_id = err["run_id"]

    # hc run was never reached
    assert not any(len(c) > 1 and c[1] == "run" for c in hc.calls)
    assert bd.release_calls == []
    assert hub.get_run(aborted_run_id)["status"] == "aborted"

    expected_wt = env_setup["wt_root"] / "repo" / f"bd-1--{aborted_run_id[:6]}"
    assert not expected_wt.exists()
    branches = subprocess.run(
        ["git", "branch", "--list", f"bead/bd-1--{aborted_run_id[:6]}"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert branches == ""


def test_spawn_bead_in_untracked_git_repo_and_no_worktree_runs_directly_and_rolls_back(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]

    # Create an empty-commit git repo (all files untracked, just like cloaks-in-the-dark)
    untracked_repo = env_setup["tmp_path"] / "cloaks-untracked"
    untracked_repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=untracked_repo, check=True, capture_output=True)
    (untracked_repo / "DESIGN.md").write_text("# Cloaks\n", encoding="utf-8")

    # 1. Spawning with a bead on untracked repo runs directly in repo_path without creating a worktree
    rc = cli.main(
        [
            "spawn",
            "coder",
            "bd-1",
            "--on",
            "local",
            "--repo",
            str(untracked_repo),
            "--project",
            "cloaks-in-the-dark",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    run = out["run"]
    assert out["worktree"] is None
    assert run["worktree"] == ""
    assert run["branch"] == ""
    assert run["worktree_kept"] is False
    assert run["status"] == "running"
    assert bd.issues["bd-1"]["status"] == "in_progress"
    assert bd.issues["bd-1"]["assignee"] == "coder"

    hc_run_call = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    assert str(untracked_repo) in hc_run_call
    assert "team.bead=bd-1" in hc_run_call
    assert f"team.run={run['id']}" in hc_run_call
    assert "team.project=cloaks-in-the-dark" in hc_run_call

    claude_json = json.loads((env_setup["tmp_path"] / ".claude.json").read_text(encoding="utf-8"))
    assert claude_json["projects"][str(untracked_repo)]["hasTrustDialogAccepted"] is True

    # 2. Failure on untracked repo still rolls back bead claim + label + run intent
    hc.run_rc = 1
    rc_fail = cli.main(
        [
            "spawn",
            "coder",
            "bd-2",
            "--on",
            "local",
            "--repo",
            str(untracked_repo),
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_fail == 1
    fail_out = json.loads(capsys.readouterr().out)
    assert fail_out["rolled_back"] is True
    assert bd.issues["bd-2"]["status"] == "open"
    assert bd.issues["bd-2"]["assignee"] is None
    assert "agent:coder" not in bd.issues["bd-2"]["labels"]
    assert hub.get_run(fail_out["run_id"])["status"] == "aborted"

    # 3. Explicit --no-worktree on a tracked git repo skips worktree creation for both spawn and teams launch
    hc.run_rc = 0
    tracked_repo = env_setup["repo_dir"]
    bd.issues["bd-3"] = {
        "id": "bd-3",
        "title": "Direct tracked task",
        "description": "",
        "status": "open",
        "assignee": None,
        "labels": [],
        "comments": [],
        "parent_id": None,
    }
    rc_nowt = cli.main(
        [
            "spawn",
            "coder",
            "bd-3",
            "--on",
            "local",
            "--repo",
            str(tracked_repo),
            "--no-worktree",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_nowt == 0
    nowt_out = json.loads(capsys.readouterr().out)
    assert nowt_out["worktree"] is None
    assert nowt_out["run"]["worktree"] == ""
    assert nowt_out["run"]["worktree_kept"] is False

    bd.issues["bd-4"] = {
        "id": "bd-4",
        "title": "Team no-worktree task",
        "description": "",
        "status": "open",
        "assignee": None,
        "labels": [],
        "comments": [],
        "parent_id": None,
    }
    rc_team_nowt = cli.main(
        [
            "teams",
            "launch",
            "coding",
            "bd-4",
            "--on",
            "local",
            "--repo",
            str(tracked_repo),
            "--mode",
            "lead",
            "--no-worktree",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
        team_dirs=[TEAMS_DIR],
    )
    assert rc_team_nowt == 0
    team_nowt_out = json.loads(capsys.readouterr().out)
    assert team_nowt_out["runs"][0]["worktree"] is None
    assert team_nowt_out["runs"][0]["run"]["worktree"] == ""
    assert team_nowt_out["runs"][0]["run"]["worktree_kept"] is False


def test_spawn_persists_worktree_before_trust_claim_and_launch(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from herdr_team.commands import spawn as spawn_mod

    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    base_commit = env_setup["base_commit"]

    observed_during_trust: list[dict[str, Any]] = []
    observed_during_claim: list[dict[str, Any]] = []
    orig_trust = spawn_mod._ensure_harness_trust
    orig_claim = bd.claim_issue

    def spy_trust(ctx: Any, worktree_path: str | None) -> None:
        runs = hub.list_runs(bead_id="bd-1")
        assert len(runs) == 1
        observed_during_trust.append(dict(runs[0]))
        orig_trust(ctx, worktree_path)

    def spy_claim(bead_id: str, assignee: str | None = None) -> dict[str, Any]:
        runs = hub.list_runs(bead_id=bead_id)
        assert len(runs) == 1
        observed_during_claim.append(dict(runs[0]))
        return orig_claim(bead_id, assignee=assignee)

    monkeypatch.setattr(spawn_mod, "_ensure_harness_trust", spy_trust)
    monkeypatch.setattr(bd, "claim_issue", spy_claim)

    rc = cli.main(
        ["spawn", "coder", "bd-1", "--on", "local", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    run_id = out["run"]["id"]
    expected_wt = str(env_setup["wt_root"] / "repo" / f"bd-1--{run_id[:6]}")
    expected_br = f"bead/bd-1--{run_id[:6]}"

    for snap_run in (observed_during_trust[0], observed_during_claim[0]):
        assert snap_run["status"] == "starting"
        assert snap_run["worktree"] == expected_wt
        assert snap_run["branch"] == expected_br
        assert snap_run["base_commit"] == base_commit
        assert snap_run["base_branch"] == "main"


def test_spawn_failure_at_each_step_and_honest_rollback_report(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from herdr_team.commands import spawn as spawn_mod
    from herdr_team.hub_client import HubError
    from herdr_team.worktrees import WorktreeError

    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    repo_dir = env_setup["repo_dir"]

    # 1. Failure during ensure_harness_trust -> worktree + branch persisted then cleaned, rolled_back=True
    def fail_trust(*_: Any, **__: Any) -> None:
        raise WorktreeError("trust write failed")

    with monkeypatch.context() as m:
        m.setattr(spawn_mod, "_ensure_harness_trust", fail_trust)
        rc = cli.main(
            ["spawn", "coder", "bd-1", "--on", "local", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
        )
    assert rc == 1
    err = json.loads(capsys.readouterr().out)
    assert err["rolled_back"] is True
    assert err["rollback_steps"]["remove_label"]["status"] == "skipped"
    assert err["rollback_steps"]["release_claim"]["status"] == "skipped"
    assert err["rollback_steps"]["remove_worktree"]["ok"] is True
    assert err["rollback_steps"]["abort_run"]["ok"] is True
    aborted = hub.get_run(err["run_id"])
    assert aborted["status"] == "aborted"
    assert aborted["worktree"] == str(env_setup["wt_root"] / "repo" / f"bd-1--{err['run_id'][:6]}")
    assert aborted["worktree_kept"] is False
    assert aborted["worktree_dir_kept"] is False
    assert aborted["branch_kept"] is False

    # 2. Partial git worktree add failure (leaves branch on repo, no worktree dir) -> ledger had branch, rollback deletes it
    orig_create_wt = spawn_mod.create_worktree

    def partial_fail_create_wt(
        repo: str,
        wt_root: str,
        bead_id: str,
        run_id: str,
        machine: str | None = None,
        *,
        runner: Any = None,
        on_planned: Any = None,
    ) -> dict[str, str]:
        planned = {
            "worktree": str(Path(wt_root) / Path(repo).name / f"{bead_id}--{run_id[:6]}"),
            "branch": f"bead/{bead_id}--{run_id[:6]}",
            "base_commit": env_setup["base_commit"],
            "base_branch": "main",
        }
        if on_planned is not None:
            on_planned(dict(planned))
        subprocess.run(
            ["git", "branch", planned["branch"], planned["base_commit"]],
            cwd=repo,
            check=True,
            capture_output=True,
        )
        raise WorktreeError("simulated git worktree add failure after branch creation")

    with monkeypatch.context() as m:
        m.setattr(spawn_mod, "create_worktree", partial_fail_create_wt)
        rc_wt = cli.main(
            ["spawn", "coder", "bd-1", "--on", "local", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
        )
    assert rc_wt == 1
    err_wt = json.loads(capsys.readouterr().out)
    assert err_wt["rolled_back"] is True
    assert err_wt["rollback_steps"]["remove_worktree"]["ok"] is True
    assert err_wt["rollback_steps"]["remove_worktree"]["branch_deleted"] is True
    branches_left = subprocess.run(
        ["git", "branch", "--list", f"bead/bd-1--{err_wt['run_id'][:6]}"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert branches_left == ""

    # 3. add_label failure -> release_claim runs with expected_assignee, worktree removed, rolled_back=True
    with monkeypatch.context() as m:
        m.setattr(bd, "add_label", lambda *_, **__: (_ for _ in ()).throw(RuntimeError("bd label failed")))
        rc_lbl = cli.main(
            ["spawn", "coder", "bd-1", "--on", "local", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
        )
    assert rc_lbl == 1
    err_lbl = json.loads(capsys.readouterr().out)
    assert err_lbl["rolled_back"] is True
    assert err_lbl["rollback_steps"]["remove_label"]["status"] == "skipped"
    assert err_lbl["rollback_steps"]["release_claim"]["ok"] is True
    assert bd.issues["bd-1"]["status"] == "open"
    assert bd.issues["bd-1"]["assignee"] is None

    # 4. Rollback continues after remove_label failure and reports rolled_back=False honestly
    hc.run_rc = 1
    with monkeypatch.context() as m:
        m.setattr(bd, "remove_label", lambda *_, **__: (_ for _ in ()).throw(RuntimeError("remove_label boom")))
        rc_rmlbl = cli.main(
            ["spawn", "coder", "bd-1", "--on", "local", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
        )
    assert rc_rmlbl == 1
    err_rmlbl = json.loads(capsys.readouterr().out)
    assert err_rmlbl["rolled_back"] is False
    assert err_rmlbl["rollback_steps"]["remove_label"]["ok"] is False
    assert "remove_label boom" in err_rmlbl["rollback_steps"]["remove_label"]["error"]
    assert err_rmlbl["rollback_steps"]["release_claim"]["ok"] is True
    assert err_rmlbl["rollback_steps"]["remove_worktree"]["ok"] is True
    assert err_rmlbl["rollback_steps"]["abort_run"]["ok"] is True
    assert bd.issues["bd-1"]["status"] == "open"
    assert bd.issues["bd-1"]["assignee"] is None
    assert hub.get_run(err_rmlbl["run_id"])["status"] == "aborted"

    # 5. Owner changed before rollback -> release_claim fails owner check (never force-releases), continues cleanup
    bd.issues["bd-1"]["labels"] = []

    def hijack_owner_on_run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if len(argv) > 1 and argv[1] == "run":
            bd.issues["bd-1"]["assignee"] = "reviewer"
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="hc run failed")
        return ScriptedHcRunner.__call__(hc, argv)

    with monkeypatch.context() as m:
        m.setattr(spawn_mod, "create_worktree", orig_create_wt)
        rc_owner = cli.main(
            ["spawn", "coder", "bd-1", "--on", "local", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hijack_owner_on_run,
            agent_dirs=[AGENTS_DIR],
        )
    assert rc_owner == 1
    err_owner = json.loads(capsys.readouterr().out)
    assert err_owner["rolled_back"] is False
    assert err_owner["rollback_steps"]["release_claim"]["ok"] is False
    assert bd.issues["bd-1"]["assignee"] == "reviewer"
    assert bd.issues["bd-1"]["status"] == "in_progress"
    assert err_owner["rollback_steps"]["remove_worktree"]["ok"] is True
    assert err_owner["rollback_steps"]["abort_run"]["ok"] is True

    # 6. remove_worktree returns errors -> rolled_back=False, run keeps worktree_kept=True, abort_run still executes
    bd.issues["bd-1"] = {"id": "bd-1", "title": "T", "status": "open", "assignee": None, "labels": [], "comments": []}
    with monkeypatch.context() as m:
        m.setattr(
            spawn_mod,
            "remove_worktree",
            lambda *_, **__: {
                "worktree_removed": False,
                "branch_deleted": False,
                "branch_kept": True,
                "errors": ["injected worktree removal failure"],
            },
        )
        rc_wtfail = cli.main(
            ["spawn", "coder", "bd-1", "--on", "local", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
        )
    assert rc_wtfail == 1
    err_wtfail = json.loads(capsys.readouterr().out)
    assert err_wtfail["rolled_back"] is False
    assert err_wtfail["rollback_steps"]["remove_worktree"]["ok"] is False
    assert "injected worktree removal failure" in err_wtfail["rollback_steps"]["remove_worktree"]["error"]
    assert err_wtfail["rollback_steps"]["abort_run"]["ok"] is True
    wtfail_run = hub.get_run(err_wtfail["run_id"])
    assert wtfail_run["status"] == "aborted"
    assert wtfail_run["worktree_kept"] is True
    assert wtfail_run["worktree_dir_kept"] is True
    assert wtfail_run["branch_kept"] is True
    # Clean up the leftover worktree from step 6 before step 7
    subprocess.run(["git", "worktree", "remove", "--force", wtfail_run["worktree"]], cwd=repo_dir, check=True)
    subprocess.run(["git", "branch", "-D", wtfail_run["branch"]], cwd=repo_dir, check=True)

    # 7. abort_run failure during rollback -> rolled_back=False, earlier steps still ran
    orig_update_run = hub.update_run

    def fail_only_abort(run_id: str, **fields: Any) -> dict[str, Any]:
        if fields.get("status") == "aborted":
            raise HubError(503, "hub unreachable during abort")
        return orig_update_run(run_id, **fields)

    with monkeypatch.context() as m:
        m.setattr(hub, "update_run", fail_only_abort)
        rc_abort = cli.main(
            ["spawn", "coder", "bd-1", "--on", "local", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
        )
    assert rc_abort == 1
    err_abort = json.loads(capsys.readouterr().out)
    assert err_abort["rolled_back"] is False
    assert err_abort["rollback_steps"]["remove_label"]["ok"] is True
    assert err_abort["rollback_steps"]["release_claim"]["ok"] is True
    assert err_abort["rollback_steps"]["remove_worktree"]["ok"] is True
    assert err_abort["rollback_steps"]["abort_run"]["ok"] is False
    assert hub.get_run(err_abort["run_id"])["status"] == "starting"
    hub.update_run(err_abort["run_id"], status="aborted", outcome="aborted")

    # 8. Hub outage during on_planned (before git worktree add) -> no worktree created, rolled_back=False
    with monkeypatch.context() as m:
        m.setattr(hub, "update_run", lambda *_, **__: (_ for _ in ()).throw(HubError(503, "hub unavailable")))
        rc_plan = cli.main(
            ["spawn", "coder", "bd-1", "--on", "local", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
        )
    assert rc_plan == 1
    err_plan = json.loads(capsys.readouterr().out)
    assert err_plan["rolled_back"] is False
    assert err_plan["rollback_steps"]["remove_worktree"]["status"] == "skipped"
    assert err_plan["rollback_steps"]["abort_run"]["ok"] is False
    assert not (env_setup["wt_root"] / "repo" / f"bd-1--{err_plan['run_id'][:6]}").exists()
    hub.update_run(err_plan["run_id"], status="aborted", outcome="aborted")

    # 9. mkdir failure inside create_worktree (after on_planned) -> missing dir & nonexistent branch still rolls back cleanly
    def fail_mkdir_create_wt(
        repo: str,
        wt_root: str,
        bead_id: str,
        run_id: str,
        machine: str | None = None,
        *,
        runner: Any = None,
        on_planned: Any = None,
    ) -> dict[str, str]:
        planned = {
            "worktree": str(Path(wt_root) / Path(repo).name / f"{bead_id}--{run_id[:6]}"),
            "branch": f"bead/{bead_id}--{run_id[:6]}",
            "base_commit": env_setup["base_commit"],
            "base_branch": "main",
        }
        if on_planned is not None:
            on_planned(dict(planned))
        raise WorktreeError("mkdir: Permission denied")

    with monkeypatch.context() as m:
        m.setattr(spawn_mod, "create_worktree", fail_mkdir_create_wt)
        rc_mkdir = cli.main(
            ["spawn", "coder", "bd-1", "--on", "local", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
        )
    assert rc_mkdir == 1
    err_mkdir = json.loads(capsys.readouterr().out)
    assert err_mkdir["rolled_back"] is True
    assert err_mkdir["rollback_steps"]["remove_worktree"]["ok"] is True
    assert hub.get_run(err_mkdir["run_id"])["status"] == "aborted"
    assert hub.get_run(err_mkdir["run_id"])["worktree_kept"] is False


def test_spawn_preserves_live_terminal_on_finalize_or_ambiguous_launch_failure(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from herdr_team.hub_client import HubError

    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]

    # 1. hc_run succeeds, then hub.update_run fails in _finalize_spawn -> preserves live terminal & worktree
    orig_update_run = hub.update_run

    def fail_on_terminal_finalize(run_id: str, **fields: Any) -> dict[str, Any]:
        if "terminal" in fields:
            raise HubError(503, "hub down during finalize")
        return orig_update_run(run_id, **fields)

    with monkeypatch.context() as m:
        m.setattr(hub, "update_run", fail_on_terminal_finalize)
        rc1 = cli.main(
            ["spawn", "coder", "bd-1", "--on", "local", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
        )
    assert rc1 == 1
    err1 = json.loads(capsys.readouterr().out)
    assert err1["error"] == "spawn_finalize_failed"
    assert err1["live_terminal_preserved"] is True
    assert err1["terminal"] == "core:local-core-1/t1"
    run1 = hub.get_run(err1["run_id"])
    assert run1["status"] == "starting"
    assert run1["worktree"] != ""
    assert Path(run1["worktree"]).is_dir()
    assert bd.issues["bd-1"]["assignee"] == "coder"

    # 2. hc_run raises AFTER starting a live terminal labeled team.run=<run_id> (hc ls omits labels, hc get has them)
    def ambiguous_hc_runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        sub = argv[1] if len(argv) > 1 else ""
        if sub == "run":
            run_id_lbl = next(
                (a.split("=", 1)[1] for a in argv if a.startswith("team.run=")),
                "",
            )
            ambiguous_hc_runner.spawned_run_id = run_id_lbl  # type: ignore[attr-defined]
            return subprocess.CompletedProcess(
                argv,
                124,
                stdout="",
                stderr=json.dumps({"error": {"kind": "timeout", "message": "hc run timed out"}}),
            )
        if sub == "ls":
            # Real hc ls shape: omits labels
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout=json.dumps(
                    {"machines": [], "terminals": [{"address": "t2", "state": "live", "agent": "claude"}]}
                ),
                stderr="",
            )
        if sub == "get":
            run_id_lbl = getattr(ambiguous_hc_runner, "spawned_run_id", "")
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout=json.dumps(
                    {
                        "address": "t2",
                        "state": "live",
                        "agent": "claude",
                        "labels": {"team.run": run_id_lbl},
                    }
                ),
                stderr="",
            )
        return ScriptedHcRunner.__call__(hc, argv, **kwargs)

    rc2 = cli.main(
        ["spawn", "coder", "bd-2", "--on", "local", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=ambiguous_hc_runner,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc2 == 1
    err2 = json.loads(capsys.readouterr().out)
    assert err2["error"] == "spawn_ambiguous_launch"
    assert err2["live_terminal_preserved"] is True
    assert err2["rolled_back"] is False
    assert err2["terminal"] == "core:local-core-1/t2"
    run2 = hub.get_run(err2["run_id"])
    assert run2["status"] == "running"
    assert run2["terminal"] == "core:local-core-1/t2"
    assert Path(run2["worktree"]).is_dir()
    assert bd.issues["bd-2"]["assignee"] == "coder"


def test_reconciler_adopts_and_flags_starting_intents_with_live_terminals(
    tmp_path: Path,
) -> None:
    from datetime import UTC, datetime, timedelta

    from herdr_team.hub.reconciler import reconcile_once
    from herdr_team.identity import IdentityContext

    id_ctx = IdentityContext.from_discovery(
        {"core": {"id": "hub-core-1", "name": "hub"}},
        {"machines": []},
    )
    now_dt = datetime.now(UTC)
    started_old = now_dt - timedelta(seconds=120)

    hc_labels = RealisticHcRunner(
        terminals=[
            {"address": "t1", "state": "live", "agent": "claude"},
            {"address": "t9", "state": "live", "agent": "bash"},
        ],
        core_id="hub-core-1",
        core_name="hub",
    )

    def hc_runner_with_labels(args: list[str]) -> dict[str, Any]:
        active = app.state.store.list_active_runs()
        if active:
            hc_labels.terminals[0]["labels"] = {"team.run": active[0]["id"]}
        return hc_labels.hub_runner(args)

    app = create_app(
        db_path=tmp_path / "reconcile_starting.db",
        hub_token=HUB_TOKEN,
        hc_runner=hc_runner_with_labels,
        identity_context=id_ctx,
        strict_identity=True,
        start_scheduler=False,
    )
    store = app.state.store
    try:
        # 1. Starting intent with empty terminal + live labeled terminal -> adopted via reconcile_once
        _, r_adopt = store.create_run_intent(
            bead_id="bd-adopt",
            agent="coder",
            machine="core:hub-core-1",
            repo="/repo",
            worktree="/wts/bd-adopt",
            branch="bead/bd-adopt",
            base_commit="abc123",
            base_branch="main",
            terminal="",
        )
        store._conn.execute("UPDATE runs SET started_at = ? WHERE id = ?", (started_old.isoformat(), r_adopt["id"]))
        store._conn.commit()

        # 2. Starting intent with conflicting terminal address vs live labeled terminal -> flagged in errors
        _, r_conflict = store.create_run_intent(
            bead_id="bd-conflict",
            agent="coder",
            machine="core:hub-core-1",
            terminal="core:hub-core-1/t5",
        )

        # 3. Starting intent past timeout with only a shell / missing terminal -> exited_unreported
        _, r_dead = store.create_run_intent(
            bead_id="bd-dead",
            agent="coder",
            machine="core:hub-core-1",
            terminal="",
        )
        store._conn.execute("UPDATE runs SET started_at = ? WHERE id = ?", (started_old.isoformat(), r_dead["id"]))
        store._conn.commit()

        snap = {
            "identity_version": 1,
            "observer_machine": "core:hub-core-1",
            "local_machine": "core:hub-core-1",
            "captured_at": now_dt.isoformat(),
            "complete_machines": ["core:hub-core-1"],
            "machines": [],
            "terminals": [
                {
                    "address": "core:hub-core-1/t1",
                    "machine": "core:hub-core-1",
                    "state": "live",
                    "agent": "claude",
                    "labels": {"team.run": r_adopt["id"]},
                },
                {
                    "address": "core:hub-core-1/t6",
                    "machine": "core:hub-core-1",
                    "state": "live",
                    "agent": "claude",
                    "labels": {"team.run": r_conflict["id"]},
                },
                {
                    "address": "core:hub-core-1/t9",
                    "machine": "core:hub-core-1",
                    "state": "live",
                    "agent": "bash",
                    "labels": {"team.run": r_dead["id"]},
                },
            ],
        }
        rec = reconcile_once(
            store,
            snap,
            hub_machine="core:hub-core-1",
            identity_ctx=id_ctx,
            strict_identity=True,
            now_ts=now_dt,
        )
        assert [r["id"] for r in rec["adopted_runs"]] == [r_adopt["id"]]
        adopted_row = store.get_run(r_adopt["id"])
        assert adopted_row["status"] == "running"
        assert adopted_row["terminal"] == "core:hub-core-1/t1"
        assert adopted_row["worktree"] == "/wts/bd-adopt"
        assert adopted_row["branch"] == "bead/bd-adopt"

        assert any(r_conflict["id"] in err and "terminal mismatch" in err for err in rec["errors"])
        assert store.get_run(r_conflict["id"])["status"] == "starting"

        assert [r["id"] for r in rec["exited_unreported"]] == [r_dead["id"]]

        # 4. POST /reconcile with empty body enriches labels via hc ls --label + hc get and adopts starting intent
        _, r_api = store.create_run_intent(
            bead_id="bd-api-adopt",
            agent="coder",
            machine="core:hub-core-1",
            terminal="",
        )
        # Re-point hc_runner_with_labels to the new starting run id by retiring older active runs
        store.update_run(r_adopt["id"], {"status": "completed"})
        store.update_run(r_conflict["id"], {"status": "aborted"})
        with httpx.Client(
            base_url="http://testserver",
            transport=SyncASGITransport(app),
            headers={"Authorization": f"Bearer {HUB_TOKEN}"},
        ) as client:
            resp = client.post("/reconcile")
            assert resp.status_code == 200
            body = resp.json()
            assert [r["id"] for r in body["adopted_runs"]] == [r_api["id"]]
            assert store.get_run(r_api["id"])["terminal"] == "core:hub-core-1/t1"
            assert store.get_run(r_api["id"])["status"] == "running"
    finally:
        store.close()


def test_spawn_module_reexports_and_monkeypatch_targets_stable(
    env_setup: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from herdr_team.commands import spawn as spawn_mod

    for attr in (
        "spawn_worker",
        "register",
        "_load_agent_with_hub_fallback",
        "_ensure_harness_trust",
        "create_worktree",
        "remove_worktree",
        "inspect_branch_status",
        "_rollback_spawn",
        "_finalize_spawn",
        "_probe_launch_health",
        "_probe_live_run_terminal",
        "_log_spawn_dispatch",
    ):
        assert hasattr(spawn_mod, attr), f"Missing expected spawn attribute: {attr}"

    spawn_path = Path(spawn_mod.__file__ or "")
    assert len(spawn_path.read_text(encoding="utf-8").splitlines()) <= 800

    logged: list[dict[str, Any]] = []
    monkeypatch.setattr(spawn_mod, "_log_spawn_dispatch", lambda *_, **kw: logged.append(kw))
    res = spawn_mod.spawn_worker(
        agent="coder",
        bead_id="bd-1",
        cfg=env_setup["cfg"],
        hub_client=env_setup["hub"],
        bd_client=env_setup["bd"],
        on="local",
        hc_runner=env_setup["hc"],
        agent_dirs=[AGENTS_DIR],
        launch_probe_delay_sec=0.0,
    )
    assert res["run"]["status"] == "running"
    assert len(logged) == 1
    assert logged[0]["bead_id"] == "bd-1"
