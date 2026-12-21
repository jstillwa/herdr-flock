"""Regression tests for INV-CLI-15: C-120, C-121, C-122, C-124, C-126, C-128."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from typing import Any

import pytest

from herdr_team._copilot_triage import execute_triage_action
from herdr_team._memory_upkeep import run_memory_upkeep_pass
from herdr_team._memory_upkeep_apply import apply_memory_upkeep_item
from herdr_team._repo_knowledge_md import detect_contradiction
from herdr_team.core.errors import ConflictError
from herdr_team.hub.store_core import HubStore
from herdr_team.hub_client import HubClient, HubError
from herdr_team.hub_server import create_app
from herdr_team.repo_knowledge import (
    execute_held_repo_knowledge_apply,
    preflight_held_repo_knowledge_proposal,
    process_repo_knowledge_at_complete,
)
from tests._asgi import SyncASGITransport
from tests._spawn_fixtures import FakeBeadsClient

HUB_TOKEN = "w1-cli-2-test-token"
CORE_ID = "55555555555555555555555555555555"
CORE_LOCAL = f"core:{CORE_ID}"


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"git {' '.join(args)} failed: {proc.stderr or proc.stdout}"
    return proc.stdout.strip()


def _init_git_repo(repo_dir: Path, *, branch: str = "main") -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", branch], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_dir, check=True, capture_output=True)
    (repo_dir / "PROJECT_AGENTS.md").write_text(
        "# Project Index\n\n| Document | Purpose |\n| --- | --- |\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "PROJECT_AGENTS.md"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)


class _OwnerTrackingBd:
    def __init__(self, issues: dict[str, dict[str, Any]] | None = None) -> None:
        self.issues: dict[str, dict[str, Any]] = dict(issues or {})
        self.release_calls: list[tuple[str, str | None, bool]] = []
        self.updated: list[tuple[str, dict[str, Any]]] = []
        self.labels_added: list[tuple[str, str]] = []
        self.labels_removed: list[tuple[str, str]] = []
        self.comments: list[tuple[str, str]] = []

    def get_issue(self, issue_id: str) -> dict[str, Any]:
        return dict(self.issues[issue_id])

    def release_issue(
        self,
        issue_id: str,
        *,
        expected_assignee: str | None = None,
        force: bool = False,
    ) -> None:
        self.release_calls.append((issue_id, expected_assignee, force))
        issue = self.issues.get(issue_id)
        if issue is None:
            return
        cur = issue.get("assignee")
        if expected_assignee is not None and cur != expected_assignee and not force:
            raise RuntimeError(f"assignee_mismatch: expected={expected_assignee} actual={cur}")
        issue["assignee"] = ""

    def remove_label(self, issue_id: str, label: str) -> None:
        self.labels_removed.append((issue_id, label))

    def add_label(self, issue_id: str, label: str) -> None:
        self.labels_added.append((issue_id, label))

    def update_issue(self, issue_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        self.updated.append((issue_id, dict(patch)))
        self.issues[issue_id].update(patch)
        return dict(self.issues[issue_id])

    def add_comment(self, issue_id: str, text: str) -> None:
        self.comments.append((issue_id, text))


# ---------------------------------------------------------------------------
# C-120: CAS on agent_state.upsert_agent_state and role memory upkeep apply
# ---------------------------------------------------------------------------


def test_c120_upsert_agent_state_cas_and_upkeep_conflict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo-c120"
    _init_git_repo(repo)
    app = create_app(
        db_path=tmp_path / "c120.db",
        hub_token=HUB_TOKEN,
        hub_machine=CORE_LOCAL,
        start_scheduler=False,
    )
    store: HubStore = app.state.store
    try:
        # CAS rejects non-empty expectation when row does not yet exist.
        with pytest.raises(ConflictError, match="role_memory_modified_since_proposal"):
            store.upsert_agent_state("coder", scope="global", memory_md="new", expected_memory_md="old")

        # CAS succeeds when row does not exist and expectation is "".
        created = store.upsert_agent_state("coder", scope="global", memory_md="v1\n", expected_memory_md="")
        assert created["memory_md"] == "v1\n"

        # CAS rejects stale expectation and preserves current value.
        with pytest.raises(ConflictError, match="role_memory_modified_since_proposal"):
            store.upsert_agent_state("coder", scope="global", memory_md="stale", expected_memory_md="")
        assert store.get_agent_state("coder")["memory_md"] == "v1\n"

        # Upkeep proposal created against v1; concurrent edit writes v2 before approval.
        store.upsert_agent_state("coder", scope="global", memory_md="- Rule A.\n- Rule A.\n")
        monkeypatch.setattr("herdr_team.shepherd_copilot._try_copilot_llm_json", lambda *a, **kw: None)
        upkeep = run_memory_upkeep_pass(store, repo=str(repo), no_llm=True)
        pid = upkeep["proposal"]["id"]
        store.upsert_agent_state("coder", scope="global", memory_md="- Newer manual rule.\n")

        promo_calls: list[dict[str, Any]] = []
        monkeypatch.setattr(
            "herdr_team._memory_upkeep_apply.promote_project_knowledge",
            lambda p, **kw: promo_calls.append(dict(p)) or {"status": "committed"},
        )
        st, out = apply_memory_upkeep_item(store, pid, item_type="role", key="coder", action="apply")
        assert st == "failed"
        assert "role_memory_modified_since_proposal" in out["detail"]
        assert out["item"]["status"] == "failed"
        assert promo_calls == []
        assert store.get_agent_state("coder")["memory_md"] == "- Newer manual rule.\n"

        # Race after pre-check: edit happens inside promote_project_knowledge before upsert_agent_state.
        store.upsert_agent_state("reviewer", scope="global", memory_md="- Check tests.\n- Check tests.\n")
        upkeep2 = run_memory_upkeep_pass(store, repo=str(repo), no_llm=True)
        pid2 = upkeep2["proposal"]["id"]

        def racing_promote(*args: Any, **kwargs: Any) -> dict[str, Any]:
            del args, kwargs
            store.upsert_agent_state("reviewer", scope="global", memory_md="- Concurrent winner.\n")
            return {"status": "committed"}

        monkeypatch.setattr("herdr_team._memory_upkeep_apply.promote_project_knowledge", racing_promote)
        # Attach a promotion so racing_promote fires during apply.
        forged = store.create_copilot_proposal(
            kind="memory_upkeep",
            title="Race test",
            summary="race",
            recommended_action="review_upkeep",
            payload={
                "project": "",
                "repo": str(repo),
                "allowed_repos": [str(repo)],
                "roles": [
                    {
                        "agent": "reviewer",
                        "status": "pending",
                        "original_md": "- Check tests.\n- Check tests.\n",
                        "proposed_md": "- Check tests.",
                        "project_promotions": [
                            {
                                "repo": str(repo),
                                "target_path": ".agent/project/REF/REF-Race.md",
                                "section": "Rules",
                                "content": "- raced",
                            }
                        ],
                    }
                ],
                "doc_rewrites": [],
            },
            agent="shepherd",
        )
        st2, out2 = apply_memory_upkeep_item(store, forged["id"], item_type="role", key="reviewer", action="apply")
        assert st2 == "failed"
        assert "role_memory_modified_since_proposal" in out2["detail"]
        assert store.get_agent_state("reviewer")["memory_md"] == "- Concurrent winner.\n"
        assert pid2 != forged["id"]
    finally:
        store.close()


# ---------------------------------------------------------------------------
# C-121: Promote before stripping role memory; held promotions stay held
# ---------------------------------------------------------------------------


def test_c121_held_promotions_do_not_strip_role_memory_and_allow_retry_or_skip(tmp_path: Path) -> None:
    repo_a = tmp_path / "repo-a"
    repo_b = tmp_path / "repo-b"
    _init_git_repo(repo_a, branch="main")
    _init_git_repo(repo_b, branch="main")
    # Make repo_b dirty so its promotion is held.
    dirty_file = repo_b / "wip.txt"
    dirty_file.write_text("dirty\n", encoding="utf-8")

    app = create_app(
        db_path=tmp_path / "c121.db",
        hub_token=HUB_TOKEN,
        hub_machine=CORE_LOCAL,
        start_scheduler=False,
    )
    store: HubStore = app.state.store
    try:
        orig_md = "- Keep functions small.\n- Repo A rule.\n- Repo B rule.\n"
        stripped_md = "- Keep functions small.\n"
        store.upsert_agent_state("coder", scope="global", memory_md=orig_md)
        prop = store.create_copilot_proposal(
            kind="memory_upkeep",
            title="Upkeep promote",
            summary="promote",
            recommended_action="review_upkeep",
            payload={
                "project": "alpha",
                "repo": str(repo_a),
                "allowed_repos": [str(repo_a), str(repo_b)],
                "roles": [
                    {
                        "agent": "coder",
                        "status": "pending",
                        "original_md": orig_md,
                        "proposed_md": stripped_md,
                        "project_promotions": [
                            {
                                "repo": str(repo_a),
                                "target_path": ".agent/project/REF/REF-A.md",
                                "section": "Rules",
                                "content": "- Repo A rule.",
                                "summary": "promote A",
                            },
                            {
                                "repo": str(repo_b),
                                "target_path": ".agent/project/REF/REF-B.md",
                                "section": "Rules",
                                "content": "- Repo B rule.",
                                "summary": "promote B",
                            },
                        ],
                    }
                ],
                "doc_rewrites": [],
            },
            project="alpha",
            agent="shepherd",
        )

        # First attempt: repo_b is dirty -> item stays held, proposal stays pending, role memory untouched!
        st, out = apply_memory_upkeep_item(store, prop["id"], item_type="role", key="coder", action="apply")
        assert st == "ok"
        assert out["item"]["status"] == "held"
        assert out["proposal"]["status"] == "pending"
        assert store.get_agent_state("coder")["memory_md"] == orig_md
        statuses = [p["status"] for p in out["item"]["promotion_results"]]
        assert statuses == ["committed", "held"]
        assert out["item"]["promotion_results"][1]["reason"] == "dirty_working_tree"
        assert "promotion_held:" in out["item"]["error"]

        # Clean repo_b and retry -> repo_a is unchanged, repo_b commits, role memory now stripped & item applied!
        dirty_file.unlink()
        st2, out2 = apply_memory_upkeep_item(store, prop["id"], item_type="role", key="coder", action="apply")
        assert st2 == "ok"
        assert out2["item"]["status"] == "applied"
        assert out2["proposal"]["status"] == "approved"
        assert [p["status"] for p in out2["item"]["promotion_results"]] == ["unchanged", "committed"]
        assert store.get_agent_state("coder")["memory_md"] == stripped_md

        # Non-main branch holds promotion; skipping a held item resolves the proposal as dismissed.
        _git(repo_b, "checkout", "-b", "feature/other")
        orig_rev = "- Verify edge cases.\n- Repo B check.\n"
        store.upsert_agent_state("reviewer", scope="global", memory_md=orig_rev)
        prop2 = store.create_copilot_proposal(
            kind="memory_upkeep",
            title="Upkeep branch",
            summary="branch hold",
            recommended_action="review_upkeep",
            payload={
                "project": "alpha",
                "repo": str(repo_b),
                "allowed_repos": [str(repo_b)],
                "roles": [
                    {
                        "agent": "reviewer",
                        "status": "pending",
                        "original_md": orig_rev,
                        "proposed_md": "- Verify edge cases.\n",
                        "project_promotions": [
                            {
                                "repo": str(repo_b),
                                "target_path": ".agent/project/REF/REF-B2.md",
                                "section": "Rules",
                                "content": "- Repo B check.",
                                "summary": "promote B2",
                            }
                        ],
                    }
                ],
                "doc_rewrites": [],
            },
            project="alpha",
            agent="shepherd",
        )
        st3, out3 = apply_memory_upkeep_item(store, prop2["id"], item_type="role", key="reviewer", action="apply")
        assert st3 == "ok"
        assert out3["item"]["status"] == "held"
        assert out3["item"]["promotion_results"][0]["reason"] == "not_on_integration_branch"
        assert store.get_agent_state("reviewer")["memory_md"] == orig_rev

        st4, out4 = apply_memory_upkeep_item(store, prop2["id"], item_type="role", key="reviewer", action="skip")
        assert st4 == "ok"
        assert out4["item"]["status"] == "skipped"
        assert out4["proposal"]["status"] == "dismissed"
    finally:
        store.close()


# ---------------------------------------------------------------------------
# C-122: Content-addressed doc IDs & supersede (not overwrite) pending upkeep
# ---------------------------------------------------------------------------


def test_c122_content_addressed_doc_ids_and_superseded_upkeep_proposals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("herdr_team.shepherd_copilot._try_copilot_llm_json", lambda *a, **kw: None)
    repo = tmp_path / "repo-c122"
    _init_git_repo(repo)
    doc_a = repo / ".agent" / "project" / "REF" / "REF-A.md"
    doc_b = repo / ".agent" / "project" / "REF" / "REF-B.md"
    doc_a.parent.mkdir(parents=True, exist_ok=True)
    doc_a.write_text("# Doc A\n\n- Previously used alpha (2026-10-01).\n", encoding="utf-8")
    _git(repo, "add", ".agent/project/REF/REF-A.md")
    _git(repo, "commit", "-m", "add doc A")

    app = create_app(
        db_path=tmp_path / "c122.db",
        hub_token=HUB_TOKEN,
        hub_machine=CORE_LOCAL,
        start_scheduler=False,
    )
    store: HubStore = app.state.store
    try:
        # Pass 1 flags doc A.
        pass1 = run_memory_upkeep_pass(store, project="alpha", repo=str(repo), no_llm=True)
        p1 = pass1["proposal"]
        d1 = pass1["doc_rewrites"][0]
        expected_id = (
            "doc-"
            + hashlib.sha256(
                f"{repo.resolve()}\0{d1['path']}\0{d1['original_md']}\0{d1['proposed_md']}".encode()
            ).hexdigest()[:12]
        )
        assert d1["id"] == expected_id
        assert d1["id"] != "doc-1"

        # Pass 2 removes doc A's historical line and adds doc B -> supersedes pass 1 without mutating p1.
        doc_a.write_text("# Doc A\n\n- Use alpha.\n", encoding="utf-8")
        doc_b.write_text("# Doc B\n\n- Formerly used beta (2026-10-02).\n", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "replace with doc B")

        pass2 = run_memory_upkeep_pass(store, project="alpha", repo=str(repo), no_llm=True)
        p2 = pass2["proposal"]
        d2 = pass2["doc_rewrites"][0]
        assert p2["id"] != p1["id"]
        assert d2["id"] != d1["id"]
        assert d2["path"] == ".agent/project/REF/REF-B.md"

        reloaded_p1 = store.get_copilot_proposal(p1["id"])
        assert reloaded_p1 is not None
        assert reloaded_p1["status"] == "dismissed"
        assert f"superseded by {p2['id']}" in reloaded_p1["decision_note"]
        assert reloaded_p1["payload"]["doc_rewrites"][0]["path"] == ".agent/project/REF/REF-A.md"

        # Only p2 is pending.
        pending = store.list_copilot_proposals(kind="memory_upkeep", status="pending", project="alpha")
        assert [p["id"] for p in pending] == [p2["id"]]

        # Stale approval of p1 is rejected with not_pending.
        st_old, _ = apply_memory_upkeep_item(store, p1["id"], item_type="doc", key=d1["id"], action="apply")
        assert st_old == "not_pending"

        # Stale doc A key against p2 is rejected with not_found; doc B untouched!
        st_key, out_key = apply_memory_upkeep_item(store, p2["id"], item_type="doc", key=d1["id"], action="apply")
        assert st_key == "not_found"
        assert out_key["detail"] == "item_not_found"
        assert "Formerly used beta" in doc_b.read_text(encoding="utf-8")
    finally:
        store.close()


# ---------------------------------------------------------------------------
# C-124: Held repo_knowledge CAS via base_sha256
# ---------------------------------------------------------------------------


def test_c124_held_repo_knowledge_base_sha256_cas_blocks_stale_apply(tmp_path: Path) -> None:
    repo = tmp_path / "repo-c124"
    _init_git_repo(repo)
    doc_rel = ".agent/project/REF/REF-Rules.md"
    doc_path = repo / doc_rel
    doc_path.parent.mkdir(parents=True, exist_ok=True)
    initial_md = "# Rules\n\n## Caching\n\n- TTL is 60s.\n"
    doc_path.write_text(initial_md, encoding="utf-8")
    _git(repo, "add", doc_rel)
    _git(repo, "commit", "-m", "seed rules")

    bd = FakeBeadsClient()
    bd.issues["bd-c124"] = {
        "id": "bd-c124",
        "title": "Update cache",
        "status": "in_progress",
        "labels": [],
        "comments": [],
    }
    app = create_app(
        db_path=tmp_path / "c124.db",
        hub_token=HUB_TOKEN,
        hub_machine="local",
        bd_client=bd,
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            res = process_repo_knowledge_at_complete(
                spec={
                    "path": doc_rel,
                    "section": "Caching",
                    "summary": "change TTL to 120s",
                    "purpose": "Caching rules",
                    "markdown": "- TTL is 120s.\n",
                },
                bead_id="bd-c124",
                target_run={"id": "r1", "repo": str(repo), "machine": "local"},
                agent_name="coder",
                project="alpha",
                hub_client=hub,
                bd_client=bd,
            )
            assert res["status"] == "held"
            prop = res["proposal"]
            assert prop["payload"]["base_sha256"] == hashlib.sha256(initial_md.encode("utf-8")).hexdigest()

            # Unrelated commit on main does NOT block approval.
            (repo / "notes.txt").write_text("unrelated\n", encoding="utf-8")
            _git(repo, "add", "notes.txt")
            _git(repo, "commit", "-m", "unrelated change")
            ok_rel, prepared = preflight_held_repo_knowledge_proposal(prop)
            assert ok_rel is True

            # Concurrent commit modifies target doc on main -> approval fails closed!
            newer_md = "# Rules\n\n## Caching\n\n- TTL is 300s (post-review).\n"
            doc_path.write_text(newer_md, encoding="utf-8")
            _git(repo, "add", doc_rel)
            _git(repo, "commit", "-m", "post-review update")

            with pytest.raises(HubError) as exc_info:
                hub.approve_copilot_proposal(prop["id"])
            assert exc_info.value.status_code == 502
            assert "doc_modified_since_proposal" in str(exc_info.value)
            assert doc_path.read_text(encoding="utf-8") == newer_md

            # Direct race between preflight and execute also raises instead of overwriting.
            with pytest.raises(ValueError, match="doc_modified_since_proposal"):
                execute_held_repo_knowledge_apply(prop, prepared)
            assert doc_path.read_text(encoding="utf-8") == newer_md

            # repo_unavailable proposal (base_sha256=None) fails closed if target doc now has conflicting content.
            unavail_prop = hub.create_copilot_proposal(
                kind="repo_knowledge",
                title="Unavail apply",
                summary="held offline",
                recommended_action="apply_repo_knowledge",
                payload={
                    "path": doc_rel,
                    "section": "Caching",
                    "summary": "overwrite offline",
                    "purpose": "Caching rules",
                    "markdown": "- TTL is 10s.\n",
                    "repo": str(repo),
                    "machine": "local",
                    "reason": "repo_unavailable",
                    "is_new_doc": True,
                    "base_sha256": None,
                },
                project="alpha",
                bead_id="bd-c124",
            )
            ok_u, err_u = preflight_held_repo_knowledge_proposal(unavail_prop)
            assert ok_u is False
            assert err_u["reason"] == "doc_modified_since_proposal"
    finally:
        app.state.store.close()


# ---------------------------------------------------------------------------
# C-126: Whitespace-preserving contradiction diff
# ---------------------------------------------------------------------------


def test_c126_detect_contradiction_preserves_indentation_and_blank_lines() -> None:
    old_py = "# Example\n\n```python\nif ready:\n    run()\n```\n"
    new_py = "# Example\n\n```python\nif ready:\n  run()\n```\n"
    is_contra, removed, added = detect_contradiction(old_py, new_py)
    assert is_contra is True
    assert removed == ["    run()"]
    assert added == ["  run()"]

    old_yaml = "```yaml\na:\n  b: 1\n```\n"
    new_yaml = "```yaml\na:\n    b: 1\n```\n"
    is_contra_y, rem_y, add_y = detect_contradiction(old_yaml, new_yaml)
    assert is_contra_y is True
    assert rem_y == ["  b: 1"]
    assert add_y == ["    b: 1"]

    old_list = "- parent\n  - child\n"
    new_list = "- parent\n- child\n"
    is_contra_l, rem_l, add_l = detect_contradiction(old_list, new_list)
    assert is_contra_l is True
    assert rem_l == ["  - child"]
    assert add_l == ["- child"]

    # Pure addition is not a contradiction, and CRLF vs LF matches cleanly.
    is_contra_crlf, rem_crlf, add_crlf = detect_contradiction(
        "# Rules\r\n\r\n- Keep.\r\n",
        "# Rules\n\n- Keep.\n- Added.\n",
    )
    assert is_contra_crlf is False
    assert rem_crlf == []
    assert add_crlf == ["- Added."]


# ---------------------------------------------------------------------------
# C-128: Owner-guarded triage lease and issue release
# ---------------------------------------------------------------------------


def test_c128_triage_never_breaks_newer_worker_lease_or_uses_force_release(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "c128.db",
        hub_token=HUB_TOKEN,
        hub_machine=CORE_LOCAL,
        start_scheduler=False,
    )
    store: HubStore = app.state.store
    try:
        # 1. Active lease owned by r2 blocks stale triage retry & reassign for r1.
        _, r1 = store.create_run_intent(
            bead_id="bd-c128",
            agent="coder",
            machine=CORE_LOCAL,
            project="alpha",
            terminal=f"{CORE_LOCAL}/t1",
        )
        store.update_run(r1["id"], {"status": "exited_unreported"})
        _, r2 = store.create_run_intent(
            bead_id="bd-c128",
            agent="reviewer",
            machine=CORE_LOCAL,
            project="alpha",
            terminal=f"{CORE_LOCAL}/t2",
        )
        store.update_run(r2["id"], {"status": "running"})
        code, _ = store.acquire_bead_lease("bd-c128", agent="reviewer", run_id=r2["id"], machine=CORE_LOCAL)
        assert code == 200

        bd = _OwnerTrackingBd({"bd-c128": {"id": "bd-c128", "assignee": "reviewer", "labels": []}})
        dispatches: list[list[str]] = []
        existing = {"project": "alpha", "agent": "coder", "run_id": r1["id"]}
        payload = {"run_id": r1["id"], "agent": "coder", "machine": CORE_LOCAL, "repo": str(tmp_path)}

        with pytest.raises(ConflictError, match="bead_lease_owned_by_other_run"):
            execute_triage_action(
                store,
                existing,
                payload,
                eff_action="retry",
                bead_id="bd-c128",
                eff_target_agent="",
                subtasks=None,
                bd_client=bd,
                hc_runner=None,
                hc_sender=None,
                team_cli_runner=lambda argv: dispatches.append(list(argv)) or {"ok": True},
                hub_machine=CORE_LOCAL,
                identity_ctx=None,
            )
        assert dispatches == []
        lease_after = store.get_bead_lease("bd-c128")
        assert lease_after is not None and lease_after["status"] == "active" and lease_after["run_id"] == r2["id"]

        with pytest.raises(ConflictError, match="bead_lease_owned_by_other_run"):
            execute_triage_action(
                store,
                existing,
                payload,
                eff_action="reassign",
                bead_id="bd-c128",
                eff_target_agent="planner",
                subtasks=None,
                bd_client=bd,
                hc_runner=None,
                hc_sender=None,
                team_cli_runner=None,
                hub_machine=CORE_LOCAL,
                identity_ctx=None,
            )
        assert bd.release_calls == []
        assert bd.updated == []

        # 2. Active run r2 without lease row still blocks stale triage for r1.
        store.release_bead_lease("bd-c128", run_id=r2["id"], reason="test_clear")
        with pytest.raises(ConflictError, match="bead_has_active_run"):
            execute_triage_action(
                store,
                existing,
                payload,
                eff_action="reassign",
                bead_id="bd-c128",
                eff_target_agent="planner",
                subtasks=None,
                bd_client=bd,
                hc_runner=None,
                hc_sender=None,
                team_cli_runner=None,
                hub_machine=CORE_LOCAL,
                identity_ctx=None,
            )
        assert bd.release_calls == []

        # 3. Legitimate reassign for r1 passes run_id on lease release and expected_assignee/force=False to bd.
        store.update_run(r2["id"], {"status": "aborted"})
        code2, _ = store.acquire_bead_lease("bd-c128", agent="coder", run_id=r1["id"], machine=CORE_LOCAL)
        assert code2 == 200
        bd.issues["bd-c128"]["assignee"] = "coder"
        res = execute_triage_action(
            store,
            existing,
            payload,
            eff_action="reassign",
            bead_id="bd-c128",
            eff_target_agent="planner",
            subtasks=None,
            bd_client=bd,
            hc_runner=None,
            hc_sender=None,
            team_cli_runner=None,
            hub_machine=CORE_LOCAL,
            identity_ctx=None,
        )
        assert res["target_agent"] == "planner"
        assert bd.release_calls == [("bd-c128", "coder", False)]
        rel_lease = store.get_bead_lease("bd-c128")
        assert rel_lease is not None and rel_lease["status"] == "released"

        # 4. Race between owner check and release_bead_lease fails closed without releasing r2.
        code3, _ = store.acquire_bead_lease("bd-c128", agent="coder", run_id=r1["id"], machine=CORE_LOCAL)
        assert code3 == 200
        orig_release = store.release_bead_lease
        seen_run_ids: list[str] = []

        def racing_release(bead_id: str, *, run_id: str = "", **kw: Any) -> dict[str, Any] | None:
            seen_run_ids.append(run_id)
            orig_release(bead_id, run_id=r1["id"], reason="superseded")
            store.acquire_bead_lease(bead_id, agent="reviewer", run_id=r2["id"], machine=CORE_LOCAL)
            return orig_release(bead_id, run_id=run_id, **kw)

        store.release_bead_lease = racing_release  # type: ignore[method-assign]
        with pytest.raises(ConflictError, match="bead_lease_owned_by_other_run"):
            execute_triage_action(
                store,
                existing,
                payload,
                eff_action="retry",
                bead_id="bd-c128",
                eff_target_agent="",
                subtasks=None,
                bd_client=bd,
                hc_runner=None,
                hc_sender=None,
                team_cli_runner=lambda argv: dispatches.append(list(argv)) or {"ok": True},
                hub_machine=CORE_LOCAL,
                identity_ctx=None,
            )
        assert seen_run_ids == [r1["id"]]
        assert dispatches == []
        final_lease = store.get_bead_lease("bd-c128")
        assert final_lease is not None and final_lease["status"] == "active" and final_lease["run_id"] == r2["id"]
    finally:
        store.close()


def test_c128_empty_expected_run_id_and_empty_old_agent_fail_closed(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "c128_empty.db",
        hub_token=HUB_TOKEN,
        hub_machine=CORE_LOCAL,
        start_scheduler=False,
    )
    store: HubStore = app.state.store
    try:
        bd = _OwnerTrackingBd({"bd-e": {"id": "bd-e", "assignee": "reviewer", "labels": []}})
        empty_existing = {"project": "alpha", "agent": "", "run_id": ""}
        empty_payload = {"run_id": "", "agent": "", "machine": CORE_LOCAL, "repo": str(tmp_path)}
        release_calls: list[tuple[str, str]] = []
        orig_release = store.release_bead_lease

        def spy_release(bead_id: str, *, run_id: str = "", **kw: Any) -> dict[str, Any] | None:
            release_calls.append((bead_id, run_id))
            return orig_release(bead_id, run_id=run_id, **kw)

        store.release_bead_lease = spy_release  # type: ignore[method-assign]

        # 1. Empty expected_run_id rejects active lease even when lease.run_id is "".
        code, _ = store.acquire_bead_lease("bd-e", agent="reviewer", run_id="", machine=CORE_LOCAL)
        assert code == 200
        with pytest.raises(ConflictError, match="bead_lease_owned_by_other_run"):
            execute_triage_action(
                store,
                empty_existing,
                empty_payload,
                eff_action="retry",
                bead_id="bd-e",
                eff_target_agent="",
                subtasks=None,
                bd_client=bd,
                hc_runner=None,
                hc_sender=None,
                team_cli_runner=None,
                hub_machine=CORE_LOCAL,
                identity_ctx=None,
            )
        assert release_calls == []
        lease_now = store.get_bead_lease("bd-e")
        assert lease_now is not None and lease_now["status"] == "active"

        # 2. Empty expected_run_id never calls wildcard release_bead_lease even when no lease exists.
        orig_release("bd-e", run_id="", reason="test_clear")
        bd.issues["bd-e"]["assignee"] = ""
        res = execute_triage_action(
            store,
            empty_existing,
            empty_payload,
            eff_action="retry",
            bead_id="bd-e",
            eff_target_agent="",
            subtasks=None,
            bd_client=bd,
            hc_runner=None,
            hc_sender=None,
            team_cli_runner=None,
            hub_machine=CORE_LOCAL,
            identity_ctx=None,
        )
        assert res["action"] == "retry"
        assert release_calls == []

        # 3. Empty old_agent refuses to reassign a bead assigned to a live Beads owner.
        bd.issues["bd-e"]["assignee"] = "reviewer"
        with pytest.raises(ConflictError, match="bead_assigned_to_other_agent"):
            execute_triage_action(
                store,
                empty_existing,
                empty_payload,
                eff_action="reassign",
                bead_id="bd-e",
                eff_target_agent="planner",
                subtasks=None,
                bd_client=bd,
                hc_runner=None,
                hc_sender=None,
                team_cli_runner=None,
                hub_machine=CORE_LOCAL,
                identity_ctx=None,
            )
        assert bd.release_calls == []
        assert bd.updated == []
        assert release_calls == []

        # 4. Non-empty old_agent mismatches live Beads assignee before releasing run's lease.
        _, r1 = store.create_run_intent(
            bead_id="bd-e",
            agent="coder",
            machine=CORE_LOCAL,
            project="alpha",
            terminal=f"{CORE_LOCAL}/t1",
        )
        store.update_run(r1["id"], {"status": "exited_unreported"})
        code2, _ = store.acquire_bead_lease("bd-e", agent="coder", run_id=r1["id"], machine=CORE_LOCAL)
        assert code2 == 200
        with pytest.raises(ConflictError, match="bead_assigned_to_other_agent"):
            execute_triage_action(
                store,
                {"project": "alpha", "agent": "coder", "run_id": r1["id"]},
                {"run_id": r1["id"], "agent": "coder", "machine": CORE_LOCAL, "repo": str(tmp_path)},
                eff_action="reassign",
                bead_id="bd-e",
                eff_target_agent="planner",
                subtasks=None,
                bd_client=bd,
                hc_runner=None,
                hc_sender=None,
                team_cli_runner=None,
                hub_machine=CORE_LOCAL,
                identity_ctx=None,
            )
        assert release_calls == []
        assert bd.release_calls == []
        assert bd.updated == []
        still_held = store.get_bead_lease("bd-e")
        assert still_held is not None and still_held["status"] == "active" and still_held["run_id"] == r1["id"]
    finally:
        store.close()
