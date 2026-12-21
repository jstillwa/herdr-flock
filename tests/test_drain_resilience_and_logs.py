"""Tests for drain identity caching, adapter rebinding, backoff/jitter, memory bounds, and log parsing."""

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from herdr_team.commands.messages import (
    _DrainWatchEmitter,
    drain_local_messages_once,
    watch_local_messages,
)
from herdr_team.core.diag_log import read_diag_logs
from herdr_team.hub_client import HubError
from herdr_team.identity import IdentityError, discover_identity_context


class _FakeHub:
    def __init__(self) -> None:
        self.queued: list[dict[str, Any]] = []
        self.delivering: list[dict[str, Any]] = []
        self.claimed_owners: list[str] = []
        self.acked_ids: list[str] = []
        self.fail_list_exc: Exception | None = None

    def list_messages(
        self,
        *,
        status: str | None = None,
        limit: int = 500,
        order: str | None = None,
    ) -> list[dict[str, Any]]:
        del order
        if self.fail_list_exc is not None:
            raise self.fail_list_exc
        if status == "queued":
            return [dict(m) for m in self.queued]
        if status == "delivering":
            return [dict(m) for m in self.delivering]
        return []

    def claim_message(self, msg_id: str, *, owner: str, lease_sec: float = 60.0, **_: Any) -> dict[str, Any]:
        self.claimed_owners.append(owner)
        for m in self.queued:
            if m["id"] == msg_id:
                return {**m, "status": "delivering", "lease_owner": owner, "claim_token": f"tok-{msg_id}"}
        raise HubError(404, "not found")

    def ack_message(
        self,
        msg_id: str,
        *,
        status: str = "delivered",
        claim_token: str = "",
        **kwargs: Any,
    ) -> dict[str, Any]:
        self.acked_ids.append(msg_id)
        self.queued = [m for m in self.queued if m["id"] != msg_id]
        return {"id": msg_id, "status": status}


def _make_id_runner(core_id: str, core_name: str, *, calls: list[list[str]], fail_exc: Exception | None = None):
    def _runner(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        if fail_exc is not None:
            raise fail_exc
        if argv[:3] == ["hc", "server", "status"]:
            return subprocess.CompletedProcess(
                argv, 0, stdout=json.dumps({"core": {"id": core_id, "name": core_name}}), stderr=""
            )
        if argv[:3] == ["hc", "machine", "ls"]:
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"machines": []}), stderr="")
        if argv[:2] == ["hc", "ls"]:
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout=json.dumps(
                    {
                        "terminals": [
                            {"address": "t1", "state": "live", "status": "idle", "agent": "pi"},
                        ]
                    }
                ),
                stderr="",
            )
        raise AssertionError(f"Unexpected hc argv: {argv}")

    return _runner


