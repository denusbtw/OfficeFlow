"""Authorized hybrid retrieval.

Every query filters, in SQL, by organization, document status, active version,
document visibility against the caller's roles and departments, and by the
current embedding model and dimension. Chunks the caller may not read are never
loaded, so they can never reach the model.

Ranking: reciprocal rank fusion of exact cosine distance (pgvector) and
PostgreSQL full-text rank. Exact scan, no ANN index: the knowledge base of one
organization is small; ADR-0017 records the threshold for adding HNSW.
"""

import re
import uuid
from dataclasses import dataclass

from sqlalchemy import Select, and_, func, literal, or_, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session
from sqlalchemy.types import String, Uuid

from app.config import get_settings
from app.models import Chunk, Document, DocumentVersion
from app.providers.embeddings import embed_query, embedding_model_id
from app.security.access import Access

RRF_K = 60
_WORD = re.compile(r"[\wʼ']+", re.U)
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
    for w in (t.lower() for t in _WORD.findall(text)):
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
    return stmt.where(cond)


def search(db: Session, access: Access, query: str, *, top_k: int | None = None) -> list[Hit]:
    s = get_settings()
    top_k = top_k or s.retrieval_top_k
    qvec = embed_query(query)
    stems = query_stems(query)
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

    distance = Chunk.embedding.cosine_distance(qvec)
    vec_rows = db.execute(
        base.add_columns(distance.label("d")).order_by(distance).limit(s.retrieval_candidates)
    ).all()
    fts_rows = []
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
        e = fused.setdefault(row[0].id, {"row": row, "score": 0.0})
        e["score"] += 1.0 / (RRF_K + rank_no + 1)
    for rank_no, row in enumerate(fts_rows):
        e = fused.setdefault(row[0].id, {"row": row, "score": 0.0})
        e["score"] += 1.0 / (RRF_K + rank_no + 1)

    hits: list[Hit] = []
    for e in fused.values():
        chunk, doc, version_no, d = e["row"][:4]
        sim = 1.0 - float(d)
        text_stems = {w.lower()[:5] for w in _WORD.findall(chunk.section + " " + chunk.text)}
        coverage = (sum(1 for w in stems if w in text_stems) / len(stems)) if stems else 0.0
        # Evidence gate: a chunk must be lexically or semantically close enough.
        needed = 0.5 if len(stems) > 2 else 1.0
        if coverage < needed and sim < s.min_vector_similarity:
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
    return hits[:top_k]
