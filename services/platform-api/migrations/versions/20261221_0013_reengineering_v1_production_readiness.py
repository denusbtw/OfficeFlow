"""reengineering v1 production readiness: module lifecycle, RBAC constraints,
events waitlists & guests, booking universal types/floor plans/shared capacity/
checkin/waitlist, food allergens/adjustments/constraints, finance adjustments/
receipts/tax adapters.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-21 18:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _repair_role_scopes() -> None:
    """Before 0013 any role could carry a department, and a department manager could
    lack one. Such rows are removed (never widened) and recorded in the audit log."""
    bad = (
        "(role = 'department_manager' AND department_id IS NULL) "
        "OR (role <> 'department_manager' AND department_id IS NOT NULL)"
    )
    # The one exception to "never widen": an organization whose only administrators
    # are department-scoped would otherwise be locked out.
    op.execute(
        """
        WITH candidates AS (
            SELECT DISTINCT ON (ra.organization_id) ra.id, ra.organization_id, ra.membership_id
            FROM core.role_assignments ra
            JOIN core.memberships m ON m.id = ra.membership_id AND m.status = 'ACTIVE'
            WHERE ra.role = 'org_admin' AND ra.department_id IS NOT NULL
              AND NOT EXISTS (
                SELECT 1 FROM core.role_assignments o
                JOIN core.memberships om ON om.id = o.membership_id AND om.status = 'ACTIVE'
                WHERE o.organization_id = ra.organization_id
                  AND o.role = 'org_admin' AND o.department_id IS NULL)
            ORDER BY ra.organization_id, ra.id
        ), widened AS (
            UPDATE core.role_assignments ra SET department_id = NULL
            FROM candidates c WHERE ra.id = c.id
            RETURNING ra.organization_id, ra.membership_id
        )
        INSERT INTO audit.audit_events (organization_id, action, entity_type, entity_id, data)
        SELECT organization_id, 'migration.admin_scope_widened', 'membership',
               membership_id::text, '{}'::jsonb
        FROM widened
        """
    )
    op.execute(
        f"""
        WITH removed AS (
            DELETE FROM core.role_assignments WHERE {bad}
            RETURNING organization_id, membership_id, role, department_id
        )
        INSERT INTO audit.audit_events (organization_id, action, entity_type, entity_id, data)
        SELECT organization_id, 'migration.role_assignment_removed', 'membership',
               membership_id::text,
               jsonb_build_object('role', role, 'department_id', department_id)
        FROM removed
        """  # noqa: S608 - constant predicate
    )
    # Nobody is left without any role.
    op.execute(
        """
        INSERT INTO core.role_assignments (id, organization_id, membership_id, role)
        SELECT gen_random_uuid(), m.organization_id, m.id, 'employee'
        FROM core.memberships m
        WHERE m.kind = 'MEMBER'
          AND NOT EXISTS (SELECT 1 FROM core.role_assignments r WHERE r.membership_id = m.id)
        """
    )
    # Accepting a pending invitation with such a role would now violate the constraint.
    op.execute(
        """
        UPDATE core.invitations i SET roles = COALESCE(
            (SELECT jsonb_agg(r) FROM jsonb_array_elements(i.roles) r
             WHERE (r->>'role' = 'department_manager') = (r->>'department_id' IS NOT NULL)),
            '[{"role": "employee", "department_id": null}]'::jsonb)
        WHERE i.status = 'PENDING'
        """
    )


def upgrade() -> None:
    # ------------------------------------------------------------------ core
    op.add_column(
        "module_configurations",
        sa.Column(
            "lifecycle_state",
            sa.String(length=20),
            server_default="ENABLED",
            nullable=False,
        ),
        schema="core",
    )
    op.execute(
        "UPDATE core.module_configurations "
        "SET lifecycle_state = CASE WHEN enabled THEN 'ENABLED' ELSE 'DISABLED' END"
    )
    op.create_check_constraint(
        op.f("ck_module_configurations_lifecycle_state"),
        "module_configurations",
        "lifecycle_state IN ('INSTALLED','ENABLED','DISABLED','ARCHIVED','UNINSTALLED')",
        schema="core",
    )
    op.create_check_constraint(
        op.f("ck_module_configurations_enabled_sync"),
        "module_configurations",
        "(enabled AND lifecycle_state = 'ENABLED') OR (NOT enabled AND lifecycle_state <> 'ENABLED')",
        schema="core",
    )

    _repair_role_scopes()
    op.create_check_constraint(
        op.f("ck_role_assignments_role_scope"),
        "role_assignments",
        "(role = 'department_manager' AND department_id IS NOT NULL) "
        "OR (role <> 'department_manager' AND department_id IS NULL)",
        schema="core",
    )

    op.drop_constraint(op.f("ck_invitations_status"), "invitations", schema="core", type_="check")
    op.create_check_constraint(
        op.f("ck_invitations_status"),
        "invitations",
        "status IN ('PENDING','ACCEPTED','REVOKED','EXPIRED')",
        schema="core",
    )

    # ------------------------------------------------------------------ integration
    op.drop_constraint(
        op.f("ck_outbox_deliveries_status"),
        "outbox_deliveries",
        schema="integration",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_outbox_deliveries_status"),
        "outbox_deliveries",
        "status IN ('PENDING','DELIVERED','DEAD','DISCARDED')",
        schema="integration",
    )
    op.drop_constraint(
        op.f("ck_email_messages_status"),
        "email_messages",
        schema="integration",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_email_messages_status"),
        "email_messages",
        "status IN ('PENDING','SENT','DEAD','SUPPRESSED')",
        schema="integration",
    )
    op.drop_constraint(
        op.f("ck_telegram_messages_status"),
        "telegram_messages",
        schema="integration",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_telegram_messages_status"),
        "telegram_messages",
        "status IN ('PENDING','SENT','DEAD','SUPPRESSED')",
        schema="integration",
    )

    # ------------------------------------------------------------------ events
    op.drop_constraint(
        op.f("ck_event_participants_rsvp_status"),
        "event_participants",
        schema="events",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_event_participants_rsvp_status"),
        "event_participants",
        "rsvp_status IN ('INVITED','ACCEPTED','DECLINED','TENTATIVE','CANCELLED','WAITLISTED')",
        schema="events",
    )
    op.create_table(
        "event_guests",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("full_name", sa.String(length=200), nullable=False),
        sa.Column("email", postgresql.CITEXT(), nullable=True),
        sa.Column("company", sa.String(length=200), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="INVITED"),
        sa.Column("checked_in_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("invited_by_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('INVITED','CONFIRMED','CHECKED_IN','CANCELLED')",
            name=op.f("ck_event_guests_status"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "event_id"],
            ["events.events.organization_id", "events.events.id"],
            name="fk_event_guests_event",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["invited_by_user_id"],
            ["identity.users.id"],
            name=op.f("fk_event_guests_invited_by_user_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_event_guests")),
        schema="events",
    )
    op.create_index(
        "ix_event_guests_event",
        "event_guests",
        ["organization_id", "event_id"],
        unique=False,
        schema="events",
    )

    # ------------------------------------------------------------------ booking
    op.create_table(
        "floor_plans",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("floor", sa.String(length=50), nullable=False, server_default=""),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("width", sa.Integer(), nullable=False, server_default="1000"),
        sa.Column("height", sa.Integer(), nullable=False, server_default="600"),
        sa.Column(
            "layout", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="{}"
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("width > 0 AND height > 0", name=op.f("ck_floor_plans_dimensions")),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["core.organizations.id"],
            name=op.f("fk_floor_plans_organization_id_organizations"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_floor_plans")),
        sa.UniqueConstraint("organization_id", "id", name="uq_floor_plans_org_id"),
        sa.UniqueConstraint("organization_id", "name", name="uq_floor_plans_org_name"),
        schema="booking",
    )
    op.drop_constraint(op.f("ck_resources_type"), "resources", schema="booking", type_="check")
    op.create_check_constraint(
        op.f("ck_resources_type"),
        "resources",
        "resource_type IN ('ROOM','EQUIPMENT','WORKSTATION','PARKING','CUSTOM','OTHER')",
        schema="booking",
    )
    op.add_column(
        "resources", sa.Column("custom_type", sa.String(length=64), nullable=True), schema="booking"
    )
    op.add_column(
        "resources", sa.Column("floor", sa.String(length=50), nullable=True), schema="booking"
    )
    op.add_column(
        "resources", sa.Column("zone", sa.String(length=100), nullable=True), schema="booking"
    )
    op.add_column(
        "resources", sa.Column("floor_plan_id", sa.Uuid(), nullable=True), schema="booking"
    )
    op.add_column("resources", sa.Column("map_x", sa.Integer(), nullable=True), schema="booking")
    op.add_column("resources", sa.Column("map_y", sa.Integer(), nullable=True), schema="booking")
    op.add_column(
        "resources",
        sa.Column("is_shared_capacity", sa.Boolean(), server_default="false", nullable=False),
        schema="booking",
    )
    op.create_check_constraint(
        op.f("ck_resources_shared_capacity"),
        "resources",
        "NOT is_shared_capacity OR capacity IS NOT NULL",
        schema="booking",
    )
    op.create_foreign_key(
        "fk_resources_floor_plan",
        "resources",
        "floor_plans",
        ["organization_id", "floor_plan_id"],
        ["organization_id", "id"],
        source_schema="booking",
        referent_schema="booking",
        ondelete="SET NULL",
    )

    op.add_column(
        "bookings", sa.Column("booked_for_user_id", sa.Uuid(), nullable=True), schema="booking"
    )
    op.add_column(
        "bookings", sa.Column("recurrence_group_id", sa.Uuid(), nullable=True), schema="booking"
    )
    op.add_column(
        "bookings",
        sa.Column("is_shared_capacity", sa.Boolean(), server_default="false", nullable=False),
        schema="booking",
    )
    op.add_column(
        "bookings",
        sa.Column("checked_in_at", sa.DateTime(timezone=True), nullable=True),
        schema="booking",
    )
    op.create_foreign_key(
        op.f("fk_bookings_booked_for_user_id_users"),
        "bookings",
        "users",
        ["booked_for_user_id"],
        ["id"],
        source_schema="booking",
        referent_schema="identity",
    )
    op.drop_constraint(op.f("ck_bookings_status"), "bookings", schema="booking", type_="check")
    op.create_check_constraint(
        op.f("ck_bookings_status"),
        "bookings",
        "status IN ('PENDING_EXTERNAL','CONFIRMED','REJECTED','SYNC_ERROR','CANCELLED','NO_SHOW')",
        schema="booking",
    )
    op.execute("ALTER TABLE booking.bookings DROP CONSTRAINT ex_bookings_no_overlap")
    op.execute(
        "ALTER TABLE booking.bookings ADD CONSTRAINT ex_bookings_no_overlap "
        "EXCLUDE USING gist (resource_id WITH =, period WITH &&) "
        "WHERE (NOT is_shared_capacity AND status IN ('CONFIRMED','PENDING_EXTERNAL','SYNC_ERROR'))"
    )

    op.create_table(
        "waitlist",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("resource_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("purpose", sa.String(length=300), nullable=False, server_default=""),
        sa.Column("attendee_count", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="WAITING"),
        sa.Column("promoted_booking_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("ends_at > starts_at", name=op.f("ck_waitlist_period")),
        sa.CheckConstraint(
            "attendee_count IS NULL OR attendee_count > 0", name=op.f("ck_waitlist_attendees")
        ),
        sa.CheckConstraint(
            "status IN ('WAITING','PROMOTED','CANCELLED','EXPIRED')",
            name=op.f("ck_waitlist_status"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "resource_id"],
            ["booking.resources.organization_id", "booking.resources.id"],
            name="fk_waitlist_resource",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["identity.users.id"],
            name=op.f("fk_waitlist_user_id_users"),
        ),
        sa.ForeignKeyConstraint(
            ["promoted_booking_id"],
            ["booking.bookings.id"],
            name=op.f("fk_waitlist_promoted_booking_id_bookings"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_waitlist")),
        schema="booking",
    )
    op.create_index(
        "ix_booking_waitlist_resource_status",
        "waitlist",
        ["resource_id", "status", "created_at"],
        unique=False,
        schema="booking",
    )

    # ------------------------------------------------------------------ food
    op.add_column(
        "menu_items",
        sa.Column(
            "allergens",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="[]",
            nullable=False,
        ),
        schema="food",
    )
    op.create_check_constraint(
        op.f("ck_sessions_delivery_after_deadline"),
        "sessions",
        "delivery_at IS NULL OR delivery_at >= deadline_at",
        schema="food",
    )
    op.create_check_constraint(
        op.f("ck_order_lines_unit_price"), "order_lines", "unit_price_minor > 0", schema="food"
    )
    op.create_check_constraint(
        op.f("ck_order_lines_status"),
        "order_lines",
        "status IN ('ACTIVE','DROPPED','SUBSTITUTED','REFUNDED','REMOVED')",
        schema="food",
    )
    op.create_check_constraint(
        op.f("ck_shared_items_unit_price"), "shared_items", "unit_price_minor > 0", schema="food"
    )
    op.create_check_constraint(
        op.f("ck_shared_items_status"),
        "shared_items",
        "status IN ('ACTIVE','DROPPED','SUBSTITUTED','REFUNDED','REMOVED')",
        schema="food",
    )
    op.drop_constraint(
        op.f("ck_fulfillment_groups_status"), "fulfillment_groups", schema="food", type_="check"
    )
    op.create_check_constraint(
        op.f("ck_fulfillment_groups_status"),
        "fulfillment_groups",
        "status IN ('PENDING','INELIGIBLE','DROPPED','SUBMITTED','CONFIRMED','DELIVERED','PARTIALLY_DELIVERED','FAILED','REFUNDED')",
        schema="food",
    )
    op.add_column(
        "fulfillment_groups",
        sa.Column("delivered_amount_minor", sa.BigInteger(), nullable=True),
        schema="food",
    )
    op.add_column(
        "fulfillment_groups",
        sa.Column("refund_minor", sa.BigInteger(), server_default="0", nullable=False),
        schema="food",
    )
    op.add_column(
        "fulfillment_groups",
        sa.Column(
            "adjustments",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="[]",
            nullable=False,
        ),
        schema="food",
    )
    op.create_check_constraint(
        op.f("ck_fulfillment_groups_amounts"),
        "fulfillment_groups",
        "subtotal_minor >= 0 AND delivery_fee_minor >= 0",
        schema="food",
    )
    op.create_check_constraint(
        op.f("ck_fulfillment_groups_refund"),
        "fulfillment_groups",
        "refund_minor >= 0",
        schema="food",
    )
    op.create_check_constraint(
        op.f("ck_fulfillment_groups_delivered_amount"),
        "fulfillment_groups",
        "delivered_amount_minor IS NULL OR delivered_amount_minor >= 0",
        schema="food",
    )

    # ------------------------------------------------------------------ finance
    op.add_column(
        "expense_records",
        sa.Column("receipt_ref", sa.String(length=300), nullable=True),
        schema="finance",
    )
    op.add_column(
        "expense_records",
        sa.Column("receipt_hash", sa.String(length=128), nullable=True),
        schema="finance",
    )
    op.create_table(
        "expense_adjustments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("expense_record_id", sa.Uuid(), nullable=True),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("external_ref", sa.String(length=120), nullable=True),
        sa.Column("recorded_by_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "kind IN ('ADJUSTMENT','REFUND')", name=op.f("ck_expense_adjustments_kind")
        ),
        sa.CheckConstraint("amount_minor <> 0", name=op.f("ck_expense_adjustments_nonzero_amount")),
        sa.CheckConstraint(
            "kind <> 'REFUND' OR amount_minor < 0",
            name=op.f("ck_expense_adjustments_refund_negative"),
        ),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name=op.f("ck_expense_adjustments_currency")),
        sa.ForeignKeyConstraint(
            ["organization_id", "request_id"],
            ["finance.expense_requests.organization_id", "finance.expense_requests.id"],
            name="fk_expense_adjustments_request",
        ),
        sa.ForeignKeyConstraint(
            ["expense_record_id"],
            ["finance.expense_records.id"],
            name=op.f("fk_expense_adjustments_expense_record_id_expense_records"),
        ),
        sa.ForeignKeyConstraint(
            ["recorded_by_user_id"],
            ["identity.users.id"],
            name=op.f("fk_expense_adjustments_recorded_by_user_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_expense_adjustments")),
        schema="finance",
    )
    op.create_index(
        "ix_expense_adjustments_request",
        "expense_adjustments",
        ["organization_id", "request_id"],
        unique=False,
        schema="finance",
    )

    op.create_table(
        "tax_rules",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("country_code", sa.String(length=2), nullable=False),
        sa.Column("regime", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("effective_to", sa.Date(), nullable=True),
        sa.Column("rate_percent", sa.Numeric(precision=8, scale=4), nullable=False),
        sa.Column("fixed_fee_minor", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("is_verified_legal", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("legal_source", sa.String(length=500), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("country_code ~ '^[A-Z]{2}$'", name=op.f("ck_tax_rules_country_code")),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name=op.f("ck_tax_rules_currency")),
        sa.CheckConstraint(
            "rate_percent >= 0 AND rate_percent <= 100", name=op.f("ck_tax_rules_rate_percent")
        ),
        sa.CheckConstraint("fixed_fee_minor >= 0", name=op.f("ck_tax_rules_fixed_fee")),
        sa.CheckConstraint(
            "effective_to IS NULL OR effective_to > effective_from",
            name=op.f("ck_tax_rules_period"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["core.organizations.id"],
            name=op.f("fk_tax_rules_organization_id_organizations"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["identity.users.id"],
            name=op.f("fk_tax_rules_created_by_user_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tax_rules")),
        sa.UniqueConstraint(
            "organization_id", "country_code", "regime", "version", name="uq_tax_rules_version"
        ),
        schema="finance",
    )
    op.create_index(
        "ix_tax_rules_lookup",
        "tax_rules",
        ["organization_id", "country_code", "regime", "effective_from"],
        unique=False,
        schema="finance",
    )


def downgrade() -> None:
    # ------------------------------------------------------------------ finance
    op.drop_index("ix_tax_rules_lookup", table_name="tax_rules", schema="finance")
    op.drop_table("tax_rules", schema="finance")
    op.drop_index(
        "ix_expense_adjustments_request", table_name="expense_adjustments", schema="finance"
    )
    op.drop_table("expense_adjustments", schema="finance")
    op.drop_column("expense_records", "receipt_hash", schema="finance")
    op.drop_column("expense_records", "receipt_ref", schema="finance")

    # ------------------------------------------------------------------ food
    op.drop_constraint(
        op.f("ck_fulfillment_groups_delivered_amount"),
        "fulfillment_groups",
        schema="food",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_fulfillment_groups_refund"), "fulfillment_groups", schema="food", type_="check"
    )
    op.drop_constraint(
        op.f("ck_fulfillment_groups_amounts"), "fulfillment_groups", schema="food", type_="check"
    )
    op.drop_column("fulfillment_groups", "adjustments", schema="food")
    op.drop_column("fulfillment_groups", "refund_minor", schema="food")
    op.drop_column("fulfillment_groups", "delivered_amount_minor", schema="food")
    op.drop_constraint(
        op.f("ck_fulfillment_groups_status"), "fulfillment_groups", schema="food", type_="check"
    )
    op.create_check_constraint(
        op.f("ck_fulfillment_groups_status"),
        "fulfillment_groups",
        "status IN ('PENDING','INELIGIBLE','DROPPED','SUBMITTED','CONFIRMED','DELIVERED','FAILED')",
        schema="food",
    )
    op.drop_constraint(op.f("ck_shared_items_status"), "shared_items", schema="food", type_="check")
    op.drop_constraint(
        op.f("ck_shared_items_unit_price"), "shared_items", schema="food", type_="check"
    )
    op.drop_constraint(op.f("ck_order_lines_status"), "order_lines", schema="food", type_="check")
    op.drop_constraint(
        op.f("ck_order_lines_unit_price"), "order_lines", schema="food", type_="check"
    )
    op.drop_constraint(
        op.f("ck_sessions_delivery_after_deadline"), "sessions", schema="food", type_="check"
    )
    op.drop_column("menu_items", "allergens", schema="food")

    # ------------------------------------------------------------------ booking
    op.drop_index("ix_booking_waitlist_resource_status", table_name="waitlist", schema="booking")
    op.drop_table("waitlist", schema="booking")
    op.execute("ALTER TABLE booking.bookings DROP CONSTRAINT ex_bookings_no_overlap")
    op.execute(
        "ALTER TABLE booking.bookings ADD CONSTRAINT ex_bookings_no_overlap "
        "EXCLUDE USING gist (resource_id WITH =, period WITH &&) "
        "WHERE (status IN ('CONFIRMED','PENDING_EXTERNAL','SYNC_ERROR'))"
    )
    op.drop_constraint(op.f("ck_bookings_status"), "bookings", schema="booking", type_="check")
    op.create_check_constraint(
        op.f("ck_bookings_status"),
        "bookings",
        "status IN ('PENDING_EXTERNAL','CONFIRMED','REJECTED','SYNC_ERROR','CANCELLED')",
        schema="booking",
    )
    op.drop_constraint(
        op.f("fk_bookings_booked_for_user_id_users"),
        "bookings",
        schema="booking",
        type_="foreignkey",
    )
    op.drop_column("bookings", "checked_in_at", schema="booking")
    op.drop_column("bookings", "is_shared_capacity", schema="booking")
    op.drop_column("bookings", "recurrence_group_id", schema="booking")
    op.drop_column("bookings", "booked_for_user_id", schema="booking")

    op.drop_constraint("fk_resources_floor_plan", "resources", schema="booking", type_="foreignkey")
    op.drop_constraint(
        op.f("ck_resources_shared_capacity"), "resources", schema="booking", type_="check"
    )
    op.drop_column("resources", "is_shared_capacity", schema="booking")
    op.drop_column("resources", "map_y", schema="booking")
    op.drop_column("resources", "map_x", schema="booking")
    op.drop_column("resources", "floor_plan_id", schema="booking")
    op.drop_column("resources", "zone", schema="booking")
    op.drop_column("resources", "floor", schema="booking")
    op.drop_column("resources", "custom_type", schema="booking")
    op.drop_constraint(op.f("ck_resources_type"), "resources", schema="booking", type_="check")
    op.create_check_constraint(
        op.f("ck_resources_type"),
        "resources",
        "resource_type IN ('ROOM','EQUIPMENT','OTHER')",
        schema="booking",
    )
    op.drop_table("floor_plans", schema="booking")

    # ------------------------------------------------------------------ events
    op.drop_index("ix_event_guests_event", table_name="event_guests", schema="events")
    op.drop_table("event_guests", schema="events")
    op.drop_constraint(
        op.f("ck_event_participants_rsvp_status"),
        "event_participants",
        schema="events",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_event_participants_rsvp_status"),
        "event_participants",
        "rsvp_status IN ('INVITED','ACCEPTED','DECLINED','TENTATIVE','CANCELLED')",
        schema="events",
    )

    # ------------------------------------------------------------------ integration
    op.drop_constraint(
        op.f("ck_telegram_messages_status"),
        "telegram_messages",
        schema="integration",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_telegram_messages_status"),
        "telegram_messages",
        "status IN ('PENDING','SENT','DEAD')",
        schema="integration",
    )
    op.drop_constraint(
        op.f("ck_email_messages_status"),
        "email_messages",
        schema="integration",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_email_messages_status"),
        "email_messages",
        "status IN ('PENDING','SENT','DEAD')",
        schema="integration",
    )
    op.drop_constraint(
        op.f("ck_outbox_deliveries_status"),
        "outbox_deliveries",
        schema="integration",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_outbox_deliveries_status"),
        "outbox_deliveries",
        "status IN ('PENDING','DELIVERED','DEAD')",
        schema="integration",
    )

    # ------------------------------------------------------------------ core
    op.drop_constraint(op.f("ck_invitations_status"), "invitations", schema="core", type_="check")
    op.create_check_constraint(
        op.f("ck_invitations_status"),
        "invitations",
        "status IN ('PENDING','ACCEPTED','REVOKED')",
        schema="core",
    )
    op.drop_constraint(
        op.f("ck_role_assignments_role_scope"), "role_assignments", schema="core", type_="check"
    )
    op.drop_constraint(
        op.f("ck_module_configurations_enabled_sync"),
        "module_configurations",
        schema="core",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_module_configurations_lifecycle_state"),
        "module_configurations",
        schema="core",
        type_="check",
    )
    op.drop_column("module_configurations", "lifecycle_state", schema="core")
