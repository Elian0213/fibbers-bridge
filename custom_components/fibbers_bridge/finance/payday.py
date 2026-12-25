"""Pay periods from the day the salary actually arrived.

A period starts on the booking date of a salary. The next payday is predicted
from a `PaydayRule`: a day of the month, moved off weekends and public holidays,
with an optional December rule. An override date (an input_datetime the user
sets when they know better) wins, and a salary that is later than predicted
keeps the period open with `late` set.

Holidays come in as an `is_holiday(date)` callable, so this module needs neither
Home Assistant nor a holiday library. No Home Assistant imports; unit-tested
directly.
"""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

# A second salary this close to the previous one (holiday pay, a correction)
# doesn't start a new period.
MIN_PERIOD_DAYS = 12

SHIFTS = ("auto", "previous", "next", "none")
DECEMBER_WEEKDAYS = ("none", "friday")

HolidayCheck = Callable[[date], bool]


def no_holidays(_: date) -> bool:
    return False


@dataclass(slots=True, frozen=True)
class PaydayRule:
    """When the salary is due.

    `day` of the month (clamped to the month's length). A weekend day or holiday
    moves it to the working day before (`previous`) or after (`next`), or not at
    all (`none`); `auto` leaves that to the salaries that came (`income.learned`) and
    is `previous` until they say something. December can use another day (`december_day`, 0 = `day`) and
    `december_weekday="friday"`: the last Friday on or before that day.
    """

    day: int = 25
    shift: str = "previous"
    december_day: int = 0
    december_weekday: str = "none"


DEFAULT_RULE = PaydayRule()


def clamped(year: int, month: int, day: int) -> date:
    """`day` of a month, clamped to its length; months past 12 or below 1 roll the year."""
    year += (month - 1) // 12
    month = (month - 1) % 12 + 1
    return date(year, month, min(max(1, day), monthrange(year, month)[1]))


def pay_period(today: date, payday: int = 25) -> tuple[date, date]:
    """(first day, next payday) of the day-number period `today` falls in: from the
    payday on or before today to the next one."""
    payday = max(1, min(31, int(payday)))
    start = clamped(today.year, today.month, payday)
    if start > today:
        start = clamped(today.year, today.month - 1, payday)
    return start, clamped(start.year, start.month + 1, payday)


def is_working_day(day: date, is_holiday: HolidayCheck = no_holidays) -> bool:
    return day.weekday() < 5 and not is_holiday(day)


def predicted_payday(
    year: int,
    month: int,
    rule: PaydayRule = DEFAULT_RULE,
    is_holiday: HolidayCheck = no_holidays,
) -> date:
    """The payday `rule` gives for a month (months past 12 roll into the next year)."""
    first = clamped(year, month, 1)
    december = first.month == 12
    payday = clamped(
        first.year, first.month, rule.december_day if december and rule.december_day else rule.day
    )
    if december and rule.december_weekday == "friday":
        payday -= timedelta(days=(payday.weekday() - 4) % 7)
    if rule.shift == "none":
        return payday
    step = timedelta(days=1 if rule.shift == "next" else -1)
    while not is_working_day(payday, is_holiday):
        payday += step
    return payday


def salary_starts(salary_dates: Iterable[date], min_gap: int = MIN_PERIOD_DAYS) -> list[date]:
    """Period starts: each salary date, minus those within `min_gap` days of the previous start."""
    starts: list[date] = []
    for day in sorted(set(salary_dates)):
        if not starts or (day - starts[-1]).days >= min_gap:
            starts.append(day)
    return starts


def next_payday_after(
    start: date,
    rule: PaydayRule = DEFAULT_RULE,
    is_holiday: HolidayCheck = no_holidays,
    min_gap: int = MIN_PERIOD_DAYS,
) -> date:
    """The first predicted payday at least `min_gap` days after a period start."""
    earliest = start + timedelta(days=min_gap)
    for offset in range(3):
        candidate = predicted_payday(start.year, start.month + offset, rule, is_holiday)
        if candidate >= earliest:
            return candidate
    raise AssertionError("a payday always falls within three months")  # pragma: no cover


@dataclass(slots=True, frozen=True)
class Period:
    """The pay period `today` falls in."""

    start: date
    next_payday: date
    late: bool = False
    override: bool = False
    from_salary: bool = True

    def days(self) -> int:
        return (self.next_payday - self.start).days

    def view(self, today: date) -> dict[str, Any]:
        """As the next-payday sensor and bank_budget show it."""
        return {
            "start": self.start.isoformat(),
            "next_payday": self.next_payday.isoformat(),
            "days": self.days(),
            "day": self.day(today),
            "days_left": self.days_left(today),
            "late": self.late,
            "override": self.override,
            "from_salary": self.from_salary,
        }

    def last_day(self, today: date) -> date:
        """The period's last day; a late salary keeps it open through today."""
        return max(self.next_payday, today + timedelta(days=1)) - timedelta(days=1)

    def day(self, today: date) -> int:
        """1-based day of the period."""
        return (today - self.start).days + 1

    def days_left(self, today: date) -> int:
        """Days until the next payday, today included; at least 1 while late."""
        return max(1, (self.next_payday - today).days)


def current_period(
    today: date,
    salary_dates: Iterable[date],
    *,
    override: date | None = None,
    fallback_day: int = 25,
    rule: PaydayRule = DEFAULT_RULE,
    is_holiday: HolidayCheck = no_holidays,
) -> Period:
    """The period from the last salary; the day-number period when none was seen."""
    starts = [s for s in salary_starts(salary_dates) if s <= today]
    if not starts:
        start, end = pay_period(today, fallback_day)
        return Period(start, end, from_salary=False)
    start = starts[-1]
    earliest = start + timedelta(days=MIN_PERIOD_DAYS)
    if override is not None and override >= earliest and override >= today:
        return Period(start, override, override=True)
    predicted = next_payday_after(start, rule, is_holiday)
    return Period(start, predicted, late=predicted < today)


def period_bounds(starts: list[date], today: date, keep: int = 6) -> list[tuple[date, date]]:
    """The last `keep` periods as (first day, last day); the running one ends today."""
    starts = [s for s in starts if s <= today][-keep:]
    return [
        (start, (starts[i + 1] - timedelta(days=1)) if i + 1 < len(starts) else today)
        for i, start in enumerate(starts)
    ]


def day_number_bounds(today: date, payday: int, keep: int = 6) -> list[tuple[date, date]]:
    """Like `period_bounds`, for day-number periods (before any salary is seen)."""
    bounds: list[tuple[date, date]] = []
    end = today
    for _ in range(keep):
        start, _next = pay_period(end, payday)
        bounds.append((start, end))
        end = start - timedelta(days=1)
    return bounds[::-1]


def paydays_through(
    first: date,
    through: date,
    rule: PaydayRule = DEFAULT_RULE,
    is_holiday: HolidayCheck = no_holidays,
) -> list[date]:
    """`first` (the next payday, maybe an override) and the predicted ones after it,
    up to and including `through`."""
    out: list[date] = []
    payday = first
    while payday <= through:
        out.append(payday)
        payday = next_payday_after(payday, rule, is_holiday)
    return out
