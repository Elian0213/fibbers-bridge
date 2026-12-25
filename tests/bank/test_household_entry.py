"""The household entry: added once by the first bank, its options form, and the
lists a person edits as subentries; changes recompute without reloading a bank."""

from __future__ import annotations

from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.fibbers_bridge.const import DOMAIN
from custom_components.fibbers_bridge.finance.merchants import store_brand
from custom_components.fibbers_bridge.finance.rules import DEFAULT_CATEGORIES
from custom_components.fibbers_bridge.household.data import config, finance
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

from .conftest import (
    NOW,
    FakeClient,
    add_subentry,
    household,
    household_form,
    household_mock,
    set_household,
    setup,
    sub,
    subentries,
    update_category,
    value,
    ws_call,
)


@pytest.fixture
async def loaded(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> MockConfigEntry:
    freezer.move_to(NOW)
    await setup(hass, entry)
    return entry


async def _add(hass: HomeAssistant, kind: str, user_input: dict[str, Any]) -> dict:
    result = await hass.config_entries.subentries.async_init(
        (household(hass).entry_id, kind), context={"source": "user"}
    )
    assert result["type"] == FlowResultType.FORM and result["step_id"] == "user"
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], user_input)
    await hass.async_block_till_done(wait_background_tasks=True)
    return result


async def _reconfigure(
    hass: HomeAssistant, kind: str, subentry_id: str, user_input: dict[str, Any]
) -> dict:
    result = await hass.config_entries.subentries.async_init(
        (household(hass).entry_id, kind),
        context={"source": "reconfigure", "subentry_id": subentry_id},
    )
    assert result["type"] == FlowResultType.FORM and result["step_id"] == "reconfigure"
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], user_input)
    await hass.async_block_till_done(wait_background_tasks=True)
    return result


def _only(hass: HomeAssistant, kind: str, title: str):
    found = [s for s in subentries(hass, kind) if s.title == title]
    assert len(found) == 1, [s.title for s in subentries(hass, kind)]
    return found[0]


# --- the entry ------------------------------------------------------------------------


async def test_the_first_bank_adds_the_household_once(
    hass: HomeAssistant, loaded: MockConfigEntry
) -> None:
    households = [
        e for e in hass.config_entries.async_entries(DOMAIN) if e.data.get("kind") == "household"
    ]
    assert len(households) == 1 and households[0].state is ConfigEntryState.LOADED
    home = households[0]
    assert home.title == "Household" and home.options == {"savings_account": "hash-savings"}
    categories = {s.data["key"]: s for s in subentries(hass, "category")}
    assert list(categories) == list(DEFAULT_CATEGORIES)
    groceries = categories["boodschappen"]
    assert (groceries.title, groceries.unique_id, groceries.data["icon"]) == (
        "Groceries",
        "boodschappen",
        "mdi:cart-outline",
    )
    assert "jumbo*" in groceries.data["keywords"]
    stores = {s.title: s.data["needles"] for s in subentries(hass, "store")}
    assert stores["Albert Heijn"] == ["albert heijn", "ah to go"]
    assert not subentries(hass, "amount_rule") and not subentries(hass, "own_account")

    # A reload of the bank doesn't add another.
    await hass.config_entries.async_reload(loaded.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (
        len(
            [
                e
                for e in hass.config_entries.async_entries(DOMAIN)
                if e.data.get("kind") == "household"
            ]
        )
        == 1
    )
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "household"}
    )
    assert result["type"] == FlowResultType.ABORT and result["reason"] == "already_configured"


async def test_a_household_added_from_the_menu(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "household"}
    )
    assert result["type"] == FlowResultType.FORM and result["step_id"] == "household"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["options"] == {"savings_account": "none"}
    assert len(subentries(hass, "category")) == len(DEFAULT_CATEGORIES)
    assert hass.states.get("sensor.bank_overig_periode") is not None


