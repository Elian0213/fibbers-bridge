"""Wallets, the savings goal and the period history (made-up numbers)."""

from __future__ import annotations

from datetime import date

import pytest

from custom_components.fibbers_bridge import goal as g
from custom_components.fibbers_bridge.banklogic import Classified
from custom_components.fibbers_bridge.payday import Period

FLEX = {"boodschappen", "eten_buiten", "winkelen", "overig"}
FIXED = {"wonen", "vaste_lasten"}
PERIOD = Period(date(2026, 12, 18), date(2027, 1, 25))
GOAL = g.Goal(20_000, date(2027, 5, 25))
INPUTS = g.GoalInputs(balance=10_000, saved_this_period=1_500, income=4_000, fixed=1_000)
TODAY = date(2026, 12, 20)  # a Sunday, day 3 of the period
SPENT = {date(2026, 12, 18): 50.0, date(2026, 12, 19): 30.0, TODAY: 100.0}


def item(day: str, amount: float, kind: str = "spend", category: str | None = "boodschappen",
         shop: str = "Winkel") -> Classified:
    return Classified(f"k{day}{amount}{shop}", {"d": day, "a": amount, "shop": shop}, kind, category)


def test_goal_room_counts_a_payday_on_the_goal_date() -> None:
    budget, counts = g.goal_budget(GOAL, PERIOD, INPUTS)
    # 5 paydays (25 Jan … 25 May) + this period = 6 incomes; the 25 May period
    # starts on the goal date, so 5 periods of fixed costs.
    assert counts == {"paydays": 5, "incomes": 6, "fixed_periods": 5}
    assert budget.room == 8_500 + 6 * 4_000 - 5 * 1_000 - 20_000 == 7_500
    assert (budget.start, budget.horizon) == (PERIOD.start, GOAL.date)


def test_overspend_spreads_over_the_days_left() -> None:
    budget, _ = g.goal_budget(GOAL, PERIOD, INPUTS)
    today = g.wallet_today(budget, TODAY, SPENT)
    assert today["days_left"] == 156
    assert today["daily_budget"] == pytest.approx((7_500 - 80) / 156, abs=0.01) == 47.56
    assert today["spent_today"] == 100
    assert today["wallet"] == pytest.approx(47.56 - 100, abs=0.01)
    assert today["daily_budget_tomorrow"] == pytest.approx((7_500 - 180) / 155, abs=0.01)
    assert today["daily_budget_tomorrow"] < today["daily_budget"]


def test_week_is_clipped_at_the_period_start() -> None:
    budget, _ = g.goal_budget(GOAL, PERIOD, INPUTS)
    week = g.wallet_week(budget, TODAY, SPENT)
    assert (week["week_start"], week["week_end"]) == ("2026-12-18", "2026-12-20")
    assert week["week_budget"] == pytest.approx(7_500 * 3 / 158, abs=0.01)
    assert week["spent_week"] == 180
    assert week["next_week_budget"] == pytest.approx((7_500 - 180) / 155 * 7, abs=0.01)
    assert "per_day" not in week


def test_week_is_clipped_at_the_horizon_in_plan_mode() -> None:
    budget = g.Budget(900, date(2027, 1, 1), date(2027, 1, 21))
    week = g.wallet_week(budget, date(2027, 1, 19), {})
    assert (week["week_start"], week["week_end"]) == ("2027-01-18", "2027-01-20")
    assert week["week_budget"] == pytest.approx(900 * 3 / 3)
    assert week["next_week_budget"] is None


def test_goal_summary_and_what_if_base() -> None:
    budget, counts = g.goal_budget(GOAL, PERIOD, INPUTS)
    summary = g.goal_summary(GOAL, budget, counts, INPUTS, TODAY, SPENT, avg_per_day=55.0)
    assert summary["progress_pct"] == 50.0
    assert summary["needed_per_payday"] == 2_000
    assert summary["pace_per_day"] == 60
    assert summary["base_at_goal"] == 27_420
    assert summary["projected_at_current_pace"] == 27_420 - 60 * 156
    assert summary["difference"] == -1_940
    assert summary["avg_per_day_6p"] == 55.0
    # Spending exactly the daily budget from today lands on the goal.
    per_day = (budget.room - 80) / 156
    assert summary["base_at_goal"] - per_day * summary["days_left"] == pytest.approx(20_000)


