"""Integration tests for spawn, rollback, preflight, trust, harness argv, and reconciler adoption."""

from __future__ import annotations

import json
import posixpath
import subprocess
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from tests._hc_fixtures import RealisticHcRunner
from tests._spawn_fixtures import (
    AGENTS_DIR,
    TEAMS_DIR,
    FailingBeadsClient,
)


def test_recursive_spawn_blocked_by_env_and_hc_label(
    env_setup: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]

    # Case 1: TEAM_IS_TEMP=1
    monkeypatch.setenv("TEAM_IS_TEMP", "1")
    rc = cli.main(
        ["spawn", "coder", "bd-1", "--on", "local", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc == 1
    assert hub.list_runs() == []
    assert hc.calls == []

    # Case 2: $HC_TERMINAL_ID carries team.temp=1 via hc get (TEAM_IS_TEMP unset)
    monkeypatch.delenv("TEAM_IS_TEMP")
    monkeypatch.setenv("HC_TERMINAL_ID", "local/t99")
    hc.terminals = [
        {"address": "t99", "state": "live", "labels": {"team.temp": "1"}},
    ]
    rc2 = cli.main(
        ["spawn", "coder", "bd-1", "--on", "local", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc2 == 1
    assert hub.list_runs() == []


def test_recursive_spawn_blocked_reads_labels_from_hc_get_when_hc_ls_omits_labels(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    repo_dir = env_setup["repo_dir"]

    hc = RealisticHcRunner(
        terminals=[
            {"address": "t99", "state": "live", "labels": {"team.temp": "1"}},
            {"address": "box/t77", "state": "live", "labels": {"team.temp": "1"}},
            {"address": "t10", "state": "live", "labels": {"team.lead": "1"}},
        ],
        machines=[{"id": "box-core-2", "name": "box", "state": "connected"}],
    )

    # 1. Local temp terminal blocked via `hc get t99 --json` even when `hc ls` omits labels
    monkeypatch.setenv("HC_TERMINAL_ID", "local/t99")
    rc_local = cli.main(
        ["spawn", "coder", "bd-1", "--on", "local", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_local == 1
    err_local = json.loads(capsys.readouterr().out)
    assert err_local["error"] == "recursive_spawn_blocked"
    assert err_local["terminal"] == "core:local-core-1/t99"
    assert ["hc", "get", "t99", "--json"] in hc.calls
    assert not any(len(c) > 1 and c[1] == "ls" for c in hc.calls)

    # 2. Remote temp terminal routes via observer alias (`box/t77`) and blocks `teams launch`
    hc.calls.clear()
    monkeypatch.setenv("HC_TERMINAL_ID", "core:box-core-2/t77")
    rc_remote = cli.main(
        ["teams", "launch", "coding", "--on", "local", "--repo", str(repo_dir), "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
        team_dirs=[TEAMS_DIR],
    )
    assert rc_remote == 1
    err_remote = json.loads(capsys.readouterr().out)
    assert err_remote["error"] == "recursive_spawn_blocked"
    assert err_remote["terminal"] == "core:box-core-2/t77"
    assert ["hc", "get", "box/t77", "--json"] in hc.calls
    assert not any(len(c) > 1 and c[1] == "ls" for c in hc.calls)

    # 3. Non-temp terminal (`team.lead=1` via `hc get`) is allowed to spawn
    hc.calls.clear()
    monkeypatch.setenv("HC_TERMINAL_ID", "t10")
    rc_lead = cli.main(
        ["spawn", "coder", "bd-1", "--on", "local", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_lead == 0
    out_lead = json.loads(capsys.readouterr().out)
    assert out_lead["terminal"] == "core:local-core-1/t1"
    assert ["hc", "get", "t10", "--json"] in hc.calls


def test_successful_spawn_and_launch_stalled_behavior(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    base_commit = env_setup["base_commit"]

    rc = cli.main(
        ["spawn", "coder", "bd-1", "--on", "local", "--lead", "local/t0", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    run = out["run"]
    run_id = run["id"]

    expected_wt = env_setup["wt_root"] / "repo" / f"bd-1--{run_id[:6]}"
    assert Path(run["worktree"]) == expected_wt
    assert expected_wt.is_dir()
    assert run["branch"] == f"bead/bd-1--{run_id[:6]}"
    assert run["base_commit"] == base_commit
    assert run["base_branch"] == "main"
    assert run["status"] == "running"
    assert run["terminal"] == "core:local-core-1/t1"
    assert run["lead_addr"] == "core:local-core-1/t0"

    # Bead claimed + labeled
    assert bd.issues["bd-1"]["status"] == "in_progress"
    assert bd.issues["bd-1"]["assignee"] == "coder"
    assert "agent:coder" in bd.issues["bd-1"]["labels"]

    # Direct harness launch (no .sh wrapper)
    hc_run_call = next(c for c in hc.calls if len(c) > 1 and c[1] == "run")
    sep = hc_run_call.index("--")
    harness_argv = hc_run_call[sep + 1 :]
    assert harness_argv[0] == "claude"
    assert f"team.run={run_id}" in hc_run_call
    assert "team.temp=1" in hc_run_call

    # Claude folder trust pre-seeded in temp HOME/.claude.json
    claude_json = json.loads((env_setup["tmp_path"] / ".claude.json").read_text(encoding="utf-8"))
    assert claude_json["projects"][str(expected_wt)]["hasTrustDialogAccepted"] is True

    # Launch stalled when first_message.sent == false
    hc.first_message_sent = False
    rc2 = cli.main(
        ["spawn", "coder", "bd-2", "--on", "local", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["run"]["status"] == "launch_stalled"
    assert "stage:needs-human" in bd.issues["bd-2"]["labels"]


def test_adhoc_spawn_without_bead_or_task_skips_bd_and_worktree(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    hc = env_setup["hc"]
    repo_dir = env_setup["repo_dir"]
    wt_root = env_setup["wt_root"]
    no_bd = FailingBeadsClient()

    # Even if hc run omits/falsifies first_message.sent, standby launch stays status="running"
    hc.first_message_sent = False

    rc = cli.main(
        ["spawn", "coder", "--on", "local", "--repo", str(repo_dir), "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=no_bd,  # type: ignore[arg-type]
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    run = out["run"]
    run_id = run["id"]

    assert run["bead_id"] == ""
    assert run["worktree"] == ""
    assert run["branch"] == ""
    assert run["worktree_kept"] is False
    assert run["status"] == "running"
    assert out["worktree"] is None
    assert not wt_root.exists()

    # Claude folder trust pre-seeded on repo_path
    claude_json = json.loads((env_setup["tmp_path"] / ".claude.json").read_text(encoding="utf-8"))
    assert claude_json["projects"][str(repo_dir)]["hasTrustDialogAccepted"] is True

    # Verify hc run argv, labels, name, cwd
    hc_run_call = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    assert f"coder-{run_id[:6]}" in hc_run_call
    assert str(repo_dir) in hc_run_call
    assert f"team.run={run_id}" in hc_run_call
    assert "team.agent=coder" in hc_run_call
    assert "team.temp=1" in hc_run_call
    assert not any(arg.startswith("team.bead=") for arg in hc_run_call)

    sep = hc_run_call.index("--")
    harness_argv = hc_run_call[sep + 1 :]
    assert harness_argv[0] == "claude"
    # Positional task prompt omitted (ends right after --append-system-prompt <prompt>)
    assert harness_argv[-2] == "--append-system-prompt"
    sys_prompt = harness_argv[-1]
    assert f"TEAM_RUN_ID={run_id}" in sys_prompt
    assert "TEAM_AGENT_NAME=coder" in sys_prompt
    assert "TEAM_MACHINE=core:local-core-1" in sys_prompt
    assert f"TEAM_REPO={repo_dir}" in sys_prompt

    # Once the ad-hoc terminal exits, clean with no worktree succeeds cleanly
    hc.terminals[0]["state"] = "finished"
    rc_clean = cli.main(
        ["clean", run_id, "--json"],
        cfg=cfg,
        hub_client=hub,
        hc_runner=hc,
    )
    assert rc_clean == 0
    clean_out = json.loads(capsys.readouterr().out)
    assert clean_out["run"]["worktree_kept"] is False
    assert clean_out["removal"] == {"worktree_removed": False, "branch_deleted": False, "errors": []}

    # Ad-hoc spawn WITH --task when first_message.sent == False marks launch_stalled (still zero bd calls)
    rc_stalled = cli.main(
        ["spawn", "coder", "--on", "local", "--repo", str(repo_dir), "--task", "Check status", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=no_bd,  # type: ignore[arg-type]
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_stalled == 0
    stalled_out = json.loads(capsys.readouterr().out)
    assert stalled_out["run"]["status"] == "launch_stalled"
    assert stalled_out["run"]["worktree_kept"] is False

    # Ad-hoc spawn failure marks run aborted (zero bd calls)
    hc.run_rc = 1
    rc_fail = cli.main(
        ["spawn", "coder", "--on", "local", "--repo", str(repo_dir), "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=no_bd,  # type: ignore[arg-type]
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_fail == 1
    fail_out = json.loads(capsys.readouterr().out)
    assert fail_out["rolled_back"] is True
    assert hub.get_run(fail_out["run_id"])["status"] == "aborted"


def test_spawn_preflight_auto_creates_missing_valid_dirs_and_blocks_wrong_os_or_failures(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from herdr_team.worktrees import check_repo_exists

    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]

    # 0. check_repo_exists remains intact for read-only checks
    missing_ro = env_setup["tmp_path"] / "ro-missing"
    ok_ro, msg_ro = check_repo_exists(str(missing_ro), machine="local")
    assert ok_ro is False
    assert f"Directory '{missing_ro}' does not exist on local." in msg_ro
    assert not missing_ro.exists()

    # 1. Missing valid local folder is automatically created, repo_created == True, and worker spawns inside it
    new_local_ws = env_setup["tmp_path"] / "new-workspace" / "nested"
    assert not new_local_ws.exists()
    rc_local = cli.main(
        ["spawn", "coder", "--on", "local", "--repo", str(new_local_ws), "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_local == 0
    local_out = json.loads(capsys.readouterr().out)
    assert new_local_ws.is_dir()
    assert local_out["repo_created"] is True
    assert local_out["run"]["repo"] == str(new_local_ws)
    assert local_out["run"]["status"] == "running"

    # Subsequent spawn into now-existing folder reports repo_created == False
    rc_local_again = cli.main(
        ["spawn", "coder", "--on", "local", "--repo", str(new_local_ws), "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_local_again == 0
    again_out = json.loads(capsys.readouterr().out)
    assert again_out["repo_created"] is False

    # 2. Missing valid remote folder (test -d -> rc 1, mkdir -p -> rc 0) is auto-created via hc exec
    hc.machines = [{"id": "dev-host-1-core", "name": "dev-host-1", "state": "connected"}]
    hc.calls.clear()
    hc.existing_remote_dirs = set()
    remote_new = "/home/dev/work/new-proj"
    rc_remote_ok = cli.main(
        ["spawn", "coder", "--on", "dev-host-1", "--repo", remote_new, "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_remote_ok == 0
    remote_ok_out = json.loads(capsys.readouterr().out)
    assert remote_ok_out["repo_created"] is True
    assert remote_ok_out["run"]["status"] == "running"
    assert ["hc", "exec", "--on", "dev-host-1", "--", "test", "-d", remote_new] in hc.calls
    assert ["hc", "exec", "--on", "dev-host-1", "--", "mkdir", "-p", remote_new] in hc.calls

    # 3. Wrong-OS path on remote (/Users/dev/x on dev-host-1) fails fast with zero runs and NEVER calls mkdir -p
    runs_before_wrong_os = len(hub.list_runs())
    hc.calls.clear()
    with pytest.raises(cli.CliError) as exc_wrong_remote:
        cli.spawn_worker(
            agent="coder",
            bead_id=None,
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            on="dev-host-1",
            repo="/Users/dev/x",
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
        )
    assert exc_wrong_remote.value.payload["error"] == "repo_not_found"
    assert "looks like a macOS path, not a Linux path on dev-host-1" in str(exc_wrong_remote.value)
    assert len(hub.list_runs()) == runs_before_wrong_os
    assert not any("mkdir" in c for c in hc.calls)
    assert not any(len(c) > 1 and c[1] == "run" for c in hc.calls)

    rc_wrong_cli = cli.main(
        ["spawn", "coder", "--on", "dev-host-1", "--repo", "/Users/dev/x", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_wrong_cli == 1
    wrong_out = json.loads(capsys.readouterr().out)
    assert wrong_out["error"] == "repo_not_found"
    assert "looks like a macOS path" in wrong_out["detail"]
    assert len(hub.list_runs()) == runs_before_wrong_os
    assert not any("mkdir" in c for c in hc.calls)

    # Wrong-OS path on local macOS (/home/dev/x on local) also fails fast with zero runs and zero mkdir
    with monkeypatch.context() as mp:
        mp.setattr("herdr_team.worktrees.sys.platform", "darwin")
        mp.setattr("herdr_team.worktrees.os.path", posixpath)
        rc_wrong_local = cli.main(
            ["spawn", "coder", "--on", "local", "--repo", "/home/nonexistent_herdr_user_999/x", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
        )
    assert rc_wrong_local == 1
    wrong_local_out = json.loads(capsys.readouterr().out)
    assert wrong_local_out["error"] == "repo_not_found"
    assert "looks like a Linux path, not a macOS path on local" in wrong_local_out["detail"]
    assert len(hub.list_runs()) == runs_before_wrong_os

    # Blank repo path fails fast with zero runs
    rc_blank = cli.main(
        ["spawn", "coder", "--on", "local", "--repo", "   ", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_blank == 1
    blank_out = json.loads(capsys.readouterr().out)
    assert blank_out["error"] == "repo_not_found"
    assert len(hub.list_runs()) == runs_before_wrong_os

    # 4. Remote mkdir -p permission failure fails fast with repo_not_found and creates zero runs
    hc.calls.clear()
    hc.existing_remote_dirs = set()
    hc.mkdir_rc = 1
    hc.mkdir_error = "mkdir: cannot create directory '/root/forbidden': Permission denied"
    rc_mkdir_fail = cli.main(
        ["spawn", "coder", "--on", "dev-host-1", "--repo", "/root/forbidden", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_mkdir_fail == 1
    mkdir_fail_out = json.loads(capsys.readouterr().out)
    assert mkdir_fail_out["error"] == "repo_not_found"
    assert "Cannot create directory '/root/forbidden' on dev-host-1" in mkdir_fail_out["detail"]
    assert "Permission denied" in mkdir_fail_out["detail"]
    assert len(hub.list_runs()) == runs_before_wrong_os
    assert not any(len(c) > 1 and c[1] == "run" for c in hc.calls)

    # 5. Remote transport failure reports verification error and creates zero runs
    def failing_exec(argv: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 255, stdout="", stderr="ssh connection refused")

    hc.exec_handler = failing_exec
    rc_err = cli.main(
        ["spawn", "coder", "--on", "dev-host-1", "--repo", "/srv/repo", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_err == 1
    err_out = json.loads(capsys.readouterr().out)
    assert err_out["error"] == "repo_not_found"
    assert "Cannot verify directory '/srv/repo' on dev-host-1: ssh connection refused" in err_out["detail"]
    assert len(hub.list_runs()) == runs_before_wrong_os


def test_spawn_tilde_paths_rejected_on_remote_and_expanded_on_local(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    import tomllib

    from herdr_team.worktrees import check_repo_exists, ensure_repo_dir

    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    tmp_home = env_setup["tmp_path"]
    hc.machines = [{"id": "dev-host-1-core", "name": "dev-host-1", "state": "connected"}]

    # 1. Remote `~` and `~/...` are rejected in check_repo_exists, ensure_repo_dir, and spawn without any hc exec/run calls
    for bad_tilde in ("~", "~/work/new-proj"):
        ok_chk, msg_chk = check_repo_exists(bad_tilde, machine="dev-host-1", runner=hc)
        assert ok_chk is False
        assert "Use an absolute path (e.g. /home/...) instead of '~' on remote machine dev-host-1." in msg_chk

        ok_ens, created_ens, msg_ens = ensure_repo_dir(bad_tilde, machine="dev-host-1", runner=hc)
        assert ok_ens is False
        assert created_ens is False
        assert "Use an absolute path (e.g. /home/...) instead of '~' on remote machine dev-host-1." in msg_ens

        rc_rem = cli.main(
            ["spawn", "coder", "--on", "dev-host-1", "--repo", bad_tilde, "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
        )
        assert rc_rem == 1
        rem_out = json.loads(capsys.readouterr().out)
        assert rem_out["error"] == "repo_not_found"
        assert "instead of '~' on remote machine dev-host-1" in rem_out["detail"]

    assert hub.list_runs() == []
    assert not any(len(c) > 1 and c[1] in ("exec", "run") for c in hc.calls)

    # 2. Local `~/...` expands to HOME before ensure_repo_dir, trust seeding, and hc run --cwd
    expanded_claude = str(tmp_home / "tilde-claude-ws")
    assert not Path(expanded_claude).exists()
    rc_cl = cli.main(
        ["spawn", "coder", "--on", "local", "--repo", "~/tilde-claude-ws", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_cl == 0
    cl_out = json.loads(capsys.readouterr().out)
    assert Path(expanded_claude).is_dir()
    assert cl_out["repo_created"] is True
    assert cl_out["run"]["repo"] == expanded_claude

    cl_call = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    assert cl_call[cl_call.index("--cwd") + 1] == expanded_claude
    sys_prompt = cl_call[cl_call.index("--append-system-prompt") + 1]
    assert f"TEAM_REPO={expanded_claude}" in sys_prompt
    claude_json = json.loads((tmp_home / ".claude.json").read_text(encoding="utf-8"))
    assert expanded_claude in claude_json["projects"]
    assert "~/tilde-claude-ws" not in claude_json["projects"]
    assert claude_json["projects"][expanded_claude]["hasTrustDialogAccepted"] is True

    # 3. Local `~/...` also expands before ensure_codex_trust when spawning a codex agent
    expanded_codex = str(tmp_home / "tilde-codex-ws")
    rc_cx = cli.main(
        ["spawn", "reviewer", "--on", "local", "--repo", "~/tilde-codex-ws", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_cx == 0
    cx_out = json.loads(capsys.readouterr().out)
    assert Path(expanded_codex).is_dir()
    assert cx_out["repo_created"] is True
    assert cx_out["run"]["repo"] == expanded_codex

    cx_call = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    assert cx_call[cx_call.index("--cwd") + 1] == expanded_codex
    codex_toml = tomllib.loads((tmp_home / ".codex" / "config.toml").read_text(encoding="utf-8"))
    assert expanded_codex in codex_toml["projects"]
    assert "~/tilde-codex-ws" not in codex_toml["projects"]
    assert codex_toml["projects"][expanded_codex]["trust_level"] == "trusted"


def test_spawn_worker_sets_parent_and_persistent_labels(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    repo_dir = env_setup["repo_dir"]

    # 1. --lead sets team.parent=<lead_addr> for non-lead temp worker
    rc1 = cli.main(
        ["spawn", "coder", "bd-1", "--on", "local", "--lead", "local/t0", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc1 == 0
    out1 = json.loads(capsys.readouterr().out)
    assert out1["run"]["is_temp"] is True
    call1 = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    assert "team.temp=1" in call1
    assert "team.parent=core:local-core-1/t0" in call1

    # 2. --persistent + --parent sets team.persistent=1, team.parent=<parent>, is_temp=False (no team.temp)
    rc2 = cli.main(
        [
            "spawn",
            "planner",
            "--on",
            "local",
            "--repo",
            str(repo_dir),
            "--parent",
            "local/t9",
            "--persistent",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["run"]["is_temp"] is False
    call2 = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    assert "team.persistent=1" in call2
    assert "team.temp=1" not in call2
    assert "team.parent=core:local-core-1/t9" in call2
    assert "TEAM_IS_PERSISTENT=1" in call2[call2.index("--append-system-prompt") + 1]
    assert "TEAM_IS_TEMP=1" not in call2[call2.index("--append-system-prompt") + 1]


def test_spawn_worker_bypass_permissions_cli_override_does_not_mutate_disk(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    tmp_path: Path = env_setup["tmp_path"]

    custom_agents = tmp_path / "agents_bypass"
    custom_agents.mkdir()
    coder_file = custom_agents / "coder.md"
    original_md = (AGENTS_DIR / "coder.md").read_text(encoding="utf-8")
    assert "bypass_permissions:" not in original_md
    coder_file.write_text(original_md, encoding="utf-8")

    # 1. Without --bypass-permissions -> flag omitted
    rc_off = cli.main(
        ["spawn", "coder", "bd-1", "--on", "local", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[custom_agents],
    )
    assert rc_off == 0
    capsys.readouterr()
    run_call_1 = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    assert "--dangerously-skip-permissions" not in run_call_1

    # 2. With --bypass-permissions -> flag injected into launched argv, file on disk unchanged
    rc_on = cli.main(
        ["spawn", "coder", "bd-2", "--on", "local", "--bypass-permissions", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[custom_agents],
    )
    assert rc_on == 0
    capsys.readouterr()
    run_call_2 = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    sep = run_call_2.index("--")
    harness_argv = run_call_2[sep + 1 :]
    assert harness_argv[0] == "claude"
    assert "--dangerously-skip-permissions" in harness_argv
    assert coder_file.read_text(encoding="utf-8") == original_md


def test_spawn_on_review_bead_strips_stale_stage_review(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]

    assert (
        cli.main(
            ["spawn", "coder", "bd-1", "--on", "local", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
        )
        == 0
    )
    capsys.readouterr()
    assert (
        cli.main(
            ["complete", "bd-1", "--outcome", "review", "--note", "Awaiting merge", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        == 0
    )
    capsys.readouterr()
    assert "stage:review" in bd.issues["bd-1"]["labels"]

    # Simulate rework spawn on the bead with stale stage:review + legacy review after previous worker exited
    hc.terminals[0]["state"] = "finished"
    bd.issues["bd-1"]["labels"].append("review")
    assert (
        cli.main(
            ["spawn", "coder", "bd-1", "--on", "local", "--task", "Address review feedback", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
        )
        == 0
    )
    capsys.readouterr()
    assert "stage:review" not in bd.issues["bd-1"]["labels"]
    assert "review" not in bd.issues["bd-1"]["labels"]


def test_spawn_worker_includes_bounded_bead_description_in_task_prompt(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]

    bd.issues["bd-desc"] = {
        "id": "bd-desc",
        "title": "Include spec in spawn",
        "description": "Implement the widget.\n\nAcceptance: tests pass.",
        "status": "open",
        "assignee": None,
        "labels": [],
        "comments": [],
    }
    rc1 = cli.main(
        ["spawn", "coder", "bd-desc", "--on", "local", "--task", "Check edge cases", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc1 == 0
    capsys.readouterr()
    run_call_1 = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    prompt_1 = run_call_1[-1]
    assert "Work on bead bd-desc: Include spec in spawn." in prompt_1
    assert "Description:\nImplement the widget.\n\nAcceptance: tests pass." in prompt_1
    assert "Check edge cases" in prompt_1
    assert "team beads show bd-desc" in prompt_1

    long_desc = "X" * 1300
    bd.issues["bd-long"] = {
        "id": "bd-long",
        "title": "Long spec bead",
        "description": long_desc,
        "status": "open",
        "assignee": None,
        "labels": [],
        "comments": [],
    }
    rc2 = cli.main(
        ["spawn", "coder", "bd-long", "--on", "local", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc2 == 0
    capsys.readouterr()
    run_call_2 = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    prompt_2 = run_call_2[-1]
    assert "Work on bead bd-long: Long spec bead." in prompt_2
    assert "Description:\n" + ("X" * 1197) + "..." in prompt_2
    assert "X" * 1201 not in prompt_2

    bd.issues["bd-empty"] = {
        "id": "bd-empty",
        "title": "No description bead",
        "description": "   \n ",
        "status": "open",
        "assignee": None,
        "labels": [],
        "comments": [],
    }
    rc3 = cli.main(
        ["spawn", "coder", "bd-empty", "--on", "local", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc3 == 0
    capsys.readouterr()
    run_call_3 = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    prompt_3 = run_call_3[-1]
    assert "Work on bead bd-empty: No description bead." in prompt_3
    assert "Description:" not in prompt_3


def test_spawn_worker_accepts_spawn_request_dataclass(env_setup: dict[str, Any]) -> None:
    import dataclasses
    import inspect

    from herdr_team import cli as cli_mod
    from herdr_team.commands import spawn as spawn_mod
    from herdr_team.commands.spawn import SpawnRequest

    assert dataclasses.is_dataclass(SpawnRequest)
    assert cli_mod.SpawnRequest is SpawnRequest
    assert len(inspect.signature(spawn_mod.spawn_worker).parameters) <= 2
    assert len(inspect.signature(spawn_mod._resolve_spawn_ctx).parameters) <= 2

    req = SpawnRequest(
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
    res = spawn_mod.spawn_worker(req)
    assert res["run"]["bead_id"] == "bd-1"
    assert res["run"]["status"] == "running"

    with pytest.raises(TypeError, match="cannot combine SpawnRequest"):
        spawn_mod.spawn_worker(req, agent="other")
