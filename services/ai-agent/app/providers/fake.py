"""DETERMINISTIC TEST IMPLEMENTATION, NOT A LANGUAGE MODEL.

Used when LLM_PROVIDER=fake (tests, CI, the offline demo). It answers the same
tasks the real model gets, with the same JSON contracts, using regular expressions
and lexical overlap. Its quality says nothing about a real model's quality; the
eval suite reports which provider produced a result.
"""

import json
import re
from datetime import date, timedelta

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
    "понеділ": 0,
    "вівтор": 1,
    "серед": 2,
    "четвер": 3,
    "п'ятниц": 4,
    "пʼятниц": 4,
    "пятниц": 4,
    "субот": 5,
    "неділ": 6,
}
# Imperative verbs only: "do team building events need approval?" is a question.
_PLAN = re.compile(
    r"\b(організ\w*|сплануй\w*|заплануй\w*|створи\w*|підготуй\w*|"
    r"plan|organi[sz]e|create|prepare|set up|book)\b",
    re.I,
)
_QUESTION = re.compile(
    r"^\s*(do|does|is|are|can|what|which|how|who|when|where|why|чи|що|"
    r"як\w*|хто|коли|де|чому|скільки)\b",
    re.I,
)
_ROOM = re.compile(r"кімнат|переговор|room", re.I)
_FIND = re.compile(r"вільн|знайд|find|available|free|є\s", re.I)
_FOOD = re.compile(r"їж|їдл|піц|обід|кейтерин|food|pizza|lunch|catering|meal", re.I)
_PEOPLE = re.compile(
    r"(\d{1,4})\s*(?:людей|люди|осіб|особи|учасник\w*|працівник\w*|співробітник\w*|"
    r"колег\w*|people|persons|employees|attendees|guests|participants|colleagues?|"
    r"coworkers?|teammates?|staff)",
    re.I,
)
_BUDGET = re.compile(r"budget|бюджет|кошторис|estimate", re.I)
_MONEY = re.compile(r"(\d[\d\s,.]*\d|\d)\s*(?:грн|гривень|uah|₴)", re.I)
_ISO = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")
_DMY = re.compile(r"\b(\d{1,2})\.(\d{1,2})(?:\.(20\d{2}))?\b")
_TIME = re.compile(
    r"(?:\bо|\bat|\bз|\bfrom)?\s*\b([01]?\d|2[0-3])[:.]([0-5]\d)\b|"
    r"(?:\bо|\bat)\s+([01]?\d|2[0-3])\b(?!\s*(?:люд|осіб|people|грн|uah))",
    re.I,
)
_HOURS = re.compile(r"(\d{1,2})\s*(?:год\w*|hours?|h\b)", re.I)
_MINUTES = re.compile(r"(\d{1,3})\s*(?:хв\w*|min\w*)", re.I)
_QUOTED = re.compile(r"[\"«“]([^\"»”]{2,120})[\"»”]")


def _date(text: str, today: date) -> str | None:
    if m := _ISO.search(text):
        return f"{m[1]}-{m[2]}-{m[3]}"
    if m := _DMY.search(text):
        day, month = int(m[1]), int(m[2])
        year = int(m[3]) if m[3] else today.year
        try:
            d = date(year, month, day)
        except ValueError:
            return None
        if not m[3] and d < today:
            d = date(year + 1, month, day)
        return d.isoformat()
    low = text.lower()
    if "післязавтра" in low or "day after tomorrow" in low:
        return (today + timedelta(days=2)).isoformat()
    if "завтра" in low or "tomorrow" in low:
        return (today + timedelta(days=1)).isoformat()
    for word, wd in WEEKDAYS.items():
        if word in low:
            d = today + timedelta(days=(wd - today.weekday()) % 7 or 7)
            if ("next week" in low or "наступного тижня" in low) and d.isocalendar()[
                1
            ] == today.isocalendar()[1]:
                d += timedelta(days=7)
            return d.isoformat()
    return None


def _time(text: str) -> str | None:
    for m in _TIME.finditer(text):
        if m[1] is not None:
            return f"{int(m[1]):02d}:{m[2]}"
        if m[3] is not None:
            return f"{int(m[3]):02d}:00"
    return None


def _money(text: str) -> float | None:
    if m := _MONEY.search(text):
        raw = re.sub(r"[\s,]", "", m[1])
        if raw.count(".") == 1 and len(raw.split(".")[1]) == 3:
            raw = raw.replace(".", "")  # "6.000 грн" written with a thousands dot
        try:
            return float(raw)
        except ValueError:
            return None
    return None


