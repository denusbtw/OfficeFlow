"""Mock services for running the workflows in a real n8n (e2e.sh).

Serves on 127.0.0.1:$MOCK_PORT (default 9920):
- GET  /api/v1/events/<id>        -> a fixed organization-wide event (needs Bearer token)
- GET  /api/v1/food/groups/<id>/export.csv -> CSV
- POST /chat                      -> records the chat message
- GET  /_received                 -> everything recorded, as JSON
"""

import json
import os
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

TOKEN = os.environ.get("MOCK_TOKEN", "oft_e2e")
received: list[dict] = []


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body=b"", ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path == "/_received":
            return self._send(200, json.dumps(received).encode())
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            received.append({"unauthorized": self.path})
            return self._send(401, b'{"error":{"code":"unauthenticated"}}')
        received.append({"api": self.path})
        route = self.path.split("?")[0]
        now = datetime.now(UTC)
        if route == "/api/v1/finance/requests":
            row = {"id": "req1", "submitted_at": (now - timedelta(days=2)).isoformat()}
            return self._send(200, json.dumps({"items": [row], "total": 1}).encode())
        if route == "/api/v1/food/sessions":
            row = {
                "id": "lunch1",
                "title": "Probe lunch",
                "status": "OPEN",
                "audience": "ORGANIZATION",
                "deadline_at": (now + timedelta(minutes=30)).isoformat(),
            }
            return self._send(200, json.dumps([row]).encode())
        if route == "/api/v1/webhooks":
            return self._send(200, b'[{"id":"hook1","active":true}]')
        if route in (
            "/api/v1/outbox/deliveries",
            "/api/v1/calendar-sync-issues",
            "/api/v1/webhooks/hook1/deliveries",
        ):
            return self._send(200, b'{"total":1,"items":[{"event_type":"probe"}]}')
        if self.path.startswith("/api/v1/events/"):
            ev = {
                "id": self.path.rsplit("/", 1)[1],
                "title": "Summer party",
                "visibility": "ORGANIZATION",
                "status": "SCHEDULED",
                "starts_at": "2026-07-01T15:00:00+00:00",
            }
            return self._send(200, json.dumps(ev).encode())
        if self.path.endswith("/export.csv"):
            return self._send(200, b"vendor,Pizzeria\nitem,qty\nMargherita,3\n", "text/csv")
        return self._send(404, b"{}")

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n)
        if self.path == "/chat":
            received.append({"chat": json.loads(body)})
            return self._send(200, b"ok", "text/plain")
        return self._send(404, b"{}")

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    host = os.environ.get("MOCK_HOST", "127.0.0.1")
    HTTPServer((host, int(os.environ.get("MOCK_PORT", "9920"))), Handler).serve_forever()
