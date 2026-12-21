"""Wave automation validation and row normalization helpers."""

from __future__ import annotations

from typing import Any

from herdr_team._worktree_merge import validate_merge_branch
from herdr_team._worktree_probe import WorktreeError
from herdr_team.core.errors import _BadRequest, _parse_bool, _parse_int

_AUTOMATION_KINDS = frozenset({"schedule", "wave"})


def validate_wave_merge_into(merge_into: Any) -> str:
    """Validate required `merge_into` branch name for `kind=wave` automations."""
    if merge_into is None:
        raise _BadRequest("merge_into is required for wave automations")
    if not isinstance(merge_into, str):
        raise _BadRequest("merge_into_must_be_string")
    clean = merge_into.strip()
    if not clean:
        raise _BadRequest("merge_into is required for wave automations")
    try:
        return validate_merge_branch(clean)
    except WorktreeError as exc:
        raise _BadRequest(f"invalid_merge_into: {exc}") from exc


def validate_wave_max_concurrent_runs(value: Any) -> int | None:
    if value is None or value == "":
        return None
    val = _parse_int(value, "max_concurrent_runs", minimum=1)
    if val > 64:
        raise _BadRequest("max_concurrent_runs_must_be_between_1_and_64")
    return val


def apply_wave_row_fields(d: dict[str, Any]) -> None:
    """Populate wave automation fields and label on a row dict in-place."""
    kind = str(d.get("kind") or "schedule").strip().lower()
    d["kind"] = kind
    d["epic_id"] = str(d.get("epic_id") or "").strip()
    d["auto_merge"] = bool(d.get("auto_merge", 0))
    d["no_worktree"] = bool(d.get("no_worktree", 0))
    d["merge_into"] = str(d.get("merge_into") or "").strip()
    raw_mcr = d.get("max_concurrent_runs")
    d["max_concurrent_runs"] = None if raw_mcr is None else int(raw_mcr)
    if kind == "wave":
        d["schedule_label"] = f"Wave: {d['epic_id']}" if d["epic_id"] else "Wave"


def prepare_wave_create_fields(
    *,
    kind: str,
    epic_id: str,
    merge_into: str,
    auto_merge: bool | None,
    max_concurrent_runs: int | None,
    prompt: str,
) -> dict[str, Any]:
    """Validate and normalize automation fields for `create_automation`."""
    clean_kind = (kind or "schedule").strip().lower()
    if clean_kind not in _AUTOMATION_KINDS:
        raise _BadRequest(f"invalid_automation_kind: {clean_kind}")
    clean_epic = (epic_id or "").strip()
    clean_prompt = (prompt or "").strip()
    eff_max_runs = validate_wave_max_concurrent_runs(max_concurrent_runs)

    if clean_kind == "wave":
        if not clean_epic or any(ch.isspace() for ch in clean_epic):
            raise _BadRequest("epic_id is required for wave automations")
        clean_merge_into = validate_wave_merge_into(merge_into)
        eff_auto_merge = False if auto_merge is None else _parse_bool(auto_merge, "auto_merge")
    else:
        if not clean_prompt:
            raise _BadRequest("name and prompt are required")
        clean_epic = ""
        clean_merge_into = ""
        eff_auto_merge = False if auto_merge is None else _parse_bool(auto_merge, "auto_merge")

    return {
        "kind": clean_kind,
        "epic_id": clean_epic,
        "merge_into": clean_merge_into,
        "auto_merge": eff_auto_merge,
        "max_concurrent_runs": eff_max_runs,
        "prompt": clean_prompt,
    }


def apply_wave_update_validation(
    existing: dict[str, Any],
    raw_updates: dict[str, Any],
) -> str:
    """Validate wave fields for `update_automation`, mutating `raw_updates` as needed."""
    merged_kind = str(raw_updates.get("kind", existing.get("kind") or "schedule")).strip().lower()
    if merged_kind not in _AUTOMATION_KINDS:
        raise _BadRequest(f"invalid_automation_kind: {merged_kind}")
    merged_epic = str(raw_updates.get("epic_id", existing.get("epic_id") or "")).strip()
    merged_merge_into = raw_updates.get("merge_into", existing.get("merge_into") or "")
    merged_prompt = raw_updates.get("prompt", existing.get("prompt") or "")

    if merged_kind == "wave":
        if not merged_epic or any(ch.isspace() for ch in merged_epic):
            raise _BadRequest("epic_id is required for wave automations")
        raw_updates_has_merge_into = "merge_into" in raw_updates or "kind" in raw_updates
        validated_into = validate_wave_merge_into(merged_merge_into)
        if raw_updates_has_merge_into:
            raw_updates["merge_into"] = validated_into
    else:
        if not str(merged_prompt).strip():
            raise _BadRequest("name and prompt must be non-empty")
        if "kind" in raw_updates:
            raw_updates["epic_id"] = ""
            raw_updates["merge_into"] = ""
    return merged_kind
