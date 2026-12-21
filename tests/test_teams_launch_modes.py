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
    FailingBeadsClient,
    ScriptedHcRunner,
    _init_git_repo,
)


def test_teams_launch_lead_and_fanout_modes(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]

    # 1. Lead mode: roster injected into planner's system prompt
    rc_lead = cli.main(
        ["teams", "launch", "coding", "bd-1", "--on", "local", "--mode", "lead", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
        team_dirs=[TEAMS_DIR],
    )
    assert rc_lead == 0
    lead_out = json.loads(capsys.readouterr().out)
    assert lead_out["mode"] == "lead"
    assert len(lead_out["runs"]) == 1
    assert lead_out["runs"][0]["run"]["agent"] == "planner"

    hc_run_call = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    sys_prompt_idx = hc_run_call.index("--append-system-prompt") + 1
    sys_prompt = hc_run_call[sys_prompt_idx]
    assert "Team Preset: Coding Team (coding)" in sys_prompt
    assert "Team Roster:" in sys_prompt
    assert "- coder (role: Implementer" in sys_prompt

    # 2. Fanout mode: creates child beads with parent_id and spawns workers
    # Create a multi-member preset in tmp_path/teams with auto_spawn=True and count=2
    custom_teams_dir = env_setup["tmp_path"] / "custom_teams"
    custom_teams_dir.mkdir()
    (custom_teams_dir / "swarm.yaml").write_text(
        """slug: swarm
name: Swarm Team
launch_mode: fanout
members:
  - agent: coder
    role: Worker
    count: 2
    auto_spawn: true
    prompt: Implement sub-part
  - agent: reviewer
    role: Auditor
    count: 1
    auto_spawn: false
""",
        encoding="utf-8",
    )

    rc_fan = cli.main(
        ["teams", "launch", "swarm", "bd-2", "--on", "local", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
        team_dirs=[custom_teams_dir],
    )
    assert rc_fan == 0
    fan_out = json.loads(capsys.readouterr().out)
    assert fan_out["mode"] == "fanout"
    assert fan_out["parent_bead"] == "bd-2"
    assert len(fan_out["runs"]) == 2

    child_ids = [r["run"]["bead_id"] for r in fan_out["runs"]]
    assert len(set(child_ids)) == 2
    for cid in child_ids:
        assert bd.issues[cid]["parent_id"] == "bd-2"
        assert bd.issues[cid]["status"] == "in_progress"


def test_adhoc_teams_launch_lead_grants_lead_label_and_blocks_leaf_workers(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    repo_dir = env_setup["repo_dir"]
    no_bd = FailingBeadsClient()

    # 1. Ad-hoc `team teams launch coding --on local --repo <repo> --mode lead` (no bead_id)
    rc_lead = cli.main(
        ["teams", "launch", "coding", "--on", "local", "--repo", str(repo_dir), "--mode", "lead", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=no_bd,  # type: ignore[arg-type]
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
        team_dirs=[TEAMS_DIR],
    )
    assert rc_lead == 0
    lead_out = json.loads(capsys.readouterr().out)
    assert lead_out["mode"] == "lead"
    lead_run = lead_out["runs"][0]["run"]
    lead_run_id = lead_run["id"]
    lead_term = lead_run["terminal"]
    assert lead_run["agent"] == "planner"
    assert lead_run["bead_id"] == ""
    assert lead_run["status"] == "running"
    assert lead_run["worktree_kept"] is False

    hc_run_call = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    assert "team.lead=1" in hc_run_call
    assert "team.temp=1" not in hc_run_call
    sep = hc_run_call.index("--")
    harness_argv = hc_run_call[sep + 1 :]
    assert harness_argv[-2] == "--append-system-prompt"
    sys_prompt = harness_argv[-1]
    assert "Team Preset: Coding Team (coding)" in sys_prompt
    assert "Team Roster:" in sys_prompt
    assert "team beads create" in sys_prompt
    assert "team spawn" in sys_prompt

    # 2. Lead terminal (team.lead=1, NOT team.temp=1) CAN call `team spawn` to delegate a bead
    monkeypatch.setenv("HC_TERMINAL_ID", lead_term)
    hc.ls_terminals = [
        {
            "address": lead_term,
            "state": "live",
            "labels": {"team.run": lead_run_id, "team.agent": "planner", "team.lead": "1"},
        }
    ]
    rc_delegate = cli.main(
        ["spawn", "coder", "bd-1", "--on", "local", "--repo", str(repo_dir), "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_delegate == 0
    worker_out = json.loads(capsys.readouterr().out)
    worker_term = worker_out["run"]["terminal"]

    # 3. Leaf worker (team.temp=1 via hc get) is BLOCKED from calling both `team spawn` and `team teams launch`
    monkeypatch.setenv("HC_TERMINAL_ID", worker_term)
    rc_leaf_spawn = cli.main(
        ["spawn", "reviewer", "bd-2", "--on", "local", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_leaf_spawn == 1
    assert json.loads(capsys.readouterr().out)["error"] == "recursive_spawn_blocked"

    rc_leaf_team = cli.main(
        ["teams", "launch", "coding", "--on", "local", "--repo", str(repo_dir), "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
        team_dirs=[TEAMS_DIR],
    )
    assert rc_leaf_team == 1
    assert json.loads(capsys.readouterr().out)["error"] == "recursive_spawn_blocked"


def test_adhoc_teams_launch_fanout_without_bead_and_with_task(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    hc = env_setup["hc"]
    repo_dir = env_setup["repo_dir"]
    no_bd = FailingBeadsClient()

    rc = cli.main(
        [
            "teams",
            "launch",
            "coding",
            "--on",
            "local",
            "--repo",
            str(repo_dir),
            "--mode",
            "fanout",
            "--task",
            "Audit codebase architecture",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=no_bd,  # type: ignore[arg-type]
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
        team_dirs=[TEAMS_DIR],
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["team"] == "coding"
    assert out["mode"] == "fanout"
    assert out["parent_bead"] is None
    assert len(out["runs"]) >= 1

    # Inspect team preset coding.yaml members: auto_spawn or all members spawned ad-hoc
    for spawned in out["runs"]:
        run = spawned["run"]
        assert run["bead_id"] == ""
        assert run["worktree"] == ""
        assert run["worktree_kept"] is False
        assert run["status"] == "running"

    run_calls = [c for c in hc.calls if len(c) > 1 and c[1] == "run"]
    assert len(run_calls) == len(out["runs"])
    # Verify initial task prompt and roster are passed
    for call, spawned in zip(run_calls, out["runs"]):
        sep = call.index("--")
        harness_argv = call[sep + 1 :]
        assert "Audit codebase architecture" in harness_argv[-1]
        if spawned["run"]["agent"] == "planner":
            assert "team.lead=1" in call
        else:
            assert "team.temp=1" in call


def test_teams_launch_mode_team_spawns_persistent_floor_and_reuses_live_members(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("TEAM_IS_TEMP", raising=False)
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)

    repo_dir = tmp_path / "cloaks-repo"
    _init_git_repo(repo_dir)

    custom_agents = tmp_path / "agents"
    custom_agents.mkdir()
    for slug, role, harness, model in (
        ("michael", "Orchestrator", "claude", "sonnet"),
        ("ilsa", "Designer", "claude", "sonnet"),
        ("liesel", "Writer", "claude", "sonnet"),
    ):
        (custom_agents / f"{slug}.md").write_text(
            f"---\nslug: {slug}\nname: {slug.title()}\nharness: {harness}\nmodel: {model}\nrole: {role}\n---\n\nWork on {slug}.\n",
            encoding="utf-8",
        )

    custom_teams = tmp_path / "teams"
    custom_teams.mkdir()
    (custom_teams / "cloaks.yaml").write_text(
        f"""slug: cloaks
name: Cloaks Team
project: cloaks-in-the-dark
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
    role: Designer
    count: 1
    auto_spawn: true
  - agent: liesel
    role: Writer
    count: 1
    auto_spawn: true
""",
        encoding="utf-8",
    )

    # Set max_concurrent_runs=1 to prove persistent team startup (3 agents) does NOT hit temp cap!
    cfg = TeamConfig(
        default_machine="local",
        hub_machine="local",
        worktree_root=str(tmp_path / "wt"),
        default_repo=str(repo_dir),
        agents_dir=str(custom_agents),
        teams_dir=str(custom_teams),
        max_concurrent_runs=1,
    )
    app = create_app(
        db_path=tmp_path / "team_mode.db",
        hub_token=HUB_TOKEN,
        hub_machine="local",
        max_concurrent_runs=1,
        teams_dir=custom_teams,
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    hub = HubClient("http://testserver", HUB_TOKEN, transport=transport)
    bd = FailingBeadsClient()
    hc = ScriptedHcRunner()

    try:
        # 1. First launch: spawns Lead (michael) first, then ilsa & liesel as persistent under michael
        rc1 = cli.main(
            ["teams", "launch", "cloaks", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,  # type: ignore[arg-type]
            hc_runner=hc,
            agent_dirs=[custom_agents],
            team_dirs=[custom_teams],
        )
        assert rc1 == 0
        out1 = json.loads(capsys.readouterr().out)
        assert out1["mode"] == "team"
        assert out1["team"] == "cloaks"
        assert out1["project"] == "cloaks-in-the-dark"
        assert out1["reused"] == []
        assert len(out1["runs"]) == 3

        lead_res = out1["runs"][0]
        assert lead_res["run"]["agent"] == "michael"
        assert lead_res["run"]["is_temp"] is False
        assert out1["lead_terminal"] == lead_res["terminal"] == "core:local-core-1/t1"

        ilsa_res = out1["runs"][1]
        liesel_res = out1["runs"][2]
        assert ilsa_res["run"]["agent"] == "ilsa"
        assert ilsa_res["run"]["is_temp"] is False
        assert ilsa_res["run"]["lead_addr"] == "core:local-core-1/t1"
        assert ilsa_res["run"]["bead_id"] == ""
        assert liesel_res["run"]["agent"] == "liesel"
        assert liesel_res["run"]["is_temp"] is False
        assert liesel_res["run"]["lead_addr"] == "core:local-core-1/t1"
        assert liesel_res["run"]["bead_id"] == ""

        run_calls = [c for c in hc.calls if len(c) > 1 and c[1] == "run"]
        assert len(run_calls) == 3
        # Lead call
        assert "team.lead=1" in run_calls[0]
        assert "team.persistent=1" in run_calls[0]
        assert "team.temp=1" not in run_calls[0]
        assert "team.parent=core:local-core-1/t1" not in run_calls[0]
        # Teammate calls
        for tm_call in run_calls[1:]:
            assert "team.persistent=1" in tm_call
            assert "team.temp=1" not in tm_call
            assert "team.lead=1" not in tm_call
            assert "team.parent=core:local-core-1/t1" in tm_call
            assert "team.project=cloaks-in-the-dark" in tm_call

        # Floor roster note sent to Lead terminal (observer-local route "t1", canonical teammates)
        send_calls = [c for c in hc.calls if len(c) > 1 and c[1] == "send"]
        assert len(send_calls) == 1
        assert send_calls[0][3] == "--"
        assert send_calls[0][4] == "t1"
        assert "[kind=note: terminal, do not reply with ack]" in send_calls[0][5]
        assert "ilsa -> core:local-core-1/t2 (Designer)" in send_calls[0][5]
        assert "liesel -> core:local-core-1/t3 (Writer)" in send_calls[0][5]

        # 2. Simulate all 3 terminals live in `hc ls`, then re-launch: zero duplicate spawns!
        hc.ls_terminals = [
            {
                "address": "t1",
                "state": "live",
                "labels": {
                    "team.run": lead_res["run"]["id"],
                    "team.agent": "michael",
                    "team.project": "cloaks-in-the-dark",
                    "team.lead": "1",
                    "team.persistent": "1",
                },
            },
            {
                "address": "t2",
                "state": "live",
                "labels": {
                    "team.run": ilsa_res["run"]["id"],
                    "team.agent": "ilsa",
                    "team.project": "cloaks-in-the-dark",
                    "team.persistent": "1",
                    "team.parent": "core:local-core-1/t1",
                },
            },
            {
                "address": "t3",
                "state": "live",
                "labels": {
                    "team.run": liesel_res["run"]["id"],
                    "team.agent": "liesel",
                    "team.project": "cloaks-in-the-dark",
                    "team.persistent": "1",
                    "team.parent": "core:local-core-1/t1",
                },
            },
        ]
        hc.calls.clear()
        rc2 = cli.main(
            ["teams", "launch", "cloaks", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,  # type: ignore[arg-type]
            hc_runner=hc,
            agent_dirs=[custom_agents],
            team_dirs=[custom_teams],
        )
        assert rc2 == 0
        out2 = json.loads(capsys.readouterr().out)
        assert out2["mode"] == "team"
        assert out2["lead_terminal"] == "core:local-core-1/t1"
        assert out2["runs"] == []
        assert [r["agent"] for r in out2["reused"]] == ["michael", "ilsa", "liesel"]
        assert not any(len(c) > 1 and c[1] == "run" for c in hc.calls)
        assert not any(len(c) > 1 and c[1] == "send" for c in hc.calls)
    finally:
        hub.close()
        app.state.store.close()


def test_teams_launch_mode_team_reuses_remote_terminals_without_labels_and_beyond_200_runs(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("TEAM_IS_TEMP", raising=False)
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)

    custom_agents = tmp_path / "agents"
    custom_agents.mkdir()
    for slug, role in (
        ("michael", "Orchestrator"),
        ("ilsa", "Designer"),
        ("liesel", "Writer"),
    ):
        (custom_agents / f"{slug}.md").write_text(
            f"---\nslug: {slug}\nname: {slug.title()}\nharness: claude\nmodel: sonnet\nrole: {role}\n---\n\nWork.\n",
            encoding="utf-8",
        )

    custom_teams = tmp_path / "teams"
    custom_teams.mkdir()
    (custom_teams / "cloaks.yaml").write_text(
        """slug: cloaks
name: Cloaks Team
project: cloaks-in-the-dark
repo: /home/dev/work/cloaks
default_machine: dev-host-1
launch_mode: team
lead: michael
members:
  - agent: michael
    role: Orchestrator
    count: 1
    auto_spawn: true
  - agent: ilsa
    role: Designer
    count: 1
    auto_spawn: true
  - agent: liesel
    role: Writer
    count: 1
    auto_spawn: true
""",
        encoding="utf-8",
    )

    cfg = TeamConfig(
        default_machine="dev-host-1",
        hub_machine="dev-host-1",
        worktree_root="/home/dev/work/.herdr-worktrees",
        default_repo="/home/dev/work/cloaks",
        agents_dir=str(custom_agents),
        teams_dir=str(custom_teams),
        max_concurrent_runs=8,
    )
    app = create_app(
        db_path=tmp_path / "remote_reuse.db",
        hub_token=HUB_TOKEN,
        hub_machine="dev-host-1",
        teams_dir=custom_teams,
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    hub = HubClient("http://testserver", HUB_TOKEN, transport=transport)
    bd = FailingBeadsClient()
    hc = ScriptedHcRunner()
    hc.machines = [{"id": "dev-host-1-core", "name": "dev-host-1", "state": "connected"}]
    hc.existing_remote_dirs = {"/home/dev/work/cloaks"}

    try:
        # Active persistent runs on dev-host-1 created before >200 historical completed runs
        lead_run = hub.create_run_intent(
            "",
            "michael",
            "core:dev-host-1-core",
            project="cloaks-in-the-dark",
            terminal="core:dev-host-1-core/t1",
            is_temp=False,
            harness="claude",
            model="sonnet",
            bypass_permissions=False,
        )
        hub.update_run(lead_run["id"], status="running")

        ilsa_run = hub.create_run_intent(
            "",
            "ilsa",
            "core:dev-host-1-core",
            project="cloaks-in-the-dark",
            terminal="core:dev-host-1-core/t2",
            lead_addr="core:dev-host-1-core/t1",
            is_temp=False,
            harness="claude",
            model="sonnet",
            bypass_permissions=False,
        )
        hub.update_run(ilsa_run["id"], status="running")

        # Live temp run on dev-host-1/t3 for liesel MUST NOT be reused as persistent
        liesel_temp_run = hub.create_run_intent(
            "bd-99",
            "liesel",
            "dev-host-1",
            project="cloaks-in-the-dark",
            terminal="dev-host-1/t3",
            lead_addr="dev-host-1/t1",
            is_temp=True,
        )
        hub.update_run(liesel_temp_run["id"], status="running")

        # Insert 210 newer completed runs so default limit=200 would have truncated the active runs
        for idx in range(210):
            hist = hub.create_run_intent(
                f"bd-hist-{idx}",
                "coder",
                "dev-host-1",
                terminal=f"dev-host-1/t{100 + idx}",
                is_temp=True,
            )
            hub.update_run(hist["id"], status="completed", outcome="done")

        # Simulate remote `hc ls --all --json` returning labels=None / {} for remote terminals
        hc.ls_terminals = [
            {"address": "dev-host-1/t1", "state": "live", "labels": None},
            {"address": "dev-host-1/t2", "state": "live", "labels": {}},
            {"address": "dev-host-1/t3", "state": "live", "labels": None},
        ]
        hc.next_term_idx = 4

        rc = cli.main(
            ["teams", "launch", "cloaks", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,  # type: ignore[arg-type]
            hc_runner=hc,
            agent_dirs=[custom_agents],
            team_dirs=[custom_teams],
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["mode"] == "team"
        assert out["lead_terminal"] == "core:dev-host-1-core/t1"

        reused_by_agent = {r["agent"]: r for r in out["reused"]}
        assert set(reused_by_agent.keys()) == {"michael", "ilsa"}
        assert reused_by_agent["michael"]["terminal"] == "core:dev-host-1-core/t1"
        assert reused_by_agent["michael"]["run_id"] == lead_run["id"]
        assert reused_by_agent["michael"]["machine"] == "core:dev-host-1-core"
        assert reused_by_agent["michael"]["project"] == "cloaks-in-the-dark"
        assert reused_by_agent["michael"]["is_lead"] is True
        assert reused_by_agent["ilsa"]["terminal"] == "core:dev-host-1-core/t2"
        assert reused_by_agent["ilsa"]["run_id"] == ilsa_run["id"]
        assert reused_by_agent["ilsa"]["machine"] == "core:dev-host-1-core"
        assert reused_by_agent["ilsa"]["project"] == "cloaks-in-the-dark"

        # Only liesel (whose existing terminal was temp) should be spawned cleanly
        assert len(out["runs"]) == 1
        assert out["runs"][0]["run"]["agent"] == "liesel"
        assert out["runs"][0]["run"]["is_temp"] is False
        assert out["runs"][0]["terminal"] == "core:dev-host-1-core/t4"
        run_calls = [c for c in hc.calls if len(c) > 1 and c[1] == "run"]
        assert len(run_calls) == 1
        assert "team.agent=liesel" in run_calls[0]
        assert "team.parent=core:dev-host-1-core/t1" in run_calls[0]
    finally:
        hub.close()
        app.state.store.close()


def test_launch_team_bypass_permissions_respects_profiles_when_false_and_overrides_all_when_true(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    tmp_path: Path = env_setup["tmp_path"]

    custom_agents = tmp_path / "team_bypass_agents"
    custom_agents.mkdir()
    lead_md = (
        "---\nslug: lead-claude\nname: Lead Claude\nharness: claude\nmodel: sonnet\nrole: Orchestrator\n---\n\nLead.\n"
    )
    agy_md = (
        "---\n"
        "slug: worker-agy\n"
        "name: Worker Agy\n"
        "harness: agy\n"
        "model: gemini-4-neon-high\n"
        "role: Writer\n"
        "bypass_permissions: true\n"
        "---\n\nWrite.\n"
    )
    codex_md = (
        "---\n"
        "slug: worker-codex\n"
        "name: Worker Codex\n"
        "harness: codex\n"
        "model: gpt-5.3-codex\n"
        "role: Reviewer\n"
        "---\n\nReview.\n"
    )
    (custom_agents / "lead-claude.md").write_text(lead_md, encoding="utf-8")
    (custom_agents / "worker-agy.md").write_text(agy_md, encoding="utf-8")
    (custom_agents / "worker-codex.md").write_text(codex_md, encoding="utf-8")

    custom_teams = tmp_path / "team_bypass_teams"
    custom_teams.mkdir()
    (custom_teams / "mixed-squad.yaml").write_text(
        "slug: mixed-squad\n"
        "name: Mixed Squad\n"
        "launch_mode: team\n"
        "lead: lead-claude\n"
        "default_machine: local\n"
        "members:\n"
        "  - agent: lead-claude\n"
        "    role: Orchestrator\n"
        "    count: 1\n"
        "    auto_spawn: true\n"
        "  - agent: worker-agy\n"
        "    role: Writer\n"
        "    count: 1\n"
        "    auto_spawn: true\n"
        "  - agent: worker-codex\n"
        "    role: Reviewer\n"
        "    count: 1\n"
        "    auto_spawn: true\n",
        encoding="utf-8",
    )

    def _run_argvs_since(start_idx: int) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for c in hc.calls[start_idx:]:
            if len(c) > 1 and c[1] == "run":
                sep = c.index("--")
                argv = c[sep + 1 :]
                out[argv[0]] = argv
        return out

    # 1. bypass_permissions=False (default): respects each agent's saved profile
    calls_before_1 = len(hc.calls)
    rc1 = cli.main(
        ["teams", "launch", "mixed-squad", "--mode", "team", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[custom_agents],
        team_dirs=[custom_teams],
    )
    assert rc1 == 0
    capsys.readouterr()

    argvs_1 = _run_argvs_since(calls_before_1)
    assert set(argvs_1.keys()) == {"claude", "agy", "codex"}
    assert "--dangerously-skip-permissions" not in argvs_1["claude"]
    assert "--dangerously-skip-permissions" in argvs_1["agy"]
    assert "--dangerously-bypass-approvals-and-sandbox" not in argvs_1["codex"]

    # Clear live terminals so next team launch spawns fresh terminals
    for r in hub.list_runs(status="running", limit=100):
        hub.update_run(r["id"], status="completed", outcome="done")

    # 2. --bypass-permissions (bypass_permissions=True): overrides ALL spawned members without touching disk
    calls_before_2 = len(hc.calls)
    rc2 = cli.main(
        ["teams", "launch", "mixed-squad", "--mode", "team", "--bypass-permissions", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[custom_agents],
        team_dirs=[custom_teams],
    )
    assert rc2 == 0
    capsys.readouterr()

    argvs_2 = _run_argvs_since(calls_before_2)
    assert set(argvs_2.keys()) == {"claude", "agy", "codex"}
    assert "--dangerously-skip-permissions" in argvs_2["claude"]
    assert "--dangerously-skip-permissions" in argvs_2["agy"]
    assert "--dangerously-bypass-approvals-and-sandbox" in argvs_2["codex"]

    # Saved files on disk remain completely untouched
    assert (custom_agents / "lead-claude.md").read_text(encoding="utf-8") == lead_md
    assert (custom_agents / "worker-agy.md").read_text(encoding="utf-8") == agy_md
    assert (custom_agents / "worker-codex.md").read_text(encoding="utf-8") == codex_md
