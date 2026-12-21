"""Auto-promote repo knowledge into `.agent/project/` with contradiction hold-back and git isolation."""

from __future__ import annotations

import difflib
import hashlib
from pathlib import PurePosixPath
from typing import Any

from herdr_team._repo_knowledge_git import (
    commit_allowed_files,
    inspect_repo_knowledge_readiness,
    is_allowed_repo_knowledge_commit_path,
    read_repo_files,
    resolve_repo_main_branch,
    resolve_target_repo_and_machine,
)
from herdr_team._repo_knowledge_md import (
    apply_knowledge_rewrite,
    detect_contradiction,
    parse_repo_knowledge_markdown,
    read_repo_knowledge_source,
    update_project_agents_index,
    validate_repo_knowledge_path,
)
from herdr_team.config import TeamConfig
from herdr_team.core.errors import CliError
from herdr_team.herdr import HcRunner
from herdr_team.identity import (
    IdentityContext,
    IdentityError,
    is_canonical_machine,
    resolve_observer_machine_route,
)


def _content_sha256(text: str | None) -> str:
    if text is None:
        return ""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _check_base_doc_cas(
    *,
    path: str,
    expected_base_sha256: str | None,
    expected_is_new_doc: bool,
    current_doc: str | None,
    is_contradiction: bool,
) -> str | None:
    if expected_base_sha256 is None:
        if is_contradiction:
            return f"doc_modified_since_proposal: {path}"
        return None
    actual_is_new = current_doc is None
    actual_sha = _content_sha256(current_doc)
    if actual_is_new != expected_is_new_doc or actual_sha != expected_base_sha256:
        return f"doc_modified_since_proposal: {path}"
    return None


def _build_diff_preview(path: str, old_text: str | None, new_text: str) -> str:
    old_lines = [] if old_text is None else old_text.splitlines()
    new_lines = new_text.splitlines()
    diff = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=f"a/{path}" if old_text is not None else "/dev/null",
            tofile=f"b/{path}",
            lineterm="",
            n=2,
        )
    )
    text = "\n".join(diff) if diff else new_text
    if len(text) > 2500:
        return text[:2497].rstrip() + "..."
    return text


