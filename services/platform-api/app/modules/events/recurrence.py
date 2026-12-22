"""Recurrence expansion (an RFC 5545 RRULE subset), pure and time-zone aware.

Supported: FREQ = DAILY | WEEKLY | MONTHLY, INTERVAL >= 1, BYDAY (WEEKLY only,
0 = Monday .. 6 = Sunday), termination by COUNT or UNTIL (or neither: the caller
bounds the expansion by a horizon).

Occurrences keep their *local wall-clock* time in the series time zone, so a
09:00 meeting stays at 09:00 across daylight-saving changes (its UTC instant
moves). RFC 5545 rules for the two DST edge cases:
- a local time that does not exist (spring-forward gap) is shifted forward by
  the length of the gap (zoneinfo fold=0 semantics give exactly that);
- an ambiguous local time (fall-back overlap) uses the first instant (fold=0).
MONTHLY on a day that a month lacks (e.g. the 31st) skips that month (RFC 5545).

The occurrence identity ("recurrence id") is the local DATE of the original
start: FREQ is at most DAILY, so a series has at most one occurrence per local
date. The key never changes when an occurrence or the series time is moved.
"""

import calendar
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

FREQS = ("DAILY", "WEEKLY", "MONTHLY")
HARD_LIMIT = 1000  # safety net for unbounded rules


@dataclass(frozen=True)
class Rule:
    freq: str
    interval: int = 1
    by_weekday: tuple[int, ...] = ()
    count: int | None = None
    until: datetime | None = None  # aware; inclusive


@dataclass(frozen=True)
class Occurrence:
    index: int  # 0-based position in the series
    key: str  # recurrence id: original local date, ISO
    local_start: datetime  # naive, series time zone
    start: datetime  # aware UTC


def to_utc(local: datetime, tz: str) -> datetime:
    return local.replace(tzinfo=ZoneInfo(tz), fold=0).astimezone(UTC)


def _add_months(d: date, months: int) -> date | None:
    y, m = divmod(d.month - 1 + months, 12)
    y, m = d.year + y, m + 1
    if d.day > calendar.monthrange(y, m)[1]:
        return None
    return date(y, m, d.day)


def _local_candidates(rule: Rule, dtstart: datetime) -> Iterator[datetime]:
    t = dtstart.time()
    if rule.freq == "DAILY":
        d = dtstart.date()
        while True:
            yield datetime.combine(d, t)
            d += timedelta(days=rule.interval)
    elif rule.freq == "WEEKLY":
        days = sorted(set(rule.by_weekday)) or [dtstart.weekday()]
        week_start = dtstart.date() - timedelta(days=dtstart.weekday())
        while True:
            for wd in days:
                d = week_start + timedelta(days=wd)
                if d >= dtstart.date():
                    yield datetime.combine(d, t)
            week_start += timedelta(weeks=rule.interval)
    elif rule.freq == "MONTHLY":
        n = 0
        while True:
            dm = _add_months(dtstart.date(), n)
            if dm is not None:
                yield datetime.combine(dm, t)
            n += rule.interval
    else:
        raise ValueError(f"unsupported FREQ {rule.freq}")


def expand(
    rule: Rule,
    dtstart_local: datetime,
    tz: str,
    *,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int = HARD_LIMIT,
) -> list[Occurrence]:
    """All occurrences from dtstart up to the rule's end, `until` (aware, an
    expansion horizon) and `limit`, in order. Those before `since` count towards the
    rule's COUNT but are left out, so an old series does not use up `limit`."""
    out: list[Occurrence] = []
    for i, local in enumerate(_local_candidates(rule, dtstart_local)):
        if rule.count is not None and i >= rule.count:
            break
        if len(out) >= min(limit, HARD_LIMIT):
            break
        start = to_utc(local, tz)
        if rule.until is not None and start > rule.until:
            break
        if until is not None and start > until:
            break
        if since is not None and start < since:
            continue
        out.append(
            Occurrence(index=i, key=local.date().isoformat(), local_start=local, start=start)
        )
    return out
