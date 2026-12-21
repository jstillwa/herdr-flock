"""Apply/Skip and auto-promotion execution for Shepherd weekly memory upkeep."""

from __future__ import annotations

import logging
import posixpath
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from herdr_team._repo_knowledge_git import (
    commit_allowed_files,
    read_contained_project_doc,
    resolve_contained_project_doc,
    write_contained_project_doc,
)
from herdr_team._repo_knowledge_md import update_project_agents_index
from herdr_team._worktree_probe import GIT_STATUS_PORCELAIN_ALL
from herdr_team.agents import validate_agent_slug
from herdr_team.core.errors import _BadRequest, _Conflict
from herdr_team.core.time import _utc_iso

logger = logging.getLogger(__name__)

_IGNORED_GIT_BRANCHES = frozenset({"main", "master"})


def normalize_rel_project_doc(raw_path: str) -> str:
    """Validate and normalize a relative markdown path inside `.agent/project/`."""
    clean = str(raw_path or "").strip().replace("\\", "/")
    while clean.startswith("./"):
        clean = clean[2:]
    if not clean or clean.startswith("/") or "\x00" in clean:
        raise ValueError(f"Invalid .agent/project path: {raw_path!r}")
    norm = posixpath.normpath(clean)
    if norm == ".agent/project" or not norm.startswith(".agent/project/") or ".." in norm.split("/"):
        raise ValueError(f"Target path must be inside .agent/project/: {raw_path!r}")
    if not norm.endswith(".md"):
        raise ValueError(f"Target path must be a markdown file under .agent/project/: {raw_path!r}")
    return norm


def _is_integration_branch(branch: str, configured: str = "") -> bool:
    clean = (branch or "").strip()
    if not clean or clean == "HEAD":
        return False
    if configured and clean == configured.strip():
        return True
    return clean in _IGNORED_GIT_BRANCHES or clean.startswith("integration/")


def _run_git(repo_dir: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )


def _is_repo_allowlisted(repo_dir: Path, allowed_repos: Sequence[str] | None) -> bool:
    if allowed_repos is None:
        return True
    try:
        resolved_target = repo_dir.resolve()
    except OSError:
        return False
    for raw in allowed_repos:
        clean = str(raw or "").strip()
        if not clean:
            continue
        try:
            if resolved_target == Path(clean).expanduser().resolve():
                return True
        except OSError:
            continue
    return False


def _extract_allowed_repos(proposal: Mapping[str, Any]) -> list[str]:
    payload_obj = proposal.get("payload")
    if not isinstance(payload_obj, Mapping):
        return []
    raw_list = payload_obj.get("allowed_repos")
    if isinstance(raw_list, (list, tuple)):
        return [str(r).strip() for r in raw_list if str(r or "").strip()]
    fallback_repo = str(payload_obj.get("repo") or "").strip()
    return [fallback_repo] if fallback_repo else []


