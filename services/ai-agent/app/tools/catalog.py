"""The agent's tool catalog: an explicit allowlist of typed operations plus
strictly validated declarative tools discovered from enabled platform modules.

There is no generic HTTP, SQL, shell or file tool. Each built-in tool calls one fixed
platform path (ids are validated as UUIDs before they enter a path), declares
whether it changes state, and names the permission it needs. Dynamic tools declared
by enabled modules on GET /organizations/current/ai-tools are accepted ONLY if they
pass a strict declarative schema (allowed HTTP methods, /api/v1/ path prefix with no
traversal or scheme/host, UUID/slug placeholder validation, explicit side_effect,
module enablement, caller RBAC, and mandatory confirmation gate for writes). The
permission check here only fails fast; the platform re-authorizes every call with the
person's own session, and that answer is the one that counts.
"""

import logging
import re
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, cast, get_args

from sqlalchemy.orm import Session, sessionmaker

from app.errors import Forbidden
from app.models import ToolCall
from app.observability import TOOL_CALLS
from app.platform.client import PlatformClient, PlatformError
from app.security.access import Access

logger = logging.getLogger(__name__)

# Module ids as the platform registers them (pinned by tests/test_platform_contract.py).
EVENTS, BOOKING, FOOD, FINANCE = "events", "booking", "food", "finance"
MODULE_IDS = (EVENTS, BOOKING, FOOD, FINANCE)

AllowedMethod = Literal["GET", "POST", "PATCH", "DELETE"]
ALLOWED_METHODS: frozenset[str] = frozenset({"GET", "POST", "PATCH", "DELETE"})

_TOOL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,79}$")
_MODULE_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,49}$")
_PERM_RE = re.compile(r"^[a-z][a-z0-9_.-]{1,99}$")
_STATIC_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_PLACEHOLDER_RE = re.compile(r"^\{([a-z][a-z0-9_]{0,39})\}$")
_PARAM_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_SAFE_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


ParameterType = Literal["string", "integer", "number", "boolean", "date", "datetime"]


@dataclass(frozen=True)
class ToolParameter:
    name: str
    type: ParameterType
    description: str
    required: bool = True


@dataclass(frozen=True)
class DynamicTool:
    """Declarative tool registered by an enabled platform module."""

    name: str
    description: str
    method: AllowedMethod
    path: str  # platform-relative path (stripped of /api/v1), e.g. "/inventory/items/{item_id}"
    side_effect: Literal["read", "write"]
    permission: str | None
    module: str
    path_params: tuple[str, ...] = ()
    parameters: tuple[ToolParameter, ...] = ()


@dataclass
class ToolContext:
    access: Access
    platform: PlatformClient
    run_id: uuid.UUID
    sessions: sessionmaker[Session]
    db: Session | None = None  # for local read tools (knowledge search)
    dynamic_tools: dict[str, DynamicTool] = field(default_factory=dict)


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    side_effect: Literal["read", "write"]
    permission: str | None
    fn: Callable[..., Any]
    module: str | None = None


def _id(value: Any) -> str:
    return str(uuid.UUID(str(value)))


def validate_path_param(name: str, value: Any) -> str:
    """Validate a dynamic path placeholder as UUID (for id/*_id) or safe slug."""
    if value is None:
        raise ValueError(f"Missing required path parameter {name!r}")
    raw = str(value)
    if ".." in raw or "/" in raw or "\\" in raw:
        raise ValueError(f"Unsafe path parameter {name!r}")
    if name == "id" or name.endswith("_id"):
        return _id(raw)
    try:
        return _id(raw)
    except ValueError:
        if not _SAFE_SLUG_RE.fullmatch(raw):
            raise ValueError(
                f"Invalid path parameter {name!r}: must be a UUID or safe slug"
            ) from None
        return raw


def _parameters(name: str, raw: Any, path_params: list[str]) -> tuple[ToolParameter, ...]:
    if not isinstance(raw, list):
        raise ValueError(f"Tool {name!r} parameters must be a list")
    out: dict[str, ToolParameter] = {}
    for item in raw:
        if not isinstance(item, Mapping):
            raise ValueError(f"Invalid parameter in tool {name!r}")
        key, kind, text = item.get("name"), item.get("type"), item.get("description")
        if not isinstance(key, str) or not _PARAM_RE.fullmatch(key) or key in out:
            raise ValueError(f"Invalid parameter name in tool {name!r}: {key!r}")
        if kind not in get_args(ParameterType) or not isinstance(text, str) or not text.strip():
            raise ValueError(f"Invalid parameter {key!r} in tool {name!r}")
        out[key] = ToolParameter(
            name=key,
            type=cast(ParameterType, kind),
            description=text.strip()[:200],
            required=item.get("required") is not False or key in path_params,
        )
    # Declared before the SDK had parameters: the placeholder is all that is known.
    for key in path_params:
        out.setdefault(key, ToolParameter(key, "string", key.replace("_", " ")))
    return tuple(out.values())


