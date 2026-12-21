"""Tests for Wave 3 CLI single-source primitives and dead-surface cleanup (INV-CLI-10, INV-CLI-11)."""

from __future__ import annotations

import ast
import re
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest

from herdr_team import (
    _delivery_helpers,
    _herdr_harness,
    _hub_client_base,
    _hub_client_core,
    _hub_client_ops,
    _runbook_extract,
    _runbook_ops,
    _runtime_fingerprint,
    _terminal_helpers,
    activity,
    assignments,
    config,
    hub_client,
    session_conv,
    terminals,
    worktrees,
)
from herdr_team.agents import AgentProfile
from herdr_team.commands import _move_prepare, assign
from herdr_team.commands._move_preflight import ResolvedTarget
from herdr_team.config import TeamConfig
from herdr_team.core import time as core_time
from herdr_team.core.errors import HubError

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_extract_model_arg_consistent_across_callers() -> None:
    assert _runtime_fingerprint.extract_model_arg(["--model", "first", "-m", "second"]) == "second"
    assert _runtime_fingerprint.extract_model_arg(["--model=first", "--model="]) == "first"
    assert _runtime_fingerprint.extract_model_arg(["-m", "first", "-m", ""]) == "first"
    assert _runtime_fingerprint.extract_model_arg(["--model"], default="fallback") == "fallback"
    assert _runtime_fingerprint.extract_model_arg(["-m=inline-win", "--verbose"]) == "inline-win"

    argv = ["--model", "first", "--model=", "-m", "final-model"]
    profile = AgentProfile(
        slug="coder",
        name="Coder",
        harness="claude",
        model="base-model",
        role="dev",
        extra_args=tuple(argv),
    )
    assert _runtime_fingerprint.effective_runtime_settings(profile)["model"] == "final-model"

    term = {"address": "core:a/t1", "foreground": {"argv": ["claude", *argv]}}
    assert _runtime_fingerprint.extract_runtime_from_terminal(term)["model"] == "final-model"

    target = ResolvedTarget(
        canon_terminal="core:a/t1",
        route_terminal="core:a/t1",
        bare_id="t1",
        src_machine="core:a",
        src_hc_on="core:a",
        detail={},
        run=None,
        labels={},
        src_harness="claude",
        source_cwd="/repo",
        cwds=["/repo"],
        fg_argv=argv,
        pid=123,
        fg_pid=123,
        is_lead=False,
        is_persistent=False,
        bead_id="",
        project="",
        lead_addr="",
        title="",
        agent_slug="",
        is_live=True,
    )
    prof, _, _, _, _ = _move_prepare._resolve_member_profile(
        target,
        cfg=TeamConfig(),
        hub_client=None,  # type: ignore[arg-type]
        agent_dirs=[],
        override_harness=None,
        override_model=None,
        override_thinking=None,
        cli_bypass=False,
    )
    assert prof.model == "final-model"


def test_core_time_normalizes_offsets_to_utc() -> None:
    plus_two = timezone(timedelta(hours=2))
    aware = datetime(2026, 12, 21, 12, 0, 0, tzinfo=plus_two)
    assert core_time.normalize_utc(aware) == datetime(2026, 12, 21, 10, 0, 0, tzinfo=UTC)
    assert core_time.utc_iso(aware) == "2026-12-21T10:00:00+00:00"
    assert core_time.parse_iso("2026-12-21T12:00:00+02:00") == datetime(2026, 12, 21, 10, 0, 0, tzinfo=UTC)
    assert core_time.parse_iso("2026-12-21T10:00:00") == datetime(2026, 12, 21, 10, 0, 0, tzinfo=UTC)


