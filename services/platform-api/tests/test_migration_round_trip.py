"""Revisions of this release on a database with data in it, not on an empty one."""

import pathlib
import uuid

import psycopg
import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext

from app.core.db import Base, get_engine
from tests import test_finance_money_trail as money
from tests.conftest import ADMIN_URL, TEST_DB

org = money.org
SERVICE_DIR = pathlib.Path(__file__).resolve().parent.parent


@pytest.fixture
def copy():
    """A copy of the test database with what the test has put into it so far."""
    name = f"officeflow_copy_{uuid.uuid4().hex[:8]}"
    url = f"{ADMIN_URL.rsplit('/', 1)[0]}/{name}"
    cfg = Config(str(SERVICE_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(SERVICE_DIR / "migrations"))
    cfg.attributes["database_url"] = url.replace("postgresql://", "postgresql+psycopg://", 1)

    def make():
        get_engine().dispose()
        with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
            conn.execute(f"CREATE DATABASE {name} TEMPLATE {TEST_DB}")
        return url, cfg

    yield make
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


SCHEMAS = {"identity", "core", "events", "booking", "audit", "finance", "integration", "food"}


def rows(url):
    with psycopg.connect(url) as conn:
        tables = conn.execute(
            "SELECT schemaname, tablename FROM pg_tables"
            " WHERE schemaname NOT IN ('pg_catalog', 'information_schema')"
            " AND tablename <> 'alembic_version'"
        ).fetchall()
        return {
            f"{s}.{t}": conn.execute(f'SELECT count(*) FROM "{s}"."{t}"').fetchone()[0]
            for s, t in tables
        }


def test_downgrade_and_upgrade_keep_the_data(org, copy, monkeypatch):
    admin, emp, cat, _ = org
    r = money.approved(admin, emp, cat, 100_00, kind="REIMBURSEMENT")
    money.ok(money.spend(emp, r["id"], 60_00))
    money.ok(admin.post(f"finance/requests/{r['id']}/payout", {"payout_status": "PAID"}))
    purchase = money.approved(admin, emp, cat, 100_00)
    money.ok(money.invoice(admin, 50_00, request_id=purchase["id"]))
    url, cfg = copy()
    monkeypatch.setenv("OFFICEFLOW_DATABASE_URL", cfg.attributes["database_url"])
    before = rows(url)
    assert before["finance.invoices"] == 1

    # An older schema cannot store additive AI/Telegram metadata. Password
    # session provenance is intentionally NOT guessed for sessions restored
    # from 0016; the 0023 switch gate treats such sessions as unknown.
    origins = "identity.telegram_session_origins"
    additive = {
        "integration.telegram_ai_jobs",
        "integration.telegram_ai_rsvp_grants",
        "integration.telegram_ai_booking_cancel_grants",
        "identity.telegram_profile_scopes",
        "identity.telegram_profile_grants",
        "identity.telegram_profile_selections",
        "identity.telegram_profile_proofs",
        "integration.telegram_private_delivery_epochs",
        origins,
    }
    assert all(before[name] == 0 for name in additive if name != origins)
    assert 0 < before[origins] <= before["identity.sessions"]
    command.downgrade(cfg, "0016")
    assert rows(url) == {name: count for name, count in before.items() if name not in additive}
    command.upgrade(cfg, "head")
    assert rows(url) == {**before, origins: 0}
    with psycopg.connect(url) as conn:
        paid = conn.execute(
            "SELECT paid_out_minor FROM finance.expense_requests WHERE id = %s", (r["id"],)
        ).fetchone()
        open_tables = conn.execute(
            "SELECT count(*) FROM pg_class c JOIN pg_policy p ON p.polrelid = c.oid"
            " WHERE NOT c.relrowsecurity"
        ).fetchone()
    assert paid == (60_00,)
    assert open_tables == (0,)


def test_the_models_describe_the_migrated_schema(admin):
    """`alembic revision --autogenerate` starts from an empty difference. The audit trigger
    functions and RLS policies are outside what it compares; other tests cover those."""

    def include(name, type_, _):
        return type_ != "schema" or name in SCHEMAS

    with get_engine().connect() as conn:
        context = MigrationContext.configure(
            conn, opts={"include_schemas": True, "include_name": include, "compare_type": True}
        )
        found = compare_metadata(context, Base.metadata)
    assert [d for d in found if _schema(d) in SCHEMAS] == []


def _schema(difference):
    """The schema of an autogenerate entry; column changes come as a list of tuples."""
    if isinstance(difference, list):
        return difference[0][1]
    item = difference[1]
    return item if isinstance(item, str) else getattr(item, "table", item).schema
