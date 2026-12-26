"""soft delete for knowledge documents

Revision ID: 0002
Revises: 0001
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        schema="knowledge",
    )


def downgrade() -> None:
    # Without the column deleted documents would reappear, so remove them first.
    op.execute("DELETE FROM knowledge.documents WHERE deleted_at IS NOT NULL")
    op.drop_column("documents", "deleted_at", schema="knowledge")
