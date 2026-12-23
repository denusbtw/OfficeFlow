"""HTTP behaviour shared by every endpoint; the same rules as the platform API."""

from fastapi.testclient import TestClient

from app.main import create_app


def _client() -> TestClient:
    return TestClient(create_app(), raise_server_exceptions=False)


def test_unknown_route_and_wrong_method_use_the_error_envelope():
    c = _client()
    missing = c.get("/api/v1/ai/nope")
    assert (missing.status_code, missing.json()["error"]["code"]) == (404, "not_found")
    wrong = c.delete("/healthz")
    assert (wrong.status_code, wrong.json()["error"]["code"]) == (405, "method_not_allowed")
    assert wrong.headers["allow"] == "GET"


def test_unexpected_failure_uses_the_envelope_without_internals(monkeypatch):
    def boom():
        raise RuntimeError("secret detail")

    monkeypatch.setattr("app.main.llm_probe", boom)
    r = _client().get("/llmz")
    assert r.status_code == 500
    assert r.json()["error"]["code"] == "internal_error"
    assert "secret detail" not in r.text


def test_chunked_upload_cannot_bypass_the_size_limit(monkeypatch):
    app = create_app()

    @app.post("/echo")
    async def echo(body: dict):
        return body

    def chunks():
        for _ in range(12):
            yield b" " * 1_000_000

    r = TestClient(app).post("/echo", content=chunks())
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "payload_too_large"


def test_openapi_documents_the_real_error_body():
    doc = create_app().openapi()
    assert "HTTPValidationError" not in doc["components"]["schemas"]
    assert all("default" in op["responses"] for p in doc["paths"].values() for op in p.values())
