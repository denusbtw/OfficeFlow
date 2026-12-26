"""Outbound webhooks (ADR-0010). HTTP is a MockTransport; DNS is patched."""

import base64
import hashlib
import hmac
import json
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from app.core import db as dbmod
from app.core import webhooks
from app.core.models import IdempotencyRecord, UserSession
from app.core.outbox import OutboxDelivery
from app.core.scheduler import run_due
from tests.conftest import add_member, create_org, drain, future, iso, signup_login, template_id

URL = "https://hooks.example.com/officeflow"
PUBLIC_IP = "93.184.216.34"


@pytest.fixture(autouse=True)
def net(monkeypatch, app):
    """Every host resolves to a public address unless a test says otherwise;
    every request is recorded and answered by `respond`."""
    state = {"ip": PUBLIC_IP, "requests": [], "status": 200}
    monkeypatch.setattr(webhooks, "_resolve", lambda host: [state["ip"]])

    def handler(request: httpx.Request) -> httpx.Response:
        state["requests"].append(request)
        return httpx.Response(state["status"])

    monkeypatch.setattr(webhooks, "_transport", httpx.MockTransport(handler))
    return state


def _sf():
    dbmod.get_engine()
    return dbmod._SessionLocal


def _create(api, url=URL, types=("events.event_published",)):
    return api.post("webhooks", {"url": url, "event_types": list(types)})


def _publish(api):
    ev = api.post(
        "events",
        {
            "title": "Town hall",
            "template_id": template_id(api, "training"),
            "starts_at": iso(future(48)),
        },
    ).json()
    assert api.post(f"events/{ev['id']}/publish").status_code == 200
    return ev["id"]


def _verify(secret: str, req: httpx.Request) -> list[bool]:
    key = base64.b64decode(secret.removeprefix("whsec_"))
    content = (
        f"{req.headers['webhook-id']}.{req.headers['webhook-timestamp']}.".encode() + req.content
    )
    expected = base64.b64encode(hmac.new(key, content, hashlib.sha256).digest()).decode()
    return [s.split(",", 1)[1] == expected for s in req.headers["webhook-signature"].split()]


def test_crud_secret_shown_once_and_permissions(admin):
    r = _create(admin)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["secret"].startswith("whsec_") and body["secret_hint"] == body["secret"][-4:]
    sid = body["id"]
    got = admin.get(f"webhooks/{sid}").json()
    assert "secret" not in got and got["event_types"] == ["events.event_published"]
    r = admin.patch(f"webhooks/{sid}", {"active": False, "description": "n8n"})
    assert r.status_code == 200 and r.json()["active"] is False
    assert "events.event_reminder" in admin.get("webhooks/event-types").json()

    emp = add_member(admin)
    assert emp.get("webhooks").status_code == 403
    assert _create(emp).status_code == 403

    other = signup_login(admin.app)
    create_org(other)
    assert other.get(f"webhooks/{sid}").status_code == 404
    assert other.request("DELETE", f"webhooks/{sid}").status_code == 404
    assert admin.request("DELETE", f"webhooks/{sid}").status_code == 204
    assert admin.get(f"webhooks/{sid}").status_code == 404


@pytest.mark.parametrize(
    "url,ip,code",
    [
        ("http://hooks.example.com/x", PUBLIC_IP, "webhook_url_scheme"),
        ("https://user:pw@hooks.example.com/x", PUBLIC_IP, "webhook_url_invalid"),
        (URL, "127.0.0.1", "webhook_url_forbidden"),
        (URL, "10.1.2.3", "webhook_url_forbidden"),
        (URL, "169.254.169.254", "webhook_url_forbidden"),  # cloud metadata
        (URL, "::1", "webhook_url_forbidden"),
        (URL, "fd00::1", "webhook_url_forbidden"),
    ],
)
def test_ssrf_guard(admin, net, url, ip, code):
    net["ip"] = ip
    r = _create(admin, url=url)
    assert r.status_code == 422 and r.json()["error"]["code"] == code, r.text


