"""Team runbook templates, dry-run preview, launch, and epic-to-template endpoints."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from herdr_team._dispatch_cmds import build_team_launch_cmd
from herdr_team._runbook_ops import (
    launch_runbook,
    preview_runbook,
    save_epic_as_runbook,
)
from herdr_team.beads import BeadsError
from herdr_team.config import TeamConfig
from herdr_team.core.errors import _BadRequest, _clamp_limit, _parse_bool, _parse_int
from herdr_team.hub.context import HubContext
from herdr_team.hub.http import _parse_json_object
from herdr_team.runbooks import (
    RUNBOOK_SLUG_RE,
    builtin_runbooks_dir,
    delete_runbook_file,
    is_builtin_runbook,
    load_runbook,
    runbook_from_dict,
    runbook_to_dict,
    runbook_to_yaml,
    save_runbook,
)


def _make_hub_team_launcher(ctx: HubContext) -> Any:
    def _launch_via_cli(**kw: Any) -> dict[str, Any]:
        cli_args = build_team_launch_cmd(
            str(kw["slug"]),
            bead_id=str(kw.get("bead_id") or ""),
            machine=str(kw.get("on") or ""),
            repo=str(kw.get("repo") or ""),
            project=str(kw.get("project") or ""),
            mode=str(kw.get("mode") or ""),
            no_worktree=bool(kw.get("no_worktree", False)),
            bypass_permissions=bool(kw.get("bypass_permissions", False)),
        )
        res = ctx.team_cli_runner(cli_args)
        if not isinstance(res, dict):
            raise RuntimeError(f"team CLI launcher returned non-dict for {cli_args!r}")
        return res

    return _launch_via_cli


def _hub_team_cfg(ctx: HubContext) -> TeamConfig:
    return TeamConfig(
        hub_machine=ctx.hub_machine,
        agents_dir=str(ctx.agents_dir) if ctx.agents_dir is not None else TeamConfig.agents_dir,
        teams_dir=str(ctx.teams_dir) if ctx.teams_dir is not None else TeamConfig.teams_dir,
        runbooks_dir=str(ctx.runbooks_dir) if ctx.runbooks_dir is not None else TeamConfig.runbooks_dir,
        max_concurrent_runs=ctx.store.read_runtime_settings().max_concurrent_runs,
    )


def _load_hub_runbook(ctx: HubContext, slug: str) -> Any:
    if not RUNBOOK_SLUG_RE.fullmatch(slug):
        raise _BadRequest(f"invalid runbook slug '{slug}'")
    db_item = ctx.store.get_runbook(slug)
    if db_item is not None:
        return runbook_from_dict(db_item, source_path=f"db:{slug}")
    dirs: list[Path] = []
    if ctx.runbooks_dir is not None:
        dirs.append(Path(ctx.runbooks_dir).expanduser())
    dirs.append(builtin_runbooks_dir())
    try:
        return load_runbook(slug, search_dirs=dirs, include_builtin=True)
    except FileNotFoundError:
        return None


def _persist_runbook(ctx: HubContext, body: dict[str, Any]) -> dict[str, Any]:
    try:
        rb = runbook_from_dict(body)
    except ValueError as exc:
        raise _BadRequest(str(exc)) from exc
    with ctx.snapshot_lock:
        backup: tuple[Path, bytes | None] | None = None
        if ctx.runbooks_dir is not None:
            dest_path = Path(ctx.runbooks_dir).expanduser() / f"{rb.slug}.yaml"
            prior_bytes = dest_path.read_bytes() if dest_path.is_file() else None
            backup = (dest_path, prior_bytes)
            save_runbook(rb, ctx.runbooks_dir)
        try:
            saved = ctx.store.upsert_runbook(dict(body))
        except BaseException:
            if backup is not None:
                dest_path, prior_bytes = backup
                try:
                    if prior_bytes is None:
                        dest_path.unlink(missing_ok=True)
                    else:
                        dest_path.write_bytes(prior_bytes)
                except OSError:
                    pass
            raise
        ctx.refresh_roster_cache_locked()
    payload = dict(saved)
    payload["yaml"] = runbook_to_yaml(runbook_from_dict(saved))
    return payload


def build_router(ctx: HubContext) -> APIRouter:
    router = APIRouter()

    @router.get("/runbooks")
    def list_runbooks_endpoint(project: str | None = None) -> dict[str, Any]:
        return {"items": ctx.merged_runbooks_list(project=project)}

    @router.get("/runbooks/{slug}")
    def get_runbook_endpoint(slug: str) -> JSONResponse:
        rb = _load_hub_runbook(ctx, slug)
        if rb is None:
            return JSONResponse(status_code=404, content={"detail": "runbook_not_found"})
        data = runbook_to_dict(rb)
        data["yaml"] = runbook_to_yaml(rb)
        return JSONResponse(status_code=200, content=data)

    @router.post("/runbooks")
    async def upsert_runbook_endpoint(request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        return JSONResponse(status_code=200, content=await asyncio.to_thread(_persist_runbook, ctx, body))

    @router.put("/runbooks/{slug}")
    async def update_runbook_endpoint(slug: str, request: Request) -> JSONResponse:
        existing = await asyncio.to_thread(_load_hub_runbook, ctx, slug)
        if existing is None:
            return JSONResponse(status_code=404, content={"detail": "runbook_not_found"})
        body = await _parse_json_object(request)
        if "slug" in body and body["slug"] is not None:
            raw_slug = body["slug"]
            if not isinstance(raw_slug, str) or raw_slug.strip() != slug:
                raise _BadRequest(f"runbook slug '{raw_slug}' does not match path slug '{slug}'")
        update_body = {**body, "slug": slug}
        return JSONResponse(status_code=200, content=await asyncio.to_thread(_persist_runbook, ctx, update_body))

    @router.delete("/runbooks/{slug}")
    def delete_runbook_endpoint(slug: str) -> JSONResponse:
        if not RUNBOOK_SLUG_RE.fullmatch(slug):
            raise _BadRequest(f"invalid runbook slug '{slug}'")
        with ctx.snapshot_lock:
            deleted_file = delete_runbook_file(slug, ctx.runbooks_dir) if ctx.runbooks_dir is not None else False
            deleted_db = ctx.store.delete_runbook(slug)
            if not deleted_db and not deleted_file:
                if is_builtin_runbook(slug):
                    return JSONResponse(
                        status_code=400,
                        content={"detail": "cannot_delete_builtin_runbook"},
                    )
                return JSONResponse(status_code=404, content={"detail": "runbook_not_found"})
            if deleted_file and not deleted_db:
                ctx.store.bump_revision()
            if deleted_file:
                ctx.refresh_roster_cache_locked()
        return JSONResponse(status_code=200, content={"deleted": True, "slug": slug})

    @router.post("/runbooks/from-epic")
    async def save_epic_as_runbook_endpoint(request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        epic_id = str(body.get("epic_id") or "").strip()
        slug = str(body.get("slug") or "").strip()
        if not epic_id or not slug:
            raise _BadRequest("epic_id and slug are required")
        if ctx.bd_client is None:
            return JSONResponse(status_code=503, content={"detail": "bd_client_unavailable"})
        raw_gates = body.get("gates")
        gates_list: list[str] | None = None
        if isinstance(raw_gates, list):
            gates_list = [str(g).strip() for g in raw_gates if str(g).strip()]
        raw_exit = body.get("exit_criteria")
        exit_list: list[str] | None = None
        if isinstance(raw_exit, list):
            exit_list = [str(c).strip() for c in raw_exit if str(c).strip()]

        def _extract() -> dict[str, Any]:
            cfg = _hub_team_cfg(ctx)
            with ctx.snapshot_lock:
                res = save_epic_as_runbook(
                    epic_id,
                    slug,
                    cfg=cfg,
                    bd_client=ctx.bd_client,
                    store=ctx.store,
                    name=str(body.get("name") or ""),
                    team=str(body.get("team") or ""),
                    description=str(body.get("description") or ""),
                    gates=gates_list,
                    exit_criteria=exit_list,
                    target_dir=ctx.runbooks_dir,
                    local_only=False,
                )
                ctx.refresh_roster_cache_locked()
            return res

        try:
            res = await asyncio.to_thread(_extract)
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        except BeadsError as exc:
            return JSONResponse(status_code=502, content={"detail": str(exc)})
        return JSONResponse(status_code=201, content=res)

    @router.post("/runbooks/{slug}/preview")
    async def preview_runbook_endpoint(slug: str, request: Request) -> JSONResponse:
        raw = await request.body()
        body = await _parse_json_object(request) if raw and raw.strip() else {}
        rb = await asyncio.to_thread(_load_hub_runbook, ctx, slug)
        if rb is None:
            return JSONResponse(status_code=404, content={"detail": "runbook_not_found"})

        raw_mcr = body.get("max_concurrent_runs")
        mcr = None if raw_mcr is None or raw_mcr == "" else _parse_int(raw_mcr, "max_concurrent_runs", minimum=1)
        raw_auto_merge = body.get("auto_merge")
        auto_merge = None if raw_auto_merge is None else _parse_bool(raw_auto_merge, "auto_merge")
        no_worktree = _parse_bool(body.get("no_worktree"), "no_worktree", default=False)
        cfg = await asyncio.to_thread(_hub_team_cfg, ctx)
        res = await asyncio.to_thread(
            preview_runbook,
            rb,
            cfg=cfg,
            title=str(body.get("title") or ""),
            project=body.get("project") if "project" in body else None,
            repo=body.get("repo") if "repo" in body else None,
            machine=body.get("machine") if "machine" in body else None,
            mode=body.get("mode") if "mode" in body else None,
            merge_into=body.get("merge_into") if "merge_into" in body else None,
            auto_merge=auto_merge,
            max_concurrent_runs=mcr,
            no_worktree=no_worktree,
            store=ctx.store,
            hc_runner=ctx.hc_runner,
            team_dirs=[Path(ctx.teams_dir).expanduser()] if ctx.teams_dir is not None else None,
            agent_dirs=[Path(ctx.agents_dir).expanduser()] if ctx.agents_dir is not None else None,
        )
        return JSONResponse(status_code=200, content=res)

    @router.post("/runbooks/{slug}/launch")
    async def launch_runbook_endpoint(slug: str, request: Request) -> JSONResponse:
        raw = await request.body()
        body = await _parse_json_object(request) if raw and raw.strip() else {}
        rb = await asyncio.to_thread(_load_hub_runbook, ctx, slug)
        if rb is None:
            return JSONResponse(status_code=404, content={"detail": "runbook_not_found"})

        dry_run = _parse_bool(body.get("dry_run"), "dry_run", default=False)
        no_start = _parse_bool(body.get("no_start"), "no_start", default=False)
        no_worktree = _parse_bool(body.get("no_worktree"), "no_worktree", default=False)
        bypass = _parse_bool(body.get("bypass_permissions"), "bypass_permissions", default=False)
        raw_auto_merge = body.get("auto_merge")
        auto_merge = None if raw_auto_merge is None else _parse_bool(raw_auto_merge, "auto_merge")
        raw_mcr = body.get("max_concurrent_runs")
        mcr = None if raw_mcr is None or raw_mcr == "" else _parse_int(raw_mcr, "max_concurrent_runs", minimum=1)

        if not dry_run and ctx.bd_client is None:
            return JSONResponse(status_code=503, content={"detail": "bd_client_unavailable"})

        def _run() -> dict[str, Any]:
            cfg = _hub_team_cfg(ctx)
            id_ctx = ctx.refresh_identity_bindings() if ctx.strict_identity else ctx.identity_context
            return launch_runbook(
                rb,
                cfg=cfg,
                bd_client=ctx.bd_client,
                store=ctx.store,
                hc_runner=ctx.hc_runner,
                cmd_runner=ctx.cmd_runner,
                title=str(body.get("title") or ""),
                project=body.get("project") if "project" in body else None,
                repo=body.get("repo") if "repo" in body else None,
                machine=body.get("machine") if "machine" in body else None,
                mode=body.get("mode") if "mode" in body else None,
                merge_into=body.get("merge_into") if "merge_into" in body else None,
                auto_merge=auto_merge,
                max_concurrent_runs=mcr,
                no_worktree=no_worktree,
                bypass_permissions=bypass,
                no_start=no_start,
                dry_run=dry_run,
                team_launcher=_make_hub_team_launcher(ctx) if ctx.team_cli_runner is not None else None,
                identity_ctx=id_ctx,
                team_dirs=[Path(ctx.teams_dir).expanduser()] if ctx.teams_dir is not None else None,
                agent_dirs=[Path(ctx.agents_dir).expanduser()] if ctx.agents_dir is not None else None,
            )

        try:
            res = await asyncio.to_thread(_run)
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        except BeadsError as exc:
            return JSONResponse(status_code=502, content={"detail": str(exc)})

        if not dry_run and res.get("automation"):
            ctx.notify_wave_event()
        return JSONResponse(status_code=200 if dry_run else 201, content=res)

    @router.get("/runbook-runs")
    def list_runbook_runs_endpoint(
        epic_id: str | None = None,
        runbook_slug: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        return {
            "items": ctx.store.list_runbook_runs(
                epic_id=epic_id,
                runbook_slug=runbook_slug,
                limit=_clamp_limit(limit),
            )
        }

    @router.post("/runbook-runs")
    async def create_runbook_run_endpoint(request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        created = await asyncio.to_thread(
            ctx.store.create_runbook_run,
            runbook_slug=str(body.get("runbook_slug") or "").strip(),
            epic_id=str(body.get("epic_id") or "").strip(),
            team_slug=str(body.get("team_slug") or "").strip(),
            mode=str(body.get("mode") or "wave").strip(),
            automation_id=str(body.get("automation_id") or "").strip(),
            project=str(body.get("project") or "").strip(),
            repo=str(body.get("repo") or "").strip(),
            merge_into=str(body.get("merge_into") or "main").strip(),
            phases=list(body.get("phases") or []),
            gates=list(body.get("gates") or []),
            exit_criteria=list(body.get("exit_criteria") or []),
            status=str(body.get("status") or "active").strip(),
        )
        return JSONResponse(status_code=201, content=created)

    return router
