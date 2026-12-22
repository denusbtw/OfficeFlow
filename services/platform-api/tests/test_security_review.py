"""Regression tests of the internal security review (see audit/final-release)."""

import re
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qsl, urlencode

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from app.core import db as dbmod
from app.core import mailer, security, webhooks
from app.core.config import Settings, get_settings
from tests.conftest import PASSWORD, create_org, signup_login
from tests.test_email import smtp  # noqa: F401
from tests.test_telegram import init_data, link, tg  # noqa: F401

KEYS = "k:" + "A" * 43 + "="


def _rows(q, **p):
    with dbmod.session_factory()() as db:
        return db.execute(text(q), p).all()


# ------------------------------------------------------------------ sign-in
def test_parallel_password_checks_share_a_memory_budget(monkeypatch):
    """One Argon2id check needs 64 MiB; the container has 1 GiB and 40 threads."""
    lock, running, most = threading.Lock(), [0], [0]

    class Hasher:
        def _slow(self, *_):
            with lock:
                running[0] += 1
                most[0] = max(most[0], running[0])
            time.sleep(0.02)
            with lock:
                running[0] -= 1
            return True

        hash = verify = _slow

    monkeypatch.setattr(security, "_hasher", Hasher())
    with ThreadPoolExecutor(16) as pool:
        for i in range(16):
            pool.submit(security.verify_password if i % 2 else security.hash_password, "x", "x")
    assert 1 <= most[0] <= 4


def test_production_refuses_session_cookies_without_the_secure_flag():
    with pytest.raises(ValueError, match="COOKIE_SECURE"):
        Settings(environment="production", secrets_keys=KEYS, cookie_secure=False)
    assert Settings(environment="production", secrets_keys=KEYS, cookie_secure=True)


def test_password_reset_removes_a_telegram_sign_in_and_linking_is_reported(app, smtp, tg):  # noqa: F811
    """A stolen session can link the thief's Telegram; recovery must end that access."""
    victim = signup_login(app)
    link(victim, 666)
    subjects = _rows(
        "SELECT subject FROM integration.email_messages WHERE to_address = :a", a=victim.email
    )
    assert any("Telegram" in s for (s,) in subjects)

    anon = victim.clone()
    anon.post("auth/password-reset", {"email": victim.email}, org=None)
    with dbmod.session_factory()() as db:
        Mail = mailer.EmailMessageRow
        body = mailer._build(db.scalar(select(Mail).where(Mail.body_encrypted))).get_content()
    token = re.search(r"#token=(\S+)", body)[1]
    r = anon.post(
        "auth/password-reset/confirm", {"token": token, "new_password": PASSWORD + "2"}, org=None
    )
    assert r.status_code == 204, r.text
    assert _rows("SELECT count(*) FROM identity.telegram_accounts") == [(0,)]
    thief = anon.post("auth/telegram/mini-app", {"init_data": init_data(666)}, org=None)
    assert (thief.status_code, thief.json()["error"]["code"]) == (401, "telegram_not_linked")


@pytest.mark.parametrize("raw", ["garbage", "a=1&&", "hash=%D0%B0&auth_date=1"])
def test_malformed_init_data_is_unauthenticated_not_a_crash(app, tg, raw):  # noqa: F811
    r = signup_login(app).post("auth/telegram/mini-app", {"init_data": raw}, org=None)
    assert (r.status_code, r.json()["error"]["code"]) == (401, "invalid_init_data")


def test_init_data_with_an_impossible_date_is_refused(app, tg):  # noqa: F811
    raw = init_data(5, auth_date="9" * 30)
    assert dict(parse_qsl(raw))["hash"] and urlencode(parse_qsl(raw)) == raw
    r = signup_login(app).post("auth/telegram/mini-app", {"init_data": raw}, org=None)
    assert r.status_code == 401


