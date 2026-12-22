"""Intent extraction. The model only fills a typed form; every field is validated
here, and nothing it returns is used as authorization or as a fact about the
organization (rooms, vendors, prices come from the platform)."""

import re
from datetime import date, datetime, time
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.providers.llm import complete_json

SYSTEM = """TASK: extract_intent
You convert one workplace request into a JSON form. You never perform actions.
Fields:
- "intent": "plan_event" (organize an event/team building), "find_room" (only look for a
  free meeting room), "question" (a question about company rules or anything else).
- "title": short event title if the user named one, else null.
- "date": "YYYY-MM-DD" resolved against "today" ONLY if the user stated a date or relative
  day (like "tomorrow" or "Friday"). If the user gave no date, MUST be null (never use "today").
- "start_time": "HH:MM" 24h local time ONLY if the user stated a time, else null.
- "duration_minutes": integer, else null.
- "attendees": integer number of people, else null.
- "budget": number in the organization currency, else null.
- "food": true if the user wants food or a food order, else false.
- "wants_budget": true if the user asks for a budget/expense estimate, else false.
- "vendor": a specific restaurant/vendor company name ONLY if the user named one (NOT generic
  food words like "pizza", "sushi", "lunch", "food", "catering"), else null.
- "room": a specific room name ONLY if the user named one, else null.
- "clear_fields": list of any prior fields the user explicitly wants removed or cleared from
  ["food", "wants_budget", "room", "vendor", "budget"] (e.g. "without food" -> ["food"],
  "no budget" -> ["wants_budget", "budget"], "any room" -> ["room"]), else [].
- "question": the user's question if intent is "question", else null.
If "prior" is present, the user is answering a follow-up or modifying the open proposal:
keep prior values unless the new message changes or clears them. Never guess values the user
did not give. Reply with one JSON object."""

ClearableField = Literal["food", "wants_budget", "room", "vendor", "budget"]

_CLEAR_PATTERNS: list[tuple[re.Pattern[str], tuple[ClearableField, ...]]] = [
    (
        re.compile(
            r"\b(?:without|no|remove|skip|cancel|drop)\s+(?:any\s+)?(?:food|pizza|lunch|catering|meal)\b"
            r"|без\s+(?:їж\w*|харч\w*|піц\w*|обід\w*)",
            re.I,
        ),
        ("food", "vendor"),
    ),
    (
        re.compile(
            r"\b(?:without|no|remove|skip|cancel|drop)\s+(?:a\s+|any\s+)?(?:budget|expense(?:\s+request)?)\b"
            r"|без\s+(?:бюджет\w*|кошторис\w*|витрат\w*)",
            re.I,
        ),
        ("wants_budget", "budget"),
    ),
    (
        re.compile(
            r"\b(?:any\s+(?:free\s+)?room|no\s+specific\s+room|change\s+room)\b"
            r"|будь-як\w*\s+(?:вільн\w*\s+)?(?:кімнат\w*|переговор\w*)",
            re.I,
        ),
        ("room",),
    ),
    (
        re.compile(
            r"\b(?:any\s+vendor|no\s+specific\s+vendor)\b"
            r"|будь-як\w*\s+(?:постачальн\w*|заклад\w*)",
            re.I,
        ),
        ("vendor",),
    ),
]


_DATE_CUE = re.compile(
    r"\b(?:today|tonight|tomorrow|yesterday|monday|tuesday|wednesday|thursday|friday|saturday|"
    r"sunday|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|next\s+week|this\s+week|"
    r"сьогодні|завтра|післязавтра|понеділ\w*|вівтор\w*|серед\w*|четвер\w*|п['ʼ]?ятниц\w*|"
    r"субот\w*|неділ\w*|січн\w*|лют\w*|берез\w*|квіт\w*|трав\w*|черв\w*|лип\w*|серп\w*|"
    r"верес\w*|жовт\w*|листопад\w*|груд\w*)\b|\b20\d{2}-\d{2}-\d{2}\b|\b\d{1,2}[./]\d{1,2}\b",
    re.I,
)


