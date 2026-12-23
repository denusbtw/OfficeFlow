"""Migration 0013 on 0012 data that was legal under the old API, and boundary guards."""

import ast
import os
import pathlib
import uuid

import psycopg
from alembic import command
from alembic.config import Config

from tests.conftest import ADMIN_URL

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_0013_repairs_legacy_role_scopes():
    name = f"officeflow_upg_{uuid.uuid4().hex[:8]}"
    url = f"{ADMIN_URL.rsplit('/', 1)[0]}/{name}"
    sa_url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    previous = os.environ["OFFICEFLOW_DATABASE_URL"]
    try:
        os.environ["OFFICEFLOW_DATABASE_URL"] = sa_url
        cfg = Config(str(ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(ROOT / "migrations"))
        cfg.attributes["database_url"] = sa_url
        command.upgrade(cfg, "0012")
        org, dept, user, mem, inv = (str(uuid.uuid4()) for _ in range(5))
        with psycopg.connect(url) as conn:
            conn.execute(
                "INSERT INTO core.organizations (id, name, slug, timezone, locale, currency,"
                " status) VALUES (%s, 'Legacy', 'legacy-org', 'UTC', 'en', 'UAH', 'ACTIVE')",
                (org,),
            )
            conn.execute(
                "INSERT INTO identity.users (id, email, full_name, status, is_platform_operator,"
                " failed_login_count, email_notifications)"
                " VALUES (%s, 'a@b.example', 'A', 'ACTIVE', false, 0, true)",
                (user,),
            )
            conn.execute(
                "INSERT INTO core.departments (id, organization_id, name) VALUES (%s, %s, 'D')",
                (dept, org),
            )
            conn.execute(
                "INSERT INTO core.memberships (id, organization_id, user_id, status, kind)"
                " VALUES (%s, %s, %s, 'ACTIVE', 'MEMBER')",
                (mem, org, user),
            )
            for role in ("org_admin", "finance_approver"):
                conn.execute(
                    "INSERT INTO core.role_assignments (id, organization_id, membership_id, role,"
                    " department_id) VALUES (%s, %s, %s, %s, %s)",
                    (str(uuid.uuid4()), org, mem, role, dept),
                )
            conn.execute(
                "INSERT INTO core.invitations (id, organization_id, email, roles, token_hash,"
                " invited_by_user_id, expires_at, status) VALUES (%s, %s, 'c@d.example',"
                " jsonb_build_array(jsonb_build_object('role', 'finance_approver',"
                " 'department_id', %s::text)), 'h', %s, now() + interval '1 day', 'PENDING')",
                (inv, org, dept, user),
            )
        command.upgrade(cfg, "head")
        with psycopg.connect(url) as conn:
            roles = conn.execute(
                "SELECT role, department_id FROM core.role_assignments ORDER BY role"
            ).fetchall()
            assert roles == [("org_admin", None)]  # sole admin kept, approver removed
            actions = {r[0] for r in conn.execute("SELECT action FROM audit.audit_events")}
            assert actions == {
                "migration.admin_scope_widened",
                "migration.role_assignment_removed",
            }
            invited = conn.execute("SELECT roles FROM core.invitations").fetchone()[0]
            assert invited == [{"role": "employee", "department_id": None}]
    finally:
        os.environ["OFFICEFLOW_DATABASE_URL"] = previous
        with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


def _imports(path: pathlib.Path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                yield f"{node.module}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name


def test_core_does_not_import_domain_modules():
    allowed = {"app.modules", "app.modules.registry"}
    bad = [
        (p.name, target)
        for p in (ROOT / "app" / "core").glob("*.py")
        for target in _imports(p)
        if target.startswith("app.modules") and target not in allowed
    ]
    assert bad == []


def test_modules_do_not_import_each_others_private_names():
    base = ROOT / "app" / "modules"
    bad = []
    for path in base.glob("*/*.py"):
        own = f"app.modules.{path.parent.name}"
        for target in _imports(path):
            if target.startswith("app.modules.") and not target.startswith(own):
                if any(part.startswith("_") for part in target.split(".")):
                    bad.append((str(path.relative_to(base)), target))
    assert bad == []
