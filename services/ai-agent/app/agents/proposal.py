"""Deterministic proposal building. Given the parsed intent and facts read from the
platform, compute the plan, its cost and its problems. No model is involved here:
availability, prices and totals come only from platform data."""

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.agents.intent import Intent
from app.money import format_minor, to_minor

DEFAULT_TITLE = "Team building"
CATEGORY_HINT = re.compile(r"event|team|захід|заход|корпоратив|тімбілд|поді", re.I)
GENERIC_FOOD_WORDS = frozenset(
    {
        "food",
        "pizza",
        "lunch",
        "catering",
        "meal",
        "meals",
        "snacks",
        "dinner",
        "їжа",
        "піца",
        "обід",
    }
)


@dataclass
class Outcome:
    """Either a confirmable proposal, or questions/problems that block one."""

    proposal: dict | None = None
    questions: list[str] = field(default_factory=list)
    problem_code: str | None = None


@dataclass
class Facts:
    """The request and everything about it that was read from the platform."""

    intent: Intent
    message: str
    now: datetime
    tz: str
    currency: str
    department_id: str | None
    template: dict | None
    rooms: list[dict]
    can_finance: bool
    can_food: bool
    vendors: list[dict] = field(default_factory=list)
    menus: dict[str, list[dict]] = field(default_factory=dict)
    categories: list[dict] = field(default_factory=list)
    my_events: list[dict] = field(default_factory=list)
    policy_refs: list[dict] = field(default_factory=list)


