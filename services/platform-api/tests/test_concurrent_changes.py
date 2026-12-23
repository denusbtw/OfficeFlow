"""Changes that collide: hierarchy moves, and transactions PostgreSQL rolls back."""

import threading

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.core.errors import install_error_handlers
from tests.conftest import create_department

ORG = "organizations/current"


def _unit(api, name):
    r = api.post(f"{ORG}/org-units", {"unit_type": "OFFICE", "name": name})
    assert r.status_code == 201, r.text
    return r.json()["id"]


@pytest.mark.parametrize(
    ("make", "path", "refusal"),
    [
        (create_department, "departments", 422),
        (_unit, f"{ORG}/org-units", 409),
    ],
)
def test_opposite_moves_at_the_same_time_cannot_close_a_loop(admin, make, path, refusal):
    for attempt in range(5):
        a, b = make(admin, f"A{attempt}"), make(admin, f"B{attempt}")
        barrier = threading.Barrier(2)
        codes = []

        def move(child, parent, barrier=barrier, codes=codes):
            client = admin.clone()
            barrier.wait()
            codes.append(client.patch(f"{path}/{child}", {"parent_id": parent}).status_code)

        threads = [threading.Thread(target=move, args=pair) for pair in ((a, b), (b, a))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sorted(codes) == [200, refusal]


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (psycopg.errors.DeadlockDetected("deadlock detected"), 409, "concurrent_update"),
        (psycopg.errors.SerializationFailure("could not serialize"), 409, "concurrent_update"),
        (psycopg.errors.AdminShutdown("terminating connection"), 500, "internal_error"),
    ],
)
def test_a_rolled_back_transaction_is_reported_as_retryable(error, status, code):
    app = FastAPI()
    install_error_handlers(app)

    @app.get("/boom")
    def boom():
        raise OperationalError("SELECT 1", {}, error)

    r = TestClient(app, raise_server_exceptions=False).get("/boom")
    assert (r.status_code, r.json()["error"]["code"]) == (status, code)
    assert ("Retry-After" in r.headers) == (code == "concurrent_update")
