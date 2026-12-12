"""ai service initial

Revision ID: 0001
Revises:
Create Date: 2026-12-12 02:37:44.211221
"""

from collections.abc import Sequence

import pgvector.sqlalchemy.vector
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("CREATE SCHEMA IF NOT EXISTS knowledge")
    op.execute("CREATE SCHEMA IF NOT EXISTS ai")
    op.create_table(
        "conversations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_conversations")),
        schema="ai",
    )
    op.create_index(
        op.f("ix_conversations_organization_id_user_id_updated_at"),
        "conversations",
        ["organization_id", "user_id", "updated_at"],
        unique=False,
        schema="ai",
    )
    op.create_table(
        "documents",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("approved", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("visibility", sa.String(length=20), nullable=False),
        sa.Column("allowed_roles", sa.ARRAY(sa.String(length=40)), nullable=False),
        sa.Column("department_ids", sa.ARRAY(sa.Uuid()), nullable=False),
        sa.Column("active_version_id", sa.Uuid(), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "kind IN ('POLICY','GUIDE','FAQ','OTHER')", name=op.f("ck_documents_kind")
        ),
        sa.CheckConstraint("status IN ('ACTIVE','INACTIVE')", name=op.f("ck_documents_status")),
        sa.CheckConstraint(
            "visibility IN ('ORGANIZATION','ROLES','DEPARTMENTS')",
            name=op.f("ck_documents_visibility"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_documents")),
        schema="knowledge",
    )
    op.create_index(
        op.f("ix_documents_organization_id_status"),
        "documents",
        ["organization_id", "status"],
        unique=False,
        schema="knowledge",
    )
    op.create_table(
        "messages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(length=10), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("data", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("role IN ('user','assistant')", name=op.f("ck_messages_role")),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["ai.conversations.id"],
            name=op.f("fk_messages_conversation_id_conversations"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_messages")),
        schema="ai",
    )
    op.create_index(
        op.f("ix_messages_conversation_id_created_at"),
        "messages",
        ["conversation_id", "created_at"],
        unique=False,
        schema="ai",
    )
    op.create_table(
        "runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("intent", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("error_code", sa.String(length=60), nullable=True),
        sa.Column("error", sa.String(length=500), nullable=True),
        sa.Column("llm_provider", sa.String(length=40), nullable=False),
        sa.Column("llm_model", sa.String(length=200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("kind IN ('ASSISTANT','AGENT')", name=op.f("ck_runs_kind")),
        sa.CheckConstraint(
            "status IN ('RUNNING','ANSWERED','NEEDS_INPUT','AWAITING_CONFIRMATION','EXECUTING','DONE','FAILED','REJECTED','CANCELLED','EXPIRED')",
            name=op.f("ck_runs_status"),
        ),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["ai.conversations.id"],
            name=op.f("fk_runs_conversation_id_conversations"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_runs")),
        schema="ai",
    )
    op.create_index(
        op.f("ix_runs_conversation_id_created_at"),
        "runs",
        ["conversation_id", "created_at"],
        unique=False,
        schema="ai",
    )
    op.create_table(
        "document_versions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("content_type", sa.String(length=100), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=True),
        sa.Column("extracted_text", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("error", sa.String(length=500), nullable=True),
        sa.Column("embedding_model", sa.String(length=200), nullable=True),
        sa.Column("embedding_dimension", sa.Integer(), nullable=True),
        sa.Column("chunking_version", sa.String(length=50), nullable=True),
        sa.Column("chunk_count", sa.Integer(), nullable=False),
        sa.Column("indexed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('PROCESSING','READY','FAILED')", name=op.f("ck_document_versions_status")
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["knowledge.documents.id"],
            name=op.f("fk_document_versions_document_id_documents"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_versions")),
        sa.UniqueConstraint(
            "document_id", "version_no", name=op.f("uq_document_versions_document_id_version_no")
        ),
        schema="knowledge",
    )
    op.create_table(
        "actions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("proposal", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("proposal_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("results", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('PENDING','CONFIRMED','REJECTED','CANCELLED','EXPIRED','EXECUTED','FAILED')",
            name=op.f("ck_actions_status"),
        ),
        sa.ForeignKeyConstraint(
            ["run_id"], ["ai.runs.id"], name=op.f("fk_actions_run_id_runs"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_actions")),
        sa.UniqueConstraint("run_id", name=op.f("uq_actions_run_id")),
        schema="ai",
    )
    op.create_index(
        op.f("ix_actions_status_expires_at"),
        "actions",
        ["status", "expires_at"],
        unique=False,
        schema="ai",
    )
    op.create_table(
        "tool_calls",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("tool", sa.String(length=80), nullable=False),
        sa.Column("side_effect", sa.String(length=10), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("args", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("result_summary", sa.String(length=500), nullable=True),
        sa.Column("error", sa.String(length=500), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id"], ["ai.runs.id"], name=op.f("fk_tool_calls_run_id_runs"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tool_calls")),
        schema="ai",
    )
    op.create_index(
        op.f("ix_tool_calls_run_id_created_at"),
        "tool_calls",
        ["run_id", "created_at"],
        unique=False,
        schema="ai",
    )
    op.create_table(
        "chunks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("section", sa.String(length=300), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column(
            "tsv",
            postgresql.TSVECTOR(),
            sa.Computed("to_tsvector('simple', section || ' ' || text)", persisted=True),
            nullable=False,
        ),
        sa.Column("embedding", pgvector.sqlalchemy.vector.VECTOR(), nullable=False),
        sa.Column("embedding_model", sa.String(length=200), nullable=False),
        sa.Column("embedding_dimension", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["knowledge.documents.id"],
            name=op.f("fk_chunks_document_id_documents"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["knowledge.document_versions.id"],
            name=op.f("fk_chunks_version_id_document_versions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_chunks")),
        sa.UniqueConstraint("version_id", "ordinal", name=op.f("uq_chunks_version_id_ordinal")),
        schema="knowledge",
    )
    op.create_index(
        op.f("ix_chunks_organization_id_embedding_model_embedding_dimension"),
        "chunks",
        ["organization_id", "embedding_model", "embedding_dimension"],
        unique=False,
        schema="knowledge",
    )
    op.create_index(
        "ix_chunks_tsv", "chunks", ["tsv"], unique=False, schema="knowledge", postgresql_using="gin"
    )


def downgrade() -> None:
    op.drop_index("ix_chunks_tsv", table_name="chunks", schema="knowledge", postgresql_using="gin")
    op.drop_index(
        op.f("ix_chunks_organization_id_embedding_model_embedding_dimension"),
        table_name="chunks",
        schema="knowledge",
    )
    op.drop_table("chunks", schema="knowledge")
    op.drop_index(op.f("ix_tool_calls_run_id_created_at"), table_name="tool_calls", schema="ai")
    op.drop_table("tool_calls", schema="ai")
    op.drop_index(op.f("ix_actions_status_expires_at"), table_name="actions", schema="ai")
    op.drop_table("actions", schema="ai")
    op.drop_table("document_versions", schema="knowledge")
    op.drop_index(op.f("ix_runs_conversation_id_created_at"), table_name="runs", schema="ai")
    op.drop_table("runs", schema="ai")
    op.drop_index(
        op.f("ix_messages_conversation_id_created_at"), table_name="messages", schema="ai"
    )
    op.drop_table("messages", schema="ai")
    op.drop_index(
        op.f("ix_documents_organization_id_status"), table_name="documents", schema="knowledge"
    )
    op.drop_table("documents", schema="knowledge")
    op.drop_index(
        op.f("ix_conversations_organization_id_user_id_updated_at"),
        table_name="conversations",
        schema="ai",
    )
    op.drop_table("conversations", schema="ai")
    op.execute("DROP SCHEMA IF EXISTS ai")
    op.execute("DROP SCHEMA IF EXISTS knowledge")
    # The vector extension is left installed: it is per database and harmless.
