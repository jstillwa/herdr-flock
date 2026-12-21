"""Tests for permanent core identity discovery, strict boundaries, migration, and repair."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from herdr_team import cli
from herdr_team.config import TeamConfig
from herdr_team.hub import identity_repairs, migrations
from herdr_team.hub.delivery import deliver_queued_messages_once
from herdr_team.hub.reconciler import reconcile_once
from herdr_team.hub.store_core import HubStore
from herdr_team.hub_client import HubClient
from herdr_team.hub_server import create_app
from herdr_team.identity import (
    discover_identity_context,
)
from tests._asgi import SyncASGITransport
from tests._hub_fixtures import (
    HUB_TOKEN,
    IdentityHcRunner,
    _asgi_client,
    _hub_hc_wrapper,
)
from tests._hub_fixtures import _auth_headers as _auth


def test_migration_v15_quarantines_mixed_legacy_rows_excludes_and_repairs_atomically(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "legacy_v14.db"

    # Build a v14 DB containing mixed canonical, sentinel, and legacy rows.
    with monkeypatch.context() as legacy:
        legacy.setattr(migrations, "MIGRATIONS", [(v, fn) for v, fn in migrations.MIGRATIONS if v <= 14])
        old_store = HubStore(db_path)
        try:
            _, r_canon = old_store.create_run_intent(
                bead_id="bd-canon",
                agent="coder",
                machine="core:H",
                terminal="core:H/t1",
                lead_addr="human",
            )
            old_store.update_run(r_canon["id"], {"status": "running"})

            _, r_legacy = old_store.create_run_intent(
                bead_id="bd-legacy",
                agent="coder",
                machine="local",
                terminal="local/t12",
                lead_addr="t0",
                is_temp=False,
            )
            old_store.update_run(r_legacy["id"], {"status": "running"})

            _, r_conflict = old_store.create_run_intent(
                bead_id="bd-conflict",
                agent="coder",
                machine="core:A",
                terminal="core:B/t12",
                lead_addr="core:H/t1",
            )
            old_store.update_run(r_conflict["id"], {"status": "running"})

            m_canon = old_store.post_message(
                from_addr="human",
                to_addr="core:H/t1",
                body="canon msg",
                status="queued",
            )
            m_legacy = old_store.post_message(
                from_addr="t0",
                to_addr="t12",
                body="legacy msg",
                run_id=r_legacy["id"],
                status="queued",
            )
            m_ambig = old_store.post_message(
                from_addr="automation",
                to_addr="box/t5",
                body="ambig recipient",
                status="queued",
            )

            q_legacy = old_store.create_question(
                bead_id="bd-legacy",
                question="Which branch?",
                run_id=r_legacy["id"],
                terminal="local/t12",
                lead_addr="t0",
            )

            # Seed v14 automations directly (table predates v37 no_worktree column).
            ts_v14 = "2020-01-01T00:00:00+00:00"
            a_wildcard = {"id": "auto-wildcard"}
            a_legacy = {"id": "auto-legacy"}
            with old_store.db.tx() as conn:
                conn.executemany(
                    "INSERT INTO automations "
                    "(id, name, agent, machine, prompt, next_run_at, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        (a_wildcard["id"], "wildcard", "coder", "", "check", ts_v14, ts_v14, ts_v14),
                        (a_legacy["id"], "legacy-target", "coder", "local", "check", ts_v14, ts_v14, ts_v14),
                    ],
                )
            ar_legacy = old_store.record_automation_run(
                automation_id=a_legacy["id"],
                status="succeeded",
                terminal="local/t12",
            )
            w_legacy, _ = old_store.create_webhook(
                slug="legacy-hook",
                name="Legacy Hook",
                agent="coder",
                machine="box",
            )
            ev_legacy = old_store.create_webhook_event(
                webhook_id=w_legacy["id"],
                webhook_slug="legacy-hook",
                webhook_name="Legacy Hook",
                status="held",
            )
            old_store.update_webhook_event(ev_legacy["id"], {"terminal": "box/t9"})
        finally:
            old_store.close()

    # Reopen with latest v8 migration and strict hub.
    runner = IdentityHcRunner(
        server_status={"core": {"id": "H", "name": "hub"}},
        machine_ls={"machines": [{"id": "A", "name": "client-a", "state": "connected"}]},
        ls_payload={
            "machines": [{"name": "client-a", "state": "connected"}],
            "terminals": [
                {"address": "t1", "state": "live", "status": "idle"},
                {"address": "client-a/t12", "state": "live", "status": "idle"},
            ],
        },
        get_map={
            "client-a/t12": {"address": "client-a/t12", "labels": {"team.run": r_legacy["id"]}},
            "t1": {"address": "t1", "labels": {"team.run": r_canon["id"]}},
        },
    )
    app = create_app(
        db_path=db_path,
        hub_token=HUB_TOKEN,
        hc_runner=_hub_hc_wrapper(runner),
        hc_sender=lambda *_: True,
        discover_identity=True,
        start_scheduler=False,
    )
    with _asgi_client(app) as client:
        store: HubStore = app.state.store

        # Canonical & sentinel rows preserved untouched.
        got_canon_run = client.get(f"/runs/{r_canon['id']}", headers=_auth()).json()
        assert got_canon_run["identity_state"] == "canonical"
        assert got_canon_run["machine"] == "core:H"
        assert got_canon_run["terminal"] == "core:H/t1"

        got_wildcard = store.get_automation(a_wildcard["id"])
        assert got_wildcard is not None and got_wildcard["identity_state"] == "canonical"

        # Legacy rows quarantined: originals in audit, unsafe values cleared, body/status preserved, never bulk replaced.
        got_legacy_run = client.get(f"/runs/{r_legacy['id']}", headers=_auth()).json()
        assert got_legacy_run["identity_state"] == "unresolved"
        assert got_legacy_run["machine"] == ""
        assert got_legacy_run["terminal"] == ""
        assert got_legacy_run["lead_addr"] == ""
        assert got_legacy_run["status"] == "running"
        assert got_legacy_run["bead_id"] == "bd-legacy"
        assert len(got_legacy_run["identity_repairs"]) == 3

        got_conflict_run = client.get(f"/runs/{r_conflict['id']}", headers=_auth()).json()
        assert got_conflict_run["identity_state"] == "unresolved"
        assert got_conflict_run["machine"] == "core:A"
        assert got_conflict_run["terminal"] == ""

        got_legacy_msg = store.get_message(m_legacy["id"])
        assert got_legacy_msg is not None
        assert got_legacy_msg["identity_state"] == "unresolved"
        assert got_legacy_msg["body"] == "legacy msg"
        assert got_legacy_msg["status"] == "queued"
        assert got_legacy_msg["from_addr"] == ""
        assert got_legacy_msg["to_addr"] == ""

        got_auto_legacy = store.get_automation(a_legacy["id"])
        assert got_auto_legacy is not None and got_auto_legacy["identity_state"] == "unresolved"
        assert got_auto_legacy["machine"] == ""

        # queue_targets excludes unresolved queued messages, holding only core:H/t1.
        qt = store._conn.execute("SELECT to_addr, queued_count FROM queue_targets").fetchall()
        assert [(r["to_addr"], r["queued_count"]) for r in qt] == [("core:H/t1", 1)]

        # Unresolved rows excluded from reconcile, answer, cleanup, dispatch, and delivery.
        snap_missing_all = {
            "identity_version": 1,
            "observer_machine": "core:H",
            "local_machine": "core:H",
            "captured_at": datetime.now(UTC).isoformat(),
            "complete_machines": ["core:H", "core:A"],
            "terminals": [],
        }
        rec = reconcile_once(
            store,
            snap_missing_all,
            hub_machine="core:H",
            strict_identity=True,
            now_ts=datetime.now(UTC) + timedelta(seconds=30),
        )
        exited_ids = {r["id"] for r in rec["exited_unreported"]}
        assert r_canon["id"] in exited_ids
        assert r_legacy["id"] not in exited_ids
        assert r_conflict["id"] not in exited_ids
        assert store.get_message(m_ambig["id"])["identity_state"] == "unresolved"

        assert (
            client.post(
                f"/questions/{q_legacy['id']}/answer",
                json={"answer": "main"},
                headers=_auth(),
            ).status_code
            == 409
        )

        assert (
            client.patch(
                f"/runs/{r_legacy['id']}",
                json={"worktree_kept": False},
                headers=_auth(),
            ).status_code
            == 409
        )

        assert [a["id"] for a in store.list_due_automations(datetime.now(UTC).isoformat())] == [a_wildcard["id"]]
        assert client.post(f"/automations/{a_legacy['id']}/run", headers=_auth()).status_code == 409
        assert client.post(f"/webhook-events/{ev_legacy['id']}/approve", headers=_auth()).status_code == 409
        assert (
            client.post(f"/messages/{m_legacy['id']}/deliver", json=snap_missing_all, headers=_auth()).status_code
            == 409
        )

        # Auto-prove proposes repair for r_legacy (machine+terminal) and q_legacy.terminal,
        # but NEVER auto-repairs lead_addr, message endpoints (even with run_id), or automations/webhooks.
        rev_before_preview = store.revision
        auto_prev = client.post(
            "/identity/repairs/preview",
            json={"auto_prove": True},
            headers=_auth(),
        )
        assert auto_prev.status_code == 200
        auto_data = auto_prev.json()
        assert auto_data["dry_run"] is True
        assert store.revision == rev_before_preview
        proposed_keys = {(c["entity_type"], c["row_id"], c["field"]) for c in auto_data["changes"]}
        assert proposed_keys == {
            ("runs", r_legacy["id"], "machine"),
            ("runs", r_legacy["id"], "terminal"),
            ("questions", q_legacy["id"], "terminal"),
        }

        # Apply auto_prove + explicit mapping for r_legacy.lead_addr & m_legacy.
        explicit_mappings = [
            {
                "entity_type": "runs",
                "row_id": r_legacy["id"],
                "field": "lead_addr",
                "expected_old_value": "t0",
                "replacement": "core:H/t0",
                "evidence": "operator confirmed lead",
            },
            {
                "entity_type": "messages",
                "row_id": m_legacy["id"],
                "field": "from_addr",
                "expected_old_value": "t0",
                "replacement": "core:H/t0",
                "evidence": "operator confirmed sender",
            },
            {
                "entity_type": "messages",
                "row_id": m_legacy["id"],
                "field": "to_addr",
                "expected_old_value": "t12",
                "replacement": "core:A/t12",
                "evidence": "operator confirmed recipient",
            },
        ]

        # Drift / wrong expected_old_value fails with 409 and rolls back entire batch.
        bad_drift = client.post(
            "/identity/repairs/apply",
            json={
                "mappings": [
                    explicit_mappings[0],
                    {**explicit_mappings[1], "expected_old_value": "wrong-old"},
                ]
            },
            headers=_auth(),
        )
        assert bad_drift.status_code == 409
        assert store.get_run(r_legacy["id"])["lead_addr"] == ""
        assert store.revision == rev_before_preview

        # Apply valid batch and verify idempotent repeat.
        apply_res = client.post(
            "/identity/repairs/apply",
            json={"mappings": explicit_mappings, "auto_prove": True},
            headers=_auth(),
        )
        assert apply_res.status_code == 200
        assert apply_res.json()["applied"] == 6
        assert store.get_run(r_legacy["id"])["identity_state"] == "canonical"
        assert store.get_run(r_legacy["id"])["machine"] == "core:A"
        assert store.get_run(r_legacy["id"])["terminal"] == "core:A/t12"
        assert store.get_run(r_legacy["id"])["lead_addr"] == "core:H/t0"
        assert store.get_message(m_legacy["id"])["identity_state"] == "canonical"

        # Exact repeat apply (with explicit mappings) is an idempotent no-op.
        repeat_payload = [
            *explicit_mappings,
            {
                "entity_type": "runs",
                "row_id": r_legacy["id"],
                "field": "machine",
                "expected_old_value": "local",
                "replacement": "core:A",
                "evidence": "repeat",
            },
        ]
        rep = client.post(
            "/identity/repairs/apply",
            json={"mappings": repeat_payload},
            headers=_auth(),
        )
        assert rep.status_code == 200
        assert rep.json()["applied"] == 0
        assert rep.json()["already_applied"] == len(repeat_payload)

        # queue_targets reflects repaired core:A/t12 and remains accurate on rewrite + dequeue + delete.
        qt_after = {
            r["to_addr"]: r["queued_count"]
            for r in store._conn.execute("SELECT to_addr, queued_count FROM queue_targets").fetchall()
        }
        assert qt_after == {"core:H/t1": 1, "core:A/t12": 1}

        # Rewriting to_addr on queued canonical message updates queue_targets via triggers.
        rewrite_res = client.post(
            "/identity/repairs/apply",
            json={
                "mappings": [
                    {
                        "entity_type": "messages",
                        "row_id": m_canon["id"],
                        "field": "to_addr",
                        "expected_old_value": "core:H/t1",
                        "replacement": "core:A/t12",
                        "evidence": "retarget test",
                    }
                ]
            },
            headers=_auth(),
        )
        assert rewrite_res.status_code == 200
        qt_rewritten = {
            r["to_addr"]: r["queued_count"]
            for r in store._conn.execute("SELECT to_addr, queued_count FROM queue_targets").fetchall()
        }
        assert qt_rewritten == {"core:A/t12": 2}

        # Deliver 1 FIFO message on core:A/t12, then delete the other -> queue_targets drains to 0.
        snap_a = {
            "identity_version": 1,
            "observer_machine": "core:H",
            "local_machine": "core:H",
            "captured_at": datetime.now(UTC).isoformat(),
            "complete_machines": ["core:H", "core:A"],
            "machines": [{"id": "core:A", "name": "client-a", "state": "connected"}],
            "terminals": [{"address": "core:A/t12", "machine": "core:A", "state": "live", "status": "idle"}],
        }
        deliv = deliver_queued_messages_once(
            store,
            snap_a,
            hc_sender=lambda *_: True,
            hub_machine="core:H",
            identity_ctx=app.state.ctx.identity_context,
            strict_identity=True,
        )
        assert [m["id"] for m in deliv["delivered"]] == [m_canon["id"]]
        qt_one = {
            r["to_addr"]: r["queued_count"]
            for r in store._conn.execute("SELECT to_addr, queued_count FROM queue_targets").fetchall()
        }
        assert qt_one == {"core:A/t12": 1}
        assert store.delete_message(m_legacy["id"]) is True
        assert store._conn.execute("SELECT COUNT(*) FROM queue_targets").fetchone()[0] == 0

        # Also check that conflicting auto-prove observations leave runs unresolved.
        assert store.get_run(r_conflict["id"])["identity_state"] == "unresolved"
        assert store.get_automation(a_legacy["id"])["identity_state"] == "unresolved"
        assert store.get_webhook(w_legacy["id"])["identity_state"] == "unresolved"
        assert (
            store._conn.execute(
                "SELECT identity_state FROM automation_runs WHERE id = ?", (ar_legacy["id"],)
            ).fetchone()[0]
            == "unresolved"
        )
        assert (
            store._conn.execute(
                "SELECT identity_state FROM webhook_events WHERE id = ?", (ev_legacy["id"],)
            ).fetchone()[0]
            == "unresolved"
        )

    # Verify reopening migrated DB is idempotent and does not duplicate audit rows.
    reopened = HubStore(db_path, strict_identity=True)
    try:
        assert reopened.list_identity_repairs(status="all")["summary"]["repaired"] >= 6
    finally:
        reopened.close()


def test_repair_rollback_on_mid_transaction_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "rollback.db"
    with monkeypatch.context() as legacy:
        legacy.setattr(migrations, "MIGRATIONS", [(v, fn) for v, fn in migrations.MIGRATIONS if v <= 14])
        s = HubStore(db_path)
        try:
            _, run = s.create_run_intent(bead_id="bd-rb", agent="coder", machine="local")
        finally:
            s.close()

    store = HubStore(db_path, strict_identity=True)
    try:
        rev_before = store.revision
        orig_rebuild = identity_repairs.rebuild_queue_targets

        def _boom(conn: sqlite3.Connection) -> None:
            raise RuntimeError("simulated disk error")

        monkeypatch.setattr(identity_repairs, "rebuild_queue_targets", _boom)
        with pytest.raises(RuntimeError, match="simulated disk error"):
            store.apply_identity_repairs(
                [
                    {
                        "entity_type": "runs",
                        "row_id": run["id"],
                        "field": "machine",
                        "expected_old_value": "local",
                        "replacement": "core:H",
                        "evidence": "test",
                    }
                ]
            )
        monkeypatch.setattr(identity_repairs, "rebuild_queue_targets", orig_rebuild)
        assert store.revision == rev_before
        got = store.get_run(run["id"])
        assert got is not None
        assert got["identity_state"] == "unresolved"
        assert got["machine"] == ""
    finally:
        store.close()


def test_auto_prove_rejects_ambiguous_conflicting_observations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "conflict_auto.db"
    with monkeypatch.context() as legacy:
        legacy.setattr(migrations, "MIGRATIONS", [(v, fn) for v, fn in migrations.MIGRATIONS if v <= 14])
        s = HubStore(db_path)
        try:
            _, run = s.create_run_intent(bead_id="bd-c", agent="coder", machine="local", terminal="local/t12")
        finally:
            s.close()

    runner = IdentityHcRunner(
        server_status={"core": {"id": "H", "name": "hub"}},
        machine_ls={"machines": [{"id": "A", "name": "box-a", "state": "connected"}]},
        ls_payload={
            "machines": [{"name": "box-a", "state": "connected"}],
            "terminals": [
                {"address": "t12", "state": "live"},
                {"address": "box-a/t12", "state": "live"},
            ],
        },
        get_map={
            "t12": {"address": "t12", "labels": {"team.run": run["id"]}},
            "box-a/t12": {"address": "box-a/t12", "labels": {"team.run": run["id"]}},
        },
    )
    id_ctx = discover_identity_context(hc_runner=runner)
    store = HubStore(db_path, strict_identity=True)
    try:
        prev = store.preview_identity_repairs(
            [],
            auto_prove=True,
            identity_ctx=id_ctx,
            hc_runner=_hub_hc_wrapper(runner),
        )
        assert prev["changes"] == []
        assert store.get_run(run["id"])["identity_state"] == "unresolved"
    finally:
        store.close()


def test_identity_repair_auto_prove_explicit_lead_complete_and_two_client_reconcile(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Acceptance (a)-(d):
    (a) `team config identity-repair --auto-prove` repairs a live run's machine+terminal from hc get team.run proof on its own core;
    (b) `lead_addr` stays unresolved until repaired via explicit mapping file;
    (c) after repair, `team complete` from that worker updates the run and notifies its lead;
    (d) two Desktop clients reconcile the same hub: client A's run stays running when client B reconciles.
    """
    from tests._spawn_fixtures import FakeBeadsClient

    db_path = tmp_path / "repair_e2e.db"
    # Seed a pre-v15 DB with a live lead on core:H and a legacy local/t12 worker run with bare lead_addr="t0".
    with monkeypatch.context() as legacy:
        legacy.setattr(migrations, "MIGRATIONS", [(v, fn) for v, fn in migrations.MIGRATIONS if v <= 14])
        old_store = HubStore(db_path)
        try:
            _, lead_run = old_store.create_run_intent(
                bead_id="",
                agent="planner",
                machine="core:H",
                terminal="core:H/t0",
                is_temp=False,
            )
            old_store.update_run(lead_run["id"], {"status": "running"})

            _, worker_run = old_store.create_run_intent(
                bead_id="bd-repair-1",
                agent="coder",
                machine="local",
                terminal="local/t12",
                lead_addr="t0",
                is_temp=True,
            )
            old_store.update_run(worker_run["id"], {"status": "running"})
        finally:
            old_store.close()

    hub_runner = IdentityHcRunner(
        server_status={"core": {"id": "H", "name": "hub-host"}},
        machine_ls={
            "machines": [
                {"id": "A", "name": "mac-a", "state": "connected"},
                {"id": "B", "name": "desktop-b", "state": "connected"},
            ]
        },
        ls_payload={
            "machines": [
                {"name": "mac-a", "state": "connected"},
                {"name": "desktop-b", "state": "connected"},
            ],
            "terminals": [
                {"address": "t0", "state": "live", "status": "idle"},
                {"address": "t12", "state": "live", "status": "working"},
                {"address": "mac-a/t34", "state": "live", "status": "working"},
            ],
        },
        get_map={
            "t0": {"address": "t0", "labels": {"team.run": lead_run["id"]}},
            "t12": {"address": "t12", "labels": {"team.run": worker_run["id"]}},
        },
    )
    sent_to_hc: list[tuple[str, str]] = []
    app = create_app(
        db_path=db_path,
        hub_token=HUB_TOKEN,
        hc_runner=_hub_hc_wrapper(hub_runner),
        hc_sender=lambda addr, body: sent_to_hc.append((addr, body)) or (True, {"ok": True}),
        discover_identity=True,
        start_scheduler=False,
    )
    cfg = TeamConfig(db_path=str(db_path))
    bd = FakeBeadsClient({"bd-repair-1": {"title": "Repaired worker bead"}})
    transport = SyncASGITransport(app)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            # (a) --auto-prove --apply repairs machine + terminal on its own core, leaves lead_addr unresolved.
            rc_auto = cli.main(
                ["config", "identity-repair", "--auto-prove", "--apply", "--json"],
                cfg=cfg,
                hub_client=hub,
            )
            assert rc_auto == 0
            auto_out = json.loads(capsys.readouterr().out)
            assert auto_out["applied"] == 2
            after_auto = hub.get_run(worker_run["id"])
            assert after_auto["machine"] == "core:H"
            assert after_auto["terminal"] == "core:H/t12"
            assert after_auto["lead_addr"] == ""
            assert after_auto["identity_state"] == "unresolved"

            # (b) lead_addr is repaired only via explicit mapping file.
            lead_map = tmp_path / "lead_repair.json"
            lead_map.write_text(
                json.dumps(
                    [
                        {
                            "entity_type": "runs",
                            "row_id": worker_run["id"],
                            "field": "lead_addr",
                            "expected_old_value": "t0",
                            "replacement": "core:H/t0",
                            "evidence": "operator confirmed origin lead",
                        }
                    ]
                ),
                encoding="utf-8",
            )
            rc_lead = cli.main(
                ["config", "identity-repair", "--file", str(lead_map), "--apply", "--json"],
                cfg=cfg,
                hub_client=hub,
            )
            assert rc_lead == 0
            lead_out = json.loads(capsys.readouterr().out)
            assert lead_out["applied"] == 1
            repaired = hub.get_run(worker_run["id"])
            assert repaired["identity_state"] == "canonical"
            assert repaired["lead_addr"] == "core:H/t0"

            # (c) After repair, `team complete` from that worker updates the run and notifies its lead.
            def worker_hc_with_send(
                argv: list[str],
                *,
                input_text: str | None = None,
                cwd: str | None = None,
            ) -> subprocess.CompletedProcess[str]:
                args = argv[1:] if argv and argv[0] == "hc" else list(argv)
                if args[:1] == ["send"]:
                    sent_to_hc.append((args[-2], args[-1]))
                    return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")
                return hub_runner(argv, input_text=input_text, cwd=cwd)

            monkeypatch.setenv("HC_TERMINAL_ID", "t12")
            monkeypatch.setenv("TEAM_RUN_ID", worker_run["id"])
            monkeypatch.setenv("TEAM_AGENT_NAME", "coder")
            rc_comp = cli.main(
                ["complete", "bd-repair-1", "--outcome", "review", "--note", "Repaired complete", "--json"],
                cfg=cfg,
                hub_client=hub,
                bd_client=bd,  # type: ignore[arg-type]
                hc_runner=worker_hc_with_send,
            )
            assert rc_comp == 0
            comp_out = json.loads(capsys.readouterr().out)
            assert comp_out["run"]["status"] == "completed"
            assert comp_out["run"]["outcome"] == "review"
            assert "stage:review" in bd.issues["bd-repair-1"]["labels"]
            msgs = hub.list_messages(bead_id="bd-repair-1")
            assert len(msgs) == 1
            assert msgs[0]["from_addr"] == "core:H/t12"
            assert msgs[0]["to_addr"] == "core:H/t0"
            assert msgs[0]["status"] == "delivered"
            assert sent_to_hc[-1][0] == "t0"

            # (d) Two Desktop clients reconcile the same hub: client A's run stays running when client B reconciles.
            client_a_runner = IdentityHcRunner(
                server_status={"core": {"id": "A", "name": "mac-a"}},
                machine_ls={"machines": []},
                ls_payload={
                    "machines": [],
                    "terminals": [{"address": "t34", "state": "live", "status": "working"}],
                },
            )
            client_b_runner = IdentityHcRunner(
                server_status={"core": {"id": "B", "name": "desktop-b"}},
                machine_ls={"machines": []},
                ls_payload={
                    "machines": [],
                    "terminals": [{"address": "t99", "state": "live", "status": "idle"}],
                },
            )
            run_a = hub.create_run_intent(
                "bd-live-a",
                "coder",
                "core:A",
                terminal="core:A/t34",
                lead_addr="core:H/t0",
            )
            hub.update_run(run_a["id"], status="running")

            # Backdate started_at past 15s grace so Client B would falsely flag it if machine scoping leaked.
            past_iso = (datetime.now(UTC) - timedelta(seconds=60)).isoformat()
            app.state.store._conn.execute(
                "UPDATE runs SET started_at = ? WHERE id = ?",
                (past_iso, run_a["id"]),
            )
            app.state.store._conn.commit()

            rec_a = cli.reconcile_runs(hub_client=hub, hc_runner=client_a_runner, cfg=cfg)
            assert rec_a["exited_unreported"] == []
            assert hub.get_run(run_a["id"])["status"] == "running"

            rec_b = cli.reconcile_runs(hub_client=hub, hc_runner=client_b_runner, cfg=cfg)
            assert rec_b["exited_unreported"] == []
            assert hub.get_run(run_a["id"])["status"] == "running"
    finally:
        app.state.store.close()
