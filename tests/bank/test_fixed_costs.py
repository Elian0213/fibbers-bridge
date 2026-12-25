"""Fixed costs found in the transactions, and the household's edits to them."""

from __future__ import annotations

from datetime import date

import pytest

from custom_components.fibbers_bridge.finance import fixed_costs as fc
from custom_components.fibbers_bridge.finance.merchants import clean_name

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
    assert [(c.name, c.owner, c.day, c.amount) for c in costs] == [
        ("Energy Company", None, 15, 110),
        ("Insurer", "Person A", 26, 130),
        ("Landlord", None, 2, 1200),
        ("Phone Company", "Person A", 19, 25),
        ("Streaming Service", "Person B", 10, 15),
    ]
    landlord = next(c for c in costs if c.name == "Landlord")
    assert len(landlord.keys) == 3


def test_a_normal_month_asks_each_cost_once() -> None:
    assert fc.per_month(fc.detect(debits(), data.TODAY)) == 1480


@pytest.mark.parametrize(
    ("today", "expected"),
    [
        (date(2026, 12, 30), [(date(2026, 12, 10), "late"), (date(2027, 1, 10), "open")]),
        # Two months overdue in one long period: only the newest is asked.
        (date(2027, 1, 12), [(date(2027, 1, 10), "open")]),
        (date(2027, 1, 20), [(date(2027, 1, 10), "late")]),
    ],
)
def test_a_cost_not_paid_for_months_is_overdue_once(today: date, expected: list) -> None:
    paid = [fc.Debit("k", date(2026, 9, 10), 30.0, "Gym", "gym", None)]
    (gym,) = fc.apply([], fc.Edits(added=(fc.FixedCost("Gym", None, 10, 30.0),)), paid, today=today)
    dues = fc.schedule([gym], paid, *PERIOD, today)
    assert [(due.day, due.status) for due in dues] == expected


def test_a_stopped_or_irregular_debit_is_not_fixed() -> None:
    later = date(2027, 3, 1)
    assert fc.detect(debits(), later) == []
    uneven = [
        fc.Debit(f"k{i}", date(2026, m, 5), amount, "Gym", "gym", None)
        for i, (m, amount) in enumerate(((10, 30), (11, 30), (12, 45)))
    ]
    assert fc.detect(uneven, data.TODAY) == []


def test_edits_leave_out_rename_and_add() -> None:
    edits = fc.Edits(
        ignore=frozenset({"streaming service"}),
        rename={"landlord": "Rent"},
        added=(fc.FixedCost("Gym", "Person A", 5, 30), fc.FixedCost("Club", None, 31, 12.5)),
    )
    costs = fc.apply(fc.detect(debits(), data.TODAY), edits, debits(), today=data.TODAY)
    names = [c.name for c in costs]
    assert names == ["Club", "Energy Company", "Gym", "Insurer", "Phone Company", "Rent"]
    gym = next(c for c in costs if c.name == "Gym")
    assert (gym.owner, gym.day, gym.amount, gym.last_paid) == ("Person A", 5, 30, None)
    club = next(c for c in costs if c.name == "Club")
    assert club.owner is None
    dues = fc.schedule([gym, club], [], data.TODAY, PERIOD[1], data.TODAY)
    assert [(due.cost.name, due.day) for due in dues] == [
        ("Club", date(2026, 12, 31)),
        ("Gym", date(2027, 1, 5)),
    ]


def test_an_added_cost_is_paid_by_debits_that_name_it() -> None:
    edits = fc.Edits(added=(fc.FixedCost("Pharmacy", None, 17, 25),))
    (pharmacy,) = fc.apply([], edits, debits(), today=data.TODAY)
    assert pharmacy.last_paid == date(2026, 12, 17)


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
    assert [(d.day, d.status) for d in dues] == [
        (date(2026, 12, 15), "open"),
        (date(2027, 1, 15), "open"),
    ]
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
    other = found + [
        fc.Debit("new", date(2026, 12, 16), 20.0, "Example Shop", "example shop", None)
    ]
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
    cost = fc.FixedCost(
        "Example Shop", None, 1, 10.0, date(2026, 11, 30), frozenset({"oct", "nov", "dec"})
    )
    assert fc.due_months([cost], found) == {"oct": "2026-10", "nov": "2026-11", "dec": "2026-12"}
    assert fc.rows([cost], [])[0]["due_month"] == "2026-12"


