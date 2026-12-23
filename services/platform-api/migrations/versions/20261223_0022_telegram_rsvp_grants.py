"""Owner-bound native AI RSVP grants; no general write authority."""

import sqlalchemy as sa
from alembic import op

from app.core.tenancy import protect_table

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "telegram_ai_rsvp_grants",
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
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("event_version", sa.Integer(), nullable=False),
        sa.Column("participant_revision", sa.String(64), nullable=False),
        sa.Column("choice", sa.String(12), nullable=False),
        sa.Column("proposal_hash", sa.String(64), nullable=False),
        sa.Column("confirm_hash", sa.String(64), unique=True, nullable=False),
        sa.Column("cancel_hash", sa.String(64), unique=True, nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reported_at", sa.DateTime(timezone=True)),
        sa.Column("next_report_at", sa.DateTime(timezone=True)),
        sa.Column("message_id", sa.BigInteger()),
        sa.Column("status", sa.String(10), nullable=False),
        sa.CheckConstraint("choice IN ('ACCEPTED','DECLINED','TENTATIVE')", name="choice"),
        sa.CheckConstraint(
            "status IN ('CREATED','PRESENTED','EXECUTED','CANCELLED','STALE')", name="status"
        ),
        schema="integration",
    )
    op.create_index(
        "ix_integration_telegram_ai_rsvp_grants_expires_at",
        "telegram_ai_rsvp_grants",
        ["expires_at"],
        schema="integration",
    )
    protect_table(op.get_bind(), "integration.telegram_ai_rsvp_grants")


def downgrade():
    op.drop_table("telegram_ai_rsvp_grants", schema="integration")
