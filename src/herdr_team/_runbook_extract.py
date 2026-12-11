"""Extract finished epics and child bead DAGs into reusable RunbookTemplate files."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from herdr_team.agents import AGENT_NAME_RE
from herdr_team.beads import BeadsError
from herdr_team.config import TeamConfig
from herdr_team.runbooks import (
    DEFAULT_RUNBOOK_PHASES,
    RUNBOOK_NODE_ID_RE,
    RUNBOOK_SLUG_RE,
    RunbookBeadTemplate,
    RunbookEpicTemplate,
    RunbookGate,
    RunbookPhase,
    RunbookTemplate,
    is_reserved_stage_label,
    runbook_to_dict,
    save_runbook,
    topological_order_beads,
    validate_runbook_template,
)
from herdr_team.teams import TEAM_SLUG_RE

_NON_NODE_CHARS_RE = re.compile(r"[^a-z0-9_-]+")
_NON_SLUG_CHARS_RE = re.compile(r"[^a-z0-9-]+")
logger = logging.getLogger(__name__)


def _sanitize_slug(raw: str, fallback: str = "template") -> str:
    clean = _NON_SLUG_CHARS_RE.sub("-", str(raw or "").strip().lower()).strip("-")
    clean = re.sub(r"-{2,}", "-", clean)
    return (clean or fallback)[:32].strip("-") or fallback


def _make_node_id(issue: Mapping[str, Any], index: int, used: set[str]) -> str:
    bid = str(issue.get("id") or "").strip()
    suffix = bid.rsplit(".", 1)[-1] if "." in bid else bid
    cand = _NON_NODE_CHARS_RE.sub("-", suffix.lower()).strip("-_")
    if not cand or not RUNBOOK_NODE_ID_RE.fullmatch(cand):
        title = str(issue.get("title") or "").strip().lower()
        cand = _NON_NODE_CHARS_RE.sub("-", title).strip("-_")[:24] or f"step-{index + 1}"
    base = cand[:40]
    unique = base
    counter = 2
    while unique in used or not RUNBOOK_NODE_ID_RE.fullmatch(unique):
        unique = f"{base[:36]}-{counter}"
        counter += 1
    used.add(unique)
    return unique


def _collect_descendants(epic_id: str, all_issues: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    for item in all_issues:
        if isinstance(item, Mapping):
            iid = str(item.get("id") or "").strip()
            if iid:
                by_id[iid] = dict(item)

    subtree_ids: set[str] = {epic_id}
    ordered: list[dict[str, Any]] = []
    changed = True
    while changed:
        changed = False
        for iid, item in by_id.items():
            if iid in subtree_ids:
                continue
            parent_val = str(item.get("parent_id") or item.get("parent") or "").strip()
            is_dotted_child = not parent_val and "." in iid and iid.rsplit(".", 1)[0] in subtree_ids
            if (parent_val and parent_val in subtree_ids) or is_dotted_child:
                subtree_ids.add(iid)
                ordered.append(item)
                changed = True
    return ordered


def _collect_subtree_blocks(
    bd_client: Any,
    subtree_ids: set[str],
    descendants: Sequence[Mapping[str, Any]],
) -> dict[str, list[str]]:
    deps_by_issue: dict[str, list[str]] = {bid: [] for bid in subtree_ids}
    list_deps = getattr(bd_client, "list_dependencies", None)
    if callable(list_deps) and subtree_ids:
        try:
            edges = list_deps(sorted(subtree_ids), dep_type="blocks")
            for edge in edges or ():
                if not isinstance(edge, Mapping):
                    continue
                etype = str(edge.get("type") or edge.get("dependency_type") or "blocks").strip().lower()
                if etype not in ("blocks", "blocked-by", "depends-on", ""):
                    continue
                iid = str(edge.get("issue_id") or "").strip()
                dep_id = str(edge.get("depends_on_id") or "").strip()
                if iid in subtree_ids and dep_id in subtree_ids and dep_id != iid and dep_id not in deps_by_issue[iid]:
                    deps_by_issue[iid].append(dep_id)
        except (BeadsError, ValueError, TypeError, OSError) as exc:
            logger.debug("list_dependencies failed; falling back to per-issue deps: %s", exc)

    get_issue = getattr(bd_client, "get_issue", None)
    for item in descendants:
        iid = str(item.get("id") or "").strip()
        raw_deps = item.get("dependencies")
        if raw_deps is None and callable(get_issue):
            try:
                full = get_issue(iid, include_comments=False)
                raw_deps = full.get("dependencies") if isinstance(full, Mapping) else None
            except Exception:
                raw_deps = None
        for dep in raw_deps or ():
            if not isinstance(dep, Mapping):
                continue
            etype = str(dep.get("dependency_type") or dep.get("type") or "blocks").strip().lower()
            if etype in ("parent-child", "parent_child"):
                continue
            nested = dep.get("issue") if isinstance(dep.get("issue"), Mapping) else dep
            dep_id = str(nested.get("id") or dep.get("depends_on_id") or "").strip()
            if dep_id in subtree_ids and dep_id != iid and dep_id not in deps_by_issue[iid]:
                deps_by_issue[iid].append(dep_id)
    return deps_by_issue


def save_epic_as_runbook(
    epic_id: str,
    slug: str,
    *,
    cfg: TeamConfig,
    bd_client: Any,
    hub_client: Any = None,
    store: Any = None,
    name: str = "",
    team: str = "",
    description: str = "",
    gates: Sequence[str] | None = None,
    exit_criteria: Sequence[str] | None = None,
    target_dir: str | Path | None = None,
    local_only: bool = False,
) -> dict[str, Any]:
    """Extract an epic and its child bead DAG into a reusable RunbookTemplate."""
    clean_epic_id = (epic_id or "").strip()
    if not clean_epic_id:
        raise ValueError("epic_id is required")
    clean_slug = (slug or "").strip()
    if not RUNBOOK_SLUG_RE.fullmatch(clean_slug):
        raise ValueError(f"Invalid runbook slug '{clean_slug}' (must match ^[a-z0-9-]{{1,32}}$)")

    epic = bd_client.get_issue(clean_epic_id, include_comments=False)
    all_issues = bd_client.list_issues(all_issues=True, limit=500)
    descendants = _collect_descendants(clean_epic_id, all_issues)
    if not descendants:
        raise ValueError(f"Epic '{clean_epic_id}' has no child beads to save as a template")

    subtree_ids = {str(d.get("id") or "").strip() for d in descendants if d.get("id")}
    blocks_map = _collect_subtree_blocks(bd_client, subtree_ids, descendants)

    used_nodes: set[str] = set()
    id_map: dict[str, str] = {}
    for idx, child in enumerate(descendants):
        cid = str(child.get("id") or "").strip()
        id_map[cid] = _make_node_id(child, idx, used_nodes)

    discovered_phases: list[str] = []
    discovered_gates: list[str] = []
    discovered_project = ""
    for lbl in epic.get("labels") or ():
        s = str(lbl or "").strip()
        if s.startswith("project:") and not discovered_project:
            discovered_project = s.split(":", 1)[1].strip()

    bead_templates: list[RunbookBeadTemplate] = []
    for child in descendants:
        cid = str(child.get("id") or "").strip()
        nid = id_map[cid]
        raw_parent = str(child.get("parent_id") or child.get("parent") or "").strip()
        if not raw_parent and "." in cid:
            raw_parent = cid.rsplit(".", 1)[0]
        parent_nid = id_map.get(raw_parent, "") if raw_parent != clean_epic_id else ""

        agent_slug = ""
        phase_id = ""
        node_gates: list[str] = []
        clean_labels: list[str] = []
        for raw_lbl in child.get("labels") or ():
            lbl = str(raw_lbl or "").strip()
            if not lbl or is_reserved_stage_label(lbl) or lbl == "archived":
                continue
            if lbl.startswith(("project:", "runbook:")):
                continue
            if lbl.startswith("agent:"):
                cand_agent = lbl.split(":", 1)[1].strip()
                if AGENT_NAME_RE.fullmatch(cand_agent):
                    agent_slug = cand_agent
                continue
            if lbl.startswith("phase:"):
                phase_id = lbl.split(":", 1)[1].strip().lower()
                if phase_id and phase_id not in discovered_phases:
                    discovered_phases.append(phase_id)
                continue
            if lbl.startswith("gate:"):
                gname = lbl.split(":", 1)[1].strip().lower()
                if gname:
                    node_gates.append(gname)
                    if gname not in discovered_gates:
                        discovered_gates.append(gname)
                continue
            clean_labels.append(lbl)

        if not agent_slug:
            assignee = str(child.get("assignee") or "").strip()
            if assignee and AGENT_NAME_RE.fullmatch(assignee):
                agent_slug = assignee

        dep_nids = [id_map[d] for d in blocks_map.get(cid, ()) if d in id_map]
        prio_raw = child.get("priority")
        prio = int(prio_raw) if isinstance(prio_raw, int) and 0 <= prio_raw <= 4 else 2
        itype = str(child.get("issue_type") or "task").strip().lower()
        if itype not in ("task", "bug", "feature", "chore", "epic"):
            itype = "task"
        bead_templates.append(
            RunbookBeadTemplate(
                id=nid,
                title=str(child.get("title") or nid).strip(),
                description=str(child.get("description") or "").strip(),
                issue_type=itype,
                priority=prio,
                phase=phase_id,
                agent=agent_slug,
                labels=clean_labels,
                parent=parent_nid,
                depends_on=dep_nids,
                gates=node_gates,
            )
        )

    ordered_beads = topological_order_beads(bead_templates)

    eff_team = (team or "").strip() or "coding"
    if not TEAM_SLUG_RE.fullmatch(eff_team):
        raise ValueError(f"Invalid team slug '{eff_team}'")

    if discovered_phases:
        phases = [
            RunbookPhase(id=pid, label=pid.replace("-", " ").replace("_", " ").title()) for pid in discovered_phases
        ]
    else:
        phases = [RunbookPhase(id=p["id"], label=p["label"]) for p in DEFAULT_RUNBOOK_PHASES]

    gate_names = [g.strip().lower() for g in (gates or ()) if g.strip()] or discovered_gates or ["review", "verify"]
    gate_objs = [
        RunbookGate(name=g, kind=g if g in ("review", "lint", "verify") else "custom", required=True)
        for g in gate_names
    ]

    epic_title_raw = str(epic.get("title") or clean_slug).strip()
    epic_prio_raw = epic.get("priority")
    epic_prio = int(epic_prio_raw) if isinstance(epic_prio_raw, int) and 0 <= epic_prio_raw <= 4 else 2
    epic_clean_labels = [
        str(lbl).strip()
        for lbl in (epic.get("labels") or ())
        if str(lbl).strip()
        and not is_reserved_stage_label(str(lbl).strip())
        and str(lbl).strip() != "archived"
        and not str(lbl).strip().startswith(("project:", "runbook:"))
    ]

    runbook = validate_runbook_template(
        RunbookTemplate(
            slug=clean_slug,
            name=(name or "").strip() or epic_title_raw,
            description=(description or "").strip() or str(epic.get("description") or "").strip(),
            team=eff_team,
            project=discovered_project,
            launch_mode="wave",
            merge_into="main",
            phases=phases,
            gates=gate_objs,
            exit_criteria=[c.strip() for c in (exit_criteria or ()) if c.strip()],
            epic=RunbookEpicTemplate(
                title=f"{epic_title_raw}: {{{{title}}}}",
                description=str(epic.get("description") or "").strip(),
                priority=epic_prio,
                labels=epic_clean_labels,
            ),
            beads=ordered_beads,
            source="file",
        )
    )

    dest = Path(target_dir).expanduser() if target_dir is not None else Path(cfg.runbooks_dir).expanduser()
    saved_path = save_runbook(runbook, dest)
    hub_res: dict[str, Any] | None = None
    if not local_only:
        payload = runbook_to_dict(runbook)
        if store is not None and hasattr(store, "upsert_runbook"):
            hub_res = store.upsert_runbook(payload)
        elif hub_client is not None and hasattr(hub_client, "save_runbook"):
            hub_res = hub_client.save_runbook(payload)

    return {
        "saved": str(saved_path),
        "source_epic_id": clean_epic_id,
        "runbook": runbook_to_dict(runbook),
        "hub_synced": not local_only,
        **({"hub": hub_res} if hub_res is not None else {}),
    }
