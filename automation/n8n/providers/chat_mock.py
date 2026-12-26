"""Internal-only Teams Workflows / Slack incoming webhook simulator for local demos.

No outbound network calls. Each configured capability is bound to one synthetic
tenant, provider and destination. SQLite records accepted posts and bounded
attempt history; never secrets, request URLs, headers or rejected message bodies.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import html
import json
import os
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MAX_BODY = 28 * 1024
MAX_HISTORY = 100
KEY = re.compile(r"[A-Za-z0-9_-]{32,128}")
DELIVERY = re.compile(r"[A-Za-z0-9_-]{1,128}")


@dataclass(frozen=True)
class Route:
    tenant: str
    provider: str
    channel: str
    key: str
    read_key: str
    fail_first: int = 0


def parse_routes(raw: str) -> list[Route]:
    routes = [Route(**entry) for entry in json.loads(raw)]
    keys = [k for r in routes for k in (r.key, r.read_key)]
    if not routes or len(set(keys)) != len(keys) or not all(KEY.fullmatch(k) for k in keys):
        raise ValueError("At least one distinct private key per route is required")
    for route in routes:
        if route.provider not in ("slack", "teams") or not KEY.fullmatch(route.key):
            raise ValueError("Invalid provider or route key")
        if not route.tenant or not route.channel or not 0 <= route.fail_first <= 5:
            raise ValueError("Invalid tenant, channel or failure budget")
    return routes


def message_text(provider: str, body: dict) -> str:
    if not isinstance(body, dict):
        raise ValueError("Expected JSON object")
    if provider == "slack":
        if set(body) - {"text", "mrkdwn", "unfurl_links", "unfurl_media"}:
            raise ValueError("Unsupported Slack message fields")
        if any(not isinstance(body[k], bool) for k in set(body) - {"text"}):
            raise ValueError("Invalid Slack option")
        text = body.get("text")
    else:
        if set(body) != {"type", "attachments"} or body["type"] != "message":
            raise ValueError("Expected Teams message")
        try:
            (attachment,) = body["attachments"]
            card = attachment["content"]
            (block,) = card["body"]
            if (
                attachment["contentType"] != "application/vnd.microsoft.card.adaptive"
                or card["type"] != "AdaptiveCard"
                or card["version"] != "1.2"
                or block["type"] != "TextBlock"
                or block.get("wrap") is not True
            ):
                raise ValueError("Invalid Adaptive Card")
            text = block["text"]
        except (TypeError, KeyError, ValueError):
            raise ValueError("Invalid Adaptive Card") from None
    if not isinstance(text, str) or not text.strip() or len(text) > 3000:
        raise ValueError("Expected bounded nonempty message text")
    return text


class ChatStore:
    def __init__(self, path: Path):
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS posts(
                    tenant TEXT, provider TEXT, channel TEXT, delivery TEXT,
                    digest TEXT, text TEXT, at TEXT,
                    PRIMARY KEY(tenant, provider, channel, delivery));
                CREATE TABLE IF NOT EXISTS attempts(
                    id INTEGER PRIMARY KEY, tenant TEXT, provider TEXT, channel TEXT,
                    delivery TEXT, result INTEGER, outcome TEXT, at TEXT);
            """)

    def accept(self, route: Route, delivery: str, payload: dict) -> tuple[int, str]:
        text = message_text(route.provider, payload)
        key = (route.tenant, route.provider, route.channel, delivery)
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        now = datetime.now(UTC).isoformat()
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute(
                "SELECT digest FROM posts WHERE tenant=? AND provider=? "
                "AND channel=? AND delivery=?",
                key,
            ).fetchone()
            code = 200 if route.provider == "slack" else 202
            if prior:
                status, reason = (code, "duplicate") if prior[0] == digest else (409, "conflict")
            else:
                failures = db.execute(
                    "SELECT COUNT(*) FROM attempts WHERE tenant=? AND provider=? AND channel=? "
                    "AND delivery=? AND outcome='transient'",
                    key,
                ).fetchone()[0]
                if failures < route.fail_first:
                    status, reason = 503, "transient"
                else:
                    db.execute("INSERT INTO posts VALUES(?,?,?,?,?,?,?)", (*key, digest, text, now))
                    status, reason = code, "accepted"
            db.execute(
                "INSERT INTO attempts(tenant,provider,channel,delivery,result,outcome,at) "
                "VALUES(?,?,?,?,?,?,?)",
                (*key, status, reason, now),
            )
            return status, reason

    def history(self, route: Route) -> dict:
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            key = (route.tenant, route.provider, route.channel)
            scope = "WHERE tenant=? AND provider=? AND channel=?"
            messages = db.execute(
                f"SELECT delivery,text,at FROM posts {scope} ORDER BY at DESC LIMIT ?",  # noqa: S608
                (*key, MAX_HISTORY),
            ).fetchall()
            attempts = db.execute(
                f"SELECT delivery,result,outcome,at FROM attempts {scope} ORDER BY id DESC LIMIT ?",  # noqa: S608
                (*key, MAX_HISTORY),
            ).fetchall()
            return {
                "mode": "MOCK",
                "tenant": route.tenant,
                "provider": route.provider,
                "channel": route.channel,
                "messages": [dict(r) for r in messages],
                "attempts": [dict(r) for r in attempts],
            }


