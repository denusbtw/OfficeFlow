import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.config import get_settings
from app.db import get_db
from app.errors import ApiError, Forbidden, NotFound, Unprocessable
from app.ingestion import pipeline
from app.ingestion.extract import RejectedFile
from app.models import Chunk, Document, DocumentVersion
from app.providers.embeddings import embedding_model_id
from app.retrieval.search import visible_documents
from app.security.access import Caller, get_caller, require

router = APIRouter(prefix="/knowledge", tags=["knowledge"])
Db = Annotated[Session, Depends(get_db)]
Who = Annotated[Caller, Depends(get_caller)]

ROLES = {
    "org_admin",
    "department_manager",
    "event_organizer",
    "office_manager",
    "finance_approver",
    "employee",
}


class VersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    version_no: int
    filename: str
    content_type: str
    size_bytes: int
    sha256: str
    status: str
    error: str | None
    embedding_model: str | None
    embedding_dimension: int | None
    chunking_version: str | None
    chunk_count: int
    indexed_at: datetime | None
    created_at: datetime


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    title: str
    kind: str
    approved: bool
    status: str
    visibility: str
    allowed_roles: list[str]
    department_ids: list[uuid.UUID]
    active_version_id: uuid.UUID | None
    created_by: uuid.UUID
    created_at: datetime
    updated_at: datetime
    active_version: VersionOut | None = None
    versions: list[VersionOut] | None = None


class DocumentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(None, min_length=1, max_length=300)
    kind: Literal["POLICY", "GUIDE", "FAQ", "OTHER"] | None = None
    status: Literal["ACTIVE", "INACTIVE", "ARCHIVED"] | None = None
    approved: bool | None = None
    visibility: Literal["ORGANIZATION", "ROLES", "DEPARTMENTS"] | None = None
    allowed_roles: list[str] | None = Field(None, max_length=10)
    department_ids: list[uuid.UUID] | None = Field(None, max_length=50)


def _acl(visibility: str, roles: list[str], depts: list[uuid.UUID]) -> None:
    if any(r not in ROLES for r in roles):
        raise Unprocessable(f"Unknown role; allowed: {sorted(ROLES)}")
    if visibility == "ROLES" and not roles:
        raise Unprocessable("ROLES visibility needs allowed_roles")
    if visibility == "DEPARTMENTS" and not depts:
        raise Unprocessable("DEPARTMENTS visibility needs department_ids")


def _out(db: Session, doc: Document, *, versions: bool = False) -> DocumentOut:
    out = DocumentOut.model_validate(doc)
    if doc.active_version_id:
        out.active_version = VersionOut.model_validate(
            db.get(DocumentVersion, doc.active_version_id)
        )
    if versions:
        out.versions = [
            VersionOut.model_validate(v)
            for v in db.scalars(
                select(DocumentVersion)
                .where(DocumentVersion.document_id == doc.id)
                .order_by(DocumentVersion.version_no)
            )
        ]
    return out


def _visible(db: Session, caller: Caller, document_id: uuid.UUID) -> Document:
    doc = db.scalars(
        visible_documents(select(Document).where(Document.id == document_id), caller.access)
    ).first()
    if doc is None:
        raise NotFound("Document not found")
    return doc


def _revoke_approval(caller: Caller, doc: Document) -> None:
    """Approval covers the content an administrator saw, not whatever replaces it."""
    if not caller.access.has_org_wide("knowledge.manage_acl"):
        doc.approved = False


def _can_edit(caller: Caller, doc: Document) -> None:
    a = caller.access
    if a.has_org_wide("knowledge.manage_acl"):
        return
    if a.has("knowledge.upload", a.department_id) and doc.created_by == a.user_id:
        return
    raise Forbidden("Only the uploader or a knowledge administrator can change this document")


async def _read(file: UploadFile) -> bytes:
    limit = get_settings().max_upload_bytes
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise ApiError(f"The file exceeds {limit} bytes", code="file_too_large", status=413)
    return data


def _rejected(exc: RejectedFile) -> ApiError:
    return Unprocessable(str(exc), code="unsupported_file")


