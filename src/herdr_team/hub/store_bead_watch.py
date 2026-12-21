"""Bead change-feed cursor, fingerprints, and lead notice batches repository."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any

from herdr_team.core.time import _parse_iso, _utc_iso, _utc_now
from herdr_team.hub.db import HubDatabase
from herdr_team.hub.store_messages import MessagesRepo


class BeadWatchRepo:
    """Composed repository for bead change-feed persistence and lead notice batching."""

    def __init__(self, db: HubDatabase, *, messages: MessagesRepo) -> None:
        self.db = db
        self.messages = messages

    def get_bead_watch_state(
        self,
        feed_key: str = "default",
    ) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
        """Return `(cursor_state, fingerprints_by_bead_id)` under store lock."""
        with self.db.lock:
            c_row = self.db.conn.execute(
                "SELECT * FROM bead_watch_cursor WHERE feed_key = ?",
                (feed_key,),
            ).fetchone()
            cursor_state = (
                {
                    "feed_key": str(c_row["feed_key"]),
                    "initialized": bool(c_row["initialized"]),
                    "cursor_updated_at": str(c_row["cursor_updated_at"] or ""),
                    "last_polled_at": str(c_row["last_polled_at"] or ""),
                    "last_event_seq": int(c_row["last_event_seq"] or 0),
                    "updated_at": str(c_row["updated_at"] or ""),
                }
                if c_row is not None
                else {
                    "feed_key": feed_key,
                    "initialized": False,
                    "cursor_updated_at": "",
                    "last_polled_at": "",
                    "last_event_seq": 0,
                    "updated_at": "",
                }
            )
            fp_rows = self.db.conn.execute("SELECT * FROM bead_fingerprints").fetchall()
            fingerprints: dict[str, dict[str, Any]] = {}
            for row in fp_rows:
                try:
                    labels = json.loads(str(row["labels_json"] or "[]"))
                    if not isinstance(labels, list):
                        labels = []
                except (ValueError, TypeError):
                    labels = []
                fingerprints[str(row["bead_id"])] = {
                    "bead_id": str(row["bead_id"]),
                    "title": str(row["title"] or ""),
                    "status": str(row["status"] or ""),
                    "labels": [str(x) for x in labels],
                    "assignee": str(row["assignee"] or ""),
                    "priority": row["priority"],
                    "project": str(row["project"] or ""),
                    "parent_id": str(row["parent_id"] or ""),
                    "comment_count": int(row["comment_count"] or 0),
                    "last_comment_id": str(row["last_comment_id"] or ""),
                    "updated_at": str(row["updated_at"] or ""),
                    "synced_at": str(row["synced_at"] or ""),
                }
            return cursor_state, fingerprints

    @staticmethod
    def _merge_batch_events(
        existing_events: list[dict[str, Any]],
        new_events: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        seen_comment_ids: set[str] = {
            str(ev.get("comment_id") or "")
            for ev in existing_events
            if isinstance(ev, dict) and ev.get("kind") == "comment" and ev.get("comment_id")
        }
        seen_child_ids: set[str] = {
            str(ev.get("child_id") or "")
            for ev in existing_events
            if isinstance(ev, dict) and ev.get("kind") == "new_child" and ev.get("child_id")
        }
        merged = list(existing_events)
        for ev in new_events:
            if not isinstance(ev, dict):
                continue
            kind = str(ev.get("kind") or "")
            if kind == "comment":
                cid = str(ev.get("comment_id") or "")
                if cid and cid in seen_comment_ids:
                    continue
                if cid:
                    seen_comment_ids.add(cid)
            elif kind == "new_child":
                chid = str(ev.get("child_id") or "")
                if chid and chid in seen_child_ids:
                    continue
                if chid:
                    seen_child_ids.add(chid)
            merged.append(dict(ev))
        return merged

    def save_bead_watch_state(
        self,
        *,
        feed_key: str = "default",
        initialized: bool,
        cursor_updated_at: str,
        last_polled_at: str = "",
        last_event_seq: int = 0,
        upserts: Sequence[dict[str, Any]] = (),
        batch_appends: Sequence[dict[str, Any]] = (),
        synced_at: str | None = None,
    ) -> None:
        """Atomically persist cursor, changed issue fingerprints, and buffered lead notice events."""
        now = synced_at or _utc_iso()
        eff_polled = last_polled_at or now
        with self.db.tx(bump_revision=False) as conn:
            conn.execute(
                """
                INSERT INTO bead_watch_cursor (
                    feed_key, initialized, cursor_updated_at, last_polled_at, last_event_seq, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(feed_key) DO UPDATE SET
                    initialized = excluded.initialized,
                    cursor_updated_at = excluded.cursor_updated_at,
                    last_polled_at = excluded.last_polled_at,
                    last_event_seq = excluded.last_event_seq,
                    updated_at = excluded.updated_at
                """,
                (feed_key, 1 if initialized else 0, cursor_updated_at, eff_polled, int(last_event_seq), now),
            )

            for fp in upserts:
                conn.execute(
                    """
                    INSERT INTO bead_fingerprints (
                        bead_id, title, status, labels_json, assignee, priority,
                        project, parent_id, comment_count, last_comment_id,
                        updated_at, synced_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(bead_id) DO UPDATE SET
                        title = excluded.title,
                        status = excluded.status,
                        labels_json = excluded.labels_json,
                        assignee = excluded.assignee,
                        priority = excluded.priority,
                        project = excluded.project,
                        parent_id = excluded.parent_id,
                        comment_count = excluded.comment_count,
                        last_comment_id = excluded.last_comment_id,
                        updated_at = excluded.updated_at,
                        synced_at = excluded.synced_at
                    """,
                    (
                        str(fp["bead_id"]),
                        str(fp.get("title") or ""),
                        str(fp.get("status") or ""),
                        json.dumps(list(fp.get("labels") or ())),
                        str(fp.get("assignee") or ""),
                        fp.get("priority"),
                        str(fp.get("project") or ""),
                        str(fp.get("parent_id") or ""),
                        int(fp.get("comment_count") or 0),
                        str(fp.get("last_comment_id") or ""),
                        str(fp.get("updated_at") or ""),
                        now,
                    ),
                )

            for batch in batch_appends:
                lead_addr = str(batch.get("lead_addr") or "").strip()
                bead_id = str(batch.get("bead_id") or "").strip()
                new_events = [dict(e) for e in (batch.get("events") or ()) if isinstance(e, dict)]
                if not lead_addr or not bead_id or not new_events:
                    continue
                event_ts = str(batch.get("event_at") or now)
                existing = conn.execute(
                    "SELECT * FROM lead_bead_notice_batches WHERE lead_addr = ? AND bead_id = ?",
                    (lead_addr, bead_id),
                ).fetchone()
                if existing is None:
                    merged_events = self._merge_batch_events([], new_events)
                    conn.execute(
                        """
                        INSERT INTO lead_bead_notice_batches (
                            lead_addr, bead_id, to_agent, bead_title, project,
                            events_json, first_event_at, last_event_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            lead_addr,
                            bead_id,
                            str(batch.get("to_agent") or ""),
                            str(batch.get("bead_title") or ""),
                            str(batch.get("project") or ""),
                            json.dumps(merged_events),
                            event_ts,
                            event_ts,
                            now,
                        ),
                    )
                else:
                    try:
                        prev_events = json.loads(str(existing["events_json"] or "[]"))
                        if not isinstance(prev_events, list):
                            prev_events = []
                    except (ValueError, TypeError):
                        prev_events = []
                    merged_events = self._merge_batch_events(prev_events, new_events)
                    to_agent = str(batch.get("to_agent") or "") or str(existing["to_agent"] or "")
                    bead_title = str(batch.get("bead_title") or "") or str(existing["bead_title"] or "")
                    project = str(batch.get("project") or "") or str(existing["project"] or "")
                    conn.execute(
                        """
                        UPDATE lead_bead_notice_batches
                        SET to_agent = ?,
                            bead_title = ?,
                            project = ?,
                            events_json = ?,
                            last_event_at = ?,
                            updated_at = ?
                        WHERE lead_addr = ? AND bead_id = ?
                        """,
                        (
                            to_agent,
                            bead_title,
                            project,
                            json.dumps(merged_events),
                            event_ts,
                            now,
                            lead_addr,
                            bead_id,
                        ),
                    )

    def flush_due_bead_notice_batches(
        self,
        *,
        now_dt: datetime | None = None,
        batch_window_sec: float = 60.0,
        build_message: Callable[[dict[str, Any]], dict[str, Any] | None],
    ) -> list[dict[str, Any]]:
        """Flush buffered lead bead notice batches whose window has elapsed into messages."""
        ref_dt = now_dt or _utc_now()
        eff_window = max(0.0, float(batch_window_sec))
        with self.db.lock:
            rows = self.db.conn.execute(
                "SELECT * FROM lead_bead_notice_batches ORDER BY first_event_at ASC, lead_addr ASC, bead_id ASC"
            ).fetchall()

        if not rows:
            return []

        due_batches: list[tuple[dict[str, Any], Any, Any]] = []
        for row in rows:
            if eff_window > 0.0:
                try:
                    first_dt = _parse_iso(str(row["first_event_at"]))
                    elapsed = (ref_dt - first_dt).total_seconds()
                except (TypeError, ValueError):
                    elapsed = eff_window
                if elapsed < eff_window:
                    continue
            try:
                events = json.loads(str(row["events_json"] or "[]"))
                if not isinstance(events, list):
                    events = []
            except (ValueError, TypeError):
                events = []
            batch = {
                "lead_addr": str(row["lead_addr"]),
                "bead_id": str(row["bead_id"]),
                "to_agent": str(row["to_agent"] or ""),
                "bead_title": str(row["bead_title"] or ""),
                "project": str(row["project"] or ""),
                "events": events,
                "first_event_at": str(row["first_event_at"] or ""),
                "last_event_at": str(row["last_event_at"] or ""),
            }
            due_batches.append((batch, row["last_event_at"], row["events_json"]))

        if not due_batches:
            return []

        # Phase 2: evaluate callback outside db.lock / db.tx() so callers may read store safely.
        prepared: list[tuple[dict[str, Any], Any, Any, dict[str, Any] | None]] = [
            (batch, raw_last_event_at, raw_events_json, build_message(batch))
            for batch, raw_last_event_at, raw_events_json in due_batches
        ]

        # Phase 3: atomically delete unchanged batches and insert messages inside db.tx().
        deleted_any = False
        posted: list[dict[str, Any]] = []
        with self.db.tx(bump_revision=False) as conn:
            for batch, raw_last_event_at, raw_events_json, msg_kwargs in prepared:
                cur = conn.execute(
                    "DELETE FROM lead_bead_notice_batches "
                    "WHERE lead_addr = ? AND bead_id = ? AND last_event_at IS ? AND events_json IS ?",
                    (batch["lead_addr"], batch["bead_id"], raw_last_event_at, raw_events_json),
                )
                if cur.rowcount == 0:
                    continue
                deleted_any = True
                if msg_kwargs is None:
                    continue
                msg = self.messages.post_message_conn(conn, **msg_kwargs)
                posted.append(
                    {
                        "lead_addr": batch["lead_addr"],
                        "to_agent": str(msg.get("to_agent") or batch["to_agent"] or ""),
                        "bead_id": batch["bead_id"],
                        "project": batch["project"],
                        "event_count": len(batch["events"]),
                        "message_id": str(msg["id"]),
                    }
                )

            if posted:
                self.db.advance_revision_locked()
            elif not deleted_any:
                conn.execute("ROLLBACK")
        return posted
