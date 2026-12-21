"""The day budget: what the household can spend today, tomorrow and this week.

The money for now is what the person and joint current accounts held at the
start of today, minus the fixed costs that fall due before the next income; it's
spread evenly over the days until that income. From each income in the period
on, that income minus the fixed costs due before the next one (and, the first
time, what savings still needs this period) is spread over the days until the
next. Once the household's period ends, the next one's expected income minus a
month of fixed costs and a payday's savings is spread over its days.

What today leaves moves forward: from tomorrow, the rest of today's money is
spread over the days left, so an overspend comes off the following days. Days
before today use the budget as it was then: kept, or rebuilt from the
transactions for days before anything was kept.

Each day gets a note: `income_expected` when an income is due, `tight` below the
household's threshold, `holiday` on a public holiday, else `normal`.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from .fixed_costs import Due, FixedCost, open_total, unpaid_total
from .kinds import money

WEEK = 7
CARRY_NOTICE = 0.1  # what yesterday's leftover or overspend moves the budget per day, of it
HolidayName = Callable[[date], str | None]


def _no_holiday(_: date) -> str | None:
    return None


@dataclass(slots=True, frozen=True)
class Expected:
    """An income to count on."""

    day: date
    person: str
    amount: float


@dataclass(slots=True, frozen=True)
class NextPeriod:
    """The household's period after this one."""

    start: date
    end: date
    income: float
    bills: float = 0.0  # a month of fixed costs
    to_savings: float = 0.0  # a payday's savings

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    @property
    def money(self) -> float:
        """What is left to spend in it."""
        return self.income - self.bills - self.to_savings


@dataclass(slots=True, frozen=True)
class Inputs:
    today: date
    available: float  # the current accounts at the start of today
    spent_today: float
    period_start: date
    period_end: date  # the day before the main earner's next salary
    incomes: tuple[Expected, ...]  # expected after today, soonest first
    fixed_costs: tuple[FixedCost, ...] = ()
    dues: tuple[Due, ...] | None = None  # this period's fixed-cost list; wins over fixed_costs
    savings_needed: float = 0.0  # still to save this period
    next_period: NextPeriod | None = None
    tight_below: float = 0.0
    holiday: HolidayName = _no_holiday
    income_known: bool = True


@dataclass(slots=True, frozen=True)
class Segment:
    """Days [start, end] that share one budget per day."""

    start: date
    end: date
    per_day: float

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1


@dataclass(slots=True, frozen=True)
class Plan:
    inputs: Inputs
    segments: tuple[Segment, ...]
    until: date  # the last day today's money has to last
    history: Mapping[date, float] = field(default_factory=dict)  # budgets that applied
    rebuilt: frozenset[date] = frozenset()  # history days worked out afterwards, not kept

    def segment(self, day: date) -> Segment:
        """The days from today on that share `day`'s budget; past the plan, its last."""
        return next((s for s in self.segments if s.start <= day <= s.end), self.segments[-1])

    def budget(self, day: date) -> float | None:
        if day < self.inputs.today:
            return self.history.get(day)
        return self.segment(day).per_day

    def source(self, day: date) -> str | None:
        """`kept`, `reconstructed`, `plan`, or None for a past day without one."""
        if day >= self.inputs.today:
            return "plan"
        if day not in self.history:
            return None
        return "reconstructed" if day in self.rebuilt else "kept"


def plan(
    inputs: Inputs,
    history: Mapping[date, float] | None = None,
    rebuilt: Mapping[date, float] | None = None,
) -> Plan:
    """The budget per day from today through the next period; `rebuilt` fills
    the days `history` doesn't have."""
    today, end = inputs.today, inputs.period_end
    arrivals: dict[date, float] = {}  # incomes in this period, by day
    for i in inputs.incomes:
        if today < i.day <= end:
            arrivals[i.day] = arrivals.get(i.day, 0.0) + i.amount
    starts = [today, *sorted(arrivals)]
    ends = [*(d - timedelta(days=1) for d in starts[1:]), max(end, today)]

    segments: list[Segment] = []
    carry = 0.0  # what today leaves when an income comes tomorrow
    for index, (start, stop) in enumerate(zip(starts, ends)):
        cash = (inputs.available if index == 0 else arrivals[start] + carry) - _due(
            inputs, start, stop
        )
        if index == (1 if arrivals else 0):
            cash -= inputs.savings_needed
        days = (stop - start).days + 1
        if index > 0:
            segments.append(Segment(start, stop, _share(cash, days)))
            carry = 0.0
            continue
        # Today gets its share; the days after share the rest. What today
        # spends beyond its share comes off them; what it leaves unspent stays
        # today's, and reaches them only when tomorrow's plan finds it unspent.
        # Counting it in both would promise the same money twice.
        share = _share(cash, days)
        segments.append(Segment(today, today, share))
        rest = cash - max(share, inputs.spent_today)
        if days > 1:
            segments.append(Segment(today + timedelta(days=1), stop, _share(rest, days - 1)))
        else:
            carry = rest
    if (after := inputs.next_period) is not None:
        segments.append(Segment(after.start, after.end, _share(after.money + carry, after.days)))
    kept = dict(history or {})
    extra = {day: b for day, b in (rebuilt or {}).items() if day not in kept}
    return Plan(inputs, tuple(segments), ends[0], {**extra, **kept}, frozenset(extra))


