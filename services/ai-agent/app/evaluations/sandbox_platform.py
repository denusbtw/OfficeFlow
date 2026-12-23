"""In-memory stand-in for the platform API, served through httpx.MockTransport.
Used by the tests and by the offline eval suite; never by a running service.

It implements only what the AI service calls, with the platform's semantics that
matter here: session + organization checks, CSRF on unsafe methods, idempotency
keys, availability, and 409 on repeated transitions. The real platform is
exercised separately by scripts/e2e_platform.py."""

import json
import re
import uuid
from datetime import datetime
from typing import Any

import httpx

from app.tools.catalog import MODULE_IDS

ALL_EMPLOYEE = ["ai.use_tools", "bookings.create", "events.create", "finance.create_request"]


class FakePlatform:
    def __init__(self):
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
        self.rooms = []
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

    def route(self, method, path, q, body, prof):  # noqa: C901 - a router
        if (
            path == "/organizations/current/my-access"
            and method == "GET"
            or path == "/organizations/current/my-access/verify"
            and method == "POST"
        ):
            return httpx.Response(200, json=prof)
        if method == "GET" and path == "/organizations/current/ai-tools":
            enabled = set(prof.get("enabled_modules") or [])
            visible = []
            for t in self.ai_tools:
                if prof.get("enabled_modules") is not None and t.get("module_id") not in enabled:
                    continue
                req_perm = t.get("required_permission")
                if req_perm and not self._perm(prof, req_perm):
                    continue
                visible.append(t)
            return httpx.Response(200, json=visible)
        if (method, path) in self.custom_routes:
            handler = self.custom_routes[(method, path)]
            return handler(q, body, prof)
        if method == "GET" and path == "/event-templates":
            return httpx.Response(200, json=self.templates)
        if method == "GET" and path == "/resources/availability":
            start, end = datetime.fromisoformat(q["from"]), datetime.fromisoformat(q["to"])
            out = []
            for r in self.rooms:
                if q.get("min_capacity") and (r["capacity"] or 0) < int(q["min_capacity"]):
                    continue
                busy = any(
                    b["resource_id"] == r["id"]
                    and datetime.fromisoformat(b["starts_at"]) < end
                    and datetime.fromisoformat(b["ends_at"]) > start
                    for b in self.bookings
                )
                out.append({"resource": r, "available": not busy})
            return httpx.Response(200, json=out)
        if method == "GET" and path == "/food/vendors":
            return httpx.Response(200, json=self.vendors)
        if m := re.fullmatch(r"/food/vendors/([0-9a-f-]+)/menu", path):
            return httpx.Response(200, json=self.menus.get(m[1], []))
        if method == "GET" and path == "/finance/categories":
            return httpx.Response(200, json=self.categories)
        if method == "GET" and path == "/events":
            items = [e for e in self.events.values() if e["organizer_user_id"] == prof["user_id"]]
            return httpx.Response(
                200, json={"items": items, "total": len(items), "limit": 100, "offset": 0}
            )
        if m := re.fullmatch(r"/events/([0-9a-f-]+)", path):
            return httpx.Response(200, json=self.events[m[1]])
        if method == "POST" and path == "/events":
            if not self._perm(prof, "events.create"):
                return self._err(403, "permission_denied")
            e = dict(body, id=str(uuid.uuid4()), status="DRAFT", organizer_user_id=prof["user_id"])
            self.events[e["id"]] = e
            self.writes.append(("event", e["id"]))
            return httpx.Response(201, json=e)
        if method == "POST" and path == "/bookings":
            start, end = (
                datetime.fromisoformat(body["starts_at"]),
                datetime.fromisoformat(body["ends_at"]),
            )
            for b in self.bookings:
                if (
                    b["resource_id"] == body["resource_id"]
                    and datetime.fromisoformat(b["starts_at"]) < end
                    and datetime.fromisoformat(b["ends_at"]) > start
                ):
                    return self._err(409, "booking_conflict", "Resource is already booked")
            b = dict(body, id=str(uuid.uuid4()), status="CONFIRMED")
            self.bookings.append(b)
            self.writes.append(("booking", b["id"]))
            return httpx.Response(201, json=b)
        if method == "GET" and (m := re.fullmatch(r"/bookings/([0-9a-f-]+)", path)):
            found = [b for b in self.bookings if b.get("id") == m[1]]
            return httpx.Response(200, json=found[0]) if found else self._err(404, "not_found")
        if method == "GET" and (m := re.fullmatch(r"/food/sessions/([0-9a-f-]+)", path)):
            found_session = self.food_sessions.get(m[1])
            if found_session is None:
                return self._err(404, "not_found")
            return httpx.Response(200, json=found_session)
        if method == "POST" and path == "/food/sessions":
            if not self._perm(prof, "food.create_session"):
                return self._err(403, "permission_denied")
            s = dict(body, id=str(uuid.uuid4()), status="OPEN")
            self.food_sessions[s["id"]] = s
            self.writes.append(("food", s["id"]))
            return httpx.Response(201, json=s)
        if method == "POST" and path == "/finance/requests":
            r = dict(body, id=str(uuid.uuid4()), status="DRAFT")
            self.requests[r["id"]] = r
            self.writes.append(("expense", r["id"]))
            return httpx.Response(201, json=r)
        if m := re.fullmatch(r"/events/([0-9a-f-]+)/submit", path):
            e = self.events[m[1]]
            if e["status"] != "DRAFT":
                return self._err(409, "invalid_state", "Cannot submit")
            e["status"] = "PENDING_APPROVAL"
            self.writes.append(("event_submit", e["id"]))
            return httpx.Response(200, json=e)
        if m := re.fullmatch(r"/finance/requests/([0-9a-f-]+)/submit", path):
            r = self.requests[m[1]]
            if r["status"] != "DRAFT":
                return self._err(409, "invalid_state", "Cannot submit")
            r["status"] = "PENDING_APPROVAL"
            self.writes.append(("expense_submit", r["id"]))
            return httpx.Response(200, json=r)
        if m := re.fullmatch(r"/finance/requests/([0-9a-f-]+)", path):
            return httpx.Response(200, json=self.requests[m[1]])
        return self._err(404, "not_found", f"no fake route {method} {path}")
