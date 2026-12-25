"""When a day is complete, on the household of `sample_household`: Monday 3 March 2031 and the
days after it, in Amsterdam. The bank books card payments the next morning, after 05:00."""

from __future__ import annotations

from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.fibbers_bridge.bank.api import EnableBankingError
from custom_components.fibbers_bridge.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from . import sample_household as sample
from .conftest import later, refresh, setup
from .household_data import raw
from .test_booked_later import card

ENTRIES = ("entry-sam", "entry-robin")


@pytest.fixture
async def household(
    hass: HomeAssistant, pem: str, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    """Set up and read on Monday at 21:00."""
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    freezer.move_to("2031-03-03T21:00:00+01:00")
    fake_client.transactions = sample.payments()
    fake_client.balances = sample.balances()
    await setup(hass, sample.add_entries(hass, pem))


def budget(hass: HomeAssistant) -> dict[str, Any]:
    return hass.states.get("sensor.household_day_budget").attributes


def known(hass: HomeAssistant) -> tuple[Any, ...]:
    """What there is to say about yesterday: until when, its day and whether it counts."""
    now = budget(hass)
    day = next(d for d in now["insights"]["days"] if d["date"] == "2031-03-03")
    return now["reported_until"], now["yesterday"] and now["yesterday"]["spent"], day["known"]


async def read(hass: HomeAssistant, freezer: FrozenDateTimeFactory, moment: str) -> None:
    """A read of every bank at `moment`, by hand."""
    freezer.move_to(f"{moment}:00+01:00")
    await later(hass, freezer, 0)
    await refresh(hass)


UNKNOWN = ("2031-03-02", None, False)


async def test_a_read_in_the_night_says_nothing_about_yesterday(
    hass: HomeAssistant, household, freezer: FrozenDateTimeFactory
) -> None:
    before = budget(hass)["insights"]["plan"]["days"]
    await read(hass, freezer, "2031-03-04T04:11")
    assert known(hass) == UNKNOWN
    found = budget(hass)["insights"]
    assert found["plan"]["days"] == before  # one day later, and that day isn't in it
    assert found["streak"] == 0


async def test_a_round_up_of_the_night_does_not_either(
    hass: HomeAssistant, household, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    fake_client.transactions["uid-joint"].append(
        raw(-0.4, "2031-03-04", "Round-up", iban=sample.IBANS["savings"], text="04-03-2031 03:10")
    )
    await read(hass, freezer, "2031-03-04T04:11")
    assert known(hass) == UNKNOWN


async def test_a_payment_of_yesterday_booked_today_completes_it(
    hass: HomeAssistant, household, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    fake_client.transactions["uid-joint"].append(card(20, "2031-03-03", "2031-03-04"))
    fake_client.transactions["uid-robin"].append(card(5, "2031-03-03", "2031-03-04"))
    await read(hass, freezer, "2031-03-04T09:30")
    assert known(hass) == ("2031-03-03", 25, True)


async def test_one_that_is_only_on_the_savings_account_does_not(
    hass: HomeAssistant, household, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    for account in ("uid-savings", "uid-robin"):
        fake_client.transactions[account].append(card(5, "2031-03-03", "2031-03-04"))
    await read(hass, freezer, "2031-03-04T09:30")
    assert known(hass) == UNKNOWN


async def test_without_a_payment_noon_completes_it(
    hass: HomeAssistant, household, freezer: FrozenDateTimeFactory
) -> None:
    await read(hass, freezer, "2031-03-04T12:30")
    assert known(hass) == ("2031-03-03", 0, True)


async def test_the_bank_furthest_behind_counts(
    hass: HomeAssistant, household, fake_client, freezer: FrozenDateTimeFactory, monkeypatch
) -> None:
    await read(hass, freezer, "2031-03-04T04:00")
    ask = fake_client.get_balances

    async def robin_fails(self, uid: str):
        if uid == "uid-robin":
            raise EnableBankingError("down")
        return await ask(self, uid)

    monkeypatch.setattr(fake_client, "get_balances", robin_fails)
    await read(hass, freezer, "2031-03-04T12:30")
    assert known(hass) == UNKNOWN
    monkeypatch.setattr(fake_client, "get_balances", ask)
    await read(hass, freezer, "2031-03-04T13:45")
    assert known(hass) == ("2031-03-03", 0, True)


async def test_an_account_that_failed_holds_the_day_back(
    hass: HomeAssistant, household, fake_client, freezer: FrozenDateTimeFactory, monkeypatch
) -> None:
    """The other account's payment says the bank is done, but not what this one spent."""
    await read(hass, freezer, "2031-03-04T04:11")
    ask = fake_client.get_transactions

    async def joint_fails(self, uid: str, **kwargs):
        if uid == "uid-joint":
            raise EnableBankingError("closed for maintenance")
        return await ask(self, uid, **kwargs)

    monkeypatch.setattr(fake_client, "get_transactions", joint_fails)
    for account in ("uid-sam", "uid-robin"):
        fake_client.transactions[account].append(card(5, "2031-03-03", "2031-03-04"))
    await read(hass, freezer, "2031-03-04T09:30")
    assert known(hass) == UNKNOWN
    monkeypatch.undo()


async def test_a_stamp_with_only_a_day_counts_as_midnight(
    hass: HomeAssistant, household, freezer: FrozenDateTimeFactory
) -> None:
    await read(hass, freezer, "2031-03-04T12:30")
    for entry_id in ENTRIES:
        bank = hass.config_entries.async_get_entry(entry_id).runtime_data
        for account in bank._cache["accounts"].values():
            account["last_ok"] = account["last_ok"][:10]
            assert account["last_ok"] == "2031-03-04"
        bank.rederive()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert known(hass) == UNKNOWN


@pytest.mark.parametrize("restart", [False, True])
async def test_the_budget_of_the_night_changes_when_the_payments_come(
    hass: HomeAssistant, household, fake_client, freezer: FrozenDateTimeFactory, restart: bool
) -> None:
    await read(hass, freezer, "2031-03-04T04:11")
    night = budget(hass)["today"]["budget"]
    for account in ("uid-joint", "uid-robin"):
        fake_client.transactions[account].append(card(85, "2031-03-03", "2031-03-04"))
    fake_client.balances = sample.balances({"uid-joint": -85, "uid-robin": -85})
    if restart:  # the planned read of 09:00 is missed, so the start reads
        for entry_id in ENTRIES:
            await hass.config_entries.async_unload(entry_id)
        freezer.move_to("2031-03-04T10:00:00+01:00")
        for entry_id in ENTRIES:
            await hass.config_entries.async_setup(entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    else:
        await read(hass, freezer, "2031-03-04T09:30")
    morning = budget(hass)["today"]["budget"]
    assert morning == pytest.approx(night - 170 / 17, abs=0.02)
    # After that it stays, whatever today spends.
    fake_client.balances = sample.balances({"uid-joint": -385, "uid-robin": -85})
    fake_client.transactions["uid-joint"].append(
        card(300, "2031-03-04", "2031-03-04", time="11:00")
    )
    await read(hass, freezer, "2031-03-04T13:30")
    week = {day["date"]: day["budget"] for day in budget(hass)["this_week"]["days"]}
    assert week["2031-03-04"] == morning


async def test_how_many_payments_the_last_read_brought(
    hass: HomeAssistant, household, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    def new() -> int:
        return hass.states.get("sensor.example_bank_sam_last_sync").attributes["new_payments"]

    assert new() == sum(
        len(fake_client.transactions[f"uid-{name}"]) for name in ("sam", "joint", "savings")
    )
    await read(hass, freezer, "2031-03-04T04:11")
    assert new() == 0
    fake_client.transactions["uid-joint"] += [
        card(5, "2031-03-03", "2031-03-04"),
        card(6, "2031-03-03", "2031-03-04"),
    ]
    await read(hass, freezer, "2031-03-04T09:30")
    assert new() == 2
    # A read that fails brought nothing to say; the number stays with `last_sync`.
    fake_client.fail = EnableBankingError("down")
    await read(hass, freezer, "2031-03-04T11:00")
    assert new() == 2


async def test_when_the_banks_are_read(
    hass: HomeAssistant, household, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    """Every half hour from Monday 21:00 to Wednesday, with a read by hand on Tuesday at 12:30."""
    seen: list[str] = []
    for _ in range(2 * 37):
        fake_client.calls.clear()
        await later(hass, freezer, 0.5)
        now = dt_util.now().strftime("%d %H:%M")
        if now == "04 12:30":
            await refresh(hass)
        if fake_client.calls:
            seen.append(now)
    assert seen == ["04 09:30", "04 12:30", "04 20:30", "05 09:30"]


@pytest.mark.parametrize(
    ("moment", "reads"), [("2031-03-04T10:00", True), ("2031-03-04T02:00", False)]
)
async def test_a_restart_only_reads_what_was_missed(
    hass: HomeAssistant,
    household,
    fake_client,
    freezer: FrozenDateTimeFactory,
    moment: str,
    reads: bool,
) -> None:
    fake_client.calls.clear()
    freezer.move_to(f"{moment}:00+01:00")
    await hass.config_entries.async_reload("entry-sam")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert bool(fake_client.calls) == reads


async def test_a_fifth_read_is_refused(
    hass: HomeAssistant, household, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    for hour in (8, 10, 12, 14):
        await read(hass, freezer, f"2031-03-04T{hour:02d}:00")
    fake_client.calls.clear()
    freezer.move_to("2031-03-04T16:00:00+01:00")
    asked = await hass.services.async_call(
        DOMAIN, "bank_refresh", {}, blocking=True, return_response=True
    )
    assert {result["status"] for result in asked["results"]} == {"refused"}
    assert "4 reads" in asked["results"][0]["message"]
    await later(hass, freezer, 6)
    assert not fake_client.calls
    await later(hass, freezer, 12)
    assert fake_client.calls
