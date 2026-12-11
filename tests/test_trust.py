"""Spawn harness trust integration tests (local and remote, worktree and --no-worktree)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from herdr_team.config import TeamConfig
from herdr_team.hub_client import HubClient
from herdr_team.hub_server import create_app
from tests._asgi import SyncASGITransport
from tests._spawn_fixtures import (
    AGENTS_DIR,
    HUB_TOKEN,
    TEAMS_DIR,
    FakeBeadsClient,
    ScriptedHcRunner,
    _init_git_repo,
)


@pytest.fixture
def trust_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("TEAM_IS_TEMP", raising=False)
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    monkeypatch.delenv("TEAM_RUN_ID", raising=False)
    monkeypatch.delenv("TEAM_AGENT_NAME", raising=False)
    monkeypatch.delenv("TEAM_LEAD_ADDR", raising=False)

    repo_dir = tmp_path / "repo"
    _init_git_repo(repo_dir)
    wt_root = tmp_path / "worktrees"

    cfg = TeamConfig(
        default_machine="local",
        hub_machine="local",
        worktree_root=str(wt_root),
        default_repo=str(repo_dir),
        agents_dir=str(AGENTS_DIR),
        teams_dir=str(TEAMS_DIR),
        max_concurrent_runs=4,
    )
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hub_machine="local",
        teams_dir=TEAMS_DIR,
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    hub = HubClient("http://testserver", HUB_TOKEN, transport=transport)
    bd = FakeBeadsClient(
        {
            "bd-1": {"title": "Implement feature X", "description": "Details for feature X"},
            "bd-2": {"title": "Second task", "description": "Details for second task"},
        }
    )
    hc = ScriptedHcRunner()
    hc.machines = [{"id": "dev-host-1-core", "name": "dev-host-1", "state": "connected"}]

    try:
        yield {
            "tmp_path": tmp_path,
            "repo_dir": repo_dir,
            "wt_root": wt_root,
            "cfg": cfg,
            "hub": hub,
            "bd": bd,
            "hc": hc,
        }
    finally:
        hub.close()
        app.state.store.close()


def test_spawn_worker_with_agy_harness_trusts_paths_before_hc_run_local_and_remote(
    trust_env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = trust_env["cfg"]
    hub = trust_env["hub"]
    bd = trust_env["bd"]
    hc = trust_env["hc"]
    repo_dir = trust_env["repo_dir"]
    wt_root = trust_env["wt_root"]
    tmp_home = trust_env["tmp_path"]

    # Record trust state at the exact moment `hc run` is called (must happen BEFORE `hc run`).
    trust_at_hc_run: list[dict[str, Any]] = []

    class ObservingHcRunner:
        def __init__(self, inner: ScriptedHcRunner) -> None:
            self._inner = inner

        def __call__(
            self,
            argv: list[str],
            *,
            input_text: str | None = None,
            cwd: str | None = None,
        ) -> subprocess.CompletedProcess[str]:
            if len(argv) > 1 and argv[1] == "run":
                s_path = tmp_home / ".gemini" / "antigravity-cli" / "settings.json"
                f_path = tmp_home / ".gemini" / "trustedFolders.json"
                trust_at_hc_run.append(
                    {
                        "settings": json.loads(s_path.read_text(encoding="utf-8")) if s_path.is_file() else None,
                        "folders": json.loads(f_path.read_text(encoding="utf-8")) if f_path.is_file() else None,
                    }
                )
            return self._inner(argv, input_text=input_text, cwd=cwd)

    obs_hc = ObservingHcRunner(hc)

    # 1. Local worktree spawn with harness="agy"
    rc_wt = cli.main(
        [
            "spawn",
            "agy-worker",
            "bd-1",
            "--on",
            "local",
            "--harness",
            "agy",
            "--model",
            "gemini-2.5-pro",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=obs_hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_wt == 0
    out_wt = json.loads(capsys.readouterr().out)
    wt_path = out_wt["run"]["worktree"]
    assert wt_path

    hc_run_wt = next(c for c in hc.calls if len(c) > 1 and c[1] == "run")
    assert hc_run_wt[hc_run_wt.index("--") + 1] == "agy"

    snap_wt = trust_at_hc_run[0]
    assert snap_wt["settings"] is not None
    assert snap_wt["folders"] is not None
    for expected in (str(repo_dir), str(wt_root), wt_path):
        assert expected in snap_wt["settings"]["trustedWorkspaces"]
        assert snap_wt["folders"][expected] == "TRUST_FOLDER"

    # 2. Local --no-worktree spawn with harness="agy" (only repo_dir trusted, not a new worktree)
    repo_direct = tmp_home / "direct-agy-repo"
    _init_git_repo(repo_direct)
    rc_direct = cli.main(
        [
            "spawn",
            "agy-direct",
            "bd-2",
            "--on",
            "local",
            "--repo",
            str(repo_direct),
            "--no-worktree",
            "--harness",
            "agy",
            "--model",
            "gemini-2.5-pro",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=obs_hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_direct == 0
    out_direct = json.loads(capsys.readouterr().out)
    assert out_direct["worktree"] is None

    snap_direct = trust_at_hc_run[1]
    assert str(repo_direct) in snap_direct["settings"]["trustedWorkspaces"]
    assert snap_direct["folders"][str(repo_direct)] == "TRUST_FOLDER"

    # 3. Remote (--on dev-host-1) worktree and --no-worktree spawns run trust python3 snippet BEFORE hc run
    remote_repo = "/srv/agy-remote-repo"
    remote_wt_root = "/srv/agy-wt"
    remote_cfg = TeamConfig(
        default_machine="dev-host-1",
        hub_machine="local",
        worktree_root=str(wt_root),
        worktree_roots={"local": str(wt_root), "dev-host-1": remote_wt_root},
        default_repo=remote_repo,
        agents_dir=str(AGENTS_DIR),
        teams_dir=str(TEAMS_DIR),
        max_concurrent_runs=8,
    )
    bd.issues["bd-3"] = {
        "id": "bd-3",
        "title": "Remote agy task",
        "description": "",
        "issue_type": "task",
        "priority": 2,
        "status": "open",
        "assignee": None,
        "labels": [],
        "comments": [],
        "parent_id": None,
    }
    bd.issues["bd-4"] = {
        "id": "bd-4",
        "title": "Remote agy no-wt",
        "description": "",
        "issue_type": "task",
        "priority": 2,
        "status": "open",
        "assignee": None,
        "labels": [],
        "comments": [],
        "parent_id": None,
    }

    def remote_exec_handler(argv: list[str]) -> subprocess.CompletedProcess[str]:
        inner = argv[argv.index("--") + 1 :] if "--" in argv else []
        if inner[:2] == ["git", "-C"] and "rev-parse" in inner:
            return subprocess.CompletedProcess(argv, 0, stdout="true\n", stderr="")
        if inner[:2] == ["git", "-C"] and "ls-tree" in inner:
            return subprocess.CompletedProcess(argv, 0, stdout="README.md\n", stderr="")
        if inner == ["git", "rev-parse", "HEAD"]:
            return subprocess.CompletedProcess(argv, 0, stdout="deadbeef1234\n", stderr="")
        if inner == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return subprocess.CompletedProcess(argv, 0, stdout="main\n", stderr="")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    from herdr_team.herdr import _HC_SCRIPT_BOOTSTRAP, _HC_SCRIPT_MARKER

    hc.exec_handler = remote_exec_handler
    start_idx = len(hc.calls)

    rc_rem_wt = cli.main(
        [
            "spawn",
            "agy-rem-wt",
            "bd-3",
            "--on",
            "dev-host-1",
            "--repo",
            remote_repo,
            "--harness",
            "agy",
            "--model",
            "gemini-2.5-pro",
            "--json",
        ],
        cfg=remote_cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_rem_wt == 0
    out_rem_wt = json.loads(capsys.readouterr().out)
    rem_wt_path = out_rem_wt["run"]["worktree"]
    rem_calls_1 = hc.calls[start_idx:]
    rem_inputs_1 = hc.call_inputs[start_idx:]
    trust_idx_1 = next(
        i
        for i, c in enumerate(rem_calls_1)
        if len(c) > 6
        and c[1] == "exec"
        and "--on" in c
        and c[c.index("--on") + 1] == "dev-host-1"
        and "python3" in c
        and c[c.index("-c") + 1] == _HC_SCRIPT_BOOTSTRAP
        and rem_inputs_1[i] is not None
        and "trustedWorkspaces" in rem_inputs_1[i]
    )
    run_idx_1 = next(i for i, c in enumerate(rem_calls_1) if len(c) > 1 and c[1] == "run")
    assert trust_idx_1 < run_idx_1
    _, _, payload_1 = (rem_inputs_1[trust_idx_1] or "").partition(_HC_SCRIPT_MARKER)
    assert json.loads(payload_1) == [remote_repo, remote_wt_root, rem_wt_path]

    start_idx_2 = len(hc.calls)
    rc_rem_nowt = cli.main(
        [
            "spawn",
            "agy-rem-nowt",
            "bd-4",
            "--on",
            "dev-host-1",
            "--repo",
            remote_repo,
            "--no-worktree",
            "--harness",
            "agy",
            "--model",
            "gemini-2.5-pro",
            "--json",
        ],
        cfg=remote_cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_rem_nowt == 0
    capsys.readouterr()
    rem_calls_2 = hc.calls[start_idx_2:]
    rem_inputs_2 = hc.call_inputs[start_idx_2:]
    trust_idx_2 = next(
        i
        for i, c in enumerate(rem_calls_2)
        if len(c) > 6
        and c[1] == "exec"
        and "--on" in c
        and c[c.index("--on") + 1] == "dev-host-1"
        and "python3" in c
        and c[c.index("-c") + 1] == _HC_SCRIPT_BOOTSTRAP
        and rem_inputs_2[i] is not None
        and "trustedWorkspaces" in rem_inputs_2[i]
    )
    run_idx_2 = next(i for i, c in enumerate(rem_calls_2) if len(c) > 1 and c[1] == "run")
    assert trust_idx_2 < run_idx_2
    _, _, payload_2 = (rem_inputs_2[trust_idx_2] or "").partition(_HC_SCRIPT_MARKER)
    assert json.loads(payload_2) == [remote_repo]


def test_spawn_worker_with_pi_harness_trusts_paths_before_hc_run_local_and_remote(
    trust_env: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = trust_env["cfg"]
    hub = trust_env["hub"]
    bd = trust_env["bd"]
    hc = trust_env["hc"]
    repo_dir = trust_env["repo_dir"]
    wt_root = trust_env["wt_root"]
    tmp_home = trust_env["tmp_path"]

    trust_at_hc_run: list[dict[str, Any] | None] = []

    class ObservingHcRunner:
        def __init__(self, inner: ScriptedHcRunner) -> None:
            self._inner = inner

        def __call__(
            self,
            argv: list[str],
            *,
            input_text: str | None = None,
            cwd: str | None = None,
        ) -> subprocess.CompletedProcess[str]:
            if len(argv) > 1 and argv[1] == "run":
                t_path = tmp_home / ".pi" / "agent" / "trust.json"
                trust_at_hc_run.append(json.loads(t_path.read_text(encoding="utf-8")) if t_path.is_file() else None)
            return self._inner(argv, input_text=input_text, cwd=cwd)

    obs_hc = ObservingHcRunner(hc)

    # 1. Local worktree spawn with harness="pi"
    rc_wt = cli.main(
        [
            "spawn",
            "pi-worker",
            "bd-1",
            "--on",
            "local",
            "--harness",
            "pi",
            "--model",
            "sonnet",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=obs_hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_wt == 0
    out_wt = json.loads(capsys.readouterr().out)
    wt_path = out_wt["run"]["worktree"]
    assert wt_path

    hc_run_wt = next(c for c in hc.calls if len(c) > 1 and c[1] == "run")
    assert hc_run_wt[hc_run_wt.index("--") + 1] == "pi"

    snap_wt = trust_at_hc_run[0]
    assert snap_wt is not None
    for expected in (str(repo_dir), str(wt_root), wt_path):
        assert snap_wt[expected] is True

    # 2. Local --no-worktree spawn with harness="pi"
    repo_direct = tmp_home / "direct-pi-repo"
    _init_git_repo(repo_direct)
    rc_direct = cli.main(
        [
            "spawn",
            "pi-direct",
            "bd-2",
            "--on",
            "local",
            "--repo",
            str(repo_direct),
            "--no-worktree",
            "--harness",
            "pi",
            "--model",
            "sonnet",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=obs_hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_direct == 0
    out_direct = json.loads(capsys.readouterr().out)
    assert out_direct["worktree"] is None

    snap_direct = trust_at_hc_run[1]
    assert snap_direct is not None
    assert snap_direct[str(repo_direct)] is True

    # 3. Remote (--on dev-host-1) worktree and --no-worktree spawns run trust python3 snippet BEFORE hc run
    remote_repo = "/srv/pi-remote-repo"
    remote_wt_root = "/srv/pi-wt"
    remote_cfg = TeamConfig(
        default_machine="dev-host-1",
        hub_machine="local",
        worktree_root=str(wt_root),
        worktree_roots={"local": str(wt_root), "dev-host-1": remote_wt_root},
        default_repo=remote_repo,
        agents_dir=str(AGENTS_DIR),
        teams_dir=str(TEAMS_DIR),
        max_concurrent_runs=8,
    )
    bd.issues["bd-3"] = {
        "id": "bd-3",
        "title": "Remote pi task",
        "description": "",
        "issue_type": "task",
        "priority": 2,
        "status": "open",
        "assignee": None,
        "labels": [],
        "comments": [],
        "parent_id": None,
    }
    bd.issues["bd-4"] = {
        "id": "bd-4",
        "title": "Remote pi no-wt",
        "description": "",
        "issue_type": "task",
        "priority": 2,
        "status": "open",
        "assignee": None,
        "labels": [],
        "comments": [],
        "parent_id": None,
    }

    def remote_exec_handler(argv: list[str]) -> subprocess.CompletedProcess[str]:
        inner = argv[argv.index("--") + 1 :] if "--" in argv else []
        if inner[:2] == ["git", "-C"] and "rev-parse" in inner:
            return subprocess.CompletedProcess(argv, 0, stdout="true\n", stderr="")
        if inner[:2] == ["git", "-C"] and "ls-tree" in inner:
            return subprocess.CompletedProcess(argv, 0, stdout="README.md\n", stderr="")
        if inner == ["git", "rev-parse", "HEAD"]:
            return subprocess.CompletedProcess(argv, 0, stdout="deadbeef1234\n", stderr="")
        if inner == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return subprocess.CompletedProcess(argv, 0, stdout="main\n", stderr="")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    from herdr_team.herdr import _HC_SCRIPT_BOOTSTRAP, _HC_SCRIPT_MARKER

    hc.exec_handler = remote_exec_handler
    start_idx = len(hc.calls)

    rc_rem_wt = cli.main(
        [
            "spawn",
            "pi-rem-wt",
            "bd-3",
            "--on",
            "dev-host-1",
            "--repo",
            remote_repo,
            "--harness",
            "pi",
            "--model",
            "sonnet",
            "--json",
        ],
        cfg=remote_cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_rem_wt == 0
    out_rem_wt = json.loads(capsys.readouterr().out)
    rem_wt_path = out_rem_wt["run"]["worktree"]
    rem_calls_1 = hc.calls[start_idx:]
    rem_inputs_1 = hc.call_inputs[start_idx:]
    trust_idx_1 = next(
        i
        for i, c in enumerate(rem_calls_1)
        if len(c) > 6
        and c[1] == "exec"
        and "--on" in c
        and c[c.index("--on") + 1] == "dev-host-1"
        and "python3" in c
        and c[c.index("-c") + 1] == _HC_SCRIPT_BOOTSTRAP
        and rem_inputs_1[i] is not None
        and ".pi/agent/trust.json" in rem_inputs_1[i]
    )
    run_idx_1 = next(i for i, c in enumerate(rem_calls_1) if len(c) > 1 and c[1] == "run")
    assert trust_idx_1 < run_idx_1
    _, _, payload_1 = (rem_inputs_1[trust_idx_1] or "").partition(_HC_SCRIPT_MARKER)
    assert json.loads(payload_1) == [remote_repo, remote_wt_root, rem_wt_path]

    start_idx_2 = len(hc.calls)
    rc_rem_nowt = cli.main(
        [
            "spawn",
            "pi-rem-nowt",
            "bd-4",
            "--on",
            "dev-host-1",
            "--repo",
            remote_repo,
            "--no-worktree",
            "--harness",
            "pi",
            "--model",
            "sonnet",
            "--json",
        ],
        cfg=remote_cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_rem_nowt == 0
    capsys.readouterr()
    rem_calls_2 = hc.calls[start_idx_2:]
    rem_inputs_2 = hc.call_inputs[start_idx_2:]
    trust_idx_2 = next(
        i
        for i, c in enumerate(rem_calls_2)
        if len(c) > 6
        and c[1] == "exec"
        and "--on" in c
        and c[c.index("--on") + 1] == "dev-host-1"
        and "python3" in c
        and c[c.index("-c") + 1] == _HC_SCRIPT_BOOTSTRAP
        and rem_inputs_2[i] is not None
        and ".pi/agent/trust.json" in rem_inputs_2[i]
    )
    run_idx_2 = next(i for i, c in enumerate(rem_calls_2) if len(c) > 1 and c[1] == "run")
    assert trust_idx_2 < run_idx_2
    _, _, payload_2 = (rem_inputs_2[trust_idx_2] or "").partition(_HC_SCRIPT_MARKER)
    assert json.loads(payload_2) == [remote_repo]
