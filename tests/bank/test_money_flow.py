"""Money in, out and moved: which flow a payment is in, and one row per move."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from custom_components.fibbers_bridge.finance import money_flow as mf, transactions as tv
from custom_components.fibbers_bridge.finance.classify import Classified

from .past_household import EXAMPLES

IBANS = {"Robin": "NL00TEST0000000001", "Joint": "NL00TEST0000000002", "Sam": "NL00TEST0000000003"}
NAMES = tv.Names(
    by_key={name: name for name in IBANS}, by_iban={iban: name for name, iban in IBANS.items()}
)
OWN = {iban: name for name, iban in IBANS.items()}
START, END = date(2031, 2, 21), date(2031, 3, 20)


def pay(
    account: str, amount: float, day: str, kind: str = "own", category: str | None = None, **tx: Any
) -> tuple[str, Classified]:
    pay.count += 1  # type: ignore[attr-defined]
    found = {"d": day, "a": amount, "shop": "Somebody", "text": "", "iban": None, **tx}
    return account, Classified(f"{account}:{pay.count}", found, kind, category)  # type: ignore[attr-defined]


pay.count = 0  # type: ignore[attr-defined]


def move(
    source: str, to: str, amount: float, left: str, arrived: str | None = None
) -> list[tuple[str, Classified]]:
    """Both sides of a move between two linked accounts."""
    return [
        pay(source, -amount, left, iban=IBANS[to], shop=to),
        pay(to, amount, arrived or left, iban=IBANS[source], shop=source),
    ]


def rows(
    pairs: list[tuple[str, Classified]], flow: str = "moved", start: date = START, end: date = END
) -> list[dict[str, Any]]:
    items = {item.key: tv.to_item(account, item, NAMES, "EUR") for account, item in pairs}
    found = mf.between(mf.entries(pairs, OWN), start, end)
    return [mf.row(entry, items, NAMES) for entry in found if flow in ("all", entry.flow)]


def total(found: list[dict[str, Any]]) -> float:
    return round(sum(row["amount"] for row in found), 2)


@pytest.mark.parametrize("case", EXAMPLES["one_row_per_move"], ids=lambda case: case["what"])
def test_one_row_per_move(case: dict[str, Any]) -> None:
    listed = case["listed"]
    pairs = []
    for account, amount, day in listed:
        if case["what"] in ("savings that aren't linked", "rounding off"):
            pairs.append(pay(account, amount, day, "savings", text="Savings account A5550123"))
        else:
            pairs.append(
                pay(account, amount, day, iban=IBANS["Joint" if account == "Robin" else "Robin"])
            )
    found = rows(pairs)
    assert (len(found), total(found)) == (case["rows"], case["total"])
    assert found[0]["count"] == case.get("count", 1)
    assert all(row["amount"] > 0 for row in found)
    if "savings" in case["what"] or "rounding" in case["what"]:
        assert {(row["from"], row["to"], row["savings"]) for row in found} == {
            (listed[0][0], "Savings A", "in")
        }
    else:
        assert {(row["from"], row["to"], row["savings"]) for row in found} == {
            ("Robin", "Joint", None)
        }


def test_the_total_stays_when_the_other_side_comes_in() -> None:
    left, arrived = move("Robin", "Joint", 200, "2031-02-27", "2031-02-28")
    before, after = rows([left]), rows([left, arrived])
    assert [(r["id"], r["date"], r["amount"], r["from"], r["to"]) for r in before] == [
        (r["id"], r["date"], r["amount"], r["from"], r["to"]) for r in after
    ]
    # Known by where it arrived first: one row all the same.
    assert total(rows([arrived])) == total(after) == 200
    assert (rows([arrived])[0]["from"], rows([arrived])[0]["to"]) == ("Robin", "Joint")


@pytest.mark.parametrize(("days", "count"), [(0, 1), (3, 1), (4, 2)])
def test_the_two_sides_are_at_most_three_days_apart(days: int, count: int) -> None:
    assert len(rows(move("Robin", "Joint", 200, "2031-02-24", f"2031-02-{24 + days}"))) == count


def test_a_move_across_payday_counts_in_the_period_it_left() -> None:
    pairs = move("Robin", "Joint", 200, "2031-02-20", "2031-02-21")
    assert rows(pairs) == []
    before = rows(pairs, start=date(2031, 1, 21), end=date(2031, 2, 20))
    assert [(r["date"], r["amount"]) for r in before] == [("2031-02-20", 200)]
    last_day = move("Robin", "Joint", 200, "2031-03-20", "2031-03-21")
    assert [r["date"] for r in rows(last_day)] == ["2031-03-20"]


def test_only_a_side_that_can_be_the_same_move_is_paired() -> None:
    day = "2031-02-24"
    to_joint = pay("Robin", -50, day, iban=IBANS["Joint"])
    assert (
        len(rows([to_joint, pay("Joint", 50, day, iban=IBANS["Sam"])])) == 2
    )  # from somebody else
    assert len(rows([to_joint, pay("Joint", 50.01, day, iban=IBANS["Robin"])])) == 2
    assert (
        len(rows([to_joint, pay("Sam", 50, day, iban=IBANS["Robin"])])) == 2
    )  # on another account
    assert len(rows([to_joint, pay("Joint", 50, day)])) == 1  # the bank doesn't say who sent it
    assert (
        len(rows([pay("Robin", -50, day), pay("Joint", 50, day)])) == 2
    )  # nothing says these belong together


def test_the_side_that_says_who_sent_it_goes_first() -> None:
    day = "2031-02-24"
    pairs = [pay("Joint", 50, day, shop="Wallet"), *move("Robin", "Joint", 50, day)]
    found = rows(pairs)
    assert {(r["from"], r["to"]) for r in found} == {("Robin", "Joint"), ("Wallet", "Joint")}


def test_small_moves_of_one_day_are_one_row() -> None:
    day, other = "2031-02-24", "2031-02-25"
    pairs = [
        *(p for amount in (2, 2, 4.99) for p in move("Sam", "Joint", amount, day)),
        *move("Sam", "Joint", 5, day),
        *move("Joint", "Sam", 3, day),  # the other way
        *move("Sam", "Joint", 1, other),
        *move("Robin", "Joint", 1, day),
    ]
    found = rows(pairs)
    assert sorted((r["date"], r["from"], r["to"], r["amount"], r["count"]) for r in found) == [
        (day, "Joint", "Sam", 3, 1),
        (day, "Robin", "Joint", 1, 1),
        (day, "Sam", "Joint", 5, 1),
        (day, "Sam", "Joint", 8.99, 3),
        (other, "Sam", "Joint", 1, 1),
    ]


def test_rounding_off_says_so_once() -> None:
    text = "Naar Oranje spaarrekening B12345678 Afronding Valutadatum: 24-02-2031"
    (found,) = rows(
        [pay("Sam", amount, "2031-02-24", "savings", text=text) for amount in (-0.4, -0.75, -0.1)]
    )
    assert (found["detail"], found["count"], found["amount"]) == ("Afronding", 3, 1.25)


def test_savings_and_other_own_accounts() -> None:
    day = "2031-02-24"
    pairs = [
        pay("Sam", 40, day, "savings", text="Savings account A5550123"),
        pay("Sam", -30, day, text="Savings account B5550123"),
        pay("Sam", -20, day, shop="Wallet"),
    ]
    assert {r["amount"]: (r["from"], r["to"], r["savings"]) for r in rows(pairs)} == {
        40: ("Savings A", "Sam", "out"),  # taken out
        30: ("Sam", "Savings B", None),  # not the savings that count
        20: ("Sam", "Wallet", None),
    }


@pytest.mark.parametrize(
    ("kind", "amount", "category", "flow"),
    [
        ("spend", -10, "overig", "out"),
        ("refund", 10, "winkelen", "out"),
        ("salary", 10, None, "in"),
        ("extra_income", 10, None, "in"),
        ("reimbursement", 10, "winkelen", "in"),
        ("own", -10, None, "moved"),
        ("savings", 10, None, "moved"),
        ("spend", -10, "sparen", "moved"),  # never spending, as in the table
        ("refund", 10, "sparen", "moved"),
        ("reimbursement", 10, "sparen", "moved"),
    ],
)
def test_every_payment_is_in_one_flow(
    kind: str, amount: float, category: str | None, flow: str
) -> None:
    pairs = [pay("Sam", amount, "2031-02-24", kind, category)]
    assert [name for name in ("in", "out", "moved") if rows(pairs, name)] == [flow]
    (found,) = rows(pairs, "all")
    assert found["flow"] == flow
    assert found["amount"] == (10 if flow == "moved" else amount)  # a refund stays positive
