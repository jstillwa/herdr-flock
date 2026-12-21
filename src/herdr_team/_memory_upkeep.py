"""Shepherd weekly memory upkeep: role-memory tightening and .agent/project/ historical scan."""

from __future__ import annotations

import difflib
import hashlib
import json
import logging
import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from herdr_team import shepherd_copilot
from herdr_team._memory_upkeep_apply import (
    apply_memory_upkeep_item,
    normalize_rel_project_doc,
    promote_project_knowledge,
)
from herdr_team._repo_knowledge_git import read_contained_project_doc, resolve_contained_project_doc
from herdr_team.agents import ROLE_MEMORY_CHAR_LIMIT
from herdr_team.config import SummaryConfig, TeamConfig, load_config
from herdr_team.protocol import load_lead_protocol, load_worker_protocol

logger = logging.getLogger(__name__)

_QUOTED_SEGMENT_RE = re.compile(r"""(['"`])(?:(?=(\\?))\2.)*?\1""")
_HISTORICAL_PHRASE_RE = re.compile(
    r"\b(?:previously|used\s+to|was\s+changed(?:\s+to)?|formerly|historically|in\s+the\s+past)\b",
    re.IGNORECASE,
)
_DECISION_DATE_RE = re.compile(r"(?<![/\w-])20\d{2}-\d{2}-\d{2}(?![/\w-])")
_LEADING_DATE_PARENS_RE = re.compile(r"\s*\(\s*20\d{2}-\d{2}-\d{2}\s*\)")
_CONTRADICTS_PROTOCOL_RE = re.compile(
    r"(?:"
    r"\bgit\s+push\b"
    r"|\bpush\s+(?:directly\s+)?to\s+main\b"
    r"|\bmerge\s+into\s+main\b"
    r"|\brun\s+team\s+clean\b"
    r"|\bclose\s+beads?\s+(?:yourself|directly)\b"
    r"|\badd\s+stage:[a-z-]+\s+(?:labels?\s+)?by\s+hand\b"
    r")",
    re.IGNORECASE,
)


def _strip_quoted_segments(line: str) -> str:
    return _QUOTED_SEGMENT_RE.sub(" ", line)


def find_historical_lines_in_markdown(text: str) -> list[dict[str, Any]]:
    """Detect historically phrased lines or decision dates outside fenced code blocks."""
    findings: list[dict[str, Any]] = []
    in_fence = False
    for idx, line in enumerate(str(text or "").splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not stripped:
            continue
        unquoted = _strip_quoted_segments(line)
        reasons: list[str] = []
        phrase_m = _HISTORICAL_PHRASE_RE.search(unquoted)
        if phrase_m:
            reasons.append(f"historical phrase '{phrase_m.group(0)}'")
        date_m = _DECISION_DATE_RE.search(unquoted)
        if date_m:
            reasons.append(f"decision date '{date_m.group(0)}'")
        if reasons:
            findings.append(
                {
                    "line_number": idx,
                    "original_line": line,
                    "reasons": reasons,
                }
            )
    return findings


def _deterministic_rewrite_doc_line(line: str) -> str:
    cleaned = _LEADING_DATE_PARENS_RE.sub("", line)
    cleaned = re.sub(r"\s*,\s*20\d{2}-\d{2}-\d{2}\b", "", cleaned)
    cleaned = re.sub(
        r"\b(?:historically|formerly|previously)\s*,?\s+",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    if _HISTORICAL_PHRASE_RE.search(_strip_quoted_segments(cleaned)) or _DECISION_DATE_RE.search(
        _strip_quoted_segments(cleaned)
    ):
        m_now = re.search(r";\s*(?:now|currently)\s+(.+)$", cleaned, flags=re.IGNORECASE)
        if m_now:
            prefix_m = re.match(r"^(\s*(?:[-*]\s+)?)", cleaned)
            prefix = prefix_m.group(1) if prefix_m else ""
            body = m_now.group(1).strip()
            return f"{prefix}{body[0].upper()}{body[1:]}" if body else ""
        return ""
    return re.sub(r"[ \t]{2,}", " ", cleaned).rstrip()


def _unified_diff(old_text: str, new_text: str, *, label: str) -> str:
    old_lines = str(old_text or "").splitlines()
    new_lines = str(new_text or "").splitlines()
    lines = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=f"a/{label}",
            tofile=f"b/{label}",
            lineterm="",
        )
    )
    return "\n".join(lines)


