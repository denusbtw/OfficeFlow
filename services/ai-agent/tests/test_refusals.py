"""Wrong input to the knowledge API, to files, to declared module tools and to the
intent: each is refused with a reason, and nothing is changed."""

import io
import uuid
import zipfile

import pytest

from app.agents import intent as intents
from app.agents.intent import Intent
from app.config import get_settings
from app.ingestion import extract, pipeline
from app.providers.embeddings import EmbeddingError
from app.providers.llm import LLMError
from app.tools import catalog

TEXT = "# Meals\n\nThe company pays 300 UAH per person for food at team events."
NOBODY = str(uuid.uuid4())


def code(r, status):
    assert r.status_code == status, r.text
    return r.json()["error"]["code"]


# ------------------------------------------------------------------ knowledge


def test_a_document_needs_a_complete_audience(organizer, admin):
    for bad in (
        {"visibility": "ROLES"},
        {"visibility": "ROLES", "allowed_roles": "emperor"},
        {"visibility": "DEPARTMENTS"},
        {"visibility": "DEPARTMENTS", "department_ids": "not-an-id"},
    ):
        assert admin.upload("Meals", TEXT, **bad).status_code == 422, bad
    assert organizer.upload("Meals", TEXT, approved=True).status_code == 403
    assert admin.get("knowledge/documents").json() == []


def test_a_document_changes_its_audience_whole_or_not_at_all(admin, organizer, employee):
    url = f"knowledge/documents/{admin.upload('Meals', TEXT).json()['id']}"
    assert admin.patch(url, {"title": None}).status_code == 422
    assert admin.patch(url, {"visibility": "ROLES"}).status_code == 422
    assert admin.get(url).json()["visibility"] == "ORGANIZATION"

    hr = {"visibility": "ROLES", "allowed_roles": ["org_admin"]}
    assert admin.patch(url, hr).status_code == 200
    assert employee.get(url).status_code == 404
    department = {"visibility": "DEPARTMENTS", "department_ids": [NOBODY]}
    shown = admin.patch(url, department).json()
    assert (shown["allowed_roles"], shown["department_ids"]) == ([], [NOBODY])
    shown = admin.patch(url, hr).json()
    assert (shown["allowed_roles"], shown["department_ids"]) == (["org_admin"], [])
    shown = admin.patch(url, {"visibility": "ORGANIZATION"}).json()
    assert (shown["allowed_roles"], shown["department_ids"]) == ([], [])
    # Someone else's document.
    assert organizer.patch(url, {"title": "Mine now"}).status_code == 403
    assert organizer.patch(url, {"approved": True}).status_code == 403
    assert organizer.delete(url).status_code == 403
    assert organizer.post("knowledge/reindex").status_code == 403


@pytest.mark.parametrize("later", [False, True])
def test_a_bad_file_stores_nothing(admin, monkeypatch, later):
    r = admin.upload("Virus", b"MZ", filename="a.exe", async_ingest=later)
    assert code(r, 422) == "unsupported_file"
    assert admin.get("knowledge/documents").json() == []
    url = f"knowledge/documents/{admin.upload('Meals', TEXT).json()['id']}"
    form = {"data": {"async_ingest": str(later).lower()}}
    r = admin.post(f"{url}/versions", files={"file": ("a.exe", b"MZ")}, **form)
    assert code(r, 422) == "unsupported_file"
    monkeypatch.setattr(get_settings(), "max_upload_bytes", 100)
    r = admin.post(f"{url}/versions", files={"file": ("a.md", b"x" * 101)}, **form)
    assert code(r, 413) == "file_too_large"
    assert len(admin.get(url).json()["versions"]) == 1