def test_validation_and_limit(admin):
    r = _create(admin, types=["no.such_event"])
    assert r.status_code == 422
    for _ in range(webhooks.MAX_SUBSCRIPTIONS_PER_ORG):
        assert _create(admin).status_code == 201
    r = _create(admin)
    assert r.status_code == 409 and r.json()["error"]["code"] == "webhook_limit"


def test_no_fanout_delivery_without_subscription(admin):
    _publish(admin)
    with _sf()() as db:
        consumers = set(db.scalars(select(OutboxDelivery.consumer)))
    assert consumers == {"notifications.in_app"}


def test_end_to_end_signed_delivery_and_tenant_scope(admin, net):
    secret = _create(admin).json()["secret"]
    other = signup_login(admin.app)
    create_org(other)
    _publish(other)  # another tenant's event: must not reach admin's endpoint
    eid = _publish(admin)
    ev2 = admin.post(
        "events",
        {"title": "x", "template_id": template_id(admin, "training"), "starts_at": iso(future(50))},
    ).json()
    admin.post(f"events/{ev2['id']}/publish")
    admin.post(f"events/{ev2['id']}/cancel")  # not subscribed to cancellations
    drain()
    stats = webhooks.send_due(_sf())
    assert stats == {"delivered": 2, "retried": 0, "dead": 0}
    reqs = net["requests"]
    assert len(reqs) == 2
    bodies = [json.loads(r.content) for r in reqs]
    assert {b["type"] for b in bodies} == {"events.event_published"}
    assert {b["organization_id"] for b in bodies} == {admin.org}
    assert eid in {b["data"]["event_id"] for b in bodies}
    for r in reqs:
        assert r.headers["webhook-id"] == json.loads(r.content)["id"]
        assert _verify(secret, r) == [True]
    # Replaying the outbox fan-out does not duplicate webhook deliveries.
    with _sf()() as db:
        for d in db.scalars(
            select(OutboxDelivery).where(OutboxDelivery.consumer == webhooks.FANOUT_CONSUMER)
        ):
            d.status = "PENDING"
        db.commit()
    drain()
    assert webhooks.send_due(_sf()) == {"delivered": 0, "retried": 0, "dead": 0}


def test_retry_dead_and_redeliver(admin, net):
    sid = _create(admin).json()["id"]
    _publish(admin)
    drain()
    net["status"] = 500
    t = datetime.now(UTC)
    for i in range(webhooks.MAX_ATTEMPTS):
        stats = webhooks.send_due(_sf(), now=t + timedelta(days=i))
        assert sum(stats.values()) == 1
    assert stats["dead"] == 1
    log = admin.get(f"webhooks/{sid}/deliveries").json()
    (d,) = log["items"]
    assert d["status"] == "DEAD" and d["last_status_code"] == 500
    assert d["attempts"] == webhooks.MAX_ATTEMPTS
    net["status"] = 204
    r = admin.post(f"webhooks/{sid}/deliveries/{d['id']}/redeliver")
    assert r.status_code == 200 and r.json()["status"] == "PENDING"
    assert admin.post(f"webhooks/{sid}/deliveries/{d['id']}/redeliver").status_code == 409
    assert webhooks.send_due(_sf())["delivered"] == 1
    ids = {r.headers["webhook-id"] for r in net["requests"]}
    assert len(ids) == 1  # same message id on every attempt: receivers can de-duplicate


def test_dns_change_to_private_blocks_send(admin, net):
    _create(admin)
    _publish(admin)
    drain()
    net["ip"] = "10.0.0.7"
    stats = webhooks.send_due(_sf())
    assert stats["retried"] == 1 and net["requests"] == []


def test_dns_change_between_the_check_and_the_connection_blocks_send(admin, net, monkeypatch):
    _create(admin)
    _publish(admin)
    drain()
    answers = iter([PUBLIC_IP, "127.0.0.1"])
    monkeypatch.setattr(webhooks, "_resolve", lambda host: [next(answers)])
    assert webhooks.send_due(_sf())["retried"] == 1
    assert net["requests"] == []


