"""Beads (/v0 HTTP API) client."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Self
from urllib.parse import quote

import httpx

from herdr_team._hub_client_base import _STALE_SOCKET_RETRY_ERRORS, DEFAULT_HTTPX_LIMITS
from herdr_team.core.errors import BeadsError
from herdr_team.teams import validate_project_slug


def compute_project_label_patch(
    labels: Sequence[str] | None,
    project: str,
) -> tuple[str, list[str], list[str]]:
    """Compute (clean_project, add_labels, remove_labels) for setting or clearing `project:<slug>`.

    Leaves all non-`project:*` labels (including `stage:*`) untouched.
    """
    clean_proj = validate_project_slug(project, allow_empty=True)
    target_label = f"project:{clean_proj}" if clean_proj else ""
    seen_existing: set[str] = set()
    remove_labels: list[str] = []
    seen_remove: set[str] = set()
    for raw in labels or ():
        lbl = str(raw or "").strip()
        if not lbl:
            continue
        seen_existing.add(lbl)
        if lbl.startswith("project:") and lbl != target_label and lbl not in seen_remove:
            seen_remove.add(lbl)
            remove_labels.append(lbl)
    add_labels = [target_label] if (target_label and target_label not in seen_existing) else []
    return clean_proj, add_labels, remove_labels


class BeadsHttpClient:
    """Sync HTTP client for bd serve /v0 API."""

    _MAX_PAGES: int = 100

    def __init__(
        self,
        base_url: str,
        token: str | None = None,
        actor: str = "herdr-team",
        timeout: float = 15.0,
        project_id: str | None = None,
        transport: httpx.BaseTransport | None = None,
        limits: httpx.Limits | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.actor = actor
        headers: dict[str, str] = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if project_id:
            headers["Bd-Project-Id"] = project_id
        client_kwargs: dict[str, Any] = {
            "base_url": self.base_url,
            "headers": headers,
            "timeout": timeout,
            "transport": transport,
        }
        if transport is None:
            client_kwargs["limits"] = limits or DEFAULT_HTTPX_LIMITS
        self._client = httpx.Client(**client_kwargs)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | list[tuple[str, str]] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        max_attempts = 2 if method.upper() == "GET" else 1
        resp: httpx.Response | None = None
        try:
            for attempt in range(max_attempts):
                try:
                    resp = self._client.request(method, path, params=params, json=json_body)
                    break
                except _STALE_SOCKET_RETRY_ERRORS:
                    if attempt + 1 < max_attempts:
                        continue
                    raise
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise BeadsError(
                0,
                str(exc) or exc.__class__.__name__,
                code="transport_error",
            ) from exc
        assert resp is not None
        if resp.status_code >= 400:
            payload: Any = None
            code = "http_error"
            detail = resp.text
            try:
                payload = resp.json()
                if isinstance(payload, dict):
                    code = str(payload.get("code", code))
                    detail = str(payload.get("detail") or payload.get("title") or detail)
            except ValueError:
                pass
            raise BeadsError(resp.status_code, detail, code=code, payload=payload)
        if resp.status_code == 204 or not resp.content:
            return None
        try:
            return resp.json()
        except ValueError as exc:
            raise BeadsError(
                resp.status_code,
                f"Invalid JSON response: {exc}",
                code="decode_error",
            ) from exc

    def _paginate(self, path: str, base_query: list[tuple[str, str]]) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        seen_cursors: set[str] = set()
        cursor: str | None = None
        for _ in range(self._MAX_PAGES):
            if cursor is not None:
                seen_cursors.add(cursor)
            query = [*base_query, ("cursor", cursor)] if cursor is not None else list(base_query)
            page = self._request("GET", path, params=query)
            if page is None:
                break
            if not isinstance(page, dict):
                raise BeadsError(
                    200,
                    f"Unexpected JSON payload type: {type(page).__name__}",
                    code="decode_error",
                    payload=page,
                )
            items.extend(page.get("items") or [])
            next_cursor = page.get("next_cursor")
            if page.get("has_more") and next_cursor:
                next_cursor_str = str(next_cursor)
                if next_cursor_str in seen_cursors:
                    break
                cursor = next_cursor_str
            else:
                break
        return items

    def get_context(self) -> dict[str, Any]:
        return self._request("GET", "/v0/beads/context")

    def list_issues(
        self,
        all_issues: bool = True,
        limit: int = 100,
        status: list[str] | str | None = None,
        issue_type: str | None = None,
        assignee: str | None = None,
        label: list[str] | str | None = None,
        label_any: list[str] | str | None = None,
        exclude_label: list[str] | str | None = None,
        parent: str | None = None,
        sort: str | None = None,
        brief: bool | None = None,
    ) -> list[dict[str, Any]]:
        if limit <= 0:
            raise ValueError("limit must be > 0 (bd serve --allow-non-loopback rejects limit=0)")

        base_query: list[tuple[str, str]] = [("limit", str(limit))]
        if all_issues:
            base_query.append(("all", "true"))
        if issue_type is not None:
            base_query.append(("type", issue_type))
        if assignee is not None:
            base_query.append(("assignee", assignee))
        if parent is not None:
            base_query.append(("parent", parent))
        if sort is not None:
            base_query.append(("sort", sort))
        if brief is not None:
            base_query.append(("brief", "true" if brief else "false"))
        for key, val in (
            ("status", status),
            ("label", label),
            ("label_any", label_any),
            ("exclude_label", exclude_label),
        ):
            if isinstance(val, str):
                base_query.append((key, val))
            elif isinstance(val, list):
                for entry in val:
                    base_query.append((key, entry))
        return self._paginate("/v0/beads/issues", base_query)

    def query_issues(
        self,
        query: str,
        *,
        all_issues: bool = True,
        limit: int = 100,
        sort: str | None = None,
        reverse: bool | None = None,
        brief: bool | None = None,
    ) -> list[dict[str, Any]]:
        """Query issues using `bd serve` `/v0/beads/issues:query` expression syntax."""
        if limit <= 0:
            raise ValueError("limit must be > 0 (bd serve --allow-non-loopback rejects limit=0)")
        clean_q = str(query or "").strip()
        if not clean_q:
            raise ValueError("query must be non-empty")
        base_query: list[tuple[str, str]] = [("q", clean_q), ("limit", str(limit))]
        if all_issues:
            base_query.append(("all", "true"))
        if sort is not None:
            base_query.append(("sort", sort))
        if reverse is not None:
            base_query.append(("reverse", "true" if reverse else "false"))
        if brief is not None:
            base_query.append(("brief", "true" if brief else "false"))
        return self._paginate("/v0/beads/issues:query", base_query)

    def list_ready(
        self,
        limit: int = 100,
        assignee: str | None = None,
        unassigned: bool | None = None,
        issue_type: str | None = None,
        sort: str | None = None,
        brief: bool | None = None,
    ) -> list[dict[str, Any]]:
        if limit <= 0:
            raise ValueError("limit must be > 0 (bd serve --allow-non-loopback rejects limit=0)")

        base_query: list[tuple[str, str]] = [("limit", str(limit))]
        if assignee is not None:
            base_query.append(("assignee", assignee))
        if unassigned is not None:
            base_query.append(("unassigned", "true" if unassigned else "false"))
        if issue_type is not None:
            base_query.append(("type", issue_type))
        if sort is not None:
            base_query.append(("sort", sort))
        if brief is not None:
            base_query.append(("brief", "true" if brief else "false"))
        return self._paginate("/v0/beads/ready", base_query)

    def get_issue(
        self,
        bead_id: str,
        include_comments: bool = True,
        include_dependents: bool = False,
        brief_deps: bool = False,
    ) -> dict[str, Any]:
        params = {
            "include_comments": "true" if include_comments else "false",
            "include_dependents": "true" if include_dependents else "false",
            "brief_deps": "true" if brief_deps else "false",
        }
        return self._request("GET", f"/v0/beads/issues/{quote(bead_id, safe='')}", params=params)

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
        body: dict[str, Any] = {
            "actor": actor or self.actor,
            "title": title,
            "issue_type": issue_type,
        }
        if description is not None:
            body["description"] = description
        if priority is not None:
            body["priority"] = priority
        if labels is not None:
            body["labels"] = labels
        if assignee is not None:
            body["assignee"] = assignee
        if parent_id is not None:
            body["parent_id"] = parent_id
        for k, v in extra.items():
            if v is not None:
                body[k] = v
        return self._request("POST", "/v0/beads/issues", json_body=body)

    def update_issue(
        self,
        bead_id: str,
        patch: dict[str, Any] | None = None,
        actor: str | None = None,
        expected_version: str | None = None,
        expected_status: str | None = None,
        expected_assignee: str | None = None,
        force_close_policy: bool = False,
        force_assignee_transfer: bool = False,
        **patch_fields: Any,
    ) -> dict[str, Any]:
        merged_patch: dict[str, Any] = {}
        if patch is not None:
            merged_patch.update(patch)
        merged_patch.update(patch_fields)

        body: dict[str, Any] = {
            "actor": actor or self.actor,
            "patch": merged_patch,
        }
        if expected_version is not None:
            body["expected_version"] = expected_version
        if expected_status is not None:
            body["expected_status"] = expected_status
        if expected_assignee is not None:
            body["expected_assignee"] = expected_assignee
        if force_close_policy:
            body["force_close_policy"] = True
        if force_assignee_transfer:
            body["force_assignee_transfer"] = True

        return self._request(
            "PATCH",
            f"/v0/beads/issues/{quote(bead_id, safe='')}",
            json_body=body,
        )

    def claim_issue(self, bead_id: str, assignee: str | None = None) -> dict[str, Any]:
        body = {"actor": assignee or self.actor}
        return self._request(
            "POST",
            f"/v0/beads/issues/{quote(bead_id, safe='')}:claim",
            json_body=body,
        )

    def release_issue(
        self,
        bead_id: str,
        actor: str | None = None,
        expected_assignee: str | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"actor": actor or self.actor}
        if expected_assignee is not None:
            body["expected_assignee"] = expected_assignee
        if force:
            body["force"] = True
        return self._request(
            "POST",
            f"/v0/beads/issues/{quote(bead_id, safe='')}:release",
            json_body=body,
        )

    def close_issue(
        self,
        bead_id: str,
        reason: str | None = None,
        actor: str | None = None,
        session: str | None = None,
        force: bool = False,
        expected_version: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"actor": actor or self.actor}
        if reason is not None:
            body["reason"] = reason
        if session is not None:
            body["session"] = session
        if force:
            body["force"] = True
        if expected_version is not None:
            body["expected_version"] = expected_version
        return self._request(
            "POST",
            f"/v0/beads/issues/{quote(bead_id, safe='')}:close",
            json_body=body,
        )

    def reopen_issue(
        self,
        bead_id: str,
        actor: str | None = None,
        reason: str | None = None,
        expected_version: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"actor": actor or self.actor}
        if reason is not None:
            body["reason"] = reason
        if expected_version is not None:
            body["expected_version"] = expected_version
        return self._request(
            "POST",
            f"/v0/beads/issues/{quote(bead_id, safe='')}:reopen",
            json_body=body,
        )

    def add_comment(self, bead_id: str, text: str, author: str | None = None) -> dict[str, Any]:
        body = {"author": author or self.actor, "text": text}
        return self._request(
            "POST",
            f"/v0/beads/issues/{quote(bead_id, safe='')}/comments",
            json_body=body,
        )

    def add_label(self, bead_id: str, label: str, actor: str | None = None) -> dict[str, Any]:
        return self.update_issue(bead_id, actor=actor, add_labels=[label])

    def remove_label(self, bead_id: str, label: str, actor: str | None = None) -> dict[str, Any]:
        return self.update_issue(bead_id, actor=actor, remove_labels=[label])

    def set_project(
        self,
        bead_id: str,
        project: str,
        *,
        actor: str | None = None,
    ) -> dict[str, Any]:
        """Set or clear the `project:<slug>` label on a bead, removing any other `project:*` labels."""
        clean_proj = validate_project_slug(project, allow_empty=True)
        issue = self.get_issue(bead_id, include_comments=False)
        existing_labels = issue.get("labels") if isinstance(issue, dict) else ()
        _, add_labels, remove_labels = compute_project_label_patch(existing_labels, clean_proj)
        if not add_labels and not remove_labels:
            return issue
        patch: dict[str, Any] = {}
        if add_labels:
            patch["add_labels"] = add_labels
        if remove_labels:
            patch["remove_labels"] = remove_labels
        return self.update_issue(bead_id, actor=actor, **patch)

    def add_dependency(
        self,
        bead_id: str,
        depends_on_id: str,
        dep_type: str = "blocks",
        actor: str | None = None,
    ) -> dict[str, Any]:
        clean_type = str(dep_type or "blocks").strip() or "blocks"
        if clean_type in ("blocked-by", "depends-on"):
            clean_type = "blocks"
        body = {
            "actor": actor or self.actor,
            "edges": [
                {
                    "issue_id": bead_id,
                    "depends_on_id": depends_on_id,
                    "type": clean_type,
                }
            ],
        }
        res = self._request("POST", "/v0/beads/dependencies:add", json_body=body)
        return res if isinstance(res, dict) else {"added": 1}

    def remove_dependency(
        self,
        bead_id: str,
        depends_on_id: str,
        actor: str | None = None,
    ) -> dict[str, Any]:
        body = {
            "actor": actor or self.actor,
            "issue_id": bead_id,
            "depends_on_id": depends_on_id,
        }
        res = self._request("POST", "/v0/beads/dependencies:remove", json_body=body)
        return res if isinstance(res, dict) else {"removed": True}

    def list_dependencies(
        self,
        bead_id: str | list[str],
        dep_type: str | None = None,
    ) -> list[dict[str, Any]]:
        ids = bead_id if isinstance(bead_id, list) else [bead_id]
        params: list[tuple[str, str]] = [("issue_id", str(b)) for b in ids]
        if dep_type is not None:
            params.append(("type", dep_type))
        data = self._request("GET", "/v0/beads/dependencies", params=params)
        return list(data.get("items") or []) if isinstance(data, dict) else []

    def get_blocking(self, bead_id: str | list[str]) -> list[dict[str, Any]]:
        ids = bead_id if isinstance(bead_id, list) else [bead_id]
        params: list[tuple[str, str]] = [("issue_id", str(b)) for b in ids]
        data = self._request("GET", "/v0/beads/dependencies/blocking", params=params)
        return list(data.get("items") or []) if isinstance(data, dict) else []


def list_issues_snapshot_compat(
    bd_client: Any,
    *,
    use_legacy: bool = False,
) -> tuple[list[dict[str, Any]], bool]:
    """Fetch all issues for hub snapshots using limit=1000&brief=True with 400/422 legacy fallback."""
    if use_legacy:
        raw = bd_client.list_issues(all_issues=True, limit=100)
        return list(raw or []), True
    try:
        raw = bd_client.list_issues(all_issues=True, limit=1000, brief=True)
        return list(raw or []), False
    except BeadsError as exc:
        if exc.status_code not in (400, 422):
            raise
        raw = bd_client.list_issues(all_issues=True, limit=100)
        return list(raw or []), True


def list_ready_snapshot_compat(
    bd_client: Any,
    *,
    use_legacy: bool = False,
) -> tuple[list[dict[str, Any]], bool]:
    """Fetch ready issues for hub snapshots using limit=1000&brief=True with 400/422 legacy fallback."""
    if use_legacy:
        raw = bd_client.list_ready(limit=100)
        return list(raw or []), True
    try:
        raw = bd_client.list_ready(limit=1000, brief=True)
        return list(raw or []), False
    except BeadsError as exc:
        if exc.status_code not in (400, 422):
            raise
        raw = bd_client.list_ready(limit=100)
        return list(raw or []), True
