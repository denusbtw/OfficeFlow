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
from app.security.access import Access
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


def _may_plan(a: Access) -> State | None:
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
    return None


def _read_facts(t: ToolContext, it: intents.Intent, state: State) -> proposals.Facts:
    a = t.access
    template = proposals.pick_template(catalog.call(t, "list_event_templates"))
    default_minutes = template["default_duration_minutes"] if template else 120
    start, end = proposals.period(it, a.timezone, default_minutes)
    facts = proposals.Facts(
        intent=it,
        message=state["message"],
        now=datetime.fromisoformat(state["now"]),
        tz=a.timezone,
        currency=a.currency,
        department_id=str(a.department_id) if a.department_id else None,
        template=template,
        rooms=catalog.call(
            t, "find_available_rooms", starts_at=start.isoformat(), ends_at=end.isoformat()
        ),
        can_food=a.module_enabled(catalog.FOOD) and a.has("food.create_session", a.department_id),
        can_finance=a.module_enabled(catalog.FINANCE)
        and a.has("finance.create_request", a.department_id),
    )
    if it.food and facts.can_food:
        facts.vendors = catalog.call(t, "get_food_vendors")
        facts.menus = {
            v["id"]: catalog.call(t, "get_vendor_menu", vendor_id=v["id"])
            for v in facts.vendors
            if v["status"] == "ACTIVE" and v["currency"] == a.currency
        }
    if (it.food or it.budget is not None) and facts.can_finance:
        facts.categories = catalog.call(t, "list_finance_categories")
    facts.my_events = catalog.call(
        t,
        "list_my_events",
        starts_from=(start - timedelta(hours=12)).isoformat(),
        starts_to=end.isoformat(),
    )["items"]
    return facts


def plan(state: State, runtime: Runtime[Ctx]) -> State:
    t = runtime.context.tools
    it = intents.Intent.model_validate(state["intent"])
    if missing := intents.missing(it):
        return _ask(it, missing)
    if denied := _may_plan(t.access):
        return denied
    try:
        facts = _read_facts(t, it, state)
    except (PlatformError, Forbidden) as exc:
        return _fail(exc.code, f"The platform refused a lookup: {exc.message}")
    try:
        facts.policy_refs = catalog.call(
            t, "search_company_policies", query="team building event approval budget food rules"
        )
    except (EmbeddingError, LLMError):
        pass  # references are an extra; the plan does not depend on them
    out = proposals.build(facts)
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
    return _PlanExecution(runtime.context.tools, state["proposal"], state["action_id"]).run()


RECHECK = "recheck_availability"


class _RoomTaken(Exception):
    pass