def test_secret_rotation_signs_with_both_during_grace(admin, net):
    created = _create(admin).json()
    rotated = admin.post(f"webhooks/{created['id']}/rotate-secret").json()
    assert rotated["secret"] != created["secret"]
    assert admin.post(f"webhooks/{created['id']}/ping").status_code == 202
    webhooks.send_due(_sf())
    (req,) = net["requests"]
    assert _verify(rotated["secret"], req) == [True, False]
    assert _verify(created["secret"], req) == [False, True]
    assert json.loads(req.content)["type"] == "webhook.ping"
    # after the grace period only the new secret signs
    admin.post(f"webhooks/{created['id']}/ping")
    webhooks.send_due(_sf(), now=datetime.now(UTC) + timedelta(hours=25))
    assert _verify(rotated["secret"], net["requests"][1]) == [True]


@pytest.mark.parametrize("fault", ["key", "url"])
def test_one_unsendable_delivery_does_not_stop_the_others(admin, net, monkeypatch, fault):
    broken = _create(admin).json()["id"]
    _create(admin, "https://other.example.com/hook")
    with _sf()() as db:
        sub = db.get(webhooks.WebhookSubscription, uuid.UUID(broken))
        if fault == "key":
            sub.secret = "enc:v1:gone:AAAA"
        else:
            sub.url = "https://hooks.example.com/\x01"
        db.commit()
    _publish(admin)
    drain()
    with _sf()() as db:  # the broken one is first in the queue
        for d in db.scalars(select(webhooks.WebhookDelivery)):
            if str(d.subscription_id) == broken:
                d.next_attempt_at -= timedelta(minutes=1)
        db.commit()
    assert webhooks.send_due(_sf()) == {"delivered": 0, "retried": 1, "dead": 0}
    assert webhooks.send_due(_sf()) == {"delivered": 1, "retried": 0, "dead": 0}
    assert [r.headers["host"] for r in net["requests"]] == ["other.example.com"]


def test_a_url_no_client_can_open_is_refused(admin):
    r = _create(admin, "https://hooks.example.com/\x01")
    assert (r.status_code, r.json()["error"]["code"]) == (422, "webhook_url_invalid")


def test_inactive_subscription_gets_nothing(admin, net):
    sid = _create(admin).json()["id"]
    admin.patch(f"webhooks/{sid}", {"active": False})
    _publish(admin)
    drain()
    assert webhooks.send_due(_sf()) == {"delivered": 0, "retried": 0, "dead": 0}
    assert admin.post(f"webhooks/{sid}/ping").status_code == 409


def test_cleanup_job(admin):
    now = datetime.now(UTC)
    with _sf()() as db:
        uid = uuid.UUID(admin.user_id)
        old = UserSession(
            user_id=uid,
            token_hash=uuid.uuid4().hex,
            csrf_hash="x",
            last_seen_at=now - timedelta(days=30),
            expires_at=now - timedelta(days=20),
        )
        db.add(old)
        db.add(
            IdempotencyRecord(
                organization_id=uuid.UUID(admin.org),
                user_id=uid,
                scope="events.create",
                key="old",
                request_hash="h",
                status_code=201,
                response_body={},
                created_at=now - timedelta(hours=30),
            )
        )
        db.add(
            IdempotencyRecord(
                organization_id=uuid.UUID(admin.org),
                user_id=uid,
                scope="events.create",
                key="fresh",
                request_hash="h",
                status_code=201,
                response_body={},
            )
        )
        db.commit()
    r = run_due(_sf(), now=now, only={"core.cleanup"})
    assert r["core.cleanup"]["sessions"] == 1
    assert r["core.cleanup"]["idempotency_records"] == 1
    assert admin.get("auth/me", org=None).status_code == 200  # live session untouched


