"""End-to-end check against a REAL platform API and a running AI service.

    PLATFORM_URL=http://localhost:8000/api/v1 AI_URL=http://localhost:8100/api/v1 \
        python scripts/e2e_platform.py

Seeds a fresh organization through the platform API (admin, organizer, finance
approver, rooms, a vendor with a menu, an expense category), then drives the AI
service as the organizer: knowledge upload and question, a plan that needs more
input, a proposal, confirmation, and verifies the created objects on the platform.
Whatever LLM_PROVIDER the AI service runs with is reported, not assumed.
"""

import os
import sys
import uuid
from datetime import date, timedelta

import httpx

P = os.environ.get("PLATFORM_URL", "http://localhost:8000/api/v1")
A = os.environ.get("AI_URL", "http://localhost:8100/api/v1")
PASSWORD = "correct horse battery staple"
DAY = (date.today() + timedelta(days=9)).isoformat()


class Person:
    def __init__(self, name: str):
        self.c = httpx.Client(timeout=60)
        self.email = f"{name}-{uuid.uuid4().hex[:6]}@example.com"
        self.c.post(
            f"{P}/auth/signup",
            json={"email": self.email, "password": PASSWORD, "full_name": name.title()},
        ).raise_for_status()
        r = self.c.post(f"{P}/auth/login", json={"email": self.email, "password": PASSWORD})
        r.raise_for_status()
        self.csrf = r.json()["csrf_token"]
        self.org = None

    def h(self):
        h = {"X-CSRF-Token": self.csrf}
        if self.org:
            h["X-Organization-Id"] = self.org
        return h

    def p(self, method, path, **kw):
        return self.c.request(method, f"{P}/{path}", headers=self.h(), **kw)

    def ai(self, method, path, **kw):
        # Same browser cookies, sent to the AI service (same-origin behind the proxy).
        return self.c.request(method, f"{A}/{path}", headers=self.h(), **kw)


def ok(label, r, status=(200, 201, 204)):
    status = (status,) if isinstance(status, int) else status
    if r.status_code not in status:
        print(f"FAIL {label}: {r.status_code} {r.text[:500]}")
        sys.exit(1)
    print(f"ok   {label}")
    return r.json() if r.content else None


def invite(admin: Person, name: str, role: str) -> Person:
    u = Person(name)
    inv = ok(
        f"invite {name}",
        admin.p(
            "POST",
            "organizations/current/invitations",
            json={"email": u.email, "roles": [{"role": role, "department_id": None}]},
        ),
    )
    ok(f"{name} accepts", u.p("POST", "invitations/accept", json={"token": inv["token"]}))
    u.org = admin.org
    return u


def main():
    admin = Person("admin")
    admin.org = ok(
        "create org",
        admin.p(
            "POST",
            "organizations",
            json={
                "name": "AI E2E",
                "slug": f"ai-e2e-{uuid.uuid4().hex[:6]}",
                "timezone": "Europe/Kyiv",
                "currency": "UAH",
            },
        ),
    )["id"]
    organizer = invite(admin, "organizer", "event_organizer")
    invite(admin, "approver", "finance_approver")
    for name, cap in (("Focus", 6), ("Atrium", 30), ("Hall", 80)):
        ok(
            f"room {name}",
            admin.p(
                "POST", "resources", json={"resource_type": "ROOM", "name": name, "capacity": cap}
            ),
        )
    v = ok(
        "vendor",
        admin.p(
            "POST",
            "food/vendors",
            json={
                "name": "Pizza Day",
                "kind": "RESTAURANT",
                "currency": "UAH",
                "delivery_fee_minor": 5000,
                "integration": "SIMULATED",
            },
        ),
    )
    for n, price in (("Margherita", 15000), ("Pepperoni", 18000), ("Truffle", 22000)):
        ok(
            f"menu {n}",
            admin.p("POST", f"food/vendors/{v['id']}/menu", json={"name": n, "price_minor": price}),
        )
    ok("expense category", admin.p("POST", "finance/categories", json={"name": "Events"}))

    st = ok("ai status", organizer.ai("GET", "ai/status"))
    print(f"     model: {st['model']}")
    ok(
        "ai rejects missing CSRF",
        organizer.c.post(
            f"{A}/ai/conversations", json={}, headers={"X-Organization-Id": admin.org}
        ),
        403,
    )
    ok(
        "upload policy",
        organizer.ai(
            "POST",
            "knowledge/documents",
            data={"title": "Meal policy", "kind": "POLICY"},
            files={
                "file": (
                    "meal.md",
                    (
                        b"# Meal policy\n\n## Team events\n"
                        b"The company pays for food at approved team "
                        b"events up to 300 UAH per person.\n"
                    ),
                )
            },
        ),
    )
    conv = ok("conversation", organizer.ai("POST", "ai/conversations", json={}))["id"]
    out = ok(
        "ask question",
        organizer.ai(
            "POST",
            f"ai/conversations/{conv}/messages",
            json={"content": "How much does the company pay for food at team events per person?"},
        ),
    )
    ans = out["message"]["data"]["answer"]
    assert ans["grounded"] and ans["citations"][0]["title"] == "Meal policy", ans
    print(f"     answer: {ans['answer']}")

    out = ok(
        "plan without details",
        organizer.ai(
            "POST",
            f"ai/conversations/{conv}/messages",
            json={"content": "Organize a team building with pizza, budget 6000 UAH"},
        ),
    )
    assert out["run"]["status"] == "NEEDS_INPUT", out["run"]
    out = ok(
        "follow-up",
        organizer.ai(
            "POST",
            f"ai/conversations/{conv}/messages",
            json={"content": f"{DAY} at 15:00, 20 people"},
        ),
    )
    run = out["run"]
    assert run["status"] == "AWAITING_CONFIRMATION", run
    print("     " + out["message"]["content"].replace("\n", "\n     "))
    act = run["action"]
    events = ok(
        "no event before confirmation", organizer.p("GET", "events", params={"mine": "true"})
    )
    assert events["total"] == 0, events
    done = ok(
        "confirm",
        organizer.ai(
            "POST", f"ai/actions/{act['id']}/confirm", json={"proposal_hash": act["proposal_hash"]}
        ),
    )
    assert done["status"] == "DONE", done
    for s in done["action"]["results"]["steps"]:
        print(f"     step {s['step']}: {s['status']} {s.get('platform_status') or ''}")
    ok(
        "second confirm refused",
        organizer.ai(
            "POST", f"ai/actions/{act['id']}/confirm", json={"proposal_hash": act["proposal_hash"]}
        ),
        409,
    )

    ev = ok("event on platform", organizer.p("GET", "events", params={"mine": "true"}))
    assert ev["total"] == 1 and ev["items"][0]["status"] == "PENDING_APPROVAL", ev
    eid = ev["items"][0]["id"]
    b = ok("booking on platform", organizer.p("GET", "bookings", params={"event_id": eid}))
    assert b["total"] == 1 and b["items"][0]["status"] == "CONFIRMED", b
    fs = ok("food session on platform", organizer.p("GET", "food/sessions"))
    assert len(fs) == 1 and fs[0]["event_id"] == eid, fs
    fr = ok(
        "expense request on platform",
        organizer.p("GET", "finance/requests", params={"event_id": eid}),
    )
    assert fr["total"] == 1 and fr["items"][0]["status"] == "PENDING_APPROVAL", fr
    assert fr["items"][0]["estimated_amount_minor"] == 18000 * 20 + 5000, fr
    print("E2E PASSED")


if __name__ == "__main__":
    main()
