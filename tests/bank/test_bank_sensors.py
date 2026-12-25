"""The sensors a bank entry and the household give the Fibbers cards: categories,
savings, payday, balances, and diagnostics without secrets."""

from __future__ import annotations

from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.fibbers_bridge.const import DOMAIN
from custom_components.fibbers_bridge.diagnostics import async_get_config_entry_diagnostics
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

from .conftest import (
    APP_ID,
    CHECKING,
    GOAL,
    GOAL_SAVINGS_NUMBER,
    NOW,
    SAVINGS,
    FakeClient,
    add_subentry,
    goal_month,
    household,
    household_form,
    household_mock,
    set_household,
    setup,
    tx,
    value,
    without_salary,
)


async def test_sensors_follow_the_fibbers_contract(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED

    groceries = hass.states.get("sensor.bank_boodschappen_periode")
    assert float(groceries.state) == 42.10  # the 20 Nov Jumbo is last period
    assert groceries.attributes["transactions"] == [
        {
            "date": "2026-12-09",
            "amount": 42.1,
            "shop": "Albert Heijn 1234",
            "kind": "expense",
            "account": "Example Bank (NL)",
        }
    ]
    assert groceries.attributes["period_start"] == "2026-11-25"
    # The category's title, named in Home Assistant's language when the household was added.
    assert groceries.attributes["friendly_name"] == "Household Groceries this period"
    assert value(hass, "sensor.bank_bezorgd_periode") == 12.0  # ordering in
    # The 600 to savings is an own transfer, not spending.
    assert value(hass, "sensor.bank_overig_periode") == 0.0
    for category in (
        "wonen",
        "vaste_lasten",
        "kleding",
        "winkelen",
        "uitjes",
        "vervoer",
        "eenmalig",
    ):
        assert hass.states.get(f"sensor.bank_{category}_periode") is not None

    # The savings account is the household's.
    assert household(hass).options["savings_account"] == "hash-savings"
    assert hass.states.get("sensor.spaarrekening") is None
    savings = hass.states.get("sensor.household_savings")
    assert float(savings.state) == 8450.0
    assert savings.attributes["last_withdrawal"] == "2026-12-12"
    assert savings.attributes["months"][-1] == {
        "month": "2026-12",
        "in": 600.0,
        "out": 100.0,
        "times_out": 1,
        "net": 500.0,
        "balance": 8450.0,
    }
    # Income before setup is history, not new extra income.
    assert value(hass, "sensor.bank_extra_inkomen") == 0.0
    # Booked balance, not the available one that includes the overdraft.
    assert value(hass, "sensor.example_bank_nl_betaalrekening_4567_balance") == 1234.56


async def test_ids_never_hold_a_readable_iban(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    no_hash = {k: v for k, v in CHECKING.items() if k != "identification_hash"}
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "accounts": [no_hash, SAVINGS]}
    )
    await setup(hass, entry)
    unique_ids = [
        e.unique_id for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    ]
    assert unique_ids and not any("NL01" in u for u in unique_ids)


async def test_new_pay_period_at_midnight_without_a_read(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    without_salary()
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    freezer.move_to("2026-12-24T23:59:00+01:00")
    await setup(hass, entry)
    assert (
        hass.states.get("sensor.bank_boodschappen_periode").attributes["period_start"]
        == "2026-11-25"
    )
    calls = len(FakeClient.calls)
    freezer.move_to("2026-12-25T00:00:11+01:00")
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    groceries = hass.states.get("sensor.bank_boodschappen_periode")
    assert groceries.attributes["period_start"] == "2026-12-25"
    assert float(groceries.state) == 0.0
    assert len(FakeClient.calls) == calls


async def test_busy_payday_sensor_doesnt_rederive(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    hass.states.async_set("sensor.payday", "25", {"updated": 1})
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "payday_entity": "sensor.payday"}
    )
    await setup(hass, entry)
    coordinator = entry.runtime_data
    with patch.object(coordinator, "_derive", wraps=coordinator._derive) as derive:
        hass.states.async_set("sensor.payday", "25", {"updated": 2})
        await hass.async_block_till_done(wait_background_tasks=True)
        assert derive.call_count == 0
        hass.states.async_set("sensor.payday", "1", {"updated": 3})
        await hass.async_block_till_done(wait_background_tasks=True)
        assert derive.call_count == 1