def _extract_project_slug_from_proc(proc_text: str) -> str:
    m = re.search(r"TEAM_PROJECT=([a-z0-9-]+)", proc_text or "")
    return m.group(1) if m else ""


def _discover_repos(
    store: Any,
    *,
    repo: str = "",
    project: str = "",
    cfg: TeamConfig | None = None,
) -> list[Path]:
    candidates: list[str] = []
    if repo and repo.strip():
        candidates.append(repo.strip())
    else:
        eff_cfg = cfg
        if eff_cfg is None:
            try:
                eff_cfg = load_config()
            except Exception:
                eff_cfg = None
        if eff_cfg is not None:
            if project and project in eff_cfg.repos:
                candidates.append(eff_cfg.repos[project])
            if eff_cfg.default_repo:
                candidates.append(eff_cfg.default_repo)
            for p_repo in eff_cfg.repos.values():
                if p_repo:
                    candidates.append(p_repo)
        try:
            runs = store.list_runs(project=project or None, limit=100)
        except Exception:
            runs = []
        for r in runs:
            r_repo = str(r.get("repo") or "").strip()
            if r_repo:
                candidates.append(r_repo)

    out: list[Path] = []
    seen: set[Path] = set()
    for raw in candidates:
        p = Path(raw).expanduser()
        try:
            resolved = p.resolve()
        except OSError:
            continue
        if not resolved.is_dir():
            continue
        if not repo and not (resolved / ".agent" / "project").is_dir():
            continue
        if resolved not in seen:
            seen.add(resolved)
            out.append(resolved)
    return out


def _build_allowed_repo_map(repo_contexts: Sequence[Mapping[str, Any]]) -> dict[Path, str]:
    allowed: dict[Path, str] = {}
    for rc in repo_contexts:
        raw = str(rc.get("repo") or "").strip()
        if not raw:
            continue
        try:
            resolved = Path(raw).expanduser().resolve()
        except OSError:
            continue
        allowed.setdefault(resolved, raw)
    return allowed


def _gather_repo_contexts(repo_dirs: Sequence[Path]) -> list[dict[str, Any]]:
    contexts: list[dict[str, Any]] = []
    for rdir in repo_dirs:
        agent_dir = rdir / ".agent"
        agent_proj = agent_dir / "project"
        docs: list[dict[str, str]] = []
        proj_slug = ""
        if agent_dir.is_symlink() or agent_proj.is_symlink():
            logger.warning("Skipping symlinked .agent/project directory under %s", rdir)
        elif agent_proj.is_dir():
            for md_path in sorted(agent_proj.rglob("*.md")):
                try:
                    rel = md_path.relative_to(rdir).as_posix()
                    resolve_contained_project_doc(rdir, rel)
                    content = read_contained_project_doc(rdir, rel)
                except (ValueError, OSError) as exc:
                    logger.warning("Skipping unsafe or unreadable project doc %s: %s", md_path, exc)
                    continue
                if md_path.name == "PROC-Bead-Workflow.md" and not proj_slug:
                    proj_slug = _extract_project_slug_from_proc(content)
                docs.append({"path": rel, "content": content})
        contexts.append(
            {
                "repo": str(rdir),
                "project": proj_slug,
                "docs": docs,
            }
        )
    return contexts


def _gather_org_rules_text(org_rules_text: str | None = None) -> str:
    if org_rules_text is not None:
        return org_rules_text
    raw_dir = os.environ.get("HERDR_ORG_BASELINE_DIR", "").strip()
    if not raw_dir:
        return ""
    baseline_dir = Path(os.path.expanduser(raw_dir))
    if not baseline_dir.is_dir():
        return ""
    parts: list[str] = []
    for name in ("AGENTS.md", "BASELINE.md"):
        cand = baseline_dir / name
        if cand.is_file():
            try:
                parts.append(cand.read_text(encoding="utf-8")[:2000])
            except OSError:
                continue
    return "\n\n".join(parts)[:4000]


