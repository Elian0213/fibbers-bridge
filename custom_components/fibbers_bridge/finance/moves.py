"""What to move next: to savings, to an account that can't pay what is still to come, and back
from the account set aside for fixed costs.

Every current account is followed day by day through the pay period: its fixed costs, what
is saved from it and the income it still gets. Where that takes it below zero, one move the
day before covers the lowest point, so one transfer is enough until payday. Everyday
spending isn't in it: nobody knows which account that comes from.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from math import ceil
from typing import Any

from .kinds import money

MOST = 4  # moves listed, unless more accounts than that run short
WHOLE = 10  # a move to an account is a multiple of this


@dataclass(slots=True, frozen=True)
class Expected:
    """An amount (positive) that still leaves or reaches an account; None: nobody knows which."""

    account: str | None
    day: date
    amount: float


@dataclass(slots=True, frozen=True)
class Short:
    """An account that goes below zero, and what to move to it by when."""

    account: str
    day: date
    lowest: float

    @property
    def amount(self) -> int:
        return ceil(round(-self.lowest * 100) / (WHOLE * 100)) * WHOLE


def without(expected: Iterable[Expected], gone: Iterable[tuple[str, float]]) -> list[Expected]:
    """What is still expected when `gone`, as (account, amount), is in the balances already:
    each takes away the first of its amount on that account. As much on another account is
    something else, and what was expected stays until it's booked."""
    left = list(expected)
    for account, amount in gone:
        at = next(
            (
                n
                for n, one in enumerate(left)
                if one.account == account and money(one.amount) == amount
            ),
            None,
        )
        if at is not None:
            del left[at]
    return left


def short(
    balances: Mapping[str, float],
    going_out: Iterable[Expected],
    coming_in: Iterable[Expected],
    today: date,
    last: date,
) -> list[Short]:
    """The accounts in `balances` that go below zero from `today` through `last`. What should
    have gone out before today goes today; what should have come in before today isn't
    counted on. On one day the costs go first."""
    steps = [(max(one.day, today), 0, one.account, -one.amount) for one in going_out]
    steps += [(one.day, 1, one.account, one.amount) for one in coming_in if one.day >= today]
    steps = sorted((step for step in steps if step[0] <= last), key=lambda step: step[:2])
    found = []
    for account, balance in balances.items():
        left = lowest = money(balance)
        first = today if left < 0 else None
        for day, _, of, amount in steps:
            if of != account:
                continue
            left = money(left + amount)
            lowest = min(lowest, left)
            if left < 0 and first is None:
                first = day
        if first is not None:
            found.append(Short(account, max(today, first - timedelta(days=1)), lowest))
    return found


def set_aside(covered: Iterable[Expected], today: date) -> list[Expected]:
    """What goes back from the account set aside: what is `covered` of the costs to the account
    that pays them, the day before and never before today, one move per day and account."""
    found: dict[tuple[date, str], float] = {}
    for one in covered:
        if one.account is not None and one.amount > 0:
            at = max(today, one.day - timedelta(days=1)), one.account
            found[at] = money(found.get(at, 0.0) + one.amount)
    return [Expected(account, day, amount) for (day, account), amount in found.items()]


def upcoming(
    plan: Iterable[Mapping[str, Any]],
    accounts: Iterable[Short],
    ready: Iterable[Expected] = (),
    name: str | None = None,
) -> list[dict[str, Any]]:
    """The next moves, soonest first, on one day those `ready` in the account set aside (called
    `name`), then the accounts. Every move to an account is in it; the transfers of the savings
    `plan` that aren't done fill what is left."""
    found: list[dict[str, Any]] = [
        {
            "date": one.day.isoformat(),
            "amount": one.amount,
            "to": "account",
            "account": one.account,
            "from": name,
        }
        for one in ready
    ]
    found += [
        {
            "date": one.day.isoformat(),
            "amount": one.amount,
            "to": "account",
            "account": one.account,
            "from": None,
        }
        for one in accounts
    ]
    to_savings = sorted((row for row in plan if not row["done"]), key=lambda row: row["date"])
    found += [
        {
            "date": row["date"],
            "amount": row["amount"],
            "to": "savings",
            "account": None,
            "from": None,
        }
        for row in to_savings[: max(0, MOST - len(found))]
    ]
    return sorted(
        found, key=lambda move: (move["date"], move["to"] == "savings", move["from"] is None)
    )
