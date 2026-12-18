"""Tests for permanent core identity discovery, strict boundaries, migration, and repair."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli, hub_server
from herdr_team.config import TeamConfig
from herdr_team.hub import migrations
from herdr_team.hub.store_core import HubStore
from herdr_team.hub_client import HubClient, HubError
from herdr_team.hub_server import create_app
from herdr_team.identity import (
    IDENTITY_CAPABILITY,
    IDENTITY_VERSION,
    IdentityCache,
    IdentityContext,
    IdentityRebindError,
    IdentityUnavailableError,
    InvalidIdentityError,
    UnreachableMachineError,
    discover_identity_context,
)
from herdr_team.terminals import TerminalIndex
from tests._asgi import SyncASGITransport
from tests._hub_fixtures import (
    HUB_TOKEN,
    IdentityHcRunner,
    _asgi_client,
    _hub_hc_wrapper,
)
from tests._hub_fixtures import _auth_headers as _auth


def test_discovery_resolves_locally_survives_alias_rename_and_detects_wipe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("socket.gethostname", lambda: "completely-different-host.local")

    runner_a = IdentityHcRunner(
        server_status={"core": {"id": "A-core-111", "name": "laptop-a"}},
        machine_ls={
            "machines": [
                {"id": "B-core-222", "name": "box-old", "state": "connected"},
                {"id": "H-core-999", "name": "hub", "state": "connected"},
                {"id": "C-core-333", "name": "offline-box", "state": "disconnected"},
            ]
        },
        ls_payload={
            # Real `hc ls --all --json` omits `local_machine` and `labels`.
            "machines": [
                {"name": "box-old", "state": "connected"},
                {"name": "hub", "state": "connected"},
                {"name": "offline-box", "state": "disconnected"},
            ],
            "terminals": [
                {"address": "t12", "state": "live", "status": "idle"},
                {"address": "box-old/t12", "state": "live", "status": "working"},
                {"address": "hub/t12", "state": "live", "status": "done"},
            ],
        },
    )
    runner_b = IdentityHcRunner(
        server_status={"core": {"id": "B-core-222", "name": "worker-b"}},
        machine_ls={
            "machines": [
                {"id": "A-core-111", "name": "mac-a", "state": "connected"},
            ]
        },
        ls_payload={
            "machines": [{"name": "mac-a", "state": "connected"}],
            "terminals": [
                {"address": "t12", "state": "live", "status": "working"},
                {"address": "mac-a/t12", "state": "live", "status": "idle"},
            ],
        },
    )

    ctx_a = discover_identity_context(hc_runner=runner_a)
    ctx_b = discover_identity_context(hc_runner=runner_b)

    assert ctx_a.own_machine == "core:A-core-111"
    assert ctx_b.own_machine == "core:B-core-222"

    # Two non-hub clients sharing t12 normalize to distinct canonical keys.
    assert ctx_a.normalize_terminal("t12") == "core:A-core-111/t12"
    assert ctx_a.normalize_terminal("local/t12") == "core:A-core-111/t12"
    assert ctx_b.normalize_terminal("t12") == "core:B-core-222/t12"
    assert ctx_b.normalize_terminal("local/t12") == "core:B-core-222/t12"
    assert ctx_a.normalize_terminal("box-old/t12") == "core:B-core-222/t12"
    assert ctx_b.normalize_terminal("mac-a/t12") == "core:A-core-111/t12"

    # Observer-local route conversion never passes core:<id> to hc.
    assert ctx_a.route_for_machine("core:A-core-111") is None
    assert ctx_a.route_for_terminal("core:A-core-111/t12") == "t12"
    assert ctx_a.route_for_machine("core:B-core-222") == "box-old"
    assert ctx_a.route_for_terminal("core:B-core-222/t12") == "box-old/t12"

    # Absent or disconnected IDs are unreachable, never local.
    with pytest.raises(UnreachableMachineError):
        ctx_a.route_for_terminal("core:C-core-333/t12")
    with pytest.raises(UnreachableMachineError):
        ctx_a.route_for_terminal("core:unknown-999/t12")

    # Unknown prefix raises InvalidIdentityError instead of treating as local.
    with pytest.raises(InvalidIdentityError):
        ctx_a.normalize_terminal("unknown-alias/t12")

    # Enriching `hc ls` supplies envelope + canonical terminal addresses/machines.
    raw_ls_a = runner_a(["hc", "ls", "--all", "--json"])
    enriched_a = ctx_a.enrich_snapshot(json.loads(raw_ls_a.stdout))
    assert enriched_a["identity_version"] == IDENTITY_VERSION
    assert enriched_a["observer_machine"] == "core:A-core-111"
    assert enriched_a["local_machine"] == "core:A-core-111"
    assert set(enriched_a["complete_machines"]) == {
        "core:A-core-111",
        "core:B-core-222",
        "core:H-core-999",
    }
    assert [t["address"] for t in enriched_a["terminals"]] == [
        "core:A-core-111/t12",
        "core:B-core-222/t12",
        "core:H-core-999/t12",
    ]
    idx_a = TerminalIndex.from_snapshot(enriched_a, identity_ctx=ctx_a)
    assert idx_a.route_for_terminal("core:B-core-222/t12") == "box-old/t12"

    # Alias rename preserves permanent core ID; cache detects alias rebind before effects.
    cache = IdentityCache()
    cached = cache.get(hc_runner=runner_a)
    assert cached.own_machine == "core:A-core-111"

    runner_a.machine_ls = {
        "machines": [
            {"id": "B-core-222", "name": "box-renamed", "state": "connected"},
        ]
    }
    with pytest.raises(IdentityRebindError):
        cache.verify_before_effect(hc_runner=runner_a)

    # Fresh discovery after rename keeps core:B-core-222 and routes via new alias.
    renamed_ctx = discover_identity_context(hc_runner=runner_a)
    assert renamed_ctx.route_for_terminal("core:B-core-222/t12") == "box-renamed/t12"

    # Wiped core state yields a new identity and triggers rebind detection.
    runner_wiped = IdentityHcRunner(
        server_status={"core": {"id": "A-wiped-222", "name": "laptop-a"}},
        machine_ls={"machines": []},
    )
    wiped_ctx = discover_identity_context(hc_runner=runner_wiped)
    assert wiped_ctx.own_machine == "core:A-wiped-222"
    with pytest.raises(IdentityRebindError):
        ctx_a.verify_consistent(wiped_ctx)


def test_normalize_machine_maps_local_core_hostname_and_keeps_aliases_first() -> None:
    ctx = IdentityContext.from_discovery(
        {"core": {"id": "A-core-111", "name": "Laptop-A"}},
        {"machines": [{"id": "B-core-222", "name": "box", "state": "connected"}]},
    )
    assert ctx.normalize_machine("laptop-a") == ctx.own_machine
    assert ctx.normalize_machine(" LAPTOP-A ") == ctx.own_machine
    assert ctx.normalize_machine("box") == "core:B-core-222"
    with pytest.raises(InvalidIdentityError):
        ctx.normalize_machine("laptop-b")


@pytest.mark.parametrize(
    ("server_status", "machine_ls", "fail_status"),
    [
        ({}, {"machines": []}, True),
        ({"core": {}}, {"machines": []}, False),
        ({"core": {"id": "local"}}, {"machines": []}, False),
        ({"core": {"id": "core:double"}}, {"machines": []}, False),
        ({"core": {"id": "bad id with spaces"}}, {"machines": []}, False),
        ({"core": {"id": "A"}}, {"machines": "not-a-list"}, False),
        ({"core": {"id": "A"}}, {"machines": [{"id": "", "name": "box"}]}, False),
        (
            {"core": {"id": "A"}},
            {"machines": [{"id": "B", "name": "local", "state": "connected"}]},
            False,
        ),
        (
            {"core": {"id": "A"}},
            {
                "machines": [
                    {"id": "B", "name": "dup", "state": "connected"},
                    {"id": "C", "name": "dup", "state": "connected"},
                ]
            },
            False,
        ),
        (
            {"core": {"id": "A"}},
            {"machines": [{"id": "A", "name": "self-alias", "state": "connected"}]},
            False,
        ),
    ],
)
def test_malformed_or_ambiguous_discovery_returns_identity_unavailable(
    server_status: dict[str, Any],
    machine_ls: dict[str, Any],
    fail_status: bool,
) -> None:
    runner = IdentityHcRunner(
        server_status=server_status,
        machine_ls=machine_ls,
        fail_server_status=fail_status,
    )
    with pytest.raises(IdentityUnavailableError) as exc_info:
        discover_identity_context(hc_runner=runner)
    assert exc_info.value.status_code == 503
    assert exc_info.value.code == "identity_unavailable"


def test_strict_hub_boundaries_reject_invalid_payloads_with_zero_side_effects(
    tmp_path: Path,
) -> None:
    runner = IdentityHcRunner(
        server_status={"core": {"id": "H", "name": "hub-box"}},
        machine_ls={"machines": [{"id": "A", "name": "client-a", "state": "connected"}]},
    )
    app = create_app(
        db_path=tmp_path / "strict.db",
        hub_token=HUB_TOKEN,
        hc_runner=_hub_hc_wrapper(runner),
        discover_identity=True,
        advertise_identity_capability=True,
        start_scheduler=False,
    )
    with _asgi_client(app) as client:
        # /healthz and /snapshot advertise identity_version, canonical hub_machine, and capability.
        hz = client.get("/healthz", headers=_auth())
        assert hz.status_code == 200
        hz_data = hz.json()
        assert hz_data["identity_version"] == IDENTITY_VERSION
        assert hz_data["hub_machine"] == "core:H"
        assert hz_data["hub_display_name"] == "hub-box"
        assert IDENTITY_CAPABILITY in hz_data["capabilities"]

        snap_res = client.get("/snapshot", headers=_auth())
        assert snap_res.status_code == 200
        snap_data = snap_res.json()
        assert snap_data["identity_version"] == IDENTITY_VERSION
        assert snap_data["hub_machine"] == "core:H"
        assert IDENTITY_CAPABILITY in snap_data["capabilities"]

        # Reject invalid run intents with 400 invalid_identity and zero DB writes.
        for bad_run in (
            {"bead_id": "bd-1", "agent": "coder", "machine": "local"},
            {"bead_id": "bd-1", "agent": "coder"},
            {"bead_id": "bd-1", "agent": "coder", "machine": "client-a"},
            {"bead_id": "bd-1", "agent": "coder", "machine": "core:A", "terminal": "t12"},
            {"bead_id": "bd-1", "agent": "coder", "machine": "core:A", "terminal": "core:B/t12"},
            {"bead_id": "bd-1", "agent": "coder", "machine": "core:A", "lead_addr": "t0"},
        ):
            r = client.post("/runs/intent", json=bad_run, headers=_auth())
            assert r.status_code == 400, bad_run
            assert r.json()["detail"] == "invalid_identity"
        assert client.get("/runs", headers=_auth()).json()["items"] == []

        # Valid canonical run with empty optional terminal & human sentinel lead succeeds.
        ok_run = client.post(
            "/runs/intent",
            json={
                "bead_id": "bd-1",
                "agent": "coder",
                "machine": "core:A",
                "terminal": "",
                "lead_addr": "human",
            },
            headers=_auth(),
        )
        assert ok_run.status_code == 201
        run_id = ok_run.json()["id"]

        # Reject inconsistent patch terminal prefix.
        bad_patch = client.patch(
            f"/runs/{run_id}",
            json={"terminal": "core:H/t12"},
            headers=_auth(),
        )
        assert bad_patch.status_code == 400
        assert bad_patch.json()["detail"] == "invalid_identity"
        assert client.get(f"/runs/{run_id}", headers=_auth()).json()["terminal"] == ""

        # Reject invalid messages and preserve documented sentinels.
        for bad_msg in (
            {"from_addr": "t1", "to_addr": "core:A/t12", "body": "hi"},
            {"from_addr": "local/t1", "to_addr": "core:A/t12", "body": "hi"},
            {"from_addr": "human", "to_addr": "t12", "body": "hi"},
            {"from_addr": "human", "to_addr": "automation", "body": "hi"},
            {"from_addr": "human", "to_addr": "coder", "body": "hi"},
        ):
            rm = client.post("/messages", json=bad_msg, headers=_auth())
            assert rm.status_code == 400, bad_msg
            assert rm.json()["detail"] == "invalid_identity"
        assert client.get("/messages", headers=_auth()).json()["items"] == []

        for sender_sentinel in ("human", "automation", "webhook", "watchdog"):
            rm_ok = client.post(
                "/messages",
                json={
                    "from_addr": sender_sentinel,
                    "to_addr": "core:A/t12",
                    "body": f"from {sender_sentinel}",
                    "status": "queued",
                },
                headers=_auth(),
            )
            assert rm_ok.status_code == 201

        msg_id = client.get("/messages", headers=_auth()).json()["items"][0]["id"]
        bad_deliv_patch = client.patch(
            f"/messages/{msg_id}",
            json={"delivered_to": "local/t12"},
            headers=_auth(),
        )
        assert bad_deliv_patch.status_code == 400
        assert bad_deliv_patch.json()["detail"] == "invalid_identity"

        # Reject invalid questions while preserving optional empty/human fields.
        for bad_q in (
            {"bead_id": "bd-1", "question": "Proceed?", "terminal": "t12"},
            {"bead_id": "bd-1", "question": "Proceed?", "lead_addr": "local/t0"},
        ):
            rq = client.post("/questions", json=bad_q, headers=_auth())
            assert rq.status_code == 400
            assert rq.json()["detail"] == "invalid_identity"
        assert client.get("/questions", headers=_auth()).json()["items"] == []

        ok_q = client.post(
            "/questions",
            json={"bead_id": "bd-1", "question": "Proceed?", "terminal": "", "lead_addr": "human"},
            headers=_auth(),
        )
        assert ok_q.status_code == 201

        # Reject malformed external snapshot envelopes before store or activity mutation.
        now_utc = datetime.now(UTC).isoformat()
        bad_snapshots = [
            {"terminals": [{"address": "t12"}]},
            {
                "identity_version": 1,
                "observer_machine": "local",
                "captured_at": now_utc,
                "complete_machines": ["core:A"],
                "terminals": [],
            },
            {
                "identity_version": 1,
                "observer_machine": "core:A",
                "local_machine": "local",
                "captured_at": now_utc,
                "complete_machines": ["core:A"],
                "terminals": [],
            },
            {
                "identity_version": 1,
                "observer_machine": "core:A",
                "captured_at": "2026-01-01T00:00:00",  # naive, non-UTC
                "complete_machines": ["core:A"],
                "terminals": [],
            },
            {
                "identity_version": 1,
                "observer_machine": "core:A",
                "captured_at": now_utc,
                "complete_machines": ["core:A"],
                "terminals": [{"address": "core:A/t12", "machine": "core:B"}],
            },
        ]
        for bad_snap in bad_snapshots:
            rr = client.post("/reconcile", json=bad_snap, headers=_auth())
            assert rr.status_code == 400
            assert rr.json()["detail"] == "invalid_identity"
            rd = client.post("/messages/deliver", json=bad_snap, headers=_auth())
            assert rd.status_code == 400
            assert rd.json()["detail"] == "invalid_identity"

        # Foreign complete snapshot from core:A cannot mark core:H run exited or probe local activity.
        r_hub_run = client.post(
            "/runs/intent",
            json={"bead_id": "bd-hub", "agent": "coder", "machine": "core:H", "terminal": "core:H/t12"},
            headers=_auth(),
        )
        assert r_hub_run.status_code == 201
        hub_run_id = r_hub_run.json()["id"]
        client.patch(f"/runs/{hub_run_id}", json={"status": "running"}, headers=_auth())

        foreign_snap = {
            "identity_version": 1,
            "observer_machine": "core:A",
            "local_machine": "core:A",
            "captured_at": now_utc,
            "complete_machines": ["core:A"],
            "terminals": [{"address": "core:A/t99", "machine": "core:A", "state": "live", "pid": 999999}],
        }
        rec_foreign = client.post("/reconcile", json=foreign_snap, headers=_auth())
        assert rec_foreign.status_code == 200
        assert rec_foreign.json()["exited_unreported"] == []
        assert client.get(f"/runs/{hub_run_id}", headers=_auth()).json()["status"] == "running"
        assert client.get("/activity", headers=_auth()).json()["items"] == {}


def test_unreachable_canonical_message_defers_without_spending_attempts(tmp_path: Path) -> None:
    runner = IdentityHcRunner(
        server_status={"core": {"id": "H", "name": "hub"}},
        machine_ls={"machines": [{"id": "B", "name": "box-b", "state": "disconnected"}]},
    )
    sent: list[tuple[str, str]] = []
    app = create_app(
        db_path=tmp_path / "defer.db",
        hub_token=HUB_TOKEN,
        hc_runner=_hub_hc_wrapper(runner),
        hc_sender=lambda addr, body: sent.append((addr, body)) or True,
        discover_identity=True,
        start_scheduler=False,
    )
    with _asgi_client(app) as client:
        m = client.post(
            "/messages",
            json={
                "from_addr": "human",
                "to_addr": "core:B/t12",
                "body": "hello offline",
                "status": "queued",
            },
            headers=_auth(),
        )
        assert m.status_code == 201
        mid = m.json()["id"]

        snap = {
            "identity_version": 1,
            "observer_machine": "core:H",
            "local_machine": "core:H",
            "captured_at": datetime.now(UTC).isoformat(),
            "complete_machines": ["core:H"],
            "machines": [{"id": "core:B", "name": "box-b", "state": "disconnected"}],
            "terminals": [{"address": "core:H/t12", "machine": "core:H", "state": "live", "status": "idle"}],
        }
        res = client.post("/messages/deliver", json=snap, headers=_auth()).json()
        assert res["skipped"] == 1
        assert res["delivered"] == []
        assert sent == []
        assert client.get("/messages", headers=_auth()).json()["items"][0]["attempts"] == 0

        # Direct delivery to disconnected target returns 400 route error without marking delivered.
        one = client.post(f"/messages/{mid}/deliver", json=snap, headers=_auth())
        assert one.status_code == 400
        assert one.json()["error"] == "unreachable_machine"
        assert client.get("/messages", headers=_auth()).json()["items"][0]["status"] == "queued"
        assert client.get("/messages", headers=_auth()).json()["items"][0]["attempts"] == 0


def test_config_identity_and_repair_cli_and_hub_startup(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "cli_hub.db"
    with monkeypatch.context() as legacy:
        legacy.setattr(migrations, "MIGRATIONS", [(v, fn) for v, fn in migrations.MIGRATIONS if v <= 14])
        s = HubStore(db_path)
        try:
            _, run = s.create_run_intent(bead_id="bd-cli", agent="coder", machine="local")
        finally:
            s.close()

    runner = IdentityHcRunner(
        server_status={"core": {"id": "H", "name": "hub-cli"}},
        machine_ls={"machines": [{"id": "A", "name": "box-a", "state": "connected"}]},
    )
    cfg = TeamConfig(hub_machine="stale-display-name", db_path=str(db_path))

    # `team config identity --json` reports discovered core and marks config display-only.
    rc_id = cli.main(["config", "identity", "--json"], cfg=cfg, hc_runner=runner)
    assert rc_id == 0
    id_out = json.loads(capsys.readouterr().out)
    assert id_out["own_machine"] == "core:H"
    assert id_out["configured_hub_machine_display"] == "stale-display-name"
    assert id_out["machines"][0]["id"] == "core:A"

    # Failed discovery returns explicit identity_unavailable.
    bad_runner = IdentityHcRunner(fail_server_status=True)
    rc_fail = cli.main(["config", "identity", "--json"], cfg=cfg, hc_runner=bad_runner)
    assert rc_fail == 1
    assert json.loads(capsys.readouterr().out)["error"] == "identity_unavailable"

    # `team config identity-repair` defaults to preview and applies only with --apply.
    app = create_app(
        db_path=db_path,
        hub_token=HUB_TOKEN,
        hc_runner=_hub_hc_wrapper(runner),
        discover_identity=True,
        start_scheduler=False,
    )
    mapping_file = tmp_path / "repairs.json"
    mapping_file.write_text(
        json.dumps(
            [
                {
                    "entity_type": "runs",
                    "row_id": run["id"],
                    "field": "machine",
                    "expected_old_value": "local",
                    "replacement": "core:A",
                    "evidence": "cli mapping",
                }
            ]
        ),
        encoding="utf-8",
    )
    transport = SyncASGITransport(app)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            rc_prev = cli.main(
                ["config", "identity-repair", "--file", str(mapping_file), "--json"],
                cfg=cfg,
                hub_client=hub,
            )
            assert rc_prev == 0
            prev_out = json.loads(capsys.readouterr().out)
            assert prev_out["dry_run"] is True
            assert prev_out["would_apply"] == 1
            assert hub.get_run(run["id"])["identity_state"] == "unresolved"

            rc_apply = cli.main(
                ["config", "identity-repair", "--file", str(mapping_file), "--apply", "--json"],
                cfg=cfg,
                hub_client=hub,
            )
            assert rc_apply == 0
            apply_out = json.loads(capsys.readouterr().out)
            assert apply_out["dry_run"] is False
            assert apply_out["applied"] == 1
            assert hub.get_run(run["id"])["identity_state"] == "canonical"
    finally:
        app.state.store.close()

    # hub_server.main discovers identity locally and ignores --hub-machine for execution identity.
    tok_file = tmp_path / "hub-token"
    tok_file.write_text(HUB_TOKEN, encoding="utf-8")
    monkeypatch.setenv("HERDR_TEAM_HUB_TOKEN_FILE", str(tok_file))
    monkeypatch.setenv("HERDR_TEAM_DB_PATH", str(tmp_path / "srv.db"))
    with pytest.raises(SystemExit) as sys_err:
        hub_server.main(["--hub-machine", "legacy-name"], hc_runner=bad_runner, run_server=False)
    assert sys_err.value.code == 1
    assert "identity_unavailable" in capsys.readouterr().err

    hub_server.main(["--hub-machine", "legacy-name"], hc_runner=runner, run_server=False)
    # Also verify HubClient actionable error formatting & compatibility check.
    compat_app = create_app(
        db_path=tmp_path / "compat.db",
        hub_token=HUB_TOKEN,
        hc_runner=_hub_hc_wrapper(runner),
        discover_identity=True,
        start_scheduler=False,
    )
    compat_transport = SyncASGITransport(compat_app)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=compat_transport) as chub:
            health = chub.check_identity_compatibility()
            assert health["identity_version"] == IDENTITY_VERSION
            assert health["hub_machine"] == "core:H"
            with pytest.raises(HubError, match="Upgrade client"):
                chub.create_run_intent("bd-x", "coder", "local")
    finally:
        compat_app.state.store.close()
