"""The workplace agent as a LangGraph state machine.

    understand ─┬─ question ──> answer ─────────────────────────────> END
                ├─ find_room ─> find_rooms ─────────────────────────> END
                └─ plan_event > plan ─┬─ blocked/needs input ───────> END
                                      └─ proposal > confirm (interrupt: human)
                                                     ├─ rejected ───> END
                                                     └─ approved ───> execute > END

Only `understand` calls the language model (to fill the intent form) and
`answer` (for grounded text). Everything that decides or changes something is
deterministic code calling allowlisted tools with the person's own session.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any, TypedDict
from zoneinfo import ZoneInfo

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import interrupt

from app import rag
from app.agents import intent as intents
from app.agents import proposal as proposals
from app.errors import Forbidden
from app.platform.client import PlatformError, idempotency_key
from app.providers.embeddings import EmbeddingError
from app.providers.llm import LLMError
from app.tools import catalog
from app.tools.catalog import ToolContext


class State(TypedDict, total=False):
    message: str
    now: str
    prior_intent: dict | None
    intent: dict
    status: str
    reply: str
    data: dict
    proposal: dict
    proposal_hash: str
    action_id: str
    results: list[dict]
    error_code: str
    error: str


@dataclass
class Ctx:
    tools: ToolContext


def _fail(code: str, message: str) -> State:
    return {"status": "FAILED", "error_code": code, "error": message[:500], "reply": message}


# ---------------------------------------------------------------------------- nodes


def understand(state: State, runtime: Runtime[Ctx]) -> State:
    access = runtime.context.tools.access
    now = datetime.fromisoformat(state["now"]).astimezone(ZoneInfo(access.timezone))
    try:
        it = intents.extract(
            state["message"], now=now, timezone=access.timezone, prior=state.get("prior_intent")
        )
    except LLMError as exc:
        return _fail(exc.code, str(exc))
    if it.intent == "question" and not it.question:
        it.question = state["message"]
    if it.intent != "question" and not runtime.context.tools.access.has("ai.use_tools"):
        return {
            "intent": it.model_dump(),
            **_fail(
                "permission_denied",
                "You may not use the AI agent's tools "
                "(permission ai.use_tools). You can still ask questions.",
            ),
        }
    return {"intent": it.model_dump()}


def answer(state: State, runtime: Runtime[Ctx]) -> State:
    t = runtime.context.tools
    try:
        out = rag.answer(t.db, t.access, state["intent"]["question"] or state["message"])
    except (LLMError, EmbeddingError) as exc:
        return _fail(getattr(exc, "code", "embedding_error"), str(exc))
    return {"status": "ANSWERED", "reply": out["answer"], "data": out}


def _ask(it: intents.Intent, missing: list[str]) -> State:
    qs = [intents.QUESTIONS[k] for k in missing]
    return {
        "status": "NEEDS_INPUT",
        "intent": it.model_dump(),
        "reply": " ".join(qs),
        "data": {"missing": missing, "questions": qs},
    }


def find_rooms(state: State, runtime: Runtime[Ctx]) -> State:
    t = runtime.context.tools
    it = intents.Intent.model_validate(state["intent"])
    if missing := intents.missing(it):
        return _ask(it, missing)
    start, end = proposals.period(it, t.access.timezone, 60)
    try:
        rows = catalog.call(
            t,
            "find_available_rooms",
            starts_at=start.isoformat(),
            ends_at=end.isoformat(),
            min_capacity=it.attendees,
        )
    except PlatformError as exc:
        return _fail(exc.code, f"The platform refused the room search: {exc.message}")
    free = [r["resource"] for r in rows if r["available"] and r["resource"]["status"] == "ACTIVE"]
    if free:
        listing = ", ".join(f"{r['name']} ({r['capacity'] or '?'} seats)" for r in free)
        reply = f"Free {start:%Y-%m-%d %H:%M}-{end:%H:%M}: {listing}."
    else:
        reply = f"No room is free {start:%Y-%m-%d %H:%M}-{end:%H:%M}."
    return {
        "status": "ANSWERED",
        "reply": reply,
        "data": {
            "rooms": [{"id": r["id"], "name": r["name"], "capacity": r["capacity"]} for r in free],
            "starts_at": start.isoformat(),
            "ends_at": end.isoformat(),
        },
    }


def plan(state: State, runtime: Runtime[Ctx]) -> State:
    t = runtime.context.tools
    a = t.access
    it = intents.Intent.model_validate(state["intent"])
    if missing := intents.missing(it):
        return _ask(it, missing)
    for perm in ("events.create", "bookings.create"):
        if not a.has(perm):
            return _fail(
                "permission_denied",
                f"You may not do this yourself (missing "
                f"permission {perm}); the agent cannot do it for you.",
            )
    now = datetime.fromisoformat(state["now"])
    try:
        templates = catalog.call(t, "list_event_templates")
        template = proposals.pick_template(templates)
        default_minutes = template["default_duration_minutes"] if template else 120
        start, end = proposals.period(it, a.timezone, default_minutes)
        rooms = catalog.call(
            t, "find_available_rooms", starts_at=start.isoformat(), ends_at=end.isoformat()
        )
        vendors, menus = [], {}
        if it.food and a.has("food.create_session"):
            vendors = catalog.call(t, "get_food_vendors")
            for v in vendors:
                if v["status"] == "ACTIVE" and v["currency"] == a.currency:
                    menus[v["id"]] = catalog.call(t, "get_vendor_menu", vendor_id=v["id"])
        categories = []
        if (it.food or it.budget is not None) and a.has("finance.create_request"):
            categories = catalog.call(t, "list_finance_categories")
        mine = catalog.call(
            t,
            "list_my_events",
            starts_from=(start - timedelta(hours=12)).isoformat(),
            starts_to=end.isoformat(),
        )["items"]
    except PlatformError as exc:
        return _fail(exc.code, f"The platform refused a lookup: {exc.message}")
    try:
        policy_refs = catalog.call(
            t, "search_company_policies", query="team building event approval budget food rules"
        )
    except (EmbeddingError, LLMError):
        policy_refs = []
    out = proposals.build(
        intent=it,
        message=state["message"],
        now=now,
        tz=a.timezone,
        currency=a.currency,
        department_id=str(a.department_id) if a.department_id else None,
        template=template,
        rooms=rooms,
        vendors=vendors,
        menus=menus,
        categories=categories,
        my_events=mine,
        policy_refs=policy_refs,
        can_finance=a.has("finance.create_request"),
        can_food=a.has("food.create_session"),
    )
    if out.proposal is None:
        status = "FAILED" if out.problem_code == "permission_denied" else "NEEDS_INPUT"
        return {
            "status": status,
            "intent": it.model_dump(),
            "reply": " ".join(out.questions),
            "error_code": out.problem_code,
            "data": {"problem": out.problem_code, "questions": out.questions},
        }
    return {
        "status": "AWAITING_CONFIRMATION",
        "intent": it.model_dump(),
        "proposal": out.proposal,
        "proposal_hash": proposals.proposal_hash(out.proposal),
        "reply": proposals.describe(out.proposal),
    }


def confirm(state: State) -> State:
    decision: dict[str, Any] = interrupt({"proposal_hash": state["proposal_hash"]})
    if not decision.get("approved"):
        return {"status": "REJECTED", "reply": "Rejected. Nothing was created."}
    if decision.get("proposal_hash") != state["proposal_hash"]:
        return _fail("proposal_mismatch", "The confirmation does not match this proposal.")
    return {"status": "EXECUTING", "action_id": decision["action_id"]}


def execute(state: State, runtime: Runtime[Ctx]) -> State:
    t = runtime.context.tools
    p = state["proposal"]
    action_id = state["action_id"]
    results: list[dict] = []

    def step(name: str, fn, *, already=None):
        """Run one tool. `already` = (read_fn, statuses): on a 409 from a retried
        transition, read the object and accept it if it is already past the step."""
        try:
            out = fn()
        except (PlatformError, Forbidden) as exc:
            if already and isinstance(exc, PlatformError) and exc.status == 409:
                cur = already[0]()
                if cur.get("status") in already[1]:
                    results.append(
                        {
                            "step": name,
                            "status": "done",
                            "id": cur.get("id"),
                            "platform_status": cur.get("status"),
                            "replayed": True,
                        }
                    )
                    return cur
            code = getattr(exc, "code", "error")
            msg = getattr(exc, "message", str(exc))
            results.append({"step": name, "status": "failed", "code": code, "error": msg})
            raise
        results.append(
            {
                "step": name,
                "status": "done",
                "id": out.get("id"),
                "platform_status": out.get("status"),
            }
        )
        return out

    try:
        # Availability can change while the person reads the proposal.
        rows = catalog.call(
            t, "find_available_rooms", starts_at=p["starts_at"], ends_at=p["ends_at"]
        )
        room_free = any(r["resource"]["id"] == p["room"]["id"] and r["available"] for r in rows)
        if not room_free:
            return {
                "status": "FAILED",
                "error_code": "room_unavailable",
                "results": [
                    {"step": "recheck_availability", "status": "failed", "code": "room_unavailable"}
                ],
                "reply": f"{p['room']['name']} was taken after the proposal was made. "
                "Nothing was created; ask again for a new plan.",
                "error": "room no longer available",
            }
        results.append({"step": "recheck_availability", "status": "done"})
        key = lambda s: idempotency_key(action_id, s)  # noqa: E731
        event = step(
            "create_event_draft",
            lambda: catalog.call(
                t,
                "create_event_draft",
                key=key("event"),
                body={
                    "title": p["title"],
                    "template_id": p["template"]["id"],
                    "capabilities": p["capabilities"],
                    "starts_at": p["starts_at"],
                    "ends_at": p["ends_at"],
                    "timezone": p["timezone"],
                    "capacity": p["attendees"],
                    "visibility": p["visibility"],
                    "department_id": p["department_id"],
                    "description": "Prepared with the OfficeFlow AI agent and confirmed by the "
                    "organizer.",
                },
            ),
        )
        step(
            "prepare_booking_request",
            lambda: catalog.call(
                t,
                "prepare_booking_request",
                key=key("booking"),
                body={
                    "resource_id": p["room"]["id"],
                    "starts_at": p["starts_at"],
                    "ends_at": p["ends_at"],
                    "event_id": event["id"],
                    "purpose": p["title"],
                    "attendee_count": p["attendees"],
                    "timezone": p["timezone"],
                },
            ),
        )
        if p["food"]:
            f = p["food"]
            step(
                "prepare_food_session",
                lambda: catalog.call(
                    t,
                    "prepare_food_session",
                    key=key("food"),
                    body={
                        "title": f"Food: {p['title']}"[:200],
                        "vendor_ids": [f["vendor_id"]],
                        "vendor_policy": "SINGLE",
                        # Company-paid; its cost is already in the expense request below, so
                        # the session carries no finance category (no second request).
                        "funding": "COMPANY",
                        "deadline_at": f["deadline_at"],
                        "delivery_at": p["starts_at"],
                        "event_id": event["id"],
                        "audience": "DEPARTMENT" if p["department_id"] else "ORGANIZATION",
                        "department_id": p["department_id"],
                    },
                ),
            )
        expense = None
        if p["expense"]:
            e = p["expense"]
            expense = step(
                "prepare_expense_request",
                lambda: catalog.call(
                    t,
                    "prepare_expense_request",
                    key=key("expense"),
                    body={
                        "title": f"Event: {p['title']}"[:200],
                        "description": "Estimate prepared by the OfficeFlow AI agent from "
                        "platform menu prices; confirmed by the organizer.",
                        "category_id": e["category_id"],
                        "event_id": event["id"],
                        "estimated_amount_minor": e["estimated_amount_minor"],
                        "expected_on": e["expected_on"],
                    },
                ),
            )
        if p["template"]["requires_approval"]:
            step(
                "submit_event_for_approval",
                lambda: catalog.call(t, "submit_event_for_approval", event_id=event["id"]),
                already=(
                    lambda: catalog.call(t, "get_event_details", event_id=event["id"]),
                    ("PENDING_APPROVAL", "APPROVED", "SCHEDULED"),
                ),
            )
        if expense is not None:
            step(
                "submit_expense_request",
                lambda: catalog.call(t, "submit_expense_request", request_id=expense["id"]),
                already=(
                    lambda: catalog.call(t, "get_expense_request", request_id=expense["id"]),
                    ("PENDING_APPROVAL", "PARTIALLY_APPROVED", "APPROVED"),
                ),
            )
    except (PlatformError, Forbidden) as exc:
        done = [r["step"] for r in results if r["status"] == "done"]
        code = "partial_failure" if len(done) > 1 else getattr(exc, "code", "error")
        msg = getattr(exc, "message", str(exc))
        reply = (
            f"Stopped at a failed step: {msg}. Completed: "
            f"{', '.join(done) or 'nothing'}. Drafts that were created stay as drafts "
            "and can be edited or cancelled in OfficeFlow."
        )
        return {
            "status": "FAILED",
            "results": results,
            "error_code": code,
            "error": msg[:500],
            "reply": reply,
        }
    lines = ["Done. The platform reports:"]
    for r in results[1:]:
        lines.append(f"- {r['step']}: {r.get('platform_status') or 'ok'}")
    if p["template"]["requires_approval"] or p["expense"]:
        lines.append(
            "Approvals are now with the approvers; your confirmation does not replace them."
        )
    return {"status": "DONE", "results": results, "reply": "\n".join(lines)}


# ---------------------------------------------------------------------------- graph


def _route(state: State) -> str:
    if state.get("status") == "FAILED":
        return END
    return {"question": "answer", "find_room": "find_rooms", "plan_event": "plan"}[
        state["intent"]["intent"]
    ]


def _after_plan(state: State) -> str:
    return "confirm" if state.get("status") == "AWAITING_CONFIRMATION" else END


def _after_confirm(state: State) -> str:
    return "execute" if state.get("status") == "EXECUTING" else END


def build_graph() -> StateGraph:
    g = StateGraph(State, context_schema=Ctx)
    g.add_node("understand", understand)
    g.add_node("answer", answer)
    g.add_node("find_rooms", find_rooms)
    g.add_node("plan", plan)
    g.add_node("confirm", confirm)
    g.add_node("execute", execute)
    g.add_edge(START, "understand")
    g.add_conditional_edges("understand", _route, ["answer", "find_rooms", "plan", END])
    g.add_edge("answer", END)
    g.add_edge("find_rooms", END)
    g.add_conditional_edges("plan", _after_plan, ["confirm", END])
    g.add_conditional_edges("confirm", _after_confirm, ["execute", END])
    g.add_edge("execute", END)
    return g


@lru_cache
def compiled():
    from app.checkpoints.saver import get_checkpointer

    return build_graph().compile(checkpointer=get_checkpointer())


def now_iso() -> str:
    return datetime.now(UTC).isoformat()
