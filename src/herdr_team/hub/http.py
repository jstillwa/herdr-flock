"""HTTP request parsing and payload validation helpers for team-hub routes."""

from __future__ import annotations

import json
from typing import Any

from fastapi import Request

from herdr_team.core.errors import _BadRequest, _parse_int
from herdr_team.delivery import DEFAULT_MESSAGE_LEASE_SEC


async def _read_bounded_body(request: Request, max_bytes: int) -> bytes | None:
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length.strip()) > max_bytes:
                return None
        except ValueError:
            pass
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total += len(chunk)
        if total > max_bytes:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


async def _parse_json_object(request: Request, *, allow_empty: bool = False) -> dict[str, Any]:
    raw = await request.body()
    if not raw or not raw.strip():
        if allow_empty:
            return {}
        raise _BadRequest("empty_json_body")
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _BadRequest(f"invalid_json: {exc}") from exc
    if not isinstance(parsed, dict):
        raise _BadRequest("body_must_be_json_object")
    return parsed


def _parse_lease_sec(value: Any, default: float = DEFAULT_MESSAGE_LEASE_SEC) -> float:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _BadRequest("lease_sec_must_be_number")
    val = float(value)
    if val <= 0 or val > 3600:
        raise _BadRequest("lease_sec_out_of_range")
    return val


def validate_chosen_json(raw: Any) -> str:
    if not isinstance(raw, str):
        raise _BadRequest("chosen_json_must_be_string")
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise _BadRequest(f"invalid_chosen_json: {exc}") from exc
    if not isinstance(parsed, list):
        raise _BadRequest("chosen_json_must_be_json_array")
    chosen_ints = [_parse_int(x, "chosen", minimum=0) for x in parsed]
    return json.dumps(chosen_ints)


def _etag_matches(if_none_match: str | None, etag: str) -> bool:
    if not if_none_match:
        return False
    bare = etag.strip('"')
    for raw_token in if_none_match.split(","):
        token = raw_token.strip()
        if not token:
            continue
        if token == "*":
            return True
        if token.startswith(("W/", "w/")):
            token = token[2:].strip()
        if token == etag or token.strip('"') == bare:
            return True
    return False


__all__ = [
    "_etag_matches",
    "_parse_json_object",
    "_parse_lease_sec",
    "_read_bounded_body",
    "validate_chosen_json",
]
