"""Core tables: identity (users, sessions) and tenancy (organizations, departments,
memberships, role assignments, invitations, module configuration), plus audit and
idempotency records.

Tenant integrity rule: every tenant-owned child references its parent through a
composite foreign key (organization_id, parent_id) -> parent(organization_id, id),
so the database itself rejects a row that points into another tenant.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import CITEXT, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, created_at_col, uuid_pk

# ---------------------------------------------------------------- identity


class User(Base):
    __tablename__ = "users"
    __table_args__ = {"schema": "identity"}

    id: Mapped[uuid.UUID] = uuid_pk()
    email: Mapped[str] = mapped_column(CITEXT, unique=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    password_hash: Mapped[str | None] = mapped_column(Text)  # null => SSO-only account
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE")
    # Infrastructure role. Grants NO access to tenant business data by itself.
    is_platform_operator: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    failed_login_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Notification e-mails (ADR-0016). Invitations are always sent.
    email_notifications: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    # Language of notifications and e-mails; null follows the organization.
    locale: Mapped[str | None] = mapped_column(String(16))
    created_at: Mapped[datetime] = created_at_col()


class PasswordResetToken(Base):
    """Single-use, short-lived. Only the digest is stored; a user has at most one."""

    __tablename__ = "password_reset_tokens"
    __table_args__ = {"schema": "identity"}

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id", ondelete="CASCADE"), primary_key=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class UserSession(Base):
    __tablename__ = "sessions"
    __table_args__ = (
        Index("ix_sessions_user_id", "user_id"),
        {"schema": "identity"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id", ondelete="CASCADE"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    csrf_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = created_at_col()
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    user_agent: Mapped[str | None] = mapped_column(String(300))


# ---------------------------------------------------------------- tenancy


class Organization(Base):
    __tablename__ = "organizations"
    __table_args__ = (
        CheckConstraint("slug ~ '^[a-z0-9][a-z0-9-]{1,62}$'", name="slug_format"),
        CheckConstraint("status IN ('ACTIVE','SUSPENDED','ARCHIVED')", name="status"),
        {"schema": "core"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(63), unique=True, nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    locale: Mapped[str] = mapped_column(String(16), nullable=False, default="en")
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE")
    created_at: Mapped[datetime] = created_at_col()


class Department(Base):
    __tablename__ = "departments"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_departments_org_id"),
        UniqueConstraint("organization_id", "name", name="uq_departments_org_name"),
        ForeignKeyConstraint(
            ["organization_id", "parent_id"],
            ["core.departments.organization_id", "core.departments.id"],
            name="fk_departments_parent",
        ),
        {"schema": "core"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False
    )
    parent_id: Mapped[uuid.UUID | None] = mapped_column()
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = created_at_col()


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_memberships_org_id"),
        UniqueConstraint("organization_id", "user_id", name="uq_memberships_org_user"),
        ForeignKeyConstraint(
            ["organization_id", "department_id"],
            ["core.departments.organization_id", "core.departments.id"],
            name="fk_memberships_department",
        ),
        CheckConstraint("status IN ('ACTIVE','DEACTIVATED')", name="status"),
        CheckConstraint("kind IN ('MEMBER','SERVICE')", name="kind"),
        CheckConstraint("kind = 'MEMBER' OR department_id IS NULL", name="service_no_department"),
        Index("ix_memberships_user_id", "user_id"),
        {"schema": "core"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id"), nullable=False)
    department_id: Mapped[uuid.UUID | None] = mapped_column()
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE")
    # SERVICE = API-token service account (ADR-0011): never a person, excluded
    # from member lists, audiences and invitations; permissions come from the
    # token's scopes, never from role assignments.
    kind: Mapped[str] = mapped_column(
        String(10), nullable=False, default="MEMBER", server_default="MEMBER"
    )
    created_at: Mapped[datetime] = created_at_col()


class RoleAssignment(Base):
    __tablename__ = "role_assignments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "membership_id"],
            ["core.memberships.organization_id", "core.memberships.id"],
            ondelete="CASCADE",
            name="fk_role_assignments_membership",
        ),
        ForeignKeyConstraint(
            ["organization_id", "department_id"],
            ["core.departments.organization_id", "core.departments.id"],
            name="fk_role_assignments_department",
        ),
        CheckConstraint(
            "(role = 'department_manager' AND department_id IS NOT NULL) "
            "OR (role <> 'department_manager' AND department_id IS NULL)",
            name="role_scope",
        ),
        # NULLS NOT DISTINCT: one org-wide assignment of a role per membership.
        Index(
            "uq_role_assignments_scope",
            "membership_id",
            "role",
            "department_id",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        {"schema": "core"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False
    )
    membership_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    role: Mapped[str] = mapped_column(String(40), nullable=False)
    department_id: Mapped[uuid.UUID | None] = mapped_column()  # null => organization-wide
    created_at: Mapped[datetime] = created_at_col()


class Invitation(Base):
    __tablename__ = "invitations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "department_id"],
            ["core.departments.organization_id", "core.departments.id"],
            name="fk_invitations_department",
        ),
        CheckConstraint("status IN ('PENDING','ACCEPTED','REVOKED','EXPIRED')", name="status"),
        Index(
            "uq_invitations_pending_email",
            "organization_id",
            "email",
            unique=True,
            postgresql_where=text("status = 'PENDING'"),
        ),
        {"schema": "core"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False
    )
    email: Mapped[str] = mapped_column(CITEXT, nullable=False)
    roles: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    department_id: Mapped[uuid.UUID | None] = mapped_column()
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="PENDING")
    invited_by_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity.users.id"), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = created_at_col()


class ModuleConfiguration(Base):
    __tablename__ = "module_configurations"
    __table_args__ = (
        CheckConstraint(
            "lifecycle_state IN ('INSTALLED','ENABLED','DISABLED','ARCHIVED','UNINSTALLED')",
            name="lifecycle_state",
        ),
        CheckConstraint(
            "(enabled AND lifecycle_state = 'ENABLED') "
            "OR (NOT enabled AND lifecycle_state <> 'ENABLED')",
            name="enabled_sync",
        ),
        {"schema": "core"},
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), primary_key=True
    )
    module_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    lifecycle_state: Mapped[str] = mapped_column(
        String(20), nullable=False, default="ENABLED", server_default="ENABLED"
    )
    schema_version: Mapped[str] = mapped_column(
        String(32), nullable=False, default="1.0.0", server_default="1.0.0"
    )
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class OrgUnit(Base):
    """Flexible organizational structure: branches, offices, floors, and teams
    alongside departments without forcing one rigid tree (CO-05)."""

    __tablename__ = "org_units"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_org_units_org_id"),
        UniqueConstraint("organization_id", "unit_type", "name", name="uq_org_units_type_name"),
        ForeignKeyConstraint(
            ["organization_id", "parent_id"],
            ["core.org_units.organization_id", "core.org_units.id"],
            name="fk_org_units_parent",
        ),
        CheckConstraint("unit_type IN ('BRANCH','OFFICE','FLOOR','TEAM')", name="unit_type"),
        {"schema": "core"},
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), nullable=False
    )
    unit_type: Mapped[str] = mapped_column(String(20), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    code: Mapped[str | None] = mapped_column(String(64))
    parent_id: Mapped[uuid.UUID | None] = mapped_column()
    location: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = created_at_col()


class OrgUnitMember(Base):
    """Many-to-many membership in organizational units (e.g. an employee belongs to
    an Office AND multiple cross-functional Teams)."""

    __tablename__ = "org_unit_members"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "org_unit_id"],
            ["core.org_units.organization_id", "core.org_units.id"],
            ondelete="CASCADE",
            name="fk_org_unit_members_unit",
        ),
        {"schema": "core"},
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    org_unit_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id"), primary_key=True)
    role_in_unit: Mapped[str] = mapped_column(
        String(40), nullable=False, default="MEMBER", server_default="MEMBER"
    )
    created_at: Mapped[datetime] = created_at_col()


# ---------------------------------------------------------------- reliability / audit


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_events_org_entity", "organization_id", "entity_type", "entity_id"),
        {"schema": "audit"},
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    organization_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("core.organizations.id"))
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("identity.users.id"))
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(50), nullable=False)
    entity_id: Mapped[str | None] = mapped_column(String(64))
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = created_at_col()


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = {"schema": "core"}

    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("core.organizations.id"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id"), primary_key=True)
    scope: Mapped[str] = mapped_column(String(64), primary_key=True)
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    response_body: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = created_at_col()
