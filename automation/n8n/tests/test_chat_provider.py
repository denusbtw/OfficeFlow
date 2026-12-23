"""Execute the actual event workflow Code nodes and real loopback provider HTTP routes."""

import base64
import json
import pathlib
import secrets
import sys
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager

import pytest
from test_workflows import BODY, EVENT_ID, ROOT, SECRET, _signed, code_of, load, run_js

sys.path.insert(0, str(ROOT / "providers"))
from chat_mock import ChatStore, Route, parse_routes, server  # noqa: E402

FLOW = load(ROOT / "workflows" / "event-announcement.json")
ORG = "c722fa96-06f6-46c2-91af-7bed58ee7df5"
PUBLIC = {
    "id": EVENT_ID,
    "visibility": "ORGANIZATION",
    "status": "SCHEDULED",
    "archived_at": None,
    "title": "Demo stand-up",
    "starts_at": "2099-03-10T08:00:00Z",
}
TYPES = ("published", "updated", "reminder", "cancelled")


def render(provider, kind, event=None):
    notice = {
        "type": "events.event_" + kind,
        "data": {"event_id": EVENT_ID},
        "webhook_id": "delivery-1",
    }
    return run_js(
        code_of(FLOW, "Render public chat message"),
        env={"OFFICEFLOW_CHAT_PROVIDER": provider, "OFFICEFLOW_TIMEZONE": "UTC"},
        nodes={"Verify signature": notice},
        input=[event or PUBLIC],
    )["out"][0]["json"]


def request(url, *, key=None, data=None, delivery=None, accept=None):
    headers = {}
    if key:
        headers["Authorization"] = "Bearer " + key
    if delivery:
        headers["X-OfficeFlow-Delivery"] = delivery
    if accept:
        headers["Accept"] = accept
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        url, headers=headers, data=None if data is None else json.dumps(data).encode()
    )
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


@contextmanager
def serve(path: pathlib.Path, routes):
    http = server(("127.0.0.1", 0), routes, ChatStore(path))
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{http.server_port}"
    finally:
        http.shutdown()
        thread.join(3)
        http.server_close()


@pytest.mark.parametrize("provider", ["SLACK", "TEAMS"])
@pytest.mark.parametrize("kind", TYPES)
def test_verified_envelope_is_formatted_for_registered_type(provider, kind):
    body = json.loads(BODY)
    body["type"] = "events.event_" + kind
    body["organization_id"] = ORG
    raw = json.dumps(body, separators=(",", ":")).encode()
    verify = run_js(
        code_of(FLOW, "Verify signature"),
        env={"OFFICEFLOW_EVENTS_WEBHOOK_SECRET": SECRET, "OFFICEFLOW_CHAT_ORG_ID": ORG},
        input=[{"headers": _signed(SECRET, raw)}],
        binary=base64.b64encode(raw).decode(),
    )
    assert verify["out"][0]["json"]["handled"] and verify["out"][0]["json"]["valid"]
    event = {**PUBLIC, "status": "CANCELLED" if kind == "cancelled" else "SCHEDULED"}
    out = render(provider, kind, event)
    assert out["deliver"] is True and out["delivery"] == "delivery-1"
    payload = out["payload"]
    text = (
        payload["text"]
        if provider == "SLACK"
        else payload["attachments"][0]["content"]["body"][0]["text"]
    )
    assert "Demo stand-up" in text and "2099-03-10" in text
    assert not any(k in json.dumps(payload) for k in ("email", "event_id", "organization_id"))


def test_workflow_skips_stale_or_nonpublic_events():
    for event, kind in (
        ({**PUBLIC, "visibility": "DEPARTMENT"}, "updated"),
        ({**PUBLIC, "status": "CANCELLED"}, "published"),
        ({**PUBLIC, "starts_at": "2000-01-01T00:00:00Z"}, "reminder"),
        ({**PUBLIC, "archived_at": "2026-01-01T00:00:00Z"}, "cancelled"),
    ):
        assert render("SLACK", kind, event) == {"deliver": False}


@pytest.mark.parametrize(("provider", "success"), [("slack", 200), ("teams", 202)])
def test_real_http_retry_persistence_isolation_and_idempotency(tmp_path, provider, success):
    route = Route(
        "Atlas DEMO",
        provider,
        "Corporate",
        secrets.token_urlsafe(32),
        secrets.token_urlsafe(32),
        fail_first=1,
    )
    other = Route(
        "Borealis DEMO", provider, "Corporate", secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    )
    db = tmp_path / "chat.sqlite3"
    payload = render(provider.upper(), "updated")["payload"]
    routes = [route, other]
    with serve(db, routes) as base:
        assert json.loads(request(f"{base}/healthz")[1]) == {"mode": "MOCK", "status": "ready"}
        url = f"{base}/{provider}/hooks/{route.key}"
        assert request(url, data=payload, delivery="a1")[0] == 503
        assert request(url, data=payload, delivery="a1")[0] == success
        assert request(url, data=payload, delivery="a1")[0] == success
        assert request(url, data={}, delivery="a2")[0] == 400
        assert request(f"{base}/{provider}/history")[0] == 401
        assert request(f"{base}/{provider}/history", key=route.key)[0] == 401
        otherhist = json.loads(request(f"{base}/{provider}/history", key=other.read_key)[1])
        assert otherhist["messages"] == []
    # A service restart retains receipt and delivery attempts.
    with serve(db, routes) as base:
        status, data = request(f"{base}/{provider}/history", key=route.read_key)
        assert status == 200
        hist = json.loads(data)
        assert hist["mode"] == "MOCK" and len(hist["messages"]) == 1
        assert [a["outcome"] for a in reversed(hist["attempts"])] == [
            "transient",
            "accepted",
            "duplicate",
        ]
        status, page = request(f"{base}/{provider}/history", key=route.read_key, accept="text/html")
        assert status == 200 and b"MOCK" in page and b"Demo stand-up" in page
        assert route.key.encode() not in page


def test_routes_reject_shared_keys():
    key = secrets.token_urlsafe(32)
    with pytest.raises(ValueError):
        parse_routes(
            json.dumps(
                [
                    {
                        "provider": "slack",
                        "tenant": t,
                        "key": key,
                        "read_key": secrets.token_urlsafe(32),
                        "channel": "chat",
                    }
                    for t in ("Atlas", "Borealis")
                ]
            )
        )
