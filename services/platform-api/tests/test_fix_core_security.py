"""Rate limiting, offboarding, webhook delivery safety, idempotency telemetry."""

from types import SimpleNamespace

import httpx
import psycopg
import pytest

from app.core import api_auth, webhooks
from app.core import db as dbmod
from app.core.config import get_settings
from app.core.observability import REGISTRY
from tests.conftest import PASSWORD, TEST_URL, Api, add_member

URL = "https://hooks.example.com:8443/in?x=1"


def _mid(admin, user) -> str:
    members = admin.get("organizations/current/members", params={"limit": 200}).json()["items"]
    return next(m["membership_id"] for m in members if m["user_id"] == user.user_id)


@pytest.fixture
def limited(monkeypatch):
    monkeypatch.setenv("OFFICEFLOW_AUTH_RATE_LIMIT_PER_MINUTE", "3")
    get_settings.cache_clear()
    api_auth.reset_auth_rate_limits()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()
    api_auth.reset_auth_rate_limits()


def test_rotating_forwarded_for_does_not_evade_the_limit(app, limited):
    api = Api(app, "x@example.com")
    codes = [
        api.post(
            "auth/login",
            {"email": "x@example.com", "password": PASSWORD},
            org=None,
            # What the bundled nginx produces: caller's text, then the real address.
            headers={"X-Forwarded-For": f"10.0.0.{i}, 203.0.113.9"},
        ).status_code
        for i in range(5)
    ]
    assert codes[3:] == [429, 429], codes


def test_offboard_endpoint_strips_roles_and_does_not_restore_them(app, admin):
    boss = add_member(admin, roles=[{"role": "org_admin"}])
    mid = _mid(admin, boss)
    r = admin.post(f"organizations/current/members/{mid}/offboard")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "DEACTIVATED"
    assert boss.get("auth/me", org=None).status_code == 401
    assert admin.post(f"organizations/current/members/{mid}/offboard").status_code == 200
    back = admin.patch(f"organizations/current/members/{mid}", {"status": "ACTIVE"})
    assert [a["role"] for a in back.json()["roles"]] == ["employee"]


def test_offboard_cannot_remove_the_last_admin(admin):
    r = admin.post(f"organizations/current/members/{_mid(admin, admin)}/offboard")
    assert r.status_code == 409 and r.json()["error"]["code"] == "last_admin"


def test_webhook_is_sent_without_a_row_lock_to_the_checked_address(admin, monkeypatch):
    monkeypatch.setattr(webhooks, "_resolve", lambda host: ["93.184.216.34"])
    seen: list[httpx.Request] = []
    dsn = TEST_URL.replace("+psycopg", "")
    nested: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        with psycopg.connect(dsn) as conn:  # raises LockNotAvailable if still held
            conn.execute("SELECT 1 FROM integration.webhook_deliveries FOR UPDATE NOWAIT")
        nested.append(webhooks.send_due(dbmod.session_factory()))  # a second worker
        return httpx.Response(204)

    monkeypatch.setattr(webhooks, "_transport", httpx.MockTransport(handler))
    sub = admin.post("webhooks", {"url": URL, "event_types": ["events.event_published"]})
    assert sub.status_code == 201, sub.text
    assert admin.post(f"webhooks/{sub.json()['id']}/ping").status_code in (200, 201, 202)
    stats = webhooks.send_due(dbmod.session_factory())
    assert stats == {"delivered": 1, "retried": 0, "dead": 0}
    assert len(seen) == 1 and nested == [{"delivered": 0, "retried": 0, "dead": 0}]
    assert seen[0].url.host == "93.184.216.34" and seen[0].url.port == 8443
    assert seen[0].headers["host"] == "hooks.example.com:8443"
    assert seen[0].extensions["sni_hostname"] == "hooks.example.com"


def test_idempotency_replays_are_counted(admin):
    def count() -> float:
        return (
            REGISTRY.get_sample_value("officeflow_idempotency_hits_total", {"outcome": "replay"})
            or 0.0
        )

    from app.core.idempotency import run_idempotent

    ctx = SimpleNamespace(org_id=admin.org, user_id=admin.user_id)
    before = count()
    for _ in range(2):
        with dbmod.session_factory()() as db:
            run_idempotent(db, ctx, "t", "k1", {"a": 1}, lambda: {"ok": True})
    assert count() == before + 1
