"""Document lifecycle: validate -> extract -> chunk -> embed -> index -> activate.
A version becomes the document's active version only after it indexed cleanly,
so a failed upload never hides the previous good version. Superseding a version
marks earlier READY versions as OUTDATED. Supports both synchronous and
background (PENDING -> PROCESSING -> READY/FAILED) ingestion."""

import hashlib
import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_sessionmaker
from app.ingestion import chunking
from app.ingestion.extract import ExtractionError, Validated, extract, validate
from app.ingestion.storage import STORE
from app.models import Chunk, Document, DocumentVersion
from app.observability import INDEXING
from app.providers.embeddings import EmbeddingError, embed_documents, embedding_model_id

logger = logging.getLogger(__name__)
EMBED_BATCH = 32


def create_pending_version(
    db: Session,
    doc: Document,
    filename: str,
    data: bytes,
    user_id: uuid.UUID,
    *,
    initial_status: str = "PENDING",
) -> DocumentVersion:
    """Validate and persist raw file bytes as a new version without indexing yet.

    Validation errors propagate (nothing stored).
    """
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
        status=initial_status,
        created_by=user_id,
    )
    STORE.put(version, data)
    db.add(version)
    db.flush()
    return version


def add_version(
    db: Session, doc: Document, filename: str, data: bytes, user_id: uuid.UUID
) -> DocumentVersion:
    """Validation errors propagate (nothing stored); processing errors are recorded
    on the version as FAILED."""
    version = create_pending_version(db, doc, filename, data, user_id, initial_status="PROCESSING")
    index_version(db, doc, version, extracted=None)
    return version


def index_version(
    db: Session, doc: Document, version: DocumentVersion, extracted: str | None
) -> None:
    s = get_settings()
    if version.status != "PROCESSING":
        version.status = "PROCESSING"
        version.error = None
        db.flush()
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
    # Mark any previously READY versions of this document as OUTDATED.
    db.execute(
        update(DocumentVersion)
        .where(
            DocumentVersion.document_id == doc.id,
            DocumentVersion.id != version.id,
            DocumentVersion.status == "READY",
        )
        .values(status="OUTDATED")
    )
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


LEASE = timedelta(minutes=5)
MAX_ATTEMPTS = 3


def recover_interrupted() -> None:
    """Replay persisted work. The document lock and lease arbitrate competing workers."""
    with get_sessionmaker()() as db:
        jobs = db.execute(
            select(DocumentVersion.document_id, DocumentVersion.id)
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(
                Document.deleted_at.is_(None),
                (DocumentVersion.status == "PENDING")
                | (
                    (DocumentVersion.status == "PROCESSING")
                    & (
                        DocumentVersion.claimed_at.is_(None)
                        | (DocumentVersion.claimed_at <= func.now() - LEASE)
                    )
                ),
            )
            .order_by(DocumentVersion.created_at)
            .limit(16)
            .with_for_update(of=Document, skip_locked=True)
        ).all()
    for document_id, version_id in jobs:
        process_version_background(document_id, version_id)


def _locked(
    db: Session, document_id: uuid.UUID, version_id: uuid.UUID
) -> tuple[Document, DocumentVersion] | None:
    """A live document, locked, and its version, both as committed now."""
    doc = db.scalar(
        select(Document)
        .where(Document.id == document_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    version = db.get(DocumentVersion, version_id, populate_existing=True)
    if doc is None or doc.deleted_at is not None:
        return None
    if version is None or version.document_id != document_id:
        return None
    return doc, version


def _superseded(db: Session, doc: Document, version: DocumentVersion) -> bool:
    active = db.get(DocumentVersion, doc.active_version_id) if doc.active_version_id else None
    return active is not None and active.version_no > version.version_no


def _claim(db: Session, document_id: uuid.UUID, version_id: uuid.UUID) -> bool:
    """Take a queued or abandoned version, and commit that before the slow work starts."""
    found = _locked(db, document_id, version_id)
    if found is None:
        return False
    doc, version = found
    now = datetime.now(UTC)
    abandoned = version.status == "PROCESSING" and (
        version.claimed_at is None or version.claimed_at <= now - LEASE
    )
    if version.status != "PENDING" and not abandoned:
        return False
    claimed = False
    if doc.status == "ARCHIVED":
        version.status = "ARCHIVED"
    elif version.attempts >= MAX_ATTEMPTS:
        version.status = "FAILED"
        version.error = "Interrupted indexing exhausted its retry limit"
        INDEXING.labels(result="failed").inc()
    else:
        version.attempts += 1
        version.claimed_at = now
        version.status, version.error = "PROCESSING", None
        claimed = True
    db.commit()
    return claimed


def _activate(db: Session, document_id: uuid.UUID, version_id: uuid.UUID) -> None:
    """Index a claimed version under the document's lock, unless it was overtaken."""
    found = _locked(db, document_id, version_id)
    if found is None:
        return
    doc, version = found
    if version.status != "PROCESSING":
        return
    if doc.status == "ARCHIVED":
        version.status = "ARCHIVED"
    elif _superseded(db, doc, version):
        version.status = "OUTDATED"
    else:
        index_version(db, doc, version, extracted=None)
        if version.status == "READY" and version.revoke_on_activation:
            doc.approved = False
    db.commit()


def process_version_background(document_id: uuid.UUID, version_id: uuid.UUID) -> None:
    """Process queued versions without replacing a newer successful version."""
    with get_sessionmaker()() as db:
        if not _claim(db, document_id, version_id):
            return
        try:
            _activate(db, document_id, version_id)
        except Exception as exc:  # never leave a version stuck in PROCESSING
            logger.exception("Unexpected error during background ingestion for %s", version_id)
            db.rollback()
            db.execute(select(Document.id).where(Document.id == document_id).with_for_update())
            version = db.get(DocumentVersion, version_id, populate_existing=True)
            if version is not None and version.status == "PROCESSING":
                version.status = "FAILED"
                version.error = f"Background ingestion error: {type(exc).__name__}"[:500]
                INDEXING.labels(result="failed").inc()
                db.commit()


def retry_version(
    db: Session, doc: Document, version_id: uuid.UUID | None = None
) -> tuple[DocumentVersion | None, bool]:
    """Retry indexing a FAILED version of `doc` (defaults to the latest FAILED version)."""
    if version_id is not None:
        version = db.get(DocumentVersion, version_id)
        if version is None or version.document_id != doc.id or version.status != "FAILED":
            return None, False
    else:
        version = db.scalars(
            select(DocumentVersion)
            .where(
                DocumentVersion.document_id == doc.id,
                DocumentVersion.status == "FAILED",
            )
            .order_by(DocumentVersion.version_no.desc())
            .limit(1)
        ).first()
        if version is None:
            return None, False
    db.refresh(doc, with_for_update=True)
    db.refresh(version)
    if doc.deleted_at is not None or doc.status == "ARCHIVED" or version.status != "FAILED":
        return None, False
    if _superseded(db, doc, version):
        return None, False
    extracted = None if STORE.get(version) is not None else version.extracted_text
    index_version(db, doc, version, extracted=extracted)
    if version.status == "READY" and version.revoke_on_activation:
        doc.approved = False
    return version, version.status == "READY"


def reindex(db: Session, doc: Document) -> tuple[DocumentVersion | None, bool]:
    """Re-extract (when original content is stored), re-chunk and re-embed the active
    version with the current models. Skips non-ACTIVE documents. On failure the version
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
