"""Spawn runtime prompt, environment header, and state section helpers."""

from __future__ import annotations

import os
import posixpath
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

from herdr_team._runtime_fingerprint import effective_runtime_settings
from herdr_team.agents import VALID_HARNESSES, VALID_THINKING_LEVELS, AgentProfile, resolve_capability_policy
from herdr_team.commands._common import CliError
from herdr_team.handoffs import format_bead_current_state
from herdr_team.herdr import HcRunner, HerdrError, hc_exec, hc_get
from herdr_team.hub_client import HubClient
from herdr_team.identity import IdentityContext, discover_identity_context
from herdr_team.protocol import load_protocol


def _check_not_recursive_temp(
    hc_runner: HcRunner | None = None,
    *,
    identity_ctx: IdentityContext | None = None,
) -> None:
    if os.environ.get("TEAM_IS_TEMP") == "1":
        raise CliError(
            "Recursive spawn blocked: TEAM_IS_TEMP=1",
            payload={"error": "recursive_spawn_blocked", "reason": "TEAM_IS_TEMP=1"},
        )
    term_id = os.environ.get("HC_TERMINAL_ID", "").strip()
    if not term_id:
        return
    id_ctx = identity_ctx
    if id_ctx is None:
        try:
            id_ctx = discover_identity_context(hc_runner=hc_runner)
        except Exception:
            return
    try:
        caller_canon = id_ctx.normalize_terminal(term_id)
        routed_target = id_ctx.route_for_terminal(caller_canon)
    except Exception:
        return
    try:
        detail = hc_get(routed_target, runner=hc_runner)
    except Exception:
        return
    labels = detail.get("labels") if isinstance(detail, dict) else None
    if isinstance(labels, dict) and labels.get("team.temp") == "1":
        raise CliError(
            f"Recursive spawn blocked: terminal {caller_canon} has team.temp=1",
            payload={"error": "recursive_spawn_blocked", "terminal": caller_canon},
        )


def _format_env_header(
    *,
    run_id: str,
    bead_id: str,
    agent_name: str,
    lead_addr: str,
    machine: str,
    worktree: str,
    repo: str = "",
    project: str = "",
    is_lead: bool = False,
    is_persistent: bool = False,
    read_only: bool = False,
) -> str:
    lines = [
        "Runtime Context:",
        f"TEAM_RUN_ID={run_id}",
    ]
    if bead_id:
        lines.append(f"TEAM_BEAD_ID={bead_id}")
    lines.append(f"TEAM_AGENT_NAME={agent_name}")
    if lead_addr:
        lines.append(f"TEAM_LEAD_ADDR={lead_addr}")
    lines.append(f"TEAM_MACHINE={machine}")
    if project:
        lines.append(f"TEAM_PROJECT={project}")
    if repo:
        lines.append(f"TEAM_REPO={repo}")
    if worktree:
        lines.append(f"TEAM_WORKTREE={worktree}")
    if is_lead:
        lines.append("TEAM_IS_LEAD=1")
    elif is_persistent:
        lines.append("TEAM_IS_PERSISTENT=1")
    else:
        lines.append("TEAM_IS_TEMP=1")
    if read_only:
        lines.append("TEAM_READ_ONLY=1")
    return "\n".join(lines)


def _format_lead_instructions(*, machine: str, repo_path: str, project: str = "") -> str:
    proj_flag = f" --project {project}" if project else ""
    return (
        "Lead Runtime Context:\n"
        f"- Target machine: `{machine}`; repository: `{repo_path}`{f'; project: `{project}`' if project else ''}.\n"
        f'- Create and track work items via `team beads create "<title>"{proj_flag}`.\n'
        f"- Reuse live persistent teammates first via `team assign <agent> <bead_id>{proj_flag}` "
        "(inspect active terminals with `hc ls --all --json`). When a teammate is busy, `team assign` "
        "queues the bead FIFO to their existing terminal so specialist terminals stay consolidated.\n"
        f"- Call `team spawn <agent> <bead_id> --on {machine} --repo {repo_path}{proj_flag}` when no "
        "persistent terminal for that specialist is open (or pass `--spawn-if-missing` to `team assign`), "
        "or when you need parallel isolated git worktrees.\n"
        "- Review completed worktrees, integrate verified branches via `team merge <bead_id>` / "
        "`team merge <bead_id> --queue` (or direct git integration when resolving conflicts or cutting releases), "
        "close verified beads with `team beads close`, clean up retired worktrees with `team clean`, and stop "
        'finished child runs deliberately with `team stop <run|terminal> --reason "..."`.'
    )


