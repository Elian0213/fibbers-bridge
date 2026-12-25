"""When to read the bank, and which day a read makes complete.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
import hashlib

READ_TIMES = (time(9), time(13), time(20))
NIGHT_ENDS = time(8)  # a read before this is moved to it
READ_GAP = timedelta(hours=1)
SPREAD_MINUTES = 10
# ING books the card payments of the day before somewhere between 05:00 and 12:00.
BOOKED_BY = time(12)


def spread(entry_id: str) -> timedelta:
    """This entry's minutes after the planned time, so not everyone reads at once. Only after:
    a read by hand before `BOOKED_BY` is then never within the hour of the one of 13:00."""
    return timedelta(
        minutes=int(hashlib.sha256(entry_id.encode()).hexdigest(), 16) % SPREAD_MINUTES
    )


def next_read(
    last: datetime, spread: timedelta, *, hours: int | None = None, full: bool = False
) -> datetime:
    """The first read after the one at `last` (local time): at a planned time, or with `hours`
    that much later but not at night. `full`: the day of `last` had all the reads it gets."""
    tomorrow = datetime.combine(last.date() + timedelta(days=1), time(), last.tzinfo)
    # In UTC: local times with the same zone subtract as if the clock never changes.
    earliest = last.astimezone(UTC) + (timedelta(hours=hours) if hours else READ_GAP)
    if full:
        earliest = max(earliest, tomorrow.astimezone(UTC))
    if hours:
        local = earliest.astimezone(last.tzinfo)
        morning = datetime.combine(local.date(), NIGHT_ENDS, last.tzinfo)
        return max(earliest, morning.astimezone(UTC))
    planned = (
        datetime.combine(last.date() + timedelta(days=n), moment, last.tzinfo).astimezone(UTC)
        + spread
        for n in range(3)
        for moment in READ_TIMES
    )
    return next(moment for moment in planned if moment >= earliest)


def complete_until(read: datetime, booked: datetime | None, *, waiting: bool = False) -> date:
    """The last day a read at `read` (local time) has all payments of; `booked` is when the bank
    was first seen to have booked the payments of the day before, `waiting` whether some of them
    aren't yet."""
    all_in = booked is not None and booked.date() == read.date() and booked <= read and not waiting
    done = read.time() >= BOOKED_BY or all_in
    return read.date() - timedelta(days=1 if done else 2)
