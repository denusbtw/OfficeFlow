"""Dedicated private read-only AI jobs; encrypted pending questions, no answer payload."""

import sqlalchemy as sa
from alembic import op

from app.core.tenancy import protect_table

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "telegram_ai_jobs",
        sa.Column("update_id", sa.BigInteger(), primary_key=True, autoincrement=False),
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
        sa.Column(
            "organization_id",
            sa.Uuid(),
            sa.ForeignKey("core.organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("telegram_user_id", sa.BigInteger(), nullable=False),
        sa.Column("locale", sa.String(2), nullable=False),
        sa.Column("access_hash", sa.String(64), nullable=False),
        sa.Column("encrypted_question", sa.Text(), nullable=True),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('PENDING','RUNNING','SENDING','SENT','MOCK_SENT','SUPPRESSED','UNCERTAIN')",
            name="status",
        ),
        sa.CheckConstraint(
            "(status = 'PENDING') = (encrypted_question IS NOT NULL)", name="question_state"
        ),
        sa.CheckConstraint(
            "encrypted_question IS NULL OR encrypted_question LIKE 'enc:v1:%'", name="encrypted"
        ),
        schema="integration",
    )
    op.create_index(
        "ix_telegram_ai_jobs_due",
        "telegram_ai_jobs",
        ["created_at"],
        schema="integration",
        postgresql_where=sa.text("status = 'PENDING'"),
    )
    op.create_index(
        "ix_telegram_ai_jobs_account_time",
        "telegram_ai_jobs",
        ["account_id", "created_at"],
        schema="integration",
    )
    protect_table(op.get_bind(), "integration.telegram_ai_jobs")


def downgrade() -> None:
    op.drop_table("telegram_ai_jobs", schema="integration")
