"""Tests for ad-hoc per-member team launch overrides."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from herdr_team.commands._common import CliError
from herdr_team.commands.teams import _validate_member_overrides, launch_team
from herdr_team.config import TeamConfig
from herdr_team.hub_client import HubClient
from herdr_team.hub_server import create_app
from tests._asgi import SyncASGITransport
from tests._spawn_fixtures import FakeBeadsClient, ScriptedHcRunner, _init_git_repo

HUB_TOKEN = "overrides-test-token-1234"


def _setup_team_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("TEAM_IS_TEMP", raising=False)
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    monkeypatch.delenv("TEAM_RUN_ID", raising=False)
    monkeypatch.delenv("TEAM_AGENT_NAME", raising=False)
    monkeypatch.delenv("TEAM_LEAD_ADDR", raising=False)

    repo_dir = tmp_path / "repo"
    _init_git_repo(repo_dir)
    wt_root = tmp_path / "worktrees"

    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    lead_md = (
        "---\n"
        "slug: lead-one\n"
        "name: Lead One\n"
        "harness: claude\n"
        "model: opus\n"
        "role: Orchestrator\n"
        "---\n\nLead instructions.\n"
    )
    coder_md = (
        "---\n"
        "slug: worker-one\n"
        "name: Worker One\n"
        "harness: claude\n"
        "model: sonnet\n"
        "thinking: medium\n"
        "role: Implementer\n"
        "---\n\nCoder instructions.\n"
    )
    (agents_dir / "lead-one.md").write_text(lead_md, encoding="utf-8")
    (agents_dir / "worker-one.md").write_text(coder_md, encoding="utf-8")

    teams_dir = tmp_path / "teams"
    teams_dir.mkdir()
    team_yaml = (
        "slug: squad\n"
        "name: Squad\n"
        "launch_mode: team\n"
        "lead: lead-one\n"
        "default_machine: local\n"
        "members:\n"
        "  - agent: lead-one\n"
        "    role: Orchestrator\n"
        "    count: 1\n"
        "    auto_spawn: true\n"
        "  - agent: worker-one\n"
        "    role: Implementer\n"
        "    count: 1\n"
        "    auto_spawn: true\n"
    )
    (teams_dir / "squad.yaml").write_text(team_yaml, encoding="utf-8")

    cfg = TeamConfig(
        default_machine="local",
        hub_machine="local",
        worktree_root=str(wt_root),
        default_repo=str(repo_dir),
        agents_dir=str(agents_dir),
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
    hub = HubClient("http://testserver", HUB_TOKEN, transport=SyncASGITransport(app))
    bd = FakeBeadsClient({"bd-1": {"title": "Fix bug", "description": "Details"}})
    hc = ScriptedHcRunner()
    hc.machines = [{"id": "dev-02-core", "name": "dev-02", "state": "connected"}]
    hc.existing_remote_dirs = {str(repo_dir)}

    return {
        "tmp_path": tmp_path,
        "repo_dir": repo_dir,
        "agents_dir": agents_dir,
        "teams_dir": teams_dir,
        "lead_md": lead_md,
        "coder_md": coder_md,
        "team_yaml": team_yaml,
        "cfg": cfg,
        "hub": hub,
        "bd": bd,
        "hc": hc,
        "app": app,
    }


def test_validate_member_overrides_accepts_valid_payloads() -> None:
    assert _validate_member_overrides(None) == {}
    assert _validate_member_overrides("") == {}
    assert _validate_member_overrides("  ") == {}

    valid_json = json.dumps(
        {
            "worker-one": {
                "harness": "codex",
                "model": "gpt-5.4",
                "thinking": "HIGH",
                "bypass_permissions": True,
                "machine": "dev-02",
                "role": "Security Auditor",
                "prompt": "Focus on auth checks.",
            },
            "lead-one": {"thinking": ""},
        }
    )
    parsed = _validate_member_overrides(valid_json)
    assert parsed["worker-one"] == {
        "harness": "codex",
        "model": "gpt-5.4",
        "thinking": "high",
        "bypass_permissions": True,
        "machine": "dev-02",
        "role": "Security Auditor",
        "prompt": "Focus on auth checks.",
    }
    assert parsed["lead-one"] == {"thinking": ""}


@pytest.mark.parametrize(
    ("bad_input", "match"),
    [
        ("{not json", "Invalid --member-overrides-json"),
        ("[]", "JSON object"),
        ({"Bad_Slug": {"model": "opus"}}, "Invalid agent slug"),
        ({"worker-one": "not-an-object"}, "must be an object"),
        ({"worker-one": {"unknown_key": "x"}}, "Unknown override key"),
        ({"worker-one": {"harness": "cursor"}}, "Invalid harness"),
        ({"worker-one": {"thinking": "ultra"}}, "Invalid thinking level"),
        ({"worker-one": {"bypass_permissions": "true"}}, "must be a boolean"),
        ({"worker-one": {"model": 123}}, "must be a string"),
        ({"worker-one": {"role": ["lead"]}}, "must be a string"),
        ({"worker-one": {"machine": 42}}, "must be a string"),
        ({"worker-one": {"prompt": False}}, "must be a string"),
    ],
)
def test_validate_member_overrides_rejects_invalid_inputs(bad_input: Any, match: str) -> None:
    with pytest.raises(CliError, match=match):
        _validate_member_overrides(bad_input)


def test_launch_team_member_overrides_apply_in_memory_and_update_roster(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = _setup_team_env(tmp_path, monkeypatch)
    try:
        overrides = {
            "worker-one": {
                "harness": "codex",
                "model": "gpt-5.4",
                "thinking": "xhigh",
                "bypass_permissions": True,
                "machine": "dev-02",
                "role": "Security Reviewer",
                "prompt": "Audit all token checks first.",
            }
        }
        res = launch_team(
            slug="squad",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],
            mode="team",
            member_overrides=overrides,
            hc_runner=env["hc"],
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert res["team"] == "squad"
        assert len(res["runs"]) == 2

        run_calls = [c for c in env["hc"].calls if len(c) > 1 and c[1] == "run"]
        assert len(run_calls) == 2

        # Lead remains on claude/opus locally, with roster reflecting overridden worker
        lead_call = run_calls[0]
        lead_argv = lead_call[lead_call.index("--") + 1 :]
        assert lead_argv[0] == "claude"
        lead_sys_prompt = lead_argv[lead_argv.index("--append-system-prompt") + 1]
        assert (
            "- worker-one (role: Security Reviewer, count: 1, harness: codex/gpt-5.4, machine: dev-02"
            in lead_sys_prompt
        )
        assert "member_prompt: Audit all token checks first." in lead_sys_prompt

        # Worker uses overridden harness/model/thinking/bypass/machine/prompt
        worker_call = run_calls[1]
        assert "--on" in worker_call
        assert worker_call[worker_call.index("--on") + 1] == "dev-02"
        worker_argv = worker_call[worker_call.index("--") + 1 :]
        assert worker_argv[0] == "codex"
        assert "-m" in worker_argv
        assert worker_argv[worker_argv.index("-m") + 1] == "gpt-5.4"
        assert "--dangerously-bypass-approvals-and-sandbox" in worker_argv
        assert 'model_reasoning_effort="xhigh"' in worker_argv
        assert "Audit all token checks first." in worker_argv[-1]

        # Saved agent & team files on disk remain completely untouched
        assert (env["agents_dir"] / "lead-one.md").read_text(encoding="utf-8") == env["lead_md"]
        assert (env["agents_dir"] / "worker-one.md").read_text(encoding="utf-8") == env["coder_md"]
        assert (env["teams_dir"] / "squad.yaml").read_text(encoding="utf-8") == env["team_yaml"]
    finally:
        env["hub"].close()
        env["app"].state.store.close()


def test_cli_teams_launch_member_overrides_json_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env = _setup_team_env(tmp_path, monkeypatch)
    try:
        overrides_json = json.dumps(
            {
                "lead-one": {
                    "harness": "pi",
                    "model": "openai/gpt-5",
                    "thinking": "high",
                    "role": "Chief Architect",
                    "prompt": "Coordinate carefully.",
                }
            }
        )
        rc = cli.main(
            [
                "teams",
                "launch",
                "squad",
                "--mode",
                "lead",
                "--member-overrides-json",
                overrides_json,
                "--json",
            ],
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],
            hc_runner=env["hc"],
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["mode"] == "lead"

        run_calls = [c for c in env["hc"].calls if len(c) > 1 and c[1] == "run"]
        assert len(run_calls) == 1
        argv = run_calls[0][run_calls[0].index("--") + 1 :]
        assert argv[0] == "pi"
        assert argv[argv.index("--model") + 1] == "openai/gpt-5"
        assert argv[argv.index("--thinking") + 1] == "high"
        assert "Coordinate carefully." in argv[-1]
        sys_prompt = argv[argv.index("--append-system-prompt") + 1]
        assert "- lead-one (role: Chief Architect" in sys_prompt

        # Invalid JSON rejected cleanly with non-zero exit
        rc_bad = cli.main(
            ["teams", "launch", "squad", "--member-overrides-json", "{bad", "--json"],
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],
            hc_runner=env["hc"],
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert rc_bad != 0
    finally:
        env["hub"].close()
        env["app"].state.store.close()


def test_fanout_mode_forwards_member_overrides_with_bead_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = _setup_team_env(tmp_path, monkeypatch)
    try:
        overrides = {
            "worker-one": {
                "harness": "codex",
                "model": "gpt-5.4",
                "machine": "dev-02",
                "prompt": "Write targeted unit tests first.",
            }
        }
        res = launch_team(
            slug="squad",
            bead_id="bd-1",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],
            mode="fanout",
            member_overrides=overrides,
            hc_runner=env["hc"],
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert res["mode"] == "fanout"
        assert res["parent_bead"] == "bd-1"
        assert len(res["runs"]) == 2

        run_calls = [c for c in env["hc"].calls if len(c) > 1 and c[1] == "run"]
        assert len(run_calls) == 2

        worker_call = run_calls[1]
        assert "--on" in worker_call
        assert worker_call[worker_call.index("--on") + 1] == "dev-02"
        worker_argv = worker_call[worker_call.index("--") + 1 :]
        assert worker_argv[0] == "codex"
        assert "-m" in worker_argv
        assert worker_argv[worker_argv.index("-m") + 1] == "gpt-5.4"
        assert "Write targeted unit tests first." in worker_argv[-1]

        assert (env["agents_dir"] / "worker-one.md").read_text(encoding="utf-8") == env["coder_md"]
        assert (env["teams_dir"] / "squad.yaml").read_text(encoding="utf-8") == env["team_yaml"]
    finally:
        env["hub"].close()
        env["app"].state.store.close()


def test_floor_team_machine_override_claims_on_overridden_machine_and_default_clears_pinned_machine(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = _setup_team_env(tmp_path, monkeypatch)
    try:
        # 1. Per-member machine override claims/reuses persistent terminal on overridden machine
        # even when team-level --on is "local"
        intent = env["hub"].create_run_intent(
            bead_id="",
            agent="worker-one",
            machine="core:dev-02-core",
            project="",
            repo=str(env["repo_dir"]),
            worktree="",
            branch="",
            is_temp=False,
            harness="claude",
            model="sonnet",
            thinking="medium",
            bypass_permissions=False,
        )
        env["hub"].update_run(intent["id"], terminal="core:dev-02-core/t99", status="running")
        env["hc"].ls_terminals = [
            {"address": "dev-02/t99", "name": "worker-one-t99", "state": "live", "status": "idle"}
        ]

        res_reuse = launch_team(
            slug="squad",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],
            on="local",
            mode="team",
            member_overrides={"worker-one": {"machine": "dev-02"}},
            hc_runner=env["hc"],
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert any(r["terminal"] == "core:dev-02-core/t99" for r in res_reuse["reused"])
        run_calls_1 = [c for c in env["hc"].calls if len(c) > 1 and c[1] == "run"]
        # Only lead spawned; worker reused on dev-02
        assert len(run_calls_1) == 1

        # 2. machine="default" clears a preset member's pinned machine and uses team --on / default_machine
        (env["teams_dir"] / "pinned.yaml").write_text(
            "slug: pinned\n"
            "name: Pinned Squad\n"
            "launch_mode: team\n"
            "lead: lead-one\n"
            "default_machine: local\n"
            "members:\n"
            "  - agent: lead-one\n"
            "    role: Orchestrator\n"
            "    count: 1\n"
            "    auto_spawn: true\n"
            "  - agent: worker-one\n"
            "    role: Implementer\n"
            "    count: 1\n"
            "    auto_spawn: true\n"
            "    machine: dev-09\n",
            encoding="utf-8",
        )
        env["hc"].ls_terminals = []
        calls_before = len(env["hc"].calls)
        launch_team(
            slug="pinned",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],
            on="local",
            mode="team",
            member_overrides={"worker-one": {"machine": "default"}},
            hc_runner=env["hc"],
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        new_runs = [c for c in env["hc"].calls[calls_before:] if len(c) > 1 and c[1] == "run"]
        assert len(new_runs) == 2
        lead_sys_prompt = new_runs[0][new_runs[0].index("--append-system-prompt") + 1]
        assert "- worker-one (role: Implementer, count: 1, harness: claude/sonnet, machine: local" in lead_sys_prompt
        worker_call = new_runs[1]
        assert "--on" not in worker_call
    finally:
        env["hub"].close()
        env["app"].state.store.close()


def test_member_bypass_permissions_false_overrides_team_bypass_permissions_true(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = _setup_team_env(tmp_path, monkeypatch)
    try:
        launch_team(
            slug="squad",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],
            mode="team",
            bypass_permissions=True,
            member_overrides={"worker-one": {"bypass_permissions": False}},
            hc_runner=env["hc"],
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        run_calls = [c for c in env["hc"].calls if len(c) > 1 and c[1] == "run"]
        assert len(run_calls) == 2
        lead_argv = run_calls[0][run_calls[0].index("--") + 1 :]
        worker_argv = run_calls[1][run_calls[1].index("--") + 1 :]
        assert "--dangerously-skip-permissions" in lead_argv
        assert "--dangerously-skip-permissions" not in worker_argv
    finally:
        env["hub"].close()
        env["app"].state.store.close()


def test_floor_team_does_not_reuse_persistent_terminals_from_different_repo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = _setup_team_env(tmp_path, monkeypatch)
    try:
        other_repo = tmp_path / "other-repo"
        _init_git_repo(other_repo)
        env["hc"].existing_remote_dirs = {str(env["repo_dir"]), str(other_repo)}

        # Pre-existing live persistent team in env["repo_dir"] with empty project=""
        lead_intent = env["hub"].create_run_intent(
            bead_id="",
            agent="lead-one",
            machine="core:local-core-1",
            project="",
            repo=str(env["repo_dir"]),
            worktree="",
            branch="",
            is_temp=False,
            harness="claude",
            model="opus",
            bypass_permissions=False,
        )
        env["hub"].update_run(lead_intent["id"], terminal="core:local-core-1/t10", status="running")
        worker_intent = env["hub"].create_run_intent(
            bead_id="",
            agent="worker-one",
            machine="core:local-core-1",
            project="",
            repo=str(env["repo_dir"]),
            worktree="",
            branch="",
            lead_addr="core:local-core-1/t10",
            is_temp=False,
            harness="claude",
            model="sonnet",
            thinking="medium",
            bypass_permissions=False,
        )
        env["hub"].update_run(worker_intent["id"], terminal="core:local-core-1/t11", status="running")

        env["hc"].ls_terminals = [
            {
                "address": "t10",
                "state": "live",
                "cwd": str(env["repo_dir"]),
                "labels": {
                    "team.agent": "lead-one",
                    "team.lead": "1",
                    "team.persistent": "1",
                    "team.run": lead_intent["id"],
                },
            },
            {
                "address": "t11",
                "state": "live",
                "cwd": str(env["repo_dir"]),
                "labels": {
                    "team.agent": "worker-one",
                    "team.persistent": "1",
                    "team.parent": "core:local-core-1/t10",
                    "team.run": worker_intent["id"],
                },
            },
        ]

        # Launching squad in other_repo with project="" MUST spawn fresh terminals, not reuse t10/t11
        res_other = launch_team(
            slug="squad",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],
            repo=str(other_repo),
            mode="team",
            hc_runner=env["hc"],
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert res_other["reused"] == []
        assert len(res_other["runs"]) == 2
        assert all(r["run"]["repo"] == str(other_repo) for r in res_other["runs"])

        # Re-launching in env["repo_dir"] still reuses t10/t11
        calls_before = len(env["hc"].calls)
        res_same = launch_team(
            slug="squad",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],
            repo=str(env["repo_dir"]),
            mode="team",
            hc_runner=env["hc"],
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert len(res_same["runs"]) == 0
        assert {r["terminal"] for r in res_same["reused"]} == {
            "core:local-core-1/t10",
            "core:local-core-1/t11",
        }
        assert not any(len(c) > 1 and c[1] == "run" for c in env["hc"].calls[calls_before:])
    finally:
        env["hub"].close()
        env["app"].state.store.close()


def test_per_member_canonical_machine_override_keeps_precedence_over_team_and_profile_defaults(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = _setup_team_env(tmp_path, monkeypatch)
    try:
        # Pair a third machine dev-03 (core:dev-03-core) and pin worker-one profile/member to other machines
        env["hc"].machines = [
            {"id": "dev-02-core", "name": "dev-02", "state": "connected"},
            {"id": "dev-03-core", "name": "dev-03", "state": "connected"},
        ]
        (env["agents_dir"] / "worker-one.md").write_text(
            "---\n"
            "slug: worker-one\n"
            "name: Worker One\n"
            "harness: claude\n"
            "model: sonnet\n"
            "role: Implementer\n"
            "default_machine: local\n"
            "---\n\nCoder instructions.\n",
            encoding="utf-8",
        )
        (env["teams_dir"] / "canon-squad.yaml").write_text(
            "slug: canon-squad\n"
            "name: Canon Squad\n"
            "launch_mode: team\n"
            "lead: lead-one\n"
            "default_machine: local\n"
            "members:\n"
            "  - agent: lead-one\n"
            "    role: Orchestrator\n"
            "    count: 1\n"
            "    auto_spawn: true\n"
            "  - agent: worker-one\n"
            "    role: Implementer\n"
            "    count: 1\n"
            "    auto_spawn: true\n"
            "    machine: dev-02\n",
            encoding="utf-8",
        )

        # Live persistent worker-one on dev-02 must NOT be claimed when per-member override pins core:dev-03-core
        intent_02 = env["hub"].create_run_intent(
            bead_id="",
            agent="worker-one",
            machine="core:dev-02-core",
            project="",
            repo=str(env["repo_dir"]),
            worktree="",
            branch="",
            is_temp=False,
        )
        env["hub"].update_run(intent_02["id"], terminal="core:dev-02-core/t50", status="running")
        env["hc"].ls_terminals = [
            {"address": "dev-02/t50", "name": "worker-one-t50", "state": "live", "status": "idle"}
        ]

        res = launch_team(
            slug="canon-squad",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],
            on="core:dev-02-core",
            mode="team",
            member_overrides={"worker-one": {"machine": "core:dev-03-core"}},
            hc_runner=env["hc"],
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert res["reused"] == []
        assert len(res["runs"]) == 2
        lead_run, worker_run = res["runs"]
        assert lead_run["run"]["machine"] == "core:dev-02-core"
        assert worker_run["run"]["machine"] == "core:dev-03-core"
        assert worker_run["terminal"].startswith("core:dev-03-core/")

        run_calls = [c for c in env["hc"].calls if len(c) > 1 and c[1] == "run"]
        assert run_calls[0][run_calls[0].index("--on") + 1] == "dev-02"
        assert run_calls[1][run_calls[1].index("--on") + 1] == "dev-03"

        # Fanout mode also honors per-member canonical override over team --on and member.machine
        calls_before = len(env["hc"].calls)
        res_fan = launch_team(
            slug="canon-squad",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],
            on="local",
            mode="fanout",
            member_overrides={"worker-one": {"machine": "core:dev-03-core"}},
            hc_runner=env["hc"],
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert len(res_fan["runs"]) == 2
        assert res_fan["runs"][0]["run"]["machine"] == "core:local-core-1"
        assert res_fan["runs"][1]["run"]["machine"] == "core:dev-03-core"
        fan_calls = [c for c in env["hc"].calls[calls_before:] if len(c) > 1 and c[1] == "run"]
        assert "--on" not in fan_calls[0]
        assert fan_calls[1][fan_calls[1].index("--on") + 1] == "dev-03"
    finally:
        env["hub"].close()
        env["app"].state.store.close()


def test_reused_lead_in_floor_team_receives_bead_and_task_through_assign_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = _setup_team_env(tmp_path, monkeypatch)
    try:
        hub: HubClient = env["hub"]
        bd = env["bd"]
        hc = env["hc"]

        # Pre-existing live persistent lead on local core
        lead_intent = hub.create_run_intent(
            bead_id="",
            agent="lead-one",
            machine="core:local-core-1",
            project="",
            repo=str(env["repo_dir"]),
            worktree="",
            branch="",
            is_temp=False,
            harness="claude",
            model="opus",
            bypass_permissions=False,
        )
        hub.update_run(lead_intent["id"], terminal="core:local-core-1/t10", status="running")
        hc.ls_terminals = [
            {
                "address": "t10",
                "state": "live",
                "status": "idle",
                "cwd": str(env["repo_dir"]),
                "labels": {
                    "team.agent": "lead-one",
                    "team.lead": "1",
                    "team.persistent": "1",
                    "team.run": lead_intent["id"],
                },
            }
        ]
        hc.next_term_idx = 11

        # 1. Reused lead with bead_id + extra_task: claims bead, spawns missing teammate, dispatches brief to lead
        res1 = launch_team(
            slug="squad",
            bead_id="bd-1",
            extra_task="Coordinate security audit",
            cfg=env["cfg"],
            hub_client=hub,
            bd_client=bd,
            mode="team",
            hc_runner=hc,
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert res1["lead_terminal"] == "core:local-core-1/t10"
        assert len(res1["runs"]) == 1
        assert res1["runs"][0]["run"]["agent"] == "worker-one"
        assert len(res1["reused"]) == 1
        assert res1["reused"][0]["terminal"] == "core:local-core-1/t10"
        assignment = res1["lead_assignment"]
        assert assignment is not None
        assert assignment["assigned"] is True
        assert assignment["sent"] is True
        assert assignment["bead_id"] == "bd-1"
        assert res1["reused"][0]["assignment"] == assignment

        assert bd.issues["bd-1"]["status"] == "in_progress"
        assert bd.issues["bd-1"]["assignee"] == "lead-one"
        assert "agent:lead-one" in bd.issues["bd-1"]["labels"]
        assert hub.get_run(lead_intent["id"])["bead_id"] == "bd-1"

        send_calls = [c for c in hc.calls if len(c) > 1 and c[1] == "send"]
        assert len(send_calls) == 1
        assert send_calls[0][-2] == "t10"
        sent_body = send_calls[0][-1]
        assert "Assigned bead bd-1: Fix bug" in sent_body
        assert "Coordinate security audit" in sent_body
        assert "worker-one -> core:local-core-1/t11" in sent_body

        msgs = hub.list_messages(bead_id="bd-1")
        assert len(msgs) == 1
        assert msgs[0]["kind"] == "dispatch"
        assert msgs[0]["status"] == "delivered"
        assert msgs[0]["run_id"] == lead_intent["id"]

        # 2. Reused lead with ad-hoc task only (no bead_id): dispatches task through same path
        hc.ls_terminals.append(
            {
                "address": "t11",
                "state": "live",
                "status": "idle",
                "cwd": str(env["repo_dir"]),
                "labels": {
                    "team.agent": "worker-one",
                    "team.persistent": "1",
                    "team.parent": "core:local-core-1/t10",
                    "team.run": res1["runs"][0]["run"]["id"],
                },
            }
        )
        hc.calls.clear()
        res2 = launch_team(
            slug="squad",
            bead_id=None,
            extra_task="Run nightly health check",
            cfg=env["cfg"],
            hub_client=hub,
            bd_client=bd,
            mode="team",
            hc_runner=hc,
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert res2["runs"] == []
        assert len(res2["reused"]) == 2
        task_assign = res2["lead_assignment"]
        assert task_assign["sent"] is True
        assert task_assign["bead_id"] == ""
        send_calls_2 = [c for c in hc.calls if len(c) > 1 and c[1] == "send"]
        assert len(send_calls_2) == 1
        assert send_calls_2[0][-2] == "t10"
        assert "Run nightly health check" in send_calls_2[0][-1]
        assert task_assign["message"]["kind"] == "dispatch"
        assert task_assign["message"]["status"] == "delivered"

        # 3. Reused lead with injected send failure on new bead -> queued dispatch + idempotent retry
        bd.issues["bd-2"] = {
            "id": "bd-2",
            "title": "Retryable lead bead",
            "description": "Test recovery",
            "status": "open",
            "assignee": None,
            "labels": [],
            "comments": [],
        }

        def fail_lead_send(argv: list[str]) -> Any:
            raise RuntimeError("lead unreachable")

        hc.send_handler = fail_lead_send
        res3 = launch_team(
            slug="squad",
            bead_id="bd-2",
            cfg=env["cfg"],
            hub_client=hub,
            bd_client=bd,
            mode="team",
            hc_runner=hc,
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        fail_assign = res3["lead_assignment"]
        assert fail_assign["sent"] is False
        assert fail_assign["queued"] is True
        assert fail_assign["recoverable"] is True
        assert hub.get_run(lead_intent["id"])["bead_id"] == "bd-1"
        assert len(hub.list_messages(bead_id="bd-2", status="queued")) == 1

        hc.send_handler = None
        res4 = launch_team(
            slug="squad",
            bead_id="bd-2",
            cfg=env["cfg"],
            hub_client=hub,
            bd_client=bd,
            mode="team",
            hc_runner=hc,
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        ok_assign = res4["lead_assignment"]
        assert ok_assign["sent"] is True
        assert ok_assign["queued"] is False
        assert ok_assign["dispatch_id"] == fail_assign["dispatch_id"]
        assert len(hub.list_messages(bead_id="bd-2")) == 1
        assert hub.get_run(lead_intent["id"])["bead_id"] == "bd-2"
    finally:
        env["hub"].close()
        env["app"].state.store.close()


def test_teams_module_reexports_and_monkeypatch_targets_stable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from herdr_team.commands import _teams_floor as floor_mod
    from herdr_team.commands import teams as teams_mod

    for attr in (
        "launch_team",
        "sync_teams",
        "register",
        "_launch_floor_team",
        "_launch_lead_only",
        "_launch_fanout",
        "_resolve_lead_slug",
        "_get_team_profile",
        "_build_lead_task",
        "_notify_floor_teammates",
        "_resolve_floor_member_machine",
        "_resolve_target_repo",
        "_validate_member_overrides",
        "_build_effective_team_context",
        "_load_team_with_hub_fallback",
        "_parse_member_spec",
    ):
        assert hasattr(teams_mod, attr), f"Missing expected teams attribute: {attr}"

    for mod in (teams_mod, floor_mod):
        mod_path = Path(mod.__file__ or "")
        assert len(mod_path.read_text(encoding="utf-8").splitlines()) <= 800

    env = _setup_team_env(tmp_path, monkeypatch)
    try:
        captured: list[dict[str, Any]] = []
        monkeypatch.setattr(
            teams_mod,
            "_launch_floor_team",
            lambda **kw: captured.append(kw) or {"team": "squad", "mode": "team", "runs": [], "reused": []},
        )
        res = teams_mod.launch_team(
            slug="squad",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],
            mode="team",
            hc_runner=env["hc"],
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert res["mode"] == "team"
        assert len(captured) == 1
        assert captured[0]["preset"].slug == "squad"
    finally:
        env["hub"].close()
        env["app"].state.store.close()