async def test_options_set_the_goal(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    result = await household_form(
        hass, goal_amount=12_000, goal_date="2027-06-25", tight_threshold=15
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    options = household(hass).options
    assert (options["goal_amount"], options["tight_threshold"]) == (12_000, 15)
    assert options["savings_account"] == "hash-savings"
    assert hass.states.get("sensor.household_savings").attributes["goal"] == 12_000


async def test_options_check_the_savings_pattern(
    hass: HomeAssistant, loaded: MockConfigEntry
) -> None:
    result = await hass.config_entries.options.async_init(household(hass).entry_id)
    defaults = {
        str(key): key.default() for key in result["data_schema"].schema if callable(key.default)
    }
    assert defaults["holiday_country"] == "NL"
    assert "spaarrekening" in defaults["savings_pattern"]
    for bad in ("spaar(\\d+", "spaarrekening \\d+"):  # broken; no group
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"savings_account": "hash-savings", "savings_pattern": bad}
        )
        assert result["errors"] == {"savings_pattern": "invalid_savings_pattern"}
    assert "savings_pattern" not in household(hass).options


async def test_options_keep_a_savings_account_no_transfer_names(
    hass: HomeAssistant, loaded: MockConfigEntry
) -> None:
    gone = "cp:0000000000000000"
    await set_household(hass, savings_account=gone)
    result = await household_form(hass)
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert household(hass).options["savings_account"] == gone


async def test_a_change_recomputes_without_reloading_a_bank(
    hass: HomeAssistant, loaded: MockConfigEntry
) -> None:
    bank, home = loaded.runtime_data, finance(hass).household
    calls = len(FakeClient.calls)
    assert value(hass, "sensor.bank_bezorgd_periode") == 12

    await update_category(
        hass,
        "boodschappen",
        keywords=[*config(hass).rules.category("boodschappen").keywords, "thuisbezorgd.nl"],
    )
    assert value(hass, "sensor.bank_bezorgd_periode") == 0
    assert value(hass, "sensor.bank_boodschappen_periode") == 42.10 + 12
    await household_form(hass, goal_amount=9_000, goal_date="2027-06-25")
    assert hass.states.get("sensor.household_savings").attributes["goal"] == 9_000
    await add_subentry(
        hass,
        "amount_rule",
        "albert heijn @ 42.10",
        category="eenmalig",
        keywords=["albert heijn"],
        amounts=[42.1],
    )
    assert value(hass, "sensor.bank_eenmalig_periode") == 42.10

    assert (
        loaded.state is ConfigEntryState.LOADED and household(hass).state is ConfigEntryState.LOADED
    )
    assert loaded.runtime_data is bank and finance(hass).household is home
    assert len(FakeClient.calls) == calls


