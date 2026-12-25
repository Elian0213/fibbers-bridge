"""How it is going: a made-up week next to a plan of 60 a day, and the hobbies of the
sample household."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import date, timedelta
from typing import Any

import pytest

from custom_components.fibbers_bridge.finance import fixed_costs as fc, insights, table
from custom_components.fibbers_bridge.finance.classify import Classified

TODAY = date(2031, 3, 3)
YESTERDAY = TODAY - timedelta(days=1)
PAYDAY = date(2031, 2, 21)
# Twelve full months from March 2030, and March so far.
HOBBIES = (72, 52, 77, 104, 74, 86, 43, 67, 80, 109, 43, 44.9, 0)
PHONE = fc.Due(fc.FixedCost("Blinkfone", "Robin", 1, 24.0), date(2031, 3, 1), "late", days_late=2)
MONTH = {"month": "2031-02", "start": "2031-02-01", "end": "2031-02-28"}
# Ten full days since payday, 630 together; the last two within the plan.
SPENT = dict(
    zip(
        (PAYDAY + timedelta(days=n) for n in range(10)),
        (100, 20, 90, 70, 60, 40, 70, 80, 60.4, 39.6),
    )
)


def _table(rows: dict[str, tuple[float, ...]], today: date = TODAY) -> dict[str, Any]:
    columns = table.month_columns(today, len(next(iter(rows.values()))))
    pairs = [
        (
            "account",
            Classified(
                f"{category}{c.key}",
                {"d": c.start.isoformat(), "a": -value, "shop": ""},
                "spend",
                category,
            ),
        )
        for category, values in rows.items()
        for c, value in zip(columns, values)
    ]
    found = table.spending_table(
        pairs, columns, list(rows), [], table.usual(pairs, columns, [], columns[0].start)
    )
    for row in found["rows"]:
        row["label"] = row["category"].capitalize()
    return found


INPUTS = insights.Inputs(
    today=TODAY,
    since=date(2030, 2, 1),
    reported=YESTERDAY,
    period_start=PAYDAY,
    last_day=date(2031, 3, 20),
    remaining=1050,  # with the 630 spent it's 1,680 over 28 days
    spent=SPENT,
    usual_per_day=80,
    flows=((date(2031, 2, 10), 750.0), (date(2031, 3, 1), 250.0)),
    dues=(PHONE,),
    short=0,
    table=_table({"hobbies": HOBBIES}),
    so_far={},
    questions=3,
)
QUIET = replace(
    INPUTS, flows=(), dues=(), questions=0, usual_per_day=None, table=_table({"hobbies": (10,)})
)


def evaluate(i: insights.Inputs) -> dict[str, Any]:
    found = insights.evaluate(i)
    assert found is not None
    return found


def kinds(lines: list[insights.Line]) -> list[str]:
    return [line["kind"] for line in lines]


# --- the plan ------------------------------------------------------------------------


def test_the_days_since_payday_next_to_the_plan() -> None:
    found = evaluate(INPUTS)
    assert found["plan"] == {
        "per_day": 60,
        "days": 10,
        "planned": 600,
        "spent": 630,
        "difference": -30,
    }
    assert found["per_day"] == 80
    # 60.40 is 60 euros on the screen, so within.
    assert [(day["spent"], day["within"]) for day in found["days"]] == [
        (70, False), (60, True), (40, True), (70, False), (80, False), (60.4, True), (39.6, True),
    ]  # fmt: skip
    assert found["days"][-1] == {"date": "2031-03-02", "spent": 39.6, "known": True, "within": True}
    assert found["streak"] == 2


def test_the_plan_doesnt_change_by_spending_or_by_the_days_that_pass() -> None:
    """What today or yesterday cost comes off what is left, not off the plan."""
    tomorrow = replace(
        INPUTS,
        today=TODAY + timedelta(days=1),
        reported=TODAY,
        spent={**SPENT, TODAY: 200},
        remaining=1050 - 200,
    )
    plan = insights.plan(tomorrow)
    assert plan is not None
    assert plan.as_dict() == {
        "per_day": 60,
        "days": 11,
        "planned": 660,
        "spent": 830,
        "difference": -170,
    }


def test_payday_itself_has_no_plan_and_no_days() -> None:
    found = evaluate(
        replace(INPUTS, today=PAYDAY, reported=PAYDAY - timedelta(days=1), spent={PAYDAY: 100})
    )
    assert (found["plan"], found["days"], found["streak"]) == (None, [], 0)
    # The day after there is one.
    found = evaluate(
        replace(INPUTS, today=PAYDAY + timedelta(days=1), reported=PAYDAY, spent={PAYDAY: 100})
    )
    assert len(found["days"]) == found["plan"]["days"] == 1


def test_a_day_the_bank_hasnt_reported_neither_counts_nor_ends_the_streak() -> None:
    waiting = evaluate(replace(INPUTS, reported=YESTERDAY - timedelta(days=1)))
    assert waiting["streak"] == 1
    assert waiting["days"][-1] == {
        "date": "2031-03-02",
        "spent": 39.6,
        "known": False,
        "within": None,
    }
    # Nor is a day of the plan won with it.
    assert (waiting["plan"]["days"], waiting["plan"]["spent"], waiting["plan"]["per_day"]) == (
        9,
        590.4,
        60,
    )
    # Nor does today, whatever it cost.
    assert evaluate(replace(INPUTS, spent={**SPENT, TODAY: 500}))["streak"] == 2


def test_the_streak_can_be_longer_than_a_week_and_stops_at_payday() -> None:
    frugal = replace(INPUTS, spent=dict.fromkeys(SPENT, 10.0) | {PAYDAY - timedelta(days=1): 10.0})
    assert evaluate(frugal)["streak"] == 10


def test_no_plan_while_no_income_is_known() -> None:
    found = evaluate(replace(INPUTS, remaining=None))
    assert (found["plan"], found["streak"]) == (None, 0)
    assert all(day["known"] and day["within"] is None for day in found["days"])


def test_a_period_without_money_has_a_plan_of_nothing() -> None:
    plan = insights.plan(replace(INPUTS, remaining=-900))
    assert plan is not None and (plan.per_day, plan.difference) == (0, -630)


@pytest.mark.parametrize("since", [None, TODAY])
def test_a_new_household_has_nothing_to_say(since: date | None) -> None:
    new = replace(QUIET, since=since, spent={}, remaining=None)
    if since is None:
        assert insights.evaluate(new) is None
    else:
        found = evaluate(new)
        assert (found["streak"], found["good"], found["watch"]) == (0, [], [])
        assert not any(day["known"] for day in found["days"])


# --- going well ----------------------------------------------------------------------


def test_less_than_usual_is_true_while_over_the_plan() -> None:
    less, saved = evaluate(INPUTS)["good"]
    assert less == {
        "kind": "less_per_day",
        "params": {"amount": -17, "per_day": 63, "usual": 80},
        "opens": "progress",
    }
    assert saved == {
        "kind": "saved_month",
        "params": {"amount": 250, "month": "2031-03"},
        "opens": "savings",
    }
    assert kinds(evaluate(replace(INPUTS, usual_per_day=70))["good"]) == [
        "less_per_day",
        "saved_month",
    ]
    # 63 is less than 10% under 69.
    assert "less_per_day" not in kinds(evaluate(replace(INPUTS, usual_per_day=69))["good"])


def test_days_within_the_plan_are_only_praised_under_it() -> None:
    good_days = {day: 50.0 for day in SPENT}
    under = replace(QUIET, spent=good_days, remaining=1180)
    assert evaluate(under)["good"] == [
        {"kind": "streak", "params": {"count": 10}, "opens": "progress"}
    ]
    # Three good days after a dear start: still over, so no praise.
    dear = {**good_days, PAYDAY: 400.0, YESTERDAY - timedelta(days=3): 90.0}
    over = evaluate(replace(QUIET, spent=dear, remaining=1680 - sum(dear.values())))
    assert (over["streak"], over["plan"]["per_day"], over["plan"]["difference"] < 0) == (
        3,
        60,
        True,
    )
    assert over["good"] == []
    two = {**good_days, YESTERDAY - timedelta(days=2): 90.0}
    assert evaluate(replace(under, spent=two))["good"] == []


@pytest.mark.parametrize(
    "spent", [SPENT, {day: 200.0 for day in SPENT}, {**dict.fromkeys(SPENT, 5.0), PAYDAY: 900.0}]
)
def test_over_the_plan_nothing_calls_the_spending_good(spent: Mapping[date, float]) -> None:
    found = evaluate(replace(INPUTS, spent=spent, remaining=1680 - sum(spent.values()), flows=()))
    assert found["plan"]["difference"] < 0
    assert set(kinds(found["good"])) <= {"less_per_day", "month_less"}


def test_saved_this_month_counts_every_withdrawal_and_no_other_month() -> None:
    def saved(*flows: tuple[date, float]) -> list[str]:
        return kinds(evaluate(replace(QUIET, flows=flows))["good"])

    assert saved((date(2031, 2, 28), 900.0)) == []
    assert saved((date(2031, 3, 1), 250.0), (date(2031, 3, 2), -100.0)) == ["saved_month"]
    assert saved((date(2031, 3, 1), 250.0), (date(2031, 3, 2), -100.0), (TODAY, -150.0)) == []


@pytest.mark.parametrize(("day", "shown"), [(1, True), (7, True), (8, False)])
def test_last_month_is_news_for_a_week(day: int, shown: bool) -> None:
    today = date(2031, 3, day)
    now = replace(QUIET, today=today, remaining=None, table=_table({"hobbies": HOBBIES}, today))
    less = {
        "kind": "month_less",
        "params": {"category": "hobbies", "label": "Hobbies", **MONTH, "amount": -26.09},
        "opens": "category",
    }
    assert evaluate(now)["good"] == ([less] if shown else [])


def test_nothing_less_than_usual_and_nothing_saved() -> None:
    assert evaluate(replace(QUIET, table=_table({"hobbies": (10, 20, 0)})))["good"] == []


# --- to watch ------------------------------------------------------------------------


def test_what_to_watch_has_an_order_and_two_places_besides_the_questions() -> None:
    rent = fc.FixedCost("Landlord Co", None, 7, 422.5)
    halves = [fc.Due(rent, date(2031, 2, 7), "late", days_late=24)] * 2
    everything = replace(
        INPUTS,
        dues=(PHONE, *halves),
        short=93.1,
        flows=(
            (PAYDAY - timedelta(days=1), -500.0),
            (PAYDAY, -120.0),
            (YESTERDAY, 300.0),
            (TODAY, -80.0),
        ),
        so_far={"hobbies": (100, 20)},
    )
    late, phone, asked = insights.watch(everything)
    assert late == {
        "kind": "late",
        "params": {"name": "Landlord Co", "days": 24, "amount": 845},
        "opens": "bills",
    }
    assert phone["params"]["name"] == "Blinkfone"
    everything = replace(everything, dues=())
    short, taken, asked = insights.watch(everything)
    assert short == {
        "kind": "bills_short",
        "params": {"amount": 93.1, "date": "2031-03-21"},
        "opens": "bills",
    }
    # From payday on, also when more went back in.
    assert taken == {"kind": "taken", "params": {"amount": 200, "count": 2}, "opens": "savings"}
    assert kinds(insights.watch(replace(everything, short=0))) == [
        "taken",
        "month_more",
        "questions",
    ]
    assert kinds(insights.watch(replace(everything, questions=0))) == ["bills_short", "taken"]
    more, asked = insights.watch(replace(everything, short=0, flows=()))
    assert more == {
        "kind": "month_more",
        "params": {
            "category": "hobbies", "label": "Hobbies", "month": "2031-03", "start": "2031-03-01", "end": "2031-03-03", "amount": 80,
        },
        "opens": "category",
    }  # fmt: skip
    assert asked == {"kind": "questions", "params": {"count": 3}, "opens": "accounts"}


@pytest.mark.parametrize(
    ("so_far", "shown"),
    [
        ({"hobbies": (149.99, 100)}, None),  # less than 50 more
        ({"hobbies": (150, 100)}, 50),
        ({"hobbies": (490, 400)}, None),  # less than 25% more
        ({"hobbies": (500, 400)}, 100),
        ({"hobbies": (60, 0)}, 60),
        ({"hobbies": (150, 100), "eenmalig": (900, 0)}, 50),  # a one-off is never usual
    ],
)
def test_a_category_over_usual_is_well_over_it(
    so_far: dict[str, tuple[float, float]], shown: float | None
) -> None:
    months = _table({"hobbies": HOBBIES, "eenmalig": HOBBIES})
    lines = insights.watch(replace(QUIET, table=months, so_far=so_far))
    assert [line["params"]["amount"] for line in lines] == ([] if shown is None else [shown])
