"""Integration tests for team launch, persistent reuse, `team assign`, and CLI CRUD/sync."""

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


def test_team_assign_reuses_persistent_queues_fifo_keeps_alive_and_spawn_if_missing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("TEAM_IS_TEMP", raising=False)
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    monkeypatch.delenv("TEAM_RUN_ID", raising=False)
    monkeypatch.delenv("TEAM_PROJECT", raising=False)

    repo_dir = tmp_path / "herdr-repo"
    _init_git_repo(repo_dir)

    custom_agents = tmp_path / "agents"
    custom_agents.mkdir()
    for slug, role in (("michael", "Orchestrator"), ("hanno", "Implementer")):
        (custom_agents / f"{slug}.md").write_text(
            f"---\nslug: {slug}\nname: {slug.title()}\nharness: claude\nmodel: sonnet\nrole: {role}\n---\n\nWork on {slug}.\n",
            encoding="utf-8",
        )

    cfg = TeamConfig(
        default_machine="local",
        hub_machine="local",
        worktree_root=str(tmp_path / "wt"),
        default_repo=str(repo_dir),
        agents_dir=str(custom_agents),
        teams_dir=str(TEAMS_DIR),
        max_concurrent_runs=4,
    )
    app = create_app(
        db_path=tmp_path / "assign.db",
        hub_token=HUB_TOKEN,
        hub_machine="local",
        teams_dir=TEAMS_DIR,
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    hub = HubClient("http://testserver", HUB_TOKEN, transport=transport)
    long_desc = "D" * 1300
    bd = FakeBeadsClient(
        {
            "herdr-1": {"title": "First backend bead", "description": long_desc},
            "herdr-2": {"title": "Second queued bead", "description": "Queued behind herdr-1"},
            "herdr-3": {"title": "Third missing agent bead", "description": "Needs spawn fallback"},
        }
    )
    hc = ScriptedHcRunner()

    try:
        # Seed persistent Lead (michael) and persistent teammate (hanno)
        lead_run = hub.create_run_intent(
            "",
            "michael",
            "local",
            project="herdr-app",
            terminal="t1",
            is_temp=False,
        )
        hub.update_run(lead_run["id"], status="running")

        hanno_run = hub.create_run_intent(
            "",
            "hanno",
            "local",
            project="herdr-app",
            terminal="t2",
            lead_addr="t1",
            is_temp=False,
        )
        hub.update_run(
            hanno_run["id"],
            status="running",
            notified_idle_turn=2,
            idle_since="2026-04-10T10:00:00+00:00",
        )

        hc.ls_terminals = [
            {
                "address": "t1",
                "state": "live",
                "status": "idle",
                "labels": {
                    "team.run": lead_run["id"],
                    "team.agent": "michael",
                    "team.project": "herdr-app",
                    "team.lead": "1",
                    "team.persistent": "1",
                },
            },
            {
                "address": "t2",
                "state": "live",
                "status": "idle",
                "labels": {
                    "team.run": hanno_run["id"],
                    "team.agent": "hanno",
                    "team.project": "herdr-app",
                    "team.persistent": "1",
                    "team.parent": "t1",
                },
            },
        ]

        # 1. `team assign hanno herdr-1` reuses idle live persistent Hanno with zero `hc run` calls
        monkeypatch.setenv("HC_TERMINAL_ID", "t1")
        monkeypatch.setenv("TEAM_AGENT_NAME", "michael")
        monkeypatch.setenv("TEAM_RUN_ID", lead_run["id"])
        rc1 = cli.main(
            ["assign", "hanno", "herdr-1", "--project", "herdr-app", "--note", "Prioritize tests", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[custom_agents],
        )
        assert rc1 == 0
        out1 = json.loads(capsys.readouterr().out)
        assert out1["assigned"] is True
        assert out1["reused"] is True
        assert out1["agent"] == "hanno"
        assert out1["bead_id"] == "herdr-1"
        assert out1["terminal"] == "core:local-core-1/t2"
        assert out1["run_id"] == hanno_run["id"]
        assert out1["sent"] is True
        assert out1["queued"] is False
        assert out1["message"]["kind"] == "dispatch"
        assert out1["message"]["status"] == "delivered"
        assert not out1["message"]["body"].startswith("[kind=")
        assert "Assigned bead herdr-1: First backend bead" in out1["message"]["body"]
        assert "Note: Prioritize tests" in out1["message"]["body"]
        assert "team beads show herdr-1" in out1["message"]["body"]
        assert "team complete herdr-1 --outcome review|done" in out1["message"]["body"]
        assert "D" * 1201 not in out1["message"]["body"]
        assert not any(len(c) > 1 and c[1] == "run" for c in hc.calls)

        assert bd.issues["herdr-1"]["status"] == "in_progress"
        assert bd.issues["herdr-1"]["assignee"] == "hanno"
        assert "agent:hanno" in bd.issues["herdr-1"]["labels"]
        assert "project:herdr-app" in bd.issues["herdr-1"]["labels"]

        bound_hanno = hub.get_run(hanno_run["id"])
        assert bound_hanno["bead_id"] == "herdr-1"
        assert bound_hanno["notified_idle_turn"] == -1
        assert bound_hanno["idle_since"] is None

        # 2. `team assign hanno herdr-2` while Hanno is working on herdr-1 -> queues FIFO & preserves bead_id=herdr-1
        hc.ls_terminals[1]["status"] = "working"

        def busy_hanno(argv: list[str]) -> subprocess.CompletedProcess[str]:
            if "--if" in argv and "t2" in argv:
                return subprocess.CompletedProcess(
                    argv,
                    1,
                    stdout=json.dumps({"error": {"kind": "status_mismatch", "message": "terminal is working"}}),
                    stderr="",
                )
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")

        hc.send_handler = busy_hanno
        rc2 = cli.main(
            ["assign", "hanno", "herdr-2", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[custom_agents],
        )
        assert rc2 == 0
        out2 = json.loads(capsys.readouterr().out)
        assert out2["assigned"] is True
        assert out2["reused"] is True
        assert out2["sent"] is False
        assert out2["queued"] is True
        assert out2["message"]["status"] == "queued"
        assert out2["message"]["kind"] == "dispatch"
        assert out2["message"]["bead_id"] == "herdr-2"
        assert out2["message"]["run_id"] == hanno_run["id"]
        assert not any(len(c) > 1 and c[1] == "run" for c in hc.calls)

        assert bd.issues["herdr-2"]["status"] == "in_progress"
        assert bd.issues["herdr-2"]["assignee"] == "hanno"
        # Existing active bead binding must NOT be clobbered!
        assert hub.get_run(hanno_run["id"])["bead_id"] == "herdr-1"

        # 3. `complete_bead` on persistent Hanno keeps status="running", clears bead_id="", and notifies Lead
        hc.send_handler = None
        hc.ls_terminals[0]["status"] = "idle"
        monkeypatch.setenv("HC_TERMINAL_ID", "t2")
        monkeypatch.setenv("TEAM_AGENT_NAME", "hanno")
        monkeypatch.setenv("TEAM_RUN_ID", hanno_run["id"])

        rc3 = cli.main(
            ["complete", "herdr-1", "--outcome", "review", "--note", "Ready for review", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
        )
        assert rc3 == 0
        out3 = json.loads(capsys.readouterr().out)
        assert out3["run"]["status"] == "running"
        assert out3["run"]["bead_id"] == ""
        assert out3["run"]["idle_since"] is None
        assert out3["run"]["notified_idle_turn"] == -1
        assert "stage:review" in bd.issues["herdr-1"]["labels"]

        lead_notices = [m for m in hub.list_messages(bead_id="herdr-1") if m["kind"] == "report"]
        assert len(lead_notices) == 1
        assert lead_notices[0]["to_addr"] == "core:local-core-1/t1"
        assert "hanno completed bead herdr-1 (outcome: review)." in lead_notices[0]["body"]

        # 4. `team assign` fails with `no_live_persistent_agent` when missing, and spawns with `--spawn-if-missing`
        monkeypatch.setenv("HC_TERMINAL_ID", "t1")
        monkeypatch.setenv("TEAM_AGENT_NAME", "michael")
        monkeypatch.setenv("TEAM_RUN_ID", lead_run["id"])
        rc_missing = cli.main(
            ["assign", "coder", "herdr-3", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
        )
        assert rc_missing == 1
        err_missing = json.loads(capsys.readouterr().out)
        assert err_missing["error"] == "no_live_persistent_agent"
        assert err_missing["agent"] == "coder"
        assert err_missing["bead_id"] == "herdr-3"

        rc_spawn = cli.main(
            ["assign", "coder", "herdr-3", "--project", "herdr-app", "--spawn-if-missing", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc,
            agent_dirs=[AGENTS_DIR],
        )
        assert rc_spawn == 0
        out_spawn = json.loads(capsys.readouterr().out)
        assert out_spawn["assigned"] is True
        assert out_spawn["reused"] is False
        assert out_spawn["spawned"] is True
        assert out_spawn["agent"] == "coder"
        assert out_spawn["bead_id"] == "herdr-3"
        assert any(len(c) > 1 and c[1] == "run" for c in hc.calls)
    finally:
        hub.close()
        app.state.store.close()


def test_lead_prompts_instruct_team_assign_before_team_spawn() -> None:
    lead_instr = cli._format_lead_instructions(machine="dev-host-1", repo_path="/repo", project="herdr-app")
    assert "team assign" in lead_instr
    assert "team spawn" in lead_instr
    assert lead_instr.index("team assign") < lead_instr.index("team spawn")

    override = cli._format_herdr_runtime_override()
    assert "team assign" in override
    assert "team spawn" in override
    assert override.index("team assign") < override.index("team spawn")

    for slug in ("orchestrator", "planner"):
        text = (AGENTS_DIR / f"{slug}.md").read_text(encoding="utf-8")
        assert "team assign" in text
        assert "team spawn" in text
        assert text.index("team assign") < text.index("team spawn")


def test_three_core_spawn_origin_qualifies_lead_and_never_passes_core_id_to_hc(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from herdr_team import herdr, worktrees
    from herdr_team.identity import InvalidIdentityError

    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    hc.core_id = "origin-core-A"
    hc.core_name = "origin-a"
    hc.machines = [{"id": "remote-core-B", "name": "alias-b", "state": "connected"}]
    hc.existing_remote_dirs = {"/srv/remote-repo"}

    # Bare HC_TERMINAL_ID and bare --lead/--parent qualify on invoking core:origin-core-A BEFORE crossing hosts!
    monkeypatch.setenv("HC_TERMINAL_ID", "t12")
    monkeypatch.setenv("TEAM_AGENT_NAME", "planner")

    rc = cli.main(
        [
            "spawn",
            "coder",
            "bd-1",
            "--on",
            "alias-b",
            "--repo",
            "/srv/remote-repo",
            "--lead",
            "t12",
            "--parent",
            "t12",
            "--no-worktree",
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
    assert run["machine"] == "core:remote-core-B"
    assert run["terminal"] == "core:remote-core-B/t1"
    assert run["lead_addr"] == "core:origin-core-A/t12"
    assert out["terminal"] == "core:remote-core-B/t1"

    # Assert exact hc argv never contains core:<id> on --on
    hc_run_call = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    assert hc_run_call[hc_run_call.index("--on") + 1] == "alias-b"
    assert not any(arg == "core:remote-core-B" for arg in hc_run_call)
    assert "team.parent=core:origin-core-A/t12" in hc_run_call

    sep = hc_run_call.index("--")
    sys_prompt = hc_run_call[sep + 1 :][hc_run_call[sep + 1 :].index("--append-system-prompt") + 1]
    assert "TEAM_MACHINE=core:remote-core-B" in sys_prompt
    assert "TEAM_LEAD_ADDR=core:origin-core-A/t12" in sys_prompt

    for exec_call in [c for c in hc.calls if len(c) > 1 and c[1] == "exec"]:
        assert exec_call[exec_call.index("--on") + 1] == "alias-b"
        assert not any("core:remote-core-B" in a for a in exec_call)

    msgs = hub.list_messages(bead_id="bd-1")
    assert len(msgs) == 1
    assert msgs[0]["from_addr"] == "core:origin-core-A/t12"
    assert msgs[0]["to_addr"] == "core:remote-core-B/t1"

    # Boundary guards forbid handing raw core:<id> directly to hc --on or hc send
    with pytest.raises(InvalidIdentityError):
        herdr.hc_exec(["pwd"], on="core:remote-core-B", runner=hc)
    with pytest.raises(InvalidIdentityError):
        herdr.hc_run(["claude"], name="bad", cwd="/tmp", on="core:remote-core-B", runner=hc)
    with pytest.raises(InvalidIdentityError):
        herdr.hc_send("core:remote-core-B/t1", "hi", runner=hc)
    with pytest.raises(worktrees.WorktreeError):
        worktrees.ensure_repo_dir("/srv/remote-repo", machine="core:remote-core-B", runner=hc)


def test_team_launch_uses_actual_lead_core_for_spawned_and_reused_leads(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("TEAM_IS_TEMP", raising=False)
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)

    repo_dir = tmp_path / "repo"
    _init_git_repo(repo_dir)
    custom_agents = tmp_path / "agents"
    custom_agents.mkdir()
    for slug, role in (("michael", "Orchestrator"), ("ilsa", "Implementer")):
        (custom_agents / f"{slug}.md").write_text(
            f"---\nslug: {slug}\nname: {slug.title()}\nharness: claude\nmodel: sonnet\nrole: {role}\n---\n\nWork.\n",
            encoding="utf-8",
        )
    custom_teams = tmp_path / "teams"
    custom_teams.mkdir()
    (custom_teams / "xhost.yaml").write_text(
        f"""slug: xhost
name: Cross-Host Team
project: xproj
repo: {repo_dir}
default_machine: local
launch_mode: team
lead: michael
members:
  - agent: michael
    role: Orchestrator
    count: 1
    auto_spawn: true
  - agent: ilsa
    role: Implementer
    count: 1
    auto_spawn: true
    machine: alias-b
""",
        encoding="utf-8",
    )

    cfg = TeamConfig(
        default_machine="local",
        hub_machine="local",
        default_repo=str(repo_dir),
        worktree_root=str(tmp_path / "wt"),
        agents_dir=str(custom_agents),
        teams_dir=str(custom_teams),
        repos={"alias-b": "/srv/remote-repo"},
    )
    app = create_app(
        db_path=tmp_path / "xhost.db",
        hub_token=HUB_TOKEN,
        teams_dir=custom_teams,
        start_scheduler=False,
    )
    hub = HubClient("http://testserver", HUB_TOKEN, transport=SyncASGITransport(app))
    bd = FakeBeadsClient()
    hc = ScriptedHcRunner()
    hc.core_id = "lead-core-A"
    hc.core_name = "lead-a"
    hc.machines = [{"id": "worker-core-B", "name": "alias-b", "state": "connected"}]
    hc.existing_remote_dirs = {"/srv/remote-repo"}

    try:
        # 1. Spawned lead on core:lead-core-A spawns worker on core:worker-core-B with lead/parent = core:lead-core-A/t1
        rc1 = cli.main(
            ["teams", "launch", "xhost", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,  # type: ignore[arg-type]
            hc_runner=hc,
            agent_dirs=[custom_agents],
            team_dirs=[custom_teams],
        )
        assert rc1 == 0
        out1 = json.loads(capsys.readouterr().out)
        assert out1["lead_terminal"] == "core:lead-core-A/t1"
        assert out1["runs"][1]["run"]["machine"] == "core:worker-core-B"
        assert out1["runs"][1]["run"]["terminal"] == "core:worker-core-B/t2"
        assert out1["runs"][1]["run"]["lead_addr"] == "core:lead-core-A/t1"

        # 2. Reused lead on core:lead-core-A/t1, worker missing -> new worker still gets lead=core:lead-core-A/t1
        hub.update_run(out1["runs"][1]["run"]["id"], status="aborted")
        hc.ls_terminals = [{"address": "t1", "state": "live", "status": "idle"}]
        hc.calls.clear()
        rc2 = cli.main(
            ["teams", "launch", "xhost", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,  # type: ignore[arg-type]
            hc_runner=hc,
            agent_dirs=[custom_agents],
            team_dirs=[custom_teams],
        )
        assert rc2 == 0
        out2 = json.loads(capsys.readouterr().out)
        assert out2["lead_terminal"] == "core:lead-core-A/t1"
        assert out2["reused"][0]["terminal"] == "core:lead-core-A/t1"
        assert out2["runs"][0]["run"]["lead_addr"] == "core:lead-core-A/t1"
        worker_run_call = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
        assert worker_run_call[worker_run_call.index("--on") + 1] == "alias-b"
        assert "team.parent=core:lead-core-A/t1" in worker_run_call
    finally:
        hub.close()
        app.state.store.close()
