"""Conversation and run orchestration around the LangGraph planner.

Postgres holds two views of a run: LangGraph's checkpoint (the resumable state)
and the ai.runs/ai.actions rows (what the API shows, and the confirmation gate).
A confirmation is accepted only through an atomic PENDING -> CONFIRMED update
that also checks owner, expiry and the exact proposal hash.
"""

import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from langgraph.types import Command
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app import rag
from app.agents import intent as intents
from app.config import get_settings
from app.db import get_sessionmaker
from app.errors import Conflict, NotFound, ServiceUnavailable, Unprocessable
from app.graphs import planner
from app.models import Action, Conversation, Message, Run, ToolCall
from app.observability import RUN_DURATION, RUNS
from app.providers.embeddings import EmbeddingError
from app.providers.llm import LLMBusy, LLMError, model_info, supports_streaming
from app.security.access import Caller
from app.tools import catalog
from app.tools.catalog import ToolContext

STALE_EXECUTION = timedelta(minutes=2)
ABANDONED_EXECUTION = timedelta(hours=24)


def _now() -> datetime:
    return datetime.now(UTC)


def _config(run: Run) -> dict:
    return {"configurable": {"thread_id": str(run.id)}}


def _ctx(db: Session, caller: Caller, run: Run, *, discover_tools: bool = False) -> planner.Ctx:
    dyn = catalog.discover_dynamic_tools(caller.platform, caller.access) if discover_tools else {}
    return planner.Ctx(
        tools=ToolContext(
            access=caller.access,
            platform=caller.platform,
            run_id=run.id,
            sessions=get_sessionmaker(),
            db=db,
            dynamic_tools=dyn,
        )
    )


def own_conversation(db: Session, caller: Caller, conversation_id: uuid.UUID) -> Conversation:
    c = db.get(Conversation, conversation_id)
    if (
        c is None
        or c.organization_id != caller.access.organization_id
        or c.user_id != caller.access.user_id
    ):
        raise NotFound("Conversation not found")
    return c


def own_run(db: Session, caller: Caller, run_id: uuid.UUID) -> Run:
    r = db.get(Run, run_id)
    if (
        r is None
        or r.organization_id != caller.access.organization_id
        or r.user_id != caller.access.user_id
    ):
        raise NotFound("Run not found")
    return r


def expire_due(db: Session) -> int:
    now = _now()
    ids = db.scalars(
        update(Action)
        .where(Action.status == "PENDING", Action.expires_at <= now)
        .values(status="EXPIRED", decided_at=now)
        .returning(Action.run_id)
    ).all()
    if ids:
        db.execute(
            update(Run)
            .where(Run.id.in_(ids), Run.status == "AWAITING_CONFIRMATION")
            .values(status="EXPIRED", updated_at=now, finished_at=now)
        )
    _abandon(db, now)
    db.commit()
    return len(ids)


def _abandon(db: Session, now: datetime) -> None:
    """Close executions nobody resumed, saying what had already been done."""
    rows = db.execute(
        select(Run, Action)
        .join(Action, Action.run_id == Run.id)
        .where(Run.status == "EXECUTING", Run.updated_at < now - ABANDONED_EXECUTION)
        .with_for_update(skip_locked=True)
    ).all()
    for run, act in rows:
        done = [
            s
            for s in (act.results or {}).get("steps", [])
            if s.get("status") == "done" and s.get("step") != "recheck_availability"
        ]
        reply = "Execution was interrupted and never resumed. "
        reply += (
            f"Completed on the platform: {planner.describe_steps(done)}. " if done else ""
        ) + "Check OfficeFlow before asking again."
        run.status, run.finished_at, run.updated_at = "FAILED", now, now
        run.error_code, run.error = "execution_abandoned", reply[:500]
        act.status = "FAILED"
        db.add(
            Message(
                conversation_id=run.conversation_id,
                organization_id=run.organization_id,
                role="assistant",
                content=reply,
                data={"run_id": str(run.id), "status": run.status},
                run_id=run.id,
            )
        )


