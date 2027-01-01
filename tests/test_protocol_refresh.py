"""Tests for role context & protocol reinjection across store, refresh, hub, delivery, and CLI paths."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from herdr_team.agents import AgentProfile
from herdr_team.commands import move as move_cmd
from herdr_team.commands.assign import assign_bead
from herdr_team.commands.messaging import send_message
from herdr_team.commands.move import ResumeRequest, resume_agent
from herdr_team.commands.spawn import SpawnRequest, spawn_worker
from herdr_team.config import RuntimeSettings, TeamConfig, validate_runtime_settings_patch
from herdr_team.hub.migrations import LATEST_SCHEMA_VERSION
from herdr_team.hub_client import HubClient
from herdr_team.hub_server import HubStore, create_app
from tests._asgi import SyncASGITransport
from tests._git_fixtures import copy_git_template
from tests._hc_fixtures import RealisticHcRunner
from tests._hub_fixtures import HUB_TOKEN, _asgi_client, _auth_headers
from tests._spawn_fixtures import FakeBeadsClient

EXPECTED_RUN_USAGE_COLUMNS = {
    "session_new_tokens",
    "session_total_tokens",
    "session_context_tokens",
    "session_context_window",
    "session_compactions",
    "last_reinject_tokens",
    "last_reinject_compactions",
    "protocol_refresh_pending",
    "protocol_refresh_reason",
    "last_reinject_at",
}


def _write_agent_profile(
    agents_dir: Path,
    slug: str,
    *,
    harness: str = "claude",
    model: str = "sonnet",
    role_definition: str = "CORE_ROLE_DEFINITION_TEXT",
    custom_instructions: str = "CUSTOM_INSTRUCTIONS_TEXT",
    body: str = "PROFILE_BODY_TEXT",
) -> Path:
    agents_dir.mkdir(parents=True, exist_ok=True)
    path = agents_dir / f"{slug}.md"
    path.write_text(
        (
            "---\n"
            f"slug: {slug}\n"
            f"name: {slug}\n"
            f"harness: {harness}\n"
            f"model: {model}\n"
            "role: Implementer\n"
            "description: Test agent\n"
            f"role_definition: {role_definition}\n"
            f"custom_instructions: {custom_instructions}\n"
            "groups:\n"
            "  - read\n"
            "  - edit\n"
            "  - command\n"
            "default_machine: local\n"
            "keep_worktree: on_dirty\n"
            "max_hops: 20\n"
            "policy: none\n"
            "---\n"
            f"{body}\n"
        ),
        encoding="utf-8",
    )
    return path


def _sample_profile() -> AgentProfile:
    return AgentProfile(
        name="coder",
        slug="coder",
        harness="claude",
        model="sonnet",
        role="Implementer",
        role_definition="CORE_ROLE_MARKER: Focus on minimal verified edits.",
        custom_instructions="CUSTOM_INST_MARKER: Always report test output.",
        body="BODY_MARKER: Follow repository conventions strictly.",
    )


def _create_running_run(
    store: HubStore,
    *,
    agent: str = "coder",
    machine: str = "dev-host-1",
    terminal: str = "dev-host-1/t1",
    bead_id: str = "",
    project: str = "proj-a",
    is_temp: bool = False,
    harness: str = "claude",
    model: str = "claude-sonnet-4-5",
    repo: str = "/repo",
    lead_addr: str = "dev-host-1/t99",
) -> dict[str, Any]:
    code, run = store.create_run_intent(
        bead_id=bead_id,
        agent=agent,
        machine=machine,
        project=project,
        repo=repo,
        terminal=terminal,
        lead_addr=lead_addr,
        is_temp=is_temp,
        harness=harness,
        model=model,
    )
    assert code in (200, 201)
    updated = store.update_run(run["id"], {"status": "running"})
    assert updated is not None
    return updated


class _SendCapturingHcRunner:
    """Wraps RealisticHcRunner to record every `hc send` wire payload."""

    def __init__(self, inner: RealisticHcRunner, *, fail_statuses: list[dict[str, Any]] | None = None) -> None:
        self.inner = inner
        self.sent: list[tuple[str, str]] = []
        self._fail_statuses = list(fail_statuses or [])

    def __call__(
        self,
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        if len(argv) >= 2 and argv[1] == "send":
            target = argv[-2]
            body = argv[-1]
            self.sent.append((target, body))
            if self._fail_statuses:
                err = self._fail_statuses.pop(0)
                return subprocess.CompletedProcess(argv, 1, stdout=json.dumps({"error": err}), stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")
        return self.inner(argv, input_text=input_text, cwd=cwd)


def test_schema_migration_and_runtime_settings_parity(tmp_path: Path) -> None:
    from herdr_team.hub._store_runs_usage import format_run_usage

    store = HubStore(tmp_path / "schema.db")
    try:
        cols = {str(r[1]) for r in store._conn.execute("PRAGMA table_info(runs)").fetchall()}
        assert EXPECTED_RUN_USAGE_COLUMNS.issubset(cols)
        assert LATEST_SCHEMA_VERSION >= 38

        run = _create_running_run(store)
        assert format_run_usage(run) is None

        updated = store.record_run_usage(
            run["id"],
            {
                "new_tokens": 120_000,
                "total_tokens": 450_000,
                "context_tokens": 100_000,
                "context_window": 200_000,
                "compactions": 1,
            },
            reinject_tokens=250_000,
            reinject_on_compact=True,
        )
        assert updated is not None
        formatted = format_run_usage(updated)
        assert formatted == {
            "tokens": 450_000,
            "new_tokens": 120_000,
            "context_tokens": 100_000,
            "context_window": 200_000,
            "context_pct": 50.0,
            "compactions": 1,
        }
    finally:
        store.close()

    cfg = TeamConfig()
    settings = RuntimeSettings()
    assert cfg.protocol_reinject_tokens == 250_000
    assert cfg.protocol_reinject_on_compact is True
    assert settings.protocol_reinject_tokens == 250_000
    assert settings.protocol_reinject_on_compact is True

    scalars, _ = validate_runtime_settings_patch({"protocol_reinject_tokens": 0, "protocol_reinject_on_compact": False})
    assert scalars["protocol_reinject_tokens"] == "0"
    assert scalars["protocol_reinject_on_compact"] == "0"

    scalars_max, _ = validate_runtime_settings_patch({"protocol_reinject_tokens": 5_000_000})
    assert scalars_max["protocol_reinject_tokens"] == "5000000"

    with pytest.raises(ValueError):
        validate_runtime_settings_patch({"protocol_reinject_tokens": -1})
    with pytest.raises(ValueError):
        validate_runtime_settings_patch({"protocol_reinject_tokens": 5_000_001})

    app = create_app(tmp_path / "settings_http.db", HUB_TOKEN, hub_machine="local", start_scheduler=False)
    with _asgi_client(app) as client:
        resp = client.post(
            "/settings",
            json={"protocol_reinject_tokens": 300_000, "protocol_reinject_on_compact": False},
            headers=_auth_headers(),
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["protocol_reinject_tokens"] == 300_000
        assert body["protocol_reinject_on_compact"] is False


def test_record_run_usage_triggers_at_250k_new_tokens_and_on_compaction(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "usage.db")
    try:
        run = _create_running_run(store)
        run_id = run["id"]

        # 200K new / 900K total must NOT trigger a 250K new-token refresh.
        obs1 = store.record_run_usage(
            run_id,
            {
                "new_tokens": 200_000,
                "total_tokens": 900_000,
                "context_tokens": 150_000,
                "context_window": 200_000,
                "compactions": 0,
            },
            reinject_tokens=250_000,
            reinject_on_compact=True,
        )
        assert obs1 is not None
        assert not obs1["protocol_refresh_pending"]

        # Crossing 250K new tokens DOES trigger.
        obs2 = store.record_run_usage(
            run_id,
            {
                "new_tokens": 250_000,
                "total_tokens": 950_000,
                "context_tokens": 160_000,
                "context_window": 200_000,
                "compactions": 0,
            },
            reinject_tokens=250_000,
            reinject_on_compact=True,
        )
        assert obs2 is not None
        assert bool(obs2["protocol_refresh_pending"]) is True
        assert "token" in str(obs2["protocol_refresh_reason"]).lower()

        acked1 = store.ack_protocol_refresh(
            run_id,
            target_tokens=250_000,
            target_compactions=0,
            reason=str(obs2["protocol_refresh_reason"]),
            refresh_bytes=1200,
            reinject_tokens=250_000,
            reinject_on_compact=True,
        )
        assert acked1 is not None
        assert not acked1["protocol_refresh_pending"]
        assert acked1["last_reinject_tokens"] == 250_000
        assert acked1["last_reinject_compactions"] == 0
        assert acked1["last_reinject_at"]

        # Compaction triggers even when new tokens only grew by 5K.
        obs3 = store.record_run_usage(
            run_id,
            {
                "new_tokens": 255_000,
                "total_tokens": 960_000,
                "context_tokens": 50_000,
                "context_window": 200_000,
                "compactions": 1,
            },
            reinject_tokens=250_000,
            reinject_on_compact=True,
        )
        assert obs3 is not None
        assert bool(obs3["protocol_refresh_pending"]) is True
        assert "compact" in str(obs3["protocol_refresh_reason"]).lower()

        # Ack advances BOTH watermarks so 255K + compaction=1 does not double-fire.
        acked2 = store.ack_protocol_refresh(
            run_id,
            target_tokens=255_000,
            target_compactions=1,
            reason=str(obs3["protocol_refresh_reason"]),
            refresh_bytes=1300,
            reinject_tokens=250_000,
            reinject_on_compact=True,
        )
        assert acked2 is not None
        assert not acked2["protocol_refresh_pending"]
        assert acked2["last_reinject_tokens"] == 255_000
        assert acked2["last_reinject_compactions"] == 1

        obs4 = store.record_run_usage(
            run_id,
            {
                "new_tokens": 260_000,
                "total_tokens": 980_000,
                "context_tokens": 60_000,
                "context_window": 200_000,
                "compactions": 1,
            },
            reinject_tokens=250_000,
            reinject_on_compact=True,
        )
        assert obs4 is not None
        assert not obs4["protocol_refresh_pending"]

        # reinject_tokens=0 and reinject_on_compact=False disable triggers.
        obs_disabled = store.record_run_usage(
            run_id,
            {
                "new_tokens": 1_000_000,
                "total_tokens": 2_000_000,
                "context_tokens": 80_000,
                "context_window": 200_000,
                "compactions": 4,
            },
            reinject_tokens=0,
            reinject_on_compact=False,
        )
        assert obs_disabled is not None
        assert not obs_disabled["protocol_refresh_pending"]
    finally:
        store.close()


def test_ack_preserves_pending_if_newer_compaction_arrived_mid_send(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "mid_send.db")
    try:
        run = _create_running_run(store)
        run_id = run["id"]

        store.record_run_usage(
            run_id,
            {
                "new_tokens": 260_000,
                "total_tokens": 500_000,
                "context_tokens": 120_000,
                "context_window": 200_000,
                "compactions": 1,
            },
            reinject_tokens=250_000,
            reinject_on_compact=True,
        )
        # Newer compaction arrives while the refresh send is in flight.
        store.record_run_usage(
            run_id,
            {
                "new_tokens": 270_000,
                "total_tokens": 520_000,
                "context_tokens": 45_000,
                "context_window": 200_000,
                "compactions": 2,
            },
            reinject_tokens=250_000,
            reinject_on_compact=True,
        )

        acked = store.ack_protocol_refresh(
            run_id,
            target_tokens=260_000,
            target_compactions=1,
            reason="tokens",
            refresh_bytes=900,
            reinject_tokens=250_000,
            reinject_on_compact=True,
        )
        assert acked is not None
        assert acked["last_reinject_tokens"] == 260_000
        assert acked["last_reinject_compactions"] == 1
        assert bool(acked["protocol_refresh_pending"]) is True
    finally:
        store.close()


def test_resumed_run_sentinel_seeds_on_first_observation_and_agy_carryover(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "resume_wm.db")
    try:
        resumed = _create_running_run(store, terminal="dev-host-1/t2")
        seeded = store.seed_resumed_run_watermarks(resumed["id"], sentinel=True)
        assert seeded is not None
        assert seeded["last_reinject_tokens"] == -1
        assert seeded["last_reinject_compactions"] == -1

        first_obs = store.record_run_usage(
            resumed["id"],
            {
                "new_tokens": 600_000,
                "total_tokens": 1_200_000,
                "context_tokens": 100_000,
                "context_window": 200_000,
                "compactions": 3,
            },
            reinject_tokens=250_000,
            reinject_on_compact=True,
        )
        assert first_obs is not None
        assert first_obs["last_reinject_tokens"] == 600_000
        assert first_obs["last_reinject_compactions"] == 3
        assert not first_obs["protocol_refresh_pending"]

        next_obs = store.record_run_usage(
            resumed["id"],
            {
                "new_tokens": 850_000,
                "total_tokens": 1_500_000,
                "context_tokens": 120_000,
                "context_window": 200_000,
                "compactions": 3,
            },
            reinject_tokens=250_000,
            reinject_on_compact=True,
        )
        assert next_obs is not None
        assert bool(next_obs["protocol_refresh_pending"]) is True

        prior = _create_running_run(store, agent="agy-worker", harness="agy", terminal="dev-host-1/t3")
        store._conn.execute(
            """
            UPDATE runs
            SET last_reinject_tokens = ?,
                last_reinject_compactions = ?,
                protocol_refresh_pending = ?,
                protocol_refresh_reason = ?
            WHERE id = ?
            """,
            (300_000, 2, 1, "compaction", prior["id"]),
        )
        store._conn.commit()
        prior_fresh = store.get_run(prior["id"])
        assert prior_fresh is not None

        agy_new = _create_running_run(store, agent="agy-worker", harness="agy", terminal="dev-host-1/t4")
        carried = store.seed_resumed_run_watermarks(agy_new["id"], sentinel=False, prior_run=prior_fresh)
        assert carried is not None
        assert carried["last_reinject_tokens"] == 300_000
        assert carried["last_reinject_compactions"] == 2
        assert bool(carried["protocol_refresh_pending"]) is True
    finally:
        store.close()


def test_build_refresh_text_for_lead_and_worker_includes_fresh_memory_and_rules() -> None:
    from herdr_team.protocol_refresh import build_protocol_refresh_text

    profile = _sample_profile()
    memory = "FRESH_ROLE_MEMORY: Prefer narrow patches."
    rules = "CONTEXT_RULES: Keep migrations idempotent."
    repo_proc = "REPO_PROC: Run pytest before closing bead."

    lead_text = build_protocol_refresh_text(
        profile=profile,
        run={"id": "r-lead", "is_temp": False, "project": "proj-a"},
        is_lead=True,
        reason="compaction",
        role_memory_md=memory,
        context_rules_section=rules,
        repo_proc_md=repo_proc,
    )
    assert "<role-context-refresh" in lead_text
    assert "</role-context-refresh>" in lead_text
    assert "CORE_ROLE_MARKER" in lead_text
    assert "CUSTOM_INST_MARKER" in lead_text
    assert "BODY_MARKER" in lead_text
    assert "Herdr Flock Lead Protocol" in lead_text
    assert memory in lead_text
    assert rules in lead_text
    assert repo_proc in lead_text

    persistent_worker_text = build_protocol_refresh_text(
        profile=profile,
        run={"id": "r-pw", "is_temp": False, "project": "proj-a"},
        is_lead=False,
        reason="tokens",
        role_memory_md=memory,
        context_rules_section=rules,
        repo_proc_md=repo_proc,
    )
    assert "<role-context-refresh" in persistent_worker_text
    assert "Herdr Flock Worker Protocol" in persistent_worker_text
    assert "Herdr Flock Lead Protocol" not in persistent_worker_text
    assert memory in persistent_worker_text
    assert rules in persistent_worker_text
    assert repo_proc in persistent_worker_text

    temp_worker_text = build_protocol_refresh_text(
        profile=profile,
        run={"id": "r-tw", "is_temp": True, "project": "proj-a", "bead_id": "bd-1"},
        is_lead=False,
        reason="tokens",
        role_memory_md=memory,
        context_rules_section=rules,
        repo_proc_md=repo_proc,
    )
    assert "Herdr Flock Worker Protocol" in temp_worker_text
    assert "Herdr Flock Lead Protocol" not in temp_worker_text
    assert memory in temp_worker_text
    assert rules in temp_worker_text
    assert repo_proc in temp_worker_text


def test_build_refresh_text_enforces_12kb_budget_with_priority_drop() -> None:
    from herdr_team.protocol_refresh import MAX_REFRESH_BYTES, build_protocol_refresh_text

    profile = _sample_profile()
    memory = "ROLE_MEM_MARKER " + ("m" * 1500)
    rules = "RULES_MARKER " + ("r" * 2000)
    repo_proc = "REPO_PROC_MARKER " + ("p" * 8000)

    # First pass: core + memory + rules fit <= 12KB; repo_proc overflows and is dropped first.
    trimmed = build_protocol_refresh_text(
        profile=profile,
        run={"id": "r-budget-1", "is_temp": False},
        is_lead=False,
        reason="tokens",
        role_memory_md=memory,
        context_rules_section=rules,
        repo_proc_md=repo_proc,
        max_bytes=MAX_REFRESH_BYTES,
    )
    assert MAX_REFRESH_BYTES == 12_000
    assert len(trimmed.encode("utf-8")) <= MAX_REFRESH_BYTES
    assert "<role-context-refresh" in trimmed
    assert "</role-context-refresh>" in trimmed
    assert "CORE_ROLE_MARKER" in trimmed
    assert "ROLE_MEM_MARKER" in trimmed
    assert "RULES_MARKER" in trimmed
    assert "REPO_PROC_MARKER" not in trimmed
    assert len(trimmed.encode("utf-8")) < len((memory + rules + repo_proc).encode("utf-8"))

    # Second pass: rules + repo_proc exceed budget -> rules dropped/truncated before role_memory_md.
    huge_rules = "RULES_MARKER " + ("\u00e9" * 6000)
    tighter = build_protocol_refresh_text(
        profile=profile,
        run={"id": "r-budget-2", "is_temp": False},
        is_lead=False,
        reason="compaction",
        role_memory_md="ROLE_MEM_MARKER " + ("m" * 2000),
        context_rules_section=huge_rules,
        repo_proc_md="REPO_PROC_MARKER " + ("p" * 6000),
        max_bytes=MAX_REFRESH_BYTES,
    )
    assert len(tighter.encode("utf-8")) <= MAX_REFRESH_BYTES
    assert "CORE_ROLE_MARKER" in tighter
    assert "ROLE_MEM_MARKER" in tighter
    assert "REPO_PROC_MARKER" not in tighter
    assert huge_rules not in tighter


def test_should_skip_refresh_and_defer_oversize_message() -> None:
    from herdr_team.protocol_refresh import (
        MAX_COMBINED_WIRE_BYTES,
        combine_with_refresh,
        should_skip_refresh,
    )

    assert should_skip_refresh("steer", "urgent") is True
    assert should_skip_refresh("send", "/compact") is True
    assert should_skip_refresh("send", "  /status") is True
    assert should_skip_refresh("send", "Please review the diff") is False

    refresh = '<role-context-refresh reason="tokens">body</role-context-refresh>'
    small_body = "Run unit tests."
    combined, included = combine_with_refresh(refresh, small_body, max_combined_bytes=MAX_COMBINED_WIRE_BYTES)
    assert MAX_COMBINED_WIRE_BYTES == 28_000
    assert included is True
    assert refresh in combined
    assert small_body in combined
    assert len(combined.encode("utf-8")) <= MAX_COMBINED_WIRE_BYTES

    huge_body = "x" * MAX_COMBINED_WIRE_BYTES
    deferred, deferred_included = combine_with_refresh(refresh, huge_body, max_combined_bytes=MAX_COMBINED_WIRE_BYTES)
    assert deferred_included is False
    assert deferred == huge_body


def test_apply_refresh_to_send_acks_only_on_send_ok() -> None:
    from herdr_team.protocol_refresh import apply_refresh_to_send

    refresh_text = '<role-context-refresh reason="tokens">PROTOCOL</role-context-refresh>'
    pending_run = {"id": "run-1", "protocol_refresh_pending": 1}
    clean_run = {"id": "run-2", "protocol_refresh_pending": 0}

    prep_calls: list[str] = []
    ack_calls: list[tuple[str, int, int, str, int]] = []
    sent_bodies: list[str] = []

    def _prepare(run_id: str) -> dict[str, Any]:
        prep_calls.append(run_id)
        return {
            "pending": True,
            "refresh_text": refresh_text,
            "target_tokens": 250_000,
            "target_compactions": 1,
            "reason": "tokens",
        }

    def _ack(run_id: str, tokens: int, compactions: int, reason: str, rbytes: int) -> None:
        ack_calls.append((run_id, tokens, compactions, reason, rbytes))

    ok, _, delivered = apply_refresh_to_send(
        pending_run,
        mode="send",
        wire_body="Do work",
        prepare_fn=_prepare,
        ack_fn=_ack,
        send_fn=lambda b: sent_bodies.append(b) or (True, {"ok": True}),
    )
    assert ok is True
    assert delivered is True
    assert prep_calls == ["run-1"]
    assert refresh_text in sent_bodies[-1]
    assert "Do work" in sent_bodies[-1]
    assert ack_calls == [("run-1", 250_000, 1, "tokens", len(refresh_text.encode("utf-8")))]

    ok_fail, _, delivered_fail = apply_refresh_to_send(
        pending_run,
        mode="send",
        wire_body="Do work",
        prepare_fn=_prepare,
        ack_fn=_ack,
        send_fn=lambda b: sent_bodies.append(b) or (False, {"kind": "busy"}),
    )
    assert ok_fail is False
    assert delivered_fail is False
    assert len(ack_calls) == 1

    ok_steer, _, delivered_steer = apply_refresh_to_send(
        pending_run,
        mode="steer",
        wire_body="Urgent",
        prepare_fn=_prepare,
        ack_fn=_ack,
        send_fn=lambda b: sent_bodies.append(b) or (True, {"ok": True}),
    )
    assert ok_steer is True
    assert delivered_steer is False
    assert sent_bodies[-1] == "Urgent"
    assert len(prep_calls) == 2

    ok_slash, _, delivered_slash = apply_refresh_to_send(
        pending_run,
        mode="send",
        wire_body="/compact",
        prepare_fn=_prepare,
        ack_fn=_ack,
        send_fn=lambda b: sent_bodies.append(b) or (True, {"ok": True}),
    )
    assert ok_slash is True
    assert delivered_slash is False
    assert sent_bodies[-1] == "/compact"
    assert len(prep_calls) == 2

    ok_clean, _, delivered_clean = apply_refresh_to_send(
        clean_run,
        mode="send",
        wire_body="Normal",
        prepare_fn=_prepare,
        ack_fn=_ack,
        send_fn=lambda b: sent_bodies.append(b) or (True, {"ok": True}),
    )
    assert ok_clean is True
    assert delivered_clean is False
    assert sent_bodies[-1] == "Normal"
    assert len(prep_calls) == 2

    oversize_body = "x" * 28_001
    ok_over, _, delivered_over = apply_refresh_to_send(
        pending_run,
        mode="send",
        wire_body=oversize_body,
        prepare_fn=_prepare,
        ack_fn=_ack,
        send_fn=lambda b: sent_bodies.append(b) or (True, {"ok": True}),
    )
    assert ok_over is True
    assert delivered_over is False
    assert sent_bodies[-1] == oversize_body
    assert len(ack_calls) == 1


def test_hub_routes_prepare_and_ack_protocol_refresh_and_snapshot_usage(tmp_path: Path) -> None:
    agents_dir = tmp_path / "agents"
    _write_agent_profile(agents_dir, "coder")
    app = create_app(
        tmp_path / "hub.db",
        HUB_TOKEN,
        hub_machine="dev-host-1",
        agents_dir=agents_dir,
        start_scheduler=False,
    )
    store = app.state.store
    hub_client = HubClient("http://testserver", HUB_TOKEN, transport=SyncASGITransport(app))

    with _asgi_client(app) as client:
        run = _create_running_run(store, terminal="dev-host-1/t1")
        run_id = run["id"]
        store.record_run_usage(
            run_id,
            {
                "new_tokens": 260_000,
                "total_tokens": 500_000,
                "context_tokens": 120_000,
                "context_window": 200_000,
                "compactions": 1,
            },
            reinject_tokens=250_000,
            reinject_on_compact=True,
        )

        prep_resp = client.post(f"/runs/{run_id}/protocol-refresh/prepare", headers=_auth_headers())
        assert prep_resp.status_code == 200
        prep = prep_resp.json()
        assert prep["pending"] is True
        assert "<role-context-refresh" in prep["refresh_text"]
        assert prep["target_tokens"] == 260_000
        assert prep["target_compactions"] == 1
        assert prep["reason"]

        via_client = hub_client.prepare_protocol_refresh(run_id)
        assert via_client["pending"] is True
        assert via_client["target_tokens"] == 260_000

        snap_resp = client.get("/snapshot", headers=_auth_headers())
        assert snap_resp.status_code == 200
        snap = snap_resp.json()
        expected_usage = {
            "tokens": 500_000,
            "new_tokens": 260_000,
            "context_tokens": 120_000,
            "context_window": 200_000,
            "context_pct": 60.0,
            "compactions": 1,
        }
        assert snap["terminal_usage"]["dev-host-1/t1"] == expected_usage
        run_entry = next(r for r in snap["runs"] if r["id"] == run_id)
        assert run_entry["usage"] == expected_usage

        ack_res = hub_client.ack_protocol_refresh(
            run_id,
            target_tokens=260_000,
            target_compactions=1,
            reason=prep["reason"],
            refresh_bytes=len(prep["refresh_text"].encode("utf-8")),
        )
        assert ack_res["ok"] is True
        assert not ack_res["run"]["protocol_refresh_pending"]

        events = store.list_run_events(run_id=run_id)
        assert any(ev.get("kind") == "protocol.refreshed" for ev in events)

        prep_after = hub_client.prepare_protocol_refresh(run_id)
        assert prep_after["pending"] is False


def test_usage_probe_manager_throttles_local_and_remote_and_caches_repo_proc(tmp_path: Path) -> None:
    from herdr_team.hub._usage_probe import UsageProbeManager

    agents_dir = tmp_path / "agents"
    _write_agent_profile(agents_dir, "coder")
    app = create_app(
        tmp_path / "probe.db",
        HUB_TOKEN,
        hub_machine="local",
        agents_dir=agents_dir,
        start_scheduler=False,
    )
    store = app.state.store
    try:
        local_run = _create_running_run(store, machine="local", terminal="local/t1", repo="/local/repo")
        remote_run = _create_running_run(store, machine="dev-box", terminal="dev-box/t2", repo="/srv/repo")
        active_runs = [local_run, remote_run]
        snapshot = {
            "machines": [{"name": "dev-box", "state": "connected"}],
            "terminals": [
                {"address": "t1", "state": "live", "status": "idle"},
                {"address": "dev-box/t2", "state": "live", "status": "idle"},
            ],
        }

        now_val = [100.0]
        local_calls = 0
        remote_calls = 0

        def _fake_local(
            runs: Any,
            *,
            terminals_by_addr: Any = None,
            cache: Any = None,
        ) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
            del runs, terminals_by_addr, cache
            nonlocal local_calls
            local_calls += 1
            return (
                {
                    local_run["id"]: {
                        "harness": "claude",
                        "session_path": "/tmp/l.jsonl",
                        "new_tokens": 50_000,
                        "total_tokens": 80_000,
                        "context_tokens": 40_000,
                        "context_window": 200_000,
                        "context_pct": 20.0,
                        "compactions": 0,
                        "file_mtime_ns": 1,
                        "file_size": 100,
                    }
                },
                {"/local/repo": "LOCAL_CACHED_PROC"},
            )

        def _fake_remote(
            machine: str,
            runs: Any,
            *,
            timeout: float = 10.0,
        ) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
            del runs, timeout
            nonlocal remote_calls
            remote_calls += 1
            assert machine == "dev-box"
            return (
                {
                    remote_run["id"]: {
                        "harness": "claude",
                        "session_path": "/srv/r.jsonl",
                        "new_tokens": 260_000,
                        "total_tokens": 400_000,
                        "context_tokens": 110_000,
                        "context_window": 200_000,
                        "context_pct": 55.0,
                        "compactions": 1,
                        "file_mtime_ns": 2,
                        "file_size": 200,
                    }
                },
                {"/srv/repo": "REMOTE_CACHED_PROC_XYZ"},
            )

        mgr = UsageProbeManager(
            app.state.ctx,
            local_probe=_fake_local,
            remote_probe=_fake_remote,
            clock=lambda: now_val[0],
        )
        mgr.refresh(snapshot, active_runs)
        assert local_calls == 1
        assert remote_calls == 1

        # +20s: both local (30s) and remote (60s) are throttled.
        now_val[0] = 120.0
        mgr.refresh(snapshot, active_runs)
        assert local_calls == 1
        assert remote_calls == 1

        # +35s: local refreshes, remote remains throttled.
        now_val[0] = 135.0
        mgr.refresh(snapshot, active_runs)
        assert local_calls == 2
        assert remote_calls == 1

        # +65s: remote refreshes.
        now_val[0] = 165.0
        mgr.refresh(snapshot, active_runs)
        assert local_calls == 3
        assert remote_calls == 2

        # Preparing refresh for remote run uses cached repo_proc with zero remote calls.
        prep = mgr.prepare_refresh_for_run(remote_run["id"])
        assert prep is not None
        assert prep["pending"] is True
        assert "REMOTE_CACHED_PROC_XYZ" in prep["refresh_text"]
        assert remote_calls == 2
    finally:
        store.close()


def test_delivery_drain_batch_piggybacks_refresh_and_retries_on_busy(tmp_path: Path) -> None:
    agents_dir = tmp_path / "agents"
    _write_agent_profile(agents_dir, "coder")
    sent_payloads: list[str] = []
    attempts = 0

    def _sender(_addr: str, body: str) -> tuple[bool, dict[str, Any]]:
        nonlocal attempts
        attempts += 1
        sent_payloads.append(body)
        if attempts == 1:
            return False, {"kind": "status_mismatch", "message": "terminal is busy"}
        return True, {"ok": True}

    app = create_app(
        tmp_path / "drain.db",
        HUB_TOKEN,
        hub_machine="dev-host-1",
        agents_dir=agents_dir,
        hc_sender=_sender,
        start_scheduler=False,
    )
    store = app.state.store
    with _asgi_client(app) as client:
        run = _create_running_run(store, terminal="dev-host-1/t1")
        store.record_run_usage(
            run["id"],
            {
                "new_tokens": 260_000,
                "total_tokens": 400_000,
                "context_tokens": 100_000,
                "context_window": 200_000,
                "compactions": 0,
            },
            reinject_tokens=250_000,
            reinject_on_compact=True,
        )
        msg = store.post_message(
            from_addr="dev-host-1/t99",
            to_addr="dev-host-1/t1",
            body="Please run pytest",
            run_id=run["id"],
            kind="request",
            mode="send",
            status="queued",
        )
        snapshot = {
            "machines": [],
            "terminals": [{"address": "t1", "state": "live", "status": "idle"}],
        }

        resp1 = client.post("/messages/deliver", json=snapshot, headers=_auth_headers())
        assert resp1.status_code == 200
        assert len(sent_payloads) == 1
        assert "<role-context-refresh" in sent_payloads[0]
        assert "Please run pytest" in sent_payloads[0]
        run_after_busy = store.get_run(run["id"])
        assert run_after_busy is not None
        assert bool(run_after_busy["protocol_refresh_pending"]) is True

        # Clear retry backoff so tick 2 executes immediately.
        store.update_message(msg["id"], {"next_retry_at": "2020-01-01T00:00:00+00:00"})

        resp2 = client.post("/messages/deliver", json=snapshot, headers=_auth_headers())
        assert resp2.status_code == 200
        assert len(sent_payloads) == 2
        assert "<role-context-refresh" in sent_payloads[1]
        assert "Please run pytest" in sent_payloads[1]
        msg_final = store.get_message(msg["id"])
        assert msg_final is not None and msg_final["status"] == "delivered"
        run_after_ok = store.get_run(run["id"])
        assert run_after_ok is not None
        assert not run_after_ok["protocol_refresh_pending"]
        assert run_after_ok["last_reinject_tokens"] == 260_000


def test_direct_team_send_and_assign_piggyback_and_skip_steer_and_slash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    for var in ("HC_TERMINAL_ID", "TEAM_AGENT_NAME", "TEAM_RUN_ID", "TEAM_LEAD_ADDR", "TEAM_PROJECT", "TEAM_IS_TEMP"):
        monkeypatch.delenv(var, raising=False)

    agents_dir = tmp_path / "agents"
    _write_agent_profile(agents_dir, "coder")
    cfg = TeamConfig(
        default_machine="local",
        hub_machine="local",
        worktree_root=str(tmp_path / "wt"),
        default_repo=str(tmp_path / "repo"),
        agents_dir=str(agents_dir),
    )
    app = create_app(
        tmp_path / "direct.db",
        HUB_TOKEN,
        hub_machine="local",
        agents_dir=agents_dir,
        start_scheduler=False,
    )
    store = app.state.store
    hub = HubClient("http://testserver", HUB_TOKEN, transport=SyncASGITransport(app))
    bd = FakeBeadsClient({"bd-2": {"title": "Second bead", "description": "Details"}})

    run = _create_running_run(
        store,
        agent="coder",
        machine="core:local-core-1",
        terminal="core:local-core-1/t2",
        lead_addr="core:local-core-1/t1",
        project="proj-a",
        is_temp=False,
    )
    store.record_run_usage(
        run["id"],
        {
            "new_tokens": 260_000,
            "total_tokens": 500_000,
            "context_tokens": 110_000,
            "context_window": 200_000,
            "compactions": 1,
        },
        reinject_tokens=250_000,
        reinject_on_compact=True,
    )

    inner_hc = RealisticHcRunner(
        terminals=[
            {
                "address": "t2",
                "state": "live",
                "status": "idle",
                "labels": {
                    "team.run": run["id"],
                    "team.agent": "coder",
                    "team.project": "proj-a",
                    "team.persistent": "1",
                    "team.parent": "t1",
                },
            }
        ],
        core_id="local-core-1",
        core_name="local",
    )
    hc = _SendCapturingHcRunner(inner_hc)

    try:
        send_message(
            target="local/t2",
            message="Urgent steer note",
            hub_client=hub,
            bd_client=bd,
            mode="steer",
            from_addr="core:local-core-1/t1",
            hc_runner=hc,
            hub_machine="local",
        )
        assert "<role-context-refresh" not in hc.sent[-1][1]
        assert bool(store.get_run(run["id"])["protocol_refresh_pending"]) is True

        send_message(
            target="local/t2",
            message="/compact",
            hub_client=hub,
            bd_client=bd,
            mode="send",
            from_addr="core:local-core-1/t1",
            hc_runner=hc,
            hub_machine="local",
        )
        assert hc.sent[-1][1] == "/compact"
        assert bool(store.get_run(run["id"])["protocol_refresh_pending"]) is True

        send_message(
            target="local/t2",
            message="Run checks now",
            hub_client=hub,
            bd_client=bd,
            mode="send",
            from_addr="core:local-core-1/t1",
            hc_runner=hc,
            hub_machine="local",
        )
        assert "<role-context-refresh" in hc.sent[-1][1]
        assert "Run checks now" in hc.sent[-1][1]
        after_send = store.get_run(run["id"])
        assert after_send is not None and not after_send["protocol_refresh_pending"]
        assert after_send["last_reinject_tokens"] == 260_000
        assert after_send["last_reinject_compactions"] == 1

        # Trigger again and verify direct `team assign` piggybacks and acks.
        store.record_run_usage(
            run["id"],
            {
                "new_tokens": 520_000,
                "total_tokens": 900_000,
                "context_tokens": 130_000,
                "context_window": 200_000,
                "compactions": 1,
            },
            reinject_tokens=250_000,
            reinject_on_compact=True,
        )
        assign_bead(
            agent_name="coder",
            bead_id="bd-2",
            cfg=cfg,
            bd_client=bd,
            hub_client=hub,
            project="proj-a",
            hc_runner=hc,
        )
        assert "<role-context-refresh" in hc.sent[-1][1]
        assert "bd-2" in hc.sent[-1][1]
        after_assign = store.get_run(run["id"])
        assert after_assign is not None and not after_assign["protocol_refresh_pending"]
        assert after_assign["last_reinject_tokens"] == 520_000
        assert after_assign["last_reinject_compactions"] == 1
    finally:
        store.close()


def test_spawn_resume_seeds_sentinel_and_agy_fast_resume_carries_watermarks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    for var in ("TEAM_IS_TEMP", "HC_TERMINAL_ID", "TEAM_RUN_ID", "TEAM_AGENT_NAME", "TEAM_LEAD_ADDR", "TEAM_PROJECT"):
        monkeypatch.delenv(var, raising=False)

    agents_dir = tmp_path / "agents"
    _write_agent_profile(agents_dir, "coder", harness="claude", model="sonnet")
    _write_agent_profile(agents_dir, "agy-worker", harness="agy", model="gemini-2.5-pro")
    repo = tmp_path / "repo"
    copy_git_template(repo)

    cfg = TeamConfig(
        default_machine="local",
        hub_machine="local",
        worktree_root=str(tmp_path / "wt"),
        default_repo=str(repo),
        agents_dir=str(agents_dir),
    )
    app = create_app(
        tmp_path / "spawn_resume.db",
        HUB_TOKEN,
        hub_machine="local",
        agents_dir=agents_dir,
        start_scheduler=False,
    )
    store = app.state.store
    hub = HubClient("http://testserver", HUB_TOKEN, transport=SyncASGITransport(app))
    bd = FakeBeadsClient({"bd-1": {"title": "Resume task"}})
    hc = RealisticHcRunner(core_id="local-core-1", core_name="local")

    try:
        spawned = spawn_worker(
            SpawnRequest(
                agent="coder",
                bead_id="",
                cfg=cfg,
                hub_client=hub,
                bd_client=bd,
                on="local",
                repo=str(repo),
                project="proj-a",
                is_persistent=True,
                no_worktree=True,
                resume_session="sess-claude-123",
                hc_runner=hc,
                agent_dirs=[agents_dir],
                launch_probe_delay_sec=0.0,
            )
        )
        spawned_run_id = spawned["run"]["id"]
        spawned_run = store.get_run(spawned_run_id)
        assert spawned_run is not None
        assert spawned_run["last_reinject_tokens"] == -1
        assert spawned_run["last_reinject_compactions"] == -1

        old_agy = _create_running_run(
            store,
            agent="agy-worker",
            machine="core:local-core-1",
            terminal="core:local-core-1/t10",
            lead_addr="core:local-core-1/t99",
            harness="agy",
            model="gemini-2.5-pro",
            repo=str(repo),
            project="proj-a",
            is_temp=False,
        )
        store._conn.execute(
            """
            UPDATE runs
            SET last_reinject_tokens = ?,
                last_reinject_compactions = ?,
                protocol_refresh_pending = ?,
                protocol_refresh_reason = ?
            WHERE id = ?
            """,
            (300_000, 2, 1, "compaction", old_agy["id"]),
        )
        store._conn.commit()
        hc.terminals.append(
            {
                "address": "t10",
                "state": "live",
                "status": "idle",
                "cwd": str(repo),
                "foreground": {"pid": 9910, "argv": ["agy"]},
                "labels": {
                    "team.run": old_agy["id"],
                    "team.agent": "agy-worker",
                    "team.project": "proj-a",
                    "team.persistent": "1",
                    "team.parent": "t99",
                },
            }
        )

        monkeypatch.setattr(
            move_cmd,
            "extract_member_session",
            lambda *args, **kwargs: {
                "ok": True,
                "harness": "agy",
                "session_id": "agy-sess-123",
                "session_path": str(tmp_path / "agy-transcript.jsonl"),
                "session_verified": True,
                "session_cwd": str(repo),
                "turns": [("user", "continue")],
            },
        )
        monkeypatch.setattr(
            move_cmd,
            "materialize_member_session",
            lambda *args, **kwargs: {
                "mode": "fast_path",
                "resume_session": "agy-sess-123",
                "resume_prompt": "",
                "turns_written": 0,
            },
        )

        resumed = resume_agent(
            ResumeRequest(
                target="local/t10",
                cfg=cfg,
                hub_client=hub,
                bd_client=bd,
                hc_runner=hc,
                agent_dirs=[agents_dir],
                launch_probe_delay_sec=0.0,
            )
        )
        assert resumed["ok"] is True
        assert resumed["fast_path"] is True
        new_agy_run_id = resumed["run"]["id"]
        new_agy_run = store.get_run(new_agy_run_id)
        assert new_agy_run is not None
        assert new_agy_run["last_reinject_tokens"] == 300_000
        assert new_agy_run["last_reinject_compactions"] == 2
        assert bool(new_agy_run["protocol_refresh_pending"]) is True
    finally:
        store.close()
