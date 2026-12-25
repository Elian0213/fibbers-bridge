"""What to move next, to savings and to an account that runs short."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
from typing import Any

import pytest

from custom_components.fibbers_bridge.finance import moves
from custom_components.fibbers_bridge.finance.moves import Expected, Short

EXAMPLES = json.loads(
    (Path(__file__).parent / "data" / "plan_page.json").read_text(encoding="utf-8")
)
TODAY, LAST = date(2031, 3, 3), date(2031, 3, 20)


def d(day: int) -> date:
    return date(2031, 3, day)


def short(
    balance: float, out: list[tuple[int, float]], into: list[tuple[int, float]] = ()
) -> Short | None:
    """The one account "Joint", with (day, amount) of what goes out and comes in."""
    found = moves.short(
        {"Joint": balance},
        [Expected("Joint", d(day), amount) for day, amount in out],
        [Expected("Joint", d(day), amount) for day, amount in into],
        TODAY,
        LAST,
    )
    return found[0] if found else None


def row(day: str, amount: float = 600, done: bool = False) -> dict[str, Any]:
    return {"date": day, "amount": amount, "done": done, "after": 0}


@pytest.mark.parametrize(
    ("change", "answer"), [({}, "moves"), ({"Robin": 10}, "moves_when_robin_has_10")]
)
def test_the_examples(change: dict[str, float], answer: str) -> None:
    home = EXAMPLES["household"]

    def expected(one: dict[str, Any]) -> Expected:
        return Expected(one["account"], date.fromisoformat(one["date"]), one["amount"])

    found = moves.short(
        {**home["accounts"], **change},
        [expected(one) for one in [*home["unpaid_fixed_costs"], home["still_to_save"]]],
        [expected(one) for one in home["expected_income"]],
        date.fromisoformat(home["today"]),
        date.fromisoformat(home["period_end"]),
    )
    plan = [{**one, "done": False} for one in EXAMPLES["savings"]["plan"]]
    lowest = {one["account"]: one["lowest"] for one in EXAMPLES[answer] if "lowest" in one}
    assert {one.account: one.lowest for one in found} == lowest
    expected = [
        {**{k: v for k, v in one.items() if k != "lowest"}, "from": None}
        for one in EXAMPLES[answer]
    ]
    assert moves.upcoming(plan, found) == expected


def test_an_account_that_ends_on_zero_is_not_short() -> None:
    assert short(100, [(5, 60), (9, 40)]) is None
    assert short(100, [(5, 60), (9, 40.01)]) == Short("Joint", d(8), -0.01)


@pytest.mark.parametrize(
    ("lowest", "amount"), [(-0.01, 10), (-10, 10), (-10.01, 20), (-99.99, 100), (-300, 300)]
)
def test_the_amount_is_a_whole_ten_up(lowest: float, amount: int) -> None:
    assert Short("Joint", TODAY, lowest).amount == amount


def test_one_move_covers_the_lowest_point_the_day_before_the_first() -> None:
    assert short(50, [(10, 60), (15, 25)], [(12, 5)]) == Short("Joint", d(9), -30)


def test_a_late_cost_goes_today_and_the_move_is_never_before_today() -> None:
    late = [Expected("Joint", date(2031, 2, 27), 60)]
    assert moves.short({"Joint": 50}, late, [], TODAY, LAST) == [Short("Joint", TODAY, -10)]
    assert short(50, [(3, 60)]) == short(50, [(4, 60)]) == Short("Joint", TODAY, -10)
    assert short(-5, []) == Short("Joint", TODAY, -5)


def test_an_income_helps_from_the_day_after_its_costs() -> None:
    assert short(50, [(10, 60)], [(9, 20)]) is None
    assert short(50, [(10, 60)], [(10, 20)]) == Short("Joint", d(9), -10)
    assert short(50, [(10, 60)], [(11, 20)]) == Short("Joint", d(9), -10)
    assert short(50, [(10, 60)], [(3, 20)]) is None  # expected today


def test_a_late_income_is_not_counted_on() -> None:
    assert short(50, [(10, 60)], [(2, 500)]) == Short("Joint", d(9), -10)


def test_the_last_day_of_the_period_counts_and_the_next_does_not() -> None:
    assert short(50, [(20, 60)]) == Short("Joint", d(19), -10)
    assert short(50, [(21, 60)]) is None


def test_an_unknown_account_is_left_out() -> None:
    out = [Expected(None, d(5), 900), Expected("Elsewhere", d(5), 900), Expected("Sam", d(5), 40)]
    assert moves.short({"Joint": 10, "Sam": 10}, out, [], TODAY, LAST) == [Short("Sam", d(4), -30)]


def test_what_left_the_balance_already_is_not_expected_again() -> None:
    sam, joint = Expected("Sam", d(5), 40), Expected("Joint", d(4), 40)
    assert moves.without([joint, sam], [("Sam", 40)]) == [joint]
    # Another account paid as much: in doubt it stays.
    assert moves.without([joint], [("Sam", 40)]) == [joint]
    # One amount takes away one cost.
    assert moves.without([sam, sam], [("Sam", 40)]) == [sam]
    assert moves.without([joint, sam], [("Sam", 39)]) == [joint, sam]


def test_on_one_day_the_account_comes_first() -> None:
    found = moves.upcoming([row("2031-03-07", 350)], [Short("Joint", d(7), -5)])
    assert [(one["date"], one["to"]) for one in found] == [
        ("2031-03-07", "account"),
        ("2031-03-07", "savings"),
    ]


def test_what_is_done_is_no_move_and_without_a_goal_only_the_accounts_are() -> None:
    assert [
        one["date"] for one in moves.upcoming([row("2031-02-26", done=True), row("2031-03-07")], [])
    ] == ["2031-03-07"]
    assert [one["to"] for one in moves.upcoming([], [Short("Joint", d(7), -5)])] == ["account"]
    assert moves.upcoming([], []) == []


def test_an_account_that_runs_short_never_drops_off() -> None:
    plan = [row(f"2031-03-{day:02d}") for day in (4, 5, 6, 7, 8)]
    late = [Short("Sam", d(18), -5), Short("Joint", d(19), -5)]
    found = moves.upcoming(plan, late)
    assert [(one["date"][-2:], one["account"]) for one in found] == [
        ("04", None),
        ("05", None),
        ("18", "Sam"),
        ("19", "Joint"),
    ]
    # More of them than the limit: all of them, and no savings.
    many = [Short(str(n), d(10 + n), -5) for n in range(5)]
    assert [one["account"] for one in moves.upcoming(plan, many)] == ["0", "1", "2", "3", "4"]


def test_what_is_ready_goes_back_the_day_before_as_one_move() -> None:
    ready = [
        Expected("Joint", d(7), 422.5),
        Expected("Joint", d(7), 77.5),
        Expected("Sam", d(7), 5),
        Expected(None, d(7), 9),
    ]
    assert moves.set_aside(ready, TODAY) == [Expected("Joint", d(6), 500), Expected("Sam", d(6), 5)]
    # Never before today: a late one and tomorrow's are both today's.
    late = [Expected("Joint", d(1), 10), Expected("Joint", d(4), 20), Expected("Joint", d(9), 0)]
    assert moves.set_aside(late, TODAY) == [Expected("Joint", TODAY, 30)]


def test_what_is_ready_comes_first_and_never_drops_off() -> None:
    ready = [Expected("Joint", d(6), 845)]
    found = moves.upcoming([row("2031-03-06")], [Short("Joint", d(6), -155)], ready, "Buffer")
    assert [(one["to"], one["from"], one["amount"]) for one in found] == [
        ("account", "Buffer", 845), ("account", None, 160), ("savings", None, 600),
    ]  # fmt: skip
    many = [Expected("Joint", d(day), 1) for day in range(4, 10)]
    assert len(moves.upcoming([row("2031-03-06")], [Short("Sam", d(6), -5)], many, "Buffer")) == 7
