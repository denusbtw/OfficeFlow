"""Owner-bound native AI own booking cancellation grants; no general write authority."""

import sqlalchemy as sa
from alembic import op

from app.core.tenancy import protect_table

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "telegram_ai_booking_cancel_grants",
        sa.Column("action_id", sa.Uuid(), primary_key=True),
        sa.Column(
            "organization_id",
            sa.Uuid(),
            sa.ForeignKey("core.organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "account_id",
            sa.Uuid(),
            sa.ForeignKey("identity.telegram_accounts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("identity.users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("booking_id", sa.Uuid(), nullable=False),
        sa.Column("booking_version", sa.Integer(), nullable=False),
        sa.Column("profile_epoch", sa.BigInteger(), nullable=False),
        sa.Column("resource_id", sa.Uuid(), nullable=False),
        sa.Column("display_hash", sa.String(64), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("yes", sa.String(64), unique=True, nullable=False),
        sa.Column("no", sa.String(64), unique=True, nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reported_at", sa.DateTime(timezone=True)),
        sa.Column("next_report_at", sa.DateTime(timezone=True)),
        sa.Column("message_id", sa.BigInteger()),
        sa.Column("status", sa.String(10), nullable=False),
        sa.CheckConstraint(
            "status IN ('CREATED','PRESENTED','EXECUTED','CANCELLED','STALE')", name="state"
        ),
        schema="integration",
    )
    op.create_index(
        "ix_integration_telegram_ai_booking_cancel_grants_expires_at",
        "telegram_ai_booking_cancel_grants",
        ["expires_at"],
        schema="integration",
    )
    protect_table(op.get_bind(), "integration.telegram_ai_booking_cancel_grants")


def downgrade():
    op.drop_table("telegram_ai_booking_cancel_grants", schema="integration")
