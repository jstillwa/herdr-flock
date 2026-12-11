"""Tests for operation-specific subprocess timeouts and normalized timeout errors."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from herdr_team import cli, herdr, worktrees
from herdr_team.commands._common import timeout_to_cli_error
from herdr_team.config import TeamConfig
from herdr_team.herdr import (
    SUBPROCESS_TIMEOUTS,
    HerdrError,
    default_hc_runner,
    default_json_hc_runner,
    default_json_team_cli_runner,
    describe_command,
    hc_ls,
    timeout_for_command,
)
from herdr_team.hub.app import create_app
from herdr_team.hub.delivery import deliver_queued_messages_once
from herdr_team.hub.scheduler import run_due_automations
from herdr_team.hub.store_core import HubStore
from herdr_team.hub_client import HubError
from herdr_team.worktrees import WorktreeError

HUB_TOKEN = "test-timeout-token"


def _make_sleeping_fake_subprocess_run(
    seen_timeouts: list[tuple[list[str], float | None]],
    *,
    fail_for: set[str] | None = None,
    sleep_sec: float = 0.05,
):
    """Return a fake subprocess.run that enforces timeout and sleeps past short test timeouts."""

    def _fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        timeout = kwargs.get("timeout")
        seen_timeouts.append((list(argv), timeout))
        cmd_name = describe_command(argv)
        should_timeout = fail_for is None or any(tok in cmd_name for tok in fail_for)
        if should_timeout and timeout is not None:
            time.sleep(sleep_sec)
            raise subprocess.TimeoutExpired(argv, timeout)
        return subprocess.CompletedProcess(argv, 0, stdout="{}", stderr="")

    return _fake_run


def test_operation_specific_timeouts_and_command_labels() -> None:
    assert timeout_for_command(["hc", "ls", "--all", "--json"]) == 15.0
    assert timeout_for_command(["hc", "machine", "ls", "--json"]) == 15.0
    assert timeout_for_command(["hc", "get", "t1", "--json"]) == 15.0
    assert timeout_for_command(["hc", "read", "--lines", "20", "t1"]) == 15.0
    assert timeout_for_command(["hc", "send", "--json", "t1", "secret"]) == 15.0
    assert timeout_for_command(["hc", "run", "--bg", "--", "claude"]) == 60.0
    assert timeout_for_command(["hc", "exec", "--on", "gpu-01", "--", "git", "status"]) == 60.0
    assert timeout_for_command(["hc", "exec", "--on", "gpu-01", "--", "bd", "list"]) == 30.0
    assert timeout_for_command(["team", "spawn", "coder", "--task", "x"]) == 120.0
    assert timeout_for_command([sys.executable, "-m", "herdr_team.cli", "teams", "launch", "core"]) == 120.0
    assert timeout_for_command(["bd", "list", "--all", "--limit", "0", "--json"]) == 30.0
    assert timeout_for_command(["git", "-C", "/tmp/repo", "status", "--porcelain"]) == 60.0

    assert describe_command(["hc", "send", "--json", "t1", "sensitive message"]) == "hc send"
    assert describe_command(["git", "-C", "/tmp/repo", "rev-parse", "HEAD"]) == "git rev-parse"
    assert describe_command(["hc", "exec", "--on", "gpu", "--", "git", "diff"]) == "hc exec (git diff)"
    assert describe_command([sys.executable, "-m", "herdr_team.cli", "spawn", "coder"]) == "team spawn"


def test_real_subprocess_sleeps_past_timeout_raises_normalized_herdr_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(herdr, "DEFAULT_SUBPROCESS_TIMEOUT", 0.05)
    with pytest.raises(HerdrError) as exc_info:
        default_hc_runner([sys.executable, "-c", "import time; time.sleep(5)"])
    assert exc_info.value.kind == "timeout"
    assert "timed out" in str(exc_info.value).lower()


def test_fake_runners_pass_expected_timeouts_and_normalize_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[list[str], float | None]] = []
    monkeypatch.setitem(SUBPROCESS_TIMEOUTS, "hc ls", 0.02)
    monkeypatch.setitem(SUBPROCESS_TIMEOUTS, "team spawn", 0.02)
    monkeypatch.setitem(SUBPROCESS_TIMEOUTS, "git", 0.02)
    monkeypatch.setattr(
        subprocess,
        "run",
        _make_sleeping_fake_subprocess_run(seen, sleep_sec=0.03),
    )

    with pytest.raises(HerdrError) as hc_exc:
        hc_ls(all_terminals=True)
    assert hc_exc.value.kind == "timeout"
    assert "hc ls" in str(hc_exc.value)

    with pytest.raises(WorktreeError) as git_exc:
        worktrees.inspect_diff("/tmp/fake-wt", "abc123")
    assert git_exc.value.kind == "timeout"
    assert "git status" in str(git_exc.value)

    with pytest.raises(HubError) as hub_hc_exc:
        default_json_hc_runner(["ls", "--all", "--json"])
    assert hub_hc_exc.value.status_code == 504
    assert hub_hc_exc.value.payload["command"] == "hc ls"

    with pytest.raises(HubError) as hub_team_exc:
        default_json_team_cli_runner(["spawn", "coder", "--task", "go"])
    assert hub_team_exc.value.status_code == 504
    assert hub_team_exc.value.payload["command"] == "team spawn"

    assert all(timeout == 0.02 for _, timeout in seen)


def test_cli_main_normalizes_timeout_expired_to_cli_error_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    cli_err = timeout_to_cli_error(subprocess.TimeoutExpired(["hc", "ls", "--all", "--json"], 15.0))
    assert cli_err.exit_code == 1
    assert cli_err.payload["error"] == "timeout"
    assert cli_err.payload["command"] == "hc ls"
    assert "hc ls" in str(cli_err)

    def slow_hc(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        time.sleep(0.03)
        raise subprocess.TimeoutExpired(argv, 15.0)

    rc = cli.main(["activity", "--local", "--json"], cfg=TeamConfig(), hc_runner=slow_hc)
    assert rc == 1
    out = json.loads(capsys.readouterr().out)
    assert out["error"] == "timeout"
    assert "hc ls" in out["detail"]

    # Direct TimeoutExpired escaping from a custom command path is also converted to CliError payload.
    def raise_raw_timeout(*_args: Any, **_kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(["bd", "list", "--all", "--json"], 30.0)

    monkeypatch.setattr("herdr_team.commands.config.probe_config_health", raise_raw_timeout)
    rc_raw = cli.main(["config", "test", "--json"], cfg=TeamConfig())
    assert rc_raw == 1
    out_raw = json.loads(capsys.readouterr().out)
    assert out_raw["error"] == "timeout"
    assert out_raw["command"] == "bd list"
    assert "bd list" in out_raw["detail"]


def test_delivery_loop_handles_hc_send_timeout_releases_lock_and_continues(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "hub.db"
    store = HubStore(db_path)
    try:
        m1 = store.post_message(from_addr="human", to_addr="local/t1", body="msg-1", status="queued")
        m2 = store.post_message(from_addr="human", to_addr="local/t2", body="msg-2", status="queued")
        snapshot = {
            "local_machine": "local",
            "machines": [],
            "terminals": [
                {"address": "t1", "state": "live", "status": "idle"},
                {"address": "t2", "state": "live", "status": "idle"},
            ],
        }

        monkeypatch.setitem(SUBPROCESS_TIMEOUTS, "hc send", 0.02)

        def fake_subprocess_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            timeout = kwargs.get("timeout")
            assert timeout == 0.02
            if "t1" in argv:
                time.sleep(0.03)
                raise subprocess.TimeoutExpired(argv, timeout)
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")

        monkeypatch.setattr(subprocess, "run", fake_subprocess_run)

        result = deliver_queued_messages_once(store, snapshot, hub_machine="local")
        # Delivery lock must be released after timeout + continuation.
        acquired = store._delivery_lock.acquire(blocking=False)
        assert acquired is True
        store._delivery_lock.release()

        assert [d["id"] for d in result["delivered"]] == [m2["id"]]
        assert len(result["errors"]) == 1
        assert "hc send timed out" in result["errors"][0]

        after_m1 = store.get_message(m1["id"])
        after_m2 = store.get_message(m2["id"])
        assert after_m1 is not None and after_m1["status"] == "queued"
        assert after_m1["attempts"] == 1
        assert "hc send timed out" in after_m1["last_error"]
        assert after_m2 is not None and after_m2["status"] == "delivered"
    finally:
        store.close()


def test_background_delivery_loop_and_routes_survive_timeout_and_continue(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "hub.db"
    hc_calls = 0

    def flaky_hc_runner(args: list[str]) -> dict[str, Any]:
        nonlocal hc_calls
        hc_calls += 1
        if hc_calls == 1:
            time.sleep(0.02)
            raise subprocess.TimeoutExpired(["hc", *args], 15.0)
        return {
            "local_machine": "local",
            "machines": [],
            "terminals": [{"address": "t1", "state": "live", "status": "idle"}],
        }

    delivered_calls: list[tuple[str, str]] = []

    def ok_sender(addr: str, body: str) -> bool:
        delivered_calls.append((addr, body))
        return True

    app = create_app(
        db_path,
        HUB_TOKEN,
        hc_runner=flaky_hc_runner,
        hc_sender=ok_sender,
        start_scheduler=True,
        reconcile_interval_sec=60.0,
        delivery_interval_sec=0.02,
    )
    with TestClient(app) as client:
        # First POST /messages/deliver hits flaky_hc_runner's TimeoutExpired -> normalized 504 naming command.
        headers = {"Authorization": f"Bearer {HUB_TOKEN}"}
        resp_504 = client.post("/messages/deliver", headers=headers)
        assert resp_504.status_code == 504
        body_504 = resp_504.json()
        assert body_504["error"] == "timeout"
        assert body_504["command"] == "hc ls"
        assert "hc ls" in body_504["detail"]

        # Queue a message; even if the background loop encounters a timeout tick, it continues and delivers.
        hc_calls = 0
        app.state.store.post_message(from_addr="human", to_addr="local/t1", body="wake-up", status="queued")
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not delivered_calls:
            time.sleep(0.02)
        assert delivered_calls == [("t1", "wake-up")]


def test_scheduler_due_automations_records_timeout_and_continues(tmp_path: Path) -> None:
    db_path = tmp_path / "hub.db"
    store = HubStore(db_path)
    try:
        past = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
        a1 = store.create_automation(
            name="timeout-auto",
            target_mode="temp",
            agent="coder",
            prompt="run 1",
            next_run_at=past,
        )
        a2 = store.create_automation(
            name="ok-auto",
            target_mode="temp",
            agent="coder",
            prompt="run 2",
            next_run_at=past,
        )

        def fake_team_cli(args: list[str]) -> dict[str, Any]:
            if "run 1" in args:
                time.sleep(0.02)
                raise subprocess.TimeoutExpired(["team", *args], 120.0)
            return {"run": {"id": "run-ok"}, "terminal": "local/t9"}

        runs = run_due_automations(
            store,
            hc_runner=lambda _args: {"local_machine": "local", "machines": [], "terminals": []},
            team_cli_runner=fake_team_cli,
        )
        assert len(runs) == 2
        by_auto = {r["automation_id"]: r for r in runs}
        assert by_auto[a1["id"]]["status"] == "failed"
        assert "team spawn" in by_auto[a1["id"]]["error"]
        assert "timed out" in by_auto[a1["id"]]["error"]
        assert by_auto[a2["id"]]["status"] == "succeeded"
        assert by_auto[a2["id"]]["run_id"] == "run-ok"
    finally:
        store.close()


@pytest.mark.skipif(
    os.environ.get("HERDR_PYTEST_HANG_PROBE") != "1",
    reason="deliberately hangs unless HERDR_PYTEST_HANG_PROBE=1",
)
def test_deliberately_hanging_pytest_probe() -> None:
    time.sleep(10.0)


def test_conftest_per_test_alarm_fires_on_hanging_test() -> None:
    env = {
        **os.environ,
        "HERDR_PYTEST_HANG_PROBE": "1",
        "HERDR_PYTEST_TIMEOUT_SEC": "0.2",
    }
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", __file__, "-k", "test_deliberately_hanging_pytest_probe"],
        env=env,
        capture_output=True,
        text=True,
        timeout=5.0,
        check=False,
    )
    assert proc.returncode != 0
    combined = f"{proc.stdout}\n{proc.stderr}"
    assert "PytestTimeoutError" in combined
    assert "test_deliberately_hanging_pytest_probe" in combined
