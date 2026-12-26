"""Conversation and run orchestration around the LangGraph planner.

Postgres holds two views of a run: LangGraph's checkpoint (the resumable state)
and the ai.runs/ai.actions rows (what the API shows, and the confirmation gate).
A confirmation is accepted only through an atomic PENDING -> CONFIRMED update
that also checks owner, expiry and the exact proposal hash.
"""

import logging
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from langgraph.types import Command
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app import rag
from app.agents import intent as intents
from app.agents import module_tools
from app.config import get_settings
from app.db import get_sessionmaker
from app.errors import Conflict, NotFound, ServiceUnavailable, Unprocessable
from app.graphs import planner
from app.models import Action, Conversation, Message, Run, ToolCall
from app.observability import RUN_DURATION, RUNS
from app.providers.embeddings import EmbeddingError
from app.providers.llm import LLMBusy, LLMError, model_info, supports_streaming
from app.security.access import Caller
from app.tools.catalog import ToolContext

logger = logging.getLogger(__name__)

# Proposals that only the signed Telegram ledger may decide (telegram_rsvp_decisions).
TELEGRAM_KINDS = frozenset({"telegram_private_rsvp_v1", "telegram_own_booking_cancel_v1"})
STALE_EXECUTION = timedelta(minutes=2)
STALE_RUNNING = timedelta(minutes=15)
RUNNING_HEARTBEAT_INTERVAL = 60.0
ABANDONED_EXECUTION = timedelta(hours=24)


@contextmanager
def _keep_run_alive(run_id: uuid.UUID) -> Iterator[None]:
    """Refresh updated_at while a run is actively executing so expire_due never reaps it."""
    stop = threading.Event()

    def _beat() -> None:
        while not stop.wait(RUNNING_HEARTBEAT_INTERVAL):
            try:
                with get_sessionmaker()() as hb:
                    hb.execute(
                        update(Run)
                        .where(Run.id == run_id, Run.status == "RUNNING")
                        .values(updated_at=_now())
                    )
                    hb.commit()
            except Exception:
                logger.debug("Run heartbeat update failed", exc_info=True)

    thread = threading.Thread(target=_beat, name=f"run-heartbeat-{run_id.hex[:8]}", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=2.0)


def _now() -> datetime:
    return datetime.now(UTC)


def _config(run: Run) -> dict:
    return {"configurable": {"thread_id": str(run.id)}}


def _ctx(db: Session, caller: Caller, run: Run) -> planner.Ctx:
    tools = ToolContext(
        access=caller.access,
        platform=caller.platform,
        run_id=run.id,
        sessions=get_sessionmaker(),
        db=db,
    )
    tools.dynamic_tools = module_tools.discover(tools)
    return planner.Ctx(tools=tools)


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
    """Close runs left behind by a stopped process, saying what had already been done."""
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
    interrupted = db.scalars(
        select(Run)
        .where(Run.status == "RUNNING", Run.updated_at < now - STALE_RUNNING)
        .with_for_update(skip_locked=True)
    ).all()
    for run in interrupted:
        reply = "This run was interrupted before it finished. Try asking again."
        run.status, run.finished_at, run.updated_at = "FAILED", now, now
        run.error_code, run.error = "run_interrupted", reply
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


def _withdraw(db: Session, run: Run) -> bool:
    """Close a run that waits for the person. False if its proposal was decided meanwhile:
    `run` may have been read before that, so the action row settles it."""
    now = _now()
    if run.status == "AWAITING_CONFIRMATION":
        withdrawn = db.scalar(
            update(Action)
            .where(Action.run_id == run.id, Action.status == "PENDING")
            .values(status="CANCELLED", decided_at=now)
            .returning(Action.id)
        )
        if withdrawn is None:
            return False
    run.status, run.finished_at, run.updated_at = "CANCELLED", now, now
    return True


def _supersede(db: Session, conv: Conversation) -> dict[str, Any] | None:
    """A new message replaces an open question or an unconfirmed proposal; its intent is
    what the message may add to."""
    prior = db.scalars(
        select(Run).where(Run.conversation_id == conv.id).order_by(Run.created_at.desc()).limit(1)
    ).first()
    if prior is None or prior.status not in ("NEEDS_INPUT", "AWAITING_CONFIRMATION"):
        return None
    if (prior.intent or {}).get("channel") in TELEGRAM_KINDS:
        return None
    return prior.intent if _withdraw(db, prior) else None


def _start_run(
    db: Session, caller: Caller, conv: Conversation, content: str
) -> tuple[Run, dict[str, Any] | None, str]:
    s = get_settings()
    content = content.strip()
    if not content:
        raise Unprocessable("Message is empty")
    a = caller.access
    prior_intent = _supersede(db, conv)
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
    db.add(run)
    db.flush()  # gives the run the id that its messages refer to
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
    db.commit()
    return run, prior_intent, trimmed


