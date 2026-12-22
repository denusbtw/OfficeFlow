"""Authorized hybrid retrieval.

Every query filters, in SQL, by organization, document status, active version,
document visibility against the caller's roles and departments, and by the
current embedding model and dimension. Chunks the caller may not read are never
loaded, so they can never reach the model.

Ranking: reciprocal rank fusion of exact cosine distance (pgvector) and
PostgreSQL full-text rank. Exact scan, no ANN index: the knowledge base of one
organization is small; ADR-0017 records the threshold for adding HNSW.
"""

import logging
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import Select, and_, cast, func, literal, or_, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session
from sqlalchemy.types import String, Uuid

from app.config import get_settings
from app.models import Chunk, Document, DocumentVersion
from app.providers.embeddings import EmbeddingError, embed_query, embedding_model_id
from app.security.access import Access

logger = logging.getLogger(__name__)

RRF_K = 60
# Strictly alphanumeric Latin + Cyrillic tokens: never lets apostrophes (' or ʼ)
# or tsquery operators (&, |, !, :, (, ), *) enter to_tsquery().
_TOKEN = re.compile(r"[A-Za-z0-9\u0400-\u04ff]+", re.U)
STOP = {
    "what",
    "which",
    "how",
    "the",
    "and",
    "for",
    "are",
    "is",
    "does",
    "can",
    "our",
    "яка",
    "який",
    "яке",
    "які",
    "як",
    "що",
    "чи",
    "для",
    "про",
    "можна",
    "треба",
    "мені",
    "компанії",
    "company",
    "потрібно",
    "where",
    "when",
    "коли",
    "де",
    "who",
    "хто",
    "rule",
    "rules",
    "policy",
    "policies",
    "правила",
    "політика",
}


@dataclass
class Hit:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    version_id: uuid.UUID
    version_no: int
    title: str
    kind: str
    approved: bool
    section: str
    ordinal: int
    text: str
    similarity: float
    lexical_coverage: float
    score: float


def query_stems(text: str) -> list[str]:
    seen: list[str] = []
    for w in (t.lower() for t in _TOKEN.findall(text)):
        if len(w) >= 3 and w not in STOP and w[:5] not in seen:
            seen.append(w[:5])
    return seen[:20]


def visible_documents(stmt: Select, access: Access) -> Select:
    if access.has_org_wide("knowledge.manage_acl"):
        cond = Document.organization_id == access.organization_id
    else:
        roles = sorted(access.role_names)
        depts = sorted(access.departments)
        cond = and_(
            Document.organization_id == access.organization_id,
            or_(
                Document.visibility == "ORGANIZATION",
                and_(
                    Document.visibility == "ROLES",
                    Document.allowed_roles.op("&&")(literal(roles, ARRAY(String(40)))),
                ),
                and_(
                    Document.visibility == "DEPARTMENTS",
                    Document.department_ids.op("&&")(literal(depts, ARRAY(Uuid))),
                ),
            ),
        )
    return stmt.where(cond, Document.deleted_at.is_(None))


def _lexical_fallback(
    db: Session, access: Access, stems: list[str], top_k: int, candidates: int, reason: str
) -> tuple[list[Hit], dict]:
    meta = {
        "retrieval_mode": "lexical_fallback",
        "degraded": True,
        "degraded_reason": reason[:200],
    }
    if not stems:
        return [], meta
    base = (
        select(Chunk, Document, DocumentVersion.version_no)
        .join(Document, Document.id == Chunk.document_id)
        .join(DocumentVersion, DocumentVersion.id == Chunk.version_id)
        .where(
            Document.status == "ACTIVE",
            Chunk.version_id == Document.active_version_id,
            DocumentVersion.status == "READY",
            Chunk.organization_id == access.organization_id,
        )
    )
    base = visible_documents(base, access)
    tsq = func.to_tsquery("simple", " | ".join(f"{w}:*" for w in stems))
    rank = func.ts_rank_cd(Chunk.tsv, tsq)
    rows = db.execute(
        base.add_columns(rank.label("r"))
        .where(Chunk.tsv.op("@@")(tsq))
        .order_by(rank.desc())
        .limit(candidates)
    ).all()
    needed = 0.5 if len(stems) > 2 else 1.0
    hits: list[Hit] = []
    for chunk, doc, version_no, r in rows:
        text_stems = {w.lower()[:5] for w in _TOKEN.findall(chunk.section + " " + chunk.text)}
        coverage = sum(1 for w in stems if w in text_stems) / len(stems)
        if coverage < needed:
            continue
        bonus = 0.002 if (doc.kind == "POLICY" and doc.approved) else 0.0
        hits.append(
            Hit(
                chunk_id=chunk.id,
                document_id=doc.id,
                version_id=chunk.version_id,
                version_no=version_no,
                title=doc.title,
                kind=doc.kind,
                approved=doc.approved,
                section=chunk.section,
                ordinal=chunk.ordinal,
                text=chunk.text,
                similarity=0.0,
                lexical_coverage=round(coverage, 3),
                score=float(r) + bonus,
            )
        )
    hits.sort(key=lambda h: h.score, reverse=True)
    return hits[:top_k], meta


