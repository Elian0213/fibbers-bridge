"""Fixed costs found in the transactions, and the household's edits to them."""

from __future__ import annotations

from datetime import date

import pytest

from custom_components.fibbers_bridge.bank.logic import fixed_costs as fc
from custom_components.fibbers_bridge.bank.logic.merchants import clean_name

from . import household_data as data

OWNERS = {"uid-a": "Person A", "uid-b": "Person B", "uid-joint": None}
OWN = {data.IBAN_A, data.IBAN_B, data.IBAN_JOINT, data.IBAN_SAVINGS, data.IBAN_ELSEWHERE}
PERIOD = (date(2026, 12, 18), date(2027, 1, 24))


def debits() -> list[fc.Debit]:
    out = []
    for uid, owner in OWNERS.items():
        for key, tx in data.rows(uid).items():
            if tx["a"] >= 0 or tx["iban"] in OWN:
                continue
            name = clean_name(tx["shop"])
            out.append(
                fc.Debit(
                    key=f"{uid}:{key}",
                    day=date.fromisoformat(tx["d"]),
                    amount=-tx["a"],
                    name=name,
                    group=tx["iban"] or name.lower(),
                    owner=owner,
                )
            )
    return out


def test_monthly_debits_are_found_and_weekly_shopping_is_not() -> None:
    costs = fc.detect(debits(), data.TODAY)
    assert [c.as_dict(PERIOD[0]) for c in costs] == [
        {"name": "Energy Company", "owner": None, "day": 15, "amount": 110, "status": "open"},
        {"name": "Insurer", "owner": "Person A", "day": 26, "amount": 130, "status": "open"},
        {"name": "Landlord", "owner": None, "day": 2, "amount": 1200, "status": "open"},
        {"name": "Phone Company", "owner": "Person A", "day": 19, "amount": 25, "status": "paid"},
        {"name": "Streaming Service", "owner": "Person B", "day": 10, "amount": 15, "status": "open"},
    ]
    landlord = next(c for c in costs if c.name == "Landlord")
    assert len(landlord.keys) == 3


def test_what_falls_due_before_the_period_ends() -> None:
    costs = {c.name: c for c in fc.detect(debits(), data.TODAY)}
    start, end = data.TODAY, PERIOD[1]
    assert costs["Insurer"].due(start, end, start) == [date(2026, 12, 26)]
    # Paid on the 19th, so the next one is January's.
    assert costs["Phone Company"].due(start, end, start) == [date(2027, 1, 19)]
    assert costs["Landlord"].due(start, date(2026, 12, 31), start) == []
    # Overdue counts today, and not again later.
    late = date(2026, 12, 30)
    assert costs["Insurer"].due(late, end, late) == [late]
    assert costs["Insurer"].due(date(2027, 1, 2), end, late) == []
    assert fc.open_total(costs.values(), start, end, start) == 1480
    assert fc.per_month(costs.values()) == 1480


def test_a_stopped_or_irregular_debit_is_not_fixed() -> None:
    later = date(2027, 3, 1)
    assert fc.detect(debits(), later) == []
    uneven = [
        fc.Debit(f"k{i}", date(2026, m, 5), amount, "Gym", "gym", None)
        for i, (m, amount) in enumerate(((10, 30), (11, 30), (12, 45)))
    ]
    assert fc.detect(uneven, data.TODAY) == []


def test_edits_leave_out_rename_and_add() -> None:
    edits = fc.parse_edits(
        "# corrections\n- Streaming service\nLandlord = Rent\n+ Gym, 5, 30, Person A\n+ Club, 31, 12.50\n"
    )
    costs = fc.apply(fc.detect(debits(), data.TODAY), edits, debits())
    names = [c.name for c in costs]
    assert names == ["Club", "Energy Company", "Gym", "Insurer", "Phone Company", "Rent"]
    gym = next(c for c in costs if c.name == "Gym")
    assert (gym.owner, gym.day, gym.amount, gym.last_paid) == ("Person A", 5, 30, None)
    assert gym.due(data.TODAY, PERIOD[1], data.TODAY) == [date(2027, 1, 5)]
    club = next(c for c in costs if c.name == "Club")
    assert club.owner is None and club.due(data.TODAY, PERIOD[1], data.TODAY) == [date(2026, 12, 31)]


def test_an_added_cost_is_paid_by_debits_that_name_it() -> None:
    edits = fc.parse_edits("+ Pharmacy, 17, 25")
    (pharmacy,) = [c for c in fc.apply([], edits, debits())]
    assert pharmacy.last_paid == date(2026, 12, 17)
    # Paid the day before the period started: open again this period.
    assert (pharmacy.status(date(2026, 12, 1)), pharmacy.status(PERIOD[0])) == ("paid", "open")


@pytest.mark.parametrize(
    "text",
    ["Landlord", "-", "= Rent", "+ Gym", "+ Gym, 0, 30", "+ Gym, 5, x", "+ , 5, 30"],
)
def test_bad_edits(text: str) -> None:
    with pytest.raises(fc.EditsError, match="line 1"):
        fc.parse_edits(text)
