"""Seed the synthetic demonstration companies through the public API.

    PLATFORM_URL=http://localhost:8000/api/v1 AI_URL=http://localhost:8100/api/v1 \
        uv run --project services/platform-api python data/seed/seed_demo.py

Everything goes through the same API the web app uses, so business rules, audit and
outbox apply. Safe to re-run: every object is looked up by its natural key (e-mail,
name, title) and created only when missing. Every record is demonstration data:
organizations are named "(DEMO)", slugs end in "-demo", people use *.example.com
addresses, free-text fields say "Synthetic demo data".

Safety: refuses non-local URLs unless --allow-remote is given, and refuses to touch
an organization whose slug matches but whose name does not say "(DEMO)".
Data: data/synthetic/*.json and data/synthetic/knowledge/**.md.
"""

import argparse
import json
import os
import sys
import uuid
from datetime import date, datetime, time, timedelta
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import httpx

ROOT = Path(__file__).resolve().parents[1] / "synthetic"
DEMO_NOTE = "Synthetic demo data."
P = os.environ.get("PLATFORM_URL", "http://localhost:8000/api/v1").rstrip("/")
A = os.environ.get("AI_URL", "http://localhost:8100/api/v1").rstrip("/")
# Demo-only password, documented in data/README.md; override with DEMO_PASSWORD.
PASSWORD = os.environ.get("DEMO_PASSWORD", "Demo-Password-2026!")


class SeedError(RuntimeError):
    pass


def log(msg: str) -> None:
    print(msg, flush=True)


class Person:
    """One signed-in browser-like session (cookie + CSRF + organization header)."""

    def __init__(self, email: str, name: str):
        self.email, self.name = email, name
        self.http = httpx.Client(timeout=60)
        self.csrf: str | None = None
        self.org: str | None = None
        self.user_id: str | None = None

    def _h(self, org: bool = True) -> dict:
        h = {"X-CSRF-Token": self.csrf} if self.csrf else {}
        if org and self.org:
            h["X-Organization-Id"] = self.org
        return h

    def call(self, method: str, path: str, *, ok=(200, 201, 204), base: str = P, org=True, **kw):
        headers = {**self._h(org), **kw.pop("headers", {})}
        r = self.http.request(method, f"{base}/{path}", headers=headers, **kw)
        if r.status_code not in ok:
            raise SeedError(f"{method} {path} as {self.email}: {r.status_code} {r.text[:300]}")
        return r.json() if r.content else None

    def get(self, path, **kw):
        return self.call("GET", path, **kw)

    def post(self, path, json=None, **kw):
        return self.call("POST", path, json=json, **kw)

    def sign_in(self) -> "Person":
        r = self.http.post(f"{P}/auth/login", json={"email": self.email, "password": PASSWORD})
        if r.status_code == 401:
            s = self.http.post(
                f"{P}/auth/signup",
                json={"email": self.email, "password": PASSWORD, "full_name": self.name},
            )
            if s.status_code not in (201, 409):
                raise SeedError(f"signup {self.email}: {s.status_code} {s.text[:200]}")
            r = self.http.post(f"{P}/auth/login", json={"email": self.email, "password": PASSWORD})
        if r.status_code != 200:
            raise SeedError(f"login {self.email}: {r.status_code} {r.text[:200]}")
        self.csrf = r.json()["csrf_token"]
        self.user_id = r.json()["user"]["id"]
        return self


def by(items, key, value):
    return next((x for x in items if x.get(key) == value), None)


def page_all(person: Person, path: str, **params) -> list:
    out, offset = [], 0
    while True:
        r = person.get(path, params={**params, "limit": 200, "offset": offset})
        out += r["items"]
        offset += len(r["items"])
        if not r["items"] or offset >= r["total"]:
            return out


