"""In-memory stand-in for the platform API, served through httpx.MockTransport.
Used by the tests and by the offline eval suite; never by a running service.

It implements only what the AI service calls, with the platform's semantics that
matter here: session + organization checks, CSRF on unsafe methods, idempotency
keys, availability, and 409 on repeated transitions. The real platform is
exercised separately by scripts/e2e_platform.py."""

import json
import re
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any

import httpx

from app.tools.catalog import MODULE_IDS

ALL_EMPLOYEE = ["ai.use_tools", "bookings.create", "events.create", "finance.create_request"]


class FakePlatform:
    def __init__(self) -> None:
        self.org_id = str(uuid.uuid4())
        self.sessions: dict[str, dict] = {}
        self.csrf: dict[str, str] = {}
        self.templates = [
            {
                "id": str(uuid.uuid4()),
                "organization_id": None,
                "key": "team_building",
                "name": "Team building",
                "category": "team_building",
                "description": "",
                "capabilities": ["booking", "finance", "rsvp"],
                "requires_approval": True,
                "default_duration_minutes": 240,
                "default_visibility": "DEPARTMENT",
                "version": 1,
                "archived": False,
            }
        ]
        self.rooms: list[dict] = []
        self.bookings: list[dict] = []
        self.vendors: list[dict] = []
        self.menus: dict[str, list[dict]] = {}
        self.categories = [{"id": str(uuid.uuid4()), "name": "Events", "archived": False}]
        self.events: dict[str, dict] = {}
        self.food_sessions: dict[str, dict] = {}
        self.requests: dict[str, dict] = {}
        self.idem: dict[tuple, dict] = {}
        self.writes: list[tuple[str, str]] = []
        self.fail_once: dict[str, Exception | int] = {}
        self.ai_tools: list[dict] = []
        self.custom_routes: dict[tuple[str, str], Any] = {}

    # ------------------------------------------------------------------ setup
    def user(
        self,
        perms,
        *,
        roles=None,
        department_id=None,
        department_permissions=None,
        enabled_modules=MODULE_IDS,  # like the real platform, always reported
        org_id=None,
    ) -> tuple[str, str, str]:
        token, csrf, uid = uuid.uuid4().hex, uuid.uuid4().hex, str(uuid.uuid4())
        prof = {
            "user_id": uid,
            "organization_id": org_id or self.org_id,
            "timezone": "Europe/Kyiv",
            "currency": "UAH",
            "membership_kind": "MEMBER",
            "department_id": department_id,
            "roles": roles or [{"role": "employee", "department_id": None}],
            "organization_permissions": sorted(perms),
            "department_permissions": department_permissions or [],
            "is_token": False,
        }
        if enabled_modules is not None:
            prof["enabled_modules"] = sorted(enabled_modules)
        self.sessions[token] = prof
        self.csrf[token] = csrf
        return token, csrf, uid

    def room(self, name, capacity):
        r = {
            "id": str(uuid.uuid4()),
            "resource_type": "ROOM",
            "name": name,
            "description": "",
            "location": None,
            "capacity": capacity,
            "max_booking_minutes": 600,
            "status": "ACTIVE",
            "calendar_mode": "INTERNAL",
            "calendar_connection_id": None,
            "external_calendar_id": None,
            "last_pulled_at": None,
        }
        self.rooms.append(r)
        return r

    def vendor(self, name, prices, fee=0):
        v = {
            "id": str(uuid.uuid4()),
            "name": name,
            "kind": "RESTAURANT",
            "currency": "UAH",
            "min_order_minor": 0,
            "delivery_fee_minor": fee,
            "integration": "MANUAL",
            "status": "ACTIVE",
        }
        self.vendors.append(v)
        self.menus[v["id"]] = [
            {
                "id": str(uuid.uuid4()),
                "vendor_id": v["id"],
                "category": "x",
                "name": f"dish {i}",
                "description": "",
                "price_minor": p,
                "dietary_labels": [],
                "available": True,
            }
            for i, p in enumerate(prices)
        ]
        return v

    def book(self, room, starts_at, ends_at):
        self.bookings.append(
            {"resource_id": room["id"], "starts_at": starts_at, "ends_at": ends_at}
        )

    # ------------------------------------------------------------------ transport
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def _err(self, status, code, message="error"):
        return httpx.Response(
            status, json={"error": {"code": code, "message": message, "details": None}}
        )

    def handle(self, request: httpx.Request) -> httpx.Response:
        token = request.headers.get("cookie", "").partition("of_session=")[2].split(";")[0]
        prof = self.sessions.get(token)
        if prof is None:
            return self._err(401, "unauthenticated", "Not signed in")
        if request.headers.get("x-organization-id") != prof["organization_id"]:
            return self._err(404, "not_found", "Organization not found")
        if request.method != "GET" and request.headers.get("x-csrf-token") != self.csrf[token]:
            return self._err(403, "csrf_failed", "CSRF token missing or invalid")
        path = request.url.path.removeprefix("/api/v1")
        key = f"{request.method} {path}"
        for pattern, exc in list(self.fail_once.items()):
            if re.fullmatch(pattern, key):
                del self.fail_once[pattern]
                if isinstance(exc, int):
                    return self._err(exc, "injected", "injected failure")
                raise exc
        body = json.loads(request.content) if request.content else None
        q = dict(request.url.params)
        idem = request.headers.get("idempotency-key")
        if idem and (prof["user_id"], path, idem) in self.idem:
            return httpx.Response(
                201,
                json=self.idem[(prof["user_id"], path, idem)],
                headers={"Idempotent-Replayed": "true"},
            )
        resp = self.route(request.method, path, q, body, prof)
        if idem and resp.status_code == 201:
            self.idem[(prof["user_id"], path, idem)] = resp.json()
        return resp

    def _perm(self, prof, perm):
        return perm in prof["organization_permissions"]

    def route(self, method, path, q, body, prof):
        if custom := self.custom_routes.get((method, path)):
            return custom(q, body, prof)
        for verb, pattern, handler in _ROUTES:
            if verb == method and (m := re.fullmatch(pattern, path)):
                return handler(self, *m.groups(), q=q, body=body, prof=prof)
        return self._err(404, "not_found", f"no fake route {method} {path}")

    def _my_access(self, *, prof, **_):
        return httpx.Response(200, json=prof)

    def _ai_tools(self, *, prof, **_):
        enabled = prof.get("enabled_modules")
        visible = [
            t
            for t in self.ai_tools
            if (enabled is None or t.get("module_id") in enabled)
            and (not t.get("required_permission") or self._perm(prof, t["required_permission"]))
        ]
        return httpx.Response(200, json=visible)

    def _busy(self, resource_id, starts_at, ends_at) -> bool:
        start, end = datetime.fromisoformat(starts_at), datetime.fromisoformat(ends_at)
        return any(
            b["resource_id"] == resource_id
            and datetime.fromisoformat(b["starts_at"]) < end
            and datetime.fromisoformat(b["ends_at"]) > start
            for b in self.bookings
        )

    def _availability(self, *, q, **_):
        least = int(q.get("min_capacity") or 0)
        rooms = [r for r in self.rooms if (r["capacity"] or 0) >= least]
        return httpx.Response(
            200,
            json=[
                {"resource": r, "available": not self._busy(r["id"], q["from"], q["to"])}
                for r in rooms
            ],
        )

    def _my_events(self, *, prof, **_):
        items = [e for e in self.events.values() if e["organizer_user_id"] == prof["user_id"]]
        return httpx.Response(
            200, json={"items": items, "total": len(items), "limit": 100, "offset": 0}
        )

    def _made(self, kind, body, **fields) -> dict:
        made = dict(body, id=str(uuid.uuid4()), **fields)
        self.writes.append((kind, made["id"]))
        return made

    def _create_event(self, *, body, prof, **_):
        if not self._perm(prof, "events.create"):
            return self._err(403, "permission_denied")
        e = self._made("event", body, status="DRAFT", organizer_user_id=prof["user_id"])
        self.events[e["id"]] = e
        return httpx.Response(201, json=e)

    def _create_booking(self, *, body, **_):
        if self._busy(body["resource_id"], body["starts_at"], body["ends_at"]):
            return self._err(409, "booking_conflict", "Resource is already booked")
        b = self._made("booking", body, status="CONFIRMED")
        self.bookings.append(b)
        return httpx.Response(201, json=b)

    def _create_food_session(self, *, body, prof, **_):
        if not self._perm(prof, "food.create_session"):
            return self._err(403, "permission_denied")
        s = self._made("food", body, status="OPEN")
        self.food_sessions[s["id"]] = s
        return httpx.Response(201, json=s)

    def _create_request(self, *, body, **_):
        r = self._made("expense", body, status="DRAFT")
        self.requests[r["id"]] = r
        return httpx.Response(201, json=r)

    def _found(self, item):
        return httpx.Response(200, json=item) if item else self._err(404, "not_found")

    def _submit(self, kind, item):
        if item["status"] != "DRAFT":
            return self._err(409, "invalid_state", "Cannot submit")
        item["status"] = "PENDING_APPROVAL"
        self.writes.append((kind, item["id"]))
        return httpx.Response(200, json=item)


