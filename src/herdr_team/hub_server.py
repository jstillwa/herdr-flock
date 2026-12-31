"""team-hub facade and CLI entrypoint."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import uvicorn

from herdr_team.beads import BeadsHttpClient
from herdr_team.config import load_config, read_token, resolve_token_path
from herdr_team.herdr import HcRunner
from herdr_team.hub import (
    HubDeps,
    HubOptions,
    HubStore,
    create_app,
    deliver_queued_messages_once,
    dispatch_webhook_event,
    reconcile_once,
    run_automation_now,
    run_due_automations,
)
from herdr_team.hub.logging_setup import configure_hub_logging, detach_hub_logging
from herdr_team.identity import IdentityUnavailableError, discover_identity_context

__all__ = [
    "HubStore",
    "create_app",
    "deliver_queued_messages_once",
    "dispatch_webhook_event",
    "main",
    "reconcile_once",
    "run_automation_now",
    "run_due_automations",
]


def main(
    argv: list[str] | None = None,
    *,
    hc_runner: HcRunner | None = None,
    run_server: bool = True,
) -> None:
    cfg = load_config()
    parser = argparse.ArgumentParser(description="Run the herdr team-hub HTTP server.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8421)
    parser.add_argument("--db", default=cfg.db_path)
    parser.add_argument("--token-file", default=cfg.hub_token_file)
    parser.add_argument("--bd-url", default=cfg.bd_url)
    parser.add_argument("--bd-token-file", default=None)
    parser.add_argument(
        "--hub-machine",
        default=cfg.hub_machine,
        help="DEPRECATED display metadata only; execution identity is discovered locally via hc server status",
    )
    parser.add_argument("--agents-dir", default=cfg.agents_dir)
    parser.add_argument("--teams-dir", default=cfg.teams_dir)
    parser.add_argument("--runbooks-dir", default=cfg.runbooks_dir)
    parser.add_argument("--max-concurrent-runs", type=int, default=cfg.max_concurrent_runs)
    parser.add_argument(
        "--log-file",
        default=os.environ.get("HERDR_HUB_LOG_FILE"),
        help="Rotating JSONL diagnostic log path (default: <db-dir>/hub.log.jsonl; 'none' disables)",
    )
    parser.add_argument(
        "--log-level",
        default=os.environ.get("HERDR_HUB_LOG_LEVEL", "INFO"),
        help="Python log level for team-hub (DEBUG, INFO, WARNING, ERROR; default: INFO)",
    )
    parser.add_argument(
        "--slow-request-ms",
        type=float,
        default=2000.0,
        help="Log HTTP requests slower than this threshold in ms (default: 2000; 0 disables)",
    )
    args = parser.parse_args(argv)

    eff_log_file = args.log_file if args.log_file is not None else (Path(args.db).expanduser().parent / "hub.log.jsonl")
    diag_handlers = (
        configure_hub_logging(log_file=eff_log_file, log_level=args.log_level, stderr=run_server)
        if (run_server or args.log_file is not None)
        else []
    )

    try:
        try:
            identity_ctx = discover_identity_context(hc_runner=hc_runner)
        except IdentityUnavailableError as exc:
            print(json.dumps(exc.payload), file=sys.stderr)
            raise SystemExit(1) from exc

        hub_token = read_token(args.token_file)

        bd_client: BeadsHttpClient | None = None
        bd_token_path = args.bd_token_file if args.bd_token_file is not None else cfg.bd_token_file
        expanded_bd_token = resolve_token_path(bd_token_path)
        if args.bd_token_file is not None or expanded_bd_token.is_file():
            bd_token = read_token(expanded_bd_token)
            bd_client = BeadsHttpClient(args.bd_url, token=bd_token, actor="team-hub")

        app = create_app(
            db_path=args.db,
            hub_token=hub_token,
            options=HubOptions(
                max_concurrent_runs=args.max_concurrent_runs,
                hub_machine=identity_ctx.own_machine,
                hub_display_name=args.hub_machine,
                identity_context=identity_ctx,
                discover_identity=True,
                agents_dir=args.agents_dir,
                teams_dir=args.teams_dir,
                runbooks_dir=args.runbooks_dir,
                updates_repo=cfg.upgrade.repo,
                updates_interval_hours=cfg.upgrade.check_interval_hours,
                updates_auto_check=cfg.upgrade.auto_check,
                log_level=args.log_level,
                slow_request_ms=args.slow_request_ms,
            ),
            deps=HubDeps(bd_client=bd_client),
        )
        if run_server:
            uvicorn.run(
                app,
                host=args.host,
                port=args.port,
                timeout_graceful_shutdown=2,
                timeout_keep_alive=65,
            )
    finally:
        if diag_handlers and run_server:
            detach_hub_logging(diag_handlers)


if __name__ == "__main__":
    main()
