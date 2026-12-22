"""Answers are checked against their sources, not only for well-formed citations."""

import json
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from pydantic import ValidationError

from app import rag
from app.grounding import check_answer, figures, quote_is_verbatim
from app.providers import llm
from tests.test_final_features import _parse_sse

POLICY = "# Meal policy\n\nThe company pays up to 300 UAH per person for team event food."
FAQ = "# Food FAQ\n\nThe company pays up to 500 UAH per person for team event food."
QUESTION = "How much does the company pay for team event food per person?"


# ---------------------------------------------------------------- the checker


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("10,000 UAH", {"10000"}),
        ("10 000 грн", {"10000"}),
        ("10\u00a0000 грн", {"10000"}),
        ("10000.00", {"10000"}),
        ("12,50 and 12.5", {"12.5"}),
        ("10:00 or 18:30", {"10", "18:30"}),
        ("300-500", {"300", "500"}),
        ("two days, п'ять днів", {"2", "5"}),
        ("see [S1] and [S2, S3]", set()),
        ("25 12", {"25", "12"}),
    ],
)
def test_figures_are_compared_by_value(text, expected):
    assert figures(text) == expected


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        ("The company pays up to 300 UAH per person.", "SUPPORTED"),
        ("The company pays up to 350 UAH per person.", "REJECTED"),
        ("The company pays 300 UAH. Tips of 10% are added.", "REJECTED"),
        # The question's own figure next to the rule is not a new claim...
        ("No: 800 UAH is above the limit of 300 UAH per person.", "SUPPORTED"),
        # ...but alone it would confirm something the source never says.
        ("Yes, the company pays 800 UAH per person.", "REJECTED"),
        ("Employees enjoy unlimited catering with colleagues abroad.", "PARTIAL"),
        ("Компанія сплачує до 300 грн на особу.", "FIGURES_ONLY"),
        ("", "REJECTED"),
    ],
)
def test_answer_status(answer, status):
    question = "May I spend 800 UAH per person on team event food?"
    assert check_answer(answer, [POLICY], question).status == status


def test_quotes_must_come_from_the_source():
    assert quote_is_verbatim("pays up to 300 UAH per person", POLICY)
    assert quote_is_verbatim("**The company pays** up to 300 UAH  per person…", POLICY)
    assert not quote_is_verbatim("pays up to 500 UAH per person", POLICY)
    assert not quote_is_verbatim("Catering is free for all employees", POLICY)
    assert not quote_is_verbatim("", POLICY)


@pytest.mark.parametrize(
    "change",
    [
        {"insufficient": "false"},  # bool("false") is True
        {"insufficient": 0},
        {"insufficient": None},
        {"conflict": "no"},
        {"answer": None},
        {"evidence": "S1"},
        {"evidence": ["S1"]},
    ],
)
def test_malformed_model_replies_are_not_coerced(change):
    good: dict[str, Any] = {
        "insufficient": False,
        "evidence": [{"ref": "S1", "quote": "q"}],
        "answer": "a",
        "conflict": False,
        "conflict_note": None,
    }
    rag.AnswerOut.model_validate_json(json.dumps(good))
    with pytest.raises(ValidationError):
        rag.AnswerOut.model_validate_json(json.dumps(good | change))
    with pytest.raises(ValidationError):
        rag.AnswerOut.model_validate_json(json.dumps({k: good[k] for k in good if k not in change}))


# ---------------------------------------------------------------- the assistant


class ScriptedModel(BaseChatModel):
    """Classifies every message as a question, then plays back the given replies."""

    supports_token_streaming: bool = True
    replies: list[dict[str, Any]] = []
    tokens: list[str] = []
    prompts: list[str] = []

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs):
        system = str(messages[0].content)
        if "TASK: extract_intent" in system:
            question = json.loads(str(messages[-1].content))["message"]
            out: dict[str, Any] = {"intent": "question", "question": question}
        else:
            self.prompts.append(system)
            out = self.replies.pop(0)
        return ChatResult(generations=[ChatGeneration(message=AIMessage(json.dumps(out)))])

    def _stream(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs):
        for tok in self.tokens:
            yield ChatGenerationChunk(message=AIMessageChunk(content=tok))


def reply(answer: str, quote: str, **extra: Any) -> dict[str, Any]:
    return {
        "insufficient": False,
        "evidence": [{"ref": "S1", "quote": quote}],
        "answer": answer,
        "conflict": False,
        "conflict_note": None,
        **extra,
    }


RIGHT = reply("Up to 300 UAH per person for team event food.", "pays up to 300 UAH per person")
WRONG = reply("Up to 900 UAH per person for team event food.", "pays up to 300 UAH per person")


@pytest.fixture
def searches(monkeypatch):
    calls: list[str] = []
    real = rag.search_with_meta

    def counting(db, access, question):
        calls.append(question)
        return real(db, access, question)

    monkeypatch.setattr(rag, "search_with_meta", counting)
    return calls


def upload(admin, title: str, text: str, **meta: Any) -> None:
    r = admin.upload(title, text, **meta)
    assert r.status_code == 201, r.text


def ask(user, question: str = QUESTION) -> dict[str, Any]:
    conv = user.conversation()
    r = user.post(f"ai/conversations/{conv}/messages", {"content": question})
    assert r.status_code == 201, r.text
    return r.json()["message"]["data"]["answer"]


