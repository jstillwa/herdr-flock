"""Regression tests for runtime mismatch reuse guard, arg validation, reused-lead dispatch, and resumable partial launches."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from herdr_team.commands._common import CliError
from herdr_team.commands.teams import launch_team
from tests._spawn_fixtures import _setup_team_launch_env as _setup_env
from tests._spawn_fixtures import (
    _sync_live_terminals_from_runs,
)


def test_floor_team_no_silent_reuse_on_runtime_mismatch_and_reports_mismatches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = _setup_env(tmp_path, monkeypatch)
    try:
        # 1. Initial launch establishes live floor (lead=claude/opus, worker-one=claude/sonnet, worker-two=claude/haiku)
        res1 = launch_team(
            slug="squad",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],  # type: ignore[arg-type]
            mode="team",
            hc_runner=env["hc"],
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert len(res1["runs"]) == 3
        assert res1["mismatches"] == []
        _sync_live_terminals_from_runs(env)

        # 2. Re-launch with mismatched model on worker-one -> MUST NOT silently reuse sonnet terminal
        res_model = launch_team(
            slug="squad",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],  # type: ignore[arg-type]
            mode="team",
            member_overrides={"worker-one": {"model": "opus"}},
            hc_runner=env["hc"],
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert {r["agent"] for r in res_model["reused"]} == {"lead-one", "worker-two"}
        assert [r["run"]["agent"] for r in res_model["runs"]] == ["worker-one"]
        assert res_model["runs"][0]["run"]["model"] == "opus"
        assert len(res_model["mismatches"]) == 1
        mm = res_model["mismatches"][0]
        assert mm["agent"] == "worker-one"
        assert mm["mismatches"] == {"model": {"live": "sonnet", "requested": "opus"}}

        # 3. Subsequent launch with worker-one=opus reuses the newly spawned opus terminal (skipping sonnet)
        _sync_live_terminals_from_runs(env)
        res_match = launch_team(
            slug="squad",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],  # type: ignore[arg-type]
            mode="team",
            member_overrides={"worker-one": {"model": "opus"}},
            hc_runner=env["hc"],
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert res_match["runs"] == []
        reused_w1 = next(r for r in res_match["reused"] if r["agent"] == "worker-one")
        assert reused_w1["model"] == "opus"
        assert res_match["mismatches"] == []

        # 4. Thinking, harness, and bypass_permissions mismatches each refuse silent reuse
        res_other = launch_team(
            slug="squad",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],  # type: ignore[arg-type]
            mode="team",
            member_overrides={
                "lead-one": {"thinking": "high"},
                "worker-one": {"harness": "codex", "model": "gpt-5.4"},
                "worker-two": {"bypass_permissions": True},
            },
            hc_runner=env["hc"],
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert res_other["reused"] == []
        assert {r["run"]["agent"] for r in res_other["runs"]} == {"lead-one", "worker-one", "worker-two"}
        mm_by_agent = {m["agent"]: m["mismatches"] for m in res_other["mismatches"]}
        assert mm_by_agent["lead-one"] == {"thinking": {"live": "medium", "requested": "high"}}
        assert mm_by_agent["worker-one"]["harness"] == {"live": "claude", "requested": "codex"}
        assert mm_by_agent["worker-two"] == {"bypass_permissions": {"live": False, "requested": True}}
    finally:
        env["hub"].close()
        env["app"].state.store.close()


def test_runtime_mismatch_detected_via_hc_get_foreground_argv_on_legacy_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = _setup_env(tmp_path, monkeypatch)
    try:
        # Legacy run with NO harness/model/thinking/bypass_permissions recorded in DB
        lead_run = env["hub"].create_run_intent(
            "",
            "lead-one",
            "core:local-core-1",
            project="proj-alpha",
            repo=str(env["repo_dir"]),
            terminal="core:local-core-1/t1",
            is_temp=False,
        )
        env["hub"].update_run(lead_run["id"], status="running")
        w1_run = env["hub"].create_run_intent(
            "",
            "worker-one",
            "core:local-core-1",
            project="proj-alpha",
            repo=str(env["repo_dir"]),
            terminal="core:local-core-1/t2",
            lead_addr="core:local-core-1/t1",
            is_temp=False,
        )
        env["hub"].update_run(w1_run["id"], status="running")
        w2_run = env["hub"].create_run_intent(
            "",
            "worker-two",
            "core:local-core-1",
            project="proj-alpha",
            repo=str(env["repo_dir"]),
            terminal="core:local-core-1/t3",
            lead_addr="core:local-core-1/t1",
            is_temp=False,
        )
        env["hub"].update_run(w2_run["id"], status="running")

        env["hc"].ls_terminals = [
            {
                "address": "t1",
                "state": "live",
                "status": "idle",
                "cwd": str(env["repo_dir"]),
                "foreground": {"name": "claude", "argv": ["claude", "--model", "opus", "--effort", "medium"]},
            },
            {
                "address": "t2",
                "state": "live",
                "status": "idle",
                "cwd": str(env["repo_dir"]),
                "foreground": {"name": "claude", "argv": ["claude", "--model", "haiku", "--effort", "medium"]},
            },
            {
                "address": "t3",
                "state": "live",
                "status": "idle",
                "cwd": str(env["repo_dir"]),
                "foreground": {"name": "claude", "argv": ["claude", "--model", "haiku"]},
            },
        ]
        env["hc"].next_term_idx = 4

        res = launch_team(
            slug="squad",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],  # type: ignore[arg-type]
            mode="team",
            hc_runner=env["hc"],
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        # t2 had foreground --model haiku while worker-one profile requests sonnet -> NOT reused!
        assert {r["agent"] for r in res["reused"]} == {"lead-one", "worker-two"}
        assert [r["run"]["agent"] for r in res["runs"]] == ["worker-one"]
        assert res["mismatches"][0]["agent"] == "worker-one"
        assert res["mismatches"][0]["mismatches"] == {"model": {"live": "haiku", "requested": "sonnet"}}
    finally:
        env["hub"].close()
        env["app"].state.store.close()


def test_inherited_extra_args_validated_against_harness_switch_and_bypass_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = _setup_env(tmp_path, monkeypatch)
    try:
        (env["agents_dir"] / "worker-one.md").write_text(
            "---\n"
            "slug: worker-one\n"
            "name: Worker One\n"
            "harness: claude\n"
            "model: sonnet\n"
            "thinking: high\n"
            "role: Implementer\n"
            "bypass_permissions: true\n"
            "extra_args:\n"
            "  - --dangerously-skip-permissions\n"
            "  - --permission-mode\n"
            "  - bypassPermissions\n"
            "  - --effort\n"
            "  - high\n"
            "  - --verbose\n"
            "---\n\nWorker one.\n",
            encoding="utf-8",
        )
        (env["agents_dir"] / "worker-two.md").write_text(
            "---\n"
            "slug: worker-two\n"
            "name: Worker Two\n"
            "harness: codex\n"
            "model: gpt-5.4\n"
            "role: Reviewer\n"
            "extra_args:\n"
            "  - --sandbox\n"
            "  - read-only\n"
            "  - --color\n"
            "  - never\n"
            "---\n\nWorker two.\n",
            encoding="utf-8",
        )

        # 1. worker-one disables bypass_permissions -> strips --dangerously-skip-permissions & --permission-mode, keeps --verbose
        #    worker-two enables bypass_permissions -> strips --sandbox read-only so canonical bypass applies, keeps --color never
        calls_before = len(env["hc"].calls)
        launch_team(
            slug="squad",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],  # type: ignore[arg-type]
            mode="team",
            member_overrides={
                "worker-one": {"bypass_permissions": False, "thinking": "low"},
                "worker-two": {"bypass_permissions": True},
            },
            hc_runner=env["hc"],
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        run_calls = [c for c in env["hc"].calls[calls_before:] if len(c) > 1 and c[1] == "run"]
        w1_argv = run_calls[1][run_calls[1].index("--") + 1 :]
        w2_argv = run_calls[2][run_calls[2].index("--") + 1 :]

        assert "--dangerously-skip-permissions" not in w1_argv
        assert "--permission-mode" not in w1_argv
        assert "bypassPermissions" not in w1_argv
        assert "--verbose" in w1_argv
        assert w1_argv[w1_argv.index("--effort") + 1] == "low"
        assert w1_argv.count("--effort") == 1

        assert "--sandbox" not in w2_argv
        assert "read-only" not in w2_argv
        assert "--dangerously-bypass-approvals-and-sandbox" in w2_argv
        assert "--color" in w2_argv and "never" in w2_argv

        # Clear runs so next launch spawns fresh
        for r in env["hub"].list_runs(status="running", limit=100):
            env["hub"].update_run(r["id"], status="completed", outcome="done")

        # 2. worker-one switches harness claude -> codex: old claude extra_args do NOT leak
        calls_before_2 = len(env["hc"].calls)
        launch_team(
            slug="squad",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],  # type: ignore[arg-type]
            mode="team",
            bypass_permissions=True,
            member_overrides={
                "worker-one": {"harness": "codex", "model": "gpt-5.4", "bypass_permissions": False},
            },
            hc_runner=env["hc"],
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        run_calls_2 = [c for c in env["hc"].calls[calls_before_2:] if len(c) > 1 and c[1] == "run"]
        w1_codex_argv = run_calls_2[1][run_calls_2[1].index("--") + 1 :]
        w2_team_bypass_argv = run_calls_2[2][run_calls_2[2].index("--") + 1 :]
        assert w1_codex_argv[0] == "codex"
        assert "--dangerously-skip-permissions" not in w1_codex_argv
        assert "--dangerously-bypass-approvals-and-sandbox" not in w1_codex_argv
        assert "--permission-mode" not in w1_codex_argv
        assert "--effort" not in w1_codex_argv
        assert "--verbose" not in w1_codex_argv
        # Team-level --bypass-permissions also overrides worker-two's --sandbox read-only
        assert "--sandbox" not in w2_team_bypass_argv
        assert "--dangerously-bypass-approvals-and-sandbox" in w2_team_bypass_argv
    finally:
        env["hub"].close()
        env["app"].state.store.close()


def test_profiles_validated_before_any_launch_or_child_bead_creation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = _setup_env(tmp_path, monkeypatch)
    try:
        # Remove worker-two profile -> fails BEFORE creating any child beads or running hc run
        (env["agents_dir"] / "worker-two.md").unlink()
        with pytest.raises(CliError) as exc_info:
            launch_team(
                slug="swarm",
                bead_id="bd-1",
                cfg=env["cfg"],
                hub_client=env["hub"],
                bd_client=env["bd"],  # type: ignore[arg-type]
                mode="fanout",
                hc_runner=env["hc"],
                agent_dirs=[env["agents_dir"]],
                team_dirs=[env["teams_dir"]],
            )
        assert exc_info.value.payload["error"] == "agent_not_found"
        assert exc_info.value.payload["agent"] == "worker-two"
        assert set(env["bd"].issues.keys()) == {"bd-1", "bd-2"}
        assert not any(len(c) > 1 and c[1] == "run" for c in env["hc"].calls)
        assert env["hub"].list_runs(limit=50) == []

        # Restore malformed profile -> fails before any launch
        (env["agents_dir"] / "worker-two.md").write_text(
            "---\nslug: worker-two\nharness: invalid\n---\n", encoding="utf-8"
        )
        with pytest.raises(CliError) as exc_bad:
            launch_team(
                slug="squad",
                cfg=env["cfg"],
                hub_client=env["hub"],
                bd_client=env["bd"],  # type: ignore[arg-type]
                mode="team",
                hc_runner=env["hc"],
                agent_dirs=[env["agents_dir"]],
                team_dirs=[env["teams_dir"]],
            )
        assert exc_bad.value.payload["error"] == "invalid_agent_profile"
        assert not any(len(c) > 1 and c[1] == "run" for c in env["hc"].calls)
    finally:
        env["hub"].close()
        env["app"].state.store.close()


def test_reused_floor_lead_receives_supplied_bead_or_extra_task(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = _setup_env(tmp_path, monkeypatch)
    try:
        # Initial standby launch
        launch_team(
            slug="squad",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],  # type: ignore[arg-type]
            mode="team",
            hc_runner=env["hc"],
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        _sync_live_terminals_from_runs(env)
        env["hc"].calls.clear()

        # 1. Re-launch with bead_id -> reused lead gets bead assigned via assign_bead
        res_bead = launch_team(
            slug="squad",
            bead_id="bd-2",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],  # type: ignore[arg-type]
            mode="team",
            extra_task="Prioritize tests.",
            hc_runner=env["hc"],
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert res_bead["runs"] == []
        assert len(res_bead["reused"]) == 3
        assert env["bd"].issues["bd-2"]["status"] == "in_progress"
        assert env["bd"].issues["bd-2"]["assignee"] == "lead-one"
        send_calls = [c for c in env["hc"].calls if len(c) > 1 and c[1] == "send"]
        assert len(send_calls) == 1
        assert "Assigned bead bd-2" in send_calls[0][-1]
        assert "Prioritize tests." in send_calls[0][-1]

        # 2. Re-launch with extra_task only (no bead_id) while lead is working -> queued via send_message
        env["hc"].ls_terminals[0]["status"] = "working"
        env["hc"].send_handler = lambda argv: subprocess.CompletedProcess(
            argv,
            1,
            stdout="",
            stderr=json.dumps({"error": {"kind": "status_mismatch", "message": "terminal is working"}}),
        )
        env["hc"].calls.clear()
        res_task = launch_team(
            slug="squad",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],  # type: ignore[arg-type]
            mode="team",
            extra_task="Investigate latency regression.",
            hc_runner=env["hc"],
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert res_task["runs"] == []
        msgs = env["hub"].list_messages(status="queued")
        assert any("Investigate latency regression." in m["body"] and m["kind"] == "dispatch" for m in msgs)
    finally:
        env["hub"].close()
        env["app"].state.store.close()