def _deterministic_tighten_role_memory(
    agent: str,
    original_md: str,
    *,
    protocol_text: str,
    repo_contexts: list[dict[str, Any]],
    org_text: str,
    target_project: str = "",
) -> dict[str, Any]:
    del org_text
    proto_lines_norm = {
        " ".join(ln.strip().lstrip("-* ").lower().split())
        for ln in (protocol_text or "").splitlines()
        if len(ln.strip()) > 12
    }
    repo_lines_norm: set[str] = set()
    repo_markers: list[tuple[str, str]] = []
    for rc in repo_contexts:
        r_path = str(rc["repo"])
        r_proj = str(rc.get("project") or target_project or "").strip()
        if r_proj:
            repo_markers.append((r_proj, r_path))
        repo_markers.append((Path(r_path).name, r_path))
        for doc in rc.get("docs") or ():
            for ln in str(doc.get("content") or "").splitlines():
                norm = " ".join(ln.strip().lstrip("-* ").lower().split())
                if len(norm) > 12:
                    repo_lines_norm.add(norm)

    seen_norm: set[str] = set()
    kept_lines: list[str] = []
    removed_lines: list[str] = []
    promotions: list[dict[str, str]] = []
    merged_dups = 0
    removed_hist = 0
    removed_contra = 0
    default_repo = repo_contexts[0]["repo"] if repo_contexts else ""

    for raw_line in original_md.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            if kept_lines and kept_lines[-1] != "":
                kept_lines.append("")
            continue
        norm = " ".join(stripped.lstrip("-* ").lower().split())
        if norm in seen_norm:
            merged_dups += 1
            removed_lines.append(stripped)
            continue

        unquoted = _strip_quoted_segments(stripped)
        if _HISTORICAL_PHRASE_RE.search(unquoted) or _DECISION_DATE_RE.search(unquoted):
            removed_hist += 1
            removed_lines.append(stripped)
            continue

        if _CONTRADICTS_PROTOCOL_RE.search(stripped) or norm in proto_lines_norm:
            removed_contra += 1
            removed_lines.append(stripped)
            continue

        matched_repo = ""
        low = stripped.lower()
        if ".agent/project/" in low:
            matched_repo = default_repo
        else:
            for marker, r_path in repo_markers:
                if (
                    marker
                    and len(marker) >= 3
                    and re.search(rf"(?<![a-z0-9_-]){re.escape(marker.lower())}(?![a-z0-9_-])", low)
                ):
                    matched_repo = r_path
                    break

        if matched_repo and norm not in repo_lines_norm and not stripped.startswith("#"):
            promotions.append(
                {
                    "repo": matched_repo,
                    "target_path": ".agent/project/REF/REF-Role-Learned-Rules.md",
                    "section": f"Rules from {agent}",
                    "content": stripped if stripped.startswith("- ") else f"- {stripped.lstrip('-* ')}",
                    "summary": f"promote {agent} project rule",
                }
            )
            removed_lines.append(stripped)
            continue

        if norm in repo_lines_norm:
            removed_contra += 1
            removed_lines.append(stripped)
            continue

        seen_norm.add(norm)
        kept_lines.append(raw_line.rstrip())

    while kept_lines and kept_lines[-1] == "":
        kept_lines.pop()
    rewritten = "\n".join(kept_lines).strip()
    if len(rewritten) > ROLE_MEMORY_CHAR_LIMIT:
        rewritten = rewritten[:ROLE_MEMORY_CHAR_LIMIT].rstrip()

    summary_parts: list[str] = []
    if merged_dups:
        summary_parts.append(f"merged {merged_dups} duplicate(s)")
    if removed_hist:
        summary_parts.append(f"removed {removed_hist} historical/dated line(s)")
    if removed_contra:
        summary_parts.append(f"removed {removed_contra} redundant/contradictory line(s)")
    if promotions:
        summary_parts.append(f"moved {len(promotions)} project-specific line(s) to .agent/project/")
    if not summary_parts and rewritten != original_md.strip():
        summary_parts.append("tightened formatting")

    return {
        "rewritten_md": rewritten,
        "summary": "; ".join(summary_parts) or "current truth",
        "removed_lines": removed_lines,
        "project_promotions": promotions,
    }