def test_a_document_waits_for_the_model_and_keeps_the_version_that_works(admin, monkeypatch):
    url = f"knowledge/documents/{admin.upload('Meals', TEXT).json()['id']}"
    assert code(admin.post(f"{url}/retry"), 422) == "nothing_to_retry"

    def offline(_texts):
        raise EmbeddingError("Embedding call failed: ConnectionError")

    with monkeypatch.context() as m:
        m.setattr(pipeline, "embed_documents", offline)
        assert code(admin.upload("Second", TEXT), 422) == "extraction_failed"
        assert code(admin.post(f"{url}/reindex"), 422) == "reindex_failed"
        r = admin.post(f"{url}/versions", files={"file": ("b.md", TEXT.encode())})
        assert r.status_code == 422
        m.setattr(get_settings(), "chunking_version", "next")
        done = admin.post("knowledge/reindex").json()
        assert (done["reindexed"], done["failed"]) == (0, 1)
    assert admin.get(url).json()["active_version"]["status"] == "READY"
    active = admin.get("knowledge/documents", params={"status": "ACTIVE"}).json()
    assert [d["title"] for d in active] == ["Meals"]
    assert admin.get("knowledge/documents", params={"status": "ARCHIVED"}).json() == []


# ------------------------------------------------------------------ files


def archive(**files) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name.replace("__", "/"), data)
    return out.getvalue()


@pytest.mark.parametrize(
    ("name", "data", "why"),
    [
        ("", b"x", "name is required"),
        ("x" * 300 + ".md", b"x", "name is required"),
        ("noextension", b"x", "Only"),
        ("a.md", b"", "empty"),
        ("a.md", b"a\x00b", "Binary"),
        ("a.txt", b"\xff\xfe\xfa", "UTF-8"),
        ("a.pdf", b"hello", "not a PDF"),
        ("a.docx", b"hello", "not a DOCX"),
        ("a.docx", b"PK\x03\x04 cut off", "not a DOCX"),
        ("a.docx", archive(readme="x"), "not a DOCX"),
        ("a.docx", archive(**{"word__document.xml": "x", "word__vbaProject.bin": "x"}), "macros"),
    ],
)
def test_files_are_judged_by_their_content(name, data, why):
    with pytest.raises(extract.RejectedFile, match=why):
        extract.validate(name, data)


def test_archives_that_unpack_too_far_are_refused(monkeypatch):
    document = archive(**{"word__document.xml": "x" * 5000, "a": "", "b": ""})
    with monkeypatch.context() as m:
        m.setattr(extract, "MAX_DOCX_XML", 4999)
        with pytest.raises(extract.RejectedFile, match="too large"):
            extract.validate("a.docx", document)
    monkeypatch.setattr(extract, "MAX_DOCX_ENTRIES", 2)
    with pytest.raises(extract.RejectedFile, match="too large"):
        extract.validate("a.docx", document)


def test_unreadable_and_endless_documents_fail_with_a_reason(monkeypatch):
    def read(name, data):
        return extract.extract(extract.validate(name, data), data)

    assert read("a.md", b"\xef\xbb\xbfone\r\ntwo\rthree") == "one\ntwo\nthree"
    for name, data in (
        ("a.pdf", b"%PDF-1.7 broken"),
        ("a.docx", archive(**{"word__document.xml": "<broken"})),
    ):
        with pytest.raises(extract.ExtractionError, match="Could not read"):
            read(name, data)
    with pytest.raises(extract.ExtractionError, match="No extractable text"):
        read("a.md", b"  \n ")
    monkeypatch.setattr(get_settings(), "max_extracted_chars", 5)
    with pytest.raises(extract.ExtractionError, match="exceeds 5"):
        read("a.md", b"abcdef")
    budget = extract._Budget(max_chars=5)
    with pytest.raises(extract.ExtractionError, match="exceeds 5"):
        budget.add("abcdef")
    budget.deadline = 0
    with pytest.raises(extract.ExtractionError, match="too long"):
        budget.check()


# ------------------------------------------------------------------ module tools

TOOL = {
    "module_id": "visitor_log",
    "name": "find_visitor",
    "description": "Find a visitor",
    "method": "GET",
    "path": "/api/v1/visitor-log/entries/{entry_id}",
}
FIELD = {"name": "day", "type": "date", "description": "Day"}


