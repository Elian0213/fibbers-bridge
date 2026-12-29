"""The day budget: what the household can spend today, tomorrow and this week.

The money until the household's period ends is what the person and joint current
accounts held at the start of today plus the incomes expected in it, minus the
fixed costs due and what savings still needs (from the first income on, when one
is coming). It's spread as evenly as it can be without spending an income before
it's in or money a later bill needs, so an income never lowers the budget of the
days after it. Once the period ends, the next one's expected income minus a month
of fixed costs and a payday's savings is spread over its days.

What today leaves moves forward: from tomorrow, the rest of the money is spread
over the days left, so an overspend comes off the following days. Days before
today use the budget as it was then: kept, or rebuilt from the transactions for
days before anything was kept.

Each day has its public holiday, if any, and a note: `income_expected` when an
income is due, `tight` below the
household's threshold, `holiday` on a public holiday, else `normal`.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Any

from .fixed_costs import Due, covered_total, unpaid_total
from .kinds import money

WEEK = 7
BELOW_USUAL = 0.6  # a budget under this share of usual spending is worth a warning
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
    def room(self) -> float:
        """What it has after its fixed costs."""
        return self.income - self.bills

    @property
    def money(self) -> float:
        """What is left to spend in it."""
        return self.room - self.to_savings


@dataclass(slots=True, frozen=True)
class Inputs:
    today: date
    available: float  # the current accounts at the start of today
    spent_today: float
    period_start: date
    period_end: date  # the day before the main earner's next salary
    incomes: tuple[Expected, ...]  # expected after today, soonest first
    dues: tuple[Due, ...] = ()  # this period's fixed-cost list
    savings_needed: float = 0.0  # still to save this period
    next_period: NextPeriod | None = None
    usual_per_day: float | None = None  # what a day usually costs, without fixed costs
    tight_below: float = 0.0
    holiday: HolidayName = _no_holiday
    income_known: bool = True

    @property
    def last_day(self) -> date:
        """The period's last day; today when that has passed."""
        return max(self.period_end, self.today)

    @property
    def paydays(self) -> list[date]:
        """The days an income still comes in this period."""
        return sorted({i.day for i in self.incomes if self.today < i.day <= self.last_day})

    @property
    def savings_day(self) -> date:
        """When `savings_needed` can go to savings: the first income's day, else today."""
        return next(iter(self.paydays), self.today)


@dataclass(slots=True, frozen=True)
class Segment:
    """Days [start, end] that share one budget per day."""

    start: date
    end: date
    per_day: float

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def as_dict(self) -> dict[str, Any]:
        return {
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "days": self.days,
            "per_day": self.per_day,
        }


@dataclass(slots=True, frozen=True)
class Plan:
    inputs: Inputs
    segments: tuple[Segment, ...]
    until: date  # the last day at today's budget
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
    today = inputs.today
    limits = _cash(inputs, inputs.savings_needed)
    first = start_of_day(inputs)[0]
    # What today spends beyond its share comes off the days after; what it leaves
    # unspent stays today's until tomorrow's plan finds it, or it would count twice.
    used = max(first.per_day, inputs.spent_today)
    rest = [(day, cash - used) for day, cash in limits]
    segments = [Segment(today, today, first.per_day), *_spread(rest, today + timedelta(days=1))]
    carry = rest[-1][1] if today == inputs.last_day else 0.0
    if (after := inputs.next_period) is not None:
        segments.append(
            Segment(after.start, after.end, money(max(0.0, after.money + carry) / after.days))
        )
    kept = dict(history or {})
    extra = {day: b for day, b in (rebuilt or {}).items() if day not in kept}
    return Plan(inputs, tuple(segments), first.end, {**extra, **kept}, frozenset(extra))


def start_of_day(inputs: Inputs) -> list[Segment]:
    """The period's budgets from today on, before today spends anything."""
    return _spread(_cash(inputs, inputs.savings_needed), inputs.today)