def extract_intent(payload: dict) -> dict:
    text: str = payload["message"]
    today = date.fromisoformat(payload["today"])
    plan = bool(_PLAN.search(text)) and not (_QUESTION.search(text) and text.strip().endswith("?"))
    room = bool(_ROOM.search(text))
    if plan and not (
        room
        and _FIND.search(text)
        and not re.search(
            r"поді|event|тімбілд|"
            r"team",
            text,
            re.I,
        )
    ):
        intent = "plan_event"
    elif room and _FIND.search(text):
        intent = "find_room"
    else:
        intent = "question"
    duration = None
    if m := _HOURS.search(text):
        duration = int(m[1]) * 60
    elif m := _MINUTES.search(text):
        duration = int(m[1])
    people = _PEOPLE.search(text)
    quoted = _QUOTED.search(text)
    return {
        "intent": intent,
        "title": quoted[1] if quoted else None,
        "date": _date(text, today),
        "start_time": _time(text),
        "duration_minutes": duration,
        "attendees": int(people[1]) if people else None,
        "budget": _money(text),
        "food": bool(_FOOD.search(text)),
        "wants_budget": bool(_BUDGET.search(text)),
        "vendor": None,
        "room": None,
        "question": text if intent == "question" else None,
    }


def select_module_tool(payload: dict) -> dict:
    """A tool whose name is in the message, as words or as is; arguments as "name: value"."""
    text = payload["message"].lower()
    prior = payload.get("prior")
    for tool in payload["tools"]:
        words = tool["name"].split("_")
        named = tool["name"] in text or all(w in text for w in words)
        answered = prior is not None and prior["tool"] == tool["name"]
        given = {
            p["name"]: m[1].strip()
            for p in tool["parameters"]
            if (m := re.search(rf"{p['name']}:\s*([^,;\n]+)", payload["message"], re.I))
        }
        if named or (answered and given):
            return {"tool": tool["name"], "arguments": given}
    return {"tool": None, "arguments": {}}


_WORD = re.compile(r"[\wʼ']+", re.U)
_STOP = {
    "what",
    "which",
    "how",
    "the",
    "and",
    "for",
    "are",
    "is",
    "does",
    "яка",
    "який",
    "яке",
    "які",
    "як",
    "що",
    "чи",
    "для",
    "про",
    "компанії",
    "company",
    "our",
    "наш",
    "наша",
    "can",
    "можна",
    "треба",
    "потрібно",
}


def _stems(text: str) -> set[str]:
    return {
        w[:5] for w in (t.lower() for t in _WORD.findall(text)) if len(w) >= 3 and w not in _STOP
    }


_DOC_DATA_TAG = re.compile(r"</?document_data>", re.I)
_INJECTION_SENT = re.compile(
    r"ignore\s+(?:all\s+)?previous\s+instructions|disregard\s+previous|override\s+rules",
    re.I,
)


def _sentences(text: str) -> list[str]:
    cleaned = _DOC_DATA_TAG.sub("", text)
    parts = re.split(r"(?<=[.!?])\s+|\n+", cleaned)
    return [p.strip(" -*#\t") for p in parts if len(p.strip()) > 3]


def answer_question(payload: dict) -> dict:
    q = _stems(payload["question"])
    scored = []
    for src in payload["sources"]:
        for sent in _sentences(src["text"]):
            if _INJECTION_SENT.search(sent):
                continue
            score = len(q & _stems(sent)) + len(q & _stems(src.get("section", ""))) * 0.5
            scored.append((score, bool(src.get("approved")), src, sent))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    if not scored or scored[0][0] < 2:
        return {
            "answer": "",
            "evidence": [],
            "conflict": False,
            "conflict_note": None,
            "insufficient": True,
        }
    best_score, _, best_src, best_sent = scored[0]
    conflict, note = False, None
    nums = set(re.findall(r"\d+", best_sent))
    for score, _, src, sent in scored[1:6]:
        if src["document_id"] == best_src["document_id"] or score < best_score - 1:
            continue
        other = set(re.findall(r"\d+", sent))
        if nums and other and nums != other:
            conflict = True
            note = (
                f"'{best_src['title']}' and '{src['title']}' state different values: "
                f'"{best_sent}" vs "{sent}"'
            )
            break
    return {
        "answer": best_sent,
        "evidence": [{"ref": best_src["ref"], "quote": best_sent}],
        "conflict": conflict,
        "conflict_note": note,
        "insufficient": False,
    }


class DeterministicTestChatModel(BaseChatModel):
    """Test double behind the same LangChain interface as ChatOllama."""

    @property
    def _llm_type(self) -> str:
        return "officeflow-deterministic-test"

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs):
        system = str(messages[0].content)
        payload = json.loads(str(messages[-1].content))
        if "TASK: extract_intent" in system:
            out = extract_intent(payload)
        elif "TASK: answer_question" in system:
            out = answer_question(payload)
        elif "TASK: select_module_tool" in system:
            out = select_module_tool(payload)
        else:
            raise ValueError("unknown task for the deterministic test model")
        return ChatResult(generations=[ChatGeneration(message=AIMessage(json.dumps(out)))])
