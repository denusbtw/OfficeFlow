"""E-mail delivery (ADR-0016) with a fake SMTP connection."""

import smtplib
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from app.core import mailer
from app.core.config import Settings, get_settings
from tests.conftest import add_member, drain, future, iso, signup_login, template_id


class FakeSMTP:
    sent: list = []
    fail_with: list = []

    def __init__(self, host, port, timeout, security):
        self.args = (host, port, security)

    def send_message(self, msg):
        if FakeSMTP.fail_with:
            raise FakeSMTP.fail_with.pop(0)
        FakeSMTP.sent.append(msg)

    def quit(self):
        pass

    def close(self):
        pass


@pytest.fixture
def smtp(monkeypatch):
    monkeypatch.setenv("OFFICEFLOW_EMAIL_MODE", "smtp")
    monkeypatch.setenv("OFFICEFLOW_SMTP_HOST", "mail.example.com")
    monkeypatch.setenv("OFFICEFLOW_PUBLIC_WEB_URL", "https://app.example.com")
    monkeypatch.setenv("OFFICEFLOW_EMAIL_FROM", "OfficeFlow <no-reply@example.com>")
    get_settings.cache_clear()
    FakeSMTP.sent, FakeSMTP.fail_with = [], []
    mailer.SMTP_FACTORY = FakeSMTP
    yield FakeSMTP
    mailer.SMTP_FACTORY = None
    monkeypatch.undo()
    get_settings.cache_clear()


def _sf():
    from app.core import db as dbmod

    dbmod.get_engine()
    return dbmod._SessionLocal


def _rows(q, **p):
    with _sf()() as db:
        return db.execute(text(q), p).all()


def test_off_by_default_and_settings(admin):
    admin.post("organizations/current/invitations", {"email": "x@example.com"})
    assert _rows("select count(*) from integration.email_messages")[0][0] == 0
    with pytest.raises(ValueError):
        Settings(email_mode="smtp")
    with pytest.raises(ValueError):
        Settings(environment="production", secrets_keys="k:" + "A" * 43 + "=", email_mode="console")
    with pytest.raises(ValueError):
        Settings(
            environment="production",
            secrets_keys="k:" + "A" * 43 + "=",
            email_mode="smtp",
            smtp_host="h",
            smtp_security="none",
            smtp_password="p",
        )


def test_invitation_email_is_encrypted_at_rest_and_wiped_after_send(admin, smtp):
    r = admin.post("organizations/current/invitations", {"email": "new.hire@example.com"})
    token = r.json()["token"]
    ((body, enc),) = _rows("select body, body_encrypted from integration.email_messages")
    assert enc and token not in body and body.startswith("enc:v1:")
    assert mailer.send_due(_sf()) == {"sent": 1, "retried": 0, "dead": 0}
    (msg,) = smtp.sent
    assert msg["To"] == "new.hire@example.com"
    assert msg["Subject"].startswith("Invitation to ")
    assert msg["Auto-Submitted"] == "auto-generated"
    assert f"https://app.example.com/invite?token={token}" in msg.get_content()
    ((body, status),) = _rows("select body, status from integration.email_messages")
    assert status == "SENT" and body == mailer.REDACTED


def test_notification_emails_follow_recipients_and_opt_out(admin, smtp):
    u = add_member(admin)
    quiet = add_member(admin)
    quiet.patch("auth/me/preferences", {"email_notifications": False}, org=None)
    assert quiet.get("auth/me/preferences", org=None).json() == {
        "email_notifications": False,
        "locale": None,
    }
    mailer.send_due(_sf())  # invitations
    smtp.sent.clear()
    ev = admin.post(
        "events",
        {
            "title": "Town hall\r\nBcc: evil@example.com",
            "template_id": template_id(admin, "training"),
            "starts_at": iso(future(48)),
        },
    ).json()
    admin.post(f"events/{ev['id']}/invitations", {"user_ids": [u.user_id, quiet.user_id]})
    admin.post(f"events/{ev['id']}/publish")
    drain()
    drain()  # replayed consumer runs must not duplicate
    mailer.send_due(_sf())
    assert [m["To"] for m in smtp.sent] == [u.email]
    (msg,) = smtp.sent
    assert "\n" not in msg["Subject"] and msg["Bcc"] is None
    assert "https://app.example.com/" in msg.get_content()


def test_retry_and_dead_letter(admin, smtp):
    signup_login(admin.app)
    admin.post("organizations/current/invitations", {"email": "a@example.com"})
    admin.post("organizations/current/invitations", {"email": "b@example.com"})
    smtp.fail_with = [
        smtplib.SMTPServerDisconnected("gone"),
        smtplib.SMTPRecipientsRefused({"b@example.com": (550, b"no such user")}),
    ]
    s = mailer.send_due(_sf())
    assert s["retried"] == 1 and s["dead"] == 1 and s["sent"] == 0
    s = mailer.send_due(_sf(), now=datetime.now(UTC) + timedelta(hours=2))
    assert s["sent"] == 1
    statuses = sorted(r[0] for r in _rows("select status from integration.email_messages"))
    assert statuses == ["DEAD", "SENT"]
    # The dead invitation's secret link is not kept either.
    assert all(
        r[0] == mailer.REDACTED for r in _rows("select body from integration.email_messages")
    )
