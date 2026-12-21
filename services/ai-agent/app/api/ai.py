import json
import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents import service
from app.config import get_settings
from app.db import get_db
from app.errors import ApiError
from app.models import Conversation, Message
from app.providers.llm import model_info
from app.security.access import Caller, get_caller
from app.tools import catalog

router = APIRouter(prefix="/ai", tags=["ai"])
Db = Annotated[Session, Depends(get_db)]
Who = Annotated[Caller, Depends(get_caller)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ConversationCreate(Strict):
    title: str = Field("", max_length=200)


class MessageCreate(Strict):
    content: str = Field(min_length=1, max_length=4000)


class ConfirmIn(Strict):
    proposal_hash: str = Field(min_length=64, max_length=64, pattern="^[0-9a-f]{64}$")


class ConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    title: str
    created_at: datetime
    updated_at: datetime


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    role: str
    content: str
    data: dict
    run_id: uuid.UUID | None
    created_at: datetime


class ConversationDetail(ConversationOut):
    messages: list[MessageOut]


@router.get("/status")
def status(caller: Who):
    s = get_settings()
    return {
        "model": model_info(),
        "embedding": {
            "provider": s.embedding_provider,
            "model": s.embedding_model,
            "dimension": s.embedding_dimension,
        },
        "can_use_tools": caller.access.has("ai.use_tools", caller.access.department_id),
        "enabled_modules": (
            sorted(caller.access.enabled_modules)
            if caller.access.enabled_modules is not None
            else None
        ),
        "tools": [t["name"] for t in catalog.available_tools(caller.access)],
    }


@router.post("/conversations", status_code=201, response_model=ConversationOut)
def create_conversation(body: ConversationCreate, caller: Who, db: Db):
    c = Conversation(
        organization_id=caller.access.organization_id,
        user_id=caller.access.user_id,
        title=body.title.strip(),
    )
    db.add(c)
    db.commit()
    return c


@router.get("/conversations", response_model=list[ConversationOut])
def list_conversations(caller: Who, db: Db):
    return db.scalars(
        select(Conversation)
        .where(
            Conversation.organization_id == caller.access.organization_id,
            Conversation.user_id == caller.access.user_id,
        )
        .order_by(Conversation.updated_at.desc())
        .limit(100)
    ).all()


@router.get("/conversations/{conversation_id}", response_model=ConversationDetail)
def get_conversation(conversation_id: uuid.UUID, caller: Who, db: Db):
    c = service.own_conversation(db, caller, conversation_id)
    msgs = db.scalars(
        select(Message)
        .where(Message.conversation_id == c.id)
        .order_by(Message.created_at, Message.role.desc())
    ).all()
    return ConversationDetail(
        id=c.id,
        title=c.title,
        created_at=c.created_at,
        updated_at=c.updated_at,
        messages=[MessageOut.model_validate(m) for m in msgs],
    )


@router.post("/conversations/{conversation_id}/messages", status_code=201)
def post_message(conversation_id: uuid.UUID, body: MessageCreate, caller: Who, db: Db):
    c = service.own_conversation(db, caller, conversation_id)
    run = service.post_message(db, caller, c, body.content)
    reply = db.scalars(
        select(Message).where(Message.run_id == run.id, Message.role == "assistant")
    ).first()
    return {
        "message": MessageOut.model_validate(reply) if reply else None,
        "run": service.run_view(db, run, with_trace=False),
    }


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str, ensure_ascii=False)}\n\n"


@router.post("/conversations/{conversation_id}/messages/stream")
def stream_message(conversation_id: uuid.UUID, body: MessageCreate, caller: Who, db: Db):
    """Server-Sent Events delivery of the same reply as POST /messages. The answer is
    produced and checked completely first, then sent in chunks; this is not
    token-by-token model streaming."""
    c = service.own_conversation(db, caller, conversation_id)

    def _events():
        yield _sse("status", {"status": "RUNNING"})
        try:
            run = service.post_message(db, caller, c, body.content)
        except ApiError as exc:
            yield _sse("error", {"code": exc.code, "message": str(exc)})
            return
        reply = db.scalars(
            select(Message).where(Message.run_id == run.id, Message.role == "assistant")
        ).first()
        if reply and reply.content:
            text = reply.content
            step = 120
            for i in range(0, len(text), step):
                yield _sse("delta", {"text": text[i : i + step]})
        payload = {
            "message": MessageOut.model_validate(reply).model_dump(mode="json") if reply else None,
            "run": service.run_view(db, run, with_trace=False),
        }
        yield _sse("done", payload)

    return StreamingResponse(
        _events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/runs/{run_id}")
def get_run(run_id: uuid.UUID, caller: Who, db: Db):
    service.expire_due(db)
    return service.run_view(db, service.own_run(db, caller, run_id))


@router.post("/runs/{run_id}/cancel")
def cancel_run(run_id: uuid.UUID, caller: Who, db: Db):
    return service.run_view(db, service.cancel(db, caller, run_id))


@router.post("/actions/{action_id}/confirm")
def confirm_action(action_id: uuid.UUID, body: ConfirmIn, caller: Who, db: Db):
    run = service.confirm(db, caller, action_id, body.proposal_hash)
    return service.run_view(db, run)


@router.post("/actions/{action_id}/resume")
def resume_action(action_id: uuid.UUID, caller: Who, db: Db):
    """Continue a confirmed execution that was interrupted (no duplicates)."""
    return service.run_view(db, service.resume(db, caller, action_id))


@router.post("/actions/{action_id}/reject")
def reject_action(action_id: uuid.UUID, caller: Who, db: Db):
    return service.run_view(db, service.reject(db, caller, action_id))
