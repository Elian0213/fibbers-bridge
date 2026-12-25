"""Reading the bank: the PSD2 read budget, the cache across restarts, errors and
partial reads, cancelled bookings and removing a bank."""

from __future__ import annotations

import sqlite3
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.fibbers_bridge.bank.api import (
    EnableBankingError,
    EnableBankingKeyRejected,
    EnableBankingRateLimited,
)
from custom_components.fibbers_bridge.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .conftest import CHECKING, NOW, SAVINGS, FakeClient, later, refresh, setup, tx, value


async def test_extra_income_counts_new_money_only(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await setup(hass, entry)
    assert value(hass, "sensor.bank_extra_inkomen") == 0.0

    FakeClient.transactions["uid-checking"].append(
        tx(40, "2026-12-21", out=False, name="Marktplaats", text="verkoop fiets")
    )
    await later(hass, freezer, 21)
    assert value(hass, "sensor.bank_extra_inkomen") == 40.0
    # Read again (with fresh transaction_ids): still counted once.
    await later(hass, freezer, 8)
    assert value(hass, "sensor.bank_extra_inkomen") == 40.0


async def test_rereads_and_reauth_dont_double_count(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Every read gives new transaction_ids; entry_reference keeps one copy."""
    freezer.move_to(NOW)
    await setup(hass, entry)
    for _ in range(3):
        await later(hass, freezer, 2)
        await refresh(hass)
    assert value(hass, "sensor.bank_boodschappen_periode") == 42.10

    # A new session (new uids) for the same accounts: same identification hashes.
    accounts = [{**CHECKING, "uid": "uid-checking-2"}, {**SAVINGS, "uid": "uid-savings-2"}]
    FakeClient.transactions["uid-checking-2"] = FakeClient.transactions["uid-checking"]
    FakeClient.transactions["uid-savings-2"] = FakeClient.transactions["uid-savings"]
    hass.config_entries.async_update_entry(entry, data={**entry.data, "accounts": accounts})
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    await later(hass, freezer, 2)
    await refresh(hass)
    assert value(hass, "sensor.bank_boodschappen_periode") == 42.10
    assert hass.states.get("sensor.example_bank_nl_betaalrekening_4567_balance") is not None


async def test_restart_serves_the_cache_without_calling_the_bank(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await setup(hass, entry)
    first = len(FakeClient.calls)
    assert first > 0

    await later(hass, freezer, 0.5)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(FakeClient.calls) == first  # PSD2 read budget untouched
    assert value(hass, "sensor.bank_boodschappen_periode") == 42.10

    # The next read is the planned one of 13:00.
    await later(hass, freezer, 0.4)
    assert len(FakeClient.calls) == first
    await later(hass, freezer, 0.3)
    assert len(FakeClient.calls) > first


async def test_bank_refresh_is_throttled(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await setup(hass, entry)
    calls = len(FakeClient.calls)
    await later(hass, freezer, 0.5)
    skipped = await hass.services.async_call(
        DOMAIN, "bank_refresh", {}, blocking=True, return_response=True
    )
    (result,) = skipped["results"]
    assert result["status"] == "skipped_hourly_limit" and result["retry_in_min"] == 30
    assert "Try again in 30 min" in result["message"]
    assert len(FakeClient.calls) == calls
    reads = result["reads_today"]
    assert set(reads.values()) == {1}  # the first read, one per account
    await later(hass, freezer, 0.5)
    done = await hass.services.async_call(
        DOMAIN, "bank_refresh", {}, blocking=True, return_response=True
    )
    assert done["results"][0]["status"] == "read"
    assert set(done["results"][0]["reads_today"].values()) == {2}
    assert len(FakeClient.calls) > calls
    counters = [s for s in hass.states.async_all("sensor") if s.entity_id.endswith("_reads_today")]
    assert counters and {s.state for s in counters} == {"2"}
    # A refusal by the bank says so.
    FakeClient.fail = EnableBankingRateLimited("too many")
    await later(hass, freezer, 1.1)
    refused = await hass.services.async_call(
        DOMAIN, "bank_refresh", {}, blocking=True, return_response=True
    )
    assert refused["results"][0]["status"] == "refused"
    FakeClient.fail = None


async def test_bank_error_keeps_last_data(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await setup(hass, entry)
    before = hass.states.get("sensor.bank_boodschappen_periode").state

    FakeClient.fail = EnableBankingError("bank down")
    await later(hass, freezer, 2)
    await refresh(hass)
    assert hass.states.get("sensor.bank_boodschappen_periode").state == before
    assert (
        hass.states.get("sensor.example_bank_nl_last_sync").attributes["last_error"] == "bank down"
    )
    assert entry.state is ConfigEntryState.LOADED


async def test_failed_first_read_retries_hourly(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """No cache and the bank is down: load empty, retry in an hour, not every minute."""
    freezer.move_to(NOW)
    FakeClient.fail = EnableBankingError("bank down")
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert value(hass, "sensor.bank_boodschappen_periode") == 0.0
    assert FakeClient.calls == ["balances", "balances"]  # one try per account

    await later(hass, freezer, 0.5)
    assert FakeClient.calls == ["balances", "balances"]
    FakeClient.fail = None
    await later(hass, freezer, 0.5)
    assert value(hass, "sensor.bank_boodschappen_periode") == 42.10
    # From now on the normal interval.
    calls = len(FakeClient.calls)
    await later(hass, freezer, 2)
    assert len(FakeClient.calls) == calls


async def test_failing_account_catches_up_from_its_own_last_read(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Savings fails for 10 days while checking syncs: its window starts at its own last read."""
    freezer.move_to(NOW)
    await setup(hass, entry)
    windows: list[tuple[str, Any]] = []
    real_tx, real_bal = FakeClient.get_transactions, FakeClient.get_balances

    async def record(self, uid, **kwargs):
        windows.append((uid, kwargs.get("date_from")))
        return await real_tx(self, uid, **kwargs)

    async def savings_down(self, uid):
        if uid == "uid-savings":
            raise EnableBankingError("account unavailable")
        return await real_bal(self, uid)

    with patch.object(FakeClient, "get_transactions", record):
        with patch.object(FakeClient, "get_balances", savings_down):
            for _ in range(30):  # 10 days of 8-hour reads
                await later(hass, freezer, 8)
        windows.clear()
        await later(hass, freezer, 8)
    start = {uid: d.isoformat() for uid, d in windows}
    assert start["uid-savings"] == "2026-12-13"  # 20 Dec minus a week
    assert start["uid-checking"] > "2026-12-20"


async def test_cancelled_extra_income_is_taken_back(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await setup(hass, entry)
    gift = tx(40, "2026-12-21", out=False, name="Marktplaats", text="verkoop", ref="gift")
    FakeClient.transactions["uid-checking"].append(gift)
    await later(hass, freezer, 21)
    assert value(hass, "sensor.bank_extra_inkomen") == 40.0
    gift["status"] = "CNCL"
    await later(hass, freezer, 8)
    assert value(hass, "sensor.bank_extra_inkomen") == 0.0


async def test_rate_limit_stops_reading(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await setup(hass, entry)
    synced = hass.states.get("sensor.example_bank_nl_last_sync").state
    FakeClient.calls.clear()
    FakeClient.fail = EnableBankingRateLimited("limit", code="ASPSP_RATE_LIMIT_EXCEEDED")
    await later(hass, freezer, 2)
    await refresh(hass)
    assert FakeClient.calls == ["balances"]  # not the second account too
    last_sync = hass.states.get("sensor.example_bank_nl_last_sync")
    assert last_sync.state == synced
    assert last_sync.attributes["last_error"].startswith("Bank rate limit reached")


async def test_page_cap_is_reported(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    FakeClient.complete = False
    await setup(hass, entry)
    assert (
        "pages of transactions"
        in hass.states.get("sensor.example_bank_nl_last_sync").attributes["last_error"]
    )


async def test_rejected_key_raises_a_repair_not_a_reauth(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await setup(hass, entry)
    FakeClient.fail = EnableBankingKeyRejected("Bad JWT", status=401)
    await later(hass, freezer, 2)
    await refresh(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"key_rejected_{entry.entry_id}")
    assert issue is not None and issue.translation_placeholders["bank"] == "Example Bank (NL)"


async def test_rejected_key_without_data_fails_setup(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    FakeClient.fail = EnableBankingKeyRejected("Bad JWT", status=401)
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_unusable_stored_key(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    hass.config_entries.async_update_entry(entry, data={**entry.data, "private_key": "garbage"})
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert FakeClient.calls == []


def _db_rows(hass: HomeAssistant) -> list[tuple]:
    with sqlite3.connect(hass.config.path("fibbers_bridge.db")) as conn:
        return conn.execute(
            "SELECT account, key FROM transactions ORDER BY account, key"
        ).fetchall()


async def test_removing_the_bank_cleans_up(
    hass: HomeAssistant, entry: MockConfigEntry, hass_storage: dict
) -> None:
    await setup(hass, entry)
    store_key = f"{DOMAIN}.bank.{entry.entry_id}"
    assert store_key in hass_storage
    assert {account for account, _ in _db_rows(hass)} == {"hash-checking", "hash-savings"}
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert "delete:sess-1" in FakeClient.calls
    assert store_key not in hass_storage
    assert _db_rows(hass) == []


async def test_one_failing_account_doesnt_stall_the_others(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await setup(hass, entry)
    FakeClient.transactions["uid-checking"].append(tx(9.99, "2026-12-20", name="Lidl", ref="new"))
    real = FakeClient.get_balances

    async def savings_broken(self, uid):
        if uid == "uid-savings":
            raise EnableBankingError("account closed")
        return await real(self, uid)

    with patch.object(FakeClient, "get_balances", savings_broken):
        await later(hass, freezer, 2)
    shops = [
        t["shop"]
        for t in hass.states.get("sensor.bank_boodschappen_periode").attributes["transactions"]
    ]
    assert "Lidl" in shops
    assert (
        hass.states.get("sensor.example_bank_nl_last_sync").attributes["last_error"]
        == "account closed"
    )


async def test_accounts_dropped_at_reauth_stop_counting(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await setup(hass, entry)
    assert value(hass, "sensor.bank_boodschappen_periode") == 42.10

    # Re-authorised with only the savings account: checking's spending must go.
    hass.config_entries.async_update_entry(entry, data={**entry.data, "accounts": [SAVINGS]})
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    await later(hass, freezer, 2)
    await refresh(hass)
    assert value(hass, "sensor.bank_boodschappen_periode") == 0.0


async def test_unload_drops_the_listeners(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "payday_entity": "input_number.payday"}
    )
    await setup(hass, entry)
    coordinator = entry.runtime_data
    assert coordinator._unsubs
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert coordinator._unsubs == []
