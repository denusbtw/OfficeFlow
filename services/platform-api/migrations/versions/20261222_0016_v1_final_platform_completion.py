"""OfficeFlow 1.0 final platform completion:
- Core: module schema_version, org_units & org_unit_members, append-only audit trigger,
  PostgreSQL Row-Level Security (RLS) tenant policies.
- Events: QR check-in method & event_check_in_tokens table.
- Booking: resource requires_approval & min_priority, booking PENDING_APPROVAL + approval
  fields & priority, department_quotas table.
- Food: vendor CORPORATE_CANTEEN kind, session timezone, order_line dietary_note.
- Finance: cost_centers, projects, invoices, exchange_rates, budget/request tagging,
  expense & request reconciliation/payout statuses, persisted tax calculation snapshots.

Revision ID: 0016
Revises: 0015
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

RLS_TABLES = [
    ("core", "departments"),
    ("core", "org_units"),
    ("core", "org_unit_members"),
    ("core", "memberships"),
    ("core", "role_assignments"),
    ("core", "invitations"),
    ("core", "module_configurations"),
    ("core", "notifications"),
    ("events", "events"),
    ("events", "event_participants"),
    ("events", "event_attendance"),
    ("events", "event_check_in_tokens"),
    ("events", "event_sessions"),
    ("events", "event_guests"),
    ("events", "event_series"),
    ("booking", "floor_plans"),
    ("booking", "resources"),
    ("booking", "bookings"),
    ("booking", "waitlist"),
    ("booking", "department_quotas"),
    ("food", "vendors"),
    ("food", "menu_items"),
    ("food", "sessions"),
    ("food", "order_lines"),
    ("food", "fulfillment_groups"),
    ("finance", "categories"),
    ("finance", "cost_centers"),
    ("finance", "projects"),
    ("finance", "approval_policies"),
    ("finance", "budgets"),
    ("finance", "expense_requests"),
    ("finance", "expense_records"),
    ("finance", "expense_adjustments"),
    ("finance", "invoices"),
    ("finance", "exchange_rates"),
    ("finance", "tax_rules"),
]


def upgrade() -> None:
    # ---------------------------------------------------------------- core
    op.add_column(
        "module_configurations",
        sa.Column("schema_version", sa.String(32), nullable=False, server_default="1.0.0"),
        schema="core",
    )
    op.create_table(
        "org_units",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("unit_type", sa.String(20), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("code", sa.String(64), nullable=True),
        sa.Column("parent_id", sa.Uuid(), nullable=True),
        sa.Column("location", sa.String(300), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "unit_type IN ('BRANCH','OFFICE','FLOOR','TEAM')",
            name=op.f("ck_org_units_unit_type"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["core.organizations.id"],
            name=op.f("fk_org_units_organization_id_organizations"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "parent_id"],
            ["core.org_units.organization_id", "core.org_units.id"],
            name="fk_org_units_parent",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_org_units")),
        sa.UniqueConstraint("organization_id", "id", name="uq_org_units_org_id"),
        sa.UniqueConstraint("organization_id", "unit_type", "name", name="uq_org_units_type_name"),
        schema="core",
    )
    op.create_table(
        "org_unit_members",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("org_unit_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("role_in_unit", sa.String(40), nullable=False, server_default="MEMBER"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "org_unit_id"],
            ["core.org_units.organization_id", "core.org_units.id"],
            name="fk_org_unit_members_unit",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["identity.users.id"],
            name=op.f("fk_org_unit_members_user_id_users"),
        ),
        sa.PrimaryKeyConstraint("org_unit_id", "user_id", name=op.f("pk_org_unit_members")),
        schema="core",
    )

    # Append-only immutability trigger on audit.audit_events (CO-13).
    op.execute(
        """
        CREATE OR REPLACE FUNCTION audit.prevent_audit_mutation()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'audit.audit_events is append-only; % is not permitted', TG_OP;
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_audit_events_append_only
        BEFORE UPDATE OR DELETE ON audit.audit_events
        FOR EACH ROW EXECUTE FUNCTION audit.prevent_audit_mutation();
        """
    )

    # ---------------------------------------------------------------- events
    op.drop_constraint(
        op.f("ck_event_attendance_method"), "event_attendance", schema="events", type_="check"
    )
    op.create_check_constraint(
        op.f("ck_event_attendance_method"),
        "event_attendance",
        "method IN ('SELF_CHECK_IN','ORGANIZER','QR_CODE')",
        schema="events",
    )
    op.create_table(
        "event_check_in_tokens",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "event_id"],
            ["events.events.organization_id", "events.events.id"],
            name="fk_event_check_in_tokens_event",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["identity.users.id"],
            name=op.f("fk_event_check_in_tokens_created_by_user_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_event_check_in_tokens")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_event_check_in_tokens_token_hash")),
        schema="events",
    )
    op.create_index(
        "ix_event_check_in_tokens_event",
        "event_check_in_tokens",
        ["organization_id", "event_id"],
        schema="events",
    )

    # ---------------------------------------------------------------- booking
    op.add_column(
        "resources",
        sa.Column("requires_approval", sa.Boolean(), nullable=False, server_default="false"),
        schema="booking",
    )
    op.add_column(
        "resources",
        sa.Column("min_priority", sa.Integer(), nullable=False, server_default="0"),
        schema="booking",
    )
    op.drop_constraint(op.f("ck_bookings_status"), "bookings", schema="booking", type_="check")
    op.create_check_constraint(
        op.f("ck_bookings_status"),
        "bookings",
        "status IN ('PENDING_APPROVAL','PENDING_EXTERNAL','CONFIRMED','REJECTED',"
        "'SYNC_ERROR','CANCELLED','NO_SHOW')",
        schema="booking",
    )
    op.add_column(
        "bookings",
        sa.Column("priority", sa.Integer(), nullable=False, server_default="0"),
        schema="booking",
    )
    op.add_column(
        "bookings",
        sa.Column("approved_by_user_id", sa.Uuid(), nullable=True),
        schema="booking",
    )
    op.add_column(
        "bookings",
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        schema="booking",
    )
    op.add_column(
        "bookings",
        sa.Column("approval_comment", sa.String(500), nullable=True),
        schema="booking",
    )
    op.create_foreign_key(
        op.f("fk_bookings_approved_by_user_id_users"),
        "bookings",
        "users",
        ["approved_by_user_id"],
        ["id"],
        source_schema="booking",
        referent_schema="identity",
    )
    op.create_table(
        "department_quotas",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("department_id", sa.Uuid(), nullable=False),
        sa.Column("resource_type", sa.String(20), nullable=True),
        sa.Column("max_hours_per_week", sa.Integer(), nullable=True),
        sa.Column("max_active_bookings", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "resource_type IS NULL OR resource_type IN "
            "('ROOM','EQUIPMENT','WORKSTATION','PARKING','CUSTOM','OTHER')",
            name=op.f("ck_department_quotas_resource_type"),
        ),
        sa.CheckConstraint(
            "max_hours_per_week IS NULL OR max_hours_per_week > 0",
            name=op.f("ck_department_quotas_max_hours"),
        ),
        sa.CheckConstraint(
            "max_active_bookings IS NULL OR max_active_bookings > 0",
            name=op.f("ck_department_quotas_max_active"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["core.organizations.id"],
            name=op.f("fk_department_quotas_organization_id_organizations"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "department_id"],
            ["core.departments.organization_id", "core.departments.id"],
            name="fk_department_quotas_department",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_department_quotas")),
        schema="booking",
    )
    op.create_index(
        "uq_department_quotas_scope",
        "department_quotas",
        ["organization_id", "department_id", "resource_type"],
        unique=True,
        schema="booking",
        postgresql_nulls_not_distinct=True,
    )

    # ---------------------------------------------------------------- food
    op.drop_constraint(op.f("ck_vendors_kind"), "vendors", schema="food", type_="check")
    op.create_check_constraint(
        op.f("ck_vendors_kind"),
        "vendors",
        "kind IN ('RESTAURANT', 'CAFETERIA', 'INTERNAL_KITCHEN', 'CORPORATE_CANTEEN', 'CATERING', 'OTHER')",
        schema="food",
    )
    op.add_column("sessions", sa.Column("timezone", sa.String(64), nullable=True), schema="food")
    op.add_column(
        "order_lines",
        sa.Column("dietary_note", sa.String(300), nullable=False, server_default=""),
        schema="food",
    )

    # ---------------------------------------------------------------- finance
    op.create_table(
        "cost_centers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(32), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("department_id", sa.Uuid(), nullable=True),
        sa.Column("archived", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["core.organizations.id"],
            name=op.f("fk_cost_centers_organization_id_organizations"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "department_id"],
            ["core.departments.organization_id", "core.departments.id"],
            name="fk_cost_centers_department",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cost_centers")),
        sa.UniqueConstraint("organization_id", "id", name="uq_cost_centers_org_id"),
        sa.UniqueConstraint("organization_id", "code", name="uq_cost_centers_org_code"),
        schema="finance",
    )
    op.create_table(
        "projects",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(32), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("cost_center_id", sa.Uuid(), nullable=True),
        sa.Column("budget_minor", sa.BigInteger(), nullable=True),
        sa.Column("currency", sa.String(3), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="ACTIVE"),
        sa.Column("archived", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "currency IS NULL OR currency ~ '^[A-Z]{3}$'", name=op.f("ck_projects_currency")
        ),
        sa.CheckConstraint(
            "budget_minor IS NULL OR budget_minor > 0", name=op.f("ck_projects_budget")
        ),
        sa.CheckConstraint(
            "status IN ('ACTIVE','ON_HOLD','CLOSED')", name=op.f("ck_projects_status")
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["core.organizations.id"],
            name=op.f("fk_projects_organization_id_organizations"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "cost_center_id"],
            ["finance.cost_centers.organization_id", "finance.cost_centers.id"],
            name="fk_projects_cost_center",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_projects")),
        sa.UniqueConstraint("organization_id", "id", name="uq_projects_org_id"),
        sa.UniqueConstraint("organization_id", "code", name="uq_projects_org_code"),
        schema="finance",
    )

    op.add_column(
        "budgets", sa.Column("cost_center_id", sa.Uuid(), nullable=True), schema="finance"
    )
    op.add_column("budgets", sa.Column("project_id", sa.Uuid(), nullable=True), schema="finance")
    op.create_foreign_key(
        "fk_budgets_cost_center",
        "budgets",
        "cost_centers",
        ["organization_id", "cost_center_id"],
        ["organization_id", "id"],
        source_schema="finance",
        referent_schema="finance",
    )
    op.create_foreign_key(
        "fk_budgets_project",
        "budgets",
        "projects",
        ["organization_id", "project_id"],
        ["organization_id", "id"],
        source_schema="finance",
        referent_schema="finance",
    )

    op.add_column(
        "expense_requests", sa.Column("cost_center_id", sa.Uuid(), nullable=True), schema="finance"
    )
    op.add_column(
        "expense_requests", sa.Column("project_id", sa.Uuid(), nullable=True), schema="finance"
    )
    op.add_column(
        "expense_requests",
        sa.Column("payout_status", sa.String(20), nullable=False, server_default="UNPAID"),
        schema="finance",
    )
    op.add_column(
        "expense_requests",
        sa.Column("reconciled_at", sa.DateTime(timezone=True), nullable=True),
        schema="finance",
    )
    op.add_column(
        "expense_requests",
        sa.Column("reconciled_by_user_id", sa.Uuid(), nullable=True),
        schema="finance",
    )
    op.add_column(
        "expense_requests",
        sa.Column("reconciliation_ref", sa.String(120), nullable=True),
        schema="finance",
    )
    op.add_column(
        "expense_requests", sa.Column("tax_rule_id", sa.Uuid(), nullable=True), schema="finance"
    )
    op.add_column(
        "expense_requests",
        sa.Column("tax_rule_version", sa.Integer(), nullable=True),
        schema="finance",
    )
    op.add_column(
        "expense_requests",
        sa.Column("tax_rate_percent", sa.Numeric(8, 4), nullable=True),
        schema="finance",
    )
    op.add_column(
        "expense_requests",
        sa.Column("tax_amount_minor", sa.BigInteger(), nullable=True),
        schema="finance",
    )
    op.add_column(
        "expense_requests",
        sa.Column("tax_is_verified_legal", sa.Boolean(), nullable=True),
        schema="finance",
    )
    op.add_column(
        "expense_requests",
        sa.Column("tax_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        schema="finance",
    )
    op.create_check_constraint(
        op.f("ck_expense_requests_payout_status"),
        "expense_requests",
        "payout_status IN ('UNPAID','PAID','RECONCILED')",
        schema="finance",
    )
    op.create_foreign_key(
        "fk_expense_requests_cost_center",
        "expense_requests",
        "cost_centers",
        ["organization_id", "cost_center_id"],
        ["organization_id", "id"],
        source_schema="finance",
        referent_schema="finance",
    )
    op.create_foreign_key(
        "fk_expense_requests_project",
        "expense_requests",
        "projects",
        ["organization_id", "project_id"],
        ["organization_id", "id"],
        source_schema="finance",
        referent_schema="finance",
    )
    op.create_foreign_key(
        op.f("fk_expense_requests_reconciled_by_user_id_users"),
        "expense_requests",
        "users",
        ["reconciled_by_user_id"],
        ["id"],
        source_schema="finance",
        referent_schema="identity",
    )
    op.create_foreign_key(
        op.f("fk_expense_requests_tax_rule_id_tax_rules"),
        "expense_requests",
        "tax_rules",
        ["tax_rule_id"],
        ["id"],
        source_schema="finance",
        referent_schema="finance",
    )

    op.add_column(
        "expense_records",
        sa.Column(
            "reconciliation_status", sa.String(20), nullable=False, server_default="UNRECONCILED"
        ),
        schema="finance",
    )
    op.add_column(
        "expense_records",
        sa.Column("reconciled_at", sa.DateTime(timezone=True), nullable=True),
        schema="finance",
    )
    op.add_column(
        "expense_records",
        sa.Column("reconciled_by_user_id", sa.Uuid(), nullable=True),
        schema="finance",
    )
    op.add_column(
        "expense_records",
        sa.Column("reconciliation_ref", sa.String(120), nullable=True),
        schema="finance",
    )
    op.create_check_constraint(
        op.f("ck_expense_records_reconciliation_status"),
        "expense_records",
        "reconciliation_status IN ('UNRECONCILED','RECONCILED','DISCREPANCY')",
        schema="finance",
    )
    op.create_foreign_key(
        op.f("fk_expense_records_reconciled_by_user_id_users"),
        "expense_records",
        "users",
        ["reconciled_by_user_id"],
        ["id"],
        source_schema="finance",
        referent_schema="identity",
    )

    op.create_table(
        "invoices",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=True),
        sa.Column("cost_center_id", sa.Uuid(), nullable=True),
        sa.Column("project_id", sa.Uuid(), nullable=True),
        sa.Column("vendor_name", sa.String(200), nullable=False),
        sa.Column("invoice_number", sa.String(120), nullable=False),
        sa.Column("issue_date", sa.Date(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="RECEIVED"),
        sa.Column("document_ref", sa.String(500), nullable=True),
        sa.Column("reconciled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reconciled_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name=op.f("ck_invoices_currency")),
        sa.CheckConstraint("amount_minor > 0", name=op.f("ck_invoices_amount")),
        sa.CheckConstraint(
            "status IN ('DRAFT', 'RECEIVED', 'APPROVED', 'PAID', 'DISPUTED', 'VOID')",
            name=op.f("ck_invoices_status"),
        ),
        sa.CheckConstraint(
            "due_date IS NULL OR due_date >= issue_date", name=op.f("ck_invoices_due_date")
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["core.organizations.id"],
            name=op.f("fk_invoices_organization_id_organizations"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "request_id"],
            ["finance.expense_requests.organization_id", "finance.expense_requests.id"],
            name="fk_invoices_request",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "cost_center_id"],
            ["finance.cost_centers.organization_id", "finance.cost_centers.id"],
            name="fk_invoices_cost_center",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["finance.projects.organization_id", "finance.projects.id"],
            name="fk_invoices_project",
        ),
        sa.ForeignKeyConstraint(
            ["reconciled_by_user_id"],
            ["identity.users.id"],
            name=op.f("fk_invoices_reconciled_by_user_id_users"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["identity.users.id"],
            name=op.f("fk_invoices_created_by_user_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invoices")),
        sa.UniqueConstraint(
            "organization_id", "vendor_name", "invoice_number", name="uq_invoices_vendor_number"
        ),
        schema="finance",
    )
    op.create_index(
        "ix_invoices_org_status", "invoices", ["organization_id", "status"], schema="finance"
    )

    op.create_table(
        "exchange_rates",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("base_currency", sa.String(3), nullable=False),
        sa.Column("quote_currency", sa.String(3), nullable=False),
        sa.Column("rate", sa.Numeric(18, 8), nullable=False),
        sa.Column("effective_date", sa.Date(), nullable=False),
        sa.Column("source", sa.String(120), nullable=False, server_default="MANUAL"),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "base_currency ~ '^[A-Z]{3}$'", name=op.f("ck_exchange_rates_base_currency")
        ),
        sa.CheckConstraint(
            "quote_currency ~ '^[A-Z]{3}$'", name=op.f("ck_exchange_rates_quote_currency")
        ),
        sa.CheckConstraint(
            "base_currency <> quote_currency", name=op.f("ck_exchange_rates_distinct_currencies")
        ),
        sa.CheckConstraint("rate > 0", name=op.f("ck_exchange_rates_positive_rate")),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["core.organizations.id"],
            name=op.f("fk_exchange_rates_organization_id_organizations"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["identity.users.id"],
            name=op.f("fk_exchange_rates_created_by_user_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_exchange_rates")),
        sa.UniqueConstraint(
            "organization_id",
            "base_currency",
            "quote_currency",
            "effective_date",
            name="uq_exchange_rates_pair_date",
        ),
        schema="finance",
    )
    op.create_index(
        "ix_exchange_rates_lookup",
        "exchange_rates",
        ["organization_id", "base_currency", "quote_currency", "effective_date"],
        schema="finance",
    )

    # ---------------------------------------------------------------- PostgreSQL RLS (DB-06 / D-016)
    for schema, table in RLS_TABLES:
        op.execute(f"ALTER TABLE {schema}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY tenant_isolation ON {schema}.{table}
            USING (
                NULLIF(current_setting('app.current_org_id', true), '') IS NULL
                OR organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
            )
            WITH CHECK (
                NULLIF(current_setting('app.current_org_id', true), '') IS NULL
                OR organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
            )
            """
        )