class Company:
    def __init__(self, spec: dict, ai: bool):
        self.spec, self.ai = spec, ai
        self.tz = ZoneInfo(spec["organization"]["timezone"])
        self.currency = spec["organization"]["currency"]
        self.people: dict[str, Person] = {}
        self.dept: dict[str, str] = {}
        self.res: dict[str, str] = {}
        self.vendor_ids: dict[str, str] = {}
        self.cats: dict[str, str] = {}
        self.counts: dict[str, int] = {}

    def bump(self, what: str, n: int = 1):
        self.counts[what] = self.counts.get(what, 0) + n

    # ---------------------------------------------------------------- helpers
    def at(self, days: int, hh: int, mm: int = 0) -> str:
        d = date.today() + timedelta(days=days)
        return datetime.combine(d, time(hh, mm), self.tz).isoformat()

    def next_weekday(self, weekday: int, weeks_ahead: int = 1) -> int:
        """Days until `weekday` (0=Mon) at least `weeks_ahead` weeks from today."""
        today = date.today()
        delta = (weekday - today.weekday()) % 7 or 7
        return delta + 7 * (weeks_ahead - 1)

    def who(self, name: str) -> Person:
        return self.people[name]

    # ---------------------------------------------------------------- steps
    def organization(self) -> Person:
        o = self.spec["organization"]
        owner_spec = self.spec["people"][0]
        owner = Person(owner_spec["email"], owner_spec["name"]).sign_in()
        me = owner.get("auth/me", org=False)
        m = by(me["memberships"], "organization_slug", o["slug"])
        if m:
            owner.org = m["organization_id"]
            org = owner.get("organizations/current")
            if "(DEMO)" not in org["name"]:
                raise SeedError(f"Organization {o['slug']} exists and is not a demo organization")
            log(f"  organization exists: {org['name']}")
        else:
            org = owner.post("organizations", o, org=False)
            owner.org = org["id"]
            self.bump("organizations")
            log(f"  organization created: {org['name']}")
        self.people[owner_spec["name"]] = owner
        return owner

    def departments(self, owner: Person):
        have = {d["name"]: d["id"] for d in owner.get("departments")}
        for name in self.spec["departments"]:
            if name not in have:
                have[name] = owner.post("departments", {"name": name})["id"]
                self.bump("departments")
        self.dept = have

    def members(self, owner: Person):
        existing = {m["email"]: m for m in page_all(owner, "organizations/current/members")}
        for p in self.spec["people"]:
            roles = [
                {
                    "role": r["role"],
                    "department_id": self.dept[p["department"]] if r["scoped"] else None,
                }
                for r in p["roles"]
            ]
            if not any(r["role"] == "org_admin" for r in roles):
                roles.append({"role": "employee", "department_id": None})
            person = self.people.get(p["name"]) or Person(p["email"], p["name"]).sign_in()
            person.org = owner.org
            self.people[p["name"]] = person
            m = existing.get(p["email"])
            if m is None:
                inv = owner.post(
                    "organizations/current/invitations",
                    {
                        "email": p["email"],
                        "roles": roles,
                        "department_id": self.dept[p["department"]],
                    },
                    ok=(201, 409),
                )
                if "token" not in inv or not inv.get("token"):
                    log(f"  ! pending invitation for {p['email']} from an earlier run; skipped")
                    continue
                person.post("invitations/accept", {"token": inv["token"]}, org=False)
                self.bump("people")
            elif m["department_id"] != self.dept[p["department"]]:
                owner.call(
                    "PATCH",
                    f"organizations/current/members/{m['membership_id']}",
                    json={"department_id": self.dept[p["department"]]},
                )
        log(f"  people: {len(self.spec['people'])}")

    def resources(self, om: Person):
        have = {r["name"]: r["id"] for r in om.get("resources", params={"include_inactive": True})}
        for r in self.spec["resources"]:
            if r["name"] not in have:
                body = {**r, "description": DEMO_NOTE}
                have[r["name"]] = om.post("resources", body)["id"]
                self.bump("resources")
        self.res = have

    def vendors(self, om: Person):
        have = {
            v["name"]: v["id"] for v in om.get("food/vendors", params={"include_inactive": True})
        }
        for v in self.spec["vendors"]:
            if v["name"] not in have:
                body = {k: v[k] for k in ("name", "kind", "min_order_minor", "delivery_fee_minor")}
                have[v["name"]] = om.post("food/vendors", {**body, "currency": self.currency})["id"]
                self.bump("vendors")
            menu = {
                i["name"]
                for i in om.get(
                    f"food/vendors/{have[v['name']]}/menu", params={"include_unavailable": True}
                )
            }
            for name, cat, price, labels in v["menu"]:
                if name not in menu:
                    om.post(
                        f"food/vendors/{have[v['name']]}/menu",
                        {
                            "name": name,
                            "category": cat,
                            "price_minor": price,
                            "dietary_labels": labels,
                            "description": DEMO_NOTE,
                        },
                    )
                    self.bump("menu items")
        self.vendor_ids = have

    def finance_setup(self, fin: Person):
        have = {
            c["name"]: c["id"]
            for c in fin.get("finance/categories", params={"include_archived": True})
        }
        for c in self.spec["categories"]:
            if c not in have:
                have[c] = fin.post("finance/categories", {"name": c})["id"]
                self.bump("categories")
        self.cats = have
        policies = {p["name"] for p in fin.get("finance/policies")}
        for p in self.spec["policies"]:
            if p["name"] not in policies:
                fin.post("finance/policies", {**p, "currency": self.currency})
                self.bump("approval policies")
        today = date.today()
        q0 = date(today.year, 3 * ((today.month - 1) // 3) + 1, 1)
        q1 = date(q0.year + (q0.month + 3 > 12), (q0.month + 2) % 12 + 1, 1) - timedelta(days=1)
        budgets = {
            b["name"] for b in fin.get("finance/reports/budgets", params={"on": today.isoformat()})
        }
        for dept, limit in self.spec["budgets_quarter_minor"].items():
            name = f"{dept} {q0.year} Q{(q0.month - 1) // 3 + 1}"
            if name not in budgets:
                fin.post(
                    "finance/budgets",
                    {
                        "name": name,
                        "department_id": self.dept[dept],
                        "currency": self.currency,
                        "period_start": q0.isoformat(),
                        "period_end": q1.isoformat(),
                        "limit_minor": limit,
                    },
                )
                self.bump("budgets")

    def module_settings(self, owner: Person):
        if self.spec.get("require_approval_for_all_events"):
            owner.call(
                "PATCH", "modules/events", json={"settings": {"require_approval_for_all": True}}
            )

    def knowledge(self, uploader: Person):
        if not self.ai:
            log("  knowledge: AI service not reachable; skipped")
            return
        docs = {d["title"] for d in uploader.get("knowledge/documents", base=A)}
        for path in sorted((ROOT / self.spec["knowledge_dir"]).glob("*.md")):
            title = path.read_text(encoding="utf-8").splitlines()[0].lstrip("# ").strip()
            if title in docs:
                continue
            kind = "FAQ" if "faq" in path.stem else "POLICY"
            uploader.call(
                "POST",
                "knowledge/documents",
                base=A,
                files={"file": (path.name, path.read_bytes(), "text/markdown")},
                data={
                    "title": title,
                    "kind": kind,
                    "visibility": "ORGANIZATION",
                    "approved": "true",
                },
            )
            self.bump("knowledge documents")

    # ---------------------------------------------------------------- activity
    def template(self, p: Person, key: str) -> str:
        return by(p.get("event-templates"), "key", key)["id"]

    def my_events(self, p: Person) -> dict:
        return {e["title"]: e for e in page_all(p, "events", mine=True)}

    def event(
        self, p: Person, title: str, template_key: str, start: str, end: str, **extra
    ) -> dict:
        mine = self.my_events(p)
        if title in mine:
            return mine[title]
        body = {
            "title": title,
            "template_id": self.template(p, template_key),
            "starts_at": start,
            "ends_at": end,
            "description": f"{extra.pop('description', '')} {DEMO_NOTE}".strip(),
            **extra,
        }
        ev = p.post(
            "events",
            body,
            headers={"Idempotency-Key": f"seed-{uuid.uuid5(uuid.NAMESPACE_URL, title)}"},
        )
        self.bump("events")
        return ev

    def series(
        self, p: Person, title: str, template_key: str, start_local: str, rec: dict, **extra
    ):
        have = {s["title"]: s for s in p.get("event-series")}
        if title in have:
            return have[title]
        s = p.post(
            "event-series",
            {
                "title": title,
                "template_id": self.template(p, template_key),
                "start_local": start_local,
                "recurrence": rec,
                "description": DEMO_NOTE,
                **extra,
            },
        )
        p.post(f"event-series/{s['id']}/publish")
        self.bump("recurring series")
        return s

    def book(self, p: Person, resource: str, start: str, end: str, purpose: str, **extra):
        mine = page_all(p, "bookings", mine=True)
        if any(
            b["purpose"] == purpose and b["status"] in ("CONFIRMED", "PENDING_EXTERNAL")
            for b in mine
        ):
            return
        p.post(
            "bookings",
            {
                "resource_id": self.res[resource],
                "starts_at": start,
                "ends_at": end,
                "purpose": purpose,
                **extra,
            },
            ok=(201, 409),
        )
        self.bump("bookings")

    def expense(
        self,
        p: Person,
        title: str,
        category: str,
        amount_minor: int,
        *,
        submit=True,
        days=20,
        **extra,
    ):
        mine = {r["title"]: r for r in page_all(p, "finance/requests", mine=True)}
        if title in mine:
            return mine[title]
        r = p.post(
            "finance/requests",
            {
                "title": title,
                "category_id": self.cats[category],
                "estimated_amount_minor": amount_minor,
                "currency": self.currency,
                "expected_on": (date.today() + timedelta(days=days)).isoformat(),
                "description": DEMO_NOTE,
                **extra,
            },
        )
        self.bump("expense requests")
        return p.post(f"finance/requests/{r['id']}/submit") if submit else r


def seed_atlas(c: Company):
    owner = c.organization()
    c.departments(owner)
    c.members(owner)
    om, hr, hr2 = c.who("Marta Kostiuk"), c.who("Oksana Bondar"), c.who("Taras Hnatyuk")
    fin, eng_mgr = c.who("Andrii Savchuk"), c.who("Dmytro Lysenko")
    c.resources(om)
    c.vendors(om)
    c.finance_setup(fin)
    c.knowledge(owner)

    # Recurring events.
    first_monday = c.next_weekday(0)
    c.series(
        hr,
        "Monthly all-hands",
        "company_meeting",
        datetime.combine(date.today() + timedelta(days=first_monday), time(10, 0)).isoformat(),
        {"freq": "MONTHLY", "interval": 1, "count": 6},
        location_mode="HYBRID",
        location_text="Conference Hall",
        online_url="https://meet.example.com/atlas-all-hands",
        duration_minutes=60,
    )
    tue = c.next_weekday(1)
    c.series(
        eng_mgr,
        "Engineering weekly sync",
        "department_meeting",
        datetime.combine(date.today() + timedelta(days=tue), time(11, 0)).isoformat(),
        {"freq": "WEEKLY", "interval": 1, "by_weekday": [1], "count": 8},
        department_id=c.dept["Engineering"],
        location_mode="ONLINE",
        online_url="https://meet.example.com/atlas-eng-sync",
        duration_minutes=30,
    )

    # A training with registrations.
    d = c.next_weekday(2, 2)
    training = c.event(
        hr2,
        "Secure coding training",
        "training",
        c.at(d, 14),
        c.at(d, 16),
        capacity=20,
        location_mode="ONSITE",
        location_text="Conference Hall",
        description="Hands-on OWASP Top 10 session.",
    )
    if training["status"] == "DRAFT":
        c.book(
            hr2,
            "Conference Hall",
            c.at(d, 14),
            c.at(d, 16),
            "Secure coding training",
            event_id=training["id"],
        )
        hr2.post(
            f"events/{training['id']}/invitations", {"department_ids": [c.dept["Engineering"]]}
        )
        training = hr2.post(f"events/{training['id']}/publish")
    for i, name in enumerate(
        [
            "Sofiia Tkachenko",
            "Bohdan Kravets",
            "Yuliia Pavlenko",
            "Oleh Shevchuk",
            "Kateryna Marchuk",
            "Roman Zinchenko",
        ]
    ):
        c.who(name).post(
            f"events/{training['id']}/rsvp",
            {
                "status": ["ACCEPTED", "ACCEPTED", "TENTATIVE", "ACCEPTED", "DECLINED", "ACCEPTED"][
                    i
                ]
            },
        )

    # A team building that waits for HR approval, with its room and budget.
    d = c.next_weekday(4, 4)
    tb = c.event(
        hr,
        "Spring team building",
        "team_building",
        c.at(d, 15),
        c.at(d, 19),
        visibility="ORGANIZATION",
        location_mode="ONSITE",
        location_text="Conference Hall",
        capacity=35,
        description="Board games, quiz and dinner.",
    )
    if tb["status"] == "DRAFT":
        c.book(
            hr,
            "Conference Hall",
            c.at(d, 15),
            c.at(d, 19),
            "Spring team building",
            event_id=tb["id"],
        )
        c.expense(
            hr2,
            "Spring team building: dinner and games",
            "Team events",
            4500000,
            event_id=tb["id"],
            department_id=c.dept["HR"],
            days=d,
        )
        hr.post(f"events/{tb['id']}/submit")

    # A team lunch with an open group food order and some orders.
    d = c.next_weekday(4, 1)
    lunch = c.event(
        hr,
        "Friday team lunch",
        "team_lunch",
        c.at(d, 13),
        c.at(d, 14),
        visibility="ORGANIZATION",
        location_mode="ONSITE",
        location_text="Kitchen area",
    )
    if lunch["status"] == "DRAFT":
        lunch = hr.post(f"events/{lunch['id']}/publish")
    sessions = hr.get("food/sessions")
    fs = by(sessions, "title", "Friday team lunch: pizza")
    if fs is None:
        deadline = c.at(d - 1, 16) if d > 1 else c.at(d, 11)
        fs = hr.post(
            "food/sessions",
            {
                "title": "Friday team lunch: pizza",
                "event_id": lunch["id"],
                "vendor_ids": [c.vendor_ids["Pizza Napoli (demo)"]],
                "vendor_policy": "SINGLE",
                "funding": "MIXED",
                "company_allowance_minor": 25000,
                "deadline_at": deadline,
            },
            headers={"Idempotency-Key": "seed-atlas-friday-lunch"},
        )
        c.bump("food sessions")
        menu = {
            i["name"]: i["id"]
            for i in hr.get(f"food/vendors/{c.vendor_ids['Pizza Napoli (demo)']}/menu")
        }
        orders = {
            "Sofiia Tkachenko": [("Margherita 40 cm", 1)],
            "Nazar Ivanyshyn": [("Pepperoni 40 cm", 1)],
            "Olena Dovzhenko": [("Caesar salad", 1), ("Lemonade 1 l", 1)],
            "Taras Hnatyuk": [("Quattro formaggi 40 cm", 1)],
        }
        for name, lines in orders.items():
            c.who(name).call(
                "PUT",
                f"food/sessions/{fs['id']}/my-order",
                json={"lines": [{"menu_item_id": menu[n], "quantity": q} for n, q in lines]},
            )
        share = c.who("Bohdan Kravets")
        share.post(
            f"food/sessions/{fs['id']}/shared-items",
            {
                "menu_item_id": menu["Pepperoni 40 cm"],
                "quantity": 1,
                "shares": [
                    {"user_id": share.user_id},
                    {"user_id": c.who("Kateryna Marchuk").user_id},
                    {"user_id": c.who("Roman Zinchenko").user_id},
                ],
            },
        )

    # A draft corporate party.
    d = c.next_weekday(4, 8)
    c.event(
        hr,
        "Summer corporate party",
        "corporate_party",
        c.at(d, 18),
        c.at(d, 23),
        location_mode="ONSITE",
        location_text="Riverside venue (to be confirmed)",
        capacity=60,
    )

    # Room bookings by employees.
    d = c.next_weekday(0, 1)
    c.book(
        c.who("Sofiia Tkachenko"), "Kyiv meeting room", c.at(d, 10), c.at(d, 11), "Sprint planning"
    )
    c.book(
        c.who("Pavlo Stepanenko"), "Lviv meeting room", c.at(d, 15), c.at(d, 16), "Supplier call"
    )
    c.book(c.who("Bohdan Kravets"), "Focus booth", c.at(d + 1, 9), c.at(d + 1, 11), "Interview")
    c.book(
        c.who("Pavlo Stepanenko"), "Projector P1", c.at(d + 2, 13), c.at(d + 2, 15), "Client demo"
    )

    # Expense requests in several states.
    yuliia, oleh = c.who("Yuliia Pavlenko"), c.who("Oleh Shevchuk")
    r = c.expense(
        yuliia,
        "Conference ticket: PyCon UA",
        "Training",
        350000,
        department_id=c.dept["Engineering"],
    )
    if r["status"] == "PENDING_APPROVAL":
        eng_mgr.post(
            f"finance/requests/{r['id']}/approve",
            {"comment": "Approved, share notes with the team."},
        )
    r = c.expense(
        oleh,
        "Ergonomic chairs for the team",
        "Equipment",
        1800000,
        department_id=c.dept["Engineering"],
    )
    if r["status"] == "PENDING_APPROVAL" and r.get("approval_round") == 1:
        steps = [
            s
            for s in r.get("steps", [])
            if s["status"] == "PENDING" and s["role"] == "department_manager"
        ]
        if steps:
            eng_mgr.post(f"finance/requests/{r['id']}/approve", {"comment": "OK from Engineering."})
    r = c.expense(
        c.who("Kateryna Marchuk"),
        "Taxi to the airport",
        "Travel",
        120000,
        department_id=c.dept["Engineering"],
    )
    if r["status"] == "PENDING_APPROVAL":
        eng_mgr.post(
            f"finance/requests/{r['id']}/reject",
            {"comment": "Use the airport shuttle (travel policy)."},
        )
    c.expense(
        c.who("Roman Zinchenko"),
        "Offsite transport",
        "Team events",
        3000000,
        submit=False,
        department_id=c.dept["Engineering"],
    )


def seed_borealis(c: Company):
    owner = c.organization()
    c.departments(owner)
    c.members(owner)
    c.module_settings(owner)
    om, fin = c.who("Marek Wojcik"), c.who("Piotr Zielinski")
    c.resources(om)
    c.vendors(om)
    c.finance_setup(fin)
    c.knowledge(owner)
    d = c.next_weekday(2, 2)
    ev = c.event(
        owner,
        "Quarterly safety briefing",
        "company_meeting",
        c.at(d, 9),
        c.at(d, 10),
        location_mode="ONSITE",
        location_text="Warehouse briefing area",
    )
    if ev["status"] == "DRAFT":
        owner.post(f"events/{ev['id']}/submit")  # every event needs approval here
    c.expense(
        c.who("Ewa Kaminska"),
        "Forklift training",
        "Operations",
        240000,
        department_id=c.dept["Logistics"],
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument(
        "--allow-remote", action="store_true", help="allow a non-localhost PLATFORM_URL"
    )
    ap.add_argument("--only", choices=["atlas", "borealis"])
    args = ap.parse_args()
    host = urlparse(P).hostname
    if host not in ("localhost", "127.0.0.1", "::1", "platform-api") and not args.allow_remote:
        print(
            f"Refusing to seed {P}: not a local URL (use --allow-remote deliberately).",
            file=sys.stderr,
        )
        return 2
    try:
        ai = httpx.get(A.rsplit("/api/v1", 1)[0] + "/healthz", timeout=5).status_code == 200
    except httpx.HTTPError:
        ai = False
    for key, fn, file in (
        ("atlas", seed_atlas, "atlas-digital.json"),
        ("borealis", seed_borealis, "borealis-logistics.json"),
    ):
        if args.only and args.only != key:
            continue
        spec = json.loads((ROOT / file).read_text(encoding="utf-8"))
        c = Company(spec, ai)
        log(f"{spec['organization']['name']}:")
        fn(c)
        log(
            "  created this run: "
            + (", ".join(f"{v} {k}" for k, v in c.counts.items()) or "nothing (already seeded)")
        )
        log(
            f"  sign in as {spec['people'][0]['email']} (org admin), "
            "password: $DEMO_PASSWORD or the default from data/README.md"
        )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SeedError as e:
        print(f"seed failed: {e}", file=sys.stderr)
        sys.exit(1)
