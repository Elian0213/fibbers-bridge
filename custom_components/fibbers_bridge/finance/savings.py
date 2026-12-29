"""The household's savings: the balance, month by month, and the pace to the goal.

Money moves into and out of savings as flows, `(day, amount)` with money in
positive: the linked savings accounts' own transactions, plus transfers to
savings accounts that are only known from those transfers. The balance is the
linked savings accounts' when there are any, else an anchor (the balance on a
day) plus the flows after it.

The plan to the goal: what this period still has to save (its even share, less what
it saved already) and what each payday after it adds. Together they are what's
missing. The household can choose another amount for this period: it's kept as the
`Choice` of a net total, so what was moved comes off it, and it ends with the period.
A payday can have an amount of its own too; the ones without share what is left.
The pace compares the goal with where the average month of the last six ends on the
goal date: `avg_per_payday` is the net saved in the last six complete
calendar months divided by six (months before the first deposit count as zero,
this month doesn't count), added once per payday left. A withdrawal is "probably for" the largest spending in the
three days after it; that guess is for the service, never for entity state.

The `outlook` asks the same of the spending: where the goal ends when a day keeps
costing what it does, and what it can cost at most. Its `habits` are what was saved
per pay period, the ones of the spending table, and when that reaches the goal.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from math import ceil, floor
from typing import Any

from .kinds import euros, money
from .payday import clamped
from .periods import Pace

Flow = tuple[date, float]
AVERAGE_MONTHS = 6
HABIT_PERIODS = 8  # complete ones
PROBABLY_FOR_DAYS = 3
ALMOST = 1.5  # spending up to this many times what the goal allows is almost on track
PAYDAY_MOVES_DAYS = 14  # an amount follows its payday this far
REACH_YEARS = 50  # a goal further away than this isn't reached


@dataclass(slots=True, frozen=True)
class Anchor:
    """The savings balance on `day` (after that day's transfers)."""

    amount: float
    day: date


@dataclass(slots=True, frozen=True)
class Goal:
    amount: float
    day: date


@dataclass(slots=True, frozen=True)
class Choice:
    """What the household wants to have saved, net, in the period from `period_start`."""

    period_start: date
    target: float


@dataclass(slots=True, frozen=True)
class Standing:
    """The savings halfway a period, as the plan to the goal needs them."""

    goal: Goal
    balance: float
    saved: float  # net this period
    paydays: int  # after this period, up to and including the goal date
    chosen: tuple[float | None, ...] = ()  # per payday its own amount, None for the others

    @property
    def missing(self) -> float:
        return max(0.0, self.goal.amount - self.balance)

    @property
    def calculated(self) -> float:
        """What this period still has to save. Its payday counts too: what was missing
        at its start, over it and the ones to come."""
        at_start = max(0.0, self.goal.amount - (self.balance - self.saved))
        return max(0.0, at_start / (self.paydays + 1) - self.saved)

    def still(self, choice: Choice | None) -> float:
        """What this period still has to save, not rounded: chosen, else calculated."""
        return self.calculated if choice is None else max(0.0, choice.target - self.saved)

    def per_payday(self, this_period: float) -> float:
        """What each later payday adds when this period still saves `this_period` and none
        has an amount of its own."""
        return money(max(0.0, self.missing - this_period) / max(1, self.paydays))

    @property
    def _open(self) -> int:
        return self.paydays - sum(amount is not None for amount in self.chosen)

    @property
    def _kept(self) -> float:
        return sum(amount or 0.0 for amount in self.chosen)

    def share(self, this_period: float) -> float | None:
        """What each payday without an amount of its own adds; None when there is none."""
        if not self._open:
            return None
        return money(max(0.0, self.missing - this_period - self._kept) / self._open)

    def amounts(self, this_period: float) -> list[float]:
        """What every later payday adds."""
        share = self.share(this_period) or 0.0
        chosen = self.chosen or (None,) * self.paydays
        return [share if amount is None else amount for amount in chosen]

    def planned(self, this_period: float) -> float:
        """The savings on the goal date when the plan is kept: the goal, unless the amounts
        chosen are more than is missing or no payday is left to save the rest."""
        saved = self.balance + this_period + self._kept
        return max(self.goal.amount, saved) if self._open else saved


def standing(
    goal: Goal | None,
    balance_now: float | None,
    flows: Iterable[Flow],
    paydays: Sequence[date],
    period_start: date,
    today: date,
    chosen: Mapping[date, float] | None = None,
) -> Standing | None:
    """None without a goal or a balance to plan from."""
    if goal is None or balance_now is None:
        return None
    return Standing(
        goal,
        balance_now,
        net_between(flows, period_start, today),
        len(paydays),
        tuple((chosen or {}).get(day) for day in paydays),
    )


def placed(amounts: Iterable[date], paydays: Iterable[date]) -> dict[date, date]:
    """{payday: the day its amount was kept for}. A payday moves with a weekend or an early
    salary, so an amount goes to the nearest one, and each gets one at most."""
    near = sorted(
        (abs((payday - day).days), day, payday)
        for day in amounts
        for payday in paydays
        if abs((payday - day).days) <= PAYDAY_MOVES_DAYS
    )
    found: dict[date, date] = {}
    for _, day, payday in near:
        if payday not in found and day not in found.values():
            found[payday] = day
    return found


def ahead(now: Standing | None, this_period: float) -> dict[str, float | None]:
    """What the paydays after this period add, and where that ends."""
    if now is None:
        keys = ("next_payday_amount", "share_per_payday", "plan_end", "plan_short")
        return dict.fromkeys(keys)
    end = money(now.planned(this_period))
    return {
        "next_payday_amount": next(iter(now.amounts(this_period)), now.per_payday(this_period)),
        "share_per_payday": now.share(this_period),
        "plan_end": end,
        "plan_short": money(max(0.0, now.goal.amount - end)),
    }


def balance(linked: float | None, flows: Iterable[Flow], anchor: Anchor | None) -> float | None:
    """The linked balance, else the anchor plus what moved since; None without either."""
    if linked is not None:
        return money(linked)
    if anchor is None:
        return None
    return money(anchor.amount + sum(a for d, a in flows if d > anchor.day))


def _month(day: date) -> str:
    return day.isoformat()[:7]


def months(flows: Sequence[Flow], now: float, today: date, count: int = 12) -> list[dict[str, Any]]:
    """`count` months up to this one, oldest first: in, out (and in how many times),
    net and the balance at the end of each (this month's is the balance now)."""
    keys = [_month(clamped(today.year, today.month - back, 1)) for back in range(count - 1, -1, -1)]
    totals = {key: [0.0, 0.0] for key in keys}
    times_out = dict.fromkeys(keys, 0)
    for day, amount in flows:
        if (bucket := totals.get(_month(day))) is not None:
            bucket[0 if amount > 0 else 1] += abs(amount)
            times_out[_month(day)] += amount < 0
    out = []
    after = sum(a for d, a in flows if _month(d) > keys[-1])
    for key in reversed(keys):
        money_in, money_out = totals[key]
        out.append(
            {
                "month": key,
                "in": money(money_in),
                "out": money(money_out),
                "times_out": times_out[key],
                "net": money(money_in - money_out),
                "balance": money(now - after),
            }
        )
        after += money_in - money_out
    return out[::-1]


def last_withdrawal(flows: Iterable[Flow]) -> date | None:
    return max((d for d, a in flows if a < 0), default=None)


def net_between(flows: Iterable[Flow], start: date, end: date) -> float:
    """Net into savings over [start, end]."""
    return money(sum(a for d, a in flows if start <= d <= end))


def average_month(flows: Sequence[Flow], today: date) -> float:
    """Net saved in the last six complete calendar months, divided by six, to the cent."""
    history = months(flows, 0.0, today, AVERAGE_MONTHS + 1)[:-1]
    return money(sum(m["net"] for m in history) / len(history))


def totals(flows: Sequence[Flow], today: date) -> dict[str, Any]:
    """Everything in and out, withdrawn this month and the first deposit."""
    month = _month(today)
    return {
        "total_in": money(sum(a for _, a in flows if a > 0)),
        "total_out": money(-sum(a for _, a in flows if a < 0)),
        "withdrawn_this_month": money(-sum(a for d, a in flows if a < 0 and _month(d) == month)),
        "first_deposit_date": next((d.isoformat() for d, a in sorted(flows) if a > 0), None),
    }


def pace(
    goal: Goal | None,
    balance_now: float | None,
    flows: Sequence[Flow],
    paydays: Sequence[date],
    period_start: date,
    today: date,
    choice: Choice | None = None,
) -> dict[str, Any]:
    """Where the goal stands: progress, what this period and each payday until the
    goal date must add, and where the average month ends. `paydays` are the
    household's from the next one up to and including the goal date. A `choice` for
    this period replaces what it would save."""
    empty = dict.fromkeys(
        (
            "goal",
            "goal_date",
            "progress_pct",
            "needed_per_payday",
            "paydays_left",
            "projected_at_goal_date",
            "shortfall",
            "needed_this_period",
            "avg_per_payday",
        )
    )
    now = standing(goal, balance_now, flows, paydays, period_start, today)
    if now is None:
        return empty
    goal, balance_now = now.goal, now.balance
    avg = average_month(flows, today)
    projected = money(balance_now + avg * len(paydays))
    this_period = now.still(choice)
    return {
        "goal": money(goal.amount),
        "goal_date": goal.day.isoformat(),
        "progress_pct": round(100 * balance_now / goal.amount, 1) if goal.amount else None,
        "needed_per_payday": now.per_payday(this_period),
        "paydays_left": len(paydays),
        "projected_at_goal_date": projected,
        "shortfall": money(max(0.0, goal.amount - projected)),
        "needed_this_period": money(this_period),
        "avg_per_payday": avg,
    }


def moves(
    now: Standing,
    to_save: float,
    save_on: date,
    flows: Iterable[Flow],
    paydays: Iterable[date],
    period_start: date,
    room: float | None = None,
) -> list[dict[str, Any]]:
    """The plan as a list: what this period moved, what it still moves and what each
    payday adds, with the savings after it. The last one ends on the goal, unless the
    amounts chosen are too low or too high for it. `room` is what a normal period has
    after its fixed costs: a payday's `short` is what its amount is above that.

    What is done is everything put in, on the day of the largest deposit, with what was
    taken out again next to it; without a deposit it's the net amount."""
    out: list[dict[str, Any]] = []
    after = now.balance

    def add(day: date, amount: float, *, done: bool = False, **more: float | None) -> None:
        out.append(
            {
                "date": day.isoformat(),
                "amount": money(amount),
                "done": done,
                "after": money(after),
                **more,
            }
        )

    moved = [flow for flow in flows if flow[0] >= period_start]
    if deposits := [flow for flow in moved if flow[1] > 0]:
        largest = max(deposits, key=lambda flow: (flow[1], flow[0]))
        taken_out = money(-sum(amount for _, amount in moved if amount < 0))
        add(largest[0], sum(amount for _, amount in deposits), done=True, taken_out=taken_out)
    elif now.saved:
        add(max(day for day, _ in moved), now.saved, done=True, taken_out=0.0)
    if to_save:
        after += to_save
        add(save_on, to_save)
    days, amounts = list(paydays), now.amounts(to_save)
    own = [amount is not None for amount in now.chosen] or [False] * len(days)
    if False in own:  # the last one that is calculated makes up for the rounding
        last = len(own) - 1 - own[::-1].index(False)
        others = sum(amounts) - amounts[last]
        if any(amounts):
            amounts[last] = max(0.0, now.goal.amount - now.balance - to_save - others)
    for day, amount, chosen in zip(days, amounts, own) if any(amounts) or any(own) else ():
        after += amount
        short = None if room is None else money(max(0.0, amount - max(0.0, room)))
        add(day, amount, chosen=chosen, short=short)
    return out


def what_if(
    base: float, goal: float, days_left: int, per_days: Iterable[float]
) -> list[dict[str, float]]:
    """Savings on the goal date when spending `per_day` from today on; `base` is
    what they'd be if nothing more were spent."""
    out = []
    for per_day in per_days:
        projected = base - per_day * days_left
        out.append(
            {
                "per_day": money(per_day),
                "projected": money(projected),
                "difference": money(projected - goal),
            }
        )
    return out


def outlook(
    base: float,
    now: Standing,
    this_period: float,
    days_left: int,
    pace: Pace | None,
    usual: float | None,
    budget: float | None = None,
) -> dict[str, Any]:
    """Where the savings end on the goal date at three amounts a day, with `base` as in
    `what_if`: the `pace` since payday, the `usual` day and the plan. `max_per_day` is
    the amount that ends on the goal, in whole euros, and `keep_to` what to spend: that, or
    today's `budget` when it's lower. The status is the pace's, else
    the usual day's, else the plan's."""
    goal = now.goal.amount

    def at(per_day: float) -> dict[str, float]:
        return what_if(base, goal, days_left, [per_day])[0]

    max_per_day = max(0, floor(money(base - goal) / days_left))
    keep_to = at(max_per_day if budget is None else max(0.0, min(max_per_day, budget)))
    plan = at(max(0.0, (base - now.planned(this_period)) / days_left))
    at_pace, at_usual = at(pace.per_day) if pace else None, at(usual) if usual else None
    now_at = at_pace or at_usual or plan
    status = "behind"
    if now_at["difference"] >= 0:
        status = "on_track"
    elif 0 < now_at["per_day"] <= ALMOST * max_per_day:
        status = "almost"
    return {
        "status": status,
        "max_per_day": max_per_day,
        "keep_to": keep_to,
        "pace": {**at_pace, "since": pace.since} if at_pace and pace else None,
        "usual": at_usual,
        "plan": plan,
    }


def reached_on(
    now: Standing, per_payday: float, first: date, following: Callable[[date], date]
) -> date | None:
    """The payday the goal is reached on when each adds `per_payday`, from the `first`
    one on and past the goal date; None when it already is or never will be.
    `following` gives the payday after one."""
    if per_payday <= 0 or not now.missing:
        return None
    paydays = ceil(round(now.missing * 100) / round(per_payday * 100))  # in cents
    if paydays > REACH_YEARS * 12:
        return None
    day = first
    for _ in range(paydays - 1):
        day = following(day)
    return day


def habits(
    now: Standing,
    needed: float,
    flows: Sequence[Flow],
    bounds: Sequence[tuple[date, date]],
    since: date | None,
    next_payday: date,
    following: Callable[[date], date],
) -> dict[str, Any] | None:
    """What the last pay periods really saved next to the `needed` per payday, and when
    that average reaches the goal. `bounds` ends with the running period, which isn't in
    the average. None until two periods are complete, and once the goal is reached."""
    first_deposit = min((day for day, amount in flows if amount > 0), default=None)
    if not now.missing or since is None or first_deposit is None:
        return None
    *over, running = bounds
    complete = [(start, end) for start, end in over if start >= since and end >= first_deposit]
    complete = complete[-HABIT_PERIODS:]
    if len(complete) < 2:
        return None
    saved = [net_between(flows, start, end) for start, end in (*complete, running)]
    made = [euros(amount) >= euros(needed) for amount in saved]
    per_payday = money(sum(saved[:-1]) / len(complete))
    reached = reached_on(now, per_payday, next_payday, following)
    return {
        "per_payday": per_payday,
        "reached_on": reached.isoformat() if reached else None,
        "made": sum(made),
        # A running period that isn't there yet can still make it.
        "of": len(complete) + made[-1],
        "periods": [
            {
                "start": start.isoformat(),
                "end": end.isoformat(),
                "saved": amount,
                "partial": (start, end) == running,
            }
            for (start, end), amount in zip((*complete, running), saved)
        ],
    }


def withdrawals(
    flows: Iterable[Flow], spending: Sequence[tuple[date, float, str]], since: date
) -> list[dict[str, Any]]:
    """Withdrawals since `since`, newest first, each with the largest spending in
    the three days after it: `(day, amount, name)` with amounts positive."""
    out = []
    for day, amount in sorted(flows, reverse=True):
        if amount >= 0 or day < since:
            continue
        window = [s for s in spending if day <= s[0] <= day + timedelta(days=PROBABLY_FOR_DAYS)]
        biggest = max(window, key=lambda s: s[1], default=None)
        out.append(
            {
                "date": day.isoformat(),
                "amount": money(-amount),
                "probably_for": None
                if biggest is None
                else {
                    "name": biggest[2],
                    "amount": money(biggest[1]),
                    "date": biggest[0].isoformat(),
                },
            }
        )
    return out
