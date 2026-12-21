"""Ask-Me question endpoints."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from herdr_team.core import MAX_QUESTION_CHARS
from herdr_team.core.errors import (
    _BadRequest,
    _clamp_limit,
    _parse_bool,
    _parse_int,
    _parse_optional_int,
)
from herdr_team.delivery import DEFAULT_MESSAGE_LEASE_SEC as _DEFAULT_MESSAGE_LEASE_SEC
from herdr_team.hub.context import HubContext
from herdr_team.hub.http import (
    _parse_json_object,
    _parse_lease_sec,
    validate_chosen_json,
)
from herdr_team.identity import validate_question_identity


def build_router(ctx: HubContext) -> APIRouter:
    router = APIRouter()

    @router.get("/questions")
    def list_questions(
        status: str | None = None,
        bead_id: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        return {
            "items": ctx.store.list_questions(
                status=status,
                bead_id=bead_id,
                limit=_clamp_limit(limit),
            )
        }

    @router.get("/questions/{qid}")
    def get_question(qid: str) -> JSONResponse:
        q_item = ctx.store.get_question(qid)
        if q_item is None:
            return JSONResponse(status_code=404, content={"detail": "question_not_found"})
        return JSONResponse(status_code=200, content=q_item)

    @router.post("/questions")
    async def create_question(request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        bead_id = str(body.get("bead_id") or "").strip()
        question = str(body.get("question") or "").strip()
        if not bead_id or not question:
            return JSONResponse(status_code=400, content={"detail": "bead_id and question are required"})
        if len(question) > MAX_QUESTION_CHARS:
            raise _BadRequest("question_too_long")
        options = body.get("options") if "options" in body and body["options"] is not None else []
        if not isinstance(options, list):
            return JSONResponse(status_code=400, content={"detail": "options must be a list"})
        rec = _parse_optional_int(body.get("recommended"), "recommended", minimum=0)
        asked_turn = _parse_optional_int(body.get("asked_turn"), "asked_turn", minimum=0)
        terminal = str(body.get("terminal") or "").strip()
        lead_addr = str(body.get("lead_addr") or "").strip()
        if ctx.strict_identity:
            validate_question_identity(terminal, lead_addr)
        item = await asyncio.to_thread(
            ctx.store.create_question,
            bead_id=bead_id,
            question=question,
            run_id=str(body.get("run_id") or ""),
            agent=str(body.get("agent") or ""),
            terminal=terminal,
            lead_addr=lead_addr,
            options=[str(o) for o in options],
            recommended=rec,
            multi=_parse_bool(body.get("multi"), "multi", default=False),
            asked_turn=asked_turn,
        )
        return JSONResponse(status_code=201, content=item)

    @router.post("/questions/{qid}/answer")
    async def answer_question(qid: str, request: Request) -> JSONResponse:
        body = await _parse_json_object(request)
        answer_text = str(body.get("answer") or "")
        chosen_json = body.get("chosen_json")
        if chosen_json is not None:
            chosen_json = validate_chosen_json(chosen_json)
        elif "chosen" in body and body["chosen"] is not None:
            chosen_val = body["chosen"]
            if not isinstance(chosen_val, list):
                raise _BadRequest("chosen_must_be_list")
            chosen_ints = [_parse_int(x, "chosen", minimum=0) for x in chosen_val]
            chosen_json = json.dumps(chosen_ints)
        force = _parse_bool(body.get("force"), "force", default=False) if "force" in body else False
        raw_source = body.get("answer_source")
        answer_source = str(raw_source).strip() if raw_source is not None else ""
        if answer_source not in ("", "hub", "cli", "terminal"):
            raise _BadRequest(f"invalid_answer_source: {answer_source}")
        raw_owner = body.get("claim_owner")
        claim_owner = str(raw_owner).strip() if raw_owner is not None else None
        lease_sec = _DEFAULT_MESSAGE_LEASE_SEC
        if "lease_sec" in body and body["lease_sec"] is not None:
            lease_sec = _parse_lease_sec(body.get("lease_sec"))
        sync_bd = _parse_bool(body.get("sync_bd"), "sync_bd", default=False) if "sync_bd" in body else False
        deliver = _parse_bool(body.get("deliver"), "deliver", default=False) if "deliver" in body else False
        updated = await asyncio.to_thread(
            ctx.store.answer_question,
            qid,
            answer=answer_text,
            chosen_json=chosen_json,
            force=force,
            answer_source=answer_source,
            claim_owner=claim_owner or None,
            lease_sec=lease_sec,
        )
        if updated is None:
            return JSONResponse(status_code=404, content={"detail": "question_not_found"})
        if sync_bd or deliver:
            ctx.dispatch_question_answer_async(
                qid,
                bead_id=str(updated.get("bead_id") or ""),
                answer=answer_text,
                sync_bd=sync_bd,
                deliver=deliver,
            )
        if sync_bd:
            updated = {**updated, "bd_sync_scheduled": ctx.bd_client is not None}
        return JSONResponse(status_code=200, content=updated)

    return router
