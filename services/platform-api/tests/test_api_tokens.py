"""Organization API tokens (ADR-0011)."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app.core import db as dbmod
from app.core.api_tokens import MAX_ACTIVE_TOKENS_PER_ORG, ApiToken
from app.core.models import AuditEvent, Membership
from tests.conftest import add_member, create_org, future, iso, signup_login, template_id


class Bot:
    """A caller with only a bearer token: no cookies, no CSRF header."""

    def __init__(self, app, token: str):
        self.client = TestClient(app)
        self.token = token

    def request(self, method, path, *, headers=None, **kw):
        h = {"Authorization": f"Bearer {self.token}", **(headers or {})}
        return self.client.request(method, f"/api/v1/{path}", headers=h, **kw)

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, json=None, **kw):
        return self.request("POST", path, json=json, **kw)


def _sf():
    dbmod.get_engine()
    return dbmod._SessionLocal


def _token(admin, scopes=("events.create",), **extra):
    r = admin.post("api-tokens", {"name": "n8n", "scopes": list(scopes), **extra})
    assert r.status_code == 201, r.text
    return r.json()


def test_create_list_and_use_without_csrf_or_org_header(admin):
    created = _token(admin, scopes=["events.create", "events.view_organization"])
    assert created["token"].startswith("oft_")
    assert created["display_prefix"] == created["token"][:12]
    listed = admin.get("api-tokens").json()
    assert len(listed) == 1 and "token" not in listed[0]

    bot = Bot(admin.app, created["token"])
    r = bot.post(
        "events",
        {
            "title": "From n8n",
            "template_id": template_id(admin, "training"),
            "starts_at": iso(future(48)),
        },
    )
    assert r.status_code == 201, r.text
    ev = r.json()
    assert ev["organizer_user_id"] == created["service_user_id"]
    assert bot.get(f"events/{ev['id']}").status_code == 200
    with _sf()() as db:
        actor = db.scalar(
            select(AuditEvent.actor_user_id).where(AuditEvent.action == "event.created")
        )
        assert str(actor) == created["service_user_id"]
        assert db.get(ApiToken, uuid.UUID(created["id"])).last_used_at is not None


def test_scopes_are_enforced(admin):
    bot = Bot(admin.app, _token(admin)["token"])
    assert bot.get("audit-events").status_code == 403
    r = bot.post("food/vendors", {"name": "X", "kind": "RESTAURANT", "currency": "UAH"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "permission_denied"


@pytest.mark.parametrize(
    "scope",
    [
        "users.invite",
        "users.assign_roles",
        "finance.approve",
        "events.approve",
        "integrations.manage_api_tokens",
        "no.such_scope",
    ],
)
def test_forbidden_scopes(admin, scope):
    r = admin.post("api-tokens", {"name": "x", "scopes": [scope]})
    assert r.status_code == 422


def test_only_admins_manage_and_tokens_cannot_manage_tokens(admin):
    emp = add_member(admin)
    assert emp.get("api-tokens").status_code == 403
    assert emp.post("api-tokens", {"name": "x", "scopes": ["events.create"]}).status_code == 403
    bot = Bot(admin.app, _token(admin)["token"])
    r = bot.get("api-tokens")
    assert r.status_code == 403 and r.json()["error"]["code"] == "person_required"


def test_session_only_endpoints_reject_tokens(admin):
    bot = Bot(admin.app, _token(admin)["token"])
    assert bot.get("auth/me").status_code == 401
    r = bot.post(
        "organizations", {"name": "Evil", "slug": "evil-org", "timezone": "UTC", "currency": "UAH"}
    )
    assert r.status_code == 401


def test_org_header_must_match_and_tenant_isolation(admin):
    bot = Bot(admin.app, _token(admin, scopes=["events.view_organization"])["token"])
    assert bot.get("events", headers={"X-Organization-Id": admin.org}).status_code == 200
    other = signup_login(admin.app)
    other_org = create_org(other)
    assert bot.get("events", headers={"X-Organization-Id": other_org}).status_code == 404
    ev = other.post(
        "events",
        {
            "title": "Theirs",
            "template_id": template_id(other, "training"),
            "starts_at": iso(future(48)),
        },
    ).json()
    other.post(f"events/{ev['id']}/publish")
    assert bot.get(f"events/{ev['id']}").status_code == 404


def test_revoked_expired_and_malformed(admin):
    t = _token(admin)
    bot = Bot(admin.app, t["token"])
    assert bot.get("events").status_code == 200
    assert admin.request("DELETE", f"api-tokens/{t['id']}").status_code == 204
    assert bot.get("events").status_code == 401
    assert admin.request("DELETE", f"api-tokens/{t['id']}").status_code == 204  # idempotent

    t2 = _token(admin)
    with _sf()() as db:
        db.execute(
            update(ApiToken)
            .where(ApiToken.id == uuid.UUID(t2["id"]))
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        db.commit()
    assert Bot(admin.app, t2["token"]).get("events").status_code == 401
    assert Bot(admin.app, "oft_" + "x" * 43).get("events").status_code == 401
    c = TestClient(admin.app)
    assert c.get("/api/v1/events", headers={"Authorization": "Basic abc"}).status_code == 401
    # a bearer header is never silently ignored in favour of a cookie
    r = admin.get("events", headers={"Authorization": "Bearer nonsense"})
    assert r.status_code == 401


def test_service_accounts_are_not_people(admin):
    t = _token(admin, scopes=["events.create"])
    members = admin.get("organizations/current/members").json()
    assert t["service_user_id"] not in {m["user_id"] for m in members["items"]}
    with _sf()() as db:
        mid = db.scalar(
            select(Membership.id).where(Membership.user_id == uuid.UUID(t["service_user_id"]))
        )
    r = admin.put(
        f"organizations/current/members/{mid}/roles", {"assignments": [{"role": "org_admin"}]}
    )
    assert r.status_code == 404
    ev = admin.post(
        "events",
        {"title": "x", "template_id": template_id(admin, "training"), "starts_at": iso(future(48))},
    ).json()
    r = admin.post(f"events/{ev['id']}/invitations", {"user_ids": [t["service_user_id"]]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "unknown_users"
    # the service account cannot log in: its address is refused before any password check
    r = TestClient(admin.app).post(
        "/api/v1/auth/login",
        json={"email": f"svc-{t['id']}@service.officeflow.invalid", "password": "x" * 12},
    )
    assert r.status_code == 422


def test_expiry_bounds_and_limit(admin):
    r = admin.post("api-tokens", {"name": "x", "scopes": ["events.create"], "expires_in_days": 366})
    assert r.status_code == 422
    for _ in range(MAX_ACTIVE_TOKENS_PER_ORG):
        _token(admin)
    r = admin.post("api-tokens", {"name": "x", "scopes": ["events.create"]})
    assert r.status_code == 409 and r.json()["error"]["code"] == "api_token_limit"


def test_rotation_with_grace_period(admin):
    t = _token(admin)
    old = Bot(admin.app, t["token"])
    r = admin.post(f"api-tokens/{t['id']}/rotate", {"grace_hours": 1, "expires_in_days": 30})
    assert r.status_code == 200, r.text
    rotated = r.json()
    assert rotated["token"] != t["token"] and rotated["previous_expires_at"] is not None
    assert rotated["service_user_id"] == t["service_user_id"]
    new = Bot(admin.app, rotated["token"])
    assert new.get("events").status_code == 200
    assert old.get("events").status_code == 200  # still inside the grace period
    with _sf()() as db:
        db.execute(
            update(ApiToken)
            .where(ApiToken.id == uuid.UUID(t["id"]))
            .values(previous_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        db.commit()
    assert old.get("events").status_code == 401
    assert new.get("events").status_code == 200


def test_rotation_without_grace_and_revoked(admin):
    t = _token(admin)
    r = admin.post(f"api-tokens/{t['id']}/rotate", {"grace_hours": 0})
    assert r.status_code == 200
    assert Bot(admin.app, t["token"]).get("events").status_code == 401
    assert Bot(admin.app, r.json()["token"]).get("events").status_code == 200
    admin.request("DELETE", f"api-tokens/{t['id']}")
    r = admin.post(f"api-tokens/{t['id']}/rotate")
    assert r.status_code == 409 and r.json()["error"]["code"] == "api_token_inactive"
    assert Bot(admin.app, t["token"]).post(f"api-tokens/{t['id']}/rotate").status_code == 401


def test_rate_limit_per_token(admin, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "api_token_rate_limit_per_minute", 3)
    a = Bot(admin.app, _token(admin)["token"])
    b = Bot(admin.app, _token(admin)["token"])
    codes = [a.get("events").status_code for _ in range(4)]
    if codes[-1] == 200:  # crossed a minute boundary mid-test: one more try
        codes = [a.get("events").status_code for _ in range(4)]
    assert codes[-1] == 429
    r = a.get("events")
    assert r.status_code == 429 and r.json()["error"]["code"] == "rate_limited"
    assert 1 <= int(r.headers["Retry-After"]) <= 60
    assert b.get("events").status_code == 200  # limits are per token
    assert admin.get("events").status_code == 200  # people are not token-limited
