"""Household savings: balance, months, pace to the goal, and withdrawals."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
import json
from pathlib import Path

import pytest

from custom_components.fibbers_bridge.finance import savings as sv
from custom_components.fibbers_bridge.finance.payday import (
    PaydayRule,
    next_payday_after,
    period_bounds,
    predicted_payday,
)
from custom_components.fibbers_bridge.finance.periods import Pace, pace as spending_pace

from . import household_data as data

FLOWS = sorted((date.fromisoformat(tx["d"]), tx["a"]) for tx in data.rows("uid-savings").values())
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
        {"month": "2026-09", "in": 300, "out": 0, "times_out": 0, "net": 300, "balance": 4300},
        {"month": "2026-10", "in": 300, "out": 0, "times_out": 0, "net": 300, "balance": 4600},
        {"month": "2026-11", "in": 300, "out": 0, "times_out": 0, "net": 300, "balance": 4900},
        {"month": "2026-12", "in": 300, "out": 200, "times_out": 1, "net": 100, "balance": 5000},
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
    assert (reached["needed_per_payday"], reached["shortfall"], reached["needed_this_period"]) == (
        0,
        0,
        0,
    )


@pytest.mark.parametrize("saved", [0.0, 200.0, 500.0, 900.0, -300.0])
@pytest.mark.parametrize("paydays_left", [0, 1, 5])
def test_this_period_and_the_paydays_after_it_add_up_to_what_is_missing(
    saved: float, paydays_left: int
) -> None:
    """Nothing, a part, all or more than this period's share saved, or money taken out."""
    start = date(2026, 12, 18)
    paydays = [date(2027, month, 25) for month in range(1, paydays_left + 1)]
    balance = 7000 + saved
    pace = sv.pace(
        sv.Goal(10_000, date(2027, 5, 25)), balance, [(start, saved)], paydays, start, data.TODAY
    )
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
    flows += [
        (date(2026, 11, 25), 1900.0),
        (date(2026, 12, 18), 2400.0),
        (date(2025, 3, 1), 2100.0),
    ]
    paydays = [date(2027, m, 25) for m in range(1, 6)]
    goal = sv.Goal(25000, date(2027, 5, 25))
    pace = sv.pace(goal, 12400, sorted(flows), paydays, date(2026, 12, 18), data.TODAY)
    assert pace["avg_per_payday"] == 1316.67
    assert (pace["paydays_left"], pace["needed_per_payday"]) == (5, 2500)
    assert (pace["projected_at_goal_date"], pace["shortfall"]) == (18983.35, 6016.65)
    _check(pace, 12400)
    _check(sv.pace(GOAL, 5000, FLOWS, PAYDAYS, date(2026, 12, 18), data.TODAY), 5000)


# --- where the spending ends ---------------------------------------------------------

# 1,000 to go in 100 days; without spending anything it would end 4,450 above the goal.
NOW = sv.Standing(sv.Goal(10_000, date(2027, 3, 30)), 9000, 0, paydays=3)
BASE = 14_450.0


def _outlook(per_day: float | None, usual: float | None = None, base: float = BASE) -> dict:
    return sv.outlook(base, NOW, 250, 100, per_day and Pace(1, per_day, "payday"), usual)


def test_the_most_a_day_can_cost() -> None:
    found = _outlook(60, usual=90)
    assert found == {
        "status": "almost",
        "max_per_day": 44,  # 44.50 rounded down
        "keep_to": {"per_day": 44, "projected": 10_050, "difference": 50},
        "pace": {"per_day": 60, "projected": 8450, "difference": -1550, "since": "payday"},
        "usual": {"per_day": 90, "projected": 5450, "difference": -4550},
        "plan": {"per_day": 44.5, "projected": 10_000, "difference": 0},
    }


def test_what_to_keep_to_is_the_lower_of_the_goal_and_today() -> None:
    examples = json.loads(
        (Path(__file__).parent / "data" / "plan_page.json").read_text(encoding="utf-8")
    )
    expected = examples["outlook"]
    now = sv.Standing(sv.Goal(12_000, date(2031, 9, 30)), 7450, 250, 7)

    def found(budget: float | None) -> dict:
        # 26,069 is what is left on the goal date when nothing more is spent.
        return sv.outlook(26_069, now, 350, 211, Pace(1, 92.8, "payday"), 90, budget)

    outlook = found(expected["todays_budget"])
    assert outlook["max_per_day"] == expected["max_per_day"]
    assert outlook["keep_to"] == expected["keep_to"]
    assert outlook["pace"] == {**expected["pace"], "since": "payday"}
    assert outlook["usual"] == expected["usual"]
    for case in examples["more_keep_to"]:
        assert found(case["todays_budget"])["keep_to"]["per_day"] == case["keep_to"]


@pytest.mark.parametrize(
    ("per_day", "usual", "status"),
    [
        (44, 90, "on_track"),
        (44.5, 90, "on_track"),  # exactly on the goal
        (45, 20, "almost"),
        (66, 20, "almost"),  # half more than 44
        (66.01, 20, "behind"),
        (None, 90, "behind"),
        (None, None, "on_track"),  # nothing known but the plan
    ],
)
def test_the_status_is_the_paces(per_day: float | None, usual: float | None, status: str) -> None:
    assert _outlook(per_day, usual)["status"] == status


@pytest.mark.parametrize("per_day", [0.01, 30, None])
def test_a_goal_out_of_reach_is_behind_whatever_is_spent(per_day: float | None) -> None:
    found = _outlook(per_day, base=9500)
    assert (found["status"], found["max_per_day"]) == ("behind", 0)
    assert found["plan"] == {"per_day": 0, "projected": 9500, "difference": -500}


