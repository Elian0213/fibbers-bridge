"""A preview is the day budget after the fact, whatever the period looks like."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pytest

from custom_components.fibbers_bridge.finance import day_budget as db, preview
from custom_components.fibbers_bridge.finance.savings import Goal, Standing

from .test_day_budget import INPUTS

STANDING = Standing(Goal(8000, date(2027, 6, 25)), balance=5000, saved=100, paydays=6)
LAST_DAY = replace(
    INPUTS,
    today=INPUTS.period_end,
    incomes=(),
    dues=(),
    available=80,
    spent_today=5,
    savings_needed=0,
)
SHORT = replace(INPUTS, available=40)


@pytest.mark.parametrize("inputs", [INPUTS, replace(INPUTS, available=3000), SHORT, LAST_DAY])
@pytest.mark.parametrize("amount", [0, 4.99, 5, 60.5, 700, 9000])
def test_previewing_a_spend_is_spending_it(inputs: db.Inputs, amount: float) -> None:
    after = preview.spend(inputs, STANDING, amount)["after"]
    # The bank takes it off the balance and lists it: the start of today stays the same.
    spent = replace(inputs, spent_today=inputs.spent_today + amount)
    plan = db.plan(spent)
    assert after == preview.spend(spent, STANDING, 0)["before"]
    assert after["left_to_spend"] == db.flow(plan)["free"]
    ahead = [day for part in after["parts"] for day in [part["per_day"]] * part["days"]]
    days = (inputs.last_day - inputs.today).days
    assert ahead == [plan.budget(inputs.today + timedelta(days=n)) for n in range(1, days + 1)]
    assert after["per_day"] == (ahead[0] if ahead else 0)


def test_what_fits_in_today_changes_nothing_after_it() -> None:
    found = preview.spend(INPUTS, STANDING, 5)  # 20 for today, 15 of it spent
    assert (found["before"]["left_today"], found["after"]["left_today"]) == (5, 0)
    assert found["after"]["parts"] == found["before"]["parts"]
    assert [part["per_day"] for part in found["after"]["parts"]] == [20, 24.29]


def test_a_spend_can_miss_a_bill_before_an_income_makes_up_for_it() -> None:
    found = preview.spend(INPUTS, STANDING, 300)["after"]
    # 350 at the start of today, 315 spent, and the insurance of 130 before the 31st.
    assert found["left_to_spend"] > 0 and found["shortfall"] == 95


def test_the_most_to_save_counts_an_income_from_the_day_it_is_in() -> None:
    # 335 and the salary, less insurance, rent and streaming; the allowance of the
    # 15th pays the energy and phone bills after it, but can't be saved before it's in.
    most = db.most_to_save(INPUTS)
    assert most == 335 + 2000 - 130 - 1200 - 15
    assert (db.shortfall(INPUTS, most), db.shortfall(INPUTS, most + 1)) == (0, 1)
    # When the next income only comes on the last day, those two bills come off too.
    on_the_last_day = db.Expected(INPUTS.period_end, "Person A", 5000)
    assert (
        db.most_to_save(replace(INPUTS, incomes=(INPUTS.incomes[0], on_the_last_day)))
        == most - 110 - 25
    )
    assert db.most_to_save(replace(INPUTS, available=0, incomes=())) == 0
