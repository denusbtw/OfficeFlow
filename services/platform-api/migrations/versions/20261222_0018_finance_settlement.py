"""Remember how much a payout covered; let a voided invoice be entered again.

Revision ID: 0018
Revises: 0017
"""

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

COLUMNS = ["organization_id", "vendor_name", "invoice_number"]


def upgrade() -> None:
    op.add_column(
        "expense_requests", sa.Column("paid_out_minor", sa.BigInteger()), schema="finance"
    )
    # Payouts recorded so far carried no amount: they covered what was spent.
    op.execute(
        """
        UPDATE finance.expense_requests r SET paid_out_minor =
            coalesce((SELECT sum(amount_minor) FROM finance.expense_records
                      WHERE request_id = r.id), 0)
          + coalesce((SELECT sum(amount_minor) FROM finance.expense_adjustments
                      WHERE request_id = r.id), 0)
        WHERE payout_status <> 'UNPAID'
        """
    )
    op.drop_constraint("uq_invoices_vendor_number", "invoices", schema="finance", type_="unique")
    op.create_index(
        "uq_invoices_vendor_number",
        "invoices",
        COLUMNS,
        schema="finance",
        unique=True,
        postgresql_where=sa.text("status <> 'VOID'"),
    )
    op.create_index("ix_invoices_request", "invoices", ["request_id"], schema="finance")


def downgrade() -> None:
    """Fails if a voided invoice was entered again: the old rule cannot hold both rows, and
    which one to drop is not for a migration to decide."""
    op.drop_index("ix_invoices_request", "invoices", schema="finance")
    op.drop_index("uq_invoices_vendor_number", "invoices", schema="finance")
    op.create_unique_constraint("uq_invoices_vendor_number", "invoices", COLUMNS, schema="finance")
    op.drop_column("expense_requests", "paid_out_minor", schema="finance")
