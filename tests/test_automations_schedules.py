"""Tests for Automations Phase 1 Backend: schedules, targets, context rules, injection, and CLI."""

from __future__ import annotations

import concurrent.futures
import sqlite3
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from herdr_team.hub_client import HubClient
from herdr_team.hub_server import create_app, run_automation_now, run_due_automations
from herdr_team.schedules import (
    SCHEDULE_KINDS,
    compute_next_run_at,
    describe_schedule,
    validate_schedule,
    validate_timezone,
)
from tests._asgi import SyncASGITransport
from tests._hc_fixtures import RealisticHcRunner, realistic_snapshot
from tests._hub_fixtures import (
    HUB_TOKEN,
    _auth_headers,
)


def test_schedules_validation_and_describe() -> None:
    assert SCHEDULE_KINDS == ("interval", "daily", "weekdays", "weekly", "cron")
    assert validate_timezone("") == "UTC"
    assert validate_timezone("America/Los_Angeles") == "America/Los_Angeles"

    with pytest.raises(ValueError):
        validate_timezone("Mars/Olympus_Mons")

    assert validate_schedule("interval", "ignored", 900, "") == ("interval", "", 900, "UTC")
    assert validate_schedule("daily", "09:00", 3600, "UTC") == ("daily", "09:00", 3600, "UTC")
    assert validate_schedule("weekdays", "17:30", 3600, "America/New_York") == (
        "weekdays",
        "17:30",
        3600,
        "America/New_York",
    )
    assert validate_schedule("weekly", "MON, wed, fri, mon@09:30", 3600, "UTC") == (
        "weekly",
        "mon,wed,fri@09:30",
        3600,
        "UTC",
    )
    assert validate_schedule("cron", "*/15  9-17  *  *  1-5", 3600, "UTC") == (
        "cron",
        "*/15 9-17 * * 1-5",
        3600,
        "UTC",
    )
    assert validate_schedule("cron", "0 0 * * mon-fri", 3600, "UTC")[1] == "0 0 * * mon-fri"
    assert validate_schedule("cron", "0 0 * * 0,7", 3600, "UTC")[1] == "0 0 * * 0,7"
    assert validate_schedule("cron", "0 0 * * fri-sun", 3600, "UTC")[1] == "0 0 * * fri-sun"

    assert describe_schedule("interval", "", 3600, "UTC") == "Every 1h"
    assert describe_schedule("interval", "", 900, "UTC") == "Every 15m"
    assert describe_schedule("interval", "", 45, "UTC") == "Every 45s"
    assert describe_schedule("daily", "09:00", 3600, "UTC") == "Daily at 09:00 (UTC)"
    assert describe_schedule("weekdays", "09:00", 3600, "America/Los_Angeles") == (
        "Weekdays at 09:00 (America/Los_Angeles)"
    )
    assert describe_schedule("weekly", "fri@17:00", 3600, "UTC") == "Fri at 17:00 (UTC)"
    assert describe_schedule("weekly", "mon,wed,fri@09:30", 3600, "UTC") == ("Mon, Wed, Fri at 09:30 (UTC)")
    assert describe_schedule("cron", "0 9 * * 1-5", 3600, "UTC") == "Cron: 0 9 * * 1-5 (UTC)"


@pytest.mark.parametrize(
    ("kind", "spec", "interval", "tz"),
    [
        ("bogus", "", 60, "UTC"),
        ("interval", "", 0, "UTC"),
        ("interval", "", -5, "UTC"),
        ("daily", "", 60, "UTC"),
        ("daily", "9:00", 60, "UTC"),
        ("daily", "24:00", 60, "UTC"),
        ("daily", "12:60", 60, "UTC"),
        ("weekdays", "noon", 60, "UTC"),
        ("weekly", "09:00", 60, "UTC"),
        ("weekly", "@09:00", 60, "UTC"),
        ("weekly", "funday@09:00", 60, "UTC"),
        ("weekly", "mon@25:00", 60, "UTC"),
        ("cron", "* * * *", 60, "UTC"),
        ("cron", "* * * * * *", 60, "UTC"),
        ("cron", "60 * * * *", 60, "UTC"),
        ("cron", "*/0 * * * *", 60, "UTC"),
        ("cron", "10-5 * * * *", 60, "UTC"),
        ("cron", "5/10 * * * *", 60, "UTC"),
        ("cron", "* 24 * * *", 60, "UTC"),
        ("cron", "* * 0 * *", 60, "UTC"),
        ("cron", "* * * 13 *", 60, "UTC"),
        ("cron", "* * * * 8", 60, "UTC"),
        ("cron", "* * * * 1,,2", 60, "UTC"),
        ("daily", "09:00", 60, "Invalid/Timezone"),
    ],
)
def test_schedules_reject_invalid_specs(kind: str, spec: str, interval: int, tz: str) -> None:
    with pytest.raises(ValueError):
        validate_schedule(kind, spec, interval, tz)


