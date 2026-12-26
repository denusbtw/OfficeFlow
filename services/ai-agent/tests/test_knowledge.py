import io
import uuid

from app.evaluations.sandbox_platform import ALL_EMPLOYEE
from tests.conftest import Api

MEAL = """# Meal policy

## Team events
The company pays for food at approved team events up to 300 UAH per person.

## Business trips
Daily meal allowance on business trips is 500 UAH.
"""

ROOMS = """# Office rules

## Meeting rooms
Meeting rooms can be reserved for at most 4 hours. Cancel a reservation you no longer need.
"""


def ask(api: Api, text: str) -> dict:
    return api.ask(api.conversation(), text)


def test_upload_index_and_answer_with_citation(organizer, employee):
    r = organizer.upload("Meal policy", MEAL, kind="POLICY")
    assert r.status_code == 201, r.text
    doc = r.json()
    v = doc["active_version"]
    assert v["status"] == "READY" and v["chunk_count"] >= 1
    assert v["embedding_model"] == "test-hash:hash-256" and v["embedding_dimension"] == 256
    assert v["chunking_version"] == "md-paragraph-v1"
    out = ask(employee, "How much does the company pay for food at team events per person?")
    run = out["run"]
    assert run["status"] == "ANSWERED" and run["kind"] == "ASSISTANT"
    assert run["model"]["test_implementation"] is True
    ans = out["message"]["data"]["answer"]
    assert ans["grounded"] and "300 UAH" in ans["answer"]
    (c,) = ans["citations"]
    assert c["document_id"] == doc["id"] and c["section"] == "Meal policy > Team events"
    assert c["version_no"] == 1 and "300 UAH" in c["snippet"]


def test_abstains_without_evidence(organizer, employee):
    organizer.upload("Office rules", ROOMS)
    out = ask(employee, "What is the parental leave policy for contractors?")
    ans = out["message"]["data"]["answer"]
    assert ans["abstained"] and not ans["citations"]
    assert out["run"]["status"] == "ANSWERED"


def test_upload_requires_permission(employee):
    r = employee.upload("x", MEAL)
    assert r.status_code == 403


def test_rejects_unsupported_and_spoofed_files(organizer):
    assert organizer.upload("x", b"MZ\x90\x00", filename="tool.exe").status_code == 422
    r = organizer.upload("x", b"hello", filename="fake.pdf")
    assert r.status_code == 422 and r.json()["error"]["code"] == "unsupported_file"
    r = organizer.upload("x", b"\xff\xfe\x00bad", filename="bad.txt")
    assert r.status_code == 422
    r = organizer.upload("x", b"PK\x03\x04junk", filename="x.docx")
    assert r.status_code == 422
    big = b"a" * (2 * 1024 * 1024 + 1)
    assert organizer.upload("x", big, filename="big.txt").status_code == 413
    assert organizer.get("knowledge/documents").json() == []


def test_docx_and_pdf_extraction(organizer, employee):
    import docx

    d = docx.Document()
    d.add_heading("Expense rules", 1)
    d.add_paragraph("Receipts are required for every reimbursement above 200 UAH.")
    buf = io.BytesIO()
    d.save(buf)
    r = organizer.upload("Expenses", buf.getvalue(), filename="expenses.docx")
    assert r.status_code == 201, r.text
    r = organizer.upload(
        "Trip", _pdf("Taxi to the airport is reimbursed with a receipt."), filename="trip.pdf"
    )
    assert r.status_code == 201, r.text
    ans = ask(employee, "Which receipts are required for reimbursement above 200 UAH?")
    assert ans["message"]["data"]["answer"]["citations"][0]["title"] == "Expenses"
    r = organizer.upload("Empty", _pdf(""), filename="empty.pdf")
    assert r.status_code == 422 and r.json()["error"]["code"] == "extraction_failed"


def _pdf(text: str) -> bytes:
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode() if text else b""
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % off for off in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return out