def promote_project_knowledge(
    promotion: Mapping[str, Any],
    *,
    store: Any = None,
    project: str = "",
    integration_branch: str = "",
    bead_id: str = "",
    allowed_repos: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Write project-specific knowledge into `.agent/project/` and commit alone, or hold if unsafe/contradictory."""
    raw_repo = str(promotion.get("repo") or "").strip()
    raw_target = str(promotion.get("target_path") or "").strip()
    section = str(promotion.get("section") or "Promoted Rules").strip() or "Promoted Rules"
    content = str(promotion.get("content") or "").strip()
    summary = str(promotion.get("summary") or "promote project knowledge").strip()

    try:
        rel_path = normalize_rel_project_doc(raw_target)
    except ValueError as exc:
        return {"status": "held", "reason": str(exc), "target_path": raw_target}

    if not content:
        return {"status": "held", "reason": "empty_promotion_content", "target_path": rel_path}
    if not raw_repo:
        return {"status": "held", "reason": "missing_repo_path", "target_path": rel_path}

    repo_dir = Path(raw_repo).expanduser()
    if not _is_repo_allowlisted(repo_dir, allowed_repos):
        return {"status": "held", "reason": "repo_not_allowlisted", "target_path": rel_path, "repo": raw_repo}
    if not repo_dir.is_dir():
        return {"status": "held", "reason": "repo_not_found", "target_path": rel_path, "repo": raw_repo}

    inside = _run_git(repo_dir, ["rev-parse", "--is-inside-work-tree"])
    if inside.returncode != 0 or inside.stdout.strip().lower() != "true":
        return {"status": "held", "reason": "not_a_git_repo", "target_path": rel_path, "repo": str(repo_dir)}

    status_proc = _run_git(repo_dir, list(GIT_STATUS_PORCELAIN_ALL[1:]))
    if status_proc.returncode != 0 or status_proc.stdout.strip():
        return {"status": "held", "reason": "dirty_working_tree", "target_path": rel_path, "repo": str(repo_dir)}

    branch_proc = _run_git(repo_dir, ["rev-parse", "--abbrev-ref", "HEAD"])
    branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else ""
    if not _is_integration_branch(branch, integration_branch):
        return {
            "status": "held",
            "reason": "not_on_integration_branch",
            "branch": branch,
            "target_path": rel_path,
            "repo": str(repo_dir),
        }

    try:
        abs_target = resolve_contained_project_doc(repo_dir, rel_path)
    except ValueError:
        return {"status": "held", "reason": "path_escapes_agent_project", "target_path": rel_path}

    is_new_file = not abs_target.exists()
    if is_new_file:
        new_text = f"# {Path(rel_path).stem}\n\n## {section}\n\n{content}\n"
        prev_doc: str | None = None
    else:
        try:
            existing_text = read_contained_project_doc(repo_dir, rel_path)
        except (ValueError, OSError):
            return {"status": "held", "reason": "path_escapes_agent_project", "target_path": rel_path}
        if content in existing_text:
            return {"status": "unchanged", "target_path": rel_path, "repo": str(repo_dir)}
        section_header = f"## {section}"
        if section_header in existing_text:
            if store is not None:
                store.create_copilot_proposal(
                    kind="context_rule",
                    title=f"Review promoted section ({rel_path})",
                    summary=f"Proposed update to existing section '{section}' in {rel_path}: {content}",
                    recommended_action="create_rule",
                    payload={
                        "name": f"Review {rel_path} ({section})",
                        "body": content,
                        "scope_type": "project" if project else "global",
                        "scope_value": project,
                        "priority": 100,
                        "target_path": rel_path,
                        "repo": str(repo_dir),
                    },
                    project=project,
                    bead_id=bead_id,
                    agent="shepherd",
                )
            return {
                "status": "held",
                "reason": "contradiction_or_existing_section",
                "target_path": rel_path,
                "repo": str(repo_dir),
            }
        new_text = existing_text.rstrip() + f"\n\n{section_header}\n\n{content}\n"
        prev_doc = existing_text

    files_to_write: dict[str, str] = {rel_path: new_text}
    previous_contents: dict[str, str | None] = {rel_path: prev_doc}
    idx_path = repo_dir / "PROJECT_AGENTS.md"
    if is_new_file and not idx_path.is_symlink() and idx_path.is_file():
        old_idx = idx_path.read_text(encoding="utf-8")
        new_idx, idx_changed = update_project_agents_index(old_idx, doc_path=rel_path, purpose=summary)
        if idx_changed:
            files_to_write["PROJECT_AGENTS.md"] = new_idx
            previous_contents["PROJECT_AGENTS.md"] = old_idx

    msg = f"docs(agent): {summary} [{bead_id}]" if bead_id else f"docs(agent): {summary}"
    try:
        full_sha = commit_allowed_files(
            str(repo_dir),
            files_to_write,
            previous_contents,
            commit_message=msg,
        )
    except Exception as exc:
        return {"status": "held", "reason": f"git_commit_failed: {exc}", "target_path": rel_path}
    return {
        "status": "committed",
        "commit": full_sha[:12],
        "path": rel_path,
        "repo": str(repo_dir),
    }


def _apply_doc_rewrite(
    entry: Mapping[str, Any],
    *,
    integration_branch: str = "",
    allowed_repos: Sequence[str] | None = None,
) -> dict[str, Any]:
    raw_repo = str(entry.get("repo") or "").strip()
    raw_path = str(entry.get("path") or "").strip()
    rel_path = normalize_rel_project_doc(raw_path)
    if not raw_repo:
        raise ValueError("missing_repo_path")
    repo_dir = Path(raw_repo).expanduser()
    if not _is_repo_allowlisted(repo_dir, allowed_repos):
        raise ValueError("repo_not_allowlisted")
    abs_target = resolve_contained_project_doc(repo_dir, rel_path)
    if not abs_target.is_file():
        raise ValueError(f"doc_not_found: {rel_path}")

    current = read_contained_project_doc(repo_dir, rel_path)
    expected_orig = str(entry.get("original_md") or "")
    if expected_orig and current != expected_orig:
        raise ValueError(f"doc_modified_since_proposal: {rel_path}")

    proposed_md = str(entry.get("proposed_md") or "")
    committed_sha = ""
    inside = _run_git(repo_dir, ["rev-parse", "--is-inside-work-tree"])
    if inside.returncode == 0 and inside.stdout.strip().lower() == "true":
        branch_proc = _run_git(repo_dir, ["rev-parse", "--abbrev-ref", "HEAD"])
        branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else ""
        status_proc = _run_git(repo_dir, list(GIT_STATUS_PORCELAIN_ALL[1:]))
        is_clean = status_proc.returncode == 0 and not status_proc.stdout.strip()
        if is_clean and _is_integration_branch(branch, integration_branch):
            full_sha = commit_allowed_files(
                str(repo_dir),
                {rel_path: proposed_md},
                {rel_path: current},
                commit_message=f"docs(agent): rewrite {Path(rel_path).name} to current truth",
            )
            committed_sha = full_sha[:12]
            return {"path": rel_path, "repo": str(repo_dir), "commit": committed_sha}

    write_contained_project_doc(repo_dir, rel_path, proposed_md)
    return {"path": rel_path, "repo": str(repo_dir), "commit": committed_sha}


def _apply_role_upkeep_item(
    store: Any,
    proposal_id: str,
    *,
    clean_key: str,
    entry: Mapping[str, Any],
    proj: str,
    allowed_repos: Sequence[str],
    integration_branch: str,
    decision_note: str,
    now_iso: str,
    claim_payload: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    agent = validate_agent_slug(clean_key)
    expected_orig = str(entry.get("original_md") or "")
    proposed_md = str(entry.get("proposed_md") or "")
    promo_results: list[dict[str, Any]] = []
    try:
        cur_state = store.get_agent_state(agent, scope="global")
        cur_md = str((cur_state or {}).get("memory_md") or "")
        if cur_md != expected_orig:
            raise _Conflict(f"role_memory_modified_since_proposal: {agent}")

        # Run project promotions BEFORE stripping/overwriting role memory so held rules are never lost.
        promo_results = [
            promote_project_knowledge(
                promo,
                store=store,
                project=proj,
                integration_branch=integration_branch,
                allowed_repos=allowed_repos,
            )
            for promo in (entry.get("project_promotions") or ())
            if isinstance(promo, Mapping)
        ]
        held_promos = [p for p in promo_results if str(p.get("status") or "") not in ("committed", "unchanged")]
        if held_promos:
            held_reason = "; ".join(
                f"{p.get('target_path') or '?'}: {p.get('reason') or p.get('status') or 'held'}" for p in held_promos
            )
            fin = store.finish_memory_upkeep_item(
                proposal_id,
                item_type="role",
                key=clean_key,
                item_status="held",
                updates={"promotion_results": promo_results, "error": f"promotion_held: {held_reason}"},
                decision_note=decision_note,
            )
            return "ok", fin or claim_payload

        store.upsert_agent_state(
            agent,
            scope="global",
            memory_md=proposed_md,
            expected_memory_md=expected_orig,
        )
    except Exception as exc:
        logger.warning("Failed to apply role memory upkeep for %s: %s", agent, exc)
        fin = store.finish_memory_upkeep_item(
            proposal_id,
            item_type="role",
            key=clean_key,
            item_status="failed",
            updates={"promotion_results": promo_results, "error": str(exc)},
            decision_note=decision_note,
        )
        return "failed", {"detail": str(exc), **(fin or {})}

    fin = store.finish_memory_upkeep_item(
        proposal_id,
        item_type="role",
        key=clean_key,
        item_status="applied",
        updates={"applied_at": now_iso, "promotion_results": promo_results, "error": ""},
        decision_note=decision_note,
    )
    return "ok", fin or claim_payload


def apply_memory_upkeep_item(
    store: Any,
    proposal_id: str,
    *,
    item_type: str,
    key: str,
    action: str,
    integration_branch: str = "",
    decision_note: str = "",
) -> tuple[str, dict[str, Any]]:
    """Apply or skip a single role or .agent/project/ doc entry in a memory_upkeep proposal."""
    clean_type = (item_type or "").strip().lower()
    clean_key = (key or "").strip()
    clean_action = (action or "").strip().lower()
    if clean_type not in ("role", "doc"):
        raise _BadRequest(f"invalid_upkeep_item_type: {item_type}")
    if clean_action not in ("apply", "skip"):
        raise _BadRequest(f"invalid_upkeep_action: {action}")
    if not clean_key:
        raise _BadRequest("upkeep item key is required")

    claim_status, claim_payload = store.claim_memory_upkeep_item(
        proposal_id,
        item_type=clean_type,
        key=clean_key,
        action=clean_action,
        decision_note=decision_note,
    )
    if claim_status in ("not_found", "item_not_found"):
        return "not_found", {"detail": claim_status}
    if claim_status in ("not_pending", "item_not_pending"):
        return "not_pending", {"detail": claim_status, **claim_payload}

    if clean_action == "skip":
        return "ok", claim_payload

    entry = dict(claim_payload["item"])
    proposal = dict(claim_payload["proposal"])
    proj = str(proposal.get("project") or (proposal.get("payload") or {}).get("project") or "").strip()
    allowed_repos = _extract_allowed_repos(proposal)
    now_iso = _utc_iso()

    if clean_type == "role":
        return _apply_role_upkeep_item(
            store,
            proposal_id,
            clean_key=clean_key,
            entry=entry,
            proj=proj,
            allowed_repos=allowed_repos,
            integration_branch=integration_branch,
            decision_note=decision_note,
            now_iso=now_iso,
            claim_payload=claim_payload,
        )

    try:
        doc_res = _apply_doc_rewrite(
            entry,
            integration_branch=integration_branch,
            allowed_repos=allowed_repos,
        )
    except Exception as exc:
        logger.warning("Failed to apply doc rewrite %s: %s", clean_key, exc)
        fin = store.finish_memory_upkeep_item(
            proposal_id,
            item_type="doc",
            key=clean_key,
            item_status="failed",
            updates={"error": str(exc)},
            decision_note=decision_note,
        )
        return "failed", {"detail": str(exc), **(fin or {})}

    fin = store.finish_memory_upkeep_item(
        proposal_id,
        item_type="doc",
        key=clean_key,
        item_status="applied",
        updates={"applied_at": now_iso, "commit": str(doc_res.get("commit") or ""), "error": ""},
        decision_note=decision_note,
    )
    return "ok", fin or claim_payload


__all__ = [
    "apply_memory_upkeep_item",
    "normalize_rel_project_doc",
    "promote_project_knowledge",
]
