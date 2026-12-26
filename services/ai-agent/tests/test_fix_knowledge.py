from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.checkpoints import saver
from app.config import get_settings
from app.db import get_sessionmaker
from app.main import create_app
from app.manage import purge_deleted_documents
from app.models import Chunk, Document, DocumentVersion

TEXT = "# Meals\n\nThe company pays 300 UAH per person for food at team events."


def count(model):
    with get_sessionmaker()() as db:
        return db.scalar(select(func.count()).select_from(model))


def test_uploader_cannot_replace_the_content_of_an_approved_policy(organizer, admin):
    doc = organizer.upload("Meal policy", TEXT, kind="POLICY").json()
    assert admin.patch(f"knowledge/documents/{doc['id']}", {"approved": True}).status_code == 200
    new = organizer.post(
        f"knowledge/documents/{doc['id']}/versions",
        files={"file": ("doc.md", TEXT.replace("300", "3000").encode())},
    )
    assert new.status_code == 201, new.text
    assert new.json()["approved"] is False

    admin.patch(f"knowledge/documents/{doc['id']}", {"approved": True})
    r = organizer.patch(f"knowledge/documents/{doc['id']}", {"title": "Unlimited meals"})
    assert r.json()["approved"] is False
    admin.patch(f"knowledge/documents/{doc['id']}", {"approved": True})
    r = admin.patch(f"knowledge/documents/{doc['id']}", {"title": "Meal policy"})
    assert r.json()["approved"] is True


def test_delete_is_soft_until_the_retention_purge(organizer, admin, monkeypatch):
    doc = organizer.upload("Meal policy", TEXT).json()
    assert admin.delete(f"knowledge/documents/{doc['id']}").status_code == 204
    assert admin.get(f"knowledge/documents/{doc['id']}").status_code == 404
    assert admin.get("knowledge/documents").json() == []
    assert admin.delete(f"knowledge/documents/{doc['id']}").status_code == 404
    assert (count(Document), count(DocumentVersion), count(Chunk)) == (1, 1, 0)
    with get_sessionmaker()() as db:
        assert purge_deleted_documents(db) == 0
        monkeypatch.setattr(get_settings(), "knowledge_retention_days", 0)
        assert purge_deleted_documents(db) == 1
    assert (count(Document), count(DocumentVersion)) == (0, 0)


def test_checkpoint_pool_closes_on_shutdown():
    saver.get_checkpointer()
    with TestClient(create_app()):
        pass
    assert saver.get_pool.cache_info().currsize == 0
