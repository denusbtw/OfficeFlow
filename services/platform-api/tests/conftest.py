"""Tests run against a real PostgreSQL (exclusion constraints, row locks and
composite FKs are part of what is being tested). The schema is built by the
Alembic migration itself, so the migration is exercised on every run.

OFFICEFLOW_TEST_ADMIN_URL: a superuser URL on the test server (database is
created/dropped by the suite).
"""

import os
import uuid
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

ADMIN_URL = os.environ.get(
    "OFFICEFLOW_TEST_ADMIN_URL", "postgresql://postgres@localhost:5432/postgres"
)
TEST_DB = "officeflow_test"
_base = ADMIN_URL.rsplit("/", 1)[0]
TEST_URL = f"{_base}/{TEST_DB}".replace("postgresql://", "postgresql+psycopg://", 1)

os.environ["OFFICEFLOW_DATABASE_URL"] = TEST_URL
os.environ["OFFICEFLOW_COOKIE_SECURE"] = "false"
os.environ.setdefault("OFFICEFLOW_AUTH_RATE_LIMIT_PER_MINUTE", "0")
# Stored secrets are encrypted in tests too (ADR-0012); random key per run.
os.environ.setdefault(
    "OFFICEFLOW_SECRETS_KEYS", "t1:" + __import__("base64").b64encode(os.urandom(32)).decode()
)

from app.core.config import get_settings  # noqa: E402
from app.core.db import reset_engine  # noqa: E402

TABLES = [
    "identity.telegram_profile_scopes",
    "food.fulfillment_groups",
    "food.shared_item_shares",
    "food.shared_items",
    "food.order_lines",
    "food.session_vendors",
    "food.sessions",
    "food.menu_items",
    "food.vendors",
    "finance.exchange_rates",
    "finance.invoices",
    "finance.tax_rules",
    "finance.expense_adjustments",
    "finance.expense_records",
    "finance.approval_steps",
    "finance.expense_requests",
    "finance.approval_policy_steps",
    "finance.approval_policies",
    "finance.budgets",
    "finance.projects",
    "finance.cost_centers",
    "finance.delegations",
    "finance.categories",
    "core.notifications",
    "integration.webhook_deliveries",
    "integration.webhook_subscriptions",
    "integration.outbox_deliveries",
    "integration.outbox_events",
    "integration.scheduled_jobs",
    "events.event_check_in_tokens",
    "events.event_reminders",
    "events.event_guests",
    "booking.department_quotas",
    "booking.waitlist",
    "booking.calendar_sync_issues",
    "booking.mock_calendar_events",
    "booking.mock_calendars",
    "booking.bookings",
    "booking.resources",
    "booking.floor_plans",
    "booking.calendar_connections",
    "events.event_participants",
    "events.events",
    "events.event_series",
    "events.event_attendance",
    "events.event_sessions",
    "audit.audit_events",
    "core.idempotency_keys",
    "core.module_configurations",
    "core.invitations",
    "core.role_assignments",
    "core.memberships",
    "core.org_unit_members",
    "core.org_units",
    "core.departments",
    "integration.email_messages",
    "integration.telegram_messages",
    "integration.telegram_destinations",
    "integration.telegram_updates",
    "identity.telegram_auth_replays",
    "identity.telegram_link_codes",
    "identity.telegram_accounts",
    "identity.api_token_usage",
    "identity.api_tokens",
    "identity.sessions",
]


@pytest.fixture(scope="session", autouse=True)
def database():
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {TEST_DB}")
    get_settings.cache_clear()
    reset_engine()
    cfg = Config(os.path.join(os.path.dirname(__file__), "..", "alembic.ini"))
    cfg.set_main_option(
        "script_location", os.path.join(os.path.dirname(__file__), "..", "migrations")
    )
    cfg.attributes["database_url"] = TEST_URL
    command.upgrade(cfg, "head")
    yield
    reset_engine()


@pytest.fixture(autouse=True)
def clean(database):
    url = TEST_URL.replace("+psycopg", "")
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(f"TRUNCATE {', '.join(TABLES)} CASCADE")
        conn.execute("DELETE FROM events.event_templates WHERE organization_id IS NOT NULL")
        conn.execute("DELETE FROM core.organizations")
        conn.execute("DELETE FROM identity.users")
    yield


