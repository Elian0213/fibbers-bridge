"""Money health: each rule, the verdict and the advice."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

from custom_components.fibbers_bridge.finance import health as h

FINE = h.Inputs(
    last_week_spent=120,
    last_week_budget=140,
    last_week_days_over=1,
    today_left=5,
    per_day=20,
    until=date(2026, 12, 30),
    goal=8000,
    shortfall=0,
    needed_per_payday=500,
    next_payday=date(2027, 1, 25),
    fixed_open=1480,
    fixed_open_count=5,
    fixed_short=0,
    withdrawn=0,
)


def keys(result: dict) -> list[tuple[str, str]]:
    return [(s["level"], s["key"]) for s in result["signals"]]


def test_all_good() -> None:
    result = h.evaluate(FINE)
    assert result["verdict"] == "good"
    assert result["signals"] == [
        {"level": "ok", "key": "last_week_under", "params": {"amount": 20}},
        {"level": "ok", "key": "savings_on_track", "params": {}},
        {"level": "ok", "key": "fixed_costs_covered", "params": {"amount": 1480}},
    ]
    # Nothing to fix: keep to the day budget and save on payday.
    assert result["advice"] == [
        {"key": "max_per_day", "params": {"amount": 20, "date": "2026-12-30"}},
        {"key": "save_on_payday", "params": {"amount": 500, "date": "2027-01-25"}},
    ]


def test_overspending_last_week_and_today() -> None:
    a_bit = h.evaluate(replace(FINE, last_week_spent=160, last_week_days_over=3))
    assert ("warn", "last_week_over") in keys(a_bit) and a_bit["verdict"] == "almost"
    assert a_bit["signals"][0]["params"] == {"amount": 20, "days": 3}
    a_lot = h.evaluate(replace(FINE, last_week_spent=200))
    assert ("bad", "last_week_over") in keys(a_lot) and a_lot["verdict"] == "attention"
    today = h.evaluate(replace(FINE, today_left=-12.5))
    assert today["signals"][1] == {"level": "warn", "key": "today_over", "params": {"amount": 12.5}}
    assert today["advice"][0]["key"] == "max_per_day"


def test_no_budget_kept_for_last_week_yet() -> None:
    result = h.evaluate(replace(FINE, last_week_budget=None))
    assert "last_week_under" not in [k for _, k in keys(result)]


def test_savings_behind() -> None:
    behind = h.evaluate(replace(FINE, shortfall=1000))
    assert ("warn", "savings_behind") in keys(behind)
    far = h.evaluate(replace(FINE, shortfall=2100))
    assert ("bad", "savings_behind") in keys(far)
    assert far["advice"][0] == {
        "key": "save_on_payday",
        "params": {"amount": 500, "date": "2027-01-25"},
    }
    no_goal = h.evaluate(replace(FINE, goal=None, shortfall=None, needed_per_payday=None))
    assert "savings_on_track" not in [k for _, k in keys(no_goal)]
    assert [a["key"] for a in no_goal["advice"]] == ["max_per_day"]


def test_fixed_costs_not_covered_come_first() -> None:
    result = h.evaluate(
        replace(FINE, fixed_short=480, shortfall=300, withdrawn=200, last_week_spent=180)
    )
    assert result["verdict"] == "attention"
    assert {"level": "bad", "key": "fixed_costs_open", "params": {"amount": 1480, "count": 5}} in result["signals"]
    # The largest amount at stake first, three at most.
    assert result["advice"] == [
        {"key": "cover_fixed_costs", "params": {"amount": 480, "to_keep": 1480}},
        {"key": "save_on_payday", "params": {"amount": 500, "date": "2027-01-25"}},
        {"key": "stop_savings_withdrawals", "params": {"amount": 200}},
    ]


def test_late_income() -> None:
    late = h.evaluate(replace(FINE, late=[h.Late("Person B", 2)]))
    assert late["signals"][-1] == {
        "level": "warn",
        "key": "income_late",
        "params": {"person": "Person B", "days": 2},
    }
    assert h.evaluate(replace(FINE, late=[h.Late("Person B", 9)]))["verdict"] == "attention"


def test_spending_on_days_without_money_isnt_over_budget() -> None:
    """The week's budget covers four days; what was spent on the three days
    without money doesn't count against it."""
    i = replace(FINE, last_week_spent=90, last_week_budget=80, last_week_spent_budgeted=55, last_week_days_over=1)
    assert h.last_week(i) == {"level": "ok", "key": "last_week_under", "params": {"amount": 25}}
    nothing = replace(FINE, last_week_spent=40, last_week_budget=0, last_week_spent_budgeted=0)
    assert h.last_week(nothing) is None