def stream(user, question: str = QUESTION) -> tuple[list[tuple[str, dict]], dict[str, Any]]:
    conv = user.conversation()
    r = user.post(f"ai/conversations/{conv}/messages/stream", {"content": question})
    events = _parse_sse(r.text)
    done = next(p for name, p in events if name == "done")
    return events, done


def visible(events: list[tuple[str, dict]]) -> str:
    return "".join(p["text"] for name, p in events if name == "delta")


def test_wrong_figure_is_corrected_once_on_the_same_evidence(admin, employee, searches):
    upload(admin, "Meal policy", POLICY, kind="POLICY", approved=True)
    llm.OVERRIDE = model = ScriptedModel(replies=[WRONG, RIGHT], prompts=[])
    a = ask(employee)
    assert a["answer"].startswith("Up to 300 UAH") and a["grounded"] is True
    assert a["grounding"]["status"] == "SUPPORTED"
    assert a["citations"][0]["quote"] == "pays up to 300 UAH per person"
    assert "900" in model.prompts[1] and "rejected" in model.prompts[1]
    assert len(searches) == 1


def test_answer_with_a_wrong_figure_is_withheld(admin, employee):
    upload(admin, "Meal policy", POLICY, kind="POLICY", approved=True)
    llm.OVERRIDE = ScriptedModel(replies=[WRONG, WRONG])
    a = ask(employee)
    assert a["abstained"] is True and a["grounded"] is False
    assert "900" not in a["answer"] and a["citations"] == []
    assert a["grounding"]["claims"][0]["unknown_figures"] == ["900"]


@pytest.mark.parametrize("word", ["Yes", "yes.", "Так", "Ні!"])
def test_a_verdict_alone_is_completed_with_the_rule(admin, employee, word):
    upload(admin, "Meal policy", POLICY, kind="POLICY", approved=True)
    quote = "The company pays up to 300 UAH per person"
    llm.OVERRIDE = ScriptedModel(replies=[reply(word, quote)])
    out = ask(employee)
    assert out["grounded"] and out["answer"] == f"{word.rstrip('.!')}. {quote}"
    # Nothing proves it: the verdict is not shown at all.
    llm.OVERRIDE = ScriptedModel(replies=[reply(word, "Everything is free")])
    assert ask(employee)["abstained"]


def test_valid_citation_with_an_invented_quote_is_not_evidence(admin, employee):
    upload(admin, "Meal policy", POLICY, kind="POLICY", approved=True)
    llm.OVERRIDE = ScriptedModel(replies=[reply("Food is free.", "Food is free for everybody")])
    a = ask(employee)
    assert a["abstained"] is True and a["dropped_citations"] == ["S1"]


def test_streamed_text_is_provisional_and_replaced_when_the_check_fails(admin, employee, searches):
    upload(admin, "Meal policy", POLICY, kind="POLICY", approved=True)
    llm.OVERRIDE = ScriptedModel(tokens=["Up to ", "900 UAH per person [S1]."], replies=[RIGHT])
    events, done = stream(employee)
    assert "900 UAH" in visible(events)
    assert all(p["provisional"] for name, p in events if name == "delta")
    assert [p["status"] for n, p in events if n == "status"][-2:] == ["STREAMING", "VERIFYING"]
    assert done["message"]["content"].startswith("Up to 300 UAH")
    assert "900" not in json.dumps(done["message"]["data"]["answer"]["answer"])
    assert len(searches) == 1  # the correction reused the retrieved evidence


def test_buffered_fallback_retrieves_once(admin, employee, searches):
    upload(admin, "Meal policy", POLICY, kind="POLICY", approved=True)
    _, done = stream(employee)
    assert done["streaming_mode"] == "buffered" and done["message"]["data"]["answer"]["grounded"]
    assert len(searches) == 1


def test_streaming_reports_conflicts_without_leaking_the_protocol(admin, employee):
    upload(admin, "Meal policy", POLICY, kind="POLICY", approved=True)
    upload(admin, "Food FAQ", FAQ, kind="FAQ")
    llm.OVERRIDE = ScriptedModel(
        tokens=[
            "Up to 300 UAH ",
            "per person for team event food [S1, S2].",
            "\nCONF",
            "LICT: the FAQ says ",
            "500 UAH.",
        ]
    )
    events, done = stream(employee)
    a = done["message"]["data"]["answer"]
    assert a["conflict"] is True and a["conflict_note"] == "the FAQ says 500 UAH."
    assert {c["title"] for c in a["citations"]} == {"Meal policy", "Food FAQ"}
    assert "CONF" not in visible(events) and "CONF" not in a["answer"]


@pytest.mark.parametrize(
    ("tokens", "shown"),
    [
        (["INSUFF", "ICIENT_EVIDENCE"], ""),
        (["In", " short: up to 300 UAH [S1]."], "In short: up to 300 UAH [S1]."),
        (["Up to 300 UAH [S1].\n", "Conf", "erence food too."], None),
        (["Up to 300 UAH [S1].\nCON"], None),  # held back, then released at the end
    ],
)
def test_held_back_text_is_released_when_it_is_ordinary(admin, employee, tokens, shown):
    upload(admin, "Meal policy", POLICY, kind="POLICY", approved=True)
    llm.OVERRIDE = ScriptedModel(tokens=tokens)
    events, _ = stream(employee)
    assert visible(events) == ("".join(tokens) if shown is None else shown)
