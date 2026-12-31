"""Live structured terminal prompt commands (`prompt inspect/answer`)."""

from __future__ import annotations

import argparse
import json

from herdr_team.commands._common import (
    CliContext,
    CliError,
    _make_hub_client,
    _print_output,
    _resolve_message_metadata,
)
from herdr_team.config import resolve_token_path
from herdr_team.prompts import inspect_terminal_prompt, submit_terminal_prompt_answers


def _cmd_prompt_inspect(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    res = inspect_terminal_prompt(
        args.terminal,
        cwd=args.cwd,
        machine=args.machine,
        hc_runner=ctx.hc_runner,
        cmd_runner=ctx.cmd_runner,
    )
    _print_output(res, as_json)
    return 0


def _cmd_prompt_answer(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    try:
        parsed_answers = json.loads(args.answers_json)
    except ValueError as exc:
        raise CliError(
            f"Invalid --answers-json: {exc}",
            payload={"error": "invalid_answers_json", "detail": str(exc)},
        ) from exc
    if not isinstance(parsed_answers, list) or not all(isinstance(item, dict) for item in parsed_answers):
        raise CliError(
            "--answers-json must be a JSON array of answer objects",
            payload={"error": "invalid_answers_json"},
        )

    prompt_id = str(getattr(args, "prompt_id", "") or "").strip()
    if not prompt_id:
        raise CliError(
            "Missing --prompt-id from `team prompt inspect`",
            payload={"error": "missing_prompt_id"},
        )

    res = submit_terminal_prompt_answers(
        args.terminal,
        parsed_answers,
        prompt_id=prompt_id,
        hc_runner=ctx.hc_runner,
        cmd_runner=ctx.cmd_runner,
    )

    try:
        log_hub = ctx.hub_client
        own_log_hub = False
        if log_hub is None:
            token_path = resolve_token_path(ctx.cfg.hub_token_file)
            if token_path.is_file():
                log_hub = _make_hub_client(ctx.cfg, timeout=3.0)
                own_log_hub = True
        if log_hub is not None:
            try:
                canon_term = str(res.get("terminal") or args.terminal)
                meta = _resolve_message_metadata(
                    log_hub,
                    from_addr="human",
                    to_addr=canon_term,
                    bead_id=args.bead or "",
                    project=args.project or "",
                )
                log_hub.post_message(
                    from_addr="human",
                    to_addr=meta["to_addr"] or canon_term,
                    body=str(res.get("summary") or ""),
                    bead_id=args.bead or "",
                    run_id="",
                    kind="note",
                    mode="steer",
                    status="delivered",
                    from_agent="human",
                    to_agent=meta["to_agent"],
                    project=args.project or meta["project"],
                )
            finally:
                if own_log_hub:
                    log_hub.close()
    except Exception:
        pass

    _print_output(res, as_json)
    return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_prompt = subparsers.add_parser("prompt", help="Inspect or answer live structured terminal prompts")
    prompt_sub = p_prompt.add_subparsers(dest="prompt_command", required=True)

    p_pinspect = prompt_sub.add_parser("inspect", help="Inspect a live terminal's structured prompt")
    p_pinspect.add_argument("terminal")
    p_pinspect.add_argument("--cwd", default="")
    p_pinspect.add_argument("--on", dest="machine", default=None)
    p_pinspect.add_argument("--json", action="store_true")
    p_pinspect.set_defaults(func=_cmd_prompt_inspect)

    p_panswer = prompt_sub.add_parser("answer", help="Submit structured answers to a live terminal prompt")
    p_panswer.add_argument("terminal")
    p_panswer.add_argument("--answers-json", required=True)
    p_panswer.add_argument("--prompt-id", default="")
    p_panswer.add_argument("--bead", default="")
    p_panswer.add_argument("--project", default="")
    p_panswer.add_argument("--json", action="store_true")
    p_panswer.set_defaults(func=_cmd_prompt_answer)
