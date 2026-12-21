"""Canonical workflow stage label constants and bead label cleanup helpers."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from herdr_team.core.errors import BeadsError

STAGE_REVIEW = "stage:review"
STAGE_FAILED = "stage:failed"
STAGE_NEEDS_HUMAN = "stage:needs-human"
WORKFLOW_LABELS = (STAGE_REVIEW, STAGE_FAILED, STAGE_NEEDS_HUMAN)
LEGACY_STAGE_LABELS = ("review", "failed", "needs-human")
REVIEW_LABELS = (STAGE_REVIEW, "review")
FAILED_LABELS = (STAGE_FAILED, "failed")
NEEDS_HUMAN_LABELS = (STAGE_NEEDS_HUMAN, "needs-human")
ALL_STAGE_LABELS = WORKFLOW_LABELS + LEGACY_STAGE_LABELS


def is_reserved_stage_label(label: str) -> bool:
    """Return True if `label` is a bare legacy stage label or namespaced `stage:*`."""
    clean = str(label or "").strip()
    return clean in LEGACY_STAGE_LABELS or clean.startswith("stage:")


def collect_stage_labels(
    labels: Sequence[str] | None,
    *,
    exclude: str | None = None,
) -> list[str]:
    """Collect deduplicated reserved stage labels from `labels`, optionally excluding one."""
    seen: set[str] = set()
    out: list[str] = []
    for raw in labels or ():
        lbl = str(raw or "").strip()
        if lbl and lbl != exclude and is_reserved_stage_label(lbl) and lbl not in seen:
            seen.add(lbl)
            out.append(lbl)
    return out


def strip_stage_labels(
    bd_client: Any,
    bead_id: str,
    *,
    labels: Sequence[str] | None = None,
    exclude: str | None = None,
    actor: str | None = None,
    ignore_errors: bool = False,
) -> tuple[list[str], dict[str, Any] | None]:
    """Remove all `stage:*` and legacy bare stage labels from a bead (except `exclude`)."""
    existing = labels
    if existing is None and callable(getattr(bd_client, "get_issue", None)):
        try:
            issue = bd_client.get_issue(bead_id, include_comments=False)
            existing = issue.get("labels") if isinstance(issue, dict) else ()
        except BeadsError:
            if not ignore_errors:
                raise
            existing = ()
    to_remove = collect_stage_labels(existing, exclude=exclude)
    if not to_remove:
        return [], None
    if callable(getattr(bd_client, "update_issue", None)):
        try:
            updated = bd_client.update_issue(bead_id, actor=actor, remove_labels=to_remove)
            return to_remove, updated if isinstance(updated, dict) else None
        except BeadsError:
            if not ignore_errors:
                raise
            return [], None
    last_updated: dict[str, Any] | None = None
    removed: list[str] = []
    for lbl in to_remove:
        try:
            res = bd_client.remove_label(bead_id, lbl)
            removed.append(lbl)
            if isinstance(res, dict):
                last_updated = res
        except BeadsError:
            if not ignore_errors:
                raise
    return removed, last_updated


_collect_stage_labels = collect_stage_labels
_strip_stage_labels = strip_stage_labels

__all__ = [
    "ALL_STAGE_LABELS",
    "FAILED_LABELS",
    "LEGACY_STAGE_LABELS",
    "NEEDS_HUMAN_LABELS",
    "REVIEW_LABELS",
    "STAGE_FAILED",
    "STAGE_NEEDS_HUMAN",
    "STAGE_REVIEW",
    "WORKFLOW_LABELS",
    "_collect_stage_labels",
    "_strip_stage_labels",
    "collect_stage_labels",
    "is_reserved_stage_label",
    "strip_stage_labels",
]