@pytest.mark.parametrize(
    ("after", "expected"),
    [
        ("08:30", "08:31"),
        ("08:59", "09:00"),
        ("09:30", "09:31"),
        ("09:59", "10:00"),
    ],
)
def test_cron_runs_in_utc_order_across_fall_back(after: str, expected: str) -> None:
    assert (
        compute_next_run_at(
            "cron",
            "* * * * *",
            timezone="America/Los_Angeles",
            after_dt=datetime.fromisoformat(f"2026-11-01T{after}:00+00:00"),
        )
        == f"2026-11-01T{expected}:00+00:00"
    )


def test_cron_skips_nonexistent_minutes_on_spring_forward() -> None:
    assert (
        compute_next_run_at(
            "cron",
            "0 2,3 * * *",
            timezone="America/Los_Angeles",
            after_dt=datetime.fromisoformat("2026-03-08T09:59:00+00:00"),
        )
        == "2026-03-08T10:00:00+00:00"
    )


def test_compute_next_run_at_interval_calendar_timezone_and_cron() -> None:
    # Interval
    base = datetime(2026, 1, 15, 10, 0, 0, tzinfo=UTC)
    assert compute_next_run_at("interval", "", interval_sec=900, after_dt=base) == "2026-01-15T10:15:00+00:00"

    # Daily exact boundary is strictly AFTER after_dt
    assert compute_next_run_at("daily", "10:00", after_dt=base) == "2026-01-16T10:00:00+00:00"
    before = datetime(2026, 1, 15, 9, 59, 0, tzinfo=UTC)
    assert compute_next_run_at("daily", "10:00", after_dt=before) == "2026-01-15T10:00:00+00:00"

    # Weekdays: Friday 18:00 UTC -> Monday 09:00 UTC
    friday_eve = datetime(2026, 1, 16, 18, 0, 0, tzinfo=UTC)
    assert friday_eve.weekday() == 4
    next_wd = compute_next_run_at("weekdays", "09:00", after_dt=friday_eve)
    assert next_wd == "2026-01-19T09:00:00+00:00"
    assert datetime.fromisoformat(next_wd).weekday() == 0

    # Weekly: mon,wed,fri@09:30 from Wednesday 09:30 -> Friday 09:30
    wed_exact = datetime(2026, 1, 14, 9, 30, 0, tzinfo=UTC)
    assert compute_next_run_at("weekly", "mon,wed,fri@09:30", after_dt=wed_exact) == ("2026-01-16T09:30:00+00:00")

    # Timezone conversion: America/Los_Angeles (PST -08:00 in Jan, PDT -07:00 in Jul)
    jan_before = datetime(2026, 1, 15, 16, 45, 0, tzinfo=UTC)  # 08:45 PST
    assert (
        compute_next_run_at(
            "daily",
            "09:00",
            timezone="America/Los_Angeles",
            after_dt=jan_before,
        )
        == "2026-01-15T17:00:00+00:00"
    )

    jul_before = datetime(2026, 7, 15, 15, 45, 0, tzinfo=UTC)  # 08:45 PDT
    assert (
        compute_next_run_at(
            "daily",
            "09:00",
            timezone="America/Los_Angeles",
            after_dt=jul_before,
        )
        == "2026-07-15T16:00:00+00:00"
    )

    # Cron: */15 9-17 * * 1-5 on Friday at 17:45 UTC -> Monday at 09:00 UTC
    fri_17_45 = datetime(2026, 1, 16, 17, 45, 0, tzinfo=UTC)
    assert compute_next_run_at("cron", "*/15 9-17 * * 1-5", after_dt=fri_17_45) == ("2026-01-19T09:00:00+00:00")
    # Cron: */15 9-17 * * 1-5 at Monday 09:01 -> Monday 09:15
    mon_0901 = datetime(2026, 1, 19, 9, 1, 0, tzinfo=UTC)
    assert compute_next_run_at("cron", "*/15 9-17 * * 1-5", after_dt=mon_0901) == ("2026-01-19T09:15:00+00:00")
    # Cron Sunday equivalence: 0 and 7 both match Sunday (2026-01-18)
    sat_night = datetime(2026, 1, 17, 23, 30, 0, tzinfo=UTC)
    assert compute_next_run_at("cron", "0 12 * * 0", after_dt=sat_night) == "2026-01-18T12:00:00+00:00"
    assert compute_next_run_at("cron", "0 12 * * 7", after_dt=sat_night) == "2026-01-18T12:00:00+00:00"
    assert compute_next_run_at("cron", "0 12 * * sun", after_dt=sat_night) == "2026-01-18T12:00:00+00:00"


