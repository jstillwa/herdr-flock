"""Tests for inline ephemeral temp worker spawning via CLI flags and --profile-markdown."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from herdr_team import cli
from herdr_team.agents import AgentProfile
from herdr_team.config import TeamConfig
from herdr_team.hub_client import HubClient
from herdr_team.hub_server import create_app
from tests._asgi import SyncASGITransport
from tests._spawn_fixtures import FakeBeadsClient, ScriptedHcRunner, _init_git_repo

HUB_TOKEN = "inline-temp-token-1234"


@pytest.fixture
def inline_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("TEAM_IS_TEMP", raising=False)
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    monkeypatch.delenv("TEAM_RUN_ID", raising=False)
    monkeypatch.delenv("TEAM_AGENT_NAME", raising=False)
    monkeypatch.delenv("TEAM_LEAD_ADDR", raising=False)

    repo_dir = tmp_path / "repo"
    _init_git_repo(repo_dir)
    wt_root = tmp_path / "worktrees"
    empty_agents_dir = tmp_path / "empty-agents"
    empty_agents_dir.mkdir(parents=True, exist_ok=True)
    user_agents_dir = tmp_path / ".config" / "herdr-team" / "agents"
    user_agents_dir.mkdir(parents=True, exist_ok=True)
    teams_dir = tmp_path / "teams"
    teams_dir.mkdir(parents=True, exist_ok=True)

    cfg = TeamConfig(
        default_machine="local",
        hub_machine="local",
        worktree_root=str(wt_root),
        default_repo=str(repo_dir),
        agents_dir=str(user_agents_dir),
        teams_dir=str(teams_dir),
        max_concurrent_runs=4,
    )
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hub_machine="local",
        teams_dir=teams_dir,
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    hub = HubClient("http://testserver", HUB_TOKEN, transport=transport)
    bd = FakeBeadsClient(
        {
            "bd-10": {"title": "Audit auth flow", "description": "Check session cookies"},
            "bd-11": {"title": "Audit auth cookies", "description": "Check cookie flags"},
        }
    )
    hc = ScriptedHcRunner()

    try:
        yield {
            "tmp_path": tmp_path,
            "repo_dir": repo_dir,
            "empty_agents_dir": empty_agents_dir,
            "user_agents_dir": user_agents_dir,
            "cfg": cfg,
            "hub": hub,
            "bd": bd,
            "hc": hc,
        }
    finally:
        hub.close()
        app.state.store.close()


def test_cli_spawn_profile_markdown_ephemeral_leaves_agents_dir_untouched(
    inline_env: dict[str, object],
    capsys: pytest.CaptureFixture[str],
) -> None:
    env = inline_env
    repo_dir: Path = env["repo_dir"]  # type: ignore[assignment]
    empty_agents_dir: Path = env["empty_agents_dir"]  # type: ignore[assignment]
    user_agents_dir: Path = env["user_agents_dir"]  # type: ignore[assignment]
    hc: ScriptedHcRunner = env["hc"]  # type: ignore[assignment]

    md = (
        "---\n"
        "slug: my-temp\n"
        'name: "Security Auditor"\n'
        "harness: codex\n"
        "model: gpt-5.3-codex\n"
        "role: Auditor\n"
        "thinking: high\n"
        "bypass_permissions: true\n"
        "extra_args:\n"
        '  - "--color"\n'
        '  - "never"\n'
        "---\n\n"
        "Audit the authentication flow and report findings.\n"
    )

    rc = cli.main(
        [
            "spawn",
            "my-temp",
            "--profile-markdown",
            md,
            "--on",
            "local",
            "--repo",
            str(repo_dir),
            "--lead",
            "local/lead-1",
            "--parent",
            "local/lead-1",
            "--project",
            "demo",
            "--no-worktree",
            "--json",
        ],
        cfg=env["cfg"],  # type: ignore[arg-type]
        hub_client=env["hub"],  # type: ignore[arg-type]
        bd_client=env["bd"],  # type: ignore[arg-type]
        hc_runner=hc,
        agent_dirs=[empty_agents_dir, user_agents_dir],
    )
    assert rc == 0

    out = json.loads(capsys.readouterr().out)
    assert out["terminal"] == "core:local-core-1/t1"
    assert out["run"]["agent"] == "my-temp"
    assert out["run"]["project"] == "demo"
    assert out["run"]["is_temp"] is True

    hc_run_calls = [c for c in hc.calls if len(c) > 1 and c[1] == "run"]
    assert len(hc_run_calls) == 1
    hc_call = hc_run_calls[0]
    assert "team.temp=1" in hc_call
    assert "team.agent=my-temp" in hc_call
    assert "team.parent=core:local-core-1/lead-1" in hc_call
    assert "team.project=demo" in hc_call
    assert "team.title=Security Auditor" in hc_call

    sep = hc_call.index("--")
    harness_argv = hc_call[sep + 1 :]
    assert harness_argv[0] == "codex"
    assert "-m" in harness_argv
    assert harness_argv[harness_argv.index("-m") + 1] == "gpt-5.3-codex"
    assert 'model_reasoning_effort="high"' in harness_argv
    assert "--dangerously-bypass-approvals-and-sandbox" in harness_argv
    assert "--color" in harness_argv
    assert "never" in harness_argv
    assert any("Audit the authentication flow and report findings." in a for a in harness_argv)

    # Zero agent files written anywhere.
    assert list(empty_agents_dir.iterdir()) == []
    assert list(user_agents_dir.iterdir()) == []


def test_cli_spawn_inline_flags_ephemeral(
    inline_env: dict[str, object],
    capsys: pytest.CaptureFixture[str],
) -> None:
    env = inline_env
    repo_dir: Path = env["repo_dir"]  # type: ignore[assignment]
    empty_agents_dir: Path = env["empty_agents_dir"]  # type: ignore[assignment]
    user_agents_dir: Path = env["user_agents_dir"]  # type: ignore[assignment]
    hc: ScriptedHcRunner = env["hc"]  # type: ignore[assignment]

    rc = cli.main(
        [
            "spawn",
            "temp-auditor",
            "--harness",
            "codex",
            "--model",
            "gpt-5.3-codex",
            "--role",
            "Auditor",
            "--thinking",
            "high",
            "--display-name",
            "Security Auditor",
            "--system-prompt",
            "Focus on token validation.",
            "--bypass-permissions",
            "--on",
            "local",
            "--repo",
            str(repo_dir),
            "--lead",
            "local/lead-1",
            "--parent",
            "local/lead-1",
            "--project",
            "demo",
            "--no-worktree",
            "--json",
        ],
        cfg=env["cfg"],  # type: ignore[arg-type]
        hub_client=env["hub"],  # type: ignore[arg-type]
        bd_client=env["bd"],  # type: ignore[arg-type]
        hc_runner=hc,
        agent_dirs=[empty_agents_dir, user_agents_dir],
    )
    assert rc == 0

    out = json.loads(capsys.readouterr().out)
    assert out["terminal"] == "core:local-core-1/t1"
    assert out["run"]["agent"] == "temp-auditor"

    hc_run_calls = [c for c in hc.calls if len(c) > 1 and c[1] == "run"]
    assert len(hc_run_calls) == 1
    hc_call = hc_run_calls[0]
    assert "team.title=Security Auditor" in hc_call
    assert "team.temp=1" in hc_call
    assert "team.parent=core:local-core-1/lead-1" in hc_call

    sep = hc_call.index("--")
    harness_argv = hc_call[sep + 1 :]
    assert harness_argv[0] == "codex"
    assert harness_argv[harness_argv.index("-m") + 1] == "gpt-5.3-codex"
    assert 'model_reasoning_effort="high"' in harness_argv
    assert "--dangerously-bypass-approvals-and-sandbox" in harness_argv
    assert any("Focus on token validation." in a for a in harness_argv)

    assert list(empty_agents_dir.iterdir()) == []
    assert list(user_agents_dir.iterdir()) == []


def test_cli_spawn_inline_error_cases_exit_2(
    inline_env: dict[str, object],
    capsys: pytest.CaptureFixture[str],
) -> None:
    env = inline_env
    repo_dir: Path = env["repo_dir"]  # type: ignore[assignment]
    hc: ScriptedHcRunner = env["hc"]  # type: ignore[assignment]

    # 1. Slug mismatch in --profile-markdown
    bad_slug_md = "---\nslug: other-slug\nharness: claude\nmodel: sonnet\nrole: Temp\n---\n"
    rc_mismatch = cli.main(
        [
            "spawn",
            "my-temp",
            "--profile-markdown",
            bad_slug_md,
            "--on",
            "local",
            "--repo",
            str(repo_dir),
            "--json",
        ],
        cfg=env["cfg"],  # type: ignore[arg-type]
        hub_client=env["hub"],  # type: ignore[arg-type]
        bd_client=env["bd"],  # type: ignore[arg-type]
        hc_runner=hc,
        agent_dirs=[env["empty_agents_dir"]],  # type: ignore[list-item]
    )
    assert rc_mismatch == 2
    err_mismatch = json.loads(capsys.readouterr().out)
    assert err_mismatch["error"] == "inline_slug_mismatch"

    # 2. Invalid markdown in --profile-markdown
    rc_invalid_md = cli.main(
        [
            "spawn",
            "my-temp",
            "--profile-markdown",
            "not frontmatter",
            "--on",
            "local",
            "--repo",
            str(repo_dir),
            "--json",
        ],
        cfg=env["cfg"],  # type: ignore[arg-type]
        hub_client=env["hub"],  # type: ignore[arg-type]
        bd_client=env["bd"],  # type: ignore[arg-type]
        hc_runner=hc,
        agent_dirs=[env["empty_agents_dir"]],  # type: ignore[list-item]
    )
    assert rc_invalid_md == 2
    err_invalid_md = json.loads(capsys.readouterr().out)
    assert err_invalid_md["error"] == "invalid_inline_profile"

    # 3. Missing --model with --harness
    rc_missing_model = cli.main(
        [
            "spawn",
            "my-temp",
            "--harness",
            "codex",
            "--on",
            "local",
            "--repo",
            str(repo_dir),
            "--json",
        ],
        cfg=env["cfg"],  # type: ignore[arg-type]
        hub_client=env["hub"],  # type: ignore[arg-type]
        bd_client=env["bd"],  # type: ignore[arg-type]
        hc_runner=hc,
        agent_dirs=[env["empty_agents_dir"]],  # type: ignore[list-item]
    )
    assert rc_missing_model == 2
    err_missing_model = json.loads(capsys.readouterr().out)
    assert err_missing_model["error"] == "missing_model"

    assert [c for c in hc.calls if len(c) > 1 and c[1] == "run"] == []


def test_spawn_worker_inline_profile_bypass_override_and_default_title(
    inline_env: dict[str, object],
) -> None:
    env = inline_env
    hc: ScriptedHcRunner = env["hc"]  # type: ignore[assignment]
    profile = AgentProfile(
        name="plain-temp",
        slug="plain-temp",
        display_name="plain-temp",
        harness="claude",
        model="sonnet",
        role="Temp",
        bypass_permissions=False,
        body="Check logs.",
    )
    res = cli.spawn_worker(
        agent="plain-temp",
        cfg=env["cfg"],  # type: ignore[arg-type]
        hub_client=env["hub"],  # type: ignore[arg-type]
        bd_client=env["bd"],  # type: ignore[arg-type]
        on="local",
        repo=str(env["repo_dir"]),
        no_worktree=True,
        bypass_permissions=True,
        inline_profile=profile,
        hc_runner=hc,
        agent_dirs=[env["empty_agents_dir"]],  # type: ignore[list-item]
    )
    assert res["terminal"] == "core:local-core-1/t1"
    hc_call = next(c for c in hc.calls if len(c) > 1 and c[1] == "run")
    assert "--dangerously-skip-permissions" in hc_call
    # When display_name == slug, team.title is not unnecessarily stamped.
    assert not any(arg.startswith("team.title=") for arg in hc_call)


def test_cli_main_spawn_honors_monkeypatched_spawn_worker(
    inline_env: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env = inline_env
    captured: list[dict[str, object]] = []

    def _fake_spawn_worker(**kwargs: object) -> dict[str, object]:
        captured.append(dict(kwargs))
        return {"terminal": "local/patched-1", "agent": kwargs["agent"]}

    monkeypatch.setattr("herdr_team.commands.spawn.spawn_worker", _fake_spawn_worker)
    rc = cli.main(
        [
            "spawn",
            "coder",
            "bd-patch-1",
            "--on",
            "local",
            "--repo",
            str(env["repo_dir"]),
            "--json",
        ],
        cfg=env["cfg"],  # type: ignore[arg-type]
        hub_client=env["hub"],  # type: ignore[arg-type]
        bd_client=env["bd"],  # type: ignore[arg-type]
        hc_runner=env["hc"],  # type: ignore[arg-type]
        agent_dirs=[env["empty_agents_dir"]],  # type: ignore[list-item]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {"terminal": "local/patched-1", "agent": "coder"}
    assert len(captured) == 1
    assert captured[0]["agent"] == "coder"
    assert captured[0]["bead_id"] == "bd-patch-1"


def test_cli_spawn_inline_and_profile_markdown_keep_worktree_reaches_run(
    inline_env: dict[str, object],
    capsys: pytest.CaptureFixture[str],
) -> None:
    env = inline_env
    repo_dir: Path = env["repo_dir"]  # type: ignore[assignment]
    hc: ScriptedHcRunner = env["hc"]  # type: ignore[assignment]
    hub: HubClient = env["hub"]  # type: ignore[assignment]
    bd: FakeBeadsClient = env["bd"]  # type: ignore[assignment]
    empty_agents: Path = env["empty_agents_dir"]  # type: ignore[assignment]
    user_agents: Path = env["user_agents_dir"]  # type: ignore[assignment]

    md_always = (
        "---\n"
        "slug: temp-always\n"
        "harness: claude\n"
        "model: sonnet\n"
        "role: Temp\n"
        "keep_worktree: always\n"
        "---\n\n"
        "Keep clean worktrees.\n"
    )
    rc_md = cli.main(
        [
            "spawn",
            "temp-always",
            "--profile-markdown",
            md_always,
            "--on",
            "local",
            "--repo",
            str(repo_dir),
            "--no-worktree",
            "--json",
        ],
        cfg=env["cfg"],  # type: ignore[arg-type]
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[empty_agents, user_agents],
    )
    assert rc_md == 0
    out_md = json.loads(capsys.readouterr().out)
    assert out_md["run"]["keep_worktree"] == "always"

    rc_md_override = cli.main(
        [
            "spawn",
            "temp-always",
            "--profile-markdown",
            md_always,
            "--keep-worktree",
            "on_dirty",
            "--on",
            "local",
            "--repo",
            str(repo_dir),
            "--no-worktree",
            "--json",
        ],
        cfg=env["cfg"],  # type: ignore[arg-type]
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[empty_agents, user_agents],
    )
    assert rc_md_override == 0
    out_md_override = json.loads(capsys.readouterr().out)
    assert out_md_override["run"]["keep_worktree"] == "on_dirty"

    rc_inline = cli.main(
        [
            "spawn",
            "temp-inline-always",
            "--harness",
            "claude",
            "--model",
            "sonnet",
            "--keep-worktree",
            "always",
            "--on",
            "local",
            "--repo",
            str(repo_dir),
            "--no-worktree",
            "--json",
        ],
        cfg=env["cfg"],  # type: ignore[arg-type]
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[empty_agents, user_agents],
    )
    assert rc_inline == 0
    out_inline = json.loads(capsys.readouterr().out)
    assert out_inline["run"]["keep_worktree"] == "always"


def test_spawn_worker_on_bead_omits_bare_role_team_title_unless_explicit(
    inline_env: dict[str, object],
) -> None:
    env = inline_env
    hc: ScriptedHcRunner = env["hc"]  # type: ignore[assignment]
    profile = AgentProfile(
        name="Implementer",
        slug="implementer",
        display_name="Implementer",
        harness="claude",
        model="sonnet",
        role="Implementer",
        bypass_permissions=False,
        body="Implement the bead.",
    )

    res_default = cli.spawn_worker(
        agent="implementer",
        bead_id="bd-10",
        cfg=env["cfg"],  # type: ignore[arg-type]
        hub_client=env["hub"],  # type: ignore[arg-type]
        bd_client=env["bd"],  # type: ignore[arg-type]
        on="local",
        repo=str(env["repo_dir"]),
        no_worktree=True,
        inline_profile=profile,
        hc_runner=hc,
        agent_dirs=[env["empty_agents_dir"]],  # type: ignore[list-item]
    )
    assert res_default["terminal"] == "core:local-core-1/t1"
    run_calls = [c for c in hc.calls if len(c) > 1 and c[1] == "run"]
    assert "--name" in run_calls[0]
    assert run_calls[0][run_calls[0].index("--name") + 1] == "implementer-bd-10"
    assert not any(arg.startswith("team.title=") for arg in run_calls[0])

    cli.spawn_worker(
        agent="implementer",
        bead_id="bd-11",
        title="Audit Auth Cookies",
        cfg=env["cfg"],  # type: ignore[arg-type]
        hub_client=env["hub"],  # type: ignore[arg-type]
        bd_client=env["bd"],  # type: ignore[arg-type]
        on="local",
        repo=str(env["repo_dir"]),
        no_worktree=True,
        inline_profile=profile,
        hc_runner=hc,
        agent_dirs=[env["empty_agents_dir"]],  # type: ignore[list-item]
    )
    run_calls_after = [c for c in hc.calls if len(c) > 1 and c[1] == "run"]
    assert "team.title=Audit Auth Cookies" in run_calls_after[-1]
