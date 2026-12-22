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


def money(minor: int, currency: str) -> str:
    return f"{minor / 100:,.2f} {currency}".replace(",", " ")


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


def build(
    *,
    intent: Intent,
    message: str,
    now: datetime,
    tz: str,
    currency: str,
    department_id: str | None,
    template: dict | None,
    rooms: list[dict],
    vendors: list[dict],
    menus: dict[str, list[dict]],
    categories: list[dict],
    my_events: list[dict],
    policy_refs: list[dict],
    can_finance: bool,
    can_food: bool,
) -> Outcome:
    if template is None:
        return Outcome(
            questions=[
                "This organization has no active 'team_building' event "
                "template. Ask an event organizer to restore it."
            ],
            problem_code="template_missing",
        )
    start, end = period(intent, tz, template["default_duration_minutes"])
    if start <= now + timedelta(minutes=30):
        return Outcome(
            questions=[
                f"{start:%Y-%m-%d %H:%M} is in the past or too soon. Which future date and time?"
            ],
            problem_code="date_in_past",
        )
    attendees = intent.attendees or 1

    # ---------------------------------------------------------------- room
    all_rooms = [r["resource"] | {"available": r["available"]} for r in rooms]
    room_names = [r["name"] for r in all_rooms]
    wanted = intent.room or _name_in(message, room_names)
    if wanted:
        match = next((r for r in all_rooms if r["name"].lower() == wanted.lower()), None)
        free = [
            r["name"]
            for r in all_rooms
            if r["available"] and r["status"] == "ACTIVE" and (r["capacity"] or 0) >= attendees
        ]
        if match is None:
            return Outcome(
                questions=[
                    f"There is no room called '{wanted}' with space for "
                    f"{attendees}. Free rooms then: "
                    f"{', '.join(free) or 'none'}."
                ],
                problem_code="unknown_room",
            )
        if match["status"] != "ACTIVE":
            return Outcome(
                questions=[
                    f"{match['name']} is not active. Free rooms for {attendees}: "
                    f"{', '.join(free) or 'none'}."
                ],
                problem_code="room_inactive",
            )
        if (match["capacity"] or 0) < attendees:
            return Outcome(
                questions=[
                    f"{match['name']} holds at most {match['capacity'] or 0} people, "
                    f"which is too small for {attendees}. Free rooms that fit: "
                    f"{', '.join(free) or 'none'}."
                ],
                problem_code="room_too_small",
            )
        if not match["available"]:
            return Outcome(
                questions=[
                    f"{match['name']} is occupied at that time. Free rooms: "
                    f"{', '.join(free) or 'none'}. Pick one or another time."
                ],
                problem_code="room_occupied",
            )
        room = match
    else:
        candidates = sorted(
            (
                r
                for r in all_rooms
                if r["available"] and r["status"] == "ACTIVE" and (r["capacity"] or 0) >= attendees
            ),
            key=lambda r: (r["capacity"] or 0, r["name"]),
        )
        if not candidates:
            return Outcome(
                questions=[
                    f"No room for {attendees} people is free at "
                    f"{start:%Y-%m-%d %H:%M}. Try another time."
                ],
                problem_code="no_room",
            )
        room = candidates[0]

    # ---------------------------------------------------------------- food
    food = None
    if intent.food:
        if not can_food:
            return Outcome(
                questions=[
                    "You may not create food-order sessions. Remove food "
                    "from the request or ask an office manager."
                ],
                problem_code="permission_denied",
            )
        active = [v for v in vendors if v["status"] == "ACTIVE" and v["currency"] == currency]
        raw_vendor = intent.vendor.strip() if intent.vendor else None
        if raw_vendor and raw_vendor.lower() in GENERIC_FOOD_WORDS:
            raw_vendor = None
        wanted_v = raw_vendor or _name_in(message, [v["name"] for v in active])
        if wanted_v:
            vendor = next((v for v in active if v["name"].lower() == wanted_v.lower()), None)
            if vendor is None:
                return Outcome(
                    questions=[
                        f"There is no active vendor called '{wanted_v}'. "
                        f"Vendors: {', '.join(v['name'] for v in active)}."
                    ],
                    problem_code="unknown_vendor",
                )
            options = [vendor]
        else:
            options = active
        priced = []
        for v in options:
            pp = per_person_minor(menus.get(v["id"], []))
            if pp is not None:
                priced.append((pp * attendees + v["delivery_fee_minor"], pp, v))
        if not priced:
            return Outcome(
                questions=["No vendor with an available menu was found."], problem_code="no_vendor"
            )
        total, pp, vendor = sorted(priced, key=lambda x: (x[0], x[2]["name"]))[0]
        deadline = start - timedelta(hours=24)
        if deadline < now + timedelta(hours=1):
            deadline = start - timedelta(hours=2)
        if deadline < now + timedelta(minutes=15):
            return Outcome(
                questions=["The event is too soon to collect food orders."],
                problem_code="food_too_late",
            )
        food = {
            "vendor_id": vendor["id"],
            "vendor_name": vendor["name"],
            "per_person_minor": pp,
            "delivery_fee_minor": vendor["delivery_fee_minor"],
            "estimated_total_minor": total,
            "deadline_at": deadline.isoformat(),
            "basis": "lower-median menu price x attendees + delivery fee",
        }

    # ---------------------------------------------------------------- money
    budget_minor = round(intent.budget * 100) if intent.budget is not None else None
    estimate = food["estimated_total_minor"] if food else budget_minor
    if budget_minor is not None and food and food["estimated_total_minor"] > budget_minor:
        return Outcome(
            questions=[
                f"The food estimate is {money(food['estimated_total_minor'], currency)} "
                f"({money(food['per_person_minor'], currency)} x {attendees} + delivery), "
                f"above the budget of {money(budget_minor, currency)}. Raise the budget, reduce "
                "attendees, or plan without food."
            ],
            problem_code="insufficient_budget",
        )
    expense = None
    if estimate:
        if not can_finance:
            return Outcome(
                questions=[
                    "You may not create expense requests, and this plan "
                    "needs one. Ask a finance approver, or plan without a "
                    "budget and food."
                ],
                problem_code="permission_denied",
            )
        live = [c for c in categories if not c.get("archived")]
        cat = next((c for c in live if CATEGORY_HINT.search(c["name"])), None) or (
            live[0] if live else None
        )
        if cat is None:
            return Outcome(
                questions=["Finance has no expense categories configured."],
                problem_code="no_category",
            )
        expense = {
            "category_id": cat["id"],
            "category_name": cat["name"],
            "estimated_amount_minor": estimate,
            "currency": currency,
            "expected_on": start.date().isoformat(),
        }

    warnings = []
    for ev in my_events:
        try:
            ev_start = datetime.fromisoformat(ev["starts_at"])
            ev_end = datetime.fromisoformat(ev["ends_at"]) if ev.get("ends_at") else ev_start
        except (KeyError, ValueError):
            continue
        if (
            ev.get("status") not in ("CANCELLED", "REJECTED", "COMPLETED")
            and ev_start < end
            and ev_end > start
        ):
            warnings.append(
                f"Overlaps your event '{ev['title']}' ({ev_start.astimezone(ZoneInfo(tz)):%H:%M})."
            )
    if budget_minor is not None and not food:
        warnings.append("The expense request uses your budget figure; no prices were checked.")

    capabilities = sorted(
        set(template["capabilities"])
        | {"booking"}
        | ({"food"} if food else set())
        | ({"finance"} if expense else set())
    )
    title = (intent.title or DEFAULT_TITLE)[:200]
    steps = ["create_event_draft", "prepare_booking_request"]
    if food:
        steps.append("prepare_food_session")
    if expense:
        steps.append("prepare_expense_request")
    if template["requires_approval"]:
        steps.append("submit_event_for_approval")
    if expense:
        steps.append("submit_expense_request")
    proposal = {
        "kind": "plan_event",
        "title": title,
        "template": {
            "id": template["id"],
            "key": template["key"],
            "requires_approval": template["requires_approval"],
        },
        "capabilities": capabilities,
        "starts_at": start.astimezone(UTC).isoformat(),
        "ends_at": end.astimezone(UTC).isoformat(),
        "timezone": tz,
        "attendees": attendees,
        "visibility": "DEPARTMENT" if department_id else "ORGANIZATION",
        "department_id": department_id,
        "room": {"id": room["id"], "name": room["name"], "capacity": room["capacity"]},
        "food": food,
        "expense": expense,
        "budget_minor": budget_minor,
        "currency": currency,
        "steps": steps,
        "warnings": warnings,
        "policy_references": policy_refs,
    }
    return Outcome(proposal=proposal)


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
            f"{money(f['per_person_minor'], p['currency'])} per person, estimate "
            f"{money(f['estimated_total_minor'], p['currency'])}; orders close "
            f"{datetime.fromisoformat(f['deadline_at']).astimezone(tz):%Y-%m-%d %H:%M}."
        )
    if p["expense"]:
        e = p["expense"]
        lines.append(
            f"- Expense request: {money(e['estimated_amount_minor'], p['currency'])} "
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
