"""async ingestion lifecycle statuses and pgvector HNSW 1024-dim index

Revision ID: 0003
Revises: 0002
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint(
        op.f("ck_document_versions_status"),
        "document_versions",
        schema="knowledge",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_document_versions_status"),
        "document_versions",
        "status IN ('PENDING','PROCESSING','READY','FAILED','OUTDATED','ARCHIVED')",
        schema="knowledge",
    )
    op.drop_constraint(
        op.f("ck_documents_status"),
        "documents",
        schema="knowledge",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_documents_status"),
        "documents",
        "status IN ('ACTIVE','INACTIVE','ARCHIVED','DELETED')",
        schema="knowledge",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_chunks_embedding_hnsw_1024 "
        "ON knowledge.chunks "
        "USING hnsw ((embedding::vector(1024)) vector_cosine_ops) "
        "WHERE embedding_dimension = 1024"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS knowledge.ix_chunks_embedding_hnsw_1024")
    op.execute(
        "UPDATE knowledge.document_versions SET status = 'FAILED' "
        "WHERE status IN ('PENDING','ARCHIVED')"
    )
    op.execute("UPDATE knowledge.document_versions SET status = 'READY' WHERE status = 'OUTDATED'")
    op.drop_constraint(
        op.f("ck_document_versions_status"),
        "document_versions",
        schema="knowledge",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_document_versions_status"),
        "document_versions",
        "status IN ('PROCESSING','READY','FAILED')",
        schema="knowledge",
    )
    op.execute(
        "UPDATE knowledge.documents SET status = 'INACTIVE' WHERE status IN ('ARCHIVED','DELETED')"
    )
    op.drop_constraint(
        op.f("ck_documents_status"),
        "documents",
        schema="knowledge",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_documents_status"),
        "documents",
        "status IN ('ACTIVE','INACTIVE')",
        schema="knowledge",
    )