async def test_a_new_category_adds_its_sensor_and_removing_it_drops_it(
    hass: HomeAssistant, loaded: MockConfigEntry
) -> None:
    bank = loaded.runtime_data
    registry = er.async_get(hass)
    result = await _add(
        hass, "category", {"name": "Hobby", "keywords": ["Albert Heijn"], "order": 1}
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    hobby = _only(hass, "category", "Hobby")
    assert hobby.data == {
        "key": "hobby",
        "icon": "mdi:tag-outline",
        "keywords": ["albert heijn"],
        "order": 1,
    }
    assert value(hass, "sensor.bank_hobby_periode") == 42.10
    assert value(hass, "sensor.bank_boodschappen_periode") == 0
    assert registry.async_get("sensor.bank_hobby_periode").unique_id == "household_category_hobby"

    hass.config_entries.async_remove_subentry(household(hass), hobby.subentry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.bank_hobby_periode") is None
    assert registry.async_get("sensor.bank_hobby_periode") is None
    assert value(hass, "sensor.bank_boodschappen_periode") == 42.10
    assert loaded.runtime_data is bank and loaded.state is ConfigEntryState.LOADED


async def test_categories_command_follows_the_subentries(
    hass: HomeAssistant, loaded: MockConfigEntry, hass_ws_client, hass_read_only_access_token
) -> None:
    await _add(hass, "category", {"name": "Hobby", "icon": "mdi:palette", "order": 5})
    await update_category(hass, "boodschappen", title="Food")
    reader = await hass_ws_client(hass, hass_read_only_access_token)
    reply = await ws_call(reader, {"type": "fibbers_bridge/categories"})
    assert reply["success"]
    found = [(c["key"], c["label"], c["icon"], c["builtin"]) for c in reply["result"]["categories"]]
    assert found[:2] == [
        ("betaalverzoek", "Payment requests", "mdi:account-cash-outline", True),
        ("hobby", "Hobby", "mdi:palette", False),
    ]
    assert ("boodschappen", "Food", "mdi:cart-outline", True) in found
    assert [c["order"] for c in reply["result"]["categories"]] == list(range(len(found)))


async def test_rename_savings_account_keeps_one_subentry(
    hass: HomeAssistant, loaded: MockConfigEntry
) -> None:
    async def rename(name: str | None) -> Any:
        return await hass.services.async_call(
            DOMAIN,
            "bank_rename_savings_account",
            {"account": "hash-savings", "name": name},
            blocking=True,
            return_response=True,
        )

    assert await rename("Pot") == {"account": "hash-savings", "name": "Pot"}
    await hass.async_block_till_done(wait_background_tasks=True)
    assert [(s.title, s.data) for s in subentries(hass, "savings_account")] == [
        ("Pot", {"account": "hash-savings"})
    ]
    await rename("Holiday")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert [s.title for s in subentries(hass, "savings_account")] == ["Holiday"]
    accounts = await hass.services.async_call(
        DOMAIN, "bank_transactions", {"limit": 50}, blocking=True, return_response=True
    )
    assert "Holiday" in {t["transfer_account"] for t in accounts["transactions"]}
    await rename(None)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert subentries(hass, "savings_account") == []


# --- the subentry flows -------------------------------------------------------------------


async def test_category_flow(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    result = await _add(hass, "category", {"name": " !! "})
    assert result["errors"] == {"base": "invalid_name"}
    result = await _add(
        hass,
        "category",
        {"name": "Pets & Vet", "icon": "mdi:paw", "keywords": [" Example Vet ", ""]},
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    pets = _only(hass, "category", "Pets & Vet")
    assert pets.data == {
        "key": "pets_vet",
        "icon": "mdi:paw",
        "keywords": ["example vet"],
        "order": 50,
    }

    result = await _reconfigure(
        hass,
        "category",
        pets.subentry_id,
        {"name": "Pets", "keywords": ["example vet", "pet shop"]},
    )
    assert result["type"] == FlowResultType.ABORT and result["reason"] == "reconfigure_successful"
    pets = _only(hass, "category", "Pets")
    # The key stays: the sensor and the overrides keep pointing at it.
    assert (pets.data["key"], pets.data["keywords"], pets.data["icon"]) == (
        "pets_vet",
        ["example vet", "pet shop"],
        "mdi:paw",
    )
    assert config(hass).rules.category("pets_vet").label == "Pets"
    # Keywords cleared on the form are gone.
    await _reconfigure(hass, "category", pets.subentry_id, {"name": "Pets"})
    assert _only(hass, "category", "Pets").data["keywords"] == []


async def test_amount_rule_flow(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    base = {"category": "eenmalig", "keywords": ["Albert Heijn"]}
    for bad in ({}, {"min": 40.0}, {"min": 80.0, "max": 40.0}, {"amounts": ["ten"]}):
        result = await _add(hass, "amount_rule", {**base, **bad})
        assert result["errors"] == {"base": "invalid_amounts"}, bad
    result = await _add(hass, "amount_rule", {**base, "keywords": [" "], "amounts": ["5"]})
    assert result["errors"] == {"base": "invalid_keywords"}
    result = await _add(hass, "amount_rule", {**base, "min": 40.0, "max": 45.0})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    rule = _only(hass, "amount_rule", "albert heijn @ 40.00–45.00")
    assert rule.data == {
        "category": "eenmalig",
        "keywords": ["albert heijn"],
        "amounts": [],
        "min": 40.0,
        "max": 45.0,
    }
    assert value(hass, "sensor.bank_eenmalig_periode") == 42.10

    result = await _reconfigure(
        hass, "amount_rule", rule.subentry_id, {**base, "amounts": ["42,10", "13"]}
    )
    assert result["reason"] == "reconfigure_successful"
    rule = _only(hass, "amount_rule", "albert heijn @ 42.10 | 13.00")
    assert (rule.data["amounts"], rule.data["min"], rule.data["max"]) == ([42.1, 13.0], None, None)
    assert value(hass, "sensor.bank_eenmalig_periode") == 42.10


async def test_store_flow(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    result = await _add(hass, "store", {"name": "Example Store", "needles": [" "]})
    assert result["errors"] == {"base": "invalid_keywords"}
    result = await _add(hass, "store", {"name": " Example Store ", "needles": ["Example"]})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    store = _only(hass, "store", "Example Store")
    assert store.data == {"needles": ["example"]}
    result = await _reconfigure(
        hass,
        "store",
        store.subentry_id,
        {"name": "Example Market", "needles": ["example", "market"]},
    )
    assert result["reason"] == "reconfigure_successful"
    assert _only(hass, "store", "Example Market").data == {"needles": ["example", "market"]}
    assert store_brand("Market 0042", config(hass).brands) == "Example Market"


async def test_own_account_flow(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    result = await _add(hass, "own_account", {"name": "Wallet", "match": [""]})
    assert result["errors"] == {"base": "invalid_keywords"}
    result = await _add(hass, "own_account", {"name": "Wallet", "match": ["Example Wallet"]})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    wallet = _only(hass, "own_account", "Wallet")
    assert config(hass).own_names == ("example wallet",)
    result = await _reconfigure(
        hass,
        "own_account",
        wallet.subentry_id,
        {"name": "Wallet", "match": ["nl00 test 0000 0000 77"]},
    )
    assert result["reason"] == "reconfigure_successful"
    assert config(hass).own_names == ()
    assert "NL00TEST0000000077" in finance(hass).home.own_ibans


async def test_savings_account_flow(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    result = await hass.config_entries.subentries.async_init(
        (household(hass).entry_id, "savings_account"), context={"source": "user"}
    )
    options = {o["value"] for o in result["data_schema"].schema["account"].config["options"]}
    assert "hash-savings" in options
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"account": "hash-savings", "name": "Pot"}
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert result["type"] == FlowResultType.CREATE_ENTRY
    pot = _only(hass, "savings_account", "Pot")
    assert config(hass).savings_names == {"hash-savings": "Pot"}
    result = await _reconfigure(
        hass, "savings_account", pot.subentry_id, {"account": "hash-savings", "name": "Rainy Day"}
    )
    assert result["reason"] == "reconfigure_successful"
    assert config(hass).savings_names == {"hash-savings": "Rainy Day"}


async def test_fixed_cost_flow(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    result = await _add(hass, "fixed_cost", {"name": "Gym", "day": 5})
    assert result["errors"] == {"base": "invalid_fixed_cost"}
    result = await _add(hass, "fixed_cost", {"name": "Gym", "amount": 30.0})
    assert result["errors"] == {"base": "invalid_fixed_cost"}
    result = await _add(
        hass, "fixed_cost", {"name": "Gym", "day": 5, "amount": 30.0, "owner": "Person A"}
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    gym = _only(hass, "fixed_cost", "Gym")
    assert gym.data == {
        "match": "Gym",
        "ignore": False,
        "day": 5,
        "amount": 30.0,
        "owner": "Person A",
    }
    added = config(hass).fixed_edits.added
    assert [(c.name, c.day, c.amount, c.owner) for c in added] == [("Gym", 5, 30.0, "Person A")]
    assert "Gym" in [c.name for c in finance(hass).household.data.fixed_costs]

    # Fields left empty are cleared, not kept from before.
    result = await _reconfigure(
        hass, "fixed_cost", gym.subentry_id, {"name": "Gym", "ignore": True}
    )
    assert result["reason"] == "reconfigure_successful"
    gym = _only(hass, "fixed_cost", "Gym")
    assert gym.data == {"match": "Gym", "ignore": True, "day": None, "amount": None, "owner": None}
    edits = config(hass).fixed_edits
    assert edits.ignore == frozenset({"gym"}) and edits.added == ()


async def test_an_existing_household_gets_the_corrected_keywords(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    old = household_mock(
        hass,
        subentries=[
            sub(
                "category",
                "Bills",
                "vaste_lasten",
                key="vaste_lasten",
                keywords=["ziggo*", "essent*", "my bill"],
            ),
            sub("category", "Out", "uitjes", key="uitjes", keywords=["cinema"]),
            sub("category", "Shops", "winkelen", key="winkelen", keywords=["disney store*"]),
            # Without the default keyword: the household chose otherwise.
            sub("category", "Clothes", "kleding", key="kleding", keywords=["example clothes"]),
        ],
    )
    await setup(hass, entry)
    assert old.minor_version == 4
    keywords = {s.data["key"]: s.data["keywords"] for s in subentries(hass, "category")}
    assert keywords["vaste_lasten"] == ["ziggo*", "essent", "my bill"]
    assert keywords["uitjes"] == [
        "cinema",
        "ziggo dome*",
        "ziggodome*",
        "disneyland*",
        "disney on ice",
        "gemeentemuseum*",
    ]
    assert keywords["winkelen"] == ["disney store*"]
    assert keywords["kleding"] == ["example clothes"]
