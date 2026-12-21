"""Tests for team-hub FastAPI server core routes, auth, CRUD, settings, and HubClient parity."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from herdr_team.hub_client import HubClient, HubError
from herdr_team.hub_server import (
    create_app,
    run_due_automations,
)
from herdr_team.teams import TeamMember, TeamPreset, parse_team_yaml, save_team
from tests._asgi import SyncASGITransport
from tests._hc_fixtures import realistic_snapshot
from tests._hub_fixtures import (
    HUB_TOKEN,
    RecordingBeadsClient,
    _asgi_client,
    _auth_headers,
)


def test_auth_and_cors_preflight(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        start_scheduler=False,
    )
    with _asgi_client(app) as client:
        # Missing token
        r_missing = client.get("/healthz")
        assert r_missing.status_code == 401
        assert r_missing.headers.get("www-authenticate") == "Bearer"

        # Wrong scheme / wrong token
        assert client.get("/runs", headers={"Authorization": "Basic abc"}).status_code == 401
        assert client.get("/runs", headers=_auth_headers("wrong-token")).status_code == 401

        # Valid token
        r_ok = client.get("/healthz", headers=_auth_headers())
        assert r_ok.status_code == 200
        hz = r_ok.json()
        assert hz["status"] == "ok"
        assert hz["api_version"] == 1
        assert isinstance(hz["features"], list)
        for feat in ("snapshot", "context_rules", "webhooks", "activity", "agents_convert", "assignments"):
            assert feat in hz["features"]

        from importlib.metadata import version as pkg_version

        assert app.version == pkg_version("herdr-team")
        assert app.version != "0.1.0"
        assert hz["version"] == app.version

        # CORS OPTIONS preflight succeeds without Authorization header
        r_cors = client.options(
            "/runs/intent",
            headers={
                "Origin": "http://localhost:1420",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type",
            },
        )
        assert r_cors.status_code == 200
        assert r_cors.headers.get("access-control-allow-origin") == "*"


@pytest.mark.parametrize(
    ("method", "path", "raw_body"),
    [
        ("POST", "/runs/intent", b"{not-json"),
        ("POST", "/runs/intent", b"[]"),
        ("POST", "/runs/intent", b'"just-a-string"'),
        ("POST", "/runs/intent", b'{"bead_id":"b1","agent":"coder","max_hops":"abc"}'),
        ("POST", "/runs/intent", b'{"bead_id":"b1","agent":"coder","max_hops":-1}'),
        ("POST", "/runs/intent", b'{"bead_id":"b1","agent":"coder","max_hops":true}'),
        ("POST", "/messages", b"{bad"),
        ("POST", "/messages", b"[1,2,3]"),
        ("POST", "/questions", b'{"bead_id":"b1","question":"q?","recommended":"nope"}'),
        ("POST", "/questions", b'{"bead_id":"b1","question":"q?","options":"not-list"}'),
        ("POST", "/automations", b'{"name":"a","agent":"coder","prompt":"p","interval_sec":"ten"}'),
        ("POST", "/automations", b'{"name":"a","agent":"coder","prompt":"p","interval_sec":0}'),
        ("POST", "/notes", b"12345"),
        ("POST", "/teams", b'{"slug":"BadSlug","name":"X","members":[{"agent":"coder"}]}'),
        ("POST", "/reconcile", b"{malformed"),
        ("POST", "/reconcile", b"[]"),
    ],
)
def test_malformed_json_non_dict_and_bad_ints_return_400(
    tmp_path: Path,
    method: str,
    path: str,
    raw_body: bytes,
) -> None:
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        start_scheduler=False,
    )
    with _asgi_client(app) as client:
        resp = client.request(
            method,
            path,
            content=raw_body,
            headers={**_auth_headers(), "Content-Type": "application/json"},
        )
        assert resp.status_code == 400


def test_patch_run_and_answer_bad_integers_return_400(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        start_scheduler=False,
    )
    with _asgi_client(app) as client:
        r_run = client.post(
            "/runs/intent",
            json={"bead_id": "bd-1", "agent": "coder", "machine": "dev-host-1"},
            headers=_auth_headers(),
        )
        assert r_run.status_code == 201
        run_id = r_run.json()["id"]

        r_bad_patch = client.patch(
            f"/runs/{run_id}",
            json={"hops": "not-an-int"},
            headers=_auth_headers(),
        )
        assert r_bad_patch.status_code == 400

        r_bad_exit = client.patch(
            f"/runs/{run_id}",
            json={"exit_code": True},
            headers=_auth_headers(),
        )
        assert r_bad_exit.status_code == 400

        r_q = client.post(
            "/questions",
            json={"bead_id": "bd-1", "run_id": run_id, "question": "Proceed?"},
            headers=_auth_headers(),
        )
        assert r_q.status_code == 201
        qid = r_q.json()["id"]

        r_bad_ans = client.post(
            f"/questions/{qid}/answer",
            json={"answer": "yes", "chosen": ["bad"]},
            headers=_auth_headers(),
        )
        assert r_bad_ans.status_code == 400


def test_run_intent_concurrency_duplicate_and_slot_release(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        max_concurrent_runs=2,
        start_scheduler=False,
    )
    with _asgi_client(app) as client:
        # First bead gets 201
        r1 = client.post(
            "/runs/intent",
            json={"bead_id": "bd-1", "agent": "coder", "machine": "dev-host-1"},
            headers=_auth_headers(),
        )
        assert r1.status_code == 201
        run1_id = r1.json()["id"]
        assert r1.json()["status"] == "starting"

        # Duplicate active run on same bead returns 409 duplicate_active_run
        r_dup = client.post(
            "/runs/intent",
            json={"bead_id": "bd-1", "agent": "coder", "machine": "dev-host-1"},
            headers=_auth_headers(),
        )
        assert r_dup.status_code == 409
        assert r_dup.json()["detail"] == "duplicate_active_run"
        assert r_dup.json()["active_run"]["id"] == run1_id

        # Second distinct bead takes slot 2
        r2 = client.post(
            "/runs/intent",
            json={"bead_id": "bd-2", "agent": "planner", "machine": "dev-host-1"},
            headers=_auth_headers(),
        )
        assert r2.status_code == 201
        run2_id = r2.json()["id"]

        # Move run1 to running; slot still occupied
        assert client.patch(f"/runs/{run1_id}", json={"status": "running"}, headers=_auth_headers()).status_code == 200

        # Third distinct bead hits max_concurrent_runs=2
        r3 = client.post(
            "/runs/intent",
            json={"bead_id": "bd-3", "agent": "reviewer", "machine": "dev-host-1"},
            headers=_auth_headers(),
        )
        assert r3.status_code == 409
        assert r3.json()["detail"] == "max_concurrent_runs"
        assert r3.json()["limit"] == 2

        # Abort run1 -> frees slot AND allows retrying bd-1
        r_abort = client.patch(
            f"/runs/{run1_id}",
            json={"status": "aborted", "outcome": "aborted"},
            headers=_auth_headers(),
        )
        assert r_abort.status_code == 200
        assert r_abort.json()["ended_at"] is not None

        r_retry = client.post(
            "/runs/intent",
            json={"bead_id": "bd-1", "agent": "coder", "machine": "dev-host-1"},
            headers=_auth_headers(),
        )
        assert r_retry.status_code == 201
        retry_id = r_retry.json()["id"]
        assert retry_id != run1_id

        # Complete run2 -> frees slot for bd-3
        r_comp = client.patch(
            f"/runs/{run2_id}",
            json={"status": "completed", "outcome": "done"},
            headers=_auth_headers(),
        )
        assert r_comp.status_code == 200
        assert (
            client.post(
                "/runs/intent",
                json={"bead_id": "bd-3", "agent": "reviewer", "machine": "dev-host-1"},
                headers=_auth_headers(),
            ).status_code
            == 201
        )


def test_hop_increment_limit_and_atomic_reset_on_question_answer(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        start_scheduler=False,
    )
    with _asgi_client(app) as client:
        r_run = client.post(
            "/runs/intent",
            json={"bead_id": "bd-hop", "agent": "coder", "max_hops": 2},
            headers=_auth_headers(),
        )
        assert r_run.status_code == 201
        run_id = r_run.json()["id"]

        h1 = client.post(f"/runs/{run_id}/hop", json={"action": "increment"}, headers=_auth_headers())
        assert h1.status_code == 200
        assert h1.json()["hops"] == 1

        h2 = client.post(f"/runs/{run_id}/hop", json={"action": "increment"}, headers=_auth_headers())
        assert h2.status_code == 200
        assert h2.json()["hops"] == 2

        h3 = client.post(f"/runs/{run_id}/hop", json={"action": "increment"}, headers=_auth_headers())
        assert h3.status_code == 409
        assert h3.json()["detail"] == "max_hops_exceeded"
        assert h3.json()["hops"] == 2
        assert h3.json()["max_hops"] == 2

        # Ask question linked to run_id, then answer -> atomically resets run hops to 0
        q_resp = client.post(
            "/questions",
            json={
                "bead_id": "bd-hop",
                "run_id": run_id,
                "agent": "coder",
                "question": "Which approach?",
                "options": ["Option A", "Option B"],
                "recommended": 0,
            },
            headers=_auth_headers(),
        )
        assert q_resp.status_code == 201
        qid = q_resp.json()["id"]

        ans_resp = client.post(
            f"/questions/{qid}/answer",
            json={"answer": "Option A", "chosen": [0]},
            headers=_auth_headers(),
        )
        assert ans_resp.status_code == 200
        assert ans_resp.json()["status"] == "answered"
        assert ans_resp.json()["chosen"] == [0]

        run_after = client.get(f"/runs/{run_id}", headers=_auth_headers()).json()
        assert run_after["hops"] == 0


def test_messages_questions_automations_notes_teams_and_hub_client_parity(tmp_path: Path) -> None:
    teams_dir = tmp_path / "file_teams"
    save_team(
        TeamPreset(
            slug="file-team",
            name="File Team",
            description="Readonly preset from disk",
            launch_mode="lead",
            lead="planner",
            members=[TeamMember(agent="planner", role="Lead", count=1, auto_spawn=True)],
        ),
        teams_dir,
    )

    bd = RecordingBeadsClient()
    triggered_runs: list[str] = []

    def fake_auto_runner(auto: dict[str, Any]) -> dict[str, Any]:
        triggered_runs.append(auto["id"])
        if auto["name"] == "failing-job":
            raise RuntimeError("boom")
        return {"run_id": "auto-run-1", "summary": "ran ok"}

    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        bd_client=bd,
        automation_runner=fake_auto_runner,
        teams_dir=teams_dir,
        start_scheduler=False,
    )

    transport = SyncASGITransport(app)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            assert hub.healthz()["status"] == "ok"

            # Runs CRUD
            run = hub.create_run_intent("bd-10", "coder", "dev-host-1", repo="/repo")
            assert run["bead_id"] == "bd-10"
            assert hub.get_run(run["id"])["id"] == run["id"]
            updated = hub.update_run(run["id"], status="running", terminal="dev-host-1/t5")
            assert updated["status"] == "running"
            assert len(hub.list_runs(bead_id="bd-10", status="running")) == 1

            # Messages
            m1 = hub.post_message("human", "dev-host-1/t5", "Start task alpha", bead_id="bd-10", run_id=run["id"])
            hub.post_message("dev-host-1/t5", "human", "Working on beta", bead_id="bd-10", kind="report")
            assert m1["kind"] == "request"
            assert len(hub.list_messages(bead_id="bd-10")) == 2
            assert len(hub.list_messages(q="alpha")) == 1

            # Questions
            q1 = hub.create_question(
                "bd-10",
                "Use SQLite WAL?",
                run_id=run["id"],
                agent="coder",
                terminal="dev-host-1/t5",
                options=["Yes", "No"],
                recommended=0,
            )
            assert len(hub.list_questions(status="pending")) == 1
            assert hub.get_question(q1["id"])["options"] == ["Yes", "No"]
            answered = hub.answer_question(q1["id"], "Yes", chosen=[0])
            assert answered["status"] == "answered"
            assert answered["chosen"] == [0]

            # Automations + automation_runs (manual trigger + due scheduler)
            past_due = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
            a_ok = hub.create_automation(
                "nightly-triage",
                "planner",
                "Review open beads",
                machine="dev-host-1",
                interval_sec=60,
                next_run_at=past_due,
            )
            a_fail = hub.create_automation(
                "failing-job",
                "coder",
                "Fail on purpose",
                interval_sec=120,
            )
            assert len(hub.list_automations()) == 2
            patched = hub.update_automation(a_ok["id"], enabled=True, interval_sec=90)
            assert patched["interval_sec"] == 90

            due_results = run_due_automations(app.state.store, fake_auto_runner)
            assert len(due_results) == 1
            assert due_results[0]["status"] == "succeeded"
            assert due_results[0]["run_id"] == "auto-run-1"

            fail_res = hub.run_automation(a_fail["id"])
            assert fail_res["status"] == "failed"
            assert "boom" in fail_res["error"]

            all_auto_runs = hub.list_automation_runs()
            assert len(all_auto_runs) == 2
            assert len(hub.list_automation_runs(automation_id=a_ok["id"])) == 1
            assert hub.delete_automation(a_fail["id"])["deleted"] is True

            # Notes
            n1 = hub.create_note("Remember WAL mode", agent="coder", kind="decision", title="DB", bead_id="bd-10")
            hub.create_note("Other note", agent="planner", kind="note", title="Misc")
            assert len(hub.list_notes(agent="coder")) == 1
            assert len(hub.list_notes(kind="decision")) == 1
            assert len(hub.list_notes(q="WAL")) == 1
            assert hub.delete_note(n1["id"])["deleted"] is True

            # /teams merge with teams_dir + CRUD
            initial_teams = hub.list_teams()
            assert [t["slug"] for t in initial_teams] == ["file-team"]
            assert initial_teams[0]["source"] == "file"
            assert hub.get_team("file-team")["source"] == "file"

            # Override file-team in DB and add a new db-only team
            overridden = hub.save_team(
                {
                    "slug": "file-team",
                    "name": "DB Overridden File Team",
                    "launch_mode": "fanout",
                    "members": [{"agent": "coder", "count": 2, "auto_spawn": True}],
                }
            )
            assert overridden["source"] == "db"
            hub.save_team(
                {
                    "slug": "db-team",
                    "name": "DB Only Team",
                    "launch_mode": "lead",
                    "lead": "planner",
                    "members": [{"agent": "planner", "count": 1}],
                }
            )
            merged_teams = {t["slug"]: t for t in hub.list_teams()}
            assert set(merged_teams.keys()) == {"file-team", "db-team"}
            assert merged_teams["file-team"]["source"] == "db"
            assert merged_teams["file-team"]["name"] == "DB Overridden File Team"

            # POST /teams mirrors YAML to teams_dir on disk
            mirrored_preset = parse_team_yaml((teams_dir / "file-team.yaml").read_text(encoding="utf-8"))
            assert mirrored_preset.name == "DB Overridden File Team"
            assert (teams_dir / "db-team.yaml").is_file()

            # Deleting team removes from both SQLite and teams_dir
            assert hub.delete_team("file-team")["deleted"] is True
            assert not (teams_dir / "file-team.yaml").exists()
            with pytest.raises(HubError) as gone_info:
                hub.get_team("file-team")
            assert gone_info.value.status_code == 404

            # File-only team (not yet in SQLite) can also be deleted via DELETE /teams/{slug}
            save_team(
                TeamPreset(
                    slug="disk-only",
                    name="Disk Only",
                    members=[TeamMember(agent="coder")],
                ),
                teams_dir,
            )
            assert (teams_dir / "disk-only.yaml").is_file()
            assert hub.delete_team("disk-only")["deleted"] is True
            assert not (teams_dir / "disk-only.yaml").exists()

            # Delete non-existent team raises 404 HubError
            with pytest.raises(HubError) as exc_info:
                hub.delete_team("does-not-exist")
            assert exc_info.value.status_code == 404

            # Reconcile via HubClient with explicit snapshot
            rec = hub.reconcile(
                realistic_snapshot(
                    machines=[{"name": "dev-host-1", "state": "connected"}],
                    terminals=[
                        {
                            "address": "dev-host-1/t5",
                            "state": "finished",
                            "exit_code": 2,
                            "labels": {"team.run": run["id"]},
                        }
                    ],
                )
            )
            assert len(rec["exited_unreported"]) == 1
            assert rec["exited_unreported"][0]["status"] == "exited_unreported"
            assert ("bd-10", "stage:failed") in bd.labels
    finally:
        app.state.store.close()


def test_create_question_enforces_700_char_limit(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        start_scheduler=False,
    )
    with _asgi_client(app) as client:
        ok_resp = client.post(
            "/questions",
            json={"bead_id": "bd-q", "question": "x" * 700},
            headers=_auth_headers(),
        )
        assert ok_resp.status_code == 201

        over_resp = client.post(
            "/questions",
            json={"bead_id": "bd-q", "question": "x" * 701},
            headers=_auth_headers(),
        )
        assert over_resp.status_code == 400
        assert over_resp.json()["detail"] == "question_too_long"


def test_answer_question_validates_chosen_json_and_guards_decode(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "questions_chosen.db",
        hub_token=HUB_TOKEN,
        start_scheduler=False,
    )
    with _asgi_client(app) as client:
        store = app.state.store
        q_resp = client.post(
            "/questions",
            json={"bead_id": "bd-q1", "question": "Pick options?", "options": ["A", "B", "C"], "multi": True},
            headers=_auth_headers(),
        )
        assert q_resp.status_code == 201
        qid = q_resp.json()["id"]

        for bad_chosen_json in ("{bad", "", "123", '{"a": 1}', "[true]", "[-1]", "[1.5]", 123, [0]):
            bad_resp = client.post(
                f"/questions/{qid}/answer",
                json={"answer": "A", "chosen_json": bad_chosen_json},
                headers=_auth_headers(),
            )
            assert bad_resp.status_code == 400
            q_check = client.get(f"/questions/{qid}", headers=_auth_headers())
            assert q_check.status_code == 200
            assert q_check.json()["status"] == "pending"

        ok_resp = client.post(
            f"/questions/{qid}/answer",
            json={"answer": "A and C", "chosen_json": "[0, 2]"},
            headers=_auth_headers(),
        )
        assert ok_resp.status_code == 200
        assert ok_resp.json()["chosen"] == [0, 2]

        # Even if legacy/corrupt JSON exists in SQLite, GET /questions and GET /snapshot stay 200
        with store._tx() as conn:
            conn.execute(
                """
                INSERT INTO questions (
                    id, bead_id, run_id, agent, terminal, lead_addr,
                    question, options_json, recommended, multi, status,
                    answer, chosen_json, created_at, answered_at
                ) VALUES ('q-corrupt', 'bd-q2', '', '', '', '',
                    'Corrupt?', '{not-json', NULL, 0, 'answered',
                    'yes', '{corrupt-chosen', '2026-01-01T00:00:00Z', '2026-01-01T00:00:01Z')
                """
            )

        q_corrupt = client.get("/questions/q-corrupt", headers=_auth_headers())
        assert q_corrupt.status_code == 200
        assert q_corrupt.json()["options"] == []
        assert q_corrupt.json()["chosen"] == []

        snap = client.get("/snapshot", headers=_auth_headers())
        assert snap.status_code == 200
        by_id = {q["id"]: q for q in snap.json()["questions"]}
        assert by_id["q-corrupt"]["options"] == []
        assert by_id["q-corrupt"]["chosen"] == []


def test_adhoc_run_intent_allows_multiple_up_to_cap_and_reconciles_without_bd(tmp_path: Path) -> None:
    bd = RecordingBeadsClient()
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        bd_client=bd,
        max_concurrent_runs=2,
        hub_machine="dev-host-1",
        start_scheduler=False,
    )
    with _asgi_client(app) as client:
        # Missing agent still returns 400
        assert (
            client.post(
                "/runs/intent",
                json={"bead_id": "bd-only"},
                headers=_auth_headers(),
            ).status_code
            == 400
        )

        # 1. Omitted bead_id -> ad-hoc run with worktree_kept=False by default
        r1 = client.post(
            "/runs/intent",
            json={"agent": "planner", "machine": "dev-host-1", "repo": "/repo"},
            headers=_auth_headers(),
        )
        assert r1.status_code == 201
        d1 = r1.json()
        assert d1["bead_id"] == ""
        assert d1["worktree_kept"] is False
        assert d1["status"] == "starting"

        # 2. Second ad-hoc run with explicit empty bead_id="" coexists (no duplicate_active_run)
        r2 = client.post(
            "/runs/intent",
            json={
                "bead_id": "",
                "agent": "coder",
                "machine": "dev-host-1",
                "repo": "/repo",
                "worktree_kept": False,
            },
            headers=_auth_headers(),
        )
        assert r2.status_code == 201
        d2 = r2.json()
        assert d2["bead_id"] == ""
        assert d2["worktree_kept"] is False

        # 3. Third run hits max_concurrent_runs=2 -> 409
        r3 = client.post(
            "/runs/intent",
            json={"bead_id": "", "agent": "reviewer", "machine": "dev-host-1"},
            headers=_auth_headers(),
        )
        assert r3.status_code == 409
        assert r3.json()["detail"] == "max_concurrent_runs"
        assert r3.json()["limit"] == 2

        # Move both ad-hoc runs to running with terminals
        assert (
            client.patch(
                f"/runs/{d1['id']}",
                json={"status": "running", "terminal": "dev-host-1/t1"},
                headers=_auth_headers(),
            ).status_code
            == 200
        )
        assert (
            client.patch(
                f"/runs/{d2['id']}",
                json={"status": "running", "terminal": "dev-host-1/t2"},
                headers=_auth_headers(),
            ).status_code
            == 200
        )

        # Reconcile where d1 crashed (finished with exit_code=137) and d2 is still live
        rec_resp = client.post(
            "/reconcile",
            json=realistic_snapshot(
                machines=[{"name": "dev-host-1", "state": "connected"}],
                terminals=[
                    {
                        "address": "dev-host-1/t1",
                        "state": "finished",
                        "exit_code": 137,
                        "agent": "claude",
                        "labels": {"team.run": d1["id"]},
                    },
                    {
                        "address": "dev-host-1/t2",
                        "state": "live",
                        "status": "idle",
                        "agent": "claude",
                        "labels": {"team.run": d2["id"]},
                    },
                ],
            ),
            headers=_auth_headers(),
        )
        assert rec_resp.status_code == 200
        rec = rec_resp.json()
        assert [r["id"] for r in rec["exited_unreported"]] == [d1["id"]]
        assert rec["errors"] == []

        crashed = client.get(f"/runs/{d1['id']}", headers=_auth_headers()).json()
        assert crashed["status"] == "exited_unreported"
        assert crashed["ended_at"] is not None
        assert crashed["exit_code"] == 137

        live = client.get(f"/runs/{d2['id']}", headers=_auth_headers()).json()
        assert live["status"] == "running"

        # Zero bd_client calls for crashed ad-hoc run
        assert bd.labels == []
        assert bd.comments == []


def test_patch_run_lead_addr_updates_active_idempotent_and_rejects_terminal_or_invalid(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "patch_lead_addr.db",
        hub_token=HUB_TOKEN,
        hub_machine="core:11111111111111111111111111111111",
        strict_identity=True,
        start_scheduler=False,
    )
    core_a = "core:11111111111111111111111111111111"
    with _asgi_client(app) as client:
        r_active = client.post(
            "/runs/intent",
            json={
                "bead_id": "bd-reparent-1",
                "agent": "coder",
                "machine": core_a,
                "terminal": f"{core_a}/t10",
                "lead_addr": f"{core_a}/t1",
            },
            headers=_auth_headers(),
        )
        assert r_active.status_code == 201
        active_id = r_active.json()["id"]
        assert (
            client.patch(f"/runs/{active_id}", json={"status": "running"}, headers=_auth_headers()).status_code == 200
        )

        r_completed = client.post(
            "/runs/intent",
            json={
                "bead_id": "bd-reparent-done",
                "agent": "coder",
                "machine": core_a,
                "terminal": f"{core_a}/t11",
                "lead_addr": f"{core_a}/t1",
            },
            headers=_auth_headers(),
        )
        assert r_completed.status_code == 201
        done_id = r_completed.json()["id"]
        assert (
            client.patch(
                f"/runs/{done_id}",
                json={"status": "completed", "outcome": "done"},
                headers=_auth_headers(),
            ).status_code
            == 200
        )

        # Invalid type -> 400; non-canonical under strict_identity -> 400
        for bad_val in (123, None, ["core:x/t2"], True):
            assert (
                client.patch(f"/runs/{active_id}", json={"lead_addr": bad_val}, headers=_auth_headers()).status_code
                == 400
            )
        assert client.patch(f"/runs/{active_id}", json={"lead_addr": "t2"}, headers=_auth_headers()).status_code == 400

        # Active run updates cleanly and is idempotent on repeat
        new_lead = f"{core_a}/t2"
        p1 = client.patch(f"/runs/{active_id}", json={"lead_addr": f"  {new_lead}  "}, headers=_auth_headers())
        assert p1.status_code == 200
        assert p1.json()["lead_addr"] == new_lead

        p2 = client.patch(f"/runs/{active_id}", json={"lead_addr": new_lead}, headers=_auth_headers())
        assert p2.status_code == 200
        assert p2.json()["lead_addr"] == new_lead

        # Completed/aborted run cannot have lead_addr mutated -> 409, value stays unchanged
        p_done = client.patch(f"/runs/{done_id}", json={"lead_addr": new_lead}, headers=_auth_headers())
        assert p_done.status_code == 409
        assert client.get(f"/runs/{done_id}", headers=_auth_headers()).json()["lead_addr"] == f"{core_a}/t1"


def test_run_events_payload_first_attribution_for_reused_persistent_run(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "run_events_attr.db",
        hub_token=HUB_TOKEN,
        start_scheduler=False,
    )
    store = app.state.store
    try:
        code, run = store.create_run_intent(
            bead_id="bd-A",
            agent="coder",
            machine="dev-host-1",
            terminal="dev-host-1/t1",
            is_temp=False,
        )
        assert code == 201
        run_id = run["id"]
        assert store.update_run(run_id, {"status": "running"}) is not None

        # Emit run.osc_status while bound to bd-A (caller payload omits bead_id).
        assert (
            store.update_run_activity(
                run_id,
                last_turn=1,
                last_osc_status="working",
                idle_since=None,
            )
            is not None
        )
        # Emit an implicit event without bead_id while still bound to bd-A.
        with store.db.tx() as conn:
            ev_a_id = store.db.append_run_event_locked(
                conn,
                run_id=run_id,
                kind="custom.phase_a",
                payload={"step": "a"},
            )

        # Unbind persistent worker to empty bead_id and record both implicit and explicit "".
        assert store.update_run(run_id, {"bead_id": ""}) is not None
        with store.db.tx() as conn:
            ev_empty_implicit_id = store.db.append_run_event_locked(
                conn,
                run_id=run_id,
                kind="custom.unassigned_implicit",
                payload={"step": "empty-implicit"},
            )
            ev_empty_explicit_id = store.db.append_run_event_locked(
                conn,
                run_id=run_id,
                kind="custom.unassigned_explicit",
                payload={"bead_id": "", "step": "empty-explicit"},
            )
            # Legacy row with no bead_id key in payload at all (must fall back to r.bead_id).
            cur = conn.execute(
                "INSERT INTO run_events (run_id, ts, kind, payload) VALUES (?, ?, ?, ?)",
                (run_id, "2026-01-01T00:00:00Z", "custom.legacy", "{}"),
            )
            ev_legacy_id = int(cur.lastrowid or 0)

        # Rebind persistent worker to bd-B and record a bd-B event.
        assert store.update_run(run_id, {"bead_id": "bd-B"}) is not None
        with store.db.tx() as conn:
            ev_b_id = store.db.append_run_event_locked(
                conn,
                run_id=run_id,
                kind="custom.phase_b",
                payload={"step": "b"},
            )

        events_a = store.list_run_events(bead_id="bd-A", limit=100)
        kinds_a = {ev["kind"] for ev in events_a}
        assert "run.osc_status" in kinds_a
        assert "custom.phase_a" in kinds_a
        assert "custom.phase_b" not in kinds_a
        assert "custom.unassigned_implicit" not in kinds_a
        assert "custom.unassigned_explicit" not in kinds_a
        assert "custom.legacy" not in kinds_a
        assert all(ev["bead_id"] == "bd-A" for ev in events_a)
        osc_ev = next(ev for ev in events_a if ev["kind"] == "run.osc_status")
        assert osc_ev["payload_data"]["bead_id"] == "bd-A"

        events_b = store.list_run_events(bead_id="bd-B", limit=100)
        ids_b = {ev["id"] for ev in events_b}
        assert ev_b_id in ids_b
        assert ev_legacy_id in ids_b
        assert ev_a_id not in ids_b
        assert ev_empty_implicit_id not in ids_b
        assert ev_empty_explicit_id not in ids_b
        assert all(ev["bead_id"] == "bd-B" for ev in events_b)

        by_id = {ev["id"]: ev for ev in store.list_run_events(run_id=run_id, limit=100)}
        assert by_id[ev_a_id]["bead_id"] == "bd-A"
        assert by_id[ev_empty_implicit_id]["bead_id"] == ""
        assert by_id[ev_empty_implicit_id]["payload_data"]["bead_id"] == ""
        assert by_id[ev_empty_explicit_id]["bead_id"] == ""
        assert by_id[ev_legacy_id]["bead_id"] == "bd-B"
        assert by_id[ev_b_id]["bead_id"] == "bd-B"
    finally:
        store.close()


def test_create_handoff_requested_outcome_audit_field(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "handoff_req_outcome.db",
        hub_token=HUB_TOKEN,
        start_scheduler=False,
    )
    with _asgi_client(app) as client:
        r_run = client.post(
            "/runs/intent",
            json={"bead_id": "bd-ho", "agent": "coder", "machine": "dev-host-1"},
            headers=_auth_headers(),
        )
        assert r_run.status_code == 201
        run_id = r_run.json()["id"]

        # Effective outcome="review" stays "review" even with passing verification when requested_outcome="done".
        r_forced = client.post(
            "/handoffs",
            json={
                "bead_id": "bd-ho",
                "run_id": run_id,
                "agent": "coder",
                "project": "alpha",
                "outcome": "review",
                "requested_outcome": "done",
                "verification": {"cmd": "pytest", "exit_code": 0},
                "next": "Wait for merge check",
            },
            headers=_auth_headers(),
        )
        assert r_forced.status_code == 201
        forced = r_forced.json()
        assert forced["outcome"] == "review"
        assert forced["requested_outcome"] == "done"
        assert forced["verification_gate"]["downgraded"] is False

        listed = client.get("/handoffs?bead_id=bd-ho", headers=_auth_headers()).json()["items"]
        assert listed[0]["outcome"] == "review"
        assert listed[0]["requested_outcome"] == "done"

        events = app.state.store.list_run_events(run_id=run_id, kind="handoff.created")
        assert len(events) == 1
        assert events[0]["payload_data"]["outcome"] == "review"
        assert events[0]["payload_data"]["requested_outcome"] == "done"

        # Omitted requested_outcome keeps backward-compatible verification-gate downgrade behavior.
        r_compat = client.post(
            "/handoffs",
            json={
                "bead_id": "bd-ho",
                "run_id": run_id,
                "outcome": "done",
                "verification": {"cmd": "pytest", "exit_code": 1},
            },
            headers=_auth_headers(),
        )
        assert r_compat.status_code == 201
        compat = r_compat.json()
        assert compat["outcome"] == "review"
        assert compat["requested_outcome"] == "done"
        assert compat["verification_gate"]["downgraded"] is True

        # Empty requested_outcome falls back to effective outcome.
        r_empty = client.post(
            "/handoffs",
            json={"bead_id": "bd-ho", "run_id": run_id, "outcome": "review", "requested_outcome": ""},
            headers=_auth_headers(),
        )
        assert r_empty.status_code == 201
        assert r_empty.json()["outcome"] == "review"
        assert r_empty.json()["requested_outcome"] == "review"

        # Invalid type or value rejected with 400.
        assert (
            client.post(
                "/handoffs",
                json={"bead_id": "bd-ho", "outcome": "review", "requested_outcome": 123},
                headers=_auth_headers(),
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/handoffs",
                json={"bead_id": "bd-ho", "outcome": "review", "requested_outcome": "bogus"},
                headers=_auth_headers(),
            ).status_code
            == 400
        )