@pytest.fixture(scope="session")
def app(database):
    from app.main import create_app

    return create_app()


class Api:
    """Thin client that behaves like the SPA: cookies, CSRF header, org header."""

    def __init__(self, app, email: str):
        self.app = app
        self.client = TestClient(app)
        self.email = email
        self.csrf: str | None = None
        self.org: str | None = None
        self.user_id: str | None = None

    def clone(self) -> "Api":
        other = Api(self.app, self.email)
        other.client.cookies = self.client.cookies
        other.csrf, other.org, other.user_id = self.csrf, self.org, self.user_id
        return other

    def request(
        self,
        method: str,
        path: str,
        *,
        org: str | None = "default",
        headers=None,
        csrf: bool = True,
        **kw,
    ):
        h = dict(headers or {})
        if csrf and self.csrf:
            h.setdefault("X-CSRF-Token", self.csrf)
        org_id = self.org if org == "default" else org
        if org_id:
            h.setdefault("X-Organization-Id", org_id)
        url = path if path.startswith("/") else f"/api/v1/{path}"
        return self.client.request(method, url, headers=h, **kw)

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, json=None, **kw):
        return self.request("POST", path, json=json, **kw)

    def patch(self, path, json=None, **kw):
        return self.request("PATCH", path, json=json, **kw)

    def delete(self, path, **kw):
        return self.request("DELETE", path, **kw)

    def put(self, path, json=None, **kw):
        return self.request("PUT", path, json=json, **kw)


PASSWORD = "correct horse battery staple"


def signup_login(app, email: str | None = None, name: str = "Test User") -> Api:
    email = email or f"user-{uuid.uuid4().hex[:8]}@example.com"
    api = Api(app, email)
    r = api.post("auth/signup", {"email": email, "password": PASSWORD, "full_name": name}, org=None)
    assert r.status_code == 201, r.text
    api.user_id = r.json()["id"]
    r = api.post("auth/login", {"email": email, "password": PASSWORD}, org=None)
    assert r.status_code == 200, r.text
    api.csrf = r.json()["csrf_token"]
    return api


def create_org(api: Api, slug: str | None = None) -> str:
    slug = slug or f"org-{uuid.uuid4().hex[:8]}"
    r = api.post(
        "organizations",
        {"name": slug.title(), "slug": slug, "timezone": "Europe/Kyiv", "currency": "UAH"},
        org=None,
    )
    assert r.status_code == 201, r.text
    api.org = r.json()["id"]
    return api.org


def add_member(admin: Api, roles=None, department_id=None, name="Member") -> Api:
    user = signup_login(admin.app, name=name)
    body = {"email": user.email, "department_id": department_id}
    if roles is not None:
        body["roles"] = roles
    r = admin.post("organizations/current/invitations", body)
    assert r.status_code == 201, r.text
    r = user.post("invitations/accept", {"token": r.json()["token"]}, org=None)
    assert r.status_code == 200, r.text
    user.org = admin.org
    return user


def create_department(admin: Api, name: str) -> str:
    r = admin.post("departments", {"name": name})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def future(hours: float = 48, minutes: float = 0) -> datetime:
    base = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) + timedelta(days=2)
    return base + timedelta(hours=hours - 48, minutes=minutes)


def iso(dt: datetime) -> str:
    return dt.isoformat()


def template_id(api: Api, key: str) -> str:
    r = api.get("event-templates")
    assert r.status_code == 200, r.text
    return next(t["id"] for t in r.json() if t["key"] == key)


@pytest.fixture
def admin(app) -> Api:
    a = signup_login(app, name="Alice Admin")
    create_org(a)
    return a


def drain() -> dict[str, int]:
    """Run the outbox dispatcher until nothing is due (what the worker does)."""
    from app.core import db as dbmod
    from app.core.outbox import dispatch_once

    dbmod.get_engine()
    total = {"delivered": 0, "retried": 0, "dead": 0}
    while True:
        stats = dispatch_once(dbmod._SessionLocal)
        for k, v in stats.items():
            total[k] += v
        if not any(stats.values()):
            return total