def _due(inputs: Inputs, start: date, stop: date) -> float:
    """The fixed costs still to pay in [start, stop]."""
    if inputs.dues is not None:
        return unpaid_total(inputs.dues, start, stop, inputs.today)
    return open_total(inputs.fixed_costs, start, stop, inputs.today)


def _share(cash: float, days: int) -> float:
    return money(max(0.0, cash) / days) if days > 0 else 0.0


# --- the attributes -----------------------------------------------------------------


def note(plan: Plan, day: date, budget: float | None) -> tuple[str, dict[str, Any]]:
    inputs = plan.inputs
    if (income := next((i for i in inputs.incomes if i.day == day), None)) is not None:
        return "income_expected", {"person": income.person}
    if budget is not None and budget < inputs.tight_below:
        return "tight", {}
    if (name := inputs.holiday(day)) is not None:
        return "holiday", {"name": name}
    return "normal", {}


def _day(plan: Plan, day: date) -> dict[str, Any]:
    budget = plan.budget(day)
    key, params = note(plan, day, budget)
    return {"date": day.isoformat(), "budget": budget, "note_key": key, "note_params": params}


def explanation(
    plan: Plan, spent: Mapping[date, float] | None = None
) -> tuple[str, dict[str, Any]]:
    """How today's budget is worked out, the most pressing reason first: over
    budget, carried over, holiday, tight, else until the income or the period end.
    Every key but `no_income_known` has `per_day`, `days` and `date`."""
    inputs = plan.inputs
    if not inputs.income_known:
        return "no_income_known", {}
    today = inputs.today
    per_day = plan.segments[0].per_day
    days = (plan.until - today).days + 1
    income = next((i for i in inputs.incomes if i.day == plan.until + timedelta(days=1)), None)
    base: dict[str, Any] = {"per_day": per_day, "days": days, "date": plan.until.isoformat()}
    if income is not None:
        base.update(date=income.day.isoformat(), person=income.person)
    spent = spent or {}
    spent_today = spent.get(today, 0.0)
    if spent_today > per_day:
        tomorrow = plan.budget(today + timedelta(days=1))
        return "over_budget", {
            **base,
            "over": money(spent_today - per_day),
            "per_day_from_tomorrow": tomorrow,
        }
    yesterday = today - timedelta(days=1)
    if (before := plan.history.get(yesterday)) is not None:
        leftover = money(before - spent.get(yesterday, 0.0))
        change = money(leftover / days)
        if abs(change) >= max(0.5, CARRY_NOTICE * per_day):
            return "carried_over", {**base, "amount": leftover, "per_day_change": change}
    if (name := inputs.holiday(today)) is not None:
        return "holiday", {**base, "name": name}
    if per_day < inputs.tight_below:
        return "tight", {**base, "threshold": inputs.tight_below}
    return ("until_income" if income is not None else "until_period_end"), base


def last_week(plan: Plan, day: date, spent: Mapping[date, float]) -> dict[str, Any]:
    """Monday to Sunday of the week before `day`'s, against the budgets then."""
    monday = day - timedelta(days=day.weekday() + WEEK)
    days = [monday + timedelta(days=n) for n in range(WEEK)]
    amounts = [money(spent.get(d, 0.0)) for d in days]
    budgets = [plan.history.get(d) for d in days]
    known = [b for b in budgets if b is not None]
    budgeted = [(a, b) for a, b in zip(amounts, budgets) if b is not None and b > 0]
    total = money(sum(amounts))
    with_budget = money(sum(a for a, _ in budgeted))
    return {
        "start": days[0].isoformat(),
        "end": days[-1].isoformat(),
        "spent": total,
        "budget": money(sum(b for _, b in budgeted)) if known else None,
        "avg_per_day": money(total / WEEK),
        "days_over": sum(1 for a, b in budgeted if a > b),
        "spent_budgeted": with_budget,
        "days_without_budget": WEEK - len(budgeted),
        "spent_without_budget": money(total - with_budget),
        "days": [
            {
                "date": d.isoformat(),
                "spent": a,
                "budget": b,
                "budget_source": plan.source(d),
                "no_money": b == 0,
            }
            for d, a, b in zip(days, amounts, budgets)
        ],
    }


