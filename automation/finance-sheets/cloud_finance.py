"""Explicit opt-in, tenant-bound Google Sheets / Excel Online workbook replica.

The deployed local MOCK factories and providers are unchanged. No append API,
user-supplied cloud host, background login, or implicit credential discovery.
"""

import hmac
import json
import os
import re
import sqlite3
import threading
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote
from uuid import UUID, uuid4

import httpx
from bridge import Adapter, build
from fastapi import Header, HTTPException
from workbook import Batch, Row

CAP = 500
TAB = "OfficeFlowFinance"
MARK = "OfficeFlow Finance v1"
HEADER = [
    "record_type",
    "source_id",
    "status",
    "currency",
    "amount_minor",
    "business_date_YYYYMMDD",
]
SHEETS = "google-sheets"
EXCEL = "excel-online"


def private_path(value, existing=True):
    path = Path(value)
    if not path.is_absolute() or path.is_symlink():
        raise ValueError("Expected an absolute private path")
    path = path.resolve(strict=existing)
    if any((p / ".git").exists() for p in [path.parent, *path.parents]):
        raise ValueError("Keep secrets and history outside Git")
    if existing and (not path.is_file() or path.stat().st_size > 65536):
        raise ValueError("Expected a small private file")
    if os.name != "nt":
        inspect = path if path.exists() else path.parent
        if inspect.stat().st_mode & 0o077:
            raise ValueError("Require owner-only private file/directory")
    return path


def file_json(path):
    return json.loads(private_path(path).read_text(encoding="utf-8"))


def resource_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_!-]{10,160}", value):
        raise ValueError("Expected a dedicated workbook ID, not a URL")
    return value


def cell_row(r):
    return [
        r.sheet,
        str(r.source_id),
        r.status,
        r.currency,
        r.amount_minor,
        int(r.business_date.strftime("%Y%m%d")),
    ]


def blank(cells):
    return all(c in ("", None) for c in cells)


def grid(values):
    """The provider's rows padded to six cells, without the empty rows at the end."""
    if not isinstance(values, list) or len(values) > CAP + 2:
        raise ValueError("Oversized or missing managed grid")
    rows = []
    for row in values:
        if not isinstance(row, list) or len(row) > len(HEADER):
            raise ValueError("Malformed provider row")
        rows.append([*row, *([""] * (len(HEADER) - len(row)))])
    while rows and blank(rows[-1]):
        rows.pop()
    return rows


def integral(value):
    # Both APIs return JSON numbers; preserve exact integral values only.
    return int(value) if type(value) is float and value.is_integer() else value


def owned_key(cells):
    """The identity of a row this adapter wrote; anything else in the block is refused."""
    typ, rid, status, currency, amount, day = cells
    amount, day = integral(amount), integral(day)
    if type(day) is not int or not 10000101 <= day <= 99991231:
        raise ValueError("Unexpected managed date")
    r = Row(
        sheet=typ,
        source_id=rid,
        status=status,
        currency=currency,
        amount_minor=amount,
        business_date=datetime.strptime(str(day), "%Y%m%d").date(),
    )
    if cell_row(r) != [typ, rid, status, currency, amount, day]:
        raise ValueError("Foreign cell data in owned block")
    return r.sheet, str(r.source_id)


def normalized(values, org):
    rows = grid(values)
    if not rows or rows[0][:2] != [MARK, org] or not blank(rows[0][2:]):
        raise ValueError("Target workbook lacks the exact tenant marker")
    if len(rows) == 1:
        return None  # fresh operator-marked target; remainder of bounded range empty
    if rows[1] != HEADER:
        raise ValueError("Refusing to replace unknown cells")
    keys = [owned_key(row) for row in rows[2:]]
    if len(set(keys)) != len(keys):
        raise ValueError("Duplicate identities already present; review cloud edits")
    return rows[2:]


