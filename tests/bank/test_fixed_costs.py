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


def test_one_list_for_the_period() -> None:
    """Paid, open and the totals come from one schedule: a bill paid in the period
    is never also still to pay."""
    found = debits()
    costs = fc.detect(found, data.TODAY)
    dues = fc.schedule(costs, found, *PERIOD)
    seen = [(d.cost.name, d.day, d.status) for d in dues]
    assert seen == [
        ("Phone Company", date(2026, 12, 19), "paid"),
        ("Insurer", date(2026, 12, 26), "open"),
        ("Landlord", date(2027, 1, 2), "open"),
        ("Streaming Service", date(2027, 1, 10), "open"),
        ("Energy Company", date(2027, 1, 15), "open"),
        ("Phone Company", date(2027, 1, 19), "open"),
    ]
    summary = fc.summary(dues)
    assert summary["paid"] == {"count": 1, "total": 25}
    assert summary["open"] == {"count": 5, "total": 1480}
    assert summary["to_keep"] == 1480
    assert fc.unpaid_total(dues, data.TODAY, PERIOD[1], data.TODAY) == 1480
    rows = {r["name"]: r for r in fc.rows(costs, dues)}
    assert rows["Phone Company"]["status"] == "open"  # January's is still to pay
    assert rows["Phone Company"]["due_date"] == "2027-01-19"
    assert rows["Energy Company"]["last_paid"] == "2026-12-15"


def test_a_bill_due_before_the_period_but_unpaid_belongs_to_it() -> None:
    cost = fc.FixedCost("Example Shop", None, 15, 10.0)
    dues = fc.schedule([cost], [], date(2026, 12, 18), date(2027, 1, 17))
    assert [(d.day, d.status) for d in dues] == [(date(2026, 12, 15), "open"), (date(2027, 1, 15), "open")]
    paid = fc.Debit("k", date(2026, 12, 19), 10.0, "Example Shop", "example shop", None)
    cost = fc.FixedCost("Example Shop", None, 15, 10.0, paid.day, frozenset({"k"}))
    dues = fc.schedule([cost], [paid], date(2026, 12, 18), date(2027, 1, 17))
    assert [(d.day, d.status, d.paid_on) for d in dues] == [
        (date(2026, 12, 15), "paid", date(2026, 12, 19)),
        (date(2027, 1, 15), "open", None),
    ]


def _history(*paid: tuple[str, float]) -> list[fc.Debit]:
    return [
        fc.Debit(f"k{i}", date.fromisoformat(day), amount, "Example Shop", "example shop", None)
        for i, (day, amount) in enumerate(paid)
    ]


def test_overdue_is_late_after_a_wider_match_failed() -> None:
    found = _history(("2026-09-05", 10.0), ("2026-10-05", 10.0), ("2026-11-05", 10.0))
    (cost,) = fc.detect(found, date(2026, 12, 1))
    period = (date(2026, 11, 25), date(2026, 12, 24))
    # The 5th passed three days ago: still open.
    (due,) = fc.schedule([cost], found, *period, date(2026, 12, 8))
    assert (due.day, due.status, due.days_late) == (date(2026, 12, 5), "open", 0)
    # Four days: late.
    (due,) = fc.schedule([cost], found, *period, date(2026, 12, 9))
    assert (due.status, due.days_late) == ("late", 4)
    assert fc.summary([due])["late"] == {"count": 1, "total": 10.0}
    assert fc.summary([due])["to_keep"] == 10.0
    assert fc.rows([cost], [due])[0]["days_late"] == 4


def test_a_changed_amount_or_a_late_debit_still_pays_it() -> None:
    found = _history(("2026-09-05", 10.0), ("2026-10-05", 10.0), ("2026-11-05", 10.0))
    (cost,) = fc.detect(found, date(2026, 12, 1))
    period = (date(2026, 11, 25), date(2026, 12, 24))
    pricier = found + [
        fc.Debit("new", date(2026, 12, 16), 12.5, "Example Shop", "example shop", None)
    ]
    (due,) = fc.schedule([cost], pricier, *period, date(2026, 12, 20))
    assert (due.status, due.paid_on, due.paid_amount, due.amount_changed) == (
        "paid",
        date(2026, 12, 16),
        12.5,
        True,
    )
    # Twice the price is something else: late.
    other = found + [fc.Debit("new", date(2026, 12, 16), 20.0, "Example Shop", "example shop", None)]
    (due,) = fc.schedule([cost], other, *period, date(2026, 12, 20))
    assert due.status == "late"


def test_a_payment_belongs_to_the_month_it_was_for() -> None:
    """Rent due on the 1st, paid on the 30th, is next month's; paid on the 3rd,
    this month's: never two in one month and none in the next."""
    found = [
        fc.Debit("oct", date(2026, 9, 30), 10.0, "Example Shop", "example shop", None),
        fc.Debit("nov", date(2026, 11, 2), 10.0, "Example Shop", "example shop", None),
        fc.Debit("dec", date(2026, 11, 30), 10.0, "Example Shop", "example shop", None),
    ]
    cost = fc.FixedCost("Example Shop", None, 1, 10.0, date(2026, 11, 30), frozenset({"oct", "nov", "dec"}))
    assert fc.due_months([cost], found) == {"oct": "2026-10", "nov": "2026-11", "dec": "2026-12"}
    assert fc.rows([cost], [])[0]["due_month"] == "2026-12"