@pytest.mark.parametrize(
    "bad",
    [
        {"name": "Drop Table"},
        {"module_id": "../x"},
        {"method": None},
        {"method": "TRACE"},
        {"side_effect": "write"},
        {"path": None},
        {"path": "/internal/x"},
        {"path": "/api/v1/../admin"},
        {"path": "/api/v1/a?x=1"},
        {"path": "/api/v1/{a}/{a}"},
        {"description": " "},
        {"required_permission": "everything"},
        {"parameters": {"day": "date"}},
        {"parameters": ["day"]},
        {"parameters": [FIELD, FIELD]},
        {"parameters": [{**FIELD, "name": "a b"}]},
        {"parameters": [{**FIELD, "type": "file"}]},
        {"parameters": [{**FIELD, "description": ""}]},
    ],
)
def test_an_unsafe_tool_declaration_is_dropped_and_the_others_stay(bad):
    good = catalog.parse_dynamic_tools([{**TOOL, **bad}, "not an object", TOOL])  # type: ignore[list-item]
    assert list(good) == ["find_visitor"]
    # The placeholder is a parameter even when the module did not declare it.
    [entry] = good["find_visitor"].parameters
    assert (entry.name, entry.required) == ("entry_id", True)


@pytest.mark.parametrize("value", [None, "../../admin", "a/b", "a\\b", "not-an-id"])
def test_ids_in_a_path_are_ids(value):
    with pytest.raises(ValueError):
        catalog.validate_path_param("entry_id", value)


def test_other_path_values_are_ids_or_short_names():
    assert catalog.validate_path_param("entry_id", NOBODY) == NOBODY
    assert catalog.validate_path_param("section", "front-desk") == "front-desk"
    with pytest.raises(ValueError):
        catalog.validate_path_param("section", "front desk?")


# ------------------------------------------------------------------ intent


def test_what_a_small_model_writes_is_cleaned():
    it = Intent.model_validate(
        {"food": None, "title": " ", "date": "", "start_time": "9:30", "clear_fields": None}
    )
    assert (it.food, it.title, it.date, it.start_time) == (False, None, None, "09:30")
    assert Intent(clear_fields=["room", "weather"]).clear_fields == ["room"]  # type: ignore[list-item]
    assert Intent(clear_fields="room").clear_fields == []  # type: ignore[arg-type]
    assert Intent(start_time=" ").start_time is None
    for bad in ({"date": "tomorrow"}, {"start_time": "noon"}):
        with pytest.raises(ValueError):
            Intent.model_validate(bad)


PLAN = Intent(
    intent="plan_event",
    title="Party",
    date="2027-01-10",
    start_time="10:00",
    attendees=12,
    budget=500,
    wants_budget=True,
    food=True,
    vendor="Pizzeria",
    room="Blue",
)


@pytest.mark.parametrize(
    ("taken_back", "empty"),
    [
        ("food", {"food", "vendor"}),
        ("vendor", {"vendor"}),
        ("room", {"room"}),
        ("budget", {"budget", "wants_budget"}),
        ("wants_budget", {"budget", "wants_budget"}),
    ],
)
def test_taking_something_back_leaves_the_rest(monkeypatch, taken_back, empty):
    change = Intent(intent="plan_event", clear_fields=[taken_back])
    merged = intents.merge(PLAN, change)
    # The same words in a first message.
    first = PLAN.model_copy(update={"clear_fields": [taken_back]})
    monkeypatch.setattr(intents, "complete_json", lambda *_a: first)
    from datetime import UTC, datetime

    alone = intents.extract("x", now=datetime(2026, 12, 1, tzinfo=UTC), timezone="UTC", prior=None)
    for got in (merged, alone):
        assert got.clear_fields == []
        changed = {k for k, v in got.model_dump().items() if v != getattr(PLAN, k)}
        assert changed == empty
        assert not any(getattr(got, k) for k in empty)


def test_missing_details_depend_on_the_task():
    assert intents.missing(Intent(intent="question")) == []
    assert intents.missing(Intent(intent="find_room")) == ["date", "start_time"]
    no_amount = PLAN.model_copy(update={"budget": None, "attendees": None})
    assert intents.missing(no_amount) == ["attendees", "budget"]


# ------------------------------------------------------------------ conversation


def test_a_failing_model_ends_the_run_with_its_reason(organizer, monkeypatch):
    def fail(*_a, **_kw):
        raise LLMError("The model answered with invalid JSON")

    monkeypatch.setattr(intents, "complete_json", fail)
    run = organizer.ask(organizer.conversation(), "Plan a party tomorrow at 10:00 for 5")["run"]
    assert run["status"] == "FAILED" and run["error_code"] == LLMError.code
