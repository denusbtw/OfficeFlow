"""Enforce row-level security for API requests.

Migration 0016 enabled the policies, but the application logs in as the table owner, whom
PostgreSQL exempts, and the policies let everything through when no organization was set.
This revision adds the role that API requests switch to, rewrites the policies to fail
closed and covers every table that carries an organization.

The login role needs CREATEROLE, or an administrator creates the role beforehand:
    CREATE ROLE officeflow_tenant NOLOGIN; GRANT officeflow_tenant TO <login role>;

Revision ID: 0017
Revises: 0016
"""

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

ROLE = "officeflow_tenant"
SCHEMAS = "identity core events booking audit finance integration food".split()

# Every table with an organization_id column at this revision.
TABLES = """
audit.audit_events
booking.bookings booking.calendar_connections booking.calendar_sync_issues
booking.department_quotas booking.floor_plans booking.resources booking.waitlist
core.departments core.idempotency_keys core.invitations core.memberships
core.module_configurations core.notifications core.org_unit_members core.org_units
core.role_assignments
events.event_attendance events.event_check_in_tokens events.event_guests
events.event_participants events.event_reminders events.event_series events.event_sessions
events.event_templates events.events
finance.approval_policies finance.approval_steps finance.budgets finance.categories
finance.cost_centers finance.delegations finance.exchange_rates finance.expense_adjustments
finance.expense_records finance.expense_requests finance.invoices finance.projects
finance.tax_rules
food.fulfillment_groups food.menu_items food.order_lines food.session_vendors food.sessions
food.shared_item_shares food.shared_items food.vendors
identity.api_tokens identity.telegram_link_codes
integration.email_messages integration.outbox_deliveries integration.outbox_events
integration.telegram_destinations integration.telegram_messages
integration.webhook_deliveries integration.webhook_subscriptions
""".split()

# The tables that 0016 already covered, with its fail-open policy.
OLD_TABLES = """
core.departments core.org_units core.org_unit_members core.memberships core.role_assignments
core.invitations core.module_configurations core.notifications
events.events events.event_participants events.event_attendance events.event_check_in_tokens
events.event_sessions events.event_guests events.event_series
booking.floor_plans booking.resources booking.bookings booking.waitlist
booking.department_quotas
food.vendors food.menu_items food.sessions food.order_lines food.fulfillment_groups
finance.categories finance.cost_centers finance.projects finance.approval_policies
finance.budgets finance.expense_requests finance.expense_records finance.expense_adjustments
finance.invoices finance.exchange_rates finance.tax_rules
""".split()

SETTING = "NULLIF(current_setting('app.current_org_id', true), '')::uuid"


def upgrade() -> None:
    op.execute(
        f"""
        DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLE}') THEN
                CREATE ROLE {ROLE} NOLOGIN NOSUPERUSER NOBYPASSRLS;
            END IF;
            IF NOT pg_has_role(current_user, '{ROLE}', 'SET') THEN
                EXECUTE format('GRANT {ROLE} TO %I', current_user);
            END IF;
        EXCEPTION WHEN insufficient_privilege THEN
            RAISE EXCEPTION 'The database login may not set up the role {ROLE}'
                USING HINT = 'As an administrator run: CREATE ROLE {ROLE} NOLOGIN; '
                    || format('GRANT {ROLE} TO %I;', current_user);
        END $$
        """
    )
    for schema in SCHEMAS:
        op.execute(f"GRANT USAGE ON SCHEMA {schema} TO {ROLE}")
        op.execute(
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {schema} TO {ROLE}"
        )
        op.execute(f"GRANT USAGE ON ALL SEQUENCES IN SCHEMA {schema} TO {ROLE}")
        op.execute(
            f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} "
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {ROLE}"
        )
        op.execute(
            f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} GRANT USAGE ON SEQUENCES TO {ROLE}"
        )
    # The audit trail is append-only by trigger; a tenant request does not even get the right.
    op.execute(f"REVOKE UPDATE, DELETE ON audit.audit_events FROM {ROLE}")
    for table in TABLES:
        # The built-in event templates belong to no organization and everyone may read them.
        # Other rows without one (account mail, sign-in audit) stay out of reach.
        shared = " OR organization_id IS NULL" if table == "events.event_templates" else ""
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} TO {ROLE} "
            f"USING (organization_id = (SELECT {SETTING}){shared}) "
            f"WITH CHECK (organization_id = (SELECT {SETTING}))"
        )


def downgrade() -> None:
    for table in TABLES:
        op.execute(f"DROP POLICY tenant_isolation ON {table}")
        if table not in OLD_TABLES:
            op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
            continue
        condition = f"({SETTING} IS NULL OR organization_id = {SETTING})"
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} USING {condition} WITH CHECK {condition}"
        )
    for schema in reversed(SCHEMAS):
        op.execute(
            f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} REVOKE USAGE ON SEQUENCES FROM {ROLE}"
        )
        op.execute(
            f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} "
            f"REVOKE SELECT, INSERT, UPDATE, DELETE ON TABLES FROM {ROLE}"
        )
        op.execute(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA {schema} FROM {ROLE}")
        op.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA {schema} FROM {ROLE}")
        op.execute(f"REVOKE USAGE ON SCHEMA {schema} FROM {ROLE}")
    # The role stays: it belongs to the whole cluster and another database may use it.
