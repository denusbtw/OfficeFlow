"""Real isolated Postgres + signed outbox HTTP -> bridge -> persistent MOCK workbook."""

import secrets
import socket
import sys
import threading
import time
from contextlib import ExitStack, contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import uvicorn

from app.core import webhooks
from app.core.config import get_settings
from app.core.db import session_factory
from tests.conftest import add_member, drain

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "automation" / "finance-sheets"))
import bridge  # noqa: E402
import workbook  # noqa: E402


@contextmanager
def listener():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        yield s, f"http://127.0.0.1:{s.getsockname()[1]}"


@contextmanager
def serve(app, sock):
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


def ok(result):
    assert result.status_code in (200, 201, 204), result.status_code
    return result.json() if result.content else None


def test_finance_spreadsheet_through_real_outbox(admin, tmp_path, monkeypatch):
    org, other = admin.org, str(uuid4())
    provider_key, other_key, operator = [secrets.token_urlsafe(32) for _ in range(3)]
    p_headers = {"Authorization": f"Bearer {provider_key}"}
    dates = date.today()
    store = tmp_path / "workbooks.sqlite"
    with ExitStack() as stack:
        api_sock, api_url = stack.enter_context(listener())
        mock_sock, mock_url = stack.enter_context(listener())
        bridge_sock, bridge_url = stack.enter_context(listener())
        monkeypatch.setenv(
            "OFFICEFLOW_WEBHOOK_INTERNAL_TARGETS", bridge_url.removeprefix("http://")
        )
        get_settings.cache_clear()
        stack.callback(get_settings.cache_clear)
        stack.enter_context(serve(admin.app, api_sock))
        keys = {org: provider_key, other: other_key}
        stack.enter_context(serve(workbook.build(store, keys, fail_first=1), mock_sock))
        api_token = ok(
            admin.post(
                "api-tokens",
                {"name": "Isolated finance report reader", "scopes": ["finance.view_reports"]},
            )
        )["token"]
        sub = ok(
            admin.post(
                "webhooks",
                {
                    "url": bridge_url + "/webhooks/finance",
                    "event_types": ["finance.request_approved"],
                },
            )
        )
        adapter = bridge.Adapter(
            org,
            httpx.Client(
                base_url=api_url + "/api/v1", headers={"Authorization": f"Bearer {api_token}"}
            ),
            httpx.Client(base_url=mock_url, headers=p_headers),
        )
        stack.enter_context(serve(bridge.build(adapter, sub["secret"], operator), bridge_sock))
        employee = add_member(admin)
        cat = ok(admin.post("finance/categories", {"name": "Synthetic transit"}))["id"]
        budget = ok(
            admin.post(
                "finance/budgets",
                {
                    "name": "Transit allowance",
                    "currency": "UAH",
                    "limit_minor": 777700,
                    "period_start": dates.isoformat(),
                    "period_end": (dates + timedelta(days=30)).isoformat(),
                },
            )
        )
        req = ok(
            employee.post(
                "finance/requests",
                {
                    "title": "Private synthetic description",
                    "category_id": cat,
                    "estimated_amount_minor": 12345,
                    "expected_on": (dates + timedelta(days=2)).isoformat(),
                },
            )
        )
        ok(employee.post(f"finance/requests/{req['id']}/submit"))
        ok(admin.post(f"finance/requests/{req['id']}/approve"))
        drain()
        assert webhooks.send_due(session_factory())["retried"] == 1
        assert (
            webhooks.send_due(session_factory(), now=datetime.now(UTC) + timedelta(seconds=90))[
                "delivered"
            ]
            == 1
        )
        target = f"{mock_url}/workbooks/{org}"
        snapshot = ok(httpx.get(target, headers=p_headers))
        assert [h["result"] for h in snapshot["history"]] == ["APPLIED", "FAILED"]
        assert snapshot["rows"] == [
            {
                "sheet": "Requests",
                "source_id": req["id"],
                "status": "APPROVED",
                "currency": "UAH",
                "amount_minor": 12345,
                "business_date": req["expected_on"],
            }
        ]
        deliveries = ok(admin.get(f"webhooks/{sub['id']}/deliveries"))
        assert [(d["status"], d["attempts"]) for d in deliveries["items"]] == [("DELIVERED", 2)]
        # Retrying the provider receipt (e.g. lost response) is a no-op.
        retry = {"operation_id": snapshot["history"][0]["op"], "rows": snapshot["rows"]}
        assert (
            ok(httpx.post(target + "/sync", headers=p_headers, json=retry))["result"] == "DUPLICATE"
        )
        # A different tenant obtains its own empty workbook, never this tenant's records.
        other_url = f"{mock_url}/workbooks/{other}"
        assert (
            ok(httpx.get(other_url, headers={"Authorization": f"Bearer {other_key}"}))["rows"] == []
        )
        assert httpx.get(other_url, headers=p_headers).status_code == 403
        invoice = ok(
            admin.post(
                "finance/invoices",
                {
                    "vendor_name": "Private demo vendor",
                    "invoice_number": "SYNTH-001",
                    "issue_date": dates.isoformat(),
                    "currency": "UAH",
                    "amount_minor": 3000,
                },
            )
        )
        expense = ok(
            employee.post(
                f"finance/requests/{req['id']}/expenses",
                {"amount_minor": 2200, "currency": "UAH", "incurred_on": dates.isoformat()},
            )
        )
        for _ in range(2):
            r = httpx.post(
                bridge_url + "/reconcile",
                headers={"Authorization": f"Bearer {operator}"},
                timeout=15,
            )
            assert ok(r)["result"] == "APPLIED"
        snapshot = ok(httpx.get(target, headers=p_headers))
        results = {(r["sheet"], r["source_id"]): r["amount_minor"] for r in snapshot["rows"]}
        assert len(snapshot["rows"]) == 4
        assert results == {
            ("Requests", req["id"]): 12345,
            ("Expenses", expense["id"]): 2200,
            ("Invoices", invoice["id"]): 3000,
            ("Budgets", budget["id"]): 777700,
        }
        assert "Private" not in str(snapshot) and "requester_user_id" not in str(snapshot)
        status = ok(httpx.get(target + "/status", headers=p_headers))
        assert status["mode"] == "MOCK" and status["row_count"] == 4
        assert status["last_success_at"] and status["last_simulated_error_at"]
        preview = httpx.get(target + "/preview", headers=p_headers)
        assert preview.status_code == 200 and "MOCK workbook" in preview.text
        assert req["id"] in preview.text and "Private demo vendor" not in preview.text
        # The same persistent DB is readable by a new provider instance.
        from fastapi.testclient import TestClient

        restored = TestClient(workbook.build(store, keys))
        assert (
            restored.get(f"/workbooks/{org}", headers=p_headers).json()["rows"] == snapshot["rows"]
        )
        # No credential, row keys or private content is exported into CLI output.


def test_reject_external_provider_url():
    with pytest.raises(ValueError):
        bridge.private_base("https://example.org/provider", "sheet-mock")
