"""`needs_approval` on the last-sync sensor: whether the bank waits for someone to approve again."""

from __future__ import annotations

from datetime import datetime, timedelta

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.fibbers_bridge.bank.api import (
    EnableBankingAuthError,
    EnableBankingError,
    EnableBankingKeyRejected,
    EnableBankingRateLimited,
)
from homeassistant.core import HomeAssistant

from .conftest import NOW, FakeClient, later, refresh, setup


def needed(hass: HomeAssistant) -> bool:
    return hass.states.get("sensor.example_bank_nl_last_sync").attributes["needs_approval"]


def ends(hass: HomeAssistant, entry: MockConfigEntry, moment: datetime) -> None:
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "valid_until": moment.isoformat()}
    )


async def restart(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize(
    ("days", "asked"), [(180, False), (7.1, False), (7, True), (1, True), (0, True), (-3, True)]
)
async def test_the_week_before_it_ends(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    days: float,
    asked: bool,
) -> None:
    freezer.move_to(NOW)
    await setup(hass, entry)
    ends(hass, entry, datetime.fromisoformat(NOW) + timedelta(days=days))
    await restart(hass, entry)
    assert needed(hass) is asked


async def test_the_day_it_starts(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    ends(hass, entry, datetime.fromisoformat(NOW) + timedelta(days=8))
    await setup(hass, entry)
    assert not needed(hass)
    await later(hass, freezer, 25)
    assert needed(hass)


async def test_a_bank_that_refuses_until_it_is_approved(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await setup(hass, entry)
    assert not needed(hass)
    FakeClient.fail = EnableBankingAuthError("session closed", status=401)
    await later(hass, freezer, 2)
    await refresh(hass)
    assert needed(hass)
    # Also right after a restart, before the bank is read again.
    calls = len(FakeClient.calls)
    await restart(hass, entry)
    assert needed(hass) and len(FakeClient.calls) == calls
    # Approved: a new end date, and the bank answers.
    FakeClient.fail = None
    ends(hass, entry, datetime.fromisoformat(NOW) + timedelta(days=90))
    await restart(hass, entry)
    assert not needed(hass)


@pytest.mark.parametrize(
    "error",
    [
        EnableBankingKeyRejected("Bad JWT", status=401),
        EnableBankingRateLimited("too many"),
        EnableBankingError("down"),
    ],
)
async def test_what_approving_cannot_solve(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory, error: Exception
) -> None:
    freezer.move_to(NOW)
    await setup(hass, entry)
    FakeClient.fail = error
    await later(hass, freezer, 2)
    await refresh(hass)
    assert hass.states.get("sensor.example_bank_nl_last_sync").attributes["last_error"]
    assert not needed(hass)
    await restart(hass, entry)
    assert not needed(hass)
