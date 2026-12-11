"""Team runbook templates: YAML/dict schema, DAG validation, and progress helpers."""

from __future__ import annotations

import logging
import re
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from herdr_team._worktree_merge import validate_merge_branch
from herdr_team._worktree_probe import WorktreeError
from herdr_team.agents import AGENT_NAME_RE
from herdr_team.core.stage_labels import is_reserved_stage_label
from herdr_team.teams import TEAM_SLUG_RE, validate_project_slug

logger = logging.getLogger(__name__)


RUNBOOK_SLUG_RE = re.compile(r"^[a-z0-9-]{1,32}$")
RUNBOOK_NODE_ID_RE = re.compile(r"^[a-z0-9_-]{1,48}$")
RUNBOOK_PHASE_ID_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
VALID_RUNBOOK_MODES = frozenset({"wave", "lead", "team", "fanout"})
VALID_RUNBOOK_GATE_KINDS = frozenset({"review", "lint", "verify", "custom"})
VALID_BEAD_ISSUE_TYPES = frozenset({"task", "bug", "feature", "chore", "epic"})

DEFAULT_RUNBOOK_PHASES: tuple[dict[str, str], ...] = (
    {"id": "plan", "label": "Plan"},
    {"id": "build", "label": "Build"},
    {"id": "review", "label": "Review"},
    {"id": "verify", "label": "Verify"},
)

_VAR_TOKEN_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}")


def builtin_runbooks_dir() -> Path:
    """Return the package directory holding shipped built-in runbook YAML files."""
    return Path(__file__).resolve().parent / "builtin_runbooks"


def is_builtin_runbook(slug: str) -> bool:
    """Return True if `slug` corresponds to a shipped built-in runbook."""
    if not isinstance(slug, str) or not RUNBOOK_SLUG_RE.fullmatch(slug):
        return False
    bdir = builtin_runbooks_dir()
    return (bdir / f"{slug}.yaml").is_file() or (bdir / f"{slug}.yml").is_file()


@dataclass
class RunbookPhase:
    id: str
    label: str


@dataclass
class RunbookGate:
    name: str
    kind: str = "verify"
    cmd: str = ""
    required: bool = True


@dataclass
class RunbookEpicTemplate:
    title: str = "{{title}}"
    description: str = ""
    priority: int = 2
    labels: list[str] = field(default_factory=list)


@dataclass
class RunbookBeadTemplate:
    id: str
    title: str
    description: str = ""
    issue_type: str = "task"
    priority: int = 2
    phase: str = ""
    agent: str = ""
    labels: list[str] = field(default_factory=list)
    parent: str = ""
    depends_on: list[str] = field(default_factory=list)
    gates: list[str] = field(default_factory=list)
    exit_criteria: list[str] = field(default_factory=list)


@dataclass
class RunbookTemplate:
    slug: str
    name: str
    description: str = ""
    when_to_use: str = ""
    team: str = "coding"
    project: str = ""
    repo: str = ""
    default_machine: str | None = None
    launch_mode: str = "wave"
    merge_into: str = "main"
    auto_merge: bool = False
    max_concurrent_runs: int | None = None
    phases: list[RunbookPhase] = field(default_factory=list)
    gates: list[RunbookGate] = field(default_factory=list)
    exit_criteria: list[str] = field(default_factory=list)
    epic: RunbookEpicTemplate = field(default_factory=RunbookEpicTemplate)
    beads: list[RunbookBeadTemplate] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    source: str = "file"
    source_path: str | None = None


def render_template_vars(text: str, variables: Mapping[str, Any]) -> str:
    """Substitute `{{key}}` tokens cleanly while preserving unknown placeholders."""
    if not text:
        return ""

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key in variables and variables[key] is not None:
            return str(variables[key])
        return match.group(0)

    return _VAR_TOKEN_RE.sub(_replace, str(text))


def _opt_str(data: Mapping[str, Any], *keys: str, origin: str) -> str:
    for key in keys:
        if key in data:
            val = data[key]
            if val is None:
                return ""
            if not isinstance(val, str):
                raise ValueError(f"{origin}: field '{key}' must be a string")
            return val.strip()
    return ""


