"""Tests for local structured diagnostic logging (hub, subprocess, CLI, and `team logs`)."""

from __future__ import annotations

import json
import logging
import os
import stat
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from herdr_team import cli, herdr
from herdr_team.config import TeamConfig
from herdr_team.core.diag_log import (
    OwnerOnlyRotatingFileHandler,
    append_jsonl_event,
    build_diag_record,
    parse_since_arg,
    read_diag_logs,
    sanitize_diag_text,
    sanitize_diag_url,
    summarize_diag_logs,
)
from herdr_team.hub.app import create_app
from herdr_team.hub.logging_setup import configure_hub_logging, detach_hub_logging

HUB_TOKEN = "test-diag-hub-secret-token"


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    assert path.is_file(), f"Expected JSONL log file at {path}"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_diag_redaction_and_url_sanitization() -> None:
    raw = "Authorization: Bearer supersecret12345 token=abc999 api_key=sk-live-xyz\nsecond line"
    cleaned = sanitize_diag_text(raw)
    assert "supersecret12345" not in cleaned
    assert "abc999" not in cleaned
    assert "sk-live-xyz" not in cleaned
    assert "\n" not in cleaned
    assert "[REDACTED]" in cleaned

    url = "http://user:pass@127.0.0.1:8421/snapshot?token=secret&foo=bar#frag"
    assert sanitize_diag_url(url) == "http://127.0.0.1:8421/snapshot"
    assert sanitize_diag_url("/v0/beads?limit=50#top") == "/v0/beads"


def test_owner_only_rotating_file_handler_permissions_and_rotation(tmp_path: Path) -> None:
    log_path = tmp_path / "state" / "hub.log.jsonl"
    handler = OwnerOnlyRotatingFileHandler(str(log_path), maxBytes=250, backupCount=2, encoding="utf-8")
    try:
        for idx in range(15):
            rec = logging.LogRecord(
                name="herdr_team.hub_server",
                level=logging.ERROR,
                pathname=__file__,
                lineno=1,
                msg=f"error entry number {idx} " + ("x" * 30),
                args=(),
                exc_info=None,
            )
            handler.emit(rec)
    finally:
        handler.close()

    assert log_path.is_file()
    assert Path(f"{log_path}.1").is_file()
    if os.name == "posix":
        mode = stat.S_IMODE(log_path.stat().st_mode)
        assert mode == 0o600


def test_hub_logs_504_timeout_401_auth_slow_request_and_bd_error(tmp_path: Path) -> None:
    log_path = tmp_path / "hub.log.jsonl"

    def _timeout_hc(_args: list[str]) -> dict[str, Any]:
        raise subprocess.TimeoutExpired(["hc", "ls", "--all", "--json"], 15.0)

    class _FailingBd:
        def list_issues(self, **_kwargs: Any) -> list[dict[str, Any]]:
            time.sleep(0.06)
            raise RuntimeError("bd serve timed out after 15s")

    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        start_scheduler=False,
        discover_identity=False,
        agents_dir=tmp_path / "agents",
        teams_dir=tmp_path / "teams",
        hc_runner=_timeout_hc,
        bd_client=_FailingBd(),
        log_file=log_path,
        log_level="INFO",
        slow_request_ms=30.0,
    )

    headers = {"Authorization": f"Bearer {HUB_TOKEN}"}
    with TestClient(app) as client:
        # 1) Unauthorized 401 should log without leaking the presented bearer token.
        bad_tok = "wrong-secret-token-value-999"
        r401 = client.get("/healthz", headers={"Authorization": f"Bearer {bad_tok}"})
        assert r401.status_code == 401

        # 2) Subprocess TimeoutExpired -> 504 logged with command and detail.
        r504 = client.post("/reconcile", headers=headers)
        assert r504.status_code == 504

        # 3) Snapshot with slow failing bd_client -> logs bd_snapshot_error AND http_slow.
        r_snap = client.get("/snapshot", headers=headers)
        assert r_snap.status_code == 200

    # After TestClient exit (shutdown), hub file handler must be detached cleanly.
    pkg_logger = logging.getLogger("herdr_team")
    assert not any(
        isinstance(h, OwnerOnlyRotatingFileHandler) and Path(h.baseFilename) == log_path for h in pkg_logger.handlers
    )

    records = _read_jsonl(log_path)
    raw_text = log_path.read_text(encoding="utf-8")
    assert bad_tok not in raw_text
    assert HUB_TOKEN not in raw_text

    auth_recs = [r for r in records if r.get("event") == "http_auth_error"]
    assert len(auth_recs) == 1
    assert auth_recs[0]["status"] == 401
    assert auth_recs[0]["target"] == "/healthz"

    timeout_recs = [r for r in records if r.get("event") == "http_timeout"]
    assert len(timeout_recs) == 1
    assert timeout_recs[0]["status"] == 504
    assert timeout_recs[0]["command"] == "hc ls"
    assert timeout_recs[0]["timeout_ms"] == 15000
    assert "timed out" in timeout_recs[0]["detail"]

    bd_recs = [r for r in records if r.get("event") == "bd_snapshot_error"]
    assert len(bd_recs) >= 1
    assert bd_recs[0]["target"] == "bd-serve"

    slow_recs = [r for r in records if r.get("event") == "http_slow"]
    assert len(slow_recs) >= 1
    assert slow_recs[0]["target"] == "/snapshot"
    assert slow_recs[0]["duration_ms"] >= 30.0