def validate_dynamic_tool(raw: Mapping[str, Any]) -> DynamicTool:
    """Validate a declarative tool entry from GET /organizations/current/ai-tools.

    Raises ValueError on any unsafe or malformed field.
    """
    if not isinstance(raw, Mapping):
        raise ValueError("Tool declaration must be an object")

    name = raw.get("name")
    if not isinstance(name, str) or not _TOOL_NAME_RE.fullmatch(name):
        raise ValueError(f"Invalid dynamic tool name: {name!r}")

    module_id = raw.get("module_id") or raw.get("module")
    if not isinstance(module_id, str) or not _MODULE_ID_RE.fullmatch(module_id):
        raise ValueError(f"Invalid module_id for tool {name!r}: {module_id!r}")

    method_raw = raw.get("method")
    if not isinstance(method_raw, str) or method_raw.upper() not in ALLOWED_METHODS:
        raise ValueError(f"Unsupported HTTP method for tool {name!r}: {method_raw!r}")
    method = cast(AllowedMethod, method_raw.upper())

    expected_side_effect: Literal["read", "write"] = "read" if method == "GET" else "write"
    declared_side_effect = raw.get("side_effect")
    if declared_side_effect is not None and declared_side_effect != expected_side_effect:
        raise ValueError(
            f"Tool {name!r} side_effect {declared_side_effect!r} mismatches method {method}"
        )

    raw_path = raw.get("path")
    if not isinstance(raw_path, str):
        raise ValueError(f"Tool {name!r} missing string path")
    if any(bad in raw_path for bad in ("..", "//", "://", "?", "#", "\\", "\n", "\r", "\t", " ")):
        raise ValueError(f"Unsafe path in tool {name!r}: {raw_path!r}")
    if not raw_path.startswith("/api/v1/"):
        raise ValueError(f"Tool {name!r} path must start with /api/v1/: {raw_path!r}")

    rel_path = raw_path.removeprefix("/api/v1")
    segments = rel_path.split("/")[1:]  # skip leading empty segment before first '/'
    if not segments or any(not seg for seg in segments):
        raise ValueError(f"Invalid path segments in tool {name!r}: {raw_path!r}")

    path_params: list[str] = []
    for seg in segments:
        if seg in (".", ".."):
            raise ValueError(f"Path traversal segment in tool {name!r}")
        if m := _PLACEHOLDER_RE.fullmatch(seg):
            param = m.group(1)
            if param in path_params:
                raise ValueError(f"Duplicate path placeholder {param!r} in tool {name!r}")
            path_params.append(param)
        elif not _STATIC_SEGMENT_RE.fullmatch(seg):
            raise ValueError(f"Invalid path segment {seg!r} in tool {name!r}")

    perm = raw.get("required_permission")
    if perm is not None:
        if not isinstance(perm, str) or not _PERM_RE.fullmatch(perm):
            raise ValueError(f"Invalid required_permission in tool {name!r}: {perm!r}")

    desc = raw.get("description")
    if not isinstance(desc, str) or not desc.strip():
        raise ValueError(f"Tool {name!r} must provide a non-empty description")

    return DynamicTool(
        name=name,
        description=desc.strip()[:300],
        method=method,
        path=rel_path,
        side_effect=expected_side_effect,
        permission=perm,
        module=module_id,
        path_params=tuple(path_params),
        parameters=_parameters(name, raw.get("parameters") or [], path_params),
    )


def parse_dynamic_tools(raw_items: Sequence[Mapping[str, Any]]) -> dict[str, DynamicTool]:
    """Validate a list of tool declarations, dropping invalid ones or built-in shadows."""
    discovered: dict[str, DynamicTool] = {}
    for item in raw_items:
        try:
            tool = validate_dynamic_tool(item)
        except ValueError as exc:
            logger.warning("Ignoring invalid dynamic AI tool declaration: %s", exc)
            continue
        if tool.name in TOOLS:
            logger.warning("Ignoring dynamic AI tool %r that shadows built-in tool", tool.name)
            continue
        discovered[tool.name] = tool
    return discovered


