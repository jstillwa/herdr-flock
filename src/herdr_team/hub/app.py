"""FastAPI application factory and HTTP middleware setup for team-hub."""

from __future__ import annotations

import functools
import hmac
import re
import subprocess
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _package_version
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from herdr_team import __version__ as _FALLBACK_VERSION
from herdr_team._install_meta import detect_local_cli_install
from herdr_team.core.errors import _BadRequest, _Conflict
from herdr_team.core.time import _utc_iso
from herdr_team.herdr import (
    default_json_hc_runner as _default_hc_runner,
)
from herdr_team.herdr import (
    default_json_team_cli_runner as _default_team_cli_runner,
)
from herdr_team.herdr import describe_command, format_timeout_error, hc_send
from herdr_team.hub.context import HubContext, adapt_hc_runner
from herdr_team.hub.delivery import (
    deliver_queued_messages_once,
    flush_pending_message_acks,
)
from herdr_team.hub.reconciler import reconcile_once
from herdr_team.hub.routes import ROUTE_BUILDERS
from herdr_team.hub.runtime import (
    HubDeps,
    HubOptions,
    HubSupervisor,
    resolve_hub_options_and_deps,
)
from herdr_team.hub.store_core import HubStore
from herdr_team.hub_client import HubError
from herdr_team.identity import (
    IdentityError,
    discover_identity_context,
    is_canonical_machine,
)


def _hub_version() -> str:
    if _FALLBACK_VERSION:
        return _FALLBACK_VERSION
    try:
        return _package_version("herdr-team")
    except PackageNotFoundError:
        return ""


@functools.cache
def _default_hub_git_sha() -> str:
    try:
        return str(detect_local_cli_install().get("git_sha") or "").strip()
    except Exception:
        return ""


def _register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(_BadRequest)
    async def _handle_bad_request(_: Request, exc: _BadRequest) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": exc.detail})

    @app.exception_handler(_Conflict)
    async def _handle_conflict(_: Request, exc: _Conflict) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": exc.detail})

    @app.exception_handler(HubError)
    async def _handle_hub_error(_: Request, exc: HubError) -> JSONResponse:
        content = dict(exc.payload) if isinstance(exc.payload, dict) else {"detail": exc.detail}
        content.setdefault("detail", exc.detail)
        return JSONResponse(status_code=exc.status_code, content=content)

    @app.exception_handler(subprocess.TimeoutExpired)
    async def _handle_timeout_expired(_: Request, exc: subprocess.TimeoutExpired) -> JSONResponse:
        raw_cmd = exc.cmd if isinstance(exc.cmd, (list, tuple)) else [str(exc.cmd)]
        cmd_name = describe_command([str(x) for x in raw_cmd])
        detail = format_timeout_error(exc, cmd=[str(x) for x in raw_cmd])
        return JSONResponse(
            status_code=504,
            content={"detail": detail, "error": "timeout", "command": cmd_name},
        )

    @app.exception_handler(IdentityError)
    async def _handle_identity_error(_: Request, exc: IdentityError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.payload)


def _install_middlewares(app: FastAPI, hub_token: str) -> None:
    @app.middleware("http")
    async def bearer_auth_middleware(request: Request, call_next: Callable[..., Any]) -> Any:
        if request.method == "OPTIONS":
            return await call_next(request)
        if request.method == "POST" and re.fullmatch(r"/hooks/[^/]+", request.url.path):
            return await call_next(request)
        auth = request.headers.get("authorization") or ""
        prefix = "Bearer "
        if not auth.startswith(prefix):
            return JSONResponse(
                status_code=401,
                content={"detail": "unauthorized"},
                headers={"WWW-Authenticate": "Bearer"},
            )
        presented = auth[len(prefix) :].strip()
        if not hmac.compare_digest(presented.encode("utf-8"), hub_token.encode("utf-8")):
            return JSONResponse(
                status_code=401,
                content={"detail": "unauthorized"},
                headers={"WWW-Authenticate": "Bearer"},
            )
        return await call_next(request)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["ETag"],
    )