def proposal_hash(proposal: dict) -> str:
    canonical = json.dumps(proposal, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def period(intent: Intent, tz: str, default_minutes: int) -> tuple[datetime, datetime]:
    if intent.date is None or intent.start_time is None:
        raise ValueError("Intent must provide date and start_time")
    start_local = datetime.combine(
        date.fromisoformat(intent.date), time.fromisoformat(intent.start_time), ZoneInfo(tz)
    )
    minutes = intent.duration_minutes or default_minutes
    return start_local, start_local + timedelta(minutes=minutes)


def _name_in(text: str, names: list[str]) -> str | None:
    low = text.lower()
    for n in sorted(names, key=len, reverse=True):
        if n and n.lower() in low:
            return n
    return None


def pick_template(templates: list[dict]) -> dict | None:
    live = [t for t in templates if not t.get("archived")]
    return next((t for t in live if t["key"] == "team_building"), None)


def per_person_minor(menu: list[dict]) -> int | None:
    prices = sorted(i["price_minor"] for i in menu if i.get("available", True))
    if not prices:
        return None
    return prices[(len(prices) - 1) // 2]  # lower median: one typical dish per person


class _Problem(Exception):
    """Something the person must change or answer before a plan is possible."""

    def __init__(self, code: str, question: str):
        super().__init__(question)
        self.code, self.question = code, question


def _pick_room(message: str, intent: Intent, rooms: list[dict], start: datetime) -> dict:
    """The room the person named, if it can be used, or the smallest free one that fits."""
    attendees = intent.attendees or 1
    all_rooms = [r["resource"] | {"available": r["available"]} for r in rooms]
    fitting = [
        r
        for r in all_rooms
        if r["available"] and r["status"] == "ACTIVE" and (r["capacity"] or 0) >= attendees
    ]
    wanted = intent.room or _name_in(message, [r["name"] for r in all_rooms])
    if wanted:
        return _named_room(wanted, attendees, all_rooms, fitting)
    if not fitting:
        raise _Problem(
            "no_room",
            f"No room for {attendees} people is free at {start:%Y-%m-%d %H:%M}. Try another time.",
        )
    return min(fitting, key=lambda r: (r["capacity"] or 0, r["name"]))


def _named_room(wanted: str, attendees: int, all_rooms: list[dict], fitting: list[dict]) -> dict:
    free = ", ".join(r["name"] for r in fitting) or "none"
    match = next((r for r in all_rooms if r["name"].lower() == wanted.lower()), None)
    if match is None:
        raise _Problem(
            "unknown_room",
            f"There is no room called '{wanted}' with space for {attendees}. "
            f"Free rooms then: {free}.",
        )
    if match["status"] != "ACTIVE":
        raise _Problem(
            "room_inactive",
            f"{match['name']} is not active. Free rooms for {attendees}: {free}.",
        )
    if (match["capacity"] or 0) < attendees:
        raise _Problem(
            "room_too_small",
            f"{match['name']} holds at most {match['capacity'] or 0} people, "
            f"which is too small for {attendees}. Free rooms that fit: {free}.",
        )
    if not match["available"]:
        raise _Problem(
            "room_occupied",
            f"{match['name']} is occupied at that time. Free rooms: {free}. "
            "Pick one or another time.",
        )
    return match


def _vendor_options(message: str, intent: Intent, active: list[dict]) -> list[dict]:
    """The vendor the person named, or all of them."""
    raw = intent.vendor.strip() if intent.vendor else None
    if raw and raw.lower() in GENERIC_FOOD_WORDS:
        raw = None
    wanted = raw or _name_in(message, [v["name"] for v in active])
    if not wanted:
        return active
    vendor = next((v for v in active if v["name"].lower() == wanted.lower()), None)
    if vendor is None:
        raise _Problem(
            "unknown_vendor",
            f"There is no active vendor called '{wanted}'. "
            f"Vendors: {', '.join(v['name'] for v in active)}.",
        )
    return [vendor]


def _food_deadline(start: datetime, now: datetime) -> datetime:
    deadline = start - timedelta(hours=24)
    if deadline < now + timedelta(hours=1):
        deadline = start - timedelta(hours=2)
    if deadline < now + timedelta(minutes=15):
        raise _Problem("food_too_late", "The event is too soon to collect food orders.")
    return deadline


def _plan_food(
    options: list[dict],
    menus: dict[str, list[dict]],
    attendees: int,
    start: datetime,
    now: datetime,
) -> dict:
    """The cheapest of the vendors, priced from its menu."""
    priced = []
    for v in options:
        pp = per_person_minor(menus.get(v["id"], []))
        if pp is not None:
            priced.append((pp * attendees + v["delivery_fee_minor"], pp, v))
    if not priced:
        raise _Problem("no_vendor", "No vendor with an available menu was found.")
    total, pp, vendor = min(priced, key=lambda x: (x[0], x[2]["name"]))
    return {
        "vendor_id": vendor["id"],
        "vendor_name": vendor["name"],
        "per_person_minor": pp,
        "delivery_fee_minor": vendor["delivery_fee_minor"],
        "estimated_total_minor": total,
        "deadline_at": _food_deadline(start, now).isoformat(),
        "basis": "lower-median menu price x attendees + delivery fee",
    }


def _check_budget(food: dict, budget_minor: int, attendees: int, currency: str) -> None:
    if food["estimated_total_minor"] > budget_minor:
        raise _Problem(
            "insufficient_budget",
            f"The food estimate is {format_minor(food['estimated_total_minor'], currency)} "
            f"({format_minor(food['per_person_minor'], currency)} x {attendees} + delivery), "
            f"above the budget of {format_minor(budget_minor, currency)}. Raise the budget, "
            "reduce attendees, or plan without food.",
        )


def _plan_expense(estimate: int, categories: list[dict], currency: str, start: datetime) -> dict:
    live = [c for c in categories if not c.get("archived")]
    if not live:
        raise _Problem("no_category", "Finance has no expense categories configured.")
    cat = next((c for c in live if CATEGORY_HINT.search(c["name"])), live[0])
    return {
        "category_id": cat["id"],
        "category_name": cat["name"],
        "estimated_amount_minor": estimate,
        "currency": currency,
        "expected_on": start.date().isoformat(),
    }


def _overlaps(my_events: list[dict], start: datetime, end: datetime, tz: str) -> list[str]:
    warnings = []
    for ev in my_events:
        try:
            ev_start = datetime.fromisoformat(ev["starts_at"])
            ev_end = datetime.fromisoformat(ev["ends_at"]) if ev.get("ends_at") else ev_start
        except (KeyError, ValueError):
            continue
        ended = ev.get("status") in ("CANCELLED", "REJECTED", "COMPLETED")
        if not ended and ev_start < end and ev_end > start:
            warnings.append(
                f"Overlaps your event '{ev['title']}' ({ev_start.astimezone(ZoneInfo(tz)):%H:%M})."
            )
    return warnings


def _steps(food: dict | None, expense: dict | None, requires_approval: bool) -> list[str]:
    steps = {
        "create_event_draft": True,
        "prepare_booking_request": True,
        "prepare_food_session": food,
        "prepare_expense_request": expense,
        "submit_event_for_approval": requires_approval,
        "submit_expense_request": expense,
    }
    return [name for name, needed in steps.items() if needed]


def build(f: Facts) -> Outcome:
    try:
        return Outcome(proposal=_build(f))
    except _Problem as problem:
        return Outcome(questions=[problem.question], problem_code=problem.code)


def _food_part(f: Facts, start: datetime, attendees: int) -> dict:
    if not f.can_food:
        raise _Problem(
            "permission_denied",
            "You may not create food-order sessions. Remove food "
            "from the request or ask an office manager.",
        )
    active = [v for v in f.vendors if v["status"] == "ACTIVE" and v["currency"] == f.currency]
    options = _vendor_options(f.message, f.intent, active)
    return _plan_food(options, f.menus, attendees, start, f.now)


def _expense_part(f: Facts, start: datetime, estimate: int) -> dict:
    if not f.can_finance:
        raise _Problem(
            "permission_denied",
            "You may not create expense requests, and this plan "
            "needs one. Ask a finance approver, or plan without a "
            "budget and food.",
        )
    return _plan_expense(estimate, f.categories, f.currency, start)


def _build(f: Facts) -> dict:
    intent, template, currency = f.intent, f.template, f.currency
    if template is None:
        raise _Problem(
            "template_missing",
            "This organization has no active 'team_building' event "
            "template. Ask an event organizer to restore it.",
        )
    start, end = period(intent, f.tz, template["default_duration_minutes"])
    if start <= f.now + timedelta(minutes=30):
        raise _Problem(
            "date_in_past",
            f"{start:%Y-%m-%d %H:%M} is in the past or too soon. Which future date and time?",
        )
    attendees = intent.attendees or 1
    room = _pick_room(f.message, intent, f.rooms, start)

    food = _food_part(f, start, attendees) if intent.food else None
    budget_minor = to_minor(intent.budget, currency) if intent.budget is not None else None
    if food and budget_minor is not None:
        _check_budget(food, budget_minor, attendees, currency)

    estimate = food["estimated_total_minor"] if food else budget_minor
    expense = _expense_part(f, start, estimate) if estimate else None

    warnings = _overlaps(f.my_events, start, end, f.tz)
    if budget_minor is not None and not food:
        warnings.append("The expense request uses your budget figure; no prices were checked.")
    modules = {"booking": room, "food": food, "finance": expense}
    return {
        "kind": "plan_event",
        "title": (intent.title or DEFAULT_TITLE)[:200],
        "template": {
            "id": template["id"],
            "key": template["key"],
            "requires_approval": template["requires_approval"],
        },
        "capabilities": sorted(
            {*template["capabilities"], *(name for name, used in modules.items() if used)}
        ),
        "starts_at": start.astimezone(UTC).isoformat(),
        "ends_at": end.astimezone(UTC).isoformat(),
        "timezone": f.tz,
        "attendees": attendees,
        "visibility": "DEPARTMENT" if f.department_id else "ORGANIZATION",
        "department_id": f.department_id,
        "room": {"id": room["id"], "name": room["name"], "capacity": room["capacity"]},
        "food": food,
        "expense": expense,
        "budget_minor": budget_minor,
        "currency": currency,
        "steps": _steps(food, expense, template["requires_approval"]),
        "warnings": warnings,
        "policy_references": f.policy_refs,
    }


def describe(p: dict) -> str:
    tz = ZoneInfo(p["timezone"])
    start = datetime.fromisoformat(p["starts_at"]).astimezone(tz)
    end = datetime.fromisoformat(p["ends_at"]).astimezone(tz)
    lines = [
        f"Proposed plan: '{p['title']}' on {start:%Y-%m-%d} {start:%H:%M}-{end:%H:%M} "
        f"for {p['attendees']} people.",
        f"- Room: {p['room']['name']} (capacity {p['room']['capacity']}), free now; "
        "availability is checked again before booking.",
    ]
    if p["food"]:
        f = p["food"]
        lines.append(
            f"- Food: order session with {f['vendor_name']}, about "
            f"{format_minor(f['per_person_minor'], p['currency'])} per person, estimate "
            f"{format_minor(f['estimated_total_minor'], p['currency'])}; orders close "
            f"{datetime.fromisoformat(f['deadline_at']).astimezone(tz):%Y-%m-%d %H:%M}."
        )
    if p["expense"]:
        e = p["expense"]
        lines.append(
            f"- Expense request: {format_minor(e['estimated_amount_minor'], p['currency'])} "
            f"in '{e['category_name']}', sent to Finance for approval."
        )
    if p["template"]["requires_approval"]:
        lines.append("- The event goes to its approvers; it is not published until approved.")
    lines += [f"- Note: {w}" for w in p["warnings"]]
    if p["policy_references"]:
        refs = "; ".join(
            f"{r['title']}" + (f" / {r['section']}" if r["section"] else "")
            for r in p["policy_references"]
        )
        lines.append(f"- Relevant documents: {refs}.")
    lines.append("Nothing has been created yet. Confirm to carry this out, or reject.")
    return "\n".join(lines)
