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