def create_app(
    db_path: str | Path,
    hub_token: str,
    *,
    options: HubOptions | None = None,
    deps: HubDeps | None = None,
    **kwargs: Any,
) -> FastAPI:
    """Create the FastAPI team-hub application."""
    if not hub_token:
        raise ValueError("hub_token must be non-empty")

    eff_options, eff_deps = resolve_hub_options_and_deps(options, deps, kwargs)
    eff_deps = replace(
        eff_deps,
        reconcile_fn=eff_deps.reconcile_fn or reconcile_once,
        deliver_fn=eff_deps.deliver_fn or deliver_queued_messages_once,
        flush_acks_fn=eff_deps.flush_acks_fn or flush_pending_message_acks,
    )

    eff_hc_runner = eff_deps.hc_runner or _default_hc_runner
    eff_identity_ctx = eff_options.identity_context
    if eff_identity_ctx is None and eff_options.discover_identity:
        eff_identity_ctx = discover_identity_context(hc_runner=adapt_hc_runner(eff_hc_runner))

    if eff_identity_ctx is not None:
        eff_hub_machine = eff_identity_ctx.own_machine
        eff_display_name = (
            eff_options.hub_display_name
            or eff_identity_ctx.own_name
            or ("" if is_canonical_machine(eff_options.hub_machine) else eff_options.hub_machine)
        )
        eff_strict = True if eff_options.strict_identity is None else bool(eff_options.strict_identity)
    else:
        eff_hub_machine = eff_options.hub_machine
        eff_display_name = eff_options.hub_display_name or (
            "" if is_canonical_machine(eff_options.hub_machine) else eff_options.hub_machine
        )
        eff_strict = (
            is_canonical_machine(eff_hub_machine)
            if eff_options.strict_identity is None
            else bool(eff_options.strict_identity)
        )

    store = HubStore(
        db_path,
        max_concurrent_runs=eff_options.max_concurrent_runs,
        strict_identity=eff_strict,
        webhook_replay_ttl_sec=eff_options.webhook_replay_ttl_sec,
        webhook_admission_limit=eff_options.webhook_admission_limit,
        webhook_admission_window_sec=eff_options.webhook_admission_window_sec,
    )
    app_version = _hub_version()
    eff_hub_git_sha = str(eff_options.hub_git_sha or "").strip() or _default_hub_git_sha()
    build_stamp = f"{app_version}|{eff_hub_git_sha}"
    prev_stamp = store.get_setting("hub_version_stamp")
    if prev_stamp is None:
        with store.db.tx(bump_revision=False) as conn:
            conn.execute(
                """
                INSERT INTO hub_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                ("hub_version_stamp", build_stamp, _utc_iso()),
            )
    elif prev_stamp != build_stamp:
        store.set_setting("hub_version_stamp", build_stamp)
    ctx = HubContext(
        store=store,
        db_path=db_path,
        hub_machine=eff_hub_machine,
        hub_display_name=eff_display_name,
        hub_version=app_version,
        hub_git_sha=eff_hub_git_sha,
        updates_repo=eff_options.updates_repo,
        updates_interval_hours=eff_options.updates_interval_hours,
        updates_fetcher=eff_deps.updates_fetcher,
        identity_context=eff_identity_ctx,
        strict_identity=eff_strict,
        discover_identity=bool(eff_options.discover_identity),
        advertise_identity_capability=bool(eff_options.advertise_identity_capability),
        bd_client=eff_deps.bd_client,
        agents_dir=eff_options.agents_dir,
        teams_dir=eff_options.teams_dir,
        runbooks_dir=eff_options.runbooks_dir,
        hc_runner=eff_hc_runner,
        hc_sender=eff_deps.hc_sender or (lambda addr, body: hc_send(addr, body)),
        hc_reader=eff_deps.hc_reader,
        hc_interrupter=eff_deps.hc_interrupter,
        cmd_runner=eff_deps.cmd_runner,
        merge_runner=eff_deps.merge_runner,
        team_cli_runner=eff_deps.team_cli_runner or _default_team_cli_runner,
        automation_runner=eff_deps.automation_runner,
        now_ts=eff_deps.now_ts,
        sse_heartbeat_sec=max(0.05, float(eff_options.sse_heartbeat_sec)),
    )
    supervisor = HubSupervisor(ctx, options=eff_options, deps=eff_deps)
    ctx.supervisor = supervisor

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await supervisor.startup()
        try:
            yield
        finally:
            await supervisor.shutdown()

    app = FastAPI(title="herdr-team-hub", version=app_version, lifespan=lifespan)
    app.state.store = ctx.store
    app.state.ctx = ctx
    app.state.supervisor = supervisor
    app.state.activity_cache = ctx.activity_cache
    app.state.activity_meta = ctx.activity_meta
    app.state.refresh_activity_cache = ctx.refresh_activity_cache

    _register_exception_handlers(app)
    _install_middlewares(app, hub_token)
    for build_router in ROUTE_BUILDERS:
        app.include_router(build_router(ctx))
    return app