@router.post("/documents", status_code=201, response_model=DocumentOut)
async def upload(
    caller: Who,
    db: Db,
    response: Response,
    background_tasks: BackgroundTasks,
    file: Annotated[UploadFile, File()],
    title: Annotated[str, Form(min_length=1, max_length=300)],
    kind: Annotated[Literal["POLICY", "GUIDE", "FAQ", "OTHER"], Form()] = "OTHER",
    visibility: Annotated[Literal["ORGANIZATION", "ROLES", "DEPARTMENTS"], Form()] = "ORGANIZATION",
    allowed_roles: Annotated[str, Form(max_length=300)] = "",
    department_ids: Annotated[str, Form(max_length=2000)] = "",
    approved: Annotated[bool, Form()] = False,
    async_ingest: Annotated[bool, Form()] = False,
):
    require(caller, "knowledge.upload", caller.access.department_id)
    a = caller.access
    if approved and not a.has_org_wide("knowledge.manage_acl"):
        raise Forbidden("Only a knowledge administrator can mark a document approved")
    roles = [r.strip() for r in allowed_roles.split(",") if r.strip()]
    try:
        depts = [uuid.UUID(d.strip()) for d in department_ids.split(",") if d.strip()]
    except ValueError:
        raise Unprocessable("department_ids must be UUIDs") from None
    _acl(visibility, roles, depts)
    if visibility == "ORGANIZATION":
        roles, depts = [], []
    elif visibility == "ROLES":
        depts = []
    elif visibility == "DEPARTMENTS":
        roles = []
    data = await _read(file)
    doc = Document(
        organization_id=a.organization_id,
        title=title.strip(),
        kind=kind,
        approved=approved,
        visibility=visibility,
        allowed_roles=roles,
        department_ids=depts,
        created_by=a.user_id,
    )
    db.add(doc)
    db.flush()
    if async_ingest:
        try:
            version = await run_in_threadpool(
                pipeline.create_pending_version, db, doc, file.filename or "", data, a.user_id
            )
        except RejectedFile as exc:
            db.rollback()
            raise _rejected(exc) from None
        db.commit()
        background_tasks.add_task(pipeline.process_version_background, doc.id, version.id)
        response.status_code = 202
        return _out(db, doc, versions=True)
    try:
        version = await run_in_threadpool(
            pipeline.add_version, db, doc, file.filename or "", data, a.user_id
        )
    except RejectedFile as exc:
        db.rollback()
        raise _rejected(exc) from None
    if version.status == "FAILED":
        db.rollback()
        raise Unprocessable(version.error or "Processing failed", code="extraction_failed")
    db.commit()
    return _out(db, doc)


@router.get("/documents", response_model=list[DocumentOut])
def list_documents(
    caller: Who, db: Db, status: Literal["ACTIVE", "INACTIVE", "ARCHIVED"] | None = None
):
    stmt = visible_documents(select(Document), caller.access).order_by(Document.title)
    if status:
        stmt = stmt.where(Document.status == status)
    return [_out(db, d) for d in db.scalars(stmt)]


@router.get("/documents/{document_id}", response_model=DocumentOut)
def get_document(document_id: uuid.UUID, caller: Who, db: Db):
    return _out(db, _visible(db, caller, document_id), versions=True)


@router.post("/documents/{document_id}/versions", status_code=201, response_model=DocumentOut)
async def new_version(
    document_id: uuid.UUID,
    caller: Who,
    db: Db,
    response: Response,
    background_tasks: BackgroundTasks,
    file: Annotated[UploadFile, File()],
    async_ingest: Annotated[bool, Form()] = False,
):
    doc = _visible(db, caller, document_id)
    _can_edit(caller, doc)
    data = await _read(file)
    if async_ingest:
        try:
            version = await run_in_threadpool(
                pipeline.create_pending_version,
                db,
                doc,
                file.filename or "",
                data,
                caller.access.user_id,
            )
        except RejectedFile as exc:
            db.rollback()
            raise _rejected(exc) from None
        db.commit()
        revoke = not caller.access.has_org_wide("knowledge.manage_acl")
        background_tasks.add_task(
            pipeline.process_version_background, doc.id, version.id, revoke_approval=revoke
        )
        response.status_code = 202
        return _out(db, doc, versions=True)
    try:
        version = await run_in_threadpool(
            pipeline.add_version, db, doc, file.filename or "", data, caller.access.user_id
        )
    except RejectedFile as exc:
        db.rollback()
        raise _rejected(exc) from None
    # A failed version is kept (with its error) and the previous one stays active.
    if version.status == "READY":
        _revoke_approval(caller, doc)
    db.commit()
    out = _out(db, doc, versions=True)
    if version.status == "FAILED":
        raise Unprocessable(
            version.error or "Processing failed",
            code="extraction_failed",
            details={"version_id": str(version.id)},
        )
    return out


@router.post("/documents/{document_id}/archive", response_model=DocumentOut)
def archive_document(document_id: uuid.UUID, caller: Who, db: Db):
    """Archive a document: sets status='ARCHIVED' and excludes it from search."""
    doc = _visible(db, caller, document_id)
    _can_edit(caller, doc)
    doc.status = "ARCHIVED"
    doc.updated_at = datetime.now(UTC)
    db.commit()
    return _out(db, doc, versions=True)


