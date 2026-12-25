"""A savings account set aside for fixed costs: the rent, or all of them.

What is in it pays those costs and nothing else. In this pay period it covers the ones that
aren't paid yet, the earliest first, up to its balance. What is left in it isn't free to spend.

Its balance is the bank's when it's linked, else what was in it on a day and the transfers
since. A transfer shows on one side first; `on_its_way` keeps that money from counting twice,
or not at all. In doubt it's the lower amount, until the bank has booked it.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date

from .fixed_costs import Due, FixedCost
from .kinds import money
from .savings import Anchor, Flow

RENT, FIXED_COSTS = PURPOSES = ("rent", "fixed_costs")


@dataclass(slots=True, frozen=True)
class SetAside:
    """The setting: which savings account, and what for."""

    account: str
    purpose: str
    anchor: Anchor | None = None  # what was in it on a day; None when it's linked


@dataclass(slots=True, frozen=True)
class Pot:
    """What is in the account, and how it got there."""

    balance: float = 0.0
    leaving: float = 0.0  # of it: on its way, so there is nothing left to move
    arriving: float = 0.0  # left it, and isn't in the balance of the current account yet


def balance_on(day: date, flows: Iterable[Flow], anchor: Anchor) -> float:
    """What was in an account that isn't linked at the end of `day`, also before the anchor's
    day. `flows` are the transfers, positive into it."""
    after = sum(
        amount * (1 if anchor.day < when else -1)
        for when, amount in flows
        if anchor.day < when <= day or day < when <= anchor.day
    )
    return money(anchor.amount + after)


def to_pay(
    dues: Iterable[Due], purpose: str, rent: Collection[FixedCost], today: date, last: date
) -> list[Due]:
    """The unpaid costs it is for in this period, the earliest first."""
    return sorted(
        (
            due
            for due in dues
            if due.unpaid
            and max(due.day, today) <= last
            and (purpose == FIXED_COSTS or due.cost in rent)
        ),
        key=lambda due: due.day,
    )


def amounts(costs: Sequence[Due]) -> list[float]:
    """What a transfer for these costs can be: all of them together, or one of them."""
    return (
        [money(sum(due.amount for due in costs)), *(money(due.amount) for due in costs)]
        if costs
        else []
    )


def fits(amount: float, costs: Sequence[Due]) -> bool:
    return amount in amounts(costs)


def without(amounts: Iterable[float], others: Iterable[float]) -> list[float]:
    """`amounts` with each of `others` taken out once."""
    left = list(amounts)
    for amount in others:
        if amount in left:
            left.remove(amount)
    return left


def on_its_way(
    balance: float,
    costs: Sequence[Due],
    *,
    linked: bool,
    left_current: float = 0.0,
    above: Sequence[float] = (),
    lots: Sequence[float] = (),
    to_it: float = 0.0,
    from_it: float = 0.0,
    to_current: float = 0.0,
) -> Pot:
    """What is in it with the money that shows on one side only.

    `left_current`: off a current account, not listed, and exactly what it is for. `above`: in
    a current account's balance and not listed; those that are something else are left out.
    `lots`: off its own balance and not listed; they count when that's an amount of its costs or
    all that was in it. The rest is listed on one side, so sure: `to_it` by the current account,
    `from_it` by the current account it came in on, `to_current` by itself."""
    balance = money(balance + left_current + to_it - from_it)
    leaving = money(left_current + to_it)
    if not linked:
        # Its own balance only knows what is listed. An amount that doesn't fit is in doubt, and
        # can be this money as well: then it isn't in it any more.
        for amount in above:
            balance = money(balance - min(balance, amount))
    else:
        arrived = list(above)
        for amount in lots:
            if amount in arrived:
                arrived.remove(amount)
            elif fits(amount, costs) or not balance:
                balance, leaving = money(balance + amount), money(leaving + amount)
    return Pot(max(0.0, balance), max(0.0, leaving), to_current)


def cover(
    dues: Iterable[Due],
    costs: Sequence[Due],
    balance: float,
    paid: Iterable[tuple[str | None, float]] = (),
) -> list[Due]:
    """The dues with what the account covers of each of `costs`. `paid`: (account, amount) that
    left for a cost and isn't booked yet; that one needs nothing more."""
    wanted = list(costs)
    for account, amount in paid:
        same = [due for due in wanted if money(due.amount) == amount]
        if same:
            wanted.remove(next((due for due in same if due.cost.account == account), same[0]))
    left, covered = max(0.0, balance), []
    for due in wanted:
        part = money(min(left, due.amount))
        covered.append((due, part))
        left = money(left - part)

    def of(due: Due) -> float:
        for at, (one, part) in enumerate(covered):
            if one is due:
                del covered[at]
                return part
        return 0.0

    return [replace(due, covered=part) if (part := of(due)) else due for due in dues]
