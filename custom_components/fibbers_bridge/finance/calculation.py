"""Where the day budget comes from: one sum from what comes in this period to the
amount per day.

Every payment on the current accounts since the period started is in one line, with
what is still expected next to what is done. Today's spending is the exception: the
day budget is set at the start of the day, so the sum stops there and what's left
of it after today is `period_flow.free`.

What the accounts held at the start is not stored anywhere: it's what the balance
leaves once the other lines are taken off. A payment the bank took from the balance
but doesn't list yet, or one side of a transfer between two current accounts, ends
up in that line until it shows.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from .day_budget import Plan, start_of_day
from .fixed_costs import Due, FixedCost
from .income import Income, arrives, upcoming
from .kinds import SPEND_KINDS, money


@dataclass(slots=True, frozen=True)
class Booked:
    """A payment on a current account this period."""

    key: str
    day: date
    amount: float  # signed: negative is money out
    kind: str
    internal: bool = False  # to or from another current account in the balance


@dataclass(slots=True)
class _Line:
    key: str
    section: str  # in | out
    person: str | None = None
    name: str | None = None  # an allowance's key
    done: float = 0.0  # signed, like the amounts of the payments
    expected: float = 0.0
    done_on: date | None = None  # the last payment
    expected_on: date | None = None  # the next one
    late: bool = False

    def book(self, payment: Booked) -> None:
        self.done += payment.amount
        self.done_on = max(self.done_on or payment.day, payment.day)

    def expect(self, amount: float, day: date, *, late: bool = False) -> None:
        self.expected += amount
        self.expected_on = min(self.expected_on or day, day)
        self.late = self.late or late

    def as_dict(self) -> dict[str, Any]:
        done, expected = money(self.done), money(self.expected)
        return {
            "key": self.key,
            "section": self.section,
            "person": self.person,
            "name": self.name,
            "amount": money(done + expected),
            "done": done,
            "expected": expected,
            "done_on": self.done_on.isoformat() if self.done_on else None,
            "expected_on": self.expected_on.isoformat() if self.expected_on else None,
            "late": self.late,
        }


def calculation(
    plan: Plan,
    booked: Iterable[Booked],
    incomes: Sequence[Income],
    fixed: Mapping[str, FixedCost],
    rent: set[FixedCost],
    earner: str | None = None,
) -> dict[str, Any]:
    """The sum behind `plan`'s budget. `fixed` is the fixed cost each payment paid,
    `rent` the ones that are the rent, `earner` whose salary ends the period."""
    inputs = plan.inputs
    today = inputs.today
    sources = [_Line(i.kind, "in", i.person, i.name) for i in incomes]
    source_of = {key: line for i, line in zip(incomes, sources) for key in i.keys}
    other, opening = _Line("other_income", "in"), _Line("opening", "in")
    housing, bills = _Line("rent", "out"), _Line("fixed_costs", "out")
    saved, spent, own = _Line("savings", "out"), _Line("spent", "out"), _Line("own_accounts", "out")

    for payment in booked:
        if payment.day < inputs.period_start or payment.internal:
            continue
        if (cost := fixed.get(payment.key)) is not None:
            (housing if cost in rent else bills).book(payment)
        elif payment.kind in SPEND_KINDS:
            if payment.day != today:
                spent.book(payment)
        elif (source := source_of.get(payment.key)) is not None:
            source.book(payment)
        else:
            {"savings": saved, "own": own}.get(payment.kind, other).book(payment)

    for i, line in zip(incomes, sources):
        if upcoming([i], today, inputs.last_day):
            line.expect(i.amount or 0.0, i.next_date, late=i.late)
    for due in inputs.dues:
        if due.unpaid and max(due.day, today) <= inputs.last_day:
            line = housing if due.cost in rent else bills
            line.expect(-due.amount, due.day, late=due.status == "late")
    if inputs.savings_needed:
        saved.expect(-inputs.savings_needed, inputs.savings_day)

    lines = [*sources, other, opening, housing, bills, saved, spent, own]
    opening.done = inputs.available - sum(money(line.done) for line in lines)
    opening.done_on = inputs.period_start
    rows = [row for line in lines if (row := line.as_dict())["done"] or row["expected"]]
    totals = {
        section: money(sum(row["amount"] for row in rows if row["section"] == section)) for section in ("in", "out")
    }
    return {
        "since": inputs.period_start.isoformat(),
        "until": inputs.last_day.isoformat(),
        "days": (inputs.last_day - today).days + 1,
        "next_payday": {"date": (inputs.last_day + timedelta(days=1)).isoformat(), "person": earner},
        "lines": rows,
        "total_in": totals["in"],
        "total_out": totals["out"],
        "remaining": money(totals["in"] + totals["out"]),
        "parts": _parts(plan, incomes),
    }


def _parts(plan: Plan, incomes: Sequence[Income]) -> list[dict[str, Any]]:
    """The days that share one budget, as set at the start of today. More than one
    when an income can't be spent before it's in: `income` is what raises the next."""
    today = plan.inputs.today
    segments = start_of_day(plan.inputs)
    out = []
    for index, segment in enumerate(segments):
        after = segment.end + timedelta(days=1)
        raises = (
            next((i for i in incomes if i.amount and arrives(i, today) == after), None)
            if index < len(segments) - 1
            else None
        )
        out.append(
            {
                "start": segment.start.isoformat(),
                "end": segment.end.isoformat(),
                "days": segment.days,
                "per_day": segment.per_day,
                "income": raises
                and {
                    "date": after.isoformat(),
                    "kind": raises.kind,
                    "person": raises.person,
                    "name": raises.name,
                    "amount": raises.amount,
                },
            }
        )
    return out


def paid_by(costs: Iterable[FixedCost], dues: Iterable[Due]) -> dict[str, FixedCost]:
    """{payment key: the fixed cost it paid}, one with a changed amount included."""
    found = {key: cost for cost in costs for key in cost.keys}
    return found | {due.paid_key: due.cost for due in dues if due.paid_key is not None}
