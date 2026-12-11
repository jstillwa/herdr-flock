"""Tests for derived assignment rows (bead, run, terminal) in /snapshot and CLI."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from herdr_team import cli
from herdr_team.assignments import build_assignment_rows
from herdr_team.beads import BeadsError
from herdr_team.config import TeamConfig
from herdr_team.hub.app import create_app
from herdr_team.hub_client import HubError
from tests._hc_fixtures import RealisticHcRunner

HUB_TOKEN = "test-assign-token-1234"


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {HUB_TOKEN}"}


class _FakeBd:
    def __init__(self, issues: list[dict[str, Any]], ready_ids: set[str] | None = None) -> None:
        self.issues: dict[str, dict[str, Any]] = {str(i["id"]): dict(i) for i in issues}
        self.ready_ids: set[str] = set(ready_ids or ())
        self.fail_list = False

    def list_issues(self, all_issues: bool = True, **kwargs: Any) -> list[dict[str, Any]]:
        if self.fail_list:
            raise BeadsError(503, "bd unavailable", code="transport_error")
        status_filter = kwargs.get("status")
        assignee_filter = kwargs.get("assignee")
        out: list[dict[str, Any]] = []
        for item in self.issues.values():
            if not all_issues and item.get("status") == "closed":
                continue
            if status_filter and item.get("status") != status_filter:
                continue
            if assignee_filter is not None and item.get("assignee") != assignee_filter:
                continue
            out.append({**item, "labels": list(item.get("labels") or ())})
        return out

    def list_ready(self, **_: Any) -> list[dict[str, Any]]:
        if self.fail_list:
            raise BeadsError(503, "bd unavailable", code="transport_error")
        return [
            {**self.issues[bid], "labels": list(self.issues[bid].get("labels") or ())}
            for bid in self.ready_ids
            if bid in self.issues and self.issues[bid].get("status") != "closed"
        ]

    def get_issue(self, bead_id: str, **_: Any) -> dict[str, Any]:
        if bead_id not in self.issues:
            raise BeadsError(404, "not found", code="not_found")
        item = self.issues[bead_id]
        return {**item, "labels": list(item.get("labels") or ())}

    def claim_issue(self, bead_id: str, assignee: str | None = None) -> dict[str, Any]:
        item = self.issues[bead_id]
        item["assignee"] = assignee or ""
        item["status"] = "in_progress"
        self.ready_ids.discard(bead_id)
        return dict(item)

    def add_label(self, bead_id: str, label: str) -> dict[str, Any]:
        labels = list(self.issues[bead_id].get("labels") or ())
        if label not in labels:
            labels.append(label)
        self.issues[bead_id]["labels"] = labels
        return dict(self.issues[bead_id])

    def close(self) -> None:
        return None


def test_build_assignment_rows_joins_bd_run_and_terminal_and_detects_drift() -> None:
    beads = [
        {"id": "bd-live", "status": "open", "assignee": "", "labels": ["project:alpha"]},
        {"id": "bd-drift", "status": "in_progress", "assignee": "alice", "labels": ["project:alpha"]},
        {"id": "bd-review", "status": "in_progress", "assignee": "coder", "labels": ["stage:review"]},
        {"id": "bd-ready-stale", "status": "open", "assignee": "stale-owner", "labels": []},
        {"id": "bd-ready-clean", "status": "open", "assignee": "", "labels": []},
        {"id": "bd-healed", "status": "in_progress", "assignee": "", "labels": []},
        {"id": "bd-crashed", "status": "in_progress", "assignee": "coder", "labels": []},
        {"id": "bd-closed", "status": "closed", "assignee": "coder", "labels": ["stage:review"]},
    ]
    runs = [
        {
            "id": "r-live",
            "bead_id": "bd-live",
            "agent": "implementer",
            "machine": "core:hub1",
            "terminal": "core:hub1/t1",
            "status": "running",
            "started_at": "2026-12-01T10:00:00Z",
        },
        {
            "id": "r-drift",
            "bead_id": "bd-drift",
            "agent": "bob",
            "machine": "core:hub1",
            "terminal": "core:hub1/t2",
            "status": "running",
            "started_at": "2026-12-01T10:00:00Z",
        },
        {
            "id": "r-review",
            "bead_id": "bd-review",
            "agent": "coder",
            "machine": "core:hub1",
            "terminal": "core:hub1/t3",
            "lead_addr": "core:hub1/t0",
            "status": "completed",
            "started_at": "2026-12-01T09:00:00Z",
        },
        {
            "id": "r-ready-old",
            "bead_id": "bd-ready-clean",
            "agent": "old-agent",
            "machine": "core:hub1",
            "terminal": "core:hub1/t4",
            "status": "aborted",
            "started_at": "2026-12-01T08:00:00Z",
        },
        {
            "id": "r-healed",
            "bead_id": "bd-healed",
            "agent": "coder",
            "machine": "core:mac1",
            "terminal": "core:mac1/t5",
            "status": "exited_unreported",
            "started_at": "2026-12-01T10:00:00Z",
        },
        {
            "id": "r-crashed",
            "bead_id": "bd-crashed",
            "agent": "coder",
            "machine": "core:hub1",
            "terminal": "core:hub1/t6",
            "status": "exited_unreported",
            "started_at": "2026-12-01T10:00:00Z",
        },
    ]
    terminals = [
        {
            "address": "core:hub1/t1",
            "name": "impl",
            "state": "live",
            "status": "working",
            "turn": 5,
            "agent": "pi",
            "labels": {"team.run": "r-live", "team.bead": "bd-live", "team.agent": "implementer"},
        },
        {
            "address": "core:hub1/t2",
            "name": "bob",
            "state": "live",
            "status": "blocked",
            "turn": 2,
            "agent": "claude",
            "labels": {"team.run": "r-drift", "team.agent": "bob"},
        },
        {
            "address": "core:hub1/t3",
            "name": "coder",
            "state": "live",
            "status": "idle",
            "turn": 3,
            "agent": "pi",
            "labels": {"team.run": "r-review", "team.bead": "bd-review", "team.agent": "coder"},
        },
        {
            "address": "core:mac1/t5",
            "name": "coder-mac",
            "state": "live",
            "status": "working",
            "turn": 7,
            "agent": "pi",
            "labels": {"team.run": "r-healed", "team.agent": "coder"},
        },
        {
            "address": "core:hub1/t6",
            "name": "crashed",
            "state": "finished",
            "status": "exited",
            "agent": "pi",
        },
    ]

    rows = {
        r["bead_id"]: r
        for r in build_assignment_rows(
            beads=beads,
            ready_ids={"bd-ready-stale", "bd-ready-clean"},
            runs=runs,
            terminals=terminals,
        )
    }

    assert rows["bd-live"]["owner"] == "implementer"
    assert rows["bd-live"]["owner_source"] == "terminal"
    assert rows["bd-live"]["column"] == "In Progress"
    assert rows["bd-live"]["state"] == "working"
    assert rows["bd-live"]["terminal_live"] is True
    assert rows["bd-live"]["terminal_turn"] == 5
    assert "unclaimed_in_bd" in rows["bd-live"]["drift"]

    assert rows["bd-drift"]["owner"] == "bob"
    assert rows["bd-drift"]["column"] == "In Progress"
    assert rows["bd-drift"]["state"] == "blocked"
    assert "assignee_mismatch" in rows["bd-drift"]["drift"]

    # Completed run's still-open shell does NOT pull stage:review back into In Progress
    assert rows["bd-review"]["column"] == "Awaiting merge"
    assert rows["bd-review"]["state"] == "awaiting_merge"
    assert rows["bd-review"]["owner"] == "coder"
    assert rows["bd-review"]["lead_addr"] == "core:hub1/t0"

    assert rows["bd-ready-stale"]["column"] == "Ready"
    assert rows["bd-ready-stale"]["owner"] == "stale-owner"
    assert "stale_assignee" in rows["bd-ready-stale"]["drift"]

    # Aborted run does NOT claim unassigned Ready bead
    assert rows["bd-ready-clean"]["column"] == "Ready"
    assert rows["bd-ready-clean"]["owner"] == ""
    assert rows["bd-ready-clean"]["drift"] == []

    # Live terminal overrides transient exited_unreported
    assert rows["bd-healed"]["column"] == "In Progress"
    assert rows["bd-healed"]["state"] == "working"
    assert rows["bd-healed"]["owner"] == "coder"

    assert rows["bd-crashed"]["column"] == "Needs You"
    assert rows["bd-crashed"]["state"] == "exited_unreported"

    assert rows["bd-closed"]["column"] == "Done"
    assert rows["bd-closed"]["state"] == "done"


def test_snapshot_route_reconciles_assignments_across_observers_and_invalidates_etag(
    tmp_path: Path,
) -> None:
    hc = RealisticHcRunner(
        core_id="hub-core-1",
        core_name="hub-box",
        terminals=[
            {
                "address": "t1",
                "name": "impl",
                "state": "live",
                "status": "working",
                "turn": 4,
                "agent": "pi",
                "cwd": str(tmp_path),
                "labels": {"team.agent": "implementer"},
            }
        ],
    )
    bd = _FakeBd(
        [
            {"id": "bd-hub", "title": "Hub work", "status": "open", "assignee": "", "labels": ["project:alpha"]},
            {
                "id": "bd-mac",
                "title": "Mac work",
                "status": "in_progress",
                "assignee": "alice",
                "labels": ["project:alpha"],
            },
        ],
        ready_ids={"bd-hub"},
    )
    app = create_app(
        db_path=tmp_path / "snap.db",
        hub_token=HUB_TOKEN,
        bd_client=bd,
        hc_runner=hc.hub_runner,
        discover_identity=True,
        start_scheduler=False,
    )
    store = app.state.store
    code1, r1 = store.create_run_intent(
        bead_id="bd-hub",
        agent="implementer",
        machine="core:hub-core-1",
        terminal="core:hub-core-1/t1",
        project="alpha",
    )
    assert code1 == 201
    store.adopt_starting_run(r1["id"], terminal="core:hub-core-1/t1")

    code2, r2 = store.create_run_intent(
        bead_id="bd-mac",
        agent="bob",
        machine="core:mac-core-2",
        terminal="core:mac-core-2/t9",
        project="alpha",
    )
    assert code2 == 201
    store.adopt_starting_run(r2["id"], terminal="core:mac-core-2/t9")

    with TestClient(app) as client:
        # Hub reconciles its own machine
        rec_hub = client.post("/reconcile", headers=_auth())
        assert rec_hub.status_code == 200

        # Mac observer posts its local complete snapshot
        mac_envelope = {
            "identity_version": 1,
            "observer_machine": "core:mac-core-2",
            "local_machine": "core:mac-core-2",
            "captured_at": datetime.now(UTC).isoformat(),
            "complete_machines": ["core:mac-core-2"],
            "machines": [{"id": "core:mac-core-2", "name": "mac", "state": "connected"}],
            "terminals": [
                {
                    "address": "core:mac-core-2/t9",
                    "machine": "core:mac-core-2",
                    "name": "bob-mac",
                    "state": "live",
                    "status": "working",
                    "turn": 2,
                    "agent": "claude",
                    "labels": {"team.run": r2["id"], "team.agent": "bob"},
                }
            ],
        }
        rec_mac = client.post("/reconcile", json=mac_envelope, headers=_auth())
        assert rec_mac.status_code == 200

        s1 = client.get("/snapshot", headers=_auth())
        assert s1.status_code == 200
        etag1 = s1.headers["etag"]
        by_bead = {row["bead_id"]: row for row in s1.json()["assignments"]}
        assert by_bead["bd-hub"]["owner"] == "implementer"
        assert by_bead["bd-hub"]["column"] == "In Progress"
        assert by_bead["bd-hub"]["state"] == "working"
        assert by_bead["bd-hub"]["terminal"] == "core:hub-core-1/t1"
        assert by_bead["bd-hub"]["terminal_live"] is True

        # Mac terminal preserved alongside Hub terminal
        assert by_bead["bd-mac"]["owner"] == "bob"
        assert by_bead["bd-mac"]["state"] == "working"
        assert by_bead["bd-mac"]["terminal"] == "core:mac-core-2/t9"
        assert "assignee_mismatch" in by_bead["bd-mac"]["drift"]

        # Unchanged poll -> 304
        s304 = client.get("/snapshot", headers={**_auth(), "If-None-Match": etag1})
        assert s304.status_code == 304

        # Mutating bd externally invalidates ETag and updates assignments once bd TTL expires
        bd.claim_issue("bd-mac", assignee="bob")
        app.state.ctx._last_bd_snapshot_at = 0.0
        s2 = client.get("/snapshot", headers={**_auth(), "If-None-Match": etag1})
        assert s2.status_code == 200
        etag2 = s2.headers["etag"]
        assert etag2 != etag1
        by_bead2 = {row["bead_id"]: row for row in s2.json()["assignments"]}
        assert by_bead2["bd-mac"]["drift"] == []

        # Mutating terminal status via /reconcile invalidates ETag
        mac_envelope["terminals"][0]["status"] = "blocked"
        mac_envelope["terminals"][0]["turn"] = 3
        assert client.post("/reconcile", json=mac_envelope, headers=_auth()).status_code == 200
        s3 = client.get("/snapshot", headers={**_auth(), "If-None-Match": etag2})
        assert s3.status_code == 200
        by_bead3 = {row["bead_id"]: row for row in s3.json()["assignments"]}
        assert by_bead3["bd-mac"]["state"] == "blocked"
        assert by_bead3["bd-mac"]["terminal_turn"] == 3

        # Transient bd error degrades gracefully using cached bd state
        bd.fail_list = True
        s4 = client.get("/snapshot", headers=_auth())
        assert s4.status_code == 200
        assert {r["bead_id"] for r in s4.json()["assignments"]} == {"bd-hub", "bd-mac"}


def test_snapshot_includes_active_runs_beyond_200_limit(tmp_path: Path) -> None:
    bd = _FakeBd([{"id": "bd-old-active", "status": "in_progress", "assignee": "coder", "labels": []}])
    app = create_app(
        db_path=tmp_path / "limit.db",
        hub_token=HUB_TOKEN,
        bd_client=bd,
        hub_machine="core:hub-1",
        start_scheduler=False,
    )
    store = app.state.store
    _, old_run = store.create_run_intent(
        bead_id="bd-old-active",
        agent="coder",
        machine="core:hub-1",
        terminal="core:hub-1/t1",
        is_temp=False,
    )
    store.adopt_starting_run(old_run["id"], terminal="core:hub-1/t1")
    store.update_run(old_run["id"], {"started_at": "2026-01-01T00:00:00Z"})

    for idx in range(205):
        _, r = store.create_run_intent(
            bead_id=f"bd-hist-{idx}",
            agent="coder",
            machine="core:hub-1",
            terminal=f"core:hub-1/t{idx + 10}",
            is_temp=False,
        )
        store.update_run(
            r["id"],
            {
                "status": "completed",
                "outcome": "done",
                "started_at": f"2026-12-01T{idx // 60:02d}:{idx % 60:02d}:00Z",
            },
        )

    with TestClient(app) as client:
        snap = client.get("/snapshot", headers=_auth())
        assert snap.status_code == 200
        rows = {row["bead_id"]: row for row in snap.json()["assignments"]}
        assert rows["bd-old-active"]["run_id"] == old_run["id"]
        assert rows["bd-old-active"]["column"] == "In Progress"
        assert rows["bd-old-active"]["owner"] == "coder"


def test_cli_beads_list_ready_show_use_snapshot_assignments_and_degrade_offline(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bd = _FakeBd(
        [
            {
                "id": "bd-1",
                "title": "Active task",
                "status": "open",
                "priority": 1,
                "assignee": "",
                "labels": ["project:alpha"],
                "dependencies": [{"id": "bd-0", "title": "Prereq", "status": "closed", "dependency_type": "blocks"}],
                "dependents": [
                    {"id": "bd-2", "title": "Review task", "status": "in_progress", "dependency_type": "blocks"}
                ],
            },
            {
                "id": "bd-2",
                "title": "Review task",
                "status": "in_progress",
                "priority": 2,
                "assignee": "alice",
                "labels": ["project:alpha", "stage:review"],
            },
        ],
        ready_ids={"bd-1"},
    )

    class _FakeHub:
        def get_snapshot(self) -> dict[str, Any]:
            return {
                "assignments": [
                    {
                        "bead_id": "bd-1",
                        "owner": "implementer",
                        "owner_source": "terminal",
                        "column": "In Progress",
                        "state": "working",
                        "bd_assignee": "",
                        "run_id": "r1",
                        "run_status": "running",
                        "terminal": "core:mac/t1",
                        "terminal_status": "working",
                        "terminal_live": True,
                        "drift": ["unclaimed_in_bd"],
                    },
                    {
                        "bead_id": "bd-2",
                        "owner": "alice",
                        "owner_source": "bead",
                        "column": "Awaiting merge",
                        "state": "awaiting_merge",
                        "bd_assignee": "alice",
                        "run_id": "r2",
                        "run_status": "completed",
                        "terminal": "",
                        "terminal_status": "",
                        "terminal_live": False,
                        "drift": [],
                    },
                ]
            }

        def close(self) -> None:
            return None

    cfg = TeamConfig(hub_token_file=str(tmp_path / "missing.tok"))

    # 1. list --assignee implementer matches reconciled owner even though bd.assignee == ""
    assert (
        cli.main(
            ["beads", "list", "--assignee", "implementer", "--json"],
            cfg=cfg,
            hub_client=_FakeHub(),  # type: ignore[arg-type]
            bd_client=bd,  # type: ignore[arg-type]
        )
        == 0
    )
    list_json = json.loads(capsys.readouterr().out)
    assert len(list_json) == 1
    assert list_json[0]["id"] == "bd-1"
    assert list_json[0]["owner"] == "implementer"
    assert list_json[0]["column"] == "In Progress"
    assert list_json[0]["reconciled_state"] == "working"

    # 2. Human-readable list displays reconciled column/state and owner
    assert (
        cli.main(
            ["beads", "list"],
            cfg=cfg,
            hub_client=_FakeHub(),  # type: ignore[arg-type]
            bd_client=bd,  # type: ignore[arg-type]
        )
        == 0
    )
    list_text = capsys.readouterr().out
    assert "In Progress (working)\tP1\timplementer" in list_text
    assert "Awaiting merge\tP2\talice" in list_text

    # 3. show --json & text include reconciled assignment + drift
    assert (
        cli.main(
            ["beads", "show", "bd-1", "--json"],
            cfg=cfg,
            hub_client=_FakeHub(),  # type: ignore[arg-type]
            bd_client=bd,  # type: ignore[arg-type]
        )
        == 0
    )
    show_json = json.loads(capsys.readouterr().out)
    assert show_json["owner"] == "implementer"
    assert show_json["column"] == "In Progress"
    assert show_json["assignment"]["terminal"] == "core:mac/t1"

    assert (
        cli.main(
            ["beads", "show", "bd-1"],
            cfg=cfg,
            hub_client=_FakeHub(),  # type: ignore[arg-type]
            bd_client=bd,  # type: ignore[arg-type]
        )
        == 0
    )
    show_text = capsys.readouterr().out
    assert "State: In Progress (working)" in show_text
    assert "Owner: implementer" in show_text
    assert "core:mac/t1 (working)" in show_text
    assert "Drift: unclaimed_in_bd" in show_text
    assert "Dependencies (1):" in show_text
    assert "bd-0\tblocks\tclosed\tPrereq" in show_text
    assert "Dependents (1):" in show_text
    assert "bd-2\tblocks\tin_progress\tReview task" in show_text

    # 4. Degrades cleanly when hub is unreachable
    class _OfflineHub:
        def get_snapshot(self) -> dict[str, Any]:
            raise HubError(0, "connection refused")

        def close(self) -> None:
            return None

    assert (
        cli.main(
            ["beads", "list", "--json"],
            cfg=cfg,
            hub_client=_OfflineHub(),  # type: ignore[arg-type]
            bd_client=bd,  # type: ignore[arg-type]
        )
        == 0
    )
    offline_json = json.loads(capsys.readouterr().out)
    assert [b["id"] for b in offline_json] == ["bd-1", "bd-2"]
