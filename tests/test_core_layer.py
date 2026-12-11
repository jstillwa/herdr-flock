"""Unit tests for the pure core layer (errors, time, stage_labels, atomic_io)."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from herdr_team import _repo_knowledge_git, _worktree_trust, beads, core, hub_client, identity
from herdr_team.commands import _common as cmd_common
from herdr_team.core import HUB_API_VERSION, MAX_QUESTION_CHARS, atomic_io, errors, stage_labels, time
from herdr_team.hub import context as hub_context
from herdr_team.hub import http as hub_http
from herdr_team.hub import webhook_catalog


def test_core_reexport_identities() -> None:
    assert core.HUB_API_VERSION == HUB_API_VERSION == hub_context.HUB_API_VERSION
    assert core.MAX_QUESTION_CHARS == MAX_QUESTION_CHARS == cmd_common.MAX_QUESTION_CHARS == 700
    assert errors.BadRequestError is errors._BadRequest
    assert errors.ConflictError is errors._Conflict
    assert errors.CliError is cmd_common.CliError
    assert errors.BeadsError is beads.BeadsError
    assert errors.HubError is hub_client.HubError
    assert time.utc_iso is identity._utc_iso
    assert stage_labels.is_reserved_stage_label is cmd_common.is_reserved_stage_label
    assert stage_labels.strip_stage_labels is cmd_common._strip_stage_labels


def test_hub_split_modules_basic_behavior() -> None:
    assert hub_http.validate_chosen_json("[0, 2]") == "[0, 2]"
    assert hub_http._parse_lease_sec(None, default=15.0) == 15.0
    assert hub_http._etag_matches('W/"rev-1"', '"rev-1"') is True
    prompt_ev, display_ev, headers = webhook_catalog._resolve_webhook_event_metadata(
        {"x-github-event": "push"},
        {"event": "deploy"},
    )
    assert prompt_ev == "deploy"
    assert display_ev == "deploy"
    assert headers == {"x-github-event": "push"}


def test_core_time_utc_iso_and_parse_iso() -> None:
    dt = datetime(2026, 12, 3, 1, 2, 3, tzinfo=UTC)
    assert time.utc_iso(dt) == "2026-12-03T01:02:03+00:00"
    assert time.utc_iso(0) == "1970-01-01T00:00:00+00:00"
    assert time.utc_iso(0.5) == "1970-01-01T00:00:00.500000+00:00"
    now_str = time.utc_iso()
    assert time.parse_iso(now_str).tzinfo is not None
    naive_parsed = time.parse_iso("2026-12-03T01:02:03")
    assert naive_parsed == dt


def test_core_atomic_io_writes_replaces_and_cleans_up_on_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "nested" / "secret.json"
    out = atomic_io.atomic_write_text(target, '{"ok": true}\n', prefix=".test-", mode=0o600, fsync=True)
    assert out == target
    assert target.read_text(encoding="utf-8") == '{"ok": true}\n'
    if os.name == "posix":
        assert stat.S_IMODE(target.stat().st_mode) == 0o600

    # Replace failure cleans up the temp file and leaves the previous file untouched.
    def boom(_src: Path, _dst: Path) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="replace failed"):
        atomic_io.atomic_write_text(target, '{"ok": false}\n', prefix=".test-")
    assert target.read_text(encoding="utf-8") == '{"ok": true}\n'
    leftovers = [p.name for p in target.parent.iterdir() if p.name.startswith(".test-")]
    assert leftovers == []


def test_core_stage_labels_collect_and_strip() -> None:
    assert stage_labels.is_reserved_stage_label("stage:review")
    assert stage_labels.is_reserved_stage_label("review")
    assert not stage_labels.is_reserved_stage_label("area:core")

    collected = stage_labels.collect_stage_labels(
        ["area:core", "review", "stage:review", "stage:failed", "review"],
        exclude="stage:review",
    )
    assert collected == ["review", "stage:failed"]

    calls: list[dict[str, Any]] = []

    class _FakeBd:
        def update_issue(self, bead_id: str, actor: str | None = None, **patch: Any) -> dict[str, Any]:
            calls.append({"bead_id": bead_id, "actor": actor, **patch})
            return {"id": bead_id, "labels": ["area:core", "stage:review"]}

    removed, updated = stage_labels.strip_stage_labels(
        _FakeBd(),
        "bd-1",
        labels=["area:core", "review", "stage:review"],
        exclude="stage:review",
        actor="worker",
    )
    assert removed == ["review"]
    assert updated == {"id": "bd-1", "labels": ["area:core", "stage:review"]}
    assert calls == [{"bead_id": "bd-1", "actor": "worker", "remove_labels": ["review"]}]


def test_embedded_atomic_snippets_start_with_future_annotations_and_run_on_python3(tmp_path: Path) -> None:
    expected_prefix = "from __future__ import annotations\n"
    assert _repo_knowledge_git._REMOTE_WRITE_PY.startswith(expected_prefix)
    for name, snippet in _worktree_trust.SNIPPETS.items():
        assert snippet.startswith(expected_prefix), f"{name} trust snippet missing future annotations"

    py_bins = [sys.executable]
    sys_py3 = Path("/usr/bin/python3")
    if sys_py3.is_file() and str(sys_py3) != sys.executable:
        py_bins.append(str(sys_py3))

    for idx, py_bin in enumerate(py_bins):
        repo_dir = tmp_path / f"repo-{idx}"
        repo_dir.mkdir()
        proc_rk = subprocess.run(
            [
                py_bin,
                "-c",
                _repo_knowledge_git._REMOTE_WRITE_PY,
                str(repo_dir),
                json.dumps({".agent/project/NOTE.md": "# Note\n"}),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc_rk.returncode == 0, f"{py_bin} _REMOTE_WRITE_PY failed: {proc_rk.stderr}"
        assert (repo_dir / ".agent" / "project" / "NOTE.md").read_text(encoding="utf-8") == "# Note\n"

        home_dir = tmp_path / f"home-{idx}"
        home_dir.mkdir()
        env = {**os.environ, "HOME": str(home_dir)}
        for name, snippet in _worktree_trust.SNIPPETS.items():
            if name == "codex" and py_bin == str(sys_py3):
                # codex snippet uses stdlib tomllib (3.11+); verify future import still parses under 3.9.
                parse_proc = subprocess.run(
                    [py_bin, "-c", "import ast, sys; ast.parse(sys.stdin.read())"],
                    input=snippet,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                assert parse_proc.returncode == 0, f"{py_bin} ast.parse({name}) failed: {parse_proc.stderr}"
                continue
            proc_trust = subprocess.run(
                [py_bin, "-c", snippet, json.dumps([str(repo_dir)])],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            assert proc_trust.returncode == 0, f"{py_bin} {name} snippet failed: {proc_trust.stderr}"
