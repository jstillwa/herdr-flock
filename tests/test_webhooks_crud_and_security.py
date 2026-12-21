"""Tests for inbound webhooks, sealed secrets, HMAC auth, approval queue, and CLI."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from herdr_team import cli
from herdr_team.config import TeamConfig
from herdr_team.hub.store_core import HubStore
from herdr_team.hub_client import HubClient, HubError
from herdr_team.hub_server import create_app
from tests._asgi import SyncASGITransport
from tests._hc_fixtures import RealisticHcRunner
from tests._hub_fixtures import (
    HUB_TOKEN,
    _assert_no_secret_leak,
    _auth_headers,
    _sign_body,
    _wait_webhook_settled,
)


def test_webhook_crud_sealed_secrets_and_validation(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "hub.db", hub_token=HUB_TOKEN, start_scheduler=False)
    transport = SyncASGITransport(app)
    try:
        with httpx.Client(base_url="http://testserver", transport=transport) as raw:
            # Hub management routes still require bearer hub_token
            assert raw.get("/webhooks").status_code == 401
            assert raw.get("/webhook-events").status_code == 401

            # Create returns secret ONCE
            resp = raw.post(
                "/webhooks",
                json={
                    "slug": "github-ci",
                    "name": "GitHub CI",
                    "target_mode": "persistent",
                    "agent": "coder",
                    "project": "herdr",
                    "prompt_template": "Build event {{event}} for {{webhook}}:\n{{payload}}",
                },
                headers=_auth_headers(),
            )
            assert resp.status_code == 201
            created_body = resp.json()
            wh = created_body["webhook"]
            raw_secret = created_body["secret"]
            assert raw_secret.startswith("whsec_")
            assert wh["slug"] == "github-ci"
            assert wh["has_secret"] is True
            assert wh["secret_configured"] is True
            assert wh["hook_path"] == "/hooks/github-ci"
            assert wh["held_count"] == 0
            assert wh["require_approval"] is True
            _assert_no_secret_leak(wh, raw_secret)

            # GET /webhooks and PATCH /webhooks/{id} NEVER leak secret or hashes
            listed = raw.get("/webhooks", headers=_auth_headers())
            assert listed.status_code == 200
            items = listed.json()["items"]
            assert len(items) == 1
            _assert_no_secret_leak(items, raw_secret)

            patched = raw.patch(
                f"/webhooks/{wh['id']}",
                json={"name": "GitHub CI Updated", "bypass_permissions": True},
                headers=_auth_headers(),
            )
            assert patched.status_code == 200
            assert patched.json()["name"] == "GitHub CI Updated"
            assert patched.json()["bypass_permissions"] is True
            _assert_no_secret_leak(patched.json(), raw_secret)

            # Duplicate slug -> 409
            dup = raw.post(
                "/webhooks",
                json={"slug": "github-ci", "name": "Dup", "agent": "coder"},
                headers=_auth_headers(),
            )
            assert dup.status_code == 409

            # Validation errors -> 400
            for bad in (
                {"slug": "Bad_Slug!", "name": "x", "agent": "coder"},
                {"slug": "a" * 49, "name": "x", "agent": "coder"},
                {"slug": "valid-slug", "name": "", "agent": "coder"},
                {"slug": "valid-slug", "name": "x", "target_mode": "persistent", "agent": ""},
                {"slug": "valid-slug", "name": "x", "target_mode": "team", "team_slug": ""},
                {"slug": "valid-slug", "name": "x", "target_mode": "bogus", "agent": "coder"},
                {"slug": "valid-slug", "name": "x", "agent": "coder", "target_mode": ""},
                {"slug": "valid-slug", "name": "x", "agent": "coder", "target_mode": "   "},
            ):
                assert raw.post("/webhooks", json=bad, headers=_auth_headers()).status_code == 400

            # PATCH validation via validate_dispatch_target -> 400
            for bad_patch in (
                {"target_mode": ""},
                {"target_mode": "   "},
                {"target_mode": "team", "team_slug": "Bad Slug!"},
                {"project": "Invalid Project!"},
            ):
                assert (
                    raw.patch(
                        f"/webhooks/{wh['id']}",
                        json=bad_patch,
                        headers=_auth_headers(),
                    ).status_code
                    == 400
                )

            # Delete -> 200, second delete -> 404
            assert raw.delete(f"/webhooks/{wh['id']}", headers=_auth_headers()).status_code == 200
            assert raw.delete(f"/webhooks/{wh['id']}", headers=_auth_headers()).status_code == 404
    finally:
        app.state.store.close()


def test_inbound_hook_auth_methods_rotation_limits_and_header_sanitization(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "hub.db", hub_token=HUB_TOKEN, start_scheduler=False)
    transport = SyncASGITransport(app)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            created = hub.create_webhook(
                "deploy-hook",
                "Deploy Hook",
                target_mode="persistent",
                agent="coder",
                require_approval=True,
                prompt_template="Webhook={{webhook}} Event={{event}} Payload={{payload}}",
            )
            wh = created["webhook"]
            secret1 = created["secret"]

        with httpx.Client(base_url="http://testserver", transport=transport) as raw:
            # Unknown slug -> 404
            assert raw.post("/hooks/no-such-hook", json={"ok": True}).status_code == 404

            # Missing secret / wrong secret / global hub token -> 401 (no hub-token needed)
            assert raw.post("/hooks/deploy-hook", json={"ok": True}).status_code == 401
            assert (
                raw.post(
                    "/hooks/deploy-hook",
                    json={"ok": True},
                    headers={"X-Herdr-Webhook-Secret": "wrong-secret"},
                ).status_code
                == 401
            )
            assert (
                raw.post(
                    "/hooks/deploy-hook",
                    json={"ok": True},
                    headers={"Authorization": f"Bearer {HUB_TOKEN}"},
                ).status_code
                == 401
            )

            # Oversized body (>256 KiB) -> 413
            oversized = b"x" * (256 * 1024 + 1)
            assert (
                raw.post(
                    "/hooks/deploy-hook",
                    content=oversized,
                    headers={"X-Herdr-Webhook-Secret": secret1},
                ).status_code
                == 413
            )

            # 1. Valid X-Herdr-Webhook-Secret -> 202 held
            r_hdr = raw.post(
                "/hooks/deploy-hook",
                json={"event": "push", "ref": "refs/heads/main", "note": "{{event}} {0.__class__}"},
                headers={
                    "X-Herdr-Webhook-Secret": secret1,
                    "X-GitHub-Event": "push",
                    "User-Agent": "GitHub-Hookshot/1.0",
                    "Authorization": "Bearer secret-should-not-be-logged",
                },
            )
            assert r_hdr.status_code == 202
            ev1 = r_hdr.json()["event"]
            assert r_hdr.json()["status"] == "held"
            assert ev1["status"] == "held"
            assert ev1["event_type"] == "push"
            # Safe header allowlist only, no secret/auth leaked
            assert ev1["headers"]["x-github-event"] == "push"
            assert ev1["headers"]["user-agent"] == "GitHub-Hookshot/1.0"
            assert "authorization" not in ev1["headers"]
            assert "x-herdr-webhook-secret" not in ev1["headers"]
            # Rendered safely without str.format or recursive {{event}} expansion
            assert "Webhook=deploy-hook Event=push Payload=" in ev1["rendered_prompt"]
            assert "{{event}}" in ev1["rendered_prompt"]
            assert "{0.__class__}" in ev1["rendered_prompt"]
            _assert_no_secret_leak(ev1, secret1, "secret-should-not-be-logged")

            # 2. Valid X-Hub-Signature-256 on raw body -> 202 held
            payload_bytes = json.dumps({"type": "workflow_run", "status": "completed"}).encode("utf-8")
            sig1 = _sign_body(secret1, payload_bytes)
            r_hmac = raw.post(
                "/hooks/deploy-hook",
                content=payload_bytes,
                headers={
                    "Content-Type": "application/json",
                    "X-Hub-Signature-256": sig1,
                },
            )
            assert r_hmac.status_code == 202
            assert r_hmac.json()["event"]["event_type"] == "workflow_run"

            # Tampered body with sig1 -> 401
            assert (
                raw.post(
                    "/hooks/deploy-hook",
                    content=b'{"type":"tampered"}',
                    headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig1},
                ).status_code
                == 401
            )

            # 3. Valid Authorization: Bearer <webhook_secret> -> 202 held
            r_bearer = raw.post(
                "/hooks/deploy-hook",
                json={"event": "release"},
                headers={"Authorization": f"Bearer {secret1}"},
            )
            assert r_bearer.status_code == 202

            # 4. Rotate secret -> old secret & old HMAC fail (401), new secret & new HMAC succeed
            rot = raw.post(f"/webhooks/{wh['id']}/rotate-secret", headers=_auth_headers())
            assert rot.status_code == 200
            secret2 = rot.json()["secret"]
            assert secret2.startswith("whsec_")
            assert secret2 != secret1

            assert (
                raw.post(
                    "/hooks/deploy-hook",
                    json={"ok": True},
                    headers={"X-Herdr-Webhook-Secret": secret1},
                ).status_code
                == 401
            )
            assert (
                raw.post(
                    "/hooks/deploy-hook",
                    content=payload_bytes,
                    headers={"X-Hub-Signature-256": sig1},
                ).status_code
                == 401
            )

            sig2 = _sign_body(secret2, payload_bytes)
            assert (
                raw.post(
                    "/hooks/deploy-hook",
                    content=payload_bytes,
                    headers={"X-Hub-Signature-256": sig2},
                ).status_code
                == 202
            )

            # 5. Disabled webhook -> 403
            raw.patch(f"/webhooks/{wh['id']}", json={"enabled": False}, headers=_auth_headers())
            assert (
                raw.post(
                    "/hooks/deploy-hook",
                    json={"ok": True},
                    headers={"X-Herdr-Webhook-Secret": secret2},
                ).status_code
                == 403
            )

            # GET /webhook-events never leaks any secret
            events_resp = raw.get("/webhook-events", headers=_auth_headers())
            assert events_resp.status_code == 200
            events = events_resp.json()["items"]
            assert len(events) == 4
            _assert_no_secret_leak(events, secret1, secret2)
    finally:
        app.state.store.close()


def test_hold_for_approval_and_auto_dispatch_flows(tmp_path: Path) -> None:
    sent_calls: list[tuple[str, str]] = []
    cli_calls: list[list[str]] = []
    hc = RealisticHcRunner(
        terminals=[
            {"address": "dev-host-1/t-idle", "state": "live", "status": "idle"},
            {"address": "dev-host-1/t-busy", "state": "live", "status": "working"},
        ],
        machines=[{"name": "dev-host-1", "state": "connected"}],
        core_name="dev-host-1",
    )

    def fake_hc_sender(addr: str, body: str) -> tuple[bool, dict[str, Any]]:
        sent_calls.append((addr, body))
        return True, {"ok": True}

    def fake_team_cli_runner(args: list[str]) -> dict[str, Any]:
        cli_calls.append(list(args))
        if args[0] == "spawn":
            return {
                "run": {"id": "run-wh-temp-1", "terminal": "dev-host-1/t-temp"},
                "terminal": "dev-host-1/t-temp",
            }
        raise AssertionError(f"Unexpected cli args: {args}")

    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hc_runner=hc.hub_runner,
        hc_sender=fake_hc_sender,
        team_cli_runner=fake_team_cli_runner,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    with TestClient(app) as client:
        transport = client._transport
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            r_idle = hub.create_run_intent(
                "",
                "coder",
                "dev-host-1",
                project="proj-a",
                terminal="dev-host-1/t-idle",
                is_temp=False,
            )
            hub.update_run(r_idle["id"], status="running")
            hc.terminals[0]["labels"] = {"team.run": r_idle["id"]}

            r_busy = hub.create_run_intent(
                "",
                "planner",
                "dev-host-1",
                project="proj-b",
                terminal="dev-host-1/t-busy",
                is_temp=False,
            )
            hub.update_run(r_busy["id"], status="running")
            hc.terminals[1]["labels"] = {"team.run": r_busy["id"]}

            held_wh = hub.create_webhook(
                "held-hook",
                "Held Hook",
                target_mode="persistent",
                agent="coder",
                project="proj-a",
                require_approval=True,
            )
            busy_wh = hub.create_webhook(
                "busy-hook",
                "Busy Hook",
                target_mode="persistent",
                agent="planner",
                project="proj-b",
                require_approval=False,
            )
            auto_temp_wh = hub.create_webhook(
                "temp-hook",
                "Temp Hook",
                target_mode="temp",
                agent="coder",
                project="proj-a",
                machine="dev-host-1",
                require_approval=False,
            )
            missing_wh = hub.create_webhook(
                "missing-hook",
                "Missing Hook",
                target_mode="persistent",
                agent="ghost",
                require_approval=True,
            )

        with httpx.Client(base_url="http://testserver", transport=transport) as raw:
            # 1. Hold-for-approval flow: 202 held -> approve dispatches -> 409 on 2nd approve
            r1 = raw.post(
                "/hooks/held-hook",
                json={"event": "pr_opened", "pr": 42},
                headers={"X-Herdr-Webhook-Secret": held_wh["secret"]},
            )
            assert r1.status_code == 202
            ev1_id = r1.json()["event"]["id"]

            r2 = raw.post(
                "/hooks/held-hook",
                json={"event": "pr_closed", "pr": 43},
                headers={"X-Herdr-Webhook-Secret": held_wh["secret"]},
            )
            assert r2.status_code == 202
            ev2_id = r2.json()["event"]["id"]

            with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
                wh_list = {w["slug"]: w for w in hub.list_webhooks()}
                assert wh_list["held-hook"]["held_count"] == 2
                assert wh_list["held-hook"]["last_triggered_at"] is not None

                approved = hub.approve_webhook_event(ev1_id)
                assert approved["status"] == "dispatched"
                assert approved["run_id"] == r_idle["id"]
                assert approved["terminal"] == "dev-host-1/t-idle"
                assert "Delivered prompt to coder" in approved["summary"]
                assert approved["decided_at"] is not None
                assert len(sent_calls) == 1
                assert sent_calls[0][0] == "t-idle"
                assert "Inbound webhook 'held-hook' (pr_opened)" in sent_calls[0][1]

                # Second approve -> 409
                with pytest.raises(HubError) as exc_dup_app:
                    hub.approve_webhook_event(ev1_id)
                assert exc_dup_app.value.status_code == 409

                # Reject ev2 -> rejected; second reject / approve -> 409
                rejected = hub.reject_webhook_event(ev2_id)
                assert rejected["status"] == "rejected"
                assert rejected["decided_at"] is not None
                with pytest.raises(HubError) as exc_dup_rej:
                    hub.reject_webhook_event(ev2_id)
                assert exc_dup_rej.value.status_code == 409
                with pytest.raises(HubError) as exc_app_rej:
                    hub.approve_webhook_event(ev2_id)
                assert exc_app_rej.value.status_code == 409

                wh_list = {w["slug"]: w for w in hub.list_webhooks()}
                assert wh_list["held-hook"]["held_count"] == 0

            # 2. Failed approve when target persistent agent has no live terminal
            r_miss = raw.post(
                "/hooks/missing-hook",
                json={"ping": 1},
                headers={"X-Herdr-Webhook-Secret": missing_wh["secret"]},
            )
            assert r_miss.status_code == 202
            miss_ev_id = r_miss.json()["event"]["id"]
            with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
                failed_ev = hub.approve_webhook_event(miss_ev_id)
                assert failed_ev["status"] == "failed"
                assert "no live persistent terminal for agent 'ghost'" in failed_ev["error"]

            # 3. Auto-dispatch to busy persistent terminal returns 202 and queues in hub messages
            r_busy_ev = raw.post(
                "/hooks/busy-hook",
                json={"event": "issue_created"},
                headers={"X-Herdr-Webhook-Secret": busy_wh["secret"]},
            )
            assert r_busy_ev.status_code == 202
            busy_ev = _wait_webhook_settled(app.state.store, r_busy_ev.json()["event"]["id"])
            assert busy_ev["status"] == "dispatched"
            assert busy_ev["terminal"] == "dev-host-1/t-busy"
            assert "Queued prompt for planner" in busy_ev["summary"]

            # 4. Auto-dispatch to temp target returns 202 and calls team spawn in background
            r_temp_ev = raw.post(
                "/hooks/temp-hook",
                json={"event": "nightly_check"},
                headers={"X-Herdr-Webhook-Secret": auto_temp_wh["secret"]},
            )
            assert r_temp_ev.status_code == 202
            temp_ev = _wait_webhook_settled(app.state.store, r_temp_ev.json()["event"]["id"])
            assert temp_ev["status"] == "dispatched"
            assert temp_ev["run_id"] == "run-wh-temp-1"
            assert temp_ev["terminal"] == "dev-host-1/t-temp"
            assert cli_calls[-1][:3] == ["spawn", "--task", temp_ev["rendered_prompt"]]
            assert cli_calls[-1][-2:] == ["--", "coder"]


def test_cli_team_webhooks_roundtrip(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sent_calls: list[tuple[str, str]] = []
    hc = RealisticHcRunner(
        terminals=[{"address": "t-cli", "state": "live", "status": "idle"}],
    )

    def fake_hc_sender(addr: str, body: str) -> tuple[bool, dict[str, Any]]:
        sent_calls.append((addr, body))
        return True, {"ok": True}

    cfg = TeamConfig(default_machine="local", hub_machine="local")
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hc_runner=hc.hub_runner,
        hc_sender=fake_hc_sender,
        hub_machine="local",
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            run = hub.create_run_intent("", "coder", "local", terminal="local/t-cli", is_temp=False)
            hub.update_run(run["id"], status="running")
            hc.terminals[0]["labels"] = {"team.run": run["id"]}

            # 1. Create
            assert (
                cli.main(
                    [
                        "webhooks",
                        "create",
                        "cli-hook",
                        "--name",
                        "CLI Hook",
                        "--mode",
                        "persistent",
                        "--agent",
                        "coder",
                        "--json",
                    ],
                    cfg=cfg,
                    hub_client=hub,
                )
                == 0
            )
            created = json.loads(capsys.readouterr().out)
            wh = created["webhook"]
            secret1 = created["secret"]
            assert wh["slug"] == "cli-hook"
            assert secret1.startswith("whsec_")

            # 2. List (human + json)
            assert cli.main(["webhooks", "list", "--json"], cfg=cfg, hub_client=hub) == 0
            listed = json.loads(capsys.readouterr().out)
            assert len(listed) == 1
            _assert_no_secret_leak(listed, secret1)

            assert cli.main(["webhooks", "list"], cfg=cfg, hub_client=hub) == 0
            list_txt = capsys.readouterr().out
            assert "cli-hook" in list_txt

            # 3. Update
            assert (
                cli.main(
                    ["webhooks", "update", wh["id"], "--name", "CLI Hook 2", "--disable", "--json"],
                    cfg=cfg,
                    hub_client=hub,
                )
                == 0
            )
            upd = json.loads(capsys.readouterr().out)
            assert upd["name"] == "CLI Hook 2"
            assert upd["enabled"] is False

            assert (
                cli.main(
                    ["webhooks", "update", wh["id"], "--enable", "--json"],
                    cfg=cfg,
                    hub_client=hub,
                )
                == 0
            )
            assert json.loads(capsys.readouterr().out)["enabled"] is True

            # 4. Rotate secret
            assert (
                cli.main(
                    ["webhooks", "rotate-secret", wh["id"], "--json"],
                    cfg=cfg,
                    hub_client=hub,
                )
                == 0
            )
            rotated = json.loads(capsys.readouterr().out)
            secret2 = rotated["secret"]
            assert secret2 != secret1

            # Trigger two events via raw HTTP
            with httpx.Client(base_url="http://testserver", transport=transport) as raw:
                r_a = raw.post(
                    "/hooks/cli-hook",
                    json={"event": "ev_a"},
                    headers={"X-Herdr-Webhook-Secret": secret2},
                )
                r_b = raw.post(
                    "/hooks/cli-hook",
                    json={"event": "ev_b"},
                    headers={"X-Herdr-Webhook-Secret": secret2},
                )
                assert r_a.status_code == 202
                assert r_b.status_code == 202
                ev_a_id = r_a.json()["event"]["id"]
                ev_b_id = r_b.json()["event"]["id"]

            # 5. Events list
            assert (
                cli.main(
                    ["webhooks", "events", "--webhook", wh["id"], "--status", "held", "--json"],
                    cfg=cfg,
                    hub_client=hub,
                )
                == 0
            )
            evs = json.loads(capsys.readouterr().out)
            assert len(evs) == 2

            # 6. Approve + Reject
            assert cli.main(["webhooks", "approve", ev_a_id, "--json"], cfg=cfg, hub_client=hub) == 0
            app_res = json.loads(capsys.readouterr().out)
            assert app_res["status"] == "dispatched"
            assert len(sent_calls) == 1

            assert cli.main(["webhooks", "reject", ev_b_id, "--json"], cfg=cfg, hub_client=hub) == 0
            rej_res = json.loads(capsys.readouterr().out)
            assert rej_res["status"] == "rejected"

            # 7. Delete
            assert cli.main(["webhooks", "delete", wh["id"], "--json"], cfg=cfg, hub_client=hub) == 0
            assert json.loads(capsys.readouterr().out) == {"deleted": True, "id": wh["id"]}
            assert hub.list_webhooks() == []
            assert hub.list_webhook_events() == []
    finally:
        app.state.store.close()


def test_hub_store_private_dir_and_sqlite_sidecars_under_umask_022(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    db_path = state_dir / "hub.db"
    wal_path = Path(f"{db_path}-wal")
    shm_path = Path(f"{db_path}-shm")

    prev_umask = os.umask(0o022)
    store: HubStore | None = None
    try:
        store = HubStore(db_path)
        wh, secret = store.create_webhook(
            slug="perm-hook",
            name="Perm Hook",
            agent="coder",
        )
        assert wh["slug"] == "perm-hook"
        assert secret.startswith("whsec_")

        if os.name == "posix":
            assert (os.lstat(state_dir).st_mode & 0o777) == 0o700
        for path in (db_path, wal_path, shm_path):
            assert path.exists(), f"Expected SQLite file to exist: {path}"
            if os.name == "posix":
                assert (os.lstat(path).st_mode & 0o777) == 0o600

        # Guard restored caller's umask
        current_umask = os.umask(0o022)
        os.umask(current_umask)
        if os.name == "posix":
            assert current_umask == 0o022
    finally:
        if store is not None:
            store.close()
        os.umask(prev_umask)


def test_hub_store_repairs_permissive_dir_and_sidecars_on_reopen(tmp_path: Path) -> None:
    state_dir = tmp_path / "reopen_state"
    db_path = state_dir / "hub.db"
    wal_path = Path(f"{db_path}-wal")
    shm_path = Path(f"{db_path}-shm")

    prev_umask = os.umask(0o022)
    raw_conn: sqlite3.Connection | None = None
    store: HubStore | None = None
    try:
        state_dir.mkdir(mode=0o755)
        os.chmod(state_dir, 0o755)

        raw_conn = sqlite3.connect(str(db_path))
        raw_conn.execute("PRAGMA journal_mode=WAL")
        raw_conn.execute("CREATE TABLE IF NOT EXISTS probe (x INT)")
        raw_conn.execute("INSERT INTO probe VALUES (1)")
        raw_conn.commit()

        for path in (db_path, wal_path, shm_path):
            assert path.exists()
            os.chmod(path, 0o644)
            if os.name == "posix":
                assert (os.lstat(path).st_mode & 0o777) == 0o644
        if os.name == "posix":
            assert (os.lstat(state_dir).st_mode & 0o777) == 0o755

        store = HubStore(db_path)
        if os.name == "posix":
            assert (os.lstat(state_dir).st_mode & 0o777) == 0o700
            for path in (db_path, wal_path, shm_path):
                assert (os.lstat(path).st_mode & 0o777) == 0o600
    finally:
        if store is not None:
            store.close()
        if raw_conn is not None:
            raw_conn.close()
        os.umask(prev_umask)


def test_hub_store_fails_closed_on_symlinks_foreign_owner_or_chmod_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # :memory: does not touch the filesystem
    mem_store = HubStore(":memory:")
    mem_store.close()

    # 1. Symlinked state directory fails closed before opening SQLite
    real_dir = tmp_path / "real_dir"
    real_dir.mkdir(mode=0o700)
    link_dir = tmp_path / "link_dir"
    link_dir.symlink_to(real_dir)
    with pytest.raises(PermissionError, match="symlink"):
        HubStore(link_dir / "hub.db")

    # 2. Symlinked db, -wal, or -shm file fails closed
    for suffix in ("", "-wal", "-shm"):
        case_dir = tmp_path / f"sym_{suffix.lstrip('-') or 'db'}"
        case_dir.mkdir(mode=0o700)
        target = tmp_path / f"target_{suffix.lstrip('-') or 'db'}"
        target.write_bytes(b"")
        target.chmod(0o600)
        (case_dir / f"hub.db{suffix}").symlink_to(target)
        with pytest.raises(PermissionError, match="symlink"):
            HubStore(case_dir / "hub.db")

    # 3. Foreign ownership on state dir or sidecar fails closed
    if hasattr(os, "geteuid"):
        owned_dir = tmp_path / "owned_dir"
        owned_dir.mkdir(mode=0o700)
        monkeypatch.setattr(os, "geteuid", lambda: os.getuid() + 1)
        with pytest.raises(PermissionError, match="not owned"):
            HubStore(owned_dir / "hub.db")
        monkeypatch.undo()

    # 4. Failing chmod fails closed instead of swallowing OSError
    ro_dir = tmp_path / "chmod_fail"
    ro_dir.mkdir(mode=0o755)
    os.chmod(ro_dir, 0o755)

    def _deny_chmod(path: Any, mode: int) -> None:
        raise OSError("chmod denied")

    monkeypatch.setattr(os, "chmod", _deny_chmod)
    with pytest.raises(OSError, match="chmod denied"):
        HubStore(ro_dir / "hub.db")
