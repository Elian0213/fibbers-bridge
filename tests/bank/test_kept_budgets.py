"""The day budgets that are kept: which one, and when they are thrown away."""

from __future__ import annotations

import logging
from pathlib import Path
import sqlite3
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.fibbers_bridge.bank.store import MIGRATIONS, TransactionStore
from custom_components.fibbers_bridge.const import DOMAIN
from homeassistant.core import HomeAssistant

from . import sample_household as sample
from .conftest import add_subentry, later, set_household, setup
from .household_data import raw

LOGGER = "custom_components.fibbers_bridge.household.coordinator"


@pytest.fixture
async def household(
    hass: HomeAssistant, pem: str, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    """The sample household from Monday 3 to Thursday 6 March, with a budget kept on each day."""
    freezer.move_to(sample.NOW)
    fake_client.transactions = sample.payments()
    fake_client.balances = sample.balances()
    await setup(hass, sample.add_entries(hass, pem))
    for _ in range(3):
        await later(hass, freezer, 24)


def week(hass: HomeAssistant) -> dict[str, tuple[float, str]]:
    """{day: (budget, source)} of this week up to today."""
    days = hass.states.get("sensor.household_day_budget").attributes["this_week"]["days"]
    return {
        day["date"]: (day["budget"], day["budget_source"])
        for day in days
        if day["spent"] is not None
    }


def sources(hass: HomeAssistant) -> list[str]:
    return [source for _, source in week(hass).values()]


def stored(hass: HomeAssistant) -> dict[str, float]:
    with sqlite3.connect(hass.config.path("fibbers_bridge.db")) as conn:
        return dict(conn.execute("SELECT date, budget FROM budget_history").fetchall())


async def change_bank(hass: HomeAssistant, entry_id: str, **options: Any) -> None:
    entry = hass.config_entries.async_get_entry(entry_id)
    hass.config_entries.async_update_entry(entry, options={**entry.options, **options})
    await hass.async_block_till_done(wait_background_tasks=True)


async def restart(hass: HomeAssistant, **options: Any) -> None:
    """Everything off, Sam's bank set to `options`, and on again."""
    entries = hass.config_entries.async_entries(DOMAIN)
    for entry in entries:
        await hass.config_entries.async_unload(entry.entry_id)
    await change_bank(hass, "entry-sam", **options)
    for entry in entries:
        await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_every_day_is_kept(hass: HomeAssistant, household) -> None:
    assert sources(hass) == ["kept", "kept", "kept", "plan"]
    assert list(stored(hass)) == ["2031-03-03", "2031-03-04", "2031-03-05", "2031-03-06"]


@pytest.mark.parametrize(
    "options",
    [
        {"account_roles": {"hash-joint": "person"}},
        {"income_match": "harbor cafe, other work"},
        {"payday_day": 24},
        {"allowance_match": ""},
    ],
    ids=["a role", "an income's keywords", "the period's end", "an allowance"],
)
async def test_other_settings_of_a_bank_rebuild_the_period(
    hass: HomeAssistant, household, caplog, options: dict[str, Any]
) -> None:
    caplog.set_level(logging.INFO, LOGGER)
    await change_bank(hass, "entry-sam", **options)
    assert sources(hass) == ["reconstructed"] * 3 + ["plan"]
    assert list(stored(hass)) == ["2031-03-06"]
    said = [
        record.getMessage()
        for record in caplog.records
        if "worked out again" in record.getMessage()
    ]
    assert len(said) == 1 and "2031-02-21" in said[0]


async def test_a_fixed_cost_rebuilds_the_period_with_it(hass: HomeAssistant, household) -> None:
    before = week(hass)
    await add_subentry(hass, "fixed_cost", "Example Gym", match="Example Gym", day=10, amount=180.0)
    after = week(hass)
    assert [source for _, source in after.values()] == ["reconstructed"] * 3 + ["plan"]
    # 180 over the 18 days there were left on the 3rd.
    assert after["2031-03-03"][0] == pytest.approx(before["2031-03-03"][0] - 10, abs=0.01)
    # Nobody saw those budgets, so last week isn't judged by them.
    kept = hass.states.get("sensor.household_day_budget").attributes["last_week"]["days_kept"]
    assert kept == 0


async def test_days_from_before_last_week_are_rebuilt_too(
    hass: HomeAssistant, household, freezer: FrozenDateTimeFactory
) -> None:
    for _ in range(12):
        await later(hass, freezer, 24)
    await add_subentry(hass, "fixed_cost", "Example Gym", match="Example Gym", day=19, amount=18.0)
    found = await hass.services.async_call(
        DOMAIN, "bank_day_budget", {"date": "2031-03-04"}, blocking=True, return_response=True
    )
    assert found["today"]["budget"] is not None
    assert found["this_week"]["days"][1]["budget_source"] == "reconstructed"


async def test_a_new_salary_only_starts_its_own_period_again(
    hass: HomeAssistant, household, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    for _ in range(15):
        await later(hass, freezer, 24)
    fake_client.transactions["uid-sam"].append(raw(1710, "2031-03-21", "Harbor Cafe", text="Wages"))
    await later(hass, freezer, 9)
    assert (
        hass.states.get("sensor.household_day_budget").attributes["period"]["start"] == "2031-03-21"
    )
    assert sources(hass) == ["kept"] * 4 + ["plan"]


async def test_choosing_what_to_save_keeps_the_budget_of_the_start_of_the_day(
    hass: HomeAssistant, household, freezer: FrozenDateTimeFactory
) -> None:
    before = week(hass)
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.household_save_this_period", "value": 0},
        blocking=True,
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert week(hass)["2031-03-06"][0] > before["2031-03-06"][0]
    await later(hass, freezer, 24)
    assert {day: budget for day, (budget, _) in week(hass).items() if day in before} == {
        day: budget for day, (budget, _) in before.items()
    }
    assert sources(hass) == ["kept"] * 4 + ["plan"]


async def test_the_day_starts_once_yesterday_is_known(
    hass: HomeAssistant, household, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    await later(hass, freezer, 20)  # read at 23:00
    await later(hass, freezer, 1.02)  # just after midnight, no read due
    waiting = stored(hass)["2031-03-07"]
    fake_client.transactions["uid-joint"].append(
        raw(-150, "2031-03-06", "Daily Basket", ref="evening")
    )
    fake_client.balances = sample.balances({"uid-joint": -150})
    await later(hass, freezer, 9)
    assert stored(hass)["2031-03-07"] == pytest.approx(waiting - 150 / 14, abs=0.01)


async def test_a_restart_without_changes_keeps_them(hass: HomeAssistant, household) -> None:
    before = stored(hass)
    await restart(hass)
    assert sources(hass) == ["kept"] * 3 + ["plan"]
    assert stored(hass) == before


async def test_a_change_while_home_assistant_was_down_is_noticed(
    hass: HomeAssistant, household
) -> None:
    await restart(hass, payday_day=24)
    assert sources(hass) == ["reconstructed"] * 3 + ["plan"]
    assert list(stored(hass)) == ["2031-03-06"]


async def test_budgets_without_a_record_of_their_settings_are_rebuilt_once(
    hass: HomeAssistant, household
) -> None:
    """Version 0.9.0 kept budgets without one, wrong ones too."""
    entries = hass.config_entries.async_entries(DOMAIN)
    for entry in entries:
        await hass.config_entries.async_unload(entry.entry_id)
    with sqlite3.connect(hass.config.path("fibbers_bridge.db")) as conn:
        conn.execute("DELETE FROM budget_basis")
        conn.execute("UPDATE budget_history SET budget = 999")
        conn.execute("INSERT INTO budget_history VALUES ('2031-02-20', 40.0)")
    conn.close()
    for entry in entries:
        await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert sources(hass) == ["reconstructed"] * 3 + ["plan"]
    assert 999 not in [budget for budget, _ in week(hass).values()]
    # The period before is history; from now on nothing is thrown away again.
    kept = stored(hass)
    assert list(kept) == ["2031-02-20", "2031-03-06"]
    await restart(hass)
    assert stored(hass) == kept


async def test_half_a_household_throws_nothing_away(hass: HomeAssistant, household) -> None:
    before = stored(hass)
    assert await hass.config_entries.async_unload("entry-robin")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert stored(hass) == before
    await hass.config_entries.async_setup("entry-robin")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert sources(hass) == ["kept"] * 3 + ["plan"]


async def test_another_goal_changes_nothing_kept(hass: HomeAssistant, household) -> None:
    await set_household(hass, goal_amount=20_000)
    assert sources(hass) == ["kept"] * 3 + ["plan"]


async def test_the_database_of_the_version_before(tmp_path: Path) -> None:
    path = tmp_path / "fibbers_bridge.db"
    with sqlite3.connect(path) as conn:
        for sql in (sql for step in MIGRATIONS[:4] for sql in step):
            conn.execute(sql)
        conn.execute("INSERT INTO budget_history VALUES ('2031-03-02', 40.0)")
        conn.execute("INSERT INTO not_own VALUES ('abc')")
        conn.execute("PRAGMA user_version = 4")
    conn.close()
    db = TransactionStore(str(path))
    await db.async_open()
    assert await db.async_budget_basis() is None
    assert await db.async_budgets() == {"2031-03-02": 40.0}
    await db.async_set_budget("2031-03-03", 30.0)
    await db.async_set_budget_basis("first")
    assert await db.async_budgets() == {"2031-03-02": 40.0, "2031-03-03": 30.0}
    await db.async_set_budget_basis("second", "2031-03-03")
    assert (await db.async_budget_basis(), await db.async_budgets()) == (
        "second",
        {"2031-03-02": 40.0},
    )
    await db.async_close()
