"""A savings account set aside for fixed costs: its balance, what it covers, and money that
shows on one side only."""

from __future__ import annotations

from datetime import date

import pytest

from custom_components.fibbers_bridge.finance import day_budget as db, set_aside as sa, unbooked
from custom_components.fibbers_bridge.finance.fixed_costs import Due, FixedCost
from custom_components.fibbers_bridge.finance.savings import Anchor
from custom_components.fibbers_bridge.finance.unbooked import Lot, Open

TODAY, LAST = date(2031, 3, 3), date(2031, 3, 20)
RENT = FixedCost("Landlord Co", None, 7, 422.5, account="joint")
PHONE = FixedCost("Blinkfone", "Robin", 1, 24.0, account="robin")
ENERGY = FixedCost("Gridline Energy", None, 12, 96.2, account="joint")


def d(day: int) -> date:
    return date(2031, 3, day)


def due(cost: FixedCost, day: int, status: str = "open") -> Due:
    return Due(cost, d(day), status)


FIRST, SECOND = due(RENT, 7), due(RENT, 7)
BOTH = [FIRST, SECOND]


def covered(balance: float, dues: list[Due] = BOTH, paid: tuple = ()) -> list[float]:
    return [one.covered for one in sa.cover(dues, dues, balance, paid)]


def test_it_covers_up_to_its_balance_the_earliest_first() -> None:
    assert covered(845) == [422.5, 422.5]
    assert covered(1000) == [422.5, 422.5]
    assert covered(500) == [422.5, 77.5]
    assert covered(0) == covered(-5) == [0, 0]
    assert covered(10.01) == [10.01, 0]


def test_the_costs_it_is_for() -> None:
    late, paid, next_period = due(PHONE, 1, "late"), due(RENT, 1, "paid"), due(ENERGY, 21)
    dues = [FIRST, late, paid, due(ENERGY, 12), next_period]
    assert sa.to_pay(dues, sa.RENT, {RENT}, TODAY, LAST) == [FIRST]
    assert sa.to_pay(dues, sa.FIXED_COSTS, {RENT}, TODAY, LAST) == [late, FIRST, due(ENERGY, 12)]
    # The last day of the period counts, the next one doesn't.
    assert sa.to_pay([due(RENT, 20), due(RENT, 21)], sa.RENT, {RENT}, TODAY, LAST) == [
        due(RENT, 20)
    ]


def test_a_cost_that_is_paid_and_not_booked_needs_nothing_more() -> None:
    assert covered(845, paid=(("joint", 422.5),)) == [0, 422.5]
    assert covered(845, paid=(("joint", 422.5), ("joint", 422.5))) == [0, 0]
    assert covered(845, paid=(("joint", 30.0),)) == [422.5, 422.5]


def test_the_balance_of_an_account_that_is_not_linked() -> None:
    flows = [(d(1), 100.0), (d(3), 845.0), (d(5), -845.0)]
    anchor = Anchor(50, d(1))  # after that day's transfer
    assert [sa.balance_on(d(day), flows, anchor) for day in (2, 3, 4, 5)] == [50, 895, 895, 50]
    # Before the day it was filled in for: without what came after.
    assert sa.balance_on(date(2031, 2, 28), flows, anchor) == -50


@pytest.mark.parametrize(
    ("money", "balance", "leaving"),
    [
        ({}, 845, 0),
        ({"above": (845,)}, 0, 0),  # it went back: all of it
        ({"above": (422.5,)}, 422.5, 0),  # or a part
        ({"above": (100,)}, 745, 0),  # in doubt it's this money, the lower outcome
        ({"above": (2000,)}, 0, 0),
        ({"left_current": 845}, 1690, 845),
    ],
)
def test_on_its_way_and_not_linked(money: dict, balance: float, leaving: float) -> None:
    assert sa.on_its_way(845, BOTH, linked=False, **money) == sa.Pot(balance, leaving)


@pytest.mark.parametrize(
    ("before", "money", "pot"),
    [
        (0, {"lots": (845,)}, sa.Pot(845, 845)),  # off its balance, nowhere yet
        (0, {"lots": (845,), "above": (845,)}, sa.Pot(0, 0)),  # in the current account's
        (0, {"lots": (500,)}, sa.Pot(500, 500)),  # all that was in it
        (300, {"lots": (500,)}, sa.Pot(300, 0)),  # not an amount of the rent: gone
        (0, {"to_it": 500}, sa.Pot(500, 500)),  # listed on one side: any amount
        (500, {"from_it": 500}, sa.Pot(0, 0)),
        (0, {"to_current": 500}, sa.Pot(0, 0, 500)),
        (
            845,
            {"above": (845,)},
            sa.Pot(845, 0),
        ),  # the bank has its balance: that is not this money
    ],
)
def test_on_its_way_and_linked(before: float, money: dict, pot: sa.Pot) -> None:
    assert sa.on_its_way(before, BOTH, linked=True, **money) == pot


def gone(room: float, *lots: float) -> tuple[float, float]:
    found = unbooked.spending(
        {"joint": Open(tuple(Lot(one, TODAY) for one in lots))}, (), (), (room, sa.amounts(BOTH))
    )
    return found.aside, found.total


def test_only_an_amount_of_its_costs_went_there() -> None:
    assert gone(845, 845) == (845, 0)
    assert gone(845, 422.5, 422.5) == (845, 0)
    assert gone(845, 422.5) == (422.5, 0)
    assert gone(845, 500) == (0, 500)
    assert gone(422.5, 845) == (0, 845)  # more than is missing: something else
    assert gone(0, 422.5) == (0, 422.5)
    assert sa.amounts([]) == []


def inputs(dues: list[Due], available: float = 1000.0) -> db.Inputs:
    return db.Inputs(TODAY, available, 0.0, date(2031, 2, 21), LAST, (), dues=tuple(dues))


def test_the_budget_takes_off_what_is_not_covered_on_its_own_day() -> None:
    dues = [*BOTH, due(ENERGY, 12)]
    without, all_of_it, part = (inputs(sa.cover(dues, BOTH, balance)) for balance in (0, 845, 500))
    assert [round(db.remaining(one), 2) for one in (without, all_of_it, part)] == [
        58.8,
        903.8,
        558.8,
    ]
    assert db.most_to_save(all_of_it) == 903.8
    assert db.shortfall(inputs(sa.cover(dues, BOTH, 845), 50)) == 46.2
    # The bills are still what they are.
    assert db.flow(db.plan(all_of_it))["bills"] == db.flow(db.plan(without))["bills"] == 941.2


def test_before_an_income_only_what_is_on_the_accounts_can_be_spent() -> None:
    def plan(available: float, covered: float) -> list[tuple[int, float]]:
        salary = db.Expected(d(10), "Robin", 1000)
        parts = [due(RENT, 12), due(RENT, 12)]
        rent = sa.cover(parts, parts, covered)
        found = db.start_of_day(
            db.Inputs(TODAY, available, 0.0, date(2031, 2, 21), LAST, (salary,), dues=tuple(rent))
        )
        return [(one.days, one.per_day) for one in found]

    # 1,400 until payday either way: evenly, or less until the salary is in and more after it.
    assert plan(1245, 0) == [(18, 77.78)]
    assert plan(400, 845) == [(7, 57.14), (11, 90.91)]


def test_each_amount_is_taken_out_once() -> None:
    assert sa.without([24, 50, 24], [24, 10]) == [50, 24]
