"""Tests for isolating run usage updates from global /snapshot revisions and ETag caches."""

from __future__ import annotations

import gzip
import json
import threading
from pathlib import Path
from typing import Any

import pytest
from starlette.requests import Request

from herdr_team.hub import http as hub_http
from herdr_team.hub.http import json_response_maybe_gzip
from herdr_team.hub_server import HubStore, create_app
from tests._hub_fixtures import HUB_TOKEN, _asgi_client, _auth_headers


def _create_running_run(
    store: HubStore,
    *,
    agent: str = "coder",
    machine: str = "dev-host-1",
    terminal: str = "dev-host-1/t1",
    bead_id: str = "",
    project: str = "proj-a",
) -> dict[str, Any]:
    code, run = store.create_run_intent(
        bead_id=bead_id,
        agent=agent,
        machine=machine,
        project=project,
        repo="/repo",
        terminal=terminal,
        lead_addr="dev-host-1/t99",
        is_temp=False,
        harness="claude",
        model="claude-sonnet-4-5",
    )
    assert code in (200, 201)
    updated = store.update_run(run["id"], {"status": "running"})
    assert updated is not None
    return updated


def _make_request(accept_encoding: str = "") -> Request:
    headers = [(b"accept-encoding", accept_encoding.encode("latin-1"))] if accept_encoding else []
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/snapshot",
        "headers": headers,
        "query_string": b"",
    }
    return Request(scope)


