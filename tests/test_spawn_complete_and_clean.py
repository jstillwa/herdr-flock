"""Integration tests for `team send`, `ask`/`answer`, `complete`, and `clean` flows."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from tests._spawn_fixtures import (
    AGENTS_DIR,
)


def test_complete_retains_dirty_worktree_and_clean_requires_yes(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]

    rc_spawn = cli.main(
        ["spawn", "coder", "bd-1", "--on", "local", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_spawn == 0
    spawn_out = json.loads(capsys.readouterr().out)
    run_id = spawn_out["run"]["id"]
    wt_path = Path(spawn_out["run"]["worktree"])

    # Create dirty change inside the worktree
    (wt_path / "dirty.txt").write_text("uncommitted work\n", encoding="utf-8")

    # Complete -> updates bd + hub, retains dirty worktree
    rc_comp = cli.main(
        ["complete", "bd-1", "--outcome", "review", "--note", "Ready for review", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_comp == 0
    comp_out = json.loads(capsys.readouterr().out)
    assert comp_out["run"]["status"] == "completed"
    assert comp_out["run"]["outcome"] == "review"
    assert comp_out["run"]["worktree_kept"] is True
    assert "stage:review" in bd.issues["bd-1"]["labels"]
    assert wt_path.exists()

    # Worker terminal exits before operator runs `team clean`; clean without --yes still refuses dirty worktree
    hc.terminals[0]["state"] = "finished"
    rc_clean_refuse = cli.main(
        ["clean", run_id, "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_clean_refuse == 1
    refuse_out = json.loads(capsys.readouterr().out)
    assert refuse_out["error"] == "unmerged_work"
    assert refuse_out["dirty"] is True
    assert wt_path.exists()

    # Clean with --yes removes worktree & branch and sets worktree_kept = False (0 in DB)
    rc_clean_ok = cli.main(
        ["clean", run_id, "--yes", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_clean_ok == 0
    clean_out = json.loads(capsys.readouterr().out)
    assert clean_out["run"]["worktree_kept"] is False
    assert clean_out["removal"]["worktree_removed"] is True
    assert clean_out["removal"]["branch_deleted"] is True
    assert not wt_path.exists()


def test_complete_bead_does_not_overwrite_exited_unreported_run_when_run_id_omitted(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]

    run = hub.create_run_intent("bd-1", "coder", "local", terminal="local/t1")
    hub.update_run(run["id"], status="exited_unreported", exit_code=137)

    rc = cli.main(
        [
            "complete",
            "bd-1",
            "--outcome",
            "done",
            "--note",
            "Resolved manually",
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
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["run"] is None
    assert bd.issues["bd-1"]["status"] == "closed"

    persisted = hub.get_run(run["id"])
    assert persisted["status"] == "exited_unreported"
    assert persisted["outcome"] is None
    assert persisted["exit_code"] == 137


def test_complete_bead_and_beads_cli_notify_lead_automatically(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]

    # Seed Lead run
    lead_run = hub.create_run_intent(
        "",
        "michael",
        "local",
        project="cloaks-in-the-dark",
        terminal="local/t0",
        is_temp=False,
    )
    hub.update_run(lead_run["id"], status="running")

    # 1. complete_bead notifies Lead immediately when Lead is idle
    w1 = hub.create_run_intent(
        "bd-1",
        "coder",
        "local",
        project="cloaks-in-the-dark",
        branch="bead/bd-1--abc",
        terminal="local/t1",
        lead_addr="local/t0",
    )
    hub.update_run(w1["id"], status="running")
    hc.ls_terminals = [{"address": "t0", "state": "live", "status": "idle"}]

    rc_comp1 = cli.main(
        ["complete", "bd-1", "--outcome", "review", "--note", "Tests green", "--run", w1["id"], "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_comp1 == 0
    capsys.readouterr()

    msgs_1 = hub.list_messages(bead_id="bd-1")
    assert len(msgs_1) == 1
    assert msgs_1[0]["to_addr"] == "core:local-core-1/t0"
    assert msgs_1[0]["to_agent"] == "michael"
    assert msgs_1[0]["kind"] == "report"
    assert msgs_1[0]["status"] == "delivered"
    assert "coder completed bead bd-1 (outcome: review, branch: bead/bd-1--abc). Tests green" in msgs_1[0]["body"]
    assert msgs_1[0]["body"].startswith("[kind=report: terminal, do not reply with ack]")

    # 2. complete_bead queues notification when Lead is busy, and never fails if Lead exited!
    w2 = hub.create_run_intent(
        "bd-2",
        "reviewer",
        "local",
        project="cloaks-in-the-dark",
        terminal="local/t2",
        lead_addr="local/t0",
    )
    hub.update_run(w2["id"], status="running")

    def busy_lead(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if "--if" in argv:
            return subprocess.CompletedProcess(
                argv,
                1,
                stdout=json.dumps({"error": {"kind": "status_mismatch", "message": "working"}}),
                stderr="",
            )
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")

    hc.send_handler = busy_lead
    rc_comp2 = cli.main(
        [
            "complete",
            "bd-2",
            "--outcome",
            "done",
            "--run",
            w2["id"],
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
    assert rc_comp2 == 0
    capsys.readouterr()
    msgs_2 = hub.list_messages(bead_id="bd-2")
    assert len(msgs_2) == 1
    assert msgs_2[0]["status"] == "queued"
    assert "reviewer completed bead bd-2 (outcome: done)." in msgs_2[0]["body"]

    # Missing/exited Lead terminal does NOT fail complete_bead
    bd.issues["bd-3"] = {"id": "bd-3", "title": "Third", "status": "open", "labels": [], "comments": []}
    w3 = hub.create_run_intent("bd-3", "coder", "local", terminal="local/t3", lead_addr="local/t999")
    hub.update_run(w3["id"], status="running")
    hc.send_handler = lambda argv: subprocess.CompletedProcess(
        argv,
        1,
        stdout=json.dumps({"error": {"kind": "not_found", "message": "terminal not found"}}),
        stderr="",
    )
    rc_comp3 = cli.main(
        [
            "complete",
            "bd-3",
            "--outcome",
            "done",
            "--run",
            w3["id"],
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
    assert rc_comp3 == 0
    capsys.readouterr()
    assert bd.issues["bd-3"]["status"] == "closed"

    # 3. `team beads update --status` and `team beads close` notify TEAM_LEAD_ADDR
    hc.send_handler = None
    bd.issues["bd-4"] = {"id": "bd-4", "title": "Fourth", "status": "open", "labels": [], "comments": []}
    monkeypatch.setenv("HC_TERMINAL_ID", "local/t4")
    monkeypatch.setenv("TEAM_AGENT_NAME", "greta")
    monkeypatch.setenv("TEAM_LEAD_ADDR", "local/t0")
    monkeypatch.setenv("TEAM_PROJECT", "cloaks-in-the-dark")

    rc_upd = cli.main(
        ["beads", "update", "bd-4", "--status", "blocked", "--add-label", "urgent", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_upd == 0
    capsys.readouterr()

    rc_close = cli.main(
        ["beads", "close", "bd-4", "--reason", "Verified pass", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_close == 0
    capsys.readouterr()

    msgs_4 = hub.list_messages(bead_id="bd-4")
    assert len(msgs_4) == 2
    bodies_4 = [m["body"] for m in msgs_4]
    assert any("greta updated bead bd-4 (status=blocked, labels=+urgent)." in b for b in bodies_4)
    assert any("greta closed bead bd-4. Verified pass" in b for b in bodies_4)
    assert all(m["to_addr"] == "core:local-core-1/t0" and m["kind"] == "report" for m in msgs_4)

    # 4. Caller IS the lead (HC_TERMINAL_ID == TEAM_LEAD_ADDR) -> skips self-notification
    bd.issues["bd-5"] = {"id": "bd-5", "title": "Fifth", "status": "open", "labels": [], "comments": []}
    monkeypatch.setenv("HC_TERMINAL_ID", "local/t0")
    monkeypatch.setenv("TEAM_LEAD_ADDR", "local/t0")
    assert (
        cli.main(
            ["beads", "close", "bd-5", "--reason", "Self close", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        == 0
    )
    capsys.readouterr()
    assert hub.list_messages(bead_id="bd-5") == []


def test_clean_refuses_live_terminal_and_unmerged_commits_without_yes(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]

    rc_spawn = cli.main(
        ["spawn", "coder", "bd-1", "--on", "local", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_spawn == 0
    spawn_out = json.loads(capsys.readouterr().out)
    run_id = spawn_out["run"]["id"]
    wt_path = Path(spawn_out["run"]["worktree"])

    # Commit a change inside the worktree (clean working tree, but unmerged commit)
    (wt_path / "feature.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "feature.py"], cwd=wt_path, check=True)
    subprocess.run(["git", "commit", "-m", "feature commit"], cwd=wt_path, check=True, capture_output=True)

    # Refuse when terminal is still live
    hc.ls_terminals = [
        {"address": "t1", "state": "live", "labels": {"team.run": run_id}},
    ]
    rc_live = cli.main(
        ["clean", run_id, "--yes", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_live == 1
    live_out = json.loads(capsys.readouterr().out)
    assert live_out["error"] == "terminal_still_live"
    ls_calls = [c for c in hc.calls if len(c) > 1 and c[1] == "ls"]
    assert ls_calls
    assert "--all" in ls_calls[-1]

    # Terminal no longer live, but unmerged commit without --yes -> refused
    hc.ls_terminals = []
    rc_unmerged = cli.main(
        ["clean", run_id, "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_unmerged == 1
    unmerged_out = json.loads(capsys.readouterr().out)
    assert unmerged_out["error"] == "unmerged_work"
    assert unmerged_out["dirty"] is False
    assert unmerged_out["commit_count"] == 1

    # With --yes -> removed cleanly
    rc_yes = cli.main(
        ["clean", run_id, "--yes", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_yes == 0
    yes_out = json.loads(capsys.readouterr().out)
    assert yes_out["run"]["worktree_kept"] is False
    assert not wt_path.exists()


def test_clean_remote_failure_does_not_mark_worktree_kept_false(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    hc = env_setup["hc"]
    hc.machines = [{"id": "remote-box-core", "name": "remote-box", "state": "connected"}]

    run = hub.create_run_intent(
        "bd-1",
        "coder",
        "core:remote-box-core",
        repo="/srv/repo",
        worktree="/srv/wt/bd-1",
        branch="bead/bd-1",
        base_commit="abc123",
    )
    hub.update_run(run["id"], status="completed", outcome="done")

    # Case 1: inspect_diff fails because remote host is unreachable
    def unreachable_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            argv,
            1,
            stdout="",
            stderr="ssh: connect to host remote-box port 22: Connection timed out",
        )

    rc_inspect_err = cli.main(
        ["clean", run["id"], "--json"],
        cfg=cfg,
        hub_client=hub,
        hc_runner=hc,
        cmd_runner=unreachable_runner,
    )
    assert rc_inspect_err == 1
    err1 = json.loads(capsys.readouterr().out)
    assert err1["error"] == "worktree_inspect_failed"
    assert hub.get_run(run["id"])["worktree_kept"] is True

    # Case 2: inspect_diff succeeds (or --yes with missing path), but remove_worktree fails remotely
    def remove_fail_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        if "remove" in argv or "branch" in argv or "prune" in argv:
            return subprocess.CompletedProcess(
                argv,
                1,
                stdout="",
                stderr="transport disconnected during remote exec",
            )
        if "rev-list" in argv:
            return subprocess.CompletedProcess(argv, 0, stdout="0\n", stderr="")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    rc_remove_err = cli.main(
        ["clean", run["id"], "--yes", "--json"],
        cfg=cfg,
        hub_client=hub,
        hc_runner=hc,
        cmd_runner=remove_fail_runner,
    )
    assert rc_remove_err == 1
    err2 = json.loads(capsys.readouterr().out)
    assert err2["error"] == "worktree_remove_failed"
    assert hub.get_run(run["id"])["worktree_kept"] is True


def test_clean_local_already_deleted_worktree_prunes_and_marks_not_kept(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    repo_dir = env_setup["repo_dir"]

    rc_spawn = cli.main(
        ["spawn", "coder", "bd-1", "--on", "local", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_spawn == 0
    spawn_out = json.loads(capsys.readouterr().out)
    run_id = spawn_out["run"]["id"]
    wt_path = Path(spawn_out["run"]["worktree"])
    branch_name = spawn_out["run"]["branch"]

    # Simulate already-deleted worktree directory on local disk and exited worker terminal
    hc.terminals[0]["state"] = "finished"
    shutil.rmtree(wt_path)
    assert not wt_path.exists()

    rc_clean = cli.main(
        ["clean", run_id, "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_clean == 0
    clean_out = json.loads(capsys.readouterr().out)
    assert clean_out["diff"] is None
    assert clean_out["removal"]["worktree_removed"] is True
    assert clean_out["removal"]["branch_deleted"] is True
    assert clean_out["removal"]["errors"] == []
    assert clean_out["run"]["worktree_kept"] is False
    assert hub.get_run(run_id)["worktree_kept"] is False

    wt_list = subprocess.run(
        ["git", "worktree", "list"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert str(wt_path) not in wt_list
    branches = subprocess.run(
        ["git", "branch", "--list", branch_name],
        cwd=repo_dir,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert branches == ""


def test_clean_remote_missing_worktree_prunes_and_marks_not_kept(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    hc = env_setup["hc"]

    hc.machines = [{"id": "remote-box-core", "name": "remote-box", "state": "connected"}]
    run_missing = hub.create_run_intent(
        "bd-1",
        "coder",
        "core:remote-box-core",
        repo="/srv/repo",
        worktree="/srv/wt/bd-1",
        branch="bead/bd-1",
        base_commit="abc123",
    )
    hub.update_run(run_missing["id"], status="completed", outcome="done")

    seen_cmds: list[list[str]] = []

    def missing_dir_remote_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        seen_cmds.append(list(argv))
        if "status" in argv:
            return subprocess.CompletedProcess(
                argv,
                1,
                stdout="",
                stderr="chdir /srv/wt/bd-1: No such file or directory",
            )
        if "remove" in argv:
            return subprocess.CompletedProcess(
                argv,
                128,
                stdout="",
                stderr="fatal: '/srv/wt/bd-1' is not a working tree",
            )
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    rc_ok = cli.main(
        ["clean", run_missing["id"], "--json"],
        cfg=cfg,
        hub_client=hub,
        hc_runner=hc,
        cmd_runner=missing_dir_remote_runner,
    )
    assert rc_ok == 0
    ok_out = json.loads(capsys.readouterr().out)
    assert ok_out["diff"] is None
    assert ok_out["removal"]["worktree_removed"] is True
    assert ok_out["removal"]["branch_deleted"] is True
    assert ok_out["removal"]["errors"] == []
    assert ok_out["run"]["worktree_kept"] is False
    assert hub.get_run(run_missing["id"])["worktree_kept"] is False
    assert any("prune" in cmd for cmd in seen_cmds)

    # Unreachable host on another remote run still fails loudly and preserves worktree_kept=True
    run_unreachable = hub.create_run_intent(
        "bd-2",
        "coder",
        "core:remote-box-core",
        repo="/srv/repo",
        worktree="/srv/wt/bd-2",
        branch="bead/bd-2",
        base_commit="abc123",
    )
    hub.update_run(run_unreachable["id"], status="completed", outcome="done")

    def unreachable_runner(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            argv,
            1,
            stdout="",
            stderr="ssh: connect to host remote-box port 22: Connection timed out",
        )

    rc_fail = cli.main(
        ["clean", run_unreachable["id"], "--json"],
        cfg=cfg,
        hub_client=hub,
        hc_runner=hc,
        cmd_runner=unreachable_runner,
    )
    assert rc_fail == 1
    err_fail = json.loads(capsys.readouterr().out)
    assert err_fail["error"] == "worktree_inspect_failed"
    assert hub.get_run(run_unreachable["id"])["worktree_kept"] is True


def test_complete_bead_persistent_teammate_without_team_run_id_and_cross_project(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    hc.machines = [{"id": "dev-box-core", "name": "dev-box", "state": "connected"}]

    lead_herdr = hub.create_run_intent(
        "",
        "planner-herdr",
        "local",
        project="herdr-app",
        repo="/srv/herdr-app",
        terminal="local/t1g",
        is_temp=False,
    )
    hub.update_run(lead_herdr["id"], status="running")

    lead_other = hub.create_run_intent(
        "",
        "planner-other",
        "core:dev-box-core",
        project="other-proj",
        repo="/srv/other-proj",
        terminal="core:dev-box-core/t1ns",
        is_temp=False,
    )
    hub.update_run(lead_other["id"], status="running")

    w_pers = hub.create_run_intent(
        "",
        "ux-reviewer",
        "local",
        project="herdr-app",
        repo="/srv/herdr-app",
        terminal="local/t2g",
        lead_addr="local/t1g",
        is_temp=False,
    )
    hub.update_run(w_pers["id"], status="running")

    hc.ls_terminals = [
        {"address": "t1g", "name": "planner-herdr", "state": "live", "status": "idle", "cwd": "/srv/herdr-app"},
        {
            "address": "t2g",
            "name": "ux-reviewer",
            "state": "live",
            "status": "working",
            "cwd": "/srv/herdr-app",
            "labels": {"team.agent": "ux-reviewer", "team.parent": "t1g", "team.project": "herdr-app"},
        },
        {
            "address": "t3g",
            "name": "ux-label-only",
            "state": "live",
            "status": "working",
            "cwd": "/srv/unrelated",
            "labels": {"team.agent": "ux-reviewer", "team.parent": "t1g", "team.project": "herdr-app"},
        },
        {
            "address": "dev-box/t1ns",
            "name": "planner-other",
            "state": "live",
            "status": "idle",
            "cwd": "/srv/other-proj",
        },
    ]

    bd.issues["bd-pers"] = {
        "id": "bd-pers",
        "title": "Persistent bead",
        "status": "in_progress",
        "labels": ["project:herdr-app"],
        "comments": [],
    }
    bd.issues["bd-lbl"] = {
        "id": "bd-lbl",
        "title": "Label bead",
        "status": "in_progress",
        "labels": ["project:herdr-app"],
        "comments": [],
    }
    bd.issues["bd-other"] = {
        "id": "bd-other",
        "title": "Other project bead",
        "status": "in_progress",
        "labels": ["project:other-proj"],
        "comments": [],
    }

    for var in ("TEAM_RUN_ID", "TEAM_LEAD_ADDR", "TEAM_PROJECT", "TEAM_AGENT_NAME"):
        monkeypatch.delenv(var, raising=False)

    # 1. Persistent teammate with unbound run (bead_id="") and unset TEAM_RUN_ID notifies t1g
    monkeypatch.setenv("HC_TERMINAL_ID", "local/t2g")
    rc1 = cli.main(
        ["complete", "bd-pers", "--outcome", "review", "--note", "Persistent done", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc1 == 0
    capsys.readouterr()
    m1 = hub.list_messages(bead_id="bd-pers")
    assert len(m1) == 1
    assert m1[0]["to_addr"] == "core:local-core-1/t1g"
    assert m1[0]["project"] == "herdr-app"

    # 2. Label-only teammate (no active run) resolves team.parent -> t1g
    monkeypatch.setenv("HC_TERMINAL_ID", "t3g")
    rc2 = cli.main(
        ["complete", "bd-lbl", "--outcome", "review", "--note", "Label done", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc2 == 0
    capsys.readouterr()
    m2 = hub.list_messages(bead_id="bd-lbl")
    assert len(m2) == 1
    assert m2[0]["to_addr"] == "core:local-core-1/t1g"

    # 3. Cross-project complete_bead from t3g (herdr-app) on other-proj bead skips notification
    rc3 = cli.main(
        ["complete", "bd-other", "--outcome", "review", "--note", "Cross proj", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc3 == 0
    capsys.readouterr()
    assert hub.list_messages(bead_id="bd-other") == []