def _opt_nullable_str(data: Mapping[str, Any], *keys: str, origin: str) -> str | None:
    for key in keys:
        if key in data:
            val = data[key]
            if val is None or val == "":
                return None
            if not isinstance(val, str):
                raise ValueError(f"{origin}: field '{key}' must be a string or null")
            clean = val.strip()
            return clean or None
    return None


def _parse_str_list(raw: Any, field_name: str, origin: str) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(",") if part.strip()]
        return items
    if isinstance(raw, list) and all(isinstance(x, str) for x in raw):
        return [x.strip() for x in raw if x.strip()]
    raise ValueError(f"{origin}: '{field_name}' must be a list of strings")


def _parse_priority(raw: Any, origin: str, default: int = 2) -> int:
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool) or not isinstance(raw, int) or not (0 <= raw <= 4):
        raise ValueError(f"{origin}: 'priority' must be an integer between 0 and 4")
    return raw


def _parse_phases(raw: Any, origin: str) -> list[RunbookPhase]:
    if raw is None:
        return [RunbookPhase(id=p["id"], label=p["label"]) for p in DEFAULT_RUNBOOK_PHASES]
    if not isinstance(raw, list):
        raise ValueError(f"{origin}: 'phases' must be a list")
    if not raw:
        return [RunbookPhase(id=p["id"], label=p["label"]) for p in DEFAULT_RUNBOOK_PHASES]
    out: list[RunbookPhase] = []
    seen: set[str] = set()
    for idx, entry in enumerate(raw):
        if isinstance(entry, str):
            pid = entry.strip().lower()
            label = entry.strip().replace("-", " ").replace("_", " ").title() or pid
        elif isinstance(entry, Mapping):
            pid = str(entry.get("id") or "").strip().lower()
            label = str(entry.get("label") or pid.replace("-", " ").replace("_", " ").title()).strip()
        else:
            raise ValueError(f"{origin}: phases[{idx}] must be a string or mapping")
        if not pid or not RUNBOOK_PHASE_ID_RE.fullmatch(pid):
            raise ValueError(f"{origin}: phases[{idx}].id '{pid}' is invalid")
        if pid in seen:
            raise ValueError(f"{origin}: duplicate phase id '{pid}'")
        seen.add(pid)
        out.append(RunbookPhase(id=pid, label=label or pid))
    return out


def _parse_gates(raw: Any, origin: str) -> list[RunbookGate]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError(f"{origin}: 'gates' must be a list")
    out: list[RunbookGate] = []
    seen: set[str] = set()
    for idx, entry in enumerate(raw):
        if isinstance(entry, str):
            gname = entry.strip().lower()
            gkind = gname if gname in VALID_RUNBOOK_GATE_KINDS else "custom"
            gcmd = ""
            greq = True
        elif isinstance(entry, Mapping):
            gname = str(entry.get("name") or entry.get("kind") or "").strip()
            gkind = str(entry.get("kind") or gname or "verify").strip().lower()
            if gkind not in VALID_RUNBOOK_GATE_KINDS:
                raise ValueError(
                    f"{origin}: gates[{idx}].kind '{gkind}' must be one of {sorted(VALID_RUNBOOK_GATE_KINDS)}"
                )
            gcmd_raw = entry.get("cmd", "")
            if gcmd_raw is None:
                gcmd_raw = ""
            if not isinstance(gcmd_raw, str):
                raise ValueError(f"{origin}: gates[{idx}].cmd must be a string")
            gcmd = gcmd_raw.strip()
            greq_raw = entry.get("required", True)
            if not isinstance(greq_raw, bool):
                raise ValueError(f"{origin}: gates[{idx}].required must be a boolean")
            greq = greq_raw
        else:
            raise ValueError(f"{origin}: gates[{idx}] must be a string or mapping")
        if not gname:
            raise ValueError(f"{origin}: gates[{idx}].name must be non-empty")
        key = gname.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(RunbookGate(name=gname, kind=gkind, cmd=gcmd, required=greq))
    return out


