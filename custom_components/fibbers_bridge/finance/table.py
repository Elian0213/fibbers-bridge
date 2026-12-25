"""Spending per category per month (or pay period), as a table for the cards.

Every category has a value in every column (zero when nothing was spent), a total
over the complete columns and an average: the usual month. That is the same number
whatever columns are asked, over the last twelve complete ones, with a bill in the
month it was for. Each cell has a flag against it. The running month or period is
`partial`: shown, never flagged and not in the total or the average. A total row, an
income row, a row with what came in (also what was paid back) and a savings row (into
savings positive) close the table.

`left` is what a column did to the current accounts, so its columns add up to the
change in their total: what was there with every payment made by then taken off,
also one the bank booked later.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Container, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Any

from .classify import Classified
from .dates import made_on
from .kinds import INCOME_KINDS, SAVINGS_CATEGORY, SPEND_KINDS, money
from .payday import clamped
from .rules import FALLBACK_CATEGORY
from .savings import Flow

DEFAULT_PCT = 25.0
DEFAULT_MIN = 10.0
DEFAULT_TOTAL_PCT = 15.0  # categories even out in the total, so less is unusual
USUAL_COLUMNS = 12
# Every payment on a current account is in one of these lines of `left`.
LEFT_LINES = {
    "salary": "income",
    "extra_income": "income",
    "reimbursement": "reimbursed",
    "spend": "spent",
    "refund": "spent",
    "savings": "savings",
    "own": "other_pots",
}


@dataclass(slots=True, frozen=True)
class Column:
    key: str  # `YYYY-MM`, or the period's first day
    start: date
    end: date
    partial: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "partial": self.partial,
        }


def month_columns(today: date, count: int) -> list[Column]:
    """The last `count` calendar months, the running one last and partial."""
    out = []
    for back in range(count - 1, -1, -1):
        first = clamped(today.year, today.month - back, 1)
        last = clamped(first.year, first.month + 1, 1) - timedelta(days=1)
        out.append(Column(first.isoformat()[:7], first, min(last, today), partial=back == 0))
    return out


def period_columns(bounds: Sequence[tuple[date, date]], count: int) -> list[Column]:
    """The last `count` household periods; the running one (ending today) partial."""
    chosen = list(bounds)[-count:]
    return [
        Column(start.isoformat(), start, end, partial=i == len(chosen) - 1)
        for i, (start, end) in enumerate(chosen)
    ]


# --- amounts per column --------------------------------------------------------------


@dataclass(slots=True, frozen=True)
class _Amounts:
    """What was spent per category, came in and went into and out of savings, a value per column."""

    spent: dict[str, list[float]]
    income: list[float]
    paid_back: list[float]
    into: list[float]
    out_of: list[float]

    @property
    def total(self) -> list[float]:
        return [sum(values[i] for values in self.spent.values()) for i in range(len(self.income))]

    @property
    def came_in(self) -> list[float]:
        return [a + b for a, b in zip(self.income, self.paid_back)]

    @property
    def saved(self) -> list[float]:
        return [a - b for a, b in zip(self.into, self.out_of)]


def _finder(columns: Sequence[Column]) -> Callable[[str], int | None]:
    """The index of the column an ISO date falls in, or None."""
    starts = [c.start.isoformat() for c in columns]
    ends = [c.end.isoformat() for c in columns]

    def find(day: str) -> int | None:
        i = bisect_right(starts, day) - 1
        return i if i >= 0 and day <= ends[i] else None

    return find


def _amounts(
    pairs: Iterable[tuple[str, Classified]],
    columns: Sequence[Column],
    flows: Iterable[Flow] = (),
    due_months: Mapping[str, str] | None = None,
    categories: Iterable[str] = (),
) -> _Amounts:
    """With `due_months` (month columns only) a fixed cost counts in the month it was for."""
    due_months = due_months or {}
    index = {c.key: i for i, c in enumerate(columns)}
    column_of = _finder(columns)

    def zeros() -> list[float]:
        return [0.0] * len(columns)

    out = _Amounts(
        {category: zeros() for category in categories}, zeros(), zeros(), zeros(), zeros()
    )
    for _, item in pairs:
        month = due_months.get(item.key)
        i = column_of(made_on(item.tx)) if month is None else index.get(month)
        if i is None:
            continue
        if item.kind in INCOME_KINDS:
            out.income[i] += item.tx["a"]
        elif item.kind == "reimbursement" and item.category != SAVINGS_CATEGORY:
            out.paid_back[i] += item.tx["a"]
        elif item.kind in SPEND_KINDS and item.category != SAVINGS_CATEGORY:
            out.spent.setdefault(item.category or FALLBACK_CATEGORY, zeros())[i] -= item.tx["a"]
    for day, amount in flows:
        if (i := column_of(day.isoformat())) is not None:
            (out.into if amount >= 0 else out.out_of)[i] += abs(amount)
    return out


def _average(values: Sequence[float]) -> float:
    return money(sum(map(money, values)) / len(values))


# --- the usual month -----------------------------------------------------------------


@dataclass(slots=True, frozen=True)
class Usual:
    """An average month or pay period."""

    since: date  # the first day of the first one that counts
    categories: Mapping[str, float]
    total: float
    income: float
    came_in: float  # with what was paid back
    savings: float


def _complete(columns: Iterable[Column], since: date | None) -> list[Column]:
    """The last twelve that are over and known in full, with payments from `since` on."""
    return [c for c in columns if not c.partial and since is not None and c.start >= since][
        -USUAL_COLUMNS:
    ]


def usual(
    pairs: Iterable[tuple[str, Classified]],
    columns: Iterable[Column],
    flows: Iterable[Flow],
    since: date | None,
    due_months: Mapping[str, str] | None = None,
) -> Usual | None:
    """The average of the complete `columns`; None while there are none."""
    if not (complete := _complete(columns, since)):
        return None
    found = _amounts(pairs, complete, flows, due_months)
    return Usual(
        since=complete[0].start,
        categories={category: _average(values) for category, values in found.spent.items()},
        total=_average(found.total),
        income=_average(found.income),
        came_in=_average(found.came_in),
        savings=_average(found.saved),
    )


def so_far(
    pairs: Iterable[tuple[str, Classified]],
    months: Iterable[Column],
    since: date | None,
    fixed: Container[str],
) -> dict[str, tuple[float, float]]:
    """{category: (this month so far, the average of the same first days of the months
    before)}, without the `fixed` payments; empty without a full month before."""
    months = list(months)
    if not (complete := _complete(months, since)):
        return {}
    days = months[-1].end - months[-1].start
    first_days = [replace(c, end=min(c.end, c.start + days)) for c in (*complete, months[-1])]
    found = _amounts((pair for pair in pairs if pair[1].key not in fixed), first_days)
    return {
        category: (money(values[-1]), _average(values[:-1]))
        for category, values in found.spent.items()
    }


# --- the table -----------------------------------------------------------------------


def _flag(value: float, average: float, pct: float, minimum: float) -> str:
    margin = max(abs(average) * pct / 100, minimum)
    if value - average > margin:
        return "above"
    if average - value > margin:
        return "below"
    return "normal"


def _left(pairs: Iterable[tuple[str, Classified]], columns: Sequence[Column]) -> dict[str, Any]:
    """Every payment on the current accounts on its own day. A transfer between two of
    them is in twice and cancels out, also when it arrived in the next column."""
    column_of = _finder(columns)
    lines = {line: [0.0] * len(columns) for line in dict.fromkeys(LEFT_LINES.values())}
    for _, item in pairs:
        if (i := column_of(made_on(item.tx))) is not None:
            line = "other_pots" if item.category == SAVINGS_CATEGORY else LEFT_LINES[item.kind]
            lines[line][i] += item.tx["a"]
    rounded = {line: [money(v) for v in values] for line, values in lines.items()}
    return {"values": [money(sum(parts)) for parts in zip(*rounded.values())], "lines": rounded}


def _after(balance: float | None, saved: Sequence[float]) -> list[float | None]:
    """The savings at the end of each column, back from the `balance` now."""
    if balance is None:
        return [None] * len(saved)
    out: list[float | None] = []
    for amount in reversed(saved):
        out.append(money(balance))
        balance -= amount
    return out[::-1]


def spending_table(
    pairs: Iterable[tuple[str, Classified]],
    columns: Sequence[Column],
    categories: Sequence[str],
    flows: Iterable[Flow],
    usual: Usual | None = None,
    *,
    due_months: Mapping[str, str] | None = None,
    balance: float | None = None,
    pct: float = DEFAULT_PCT,
    minimum: float = DEFAULT_MIN,
    total_pct: float = DEFAULT_TOTAL_PCT,
) -> dict[str, Any]:
    """The table over `columns`, next to `usual`. The total row is flagged from
    `total_pct`, the others from `pct`. `balance` is what is in savings now."""
    pairs = list(pairs)
    found = _amounts(pairs, columns, flows, due_months, categories)

    def row(values: list[float], average: float | None, pct: float = pct) -> dict[str, Any]:
        return {
            "values": [money(v) for v in values],
            "total": money(sum(v for v, c in zip(values, columns) if not c.partial)),
            "total_with_partial": money(sum(values)),
            "average": average,
            "flags": [
                None
                if average is None or usual is None or c.partial or c.start < usual.since
                else _flag(money(v), average, pct, minimum)
                for v, c in zip(values, columns)
            ],
        }

    left = _left(pairs, columns)
    return {
        "columns": [c.as_dict() for c in columns],
        "rows": [
            {
                "category": category,
                **row(values, usual.categories.get(category, 0.0) if usual else None),
            }
            for category, values in found.spent.items()
        ],
        "total": row(found.total, usual.total if usual else None, total_pct),
        "income": row(found.income, usual.income if usual else None),
        "came_in": row(found.came_in, usual.came_in if usual else None),
        "savings": {
            **row(found.saved, usual.savings if usual else None),
            "in": [money(v) for v in found.into],
            "out": [money(v) for v in found.out_of],
            "after": _after(balance, found.saved),
        },
        "reimbursed": {"values": left["lines"]["reimbursed"]},
        "other_pots": {"values": [money(-v) for v in left["lines"]["other_pots"]]},
        "left": left,
        "threshold": {"pct": pct, "min": minimum, "total_pct": total_pct},
    }
