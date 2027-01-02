"""HubStore facade composing HubDatabase and domain repositories."""

from __future__ import annotations

import functools
import inspect
import sqlite3
import threading
from collections.abc import Iterable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

from herdr_team.config import RuntimeSettings
from herdr_team.hub.core_repo import CoreRepo
from herdr_team.hub.db import HubDatabase, row_identity_state
from herdr_team.hub.identity_repairs import attach_repair_metadata
from herdr_team.hub.store_automations import AutomationsRepo
from herdr_team.hub.store_bead_watch import BeadWatchRepo
from herdr_team.hub.store_chains import ChainsRepo
from herdr_team.hub.store_context_rules import ContextRulesRepo
from herdr_team.hub.store_copilot import CopilotRepo
from herdr_team.hub.store_leases import LeasesRepo
from herdr_team.hub.store_merge_queue import MergeQueueRepo
from herdr_team.hub.store_messages import MessagesRepo, retarget_messages
from herdr_team.hub.store_questions import QuestionsRepo, retarget_questions
from herdr_team.hub.store_runbooks import RunbooksRepo
from herdr_team.hub.store_runs import RunsRepo, row_to_run
from herdr_team.hub.store_runs_watchdog import RunsWatchdogRepo
from herdr_team.hub.store_state import StateRepo
from herdr_team.hub.store_webhook_events import WebhookEventsRepo
from herdr_team.hub.store_webhooks import WebhooksRepo
from herdr_team.hub.webhook_catalog import (
    _DEFAULT_WEBHOOK_ADMISSION_LIMIT,
    _DEFAULT_WEBHOOK_ADMISSION_WINDOW_SEC,
    _DEFAULT_WEBHOOK_REPLAY_TTL_SEC,
)


def _make_repo_delegator(repo_attr: str, repo_cls: type[Any], facade_name: str, target_name: str) -> Any:
    raw_attr = inspect.getattr_static(repo_cls, target_name)
    if isinstance(raw_attr, staticmethod):
        return raw_attr
    target = getattr(repo_cls, target_name)

    @functools.wraps(target)
    def _delegated(self: Any, *args: Any, **kwargs: Any) -> Any:
        return getattr(getattr(self, repo_attr), target_name)(*args, **kwargs)

    _delegated.__name__ = facade_name
    _delegated.__qualname__ = f"HubStore.{facade_name}"
    return _delegated


def _bind_repo_delegators(
    facade_cls: type[Any],
    specs: Iterable[tuple[str, type[Any], tuple[str | tuple[str, str], ...]]],
) -> None:
    for repo_attr, repo_cls, entries in specs:
        for entry in entries:
            facade_name, target_name = entry if isinstance(entry, tuple) else (entry, entry)
            setattr(facade_cls, facade_name, _make_repo_delegator(repo_attr, repo_cls, facade_name, target_name))


