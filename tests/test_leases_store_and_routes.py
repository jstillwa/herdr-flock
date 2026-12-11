"""Tests for bead ownership leases, reconciler renewal/expiry, and breaker escalation."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from herdr_team import cli
from herdr_team.commands.assign import assign_bead
from herdr_team.commands.complete import complete_bead
from herdr_team.commands.spawn import spawn_worker
from herdr_team.config import TeamConfig, load_config, save_config
from herdr_team.hub import migrations
from herdr_team.hub.app import create_app
from herdr_team.hub.reconciler import reconcile_once
from herdr_team.hub.store_core import HubStore
from herdr_team.hub_client import HubClient
from herdr_team.identity import IdentityContext
from tests._asgi import SyncASGITransport
from tests._git_fixtures import copy_git_template
from tests._hub_fixtures import HUB_TOKEN, _snap_with_terms
from tests._hub_fixtures import LeaseFakeBd as _FakeBd
from tests._hub_fixtures import _auth_headers as _auth

REPO_ROOT = Path(__file__).resolve().parents[1]
AGENTS_DIR = REPO_ROOT / "agents"


def test_lease_store_migration_lifecycle_and_run_binding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "leases_v21.db"
    with monkeypatch.context() as pre:
        pre.setattr(migrations, "MIGRATIONS", [(v, fn) for v, fn in migrations.MIGRATIONS if v <= 21])
        old_store = HubStore(db_path)
        old_store.create_run_intent(
            bead_id="bd-pre",
            agent="coder",
            machine="core:hub-core-1",
            terminal="core:hub-core-1/t1",
        )
        old_store.close()

    store = HubStore(db_path)
    try:
        conn = sqlite3.connect(str(db_path))
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}
        conn.close()
        assert "bead_leases" in tables

        t0 = datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC)
        c1, r1 = store.create_run_intent(
            bead_id="bd-1",
            agent="coder",
            machine="core:hub-core-1",
            terminal="core:hub-core-1/t1",
        )
        assert c1 == 201
        l1 = store.get_bead_lease("bd-1")
        assert l1 is not None
        assert l1["agent"] == "coder"
        assert l1["run_id"] == r1["id"]
        assert l1["status"] == "active"
        assert l1["escalation_stage"] == "none"

        # Contending acquire without force returns 409 bead_lease_held
        c_dup, dup_payload = store.acquire_bead_lease(
            "bd-1",
            agent="reviewer",
            run_id="r-other",
            machine="core:hub-core-1",
            terminal="core:hub-core-1/t2",
            now_ts=t0,
        )
        assert c_dup == 409
        assert dup_payload["detail"] == "bead_lease_held"

        # Renew by wrong run_id returns 409; matching run_id advances heartbeat and expires_at
        c_wrong, _ = store.renew_bead_lease("bd-1", run_id="r-other", now_ts=t0 + timedelta(seconds=20))
        assert c_wrong == 409
        c_ok, renewed = store.renew_bead_lease(
            "bd-1",
            run_id=r1["id"],
            terminal="core:hub-core-1/t1",
            lease_sec=120.0,
            now_ts=t0 + timedelta(seconds=30),
        )
        assert c_ok == 200
        assert renewed["heartbeat"] == (t0 + timedelta(seconds=30)).isoformat()
        assert renewed["expires_at"] == (t0 + timedelta(seconds=150)).isoformat()

        # Completing run automatically releases the lease
        store.update_run(r1["id"], {"status": "completed", "outcome": "review"})
        l1_after = store.get_bead_lease("bd-1")
        assert l1_after is not None
        assert l1_after["status"] == "released"
        assert l1_after["release_reason"] == "review"

        # Force acquire unbinds old active persistent run cleanly
        _, p_run = store.create_run_intent(
            bead_id="",
            agent="coder",
            machine="core:hub-core-1",
            terminal="core:hub-core-1/t5",
            is_temp=False,
        )
        store.update_run(p_run["id"], {"status": "running", "bead_id": "bd-2"})
        assert store.get_bead_lease("bd-2")["run_id"] == p_run["id"]

        c_force, l_force = store.acquire_bead_lease(
            "bd-2",
            agent="planner",
            run_id="r-new",
            machine="core:hub-core-1",
            terminal="core:hub-core-1/t6",
            force=True,
            now_ts=t0,
        )
        assert c_force == 200
        assert l_force["agent"] == "planner"
        assert l_force["run_id"] == "r-new"
        assert store.get_run(p_run["id"])["bead_id"] == ""
    finally:
        store.close()


def test_leases_http_routes_settings_snapshot_and_cli_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    id_ctx = IdentityContext.from_discovery(
        {"core": {"id": "hub-core-1", "name": "dev-host-1"}},
        {"machines": []},
    )
    bd = _FakeBd(
        {
            "bd-snap": {"title": "Snapshot lease bead", "status": "in_progress", "assignee": "coder"},
        }
    )
    app = create_app(
        db_path=tmp_path / "routes.db",
        hub_token=HUB_TOKEN,
        bd_client=bd,
        identity_context=id_ctx,
        strict_identity=True,
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    with TestClient(app) as raw, HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
        assert raw.get("/leases").status_code == 401
        assert hub.list_bead_leases() == []

        # Settings defaults and validation
        s0 = hub.get_settings()
        assert s0["bead_lease_sec"] == 300
        assert s0["breaker_interrupt_sec"] == 0
        assert s0["breaker_release_sec"] == 0
        for bad_val in (-1, 5, 90000, True, "30"):
            resp = raw.patch("/settings", json={"bead_lease_sec": bad_val}, headers=_auth())
            assert resp.status_code == 400
            resp_i = raw.patch("/settings", json={"breaker_interrupt_sec": bad_val}, headers=_auth())
            assert resp_i.status_code == 400
            resp_r = raw.patch("/settings", json={"breaker_release_sec": bad_val}, headers=_auth())
            assert resp_r.status_code == 400

        s1 = hub.update_settings(
            bead_lease_sec=180,
            breaker_interrupt_sec=90,
            breaker_release_sec=60,
        )
        assert s1["bead_lease_sec"] == 180
        assert s1["breaker_interrupt_sec"] == 90
        assert s1["breaker_release_sec"] == 60

        # Acquire, renew, snapshot join, and release
        lease = hub.acquire_bead_lease(
            "bd-snap",
            agent="coder",
            run_id="r-1",
            machine="core:hub-core-1",
            terminal="core:hub-core-1/t1",
            lease_sec=120,
        )
        assert lease["status"] == "active"
        renewed = hub.renew_bead_lease(
            "bd-snap",
            run_id="r-1",
            terminal="core:hub-core-1/t1",
        )
        assert renewed["status"] == "active"

        snap = hub.get_snapshot()
        assert "leases" in snap["features"]
        assert len(snap["leases"]) == 1
        row = snap["assignments"][0]
        assert row["bead_id"] == "bd-snap"
        assert row["lease_status"] == "active"
        assert row["escalation_stage"] == "none"

        # CLI beads show surfaces Lease line
        cfg_path = tmp_path / "config.toml"
        save_config(TeamConfig(bead_lease_sec=180, breaker_interrupt_sec=90, breaker_release_sec=60), cfg_path)
        assert load_config(cfg_path, apply_env=False).bead_lease_sec == 180
        rc = cli.main(
            ["beads", "show", "bd-snap"],
            config_path=str(cfg_path),
            hub_client=hub,
            bd_client=bd,
        )
        assert rc == 0
        out = capsys.readouterr().out
        assert "Lease: active | Expires:" in out

        rel = hub.release_bead_lease("bd-snap", run_id="r-1", reason="manual_test")
        assert rel["status"] == "released"
        assert hub.get_bead_lease("bd-snap")["release_reason"] == "manual_test"

        # CLI config set syncs lease & breaker settings
        rc_cfg = cli.main(
            [
                "config",
                "set",
                "--bead-lease-sec",
                "240",
                "--breaker-interrupt-sec",
                "120",
                "--breaker-release-sec",
                "60",
                "--sync-hub",
                "--json",
            ],
            config_path=str(cfg_path),
            hub_client=hub,
            bd_client=bd,
        )
        assert rc_cfg == 0
        cfg_out = json.loads(capsys.readouterr().out)
        assert cfg_out["hub_synced"] is True
        assert cfg_out["hub_settings"]["bead_lease_sec"] == 240
        assert cfg_out["hub_settings"]["breaker_interrupt_sec"] == 120
        assert cfg_out["hub_settings"]["breaker_release_sec"] == 60


def test_assign_spawn_complete_lease_integration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TEAM_IS_TEMP", raising=False)
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    monkeypatch.delenv("TEAM_RUN_ID", raising=False)

    repo = tmp_path / "repo"
    copy_git_template(repo)

    id_ctx = IdentityContext.from_discovery(
        {"core": {"id": "hub-core-1", "name": "dev-host-1"}},
        {"machines": []},
    )
    bd = _FakeBd(
        {
            "bd-p1": {"title": "Persistent task", "status": "open", "assignee": None},
            "bd-s1": {"title": "Spawned task", "status": "open", "assignee": None},
        }
    )
    hc_terms = [
        {
            "address": "t1",
            "name": "implementer",
            "state": "live",
            "status": "idle",
            "turn": 1,
            "labels": {"team.agent": "implementer", "team.persistent": "1"},
        },
        {
            "address": "t2",
            "name": "planner",
            "state": "live",
            "status": "idle",
            "turn": 1,
            "labels": {"team.agent": "planner", "team.persistent": "1"},
        },
    ]

    def hc_runner(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        sub = argv[1] if len(argv) > 1 else ""
        if sub == "server" and len(argv) > 2 and argv[2] == "status":
            return subprocess.CompletedProcess(
                argv, 0, stdout=json.dumps({"core": {"id": "hub-core-1", "name": "dev-host-1"}}), stderr=""
            )
        if sub == "machine" and len(argv) > 2 and argv[2] == "ls":
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"machines": []}), stderr="")
        if sub == "ls":
            return subprocess.CompletedProcess(
                argv, 0, stdout=json.dumps({"machines": [], "terminals": hc_terms}), stderr=""
            )
        if sub == "send":
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")
        if sub == "run":
            return subprocess.CompletedProcess(
                argv, 0, stdout=json.dumps({"address": "t9", "name": "implementer-bd-s1"}), stderr=""
            )
        if sub == "get":
            return subprocess.CompletedProcess(
                argv, 0, stdout=json.dumps({"address": "t9", "state": "live"}), stderr=""
            )
        return subprocess.CompletedProcess(argv, 0, stdout="{}", stderr="")

    app = create_app(
        db_path=tmp_path / "int.db",
        hub_token=HUB_TOKEN,
        bd_client=bd,
        hc_runner=lambda args: hc_runner(["hc", *args]),
        identity_context=id_ctx,
        strict_identity=True,
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    cfg = TeamConfig(
        default_repo=str(repo),
        worktree_root=str(tmp_path / "wts"),
        default_machine="local",
        hub_machine="dev-host-1",
    )

    with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
        r_impl = hub.create_run_intent(
            bead_id="",
            agent="implementer",
            machine="core:hub-core-1",
            terminal="core:hub-core-1/t1",
            is_temp=False,
        )
        hub.update_run(r_impl["id"], status="running")
        r_plan = hub.create_run_intent(
            bead_id="",
            agent="planner",
            machine="core:hub-core-1",
            terminal="core:hub-core-1/t2",
            is_temp=False,
        )
        hub.update_run(r_plan["id"], status="running")

        # 1. Assign bd-p1 to implementer -> creates active lease
        res_a = assign_bead(
            agent_name="implementer",
            bead_id="bd-p1",
            cfg=cfg,
            bd_client=bd,
            hub_client=hub,
            hc_runner=hc_runner,
            identity_ctx=id_ctx,
        )
        assert res_a["assigned"] is True
        lease_p1 = hub.get_bead_lease("bd-p1")
        assert lease_p1["status"] == "active"
        assert lease_p1["agent"] == "implementer"
        assert lease_p1["run_id"] == r_impl["id"]

        # 2. Force reassign bd-p1 to planner -> transfers lease & unbinds implementer run
        res_f = assign_bead(
            agent_name="planner",
            bead_id="bd-p1",
            cfg=cfg,
            bd_client=bd,
            hub_client=hub,
            force=True,
            hc_runner=hc_runner,
            identity_ctx=id_ctx,
        )
        assert res_f["assigned"] is True
        lease_p1_f = hub.get_bead_lease("bd-p1")
        assert lease_p1_f["agent"] == "planner"
        assert lease_p1_f["run_id"] == r_plan["id"]
        assert hub.get_run(r_impl["id"])["bead_id"] == ""

        # 3. Complete bd-p1 -> releases lease and clears planner run bead_id
        complete_bead(
            bead_id="bd-p1",
            hub_client=hub,
            bd_client=bd,
            outcome="review",
            hc_runner=hc_runner,
        )
        assert hub.get_bead_lease("bd-p1")["status"] == "released"
        assert hub.get_run(r_plan["id"])["bead_id"] == ""

        # 4. Spawn worker on bd-s1 -> acquires lease; complete_bead -> releases lease
        sp = spawn_worker(
            agent="coder",
            bead_id="bd-s1",
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=hc_runner,
            agent_dirs=[AGENTS_DIR],
            identity_ctx=id_ctx,
            launch_probe_delay_sec=0.0,
        )
        s_run_id = sp["run"]["id"]
        lease_s1 = hub.get_bead_lease("bd-s1")
        assert lease_s1["status"] == "active"
        assert lease_s1["agent"] == "coder"
        assert lease_s1["run_id"] == s_run_id
        assert lease_s1["terminal"] == "core:hub-core-1/t9"

        complete_bead(
            bead_id="bd-s1",
            hub_client=hub,
            bd_client=bd,
            outcome="done",
            hc_runner=hc_runner,
        )
        assert hub.get_bead_lease("bd-s1")["status"] == "released"

        # 5. Standalone worker (lead_addr="human") also escalates notify -> interrupt -> release
        r_solo = hub.create_run_intent(
            bead_id="bd-s1",
            agent="coder",
            machine="core:hub-core-1",
            terminal="core:hub-core-1/t1",
            lead_addr="human",
        )
        assert r_solo["status"] == "starting"
        hub.update_run(r_solo["id"], status="running")
        assert hub.get_bead_lease("bd-s1")["status"] == "active"
        bd.issues["bd-s1"]["status"] = "in_progress"
        bd.issues["bd-s1"]["assignee"] = "coder"
        bd.issues["bd-s1"]["labels"] = ["agent:coder"]
        app.state.store.set_setting("working_watchdog_sec", "0")
        app.state.store.set_setting("idle_watchdog_sec", "0")
        app.state.store.set_setting("loop_watchdog_count", "2")
        app.state.store.set_setting("breaker_interrupt_sec", "30")
        app.state.store.set_setting("breaker_release_sec", "30")
        solo_interrupts: list[str] = []
        solo_snap = _snap_with_terms(
            [
                {
                    "address": "t1",
                    "state": "live",
                    "status": "working",
                    "turn": 1,
                    "labels": {"team.run": r_solo["id"]},
                },
            ]
        )
        t_s = datetime(2026, 5, 2, 12, 0, 0, tzinfo=UTC)
        reconcile_once(
            app.state.store,
            solo_snap,
            bd_client=bd,
            hc_reader=lambda _: "stuck solo",
            hc_interrupter=solo_interrupts.append,
            hub_machine="core:hub-core-1",
            identity_ctx=id_ctx,
            strict_identity=True,
            now_ts=t_s,
        )
        reconcile_once(
            app.state.store,
            solo_snap,
            bd_client=bd,
            hc_reader=lambda _: "stuck solo",
            hc_interrupter=solo_interrupts.append,
            hub_machine="core:hub-core-1",
            identity_ctx=id_ctx,
            strict_identity=True,
            now_ts=t_s + timedelta(seconds=20),
        )
        assert hub.get_bead_lease("bd-s1")["escalation_stage"] == "notified"
        reconcile_once(
            app.state.store,
            solo_snap,
            bd_client=bd,
            hc_reader=lambda _: "stuck solo",
            hc_interrupter=solo_interrupts.append,
            hub_machine="core:hub-core-1",
            identity_ctx=id_ctx,
            strict_identity=True,
            now_ts=t_s + timedelta(seconds=55),
        )
        assert solo_interrupts == ["t1"]
        assert hub.get_bead_lease("bd-s1")["escalation_stage"] == "interrupted"
        reconcile_once(
            app.state.store,
            solo_snap,
            bd_client=bd,
            hc_reader=lambda _: "stuck solo",
            hc_interrupter=solo_interrupts.append,
            hub_machine="core:hub-core-1",
            identity_ctx=id_ctx,
            strict_identity=True,
            now_ts=t_s + timedelta(seconds=90),
        )
        assert hub.get_bead_lease("bd-s1")["status"] == "released"
        assert bd.issues["bd-s1"]["status"] == "open"
        assert bd.issues["bd-s1"]["assignee"] is None
