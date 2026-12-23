"""Contract checks only: no browser session, OfficeFlow records, or provider credentials used."""

import json
from unittest.mock import patch
from uuid import uuid4

import provision
import pytest

ORG = str(uuid4())


class DemoPage:
    def __init__(self, tenant="atlas-digital-demo", role="org_admin", duplicate=False):
        self.requests = []
        self.tenant, self.role, self.duplicate = tenant, role, duplicate

    def evaluate(self, _, req):
        p, body = req["path"], req["body"]
        self.requests.append((p, body))
        if body is not None:
            return {
                "status": 201,
                "data": {
                    "id": str(uuid4()),
                    "token": str(uuid4()),
                    "secret": str(uuid4()),
                },
            }
        out = {
            "auth/me": {
                "memberships": [
                    {
                        "organization_id": ORG,
                        "organization_slug": self.tenant,
                        "roles": [{"role": self.role, "department_id": None}],
                    }
                ]
            },
            "api-tokens/scopes": ["finance.view_reports", "food.manage_session"],
            "webhooks/event-types": [
                "finance.request_approved",
                "food.group_submitted",
            ],
            "api-tokens": [{"name": "OfficeFlow MOCK atlas sheets"}]
            if self.duplicate
            else [],
            "webhooks": [],
        }
        return {"status": 200, "data": out[p]}


@pytest.mark.parametrize(
    "page",
    [
        DemoPage(role="employee"),
        DemoPage(tenant="borealis-logistics-demo"),
        DemoPage(duplicate=True),
    ],
)
def test_denies_before_mutation(page):
    with pytest.raises(RuntimeError):
        provision.provision(page, "http://127.0.0.1:3000", ORG, "atlas", True)
    assert not any(b is not None for _, b in page.requests)


def test_no_session_requests_on_public_origin():
    p = DemoPage()
    with pytest.raises(ValueError):
        provision.provision(p, "https://public.example", ORG, "atlas", True)
    assert p.requests == []


def test_default_preview_and_dedicated_configuration(tmp_path):
    p = DemoPage()
    with patch.object(provision, "private_dir", side_effect=AssertionError):
        provision.provision(p, "http://localhost:3000", ORG, "atlas")
    assert not any(b is not None for _, b in p.requests)
    p = DemoPage()
    with patch.object(provision, "private_dir", return_value=tmp_path):
        provision.provision(p, "http://localhost:3000", ORG, "atlas", True)
    posts = [(path, b) for path, b in p.requests if b is not None]
    assert [b["scopes"] for path, b in posts if path == "api-tokens"] == [
        ["finance.view_reports"],
        ["food.manage_session"],
    ]
    assert [
        (b["url"], b["event_types"]) for path, b in posts if path == "webhooks"
    ] == [
        ("http://of-atlas-sheets:18488/webhooks/finance", ["finance.request_approved"]),
        ("http://of-atlas-catering:8762/webhooks/catering", ["food.group_submitted"]),
    ]

    def conf(n):
        return json.loads((tmp_path / (n + ".json")).read_text())

    sf, sp, cb, cp = (
        conf(k)
        for k in (
            "sheet-bridge",
            "sheet-provider",
            "catering-bridge",
            "catering-provider",
        )
    )
    assert sf["SHEET_ORG_ID"] == cb["organization_id"] == ORG
    assert set(sp) == {"SHEET_ORG_ID", "SHEET_PROVIDER_TOKEN"}
    assert sp["SHEET_PROVIDER_TOKEN"] == sf["SHEET_PROVIDER_TOKEN"]
    assert cp[ORG]["submit"] == cb["provider_submit_token"]
    assert (
        len(
            {
                sf["SHEET_PROVIDER_TOKEN"],
                sf["SHEET_RECONCILE_TOKEN"],
                cp[ORG]["submit"],
                cp[ORG]["operator"],
            }
        )
        == 4
    )
    assert sf["SHEET_OFFICEFLOW_TOKEN"] != cb["officeflow_token"]
    assert sf["SHEET_WEBHOOK_SECRET"] != cb["webhook_secret"]
