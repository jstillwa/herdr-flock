"""Canonical core error classes and scalar validation helpers."""

from __future__ import annotations

from typing import Any


class BadRequestError(Exception):
    """Client input validation error mapped to HTTP 400."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class ConflictError(Exception):
    """Client conflict error mapped to HTTP 409."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


_BadRequest = BadRequestError
_Conflict = ConflictError


class CliError(RuntimeError):
    """Structured CLI error with exit code and JSON payload."""

    def __init__(self, message: str, *, payload: dict[str, Any] | None = None, exit_code: int = 1) -> None:
        super().__init__(message)
        self.payload = payload or {"error": message}
        self.exit_code = exit_code


class BeadsError(Exception):
    """Error returned by bd serve /v0 HTTP API or local bd CLI."""

    def __init__(
        self,
        status_code: int,
        detail: str,
        code: str = "error",
        payload: Any = None,
    ) -> None:
        super().__init__(f"Beads API error ({status_code}, {code}): {detail}")
        self.status_code = status_code
        self.code = code
        self.detail = detail
        self.payload = payload


def _format_hub_error_detail(status_code: int, detail: str, payload: Any) -> str:
    err_code = ""
    msg = ""
    if isinstance(payload, dict):
        err_code = str(payload.get("error") or payload.get("detail") or detail).strip()
        msg = str(payload.get("message") or "").strip()
    else:
        err_code = detail.strip()
    if err_code == "invalid_identity" or status_code == 400 and detail == "invalid_identity":
        hint = "Upgrade client to emit canonical 'core:<id>' identities."
        return f"{err_code}: {msg} ({hint})" if msg else f"{err_code} ({hint})"
    if err_code == "identity_unresolved":
        hint = "Run 'team config identity-repair' to inspect and repair legacy rows."
        return f"{err_code}: {msg} ({hint})" if msg else f"{err_code} ({hint})"
    if err_code == "identity_unavailable":
        hint = "Verify local 'hc server status --json' and 'hc machine ls --json' succeed."
        return f"{err_code}: {msg} ({hint})" if msg else f"{err_code} ({hint})"
    return detail


class HubError(Exception):
    """Error returned by the team-hub HTTP API."""

    def __init__(self, status_code: int, detail: str, payload: Any = None) -> None:
        formatted = _format_hub_error_detail(status_code, detail, payload)
        super().__init__(f"Hub API error ({status_code}): {formatted}")
        self.status_code = status_code
        self.detail = detail
        self.payload = payload


def parse_int(
    value: Any,
    field_name: str,
    *,
    default: int | None = None,
    minimum: int | None = None,
) -> int:
    if value is None:
        if default is not None:
            result = default
        else:
            raise BadRequestError(f"{field_name}_must_be_int")
    elif isinstance(value, bool):
        raise BadRequestError(f"{field_name}_must_be_int")
    elif isinstance(value, int):
        result = value
    elif isinstance(value, str):
        try:
            result = int(value.strip())
        except ValueError as exc:
            raise BadRequestError(f"{field_name}_must_be_int") from exc
    else:
        raise BadRequestError(f"{field_name}_must_be_int")

    if minimum is not None and result < minimum:
        raise BadRequestError(f"{field_name}_must_be_gte_{minimum}")
    return result


def parse_optional_int(value: Any, field_name: str, *, minimum: int | None = None) -> int | None:
    return None if value is None else parse_int(value, field_name, minimum=minimum)


def clamp_limit(limit: int, *, minimum: int = 1, maximum: int = 1000) -> int:
    return max(minimum, min(maximum, int(limit)))


def parse_bool(value: Any, field_name: str, *, default: bool | None = None) -> bool:
    if value is None:
        if default is not None:
            return default
        raise BadRequestError(f"{field_name}_must_be_bool")
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise BadRequestError(f"{field_name}_must_be_bool")


_parse_int = parse_int
_parse_optional_int = parse_optional_int
_clamp_limit = clamp_limit
_parse_bool = parse_bool

__all__ = [
    "BadRequestError",
    "BeadsError",
    "CliError",
    "ConflictError",
    "HubError",
    "_BadRequest",
    "_Conflict",
    "_clamp_limit",
    "_parse_bool",
    "_parse_int",
    "_parse_optional_int",
    "clamp_limit",
    "parse_bool",
    "parse_int",
    "parse_optional_int",
]
