"""Unique external reference for expense adjustments (double-submitted refunds).

Revision ID: 0014
Revises: 0013
"""

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Money rows are never deleted: later duplicates keep their amounts and get
    # a suffixed reference so an operator can find and review them.
    op.execute(
        """
        UPDATE finance.expense_adjustments a
        SET external_ref = left(a.external_ref, 80) || ' [dup ' || a.id::text || ']'
        WHERE external_ref IS NOT NULL AND EXISTS (
            SELECT 1 FROM finance.expense_adjustments b
            WHERE b.organization_id = a.organization_id
              AND b.external_ref = a.external_ref
              AND (b.created_at, b.id) < (a.created_at, a.id)
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_expense_adjustments_external_ref "
        "ON finance.expense_adjustments (organization_id, external_ref) "
        "WHERE external_ref IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX finance.uq_expense_adjustments_external_ref")