def _flatten_bead_nodes(
    raw_beads: Any,
    origin: str,
    *,
    parent_id: str = "",
) -> list[RunbookBeadTemplate]:
    if not isinstance(raw_beads, list):
        raise ValueError(f"{origin}: 'beads' must be a list")
    out: list[RunbookBeadTemplate] = []
    for idx, raw in enumerate(raw_beads):
        node_origin = f"{origin}:beads[{idx}]"
        if not isinstance(raw, Mapping):
            raise ValueError(f"{node_origin} must be a mapping")
        nid = str(raw.get("id") or "").strip()
        if not nid or not RUNBOOK_NODE_ID_RE.fullmatch(nid):
            raise ValueError(f"{node_origin}.id '{nid}' must match ^[a-z0-9_-]{{1,48}}$")
        title = _opt_str(raw, "title", origin=node_origin)
        if not title:
            raise ValueError(f"{node_origin}.title must be a non-empty string")
        description = _opt_str(raw, "description", origin=node_origin)
        issue_type = _opt_str(raw, "issue_type", "issueType", origin=node_origin) or "task"
        if issue_type not in VALID_BEAD_ISSUE_TYPES:
            raise ValueError(f"{node_origin}.issue_type '{issue_type}' must be one of {sorted(VALID_BEAD_ISSUE_TYPES)}")
        priority = _parse_priority(raw.get("priority", 2), node_origin)
        phase = _opt_str(raw, "phase", origin=node_origin).lower()
        agent = _opt_str(raw, "agent", origin=node_origin)
        if agent and not AGENT_NAME_RE.fullmatch(agent):
            raise ValueError(f"{node_origin}.agent '{agent}' must match ^[a-z0-9-]{{1,32}}$")
        labels = _parse_str_list(raw.get("labels"), "labels", node_origin)
        for lbl in labels:
            if is_reserved_stage_label(lbl):
                raise ValueError(f"{node_origin}.labels cannot include reserved stage label '{lbl}'")
        explicit_parent = _opt_str(raw, "parent", origin=node_origin)
        eff_parent = explicit_parent or parent_id
        depends_on = _parse_str_list(raw.get("depends_on", raw.get("dependsOn")), "depends_on", node_origin)
        gates = [g.lower() for g in _parse_str_list(raw.get("gates"), "gates", node_origin)]
        exit_criteria = _parse_str_list(
            raw.get("exit_criteria", raw.get("exitCriteria")),
            "exit_criteria",
            node_origin,
        )
        out.append(
            RunbookBeadTemplate(
                id=nid,
                title=title,
                description=description,
                issue_type=issue_type,
                priority=priority,
                phase=phase,
                agent=agent,
                labels=labels,
                parent=eff_parent,
                depends_on=depends_on,
                gates=gates,
                exit_criteria=exit_criteria,
            )
        )
        children = raw.get("children")
        if children is not None:
            out.extend(_flatten_bead_nodes(children, f"{node_origin}.children", parent_id=nid))
    return out


def topological_order_beads(beads: Sequence[RunbookBeadTemplate]) -> list[RunbookBeadTemplate]:
    """Return beads ordered so every parent and `depends_on` blocker precedes its dependents."""
    by_id: dict[str, RunbookBeadTemplate] = {b.id: b for b in beads}
    indegree: dict[str, int] = {b.id: 0 for b in beads}
    outgoing: dict[str, list[str]] = {b.id: [] for b in beads}

    for b in beads:
        prereqs: list[str] = []
        if b.parent:
            prereqs.append(b.parent)
        prereqs.extend(b.depends_on)
        seen_pre: set[str] = set()
        for pre in prereqs:
            if pre not in by_id or pre in seen_pre:
                continue
            seen_pre.add(pre)
            outgoing[pre].append(b.id)
            indegree[b.id] += 1

    order_index = {b.id: idx for idx, b in enumerate(beads)}
    queue = deque(sorted((bid for bid, deg in indegree.items() if deg == 0), key=lambda k: order_index[k]))
    ordered: list[RunbookBeadTemplate] = []
    while queue:
        cur = queue.popleft()
        ordered.append(by_id[cur])
        for nxt in outgoing[cur]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                queue.append(nxt)
    if len(ordered) != len(beads):
        raise ValueError("Runbook bead tree/dependencies contain a cycle")
    return ordered


