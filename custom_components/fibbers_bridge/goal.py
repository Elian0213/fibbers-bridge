"""Wallets, the savings goal and the per-period history.

Two modes share one shape. Without a goal the room is the plan's variable budget
and the horizon the next payday. With a goal the room is what can be spent
between the period start and the goal date while still reaching the goal, and the
horizon is the goal date. Either way the daily budget is what's left of the room
divided by the days left, so overspending spreads over the days that remain.

The horizon itself is not a spending day: on and after it no days are left and
the daily budget is 0.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from .banklogic import Classified
from .payday import DEFAULT_RULE, HolidayCheck, Period, PaydayRule, no_holidays, paydays_through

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


def flex_by_day(classified: Iterable[Classified], flex: set[str]) -> dict[date, float]:
    """Variable spending per day."""
    out: dict[date, float] = defaultdict(float)
    for item in classified:
        if item.kind in SPEND_KINDS and item.category in flex:
            out[_day(item)] += _spent(item)
    return dict(out)


def _between(by_day: dict[date, float], lo: date, hi: date) -> float:
    """Sum of days in [lo, hi)."""
    return sum(v for d, v in by_day.items() if lo <= d < hi)


def _per_day(amount: float, days: int) -> float:
    return amount / days if days > 0 else 0.0


# --- wallets -----------------------------------------------------------------------


@dataclass(slots=True, frozen=True)
class Budget:
    """What may be spent on variable categories from `start` until (not on) `horizon`."""

    room: float
    start: date
    horizon: date

    def days_left(self, today: date) -> int:
        """Spending days from today (included) to the horizon; 0 on and after it."""
        return max(0, (self.horizon - today).days)


def wallet_today(budget: Budget, today: date, by_day: dict[date, float]) -> dict[str, Any]:
    before = _between(by_day, budget.start, today)
    spent_today = by_day.get(today, 0.0)
    days_left = budget.days_left(today)
    daily = _per_day(budget.room - before, days_left)
    tomorrow = _per_day(budget.room - before - spent_today, days_left - 1)
    return {
        "wallet": round(daily - spent_today, 2),
        "daily_budget": round(daily, 2),
        "spent_today": round(spent_today, 2),
        "daily_budget_tomorrow": round(tomorrow, 2),
        "days_left": days_left,
    }


def wallet_week(budget: Budget, today: date, by_day: dict[date, float]) -> dict[str, Any]:
    """Monday to Sunday, clipped to the period start and the horizon.

    The week gets its share of what was left at the start of the week, so a bad
    Monday makes the rest of the week tighter but not the next one.
    """
    monday = today - timedelta(days=today.weekday())
    next_monday = monday + timedelta(days=7)
    start = max(monday, budget.start)
    # Shown up to today at least, budgeted only up to the horizon.
    shown_end = min(next_monday, max(budget.horizon, today + timedelta(days=1)))
    budget_days = max(0, (min(next_monday, budget.horizon) - start).days)
    left_at_start = budget.room - _between(by_day, budget.start, start)
    week_budget = left_at_start * _per_day(budget_days, budget.days_left(start))
    spent = _between(by_day, start, today + timedelta(days=1))

    after_today = budget.room - _between(by_day, budget.start, today + timedelta(days=1))
    daily_tomorrow = _per_day(after_today, budget.days_left(today) - 1)
    next_week = None
    if next_monday < budget.horizon:
        next_week = round(daily_tomorrow * min(7, (budget.horizon - next_monday).days), 2)
    return {
        "wallet": round(week_budget - spent, 2),
        "week_budget": round(week_budget, 2),
        "spent_week": round(spent, 2),
        "week_start": start.isoformat(),
        "week_end": (shown_end - timedelta(days=1)).isoformat(),
        "next_week_budget": next_week,
    }


# --- the goal ------------------------------------------------------------------------


@dataclass(slots=True, frozen=True)
class Goal:
    amount: float
    date: date


@dataclass(slots=True, frozen=True)
class GoalInputs:
    """Inputs for a goal, all per pay period."""

    balance: float  # savings balance now
    saved_this_period: float  # net into savings since the period started
    income: float  # household income per period
    fixed: float  # fixed costs per period


def goal_budget(
    goal: Goal,
    period: Period,
    inputs: GoalInputs,
    rule: PaydayRule = DEFAULT_RULE,
    is_holiday: HolidayCheck = no_holidays,
) -> tuple[Budget, dict[str, int]]:
    """The room for variable spending from the period start to the goal date.

    Savings at the goal date = savings at the period start + income of this period
    and of every payday until the goal date (one ON the goal date counts) − fixed
    costs of every period that starts before the goal date − variable spending.
    The room is what variable spending may be for that to equal the goal.
    """
    paydays = paydays_through(period.next_payday, goal.date, rule, is_holiday)
    incomes = 1 + len(paydays)
    fixed_periods = 1 + sum(1 for p in paydays if p < goal.date)
    at_start = inputs.balance - inputs.saved_this_period
    room = at_start + inputs.income * incomes - inputs.fixed * fixed_periods - goal.amount
    return Budget(room, period.start, goal.date), {
        "paydays": len(paydays),
        "incomes": incomes,
        "fixed_periods": fixed_periods,
    }


def goal_summary(
    goal: Goal,
    budget: Budget,
    counts: dict[str, int],
    inputs: GoalInputs,
    today: date,
    by_day: dict[date, float],
    avg_per_day: float | None,
) -> dict[str, Any]:
    """Where the goal stands, and where the current pace ends.

    `base_at_goal` is the savings on the goal date if nothing more were spent from
    today; a what-if is `base_at_goal − per_day × days_left` (see `what_if`).
    """
    before = _between(by_day, budget.start, today)
    through_today = before + by_day.get(today, 0.0)
    days_gone = max(1, (today - budget.start).days + 1)
    days_left = budget.days_left(today)
    pace = through_today / days_gone
    base = budget.room + goal.amount - before
    projected = base - pace * days_left
    return {
        "balance": round(inputs.balance, 2),
        "goal": round(goal.amount, 2),
        "goal_date": goal.date.isoformat(),
        "progress_pct": round(100 * inputs.balance / goal.amount, 1) if goal.amount else None,
        "needed_per_payday": round(
            max(0.0, goal.amount - inputs.balance) / max(1, counts["paydays"]), 2
        ),
        "paydays_left": counts["paydays"],
        "projected_at_current_pace": round(projected, 2),
        "difference": round(projected - goal.amount, 2),
        "variable_room": round(budget.room, 2),
        "base_at_goal": round(base, 2),
        "days_left": days_left,
        "pace_per_day": round(pace, 2),
        "avg_per_day_6p": None if avg_per_day is None else round(avg_per_day, 2),
        "daily_budget_at_start": round(
            _per_day(budget.room, (budget.horizon - budget.start).days), 2
        ),
        "income_per_period": round(inputs.income, 2),
        "fixed_per_period": round(inputs.fixed, 2),
    }


def what_if(summary: dict[str, Any], per_days: Iterable[float]) -> list[dict[str, float]]:
    """Savings on the goal date when spending `per_day` from today on."""
    out = []
    for per_day in per_days:
        projected = summary["base_at_goal"] - per_day * summary["days_left"]
        out.append(
            {
                "per_day": round(per_day, 2),
                "projected": round(projected, 2),
                "difference": round(projected - summary["goal"], 2),
            }
        )
    return out


# --- history -----------------------------------------------------------------------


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


def average_income(rows: list[dict[str, Any]]) -> float | None:
    """Average income of the complete periods (all rows but the running one)."""
    done = rows[:-1]
    return sum(r["income"] for r in done) / len(done) if done else None


def average_per_day(rows: list[dict[str, Any]]) -> float | None:
    done = rows[:-1]
    days = sum(r["days"] for r in done)
    return sum(r["variable"] for r in done) / days if days else None
