"""Row-level security: the database enforces the tenant boundary for API requests.

Migrations and background workers use the login role, which owns the tables and may see
every organization. A request that has resolved its organization drops to TENANT_ROLE for
every transaction it opens. That role owns nothing, so PostgreSQL applies the
`tenant_isolation` policies to it: without `app.current_org_id` it sees no tenant rows.
"""

import uuid

from sqlalchemy import Connection, event, text
from sqlalchemy.orm import Session

TENANT_ROLE = "officeflow_tenant"
_KEY = "tenant_organization_id"

_ENTER = text(
    "SELECT set_config('app.current_org_id', :org, true), set_config('role', :role, true)"
)
# A sub-select makes the planner read the setting once per query, not once per row.
_CURRENT_ORG = "(SELECT NULLIF(current_setting('app.current_org_id', true), '')::uuid)"


def current_tenant(db: Session) -> uuid.UUID | None:
    """Return the current enforced session tenant without changing privileges."""
    value = db.info.get(_KEY)
    return value if isinstance(value, uuid.UUID) else None


def enter_tenant(db: Session, organization_id: uuid.UUID) -> None:
    """Confine this session to one organization, now and after every commit or rollback."""
    known = db.info.get(_KEY)
    if known is not None and known != organization_id:
        raise RuntimeError("A session cannot move from one organization to another")
    db.info[_KEY] = organization_id
    if db.in_transaction():
        _confine(db.connection(), organization_id)


@event.listens_for(Session, "after_begin")
def _confine_new_transaction(db: Session, transaction, connection: Connection) -> None:
    organization_id = db.info.get(_KEY)
    if organization_id is not None and not transaction.nested:
        _confine(connection, organization_id)


def _confine(connection: Connection, organization_id: uuid.UUID) -> None:
    connection.execute(_ENTER, {"org": str(organization_id), "role": TENANT_ROLE})


def protect_table(connection: Connection, table: str) -> None:
    """Give a table with `organization_id` the tenant policy and the tenant role's rights.

    Idempotent.
    """
    quote = connection.dialect.identifier_preparer.quote
    schema, _, name = table.rpartition(".")
    target = f"{quote(schema or 'public')}.{quote(name)}"
    row = f"organization_id = {_CURRENT_ORG}"
    connection.exec_driver_sql(f"ALTER TABLE {target} ENABLE ROW LEVEL SECURITY")
    connection.exec_driver_sql(f"DROP POLICY IF EXISTS tenant_isolation ON {target}")
    connection.exec_driver_sql(
        f"CREATE POLICY tenant_isolation ON {target} TO {TENANT_ROLE} "
        f"USING ({row}) WITH CHECK ({row})"
    )
    connection.exec_driver_sql(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {target} TO {TENANT_ROLE}")


def protect_module_tables(connection: Connection) -> list[str]:
    """Bring tables that modules created themselves under the same rules as Core's.

    Runs after the modules' `migrate` hooks, so a plugin author cannot forget it. Returns
    the tables that received the policy.
    """
    unprotected = connection.execute(
        text(
            """
            SELECT n.nspname || '.' || c.relname AS name, a.attname IS NOT NULL AS tenant_owned
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            LEFT JOIN pg_attribute a
                ON a.attrelid = c.oid AND a.attname = 'organization_id' AND NOT a.attisdropped
            WHERE c.relkind = 'r' AND c.relowner = current_user::regrole
              AND n.nspname NOT LIKE 'pg\\_%' AND n.nspname <> 'information_schema'
              AND c.relname <> 'alembic_version'
              AND NOT has_table_privilege(:role, c.oid, 'SELECT')
            """
        ),
        {"role": TENANT_ROLE},
    ).all()
    quote = connection.dialect.identifier_preparer.quote
    protected: list[str] = []
    for name, tenant_owned in unprotected:
        schema, _, table = name.partition(".")
        connection.exec_driver_sql(f"GRANT USAGE ON SCHEMA {quote(schema)} TO {TENANT_ROLE}")
        if tenant_owned:
            protect_table(connection, name)
            protected.append(name)
        else:
            connection.exec_driver_sql(
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON {quote(schema)}.{quote(table)} "
                f"TO {TENANT_ROLE}"
            )
    if unprotected:
        for schema in {name.partition(".")[0] for name, _ in unprotected}:
            connection.exec_driver_sql(
                f"GRANT USAGE ON ALL SEQUENCES IN SCHEMA {quote(schema)} TO {TENANT_ROLE}"
            )
    return protected
