"""Shared fixtures for team-hub FastAPI server, store, reconciler, and delivery tests."""

from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

import httpx

from herdr_team.beads import BeadsError
from herdr_team.config import TeamConfig
from herdr_team.hub.store_core import HubStore
from herdr_team.hub_client import HubClient
from herdr_team.hub_server import create_app
from herdr_team.identity import discover_identity_context
from tests._asgi import SyncASGITransport
from tests._hc_fixtures import RealisticHcRunner

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

    from tests._spawn_fixtures import FakeBeadsClient

HUB_TOKEN = "test-hub-secret-token-1234"


@contextmanager
def _asgi_client(app: Any) -> Iterator[httpx.Client]:
    transport = SyncASGITransport(app)
    try:
        with httpx.Client(base_url="http://testserver", transport=transport) as client:
            yield client
    finally:
        app.state.store.close()


class RecordingBeadsClient:
    """Thread-safe fake Beads client recording label and comment calls."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.labels: list[tuple[str, str]] = []
        self.comments: list[tuple[str, str]] = []

    def add_label(self, bead_id: str, label: str) -> dict[str, Any]:
        with self._lock:
            self.labels.append((bead_id, label))
        return {"id": bead_id, "label": label}

    def add_comment(self, bead_id: str, text: str) -> dict[str, Any]:
        with self._lock:
            self.comments.append((bead_id, text))
        return {"bead_id": bead_id, "text": text}


class _StatefulBeadsClient:
    """Fake Beads client tracking per-issue labels and comments for heal/label tests."""

    def __init__(
        self,
        initial_labels: dict[str, list[str]] | None = None,
        initial_statuses: dict[str, str] | None = None,
    ) -> None:
        self.issue_labels: dict[str, list[str]] = {k: list(v) for k, v in (initial_labels or {}).items()}
        self.issue_statuses: dict[str, str] = {k: str(v) for k, v in (initial_statuses or {}).items()}
        self.add_calls: list[tuple[str, str]] = []
        self.remove_calls: list[tuple[str, str]] = []
        self.comments: list[tuple[str, str]] = []

    def get_issue(self, bead_id: str, include_comments: bool = True) -> dict[str, Any]:
        issue: dict[str, Any] = {"id": bead_id, "labels": list(self.issue_labels.get(bead_id, []))}
        if bead_id in self.issue_statuses:
            issue["status"] = self.issue_statuses[bead_id]
        return issue

    def add_label(self, bead_id: str, label: str) -> dict[str, Any]:
        self.add_calls.append((bead_id, label))
        labels = self.issue_labels.setdefault(bead_id, [])
        if label not in labels:
            labels.append(label)
        return {"id": bead_id, "labels": list(labels)}

    def remove_label(self, bead_id: str, label: str) -> dict[str, Any]:
        self.remove_calls.append((bead_id, label))
        labels = self.issue_labels.setdefault(bead_id, [])
        if label in labels:
            labels.remove(label)
        return {"id": bead_id, "labels": list(labels)}

    def add_comment(self, bead_id: str, text: str) -> dict[str, Any]:
        self.comments.append((bead_id, text))
        return {"bead_id": bead_id, "text": text}


def _auth_headers(token: str = HUB_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class FlexibleHcRunner:
    """Configurable mock `hc` runner supporting arbitrary `hc ls --all --json` payloads."""

    def __init__(
        self,
        ls_payload: dict[str, Any] | None = None,
        *,
        core_id: str = "dev-box-core",
        core_name: str = "dev-box",
        machines_ls: list[dict[str, Any]] | None = None,
    ) -> None:
        self.calls: list[list[str]] = []
        self.core_id = core_id
        self.core_name = core_name
        self.machines_ls: list[dict[str, Any]] = list(machines_ls or [])
        self.ls_payload: dict[str, Any] = ls_payload or {
            "machines": [],
            "terminals": [],
        }
        self.send_handler: Any = None

    def __call__(
        self,
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del input_text, cwd
        self.calls.append(list(argv))
        sub = argv[1] if len(argv) > 1 else ""
        if sub == "server" and len(argv) > 2 and argv[2] == "status":
            return subprocess.CompletedProcess(
                argv, 0, stdout=json.dumps({"core": {"id": self.core_id, "name": self.core_name}}), stderr=""
            )
        if sub == "machine" and len(argv) > 2 and argv[2] == "ls":
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"machines": self.machines_ls}), stderr="")
        if sub == "ls":
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(self.ls_payload), stderr="")
        if sub == "send":
            if self.send_handler is not None:
                return self.send_handler(argv)
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")
        return subprocess.CompletedProcess(argv, 0, stdout="{}", stderr="")


def make_messaging_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    hub_machine: str = "dev-box",
    strict: bool = False,
) -> tuple[TeamConfig, Any, HubClient, FakeBeadsClient, FlexibleHcRunner]:
    from tests._spawn_fixtures import FakeBeadsClient

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    monkeypatch.delenv("TEAM_AGENT_NAME", raising=False)
    monkeypatch.delenv("TEAM_RUN_ID", raising=False)
    monkeypatch.delenv("TEAM_LEAD_ADDR", raising=False)
    monkeypatch.delenv("TEAM_PROJECT", raising=False)

    hc = FlexibleHcRunner(core_name=hub_machine)
    cfg = TeamConfig(
        default_machine=hub_machine,
        hub_machine=hub_machine,
        worktree_root=str(tmp_path / "wt"),
        default_repo=str(tmp_path / "repo"),
    )
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hub_machine="core:dev-box-core" if strict else hub_machine,
        identity_context=discover_identity_context(hc_runner=hc) if strict else None,
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    hub = HubClient("http://testserver", HUB_TOKEN, transport=transport)
    bd = FakeBeadsClient(
        {
            "bd-1": {"title": "First task"},
            "bd-2": {"title": "Second task"},
        }
    )
    return cfg, app, hub, bd, hc


def _sign_body(secret: str, raw_body: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _wait_webhook_settled(
    store: HubStore,
    event_id: str,
    *,
    timeout: float = 5.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        ev = store.get_webhook_event(event_id)
        if ev is not None and ev["status"] not in ("approved", "dispatching"):
            return ev
        time.sleep(0.01)
    raise AssertionError(f"Timed out waiting for webhook event {event_id} to settle")


def _assert_no_secret_leak(obj: Any, *secrets_to_hide: str) -> None:
    dumped = json.dumps(obj)
    for key in ("secret_hash", "signing_secret", "x-herdr-webhook-secret", "x-hub-signature-256"):
        assert key not in dumped.lower(), f"Leaked sensitive key {key!r} in {dumped}"
    assert '"authorization"' not in dumped.lower()
    for sec in secrets_to_hide:
        if sec:
            assert sec not in dumped, f"Leaked raw secret in payload: {dumped}"


class RecordingHcRunner:
    """Fake `hc` CLI runner matching HcRunner signature for automation tests."""

    def __init__(self, terminals: list[dict[str, Any]] | None = None) -> None:
        self.calls: list[list[str]] = []
        self.terminals = list(terminals or [])
        self._seq = 1

    def __call__(
        self,
        cmd: list[str],
        *,
        input_text: str | None = None,
        cwd: str | Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del input_text, cwd
        self.calls.append(list(cmd))
        if len(cmd) >= 3 and cmd[1] == "server" and cmd[2] == "status":
            payload: dict[str, Any] = {"core": {"id": "local-core-1", "name": "local"}}
        elif len(cmd) >= 3 and cmd[1] == "machine" and cmd[2] == "ls":
            payload = {"machines": []}
        elif len(cmd) >= 2 and cmd[1] == "ls":
            payload = {
                "machines": [],
                "terminals": list(self.terminals),
            }
        elif len(cmd) >= 2 and cmd[1] == "run":
            addr = f"t{self._seq}"
            self._seq += 1
            payload = {"address": addr, "first_message": {"sent": True}}
        else:
            payload = {"ok": True}
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=json.dumps(payload), stderr="")


class IdentityHcRunner:
    """Mock `hc` runner returning realistic server status, machine ls, ls, and get."""

    def __init__(
        self,
        *,
        server_status: dict[str, Any] | None = None,
        machine_ls: dict[str, Any] | None = None,
        ls_payload: dict[str, Any] | None = None,
        get_map: dict[str, dict[str, Any]] | None = None,
        fail_server_status: bool = False,
    ) -> None:
        self.server_status = (
            server_status
            if server_status is not None
            else {
                "core": {"id": "H", "name": "hub-display"},
                "live": 1,
            }
        )
        self.machine_ls = machine_ls if machine_ls is not None else {"machines": []}
        self.ls_payload = ls_payload if ls_payload is not None else {"machines": [], "terminals": []}
        self.get_map = get_map or {}
        self.fail_server_status = fail_server_status
        self.calls: list[list[str]] = []

    def __call__(
        self,
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del input_text, cwd
        self.calls.append(list(argv))
        args = argv[1:] if argv and argv[0] == "hc" else list(argv)
        if args[:2] == ["server", "status"]:
            if self.fail_server_status:
                return subprocess.CompletedProcess(argv, 1, stdout="", stderr="hc daemon offline")
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(self.server_status), stderr="")
        if args[:2] == ["machine", "ls"]:
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(self.machine_ls), stderr="")
        if args[:1] == ["ls"]:
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(self.ls_payload), stderr="")
        if args[:1] == ["get"] and len(args) >= 2:
            target = args[1]
            if target in self.get_map:
                return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(self.get_map[target]), stderr="")
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr=f"not found: {target}")
        return subprocess.CompletedProcess(argv, 0, stdout="{}", stderr="")


def _hub_hc_wrapper(runner: IdentityHcRunner):
    def _run(args: list[str]) -> dict[str, Any]:
        proc = runner(["hc", *args])
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr or proc.stdout or "hc error")
        return json.loads(proc.stdout or "{}")

    return _run


class LeaseFakeBd:
    """Fake Beads client for lease and breaker escalation tests."""

    def __init__(self, issues: dict[str, dict[str, Any]] | None = None) -> None:
        self.issues: dict[str, dict[str, Any]] = {}
        for bid, item in (issues or {}).items():
            self.issues[bid] = {
                "id": bid,
                "title": item.get("title", bid),
                "description": item.get("description", ""),
                "issue_type": item.get("issue_type", "task"),
                "priority": item.get("priority", 1),
                "status": item.get("status", "open"),
                "assignee": item.get("assignee"),
                "labels": list(item.get("labels") or []),
                "comments": list(item.get("comments") or []),
            }
        self.calls: list[tuple[Any, ...]] = []

    def list_issues(self, all_issues: bool = True, **_: Any) -> list[dict[str, Any]]:
        return [
            {**b, "labels": list(b["labels"])} for b in self.issues.values() if all_issues or b["status"] != "closed"
        ]

    def list_ready(self, **_: Any) -> list[dict[str, Any]]:
        return [{**b, "labels": list(b["labels"])} for b in self.issues.values() if b["status"] == "open"]

    def get_issue(self, bead_id: str, include_comments: bool = True, **_: Any) -> dict[str, Any]:
        if bead_id not in self.issues:
            raise BeadsError(404, f"Issue {bead_id} not found", code="not_found")
        out = {**self.issues[bead_id], "labels": list(self.issues[bead_id]["labels"])}
        if not include_comments:
            out.pop("comments", None)
        return out

    def claim_issue(self, bead_id: str, assignee: str | None = None) -> dict[str, Any]:
        self.calls.append(("claim_issue", bead_id, assignee))
        issue = self.issues[bead_id]
        if issue.get("status") == "in_progress" or issue.get("assignee"):
            raise BeadsError(409, f"already claimed by {issue.get('assignee')}", code="already_claimed")
        issue["status"] = "in_progress"
        issue["assignee"] = assignee
        return dict(issue)

    def release_issue(self, bead_id: str, force: bool = False, **_: Any) -> dict[str, Any]:
        self.calls.append(("release_issue", bead_id, force))
        issue = self.issues[bead_id]
        issue["status"] = "open"
        issue["assignee"] = None
        return dict(issue)

    def add_label(self, bead_id: str, label: str, **_: Any) -> dict[str, Any]:
        self.calls.append(("add_label", bead_id, label))
        if label not in self.issues[bead_id]["labels"]:
            self.issues[bead_id]["labels"].append(label)
        return dict(self.issues[bead_id])

    def remove_label(self, bead_id: str, label: str, **_: Any) -> dict[str, Any]:
        self.calls.append(("remove_label", bead_id, label))
        self.issues[bead_id]["labels"] = [x for x in self.issues[bead_id]["labels"] if x != label]
        return dict(self.issues[bead_id])

    def update_issue(self, bead_id: str, **patch_fields: Any) -> dict[str, Any]:
        issue = self.issues[bead_id]
        for lbl in patch_fields.get("remove_labels") or ():
            if lbl in issue["labels"]:
                issue["labels"].remove(lbl)
        for lbl in patch_fields.get("add_labels") or ():
            if lbl not in issue["labels"]:
                issue["labels"].append(lbl)
        if "status" in patch_fields and patch_fields["status"] is not None:
            issue["status"] = patch_fields["status"]
        if "assignee" in patch_fields:
            issue["assignee"] = patch_fields["assignee"]
        return dict(issue)

    def close_issue(self, bead_id: str, reason: str | None = None, **_: Any) -> dict[str, Any]:
        self.calls.append(("close_issue", bead_id, reason))
        issue = self.issues[bead_id]
        issue["status"] = "closed"
        return dict(issue)

    def add_comment(self, bead_id: str, text: str, author: str | None = None) -> dict[str, Any]:
        self.calls.append(("add_comment", bead_id, text))
        self.issues[bead_id]["comments"].append({"author": author or "team", "text": text})
        return {"bead_id": bead_id, "text": text}


def _snap_with_terms(terms: list[dict[str, Any]]) -> dict[str, Any]:
    return RealisticHcRunner(
        core_id="hub-core-1",
        core_name="dev-host-1",
        terminals=terms,
    ).hub_runner(["ls", "--all", "--json"])


def seed_legacy_v14_db(db_path: Path) -> dict[str, str]:
    """Create a schema-v14 SQLite DB seeded via raw SQL (no current HubStore writes)."""
    from herdr_team.hub import migrations

    legacy_migs = [(v, fn) for v, fn in migrations.MIGRATIONS if v <= 14]
    orig_migs = migrations.MIGRATIONS
    migrations.MIGRATIONS = legacy_migs
    conn = sqlite3.connect(str(db_path))
    try:
        migrations.run_migrations(conn)
        ts1 = "2020-01-01T00:00:01+00:00"
        ts2 = "2020-01-01T00:00:02+00:00"
        ts3 = "2020-01-01T00:00:03+00:00"
        conn.executemany(
            """
            INSERT INTO runs (
                id, bead_id, agent, machine, terminal, lead_addr, status,
                is_temp, started_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'running', ?, ?, ?)
            """,
            [
                ("run-canon", "bd-canon", "coder", "core:H", "core:H/t1", "human", 1, ts1, ts1),
                ("run-legacy", "bd-legacy", "coder", "local", "local/t12", "t0", 0, ts2, ts2),
                ("run-conflict", "bd-conflict", "coder", "core:A", "core:B/t12", "core:H/t1", 1, ts3, ts3),
            ],
        )
        conn.executemany(
            """
            INSERT INTO messages (
                id, from_addr, to_addr, bead_id, run_id, kind, mode, body, created_at, status
            ) VALUES (?, ?, ?, '', ?, 'request', 'send', ?, ?, 'queued')
            """,
            [
                ("msg-canon", "human", "core:H/t1", "", "canon msg", ts1),
                ("msg-legacy", "t0", "t12", "run-legacy", "legacy msg", ts2),
                ("msg-ambig", "automation", "box/t5", "", "ambig recipient", ts3),
            ],
        )
        conn.execute(
            """
            INSERT INTO questions (
                id, bead_id, run_id, agent, terminal, lead_addr, question, created_at, status
            ) VALUES ('q-legacy', 'bd-legacy', 'run-legacy', '', 'local/t12', 't0', 'Which branch?', ?, 'pending')
            """,
            (ts1,),
        )
        conn.executemany(
            """
            INSERT INTO automations (
                id, name, agent, machine, prompt, next_run_at, created_at, updated_at
            ) VALUES (?, ?, 'coder', ?, 'check', ?, ?, ?)
            """,
            [
                ("auto-wildcard", "wildcard", "", ts1, ts1, ts1),
                ("auto-legacy", "legacy-target", "local", ts1, ts1, ts1),
            ],
        )
        conn.execute(
            """
            INSERT INTO automation_runs (
                id, automation_id, status, terminal, started_at
            ) VALUES ('ar-legacy', 'auto-legacy', 'succeeded', 'local/t12', ?)
            """,
            (ts1,),
        )
        conn.execute(
            """
            INSERT INTO webhooks (
                id, slug, name, enabled, secret_hash, signing_secret,
                target_mode, agent, machine, created_at, updated_at
            ) VALUES ('wh-legacy', 'legacy-hook', 'Legacy Hook', 1, 'hash', 'whsec_test', 'persistent', 'coder', 'box', ?, ?)
            """,
            (ts1, ts1),
        )
        conn.execute(
            """
            INSERT INTO webhook_events (
                id, webhook_id, webhook_slug, webhook_name, status, terminal, received_at
            ) VALUES ('ev-legacy', 'wh-legacy', 'legacy-hook', 'Legacy Hook', 'held', 'box/t9', ?)
            """,
            (ts1,),
        )
        conn.commit()
    finally:
        conn.close()
        migrations.MIGRATIONS = orig_migs
    return {
        "r_canon": "run-canon",
        "r_legacy": "run-legacy",
        "r_conflict": "run-conflict",
        "m_canon": "msg-canon",
        "m_legacy": "msg-legacy",
        "m_ambig": "msg-ambig",
        "q_legacy": "q-legacy",
        "a_wildcard": "auto-wildcard",
        "a_legacy": "auto-legacy",
        "ar_legacy": "ar-legacy",
        "w_legacy": "wh-legacy",
        "ev_legacy": "ev-legacy",
    }
