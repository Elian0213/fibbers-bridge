"""The day budget as one sum: every euro in one line, whatever the day looks like."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest

from custom_components.fibbers_bridge.finance import (
    calculation as c,
    day_budget as db,
    fixed_costs as fc,
)
from custom_components.fibbers_bridge.finance.income import Income, arrives, upcoming
from custom_components.fibbers_bridge.finance.payday import DEFAULT_RULE

START, END = date(2026, 12, 18), date(2027, 1, 24)
OPENING = 100.0
RENT = fc.FixedCost("Landlord", None, 2, 700.0)
PHONE = fc.FixedCost("Phone company", "Person A", 19, 25.0)
ENERGY = fc.FixedCost("Energy company", None, 15, 110.0)
BOOKED = [
    c.Booked("salary-a", date(2026, 12, 18), 3000.0, "salary"),
    c.Booked("to-joint", date(2026, 12, 18), -1500.0, "own", internal=True),
    c.Booked("from-a", date(2026, 12, 18), 1500.0, "own", internal=True),
    c.Booked("save", date(2026, 12, 18), -400.0, "savings"),
    c.Booked("phone", date(2026, 12, 19), -25.0, "spend"),
    c.Booked("shop", date(2026, 12, 19), -60.0, "spend"),
    c.Booked("shop-back", date(2026, 12, 20), 10.0, "refund"),
    c.Booked("care-1", date(2026, 12, 20), 90.0, "extra_income"),
    c.Booked("friend", date(2026, 12, 21), 15.0, "reimbursement"),
    c.Booked("pot", date(2026, 12, 21), -5.0, "own"),
    c.Booked("shop-2", date(2026, 12, 22), -40.0, "spend"),
    c.Booked("salary-b", date(2026, 12, 31), 2000.0, "salary"),
    c.Booked("rent", date(2027, 1, 2), -700.0, "spend"),
]


def _income(
    person: str,
    kind: str,
    amount: float,
    day: date,
    today: date,
    *keys: str,
    name: str | None = None,
) -> Income:
    return Income(
        person,
        kind,
        DEFAULT_RULE,
        (START,),
        amount,
        day,
        amount,
        day < today,
        name,
        frozenset(keys),
    )


def _sum(
    today: date,
    *,
    extra: list[c.Booked] | None = None,
    b_on: date = date(2026, 12, 31),
    save: float = 100.0,
    unlisted: float = 0.0,
) -> tuple[db.Plan, dict[str, Any]]:
    """The period above as it stands at the end of `today`; `unlisted` is off the
    balance already but not among the payments."""
    booked = [p for p in [*BOOKED, *(extra or [])] if p.day <= today]
    seen = {p.key for p in booked}
    incomes = [
        _income("Person A", "salary", 3000, date(2027, 1, 25), today, "salary-a"),
        _income(
            "Person B",
            "salary",
            2000,
            date(2027, 1, 29) if "salary-b" in seen else b_on,
            today,
            "salary-b",
        ),
        _income("Joint", "allowance", 90, date(2027, 1, 20), today, "care-1", name="zorgtoeslag"),
    ]
    fixed = {"phone": PHONE, "rent": RENT}
    dues = [
        fc.Due(PHONE, date(2026, 12, 19), "paid", date(2026, 12, 19), 25.0)
        if "phone" in seen
        else fc.Due(PHONE, date(2026, 12, 19), "open"),
        fc.Due(RENT, date(2027, 1, 2), "paid", date(2027, 1, 2), 700.0)
        if "rent" in seen
        else fc.Due(RENT, date(2027, 1, 2), "late" if today > date(2027, 1, 5) else "open"),
        fc.Due(ENERGY, date(2027, 1, 15), "late" if today > date(2027, 1, 18) else "open"),
    ]
    spent_today = -sum(
        p.amount
        for p in booked
        if p.day == today and p.kind in ("spend", "refund") and p.key not in fixed
    )
    inputs = db.Inputs(
        today=today,
        available=OPENING + sum(p.amount for p in booked) + spent_today - unlisted,
        spent_today=spent_today,
        period_start=START,
        period_end=END,
        incomes=tuple(
            db.Expected(arrives(i, today), i.person, i.amount)
            for i in upcoming(incomes, today, END)
            if i.amount
        ),
        dues=tuple(dues),
        savings_needed=save,
    )
    plan = db.plan(inputs)
    return plan, c.calculation(plan, booked, incomes, fixed, {RENT}, "Person A")


def _lines(found: dict[str, Any]) -> dict[tuple[str, str | None], dict[str, Any]]:
    return {(line["key"], line["person"]): line for line in found["lines"]}


def _check(plan: db.Plan, found: dict[str, Any]) -> None:
    """The lines are the budget: to the cent, up to what today spent."""
    assert round(sum(line["amount"] for line in found["lines"]), 2) == found["remaining"]
    assert all(
        line["amount"] == round(line["done"] + line["expected"], 2) for line in found["lines"]
    )
    assert found["remaining"] == round(found["total_in"] + found["total_out"], 2)
    assert round(found["remaining"] - plan.inputs.spent_today, 2) == db.flow(plan)["free"]
    parts = found["parts"]
    assert parts[0]["per_day"] == plan.budget(plan.inputs.today)
    assert sum(part["per_day"] * part["days"] for part in parts) == pytest.approx(
        found["remaining"], abs=0.2
    )
    assert (parts[0]["start"], parts[-1]["end"]) == (plan.inputs.today.isoformat(), END.isoformat())
    assert _lines(found)["opening", None]["amount"] == OPENING


@pytest.mark.parametrize(
    "today",
    [
        START,
        date(2026, 12, 20),
        date(2026, 12, 22),
        date(2026, 12, 31),
        date(2027, 1, 2),
        date(2027, 1, 20),
        END,
    ],
)
def test_the_sum_is_the_budget_on_any_day(today: date) -> None:
    """The first day, halfway, after spending, on payday, with the rent paid and the last day."""
    _check(*_sum(today))


def test_every_line_says_what_is_done_and_what_is_expected() -> None:
    plan, found = _sum(date(2026, 12, 22))
    _check(plan, found)
    assert [
        (line["key"], line["section"], line["done"], line["expected"]) for line in found["lines"]
    ] == [
        ("salary", "in", 3000, 0),
        ("salary", "in", 0, 2000),
        ("allowance", "in", 90, 90),
        ("other_income", "in", 15, 0),
        ("opening", "in", 100, 0),
        ("rent", "out", 0, -700),
        ("fixed_costs", "out", -25, -110),
        ("savings", "out", -400, -100),
        # The refund comes off; today's 40 isn't in it.
        ("spent", "out", -50, 0),
        ("own_accounts", "out", -5, 0),
    ]
    assert (found["since"], found["until"], found["days"]) == ("2026-12-18", "2027-01-24", 34)
    assert found["next_payday"] == {"date": "2027-01-25", "person": "Person A"}
    lines = _lines(found)
    assert lines["allowance", "Joint"] == {
        "key": "allowance", "section": "in", "person": "Joint", "name": "zorgtoeslag", "amount": 180,
        "done": 90, "expected": 90, "done_on": "2026-12-20", "expected_on": "2027-01-20", "late": False,
    }  # fmt: skip
    assert (lines["fixed_costs", None]["done_on"], lines["fixed_costs", None]["expected_on"]) == (
        "2026-12-19",
        "2027-01-15",
    )


def test_spending_today_doesnt_move_the_sum() -> None:
    morning, evening = (
        date(2026, 12, 22),
        [c.Booked("late-shop", date(2026, 12, 22), -300.0, "spend")],
    )
    before, after = _sum(morning), _sum(morning, extra=evening)
    _check(*after)
    assert after[1] == before[1]
    assert db.flow(before[0])["free"] - db.flow(after[0])["free"] == pytest.approx(300)


def test_a_late_bill_and_a_late_income() -> None:
    today = date(2027, 1, 20)
    plan, found = _sum(today)
    _check(plan, found)
    assert _lines(found)["fixed_costs", None]["late"] is True
    late_income = _sum(date(2026, 12, 30), b_on=date(2026, 12, 28))
    _check(*late_income)
    line = _lines(late_income[1])["salary", "Person B"]
    assert (line["expected"], line["expected_on"], line["late"]) == (2000, "2026-12-28", True)


def test_money_taken_out_of_savings() -> None:
    plan, found = _sum(
        date(2026, 12, 22), extra=[c.Booked("back", date(2026, 12, 21), 600.0, "savings")], save=300
    )
    _check(plan, found)
    line = _lines(found)["savings", None]
    assert (line["done"], line["expected"], line["amount"]) == (200, -300, -100)


def test_two_amounts_when_an_income_cant_be_spent_early() -> None:
    today = date(2026, 12, 22)
    plan, found = _sum(today, extra=[c.Booked("sofa", date(2026, 12, 21), -2600.0, "spend")])
    _check(plan, found)
    first, second = found["parts"]
    assert first["per_day"] < second["per_day"]
    assert (first["end"], second["start"]) == ("2026-12-30", "2026-12-31")
    assert first["income"] == {
        "date": "2026-12-31", "kind": "salary", "person": "Person B", "name": None, "amount": 2000,
    }  # fmt: skip
    assert second["income"] is None
    # One amount otherwise.
    assert [part["income"] for part in _sum(today)[1]["parts"]] == [None]


def test_more_going_out_than_coming_in() -> None:
    plan, found = _sum(
        date(2026, 12, 22), extra=[c.Booked("car", date(2026, 12, 21), -9000.0, "spend")]
    )
    assert found["remaining"] < 0 and {part["per_day"] for part in found["parts"]} == {0}
    assert found["remaining"] == round(sum(line["amount"] for line in found["lines"]), 2)
    assert db.flow(plan)["free"] == round(found["remaining"] - plan.inputs.spent_today, 2)


def test_a_payment_not_listed_yet_is_in_the_opening_line() -> None:
    """The bank took 30 off the balance; the payment shows tomorrow."""
    plan, found = _sum(date(2026, 12, 22), unlisted=30)
    assert _lines(found)["opening", None]["amount"] == OPENING - 30
    assert round(found["remaining"] - plan.inputs.spent_today, 2) == db.flow(plan)["free"]


def test_a_bill_at_a_changed_amount_is_not_spending_too() -> None:
    history = [
        fc.Debit(f"k{n}", date(2026, n, 5), 10.0, "Example Shop", "example shop", None)
        for n in (9, 10, 11)
    ]
    (cost,) = fc.detect(history, date(2026, 12, 1))
    dearer = fc.Debit("new", date(2026, 12, 5), 12.5, "Example Shop", "example shop", None)
    dues = fc.schedule(
        [cost], [*history, dearer], date(2026, 11, 25), date(2026, 12, 24), date(2026, 12, 20)
    )
    assert c.paid_by([cost], dues) == {"k9": cost, "k10": cost, "k11": cost, "new": cost}


def test_lines_without_anything_are_left_out() -> None:
    plan, found = _sum(START, save=0)
    keys = [line["key"] for line in found["lines"]]
    assert "other_income" not in keys and "own_accounts" not in keys and "spent" not in keys
    assert START + timedelta(days=found["days"] - 1) == END