def _apply(db: Session, run: Run, values: dict) -> Message:
    """Copy the graph's state onto the run and append the assistant's reply."""
    now = _now()
    run.status = values.get("status", "FAILED")
    if values.get("intent"):
        run.intent = values["intent"]
        if values["intent"]["intent"] == "question":
            run.kind = "ASSISTANT"
    run.error_code, run.error = values.get("error_code"), values.get("error")
    run.result = {
        k: values[k] for k in ("data", "proposal", "results", "verification") if k in values
    }
    run.updated_at = now
    if run.status not in ("AWAITING_CONFIRMATION", "EXECUTING"):
        run.finished_at = now
    data: dict = {"run_id": str(run.id), "status": run.status}
    if run.status == "ANSWERED" and "data" in values:
        data["answer"] = values["data"]
    msg = Message(
        conversation_id=run.conversation_id,
        organization_id=run.organization_id,
        role="assistant",
        content=values.get("reply") or "",
        data=data,
        run_id=run.id,
    )
    db.add(msg)
    return msg


def _start_run(
    db: Session, caller: Caller, conv: Conversation, content: str
) -> tuple[Run, dict[str, Any] | None, str]:
    s = get_settings()
    content = content.strip()
    if not content:
        raise Unprocessable("Message is empty")
    a = caller.access
    prior = db.scalars(
        select(Run).where(Run.conversation_id == conv.id).order_by(Run.created_at.desc()).limit(1)
    ).first()
    prior_intent = (
        prior.intent
        if prior is not None and prior.status in ("NEEDS_INPUT", "AWAITING_CONFIRMATION")
        else None
    )
    if prior is not None and prior.status in ("NEEDS_INPUT", "AWAITING_CONFIRMATION"):
        # A new message supersedes an open question or an unconfirmed proposal.
        prior.status, prior.finished_at, prior.updated_at = "CANCELLED", _now(), _now()
        db.execute(
            update(Action)
            .where(Action.run_id == prior.id, Action.status == "PENDING")
            .values(status="CANCELLED", decided_at=_now())
        )
    info = model_info()
    trimmed = content[: s.max_message_chars]
    run = Run(
        organization_id=a.organization_id,
        user_id=a.user_id,
        conversation_id=conv.id,
        request_id=caller.request_id,
        kind="AGENT",
        status="RUNNING",
        llm_provider=str(info["provider"]),
        llm_model=str(info["model"]),
    )
    db.add(
        Message(
            conversation_id=conv.id,
            organization_id=a.organization_id,
            role="user",
            content=trimmed,
            data={},
            run_id=run.id,
        )
    )
    if not conv.title:
        conv.title = trimmed[:80]
    conv.updated_at = _now()
    db.add(run)
    db.commit()
    return run, prior_intent, trimmed


def _finalize_run(
    db: Session, caller: Caller, run: Run, values: dict[str, Any], started: float
) -> Message:
    s = get_settings()
    msg = _apply(db, run, values)
    RUNS.labels(kind=run.kind.lower(), status=run.status.lower()).inc()
    RUN_DURATION.labels(kind=run.kind.lower()).observe(time.monotonic() - started)
    if run.status == "AWAITING_CONFIRMATION":
        db.add(
            Action(
                run_id=run.id,
                organization_id=caller.access.organization_id,
                user_id=caller.access.user_id,
                proposal=values["proposal"],
                proposal_hash=values["proposal_hash"],
                expires_at=_now() + timedelta(minutes=s.proposal_ttl_minutes),
            )
        )
    db.commit()
    return msg


