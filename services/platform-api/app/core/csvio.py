"""CSV in and out, shared by the modules.

Out: cells that a spreadsheet would run as a formula are prefixed with an
apostrophe. In: header names are matched case-insensitively, unknown and missing
columns are refused, and every bad row is reported at once with its line number.
"""

import csv
import io
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from app.core.errors import UnprocessableEntity

MAX_ROWS = 1000
MAX_REPORTED_ERRORS = 100
_FORMULA = ("=", "+", "-", "@")


class CsvImportIn(BaseModel):
    """The file's text. JSON rather than multipart: the same CSRF, size and error
    handling as every other request, and nothing is written to disk."""

    model_config = {"extra": "forbid"}
    csv: str = Field(min_length=1, max_length=900_000)
    dry_run: bool = False


class CsvImportOut(BaseModel):
    dry_run: bool
    created: int
    updated: int = 0


def _formula(s: str) -> bool:
    return s.startswith(("\t", "\r")) or s.lstrip().startswith(_FORMULA)


def safe(value: Any) -> str:
    s = "" if value is None else str(value)
    return "'" + s if _formula(s) else s


def unsafe(value: str) -> str:
    """Undo `safe`, so a file exported here imports back unchanged."""
    return value[1:] if value[:1] == "'" and _formula(value[1:]) else value


def dump(header: Sequence[str], rows: Iterable[Sequence[Any]]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    for row in rows:
        w.writerow([safe(c) if isinstance(c, str) or c is None else c for c in row])
    return buf.getvalue()


def _describe(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        return "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors())
    return str(exc)


def parse[R](
    text: str,
    *,
    required: Sequence[str],
    optional: Sequence[str] = (),
    convert: Callable[[dict[str, str]], R],
) -> list[tuple[int, R]]:
    """(line number, converted row) pairs. `convert` raises ValueError (pydantic's
    ValidationError included) for a bad row. All or nothing."""
    text = text.removeprefix("\ufeff")
    first = text.split("\n", 1)[0]
    # Spreadsheets in a Ukrainian locale write semicolons.
    delimiter = max(",;\t", key=first.count)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    errors: list[dict[str, Any]] = []
    out: list[tuple[int, R]] = []
    try:
        header = [h.strip().lower() for h in next(reader, [])]
        missing = [c for c in required if c not in header]
        unknown = [h for h in header if h not in (*required, *optional)]
        if missing or unknown or len(set(header)) != len(header):
            raise UnprocessableEntity(
                "The CSV header does not match",
                code="csv_header_invalid",
                details={
                    "missing": missing,
                    "unknown": unknown,
                    "expected": [*required, *optional],
                },
            )
        for cells in reader:
            line = reader.line_num
            if not any(c.strip() for c in cells):
                continue
            if len(out) + len(errors) >= MAX_ROWS:
                raise UnprocessableEntity(
                    f"At most {MAX_ROWS} rows per file", code="csv_too_many_rows"
                )
            if len(cells) != len(header):
                errors.append({"line": line, "message": f"expected {len(header)} columns"})
                continue
            try:
                row = {h: unsafe(c.strip()) for h, c in zip(header, cells, strict=True)}
                out.append((line, convert(row)))
            except ValueError as exc:
                errors.append({"line": line, "message": _describe(exc)})
    except csv.Error as exc:
        errors.append({"line": reader.line_num, "message": f"malformed CSV: {exc}"})
    raise_rows(errors)
    if not out:
        raise UnprocessableEntity("The CSV file has no rows", code="csv_empty")
    return out


def raise_rows(errors: list[dict[str, Any]]) -> None:
    if errors:
        raise UnprocessableEntity(
            f"{len(errors)} row(s) cannot be imported; nothing was changed",
            code="csv_rows_invalid",
            details={"errors": errors[:MAX_REPORTED_ERRORS], "total_errors": len(errors)},
        )
