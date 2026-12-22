"""Household savings: balance, months, pace to the goal, and withdrawals."""

from __future__ import annotations

from datetime import date

import pytest

from custom_components.fibbers_bridge.finance import savings as sv

from . import household_data as data

FLOWS = sorted(
    (date.fromisoformat(tx["d"]), tx["a"]) for tx in data.rows("uid-savings").values()
)
GOAL = sv.Goal(8000, date(2027, 6, 25))
# Person A's paydays from the next one up to and including the goal date.
PAYDAYS = [date(2027, m, d) for m, d in ((1, 25), (2, 25), (3, 25), (4, 23), (5, 25), (6, 25))]


def test_balance_from_the_account_or_an_anchor() -> None:
    assert sv.balance(5000, FLOWS, None) == 5000
    # 4,600 at the end of October, then +300 in November and +300 − 200 in December.
    assert sv.balance(None, FLOWS, sv.Anchor(4600, date(2026, 10, 31))) == 5000
    assert sv.balance(None, FLOWS, None) is None


def test_months_end_on_the_balance_now() -> None:
    months = sv.months(FLOWS, 5000, data.TODAY)
    assert len(months) == 12 and months[0]["month"] == "2026-01"
    assert months[-4:] == [
        {"month": "2026-09", "in": 300, "out": 0, "net": 300, "balance": 4300},
        {"month": "2026-10", "in": 300, "out": 0, "net": 300, "balance": 4600},
        {"month": "2026-11", "in": 300, "out": 0, "net": 300, "balance": 4900},
        {"month": "2026-12", "in": 300, "out": 200, "net": 100, "balance": 5000},
    ]
    assert months[0]["balance"] == 4000
    assert sv.last_withdrawal(FLOWS) == date(2026, 12, 19)


def test_pace_to_the_goal() -> None:
    pace = sv.pace(GOAL, 5000, FLOWS, PAYDAYS, date(2026, 12, 18), data.TODAY)
    assert pace == {
        "goal": 8000,
        "goal_date": "2027-06-25",
        "progress_pct": 62.5,
        "needed_per_payday": 442.86,  # the 2,657.14 left after this period, over 6
        "paydays_left": 6,
        # The last six complete months saved 150 a month on average.
        "projected_at_goal_date": 5900,
        "shortfall": 2100,
        # 3,100 was left at this period's start, over 7 paydays; 100 saved since.
        "needed_this_period": 342.86,
        # Sep, Oct and Nov saved 300 each; Jun, Jul and Aug nothing.
        "avg_per_payday": 150,
    }
    assert sv.pace(None, 5000, FLOWS, PAYDAYS, date(2026, 12, 18), data.TODAY)["goal"] is None
    reached = sv.pace(sv.Goal(4000, GOAL.day), 5000, FLOWS, PAYDAYS, date(2026, 12, 18), data.TODAY)
    assert (reached["needed_per_payday"], reached["shortfall"], reached["needed_this_period"]) == (0, 0, 0)


@pytest.mark.parametrize("saved", [0.0, 200.0, 500.0, 900.0, -300.0])
@pytest.mark.parametrize("paydays_left", [0, 1, 5])
def test_this_period_and_the_paydays_after_it_add_up_to_what_is_missing(saved: float, paydays_left: int) -> None:
    """Nothing, a part, all or more than this period's share saved, or money taken out."""
    start = date(2026, 12, 18)
    paydays = [date(2027, month, 25) for month in range(1, paydays_left + 1)]
    balance = 7000 + saved
    pace = sv.pace(sv.Goal(10_000, date(2027, 5, 25)), balance, [(start, saved)], paydays, start, data.TODAY)
    planned = pace["needed_this_period"] + paydays_left * pace["needed_per_payday"]
    assert planned == pytest.approx(3000 - saved, abs=0.01 * max(1, paydays_left))
    if paydays_left == 5:  # 500 for this period and each payday
        assert pace["needed_this_period"] == max(0, 500 - saved)


def test_withdrawals_and_what_they_were_probably_for() -> None:
    spending = [
        (date(2026, 12, 19), 95.0, "Supermarket"),
        (date(2026, 12, 20), 180.0, "Electronics Shop"),
        (date(2026, 12, 23), 500.0, "Too late"),
    ]
    assert sv.withdrawals(FLOWS, spending, date(2026, 12, 1)) == [
        {
            "date": "2026-12-19",
            "amount": 200,
            "probably_for": {"name": "Electronics Shop", "amount": 180, "date": "2026-12-20"},
        }
    ]
    assert sv.withdrawals(FLOWS, [], date(2026, 12, 1))[0]["probably_for"] is None
    assert sv.withdrawals(FLOWS, spending, date(2026, 12, 20)) == []


def test_totals() -> None:
    assert sv.totals(FLOWS, data.TODAY) == {
        "total_in": 1200,
        "total_out": 200,
        "withdrawn_this_month": 200,
        "first_deposit_date": "2026-09-25",
    }
    assert sv.totals([], data.TODAY)["first_deposit_date"] is None


def _check(pace: dict, balance: float) -> None:
    n = pace["paydays_left"]
    assert round(balance + n * pace["avg_per_payday"], 2) == pace["projected_at_goal_date"]
    assert round(pace["goal"] - pace["projected_at_goal_date"], 2) == pace["shortfall"]
    assert pace["needed_this_period"] + n * pace["needed_per_payday"] == pytest.approx(
        pace["goal"] - balance, abs=0.01 * n
    )


def test_the_projection_adds_the_average_once_per_payday() -> None:
    # Jun to Oct 1,200 each and Nov 1,900: 7,900 over six months; December doesn't count.
    flows = [(date(2026, m, 25), 1200.0) for m in range(6, 11)]
    flows += [(date(2026, 11, 25), 1900.0), (date(2026, 12, 18), 2400.0), (date(2025, 3, 1), 2100.0)]
    paydays = [date(2027, m, 25) for m in range(1, 6)]
    goal = sv.Goal(25000, date(2027, 5, 25))
    pace = sv.pace(goal, 12400, sorted(flows), paydays, date(2026, 12, 18), data.TODAY)
    assert pace["avg_per_payday"] == 1316.67
    assert (pace["paydays_left"], pace["needed_per_payday"]) == (5, 2500)
    assert (pace["projected_at_goal_date"], pace["shortfall"]) == (18983.35, 6016.65)
    _check(pace, 12400)
    _check(sv.pace(GOAL, 5000, FLOWS, PAYDAYS, date(2026, 12, 18), data.TODAY), 5000)