async def test_no_savings_account(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Savings set to "—": no goal account, and the savings account's transfers stay own."""
    freezer.move_to(NOW)
    await setup(hass, entry)
    await set_household(hass, savings_account="none")
    assert hass.states.get("sensor.spaarrekening") is None
    # The savings account's 100 "to Me" is an own transfer (checking's IBAN): not spending.
    assert value(hass, "sensor.bank_overig_periode") == 0.0
    accounts = await hass.services.async_call(
        DOMAIN, "bank_accounts", {}, blocking=True, return_response=True
    )
    assert not any(a["savings_goal"] for a in accounts["banks"][0]["accounts"])


async def test_payday_helper_until_a_salary_is_seen(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    without_salary()
    hass.states.async_set("input_number.payday", "1")
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "payday_entity": "input_number.payday"}
    )
    await setup(hass, entry)
    groceries = hass.states.get("sensor.bank_boodschappen_periode")
    assert groceries.attributes["period_start"] == "2026-12-01"
    assert hass.states.get("sensor.bank_next_payday").attributes["from_salary"] is False

    # Payday helper moves → new period, no bank call.
    calls = len(FakeClient.calls)
    hass.states.async_set("input_number.payday", "25")
    await hass.async_block_till_done(wait_background_tasks=True)
    groceries = hass.states.get("sensor.bank_boodschappen_periode")
    assert groceries.attributes["period_start"] == "2026-11-25"
    assert len(FakeClient.calls) == calls