def discover_dynamic_tools(platform: PlatformClient, access: Access) -> dict[str, DynamicTool]:
    """Fetch and validate enabled module tools from GET /organizations/current/ai-tools."""
    try:
        raw = platform.get("/organizations/current/ai-tools")
    except PlatformError as exc:
        logger.warning(
            "Could not fetch dynamic AI tools from platform (%s %s)", exc.status, exc.code
        )
        return {}
    if not isinstance(raw, list):
        return {}
    parsed = parse_dynamic_tools(raw)
    allowed: dict[str, DynamicTool] = {}
    for name, tool in parsed.items():
        if not access.module_enabled(tool.module):
            continue
        if tool.permission and not access.has(
            tool.permission, access.department_id, any_department=True
        ):
            continue
        allowed[name] = tool
    return allowed


def _search_policies(ctx: ToolContext, query: str) -> list[dict[str, Any]]:
    from app.retrieval.search import search

    if ctx.db is None:
        raise RuntimeError("Database session is required for policy search")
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


def available_tools(
    access: Access,
    *,
    dynamic_tools: Mapping[str, DynamicTool] | Sequence[DynamicTool] | None = None,
) -> list[dict[str, Any]]:
    """Built-in tools plus validated dynamic module tools allowed by the caller's
    enabled organization modules and permissions."""
    out: list[dict[str, Any]] = []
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
                "dynamic": False,
            }
        )
    dyn_iter: Sequence[DynamicTool] = (
        list(dynamic_tools.values())
        if isinstance(dynamic_tools, Mapping)
        else list(dynamic_tools or ())
    )
    seen = {item["name"] for item in out}
    for dt in dyn_iter:
        if dt.name in seen:
            continue
        if not access.module_enabled(dt.module):
            continue
        if dt.permission and not access.has(dt.permission, access.department_id):
            continue
        seen.add(dt.name)
        out.append(
            {
                "name": dt.name,
                "description": dt.description,
                "side_effect": dt.side_effect,
                "module": dt.module,
                "permission": dt.permission,
                "method": dt.method,
                "path": f"/api/v1{dt.path}",
                "dynamic": True,
            }
        )
    return out


_SUMMARY_KEYS = ("id", "status", "name", "title")


