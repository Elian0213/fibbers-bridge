"""The household's history per pay period: income, fixed and variable spending.

One row per salary-to-salary period, with what came in, what the fixed costs
took, what was spent besides, what went into savings, and the spending per
category. Refunds count against the category they came back to. Earlier periods
also show the same figures for the first days only, as many as the running
period has had, so the running period compares like with like. `usual_per_day` is
what an ordinary day of the last full periods cost.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Container, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from .classify import Classified
from .dates import made_day
from .kinds import INCOME_KINDS, SAVINGS_CATEGORY, SPEND_KINDS, money
from .rules import ONE_OFF_CATEGORY

USUAL_PERIODS = 4  # the full periods "usual" looks at
MIN_USUAL_PERIODS = 2
PACE_DAYS = 3  # full days since payday before they say something
WEEK = 7


def usual_per_day(
    payments: Iterable[tuple[date, float]], full: list[tuple[date, date]], since: date
) -> float | None:
    """Spending per day over the last full periods, without one-offs: a payment (or
    refund) larger than a whole average week. `payments` are `(day, amount)` without
    fixed costs, spending positive; None with fewer than two periods since the
    history starts."""
    recent = [bounds for bounds in full if bounds[0] >= since][-USUAL_PERIODS:]
    if len(recent) < MIN_USUAL_PERIODS:
        return None
    start, end = recent[0][0], recent[-1][1]
    days = (end - start).days + 1
    amounts = [amount for day, amount in payments if start <= day <= end]
    week = WEEK * sum(amounts) / days
    return money(sum(amount for amount in amounts if abs(amount) <= week) / days)


def spent_per_day(
    payments: Iterable[tuple[date, Classified]], fixed: Container[str]
) -> tuple[dict[date, float], list[tuple[date, float]]]:
    """What each day spent without the `fixed` payments, and those (day, amount) that say
    something about a usual day: not the ones set to one-off."""
    spent: dict[date, float] = {}
    ordinary: list[tuple[date, float]] = []
    for day, item in payments:
        if item.kind not in SPEND_KINDS or item.key in fixed:
            continue
        spent[day] = spent.get(day, 0.0) - item.tx["a"]
        if item.category != ONE_OFF_CATEGORY:
            ordinary.append((day, -item.tx["a"]))
    return {day: money(amount) for day, amount in spent.items()}, ordinary


def spent_between(spent: Mapping[date, float], start: date, end: date) -> float:
    """Spending per day added up over [start, end]."""
    return money(sum(amount for day, amount in spent.items() if start <= day <= end))


@dataclass(slots=True, frozen=True)
class Pace:
    days: int
    spent: float
    since: str  # payday | last_period

    @property
    def per_day(self) -> float:
        return money(self.spent / self.days)


def since_start(spent: Mapping[date, float], start: date, reported: date) -> Pace | None:
    """Over the full days since the period started that every bank `reported`."""
    days = (reported - start).days + 1
    return Pace(days, spent_between(spent, start, reported), "payday") if days > 0 else None


def pace(
    spent: Mapping[date, float], bounds: list[tuple[date, date]], reported: date, since: date | None
) -> Pace | None:
    """What a day costs lately: since payday once that is `PACE_DAYS` full days, before
    that in the last pay period, when all of it is known."""
    if (now := since_start(spent, bounds[-1][0], reported)) and now.days >= PACE_DAYS:
        return now
    if len(bounds) < 2 or since is None or bounds[-2][0] < since:
        return None
    start, end = bounds[-2]
    return Pace((end - start).days + 1, spent_between(spent, start, end), "last_period")


def _spent(item: Classified) -> float:
    """Spending positive, refunds negative."""
    return -item.tx["a"]


@dataclass(slots=True)
class _Sums:
    income: float = 0.0
    fixed: float = 0.0
    variable: float = 0.0
    categories: dict[str, float] = field(default_factory=lambda: defaultdict(float))

    def spending(self) -> dict[str, Any]:
        return {
            "fixed": money(self.fixed),
            "variable": money(self.variable),
            "total": money(self.fixed + self.variable),
            "categories": {c: money(v) for c, v in self.categories.items() if money(v)},
        }


def _sums(
    classified: list[Classified], start: date, end: date, is_fixed: Callable[[Classified], bool]
) -> _Sums:
    out = _Sums()
    for item in classified:
        if not start <= made_day(item.tx) <= end:
            continue
        if item.kind in INCOME_KINDS:
            out.income += item.tx["a"]
        elif item.kind in SPEND_KINDS and item.category != SAVINGS_CATEGORY:
            out.categories[item.category or ""] += _spent(item)
            if is_fixed(item):
                out.fixed += _spent(item)
            else:
                out.variable += _spent(item)
    return out


def periods_table(
    classified: Iterable[Classified],
    bounds: list[tuple[date, date]],
    is_fixed: Callable[[Classified], bool],
    savings_flows: list[tuple[date, float]],
) -> list[dict[str, Any]]:
    """One row per salary-to-salary period, oldest first (`end` inclusive). Spending
    `is_fixed` doesn't pick is variable. Every row but the running one has
    `to_date`: its first days, as many as the running period has had."""
    classified = list(classified)
    running = (bounds[-1][1] - bounds[-1][0]).days + 1 if bounds else 0
    rows = []
    for index, (start, end) in enumerate(bounds):
        sums = _sums(classified, start, end, is_fixed)
        days = (end - start).days + 1
        row: dict[str, Any] = {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "days": days,
            "income": money(sums.income),
            "fixed": money(sums.fixed),
            "variable": money(sums.variable),
            "per_day": money(money(sums.variable) / days),
            "savings_net": money(sum(a for d, a in savings_flows if start <= d <= end)),
            "categories": {c: money(v) for c, v in sums.categories.items() if money(v)},
        }
        if index < len(bounds) - 1:
            upto = min(end, start + timedelta(days=running - 1))
            row["to_date"] = {
                "days": (upto - start).days + 1,
                "end": upto.isoformat(),
                **_sums(classified, start, upto, is_fixed).spending(),
            }
        rows.append(row)
    return rows


def comparison(
    classified: Iterable[Classified],
    bounds: list[tuple[date, date]],
    is_fixed: Callable[[Classified], bool],
) -> dict[str, Any] | None:
    """The running period so far against the previous one: over as many days
    (`previous_to_date`) and in full (`previous_full`). `difference` is the
    running period's spending minus the previous one's over the same days
    (negative: less)."""
    if len(bounds) < 2:
        return None
    classified = list(classified)
    (prev_start, prev_end), (start, end) = bounds[-2], bounds[-1]
    days = (end - start).days + 1
    upto = min(prev_end, prev_start + timedelta(days=days - 1))
    current = _sums(classified, start, end, is_fixed).spending()
    to_date = _sums(classified, prev_start, upto, is_fixed).spending()
    full = _sums(classified, prev_start, prev_end, is_fixed).spending()
    return {
        "days": days,
        "current": {"start": start.isoformat(), "end": end.isoformat(), **current},
        "previous_to_date": {"start": prev_start.isoformat(), "end": upto.isoformat(), **to_date},
        "previous_full": {"start": prev_start.isoformat(), "end": prev_end.isoformat(), **full},
        "difference": {
            "variable": money(current["variable"] - to_date["variable"]),
            "total": money(current["total"] - to_date["total"]),
            "categories": {
                c: money(current["categories"].get(c, 0.0) - to_date["categories"].get(c, 0.0))
                for c in sorted({*current["categories"], *to_date["categories"]})
            },
        },
    }
