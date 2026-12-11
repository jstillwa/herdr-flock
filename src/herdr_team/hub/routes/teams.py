"""Team preset CRUD and notes endpoints."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from herdr_team.core.errors import _BadRequest, _clamp_limit, _parse_bool
from herdr_team.hub.context import HubContext
from herdr_team.hub.http import _parse_json_object
from herdr_team.teams import (
    TEAM_SLUG_RE,
    delete_team_file,
    team_from_dict,
    team_to_dict,
    team_to_yaml,
)
from herdr_team.teams import load_team as load_file_team
from herdr_team.teams import save_team as save_team_file


def build_router(ctx: HubContext) -> APIRouter:
    router = APIRouter()

    @router.get("/teams")
    def list_teams_endpoint(project: str | None = None) -> dict[str, Any]:
        return {"items": ctx.merged_teams_list(project=project)}

    @router.get("/teams/{slug}")
    def get_team_endpoint(slug: str) -> JSONResponse:
        if not TEAM_SLUG_RE.fullmatch(slug):
            raise _BadRequest(f"invalid team slug '{slug}'")
        db_item = ctx.store.get_team(slug)
        if db_item is not None:
            return JSONResponse(status_code=200, content=db_item)
        if ctx.teams_dir is not None:
            dir_path = Path(ctx.teams_dir).expanduser()
            if dir_path.is_dir():
                try:
                    preset = load_file_team(slug, search_dirs=[dir_path])
                    item = team_to_dict(preset)
                    item["source"] = "file"
                    return JSONResponse(status_code=200, content=item)
                except (FileNotFoundError, ValueError):
                    pass
        return JSONResponse(status_code=404, content={"detail": "team_not_found"})

    @router.post("/teams")
    async def upsert_team_endpoint(request: Request) -> JSONResponse:
        body = await _parse_json_object(request)

        def _save_team() -> dict[str, Any]:
            try:
                preset = team_from_dict(body)
            except ValueError as exc:
                raise _BadRequest(str(exc)) from exc
            with ctx.snapshot_lock:
                backup: tuple[Path, bytes | None] | None = None
                if ctx.teams_dir is not None:
                    dest_path = Path(ctx.teams_dir).expanduser() / f"{preset.slug}.yaml"
                    prior_bytes = dest_path.read_bytes() if dest_path.is_file() else None
                    backup = (dest_path, prior_bytes)
                    save_team_file(preset, ctx.teams_dir)
                try:
                    saved = ctx.store.upsert_team(body)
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
            payload["yaml"] = team_to_yaml(team_from_dict(saved))
            return payload

        return JSONResponse(status_code=200, content=await asyncio.to_thread(_save_team))

    @router.delete("/teams/{slug}")
    def delete_team_endpoint(slug: str) -> JSONResponse:
        if not TEAM_SLUG_RE.fullmatch(slug):
            raise _BadRequest(f"invalid team slug '{slug}'")
        with ctx.snapshot_lock:
            deleted_file = delete_team_file(slug, ctx.teams_dir) if ctx.teams_dir is not None else False
            deleted_db = ctx.store.delete_team(slug)
            if not deleted_db and not deleted_file:
                return JSONResponse(status_code=404, content={"detail": "team_not_found"})
            if deleted_file and not deleted_db:
                ctx.store.bump_revision()
            if deleted_file:
                ctx.refresh_roster_cache_locked()
        return JSONResponse(status_code=200, content={"deleted": True, "slug": slug})

    @router.post("/teams/launches")
    async def create_team_launch_batch_endpoint(request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        raw_members = body.get("members")
        if raw_members is not None and not isinstance(raw_members, list):
            raise _BadRequest("members_must_be_list")
        lead_was_started = _parse_bool(body.get("lead_was_started"), "lead_was_started", default=False)
        lead_dispatched = _parse_bool(body.get("lead_dispatched"), "lead_dispatched", default=False)
        batch = await asyncio.to_thread(
            ctx.store.create_team_launch_batch,
            team_slug=str(body.get("team_slug") or ""),
            mode=str(body.get("mode") or ""),
            launch_key=str(body.get("launch_key") or ""),
            bead_id=str(body.get("bead_id") or ""),
            project=str(body.get("project") or ""),
            repo=str(body.get("repo") or ""),
            lead_terminal=str(body.get("lead_terminal") or ""),
            lead_was_started=lead_was_started,
            lead_dispatched=lead_dispatched,
            members=list(raw_members or []),
        )
        return JSONResponse(status_code=201, content=batch)

    @router.get("/teams/launches/resumable")
    def find_resumable_team_launch_endpoint(launch_key: str) -> JSONResponse:
        batch = ctx.store.find_resumable_team_launch_batch(launch_key)
        if batch is None:
            return JSONResponse(status_code=404, content={"detail": "launch_batch_not_found"})
        return JSONResponse(status_code=200, content=batch)

    @router.get("/teams/launches/{batch_id}")
    def get_team_launch_batch_endpoint(batch_id: str) -> JSONResponse:
        batch = ctx.store.get_team_launch_batch(batch_id)
        if batch is None:
            return JSONResponse(status_code=404, content={"detail": "launch_batch_not_found"})
        return JSONResponse(status_code=200, content=batch)

    @router.patch("/teams/launches/{batch_id}")
    async def patch_team_launch_batch_endpoint(batch_id: str, request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        updated = await asyncio.to_thread(ctx.store.update_team_launch_batch, batch_id, body)
        if updated is None:
            return JSONResponse(status_code=404, content={"detail": "launch_batch_not_found"})
        return JSONResponse(status_code=200, content=updated)

    @router.get("/notes")
    def list_notes(
        agent: str | None = None,
        kind: str | None = None,
        q: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        return {
            "items": ctx.store.list_notes(
                agent=agent,
                kind=kind,
                q=q,
                limit=_clamp_limit(limit),
            )
        }

    @router.post("/notes")
    async def create_note(request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        text = str(body.get("body") or "")
        if not text.strip():
            return JSONResponse(status_code=400, content={"detail": "body is required"})
        created = await asyncio.to_thread(
            ctx.store.create_note,
            body=text,
            agent=str(body.get("agent") or ""),
            kind=str(body.get("kind") or "note"),
            title=str(body.get("title") or ""),
            bead_id=str(body.get("bead_id") or ""),
        )
        return JSONResponse(status_code=201, content=created)

    @router.delete("/notes/{nid}")
    def delete_note(nid: str) -> JSONResponse:
        if not ctx.store.delete_note(nid):
            return JSONResponse(status_code=404, content={"detail": "note_not_found"})
        return JSONResponse(status_code=200, content={"deleted": True, "id": nid})

    return router
