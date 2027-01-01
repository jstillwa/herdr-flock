"""Tests for team-hub SQLite migrations, transaction atomicity, and /snapshot ETag/304 behavior."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from herdr_team.hub import _roster_watch
from herdr_team.hub._roster_watch import RosterWatcher
from herdr_team.hub_server import (
    HubStore,
    create_app,
)
from herdr_team.teams import TeamMember, TeamPreset, parse_team_yaml, save_team
from tests._asgi import SyncASGITransport
from tests._hub_fixtures import (
    HUB_TOKEN,
    _asgi_client,
    _auth_headers,
)


def test_snapshot_etag_tracks_external_roster_edits(tmp_path: Path) -> None:
    agents_dir = tmp_path / "agents"
    teams_dir = tmp_path / "teams"
    agents_dir.mkdir()
    teams_dir.mkdir()
    app = create_app(
        tmp_path / "roster.db",
        HUB_TOKEN,
        start_scheduler=False,
        agents_dir=agents_dir,
        teams_dir=teams_dir,
    )
    with _asgi_client(app) as client:
        original = client.get("/snapshot", headers=_auth_headers())
        agent_path = agents_dir / "coder.md"
        agent_path.write_text(
            "---\nslug: coder\nname: Coder\nharness: claude\nmodel: sonnet\nrole: Builder\n---\n", encoding="utf-8"
        )
        added = client.get("/snapshot", headers={**_auth_headers(), "If-None-Match": original.headers["etag"]})
        assert added.status_code == 200
        assert [agent["slug"] for agent in added.json()["agents"]] == ["coder"]

        save_team(
            TeamPreset(
                slug="builders",
                name="Builders",
                launch_mode="lead",
                lead="coder",
                members=[TeamMember(agent="coder", role="Builder", count=1, auto_spawn=True)],
            ),
            teams_dir,
        )
        agent_path.unlink()
        changed = client.get("/snapshot", headers={**_auth_headers(), "If-None-Match": added.headers["etag"]})
        assert changed.status_code == 200
        assert changed.json()["agents"] == []
        assert [team["slug"] for team in changed.json()["teams"]] == ["builders"]
        # Change the team alone to ensure it independently invalidates the ETag.
        (teams_dir / "builders.yaml").unlink()
        removed = client.get("/snapshot", headers={**_auth_headers(), "If-None-Match": changed.headers["etag"]})
        assert removed.status_code == 200
        assert removed.json()["teams"] == []
        assert removed.json()["revision"] > changed.json()["revision"] > added.json()["revision"]
        cached = client.get("/snapshot", headers={**_auth_headers(), "If-None-Match": removed.headers["etag"]})
        assert cached.status_code == 304


def test_snapshot_reuses_parsed_roster_and_isolates_bad_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    agent = tmp_path / "worker.md"
    team = tmp_path / "team.yml"
    broken = tmp_path / "partial.yaml"
    agent.write_text("---\nslug: worker\nname: Worker\nharness: claude\nmodel: sonnet\nrole: Build\n---\n")
    team.write_text("slug: first\nname: First\nmembers: [{agent: worker}]\n")
    app = create_app(tmp_path / "poll.db", HUB_TOKEN, start_scheduler=False, agents_dir=tmp_path, teams_dir=tmp_path)
    with _asgi_client(app) as client:
        first = client.get("/snapshot", headers=_auth_headers())
        assert [row["slug"] for row in first.json()["teams"]] == ["first"]
        assert [row["slug"] for row in first.json()["agents"]] == ["worker"]
        reads = []
        read_text = Path.read_text

        def read(path: Path, **kwargs: Any) -> str:
            reads.append(path)
            return read_text(path, **kwargs)

        monkeypatch.setattr(Path, "read_text", read)
        headers = {**_auth_headers(), "If-None-Match": first.headers["etag"]}
        broken.write_text("members: [")
        assert client.get("/snapshot", headers=headers).status_code == 304
        assert client.get("/snapshot", headers=headers).status_code == 304
        assert reads == [broken]

        broken.write_text("slug: second\nname: Second\nmembers: [{agent: worker}]\n")
        fixed = client.get("/snapshot", headers=headers)
        assert fixed.status_code == 200
        assert [row["slug"] for row in fixed.json()["teams"]] == ["first", "second"]
        assert reads == [broken, broken]


def test_roster_edits_advance_persisted_snapshot_checkpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from herdr_team.hub import db as hub_db

    monkeypatch.setattr(hub_db.time, "time", lambda: 1234)
    db = tmp_path / "checkpoint.db"
    team = tmp_path / "edit.yml"

    def app():
        return create_app(db, HUB_TOKEN, start_scheduler=False, teams_dir=tmp_path)

    first_app = app()
    with _asgi_client(first_app) as client:
        store = first_app.state.store
        client.get("/snapshot", headers=_auth_headers())
        for _ in range(499):
            store.bump_revision()
        team.write_text("slug: first\nname: First\nmembers: [{agent: coder}]\n")
        changed = client.get("/snapshot", headers=_auth_headers())
        revision = changed.json()["revision"]
        assert int(store.get_setting("snapshot_boot_revision")) == revision
        etag = changed.headers["etag"]

    team.unlink()
    with _asgi_client(app()) as client:
        restarted = client.get("/snapshot", headers={**_auth_headers(), "If-None-Match": etag})
        assert restarted.status_code == 200
        assert restarted.json()["revision"] > revision
        assert restarted.json()["teams"] == []


def test_snapshot_etag_304_monotonic_mutations_and_hub_client(tmp_path: Path) -> None:
    agents_dir = tmp_path / "agents"
    teams_dir = tmp_path / "teams"
    agents_dir.mkdir()
    teams_dir.mkdir()

    app = create_app(
        db_path=tmp_path / "snapshot.db",
        hub_token=HUB_TOKEN,
        hub_machine="dev-host-1",
        agents_dir=agents_dir,
        teams_dir=teams_dir,
        start_scheduler=False,
    )
    expected_keys = {
        "revision",
        "api_version",
        "features",
        "identity_version",
        "hub_machine",
        "hub_display_name",
        "hub_version",
        "hub_git_sha",
        "capabilities",
        "runs",
        "leases",
        "assignments",
        "attention_items",
        "messages",
        "questions",
        "automations",
        "automation_runs",
        "context_rules",
        "webhooks",
        "webhook_events",
        "chains",
        "chain_runs",
        "copilot_proposals",
        "notes",
        "teams",
        "runbooks",
        "runbook_runs",
        "agents",
        "agent_state",
        "handoffs",
        "merge_queue",
        "run_events",
        "settings",
        "activity",
        "terminal_usage",
        "updates",
    }

    with _asgi_client(app) as client:
        # Auth protection
        assert client.get("/snapshot").status_code == 401

        # Initial 200 with ETag and all 16 keys
        r0 = client.get("/snapshot", headers=_auth_headers())
        assert r0.status_code == 200
        etag0 = r0.headers.get("etag")
        assert etag0 is not None
        assert etag0.startswith('W/"rev-') and etag0.endswith('"')
        assert r0.headers.get("cache-control") == "no-cache"
        assert "Accept-Encoding" in str(r0.headers.get("vary") or "")
        body0 = r0.json()
        assert set(body0.keys()) == expected_keys
        assert body0["api_version"] == 1
        assert isinstance(body0["features"], list)
        for feat in (
            "snapshot",
            "context_rules",
            "webhooks",
            "chains",
            "shepherd_copilot",
            "activity",
            "agents_convert",
            "assignments",
            "leases",
            "merge_queue",
            "run_events",
        ):
            assert feat in body0["features"]
        assert body0["hub_machine"] == "dev-host-1"
        assert body0["assignments"] == []
        assert body0["leases"] == []
        assert etag0 == f'W/"rev-{body0["revision"]}"'
        assert isinstance(body0["settings"], dict)
        assert isinstance(body0["activity"], dict)

        # Conditional 304 for exact weak, strong, comma-list, and wildcard If-None-Match
        strong_etag0 = f'"rev-{body0["revision"]}"'
        for header_val in (etag0, strong_etag0, f'"rev-999", {etag0}', "*"):
            r_304 = client.get(
                "/snapshot",
                headers={**_auth_headers(), "If-None-Match": header_val},
            )
            assert r_304.status_code == 304
            assert r_304.content == b""
            assert r_304.headers.get("etag") == etag0
            assert "Accept-Encoding" in str(r_304.headers.get("vary") or "")

        prev_rev = body0["revision"]
        prev_etag = etag0

        def _assert_bumped() -> dict[str, Any]:
            nonlocal prev_rev, prev_etag
            resp = client.get(
                "/snapshot",
                headers={**_auth_headers(), "If-None-Match": prev_etag},
            )
            assert resp.status_code == 200
            new_etag = resp.headers.get("etag")
            data = resp.json()
            assert data["revision"] > prev_rev
            assert new_etag == f'W/"rev-{data["revision"]}"'
            prev_rev = data["revision"]
            prev_etag = new_etag
            return data

        # 1. Notes (POST + DELETE)
        r_note = client.post("/notes", json={"body": "snap note", "agent": "coder"}, headers=_auth_headers())
        assert r_note.status_code == 201
        d = _assert_bumped()
        assert [n["id"] for n in d["notes"]] == [r_note.json()["id"]]
        assert client.delete(f"/notes/{r_note.json()['id']}", headers=_auth_headers()).status_code == 200
        d = _assert_bumped()
        assert d["notes"] == []

        # 2. Settings (PATCH)
        assert (
            client.patch(
                "/settings",
                json={"max_concurrent_runs": 12},
                headers=_auth_headers(),
            ).status_code
            == 200
        )
        d = _assert_bumped()
        assert d["settings"]["max_concurrent_runs"] == 12

        # 3. Agents (PUT, POST import-roomodes, DELETE)
        assert (
            client.put(
                "/agents/coder",
                json={
                    "name": "Coder",
                    "harness": "claude",
                    "model": "sonnet",
                    "role": "Implementer",
                    "system_prompt": "Write clean code.",
                },
                headers=_auth_headers(),
            ).status_code
            == 200
        )
        d = _assert_bumped()
        assert [a["slug"] for a in d["agents"]] == ["coder"]

        assert (
            client.post(
                "/agents/import-roomodes",
                json={
                    "yaml": ("customModes:\n  - slug: auditor\n    name: Auditor\n    roleDefinition: Audit changes\n")
                },
                headers=_auth_headers(),
            ).status_code
            == 200
        )
        d = _assert_bumped()
        assert {a["slug"] for a in d["agents"]} == {"coder", "auditor"}

        assert client.delete("/agents/auditor", headers=_auth_headers()).status_code == 200
        d = _assert_bumped()
        assert [a["slug"] for a in d["agents"]] == ["coder"]

        # 4. Teams (POST with canonical yaml + DELETE)
        r_team = client.post(
            "/teams",
            json={
                "slug": "core-team",
                "name": "Core Team",
                "launch_mode": "lead",
                "lead": "coder",
                "members": [{"agent": "coder", "role": "Builder", "count": 1, "auto_spawn": True}],
            },
            headers=_auth_headers(),
        )
        assert r_team.status_code == 200
        team_body = r_team.json()
        assert isinstance(team_body.get("yaml"), str) and team_body["yaml"].strip()
        parsed_preset = parse_team_yaml(team_body["yaml"])
        assert parsed_preset.slug == "core-team"
        assert parsed_preset.name == "Core Team"
        d = _assert_bumped()
        assert [t["slug"] for t in d["teams"]] == ["core-team"]

        assert client.delete("/teams/core-team", headers=_auth_headers()).status_code == 200
        d = _assert_bumped()
        assert d["teams"] == []

        # 5. Runs (intent, patch, hop)
        r_run = client.post(
            "/runs/intent",
            json={"bead_id": "bd-snap-1", "agent": "coder", "machine": "dev-host-1"},
            headers=_auth_headers(),
        )
        assert r_run.status_code == 201
        run_id = r_run.json()["id"]
        d = _assert_bumped()
        assert [r["id"] for r in d["runs"]] == [run_id]

        assert (
            client.patch(
                f"/runs/{run_id}",
                json={"status": "running"},
                headers=_auth_headers(),
            ).status_code
            == 200
        )
        d = _assert_bumped()
        assert d["runs"][0]["status"] == "running"

        assert (
            client.post(
                f"/runs/{run_id}/hop",
                json={"action": "increment"},
                headers=_auth_headers(),
            ).status_code
            == 200
        )
        d = _assert_bumped()
        assert d["runs"][0]["hops"] == 1

        # 6. Messages (POST, PATCH, DELETE)
        r_msg = client.post(
            "/messages",
            json={"from_addr": "human", "to_addr": "dev-host-1/t1", "body": "hello"},
            headers=_auth_headers(),
        )
        assert r_msg.status_code == 201
        msg_id = r_msg.json()["id"]
        d = _assert_bumped()
        assert [m["id"] for m in d["messages"]] == [msg_id]

        assert (
            client.patch(
                f"/messages/{msg_id}",
                json={"last_error": "note"},
                headers=_auth_headers(),
            ).status_code
            == 200
        )
        _assert_bumped()

        assert client.delete(f"/messages/{msg_id}", headers=_auth_headers()).status_code == 200
        d = _assert_bumped()
        assert d["messages"] == []

        # 7. Questions, Automations, Context Rules, Webhooks, Agent State
        r_q = client.post(
            "/questions",
            json={"bead_id": "bd-snap-1", "run_id": run_id, "question": "Proceed?"},
            headers=_auth_headers(),
        )
        assert r_q.status_code == 201
        _assert_bumped()
        assert (
            client.post(
                f"/questions/{r_q.json()['id']}/answer",
                json={"answer": "yes"},
                headers=_auth_headers(),
            ).status_code
            == 200
        )
        _assert_bumped()

        r_auto = client.post(
            "/automations",
            json={"name": "nightly", "agent": "coder", "prompt": "check"},
            headers=_auth_headers(),
        )
        assert r_auto.status_code == 201
        aid = r_auto.json()["id"]
        _assert_bumped()
        assert client.delete(f"/automations/{aid}", headers=_auth_headers()).status_code == 200
        _assert_bumped()

        r_rule = client.post(
            "/context-rules",
            json={"name": "rule-1", "body": "Always test."},
            headers=_auth_headers(),
        )
        assert r_rule.status_code == 201
        rid = r_rule.json()["id"]
        _assert_bumped()
        assert client.delete(f"/context-rules/{rid}", headers=_auth_headers()).status_code == 200
        _assert_bumped()

        r_wh = client.post(
            "/webhooks",
            json={"slug": "ci-hook", "name": "CI", "agent": "coder"},
            headers=_auth_headers(),
        )
        assert r_wh.status_code == 201
        wid = r_wh.json()["webhook"]["id"]
        _assert_bumped()
        assert client.post(f"/webhooks/{wid}/rotate-secret", headers=_auth_headers()).status_code == 200
        _assert_bumped()
        assert client.delete(f"/webhooks/{wid}", headers=_auth_headers()).status_code == 200
        _assert_bumped()

        assert (
            client.put(
                "/agent-state/coder",
                json={"project": "global", "memory_md": "Remember this."},
                headers=_auth_headers(),
            ).status_code
            == 200
        )
        d = _assert_bumped()
        assert len(d["agent_state"]) == 1

        # GET /snapshot parity for 200, 304, and 401
        r_snap = client.get("/snapshot", headers=_auth_headers())
        assert r_snap.status_code == 200
        assert r_snap.headers["etag"] == prev_etag
        assert r_snap.json()["revision"] == prev_rev

        r_304 = client.get("/snapshot", headers={**_auth_headers(), "If-None-Match": prev_etag})
        assert r_304.status_code == 304
        assert r_304.headers["etag"] == prev_etag

        r_401 = client.get("/snapshot", headers={"Authorization": "Bearer bad-token"})
        assert r_401.status_code == 401


def test_snapshot_activity_revision_ignores_checked_at_ticks(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "snap_activity.db",
        hub_token=HUB_TOKEN,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    try:
        with httpx.Client(base_url="http://testserver", transport=transport) as raw:
            d0_resp = raw.get("/snapshot", headers=_auth_headers())
            assert d0_resp.status_code == 200
            etag0 = d0_resp.headers["etag"]
            assert d0_resp.json()["activity"] == {}

            act0_resp = raw.get("/activity", headers=_auth_headers())
            assert act0_resp.status_code == 200
            act0 = act0_resp.json()
            act_etag0 = act0_resp.headers["etag"]
            assert act0["items"] == {}
            assert isinstance(act0["version"], int)

            # First activity probe with a live terminal -> /activity version & ETag bump,
            # while /snapshot ETag & revision stay unchanged!
            snap1 = {"terminals": [{"address": "t1", "state": "live", "agent": "pi", "cwd": str(tmp_path)}]}
            changed1 = app.state.refresh_activity_cache(snap1)
            assert changed1 is True

            r1 = raw.get("/snapshot", headers={**_auth_headers(), "If-None-Match": etag0})
            assert r1.status_code == 304
            assert r1.headers["etag"] == etag0

            act1_resp = raw.get(
                "/activity",
                headers={**_auth_headers(), "If-None-Match": act_etag0},
            )
            assert act1_resp.status_code == 200
            act1 = act1_resp.json()
            act_etag1 = act1_resp.headers["etag"]
            assert act_etag1 != act_etag0
            assert act1["version"] > act0["version"]
            assert "t1" in act1["items"]
            checked_at_1 = act1["items"]["t1"]["checked_at"]

            # Second probe with identical terminal state (only checked_at advances) -> /activity returns 304!
            changed2 = app.state.refresh_activity_cache(snap1)
            assert changed2 is False
            act2_resp = raw.get(
                "/activity",
                headers={**_auth_headers(), "If-None-Match": act_etag1},
            )
            assert act2_resp.status_code == 304
            assert act2_resp.headers["etag"] == act_etag1
            assert app.state.activity_cache["t1"]["checked_at"] >= checked_at_1
            r2 = raw.get("/snapshot", headers={**_auth_headers(), "If-None-Match": etag0})
            assert r2.status_code == 304
            assert r2.headers["etag"] == etag0

            # Third probe where a terminal appears -> /activity version & ETag bump, /snapshot ETag still unchanged
            snap2 = {
                "terminals": [
                    {"address": "t1", "state": "live", "agent": "pi", "cwd": str(tmp_path)},
                    {"address": "t2", "state": "live", "agent": "claude", "cwd": str(tmp_path)},
                ]
            }
            changed3 = app.state.refresh_activity_cache(snap2)
            assert changed3 is True
            act3_resp = raw.get(
                "/activity",
                headers={**_auth_headers(), "If-None-Match": act_etag1},
            )
            assert act3_resp.status_code == 200
            act3 = act3_resp.json()
            act_etag3 = act3_resp.headers["etag"]
            assert act_etag3 != act_etag1
            assert act3["version"] > act1["version"]
            assert "t2" in act3["items"]
            r3 = raw.get("/snapshot", headers={**_auth_headers(), "If-None-Match": etag0})
            assert r3.status_code == 304
            assert r3.headers["etag"] == etag0
    finally:
        app.state.store.close()


def test_snapshot_revision_monotonic_across_restarts_and_high_write_volume(tmp_path: Path) -> None:
    db_path = tmp_path / "restart_snap.db"
    app1 = create_app(
        db_path=db_path,
        hub_token=HUB_TOKEN,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    with _asgi_client(app1) as c1:
        r1 = c1.get("/snapshot", headers=_auth_headers())
        assert r1.status_code == 200
        rev1 = r1.json()["revision"]
        etag1 = r1.headers["etag"]
        assert etag1 == f'W/"rev-{rev1}"'

        # Simulate >1000 writes within the same restart window to exercise 500-write high-water persistence
        store1: HubStore = app1.state.store
        for _ in range(1250):
            store1.bump_revision()

        r1_after = c1.get("/snapshot", headers=_auth_headers())
        assert r1_after.status_code == 200
        rev_after_writes = r1_after.json()["revision"]
        etag_after_writes = r1_after.headers["etag"]
        assert rev_after_writes == rev1 + 1250

        snap_state = store1.snapshot_state()
        assert snap_state["revision"] == rev_after_writes
        assert "max_concurrent_runs" in snap_state
        assert "idle_watchdog_sec" in snap_state
        assert "shepherd" in snap_state
        assert "active_runs" in snap_state
        assert "active_temp_runs" in snap_state

    # Reopen on the same db_path immediately (same millisecond possible) -> strictly higher revision & 200 on stale ETag
    app2 = create_app(
        db_path=db_path,
        hub_token=HUB_TOKEN,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    with _asgi_client(app2) as c2:
        r2 = c2.get(
            "/snapshot",
            headers={**_auth_headers(), "If-None-Match": etag_after_writes},
        )
        assert r2.status_code == 200
        rev2 = r2.json()["revision"]
        etag2 = r2.headers["etag"]
        assert rev2 > rev_after_writes
        assert etag2 == f'W/"rev-{rev2}"'
        assert etag2 != etag_after_writes


def test_delete_team_removes_db_and_file_mirror_and_advances_etag(tmp_path: Path) -> None:
    teams_dir = tmp_path / "teams"
    teams_dir.mkdir()
    app = create_app(
        db_path=tmp_path / "delete_team.db",
        hub_token=HUB_TOKEN,
        hub_machine="dev-host-1",
        teams_dir=teams_dir,
        start_scheduler=False,
    )
    with _asgi_client(app) as client:
        r_create = client.post(
            "/teams",
            json={
                "slug": "alpha-squad",
                "name": "Alpha Squad",
                "launch_mode": "lead",
                "lead": "coder",
                "members": [{"agent": "coder", "role": "Builder", "count": 1, "auto_spawn": True}],
            },
            headers=_auth_headers(),
        )
        assert r_create.status_code == 200
        yaml_path = teams_dir / "alpha-squad.yaml"
        assert yaml_path.is_file()

        snap_before = client.get("/snapshot", headers=_auth_headers())
        assert snap_before.status_code == 200
        etag_before = snap_before.headers["etag"]
        assert [t["slug"] for t in snap_before.json()["teams"]] == ["alpha-squad"]

        r_del = client.delete("/teams/alpha-squad", headers=_auth_headers())
        assert r_del.status_code == 200
        assert r_del.json() == {"deleted": True, "slug": "alpha-squad"}
        assert not yaml_path.exists()
        assert app.state.store.get_team("alpha-squad") is None

        snap_after = client.get(
            "/snapshot",
            headers={**_auth_headers(), "If-None-Match": etag_before},
        )
        assert snap_after.status_code == 200
        assert snap_after.headers["etag"] != etag_before
        assert snap_after.json()["teams"] == []

        # Also verify file-only team deletion advances ETag and clears file
        save_team(
            TeamPreset(
                slug="file-only-team",
                name="File Only",
                launch_mode="lead",
                lead="coder",
                members=[TeamMember(agent="coder", role="Builder", count=1, auto_spawn=True)],
            ),
            teams_dir,
        )
        file_only_path = teams_dir / "file-only-team.yaml"
        assert file_only_path.is_file()
        snap_file = client.get("/snapshot", headers=_auth_headers())
        assert [t["slug"] for t in snap_file.json()["teams"]] == ["file-only-team"]
        etag_file = snap_file.headers["etag"]

        r_del_file = client.delete("/teams/file-only-team", headers=_auth_headers())
        assert r_del_file.status_code == 200
        assert not file_only_path.exists()

        snap_file_after = client.get(
            "/snapshot",
            headers={**_auth_headers(), "If-None-Match": etag_file},
        )
        assert snap_file_after.status_code == 200
        assert snap_file_after.headers["etag"] != etag_file
        assert snap_file_after.json()["teams"] == []


def test_snapshot_bounds_questions_and_summarizes_agent_state(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "bounded.db",
        hub_token=HUB_TOKEN,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    store = app.state.store
    with _asgi_client(app) as client:
        # Insert 130 answered questions and 3 pending questions with distinct timestamps
        for idx in range(130):
            q = store.create_question(bead_id=f"bd-{idx}", question=f"Old Q {idx}?")
            store.answer_question(q["id"], answer=f"Ans {idx}")
            ts = f"2026-01-01T{idx // 60:02d}:{idx % 60:02d}:00+00:00"
            with store._tx() as conn:
                conn.execute("UPDATE questions SET created_at = ? WHERE id = ?", (ts, q["id"]))

        pending_ids: set[str] = set()
        for idx in range(3):
            pq = store.create_question(bead_id=f"bd-pend-{idx}", question=f"Pending {idx}?")
            pending_ids.add(pq["id"])
            ts = f"2025-12-31T00:0{idx}:00+00:00"
            with store._tx() as conn:
                conn.execute("UPDATE questions SET created_at = ? WHERE id = ?", (ts, pq["id"]))

        # Insert global agent_state rows (>240 chars to test summary truncation) plus a legacy non-global row
        big_memory = "# Memory: coder\n\n" + ("B" * 3000)
        store.upsert_agent_state(
            "coder",
            scope="global",
            memory_md=big_memory,
        )
        store.upsert_agent_state(
            "reviewer",
            scope="global",
            memory_md="   \n\t ",
        )
        with store._tx() as conn:
            conn.execute(
                "INSERT INTO agent_state (scope, agent, handoff_md, memory_md, updated_at) VALUES (?, ?, ?, ?, ?)",
                ("alpha", "legacy-agent", "legacy handoff", "legacy proj memory", "2026-01-01T00:00:00Z"),
            )

        resp = client.get("/snapshot", headers=_auth_headers())
        assert resp.status_code == 200
        snap = resp.json()

        # Questions in /snapshot: all 3 pending + 100 most recent non-pending = 103
        snap_qs = snap["questions"]
        assert len(snap_qs) == 103
        snap_q_ids = {q["id"] for q in snap_qs}
        assert pending_ids.issubset(snap_q_ids)
        answered_in_snap = [q for q in snap_qs if q["status"] == "answered"]
        assert len(answered_in_snap) == 100
        # Ensure the oldest answered questions (bd-0 .. bd-29) were trimmed, newest kept
        answered_beads = {q["bead_id"] for q in answered_in_snap}
        assert "bd-129" in answered_beads
        assert "bd-30" in answered_beads
        assert "bd-0" not in answered_beads
        assert "bd-29" not in answered_beads

        # agent_state in /snapshot is summarized global-only; full text remains on /agent-state routes
        states_by_key = {(s["scope"], s["agent"]): s for s in snap["agent_state"]}
        assert ("alpha", "legacy-agent") not in states_by_key
        coder_snap = states_by_key[("global", "coder")]
        assert coder_snap["summarized"] is True
        assert "handoff_md" not in coder_snap
        assert "handoff_preview" not in coder_snap
        assert "has_handoff" not in coder_snap
        assert "memory_md" not in coder_snap
        assert coder_snap["has_memory"] is True
        assert coder_snap["memory_chars"] == len(big_memory)
        assert len(coder_snap["memory_preview"]) <= 243
        assert coder_snap["memory_preview"].endswith("...")

        rev_snap = states_by_key[("global", "reviewer")]
        assert rev_snap["summarized"] is True
        assert rev_snap["has_memory"] is False
        assert rev_snap["memory_preview"] == ""

        # Existing /agent-state routes still serve full text without handoff_md
        full_single = client.get("/agent-state/coder?project=global", headers=_auth_headers())
        assert full_single.status_code == 200
        assert "handoff_md" not in full_single.json()
        assert full_single.json()["memory_md"] == big_memory

        full_list = client.get("/agent-state", headers=_auth_headers())
        assert full_list.status_code == 200
        assert all(s["scope"] == "global" and "handoff_md" not in s for s in full_list.json()["items"])
        full_coder = next(s for s in full_list.json()["items"] if s["agent"] == "coder")
        assert full_coder["memory_md"] == big_memory


class _PipeBackedInotifyLibc:
    """Minimal fake libc driving RosterWatcher's real inotify path when the host denies inotify_init1."""

    def __init__(self) -> None:
        self.read_fd: int | None = None
        self.write_fd: int | None = None
        self.watches: dict[int, bytes] = {}
        self._next_wd = 0

    def inotify_init1(self, flags: int) -> int:
        del flags
        self.read_fd, self.write_fd = os.pipe()
        os.set_blocking(self.read_fd, False)
        return self.read_fd

    def inotify_add_watch(self, fd: int, path: bytes, mask: int) -> int:
        del fd, mask
        self._next_wd += 1
        self.watches[self._next_wd] = path
        return self._next_wd

    def inotify_rm_watch(self, fd: int, wd: int) -> int:
        del fd
        self.watches.pop(wd, None)
        return 0


