"""Where the day budget comes from: one sum from what comes in this period to the
amount per day.

Every payment on the current accounts since the period started is in one line, with
what is still expected next to what is done. Today's spending is the exception: the
day budget is set at the start of the day, so the sum stops there and what's left
of it after today is `period_flow.free`. What was paid before today and isn't booked yet
has a line of its own.

What the accounts held at the start is not stored anywhere: it's what the balance
leaves once the other lines are taken off. A payment the bank took from the balance
but doesn't list yet, when that isn't known (see `unbooked`), or one side of a transfer between two current accounts, ends
up in that line until it shows. One made before the period and booked in it stays
there: that money was spent when the period started.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, NamedTuple

from .day_budget import Inputs, Plan, remaining, start_of_day
from .fixed_costs import Due, FixedCost
from .income import Income, arrives, upcoming
from .kinds import SPEND_KINDS, money


@dataclass(slots=True, frozen=True)
class Booked:
    """A payment on a current account this period."""

    key: str
    day: date  # it was made; a bill's or an income's booking
    amount: float  # signed: negative is money out
    kind: str
    internal: bool = False  # to or from another current account in the balance
    set_aside: bool = False  # to or from the account set aside for fixed costs


@dataclass(slots=True, frozen=True)
class Aside:
    """The account set aside for fixed costs, as its line has it."""

    name: str | None
    purpose: str

    @property
    def line(self) -> LineId:
        return LineId("set_aside", name=self.name)


class LineId(NamedTuple):
    """Which line of the sum: its key, with whose and which income it is."""

    key: str
    person: str | None = None
    name: str | None = None  # an allowance's key, or the name of the account set aside


INCOME_LINES = ("salary", "allowance")
REST_IN = ("other_income", "opening")
OUT = ("rent", "fixed_costs", "set_aside", "savings", "spent", "unbooked", "own_accounts")
LINES = (*INCOME_LINES, *REST_IN, *OUT)


@dataclass(slots=True)
class _Line:
    id: LineId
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
            "key": self.id.key,
            "section": "out" if self.id.key in OUT else "in",
            "person": self.id.person,
            "name": self.id.name,
            "amount": money(done + expected),
            "done": done,
            "expected": expected,
            "done_on": self.done_on.isoformat() if self.done_on else None,
            "expected_on": self.expected_on.isoformat() if self.expected_on else None,
            "late": self.late,
        }


def _income_line(income: Income) -> LineId:
    return LineId(income.kind, income.person, income.name)


def lines_of(
    booked: Iterable[Booked],
    incomes: Iterable[Income],
    fixed: Mapping[str, FixedCost],
    rent: set[FixedCost],
    since: date,
    today: date,
    aside: Aside | None = None,
) -> dict[str, LineId]:
    """{payment key: the line it counts in}, for the sum and for the payments behind
    a line. Payments before the period, between current accounts and today's spending
    are in none."""
    received = {key: _income_line(income) for income in incomes for key in income.keys}
    out = {}
    for payment in booked:
        if payment.day < since or payment.internal:
            continue
        if (cost := fixed.get(payment.key)) is not None:
            out[payment.key] = LineId("rent" if cost in rent else "fixed_costs")
        elif payment.kind in SPEND_KINDS:
            if payment.day != today:
                out[payment.key] = LineId("spent")
        elif payment.key in received:
            out[payment.key] = received[payment.key]
        elif payment.set_aside and aside is not None:
            out[payment.key] = aside.line
        else:
            other = {"savings": "savings", "own": "own_accounts"}
            out[payment.key] = LineId(other.get(payment.kind, "other_income"))
    return out


def _expect(
    lines: Mapping[LineId, _Line],
    inputs: Inputs,
    incomes: Iterable[Income],
    rent: set[FixedCost],
    aside: Aside | None,
) -> None:
    """Put what is still to come this period in its line."""
    for i in upcoming(incomes, inputs.today, inputs.last_day):
        lines[_income_line(i)].expect(i.amount or 0.0, i.next_date, late=i.late)
    for due in inputs.dues:
        if due.unpaid and max(due.day, inputs.today) <= inputs.last_day:
            line = LineId("rent" if due.cost in rent else "fixed_costs")
            lines[line].expect(-due.amount, due.day, late=due.status == "late")
            if aside is not None and due.covered:
                lines[aside.line].expect(due.covered, due.day)
    if inputs.savings_needed:
        lines[LineId("savings")].expect(-inputs.savings_needed, inputs.savings_day)


def _rows(lines: Iterable[_Line], aside: Aside | None) -> list[dict[str, Any]]:
    """The lines with something in them."""
    rows = [row for line in lines if (row := line.as_dict())["done"] or row["expected"]]
    for row in rows:
        if aside is not None and row["key"] == "set_aside":
            row["for"] = aside.purpose
    return rows


def calculation(
    plan: Plan,
    booked: Iterable[Booked],
    incomes: Sequence[Income],
    fixed: Mapping[str, FixedCost],
    rent: set[FixedCost],
    earner: str | None = None,
    unbooked: float = 0.0,
    aside: Aside | None = None,
) -> dict[str, Any]:
    """The sum behind `plan`'s budget. `fixed` is the fixed cost each payment paid,
    `rent` the ones that are the rent, `earner` whose salary ends the period, `unbooked`
    what was spent since it started and before today, and isn't booked yet, `aside` the
    account that pays what the dues have as covered."""
    inputs = plan.inputs
    today = inputs.today
    booked = list(booked)
    out = [aside.line if aside and key == "set_aside" else LineId(key) for key in OUT]
    order = [*map(_income_line, incomes), *map(LineId, REST_IN), *out]
    lines = {line: _Line(line) for line in order}
    counted = lines_of(booked, incomes, fixed, rent, inputs.period_start, today, aside)
    for payment in booked:
        if (line := counted.get(payment.key)) is not None:
            lines[line].book(payment)
    lines[LineId("unbooked")].done = -unbooked
    _expect(lines, inputs, incomes, rent, aside)

    opening = lines[LineId("opening")]
    opening.done = inputs.available - sum(money(line.done) for line in lines.values())
    opening.done_on = inputs.period_start
    rows = _rows(lines.values(), aside)
    totals = {
        section: money(sum(row["amount"] for row in rows if row["section"] == section))
        for section in ("in", "out")
    }
    return {
        "since": inputs.period_start.isoformat(),
        "until": inputs.last_day.isoformat(),
        "days": (inputs.last_day - today).days + 1,
        "next_payday": {
            "date": (inputs.last_day + timedelta(days=1)).isoformat(),
            "person": earner,
        },
        "lines": rows,
        "total_in": totals["in"],
        "total_out": totals["out"],
        "remaining": money(remaining(inputs)),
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
                **segment.as_dict(),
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
