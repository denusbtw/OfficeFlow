"""Budget identity covers cost center and project; indexes for the per-request
expense and per-session order lookups.

Downgrading needs the budgets to be unique without those two columns. When two
budgets differ only there, the old index cannot be built and the downgrade fails
instead of dropping one of them.
"""

from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None

OLD_SCOPE = ["organization_id", "department_id", "category_id", "currency", "period_start"]
SCOPE = [
    "organization_id",
    "department_id",
    "category_id",
    "cost_center_id",
    "project_id",
    "currency",
    "period_start",
]


def _budget_scope(columns):
    op.drop_index("uq_budgets_scope", table_name="budgets", schema="finance")
    op.create_index(
        "uq_budgets_scope",
        "budgets",
        columns,
        unique=True,
        schema="finance",
        postgresql_nulls_not_distinct=True,
    )


def upgrade():
    _budget_scope(SCOPE)
    op.create_index(
        "ix_expense_records_request",
        "expense_records",
        ["organization_id", "request_id"],
        schema="finance",
    )
    op.create_index(
        "ix_order_lines_session", "order_lines", ["session_id", "user_id"], schema="food"
    )
    op.create_index("ix_shared_items_session", "shared_items", ["session_id"], schema="food")


def downgrade():
    op.drop_index("ix_shared_items_session", table_name="shared_items", schema="food")
    op.drop_index("ix_order_lines_session", table_name="order_lines", schema="food")
    op.drop_index("ix_expense_records_request", table_name="expense_records", schema="finance")
    _budget_scope(OLD_SCOPE)