def search_with_meta(
    db: Session, access: Access, query: str, *, top_k: int | None = None
) -> tuple[list[Hit], dict]:
    s = get_settings()
    top_k = top_k or s.retrieval_top_k
    stems = query_stems(query)
    try:
        qvec = embed_query(query)
    except EmbeddingError as exc:
        logger.warning(
            "Embedding provider failed; falling back to PostgreSQL FTS",
            extra={"degraded": True, "error": str(exc)},
        )
        return _lexical_fallback(db, access, stems, top_k, s.retrieval_candidates, str(exc))

    model, dim = embedding_model_id(), s.embedding_dimension
    base = (
        select(Chunk, Document, DocumentVersion.version_no)
        .join(Document, Document.id == Chunk.document_id)
        .join(DocumentVersion, DocumentVersion.id == Chunk.version_id)
        .where(
            Document.status == "ACTIVE",
            Chunk.version_id == Document.active_version_id,
            DocumentVersion.status == "READY",
            Chunk.organization_id == access.organization_id,
            Chunk.embedding_model == model,
            Chunk.embedding_dimension == dim,
        )
    )
    base = visible_documents(base, access)

    # Match the partial HNSW expression index ix_chunks_embedding_hnsw_1024 when dim == 1024
    # while still supporting arbitrary test dimensions (e.g. 256-dim fake embedder).
    if dim == 1024:
        vec_col = cast(Chunk.embedding, Vector(1024))
        distance = vec_col.cosine_distance(cast(literal(qvec, Vector(1024)), Vector(1024)))
    else:
        distance = Chunk.embedding.cosine_distance(qvec)
    vec_rows = db.execute(
        base.add_columns(distance.label("d")).order_by(distance).limit(s.retrieval_candidates)
    ).all()
    fts_rows: Sequence[Any] = []
    if stems:
        tsq = func.to_tsquery("simple", " | ".join(f"{w}:*" for w in stems))
        rank = func.ts_rank_cd(Chunk.tsv, tsq)
        fts_rows = db.execute(
            base.add_columns(distance.label("d"), rank.label("r"))
            .where(Chunk.tsv.op("@@")(tsq))
            .order_by(rank.desc())
            .limit(s.retrieval_candidates)
        ).all()

    fused: dict[uuid.UUID, dict] = {}
    for rank_no, row in enumerate(vec_rows):
        e = fused.setdefault(row[0].id, {"row": row, "score": 0.0, "fts": False})
        e["score"] += 1.0 / (RRF_K + rank_no + 1)
    for rank_no, row in enumerate(fts_rows):
        e = fused.setdefault(row[0].id, {"row": row, "score": 0.0, "fts": False})
        e["score"] += 1.0 / (RRF_K + rank_no + 1)
        e["fts"] = True

    # Real dense models (e.g. mxbai-embed-large) have higher baseline cosine scores than
    # the sparse hashing test embedder, so calibrate the semantic-only threshold accordingly.
    sim_gate = (
        max(s.min_vector_similarity, s.dense_min_vector_similarity)
        if s.embedding_provider != "fake"
        else s.min_vector_similarity
    )
    hits: list[Hit] = []
    for e in fused.values():
        chunk, doc, version_no, d = e["row"][:4]
        sim = 1.0 - float(d)
        text_stems = {w.lower()[:5] for w in _TOKEN.findall(chunk.section + " " + chunk.text)}
        coverage = (sum(1 for w in stems if w in text_stems) / len(stems)) if stems else 0.0
        # Evidence gate: a chunk must be lexically or semantically close enough.
        needed = 0.5 if len(stems) > 2 else 1.0
        if coverage < needed and sim < sim_gate:
            continue
        bonus = 0.002 if (doc.kind == "POLICY" and doc.approved) else 0.0
        hits.append(
            Hit(
                chunk_id=chunk.id,
                document_id=doc.id,
                version_id=chunk.version_id,
                version_no=version_no,
                title=doc.title,
                kind=doc.kind,
                approved=doc.approved,
                section=chunk.section,
                ordinal=chunk.ordinal,
                text=chunk.text,
                similarity=round(sim, 4),
                lexical_coverage=round(coverage, 3),
                score=e["score"] + bonus,
            )
        )
    hits.sort(key=lambda h: h.score, reverse=True)
    return hits[:top_k], {"retrieval_mode": "hybrid", "degraded": False}


def search(db: Session, access: Access, query: str, *, top_k: int | None = None) -> list[Hit]:
    hits, _ = search_with_meta(db, access, query, top_k=top_k)
    return hits
