"""How much is worked out again: counted, not timed. A bank read may only cost what
changed, and whatever a kept result was made from throws it away when it changes."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Callable
import functools
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.fibbers_bridge.bank.coordinator import BankCoordinator
from custom_components.fibbers_bridge.const import DOMAIN
from custom_components.fibbers_bridge.finance import fixed_costs, rules, transactions
from custom_components.fibbers_bridge.finance.classify import Sorting
from custom_components.fibbers_bridge.household.coordinator import HouseholdCoordinator
from homeassistant.core import HomeAssistant

from . import sample_household as sample
from .conftest import add_subentry, later, refresh, set_household, setup, subentries
from .household_data import raw


@pytest.fixture
async def household(
    hass: HomeAssistant, pem: str, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(sample.NOW)
    fake_client.transactions = sample.payments()
    fake_client.balances = sample.balances()
    await setup(hass, sample.add_entries(hass, pem))
    await later(hass, freezer, 2)
    await later(hass, freezer, 1.5)  # past the hour after the read of 13:00


@pytest.fixture
def count(monkeypatch) -> Counter[str]:
    """How often each of these is called."""
    calls: Counter[str] = Counter()

    def watch(owner: Any, name: str) -> None:
        inner: Callable[..., Any] = getattr(owner, name)

        @functools.wraps(inner)
        def counted(*args: Any, **kwargs: Any) -> Any:
            calls[name] += 1
            return inner(*args, **kwargs)

        monkeypatch.setattr(owner, name, counted)

    watch(Sorting, "sort")
    watch(transactions, "to_item")
    watch(fixed_costs, "named")
    watch(BankCoordinator, "_derive")
    watch(HouseholdCoordinator, "_compute")
    watch(HouseholdCoordinator, "_derive")
    return calls


async def test_a_read_only_works_out_what_changed(
    hass: HomeAssistant, household, fake_client, count: Counter[str]
) -> None:
    fake_client.transactions["uid-joint"].append(
        raw(-12.5, "2031-03-03", "Daily Basket", ref="new")
    )
    compiled = rules.keyword_pattern.cache_info().misses, rules._any_of.cache_info().misses
    await refresh(hass)
    assert hass.states.get("sensor.household_day_budget").attributes["today"]["spent"] == 12.5
    # One payment is sorted and shown, the household computes once for the two banks.
    assert (count["sort"], count["to_item"], count["_compute"]) == (1, 1, 1)
    # Which payments are which bill once, not once per day.
    assert count["named"] == 1
    # Two banks, today twice at most and the seven days nobody kept a budget for.
    assert count["_derive"] <= 2 + 2 + 7
    assert (
        rules.keyword_pattern.cache_info().misses,
        rules._any_of.cache_info().misses,
    ) == compiled


async def test_a_read_without_anything_new_sorts_nothing(
    hass: HomeAssistant, household, count: Counter[str]
) -> None:
    await refresh(hass)
    assert (count["sort"], count["to_item"]) == (0, 0)


async def test_the_past_days_leave_room_for_other_work(
    hass: HomeAssistant, household, fake_client, monkeypatch
) -> None:
    """Home Assistant gets its turn between two days that are worked out again."""
    happened: list[str] = []
    derive = HouseholdCoordinator._derive

    def recorded(self: HouseholdCoordinator, *args: Any, **kwargs: Any) -> Any:
        happened.append("past day" if kwargs.get("as_of") else "today")
        return derive(self, *args, **kwargs)

    async def other_work() -> None:
        while True:
            happened.append("other")
            await asyncio.sleep(0)

    monkeypatch.setattr(HouseholdCoordinator, "_derive", recorded)
    fake_client.transactions["uid-joint"].append(
        raw(-12.5, "2031-03-03", "Daily Basket", ref="new")
    )
    other = asyncio.create_task(other_work())
    try:
        await hass.services.async_call(DOMAIN, "bank_refresh", {}, blocking=True)
    finally:
        other.cancel()
    assert happened.count("past day") == 7
    assert ("past day", "past day") not in zip(happened, happened[1:])
    # The answer of the action comes when the household is up to date.
    assert hass.states.get("sensor.household_day_budget").attributes["today"]["spent"] == 12.5


async def shown(hass: HomeAssistant, search: str = "") -> list[dict[str, Any]]:
    fields = {"start_date": "2030-12-01", **({"search": search} if search else {})}
    found = await hass.services.async_call(
        DOMAIN, "bank_transactions", fields, blocking=True, return_response=True
    )
    return found["transactions"]


async def test_other_settings_sort_everything_again(hass: HomeAssistant, household) -> None:
    assert {row["category"] for row in await shown(hass, "daily basket")} == {"overig"}
    await add_subentry(
        hass, "category", "Food", key="food", keywords=["daily basket"], icon="", order=1
    )
    assert {
        (row["category"], row["category_label"]) for row in await shown(hass, "daily basket")
    } == {("food", "Food")}
    (food,) = subentries(hass, "category")
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    hass.config_entries.async_update_subentry(entry, food, title="Groceries")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert {row["category_label"] for row in await shown(hass, "daily basket")} == {"Groceries"}
    await add_subentry(
        hass, "amount_rule", "x", category="overig", keywords=["daily basket"], amounts=[120.0]
    )
    assert {
        row["category"] for row in await shown(hass, "daily basket") if row["amount"] == -120
    } == {"overig"}


async def test_an_own_account_and_its_name_sort_everything_again(
    hass: HomeAssistant, household
) -> None:
    before = hass.states.get("sensor.household_day_budget").attributes["calculation"]["lines"]
    assert "own_accounts" not in [line["key"] for line in before]
    added = await add_subentry(hass, "own_account", "Basket", match=["daily basket"])
    assert {row["kind"] for row in await shown(hass, "daily basket")} == {"transfer"}
    lines = hass.states.get("sensor.household_day_budget").attributes["calculation"]["lines"]
    assert "own_accounts" in [line["key"] for line in lines]
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    hass.config_entries.async_remove_subentry(entry, added.subentry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert {row["kind"] for row in await shown(hass, "daily basket")} == {"expense"}
    assert (
        hass.states.get("sensor.household_day_budget").attributes["calculation"]["lines"] == before
    )
    await set_household(hass, joint_account_name="Ours")
    assert {row["account"] for row in await shown(hass, "daily basket")} == {"Ours"}


async def test_a_category_by_hand_and_back(hass: HomeAssistant, household) -> None:
    row = (await shown(hass, "daily basket"))[0]
    for category, expected in (("uitjes", ("uitjes", "override")), (None, ("overig", "rule"))):
        fields = {"transaction_id": row["id"], "category": category}
        await hass.services.async_call(DOMAIN, "bank_set_category", fields, blocking=True)
        await hass.async_block_till_done(wait_background_tasks=True)
        now = next(one for one in await shown(hass, "daily basket") if one["id"] == row["id"])
        assert (now["category"], now["category_source"]) == expected


async def test_a_bill_by_hand_and_a_payment_the_bank_changed(
    hass: HomeAssistant, household, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    fake_client.transactions["uid-joint"].append(raw(-18, "2031-02-25", "Example Gym", ref="gym"))
    await refresh(hass)

    def bills() -> list[str]:
        attributes = hass.states.get("sensor.household_day_budget").attributes
        return [due["name"] for due in attributes["fixed_costs_due"] if due["status"] == "paid"]

    assert "Gym" not in bills()
    await add_subentry(hass, "fixed_cost", "Gym", match="Example Gym", day=25, amount=18.0)
    assert "Gym" in bills()
    # The same payment under another name, a day later.
    fake_client.transactions["uid-joint"][-1] = raw(-18, "2031-02-26", "Example Shop", ref="gym")
    await later(hass, freezer, 2)
    await refresh(hass)
    assert "Gym" not in bills()
    assert await shown(hass, "example gym") == []
    (row,) = await shown(hass, "example shop")
    assert (row["date"], row["amount"]) == ("2031-02-26", -18)
