"""Regression tests of the internal security review (audit/security-review.md)."""

import io
import threading
import time
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor

import docx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.agents import service
from app.config import get_settings
from app.db import get_engine
from app.errors import ApiError
from app.ingestion import extract
from app.ingestion.extract import ExtractionError, RejectedFile
from app.main import create_app
from tests.conftest import ADMIN, Api
from tests.test_agent import propose, setup_org

LINE = b"BT /F1 12 Tf (hello world hello) Tj ET\n"
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def make_pdf(content: bytes, pages: int = 1) -> bytes:
    """All pages share one compressed content stream."""
    kids = b" ".join(b"%d 0 R" % (5 + i) for i in range(pages))
    packed = zlib.compress(content, 9)
    page = (
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 600 800]"
        b"/Resources<</Font<</F1 3 0 R>>>>/Contents 4 0 R>>"
    )
    objs = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Count %d/Kids[%s]>>" % (pages, kids),
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
        b"<</Length %d/Filter/FlateDecode>>stream\n" % len(packed) + packed + b"\nendstream",
        *[page] * pages,
    ]
    out, offsets = b"%PDF-1.4\n", []
    for i, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj" % i + obj + b"endobj\n"
    xref = b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    xref += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    end = b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (len(objs) + 1, len(out))
    return out + xref + end


def make_docx(body: str, styles=lambda xml: xml) -> bytes:
    empty, out = io.BytesIO(), io.BytesIO()
    docx.Document().save(empty)
    with zipfile.ZipFile(empty) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name in src.namelist():
            data = src.read(name)
            if name == "word/document.xml":
                data = f"<w:document {W}><w:body>{body}</w:body></w:document>".encode()
            if name == "word/styles.xml":
                data = styles(data)
            z.writestr(name, data)
    return out.getvalue()


def cell(text: str, props: str = "") -> str:
    return f"<w:tc><w:tcPr>{props}</w:tcPr><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:tc>"


def table(*rows: str) -> str:
    return "<w:tbl><w:tblPr/><w:tblGrid/>" + "".join(f"<w:tr>{r}</w:tr>" for r in rows) + "</w:tbl>"


def read(name: str, data: bytes) -> str:
    return extract.extract(extract.validate(name, data), data)


# ------------------------------------------------------------------ uploaded files
def test_docx_cell_span_cannot_multiply_the_text():
    wide = table(cell("meals", '<w:gridSpan w:val="300000"/>') + cell("300 UAH"))
    started = time.monotonic()
    assert read("a.docx", make_docx(wide)) == "meals | 300 UAH"
    assert time.monotonic() - started < 3


def test_docx_vertically_merged_cells_repeat_the_label_in_every_row():
    start, more = '<w:vMerge w:val="restart"/>', "<w:vMerge/>"
    rows = [cell("Trips", start) + cell("taxi"), *[cell("", more) + cell("bus")] * 1500]
    lines = read("a.docx", make_docx(table(*rows))).split("\n\n")
    assert (lines[0], lines[-1], len(lines)) == ("Trips | taxi", "Trips | bus", 1501)


def test_docx_with_too_much_xml_is_rejected_before_it_is_parsed():
    with pytest.raises(RejectedFile):
        extract.validate("a.docx", make_docx("<w:p/>" * 2_000_000))


def test_pdf_stops_reading_when_the_text_limit_is_reached(monkeypatch):
    from pypdf import PageObject

    pages = []
    original = PageObject.extract_text
    monkeypatch.setattr(
        PageObject,
        "extract_text",
        lambda self, *a, **kw: pages.append(1) or original(self, *a, **kw),
    )
    with pytest.raises(ExtractionError, match="exceeds"):
        read("a.pdf", make_pdf(LINE * 2600, pages=200))
    assert len(pages) < 20


def test_slow_document_is_stopped_at_the_deadline(monkeypatch):
    monkeypatch.setattr(extract, "MAX_SECONDS", 0, raising=False)
    with pytest.raises(ExtractionError, match="too long"):
        read("a.pdf", make_pdf(LINE))
    with pytest.raises(ExtractionError, match="too long"):
        read("a.docx", make_docx("<w:p><w:r><w:t>x</w:t></w:r></w:p>"))


def _encrypted_flag() -> bytes:
    data = bytearray(make_docx(""))
    data[data.index(b"PK\x01\x02") + 8] |= 1
    return bytes(data)


def _broken_deflate() -> bytes:
    data = bytearray(make_docx(""))
    data[60:100] = b"\xff" * 40
    return bytes(data)


def _odd_heading() -> bytes:
    body = '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Meals</w:t></w:r></w:p>'
    body += "<w:p><w:r><w:t>300 UAH per person.</w:t></w:r></w:p>"
    return make_docx(body, lambda xml: xml.replace(b'"heading 1"', '"heading ²"'.encode()))


@pytest.mark.parametrize(
    ("name", "data", "status"),
    [
        ("bomb.pdf", make_pdf(b" " * 100_000_000), 422),
        ("encrypted.docx", _encrypted_flag(), 422),
        ("corrupt.docx", _broken_deflate(), 422),
        ("heading.docx", _odd_heading(), 201),
    ],
)
def test_malformed_file_is_a_client_error_not_a_crash(organizer, name, data, status):
    assert organizer.upload("x", data, filename=name).status_code == status