_ID = "([0-9a-f-]+)"
_ROUTES: list[tuple[str, str, Callable[..., httpx.Response]]] = [
    ("GET", "/organizations/current/my-access", FakePlatform._my_access),
    ("POST", "/organizations/current/my-access/verify", FakePlatform._my_access),
    ("GET", "/organizations/current/ai-tools", FakePlatform._ai_tools),
    ("GET", "/event-templates", lambda p, **_: httpx.Response(200, json=p.templates)),
    ("GET", "/resources/availability", FakePlatform._availability),
    ("GET", "/food/vendors", lambda p, **_: httpx.Response(200, json=p.vendors)),
    (
        "GET",
        f"/food/vendors/{_ID}/menu",
        lambda p, vendor, **_: httpx.Response(200, json=p.menus.get(vendor, [])),
    ),
    ("GET", "/finance/categories", lambda p, **_: httpx.Response(200, json=p.categories)),
    ("GET", "/events", FakePlatform._my_events),
    ("POST", "/events", FakePlatform._create_event),
    ("GET", f"/events/{_ID}", lambda p, i, **_: p._found(p.events.get(i))),
    ("POST", f"/events/{_ID}/submit", lambda p, i, **_: p._submit("event_submit", p.events[i])),
    ("POST", "/bookings", FakePlatform._create_booking),
    (
        "GET",
        f"/bookings/{_ID}",
        lambda p, i, **_: p._found(next((b for b in p.bookings if b.get("id") == i), None)),
    ),
    ("POST", "/food/sessions", FakePlatform._create_food_session),
    ("GET", f"/food/sessions/{_ID}", lambda p, i, **_: p._found(p.food_sessions.get(i))),
    ("POST", "/finance/requests", FakePlatform._create_request),
    ("GET", f"/finance/requests/{_ID}", lambda p, i, **_: p._found(p.requests.get(i))),
    (
        "POST",
        f"/finance/requests/{_ID}/submit",
        lambda p, i, **_: p._submit("expense_submit", p.requests[i]),
    ),
]
