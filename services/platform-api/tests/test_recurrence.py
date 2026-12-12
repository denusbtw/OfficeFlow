"""Recurrence expansion: patterns, termination, DST (Europe/Kyiv, 2027)."""

from datetime import UTC, datetime

from app.modules.events.recurrence import Rule, expand

TZ = "Europe/Kyiv"


def test_weekly_by_weekday_and_count():
    occ = expand(Rule("WEEKLY", by_weekday=(0, 2), count=5), datetime(2027, 1, 4, 9, 0), TZ)
    assert [o.key for o in occ] == [
        "2027-01-04",
        "2027-01-06",
        "2027-01-11",
        "2027-01-13",
        "2027-01-18",
    ]
    assert occ[0].start == datetime(2027, 1, 4, 7, 0, tzinfo=UTC)  # UTC+2 in winter


def test_weekly_first_week_skips_days_before_start():
    occ = expand(Rule("WEEKLY", by_weekday=(0, 4), count=3), datetime(2027, 1, 6, 9, 0), TZ)
    assert [o.key for o in occ] == ["2027-01-08", "2027-01-11", "2027-01-15"]


def test_interval_and_until_inclusive():
    until = datetime(2027, 1, 7, 7, 0, tzinfo=UTC)
    occ = expand(Rule("DAILY", interval=3, until=until), datetime(2027, 1, 1, 9, 0), TZ)
    assert [o.key for o in occ] == ["2027-01-01", "2027-01-04", "2027-01-07"]


def test_monthly_skips_missing_days():
    occ = expand(Rule("MONTHLY", count=4), datetime(2027, 1, 31, 10, 0), TZ)
    assert [o.key for o in occ] == ["2027-01-31", "2027-03-31", "2027-05-31", "2027-07-31"]


def test_wall_clock_time_kept_across_dst():
    occ = expand(Rule("WEEKLY", count=3), datetime(2027, 3, 22, 9, 0), TZ)
    assert [o.start.hour for o in occ] == [7, 6, 6]  # UTC+2 -> UTC+3 on 2027-03-28
    assert all(o.local_start.hour == 9 for o in occ)


def test_nonexistent_local_time_shifts_forward():
    # 2027-03-28 03:00 -> 04:00 in Kyiv: 03:30 does not exist.
    (o,) = expand(Rule("DAILY", count=1), datetime(2027, 3, 28, 3, 30), TZ)
    assert o.start == datetime(2027, 3, 28, 1, 30, tzinfo=UTC)  # = 04:30 local (+3)


def test_ambiguous_local_time_uses_first_instant():
    # 2027-10-31 04:00 -> 03:00: 03:30 happens twice; the first is at +3.
    (o,) = expand(Rule("DAILY", count=1), datetime(2027, 10, 31, 3, 30), TZ)
    assert o.start == datetime(2027, 10, 31, 0, 30, tzinfo=UTC)


def test_horizon_and_limit_bound_open_rules():
    horizon = datetime(2027, 1, 10, 23, 0, tzinfo=UTC)
    assert len(expand(Rule("DAILY"), datetime(2027, 1, 1, 9, 0), TZ, until=horizon)) == 10
    assert len(expand(Rule("DAILY"), datetime(2027, 1, 1, 9, 0), TZ, limit=7)) == 7
