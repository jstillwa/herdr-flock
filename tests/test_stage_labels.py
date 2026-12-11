"""Regression tests for namespaced stage labels, `team beads move`, cleanup, and migration."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from herdr_team.beads import BeadsError
from herdr_team.commands._common import (
    LEGACY_STAGE_LABELS,
    STAGE_FAILED,
    STAGE_NEEDS_HUMAN,
    STAGE_REVIEW,
    WORKFLOW_LABELS,
    is_reserved_stage_label,
)
from herdr_team.config import TeamConfig
from tests._hc_fixtures import RealisticHcRunner

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_migration_module() -> Any:
    script_path = REPO_ROOT / "scripts" / "migrate_stage_labels.py"
    spec = importlib.util.spec_from_file_location("migrate_stage_labels", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["migrate_stage_labels"] = mod
    spec.loader.exec_module(mod)
    return mod


class _FakeBdClient:
    def __init__(self, issues: dict[str, dict[str, Any]] | None = None) -> None:
        self.issues: dict[str, dict[str, Any]] = {
            k: {
                "id": k,
                "title": v.get("title", k),
                "status": v.get("status", "open"),
                "labels": list(v.get("labels") or []),
                "comments": list(v.get("comments") or []),
            }
            for k, v in (issues or {}).items()
        }
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self._seq = 1

    def list_issues(self, all_issues: bool = True, **_: Any) -> list[dict[str, Any]]:
        out = []
        for issue in self.issues.values():
            if not all_issues and issue["status"] == "closed":
                continue
            out.append({**issue, "labels": list(issue["labels"])})
        return out

    def get_issue(self, bead_id: str, include_comments: bool = True) -> dict[str, Any]:
        del include_comments
        if bead_id not in self.issues:
            raise BeadsError(404, f"Issue {bead_id} not found", code="not_found")
        issue = self.issues[bead_id]
        return {**issue, "labels": list(issue["labels"])}

    def create_issue(
        self,
        title: str,
        issue_type: str = "task",
        labels: list[str] | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        bid = f"bd-new-{self._seq}"
        self._seq += 1
        issue = {
            "id": bid,
            "title": title,
            "issue_type": issue_type,
            "status": "open",
            "labels": list(labels or []),
            **extra,
        }
        self.issues[bid] = issue
        self.calls.append(("create", bid, {"labels": list(issue["labels"])}))
        return {**issue, "labels": list(issue["labels"])}

    def update_issue(self, bead_id: str, actor: str | None = None, **patch: Any) -> dict[str, Any]:
        if bead_id not in self.issues:
            raise BeadsError(404, f"Issue {bead_id} not found", code="not_found")
        issue = self.issues[bead_id]
        for field in ("title", "description", "status", "assignee", "priority"):
            if field in patch and patch[field] is not None:
                issue[field] = patch[field]
        for lbl in patch.get("add_labels") or []:
            if lbl not in issue["labels"]:
                issue["labels"].append(lbl)
        for lbl in patch.get("remove_labels") or []:
            issue["labels"] = [x for x in issue["labels"] if x != lbl]
        self.calls.append(("update", bead_id, {"actor": actor, **patch}))
        return {**issue, "labels": list(issue["labels"])}

    def close_issue(self, bead_id: str, reason: str | None = None, actor: str | None = None) -> dict[str, Any]:
        if bead_id not in self.issues:
            raise BeadsError(404, f"Issue {bead_id} not found", code="not_found")
        issue = self.issues[bead_id]
        issue["status"] = "closed"
        self.calls.append(("close", bead_id, {"reason": reason, "actor": actor}))
        return {**issue, "labels": list(issue["labels"])}

    def reopen_issue(self, bead_id: str, reason: str | None = None, actor: str | None = None) -> dict[str, Any]:
        if bead_id not in self.issues:
            raise BeadsError(404, f"Issue {bead_id} not found", code="not_found")
        issue = self.issues[bead_id]
        issue["status"] = "open"
        self.calls.append(("reopen", bead_id, {"reason": reason, "actor": actor}))
        return {**issue, "labels": list(issue["labels"])}

    def add_label(self, bead_id: str, label: str, actor: str | None = None) -> dict[str, Any]:
        return self.update_issue(bead_id, actor=actor, add_labels=[label])

    def remove_label(self, bead_id: str, label: str, actor: str | None = None) -> dict[str, Any]:
        return self.update_issue(bead_id, actor=actor, remove_labels=[label])

    def add_comment(self, bead_id: str, text: str, author: str | None = None) -> dict[str, Any]:
        self.issues[bead_id].setdefault("comments", []).append({"author": author, "text": text})
        return {"bead_id": bead_id, "text": text}

    def close(self) -> None:
        return None


class _FakeHubClient:
    def __init__(self) -> None:
        self.runs: list[dict[str, Any]] = []
        self.questions: dict[str, dict[str, Any]] = {}
        self.messages: list[dict[str, Any]] = []

    def list_runs(self, **_: Any) -> list[dict[str, Any]]:
        return list(self.runs)

    def create_question(self, **kwargs: Any) -> dict[str, Any]:
        q = {"id": "q-1", **kwargs}
        self.questions["q-1"] = q
        return dict(q)

    def answer_question(self, question_id: str, answer: str, chosen: list[int] | None = None) -> dict[str, Any]:
        q = self.questions[question_id]
        q["status"] = "answered"
        q["answer"] = answer
        q["chosen"] = chosen
        return dict(q)

    def post_message(self, **kwargs: Any) -> dict[str, Any]:
        self.messages.append(dict(kwargs))
        return {"id": f"m-{len(self.messages)}", **kwargs}

    def close(self) -> None:
        return None


def test_workflow_labels_and_reserved_label_checks() -> None:
    assert WORKFLOW_LABELS == ("stage:review", "stage:failed", "stage:needs-human")
    for lbl in (*WORKFLOW_LABELS, *LEGACY_STAGE_LABELS, "stage:custom", "stage:"):
        assert is_reserved_stage_label(lbl) is True
    for lbl in ("area:board", "project:herdr-app", "agent:coder", "urgent"):
        assert is_reserved_stage_label(lbl) is False


@pytest.mark.parametrize(
    "bad_label",
    ["review", "failed", "needs-human", "stage:review", "stage:failed", "stage:needs-human", "stage:custom"],
)
def test_beads_create_and_update_reject_reserved_stage_labels(
    bad_label: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TEAM_LEAD_ADDR", raising=False)
    monkeypatch.delenv("TEAM_RUN_ID", raising=False)
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    cfg = TeamConfig()
    bd = _FakeBdClient({"bd-1": {"status": "open", "labels": ["project:herdr-app"]}})

    rc_create = cli.main(
        ["beads", "create", "Bad bead", "--label", bad_label, "--json"],
        cfg=cfg,
        bd_client=bd,
    )
    assert rc_create == 1
    err_c = json.loads(capsys.readouterr().out)
    assert err_c["error"] == "reserved_stage_label"
    assert err_c["label"] == bad_label
    assert bd.calls == []

    rc_upd = cli.main(
        ["beads", "update", "bd-1", "--add-label", bad_label, "--json"],
        cfg=cfg,
        bd_client=bd,
    )
    assert rc_upd == 1
    err_u = json.loads(capsys.readouterr().out)
    assert err_u["error"] == "reserved_stage_label"
    assert err_u["label"] == bad_label
    assert bd.calls == []


def test_beads_close_and_status_change_remove_all_stage_and_legacy_labels(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TEAM_LEAD_ADDR", raising=False)
    monkeypatch.delenv("TEAM_RUN_ID", raising=False)
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    cfg = TeamConfig()
    bd = _FakeBdClient(
        {
            "bd-close-stage": {
                "status": "in_progress",
                "labels": ["stage:review", "stage:custom", "needs-human", "project:herdr-app"],
            },
            "bd-status-change": {
                "status": "in_progress",
                "labels": ["stage:review", "failed", "area:board"],
            },
            "bd-rem": {
                "status": "open",
                "labels": ["stage:failed", "area:board"],
            },
        }
    )

    rc_close = cli.main(
        ["beads", "close", "bd-close-stage", "--reason", "Merged", "--json"],
        cfg=cfg,
        bd_client=bd,
    )
    assert rc_close == 0
    closed_out = json.loads(capsys.readouterr().out)
    assert closed_out["status"] == "closed"
    assert closed_out["labels"] == ["project:herdr-app"]
    assert bd.issues["bd-close-stage"]["labels"] == ["project:herdr-app"]

    rc_upd = cli.main(
        ["beads", "update", "bd-status-change", "--status", "open", "--json"],
        cfg=cfg,
        bd_client=bd,
    )
    assert rc_upd == 0
    upd_out = json.loads(capsys.readouterr().out)
    assert upd_out["status"] == "open"
    assert upd_out["labels"] == ["area:board"]

    # Explicit --remove-label of a stage label remains allowed for manual cleanup
    rc_rem = cli.main(
        ["beads", "update", "bd-rem", "--remove-label", "stage:failed", "--json"],
        cfg=cfg,
        bd_client=bd,
    )
    assert rc_rem == 0
    capsys.readouterr()
    assert bd.issues["bd-rem"]["labels"] == ["area:board"]


def test_beads_move_to_every_column_and_invalid_column(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TEAM_LEAD_ADDR", raising=False)
    monkeypatch.delenv("TEAM_RUN_ID", raising=False)
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    cfg = TeamConfig()
    bd = _FakeBdClient(
        {
            "bd-1": {
                "status": "closed",
                "labels": ["review", "stage:custom", "archived", "project:herdr-app"],
            },
        }
    )

    # 1. Closed -> Needs You (reopens, sets stage:needs-human, removes review/stage:custom/archived)
    assert cli.main(["beads", "move", "bd-1", "needs-you", "--json"], cfg=cfg, bd_client=bd) == 0
    out_ny = json.loads(capsys.readouterr().out)
    assert out_ny["status"] == "open"
    assert set(out_ny["labels"]) == {"project:herdr-app", STAGE_NEEDS_HUMAN}
    assert any(op == "reopen" and bid == "bd-1" for op, bid, _ in bd.calls)

    # 2. Needs You -> Awaiting merge (column key 'review' writes stage:review, clears stage:needs-human)
    assert cli.main(["beads", "move", "bd-1", "review", "--json"], cfg=cfg, bd_client=bd) == 0
    out_rev = json.loads(capsys.readouterr().out)
    assert out_rev["status"] == "in_progress"
    assert set(out_rev["labels"]) == {"project:herdr-app", STAGE_REVIEW}

    from herdr_team.commands.beads import move_bead

    moved_rev, disp_rev = move_bead(bd, bead_id="bd-1", column="review")
    assert disp_rev == "Awaiting merge"
    assert STAGE_REVIEW in moved_rev["labels"]

    # 3. Awaiting merge -> In Progress (accepts display name alias, clears stage:review)
    assert cli.main(["beads", "move", "bd-1", "In Progress", "--json"], cfg=cfg, bd_client=bd) == 0
    out_ip = json.loads(capsys.readouterr().out)
    assert out_ip["status"] == "in_progress"
    assert out_ip["labels"] == ["project:herdr-app"]

    # 4. In Progress -> Ready (status=open, clears any stage labels)
    bd.issues["bd-1"]["labels"].append("stage:failed")
    assert cli.main(["beads", "move", "bd-1", "ready", "--json"], cfg=cfg, bd_client=bd) == 0
    out_rdy = json.loads(capsys.readouterr().out)
    assert out_rdy["status"] == "open"
    assert out_rdy["labels"] == ["project:herdr-app"]

    # 5. Ready -> Needs You -> Done (closes and strips stage:needs-human)
    assert cli.main(["beads", "move", "bd-1", "Needs You", "--json"], cfg=cfg, bd_client=bd) == 0
    capsys.readouterr()
    assert STAGE_NEEDS_HUMAN in bd.issues["bd-1"]["labels"]

    assert cli.main(["beads", "move", "bd-1", "done", "--json"], cfg=cfg, bd_client=bd) == 0
    out_done = json.loads(capsys.readouterr().out)
    assert out_done["status"] == "closed"
    assert out_done["labels"] == ["project:herdr-app"]

    # 6. Invalid column rejected cleanly
    assert cli.main(["beads", "move", "bd-1", "bogus", "--json"], cfg=cfg, bd_client=bd) == 1
    err = json.loads(capsys.readouterr().out)
    assert err["error"] == "invalid_column"


def test_complete_and_ask_answer_use_namespaced_stage_labels_and_clean_legacy(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TEAM_LEAD_ADDR", raising=False)
    monkeypatch.delenv("TEAM_RUN_ID", raising=False)
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    cfg = TeamConfig()
    bd = _FakeBdClient(
        {
            "bd-c": {"status": "in_progress", "labels": ["review", "needs-human", "project:herdr-app"]},
            "bd-q": {"status": "in_progress", "labels": ["needs-human", "project:herdr-app"]},
        }
    )
    hub = _FakeHubClient()

    assert cli.main(["complete", "bd-c", "--outcome", "failed", "--json"], cfg=cfg, hub_client=hub, bd_client=bd) == 0
    capsys.readouterr()
    assert set(bd.issues["bd-c"]["labels"]) == {"project:herdr-app", STAGE_FAILED}

    assert (
        cli.main(
            [
                "complete",
                "bd-c",
                "--outcome",
                "done",
                "--verify-cmd",
                "pytest -q",
                "--verify-exit-code",
                "0",
                "--json",
            ],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
        )
        == 0
    )
    capsys.readouterr()
    assert bd.issues["bd-c"]["status"] == "closed"
    assert bd.issues["bd-c"]["labels"] == ["project:herdr-app"]

    assert (
        cli.main(
            ["ask", "bd-q", "Continue?", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=RealisticHcRunner(),
        )
        == 0
    )
    q = json.loads(capsys.readouterr().out)
    assert STAGE_NEEDS_HUMAN in bd.issues["bd-q"]["labels"]

    assert (
        cli.main(
            ["answer", q["id"], "Yes", "--json"],
            cfg=cfg,
            hub_client=hub,
            bd_client=bd,
            hc_runner=RealisticHcRunner(),
        )
        == 0
    )
    capsys.readouterr()
    assert bd.issues["bd-q"]["labels"] == ["project:herdr-app"]


def test_migrate_stage_labels_dry_run_apply_all_projects_and_idempotency(
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_migration_module()
    bd = _FakeBdClient(
        {
            "herdr-1": {"status": "open", "labels": ["review", "project:herdr-app"]},
            "cloak-1": {"status": "in_progress", "labels": ["failed", "needs-human", "project:cloaks-in-the-dark"]},
            "noproj-1": {"status": "open", "labels": ["review", "stage:review", "area:board"]},
            "closed-1": {"status": "closed", "labels": ["review", "stage:failed", "project:herdr-app"]},
            "clean-1": {"status": "open", "labels": ["stage:review", "project:herdr-app"]},
        }
    )

    # Dry-run does not mutate
    dry_report = mod.migrate_stage_labels(bd, apply=False)
    assert dry_report["dry_run"] is True
    assert dry_report["scanned"] == 5
    assert dry_report["planned"] == 4
    assert dry_report["applied"] == 0
    assert bd.calls == []
    assert bd.issues["herdr-1"]["labels"] == ["review", "project:herdr-app"]
    assert bd.issues["closed-1"]["labels"] == ["review", "stage:failed", "project:herdr-app"]

    # Apply mutates across all projects and strips stage labels on closed beads
    apply_report = mod.migrate_stage_labels(bd, apply=True)
    assert apply_report["dry_run"] is False
    assert apply_report["planned"] == 4
    assert apply_report["applied"] == 4
    assert apply_report["errors"] == []
    assert set(bd.issues["herdr-1"]["labels"]) == {STAGE_REVIEW, "project:herdr-app"}
    assert set(bd.issues["cloak-1"]["labels"]) == {STAGE_FAILED, STAGE_NEEDS_HUMAN, "project:cloaks-in-the-dark"}
    assert set(bd.issues["noproj-1"]["labels"]) == {STAGE_REVIEW, "area:board"}
    assert bd.issues["closed-1"]["labels"] == ["project:herdr-app"]
    assert bd.issues["clean-1"]["labels"] == ["stage:review", "project:herdr-app"]

    # Idempotent on second run
    second = mod.migrate_stage_labels(bd, apply=True)
    assert second["planned"] == 0
    assert second["applied"] == 0
    assert second["unchanged"] == 5
    assert second["changes"] == []

    # Verify CLI formatter output works cleanly
    summary = mod._format_summary(apply_report)
    assert "[APPLIED]" in summary
    assert "herdr-1" in summary
    assert capsys.readouterr().out == ""
