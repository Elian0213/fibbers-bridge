"""When a day's budget is fixed, on the household of `sample_household`: on Friday 7 March 2031
the joint account has 20 on its balance in the morning that is gone after noon."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.fibbers_bridge.bank.api import EnableBankingAuthError, EnableBankingError
from custom_components.fibbers_bridge.const import DOMAIN
from custom_components.fibbers_bridge.finance import reads
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .conftest import bank_entry, later
from .sample_household import account
from .test_booked_later import card
from .test_day_complete import budget
from .test_kept_budgets import change_bank, restart, stored
from .test_not_booked_yet import Purse, purse_fixture  # noqa: F401

FRIDAY = "2031-03-07"
MINUTES = {"entry-robin": 3, "entry-sam": 6}  # after a planned time


@pytest.fixture(autouse=True)
def first(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Robin's bank is read before Sam's, or with "sam" the other way around."""
    minutes = dict(MINUTES)
    if getattr(request, "param", "robin") == "sam":
        minutes["entry-sam"] = 1
    monkeypatch.setattr(
        reads, "spread", lambda entry_id: timedelta(minutes=minutes.get(entry_id, 8))
    )


async def until(hass: HomeAssistant, freezer: FrozenDateTimeFactory, moment: str) -> None:
    """To `moment`, with every planned read on the way at its own minute."""
    end = datetime.fromisoformat(f"{moment}:00+01:00")
    while (now := dt_util.now()) < end:
        planned = [
            datetime.combine(now.date() + timedelta(days=n), at, end.tzinfo)
            + reads.spread(entry_id)
            + timedelta(seconds=1)
            for n in (0, 1)
            for at in reads.READ_TIMES
            for entry_id in MINUTES
        ]
        freezer.move_to(min([end, *(at for at in planned if at > now)]))
        await later(hass, freezer, 0)


@pytest.fixture
async def friday(
    hass: HomeAssistant, first: None, purse: Purse, freezer: FrozenDateTimeFactory
) -> Purse:
    """Friday at noon. Sam's bank has booked yesterday already, Robin's hasn't said so."""
    await until(hass, freezer, "2031-03-06T21:00")
    purse.pay(-20)
    purse.pay(37)
    purse.book(card(37, "2031-03-06", FRIDAY))
    await until(hass, freezer, f"{FRIDAY}T12:00")
    purse.pay(20)
    return purse


async def save(hass: HomeAssistant, amount: float) -> None:
    """Choose what to save. It changes the budget of today, until that is fixed."""
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.household_save_this_period", "value": amount},
        blocking=True,
    )
    await hass.async_block_till_done(wait_background_tasks=True)


async def is_fixed(hass: HomeAssistant) -> bool:
    before = stored(hass)[FRIDAY]
    await save(hass, 0)
    return stored(hass)[FRIDAY] == before


def robin_fails(fake_client: Any, monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    ask = fake_client.get_balances

    async def answer(self: Any, uid: str) -> Any:
        if uid == "uid-robin":
            raise error
        return await ask(self, uid)

    monkeypatch.setattr(fake_client, "get_balances", answer)


@pytest.mark.parametrize("first", ["robin", "sam"], indirect=True)
async def test_the_order_of_the_banks_does_not_matter(
    hass: HomeAssistant, friday: Purse, freezer: FrozenDateTimeFactory
) -> None:
    morning = budget(hass)["today"]["budget"]
    await until(hass, freezer, f"{FRIDAY}T13:30")
    after = budget(hass)["today"]["budget"]
    assert morning - after == pytest.approx(20 / 14, abs=0.01)
    assert stored(hass)[FRIDAY] == after
    assert await is_fixed(hass)


async def test_it_waits_for_a_bank_that_is_read_again_today(
    hass: HomeAssistant, friday: Purse, fake_client, freezer: FrozenDateTimeFactory, monkeypatch
) -> None:
    robin_fails(fake_client, monkeypatch, EnableBankingError("down"))
    await until(hass, freezer, f"{FRIDAY}T14:00")
    assert not await is_fixed(hass)
    chosen = stored(hass)[FRIDAY]
    # The last one of today fails too: that is all there is.
    await until(hass, freezer, f"{FRIDAY}T20:30")
    assert stored(hass)[FRIDAY] == chosen
    await save(hass, 350)
    assert stored(hass)[FRIDAY] == chosen


@pytest.mark.parametrize("how", ["refused", "expired"])
@pytest.mark.parametrize("again", [False, True], ids=["", "restart"])
async def test_it_does_not_wait_for_a_login_that_has_expired(
    hass: HomeAssistant,
    friday: Purse,
    fake_client,
    freezer: FrozenDateTimeFactory,
    monkeypatch,
    how: str,
    again: bool,
) -> None:
    robin_fails(fake_client, monkeypatch, EnableBankingAuthError("EXPIRED_SESSION"))
    if how == "expired":
        entry = hass.config_entries.async_get_entry("entry-robin")
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, "valid_until": f"{FRIDAY}T11:00:00+00:00"}
        )
    await until(hass, freezer, f"{FRIDAY}T14:00")
    fixed = stored(hass)[FRIDAY]
    assert fixed == budget(hass)["today"]["budget"]
    if again:
        await save(hass, 0)
        await restart(hass)
    assert await is_fixed(hass)
    assert stored(hass)[FRIDAY] == fixed


