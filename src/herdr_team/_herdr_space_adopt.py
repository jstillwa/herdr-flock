"""Herdr Space adoption helpers for Team Leads and standalone single agents."""

from __future__ import annotations

import re
import subprocess
import uuid
from collections.abc import Iterator
from typing import Any

from herdr_team._terminal_helpers import is_live_terminal
from herdr_team.core.errors import CliError
from herdr_team.herdr import HcRunner, HerdrError, hc_get, hc_ls
from herdr_team.identity import (
    IdentityContext,
    IdentityError,
    discover_identity_context,
    parse_canonical_terminal,
)

_MAX_SPACE_PROBES = 8
_SPACE_PREFIX_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")
_SPACE_BARE_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_HC_PROBE_ERRORS = (HerdrError, OSError, subprocess.SubprocessError, ValueError)


def should_adopt_herdr_space(*, is_lead: bool, effective_parent: str, adopt_space: bool = True) -> bool:
    """Return True for Team Leads and standalone agents (not subordinate team workers)."""
    if not adopt_space:
        return False
    if is_lead:
        return True
    parent = (effective_parent or "").strip().lower()
    return not parent or parent == "human"


def _normalize_match_path(raw: str) -> str:
    clean = str(raw or "").strip().replace("\\", "/")
    if len(clean) > 1:
        clean = clean.rstrip("/")
    if len(clean) >= 2 and clean[1] == ":" and clean[0].isalpha():
        return clean.lower()
    return clean


def _strip_machine_prefix(space_id: str) -> str:
    clean = str(space_id or "").strip()
    if "/" in clean:
        return clean.rsplit("/", 1)[-1].strip()
    return clean


def _matches_target_machine(addr: str, hc_on: str | None) -> bool:
    clean_addr = str(addr or "").strip()
    if not clean_addr:
        return False
    target = str(hc_on or "").strip()
    if not target or target == "local":
        return "/" not in clean_addr or clean_addr.startswith("local/")
    return clean_addr.startswith(f"{target}/")


def _path_match_score(term_cwd: str, repo_norm: str, target_norm: str) -> int:
    if not term_cwd:
        return 0
    if repo_norm and term_cwd == repo_norm:
        return 4000 + len(repo_norm)
    if target_norm and term_cwd == target_norm:
        return 3000 + len(target_norm)
    if repo_norm and term_cwd.startswith(f"{repo_norm}/"):
        return 2000 + len(repo_norm)
    if target_norm and term_cwd.startswith(f"{target_norm}/"):
        return 1500 + len(target_norm)
    return 0


def _extract_local_space_id(info: dict[str, Any] | None) -> str:
    if not isinstance(info, dict):
        return ""
    labels = info.get("labels")
    raw = ""
    if isinstance(labels, dict):
        raw = str(labels.get("herdr.space") or "").strip()
    if not raw:
        raw = str(info.get("space") or "").strip()
    return _strip_machine_prefix(raw)


def _live_space_id(info: dict[str, Any] | None) -> str:
    """Return Herdr's live `space` field (machine prefix stripped), falling back to the `herdr.space` label."""
    if not isinstance(info, dict):
        return ""
    live = info.get("space")
    live_id = _strip_machine_prefix(live) if isinstance(live, str) else ""
    return live_id or _extract_local_space_id(info)