def test_build_ack_payload_store_and_hub_client_shapes() -> None:
    store_payload = _delivery_helpers._build_ack_payload(
        status="queued",
        claim_token="tok-1",
        last_error="busy",
        recipient_addr="core:a/t1",
        local_machine="core:a",
        max_attempts=5,
        consume_attempt=False,
        next_retry_at="2026-12-21T10:01:00+00:00",
        bounced_to=None,
        to_addr="core:a/t2",
        to_agent=None,
        project="proj",
    )
    assert store_payload == {
        "status": "queued",
        "claim_token": "tok-1",
        "last_error": "busy",
        "recipient_addr": "core:a/t1",
        "local_machine": "core:a",
        "max_attempts": 5,
        "consume_attempt": False,
        "next_retry_at": "2026-12-21T10:01:00+00:00",
        "bounced_to": None,
        "to_addr": "core:a/t2",
        "project": "proj",
    }

    client_payload = _delivery_helpers._build_ack_payload(
        status="delivered",
        claim_token="tok-2",
        recipient_addr="core:a/t1",
        bounced_to=None,
        for_hub_client=True,
    )
    assert "local_machine" not in client_payload
    assert "recipient_addr" not in client_payload
    assert "bounced_to" not in client_payload
    assert client_payload["delivered_to"] == "core:a/t1"

    class _FakeStore:
        def __init__(self) -> None:
            self._pending_message_acks: dict[str, dict[str, Any]] = {}
            self.calls: list[tuple[str, dict[str, Any]]] = []

        def ack_message_delivery(self, msg_id: str, **kwargs: Any) -> tuple[int, dict[str, Any]]:
            self.calls.append((msg_id, kwargs))
            return 200, {"id": msg_id, "status": kwargs["status"]}

    store = _FakeStore()
    _delivery_helpers.record_pending_ack(
        store,
        "m-1",
        status="delivered",
        claim_token="tok-3",
        recipient_addr="core:a/t1",
        to_addr="core:a/t1",
        project="alpha",
    )
    delivered, failed, errors = _delivery_helpers.flush_pending_message_acks(store, local_machine="core:a")
    assert len(delivered) == 1
    assert failed == []
    assert errors == []
    assert store.calls[0][1]["to_addr"] == "core:a/t1"
    assert store.calls[0][1]["project"] == "alpha"
    assert "to_agent" not in store.calls[0][1]


def test_hub_transport_handle_response_shared_by_hub_client() -> None:
    handle = _hub_client_base.HubTransport.handle_response
    assert handle(httpx.Response(200, json={"ok": True})) == {"ok": True}
    assert handle(httpx.Response(204)) is None
    assert handle(httpx.Response(200, content=b"")) is None
    with pytest.raises(HubError) as err:
        handle(httpx.Response(404, json={"detail": "missing"}))
    assert err.value.status_code == 404
    with pytest.raises(HubError) as bad_json:
        handle(httpx.Response(200, content=b"not-json"))
    assert "Invalid JSON" in bad_json.value.detail

    with hub_client.HubClient(
        "http://hub.local",
        "tok",
        transport=httpx.MockTransport(lambda req: httpx.Response(204)),
    ) as client:
        assert client._request("DELETE", "/messages/m-1") is None


def test_assignments_uses_canonical_shell_agents() -> None:
    assert not hasattr(assignments, "_SHELL_AGENTS")
    assert assignments.SHELL_AGENTS is terminals.SHELL_AGENTS
    for shell in ("sh", "bash", "zsh", "fish", "pwsh", "dash", "nu", "ksh", "csh", "tcsh"):
        entry = assignments._normalize_terminal_entry(
            {"address": "core:a/t1", "state": "live", "program": {"key": shell}}
        )
        assert entry["live"] is False, shell
    claude_entry = assignments._normalize_terminal_entry(
        {"address": "core:a/t1", "state": "live", "program": {"key": "claude"}}
    )
    assert claude_entry["live"] is True
    rows = assignments.build_assignment_rows(
        beads=[{"id": "bd-1", "title": "Test", "status": "in_progress"}],
        runs=[{"id": "run-1", "bead_id": "bd-1", "status": "running", "terminal": "core:a/t1", "agent": "coder"}],
        terminals=[{"address": "core:a/t1", "state": "live", "program": {"key": "nu"}}],
    )
    assert len(rows) == 1
    assert rows[0]["terminal_live"] is False


def test_format_assign_result_branches() -> None:
    base = {"bead_id": "bd-1", "agent": "coder", "terminal": "core:a/t1"}
    assert assign._format_assign_result(base) == "Assigned bd-1 to coder (core:a/t1)"
    assert assign._format_assign_result({**base, "spawned": True}) == "Assigned bd-1 to coder (core:a/t1) [spawned]"
    assert assign._format_assign_result({**base, "queued": True}) == "Assigned bd-1 to coder (core:a/t1) [queued]"
    assert (
        assign._format_assign_result({**base, "error": "fail", "detail": "boom"})
        == "Assigned bd-1 to coder (core:a/t1) [error: boom]"
    )
    assert (
        assign._format_assign_result({**base, "error": "busy", "queued": True, "delivery_error": "draft"})
        == "Assigned bd-1 to coder (core:a/t1) [queued: draft]"
    )