def history_html(data: dict) -> bytes:
    def esc(x):
        return html.escape(str(x), quote=True)

    rows = "".join(
        "<tr><td>" + esc(r["at"]) + "</td><td>" + esc(r["text"]) + "</td></tr>"
        for r in data["messages"]
    )
    events = "".join(
        "<tr><td>"
        + esc(r["at"])
        + "</td><td>"
        + esc(r["delivery"])
        + "</td><td>"
        + esc(r["result"])
        + "</td><td>"
        + esc(r["outcome"])
        + "</td></tr>"
        for r in data["attempts"]
    )
    return (
        "<!doctype html><meta charset=utf-8><title>OfficeFlow MOCK provider</title>"
        "<style>body{font:16px system-ui;max-width:980px;margin:3rem auto;color:#172b4d}"
        "table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:.65em;"
        "border-bottom:1px solid #ccd}small{color:#664a00}</style><main>"
        "<small>MOCK · Local demonstration only</small><h1>"
        + esc(data["provider"].title())
        + " incoming messages</h1><p>"
        + esc(data["tenant"])
        + " / "
        + esc(data["channel"])
        + "</p><h2>Accepted messages</h2><table><tr><th>UTC</th><th>Message</th></tr>"
        + rows
        + "</table><h2>Delivery history</h2><table><tr><th>UTC</th><th>Delivery</th>"
        "<th>HTTP</th><th>Result</th></tr>" + events + "</table></main>"
    ).encode()


def server(address: tuple[str, int], routes: list[Route], store: ChatStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass  # Never log the capability URL or request body.

        def respond(self, status: int, body: bytes, content_type="application/json"):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def route(self, provider: str, supplied: str, *, read: bool = False):
            if not KEY.fullmatch(supplied):
                return None
            return next(
                (
                    r
                    for r in routes
                    if r.provider == provider
                    and hmac.compare_digest(r.read_key if read else r.key, supplied)
                ),
                None,
            )

        def do_GET(self):  # noqa: N802
            if self.path == "/healthz":
                try:
                    with closing(sqlite3.connect(store.path)) as db:
                        db.execute("SELECT delivery FROM posts LIMIT 0").fetchall()
                    return self.respond(200, b'{"mode":"MOCK","status":"ready"}')
                except sqlite3.Error:
                    return self.respond(503, b'{"mode":"MOCK","status":"unavailable"}')
            match = re.fullmatch(r"/(slack|teams)/history", self.path)
            auth = self.headers.get("Authorization", "")
            current = (
                self.route(match[1], auth[7:], read=True)
                if match and auth.startswith("Bearer ")
                else None
            )
            if not current:
                return self.respond(401, b'{"error":"unauthorized"}')
            data = store.history(current)
            if self.headers.get("Accept", "").startswith("text/html"):
                return self.respond(200, history_html(data), "text/html; charset=utf-8")
            return self.respond(200, json.dumps(data).encode())

        def do_POST(self):  # noqa: N802
            match = re.fullmatch(r"/(slack|teams)/hooks/([A-Za-z0-9_-]{32,128})", self.path)
            current = self.route(match[1], match[2]) if match else None
            if not current:
                return self.respond(401, b'{"error":"unauthorized"}')
            if self.headers.get_content_type() != "application/json":
                return self.respond(415, b'{"error":"invalid_media_type"}')
            try:
                size = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return self.respond(400, b'{"error":"invalid_length"}')
            if not 0 < size <= MAX_BODY:
                return self.respond(413, b'{"error":"size_limit"}')
            delivery = self.headers.get("X-OfficeFlow-Delivery", "")
            if not DELIVERY.fullmatch(delivery):
                return self.respond(400, b'{"error":"delivery_id_required"}')
            try:
                payload = json.loads(self.rfile.read(size))
                status, outcome = store.accept(current, delivery, payload)
            except (ValueError, UnicodeError):
                return self.respond(400, b'{"error":"invalid_payload"}')
            if status == 200:
                return self.respond(status, b"ok", "text/plain")
            return self.respond(status, json.dumps({"outcome": outcome, "mode": "MOCK"}).encode())

    return ThreadingHTTPServer(address, Handler)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=9918)
    parser.add_argument("--host", choices=("127.0.0.1", "internal-container"), default="127.0.0.1")
    parser.add_argument("--db", type=Path, required=True)
    args = parser.parse_args()
    bind = "0.0.0.0" if args.host == "internal-container" else args.host  # noqa: S104
    route_file = os.environ.get("OFFICEFLOW_CHAT_MOCK_ROUTES_FILE")
    raw_routes = (
        Path(route_file).read_text(encoding="utf8")
        if route_file
        else os.environ["OFFICEFLOW_CHAT_MOCK_ROUTES"]
    )
    app = server(
        (bind, args.port),
        parse_routes(raw_routes),
        ChatStore(args.db),
    )
    app.serve_forever()
