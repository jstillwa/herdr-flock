"""Shared core primitives with zero dependencies on domain, hub, or CLI layers."""

from __future__ import annotations

from herdr_team.core.atomic_io import atomic_write_text, write_temp_file
from herdr_team.core.diag_log import (
    JsonlLogFormatter,
    OwnerOnlyRotatingFileHandler,
    append_jsonl_event,
    build_diag_record,
    default_state_dir,
    diag_log_paths,
    parse_since_arg,
    read_diag_logs,
    sanitize_diag_text,
    sanitize_diag_url,
    summarize_diag_logs,
)
from herdr_team.core.errors import (
    BadRequestError,
    BeadsError,
    CliError,
    ConflictError,
    HubError,
    clamp_limit,
    parse_bool,
    parse_int,
    parse_optional_int,
)
from herdr_team.core.stage_labels import (
    ALL_STAGE_LABELS,
    LEGACY_STAGE_LABELS,
    STAGE_FAILED,
    STAGE_NEEDS_HUMAN,
    STAGE_REVIEW,
    WORKFLOW_LABELS,
    collect_stage_labels,
    is_reserved_stage_label,
    strip_stage_labels,
)
from herdr_team.core.time import parse_iso, utc_iso, utc_now

HUB_API_VERSION = 1
MAX_QUESTION_CHARS = 700

__all__ = [
    "ALL_STAGE_LABELS",
    "HUB_API_VERSION",
    "LEGACY_STAGE_LABELS",
    "MAX_QUESTION_CHARS",
    "STAGE_FAILED",
    "STAGE_NEEDS_HUMAN",
    "STAGE_REVIEW",
    "WORKFLOW_LABELS",
    "BadRequestError",
    "BeadsError",
    "CliError",
    "ConflictError",
    "HubError",
    "JsonlLogFormatter",
    "OwnerOnlyRotatingFileHandler",
    "append_jsonl_event",
    "atomic_write_text",
    "build_diag_record",
    "clamp_limit",
    "collect_stage_labels",
    "default_state_dir",
    "diag_log_paths",
    "is_reserved_stage_label",
    "parse_bool",
    "parse_int",
    "parse_iso",
    "parse_optional_int",
    "parse_since_arg",
    "read_diag_logs",
    "sanitize_diag_text",
    "sanitize_diag_url",
    "strip_stage_labels",
    "summarize_diag_logs",
    "utc_iso",
    "utc_now",
    "write_temp_file",
]
