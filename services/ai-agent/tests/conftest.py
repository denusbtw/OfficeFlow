import os

# Needs a PostgreSQL 16 superuser with the pgvector extension available, e.g.
#   docker run -d -p 127.0.0.1:5433:5432 -e POSTGRES_HOST_AUTH_METHOD=trust pgvector/pgvector:pg16
ADMIN_DSN = os.environ.get("AI_TEST_ADMIN_URL", "postgresql://postgres@localhost:5433/postgres")
_HOST = ADMIN_DSN.rsplit("/", 1)[0].replace("postgresql://", "postgresql+psycopg://", 1)
os.environ.update({
    "AI_DATABASE_URL": f"{_HOST}/officeflow_ai_test",
    "LLM_PROVIDER": "fake", "EMBEDDING_PROVIDER": "fake", "EMBEDDING_DIMENSION": "256",
    "EMBEDDING_MODEL": "hash-256", "PLATFORM_API_URL": "http://platform/api/v1",
    "ENVIRONMENT": "test",
})

import psycopg  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.evaluations.sandbox_platform import ALL_EMPLOYEE, FakePlatform  # noqa: E402
from app.platform import client as platform_client  # noqa: E402
from app.providers import llm  # noqa: E402

TABLES = ["knowledge.chunks", "knowledge.document_versions", "knowledge.documents",
          "ai.tool_calls", "ai.actions", "ai.messages", "ai.runs", "ai.conversations",
          "checkpoint_writes", "checkpoint_blobs", "checkpoints"]


@pytest.fixture(scope="session", autouse=True)
def database():
    with psycopg.connect(ADMIN_DSN, autocommit=True) as c:
        c.execute("DROP DATABASE IF EXISTS officeflow_ai_test WITH (FORCE)")
        c.execute("CREATE DATABASE officeflow_ai_test")
    from app.checkpoints import saver
    from app.manage import migrate

    migrate()
    saver.get_pool.cache_clear()
    saver.get_checkpointer.cache_clear()
    yield
    saver.get_pool().close()


@pytest.fixture(autouse=True)
def clean(database):
    from app.db import get_engine

    with get_engine().begin() as conn:
        conn.exec_driver_sql("TRUNCATE " + ", ".join(TABLES) + " CASCADE")
    llm.OVERRIDE = None
    yield
    llm.OVERRIDE = None
    platform_client.TRANSPORT = None


@pytest.fixture
def platform():
    p = FakePlatform()
    platform_client.TRANSPORT = p.transport()
    return p


@pytest.fixture(scope="session")
def app():
    from app.main import create_app

    return create_app()


class Api:
    def __init__(self, app, platform: FakePlatform, perms, **kw):
        self.token, self.csrf, self.user_id = platform.user(perms, **kw)
        self.org = platform.sessions[self.token]["organization_id"]
        self.client = TestClient(app, raise_server_exceptions=False)
        self.client.cookies.set("of_session", self.token)

    def req(self, method, path, *, csrf=True, headers=None, **kw):
        h = {"X-Organization-Id": self.org, **(headers or {})}
        if csrf:
            h["X-CSRF-Token"] = self.csrf
        return self.client.request(method, f"/api/v1/{path}", headers=h, **kw)

    def get(self, path, **kw):
        return self.req("GET", path, **kw)

    def post(self, path, json=None, **kw):
        return self.req("POST", path, json=json, **kw)

    def patch(self, path, json=None, **kw):
        return self.req("PATCH", path, json=json, **kw)

    def delete(self, path, **kw):
        return self.req("DELETE", path, **kw)

    def ask(self, conversation_id, text):
        r = self.post(f"ai/conversations/{conversation_id}/messages", {"content": text})
        assert r.status_code == 201, r.text
        return r.json()

    def conversation(self):
        r = self.post("ai/conversations", {})
        assert r.status_code == 201, r.text
        return r.json()["id"]

    def upload(self, title, text, *, filename="doc.md", **form):
        data = {"title": title, **{k: str(v).lower() if isinstance(v, bool) else v
                                   for k, v in form.items()}}
        return self.post("knowledge/documents", files={"file": (filename, text.encode()
                                                                if isinstance(text, str)
                                                                else text)}, data=data)


ORGANIZER = ALL_EMPLOYEE + ["food.create_session", "knowledge.upload"]
ADMIN = ORGANIZER + ["knowledge.manage_acl"]


@pytest.fixture
def organizer(app, platform):
    return Api(app, platform, ORGANIZER, roles=[{"role": "event_organizer",
                                                 "department_id": None}])


@pytest.fixture
def admin(app, platform):
    return Api(app, platform, ADMIN, roles=[{"role": "org_admin", "department_id": None}])


@pytest.fixture
def employee(app, platform):
    return Api(app, platform, ALL_EMPLOYEE)
