"""Integration tests for spawn prompt assembly, agent state injection, config CLI, and diffs."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest

from herdr_team import cli
from herdr_team.config import TeamConfig
from herdr_team.hub_client import HubClient
from herdr_team.hub_server import create_app
from herdr_team.worktrees import inspect_diff
from tests._asgi import SyncASGITransport
from tests._hc_fixtures import RealisticHcRunner
from tests._spawn_fixtures import (
    AGENTS_DIR,
    HUB_TOKEN,
    TEAMS_DIR,
    _init_git_repo,
)


def test_worktrees_inspect_diff_captures_committed_and_working_changes(tmp_path: Path) -> None:
    repo_dir = tmp_path / "diff_repo"
    base_commit = _init_git_repo(repo_dir)

    # Committed change on branch
    (repo_dir / "committed.py").write_text("print('hello')\n", encoding="utf-8")
    subprocess.run(["git", "add", "committed.py"], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-m", "add committed.py"], cwd=repo_dir, check=True, capture_output=True)

    # Unstaged modification to tracked file + untracked file
    (repo_dir / "README.md").write_text("modified\n", encoding="utf-8")
    (repo_dir / "untracked.txt").write_text("new file\n", encoding="utf-8")

    diff = inspect_diff(str(repo_dir), base_commit)
    assert diff["dirty"] is True
    assert diff["has_unmerged_commits"] is True
    assert diff["commit_count"] == 1
    assert "committed.py" in diff["committed_diff_stat"]
    assert "+print('hello')" in diff["committed_diff"]
    assert "+modified" in diff["working_diff"]
    assert "M README.md" in diff["status_porcelain"]
    assert "?? untracked.txt" in diff["status_porcelain"]


def test_config_worktree_roots_resolution_and_toml_loading(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from herdr_team.config import load_config

    monkeypatch.setenv("HOME", str(tmp_path))

    # 1. macOS fallback when local is not in worktree_roots and default worktree_root is /home/...
    monkeypatch.setattr("herdr_team.config.sys.platform", "darwin")
    cfg_fallback = TeamConfig(worktree_root="/home/dev/work/.herdr-worktrees")
    assert cfg_fallback.resolve_worktree_root("local") == str(tmp_path / ".herdr" / "worktrees")
    assert cfg_fallback.resolve_worktree_root(None) == str(tmp_path / ".herdr" / "worktrees")
    assert cfg_fallback.resolve_worktree_root("dev-host-1") == "/home/dev/work/.herdr-worktrees"

    # 2. Explicit [worktree_roots] table in config.toml overrides fallback
    toml_path = tmp_path / "config.toml"
    toml_path.write_text(
        'worktree_root = "/home/dev/work/.herdr-worktrees"\n\n'
        "[worktree_roots]\n"
        'local = "~/.herdr/custom-wt"\n'
        'dev-host-1 = "/srv/worktrees"\n',
        encoding="utf-8",
    )
    loaded = load_config(toml_path)
    assert loaded.worktree_roots == {
        "local": "~/.herdr/custom-wt",
        "dev-host-1": "/srv/worktrees",
    }
    assert loaded.resolve_worktree_root("local") == str(tmp_path / ".herdr" / "custom-wt")
    assert loaded.resolve_worktree_root("dev-host-1") == "/srv/worktrees"


def test_config_save_load_to_dict_roundtrip_and_never_leaks_tokens(
    tmp_path: Path,
) -> None:
    from herdr_team.config import _toml_str, _validate_http_url, config_to_dict, load_config, save_config

    bd_secret = "SUPER_SECRET_BD_TOKEN_9999"
    hub_secret = "SUPER_SECRET_HUB_TOKEN_8888"
    bd_token_path = tmp_path / "bd-token"
    hub_token_path = tmp_path / "hub-token"
    bd_token_path.write_text(f"{bd_secret}\n", encoding="utf-8")
    hub_token_path.write_text("   \n", encoding="utf-8")  # whitespace-only counts as not loaded

    cfg = TeamConfig(
        bd_url="http://198.51.100.10:8420",
        hub_url="https://hub.example.com:8421",
        bd_token_file=str(bd_token_path),
        hub_token_file=str(hub_token_path),
        default_machine="dev-host-1",
        hub_machine="dev-host-1",
        worktree_root='/tmp/wt "quoted"\\dir',
        worktree_roots={"local": "~/.herdr/wt", "dev-host-1": "/srv/wt"},
        default_repo="/srv/default-repo",
        repos={"cloaks": "/srv/cloaks", "herdr.app": "/srv/herdr-app"},
        agents_dir=str(tmp_path / "agents"),
        teams_dir=str(tmp_path / "teams"),
        db_path=str(tmp_path / "hub.db"),
        max_concurrent_runs=8,
        idle_watchdog_sec=90,
        working_watchdog_sec=600,
        lead_working_watchdog_sec=7200,
        loop_watchdog_count=3,
    )

    cfg_path = tmp_path / "nested" / "config.toml"
    written_path = save_config(cfg, cfg_path)
    assert written_path == cfg_path
    raw_toml = cfg_path.read_text(encoding="utf-8")
    assert bd_secret not in raw_toml
    assert hub_secret not in raw_toml

    reloaded = load_config(cfg_path)
    assert reloaded == cfg

    as_dict = config_to_dict(reloaded)
    assert as_dict["bd_token_loaded"] is True
    assert as_dict["hub_token_loaded"] is False
    assert as_dict["bd_token_file"] == str(bd_token_path)
    assert as_dict["hub_token_file"] == str(hub_token_path)
    assert as_dict["repos"] == {"cloaks": "/srv/cloaks", "herdr.app": "/srv/herdr-app"}
    assert bd_secret not in json.dumps(as_dict)

    # Validation failures preserve existing file atomically
    assert _validate_http_url("http://localhost:8420") == "http://localhost:8420"
    assert _toml_str('a"b\\c\n') == '"a\\"b\\\\c\\n"'

    for bad_url in ("", "ftp://host", "http://", "http://:8080", "http://bad host"):
        with pytest.raises(ValueError):
            _validate_http_url(bad_url)

    bad_cfg = TeamConfig(bd_url="ftp://invalid", hub_url="http://localhost:8421")
    with pytest.raises(ValueError):
        save_config(bad_cfg, cfg_path)
    assert cfg_path.read_text(encoding="utf-8") == raw_toml

    for bad_max in (0, -1, 65, True):
        with pytest.raises(ValueError):
            save_config(TeamConfig(max_concurrent_runs=bad_max), cfg_path)  # type: ignore[arg-type]
    for bad_wd in (-1, 3601, True):
        with pytest.raises(ValueError):
            save_config(TeamConfig(idle_watchdog_sec=bad_wd), cfg_path)  # type: ignore[arg-type]
    for bad_wwd in (-1, 86401, True):
        with pytest.raises(ValueError):
            save_config(TeamConfig(working_watchdog_sec=bad_wwd), cfg_path)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            save_config(TeamConfig(lead_working_watchdog_sec=bad_wwd), cfg_path)  # type: ignore[arg-type]
    for bad_lwc in (-1, 1, 101, True):
        with pytest.raises(ValueError):
            save_config(TeamConfig(loop_watchdog_count=bad_lwc), cfg_path)  # type: ignore[arg-type]
    assert cfg_path.read_text(encoding="utf-8") == raw_toml


def test_cli_config_show_set_with_sync_hub_and_test(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from herdr_team.config import load_config

    tmp_path = env_setup["tmp_path"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]

    bd_secret = "RAW_BD_SECRET_DO_NOT_LEAK"
    hub_secret = "RAW_HUB_SECRET_DO_NOT_LEAK"
    bd_tok = tmp_path / "bd-token"
    hub_tok = tmp_path / "hub-token"
    bd_tok.write_text(bd_secret, encoding="utf-8")
    hub_tok.write_text(hub_secret, encoding="utf-8")

    cfg_path = tmp_path / "config.toml"
    monkeypatch.setenv("HERDR_TEAM_CONFIG", str(cfg_path))

    base_cfg = TeamConfig(
        bd_url="http://198.51.100.10:8420",
        hub_url="http://198.51.100.10:8421",
        bd_token_file=str(bd_tok),
        hub_token_file=str(hub_tok),
        default_machine="local",
        hub_machine="local",
        worktree_root=str(env_setup["wt_root"]),
        worktree_roots={"old-box": "/old/wt"},
        default_repo=str(env_setup["repo_dir"]),
        repos={"old-repo": "/old/repo"},
        agents_dir=str(AGENTS_DIR),
        teams_dir=str(TEAMS_DIR),
        db_path=str(tmp_path / "hub.db"),
        max_concurrent_runs=4,
    )

    # 1. `team config show --json` outputs config_to_dict without raw token values
    rc_show = cli.main(["config", "show", "--json"], cfg=base_cfg)
    assert rc_show == 0
    raw_show = capsys.readouterr().out
    assert bd_secret not in raw_show
    assert hub_secret not in raw_show
    show_out = json.loads(raw_show)
    assert show_out["bd_token_loaded"] is True
    assert show_out["hub_token_loaded"] is True
    assert show_out["max_concurrent_runs"] == 4

    # 2. `team config set` updates URLs, [worktree_roots], [repos], and --sync-hub pushes max_concurrent_runs
    rc_set = cli.main(
        [
            "config",
            "set",
            "--bd-url",
            "http://10.0.0.2:8420",
            "--hub-url",
            "http://10.0.0.2:8421",
            "--default-machine",
            "dev-host-1",
            "--worktree-root-machine",
            "local=~/.herdr/wt",
            "dev-host-1=/home/dev/wt",
            "--remove-worktree-root-machine",
            "old-box",
            "--repo-alias",
            "cloaks=/home/dev/work/cloaks",
            "--remove-repo-alias",
            "old-repo",
            "--max-concurrent-runs",
            "7",
            "--idle-watchdog-sec",
            "90",
            "--working-watchdog-sec",
            "600",
            "--lead-working-watchdog-sec",
            "7200",
            "--loop-watchdog-count",
            "3",
            "--stall-watchdog-sec",
            "180",
            "--stall-auto-interrupt",
            "--sync-hub",
            "--json",
        ],
        cfg=base_cfg,
        hub_client=hub,
    )
    assert rc_set == 0
    raw_set = capsys.readouterr().out
    assert bd_secret not in raw_set
    assert hub_secret not in raw_set
    set_out = json.loads(raw_set)
    assert set_out["saved"] == str(cfg_path)
    assert set_out["hub_synced"] is True
    assert set_out["hub_settings"]["max_concurrent_runs"] == 7
    assert set_out["hub_settings"]["idle_watchdog_sec"] == 90
    assert set_out["hub_settings"]["working_watchdog_sec"] == 600
    assert set_out["hub_settings"]["lead_working_watchdog_sec"] == 7200
    assert set_out["hub_settings"]["loop_watchdog_count"] == 3
    assert set_out["hub_settings"]["stall_watchdog_sec"] == 180
    assert set_out["hub_settings"]["stall_auto_interrupt"] is True
    assert hub.get_settings()["max_concurrent_runs"] == 7
    assert hub.get_settings()["idle_watchdog_sec"] == 90
    assert hub.get_settings()["working_watchdog_sec"] == 600
    assert hub.get_settings()["lead_working_watchdog_sec"] == 7200
    assert hub.get_settings()["loop_watchdog_count"] == 3
    assert hub.get_settings()["stall_watchdog_sec"] == 180
    assert hub.get_settings()["stall_auto_interrupt"] is True

    persisted = load_config(cfg_path)
    assert persisted.bd_url == "http://10.0.0.2:8420"
    assert persisted.hub_url == "http://10.0.0.2:8421"
    assert persisted.default_machine == "dev-host-1"
    assert persisted.worktree_roots == {"local": "~/.herdr/wt", "dev-host-1": "/home/dev/wt"}
    assert persisted.repos == {"cloaks": "/home/dev/work/cloaks"}
    assert persisted.max_concurrent_runs == 7
    assert persisted.idle_watchdog_sec == 90
    assert persisted.working_watchdog_sec == 600
    assert persisted.lead_working_watchdog_sec == 7200
    assert persisted.loop_watchdog_count == 3
    assert persisted.stall_watchdog_sec == 180
    assert persisted.stall_auto_interrupt is True

    # 3. `team config set --sync-hub` reports clear error if hub is unreachable
    def broken_update(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(hub, "update_settings", broken_update)
    rc_sync_fail = cli.main(
        ["config", "set", "--max-concurrent-runs", "9", "--sync-hub", "--json"],
        cfg=persisted,
        hub_client=hub,
    )
    assert rc_sync_fail == 1
    sync_err = json.loads(capsys.readouterr().out)
    assert sync_err["error"] == "hub_sync_failed"
    assert sync_err["hub_synced"] is False
    assert load_config(cfg_path).max_concurrent_runs == 9

    # Restore hub.update_settings for subsequent checks
    monkeypatch.undo()
    monkeypatch.setenv("HERDR_TEAM_CONFIG", str(cfg_path))

    # 4. `team config test --json` healthy response
    hc.machines = [{"name": "dev-host-1", "state": "connected"}]
    rc_test_ok = cli.main(
        ["config", "test", "--json"],
        cfg=persisted,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
    )
    assert rc_test_ok == 0
    raw_test_ok = capsys.readouterr().out
    assert bd_secret not in raw_test_ok
    assert hub_secret not in raw_test_ok
    test_ok = json.loads(raw_test_ok)
    assert test_ok["ok"] is True
    assert test_ok["config_path"] == str(cfg_path)
    assert test_ok["bd"]["ok"] is True
    assert test_ok["hub"]["ok"] is True
    assert test_ok["hub"]["settings"]["max_concurrent_runs"] == 7
    assert test_ok["machines"]["ok"] is True
    assert test_ok["machines"]["items"] == [{"id": "dev-host-1-core", "name": "dev-host-1", "state": "connected"}]

    # 5. `team config test --json` degraded partial outages report cleanly individually
    class FailingBd:
        def get_context(self) -> dict[str, Any]:
            raise httpx.ConnectError("bd serve unreachable")

    hc.machine_rc = 1
    rc_test_degraded = cli.main(
        ["config", "test", "--json"],
        cfg=persisted,
        hub_client=hub,
        bd_client=FailingBd(),  # type: ignore[arg-type]
        hc_runner=hc,
    )
    assert rc_test_degraded == 1
    raw_degraded = capsys.readouterr().out
    assert bd_secret not in raw_degraded
    assert hub_secret not in raw_degraded
    degraded = json.loads(raw_degraded)
    assert degraded["ok"] is False
    assert degraded["bd"]["ok"] is False
    assert "bd serve unreachable" in degraded["bd"]["error"]
    assert degraded["hub"]["ok"] is True
    assert degraded["machines"]["ok"] is False
    assert "hc machine ls failed" in degraded["machines"]["error"]


def test_reconcile_runs_sets_local_machine_when_remote_machines_present(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = TeamConfig(
        default_machine="dev-host-1",
        hub_machine="dev-host-1",
        agents_dir=str(AGENTS_DIR),
        teams_dir=str(TEAMS_DIR),
    )
    app = create_app(
        db_path=tmp_path / "reconcile_local.db",
        hub_token=HUB_TOKEN,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            # Create a local run and a remote dev-host-1 run using canonical core IDs
            local_run = hub.create_run_intent(
                "", "michael", "core:laptop-core-1", terminal="core:laptop-core-1/t10", is_temp=False
            )
            hub.update_run(local_run["id"], status="running")
            remote_run = hub.create_run_intent(
                "", "coder", "core:dev-host-1-core", terminal="core:dev-host-1-core/t20", is_temp=True
            )
            hub.update_run(remote_run["id"], status="running")

            # Simulate hc ls on laptop (local-dev): no local_machine/labels, machines includes dev-host-1
            laptop_hc = RealisticHcRunner(
                terminals=[
                    {"address": "t10", "state": "finished", "exit_code": 0},
                    {"address": "dev-host-1/t20", "state": "live", "status": "idle"},
                ],
                machines=[{"id": "dev-host-1-core", "name": "dev-host-1", "state": "connected"}],
                core_id="laptop-core-1",
                core_name="local-dev",
            )

            rc = cli.main(
                ["reconcile", "--json"],
                cfg=cfg,
                hub_client=hub,
                hc_runner=laptop_hc,
            )
            assert rc == 0
            rec_out = json.loads(capsys.readouterr().out)
            assert rec_out["local_machine"] == "core:laptop-core-1"
            assert rec_out["visible_machines"] == ["core:dev-host-1-core", "core:laptop-core-1"]
            assert [r["id"] for r in rec_out["exited_unreported"]] == [local_run["id"]]
            assert hub.get_run(local_run["id"])["status"] == "exited_unreported"
            assert hub.get_run(remote_run["id"])["status"] == "running"

            # When running directly on dev-host-1 (hc server status reports dev-host-1-core)
            hub_host_hc = RealisticHcRunner(
                terminals=[
                    {"address": "t20", "state": "live", "status": "idle"},
                ],
                machines=[{"id": "laptop-core-1", "name": "local-dev", "state": "connected"}],
                core_id="dev-host-1-core",
                core_name="dev-host-1",
            )

            rec_hub = cli.reconcile_runs(hub_client=hub, hc_runner=hub_host_hc, cfg=cfg)
            assert rec_hub["local_machine"] == "core:dev-host-1-core"
            assert rec_hub["visible_machines"] == ["core:dev-host-1-core", "core:laptop-core-1"]
            assert hub.get_run(remote_run["id"])["status"] == "running"
    finally:
        app.state.store.close()
