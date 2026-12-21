"""Agent profile CRUD, roomodes import/export, markdown conversion, and agent-state routes."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import yaml
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from herdr_team.agents import (
    agent_from_dict,
    agent_to_markdown,
    export_roomodes_yaml,
    parse_agent_markdown,
    parse_roomodes_yaml,
    validate_agent_slug,
)
from herdr_team.agents import (
    delete_agent as delete_agent_file,
)
from herdr_team.agents import (
    save_agent as save_agent_file,
)
from herdr_team.core.errors import _BadRequest, _clamp_limit
from herdr_team.hub.context import HubContext
from herdr_team.hub.http import _parse_json_object
from herdr_team.hub.roster_loader import _agent_payload, _list_agent_entries
from herdr_team.teams import validate_project_slug

_RESERVED_AGENT_SLUGS: frozenset[str] = frozenset({"export-roomodes", "import-roomodes", "convert"})


def _validate_nonreserved_agent_slug(slug: str) -> str:
    try:
        clean_slug = validate_agent_slug(slug)
    except ValueError as exc:
        raise _BadRequest(str(exc)) from exc
    if clean_slug in _RESERVED_AGENT_SLUGS:
        raise _BadRequest(f"reserved_agent_slug: '{clean_slug}' is reserved for a hub endpoint")
    return clean_slug


def build_router(ctx: HubContext) -> APIRouter:
    router = APIRouter()

    @router.get("/agents")
    def list_agents_endpoint() -> dict[str, Any]:
        entries = _list_agent_entries(ctx.agents_dir)
        return {"items": [_agent_payload(p, raw, path) for p, raw, path in entries]}

    @router.get("/agents/export-roomodes")
    def export_roomodes_endpoint() -> dict[str, Any]:
        entries = _list_agent_entries(ctx.agents_dir)
        return {"yaml": export_roomodes_yaml([p for p, _, _ in entries])}

    @router.post("/agents/import-roomodes")
    async def import_roomodes_endpoint(request: Request) -> JSONResponse:
        if ctx.agents_dir is None:
            return JSONResponse(status_code=500, content={"detail": "agents_dir_not_configured"})
        body = await _parse_json_object(request)
        yaml_text = body.get("yaml")
        if not isinstance(yaml_text, str):
            raise _BadRequest("yaml_must_be_string")
        default_harness = body.get("default_harness", "claude")
        default_model = body.get("default_model", "sonnet")
        if not isinstance(default_harness, str) or not isinstance(default_model, str):
            raise _BadRequest("default_harness_and_default_model_must_be_strings")
        try:
            profiles = parse_roomodes_yaml(
                yaml_text,
                default_harness=default_harness,
                default_model=default_model,
            )
        except (ValueError, yaml.YAMLError) as exc:
            raise _BadRequest(str(exc)) from exc
        for profile in profiles:
            _validate_nonreserved_agent_slug(profile.slug)

        def _import_profiles() -> tuple[list[str], list[dict[str, Any]]]:
            assert ctx.agents_dir is not None
            imported: list[str] = []
            items: list[dict[str, Any]] = []
            with ctx.snapshot_lock:
                for profile in profiles:
                    dest = save_agent_file(profile, ctx.agents_dir)
                    raw_text = dest.read_text(encoding="utf-8")
                    imported.append(profile.slug)
                    items.append(_agent_payload(profile, raw_text, dest))
                if imported:
                    ctx.store.bump_revision()
                    ctx.refresh_roster_cache_locked()
            return imported, items

        imported, items = await asyncio.to_thread(_import_profiles)
        return JSONResponse(status_code=200, content={"imported": imported, "items": items})

    @router.post("/agents/convert")
    async def convert_agent_endpoint(request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        mode = body.get("mode")
        if not isinstance(mode, str) or mode not in ("to_markdown", "from_markdown"):
            raise _BadRequest(f"invalid_convert_mode: {mode!r} (expected 'to_markdown' or 'from_markdown')")

        if mode == "to_markdown":
            raw_data = body.get("data")
            if not isinstance(raw_data, dict):
                raise _BadRequest("data_must_be_object")
            try:
                profile = agent_from_dict(raw_data)
                rendered_md = agent_to_markdown(profile)
            except (ValueError, yaml.YAMLError) as exc:
                raise _BadRequest(str(exc)) from exc
            return JSONResponse(
                status_code=200,
                content={
                    "markdown": rendered_md,
                    "profile": _agent_payload(profile, rendered_md, None),
                },
            )

        raw_md = body.get("markdown")
        if not isinstance(raw_md, str):
            raise _BadRequest("markdown_must_be_string")
        try:
            profile = parse_agent_markdown(raw_md)
            rendered_md = agent_to_markdown(profile)
        except (ValueError, yaml.YAMLError) as exc:
            raise _BadRequest(str(exc)) from exc
        return JSONResponse(
            status_code=200,
            content={
                "profile": _agent_payload(profile, rendered_md, None),
                "markdown": rendered_md,
            },
        )

    @router.get("/agents/{slug}")
    def get_agent_endpoint(slug: str) -> JSONResponse:
        clean_slug = _validate_nonreserved_agent_slug(slug)
        if ctx.agents_dir is None:
            return JSONResponse(status_code=404, content={"detail": "agent_not_found"})
        path = Path(ctx.agents_dir).expanduser() / f"{clean_slug}.md"
        if not path.is_file():
            return JSONResponse(status_code=404, content={"detail": "agent_not_found"})
        raw_text = path.read_text(encoding="utf-8")
        try:
            profile = parse_agent_markdown(raw_text, source_path=path)
        except (ValueError, yaml.YAMLError) as exc:
            return JSONResponse(status_code=500, content={"detail": f"invalid_agent_file: {exc}"})
        if profile.slug != clean_slug:
            return JSONResponse(status_code=500, content={"detail": "agent_slug_mismatch"})
        return JSONResponse(status_code=200, content=_agent_payload(profile, raw_text, path))

    @router.put("/agents/{slug}")
    async def put_agent_endpoint(slug: str, request: Request) -> JSONResponse:
        clean_slug = _validate_nonreserved_agent_slug(slug)
        if ctx.agents_dir is None:
            return JSONResponse(status_code=500, content={"detail": "agents_dir_not_configured"})
        body = await _parse_json_object(request)
        dest = Path(ctx.agents_dir).expanduser() / f"{clean_slug}.md"

        if "markdown" in body and body["markdown"] is not None:
            raw_md = body["markdown"]
            if not isinstance(raw_md, str):
                raise _BadRequest("markdown_must_be_string")
            try:
                parsed = parse_agent_markdown(raw_md, source_path=dest)
            except (ValueError, yaml.YAMLError) as exc:
                raise _BadRequest(str(exc)) from exc
            if parsed.slug != clean_slug:
                raise _BadRequest(f"markdown slug '{parsed.slug}' does not match path slug '{clean_slug}'")

            def _save_raw() -> dict[str, Any]:
                assert ctx.agents_dir is not None
                with ctx.snapshot_lock:
                    written_path = save_agent_file(parsed, ctx.agents_dir, raw_markdown=raw_md)
                    ctx.store.bump_revision()
                    ctx.refresh_roster_cache_locked()
                return _agent_payload(parsed, raw_md, written_path)

            return JSONResponse(
                status_code=200,
                content={"agent": await asyncio.to_thread(_save_raw)},
            )

        if "data" in body and body["data"] is not None:
            raw_data = body["data"]
            if not isinstance(raw_data, dict):
                raise _BadRequest("data_must_be_object")
            if "slug" in raw_data and raw_data["slug"] is not None and raw_data["slug"] != "":
                raw_slug = raw_data["slug"]
                if not isinstance(raw_slug, str) or raw_slug.strip() != clean_slug:
                    raise _BadRequest(f"data slug '{raw_slug}' does not match path slug '{clean_slug}'")
            structured_body = {**raw_data, "slug": clean_slug}
        else:
            if "data" in body and body["data"] is None and len(body) == 1:
                raise _BadRequest("data_must_be_object")
            structured_body = {**body, "slug": clean_slug}

        try:
            profile = agent_from_dict(structured_body, source_path=str(dest))
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc

        def _save_structured() -> dict[str, Any]:
            assert ctx.agents_dir is not None
            with ctx.snapshot_lock:
                written_path = save_agent_file(profile, ctx.agents_dir)
                written_text = written_path.read_text(encoding="utf-8")
                ctx.store.bump_revision()
                ctx.refresh_roster_cache_locked()
            return _agent_payload(profile, written_text, written_path)

        return JSONResponse(
            status_code=200,
            content={"agent": await asyncio.to_thread(_save_structured)},
        )

    @router.delete("/agents/{slug}")
    def delete_agent_endpoint(slug: str) -> JSONResponse:
        clean_slug = _validate_nonreserved_agent_slug(slug)
        with ctx.snapshot_lock:
            if ctx.agents_dir is None or not delete_agent_file(clean_slug, ctx.agents_dir):
                return JSONResponse(status_code=404, content={"detail": "agent_not_found"})
            ctx.store.bump_revision()
            ctx.refresh_roster_cache_locked()
        return JSONResponse(status_code=200, content={"deleted": True, "slug": clean_slug})

    @router.get("/agent-state")
    def list_agent_state_endpoint(
        project: str | None = None,
        agent: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        try:
            clean_project = validate_project_slug(project) if project else None
            clean_agent = validate_agent_slug(agent) if agent else None
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        if clean_project is not None and clean_project != "global":
            raise _BadRequest("role_memory_global_only: only 'global' scope is supported for role memory")
        return {
            "items": ctx.store.list_agent_state(
                project=clean_project,
                agent=clean_agent,
                limit=_clamp_limit(limit),
            )
        }

    @router.get("/agent-state/{agent}")
    def get_agent_state_endpoint(agent: str, project: str = "global") -> JSONResponse:
        try:
            clean_agent = validate_agent_slug(agent)
            clean_scope = validate_project_slug(project or "global")
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        if clean_scope != "global":
            raise _BadRequest("role_memory_global_only: only 'global' scope is supported for role memory")
        return JSONResponse(
            status_code=200,
            content=ctx.store.get_agent_state(clean_agent, scope="global"),
        )

    @router.put("/agent-state/{agent}")
    async def put_agent_state_endpoint(agent: str, request: Request) -> JSONResponse:
        try:
            clean_agent = validate_agent_slug(agent)
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        body = await _parse_json_object(request)
        raw_project = body.get("project")
        if raw_project is not None and not isinstance(raw_project, str):
            raise _BadRequest("project_must_be_string")
        try:
            clean_scope = validate_project_slug((raw_project or "global").strip() or "global")
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        if clean_scope != "global":
            raise _BadRequest("role_memory_global_only: only 'global' scope is supported for role memory")
        if "handoff_md" in body or "append_handoff" in body:
            raise _BadRequest(
                "agent_handoff_removed: agent-side handoff has been removed; use bead comments and structured handoffs"
            )
        if "append_memory" in body:
            raise _BadRequest("append_memory_removed: rewrite memory_md directly instead of appending")

        raw_memory = body.get("memory_md")
        if not isinstance(raw_memory, str):
            raise _BadRequest("memory_md_must_be_string")

        updated = await asyncio.to_thread(
            ctx.store.upsert_agent_state,
            clean_agent,
            scope="global",
            memory_md=raw_memory,
        )
        return JSONResponse(status_code=200, content=updated)

    return router