def _finalize_run(
    db: Session, caller: Caller, run: Run, values: dict[str, Any], started: float
) -> Message:
    s = get_settings()
    current = db.scalars(
        select(Run)
        .where(Run.id == run.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()
    if current is None or current.status != "RUNNING":
        db.rollback()
        if current is not None and current in db:
            db.refresh(current)
        existing = db.scalars(
            select(Message)
            .where(Message.run_id == run.id, Message.role == "assistant")
            .order_by(Message.created_at.desc())
            .limit(1)
        ).first()
        if existing is not None:
            return existing
        return Message(
            conversation_id=run.conversation_id,
            organization_id=run.organization_id,
            role="assistant",
            content=run.error or "This run was interrupted before it finished.",
            data={"run_id": str(run.id), "status": run.status},
            run_id=run.id,
        )
    msg = _apply(db, current, values)
    RUNS.labels(kind=current.kind.lower(), status=current.status.lower()).inc()
    RUN_DURATION.labels(kind=current.kind.lower()).observe(time.monotonic() - started)
    if current.status == "AWAITING_CONFIRMATION":
        db.add(
            Action(
                run_id=current.id,
                organization_id=caller.access.organization_id,
                user_id=caller.access.user_id,
                proposal=values["proposal"],
                proposal_hash=values["proposal_hash"],
                expires_at=_now() + timedelta(minutes=s.proposal_ttl_minutes),
            )
        )
    db.commit()
    return msg


def _failure(exc: Exception, intent: dict[str, Any] | None = None) -> dict[str, Any]:
    """The state of a run that the model or the embeddings could not finish."""
    values = {
        "status": "FAILED",
        "error_code": getattr(exc, "code", "embedding_error"),
        "error": str(exc)[:500],
        "reply": str(exc),
    }
    return values if intent is None else {**values, "intent": intent}


def _internal_failure(exc: Exception, intent: dict[str, Any] | None = None) -> dict[str, Any]:
    logger.exception("A run failed unexpectedly", exc_info=exc)
    values = {
        "status": "FAILED",
        "error_code": "internal_error",
        "error": type(exc).__name__,
        "reply": "Something went wrong while handling this request.",
    }
    return values if intent is None else {**values, "intent": intent}


def _run_graph(
    db: Session, caller: Caller, run: Run, state: planner.State, ctx: planner.Ctx, started: float
) -> dict[str, Any]:
    """Run the planner to its end or to the confirmation. Never leaves a run RUNNING:
    a busy model closes the run and raises, everything else becomes a failed state."""
    graph = planner.compiled()
    form = state.get("intent")
    try:
        graph.invoke(state, _config(run), context=ctx)
        return graph.get_state(_config(run)).values
    except LLMBusy as exc:
        db.rollback()
        _finalize_run(db, caller, run, _failure(exc, form), started)
        raise
    except Exception as exc:
        db.rollback()
        return _internal_failure(exc, form)


def post_message(db: Session, caller: Caller, conv: Conversation, content: str) -> Run:
    run, prior_intent, trimmed = _start_run(db, caller, conv, content)
    started = time.monotonic()
    state: planner.State = {
        "message": trimmed,
        "now": planner.now_iso(),
        "prior_intent": prior_intent,
    }
    with _keep_run_alive(run.id):
        try:
            values = _run_graph(db, caller, run, state, _ctx(db, caller, run), started)
        except LLMBusy as exc:
            raise ServiceUnavailable(str(exc), code=exc.code) from None
    _finalize_run(db, caller, run, values, started)
    return run


Event = tuple[str, dict[str, Any]]
DELTA_CHARS = 120


def _busy(exc: LLMBusy) -> Event:
    return "error", {"code": exc.code, "status": 503, "message": str(exc)}


def _done(db: Session, run: Run, msg: Message, mode: str = "buffered") -> Event:
    view = run_view(db, run, with_trace=False)
    return "done", {"streaming_mode": mode, "message": msg, "run": view}


def _deltas(msg: Message) -> Iterator[Event]:
    """A finished text, sent in parts."""
    text = msg.content or ""
    for i in range(0, len(text), DELTA_CHARS):
        yield "delta", {"text": text[i : i + DELTA_CHARS]}


def stream_message(
    db: Session, caller: Caller, conv: Conversation, content: str
) -> Iterator[Event]:
    """Stream honest stage events and (when supported) live RAG tokens for one message."""
    run, prior_intent, trimmed = _start_run(db, caller, conv, content)
    started = time.monotonic()
    try:
        with _keep_run_alive(run.id):
            yield from _stream_run(db, caller, run, prior_intent, trimmed, started)
    except Exception as exc:
        db.rollback()
        if run.status != "RUNNING":
            raise
        values = _internal_failure(exc, run.intent)
        yield _done(db, run, _finalize_run(db, caller, run, values, started))


def _stream_run(
    db: Session,
    caller: Caller,
    run: Run,
    prior_intent: dict[str, Any] | None,
    trimmed: str,
    started: float,
) -> Iterator[Event]:
    now_iso = planner.now_iso()
    ctx = _ctx(db, caller, run)

    yield "status", {"status": "CLASSIFYING"}
    try:
        form = planner.classify(ctx.tools, trimmed, now_iso, prior_intent)
    except LLMBusy as exc:
        db.rollback()
        _finalize_run(db, caller, run, _failure(exc), started)
        yield _busy(exc)
        return
    except LLMError as exc:
        yield _done(db, run, _finalize_run(db, caller, run, _failure(exc), started))
        return

    if form["intent"] == "question":
        it = intents.Intent.model_validate(form)
        it.question = it.question or trimmed
        yield from _stream_answer(db, caller, run, it, started)
        return

    # Tool-using intents (a room, an event, a module's tool): structured planner (buffered).
    yield "status", {"status": "PLANNING", "streaming_mode": "buffered"}
    state: planner.State = {
        "message": trimmed,
        "now": now_iso,
        "prior_intent": prior_intent,
        "intent": form,
    }
    try:
        values = _run_graph(db, caller, run, state, ctx, started)
    except LLMBusy as exc:
        yield _busy(exc)
        return
    msg = _finalize_run(db, caller, run, values, started)
    yield from _deltas(msg)
    yield _done(db, run, msg)


def _stream_answer(
    db: Session, caller: Caller, run: Run, it: intents.Intent, started: float
) -> Iterator[Event]:
    """An answer from the documents. The streamed text is provisional; "done" carries the
    checked answer that replaces it."""
    ttft_ms: float | None = None
    answer: dict[str, Any] | None = None
    try:
        for event, payload in rag.stream_answer(db, caller.access, it.question or ""):
            if ttft_ms is None and payload.get("ttft_ms") is not None:
                ttft_ms = float(payload["ttft_ms"])
            if event == "result":
                answer = payload
            else:
                yield event, payload
    except LLMBusy as exc:
        db.rollback()
        _finalize_run(db, caller, run, _failure(exc, it.model_dump()), started)
        yield _busy(exc)
        return
    except (LLMError, EmbeddingError) as exc:
        msg = _finalize_run(db, caller, run, _failure(exc, it.model_dump()), started)
        yield _done(db, run, msg)
        return

    if answer is None:
        raise RuntimeError("RAG stream ended without a final answer payload")
    values = {
        "status": "ANSWERED",
        "intent": it.model_dump(),
        "reply": answer["answer"],
        "data": answer,
    }
    msg = _finalize_run(db, caller, run, values, started)
    mode = str(
        answer.get("streaming_mode") or ("token_stream" if supports_streaming() else "buffered")
    )
    if mode == "buffered":
        yield from _deltas(msg)
    event, done = _done(db, run, msg, mode)
    yield event, done if ttft_ms is None else {**done, "ttft_ms": ttft_ms}


def claim_pending_decision(
    db: Session,
    act: Action,
    user_id: uuid.UUID,
    proposal_hash: str,
    now: datetime,
    *,
    confirm: bool,
) -> uuid.UUID | None:
    """Atomic owner-, organization-, expiry- and exact argument-bound decision gate."""
    return db.scalar(
        update(Action)
        .where(
            Action.id == act.id,
            Action.status == "PENDING",
            Action.organization_id == act.organization_id,
            Action.user_id == user_id,
            Action.expires_at > now,
            Action.proposal_hash == proposal_hash,
        )
        .values(status="CONFIRMED" if confirm else "REJECTED", decided_at=now)
        .returning(Action.id)
    )


def _action(db: Session, caller: Caller, action_id: uuid.UUID) -> Action:
    act = db.get(Action, action_id)
    if (
        act is None
        or act.proposal.get("kind") in TELEGRAM_KINDS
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
    won = claim_pending_decision(db, act, caller.access.user_id, proposal_hash, now, confirm=True)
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
    won = claim_pending_decision(
        db, act, caller.access.user_id, act.proposal_hash, now, confirm=False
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
    run.status, run.updated_at, run.finished_at = "REJECTED", now, now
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
    if run.status not in ("NEEDS_INPUT", "AWAITING_CONFIRMATION") or not _withdraw(db, run):
        db.rollback()
        db.refresh(run)
        raise Conflict(f"A run in status {run.status} cannot be cancelled", code="invalid_state")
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