def validate_runbook_template(runbook: RunbookTemplate, origin: str = "<runbook>") -> RunbookTemplate:
    """Validate an in-memory RunbookTemplate including tree and DAG acyclicity."""
    if not isinstance(runbook.slug, str) or not RUNBOOK_SLUG_RE.fullmatch(runbook.slug):
        raise ValueError(f"{origin}: invalid runbook slug '{runbook.slug}' (must match ^[a-z0-9-]{{1,32}}$)")
    if not isinstance(runbook.name, str) or not runbook.name.strip():
        raise ValueError(f"{origin}: field 'name' must be a non-empty string")
    if not isinstance(runbook.team, str) or not TEAM_SLUG_RE.fullmatch(runbook.team):
        raise ValueError(f"{origin}: field 'team' '{runbook.team}' must match ^[a-z0-9-]{{1,32}}$")
    if runbook.project:
        runbook.project = validate_project_slug(runbook.project, allow_empty=True)
    if not isinstance(runbook.repo, str):
        raise ValueError(f"{origin}: field 'repo' must be a string")
    if runbook.launch_mode not in VALID_RUNBOOK_MODES:
        raise ValueError(
            f"{origin}: invalid launch_mode '{runbook.launch_mode}' (expected one of {sorted(VALID_RUNBOOK_MODES)})"
        )
    if runbook.merge_into:
        try:
            runbook.merge_into = validate_merge_branch(runbook.merge_into)
        except WorktreeError as exc:
            raise ValueError(f"{origin}: invalid merge_into '{runbook.merge_into}': {exc}") from exc
    if runbook.max_concurrent_runs is not None and (
        isinstance(runbook.max_concurrent_runs, bool)
        or not isinstance(runbook.max_concurrent_runs, int)
        or not (1 <= runbook.max_concurrent_runs <= 64)
    ):
        raise ValueError(f"{origin}: 'max_concurrent_runs' must be an integer between 1 and 64")

    for lbl in runbook.epic.labels:
        if is_reserved_stage_label(lbl):
            raise ValueError(f"{origin}: epic.labels cannot include reserved stage label '{lbl}'")

    if not runbook.beads:
        raise ValueError(f"{origin}: 'beads' must be a non-empty list")

    seen_ids: set[str] = set()
    for idx, b in enumerate(runbook.beads):
        if not RUNBOOK_NODE_ID_RE.fullmatch(b.id):
            raise ValueError(f"{origin}: beads[{idx}].id '{b.id}' is invalid")
        if b.id in seen_ids:
            raise ValueError(f"{origin}: duplicate bead template id '{b.id}'")
        seen_ids.add(b.id)
        if not b.title.strip():
            raise ValueError(f"{origin}: beads[{idx}].title must be non-empty")
        if b.issue_type not in VALID_BEAD_ISSUE_TYPES:
            raise ValueError(f"{origin}: beads[{idx}].issue_type '{b.issue_type}' is invalid")
        if b.agent and not AGENT_NAME_RE.fullmatch(b.agent):
            raise ValueError(f"{origin}: beads[{idx}].agent '{b.agent}' is invalid")
        for lbl in b.labels:
            if is_reserved_stage_label(lbl):
                raise ValueError(f"{origin}: beads[{idx}].labels cannot include reserved stage label '{lbl}'")

    for idx, b in enumerate(runbook.beads):
        if b.parent:
            if b.parent == b.id:
                raise ValueError(f"{origin}: beads[{idx}] '{b.id}' cannot be its own parent")
            if b.parent not in seen_ids:
                raise ValueError(f"{origin}: beads[{idx}] '{b.id}' references unknown parent '{b.parent}'")
        for dep in b.depends_on:
            if dep == b.id:
                raise ValueError(f"{origin}: beads[{idx}] '{b.id}' cannot depend on itself")
            if dep not in seen_ids:
                raise ValueError(f"{origin}: beads[{idx}] '{b.id}' depends_on unknown node '{dep}'")

    topological_order_beads(runbook.beads)
    return runbook


