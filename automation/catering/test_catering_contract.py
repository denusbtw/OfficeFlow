"""Fast portable contract checks; do not need Postgres or network access."""

import base64
import json
import secrets
import time
from uuid import uuid4

import httpx
import pytest
from catering_bridge import build as bridge
from catering_bridge import csv_order, private_base
from catering_mock import build
from fastapi.testclient import TestClient
from pydantic import ValidationError


def export():
    return (
        "vendor,Демо-кафе\nsession,Внутрішня подія\ndelivery_at,\n\n"
        "item,quantity,unit_price_minor,total_minor,notes\nСалат,3,7500,22500,Внутрішня примітка\n"
        "subtotal,,,22500\ndelivery_fee,,,1200\ntotal,,,23700\n"
    )


def credentials():
    return {role: secrets.token_urlsafe(32) for role in ("operator", "submit")}


def test_csv_allowlist_and_exact_minor_units():
    gid = uuid4()
    order = csv_order(gid, "UAH", export())
    assert order.total_minor == 23700 and order.items[0].name == "Салат"
    assert "Внутрішн" not in order.model_dump_json()
    for malformed in (
        export().replace("23700", "23701"),
        export().replace("22500,Внутрішня", "22501,Внутрішня"),
        export().replace("quantity", "weight"),
        export().replace("7500", "75.0"),
    ):
        with pytest.raises((ValidationError, ValueError)):
            csv_order(gid, "UAH", malformed)


def test_contract_conflict_and_status_guards(tmp_path):
    org, gid, keys = str(uuid4()), str(uuid4()), credentials()
    auth = {"Authorization": "Bearer " + keys["submit"], "Idempotency-Key": gid}
    op = {"Authorization": "Bearer " + keys["operator"]}
    url = f"/v1/organizations/{org}/orders"
    with TestClient(build(tmp_path / "vendor.sqlite", {org: keys})) as c:
        body = csv_order(gid, "UAH", export()).model_dump(mode="json")
        assert c.post(url, json=body).status_code == 403
        assert c.post(url, json=body, headers=auth).status_code == 201
        assert c.post(url, json=body, headers=auth).status_code == 200
        assert (
            c.post(url, json={**body, "vendor": "Other demo"}, headers=auth).status_code
            == 409
        )
        assert (
            c.post(url, json={**body, "total_minor": 1}, headers=auth).status_code
            == 422
        )
        assert (
            c.post(
                url + f"/{gid}/status", headers=op, json={"status": "DELIVERED"}
            ).status_code
            == 409
        )
        for _ in range(2):
            assert (
                c.post(
                    url + f"/{gid}/status", headers=op, json={"status": "CANCELLED"}
                ).status_code
                == 200
            )
        assert [
            v["result"]
            for v in c.get(url + f"/{gid}/history", headers=op).json()["history"]
        ] == ["ACCEPTED", "DUPLICATE", "CONFLICT", "CANCELLED"]


def test_only_authenticated_signed_tenant_events_are_accepted():
    import hmac

    org, gid, key = str(uuid4()), str(uuid4()), secrets.token_bytes(32)

    def no_calls(request):
        pytest.fail("Nonmatching events must not reach business APIs")

    def client():
        return httpx.Client(
            base_url="http://127.0.0.1", transport=httpx.MockTransport(no_calls)
        )

    with TestClient(
        bridge(org, "whsec_" + base64.b64encode(key).decode(), client(), client())
    ) as receiver:

        def send(target, ev_type, ts, secret):
            msg = str(uuid4())
            raw = json.dumps(
                {
                    "id": msg,
                    "organization_id": target,
                    "type": ev_type,
                    "data": {"group_id": gid},
                    "payload_version": 1,
                }
            ).encode()
            sig = base64.b64encode(
                hmac.digest(secret, f"{msg}.{ts}.".encode() + raw, "sha256")
            ).decode()
            return receiver.post(
                "/webhooks/catering",
                content=raw,
                headers={
                    "webhook-id": msg,
                    "webhook-timestamp": str(ts),
                    "webhook-signature": "v1," + sig,
                },
            )

        ts = int(time.time())
        assert send(org, "webhook.ping", ts, key).json() == {
            "mode": "MOCK",
            "result": "PING",
        }
        assert send(org, "webhook.ping", ts - 600, key).status_code == 401
        assert send(org, "webhook.ping", ts, secrets.token_bytes(32)).status_code == 401
        assert send(str(uuid4()), "food.group_submitted", ts, key).status_code == 403
        assert send(org, "food.other", ts, key).status_code == 422


def test_the_order_is_placed_in_the_currency_of_the_session(tmp_path):
    import hmac

    org, key, keys = str(uuid4()), secrets.token_bytes(32), credentials()

    def platform(request):
        if request.url.path == "/organizations/current":
            return httpx.Response(200, json={"id": org, "currency": "EUR"})
        return httpx.Response(200, text=export(), headers={"content-type": "text/csv"})

    with TestClient(build(tmp_path / "vendor.sqlite", {org: keys})) as vendor:
        vendor.headers["Authorization"] = "Bearer " + keys["submit"]
        api = httpx.Client(
            base_url="http://127.0.0.1", transport=httpx.MockTransport(platform)
        )
        secret = "whsec_" + base64.b64encode(key).decode()
        with TestClient(bridge(org, secret, api, vendor)) as receiver:
            for data, expected in (({"currency": "UAH"}, "UAH"), ({}, "EUR")):
                msg, gid, ts = str(uuid4()), str(uuid4()), int(time.time())
                raw = json.dumps(
                    {
                        "id": msg,
                        "organization_id": org,
                        "type": "food.group_submitted",
                        "data": {"group_id": gid, **data},
                        "payload_version": 1,
                    }
                ).encode()
                sig = hmac.digest(key, f"{msg}.{ts}.".encode() + raw, "sha256")
                headers = {
                    "webhook-id": msg,
                    "webhook-timestamp": str(ts),
                    "webhook-signature": "v1," + base64.b64encode(sig).decode(),
                }
                r = receiver.post("/webhooks/catering", content=raw, headers=headers)
                assert r.status_code == 200, r.text
                read = {"Authorization": "Bearer " + keys["operator"]}
                order = vendor.get(
                    f"/v1/organizations/{org}/orders/{gid}", headers=read
                ).json()["order"]
                assert order["currency"] == expected


def test_private_endpoints_and_distinct_keys(tmp_path):
    with pytest.raises(ValueError):
        private_base("https://api.example.com", "catering-mock")
    with pytest.raises(ValueError):
        private_base("http://user:pwd@localhost", "catering-mock")
    assert (
        private_base("http://platform-api:8000/api/v1/", "platform-api")
        == "http://platform-api:8000/api/v1"
    )
    same = secrets.token_urlsafe(32)
    with pytest.raises(ValueError):
        build(tmp_path / "bad.sqlite", {uuid4(): {"operator": same, "submit": same}})