def _prepare_write_plan(
    *,
    repo: str,
    spec: dict[str, Any],
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> dict[str, Any]:
    target_path = spec["path"]
    previous = read_repo_files(repo, [target_path, "PROJECT_AGENTS.md"], machine=machine, runner=runner)
    old_doc = previous.get(target_path)
    old_index = previous.get("PROJECT_AGENTS.md")
    new_doc = apply_knowledge_rewrite(
        old_doc,
        body=spec["markdown"],
        section=spec.get("section") or "",
        target_path=target_path,
    )
    is_contradiction, removed_lines, added_lines = detect_contradiction(old_doc, new_doc)
    unchanged = old_doc is not None and not removed_lines and not added_lines and old_doc.rstrip() == new_doc.rstrip()

    files_to_write: dict[str, str] = {target_path: new_doc}
    index_updated = False
    if old_doc is None:
        new_index, idx_changed = update_project_agents_index(
            old_index,
            doc_path=target_path,
            purpose=spec.get("purpose") or spec["summary"],
        )
        if idx_changed:
            files_to_write["PROJECT_AGENTS.md"] = new_index
            index_updated = True

    return {
        "target_path": target_path,
        "old_doc": old_doc,
        "base_sha256": _content_sha256(old_doc),
        "new_doc": new_doc,
        "is_new_doc": old_doc is None,
        "is_contradiction": is_contradiction,
        "removed_lines": removed_lines,
        "added_lines": added_lines,
        "unchanged": unchanged,
        "files_to_write": files_to_write,
        "previous_contents": {k: previous.get(k) for k in files_to_write},
        "index_updated": index_updated,
        "diff_preview": _build_diff_preview(target_path, old_doc, new_doc),
    }


def _record_held_proposal(
    *,
    bead_id: str,
    spec: dict[str, Any],
    repo: str,
    raw_machine: str,
    run_id: str,
    agent_name: str,
    project: str,
    hold_reason: str,
    hold_detail: str,
    current_branch: str,
    expected_branch: str,
    is_contradiction: bool,
    removed_lines: list[str],
    added_lines: list[str],
    is_new_doc: bool,
    base_sha256: str | None,
    diff_preview: str,
    hub_client: Any,
    bd_client: Any,
) -> dict[str, Any]:
    target_path = spec["path"]
    summary = spec["summary"]
    action_verb = "Add" if is_new_doc else "Update"
    title = f"{action_verb} {target_path}"
    reason_labels = {
        "contradiction": "Contradiction held for approval",
        "dirty_tree": "Repo tree dirty; held for lead/operator apply",
        "wrong_branch": f"Repo on branch '{current_branch}' (expected '{expected_branch}'); held",
        "detached_head": f"Repo in detached HEAD (expected '{expected_branch}'); held",
        "repo_unavailable": "Repo unavailable; held for lead/operator apply",
    }
    summary_msg = f"{reason_labels.get(hold_reason, hold_detail)}: {summary}"
    payload = {
        "path": target_path,
        "section": spec.get("section") or "",
        "summary": summary,
        "purpose": spec.get("purpose") or summary,
        "markdown": spec["markdown"],
        "repo": repo,
        "machine": raw_machine,
        "reason": hold_reason,
        "reason_detail": hold_detail,
        "current_branch": current_branch,
        "expected_branch": expected_branch,
        "contradiction": bool(is_contradiction),
        "removed_lines": list(removed_lines),
        "added_lines": list(added_lines),
        "is_new_doc": bool(is_new_doc),
        "base_sha256": base_sha256,
        "diff_preview": diff_preview,
    }
    proposal: dict[str, Any] | None = None
    create_prop = getattr(hub_client, "create_copilot_proposal", None)
    if callable(create_prop):
        try:
            proposal = create_prop(
                kind="repo_knowledge",
                title=title,
                summary=summary_msg,
                recommended_action="apply_repo_knowledge",
                payload=payload,
                project=project,
                bead_id=bead_id,
                run_id=run_id,
                agent=agent_name,
                contains_untrusted=False,
            )
        except Exception as exc:
            if getattr(exc, "status_code", None) != 404:
                raise

    if bd_client is not None and callable(getattr(bd_client, "add_comment", None)):
        prop_suffix = f" [proposal {proposal['id']}]" if isinstance(proposal, dict) and proposal.get("id") else ""
        sec_note = f" (section '{spec['section']}')" if spec.get("section") else ""
        bd_client.add_comment(
            bead_id,
            f"Repo knowledge held ({hold_reason}): {target_path}{sec_note} - {summary}{prop_suffix}. {hold_detail}",
        )

    out: dict[str, Any] = {
        "status": "held",
        "reason": hold_reason,
        "detail": hold_detail,
        "path": target_path,
        "summary": summary,
        "contradiction": bool(is_contradiction),
        "current_branch": current_branch,
        "expected_branch": expected_branch,
        "removed_lines": list(removed_lines),
        "added_lines": list(added_lines),
    }
    if proposal is not None:
        out["proposal"] = proposal
    return out


def _hold_repo_unavailable(
    *,
    bead_id: str,
    spec: dict[str, Any],
    repo: str,
    raw_machine: str,
    run_id: str,
    agent_name: str,
    project: str,
    hold_detail: str,
    current_branch: str,
    expected_branch: str,
    hub_client: Any,
    bd_client: Any,
) -> dict[str, Any]:
    return _record_held_proposal(
        bead_id=bead_id,
        spec=spec,
        repo=repo,
        raw_machine=raw_machine,
        run_id=run_id,
        agent_name=agent_name,
        project=project,
        hold_reason="repo_unavailable",
        hold_detail=hold_detail,
        current_branch=current_branch,
        expected_branch=expected_branch,
        is_contradiction=False,
        removed_lines=[],
        added_lines=[],
        is_new_doc=True,
        base_sha256=None,
        diff_preview=spec["markdown"],
        hub_client=hub_client,
        bd_client=bd_client,
    )


def process_repo_knowledge_at_complete(
    *,
    spec: dict[str, Any],
    bead_id: str,
    target_run: dict[str, Any] | None,
    agent_name: str,
    project: str,
    hub_client: Any,
    bd_client: Any,
    cfg: TeamConfig | None = None,
    id_ctx: IdentityContext | None = None,
    cmd_runner: HcRunner | None = None,
) -> dict[str, Any]:
    """Commit non-contradictory `.agent/project/` knowledge or hold as a bead proposal."""
    repo, raw_machine, hc_on, route_err = resolve_target_repo_and_machine(
        target_run=target_run,
        id_ctx=id_ctx,
    )
    run_id = str((target_run or {}).get("id") or "").strip()
    expected_branch = resolve_repo_main_branch(repo, cfg=cfg, hub_client=hub_client) if repo else "main"

    if route_err or not repo:
        return _hold_repo_unavailable(
            bead_id=bead_id,
            spec=spec,
            repo=repo,
            raw_machine=raw_machine,
            run_id=run_id,
            agent_name=agent_name,
            project=project,
            hold_detail=route_err or "Repository path unavailable.",
            current_branch="",
            expected_branch=expected_branch,
            hub_client=hub_client,
            bd_client=bd_client,
        )

    readiness = inspect_repo_knowledge_readiness(
        repo,
        expected_branch=expected_branch,
        machine=hc_on,
        runner=cmd_runner,
    )
    if readiness["reason"] == "repo_unavailable":
        return _hold_repo_unavailable(
            bead_id=bead_id,
            spec=spec,
            repo=repo,
            raw_machine=raw_machine,
            run_id=run_id,
            agent_name=agent_name,
            project=project,
            hold_detail=readiness["detail"],
            current_branch=readiness.get("current_branch") or "",
            expected_branch=expected_branch,
            hub_client=hub_client,
            bd_client=bd_client,
        )

    plan = _prepare_write_plan(repo=repo, spec=spec, machine=hc_on, runner=cmd_runner)
    if plan["unchanged"]:
        return {
            "status": "unchanged",
            "path": spec["path"],
            "summary": spec["summary"],
        }

    if plan["is_contradiction"]:
        hold_reason = "contradiction"
        hold_detail = (
            f"Change modifies or removes {len(plan['removed_lines'])} existing line(s) in {spec['path']}; "
            "held for operator/lead review."
        )
        return _record_held_proposal(
            bead_id=bead_id,
            spec=spec,
            repo=repo,
            raw_machine=raw_machine,
            run_id=run_id,
            agent_name=agent_name,
            project=project,
            hold_reason=hold_reason,
            hold_detail=hold_detail,
            current_branch=readiness.get("current_branch") or "",
            expected_branch=expected_branch,
            is_contradiction=True,
            removed_lines=plan["removed_lines"],
            added_lines=plan["added_lines"],
            is_new_doc=plan["is_new_doc"],
            base_sha256=plan["base_sha256"],
            diff_preview=plan["diff_preview"],
            hub_client=hub_client,
            bd_client=bd_client,
        )

    if not readiness["ready"]:
        return _record_held_proposal(
            bead_id=bead_id,
            spec=spec,
            repo=repo,
            raw_machine=raw_machine,
            run_id=run_id,
            agent_name=agent_name,
            project=project,
            hold_reason=readiness["reason"],
            hold_detail=readiness["detail"],
            current_branch=readiness.get("current_branch") or "",
            expected_branch=expected_branch,
            is_contradiction=False,
            removed_lines=plan["removed_lines"],
            added_lines=plan["added_lines"],
            is_new_doc=plan["is_new_doc"],
            base_sha256=plan["base_sha256"],
            diff_preview=plan["diff_preview"],
            hub_client=hub_client,
            bd_client=bd_client,
        )

    commit_msg = f"docs(agent): {spec['summary']} [{bead_id}]"
    commit_sha = commit_allowed_files(
        repo,
        plan["files_to_write"],
        plan["previous_contents"],
        commit_message=commit_msg,
        machine=hc_on,
        runner=cmd_runner,
    )
    return {
        "status": "committed",
        "path": spec["path"],
        "summary": spec["summary"],
        "commit": commit_sha,
        "commit_message": commit_msg,
        "branch": readiness["current_branch"],
        "files": sorted(plan["files_to_write"].keys()),
        "index_updated": plan["index_updated"],
    }


def preflight_held_repo_knowledge_proposal(
    proposal: dict[str, Any],
    *,
    cfg: TeamConfig | None = None,
    repo_main_branches: dict[str, str] | None = None,
    identity_ctx: IdentityContext | None = None,
    cmd_runner: HcRunner | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Validate target path and repo cleanliness/branch before claiming and applying a held proposal."""
    payload = dict(proposal.get("payload") or {})
    try:
        clean_path = validate_repo_knowledge_path(payload.get("path"))
    except CliError as exc:
        return False, {"error": str(exc)}

    repo = str(payload.get("repo") or "").strip()
    if not repo:
        return False, {"error": "Held repo knowledge proposal has no target repository path."}
    raw_machine = str(payload.get("machine") or "").strip()
    hc_on: str | None = None
    if raw_machine and raw_machine != "local":
        if is_canonical_machine(raw_machine):
            if identity_ctx is None:
                return False, {"error": f"Cannot route canonical machine '{raw_machine}' without identity discovery."}
            try:
                _, hc_on = resolve_observer_machine_route(raw_machine, identity_ctx)
            except (IdentityError, ValueError) as exc:
                return False, {"error": str(exc)}
        else:
            hc_on = raw_machine

    expected_branch = resolve_repo_main_branch(
        repo,
        cfg=cfg,
        repo_main_branches=repo_main_branches,
        default_branch=str(payload.get("expected_branch") or "main").strip() or "main",
    )
    readiness = inspect_repo_knowledge_readiness(
        repo,
        expected_branch=expected_branch,
        machine=hc_on,
        runner=cmd_runner,
    )
    if not readiness["ready"]:
        return False, {"error": readiness["detail"], "reason": readiness["reason"]}

    spec = {
        "path": clean_path,
        "section": str(payload.get("section") or "").strip(),
        "summary": str(payload.get("summary") or f"update {PurePosixPath(clean_path).stem}").strip(),
        "purpose": str(payload.get("purpose") or payload.get("summary") or "").strip(),
        "markdown": str(payload.get("markdown") or "").strip(),
    }
    if not spec["markdown"]:
        return False, {"error": "Held repo knowledge proposal has empty markdown body."}

    raw_base_sha = payload.get("base_sha256")
    expected_base_sha = str(raw_base_sha) if isinstance(raw_base_sha, str) else None
    expected_is_new = bool(payload.get("is_new_doc", expected_base_sha == ""))
    plan = _prepare_write_plan(repo=repo, spec=spec, machine=hc_on, runner=cmd_runner)
    cas_err = _check_base_doc_cas(
        path=clean_path,
        expected_base_sha256=expected_base_sha,
        expected_is_new_doc=expected_is_new,
        current_doc=plan["old_doc"],
        is_contradiction=plan["is_contradiction"],
    )
    if cas_err is not None:
        return False, {"error": cas_err, "reason": "doc_modified_since_proposal"}

    return True, {
        "repo": repo,
        "hc_on": hc_on,
        "expected_branch": expected_branch,
        "branch": readiness["current_branch"],
        "spec": spec,
        "base_sha256": expected_base_sha,
        "is_new_doc": expected_is_new,
    }


def execute_held_repo_knowledge_apply(
    proposal: dict[str, Any],
    prepared: dict[str, Any],
    *,
    cmd_runner: HcRunner | None = None,
) -> dict[str, Any]:
    """Write and commit a validated held `repo_knowledge` proposal."""
    repo = str(prepared["repo"])
    hc_on = prepared["hc_on"]
    spec = dict(prepared["spec"])
    bead_id = str(proposal.get("bead_id") or "").strip() or "unknown"
    payload = dict(proposal.get("payload") or {})
    if "base_sha256" in prepared:
        expected_base_sha = prepared["base_sha256"]
        expected_is_new = bool(prepared.get("is_new_doc", expected_base_sha == ""))
    else:
        raw_base_sha = payload.get("base_sha256")
        expected_base_sha = str(raw_base_sha) if isinstance(raw_base_sha, str) else None
        expected_is_new = bool(payload.get("is_new_doc", expected_base_sha == ""))
    plan = _prepare_write_plan(repo=repo, spec=spec, machine=hc_on, runner=cmd_runner)
    cas_err = _check_base_doc_cas(
        path=spec["path"],
        expected_base_sha256=expected_base_sha,
        expected_is_new_doc=expected_is_new,
        current_doc=plan["old_doc"],
        is_contradiction=plan["is_contradiction"],
    )
    if cas_err is not None:
        raise ValueError(cas_err)
    if plan["unchanged"]:
        return {
            "action": "apply_repo_knowledge",
            "status": "unchanged",
            "path": spec["path"],
            "commit": "",
            "files": [],
            "branch": prepared.get("branch") or "",
        }
    commit_msg = f"docs(agent): {spec['summary']} [{bead_id}]"
    commit_sha = commit_allowed_files(
        repo,
        plan["files_to_write"],
        plan["previous_contents"],
        commit_message=commit_msg,
        machine=hc_on,
        runner=cmd_runner,
    )
    return {
        "action": "apply_repo_knowledge",
        "status": "committed",
        "path": spec["path"],
        "summary": spec["summary"],
        "commit": commit_sha,
        "commit_message": commit_msg,
        "branch": prepared.get("branch") or "",
        "files": sorted(plan["files_to_write"].keys()),
        "index_updated": plan["index_updated"],
    }


__all__ = [
    "apply_knowledge_rewrite",
    "detect_contradiction",
    "execute_held_repo_knowledge_apply",
    "inspect_repo_knowledge_readiness",
    "is_allowed_repo_knowledge_commit_path",
    "parse_repo_knowledge_markdown",
    "preflight_held_repo_knowledge_proposal",
    "process_repo_knowledge_at_complete",
    "read_repo_knowledge_source",
    "resolve_repo_main_branch",
    "update_project_agents_index",
    "validate_repo_knowledge_path",
]