class CloudWorkbook:
    def __init__(self, provider, target, org, credential, history, transport=None):
        if provider not in (SHEETS, EXCEL):
            raise ValueError("Unsupported spreadsheet provider")
        self.provider, self.target, self.org = (
            provider,
            resource_id(target),
            str(UUID(str(org))),
        )
        self.credential, self.history = credential, Path(history)
        self.http = httpx.Client(
            timeout=15, follow_redirects=False, trust_env=False, transport=transport
        )
        with closing(sqlite3.connect(self.history)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS attempts (id INTEGER PRIMARY KEY, org TEXT, provider TEXT, target TEXT, op TEXT, state TEXT, n INTEGER, at TEXT)"
            )

    def close(self):
        self.http.close()

    def record(self, op, state, n):
        with closing(sqlite3.connect(self.history)) as db, db:
            db.execute(
                "INSERT INTO attempts(org,provider,target,op,state,n,at) VALUES (?,?,?,?,?,?,?)",
                (
                    self.org,
                    self.provider,
                    self.target,
                    str(op),
                    state,
                    n,
                    datetime.now(UTC).isoformat(),
                ),
            )
            db.execute(
                "DELETE FROM attempts WHERE org=? AND provider=? AND target=? AND id NOT IN (SELECT id FROM attempts WHERE org=? AND provider=? AND target=? ORDER BY id DESC LIMIT 200)",
                (self.org, self.provider, self.target) * 2,
            )

    def status(self):
        with closing(sqlite3.connect(self.history)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                "SELECT op,state,n,at FROM attempts WHERE org=? AND provider=? AND target=? ORDER BY id DESC LIMIT 200",
                (self.org, self.provider, self.target),
            ).fetchall()
        last = next(
            (
                r["at"]
                for r in rows
                if r["state"] in ("APPLIED_VERIFIED", "UNCHANGED_VERIFIED")
            ),
            None,
        )
        return {
            "provider": self.provider,
            "configured_mode": "LIVE",
            "last_verified_at": last,
            "history": [dict(r) for r in rows[:20]],
        }

    def call(self, method, address, body=None):
        if self.provider == SHEETS:
            url = f"https://sheets.googleapis.com/v4/spreadsheets/{self.target}/values/{quote(TAB + '!' + address, safe='')}"
            query = (
                {"valueInputOption": "RAW"}
                if method == "PUT"
                else {"valueRenderOption": "FORMULA", "majorDimension": "ROWS"}
            )
        else:
            url = f"https://graph.microsoft.com/v1.0/me/drive/items/{self.target}/workbook/worksheets/{TAB}/range(address='{address}')"
            query = {"$select": "values,formulas"} if method == "GET" else {}
        secret = self.credential()
        if not isinstance(secret, str) or not re.fullmatch(
            r"[A-Za-z0-9._~+/-]+={0,2}", secret
        ):
            raise ValueError("Invalid provider credential")
        with self.http.stream(
            method,
            url,
            params=query,
            headers={"Authorization": "Bearer " + secret},
            **({"json": body} if body is not None else {}),
        ) as r:
            r.raise_for_status()
            buf = bytearray()
            for chunk in r.iter_bytes(chunk_size=16384):
                buf.extend(chunk)
                if len(buf) > 2_000_000:
                    raise ValueError("Cloud response exceeds bound")
            if method == "GET":
                data = json.loads(buf)
                if not isinstance(data, dict):
                    raise ValueError("Unexpected cloud response")
                if self.provider == EXCEL and any(
                    isinstance(c, str) and c.startswith("=")
                    for row in data.get("formulas", [])
                    for c in row
                ):
                    raise ValueError("Refusing to replace formulas")
                return normalized(data.get("values"), self.org)
        return None

    def sync(self, op, rows):
        if len(rows) > CAP:
            raise ValueError("Configured live export cap exceeded")
        desired = sorted([cell_row(r) for r in rows], key=lambda v: (v[0], v[1]))
        if len({(v[0], v[1]) for v in desired}) != len(desired):
            raise ValueError("Duplicate source key")
        address = f"A1:F{CAP + 2}"
        try:
            before = self.call("GET", address)
            if before == desired:
                state = "UNCHANGED_VERIFIED"
            else:
                # Replace only the extent of existing/new data in the reserved region.
                size = max(len(before or []), len(desired))
                matrix = [
                    HEADER,
                    *desired,
                    *([[""] * len(HEADER)] * (size - len(desired))),
                ]
                self.call(
                    "PUT" if self.provider == SHEETS else "PATCH",
                    f"A2:F{size + 2}",
                    {"values": matrix},
                )
                if self.call("GET", address) != desired:
                    raise ValueError("Readback differs")
                state = "APPLIED_VERIFIED"
        except (ValueError, TypeError, KeyError, httpx.HTTPError):
            self.record(op, "FAILED_UNVERIFIED", None)
            raise
        self.record(op, state, len(desired))
        return {
            "mode": "LIVE",
            "provider": self.provider,
            "result": state,
            "row_count": len(desired),
        }