def test_the_plan_can_end_above_the_goal() -> None:
    """Choosing to save more than is missing."""
    assert sv.outlook(BASE, NOW, 1500, 100, None, None)["plan"]["difference"] == 500
    # Without a payday left only this period saves.
    assert replace(NOW, paydays=0).planned(250) == 9250


def test_when_the_goal_is_reached_at_the_old_pace() -> None:
    first = date(2026, 12, 25)

    def reached(per_payday: float, now: sv.Standing = NOW) -> date | None:
        return sv.reached_on(now, per_payday, first, next_payday_after)

    assert reached(1000) == reached(1200) == first
    assert reached(300) == date(2027, 3, 25)  # the fourth one
    assert reached(999.99) == date(2027, 1, 25)
    assert reached(0) is reached(-50) is reached(0.01) is None
    assert reached(300, replace(NOW, balance=10_000)) is None


HABITS = json.loads((Path(__file__).parent / "data" / "savings_habits.json").read_text("utf-8"))
ON_THE_21ST = PaydayRule(day=21)


def _habits(
    case: dict, since: date | None = None, more: tuple[sv.Flow, ...] = (), first_deposit: int = 0
) -> dict | None:
    """The habits of a case, with a flow in each period from `first_deposit` on."""
    saved, today = case["saved"], date(2031, 3, 3)
    starts = [predicted_payday(2031, month, ON_THE_21ST) for month in range(3 - len(saved), 3)]
    flows = [
        (start + timedelta(days=5), float(amount))
        for start, amount in list(zip(starts, saved))[first_deposit:]
    ]
    return sv.habits(
        sv.Standing(sv.Goal(case["goal"], date(2031, 9, 30)), case["balance"], saved[-1], 7),
        case["needed_per_payday"],
        [*flows, *more],
        period_bounds(starts, today, 13),
        starts[0] if since is None else since,
        date(2031, 3, 21),
        lambda day: next_payday_after(day, ON_THE_21ST),
    )


def _case(name: str) -> dict:
    return next(case for case in HABITS["cases"] if case["name"] == name)


@pytest.mark.parametrize("case", HABITS["cases"], ids=lambda case: case["name"])
def test_the_habits_of_the_pay_periods(case: dict) -> None:
    found = _habits(case)
    if case["habits"] is None:
        assert found is None
        return
    assert found is not None
    periods = found.pop("periods")
    assert found == case["habits"]
    assert [period["saved"] for period in periods] == case["saved"][-9:]
    assert [period["partial"] for period in periods] == [False] * (len(periods) - 1) + [True]
    assert (periods[-1]["start"], periods[-1]["end"]) == ("2031-02-21", "2031-03-03")


def test_habits_start_with_the_first_deposit_and_the_known_history() -> None:
    filled = _case("filled")

    def starts(**more) -> list[str]:
        found = _habits(filled, **more)
        assert found is not None
        return [period["start"] for period in found["periods"]]

    everything = starts()
    assert len(everything) == 9
    # Nothing was put in before the third period, so the first two say nothing.
    assert starts(first_deposit=2) == everything[2:]
    # What was taken out before the first deposit doesn't start it.
    assert starts(first_deposit=2, more=((date(2030, 7, 1), -50.0),)) == everything[2:]
    # A period the history knows from its second day on isn't complete.
    second_day = date.fromisoformat(everything[1]) + timedelta(days=1)
    assert starts(since=second_day) == everything[2:]


def test_what_went_in_and_out_of_a_period_is_one_amount() -> None:
    found = _habits(_case("two_complete"), more=((date(2031, 1, 30), -500.0),))
    assert found is not None
    assert [period["saved"] for period in found["periods"]] == [400, 0, 0]
    assert found["per_payday"] == 200


def test_the_pace_is_the_last_periods_until_three_full_days() -> None:
    bounds = [(date(2026, 11, 25), date(2026, 12, 17)), (date(2026, 12, 18), data.TODAY)]
    spent = {date(2026, 11, 25) + timedelta(days=n): 40.0 for n in range(23)}
    spent |= {date(2026, 12, 18): 10.0, date(2026, 12, 19): 20.0, date(2026, 12, 20): 60.0}
    since = date(2026, 9, 1)

    def found(reported: date, known: date = since) -> tuple[float, str] | None:
        pace = spending_pace(spent, bounds, reported, known)
        return pace and (pace.per_day, pace.since)

    assert found(date(2026, 12, 17)) == found(date(2026, 12, 19)) == (40, "last_period")
    assert found(date(2026, 12, 20)) == (30, "payday")
    # A period known only in part says nothing.
    assert found(date(2026, 12, 19), known=date(2026, 11, 26)) is None
    assert spending_pace(spent, bounds[1:], date(2026, 12, 19), since) is None


def test_what_this_period_put_in_is_one_line() -> None:
    start = date(2026, 12, 18)

    def done(*flows: tuple[int, float]) -> list[dict]:
        moved = [(date(2026, 12, day), amount) for day, amount in flows]
        now = replace(NOW, saved=sum(amount for _, amount in flows))
        return [
            move
            for move in sv.moves(now, 0, start, [(date(2026, 12, 1), 900.0), *moved], [], start)
            if move["done"]
        ]

    row = {"date": "2026-12-19", "amount": 350, "done": True, "after": 9000, "taken_out": 0}
    assert done((18, 100), (19, 250)) == [row]
    assert done((18, 100), (19, 250), (20, -80), (21, -20)) == [{**row, "taken_out": 100}]
    # Everything taken out again still shows what was put in.
    assert done((19, 350), (20, -350)) == [{**row, "taken_out": 350}]
    # Only taken out: the net amount, as it was.
    assert done((19, -80), (20, -20)) == [{**row, "date": "2026-12-20", "amount": -100}]
    assert done() == []
