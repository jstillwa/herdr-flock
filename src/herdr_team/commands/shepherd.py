"""Shepherd singleton architect commands (`shepherd status/ensure/prompt/stop`)."""

from __future__ import annotations

import argparse
from typing import Any

from herdr_team.commands._common import CliContext, _print_output, open_hub_client
from herdr_team.shepherd import (
    SHEPHERD_WORKFLOWS,
    build_shepherd_starter_prompt,
    ensure_shepherd,
    shepherd_status,
    stop_shepherd,
)
from herdr_team.teams import validate_project_slug


def _cmd_shepherd_status(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    res = shepherd_status(ctx.cfg, hc_runner=ctx.hc_runner)
    _print_output(
        res,
        as_json,
        lambda r: (
            f"Shepherd: {'running' if r['running'] else 'stopped'} "
            f"({r.get('terminal_addr') or '-'}, {r.get('machine')}, "
            f"{r.get('harness')}/{r.get('model')})"
        ),
    )
    return 0


def _cmd_shepherd_ensure(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    res = ensure_shepherd(
        ctx.cfg,
        task=args.task,
        restart=args.restart,
        mode=args.mode,
        hub_client=ctx.hub_client,
        hc_runner=ctx.hc_runner,
        cmd_runner=ctx.cmd_runner,
    )
    _print_output(
        res,
        as_json,
        lambda r: f"Shepherd {r['action']}: {r['terminal_addr']} ({r['machine']})",
    )
    return 0


def _cmd_shepherd_prompt(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    clean_proj = validate_project_slug(args.project, allow_empty=True) if args.project else ""
    prompt_ctx: dict[str, Any] = {}
    if clean_proj:
        prompt_ctx["project"] = clean_proj
    if args.repo:
        prompt_ctx["repo"] = args.repo
    if args.machine:
        prompt_ctx["machine"] = args.machine
    if args.lead:
        prompt_ctx["lead_addr"] = args.lead
    if args.lead_name:
        prompt_ctx["lead_name"] = args.lead_name
    if args.note:
        prompt_ctx["note"] = args.note
    starter = build_shepherd_starter_prompt(args.workflow, context=prompt_ctx)
    res = ensure_shepherd(
        ctx.cfg,
        task=starter,
        restart=args.restart,
        mode=args.mode,
        hub_client=ctx.hub_client,
        hc_runner=ctx.hc_runner,
        cmd_runner=ctx.cmd_runner,
    )
    payload = {**res, "workflow": args.workflow, "prompt": starter}
    _print_output(
        payload,
        as_json,
        lambda r: f"Shepherd {r['action']} ({r['workflow']}): {r['terminal_addr']}",
    )
    return 0


def _cmd_shepherd_stop(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    res = stop_shepherd(ctx.cfg, hc_runner=ctx.hc_runner)
    if not res.get("ok") and "error" not in res:
        failed_parts = [f"{f['terminal_addr']}: {f['error']}" for f in res.get("failed") or ()]
        res = {
            **res,
            "error": f"Failed to stop {len(failed_parts)} Shepherd terminal(s): {'; '.join(failed_parts)}",
        }
    _print_output(
        res,
        as_json,
        lambda r: (
            f"Stopped {r['count']} Shepherd terminal(s)"
            if r.get("ok")
            else f"Stopped {r['count']} Shepherd terminal(s); {r['error']}"
        ),
    )
    return 0 if res.get("ok") else 1


def _cmd_shepherd_triage(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        res = eff_hub.run_shepherd_triage(
            run_id=args.run or "",
            bead_id=args.bead or "",
            no_llm=bool(args.no_llm),
        )
        _print_output(
            res,
            as_json,
            lambda p: (
                f"Triage skipped for {p.get('run_id') or p.get('bead_id') or '-'}"
                if p.get("skipped")
                else f"Triage {p.get('id', '')}: {p.get('recommended_action', '')} - {p.get('summary', '')}"
            ),
        )
        return 0


def _cmd_shepherd_digest(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    clean_proj = validate_project_slug(args.project, allow_empty=True) if args.project else ""
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        res = eff_hub.generate_shepherd_digest(
            project=clean_proj,
            since_hours=args.hours,
            prompt=args.prompt or "",
            no_llm=bool(args.no_llm),
        )
        _print_output(
            res,
            as_json,
            lambda n: f"{n.get('title', 'Digest')}\n\n{n.get('body', '')}",
        )
        return 0


def _cmd_shepherd_retro(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        res = eff_hub.run_shepherd_retro(
            args.bead_id,
            note=args.note or "",
            no_llm=bool(args.no_llm),
        )
        _print_output(
            res,
            as_json,
            lambda r: (
                f"Retro for {r.get('bead_id', '')}: "
                f"{len(r.get('decisions') or [])} decision(s), "
                f"{len(r.get('proposed_rules') or [])} proposed rule(s)"
            ),
        )
        return 0


def _cmd_shepherd_memory_upkeep(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    clean_proj = validate_project_slug(args.project, allow_empty=True) if args.project else ""
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        res = eff_hub.run_shepherd_memory_upkeep(
            project=clean_proj,
            repo=args.repo or "",
            prompt=args.prompt or "",
            no_llm=bool(args.no_llm),
        )
        _print_output(
            res,
            as_json,
            lambda r: (
                f"Memory upkeep ({r.get('status', '')}): {r.get('summary', '')}"
                + (f" [proposal: {(r.get('proposal') or {}).get('id', '')}]" if r.get("proposal") else "")
            ),
        )
        return 0


def _cmd_shepherd_proposals(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        items = eff_hub.list_copilot_proposals(
            kind=args.kind,
            status=args.status,
            bead_id=args.bead,
            run_id=args.run,
        )
        _print_output(
            items,
            as_json,
            lambda rows: (
                "\n".join(
                    f"{r.get('id', '')}\t{r.get('kind', '')}\t{r.get('status', '')}\t{r.get('recommended_action', '')}\t{r.get('title', '')}"
                    for r in rows
                )
                if rows
                else "(no proposals)"
            ),
        )
        return 0


def _cmd_shepherd_approve(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        res = eff_hub.approve_copilot_proposal(
            args.proposal_id,
            action=args.action,
            target_agent=args.agent,
            note=args.note or "",
        )
        _print_output(
            res,
            as_json,
            lambda r: f"Approved {(r.get('proposal') or {}).get('id', args.proposal_id)}",
        )
        return 0


def _cmd_shepherd_reject(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        res = eff_hub.reject_copilot_proposal(
            args.proposal_id,
            status="dismissed" if args.dismiss else "rejected",
            note=args.note or "",
        )
        _print_output(
            res,
            as_json,
            lambda r: f"Rejected {(r.get('proposal') or {}).get('id', args.proposal_id)}",
        )
        return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_shep = subparsers.add_parser("shepherd", help="Manage the Shepherd Flock architect singleton")
    shep_sub = p_shep.add_subparsers(dest="shepherd_command", required=True)

    p_shep_status = shep_sub.add_parser("status", help="Show Shepherd singleton status")
    p_shep_status.add_argument("--json", action="store_true")
    p_shep_status.set_defaults(func=_cmd_shepherd_status)

    p_shep_ensure = shep_sub.add_parser("ensure", help="Ensure Shepherd is running and optionally send a task")
    p_shep_ensure.add_argument("--task", default="")
    p_shep_ensure.add_argument("--restart", action="store_true")
    p_shep_ensure.add_argument("--mode", choices=["send", "steer"], default="send")
    p_shep_ensure.add_argument("--json", action="store_true")
    p_shep_ensure.set_defaults(func=_cmd_shepherd_ensure)

    p_shep_prompt = shep_sub.add_parser(
        "prompt", help="Send a structured /grill-me workflow starter prompt to Shepherd"
    )
    p_shep_prompt.add_argument("workflow", choices=sorted(SHEPHERD_WORKFLOWS))
    p_shep_prompt.add_argument("--project", default="")
    p_shep_prompt.add_argument("--repo", default="")
    p_shep_prompt.add_argument("--machine", default="")
    p_shep_prompt.add_argument("--lead", default="")
    p_shep_prompt.add_argument("--lead-name", default="")
    p_shep_prompt.add_argument("--note", default="")
    p_shep_prompt.add_argument("--restart", action="store_true")
    p_shep_prompt.add_argument("--mode", choices=["send", "steer"], default="send")
    p_shep_prompt.add_argument("--json", action="store_true")
    p_shep_prompt.set_defaults(func=_cmd_shepherd_prompt)

    p_shep_stop = shep_sub.add_parser("stop", help="Stop any running Shepherd terminal")
    p_shep_stop.add_argument("--json", action="store_true")
    p_shep_stop.set_defaults(func=_cmd_shepherd_stop)

    p_triage = shep_sub.add_parser("triage", help="Triage a stalled or crashed run/bead with logs")
    p_triage.add_argument("--run", default="")
    p_triage.add_argument("--bead", default="")
    p_triage.add_argument("--no-llm", action="store_true")
    p_triage.add_argument("--json", action="store_true")
    p_triage.set_defaults(func=_cmd_shepherd_triage)

    p_digest = shep_sub.add_parser("digest", help="Generate a Shepherd standup digest note")
    p_digest.add_argument("--project", default="")
    p_digest.add_argument("--hours", type=int, default=24)
    p_digest.add_argument("--prompt", default="")
    p_digest.add_argument("--no-llm", action="store_true")
    p_digest.add_argument("--json", action="store_true")
    p_digest.set_defaults(func=_cmd_shepherd_digest)

    p_retro = shep_sub.add_parser("retro", help="Extract retro decisions and proposed context rules for a bead")
    p_retro.add_argument("bead_id")
    p_retro.add_argument("--note", default="")
    p_retro.add_argument("--no-llm", action="store_true")
    p_retro.add_argument("--json", action="store_true")
    p_retro.set_defaults(func=_cmd_shepherd_retro)

    p_props = shep_sub.add_parser("proposals", help="List Shepherd copilot triage/rule/upkeep/knowledge proposals")
    p_props.add_argument("--kind", choices=["triage", "context_rule", "memory_upkeep", "repo_knowledge"], default=None)
    p_props.add_argument("--status", choices=["pending", "approved", "rejected", "dismissed", "failed"], default=None)
    p_props.add_argument("--bead", default=None)
    p_props.add_argument("--run", default=None)
    p_props.add_argument("--json", action="store_true")
    p_props.set_defaults(func=_cmd_shepherd_proposals)

    p_app = shep_sub.add_parser("approve", help="Approve and execute a pending Shepherd copilot proposal")
    p_app.add_argument("proposal_id")
    p_app.add_argument("--action", choices=["retry", "reassign", "split"], default=None)
    p_app.add_argument("--agent", default=None)
    p_app.add_argument("--note", default="")
    p_app.add_argument("--json", action="store_true")
    p_app.set_defaults(func=_cmd_shepherd_approve)

    p_rej = shep_sub.add_parser("reject", help="Reject or dismiss a pending Shepherd copilot proposal")
    p_rej.add_argument("proposal_id")
    p_rej.add_argument("--dismiss", action="store_true")
    p_rej.add_argument("--note", default="")
    p_rej.add_argument("--json", action="store_true")
    p_rej.set_defaults(func=_cmd_shepherd_reject)

    p_upkeep = shep_sub.add_parser(
        "memory-upkeep",
        help="Run Shepherd weekly memory tightening pass across role memories and .agent/project/ docs",
    )
    p_upkeep.add_argument("--project", default="")
    p_upkeep.add_argument("--repo", default="")
    p_upkeep.add_argument("--prompt", default="")
    p_upkeep.add_argument("--no-llm", action="store_true")
    p_upkeep.add_argument("--json", action="store_true")
    p_upkeep.set_defaults(func=_cmd_shepherd_memory_upkeep)