def test_periods_table_shares_and_averages() -> None:
    classified = [
        item("2026-10-23", 3_000, "salary", None),
        item("2026-10-24", -900, category="wonen"),
        item("2026-10-30", -310),
        item("2026-11-02", -90, category="eten_buiten"),
        item("2026-11-03", 20, "refund"),
        item("2026-11-25", 3_100, "salary", None),
        item("2026-11-26", -45, category="sparen"),
        item("2026-11-27", -200),
        item("2026-11-28", -500, "savings", None),
        item("2026-12-18", 3_200, "salary", None),
        item("2026-12-19", -60, category="winkelen"),
    ]
    bounds = [
        (date(2026, 10, 23), date(2026, 11, 24)),
        (date(2026, 11, 25), date(2026, 12, 17)),
        (date(2026, 12, 18), date(2026, 12, 20)),
    ]
    flows = [(date(2026, 11, 28), 500.0)]
    rows = g.periods_table(classified, bounds, lambda i: i.category in FIXED, flows)
    first = rows[0]
    assert first["days"] == 33 and first["income"] == 3_000 and first["fixed"] == 900
    assert first["variable"] == 310 + 90 - 20
    assert first["categories"] == {"wonen": 900, "boodschappen": 290, "eten_buiten": 90}
    # The old `sparen` rule category is never spending.
    assert rows[1]["variable"] == 200 and "sparen" not in rows[1]["categories"]
    assert rows[1]["savings_net"] == 500
    assert g.average_income(rows) == 3_050
    assert g.average_per_day(rows) == pytest.approx((380 + 200) / (33 + 23))


def test_what_if() -> None:
    budget, counts = g.goal_budget(GOAL, PERIOD, INPUTS)
    summary = g.goal_summary(GOAL, budget, counts, INPUTS, TODAY, SPENT, avg_per_day=None)
    assert summary["balance"] == 10_000
    exact = (budget.room - 80) / 156
    rows = g.what_if(summary, [exact, 30, 60])
    assert rows[0]["difference"] == pytest.approx(0, abs=0.01)
    assert rows[1] == {"per_day": 30, "projected": 27_420 - 30 * 156, "difference": 2_740}
    assert rows[2]["difference"] == summary["difference"]  # 60 is the current pace


@pytest.mark.parametrize(
    ("today", "days_left"),
    [(date(2027, 5, 23), 2), (date(2027, 5, 24), 1), (date(2027, 5, 25), 0), (date(2027, 6, 1), 0)],
)
def test_days_left_agree_up_to_and_after_the_goal_date(today: date, days_left: int) -> None:
    budget, counts = g.goal_budget(GOAL, PERIOD, INPUTS)
    wallet = g.wallet_today(budget, today, SPENT)
    summary = g.goal_summary(GOAL, budget, counts, INPUTS, today, SPENT, avg_per_day=None)
    assert wallet["days_left"] == summary["days_left"] == budget.days_left(today) == days_left


def test_last_day_before_the_goal_date() -> None:
    budget = g.Budget(1_000, date(2027, 5, 1), date(2027, 5, 25))
    spent = {date(2027, 5, 10): 900.0, date(2027, 5, 24): 30.0}
    today = g.wallet_today(budget, date(2027, 5, 24), spent)
    # The whole rest is today's; nothing is left for a tomorrow inside the horizon.
    assert today["daily_budget"] == 100
    assert today["wallet"] == 70
    assert today["daily_budget_tomorrow"] == 0


def test_on_and_after_the_goal_date_nothing_is_left_to_spread() -> None:
    budget = g.Budget(1_000, date(2027, 5, 1), date(2027, 5, 25))
    spent = {date(2027, 5, 10): 900.0, date(2027, 5, 25): 20.0}
    for day in (date(2027, 5, 25), date(2027, 5, 31)):
        today = g.wallet_today(budget, day, spent)
        assert (today["daily_budget"], today["daily_budget_tomorrow"]) == (0, 0)
        assert today["days_left"] == 0
    assert g.wallet_today(budget, date(2027, 5, 25), spent)["wallet"] == -20
    week = g.wallet_week(budget, date(2027, 5, 25), spent)  # a Tuesday
    assert (week["week_start"], week["week_end"]) == ("2027-05-24", "2027-05-25")
    # Monday was the last budgeted day: the week gets what was left for it.
    assert week["week_budget"] == 100
    assert week["spent_week"] == 20
    assert week["next_week_budget"] is None
    later = g.wallet_week(budget, date(2027, 6, 2), spent)
    assert later["week_budget"] == 0 and later["week_end"] == "2027-06-02"


def test_goal_date_in_the_current_period() -> None:
    goal = g.Goal(12_000, date(2027, 1, 10))  # before the next payday
    budget, counts = g.goal_budget(goal, PERIOD, INPUTS)
    assert counts == {"paydays": 0, "incomes": 1, "fixed_periods": 1}
    summary = g.goal_summary(goal, budget, counts, INPUTS, TODAY, SPENT, avg_per_day=None)
    assert summary["needed_per_payday"] == 2_000  # no payday left: all of it
    assert summary["days_left"] == 21
