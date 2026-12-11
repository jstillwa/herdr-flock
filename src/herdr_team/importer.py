"""General-purpose importer for agent rosters."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from herdr_team.agents import AGENT_NAME_RE, AgentProfile
from herdr_team.teams import TEAM_SLUG_RE, TeamMember, TeamPreset, validate_project_slug

_RANDOM_ID_SUFFIX_RE = re.compile(r"-[a-z0-9]{8}$")
_NON_SLUG_RE = re.compile(r"[^a-z0-9-]+")
_MULTI_DASH_RE = re.compile(r"-{2,}")
_VALID_RAW_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

_PROVIDER_TO_HARNESS: dict[str, str] = {
    "claude": "claude",
    "antigravity": "agy",
    "pi": "pi",
    "codex": "codex",
}

_DEFAULT_MODELS: dict[str, str] = {
    "claude": "sonnet",
    "agy": "gemini-4-neon-high",
    "pi": "sonnet",
    "codex": "gpt-5.3-codex",
}

_PREFERRED_LEADS: tuple[str, ...] = ("ilsa", "warden", "planner", "lead")
_LEGACY_HIVE_TOOL_TOKENS: tuple[str, ...] = (
    "fleet.json",
    "registry.json",
    "commands.md",
    "claude agents",
    "hive siblings",
)

_LEGACY_IPC_LINE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"agents/[^\s/]+/(?:outbox|inbox)", re.IGNORECASE),
    re.compile(r"hire-requests/", re.IGNORECASE),
    re.compile(r"spawn-requests/", re.IGNORECASE),
    re.compile(r"tasks\.json\s+cards:", re.IGNORECASE),
    re.compile(r"munder-difflin/hire", re.IGNORECASE),
    re.compile(r"\b(?:fleet\.json|registry\.json|commands\.md)\b", re.IGNORECASE),
)
_LEGACY_IPC_DIR_PATTERN = re.compile(r"(?:^|[\s`'(])(?:outbox|inbox)/", re.IGNORECASE)
_HANDOFF_NARRATIVE_PREFIX_RE = re.compile(
    r"^(?:-\s*\*\*)?(?:State|Next)\s*:?\*\*\s*:?|^(?:State|Next):",
    re.IGNORECASE,
)


def _scrub_legacy_hive_ipc(text: str) -> str:
    """Strip legacy Munder Difflin IPC lines while preserving project domain facts and lessons."""
    if not text:
        return ""
    norm = text.replace("\r\n", "\n")
    kept_lines: list[str] = []
    for raw_line in norm.splitlines():
        stripped = raw_line.strip()
        if any(pat.search(raw_line) for pat in _LEGACY_IPC_LINE_PATTERNS):
            continue
        if _LEGACY_IPC_DIR_PATTERN.search(raw_line) and not _HANDOFF_NARRATIVE_PREFIX_RE.match(stripped):
            continue
        kept_lines.append(raw_line)
    cleaned = "\n".join(kept_lines)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return f"{cleaned}\n" if cleaned else ""


def _strip_legacy_hive_lines(text: str) -> str:
    """Remove Munder Difflin-specific tool references while keeping clean role prose."""
    if not text:
        return ""
    scrubbed = _scrub_legacy_hive_ipc(text)
    kept_lines: list[str] = []
    for raw_line in scrubbed.replace("\r\n", "\n").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        lower = line.lower()
        if any(tok in lower for tok in _LEGACY_HIVE_TOOL_TOKENS):
            continue
        if re.match(r"^-\s*(?:Capabilities|Working directory):", line, re.IGNORECASE):
            continue
        if line.startswith("#"):
            continue
        kept_lines.append(line)
    return "\n".join(kept_lines).strip()


def _derive_orchestrator_slug(raw_name: str, used_slugs: set[str]) -> str:
    """Derive clean orchestrator slug from display name, falling back to 'orchestrator'."""
    cleaned = (raw_name or "").strip().lower()
    cleaned = _NON_SLUG_RE.sub("-", cleaned)
    cleaned = _MULTI_DASH_RE.sub("-", cleaned).strip("-")
    candidate = cleaned[:32].rstrip("-")
    if not candidate or candidate in used_slugs or not AGENT_NAME_RE.fullmatch(candidate):
        return _derive_slug("orchestrator", used_slugs)
    used_slugs.add(candidate)
    return candidate


def _extract_orchestrator_identity_prose(text: str) -> str:
    """Extract role prose lines from an orchestrator identity.md, stripped of legacy tools."""
    norm = (text or "").replace("\r\n", "\n")
    prose_lines: list[str] = []
    for raw_line in norm.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if re.match(r"^-\s*(?:Role|Capabilities|Working directory):", line, re.IGNORECASE):
            continue
        cleaned = _strip_legacy_hive_lines(line)
        if not cleaned:
            continue
        if cleaned.startswith("- "):
            cleaned = cleaned[2:].strip()
        if cleaned:
            prose_lines.append(cleaned)
    return " ".join(prose_lines).strip()


def _validate_raw_agent_id(raw_id: str, agents_root: Path) -> Path:
    """Validate raw roster agent ID against path traversal and resolve its directory."""
    if (
        not raw_id
        or raw_id in (".", "..")
        or "/" in raw_id
        or "\\" in raw_id
        or ".." in raw_id
        or not _VALID_RAW_ID_RE.fullmatch(raw_id)
    ):
        raise ValueError(f"invalid_agent_id: '{raw_id}'")
    resolved_root = agents_root.resolve(strict=False)
    agent_dir = (resolved_root / raw_id).resolve(strict=False)
    if not agent_dir.is_relative_to(resolved_root):
        raise ValueError(f"invalid_agent_id: '{raw_id}'")
    return agent_dir


def _derive_slug(raw_id: str, used_slugs: set[str]) -> str:
    """Derive a unique valid agent slug (^[a-z0-9-]{1,32}$) from a roster id."""
    cleaned = (raw_id or "").strip().lower()
    cleaned = _RANDOM_ID_SUFFIX_RE.sub("", cleaned)
    cleaned = _NON_SLUG_RE.sub("-", cleaned)
    cleaned = _MULTI_DASH_RE.sub("-", cleaned).strip("-")
    if not cleaned:
        cleaned = "agent"
    base = cleaned[:32].rstrip("-") or "agent"

    candidate = base
    idx = 2
    while candidate in used_slugs:
        suffix = f"-{idx}"
        head = base[: 32 - len(suffix)].rstrip("-") or "a"
        candidate = f"{head}{suffix}"
        idx += 1

    if not AGENT_NAME_RE.fullmatch(candidate):
        raise ValueError(f"Failed to derive valid agent slug from '{raw_id}'")
    used_slugs.add(candidate)
    return candidate


def _derive_team_slug(project: str, used_slugs: set[str]) -> str:
    """Derive a unique valid team slug (^[a-z0-9-]{1,32}$) from a project slug."""
    base = project[:32].rstrip("-")
    if not base or not TEAM_SLUG_RE.fullmatch(base):
        raise ValueError(f"Derived team slug '{base}' for project '{project}' is invalid")

    candidate = base
    idx = 2
    while candidate in used_slugs:
        suffix = f"-{idx}"
        head = base[: 32 - len(suffix)].rstrip("-") or "t"
        candidate = f"{head}{suffix}"
        idx += 1

    if not TEAM_SLUG_RE.fullmatch(candidate):
        raise ValueError(f"Derived team slug '{candidate}' for project '{project}' is invalid")
    used_slugs.add(candidate)
    return candidate


def _normalize_model(harness: str, raw_model: Any) -> str:
    """Normalize provider display model names (especially agy) into CLI model flags."""
    if not isinstance(raw_model, str) or not raw_model.strip():
        return _DEFAULT_MODELS.get(harness, "sonnet")
    cleaned = raw_model.strip()
    if harness != "agy":
        return cleaned

    normalized = cleaned.lower()
    normalized = normalized.replace("(", " ").replace(")", " ")
    normalized = re.sub(r"[^a-z0-9.-]+", "-", normalized)
    normalized = _MULTI_DASH_RE.sub("-", normalized).strip("-")
    return normalized or _DEFAULT_MODELS["agy"]


def _parse_identity_md(text: str) -> tuple[str, str]:
    """Extract (role_text, working_directory) from an identity.md document."""
    norm = (text or "").replace("\r\n", "\n")
    role_text = ""
    working_dir = ""

    role_match = re.search(
        r"(?ms)^-\s*Role:\s*(.*?)(?=\n-\s*(?:Capabilities|Working directory):|\Z)",
        norm,
    )
    if role_match:
        role_text = role_match.group(1).strip()

    cwd_match = re.search(r"(?m)^-\s*Working directory:\s*(.+?)\s*$", norm)
    if cwd_match:
        working_dir = cwd_match.group(1).strip()

    return role_text, working_dir


def _extract_short_role(role_definition: str, display_name: str) -> str:
    """Extract a concise one-line role summary for listings and team rosters."""
    text = (role_definition or "").strip()
    if not text:
        return display_name
    first_line = text.splitlines()[0].strip()
    sentence = first_line.split(". ")[0].strip().rstrip(".")
    if 0 < len(sentence) <= 100:
        return sentence
    if 0 < len(first_line) <= 100:
        return first_line
    return display_name


def _extract_short_description(role_definition: str, display_name: str) -> str:
    """Extract a concise description paragraph capped for UI/YAML metadata."""
    text = (role_definition or "").strip()
    if not text:
        return display_name
    first_para = text.split("\n\n", 1)[0].strip()
    collapsed = " ".join(line.strip() for line in first_para.splitlines() if line.strip())
    if len(collapsed) <= 240:
        return collapsed
    return collapsed[:237].rstrip() + "..."


def _is_worktree_cwd(cwd: str) -> bool:
    norm = cwd.replace("\\", "/")
    return "/worktrees/" in norm or norm.endswith("/worktrees")


_HOME_CLAUDE_RE = re.compile(r"(?:/Users/[^/\s'\"]+|/home/[^/\s'\"]+)/\.claude/")


def _relativize_project_paths(text: str, project_cwd: str) -> str:
    """Rewrite absolute project-root and home .claude paths to portable relative paths."""
    out = text or ""
    if not out:
        return out
    clean_cwd = str(project_cwd or "").strip().rstrip("/")
    if clean_cwd and not _is_worktree_cwd(clean_cwd):
        out = out.replace(f"{clean_cwd}/", "./")
        out = re.sub(rf"{re.escape(clean_cwd)}(?=[\s,.;:)'\"]|$)", ".", out)
    out = _HOME_CLAUDE_RE.sub("~/.claude/", out)
    return out


def _select_project_repo(cwds: list[str]) -> str:
    shared = [c.strip() for c in cwds if c and c.strip() and not _is_worktree_cwd(c)]
    if not shared:
        return ""
    counts = Counter(shared)
    return counts.most_common(1)[0][0]


def _pick_project_lead(project_profiles: list[AgentProfile]) -> str:
    slugs = [p.slug for p in project_profiles]
    slug_set = set(slugs)
    for preferred in _PREFERRED_LEADS:
        if preferred in slug_set:
            return preferred
    return slugs[0]


def _parse_project_filter(projects: Iterable[str] | str | None) -> set[str] | None:
    if projects is None:
        return None
    if isinstance(projects, str):
        items = [p.strip() for p in projects.split(",") if p.strip()]
        return set(items) if items else None
    items = [str(p).strip() for p in projects if str(p).strip()]
    return set(items) if items else None


def import_roster(
    source_dir: str | Path,
    projects: Iterable[str] | str | None = None,
    default_machine: str = "local",
    include_orchestrator: bool = True,
) -> dict[str, Any]:
    """Import active project agents, team presets, and global role memory from a roster directory."""
    root = Path(source_dir).expanduser()
    roster_path = root / "roster.json"
    if not roster_path.is_file():
        raise FileNotFoundError(f"Roster file not found: {roster_path}")

    raw_roster = json.loads(roster_path.read_text(encoding="utf-8"))
    if not isinstance(raw_roster, dict) or not isinstance(raw_roster.get("agents"), list):
        raise ValueError(f"Invalid roster.json structure in {roster_path}")

    project_filter = _parse_project_filter(projects)
    eff_machine = default_machine.strip() if isinstance(default_machine, str) and default_machine.strip() else None

    used_slugs: set[str] = set()
    imported_agents: list[AgentProfile] = []
    agents_by_project: dict[str, list[AgentProfile]] = {}
    cwds_by_project: dict[str, list[str]] = {}
    agent_states: list[dict[str, str]] = []
    skipped: list[dict[str, str]] = []
    agents_root = (root / "hive" / "agents").resolve(strict=False)
    god_entry: tuple[dict[str, Any], Path, str] | None = None

    for entry in raw_roster["agents"]:
        if not isinstance(entry, dict):
            continue
        raw_id = str(entry.get("id") or "").strip()
        agent_dir = _validate_raw_agent_id(raw_id, agents_root)
        project = str(entry.get("project") or "").strip()

        if entry.get("archived"):
            skipped.append({"id": raw_id, "reason": "archived"})
            continue
        if entry.get("isGod") or raw_id == "god":
            if include_orchestrator and god_entry is None:
                god_entry = (entry, agent_dir, raw_id)
            else:
                skipped.append({"id": raw_id, "reason": "god"})
            continue
        if raw_id.startswith("worker-"):
            skipped.append({"id": raw_id, "reason": "temp_worker"})
            continue
        if not project:
            skipped.append({"id": raw_id, "reason": "missing_project"})
            continue
        if project_filter is None:
            if project == "hive":
                skipped.append({"id": raw_id, "reason": "hive_project"})
                continue
        elif project not in project_filter:
            skipped.append({"id": raw_id, "reason": f"filtered_project:{project}"})
            continue

        validate_project_slug(project)

        provider = str(entry.get("provider") or "").strip().lower()
        if provider not in _PROVIDER_TO_HARNESS:
            raise ValueError(f"Unsupported provider '{provider}' for agent '{raw_id}'")
        harness = _PROVIDER_TO_HARNESS[provider]
        model = _normalize_model(harness, entry.get("model"))
        slug = _derive_slug(raw_id, used_slugs)
        display_name = str(entry.get("name") or slug).strip() or slug

        identity_path = agent_dir / "identity.md"
        memory_path = agent_dir / "memory.md"

        id_role_text = ""
        id_cwd = ""
        if identity_path.is_file():
            id_role_text, id_cwd = _parse_identity_md(_scrub_legacy_hive_ipc(identity_path.read_text(encoding="utf-8")))

        raw_cwd = str(entry.get("cwd") or id_cwd or "").strip()
        if raw_cwd:
            cwds_by_project.setdefault(project, []).append(raw_cwd)

        raw_desc = str(entry.get("description") or "").strip()
        role_definition = _relativize_project_paths(raw_desc or id_role_text, raw_cwd)
        short_role = _extract_short_role(role_definition, display_name)
        short_desc = _extract_short_description(role_definition, display_name)

        goal = _relativize_project_paths(str(entry.get("goal") or "").strip(), raw_cwd)
        body = f"Default Goal: {goal}" if goal else ""

        profile = AgentProfile(
            name=slug,
            slug=slug,
            display_name=display_name,
            harness=harness,
            model=model,
            role=short_role,
            description=short_desc,
            role_definition=role_definition,
            default_machine=eff_machine,
            body=body,
        )
        imported_agents.append(profile)
        agents_by_project.setdefault(project, []).append(profile)

        memory_md = _scrub_legacy_hive_ipc(memory_path.read_text(encoding="utf-8")) if memory_path.is_file() else ""
        agent_states.append(
            {
                "scope": "global",
                "agent": slug,
                "source_id": raw_id,
                "memory_md": memory_md,
            }
        )

    orchestrator_slug: str | None = None
    if include_orchestrator and god_entry is not None:
        g_entry, g_dir, g_raw_id = god_entry
        g_provider = str(g_entry.get("provider") or "").strip().lower()
        if g_provider not in _PROVIDER_TO_HARNESS:
            raise ValueError(f"Unsupported provider '{g_provider}' for agent '{g_raw_id}'")
        g_harness = _PROVIDER_TO_HARNESS[g_provider]
        g_model = _normalize_model(g_harness, g_entry.get("model"))
        g_raw_name = str(g_entry.get("name") or "").strip()
        orchestrator_slug = _derive_orchestrator_slug(g_raw_name, used_slugs)
        g_display_name = g_raw_name or "Floor Orchestrator"

        g_identity_path = g_dir / "identity.md"
        g_memory_path = g_dir / "memory.md"

        g_id_prose = ""
        if g_identity_path.is_file():
            g_id_prose = _extract_orchestrator_identity_prose(g_identity_path.read_text(encoding="utf-8"))

        g_desc = _strip_legacy_hive_lines(str(g_entry.get("description") or "").strip())
        role_parts = [p for p in (g_desc, g_id_prose) if p]
        if not role_parts:
            role_parts = [
                (
                    "You are the Floor Orchestrator across projects. Keep awareness of the whole team, "
                    "delegate execution to specialists, and own decomposition, sign-offs, conflicts, and integration."
                )
            ]
        g_role_def = " ".join(role_parts)
        g_short_desc = _extract_short_description(g_desc or g_role_def, g_display_name)

        g_body_lines = [
            (
                "Run the floor across projects: maintain awareness of the team, break work into beads, "
                "delegate execution to specialists, and personally own decomposition, sign-offs, conflicts, "
                "and integration rather than direct grunt work."
            ),
            "- Check live terminal status with `hc ls --all --json`.",
            (
                "- Manage project beads on the Board with `team beads list --project $TEAM_PROJECT --all`, "
                "`team beads ready --project $TEAM_PROJECT`, `team beads show <bead_id>`, "
                '`team beads create "<title>" --project $TEAM_PROJECT`, '
                '`team beads comment <bead_id> "..."`, and `team beads update <bead_id> ...`.'
            ),
            (
                "- FIRST reuse live persistent teammates via `team assign <agent> <bead_id> --project $TEAM_PROJECT` "
                "(check live floor with `hc ls --all --json`). If that teammate is busy, `team assign` "
                "automatically queues the bead FIFO to their existing terminal -- do NOT spawn duplicate "
                "terminals for an already-open specialist."
            ),
            (
                "- Use `team spawn <agent> <bead_id> --project $TEAM_PROJECT` ONLY when no persistent terminal "
                "for that agent is open (or pass `--spawn-if-missing` to `team assign`), or when you explicitly "
                "need parallel isolated git worktrees."
            ),
            (
                '- Coordinate active terminals with `team send <target> "..."` and escalate critical calls '
                'with `team ask <bead_id> "..."`.'
            ),
            '- Complete verified beads with `team complete <bead_id> --outcome done --note "..."`.',
            (
                f"- Record work progress on the bead via `team beads comment` and rewrite cross-project "
                f"role knowledge via `team state memory {orchestrator_slug} --set <file|->`."
            ),
        ]
        g_goal = str(g_entry.get("goal") or "").strip()
        if g_goal:
            g_body_lines.append(f"Default Goal: {g_goal}")

        orch_profile = AgentProfile(
            name=orchestrator_slug,
            slug=orchestrator_slug,
            display_name=g_display_name,
            harness=g_harness,
            model=g_model,
            role="Orchestrator",
            description=g_short_desc,
            role_definition=g_role_def,
            when_to_use=(
                "Primary floor orchestrator across projects: decomposes requests into beads, "
                "delegates to specialists, and coordinates reviews and sign-offs."
            ),
            groups=["read", "command"],
            custom_instructions=(
                "Monitor live floor status with hc ls --all --json, track work on the Board with "
                "team beads, FIRST reuse live persistent teammates via team assign (queuing FIFO if busy) "
                "and use team spawn only when no persistent terminal is open or parallel isolated worktrees "
                "are needed, coordinate via team send, ask the human only about critical calls via team ask, "
                "complete verified beads via team complete, and maintain continuity with team state."
            ),
            default_machine=eff_machine,
            body="\n".join(g_body_lines),
        )
        imported_agents.insert(0, orch_profile)

        g_memory_md = (
            _scrub_legacy_hive_ipc(g_memory_path.read_text(encoding="utf-8")) if g_memory_path.is_file() else ""
        )
        agent_states.append(
            {
                "scope": "global",
                "agent": orchestrator_slug,
                "source_id": g_raw_id,
                "memory_md": g_memory_md,
            }
        )

    used_team_slugs: set[str] = set()
    imported_teams: list[TeamPreset] = []
    for project in sorted(agents_by_project):
        project_profiles = agents_by_project[project]
        team_slug = _derive_team_slug(project, used_team_slugs)

        shared_repo = _select_project_repo(cwds_by_project.get(project, []))
        if orchestrator_slug is not None:
            lead_slug = orchestrator_slug
            members = [
                TeamMember(
                    agent=p.slug,
                    role=p.role,
                    count=1,
                    auto_spawn=True,
                )
                for p in project_profiles
            ]
            if not any(m.agent == orchestrator_slug for m in members):
                members.insert(
                    0,
                    TeamMember(
                        agent=orchestrator_slug,
                        role="Orchestrator",
                        count=1,
                        auto_spawn=True,
                    ),
                )
        else:
            lead_slug = _pick_project_lead(project_profiles)
            members = [
                TeamMember(
                    agent=p.slug,
                    role=p.role,
                    count=1,
                    auto_spawn=True,
                )
                for p in project_profiles
            ]
        preset = TeamPreset(
            slug=team_slug,
            name=project.replace("-", " ").title(),
            description=f"Imported team for project {project}.",
            project=project,
            repo=shared_repo,
            default_machine=eff_machine,
            launch_mode="team",
            lead=lead_slug,
            members=members,
            tags=["imported", project],
        )
        imported_teams.append(preset)

    return {
        "agents": imported_agents,
        "teams": imported_teams,
        "agent_states": agent_states,
        "skipped": skipped,
    }
