"""Tests for Hub snapshot brief/gzip/weak-ETag/atomic publication and client keep-alive/retry."""

from __future__ import annotations

import gzip
import http.server
import json
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from herdr_team._hub_client_base import (
    DEFAULT_HTTPX_KEEPALIVE_EXPIRY_SEC,
    DEFAULT_HTTPX_LIMITS,
    HubTransport,
)
from herdr_team.beads import BeadsError, BeadsHttpClient
from herdr_team.hub.app import create_app
from herdr_team.hub.http import _accepts_gzip, _etag_matches, format_weak_etag
from herdr_team.hub_client import HubError
from tests._hub_fixtures import HUB_TOKEN, _asgi_client, _auth_headers


class _RecordingBd:
    def __init__(self, issues: list[dict[str, Any]], *, reject_brief: bool = False) -> None:
        self.issues = [dict(i) for i in issues]
        self.reject_brief = reject_brief
        self.issue_calls: list[dict[str, Any]] = []
        self.ready_calls: list[dict[str, Any]] = []

    def list_issues(self, **kwargs: Any) -> list[dict[str, Any]]:
        self.issue_calls.append(dict(kwargs))
        if self.reject_brief and kwargs.get("brief") is True:
            raise BeadsError(400, "brief unsupported", code="bad_request")
        return [dict(i) for i in self.issues]

    def list_ready(self, **kwargs: Any) -> list[dict[str, Any]]:
        self.ready_calls.append(dict(kwargs))
        if self.reject_brief and kwargs.get("brief") is True:
            raise BeadsError(422, "brief unsupported", code="unprocessable")
        return [dict(i) for i in self.issues if i.get("status") == "open"]


def test_accepts_gzip_and_weak_etag_matching_matrix() -> None:
    assert _accepts_gzip(None) is False
    assert _accepts_gzip("") is False
    assert _accepts_gzip("gzip") is True
    assert _accepts_gzip("x-gzip") is True
    assert _accepts_gzip("br, GZip; q=0.8") is True
    assert _accepts_gzip("gzip;q=0") is False
    assert _accepts_gzip("gzip;q=0.000") is False
    assert _accepts_gzip("gzip;q=0, *;q=1") is False
    assert _accepts_gzip("gzip;q=invalid") is False
    assert _accepts_gzip("deflate, *;q=0.5") is True
    assert _accepts_gzip("gzipx;q=1") is False

    weak = format_weak_etag(42)
    assert weak == 'W/"rev-42"'
    assert _etag_matches(weak, weak) is True
    assert _etag_matches('"rev-42"', weak) is True
    assert _etag_matches('w/"rev-42"', '"rev-42"') is True
    assert _etag_matches('"rev-1", W/"rev-42"', weak) is True
    assert _etag_matches("*", weak) is True
    assert _etag_matches("rev-42", weak) is False
    assert _etag_matches('W/"rev-41"', weak) is False


def test_snapshot_gzip_negotiation_caching_304_and_sse_uncompressed(tmp_path: Path) -> None:
    big_issues = [
        {"id": f"bd-{i}", "title": f"Task number {i} with padding text", "status": "open", "assignee": "", "labels": []}
        for i in range(60)
    ]
    bd = _RecordingBd(big_issues)
    app = create_app(
        db_path=tmp_path / "gzip.db",
        hub_token=HUB_TOKEN,
        bd_client=bd,
        start_scheduler=False,
    )

    with _asgi_client(app) as client:
        # 1. Hub polls bd serve with all_issues=True, limit=1000, brief=True
        r_plain = client.get("/snapshot", headers={**_auth_headers(), "Accept-Encoding": "identity"})
        assert r_plain.status_code == 200
        assert r_plain.headers.get("content-encoding") is None
        assert "Accept-Encoding" in str(r_plain.headers.get("vary") or "")
        etag = r_plain.headers["etag"]
        assert etag.startswith('W/"rev-')
        assert bd.issue_calls[0] == {"all_issues": True, "limit": 1000, "brief": True}
        assert bd.ready_calls[0] == {"limit": 1000, "brief": True}

        # 2. Negotiated gzip compresses payload, caches deterministic mtime=0 bytes, decodes identically
        r_gz1 = client.get("/snapshot", headers={**_auth_headers(), "Accept-Encoding": "gzip"})
        assert r_gz1.status_code == 200
        assert r_gz1.headers.get("content-encoding") == "gzip"
        assert "Accept-Encoding" in str(r_gz1.headers.get("vary") or "")
        assert r_gz1.json() == r_plain.json()
        raw_gz1 = app.state.ctx._snapshot_gz_cache["gz"]
        assert len(raw_gz1) < len(r_plain.content) // 3
        assert json.loads(gzip.decompress(raw_gz1)) == r_plain.json()

        r_gz2 = client.get("/snapshot", headers={**_auth_headers(), "Accept-Encoding": "GZip; q=1"})
        assert r_gz2.status_code == 200
        assert app.state.ctx._snapshot_gz_cache["gz"] is raw_gz1

        # 3. gzip;q=0 overrides wildcard
        r_no_gz = client.get("/snapshot", headers={**_auth_headers(), "Accept-Encoding": "gzip;q=0, *;q=1"})
        assert r_no_gz.status_code == 200
        assert r_no_gz.headers.get("content-encoding") is None

        # 4. Conditional 304 (weak and strong) preserves Vary and has no Content-Encoding or body
        for validator in (etag, etag.removeprefix("W/")):
            r_304 = client.get(
                "/snapshot",
                headers={**_auth_headers(), "If-None-Match": validator, "Accept-Encoding": "gzip"},
            )
            assert r_304.status_code == 304
            assert r_304.content == b""
            assert r_304.headers.get("content-encoding") is None
            assert "Accept-Encoding" in str(r_304.headers.get("vary") or "")

        # 5. GET /events SSE stays strictly uncompressed even when Accept-Encoding: gzip is sent
        t0 = time.monotonic()
        r_sse = client.get(
            "/events?max_events=1&max_duration_sec=2",
            headers={**_auth_headers(), "Accept-Encoding": "gzip"},
        )
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        assert r_sse.status_code == 200
        assert r_sse.headers.get("content-encoding") is None
        assert "text/event-stream" in str(r_sse.headers.get("content-type") or "")
        assert "data:" in r_sse.text
        assert elapsed_ms < 1000.0


