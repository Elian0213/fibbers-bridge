"""The spending table: zero-filled columns, averages over complete ones, flags."""

from __future__ import annotations

from datetime import date

from custom_components.fibbers_bridge.bank.logic import table as t
from custom_components.fibbers_bridge.bank.logic.classify import Classified


def spend(key: str, day: str, amount: float, category: str, kind: str = "spend") -> tuple[str, Classified]:
    return ("acc", Classified(key, {"d": day, "a": -amount, "shop": "Example Shop"}, kind, category))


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
    result = t.spending_table(pairs, columns, ["boodschappen", "hobby", "overig"], flows)
    rows = {r["category"]: r for r in result["rows"]}
    groceries = rows["boodschappen"]
    assert groceries["values"] == [100, 100, 160, 400]
    assert groceries["total"] == 360 and groceries["average"] == 120  # complete months only
    assert groceries["total_with_partial"] == 760
    # 160 is 40 over an average of 120: more than 25% and more than 10.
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
    assert {r["category"]: r["values"] for r in paid["rows"]}["wonen"] == [0, 10, 0]
    due = t.spending_table(pairs, columns, ["wonen", "hobby"], [], due_months={"rent-oct": "2026-10"})
    rows = {r["category"]: r for r in due["rows"]}
    assert rows["wonen"]["values"] == [10, 10, 0]
    # 3 against an average of 1.5 is double, but less than 10 away: normal.
    assert rows["hobby"]["flags"] == ["normal", "normal", None]


def test_period_columns() -> None:
    bounds = [(date(2026, 10, 23), date(2026, 11, 24)), (date(2026, 11, 25), date(2026, 12, 17)), (date(2026, 12, 18), date(2026, 12, 20))]
    columns = t.period_columns(bounds, 2)
    assert [(c.key, c.partial) for c in columns] == [("2026-11-25", False), ("2026-12-18", True)]
    pairs = [spend("a", "2026-11-26", 10, "hobby"), spend("b", "2026-12-19", 5, "hobby")]
    result = t.spending_table(pairs, columns, ["hobby"], [], by_month=False)
    assert result["rows"][0]["values"] == [10, 5]
