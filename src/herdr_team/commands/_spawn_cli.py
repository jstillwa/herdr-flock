"""CLI argument parsing and inline-profile construction for `team spawn`."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from herdr_team.agents import (
    VALID_HARNESSES,
    VALID_KEEP_WORKTREE,
    AgentProfile,
    agent_from_dict,
    parse_agent_markdown,
    validate_agent_slug,
)
from herdr_team.commands._common import (
    CliContext,
    CliError,
    _print_output,
    open_bd_client,
    open_hub_client,
)
from herdr_team.core.identifiers import validate_bead_id


def _build_inline_profile(args: argparse.Namespace) -> AgentProfile | None:
    if args.profile_markdown is not None:
        try:
            clean_agent = validate_agent_slug(args.agent)
            inline_profile = parse_agent_markdown(
                args.profile_markdown,
                source_path=f"inline:{clean_agent}",
            )
        except ValueError as exc:
            raise CliError(
                str(exc),
                payload={"error": "invalid_inline_profile", "detail": str(exc)},
                exit_code=2,
            ) from exc
        if inline_profile.slug != clean_agent:
            raise CliError(
                f"Inline profile slug '{inline_profile.slug}' does not match requested agent '{clean_agent}'",
                payload={
                    "error": "inline_slug_mismatch",
                    "expected": clean_agent,
                    "actual": inline_profile.slug,
                },
                exit_code=2,
            )
        if args.keep_worktree is not None and inline_profile.keep_worktree != args.keep_worktree:
            inline_profile = replace(inline_profile, keep_worktree=args.keep_worktree)
        return inline_profile

    if args.harness is not None:
        try:
            clean_agent = validate_agent_slug(args.agent)
        except ValueError as exc:
            raise CliError(
                str(exc),
                payload={"error": "invalid_agent_slug", "detail": str(exc)},
                exit_code=2,
            ) from exc
        if not args.model or not str(args.model).strip():
            raise CliError(
                "--model is required when spawning with --harness",
                payload={"error": "missing_model"},
                exit_code=2,
            )
        profile_data: dict[str, Any] = {
            "slug": clean_agent,
            "name": (args.display_name or "").strip() or clean_agent,
            "harness": args.harness,
            "model": str(args.model).strip(),
            "role": args.role,
            "thinking": args.thinking,
            "keep_worktree": args.keep_worktree or "on_dirty",
            "max_hops": args.max_hops,
            "body": args.system_prompt,
        }
        if (args.display_name or "").strip():
            profile_data["display_name"] = args.display_name.strip()
        try:
            return agent_from_dict(
                profile_data,
                source_path=f"inline:{clean_agent}",
            )
        except ValueError as exc:
            raise CliError(
                str(exc),
                payload={"error": "invalid_inline_profile", "detail": str(exc)},
                exit_code=2,
            ) from exc
    return None


def _cmd_spawn(args: argparse.Namespace, ctx: CliContext, *, spawn_fn: Callable[..., dict[str, Any]]) -> int:
    as_json = bool(getattr(args, "json", False))
    bead_id = args.bead_id
    if bead_id is not None and bead_id != "":
        try:
            bead_id = validate_bead_id(bead_id)
        except ValueError as exc:
            raise CliError(
                str(exc),
                payload={"error": "invalid_bead_id", "detail": str(exc)},
                exit_code=2,
            ) from exc
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub, open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
        inline_profile = _build_inline_profile(args)
        res = spawn_fn(
            agent=args.agent,
            bead_id=bead_id,
            cfg=ctx.cfg,
            hub_client=eff_hub,
            bd_client=eff_bd,
            on=args.machine,
            repo=args.repo,
            project=args.project,
            lead=args.lead,
            parent_addr=args.parent,
            task_extra=args.task,
            is_lead=args.as_lead,
            is_persistent=args.persistent,
            no_worktree=args.no_worktree,
            bypass_permissions=args.bypass_permissions,
            keep_worktree=args.keep_worktree,
            title=args.title,
            harness_override=args.override_harness,
            model_override=args.override_model,
            thinking_override=args.override_thinking,
            inline_profile=inline_profile,
            hc_runner=ctx.hc_runner,
            cmd_runner=ctx.cmd_runner,
            agent_dirs=ctx.agent_dirs,
            space=args.space,
        )
        _print_output(res, as_json)
        return 0


def register_spawn_command(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    *,
    spawn_fn: Callable[..., dict[str, Any]],
) -> None:
    """Register `team spawn`, dispatching parsed arguments to `spawn_fn`."""
    p_spawn = subparsers.add_parser("spawn", help="Spawn an agent on a bead (worktree) or ad-hoc in a repo")
    p_spawn.add_argument("agent")
    p_spawn.add_argument("bead_id", nargs="?", default=None)
    p_spawn.add_argument("--on", dest="machine", default=None)
    p_spawn.add_argument("--repo", default=None)
    p_spawn.add_argument("--project", default=None)
    p_spawn.add_argument("--lead", default=None)
    p_spawn.add_argument("--parent", default="")
    p_spawn.add_argument("--task", default=None)
    p_spawn.add_argument("--as-lead", action="store_true")
    p_spawn.add_argument("--persistent", action="store_true")
    p_spawn.add_argument("--no-worktree", action="store_true")
    p_spawn.add_argument("--bypass-permissions", action="store_true")
    p_spawn.add_argument("--profile-markdown", default=None)
    p_spawn.add_argument("--harness", choices=sorted(VALID_HARNESSES), default=None)
    p_spawn.add_argument("--model", default=None)
    p_spawn.add_argument("--override-harness", choices=sorted(VALID_HARNESSES), default=None)
    p_spawn.add_argument("--override-model", default=None)
    p_spawn.add_argument("--override-thinking", default=None)
    p_spawn.add_argument("--role", default="Temp")
    p_spawn.add_argument("--display-name", default="")
    p_spawn.add_argument("--title", "--name", dest="title", default=None)
    p_spawn.add_argument("--thinking", default="")
    p_spawn.add_argument("--keep-worktree", choices=sorted(VALID_KEEP_WORKTREE), default=None)
    p_spawn.add_argument("--max-hops", type=int, default=20)
    p_spawn.add_argument("--system-prompt", default="")
    p_spawn.add_argument(
        "--space",
        default=None,
        help="Attach a Lead or standalone agent to an open Herdr Space ([MACHINE/]SPACE_ID)",
    )
    p_spawn.add_argument("--json", action="store_true")
    p_spawn.set_defaults(func=lambda args, ctx: _cmd_spawn(args, ctx, spawn_fn=spawn_fn))
