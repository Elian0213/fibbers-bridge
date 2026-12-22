"""How it is going, on the last week and the hobbies of the sample household."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from typing import Any

import pytest

from custom_components.fibbers_bridge.finance import fixed_costs as fc, insights, table
from custom_components.fibbers_bridge.finance.classify import Classified

from .sample_household import WEEK

TODAY = date(2031, 3, 3)
YESTERDAY = TODAY - timedelta(days=1)
# Twelve full months from March 2030, and March so far.
HOBBIES = (72, 52, 77, 104, 74, 86, 43, 67, 80, 109, 43, 44.9, 0)
PHONE = fc.Due(fc.FixedCost("Blinkfone", "Robin", 1, 24.0), date(2031, 3, 1), "late", days_late=2)
MONTH = {"month": "2031-02", "start": "2031-02-01", "end": "2031-02-28"}


def _table(rows: dict[str, tuple[float, ...]], today: date = TODAY) -> dict[str, Any]:
    columns = table.month_columns(today, len(next(iter(rows.values()))))
    pairs = [
        ("account", Classified(f"{category}{c.key}", {"d": c.start.isoformat(), "a": -value, "shop": ""}, "spend", category))
        for category, values in rows.items()
        for c, value in zip(columns, values)
    ]
    found = table.spending_table(pairs, columns, list(rows), [], table.usual(pairs, columns, [], columns[0].start))
    for row in found["rows"]:
        row["label"] = row["category"].capitalize()
    return found


INPUTS = insights.Inputs(
    today=TODAY,
    since=date(2030, 2, 1),
    reported=YESTERDAY,
    spent={date(2031, 2, 24) + timedelta(days=n): amount for n, amount in enumerate(WEEK)},
    usual_per_day=90,
    saved=1000,
    dues=(PHONE,),
    short=0,
    payday=date(2031, 3, 21),
    table=_table({"hobbies": HOBBIES}),
    questions=3,
)


def test_a_week_that_goes_well_with_two_things_to_watch() -> None:
    found = insights.evaluate(INPUTS)
    assert found is not None
    assert (found["per_day"], found["streak"]) == (90, 5)
    assert [day["spent"] for day in found["days"]] == list(WEEK)
    assert found["days"][-1] == {"date": "2031-03-02", "spent": 83.3, "known": True}
    saved, less = found["good"]
    assert saved == {"kind": "saved", "params": {"amount": 1000}, "opens": "savings"}
    assert less == {
        "kind": "month_less",
        "params": {"category": "hobbies", "label": "Hobbies", **MONTH, "amount": -26.09},
        "opens": "category",
    }
    assert found["watch"] == [
        {"kind": "late", "params": {"name": "Blinkfone", "days": 2, "amount": 24}, "opens": "bills"},
        {"kind": "questions", "params": {"count": 3}, "opens": "accounts"},
    ]


def test_a_day_the_bank_hasnt_reported_neither_counts_nor_ends_the_streak() -> None:
    waiting = replace(INPUTS, reported=YESTERDAY - timedelta(days=1), spent={**INPUTS.spent, YESTERDAY: 0})
    assert insights.streak(waiting) == 4
    assert [day["known"] for day in insights.evaluate(waiting)["days"]] == [True] * 6 + [False]
    # Nor does today, whatever it cost.
    assert insights.streak(replace(INPUTS, spent={**INPUTS.spent, TODAY: 500})) == 5


def test_the_streak_can_be_longer_than_a_week_and_stops_where_history_does() -> None:
    assert insights.streak(replace(INPUTS, spent={}, since=TODAY - timedelta(days=20))) == 20
    assert insights.streak(replace(INPUTS, spent={YESTERDAY: 90.0}, since=YESTERDAY)) == 1
    assert insights.streak(replace(INPUTS, spent={YESTERDAY: 90.01})) == 0
    assert insights.streak(replace(INPUTS, usual_per_day=None)) == 0


@pytest.mark.parametrize("since", [None, TODAY])
def test_a_new_household_has_nothing_to_say(since: date | None) -> None:
    new = replace(
        INPUTS, since=since, spent={}, usual_per_day=None, saved=0, dues=(), questions=0, table=_table({"hobbies": (0,)})
    )
    found = insights.evaluate(new)
    if since is None:
        assert found is None
    else:
        assert (found["streak"], found["good"], found["watch"]) == (0, [], [])
        assert not any(day["known"] for day in found["days"])


def test_the_first_day_of_a_month() -> None:
    first = date(2031, 3, 1)
    months = _table({"hobbies": HOBBIES, "food": (*(400,) * 12, 410), "eenmalig": (*(10,) * 12, 900)}, first)
    found = insights.evaluate(replace(INPUTS, today=first, reported=first - timedelta(days=1), dues=(), table=months))
    assert found["days"][-1] == {"date": "2031-02-28", "spent": 46.18, "known": True}
    assert found["good"][1]["params"]["month"] == "2031-02"
    more, asked = found["watch"]
    assert (more["kind"], asked["kind"]) == ("month_more", "questions")
    # More than a whole usual month after one day; a one-off is never usual.
    assert more["params"] == {
        "category": "food", "label": "Food", "month": "2031-03", "start": "2031-03-01", "end": "2031-03-01", "amount": 10,
    }  # fmt: skip


def test_what_to_watch_has_an_order_and_two_places() -> None:
    rent = fc.FixedCost("Landlord Co", None, 7, 422.5)
    halves = [fc.Due(rent, date(2031, 2, 7), "late", days_late=24)] * 2
    found = insights.watch(replace(INPUTS, dues=(PHONE, *halves), short=93.1))
    assert [(line["params"]["name"], line["params"]["amount"]) for line in found] == [("Landlord Co", 845), ("Blinkfone", 24)]
    late, short = insights.watch(replace(INPUTS, short=93.1))
    assert (late["kind"], short) == (
        "late",
        {"kind": "bills_short", "params": {"amount": 93.1, "date": "2031-03-21"}, "opens": "bills"},
    )


def test_nothing_less_than_usual_and_nothing_saved() -> None:
    assert insights.good(replace(INPUTS, saved=-50, table=_table({"hobbies": (10, 20, 0)}))) == []
    # Without a full month there is no usual one.
    assert insights.good(replace(INPUTS, saved=0, table=_table({"hobbies": (10,)}))) == []
