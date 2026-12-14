"""Integration tests for team-hub update routes, /healthz git_sha, and /snapshot updates payload."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from herdr_team import __version__
from herdr_team.hub.context import DEFAULT_HUB_FEATURES
from herdr_team.hub_server import create_app
from tests._hub_fixtures import HUB_TOKEN, _asgi_client, _auth_headers


def _make_update_payload(*, tag: str = "v0.2.0", main_sha: str = "aaaa11122223333") -> dict[str, Any]:
    return {
        "repo": "jstillwa/herdr-flock",
        "checked_at": "2026-12-14T12:00:00+00:00",
        "releases_etag": '"rel-etag-1"',
        "main_etag": '"main-etag-1"',
        "releases": [
            {
                "tag_name": tag,
                "name": tag,
                "body": f"Release notes for {tag}",
                "published_at": "2026-12-14T00:00:00Z",
                "html_url": f"https://github.com/jstillwa/herdr-flock/releases/tag/{tag}",
            }
        ],
        "main": {
            "sha": main_sha,
            "short_sha": main_sha[:7],
            "message": "feat: latest main commit",
            "date": "2026-12-14T10:00:00Z",
            "html_url": f"https://github.com/jstillwa/herdr-flock/commit/{main_sha}",
            "commits": [
                {
                    "sha": main_sha,
                    "short_sha": main_sha[:7],
                    "message": "feat: latest main commit",
                    "author": "Dev",
                    "date": "2026-12-14T10:00:00Z",
                },
            ],
        },
        "unreleased_changelog": "- Unreleased item",
        "last_error": "",
    }


def test_default_hub_features_includes_updates() -> None:
    assert "updates" in DEFAULT_HUB_FEATURES


def test_healthz_and_snapshot_include_hub_version_git_sha_and_updates(tmp_path: Path) -> None:
    initial = _make_update_payload(tag="v0.3.0", main_sha="bbbb22233334444")

    def fake_fetcher(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return dict(initial)

    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        start_scheduler=False,
        hub_git_sha="abc1234",
        updates_fetcher=fake_fetcher,
        updates_repo="jstillwa/herdr-flock",
        updates_interval_hours=6,
    )
    with _asgi_client(app) as client:
        health = client.get("/healthz", headers=_auth_headers())
        assert health.status_code == 200
        hdata = health.json()
        assert hdata["git_sha"] == "abc1234"
        assert "updates" in hdata["features"]

        snap = client.get("/snapshot", headers=_auth_headers())
        assert snap.status_code == 200
        sdata = snap.json()
        assert "updates" in sdata["features"]
        assert sdata["hub_version"] == (app.version or __version__)
        assert sdata["hub_git_sha"] == "abc1234"
        assert isinstance(sdata["updates"], dict)
        assert set(sdata["updates"].keys()) >= {
            "repo",
            "checked_at",
            "releases",
            "main",
            "unreleased_changelog",
            "last_error",
        }


def test_updates_routes_require_bearer_auth(tmp_path: Path) -> None:
    def fake_fetcher(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return _make_update_payload()

    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        start_scheduler=False,
        hub_git_sha="abc1234",
        updates_fetcher=fake_fetcher,
        updates_repo="jstillwa/herdr-flock",
        updates_interval_hours=6,
    )
    with _asgi_client(app) as client:
        assert client.get("/updates").status_code == 401
        assert client.post("/updates/check").status_code == 401


def test_get_updates_and_post_updates_check_revision_semantics(tmp_path: Path) -> None:
    state: dict[str, Any] = {
        "payload": _make_update_payload(tag="v0.2.0", main_sha="aaaa11122223333"),
        "calls": [],
    }

    def fake_fetcher(*args: Any, **kwargs: Any) -> dict[str, Any]:
        state["calls"].append({"args": args, "kwargs": dict(kwargs)})
        return dict(state["payload"])

    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        start_scheduler=False,
        hub_git_sha="abc1234",
        updates_fetcher=fake_fetcher,
        updates_repo="jstillwa/herdr-flock",
        updates_interval_hours=6,
    )
    with _asgi_client(app) as client:
        # GET /updates returns canonical envelope
        get_resp = client.get("/updates", headers=_auth_headers())
        assert get_resp.status_code == 200
        gdata = get_resp.json()
        assert set(gdata.keys()) >= {"hub_version", "hub_git_sha", "updates"}
        assert gdata["hub_version"] == (app.version or __version__)
        assert gdata["hub_git_sha"] == "abc1234"
        assert isinstance(gdata["updates"], dict)
        assert set(gdata["updates"].keys()) >= {
            "repo",
            "checked_at",
            "releases_etag",
            "main_etag",
            "releases",
            "main",
            "unreleased_changelog",
            "last_error",
        }

        # POST /updates/check with empty body succeeds and populates cache
        r1 = client.post("/updates/check", headers=_auth_headers())
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["hub_git_sha"] == "abc1234"
        assert d1["updates"]["releases"][0]["tag_name"] == "v0.2.0"
        assert d1["updates"]["unreleased_changelog"] == "- Unreleased item"
        rev_after_first = app.state.store.revision

        # Idempotent POST /updates/check with {"force": true} (same tag & sha) MUST NOT bump revision
        state["calls"].clear()
        r2 = client.post("/updates/check", headers=_auth_headers(), json={"force": True})
        assert r2.status_code == 200
        assert len(state["calls"]) == 1
        assert state["calls"][0]["kwargs"].get("force") is True
        assert app.state.store.revision == rev_after_first

        # New release tag -> MUST bump store.revision
        state["payload"] = _make_update_payload(tag="v0.3.0", main_sha="aaaa11122223333")
        r3 = client.post("/updates/check", headers=_auth_headers(), json={"force": True})
        assert r3.status_code == 200
        assert r3.json()["updates"]["releases"][0]["tag_name"] == "v0.3.0"
        rev_after_tag = app.state.store.revision
        assert rev_after_tag == rev_after_first + 1

        # New main.sha (same release tag) -> MUST bump store.revision
        state["payload"] = _make_update_payload(tag="v0.3.0", main_sha="cccc33344445555")
        r4 = client.post("/updates/check", headers=_auth_headers(), json={"force": True})
        assert r4.status_code == 200
        assert r4.json()["updates"]["main"]["sha"] == "cccc33344445555"
        assert r4.json()["updates"]["main"]["short_sha"] == "cccc333"
        assert app.state.store.revision == rev_after_tag + 1

        # /snapshot reflects the latest refreshed updates and revision
        snap = client.get("/snapshot", headers=_auth_headers())
        assert snap.status_code == 200
        sdata = snap.json()
        assert sdata["revision"] == rev_after_tag + 1
        assert sdata["updates"]["releases"][0]["tag_name"] == "v0.3.0"
        assert sdata["updates"]["main"]["sha"] == "cccc33344445555"
        assert sdata["updates"]["unreleased_changelog"] == "- Unreleased item"