def post_message(db: Session, caller: Caller, conv: Conversation, content: str) -> Run:
    run, prior_intent, trimmed = _start_run(db, caller, conv, content)
    graph = planner.compiled()
    started = time.monotonic()
    try:
        graph.invoke(
            {
                "message": trimmed,
                "now": planner.now_iso(),
                "prior_intent": prior_intent,
            },
            _config(run),
            context=_ctx(db, caller, run),
        )
        values = graph.get_state(_config(run)).values
    except LLMBusy as exc:
        db.rollback()
        _finalize_run(
            db,
            caller,
            run,
            {
                "status": "FAILED",
                "error_code": exc.code,
                "error": str(exc)[:500],
                "reply": str(exc),
            },
            started,
        )
        raise ServiceUnavailable(str(exc), code=exc.code) from None
    except Exception as exc:  # never leave a run RUNNING forever
        db.rollback()
        values = {
            "status": "FAILED",
            "error_code": "internal_error",
            "error": type(exc).__name__,
            "reply": "Something went wrong while handling this request.",
        }
    _finalize_run(db, caller, run, values, started)
    return run


def stream_message(
    db: Session, caller: Caller, conv: Conversation, content: str
) -> Iterator[tuple[str, dict[str, Any]]]:
    """Stream honest stage events and (when supported) live RAG tokens for one message."""
    run, prior_intent, trimmed = _start_run(db, caller, conv, content)
    started = time.monotonic()
    a = caller.access
    now_iso = planner.now_iso()
    now_local = datetime.fromisoformat(now_iso).astimezone(ZoneInfo(a.timezone))

    yield ("status", {"status": "CLASSIFYING"})
    try:
        it = intents.extract(trimmed, now=now_local, timezone=a.timezone, prior=prior_intent)
    except LLMBusy as exc:
        db.rollback()
        _finalize_run(
            db,
            caller,
            run,
            {
                "status": "FAILED",
                "error_code": exc.code,
                "error": str(exc)[:500],
                "reply": str(exc),
            },
            started,
        )
        yield ("error", {"code": exc.code, "status": 503, "message": str(exc)})
        return
    except LLMError as exc:
        msg = _finalize_run(
            db,
            caller,
            run,
            {
                "status": "FAILED",
                "error_code": exc.code,
                "error": str(exc)[:500],
                "reply": str(exc),
            },
            started,
        )
        yield (
            "done",
            {
                "streaming_mode": "buffered",
                "message": msg,
                "run": run_view(db, run, with_trace=False),
            },
        )
        return

    if it.intent == "question" and not it.question:
        it.question = trimmed

    if it.intent == "question":
        streamed_deltas = False
        streaming_mode = "token_stream" if supports_streaming() else "buffered"
        ttft_ms: float | None = None
        ans_data: dict[str, Any] | None = None
        try:
            for ev, payload in rag.stream_answer(db, a, it.question or trimmed):
                if ev == "status":
                    yield ("status", payload)
                elif ev == "delta":
                    streamed_deltas = True
                    if "ttft_ms" in payload and ttft_ms is None:
                        ttft_ms = float(payload["ttft_ms"])
                    yield ("delta", payload)
                elif ev == "result":
                    ans_data = payload
                    streaming_mode = str(payload.get("streaming_mode") or streaming_mode)
                    if payload.get("ttft_ms") is not None:
                        ttft_ms = float(payload["ttft_ms"])
        except LLMBusy as exc:
            db.rollback()
            _finalize_run(
                db,
                caller,
                run,
                {
                    "status": "FAILED",
                    "intent": it.model_dump(),
                    "error_code": exc.code,
                    "error": str(exc)[:500],
                    "reply": str(exc),
                },
                started,
            )
            yield ("error", {"code": exc.code, "status": 503, "message": str(exc)})
            return
        except (LLMError, EmbeddingError) as exc:
            values: dict[str, Any] = {
                "status": "FAILED",
                "intent": it.model_dump(),
                "error_code": getattr(exc, "code", "embedding_error"),
                "error": str(exc)[:500],
                "reply": str(exc),
            }
            msg = _finalize_run(db, caller, run, values, started)
            yield (
                "done",
                {
                    "streaming_mode": "buffered",
                    "message": msg,
                    "run": run_view(db, run, with_trace=False),
                },
            )
            return

        if ans_data is None:
            raise RuntimeError("RAG stream ended without a final answer payload")
        values = {
            "status": "ANSWERED",
            "intent": it.model_dump(),
            "reply": ans_data["answer"],
            "data": ans_data,
        }
        msg = _finalize_run(db, caller, run, values, started)
        # Emit buffered chunks only when live token streaming did not emit them (or on abstention).
        if msg.content and (not streamed_deltas or ans_data.get("abstained")):
            text = msg.content
            step = 120
            for i in range(0, len(text), step):
                yield ("delta", {"text": text[i : i + step]})
        done_payload: dict[str, Any] = {
            "streaming_mode": streaming_mode,
            "message": msg,
            "run": run_view(db, run, with_trace=False),
        }
        if ttft_ms is not None:
            done_payload["ttft_ms"] = ttft_ms
        yield ("done", done_payload)
        return

    # Tool-using intents (find_room / plan_event): structured planner (buffered).
    yield ("status", {"status": "PLANNING", "streaming_mode": "buffered"})
    graph = planner.compiled()
    try:
        graph.invoke(
            {
                "message": trimmed,
                "now": now_iso,
                "prior_intent": prior_intent,
                "intent": it.model_dump(),
            },
            _config(run),
            context=_ctx(db, caller, run),
        )
        values = graph.get_state(_config(run)).values
    except LLMBusy as exc:
        db.rollback()
        _finalize_run(
            db,
            caller,
            run,
            {
                "status": "FAILED",
                "intent": it.model_dump(),
                "error_code": exc.code,
                "error": str(exc)[:500],
                "reply": str(exc),
            },
            started,
        )
        yield ("error", {"code": exc.code, "status": 503, "message": str(exc)})
        return
    except Exception as exc:
        db.rollback()
        values = {
            "status": "FAILED",
            "intent": it.model_dump(),
            "error_code": "internal_error",
            "error": type(exc).__name__,
            "reply": "Something went wrong while handling this request.",
        }
    msg = _finalize_run(db, caller, run, values, started)
    if msg.content:
        text = msg.content
        step = 120
        for i in range(0, len(text), step):
            yield ("delta", {"text": text[i : i + step]})
    yield (
        "done",
        {
            "streaming_mode": "buffered",
            "message": msg,
            "run": run_view(db, run, with_trace=False),
        },
    )


