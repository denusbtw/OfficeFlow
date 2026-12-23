"""One organization per bridge. No business writes, third-party OAuth, or LIVE claims."""

import base64
import hashlib
import hmac
import json
import os
import threading
import time
from contextlib import asynccontextmanager
from datetime import date
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from workbook import Batch, Row


def row(sheet, source, status, amount, day):
    return Row(
        sheet=sheet,
        source_id=source["id"],
        currency=source["currency"],
        status=status,
        amount_minor=amount,
        business_date=date.fromisoformat(day),
    )


class Adapter:
    def __init__(self, org, api, provider):
        self.org = str(UUID(str(org)))
        self.api = api
        self.provider = provider
        self.lock = threading.Lock()  # one bridge process and worker per organization

    def get(self, path, **params):
        response = self.api.get(
            path, params=params, headers={"X-Organization-Id": self.org}
        )
        response.raise_for_status()
        return response.json()

    def page(self, path, **params):
        rows = []
        total = None
        while True:
            data = self.get(path, limit=100, offset=len(rows), **params)
            if total is None:
                total = data["total"]
            if not 0 <= total <= 5000 or total != data["total"]:
                raise ValueError("Unstable or oversized source")
            items = data["items"]
            rows.extend(items)
            if len(rows) == total:
                break
            if len(rows) > total or not items:
                raise ValueError("Incomplete source page")
        return rows

    def request_rows(self, req):
        # No requester/approver names, notes, receipt refs or free-text titles leave the API.
        rows = []
        if req["status"] in ("APPROVED", "COMPLETED"):
            rows.append(
                row(
                    "Requests",
                    req,
                    req["status"],
                    req["approved_amount_minor"],
                    req["expected_on"],
                )
            )
        for exp in self.get(f"/finance/requests/{UUID(req['id'])}/expenses"):
            rows.append(
                row(
                    "Expenses",
                    exp,
                    exp["reconciliation_status"],
                    exp["amount_minor"],
                    exp["incurred_on"],
                )
            )
        return rows

    def write(self, op, rows, replace):
        batch = Batch(operation_id=op, rows=rows, replace_snapshot=replace)
        response = self.provider.post(
            f"/workbooks/{self.org}/sync", json=batch.model_dump(mode="json")
        )
        response.raise_for_status()
        result = response.json()
        if result.get("mode") != "MOCK" or result.get("result") not in (
            "APPLIED",
            "DUPLICATE",
        ):
            raise ValueError("Unexpected mock provider receipt")
        return result

    def approval(self, op, request_id):
        with self.lock:
            req = self.get(f"/finance/requests/{UUID(str(request_id))}")
            return self.write(op, self.request_rows(req), False)

    def reconcile(self):
        with self.lock:
            rows = []
            for req in self.page("/finance/requests"):
                rows.extend(self.request_rows(req))
            for budget in self.get("/finance/budgets"):
                rows.append(
                    row(
                        "Budgets",
                        budget,
                        "LIMIT",
                        budget["limit_minor"],
                        budget["period_start"],
                    )
                )
            for invoice in self.page("/finance/invoices"):
                rows.append(
                    row(
                        "Invoices",
                        invoice,
                        invoice["status"],
                        invoice["amount_minor"],
                        invoice["issue_date"],
                    )
                )
            # Validate all source rows before applying a single atomic snapshot.
            return self.write(uuid4(), rows, True)


def build(adapter, webhook_secret, operator_token):
    key = base64.b64decode(webhook_secret.removeprefix("whsec_"), validate=True)
    if len(key) < 32 or len(operator_token) < 32:
        raise ValueError("Dedicated secrets of at least 32 bytes are required")

    @asynccontextmanager
    async def lifespan(app):
        yield
        for client in (adapter.api, adapter.provider):
            client.close()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    def call(fn, *args):
        try:
            return fn(*args)
        except (httpx.HTTPError, ValueError, KeyError, ValidationError, TypeError):
            # No upstream bodies or token-bearing URLs in response or logs. OfficeFlow retries.
            raise HTTPException(
                503, "Finance workbook synchronization failed"
            ) from None

    @app.post("/webhooks/finance")
    async def event(request: Request):
        parts = []
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > 32768:
                raise HTTPException(413)
            parts.append(chunk)
        raw = b"".join(parts)
        try:
            msg = str(UUID(request.headers["webhook-id"]))
            ts = int(request.headers["webhook-timestamp"])
            if abs(time.time() - ts) > 300:
                raise ValueError()
            signed = f"{msg}.{ts}.".encode() + raw
            expected = b"v1," + base64.b64encode(
                hmac.digest(key, signed, hashlib.sha256)
            )
            if not any(
                hmac.compare_digest(expected, sig.encode())
                for sig in request.headers["webhook-signature"].split()
            ):
                raise ValueError()
        except (ValueError, KeyError):
            raise HTTPException(401, "Unverified delivery") from None
        try:
            body = json.loads(raw)
            if str(UUID(body["organization_id"])) != adapter.org:
                raise HTTPException(403, "Organization mismatch")
            if body["type"] == "webhook.ping":
                return {"mode": "MOCK", "result": "PING"}
            if (
                body["type"] != "finance.request_approved"
                or body.get("payload_version") != 1
            ):
                raise HTTPException(422, "Unsupported event")
            rid = UUID(body["data"]["request_id"])
        except (TypeError, ValueError, KeyError, AttributeError):
            raise HTTPException(422, "Malformed finance event") from None
        return await run_in_threadpool(call, adapter.approval, msg, rid)

    @app.post("/reconcile")
    def reconcile(authorization: str = Header(default="")):
        if not hmac.compare_digest(
            authorization.encode(), f"Bearer {operator_token}".encode()
        ):
            raise HTTPException(403, "Reconciliation access denied")
        return call(adapter.reconcile)

    return app


def private_base(raw, allowed_name):
    url = urlsplit(raw)
    if (
        url.scheme != "http"
        or url.hostname not in ("127.0.0.1", "localhost", allowed_name)
        or url.username
        or url.password
        or url.query
        or url.fragment
    ):
        raise ValueError("Only the dedicated private demo service URL is supported")
    return raw.rstrip("/")


def factory():
    api = httpx.Client(
        base_url=private_base(os.environ["SHEET_OFFICEFLOW_API"], "platform-api"),
        headers={"Authorization": "Bearer " + os.environ["SHEET_OFFICEFLOW_TOKEN"]},
        timeout=3,
        trust_env=False,
    )
    provider = httpx.Client(
        base_url=private_base(os.environ["SHEET_PROVIDER_URL"], "sheet-mock"),
        headers={"Authorization": "Bearer " + os.environ["SHEET_PROVIDER_TOKEN"]},
        timeout=3,
        trust_env=False,
    )
    return build(
        Adapter(os.environ["SHEET_ORG_ID"], api, provider),
        os.environ["SHEET_WEBHOOK_SECRET"],
        os.environ["SHEET_RECONCILE_TOKEN"],
    )
