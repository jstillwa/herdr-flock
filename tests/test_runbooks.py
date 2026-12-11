"""Tests for team runbooks, DAG validation, dry-run preview, launch, and epic extraction."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from herdr_team._runbook_ops import (
    launch_runbook,
    preview_runbook,
    save_epic_as_runbook,
)
from herdr_team.config import TeamConfig
from herdr_team.hub import create_app
from herdr_team.hub.migrations import LATEST_SCHEMA_VERSION, run_migrations
from herdr_team.hub_client import HubClient, HubError
from herdr_team.runbooks import (
    builtin_runbooks_dir,
    compute_runbook_progress,
    list_runbooks,
    load_runbook,
    parse_runbook_yaml,
    runbook_from_dict,
    runbook_to_yaml,
    topological_order_beads,
)
from tests._asgi import SyncASGITransport

REPO_ROOT = Path(__file__).resolve().parent.parent
AGENTS_DIR = REPO_ROOT / "agents"
TEAMS_DIR = REPO_ROOT / "teams"
HUB_TOKEN = "runbook-test-token"


class FakeBdClient:
    """In-memory bd serve client supporting epics, child trees, and blocks dependencies."""

    def __init__(self) -> None:
        self._seq = 0
        self.issues: dict[str, dict[str, Any]] = {}
        self.dependencies: list[dict[str, str]] = []

    def create_issue(
        self,
        title: str,
        issue_type: str = "task",
        description: str | None = None,
        priority: int | None = None,
        labels: list[str] | None = None,
        assignee: str | None = None,
        parent_id: str | None = None,
        actor: str | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        del actor, extra
        self._seq += 1
        if parent_id and parent_id in self.issues:
            child_idx = sum(1 for item in self.issues.values() if item.get("parent_id") == parent_id) + 1
            bid = f"{parent_id}.{child_idx}"
        else:
            bid = f"herdr-rb{self._seq}"
        rec: dict[str, Any] = {
            "id": bid,
            "title": title,
            "issue_type": issue_type,
            "description": description or "",
            "priority": 2 if priority is None else priority,
            "labels": list(labels or []),
            "assignee": assignee or "",
            "parent_id": parent_id or "",
            "status": "open",
        }
        self.issues[bid] = rec
        return dict(rec)

    def get_issue(
        self,
        bead_id: str,
        include_comments: bool = True,
        include_dependents: bool = False,
        brief_deps: bool = False,
    ) -> dict[str, Any]:
        del include_comments, include_dependents, brief_deps
        if bead_id not in self.issues:
            raise KeyError(bead_id)
        rec = dict(self.issues[bead_id])
        rec["dependencies"] = [
            {"issue_id": e["issue_id"], "depends_on_id": e["depends_on_id"], "type": e["type"]}
            for e in self.dependencies
            if e["issue_id"] == bead_id
        ]
        return rec

    def list_issues(self, all_issues: bool = True, limit: int = 500, **_: Any) -> list[dict[str, Any]]:
        del limit
        items = list(self.issues.values())
        if not all_issues:
            items = [i for i in items if i.get("status") != "closed"]
        return [dict(i) for i in items]

    def add_dependency(
        self,
        bead_id: str,
        depends_on_id: str,
        dep_type: str = "blocks",
        actor: str | None = None,
    ) -> dict[str, Any]:
        del actor
        edge = {"issue_id": bead_id, "depends_on_id": depends_on_id, "type": dep_type}
        self.dependencies.append(edge)
        return {"added": 1}

    def list_dependencies(
        self,
        bead_id: str | list[str],
        dep_type: str | None = None,
    ) -> list[dict[str, Any]]:
        ids = {bead_id} if isinstance(bead_id, str) else set(bead_id)
        return [
            dict(e) for e in self.dependencies if e["issue_id"] in ids and (dep_type is None or e["type"] == dep_type)
        ]


def _make_hub_env(
    tmp_path: Path,
    *,
    bd_client: FakeBdClient | None = None,
    max_concurrent_runs: int = 4,
) -> tuple[TeamConfig, Any, HubClient, Path]:
    runbooks_dir = tmp_path / "runbooks"
    runbooks_dir.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "hub.db"
    app = create_app(
        db_path,
        HUB_TOKEN,
        bd_client=bd_client,
        agents_dir=AGENTS_DIR,
        teams_dir=TEAMS_DIR,
        runbooks_dir=runbooks_dir,
        max_concurrent_runs=max_concurrent_runs,
        start_scheduler=False,
    )
    client = HubClient("http://testserver", HUB_TOKEN, transport=SyncASGITransport(app))
    cfg = TeamConfig(
        hub_url="http://testserver",
        agents_dir=str(AGENTS_DIR),
        teams_dir=str(TEAMS_DIR),
        runbooks_dir=str(runbooks_dir),
        default_repo=str(REPO_ROOT),
        max_concurrent_runs=max_concurrent_runs,
    )
    return cfg, app, client, runbooks_dir


def test_builtin_runbooks_ship_valid_dags_and_gates() -> None:
    bdir = builtin_runbooks_dir()
    assert bdir.is_dir()
    loaded = list_runbooks(search_dirs=[], include_builtin=True)
    by_slug = {r.slug: r for r in loaded}
    assert {"bugfix", "audit-wave", "release"} <= set(by_slug.keys())

    for slug in ("bugfix", "audit-wave", "release"):
        rb = load_runbook(slug, search_dirs=[], include_builtin=True)
        assert rb.source == "builtin"
        assert [p.id for p in rb.phases] == ["plan", "build", "review", "verify"]
        gate_names = {g.name for g in rb.gates}
        assert {"review", "lint", "verify"} <= gate_names
        assert rb.exit_criteria
        ordered = topological_order_beads(rb.beads)
        assert len(ordered) == len(rb.beads)

    audit = by_slug["audit-wave"]
    assert audit.team == "review"
    synth = next(b for b in audit.beads if b.id == "synthesize")
    assert set(synth.depends_on) == {"audit-quality", "audit-security", "audit-tests"}


def test_runbook_validation_rejects_cycles_reserved_labels_and_nested_children_flatten() -> None:
    with pytest.raises(ValueError, match="cycle"):
        runbook_from_dict(
            {
                "slug": "cyclic",
                "name": "Cyclic",
                "team": "coding",
                "beads": [
                    {"id": "a", "title": "Step A", "depends_on": ["b"]},
                    {"id": "b", "title": "Step B", "depends_on": ["a"]},
                ],
            }
        )

    with pytest.raises(ValueError, match="reserved stage label"):
        runbook_from_dict(
            {
                "slug": "bad-lbl",
                "name": "Bad Label",
                "team": "coding",
                "beads": [
                    {"id": "a", "title": "Step A", "labels": ["stage:review"]},
                ],
            }
        )

    nested = runbook_from_dict(
        {
            "slug": "nested-tree",
            "name": "Nested Tree",
            "team": "coding",
            "beads": [
                {
                    "id": "parent-step",
                    "title": "Parent Step",
                    "children": [
                        {"id": "child-step", "title": "Child Step", "depends_on": ["parent-step"]},
                    ],
                }
            ],
        }
    )
    assert [b.id for b in nested.beads] == ["parent-step", "child-step"]
    assert nested.beads[1].parent == "parent-step"
    round_trip = parse_runbook_yaml(runbook_to_yaml(nested))
    assert round_trip.beads[1].parent == "parent-step"


def test_dry_run_preview_computes_slots_agents_machines_worktrees_without_mutating(
    tmp_path: Path,
) -> None:
    bd = FakeBdClient()
    cfg, _app, client, _rdir = _make_hub_env(tmp_path, bd_client=bd, max_concurrent_runs=2)
    try:
        # Occupy 1 of 2 hub temp run slots so audit-wave's 3 initial build items will not all fit at once.
        client.create_run_intent(
            bead_id="herdr-busy-1",
            agent="coder",
            machine="core:m1",
            terminal="core:m1/t1",
            is_temp=True,
        )
        rb = load_runbook("bugfix")
        preview = preview_runbook(
            rb,
            cfg=cfg,
            title="OAuth timeout",
            project="auth",
            repo=str(REPO_ROOT),
            machine="local",
            hub_client=client,
            hc_runner=lambda _args: {"machines": [{"id": "core:m1", "connected": True}]},
        )
        assert preview["epic"]["title"] == "Bugfix: OAuth timeout"
        assert "runbook:bugfix" in preview["epic"]["labels"]
        assert "project:auth" in preview["epic"]["labels"]
        assert preview["team"]["found"] is True
        assert preview["team"]["slug"] == "coding"
        assert preview["slots"]["hub_max_concurrent_runs"] == 2
        assert preview["slots"]["active_temp_runs"] == 1
        assert preview["slots"]["available_slots"] == 1
        assert preview["slots"]["initial_ready_count"] == 1
        assert preview["slots"]["will_queue_count"] == 0
        assert preview["worktrees"]["enabled"] is True
        assert preview["worktrees"]["estimated_count"] == 4
        assert preview["blockers"] == []
        assert any(a["slug"] == "coder" and a["found"] for a in preview["agents"])
        assert bd.issues == {}

        # CLI --dry-run does not mutate bd or hub
        res = launch_runbook(
            rb,
            cfg=cfg,
            bd_client=bd,
            hub_client=client,
            title="Dry run check",
            dry_run=True,
        )
        assert res["dry_run"] is True
        assert bd.issues == {}
        assert client.list_runbook_runs() == []
    finally:
        client.close()


def test_launch_runbook_creates_epic_dag_deps_and_wave_automation(tmp_path: Path) -> None:
    bd = FakeBdClient()
    cfg, _app, client, _rdir = _make_hub_env(tmp_path, bd_client=bd, max_concurrent_runs=4)
    try:
        rb = load_runbook("audit-wave")
        res = launch_runbook(
            rb,
            cfg=cfg,
            bd_client=bd,
            hub_client=client,
            title="Core audit",
            project="core",
            repo=str(REPO_ROOT),
            merge_into="main",
        )
        assert res["dry_run"] is False
        epic_id = res["epic_id"]
        assert epic_id in bd.issues
        assert bd.issues[epic_id]["issue_type"] == "epic"
        assert "runbook:audit-wave" in bd.issues[epic_id]["labels"]
        assert len(res["beads"]) == 6
        assert len(bd.dependencies) == 7

        # Verify synthesize depends on all 3 build track beads
        by_tpl = {b["template_id"]: b["bead_id"] for b in res["beads"]}
        synth_deps = {e["depends_on_id"] for e in bd.dependencies if e["issue_id"] == by_tpl["synthesize"]}
        assert synth_deps == {
            by_tpl["audit-quality"],
            by_tpl["audit-security"],
            by_tpl["audit-tests"],
        }

        # Wave automation created and linked to epic
        auto = res["automation"]
        assert auto is not None
        assert auto["kind"] == "wave"
        assert auto["epic_id"] == epic_id
        assert auto["merge_into"] == "main"

        # Runbook run logged in hub
        runs = client.list_runbook_runs(epic_id=epic_id)
        assert len(runs) == 1
        assert runs[0]["runbook_slug"] == "audit-wave"
        assert runs[0]["automation_id"] == auto["id"]

        # Progress strip computation across phases
        children = [bd.issues[b["bead_id"]] for b in res["beads"]]
        bd.issues[by_tpl["scope"]]["status"] = "closed"
        bd.issues[by_tpl["audit-quality"]]["status"] = "in_progress"
        bd.issues[by_tpl["audit-security"]]["labels"].append("stage:needs-human")
        progress = compute_runbook_progress(rb.phases, children)
        by_phase = {p["id"]: p for p in progress}
        assert by_phase["plan"]["status"] == "done"
        assert by_phase["build"]["status"] == "blocked"
        assert by_phase["review"]["status"] == "pending"
    finally:
        client.close()


def test_save_finished_epic_as_runbook_and_relaunch(tmp_path: Path) -> None:
    bd = FakeBdClient()
    cfg, _app, client, runbooks_dir = _make_hub_env(tmp_path, bd_client=bd)
    try:
        epic = bd.create_issue(
            title="Finished Auth Epic",
            issue_type="epic",
            description="Complete auth migration.",
            labels=["project:auth", "runbook:bugfix", "stage:review"],
        )
        s1 = bd.create_issue(
            title="Design auth schema",
            issue_type="task",
            parent_id=epic["id"],
            labels=["project:auth", "phase:plan", "agent:planner", "archived"],
            assignee="planner",
        )
        s2 = bd.create_issue(
            title="Implement auth handlers",
            issue_type="feature",
            parent_id=epic["id"],
            labels=["project:auth", "phase:build", "agent:coder", "gate:lint", "gate:verify", "stage:review"],
        )
        s3 = bd.create_issue(
            title="Review auth changes",
            issue_type="task",
            parent_id=s2["id"],
            labels=["project:auth", "phase:review", "agent:reviewer", "gate:review"],
        )
        bd.issues[s1["id"]]["status"] = "closed"
        bd.issues[s2["id"]]["status"] = "closed"
        bd.issues[s3["id"]]["status"] = "closed"
        bd.add_dependency(s2["id"], s1["id"], dep_type="blocks")
        bd.add_dependency(s3["id"], s2["id"], dep_type="blocks")

        saved = save_epic_as_runbook(
            epic["id"],
            "auth-migration",
            cfg=cfg,
            bd_client=bd,
            hub_client=client,
            team="coding",
            exit_criteria=["Auth tests pass", "Zero security blockers"],
        )
        yaml_path = runbooks_dir / "auth-migration.yaml"
        assert yaml_path.is_file()
        assert saved["hub_synced"] is True
        rb_data = saved["runbook"]
        assert rb_data["slug"] == "auth-migration"
        assert rb_data["team"] == "coding"
        assert len(rb_data["beads"]) == 3

        # Ephemeral/stage/project labels stripped, portable parent & depends_on preserved
        b_by_title = {b["title"]: b for b in rb_data["beads"]}
        assert "archived" not in b_by_title["Design auth schema"]["labels"]
        assert "stage:review" not in b_by_title["Implement auth handlers"]["labels"]
        assert b_by_title["Review auth changes"]["parent"] == b_by_title["Implement auth handlers"]["id"]
        assert b_by_title["Implement auth handlers"]["depends_on"] == [b_by_title["Design auth schema"]["id"]]

        # Relaunching saved template creates a fresh epic + tree
        reloaded = load_runbook("auth-migration", search_dirs=[runbooks_dir])
        relaunched = launch_runbook(
            reloaded,
            cfg=cfg,
            bd_client=bd,
            hub_client=client,
            title="V2",
            no_start=True,
        )
        assert relaunched["epic_id"] != epic["id"]
        assert len(relaunched["beads"]) == 3
    finally:
        client.close()


def test_hub_runbook_routes_snapshot_and_cli_commands(tmp_path: Path, capsys: Any) -> None:
    bd = FakeBdClient()
    cfg, _app, client, runbooks_dir = _make_hub_env(tmp_path, bd_client=bd)
    try:
        # Migration v29 applied
        conn = sqlite3.connect(tmp_path / "hub.db")
        try:
            ver = run_migrations(conn)
            assert ver == LATEST_SCHEMA_VERSION
            assert ver >= 29
        finally:
            conn.close()

        # Snapshot advertises runbooks feature & lists shipped templates
        snap = client.get_snapshot()
        assert "runbooks" in snap["features"]
        slugs = {r["slug"] for r in snap["runbooks"]}
        assert {"bugfix", "audit-wave", "release"} <= slugs

        # Built-in runbooks cannot be deleted via API (400)
        with pytest.raises(HubError) as exc_info:
            client.delete_runbook("bugfix")
        assert exc_info.value.status_code == 400

        # HTTP preview & launch
        prev = client.preview_runbook("release", {"title": "v1.0.0", "project": "core"})
        assert prev["epic"]["title"] == "Release: v1.0.0"
        launched = client.launch_runbook("release", {"title": "v1.0.0", "project": "core", "no_start": True})
        assert launched["epic_id"] in bd.issues
        assert len(client.list_runbook_runs(runbook_slug="release")) == 1

        # CLI from-epic, list, preview, sync, delete
        assert (
            cli.main(
                [
                    "runbooks",
                    "from-epic",
                    launched["epic_id"],
                    "custom-rel",
                    "--team",
                    "coding",
                    "--gates",
                    "lint,verify",
                    "--exit-criteria",
                    "Suite green|Docs updated",
                    "--json",
                ],
                cfg=cfg,
                hub_client=client,
                bd_client=bd,
            )
            == 0
        )
        from_epic_out = json.loads(capsys.readouterr().out)
        assert from_epic_out["runbook"]["slug"] == "custom-rel"

        assert cli.main(["runbooks", "list", "--json"], cfg=cfg, hub_client=client, bd_client=bd) == 0
        listed = json.loads(capsys.readouterr().out)
        assert any(r["slug"] == "custom-rel" for r in listed)

        # Delete local copy then sync back from hub
        (runbooks_dir / "custom-rel.yaml").unlink()
        assert cli.main(["runbooks", "sync", "--json"], cfg=cfg, hub_client=client, bd_client=bd) == 0
        sync_out = json.loads(capsys.readouterr().out)
        assert "custom-rel" in sync_out["synced"]
        assert (runbooks_dir / "custom-rel.yaml").is_file()

        assert cli.main(["runbooks", "delete", "custom-rel", "--json"], cfg=cfg, hub_client=client, bd_client=bd) == 0
        del_out = json.loads(capsys.readouterr().out)
        assert del_out["deleted"] is True
        assert not (runbooks_dir / "custom-rel.yaml").exists()
    finally:
        client.close()


def test_hub_put_runbook_updates_persists_and_enforces_validation(tmp_path: Path) -> None:
    bd = FakeBdClient()
    _cfg, _app, client, runbooks_dir = _make_hub_env(tmp_path, bd_client=bd)
    try:
        initial = {
            "slug": "custom-edit",
            "name": "Initial Name",
            "description": "Initial description",
            "team": "coding",
            "project": "core",
            "launch_mode": "wave",
            "merge_into": "main",
            "auto_merge": False,
            "max_concurrent_runs": 2,
            "gates": [{"name": "lint", "kind": "lint", "required": True}],
            "exit_criteria": ["Unit tests pass"],
            "beads": [
                {"id": "step-1", "title": "First step", "phase": "build", "agent": "coder"},
            ],
        }
        created = client.save_runbook(initial)
        assert created["slug"] == "custom-edit"
        assert created["name"] == "Initial Name"

        # Unknown slug -> 404
        with pytest.raises(HubError) as not_found:
            client.update_runbook("missing-runbook", initial)
        assert not_found.value.status_code == 404

        # Slug change in payload -> 400
        with pytest.raises(HubError) as slug_mismatch:
            client.update_runbook("custom-edit", {**initial, "slug": "renamed-slug"})
        assert slug_mismatch.value.status_code == 400

        with pytest.raises(HubError) as slug_empty:
            client.update_runbook("custom-edit", {**initial, "slug": ""})
        assert slug_empty.value.status_code == 400

        # Invalid payloads (empty name, empty beads, bad cycle) -> 400
        with pytest.raises(HubError) as bad_name:
            client.update_runbook("custom-edit", {**initial, "name": ""})
        assert bad_name.value.status_code == 400

        with pytest.raises(HubError) as bad_beads:
            client.update_runbook("custom-edit", {**initial, "beads": []})
        assert bad_beads.value.status_code == 400

        with pytest.raises(HubError) as bad_cycle:
            client.update_runbook(
                "custom-edit",
                {
                    **initial,
                    "beads": [
                        {"id": "a", "title": "A", "depends_on": ["b"]},
                        {"id": "b", "title": "B", "depends_on": ["a"]},
                    ],
                },
            )
        assert bad_cycle.value.status_code == 400

        # Valid update persists across response, GET, snapshot, and disk YAML
        updated_payload = {
            "name": "Updated Runbook Name",
            "description": "Updated description",
            "team": "review",
            "project": "ops",
            "repo": str(REPO_ROOT),
            "default_machine": "local",
            "launch_mode": "lead",
            "merge_into": "develop",
            "auto_merge": True,
            "max_concurrent_runs": 4,
            "gates": [
                {"name": "review", "kind": "review", "required": True},
                {"name": "verify", "kind": "verify", "required": True},
            ],
            "exit_criteria": ["All gates green", "Docs updated"],
            "beads": [
                {"id": "step-1", "title": "Updated step 1", "phase": "plan", "agent": "planner"},
                {
                    "id": "step-2",
                    "title": "New step 2",
                    "phase": "review",
                    "agent": "reviewer",
                    "depends_on": ["step-1"],
                },
            ],
        }
        updated = client.update_runbook("custom-edit", updated_payload)
        assert updated["slug"] == "custom-edit"
        assert updated["name"] == "Updated Runbook Name"
        assert updated["description"] == "Updated description"
        assert updated["team"] == "review"
        assert updated["launch_mode"] == "lead"
        assert updated["merge_into"] == "develop"
        assert updated["auto_merge"] is True
        assert updated["max_concurrent_runs"] == 4
        assert len(updated["beads"]) == 2
        assert "Updated Runbook Name" in updated["yaml"]

        fetched = client.get_runbook("custom-edit")
        assert fetched["name"] == "Updated Runbook Name"
        assert fetched["team"] == "review"
        assert [b["id"] for b in fetched["beads"]] == ["step-1", "step-2"]

        snap = client.get_snapshot()
        snap_item = next(r for r in snap["runbooks"] if r["slug"] == "custom-edit")
        assert snap_item["name"] == "Updated Runbook Name"
        assert snap_item["exit_criteria"] == ["All gates green", "Docs updated"]

        reloaded = load_runbook("custom-edit", search_dirs=[runbooks_dir], include_builtin=False)
        assert reloaded.name == "Updated Runbook Name"
        assert reloaded.launch_mode == "lead"
        assert len(reloaded.beads) == 2
    finally:
        client.close()
