"""SemVer 2.0 versions and range constraints for modules.

Parsing and precedence come from the `semver` library. This file only adds the
comma-separated range (`>=1.0.0,<2.0.0`), which the library does not provide.
"""

import re

from semver import Version

_CLAUSE = re.compile(r"^(>=|<=|==|!=|>|<)\s*(\S+)$")


def parse_version(raw: str) -> Version:
    try:
        return Version.parse(raw)
    except (ValueError, TypeError):
        raise ValueError(
            f"Invalid semantic version: {raw!r} (expected MAJOR.MINOR.PATCH[-pre][+build])"
        ) from None


def parse_constraint(raw: str) -> list[tuple[str, Version]]:
    """Split a range into clauses. An empty range or clause is an error, not "any"."""
    clauses: list[tuple[str, Version]] = []
    for part in raw.split(","):
        m = _CLAUSE.match(part.strip())
        if m is None:
            raise ValueError(f"Unsupported version constraint {raw!r} (clause {part.strip()!r})")
        clauses.append((m.group(1), parse_version(m.group(2))))
    return clauses


def satisfies(version: str, constraint: str) -> bool:
    """True when `version` meets every clause of `constraint`.

    A pre-release matches only a range that names a pre-release of the same
    MAJOR.MINOR.PATCH: `2.0.0-rc.1` sorts below `2.0.0`, yet `<2.0.0` is written to
    keep the 2.x API out. npm and Cargo apply the same rule.
    """
    current = parse_version(version)
    clauses = parse_constraint(constraint)
    if current.prerelease and not any(
        target.prerelease and target.finalize_version() == current.finalize_version()
        for _, target in clauses
    ):
        return False
    return all(_holds(op, current.compare(target)) for op, target in clauses)


def _holds(op: str, order: int) -> bool:
    return {
        ">=": order >= 0,
        "<=": order <= 0,
        ">": order > 0,
        "<": order < 0,
        "==": order == 0,
        "!=": order != 0,
    }[op]