def test_legacy_automations_db_migration_and_backward_compat(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_auto.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE automations (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            agent TEXT NOT NULL,
            machine TEXT NOT NULL DEFAULT '',
            repo TEXT NOT NULL DEFAULT '',
            prompt TEXT NOT NULL,
            interval_sec INTEGER NOT NULL DEFAULT 3600,
            enabled INTEGER NOT NULL DEFAULT 1,
            next_run_at TEXT NOT NULL,
            last_run_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        INSERT INTO automations (
            id, name, agent, prompt, interval_sec, enabled, next_run_at, created_at, updated_at
        ) VALUES (
            'leg1', 'legacy-auto', 'coder', 'Check status', 1800, 1,
            '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00'
        );
        CREATE TABLE automation_runs (
            id TEXT PRIMARY KEY,
            automation_id TEXT NOT NULL REFERENCES automations(id) ON DELETE CASCADE,
            status TEXT NOT NULL,
            run_id TEXT NOT NULL DEFAULT '',
            summary TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            started_at TEXT NOT NULL,
            ended_at TEXT
        );
        INSERT INTO automation_runs (id, automation_id, status, started_at)
        VALUES ('ar1', 'leg1', 'succeeded', '2026-01-01T00:00:00+00:00');
        """
    )
    conn.close()

    app = create_app(db_path=db_path, hub_token=HUB_TOKEN, start_scheduler=False)
    transport = SyncASGITransport(app)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            autos = hub.list_automations()
            assert len(autos) == 1
            leg = autos[0]
            assert leg["schedule_kind"] == "interval"
            assert leg["schedule_spec"] == ""
            assert leg["timezone"] == "UTC"
            assert leg["target_mode"] == "temp"
            assert leg["bypass_permissions"] is False
            assert leg["schedule_label"] == "Every 30m"

            # Backward-compatible POST with only interval_sec
            created = hub.create_automation("compat", "planner", "Do triage", interval_sec=3600)
            assert created["schedule_kind"] == "interval"
            assert created["schedule_label"] == "Every 1h"
            assert created["target_mode"] == "temp"

            runs = hub.list_automation_runs(automation_id="leg1")
            assert len(runs) == 1
            assert runs[0]["trigger_source"] == "schedule"
            assert runs[0]["terminal"] == ""
            assert runs[0]["bead_id"] == ""
    finally:
        app.state.store.close()


def test_automations_schedule_patch_recompute_and_validation(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "hub.db", hub_token=HUB_TOKEN, start_scheduler=False)
    transport = SyncASGITransport(app)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            created = hub.create_automation(
                "morning-sync",
                "coder",
                "Check PRs",
                schedule_kind="weekdays",
                schedule_spec="09:00",
                timezone="America/Los_Angeles",
                target_mode="persistent",
                project="herdr",
                bypass_permissions=True,
                enabled=False,
            )
            assert created["schedule_kind"] == "weekdays"
            assert created["schedule_spec"] == "09:00"
            assert created["timezone"] == "America/Los_Angeles"
            assert created["target_mode"] == "persistent"
            assert created["project"] == "herdr"
            assert created["bypass_permissions"] is True
            assert created["enabled"] is False
            assert created["schedule_label"] == "Weekdays at 09:00 (America/Los_Angeles)"

            # Re-enable -> recomputes next_run_at
            old_next = created["next_run_at"]
            app.state.store._conn.execute(
                "UPDATE automations SET next_run_at = '2020-01-01T00:00:00+00:00' WHERE id = ?",
                (created["id"],),
            )
            re_enabled = hub.update_automation(created["id"], enabled=True)
            assert re_enabled["enabled"] is True
            assert re_enabled["next_run_at"] > "2025-01-01T00:00:00+00:00"
            assert old_next > "2025-01-01T00:00:00+00:00"

            # Patch schedule_kind -> cron recomputes next_run_at and schedule_label
            patched = hub.update_automation(
                created["id"],
                schedule_kind="cron",
                schedule_spec="*/15 9-17 * * 1-5",
                timezone="UTC",
            )
            assert patched["schedule_kind"] == "cron"
            assert patched["schedule_label"] == "Cron: */15 9-17 * * 1-5 (UTC)"

            # Team target mode does not require agent, requires team_slug
            team_auto = hub.create_automation(
                "nightly-team",
                "",
                "Run audit",
                schedule_kind="weekly",
                schedule_spec="fri@17:00",
                target_mode="team",
                team_slug="core-dev",
            )
            assert team_auto["target_mode"] == "team"
            assert team_auto["team_slug"] == "core-dev"
            assert team_auto["schedule_label"] == "Fri at 17:00 (UTC)"

        with httpx.Client(base_url="http://testserver", transport=transport) as raw:
            # Bad schedule / timezone / target_mode -> 400
            for bad_payload in (
                {"name": "x", "agent": "coder", "prompt": "p", "schedule_kind": "weekdays", "schedule_spec": "bad"},
                {
                    "name": "x",
                    "agent": "coder",
                    "prompt": "p",
                    "schedule_kind": "daily",
                    "schedule_spec": "09:00",
                    "timezone": "No/Such",
                },
                {"name": "x", "agent": "coder", "prompt": "p", "target_mode": "invalid"},
                {"name": "x", "agent": "coder", "prompt": "p", "target_mode": ""},
                {"name": "x", "agent": "coder", "prompt": "p", "target_mode": "   "},
                {"name": "x", "prompt": "p", "target_mode": "team"},
            ):
                resp = raw.post("/automations", json=bad_payload, headers=_auth_headers())
                assert resp.status_code == 400

            missing_agent = raw.post(
                "/automations",
                json={"name": "x", "prompt": "p", "target_mode": "temp"},
                headers=_auth_headers(),
            )
            assert missing_agent.status_code == 400
            assert missing_agent.json()["detail"] == "name, agent, and prompt are required"

            for bad_patch in (
                {"target_mode": ""},
                {"target_mode": "   "},
                {"target_mode": "team", "team_slug": "Bad Slug!"},
                {"project": "Invalid Project!"},
            ):
                patch_resp = raw.patch(
                    f"/automations/{created['id']}",
                    json=bad_patch,
                    headers=_auth_headers(),
                )
                assert patch_resp.status_code == 400
    finally:
        app.state.store.close()


def test_automation_persistent_temp_team_execution_and_runs_filter(tmp_path: Path) -> None:
    sent_calls: list[tuple[str, str]] = []
    cli_calls: list[list[str]] = []
    hc = RealisticHcRunner(
        terminals=[
            {"address": "dev-box-01/t-idle", "state": "live", "status": "idle"},
            {"address": "dev-box-01/t-busy", "state": "live", "status": "working"},
        ],
        machines=[{"name": "dev-box-01", "state": "connected"}],
        core_name="dev-box-01",
    )

    def fake_hc_sender(addr: str, body: str) -> tuple[bool, dict[str, Any]]:
        sent_calls.append((addr, body))
        return True, {"ok": True}

    def fake_team_cli_runner(args: list[str]) -> dict[str, Any]:
        cli_calls.append(list(args))
        if args[0] == "spawn":
            return {
                "run": {"id": "run-temp-1", "bead_id": "", "terminal": "dev-box-01/t-temp"},
                "terminal": "dev-box-01/t-temp",
            }
        if args[:2] == ["teams", "launch"]:
            return {
                "team": "core-dev",
                "mode": "team",
                "lead_terminal": "dev-box-01/t-lead",
                "runs": [{"run": {"id": "run-team-1"}, "terminal": "dev-box-01/t-lead"}],
            }
        raise AssertionError(f"Unexpected cli args: {args}")

    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hc_runner=hc.hub_runner,
        hc_sender=fake_hc_sender,
        team_cli_runner=fake_team_cli_runner,
        hub_machine="dev-box-01",
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            # Create persistent runs: one for proj-a (idle), one for proj-b (busy)
            r_idle = hub.create_run_intent(
                "",
                "coder",
                "dev-box-01",
                project="proj-a",
                terminal="dev-box-01/t-idle",
                is_temp=False,
            )
            hub.update_run(r_idle["id"], status="running")
            hc.terminals[0]["labels"] = {"team.run": r_idle["id"]}

            r_busy = hub.create_run_intent(
                "",
                "planner",
                "dev-box-01",
                project="proj-b",
                terminal="dev-box-01/t-busy",
                is_temp=False,
            )
            hub.update_run(r_busy["id"], status="running")
            hc.terminals[1]["labels"] = {"team.run": r_busy["id"]}

            # 1. Persistent immediate send (idle)
            a_pers_idle = hub.create_automation(
                "pers-idle",
                "coder",
                "Run health check",
                target_mode="persistent",
                project="proj-a",
            )
            ar_idle = hub.run_automation(a_pers_idle["id"])
            assert ar_idle["status"] == "succeeded"
            assert ar_idle["trigger_source"] == "manual"
            assert ar_idle["run_id"] == r_idle["id"]
            assert ar_idle["terminal"] == "dev-box-01/t-idle"
            assert "Delivered prompt" in ar_idle["summary"]
            assert sent_calls == [("t-idle", "Run health check")]
            msgs_idle = hub.list_messages(status="delivered")
            assert any(m["body"] == "Run health check" and m["to_addr"] == "dev-box-01/t-idle" for m in msgs_idle)

            # 2. Persistent queued delivery (busy/working)
            a_pers_busy = hub.create_automation(
                "pers-busy",
                "planner",
                "Queue triage",
                target_mode="persistent",
                project="proj-b",
            )
            ar_busy = hub.run_automation(a_pers_busy["id"])
            assert ar_busy["status"] == "succeeded"
            assert ar_busy["terminal"] == "dev-box-01/t-busy"
            assert "Queued prompt" in ar_busy["summary"]
            queued_msgs = hub.list_messages(status="queued")
            assert any(m["body"] == "Queue triage" and m["to_addr"] == "dev-box-01/t-busy" for m in queued_msgs)

            # 3. Persistent missing live terminal -> clear error
            a_pers_missing = hub.create_automation(
                "pers-missing",
                "ghost",
                "Ping",
                target_mode="persistent",
            )
            ar_missing = hub.run_automation(a_pers_missing["id"])
            assert ar_missing["status"] == "failed"
            assert ar_missing["error"] == "no live persistent terminal for agent 'ghost'"

            # 4. Temp target mode via due scheduler -> trigger_source="schedule"
            past_due = "2020-01-01T00:00:00+00:00"
            a_temp = hub.create_automation(
                "temp-job",
                "coder",
                "Clean repo",
                machine="dev-box-01",
                repo="/srv/repo",
                project="proj-a",
                bypass_permissions=True,
                target_mode="temp",
                next_run_at=past_due,
            )
            due_runs = run_due_automations(
                app.state.store,
                hc_runner=hc.hub_runner,
                hc_sender=fake_hc_sender,
                team_cli_runner=fake_team_cli_runner,
                hub_machine="dev-box-01",
            )
            assert len(due_runs) == 1
            assert due_runs[0]["status"] == "succeeded"
            assert due_runs[0]["trigger_source"] == "schedule"
            assert due_runs[0]["run_id"] == "run-temp-1"
            assert due_runs[0]["terminal"] == "dev-box-01/t-temp"
            assert cli_calls[-1] == [
                "spawn",
                "--task",
                "Clean repo",
                "--on",
                "dev-box-01",
                "--repo",
                "/srv/repo",
                "--project",
                "proj-a",
                "--bypass-permissions",
                "--json",
                "--",
                "coder",
            ]

            # 5. Team target mode
            a_team = hub.create_automation(
                "team-job",
                "",
                "Audit codebase",
                machine="dev-box-01",
                repo="/srv/repo",
                project="proj-a",
                bypass_permissions=True,
                target_mode="team",
                team_slug="core-dev",
            )
            ar_team = run_automation_now(
                app.state.store,
                a_team,
                hc_runner=hc.hub_runner,
                hc_sender=fake_hc_sender,
                team_cli_runner=fake_team_cli_runner,
                hub_machine="dev-box-01",
                trigger_source="manual",
            )
            assert ar_team["status"] == "succeeded"
            assert ar_team["terminal"] == "dev-box-01/t-lead"
            assert ar_team["run_id"] == "run-team-1"
            assert cli_calls[-1] == [
                "teams",
                "launch",
                "--task",
                "Audit codebase",
                "--on",
                "dev-box-01",
                "--repo",
                "/srv/repo",
                "--project",
                "proj-a",
                "--bypass-permissions",
                "--json",
                "--",
                "core-dev",
            ]

            # Filter runs by automation_id
            assert len(hub.list_automation_runs(automation_id=a_pers_idle["id"])) == 1
            assert len(hub.list_automation_runs(automation_id=a_temp["id"])) == 1
            assert len(hub.list_automation_runs()) == 5
    finally:
        app.state.store.close()


def test_hung_automation_does_not_block_reconcile_and_tasks_are_bounded(tmp_path: Path) -> None:
    reconcile_calls = 0
    reconcile_lock = threading.Lock()
    hang_entered = threading.Event()
    hang_release = threading.Event()
    fast_done = threading.Event()
    active_lock = threading.Lock()
    active_count = 0
    max_active_seen = 0
    bounded_entered = threading.Event()
    bounded_release = threading.Event()
    started_names: list[str] = []

    def fake_hc_runner(args: list[str]) -> dict[str, Any]:
        nonlocal reconcile_calls
        assert args == ["ls", "--all", "--json"]
        with reconcile_lock:
            reconcile_calls += 1
        return realistic_snapshot()

    def fake_auto_runner(auto: dict[str, Any]) -> dict[str, Any]:
        nonlocal active_count, max_active_seen
        name = str(auto["name"])
        with active_lock:
            active_count += 1
            max_active_seen = max(max_active_seen, active_count)
            started_names.append(name)
        try:
            if name == "hung-job":
                hang_entered.set()
                hang_release.wait(timeout=5.0)
                return {"run_id": "run-hung"}
            if name == "fast-job":
                fast_done.set()
                return {"run_id": "run-fast"}
            bounded_entered.set()
            bounded_release.wait(timeout=5.0)
            return {"run_id": f"run-{name}"}
        finally:
            with active_lock:
                active_count -= 1

    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hc_runner=fake_hc_runner,
        automation_runner=fake_auto_runner,
        max_concurrent_runs=2,
        start_scheduler=True,
        reconcile_interval_sec=0.03,
        delivery_interval_sec=60.0,
    )
    try:
        with TestClient(app) as client:
            past = "2020-01-01T00:00:00+00:00"
            r_hang = client.post(
                "/automations",
                json={"name": "hung-job", "agent": "coder", "prompt": "hang", "next_run_at": past},
                headers=_auth_headers(),
            )
            assert r_hang.status_code == 201
            r_fast = client.post(
                "/automations",
                json={"name": "fast-job", "agent": "coder", "prompt": "fast", "next_run_at": past},
                headers=_auth_headers(),
            )
            assert r_fast.status_code == 201

            assert hang_entered.wait(timeout=2.0), "hung automation did not start"
            assert fast_done.wait(timeout=2.0), "fast automation was blocked by hung automation"

            # Reconcile loop must continue advancing while hung-job is still blocked
            with reconcile_lock:
                base_reconcile = reconcile_calls
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                with reconcile_lock:
                    if reconcile_calls >= base_reconcile + 3:
                        break
                time.sleep(0.02)
            with reconcile_lock:
                assert reconcile_calls >= base_reconcile + 3

            # Verify max_concurrent_runs=2 bounds concurrent background automation tasks
            for idx in range(2):
                resp = client.post(
                    "/automations",
                    json={"name": f"bound-{idx}", "agent": "coder", "prompt": "wait", "next_run_at": past},
                    headers=_auth_headers(),
                )
                assert resp.status_code == 201
            assert bounded_entered.wait(timeout=2.0)
            time.sleep(0.15)
            assert max_active_seen <= 2
            assert len([n for n in started_names if n.startswith("bound-")]) == 1
    finally:
        hang_release.set()
        bounded_release.set()


def test_overlapping_manual_and_scheduled_run_executes_once(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "hub.db", hub_token=HUB_TOKEN, start_scheduler=False)
    try:
        # 1. Scheduled run in flight -> concurrent manual POST gets 409 Conflict
        sched_entered = threading.Event()
        sched_release = threading.Event()
        calls_a: list[str] = []

        def slow_runner(auto: dict[str, Any]) -> dict[str, Any]:
            calls_a.append(str(auto["id"]))
            sched_entered.set()
            assert sched_release.wait(timeout=30.0), "timed out waiting to release scheduled runner"
            return {"run_id": "run-single"}

        app.state.ctx.automation_runner = slow_runner
        with TestClient(app) as client:
            past = "2020-01-01T00:00:00+00:00"
            a1 = client.post(
                "/automations",
                json={"name": "overlap-1", "agent": "coder", "prompt": "run once", "next_run_at": past},
                headers=_auth_headers(),
            ).json()

            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                sched_fut = pool.submit(run_due_automations, app.state.store, slow_runner)
                try:
                    assert sched_entered.wait(timeout=30.0), "scheduled automation did not enter runner"
                    manual_resp = client.post(f"/automations/{a1['id']}/run", headers=_auth_headers())
                    assert manual_resp.status_code == 409
                    assert manual_resp.json()["detail"] == "automation_already_running"
                finally:
                    sched_release.set()
                sched_runs = sched_fut.result(timeout=30.0)

            assert len(sched_runs) == 1
            assert sched_runs[0]["status"] == "succeeded"
            assert len(calls_a) == 1
            assert len(app.state.store.list_automation_runs(automation_id=a1["id"])) == 1

            # 2. Manual run in flight -> concurrent scheduled tick skips it
            man_entered = threading.Event()
            man_release = threading.Event()
            calls_b: list[str] = []

            def slow_manual_runner(auto: dict[str, Any]) -> dict[str, Any]:
                calls_b.append(str(auto["id"]))
                man_entered.set()
                assert man_release.wait(timeout=30.0), "timed out waiting to release manual runner"
                return {"run_id": "run-manual"}

            app.state.ctx.automation_runner = slow_manual_runner
            a2 = client.post(
                "/automations",
                json={"name": "overlap-2", "agent": "coder", "prompt": "run once", "next_run_at": past},
                headers=_auth_headers(),
            ).json()

            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                man_fut = pool.submit(client.post, f"/automations/{a2['id']}/run", headers=_auth_headers())
                try:
                    assert man_entered.wait(timeout=30.0), "manual automation did not enter runner"
                    sched_res = run_due_automations(app.state.store, slow_manual_runner)
                    assert sched_res == []
                finally:
                    man_release.set()
                man_resp = man_fut.result(timeout=30.0)

            assert man_resp.status_code == 200
            assert man_resp.json()["trigger_source"] == "manual"
            assert len(calls_b) == 1
            assert len(app.state.store.list_automation_runs(automation_id=a2["id"])) == 1

            # 3. Barrier race between manual POST and scheduled run_due_automations -> 1 run total
            barrier = threading.Barrier(2)
            race_entered = threading.Event()
            race_release = threading.Event()
            calls_c: list[str] = []

            def race_runner(auto: dict[str, Any]) -> dict[str, Any]:
                calls_c.append(str(auto["id"]))
                race_entered.set()
                assert race_release.wait(timeout=30.0), "timed out waiting to release race runner"
                return {"run_id": "run-race"}

            app.state.ctx.automation_runner = race_runner
            a3 = client.post(
                "/automations",
                json={"name": "overlap-3", "agent": "coder", "prompt": "race", "next_run_at": past},
                headers=_auth_headers(),
            ).json()

            def _do_manual() -> int:
                barrier.wait(timeout=30.0)
                return client.post(f"/automations/{a3['id']}/run", headers=_auth_headers()).status_code

            def _do_sched() -> list[dict[str, Any]]:
                barrier.wait(timeout=30.0)
                return run_due_automations(app.state.store, race_runner)

            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                f_man = pool.submit(_do_manual)
                f_sch = pool.submit(_do_sched)
                try:
                    assert race_entered.wait(timeout=30.0), "neither contender entered runner"
                    done, _pending = concurrent.futures.wait(
                        [f_man, f_sch],
                        timeout=30.0,
                        return_when=concurrent.futures.FIRST_COMPLETED,
                    )
                    assert len(done) == 1, f"expected losing contender to finish while winner held, got {len(done)}"
                finally:
                    race_release.set()
                man_code = f_man.result(timeout=30.0)
                sch_runs = f_sch.result(timeout=30.0)

            assert (man_code == 200 and len(sch_runs) == 0) or (man_code == 409 and len(sch_runs) == 1)
            assert len(calls_c) == 1
            assert len(app.state.store.list_automation_runs(automation_id=a3["id"])) == 1
    finally:
        app.state.store.close()


def test_corrupt_schedule_isolated_per_automation(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "hub.db", hub_token=HUB_TOKEN, start_scheduler=False)
    try:
        with TestClient(app) as client:
            past = "2020-01-01T00:00:00+00:00"
            bad = client.post(
                "/automations",
                json={"name": "corrupt-job", "agent": "coder", "prompt": "bad", "next_run_at": past},
                headers=_auth_headers(),
            ).json()
            good = client.post(
                "/automations",
                json={"name": "good-job", "agent": "coder", "prompt": "good", "next_run_at": past},
                headers=_auth_headers(),
            ).json()

            # Corrupt schedule directly in SQLite so compute_next_run_at raises ValueError
            app.state.store._conn.execute(
                "UPDATE automations SET schedule_kind = 'cron', schedule_spec = 'not-a-cron' WHERE id = ?",
                (bad["id"],),
            )

            executed: list[str] = []

            def fake_runner(auto: dict[str, Any]) -> dict[str, Any]:
                executed.append(str(auto["id"]))
                return {"run_id": "run-good"}

            results = run_due_automations(app.state.store, fake_runner)
            by_auto = {r["automation_id"]: r for r in results}
            assert bad["id"] in by_auto
            assert by_auto[bad["id"]]["status"] == "failed"
            assert "invalid_schedule" in by_auto[bad["id"]]["error"]
            assert good["id"] in by_auto
            assert by_auto[good["id"]]["status"] == "succeeded"
            assert executed == [good["id"]]

            # Manual run on corrupt schedule also fails cleanly without 500
            manual_bad = client.post(f"/automations/{bad['id']}/run", headers=_auth_headers())
            assert manual_bad.status_code == 200
            assert manual_bad.json()["status"] == "failed"
            assert "invalid_schedule" in manual_bad.json()["error"]
    finally:
        app.state.store.close()


def test_next_run_at_normalized_to_utc_and_invalid_rejected(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "hub.db", hub_token=HUB_TOKEN, start_scheduler=False)
    try:
        with TestClient(app) as client:
            # Offset +02:00 (09:00+02:00 == 07:00 UTC) must be stored as UTC ISO and match 08:00 UTC due check
            resp_plus2 = client.post(
                "/automations",
                json={
                    "name": "tz-plus2",
                    "agent": "coder",
                    "prompt": "check",
                    "next_run_at": "2026-11-30T09:00:00+02:00",
                },
                headers=_auth_headers(),
            )
            assert resp_plus2.status_code == 201
            created = resp_plus2.json()
            assert created["next_run_at"] == "2026-11-30T07:00:00+00:00"

            due_ids = [a["id"] for a in app.state.store.list_due_automations("2026-11-30T08:00:00+00:00")]
            assert created["id"] in due_ids

            # Trailing 'Z' normalized to canonical UTC ISO '+00:00'
            resp_z = client.post(
                "/automations",
                json={
                    "name": "tz-z",
                    "agent": "coder",
                    "prompt": "check",
                    "next_run_at": "2026-11-30T09:00:00Z",
                },
                headers=_auth_headers(),
            )
            assert resp_z.status_code == 201
            assert resp_z.json()["next_run_at"] == "2026-11-30T09:00:00+00:00"

            # PATCH with negative offset normalizes to UTC ISO
            resp_patch = client.patch(
                f"/automations/{created['id']}",
                json={"next_run_at": "2026-11-30T09:00:00-05:00"},
                headers=_auth_headers(),
            )
            assert resp_patch.status_code == 200
            assert resp_patch.json()["next_run_at"] == "2026-11-30T14:00:00+00:00"

            # Invalid next_run_at returns 400 on POST and PATCH
            for bad_next in ("not-a-timestamp", "", "   ", "2026-13-99T00:00:00Z", 12345):
                bad_post = client.post(
                    "/automations",
                    json={"name": "bad", "agent": "coder", "prompt": "p", "next_run_at": bad_next},
                    headers=_auth_headers(),
                )
                assert bad_post.status_code == 400

            for bad_patch_val in ("not-a-timestamp", "", "   ", None, 12345):
                bad_patch = client.patch(
                    f"/automations/{created['id']}",
                    json={"next_run_at": bad_patch_val},
                    headers=_auth_headers(),
                )
                assert bad_patch.status_code == 400
    finally:
        app.state.store.close()
