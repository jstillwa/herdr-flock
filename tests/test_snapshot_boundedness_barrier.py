"""Permanent Phase 4 CI barriers for /snapshot?view=hot boundedness and revision isolation."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from herdr_team.hub_server import HubStore, create_app
from tests._hub_fixtures import HUB_TOKEN, _asgi_client, _auth_headers

HOT_SNAPSHOT_BUDGET_BYTES = 256_000


class _RecordingBd:
    def __init__(self, issues: list[dict[str, Any]]) -> None:
        self.issues = [dict(issue) for issue in issues]

    def list_issues(self, **kwargs: Any) -> list[dict[str, Any]]:
        del kwargs
        return [dict(issue) for issue in self.issues]

    def list_ready(self, **kwargs: Any) -> list[dict[str, Any]]:
        del kwargs
        return [dict(issue) for issue in self.issues if issue.get("status") == "open"]


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat()


def _create_isolated_dirs(tmp_path: Path, *, with_agent: bool = False) -> tuple[Path, Path]:
    agents_dir = tmp_path / "agents"
    teams_dir = tmp_path / "teams"
    agents_dir.mkdir()
    teams_dir.mkdir()
    if with_agent:
        (agents_dir / "worker.md").write_text(
            "\n".join(
                [
                    "---",
                    "slug: worker",
                    "name: Worker Agent",
                    "harness: claude",
                    "model: sonnet",
                    "role: Builder",
                    f"role_definition: {'R' * 600}",
                    f"custom_instructions: {'C' * 600}",
                    "---",
                    "Worker instructions.\n" * 120,
                ]
            ),
            encoding="utf-8",
        )
    return agents_dir, teams_dir


def _create_running_run(
    store: HubStore,
    *,
    terminal: str,
    bead_id: str,
    agent: str = "worker",
    machine: str = "dev-host-1",
) -> dict[str, Any]:
    code, run = store.create_run_intent(
        bead_id=bead_id,
        agent=agent,
        machine=machine,
        project="proj-a",
        repo="/repo",
        terminal=terminal,
        lead_addr="dev-host-1/t99",
        is_temp=False,
        harness="claude",
        model="claude-sonnet-4-5",
    )
    assert code in (200, 201)
    updated = store.update_run(run["id"], {"status": "running"})
    assert updated is not None
    return updated


def test_inv_s1_hot_snapshot_stays_under_256kb_at_10x_scale(tmp_path: Path) -> None:
    agents_dir, teams_dir = _create_isolated_dirs(tmp_path, with_agent=True)

    closed_bead_ids = [f"bd-closed-{i:05d}" for i in range(10_000)]
    active_bead_ids = [f"bd-open-{i}" for i in range(5)] + [f"bd-ip-{i}" for i in range(5)]
    issues = [
        {
            "id": bid,
            "title": f"Closed issue {bid} detail text",
            "status": "closed",
            "assignee": "worker",
            "labels": ["done"],
        }
        for bid in closed_bead_ids
    ] + [
        {
            "id": bid,
            "title": f"Active issue {bid}",
            "status": "open" if bid.startswith("bd-open-") else "in_progress",
            "assignee": "" if bid.startswith("bd-open-") else "worker",
            "labels": [],
        }
        for bid in active_bead_ids
    ]
    bd = _RecordingBd(issues)

    app = create_app(
        db_path=tmp_path / "barrier_scale.db",
        hub_token=HUB_TOKEN,
        hub_machine="dev-host-1",
        agents_dir=agents_dir,
        teams_dir=teams_dir,
        bd_client=bd,
        start_scheduler=False,
    )
    store: HubStore = app.state.store
    base = datetime(2026, 7, 1, 12, 0, 0, tzinfo=UTC)

    running_ids = [f"run-active-{i}" for i in range(5)]
    running_bead_ids = [f"bd-ip-{i}" for i in range(5)]
    closed_exited_ids = {f"run-closed-exit-{i}" for i in range(500)}
    queued_msg_ids = [f"msg-queued-{i}" for i in range(3)]
    active_lease_beads = ["bd-ip-0", "bd-ip-1"]
    pending_prop_ids = ["prop-pending-0", "prop-pending-1"]

    osc_old_ts = _iso(base - timedelta(seconds=120))
    osc_latest_working_ts = _iso(base - timedelta(seconds=30))
    osc_newer_idle_ts = _iso(base - timedelta(seconds=5))
    posted_old_ts = _iso(base - timedelta(seconds=110))
    posted_latest_ts = _iso(base - timedelta(seconds=20))

    seed_start = time.perf_counter()
    run_rows: list[tuple[Any, ...]] = []
    for idx, (rid, bid) in enumerate(zip(running_ids, running_bead_ids, strict=True)):
        ts = _iso(base + timedelta(minutes=idx))
        run_rows.append(
            (
                rid,
                bid,
                "worker",
                "dev-host-1",
                "proj-a",
                "/repo",
                f"dev-host-1/t{idx + 1}",
                "dev-host-1/t99",
                "running",
                0,
                "",
                None,
                None,
                ts,
                None,
                ts,
            )
        )
    for idx in range(500):
        started = _iso(base - timedelta(minutes=10 + idx))
        ended = _iso(base - timedelta(minutes=9 + idx))
        run_rows.append(
            (
                f"run-closed-exit-{idx}",
                closed_bead_ids[idx],
                "worker",
                "dev-host-1",
                "proj-a",
                "/repo",
                f"dev-host-1/tc{idx}",
                "dev-host-1/t99",
                "exited_unreported",
                0,
                "claude",
                None,
                None,
                started,
                ended,
                ended,
            )
        )
    for idx in range(1_500):
        started = _iso(base - timedelta(hours=12, minutes=idx))
        ended = _iso(base - timedelta(hours=11, minutes=idx))
        run_rows.append(
            (
                f"run-done-{idx}",
                closed_bead_ids[500 + idx],
                "worker",
                "dev-host-1",
                "proj-a",
                "/repo",
                f"dev-host-1/td{idx}",
                "dev-host-1/t99",
                "completed",
                0,
                "claude",
                None,
                None,
                started,
                ended,
                ended,
            )
        )

    one_kb = "M" * 1024
    msg_rows: list[tuple[Any, ...]] = []
    for idx in range(1_000):
        ts = _iso(base - timedelta(minutes=idx + 1))
        msg_rows.append(
            (
                f"msg-deliv-{idx}",
                "dev-host-1/t99",
                "dev-host-1/t1",
                "",
                "",
                "request",
                "send",
                one_kb,
                ts,
                "delivered",
                ts,
            )
        )
    for idx, mid in enumerate(queued_msg_ids):
        ts = _iso(base - timedelta(days=5, minutes=idx))
        msg_rows.append(
            (
                mid,
                "dev-host-1/t99",
                "dev-host-1/t1",
                running_bead_ids[0],
                running_ids[0],
                "request",
                "send",
                f"queued-body-{idx}",
                ts,
                "queued",
                None,
            )
        )

    event_rows: list[tuple[Any, ...]] = [
        (
            running_ids[0],
            _iso(base - timedelta(hours=1, seconds=995 - idx)),
            "run.started",
            json.dumps({"seq": idx}),
        )
        for idx in range(995)
    ]
    event_rows.extend(
        [
            (
                running_ids[0],
                osc_old_ts,
                "run.osc_status",
                json.dumps({"from_osc_status": "idle", "to_osc_status": "working", "turn": 1}),
            ),
            (
                running_ids[0],
                posted_old_ts,
                "message.posted",
                json.dumps(
                    {
                        "message_id": "m-old",
                        "from_addr": "dev-host-1/t1",
                        "to_addr": "dev-host-1/t99",
                        "kind": "request",
                        "status": "delivered",
                    }
                ),
            ),
            (
                running_ids[0],
                osc_latest_working_ts,
                "run.osc_status",
                json.dumps({"from_osc_status": "idle", "to_osc_status": "working", "turn": 2}),
            ),
            (
                running_ids[0],
                posted_latest_ts,
                "message.posted",
                json.dumps(
                    {
                        "message_id": "m-new",
                        "from_addr": "dev-host-1/t1",
                        "to_addr": "dev-host-1/t99",
                        "kind": "request",
                        "status": "delivered",
                    }
                ),
            ),
            (
                running_ids[0],
                osc_newer_idle_ts,
                "run.osc_status",
                json.dumps({"from_osc_status": "working", "to_osc_status": "idle", "turn": 3}),
            ),
        ]
    )

    two_kb_payload = json.dumps({"detail": "P" * 2000})
    proposal_rows: list[tuple[Any, ...]] = []
    for idx in range(200):
        ts = _iso(base - timedelta(minutes=idx + 1))
        proposal_rows.append(
            (
                f"prop-approved-{idx}",
                "triage",
                "approved",
                "proj-a",
                closed_bead_ids[idx],
                f"run-done-{idx}",
                "worker",
                f"Proposal {idx}",
                f"Summary {idx}",
                "info",
                two_kb_payload,
                ts,
                ts,
                ts,
            )
        )
    for idx, pid in enumerate(pending_prop_ids):
        ts = _iso(base + timedelta(minutes=idx + 1))
        proposal_rows.append(
            (
                pid,
                "triage",
                "pending",
                "proj-a",
                running_bead_ids[idx],
                running_ids[idx],
                "worker",
                f"Pending proposal {idx}",
                f"Pending summary {idx}",
                "review",
                json.dumps({"action": "review", "index": idx}),
                ts,
                None,
                ts,
            )
        )

    lease_rows: list[tuple[Any, ...]] = []
    for idx in range(200):
        ts = _iso(base - timedelta(hours=2, minutes=idx))
        lease_rows.append(
            (
                closed_bead_ids[idx],
                "worker",
                f"run-closed-exit-{idx}",
                "dev-host-1",
                f"dev-host-1/tc{idx}",
                300.0,
                "released",
                ts,
                "done",
                ts,
                ts,
                ts,
                ts,
            )
        )
    for idx, bid in enumerate(active_lease_beads):
        ts = _iso(base + timedelta(minutes=idx))
        lease_rows.append(
            (
                bid,
                "worker",
                running_ids[idx],
                "dev-host-1",
                f"dev-host-1/t{idx + 1}",
                300.0,
                "active",
                None,
                "",
                ts,
                ts,
                ts,
                ts,
            )
        )

    with store._tx() as conn:
        conn.executemany(
            """
            INSERT INTO runs (
                id, bead_id, agent, machine, project, repo, terminal, lead_addr,
                status, is_temp, harness, bypass_permissions, groups_json,
                started_at, ended_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            run_rows,
        )
        conn.executemany(
            """
            INSERT INTO messages (
                id, from_addr, to_addr, bead_id, run_id, kind, mode, body,
                created_at, status, delivered_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            msg_rows,
        )
        conn.executemany(
            "INSERT INTO run_events (run_id, ts, kind, payload) VALUES (?, ?, ?, ?)",
            event_rows,
        )
        conn.executemany(
            """
            INSERT INTO copilot_proposals (
                id, kind, status, project, bead_id, run_id, agent, title, summary,
                recommended_action, payload_json, created_at, decided_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            proposal_rows,
        )
        conn.executemany(
            """
            INSERT INTO bead_leases (
                bead_id, agent, run_id, machine, terminal, lease_sec, status,
                released_at, release_reason, heartbeat, expires_at, acquired_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            lease_rows,
        )
    seed_elapsed = time.perf_counter() - seed_start
    assert seed_elapsed < 2.0, f"bulk seed took {seed_elapsed:.3f}s (budget < 2.0s)"

    with _asgi_client(app) as client:
        resp = client.get(
            "/snapshot?view=hot",
            headers={**_auth_headers(), "Accept-Encoding": "identity"},
        )
        assert resp.status_code == 200
        raw_bytes = resp.content
        assert len(raw_bytes) <= HOT_SNAPSHOT_BUDGET_BYTES, (
            f"hot snapshot payload {len(raw_bytes)} bytes exceeds {HOT_SNAPSHOT_BUDGET_BYTES}"
        )

        data = json.loads(raw_bytes.decode("utf-8"))
        rev = data["revision"]
        assert data["snapshot_mode"] == "hot"
        assert resp.headers.get("etag") == f'W/"hot-rev-{rev}"'
        assert resp.headers.get("cache-control") == "private, no-cache"

        runs_by_id = {r["id"]: r for r in data["runs"]}
        assert set(running_ids).issubset(runs_by_id.keys())
        assert closed_exited_ids.isdisjoint(runs_by_id.keys())

        assignment_ids = {row["bead_id"] for row in data["assignments"]}
        assert assignment_ids == set(active_bead_ids)
        assert assignment_ids.isdisjoint(closed_bead_ids)

        msg_ids = {m["id"] for m in data["messages"]}
        assert set(queued_msg_ids).issubset(msg_ids)

        assert {lease["bead_id"] for lease in data["leases"]} == set(active_lease_beads)
        assert all(lease["status"] == "active" for lease in data["leases"])

        assert {prop["id"] for prop in data["copilot_proposals"]} == set(pending_prop_ids)
        assert all(prop["status"] == "pending" for prop in data["copilot_proposals"])

        assert data["run_events"] == []
        watermarks = data["ack_watermarks"]
        assert watermarks["working_osc_by_term"].get("dev-host-1/t1") == osc_latest_working_ts
        assert watermarks["posted_by_from"].get("dev-host-1/t1") == posted_latest_ts

        bad_view = client.get("/snapshot?view=invalid", headers=_auth_headers())
        assert bad_view.status_code == 400

        dup_view = client.get("/snapshot?view=hot&view=full", headers=_auth_headers())
        assert dup_view.status_code == 400


def test_inv_s2_usage_probes_never_invalidate_hot_or_full_snapshot_etag(tmp_path: Path) -> None:
    agents_dir, teams_dir = _create_isolated_dirs(tmp_path, with_agent=False)
    app = create_app(
        db_path=tmp_path / "barrier_usage_isolation.db",
        hub_token=HUB_TOKEN,
        hub_machine="dev-host-1",
        agents_dir=agents_dir,
        teams_dir=teams_dir,
        start_scheduler=False,
    )
    store: HubStore = app.state.store

    with _asgi_client(app) as client:
        run_a = _create_running_run(store, terminal="dev-host-1/t1", bead_id="bd-a")
        run_b = _create_running_run(store, terminal="dev-host-1/t2", bead_id="bd-b")

        full_resp = client.get("/snapshot", headers=_auth_headers())
        assert full_resp.status_code == 200
        etag_full = full_resp.headers["etag"]

        hot_resp = client.get("/snapshot?view=hot", headers=_auth_headers())
        assert hot_resp.status_code == 200
        etag_hot = hot_resp.headers["etag"]
        assert etag_hot != etag_full

        usage_resp = client.get("/usage", headers=_auth_headers())
        assert usage_resp.status_code == 200
        etag_usage = usage_resp.headers["etag"]

        rev_before = store.revision
        updates = [
            (run_a["id"], "dev-host-1/t1", 60_000, 100_000, 40_000, 0),
            (run_b["id"], "dev-host-1/t2", 80_000, 140_000, 50_000, 0),
            (run_a["id"], "dev-host-1/t1", 190_000, 260_000, 90_000, 0),
            (run_a["id"], "dev-host-1/t1", 265_000, 340_000, 120_000, 0),
            (run_b["id"], "dev-host-1/t2", 310_000, 420_000, 140_000, 1),
        ]

        prev_usage_etag = etag_usage
        saw_refresh_pending = False
        for run_id, addr, new_tokens, total_tokens, context_tokens, compactions in updates:
            obs = store.record_run_usage(
                run_id,
                {
                    "new_tokens": new_tokens,
                    "total_tokens": total_tokens,
                    "context_tokens": context_tokens,
                    "context_window": 200_000,
                    "compactions": compactions,
                },
                reinject_tokens=250_000,
                reinject_on_compact=True,
            )
            assert obs is not None
            if obs.get("protocol_refresh_pending"):
                saw_refresh_pending = True

            assert store.revision == rev_before

            full_304 = client.get(
                "/snapshot",
                headers={**_auth_headers(), "If-None-Match": etag_full},
            )
            assert full_304.status_code == 304

            hot_304 = client.get(
                "/snapshot?view=hot",
                headers={**_auth_headers(), "If-None-Match": etag_hot},
            )
            assert hot_304.status_code == 304

            usage_next = client.get(
                "/usage",
                headers={**_auth_headers(), "If-None-Match": prev_usage_etag},
            )
            assert usage_next.status_code == 200
            next_etag = usage_next.headers["etag"]
            assert next_etag != prev_usage_etag
            item = usage_next.json()["items"][addr]
            assert item["new_tokens"] == new_tokens
            assert item["tokens"] == total_tokens
            assert item["compactions"] == compactions
            prev_usage_etag = next_etag

        assert saw_refresh_pending is True

        final_usage = client.get(
            "/usage",
            headers={**_auth_headers(), "If-None-Match": etag_usage},
        )
        assert final_usage.status_code == 200
        assert final_usage.headers["etag"] != etag_usage
        final_items = final_usage.json()["items"]
        assert final_items["dev-host-1/t1"]["new_tokens"] == 265_000
        assert final_items["dev-host-1/t1"]["tokens"] == 340_000
        assert final_items["dev-host-1/t2"]["new_tokens"] == 310_000
        assert final_items["dev-host-1/t2"]["tokens"] == 420_000
