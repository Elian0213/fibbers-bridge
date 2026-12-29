"""Money health: how the household is doing, and what would help most.

Each rule looks at one thing and gives a signal, `{level, key, params}` with
level `ok`, `warn` or `bad`. The verdict is `attention` with any bad signal,
`almost` with any warning, else `good`. Advice, `{key, params}`, is what would
put the most money right (covering the fixed costs, keeping to a daily amount,
saving this period and on payday, leaving savings alone), two or three, the
largest amount first; when little is wrong, keeping to the day budget and saving
on payday fill up.

Keys and parameters, never sentences: the cards say them in their own language.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from .day_budget import Compared
from .kinds import money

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
    last_week: Compared  # on the days whose budget was shown
    today_left: float | None
    budget: float  # today's
    per_day: float  # the day budget from tomorrow
    until: date  # the last day that budget lasts
    goal: float | None
    shortfall: float | None
    needed_this_period: float | None  # still to save before the next payday
    save_by: date  # when that can be saved
    next_payday_amount: float | None
    next_payday: date
    fixed_open: float  # fixed costs still due this period
    fixed_open_count: int
    fixed_short: float  # what the current accounts miss for them, with the income due in time
    withdrawn: float  # taken out of savings this period
    below_usual: bool = False  # the budget is far below what a day usually costs
    usual_per_day: float | None = None
    lasts_until: str | None = None  # the last day with money at that pace
    late: Sequence[Late] = ()
    chosen_short: float = 0.0  # what the current accounts miss for the amount chosen to save


Signal = dict[str, Any]  # {level, key, params}
Advice = tuple[float, str, dict[str, Any]]  # (impact, key, params)


def _signal(level: str, key: str, **params: Any) -> Signal:
    return {"level": level, "key": key, "params": params}


# --- signals ------------------------------------------------------------------------


def last_week(i: Inputs) -> Signal | None:
    week = i.last_week
    if week.left is None:
        return None
    if week.left >= 0:
        return _signal("ok", "last_week_under", amount=week.left, days_compared=week.days)
    level = "bad" if -week.left > OVER_BAD * week.budget else "warn"
    return _signal(
        level, "last_week_over", amount=-week.left, days=week.days_over, days_compared=week.days
    )


def today(i: Inputs) -> Signal | None:
    if i.today_left is None or i.today_left >= 0:
        return None
    return _signal("warn", "today_over", amount=money(-i.today_left))


def savings(i: Inputs) -> Signal | None:
    if i.goal is None or i.shortfall is None:
        return None
    if i.shortfall <= 0:
        return _signal("ok", "savings_on_track")
    level = "bad" if i.shortfall > SHORTFALL_BAD * i.goal else "warn"
    return _signal(level, "savings_behind", shortfall=money(i.shortfall))


def chosen_savings(i: Inputs) -> Signal | None:
    if i.chosen_short <= 0:
        return None
    return _signal("bad", "saving_too_much", amount=i.needed_this_period, shortfall=i.chosen_short)


def fixed_costs(i: Inputs) -> Signal:
    if i.fixed_short <= 0:
        return _signal("ok", "fixed_costs_covered", amount=money(i.fixed_open))
    return _signal("bad", "fixed_costs_open", amount=money(i.fixed_open), count=i.fixed_open_count)


def below_usual(i: Inputs) -> Signal | None:
    if not i.below_usual:
        return None
    return _signal(
        "warn",
        "budget_below_usual",
        per_day=i.budget,
        usual_per_day=i.usual_per_day,
        date=i.lasts_until,
    )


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
    found = [
        s
        for rule in (last_week, today, savings, chosen_savings, fixed_costs, below_usual)
        if (s := rule(i)) is not None
    ]
    return found + income(i)


def verdict(found: Sequence[Signal]) -> str:
    levels = {s["level"] for s in found}
    return "attention" if "bad" in levels else "almost" if "warn" in levels else "good"


# --- advice --------------------------------------------------------------------------


def advice(i: Inputs) -> list[dict[str, Any]]:
    """Two or three, the largest amount at stake first. Saving this period ranks
    with the goal's shortfall, ahead of the payday after it."""
    keep_to: dict[str, Any] = {"amount": i.per_day, "date": i.until.isoformat()}
    save: dict[str, Any] = {"amount": i.next_payday_amount, "date": i.next_payday.isoformat()}
    overspent = max(-(i.last_week.left or 0.0), -(i.today_left or 0.0))
    candidates: list[Advice] = []
    if i.fixed_short > 0:
        cover = {"amount": money(i.fixed_short), "to_keep": money(i.fixed_open)}
        candidates.append((i.fixed_short, "cover_fixed_costs", cover))
    if overspent > 0:
        candidates.append((overspent, "max_per_day", keep_to))
    if i.needed_this_period:
        now = {"amount": i.needed_this_period, "date": i.save_by.isoformat()}
        candidates.append((max(i.needed_this_period, i.shortfall or 0.0), "save_this_period", now))
    if i.goal is not None and i.shortfall and i.next_payday_amount:
        candidates.append((i.shortfall, "save_on_payday", save))
    if i.withdrawn > 0:
        candidates.append((i.withdrawn, "stop_savings_withdrawals", {"amount": money(i.withdrawn)}))
    candidates.sort(key=lambda a: -a[0])
    chosen = [{"key": key, "params": params} for _, key, params in candidates[:MAX_ADVICE]]
    fillers = [("max_per_day", keep_to)]
    if i.goal is not None and i.next_payday_amount:
        fillers.append(("save_on_payday", save))
    for key, params in fillers:
        if len(chosen) < MIN_ADVICE and all(a["key"] != key for a in chosen):
            chosen.append({"key": key, "params": params})
    return chosen


def evaluate(i: Inputs) -> dict[str, Any]:
    """{verdict, signals, advice}."""
    found = signals(i)
    return {"verdict": verdict(found), "signals": found, "advice": advice(i)}
