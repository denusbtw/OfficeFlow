import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents import service
from app.config import get_settings
from app.db import get_db
from app.models import Conversation, Message
from app.providers.llm import model_info
from app.security.access import Caller, get_caller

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
        "can_use_tools": caller.access.has("ai.use_tools"),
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


@router.post("/actions/{action_id}/reject")
def reject_action(action_id: uuid.UUID, caller: Who, db: Db):
    return service.run_view(db, service.reject(db, caller, action_id))
