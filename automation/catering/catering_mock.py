"""Private, synthetic-only catering vendor. No third-party clients or OfficeFlow writes."""

import hmac
import json
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, Header, HTTPException, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

Money = Annotated[int, Field(strict=True, ge=0, le=10**15)]


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=256)
    quantity: int = Field(strict=True, gt=0, le=1_000_000)
    unit_price_minor: Money
    total_minor: Money

    @model_validator(mode="after")
    def totals(self):
        if self.quantity * self.unit_price_minor != self.total_minor:
            raise ValueError("Line total does not reconcile")
        return self


class Purchase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    group_id: UUID
    vendor: str = Field(min_length=1, max_length=256)
    delivery_at: AwareDatetime | None = None
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    items: list[Item] = Field(min_length=1, max_length=1000)
    subtotal_minor: Money
    delivery_fee_minor: Money
    total_minor: Money

    @model_validator(mode="after")
    def totals(self):
        if sum(x.total_minor for x in self.items) != self.subtotal_minor:
            raise ValueError("Subtotal does not reconcile")
        if self.subtotal_minor + self.delivery_fee_minor != self.total_minor:
            raise ValueError("Grand total does not reconcile")
        return self


class Transition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["PREPARING", "DISPATCHED", "DELIVERED", "CANCELLED"]


NEXT = {
    "ACCEPTED": {"PREPARING", "CANCELLED"},
    "PREPARING": {"DISPATCHED", "CANCELLED"},
    "DISPATCHED": {"DELIVERED"},
}


def build(store, tenants):
    """Keys are per tenant, with separate bridge (submit/read) and operator credentials."""
    tenants = {str(UUID(str(org))): keys for org, keys in tenants.items()}
    tokens = [
        keys[role] for keys in tenants.values() for role in ("submit", "operator")
    ]
    if (
        not tokens
        or any(not isinstance(k, str) or len(k) < 32 for k in tokens)
        or len(set(tokens)) != len(tokens)
    ):
        raise ValueError("Unique, strong tenant-specific credentials required")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    with closing(sqlite3.connect(store)) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS orders (
                org TEXT, gid TEXT, receipt TEXT NOT NULL UNIQUE, status TEXT NOT NULL,
                payload TEXT NOT NULL, PRIMARY KEY(org,gid));
            CREATE TABLE IF NOT EXISTS history (
                id INTEGER PRIMARY KEY, org TEXT NOT NULL, gid TEXT NOT NULL,
                result TEXT NOT NULL, at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')));
            CREATE INDEX IF NOT EXISTS history_idx ON history(org,gid,id);
            CREATE TABLE IF NOT EXISTS faults(org TEXT,gid TEXT,PRIMARY KEY(org,gid));
        """)

    @contextmanager
    def connection():
        with closing(sqlite3.connect(store, timeout=4)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            yield db

    def guard(org, auth, roles):
        keys = tenants.get(str(org))
        if not keys or not any(
            hmac.compare_digest(auth.encode(), ("Bearer " + keys[r]).encode())
            for r in roles
        ):
            raise HTTPException(403, "Catering access denied")

    def log(db, pair, result):
        db.execute("INSERT INTO history(org,gid,result) VALUES(?,?,?)", (*pair, result))

    def receipt(row):
        return {
            "mode": "MOCK",
            "receipt": row["receipt"],
            "group_id": row["gid"],
            "status": row["status"],
        }

    @app.post("/v1/organizations/{org}/orders")
    def submit(
        org: UUID,
        data: Purchase,
        response: Response,
        authorization: str = Header(default=""),
        idempotency_key: str = Header(default=""),
    ):
        guard(org, authorization, ("submit",))
        pair = str(org), str(data.group_id)
        if idempotency_key != pair[1]:
            raise HTTPException(
                422, "Use the fulfillment group ID as the idempotency key"
            )
        payload = json.dumps(
            data.model_dump(mode="json"), sort_keys=True, ensure_ascii=False
        )
        error = None
        with connection() as db:
            row = db.execute(
                "SELECT * FROM orders WHERE org=? AND gid=?", pair
            ).fetchone()
            if row:
                if row["payload"] != payload:
                    error = (409, "Conflicting order for this fulfillment group")
                    log(db, pair, "CONFLICT")
                else:
                    log(db, pair, "DUPLICATE")
            elif db.execute("DELETE FROM faults WHERE org=? AND gid=?", pair).rowcount:
                log(db, pair, "SIMULATED_UNAVAILABLE")
                error = (503, "Simulated temporary vendor unavailability")
            else:
                reference = "MOCK-" + str(uuid4())
                db.execute(
                    "INSERT INTO orders VALUES(?,?,?,'ACCEPTED',?)",
                    (*pair, reference, payload),
                )
                log(db, pair, "ACCEPTED")
                row = db.execute(
                    "SELECT * FROM orders WHERE org=? AND gid=?", pair
                ).fetchone()
                response.status_code = 201
        if error:
            raise HTTPException(*error)
        return receipt(row)

    prefix = "/v1/organizations/{org}/orders/{gid}"

    @app.get(prefix)
    def read(org: UUID, gid: UUID, authorization: str = Header(default="")):
        guard(org, authorization, ("submit", "operator"))
        pair = str(org), str(gid)
        with connection() as db:
            row = db.execute(
                "SELECT * FROM orders WHERE org=? AND gid=?", pair
            ).fetchone()
            if not row:
                raise HTTPException(404, "Mock order not found")
            return {**receipt(row), "order": json.loads(row["payload"])}

    @app.get(prefix + "/history")
    def history(org: UUID, gid: UUID, authorization: str = Header(default="")):
        guard(org, authorization, ("submit", "operator"))
        with connection() as db:
            rows = db.execute(
                "SELECT id,result,at FROM history WHERE org=? AND gid=? ORDER BY id DESC LIMIT 100",
                (str(org), str(gid)),
            ).fetchall()
            return {"mode": "MOCK", "history": [dict(r) for r in reversed(rows)]}

    @app.post(prefix + "/simulate-unavailable-once", status_code=204)
    def arm(org: UUID, gid: UUID, authorization: str = Header(default="")):
        guard(org, authorization, ("operator",))
        with connection() as db:
            pair = str(org), str(gid)
            if db.execute(
                "SELECT 1 FROM orders WHERE org=? AND gid=?", pair
            ).fetchone():
                raise HTTPException(409, "Order already accepted")
            db.execute("INSERT OR IGNORE INTO faults VALUES(?,?)", pair)
        return Response(status_code=204)

    @app.post(prefix + "/status")
    def transition(
        org: UUID, gid: UUID, data: Transition, authorization: str = Header(default="")
    ):
        guard(org, authorization, ("operator",))
        pair = str(org), str(gid)
        with connection() as db:
            row = db.execute(
                "SELECT * FROM orders WHERE org=? AND gid=?", pair
            ).fetchone()
            if not row:
                raise HTTPException(404, "Mock order not found")
            if row["status"] != data.status:
                if data.status not in NEXT.get(row["status"], set()):
                    raise HTTPException(409, "Invalid delivery transition")
                db.execute(
                    "UPDATE orders SET status=? WHERE org=? AND gid=?",
                    (data.status, *pair),
                )
                log(db, pair, data.status)
            return {**receipt(row), "status": data.status}

    return app


def factory():
    keys = json.loads(
        Path(os.environ["CATERING_KEYS_FILE"]).read_text(encoding="utf-8")
    )
    return build(os.environ["CATERING_LEDGER_PATH"], keys)
