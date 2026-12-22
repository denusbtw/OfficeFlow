"""Find bookings by period and by person without reading the organization's whole past.

Revision ID: 0020
Revises: 0019
"""

import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_bookings_org_period",
        "bookings",
        ["organization_id", "period"],
        schema="booking",
        postgresql_using="gist",
    )
    op.create_index("ix_bookings_user", "bookings", ["user_id", "starts_at"], schema="booking")
    op.create_index(
        "ix_bookings_booked_for",
        "bookings",
        ["booked_for_user_id"],
        schema="booking",
        postgresql_where=sa.text("booked_for_user_id IS NOT NULL"),
    )


def downgrade() -> None:
    for name in ("ix_bookings_booked_for", "ix_bookings_user", "ix_bookings_org_period"):
        op.drop_index(name, table_name="bookings", schema="booking")
