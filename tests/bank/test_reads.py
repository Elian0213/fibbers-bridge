"""When a bank is read: the planned times, a manual read, a restart and the clock changing."""

from __future__ import annotations

from datetime import datetime, timedelta
from itertools import pairwise
from zoneinfo import ZoneInfo

import pytest

from custom_components.fibbers_bridge.finance import reads

ZONE = ZoneInfo("Europe/Amsterdam")


def at(moment: str) -> datetime:
    return datetime.fromisoformat(moment).replace(tzinfo=ZONE)


def after(moment: str, **more) -> str:
    """The next read, on the clock."""
    found = reads.next_read(at(moment), timedelta(minutes=4), **more)
    return found.astimezone(ZONE).strftime("%d %H:%M")


@pytest.mark.parametrize(
    ("last", "expected"),
    [
        ("2031-03-03 09:04", "03 13:04"),
        ("2031-03-03 13:04", "03 20:04"),
        ("2031-03-03 20:04", "04 09:04"),
        ("2031-03-03 12:30", "03 20:04"),  # by hand: 13:04 is within the hour
        (
            "2031-03-03 11:59",
            "03 13:04",
        ),  # a read by hand before 12:00 never costs the one of 13:00
        ("2031-03-03 16:00", "03 20:04"),
        ("2031-03-03 02:00", "03 09:04"),
        # The nights the clock changes: 30 March forward, 26 October back.
        ("2031-03-29 20:04", "30 09:04"),
        ("2031-03-30 09:04", "30 13:04"),
        ("2031-10-25 20:04", "26 09:04"),
        ("2031-10-26 09:04", "26 13:04"),
    ],
)
def test_the_planned_times(last: str, expected: str) -> None:
    assert after(last) == expected


@pytest.mark.parametrize(
    ("last", "hours", "expected"),
    [
        ("2031-03-03 08:00", 6, "03 14:00"),
        ("2031-03-03 20:00", 6, "04 08:00"),  # 02:00 is in the night
        ("2031-03-03 18:00", 6, "04 08:00"),  # and so is midnight
        ("2031-03-03 10:00", 24, "04 10:00"),
        ("2031-03-03 16:00", 7, "03 23:00"),
        ("2031-03-29 20:00", 6, "30 08:00"),
        ("2031-10-25 20:00", 6, "26 08:00"),
    ],
)
def test_an_interval_set_by_hand_skips_the_night(last: str, hours: int, expected: str) -> None:
    assert after(last, hours=hours) == expected


@pytest.mark.parametrize("hours", [None, 6])
def test_after_the_fourth_read_the_next_is_tomorrow(hours: int | None) -> None:
    assert after("2031-03-03 14:00", hours=hours, full=True) == (
        "04 09:04" if hours is None else "04 08:00"
    )


@pytest.mark.parametrize("hours", [None, 6, 7, 11, 24])
@pytest.mark.parametrize("start", ["2031-03-28 09:04", "2031-10-24 09:04"])
def test_at_most_four_a_day_and_never_at_night(start: str, hours: int | None) -> None:
    moments = [at(start)]
    for _ in range(20):
        moments.append(
            reads.next_read(moments[-1], timedelta(minutes=4), hours=hours).astimezone(ZONE)
        )
    days = [moment.date() for moment in moments]
    assert max(days.count(day) for day in days) <= 4
    assert all(moment.hour >= 8 for moment in moments)
    assert all(b.timestamp() - a.timestamp() >= 3600 for a, b in pairwise(moments))


def test_the_spread_is_the_entry_s_own() -> None:
    found = {reads.spread(f"entry-{n}") for n in range(50)}
    assert reads.spread("entry-1") == reads.spread("entry-1")
    assert len(found) > 3 and all(timedelta(0) <= one < timedelta(minutes=10) for one in found)
