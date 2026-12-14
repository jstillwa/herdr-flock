"""Herdr Space adoption helpers for Team Leads and standalone single agents."""

from __future__ import annotations

import uuid
from typing import Any

from herdr_team.herdr import HcRunner, hc_get, hc_ls

_MAX_SPACE_PROBES = 8


def should_adopt_herdr_space(*, is_lead: bool, effective_parent: str) -> bool:
    """Return True for Team Leads and standalone agents (not subordinate team workers)."""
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


def _find_matching_space_id(
    *,
    repo_path: str,
    target_cwd: str,
    hc_on: str | None,
    hc_runner: HcRunner | None,
) -> str:
    repo_norm = _normalize_match_path(repo_path)
    target_norm = _normalize_match_path(target_cwd)
    if not repo_norm and not target_norm:
        return ""
    try:
        snapshot = hc_ls(all_terminals=False, runner=hc_runner)
    except Exception:
        return ""
    terminals = snapshot.get("terminals") if isinstance(snapshot, dict) else None
    if not isinstance(terminals, list):
        return ""

    candidates: list[tuple[int, str, str]] = []
    for term in terminals:
        if not isinstance(term, dict):
            continue
        state = str(term.get("state") or "live").strip().lower()
        if state == "finished":
            continue
        addr = str(term.get("address") or "").strip()
        if not _matches_target_machine(addr, hc_on):
            continue
        term_cwd = _normalize_match_path(str(term.get("cwd") or ""))
        score = _path_match_score(term_cwd, repo_norm, target_norm)
        if score <= 0:
            continue
        inline_space = _extract_local_space_id(term)
        candidates.append((score, addr, inline_space))

    candidates.sort(key=lambda item: (-item[0], item[1]))
    for _score, addr, inline_space in candidates[:_MAX_SPACE_PROBES]:
        if inline_space:
            return inline_space
        try:
            info = hc_get(addr, runner=hc_runner)
        except Exception:
            continue
        found = _extract_local_space_id(info)
        if found:
            return found
    return ""


def resolve_herdr_space_labels(
    *,
    is_lead: bool,
    effective_parent: str,
    repo_path: str,
    target_cwd: str,
    hc_on: str | None,
    hc_runner: HcRunner | None = None,
) -> dict[str, str]:
    """Return `herdr.space` and `herdr.tab` labels for Leads and standalone agents."""
    if not should_adopt_herdr_space(is_lead=is_lead, effective_parent=effective_parent):
        return {}
    space_id = _find_matching_space_id(
        repo_path=repo_path,
        target_cwd=target_cwd,
        hc_on=hc_on,
        hc_runner=hc_runner,
    )
    if not space_id:
        space_id = f"sp{uuid.uuid4().hex}"
    return {
        "herdr.space": space_id,
        "herdr.tab": f"tb{uuid.uuid4().hex}",
    }
