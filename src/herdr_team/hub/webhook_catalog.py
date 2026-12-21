"""Webhook constants, provider event-label allowlists, and prompt rendering."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from herdr_team.core.errors import _BadRequest
from herdr_team.core.untrusted import fence_untrusted_block

_WEBHOOK_EVENT_STATUSES = frozenset({"held", "approved", "dispatching", "dispatched", "rejected", "failed", "filtered"})
_WEBHOOK_SLUG_RE = re.compile(r"^[a-z0-9-]{1,48}$")
_MAX_WEBHOOK_BODY_BYTES = 256 * 1024
_MAX_WEBHOOK_PREVIEW_CHARS = 4000
_DEFAULT_WEBHOOK_REPLAY_TTL_SEC = 86400.0
_DEFAULT_WEBHOOK_ADMISSION_LIMIT = 30
_DEFAULT_WEBHOOK_ADMISSION_WINDOW_SEC = 60.0
_DEFAULT_WEBHOOK_TEMPLATE = "Inbound webhook '{{webhook}}' ({{event}}):\n\n{{payload}}"
_SAFE_WEBHOOK_HEADER_ALLOWLIST = (
    "x-github-event",
    "x-gitlab-event",
    "x-event-type",
    "content-type",
    "user-agent",
)
_GITHUB_WEBHOOK_EVENT_LABELS: dict[str, str] = {
    name: f"github:{name}"
    for name in (
        "branch_protection_configuration",
        "branch_protection_rule",
        "check_run",
        "check_suite",
        "code_scanning_alert",
        "commit_comment",
        "create",
        "custom_property",
        "custom_property_values",
        "delete",
        "dependabot_alert",
        "deploy_key",
        "deployment",
        "deployment_protection_rule",
        "deployment_review",
        "deployment_status",
        "discussion",
        "discussion_comment",
        "fork",
        "github_app_authorization",
        "gollum",
        "installation",
        "installation_repositories",
        "installation_target",
        "issue_comment",
        "issues",
        "label",
        "marketplace_purchase",
        "member",
        "membership",
        "merge_group",
        "meta",
        "milestone",
        "org_block",
        "organization",
        "package",
        "page_build",
        "personal_access_token_request",
        "ping",
        "project",
        "project_card",
        "project_column",
        "projects_v2",
        "projects_v2_item",
        "projects_v2_status_update",
        "public",
        "pull_request",
        "pull_request_review",
        "pull_request_review_comment",
        "pull_request_review_thread",
        "pull_request_target",
        "push",
        "registry_package",
        "release",
        "repository",
        "repository_advisory",
        "repository_dispatch",
        "repository_import",
        "repository_ruleset",
        "repository_vulnerability_alert",
        "secret_scanning_alert",
        "secret_scanning_alert_location",
        "secret_scanning_scan",
        "security_advisory",
        "security_and_analysis",
        "sponsorship",
        "star",
        "status",
        "sub_issues",
        "team",
        "team_add",
        "watch",
        "workflow_dispatch",
        "workflow_job",
        "workflow_run",
    )
}
_GITLAB_WEBHOOK_EVENT_LABELS: dict[str, str] = {
    "push hook": "gitlab:push",
    "tag push hook": "gitlab:tag_push",
    "issue hook": "gitlab:issue",
    "confidential issue hook": "gitlab:confidential_issue",
    "note hook": "gitlab:note",
    "confidential note hook": "gitlab:confidential_note",
    "merge request hook": "gitlab:merge_request",
    "wiki page hook": "gitlab:wiki_page",
    "pipeline hook": "gitlab:pipeline",
    "job hook": "gitlab:job",
    "build hook": "gitlab:build",
    "deployment hook": "gitlab:deployment",
    "release hook": "gitlab:release",
    "feature flag hook": "gitlab:feature_flag",
    "emoji hook": "gitlab:emoji",
    "resource access token hook": "gitlab:resource_access_token",
    "milestone hook": "gitlab:milestone",
    "subgroup hook": "gitlab:subgroup",
    "member hook": "gitlab:member",
    "project hook": "gitlab:project",
    "vulnerability hook": "gitlab:vulnerability",
    "system hook": "gitlab:system",
}
_GITLAB_BODY_EVENT_LABELS: dict[str, str] = {
    name: f"gitlab:{name}"
    for name in (
        "push",
        "tag_push",
        "issue",
        "note",
        "merge_request",
        "wiki_page",
        "pipeline",
        "build",
        "deployment",
        "release",
        "feature_flag",
        "emoji",
        "vulnerability",
    )
}
_GENERIC_WEBHOOK_EVENT_LABELS: dict[str, str] = {
    name: f"event:{name}"
    for name in (
        "ping",
        "push",
        "pull_request",
        "merge_request",
        "issue",
        "issues",
        "issue_comment",
        "release",
        "deploy",
        "deployment",
        "build",
        "workflow_run",
        "check_run",
        "alert",
        "webhook",
    )
}
_WEBHOOK_EVENT_HEADER_ALLOWLISTS: tuple[tuple[str, dict[str, str]], ...] = (
    ("x-github-event", _GITHUB_WEBHOOK_EVENT_LABELS),
    ("x-gitlab-event", _GITLAB_WEBHOOK_EVENT_LABELS),
    ("x-event-type", _GENERIC_WEBHOOK_EVENT_LABELS),
)
_WEBHOOK_PUBLIC_COLS = (
    "id, slug, name, enabled, "
    "(CASE WHEN secret_hash != '' AND signing_secret != '' THEN 1 ELSE 0 END) AS has_secret, "
    "require_approval, target_mode, agent, team_slug, project, machine, repo, "
    "bypass_permissions, allow_unscoped, prompt_template, last_triggered_at, created_at, updated_at"
)
_WEBHOOK_SELECT_COLS = f"{_WEBHOOK_PUBLIC_COLS}, ci_loop, ci_max_retries, payload_filter_json, identity_state"


def _sanitize_webhook_event_label(value: str) -> str:
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", value).strip()
    return cleaned[:120]


def _resolve_webhook_event_metadata(
    headers: Mapping[str, str],
    payload_obj: Any,
) -> tuple[str, str, dict[str, str]]:
    """Derive trusted prompt {{event}}, stored event_type, and validated headers.

    Unsigned event headers are validated against provider allowlists to fixed
    internal labels and never populate {{event}} in trusted prompt text.
    """
    header_event_label = ""
    for header_name, allowlist in _WEBHOOK_EVENT_HEADER_ALLOWLISTS:
        raw_val = (headers.get(header_name) or "").strip()
        if not raw_val:
            continue
        mapped = allowlist.get(raw_val.lower())
        if mapped is None:
            raise _BadRequest(f"unsupported_webhook_event_header: {header_name}")
        if not header_event_label:
            header_event_label = mapped

    trusted_body_event = ""
    if isinstance(payload_obj, dict):
        raw_ev = payload_obj.get("event") or payload_obj.get("type")
        if isinstance(raw_ev, str):
            trusted_body_event = _sanitize_webhook_event_label(raw_ev)
        if not trusted_body_event:
            raw_kind = payload_obj.get("object_kind") or payload_obj.get("event_name")
            if isinstance(raw_kind, str):
                trusted_body_event = _GITLAB_BODY_EVENT_LABELS.get(raw_kind.strip().lower(), "")

    safe_headers = {
        h: str(headers[h]).strip()[:512]
        for h in _SAFE_WEBHOOK_HEADER_ALLOWLIST
        if h in headers and str(headers[h]).strip()
    }
    prompt_event = trusted_body_event or "webhook"
    display_event = trusted_body_event or header_event_label or "webhook"
    return prompt_event, display_event, safe_headers


def _render_webhook_prompt(
    template: str,
    *,
    slug: str,
    name: str,
    event_type: str,
    payload_text: str,
    payload_obj: Any = None,
) -> str:
    effective_template = template if (template or "").strip() else _DEFAULT_WEBHOOK_TEMPLATE
    if payload_obj is not None:
        try:
            formatted_payload = json.dumps(payload_obj, indent=2, ensure_ascii=True, allow_nan=False)
        except ValueError:
            formatted_payload = payload_text
    else:
        formatted_payload = payload_text
    if not formatted_payload.strip():
        formatted_payload = "(empty payload)"
    fenced_payload = fence_untrusted_block(
        "Webhook payload",
        formatted_payload,
        source_type="webhook",
        limit=_MAX_WEBHOOK_PREVIEW_CHARS,
    )
    replacements = {
        "webhook": slug or name,
        "webhook_name": name or slug,
        "event": event_type or "webhook",
        "payload": fenced_payload,
    }
    return re.sub(
        r"\{\{(webhook|webhook_name|event|payload)\}\}",
        lambda m: replacements[m.group(1)],
        effective_template,
    )


__all__ = [
    "_DEFAULT_WEBHOOK_ADMISSION_LIMIT",
    "_DEFAULT_WEBHOOK_ADMISSION_WINDOW_SEC",
    "_DEFAULT_WEBHOOK_REPLAY_TTL_SEC",
    "_DEFAULT_WEBHOOK_TEMPLATE",
    "_GENERIC_WEBHOOK_EVENT_LABELS",
    "_GITHUB_WEBHOOK_EVENT_LABELS",
    "_GITLAB_BODY_EVENT_LABELS",
    "_GITLAB_WEBHOOK_EVENT_LABELS",
    "_MAX_WEBHOOK_BODY_BYTES",
    "_MAX_WEBHOOK_PREVIEW_CHARS",
    "_SAFE_WEBHOOK_HEADER_ALLOWLIST",
    "_WEBHOOK_EVENT_HEADER_ALLOWLISTS",
    "_WEBHOOK_EVENT_STATUSES",
    "_WEBHOOK_PUBLIC_COLS",
    "_WEBHOOK_SELECT_COLS",
    "_WEBHOOK_SLUG_RE",
    "_render_webhook_prompt",
    "_resolve_webhook_event_metadata",
    "_sanitize_webhook_event_label",
]
