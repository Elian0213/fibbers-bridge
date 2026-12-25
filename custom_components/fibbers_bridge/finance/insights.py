"""How it is going: the days since payday next to the plan, what goes well and what to
watch.

The plan is what a day could cost when the period started: what is left to spend at
the start of today plus what was spent before it, over all days of the period. A day
counts what the day budget counts, so no bills, transfers or savings. The bank
reports a day only once it's over and read again; until then the day isn't known and
neither counts nor ends the streak. Today never does.

`good` and `watch` have two lines at most, in a fixed order, and `watch` the open
questions below them: `{kind, params, opens}` with what the line opens. Keys and numbers, never sentences: the cards say them.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from . import periods
from .day_budget import WEEK
from .fixed_costs import Due
from .kinds import euros, money
from .rules import ONE_OFF_CATEGORY
from .savings import Flow, net_between

MAX_LINES = 2
MIN_STREAK = 3
LESS_SHARE = 0.10  # this far under the usual day is worth a line
MORE_THAN_USUAL = 50.0  # a category this much over its usual, and by this share of it
MORE_SHARE = 0.25
LAST_MONTH, THIS_MONTH = -2, -1  # the columns of the table

Line = dict[str, Any]


@dataclass(slots=True, frozen=True)
class Inputs:
    today: date
    since: date | None  # the first payment known
    reported: date  # the last day every bank reported in full
    period_start: date
    last_day: date  # of the period
    remaining: float | None  # left to spend at the start of today; None while no income is known
    spent: Mapping[date, float]  # variable spending per day
    usual_per_day: float | None
    flows: Sequence[Flow]
    dues: Sequence[Due]
    short: float  # what the current accounts miss for the bills
    table: Mapping[str, Any]  # table.spending_table, last month and this one
    so_far: Mapping[
        str, tuple[float, float]
    ]  # table.so_far: this month against its usual first days
    questions: int


def _line(kind: str, opens: str, **params: Any) -> Line:
    return {"kind": kind, "params": params, "opens": opens}


# --- the plan and the days -----------------------------------------------------------


@dataclass(slots=True, frozen=True)
class Plan:
    per_day: float
    days: int  # full days since the period started
    spent: float

    @property
    def difference(self) -> float:
        """Below zero is over the plan."""
        return money(money(self.per_day * self.days) - self.spent)

    def as_dict(self) -> dict[str, Any]:
        return {
            "per_day": self.per_day,
            "days": self.days,
            "planned": money(self.per_day * self.days),
            "spent": self.spent,
            "difference": self.difference,
        }


def plan(i: Inputs) -> Plan | None:
    """None on payday itself, and until the banks report the first full day."""
    pace = periods.since_start(i.spent, i.period_start, i.reported)
    if i.remaining is None or pace is None:
        return None
    before = periods.spent_between(i.spent, i.period_start, i.today - timedelta(days=1))
    days = (i.last_day - i.period_start).days + 1
    return Plan(money(max(0.0, i.remaining + before) / days), pace.days, pace.spent)


def within_plan(spent: float, per_day: float | None) -> bool | None:
    """In whole euros, as the cards show the amounts; None without a plan, or one of nothing."""
    return euros(spent) <= euros(per_day) if per_day else None


def _days(i: Inputs, per_day: float | None) -> list[dict[str, Any]]:
    """The full days since the period started, the last seven of them. `within` is
    None when it can't be said."""
    count = min(WEEK, (i.today - i.period_start).days)
    out = []
    for day in (i.today - timedelta(days=back) for back in range(count, 0, -1)):
        spent, known = (
            money(i.spent.get(day, 0.0)),
            i.since is not None and i.since <= day <= i.reported,
        )
        within = within_plan(spent, per_day) if known else None
        out.append({"date": day.isoformat(), "spent": spent, "known": known, "within": within})
    return out


def streak(i: Inputs, per_day: float | None) -> int:
    """How many known days in a row, back from yesterday, kept within the plan."""
    if per_day is None:
        return 0
    count = 0
    day = i.reported
    while day >= i.period_start and euros(i.spent.get(day, 0.0)) <= euros(per_day):
        count += 1
        day -= timedelta(days=1)
    return count


# --- months --------------------------------------------------------------------------


def _month(i: Inputs, column: int, row: Mapping[str, Any], amount: float) -> dict[str, Any]:
    month = i.table["columns"][column]
    return {
        "category": row["category"],
        "label": row["label"],
        "month": month["key"],
        "start": month["start"],
        "end": month["end"],
        "amount": amount,
    }