@router.post("/documents/{document_id}/retry", response_model=DocumentOut)
def retry_document(
    document_id: uuid.UUID,
    caller: Who,
    db: Db,
    version_id: uuid.UUID | None = None,
):
    """Retry indexing a FAILED document version."""
    doc = _visible(db, caller, document_id)
    _can_edit(caller, doc)
    version, ok = pipeline.retry_version(db, doc, version_id=version_id)
    if version is None:
        raise Unprocessable("No failed version to retry", code="nothing_to_retry")
    if ok:
        _revoke_approval(caller, doc)
    db.commit()
    if not ok:
        raise Unprocessable(
            version.error or "Retry failed",
            code="extraction_failed",
            details={"version_id": str(version.id)},
        )
    return _out(db, doc, versions=True)


@router.patch("/documents/{document_id}", response_model=DocumentOut)
def update_document(document_id: uuid.UUID, body: DocumentUpdate, caller: Who, db: Db):
    doc = _visible(db, caller, document_id)
    changes = body.model_dump(exclude_unset=True)
    acl_fields = {"visibility", "allowed_roles", "department_ids", "approved"}
    if acl_fields & changes.keys():
        require(caller, "knowledge.manage_acl")
        if not caller.access.has_org_wide("knowledge.manage_acl"):
            raise Forbidden("Missing permission knowledge.manage_acl")
    else:
        _can_edit(caller, doc)
    if any(changes.get(f) not in (None, getattr(doc, f)) for f in ("title", "kind")):
        _revoke_approval(caller, doc)
    for k, v in changes.items():
        if v is None:
            raise Unprocessable(f"{k} cannot be null")
        setattr(doc, k, v)
    # Clear stale ACL arrays when visibility broadens or switches scope.
    if doc.visibility == "ORGANIZATION":
        doc.allowed_roles = []
        doc.department_ids = []
    elif doc.visibility == "ROLES":
        doc.department_ids = []
    elif doc.visibility == "DEPARTMENTS":
        doc.allowed_roles = []
    _acl(doc.visibility, doc.allowed_roles, doc.department_ids)
    doc.updated_at = datetime.now(UTC)
    db.commit()
    return _out(db, doc)


@router.delete("/documents/{document_id}", status_code=204)
def delete_document(document_id: uuid.UUID, caller: Who, db: Db):
    if not caller.access.has_org_wide("knowledge.manage_acl"):
        raise Forbidden("Missing permission knowledge.manage_acl")
    doc = _visible(db, caller, document_id)
    # Soft delete: hidden from every query at once and no longer searchable. The
    # originals are kept until the retention purge (`app.manage expire`).
    db.execute(delete(Chunk).where(Chunk.document_id == doc.id))
    doc.status, doc.approved = "INACTIVE", False
    doc.deleted_at = doc.updated_at = datetime.now(UTC)
    db.commit()
    return Response(status_code=204)


@router.post("/documents/{document_id}/reindex", response_model=DocumentOut)
def reindex_document(document_id: uuid.UUID, caller: Who, db: Db):
    doc = _visible(db, caller, document_id)
    _can_edit(caller, doc)
    version, ok = pipeline.reindex(db, doc)
    if version is None:
        raise Unprocessable("The document has no active indexed version", code="nothing_to_index")
    db.commit()
    if not ok:
        raise Unprocessable(version.error or "Re-indexing failed", code="reindex_failed")
    return _out(db, doc)


@router.post("/reindex")
def reindex_stale(caller: Who, db: Db):
    """Controlled re-indexing after an embedding-model or chunking change: only
    active documents whose active version was indexed differently are processed."""
    if not caller.access.has_org_wide("knowledge.manage_acl"):
        raise Forbidden("Missing permission knowledge.manage_acl")
    s = get_settings()
    model = embedding_model_id()
    docs = db.scalars(
        select(Document)
        .join(DocumentVersion, DocumentVersion.id == Document.active_version_id)
        .where(
            Document.organization_id == caller.access.organization_id,
            Document.status == "ACTIVE",
            Document.deleted_at.is_(None),
            (DocumentVersion.embedding_model != model)
            | (DocumentVersion.embedding_dimension != s.embedding_dimension)
            | (DocumentVersion.chunking_version != s.chunking_version),
        )
    ).all()
    done = failed = 0
    for doc in docs:
        _, ok = pipeline.reindex(db, doc)
        db.commit()
        if ok:
            done += 1
        else:
            failed += 1
    return {
        "reindexed": done,
        "failed": failed,
        "embedding_model": model,
        "embedding_dimension": s.embedding_dimension,
        "chunking_version": s.chunking_version,
    }
