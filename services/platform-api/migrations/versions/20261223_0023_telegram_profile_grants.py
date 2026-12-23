"""Add private channel profile grants and authority lineage; inactive rollout.

Compatible with the active 0022 head. Does not replace or relax the two
existing TelegramAccount uniqueness constraints or change an active binding.
"""

from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None

DDL = (
    """CREATE TABLE identity.telegram_profile_scopes (
        account_id UUID PRIMARY KEY, telegram_user_id BIGINT NOT NULL UNIQUE,
        epoch BIGINT NOT NULL DEFAULT 0 CHECK (epoch >= 0), switched_at timestamptz, blocked_at timestamptz,
        membership_id UUID REFERENCES core.memberships(id) ON DELETE SET NULL)""",
    """CREATE TABLE identity.telegram_profile_grants (
        id UUID PRIMARY KEY, account_id UUID NOT NULL REFERENCES identity.telegram_profile_scopes(account_id) ON DELETE CASCADE,
        user_id UUID NOT NULL UNIQUE REFERENCES identity.users(id) ON DELETE CASCADE,
        notifications_enabled BOOLEAN NOT NULL DEFAULT TRUE, linked_at timestamptz NOT NULL DEFAULT now())""",
    "CREATE INDEX ix_telegram_grants_account ON identity.telegram_profile_grants(account_id)",
    """CREATE TABLE identity.telegram_profile_selections (
        digest VARCHAR(64) PRIMARY KEY, grant_id UUID NOT NULL REFERENCES identity.telegram_profile_grants(id) ON DELETE CASCADE,
        organization_id UUID NOT NULL REFERENCES core.organizations(id) ON DELETE CASCADE, epoch BIGINT NOT NULL,
        expires_at timestamptz NOT NULL)""",
    "CREATE INDEX ix_telegram_profile_select_grant ON identity.telegram_profile_selections(grant_id)",
    "ALTER TABLE integration.telegram_ai_rsvp_grants ADD COLUMN profile_epoch BIGINT NOT NULL DEFAULT 0",
    """CREATE TABLE identity.telegram_profile_proofs (
        digest VARCHAR(64) PRIMARY KEY, user_id UUID NOT NULL REFERENCES identity.users(id) ON DELETE CASCADE,
        web_session_id UUID NOT NULL REFERENCES identity.sessions(id) ON DELETE CASCADE,
        claimed_account_id UUID REFERENCES identity.telegram_profile_scopes(account_id) ON DELETE CASCADE,
        used BOOLEAN NOT NULL DEFAULT FALSE, expires_at timestamptz NOT NULL)""",
    "CREATE INDEX ix_telegram_proofs_user ON identity.telegram_profile_proofs(user_id)",
    """CREATE TABLE identity.telegram_session_origins (
        session_id UUID PRIMARY KEY REFERENCES identity.sessions(id) ON DELETE CASCADE,
        method VARCHAR(32) NOT NULL, account_id UUID,
        epoch BIGINT, CHECK ((method = 'telegram_mini_app' AND account_id IS NOT NULL AND epoch IS NOT NULL)
        OR (method <> 'telegram_mini_app' AND account_id IS NULL AND epoch IS NULL)))""",
    """CREATE TABLE integration.telegram_private_delivery_epochs (
        message_id UUID PRIMARY KEY REFERENCES integration.telegram_messages(id) ON DELETE CASCADE,
        account_id UUID NOT NULL,
        epoch BIGINT NOT NULL CHECK (epoch >= 0))""",
    """INSERT INTO identity.telegram_profile_scopes (account_id, telegram_user_id, epoch, blocked_at)
       SELECT id, telegram_user_id, 0, blocked_at FROM identity.telegram_accounts""",
    """INSERT INTO identity.telegram_profile_grants (id, account_id, user_id, notifications_enabled, linked_at)
       SELECT gen_random_uuid(), id, user_id, notifications_enabled, linked_at FROM identity.telegram_accounts""",
    """INSERT INTO integration.telegram_private_delivery_epochs (message_id, account_id, epoch)
       SELECT m.id,a.id,0 FROM integration.telegram_messages m
       JOIN identity.telegram_accounts a ON m.chat_id=a.telegram_user_id
       WHERE m.kind IN ('DIRECT','REPLY') AND m.status='PENDING'""",
)


def upgrade():
    from app.core.tenancy import protect_table

    for statement in DDL:
        op.execute(statement)
    # Target-organization-specific selectors are ordinary tenant-owned data.
    protect_table(op.get_bind(), "identity.telegram_profile_selections")


def downgrade():
    # A live switched profile cannot be safely downgraded into one-to-one legacy
    # behavior and restored later. Require explicit operator reconciliation.
    changed = (
        op.get_bind()
        .exec_driver_sql(
            "SELECT EXISTS(SELECT 1 FROM identity.telegram_profile_scopes WHERE epoch > 0) OR EXISTS(SELECT 1 FROM identity.telegram_profile_grants GROUP BY account_id HAVING count(*)>1)"
        )
        .scalar()
    )
    if changed:
        raise RuntimeError("Profile bindings exist; reconcile before downgrade")
    op.drop_column("telegram_ai_rsvp_grants", "profile_epoch", schema="integration")
    for schema, name in (
        ("integration", "telegram_private_delivery_epochs"),
        ("identity", "telegram_session_origins"),
        ("identity", "telegram_profile_proofs"),
        ("identity", "telegram_profile_selections"),
        ("identity", "telegram_profile_grants"),
        ("identity", "telegram_profile_scopes"),
    ):
        op.drop_table(name, schema=schema)
