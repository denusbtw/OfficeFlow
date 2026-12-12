"""Intent extraction. The model only fills a typed form; every field is validated
here, and nothing it returns is used as authorization or as a fact about the
organization (rooms, vendors, prices come from the platform)."""

from datetime import date, datetime, time
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.providers.llm import complete_json

SYSTEM = """TASK: extract_intent
You convert one workplace request into a JSON form. You never perform actions.
Fields:
- "intent": "plan_event" (organize an event/team building), "find_room" (only look for a
  free meeting room), "question" (a question about company rules or anything else).
- "title": short event title if the user named one, else null.
- "date": "YYYY-MM-DD" resolved against "today" in the input, else null.
- "start_time": "HH:MM" 24h local time, else null.
- "duration_minutes": integer, else null.
- "attendees": integer number of people, else null.
- "budget": number in the organization currency, else null.
- "food": true if the user wants food or a food order.
- "wants_budget": true if the user asks to prepare or estimate a budget or expense request.
- "vendor": a food vendor name only if the user named one, else null.
- "room": a room name only if the user named one, else null.
- "question": the user's question if intent is "question", else null.
If "prior" is present, the user is answering a follow-up: keep prior values unless the new
message changes them. Never guess values the user did not give. Reply with one JSON object."""


class Intent(BaseModel):
    intent: Literal["plan_event", "find_room", "question"] = "question"
    title: str | None = Field(None, max_length=200)
    date: str | None = None
    start_time: str | None = None
    duration_minutes: int | None = Field(None, ge=15, le=24 * 60)
    attendees: int | None = Field(None, ge=1, le=1000)
    budget: float | None = Field(None, ge=0, le=10_000_000)
    food: bool = False
    wants_budget: bool = False
    vendor: str | None = Field(None, max_length=200)
    room: str | None = Field(None, max_length=200)
    question: str | None = Field(None, max_length=4000)

    @field_validator("date")
    @classmethod
    def _date(cls, v):
        if v is not None:
            date.fromisoformat(v)
        return v

    @field_validator("start_time")
    @classmethod
    def _time(cls, v):
        if v is not None:
            time.fromisoformat(v)
            v = v[:5]
        return v


SLOTS = ("title", "date", "start_time", "duration_minutes", "attendees", "budget", "vendor", "room")


def extract(message: str, *, now: datetime, timezone: str, prior: dict | None) -> Intent:
    payload = {
        "today": now.date().isoformat(),
        "weekday": now.strftime("%A"),
        "timezone": timezone,
        "message": message,
    }
    if prior:
        payload["prior"] = prior
    new = complete_json(SYSTEM, payload, Intent)
    return merge(Intent.model_validate(prior), new) if prior else new


def merge(prior: Intent, new: Intent) -> Intent:
    """A follow-up answer keeps the earlier task unless it clearly starts another."""
    fills = any(getattr(new, k) is not None for k in SLOTS)
    if new.intent != prior.intent and not (new.intent == "question" and fills):
        return new
    data = prior.model_dump()
    for k in SLOTS:
        if getattr(new, k) is not None:
            data[k] = getattr(new, k)
    data["food"] = prior.food or new.food
    data["wants_budget"] = prior.wants_budget or new.wants_budget
    return Intent.model_validate(data)


def missing(intent: Intent) -> list[str]:
    if intent.intent == "plan_event":
        need = ("date", "start_time", "attendees")
    elif intent.intent == "find_room":
        need = ("date", "start_time")
    else:
        need = ()
    out = [k for k in need if getattr(intent, k) is None]
    # Asked for a budget but gave no amount: ask instead of inventing a number.
    if intent.intent == "plan_event" and intent.wants_budget and intent.budget is None:
        out.append("budget")
    return out


QUESTIONS = {
    "date": "On which date?",
    "start_time": "At what time should it start?",
    "attendees": "How many people will attend?",
    "budget": "What total budget should I request, in the organization currency?",
}
