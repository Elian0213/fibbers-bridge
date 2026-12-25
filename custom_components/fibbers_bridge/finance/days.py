"""Past days one by one: what each spent and on what, next to the plan of its pay period.

The amounts, `complete` and `within` are those of `insights.days`, so a day never looks
different in two places.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from datetime import date, timedelta
from typing import Any

from .classify import Classified
from .insights import within_plan
from .kinds import money
from .rules import FALLBACK_CATEGORY


def _categories(items: Iterable[Classified], label: Callable[[str], str]) -> list[dict[str, Any]]:
    totals: dict[str, float] = {}
    for item in items:
        key = item.category or FALLBACK_CATEGORY
        totals[key] = totals.get(key, 0.0) - item.tx["a"]
    found = [
        {"category": key, "label": label(key), "amount": money(total)}
        for key, total in totals.items()
    ]
    return sorted(found, key=lambda one: (-one["amount"], one["category"]))


def view(
    start: date,
    end: date,
    *,
    reported: date,
    spent: Mapping[date, float],
    unbooked: Callable[[date], float],
    counted: Mapping[date, Iterable[Classified]],
    plan: Callable[[date], float | None],
    label: Callable[[str], str],
) -> list[dict[str, Any]]:
    """The days from `start` to `end`. `counted` has the payments that count, `plan` what a day
    of that period could cost; a plan of nothing is no budget."""
    out = []
    for n in range((end - start).days + 1):
        day = start + timedelta(days=n)
        amount, complete, budget = money(spent.get(day, 0.0)), day <= reported, plan(day) or None
        out.append(
            {
                "date": day.isoformat(),
                "spent": amount,
                "complete": complete,
                "budget": budget,
                "budget_source": "plan" if budget else None,
                "within": within_plan(amount, budget) if complete else None,
                "categories": _categories(counted.get(day, ()), label),
                "unbooked": unbooked(day),
            }
        )
    return out
