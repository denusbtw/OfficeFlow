"""Splitting documents, calling the embedding model, and what happens to a version when
indexing stops half-way."""

import uuid

import pytest

from app import manage
from app.config import get_settings
from app.db import get_sessionmaker
from app.evaluations.sandbox_platform import ALL_EMPLOYEE
from app.ingestion import pipeline
from app.ingestion.chunking import chunk
from app.models import Document, DocumentVersion
from app.providers import embeddings, llm
from tests.conftest import Api

TEXT = "# Meals\n\nThe company pays 300 UAH per person for food at team events."


# ------------------------------------------------------------------ chunks


def test_headings_make_the_path_and_code_does_not():
    text = "intro\n# A\none\n## B\ntwo\n```sh\n# comment\n~~~\n```\n# C ##\nthree"
    assert [(p.section, p.text.split("\n")[0]) for p in chunk(text, 200, 0)] == [
        ("", "intro"),
        ("A", "one"),
        ("A > B", "two"),
        ("C", "three"),
    ]
    # A shorter or different fence inside does not end the block.
    [only] = chunk("````\n```\n# not a heading\n~~~~\n````", 200, 0)
    assert "# not a heading" in only.text


@pytest.mark.parametrize("overlap", [0, 10, 40])
@pytest.mark.parametrize(
    "text",
    [
        "One two three. " * 40,
        "x" * 333,  # nothing to split at
        "Short one. " + "y" * 150 + " tail. Another sentence here.",
        "First paragraph is here.\n\n" * 12,
    ],
)
def test_pieces_fit_and_lose_nothing(text, overlap):
    pieces = chunk(text, 60, overlap)
    assert pieces and all(0 < len(p.text) <= 60 for p in pieces)
    if overlap == 0:
        assert "".join("".join(p.text.split()) for p in pieces) == "".join(text.split())
    else:
        joined = " ".join(p.text for p in pieces)
        assert all(word in joined for word in text.split() if len(word) <= 60)


def test_an_empty_document_has_no_pieces():
    assert chunk(" \n\n# Only a heading\n", 100, 10) == []


# ------------------------------------------------------------------ embedding model


class Model:
    def __init__(self, dimension):
        self.dimension = dimension
        self.asked: list = []
        self.broken = False

    def embed_documents(self, texts):
        self.asked.append(texts)
        if self.broken:
            raise ConnectionError("secret-host:11434 refused")
        return [[0.0] * self.dimension for _ in texts]

    def embed_query(self, text):
        return self.embed_documents(text)[0]


@pytest.fixture
def model(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "embedding_provider", "ollama")
    monkeypatch.setattr(s, "embedding_model", "mxbai-embed-large")
    monkeypatch.setattr(s, "llm_timeout", 0.05)
    m = Model(s.embedding_dimension)
    monkeypatch.setattr(embeddings, "get_embeddings", lambda: m)
    return m


def test_only_questions_carry_the_search_prefix(model, monkeypatch):
    embeddings.embed_query("meals")
    embeddings.embed_documents(["meals"])
    assert model.asked == [embeddings.MXBAI_QUERY_PREFIX + "meals", ["meals"]]
    monkeypatch.setattr(get_settings(), "embedding_model", "nomic-embed-text")
    embeddings.embed_query("meals")
    assert model.asked[-1] == "meals"


@pytest.mark.parametrize(
    "call", [lambda: embeddings.embed_query("a"), lambda: embeddings.embed_documents(["a"])]
)
def test_embedding_failures(model, call):
    model.broken = True
    with pytest.raises(embeddings.EmbeddingError) as failure:
        call()
    assert "secret-host" not in str(failure.value)  # the text is shown to people
    model.broken = False
    call()  # the failure did not keep the model locked

    model.dimension += 1
    with pytest.raises(embeddings.EmbeddingError, match="re-index"):
        call()

    slots = llm.gpu_semaphore()
    taken = 0
    while slots.acquire(blocking=False):
        taken += 1
    try:
        with pytest.raises(embeddings.EmbeddingError, match="busy"):
            call()
    finally:
        for _ in range(taken):
            slots.release()


