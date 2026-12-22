"""The workplace agent as a LangGraph state machine.

    understand ─┬─ question ──> answer ─────────────────────────────> END
                ├─ module_tool > module_tool ─┬─ read, needs input ─> END
                │                             └─ write ─> confirm (as below)
                ├─ find_room ─> find_rooms ─────────────────────────> END
                └─ plan_event > plan ─┬─ blocked/needs input ───────> END
                                      └─ proposal > confirm (interrupt: human)
                                                     ├─ rejected ───> END
                                                     └─ approved ───> execute > END

Only `understand` calls the language model (to fill the intent form) and
`answer` (for grounded text). Everything that decides or changes something is
deterministic code calling allowlisted tools with the person's own session.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any, TypedDict
from zoneinfo import ZoneInfo

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import interrupt
from sqlalchemy import select

from app import rag
from app.agents import intent as intents
from app.agents import module_tools
from app.agents import proposal as proposals
from app.errors import Forbidden
from app.models import Action
from app.platform.client import PlatformError, idempotency_key
from app.providers.embeddings import EmbeddingError
from app.providers.llm import LLMBusy, LLMError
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
    verification: dict
    error_code: str | None
    error: str | None


@dataclass
class Ctx:
    tools: ToolContext


class OutcomeUnknown(Exception):
    """The platform did not answer a write, so it may or may not have happened. The
    graph stays at `execute`; resuming repeats the step with the same idempotency key."""

    def __init__(self, step: str, message: str, done: list[dict]):
        super().__init__(f"{step}: {message}")
        self.step, self.message, self.done = step, message, done


def describe_steps(steps: list[dict]) -> str:
    return ", ".join(f"{s['step']} ({s.get('platform_status') or 'completed'})" for s in steps)


def _fail(code: str, message: str) -> State:
    return {"status": "FAILED", "error_code": code, "error": message[:500], "reply": message}


# ---------------------------------------------------------------------------- nodes


def classify(t: ToolContext, message: str, now: str, prior: dict | None) -> dict[str, Any]:
    """What the person wants, as a validated form."""
    local = datetime.fromisoformat(now).astimezone(ZoneInfo(t.access.timezone))
    about_tool = prior is not None and prior["intent"] == module_tools.INTENT
    chosen = module_tools.select(
        message, now=local, tools=t.dynamic_tools, prior=prior if about_tool else None
    )
    if chosen is not None:
        return chosen
    return intents.extract(
        message, now=local, timezone=t.access.timezone, prior=None if about_tool else prior
    ).model_dump()


def understand(state: State, runtime: Runtime[Ctx]) -> State:
    access = runtime.context.tools.access
    form = state.get("intent")
    if not form:
        try:
            form = classify(
                runtime.context.tools, state["message"], state["now"], state.get("prior_intent")
            )
        except LLMBusy:
            raise
        except LLMError as exc:
            return _fail(exc.code, str(exc))
    if form["intent"] == module_tools.INTENT:  # offered only to those who may use tools
        return {"intent": form}
    it = intents.Intent.model_validate(form)
    if it.intent == "question" and not it.question:
        it.question = state["message"]
    if it.intent != "question" and not access.has("ai.use_tools", access.department_id):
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
    if t.db is None:
        raise RuntimeError("Database session is required for knowledge retrieval")
    try:
        out = rag.answer(t.db, t.access, state["intent"]["question"] or state["message"])
    except LLMBusy:
        raise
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
    if not t.access.module_enabled(catalog.BOOKING):
        return _fail("module_disabled", "Room booking is disabled for this organization.")
    start, end = proposals.period(it, t.access.timezone, 60)
    try:
        rows = catalog.call(
            t,
            "find_available_rooms",
            starts_at=start.isoformat(),
            ends_at=end.isoformat(),
            min_capacity=it.attendees,
        )
    except (PlatformError, Forbidden) as exc:
        code = getattr(exc, "code", "error")
        msg = getattr(exc, "message", str(exc))
        return _fail(code, f"The platform refused the room search: {msg}")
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


def module_tool(state: State, runtime: Runtime[Ctx]) -> State:
    t = runtime.context.tools
    tool = t.dynamic_tools.get(state["intent"]["tool"])
    if tool is None:
        return _fail("tool_unavailable", "This tool is not available to you.")
    arguments = state["intent"]["arguments"]
    if absent := module_tools.missing(tool, arguments):
        questions = [f"{p.description}?" for p in absent]
        return {
            "status": "NEEDS_INPUT",
            "reply": f"{tool.description}. I still need: "
            + "; ".join(p.description for p in absent)
            + ".",
            "data": {"missing": [p.name for p in absent], "questions": questions},
        }
    if tool.side_effect == "write":
        proposal = module_tools.proposal(tool, arguments, message=state["message"])
        return {
            "status": "AWAITING_CONFIRMATION",
            "proposal": proposal,
            "proposal_hash": proposals.proposal_hash(proposal),
            "reply": module_tools.describe(proposal),
        }
    try:
        result = module_tools.run(t, tool, arguments)
    except (PlatformError, Forbidden) as exc:
        return _fail(exc.code, f"The platform refused {tool.name}: {exc.message}")
    return {
        "status": "ANSWERED",
        "reply": module_tools.render(tool, result),
        "data": {"tool": tool.name},
    }


def plan(state: State, runtime: Runtime[Ctx]) -> State:
    t = runtime.context.tools
    a = t.access
    it = intents.Intent.model_validate(state["intent"])
    if missing := intents.missing(it):
        return _ask(it, missing)
    for mod in (catalog.EVENTS, catalog.BOOKING):
        if not a.module_enabled(mod):
            return _fail("module_disabled", f"The {mod} module is disabled for this organization.")
    for perm in ("events.create", "bookings.create"):
        if not a.has(perm, a.department_id):
            return _fail(
                "permission_denied",
                f"You may not do this yourself (missing "
                f"permission {perm}); the agent cannot do it for you.",
            )
    can_food = a.module_enabled(catalog.FOOD) and a.has("food.create_session", a.department_id)
    can_finance = a.module_enabled(catalog.FINANCE) and a.has(
        "finance.create_request", a.department_id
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
        if it.food and can_food:
            vendors = catalog.call(t, "get_food_vendors")
            for v in vendors:
                if v["status"] == "ACTIVE" and v["currency"] == a.currency:
                    menus[v["id"]] = catalog.call(t, "get_vendor_menu", vendor_id=v["id"])
        categories = []
        if (it.food or it.budget is not None) and can_finance:
            categories = catalog.call(t, "list_finance_categories")
        mine = catalog.call(
            t,
            "list_my_events",
            starts_from=(start - timedelta(hours=12)).isoformat(),
            starts_to=end.isoformat(),
        )["items"]
    except (PlatformError, Forbidden) as exc:
        code = getattr(exc, "code", "error")
        msg = getattr(exc, "message", str(exc))
        return _fail(code, f"The platform refused a lookup: {msg}")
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
        can_finance=can_finance,
        can_food=can_food,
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


def _load_steps(ctx: ToolContext, action_id: str) -> dict[str, dict]:
    """Step outcomes persisted on the Action row by an earlier, interrupted attempt."""
    try:
        aid = uuid.UUID(str(action_id))
    except ValueError:
        return {}
    with ctx.sessions() as db:
        act = db.scalar(select(Action).where(Action.id == aid))
        if act is None or not isinstance(act.results, dict):
            return {}
        steps = act.results.get("steps") or []
        return {s["step"]: dict(s) for s in steps if isinstance(s, dict) and s.get("step")}


def _persist_steps(
    ctx: ToolContext, action_id: str, results: list[dict], prior: dict[str, dict]
) -> None:
    """Persist step progress in its own committed transaction so crash recovery knows
    which platform resources were already created. Steps of an earlier attempt that
    this one has not reached yet are kept."""
    try:
        aid = uuid.UUID(str(action_id))
    except ValueError:
        return
    reached = {r["step"] for r in results}
    merged = list(results) + [s for name, s in prior.items() if name not in reached]
    with ctx.sessions() as db:
        act = db.scalar(select(Action).where(Action.id == aid).with_for_update())
        if act is not None:
            existing = dict(act.results) if isinstance(act.results, dict) else {}
            existing["steps"] = merged
            act.results = existing
            db.commit()


def _check_execute_auth(t: ToolContext, p: dict) -> State | None:
    """Re-verify ai.use_tools and ALL required modules and permissions UPFRONT before
    making any write call, so a revoked permission between plan and confirm never leaves
    orphaned events or bookings."""
    a = t.access
    dept_id = uuid.UUID(p["department_id"]) if p.get("department_id") else a.department_id
    if not a.has("ai.use_tools", a.department_id):
        return {
            "status": "FAILED",
            "error_code": "permission_denied",
            "results": [],
            "error": "Missing permission ai.use_tools",
            "reply": "You no longer have permission to use AI agent tools (ai.use_tools). "
            "Nothing was created.",
        }
    needed_modules = [catalog.EVENTS, catalog.BOOKING]
    needed_perms = ["events.create", "bookings.create"]
    if p.get("food"):
        needed_modules.append(catalog.FOOD)
        needed_perms.append("food.create_session")
    if p.get("expense"):
        needed_modules.append(catalog.FINANCE)
        needed_perms.append("finance.create_request")
    for mod in needed_modules:
        if not a.module_enabled(mod):
            return {
                "status": "FAILED",
                "error_code": "module_disabled",
                "results": [],
                "error": f"Module {mod} is disabled",
                "reply": (
                    f"The {mod} module is disabled for this organization. Nothing was created."
                ),
            }
    for perm in needed_perms:
        if not a.has(perm, dept_id):
            return {
                "status": "FAILED",
                "error_code": "permission_denied",
                "results": [],
                "error": f"Missing permission {perm}",
                "reply": f"You no longer have permission {perm}. Nothing was created.",
            }
    return None


def _verify_created(
    t: ToolContext,
    *,
    event: dict | None,
    booking: dict | None,
    food_session: dict | None,
    expense: dict | None,
) -> dict:
    """Read back created resources from the platform to verify final persisted state."""
    resources: dict[str, dict] = {}
    all_ok = True
    for name, made, tool, arg in (
        ("event", event, "get_event_details", "event_id"),
        ("booking", booking, "get_booking", "booking_id"),
        ("food_session", food_session, "get_food_session", "session_id"),
        ("expense", expense, "get_expense_request", "request_id"),
    ):
        if not made or not made.get("id"):
            continue
        try:
            got = catalog.call(t, tool, **{arg: made["id"]})
            resources[name] = {"id": got.get("id"), "status": got.get("status"), "verified": True}
        except (PlatformError, Forbidden):
            all_ok = False
            resources[name] = {"id": made["id"], "status": made.get("status"), "verified": False}
    return {"verified": all_ok, "resources": resources}


def execute_module_tool(state: State, runtime: Runtime[Ctx]) -> State:
    """One call. A module need not support idempotency keys, so a call whose outcome is
    unknown is reported and never repeated."""
    t = runtime.context.tools
    p, action_id = state["proposal"], state["action_id"]
    name = p["tool"]
    if _load_steps(t, action_id).get(name):
        return _unknown_tool_outcome(name)
    tool = t.dynamic_tools.get(name)
    same = tool is not None and (tool.method, tool.path, tool.description) == (
        p["method"],
        p["path"],
        p["description"],
    )
    if tool is None or not same:
        return _fail("tool_unavailable", f"{name} is no longer available. Nothing was changed.")
    _persist_steps(t, action_id, [{"step": name, "status": "unknown"}], {})
    try:
        result = module_tools.run(t, tool, p["arguments"], action_id)
    except (PlatformError, Forbidden) as exc:
        if module_tools.outcome_unknown(exc):
            return _unknown_tool_outcome(name)
        failed = {"step": name, "status": "failed", "code": exc.code, "error": exc.message}
        return {
            **_fail(exc.code, f"The platform refused {name}: {exc.message} Nothing was changed."),
            "results": [failed],
        }
    out = result if isinstance(result, dict) else {}
    done = {"step": name, "status": "done", "id": out.get("id")}
    return {
        "status": "DONE",
        "results": [{**done, "platform_status": out.get("status")}],
        "reply": f"Done. {module_tools.render(tool, result)}" if out else "Done.",
    }


def _unknown_tool_outcome(name: str) -> State:
    return {
        **_fail(
            "outcome_unknown",
            f"The platform did not answer during {name}, so it is not known whether it "
            "happened. Check the module's page before asking again.",
        ),
        "results": [{"step": name, "status": "unknown"}],
    }


def execute(state: State, runtime: Runtime[Ctx]) -> State:
    if state["proposal"].get("kind") == module_tools.INTENT:
        return execute_module_tool(state, runtime)
    t = runtime.context.tools
    p = state["proposal"]
    action_id = state["action_id"]

    recorded = _load_steps(t, action_id)
    prior_steps = {k: v for k, v in recorded.items() if v.get("status") == "done"}
    created = [v for k, v in prior_steps.items() if k != "recheck_availability"]
    unknown = [k for k, v in recorded.items() if v.get("status") == "unknown"]

    # Upfront permission & module check BEFORE any write!
    if denied := _check_execute_auth(t, p):
        if created or unknown:
            # An earlier attempt got partway: say so and keep the record.
            reply = denied["reply"].replace(" Nothing was created.", "")
            if created:
                reply += f" Already completed on the platform: {describe_steps(created)}."
            if unknown:
                reply += f" It is not known whether this happened: {', '.join(unknown)}."
            denied["reply"] = reply + " Review these in OfficeFlow."
            denied["results"] = list(recorded.values())
        return denied

    results: list[dict] = []

    def persist():
        _persist_steps(t, action_id, results, recorded)

    def step(name: str, fn, *, already=None):
        """Run one tool or reuse already-completed step state on crash recovery."""
        prev = prior_steps.get(name)
        if prev and prev.get("status") == "done" and prev.get("id"):
            replayed = {**prev, "replayed": True}
            results.append(replayed)
            return {"id": prev["id"], "status": prev.get("platform_status")}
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
                    persist()
                    return cur
            code = getattr(exc, "code", "error")
            msg = getattr(exc, "message", str(exc))
            lost = isinstance(exc, PlatformError) and exc.status >= 500
            results.append(
                {
                    "step": name,
                    "status": "unknown" if lost else "failed",
                    "code": code,
                    "error": msg,
                }
            )
            persist()
            if lost:
                done = {s["step"]: s for s in [*created, *results] if s["status"] == "done"}
                done.pop("recheck_availability", None)
                raise OutcomeUnknown(name, msg, list(done.values())) from exc
            raise
        results.append(
            {
                "step": name,
                "status": "done",
                "id": out.get("id"),
                "platform_status": out.get("status"),
            }
        )
        persist()
        return out

    event = None
    booking = None
    food_session = None
    expense = None
    try:
        booking_already_done = "prepare_booking_request" in prior_steps
        event_already_done = "create_event_draft" in prior_steps
        if booking_already_done:
            results.append({"step": "recheck_availability", "status": "done", "replayed": True})
        else:
            # Availability can change while the person reads the proposal.
            rows = catalog.call(
                t, "find_available_rooms", starts_at=p["starts_at"], ends_at=p["ends_at"]
            )
            room_free = any(r["resource"]["id"] == p["room"]["id"] and r["available"] for r in rows)
            if not room_free and not event_already_done:
                return {
                    "status": "FAILED",
                    "error_code": "room_unavailable",
                    "results": [
                        {
                            "step": "recheck_availability",
                            "status": "failed",
                            "code": "room_unavailable",
                        }
                    ],
                    "reply": f"{p['room']['name']} was taken after the proposal was made. "
                    "Nothing was created; ask again for a new plan.",
                    "error": "room no longer available",
                }
            # If event was already created before a crash, proceed to the idempotent booking call:
            # our own booking replays 201; another user's booking triggers 409 conflict.
            results.append({"step": "recheck_availability", "status": "done"})
            persist()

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
        booking = step(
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
            food_session = step(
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
        if p["expense"]:
            e = p["expense"]
            expense_desc = (
                "Estimate prepared by the OfficeFlow AI agent from platform menu prices; "
                "confirmed by the organizer."
                if p["food"]
                else "Budget estimate provided by the organizer via the OfficeFlow AI agent; "
                "confirmed by the organizer."
            )
            expense = step(
                "prepare_expense_request",
                lambda: catalog.call(
                    t,
                    "prepare_expense_request",
                    key=key("expense"),
                    body={
                        "title": f"Event: {p['title']}"[:200],
                        "description": expense_desc,
                        "category_id": e["category_id"],
                        "event_id": event["id"],
                        "estimated_amount_minor": e["estimated_amount_minor"],
                        "expected_on": e["expected_on"],
                    },
                ),
            )
        if p["template"]["requires_approval"]:
            event = step(
                "submit_event_for_approval",
                lambda: catalog.call(t, "submit_event_for_approval", event_id=event["id"]),
                already=(
                    lambda: catalog.call(t, "get_event_details", event_id=event["id"]),
                    ("PENDING_APPROVAL", "APPROVED", "SCHEDULED"),
                ),
            )
        if expense is not None:
            expense = step(
                "submit_expense_request",
                lambda: catalog.call(t, "submit_expense_request", request_id=expense["id"]),
                already=(
                    lambda: catalog.call(t, "get_expense_request", request_id=expense["id"]),
                    ("PENDING_APPROVAL", "PARTIALLY_APPROVED", "APPROVED"),
                ),
            )
    except (PlatformError, Forbidden) as exc:
        done = {r["step"]: r for r in [*created, *results] if r["status"] == "done"}
        done.pop("recheck_availability", None)
        done_steps = list(done.values())
        if recorded and isinstance(exc, PlatformError) and exc.status >= 500:
            raise OutcomeUnknown("lookup", exc.message, done_steps) from exc
        code = "partial_failure" if done_steps else getattr(exc, "code", "error")
        msg = getattr(exc, "message", str(exc))
        if done_steps:
            reply = (
                f"Stopped at a failed step: {msg}. "
                f"Already completed on the platform: {describe_steps(done_steps)}. "
                "Some resources (such as confirmed bookings or open food sessions) are already "
                "active and must be reviewed or cancelled in OfficeFlow."
            )
        else:
            reply = f"Stopped at a failed step: {msg}. Nothing was created on the platform."
        return {
            "status": "FAILED",
            "results": results,
            "error_code": code,
            "error": msg[:500],
            "reply": reply,
        }

    verification = _verify_created(
        t, event=event, booking=booking, food_session=food_session, expense=expense
    )
    lines = ["Done. Verified platform state:" if verification["verified"] else "Done. Steps run:"]
    for r in results[1:]:
        suffix = " (replayed)" if r.get("replayed") else ""
        lines.append(f"- {r['step']}: {r.get('platform_status') or 'ok'}{suffix}")
    if not verification["verified"]:
        lines.append(
            "Note: some resources could not be read back for verification; check OfficeFlow."
        )
    if p["template"]["requires_approval"] or p["expense"]:
        lines.append(
            "Approvals are now with the approvers; your confirmation does not replace them."
        )
    return {
        "status": "DONE",
        "results": results,
        "verification": verification,
        "reply": "\n".join(lines),
    }


# ---------------------------------------------------------------------------- graph


def _route(state: State) -> str:
    if state.get("status") == "FAILED":
        return END
    return {
        "question": "answer",
        "find_room": "find_rooms",
        "plan_event": "plan",
        module_tools.INTENT: "module_tool",
    }[state["intent"]["intent"]]


def _after_plan(state: State) -> str:
    return "confirm" if state.get("status") == "AWAITING_CONFIRMATION" else END


def _after_confirm(state: State) -> str:
    return "execute" if state.get("status") == "EXECUTING" else END


def build_graph() -> StateGraph[State, Ctx, State, State]:
    g = StateGraph(State, context_schema=Ctx)
    g.add_node("understand", understand)
    g.add_node("answer", answer)
    g.add_node("find_rooms", find_rooms)
    g.add_node("module_tool", module_tool)
    g.add_node("plan", plan)
    g.add_node("confirm", confirm)
    g.add_node("execute", execute)
    g.add_edge(START, "understand")
    g.add_conditional_edges(
        "understand", _route, ["answer", "find_rooms", "module_tool", "plan", END]
    )
    g.add_edge("answer", END)
    g.add_edge("find_rooms", END)
    g.add_conditional_edges("module_tool", _after_plan, ["confirm", END])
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