def test_role_and_department_visibility(app, platform, admin, employee):
    r = admin.upload(
        "Approver handbook",
        "# Limits\nFinance approvers may approve up to 50000 UAH without escalation.",
        visibility="ROLES",
        allowed_roles="finance_approver",
    )
    assert r.status_code == 201, r.text
    dept = str(uuid.uuid4())
    admin.upload(
        "R&D onboarding",
        "# Laptops\nR&D engineers receive laptops with 64 GB memory.",
        visibility="DEPARTMENTS",
        department_ids=dept,
    )
    approver = Api(
        app, platform, ALL_EMPLOYEE, roles=[{"role": "finance_approver", "department_id": None}]
    )
    engineer = Api(app, platform, ALL_EMPLOYEE, department_id=dept)

    titles = lambda api: {d["title"] for d in api.get("knowledge/documents").json()}  # noqa
    assert titles(employee) == set()
    assert titles(approver) == {"Approver handbook"}
    assert titles(engineer) == {"R&D onboarding"}
    assert titles(admin) == {"Approver handbook", "R&D onboarding"}

    q = "Up to which amount may finance approvers approve without escalation?"
    assert ask(employee, q)["message"]["data"]["answer"]["abstained"]
    assert ask(approver, q)["message"]["data"]["answer"]["grounded"]
    assert ask(employee, "How much memory do R&D engineer laptops have?")["message"]["data"][
        "answer"
    ]["abstained"]
    doc_id = next(
        d["id"]
        for d in admin.get("knowledge/documents").json()
        if d["title"] == "Approver handbook"
    )
    assert employee.get(f"knowledge/documents/{doc_id}").status_code == 404


def test_tenant_isolation(app, platform, organizer):
    organizer.upload("Meal policy", MEAL)
    other_org = Api(app, platform, ALL_EMPLOYEE, org_id=str(uuid.uuid4()))
    assert other_org.get("knowledge/documents").json() == []
    out = ask(other_org, "How much does the company pay for food at team events per person?")
    assert out["message"]["data"]["answer"]["abstained"]


def test_versions_replace_and_failed_version_keeps_previous(organizer, employee):
    doc = organizer.upload("Meal policy", MEAL).json()
    new = MEAL.replace("300 UAH per person", "350 UAH per person")
    r = organizer.post(
        f"knowledge/documents/{doc['id']}/versions", files={"file": ("meal-v2.md", new.encode())}
    )
    assert r.status_code == 201, r.text
    assert r.json()["active_version"]["version_no"] == 2
    ans = ask(employee, "How much does the company pay for food at team events per person?")
    a = ans["message"]["data"]["answer"]
    assert "350 UAH" in a["answer"] and a["citations"][0]["version_no"] == 2
    r = organizer.post(
        f"knowledge/documents/{doc['id']}/versions", files={"file": ("scan.pdf", _pdf(""))}
    )
    assert r.status_code == 422
    detail = organizer.get(f"knowledge/documents/{doc['id']}").json()
    assert detail["active_version"]["version_no"] == 2
    assert [v["status"] for v in detail["versions"]] == ["OUTDATED", "READY", "FAILED"]


def test_deactivate_delete_and_acl_changes(organizer, admin, employee):
    doc = organizer.upload("Meal policy", MEAL).json()
    q = "How much does the company pay for food at team events per person?"
    r = organizer.patch(
        f"knowledge/documents/{doc['id']}", {"visibility": "ROLES", "allowed_roles": ["org_admin"]}
    )
    assert r.status_code == 403, "ACL changes need knowledge.manage_acl"
    r = organizer.patch(f"knowledge/documents/{doc['id']}", {"status": "INACTIVE"})
    assert r.status_code == 200
    assert ask(employee, q)["message"]["data"]["answer"]["abstained"]
    organizer.patch(f"knowledge/documents/{doc['id']}", {"status": "ACTIVE"})
    assert ask(employee, q)["message"]["data"]["answer"]["grounded"]
    assert employee.delete(f"knowledge/documents/{doc['id']}").status_code == 403
    assert admin.delete(f"knowledge/documents/{doc['id']}").status_code == 204
    assert admin.get(f"knowledge/documents/{doc['id']}").status_code == 404


