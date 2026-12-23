"""Provider-contract tests; only HTTP test doubles, no accounts, OAuth, or cloud writes."""

import base64
import hmac
import json
import time
from uuid import uuid4

import httpx
import pytest
from bridge import build
from cloud_finance import (
    CAP,
    EXCEL,
    HEADER,
    MARK,
    SHEETS,
    CloudBridge,
    CloudWorkbook,
    factory,
)
from fastapi.testclient import TestClient
from workbook import Row

ORG = str(uuid4())
RID = str(uuid4())
TARGET = "dedicated_fake_workbook_01"


def record(key=RID, amount=501234):
    return Row(
        sheet="Requests",
        source_id=key,
        status="APPROVED",
        currency="UAH",
        amount_minor=amount,
        business_date="2026-12-25",
    )


class Remote:
    def __init__(self, pct, org):
        self.pct, self.org = pct, org
        self.cells = [[MARK, org]]
        self.writes = []
        self.error = 0
        self.drop = False
        self.corrupt = False
        self.formula = False

    def __call__(self, q):
        assert q.url.scheme == "https" and q.url.host == (
            "sheets.googleapis.com" if self.pct == SHEETS else "graph.microsoft.com"
        )
        assert q.headers["authorization"] == "Bearer fake_short_lived_test_token"
        if self.pct == SHEETS:
            assert q.url.path.startswith(
                f"/v4/spreadsheets/{TARGET}/values/OfficeFlowFinance!A"
            )
        else:
            assert q.url.path.startswith(
                f"/v1.0/me/drive/items/{TARGET}/workbook/worksheets/OfficeFlowFinance/range(address='A"
            )
        if q.method == "GET":
            assert f"A1:F{CAP + 2}" in q.url.path
            if self.pct == SHEETS:
                assert q.url.params["valueRenderOption"] == "FORMULA"
                return httpx.Response(
                    200,
                    json={
                        "range": "OfficeFlowFinance!A1:F502",
                        "majorDimension": "ROWS",
                        "values": self.cells,
                    },
                )
            assert q.url.params["$select"] == "values,formulas"
            padded = [[*(r or []), *([""] * (6 - len(r)))] for r in self.cells]
            padded.extend([[""] * 6] * (CAP + 2 - len(padded)))
            return httpx.Response(
                200,
                json={
                    "values": padded,
                    "formulas": [["=SUM(B2:B3)"]] if self.formula else padded,
                },
            )
        assert q.method == ("PUT" if self.pct == SHEETS else "PATCH")
        if self.error:
            return httpx.Response(self.error, json={"error": "fixture failure"})
        data = json.loads(q.content)
        if self.pct == SHEETS:
            assert q.url.params["valueInputOption"] == "RAW"
        assert set(data) == {"values"}
        vals = data["values"]
        assert f"A2:F{len(vals) + 1}" in q.url.path
        self.writes.append(vals)
        self.cells[1 : 1 + len(vals)] = vals
        if self.corrupt:
            self.cells[-1][2] = "STALE"
        if self.drop:
            self.drop = False
            raise httpx.ReadTimeout("fixture lost response")
        return httpx.Response(200, json={"updatedRows": len(vals)})


def make(tmp, pct):
    remote = Remote(pct, ORG)
    db = tmp / "ledger.sqlite"
    writer = CloudWorkbook(
        pct,
        TARGET,
        ORG,
        lambda: "fake_short_lived_test_token",
        db,
        httpx.MockTransport(remote),
    )
    return writer, remote


@pytest.mark.parametrize("pct", [SHEETS, EXCEL])
def test_upsert_replay_readback_and_trailing_removal(tmp_path, pct):
    writer, remote = make(tmp_path, pct)
    op = uuid4()
    r1, r2 = record(), record(str(uuid4()), 34567)
    assert writer.status()["last_verified_at"] is None
    assert writer.sync(op, [r2, r1])["result"] == "APPLIED_VERIFIED"
    assert writer.sync(op, [r1, r2])["result"] == "UNCHANGED_VERIFIED"
    assert len(remote.writes) == 1
    assert writer.sync(uuid4(), [record(amount=2900)])["result"] == "APPLIED_VERIFIED"
    assert remote.cells[2][4] == 2900 and remote.cells[3] == [""] * 6
    assert writer.sync(uuid4(), [])["row_count"] == 0
    assert writer.status()["last_verified_at"] and len(writer.status()["history"]) == 4
    writer.close()


@pytest.mark.parametrize("pct", [EXCEL, SHEETS])
def test_offline_ambiguous_response_and_retry(tmp_path, pct):
    w, r = make(tmp_path, pct)
    r.error = 429
    with pytest.raises(httpx.HTTPStatusError):
        w.sync(uuid4(), [record()])
    assert w.status()["history"][0]["state"] == "FAILED_UNVERIFIED"
    assert w.status()["last_verified_at"] is None
    r.error = 0
    r.drop = True
    op = uuid4()
    with pytest.raises(httpx.ReadTimeout):
        w.sync(op, [record()])
    assert (
        w.sync(op, [record()])["result"] == "UNCHANGED_VERIFIED" and len(r.writes) == 1
    )
    r.corrupt = True
    with pytest.raises(ValueError):
        w.sync(uuid4(), [record(amount=99)])
    assert w.status()["history"][0]["state"] == "FAILED_UNVERIFIED"
    w.close()


