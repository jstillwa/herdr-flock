"""Tests for /snapshot?view=hot bounding, cache isolation, and terminal history retention."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from herdr_team.hub_server import HubStore, create_app
from tests._hub_fixtures import HUB_TOKEN, _asgi_client, _auth_headers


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


def _insert_run(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    bead_id: str,
    agent: str,
    machine: str,
    terminal: str,
    status: str,
    started_at: str,
    ended_at: str | None = None,
    harness: str = "",
) -> None:
    conn.execute(
        """
        INSERT INTO runs (
            id, bead_id, agent, machine, project, repo, terminal, lead_addr,
            status, is_temp, harness, bypass_permissions, groups_json,
            started_at, ended_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            run_id,
            bead_id,
            agent,
            machine,
            "proj-a",
            "/repo",
            terminal,
            f"{machine}/t99",
            status,
            0,
            harness,
            None,
            None,
            started_at,
            ended_at,
            ended_at or started_at,
        ),
    )


def _insert_message(
    conn: sqlite3.Connection,
    *,
    msg_id: str,
    from_addr: str,
    to_addr: str,
    body: str,
    status: str,
    created_at: str,
    delivered_at: str | None = None,
    bead_id: str = "",
    run_id: str = "",
) -> None:
    conn.execute(
        """
        INSERT INTO messages (
            id, from_addr, to_addr, bead_id, run_id, kind, mode, body,
            created_at, status, delivered_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            msg_id,
            from_addr,
            to_addr,
            bead_id,
            run_id,
            "request",
            "send",
            body,
            created_at,
            status,
            delivered_at,
        ),
    )


def _insert_lease(
    conn: sqlite3.Connection,
    *,
    bead_id: str,
    agent: str,
    run_id: str,
    machine: str,
    terminal: str,
    status: str,
    ts: str,
    released_at: str | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO bead_leases (
            bead_id, agent, run_id, machine, terminal, lease_sec, status,
            released_at, release_reason, heartbeat, expires_at, acquired_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            bead_id,
            agent,
            run_id,
            machine,
            terminal,
            300.0,
            status,
            released_at,
            "done" if status == "released" else "",
            ts,
            ts,
            ts,
            released_at or ts,
        ),
    )


def _insert_proposal(
    conn: sqlite3.Connection,
    *,
    proposal_id: str,
    status: str,
    bead_id: str,
    run_id: str,
    payload_json: str,
    created_at: str,
    decided_at: str | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO copilot_proposals (
            id, kind, status, project, bead_id, run_id, agent, title, summary,
            recommended_action, payload_json, created_at, decided_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            proposal_id,
            "triage",
            status,
            "proj-a",
            bead_id,
            run_id,
            "big-agent",
            f"Proposal {proposal_id}",
            f"Summary {proposal_id}",
            "info",
            payload_json,
            created_at,
            decided_at,
            decided_at or created_at,
        ),
    )


def test_healthz_advertises_snapshot_hot_feature(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "healthz_hot.db",
        hub_token=HUB_TOKEN,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    with _asgi_client(app) as client:
        resp = client.get("/healthz", headers=_auth_headers())
        assert resp.status_code == 200
        assert "snapshot_hot" in resp.json()["features"]


def test_hot_snapshot_distinct_etag_cache_isolation_and_legacy_parity(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "hot_etag.db",
        hub_token=HUB_TOKEN,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    with _asgi_client(app) as client:
        full_resp = client.get(
            "/snapshot",
            headers={**_auth_headers(), "Accept-Encoding": "gzip"},
        )
        assert full_resp.status_code == 200
        full_data = full_resp.json()
        rev = full_data["revision"]
        full_etag = full_resp.headers["etag"]
        assert full_etag == f'W/"rev-{rev}"'
        for key in ("runs", "assignments", "run_events", "messages", "notes", "leases", "copilot_proposals", "agents"):
            assert key in full_data
        full_cache_copy = dict(app.state.ctx._snapshot_gz_cache)
        full_gz_ref = full_cache_copy.get("gz")

        hot_resp = client.get(
            "/snapshot?view=hot",
            headers={**_auth_headers(), "Accept-Encoding": "gzip"},
        )
        assert hot_resp.status_code == 200
        hot_etag = hot_resp.headers["etag"]
        assert hot_etag == f'W/"hot-rev-{rev}"'
        hot_data = hot_resp.json()
        assert hot_data["snapshot_mode"] == "hot"
        assert isinstance(hot_data["truncated"], dict)
        assert isinstance(hot_data["ack_watermarks"], dict)
        assert isinstance(hot_data["ack_watermarks"]["working_osc_by_term"], dict)
        assert isinstance(hot_data["ack_watermarks"]["posted_by_from"], dict)

        # Hot view must not overwrite full snapshot's shared gzip cache.
        assert app.state.ctx._snapshot_gz_cache == full_cache_copy
        if full_gz_ref is not None:
            assert app.state.ctx._snapshot_gz_cache["gz"] is full_gz_ref

        # Matching hot ETag yields 304.
        hot_304 = client.get(
            "/snapshot?view=hot",
            headers={**_auth_headers(), "If-None-Match": hot_etag, "Accept-Encoding": "gzip"},
        )
        assert hot_304.status_code == 304
        assert hot_304.content == b""
        assert hot_304.headers.get("etag") == hot_etag
        assert "Accept-Encoding" in str(hot_304.headers.get("vary") or "")

        # Cross-view ETag reuse must never collide with a 304.
        cross_hot = client.get(
            "/snapshot?view=hot",
            headers={**_auth_headers(), "If-None-Match": full_etag},
        )
        assert cross_hot.status_code == 200
        assert cross_hot.headers["etag"] == hot_etag
        assert cross_hot.json()["snapshot_mode"] == "hot"

        cross_full = client.get(
            "/snapshot",
            headers={**_auth_headers(), "If-None-Match": hot_etag},
        )
        assert cross_full.status_code == 200
        assert cross_full.headers["etag"] == full_etag


def test_hot_snapshot_bounded_under_large_history_scale(tmp_path: Path) -> None:
    agents_dir = tmp_path / "agents"
    teams_dir = tmp_path / "teams"
    agents_dir.mkdir()
    teams_dir.mkdir()

    agent_body = "Agent instruction block.\n" * 260
    assert len(agent_body.encode("utf-8")) > 6000
    (agents_dir / "big-agent.md").write_text(
        "\n".join(
            [
                "---",
                "slug: big-agent",
                "name: Big Agent",
                "harness: claude",
                "model: sonnet",
                "role: Builder",
                f"role_definition: {'R' * 600}",
                f"custom_instructions: {'C' * 600}",
                "extra_args:",
                "  - --verbose",
                "---",
                agent_body,
            ]
        ),
        encoding="utf-8",
    )

    closed_bead_ids = [f"bd-closed-{i}" for i in range(500)]
    open_bead_ids = ["bd-open-0", "bd-open-1", "bd-open-2", "bd-ip-0", "bd-ip-1"]
    issues = [
        {
            "id": bid,
            "title": f"Closed issue {bid} " + ("detail " * 8),
            "status": "closed",
            "assignee": "big-agent",
            "labels": ["done"],
        }
        for bid in closed_bead_ids
    ] + [
        {"id": "bd-open-0", "title": "Open zero", "status": "open", "assignee": "", "labels": []},
        {"id": "bd-open-1", "title": "Open one", "status": "open", "assignee": "", "labels": []},
        {"id": "bd-open-2", "title": "Open two", "status": "open", "assignee": "", "labels": []},
        {"id": "bd-ip-0", "title": "In progress zero", "status": "in_progress", "assignee": "big-agent", "labels": []},
        {"id": "bd-ip-1", "title": "In progress one", "status": "in_progress", "assignee": "big-agent", "labels": []},
    ]
    bd = _RecordingBd(issues)

    app = create_app(
        db_path=tmp_path / "hot_scale.db",
        hub_token=HUB_TOKEN,
        hub_machine="dev-host-1",
        agents_dir=agents_dir,
        teams_dir=teams_dir,
        bd_client=bd,
        start_scheduler=False,
    )
    store: HubStore = app.state.store
    base = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)

    running_ids = ["run-active-0", "run-active-1", "run-active-2"]
    closed_exited_ids: set[str] = set()
    queued_msg_ids = ["msg-queued-0", "msg-queued-1"]

    with store._tx() as conn:
        # 3 running runs on distinct active beads (no harness so enrich_runs_effective_permissions applies).
        for idx, (rid, bid) in enumerate(zip(running_ids, ("bd-ip-0", "bd-ip-1", "bd-open-0"), strict=True)):
            _insert_run(
                conn,
                run_id=rid,
                bead_id=bid,
                agent="big-agent",
                machine="dev-host-1",
                terminal=f"dev-host-1/t{idx + 1}",
                status="running",
                started_at=_iso(base + timedelta(minutes=idx)),
            )

        # 100 exited_unreported runs on closed beads with newer timestamps than completed runs.
        for idx in range(100):
            rid = f"run-closed-exit-{idx}"
            closed_exited_ids.add(rid)
            _insert_run(
                conn,
                run_id=rid,
                bead_id=closed_bead_ids[idx],
                agent="big-agent",
                machine="dev-host-1",
                terminal=f"dev-host-1/tc{idx}",
                status="exited_unreported",
                started_at=_iso(base - timedelta(minutes=10 + idx)),
                ended_at=_iso(base - timedelta(minutes=9 + idx)),
                harness="claude",
            )

        # 20 exited_unreported runs on open beads.
        for idx in range(20):
            _insert_run(
                conn,
                run_id=f"run-open-exit-{idx}",
                bead_id=open_bead_ids[idx % len(open_bead_ids)],
                agent="big-agent",
                machine="dev-host-1",
                terminal=f"dev-host-1/to{idx}",
                status="exited_unreported",
                started_at=_iso(base - timedelta(hours=3, minutes=idx)),
                ended_at=_iso(base - timedelta(hours=2, minutes=idx)),
                harness="claude",
            )

        # 60 completed runs.
        for idx in range(60):
            _insert_run(
                conn,
                run_id=f"run-done-{idx}",
                bead_id=closed_bead_ids[100 + idx],
                agent="big-agent",
                machine="dev-host-1",
                terminal=f"dev-host-1/td{idx}",
                status="completed",
                started_at=_iso(base - timedelta(hours=6, minutes=idx)),
                ended_at=_iso(base - timedelta(hours=5, minutes=idx)),
                harness="claude",
            )

        # 100 delivered messages (4 KB each) + 2 queued messages.
        four_kb = "M" * 4096
        for idx in range(100):
            ts = _iso(base - timedelta(minutes=idx + 1))
            _insert_message(
                conn,
                msg_id=f"msg-deliv-{idx}",
                from_addr="dev-host-1/t99",
                to_addr="dev-host-1/t1",
                body=four_kb,
                status="delivered",
                created_at=ts,
                delivered_at=ts,
            )
        for idx, mid in enumerate(queued_msg_ids):
            _insert_message(
                conn,
                msg_id=mid,
                from_addr="dev-host-1/t99",
                to_addr="dev-host-1/t1",
                body=f"queued-body-{idx}",
                status="queued",
                created_at=_iso(base - timedelta(days=2, minutes=idx)),
            )

        # 80 run_events including working run.osc_status and message.posted watermarks.
        osc_old_ts = "2026-06-01T10:00:00+00:00"
        osc_latest_working_ts = "2026-06-01T10:05:00+00:00"
        osc_newer_idle_ts = "2026-06-01T10:10:00+00:00"
        posted_old_ts = "2026-06-01T11:00:00+00:00"
        posted_latest_ts = "2026-06-01T11:07:00+00:00"

        for ts, to_status, turn in (
            (osc_old_ts, "working", 1),
            (osc_latest_working_ts, "working", 2),
            (osc_newer_idle_ts, "idle", 3),
        ):
            conn.execute(
                "INSERT INTO run_events (run_id, ts, kind, payload) VALUES (?, ?, ?, ?)",
                (
                    running_ids[0],
                    ts,
                    "run.osc_status",
                    json.dumps({"from_osc_status": "idle", "to_osc_status": to_status, "turn": turn}),
                ),
            )
        for ts, mid in ((posted_old_ts, "m-old"), (posted_latest_ts, "m-new")):
            conn.execute(
                "INSERT INTO run_events (run_id, ts, kind, payload) VALUES (?, ?, ?, ?)",
                (
                    running_ids[0],
                    ts,
                    "message.posted",
                    json.dumps(
                        {
                            "message_id": mid,
                            "from_addr": "dev-host-1/t1",
                            "to_addr": "dev-host-1/t99",
                            "kind": "request",
                            "status": "delivered",
                        }
                    ),
                ),
            )
        for idx in range(75):
            conn.execute(
                "INSERT INTO run_events (run_id, ts, kind, payload) VALUES (?, ?, ?, ?)",
                (
                    running_ids[0],
                    _iso(base - timedelta(hours=10, minutes=idx)),
                    "run.started",
                    json.dumps({"seq": idx}),
                ),
            )

        # 60 notes with 2 KB bodies.
        two_kb = "N" * 2048
        for idx in range(60):
            conn.execute(
                """
                INSERT INTO notes (
                    id, agent, kind, title, body, bead_id,
                    contains_untrusted, untrusted_sources_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"note-{idx}",
                    "big-agent",
                    "note",
                    f"Note {idx}",
                    two_kb,
                    open_bead_ids[0],
                    0,
                    "[]",
                    _iso(base - timedelta(minutes=idx)),
                ),
            )

        # 40 released bead_leases + 1 active lease.
        for idx in range(40):
            ts = _iso(base - timedelta(hours=1, minutes=idx))
            _insert_lease(
                conn,
                bead_id=closed_bead_ids[idx],
                agent="big-agent",
                run_id=f"run-closed-exit-{idx}",
                machine="dev-host-1",
                terminal=f"dev-host-1/tc{idx}",
                status="released",
                ts=ts,
                released_at=ts,
            )
        _insert_lease(
            conn,
            bead_id="bd-ip-0",
            agent="big-agent",
            run_id=running_ids[0],
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            status="active",
            ts=_iso(base),
        )

        # 30 approved copilot_proposals with 4 KB payloads + 1 pending proposal.
        big_payload = json.dumps({"detail": "P" * 4096})
        for idx in range(30):
            ts = _iso(base - timedelta(hours=2, minutes=idx))
            _insert_proposal(
                conn,
                proposal_id=f"prop-approved-{idx}",
                status="approved",
                bead_id=closed_bead_ids[idx],
                run_id=f"run-done-{idx}",
                payload_json=big_payload,
                created_at=ts,
                decided_at=ts,
            )
        _insert_proposal(
            conn,
            proposal_id="prop-pending-0",
            status="pending",
            bead_id="bd-ip-0",
            run_id=running_ids[0],
            payload_json=json.dumps({"action": "review"}),
            created_at=_iso(base - timedelta(days=1)),
        )

    with _asgi_client(app) as client:
        resp = client.get(
            "/snapshot?view=hot",
            headers={**_auth_headers(), "Accept-Encoding": "identity"},
        )
        assert resp.status_code == 200
        assert len(resp.content) <= 256_000

        data = resp.json()
        assert data["snapshot_mode"] == "hot"

        # Assignments contain only the 5 non-closed beads with at most 18 UI-consumed fields.
        assignments = data["assignments"]
        assert {row["bead_id"] for row in assignments} == set(open_bead_ids)
        assert len(assignments) == 5
        for row in assignments:
            assert len(row) <= 18

        # Runs keep all 3 running runs (with effective_permissions), drop closed-bead exited_unreported,
        # and cap terminal finished runs at <= 20.
        runs_by_id = {r["id"]: r for r in data["runs"]}
        for rid in running_ids:
            assert rid in runs_by_id
            assert isinstance(runs_by_id[rid].get("effective_permissions"), dict)
            assert runs_by_id[rid]["effective_permissions"]
        assert closed_exited_ids.isdisjoint(runs_by_id.keys())
        finished_runs = [r for r in data["runs"] if r.get("status") in ("completed", "aborted", "stopped_by_lead")]
        assert len(finished_runs) <= 20

        # Agent profile is summarized without heavy markdown/prompt fields.
        assert len(data["agents"]) == 1
        agent = data["agents"][0]
        assert agent["summarized"] is True
        assert isinstance(agent.get("content_hash"), str) and agent["content_hash"].strip()
        assert agent["slug"] == "big-agent"
        assert agent["harness"] == "claude"
        assert isinstance(agent.get("effective_permissions"), dict) and agent["effective_permissions"]
        for omitted in ("markdown", "body", "role_definition", "custom_instructions", "extra_args"):
            assert omitted not in agent

        # run_events are omitted and replaced by ack_watermarks capturing the latest matching timestamps.
        assert data["run_events"] == []
        watermarks = data["ack_watermarks"]
        assert watermarks["working_osc_by_term"].get("dev-host-1/t1") == osc_latest_working_ts
        assert watermarks["posted_by_from"].get("dev-host-1/t1") == posted_latest_ts

        # Leases and copilot proposals retain only active/pending records.
        assert [lease["bead_id"] for lease in data["leases"]] == ["bd-ip-0"]
        assert data["leases"][0]["status"] == "active"
        assert [prop["id"] for prop in data["copilot_proposals"]] == ["prop-pending-0"]
        assert data["copilot_proposals"][0]["status"] == "pending"

        # Messages retain all queued items and cap delivered body previews.
        msgs_by_id = {m["id"]: m for m in data["messages"]}
        for mid in queued_msg_ids:
            assert mid in msgs_by_id
        delivered_msgs = [m for m in data["messages"] if m.get("status") == "delivered"]
        for msg in delivered_msgs:
            assert len(str(msg.get("body") or "")) <= 1000

        # Notes are capped at <= 30 with summarized=True and preview <= 400 chars.
        notes = data["notes"]
        assert 0 < len(notes) <= 30
        for note in notes:
            assert note.get("summarized") is True
            preview = note.get("body_preview") if "body_preview" in note else note.get("body")
            assert isinstance(preview, str)
            assert len(preview) <= 400
            if "body" in note:
                assert len(str(note["body"])) <= 400

        # Truncated flags accurately mark truncated domains as truthy.
        truncated = data["truncated"]
        assert isinstance(truncated, dict)
        for domain in ("runs", "messages", "notes", "leases", "copilot_proposals", "run_events"):
            assert truncated.get(domain), f"expected truncated[{domain!r}] to be truthy, got {truncated!r}"


