"""Private, persistent provider double. This is not Microsoft Graph or Google Sheets."""

import hmac
import html
import os
import sqlite3
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field


class Row(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sheet: Literal["Requests", "Expenses", "Budgets", "Invoices"]
    source_id: UUID
    status: str = Field(pattern=r"^[A-Z_]{1,32}$")
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    amount_minor: int = Field(strict=True, ge=0, le=10**15)
    business_date: date


class Batch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID
    # Approved/complete requests, their expenses, all visible budgets and invoices only.
    replace_snapshot: bool = False
    rows: list[Row] = Field(max_length=5000)


def build(path: Path, keys: dict[str, str], *, fail_first: int = 0) -> FastAPI:
    """A distinct bearer per organization. The default factory runs one demo tenant."""
    if (
        not keys
        or len(keys) != len(set(keys.values()))
        or any(len(v) < 32 for v in keys.values())
    ):
        raise ValueError(
            "Unique per-tenant secrets of at least 32 characters are required"
        )
    keys = {str(UUID(k)): v for k, v in keys.items()}
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @contextmanager
    def connection():
        db = sqlite3.connect(path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    with connection() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS sheet_rows (
          tenant TEXT, sheet TEXT, source_id TEXT, status TEXT, currency TEXT,
          amount_minor INTEGER, business_date TEXT, PRIMARY KEY(tenant, sheet, source_id));
        CREATE TABLE IF NOT EXISTS receipts (
          tenant TEXT, op TEXT, PRIMARY KEY(tenant, op));
        CREATE TABLE IF NOT EXISTS history (
          number INTEGER PRIMARY KEY, tenant TEXT, op TEXT, result TEXT,
          recorded_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')));
        """)

    def authorize(tenant: UUID, request: Request) -> str:
        org = str(tenant)
        key = keys.get(org)
        actual = request.headers.get("Authorization", "").encode()
        if key is None or not hmac.compare_digest(actual, f"Bearer {key}".encode()):
            raise HTTPException(403, "Workbook access denied")
        return org

    @app.post("/workbooks/{tenant}/sync")
    def sync(tenant: UUID, batch: Batch, request: Request):
        org, op = authorize(tenant, request), str(batch.operation_id)
        if len({(r.sheet, r.source_id) for r in batch.rows}) != len(batch.rows):
            raise HTTPException(422, "Duplicate source row in batch")
        with connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute(
                "SELECT 1 FROM receipts WHERE tenant=? AND op=?", (org, op)
            ).fetchone():
                result = "DUPLICATE"
            elif (
                db.execute(
                    "SELECT COUNT(*) FROM history WHERE tenant=? AND result='FAILED'",
                    (org,),
                ).fetchone()[0]
                < fail_first
            ):
                result = "FAILED"
            else:
                if batch.replace_snapshot:
                    db.execute("DELETE FROM sheet_rows WHERE tenant=?", (org,))
                db.executemany(
                    """
                   INSERT INTO sheet_rows VALUES(?,?,?,?,?,?,?)
                   ON CONFLICT(tenant,sheet,source_id) DO UPDATE SET status=excluded.status,
                   currency=excluded.currency,amount_minor=excluded.amount_minor,
                   business_date=excluded.business_date
                """,
                    [
                        (
                            org,
                            r.sheet,
                            str(r.source_id),
                            r.status,
                            r.currency,
                            r.amount_minor,
                            r.business_date.isoformat(),
                        )
                        for r in batch.rows
                    ],
                )
                db.execute("INSERT INTO receipts VALUES (?,?)", (org, op))
                result = "APPLIED"
            db.execute(
                "INSERT INTO history(tenant,op,result) VALUES (?,?,?)",
                (org, op, result),
            )
        if result == "FAILED":
            raise HTTPException(503, "Simulated temporary provider outage")
        return {"mode": "MOCK", "result": result}

    @app.get("/workbooks/{tenant}")
    def workbook(tenant: UUID, request: Request):
        org = authorize(tenant, request)
        with connection() as db:
            rows = db.execute(
                "SELECT sheet,source_id,status,currency,amount_minor,business_date "
                "FROM sheet_rows WHERE tenant=? ORDER BY sheet,source_id",
                (org,),
            )
            result = [dict(r) for r in rows]
            history = db.execute(
                "SELECT op,result,recorded_at FROM history WHERE tenant=? "
                "ORDER BY number DESC LIMIT 100",
                (org,),
            )
            return {
                "mode": "MOCK",
                "rows": result,
                "history": [dict(r) for r in history],
            }

    @app.get("/workbooks/{tenant}/status")
    def status(tenant: UUID, request: Request):
        org = authorize(tenant, request)
        with connection() as db:

            def latest(result):
                value = db.execute(
                    "SELECT recorded_at FROM history WHERE tenant=? AND result=? "
                    "ORDER BY number DESC LIMIT 1",
                    (org, result),
                ).fetchone()
                return value[0] if value else None

            return {
                "mode": "MOCK",
                "last_success_at": latest("APPLIED"),
                "last_simulated_error_at": latest("FAILED"),
                "row_count": db.execute(
                    "SELECT COUNT(*) FROM sheet_rows WHERE tenant=?", (org,)
                ).fetchone()[0],
            }

    @app.get("/workbooks/{tenant}/preview", response_class=HTMLResponse)
    def preview(tenant: UUID, request: Request):
        state = workbook(tenant, request)  # same current per-tenant bearer requirement

        def cells(values):
            return "".join(
                "<td>" + html.escape(str(value)) + "</td>" for value in values
            )

        parts = [
            "<!doctype html><html lang='en'><meta charset='utf-8'>",
            "<title>OfficeFlow finance workbook - MOCK</title><style>",
            "body{font:16px system-ui;color:#172d37;max-width:1050px;margin:32px auto;background:#fff}",
            "small{color:#436474}table{width:100%;border-collapse:collapse;margin-bottom:16px}",
            "th,td{text-align:left;border-bottom:1px solid #dae2e4;padding:7px;font-size:14px}",
            "th{background:#eff4f5}h2{font-size:19px;margin:20px 0 7px}h1{margin-bottom:0}",
            "</style><h1>OfficeFlow Finance</h1><small>MOCK workbook &bull; synthetic local provider</small>",
        ]
        for name in ("Requests", "Expenses", "Budgets", "Invoices"):
            parts += [
                "<h2>"
                + name
                + "</h2><table><tr><th>OfficeFlow record</th><th>Status</th>",
                "<th>Currency</th><th>Amount (minor units)</th><th>Business date</th></tr>",
            ]
            for row in state["rows"]:
                if row["sheet"] == name:
                    parts.append(
                        "<tr>"
                        + cells(
                            row[k]
                            for k in (
                                "source_id",
                                "status",
                                "currency",
                                "amount_minor",
                                "business_date",
                            )
                        )
                        + "</tr>"
                    )
            parts.append("</table>")
        parts.append(
            "<h2>Recent synchronization attempts</h2><table><tr><th>Outcome</th><th>UTC</th></tr>"
        )
        for item in state["history"][:5]:
            parts.append(
                "<tr>" + cells((item["result"], item["recorded_at"])) + "</tr>"
            )
        parts.append("</table></html>")
        return HTMLResponse(
            "".join(parts),
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'",
            },
        )

    return app


def factory():
    return build(
        Path(os.environ["SHEET_MOCK_DB"]),
        {os.environ["SHEET_ORG_ID"]: os.environ["SHEET_PROVIDER_TOKEN"]},
        fail_first=int(os.environ.get("SHEET_MOCK_FAIL_FIRST", "0")),
    )