def test_dead_surfaces_removed() -> None:
    assert not hasattr(session_conv, "merge")
    for name in (
        "_auto_commit_worktree",
        "_inspect_residual_dirty_paths",
        "_missing_worktree_teardown",
        "_parse_porcelain_path",
    ):
        assert not hasattr(worktrees, name)
    assert not hasattr(_runbook_extract, "_sanitize_slug")
    for name in ("_sanitize_slug", "_collect_descendants", "_collect_subtree_blocks", "_make_node_id"):
        assert not hasattr(_runbook_ops, name)
    assert not hasattr(_terminal_helpers, "infer_local_machine_for_snapshot")
    assert not hasattr(terminals, "infer_local_machine_for_snapshot")
    for name in ("_CLAUDE_SUBAGENT_TOOLS", "_MAX_CLAUDE_TAIL_BYTES", "_PI_MAX_AGE_SEC"):
        assert not hasattr(activity, name)


def test_single_toml_string_escaper_definition() -> None:
    assert _herdr_harness._toml_basic_str is config._toml_str
    escaper_defs = [
        path.relative_to(REPO_ROOT).as_posix()
        for path in sorted((REPO_ROOT / "src" / "herdr_team").rglob("*.py"))
        if "0xD800 <= code <= 0xDFFF" in path.read_text(encoding="utf-8")
    ]
    assert escaper_defs == ["src/herdr_team/config.py"]


def test_hub_client_retarget_delivery_delegates_to_messages_client() -> None:
    assert not hasattr(_hub_client_ops.ResourcesClient, "retarget_delivery")
    assert hasattr(_hub_client_core.MessagesClient, "retarget_delivery")

    owners = [
        attr
        for attr, _cls, methods in hub_client._CLIENT_FACADE_SPECS
        for item in methods
        if (item[0] if isinstance(item, tuple) else item) == "retarget_delivery"
    ]
    assert owners == ["messages"]

    seen: list[tuple[tuple[object, ...], dict[str, object]]] = []
    sentinel = {"messages": 1, "questions": 0}
    with hub_client.HubClient(
        "http://hub.local", "tok", transport=httpx.MockTransport(lambda r: httpx.Response(200))
    ) as hub:

        def _fake(*args: object, **kwargs: object) -> dict[str, int]:
            seen.append((args, kwargs))
            return sentinel

        hub.messages.retarget_delivery = _fake  # type: ignore[method-assign]
        assert hub.retarget_delivery(["core:a/t1"], "core:b/t2", "core:b", project="proj") is sentinel
    assert seen == [((["core:a/t1"], "core:b/t2", "core:b"), {"project": "proj"})]


def _extract_module_all(tree: ast.Module) -> set[str] | None:
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if "__all__" in targets and isinstance(node.value, (ast.List, ast.Tuple)):
                return {
                    elt.value for elt in node.value.elts if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                }
    return None


def test_no_private_noqa_f401_reexports_outside_all() -> None:
    noqa_f401_re = re.compile(r"#\s*noqa:\s*[^#\n]*\bF401\b")
    # Legacy private helpers re-exported on herdr_team.cli for direct test imports.
    allowed_legacy: set[tuple[str, str]] = {
        ("src/herdr_team/cli.py", "_format_herdr_runtime_override"),
        ("src/herdr_team/cli.py", "_format_lead_instructions"),
        ("src/herdr_team/cli.py", "_is_queueable_send_error"),
        ("src/herdr_team/cli.py", "_resolve_send_target"),
        ("src/herdr_team/cli.py", "_snapshot_terminal_status"),
        ("src/herdr_team/cli.py", "_target_terminal_status"),
    }
    violations: list[str] = []
    for path in sorted((REPO_ROOT / "src" / "herdr_team").rglob("*.py")):
        rel = path.relative_to(REPO_ROOT).as_posix()
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        tree = ast.parse(text, filename=rel)
        all_names = _extract_module_all(tree)
        if all_names is None:
            continue
        for node in tree.body:
            if not isinstance(node, (ast.ImportFrom, ast.Import)):
                continue
            for alias in node.names:
                bound = alias.asname or alias.name.split(".", 1)[0]
                if not bound.startswith("_") or bound in all_names or (rel, bound) in allowed_legacy:
                    continue
                alias_line = getattr(alias, "lineno", node.lineno)
                if 1 <= alias_line <= len(lines) and noqa_f401_re.search(lines[alias_line - 1]):
                    violations.append(f"{rel}:{alias_line} -> {bound}")
    assert not violations, "Private # noqa: F401 re-exports missing from __all__:\n" + "\n".join(violations)
