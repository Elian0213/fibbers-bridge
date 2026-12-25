"""`fibbers_bridge/days` on the household of `sample_household`, read on Monday 3 March 2031 at
noon in the time zone of the tests: Sam was paid on Friday 21 February."""

from __future__ import annotations

from datetime import date, timedelta
import sqlite3
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.fibbers_bridge.const import DOMAIN
from homeassistant.core import HomeAssistant

from . import sample_household as sample
from .conftest import add_subentry, admin_client, later, refresh, setup, ws_call
from .household_data import raw
from .test_booked_later import card

FIELDS = {
    "date",
    "spent",
    "complete",
    "budget",
    "budget_source",
    "within",
    "categories",
    "unbooked",
}


@pytest.fixture
async def household(
    hass: HomeAssistant, pem: str, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(sample.NOW)
    fake_client.transactions = sample.payments()
    fake_client.balances = sample.balances()
    await setup(hass, sample.add_entries(hass, pem))


@pytest.fixture
async def client(hass: HomeAssistant, household, hass_ws_client, hass_read_only_user):
    """A call by a user who is no admin; on its own connection, as one doesn't outlive a jump in time."""

    async def call(command: str, **fields: Any) -> dict[str, Any]:
        connection = await admin_client(hass, hass_ws_client, hass_read_only_user)
        answer = await ws_call(connection, {"type": f"{DOMAIN}/{command}", **fields})
        await connection.close()
        return answer

    return call


async def ask(client, start: str, end: str) -> dict[str, Any]:
    """Any logged-in user may."""
    return await client("days", start=start, end=end)


async def days(client, start: str, end: str) -> dict[str, dict[str, Any]]:
    answer = await ask(client, start, end)
    assert answer["success"], answer
    return {day["date"]: day for day in answer["result"]["days"]}


def attributes(hass: HomeAssistant) -> dict[str, Any]:
    return hass.states.get("sensor.household_day_budget").attributes


def stored(hass: HomeAssistant) -> list[tuple[str, float, int]]:
    with sqlite3.connect(hass.config.path("fibbers_bridge.db")) as conn:
        return conn.execute(
            "SELECT start, per_day, settled FROM period_plans ORDER BY start"
        ).fetchall()


async def same_as_the_circles(hass: HomeAssistant, client) -> int:
    """Every day of this pay period the page shows, how many there were."""
    circles = attributes(hass)["insights"]["days"]
    found = await days(client, circles[0]["date"], circles[-1]["date"])
    assert len(found) == len(circles)
    for circle in circles:
        day = found[circle["date"]]
        assert (day["spent"], day["complete"], day["within"]) == (
            circle["spent"],
            circle["known"],
            circle["within"],
        )
    return len(circles)


async def test_every_day_of_this_period_is_as_the_circles_have_it(
    hass: HomeAssistant, client, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    """Day after day until payday, with days in, over and just at the plan and one with a refund."""
    plan = attributes(hass)["insights"]["plan"]["per_day"]
    spends = [plan, plan + 0.4, plan + 0.6, 12.0, -9.5, 0.0, 140.0]
    seen = await same_as_the_circles(hass, client)
    results = set()
    for n in range(16):
        day = date(2031, 3, 3) + timedelta(days=n)
        amount = round(spends[n % len(spends)], 2)
        if amount:
            fake_client.transactions["uid-joint"].append(
                raw(-amount, day.isoformat(), "Daily Basket", ref=f"day-{n}")
            )
        await later(hass, freezer, 24)
        seen += await same_as_the_circles(hass, client)
        results |= {circle["within"] for circle in attributes(hass)["insights"]["days"]}
    assert seen == 17 * 7 and results == {True, False}


async def test_the_same_amounts_as_last_week(hass: HomeAssistant, client) -> None:
    week = attributes(hass)["last_week"]
    found = await days(client, week["start"], week["end"])
    assert {day: one["spent"] for day, one in found.items()} == {
        day["date"]: day["spent"] for day in week["days"]
    }
    assert all(set(one) == FIELDS for one in found.values())


async def test_the_budget_is_the_plan_of_the_period(hass: HomeAssistant, client) -> None:
    plan = attributes(hass)["insights"]["plan"]["per_day"]
    found = await days(client, "2031-02-19", "2031-02-23")
    # Nobody kept the plan of the period before: it isn't worked out afterwards.
    assert [(one["budget"], one["budget_source"], one["within"]) for one in found.values()] == [
        (None, None, None), (None, None, None), (plan, "plan", False), (plan, "plan", False), (plan, "plan", False),
    ]  # fmt: skip
    # Another day budget changes nothing: these days don't use it.
    with sqlite3.connect(hass.config.path("fibbers_bridge.db")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM budget_history").fetchone()[0] >= 1


async def test_the_categories_add_up_with_a_refund(
    hass: HomeAssistant, client, fake_client, freezer
) -> None:
    await add_subentry(
        hass, "category", "Food", key="food", keywords=["daily basket"], icon="", order=1
    )
    fake_client.transactions["uid-joint"] += [
        raw(-20.15, "2031-03-02", "Example Tools", ref="tools"),
        raw(7.05, "2031-03-02", "Daily Basket", ref="back"),
    ]
    await later(hass, freezer, 9)
    day = (await days(client, "2031-03-02", "2031-03-02"))["2031-03-02"]
    assert day["categories"] == [
        {"category": "food", "label": "Food", "amount": 76.25},
        {"category": "overig", "label": "Overig", "amount": 20.15},
    ]
    assert day["spent"] == 96.4 and day["unbooked"] == 0


async def test_a_refund_larger_than_the_spending(
    hass: HomeAssistant, client, fake_client, freezer
) -> None:
    await add_subentry(
        hass, "category", "Food", key="food", keywords=["daily basket"], icon="", order=1
    )
    fake_client.transactions["uid-joint"].append(raw(100, "2031-03-02", "Daily Basket", ref="back"))
    await later(hass, freezer, 9)
    day = (await days(client, "2031-03-02", "2031-03-02"))["2031-03-02"]
    assert day["spent"] == -16.7 == day["categories"][0]["amount"]


async def test_what_is_not_booked_yet_is_part_of_the_day(
    hass: HomeAssistant, client, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    for _ in range(4):
        await later(hass, freezer, 24)
    today = "2031-03-07"
    fake_client.transactions["uid-joint"].append(raw(-8, today, "Daily Basket", ref="today"))
    fake_client.balances = sample.balances({"uid-joint": -45})
    await later(hass, freezer, 1.5)
    day = (await days(client, today, today))[today]
    assert attributes(hass)["unbooked"]["today"] == 37
    assert (day["spent"], day["unbooked"], day["complete"], day["within"]) == (45, 37, False, None)
    assert sum(one["amount"] for one in day["categories"]) + day["unbooked"] == day["spent"]
    # And the day after it's still what the circle has.
    await later(hass, freezer, 19)  # 09:30, before the bank has booked it
    await same_as_the_circles(hass, client)
    assert (await days(client, today, today))[today]["complete"] is False


async def test_a_day_without_spending_and_one_that_is_not_over(
    hass: HomeAssistant, client, freezer
) -> None:
    found = await days(client, "2031-02-20", "2031-03-03")
    assert (found["2031-02-20"]["spent"], found["2031-02-20"]["categories"]) == (0, [])
    today = found["2031-03-03"]
    assert (today["complete"], today["within"], today["spent"]) == (False, None, 0)


async def test_a_plan_of_nothing_is_no_budget(
    hass: HomeAssistant, client, fake_client, freezer
) -> None:
    fake_client.balances = sample.balances({"uid-sam": -4000})
    await later(hass, freezer, 9)
    assert attributes(hass)["insights"]["plan"]["per_day"] == 0
    found = await days(client, "2031-02-24", "2031-03-02")
    assert {(one["budget"], one["budget_source"], one["within"]) for one in found.values()} == {
        (None, None, None)
    }
    await same_as_the_circles(hass, client)


async def test_the_plan_of_a_period_is_kept_once_it_is_over(
    hass: HomeAssistant, client, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    for _ in range(17):
        await later(hass, freezer, 24)
    last = attributes(hass)["insights"]["plan"]["per_day"]
    assert stored(hass) == [("2031-02-21", last, 0)]
    fake_client.transactions["uid-sam"].append(raw(1710, "2031-03-21", "Harbor Cafe", text="Wages"))
    freezer.move_to("2031-03-21T06:00:00-07:00")
    await later(hass, freezer, 0)
    await refresh(hass)
    assert attributes(hass)["period"]["start"] == "2031-03-21"
    # The last day isn't in yet: no verdict, and the plan isn't final.
    day = (await days(client, "2031-03-20", "2031-03-20"))["2031-03-20"]
    assert (day["budget"], day["within"]) == (last, None)
    assert stored(hass) == [("2031-02-21", last, 0)]
    await later(hass, freezer, 7.5)
    assert stored(hass)[0] == ("2031-02-21", last, 1)
    # Whatever comes in or changes after that, it stays; also after a restart.
    fake_client.transactions["uid-joint"].append(
        raw(-300, "2031-03-19", "Daily Basket", ref="late")
    )
    fake_client.balances = sample.balances({"uid-joint": -300})
    await add_subentry(hass, "fixed_cost", "Example Gym", match="Example Gym", day=10, amount=180.0)
    await later(hass, freezer, 24)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    found = await days(client, "2031-02-18", "2031-03-20")
    assert {one["budget"] for day, one in found.items() if day >= "2031-02-21"} == {last}
    assert {one["budget"] for day, one in found.items() if day < "2031-02-21"} == {None}
    assert found["2031-03-19"]["within"] is False


async def test_a_salary_that_is_two_days_late_makes_the_period_longer(
    hass: HomeAssistant, client, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    for _ in range(19):  # to 22 March
        await later(hass, freezer, 24)
    before = attributes(hass)["insights"]["plan"]["per_day"]
    fake_client.transactions["uid-sam"].append(raw(1710, "2031-03-23", "Harbor Cafe", text="Wages"))
    freezer.move_to("2031-03-23T00:00:30-08:00")
    await later(hass, freezer, 0)  # the day after, still without it
    await later(hass, freezer, 13.5)
    assert attributes(hass)["period"]["start"] == "2031-03-23"
    assert stored(hass)[0] == ("2031-02-21", before, 1)


@pytest.mark.parametrize(
    ("start", "end", "count"),
    [
        ("2031-02-25", "2031-03-03", 7),  # over a month
        ("2030-12-28", "2031-01-03", 7),  # over a year
        ("2031-01-01", "2031-01-31", 31),
        ("2030-12-18", "2030-12-24", 5),  # the first payment is of 20 December
        ("2030-11-01", "2030-11-07", 0),
    ],
)
async def test_a_range(client, start: str, end: str, count: int) -> None:
    answer = (await ask(client, start, end))["result"]
    assert (len(answer["days"]), answer["first_day"], answer["currency"]) == (
        count,
        "2030-12-20",
        "EUR",
    )
    if count:
        assert (
            answer["days"][0]["date"] == max(start, "2030-12-20")
            and answer["days"][-1]["date"] == end
        )


@pytest.mark.parametrize("changes", ["2031-03-09", "2031-11-02"])
async def test_the_days_the_clock_changes(
    hass, client, freezer: FrozenDateTimeFactory, changes: str
) -> None:
    freezer.move_to(f"{changes}T20:00:00+00:00")
    freezer.tick(timedelta(days=3))
    await later(hass, freezer, 0)
    middle = date.fromisoformat(changes)
    first, last = middle - timedelta(days=3), middle + timedelta(days=3)
    assert list(await days(client, first.isoformat(), last.isoformat())) == [
        (first + timedelta(days=n)).isoformat() for n in range(7)
    ]


@pytest.mark.parametrize(
    ("start", "end", "why"),
    [
        ("2031-01-01", "2031-02-01", "most 31 days"),
        ("2031-03-01", "2031-03-04", "after today"),
        ("2031-03-02", "2031-03-01", "before"),
    ],
)
async def test_a_range_it_refuses(client, start: str, end: str, why: str) -> None:
    answer = await ask(client, start, end)
    assert not answer["success"] and why in answer["error"]["message"]


async def test_the_payments_of_one_day(hass: HomeAssistant, client, fake_client, freezer) -> None:
    """The stored ones as `transactions` has them: what counts, and the fixed costs."""
    fake_client.transactions["uid-joint"] += [
        card(6.5, "2031-03-02", "2031-03-03", name="Noodle Bar", time="18:10"),
        raw(-24, "2031-03-02", "Blinkfone", text="Phone", ref="phone"),
        raw(-10, "2031-03-02", "To savings", iban=sample.IBANS["savings"], ref="saved"),
    ]
    await later(hass, freezer, 9)
    fake_client.calls.clear()
    answer = (await ask(client, "2031-03-02", "2031-03-02"))["result"]
    assert [one["title"] for one in answer["payments"]] == ["Noodle Bar", "Daily Basket"]
    assert [one["title"] for one in answer["fixed_costs"]] == ["Blinkfone"]
    assert -sum(one["amount"] for one in answer["payments"]) == pytest.approx(
        answer["days"][0]["spent"]
    )
    page = await client(
        "transactions", entity_id="sensor.example_bank_sam_joint_0103_balance", limit=500
    )
    rows = {row["id"]: row for row in page["result"]["transactions"]}
    for one in (*answer["payments"], *answer["fixed_costs"]):
        assert one == rows[one["id"]]
    # It reads no bank, and a longer range has no payments.
    assert fake_client.calls == []
    assert "payments" not in (await ask(client, "2031-03-01", "2031-03-02"))["result"]


async def test_the_payments_of_a_day_in_an_older_period(client) -> None:
    answer = (await ask(client, "2031-01-31", "2031-01-31"))["result"]
    assert [one["amount"] for one in answer["payments"]] == [-128.58]


async def test_a_user_who_is_no_admin_changes_nothing(client) -> None:
    answer = await client("set_category", transaction_id="x", category=None)
    assert answer["error"]["code"] == "unauthorized"
