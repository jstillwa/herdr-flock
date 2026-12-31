"""Regression tests for herdr-p0p.10: target-host path validation, parse error CLI boundary, and config parity."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from herdr_team import cli
from herdr_team.agents import (
    FileParseError,
    list_agents,
    load_agent,
    parse_agent_markdown,
    parse_roomodes_yaml,
)
from herdr_team.config import TeamConfig, apply_env_overrides, load_config, save_config
from herdr_team.hub_client import HubClient
from herdr_team.hub_server import create_app
from herdr_team.teams import list_teams, load_team, parse_team_yaml
from herdr_team.worktrees import create_worktree, ensure_repo_dir, resolve_target_path
from tests._asgi import SyncASGITransport
from tests._hc_fixtures import RealisticHcRunner
from tests._spawn_fixtures import (
    AGENTS_DIR,
    TEAMS_DIR,
    FakeBeadsClient,
    _init_git_repo,
)


def _make_hub(tmp_path: Path) -> HubClient:
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token="test-token-p0p10",
        hub_machine="local",
        agents_dir=AGENTS_DIR,
        teams_dir=TEAMS_DIR,
        max_concurrent_runs=8,
        start_scheduler=False,
    )
    return HubClient(
        "http://testserver",
        "test-token-p0p10",
        transport=SyncASGITransport(app),
    )


def test_remote_users_path_accepted_on_remote_mac_and_existing_linux_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    hc = RealisticHcRunner(
        machines=[{"id": "mac-box-core", "name": "mac-box", "state": "connected"}],
    )

    # 1. Remote Mac accepts missing /Users/... path and creates it on target host
    hc.remote_os = "Darwin"
    hc.existing_remote_dirs = set()
    ok_mac, created_mac, err_mac = ensure_repo_dir("/Users/alice/work/proj", machine="mac-box", runner=hc)
    assert ok_mac is True
    assert created_mac is True
    assert err_mac == ""
    assert ["hc", "exec", "--on", "mac-box", "--", "uname", "-s"] in hc.calls
    assert ["hc", "exec", "--on", "mac-box", "--", "mkdir", "-p", "/Users/alice/work/proj"] in hc.calls

    # 2. Remote Mac rejects missing /home/... path without mkdir
    hc.calls.clear()
    ok_bad_mac, created_bad_mac, err_bad_mac = ensure_repo_dir("/home/alice/proj", machine="mac-box", runner=hc)
    assert ok_bad_mac is False
    assert created_bad_mac is False
    assert "looks like a Linux path, not a macOS path on mac-box" in err_bad_mac
    assert not any("mkdir" in c for c in hc.calls)

    # 3. Remote Linux allows an already-existing /Users/... path (checked via test -d on target)
    hc.remote_os = "Linux"
    hc.existing_remote_dirs = {"/Users/mounted/repo"}
    hc.calls.clear()
    ok_exist, created_exist, err_exist = ensure_repo_dir("/Users/mounted/repo", machine="mac-box", runner=hc)
    assert ok_exist is True
    assert created_exist is False
    assert err_exist == ""


def test_remote_tilde_and_relative_worktree_root_expanded_on_target_for_mkdir_and_git(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("TEAM_IS_TEMP", raising=False)
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)

    # 1. Default TeamConfig().worktree_root is "~/.herdr/worktrees": spawn on remote expands "~" on target host
    hub = _make_hub(tmp_path)
    bd = FakeBeadsClient({"bd-rem1": {"title": "Remote tilde wt"}})
    hc = RealisticHcRunner(
        machines=[{"id": "dev-host-1-core", "name": "dev-host-1", "state": "connected"}],
    )
    hc.remote_os = "Linux"
    hc.remote_home = "/home/remote-user"
    hc.remote_cwd = "/home/remote-user/src"

    def remote_exec(argv: list[str]) -> subprocess.CompletedProcess[str]:
        inner = argv[argv.index("--") + 1 :] if "--" in argv else []
        if inner == ["uname", "-s"]:
            return subprocess.CompletedProcess(argv, 0, stdout="Linux\n", stderr="")
        if len(inner) >= 4 and inner[0] == "python3" and inner[1] == "-c" and "expanduser" in inner[2]:
            # Execute the real snippet with a remote HOME/cwd to verify target expansion
            import os as _os

            env = dict(_os.environ, HOME="/home/remote-user")
            raw_arg = inner[3]
            if raw_arg == "~":
                resolved = "/home/remote-user"
            elif raw_arg.startswith("~/"):
                resolved = f"/home/remote-user/{raw_arg[2:]}"
            elif raw_arg.startswith("/"):
                resolved = raw_arg
            else:
                resolved = f"/home/remote-user/src/{raw_arg}"
            del env
            return subprocess.CompletedProcess(argv, 0, stdout=f"{resolved}\n", stderr="")
        if inner[:2] == ["git", "-C"] and "rev-parse" in inner:
            return subprocess.CompletedProcess(argv, 0, stdout="true\n", stderr="")
        if inner[:2] == ["git", "-C"] and "ls-tree" in inner:
            return subprocess.CompletedProcess(argv, 0, stdout="README.md\n", stderr="")
        if inner == ["git", "rev-parse", "HEAD"]:
            return subprocess.CompletedProcess(argv, 0, stdout="abc1234\n", stderr="")
        if inner == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return subprocess.CompletedProcess(argv, 0, stdout="main\n", stderr="")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    hc.exec_handler = remote_exec

    cfg = TeamConfig(
        default_machine="dev-host-1",
        worktree_root="~/.herdr/worktrees",
        agents_dir=str(AGENTS_DIR),
        teams_dir=str(TEAMS_DIR),
    )
    rc = cli.main(
        ["spawn", "coder", "bd-rem1", "--on", "dev-host-1", "--repo", "/home/remote-user/myrepo", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    wt_path = out["run"]["worktree"]
    assert wt_path.startswith("/home/remote-user/.herdr/worktrees/myrepo/bd-rem1--")
    assert "~" not in wt_path

    mkdir_calls = [c for c in hc.calls if "--" in c and c[c.index("--") + 1 : c.index("--") + 3] == ["mkdir", "-p"]]
    assert any(c[-1] == "/home/remote-user/.herdr/worktrees/myrepo" for c in mkdir_calls)
    git_wt_call = next(
        c for c in hc.calls if "--" in c and c[c.index("--") + 1 : c.index("--") + 4] == ["git", "worktree", "add"]
    )
    assert git_wt_call[-2] == wt_path
    assert git_wt_call[-2].startswith("/")

    # 2. Local relative worktree_root resolves against caller cwd, NOT inside git repo cwd
    repo_dir = tmp_path / "repo"
    _init_git_repo(repo_dir)
    rel_base = tmp_path / "caller-cwd"
    rel_base.mkdir()
    monkeypatch.chdir(rel_base)

    wt_rel = create_worktree(str(repo_dir), "relative-wts", "bd-rel1", "run123456")
    expected_prefix = str((rel_base / "relative-wts" / "repo").resolve())
    # Compare normalized paths (handles /private/var symlink on macOS)
    assert Path(wt_rel["worktree"]).resolve().is_relative_to(Path(expected_prefix))
    assert os.path.isabs(wt_rel["worktree"])
    assert not (repo_dir / "relative-wts").exists()
    assert Path(wt_rel["worktree"]).is_dir()

    # 3. Direct resolve_target_path on remote rejects unresolved/non-absolute output
    bad_hc = RealisticHcRunner(machines=[{"id": "dev-host-1-core", "name": "dev-host-1", "state": "connected"}])
    bad_hc.exec_handler = lambda argv: subprocess.CompletedProcess(argv, 0, stdout="still-relative\n", stderr="")
    with pytest.raises(Exception, match="Failed to resolve absolute path"):
        resolve_target_path("~/wt", machine="dev-host-1", runner=bad_hc)
    hub.close()


def test_parse_errors_stay_inside_cli_boundary_with_file_path_and_json_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))

    # 1. Malformed TOML config -> CliError JSON on stdout in --json mode with file path
    bad_toml = tmp_path / "broken-config.toml"
    bad_toml.write_text('bd_url = "http://127.0.0.1:8420"\n[broken\n', encoding="utf-8")

    rc_toml = cli.main(["config", "show", "--json"], config_path=bad_toml)
    assert rc_toml == 1
    captured = capsys.readouterr()
    assert captured.err == ""
    err_toml = json.loads(captured.out)
    assert err_toml["error"] == "parse_error"
    assert err_toml["path"] == str(bad_toml)
    assert str(bad_toml) in err_toml["detail"]

    # 2. Malformed TOML without --json -> JSON error on stderr, exit 1
    rc_toml_plain = cli.main(["config", "show"], config_path=bad_toml)
    assert rc_toml_plain == 1
    plain_cap = capsys.readouterr()
    assert plain_cap.out == ""
    err_plain = json.loads(plain_cap.err)
    assert err_plain["error"] == "parse_error"
    assert err_plain["path"] == str(bad_toml)

    # 3. Malformed YAML in agent markdown -> normalized FileParseError and JSON error with path
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    good_agent = agents_dir / "coder.md"
    good_agent.write_text(
        "---\nslug: coder\nname: Coder\nharness: claude\nmodel: sonnet\nrole: Coder\n---\n\nWork.\n",
        encoding="utf-8",
    )
    bad_agent = agents_dir / "broken-agent.md"
    bad_agent.write_text("---\nslug: broken-agent\nname: [unclosed\n---\n\nBody.\n", encoding="utf-8")

    with pytest.raises(FileParseError) as exc_agent:
        load_agent("broken-agent", search_dirs=[agents_dir])
    assert exc_agent.value.path == str(bad_agent)
    assert str(bad_agent) in str(exc_agent.value)

    rc_agent_show = cli.main(
        ["agents", "show", "broken-agent", "--json"],
        cfg=TeamConfig(agents_dir=str(agents_dir)),
        agent_dirs=[agents_dir],
    )
    assert rc_agent_show == 1
    agent_err = json.loads(capsys.readouterr().out)
    assert agent_err["error"] == "parse_error"
    assert agent_err["path"] == str(bad_agent)
    assert str(bad_agent) in agent_err["detail"]

    # Listing agents skips the malformed entry and records diagnostics without crashing
    diags: list[dict[str, str]] = []
    listed = list_agents(search_dirs=[agents_dir], diagnostics=diags)
    assert [p.slug for p in listed] == ["coder"]
    assert len(diags) == 1
    assert diags[0]["kind"] == "malformed"
    assert diags[0]["path"] == str(bad_agent)

    rc_agent_list = cli.main(
        ["agents", "list", "--json"],
        cfg=TeamConfig(agents_dir=str(agents_dir)),
        agent_dirs=[agents_dir],
    )
    assert rc_agent_list == 0
    assert [item["slug"] for item in json.loads(capsys.readouterr().out)] == ["coder"]

    # 4. Malformed YAML in team preset -> FileParseError & JSON error with path; list_teams skips with diagnostics
    teams_dir = tmp_path / "teams"
    teams_dir.mkdir()
    good_team = teams_dir / "good.yaml"
    good_team.write_text(
        "slug: good\nname: Good\nmembers:\n  - agent: coder\n",
        encoding="utf-8",
    )
    bad_team = teams_dir / "bad-team.yaml"
    bad_team.write_text("slug: bad-team\nmembers:\n  - agent: [broken\n", encoding="utf-8")

    with pytest.raises(FileParseError) as exc_team:
        load_team("bad-team", search_dirs=[teams_dir])
    assert exc_team.value.path == str(bad_team)

    rc_team_show = cli.main(
        ["teams", "show", "bad-team", "--json"],
        cfg=TeamConfig(teams_dir=str(teams_dir)),
        team_dirs=[teams_dir],
    )
    assert rc_team_show == 1
    team_err = json.loads(capsys.readouterr().out)
    assert team_err["error"] == "parse_error"
    assert team_err["path"] == str(bad_team)

    team_diags: list[dict[str, str]] = []
    listed_teams = list_teams(search_dirs=[teams_dir], diagnostics=team_diags)
    assert [t.slug for t in listed_teams] == ["good"]
    assert len(team_diags) == 1
    assert team_diags[0]["kind"] == "malformed"
    assert team_diags[0]["path"] == str(bad_team)

    # 5. Launching a team with only valid members succeeds even when an unrelated broken agent exists in agents_dir
    hub = _make_hub(tmp_path)
    bd = FakeBeadsClient()
    hc = RealisticHcRunner()
    repo_dir = tmp_path / "launch-repo"
    repo_dir.mkdir()
    rc_launch = cli.main(
        ["teams", "launch", "good", "--repo", str(repo_dir), "--json"],
        cfg=TeamConfig(agents_dir=str(agents_dir), teams_dir=str(teams_dir)),
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[agents_dir],
        team_dirs=[teams_dir],
    )
    assert rc_launch == 0
    capsys.readouterr()

    # 6. Malformed roomodes YAML -> FileParseError with source path
    bad_roomodes = tmp_path / "broken.roomodes"
    bad_roomodes.write_text("customModes:\n  - slug: [bad\n", encoding="utf-8")
    with pytest.raises(FileParseError) as exc_rm:
        parse_roomodes_yaml(bad_roomodes.read_text(encoding="utf-8"), source_path=bad_roomodes)
    assert exc_rm.value.path == str(bad_roomodes)
    rc_rm = cli.main(["agents", "import-roomodes", str(bad_roomodes)], cfg=TeamConfig(agents_dir=str(agents_dir)))
    assert rc_rm == 1
    rm_err = json.loads(capsys.readouterr().err)
    assert rm_err["error"] == "parse_error"
    assert rm_err["path"] == str(bad_roomodes)

    # 7. parse_team_yaml & parse_agent_markdown normalize yaml.YAMLError directly too
    with pytest.raises(FileParseError):
        parse_team_yaml("slug: [broken")
    with pytest.raises(FileParseError):
        parse_agent_markdown("---\nslug: [broken\n---\n")
    hub.close()


def test_config_set_does_not_persist_env_overlays_and_load_save_share_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg_path = tmp_path / "config.toml"
    monkeypatch.setenv("HERDR_TEAM_CONFIG", str(cfg_path))

    base_cfg = TeamConfig(
        bd_url="http://127.0.0.1:8420",
        hub_url="http://127.0.0.1:8421",
        default_machine="local",
        max_concurrent_runs=4,
    )
    save_config(base_cfg, cfg_path)

    # Apply temporary environment overlays
    monkeypatch.setenv("HERDR_TEAM_BD_URL", "http://10.99.0.1:8420")
    monkeypatch.setenv("HERDR_TEAM_HUB_URL", "http://10.99.0.1:8421")
    monkeypatch.setenv("HERDR_TEAM_DEFAULT_MACHINE", "env-ephemeral-box")
    monkeypatch.setenv("HERDR_TEAM_SUMMARY_MODEL", "env-summary-model")
    monkeypatch.setenv("HERDR_TEAM_SUMMARY_API_KEY_ENV", "ENV_TEMP_KEY")

    # `config show` reflects runtime env overlays
    assert cli.main(["config", "show", "--json"]) == 0
    show_out = json.loads(capsys.readouterr().out)
    assert show_out["hub_url"] == "http://10.99.0.1:8421"
    assert show_out["default_machine"] == "env-ephemeral-box"
    assert show_out["summary"]["model"] == "env-summary-model"

    # `config set` updates ONLY max_concurrent_runs and persists ONLY file-backed values
    assert cli.main(["config", "set", "--max-concurrent-runs", "12", "--json"]) == 0
    set_out = json.loads(capsys.readouterr().out)
    assert set_out["config"]["max_concurrent_runs"] == 12
    assert set_out["config"]["hub_url"] == "http://127.0.0.1:8421"

    file_only = load_config(cfg_path, apply_env=False)
    assert file_only.max_concurrent_runs == 12
    assert file_only.bd_url == "http://127.0.0.1:8420"
    assert file_only.hub_url == "http://127.0.0.1:8421"
    assert file_only.default_machine == "local"
    assert file_only.summary.model == ""
    assert file_only.summary.api_key_env == ""
    raw_toml = cfg_path.read_text(encoding="utf-8")
    assert "10.99.0.1" not in raw_toml
    assert "env-ephemeral-box" not in raw_toml
    assert "env-summary-model" not in raw_toml
    assert "ENV_TEMP_KEY" not in raw_toml

    # When config file does not exist yet, `config set` still must NOT persist env overlays
    fresh_cfg_path = tmp_path / "fresh" / "config.toml"
    monkeypatch.setenv("HERDR_TEAM_CONFIG", str(fresh_cfg_path))
    assert cli.main(["config", "set", "--max-concurrent-runs", "6", "--json"]) == 0
    capsys.readouterr()
    fresh_file_only = load_config(fresh_cfg_path, apply_env=False)
    assert fresh_file_only.max_concurrent_runs == 6
    assert fresh_file_only.hub_url == TeamConfig.hub_url
    assert fresh_file_only.default_machine == TeamConfig.default_machine
    assert fresh_file_only.summary.model == ""

    # apply_env_overrides does not mutate input config
    assert apply_env_overrides(fresh_file_only).hub_url == "http://10.99.0.1:8421"
    assert fresh_file_only.hub_url == TeamConfig.hub_url

    # Load and save share domain validation (including max_concurrent_runs > 64, invalid URL, empty table key/val)
    bad_concurrency = tmp_path / "bad_conc.toml"
    bad_concurrency.write_text("max_concurrent_runs = 65\n", encoding="utf-8")
    with pytest.raises(ValueError, match="between 1 and 64"):
        load_config(bad_concurrency)

    rc_bad_conc = cli.main(["config", "show", "--json"], config_path=bad_concurrency)
    assert rc_bad_conc == 1
    bad_conc_out = json.loads(capsys.readouterr().out)
    assert bad_conc_out["error"] == "parse_error"
    assert bad_conc_out["path"] == str(bad_concurrency)

    bad_url_toml = tmp_path / "bad_url.toml"
    bad_url_toml.write_text('hub_url = "ftp://bad-host"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="HTTP"):
        load_config(bad_url_toml)

    bad_repos_toml = tmp_path / "bad_repos.toml"
    bad_repos_toml.write_text('[repos]\n"" = "/tmp/repo"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="non-empty"):
        load_config(bad_repos_toml)


def test_default_token_path_falls_back_to_local_state_while_preserving_overrides(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from herdr_team.commands._common import _make_bd_client, _make_hub_client
    from herdr_team.config import config_to_dict, read_token

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("HERDR_TEAM_HUB_TOKEN_FILE", raising=False)
    monkeypatch.delenv("HERDR_TEAM_BD_TOKEN_FILE", raising=False)

    state_dir = tmp_path / ".local" / "state" / "herdr-team"
    state_dir.mkdir(parents=True)
    state_hub = state_dir / "hub-token"
    state_bd = state_dir / "bd-token"
    state_hub.write_text("STATE_HUB_TOK\n", encoding="utf-8")
    state_bd.write_text("STATE_BD_TOK\n", encoding="utf-8")

    # 1. Bare-default TeamConfig() with tokens only in ~/.local/state/herdr-team/
    bare = TeamConfig()
    assert read_token(bare.hub_token_file) == "STATE_HUB_TOK"
    assert read_token(bare.bd_token_file) == "STATE_BD_TOK"
    bare_dict = config_to_dict(bare)
    assert bare_dict["hub_token_loaded"] is True
    assert bare_dict["bd_token_loaded"] is True

    hub_client = _make_hub_client(bare)
    bd_client = _make_bd_client(bare)
    try:
        assert hub_client._transport._client.headers["Authorization"] == "Bearer STATE_HUB_TOK"
        assert bd_client._client.headers["Authorization"] == "Bearer STATE_BD_TOK"
    finally:
        hub_client.close()
        bd_client.close()

    # 2. Missing config.toml (env-only repro: HERDR_TEAM_CONFIG=/tmp/nonexistent.toml)
    missing_toml = tmp_path / "nonexistent.toml"
    loaded_missing = load_config(missing_toml)
    assert loaded_missing.hub_token_file == "~/.local/state/herdr-team/hub-token"
    assert loaded_missing.bd_token_file == "~/.local/state/herdr-team/bd-token"
    assert read_token(loaded_missing.hub_token_file) == "STATE_HUB_TOK"
    assert read_token(loaded_missing.bd_token_file) == "STATE_BD_TOK"

    # 3. Explicit config.toml override remains authoritative (both existing and missing custom paths)
    custom_hub = tmp_path / "custom-hub-token"
    custom_hub.write_text("CUSTOM_HUB_TOK\n", encoding="utf-8")
    missing_custom_bd = tmp_path / "custom-missing-bd-token"
    override_toml = tmp_path / "override.toml"
    override_toml.write_text(
        f'hub_token_file = "{custom_hub}"\nbd_token_file = "{missing_custom_bd}"\n',
        encoding="utf-8",
    )
    loaded_override = load_config(override_toml)
    assert loaded_override.hub_token_file == str(custom_hub)
    assert loaded_override.bd_token_file == str(missing_custom_bd)
    assert read_token(loaded_override.hub_token_file) == "CUSTOM_HUB_TOK"
    with pytest.raises(FileNotFoundError, match="custom-missing-bd-token"):
        read_token(loaded_override.bd_token_file)

    # 4. Primary ~/.config/herdr-team/<name> takes precedence over ~/.local/state when both exist
    cfg_dir = tmp_path / ".config" / "herdr-team"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "hub-token").write_text("CONFIG_HUB_TOK\n", encoding="utf-8")
    (cfg_dir / "bd-token").write_text("CONFIG_BD_TOK\n", encoding="utf-8")

    loaded_both = load_config(missing_toml)
    assert loaded_both.hub_token_file == "~/.config/herdr-team/hub-token"
    assert loaded_both.bd_token_file == "~/.config/herdr-team/bd-token"
    assert read_token(loaded_both.hub_token_file) == "CONFIG_HUB_TOK"
    assert read_token(loaded_both.bd_token_file) == "CONFIG_BD_TOK"

    # 5. Neither location present -> FileNotFoundError points at ~/.config default
    (cfg_dir / "hub-token").unlink()
    state_hub.unlink()
    loaded_neither = load_config(missing_toml)
    assert loaded_neither.hub_token_file == "~/.config/herdr-team/hub-token"
    with pytest.raises(FileNotFoundError, match=r"\.config/herdr-team/hub-token"):
        read_token(loaded_neither.hub_token_file)