def _format_project_beads_protocol(project: str) -> str:
    return f"Project Scope:\n- TEAM_PROJECT={project}\n- Project flag: `--project {project}`"


def _format_herdr_runtime_override(*, is_lead: bool = False) -> str:
    return load_protocol(is_lead=is_lead)


_REPO_PROC_REL_PATH = (".agent", "project", "PROC-Bead-Workflow.md")


def _read_repo_proc_markdown(
    *,
    target_cwd: str,
    repo_path: str,
    machine: str | None = None,
    cmd_runner: HcRunner | None = None,
) -> str:
    """Read `.agent/project/PROC-Bead-Workflow.md` from the target worktree or repo (best-effort)."""
    candidates: list[str] = []
    for raw in (target_cwd, repo_path):
        clean = (raw or "").strip()
        if clean and clean not in candidates:
            candidates.append(clean)
    if not candidates:
        return ""
    if machine is None or machine == "" or machine == "local":
        for root in candidates:
            cand_path = Path(root).joinpath(*_REPO_PROC_REL_PATH)
            try:
                if cand_path.is_file():
                    text = cand_path.read_text(encoding="utf-8").strip()
                    if text:
                        return text
            except OSError:
                continue
        return ""
    remote_paths = [posixpath.join(root.rstrip("/") or "/", *_REPO_PROC_REL_PATH) for root in candidates]
    try:
        proc = hc_exec(
            [
                "sh",
                "-c",
                'for p in "$@"; do if [ -f "$p" ]; then cat "$p"; exit 0; fi; done; exit 0',
                "_",
                *remote_paths,
            ],
            on=machine,
            runner=cmd_runner,
        )
    except (HerdrError, OSError, subprocess.SubprocessError):
        return ""
    if int(getattr(proc, "returncode", 1)) == 0:
        return (getattr(proc, "stdout", "") or "").strip()
    return ""


def _format_repo_proc_section(
    *,
    target_cwd: str,
    repo_path: str,
    machine: str | None = None,
    cmd_runner: HcRunner | None = None,
) -> str:
    text = _read_repo_proc_markdown(
        target_cwd=target_cwd,
        repo_path=repo_path,
        machine=machine,
        cmd_runner=cmd_runner,
    )
    if not text:
        return ""
    return f"=== REPO BEAD WORKFLOW (.agent/project/PROC-Bead-Workflow.md) ===\n{text}"


def _format_state_instructions(agent_slug: str, project: str = "") -> str:
    return (
        "Memory & Progress Protocol:\n"
        '- Record work progress, findings, and blockers on the bead via `team beads comment <bead_id> "..."` '
        "and finish via `team complete <bead_id>`.\n"
        f"- Role memory (`team complete <bead_id> --role-memory <file|->` or "
        f"`team state memory {agent_slug} --set <file|->`) holds only current operating knowledge "
        "that applies across all projects (no bead state, dates, or history). "
        "Update it only with knowledge that applies beyond this project and correct or remove anything you found wrong; "
        "rewrite the full document to current truth and never append superseded entries."
    )


def _build_agent_state_prompt_sections(
    hub_client: HubClient,
    agent_slug: str,
    project: str = "",
) -> list[str]:
    del project  # Role memory is strictly global across projects.
    try:
        global_state = hub_client.get_agent_state(agent_slug, project="global")
    except Exception:
        return []
    memory_md = str(global_state.get("memory_md") or "")
    if not memory_md.strip():
        return []
    return ["=== ROLE MEMORY ===\n" + memory_md.strip()]


