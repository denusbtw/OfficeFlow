"""Idempotency-Key support for POST endpoints that create resources.

Semantics (after draft-ietf-httpapi-idempotency-key-header):
- same key + same payload  -> the stored response is replayed;
- same key + other payload -> 422;
- keys are scoped to (organization, user, endpoint scope).
Concurrent duplicates are serialised with a transaction-level advisory lock.
"""

import hashlib
import json
from collections.abc import Callable
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import crypto
from app.core.context import TenantContext
from app.core.errors import UnprocessableEntity
from app.core.models import IdempotencyRecord
from app.core.observability import IDEMPOTENCY_HITS


def run_idempotent(
    db: Session,
    ctx: TenantContext,
    scope: str,
    key: str | None,
    payload: Any,
    action: Callable[[], Any],
    status_code: int = 201,
    *,
    secret: bool = False,
) -> tuple[int, Any, bool]:
    """Returns (status_code, body, replayed). Commits the transaction.
    `secret`: the response shows a credential once, so the stored copy is encrypted."""
    if key is None:
        body = jsonable_encoder(action())
        db.commit()
        return status_code, body, False
    if not (1 <= len(key) <= 128):
        raise UnprocessableEntity("Idempotency-Key must be 1..128 characters")

    request_hash = hashlib.sha256(
        json.dumps(jsonable_encoder(payload), sort_keys=True).encode()
    ).hexdigest()
    lock_key = f"{ctx.org_id}:{ctx.user_id}:{scope}:{key}"
    db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(lock_key, 0))))
    existing = db.get(IdempotencyRecord, (ctx.org_id, ctx.user_id, scope, key))
    if existing is not None:
        outcome = "replay" if existing.request_hash == request_hash else "conflict"
        IDEMPOTENCY_HITS.labels(outcome=outcome).inc()
        if existing.request_hash != request_hash:
            raise UnprocessableEntity(
                "Idempotency-Key was already used with a different payload",
                code="idempotency_key_reused",
            )
        db.rollback()
        body = existing.response_body
        if secret:
            body = json.loads(crypto.decrypt(body["encrypted"], lock_key))
        return existing.status_code, body, True

    body = jsonable_encoder(action())
    db.add(
        IdempotencyRecord(
            organization_id=ctx.org_id,
            user_id=ctx.user_id,
            scope=scope,
            key=key,
            request_hash=request_hash,
            status_code=status_code,
            response_body={"encrypted": crypto.encrypt(json.dumps(body), lock_key)}
            if secret
            else body,
        )
    )
    db.commit()
    return status_code, body, False