@pytest.mark.parametrize("pct", [SHEETS, EXCEL])
@pytest.mark.parametrize("answer", [[], None, "x", {}])
def test_an_unexpected_answer_is_recorded_as_a_failed_attempt(tmp_path, pct, answer):
    transport = httpx.MockTransport(lambda q: httpx.Response(200, json=answer))
    b = CloudWorkbook(pct, TARGET, ORG, lambda: "token", tmp_path / "h.db", transport)
    with pytest.raises(ValueError):
        b.sync(uuid4(), [record()])
    assert [h["state"] for h in b.status()["history"]] == ["FAILED_UNVERIFIED"]


@pytest.mark.parametrize("pct", [SHEETS, EXCEL])
@pytest.mark.parametrize(
    "column,value",
    [
        (2, " APPROVED"),
        (4, "501234"),
        (4, 1.5),
        (4, True),
        (5, 20261232),
        (5, "20261225"),
    ],
)
def test_a_hand_edited_row_is_never_overwritten(tmp_path, pct, column, value):
    b, cloud = make(tmp_path, pct)
    row = ["Requests", RID, "APPROVED", "UAH", 501234, 20261225]
    row[column] = value
    cloud.cells = [[MARK, ORG], HEADER, row]
    with pytest.raises(ValueError):
        b.sync(uuid4(), [record()])
    assert cloud.writes == []


@pytest.mark.parametrize("pct", [SHEETS, EXCEL])
def test_refuse_wrong_tenant_foreign_rows_or_overflow(tmp_path, pct):
    w, r = make(tmp_path, pct)
    for cells in (
        [[MARK, str(uuid4())]],
        [[MARK, ORG], ["Non-managed content"]],
        [[MARK, ORG], HEADER, ["=A1"]],
    ):
        r.cells = cells
        with pytest.raises(ValueError):
            w.sync(uuid4(), [record()])
    r.cells = [[MARK, ORG]]
    with pytest.raises(ValueError):
        w.sync(uuid4(), [record(), record()])
    with pytest.raises(ValueError):
        w.sync(uuid4(), [record()] * (CAP + 1))
    if pct == EXCEL:
        r.formula = True
        with pytest.raises(ValueError):
            w.sync(uuid4(), [record()])
    assert r.writes == []
    w.close()


@pytest.mark.parametrize("pct", [SHEETS, EXCEL])
def test_legitimate_signed_webhook_triggers_scoped_projection(tmp_path, pct):
    w, remote = make(tmp_path, pct)
    req = {
        "id": RID,
        "status": "APPROVED",
        "currency": "UAH",
        "expected_on": "2026-12-25",
        "approved_amount_minor": 501234,
        "title": "DO NOT EXPORT free text",
        "requester_email": "private@example.invalid",
    }

    def source(q):
        assert q.url.host == "platform-api" and q.headers["X-Organization-Id"] == ORG
        val = {
            "/organizations/current": {"id": ORG},
            "/finance/requests": {"items": [req], "total": 1},
            f"/finance/requests/{RID}/expenses": [],
            "/finance/budgets": [],
            "/finance/invoices": {"items": [], "total": 0},
        }
        return httpx.Response(200, json=val[q.url.path.removeprefix("/api/v1")])

    api = httpx.Client(
        base_url="http://platform-api:8000/api/v1",
        transport=httpx.MockTransport(source),
    )
    testkey = b"x" * 32
    op = str(uuid4())
    bridge = CloudBridge(ORG, api, w)
    with TestClient(
        build(
            bridge,
            "whsec_" + base64.b64encode(testkey).decode(),
            "test_operator_value_" * 3,
        )
    ) as c:

        def event(org, secret):
            ts = str(int(time.time()))
            data = json.dumps(
                {
                    "id": op,
                    "organization_id": org,
                    "type": "finance.request_approved",
                    "payload_version": 1,
                    "data": {"request_id": RID},
                }
            ).encode()
            sig = base64.b64encode(
                hmac.digest(secret, f"{op}.{ts}.".encode() + data, "sha256")
            ).decode()
            return c.post(
                "/webhooks/finance",
                headers={
                    "webhook-id": op,
                    "webhook-timestamp": ts,
                    "webhook-signature": "v1," + sig,
                },
                content=data,
            )

        assert event(ORG, b"y" * 32).status_code == 401
        assert event(str(uuid4()), testkey).status_code == 403
        assert event(ORG, testkey).json()["result"] == "APPLIED_VERIFIED"
        assert event(ORG, testkey).json()["result"] == "UNCHANGED_VERIFIED"
        assert len(remote.writes) == 1 and RID in str(remote.writes)
        assert "DO NOT EXPORT" not in str(
            remote.writes
        ) and "private@example.invalid" not in str(remote.writes)
        assert w.status()["history"][0]["op"] == op
        assert c.post("/reconcile").status_code == 403