async def test_a_new_login_is_waited_for_again(
    hass: HomeAssistant, friday: Purse, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    """Refused in the morning and logged in again before 13:00."""
    bank = hass.config_entries.async_get_entry("entry-sam").runtime_data
    fake_client.fail = EnableBankingAuthError("EXPIRED_SESSION")
    await bank.async_force_refresh()
    fake_client.fail = None
    entry = hass.config_entries.async_get_entry("entry-sam")
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "valid_until": "2031-09-01T00:00:00+00:00"}
    )
    await hass.config_entries.async_reload("entry-sam")
    await until(hass, freezer, f"{FRIDAY}T13:30")
    assert stored(hass)[FRIDAY] == budget(hass)["today"]["budget"]


async def test_a_restart_between_the_banks(
    hass: HomeAssistant, friday: Purse, freezer: FrozenDateTimeFactory
) -> None:
    morning = stored(hass)[FRIDAY]
    await until(hass, freezer, f"{FRIDAY}T13:04")
    await restart(hass)
    await until(hass, freezer, f"{FRIDAY}T13:30")
    assert morning - stored(hass)[FRIDAY] == pytest.approx(20 / 14, abs=0.01)
    assert await is_fixed(hass)


@pytest.mark.parametrize("off", [False, True], ids=["at once", "missed a read"])
async def test_a_restart_after_it_is_fixed(
    hass: HomeAssistant, friday: Purse, freezer: FrozenDateTimeFactory, off: bool
) -> None:
    await until(hass, freezer, f"{FRIDAY}T14:00")
    fixed = stored(hass)[FRIDAY]
    await save(hass, 0)
    if off:
        entries = hass.config_entries.async_entries(DOMAIN)
        for entry in entries:
            await hass.config_entries.async_unload(entry.entry_id)
        freezer.move_to(f"{FRIDAY}T20:30:00+01:00")
        for entry in entries:
            await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    else:
        await restart(hass)
    assert stored(hass)[FRIDAY] == fixed


async def test_off_since_the_morning(
    hass: HomeAssistant, friday: Purse, freezer: FrozenDateTimeFactory
) -> None:
    """What was kept in the morning wasn't fixed, so the start works it out again."""
    morning = stored(hass)[FRIDAY]
    entries = hass.config_entries.async_entries(DOMAIN)
    for entry in entries:
        await hass.config_entries.async_unload(entry.entry_id)
    freezer.move_to(f"{FRIDAY}T14:00:00+01:00")
    for entry in entries:
        await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert morning - stored(hass)[FRIDAY] == pytest.approx(20 / 14, abs=0.01)
    assert await is_fixed(hass)


async def test_another_name_for_a_category_leaves_it_fixed(
    hass: HomeAssistant, friday: Purse, freezer: FrozenDateTimeFactory
) -> None:
    """That reloads the household and none of the banks."""
    await until(hass, freezer, f"{FRIDAY}T14:00")
    fixed = stored(hass)[FRIDAY]
    await save(hass, 0)
    household = next(
        e for e in hass.config_entries.async_entries(DOMAIN) if e.unique_id == "household"
    )
    await hass.config_entries.async_reload(household.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert stored(hass)[FRIDAY] == fixed


async def test_a_bank_that_is_read_once_a_day_in_the_morning(
    hass: HomeAssistant, friday: Purse, freezer: FrozenDateTimeFactory
) -> None:
    await change_bank(hass, "entry-robin", update_hours=24)
    await until(hass, freezer, f"{FRIDAY}T13:30")
    assert stored(hass)[FRIDAY] == budget(hass)["today"]["budget"]
    assert await is_fixed(hass)


async def test_a_new_bank_that_refuses_its_first_read(
    hass: HomeAssistant,
    friday: Purse,
    pem: str,
    fake_client,
    freezer: FrozenDateTimeFactory,
    monkeypatch,
) -> None:
    """It never gave anything, so the household goes on without it."""
    new = bank_entry("new", "Sample Bank", [account("robin") | {"uid": "uid-new"}], pem)
    new.add_to_hass(hass)
    ask = fake_client.get_balances

    async def answer(self: Any, uid: str) -> Any:
        if uid == "uid-new":
            raise EnableBankingAuthError("EXPIRED_SESSION")
        return await ask(self, uid)

    monkeypatch.setattr(fake_client, "get_balances", answer)
    await hass.config_entries.async_setup("entry-new")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert new.state is ConfigEntryState.SETUP_ERROR
    before = stored(hass)
    await until(hass, freezer, "2031-03-08T14:00")
    kept = stored(hass)
    assert kept.pop("2031-03-08") is not None and kept == before


async def test_a_bank_that_can_not_start_any_more_changes_nothing_kept(
    hass: HomeAssistant, friday: Purse, freezer: FrozenDateTimeFactory
) -> None:
    before = stored(hass)
    entries = hass.config_entries.async_entries(DOMAIN)
    for entry in entries:
        await hass.config_entries.async_unload(entry.entry_id)
    robin = hass.config_entries.async_get_entry("entry-robin")
    hass.config_entries.async_update_entry(robin, data={**robin.data, "private_key": "broken"})
    for entry in entries:
        await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert robin.state is ConfigEntryState.SETUP_ERROR
    await until(hass, freezer, f"{FRIDAY}T14:00")
    assert stored(hass) == before
    # The days after it do get one.
    await until(hass, freezer, "2031-03-08T14:00")
    kept = stored(hass)
    assert kept.pop("2031-03-08") is not None and kept == before