def test_hub_bd_400_422_legacy_fallback_and_atomic_fetch_gen_gate(tmp_path: Path) -> None:
    bd = _RecordingBd(
        [{"id": "bd-1", "title": "Old", "status": "open", "assignee": "", "labels": []}], reject_brief=True
    )
    app = create_app(
        db_path=tmp_path / "legacy_bd.db",
        hub_token=HUB_TOKEN,
        bd_client=bd,
        start_scheduler=False,
    )
    ctx = app.state.ctx
    beads, ready, ok, gen1 = ctx.fetch_bd_snapshot_raw(force=True)
    assert ok is True
    assert len(beads) == 1 and ready == {"bd-1"}
    assert len(bd.issue_calls) == 2 and bd.issue_calls[1] == {"all_issues": True, "limit": 100}
    assert len(bd.ready_calls) == 2 and bd.ready_calls[1] == {"limit": 100}

    # Fetch gen2 completes and commits before stale gen1 -> gen1 cannot overwrite gen2!
    ctx.bd_client.issues[0]["assignee"] = "alice"
    beads2, ready2, ok2, gen2 = ctx.fetch_bd_snapshot_raw(force=True)
    assert ok2 is True and gen2 > gen1
    with ctx.activity_lock:
        ctx.sync_bd_snapshot_and_revision(beads2, ready2, fetch_gen=gen2)
        assert ctx._last_bd_snapshot[0][0]["assignee"] == "alice"
        assert ctx.sync_bd_snapshot_and_revision(beads, ready, fetch_gen=gen1) is False
        assert ctx._last_bd_snapshot[0][0]["assignee"] == "alice"


def test_httpx_keepalive_limits_and_real_tcp_connection_reuse() -> None:
    assert DEFAULT_HTTPX_KEEPALIVE_EXPIRY_SEC == 55.0
    assert DEFAULT_HTTPX_LIMITS.keepalive_expiry == 55.0
    assert DEFAULT_HTTPX_KEEPALIVE_EXPIRY_SEC < 65.0

    accepted_connections = 0
    conn_lock = threading.Lock()

    class _CountingServer(http.server.ThreadingHTTPServer):
        allow_reuse_address = True

        def get_request(self):
            nonlocal accepted_connections
            sock, addr = super().get_request()
            with conn_lock:
                accepted_connections += 1
            return sock, addr

    class _Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            body = b'{"ok":true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            return None

    server = _CountingServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        transport = HubTransport(f"http://127.0.0.1:{port}", token="tok")
        try:
            for _ in range(4):
                assert transport.request("GET", "/healthz") == {"ok": True}
            assert accepted_connections == 1
        finally:
            transport.close()
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(
    ("exc_factory", "should_retry_get"),
    [
        (lambda: httpx.RemoteProtocolError("Server disconnected without sending a response"), True),
        (lambda: httpx.ReadError("Connection reset by peer"), True),
        (lambda: httpx.WriteError("Broken pipe"), True),
        (lambda: httpx.ReadTimeout("timed out"), False),
        (lambda: httpx.ConnectError("connection refused"), False),
    ],
)
def test_hub_and_beads_transport_stale_socket_retry_policy(
    exc_factory: Any,
    should_retry_get: bool,
) -> None:
    # 1. GET behavior on HubTransport
    hub_calls = 0

    def _hub_handler(request: httpx.Request) -> httpx.Response:
        nonlocal hub_calls
        hub_calls += 1
        if hub_calls == 1:
            raise exc_factory()
        return httpx.Response(200, json={"ok": True})

    hub_t = HubTransport("http://hub.local", token="t", transport=httpx.MockTransport(_hub_handler))
    try:
        if should_retry_get:
            assert hub_t.request("GET", "/messages") == {"ok": True}
            assert hub_calls == 2
        else:
            with pytest.raises(HubError) as exc_info:
                hub_t.request("GET", "/messages")
            assert exc_info.value.status_code == 0
            assert hub_calls == 1
    finally:
        hub_t.close()

    # 2. POST NEVER retries even on stale-socket errors
    post_calls = 0

    def _post_handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_calls
        post_calls += 1
        raise exc_factory()

    hub_post = HubTransport("http://hub.local", token="t", transport=httpx.MockTransport(_post_handler))
    try:
        with pytest.raises(HubError):
            hub_post.request("POST", "/messages", json_body={"body": "hi"})
        assert post_calls == 1
    finally:
        hub_post.close()

    # 3. Retry failure still normalizes cleanly to HubError / BeadsError
    bd_calls = 0

    def _bd_always_fail(request: httpx.Request) -> httpx.Response:
        nonlocal bd_calls
        bd_calls += 1
        raise exc_factory()

    bd_c = BeadsHttpClient("http://bd.local", token="t", transport=httpx.MockTransport(_bd_always_fail))
    try:
        with pytest.raises(BeadsError) as bd_exc:
            bd_c.get_context()
        assert bd_exc.value.status_code == 0
        assert bd_calls == (2 if should_retry_get else 1)
    finally:
        bd_c.close()