def test_default_off_and_reject_non_id(tmp_path, monkeypatch):
    monkeypatch.delenv("OFFICEFLOW_CLOUD_FINANCE_ENABLE", raising=False)
    with pytest.raises(ValueError, match="disabled"):
        factory()
    with pytest.raises(ValueError):
        CloudWorkbook(
            SHEETS, "https://other.test", ORG, lambda: "unused", tmp_path / "x"
        )


@pytest.mark.parametrize("mode", ["tenant", "limit"])
def test_source_guard_before_any_cloud_request(tmp_path, mode):
    w, r = make(tmp_path, SHEETS)

    def src(q):
        data = (
            {"id": str(uuid4()) if mode == "tenant" else ORG}
            if q.url.path.endswith("organizations/current")
            else {"items": [], "total": CAP + 1}
        )
        return httpx.Response(200, json=data)

    a = httpx.Client(
        base_url="http://platform-api:8000/api/v1", transport=httpx.MockTransport(src)
    )
    b = CloudBridge(ORG, a, w)
    with pytest.raises(ValueError):
        b.reconcile()
    assert r.writes == [] and w.status()["last_verified_at"] is None
    assert w.status()["history"][0]["state"] == "SOURCE_FAILED"
    a.close()
    w.close()


def test_operator_enrollment_uses_delegated_ms_token_without_printing_it(
    tmp_path, monkeypatch, capsys
):
    import sys
    from types import SimpleNamespace

    from cloud_finance_auth import enroll

    client, tenant = str(uuid4()), str(uuid4())
    val = "fake-enrollment-token-test-only"

    class Fake:
        def __init__(self, app, authority):
            assert (
                app == client
                and authority == "https://login.microsoftonline.com/" + tenant
            )

        def acquire_token_interactive(self, scopes, prompt):
            assert (
                scopes == ["https://graph.microsoft.com/Files.ReadWrite"]
                and prompt == "select_account"
            )
            return {
                "access_token": val,
                "scope": "Files.ReadWrite",
                "id_token_claims": {"tid": tenant},
                "expires_in": 3600,
            }

    monkeypatch.setitem(
        sys.modules, "msal", SimpleNamespace(PublicClientApplication=Fake)
    )
    path = tmp_path / "credential.json"
    enroll(
        {
            "organization_id": ORG,
            "workbook_id": TARGET,
            "provider": EXCEL,
            "access_token_file": str(path),
        },
        tenant=tenant,
        client_id=client,
    )
    info = json.loads(path.read_text())
    assert (
        info["provider"],
        info["organization_id"],
        info["workbook_id"],
        info["access_token"],
    ) == (EXCEL, ORG, TARGET, val)
    assert val not in capsys.readouterr().out


def test_read_only_status_has_no_false_success_without_operations(
    tmp_path, monkeypatch
):
    cfg = tmp_path / "config.json"
    key = tmp_path / "access.json"
    cfg.write_text(
        json.dumps(
            {
                "provider": SHEETS,
                "organization_id": ORG,
                "workbook_id": TARGET,
                "access_token_file": str(key),
                "history_db": str(tmp_path / "hist.sqlite"),
                "officeflow_token": "fake_office_only",
                "operator_token": "operator_fixture_" * 3,
                "webhook_secret": "whsec_" + base64.b64encode(b"z" * 32).decode(),
            }
        )
    )
    cfg.chmod(0o600)
    key.write_text("{}")
    key.chmod(0o600)
    monkeypatch.setenv("OFFICEFLOW_CLOUD_FINANCE_ENABLE", "LIVE")
    monkeypatch.setenv("OFFICEFLOW_CLOUD_FINANCE_CONFIG", str(cfg))
    with TestClient(factory()) as c:
        assert c.get("/status").status_code == 403
        j = c.get(
            "/status", headers={"Authorization": "Bearer " + "operator_fixture_" * 3}
        ).json()
        assert (
            j["configured_mode"] == "LIVE"
            and j["last_verified_at"] is None
            and not j["history"]
        )


@pytest.mark.parametrize("pct", [SHEETS, EXCEL])
def test_integral_number_readback_not_a_false_change(tmp_path, pct):
    w, r = make(tmp_path, pct)
    r.cells = [
        [MARK, ORG],
        HEADER,
        ["Requests", RID, "APPROVED", "UAH", 501234.0, 20261225.0],
    ]
    assert w.sync(uuid4(), [record()])["result"] == "UNCHANGED_VERIFIED"
    r.cells[2][4] = 501234.9
    with pytest.raises(ValueError):
        w.sync(uuid4(), [record()])
    assert not r.writes
    w.close()
