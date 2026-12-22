"""Persist ingestion claims and approval policy across worker restarts."""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE knowledge.document_versions
        ADD COLUMN attempts integer NOT NULL DEFAULT 0,
        ADD COLUMN claimed_at timestamptz,
        ADD COLUMN revoke_on_activation boolean NOT NULL DEFAULT false
    """)
    # Old queued jobs did not persist the uploader's approval privileges.
    op.execute("""
        UPDATE knowledge.document_versions SET revoke_on_activation = true
        WHERE status IN ('PENDING', 'PROCESSING')
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE knowledge.document_versions DROP COLUMN attempts,
        DROP COLUMN claimed_at, DROP COLUMN revoke_on_activation
    """)
