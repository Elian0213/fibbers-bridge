"""The day budget: spreading money to the next income, carry-over, notes, history."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from custom_components.fibbers_bridge.finance import day_budget as db, fixed_costs as fc

from . import household_data as data
from .test_fixed_costs import debits

CHRISTMAS = {date(2026, 12, 25): "Christmas Day", date(2026, 12, 26): "Boxing Day"}
COSTS = tuple(fc.detect(debits(), data.TODAY))
INCOMES = (
    db.Expected(date(2026, 12, 31), "Person B", 2000),
    db.Expected(date(2027, 1, 15), "Person A", 300),
    db.Expected(date(2027, 1, 25), "Person A", 3000),
)
# The current accounts hold 4,300 after 180 spent today.
TODAYS = round(4350 / 11, 2)  # today's budget: 4,480 − the insurance, over 11 days
AFTER = round((4350 - TODAYS) / 10, 2)  # what is left after today's budget, over 10 days
INPUTS = db.Inputs(
    today=data.TODAY,
    available=4300 + 180,
    spent_today=180,
    period_start=date(2026, 12, 18),
    period_end=date(2027, 1, 24),
    incomes=INCOMES,
    fixed_costs=COSTS,
    savings_needed=342.86,
    next_period=db.NextPeriod(date(2027, 1, 25), date(2027, 2, 24), 5300, 1480, 500),
    tight_below=20,
    holiday=CHRISTMAS.get,
)


def d(day: str) -> date:
    return date.fromisoformat(day)


def test_spread_until_the_next_income_and_after_it() -> None:
    plan = db.plan(INPUTS)
    # 4,480 minus the insurance due on the 26th, over the 11 days before Person B's salary.
    assert plan.budget(data.TODAY) == TODAYS
    # The rest after today's budget over the 10 days after it: 180 spent is within it.
    assert plan.budget(d("2026-12-21")) == plan.budget(d("2026-12-30")) == AFTER
    # Person B's 2,000 minus rent and streaming and the savings still needed, over 15 days.
    assert plan.budget(d("2026-12-31")) == round((2000 - 1200 - 15 - 342.86) / 15, 2)
    # The allowance minus energy and the phone, over the 10 days to the period's end.
    assert plan.budget(d("2027-01-24")) == round((300 - 110 - 25) / 10, 2)
    # The next period: its income minus a month of fixed costs and a payday's savings.
    assert plan.budget(d("2027-02-01")) == round(3320 / 31, 2)
    assert plan.until == d("2026-12-30")


def test_only_spending_beyond_today_moves_the_days_after() -> None:
    def spending(amount: float) -> db.Plan:
        return db.plan(db.Inputs(**{**_fields(INPUTS), "available": 4300, "spent_today": amount}))

    frugal, careful, spender = spending(0), spending(100), spending(1000)
    # Same money at the start of the day, so the same budget today.
    assert frugal.budget(data.TODAY) == spender.budget(data.TODAY)
    today = frugal.budget(data.TODAY)
    tomorrow = d("2026-12-21")
    # What today leaves unspent stays today's; tomorrow's plan finds it again.
    assert frugal.budget(tomorrow) == careful.budget(tomorrow)
    # What today spends beyond its budget comes off the 10 days after it.
    assert frugal.budget(tomorrow) - spender.budget(tomorrow) == pytest.approx((1000 - today) / 10, abs=0.01)


def test_today_and_the_days_after_add_up_to_what_is_left() -> None:
    # 300 for today and the 2 days before an income, 20 spent today.
    inputs = db.Inputs(
        today=data.TODAY,
        available=300,
        spent_today=20,
        period_start=date(2026, 12, 18),
        period_end=date(2027, 1, 24),
        incomes=(db.Expected(data.TODAY + timedelta(days=3), "Person B", 2000),),
    )
    view = db.view(db.plan(inputs), data.TODAY, {data.TODAY: 20.0})
    assert view["today"]["budget"] == 100
    assert view["today"]["left"] == 80
    days_after = [day["budget"] for day in view["week_from_tomorrow"]["days"][:2]]
    assert days_after == [100, 100]
    # Left today plus the days until the income: never more than is left.
    assert view["today"]["left"] + sum(days_after) == 300 - 20


def test_income_tomorrow_takes_only_what_today_overspends() -> None:
    eve = d("2026-12-30")
    inputs = db.Inputs(
        **{**_fields(INPUTS), "today": eve, "available": 500, "spent_today": 100, "savings_needed": 0}
    )
    plan = db.plan(inputs)
    # The insurance, overdue since the 26th, comes off today.
    assert plan.budget(eve) == 370
    # The 270 left today stays today's: Person B's salary (2,000 − 1,215 due before
    # the allowance) gets it in tomorrow's plan, if it is still there.
    assert plan.budget(d("2026-12-31")) == round((2000 - 1215) / 15, 2)
    # Spending beyond today's 370 comes off the salary's days.
    over = db.plan(db.Inputs(**{**_fields(inputs), "spent_today": 500}))
    assert over.budget(d("2026-12-31")) == round((2000 - 1215 - 130) / 15, 2)


def test_overspending_never_goes_below_zero() -> None:
    broke = db.plan(db.Inputs(**{**_fields(INPUTS), "available": 100, "spent_today": 100}))
    assert broke.budget(d("2026-12-21")) == 0


def test_view_attributes() -> None:
    spent = {data.TODAY: 180.0, d("2026-12-09"): 40.0, d("2026-12-12"): 107.5}
    history = {d("2026-12-07") + timedelta(days=n): 20.0 for n in range(7)}
    view = db.view(db.plan(INPUTS, history), data.TODAY, spent)
    today = round(4350 / 11, 2)
    assert view["today"] == {
        "date": "2026-12-20",
        "budget": today,
        "spent": 180,
        "left": round(today - 180, 2),
    }
    assert view["tomorrow"] == {
        "date": "2026-12-21",
        "budget": AFTER,
        "note_key": "normal",
        "note_params": {},
    }
    week = view["week_from_tomorrow"]
    assert (week["start"], week["end"], week["total"]) == ("2026-12-21", "2026-12-27", round(7 * AFTER, 2))
    assert week["days"][4]["note_key"] == "holiday"
    assert week["days"][4]["note_params"] == {"name": "Christmas Day"}

    last = view["last_week"]
    assert (last["start"], last["end"]) == ("2026-12-07", "2026-12-13")
    assert (last["spent"], last["budget"], last["days_over"]) == (147.5, 140, 2)
    assert last["avg_per_day"] == round(147.5 / 7, 2)
    assert last["days"][2] == {
        "date": "2026-12-09",
        "spent": 40,
        "budget": 20,
        "budget_source": "kept",
        "no_money": False,
    }

    assert view["period"] == {
        "start": "2026-12-18",
        "end": "2027-01-24",
        "day_index": 3,
        "days_total": 38,
    }
    assert view["next_income"] == {"date": "2026-12-31", "person": "Person B", "amount": 2000}
    assert view["explanation_key"] == "until_income"
    assert view["explanation_params"] == {
        "per_day": today,
        "days": 11,
        "date": "2026-12-31",
        "person": "Person B",
    }


def test_notes_for_income_and_tight_days() -> None:
    view = db.view(db.plan(INPUTS), d("2026-12-29"), {})
    notes = {day["date"]: (day["note_key"], day["note_params"]) for day in view["week_from_tomorrow"]["days"]}
    assert notes["2026-12-31"] == ("income_expected", {"person": "Person B"})
    assert notes["2027-01-01"] == ("normal", {})  # 29.48 isn't below 20
    late = db.view(db.plan(INPUTS), d("2027-01-15"), {})
    assert late["tomorrow"]["note_key"] == "tight"  # 16.50 is


def test_past_days_use_the_budget_as_it_was() -> None:
    plan = db.plan(INPUTS, {d("2026-12-18"): 55.0})
    view = db.view(plan, d("2026-12-18"), {d("2026-12-18"): 60.0})
    assert view["today"] == {"date": "2026-12-18", "budget": 55, "spent": 60, "left": -5}
    assert view["tomorrow"]["budget"] is None  # nothing kept for the 19th
    assert view["week_from_tomorrow"]["days"][1]["budget"] == plan.budget(data.TODAY)


def test_until_the_period_end_and_without_income() -> None:
    no_main = db.Inputs(**{**_fields(INPUTS), "incomes": INCOMES[:2]})
    view = db.view(db.plan(no_main), data.TODAY, {})
    assert view["explanation_key"] == "until_income"  # Person B still comes first
    alone = db.Inputs(**{**_fields(INPUTS), "incomes": (), "next_period": None})
    plan = db.plan(alone)
    assert plan.until == d("2027-01-24")
    assert db.explanation(plan) == (
        "until_period_end",
        {"per_day": plan.budget(data.TODAY), "days": 36, "date": "2027-01-24"},
    )
    unknown = db.Inputs(**{**_fields(INPUTS), "income_known": False})
    assert db.explanation(db.plan(unknown)) == ("no_income_known", {})


def _fields(inputs: db.Inputs) -> dict:
    return {name: getattr(inputs, name) for name in db.Inputs.__dataclass_fields__}


def test_two_incomes_on_one_day_add_up() -> None:
    both = (db.Expected(date(2026, 12, 31), "Person B", 2000), db.Expected(date(2026, 12, 31), "Person A", 300))
    plan = db.plan(db.Inputs(**{**_fields(INPUTS), "incomes": both, "next_period": None}))
    assert plan.budget(d("2026-12-31")) == round((2300 - 1200 - 15 - 110 - 25 - 342.86) / 25, 2)


def test_this_week_runs_monday_to_sunday_with_what_was_spent() -> None:
    monday = d("2026-12-14")
    kept = {monday + timedelta(days=n): 50.0 for n in range(3)}
    rebuilt = {monday + timedelta(days=n): 60.0 for n in range(6)}
    plan = db.plan(INPUTS, kept, rebuilt)
    spent = {monday: 70.0, d("2026-12-17"): 10.0, data.TODAY: 180.0}
    week = db.view(plan, data.TODAY, spent)["this_week"]
    assert (week["start"], week["end"]) == ("2026-12-14", "2026-12-20")
    assert [day["budget_source"] for day in week["days"]] == ["kept"] * 3 + ["reconstructed"] * 3 + ["plan"]
    today = plan.budget(data.TODAY)
    assert week["total"] == round(3 * 50 + 3 * 60 + today, 2)
    assert (week["spent"], week["left"]) == (260, round(week["total"] - 260, 2))
    assert week["days_over"] == 1  # Monday
    assert week["days"][0] == {
        "date": "2026-12-14",
        "budget": 50,
        "note_key": "normal",
        "note_params": {},
        "spent": 70,
        "budget_source": "kept",
    }
    # Midweek, the days ahead count with the plan's budget and nothing spent yet.
    midweek = db.view(db.plan(INPUTS), data.TODAY, {})
    ahead = db.this_week(db.plan(db.Inputs(**{**_fields(INPUTS), "today": d("2026-12-16")})), d("2026-12-16"), {})
    assert [day["spent"] for day in ahead["days"]][2:4] == [0, None]
    assert midweek["week_from_tomorrow"]["start"] == "2026-12-21"


def test_kept_budgets_win_over_rebuilt_ones() -> None:
    plan = db.plan(INPUTS, {d("2026-12-14"): 50.0}, {d("2026-12-14"): 99.0, d("2026-12-15"): 60.0})
    assert plan.budget(d("2026-12-14")) == 50 and plan.source(d("2026-12-14")) == "kept"
    assert plan.budget(d("2026-12-15")) == 60 and plan.source(d("2026-12-15")) == "reconstructed"
    assert plan.source(d("2026-12-16")) is None and plan.source(data.TODAY) == "plan"


def test_explanation_keys() -> None:
    plan = db.plan(INPUTS)
    per_day = plan.budget(data.TODAY)
    base = {"per_day": per_day, "days": 11, "date": "2026-12-31", "person": "Person B"}
    assert db.explanation(plan, {data.TODAY: 100.0}) == ("until_income", base)
    assert db.explanation(plan, {data.TODAY: 500.0}) == (
        "over_budget",
        {**base, "over": round(500 - per_day, 2), "per_day_from_tomorrow": AFTER},
    )
    # 300 left yesterday is 27.27 a day over the 11 days: under a tenth of the budget.
    small = db.plan(INPUTS, {d("2026-12-19"): 395.0})
    assert db.explanation(small, {d("2026-12-19"): 95.0})[0] == "until_income"
    # 600 overspent yesterday takes 54.55 a day.
    big = db.plan(INPUTS, {d("2026-12-19"): 395.0})
    assert db.explanation(big, {d("2026-12-19"): 995.0}) == (
        "carried_over",
        {**base, "amount": -600, "per_day_change": -54.55},
    )
    christmas = db.plan(db.Inputs(**{**_fields(INPUTS), "today": d("2026-12-25")}))
    key, params = db.explanation(christmas)
    assert (key, params["name"]) == ("holiday", "Christmas Day")
    tight = db.plan(db.Inputs(**{**_fields(INPUTS), "tight_below": 1000}))
    assert db.explanation(tight) == ("tight", {**base, "threshold": 1000})


def test_days_without_money_have_no_budget_to_be_over() -> None:
    """Before payday the money ran out: those days' budget is 0. Spending on them
    is reported apart and never makes the week or a day "over"."""
    history = {d(f"2026-12-{n:02d}"): b for n, b in ((7, 20), (8, 20), (9, 20), (10, 20), (11, 0), (12, 0), (13, 0))}
    spent = {d(f"2026-12-{n:02d}"): a for n, a in ((7, 10), (8, 25), (9, 10), (10, 10), (11, 30), (12, 5), (13, 0))}
    view = db.view(db.plan(INPUTS, history), d("2026-12-20"), spent)
    last = view["last_week"]
    assert last["budget"] == 80
    assert (last["spent"], last["spent_budgeted"], last["spent_without_budget"]) == (90, 55, 35)
    assert (last["days_over"], last["days_without_budget"]) == (1, 3)
    assert [day["no_money"] for day in last["days"]] == [False] * 4 + [True] * 3


def test_where_the_money_goes_until_the_period_ends() -> None:
    plan = db.plan(INPUTS)
    flow = db.flow(plan)
    assert (flow["until"], flow["days"]) == ("2027-01-24", 36)
    assert flow["to_savings"] == 342.86
    # Free is what today has left and the budgets of the days after it.
    days = [data.TODAY + timedelta(days=n) for n in range(1, 36)]
    assert flow["free"] == round(TODAYS - 180 + sum(plan.budget(day) for day in days), 2)
    assert flow["bills"] > 0


def test_the_next_period_line_by_line() -> None:
    after = db.next_period(db.plan(INPUTS))
    assert after == {
        "start": "2027-01-25",
        "end": "2027-02-24",
        "days": 31,
        "income": 5300,
        "bills": 1480,
        "to_savings": 500,
        "free": 3320,
        "per_day": round(3320 / 31, 2),
    }
    assert db.next_period(db.plan(db.Inputs(**{**_fields(INPUTS), "next_period": None}))) is None