def _host_roster_watcher_backend(watch_dir: Path) -> str:
    probe = RosterWatcher((watch_dir,))
    try:
        return probe._backend
    finally:
        probe.close()


def test_snapshot_304_path_does_no_file_stats(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agents_dir = tmp_path / "agents"
    teams_dir = tmp_path / "teams"
    agents_dir.mkdir()
    teams_dir.mkdir()
    for idx in range(5):
        (agents_dir / f"agent-{idx}.md").write_text(
            f"---\nslug: agent-{idx}\nname: Agent {idx}\nharness: claude\nmodel: sonnet\nrole: Worker\n---\n",
            encoding="utf-8",
        )
        (teams_dir / f"team-{idx}.yaml").write_text(
            f"slug: team-{idx}\nname: Team {idx}\nmembers: [{{agent: agent-{idx}}}]\n",
            encoding="utf-8",
        )

    # When the host denies inotify_init1 (for example EMFILE once fs.inotify.max_user_instances is
    # saturated), RosterWatcher degrades to stat-polling. Drive its real inotify path through a
    # pipe-backed fake libc so this O(1) 304 contract is still exercised instead of skipped.
    fake_libc: _PipeBackedInotifyLibc | None = None
    if _host_roster_watcher_backend(agents_dir) == "fallback":
        fake_libc = _PipeBackedInotifyLibc()
        monkeypatch.setattr(_roster_watch, "_load_inotify_libc", lambda: fake_libc)
        monkeypatch.setattr(_roster_watch, "sys", SimpleNamespace(platform="linux"))

    app = create_app(
        db_path=tmp_path / "stat_304.db",
        hub_token=HUB_TOKEN,
        hub_machine="dev-host-1",
        agents_dir=agents_dir,
        teams_dir=teams_dir,
        start_scheduler=False,
    )
    watcher = app.state.ctx._roster_watcher
    assert watcher is not None
    assert watcher._backend != "fallback"
    if fake_libc is not None:
        assert watcher._backend == "inotify"
    try:
        _assert_snapshot_304_does_no_file_stats(app, monkeypatch)
        if fake_libc is not None:
            assert set(fake_libc.watches.values()) >= {os.fsencode(agents_dir), os.fsencode(teams_dir)}
    finally:
        watcher.close()
        if fake_libc is not None and fake_libc.write_fd is not None:
            os.close(fake_libc.write_fd)


def _assert_snapshot_304_does_no_file_stats(app: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    with _asgi_client(app) as client:
        r0 = client.get("/snapshot", headers=_auth_headers())
        assert r0.status_code == 200
        etag0 = r0.headers["etag"]
        assert len(r0.json()["agents"]) == 5
        assert len(r0.json()["teams"]) == 5

        stat_calls: list[Path] = []
        orig_stat = Path.stat

        def counting_stat(self: Path, *args: Any, **kwargs: Any) -> Any:
            stat_calls.append(self)
            return orig_stat(self, *args, **kwargs)

        monkeypatch.setattr(Path, "stat", counting_stat)
        for _ in range(3):
            r_304 = client.get(
                "/snapshot",
                headers={**_auth_headers(), "If-None-Match": etag0},
            )
            assert r_304.status_code == 304
        assert stat_calls == []


def test_snapshot_includes_all_queued_delivering_messages_and_held_webhooks(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "snap_unions.db",
        hub_token=HUB_TOKEN,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    store = app.state.store
    with _asgi_client(app) as client:
        old_queued = store.post_message(
            from_addr="human",
            to_addr="dev-box/t1",
            body="old queued",
            status="queued",
        )
        old_delivering = store.post_message(
            from_addr="human",
            to_addr="dev-box/t2",
            body="old delivering",
            status="queued",
        )
        assert store.claim_message(old_delivering["id"], owner="hub")[0] == 200
        with store._tx() as conn:
            conn.execute(
                "UPDATE messages SET created_at = '2025-01-01T00:00:00+00:00' WHERE id IN (?, ?)",
                (old_queued["id"], old_delivering["id"]),
            )
        for i in range(220):
            m = store.post_message(
                from_addr="human",
                to_addr="dev-box/t3",
                body=f"delivered {i}",
                status="delivered",
            )
            with store._tx() as conn:
                conn.execute(
                    "UPDATE messages SET created_at = ? WHERE id = ?",
                    (f"2026-06-01T{i // 60:02d}:{i % 60:02d}:00+00:00", m["id"]),
                )

        wh, _ = store.create_webhook(slug="ci-hook", name="CI Hook", agent="coder")
        wh_id = wh["id"]
        _, old_held, _ = store.admit_webhook_event(
            webhook_id=wh_id,
            webhook_slug="ci-hook",
            webhook_name="CI Hook",
            replay_key="rk-old-held",
            status="held",
            event_type="push",
        )
        assert old_held is not None
        with store._tx() as conn:
            conn.execute(
                "UPDATE webhook_events SET received_at = '2025-01-01T00:00:00+00:00' WHERE id = ?",
                (old_held["id"],),
            )
        for i in range(120):
            _, ev, _ = store.admit_webhook_event(
                webhook_id=wh_id,
                webhook_slug="ci-hook",
                webhook_name="CI Hook",
                replay_key=f"rk-disp-{i}",
                status="dispatched",
                event_type="push",
            )
            assert ev is not None
            with store._tx() as conn:
                conn.execute(
                    "UPDATE webhook_events SET received_at = ? WHERE id = ?",
                    (f"2026-06-01T{i // 60:02d}:{i % 60:02d}:00+00:00", ev["id"]),
                )

        resp = client.get("/snapshot", headers=_auth_headers())
        assert resp.status_code == 200
        snap = resp.json()
        msg_ids = {m["id"] for m in snap["messages"]}
        assert old_queued["id"] in msg_ids
        assert old_delivering["id"] in msg_ids
        assert len(snap["messages"]) == 202

        wh_event_ids = {e["id"] for e in snap["webhook_events"]}
        assert old_held["id"] in wh_event_ids
        assert len(snap["webhook_events"]) == 101