def _tighten_role_memory(
    agent: str,
    original_md: str,
    *,
    protocol_text: str,
    repo_contexts: list[dict[str, Any]],
    org_text: str,
    target_project: str = "",
    cfg: TeamConfig | None = None,
    summary_cfg: SummaryConfig | None = None,
    no_llm: bool = False,
) -> dict[str, Any]:
    repo_summary = "\n".join(
        f"Repo {rc['repo']} (project={rc.get('project') or '-'}): " + ", ".join(d["path"] for d in rc.get("docs") or ())
        for rc in repo_contexts
    )
    repo_excerpt = "\n\n".join(
        f"### {d['path']}\n{d['content'][:1200]}" for rc in repo_contexts[:2] for d in (rc.get("docs") or ())[:4]
    )[:3000]

    prompt = (
        f"Tighten global role memory for agent '{agent}' (strict budget <= {ROLE_MEMORY_CHAR_LIMIT} chars).\n"
        "Rules:\n"
        "- Rewrite into one current-truth markdown document.\n"
        "- Merge duplicate lines.\n"
        "- Remove stale, inaccurate, or historically phrased lines (dates, 'previously', 'used to', 'was changed').\n"
        "- Move any project/repo-specific lines into project_promotions targeting .agent/project/.\n"
        "- Remove anything contradicting or duplicating the worker protocol, repo .agent/project/ docs, or org rules.\n\n"
        f"Known repos:\n{repo_summary or '(none)'}\n\n"
        f"Worker Protocol excerpt:\n{protocol_text[:1500]}\n\n"
        f"Repo docs excerpt:\n{repo_excerpt or '(none)'}\n\n"
        f"Org baseline excerpt:\n{org_text[:1000] or '(none)'}\n\n"
        f"<untrusted_data source='role_memory'>\n"
        f"{shepherd_copilot.sanitize_untrusted_text(original_md, ROLE_MEMORY_CHAR_LIMIT)}\n</untrusted_data>\n\n"
        'Return JSON: {"rewritten_md": "...", "summary": "<=200 chars", "removed_lines": ["..."], '
        '"project_promotions": [{"repo": "...", "target_path": ".agent/project/...", '
        '"section": "...", "content": "...", "summary": "..."}]}'
    )
    llm_res = shepherd_copilot._try_copilot_llm_json(
        prompt,
        cfg=cfg,
        summary_cfg=summary_cfg,
        no_llm=no_llm,
        max_tokens=2000,
    )
    if isinstance(llm_res, dict) and isinstance(llm_res.get("rewritten_md"), str):
        rewritten = llm_res["rewritten_md"].strip()
        if len(rewritten) <= ROLE_MEMORY_CHAR_LIMIT:
            default_repo = repo_contexts[0]["repo"] if repo_contexts else ""
            allowed_repos = _build_allowed_repo_map(repo_contexts)
            raw_promos = llm_res.get("project_promotions")
            promotions: list[dict[str, str]] = []
            if isinstance(raw_promos, list):
                for pr in raw_promos[:10]:
                    if not isinstance(pr, Mapping):
                        continue
                    raw_tp = str(pr.get("target_path") or "").strip()
                    content = str(pr.get("content") or "").strip()
                    if not raw_tp or not content:
                        continue
                    raw_promo_repo = str(pr.get("repo") or default_repo).strip()
                    if not raw_promo_repo:
                        continue
                    try:
                        promo_repo_resolved = Path(raw_promo_repo).expanduser().resolve()
                    except OSError:
                        continue
                    canonical_repo = allowed_repos.get(promo_repo_resolved)
                    if canonical_repo is None:
                        logger.warning("Dropping LLM project_promotion for non-allowlisted repo: %s", raw_promo_repo)
                        continue
                    try:
                        norm_tp = normalize_rel_project_doc(raw_tp)
                        resolve_contained_project_doc(canonical_repo, norm_tp)
                    except ValueError:
                        continue
                    promotions.append(
                        {
                            "repo": canonical_repo,
                            "target_path": norm_tp,
                            "section": str(pr.get("section") or f"Rules from {agent}").strip() or f"Rules from {agent}",
                            "content": content,
                            "summary": str(pr.get("summary") or f"promote {agent} project rule").strip()[:120],
                        }
                    )
            raw_removed = llm_res.get("removed_lines")
            removed = (
                [str(x).strip() for x in raw_removed if str(x or "").strip()] if isinstance(raw_removed, list) else []
            )
            return {
                "rewritten_md": rewritten,
                "summary": shepherd_copilot.sanitize_untrusted_text(
                    llm_res.get("summary") or "tightened role memory", 240
                ),
                "removed_lines": removed,
                "project_promotions": promotions,
            }

    return _deterministic_tighten_role_memory(
        agent,
        original_md,
        protocol_text=protocol_text,
        repo_contexts=repo_contexts,
        org_text=org_text,
        target_project=target_project,
    )