def _action(db: Session, caller: Caller, action_id: uuid.UUID) -> Action:
    act = db.get(Action, action_id)
    if (
        act is None
        or act.organization_id != caller.access.organization_id
        or act.user_id != caller.access.user_id
    ):
        # Only the initiating user can decide; others see nothing.
        raise NotFound("Action not found")
    return act


def confirm(db: Session, caller: Caller, action_id: uuid.UUID, proposal_hash: str) -> Run:
    expire_due(db)
    act = _action(db, caller, action_id)
    run = db.get(Run, act.run_id)
    if run is None:
        raise NotFound("Run not found")
    if (
        act.status == "CONFIRMED"
        and run.status == "EXECUTING"
        and act.proposal_hash == proposal_hash
    ):
        return _resume(db, caller, act, run)
    if act.proposal_hash != proposal_hash:
        raise Conflict(
            "The proposal changed; review the current proposal and confirm it",
            code="proposal_mismatch",
        )
    now = _now()
    won = db.scalar(
        update(Action)
        .where(
            Action.id == act.id,
            Action.status == "PENDING",
            Action.expires_at > now,
            Action.user_id == caller.access.user_id,
            Action.proposal_hash == proposal_hash,
        )
        .values(status="CONFIRMED", decided_at=now)
        .returning(Action.id)
    )
    if won is None:
        db.rollback()
        db.refresh(act)
        if act.status == "EXPIRED" or act.expires_at <= now:
            raise Conflict(
                "The proposal expired; ask again for a fresh plan", code="proposal_expired"
            )
        raise Conflict(f"The proposal is already {act.status.lower()}", code="action_not_pending")
    run.status, run.updated_at = "EXECUTING", now
    db.commit()
    resume = {"approved": True, "proposal_hash": proposal_hash, "action_id": str(act.id)}
    return _execute(db, caller, act, run, Command(resume=resume))