async def test_salary_period_and_an_unlinked_savings_account(
    hass: HomeAssistant, goal_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    await setup(hass, goal_entry)

    payday = hass.states.get("sensor.bank_next_payday")
    assert payday.state == "2027-01-25"
    assert payday.attributes["period_start"] == "2026-12-18"
    assert payday.attributes["days_left"] == 36
    assert payday.attributes["employer"] == "Werkgever"
    assert payday.attributes["late"] is False
    assert (
        hass.states.get("sensor.bank_boodschappen_periode").attributes["period_start"]
        == "2026-12-18"
    )

    # The linked savings account holds 8,450; five paydays from 25 January up to
    # the goal date on 25 May.
    goal = hass.states.get("sensor.household_savings")
    assert float(goal.state) == 8_450
    assert (goal.attributes["paydays_left"], goal.attributes["needed_per_payday"]) == (5, 1_975)
    assert goal.attributes["needed_this_period"] == 1_675  # the same share, 300 of it saved


REMOVED_SENSORS = (
    "spend_since_salary",
    "spend_last_7_days",
    "groceries_per_store",
    "periods",
    "savings_goal_account",
)


async def test_savings_without_a_linked_account_count_from_an_anchor(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    goal_month()
    household_mock(
        hass, {**GOAL, "savings_anchor_amount": 9_700, "savings_anchor_date": "2026-12-17"}
    )
    hass.config_entries.async_update_entry(entry, data={**entry.data, "accounts": [CHECKING]})
    await setup(hass, entry)
    # 9,700 on the anchor date, then 500 into the unlinked account and 200 out.
    savings = hass.states.get("sensor.household_savings")
    assert float(savings.state) == 10_000
    assert savings.attributes["last_withdrawal"] == "2026-12-19"

    # Transfers to and from the savings account are neither spending nor income.
    assert value(hass, "sensor.bank_overig_periode") == 0.0
    # Breakdowns and history are queries, not sensors.
    for gone in REMOVED_SENSORS:
        assert hass.states.get(f"sensor.bank_{gone}") is None


async def test_removed_sensors_leave_the_registry(
    hass: HomeAssistant, goal_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Entities of sensors that no longer exist are removed on setup."""
    freezer.move_to(NOW)
    registry = er.async_get(hass)
    for suffix in REMOVED_SENSORS:
        registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"{goal_entry.entry_id}_{suffix}",
            config_entry=goal_entry,
            suggested_object_id=f"bank_{suffix}",
        )
    await setup(hass, goal_entry)
    for suffix in REMOVED_SENSORS:
        assert registry.async_get(f"sensor.bank_{suffix}") is None
    assert registry.async_get("sensor.bank_next_payday") is not None


async def test_diagnostics_hold_no_secrets(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await setup(hass, entry)
    diag = await async_get_config_entry_diagnostics(hass, entry)
    data = diag["entry_data"]
    for key in ("private_key", "session_id", "application_id", "redirect_url"):
        assert data[key] == "**REDACTED**", key
    for account in data["accounts"]:
        for key in ("uid", "identification_hash", "account_id", "product", "name"):
            assert account.get(key, "**REDACTED**") == "**REDACTED**", key
    text = repr(diag)
    for secret in (
        "PRIVATE KEY",
        "sess-1",
        APP_ID,
        "NL00TEST0001234567",
        "uid-checking",
        "hash-checking",
        "Albert Heijn",
        "Betaalrekening",
        "J. Doe",
    ):
        assert secret not in text


async def test_diagnostics_count_the_pending_payments(
    hass: HomeAssistant, entry: MockConfigEntry, fake_client, caplog
) -> None:
    """How many there are and which fields they have, never what is in them."""
    pending = {
        **tx(3141.59, "2026-12-19", name="Example Bakery", text="Example text"),
        "status": "PDNG",
        "value_date": None,
    }
    fake_client.transactions["uid-checking"] += [
        pending,
        {**pending, "transaction_date": "2026-12-18"},
    ]
    await setup(hass, entry)
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["sync"]["pending"] == {
        "count": 2,
        "fields": [
            "booking_date", "credit_debit_indicator", "creditor", "creditor.name", "entry_reference",
            "remittance_information", "status", "transaction_amount", "transaction_amount.amount",
            "transaction_amount.currency", "transaction_date", "transaction_id",
        ],
    }  # fmt: skip
    shown = [str(state.as_dict()) for state in hass.states.async_all()]
    # The test storage logs what is written to it; Home Assistant's doesn't.
    logged = [
        record.getMessage()
        for record in caplog.records
        if record.name.startswith("custom_components")
    ]
    for text in (*shown, repr(diag), *logged):
        assert "3141.59" not in text and "Example Bakery" not in text and "Example text" not in text
    # The next read replaces it.
    fake_client.transactions["uid-checking"] = fake_client.transactions["uid-checking"][:-2]
    entry.runtime_data._force_next = True
    await entry.runtime_data.async_refresh()
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["sync"]["pending"] == {"count": 0, "fields": []}


async def test_diagnostics_flags_and_goal_redaction(
    hass: HomeAssistant, goal_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await setup(hass, goal_entry)
    diag = await async_get_config_entry_diagnostics(hass, goal_entry)
    assert diag["sync"]["pay_period"] == {
        "from_salary": True,
        "late": False,
        "override": False,
        "periods_seen": 2,
    }
    shared = await async_get_config_entry_diagnostics(hass, household(hass))
    home = shared["household"]
    assert home["has_goal"] is True and home["persons"] == 1
    assert home["accounts_by_role"] == {"person": 1, "joint": 0, "savings": 1}
    assert home["incomes"] == [{"kind": "salary", "seen": 2, "late": False}]
    assert home["verdict"] in ("good", "almost", "attention")
    for key in ("goal_amount", "savings_account"):
        assert shared["options"][key] == "**REDACTED**", key
    text = repr(diag) + repr(shared)
    for secret in ("20000", "8450", GOAL_SAVINGS_NUMBER, "Werkgever", "Jumbo"):
        assert secret not in text


async def test_payday_rule_holidays_brands_and_pattern(
    hass: HomeAssistant, goal_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    hass.config_entries.async_update_entry(
        goal_entry,
        options={
            **goal_entry.options,
            "payday_day": 23,  # Saturday 23 January 2027
            "payday_shift": "none",
            "december_day": 19,
            "december_weekday": "friday",
        },
    )
    await setup(hass, goal_entry)
    result = await household_form(
        hass, holiday_country="BE", savings_pattern=" oranje spaarrekening\\s+([a-z]\\d+) "
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    options = household(hass).options
    assert options["savings_pattern"] == "oranje spaarrekening\\s+([a-z]\\d+)"
    assert (options["holiday_country"], options["goal_amount"]) == ("BE", 20_000)
    await add_subentry(hass, "store", "Supermarkt J", needles=["jumbo"])
    assert goal_entry.runtime_data.payday_rule.december_weekday == "friday"
    assert hass.states.get("sensor.bank_next_payday").state == "2027-01-23"
    stores = await hass.services.async_call(
        DOMAIN,
        "bank_query",
        {"categories": ["boodschappen"], "group_by": ["store"]},
        blocking=True,
        return_response=True,
    )
    assert [r["key"]["store"] for r in stores["rows"]] == ["Supermarkt J", "Albert Heijn", "Lidl"]
    # The new pattern still finds the goal's savings account (the same number).
    assert value(hass, "sensor.bank_overig_periode") == 0.0