def _month_less(i: Inputs) -> list[Line]:
    """In a month's first week: the category furthest below usual in the month before."""
    if i.today.day > WEEK:
        return []
    found = [
        (money(row["values"][LAST_MONTH] - row["average"]), row)
        for row in i.table["rows"]
        if row["average"] and row["category"] != ONE_OFF_CATEGORY
    ]
    amount, row = min(found, key=lambda one: one[0], default=(0.0, {}))
    return (
        [_line("month_less", "category", **_month(i, LAST_MONTH, row, amount))]
        if amount < 0
        else []
    )


def _month_more(i: Inputs) -> list[Line]:
    """The category furthest above what it usually is this far into a month, bills aside."""
    found = []
    for row in i.table["rows"]:
        now, usual = i.so_far.get(row["category"], (0.0, 0.0))
        over = money(now - usual)
        if row["category"] != ONE_OFF_CATEGORY and over >= max(MORE_THAN_USUAL, MORE_SHARE * usual):
            found.append((over, row))
    amount, row = max(found, key=lambda one: one[0], default=(0.0, {}))
    return [_line("month_more", "category", **_month(i, THIS_MONTH, row, amount))] if amount else []


# --- lines ---------------------------------------------------------------------------


def _late(dues: Iterable[Due]) -> list[Line]:
    """The late bills, the oldest first; one paid in parts is one bill."""
    bills: dict[tuple[date, str], list[Due]] = {}
    for due in dues:
        if due.status == "late":
            bills.setdefault((due.day, due.cost.name), []).append(due)
    return [
        _line(
            "late",
            "bills",
            name=name,
            days=parts[0].days_late,
            amount=money(sum(due.amount for due in parts)),
        )
        for (_, name), parts in sorted(bills.items(), key=lambda bill: bill[0])
    ]


def _less_per_day(i: Inputs) -> list[Line]:
    """Against the usual day, so it can be true while the plan is exceeded."""
    pace = periods.since_start(i.spent, i.period_start, i.reported)
    if pace is None or not i.usual_per_day or pace.per_day > (1 - LESS_SHARE) * i.usual_per_day:
        return []
    params = {"per_day": pace.per_day, "usual": i.usual_per_day}
    return [
        _line("less_per_day", "progress", amount=money(pace.per_day - i.usual_per_day), **params)
    ]


def _saved_month(i: Inputs) -> list[Line]:
    saved = net_between(i.flows, i.today.replace(day=1), i.today)
    return (
        [_line("saved_month", "savings", amount=saved, month=i.today.isoformat()[:7])]
        if saved > 0
        else []
    )


def _taken(i: Inputs) -> list[Line]:
    """What was taken out of savings since the period started, and in how many times."""
    taken = [-amount for day, amount in i.flows if amount < 0 and i.period_start <= day <= i.today]
    return [_line("taken", "savings", amount=money(sum(taken)), count=len(taken))] if taken else []


def good(i: Inputs, so_far: Plan | None, days_within: int) -> list[Line]:
    """Over the plan, days that kept within it are no praise."""
    praise = days_within >= MIN_STREAK and so_far is not None and so_far.difference >= 0
    row = [_line("streak", "progress", count=days_within)] if praise else []
    return [*_less_per_day(i), *row, *_saved_month(i), *_month_less(i)][:MAX_LINES]


def watch(i: Inputs) -> list[Line]:
    payday = i.last_day + timedelta(days=1)
    short = (
        [_line("bills_short", "bills", amount=i.short, date=payday.isoformat())] if i.short else []
    )
    asked = [_line("questions", "accounts", count=i.questions)] if i.questions else []
    return [*_late(i.dues), *short, *_taken(i), *_month_more(i)][:MAX_LINES] + asked


def evaluate(i: Inputs) -> dict[str, Any] | None:
    """{per_day, plan, days, streak, good, watch}; None while there are no payments."""
    if i.since is None:
        return None
    so_far = plan(i)
    per_day = so_far.per_day if so_far else None
    days_within = streak(i, per_day)
    return {
        "per_day": i.usual_per_day,
        "plan": so_far.as_dict() if so_far else None,
        "days": _days(i, per_day),
        "streak": days_within,
        "good": good(i, so_far, days_within),
        "watch": watch(i),
    }