def _cash(inputs: Inputs, savings: float = 0.0) -> list[tuple[date, float]]:
    """(day, today's money plus the incomes minus the bills through it) for the last
    day before each income in the period and the period's last: its low points, as
    only bills change it in between. What an account set aside covers of a bill doesn't come
    off. `savings` come off from the first income on."""
    today, end = inputs.today, inputs.last_day
    cash = []
    for stop in [*(day - timedelta(days=1) for day in inputs.paydays), end]:
        received = sum(i.amount for i in inputs.incomes if today < i.day <= stop)
        saved = savings if stop >= inputs.savings_day else 0.0
        bills = unpaid_total(inputs.dues, today, stop, today) - covered_total(
            inputs.dues, today, stop, today
        )
        cash.append((stop, inputs.available + received - bills - saved))
    return cash


def remaining(inputs: Inputs) -> float:
    """What the period leaves to spend from the start of today, not rounded; below
    zero when more goes out than comes in."""
    return _cash(inputs, inputs.savings_needed)[-1][1]


def shortfall(inputs: Inputs, savings: float = 0.0) -> float:
    """How far the bills, and `savings` when given, take the current accounts below
    zero before the income that pays them is in, with nothing more spent; 0 when
    they're covered."""
    lowest = min(cash for _, cash in _cash(inputs, savings))
    return money(max(0.0, inputs.spent_today - lowest))


def most_to_save(inputs: Inputs) -> float:
    """What can go to savings on `savings_day` with every bill after it still paid,
    each income counted from the day it's in and nothing more spent."""
    lowest = min(cash for stop, cash in _cash(inputs) if stop >= inputs.savings_day)
    return money(max(0.0, lowest - inputs.spent_today))


def projection(
    inputs: Inputs,
    balance: float,
    goal_day: date,
    paydays: list[date],
    following: date,
    amounts: Sequence[float] | None = None,
) -> float:
    """The savings on `goal_day` when nothing is spent from today: the balance, what
    the plan saves and what the day budget leaves free on the days before it, so
    spending exactly that ends on the plan. `paydays` are the household's through
    `goal_day`, `following` the one after them. Each starts a normal period, and only
    its days before `goal_day` count: money that has to last longer isn't savings.
    `amounts` is what each payday saves, without it all the same."""
    fresh = replace(inputs, spent_today=0.0)  # what-ifs spend from the start of today
    free = _cash(fresh, inputs.savings_needed)[-1][1]
    if not paydays:
        days = (goal_day - inputs.today).days
        spread = plan(fresh)
        free = min(0.0, free) + sum(
            spread.budget(inputs.today + timedelta(days=n)) or 0.0 for n in range(days)
        )
    saved = inputs.savings_needed
    if (normal := inputs.next_period) is not None and paydays:
        each = list(amounts or [normal.to_savings] * len(paydays))
        saved += sum(each)
        # A late salary moves its period's start past the payday.
        starts = [normal.start, *(day for day in [*paydays[1:], following] if day > normal.start)]
        for start, end, amount in zip(starts, starts[1:], each[len(each) + 1 - len(starts) :]):
            left = replace(normal, to_savings=amount).money
            free += left * max(0, (min(goal_day, end) - start).days) / (end - start).days
    return money(balance + saved + free)


def _spread(limits: list[tuple[date, float]], start: date) -> list[Segment]:
    """The most even budgets from `start` on within `limits`. The tightest limit
    sets the budget up to its day; the days after it get more, never less."""
    segments: list[Segment] = []
    spent = 0.0
    while limits := [limit for limit in limits if limit[0] >= start]:
        shares = [(cash - spent) / ((stop - start).days + 1) for stop, cash in limits]
        share = min(shares)
        stop = max(limit[0] for limit, s in zip(limits, shares) if s == share)
        segments.append(Segment(start, stop, money(max(0.0, share))))
        spent += max(0.0, share) * segments[-1].days
        start = stop + timedelta(days=1)
    return segments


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
    return {
        "date": day.isoformat(),
        "budget": budget,
        "note_key": key,
        "note_params": params,
        "holiday": plan.inputs.holiday(day),
    }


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