def test_reindex_after_chunking_change(organizer, admin, monkeypatch):
    from app.config import get_settings

    doc = organizer.upload("Meal policy", MEAL).json()
    r = admin.post("knowledge/reindex")
    assert r.json()["reindexed"] == 0
    monkeypatch.setattr(get_settings(), "chunking_version", "md-paragraph-v2")
    r = admin.post("knowledge/reindex")
    assert r.json()["reindexed"] == 1
    v = admin.get(f"knowledge/documents/{doc['id']}").json()["active_version"]
    assert v["chunking_version"] == "md-paragraph-v2"
    assert organizer.post(f"knowledge/documents/{doc['id']}/reindex").status_code == 200


def test_conflicting_policies_are_reported(organizer, employee):
    organizer.upload("Meal policy", MEAL, kind="POLICY")
    organizer.upload(
        "Event FAQ",
        "# Food at team events\nThe company pays for food at team events up to 250 UAH per person.",
        kind="FAQ",
    )
    a = ask(employee, "How much does the company pay for food at team events per person?")[
        "message"
    ]["data"]["answer"]
    assert a["conflict"] is True and "Event FAQ" in a["conflict_note"]


def test_model_citations_are_validated(organizer, employee):
    from langchain_core.language_models.fake_chat_models import FakeListChatModel

    from app.providers import llm

    organizer.upload("Meal policy", MEAL)
    llm.OVERRIDE = FakeListChatModel(
        responses=[
            '{"intent": "question", "question": "meal?"}',
            '{"answer": "Unlimited food budget.", "conflict": false,'
            ' "evidence": [{"ref": "S99", "quote": "Unlimited food budget."}],'
            ' "conflict_note": null, "insufficient": false}',
        ]
    )
    a = ask(employee, "What does the meal policy say about team events?")["message"]["data"][
        "answer"
    ]
    assert a["abstained"] and a["dropped_citations"] == ["S99"]


def test_apostrophe_queries_do_not_crash_tsquery(organizer, employee):
    uk_doc = (
        "# Політика відпусток\n\n"
        "Заявку на відпустку потрібно подати за п'ять робочих днів. "
        "Об'єкт обліку — календарний рік. Company's policy doesn't allow carryover."
    )
    assert organizer.upload("Ukrainian policy", uk_doc, kind="POLICY").status_code == 201
    for q in (
        "What is the company's policy when employees don't take leave?",
        "За скільки днів у п'ятницю подавати заявку на об'єкт?",
        "Коли подавати у пʼятницю заявку?",
    ):
        out = ask(employee, q)
        assert out["run"]["status"] == "ANSWERED"


def test_docx_tables_stay_under_their_section_headings(organizer):
    import docx
    from sqlalchemy import select

    from app.db import get_sessionmaker
    from app.models import Chunk

    d = docx.Document()
    d.add_heading("Travel limits", 1)
    t1 = d.add_table(rows=2, cols=2)
    t1.cell(0, 0).text, t1.cell(0, 1).text = "Mode", "Limit"
    t1.cell(1, 0).text, t1.cell(1, 1).text = "Train", "1500 UAH"
    d.add_heading("Meal limits", 1)
    t2 = d.add_table(rows=2, cols=2)
    t2.cell(0, 0).text, t2.cell(0, 1).text = "Meal", "Limit"
    t2.cell(1, 0).text, t2.cell(1, 1).text = "Lunch", "300 UAH"
    buf = io.BytesIO()
    d.save(buf)
    r = organizer.upload("Limits", buf.getvalue(), filename="limits.docx")
    assert r.status_code == 201, r.text
    doc_id = uuid.UUID(r.json()["id"])
    with get_sessionmaker()() as db:
        chunks = db.scalars(select(Chunk).where(Chunk.document_id == doc_id)).all()
    by_section = {c.section: c.text for c in chunks}
    assert "Train | 1500 UAH" in by_section.get("Travel limits", "")
    assert "Lunch | 300 UAH" in by_section.get("Meal limits", "")