def downgrade() -> None:
    for schema, table in reversed(RLS_TABLES):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {schema}.{table}")
        op.execute(f"ALTER TABLE {schema}.{table} DISABLE ROW LEVEL SECURITY")

    op.drop_index("ix_exchange_rates_lookup", table_name="exchange_rates", schema="finance")
    op.drop_table("exchange_rates", schema="finance")
    op.drop_index("ix_invoices_org_status", table_name="invoices", schema="finance")
    op.drop_table("invoices", schema="finance")

    op.drop_constraint(
        op.f("fk_expense_records_reconciled_by_user_id_users"),
        "expense_records",
        schema="finance",
        type_="foreignkey",
    )
    op.drop_constraint(
        op.f("ck_expense_records_reconciliation_status"),
        "expense_records",
        schema="finance",
        type_="check",
    )
    op.drop_column("expense_records", "reconciliation_ref", schema="finance")
    op.drop_column("expense_records", "reconciled_by_user_id", schema="finance")
    op.drop_column("expense_records", "reconciled_at", schema="finance")
    op.drop_column("expense_records", "reconciliation_status", schema="finance")

    op.drop_constraint(
        op.f("fk_expense_requests_tax_rule_id_tax_rules"),
        "expense_requests",
        schema="finance",
        type_="foreignkey",
    )
    op.drop_constraint(
        op.f("fk_expense_requests_reconciled_by_user_id_users"),
        "expense_requests",
        schema="finance",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_expense_requests_project", "expense_requests", schema="finance", type_="foreignkey"
    )
    op.drop_constraint(
        "fk_expense_requests_cost_center", "expense_requests", schema="finance", type_="foreignkey"
    )
    op.drop_constraint(
        op.f("ck_expense_requests_payout_status"),
        "expense_requests",
        schema="finance",
        type_="check",
    )
    for col in (
        "tax_snapshot",
        "tax_is_verified_legal",
        "tax_amount_minor",
        "tax_rate_percent",
        "tax_rule_version",
        "tax_rule_id",
        "reconciliation_ref",
        "reconciled_by_user_id",
        "reconciled_at",
        "payout_status",
        "project_id",
        "cost_center_id",
    ):
        op.drop_column("expense_requests", col, schema="finance")

    op.drop_constraint("fk_budgets_project", "budgets", schema="finance", type_="foreignkey")
    op.drop_constraint("fk_budgets_cost_center", "budgets", schema="finance", type_="foreignkey")
    op.drop_column("budgets", "project_id", schema="finance")
    op.drop_column("budgets", "cost_center_id", schema="finance")

    op.drop_table("projects", schema="finance")
    op.drop_table("cost_centers", schema="finance")

    op.drop_column("order_lines", "dietary_note", schema="food")
    op.drop_column("sessions", "timezone", schema="food")
    op.execute("UPDATE food.vendors SET kind = 'CAFETERIA' WHERE kind = 'CORPORATE_CANTEEN'")
    op.drop_constraint(op.f("ck_vendors_kind"), "vendors", schema="food", type_="check")
    op.create_check_constraint(
        op.f("ck_vendors_kind"),
        "vendors",
        "kind IN ('RESTAURANT', 'CAFETERIA', 'INTERNAL_KITCHEN', 'CATERING', 'OTHER')",
        schema="food",
    )

    op.drop_index("uq_department_quotas_scope", table_name="department_quotas", schema="booking")
    op.drop_table("department_quotas", schema="booking")
    op.drop_constraint(
        op.f("fk_bookings_approved_by_user_id_users"),
        "bookings",
        schema="booking",
        type_="foreignkey",
    )
    op.drop_column("bookings", "approval_comment", schema="booking")
    op.drop_column("bookings", "approved_at", schema="booking")
    op.drop_column("bookings", "approved_by_user_id", schema="booking")
    op.drop_column("bookings", "priority", schema="booking")
    op.execute("UPDATE booking.bookings SET status = 'CANCELLED' WHERE status = 'PENDING_APPROVAL'")
    op.drop_constraint(op.f("ck_bookings_status"), "bookings", schema="booking", type_="check")
    op.create_check_constraint(
        op.f("ck_bookings_status"),
        "bookings",
        "status IN ('PENDING_EXTERNAL','CONFIRMED','REJECTED','SYNC_ERROR','CANCELLED','NO_SHOW')",
        schema="booking",
    )
    op.drop_column("resources", "min_priority", schema="booking")
    op.drop_column("resources", "requires_approval", schema="booking")

    op.drop_index(
        "ix_event_check_in_tokens_event", table_name="event_check_in_tokens", schema="events"
    )
    op.drop_table("event_check_in_tokens", schema="events")
    op.execute(
        "UPDATE events.event_attendance SET method = 'SELF_CHECK_IN' WHERE method = 'QR_CODE'"
    )
    op.drop_constraint(
        op.f("ck_event_attendance_method"), "event_attendance", schema="events", type_="check"
    )
    op.create_check_constraint(
        op.f("ck_event_attendance_method"),
        "event_attendance",
        "method IN ('SELF_CHECK_IN','ORGANIZER')",
        schema="events",
    )

    op.execute("DROP TRIGGER IF EXISTS trg_audit_events_append_only ON audit.audit_events")
    op.execute("DROP FUNCTION IF EXISTS audit.prevent_audit_mutation()")
    op.drop_table("org_unit_members", schema="core")
    op.drop_table("org_units", schema="core")
    op.drop_column("module_configurations", "schema_version", schema="core")