class HubStore:
    """Thread-safe SQLite WAL backing store facade for team-hub."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        max_concurrent_runs: int = 8,
        strict_identity: bool = False,
        webhook_replay_ttl_sec: float = _DEFAULT_WEBHOOK_REPLAY_TTL_SEC,
        webhook_admission_limit: int = _DEFAULT_WEBHOOK_ADMISSION_LIMIT,
        webhook_admission_window_sec: float = _DEFAULT_WEBHOOK_ADMISSION_WINDOW_SEC,
    ) -> None:
        self.db = HubDatabase(
            db_path,
            max_concurrent_runs=max_concurrent_runs,
            strict_identity=strict_identity,
            webhook_replay_ttl_sec=webhook_replay_ttl_sec,
            webhook_admission_limit=webhook_admission_limit,
            webhook_admission_window_sec=webhook_admission_window_sec,
        )
        self.merge_queue = MergeQueueRepo(self.db)
        self.core = CoreRepo(
            self.db,
            write_repo_verify_cmds=self.merge_queue.write_repo_verify_cmds_locked,
            write_repo_main_branches=self.merge_queue.write_repo_main_branches_locked,
        )
        self.messages = MessagesRepo(self.db)
        self.leases = LeasesRepo(self.db, messages=self.messages, post_message_fn=self._dispatch_post_message)
        self.runs = RunsRepo(self.db, leases=self.leases)
        self.watchdog = RunsWatchdogRepo(self.db, messages=self.messages, post_message_fn=self._dispatch_post_message)
        self.questions = QuestionsRepo(self.db)
        self.automations = AutomationsRepo(self.db)
        self.context_rules = ContextRulesRepo(self.db)
        self.webhooks = WebhooksRepo(self.db)
        self.webhook_events = WebhookEventsRepo(self.db)
        self.chains = ChainsRepo(self.db)
        self.copilot = CopilotRepo(self.db, messages=self.messages, core=self.core)
        self.runbooks = RunbooksRepo(self.db)
        self.state = StateRepo(self.db)
        self.bead_watch = BeadWatchRepo(self.db, messages=self.messages)

    def _dispatch_post_message(self, **kwargs: Any) -> dict[str, Any]:
        return self.post_message(**kwargs)

    # --- Database & revision lifecycle properties and delegators ---

    @property
    def db_path(self) -> str:
        return self.db.db_path

    @property
    def max_concurrent_runs(self) -> int:
        return self.db.max_concurrent_runs

    @max_concurrent_runs.setter
    def max_concurrent_runs(self, value: int) -> None:
        self.db.max_concurrent_runs = value

    @property
    def strict_identity(self) -> bool:
        return self.db.strict_identity

    @strict_identity.setter
    def strict_identity(self, value: bool) -> None:
        self.db.strict_identity = bool(value)

    @property
    def webhook_replay_ttl_sec(self) -> float:
        return self.db.webhook_replay_ttl_sec

    @property
    def webhook_admission_limit(self) -> int:
        return self.db.webhook_admission_limit

    @property
    def webhook_admission_window_sec(self) -> float:
        return self.db.webhook_admission_window_sec

    @property
    def _lock(self) -> threading.Lock:
        return self.db.lock

    @property
    def _conn(self) -> sqlite3.Connection:
        return self.db.conn

    @property
    def _revision(self) -> int:
        return self.db._revision

    @_revision.setter
    def _revision(self, value: int) -> None:
        self.db._revision = value

    @property
    def _persisted_boot_revision(self) -> int:
        return self.db._persisted_boot_revision

    @_persisted_boot_revision.setter
    def _persisted_boot_revision(self, value: int) -> None:
        self.db._persisted_boot_revision = value

    @property
    def _closed(self) -> bool:
        return self.db._closed

    @property
    def _revision_listeners(self) -> set[tuple[Any, Any]]:
        return self.db._revision_listeners

    @property
    def _has_run_events_table(self) -> bool:
        return self.db.has_run_events_table

    @property
    def _delivery_lock(self) -> threading.Lock:
        return self.messages.delivery_lock

    @property
    def _pending_acks_lock(self) -> threading.Lock:
        return self.messages.pending_acks_lock

    @property
    def _pending_message_acks(self) -> dict[str, dict[str, Any]]:
        return self.messages.pending_message_acks

    @property
    def _queue_target_cursor(self) -> str:
        return self.messages.queue_target_cursor

    @_queue_target_cursor.setter
    def _queue_target_cursor(self, value: str) -> None:
        self.messages.queue_target_cursor = value

    @property
    def is_closed(self) -> bool:
        return self.db.is_closed

    @property
    def revision(self) -> int:
        return self.db.revision

    def close(self) -> None:
        self.db.close()

    def bump_revision(self) -> int:
        return self.db.bump_revision()

    def _advance_revision_locked(self) -> int:
        return self.db.advance_revision_locked()

    def _persist_boot_revision_locked(self, rev: int) -> None:
        self.db.persist_boot_revision_locked(rev)

    def _tx(self, *, bump_revision: bool = True) -> AbstractContextManager[sqlite3.Connection]:
        return self.db.tx(bump_revision=bump_revision)

    def register_revision_listener(self, listener: tuple[Any, Any]) -> None:
        self.db.register_revision_listener(listener)

    def unregister_revision_listener(self, listener: tuple[Any, Any]) -> None:
        self.db.unregister_revision_listener(listener)

    def notify_revision_listeners(self) -> None:
        self.db.notify_revision_listeners()

    def _append_run_event_locked(self, conn: sqlite3.Connection, **kwargs: Any) -> int:
        return self.db.append_run_event_locked(conn, **kwargs)

    def _read_runtime_settings_locked(self) -> RuntimeSettings:
        return self.db.read_runtime_settings_locked()

    @staticmethod
    def _row_identity_state(row: sqlite3.Row) -> str:
        return row_identity_state(row)

    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> dict[str, Any]:
        return row_to_run(row)

    # --- Unified atomic snapshot ---

    def snapshot_state(
        self,
        *,
        runs_limit: int = 200,
        messages_limit: int = 200,
        questions_limit: int = 100,
        automation_runs_limit: int = 100,
        webhook_events_limit: int = 100,
        notes_limit: int = 200,
        agent_state_limit: int = 500,
        handoffs_limit: int = 200,
        merge_queue_limit: int = 200,
        run_events_limit: int = 300,
    ) -> dict[str, Any]:
        """Atomically capture revision, all SQLite tables, and settings under a single lock."""
        with self.db.lock:
            active = self.runs.list_active_runs_locked()
            active_temp = [r for r in active if r.get("is_temp", True)]
            recent_runs = self.runs.list_runs_locked(limit=runs_limit)
            seen_run_ids = {str(r.get("id") or "") for r in recent_runs}
            active_alert_rows = self.db.conn.execute(
                "SELECT * FROM runs WHERE status IN ('starting', 'running', 'launch_stalled') ORDER BY started_at DESC"
            ).fetchall()
            exited_alert_rows = self.db.conn.execute(
                "SELECT * FROM runs WHERE status = 'exited_unreported' ORDER BY started_at DESC LIMIT 250"
            ).fetchall()
            alert_rows = [*active_alert_rows, *exited_alert_rows]
            extra_runs = [row_to_run(row) for row in alert_rows if str(row["id"]) not in seen_run_ids]
            if extra_runs:
                extra_runs = attach_repair_metadata(self.db.conn, "runs", extra_runs)
                runs = sorted(
                    [*recent_runs, *extra_runs],
                    key=lambda r: str(r.get("started_at") or ""),
                    reverse=True,
                )
            else:
                runs = recent_runs
            recent_msgs = self.messages.list_messages_locked(limit=messages_limit)
            seen_msg_ids = {str(m.get("id") or "") for m in recent_msgs}
            pending_msg_rows = self.db.conn.execute(
                "SELECT * FROM messages WHERE status IN ('queued', 'delivering') ORDER BY created_at DESC, rowid DESC"
            ).fetchall()
            extra_msgs = [
                self.messages.row_to_message(row) for row in pending_msg_rows if str(row["id"]) not in seen_msg_ids
            ]
            if extra_msgs:
                extra_msgs = attach_repair_metadata(self.db.conn, "messages", extra_msgs)
                messages = sorted(
                    [*recent_msgs, *extra_msgs],
                    key=lambda m: str(m.get("created_at") or ""),
                    reverse=True,
                )
            else:
                messages = recent_msgs
            recent_wh_events = self.webhook_events.list_webhook_events_locked(limit=webhook_events_limit)
            seen_wh_ids = {str(e.get("id") or "") for e in recent_wh_events}
            held_wh_rows = self.db.conn.execute(
                "SELECT * FROM webhook_events WHERE status = 'held' ORDER BY received_at DESC, rowid DESC"
            ).fetchall()
            extra_wh_events = [
                self.webhook_events._row_to_webhook_event(row)
                for row in held_wh_rows
                if str(row["id"]) not in seen_wh_ids
            ]
            if extra_wh_events:
                webhook_events = sorted(
                    [*recent_wh_events, *extra_wh_events],
                    key=lambda e: str(e.get("received_at") or ""),
                    reverse=True,
                )
            else:
                webhook_events = recent_wh_events
            rt = self.db.read_runtime_settings_locked()
            return {
                "revision": self.db._revision,
                "runs": runs,
                "leases": self.leases.list_snapshot_leases_locked(),
                "messages": messages,
                "questions": self.questions.list_snapshot_questions_locked(recent_limit=questions_limit),
                "automations": self.automations.list_automations_locked(),
                "automation_runs": self.automations.list_automation_runs_locked(limit=automation_runs_limit),
                "context_rules": self.context_rules.list_context_rules_locked(),
                "webhooks": self.webhooks.list_webhooks_locked(),
                "webhook_events": webhook_events,
                "chains": self.chains.list_chains_locked(),
                "chain_runs": self.chains.list_chain_runs_locked(limit=automation_runs_limit),
                "copilot_proposals": self.copilot.list_copilot_proposals_locked(limit=200),
                "notes": self.state.list_notes_locked(limit=notes_limit),
                "teams": self.state.list_teams_locked(),
                "runbooks": self.runbooks.list_runbooks_locked(),
                "runbook_runs": self.runbooks.list_runbook_runs_locked(limit=automation_runs_limit),
                "agent_state": self.state.list_agent_state_summary_locked(limit=agent_state_limit),
                "handoffs": self.core.list_handoffs_locked(limit=handoffs_limit),
                "merge_queue": self.merge_queue.list_merge_queue_snapshot_locked(limit=merge_queue_limit),
                "run_events": self.core.list_run_events_locked(limit=run_events_limit),
                **rt.to_dict(),
                "active_runs": len(active),
                "active_temp_runs": len(active_temp),
            }

    def retarget_delivery(
        self,
        from_terminals: Iterable[str] | str,
        to_terminal: str,
        to_machine: str = "",
        *,
        to_run_id: str = "",
        project: str | None = None,
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        """Atomically retarget queued messages and pending questions to a moved terminal."""
        with self.db.tx(bump_revision=False) as conn:
            msg_res = retarget_messages(
                self.db,
                from_terminals,
                to_terminal,
                to_machine,
                to_run_id=to_run_id,
                project=project,
                now_iso=now_iso,
            )
            q_res = retarget_questions(
                self.db,
                from_terminals,
                to_terminal,
                to_machine,
                project=project,
            )
            changed = bool(msg_res["retargeted"] or msg_res["reclaimed"] or q_res["retargeted"])
            if changed:
                self.db.advance_revision_locked()
            else:
                conn.execute("ROLLBACK")
        return {
            "messages": msg_res["retargeted"],
            "questions": q_res["retargeted"],
            "message_ids": msg_res["message_ids"],
            "question_ids": q_res["question_ids"],
            "reclaimed": msg_res["reclaimed"],
            "reclaimed_ids": msg_res["reclaimed_ids"],
            "to_terminal": msg_res["to_terminal"],
            "to_machine": msg_res["to_machine"],
            "to_run_id": msg_res["to_run_id"],
        }


_REPO_FACADE_SPECS: tuple[tuple[str, type[Any], tuple[str | tuple[str, str], ...]], ...] = (
    (
        "core",
        CoreRepo,
        (
            "read_runtime_settings",
            "get_setting",
            "set_setting",
            "set_shepherd_settings",
            "update_settings",
            "acquire_shepherd_lease",
            "release_shepherd_lease",
            "list_identity_repairs",
            "preview_identity_repairs",
            "apply_identity_repairs",
            ("_list_run_events_locked", "list_run_events_locked"),
            "list_run_events",
            ("_row_to_handoff", "row_to_handoff"),
            "create_handoff",
            ("_list_handoffs_locked", "list_handoffs_locked"),
            "list_handoffs",
        ),
    ),
    (
        "runs",
        RunsRepo,
        (
            "create_run_intent",
            ("_list_runs_locked", "list_runs_locked"),
            "list_runs",
            ("_list_active_runs_locked", "list_active_runs_locked"),
            "list_active_runs",
            "list_exited_unreported_runs",
            "list_runs_by_terminal_suffix_conn",
            "list_runs_by_terminal_suffix",
            "get_run",
            "update_run",
            "hop_run",
            "stop_run",
            "record_run_usage",
            "seed_resumed_run_watermarks",
            "ack_protocol_refresh",
        ),
    ),
    (
        "watchdog",
        RunsWatchdogRepo,
        (
            "transition_active_run_exited_with_notice",
            "transition_active_run_exited",
            "claim_deferred_crash_notice",
            "heal_exited_run",
            "adopt_starting_run",
            "update_run_activity",
            "claim_watchdog_batch",
            "claim_run_watchdog_notice",
            "claim_watchdog_notice_with_message",
        ),
    ),
    (
        "questions",
        QuestionsRepo,
        (
            ("_row_to_question", "row_to_question"),
            ("_list_questions_locked", "list_questions_locked"),
            ("_list_snapshot_questions_locked", "list_snapshot_questions_locked"),
            "list_questions",
            "get_question",
            "create_question",
            "mark_question_terminal_waiting",
            "list_delivered_messages_for_terminal_check",
            "answer_question",
            "retarget_questions",
        ),
    ),
    (
        "leases",
        LeasesRepo,
        (
            ("_row_to_lease", "row_to_lease"),
            ("_acquire_bead_lease_conn", "acquire_bead_lease_conn"),
            ("_release_bead_lease_conn", "release_bead_lease_conn"),
            "acquire_bead_lease",
            "release_bead_lease",
            "renew_bead_lease",
            "get_bead_lease",
            ("_list_bead_leases_locked", "list_bead_leases_locked"),
            ("_list_snapshot_leases_locked", "list_snapshot_leases_locked"),
            "list_bead_leases",
            "list_expired_bead_leases",
            "escalate_bead_lease",
            "release_expired_or_breaker_lease",
        ),
    ),
    (
        "messages",
        MessagesRepo,
        (
            ("_row_to_message", "row_to_message"),
            ("_list_messages_locked", "list_messages_locked"),
            "list_messages",
            "list_pending_dispatch_beads_for_run",
            "list_exit_candidates",
            "find_silence_evidence",
            "list_queued_messages",
            "list_delivering_messages",
            "has_queued_delivery_targets",
            "has_delivery_work",
            ("_reclaim_expired_leases_locked", "reclaim_expired_leases_locked"),
            "reclaim_expired_message_leases",
            "queued_delivery_heads",
            "get_message",
            "post_message",
            "claim_message",
            "ack_message_delivery",
            "update_message",
            "delete_message",
            "retarget_messages",
        ),
    ),
    (
        "automations",
        AutomationsRepo,
        (
            "list_automations",
            "get_automation",
            "create_automation",
            "update_automation",
            "delete_automation",
            "list_due_automations",
            "list_enabled_wave_automations",
            "claim_automation_run",
            "renew_automation_claim",
            "finish_automation_run",
            "record_automation_run",
            "update_automation_run",
            "list_automation_runs",
        ),
    ),
    (
        "context_rules",
        ContextRulesRepo,
        (
            "list_context_rules",
            "create_context_rule",
            "update_context_rule",
            "delete_context_rule",
        ),
    ),
    (
        "webhooks",
        WebhooksRepo,
        (
            "list_webhooks",
            "get_webhook",
            "verify_webhook_request",
            "create_webhook",
            "update_webhook",
            "rotate_webhook_secret",
            "delete_webhook",
            "record_ci_webhook_attempt",
            "mark_ci_webhook_escalated",
            "reset_webhook_ci_state",
            "get_webhook_ci_state",
        ),
    ),
    (
        "webhook_events",
        WebhookEventsRepo,
        (
            "admit_webhook_event",
            "list_webhook_events",
            "get_webhook_event",
            "claim_held_webhook_event",
            "claim_webhook_event_for_dispatch",
            "recover_orphaned_webhook_events",
            "update_webhook_event",
        ),
    ),
    (
        "chains",
        ChainsRepo,
        (
            "list_chains",
            "get_chain",
            "create_chain",
            "update_chain",
            "delete_chain",
            "list_matching_chains",
            "list_chain_runs",
            "get_chain_run",
            "list_active_chain_runs_for_bead",
            "chain_run_seen_source_run",
            "start_chain_run",
            "transition_chain_run_step",
            "update_chain_run",
        ),
    ),
    (
        "merge_queue",
        MergeQueueRepo,
        (
            "enqueue_merge_queue_item",
            "get_merge_queue_item",
            "list_merge_queue",
            "has_queued_merge_work",
            "list_ready_merge_repo_keys",
            "claim_next_merge_queue_item",
            "claim_specific_merge_queue_item",
            "update_merge_queue_phase",
            "finish_merge_queue_item",
            "retry_merge_queue_item",
            "cancel_merge_queue_item",
            "recover_orphaned_merge_queue_items",
            "set_repo_verify_cmds",
            "set_repo_main_branches",
        ),
    ),
    (
        "copilot",
        CopilotRepo,
        (
            "list_copilot_proposals",
            "get_copilot_proposal",
            "create_copilot_proposal",
            "claim_copilot_proposal",
            "update_copilot_proposal",
            "escalate_copilot_proposal",
            "set_batch_watchdog_reports",
            "list_contiguous_queued_reports",
            "claim_message_batch",
            "claim_memory_upkeep_item",
            "finish_memory_upkeep_item",
        ),
    ),
    (
        "runbooks",
        RunbooksRepo,
        (
            "list_runbooks",
            "get_runbook",
            "upsert_runbook",
            "delete_runbook",
            "list_runbook_runs",
            "create_runbook_run",
        ),
    ),
    (
        "state",
        StateRepo,
        (
            "list_notes",
            "create_note",
            "delete_note",
            "list_teams",
            "get_team",
            "upsert_team",
            "delete_team",
            "list_agent_state",
            "get_agent_state",
            "upsert_agent_state",
            "create_team_launch_batch",
            "get_team_launch_batch",
            "find_resumable_team_launch_batch",
            "update_team_launch_batch",
        ),
    ),
    (
        "bead_watch",
        BeadWatchRepo,
        (
            "get_bead_watch_state",
            "save_bead_watch_state",
            "flush_due_bead_notice_batches",
        ),
    ),
)

_bind_repo_delegators(HubStore, _REPO_FACADE_SPECS)

__all__ = ["HubDatabase", "HubStore"]