def has_budget(budget: float | None) -> bool:
    """A day the period had money for. A budget of 0 means nothing was left: that
    day has no budget to be over."""
    return budget is not None and budget > 0


def this_week(plan: Plan, day: date, spent: Mapping[date, float]) -> dict[str, Any]:
    """Monday to Sunday of `day`'s week: the budget each day had or has, and
    what's spent up to `day`."""
    monday = day - timedelta(days=day.weekday())
    days = []
    for n in range(WEEK):
        current = monday + timedelta(days=n)
        entry = _day(plan, current)
        entry["spent"] = money(spent.get(current, 0.0)) if current <= day else None
        entry["budget_source"] = plan.source(current)
        days.append(entry)
    total = money(sum(d["budget"] or 0.0 for d in days))
    used = money(sum(d["spent"] or 0.0 for d in days))
    over = [d for d in days if d["spent"] is not None and has_budget(d["budget"])]
    return {
        "start": days[0]["date"],
        "end": days[-1]["date"],
        "total": total,
        "spent": used,
        "left": money(total - used),
        "days_over": sum(1 for d in over if d["spent"] > d["budget"]),
        "days": days,
    }


def flow(plan: Plan) -> dict[str, Any]:
    """Where the money goes until the period ends: the bills still to pay, what
    the goal still asks to save, and what is free to spend: what today has left
    and the budgets of the days after it."""
    inputs = plan.inputs
    today, end = inputs.today, max(inputs.period_end, inputs.today)
    days = (end - today).days + 1
    left = max(0.0, (plan.budget(today) or 0.0) - inputs.spent_today)
    after = sum(plan.budget(today + timedelta(days=n)) or 0.0 for n in range(1, days))
    return {
        "until": end.isoformat(),
        "days": days,
        "bills": money(_due(inputs, today, end)),
        "to_savings": money(inputs.savings_needed),
        "free": money(left + after),
    }


def next_period(plan: Plan) -> dict[str, Any] | None:
    """A normal pay period: the next one, line by line."""
    after = plan.inputs.next_period
    if after is None:
        return None
    return {
        "start": after.start.isoformat(),
        "end": after.end.isoformat(),
        "days": after.days,
        "income": money(after.income),
        "bills": money(after.bills),
        "to_savings": money(after.to_savings),
        "free": money(after.money),
        "per_day": plan.budget(after.start),
    }


def view(plan: Plan, day: date, spent: Mapping[date, float]) -> dict[str, Any]:
    """The day budget as `day` sees it: that day, the next and the week after it,
    the week before, and how the budget is worked out now."""
    inputs = plan.inputs
    budget = plan.budget(day)
    spent_then = money(spent.get(day, 0.0))
    tomorrow = day + timedelta(days=1)
    week = [_day(plan, tomorrow + timedelta(days=n)) for n in range(WEEK)]
    key, params = explanation(plan, spent)
    soonest = inputs.incomes[0] if inputs.incomes else None
    return {
        "today": {
            "date": day.isoformat(),
            "budget": budget,
            "spent": spent_then,
            "left": None if budget is None else money(budget - spent_then),
        },
        "tomorrow": week[0],
        "week_from_tomorrow": {
            "start": week[0]["date"],
            "end": week[-1]["date"],
            "total": money(sum(d["budget"] or 0.0 for d in week)),
            "days": week,
        },
        "this_week": this_week(plan, day, spent),
        "last_week": last_week(plan, day, spent),
        "period": {
            "start": inputs.period_start.isoformat(),
            "end": inputs.period_end.isoformat(),
            "day_index": (inputs.today - inputs.period_start).days + 1,
            "days_total": (inputs.period_end - inputs.period_start).days + 1,
        },
        "next_income": None
        if soonest is None
        else {"date": soonest.day.isoformat(), "person": soonest.person, "amount": soonest.amount},
        "explanation_key": key,
        "explanation_params": params,
        "period_flow": flow(plan) if inputs.income_known else None,
        "next_period": next_period(plan),
    }