def test_drain_caches_identity_when_only_other_machines_have_messages_and_refreshes_before_local_delivery() -> None:
    hub = _FakeHub()
    # Hub has queued messages ONLY for another machine -> should NOT trigger fresh hc discovery!
    hub.queued = [
        {
            "id": "m-other",
            "to_addr": "core:other-box/t1",
            "from_addr": "core:hub/t0",
            "body": "not for us",
            "status": "queued",
            "identity_state": "canonical",
            "created_at": "2026-12-16T00:00:00Z",
        }
    ]
    hc_calls: list[list[str]] = []
    fake_now = [100.0]
    current_core = ["mac-v1"]

    def _dynamic_runner(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        return _make_id_runner(current_core[0], current_core[0], calls=hc_calls)(argv, **kw)

    def _sleep(delay: float) -> None:
        fake_now[0] += delay

    # 10 ticks * 5s = 50s (< 60s TTL): discovery should run ONLY ONCE on tick 1!
    ticks = watch_local_messages(
        hub,  # type: ignore[arg-type]
        interval_sec=5.0,
        hc_runner=_dynamic_runner,
        sleep_fn=_sleep,
        max_ticks=10,
        jitter_fn=lambda d: d,
        monotonic_fn=lambda: fake_now[0],
        identity_cache_ttl_sec=60.0,
    )
    assert len(ticks) == 10
    status_calls = [c for c in hc_calls if c[:3] == ["hc", "server", "status"]]
    assert len(status_calls) == 1

    # Now HubError outage happens -> must NOT invalidate identity cache!
    hub.fail_list_exc = HubError(0, "timed out")
    hc_calls.clear()
    # Fresh watch with 1 healthy tick + 2 HubError ticks + 1 healthy tick within 60s
    tick_idx = [0]
    orig_list = hub.list_messages

    def _flaky_list(
        *,
        status: str | None = None,
        limit: int = 500,
        order: str | None = None,
    ) -> list[dict[str, Any]]:
        tick_idx[0] += 1
        if tick_idx[0] in (2, 3):
            raise HubError(0, "timed out")
        hub.fail_list_exc = None
        return orig_list(status=status, limit=limit, order=order)

    hub.list_messages = _flaky_list  # type: ignore[method-assign]
    fake_now[0] = 200.0
    watch_local_messages(
        hub,  # type: ignore[arg-type]
        interval_sec=5.0,
        hc_runner=_dynamic_runner,
        sleep_fn=_sleep,
        max_ticks=4,
        jitter_fn=lambda d: d,
        monotonic_fn=lambda: fake_now[0],
        identity_cache_ttl_sec=60.0,
    )
    assert len([c for c in hc_calls if c[:3] == ["hc", "server", "status"]]) == 1

    # Local message arrives AND machine core renames -> fresh discovery runs BEFORE adapter construction!
    hub2 = _FakeHub()
    hub2.queued = [
        {
            "id": "m-local",
            "to_addr": "core:mac-old/t1",
            "from_addr": "core:hub/t0",
            "body": "hello",
            "status": "queued",
            "identity_state": "canonical",
            "created_at": "2026-12-16T00:00:01Z",
        },
        {
            "id": "m-new",
            "to_addr": "core:mac-new/t1",
            "from_addr": "core:hub/t0",
            "body": "hello new",
            "status": "queued",
            "identity_state": "canonical",
            "created_at": "2026-12-16T00:00:02Z",
        },
    ]
    old_ctx = discover_identity_context(hc_runner=_make_id_runner("mac-old", "old", calls=[]))
    refreshed: list[str] = []
    sent: list[tuple[str, str]] = []
    hc_calls2: list[list[str]] = []
    res = drain_local_messages_once(
        hub2,  # type: ignore[arg-type]
        hc_runner=_make_id_runner("mac-new", "new", calls=hc_calls2),
        hc_sender=lambda addr, text: (sent.append((addr, text)), True)[1],
        identity_ctx=old_ctx,
        cached_identity=True,
        on_identity_refresh=lambda ctx: refreshed.append(ctx.own_machine),
    )
    assert refreshed == ["core:mac-new"]
    assert res["own_machine"] == "core:mac-new"
    # Adapter owner used the FRESH machine identity (never claimed under core:mac-old!)
    assert hub2.claimed_owners == ["cli-drain:core:mac-new"]
    assert [m["id"] for m in res["delivered"]] == ["m-new"]

    # Non-empty pending_acks also forces fresh discovery before flushing acks
    hub3 = _FakeHub()
    pending_acks = {"m-ack": {"status": "delivered", "claim_token": "tok-1", "attempts": 1}}
    refreshed3: list[str] = []
    res3 = drain_local_messages_once(
        hub3,  # type: ignore[arg-type]
        hc_runner=_make_id_runner("mac-new", "new", calls=[]),
        pending_acks=pending_acks,
        identity_ctx=old_ctx,
        cached_identity=True,
        on_identity_refresh=lambda ctx: refreshed3.append(ctx.own_machine),
    )
    assert refreshed3 == ["core:mac-new"]
    assert res3["own_machine"] == "core:mac-new"

    # Fail-closed when fresh discovery raises IdentityError -> zero claims/sends/acks
    hub4 = _FakeHub()
    hub4.queued = list(hub2.queued)
    with pytest.raises(IdentityError):
        drain_local_messages_once(
            hub4,  # type: ignore[arg-type]
            hc_runner=_make_id_runner("mac-new", "new", calls=[], fail_exc=IdentityError("hc down")),
            identity_ctx=old_ctx,
            cached_identity=True,
        )
    assert hub4.claimed_owners == []


def test_watch_backoff_clamped_jitter_bounded_memory_and_fast_stop() -> None:
    hub = _FakeHub()
    tick_num = [0]

    def _scripted_list(
        *,
        status: str | None = None,
        limit: int = 500,
        order: str | None = None,
    ) -> list[dict[str, Any]]:
        del order
        tick_num[0] += 1
        if tick_num[0] <= 6:
            raise HubError(0, f"timed out on port {50000 + tick_num[0]}")
        return []

    hub.list_messages = _scripted_list  # type: ignore[method-assign]
    delays: list[float] = []
    recoveries: list[dict[str, Any]] = []
    fake_now = [1000.0]

    def _sleep(d: float) -> None:
        delays.append(d)
        fake_now[0] += d

    # Jitter returning 999.0 must be clamped to backoff_max_sec=60.0 (and NaN falls back to raw_delay)
    ticks = watch_local_messages(
        hub,  # type: ignore[arg-type]
        interval_sec=5.0,
        backoff_max_sec=60.0,
        hc_runner=_make_id_runner("mac-1", "mac", calls=[]),
        sleep_fn=_sleep,
        max_ticks=7,
        jitter_fn=lambda d: d,
        monotonic_fn=lambda: fake_now[0],
        on_recovery=recoveries.append,
        collect_ticks=False,
    )
    assert ticks == []  # bounded memory when collect_ticks=False!
    assert delays == [5.0, 10.0, 20.0, 40.0, 60.0, 60.0]
    assert len(recoveries) == 1
    assert recoveries[0]["error_count"] == 6

    # Post-jitter clamping & NaN guard
    delays_clamped: list[float] = []
    tick_num[0] = 0
    watch_local_messages(
        hub,  # type: ignore[arg-type]
        interval_sec=5.0,
        backoff_max_sec=60.0,
        hc_runner=_make_id_runner("mac-1", "mac", calls=[]),
        sleep_fn=delays_clamped.append,
        max_ticks=6,
        jitter_fn=lambda d: d * 1.5,
        monotonic_fn=lambda: fake_now[0],
    )
    assert max(delays_clamped) == 60.0

    # Fast stop_event wakeup during 60s real backoff wait (< 1.5s)
    stop = threading.Event()
    hub_fail = _FakeHub()
    hub_fail.fail_list_exc = HubError(0, "timed out")

    def _stop_soon() -> None:
        time.sleep(0.15)
        stop.set()

    stopper = threading.Thread(target=_stop_soon, daemon=True)
    stopper.start()
    t0 = time.monotonic()
    watch_local_messages(
        hub_fail,  # type: ignore[arg-type]
        interval_sec=60.0,
        backoff_max_sec=60.0,
        hc_runner=_make_id_runner("mac-1", "mac", calls=[]),
        stop_event=stop,
        jitter_fn=lambda d: d,
    )
    elapsed = time.monotonic() - t0
    stopper.join(timeout=2.0)
    assert elapsed < 1.5


def test_drain_emitter_coalescing_privacy_sink_isolation_and_diag_log_merge(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    jsonl_path = tmp_path / "drain.log.jsonl"
    text_path = tmp_path / "drain.log"

    # Pre-migration legacy untimestamped line + multiline error + raw crash traceback in drain.log
    text_path.write_text(
        "drain tick error: Hub API error (0): timed out\n"
        "2026-12-15T10:00:00Z ERROR own=core:m1 checked=1 delivered=0 failed=1 deferred=0 errors=1\n"
        "  error: delivery failed on t1\n"
        "Traceback (most recent call last):\n"
        "  File 'x.py', line 1, in <module>\n"
        "RuntimeError: boom\n",
        encoding="utf-8",
    )

    emitter = _DrainWatchEmitter(as_json=False, jsonl_path=jsonl_path, summary_interval_sec=300.0)
    # 1. Three errors with same (HubError, 0) but different port numbers -> 1st emitted, 2nd & 3rd suppressed
    emitter.emit_error_event({"exc": HubError(0, "timed out port=51001"), "backoff_sec": 5.0, "now_mono": 100.0})
    emitter.emit_error_event({"exc": HubError(0, "timed out port=51002"), "backoff_sec": 10.0, "now_mono": 105.0})
    emitter.emit_error_event({"exc": HubError(0, "timed out port=51003"), "backoff_sec": 20.0, "now_mono": 115.0})
    # 2. Past 300s -> emits summary
    emitter.emit_error_event({"exc": HubError(0, "timed out port=51004"), "backoff_sec": 60.0, "now_mono": 410.0})
    # 3. Recovery
    emitter.emit_recovery({"error_count": 4, "outage_sec": 310.0})
    # 4. Dry-run tick with body_preview -> must NOT persist body_preview to drain.log.jsonl!
    emitter.emit_tick(
        {
            "own_machine": "core:m1",
            "dry_run": True,
            "checked": 1,
            "queued": [{"id": "m1", "to_addr": "core:m1/t1", "body_preview": "TOP_SECRET_MSG_BODY"}],
            "delivered": [],
            "failed": [],
            "deferred": 0,
            "errors": [],
        }
    )

    captured = capsys.readouterr()
    assert "still failing (2 suppressed" in captured.err
    assert "drain recovered after 4 consecutive errors" in captured.out
    jsonl_text = jsonl_path.read_text(encoding="utf-8")
    assert "TOP_SECRET_MSG_BODY" not in jsonl_text

    # Append matching fan-out line to drain.log -> reader must NOT duplicate it, MUST keep pre-cutover & traceback!
    with text_path.open("a", encoding="utf-8") as fh:
        fh.write(captured.err)

    entries = read_diag_logs(state_dir=tmp_path, sources=["drain"], min_level="info", limit=100)
    details = [e["detail"] for e in entries]
    # Multiline continuation folded into one logical entry
    assert any("delivery failed on t1" in d and "own=core:m1" in d for d in details)
    # Raw traceback preserved even when drain.log.jsonl exists
    assert any("Traceback" in d for d in details)
    # Fan-out summary not duplicated (appears once from JSONL)
    assert sum(1 for e in entries if e.get("event") == "drain_error_summary") == 1
    # Mixed Z and fractional .900Z timestamps sort chronologically
    jsonl_path.write_text(
        json.dumps(
            {
                "ts": "2026-12-16T12:00:00.900Z",
                "source": "drain",
                "level": "error",
                "event": "e_later",
                "detail": "later",
            }
        )
        + "\n"
        + json.dumps(
            {
                "ts": "2026-12-16T12:00:00Z",
                "source": "drain",
                "level": "error",
                "event": "e_earlier",
                "detail": "earlier",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    sorted_entries = read_diag_logs(state_dir=tmp_path, sources=["drain"], min_level="error", event_filter="e_")
    assert [e["event"] for e in sorted_entries] == ["e_earlier", "e_later"]
