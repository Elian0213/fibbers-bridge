"""The household's history per pay period: income, fixed and variable spending.

One row per salary-to-salary period, with what came in, what the fixed costs
took, what was spent besides, what went into savings, and the spending per
category. Refunds count against the category they came back to. Earlier periods
also show the same figures for the first days only, as many as the running
period has had, so the running period compares like with like.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from .classify import Classified

SPEND_KINDS = ("spend", "refund")
INCOME_KINDS = ("salary", "extra_income")
# A rule category people used to keep savings transfers out of spending; never
# counted as spending.
SAVINGS_CATEGORY = "sparen"


def _day(item: Classified) -> date:
    return date.fromisoformat(item.tx["d"])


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
            "fixed": round(self.fixed, 2),
            "variable": round(self.variable, 2),
            "total": round(self.fixed + self.variable, 2),
            "categories": {c: round(v, 2) for c, v in self.categories.items() if round(v, 2)},
        }


def _sums(
    classified: list[Classified], start: date, end: date, is_fixed: Callable[[Classified], bool]
) -> _Sums:
    out = _Sums()
    for item in classified:
        if not start <= _day(item) <= end:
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
            "income": round(sums.income, 2),
            "fixed": round(sums.fixed, 2),
            "variable": round(sums.variable, 2),
            "per_day": round(sums.variable / days, 2),
            "savings_net": round(sum(a for d, a in savings_flows if start <= d <= end), 2),
            "categories": {c: round(v, 2) for c, v in sums.categories.items() if round(v, 2)},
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
            "variable": round(current["variable"] - to_date["variable"], 2),
            "total": round(current["total"] - to_date["total"], 2),
            "categories": {
                c: round(current["categories"].get(c, 0.0) - to_date["categories"].get(c, 0.0), 2)
                for c in sorted({*current["categories"], *to_date["categories"]})
            },
        },
    }