# ------------------------------------------------------------------ versions


@pytest.fixture
def document(organizer):
    return uuid.UUID(organizer.upload("Meals", TEXT).json()["id"])


def add_pending(document_id):
    with get_sessionmaker()() as db:
        doc = db.get(Document, document_id)
        data = TEXT.replace("300", "350").encode()
        version = pipeline.create_pending_version(db, doc, "m.md", data, doc.created_by)
        db.commit()
        return version.id


def state(version_id):
    with get_sessionmaker()() as db:
        v = db.get(DocumentVersion, version_id)
        return v.status, v.error, db.get(Document, v.document_id).active_version_id == v.id


def test_a_crash_while_indexing_is_recorded_and_can_be_retried(document, monkeypatch):
    version = add_pending(document)

    def crash(*_a, **_kw):
        raise RuntimeError("password=hunter2")

    with monkeypatch.context() as m:
        m.setattr(pipeline.chunking, "chunk", crash)
        pipeline.process_version_background(document, version)
    assert state(version) == ("FAILED", "Background ingestion error: RuntimeError", False)

    with get_sessionmaker()() as db:
        doc = db.get(Document, document)
        assert pipeline.retry_version(db, doc, uuid.uuid4()) == (None, False)
        _, ready = pipeline.retry_version(db, doc)
        db.commit()
        assert ready
        assert pipeline.retry_version(db, doc) == (None, False)  # nothing failed any more
    assert state(version) == ("READY", None, True)


def test_background_indexing_ignores_what_is_no_longer_waiting(document, organizer, admin):
    pipeline.process_version_background(document, uuid.uuid4())
    pipeline.process_version_background(uuid.uuid4(), add_pending(document))
    version = add_pending(document)
    assert admin.delete(f"knowledge/documents/{document}").status_code == 204
    pipeline.process_version_background(document, version)
    assert state(version)[0] == "PENDING"


def test_a_version_without_text_or_file_fails_with_a_reason(document):
    version = add_pending(document)
    with get_sessionmaker()() as db:
        db.get(DocumentVersion, version).content = None
        db.commit()
    pipeline.process_version_background(document, version)
    status, error, active = state(version)
    assert (status, active) == ("FAILED", False) and "no longer stored" in error


def test_a_failed_reindex_keeps_the_version_that_works(document, monkeypatch):
    with get_sessionmaker()() as db:
        doc = db.get(Document, document)

        def offline(_texts):
            raise embeddings.EmbeddingError("offline")

        with monkeypatch.context() as m:
            m.setattr(pipeline, "embed_documents", offline)
            version, ok = pipeline.reindex(db, doc)
        assert (version.status, version.error, ok) == ("READY", "offline", False)
        assert pipeline.reindex(db, doc) == (version, True)
        doc.status = "ARCHIVED"
        assert pipeline.reindex(db, doc) == (None, False)


def test_expire_reports_what_it_did(capsys):
    manage.expire()
    assert capsys.readouterr().out.splitlines() == [
        "expired 0 proposal(s)",
        "purged 0 deleted document(s)",
    ]


def test_erasing_a_person_removes_their_conversations_only(app, platform, organizer, capsys):
    from sqlalchemy import text

    other = Api(app, platform, ALL_EMPLOYEE)
    for person in (organizer, other):
        person.ask(person.conversation(), "Plan a party tomorrow at 10:00 for 5 people")
    organizer.upload("Meals", TEXT)
    me = platform.sessions[organizer.token]["user_id"]
    with get_sessionmaker()() as db:
        before = db.scalar(text("select count(distinct thread_id) from checkpoints"))
        manage.erase(str(me))
        after = db.scalar(text("select count(distinct thread_id) from checkpoints"))
    assert before - after == 1
    assert "erased 1 conversation(s)" in capsys.readouterr().out
    assert organizer.get("ai/conversations").json() == []
    assert len(other.get("ai/conversations").json()) == 1
    assert len(organizer.get("knowledge/documents").json()) == 1
