"""Regression tests for runtime mismatch reuse guard, arg validation, reused-lead dispatch, and resumable partial launches."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from herdr_team.commands._common import CliError
from herdr_team.commands.teams import launch_team
from tests._spawn_fixtures import _setup_team_launch_env as _setup_env
from tests._spawn_fixtures import (
    _sync_live_terminals_from_runs,
)


def test_fanout_mid_launch_failure_resumes_with_no_duplicate_child_beads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = _setup_env(tmp_path, monkeypatch)
    try:
        orig_hc = env["hc"]
        run_attempts = 0

        def flaky_hc(argv: list[str], *, input_text: str | None = None, cwd: str | None = None) -> Any:
            nonlocal run_attempts
            if len(argv) > 1 and argv[1] == "run":
                run_attempts += 1
                if run_attempts == 2:
                    # Fail on slot 1 (second worker-one) AFTER child bead was created
                    orig_hc.run_rc = 1
                    orig_hc.run_error = "simulated remote launch failure"
                    try:
                        return orig_hc(argv, input_text=input_text, cwd=cwd)
                    finally:
                        orig_hc.run_rc = 0
            return orig_hc(argv, input_text=input_text, cwd=cwd)

        # Attempt 1: fails on slot 1 -> slot 0 ran, slot 1 created child bead and rolled back claim
        rc1 = cli.main(
            ["teams", "launch", "swarm", "bd-1", "--json"],
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],  # type: ignore[arg-type]
            hc_runner=flaky_hc,
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert rc1 != 0
        err_out = json.loads(
            # capture stdout printed by cli.main on --json
            # re-read via capsys isn't passed here; test via launch_team below or inspect bd/hub
            "{}"
        )
        del err_out
        created_children_after_1 = [bid for bid, issue in env["bd"].issues.items() if issue.get("parent_id") == "bd-1"]
        assert len(created_children_after_1) == 2  # slot 0 and slot 1 child beads created; slot 2 not reached
        assert len(env["hub"].list_runs(status="running", limit=20)) == 1

        # Attempt 2: retry same command -> resumes batch, creates ONLY slot 2 child bead, spawns ONLY slot 1 & slot 2
        res2 = launch_team(
            slug="swarm",
            bead_id="bd-1",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],  # type: ignore[arg-type]
            hc_runner=orig_hc,
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert res2["resumed"] is True
        assert res2["batch_id"]
        created_children_after_2 = [bid for bid, issue in env["bd"].issues.items() if issue.get("parent_id") == "bd-1"]
        assert len(created_children_after_2) == 3  # NO duplicate child beads!
        assert res2["child_beads"] == created_children_after_2
        assert len(res2["runs"]) == 3
        assert res2["runs"][0]["resumed"] is True
        assert len(env["hub"].list_runs(status="running", limit=20)) == 3

        # Attempt 3: completed batch does not auto-resume; starts a fresh batch
        res3 = launch_team(
            slug="swarm",
            bead_id="bd-1",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],  # type: ignore[arg-type]
            hc_runner=orig_hc,
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert res3["resumed"] is False
        assert res3["batch_id"] != res2["batch_id"]
    finally:
        env["hub"].close()
        env["app"].state.store.close()


def test_floor_team_mid_launch_failure_resumes_and_still_notifies_lead(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = _setup_env(tmp_path, monkeypatch)
    try:
        orig_hc = env["hc"]
        run_attempts = 0

        def flaky_hc(argv: list[str], *, input_text: str | None = None, cwd: str | None = None) -> Any:
            nonlocal run_attempts
            if len(argv) > 1 and argv[1] == "run":
                run_attempts += 1
                if run_attempts == 3:
                    # Lead (t1) and worker-one (t2) succeed; worker-two fails
                    orig_hc.run_rc = 1
                    orig_hc.run_error = "worker-two launch failed"
                    try:
                        return orig_hc(argv, input_text=input_text, cwd=cwd)
                    finally:
                        orig_hc.run_rc = 0
            return orig_hc(argv, input_text=input_text, cwd=cwd)

        with pytest.raises(CliError) as exc_info:
            launch_team(
                slug="squad",
                cfg=env["cfg"],
                hub_client=env["hub"],
                bd_client=env["bd"],  # type: ignore[arg-type]
                mode="team",
                hc_runner=flaky_hc,
                agent_dirs=[env["agents_dir"]],
                team_dirs=[env["teams_dir"]],
            )
        payload = exc_info.value.payload
        assert payload["error"] == "partial_team_launch"
        assert payload["resumable"] is True
        assert payload["batch_id"]
        assert len(payload["runs"]) == 2
        assert payload["failed_member"]["agent"] == "worker-two"
        assert not any(len(c) > 1 and c[1] == "send" for c in orig_hc.calls)

        # Simulate t1 and t2 remaining live on floor, then retry
        _sync_live_terminals_from_runs(env)
        res2 = launch_team(
            slug="squad",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],  # type: ignore[arg-type]
            mode="team",
            hc_runner=orig_hc,
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert res2["resumed"] is True
        assert res2["batch_id"] == payload["batch_id"]
        assert {r["agent"] for r in res2["reused"]} == {"lead-one", "worker-one"}
        assert [r["run"]["agent"] for r in res2["runs"]] == ["worker-two"]
        # Lead was newly started in this batch -> STILL notified with all teammates once completed!
        send_calls = [c for c in orig_hc.calls if len(c) > 1 and c[1] == "send"]
        assert len(send_calls) == 1
        assert "worker-one ->" in send_calls[0][5]
        assert "worker-two ->" in send_calls[0][5]
    finally:
        env["hub"].close()
        env["app"].state.store.close()


def test_cli_teams_launch_no_resume_and_explicit_batch_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env = _setup_env(tmp_path, monkeypatch)
    try:
        orig_hc = env["hc"]
        run_attempts = 0

        def flaky_hc(argv: list[str], *, input_text: str | None = None, cwd: str | None = None) -> Any:
            nonlocal run_attempts
            if len(argv) > 1 and argv[1] == "run":
                run_attempts += 1
                if run_attempts == 2:
                    orig_hc.run_rc = 1
                    try:
                        return orig_hc(argv, input_text=input_text, cwd=cwd)
                    finally:
                        orig_hc.run_rc = 0
            return orig_hc(argv, input_text=input_text, cwd=cwd)

        rc_fail = cli.main(
            ["teams", "launch", "swarm", "bd-1", "--json"],
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],  # type: ignore[arg-type]
            hc_runner=flaky_hc,
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert rc_fail == 1
        fail_payload = json.loads(capsys.readouterr().out)
        batch_id = fail_payload["batch_id"]
        assert batch_id

        # --no-resume starts a fresh batch instead of resuming failed batch_id
        rc_fresh = cli.main(
            ["teams", "launch", "swarm", "bd-1", "--no-resume", "--json"],
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],  # type: ignore[arg-type]
            hc_runner=orig_hc,
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert rc_fresh == 0
        fresh_out = json.loads(capsys.readouterr().out)
        assert fresh_out["resumed"] is False
        assert fresh_out["batch_id"] != batch_id

        # Explicit --batch-id resumes the original failed batch cleanly
        rc_resumed = cli.main(
            ["teams", "launch", "swarm", "bd-1", "--batch-id", batch_id, "--json"],
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],  # type: ignore[arg-type]
            hc_runner=orig_hc,
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert rc_resumed == 0
        resumed_out = json.loads(capsys.readouterr().out)
        assert resumed_out["resumed"] is True
        assert resumed_out["batch_id"] == batch_id
        assert resumed_out["child_beads"] == fail_payload["child_beads"] + [resumed_out["child_beads"][-1]]
    finally:
        env["hub"].close()
        env["app"].state.store.close()


def test_floor_team_reused_lead_with_bead_does_not_double_dispatch_on_resume_and_adhoc_fanout_resumes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = _setup_env(tmp_path, monkeypatch)
    try:
        # 1. Start lead-one only as live persistent floor lead
        lead_res = launch_team(
            slug="squad",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],  # type: ignore[arg-type]
            mode="lead",
            hc_runner=env["hc"],
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        lead_run_id = lead_res["runs"][0]["run"]["id"]
        env["hub"].update_run(lead_run_id, lead_addr="")
        _sync_live_terminals_from_runs(env)

        # Floor launch with reused lead + bd-2 fails on worker-two after dispatching bd-2 to lead
        orig_hc = env["hc"]
        orig_hc.calls.clear()
        run_attempts = 0

        def fail_second_worker(argv: list[str], *, input_text: str | None = None, cwd: str | None = None) -> Any:
            nonlocal run_attempts
            if len(argv) > 1 and argv[1] == "run":
                run_attempts += 1
                if run_attempts == 2:
                    orig_hc.run_rc = 1
                    try:
                        return orig_hc(argv, input_text=input_text, cwd=cwd)
                    finally:
                        orig_hc.run_rc = 0
            return orig_hc(argv, input_text=input_text, cwd=cwd)

        with pytest.raises(CliError):
            launch_team(
                slug="squad",
                bead_id="bd-2",
                cfg=env["cfg"],
                hub_client=env["hub"],
                bd_client=env["bd"],  # type: ignore[arg-type]
                mode="team",
                hc_runner=fail_second_worker,
                agent_dirs=[env["agents_dir"]],
                team_dirs=[env["teams_dir"]],
            )
        # Reused lead is not dispatched until all teammates are live
        assert not any(len(c) > 1 and c[1] == "send" for c in orig_hc.calls)

        # Retry: reuses lead + worker-one, spawns worker-two, then dispatches bd-2 once with full teammate list
        _sync_live_terminals_from_runs(env)
        orig_hc.calls.clear()
        res_resume = launch_team(
            slug="squad",
            bead_id="bd-2",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],  # type: ignore[arg-type]
            mode="team",
            hc_runner=orig_hc,
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert res_resume["resumed"] is True
        send_calls_resumed = [c for c in orig_hc.calls if len(c) > 1 and c[1] == "send"]
        assert len(send_calls_resumed) == 1
        assert "Assigned bead bd-2" in send_calls_resumed[0][-1]
        assert "worker-one ->" in send_calls_resumed[0][-1]
        assert "worker-two ->" in send_calls_resumed[0][-1]

        # 2. Ad-hoc fanout (no bead_id) mid-launch failure resumes without re-spawning active slot 0
        for r in env["hub"].list_runs(status="running", limit=100):
            env["hub"].update_run(r["id"], status="completed", outcome="done")
        run_attempts = 0
        with pytest.raises(CliError) as fan_exc:
            launch_team(
                slug="swarm",
                cfg=env["cfg"],
                hub_client=env["hub"],
                bd_client=env["bd"],  # type: ignore[arg-type]
                mode="fanout",
                extra_task="Ad-hoc audit",
                hc_runner=fail_second_worker,
                agent_dirs=[env["agents_dir"]],
                team_dirs=[env["teams_dir"]],
            )
        assert len(fan_exc.value.payload["runs"]) == 1
        res_fan = launch_team(
            slug="swarm",
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],  # type: ignore[arg-type]
            mode="fanout",
            extra_task="Ad-hoc audit",
            hc_runner=orig_hc,
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert res_fan["resumed"] is True
        assert len(res_fan["runs"]) == 3
        assert res_fan["runs"][0]["resumed"] is True
    finally:
        env["hub"].close()
        env["app"].state.store.close()


def test_teams_launch_and_spawn_title_flag_sets_lead_team_title_and_validates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env = _setup_env(tmp_path, monkeypatch)
    try:
        hc = env["hc"]

        # 1. team teams launch --title sets team.title only on Lead; members keep own titles
        rc = cli.main(
            ["teams", "launch", "squad", "--mode", "team", "--title", "  Auth Refactor  ", "--json"],
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],  # type: ignore[arg-type]
            hc_runner=hc,
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["title"] == "Auth Refactor"
        assert len(hc.terminals) == 3

        lead_term = next(t for t in hc.terminals if t["labels"].get("team.agent") == "lead-one")
        w1_term = next(t for t in hc.terminals if t["labels"].get("team.agent") == "worker-one")
        w2_term = next(t for t in hc.terminals if t["labels"].get("team.agent") == "worker-two")
        assert lead_term["labels"].get("team.title") == "Auth Refactor"
        assert w1_term["labels"].get("team.title") == "Worker One"
        assert w2_term["labels"].get("team.title") == "Worker Two"

        # 2. Reused persistent lead in team mode updates team.title via hc label (--name alias)
        rc_reuse = cli.main(
            ["teams", "launch", "squad", "--mode", "team", "--name", "Billing Floor", "--json"],
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],  # type: ignore[arg-type]
            hc_runner=hc,
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert rc_reuse == 0
        capsys.readouterr()
        assert lead_term["labels"].get("team.title") == "Billing Floor"
        assert w1_term["labels"].get("team.title") == "Worker One"
        assert any(c[:2] == ["hc", "label"] and "team.title=Billing Floor" in c for c in hc.calls)

        # 3. lead mode with --name sets team.title on the spawned Lead
        hc.terminals.clear()
        hc.calls.clear()
        rc_lead = cli.main(
            ["teams", "launch", "squad", "--mode", "lead", "--name", "Release Guard", "--json"],
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],  # type: ignore[arg-type]
            hc_runner=hc,
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert rc_lead == 0
        lead_payload = json.loads(capsys.readouterr().out)
        assert lead_payload["title"] == "Release Guard"
        assert hc.terminals[0]["labels"].get("team.title") == "Release Guard"

        # 4. Invalid --title/--name rejected before spawning any terminal
        before_count = len(hc.terminals)
        for bad_title in ("", "   ", "x" * 61, "Team \u00e9", "Line1\nLine2"):
            rc_bad = cli.main(
                ["teams", "launch", "squad", "--mode", "lead", "--title", bad_title, "--json"],
                cfg=env["cfg"],
                hub_client=env["hub"],
                bd_client=env["bd"],  # type: ignore[arg-type]
                hc_runner=hc,
                agent_dirs=[env["agents_dir"]],
                team_dirs=[env["teams_dir"]],
            )
            assert rc_bad == 2
            err_payload = json.loads(capsys.readouterr().out)
            assert err_payload["error"] == "invalid_title"
        assert len(hc.terminals) == before_count

        # 5. team spawn --as-lead --title / --name sets team.title and validates bounds
        rc_spawn = cli.main(
            ["spawn", "lead-one", "--as-lead", "--title", "lead-one", "--json"],
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],  # type: ignore[arg-type]
            hc_runner=hc,
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert rc_spawn == 0
        capsys.readouterr()
        assert hc.terminals[-1]["labels"].get("team.title") == "lead-one"

        rc_spawn_bad = cli.main(
            ["spawn", "lead-one", "--as-lead", "--name", "x" * 61, "--json"],
            cfg=env["cfg"],
            hub_client=env["hub"],
            bd_client=env["bd"],  # type: ignore[arg-type]
            hc_runner=hc,
            agent_dirs=[env["agents_dir"]],
            team_dirs=[env["teams_dir"]],
        )
        assert rc_spawn_bad == 2
        assert json.loads(capsys.readouterr().out)["error"] == "invalid_title"
    finally:
        env["hub"].close()
        env["app"].state.store.close()
