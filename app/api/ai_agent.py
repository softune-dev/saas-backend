"""AI agent endpoints: the streaming chat (app/ai_agent.py) and Undo for the
changes it makes (app/ai_agent_undo.py).

Tenant-wide, not scoped to a site_id in the URL — like /ai/chat, the agent is
opened from the global header; every tool resolves the tenant's own site from
the verified JWT.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app import ai, ai_agent, ai_agent_undo, ai_log, maintenance, plans
from app.api.ai import _tenant_plan
from app.db import get_db
from app.security import CurrentUser

router = APIRouter(prefix="/ai", tags=["ai-agent"], dependencies=[Depends(maintenance.ensure_ai_up)])
DB = Annotated[AsyncSession, Depends(get_db)]


class AgentTurn(BaseModel):
    role: str
    content: str = Field(max_length=8000)


class AgentImage(BaseModel):
    url: str = Field(max_length=600)
    name: str | None = Field(default=None, max_length=120)


class AgentChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    history: list[AgentTurn] = Field(default_factory=list, max_length=40)
    # A dashboard context tag ("focus on my orders") — sent apart from the
    # message so chat history and logs keep only what the merchant typed.
    context_hint: str | None = Field(default=None, max_length=500)
    # Pictures the merchant attached, already uploaded to their own media
    # library by the dashboard. Each URL is checked against THIS store's
    # folder before it is fetched or used (ai_agent_media.own_image_url).
    images: list[AgentImage] = Field(default_factory=list, max_length=4)


@router.post("/agent/chat")
async def agent_chat(payload: AgentChatIn, user: CurrentUser, db: DB) -> StreamingResponse:
    """Server-Sent Events. The credit check runs BEFORE the stream opens, so
    "daily limit reached" comes back as a normal 429 the dashboard already
    handles, not as an event halfway through a reply."""
    plan = await _tenant_plan(db, user.tenant_id)
    # Before anything else: a locked plan gets the structured plan_locked, not
    # a 503 about configuration or the daily-cap 403 it would reach below.
    plans.ensure_feature(plan, "ai")
    ai._ensure_configured()
    try:
        await ai._check_chat_access(str(user.tenant_id), plan, db)
    except HTTPException as exc:
        # A blocked try used to leave no trace, so nobody could see how many
        # times merchants kept trying after the limit.
        if exc.status_code == 429:
            await ai_log._write(ai_log.Tracker(
                kind="chat", tenant_id=user.tenant_id, user_id=user.user_id, status="error",
                error="ai_limit_reached", input={"message": payload.message}, meta={"plan": plan, "blocked": True},
            ), 0)
        raise
    stream = ai_agent.run(
        message=payload.message,
        history=[t.model_dump() for t in payload.history],
        context_hint=payload.context_hint,
        tenant_id=user.tenant_id,
        user_id=user.user_id,
        plan=plan,
        images=[i.model_dump() for i in payload.images],
    )
    return StreamingResponse(
        stream,
        media_type="text/event-stream",
        # no-transform/X-Accel-Buffering: a proxy that buffers the response
        # would turn the live stream back into one late blob.
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@router.post("/changes/{change_id}/undo")
async def undo_change(change_id: uuid.UUID, user: CurrentUser, db: DB) -> dict:
    return await ai_agent_undo.undo(db, user.tenant_id, change_id)
