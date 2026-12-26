"""Metrics and structured logs (ADR-0019)."""

import json
import logging
import re

from app.core.observability import JsonFormatter, correlation_id
from tests.conftest import add_member, future, iso, signup_login


def _metric(text: str, name: str, **labels) -> float:
    """Value of one sample in Prometheus text format (0 if absent)."""
    want = ",".join(f'{k}="{v}"' for k, v in sorted(labels.items()))
    pat = re.compile(rf"^{re.escape(name)}(\{{(.*?)\}})? (\S+)$", re.M)
    for m in pat.finditer(text):
        got = ",".join(sorted((m.group(2) or "").split(","))) if m.group(2) else ""
        if got == want:
            return float(m.group(3))
    return 0.0


def _scrape(api) -> str:
    r = api.client.get("/metrics")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    return r.text


def _room(admin, capacity=6) -> str:
    r = admin.post(
        "resources", {"resource_type": "ROOM", "name": f"Room {capacity}", "capacity": capacity}
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_http_metrics_use_route_templates_not_raw_paths(admin):
    before = _metric(
        _scrape(admin),
        "officeflow_http_requests_total",
        method="GET",
        route="/events/{event_id}",
        status="4xx",
    )
    admin.get("events/00000000-0000-4000-8000-000000000123")
    text = _scrape(admin)
    after = _metric(
        text,
        "officeflow_http_requests_total",
        method="GET",
        route="/events/{event_id}",
        status="4xx",
    )
    assert after == before + 1
    # No raw ids or e-mails end up in label values.
    assert "00000000-0000-4000-8000-000000000123" not in text
    assert admin.email not in text
    assert "officeflow_http_request_duration_seconds_bucket" in text


def test_login_failures_and_booking_conflicts_are_counted(admin):
    text = _scrape(admin)
    logins = _metric(text, "officeflow_login_failures_total")
    conflicts = _metric(text, "officeflow_booking_conflicts_total")
    r = admin.post(
        "auth/login", {"email": admin.email, "password": "wrong password value"}, org=None
    )
    assert r.status_code == 401
    rid = _room(admin)
    body = {"resource_id": rid, "starts_at": iso(future(9)), "ends_at": iso(future(10))}
    assert admin.post("bookings", body).status_code == 201
    emp = add_member(admin)
    assert emp.post("bookings", body).status_code == 409
    text = _scrape(admin)
    assert _metric(text, "officeflow_login_failures_total") == logins + 1
    assert _metric(text, "officeflow_booking_conflicts_total") == conflicts + 1
    assert _metric(text, "officeflow_business_errors_total", code="booking_conflict") >= 1


def test_backlog_gauges_read_from_database(admin):
    text = _scrape(admin)
    for name in (
        "officeflow_outbox_pending",
        "officeflow_outbox_dead",
        "officeflow_webhook_dead",
        "officeflow_calendar_sync_issues_open",
        "officeflow_jobs_failing",
    ):
        assert re.search(rf"^{name} \d", text, re.M), name


def test_metrics_token(app, monkeypatch):
    from pydantic import SecretStr

    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "metrics_token", SecretStr("s3cret-token"))
    from app.main import create_app

    protected = create_app()
    api = signup_login(protected)
    assert api.client.get("/metrics").status_code == 401
    assert api.client.get("/metrics", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert (
        api.client.get("/metrics", headers={"Authorization": "Bearer s3cret-token"}).status_code
        == 200
    )


def test_json_log_lines_carry_the_correlation_id():
    rec = logging.LogRecord(
        "officeflow.test", logging.INFO, __file__, 1, "booked %s", ("room",), None
    )
    rec.booking_status = "CONFIRMED"
    token = correlation_id.set("req-123")
    try:
        line = json.loads(JsonFormatter().format(rec))
    finally:
        correlation_id.reset(token)
    assert line["msg"] == "booked room"
    assert line["correlation_id"] == "req-123"
    assert line["booking_status"] == "CONFIRMED"
    assert line["level"] == "INFO"


def test_metrics_payload_supports_multiprocess_dir(admin, tmp_path, monkeypatch):
    from app.core.observability import metrics_payload

    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(tmp_path))
    body, content_type = metrics_payload()
    text = body.decode()
    assert content_type.startswith("text/plain")
    assert "officeflow_outbox_pending" in text


def test_request_id_is_echoed(admin):
    r = admin.get("auth/me", org=None, headers={"X-Request-ID": "abc-123"})
    assert r.headers["X-Request-ID"] == "abc-123"
