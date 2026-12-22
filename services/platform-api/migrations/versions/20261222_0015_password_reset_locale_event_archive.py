"""Password reset tokens, user language, archived events.

Revision ID: 0015
Revises: 0014
"""

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

_KIND = op.f("ck_email_messages_kind")


def upgrade() -> None:
    op.add_column("users", sa.Column("locale", sa.String(16)), schema="identity")
    op.create_table(
        "password_reset_tokens",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["identity.users.id"],
            name=op.f("fk_password_reset_tokens_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_password_reset_tokens")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_password_reset_tokens_token_hash")),
        schema="identity",
    )
    op.drop_constraint(_KIND, "email_messages", schema="integration", type_="check")
    op.create_check_constraint(
        _KIND,
        "email_messages",
        "kind IN ('NOTIFICATION','INVITATION','PASSWORD')",
        schema="integration",
    )
    op.add_column("events", sa.Column("archived_at", sa.DateTime(timezone=True)), schema="events")
    op.create_check_constraint(
        op.f("ck_events_archived_finished"),
        "events",
        "archived_at IS NULL OR status IN ('COMPLETED','CANCELLED')",
        schema="events",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_events_archived_finished"), "events", schema="events", type_="check"
    )
    op.drop_column("events", "archived_at", schema="events")
    # Account e-mails have no equivalent in the older schema.
    op.execute("DELETE FROM integration.email_messages WHERE kind = 'PASSWORD'")
    op.drop_constraint(_KIND, "email_messages", schema="integration", type_="check")
    op.create_check_constraint(
        _KIND,
        "email_messages",
        "kind IN ('NOTIFICATION','INVITATION')",
        schema="integration",
    )
    op.drop_table("password_reset_tokens", schema="identity")
    op.drop_column("users", "locale", schema="identity")
