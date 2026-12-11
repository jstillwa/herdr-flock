"""Invariant tests for /exit run shutdown and dead-lead watchdog suppression."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from herdr_team.hub._reconciler_watchdog import _prepare_lead_watchdog_notice
from herdr_team.hub.reconciler import reconcile_once
from herdr_team.hub.store_core import HubStore
from herdr_team.identity import HUMAN_SENTINEL, IdentityContext
from herdr_team.terminals import TerminalIndex
from tests._hc_fixtures import realistic_snapshot
from tests._hub_fixtures import _StatefulBeadsClient

PROVIDER_ERROR_TAIL = (
    "Editing src/foo.py\n"
    "Error: 503 UNAVAILABLE: high demand\n"
    "Retrying in 2s (attempt 1/15)...\n"
    "Error: 503 UNAVAILABLE: high demand\n"
    "Retrying in 4s (attempt 2/15)...\n"
    "Retry failed after 15 attempts: Request timed out\n"
)

DEAD_LEAD_SPECS: tuple[tuple[str, str], ...] = (
    ("rep1_finished_zero", "finished_0"),
    ("rep1_finished_nonzero", "finished_1"),
    ("rep1_shell_bash", "shell_bash"),
    ("rep1_shell_zsh", "shell_zsh"),
    ("rep2_absent_visible", "absent_visible"),
    ("rep2_absent_complete_machines", "absent_complete"),
    ("rep3_unobserved_stopped_by_lead", "unobserved:stopped_by_lead"),
    ("rep3_unobserved_completed", "unobserved:completed"),
    ("rep3_unobserved_exited_unreported", "unobserved:exited_unreported"),
    ("rep3_unobserved_aborted", "unobserved:aborted"),
)


def _set_run_started_at(store: HubStore, run_id: str, started_at: str) -> None:
    with store._tx(bump_revision=False) as conn:
        conn.execute("UPDATE runs SET started_at = ? WHERE id = ?", (started_at, run_id))


def _set_msg_times(store: HubStore, msg_id: str, *, created_at: str, delivered_at: str | None = None) -> None:
    with store._tx(bump_revision=False) as conn:
        if delivered_at is not None:
            conn.execute(
                "UPDATE messages SET created_at = ?, delivered_at = ? WHERE id = ?",
                (created_at, delivered_at, msg_id),
            )
        else:
            conn.execute("UPDATE messages SET created_at = ? WHERE id = ?", (created_at, msg_id))


def _seed_dead_lead(
    store: HubStore,
    mode: str,
    *,
    t0: datetime,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]], list[str] | None]:
    """Seed Lead state in `store` and return `(lead_addr, lead_terms, machines, complete_machines)`."""
    if mode.startswith("unobserved:"):
        term_status = mode.split(":", 1)[1]
        lead_addr = "remote-lead/t1nt"
        _, lead = store.create_run_intent(
            bead_id="",
            agent="lead",
            machine="remote-lead",
            terminal=lead_addr,
            is_temp=False,
        )
        _set_run_started_at(store, lead["id"], (t0 - timedelta(minutes=10)).isoformat())
        if term_status == "stopped_by_lead":
            store.stop_run(lead["id"], reason="lead exited", exit_code=0, ended_at=t0.isoformat())
        elif term_status == "exited_unreported":
            store.transition_active_run_exited(lead["id"], ended_at=t0.isoformat(), exit_code=1)
        else:
            store.update_run(lead["id"], {"status": term_status, "ended_at": t0.isoformat()})
        machines = [{"name": "remote-lead", "state": "disconnected"}]
        return lead_addr, [], machines, None

    lead_addr = "dev-host-1/t1nt"
    _, lead = store.create_run_intent(
        bead_id="",
        agent="lead",
        machine="dev-host-1",
        terminal=lead_addr,
        is_temp=False,
    )
    store.update_run(lead["id"], {"status": "running"})
    _set_run_started_at(store, lead["id"], (t0 - timedelta(minutes=5)).isoformat())

    if mode == "finished_0":
        return lead_addr, [{"address": "t1nt", "state": "finished", "exit_code": 0, "agent": "pi"}], [], None
    if mode == "finished_1":
        return lead_addr, [{"address": "t1nt", "state": "finished", "exit_code": 1, "agent": "pi"}], [], None
    if mode == "shell_bash":
        return lead_addr, [{"address": "t1nt", "state": "live", "agent": "bash"}], [], None
    if mode == "shell_zsh":
        return lead_addr, [{"address": "t1nt", "state": "live", "agent": "zsh"}], [], None
    if mode == "absent_visible":
        return lead_addr, [], [], None
    if mode == "absent_complete":
        return lead_addr, [], [], ["dev-host-1"]
    raise AssertionError(f"Unknown dead-lead mode: {mode}")


def _build_snapshot(
    terminals: list[dict[str, Any]],
    *,
    machines: list[dict[str, Any]] | None = None,
    complete_machines: list[str] | None = None,
) -> dict[str, Any]:
    snap = realistic_snapshot(terminals=terminals, machines=machines)
    if complete_machines is not None:
        snap["complete_machines"] = list(complete_machines)
    return snap


def _watchdog_messages(store: HubStore) -> list[dict[str, Any]]:
    return [
        m
        for m in store.list_messages(limit=200)
        if m.get("from_addr") == "watchdog" or "Watchdog" in str(m.get("body") or "")
    ]


@pytest.mark.parametrize(
    ("exit_label", "make_term"),
    [
        ("finished_exit_0", lambda addr: {"address": addr, "state": "finished", "exit_code": 0, "agent": "claude"}),
        ("finished_exit_1", lambda addr: {"address": addr, "state": "finished", "exit_code": 1, "agent": "claude"}),
        ("shell_zsh_after_grace", lambda addr: {"address": addr, "state": "live", "agent": "zsh"}),
        ("absent_after_grace", lambda _addr: None),
    ],
)
def test_exit_message_stops_active_run_without_crash_alert_or_failed_bead(
    exit_label: str,
    make_term: Any,
) -> None:
    """Invariant 1a: /exit messages at or after started_at cleanly stop runs across exit modes."""
    del exit_label
    store = HubStore(":memory:")
    t0 = datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC)

    exit_cases: tuple[dict[str, Any], ...] = (
        {
            "term": "t1",
            "bead_id": "bd-exit-plain-note",
            "to_addr": "dev-host-1/t1",
            "from_addr": "human",
            "link_run_id": False,
            "kind": "note",
            "body": "/exit",
            "offset_s": 0,
        },
        {
            "term": "t2",
            "bead_id": "bd-exit-args-req",
            "to_addr": "t2",
            "from_addr": "dev-host-1/t0",
            "link_run_id": False,
            "kind": "request",
            "body": "/exit now",
            "offset_s": 5,
        },
        {
            "term": "t3",
            "bead_id": "bd-exit-wire-note",
            "to_addr": "dev-host-1/t3",
            "from_addr": "dev-host-1/t0",
            "link_run_id": False,
            "kind": "note",
            "body": "[kind=note: terminal, do not reply with ack] /exit",
            "offset_s": 3,
        },
        {
            "term": "t4",
            "bead_id": "bd-exit-linked-run",
            "to_addr": "retargeted-alias/t99",
            "from_addr": "human",
            "link_run_id": True,
            "kind": "request",
            "body": "[kind=note: terminal, do not reply with ack] /exit now",
            "offset_s": 0,
        },
        {
            "term": "t5",
            "bead_id": "",
            "to_addr": "dev-host-1/t5",
            "from_addr": "human",
            "link_run_id": True,
            "kind": "note",
            "body": "/exit",
            "offset_s": 2,
        },
    )

    open_beads = [c["bead_id"] for c in exit_cases if c["bead_id"]]
    bd = _StatefulBeadsClient(
        initial_labels={bid: ["project:herdr-app"] for bid in open_beads},
        initial_statuses={bid: "in_progress" for bid in open_beads},
    )
    try:
        _, lead = store.create_run_intent(
            bead_id="",
            agent="lead",
            machine="dev-host-1",
            terminal="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(lead["id"], {"status": "running"})
        _set_run_started_at(store, lead["id"], t0.isoformat())

        seeded_runs: list[dict[str, Any]] = []
        terms: list[dict[str, Any]] = [{"address": "t0", "state": "live", "status": "idle", "agent": "pi"}]

        for idx, spec in enumerate(exit_cases, start=1):
            _, worker = store.create_run_intent(
                bead_id=spec["bead_id"],
                agent=f"worker-{idx}",
                machine="dev-host-1",
                terminal=f"dev-host-1/{spec['term']}",
                lead_addr="dev-host-1/t0",
                max_concurrent_runs=20,
            )
            store.update_run(worker["id"], {"status": "running"})
            _set_run_started_at(store, worker["id"], t0.isoformat())

            msg_ts = (t0 + timedelta(seconds=spec["offset_s"])).isoformat()
            msg = store.post_message(
                from_addr=spec["from_addr"],
                to_addr=spec["to_addr"],
                run_id=worker["id"] if spec["link_run_id"] else "",
                bead_id=spec["bead_id"],
                kind=spec["kind"],
                body=spec["body"],
                status="delivered",
                delivered_at=msg_ts,
            )
            _set_msg_times(store, msg["id"], created_at=msg_ts, delivered_at=msg_ts)

            term_entry = make_term(spec["term"])
            if term_entry is not None:
                terms.append(term_entry)
            seeded_runs.append(worker)

        snap = realistic_snapshot(terminals=terms)
        res = reconcile_once(
            store,
            snap,
            bd_client=bd,
            hub_machine="dev-host-1",
            running_grace_sec=15.0,
            now_ts=t0 + timedelta(seconds=25),
        )

        assert res["exited_unreported"] == []
        assert res["watchdog_alerts"] == []
        for worker in seeded_runs:
            row = store.get_run(worker["id"])
            assert row is not None
            assert row["status"] == "stopped_by_lead"

        assert _watchdog_messages(store) == []
        assert store.list_messages(status="queued") == []
        assert bd.add_calls == []
        assert bd.comments == []
        for bid in open_beads:
            assert "stage:failed" not in bd.issue_labels[bid]
    finally:
        store.close()


def test_stale_exit_message_before_run_started_at_does_not_suppress_crash() -> None:
    """Invariant 1a counter-case: /exit strictly before started_at or non-/exit text still crashes."""
    store = HubStore(":memory:")
    bd = _StatefulBeadsClient(
        initial_labels={"bd-newer-1": ["project:herdr-app"], "bd-newer-2": ["project:herdr-app"]},
        initial_statuses={"bd-newer-1": "in_progress", "bd-newer-2": "in_progress"},
    )
    t0 = datetime(2026, 5, 1, 13, 0, 0, tzinfo=UTC)
    try:
        _, lead = store.create_run_intent(
            bead_id="",
            agent="lead",
            machine="dev-host-1",
            terminal="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(lead["id"], {"status": "running"})
        _set_run_started_at(store, lead["id"], (t0 - timedelta(minutes=5)).isoformat())

        # Prior /exit messages strictly BEFORE t0 on dev-host-1/t1
        stale_ts = (t0 - timedelta(seconds=1)).isoformat()
        for kind, body in (
            ("note", "/exit"),
            ("request", "[kind=note: terminal, do not reply with ack] /exit now"),
        ):
            old_msg = store.post_message(
                from_addr="human",
                to_addr="dev-host-1/t1",
                kind=kind,
                body=body,
                status="delivered",
                delivered_at=stale_ts,
            )
            _set_msg_times(store, old_msg["id"], created_at=stale_ts, delivered_at=stale_ts)

        _, r_reused = store.create_run_intent(
            bead_id="bd-newer-1",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(r_reused["id"], {"status": "running"})
        _set_run_started_at(store, r_reused["id"], t0.isoformat())

        _, r_non_exit = store.create_run_intent(
            bead_id="bd-newer-2",
            agent="reviewer",
            machine="dev-host-1",
            terminal="dev-host-1/t2",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(r_non_exit["id"], {"status": "running"})
        _set_run_started_at(store, r_non_exit["id"], t0.isoformat())

        after_ts = (t0 + timedelta(seconds=2)).isoformat()
        non_exit_msg = store.post_message(
            from_addr="dev-host-1/t0",
            to_addr="dev-host-1/t2",
            run_id=r_non_exit["id"],
            kind="request",
            body="Please audit /exit handling in reconciler.py",
            status="delivered",
            delivered_at=after_ts,
        )
        _set_msg_times(store, non_exit_msg["id"], created_at=after_ts, delivered_at=after_ts)

        snap = realistic_snapshot(
            terminals=[
                {"address": "t0", "state": "live", "status": "idle", "agent": "pi"},
                {"address": "t1", "state": "finished", "exit_code": 1, "agent": "claude"},
            ],
        )
        res = reconcile_once(
            store,
            snap,
            bd_client=bd,
            hub_machine="dev-host-1",
            running_grace_sec=15.0,
            now_ts=t0 + timedelta(seconds=25),
        )

        assert {r["id"] for r in res["exited_unreported"]} == {r_reused["id"], r_non_exit["id"]}
        assert store.get_run(r_reused["id"])["status"] == "exited_unreported"
        assert store.get_run(r_non_exit["id"])["status"] == "exited_unreported"
        assert len(res["watchdog_alerts"]) == 2
        queued = store.list_messages(status="queued")
        assert len(queued) == 1
        assert queued[0]["to_addr"] == "dev-host-1/t0"
        assert set(bd.add_calls) == {("bd-newer-1", "stage:failed"), ("bd-newer-2", "stage:failed")}
        assert len(bd.comments) == 2
    finally:
        store.close()


def test_exit_prefix_non_command_after_started_at_does_not_suppress_crash() -> None:
    """Invariant 1a prefix-trap boundary: '/exit-check' or '/exiting now' after started_at still crashes."""
    store = HubStore(":memory:")
    bd = _StatefulBeadsClient(
        initial_labels={"bd-prefix-1": ["project:herdr-app"], "bd-prefix-2": ["project:herdr-app"]},
        initial_statuses={"bd-prefix-1": "in_progress", "bd-prefix-2": "in_progress"},
    )
    t0 = datetime(2026, 5, 1, 13, 30, 0, tzinfo=UTC)
    try:
        _, lead = store.create_run_intent(
            bead_id="",
            agent="lead",
            machine="dev-host-1",
            terminal="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(lead["id"], {"status": "running"})
        _set_run_started_at(store, lead["id"], (t0 - timedelta(minutes=5)).isoformat())

        _, r_exit_check = store.create_run_intent(
            bead_id="bd-prefix-1",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(r_exit_check["id"], {"status": "running"})
        _set_run_started_at(store, r_exit_check["id"], t0.isoformat())

        _, r_exiting = store.create_run_intent(
            bead_id="bd-prefix-2",
            agent="reviewer",
            machine="dev-host-1",
            terminal="dev-host-1/t2",
            lead_addr="dev-host-1/t0",
        )
        store.update_run(r_exiting["id"], {"status": "running"})
        _set_run_started_at(store, r_exiting["id"], t0.isoformat())

        after_ts = (t0 + timedelta(seconds=3)).isoformat()
        for run_row, to_addr, kind, body in (
            (r_exit_check, "dev-host-1/t1", "note", "/exit-check"),
            (r_exiting, "dev-host-1/t2", "request", "[kind=note: terminal, do not reply with ack] /exiting now"),
        ):
            msg = store.post_message(
                from_addr="dev-host-1/t0",
                to_addr=to_addr,
                run_id=run_row["id"],
                bead_id=run_row["bead_id"],
                kind=kind,
                body=body,
                status="delivered",
                delivered_at=after_ts,
            )
            _set_msg_times(store, msg["id"], created_at=after_ts, delivered_at=after_ts)

        snap = realistic_snapshot(
            terminals=[
                {"address": "t0", "state": "live", "status": "idle", "agent": "pi"},
                {"address": "t1", "state": "finished", "exit_code": 0, "agent": "claude"},
                {"address": "t2", "state": "finished", "exit_code": 1, "agent": "claude"},
            ],
        )
        res = reconcile_once(
            store,
            snap,
            bd_client=bd,
            hub_machine="dev-host-1",
            running_grace_sec=15.0,
            now_ts=t0 + timedelta(seconds=25),
        )

        assert {r["id"] for r in res["exited_unreported"]} == {r_exit_check["id"], r_exiting["id"]}
        assert store.get_run(r_exit_check["id"])["status"] == "exited_unreported"
        assert store.get_run(r_exiting["id"])["status"] == "exited_unreported"
        assert len(res["watchdog_alerts"]) == 2
        queued = store.list_messages(status="queued")
        assert len(queued) == 1
        assert queued[0]["to_addr"] == "dev-host-1/t0"
        assert set(bd.add_calls) == {("bd-prefix-1", "stage:failed"), ("bd-prefix-2", "stage:failed")}
    finally:
        store.close()


def test_exit_message_rejects_self_send_failed_busy_queued_unauthorized_and_mismatched_run_id() -> None:
    """Security & adversary regression: rejected /exit rows never mask crashes as stopped_by_lead."""
    t0 = datetime(2026, 5, 1, 13, 45, 0, tzinfo=UTC)
    after_ts = (t0 + timedelta(seconds=3)).isoformat()

    # (a) Lead L previously sent outbound /exit with run_id=lead["id"] to worker t1, then Lead L itself crashes.
    store_lead = HubStore(":memory:")
    try:
        _, lead_self = store_lead.create_run_intent(
            bead_id="",
            agent="lead",
            machine="dev-host-1",
            terminal="dev-host-1/t0",
            is_temp=False,
        )
        store_lead.update_run(lead_self["id"], {"status": "running"})
        _set_run_started_at(store_lead, lead_self["id"], t0.isoformat())

        outbound_msg = store_lead.post_message(
            from_addr="dev-host-1/t0",
            to_addr="dev-host-1/t1",
            run_id=lead_self["id"],
            kind="note",
            body="/exit",
            status="delivered",
            delivered_at=after_ts,
        )
        _set_msg_times(store_lead, outbound_msg["id"], created_at=after_ts, delivered_at=after_ts)

        res_lead = reconcile_once(
            store_lead,
            realistic_snapshot(terminals=[{"address": "t0", "state": "finished", "exit_code": 1, "agent": "pi"}]),
            hub_machine="dev-host-1",
            running_grace_sec=15.0,
            now_ts=t0 + timedelta(seconds=25),
        )
        assert {r["id"] for r in res_lead["exited_unreported"]} == {lead_self["id"]}
        lead_row = store_lead.get_run(lead_self["id"])
        assert lead_row is not None
        assert lead_row["status"] == "exited_unreported"
    finally:
        store_lead.close()

    # (b) failed ("pane busy") or queued, (c) service ("webhook") or unauthorized peer, (d) mismatched explicit run_id.
    bead_ids = (
        "bd-sec-busy",
        "bd-sec-queued",
        "bd-sec-webhook",
        "bd-sec-peer",
        "bd-sec-mismatch-run",
    )
    store = HubStore(":memory:")
    bd = _StatefulBeadsClient(
        initial_labels={bid: ["project:herdr-app"] for bid in bead_ids},
        initial_statuses=dict.fromkeys(bead_ids, "in_progress"),
    )
    try:
        _, lead = store.create_run_intent(
            bead_id="",
            agent="lead",
            machine="dev-host-1",
            terminal="dev-host-1/t0",
            is_temp=False,
        )
        store.update_run(lead["id"], {"status": "running"})
        _set_run_started_at(store, lead["id"], (t0 - timedelta(minutes=5)).isoformat())

        # Prior stopped run on dev-host-1/t1 before r2 reuses dev-host-1/t1
        _, r1_prior = store.create_run_intent(
            bead_id="bd-prior-closed",
            agent="coder-old",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="dev-host-1/t0",
        )
        store.stop_run(r1_prior["id"], reason="done", ended_at=(t0 - timedelta(seconds=10)).isoformat())

        _, r2 = store.create_run_intent(
            bead_id="bd-sec-mismatch-run",
            agent="coder-reused",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="dev-host-1/t0",
            max_concurrent_runs=20,
        )
        _, r_busy = store.create_run_intent(
            bead_id="bd-sec-busy",
            agent="coder-busy",
            machine="dev-host-1",
            terminal="dev-host-1/t2",
            lead_addr="dev-host-1/t0",
            max_concurrent_runs=20,
        )
        _, r_queued = store.create_run_intent(
            bead_id="bd-sec-queued",
            agent="coder-queued",
            machine="dev-host-1",
            terminal="dev-host-1/t3",
            lead_addr="dev-host-1/t0",
            max_concurrent_runs=20,
        )
        _, r_webhook = store.create_run_intent(
            bead_id="bd-sec-webhook",
            agent="coder-webhook",
            machine="dev-host-1",
            terminal="dev-host-1/t4",
            lead_addr="dev-host-1/t0",
            max_concurrent_runs=20,
        )
        _, r_peer = store.create_run_intent(
            bead_id="bd-sec-peer",
            agent="coder-peer",
            machine="dev-host-1",
            terminal="dev-host-1/t5",
            lead_addr="dev-host-1/t0",
            max_concurrent_runs=20,
        )
        all_workers = (r2, r_busy, r_queued, r_webhook, r_peer)
        for worker in all_workers:
            store.update_run(worker["id"], {"status": "running"})
            _set_run_started_at(store, worker["id"], t0.isoformat())

        # (b1) status="failed" with non-dead last_error="pane busy"
        m_busy = store.post_message(
            from_addr="human",
            to_addr="dev-host-1/t2",
            run_id=r_busy["id"],
            bead_id=r_busy["bead_id"],
            kind="note",
            body="/exit",
            status="failed",
            last_error="pane busy",
        )
        _set_msg_times(store, m_busy["id"], created_at=after_ts)

        # (b2) status="queued" (undelivered)
        m_queued = store.post_message(
            from_addr="dev-host-1/t0",
            to_addr="dev-host-1/t3",
            run_id=r_queued["id"],
            bead_id=r_queued["bead_id"],
            kind="note",
            body="/exit",
            status="queued",
        )
        _set_msg_times(store, m_queued["id"], created_at=after_ts)

        # (c1) from_addr="webhook" (SERVICE_SENDERS)
        m_webhook = store.post_message(
            from_addr="webhook",
            to_addr="dev-host-1/t4",
            run_id=r_webhook["id"],
            bead_id=r_webhook["bead_id"],
            kind="note",
            body="/exit",
            status="delivered",
            delivered_at=after_ts,
        )
        _set_msg_times(store, m_webhook["id"], created_at=after_ts, delivered_at=after_ts)

        # (c2) unauthorized peer worker from_addr="dev-host-1/t-peer" (!= lead_addr)
        m_peer = store.post_message(
            from_addr="dev-host-1/t-peer",
            to_addr="dev-host-1/t5",
            run_id=r_peer["id"],
            bead_id=r_peer["bead_id"],
            kind="request",
            body="/exit",
            status="delivered",
            delivered_at=after_ts,
        )
        _set_msg_times(store, m_peer["id"], created_at=after_ts, delivered_at=after_ts)

        # (d) reused terminal dev-host-1/t1 with explicit run_id="other-run-id" (!= r2["id"]) at created_at >= started_at
        m_mismatch = store.post_message(
            from_addr="human",
            to_addr="dev-host-1/t1",
            run_id="other-run-id",
            bead_id=r2["bead_id"],
            kind="note",
            body="/exit",
            status="delivered",
            delivered_at=after_ts,
        )
        _set_msg_times(store, m_mismatch["id"], created_at=after_ts, delivered_at=after_ts)

        snap = realistic_snapshot(
            terminals=[
                {"address": "t0", "state": "live", "status": "idle", "agent": "pi"},
                {"address": "t1", "state": "finished", "exit_code": 1, "agent": "claude"},
                {"address": "t2", "state": "finished", "exit_code": 1, "agent": "claude"},
                {"address": "t3", "state": "finished", "exit_code": 1, "agent": "claude"},
                {"address": "t4", "state": "finished", "exit_code": 1, "agent": "claude"},
                {"address": "t5", "state": "finished", "exit_code": 1, "agent": "claude"},
            ],
        )
        res = reconcile_once(
            store,
            snap,
            bd_client=bd,
            hub_machine="dev-host-1",
            running_grace_sec=15.0,
            now_ts=t0 + timedelta(seconds=25),
        )

        expected_ids = {w["id"] for w in all_workers}
        assert {r["id"] for r in res["exited_unreported"]} == expected_ids
        for worker in all_workers:
            row = store.get_run(worker["id"])
            assert row is not None
            assert row["status"] == "exited_unreported"
        assert len(res["watchdog_alerts"]) == len(all_workers)
        assert set(bd.add_calls) == {(bid, "stage:failed") for bid in bead_ids}
    finally:
        store.close()


@pytest.mark.parametrize(("label", "dead_mode"), DEAD_LEAD_SPECS)
def test_prepare_lead_watchdog_notice_returns_none_across_dead_lead_representations(
    label: str,
    dead_mode: str,
) -> None:
    """Invariant 1b helper contract: _prepare_lead_watchdog_notice returns None when Lead exited."""
    del label
    store = HubStore(":memory:")
    t0 = datetime(2026, 5, 1, 14, 0, 0, tzinfo=UTC)
    try:
        lead_addr, lead_terms, machines, complete_machines = _seed_dead_lead(store, dead_mode, t0=t0)
        _, worker = store.create_run_intent(
            bead_id="bd-prep",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr=lead_addr,
        )
        store.update_run(worker["id"], {"status": "running"})

        snap = _build_snapshot(
            [*lead_terms, {"address": "t1", "state": "live", "status": "working", "agent": "pi"}],
            machines=machines,
            complete_machines=complete_machines,
        )
        index = TerminalIndex.from_snapshot(snap, hub_machine="dev-host-1")
        active_runs = store.list_active_runs()

        notice = _prepare_lead_watchdog_notice(
            store,
            worker,
            "Watchdog: coder (dev-host-1/t1) exited unexpectedly (code 1) on bead bd-prep.",
            hub_machine="dev-host-1",
            local_machine=index.default_local,
            index=index,
            active_runs=active_runs,
        )
        assert notice is None

        # Optional/sentinel lead_addr edge cases also return None
        for empty_or_human in ("", "human"):
            no_lead_run = {**worker, "lead_addr": empty_or_human}
            assert (
                _prepare_lead_watchdog_notice(
                    store,
                    no_lead_run,
                    "Watchdog: test",
                    hub_machine="dev-host-1",
                    local_machine=index.default_local,
                    index=index,
                    active_runs=active_runs,
                )
                is None
            )
    finally:
        store.close()


def test_simultaneous_multi_worker_and_lead_exit_never_queues_coalesced_watchdog_to_lead() -> None:
    """Invariant 1b(a): simultaneous Lead + 3 workers exiting in one tick queues zero notices to Lead."""
    store = HubStore(":memory:")
    bd = _StatefulBeadsClient(
        initial_labels={f"bd-sim-{i}": ["project:herdr-app"] for i in range(1, 4)},
        initial_statuses={f"bd-sim-{i}": "in_progress" for i in range(1, 4)},
    )
    t0 = datetime(2026, 5, 1, 15, 0, 0, tzinfo=UTC)
    try:
        # Seed workers BEFORE Lead as well as mixing bare/qualified lead_addr to defeat ordering flukes
        workers: list[dict[str, Any]] = []
        for idx, (term_id, lead_ref, exit_rc) in enumerate(
            (
                ("t1nv", "t1nt", 0),
                ("t1nw", "dev-host-1/t1nt", 1),
                ("t1nx", "t1nt", 1),
            ),
            start=1,
        ):
            _, w = store.create_run_intent(
                bead_id=f"bd-sim-{idx}",
                agent=f"worker-{idx}",
                machine="dev-host-1",
                terminal=f"dev-host-1/{term_id}",
                lead_addr=lead_ref,
            )
            store.update_run(w["id"], {"status": "running"})
            _set_run_started_at(store, w["id"], t0.isoformat())
            workers.append({**w, "exit_rc": exit_rc, "bare_term": term_id})

        _, lead = store.create_run_intent(
            bead_id="",
            agent="lead",
            machine="dev-host-1",
            terminal="dev-host-1/t1nt",
            is_temp=False,
        )
        store.update_run(lead["id"], {"status": "running"})
        _set_run_started_at(store, lead["id"], (t0 + timedelta(seconds=1)).isoformat())

        snap = realistic_snapshot(
            terminals=[
                {"address": "t1nt", "state": "finished", "exit_code": 0, "agent": "pi"},
                *[
                    {
                        "address": w["bare_term"],
                        "state": "finished",
                        "exit_code": w["exit_rc"],
                        "agent": "claude",
                    }
                    for w in workers
                ],
            ],
        )
        res = reconcile_once(
            store,
            snap,
            bd_client=bd,
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=25),
        )

        exited_ids = {r["id"] for r in res["exited_unreported"]}
        assert {w["id"] for w in workers}.issubset(exited_ids)
        assert store.list_messages(status="queued") == []
        assert _watchdog_messages(store) == []
        assert [m for m in store.list_messages() if "t1nt" in str(m.get("to_addr") or "")] == []
    finally:
        store.close()


@pytest.mark.parametrize(("label", "dead_mode"), DEAD_LEAD_SPECS)
@pytest.mark.parametrize("exit_code", [0, 1])
def test_watchdog_active_worker_crash_never_queues_to_dead_lead(
    label: str,
    dead_mode: str,
    exit_code: int,
) -> None:
    """Invariant 1b(a): active worker crash (exit_code 0 or 1) never queues to a dead Lead."""
    del label
    store = HubStore(":memory:")
    t0 = datetime(2026, 5, 1, 15, 30, 0, tzinfo=UTC)
    try:
        lead_addr, lead_terms, machines, complete_machines = _seed_dead_lead(store, dead_mode, t0=t0)
        _, worker = store.create_run_intent(
            bead_id="bd-crash-dead-lead",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1nv",
            lead_addr=lead_addr,
        )
        store.update_run(worker["id"], {"status": "running"})
        _set_run_started_at(store, worker["id"], t0.isoformat())

        snap = _build_snapshot(
            [
                *lead_terms,
                {"address": "t1nv", "state": "finished", "exit_code": exit_code, "agent": "claude"},
            ],
            machines=machines,
            complete_machines=complete_machines,
        )
        res = reconcile_once(
            store,
            snap,
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=25),
        )

        assert worker["id"] in {r["id"] for r in res["exited_unreported"]}
        assert store.get_run(worker["id"])["status"] == "exited_unreported"
        assert store.list_messages(status="queued") == []
        assert _watchdog_messages(store) == []
    finally:
        store.close()


@pytest.mark.parametrize(("label", "dead_mode"), DEAD_LEAD_SPECS)
def test_watchdog_deferred_crash_never_queues_to_dead_lead(
    label: str,
    dead_mode: str,
) -> None:
    """Invariant 1b(b): deferred crash on a previously healed run never queues to a dead Lead."""
    del label
    store = HubStore(":memory:")
    t0 = datetime(2026, 5, 1, 16, 0, 0, tzinfo=UTC)
    try:
        lead_addr, lead_terms, machines, complete_machines = _seed_dead_lead(store, dead_mode, t0=t0)
        _, worker = store.create_run_intent(
            bead_id="bd-deferred-dead",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1nv",
            lead_addr=lead_addr,
        )
        store.transition_active_run_exited(worker["id"], ended_at=t0.isoformat(), exit_code=1)
        store.heal_exited_run(worker["id"], updated_at=(t0 + timedelta(seconds=10)).isoformat())
        # Oscillate back to exited_unreported inside cooldown so crash_notified stays False with last_healed_at set
        store.transition_active_run_exited_with_notice(
            worker["id"],
            ended_at=(t0 + timedelta(seconds=20)).isoformat(),
            exit_code=1,
            notice_message=None,
            crash_rearm_cooldown_sec=120.0,
        )
        seeded = store.get_run(worker["id"])
        assert seeded is not None
        assert seeded["status"] == "exited_unreported"
        assert seeded["crash_notified"] is False
        assert seeded["last_healed_at"] is not None

        snap = _build_snapshot(
            [*lead_terms, {"address": "t1nv", "state": "finished", "exit_code": 1, "agent": "claude"}],
            machines=machines,
            complete_machines=complete_machines,
        )
        reconcile_once(
            store,
            snap,
            hub_machine="dev-host-1",
            crash_rearm_cooldown_sec=120.0,
            now_ts=t0 + timedelta(seconds=180),
        )

        assert store.list_messages(status="queued") == []
        assert _watchdog_messages(store) == []
    finally:
        store.close()


@pytest.mark.parametrize(("label", "dead_mode"), DEAD_LEAD_SPECS)
def test_watchdog_live_worker_policies_never_queue_to_dead_lead(
    label: str,
    dead_mode: str,
) -> None:
    """Invariant 1b(c): idle, working, loop, blocked, error, and silence never queue to a dead Lead."""
    del label
    store = HubStore(":memory:")
    store.set_setting("idle_watchdog_sec", "60")
    store.set_setting("working_watchdog_sec", "60")
    store.set_setting("loop_watchdog_count", "3")
    t0 = datetime(2026, 5, 1, 16, 30, 0, tzinfo=UTC)
    try:
        lead_addr, lead_terms, machines, complete_machines = _seed_dead_lead(store, dead_mode, t0=t0)

        _, w_idle = store.create_run_intent(
            bead_id="bd-pol-idle",
            agent="coder-idle",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr=lead_addr,
        )
        _, w_work = store.create_run_intent(
            bead_id="bd-pol-work",
            agent="coder-work",
            machine="dev-host-1",
            terminal="dev-host-1/t2",
            lead_addr=lead_addr,
        )
        _, w_loop = store.create_run_intent(
            bead_id="bd-pol-loop",
            agent="coder-loop",
            machine="dev-host-1",
            terminal="dev-host-1/t3",
            lead_addr=lead_addr,
        )
        _, w_blocked = store.create_run_intent(
            bead_id="bd-pol-blocked",
            agent="coder-blocked",
            machine="dev-host-1",
            terminal="dev-host-1/t4",
            lead_addr=lead_addr,
        )
        _, w_error = store.create_run_intent(
            bead_id="bd-pol-error",
            agent="coder-error",
            machine="dev-host-1",
            terminal="dev-host-1/t5",
            lead_addr=lead_addr,
        )
        _, w_silence = store.create_run_intent(
            bead_id="",
            agent="coder-silence",
            machine="dev-host-1",
            terminal="dev-host-1/t6",
            lead_addr=lead_addr,
            is_temp=False,
        )
        for r in (w_idle, w_work, w_loop, w_blocked, w_error, w_silence):
            store.update_run(r["id"], {"status": "running"})
            _set_run_started_at(store, r["id"], t0.isoformat())

        req_ts = t0.isoformat()
        for target_addr in ("dev-host-1/t1", "dev-host-1/t6"):
            req = store.post_message(
                from_addr=lead_addr,
                to_addr=target_addr,
                kind="request",
                body="Please share progress update",
                status="delivered",
                delivered_at=req_ts,
            )
            _set_msg_times(store, req["id"], created_at=req_ts, delivered_at=req_ts)

        snap = _build_snapshot(
            [
                *lead_terms,
                {"address": "t1", "state": "live", "status": "done", "turn": 1, "agent": "pi"},
                {"address": "t2", "state": "live", "status": "working", "turn": 1, "agent": "pi"},
                {"address": "t3", "state": "live", "status": "working", "turn": 1, "agent": "pi"},
                {
                    "address": "t4",
                    "state": "live",
                    "status": "blocked",
                    "turn": 1,
                    "report": {"msg": "waiting on dependency"},
                    "agent": "pi",
                },
                {
                    "address": "t5",
                    "state": "live",
                    "status": "error",
                    "turn": 1,
                    "report": {"msg": "command exited 2"},
                    "agent": "pi",
                },
                {"address": "t6", "state": "live", "status": "idle", "turn": 1, "agent": "pi"},
            ],
            machines=machines,
            complete_machines=complete_machines,
        )

        tails = {
            "t1": "finished sub-step",
            "t2": "running step 1",
            "t3": "stuck repeating identical line",
            "t4": "blocked waiting for schema",
            "t5": "fatal tool error",
            "t6": "idle at prompt",
        }
        for step_s, t2_tail in ((0, "step a"), (35, "step b"), (70, "step c")):
            tails["t2"] = t2_tail
            reconcile_once(
                store,
                snap,
                hc_reader=lambda addr: tails.get(addr, "tail"),
                hub_machine="dev-host-1",
                now_ts=t0 + timedelta(seconds=step_s),
            )

        assert store.list_messages(status="queued") == []
        assert _watchdog_messages(store) == []
    finally:
        store.close()


@pytest.mark.parametrize("policy_kind", ["blocked", "error", "silence"])
@pytest.mark.parametrize(("label", "dead_mode"), DEAD_LEAD_SPECS)
def test_watchdog_blocked_error_and_silence_policies_never_queue_to_dead_lead(
    policy_kind: str,
    label: str,
    dead_mode: str,
) -> None:
    """Invariant 1b(c): blocked, error, and unanswered-request silence each suppress dead-Lead queueing."""
    del label
    store = HubStore(":memory:")
    store.set_setting("idle_watchdog_sec", "60")
    t0 = datetime(2026, 5, 1, 16, 45, 0, tzinfo=UTC)
    try:
        lead_addr, lead_terms, machines, complete_machines = _seed_dead_lead(store, dead_mode, t0=t0)
        bead_id = "" if policy_kind == "silence" else f"bd-pol-{policy_kind}"
        _, worker = store.create_run_intent(
            bead_id=bead_id,
            agent=f"coder-{policy_kind}",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr=lead_addr,
            is_temp=bool(bead_id),
        )
        store.update_run(worker["id"], {"status": "running"})
        _set_run_started_at(store, worker["id"], t0.isoformat())

        if policy_kind == "silence":
            req_ts = t0.isoformat()
            req = store.post_message(
                from_addr=lead_addr,
                to_addr="dev-host-1/t1",
                kind="request",
                body="Please report status on silence check",
                status="delivered",
                delivered_at=req_ts,
            )
            _set_msg_times(store, req["id"], created_at=req_ts, delivered_at=req_ts)
            term_entry: dict[str, Any] = {
                "address": "t1",
                "state": "live",
                "status": "idle",
                "turn": 1,
                "agent": "pi",
            }
        elif policy_kind == "blocked":
            term_entry = {
                "address": "t1",
                "state": "live",
                "status": "blocked",
                "turn": 1,
                "report": {"msg": "waiting on migration"},
                "agent": "pi",
            }
        else:
            term_entry = {
                "address": "t1",
                "state": "live",
                "status": "error",
                "turn": 1,
                "report": {"msg": "subprocess crashed"},
                "agent": "pi",
            }

        snap = _build_snapshot(
            [*lead_terms, term_entry],
            machines=machines,
            complete_machines=complete_machines,
        )
        for step_s in (0, 70):
            reconcile_once(
                store,
                snap,
                hc_reader=lambda _addr: f"tail for {policy_kind}",
                hub_machine="dev-host-1",
                now_ts=t0 + timedelta(seconds=step_s),
            )

        assert store.list_messages(status="queued") == []
        assert _watchdog_messages(store) == []
    finally:
        store.close()


@pytest.mark.parametrize(("label", "dead_mode"), DEAD_LEAD_SPECS)
def test_watchdog_provider_stall_falls_back_to_human_when_lead_exited(
    label: str,
    dead_mode: str,
) -> None:
    """Invariant 1b(d): provider-error stall falls back to HUMAN_SENTINEL when Lead has exited."""
    del label
    store = HubStore(":memory:")
    store.set_setting("stall_watchdog_sec", "60")
    t0 = datetime(2026, 5, 1, 17, 0, 0, tzinfo=UTC)
    try:
        lead_addr, lead_terms, machines, complete_machines = _seed_dead_lead(store, dead_mode, t0=t0)
        _, worker = store.create_run_intent(
            bead_id="bd-stall-fallback",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr=lead_addr,
        )
        store.update_run(worker["id"], {"status": "running"})
        _set_run_started_at(store, worker["id"], t0.isoformat())

        snap = _build_snapshot(
            [
                *lead_terms,
                {"address": "t1", "state": "live", "status": "working", "turn": 2, "agent": "pi"},
            ],
            machines=machines,
            complete_machines=complete_machines,
        )

        reconcile_once(
            store,
            snap,
            hc_reader=lambda _: PROVIDER_ERROR_TAIL,
            hub_machine="dev-host-1",
            now_ts=t0,
        )
        res = reconcile_once(
            store,
            snap,
            hc_reader=lambda _: PROVIDER_ERROR_TAIL,
            hub_machine="dev-host-1",
            now_ts=t0 + timedelta(seconds=70),
        )

        w_row = store.get_run(worker["id"])
        assert w_row is not None
        assert w_row["stall_reason"] == "provider_error"
        assert w_row["stall_notified"] is True
        assert [a["type"] for a in res["watchdog_alerts"]] == ["stall"]

        assert store.list_messages(status="queued") == []
        msgs = store.list_messages(bead_id="bd-stall-fallback")
        assert len(msgs) == 1
        assert msgs[0]["to_addr"] == HUMAN_SENTINEL
        assert msgs[0]["status"] == "delivered"
        assert "stalled on model api errors" in msgs[0]["body"].lower()
    finally:
        store.close()


def test_watchdog_preserves_lead_queueing_when_unobserved_lead_machine_has_active_run() -> None:
    """Preservation: unobserved Lead machine WITH an active running run still receives queued notices."""
    # Case A: Disconnected remote Lead machine (complete_machines omitted) with active running Lead run
    store_a = HubStore(":memory:")
    t0 = datetime(2026, 5, 1, 18, 0, 0, tzinfo=UTC)
    try:
        # Include an older stopped run on the same terminal to ensure active run takes precedence
        _, old_lead = store_a.create_run_intent(
            bead_id="",
            agent="lead",
            machine="remote-lead",
            terminal="remote-lead/t1nt",
            is_temp=False,
        )
        store_a.stop_run(old_lead["id"], reason="restarted", ended_at=(t0 - timedelta(minutes=10)).isoformat())

        _, active_lead = store_a.create_run_intent(
            bead_id="",
            agent="lead",
            machine="remote-lead",
            terminal="remote-lead/t1nt",
            is_temp=False,
        )
        store_a.update_run(active_lead["id"], {"status": "running"})

        _, w_crash = store_a.create_run_intent(
            bead_id="bd-pres-crash",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            lead_addr="remote-lead/t1nt",
        )
        store_a.update_run(w_crash["id"], {"status": "running"})
        _set_run_started_at(store_a, w_crash["id"], t0.isoformat())

        snap_a = realistic_snapshot(
            machines=[{"name": "remote-lead", "state": "disconnected"}],
            terminals=[{"address": "t1", "state": "finished", "exit_code": 1, "agent": "claude"}],
        )
        res_a = reconcile_once(store_a, snap_a, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=25))
        assert [a["type"] for a in res_a["watchdog_alerts"]] == ["crash"]
        queued_a = store_a.list_messages(status="queued")
        assert len(queued_a) == 1
        assert queued_a[0]["to_addr"] == "remote-lead/t1nt"
    finally:
        store_a.close()

    # Case B: Strict IdentityContext partial peer snapshot (Lead machine omitted from complete_machines)
    hub_ctx = IdentityContext.from_discovery(
        {"core": {"id": "hub-core-H", "name": "hub-box"}},
        {"machines": [{"id": "client-a-core", "name": "peer-a", "state": "connected"}]},
    )
    store_b = HubStore(":memory:", strict_identity=True)
    try:
        _, lead_b = store_b.create_run_intent(
            bead_id="",
            agent="lead",
            machine="core:hub-core-H",
            terminal="core:hub-core-H/t0",
            is_temp=False,
        )
        store_b.update_run(lead_b["id"], {"status": "running"})

        _, worker_b = store_b.create_run_intent(
            bead_id="bd-pres-peer",
            agent="implementer",
            machine="core:client-a-core",
            terminal="core:client-a-core/t2",
            lead_addr="core:hub-core-H/t0",
        )
        store_b.update_run(worker_b["id"], {"status": "running"})
        _set_run_started_at(store_b, worker_b["id"], t0.isoformat())

        snap_b = {
            "identity_version": 1,
            "observer_machine": "core:client-a-core",
            "local_machine": "core:client-a-core",
            "captured_at": (t0 + timedelta(seconds=25)).isoformat(),
            "complete_machines": ["core:client-a-core"],
            "machines": [],
            "terminals": [
                {
                    "address": "core:client-a-core/t2",
                    "machine": "core:client-a-core",
                    "state": "finished",
                    "exit_code": 1,
                }
            ],
        }
        res_b = reconcile_once(
            store_b,
            snap_b,
            hub_machine="core:hub-core-H",
            identity_ctx=hub_ctx,
            strict_identity=True,
            now_ts=t0 + timedelta(seconds=25),
        )
        assert [a["type"] for a in res_b["watchdog_alerts"]] == ["crash"]
        queued_b = store_b.list_messages(status="queued")
        assert len(queued_b) == 1
        assert queued_b[0]["to_addr"] == "core:hub-core-H/t0"
    finally:
        store_b.close()


def test_watchdog_preserves_observed_live_unmanaged_lead() -> None:
    """Preservation: observed live unmanaged Lead (zero Lead runs rows) receives crash and stall notices."""
    hub_ctx = IdentityContext.from_discovery(
        {"core": {"id": "A-local", "name": "local-box"}},
        {"machines": [{"id": "B-remote", "name": "remote-box", "state": "disconnected"}]},
    )
    t0 = datetime(2026, 5, 1, 18, 30, 0, tzinfo=UTC)
    lead_addr = "core:A-local/t-lead-unmanaged"

    store = HubStore(":memory:", strict_identity=True)
    store.set_setting("stall_watchdog_sec", "60")
    try:
        _, w_crash = store.create_run_intent(
            bead_id="bd-unmanaged-obs-crash",
            agent="coder-crash",
            machine="core:A-local",
            terminal="core:A-local/t-worker-crash",
            lead_addr=lead_addr,
        )
        _, w_stall = store.create_run_intent(
            bead_id="bd-unmanaged-obs-stall",
            agent="coder-stall",
            machine="core:A-local",
            terminal="core:A-local/t-worker-stall",
            lead_addr=lead_addr,
        )
        for w in (w_crash, w_stall):
            store.update_run(w["id"], {"status": "running"})
            _set_run_started_at(store, w["id"], t0.isoformat())

        assert [r for r in store.list_runs() if r["terminal"] == lead_addr] == []

        snap_tick0 = realistic_snapshot(
            terminals=[
                {"address": "t-lead-unmanaged", "state": "live", "status": "idle", "agent": "claude"},
                {"address": "t-worker-crash", "state": "live", "status": "working", "turn": 1, "agent": "pi"},
                {"address": "t-worker-stall", "state": "live", "status": "working", "turn": 2, "agent": "pi"},
            ],
        )
        reconcile_once(
            store,
            snap_tick0,
            hc_reader=lambda addr: PROVIDER_ERROR_TAIL if "stall" in addr else "working normally",
            hub_machine="core:A-local",
            identity_ctx=hub_ctx,
            strict_identity=True,
            now_ts=t0,
        )

        snap_tick1 = realistic_snapshot(
            terminals=[
                {"address": "t-lead-unmanaged", "state": "live", "status": "idle", "agent": "claude"},
                {"address": "t-worker-crash", "state": "finished", "exit_code": 1, "agent": "pi"},
                {"address": "t-worker-stall", "state": "live", "status": "working", "turn": 2, "agent": "pi"},
            ],
        )
        res = reconcile_once(
            store,
            snap_tick1,
            hc_reader=lambda addr: PROVIDER_ERROR_TAIL if "stall" in addr else "working normally",
            hub_machine="core:A-local",
            identity_ctx=hub_ctx,
            strict_identity=True,
            now_ts=t0 + timedelta(seconds=70),
        )

        assert {a["type"] for a in res["watchdog_alerts"]} == {"crash", "stall"}
        queued = store.list_messages(status="queued")
        assert len(queued) == 1
        assert queued[0]["to_addr"] == lead_addr
        assert "exited unexpectedly" in queued[0]["body"]
        assert "stalled on model api errors" in queued[0]["body"].lower()
        assert [m for m in store.list_messages() if m["to_addr"] == HUMAN_SENTINEL] == []
    finally:
        store.close()


def test_watchdog_preserves_unobserved_remote_unmanaged_lead() -> None:
    """Preservation: unobserved remote unmanaged Lead (zero Lead runs rows) still receives queued notices."""
    hub_ctx = IdentityContext.from_discovery(
        {"core": {"id": "A-local", "name": "local-box"}},
        {"machines": [{"id": "B-remote", "name": "remote-box", "state": "disconnected"}]},
    )
    t0 = datetime(2026, 5, 1, 19, 0, 0, tzinfo=UTC)
    lead_addr = "core:B-remote/t-lead-unmanaged"

    store = HubStore(":memory:", strict_identity=True)
    store.set_setting("stall_watchdog_sec", "60")
    try:
        _, w_crash = store.create_run_intent(
            bead_id="bd-unmanaged-rem-crash",
            agent="coder-crash",
            machine="core:A-local",
            terminal="core:A-local/t-worker-crash",
            lead_addr=lead_addr,
        )
        _, w_stall = store.create_run_intent(
            bead_id="bd-unmanaged-rem-stall",
            agent="coder-stall",
            machine="core:A-local",
            terminal="core:A-local/t-worker-stall",
            lead_addr=lead_addr,
        )
        for w in (w_crash, w_stall):
            store.update_run(w["id"], {"status": "running"})
            _set_run_started_at(store, w["id"], t0.isoformat())

        assert [r for r in store.list_runs() if "B-remote" in r["machine"] or r["terminal"] == lead_addr] == []

        snap_tick0 = {
            "identity_version": 1,
            "observer_machine": "core:A-local",
            "local_machine": "core:A-local",
            "captured_at": t0.isoformat(),
            "complete_machines": ["core:A-local"],
            "machines": [],
            "terminals": [
                {
                    "address": "core:A-local/t-worker-crash",
                    "machine": "core:A-local",
                    "state": "live",
                    "status": "working",
                    "turn": 1,
                    "agent": "pi",
                },
                {
                    "address": "core:A-local/t-worker-stall",
                    "machine": "core:A-local",
                    "state": "live",
                    "status": "working",
                    "turn": 2,
                    "agent": "pi",
                },
            ],
        }
        res0 = reconcile_once(
            store,
            snap_tick0,
            hc_reader=lambda addr: PROVIDER_ERROR_TAIL if "stall" in addr else "working normally",
            hub_machine="core:A-local",
            identity_ctx=hub_ctx,
            strict_identity=True,
            now_ts=t0,
        )
        assert res0["visible_machines"] == ["core:A-local"]

        snap_tick1 = {
            "identity_version": 1,
            "observer_machine": "core:A-local",
            "local_machine": "core:A-local",
            "captured_at": (t0 + timedelta(seconds=70)).isoformat(),
            "complete_machines": ["core:A-local"],
            "machines": [],
            "terminals": [
                {
                    "address": "core:A-local/t-worker-crash",
                    "machine": "core:A-local",
                    "state": "finished",
                    "exit_code": 1,
                    "agent": "pi",
                },
                {
                    "address": "core:A-local/t-worker-stall",
                    "machine": "core:A-local",
                    "state": "live",
                    "status": "working",
                    "turn": 2,
                    "agent": "pi",
                },
            ],
        }
        res1 = reconcile_once(
            store,
            snap_tick1,
            hc_reader=lambda addr: PROVIDER_ERROR_TAIL if "stall" in addr else "working normally",
            hub_machine="core:A-local",
            identity_ctx=hub_ctx,
            strict_identity=True,
            now_ts=t0 + timedelta(seconds=70),
        )

        assert res1["visible_machines"] == ["core:A-local"]
        assert {a["type"] for a in res1["watchdog_alerts"]} == {"crash", "stall"}
        queued = store.list_messages(status="queued")
        assert len(queued) == 1
        assert queued[0]["to_addr"] == lead_addr
        assert "exited unexpectedly" in queued[0]["body"]
        assert "stalled on model api errors" in queued[0]["body"].lower()
        assert [m for m in store.list_messages() if m["to_addr"] == HUMAN_SENTINEL] == []
    finally:
        store.close()


def test_file_backed_hub_store_initializes_cleanly(tmp_path: Path) -> None:
    """File-backed HubStore initializes, persists a run intent, and closes cleanly on all OSes."""
    store = HubStore(tmp_path / "hub_dir" / "state.db")
    try:
        status_code, run = store.create_run_intent(
            bead_id="bd-file-store",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
        )
        assert status_code == 201
        loaded = store.get_run(run["id"])
        assert loaded is not None
        assert loaded["id"] == run["id"]
        assert loaded["bead_id"] == "bd-file-store"
    finally:
        store.close()
