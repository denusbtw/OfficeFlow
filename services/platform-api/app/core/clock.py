"""Dates and times as people in the organization see them."""

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo


def local_today(timezone: str) -> date:
    return datetime.now(UTC).astimezone(ZoneInfo(timezone)).date()


def local_time(moment: datetime, timezone: str) -> str:
    """2026-03-01 14:30 (Europe/Kyiv)"""
    return f"{moment.astimezone(ZoneInfo(timezone)):%Y-%m-%d %H:%M} ({timezone})"


def local_period(start: datetime, end: datetime, timezone: str) -> str:
    """2026-03-01 14:30 – 15:30 (Europe/Kyiv), with the second date only if it differs."""
    zone = ZoneInfo(timezone)
    first, last = start.astimezone(zone), end.astimezone(zone)
    until = f"{last:%H:%M}" if first.date() == last.date() else f"{last:%Y-%m-%d %H:%M}"
    return f"{first:%Y-%m-%d %H:%M} – {until} ({timezone})"
