"""Money health: each rule, the verdict and the advice."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

from custom_components.fibbers_bridge.finance import health as h
from custom_components.fibbers_bridge.finance.day_budget import Compared

FINE = h.Inputs(
    last_week=Compared(days=7, days_over=1, budget=140, spent=120),
    today_left=5,
    budget=20,
    per_day=20,
    until=date(2026, 12, 30),
    goal=8000,
    shortfall=0,
    needed_this_period=0,
    save_by=date(2026, 12, 31),
    next_payday_amount=500,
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
        {"level": "ok", "key": "last_week_under", "params": {"amount": 20, "days_compared": 7}},
        {"level": "ok", "key": "savings_on_track", "params": {}},
        {"level": "ok", "key": "fixed_costs_covered", "params": {"amount": 1480}},
    ]
    # Nothing to fix: keep to the day budget and save on payday.
    assert result["advice"] == [
        {"key": "max_per_day", "params": {"amount": 20, "date": "2026-12-30"}},
        {"key": "save_on_payday", "params": {"amount": 500, "date": "2027-01-25"}},
    ]


def test_overspending_last_week_and_today() -> None:
    a_bit = h.evaluate(replace(FINE, last_week=Compared(7, 3, 140, 160)))
    assert ("warn", "last_week_over") in keys(a_bit) and a_bit["verdict"] == "almost"
    assert a_bit["signals"][0]["params"] == {"amount": 20, "days": 3, "days_compared": 7}
    a_lot = h.evaluate(replace(FINE, last_week=Compared(7, 1, 140, 200)))
    assert ("bad", "last_week_over") in keys(a_lot) and a_lot["verdict"] == "attention"
    today = h.evaluate(replace(FINE, today_left=-12.5))
    assert today["signals"][1] == {"level": "warn", "key": "today_over", "params": {"amount": 12.5}}
    assert today["advice"][0]["key"] == "max_per_day"


def test_no_budget_kept_for_last_week_yet() -> None:
    result = h.evaluate(replace(FINE, last_week=Compared(0, 0, 0, 0)))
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
    no_goal = h.evaluate(replace(FINE, goal=None, shortfall=None, next_payday_amount=None))
    assert "savings_on_track" not in [k for _, k in keys(no_goal)]
    assert [a["key"] for a in no_goal["advice"]] == ["max_per_day"]


def test_what_this_period_still_saves_comes_before_the_payday_after_it() -> None:
    this_period = {"key": "save_this_period", "params": {"amount": 150, "date": "2026-12-31"}}
    payday = {"key": "save_on_payday", "params": {"amount": 500, "date": "2027-01-25"}}
    assert h.evaluate(replace(FINE, needed_this_period=150, shortfall=1000))["advice"] == [
        this_period,
        payday,
    ]
    on_track = h.evaluate(replace(FINE, needed_this_period=150))["advice"]
    assert [a["key"] for a in on_track] == ["save_this_period", "max_per_day"]
    crowded = replace(FINE, needed_this_period=150, shortfall=1000, today_left=-20, withdrawn=200)
    assert [a["key"] for a in h.evaluate(crowded)["advice"]] == [
        "save_this_period",
        "save_on_payday",
        "stop_savings_withdrawals",
    ]
    # The last period before the goal date: no payday after it to save on.
    last = replace(FINE, needed_this_period=150, next_payday_amount=0, shortfall=150)
    assert [a["key"] for a in h.evaluate(last)["advice"]] == ["save_this_period", "max_per_day"]


def test_fixed_costs_not_covered_come_first() -> None:
    result = h.evaluate(
        replace(
            FINE, fixed_short=480, shortfall=300, withdrawn=200, last_week=Compared(7, 1, 140, 180)
        )
    )
    assert result["verdict"] == "attention"
    assert {
        "level": "bad",
        "key": "fixed_costs_open",
        "params": {"amount": 1480, "count": 5},
    } in result["signals"]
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


def test_a_part_of_last_week_says_so() -> None:
    signal = h.last_week(replace(FINE, last_week=Compared(3, 0, 80, 55)))
    assert signal == {
        "level": "ok",
        "key": "last_week_under",
        "params": {"amount": 25, "days_compared": 3},
    }


def test_a_budget_far_below_usual_is_a_warning() -> None:
    result = h.evaluate(
        replace(FINE, below_usual=True, usual_per_day=100, lasts_until="2026-12-30")
    )
    assert result["verdict"] == "almost"
    assert result["signals"][-1] == {
        "level": "warn",
        "key": "budget_below_usual",
        "params": {"per_day": 20, "usual_per_day": 100, "date": "2026-12-30"},
    }
