"""Money health: how the household is doing, and what would help most.

Each rule looks at one thing and gives a signal, `{level, key, params}` with
level `ok`, `warn` or `bad`. The verdict is `attention` with any bad signal,
`almost` with any warning, else `good`. Advice, `{key, params}`, is what would
put the most money right (covering the fixed costs, keeping to a daily amount,
saving on payday, leaving savings alone), two or three, the largest amount
first; when little is wrong, keeping to the day budget and saving on payday
fill up.

Keys and parameters, never sentences: the cards say them in their own language.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

VERDICTS = ("good", "almost", "attention")
OVER_BAD = 0.25  # last week this far over its budget is bad, not a warning
SHORTFALL_BAD = 0.25  # of the goal
LATE_BAD_DAYS = 7
MAX_ADVICE, MIN_ADVICE = 3, 2


@dataclass(slots=True, frozen=True)
class Late:
    person: str
    days: int


@dataclass(slots=True, frozen=True)
class Inputs:
    last_week_spent: float
    last_week_budget: float | None  # None while no budget was kept for it
    last_week_days_over: int
    today_left: float | None
    per_day: float  # the day budget from tomorrow
    until: date  # the last day that budget lasts
    goal: float | None
    shortfall: float | None
    needed_per_payday: float | None
    next_payday: date
    fixed_open: float  # fixed costs still due this period
    fixed_open_count: int
    current: float  # what the current accounts hold
    withdrawn: float  # taken out of savings this period
    late: Sequence[Late] = ()
    last_week_spent_budgeted: float | None = None  # on days that had a budget; None: all spending


Signal = dict[str, Any]  # {level, key, params}
Advice = tuple[float, str, dict[str, Any]]  # (impact, key, params)


def _money(amount: float) -> float:
    return round(amount, 2)


def _signal(level: str, key: str, **params: Any) -> Signal:
    return {"level": level, "key": key, "params": params}


# --- signals ------------------------------------------------------------------------


def _over_last_week(i: Inputs) -> float | None:
    """Spending on last week's budgeted days minus their budget; None without one."""
    if not i.last_week_budget:
        return None
    spent = i.last_week_spent if i.last_week_spent_budgeted is None else i.last_week_spent_budgeted
    return spent - i.last_week_budget


def last_week(i: Inputs) -> Signal | None:
    if (over := _over_last_week(i)) is None:
        return None
    if over <= 0:
        return _signal("ok", "last_week_under", amount=_money(-over))
    level = "bad" if over > OVER_BAD * (i.last_week_budget or 0.0) else "warn"
    return _signal(level, "last_week_over", amount=_money(over), days=i.last_week_days_over)


def today(i: Inputs) -> Signal | None:
    if i.today_left is None or i.today_left >= 0:
        return None
    return _signal("warn", "today_over", amount=_money(-i.today_left))


def savings(i: Inputs) -> Signal | None:
    if i.goal is None or i.shortfall is None:
        return None
    if i.shortfall <= 0:
        return _signal("ok", "savings_on_track")
    level = "bad" if i.shortfall > SHORTFALL_BAD * i.goal else "warn"
    return _signal(level, "savings_behind", shortfall=_money(i.shortfall))


def fixed_costs(i: Inputs) -> Signal:
    if i.fixed_open <= i.current:
        return _signal("ok", "fixed_costs_covered", amount=_money(i.fixed_open))
    return _signal("bad", "fixed_costs_open", amount=_money(i.fixed_open), count=i.fixed_open_count)


def income(i: Inputs) -> list[Signal]:
    return [
        _signal(
            "bad" if late.days > LATE_BAD_DAYS else "warn",
            "income_late",
            person=late.person,
            days=late.days,
        )
        for late in i.late
    ]


def signals(i: Inputs) -> list[Signal]:
    found = [s for rule in (last_week, today, savings, fixed_costs) if (s := rule(i)) is not None]
    return found + income(i)


def verdict(found: Sequence[Signal]) -> str:
    levels = {s["level"] for s in found}
    return "attention" if "bad" in levels else "almost" if "warn" in levels else "good"


# --- advice --------------------------------------------------------------------------


def advice(i: Inputs) -> list[dict[str, Any]]:
    """Two or three, the largest amount at stake first."""
    keep_to: dict[str, Any] = {"amount": i.per_day, "date": i.until.isoformat()}
    save: dict[str, Any] = {"amount": i.needed_per_payday, "date": i.next_payday.isoformat()}
    over_week = _over_last_week(i) or 0.0
    over_today = -i.today_left if i.today_left is not None else 0.0
    overspent = max(over_week, over_today)
    candidates: list[Advice] = []
    if i.fixed_open > i.current:
        missing = i.fixed_open - i.current
        candidates.append(
            (missing, "cover_fixed_costs", {"amount": _money(missing), "to_keep": _money(i.fixed_open)})
        )
    if overspent > 0:
        candidates.append((overspent, "max_per_day", keep_to))
    if i.goal is not None and i.shortfall:
        candidates.append((i.shortfall, "save_on_payday", save))
    if i.withdrawn > 0:
        candidates.append((i.withdrawn, "stop_savings_withdrawals", {"amount": _money(i.withdrawn)}))
    candidates.sort(key=lambda a: -a[0])
    chosen = [{"key": key, "params": params} for _, key, params in candidates[:MAX_ADVICE]]
    fillers = [("max_per_day", keep_to)]
    if i.goal is not None and i.needed_per_payday:
        fillers.append(("save_on_payday", save))
    for key, params in fillers:
        if len(chosen) < MIN_ADVICE and all(a["key"] != key for a in chosen):
            chosen.append({"key": key, "params": params})
    return chosen


def evaluate(i: Inputs) -> dict[str, Any]:
    """{verdict, signals, advice}."""
    found = signals(i)
    return {"verdict": verdict(found), "signals": found, "advice": advice(i)}
