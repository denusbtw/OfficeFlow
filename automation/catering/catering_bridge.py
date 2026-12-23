"""Organization-bound receiver for the existing signed food.group_submitted outbox."""

import base64
import csv
import hmac
import io
import json
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from catering_mock import Purchase
from fastapi import FastAPI, HTTPException, Request
from starlette.concurrency import run_in_threadpool


def csv_order(group, currency, text):
    """Whitelist business fields; discard preparer notes, participant and session details."""
    if len(text) > 1_000_000:
        raise ValueError("Oversize export")
    rows = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    if (
        len(rows) < 9
        or len(rows) > 1008
        or rows[3]
        or rows[4] != ["item", "quantity", "unit_price_minor", "total_minor", "notes"]
        or any(
            len(r) != 2 or r[0] != k
            for r, k in zip(rows[:3], ("vendor", "session", "delivery_at"), strict=True)
        )
        or any(
            len(r) != 4 or r[:3] != [k, "", ""]
            for r, k in zip(
                rows[-3:], ("subtotal", "delivery_fee", "total"), strict=True
            )
        )
        or any(len(r) != 5 for r in rows[5:-3])
    ):
        raise ValueError("Unsupported consolidated export")
    return Purchase(
        group_id=group,
        vendor=rows[0][1],
        delivery_at=rows[2][1] or None,
        currency=currency,
        items=[
            {
                "name": r[0],
                "quantity": int(r[1]),
                "unit_price_minor": int(r[2]),
                "total_minor": int(r[3]),
            }
            for r in rows[5:-3]
        ],
        subtotal_minor=int(rows[-3][3]),
        delivery_fee_minor=int(rows[-2][3]),
        total_minor=int(rows[-1][3]),
    )


def build(org, secret, api, provider):
    org = str(UUID(str(org)))
    key = base64.b64decode(secret.removeprefix("whsec_"), validate=True)
    if len(key) != 32:
        raise ValueError("OfficeFlow subscription secret required")

    @asynccontextmanager
    async def lifespan(app):
        yield
        api.close()
        provider.close()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    def dispatch(gid, currency):
        hdr = {"X-Organization-Id": org}
        org_data = (
            api.get("/organizations/current", headers=hdr).raise_for_status().json()
        )
        if str(UUID(org_data["id"])) != org:
            raise ValueError("Unexpected organization")
        with api.stream("GET", f"/food/groups/{gid}/export.csv", headers=hdr) as export:
            export.raise_for_status()
            if export.headers.get("content-type", "").split(";")[0] != "text/csv":
                raise ValueError("Unexpected export type")
            buf = bytearray()
            for chunk in export.iter_bytes():
                if len(buf) + len(chunk) > 1_000_000:
                    raise ValueError("Oversize export")
                buf.extend(chunk)
        order = csv_order(
            gid, currency or org_data["currency"], buf.decode("utf-8-sig")
        )
        receipt = (
            provider.post(
                f"/v1/organizations/{org}/orders",
                headers={"Idempotency-Key": gid},
                json=order.model_dump(mode="json"),
            )
            .raise_for_status()
            .json()
        )
        if (
            receipt.get("mode") != "MOCK"
            or receipt.get("group_id") != gid
            or not str(receipt.get("receipt", "")).startswith("MOCK-")
        ):
            raise ValueError("Unverified mock receipt")
        return {"mode": "MOCK", "group_id": gid, "receipt": receipt["receipt"]}

    @app.post("/webhooks/catering")
    async def receive(request: Request):
        buf = bytearray()
        async for chunk in request.stream():
            if len(buf) + len(chunk) > 32768:
                raise HTTPException(413, "Oversize webhook")
            buf.extend(chunk)
        try:
            msg = str(UUID(request.headers["webhook-id"]))
            ts = int(request.headers["webhook-timestamp"])
            if abs(ts - time.time()) > 300:
                raise ValueError()
            signature = b"v1," + base64.b64encode(
                hmac.digest(key, f"{msg}.{ts}.".encode() + buf, "sha256")
            )
            if not any(
                hmac.compare_digest(signature, x.encode())
                for x in request.headers["webhook-signature"].split()
            ):
                raise ValueError()
        except (KeyError, ValueError):
            raise HTTPException(401, "Unverified webhook") from None
        try:
            body = json.loads(buf)
            if str(UUID(body["organization_id"])) != org:
                raise HTTPException(403, "Organization mismatch")
            if body["type"] == "webhook.ping":
                return {"mode": "MOCK", "result": "PING"}
            if (
                body["type"] != "food.group_submitted"
                or body["payload_version"] != 1
                or str(UUID(body["id"])) != msg
            ):
                raise HTTPException(422, "Unsupported event")
            gid = str(UUID(body["data"]["group_id"]))
            # Absent in events emitted before the field existed.
            currency = body["data"].get("currency")
        except (TypeError, ValueError, AttributeError, KeyError):
            raise HTTPException(422, "Malformed event") from None
        try:
            return await run_in_threadpool(dispatch, gid, currency)
        except (httpx.HTTPError, ValueError, KeyError, TypeError, csv.Error):
            # OfficeFlow owns retry/backoff and delivery history. Never return sensitive upstream bodies.
            raise HTTPException(
                503, "Catering synchronization did not complete"
            ) from None

    return app


def private_base(raw, hostname):
    url = urlsplit(raw)
    if (
        url.scheme != "http"
        or url.hostname not in ("127.0.0.1", "localhost", hostname)
        or url.username
        or url.password
        or url.query
        or url.fragment
    ):
        raise ValueError("Only the private demo service URL is supported")
    return raw.rstrip("/")


def factory():
    config = json.loads(
        Path(os.environ["CATERING_BRIDGE_CONFIG_FILE"]).read_text(encoding="utf-8")
    )

    def client(base, hostname, token):
        return httpx.Client(
            base_url=private_base(base, hostname),
            trust_env=False,
            timeout=5,
            headers={"Authorization": "Bearer " + token},
        )

    return build(
        config["organization_id"],
        config["webhook_secret"],
        client(config["officeflow_api"], "platform-api", config["officeflow_token"]),
        client(
            config["provider_url"], "catering-mock", config["provider_submit_token"]
        ),
    )
