"""Typed hub adapter for optional/variadic `bd_client` methods without `except TypeError` probing."""

from __future__ import annotations

import inspect
from collections.abc import Mapping, Sequence
from typing import Any


def _call_with_supported_kwargs(fn: Any, *args: Any, **kwargs: Any) -> Any:
    """Invoke `fn(*args, ...)` passing only keyword arguments accepted by `fn`'s signature.

    Inspects `fn`'s signature *before* calling so any `TypeError` raised inside `fn` propagates.
    """
    filtered = {k: v for k, v in kwargs.items() if v is not None}
    if not filtered:
        return fn(*args)
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(*args, **filtered)
    params = sig.parameters
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn(*args, **filtered)
    supported = {
        k: v
        for k, v in filtered.items()
        if k in params and params[k].kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    }
    return fn(*args, **supported)


def get_issue_brief(
    bd_client: Any,
    bead_id: str,
    *,
    include_comments: bool = False,
    include_dependents: bool | None = None,
    brief_deps: bool | None = None,
) -> dict[str, Any] | None:
    """Fetch a bead issue dict without comments when `bd_client` exposes `get_issue`."""
    get_issue = getattr(bd_client, "get_issue", None)
    if not callable(get_issue):
        return None
    issue = _call_with_supported_kwargs(
        get_issue,
        bead_id,
        include_comments=include_comments,
        include_dependents=include_dependents,
        brief_deps=brief_deps,
    )
    return dict(issue) if isinstance(issue, Mapping) else None


def get_issue_with_comments(bd_client: Any, bead_id: str) -> dict[str, Any] | None:
    """Fetch a bead issue dict including comments when `bd_client` exposes `get_issue`."""
    return get_issue_brief(bd_client, bead_id, include_comments=True)


def list_issues_filtered(
    bd_client: Any,
    *,
    all_issues: bool | None = None,
    status: str | None = None,
    parent: str | None = None,
    brief: bool | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]] | None:
    """Fetch filtered issues from `bd_client.list_issues`, or None if unavailable/non-list."""
    list_issues = getattr(bd_client, "list_issues", None)
    if not callable(list_issues):
        return None
    raw = _call_with_supported_kwargs(
        list_issues,
        all_issues=all_issues,
        status=status,
        parent=parent,
        brief=brief,
        limit=limit,
    )
    if not isinstance(raw, (list, tuple)):
        return None
    return [dict(item) for item in raw if isinstance(item, Mapping)]


def list_ready_filtered(bd_client: Any, *, limit: int | None = None) -> list[dict[str, Any]]:
    """Fetch ready issues from `bd_client.list_ready`, returning [] if unavailable."""
    list_ready = getattr(bd_client, "list_ready", None)
    if not callable(list_ready):
        return []
    raw = _call_with_supported_kwargs(list_ready, limit=limit)
    if not isinstance(raw, (list, tuple)):
        return []
    return [dict(item) for item in raw if isinstance(item, Mapping)]


def close_issue_safe(bd_client: Any, bead_id: str, *, reason: str | None = None) -> Any:
    """Invoke `bd_client.close_issue` with `reason` only if supported by its signature."""
    close_fn = getattr(bd_client, "close_issue", None)
    if not callable(close_fn):
        return None
    return _call_with_supported_kwargs(close_fn, bead_id, reason=reason)


def filter_removable_bd_labels(
    bd_client: Any,
    bead_id: str,
    candidates: Sequence[str],
    *,
    fallback: Sequence[str] | None = None,
) -> list[str]:
    """Return labels from `candidates` currently present on an open bead, or [] if closed."""
    issue = get_issue_brief(bd_client, bead_id)
    if issue is None:
        return list(candidates if fallback is None else fallback)
    if str(issue.get("status") or "").strip().lower() == "closed":
        return []
    present = set(issue.get("labels") or ())
    return [lbl for lbl in candidates if lbl in present]


__all__ = [
    "close_issue_safe",
    "filter_removable_bd_labels",
    "get_issue_brief",
    "get_issue_with_comments",
    "list_issues_filtered",
    "list_ready_filtered",
]
