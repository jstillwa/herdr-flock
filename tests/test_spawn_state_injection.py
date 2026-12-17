"""Integration tests for spawn prompt assembly, agent state injection, config CLI, and diffs."""

from __future__ import annotations

import json
from typing import Any

import pytest

from herdr_team import cli
from herdr_team.hub_client import HubError
from tests._spawn_fixtures import (
    AGENTS_DIR,
)


def test_project_protocol_state_injection_agy_spawn_and_cli_state_commands(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    repo_dir = env_setup["repo_dir"]

    custom_agents = env_setup["tmp_path"] / "custom_agents"
    custom_agents.mkdir()
    (custom_agents / "liesel.md").write_text(
        """---
slug: liesel
name: Liesel
harness: agy
model: gemini-4-neon-high
role: Writer
extra_args:
  - --dangerously-skip-permissions
---

Write sharp Cold War prose.
""",
        encoding="utf-8",
    )

    custom_teams = env_setup["tmp_path"] / "custom_teams"
    custom_teams.mkdir()
    (custom_teams / "cloaks.yaml").write_text(
        f"""slug: cloaks
name: Cloaks Team
project: cloaks-in-the-dark
repo: {repo_dir}
default_machine: local
launch_mode: fanout
lead: liesel
members:
  - agent: liesel
    role: Writer
    count: 1
    auto_spawn: true
""",
        encoding="utf-8",
    )

    # Seed global role memory via `team state memory <role> --set <file|->`, and confirm removed commands fail
    with pytest.raises(SystemExit) as exc_handoff:
        cli.main(
            [
                "state",
                "handoff",
                "liesel",
                "--title",
                "NCL-10 | Dossier draft",
                "--state",
                "Completed station intro.",
            ],
            cfg=cfg,
            hub_client=hub,
        )
    assert exc_handoff.value.code == 2
    capsys.readouterr()

    with pytest.raises(SystemExit) as exc_append:
        cli.main(
            ["state", "memory", "liesel", "--append", "Old append fact"],
            cfg=cfg,
            hub_client=hub,
        )
    assert exc_append.value.code == 2
    capsys.readouterr()

    mem_file = env_setup["tmp_path"] / "liesel-memory.md"
    mem_file.write_text("Target FK grade 9 for player prose.", encoding="utf-8")
    assert (
        cli.main(
            ["state", "memory", "liesel", "--set", str(mem_file), "--json"],
            cfg=cfg,
            hub_client=hub,
        )
        == 0
    )
    capsys.readouterr()

    assert (
        cli.main(
            ["state", "show", "liesel", "--json"],
            cfg=cfg,
            hub_client=hub,
        )
        == 0
    )
    shown_state = json.loads(capsys.readouterr().out)
    assert shown_state["scope"] == "global"
    assert "handoff_md" not in shown_state
    assert "Target FK grade 9" in shown_state["memory_md"]

    # 1. Standby ad-hoc spawn for agy with --project injects state & protocol, omits --prompt-interactive
    rc_standby = cli.main(
        [
            "spawn",
            "liesel",
            "--on",
            "local",
            "--repo",
            str(repo_dir),
            "--project",
            "cloaks-in-the-dark",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[custom_agents],
    )
    assert rc_standby == 0
    standby_out = json.loads(capsys.readouterr().out)
    assert standby_out["run"]["project"] == "cloaks-in-the-dark"
    call_standby = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    assert "team.project=cloaks-in-the-dark" in call_standby
    sep_standby = call_standby.index("--")
    assert call_standby[sep_standby + 1 :] == [
        "agy",
        "--model",
        "gemini-4-neon-high",
        "--dangerously-skip-permissions",
    ]

    # 2. Task-bound spawn for agy includes --prompt-interactive with Project Beads Protocol + global role memory
    rc_task = cli.main(
        [
            "spawn",
            "liesel",
            "bd-1",
            "--on",
            "local",
            "--repo",
            str(repo_dir),
            "--project",
            "cloaks-in-the-dark",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[custom_agents],
    )
    assert rc_task == 0
    task_out = json.loads(capsys.readouterr().out)
    assert task_out["run"]["project"] == "cloaks-in-the-dark"
    call_task = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    sep_task = call_task.index("--")
    agy_argv = call_task[sep_task + 1 :]
    assert agy_argv[:5] == [
        "agy",
        "--model",
        "gemini-4-neon-high",
        "--dangerously-skip-permissions",
        "--prompt-interactive",
    ]
    combined_prompt = agy_argv[5]
    assert "TEAM_PROJECT=cloaks-in-the-dark" in combined_prompt
    assert "--project cloaks-in-the-dark" in combined_prompt
    assert "Filter board queries with" not in combined_prompt
    assert "# Herdr Flock Worker Protocol" in combined_prompt
    assert "=== ROLE MEMORY ===" in combined_prompt
    assert "Target FK grade 9 for player prose." in combined_prompt
    assert "=== PROJECT AGENT MEMORY" not in combined_prompt
    assert "=== PROJECT HANDOFF" not in combined_prompt
    assert "=== ROLLING AGENT HANDOFF ===" not in combined_prompt
    assert "team state handoff" not in combined_prompt
    assert "team state memory liesel --set <file|->" in combined_prompt
    assert "team beads comment" in combined_prompt

    # 3. `teams launch` defaults project/repo/machine from preset and labels child beads in fanout mode
    rc_launch = cli.main(
        ["teams", "launch", "cloaks", "bd-2", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[custom_agents],
        team_dirs=[custom_teams],
    )
    assert rc_launch == 0
    launch_out = json.loads(capsys.readouterr().out)
    assert launch_out["project"] == "cloaks-in-the-dark"
    child_bead_id = launch_out["runs"][0]["run"]["bead_id"]
    assert "project:cloaks-in-the-dark" in bd.issues[child_bead_id]["labels"]
    assert launch_out["runs"][0]["run"]["project"] == "cloaks-in-the-dark"

    # 4. Global role memory is injected whole without truncation and without any handoff section
    hub.update_agent_state("coder", project="global", memory_md="Global coder memory.")
    rc_global_fb = cli.main(
        ["spawn", "coder", "--on", "local", "--repo", str(repo_dir), "--project", "other-proj", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_global_fb == 0
    capsys.readouterr()
    call_fb = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    fb_sys = call_fb[call_fb.index("--append-system-prompt") + 1]
    assert "=== ROLE MEMORY ===" in fb_sys
    assert "Global coder memory." in fb_sys
    assert "=== GLOBAL HANDOFF ===" not in fb_sys
    assert "=== ROLLING AGENT HANDOFF ===" not in fb_sys


def test_spawn_worker_succeeds_when_get_agent_state_raises_hub_error(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    repo_dir = env_setup["repo_dir"]

    def failing_get_agent_state(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise HubError(500, "simulated hub state outage")

    monkeypatch.setattr(hub, "get_agent_state", failing_get_agent_state)

    rc = cli.main(
        ["spawn", "coder", "--on", "local", "--repo", str(repo_dir), "--project", "cloaks-in-the-dark", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["run"]["status"] == "running"
    assert out["run"]["project"] == "cloaks-in-the-dark"
    call = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    sys_prompt = call[call.index("--append-system-prompt") + 1]
    assert "TEAM_PROJECT=cloaks-in-the-dark" in sys_prompt
    assert "=== GLOBAL AGENT MEMORY (memory.md) ===" not in sys_prompt
    assert "=== PROJECT AGENT MEMORY" not in sys_prompt
    assert "=== PROJECT HANDOFF" not in sys_prompt
    assert "=== GLOBAL HANDOFF ===" not in sys_prompt


def test_spawn_worker_merges_global_and_project_state_and_launch_prefers_orchestrator(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    repo_dir = env_setup["repo_dir"]

    custom_agents = env_setup["tmp_path"] / "orch_agents"
    custom_agents.mkdir()
    (custom_agents / "michael.md").write_text(
        """---
slug: michael
name: Michael
harness: claude
model: sonnet
role: Orchestrator
---

Run the floor across projects.
""",
        encoding="utf-8",
    )
    (custom_agents / "ilsa.md").write_text(
        """---
slug: ilsa
name: Ilsa
harness: claude
model: sonnet
role: Designer
---

Design rules.
""",
        encoding="utf-8",
    )

    custom_teams = env_setup["tmp_path"] / "orch_teams"
    custom_teams.mkdir()
    # Team with empty `lead` where non-orchestrator appears first and michael appears second
    (custom_teams / "cloaks-no-lead.yaml").write_text(
        f"""slug: cloaks-no-lead
name: Cloaks No Lead
project: cloaks-in-the-dark
repo: {repo_dir}
default_machine: local
launch_mode: lead
members:
  - agent: ilsa
    role: Designer
    count: 1
    auto_spawn: false
  - agent: michael
    role: Orchestrator
    count: 1
    auto_spawn: true
""",
        encoding="utf-8",
    )

    # Seed global role memory (and a legacy project-scoped row directly in SQLite to ensure it is ignored)
    hub.update_agent_state(
        "michael",
        project="global",
        memory_md="Global floor rule: escalate only critical calls.",
    )
    app = env_setup["app"]
    with app.state.store._tx() as conn:
        conn.execute(
            "INSERT INTO agent_state (scope, agent, handoff_md, memory_md, updated_at) VALUES (?, ?, ?, ?, ?)",
            (
                "cloaks-in-the-dark",
                "michael",
                "Cloaks handoff: NCL-37 waiting on human playtest.",
                "Cloaks memory: Playtest Edition PDFs live in layout/build/.",
                "2026-01-01T00:00:00Z",
            ),
        )

    # 1. Spawning michael on cloaks-in-the-dark injects ONLY global memory and ignores legacy project state/handoff
    rc_merged = cli.main(
        [
            "spawn",
            "michael",
            "--on",
            "local",
            "--repo",
            str(repo_dir),
            "--project",
            "cloaks-in-the-dark",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[custom_agents],
    )
    assert rc_merged == 0
    capsys.readouterr()
    call_merged = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    merged_prompt = call_merged[call_merged.index("--append-system-prompt") + 1]
    assert "=== ROLE MEMORY ===" in merged_prompt
    assert "Global floor rule: escalate only critical calls." in merged_prompt
    assert "Cloaks memory:" not in merged_prompt
    assert "Cloaks handoff:" not in merged_prompt
    assert "=== PROJECT AGENT MEMORY" not in merged_prompt
    assert "=== PROJECT HANDOFF" not in merged_prompt
    assert "=== GLOBAL HANDOFF ===" not in merged_prompt

    # 2. Spawning michael on flatland injects the exact same global role memory
    rc_fb = cli.main(
        [
            "spawn",
            "michael",
            "--on",
            "local",
            "--repo",
            str(repo_dir),
            "--project",
            "flatland",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[custom_agents],
    )
    assert rc_fb == 0
    capsys.readouterr()
    call_fb = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    fb_prompt = call_fb[call_fb.index("--append-system-prompt") + 1]
    assert "=== ROLE MEMORY ===" in fb_prompt
    assert "Global floor rule: escalate only critical calls." in fb_prompt
    assert "=== GLOBAL HANDOFF ===" not in fb_prompt

    # 3. Spawning without project keeps global role memory injection
    rc_global_only = cli.main(
        ["spawn", "michael", "--on", "local", "--repo", str(repo_dir), "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[custom_agents],
    )
    assert rc_global_only == 0
    capsys.readouterr()
    call_global = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    global_prompt = call_global[call_global.index("--append-system-prompt") + 1]
    assert "=== ROLE MEMORY ===" in global_prompt
    assert "=== ROLLING AGENT HANDOFF ===" not in global_prompt

    # 4. launch_team with empty preset.lead prefers Orchestrator member over first member
    rc_launch = cli.main(
        ["teams", "launch", "cloaks-no-lead", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[custom_agents],
        team_dirs=[custom_teams],
    )
    assert rc_launch == 0
    launch_out = json.loads(capsys.readouterr().out)
    assert launch_out["runs"][0]["run"]["agent"] == "michael"


def test_spawn_worker_places_herdr_runtime_override_after_memory_and_handoff(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    repo_dir = env_setup["repo_dir"]

    hub.update_agent_state(
        "orchestrator",
        project="global",
        memory_md="Global role memory note: check build scripts carefully.",
    )

    rc = cli.main(
        [
            "spawn",
            "orchestrator",
            "--on",
            "local",
            "--repo",
            str(repo_dir),
            "--project",
            "cloaks-in-the-dark",
            "--as-lead",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc == 0
    capsys.readouterr()
    call = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    sys_prompt = call[call.index("--append-system-prompt") + 1]

    idx_mem = sys_prompt.index("Global role memory note: check build scripts carefully.")
    idx_override = sys_prompt.index("# Herdr Flock Lead Protocol")
    assert idx_mem < idx_override
    assert "# Herdr Flock Worker Protocol" not in sys_prompt
    assert "=== ROLLING AGENT HANDOFF ===" not in sys_prompt
    assert "=== GLOBAL HANDOFF ===" not in sys_prompt
    assert "running inside Herdr Team Manager." in sys_prompt
    assert "ALWAYS use `team beads` for the Board" not in sys_prompt
    assert "`team beads create`" in sys_prompt
    assert "`team beads list" in sys_prompt
    assert "`team beads ready" in sys_prompt
    assert "`team beads show" in sys_prompt
    assert "`team beads comment" in sys_prompt
    assert "team.lead=1" in call
    assert "team.role=Orchestrator" in call


def test_spawn_and_assign_bead_pickup_inject_latest_handoff_and_bounded_comments_only(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io

    from herdr_team.agents import ROLE_MEMORY_CHAR_LIMIT

    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    repo_dir = env_setup["repo_dir"]

    # Seed two beads: target bead bd-1 with 7 comments + 2 handoffs, and unrelated bd-2 with its own state
    for i in range(1, 8):
        bd.add_comment("bd-1", f"bd-1 progress comment {i}", author="coder")
    bd.add_comment("bd-2", "UNRELATED-BD2-SECRET-COMMENT", author="reviewer")

    hub.create_handoff(
        bead_id="bd-1",
        agent="coder",
        project="proj-a",
        outcome="review",
        files=["src/old.py"],
        verification={"cmd": "pytest -q", "exit_code": 1},
        next_step="OLD-NEXT-STEP-SUPERSEDED",
    )
    hub.create_handoff(
        bead_id="bd-1",
        agent="coder",
        project="proj-a",
        outcome="review",
        files=["src/auth.py", "tests/test_auth.py"],
        artifacts=["coverage-report"],
        verification={"cmd": "pytest tests/test_auth.py -q", "exit_code": 0},
        next_step="Verify token expiry edge cases.",
    )
    hub.create_handoff(
        bead_id="bd-2",
        agent="reviewer",
        project="proj-a",
        outcome="failed",
        files=["src/unrelated_bd2.py"],
        next_step="UNRELATED-BD2-NEXT-STEP",
    )

    # Role memory via stdin `--set -` near budget limit is injected whole without truncation
    long_mem = "START_MARKER " + ("M" * (ROLE_MEMORY_CHAR_LIMIT - 100)) + " END_MARKER"
    monkeypatch.setattr("sys.stdin", io.StringIO(long_mem))
    assert cli.main(["state", "memory", "coder", "--set", "-", "--json"], cfg=cfg, hub_client=hub) == 0
    capsys.readouterr()

    # Budget rejection via CLI `--set -` over 4000 chars
    monkeypatch.setattr("sys.stdin", io.StringIO("Z" * (ROLE_MEMORY_CHAR_LIMIT + 1)))
    assert cli.main(["state", "memory", "coder", "--set", "-", "--json"], cfg=cfg, hub_client=hub) == 1
    over_err = json.loads(capsys.readouterr().out)
    assert over_err["error"] == "role_memory_too_large"

    # 1. Spawn on bd-1 injects latest bd-1 handoff + latest 5 bd-1 comments + whole role memory, zero bd-2 leakage
    rc_spawn = cli.main(
        ["spawn", "coder", "bd-1", "--on", "local", "--repo", str(repo_dir), "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_spawn == 0
    capsys.readouterr()
    call_spawn = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    spawn_sys = call_spawn[call_spawn.index("--append-system-prompt") + 1]

    assert "START_MARKER" in spawn_sys
    assert "END_MARKER" in spawn_sys
    assert "[truncated]" not in spawn_sys
    assert "=== BEAD CURRENT STATE (bd-1) ===" in spawn_sys
    assert "Verify token expiry edge cases." in spawn_sys
    assert "src/auth.py, tests/test_auth.py" in spawn_sys
    assert "pytest tests/test_auth.py -q (exit 0)" in spawn_sys
    assert "OLD-NEXT-STEP-SUPERSEDED" not in spawn_sys
    assert "bd-1 progress comment 3" in spawn_sys
    assert "bd-1 progress comment 7" in spawn_sys
    assert "bd-1 progress comment 1" not in spawn_sys
    assert "bd-1 progress comment 2" not in spawn_sys
    assert "UNRELATED-BD2" not in spawn_sys
    assert "src/unrelated_bd2.py" not in spawn_sys

    # 2. Assign on bd-1 to a live persistent coder terminal injects the same bead current state into the sent brief
    hub.release_bead_lease("bd-1", reason="released_for_pickup")
    bd.issues["bd-1"]["status"] = "open"
    bd.issues["bd-1"]["assignee"] = None
    p_run = hub.create_run_intent("", "coder", "local", terminal="local/t-persist", is_temp=False)
    hub.update_run(p_run["id"], status="running")
    hc.terminals.append(
        {
            "address": "t-persist",
            "name": "coder-persist",
            "state": "live",
            "status": "idle",
            "labels": {"team.agent": "coder", "team.persistent": "1", "team.run": p_run["id"]},
        }
    )
    rc_assign = cli.main(
        ["assign", "coder", "bd-1", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc_assign == 0
    assign_out = json.loads(capsys.readouterr().out)
    assert assign_out["assigned"] is True
    send_call = [c for c in hc.calls if len(c) > 1 and c[1] == "send"][-1]
    sent_msg = send_call[-1]
    assert "=== BEAD CURRENT STATE (bd-1) ===" in sent_msg
    assert "Verify token expiry edge cases." in sent_msg
    assert "bd-1 progress comment 7" in sent_msg
    assert "bd-1 progress comment 1" not in sent_msg
    assert "UNRELATED-BD2" not in sent_msg


def test_spawn_worker_logs_dispatch_message_and_survives_log_failure(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    repo_dir = env_setup["repo_dir"]

    # Seed an active Lead run so from_agent resolves cleanly from lead terminal
    lead_run = hub.create_run_intent(
        "",
        "planner",
        "local",
        project="cloaks-in-the-dark",
        terminal="local/t0",
        is_temp=False,
    )
    hub.update_run(lead_run["id"], status="running")

    monkeypatch.setenv("HC_TERMINAL_ID", "local/t0")
    monkeypatch.setenv("TEAM_AGENT_NAME", "planner")

    # 1. Bead-bound spawn logs kind="dispatch", mode="spawn", status="delivered"
    rc1 = cli.main(
        [
            "spawn",
            "coder",
            "bd-1",
            "--on",
            "local",
            "--project",
            "cloaks-in-the-dark",
            "--task",
            "Focus on parser edge cases",
            "--json",
        ],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc1 == 0
    out1 = json.loads(capsys.readouterr().out)
    run_id_1 = out1["run"]["id"]

    msgs_1 = hub.list_messages(bead_id="bd-1")
    assert len(msgs_1) == 1
    d1 = msgs_1[0]
    assert d1["kind"] == "dispatch"
    assert d1["mode"] == "spawn"
    assert d1["status"] == "delivered"
    assert d1["from_addr"] == "core:local-core-1/t0"
    assert d1["from_agent"] == "planner"
    assert d1["to_addr"] == out1["terminal"]
    assert d1["to_agent"] == "coder"
    assert d1["project"] == "cloaks-in-the-dark"
    assert d1["run_id"] == run_id_1
    assert "Focus on parser edge cases" in d1["body"]

    # 2. Ad-hoc spawn logs dispatch even with huge task capped cleanly to <= 600 chars
    monkeypatch.delenv("HC_TERMINAL_ID")
    monkeypatch.delenv("TEAM_AGENT_NAME")
    huge_task = "x" * 900
    rc2 = cli.main(
        [
            "spawn",
            "reviewer",
            "--on",
            "local",
            "--repo",
            str(repo_dir),
            "--project",
            "cloaks-in-the-dark",
            "--task",
            huge_task,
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
    run_id_2 = out2["run"]["id"]
    all_msgs = [m for m in hub.list_messages() if m["run_id"] == run_id_2]
    assert len(all_msgs) == 1
    assert all_msgs[0]["kind"] == "dispatch"
    assert all_msgs[0]["from_agent"] == "human"
    assert all_msgs[0]["to_agent"] == "reviewer"
    assert len(all_msgs[0]["body"]) <= 600
    assert all_msgs[0]["body"].endswith("...")

    # 3. Failing post_message never breaks spawn_worker
    def broken_post_message(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("hub log down")

    monkeypatch.setattr(hub, "post_message", broken_post_message)
    rc3 = cli.main(
        ["spawn", "coder", "bd-2", "--on", "local", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
    )
    assert rc3 == 0
    capsys.readouterr()


def test_teams_launch_lead_with_hc_terminal_id_leaves_lead_addr_empty(
    env_setup: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = env_setup["cfg"]
    hub = env_setup["hub"]
    bd = env_setup["bd"]
    hc = env_setup["hc"]
    repo_dir = env_setup["repo_dir"]

    custom_teams = env_setup["tmp_path"] / "lead_teams"
    custom_teams.mkdir()
    (custom_teams / "eastofwest.yaml").write_text(
        f"""slug: eastofwest
name: East of West
project: eastofwest
repo: {repo_dir}
default_machine: local
launch_mode: lead
lead: orchestrator
members:
  - agent: orchestrator
    role: Orchestrator
    count: 1
    auto_spawn: true
""",
        encoding="utf-8",
    )

    monkeypatch.setenv("HC_TERMINAL_ID", "local/t99")
    rc = cli.main(
        ["teams", "launch", "eastofwest", "--json"],
        cfg=cfg,
        hub_client=hub,
        bd_client=bd,
        hc_runner=hc,
        agent_dirs=[AGENTS_DIR],
        team_dirs=[custom_teams],
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    lead_run = out["runs"][0]["run"]
    assert lead_run["lead_addr"] == ""
    call = [c for c in hc.calls if len(c) > 1 and c[1] == "run"][-1]
    sys_prompt = call[call.index("--append-system-prompt") + 1]
    assert "TEAM_IS_LEAD=1" in sys_prompt
    assert "TEAM_LEAD_ADDR=" not in sys_prompt
