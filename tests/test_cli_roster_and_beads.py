"""Integration tests for team launch, persistent reuse, `team assign`, and CLI CRUD/sync."""

from __future__ import annotations

import json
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


def test_cli_agents_and_teams_management_commands(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = TeamConfig(
        agents_dir=str(tmp_path / "agents"),
        teams_dir=str(tmp_path / "teams"),
        hub_token_file=str(tmp_path / "missing-hub-token"),
    )

    # agents list / show
    assert cli.main(["agents", "list", "--json"], cfg=cfg, agent_dirs=[AGENTS_DIR]) == 0
    listed_agents = json.loads(capsys.readouterr().out)
    assert [a["slug"] for a in listed_agents] == ["coder", "orchestrator", "planner", "reviewer"]

    assert cli.main(["agents", "show", "coder", "--json"], cfg=cfg, agent_dirs=[AGENTS_DIR]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["slug"] == "coder"
    assert "system_prompt" in shown

    # agents export-roomodes -> import-roomodes
    roomodes_path = tmp_path / ".roomodes"
    assert (
        cli.main(
            ["agents", "export-roomodes", "--output", str(roomodes_path)],
            cfg=cfg,
            agent_dirs=[AGENTS_DIR],
        )
        == 0
    )
    capsys.readouterr()
    assert roomodes_path.is_file()

    imported_dir = tmp_path / "imported_agents"
    assert (
        cli.main(
            ["agents", "import-roomodes", str(roomodes_path), "--dest", str(imported_dir)],
            cfg=cfg,
        )
        == 0
    )
    imp_out = json.loads(capsys.readouterr().out)
    assert imp_out["imported"] == 4
    assert (imported_dir / "coder.md").is_file()

    # teams save / list / show
    saved_teams_dir = tmp_path / "saved_teams"
    assert (
        cli.main(
            [
                "teams",
                "save",
                "smoke-squad",
                "--name",
                "Smoke Squad",
                "--members",
                "planner:Lead:1:true,coder:Impl:2:false",
                "--mode",
                "lead",
                "--lead",
                "planner",
                "--dir",
                str(saved_teams_dir),
                "--local-only",
                "--json",
            ],
            cfg=cfg,
        )
        == 0
    )
    save_out = json.loads(capsys.readouterr().out)
    assert save_out["team"]["slug"] == "smoke-squad"
    assert save_out["hub_synced"] is False

    assert cli.main(["teams", "list", "--json"], cfg=cfg, team_dirs=[saved_teams_dir]) == 0
    teams_list = json.loads(capsys.readouterr().out)
    assert [t["slug"] for t in teams_list] == ["smoke-squad"]

    assert cli.main(["teams", "show", "smoke-squad", "--json"], cfg=cfg, team_dirs=[saved_teams_dir]) == 0
    team_detail = json.loads(capsys.readouterr().out)
    assert len(team_detail["members"]) == 2
    assert team_detail["members"][1]["count"] == 2


def test_cli_agents_and_teams_sync_delete_and_spawn_hub_fallback(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("TEAM_IS_TEMP", raising=False)
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)

    repo_dir = tmp_path / "repo"
    _init_git_repo(repo_dir)
    wt_root = tmp_path / "worktrees"

    hub_agents_dir = tmp_path / "hub_agents"
    hub_teams_dir = tmp_path / "hub_teams"
    local_agents_dir = tmp_path / "local_agents"
    local_teams_dir = tmp_path / "local_teams"

    local_agents_dir.mkdir(parents=True)
    local_teams_dir.mkdir(parents=True)
    # Local-only files that must survive sync, plus legacy .yml duplicate for hub-managed 'coding'
    (local_agents_dir / "local-custom.md").write_text(
        "---\nslug: local-custom\nname: Local Custom\nharness: claude\nmodel: sonnet\nrole: Local\n---\n",
        encoding="utf-8",
    )
    (local_teams_dir / "local-squad.yaml").write_text(
        "slug: local-squad\nname: Local Squad\nmembers:\n  - agent: coder\n",
        encoding="utf-8",
    )
    (local_teams_dir / "coding.yml").write_text(
        "slug: coding\nname: Legacy Ext\nmembers:\n  - agent: coder\n",
        encoding="utf-8",
    )

    # Seed hub_agents_dir and hub_teams_dir with canonical profiles
    hub_agents_dir.mkdir(parents=True, exist_ok=True)
    hub_teams_dir.mkdir(parents=True, exist_ok=True)
    for src in AGENTS_DIR.glob("*.md"):
        (hub_agents_dir / src.name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    for src in TEAMS_DIR.glob("*.yaml"):
        (hub_teams_dir / src.name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")

    cfg = TeamConfig(
        default_machine="local",
        hub_machine="local",
        worktree_root=str(wt_root),
        default_repo=str(repo_dir),
        agents_dir=str(local_agents_dir),
        teams_dir=str(local_teams_dir),
        max_concurrent_runs=4,
    )

    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hub_machine="local",
        agents_dir=hub_agents_dir,
        teams_dir=hub_teams_dir,
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    bd = FakeBeadsClient({"bd-hub-1": {"title": "Spawn from hub fallback"}})
    hc = ScriptedHcRunner()

    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            # Add hub entries, sync to establish ownership, then remove stale entries on hub
            hub.save_agent(
                "stale-agent",
                data={
                    "display_name": "Stale",
                    "harness": "claude",
                    "model": "sonnet",
                    "role": "Old",
                },
            )
            hub.save_team(
                {
                    "slug": "stale-team",
                    "name": "Stale Team",
                    "launch_mode": "lead",
                    "lead": "planner",
                    "members": [{"agent": "coder", "role": "Impl"}],
                }
            )
            assert cli.main(["agents", "sync", "--json"], cfg=cfg, hub_client=hub) == 0
            capsys.readouterr()
            assert cli.main(["teams", "sync", "--json"], cfg=cfg, hub_client=hub) == 0
            capsys.readouterr()
            assert (local_agents_dir / "stale-agent.md").is_file()
            assert (local_teams_dir / "stale-team.yaml").is_file()
            assert (local_agents_dir / "local-custom.md").is_file()
            assert (local_teams_dir / "local-squad.yaml").is_file()

            hub.delete_agent("stale-agent")
            hub.delete_team("stale-team")
            # Re-seed legacy .yml duplicate for hub-managed 'coding' to verify .yml cleanup
            (local_teams_dir / "coding.yml").write_text(
                "slug: coding\nname: Legacy Ext\nmembers:\n  - agent: coder\n",
                encoding="utf-8",
            )

            # Add an extra agent & team on hub via API
            hub.save_agent(
                "remote-only",
                data={
                    "display_name": "Remote Only",
                    "harness": "claude",
                    "model": "sonnet",
                    "role": "Specialist",
                    "body": "Run remote specialist tasks.",
                },
            )
            hub.save_team(
                {
                    "slug": "hub-squad",
                    "name": "Hub Squad",
                    "launch_mode": "lead",
                    "lead": "planner",
                    "members": [{"agent": "remote-only", "role": "Spec"}],
                }
            )

            # 1. `team agents sync --json` mirrors hub agents, removes only managed stale files, preserves local-only
            rc_async = cli.main(["agents", "sync", "--json"], cfg=cfg, hub_client=hub)
            assert rc_async == 0
            async_out = json.loads(capsys.readouterr().out)
            assert async_out["synced"] == ["coder", "orchestrator", "planner", "remote-only", "reviewer"]
            assert async_out["removed"] == ["stale-agent"]
            assert not (local_agents_dir / "stale-agent.md").exists()
            assert (local_agents_dir / "local-custom.md").is_file()
            assert (local_agents_dir / "remote-only.md").is_file()

            # 2. `team teams sync --json` mirrors hub teams as .yaml, removes managed stale + .yml duplicate, preserves local-only
            rc_tsync = cli.main(["teams", "sync", "--json"], cfg=cfg, hub_client=hub)
            assert rc_tsync == 0
            tsync_out = json.loads(capsys.readouterr().out)
            assert tsync_out["synced"] == ["coding", "hub-squad", "review"]
            assert tsync_out["removed"] == ["stale-team"]
            assert not (local_teams_dir / "stale-team.yaml").exists()
            assert not (local_teams_dir / "coding.yml").exists()
            assert (local_teams_dir / "local-squad.yaml").is_file()
            assert (local_teams_dir / "hub-squad.yaml").is_file()

            # 3. `team agents delete remote-only --json` deletes both on hub and locally
            rc_adel = cli.main(["agents", "delete", "remote-only", "--json"], cfg=cfg, hub_client=hub)
            assert rc_adel == 0
            adel_out = json.loads(capsys.readouterr().out)
            assert adel_out["deleted"] is True
            assert adel_out["local_deleted"] is True
            assert not (local_agents_dir / "remote-only.md").exists()
            assert not (hub_agents_dir / "remote-only.md").exists()

            # 4. `team teams delete hub-squad --json` deletes both on hub and locally
            rc_tdel = cli.main(["teams", "delete", "hub-squad", "--json"], cfg=cfg, hub_client=hub)
            assert rc_tdel == 0
            tdel_out = json.loads(capsys.readouterr().out)
            assert tdel_out["deleted"] is True
            assert tdel_out["local_deleted"] is True
            assert not (local_teams_dir / "hub-squad.yaml").exists()
            assert not (hub_teams_dir / "hub-squad.yaml").exists()

            # 5. `spawn_worker` falls back to hub_client.get_agent when agent is not in local dirs
            hub.save_agent(
                "hub-only-worker",
                data={
                    "display_name": "Hub Only Worker",
                    "harness": "claude",
                    "model": "sonnet",
                    "role": "Worker",
                    "body": "Work from hub definition.",
                },
            )
            empty_local_agents = tmp_path / "empty_agents"
            empty_local_agents.mkdir()
            rc_spawn = cli.main(
                ["spawn", "hub-only-worker", "bd-hub-1", "--on", "local", "--json"],
                cfg=cfg,
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc,
                agent_dirs=[empty_local_agents],
            )
            assert rc_spawn == 0
            spawn_out = json.loads(capsys.readouterr().out)
            assert spawn_out["run"]["agent"] == "hub-only-worker"
            assert spawn_out["run"]["status"] == "running"
            hc_run_call = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
            sys_prompt = hc_run_call[hc_run_call.index("--append-system-prompt") + 1]
            assert "Work from hub definition." in sys_prompt
    finally:
        app.state.store.close()


def test_sync_preserves_local_only_and_prevalidates_before_writes(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from herdr_team.commands import _sync as sync_mod

    agents_dir = tmp_path / "agents"
    teams_dir = tmp_path / "teams"
    cfg = TeamConfig(
        agents_dir=str(agents_dir),
        teams_dir=str(teams_dir),
    )

    # 1. Save --local-only agent & team before any sync
    assert (
        cli.main(
            [
                "agents",
                "save",
                "--slug",
                "local-agent",
                "--harness",
                "claude",
                "--model",
                "sonnet",
                "--role",
                "Helper",
                "--local-only",
                "--json",
            ],
            cfg=cfg,
        )
        == 0
    )
    capsys.readouterr()
    assert (
        cli.main(
            [
                "teams",
                "save",
                "local-team",
                "--name",
                "Local Team",
                "--members",
                "local-agent:Helper:1",
                "--local-only",
                "--json",
            ],
            cfg=cfg,
        )
        == 0
    )
    capsys.readouterr()

    class _FakeHub:
        def __init__(self, agents: list[dict[str, Any]], teams: list[dict[str, Any]]) -> None:
            self._agents = agents
            self._teams = teams

        def list_agents(self) -> list[dict[str, Any]]:
            return list(self._agents)

        def list_teams(self) -> list[dict[str, Any]]:
            return list(self._teams)

    # 2. First sync mirrors hub items while keeping local-only files untouched
    hub1 = _FakeHub(
        agents=[
            {
                "slug": "hub-bot",
                "name": "Hub Bot",
                "harness": "claude",
                "model": "sonnet",
                "role": "Worker",
            }
        ],
        teams=[
            {
                "slug": "hub-team",
                "name": "Hub Team",
                "launch_mode": "lead",
                "members": [{"agent": "hub-bot", "role": "Worker"}],
            }
        ],
    )
    assert cli.main(["agents", "sync", "--json"], cfg=cfg, hub_client=hub1) == 0
    out_a1 = json.loads(capsys.readouterr().out)
    assert out_a1["synced"] == ["hub-bot"]
    assert out_a1["removed"] == []
    assert (agents_dir / "local-agent.md").is_file()
    assert (agents_dir / "hub-bot.md").is_file()

    assert cli.main(["teams", "sync", "--json"], cfg=cfg, hub_client=hub1) == 0
    out_t1 = json.loads(capsys.readouterr().out)
    assert out_t1["synced"] == ["hub-team"]
    assert out_t1["removed"] == []
    assert (teams_dir / "local-team.yaml").is_file()
    assert (teams_dir / "hub-team.yaml").is_file()

    # 3. Invalid later hub entry aborts before ANY write or deletion (no partial mirror)
    bad_hub = _FakeHub(
        agents=[
            {
                "slug": "new-valid",
                "name": "New Valid",
                "harness": "claude",
                "model": "sonnet",
                "role": "Worker",
            },
            {
                "slug": "mismatched",
                "markdown": "---\nslug: other-slug\nname: Bad\nharness: claude\nmodel: sonnet\nrole: X\n---\n",
            },
        ],
        teams=[
            {
                "slug": "new-valid-team",
                "name": "New Valid Team",
                "launch_mode": "lead",
                "members": [{"agent": "new-valid", "role": "Worker"}],
            },
            {
                "slug": "Invalid_Team_Slug",
                "name": "Broken",
                "members": [{"agent": "hub-bot"}],
            },
        ],
    )
    assert cli.main(["agents", "sync", "--json"], cfg=cfg, hub_client=bad_hub) == 1
    capsys.readouterr()
    assert not (agents_dir / "new-valid.md").exists()
    assert (agents_dir / "hub-bot.md").is_file()
    assert (agents_dir / "local-agent.md").is_file()

    assert cli.main(["teams", "sync", "--json"], cfg=cfg, hub_client=bad_hub) == 1
    capsys.readouterr()
    assert not (teams_dir / "new-valid-team.yaml").exists()
    assert (teams_dir / "hub-team.yaml").is_file()
    assert (teams_dir / "local-team.yaml").is_file()

    # 4. Staged I/O failure rolls back without leaving temp files or deleting managed files
    orig_replace = sync_mod.os.replace
    replace_calls = 0

    def _fail_second_replace(src: Any, dst: Any) -> None:
        nonlocal replace_calls
        replace_calls += 1
        if replace_calls == 2:
            raise OSError("simulated disk error")
        orig_replace(src, dst)

    hub2 = _FakeHub(
        agents=[
            {
                "slug": "alpha-bot",
                "name": "Alpha",
                "harness": "claude",
                "model": "sonnet",
                "role": "Worker",
            },
            {
                "slug": "beta-bot",
                "name": "Beta",
                "harness": "claude",
                "model": "sonnet",
                "role": "Worker",
            },
        ],
        teams=[],
    )
    monkeypatch.setattr(sync_mod.os, "replace", _fail_second_replace)
    with pytest.raises(OSError, match="simulated disk error"):
        cli.main(["agents", "sync", "--json"], cfg=cfg, hub_client=hub2)
    monkeypatch.undo()
    assert not (agents_dir / "alpha-bot.md").exists()
    assert not (agents_dir / "beta-bot.md").exists()
    assert (agents_dir / "hub-bot.md").is_file()
    assert not list(agents_dir.glob("*.tmp"))

    # 5. Converting a hub-managed profile to --local-only untracks it so later hub deletion spares it
    assert (
        cli.main(
            [
                "agents",
                "save",
                "--slug",
                "hub-bot",
                "--harness",
                "claude",
                "--model",
                "opus",
                "--role",
                "Local Override",
                "--local-only",
                "--json",
            ],
            cfg=cfg,
        )
        == 0
    )
    capsys.readouterr()
    empty_hub = _FakeHub(agents=[], teams=[])
    assert cli.main(["agents", "sync", "--json"], cfg=cfg, hub_client=empty_hub) == 0
    out_empty_a = json.loads(capsys.readouterr().out)
    assert out_empty_a["removed"] == []
    assert (agents_dir / "hub-bot.md").is_file()
    assert (agents_dir / "local-agent.md").is_file()

    # While hub-team (still managed) is removed when deleted from hub, and local-team survives
    assert cli.main(["teams", "sync", "--json"], cfg=cfg, hub_client=empty_hub) == 0
    out_empty_t = json.loads(capsys.readouterr().out)
    assert out_empty_t["removed"] == ["hub-team"]
    assert not (teams_dir / "hub-team.yaml").exists()
    assert (teams_dir / "local-team.yaml").is_file()


def test_team_beads_cli_subcommands(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = env_setup["cfg"]
    bd = FakeBeadsClient(
        {
            "bd-1": {
                "title": "Cloaks rule fix",
                "status": "open",
                "assignee": "ilsa",
                "labels": ["project:cloaks-in-the-dark"],
            },
            "bd-2": {
                "title": "Flatland task",
                "status": "in_progress",
                "assignee": "warden",
                "labels": ["project:flatland"],
            },
            "bd-3": {
                "title": "Closed Cloaks task",
                "status": "closed",
                "assignee": "greta",
                "labels": ["project:cloaks-in-the-dark"],
            },
        }
    )

    # 1. list (--project, --status, --assignee, --all)
    assert (
        cli.main(
            ["beads", "list", "--project", "cloaks-in-the-dark", "--json"],
            cfg=cfg,
            bd_client=bd,
        )
        == 0
    )
    list_active = json.loads(capsys.readouterr().out)
    assert [b["id"] for b in list_active] == ["bd-1"]
    assert bd.list_calls[-1]["all_issues"] is False

    assert (
        cli.main(
            ["beads", "list", "--project", "cloaks-in-the-dark", "--all", "--json"],
            cfg=cfg,
            bd_client=bd,
        )
        == 0
    )
    list_all = json.loads(capsys.readouterr().out)
    assert {b["id"] for b in list_all} == {"bd-1", "bd-3"}
    assert bd.list_calls[-1]["all_issues"] is True

    assert (
        cli.main(
            ["beads", "list", "--status", "in_progress", "--assignee", "warden", "--json"],
            cfg=cfg,
            bd_client=bd,
        )
        == 0
    )
    list_filtered = json.loads(capsys.readouterr().out)
    assert [b["id"] for b in list_filtered] == ["bd-2"]

    # 2. ready (with --project filter)
    assert (
        cli.main(
            ["beads", "ready", "--project", "cloaks-in-the-dark", "--json"],
            cfg=cfg,
            bd_client=bd,
        )
        == 0
    )
    ready_cloaks = json.loads(capsys.readouterr().out)
    assert [b["id"] for b in ready_cloaks] == ["bd-1"]

    # 3. create with explicit --project and extra labels
    assert (
        cli.main(
            [
                "beads",
                "create",
                "Run consistency QA",
                "--description",
                "Cross-check rules and dossier",
                "--priority",
                "1",
                "--type",
                "task",
                "--assignee",
                "greta",
                "--project",
                "cloaks-in-the-dark",
                "--label",
                "qa",
                "--parent",
                "bd-1",
                "--json",
            ],
            cfg=cfg,
            bd_client=bd,
        )
        == 0
    )
    created = json.loads(capsys.readouterr().out)
    cid = created["id"]
    assert created["priority"] == 1
    assert created["issue_type"] == "task"
    assert created["assignee"] == "greta"
    assert created["parent_id"] == "bd-1"
    assert set(created["labels"]) == {"qa", "project:cloaks-in-the-dark"}

    # 4. create without --project falls back to TEAM_PROJECT env
    monkeypatch.setenv("TEAM_PROJECT", "flatland")
    assert (
        cli.main(
            ["beads", "create", "Env scoped task", "--type", "feature", "--json"],
            cfg=cfg,
            bd_client=bd,
        )
        == 0
    )
    env_created = json.loads(capsys.readouterr().out)
    assert env_created["issue_type"] == "feature"
    assert "project:flatland" in env_created["labels"]
    monkeypatch.delenv("TEAM_PROJECT", raising=False)

    # 5. update
    assert (
        cli.main(
            [
                "beads",
                "update",
                cid,
                "--title",
                "Updated QA title",
                "--status",
                "in_progress",
                "--priority",
                "0",
                "--assignee",
                "ilsa",
                "--add-label",
                "urgent",
                "--remove-label",
                "qa",
                "--json",
            ],
            cfg=cfg,
            bd_client=bd,
        )
        == 0
    )
    updated = json.loads(capsys.readouterr().out)
    assert updated["title"] == "Updated QA title"
    assert updated["status"] == "in_progress"
    assert updated["priority"] == 0
    assert updated["assignee"] == "ilsa"
    assert "urgent" in updated["labels"]
    assert "qa" not in updated["labels"]

    # 6. comment & show (includes comments)
    assert (
        cli.main(
            ["beads", "comment", cid, "Found 2 discrepancies", "--author", "michael", "--json"],
            cfg=cfg,
            bd_client=bd,
        )
        == 0
    )
    capsys.readouterr()

    assert cli.main(["beads", "show", cid, "--json"], cfg=cfg, bd_client=bd) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["id"] == cid
    assert any("[michael] Found 2 discrepancies" in str(c) for c in shown["comments"])

    # 7. close
    assert (
        cli.main(
            ["beads", "close", cid, "--reason", "Verified pass", "--json"],
            cfg=cfg,
            bd_client=bd,
        )
        == 0
    )
    closed = json.loads(capsys.readouterr().out)
    assert closed["status"] == "closed"
    assert any("Verified pass" in str(c) for c in closed["comments"])