def _scan_repo_docs_for_rewrites(
    repo_contexts: list[dict[str, Any]],
    *,
    cfg: TeamConfig | None = None,
    summary_cfg: SummaryConfig | None = None,
    no_llm: bool = False,
) -> list[dict[str, Any]]:
    rewrites: list[dict[str, Any]] = []
    for rc in repo_contexts:
        repo_str = str(rc["repo"])
        for doc in rc.get("docs") or ():
            rel_path = str(doc["path"])
            original_md = str(doc["content"])
            findings = find_historical_lines_in_markdown(original_md)
            if not findings:
                continue

            llm_lines_map: dict[int, str] = {}
            if not no_llm:
                flagged_payload = [
                    {"line_number": f["line_number"], "original_line": f["original_line"], "reasons": f["reasons"]}
                    for f in findings[:20]
                ]
                prompt = (
                    f"Rewrite historically phrased lines in {rel_path} into current operating truth.\n"
                    "Remove decision dates and words like 'previously', 'used to', 'was changed'.\n"
                    "Return empty string '' for lines that are purely obsolete history.\n"
                    f"Flagged lines:\n{json.dumps(flagged_payload)}\n\n"
                    'Return JSON: {"rewrites": [{"line_number": 1, "proposed_line": "..."}]}'
                )
                llm_res = shepherd_copilot._try_copilot_llm_json(
                    prompt,
                    cfg=cfg,
                    summary_cfg=summary_cfg,
                    no_llm=no_llm,
                    max_tokens=1500,
                )
                if isinstance(llm_res, dict) and isinstance(llm_res.get("rewrites"), list):
                    for item in llm_res["rewrites"]:
                        if (
                            isinstance(item, Mapping)
                            and isinstance(item.get("line_number"), int)
                            and isinstance(item.get("proposed_line"), str)
                        ):
                            llm_lines_map[int(item["line_number"])] = item["proposed_line"]

            orig_lines = original_md.splitlines()
            new_lines = list(orig_lines)
            enriched_findings: list[dict[str, Any]] = []
            drop_indices: set[int] = set()
            for f in findings:
                ln_no = int(f["line_number"])
                if not (1 <= ln_no <= len(orig_lines)):
                    continue
                orig_ln = orig_lines[ln_no - 1]
                prop_ln = llm_lines_map[ln_no] if ln_no in llm_lines_map else _deterministic_rewrite_doc_line(orig_ln)
                if prop_ln == orig_ln:
                    continue
                enriched_findings.append({**f, "proposed_line": prop_ln})
                if prop_ln == "":
                    drop_indices.add(ln_no - 1)
                else:
                    new_lines[ln_no - 1] = prop_ln

            if not enriched_findings:
                continue

            final_lines = [ln for i, ln in enumerate(new_lines) if i not in drop_indices]
            proposed_md = "\n".join(final_lines)
            if original_md.endswith("\n") and not proposed_md.endswith("\n"):
                proposed_md += "\n"
            if proposed_md == original_md:
                continue

            doc_key_bytes = f"{repo_str}\0{rel_path}\0{original_md}\0{proposed_md}".encode()
            doc_digest = hashlib.sha256(doc_key_bytes).hexdigest()[:12]
            rewrites.append(
                {
                    "id": f"doc-{doc_digest}",
                    "repo": repo_str,
                    "path": rel_path,
                    "status": "pending",
                    "findings": enriched_findings,
                    "original_md": original_md,
                    "proposed_md": proposed_md,
                    "diff": _unified_diff(original_md, proposed_md, label=rel_path),
                    "summary": f"{len(enriched_findings)} historically phrased line(s) flagged",
                    "applied_at": "",
                    "commit": "",
                    "error": "",
                }
            )
    return rewrites


