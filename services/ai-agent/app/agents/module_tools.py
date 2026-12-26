"""Tools that installed modules declare, chosen by the model and run by code.

The model only picks a name from the caller's list and fills in declared parameters. Values
that do not fit their declared type count as missing, so the person is asked for them. Reads
run at once; a write becomes a proposal that the person confirms, like every other change.
"""

import json
from collections.abc import Mapping
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, Field

from app.platform.client import PlatformError, idempotency_key
from app.providers.llm import complete_json
from app.security.access import Access
from app.tools import catalog
from app.tools.catalog import DynamicTool, ToolContext, ToolParameter

INTENT = "module_tool"
MAX_ROWS = 10

SYSTEM = """TASK: select_module_tool
You decide whether one workplace request asks for one of the listed tools. You never run them.
Fields:
- "tool": the exact name of the tool that does what the user asks for, or null. Choose null for
  planning an event, looking for a free room, a question about company rules, or when unsure.
- "arguments": an object with the tool's parameters the user gave a value for. Dates are
  "YYYY-MM-DD", resolved against "today". Leave out what the user did not say; never guess.
If "prior" is present, the user may be answering a question about that tool: keep its name and
return the values they add or change. Reply with one JSON object."""


class Selection(BaseModel):
    tool: str | None = None
    arguments: dict[str, Any] = Field(default_factory=dict)


def offered(access: Access, tools: Mapping[str, DynamicTool]) -> dict[str, DynamicTool]:
    """Tools of additional modules. The four standard ones have their own graph nodes."""
    if not access.has("ai.use_tools", access.department_id):
        return {}
    return {n: t for n, t in tools.items() if t.module not in catalog.MODULE_IDS}


def discover(ctx: ToolContext) -> dict[str, DynamicTool]:
    """Asks the platform only if the organization has a module beyond the standard ones."""
    enabled = ctx.access.enabled_modules
    if enabled is not None and enabled <= set(catalog.MODULE_IDS):
        return {}
    return offered(ctx.access, catalog.discover_dynamic_tools(ctx.platform, ctx.access))


def select(
    message: str, *, now: datetime, tools: Mapping[str, DynamicTool], prior: dict | None
) -> dict[str, Any] | None:
    """{"intent": "module_tool", "tool", "arguments"}, or None if no tool fits."""
    if not tools:
        return None
    payload: dict[str, Any] = {
        "today": now.date().isoformat(),
        "weekday": now.strftime("%A"),
        "message": message,
        "tools": [
            {
                "name": t.name,
                "description": t.description,
                "parameters": [
                    {"name": p.name, "type": p.type, "description": p.description}
                    for p in t.parameters
                ],
            }
            for t in tools.values()
        ],
    }
    if prior:
        payload["prior"] = {"tool": prior["tool"], "arguments": prior["arguments"]}
    chosen = complete_json(SYSTEM, payload, Selection)
    tool = tools.get(chosen.tool or "")
    if tool is None:
        return None
    given = dict(prior["arguments"]) if prior and prior["tool"] == tool.name else {}
    given |= valid_arguments(tool, chosen.arguments)
    return {"intent": INTENT, "tool": tool.name, "arguments": given}


def valid_arguments(tool: DynamicTool, raw: Mapping[str, Any]) -> dict[str, Any]:
    out = {}
    for p in tool.parameters:
        try:
            value = _typed(p, raw.get(p.name))
            if value is not None and p.name in tool.path_params:
                catalog.validate_path_param(p.name, value)
        except ValueError:
            continue
        if value is not None:
            out[p.name] = value
    return out


def _typed(p: ToolParameter, value: Any) -> Any:
    if value is None or value == "":
        return None
    if p.type == "boolean":
        if isinstance(value, bool):
            return value
        raise ValueError("not a boolean")
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError("not a plain value")
    if p.type == "integer":
        number = float(value)
        if not number.is_integer():
            raise ValueError("not a whole number")
        return int(number)
    if p.type == "number":
        return float(value)
    text = str(value).strip()[:2000]
    if p.type == "date":
        return date.fromisoformat(text).isoformat()
    if p.type == "datetime":
        return datetime.fromisoformat(text).isoformat()
    return text or None


def missing(tool: DynamicTool, arguments: Mapping[str, Any]) -> list[ToolParameter]:
    return [p for p in tool.parameters if p.required and p.name not in arguments]


def split(tool: DynamicTool, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Arguments for `catalog.call_dynamic`: path placeholders, then query or body."""
    path = {k: v for k, v in arguments.items() if k in tool.path_params}
    rest = {k: v for k, v in arguments.items() if k not in tool.path_params}
    if tool.method == "GET":
        return {"path_params": path, "query_params": rest}
    return {"path_params": path, "body": rest}


def proposal(tool: DynamicTool, arguments: dict[str, Any], *, message: str) -> dict[str, Any]:
    return {
        "kind": INTENT,
        "tool": tool.name,
        "module": tool.module,
        "description": tool.description,
        "method": tool.method,
        "path": tool.path,
        "arguments": arguments,
        "parameters": {p.name: p.description for p in tool.parameters if p.name in arguments},
        "request": message[:500],
    }


def describe(p: dict[str, Any]) -> str:
    lines = [f"{p['description']}:"]
    lines += [f"- {p['parameters'][k]}: {v}" for k, v in p["arguments"].items()]
    return "\n".join([*lines, "Nothing has been changed yet. Confirm to run it."])


def run(
    ctx: ToolContext, tool: DynamicTool, arguments: Mapping[str, Any], action_id: str = ""
) -> Any:
    """`action_id` is the confirmation: only `execute` in the planner has one."""
    return catalog.call_dynamic(
        ctx,
        tool,
        **split(tool, arguments),
        idempotency_key=idempotency_key(action_id, tool.name) if action_id else None,
        confirmed=bool(action_id),
    )


def outcome_unknown(exc: Exception) -> bool:
    return isinstance(exc, PlatformError) and exc.status >= 500


def render(tool: DynamicTool, result: Any) -> str:
    """The module's own answer as text. No model rewrites it, so nothing can be made up."""
    rows = result.get("items", [result]) if isinstance(result, dict) else result
    if not isinstance(rows, list):
        return f"{tool.description}: {_scalar(rows)}"
    if not rows:
        return f"{tool.description}: nothing found."
    total = result.get("total", len(rows)) if isinstance(result, dict) else len(rows)
    lines = [f"{tool.description}:"] + [f"- {_line(r)}" for r in rows[:MAX_ROWS]]
    if isinstance(total, int) and total > MAX_ROWS:
        lines.append(f"Showing {MAX_ROWS} of {total}.")
    return "\n".join(lines)


def _line(row: Any) -> str:
    if not isinstance(row, dict):
        return _scalar(row)
    shown = {
        k: v
        for k, v in row.items()
        if v not in (None, "")
        and not isinstance(v, (dict, list))
        and k != "id"
        and not k.endswith(("_id", "_at"))
    }
    return "; ".join(f"{k.replace('_', ' ')}: {_scalar(v)}" for k, v in list(shown.items())[:6])


def _scalar(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return " ".join(text.split())[:200]
