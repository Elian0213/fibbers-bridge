"""What spending or saving an amount would do to this pay period, before doing it.

A spend is added to today's spending and an amount to save replaces what the period
still saves; then the day budget is worked out as always. So a preview and the budget
after really doing it are the same numbers.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any

from . import day_budget
from .day_budget import Inputs, Segment
from .fixed_costs import unpaid_total
from .kinds import money
from .savings import Standing


def _days_after_today(inputs: Inputs) -> list[Segment]:
    return [
        s for s in day_budget.plan(inputs).segments if inputs.today < s.start <= inputs.last_day
    ]


def _from_savings(short: float, inputs: Inputs, now: Standing | None) -> dict[str, float] | None:
    """The shortfall taken out of savings, and what each later payday needs then."""
    if not short or now is None or not now.paydays or now.balance < short:
        return None
    return {"amount": short, "per_payday": now.per_payday(inputs.savings_needed - short)}


def _outcome(inputs: Inputs, now: Standing | None, parts: list[Segment]) -> dict[str, Any]:
    today = day_budget.start_of_day(inputs)[0].per_day
    return {
        "left_to_spend": money(day_budget.remaining(inputs) - inputs.spent_today),
        "left_today": money(max(0.0, today - inputs.spent_today)),
        "shortfall": day_budget.shortfall(inputs, inputs.savings_needed),
        "per_day": parts[0].per_day if parts else 0.0,
        "parts": [part.as_dict() for part in parts],
        "saved": now and now.saved,
        "to_save": money(inputs.savings_needed),
        "save_on": inputs.savings_day.isoformat(),
        "per_payday": now and now.per_payday(inputs.savings_needed),
        "from_savings": None,
    }


def _spending(inputs: Inputs, now: Standing | None) -> dict[str, Any]:
    out = _outcome(inputs, now, _days_after_today(inputs))
    return {**out, "from_savings": _from_savings(out["shortfall"], inputs, now)}


def _saving(inputs: Inputs, now: Standing | None) -> dict[str, Any]:
    return _outcome(inputs, now, day_budget.start_of_day(inputs))


def _around(inputs: Inputs, now: Standing | None) -> dict[str, Any]:
    """What the amount is weighed against."""
    end = inputs.last_day
    return {
        "period": {
            "until": end.isoformat(),
            "payday": (end + timedelta(days=1)).isoformat(),
            "days": (end - inputs.today).days + 1,
        },
        "bills": unpaid_total(inputs.dues, inputs.today, end, inputs.today),
        "usual_per_day": inputs.usual_per_day,
        "calculated": now and money(now.calculated),
        "most": now and day_budget.most_to_save(inputs),
        "paydays_left": now and now.paydays,
        "goal_date": now and now.goal.day.isoformat(),
    }


def spend(inputs: Inputs, now: Standing | None, amount: float) -> dict[str, Any]:
    """Buying something for `amount` today."""
    after = replace(inputs, spent_today=inputs.spent_today + amount)
    return {
        "before": _spending(inputs, now),
        "after": _spending(after, now),
        **_around(inputs, now),
    }


def save(inputs: Inputs, now: Standing, amount: float) -> dict[str, Any]:
    """Still saving `amount` this period."""
    after = replace(inputs, savings_needed=amount)
    return {"before": _saving(inputs, now), "after": _saving(after, now), **_around(inputs, now)}