def _explicit_clears(message: str) -> set[ClearableField]:
    out: set[ClearableField] = set()
    for pat, fields in _CLEAR_PATTERNS:
        if pat.search(message):
            out.update(fields)
    return out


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
    clear_fields: list[ClearableField] = Field(default_factory=list)
    question: str | None = Field(None, max_length=4000)

    @field_validator("food", "wants_budget", mode="before")
    @classmethod
    def _coerce_bool(cls, v):
        return False if v is None else v

    @field_validator("clear_fields", mode="before")
    @classmethod
    def _coerce_clear_fields(cls, v):
        if v is None:
            return []
        valid = {"food", "wants_budget", "room", "vendor", "budget"}
        if isinstance(v, list):
            return [x for x in v if x in valid]
        return []

    @field_validator("title", "vendor", "room", "question", mode="before")
    @classmethod
    def _empty_to_none(cls, v):
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @field_validator("date", mode="before")
    @classmethod
    def _date(cls, v):
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        date.fromisoformat(str(v).strip())
        return str(v).strip()

    @field_validator("start_time", mode="before")
    @classmethod
    def _time(cls, v):
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        s = str(v).strip()
        if re.fullmatch(r"\d:\d{2}(:\d{2})?", s):
            s = "0" + s
        t = time.fromisoformat(s)
        return f"{t.hour:02d}:{t.minute:02d}"


SLOTS = ("title", "date", "start_time", "duration_minutes", "attendees", "budget", "vendor", "room")


def extract(message: str, *, now: datetime, timezone: str, prior: dict[str, Any] | None) -> Intent:
    payload: dict[str, Any] = {
        "today": now.date().isoformat(),
        "weekday": now.strftime("%A"),
        "timezone": timezone,
        "message": message,
    }
    if prior:
        payload["prior"] = prior
    new = complete_json(SYSTEM, payload, Intent)
    # Small local LLMs sometimes copy payload["today"] into "date" even when the user
    # gave no date cue at all. Drop an unmentioned today-echo before merging/returning.
    if new.date == now.date().isoformat() and not _DATE_CUE.search(message):
        new = new.model_copy(update={"date": None})
    if prior:
        return merge(Intent.model_validate(prior), new, message=message)
    clears = set(new.clear_fields) | _explicit_clears(message)
    if clears:
        data = new.model_dump()
        if "food" in clears:
            data["food"] = False
            data["vendor"] = None
        if "wants_budget" in clears or "budget" in clears:
            data["wants_budget"] = False
            data["budget"] = None
        if "room" in clears:
            data["room"] = None
        if "vendor" in clears:
            data["vendor"] = None
        data["clear_fields"] = []
        return Intent.model_validate(data)
    return new


def merge(prior: Intent, new: Intent, *, message: str = "") -> Intent:
    """A follow-up answer or proposal modification keeps earlier slots unless cleared
    or unless the user clearly starts a different task."""
    clears = set(new.clear_fields) | _explicit_clears(message)
    fills = (
        any(getattr(new, k) is not None for k in SLOTS)
        or new.food
        or new.wants_budget
        or bool(clears)
    )
    if new.intent != prior.intent and not (new.intent == "question" and fills):
        return new
    data = prior.model_dump()
    for k in SLOTS:
        if getattr(new, k) is not None:
            data[k] = getattr(new, k)
    data["food"] = prior.food or new.food
    data["wants_budget"] = prior.wants_budget or new.wants_budget
    if "food" in clears:
        data["food"] = False
        data["vendor"] = None
    if "wants_budget" in clears or "budget" in clears:
        data["wants_budget"] = False
        data["budget"] = None
    if "room" in clears:
        data["room"] = None
    if "vendor" in clears:
        data["vendor"] = None
    data["clear_fields"] = []
    return Intent.model_validate(data)


def missing(intent: Intent) -> list[str]:
    need: tuple[str, ...]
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
