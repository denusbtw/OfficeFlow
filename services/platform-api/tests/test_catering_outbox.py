"""Synthetic order -> normal Food API -> PostgreSQL outbox -> signed real HTTP -> private MOCK."""

import secrets
import socket
import sys
import threading
import time
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import uvicorn
from fastapi.testclient import TestClient

from app.core import webhooks
from app.core.config import get_settings
from app.core.db import session_factory
from tests.conftest import drain
from tests.test_food import _session
from tests.test_food import food as food

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "automation" / "catering"))
import catering_bridge
import catering_mock


@contextmanager
def listener():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        yield s, f"http://127.0.0.1:{s.getsockname()[1]}"


@contextmanager
def serving(app, sock):
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        for _ in range(200):
            if server.started:
                break
            time.sleep(0.025)
        assert server.started
        yield
    finally:
        server.should_exit = True
        thread.join(10)
        assert not thread.is_alive()


def ok(r):
    assert r.status_code in {200, 201, 204}, (r.status_code, r.text[:200])
    return r.json() if r.content else None


def test_food_order_to_mock_vendor_after_outbox_retry(request, tmp_path, monkeypatch):
    food = request.getfixturevalue("food")
    admin, office, user = food["admin"], food["om"], food["users"][0]
    org, other = admin.org, str(uuid4())
    keys = {
        x: {role: secrets.token_urlsafe(32) for role in ("operator", "submit")}
        for x in (org, other)
    }

    def auth(token):
        return {"Authorization": "Bearer " + token}

    read, operate = auth(keys[org]["submit"]), auth(keys[org]["operator"])
    store = tmp_path / "catering.sqlite"
    with ExitStack() as stack:
        db_api, url_api = stack.enter_context(listener())
        vendor, url_vendor = stack.enter_context(listener())
        bridge, url_bridge = stack.enter_context(listener())
        monkeypatch.setenv(
            "OFFICEFLOW_WEBHOOK_INTERNAL_TARGETS", url_bridge.removeprefix("http://")
        )
        get_settings.cache_clear()
        stack.callback(get_settings.cache_clear)
        stack.enter_context(serving(admin.app, db_api))
        stack.enter_context(serving(catering_mock.build(store, keys), vendor))
        token = ok(
            admin.post(
                "api-tokens",
                {"name": "Synthetic catering CSV reader", "scopes": ["food.manage_session"]},
            )
        )["token"]
        sub = ok(
            admin.post(
                "webhooks",
                {"url": url_bridge + "/webhooks/catering", "event_types": ["food.group_submitted"]},
            )
        )
        app = catering_bridge.build(
            org,
            sub["secret"],
            httpx.Client(base_url=url_api + "/api/v1", headers=auth(token), trust_env=False),
            httpx.Client(base_url=url_vendor, headers=read, trust_env=False),
        )
        stack.enter_context(serving(app, bridge))
        sid = _session(
            office,
            food,
            vendor_ids=[food["sushi"]["id"]],
            vendor_policy="SINGLE",
            funding="EMPLOYEE",
        )["id"]
        ok(
            user.put(
                f"food/sessions/{sid}/my-order",
                {
                    "lines": [
                        {
                            "menu_item_id": food["items"]["Set"],
                            "quantity": 2,
                            "note": "private synthetic instruction",
                        }
                    ]
                },
            )
        )
        ok(office.post(f"food/sessions/{sid}/close"))
        assert ok(office.post(f"food/sessions/{sid}/finalize"))["status"] == "READY_FOR_SUBMISSION"
        gid = ok(office.get(f"food/sessions/{sid}/summary"))["groups"][0]["id"]
        target = f"{url_vendor}/v1/organizations/{org}/orders/{gid}"
        with httpx.Client(trust_env=False, timeout=10) as network:
            ok(network.post(target + "/simulate-unavailable-once", headers=operate))
            ok(office.post(f"food/groups/{gid}/submit"))
            drain()
            assert webhooks.send_due(session_factory())["retried"] == 1
            assert (
                ok(network.get(target + "/history", headers=read))["history"][0]["result"]
                == "SIMULATED_UNAVAILABLE"
            )
            assert (
                webhooks.send_due(session_factory(), now=datetime.now(UTC) + timedelta(seconds=90))[
                    "delivered"
                ]
                == 1
            )
            receipts = ok(admin.get(f"webhooks/{sub['id']}/deliveries"))["items"]
            assert [(r["status"], r["attempts"]) for r in receipts] == [("DELIVERED", 2)]
            snap = ok(network.get(target, headers=read))
            assert snap["mode"] == "MOCK" and snap["status"] == "ACCEPTED"
            order = snap["order"]
            assert (order["currency"], order["total_minor"], order["vendor"]) == (
                "UAH",
                90000,
                "Sushi",
            )
            assert order["items"] == [
                dict(name="Set", quantity=2, unit_price_minor=45000, total_minor=90000)
            ]
            assert "private synthetic" not in str(snap)
            assert str(user.user_id) not in str(snap)
            dupe = network.post(
                target.rsplit("/", 1)[0], headers={**read, "Idempotency-Key": gid}, json=order
            )
            assert dupe.status_code == 200 and dupe.json()["receipt"] == snap["receipt"]
            assert (
                network.post(
                    target + "/status", headers=read, json={"status": "PREPARING"}
                ).status_code
                == 403
            )
            for status in ("PREPARING", "DISPATCHED", "DELIVERED", "DELIVERED"):
                assert (
                    ok(network.post(target + "/status", headers=operate, json={"status": status}))[
                        "status"
                    ]
                    == status
                )
            assert [
                x["result"] for x in ok(network.get(target + "/history", headers=read))["history"]
            ] == [
                "SIMULATED_UNAVAILABLE",
                "ACCEPTED",
                "DUPLICATE",
                "PREPARING",
                "DISPATCHED",
                "DELIVERED",
            ]
            other_target = f"{url_vendor}/v1/organizations/{other}/orders/{gid}"
            assert network.get(other_target, headers=read).status_code == 403
            assert network.get(other_target, headers=auth(keys[other]["submit"])).status_code == 404
        # Local simulation is never represented to OfficeFlow as a real delivery or payment.
        assert ok(office.get(f"food/sessions/{sid}/summary"))["groups"][0]["status"] == "SUBMITTED"
    with TestClient(catering_mock.build(store, keys)) as reopened:
        assert (
            ok(reopened.get(f"/v1/organizations/{org}/orders/{gid}", headers=read))["status"]
            == "DELIVERED"
        )