def _build_bead_state_prompt_section(
    bead_id: str,
    bead: dict[str, Any] | None = None,
    *,
    latest_handoff: dict[str, Any] | None = None,
) -> str:
    return format_bead_current_state(bead_id, bead, latest_handoff=latest_handoff)


def apply_spawn_runtime_overrides(
    profile: AgentProfile,
    *,
    harness_override: str | None = None,
    model_override: str | None = None,
    thinking_override: str | None = None,
) -> AgentProfile:
    """Apply optional harness/model/thinking overrides on top of a resolved AgentProfile."""
    raw_h = harness_override.strip().lower() if harness_override is not None else ""
    raw_m = model_override.strip() if model_override is not None else ""
    has_t = thinking_override is not None
    raw_t = thinking_override.strip().lower() if thinking_override is not None else ""
    if not raw_h and not raw_m and not has_t:
        return profile
    if raw_h and raw_h not in VALID_HARNESSES:
        raise CliError(
            f"Invalid harness '{raw_h}' (expected one of {sorted(VALID_HARNESSES)})",
            payload={"error": "invalid_harness", "harness": raw_h},
            exit_code=2,
        )
    if has_t and raw_t not in VALID_THINKING_LEVELS:
        raise CliError(
            f"Invalid thinking '{raw_t}' (expected one of {sorted(x for x in VALID_THINKING_LEVELS if x)})",
            payload={"error": "invalid_thinking", "thinking": raw_t},
            exit_code=2,
        )
    harness_switched = bool(raw_h and raw_h != profile.harness)
    eff_harness = raw_h or profile.harness
    eff_model = raw_m or profile.model
    if not eff_model:
        raise CliError(
            "--override-model is required when overriding harness without a model",
            payload={"error": "missing_model"},
            exit_code=2,
        )
    eff_thinking = raw_t if has_t else ("" if harness_switched else profile.thinking)
    eff_extra = [] if harness_switched else list(profile.extra_args)
    return replace(
        profile,
        harness=eff_harness,
        model=eff_model,
        thinking=eff_thinking,
        extra_args=eff_extra,
    )


def _build_role_labels(
    ctx: Any,
    run_id: str,
    *,
    enforce_groups: bool = False,
) -> dict[str, str]:
    runtime = effective_runtime_settings(ctx.profile)
    labels: dict[str, str] = {
        "team.run": run_id,
        "team.agent": ctx.profile.slug,
        "team.harness": runtime["harness"],
        "team.model": runtime["model"],
        "team.bypass": "1" if runtime["bypass_permissions"] else "0",
    }
    if runtime["thinking"]:
        labels["team.thinking"] = runtime["thinking"]
    if ctx.profile.role:
        labels["team.role"] = ctx.profile.role
    if ctx.bead_id:
        labels["team.bead"] = ctx.bead_id
    if ctx.is_lead:
        labels["team.lead"] = "1"
        labels["team.persistent"] = "1"
    elif ctx.is_persistent:
        labels["team.persistent"] = "1"
    else:
        labels["team.temp"] = "1"
    if ctx.effective_parent:
        labels["team.parent"] = ctx.effective_parent
    if ctx.project:
        labels["team.project"] = ctx.project
    if ctx.title:
        labels["team.title"] = ctx.title
    elif not ctx.bead_id and ctx.profile.display_name and ctx.profile.display_name != ctx.profile.slug:
        labels["team.title"] = ctx.profile.display_name
    policy = resolve_capability_policy(ctx.profile.groups)
    if policy["restricted"]:
        labels["team.groups"] = ",".join(policy["group_names"]) or "none"
        labels["team.enforce_groups"] = "1" if enforce_groups else "0"
        if enforce_groups and not policy["edit"]:
            labels["team.readonly"] = "1"
        if policy["edit_file_regex"]:
            labels["team.edit_regex"] = policy["edit_file_regex"]
    elif enforce_groups:
        labels["team.enforce_groups"] = "1"
    return labels