def resume(db: Session, caller: Caller, action_id: uuid.UUID) -> Run:
    """Continue a confirmed execution that was interrupted."""
    expire_due(db)
    act = _action(db, caller, action_id)
    run = db.get(Run, act.run_id)
    if run is None or act.status != "CONFIRMED" or run.status != "EXECUTING":
        raise Conflict("There is no interrupted execution to resume", code="invalid_state")
    return _resume(db, caller, act, run)


def is_resumable(run: Run) -> bool:
    return run.status == "EXECUTING" and (
        run.error_code is not None or run.updated_at < _now() - STALE_EXECUTION
    )


def _resume(db: Session, caller: Caller, act: Action, run: Run) -> Run:
    now = _now()
    # Atomic claim: only an execution that reported a failure or went quiet.
    claimed = db.scalar(
        update(Run)
        .where(
            Run.id == run.id,
            Run.status == "EXECUTING",
            or_(Run.error_code.is_not(None), Run.updated_at < now - STALE_EXECUTION),
        )
        .values(updated_at=now, error_code=None, error=None)
        .returning(Run.id)
    )
    if claimed is None:
        db.rollback()
        raise Conflict("Execution is already in progress", code="execution_in_progress")
    db.commit()
    db.refresh(run)
    snap = planner.compiled().get_state(_config(run))
    graph_input: Any = None
    if "confirm" in snap.next:
        graph_input = Command(
            resume={"approved": True, "proposal_hash": act.proposal_hash, "action_id": str(act.id)}
        )
    return _execute(db, caller, act, run, graph_input)


def _execute(db: Session, caller: Caller, act: Action, run: Run, graph_input) -> Run:
    started = time.monotonic()

    def failed():
        db.rollback()
        RUNS.labels(kind=run.kind.lower(), status="error").inc()
        RUN_DURATION.labels(kind=run.kind.lower()).observe(time.monotonic() - started)

    try:
        planner.compiled().invoke(graph_input, _config(run), context=_ctx(db, caller, run))
    except planner.OutcomeUnknown as exc:
        failed()
        reply = (
            f"The platform did not answer during {exc.step}, so it is not known whether "
            "that happened. "
        )
        if exc.done:
            reply += f"Already completed: {planner.describe_steps(exc.done)}. "
        reply += "Retry to check and continue; retrying does not create duplicates."
        _suspend(db, act, run, "outcome_unknown", reply)
        return run
    except Exception:
        failed()
        _suspend(
            db,
            act,
            run,
            "execution_interrupted",
            "Execution was interrupted; some steps may have been done. "
            "Retry to continue without creating duplicates.",
        )
        raise
    return _finish(db, act, run, started=started)


def _suspend(db: Session, act: Action, run: Run, code: str, reply: str) -> None:
    """Leave the run EXECUTING and resumable, and say what is known."""
    db.refresh(act)
    run.error_code, run.error, run.updated_at = code, reply[:500], _now()
    run.result = {**(run.result or {}), "results": (act.results or {}).get("steps", [])}
    db.add(
        Message(
            conversation_id=run.conversation_id,
            organization_id=run.organization_id,
            role="assistant",
            content=reply,
            data={"run_id": str(run.id), "status": run.status},
            run_id=run.id,
        )
    )
    db.commit()


