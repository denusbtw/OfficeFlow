"""Document lifecycle: validate -> extract -> chunk -> embed -> index -> activate.
A version becomes the document's active version only after it indexed cleanly,
so a failed upload never hides the previous good version."""

import hashlib
import uuid
from datetime import UTC, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.ingestion import chunking
from app.ingestion.extract import ExtractionError, Validated, extract, validate
from app.ingestion.storage import STORE
from app.models import Chunk, Document, DocumentVersion
from app.observability import INDEXING
from app.providers.embeddings import EmbeddingError, embed_documents, embedding_model_id

EMBED_BATCH = 32


def add_version(
    db: Session, doc: Document, filename: str, data: bytes, user_id: uuid.UUID
) -> DocumentVersion:
    """Validation errors propagate (nothing stored); processing errors are recorded
    on the version as FAILED."""
    v: Validated = validate(filename, data)
    # Lock parent Document row to serialize concurrent version uploads.
    db.execute(select(Document.id).where(Document.id == doc.id).with_for_update())
    last = (
        db.scalar(
            select(func.max(DocumentVersion.version_no)).where(
                DocumentVersion.document_id == doc.id
            )
        )
        or 0
    )
    version = DocumentVersion(
        document_id=doc.id,
        organization_id=doc.organization_id,
        version_no=last + 1,
        filename=v.filename,
        content_type=v.content_type,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        status="PROCESSING",
        created_by=user_id,
    )
    STORE.put(version, data)
    db.add(version)
    db.flush()
    index_version(db, doc, version, extracted=None)
    return version


def index_version(
    db: Session, doc: Document, version: DocumentVersion, extracted: str | None
) -> None:
    s = get_settings()
    try:
        if extracted is None:
            data = STORE.get(version)
            if data is None:
                raise ExtractionError("The original file is no longer stored")
            v = validate(version.filename, data)
            extracted = extract(v, data)
        pieces = chunking.chunk(extracted, s.chunk_size, s.chunk_overlap)
        if not pieces:
            raise ExtractionError("The document produced no text chunks")
        vectors: list[list[float]] = []
        for i in range(0, len(pieces), EMBED_BATCH):
            batch = pieces[i : i + EMBED_BATCH]
            vectors += embed_documents([f"{p.section}\n{p.text}".strip() for p in batch])
    except (ExtractionError, EmbeddingError) as exc:
        version.status, version.error = "FAILED", str(exc)[:500]
        INDEXING.labels(result="failed").inc()
        db.flush()
        return
    db.execute(delete(Chunk).where(Chunk.version_id == version.id))
    model, dim = embedding_model_id(), s.embedding_dimension
    for i, (p, vec) in enumerate(zip(pieces, vectors, strict=True)):
        db.add(
            Chunk(
                organization_id=doc.organization_id,
                document_id=doc.id,
                version_id=version.id,
                ordinal=i,
                section=p.section,
                text=p.text,
                embedding=vec,
                embedding_model=model,
                embedding_dimension=dim,
            )
        )
    version.extracted_text = extracted
    version.status, version.error = "READY", None
    INDEXING.labels(result="ok").inc()
    version.embedding_model, version.embedding_dimension = model, dim
    version.chunking_version, version.chunk_count = s.chunking_version, len(pieces)
    version.indexed_at = datetime.now(UTC)
    doc.active_version_id = version.id
    doc.updated_at = datetime.now(UTC)
    # Prune chunks of superseded versions so they never bloat the DB or GIN index.
    db.execute(delete(Chunk).where(Chunk.document_id == doc.id, Chunk.version_id != version.id))
    db.flush()


def reindex(db: Session, doc: Document) -> tuple[DocumentVersion | None, bool]:
    """Re-extract (when original content is stored), re-chunk and re-embed the active
    version with the current models. Skips INACTIVE documents. On failure the version
    keeps its previous status and chunks; the error is recorded."""
    if doc.status != "ACTIVE" or doc.active_version_id is None:
        return None, False
    version = db.get(DocumentVersion, doc.active_version_id)
    if version is None:
        return None, False
    before = version.status
    extracted = None if STORE.get(version) is not None else version.extracted_text
    index_version(db, doc, version, extracted=extracted)
    if version.status == "FAILED":
        version.status = before
        db.flush()
        return version, False
    return version, True