def test_prune_terminal_history_deletes_old_terminal_rows_preserves_active_and_no_rev_bump(tmp_path: Path) -> None:
    from herdr_team.hub._retention import prune_terminal_history

    store = HubStore(tmp_path / "retention.db")
    try:
        now = datetime.now(UTC)
        old_ts = _iso(now - timedelta(days=45))
        recent_ts = _iso(now - timedelta(days=1))

        old_event_ids: list[int] = []
        recent_event_ids: list[int] = []

        with store._tx() as conn:
            # Active/pending rows that are 45 days old must NEVER be deleted.
            _insert_run(
                conn,
                run_id="run-old-active",
                bead_id="bd-active",
                agent="coder",
                machine="dev-host-1",
                terminal="dev-host-1/t1",
                status="running",
                started_at=old_ts,
            )
            _insert_message(
                conn,
                msg_id="msg-old-queued",
                from_addr="dev-host-1/t99",
                to_addr="dev-host-1/t1",
                body="still queued",
                status="queued",
                created_at=old_ts,
            )
            _insert_lease(
                conn,
                bead_id="bd-active",
                agent="coder",
                run_id="run-old-active",
                machine="dev-host-1",
                terminal="dev-host-1/t1",
                status="active",
                ts=old_ts,
            )
            _insert_proposal(
                conn,
                proposal_id="prop-old-pending",
                status="pending",
                bead_id="bd-active",
                run_id="run-old-active",
                payload_json="{}",
                created_at=old_ts,
            )

            # 6 old + 2 recent terminal rows per table.
            for idx in range(6):
                cur = conn.execute(
                    "INSERT INTO run_events (run_id, ts, kind, payload) VALUES (?, ?, ?, ?)",
                    ("run-old-term", old_ts, "run.completed", json.dumps({"idx": idx})),
                )
                old_event_ids.append(int(cur.lastrowid or 0))
                _insert_message(
                    conn,
                    msg_id=f"msg-old-deliv-{idx}",
                    from_addr="dev-host-1/t99",
                    to_addr="dev-host-1/t1",
                    body="old delivered",
                    status="delivered",
                    created_at=old_ts,
                    delivered_at=old_ts,
                )
                _insert_lease(
                    conn,
                    bead_id=f"bd-old-rel-{idx}",
                    agent="coder",
                    run_id=f"run-old-rel-{idx}",
                    machine="dev-host-1",
                    terminal=f"dev-host-1/tr{idx}",
                    status="released",
                    ts=old_ts,
                    released_at=old_ts,
                )
                _insert_proposal(
                    conn,
                    proposal_id=f"prop-old-app-{idx}",
                    status="approved",
                    bead_id=f"bd-old-rel-{idx}",
                    run_id=f"run-old-rel-{idx}",
                    payload_json="{}",
                    created_at=old_ts,
                    decided_at=old_ts,
                )

            for idx in range(2):
                cur = conn.execute(
                    "INSERT INTO run_events (run_id, ts, kind, payload) VALUES (?, ?, ?, ?)",
                    ("run-recent-term", recent_ts, "run.completed", json.dumps({"idx": idx})),
                )
                recent_event_ids.append(int(cur.lastrowid or 0))
                _insert_message(
                    conn,
                    msg_id=f"msg-recent-deliv-{idx}",
                    from_addr="dev-host-1/t99",
                    to_addr="dev-host-1/t1",
                    body="recent delivered",
                    status="delivered",
                    created_at=recent_ts,
                    delivered_at=recent_ts,
                )
                _insert_lease(
                    conn,
                    bead_id=f"bd-recent-rel-{idx}",
                    agent="coder",
                    run_id=f"run-recent-rel-{idx}",
                    machine="dev-host-1",
                    terminal=f"dev-host-1/tn{idx}",
                    status="released",
                    ts=recent_ts,
                    released_at=recent_ts,
                )
                _insert_proposal(
                    conn,
                    proposal_id=f"prop-recent-app-{idx}",
                    status="approved",
                    bead_id=f"bd-recent-rel-{idx}",
                    run_id=f"run-recent-rel-{idx}",
                    payload_json="{}",
                    created_at=recent_ts,
                    decided_at=recent_ts,
                )

        rev_before = store.revision
        deleted = prune_terminal_history(store, max_age_days=30, keep_recent_per_table=2)
        assert store.revision == rev_before

        assert isinstance(deleted, dict)
        for table in ("run_events", "messages", "bead_leases", "copilot_proposals"):
            assert int(deleted.get(table, 0)) > 0

        with store.db.lock:
            conn = store.db.conn
            rem_events = {int(r[0]) for r in conn.execute("SELECT id FROM run_events").fetchall()}
            assert rem_events == set(recent_event_ids)
            assert set(old_event_ids).isdisjoint(rem_events)

            rem_msgs = {str(r[0]) for r in conn.execute("SELECT id FROM messages").fetchall()}
            assert rem_msgs == {"msg-old-queued", "msg-recent-deliv-0", "msg-recent-deliv-1"}

            rem_leases = {str(r[0]) for r in conn.execute("SELECT bead_id FROM bead_leases").fetchall()}
            assert rem_leases == {"bd-active", "bd-recent-rel-0", "bd-recent-rel-1"}

            rem_props = {str(r[0]) for r in conn.execute("SELECT id FROM copilot_proposals").fetchall()}
            assert rem_props == {"prop-old-pending", "prop-recent-app-0", "prop-recent-app-1"}

            rem_runs = {str(r[0]) for r in conn.execute("SELECT id FROM runs").fetchall()}
            assert "run-old-active" in rem_runs
    finally:
        store.close()
