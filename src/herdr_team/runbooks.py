"""Team runbook templates: YAML/dict schema, DAG validation, and progress helpers."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from herdr_team._runbook_schema import (
    DEFAULT_RUNBOOK_PHASES,
    RUNBOOK_NODE_ID_RE,
    RUNBOOK_PHASE_ID_RE,
    RUNBOOK_SLUG_RE,
    VALID_BEAD_ISSUE_TYPES,
    VALID_RUNBOOK_GATE_KINDS,
    VALID_RUNBOOK_MODES,
    RunbookBeadTemplate,
    RunbookEpicTemplate,
    RunbookGate,
    RunbookPhase,
    RunbookTemplate,
    _opt_nullable_str,
    _opt_str,
    _parse_gates,
    _parse_phases,
    _parse_priority,
    _parse_str_list,
    builtin_runbooks_dir,
    is_builtin_runbook,
    is_reserved_stage_label,
    render_template_vars,
    runbook_from_dict,
    topological_order_beads,
    validate_runbook_template,
)
from herdr_team.agents import FileParseError
from herdr_team.core.atomic_io import atomic_write_text as _atomic_write_text

logger = logging.getLogger(__name__)


def runbook_to_dict(runbook: RunbookTemplate) -> dict[str, Any]:
    """Serialize a RunbookTemplate to a JSON/YAML-compatible dictionary."""
    return {
        "slug": runbook.slug,
        "name": runbook.name,
        "description": runbook.description,
        "when_to_use": runbook.when_to_use,
        "team": runbook.team,
        "project": runbook.project,
        "repo": runbook.repo,
        "default_machine": runbook.default_machine,
        "launch_mode": runbook.launch_mode,
        "merge_into": runbook.merge_into,
        "auto_merge": runbook.auto_merge,
        "max_concurrent_runs": runbook.max_concurrent_runs,
        "phases": [{"id": p.id, "label": p.label} for p in runbook.phases],
        "gates": [
            {
                "name": g.name,
                "kind": g.kind,
                "cmd": g.cmd,
                "required": g.required,
            }
            for g in runbook.gates
        ],
        "exit_criteria": list(runbook.exit_criteria),
        "epic": {
            "title": runbook.epic.title,
            "description": runbook.epic.description,
            "priority": runbook.epic.priority,
            "labels": list(runbook.epic.labels),
        },
        "beads": [
            {
                "id": b.id,
                "title": b.title,
                "description": b.description,
                "issue_type": b.issue_type,
                "priority": b.priority,
                "phase": b.phase,
                "agent": b.agent,
                "labels": list(b.labels),
                "parent": b.parent,
                "depends_on": list(b.depends_on),
                "gates": list(b.gates),
                "exit_criteria": list(b.exit_criteria),
            }
            for b in runbook.beads
        ],
        "tags": list(runbook.tags),
        "source": runbook.source,
        "source_path": runbook.source_path,
    }


def parse_runbook_yaml(text: str, source_path: str | Path | None = None) -> RunbookTemplate:
    """Parse and validate a runbook YAML document."""
    origin = str(source_path) if source_path is not None else "<string>"
    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise FileParseError(f"{origin}: invalid YAML: {exc}", path=source_path) from exc
    if not isinstance(loaded, dict):
        raise FileParseError(f"{origin}: runbook YAML root must be a mapping", path=source_path)
    try:
        return runbook_from_dict(loaded, source_path=source_path)
    except ValueError as exc:
        if isinstance(exc, FileParseError):
            raise
        raise FileParseError(str(exc), path=source_path) from exc


def runbook_to_yaml(runbook: RunbookTemplate) -> str:
    """Render a validated RunbookTemplate as clean ASCII YAML."""
    validate_runbook_template(runbook)
    doc: dict[str, Any] = {
        "slug": runbook.slug,
        "name": runbook.name,
    }
    if runbook.description:
        doc["description"] = runbook.description
    if runbook.when_to_use:
        doc["when_to_use"] = runbook.when_to_use
    doc["team"] = runbook.team
    if runbook.project:
        doc["project"] = runbook.project
    if runbook.repo:
        doc["repo"] = runbook.repo
    if runbook.default_machine is not None:
        doc["default_machine"] = runbook.default_machine
    doc["launch_mode"] = runbook.launch_mode
    if runbook.merge_into:
        doc["merge_into"] = runbook.merge_into
    if runbook.auto_merge:
        doc["auto_merge"] = True
    if runbook.max_concurrent_runs is not None:
        doc["max_concurrent_runs"] = runbook.max_concurrent_runs
    if runbook.phases:
        doc["phases"] = [{"id": p.id, "label": p.label} for p in runbook.phases]
    if runbook.gates:
        doc["gates"] = [
            {
                "name": g.name,
                "kind": g.kind,
                **({"cmd": g.cmd} if g.cmd else {}),
                "required": g.required,
            }
            for g in runbook.gates
        ]
    if runbook.exit_criteria:
        doc["exit_criteria"] = list(runbook.exit_criteria)
    doc["epic"] = {
        "title": runbook.epic.title,
        **({"description": runbook.epic.description} if runbook.epic.description else {}),
        "priority": runbook.epic.priority,
        **({"labels": list(runbook.epic.labels)} if runbook.epic.labels else {}),
    }
    doc["beads"] = []
    for b in runbook.beads:
        entry: dict[str, Any] = {
            "id": b.id,
            "title": b.title,
        }
        if b.description:
            entry["description"] = b.description
        if b.issue_type != "task":
            entry["issue_type"] = b.issue_type
        if b.priority != 2:
            entry["priority"] = b.priority
        if b.phase:
            entry["phase"] = b.phase
        if b.agent:
            entry["agent"] = b.agent
        if b.labels:
            entry["labels"] = list(b.labels)
        if b.parent:
            entry["parent"] = b.parent
        if b.depends_on:
            entry["depends_on"] = list(b.depends_on)
        if b.gates:
            entry["gates"] = list(b.gates)
        if b.exit_criteria:
            entry["exit_criteria"] = list(b.exit_criteria)
        doc["beads"].append(entry)
    if runbook.tags:
        doc["tags"] = list(runbook.tags)
    return yaml.safe_dump(doc, sort_keys=False, allow_unicode=False)


def _default_runbook_search_dirs() -> list[Path]:
    return [
        Path("runbooks"),
        Path("~/.config/herdr-team/runbooks"),
        builtin_runbooks_dir(),
    ]


def load_runbook(
    slug: str,
    search_dirs: Iterable[str | Path] | None = None,
    *,
    include_builtin: bool = True,
) -> RunbookTemplate:
    """Load a RunbookTemplate by slug from search_dirs (earlier dirs override later ones)."""
    if not RUNBOOK_SLUG_RE.fullmatch(slug):
        raise ValueError(f"Invalid runbook slug '{slug}' (must match ^[a-z0-9-]{{1,32}}$)")

    dirs = list(search_dirs) if search_dirs is not None else _default_runbook_search_dirs()
    bdir = builtin_runbooks_dir().resolve()
    if include_builtin and all(Path(d).expanduser().resolve() != bdir for d in dirs):
        dirs.append(bdir)

    for d in dirs:
        base = Path(d).expanduser()
        is_builtin = base.resolve() == bdir
        for ext in (".yaml", ".yml"):
            candidate = base / f"{slug}{ext}"
            if candidate.is_file():
                try:
                    raw = candidate.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError) as exc:
                    raise FileParseError(
                        f"{candidate}: failed to read runbook file: {exc}",
                        path=candidate,
                    ) from exc
                rb = parse_runbook_yaml(raw, source_path=candidate)
                if rb.slug != slug:
                    raise FileParseError(
                        f"{candidate}: runbook YAML slug '{rb.slug}' does not match filename '{slug}'",
                        path=candidate,
                    )
                rb.source = "builtin" if is_builtin else "file"
                return rb

    searched = ", ".join(str(Path(d).expanduser()) for d in dirs)
    raise FileNotFoundError(f"Runbook '{slug}' not found in: {searched}")


def list_runbooks(
    search_dirs: Iterable[str | Path] | None = None,
    *,
    include_builtin: bool = True,
    diagnostics: list[dict[str, str]] | None = None,
) -> list[RunbookTemplate]:
    """List all valid runbook templates across search_dirs (earlier dirs override later ones)."""
    dirs = list(search_dirs) if search_dirs is not None else _default_runbook_search_dirs()
    bdir = builtin_runbooks_dir().resolve()
    if include_builtin and all(Path(d).expanduser().resolve() != bdir for d in dirs):
        dirs.append(bdir)

    by_slug: dict[str, RunbookTemplate] = {}
    for d in dirs:
        dir_path = Path(d).expanduser()
        if not dir_path.is_dir():
            continue
        is_builtin = dir_path.resolve() == bdir
        seen_in_dir: set[str] = set()
        files = sorted(list(dir_path.glob("*.yaml")) + list(dir_path.glob("*.yml")))
        for yaml_file in files:
            try:
                raw = yaml_file.read_text(encoding="utf-8")
                rb = parse_runbook_yaml(raw, source_path=yaml_file)
            except (OSError, UnicodeDecodeError, ValueError, yaml.YAMLError) as exc:
                logger.warning("Skipping invalid runbook file %s: %s", yaml_file, exc)
                if diagnostics is not None:
                    diagnostics.append({"path": str(yaml_file), "kind": "malformed", "error": str(exc)})
                continue
            rb.source = "builtin" if is_builtin else "file"
            if rb.slug in seen_in_dir:
                logger.warning("Skipping duplicate runbook slug '%s' in %s", rb.slug, yaml_file)
                continue
            seen_in_dir.add(rb.slug)
            if rb.slug not in by_slug:
                by_slug[rb.slug] = rb
    return [by_slug[k] for k in sorted(by_slug)]


def save_runbook(runbook: RunbookTemplate, target_dir: str | Path) -> Path:
    """Write a validated RunbookTemplate as clean ASCII YAML to `<target_dir>/<slug>.yaml`."""
    rendered = runbook_to_yaml(runbook)
    dest_dir = Path(target_dir).expanduser()
    dest_dir.mkdir(parents=True, exist_ok=True)
    out_path = dest_dir / f"{runbook.slug}.yaml"
    _atomic_write_text(out_path, rendered)
    runbook.source_path = str(out_path)
    return out_path


def delete_runbook_file(slug: str, target_dir: str | Path) -> bool:
    """Validate slug and delete `<target_dir>/<slug>.yaml` (or `.yml`) if present."""
    if not isinstance(slug, str) or not RUNBOOK_SLUG_RE.fullmatch(slug):
        raise ValueError(f"Invalid runbook slug '{slug}' (must match ^[a-z0-9-]{{1,32}}$)")
    dest_dir = Path(target_dir).expanduser()
    deleted = False
    for ext in (".yaml", ".yml"):
        candidate = dest_dir / f"{slug}{ext}"
        if candidate.is_file():
            candidate.unlink()
            deleted = True
    return deleted


def compute_runbook_progress(
    phases: Sequence[RunbookPhase | Mapping[str, Any]],
    child_beads: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Compute per-phase progress strip states (`pending`, `active`, `blocked`, `done`)."""
    norm_phases: list[tuple[str, str]] = []
    for p in phases:
        if isinstance(p, RunbookPhase):
            norm_phases.append((p.id, p.label))
        else:
            pid = str(p.get("id") or "").strip().lower()
            lbl = str(p.get("label") or pid).strip()
            if pid:
                norm_phases.append((pid, lbl))
    if not norm_phases:
        norm_phases = [(p["id"], p["label"]) for p in DEFAULT_RUNBOOK_PHASES]

    buckets: dict[str, list[Mapping[str, Any]]] = {pid: [] for pid, _ in norm_phases}
    for b in child_beads:
        phase = ""
        for lbl in b.get("labels") or ():
            s = str(lbl or "").strip()
            if s.startswith("phase:"):
                phase = s.split(":", 1)[1].strip().lower()
                break
        if phase in buckets:
            buckets[phase].append(b)

    out: list[dict[str, Any]] = []
    for pid, label in norm_phases:
        items = buckets.get(pid, [])
        total = len(items)
        done = sum(1 for b in items if str(b.get("status") or "").lower() == "closed")
        blocked = sum(
            1
            for b in items
            if str(b.get("status") or "").lower() == "blocked"
            or any(
                str(lbl or "").strip() in ("stage:needs-human", "stage:failed", "needs-human", "failed")
                for lbl in (b.get("labels") or ())
            )
        )
        active = sum(
            1
            for b in items
            if str(b.get("status") or "").lower() == "in_progress"
            or any(str(lbl or "").strip() in ("stage:review", "review") for lbl in (b.get("labels") or ()))
        )
        if total == 0:
            state = "pending"
        elif done == total:
            state = "done"
        elif blocked > 0:
            state = "blocked"
        elif active > 0 or done > 0:
            state = "active"
        else:
            state = "pending"
        out.append(
            {
                "id": pid,
                "label": label,
                "total": total,
                "done": done,
                "active": active,
                "blocked": blocked,
                "status": state,
            }
        )
    return out


__all__ = [
    "DEFAULT_RUNBOOK_PHASES",
    "RUNBOOK_NODE_ID_RE",
    "RUNBOOK_PHASE_ID_RE",
    "RUNBOOK_SLUG_RE",
    "VALID_BEAD_ISSUE_TYPES",
    "VALID_RUNBOOK_GATE_KINDS",
    "VALID_RUNBOOK_MODES",
    "RunbookBeadTemplate",
    "RunbookEpicTemplate",
    "RunbookGate",
    "RunbookPhase",
    "RunbookTemplate",
    "_default_runbook_search_dirs",
    "_opt_nullable_str",
    "_opt_str",
    "_parse_gates",
    "_parse_phases",
    "_parse_priority",
    "_parse_str_list",
    "builtin_runbooks_dir",
    "compute_runbook_progress",
    "delete_runbook_file",
    "is_builtin_runbook",
    "is_reserved_stage_label",
    "list_runbooks",
    "load_runbook",
    "parse_runbook_yaml",
    "render_template_vars",
    "runbook_from_dict",
    "runbook_to_dict",
    "runbook_to_yaml",
    "save_runbook",
    "topological_order_beads",
    "validate_runbook_template",
]
