"""The day budget: spreading money to the next income, carry-over, notes, history."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from custom_components.fibbers_bridge.finance import day_budget as db, fixed_costs as fc

from . import household_data as data
from .test_fixed_costs import PERIOD, debits

CHRISTMAS = {date(2026, 12, 25): "Christmas Day", date(2026, 12, 26): "Boxing Day"}
DUES = tuple(fc.schedule(fc.detect(debits(), data.TODAY), debits(), *PERIOD, data.TODAY))
INCOMES = (
    db.Expected(date(2026, 12, 31), "Person B", 2000),
    db.Expected(date(2027, 1, 15), "Person A", 300),
    db.Expected(date(2027, 1, 25), "Person A", 3000),
)
# The current accounts hold 335 after 15 spent today.
TODAYS = 20.0  # today's budget: 350 − the insurance, over the 11 days before Person B's salary
# From the salary on: 2,300 in, minus rent, streaming, energy, the phone and the
# savings still needed, over the 25 days to the period's end.
FROM_SALARY = round((2300 - 1350 - 342.86) / 25, 2)
INPUTS = db.Inputs(
    today=data.TODAY,
    available=335 + 15,
    spent_today=15,
    period_start=date(2026, 12, 18),
    period_end=date(2027, 1, 24),
    incomes=INCOMES,
    dues=DUES,
    savings_needed=342.86,
    next_period=db.NextPeriod(date(2027, 1, 25), date(2027, 2, 24), 5300, 1480, 500),
    tight_below=20,
    holiday=CHRISTMAS.get,
)


def d(day: str) -> date:
    return date.fromisoformat(day)


def test_spread_until_the_next_income_and_after_it() -> None:
    plan = db.plan(INPUTS)
    assert {plan.budget(data.TODAY + timedelta(days=n)) for n in range(11)} == {TODAYS}
    # The allowance on 15 January doesn't start a budget of its own.
    assert {plan.budget(d("2026-12-31") + timedelta(days=n)) for n in range(25)} == {FROM_SALARY}
    # The next period: its income minus a month of fixed costs and a payday's savings.
    assert plan.budget(d("2027-02-01")) == round(3320 / 31, 2)
    assert plan.until == d("2026-12-30")


def test_only_spending_beyond_today_moves_the_days_after() -> None:
    def spending(amount: float) -> db.Plan:
        return db.plan(db.Inputs(**{**_fields(INPUTS), "spent_today": amount}))

    frugal, careful, spender = spending(0), spending(10), spending(100)
    # Same money at the start of the day, so the same budget today.
    assert frugal.budget(data.TODAY) == spender.budget(data.TODAY) == TODAYS
    tomorrow = d("2026-12-21")
    # What today leaves unspent stays today's; tomorrow's plan finds it again.
    assert frugal.budget(tomorrow) == careful.budget(tomorrow) == 20
    # What today spends beyond its budget comes off the 10 days after it.
    assert spender.budget(tomorrow) == 12
    assert spender.budget(d("2026-12-31")) == FROM_SALARY


def test_today_and_the_days_after_add_up_to_what_is_left() -> None:
    # 300 for today and the 2 days before an income, 20 spent today.
    inputs = db.Inputs(
        today=data.TODAY,
        available=300,
        spent_today=20,
        period_start=date(2026, 12, 18),
        period_end=date(2027, 1, 24),
        incomes=(db.Expected(data.TODAY + timedelta(days=3), "Person B", 5000),),
    )
    view = db.view(db.plan(inputs), data.TODAY, {data.TODAY: 20.0})
    assert view["today"]["budget"] == 100
    assert view["today"]["left"] == 80
    days_after = [day["budget"] for day in view["week_from_tomorrow"]["days"][:2]]
    assert days_after == [100, 100]
    # Left today plus the days until the income: never more than is left.
    assert view["today"]["left"] + sum(days_after) == 300 - 20


def test_income_tomorrow_takes_only_what_today_overspends() -> None:
    def eve(spent: float) -> db.Plan:
        fields = {
            "today": d("2026-12-30"),
            "available": 150,
            "spent_today": spent,
            "savings_needed": 0,
        }
        return db.plan(db.Inputs(**{**_fields(INPUTS), **fields}))

    # The insurance, overdue since the 26th, comes off today.
    assert eve(5).budget(d("2026-12-30")) == 20
    # The 15 left today stays today's; the salary's 25 days get it tomorrow, if it's still there.
    assert eve(5).budget(d("2026-12-31")) == (2300 - 1350) / 25
    assert eve(120).budget(d("2026-12-31")) == (2300 - 1350 - 100) / 25


def test_overspending_on_the_last_day_comes_off_the_next_period() -> None:
    last = db.Inputs(
        **{
            **_fields(INPUTS),
            "today": INPUTS.period_end,
            "incomes": (),
            "dues": (),
            "savings_needed": 0,
        }
    )
    over = db.plan(db.Inputs(**{**_fields(last), "available": 50, "spent_today": 80}))
    assert over.budget(INPUTS.period_end) == 50
    assert over.budget(d("2027-01-25")) == round((3320 - 30) / 31, 2)


def test_overspending_never_goes_below_zero() -> None:
    broke = db.plan(db.Inputs(**{**_fields(INPUTS), "available": 100, "spent_today": 100}))
    assert broke.budget(d("2026-12-21")) == 0


def test_view_attributes() -> None:
    spent = {data.TODAY: 15.0, d("2026-12-09"): 40.0, d("2026-12-12"): 107.5}
    history = {d("2026-12-07") + timedelta(days=n): 20.0 for n in range(7)}
    view = db.view(db.plan(INPUTS, history), data.TODAY, spent)
    assert view["today"] == {
        "date": "2026-12-20",
        "budget": 20,
        "spent": 15,
        "left": 5,
        "holiday": None,
    }
    assert view["tomorrow"] == {
        "date": "2026-12-21",
        "budget": 20,
        "note_key": "normal",
        "note_params": {},
        "holiday": None,
    }
    week = view["week_from_tomorrow"]
    assert (week["start"], week["end"], week["total"]) == ("2026-12-21", "2026-12-27", 140)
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
        "per_day": 20,
        "days": 11,
        "date": "2026-12-31",
        "person": "Person B",
    }


def test_notes_for_income_and_tight_days() -> None:
    view = db.view(db.plan(INPUTS), d("2026-12-29"), {})
    notes = {
        day["date"]: (day["note_key"], day["note_params"])
        for day in view["week_from_tomorrow"]["days"]
    }
    assert notes["2026-12-31"] == ("income_expected", {"person": "Person B"})
    assert notes["2027-01-01"] == ("normal", {})
    tight = db.view(
        db.plan(db.Inputs(**{**_fields(INPUTS), "tight_below": 21})), d("2026-12-29"), {}
    )
    assert [day["note_key"] for day in tight["week_from_tomorrow"]["days"][:3]] == [
        "tight",
        "income_expected",
        "normal",
    ]


def test_past_days_use_the_budget_as_it_was() -> None:
    plan = db.plan(INPUTS, {d("2026-12-18"): 55.0})
    view = db.view(plan, d("2026-12-18"), {d("2026-12-18"): 60.0})
    assert view["today"] == {
        "date": "2026-12-18",
        "budget": 55,
        "spent": 60,
        "left": -5,
        "holiday": None,
    }
    assert view["tomorrow"]["budget"] is None  # nothing kept for the 19th
    assert view["week_from_tomorrow"]["days"][1]["budget"] == plan.budget(data.TODAY)


def test_until_the_period_end_and_without_income() -> None:
    no_main = db.Inputs(**{**_fields(INPUTS), "incomes": INCOMES[:2]})
    view = db.view(db.plan(no_main), data.TODAY, {})
    assert view["explanation_key"] == "until_income"  # Person B still comes first
    alone = db.Inputs(**{**_fields(INPUTS), "incomes": (), "available": 4000, "next_period": None})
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
    both = (
        db.Expected(date(2026, 12, 31), "Person B", 2000),
        db.Expected(date(2026, 12, 31), "Person A", 300),
    )
    plan = db.plan(db.Inputs(**{**_fields(INPUTS), "incomes": both, "next_period": None}))
    assert plan.budget(d("2026-12-31")) == FROM_SALARY


def test_this_week_runs_monday_to_sunday_with_what_was_spent() -> None:
    monday = d("2026-12-14")
    kept = {monday + timedelta(days=n): 50.0 for n in range(3)}
    rebuilt = {monday + timedelta(days=n): 60.0 for n in range(6)}
    plan = db.plan(INPUTS, kept, rebuilt)
    spent = {monday: 70.0, d("2026-12-17"): 10.0, data.TODAY: 15.0}
    week = db.view(plan, data.TODAY, spent)["this_week"]
    assert (week["start"], week["end"]) == ("2026-12-14", "2026-12-20")
    assert [day["budget_source"] for day in week["days"]] == ["kept"] * 3 + [
        "reconstructed"
    ] * 3 + ["plan"]
    today = plan.budget(data.TODAY)
    assert week["total"] == round(3 * 50 + 3 * 60 + today, 2)
    assert (week["spent"], week["left"]) == (95, round(week["total"] - 95, 2))
    assert week["days_over"] == 1  # Monday
    assert week["days"][0] == {
        "date": "2026-12-14",
        "budget": 50,
        "note_key": "normal",
        "note_params": {},
        "holiday": None,
        "spent": 70,
        "budget_source": "kept",
    }
    # Midweek, the days ahead count with the plan's budget and nothing spent yet.
    midweek = db.view(db.plan(INPUTS), data.TODAY, {})
    ahead = db.this_week(
        db.plan(db.Inputs(**{**_fields(INPUTS), "today": d("2026-12-16")})), d("2026-12-16"), {}
    )
    assert [day["spent"] for day in ahead["days"]][2:4] == [0, None]
    assert midweek["week_from_tomorrow"]["start"] == "2026-12-21"


def test_kept_budgets_win_over_rebuilt_ones() -> None:
    plan = db.plan(INPUTS, {d("2026-12-14"): 50.0}, {d("2026-12-14"): 99.0, d("2026-12-15"): 60.0})
    assert plan.budget(d("2026-12-14")) == 50 and plan.source(d("2026-12-14")) == "kept"
    assert plan.budget(d("2026-12-15")) == 60 and plan.source(d("2026-12-15")) == "reconstructed"
    assert plan.source(d("2026-12-16")) is None and plan.source(data.TODAY) == "plan"


def test_explanation_keys() -> None:
    plan = db.plan(INPUTS)
    base = {"per_day": 20, "days": 11, "date": "2026-12-31", "person": "Person B"}
    assert db.explanation(plan, {data.TODAY: 15.0}) == ("until_income", base)
    over = db.plan(db.Inputs(**{**_fields(INPUTS), "spent_today": 100}))
    assert db.explanation(over, {data.TODAY: 100.0}) == (
        "over_budget",
        {**base, "over": 80, "per_day_from_tomorrow": 12},
    )
    # 5.50 left yesterday is 0.50 a day over the 11 days: under a tenth of the budget.
    kept = db.plan(INPUTS, {d("2026-12-19"): 25.5})
    assert db.explanation(kept, {d("2026-12-19"): 20.0})[0] == "until_income"
    # 55 overspent yesterday takes 5 a day.
    assert db.explanation(kept, {d("2026-12-19"): 80.5}) == (
        "carried_over",
        {**base, "amount": -55, "per_day_change": -5},
    )
    christmas = db.plan(db.Inputs(**{**_fields(INPUTS), "today": d("2026-12-25")}))
    key, params = db.explanation(christmas)
    assert (key, params["name"]) == ("holiday", "Christmas Day")
    tight = db.plan(db.Inputs(**{**_fields(INPUTS), "tight_below": 1000}))
    assert db.explanation(tight) == ("tight", {**base, "threshold": 1000})


def test_days_without_money_have_no_budget_to_be_over() -> None:
    """Before payday the money ran out: those days' budget is 0. Spending on them
    is reported apart and never makes the week or a day "over"."""
    history = {
        d(f"2026-12-{n:02d}"): b
        for n, b in ((7, 20), (8, 20), (9, 20), (10, 20), (11, 0), (12, 0), (13, 0))
    }
    spent = {
        d(f"2026-12-{n:02d}"): a
        for n, a in ((7, 10), (8, 25), (9, 10), (10, 10), (11, 30), (12, 5), (13, 0))
    }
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
    # Free is what today has left and the budgets of the days after it, to the cent.
    days = [data.TODAY + timedelta(days=n) for n in range(1, 36)]
    assert flow["free"] == pytest.approx(
        TODAYS - 15 + sum(plan.budget(day) for day in days), abs=0.2
    )
    assert flow["free"] == round(335 + 2300 - flow["bills"] - 342.86, 2)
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


def _until_18_jan(available: float, incomes: tuple[db.Expected, ...] = (), **fields) -> db.Inputs:
    """The 30 days from today to 18 January."""
    return db.Inputs(
        today=data.TODAY,
        available=available,
        spent_today=fields.pop("spent_today", 0),
        period_start=date(2026, 12, 18),
        period_end=date(2027, 1, 18),
        incomes=incomes,
        **fields,
    )


def _budgets(plan: db.Plan) -> list[float]:
    days = (plan.inputs.period_end - plan.inputs.today).days + 1
    return [plan.budget(plan.inputs.today + timedelta(days=n)) for n in range(days)]


def _bill(day: str, amount: float, status: str = "open") -> fc.Due:
    return fc.Due(fc.FixedCost("Bill", None, d(day).day, amount), d(day), status)


ALLOWANCE = db.Expected(date(2027, 1, 14), "Person A", 100)
SALARY = db.Expected(date(2027, 1, 9), "Person B", 2000)


def test_a_small_late_income_doesnt_lower_the_days_after_it() -> None:
    assert _budgets(db.plan(_until_18_jan(2900, (ALLOWANCE,)))) == [100] * 30


def test_a_large_late_income_raises_the_days_after_it_and_isnt_spent_early() -> None:
    assert _budgets(db.plan(_until_18_jan(300, (SALARY,)))) == [15] * 20 + [200] * 10


def test_money_is_kept_for_a_bill_the_next_income_cant_pay() -> None:
    income = db.Expected(date(2026, 12, 30), "Person A", 300)
    inputs = _until_18_jan(900, (income,), dues=(_bill("2027-01-10", 600),))
    assert _budgets(db.plan(inputs)) == [20] * 30


@pytest.mark.parametrize("spent", [0, 10, 250])
@pytest.mark.parametrize("available", [300, 2900])
@pytest.mark.parametrize("incomes", [(), (ALLOWANCE,), (SALARY,), (SALARY, ALLOWANCE)])
def test_the_daily_budgets_add_up_to_what_is_free(
    incomes: tuple[db.Expected, ...], available: float, spent: float
) -> None:
    inputs = _until_18_jan(
        available, incomes, spent_today=spent, savings_needed=40, dues=(_bill("2027-01-10", 60),)
    )
    plan = db.plan(inputs)
    today, *after = _budgets(plan)
    free = db.flow(plan)["free"]
    assert free == available - spent + sum(i.amount for i in incomes) - 60 - 40
    assert max(0, today - spent) + sum(after) == pytest.approx(max(0, free), abs=0.15)
    assert after == sorted(after)


def test_savings_can_go_when_the_first_income_is_in() -> None:
    assert _until_18_jan(300, (SALARY, ALLOWANCE)).savings_day == SALARY.day
    assert _until_18_jan(300).savings_day == data.TODAY
    after = db.Expected(date(2027, 1, 25), "Person A", 3000)
    assert _until_18_jan(300, (after,)).savings_day == data.TODAY


def test_bills_are_short_only_when_the_money_comes_too_late() -> None:
    bills = (_bill("2026-12-18", 10, "late"), _bill("2027-01-10", 700))
    assert db.shortfall(_until_18_jan(200, (SALARY,), dues=bills)) == 0
    # The same bill the day before the salary, with 50 of the 200 spent today.
    early = (_bill("2026-12-18", 10, "late"), _bill("2027-01-08", 700))
    assert db.shortfall(_until_18_jan(200, (SALARY,), dues=early, spent_today=50)) == 560
    # On payday itself the salary pays it.
    assert db.shortfall(_until_18_jan(200, (SALARY,), dues=(_bill("2027-01-09", 700),))) == 0


def test_last_week_compares_only_the_days_with_a_budget() -> None:
    """Nothing known for two days, no money on the third: four days compared."""
    history = {d("2026-12-09"): 0.0, **{d(f"2026-12-{n}"): 50.0 for n in range(10, 14)}}
    spent = {
        d("2026-12-07"): 60.0,
        d("2026-12-09"): 30.0,
        d("2026-12-10"): 70.0,
        d("2026-12-12"): 40.0,
    }
    last = db.last_week(db.plan(INPUTS, history), data.TODAY, spent)
    assert [day["budget"] for day in last["days"]] == [None, None, 0, 50, 50, 50, 50]
    assert (last["days_compared"], last["days_without_budget"]) == (4, 3)
    assert (last["spent"], last["spent_budgeted"], last["budget"], last["left"]) == (
        200,
        110,
        200,
        90,
    )


def test_only_budgets_that_were_shown_count_for_money_health() -> None:
    week = [d(f"2026-12-{n:02d}") for n in range(7, 14)]
    spent = {day: 30.0 for day in week}
    rebuilt = dict.fromkeys(week, 10.0)
    none_kept = db.plan(INPUTS, {}, rebuilt)
    assert db.last_week(none_kept, data.TODAY, spent)["left"] == -140
    assert db.last_week(none_kept, data.TODAY, spent)["days_kept"] == 0
    assert db.kept_last_week(none_kept, data.TODAY, spent).left is None
    # Two days kept, one of them without money: that one isn't compared.
    mixed = db.plan(INPUTS, {week[0]: 25.0, week[1]: 40.0, week[2]: 0.0}, rebuilt)
    last = db.last_week(mixed, data.TODAY, spent)
    assert (last["days_compared"], last["days_kept"]) == (6, 2)
    kept = db.kept_last_week(mixed, data.TODAY, spent)
    assert (kept.days, kept.days_over, kept.budget, kept.spent, kept.left) == (2, 1, 65, 60, 5)


def test_last_week_without_any_budget_has_nothing_to_compare() -> None:
    last = db.last_week(db.plan(INPUTS), data.TODAY, {d("2026-12-07"): 60.0})
    assert (last["days_compared"], last["budget"], last["left"], last["spent"]) == (
        0,
        None,
        None,
        60,
    )


# Three normal periods after the running one, from the 19th of each month.
PAYDAYS = [date(2027, 1, 19), date(2027, 2, 19), date(2027, 3, 19)]


@pytest.mark.parametrize(
    "goal_day", [date(2027, 1, 10), date(2027, 3, 18), date(2027, 3, 19), date(2027, 3, 20)]
)
def test_spending_the_day_budget_ends_on_the_plan(goal_day: date) -> None:
    """Before any payday, the day before one, on it and the day after."""
    paydays = [day for day in PAYDAYS if day <= goal_day]
    normal = db.NextPeriod(PAYDAYS[0], date(2027, 2, 18), income=3000, bills=1000, to_savings=140)
    dues = (_bill("2027-01-05", 100),)
    inputs = _until_18_jan(
        900, (ALLOWANCE,), dues=dues, savings_needed=50, spent_today=30, next_period=normal
    )
    base = db.projection(inputs, 5000, goal_day, paydays, date(2027, 4, 19))

    budgets = dict(
        zip(
            (data.TODAY + timedelta(days=n) for n in range(30)),
            _budgets(db.plan(db.Inputs(**{**_fields(inputs), "spent_today": 0}))),
        )
    )
    for start, end in zip(paydays, [*paydays[1:], date(2027, 4, 19)]):
        days = (end - start).days
        budgets |= {start + timedelta(days=n): (3000 - 1000 - 140) / days for n in range(days)}
    spent = sum(budget for day, budget in budgets.items() if day < goal_day)
    assert base - spent == pytest.approx(5000 + 50 + 140 * len(paydays), abs=0.2)


def test_the_projection_says_when_the_money_isnt_there() -> None:
    """600 of bills on 100, and normal periods 200 short of what they should save."""
    normal = db.NextPeriod(PAYDAYS[0], date(2027, 2, 18), income=1000, bills=900, to_savings=300)
    inputs = _until_18_jan(100, dues=(_bill("2027-01-05", 600),), next_period=normal)
    assert db.projection(inputs, 5000, date(2027, 1, 10), [], PAYDAYS[0]) == 4500
    # The payday on the goal date only saves; the period before it came 200 short.
    assert (
        db.projection(inputs, 5000, PAYDAYS[1], PAYDAYS[:2], PAYDAYS[2])
        == 5000 - 500 + 2 * 300 - 200
    )


def test_the_projection_with_a_salary_that_is_months_late() -> None:
    normal = db.NextPeriod(
        date(2026, 12, 21), date(2027, 1, 24), income=1000, bills=300, to_savings=0
    )
    late = db.Inputs(data.TODAY, 100, 0, date(2026, 9, 25), data.TODAY, (), next_period=normal)
    paydays = [date(2026, 10, 25), date(2026, 11, 25), date(2027, 1, 25)]
    # The running period's 100 and the 35 days from tomorrow to 25 January.
    assert (
        db.projection(late, 5000, date(2027, 1, 25), paydays, date(2027, 2, 25)) == 5000 + 100 + 700
    )


@pytest.mark.parametrize(
    ("available", "spent", "last", "below"),
    [
        (1000, 0, date(2026, 12, 29), True),  # ten days of 100, today the first
        (1050, 0, date(2026, 12, 29), True),
        (1000, 300, date(2026, 12, 27), True),  # 700 left after today
        (100, 0, data.TODAY, True),
        (50, 0, None, True),  # not even today
        (1790, 0, date(2027, 1, 5), True),  # 59.67 a day
        (1800, 0, date(2027, 1, 6), False),  # 60 a day is 60% of usual
        (9000, 0, date(2027, 1, 18), False),  # longer than the period
    ],
)
def test_how_long_the_money_lasts_at_the_usual_pace(
    available: float, spent: float, last: date | None, below: bool
) -> None:
    plan = db.plan(_until_18_jan(available, spent_today=spent, usual_per_day=100))
    assert db.usual(plan) == {
        "usual_per_day": 100,
        "lasts_until": last and last.isoformat(),
        "below_usual": below,
    }


def test_nothing_usual_known_yet() -> None:
    nothing = {"usual_per_day": None, "lasts_until": None, "below_usual": False}
    assert db.usual(db.plan(_until_18_jan(1000))) == nothing
    assert db.usual(db.plan(_until_18_jan(1000, usual_per_day=100, income_known=False))) == nothing