def test_metrics_token_with_odd_characters_is_unauthorized(app, monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import create_app

    monkeypatch.setenv("OFFICEFLOW_METRICS_TOKEN", "m" * 32)
    get_settings.cache_clear()
    try:
        client = TestClient(create_app())
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
    assert client.get("/metrics", headers={"Authorization": b"Bearer \xff"}).status_code == 401
    assert client.get("/metrics", headers={"Authorization": f"Bearer {'m' * 32}"}).is_success


# ------------------------------------------------------------------ webhooks
def _server(answer) -> int:
    """A receiver that accepts one connection and answers as `answer(connection)`."""
    listener = socket.create_server(("127.0.0.1", 0))

    def serve():
        conn, _ = listener.accept()
        with conn, listener:
            conn.recv(65536)
            try:
                answer(conn)
            except OSError:
                pass  # the sender hung up, which is what the tests want

    threading.Thread(target=serve, daemon=True).start()
    return listener.getsockname()[1]


def _drip_headers(conn):
    conn.sendall(b"HTTP/1.1 200 OK\r\n")
    for i in range(50):
        conn.sendall(b"X-%d: y\r\n" % i)
        time.sleep(0.1)


def _endless_body(conn):
    conn.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
    for _ in range(50):
        conn.sendall(b"x" * 1000)
        time.sleep(0.1)


@pytest.fixture
def local_receivers(monkeypatch, app):
    s = get_settings()
    monkeypatch.setattr(s, "webhook_allow_http", True)
    monkeypatch.setattr(s, "webhook_allow_private_networks", True)
    monkeypatch.setattr(s, "webhook_timeout_seconds", 0.5)


def _ping(admin, port) -> str:
    r = admin.post(
        "webhooks",
        {"url": f"http://127.0.0.1:{port}/", "event_types": ["events.event_published"]},
    )
    assert r.status_code == 201, r.text
    assert admin.post(f"webhooks/{r.json()['id']}/ping").is_success
    return r.json()["id"]


@pytest.mark.parametrize(
    ("answer", "stats"),
    [
        (_drip_headers, {"delivered": 0, "retried": 1, "dead": 0}),
        (_endless_body, {"delivered": 1, "retried": 0, "dead": 0}),  # the status is enough
    ],
)
def test_slow_webhook_receiver_cannot_hold_the_worker(admin, local_receivers, answer, stats):
    _ping(admin, _server(answer))
    started = time.monotonic()
    assert webhooks.send_due(dbmod.session_factory()) == stats
    assert time.monotonic() - started < 2


def test_unreachable_receiver_costs_one_timeout_per_round(admin, local_receivers):
    """Other organizations wait for the same worker."""
    ports = [_server(_drip_headers) for _ in range(3)]
    for port in ports:
        _ping(admin, port)
    other = signup_login(admin.app)
    create_org(other)
    _ping(other, _server(_endless_body))
    stats = webhooks.send_due(dbmod.session_factory())
    assert stats == {"delivered": 1, "retried": 1, "dead": 0}


@pytest.mark.parametrize(
    "ip", ["64:ff9b::7f00:1", "64:ff9b::a9fe:a9fe", "fec0::1", "::7f00:1", "::ffff:127.0.0.1"]
)
def test_addresses_that_lead_back_inside_are_not_public(admin, monkeypatch, ip):
    monkeypatch.setattr(webhooks, "_resolve", lambda host: [ip])
    r = admin.post("webhooks", {"url": "https://a.example.com/", "event_types": ["x"]})
    assert r.status_code == 422
    with pytest.raises(webhooks.UnprocessableEntity, match="non-public"):
        webhooks.check_url("https://a.example.com/")


@pytest.mark.parametrize(
    "url", ["https://a.example.com:99999/", "https://[::1", f"https://{'a' * 70}.example.com/"]
)
def test_malformed_webhook_url_is_a_client_error(admin, url):
    r = admin.post("webhooks", {"url": url, "event_types": ["events.event_published"]})
    assert r.status_code == 422, r.text


# ------------------------------------------------------------------ secrets at rest, logs
def test_replayable_answers_do_not_keep_live_secrets_in_clear(admin):
    r = admin.post(
        "api-tokens",
        {"name": "ci", "scopes": ["events.create"], "expires_in_days": 7},
    )
    assert r.status_code == 201, r.text
    key = {"Idempotency-Key": "rotate-1"}
    url = f"api-tokens/{r.json()['id']}/rotate"
    first, again = admin.post(url, headers=key), admin.post(url, headers=key)
    assert first.status_code == 200, first.text
    assert first.json() == again.json() and again.headers["Idempotent-Replayed"] == "true"
    stored = str(_rows("SELECT response_body FROM core.idempotency_keys"))
    assert first.json()["token"] not in stored and "enc:v1:" in stored


def test_database_errors_do_not_carry_personal_data(app):
    with pytest.raises(SQLAlchemyError) as exc, dbmod.session_factory()() as db:
        db.execute(text("SELECT CAST(:v AS uuid)"), {"v": "maria@example.com"})
    assert "[SQL parameters hidden" in str(exc.value)


def test_api_answers_are_not_sniffed(admin):
    assert admin.get("auth/me", org=None).headers["x-content-type-options"] == "nosniff"
