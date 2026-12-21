"""HTTP request parsing and payload validation helpers for team-hub routes."""

from __future__ import annotations

import gzip
import json
import math
import threading
from collections.abc import Sequence
from typing import Any

from fastapi import Request
from fastapi.responses import Response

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


def _reject_json_constant(token: str) -> Any:
    raise _BadRequest(f"non_finite_json_number: {token}")


def _parse_finite_json_float(token: str) -> float:
    val = float(token)
    if not math.isfinite(val):
        raise _BadRequest(f"non_finite_json_number: {token}")
    return val


async def _parse_json_object(request: Request, *, allow_empty: bool = False) -> dict[str, Any]:
    raw = await request.body()
    if not raw or not raw.strip():
        if allow_empty:
            return {}
        raise _BadRequest("empty_json_body")
    try:
        parsed = json.loads(
            raw.decode("utf-8"),
            parse_constant=_reject_json_constant,
            parse_float=_parse_finite_json_float,
        )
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


def format_weak_etag(revision: int) -> str:
    """Format a revision-derived weak ETag (RFC 9110 encoding-agnostic validator)."""
    return f'W/"rev-{int(revision)}"'


def _extract_opaque_etag(raw: str) -> str | None:
    token = str(raw or "").strip()
    if not token:
        return None
    if token.startswith(("W/", "w/")):
        token = token[2:].strip()
    if len(token) < 2 or not (token.startswith('"') and token.endswith('"')):
        return None
    return token[1:-1]


def _etag_matches(if_none_match: str | None, etag: str) -> bool:
    if not if_none_match:
        return False
    target_opaque = _extract_opaque_etag(etag)
    if target_opaque is None:
        return False
    for raw_token in if_none_match.split(","):
        token = raw_token.strip()
        if not token:
            continue
        if token == "*":
            return True
        cand_opaque = _extract_opaque_etag(token)
        if cand_opaque is not None and cand_opaque == target_opaque:
            return True
    return False


def _parse_qvalue(raw: str) -> float:
    try:
        val = float(raw.strip())
    except ValueError:
        return 0.0
    if not math.isfinite(val) or val < 0.0 or val > 1.0:
        return 0.0
    return val


def _accepts_gzip(header_values: Sequence[str] | str | None) -> bool:
    """Return True if Accept-Encoding allows gzip per RFC 9110 q-value rules."""
    if header_values is None:
        return False
    raw_list = [header_values] if isinstance(header_values, str) else list(header_values)
    if not raw_list:
        return False

    gzip_q: float | None = None
    wildcard_q: float | None = None
    for header in raw_list:
        for item in str(header or "").split(","):
            part = item.strip()
            if not part:
                continue
            pieces = [p.strip() for p in part.split(";")]
            coding = pieces[0].lower()
            if not coding:
                continue
            q = 1.0
            for param in pieces[1:]:
                if "=" not in param:
                    continue
                key, val = param.split("=", 1)
                if key.strip().lower() == "q":
                    q = _parse_qvalue(val)
                    break
            if coding in ("gzip", "x-gzip"):
                gzip_q = q if gzip_q is None else max(gzip_q, q)
            elif coding == "*":
                wildcard_q = q if wildcard_q is None else max(wildcard_q, q)

    if gzip_q is not None:
        return gzip_q > 0.0
    return wildcard_q is not None and wildcard_q > 0.0


def merge_vary_header(headers: dict[str, str], token: str = "Accept-Encoding") -> dict[str, str]:
    """Return a copy of headers with `token` present in Vary without clobbering existing values."""
    out = dict(headers)
    existing_key = next((k for k in out if k.lower() == "vary"), None)
    if existing_key is None:
        out["Vary"] = token
        return out
    parts = [p.strip() for p in str(out[existing_key]).split(",") if p.strip()]
    if not any(p.lower() == token.lower() for p in parts):
        parts.append(token)
    out[existing_key] = ", ".join(parts)
    return out


def json_response_maybe_gzip(
    request: Request,
    content: Any,
    *,
    headers: dict[str, str],
    min_size: int = 1024,
    compresslevel: int = 5,
    gz_cache: dict[str, Any] | None = None,
    gz_cache_lock: threading.Lock | None = None,
    cache_key: Any = None,
) -> Response:
    """Serialize JSON and gzip it when negotiated via Accept-Encoding and >= min_size."""
    body = json.dumps(
        content,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    resp_headers = merge_vary_header(headers, "Accept-Encoding")
    accept_vals = request.headers.getlist("accept-encoding")
    if len(body) >= min_size and _accepts_gzip(accept_vals):
        gz_body: bytes | None = None
        if gz_cache is not None and cache_key is not None:
            if gz_cache_lock is not None:
                with gz_cache_lock:
                    if gz_cache.get("key") == cache_key and gz_cache.get("raw") == body:
                        gz_body = gz_cache.get("gz")
            elif gz_cache.get("key") == cache_key and gz_cache.get("raw") == body:
                gz_body = gz_cache.get("gz")
        if gz_body is None:
            gz_body = gzip.compress(body, compresslevel=compresslevel, mtime=0)
            if gz_cache is not None and cache_key is not None:
                if gz_cache_lock is not None:
                    with gz_cache_lock:
                        gz_cache["key"] = cache_key
                        gz_cache["raw"] = body
                        gz_cache["gz"] = gz_body
                else:
                    gz_cache["key"] = cache_key
                    gz_cache["raw"] = body
                    gz_cache["gz"] = gz_body
        resp_headers["Content-Encoding"] = "gzip"
        return Response(
            content=gz_body,
            status_code=200,
            media_type="application/json",
            headers=resp_headers,
        )
    return Response(
        content=body,
        status_code=200,
        media_type="application/json",
        headers=resp_headers,
    )


__all__ = [
    "_accepts_gzip",
    "_etag_matches",
    "_parse_finite_json_float",
    "_parse_json_object",
    "_parse_lease_sec",
    "_read_bounded_body",
    "_reject_json_constant",
    "format_weak_etag",
    "json_response_maybe_gzip",
    "merge_vary_header",
    "validate_chosen_json",
]
