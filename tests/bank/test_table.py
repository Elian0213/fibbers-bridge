"""The spending table: zero-filled columns, the usual month, flags and what is left."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
import random

import pytest

from custom_components.fibbers_bridge.finance import table as t
from custom_components.fibbers_bridge.finance.classify import Classified, classify
from custom_components.fibbers_bridge.finance.rules import default_rules


def spend(
    key: str, day: str, amount: float, category: str, kind: str = "spend"
) -> tuple[str, Classified]:
    return (
        "acc",
        Classified(key, {"d": day, "a": -amount, "shop": "Example Shop"}, kind, category),
    )


TODAY = date(2026, 12, 20)


def usual_from(pairs, since: str, flows=(), **kwargs) -> t.Usual | None:
    """The usual month of `pairs`, known from `since`."""
    return t.usual(pairs, t.month_columns(TODAY, 13), flows, date.fromisoformat(since), **kwargs)


def test_months_are_zero_filled_and_the_running_one_is_partial() -> None:
    columns = t.month_columns(date(2026, 12, 20), 4)
    assert [(c.key, c.partial) for c in columns] == [
        ("2026-09", False),
        ("2026-10", False),
        ("2026-11", False),
        ("2026-12", True),
    ]
    assert columns[-1].end == date(2026, 12, 20) and columns[1].end == date(2026, 10, 31)
    pairs = [
        spend("a", "2026-09-05", 100, "boodschappen"),
        spend("b", "2026-10-05", 100, "boodschappen"),
        spend("c", "2026-11-05", 160, "boodschappen"),
        spend("d", "2026-12-05", 400, "boodschappen"),
        spend("e", "2026-10-07", 10, "hobby"),
        spend("f", "2026-10-08", -4, "hobby", "refund"),  # 4 back
        spend("x", "2026-08-30", 999, "hobby"),  # before the table
    ]
    flows = [(date(2026, 10, 25), 300.0), (date(2026, 11, 3), -50.0)]
    usual = usual_from(pairs, "2026-09-01", flows)
    result = t.spending_table(pairs, columns, ["boodschappen", "hobby", "overig"], flows, usual)
    rows = {r["category"]: r for r in result["rows"]}
    groceries = rows["boodschappen"]
    assert groceries["values"] == [100, 100, 160, 400]
    assert groceries["total"] == 360 and groceries["average"] == 120  # complete months only
    assert groceries["total_with_partial"] == 760
    # 160 is 40 over the usual 120: more than 25% and more than 10.
    assert groceries["flags"] == ["normal", "normal", "above", None]
    assert rows["hobby"]["values"] == [0, -4 + 10, 0, 0]
    assert rows["overig"]["values"] == [0, 0, 0, 0]
    assert result["total"]["values"] == [100, 106, 160, 400]
    savings = result["savings"]
    assert savings["in"] == [0, 300, 0, 0] and savings["out"] == [0, 0, 50, 0]
    assert savings["values"] == [0, 300, -50, 0]


def test_a_small_difference_is_normal_and_due_months_move_a_bill() -> None:
    columns = t.month_columns(date(2026, 12, 20), 3)
    pairs = [
        spend("rent-oct", "2026-09-30", 10, "wonen"),
        spend("rent-nov", "2026-11-01", 10, "wonen"),
        spend("small", "2026-11-03", 3, "hobby"),
    ]
    paid = t.spending_table(pairs, columns, ["wonen", "hobby"], [])
    assert paid["rows"][0]["average"] is None and paid["rows"][0]["flags"] == [None] * 3
    assert {r["category"]: r["values"] for r in paid["rows"]}["wonen"] == [0, 10, 0]
    months = {"rent-oct": "2026-10"}
    usual = usual_from(pairs, "2026-10-01", due_months=months)
    due = t.spending_table(pairs, columns, ["wonen", "hobby"], [], usual, due_months=months)
    rows = {r["category"]: r for r in due["rows"]}
    assert rows["wonen"]["values"] == [10, 10, 0]
    # 3 against the usual 1.50 is more, but less than 10 away: normal.
    assert rows["hobby"]["flags"] == ["normal", "normal", None]


def test_period_columns() -> None:
    bounds = [
        (date(2026, 10, 23), date(2026, 11, 24)),
        (date(2026, 11, 25), date(2026, 12, 17)),
        (date(2026, 12, 18), date(2026, 12, 20)),
    ]
    columns = t.period_columns(bounds, 2)
    assert [(c.key, c.partial) for c in columns] == [("2026-11-25", False), ("2026-12-18", True)]
    pairs = [spend("a", "2026-11-26", 10, "hobby"), spend("b", "2026-12-19", 5, "hobby")]
    result = t.spending_table(
        pairs,
        columns,
        ["hobby"],
        [],
        t.usual(pairs, t.period_columns(bounds, 13), [], date(2026, 11, 1)),
    )
    # The period from before the first payment doesn't count.
    assert (result["rows"][0]["values"], result["rows"][0]["average"]) == ([10, 5], 10)


def test_usual_is_the_same_whatever_columns_are_asked() -> None:
    hobby = (10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 110, 180)  # December 2025 to November
    months = t.month_columns(TODAY, 13)
    pairs = [spend(c.key, f"{c.key}-05", amount, "hobby") for c, amount in zip(months, hobby)]
    pairs.append(spend("before", "2025-11-05", 900, "hobby"))
    usual = usual_from(pairs, "2025-11-05")
    for count in (1, 3, 6, 13):
        table = t.spending_table(pairs, months[-count:], ["hobby"], [], usual)
        assert table["rows"][0]["average"] == table["total"]["average"] == 70, count
        # November is above a usual month in every one of them, December isn't over yet.
        assert table["rows"][0]["flags"][-2:] == ["above", None][-count:]


def test_a_month_before_the_first_payment_is_not_below_usual() -> None:
    pairs = [spend("a", "2026-10-05", 100, "hobby"), spend("b", "2026-11-05", 100, "hobby")]
    row = t.spending_table(
        pairs, t.month_columns(TODAY, 4), ["hobby"], [], usual_from(pairs, "2026-10-01")
    )["rows"][0]
    assert (row["average"], row["flags"]) == (100, [None, "normal", "normal", None])


def test_a_bill_counts_in_the_month_it_was_for_also_after_that_month() -> None:
    pairs = [
        spend("oct", "2026-09-30", 100, "wonen"),
        spend("nov", "2026-11-01", 100, "wonen"),
        spend("nov-late", "2026-12-01", 50, "wonen"),
    ]
    due = {"oct": "2026-10", "nov": "2026-11", "nov-late": "2026-11"}
    usual = usual_from(pairs, "2026-10-01", due_months=due)
    assert usual is not None and usual.categories == {"wonen": 125}


def test_the_monthly_total_has_its_own_threshold() -> None:
    columns = t.month_columns(date(2026, 12, 20), 5)
    pairs = [
        spend(f"{month}{category}", f"2026-{month:02d}-05", amount, category)
        for month, hobby in ((8, 100), (9, 100), (10, 100), (11, 170))
        for category, amount in (("hobby", hobby), ("wonen", 300))
    ]
    usual = usual_from(pairs, "2026-08-01")
    table = t.spending_table(pairs, columns, ["hobby", "wonen"], [], usual, pct=100, total_pct=10)
    # 470 in November against 417.50: 12.6% more. The hobby row keeps its own threshold.
    assert table["total"]["flags"] == ["normal", "normal", "normal", "above", None]
    assert table["rows"][0]["flags"] == ["normal", "normal", "normal", "normal", None]
    assert table["threshold"] == {"pct": 100, "min": 10, "total_pct": 10}
    assert (
        t.spending_table(pairs, columns, ["hobby", "wonen"], [], usual, total_pct=15)["total"][
            "flags"
        ][3]
        == "normal"
    )


def test_income_per_month() -> None:
    columns = t.month_columns(date(2026, 12, 20), 3)
    pairs = [
        (
            "acc",
            Classified("s1", {"d": "2026-10-24", "a": 2000, "shop": "Employer"}, "salary", None),
        ),
        (
            "acc",
            Classified("s2", {"d": "2026-11-24", "a": 2000, "shop": "Employer"}, "salary", None),
        ),
        (
            "acc",
            Classified(
                "x1", {"d": "2026-11-10", "a": 150, "shop": "Someone"}, "extra_income", None
            ),
        ),
        ("acc", Classified("own", {"d": "2026-11-12", "a": 500, "shop": "Own"}, "own", None)),
    ]
    income = t.spending_table(pairs, columns, ["hobby"], [])["income"]
    assert income["values"] == [2000, 2150, 0]
    assert income["flags"][-1] is None  # the running month


def test_this_month_against_the_same_days_of_the_months_before() -> None:
    pairs = [
        spend("a", "2026-10-02", 100, "hobby"),
        spend("b", "2026-10-25", 900, "hobby"),  # later in the month than today
        spend("c", "2026-11-20", 50, "hobby"),
        spend("d", "2026-12-20", 160, "hobby"),
        spend("rent", "2026-12-01", 500, "wonen"),
        spend("new", "2026-12-03", 60, "kleding"),
    ]
    months = t.month_columns(TODAY, 13)
    found = t.so_far(pairs, months, date(2026, 10, 1), {"rent"})
    assert found == {"hobby": (160, 75), "kleding": (60, 0)}
    assert t.so_far(pairs, months, None, set()) == {}


# --- what is left --------------------------------------------------------------------

SAM, ROBIN, JOINT, SAVINGS, ELSEWHERE, FRIEND = (f"NL00TEST00000000{n}0" for n in range(1, 7))
CURRENT = (SAM, ROBIN, JOINT)
# (the account, or None for a current one; the sign of the amount; with whom)
PAYMENTS = (
    (None, -1, "Elsewhere", ELSEWHERE),
    (None, 1, "Elsewhere", ELSEWHERE),
    (None, -1, "Jumbo", None),
    (None, 1, "Jumbo", None),  # money back
    (None, 1, "Friend via Tikkie", FRIEND),
    (None, -1, "Example Shop", None),
    (None, 1, "Employer A", None),
    (None, 1, "Someone", None),
    (SAVINGS, 1, "Interest", None),
    (SAVINGS, -1, "Example Shop", None),
)


def _some_payments(seed: int) -> dict[str, list[dict]]:
    """Half a year on three current accounts and a savings account, every kind of
    payment there is. A transfer can arrive a day after it left, and most payments are
    booked up to three days after they were made."""
    rnd = random.Random(seed)
    booked: dict[str, list[dict]] = defaultdict(list)

    def book(account: str, day: date, amount: float, shop: str, iban: str | None = None) -> None:
        later = min(day + timedelta(days=rnd.randrange(4)), TODAY)
        payment = {
            "d": later.isoformat(),
            "made": day.isoformat(),
            "a": round(amount, 2),
            "shop": shop,
            "text": "",
            "iban": iban,
        }
        booked[account].append(payment)

    def move(source: str, target: str, day: date, amount: float) -> None:
        book(source, day, -amount, "Household", target)
        book(target, day + timedelta(days=rnd.choice((0, 0, 1))), amount, "Household", source)

    for _ in range(300):
        day = date(2026, 6, 25) + timedelta(days=rnd.randrange(175))
        amount = rnd.randrange(1, 50_000) / 100
        account, other = rnd.sample(CURRENT, 2)
        if rnd.random() < 0.4:
            move(
                *rnd.choice(((account, other), (account, SAVINGS), (SAVINGS, account))), day, amount
            )
        else:
            who, sign, shop, iban = rnd.choice(PAYMENTS)
            book(who or account, day, sign * amount, shop, iban)
    return booked


@pytest.mark.parametrize("seed", range(20))
def test_left_is_the_change_of_the_current_accounts(seed: int) -> None:
    """The total at an edge is what was there with every payment made by then taken off,
    booked or not: the booked balance less what the bank still had to book."""
    booked = _some_payments(seed)
    pairs = [
        (account, item)
        for account in CURRENT
        for item in classify(
            {f"{account}{n}": tx for n, tx in enumerate(booked[account])},
            rules=default_rules(),
            own_ibans={*CURRENT, SAVINGS, ELSEWHERE},
            salary_keywords=["employer a"],
            savings_ibans=frozenset({SAVINGS}),
        )
    ]
    assert {item.kind for _, item in pairs} == {
        "spend", "refund", "reimbursement", "own", "savings", "salary", "extra_income",
    }  # fmt: skip
    for count in (1, 2, 5):
        columns = t.month_columns(TODAY, count)
        result = t.spending_table(
            pairs, columns, [], [], due_months={pairs[0][1].key: columns[0].key}
        )
        left = result["left"]
        first = columns[0].start.isoformat()
        payments = [tx for account in CURRENT for tx in booked[account]]
        balance = sum(tx["a"] for tx in payments if tx["d"] < first)
        still_to_book = sum(tx["a"] for tx in payments if tx["made"] < first <= tx["d"])
        change = sum(tx["a"] for tx in payments) - (balance + still_to_book)
        assert round(sum(left["values"]), 2) == round(change, 2)
        assert [round(sum(parts), 2) for parts in zip(*left["lines"].values())] == left["values"]
        assert result["other_pots"]["values"] == [-v for v in left["lines"]["other_pots"]]
        assert result["reimbursed"]["values"] == left["lines"]["reimbursed"]


def test_what_left_is_made_of() -> None:
    kinds = {
        "salary": 1000,
        "reimbursement": 20,
        "spend": -300,
        "refund": 30,
        "savings": -200,
        "own": -50,
    }
    pairs = [
        ("acc", Classified(kind, {"d": "2026-12-02", "a": amount, "shop": ""}, kind, "hobby"))
        for kind, amount in kinds.items()
    ]
    # Put aside with a category for saving: no spending, but it left the account.
    pairs.append(spend("pot", "2026-12-03", 10, "sparen"))
    result = t.spending_table(pairs, t.month_columns(TODAY, 1), ["hobby"], [])
    assert result["left"] == {
        "values": [490],
        "lines": {
            "income": [1000],
            "reimbursed": [20],
            "spent": [-270],
            "savings": [-200],
            "other_pots": [-60],
        },
    }
    assert (result["total"]["values"], result["reimbursed"], result["other_pots"]) == (
        [270],
        {"values": [20]},
        {"values": [60]},
    )


def test_savings_after_goes_back_from_the_balance() -> None:
    columns = t.month_columns(TODAY, 4)
    flows = [(date(2026, 10, 5), 300.0), (date(2026, 11, 3), -200.1), (date(2026, 12, 1), 50.05)]
    known = t.spending_table([], columns, [], flows, balance=1000.0)["savings"]
    assert known["values"] == [0, 300, -200.1, 50.05]
    assert known["after"] == [850.05, 1150.05, 949.95, 1000]
    assert t.spending_table([], columns, [], flows)["savings"]["after"] == [None] * 4


def test_came_in_is_the_income_and_what_was_paid_back() -> None:
    columns = t.month_columns(TODAY, 3)
    pairs = [
        spend("a", "2026-10-05", -100, "", "salary"),
        spend("b", "2026-11-05", -100, "", "extra_income"),
        spend("c", "2026-11-06", -50, "hobby", "reimbursement"),
        spend(
            "d", "2026-11-07", -7, "sparen", "reimbursement"
        ),  # from the savings, so it didn't come in
        spend("e", "2026-11-08", -9, "hobby", "refund"),
    ]
    found = t.spending_table(pairs, columns, ["hobby"], [], usual_from(pairs, "2026-10-01"))
    assert found["came_in"]["values"] == [100, 150, 0]
    assert found["came_in"]["average"] == 125
    assert found["income"]["values"] == [100, 100, 0]


def test_the_order_of_the_payments_changes_no_average() -> None:
    rnd = random.Random(1)
    for _ in range(40):
        cents = [rnd.randrange(1, 90_000) for _ in range(60)]
        cents.append((4 - sum(cents)) % 8)  # half a cent in each of the eight months
        pairs = [
            spend(f"k{n}", f"2026-{4 + n % 8:02d}-05", c / 100, rnd.choice(("wonen", "hobby")))
            for n, c in enumerate(cents)
        ]
        found = set()
        for _ in range(40):
            rnd.shuffle(pairs)
            usual = usual_from(pairs, "2026-04-01")
            assert usual is not None
            found.add((usual.total, *sorted(usual.categories.items())))
        assert len(found) == 1
