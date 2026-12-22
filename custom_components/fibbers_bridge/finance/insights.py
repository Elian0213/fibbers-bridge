"""How it is going: the last seven days, how long they went well, what goes well and
what to watch.

A day counts what the day budget counts, so no bills, transfers or savings. The bank
reports a day only once it's over and read again; until then the day isn't known and
neither counts nor ends the streak. Today never does.

`good` and `watch` have two lines at most, in a fixed order: `{kind, params, opens}`
with what the line opens. Keys and numbers, never sentences: the cards say them.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from .day_budget import WEEK
from .fixed_costs import Due
from .kinds import money
from .rules import ONE_OFF_CATEGORY

MAX_LINES = 2

Line = dict[str, Any]


@dataclass(slots=True, frozen=True)
class Inputs:
    today: date
    since: date | None  # the first payment known
    reported: date  # the last day every bank reported in full
    spent: Mapping[date, float]  # variable spending per day
    usual_per_day: float | None
    saved: float  # net this period
    dues: Sequence[Due]
    short: float  # what the current accounts miss for the bills
    payday: date
    table: Mapping[str, Any]  # table.spending_table per month; the running one last
    questions: int


def _line(kind: str, opens: str, **params: Any) -> Line:
    return {"kind": kind, "params": params, "opens": opens}


# --- days ----------------------------------------------------------------------------


def _known(i: Inputs, day: date) -> bool:
    return i.since is not None and i.since <= day <= i.reported


def _days(i: Inputs) -> list[dict[str, Any]]:
    days = [i.today - timedelta(days=back) for back in range(WEEK, 0, -1)]
    return [{"date": d.isoformat(), "spent": money(i.spent.get(d, 0.0)), "known": _known(i, d)} for d in days]


def streak(i: Inputs) -> int:
    """How many known days in a row, back from yesterday, were at or under usual."""
    if i.since is None or i.usual_per_day is None:
        return 0
    count = 0
    for back in range(1, (i.today - i.since).days + 1):
        day = i.today - timedelta(days=back)
        if money(i.spent.get(day, 0.0)) > i.usual_per_day:
            break
        count += _known(i, day)
    return count


# --- months --------------------------------------------------------------------------


def _against_usual(i: Inputs, column: int) -> list[tuple[float, Line]]:
    """(difference with a usual month, params) of every category in one column."""
    month = i.table["columns"][column]
    return [
        (
            difference := money(row["values"][column] - row["average"]),
            {
                "category": row["category"],
                "label": row["label"],
                "month": month["key"],
                "start": month["start"],
                "end": month["end"],
                "amount": difference,
            },
        )
        for row in i.table["rows"]
        if row["average"] and row["category"] != ONE_OFF_CATEGORY
    ]


def _month_less(i: Inputs) -> list[Line]:
    """The category furthest below usual in the last full month."""
    if len(i.table["columns"]) < 2:
        return []
    amount, params = min(_against_usual(i, -2), key=lambda found: found[0], default=(0.0, {}))
    return [_line("month_less", "category", **params)] if amount < 0 else []


def _month_more(i: Inputs) -> list[Line]:
    """The category furthest above a whole usual month, this month already."""
    amount, params = max(_against_usual(i, -1), key=lambda found: found[0], default=(0.0, {}))
    return [_line("month_more", "category", **params)] if amount > 0 else []


# --- lines ---------------------------------------------------------------------------


def _late(dues: Iterable[Due]) -> list[Line]:
    """The late bills, the oldest first; one paid in parts is one bill."""
    bills: dict[tuple[date, str], list[Due]] = {}
    for due in dues:
        if due.status == "late":
            bills.setdefault((due.day, due.cost.name), []).append(due)
    return [
        _line("late", "bills", name=name, days=parts[0].days_late, amount=money(sum(due.amount for due in parts)))
        for (_, name), parts in sorted(bills.items(), key=lambda bill: bill[0])
    ]


def good(i: Inputs) -> list[Line]:
    saved = [_line("saved", "savings", amount=i.saved)] if i.saved > 0 else []
    return [*saved, *_month_less(i)][:MAX_LINES]


def watch(i: Inputs) -> list[Line]:
    short = [_line("bills_short", "bills", amount=i.short, date=i.payday.isoformat())] if i.short else []
    asked = [_line("questions", "accounts", count=i.questions)] if i.questions else []
    return [*_late(i.dues), *short, *_month_more(i), *asked][:MAX_LINES]


def evaluate(i: Inputs) -> dict[str, Any] | None:
    """{per_day, streak, days, good, watch}; None while there are no payments."""
    if i.since is None:
        return None
    return {"per_day": i.usual_per_day, "streak": streak(i), "days": _days(i), "good": good(i), "watch": watch(i)}