def test_secrets_encrypted_at_rest_and_bound_to_row(admin, net):
    from app.core import crypto
    from app.core.webhooks import WebhookSubscription

    a = _create(admin).json()
    b = _create(admin).json()
    with _sf()() as db:
        sa = db.get(WebhookSubscription, uuid.UUID(a["id"]))
        sb = db.get(WebhookSubscription, uuid.UUID(b["id"]))
        assert sa.secret.startswith("enc:v1:") and a["secret"] not in sa.secret
        assert webhooks.plain_secret(sa) == a["secret"]
        # A ciphertext copied into another row does not decrypt (AAD = row id).
        sb.secret = sa.secret
        with pytest.raises(Exception):  # noqa: B017 - cryptography InvalidTag
            webhooks.plain_secret(sb)
        db.rollback()
    # Rotation keeps the previous secret encrypted too.
    rotated = admin.post(f"webhooks/{a['id']}/rotate-secret").json()
    with _sf()() as db:
        sa = db.get(WebhookSubscription, uuid.UUID(a["id"]))
        assert sa.previous_secret.startswith("enc:v1:")
        assert webhooks.plain_previous_secret(sa) == a["secret"]
        assert webhooks.plain_secret(sa) == rotated["secret"]
    assert crypto.needs_reencrypt("whsec_plain") is True


def test_reencrypt_job_moves_legacy_and_old_keys(admin, monkeypatch):
    from app.core import crypto
    from app.core.config import get_settings
    from app.core.webhooks import WebhookSubscription

    created = _create(admin).json()
    sid = uuid.UUID(created["id"])
    with _sf()() as db:  # simulate a row written before secrets were encrypted
        db.get(WebhookSubscription, sid).secret = created["secret"]
        db.commit()
    old_ring = get_settings().secrets_keys
    new_ring = f"k2:{crypto.generate_key()},{old_ring}"
    monkeypatch.setattr(get_settings(), "secrets_keys", new_ring)
    r = run_due(_sf(), only={"secrets.reencrypt"})
    assert r["secrets.reencrypt"] == {"webhook_subscriptions": 1, "active_kid": "k2"}
    with _sf()() as db:
        s = db.get(WebhookSubscription, sid)
        assert s.secret.startswith("enc:v1:k2:")
        assert webhooks.plain_secret(s) == created["secret"]
    assert admin.get(f"webhooks/{sid}").json()["secret_hint"] == created["secret"][-4:]


@pytest.mark.parametrize("ring", ["nokid", "k1:notbase64!!", "k1:" + "QUFB", "a-b:" + "A" * 44])
def test_malformed_keyring_rejected(ring):
    from app.core import crypto

    with pytest.raises(crypto.KeyringError):
        crypto.parse_keyring(ring)


def test_production_requires_keyring(monkeypatch):
    from pydantic import ValidationError

    from app.core.config import Settings

    with pytest.raises(ValidationError):
        Settings(environment="production", secrets_keys=None)
    with pytest.raises(ValidationError):
        Settings(
            environment="production", secrets_keys="k1:" + "A" * 43 + "=", webhook_allow_http=True
        )


def test_operator_internal_target(admin, net, monkeypatch):
    """ADR-0016: exactly the operator-declared host:port may be http/private."""
    from app.core.config import get_settings

    net["ip"] = "10.1.2.3"
    assert _create(admin, url="http://n8n:5678/webhook/x").status_code == 422
    monkeypatch.setenv("OFFICEFLOW_WEBHOOK_INTERNAL_TARGETS", "n8n:5678")
    get_settings.cache_clear()
    try:
        assert _create(admin, url="http://n8n:5678/webhook/x").status_code == 201
        for other in (
            "http://n8n:5679/webhook/x",
            "http://n8n/webhook/x",
            "http://u:p@n8n:5678/x",
            "http://n8n.evil.com:5678/x",
        ):
            assert _create(admin, url=other).status_code == 422, other
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