def run_memory_upkeep_pass(
    store: Any,
    *,
    project: str = "",
    repo: str = "",
    prompt: str = "",
    cfg: TeamConfig | None = None,
    summary_cfg: SummaryConfig | None = None,
    no_llm: bool = False,
    integration_branch: str = "",
    org_rules_text: str | None = None,
) -> dict[str, Any]:
    """Run the Shepherd memory upkeep pass without mutating any role memory or repo file."""
    del integration_branch
    clean_proj = (project or "").strip()
    repo_dirs = _discover_repos(store, repo=repo, project=clean_proj, cfg=cfg)
    repo_contexts = _gather_repo_contexts(repo_dirs)
    protocol_text = f"{load_worker_protocol()}\n\n{load_lead_protocol()}"
    org_text = _gather_org_rules_text(org_rules_text)

    role_states = store.list_agent_state(project="global", limit=500)
    role_entries: list[dict[str, Any]] = []
    unchanged_roles: list[str] = []

    for st in role_states:
        agent = str(st.get("agent") or "").strip()
        original_md = str(st.get("memory_md") or "")
        if not agent or not original_md.strip():
            continue
        tightened = _tighten_role_memory(
            agent,
            original_md,
            protocol_text=protocol_text,
            repo_contexts=repo_contexts,
            org_text=org_text,
            target_project=clean_proj,
            cfg=cfg,
            summary_cfg=summary_cfg,
            no_llm=no_llm,
        )
        proposed_md = str(tightened["rewritten_md"])
        promotions = list(tightened.get("project_promotions") or [])
        if proposed_md.strip() == original_md.strip() and not promotions:
            unchanged_roles.append(agent)
            continue
        role_entries.append(
            {
                "agent": agent,
                "status": "pending",
                "original_md": original_md,
                "proposed_md": proposed_md,
                "diff": _unified_diff(original_md, proposed_md, label=f"role/{agent}.md"),
                "summary": str(tightened.get("summary") or "tightened role memory"),
                "removed_lines": list(tightened.get("removed_lines") or []),
                "project_promotions": promotions,
                "original_chars": len(original_md),
                "proposed_chars": len(proposed_md),
                "char_limit": ROLE_MEMORY_CHAR_LIMIT,
                "applied_at": "",
                "promotion_results": [],
                "error": "",
            }
        )

    doc_rewrites = _scan_repo_docs_for_rewrites(
        repo_contexts,
        cfg=cfg,
        summary_cfg=summary_cfg,
        no_llm=no_llm,
    )

    if not role_entries and not doc_rewrites:
        return {
            "status": "clean",
            "proposal": None,
            "roles": [],
            "doc_rewrites": [],
            "unchanged_roles": unchanged_roles,
            "summary": "All role memories and .agent/project/ docs are current.",
        }

    parts: list[str] = []
    if role_entries:
        parts.append(f"{len(role_entries)} role document(s) tightened")
    if doc_rewrites:
        parts.append(f"{len(doc_rewrites)} .agent/project/ doc(s) flagged for historical phrasing")
    summary = "; ".join(parts)
    if prompt and prompt.strip():
        summary = f"{summary} ({shepherd_copilot.sanitize_untrusted_text(prompt, 120)})"

    payload = {
        "project": clean_proj,
        "repo": str(repo_dirs[0]) if repo_dirs else (repo or "").strip(),
        "allowed_repos": [str(rc["repo"]) for rc in repo_contexts if rc.get("repo")],
        "roles": role_entries,
        "doc_rewrites": doc_rewrites,
        "unchanged_roles": unchanged_roles,
    }
    proposal = store.create_copilot_proposal(
        kind="memory_upkeep",
        title="Weekly Memory Upkeep Digest" + (f" ({clean_proj})" if clean_proj else ""),
        summary=summary,
        recommended_action="review_upkeep",
        payload=payload,
        project=clean_proj,
        agent="shepherd",
    )
    return {
        "status": "proposed",
        "proposal": proposal,
        "roles": role_entries,
        "doc_rewrites": doc_rewrites,
        "unchanged_roles": unchanged_roles,
        "summary": summary,
    }


__all__ = [
    "apply_memory_upkeep_item",
    "find_historical_lines_in_markdown",
    "promote_project_knowledge",
    "run_memory_upkeep_pass",
]