# ------------------------------------------------------------------ shared model
@pytest.mark.parametrize("path", ["messages", "messages/stream"])
def test_one_person_cannot_fill_the_queue_of_the_model(organizer, employee, monkeypatch, path):
    entered, leave = threading.Semaphore(0), threading.Event()

    def slow(*_):
        entered.release()
        leave.wait(10)
        raise ApiError("done", status=409)
        yield  # makes the stream variant a generator

    def slow_post(*args):
        next(slow(*args))

    monkeypatch.setattr(service, "post_message", slow_post)
    monkeypatch.setattr(service, "stream_message", slow)

    def ask(who, conversation):
        return who.post(f"ai/conversations/{conversation}/{path}", {"content": "hi"}).status_code

    mine, theirs = organizer.conversation(), employee.conversation()
    answered = 409 if path == "messages" else 200  # a stream reports errors as an event
    with ThreadPoolExecutor(3) as pool:
        try:
            running = [pool.submit(ask, organizer, mine) for _ in range(2)]
            assert all(entered.acquire(timeout=5) for _ in running)
            extra = pool.submit(ask, organizer, mine)
            assert extra.result(timeout=5) == 429
            other = pool.submit(ask, employee, theirs)
            assert entered.acquire(timeout=5)
        finally:
            leave.set()
        assert [f.result() for f in [*running, other]] == [answered] * 3
    assert ask(organizer, mine) == answered


# ------------------------------------------------------------------ every route
PUBLIC = {  # none of them knows an organization
    "/healthz": "liveness",
    "/readyz": "readiness",
    "/llmz": "is the model reachable",
    "/metrics": "counters; protected when AI_METRICS_TOKEN is set",
    "/openapi.json": "documentation",
    "/docs": "documentation",
    "/docs/oauth2-redirect": "documentation",
    "/redoc": "documentation",
}
BODIES = {
    "messages": {"json": {"content": "hi"}},
    "stream": {"json": {"content": "hi"}},
    "confirm": {"json": {"proposal_hash": "0" * 64}},
    "conversations": {"json": {}},
    "{document_id}": {"json": {"title": "Taken over"}},
    "documents": {"files": {"file": ("a.md", b"x")}, "data": {"title": "x"}},
    "versions": {"files": {"file": ("a.md", b"x")}},
}


def _operations(app) -> list[tuple[str, str]]:
    paths = app.openapi()["paths"]
    return [(m.upper(), p) for p, item in paths.items() for m in item if p not in PUBLIC]


def _call(api, method, path, ids):
    url = path.removeprefix("/api/v1/")
    for name, value in ids.items():
        url = url.replace("{" + name + "}", value)
    body = {} if method in ("GET", "DELETE") else BODIES.get(path.rsplit("/", 1)[1], {})
    return api.req(method, url, **body)


@pytest.fixture
def objects(admin, platform):
    """One of everything in the organization of `admin`."""
    setup_org(platform)
    conversation, run = propose(admin, platform)
    document = admin.upload("Meals", "# Meals\n\nThe company pays 300 UAH per person.").json()
    return {
        "conversation_id": conversation,
        "run_id": run["id"],
        "action_id": run["action"]["id"],
        "document_id": document["id"],
    }


def _content(owner, ids) -> list:
    urls = ("ai/conversations/{conversation_id}", "ai/runs/{run_id}")
    found = [owner.get(u.format(**ids)) for u in (*urls, "knowledge/documents/{document_id}")]
    assert [r.status_code for r in found] == [200] * 3
    return [r.json() for r in found]


def test_every_route_needs_a_session_unless_listed_as_public(app, platform, objects):
    nobody = Api(app, platform, ADMIN)
    nobody.client.cookies.clear()
    answers = {f"{m} {p}": _call(nobody, m, p, objects) for m, p in _operations(app)}
    assert len(answers) > 20
    assert {k: r.status_code for k, r in answers.items() if r.status_code != 401} == {}
    assert {r.path for r in app.routes if not getattr(r, "include_in_schema", True)} <= set(PUBLIC)


def test_metrics_token_and_hidden_sql_values(monkeypatch):
    monkeypatch.setattr(get_settings(), "metrics_token", SecretStr("m" * 32))
    client = TestClient(create_app())
    assert client.get("/metrics", headers={"Authorization": b"Bearer \xff"}).status_code == 401
    assert client.get("/metrics", headers={"Authorization": f"Bearer {'m' * 32}"}).is_success
    assert get_engine().hide_parameters


@pytest.mark.parametrize("where", ["own organization", "other organization"])
def test_no_route_reads_or_changes_an_object_of_another_organization(
    app, platform, admin, objects, where
):
    stranger = Api(app, platform, ADMIN, org_id="11111111-1111-4111-8111-111111111111")
    if where == "other organization":
        stranger.org = admin.org
    before = _content(admin, objects)
    answers = {
        f"{m} {p}": _call(stranger, m, p, objects)
        for m, p in _operations(app)
        if "{" in p or where == "other organization"
    }
    assert len(answers) > 14
    assert {k: r.status_code for k, r in answers.items() if r.status_code not in (403, 404)} == {}
    assert _content(admin, objects) == before
    for lists in ("ai/conversations", "knowledge/documents"):
        assert not any(value in stranger.get(lists).text for value in objects.values())
