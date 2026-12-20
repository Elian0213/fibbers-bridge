"""The household's history per pay period: income, fixed and variable spending.

One row per salary-to-salary period, with what came in, what the fixed costs
took, what was spent besides, what went into savings, and the spending per
category. Refunds count against the category they came back to.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import date
from typing import Any

from .banklogic import Classified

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


def periods_table(
    classified: Iterable[Classified],
    bounds: list[tuple[date, date]],
    is_fixed: Callable[[Classified], bool],
    savings_flows: list[tuple[date, float]],
) -> list[dict[str, Any]]:
    """One row per salary-to-salary period, oldest first (`end` inclusive). Spending
    `is_fixed` doesn't pick is variable."""
    classified = list(classified)
    rows = []
    for start, end in bounds:
        income = fixed_total = variable = 0.0
        cats: dict[str, float] = defaultdict(float)
        for item in classified:
            if not start <= _day(item) <= end:
                continue
            if item.kind in INCOME_KINDS:
                income += item.tx["a"]
            elif item.kind in SPEND_KINDS and item.category != SAVINGS_CATEGORY:
                cats[item.category or ""] += _spent(item)
                if is_fixed(item):
                    fixed_total += _spent(item)
                else:
                    variable += _spent(item)
        days = (end - start).days + 1
        rows.append(
            {
                "start": start.isoformat(),
                "end": end.isoformat(),
                "days": days,
                "income": round(income, 2),
                "fixed": round(fixed_total, 2),
                "variable": round(variable, 2),
                "per_day": round(variable / days, 2),
                "savings_net": round(sum(a for d, a in savings_flows if start <= d <= end), 2),
                "categories": {c: round(v, 2) for c, v in cats.items() if round(v, 2)},
            }
        )
    return rows