def _fee(account: str, *days: str, amount: float = 4.0) -> list[fc.Debit]:
    return [
        fc.Debit(
            f"{account}:{day}",
            date.fromisoformat(day),
            amount,
            "Bank Fee",
            "bank fee",
            account,
            account,
        )
        for day in days
    ]


def _status(found: list[fc.Debit], today: date) -> list[tuple[str | None, date, str]]:
    costs = fc.detect(found, today)
    dues = fc.schedule(costs, found, date(2026, 11, 25), date(2026, 12, 24), today)
    return [(due.cost.owner, due.day, due.status) for due in dues]


THREE = [
    *_fee("A", "2026-09-11", "2026-10-11", "2026-11-11"),
    *_fee("B", "2026-09-12", "2026-10-12", "2026-11-12", "2026-12-12"),
    *_fee("C", "2026-09-14", "2026-10-14", "2026-11-14", "2026-12-14"),
]


def test_one_company_takes_a_bill_from_each_account() -> None:
    found = [*THREE, *_fee("A", "2026-12-11")]
    assert [(c.owner, c.day, c.amount) for c in fc.detect(found, data.TODAY)] == [
        ("A", 11, 4),
        ("B", 12, 4),
        ("C", 14, 4),
    ]
    assert [status for _, _, status in _status(found, data.TODAY)] == ["paid"] * 3


def test_a_bill_that_moves_to_another_account_stays_one_bill() -> None:
    # The first payment from the new account, next to two bills that stay.
    moved = [*THREE, *_fee("D", "2026-12-11")]
    assert _status(moved, data.TODAY) == [
        ("D", date(2026, 12, 11), "paid"),
        ("B", date(2026, 12, 12), "paid"),
        ("C", date(2026, 12, 14), "paid"),
    ]
    # On its own, and before the payment: late where it was, not gone.
    alone = _fee("A", "2026-09-11", "2026-10-11", "2026-11-11")
    assert _status(alone, data.TODAY) == [("A", date(2026, 12, 11), "late")]
    assert _status([*alone, *_fee("D", "2026-12-13")], data.TODAY) == [
        ("D", date(2026, 12, 13), "paid")
    ]
    # Another amount from another account is another payment.
    other = [*alone, *_fee("D", "2026-12-13", amount=60.0)]
    assert _status(other, data.TODAY) == [("A", date(2026, 12, 11), "late")]


def test_an_added_cost_replaces_the_ones_its_payments_were_found_as() -> None:
    found = [*THREE, *_fee("A", "2026-12-11")]
    edits = fc.Edits(added=(fc.FixedCost("Bank fee", None, 12, 12.0),))
    (cost,) = fc.apply(fc.detect(found, data.TODAY), edits, found, today=data.TODAY)
    assert (cost.amount, cost.last_paid, len(cost.keys)) == (12, date(2026, 12, 14), 12)


def test_an_added_cost_is_paid_by_what_it_is_found_as() -> None:
    found = _fee("A", "2026-10-11", "2026-11-11")

    def paid(name: str, match: str = "") -> int:
        edits = fc.Edits(added=(fc.FixedCost(name, None, 11, 4.0, match=match),))
        (cost,) = fc.apply([], edits, found, today=data.TODAY)
        return len(cost.keys)

    assert paid("Account costs", match="Bank fee") == 2
    # Without it, or when nothing goes by it, the name does.
    assert paid("Bank fee") == paid("Bank fee", match="Example Bank") == 2
    assert paid("Account costs") == 0


def test_an_added_cost_at_a_changed_amount_is_found_by_its_counterparty() -> None:
    (payment,) = _fee("A", "2026-12-11", amount=50.0)
    gym = fc.FixedCost("Gym", None, 11, 40.0, match="Bank fee")
    (due,) = fc.schedule([gym], [payment], date(2026, 11, 25), date(2026, 12, 24), data.TODAY)
    assert (due.status, due.amount, due.amount_changed) == ("paid", 50, True)