def test_record_run_usage_does_not_bump_global_revision_or_snapshot_etag(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "usage_isolation.db",
        hub_token=HUB_TOKEN,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    store = app.state.store
    with _asgi_client(app) as client:
        run = _create_running_run(store, terminal="dev-host-1/t1")
        run_id = run["id"]

        snap1 = client.get("/snapshot", headers=_auth_headers())
        assert snap1.status_code == 200
        etag1 = snap1.headers["etag"]
        rev1 = store.revision

        obs1 = store.record_run_usage(
            run_id,
            {
                "new_tokens": 120_000,
                "total_tokens": 300_000,
                "context_tokens": 80_000,
                "context_window": 200_000,
                "compactions": 0,
            },
            reinject_tokens=250_000,
            reinject_on_compact=True,
        )
        assert obs1 is not None
        assert store.revision == rev1
        snap_after_1 = client.get(
            "/snapshot",
            headers={**_auth_headers(), "If-None-Match": etag1},
        )
        assert snap_after_1.status_code == 304

        obs2 = store.record_run_usage(
            run_id,
            {
                "new_tokens": 260_000,
                "total_tokens": 440_000,
                "context_tokens": 120_000,
                "context_window": 200_000,
                "compactions": 0,
            },
            reinject_tokens=250_000,
            reinject_on_compact=True,
        )
        assert obs2 is not None
        assert bool(obs2["protocol_refresh_pending"]) is True
        assert store.revision == rev1
        snap_after_2 = client.get(
            "/snapshot",
            headers={**_auth_headers(), "If-None-Match": etag1},
        )
        assert snap_after_2.status_code == 304

        acked = store.ack_protocol_refresh(
            run_id,
            target_tokens=260_000,
            target_compactions=0,
            reason=str(obs2["protocol_refresh_reason"]),
            refresh_bytes=1200,
            reinject_tokens=250_000,
            reinject_on_compact=True,
        )
        assert acked is not None
        assert not acked["protocol_refresh_pending"]
        assert store.revision > rev1


def test_get_usage_endpoint_returns_items_etag_304_and_updates_on_usage_change(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "usage_endpoint.db",
        hub_token=HUB_TOKEN,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    store = app.state.store
    canonical_addr = "dev-host-1/t1"
    with _asgi_client(app) as client:
        run1 = _create_running_run(store, machine="dev-host-1", terminal=canonical_addr)

        r0 = client.get("/usage", headers=_auth_headers())
        assert r0.status_code == 200
        etag0 = r0.headers.get("etag")
        assert etag0
        assert r0.headers.get("cache-control") == "no-cache"
        body0 = r0.json()
        assert isinstance(body0["version"], int)
        assert isinstance(body0["items"], dict)
        assert body0["hub_machine"] == "dev-host-1"
        assert canonical_addr not in body0["items"]

        r0_304 = client.get("/usage", headers={**_auth_headers(), "If-None-Match": etag0})
        assert r0_304.status_code == 304

        usage_payload = {
            "new_tokens": 120_000,
            "total_tokens": 300_000,
            "context_tokens": 80_000,
            "context_window": 200_000,
            "compactions": 1,
        }
        store.record_run_usage(
            run1["id"],
            usage_payload,
            reinject_tokens=250_000,
            reinject_on_compact=True,
        )

        r1 = client.get("/usage", headers={**_auth_headers(), "If-None-Match": etag0})
        assert r1.status_code == 200
        etag1 = r1.headers.get("etag")
        assert etag1
        assert etag1 != etag0
        assert r1.headers.get("cache-control") == "no-cache"
        item = r1.json()["items"][canonical_addr]
        assert item["context_pct"] == 40.0
        assert item["tokens"] == 300_000
        assert item["new_tokens"] == 120_000
        assert item["compactions"] == 1

        usage_probe = app.state.ctx.usage_probe
        usage_probe._local_probe = lambda runs, **_: ({run1["id"]: dict(usage_payload)}, {})
        usage_probe.refresh(
            {"terminals": [{"address": "t1", "state": "live", "status": "idle"}]},
            [run1],
        )
        assert canonical_addr in usage_probe.usage_snapshot()
        r1_cached = client.get("/usage", headers=_auth_headers())
        assert r1_cached.status_code == 200
        etag_before_stop = r1_cached.headers["etag"]

        stopped = store.update_run(run1["id"], {"status": "stopped_by_lead"})
        assert stopped is not None
        _create_running_run(store, machine="dev-host-1", terminal=canonical_addr)

        r2 = client.get("/usage", headers={**_auth_headers(), "If-None-Match": etag_before_stop})
        assert r2.status_code == 200
        assert r2.headers.get("etag") != etag_before_stop
        assert canonical_addr not in r2.json()["items"]


def test_healthz_advertises_usage_feature(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "healthz_usage.db",
        hub_token=HUB_TOKEN,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    with _asgi_client(app) as client:
        resp = client.get("/healthz", headers=_auth_headers())
        assert resp.status_code == 200
        assert "usage" in resp.json()["features"]


def test_snapshot_gzip_cache_avoids_redundant_json_dumps(monkeypatch: pytest.MonkeyPatch) -> None:
    real_dumps = json.dumps
    calls = 0

    def _spy_dumps(*args: Any, **kwargs: Any) -> str:
        nonlocal calls
        calls += 1
        return real_dumps(*args, **kwargs)

    monkeypatch.setattr(hub_http.json, "dumps", _spy_dumps)

    payload = {"items": ["x" * 2048]}
    cache: dict[str, Any] = {}
    lock = threading.Lock()
    headers = {"ETag": 'W/"rev-1"'}
    cache_key = (1, 0, 0)

    r1 = json_response_maybe_gzip(
        _make_request("gzip"),
        payload,
        headers=headers,
        gz_cache=cache,
        gz_cache_lock=lock,
        cache_key=cache_key,
    )
    assert calls == 1
    assert r1.headers.get("content-encoding") == "gzip"

    r2 = json_response_maybe_gzip(
        _make_request("gzip"),
        payload,
        headers=headers,
        gz_cache=cache,
        gz_cache_lock=lock,
        cache_key=cache_key,
    )
    assert calls == 1
    assert r2.headers.get("content-encoding") == "gzip"
    assert r2.body == r1.body

    r3 = json_response_maybe_gzip(
        _make_request(""),
        payload,
        headers=headers,
        gz_cache=cache,
        gz_cache_lock=lock,
        cache_key=cache_key,
    )
    assert calls == 1
    assert r3.headers.get("content-encoding") is None
    assert r3.body == gzip.decompress(r1.body)
