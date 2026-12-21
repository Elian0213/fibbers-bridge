"""The household's savings: the balance, month by month, and the pace to the goal.

Money moves into and out of savings as flows, `(day, amount)` with money in
positive: the linked savings accounts' own transactions, plus transfers to
savings accounts that are only known from those transfers. The balance is the
linked savings accounts' when there are any, else an anchor (the balance on a
day) plus the flows after it.

The pace compares the goal with where the average month of the last six ends
on the goal date: `avg_per_payday` is the net saved in the last six complete
calendar months divided by six (months before the first deposit count as zero,
this month doesn't count), added once per payday left. A withdrawal is "probably for" the largest spending in the
three days after it; that guess is for the service, never for entity state.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from .payday import clamped

Flow = tuple[date, float]
AVERAGE_MONTHS = 6
PROBABLY_FOR_DAYS = 3


@dataclass(slots=True, frozen=True)
class Anchor:
    """The savings balance on `day` (after that day's transfers)."""

    amount: float
    day: date


@dataclass(slots=True, frozen=True)
class Goal:
    amount: float
    day: date


def balance(linked: float | None, flows: Iterable[Flow], anchor: Anchor | None) -> float | None:
    """The linked balance, else the anchor plus what moved since; None without either."""
    if linked is not None:
        return round(linked, 2)
    if anchor is None:
        return None
    return round(anchor.amount + sum(a for d, a in flows if d > anchor.day), 2)


def _month(day: date) -> str:
    return day.isoformat()[:7]


def months(flows: Sequence[Flow], now: float, today: date, count: int = 12) -> list[dict[str, Any]]:
    """`count` months up to this one, oldest first: in, out, net and the balance at
    the end of each (this month's is the balance now)."""
    keys = [_month(clamped(today.year, today.month - back, 1)) for back in range(count - 1, -1, -1)]
    totals = {key: [0.0, 0.0] for key in keys}
    for day, amount in flows:
        if (bucket := totals.get(_month(day))) is not None:
            bucket[0 if amount > 0 else 1] += abs(amount)
    out = []
    after = sum(a for d, a in flows if _month(d) > keys[-1])
    for key in reversed(keys):
        money_in, money_out = totals[key]
        out.append(
            {
                "month": key,
                "in": round(money_in, 2),
                "out": round(money_out, 2),
                "net": round(money_in - money_out, 2),
                "balance": round(now - after, 2),
            }
        )
        after += money_in - money_out
    return out[::-1]


def last_withdrawal(flows: Iterable[Flow]) -> date | None:
    return max((d for d, a in flows if a < 0), default=None)


def net_between(flows: Iterable[Flow], start: date, end: date) -> float:
    """Net into savings over [start, end]."""
    return round(sum(a for d, a in flows if start <= d <= end), 2)


def average_month(flows: Sequence[Flow], today: date) -> float:
    """Net saved in the last six complete calendar months, divided by six, to the cent."""
    history = months(flows, 0.0, today, AVERAGE_MONTHS + 1)[:-1]
    return round(sum(m["net"] for m in history) / len(history), 2)


def totals(flows: Sequence[Flow], today: date) -> dict[str, Any]:
    """Everything in and out, withdrawn this month and the first deposit."""
    month = _month(today)
    return {
        "total_in": round(sum(a for _, a in flows if a > 0), 2),
        "total_out": round(-sum(a for _, a in flows if a < 0), 2),
        "withdrawn_this_month": round(-sum(a for d, a in flows if a < 0 and _month(d) == month), 2),
        "first_deposit_date": next((d.isoformat() for d, a in sorted(flows) if a > 0), None),
    }


def pace(
    goal: Goal | None,
    balance_now: float | None,
    flows: Sequence[Flow],
    paydays: Sequence[date],
    period_start: date,
    today: date,
) -> dict[str, Any]:
    """Where the goal stands: progress, what each payday until the goal date must
    add, and where the average month ends. `paydays` are the household's from the
    next one up to and including the goal date."""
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
    if goal is None or balance_now is None:
        return empty
    left = max(0.0, goal.amount - balance_now)
    avg = average_month(flows, today)
    projected = round(balance_now + avg * len(paydays), 2)
    saved = net_between(flows, period_start, today)
    # This period's payday counts too: what's left at its start, over it and the ones to come.
    at_start = max(0.0, goal.amount - (balance_now - saved))
    return {
        "goal": round(goal.amount, 2),
        "goal_date": goal.day.isoformat(),
        "progress_pct": round(100 * balance_now / goal.amount, 1) if goal.amount else None,
        "needed_per_payday": round(left / max(1, len(paydays)), 2),
        "paydays_left": len(paydays),
        "projected_at_goal_date": projected,
        "shortfall": round(max(0.0, goal.amount - projected), 2),
        "needed_this_period": round(max(0.0, at_start / (len(paydays) + 1) - saved), 2),
        "avg_per_payday": avg,
    }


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
                "per_day": round(per_day, 2),
                "projected": round(projected, 2),
                "difference": round(projected - goal, 2),
            }
        )
    return out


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
                "amount": round(-amount, 2),
                "probably_for": None
                if biggest is None
                else {"name": biggest[2], "amount": round(biggest[1], 2), "date": biggest[0].isoformat()},
            }
        )
    return out
