"""HTTP behaviour every endpoint shares: error envelope, required headers, body limits, and
an OpenAPI document that describes what the API really returns."""

from fastapi.testclient import TestClient


def _is_envelope(body: dict, code: str) -> bool:
    return set(body) == {"error"} and body["error"]["code"] == code


def test_405_names_the_allowed_methods(app):
    r = TestClient(app).put("/api/v1/auth/login")
    assert r.status_code == 405
    assert r.headers["allow"] == "POST"
    assert _is_envelope(r.json(), "method_not_allowed")


def test_401_names_an_authentication_scheme(app):
    r = TestClient(app).get("/api/v1/auth/me")
    assert r.status_code == 401
    assert r.headers["www-authenticate"].startswith("Bearer")


def test_tenant_responses_are_not_cacheable(admin):
    r = admin.get("/api/v1/organizations/current")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"


def test_nul_character_is_a_client_error_everywhere(admin):
    r = admin.post("/api/v1/departments", json={"name": "a\x00b"})
    assert r.status_code == 422
    assert _is_envelope(r.json(), "validation_error")
    assert (
        admin.get("/api/v1/organizations/current/members", params={"q": "\x00"}).status_code == 422
    )
    # The failed statement does not poison later requests.
    assert admin.post("/api/v1/departments", json={"name": "Sales"}).status_code == 201


def test_huge_offset_is_rejected_not_an_error(admin):
    r = admin.get("/api/v1/telegram/group-messages", params={"offset": 2**63})
    assert r.status_code == 422


def test_chunked_body_cannot_bypass_the_size_limit(app):
    def chunks():
        for _ in range(40):
            yield b" " * 50_000

    c = TestClient(app)
    r = c.post("/api/v1/auth/login", content=chunks(), headers={"Content-Type": "application/json"})
    assert "content-length" not in r.request.headers
    assert r.status_code == 413
    assert _is_envelope(r.json(), "payload_too_large")


def test_readiness_reports_503_when_the_database_is_down(app, monkeypatch):
    from sqlalchemy import create_engine

    dead = create_engine("postgresql+psycopg://x@127.0.0.1:1/x")
    monkeypatch.setattr("app.main.get_engine", lambda: dead)
    r = TestClient(app).get("/readyz")
    assert r.status_code == 503
    assert _is_envelope(r.json(), "not_ready")


def test_openapi_documents_the_real_error_body(app):
    doc = app.openapi()
    assert "HTTPValidationError" not in doc["components"]["schemas"]
    ref = {"$ref": "#/components/schemas/ErrorResponse"}
    for path, item in doc["paths"].items():
        for method, op in item.items():
            for code in {"422", "default"} & set(op["responses"]):
                got = op["responses"][code]["content"]["application/json"]["schema"]
                assert got == ref, (method, path, code)
            assert "default" in op["responses"], (method, path)
    assert set(doc["components"]["securitySchemes"]) == {"session", "api_token"}
    assert doc["paths"]["/api/v1/events"]["get"]["security"]
    assert "security" not in doc["paths"]["/api/v1/auth/login"]["post"]


def test_moving_a_department_to_a_taken_name_is_a_conflict(admin):
    ids = [
        admin.post("/api/v1/departments", json={"name": n}).json()["id"] for n in ("A", "B", "C")
    ]
    r = admin.patch(f"/api/v1/departments/{ids[2]}", json={"name": "A", "parent_id": ids[1]})
    assert r.status_code == 409
    assert _is_envelope(r.json(), "department_exists")
    ok = admin.patch(f"/api/v1/departments/{ids[2]}", json={"name": "D", "parent_id": ids[1]})
    assert (ok.status_code, ok.json()["name"], ok.json()["parent_id"]) == (200, "D", ids[1])