class CloudBridge(Adapter):
    def __init__(self, org, api, provider):
        super().__init__(org, api, provider)
        self.originating = threading.local()

    def get(self, path, **params):
        # Reuse the finance domain projection, but cap private reads as well as cloud writes.
        with self.api.stream(
            "GET", path, params=params, headers={"X-Organization-Id": self.org}
        ) as resp:
            resp.raise_for_status()
            buf = bytearray()
            for chunk in resp.iter_bytes(chunk_size=16384):
                buf.extend(chunk)
                if len(buf) > 1_500_000:
                    raise ValueError("OfficeFlow response exceeds bound")
        data = json.loads(buf)
        if isinstance(data, list):
            count = len(data)
        elif isinstance(data, dict) and "items" in data:
            if (
                not isinstance(data["items"], list)
                or type(data.get("total")) is not int
                or not 0 <= data["total"] <= CAP
            ):
                raise ValueError("OfficeFlow page exceeds live adapter cap")
            count = len(data["items"])
        else:
            count = 0
        self.originating.scanned += count
        if self.originating.scanned > CAP:
            raise ValueError("OfficeFlow source exceeds live adapter cap")
        return data

    def reconcile(self):
        self.originating.scanned = 0
        self.originating.at_cloud = False
        op = getattr(self.originating, "op", uuid4())
        self.originating.op = op
        try:
            if str(UUID(self.get("/organizations/current")["id"])) != self.org:
                raise ValueError("OfficeFlow organization mismatch")
            return super().reconcile()
        except (ValueError, TypeError, KeyError, httpx.HTTPError):
            if not self.originating.at_cloud:
                self.provider.record(op, "SOURCE_FAILED", None)
            raise
        finally:
            del self.originating.op, self.originating.scanned, self.originating.at_cloud

    def approval(self, op, request_id):
        self.originating.op = op
        return self.reconcile()

    def write(self, op, rows, replace):
        if not replace:
            raise ValueError("Full snapshots only")
        batch = Batch(
            operation_id=self.originating.op, rows=rows, replace_snapshot=True
        )
        self.originating.at_cloud = True
        return self.provider.sync(batch.operation_id, batch.rows)


def factory():
    if os.environ.get("OFFICEFLOW_CLOUD_FINANCE_ENABLE") != "LIVE":
        raise ValueError("Cloud finance is disabled")
    cfg = file_json(os.environ["OFFICEFLOW_CLOUD_FINANCE_CONFIG"])
    provider, org, target = (
        cfg["provider"],
        str(UUID(cfg["organization_id"])),
        resource_id(cfg["workbook_id"]),
    )
    token_path = private_path(cfg["access_token_file"])

    def token():
        f = file_json(token_path)
        expiry = datetime.fromisoformat(f["expires_at"])
        if (
            (f["provider"], f["organization_id"], f["workbook_id"])
            != (provider, org, target)
            or expiry.tzinfo is None
            or (expiry - datetime.now(UTC)).total_seconds() < 30
        ):
            raise ValueError("Renew the scoped provider credential")
        return f["access_token"]

    dst = CloudWorkbook(
        provider, target, org, token, private_path(cfg["history_db"], existing=False)
    )
    # A newly created SQLite file must be private even when the ambient umask is permissive.
    if os.name != "nt":
        os.chmod(dst.history, 0o600)
    api = httpx.Client(
        base_url="http://platform-api:8000/api/v1",
        headers={"Authorization": "Bearer " + cfg["officeflow_token"]},
        timeout=7,
        trust_env=False,
        follow_redirects=False,
    )
    app = build(
        CloudBridge(org, api, dst), cfg["webhook_secret"], cfg["operator_token"]
    )

    @app.get("/status")
    def status(authorization: str = Header(default="")):
        if not hmac.compare_digest(
            authorization.encode(), ("Bearer " + cfg["operator_token"]).encode()
        ):
            raise HTTPException(403, "Operator authorization required")
        return dst.status()

    return app