def _live_terminal_entries(snapshot: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Return live terminal records from an `hc ls` snapshot (shared liveness filter for space lookups)."""
    terminals = snapshot.get("terminals") if isinstance(snapshot, dict) else None
    if not isinstance(terminals, list):
        return []
    return [term for term in terminals if isinstance(term, dict) and is_live_terminal(term)]


def _live_terminals_on_machine(
    snapshot: dict[str, Any] | None, *, hc_on: str | None, ctx: IdentityContext | None, target: str = ""
) -> list[tuple[str, dict[str, Any]]]:
    """Return `(probe route, record)` for live `hc ls` terminals on the launch machine.

    With `ctx`, addresses are identity-normalized and matched against canonical `target`; without it the raw
    `hc_on` address-prefix match applies.
    """
    found: list[tuple[str, dict[str, Any]]] = []
    for term in _live_terminal_entries(snapshot):
        addr = str(term.get("address") or "").strip()
        if ctx is None:
            if _matches_target_machine(addr, hc_on):
                found.append((addr, term))
            continue
        try:
            canonical = ctx.normalize_terminal(addr)
            if parse_canonical_terminal(canonical)[0] == target:
                found.append((ctx.route_for_terminal(canonical), term))
        except IdentityError:
            continue
    return found


def _probe_space_ids_checked(routes: list[str], cap: int, hc_runner: HcRunner | None) -> tuple[list[str], list[str]]:
    """Return `(found_space_ids, probe_errors)` probing at most `cap` routes in order."""
    found: list[str] = []
    errors: list[str] = []
    for route_addr in routes[:cap]:
        try:
            info = hc_get(route_addr, runner=hc_runner)
        except _HC_PROBE_ERRORS as exc:
            errors.append(f"{route_addr}: {exc}")
            continue
        space_id = _live_space_id(info) if is_live_terminal(info) else ""
        if space_id:
            found.append(space_id)
    return found, errors


def _probe_space_ids(routes: list[str], cap: int, hc_runner: HcRunner | None) -> Iterator[str]:
    """Yield the space ID of each live terminal `hc get` resolves, probing at most `cap` routes in order."""
    found, _ = _probe_space_ids_checked(routes, cap, hc_runner)
    yield from found


def _find_matching_space_id(
    *,
    repo_path: str,
    target_cwd: str,
    hc_on: str | None,
    hc_runner: HcRunner | None,
    identity_ctx: IdentityContext | None = None,
) -> str:
    repo_norm = _normalize_match_path(repo_path)
    target_norm = _normalize_match_path(target_cwd)
    if not repo_norm and not target_norm:
        return ""
    ctx, target = identity_ctx, ""
    if ctx is not None:
        try:
            target = ctx.normalize_machine((hc_on or "").strip() or "local")
        except IdentityError:
            ctx = None
    try:
        snapshot = hc_ls(all_terminals=False, runner=hc_runner)
    except Exception:
        return ""

    candidates: list[tuple[int, str, str]] = []
    for route_addr, term in _live_terminals_on_machine(snapshot, hc_on=hc_on, ctx=ctx, target=target):
        term_cwd = _normalize_match_path(str(term.get("cwd") or ""))
        score = _path_match_score(term_cwd, repo_norm, target_norm)
        if score > 0:
            candidates.append((score, route_addr, _extract_local_space_id(term)))

    candidates.sort(key=lambda item: (-item[0], item[1]))
    top = candidates[:_MAX_SPACE_PROBES]
    # Probe in score order up to the first candidate whose `hc ls` record already names its space.
    first_inline = next((idx for idx, item in enumerate(top) if item[2]), len(top))
    probed = next(_probe_space_ids([item[1] for item in top[:first_inline]], _MAX_SPACE_PROBES, hc_runner), "")
    return probed or (top[first_inline][2] if first_inline < len(top) else "")


def _space_error(message: str, error: str, **extra: str) -> CliError:
    return CliError(message, payload={"error": error, "detail": message, **extra}, exit_code=2)


def validate_herdr_space_id(raw: str) -> tuple[str, str]:
    """Split `[machine/]space_id` into `(machine_prefix, bare_id)`, rejecting unsafe or malformed IDs."""
    text = raw if isinstance(raw, str) else ""
    prefix, sep, bare = text.rpartition("/")
    bad_prefix = bool(sep) and (not _SPACE_PREFIX_RE.fullmatch(prefix) or ".." in prefix or prefix == ".")
    if bad_prefix or not _SPACE_BARE_RE.fullmatch(bare):
        raise _space_error(
            "Invalid Herdr space id: expected [MACHINE/]SPACE_ID where SPACE_ID uses only letters, digits, "
            "'_' or '-' (max 64 chars)",
            "invalid_space_id",
        )
    return prefix, bare


def _normalize_space_machine(raw_machine: str, ctx: IdentityContext) -> str:
    """Normalize `local`, alias, `core:<id>`, or the local core hostname into canonical `core:<id>`."""
    clean = (raw_machine or "").strip()
    try:
        return ctx.normalize_machine(clean)
    except IdentityError:
        raise _space_error(f"Unknown machine '{clean}' for --space", "unknown_space_machine", machine=clean) from None


def _space_label_queries(bare_id: str, target: str, ctx: IdentityContext) -> list[str]:
    """Return `herdr.space` label values to query: bare ID, plus `<route>/<bare>` for a remote target."""
    try:
        route = ctx.route_for_machine(target)
    except IdentityError:
        route = None
    return [f"herdr.space={bare_id}"] + ([f"herdr.space={route}/{bare_id}"] if route else [])


def _space_has_live_terminal(bare_id: str, target: str, ctx: IdentityContext, hc_runner: HcRunner | None) -> bool:
    labeled_unknown: list[str] = []
    seen_unknown: set[str] = set()
    probe_errors: list[str] = []
    try:
        for label in _space_label_queries(bare_id, target, ctx):
            labeled = hc_ls(all_terminals=False, label=label, runner=hc_runner)
            for route_addr, term in _live_terminals_on_machine(labeled, hc_on=None, ctx=ctx, target=target):
                inline_space = _strip_machine_prefix(term["space"]) if isinstance(term.get("space"), str) else ""
                if inline_space == bare_id:
                    return True
                if not inline_space and route_addr not in seen_unknown:
                    seen_unknown.add(route_addr)
                    labeled_unknown.append(route_addr)
        if labeled_unknown:
            found_labeled, label_errs = _probe_space_ids_checked(labeled_unknown, _MAX_SPACE_PROBES, hc_runner)
            if bare_id in found_labeled:
                return True
            probe_errors.extend(label_errs)
        candidates = _live_terminals_on_machine(
            hc_ls(all_terminals=False, runner=hc_runner), hc_on=None, ctx=ctx, target=target
        )
    except _HC_PROBE_ERRORS as exc:
        raise CliError(
            f"Could not verify Herdr space '{bare_id}': {exc}",
            payload={"error": "space_verification_failed", "detail": str(exc), "space": bare_id},
            exit_code=1,
        ) from exc
    # `hc ls` omits labels or may return stale `herdr.space` labels; trust live `space` over labels and probe unknowns.
    unknown: list[str] = []
    for route_addr, term in candidates:
        inline_space = _strip_machine_prefix(term["space"]) if isinstance(term.get("space"), str) else ""
        if inline_space == bare_id:
            return True
        if not inline_space and route_addr not in seen_unknown:
            seen_unknown.add(route_addr)
            unknown.append(route_addr)
    rem_cap = max(0, _MAX_SPACE_PROBES - len(labeled_unknown))
    if unknown and rem_cap > 0:
        found_ids, extra_errs = _probe_space_ids_checked(unknown, rem_cap, hc_runner)
        if bare_id in found_ids:
            return True
        probe_errors.extend(extra_errs)
    if probe_errors:
        raise CliError(
            f"Could not verify Herdr space '{bare_id}': {probe_errors[0]}",
            payload={"error": "space_verification_failed", "detail": "; ".join(probe_errors), "space": bare_id},
            exit_code=1,
        )
    return False


def verify_explicit_herdr_space(
    *,
    raw_space_id: str,
    hc_on: str | None,
    identity_ctx: IdentityContext | None,
    hc_runner: HcRunner | None,
) -> str:
    """Return the bare space ID after verifying a live terminal in that space exists on machine `hc_on`."""
    prefix, bare_id = validate_herdr_space_id(raw_space_id)
    ctx = identity_ctx or discover_identity_context(hc_runner=hc_runner)
    target_label = (hc_on or "").strip() or "local"
    target = _normalize_space_machine(target_label, ctx)
    if prefix and _normalize_space_machine(prefix, ctx) != target:
        raise _space_error(
            f"Herdr space '{raw_space_id}' is not on the launch machine '{target_label}'",
            "space_machine_mismatch",
            space=raw_space_id,
            machine=target_label,
        )
    if not _space_has_live_terminal(bare_id, target, ctx, hc_runner):
        raise _space_error(
            f"Herdr space '{raw_space_id}' was not found on machine '{target_label}'",
            "space_not_found",
            space=raw_space_id,
            machine=target_label,
        )
    return bare_id


def herdr_space_labels(space_id: str) -> dict[str, str]:
    """Return labels attaching a new terminal as a fresh tab in Herdr space `space_id`."""
    return {"herdr.space": space_id, "herdr.tab": f"tb{uuid.uuid4().hex}"}


def verify_spawned_space_attachment(
    route_addr: str,
    expected_bare_space: str,
    *,
    hc_runner: HcRunner | None,
) -> bool:
    """Return True when `hc get` confirms the spawned terminal sits in `expected_bare_space`.

    Herdr's live `space` field wins over the `herdr.space` label, which `hc run` echoes even when Herdr
    Desktop placed the terminal elsewhere; the label is only a fallback when `space` is absent or empty.
    """
    expected = _strip_machine_prefix(expected_bare_space)
    if not expected:
        return False
    try:
        info = hc_get(route_addr, runner=hc_runner)
    except _HC_PROBE_ERRORS:
        return False
    return _live_space_id(info) == expected


def resolve_herdr_space_labels(
    *,
    is_lead: bool,
    effective_parent: str,
    repo_path: str,
    target_cwd: str,
    hc_on: str | None,
    hc_runner: HcRunner | None = None,
    explicit_space_id: str | None = None,
    identity_ctx: IdentityContext | None = None,
    space_verified: bool = False,
    adopt_space: bool = True,
) -> dict[str, str]:
    """Return `herdr.space` and `herdr.tab` labels for Leads and standalone agents.

    An `explicit_space_id` is verified live on `hc_on` unless `space_verified` says the caller already did.
    """
    if not should_adopt_herdr_space(is_lead=is_lead, effective_parent=effective_parent, adopt_space=adopt_space):
        return {}
    if explicit_space_id and space_verified:
        return herdr_space_labels(validate_herdr_space_id(explicit_space_id)[1])
    if explicit_space_id:
        return herdr_space_labels(
            verify_explicit_herdr_space(
                raw_space_id=explicit_space_id, hc_on=hc_on, identity_ctx=identity_ctx, hc_runner=hc_runner
            )
        )
    space_id = _find_matching_space_id(
        repo_path=repo_path,
        target_cwd=target_cwd,
        hc_on=hc_on,
        hc_runner=hc_runner,
        identity_ctx=identity_ctx,
    )
    return herdr_space_labels(space_id or f"sp{uuid.uuid4().hex}")