def test_a_cost_knows_the_account_that_paid_it_last() -> None:
    def paid(day: date, account: str) -> fc.Debit:
        return fc.Debit(f"{account}{day}", day, 30.0, "Gym", "gym", None, account)

    debits = [
        paid(date(2026, 10, 10), "a"),
        paid(date(2026, 11, 10), "a"),
        paid(date(2026, 12, 10), "b"),
    ]
    assert [cost.account for cost in fc.detect(debits, data.TODAY)] == ["b"]
    added = fc.FixedCost("Gym", None, 10, 30.0)
    assert fc.apply([], fc.Edits(added=(added,)), debits, today=data.TODAY)[0].account == "b"
    assert fc.apply([], fc.Edits(added=(added,)), [], today=data.TODAY)[0].account is None
    # One bank, a fee per account.
    fees = [
        fc.Debit(f"{who}{at}", date(2026, 12, at), much, "Fee", "fee", who, who)
        for who, at, much in (("a", 11, 3.45), ("b", 12, 2.95))
    ]
    costs = fc.apply(
        [],
        fc.Edits(added=(fc.FixedCost("Fee", "a", 11, 3.45), fc.FixedCost("Fee", "b", 12, 2.95))),
        fees,
        today=data.TODAY,
    )
    assert [cost.account for cost in costs] == ["a", "b"]
    # The kept day budgets go by this text: another one would throw them away.
    assert "account" not in repr(added)


def _insured(who: str | None, account: str, *days: str, amount: float) -> list[fc.Debit]:
    return [
        fc.Debit(
            f"{account}:{day}",
            date.fromisoformat(day),
            amount,
            "Harbour Health",
            "harbour health",
            who,
            account,
        )
        for day in days
    ]


def _payers(
    today: str, *costs: tuple[str | None, int, float], paid: list[fc.Debit]
) -> list[str | None]:
    """The account of each cost at the insurer, given as (owner, day, amount)."""
    added = tuple(
        fc.FixedCost(f"Health {n}", *cost, match="Harbour Health") for n, cost in enumerate(costs)
    )
    now = date.fromisoformat(today)
    found = fc.apply([], fc.Edits(added=added), [d for d in paid if d.day <= now], today=now)
    return [cost.account for cost in found]


@pytest.mark.parametrize("robins", [140, 150], ids=["another amount", "the same amount"])
@pytest.mark.parametrize(
    "today", ["2031-02-23", "2031-02-25", "2031-02-28"], ids=["before", "after Sam", "after both"]
)
def test_two_people_with_a_cost_at_one_company(today: str, robins: float) -> None:
    paid = [
        *_insured("Sam", "sam", "2030-12-24", "2031-01-24", "2031-02-24", amount=150),
        *_insured("Robin", "robin", "2030-12-27", "2031-01-27", "2031-02-27", amount=robins),
    ]
    assert _payers(today, ("Sam", 24, 150), ("Robin", 27, robins), paid=paid) == ["sam", "robin"]


def test_a_cost_without_an_owner_goes_by_the_last_month() -> None:
    paid = [
        *_insured("Sam", "sam", "2031-01-24", "2031-02-24", amount=150),
        *_insured(None, "joint", "2031-01-27", amount=140),
    ]
    assert _payers("2031-02-25", (None, 27, 140), paid=paid) == ["sam"]
    assert _payers("2031-02-23", (None, 27, 140), paid=paid) == ["joint"]


def test_a_cost_somebody_else_really_paid_moves_to_their_account() -> None:
    paid = [
        *_insured("Robin", "robin", "2030-12-27", "2031-01-27", amount=140),
        *_insured("Sam", "sam", "2031-01-24", "2031-02-24", amount=140),
    ]
    # Sam has no cost there, so the last payment was for this one.
    assert _payers("2031-03-03", ("Robin", 27, 140), paid=paid) == ["sam"]
    assert _payers("2031-03-04", ("Robin", 27, 140), paid=paid) == ["sam"]
    # Somebody who never paid it.
    assert _payers("2031-02-25", ("Alex", 27, 140), paid=paid) == ["sam"]


def test_of_two_payments_on_one_day_the_closest_amount_paid_it() -> None:
    """Whatever the keys are: a set of them has another order at every start."""
    found = set()
    for n in range(30):
        paid = [
            fc.Debit(f"{n}-{amount}", date(2026, 12, 29), amount, "Gym", "gym", None)
            for amount in (12.5, 28.0, 60.0)
        ]
        costs = fc.apply(
            [], fc.Edits(added=(fc.FixedCost("Gym", None, 2, 30.0),)), paid, today=data.TODAY
        )
        found.update(due.paid_amount for due in fc.schedule(costs, paid, *PERIOD, data.TODAY)[:1])
    assert found == {28.0}