def test_subprocess_timeout_emits_structured_log_without_polluting_stderr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(herdr, "DEFAULT_SUBPROCESS_TIMEOUT", 0.05)

    # Without hub logging attached, NullHandler suppresses lastResort stderr output.
    with pytest.raises(herdr.HerdrError) as exc_info:
        herdr.default_hc_runner([sys.executable, "-c", "import time; time.sleep(5)"])
    assert exc_info.value.kind == "timeout"
    assert capsys.readouterr().err == ""

    # With hub file logging attached, the timeout is captured in hub.log.jsonl.
    log_path = tmp_path / "hub.log.jsonl"
    handlers = configure_hub_logging(log_file=log_path, log_level="INFO", stderr=False)
    try:
        with pytest.raises(herdr.HerdrError):
            herdr.default_hc_runner([sys.executable, "-c", "import time; time.sleep(5)"])
    finally:
        detach_hub_logging(handlers)

    recs = _read_jsonl(log_path)
    sub_recs = [r for r in recs if r.get("event") == "subprocess_timeout"]
    assert len(sub_recs) == 1
    assert sub_recs[0]["error"] == "timeout"
    assert sub_recs[0]["timeout_ms"] == 50


def test_cli_logs_timeout_to_cli_jsonl_without_breaking_json_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cli_log = tmp_path / "cli.log.jsonl"
    monkeypatch.setenv("HERDR_TEAM_CLI_LOG_FILE", str(cli_log))

    def _timeout_hc(_argv: list[str], **_kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(["hc", "server", "status", "--json"], 15.0)

    rc = cli.main(
        ["config", "identity", "--json"],
        cfg=TeamConfig(),
        hc_runner=_timeout_hc,
    )
    assert rc != 0
    out = capsys.readouterr()
    parsed = json.loads(out.out)
    assert parsed["error"] == "timeout"

    recs = _read_jsonl(cli_log)
    assert len(recs) == 1
    assert recs[0]["source"] == "cli"
    assert recs[0]["event"] == "cli_timeout"
    assert recs[0]["command"] == "team config identity"
    assert recs[0]["error"] == "timeout"


def test_team_logs_command_merges_filters_summarizes_and_clears(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    now = datetime.now(UTC)
    old_ts = (now - timedelta(hours=5)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    mid_ts = (now - timedelta(minutes=20)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    new_ts = (now - timedelta(minutes=2)).isoformat(timespec="milliseconds").replace("+00:00", "Z")

    append_jsonl_event(
        tmp_path / "client.log.jsonl",
        build_diag_record(
            source="client",
            level="error",
            event="fetch_timeout",
            ts=mid_ts,
            method="GET",
            target="http://127.0.0.1:8421/snapshot",
            duration_ms=15002,
            timeout_ms=15000,
            error="timeout",
            detail="fetch http://127.0.0.1:8421/snapshot timed out after 15000ms",
        ),
    )
    append_jsonl_event(
        tmp_path / "hub.log.jsonl",
        build_diag_record(
            source="hub",
            level="error",
            event="http_timeout",
            ts=new_ts,
            method="POST",
            target="/reconcile",
            status=504,
            duration_ms=15010,
            timeout_ms=15000,
            command="hc ls",
            error="timeout",
            detail="hc ls timed out after 15s",
        ),
    )
    append_jsonl_event(
        tmp_path / "cli.log.jsonl",
        build_diag_record(
            source="cli",
            level="warn",
            event="cli_slow",
            ts=old_ts,
            command="team spawn",
            duration_ms=12500,
        ),
    )
    (tmp_path / "drain.log").write_text(
        "own=core:abc checked=1 delivered=1 failed=0 deferred=0\ndrain tick error: Hub API error (0): timed out\n",
        encoding="utf-8",
    )

    # 1) Unified recent query with --since 1h excludes the 5h-old CLI entry.
    rc = cli.main(
        ["logs", "--state-dir", str(tmp_path), "--since", "1h", "--json"],
        cfg=TeamConfig(),
    )
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    sources_seen = {item["source"] for item in data["items"]}
    assert {"client", "hub", "drain"} <= sources_seen
    assert "cli" not in sources_seen

    # 2) Summary counts timeouts and top targets accurately.
    rc = cli.main(
        ["logs", "--state-dir", str(tmp_path), "--level", "warn", "--summary", "--json"],
        cfg=TeamConfig(),
    )
    assert rc == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["total"] == 4
    assert summary["timeouts"] == 3
    assert summary["by_event"].get("drain_timeout") == 1
    assert summary["by_source"]["client"] == 1
    assert summary["by_source"]["hub"] == 1
    assert summary["files"]["hub"]["exists"] is True

    # 3) Clear only client log; hub log remains intact.
    rc = cli.main(
        ["logs", "--state-dir", str(tmp_path), "--clear", "--source", "client", "--json"],
        cfg=TeamConfig(),
    )
    assert rc == 0
    cleared = json.loads(capsys.readouterr().out)
    assert str(tmp_path / "client.log.jsonl") in cleared["cleared"]
    assert (tmp_path / "client.log.jsonl").read_text(encoding="utf-8") == ""
    assert len(read_diag_logs(state_dir=tmp_path, sources=["hub"], min_level="debug")) == 1

    # 4) Relative --since parser sanity.
    ref = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)
    assert parse_since_arg("30m", now=ref) == ref - timedelta(minutes=30)
    assert parse_since_arg("2h", now=ref) == ref - timedelta(hours=2)
    assert summarize_diag_logs([], state_dir=tmp_path)["total"] == 0


def test_diag_log_paths_resolves_windows_localappdata_drain_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from herdr_team.core import diag_log

    fake_home = tmp_path / "home"
    fake_local = tmp_path / "LocalAppData"
    win_drain = fake_local / "herdr-team" / "drain.log"
    win_drain.parent.mkdir(parents=True)
    win_drain.write_text("drain tick error: Hub API error (0): timed out\n", encoding="utf-8")

    monkeypatch.delenv("HERDR_TEAM_STATE_DIR", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local))
    monkeypatch.setattr(diag_log.sys, "platform", "win32")
    monkeypatch.setattr(diag_log.Path, "home", classmethod(lambda cls: fake_home))

    # Default state dir has no drain.log -> falls back to %LOCALAPPDATA%\herdr-team\drain.log on Windows
    paths = diag_log.diag_log_paths()
    assert paths["drain"] == win_drain
    entries = read_diag_logs(sources=["drain"], min_level="error")
    assert len(entries) == 1
    assert entries[0]["event"] == "drain_timeout"

    # Explicit state_dir override stays isolated to that directory
    explicit_dir = tmp_path / "custom-state"
    assert diag_log.diag_log_paths(explicit_dir)["drain"] == explicit_dir / "drain.log"

    # Explicit HERDR_TEAM_STATE_DIR override also stays isolated
    monkeypatch.setenv("HERDR_TEAM_STATE_DIR", str(explicit_dir))
    assert diag_log.diag_log_paths()["drain"] == explicit_dir / "drain.log"
    monkeypatch.delenv("HERDR_TEAM_STATE_DIR", raising=False)

    # If state_dir/drain.log exists, it takes precedence over LOCALAPPDATA
    primary_drain = fake_home / ".local" / "state" / "herdr-team" / "drain.log"
    primary_drain.parent.mkdir(parents=True)
    primary_drain.write_text("ok\n", encoding="utf-8")
    assert diag_log.diag_log_paths()["drain"] == primary_drain
