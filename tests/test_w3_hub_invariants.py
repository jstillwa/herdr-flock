"""Unit and contract tests for PR-W3-HUB (INV-HUB-12, INV-HUB-13)."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from starlette.requests import Request

from herdr_team.hub import _reconciler_watchdog_helpers as wh
from herdr_team.hub._reconciler_exit_and_lead import (
    LeadRunStatusFlags,
    _lead_run_status_flags,
)
from herdr_team.hub._reconciler_starting import (
    enrich_lead_run_labels,
    enrich_starting_run_labels,
)
from herdr_team.hub._reconciler_watchdog import _evaluate_working_watchdog
from herdr_team.hub._reconciler_watchdog_helpers import (
    ReconcileTick,
    _dispatch_hc_interrupt,
    _prepare_human_watchdog_notice,
    _prepare_lead_watchdog_notice,
    _qualify_watchdog_sender,
)
from herdr_team.hub.delivery import deliver_persistent_dispatch
from herdr_team.hub.http import json_response_maybe_gzip
from herdr_team.hub.store_core import HubStore
from herdr_team.hub_server import create_app
from herdr_team.terminals import TerminalIndex
from tests._hub_fixtures import HUB_TOKEN, _asgi_client, _auth_headers


def _make_tick(
    store: HubStore,
    *,
    now_dt: datetime,
    terminals: list[dict[str, Any]] | None = None,
    hc_reader: Any = None,
    hc_interrupter: Any = None,
    hc_runner: Any = None,
    stall_watchdog_sec: int = 30,
    stall_auto_interrupt: bool = False,
) -> ReconcileTick:
    snap = {"local_machine": "dev-host", "terminals": list(terminals or [])}
    idx = TerminalIndex.from_snapshot(snap, hub_machine="dev-host")
    return ReconcileTick(
        store=store,
        index=idx,
        hub_machine="dev-host",
        local_machine="dev-host",
        visible_machines={"dev-host"},
        complete_machines={"dev-host"},
        reconcilable_machines={"dev-host"},
        all_active_runs=store.list_active_runs(),
        now_dt=now_dt,
        now_iso=now_dt.isoformat().replace("+00:00", "Z"),
        idle_watchdog_sec=300,
        working_watchdog_sec=3600,
        loop_watchdog_count=0,
        stall_watchdog_sec=stall_watchdog_sec,
        stall_auto_interrupt=stall_auto_interrupt,
        bead_lease_sec=600,
        breaker_interrupt_sec=300,
        breaker_release_sec=600,
        starting_timeout_sec=120.0,
        running_grace_sec=30.0,
        crash_rearm_cooldown_sec=30.0,
        hc_reader=hc_reader,
        hc_interrupter=hc_interrupter,
        hc_runner=hc_runner,
    )


def _make_request(accept_encoding: str = "gzip") -> Request:
    headers = [(b"accept-encoding", accept_encoding.encode("latin-1"))] if accept_encoding else []
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/snapshot",
        "headers": headers,
        "query_string": b"",
    }
    return Request(scope)


# ---------------------------------------------------------------------------
# INV-HUB-12 (F-056): shared _enrich_labels_by_queries merge policies
# ---------------------------------------------------------------------------


def test_enrich_label_helpers_merge_policies_and_detail_fallback(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "enrich.db")
    try:
        _, run = store.create_run_intent(bead_id="bd-1", agent="worker", machine="local", terminal="t1", is_temp=True)
        run_id = run["id"]

        snap_starting = {
            "terminals": [
                {"address": "t1", "state": "live", "labels": {"other": "keep"}},
                {"address": "t2", "state": "live"},
            ]
        }

        def _fake_starting_hc(args: list[str]) -> dict[str, Any]:
            if args[:4] == ["ls", "--all", "--label", f"team.run={run_id}"]:
                return {
                    "terminals": [
                        {"address": "t1", "state": "live", "labels": {"team.run": run_id}},
                        {"address": "t2", "state": "live"},
                    ]
                }
            if args[:2] == ["get", "t2"]:
                return {"address": "t2", "labels": {"team.run": run_id, "team.role": "worker"}}
            return {"terminals": []}

        enriched_start = enrich_starting_run_labels(store, snap_starting, _fake_starting_hc)
        # merge_existing=False keeps existing labels dict on t1 untouched, fills missing labels on t2 via detail lookup.
        assert enriched_start["terminals"][0]["labels"] == {"other": "keep"}
        assert enriched_start["terminals"][1]["labels"] == {"team.run": run_id, "team.role": "worker"}

        snap_lead = {
            "terminals": [
                {"address": "t1", "state": "live", "labels": {"other": "keep"}},
                {"address": "t2", "state": "live"},
            ]
        }

        def _fake_lead_hc(args: list[str]) -> dict[str, Any]:
            if args[:4] == ["ls", "--all", "--label", "team.lead=1"]:
                return {"terminals": [{"address": "t1", "state": "live", "labels": {"team.lead": "1"}}]}
            if args[:4] == ["ls", "--all", "--label", "team.role=Lead"]:
                return {"terminals": [{"address": "t2", "state": "live"}]}
            if args[:2] == ["get", "t2"]:
                return {"address": "t2", "labels": {"team.role": "Lead"}}
            return {"terminals": []}

        enriched_lead = enrich_lead_run_labels(store, snap_lead, _fake_lead_hc)
        # merge_existing=True merges team.lead into t1's existing dict and fills t2 via detail lookup.
        assert enriched_lead["terminals"][0]["labels"] == {"other": "keep", "team.lead": "1"}
        assert enriched_lead["terminals"][1]["labels"] == {"team.role": "Lead"}
    finally:
        store.close()


# ---------------------------------------------------------------------------
# INV-HUB-12 (F-109): LeadRunStatusFlags named tuple & unpacking
# ---------------------------------------------------------------------------


def test_lead_run_status_flags_named_and_tuple_unpacking(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "lead_flags.db")
    try:
        empty = _lead_run_status_flags(store, "local/t9", local_machine="local", index=None)
        assert isinstance(empty, LeadRunStatusFlags)
        assert empty == LeadRunStatusFlags(has_active=False, has_terminal=False)
        has_active, has_terminal = empty
        assert (has_active, has_terminal) == (False, False)

        _, run = store.create_run_intent(bead_id="bd-2", agent="lead", machine="local", terminal="t9", is_temp=False)
        active = _lead_run_status_flags(store, "local/t9", local_machine="local", index=None)
        assert active.has_active is True
        assert active.has_terminal is False

        store.update_run(run["id"], {"status": "completed"})
        term_only = _lead_run_status_flags(store, "local/t9", local_machine="local", index=None)
        assert term_only.has_active is False
        assert term_only.has_terminal is True
    finally:
        store.close()


# ---------------------------------------------------------------------------
# INV-HUB-12 (F-113): _dispatch_hc_interrupt routes & stall watchdog wiring
# ---------------------------------------------------------------------------


def test_dispatch_hc_interrupt_routes_and_failure_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = HubStore(tmp_path / "int_routes.db")
    try:
        now_dt = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
        calls: list[tuple[str, str]] = []

        # 1) hc_interrupter route
        tick1 = _make_tick(store, now_dt=now_dt, hc_interrupter=lambda addr: calls.append(("cb", addr)))
        assert _dispatch_hc_interrupt(tick1, "t1", error_prefix="stall_interrupt", run_id="r1") is True
        assert calls == [("cb", "t1")]

        # 2) hc_runner route
        runner_calls: list[str] = []
        monkeypatch.setattr(
            wh, "hc_interrupt", lambda addr, runner=None: runner_calls.append(f"{addr}:{runner is not None}")
        )
        tick2 = _make_tick(store, now_dt=now_dt, hc_runner=lambda args: {})
        assert _dispatch_hc_interrupt(tick2, "t2", error_prefix="stall_interrupt", run_id="r2") is True
        assert runner_calls == ["t2:True"]

        # 3) default hc_interrupt route
        runner_calls.clear()
        tick3 = _make_tick(store, now_dt=now_dt)
        assert _dispatch_hc_interrupt(tick3, "t3", error_prefix="stall_interrupt", run_id="r3") is True
        assert runner_calls == ["t3:False"]

        # 4) failure returns False and appends prefixed error
        def _boom(_addr: str) -> None:
            raise RuntimeError("interrupt failed")

        tick4 = _make_tick(store, now_dt=now_dt, hc_interrupter=_boom)
        assert _dispatch_hc_interrupt(tick4, "t4", error_prefix="stall_interrupt", run_id="r4") is False
        assert tick4.errors == ["stall_interrupt:r4:t4: interrupt failed"]

        # 5) empty target returns False without recording error
        assert _dispatch_hc_interrupt(tick4, "   ", error_prefix="stall_interrupt", run_id="r5") is False
        assert len(tick4.errors) == 1
    finally:
        store.close()


def test_working_watchdog_stall_interrupt_uses_dispatch_bool(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "stall_int.db")
    try:
        t0 = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
        t1 = datetime(2026, 6, 1, 12, 1, 0, tzinfo=UTC)
        _, run = store.create_run_intent(
            bead_id="bd-s",
            agent="worker",
            machine="dev-host",
            terminal="dev-host/t1",
            is_temp=True,
        )
        run = store.adopt_starting_run(run["id"], terminal="dev-host/t1", updated_at=t0.isoformat()) or run
        store.update_run_activity(
            run["id"],
            last_turn=3,
            last_osc_status="working",
            idle_since=None,
            turn_progressed_at=t0.isoformat(),
        )
        run = store.get_run(run["id"]) or run
        error_screen = "\n".join(
            [
                "HTTP 503 service unavailable",
                "HTTP 503 service unavailable",
                "HTTP 503 service unavailable",
            ]
        )

        # Failed interrupt leaves stall_auto_interrupted False and logs stall_interrupt error.
        def _fail_interrupt(_addr: str) -> None:
            raise RuntimeError("boom")

        tick_fail = _make_tick(
            store,
            now_dt=t1,
            hc_reader=lambda _addr: error_screen,
            hc_interrupter=_fail_interrupt,
            stall_watchdog_sec=30,
            stall_auto_interrupt=True,
        )
        _evaluate_working_watchdog(tick_fail, run, term_turn=3, report_msg="", term_display="dev-host/t1")
        after_fail = store.get_run(run["id"]) or {}
        assert bool(after_fail.get("stall_auto_interrupted")) is False
        assert any(e.startswith(f"stall_interrupt:{run['id']}:") and "boom" in e for e in tick_fail.errors)

        # Succeeding interrupt marks stall_auto_interrupted True.
        interrupted: list[str] = []
        tick_ok = _make_tick(
            store,
            now_dt=t1,
            hc_reader=lambda _addr: error_screen,
            hc_interrupter=lambda addr: interrupted.append(addr),
            stall_watchdog_sec=30,
            stall_auto_interrupt=True,
        )
        _evaluate_working_watchdog(tick_ok, after_fail, term_turn=3, report_msg="", term_display="dev-host/t1")
        after_ok = store.get_run(run["id"]) or {}
        assert interrupted == ["t1"]
        assert bool(after_ok.get("stall_auto_interrupted")) is True
    finally:
        store.close()


# ---------------------------------------------------------------------------
# INV-HUB-12 (F-114): shared watchdog sender qualification & notice payload
# ---------------------------------------------------------------------------


def test_watchdog_lead_and_human_notices_share_framing(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "notices.db")
    try:
        _, lead = store.create_run_intent(
            bead_id="",
            agent="lead-agent",
            machine="local",
            terminal="t1",
            is_temp=False,
        )
        _, worker = store.create_run_intent(
            bead_id="bd-9",
            agent="coder",
            machine="local",
            terminal="t2",
            lead_addr="local/t1",
            project="alpha",
            is_temp=True,
        )
        lead_notice = _prepare_lead_watchdog_notice(store, worker, "Test alert", active_runs=[lead, worker])
        human_notice = _prepare_human_watchdog_notice(worker, "Test alert")
        assert lead_notice is not None
        shared_keys = ("from_addr", "from_agent", "project", "bead_id", "run_id", "kind", "mode", "body")
        for key in shared_keys:
            assert lead_notice[key] == human_notice[key], f"Mismatch on {key}"
        assert lead_notice["body"] == "[kind=report: terminal, do not reply with ack] Test alert"
        assert lead_notice["status"] == "queued"
        assert human_notice["status"] == "delivered"
        assert human_notice["to_addr"] == "human"
        assert human_notice["to_agent"] == "human"

        assert _qualify_watchdog_sender({"machine": "local", "terminal": ""}) == "watchdog"
        assert _qualify_watchdog_sender({"machine": "bad machine!", "terminal": "bad/term/extra"}) == "watchdog"
    finally:
        store.close()


# ---------------------------------------------------------------------------
# INV-HUB-13 (F-116): deliver_persistent_dispatch queued/delivered parity
# ---------------------------------------------------------------------------


def test_deliver_persistent_dispatch_queued_and_delivered_columns(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "dispatch.db")
    try:
        now_dt = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
        snap = {"local_machine": "dev-host", "terminals": [{"address": "t1", "state": "live"}]}
        idx = TerminalIndex.from_snapshot(snap, hub_machine="dev-host")
        _, run = store.create_run_intent(
            bead_id="bd-d",
            agent="coder",
            machine="dev-host",
            terminal="t1",
            is_temp=False,
        )

        # Queued path (target working).
        res_q = deliver_persistent_dispatch(
            store,
            idx,
            run_id=run["id"],
            agent="coder",
            prompt="hello queued",
            canonical_to="dev-host/t1",
            send_addr="t1",
            target_machine="dev-host",
            term_status="working",
            msg_project="alpha",
            source_label="automation",
            hc_sender=lambda _a, _b: None,
            hub_machine="dev-host",
            now_ts=now_dt,
        )
        assert res_q == {
            "run_id": run["id"],
            "terminal": "dev-host/t1",
            "summary": "Queued prompt for coder (dev-host/t1)",
        }

        # Delivered path (clear pending queue first so claim succeeds).
        q_msgs = store.list_messages()
        assert len(q_msgs) == 1
        store.delete_message(q_msgs[0]["id"])

        sent: list[tuple[str, str]] = []

        def _fake_sender(a: str, b: str) -> dict[str, Any]:
            sent.append((a, b))
            return {"ok": True}

        res_d = deliver_persistent_dispatch(
            store,
            idx,
            run_id=run["id"],
            agent="coder",
            prompt="hello delivered",
            canonical_to="dev-host/t1",
            send_addr="t1",
            target_machine="dev-host",
            term_status="idle",
            msg_project="alpha",
            source_label="automation",
            hc_sender=_fake_sender,
            hub_machine="dev-host",
            now_ts=now_dt,
        )
        assert res_d == {
            "run_id": run["id"],
            "terminal": "dev-host/t1",
            "summary": "Delivered prompt to coder (dev-host/t1)",
        }
        assert sent == [("t1", "hello delivered")]

        d_msgs = store.list_messages()
        assert len(d_msgs) == 1
        for col in ("from_addr", "to_addr", "from_agent", "to_agent", "run_id", "kind", "mode", "project"):
            assert q_msgs[0][col] == d_msgs[0][col], f"Column mismatch on {col}"
    finally:
        store.close()


# ---------------------------------------------------------------------------
# INV-HUB-13 (F-117): json_response_maybe_gzip requires lock with gz_cache
# ---------------------------------------------------------------------------


def test_json_response_maybe_gzip_requires_lock_with_cache() -> None:
    payload = {"items": ["x" * 2048]}
    req = _make_request("gzip")
    with pytest.raises(ValueError, match="gz_cache_lock is required"):
        json_response_maybe_gzip(
            req,
            payload,
            headers={"ETag": 'W/"rev-1"'},
            gz_cache={},
            gz_cache_lock=None,
            cache_key=(1, 0),
        )

    cache: dict[str, Any] = {}
    lock = threading.Lock()
    r1 = json_response_maybe_gzip(
        req,
        payload,
        headers={"ETag": 'W/"rev-1"'},
        gz_cache=cache,
        gz_cache_lock=lock,
        cache_key=(1, 0),
    )
    assert r1.headers.get("content-encoding") == "gzip"
    first_gz = cache["gz"]
    r2 = json_response_maybe_gzip(
        req,
        payload,
        headers={"ETag": 'W/"rev-1"'},
        gz_cache=cache,
        gz_cache_lock=lock,
        cache_key=(1, 0),
    )
    assert r2.body == first_gz
    assert cache["gz"] is first_gz


# ---------------------------------------------------------------------------
# INV-HUB-13 (F-119): resolve_request_snapshot across all 3 snapshot routes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/messages/deliver", "/messages/msg-1/deliver", "/reconcile"])
def test_snapshot_routes_share_strict_validation_and_hc_error_contract(tmp_path: Path, path: str) -> None:
    app_bad_hc = create_app(
        db_path=tmp_path / f"bad_hc_{path.replace('/', '_')}.db",
        hub_token=HUB_TOKEN,
        hc_runner=lambda _args: ["not-a-dict"],
        start_scheduler=False,
        discover_identity=False,
        strict_identity=True,
    )
    with _asgi_client(app_bad_hc) as client:
        # Missing identity_version in body -> 400
        resp_body = client.post(path, headers=_auth_headers(), json={"terminals": []})
        assert resp_body.status_code == 400
        # Non-dict hc_runner result on empty body -> 500 invalid_hc_snapshot
        resp_empty = client.post(path, headers=_auth_headers())
        assert resp_empty.status_code == 500
        assert resp_empty.json() == {"detail": "invalid_hc_snapshot"}


# ---------------------------------------------------------------------------
# INV-HUB-13 (F-121): save_file_then_upsert rollback for teams & runbooks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "endpoint", "dir_name", "upsert_attr", "payload"),
    [
        (
            "team",
            "/teams",
            "teams",
            "upsert_team",
            {"slug": "alpha-team", "name": "Alpha", "members": [{"agent": "coder", "count": 1}]},
        ),
        (
            "runbook",
            "/runbooks",
            "runbooks",
            "upsert_runbook",
            {
                "slug": "alpha-rb",
                "name": "Alpha RB",
                "team": "alpha-team",
                "beads": [{"id": "t1", "title": "Task 1"}],
            },
        ),
    ],
)
def test_save_file_then_upsert_rolls_back_new_and_existing_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    endpoint: str,
    dir_name: str,
    upsert_attr: str,
    payload: dict[str, Any],
) -> None:
    target_dir = tmp_path / dir_name
    target_dir.mkdir()
    kwargs: dict[str, Any] = {
        "db_path": tmp_path / f"{kind}.db",
        "hub_token": HUB_TOKEN,
        "start_scheduler": False,
        "discover_identity": False,
        f"{dir_name}_dir": target_dir,
    }
    app = create_app(**kwargs)
    dest = target_dir / f"{payload['slug']}.yaml"

    def _boom(_body: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("db write failed")

    with _asgi_client(app) as client:
        monkeypatch.setattr(app.state.store, upsert_attr, _boom)

        # Case 1: new file is unlinked on DB upsert failure.
        with pytest.raises(RuntimeError, match="db write failed"):
            client.post(endpoint, headers=_auth_headers(), json=payload)
        assert not dest.exists()

        # Case 2: pre-existing file bytes are restored on DB upsert failure.
        original = b"name: original-content\n"
        dest.write_bytes(original)
        with pytest.raises(RuntimeError, match="db write failed"):
            client.post(endpoint, headers=_auth_headers(), json=payload)
        assert dest.read_bytes() == original
