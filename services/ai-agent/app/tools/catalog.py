"""The agent's tool catalog: an explicit allowlist of typed operations.

There is no generic HTTP, SQL, shell or file tool. Each tool calls one fixed
platform path (ids are validated as UUIDs before they enter a path), declares
whether it changes state, and names the permission it needs. The permission
check here only fails fast; the platform re-authorizes every call with the
person's own session, and that answer is the one that counts.
"""

import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy.orm import Session, sessionmaker

from app.errors import Forbidden
from app.models import ToolCall
from app.observability import TOOL_CALLS
from app.platform.client import PlatformClient, PlatformError
from app.security.access import Access

# Module ids as the platform registers them (pinned by tests/test_platform_contract.py).
EVENTS, BOOKING, FOOD, FINANCE = "events", "booking", "food", "finance"
MODULE_IDS = (EVENTS, BOOKING, FOOD, FINANCE)


@dataclass
class ToolContext:
    access: Access
    platform: PlatformClient
    run_id: uuid.UUID
    sessions: sessionmaker
    db: Session | None = None  # for local read tools (knowledge search)


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    side_effect: Literal["read", "write"]
    permission: str | None
    fn: Callable[..., Any]
    module: str | None = None


def _id(value) -> str:
    return str(uuid.UUID(str(value)))


def _search_policies(ctx: ToolContext, query: str):
    from app.retrieval.search import search

    hits = search(ctx.db, ctx.access, query, top_k=3)
    return [
        {
            "document_id": str(h.document_id),
            "title": h.title,
            "section": h.section,
            "version_no": h.version_no,
            "snippet": h.text[:300],
        }
        for h in hits
    ]


TOOLS: dict[str, Tool] = {
    t.name: t
    for t in [
        # ------------------------------------------------------------ read-only
        Tool(
            "get_current_user_permissions",
            "Effective permissions of the signed-in user",
            "read",
            None,
            lambda ctx: sorted(ctx.access.organization_permissions),
        ),
        Tool(
            "search_company_policies",
            "Authorized search in company documents",
            "read",
            None,
            _search_policies,
        ),
        Tool(
            "list_event_templates",
            "Event templates of the organization",
            "read",
            None,
            lambda ctx: ctx.platform.get("/event-templates"),
            module=EVENTS,
        ),
        Tool(
            "find_available_rooms",
            "Rooms and whether they are free in a period",
            "read",
            None,
            lambda ctx, starts_at, ends_at, min_capacity=None: ctx.platform.get(
                "/resources/availability",
                **{
                    "from": starts_at,
                    "to": ends_at,
                    "resource_type": "ROOM",
                    "min_capacity": min_capacity,
                },
            ),
            module=BOOKING,
        ),
        Tool(
            "get_food_vendors",
            "Food vendors",
            "read",
            None,
            lambda ctx: ctx.platform.get("/food/vendors"),
            module=FOOD,
        ),
        Tool(
            "get_vendor_menu",
            "Menu of one vendor",
            "read",
            None,
            lambda ctx, vendor_id: ctx.platform.get(f"/food/vendors/{_id(vendor_id)}/menu"),
            module=FOOD,
        ),
        Tool(
            "list_finance_categories",
            "Expense categories",
            "read",
            None,
            lambda ctx: ctx.platform.get("/finance/categories"),
            module=FINANCE,
        ),
        Tool(
            "list_my_events",
            "Events organised by the user in a period",
            "read",
            None,
            lambda ctx, starts_from, starts_to: ctx.platform.get(
                "/events", mine="true", **{"from": starts_from, "to": starts_to}, limit=100
            ),
            module=EVENTS,
        ),
        Tool(
            "get_event_details",
            "One event",
            "read",
            None,
            lambda ctx, event_id: ctx.platform.get(f"/events/{_id(event_id)}"),
            module=EVENTS,
        ),
        Tool(
            "get_expense_request",
            "One expense request",
            "read",
            None,
            lambda ctx, request_id: ctx.platform.get(f"/finance/requests/{_id(request_id)}"),
            module=FINANCE,
        ),
        Tool(
            "get_booking",
            "One booking",
            "read",
            None,
            lambda ctx, booking_id: ctx.platform.get(f"/bookings/{_id(booking_id)}"),
            module=BOOKING,
        ),
        Tool(
            "get_food_session",
            "One food-order session",
            "read",
            None,
            lambda ctx, session_id: ctx.platform.get(f"/food/sessions/{_id(session_id)}"),
            module=FOOD,
        ),
        # ------------------------------------------------------------ drafts
        Tool(
            "create_event_draft",
            "Create an event in DRAFT",
            "write",
            "events.create",
            lambda ctx, body, key: ctx.platform.post("/events", body, idempotency_key=key),
            module=EVENTS,
        ),
        Tool(
            "prepare_booking_request",
            "Reserve a room for the event",
            "write",
            "bookings.create",
            lambda ctx, body, key: ctx.platform.post("/bookings", body, idempotency_key=key),
            module=BOOKING,
        ),
        Tool(
            "prepare_food_session",
            "Open a food-order session for the event",
            "write",
            "food.create_session",
            lambda ctx, body, key: ctx.platform.post("/food/sessions", body, idempotency_key=key),
            module=FOOD,
        ),
        Tool(
            "prepare_expense_request",
            "Create an expense request in DRAFT",
            "write",
            "finance.create_request",
            lambda ctx, body, key: ctx.platform.post(
                "/finance/requests", body, idempotency_key=key
            ),
            module=FINANCE,
        ),
        # ------------------------------------------------------------ controlled actions
        Tool(
            "submit_event_for_approval",
            "Send the event to its approvers",
            "write",
            "events.create",
            lambda ctx, event_id: ctx.platform.post(f"/events/{_id(event_id)}/submit", {}),
            module=EVENTS,
        ),
        Tool(
            "submit_expense_request",
            "Send the expense request to Finance approval",
            "write",
            "finance.create_request",
            lambda ctx, request_id: ctx.platform.post(
                f"/finance/requests/{_id(request_id)}/submit"
            ),
            module=FINANCE,
        ),
    ]
}