def _finish(db: Session, act: Action, run: Run, *, started: float) -> Run:
    values = planner.compiled().get_state(_config(run)).values
    _apply(db, run, values)
    db.refresh(act)
    act.status = "EXECUTED" if run.status == "DONE" else "FAILED"
    act.results = {
        "steps": values.get("results", []),
        **({"verification": values["verification"]} if "verification" in values else {}),
    }
    db.commit()
    RUNS.labels(kind=run.kind.lower(), status=run.status.lower()).inc()
    RUN_DURATION.labels(kind=run.kind.lower()).observe(time.monotonic() - started)
    return run


def reject(db: Session, caller: Caller, action_id: uuid.UUID) -> Run:
    expire_due(db)
    act = _action(db, caller, action_id)
    now = _now()
    won = db.scalar(
        update(Action)
        .where(
            Action.id == act.id,
            Action.status == "PENDING",
            Action.expires_at > now,
            Action.user_id == caller.access.user_id,
        )
        .values(status="REJECTED", decided_at=now)
        .returning(Action.id)
    )
    if won is None:
        db.rollback()
        db.refresh(act)
        if act.status == "EXPIRED" or act.expires_at <= now:
            raise Conflict(
                "The proposal expired; ask again for a fresh plan", code="proposal_expired"
            )
        raise Conflict(f"The proposal is already {act.status.lower()}", code="action_not_pending")
    run = db.get(Run, act.run_id)
    if run is None:
        raise NotFound("Run not found")
    db.commit()
    started = time.monotonic()
    try:
        planner.compiled().invoke(
            Command(resume={"approved": False}), _config(run), context=_ctx(db, caller, run)
        )
        values = planner.compiled().get_state(_config(run)).values
    except Exception as exc:
        db.rollback()
        values = {
            "status": "REJECTED",
            "error_code": "internal_error",
            "error": type(exc).__name__,
            "reply": "Rejected. Nothing was created.",
        }
    _apply(db, run, values)
    db.commit()
    RUNS.labels(kind=run.kind.lower(), status=run.status.lower()).inc()
    RUN_DURATION.labels(kind=run.kind.lower()).observe(time.monotonic() - started)
    return run


def cancel(db: Session, caller: Caller, run_id: uuid.UUID) -> Run:
    run = own_run(db, caller, run_id)
    if run.status not in ("NEEDS_INPUT", "AWAITING_CONFIRMATION"):
        raise Conflict(f"A run in status {run.status} cannot be cancelled", code="invalid_state")
    now = _now()
    run.status, run.finished_at, run.updated_at = "CANCELLED", now, now
    db.execute(
        update(Action)
        .where(Action.run_id == run.id, Action.status == "PENDING")
        .values(status="CANCELLED", decided_at=now)
    )
    db.commit()
    return run


def run_view(db: Session, run: Run, *, with_trace: bool = True) -> dict:
    act = db.scalars(select(Action).where(Action.run_id == run.id)).first()
    view = {
        "id": run.id,
        "conversation_id": run.conversation_id,
        "kind": run.kind,
        "status": run.status,
        "intent": run.intent,
        "result": run.result,
        "error_code": run.error_code,
        "error": run.error,
        "request_id": run.request_id,
        "model": {
            "provider": run.llm_provider,
            "model": run.llm_model,
            "test_implementation": run.llm_provider == "fake",
        },
        "created_at": run.created_at,
        "finished_at": run.finished_at,
        "action": None
        if act is None
        else {
            "id": act.id,
            "status": act.status,
            "proposal": act.proposal,
            "proposal_hash": act.proposal_hash,
            "expires_at": act.expires_at,
            "decided_at": act.decided_at,
            "results": act.results,
            "resumable": is_resumable(run),
        },
    }
    if with_trace:
        view["tool_calls"] = [
            {
                "tool": t.tool,
                "side_effect": t.side_effect,
                "status": t.status,
                "args": t.args,
                "result_summary": t.result_summary,
                "error": t.error,
                "duration_ms": t.duration_ms,
                "at": t.created_at,
            }
            for t in db.scalars(
                select(ToolCall).where(ToolCall.run_id == run.id).order_by(ToolCall.created_at)
            )
        ]
    return view