class _PlanExecution:
    """Carries out a confirmed plan step by step. After a crash the next attempt reuses
    the steps recorded as done; the others repeat with the same idempotency keys."""

    def __init__(self, t: ToolContext, proposal: dict, action_id: str):
        self.t, self.p, self.action_id = t, proposal, action_id
        self.recorded = _load_steps(t, action_id)
        self.prior = {k: v for k, v in self.recorded.items() if v.get("status") == "done"}
        self.results: list[dict] = []

    def run(self) -> State:
        # Upfront permission & module check BEFORE any write!
        if denied := _check_execute_auth(self.t, self.p):
            return self._denied(denied)
        try:
            self._recheck_room()
            made = self._write()
        except _RoomTaken:
            return {
                "status": "FAILED",
                "error_code": "room_unavailable",
                "results": self.results,
                "reply": f"{self.p['room']['name']} was taken after the proposal was made. "
                "Nothing was created; ask again for a new plan.",
                "error": "room no longer available",
            }
        except (PlatformError, Forbidden) as exc:
            return self._stopped(exc)
        return self._finished(_verify_created(self.t, **made))

    # ------------------------------------------------------------------ steps

    def _recheck_room(self) -> None:
        """Availability can change while the person reads the proposal."""
        if "prepare_booking_request" in self.prior:
            self.results.append({"step": RECHECK, "status": "done", "replayed": True})
            return
        rows = catalog.call(
            self.t, "find_available_rooms", starts_at=self.p["starts_at"], ends_at=self.p["ends_at"]
        )
        free = any(r["resource"]["id"] == self.p["room"]["id"] and r["available"] for r in rows)
        # If the event was already created before a crash, proceed to the idempotent booking
        # call: our own booking replays 201; another user's booking triggers 409 conflict.
        if not free and "create_event_draft" not in self.prior:
            self.results.append({"step": RECHECK, "status": "failed", "code": "room_unavailable"})
            raise _RoomTaken
        self._record(RECHECK)

    def _write(self) -> dict[str, dict | None]:
        p = self.p
        event = self._create("create_event_draft", "event", self._event_body())
        booking = self._create("prepare_booking_request", "booking", self._booking_body(event))
        food_session = expense = None
        if p["food"]:
            food_session = self._create("prepare_food_session", "food", self._food_body(event))
        if p["expense"]:
            expense = self._create("prepare_expense_request", "expense", self._expense_body(event))
        if p["template"]["requires_approval"]:
            event = self._submit(
                "submit_event_for_approval",
                "get_event_details",
                {"event_id": event["id"]},
                ("PENDING_APPROVAL", "APPROVED", "SCHEDULED"),
            )
        if expense is not None:
            expense = self._submit(
                "submit_expense_request",
                "get_expense_request",
                {"request_id": expense["id"]},
                ("PENDING_APPROVAL", "PARTIALLY_APPROVED", "APPROVED"),
            )
        return {
            "event": event,
            "booking": booking,
            "food_session": food_session,
            "expense": expense,
        }

    def _create(self, name: str, key: str, body: dict) -> dict:
        if done := self._reuse(name):
            return done
        try:
            out = catalog.call(self.t, name, key=idempotency_key(self.action_id, key), body=body)
        except (PlatformError, Forbidden) as exc:
            self._record_error(name, exc)
            raise
        return self._record(name, out)

    def _submit(self, name: str, read: str, ids: dict, submitted: tuple[str, ...]) -> dict:
        """Submitting has no idempotency key: a conflict is fine if it already happened."""
        if done := self._reuse(name):
            return done
        try:
            out = catalog.call(self.t, name, **ids)
        except (PlatformError, Forbidden) as exc:
            if isinstance(exc, PlatformError) and exc.status == 409:
                current = catalog.call(self.t, read, **ids)
                if current.get("status") in submitted:
                    return self._record(name, current, replayed=True)
            self._record_error(name, exc)
            raise
        return self._record(name, out)

    # ----------------------------------------------------------------- record

    def _reuse(self, name: str) -> dict | None:
        prev = self.prior.get(name)
        if not prev or not prev.get("id"):
            return None
        self.results.append({**prev, "replayed": True})
        return {"id": prev["id"], "status": prev.get("platform_status")}

    def _record(self, name: str, out: dict | None = None, **more: Any) -> dict:
        row: dict[str, Any] = {"step": name, "status": "done"}
        if out is not None:
            row |= {"id": out.get("id"), "platform_status": out.get("status")}
        self.results.append(row | more)
        self._persist()
        return out or {}

    def _record_error(self, name: str, exc: PlatformError | Forbidden) -> None:
        lost = isinstance(exc, PlatformError) and exc.status >= 500
        self.results.append(
            {
                "step": name,
                "status": "unknown" if lost else "failed",
                "code": exc.code,
                "error": exc.message,
            }
        )
        self._persist()
        if lost:
            raise OutcomeUnknown(name, exc.message, self._done_steps()) from exc

    def _persist(self) -> None:
        _persist_steps(self.t, self.action_id, self.results, self.recorded)

    def _done_steps(self) -> list[dict]:
        """What exists on the platform, from this attempt and the earlier ones."""
        done = {s["step"]: s for s in self.prior.values()}
        done |= {s["step"]: s for s in self.results if s["status"] == "done"}
        done.pop(RECHECK, None)
        return list(done.values())

    # ---------------------------------------------------------------- replies

    def _denied(self, denied: State) -> State:
        created = self._done_steps()
        unknown = [k for k, v in self.recorded.items() if v.get("status") == "unknown"]
        if not created and not unknown:
            return denied
        # An earlier attempt got partway: say so and keep the record.
        reply = denied["reply"].replace(" Nothing was created.", "")
        if created:
            reply += f" Already completed on the platform: {describe_steps(created)}."
        if unknown:
            reply += f" It is not known whether this happened: {', '.join(unknown)}."
        denied["reply"] = reply + " Review these in OfficeFlow."
        denied["results"] = list(self.recorded.values())
        return denied

    def _stopped(self, exc: PlatformError | Forbidden) -> State:
        done = self._done_steps()
        if self.recorded and isinstance(exc, PlatformError) and exc.status >= 500:
            raise OutcomeUnknown("lookup", exc.message, done) from exc
        reply = f"Stopped at a failed step: {exc.message}. "
        if done:
            reply += (
                f"Already completed on the platform: {describe_steps(done)}. "
                "Some resources (such as confirmed bookings or open food sessions) are already "
                "active and must be reviewed or cancelled in OfficeFlow."
            )
        else:
            reply += "Nothing was created on the platform."
        return {
            "status": "FAILED",
            "results": self.results,
            "error_code": "partial_failure" if done else exc.code,
            "error": exc.message[:500],
            "reply": reply,
        }

    def _finished(self, verification: dict) -> State:
        verified = verification["verified"]
        lines = ["Done. Verified platform state:" if verified else "Done. Steps run:"]
        for r in self.results[1:]:
            suffix = " (replayed)" if r.get("replayed") else ""
            lines.append(f"- {r['step']}: {r.get('platform_status') or 'ok'}{suffix}")
        if not verified:
            lines.append(
                "Note: some resources could not be read back for verification; check OfficeFlow."
            )
        if self.p["template"]["requires_approval"] or self.p["expense"]:
            lines.append(
                "Approvals are now with the approvers; your confirmation does not replace them."
            )
        return {
            "status": "DONE",
            "results": self.results,
            "verification": verification,
            "reply": "\n".join(lines),
        }

    # ----------------------------------------------------------------- bodies

    def _event_body(self) -> dict:
        p = self.p
        return {
            "title": p["title"],
            "template_id": p["template"]["id"],
            "capabilities": p["capabilities"],
            "starts_at": p["starts_at"],
            "ends_at": p["ends_at"],
            "timezone": p["timezone"],
            "capacity": p["attendees"],
            "visibility": p["visibility"],
            "department_id": p["department_id"],
            "description": "Prepared with the OfficeFlow AI agent and confirmed by the organizer.",
        }

    def _booking_body(self, event: dict) -> dict:
        p = self.p
        return {
            "resource_id": p["room"]["id"],
            "starts_at": p["starts_at"],
            "ends_at": p["ends_at"],
            "event_id": event["id"],
            "purpose": p["title"],
            "attendee_count": p["attendees"],
            "timezone": p["timezone"],
        }

    def _food_body(self, event: dict) -> dict:
        p = self.p
        return {
            "title": f"Food: {p['title']}"[:200],
            "vendor_ids": [p["food"]["vendor_id"]],
            "vendor_policy": "SINGLE",
            # Company-paid; its cost is already in the expense request below, so
            # the session carries no finance category (no second request).
            "funding": "COMPANY",
            "deadline_at": p["food"]["deadline_at"],
            "delivery_at": p["starts_at"],
            "event_id": event["id"],
            "audience": "DEPARTMENT" if p["department_id"] else "ORGANIZATION",
            "department_id": p["department_id"],
        }

    def _expense_body(self, event: dict) -> dict:
        p, e = self.p, self.p["expense"]
        source = (
            "Estimate prepared by the OfficeFlow AI agent from platform menu prices; "
            if p["food"]
            else "Budget estimate provided by the organizer via the OfficeFlow AI agent; "
        )
        return {
            "title": f"Event: {p['title']}"[:200],
            "description": source + "confirmed by the organizer.",
            "category_id": e["category_id"],
            "event_id": event["id"],
            "estimated_amount_minor": e["estimated_amount_minor"],
            "expected_on": e["expected_on"],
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
