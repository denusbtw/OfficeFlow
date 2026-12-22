"""Drop the HNSW index: PostgreSQL never chose it and it slowed every upload.

Search filters by organization and by what the caller may read. An approximate index is
read before those filters, so it can lose permitted chunks; see ADR-0017 for the numbers.

Revision ID: 0004
Revises: 0003
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DROP INDEX IF EXISTS knowledge.ix_chunks_embedding_hnsw_1024")


def downgrade() -> None:
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_chunks_embedding_hnsw_1024 ON knowledge.chunks "
        "USING hnsw ((embedding::vector(1024)) vector_cosine_ops) WHERE embedding_dimension = 1024"
    )
