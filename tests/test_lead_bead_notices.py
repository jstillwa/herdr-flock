"""Tests for project lead bead change/comment notifications and 60s batching."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from herdr_team.hub import migrations
from herdr_team.hub.delivery import deliver_queued_messages_once
from herdr_team.hub.reconciler import reconcile_once
from herdr_team.hub.store_core import HubStore
from herdr_team.hub_client import HubClient
from herdr_team.hub_server import create_app
from tests._asgi import SyncASGITransport
from tests._hc_fixtures import RealisticHcRunner, realistic_snapshot
from tests._hub_fixtures import HUB_TOKEN


class _FakeBdFeed:
    """In-memory bd serve fake supporting list_issues, query_issues, and get_issue(include_comments=True)."""

    def __init__(self, initial_issues: list[dict[str, Any]] | None = None) -> None:
        self._issues: dict[str, dict[str, Any]] = {}
        self._comments: dict[str, list[dict[str, Any]]] = {}
        self._seq = 0
        self.list_calls: list[dict[str, Any]] = []
        self.query_calls: list[dict[str, Any]] = []
        self.get_issue_calls: list[str] = []
        for issue in initial_issues or []:
            self.upsert_issue(issue)

    def upsert_issue(self, issue: dict[str, Any]) -> dict[str, Any]:
        bid = str(issue["id"])
        comments = [dict(c) for c in (issue.get("comments") or [])]
        if comments:
            self._comments[bid] = comments
        else:
            self._comments.setdefault(bid, [])
        stored = {k: v for k, v in issue.items() if k != "comments"}
        stored.setdefault("title", bid)
        stored.setdefault("status", "open")
        stored.setdefault("priority", 2)
        stored.setdefault("assignee", "")
        stored.setdefault("labels", [])
        stored.setdefault("parent", "")
        stored.setdefault("updated_at", "2026-12-04T00:00:00Z")
        stored["comment_count"] = max(int(stored.get("comment_count") or 0), len(self._comments[bid]))
        self._issues[bid] = stored
        return dict(stored)

    def add_comment(self, bead_id: str, text: str, *, author: str = "human", created_at: str = "") -> dict[str, Any]:
        self._seq += 1
        cid = f"cmt-{self._seq}"
        ts = created_at or f"2026-12-04T00:01:{self._seq:02d}Z"
        entry = {
            "id": cid,
            "issue_id": bead_id,
            "author": author,
            "text": text,
            "created_at": ts,
        }
        self._comments.setdefault(bead_id, []).append(entry)
        self._issues[bead_id]["comment_count"] = len(self._comments[bead_id])
        self._issues[bead_id]["updated_at"] = ts
        return dict(entry)

    def update_issue(self, bead_id: str, **fields: Any) -> dict[str, Any]:
        self._seq += 1
        issue = self._issues[bead_id]
        for k, v in fields.items():
            issue[k] = v
        issue["updated_at"] = fields.get("updated_at") or f"2026-12-04T00:02:{self._seq:02d}Z"
        return dict(issue)

    def list_issues(self, **kwargs: Any) -> list[dict[str, Any]]:
        self.list_calls.append(dict(kwargs))
        return [{**dict(issue), "labels": list(issue.get("labels") or [])} for issue in self._issues.values()]

    def query_issues(self, query: str, **kwargs: Any) -> list[dict[str, Any]]:
        self.query_calls.append({"query": query, **kwargs})
        if query.startswith("updated>="):
            cursor = query[len("updated>=") :].strip()
            return [
                {**dict(issue), "labels": list(issue.get("labels") or [])}
                for issue in self._issues.values()
                if str(issue.get("updated_at") or "") >= cursor
            ]
        return [{**dict(issue), "labels": list(issue.get("labels") or [])} for issue in self._issues.values()]

    def get_issue(self, bead_id: str, include_comments: bool = True, **_: Any) -> dict[str, Any]:
        self.get_issue_calls.append(bead_id)
        issue = dict(self._issues[bead_id])
        issue["labels"] = list(issue.get("labels") or [])
        if include_comments:
            issue["comments"] = [dict(c) for c in self._comments.get(bead_id, [])]
        return issue


def _setup_lead_run(
    store: HubStore,
    *,
    agent: str,
    terminal: str,
    project: str,
    is_temp: bool = False,
    bead_id: str = "",
    lead_addr: str = "",
    machine: str = "dev-host-1",
) -> dict[str, Any]:
    _, run = store.create_run_intent(
        bead_id=bead_id,
        agent=agent,
        machine=machine,
        project=project,
        terminal=terminal,
        lead_addr=lead_addr,
        is_temp=is_temp,
    )
    updated = store.update_run(run["id"], {"status": "running"})
    assert updated is not None
    return updated


def _make_snapshot(terminals: list[dict[str, Any]], *, machine: str = "dev-host-1") -> dict[str, Any]:
    return realistic_snapshot(
        terminals,
        machines=[{"name": machine, "state": "connected"}],
    )


def test_cold_start_baseline_seeds_fingerprints_without_notifying_history(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "cold_start.db")
    try:
        lead_run = _setup_lead_run(store, agent="planner", terminal="dev-host-1/t0", project="proj-a")
        snapshot = _make_snapshot(
            [
                {
                    "address": "dev-host-1/t0",
                    "state": "live",
                    "status": "idle",
                    "labels": {"team.run": lead_run["id"], "team.lead": "1", "team.agent": "planner"},
                }
            ]
        )
        bd = _FakeBdFeed(
            [
                {
                    "id": "herdr-h.1",
                    "title": "Historical review bead",
                    "status": "in_progress",
                    "labels": ["project:proj-a", "stage:review"],
                    "assignee": "coder",
                    "priority": 1,
                    "updated_at": "2026-12-03T12:00:00Z",
                    "comments": [{"id": "old-1", "author": "human", "text": "Old human comment"}],
                },
                {
                    "id": "herdr-h.2",
                    "title": "Historical closed child",
                    "status": "closed",
                    "labels": ["project:proj-a"],
                    "parent": "herdr-h.1",
                    "updated_at": "2026-12-03T13:00:00Z",
                },
            ]
        )

        t0 = datetime(2026, 12, 4, 0, 0, 0, tzinfo=UTC)
        r0 = reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0)
        assert r0["bead_notices"] == []
        assert store.list_messages() == []
        cursor_state, fps = store.get_bead_watch_state()
        assert cursor_state["initialized"] is True
        assert cursor_state["cursor_updated_at"] == "2026-12-03T13:00:00Z"
        assert set(fps.keys()) == {"herdr-h.1", "herdr-h.2"}

        # Advancing past 30s and 60s with no new changes emits zero notices
        reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=35))
        reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=100))
        assert store.list_messages() == []
    finally:
        store.close()


def test_steady_state_tick_makes_one_small_query_and_respects_30s_interval(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "steady_state.db")
    try:
        lead_run = _setup_lead_run(store, agent="planner", terminal="dev-host-1/t0", project="proj-a")
        snapshot = _make_snapshot(
            [
                {
                    "address": "dev-host-1/t0",
                    "state": "live",
                    "status": "idle",
                    "labels": {"team.run": lead_run["id"], "team.lead": "1", "team.agent": "planner"},
                }
            ]
        )
        bd = _FakeBdFeed(
            [
                {
                    "id": f"herdr-s.{i}",
                    "title": f"Bead {i}",
                    "status": "open",
                    "labels": ["project:proj-a"],
                    "updated_at": f"2026-12-04T00:00:{i:02d}Z",
                }
                for i in range(1, 6)
            ]
        )

        t0 = datetime(2026, 12, 4, 1, 0, 0, tzinfo=UTC)
        # Initial baseline seeds via list_issues once
        reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0)
        assert len(bd.list_calls) == 1
        assert len(bd.query_calls) == 0
        assert len(bd.get_issue_calls) == 0

        bd.list_calls.clear()
        bd.query_calls.clear()

        # Sub-30s tick makes ZERO bd calls
        reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=10))
        assert bd.list_calls == []
        assert bd.query_calls == []
        assert bd.get_issue_calls == []

        # Steady-state tick at +30s makes ONE small incremental query_issues call and ZERO list/get_issue calls
        reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=30))
        assert bd.list_calls == []
        assert len(bd.query_calls) == 1
        assert bd.query_calls[0]["query"] == "updated>=2026-12-04T00:00:05Z"
        assert bd.get_issue_calls == []
        assert store.list_messages() == []
    finally:
        store.close()


def test_human_comment_notifies_project_lead_and_queues_while_busy(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "human_notice.db")
    try:
        lead_run = _setup_lead_run(store, agent="planner", terminal="dev-host-1/t0", project="proj-a")
        other_run = _setup_lead_run(store, agent="other-lead", terminal="dev-host-1/t1", project="proj-b")
        worker_persist = _setup_lead_run(
            store,
            agent="coder",
            terminal="dev-host-1/t2",
            project="proj-a",
            is_temp=False,
            lead_addr="dev-host-1/t0",
        )

        snapshot = _make_snapshot(
            [
                {
                    "address": "dev-host-1/t0",
                    "state": "live",
                    "status": "working",
                    "labels": {"team.run": lead_run["id"], "team.lead": "1", "team.agent": "planner"},
                },
                {
                    "address": "dev-host-1/t1",
                    "state": "live",
                    "status": "idle",
                    "labels": {"team.run": other_run["id"], "team.lead": "1", "team.agent": "other-lead"},
                },
                {
                    "address": "dev-host-1/t2",
                    "state": "live",
                    "status": "idle",
                    "labels": {"team.run": worker_persist["id"], "team.persistent": "1", "team.agent": "coder"},
                },
            ]
        )

        bd = _FakeBdFeed(
            [
                {
                    "id": "herdr-a.1",
                    "title": "Fix auth flow",
                    "status": "in_progress",
                    "labels": ["project:proj-a"],
                    "assignee": "coder",
                    "priority": 2,
                    "comments": [{"id": "c0", "author": "human", "text": "Historical comment"}],
                }
            ]
        )

        t0 = datetime(2026, 12, 4, 1, 0, 0, tzinfo=UTC)
        # Tick 1: cold-start baseline emits zero notices
        r0 = reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0)
        assert r0["bead_notices"] == []
        assert store.list_messages() == []

        # Human adds a 240-char comment
        long_text = "A" * 200 + "TAIL_SHOULD_TRUNCATE"
        bd.add_comment("herdr-a.1", long_text, author="human")

        # Tick 2 at t0+30s polls and buffers event in ~60s batch window
        r1 = reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=30))
        assert r1["bead_notices"] == []
        assert store.list_messages() == []

        # Tick 3 at t0+90s flushes one queued kind=note message only to proj-a's lead
        r2 = reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=90))
        assert len(r2["bead_notices"]) == 1
        assert r2["bead_notices"][0]["lead_addr"] == "dev-host-1/t0"

        msgs = store.list_messages()
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg["kind"] == "note"
        assert msg["status"] == "queued"
        assert msg["to_addr"] == "dev-host-1/t0"
        assert msg["to_agent"] == "planner"
        assert msg["bead_id"] == "herdr-a.1"
        assert msg["project"] == "proj-a"
        assert msg["body"].startswith("[kind=note: terminal, do not reply with ack]")
        assert "herdr-a.1 Fix auth flow: +1 comment (by human)" in msg["body"]
        assert ("A" * 200) in msg["body"]
        assert "TAIL_SHOULD_TRUNCATE" not in msg["body"]

        # While lead t0 is working, delivery keeps it queued; once idle, it delivers
        sent: list[tuple[str, str]] = []
        d1 = deliver_queued_messages_once(
            store,
            snapshot,
            hc_sender=lambda a, b: (sent.append((a, b)), (True, {"ok": True}))[1],
            hub_machine="dev-host-1",
        )
        assert d1["delivered"] == []
        assert store.get_message(msg["id"])["status"] == "queued"

        snapshot["terminals"][0]["status"] = "idle"
        d2 = deliver_queued_messages_once(
            store,
            snapshot,
            hc_sender=lambda a, b: (sent.append((a, b)), (True, {"ok": True}))[1],
            hub_machine="dev-host-1",
        )
        assert [m["id"] for m in d2["delivered"]] == [msg["id"]]
        assert sent == [("t0", msg["body"])]
    finally:
        store.close()


def test_lead_own_comment_and_automated_comments_are_suppressed(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "suppress.db")
    try:
        lead_a = _setup_lead_run(store, agent="lead-alpha", terminal="dev-host-1/t0", project="proj-a")
        lead_b = _setup_lead_run(store, agent="lead-beta", terminal="dev-host-1/t1", project="proj-a")
        snapshot = _make_snapshot(
            [
                {
                    "address": "dev-host-1/t0",
                    "name": "lead-alpha-term",
                    "state": "live",
                    "status": "idle",
                    "labels": {"team.run": lead_a["id"], "team.lead": "1", "team.agent": "lead-alpha"},
                },
                {
                    "address": "dev-host-1/t1",
                    "name": "lead-beta-term",
                    "state": "live",
                    "status": "idle",
                    "labels": {"team.run": lead_b["id"], "team.lead": "1", "team.agent": "lead-beta"},
                },
            ]
        )
        bd = _FakeBdFeed(
            [
                {
                    "id": "herdr-a.2",
                    "title": "Suppress noise",
                    "status": "in_progress",
                    "labels": ["project:proj-a"],
                }
            ]
        )

        t0 = datetime(2026, 12, 4, 2, 0, 0, tzinfo=UTC)
        reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0)

        # Automated hub comments produce zero notices for either lead
        automated_samples = [
            ("team-cli", "Merged to integration at abc123def456."),
            ("merge_queue", "Merged bead/herdr-a.2 -> main at abc123def456 via merge queue."),
            ("watchdog", "Merge queue bounced during verifying (verification_failed): pytest exited 1"),
            ("herdr-team", "Worker terminal dev-host-1/t9 exited (code 137) without calling team complete."),
            ("herdr-team", "Ownership lease expired for coder (run-1); bead freed automatically."),
            ("team-cli", "[Question q-123] Which library should we use?"),
            ("team-cli", "[Answer q-123] Use pytest"),
            ("herdr-team", "Handoff: completed with outcome=review"),
            ("herdr-team", "Verification command 'pytest -q' failed (exit_code=1); outcome 'done' landed in 'review'."),
            ("herdr-team", "Repo knowledge committed on main: .agent/project/REF.md"),
        ]
        for auth, txt in automated_samples:
            bd.add_comment("herdr-a.2", txt, author=auth)

        reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=30))
        reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=95))
        assert store.list_messages() == []

        # Lead A comments as agent slug -> Lead A gets none, Lead B gets 1 notice
        bd.add_comment("herdr-a.2", "I pushed a review checklist", author="lead-alpha")
        reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=125))
        reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=190))

        msgs = store.list_messages()
        assert len(msgs) == 1
        assert msgs[0]["to_addr"] == "dev-host-1/t1"
        assert "lead-alpha" in msgs[0]["body"]

        # Lead B comments using terminal ID -> Lead B gets none, Lead A gets 1 notice
        bd.add_comment("herdr-a.2", "Acknowledged", author="t1")
        reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=220))
        reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=285))

        msgs2 = store.list_messages()
        assert len(msgs2) == 2
        newest = next(m for m in msgs2 if m["id"] != msgs[0]["id"])
        assert newest["to_addr"] == "dev-host-1/t0"
    finally:
        store.close()


def test_three_comments_and_stage_change_in_60s_coalesce_into_one_notice(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "batch.db")
    try:
        lead_run = _setup_lead_run(store, agent="planner", terminal="dev-host-1/t0", project="proj-a")
        snapshot = _make_snapshot(
            [
                {
                    "address": "dev-host-1/t0",
                    "state": "live",
                    "status": "idle",
                    "labels": {"team.run": lead_run["id"], "team.lead": "1", "team.agent": "planner"},
                }
            ]
        )
        bd = _FakeBdFeed(
            [
                {
                    "id": "herdr-x.y",
                    "title": "Add batching",
                    "status": "in_progress",
                    "labels": ["project:proj-a", "stage:review"],
                }
            ]
        )

        t0 = datetime(2026, 12, 4, 3, 0, 0, tzinfo=UTC)
        reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0)

        # Comments 1 & 2 arrive before 30s poll tick -> buffered at t0+30s
        bd.add_comment("herdr-x.y", "Please verify edge case", author="human")
        bd.add_comment("herdr-x.y", "Fixed edge case and reran tests", author="implementer")
        reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=30))
        assert store.list_messages() == []

        # Comment 3 + stage review->done arrive before 60s poll tick -> merged into same batch
        bd.add_comment("herdr-x.y", "LGTM!", author="reviewer")
        bd.update_issue("herdr-x.y", status="closed", labels=["project:proj-a"])
        reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=60))
        assert store.list_messages() == []

        # At t0+90s (60s after first event buffered at t0+30s): flushes ONE batched notice!
        res = reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=90))
        assert len(res["bead_notices"]) == 1
        msgs = store.list_messages()
        assert len(msgs) == 1
        body = msgs[0]["body"]
        assert "herdr-x.y Add batching: +3 comments (by human, implementer, reviewer), stage review->done" in body
        assert "Please verify edge case" in body
    finally:
        store.close()


def test_field_triggers_child_bead_and_non_persistent_lead_dedupe(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "triggers.db")
    try:
        # Non-persistent (--as-lead, is_temp=True) lead run matching project:proj-a AND also lead_addr on worker
        temp_lead = _setup_lead_run(
            store,
            agent="temp-lead",
            terminal="dev-host-1/t0",
            project="proj-a",
            is_temp=True,
        )
        worker_run = _setup_lead_run(
            store,
            agent="coder",
            terminal="dev-host-1/t2",
            project="proj-a",
            is_temp=True,
            bead_id="herdr-p.1",
            lead_addr="dev-host-1/t0",
        )
        # Live run on an unprojected bead whose lead_addr is t3
        unproj_lead = _setup_lead_run(store, agent="solo-lead", terminal="dev-host-1/t3", project="")
        unproj_worker = _setup_lead_run(
            store,
            agent="coder",
            terminal="dev-host-1/t4",
            project="",
            is_temp=True,
            bead_id="herdr-u.1",
            lead_addr="dev-host-1/t3",
        )
        raw_terminals = [
            {
                "address": "dev-host-1/t0",
                "state": "live",
                "status": "idle",
                "labels": {"team.run": temp_lead["id"], "team.lead": "1", "team.agent": "temp-lead"},
            },
            {
                "address": "dev-host-1/t2",
                "state": "live",
                "status": "working",
                "labels": {"team.run": worker_run["id"], "team.temp": "1", "team.agent": "coder"},
            },
            {
                "address": "dev-host-1/t3",
                "state": "live",
                "status": "idle",
                "labels": {"team.run": unproj_lead["id"], "team.lead": "1", "team.agent": "solo-lead"},
            },
            {
                "address": "dev-host-1/t4",
                "state": "live",
                "status": "working",
                "labels": {"team.run": unproj_worker["id"], "team.temp": "1", "team.agent": "coder"},
            },
        ]
        hc = RealisticHcRunner(raw_terminals, machines=[{"name": "dev-host-1", "state": "connected"}])
        snapshot = _make_snapshot(raw_terminals)

        bd = _FakeBdFeed(
            [
                {
                    "id": "herdr-p.1",
                    "title": "Project bead",
                    "status": "open",
                    "labels": ["project:proj-a"],
                    "assignee": "",
                    "priority": 2,
                },
                {
                    "id": "herdr-u.1",
                    "title": "Unprojected bead",
                    "status": "open",
                    "labels": [],
                    "assignee": "",
                    "priority": 3,
                },
            ]
        )

        t0 = datetime(2026, 12, 4, 4, 0, 0, tzinfo=UTC)
        reconcile_once(store, snapshot, bd_client=bd, hc_runner=hc, hub_machine="dev-host-1", now_ts=t0)

        # Mutate assignee, priority, status, project on herdr-p.1; create child on herdr-p.1; close herdr-u.1
        bd.update_issue("herdr-p.1", status="in_progress", assignee="coder", priority=1)
        bd.upsert_issue(
            {
                "id": "herdr-p.1.1",
                "title": "Subtask one",
                "status": "open",
                "labels": ["project:proj-a"],
                "parent": "herdr-p.1",
                "updated_at": "2026-12-04T00:02:02Z",
            }
        )
        bd.update_issue("herdr-u.1", status="closed")

        reconcile_once(
            store, snapshot, bd_client=bd, hc_runner=hc, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=30)
        )
        reconcile_once(
            store, snapshot, bd_client=bd, hc_runner=hc, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=95)
        )

        msgs = store.list_messages()
        p1_msgs = [m for m in msgs if m["bead_id"] == "herdr-p.1"]
        u1_msgs = [m for m in msgs if m["bead_id"] == "herdr-u.1"]
        assert len(p1_msgs) == 1
        assert p1_msgs[0]["to_addr"] == "dev-host-1/t0"
        body_p1 = p1_msgs[0]["body"]
        assert "status open->in_progress" in body_p1
        assert "assignee none->coder" in body_p1
        assert "P2->P1" in body_p1
        assert "new child herdr-p.1.1 (Subtask one)" in body_p1

        assert len(u1_msgs) == 1
        assert u1_msgs[0]["to_addr"] == "dev-host-1/t3"
        assert "closed (open->done)" in u1_msgs[0]["body"]

        # Test reopen and project change
        bd.update_issue("herdr-u.1", status="open", labels=["project:proj-a"])
        reconcile_once(
            store, snapshot, bd_client=bd, hc_runner=hc, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=125)
        )
        reconcile_once(
            store, snapshot, bd_client=bd, hc_runner=hc, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=190)
        )
        reopen_msgs = [m for m in store.list_messages() if m["bead_id"] == "herdr-u.1" and m["id"] != u1_msgs[0]["id"]]
        assert len(reopen_msgs) == 2
        for rm in reopen_msgs:
            assert "reopened (done->open)" in rm["body"]
            assert "project none->proj-a" in rm["body"]
    finally:
        store.close()


def test_lead_bead_notices_settings_toggle_and_migration_v33_rehearsal(tmp_path: Path) -> None:
    db_path = tmp_path / "settings_toggle.db"
    bd = _FakeBdFeed(
        [
            {
                "id": "herdr-s.1",
                "title": "Toggle test",
                "status": "open",
                "labels": ["project:proj-a"],
            }
        ]
    )
    app = create_app(
        db_path=db_path,
        hub_token=HUB_TOKEN,
        bd_client=bd,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    try:
        store: HubStore = app.state.store
        assert store.read_runtime_settings().lead_bead_notices is True

        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            s0 = hub.get_settings()
            assert s0["lead_bead_notices"] is True
            snap0 = hub.get_snapshot()
            assert snap0["settings"]["lead_bead_notices"] is True

            s1 = hub.update_settings(lead_bead_notices=False)
            assert s1["lead_bead_notices"] is False
            assert store.read_runtime_settings().lead_bead_notices is False

        lead_run = _setup_lead_run(store, agent="planner", terminal="dev-host-1/t0", project="proj-a")
        snapshot = _make_snapshot(
            [
                {
                    "address": "dev-host-1/t0",
                    "state": "live",
                    "status": "idle",
                    "labels": {"team.run": lead_run["id"], "team.lead": "1", "team.agent": "planner"},
                }
            ]
        )

        # Disabled -> zero notices
        t0 = datetime(2026, 12, 4, 5, 0, 0, tzinfo=UTC)
        reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0)
        bd.add_comment("herdr-s.1", "Should not notify while disabled", author="human")
        reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=30))
        reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=95))
        assert store.list_messages() == []
    finally:
        app.state.store.close()

    # Migration rehearsal from v32 -> v33 on a pre-v33 DB copy with existing rows
    v32_db = tmp_path / "rehearse_v32.db"
    conn = sqlite3.connect(str(v32_db))
    orig = list(migrations.MIGRATIONS)
    try:
        migrations.MIGRATIONS = [(v, fn) for v, fn in orig if v <= 32]
        assert migrations.run_migrations(conn) == 32
        conn.execute(
            """
            INSERT INTO runs (
                id, bead_id, agent, machine, project, terminal, status,
                hops, max_hops, worktree_kept, is_temp, started_at, updated_at
            ) VALUES (
                'run-existing', 'bd-1', 'planner', 'dev-host-1', 'proj-a',
                'dev-host-1/t0', 'running', 0, 20, 0, 0,
                '2026-12-04T00:00:00Z', '2026-12-04T00:00:00Z'
            )
            """
        )
        conn.commit()
    finally:
        migrations.MIGRATIONS = orig
        conn.close()

    migrated_store = HubStore(v32_db)
    try:
        ver_rows = migrated_store._conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
        assert ver_rows is not None and int(ver_rows[0]) == migrations.LATEST_SCHEMA_VERSION
        assert migrated_store.get_run("run-existing") is not None
        assert migrated_store.read_runtime_settings().lead_bead_notices is True
        cursor_state, fps = migrated_store.get_bead_watch_state()
        assert cursor_state["initialized"] is False
        assert fps == {}
    finally:
        migrated_store.close()


def test_lead_bead_notices_rejects_non_bool_in_patch_settings(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "bad_setting.db", hub_token=HUB_TOKEN, start_scheduler=False)
    transport = SyncASGITransport(app)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            with pytest.raises(Exception) as exc_info:
                hub._request("PATCH", "/settings", json_body={"lead_bead_notices": "not-a-bool"})
            assert "400" in str(exc_info.value) or getattr(exc_info.value, "status_code", 0) == 400
    finally:
        app.state.store.close()


def test_reconciler_skips_cross_project_run_lead_addr(tmp_path: Path) -> None:
    from herdr_team.hub._reconciler_bead_notices import resolve_bead_lead_targets
    from herdr_team.terminals import TerminalIndex

    store = HubStore(tmp_path / "cross_proj_lead.db")
    try:
        lead_a = _setup_lead_run(store, agent="lead-herdr", terminal="dev-host-1/t0", project="herdr-app")
        lead_b = _setup_lead_run(store, agent="lead-east", terminal="dev-host-1/t1", project="eastofwest")
        # Worker on eastofwest bead whose run.lead_addr erroneously points to herdr-app Lead
        worker_b = _setup_lead_run(
            store,
            agent="coder",
            terminal="dev-host-1/t2",
            project="eastofwest",
            is_temp=True,
            bead_id="herdr-b.1",
            lead_addr="dev-host-1/t0",
        )
        raw_terminals = [
            {
                "address": "dev-host-1/t0",
                "state": "live",
                "status": "idle",
                "labels": {"team.run": lead_a["id"], "team.lead": "1", "team.agent": "lead-herdr"},
            },
            {
                "address": "dev-host-1/t1",
                "state": "live",
                "status": "idle",
                "labels": {"team.run": lead_b["id"], "team.lead": "1", "team.agent": "lead-east"},
            },
            {
                "address": "dev-host-1/t2",
                "state": "live",
                "status": "working",
                "labels": {"team.run": worker_b["id"], "team.temp": "1", "team.agent": "coder"},
            },
        ]
        snapshot = _make_snapshot(raw_terminals)
        active_runs = store.list_runs(status="running", limit=100)
        index = TerminalIndex.from_snapshot(snapshot, active_runs=active_runs, hub_machine="dev-host-1")

        targets = resolve_bead_lead_targets(
            "herdr-b.1",
            "eastofwest",
            all_active_runs=active_runs,
            index=index,
        )
        assert [t["to_addr"] for t in targets] == ["dev-host-1/t1"]

        bd = _FakeBdFeed(
            [
                {
                    "id": "herdr-b.1",
                    "title": "East feature",
                    "status": "open",
                    "labels": ["project:eastofwest"],
                }
            ]
        )
        t0 = datetime(2026, 12, 4, 6, 0, 0, tzinfo=UTC)
        reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0)
        bd.add_comment("herdr-b.1", "Human update for eastofwest", author="human")
        reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=30))
        reconcile_once(store, snapshot, bd_client=bd, hub_machine="dev-host-1", now_ts=t0 + timedelta(seconds=95))

        msgs = store.list_messages()
        assert len(msgs) == 1
        assert msgs[0]["to_addr"] == "dev-host-1/t1"
        assert msgs[0]["project"] == "eastofwest"
    finally:
        store.close()


def test_flush_due_batches_unobserved_remote_lead_does_not_deadlock(tmp_path: Path) -> None:
    """Regression test for C-035: unobserved remote Lead batch must not self-deadlock on db.lock."""
    import threading

    from herdr_team.hub._reconciler_bead_notices import _flush_due_batches
    from herdr_team.terminals import TerminalIndex

    store = HubStore(tmp_path / "c035_deadlock.db")
    try:
        t0 = datetime(2026, 12, 4, 7, 0, 0, tzinfo=UTC)
        store.save_bead_watch_state(
            initialized=True,
            cursor_updated_at="2026-12-04T07:00:00Z",
            last_polled_at="2026-12-04T07:00:00Z",
            batch_appends=[
                {
                    "lead_addr": "remote-x/t9",
                    "to_agent": "remote-lead",
                    "bead_id": "herdr-r.1",
                    "bead_title": "Remote lead batch",
                    "project": "proj-r",
                    "events": [
                        {
                            "kind": "comment",
                            "comment_id": "c-r1",
                            "author": "human",
                            "text": "Remote check-in",
                            "is_human": True,
                        }
                    ],
                    "event_at": "2026-12-04T07:00:00Z",
                }
            ],
            synced_at="2026-12-04T07:00:00Z",
        )
        # Snapshot omits remote-x/t9 so is_lead_target_live hits _has_only_terminal_lead_runs -> store.db.lock.
        index = TerminalIndex.from_snapshot(_make_snapshot([]), hub_machine="dev-host-1")
        result_box: dict[str, Any] = {}

        def _worker() -> None:
            try:
                result_box["flushed"] = _flush_due_batches(
                    store,
                    now_dt=t0 + timedelta(seconds=120),
                    batch_window_sec=60.0,
                    index=index,
                    all_active_runs=[],
                )
            except BaseException as exc:
                result_box["error"] = exc

        thread = threading.Thread(target=_worker, daemon=True)
        thread.start()
        thread.join(timeout=3.0)
        assert not thread.is_alive(), "flush_due_bead_notice_batches deadlocked on unobserved remote Lead"
        assert "error" not in result_box, f"Unexpected error: {result_box.get('error')!r}"
        flushed = result_box["flushed"]
        assert len(flushed) == 1
        assert flushed[0]["lead_addr"] == "remote-x/t9"
        msgs = store.list_messages()
        assert len(msgs) == 1
        assert msgs[0]["to_addr"] == "remote-x/t9"
        assert msgs[0]["bead_id"] == "herdr-r.1"
    finally:
        store.close()


def test_flush_due_batches_preserves_concurrent_append_and_discards_dead_lead(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "c035_cas.db")
    try:
        t0 = datetime(2026, 12, 4, 8, 0, 0, tzinfo=UTC)
        store.save_bead_watch_state(
            initialized=True,
            cursor_updated_at="2026-12-04T08:00:00Z",
            last_polled_at="2026-12-04T08:00:00Z",
            batch_appends=[
                {
                    "lead_addr": "dev-host-1/t5",
                    "to_agent": "planner",
                    "bead_id": "herdr-cas.1",
                    "bead_title": "CAS check",
                    "project": "proj-c",
                    "events": [{"kind": "comment", "comment_id": "c1", "author": "human", "text": "first"}],
                    "event_at": "2026-12-04T08:00:00Z",
                }
            ],
            synced_at="2026-12-04T08:00:00Z",
        )

        # Simulate concurrent append with the same last_event_at while build_message runs outside db.tx().
        def _append_then_build(batch: dict[str, Any]) -> dict[str, Any]:
            store.save_bead_watch_state(
                initialized=True,
                cursor_updated_at="2026-12-04T08:00:00Z",
                last_polled_at="2026-12-04T08:00:00Z",
                batch_appends=[
                    {
                        "lead_addr": batch["lead_addr"],
                        "to_agent": batch["to_agent"],
                        "bead_id": batch["bead_id"],
                        "bead_title": batch["bead_title"],
                        "project": batch["project"],
                        "events": [{"kind": "comment", "comment_id": "c2", "author": "human", "text": "second"}],
                        "event_at": "2026-12-04T08:00:00Z",
                    }
                ],
                synced_at="2026-12-04T08:00:05Z",
            )
            return {
                "from_addr": "watchdog",
                "to_addr": batch["lead_addr"],
                "body": "stale partial notice",
                "bead_id": batch["bead_id"],
            }

        flushed = store.flush_due_bead_notice_batches(
            now_dt=t0 + timedelta(seconds=120),
            batch_window_sec=60.0,
            build_message=_append_then_build,
        )
        assert flushed == []
        assert store.list_messages() == []
        remaining = store.db.conn.execute("SELECT events_json FROM lead_bead_notice_batches").fetchall()
        assert len(remaining) == 1
        assert "c2" in str(remaining[0]["events_json"])

        # Returning None for a dead lead discards the stale batch without bumping revision.
        rev_before = store.revision
        discarded = store.flush_due_bead_notice_batches(
            now_dt=t0 + timedelta(seconds=120),
            batch_window_sec=60.0,
            build_message=lambda _batch: None,
        )
        assert discarded == []
        assert store.list_messages() == []
        assert store.revision == rev_before
        assert store.db.conn.execute("SELECT COUNT(*) FROM lead_bead_notice_batches").fetchone()[0] == 0
    finally:
        store.close()