def _summarize_args(kwargs: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in kwargs.items():
        if k == "body" and isinstance(v, dict):
            out[k] = {bk: bv for bk, bv in v.items() if bk not in ("description",)}
        elif k in ("path_params", "query_params") and isinstance(v, dict):
            out[k] = {
                pk: (pv[:200] if isinstance(pv, str) else pv)
                for pk, pv in v.items()
                if isinstance(pv, (str, int, float, bool)) or pv is None
            }
        elif isinstance(v, (str, int, float, bool)) or v is None:
            out[k] = v if not isinstance(v, str) else v[:200]
    return out


def _summarize_result(result: Any) -> str:
    if isinstance(result, list):
        return f"{len(result)} item(s)"
    if isinstance(result, dict):
        return ", ".join(f"{k}={result[k]}" for k in _SUMMARY_KEYS if k in result)[:500]
    return ""


def _target_department(ctx: ToolContext, kwargs: dict[str, Any]) -> uuid.UUID | None:
    body = kwargs.get("body")
    if isinstance(body, dict) and body.get("department_id"):
        try:
            return uuid.UUID(str(body["department_id"]))
        except ValueError:
            return None
    return ctx.access.department_id


def _render_dynamic_path(tool: DynamicTool, path_params: Mapping[str, Any] | None) -> str:
    params = path_params or {}
    rendered = tool.path
    for param_name in tool.path_params:
        safe_val = validate_path_param(param_name, params.get(param_name))
        rendered = rendered.replace(f"{{{param_name}}}", safe_val, 1)
    if "{" in rendered or "}" in rendered:
        raise ValueError(f"Unresolved placeholder in path {rendered!r}")
    return rendered


def call_dynamic(
    ctx: ToolContext,
    tool: DynamicTool | str,
    *,
    path_params: dict[str, Any] | None = None,
    query_params: dict[str, Any] | None = None,
    body: Any = None,
    idempotency_key: str | None = None,
    confirmed: bool = False,
) -> Any:
    """Invoke a validated dynamic module tool with RBAC, module gating, confirmation gate,
    and full ai.tool_calls tracing."""
    resolved = ctx.dynamic_tools[tool] if isinstance(tool, str) else tool
    trace_args: dict[str, Any] = {
        "module": resolved.module,
        "method": resolved.method,
        "path_params": path_params,
        "query_params": query_params,
        "body": body,
    }
    if not ctx.access.has("ai.use_tools", ctx.access.department_id):
        _trace_raw(
            ctx,
            resolved.name,
            resolved.side_effect,
            trace_args,
            "DENIED",
            None,
            "missing permission ai.use_tools",
            0,
            metric_tool=f"dynamic:{resolved.module}",
        )
        raise Forbidden("Missing permission ai.use_tools")
    if not ctx.access.module_enabled(resolved.module):
        _trace_raw(
            ctx,
            resolved.name,
            resolved.side_effect,
            trace_args,
            "DENIED",
            None,
            f"module {resolved.module} disabled",
            0,
            metric_tool=f"dynamic:{resolved.module}",
        )
        raise Forbidden(
            f"Module {resolved.module} is disabled for this organization", code="module_disabled"
        )
    if resolved.permission and not ctx.access.has(
        resolved.permission, _target_department(ctx, {"body": body})
    ):
        _trace_raw(
            ctx,
            resolved.name,
            resolved.side_effect,
            trace_args,
            "DENIED",
            None,
            f"missing permission {resolved.permission}",
            0,
            metric_tool=f"dynamic:{resolved.module}",
        )
        raise Forbidden(f"Missing permission {resolved.permission}")
    if resolved.side_effect == "write" and not confirmed:
        _trace_raw(
            ctx,
            resolved.name,
            resolved.side_effect,
            trace_args,
            "DENIED",
            None,
            "confirmation required for dynamic write tool",
            0,
            metric_tool=f"dynamic:{resolved.module}",
        )
        raise Forbidden(
            f"Dynamic write tool {resolved.name!r} requires explicit user confirmation",
            code="confirmation_required",
        )

    started = time.monotonic()
    try:
        rendered_path = _render_dynamic_path(resolved, path_params)
        clean_params = (
            {k: v for k, v in query_params.items() if v is not None} if query_params else None
        )
        result = ctx.platform.request(
            resolved.method,
            rendered_path,
            params=clean_params,
            json=body,
            idempotency_key=idempotency_key,
        )
    except PlatformError as exc:
        _trace_raw(
            ctx,
            resolved.name,
            resolved.side_effect,
            trace_args,
            "ERROR",
            None,
            f"{exc.status} {exc.code}: {exc.message}",
            started,
            metric_tool=f"dynamic:{resolved.module}",
        )
        raise
    except Exception as exc:
        _trace_raw(
            ctx,
            resolved.name,
            resolved.side_effect,
            trace_args,
            "ERROR",
            None,
            type(exc).__name__,
            started,
            metric_tool=f"dynamic:{resolved.module}",
        )
        raise
    _trace_raw(
        ctx,
        resolved.name,
        resolved.side_effect,
        trace_args,
        "OK",
        _summarize_result(result),
        None,
        started,
        metric_tool=f"dynamic:{resolved.module}",
    )
    return result


def call(ctx: ToolContext, name: str, **kwargs: Any) -> Any:
    if name not in TOOLS and name in ctx.dynamic_tools:
        return call_dynamic(ctx, ctx.dynamic_tools[name], **kwargs)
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
    kwargs: dict[str, Any],
    status: str,
    summary: str | None,
    error: str | None,
    started: float,
) -> None:
    _trace_raw(ctx, tool.name, tool.side_effect, kwargs, status, summary, error, started)


def _trace_raw(
    ctx: ToolContext,
    tool_name: str,
    side_effect: str,
    kwargs: dict[str, Any],
    status: str,
    summary: str | None,
    error: str | None,
    started: float,
    *,
    metric_tool: str | None = None,
) -> None:
    duration = int((time.monotonic() - started) * 1000) if started else 0
    TOOL_CALLS.labels(tool=metric_tool or tool_name, result=status.lower()).inc()
    with ctx.sessions() as db:  # own transaction: traces survive a failed run
        db.add(
            ToolCall(
                run_id=ctx.run_id,
                organization_id=ctx.access.organization_id,
                user_id=ctx.access.user_id,
                tool=tool_name[:80],
                side_effect=side_effect,
                status=status,
                args=_summarize_args(kwargs),
                result_summary=summary,
                error=(error or "")[:500] or None,
                duration_ms=max(duration, 0),
            )
        )
        db.commit()