def available_tools(access: Access) -> list[dict]:
    """Tools of the static allowlist that the caller's organization modules and
    permissions allow. The platform's /ai-tools listing is descriptive only and is
    deliberately not turned into callable tools."""
    out = []
    for t in TOOLS.values():
        if t.module and not access.module_enabled(t.module):
            continue
        if t.permission and not access.has(t.permission, access.department_id):
            continue
        out.append(
            {
                "name": t.name,
                "description": t.description,
                "side_effect": t.side_effect,
                "module": t.module,
                "permission": t.permission,
            }
        )
    return out


_SUMMARY_KEYS = ("id", "status", "name", "title")


def _summarize_args(kwargs: dict) -> dict:
    out = {}
    for k, v in kwargs.items():
        if k == "body" and isinstance(v, dict):
            out[k] = {bk: bv for bk, bv in v.items() if bk not in ("description",)}
        elif isinstance(v, (str, int, float, bool)) or v is None:
            out[k] = v if not isinstance(v, str) else v[:200]
    return out


def _summarize_result(result) -> str:
    if isinstance(result, list):
        return f"{len(result)} item(s)"
    if isinstance(result, dict):
        return ", ".join(f"{k}={result[k]}" for k in _SUMMARY_KEYS if k in result)[:500]
    return ""


def _target_department(ctx: ToolContext, kwargs: dict) -> uuid.UUID | None:
    body = kwargs.get("body")
    if isinstance(body, dict) and body.get("department_id"):
        try:
            return uuid.UUID(str(body["department_id"]))
        except ValueError:
            return None
    return ctx.access.department_id


def call(ctx: ToolContext, name: str, **kwargs):
    tool = TOOLS[name]  # KeyError: the model can never name a tool that is not listed
    if tool.module and not ctx.access.module_enabled(tool.module):
        _trace(ctx, tool, kwargs, "DENIED", None, f"module {tool.module} disabled", 0)
        raise Forbidden(
            f"Module {tool.module} is disabled for this organization", code="module_disabled"
        )
    if tool.permission and not ctx.access.has(tool.permission, _target_department(ctx, kwargs)):
        _trace(ctx, tool, kwargs, "DENIED", None, f"missing permission {tool.permission}", 0)
        raise Forbidden(f"Missing permission {tool.permission}")
    started = time.monotonic()
    try:
        result = tool.fn(ctx, **kwargs)
    except PlatformError as exc:
        _trace(ctx, tool, kwargs, "ERROR", None, f"{exc.status} {exc.code}: {exc.message}", started)
        raise
    except Exception as exc:
        _trace(ctx, tool, kwargs, "ERROR", None, type(exc).__name__, started)
        raise
    _trace(ctx, tool, kwargs, "OK", _summarize_result(result), None, started)
    return result


def _trace(
    ctx: ToolContext,
    tool: Tool,
    kwargs: dict,
    status: str,
    summary: str | None,
    error: str | None,
    started: float,
) -> None:
    duration = int((time.monotonic() - started) * 1000) if started else 0
    TOOL_CALLS.labels(tool=tool.name, result=status.lower()).inc()
    with ctx.sessions() as db:  # own transaction: traces survive a failed run
        db.add(
            ToolCall(
                run_id=ctx.run_id,
                organization_id=ctx.access.organization_id,
                user_id=ctx.access.user_id,
                tool=tool.name,
                side_effect=tool.side_effect,
                status=status,
                args=_summarize_args(kwargs),
                result_summary=summary,
                error=(error or "")[:500] or None,
                duration_ms=max(duration, 0),
            )
        )
        db.commit()
