"""Spending per category per month (or pay period), as a table for the cards.

Every category has a value in every column (zero when nothing was spent), a total
and an average over the complete columns, and per cell a flag against that
usual: the average of the other complete columns, so one heavy month doesn't
raise its own usual. The running month or period is `partial`: shown, never
flagged and not in the total or the average. A total row, an income row and a
savings row (into savings positive) close the table, and `left` is what a column
kept: came in, minus spent, minus saved.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from .classify import Classified
from .kinds import INCOME_KINDS, SAVINGS_CATEGORY, SPEND_KINDS, money
from .payday import clamped
from .rules import FALLBACK_CATEGORY

DEFAULT_PCT = 25.0
DEFAULT_MIN = 10.0
DEFAULT_TOTAL_PCT = 15.0  # categories even out in the total, so less is unusual


@dataclass(slots=True, frozen=True)
class Column:
    key: str  # `YYYY-MM`, or the period's first day
    start: date
    end: date
    partial: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {"key": self.key, "start": self.start.isoformat(), "end": self.end.isoformat(), "partial": self.partial}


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


def _flag(value: float, average: float, pct: float, minimum: float) -> str:
    margin = max(abs(average) * pct / 100, minimum)
    if value - average > margin:
        return "above"
    if average - value > margin:
        return "below"
    return "normal"


def _usual(complete: Sequence[float], value: float) -> float | None:
    """What a complete column is compared with: the average of the other complete
    columns, or None when there is none."""
    others = list(complete)
    others.remove(value)
    return sum(others) / len(others) if others else None


def _row(values: list[float], columns: Sequence[Column], pct: float, minimum: float) -> dict[str, Any]:
    complete = [v for v, c in zip(values, columns) if not c.partial]
    total = money(sum(complete))
    average = money(total / len(complete)) if complete else None
    flags: list[str | None] = []
    for v, c in zip(values, columns):
        usual = None if c.partial else _usual(complete, v)
        flags.append(None if usual is None else _flag(v, usual, pct, minimum))
    return {
        "values": [money(v) for v in values],
        "total": total,
        "total_with_partial": money(sum(values)),
        "average": average,
        "flags": flags,
    }


def spending_table(
    pairs: Iterable[tuple[str, Classified]],
    columns: Sequence[Column],
    categories: Sequence[str],
    flows: Iterable[tuple[date, float]],
    *,
    by_month: bool = True,
    due_months: Mapping[str, str] | None = None,
    pct: float = DEFAULT_PCT,
    minimum: float = DEFAULT_MIN,
    total_pct: float = DEFAULT_TOTAL_PCT,
) -> dict[str, Any]:
    """The table over `columns`. With `due_months` (month columns only), a fixed
    cost's payment counts in the month it was for. The total row is flagged from
    `total_pct`, the others from `pct`."""
    pairs = list(pairs)
    due_months = due_months or {}
    index = {c.key: i for i, c in enumerate(columns)}

    def column_of(day: date, key: str) -> int | None:
        if by_month:
            month = due_months.get(key) or day.isoformat()[:7]
            return index.get(month)
        return next((i for i, c in enumerate(columns) if c.start <= day <= c.end), None)

    lo, hi = columns[0].start, columns[-1].end
    cells: dict[str, list[float]] = {c: [0.0] * len(columns) for c in categories}
    for _, item in pairs:
        if item.kind not in SPEND_KINDS or item.category == SAVINGS_CATEGORY:
            continue
        day = date.fromisoformat(item.tx["d"])
        if not (lo - timedelta(days=31)) <= day <= hi:
            continue
        if (i := column_of(day, item.key)) is None:
            continue
        category = item.category or FALLBACK_CATEGORY
        cells.setdefault(category, [0.0] * len(columns))[i] -= item.tx["a"]

    income = [0.0] * len(columns)
    for _, item in pairs:
        if item.kind in INCOME_KINDS and lo <= (day := date.fromisoformat(item.tx["d"])) <= hi:
            if (i := column_of(day, "")) is not None:
                income[i] += item.tx["a"]

    into = [0.0] * len(columns)
    out_of = [0.0] * len(columns)
    for day, amount in flows:
        if (i := column_of(day, "")) is None:
            continue
        if amount >= 0:
            into[i] += amount
        else:
            out_of[i] -= amount
    totals = [sum(values[i] for values in cells.values()) for i in range(len(columns))]
    savings = _row([a - b for a, b in zip(into, out_of)], columns, pct, minimum)
    savings["in"] = [money(v) for v in into]
    savings["out"] = [money(v) for v in out_of]
    return {
        "columns": [c.as_dict() for c in columns],
        "rows": [{"category": c, **_row(v, columns, pct, minimum)} for c, v in cells.items()],
        "total": _row(totals, columns, total_pct, minimum),
        "income": _row(income, columns, pct, minimum),
        "savings": savings,
        "left": {"values": [money(i - s - (a - b)) for i, s, a, b in zip(income, totals, into, out_of)]},
        "threshold": {"pct": pct, "min": minimum, "total_pct": total_pct},
    }