def test_pdf_leading_whitespace_accepted(organizer):
    r = organizer.upload(
        "Whitespace PDF",
        b"  \r\n" + _pdf("Leading whitespace before PDF header works."),
        filename="ws.pdf",
    )
    assert r.status_code == 201, r.text


def test_markdown_code_fences_and_chunk_size_cap():
    from app.ingestion.chunking import chunk

    md = (
        "# Setup\n\n"
        "Run the script:\n\n"
        "```bash\n"
        "# This is a comment, NOT a heading\n"
        "echo hello\n"
        "```\n\n"
        "After code block.\n"
    )
    pieces = chunk(md, size=500, overlap=50)
    assert len(pieces) == 1
    assert pieces[0].section == "Setup"
    assert "# This is a comment" in pieces[0].text

    long_md = "# Long\n\n" + "\n\n".join(f"Paragraph {i} " + ("word " * 30) for i in range(10))
    capped = chunk(long_md, size=200, overlap=80)
    assert len(capped) > 3
    assert all(len(p.text) <= 200 for p in capped)


def test_superseded_version_chunks_are_pruned(organizer):
    from sqlalchemy import select

    from app.db import get_sessionmaker
    from app.models import Chunk

    doc = organizer.upload("Meal policy", MEAL).json()
    v1_id = uuid.UUID(doc["active_version"]["id"])
    r = organizer.post(
        f"knowledge/documents/{doc['id']}/versions",
        files={"file": ("v2.md", MEAL.replace("300 UAH", "400 UAH").encode())},
    )
    assert r.status_code == 201
    v2_id = uuid.UUID(r.json()["active_version"]["id"])
    with get_sessionmaker()() as db:
        v1_chunks = db.scalars(select(Chunk).where(Chunk.version_id == v1_id)).all()
        v2_chunks = db.scalars(select(Chunk).where(Chunk.version_id == v2_id)).all()
    assert v1_chunks == [], "superseded version chunks must be pruned"
    assert len(v2_chunks) >= 1


def test_visibility_switch_to_organization_clears_stale_acl(admin):
    r = admin.upload(
        "Restricted",
        MEAL,
        visibility="ROLES",
        allowed_roles="finance_approver",
    )
    assert r.status_code == 201
    doc_id = r.json()["id"]
    patched = admin.patch(f"knowledge/documents/{doc_id}", {"visibility": "ORGANIZATION"})
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["visibility"] == "ORGANIZATION"
    assert body["allowed_roles"] == []
    assert body["department_ids"] == []


def test_reindex_skips_inactive_documents(organizer, admin, monkeypatch):
    from app.config import get_settings

    doc = organizer.upload("Meal policy", MEAL).json()
    res = organizer.patch(f"knowledge/documents/{doc['id']}", {"status": "INACTIVE"})
    assert res.status_code == 200
    monkeypatch.setattr(get_settings(), "chunking_version", "md-paragraph-v99")
    assert admin.post("knowledge/reindex").json()["reindexed"] == 0
    assert organizer.post(f"knowledge/documents/{doc['id']}/reindex").status_code == 422


def test_lexical_fts_fallback_when_embeddings_fail(organizer, employee, monkeypatch):
    from app.providers.embeddings import EmbeddingError
    from app.retrieval import search as search_mod

    organizer.upload("Meal policy", MEAL, kind="POLICY")

    def boom(_text):
        raise EmbeddingError("Ollama offline")

    monkeypatch.setattr(search_mod, "embed_query", boom)
    out = ask(employee, "How much does the company pay for food at team events per person?")
    ans = out["message"]["data"]["answer"]
    assert ans["grounded"] is True
    assert "300 UAH" in ans["answer"]
    assert ans["degraded"] is True
    assert ans["retrieval_mode"] == "lexical_fallback"