def has_budget(budget: float | None) -> bool:
    """A day the period had money for. A budget of 0 means nothing was left: that
    day has no budget to be over."""
    return budget is not None and budget > 0


@dataclass(slots=True, frozen=True)
class Compared:
    """Spending against the budget, on the days that had one."""

    days: int
    days_over: int
    budget: float
    spent: float

    @property
    def left(self) -> float | None:
        """What those days kept of their budget (negative: over); None without any."""
        return money(self.budget - self.spent) if self.days else None


def _compare(plan: Plan, days: list[date], spent: Mapping[date, float]) -> Compared:
    pairs = [(money(spent.get(d, 0.0)), b) for d in days if (b := plan.history.get(d) or 0.0) > 0]
    return Compared(
        days=len(pairs),
        days_over=sum(1 for a, b in pairs if a > b),
        budget=money(sum(b for _, b in pairs)),
        spent=money(sum(a for a, _ in pairs)),
    )


def _week_before(day: date) -> list[date]:
    monday = day - timedelta(days=day.weekday() + WEEK)
    return [monday + timedelta(days=n) for n in range(WEEK)]


def kept_last_week(plan: Plan, day: date, spent: Mapping[date, float]) -> Compared:
    """The week before `day`'s, on the days whose budget was shown at the time: a
    rebuilt one is worked out with today's rules, so nobody could keep to it."""
    return _compare(plan, [d for d in _week_before(day) if plan.source(d) == "kept"], spent)


def last_week(plan: Plan, day: date, spent: Mapping[date, float]) -> dict[str, Any]:
    """Monday to Sunday of the week before `day`'s. Only the days that had a budget,
    kept or rebuilt, are compared with it."""
    days = _week_before(day)
    amounts = [money(spent.get(d, 0.0)) for d in days]
    budgets = [plan.history.get(d) for d in days]
    compared = _compare(plan, days, spent)
    total = money(sum(amounts))
    return {
        "start": days[0].isoformat(),
        "end": days[-1].isoformat(),
        "spent": total,
        "budget": None if all(b is None for b in budgets) else compared.budget,
        "left": compared.left,
        "avg_per_day": money(total / WEEK),
        "days_over": compared.days_over,
        "days_compared": compared.days,
        "days_kept": kept_last_week(plan, day, spent).days,
        "spent_budgeted": compared.spent,
        "days_without_budget": WEEK - compared.days,
        "spent_without_budget": money(total - compared.spent),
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
    the goal still asks to save, and what is free to spend: what remains after
    today's spending, below zero when it isn't there."""
    inputs = plan.inputs
    today, end = inputs.today, inputs.last_day
    return {
        "until": end.isoformat(),
        "days": (end - today).days + 1,
        "bills": unpaid_total(inputs.dues, today, end, today),
        "to_savings": money(inputs.savings_needed),
        "free": money(remaining(inputs) - inputs.spent_today),
    }


def usual(plan: Plan) -> dict[str, Any]:
    """The budget next to what a day usually costs: the last day the period's free
    money covers at that pace (None when it doesn't cover today), and whether the
    budget is far below it."""
    inputs = plan.inputs
    pace = inputs.usual_per_day
    if not pace or not inputs.income_known:
        return {"usual_per_day": None, "lasts_until": None, "below_usual": False}
    left = remaining(inputs) - max(pace, inputs.spent_today)
    # In cents: 9.0 days as a float can be 8.99….
    cents = round(left * 100)
    last = min(inputs.today + timedelta(days=cents // round(pace * 100)), inputs.last_day)
    return {
        "usual_per_day": pace,
        "lasts_until": last.isoformat() if cents >= 0 else None,
        "below_usual": plan.segments[0].per_day < BELOW_USUAL * pace,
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
            "holiday": inputs.holiday(day),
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
        **usual(plan),
    }
