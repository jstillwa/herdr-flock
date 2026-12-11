"""Characterization tests for BeadsHttpClient and BeadsError."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from herdr_team.beads import BeadsError, BeadsHttpClient


def _make_client(
    handler: Any,
    *,
    base_url: str = "http://beads.local/",
    token: str | None = None,
    actor: str = "herdr-team",
    project_id: str | None = None,
) -> BeadsHttpClient:
    transport = httpx.MockTransport(handler)
    return BeadsHttpClient(
        base_url=base_url,
        token=token,
        actor=actor,
        project_id=project_id,
        transport=transport,
    )


def test_client_headers_base_url_and_context_manager() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"repo": "demo", "actor": "bot"})

    with _make_client(
        handler,
        base_url="http://beads.local///",
        token="sec-tok",
        actor="custom-actor",
        project_id="proj-42",
    ) as client:
        assert client.base_url == "http://beads.local"
        assert client.actor == "custom-actor"
        ctx = client.get_context()

    assert ctx == {"repo": "demo", "actor": "bot"}
    assert len(seen) == 1
    req = seen[0]
    assert req.method == "GET"
    assert str(req.url) == "http://beads.local/v0/beads/context"
    assert req.headers["accept"] == "application/json"
    assert req.headers["authorization"] == "Bearer sec-tok"
    assert req.headers["bd-project-id"] == "proj-42"

    # Without optional token / project_id, those headers are omitted.
    seen_plain: list[httpx.Request] = []

    def plain_handler(request: httpx.Request) -> httpx.Response:
        seen_plain.append(request)
        return httpx.Response(204)

    client_plain = _make_client(plain_handler)
    try:
        res = client_plain._request("DELETE", "/v0/beads/memories/k")
    finally:
        client_plain.close()

    assert res is None
    assert "authorization" not in seen_plain[0].headers
    assert "bd-project-id" not in seen_plain[0].headers


def test_request_empty_body_returns_none() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"")

    with _make_client(handler) as client:
        assert client._request("GET", "/v0/beads/context") is None


@pytest.mark.parametrize(
    ("status_code", "kwargs", "exp_code", "exp_detail", "exp_payload"),
    [
        (
            409,
            {"json": {"code": "version_conflict", "detail": "expected v2, got v3"}},
            "version_conflict",
            "expected v2, got v3",
            {"code": "version_conflict", "detail": "expected v2, got v3"},
        ),
        (
            422,
            {"json": {"title": "Unprocessable Entity"}},
            "http_error",
            "Unprocessable Entity",
            {"title": "Unprocessable Entity"},
        ),
        (
            400,
            {"json": {"extra": 1}},
            "http_error",
            '{"extra":1}',
            {"extra": 1},
        ),
        (
            500,
            {"json": ["unexpected", "list"]},
            "http_error",
            '["unexpected","list"]',
            ["unexpected", "list"],
        ),
        (
            502,
            {"text": "bad gateway upstream"},
            "http_error",
            "bad gateway upstream",
            None,
        ),
    ],
)
def test_error_decoding_populates_beads_error_fields(
    status_code: int,
    kwargs: dict[str, Any],
    exp_code: str,
    exp_detail: str,
    exp_payload: Any,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, **kwargs)

    with _make_client(handler) as client, pytest.raises(BeadsError) as exc_info:
        client.get_context()

    err = exc_info.value
    assert err.status_code == status_code
    assert err.code == exp_code
    assert err.detail == exp_detail
    assert err.payload == exp_payload
    assert str(err) == f"Beads API error ({status_code}, {exp_code}): {exp_detail}"


def test_list_issues_rejects_non_positive_limit() -> None:
    called = False

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={"items": []})

    with _make_client(handler) as client:
        with pytest.raises(ValueError, match="limit must be > 0"):
            client.list_issues(limit=0)
        with pytest.raises(ValueError, match="limit must be > 0"):
            client.list_issues(limit=-5)

    assert not called


def test_list_issues_pagination_and_query_params() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        cursor = request.url.params.get("cursor")
        if cursor is None:
            return httpx.Response(
                200,
                json={
                    "items": [{"id": "b1"}, {"id": "b2"}],
                    "has_more": True,
                    "next_cursor": "cur-2",
                },
            )
        if cursor == "cur-2":
            return httpx.Response(
                200,
                json={
                    "items": [{"id": "b3"}],
                    "has_more": True,
                    "next_cursor": None,
                },
            )
        raise AssertionError(f"Unexpected cursor: {cursor}")

    with _make_client(handler) as client:
        items = client.list_issues(
            all_issues=True,
            limit=2,
            status=["open", "in_progress"],
            issue_type="bug",
            assignee="alice",
            label="area:tests",
            label_any=["p1", "p2"],
            exclude_label=["wontfix", "dup"],
            parent="epic-1",
            sort="priority",
            brief=True,
        )

    assert items == [{"id": "b1"}, {"id": "b2"}, {"id": "b3"}]
    assert len(requests) == 2

    q1 = requests[0].url.params.multi_items()
    assert ("limit", "2") in q1
    assert ("all", "true") in q1
    assert ("type", "bug") in q1
    assert ("assignee", "alice") in q1
    assert ("parent", "epic-1") in q1
    assert ("sort", "priority") in q1
    assert ("brief", "true") in q1
    assert ("status", "open") in q1
    assert ("status", "in_progress") in q1
    assert ("label", "area:tests") in q1
    assert ("label_any", "p1") in q1
    assert ("label_any", "p2") in q1
    assert ("exclude_label", "wontfix") in q1
    assert ("exclude_label", "dup") in q1
    assert all(k != "cursor" for k, _ in q1)

    q2 = requests[1].url.params.multi_items()
    assert ("cursor", "cur-2") in q2


def test_list_issues_all_false_and_brief_false_and_missing_items() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"has_more": False})

    with _make_client(handler) as client:
        items = client.list_issues(all_issues=False, status="closed", brief=False)

    assert items == []
    params = seen[0].url.params.multi_items()
    assert all(k != "all" for k, _ in params)
    assert ("status", "closed") in params
    assert ("brief", "false") in params


def test_list_issues_stops_on_repeated_cursor() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls > 2:
            raise RuntimeError("list_issues entered an infinite loop on repeated next_cursor")
        cursor = request.url.params.get("cursor")
        if cursor is None:
            return httpx.Response(
                200,
                json={"items": [{"id": "b1"}], "has_more": True, "next_cursor": "c1"},
            )
        return httpx.Response(
            200,
            json={"items": [{"id": "b2"}], "has_more": True, "next_cursor": "c1"},
        )

    with _make_client(handler) as client:
        items = client.list_issues(limit=1)

    assert calls == 2
    assert items == [{"id": "b1"}, {"id": "b2"}]


def test_list_ready_query_params_and_validation() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"items": [{"id": "r1"}]})

    with _make_client(handler) as client:
        with pytest.raises(ValueError, match="limit must be > 0"):
            client.list_ready(limit=0)

        items = client.list_ready(
            limit=50,
            assignee="bob",
            unassigned=False,
            issue_type="task",
            sort="created_at",
            brief=False,
        )

    assert items == [{"id": "r1"}]
    assert len(seen) == 1
    assert seen[0].url.path == "/v0/beads/ready"
    params = seen[0].url.params.multi_items()
    assert ("limit", "50") in params
    assert ("assignee", "bob") in params
    assert ("unassigned", "false") in params
    assert ("type", "task") in params
    assert ("sort", "created_at") in params
    assert ("brief", "false") in params


def test_list_ready_paginates_across_cursors() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        cursor = request.url.params.get("cursor")
        if cursor is None:
            return httpx.Response(
                200,
                json={"items": [{"id": "r1"}], "has_more": True, "next_cursor": "rc1"},
            )
        if cursor == "rc1":
            return httpx.Response(
                200,
                json={"items": [{"id": "r2"}], "has_more": False, "next_cursor": None},
            )
        raise AssertionError(f"Unexpected cursor: {cursor}")

    with _make_client(handler) as client:
        items = client.list_ready(limit=1)

    assert calls == 2
    assert items == [{"id": "r1"}, {"id": "r2"}]


def test_id_quoting_across_endpoints() -> None:
    raw_id = "proj/sub:1?a=1#frag space"
    encoded_id = "proj%2Fsub%3A1%3Fa%3D1%23frag%20space"
    seen_raw_paths: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path_only = request.url.raw_path.split(b"?", 1)[0].decode("ascii")
        seen_raw_paths.append((request.method, path_only))
        return httpx.Response(200, json={"id": raw_id})

    with _make_client(handler) as client:
        client.get_issue(raw_id)
        client.update_issue(raw_id, title="updated")
        client.claim_issue(raw_id)
        client.release_issue(raw_id)
        client.close_issue(raw_id)
        client.reopen_issue(raw_id)
        client.add_comment(raw_id, "hello")
        client.add_label(raw_id, "area:tests")
        client.remove_label(raw_id, "area:tests")

    assert seen_raw_paths == [
        ("GET", f"/v0/beads/issues/{encoded_id}"),
        ("PATCH", f"/v0/beads/issues/{encoded_id}"),
        ("POST", f"/v0/beads/issues/{encoded_id}:claim"),
        ("POST", f"/v0/beads/issues/{encoded_id}:release"),
        ("POST", f"/v0/beads/issues/{encoded_id}:close"),
        ("POST", f"/v0/beads/issues/{encoded_id}:reopen"),
        ("POST", f"/v0/beads/issues/{encoded_id}/comments"),
        ("PATCH", f"/v0/beads/issues/{encoded_id}"),
        ("PATCH", f"/v0/beads/issues/{encoded_id}"),
    ]


def test_get_and_create_issue_payloads() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"id": "bd-1"})

    with _make_client(handler, actor="default-actor") as client:
        client.get_issue("bd-1", include_comments=False, include_dependents=True, brief_deps=True)
        client.create_issue(
            title="New task",
            issue_type="bug",
            description="Details",
            priority=1,
            labels=["a", "b"],
            assignee="dev1",
            parent_id="epic-1",
            actor="override-actor",
            custom_field="val",
            ignored_none=None,
        )

    get_params = dict(requests[0].url.params.multi_items())
    assert get_params == {
        "include_comments": "false",
        "include_dependents": "true",
        "brief_deps": "true",
    }

    post_body = json.loads(requests[1].content.decode("utf-8"))
    assert post_body == {
        "actor": "override-actor",
        "title": "New task",
        "issue_type": "bug",
        "description": "Details",
        "priority": 1,
        "labels": ["a", "b"],
        "assignee": "dev1",
        "parent_id": "epic-1",
        "custom_field": "val",
    }


def test_update_issue_concurrency_guards_and_patch_merge() -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"id": "bd-2"})

    with _make_client(handler, actor="lead-agent") as client:
        client.update_issue(
            "bd-2",
            patch={"title": "old", "priority": 2},
            expected_version="v7",
            expected_status="in_progress",
            expected_assignee="worker-1",
            force_close_policy=True,
            force_assignee_transfer=True,
            title="new",
            notes="merged",
        )
        client.update_issue("bd-2", patch={"status": "open"})

    assert bodies[0] == {
        "actor": "lead-agent",
        "patch": {"title": "new", "priority": 2, "notes": "merged"},
        "expected_version": "v7",
        "expected_status": "in_progress",
        "expected_assignee": "worker-1",
        "force_close_policy": True,
        "force_assignee_transfer": True,
    }
    assert bodies[1] == {
        "actor": "lead-agent",
        "patch": {"status": "open"},
    }


def test_claim_release_close_reopen_comments_and_labels() -> None:
    calls: list[tuple[str, str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append((request.method, request.url.path, body))
        return httpx.Response(200, json={"ok": True})

    with _make_client(handler, actor="team-bot") as client:
        client.claim_issue("bd-9")
        client.claim_issue("bd-9", assignee="coder-1")

        client.release_issue("bd-9")
        client.release_issue("bd-9", actor="lead", expected_assignee="coder-1", force=True)

        client.close_issue("bd-9")
        client.close_issue(
            "bd-9",
            reason="done",
            actor="reviewer",
            session="s-123",
            force=True,
            expected_version="v4",
        )

        client.reopen_issue("bd-9")
        client.reopen_issue("bd-9", actor="lead", reason="regression", expected_version="v5")

        client.add_comment("bd-9", "Looks good")
        client.add_comment("bd-9", "Needs work", author="reviewer")

        client.add_label("bd-9", "review")
        client.remove_label("bd-9", "review", actor="lead")

    assert calls == [
        ("POST", "/v0/beads/issues/bd-9:claim", {"actor": "team-bot"}),
        ("POST", "/v0/beads/issues/bd-9:claim", {"actor": "coder-1"}),
        ("POST", "/v0/beads/issues/bd-9:release", {"actor": "team-bot"}),
        (
            "POST",
            "/v0/beads/issues/bd-9:release",
            {"actor": "lead", "expected_assignee": "coder-1", "force": True},
        ),
        ("POST", "/v0/beads/issues/bd-9:close", {"actor": "team-bot"}),
        (
            "POST",
            "/v0/beads/issues/bd-9:close",
            {
                "actor": "reviewer",
                "reason": "done",
                "session": "s-123",
                "force": True,
                "expected_version": "v4",
            },
        ),
        ("POST", "/v0/beads/issues/bd-9:reopen", {"actor": "team-bot"}),
        (
            "POST",
            "/v0/beads/issues/bd-9:reopen",
            {"actor": "lead", "reason": "regression", "expected_version": "v5"},
        ),
        ("POST", "/v0/beads/issues/bd-9/comments", {"author": "team-bot", "text": "Looks good"}),
        ("POST", "/v0/beads/issues/bd-9/comments", {"author": "reviewer", "text": "Needs work"}),
        (
            "PATCH",
            "/v0/beads/issues/bd-9",
            {"actor": "team-bot", "patch": {"add_labels": ["review"]}},
        ),
        (
            "PATCH",
            "/v0/beads/issues/bd-9",
            {"actor": "lead", "patch": {"remove_labels": ["review"]}},
        ),
    ]


def test_beads_client_wraps_transport_and_json_decode_errors() -> None:
    def connect_err_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with _make_client(connect_err_handler) as client, pytest.raises(BeadsError) as exc_conn:
        client.get_context()
    assert exc_conn.value.status_code == 0
    assert exc_conn.value.code == "transport_error"
    assert "connection refused" in exc_conn.value.detail
    assert isinstance(exc_conn.value.__cause__, httpx.ConnectError)

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    with _make_client(timeout_handler) as client, pytest.raises(BeadsError) as exc_to:
        client.list_issues()
    assert exc_to.value.status_code == 0
    assert exc_to.value.code == "transport_error"
    assert isinstance(exc_to.value.__cause__, httpx.ReadTimeout)

    def bad_json_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"<html>not json</html>")

    with _make_client(bad_json_handler) as client, pytest.raises(BeadsError) as exc_json:
        client.get_issue("bd-1")
    assert exc_json.value.status_code == 200
    assert exc_json.value.code == "decode_error"
    assert "Invalid JSON response" in exc_json.value.detail


def test_beads_client_pagination_cycle_and_page_cap() -> None:
    # Cycle in list_ready: None -> c1 -> c2 -> c1 stops cleanly after 3 requests.
    cycle_cursors: list[str | None] = []

    def cycle_handler(request: httpx.Request) -> httpx.Response:
        cursor = request.url.params.get("cursor")
        cycle_cursors.append(cursor)
        if cursor is None:
            return httpx.Response(200, json={"items": [{"id": "r1"}], "has_more": True, "next_cursor": "c1"})
        if cursor == "c1":
            return httpx.Response(200, json={"items": [{"id": "r2"}], "has_more": True, "next_cursor": "c2"})
        return httpx.Response(200, json={"items": [{"id": "r3"}], "has_more": True, "next_cursor": "c1"})

    with _make_client(cycle_handler) as client:
        ready = client.list_ready(limit=1)
    assert cycle_cursors == [None, "c1", "c2"]
    assert ready == [{"id": "r1"}, {"id": "r2"}, {"id": "r3"}]

    # Unbounded distinct cursors stop at _MAX_PAGES.
    calls = 0

    def endless_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={"items": [{"id": f"b-{calls}"}], "has_more": True, "next_cursor": f"cur-{calls}"},
        )

    with _make_client(endless_handler) as client:
        items = client.list_issues(limit=1)
    assert calls == BeadsHttpClient._MAX_PAGES
    assert len(items) == BeadsHttpClient._MAX_PAGES


def test_dependency_endpoints_add_remove_list_and_blocking() -> None:
    calls: list[tuple[str, str, list[tuple[str, str]], dict[str, Any] | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        calls.append((request.method, request.url.path, request.url.params.multi_items(), body))
        if request.url.path == "/v0/beads/dependencies:add":
            return httpx.Response(200, json={"added": 1})
        if request.url.path == "/v0/beads/dependencies:remove":
            return httpx.Response(200, json={"removed": True})
        if request.url.path == "/v0/beads/dependencies":
            return httpx.Response(
                200,
                json={"items": [{"issue_id": "bd-2", "depends_on_id": "bd-1", "type": "blocks"}], "missing": []},
            )
        if request.url.path == "/v0/beads/dependencies/blocking":
            return httpx.Response(
                200,
                json={"items": [{"id": "bd-2", "blocked_by": ["bd-1"], "blocks": []}]},
            )
        return httpx.Response(404, json={"code": "not_found", "detail": "no such route"})

    with _make_client(handler, actor="lead") as client:
        added = client.add_dependency("bd-2", "bd-1")
        added_alias = client.add_dependency("bd-3", "bd-1", dep_type="blocked-by", actor="planner")
        added_tracks = client.add_dependency("bd-4", "bd-1", dep_type="tracks")
        removed = client.remove_dependency("bd-2", "bd-1", actor="planner")
        listed = client.list_dependencies(["bd-2", "bd-3"], dep_type="blocks")
        blocking = client.get_blocking("bd-2")

    assert added == {"added": 1}
    assert added_alias == {"added": 1}
    assert added_tracks == {"added": 1}
    assert removed == {"removed": True}
    assert listed == [{"issue_id": "bd-2", "depends_on_id": "bd-1", "type": "blocks"}]
    assert blocking == [{"id": "bd-2", "blocked_by": ["bd-1"], "blocks": []}]
    assert calls == [
        (
            "POST",
            "/v0/beads/dependencies:add",
            [],
            {"actor": "lead", "edges": [{"issue_id": "bd-2", "depends_on_id": "bd-1", "type": "blocks"}]},
        ),
        (
            "POST",
            "/v0/beads/dependencies:add",
            [],
            {"actor": "planner", "edges": [{"issue_id": "bd-3", "depends_on_id": "bd-1", "type": "blocks"}]},
        ),
        (
            "POST",
            "/v0/beads/dependencies:add",
            [],
            {"actor": "lead", "edges": [{"issue_id": "bd-4", "depends_on_id": "bd-1", "type": "tracks"}]},
        ),
        (
            "POST",
            "/v0/beads/dependencies:remove",
            [],
            {"actor": "planner", "issue_id": "bd-2", "depends_on_id": "bd-1"},
        ),
        (
            "GET",
            "/v0/beads/dependencies",
            [("issue_id", "bd-2"), ("issue_id", "bd-3"), ("type", "blocks")],
            None,
        ),
        (
            "GET",
            "/v0/beads/dependencies/blocking",
            [("issue_id", "bd-2")],
            None,
        ),
    ]


def test_cli_beads_dep_add_rm_list_show_and_404_fallback(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from herdr_team import cli
    from herdr_team.config import TeamConfig

    monkeypatch.setenv("TEAM_AGENT_NAME", "lead")
    cfg = TeamConfig()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v0/beads/dependencies:add":
            return httpx.Response(200, json={"added": 1})
        if request.url.path == "/v0/beads/dependencies:remove":
            body = json.loads(request.content.decode("utf-8"))
            return httpx.Response(200, json={"removed": body["depends_on_id"] == "bd-1"})
        if request.url.path == "/v0/beads/issues/bd-2":
            return httpx.Response(
                200,
                json={
                    "id": "bd-2",
                    "title": "Child task",
                    "status": "open",
                    "issue_type": "task",
                    "priority": 2,
                    "labels": ["project:demo"],
                    "dependencies": [
                        {
                            "id": "bd-1",
                            "title": "Blocker task",
                            "status": "open",
                            "dependency_type": "blocks",
                        },
                        {
                            "id": "bd-epic",
                            "title": "Parent epic",
                            "status": "open",
                            "dependency_type": "parent-child",
                        },
                    ],
                    "dependents": [
                        {
                            "id": "bd-3",
                            "title": "Downstream task",
                            "status": "open",
                            "dependency_type": "blocks",
                        },
                    ],
                    "comments": [],
                },
            )
        return httpx.Response(404, json={"code": "not_found", "detail": "no such route"})

    client = _make_client(handler)
    assert cli.main(["beads", "dep", "add", "bd-2", "bd-1", "--json"], cfg=cfg, bd_client=client) == 0
    assert json.loads(capsys.readouterr().out) == {"added": 1}

    assert cli.main(["beads", "dep", "rm", "bd-2", "bd-1"], cfg=cfg, bd_client=client) == 0
    assert "Removed dependency: bd-2 -> bd-1" in capsys.readouterr().out

    assert cli.main(["beads", "dep", "remove", "bd-2", "bd-missing"], cfg=cfg, bd_client=client) == 0
    assert "No dependency found: bd-2 -> bd-missing" in capsys.readouterr().out

    assert cli.main(["beads", "dep", "list", "bd-2", "--type", "blocks", "--json"], cfg=cfg, bd_client=client) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["id"] == "bd-2"
    assert [d["id"] for d in listed["dependencies"]] == ["bd-1"]
    assert [d["id"] for d in listed["dependents"]] == ["bd-3"]

    assert cli.main(["beads", "dep", "list", "bd-2", "--direction", "up"], cfg=cfg, bd_client=client) == 0
    up_text = capsys.readouterr().out
    assert "Dependents (1):" in up_text
    assert "bd-3" in up_text
    assert "Dependencies (" not in up_text

    assert cli.main(["beads", "show", "bd-2"], cfg=cfg, bd_client=client) == 0
    show_text = capsys.readouterr().out
    assert "Dependencies (2):" in show_text
    assert "bd-1" in show_text
    assert "Dependents (1):" in show_text
    assert "bd-3" in show_text

    # 404 fallback hint on older bd serve without dependency routes
    def old_bd_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"code": "not_found", "detail": "no such route on this server"})

    old_client = _make_client(old_bd_handler)
    assert cli.main(["beads", "dep", "add", "bd-2", "bd-1", "--json"], cfg=cfg, bd_client=old_client) == 1
    err_payload = json.loads(capsys.readouterr().out)
    assert err_payload["error"] == "dependency_route_unavailable"
    assert err_payload["status_code"] == 404


def test_beads_client_set_project_set_change_clear_invalid_and_idempotent() -> None:
    issues: dict[str, dict[str, Any]] = {
        "bd-1": {
            "id": "bd-1",
            "title": "Sample bead",
            "status": "in_progress",
            "labels": ["area:ui", "stage:review"],
        },
        "bd-multi": {
            "id": "bd-multi",
            "title": "Multi project bead",
            "status": "open",
            "labels": ["project:alpha", "project:legacy", "stage:needs-human"],
        },
    }
    patch_calls: list[tuple[str, dict[str, Any]]] = []
    http_calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        http_calls.append((request.method, request.url.path))
        bid = request.url.path.rsplit("/", 1)[-1]
        if request.method == "GET" and bid in issues:
            return httpx.Response(200, json=issues[bid])
        if request.method == "PATCH" and bid in issues:
            body = json.loads(request.content.decode("utf-8"))
            patch = body.get("patch") or {}
            patch_calls.append((bid, patch))
            labels = list(issues[bid]["labels"])
            for rem in patch.get("remove_labels") or []:
                labels = [lbl for lbl in labels if lbl != rem]
            for add in patch.get("add_labels") or []:
                if add not in labels:
                    labels.append(add)
            issues[bid] = {**issues[bid], "labels": labels}
            return httpx.Response(200, json=issues[bid])
        return httpx.Response(404, json={"code": "not_found", "detail": "not found"})

    with _make_client(handler, actor="tester") as client:
        # 1. Set project on bead without any project:* label
        res_set = client.set_project("bd-1", "alpha")
        assert set(res_set["labels"]) == {"area:ui", "stage:review", "project:alpha"}
        assert patch_calls == [("bd-1", {"add_labels": ["project:alpha"]})]

        # 2. Idempotent set makes 0 PATCH requests
        patch_calls.clear()
        res_idem = client.set_project("bd-1", "alpha")
        assert set(res_idem["labels"]) == {"area:ui", "stage:review", "project:alpha"}
        assert patch_calls == []

        # 3. Change project removes all other project:* labels and keeps stage:* untouched
        res_change = client.set_project("bd-multi", "beta")
        assert set(res_change["labels"]) == {"stage:needs-human", "project:beta"}
        assert patch_calls == [
            (
                "bd-multi",
                {"add_labels": ["project:beta"], "remove_labels": ["project:alpha", "project:legacy"]},
            )
        ]

        # 4. Clear project removes project:* and leaves stage:* untouched
        patch_calls.clear()
        res_clear = client.set_project("bd-multi", "")
        assert res_clear["labels"] == ["stage:needs-human"]
        assert patch_calls == [("bd-multi", {"remove_labels": ["project:beta"]})]

        # 5. Idempotent clear makes 0 PATCH requests
        patch_calls.clear()
        res_clear_idem = client.set_project("bd-multi", "   ")
        assert res_clear_idem["labels"] == ["stage:needs-human"]
        assert patch_calls == []

        # 6. Invalid slugs fail fast before any HTTP request
        http_calls.clear()
        for bad in ("Bad_Slug", "with space", "foo:bar", "a" * 65):
            with pytest.raises(ValueError, match="Invalid project slug"):
                client.set_project("bd-1", bad)
        assert http_calls == []


def test_cli_beads_update_project_set_change_clear_invalid_and_idempotent(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from herdr_team import cli
    from herdr_team.config import TeamConfig

    monkeypatch.setenv("TEAM_AGENT_NAME", "lead")
    cfg = TeamConfig()
    issues: dict[str, dict[str, Any]] = {
        "bd-9": {
            "id": "bd-9",
            "title": "CLI bead",
            "status": "in_progress",
            "labels": ["stage:review", "area:cli"],
        }
    }
    patch_calls: list[dict[str, Any]] = []
    http_calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        http_calls.append((request.method, request.url.path))
        bid = request.url.path.rsplit("/", 1)[-1]
        if request.method == "GET" and bid in issues:
            return httpx.Response(200, json=issues[bid])
        if request.method == "PATCH" and bid in issues:
            body = json.loads(request.content.decode("utf-8"))
            patch = body.get("patch") or {}
            patch_calls.append(patch)
            labels = list(issues[bid]["labels"])
            for rem in patch.get("remove_labels") or []:
                labels = [lbl for lbl in labels if lbl != rem]
            for add in patch.get("add_labels") or []:
                if add not in labels:
                    labels.append(add)
            if "title" in patch:
                issues[bid]["title"] = patch["title"]
            issues[bid] = {**issues[bid], "labels": labels}
            return httpx.Response(200, json=issues[bid])
        return httpx.Response(404, json={"code": "not_found", "detail": "not found"})

    client = _make_client(handler)

    # Set project
    assert cli.main(["beads", "update", "bd-9", "--project", "alpha", "--json"], cfg=cfg, bd_client=client) == 0
    out_set = json.loads(capsys.readouterr().out)
    assert set(out_set["labels"]) == {"stage:review", "area:cli", "project:alpha"}
    assert patch_calls == [{"add_labels": ["project:alpha"]}]

    # Idempotent set
    patch_calls.clear()
    assert cli.main(["beads", "update", "bd-9", "--project", "alpha", "--json"], cfg=cfg, bd_client=client) == 0
    out_idem = json.loads(capsys.readouterr().out)
    assert set(out_idem["labels"]) == {"stage:review", "area:cli", "project:alpha"}
    assert patch_calls == []

    # Change project + update title together
    assert (
        cli.main(
            ["beads", "update", "bd-9", "--project", "beta", "--title", "CLI bead v2", "--json"],
            cfg=cfg,
            bd_client=client,
        )
        == 0
    )
    out_chg = json.loads(capsys.readouterr().out)
    assert out_chg["title"] == "CLI bead v2"
    assert set(out_chg["labels"]) == {"stage:review", "area:cli", "project:beta"}
    assert patch_calls == [
        {
            "title": "CLI bead v2",
            "add_labels": ["project:beta"],
            "remove_labels": ["project:alpha"],
        }
    ]

    # Clear project with --project ""
    patch_calls.clear()
    assert cli.main(["beads", "update", "bd-9", "--project", "", "--json"], cfg=cfg, bd_client=client) == 0
    out_clr = json.loads(capsys.readouterr().out)
    assert set(out_clr["labels"]) == {"stage:review", "area:cli"}
    assert patch_calls == [{"remove_labels": ["project:beta"]}]

    # Invalid slug exits 1 before any HTTP call
    http_calls.clear()
    assert cli.main(["beads", "update", "bd-9", "--project", "Bad_Slug", "--json"], cfg=cfg, bd_client=client) == 1
    err_out = json.loads(capsys.readouterr().out)
    assert "Invalid project slug" in err_out["error"]
    assert http_calls == []


def test_query_issues_calls_issues_query_endpoint() -> None:
    seen: list[tuple[str, list[tuple[str, str]]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, sorted(request.url.params.multi_items())))
        return httpx.Response(
            200,
            json={"items": [{"id": "bd-q1", "updated_at": "2026-12-04T03:10:00Z"}], "has_more": False},
        )

    with _make_client(handler) as client:
        items = client.query_issues("updated>=2026-12-04T03:00:00Z", all_issues=True, limit=50)

    assert items == [{"id": "bd-q1", "updated_at": "2026-12-04T03:10:00Z"}]
    assert seen == [
        (
            "/v0/beads/issues:query",
            [("all", "true"), ("limit", "50"), ("q", "updated>=2026-12-04T03:00:00Z")],
        )
    ]
