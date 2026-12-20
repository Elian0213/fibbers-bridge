"""Household savings: balance, months, pace to the goal, and withdrawals."""

from __future__ import annotations

from datetime import date

from custom_components.fibbers_bridge import savings as sv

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
        "needed_per_payday": 500,
        "paydays_left": 6,
        # The last six complete months saved 150 a month on average.
        "projected_at_goal_date": 5900,
        "shortfall": 2100,
        # 3,100 was left at this period's start, over 7 paydays; 100 saved since.
        "needed_this_period": 342.86,
    }
    assert sv.pace(None, 5000, FLOWS, PAYDAYS, date(2026, 12, 18), data.TODAY)["goal"] is None
    reached = sv.pace(sv.Goal(4000, GOAL.day), 5000, FLOWS, PAYDAYS, date(2026, 12, 18), data.TODAY)
    assert (reached["needed_per_payday"], reached["shortfall"], reached["needed_this_period"]) == (0, 0, 0)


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
