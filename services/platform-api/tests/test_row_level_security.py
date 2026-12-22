"""PostgreSQL enforces the tenant boundary for API requests (ADR-0002, DB-06)."""

import uuid

import pytest
from fastapi import APIRouter
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from app.core import db as core_db
from app.core.context import DbSession, Tenant
from app.core.tenancy import enter_tenant
from tests.conftest import create_department, create_org, signup_login


@pytest.fixture
def two_orgs(app, admin):
    create_department(admin, "Mine")
    other = signup_login(app, name="Other Admin")
    create_org(other)
    create_department(other, "Theirs")
    return admin, other


def _departments(db) -> set[str]:
    # Deliberately without an organization filter: the bug RLS must contain.
    return set(db.scalars(text("SELECT name FROM core.departments")))


def test_a_forgotten_filter_in_a_request_does_not_leak(app, two_orgs):
    admin, other = two_orgs
    router = APIRouter()

    @router.get("/api/v1/_leaky")
    def leaky(ctx: Tenant, db: DbSession):
        first = _departments(db)
        db.commit()  # the confinement must survive the end of the transaction
        second = _departments(db)
        db.rollback()
        with db.begin_nested():
            third = _departments(db)
        return [sorted(first), sorted(second), sorted(third)]

    app.include_router(router)
    try:
        assert admin.get("/api/v1/_leaky").json() == [["Mine"]] * 3
        assert other.get("/api/v1/_leaky").json() == [["Theirs"]] * 3
    finally:
        app.router.routes.pop()


def test_tenant_session_cannot_write_or_move_rows_to_another_organization(two_orgs):
    admin, other = two_orgs
    with core_db.session_factory()() as db:
        enter_tenant(db, uuid.UUID(admin.org))
        with pytest.raises(ProgrammingError, match="row-level security"):
            db.execute(
                text(
                    "INSERT INTO core.departments (id, organization_id, name) "
                    "VALUES (gen_random_uuid(), :org, 'Planted')"
                ),
                {"org": other.org},
            )
        db.rollback()
        with pytest.raises(ProgrammingError, match="row-level security"):
            db.execute(text("UPDATE core.departments SET organization_id = :o"), {"o": other.org})
        db.rollback()
        hit = db.execute(text("DELETE FROM core.departments WHERE name = 'Theirs'"))
        assert hit.rowcount == 0
        with pytest.raises(ProgrammingError, match="permission denied"):
            db.execute(text("DELETE FROM audit.audit_events"))
        db.rollback()
        with pytest.raises(RuntimeError, match="cannot move"):
            enter_tenant(db, uuid.UUID(other.org))


def test_without_an_organization_the_tenant_role_sees_nothing(two_orgs):
    with core_db.get_engine().begin() as conn:
        conn.execute(text("SET LOCAL ROLE officeflow_tenant"))
        assert _departments(conn) == set()


def test_pooled_connections_return_to_the_login_role(two_orgs):
    admin, _ = two_orgs
    with core_db.get_engine().connect() as conn:
        login = conn.scalar(text("SELECT current_user"))
    with core_db.session_factory()() as db:
        enter_tenant(db, uuid.UUID(admin.org))
        assert db.scalar(text("SELECT current_user")) == "officeflow_tenant"
        db.commit()
    for _ in range(3):
        with core_db.get_engine().connect() as conn:
            assert conn.scalar(text("SELECT current_user")) == login
            assert not conn.scalar(text("SELECT current_setting('app.current_org_id', true)"))


def test_every_tenant_table_is_covered(database):
    """A new table with organization_id must come with the policy."""
    with core_db.get_engine().connect() as conn:
        missing = conn.scalars(
            text(
                """
                SELECT c.oid::regclass::text FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'organization_id'
                WHERE c.relkind = 'r' AND n.nspname <> 'public' AND NOT (
                    c.relrowsecurity AND EXISTS (
                        SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid
                        AND p.polroles = ARRAY['officeflow_tenant'::regrole::oid]
                    )
                )
                """
            )
        ).all()
    assert missing == []