def runbook_from_dict(data: Mapping[str, Any], source_path: str | Path | None = None) -> RunbookTemplate:
    """Build and validate a RunbookTemplate from a mapping."""
    origin = str(source_path) if source_path is not None else "<dict>"
    if not isinstance(data, Mapping):
        raise ValueError(f"{origin}: runbook must be a mapping")

    slug = _opt_str(data, "slug", origin=origin)
    if not slug:
        raise ValueError(f"{origin}: field 'slug' must be a non-empty string")
    name = _opt_str(data, "name", origin=origin)
    if not name:
        raise ValueError(f"{origin}: field 'name' must be a non-empty string")
    description = _opt_str(data, "description", origin=origin)
    when_to_use = _opt_str(data, "when_to_use", "whenToUse", origin=origin)
    team = _opt_str(data, "team", "team_slug", "teamSlug", origin=origin) or "coding"
    project = _opt_str(data, "project", origin=origin)
    repo = _opt_str(data, "repo", origin=origin)
    default_machine = _opt_nullable_str(data, "default_machine", "defaultMachine", origin=origin)
    launch_mode = _opt_str(data, "launch_mode", "launchMode", origin=origin) or "wave"
    merge_into = _opt_str(data, "merge_into", "mergeInto", origin=origin) or "main"

    raw_auto_merge = data.get("auto_merge", data.get("autoMerge", False))
    if not isinstance(raw_auto_merge, bool):
        raise ValueError(f"{origin}: field 'auto_merge' must be a boolean")

    raw_mcr = data.get("max_concurrent_runs", data.get("maxConcurrentRuns"))
    max_concurrent_runs: int | None
    if raw_mcr is None or raw_mcr == "":
        max_concurrent_runs = None
    elif isinstance(raw_mcr, bool) or not isinstance(raw_mcr, int):
        raise ValueError(f"{origin}: field 'max_concurrent_runs' must be an integer")
    else:
        max_concurrent_runs = raw_mcr

    phases = _parse_phases(data.get("phases"), origin)
    gates = _parse_gates(data.get("gates"), origin)
    exit_criteria = _parse_str_list(data.get("exit_criteria", data.get("exitCriteria")), "exit_criteria", origin)

    epic_raw = data.get("epic")
    if epic_raw is None:
        epic = RunbookEpicTemplate(title=f"{name}: {{{{title}}}}", description=description)
    elif isinstance(epic_raw, Mapping):
        epic_labels = _parse_str_list(epic_raw.get("labels"), "epic.labels", origin)
        epic = RunbookEpicTemplate(
            title=_opt_str(epic_raw, "title", origin=f"{origin}:epic") or f"{name}: {{{{title}}}}",
            description=_opt_str(epic_raw, "description", origin=f"{origin}:epic"),
            priority=_parse_priority(epic_raw.get("priority", 2), f"{origin}:epic"),
            labels=epic_labels,
        )
    else:
        raise ValueError(f"{origin}: field 'epic' must be a mapping")

    beads_raw = data.get("beads")
    beads = _flatten_bead_nodes(beads_raw, origin)
    tags = _parse_str_list(data.get("tags"), "tags", origin)
    source = _opt_str(data, "source", origin=origin) or "file"

    rb = RunbookTemplate(
        slug=slug,
        name=name,
        description=description,
        when_to_use=when_to_use,
        team=team,
        project=project,
        repo=repo,
        default_machine=default_machine,
        launch_mode=launch_mode,
        merge_into=merge_into,
        auto_merge=raw_auto_merge,
        max_concurrent_runs=max_concurrent_runs,
        phases=phases,
        gates=gates,
        exit_criteria=exit_criteria,
        epic=epic,
        beads=beads,
        tags=tags,
        source=source,
        source_path=str(source_path) if source_path is not None else None,
    )
    return validate_runbook_template(rb, origin=origin)
