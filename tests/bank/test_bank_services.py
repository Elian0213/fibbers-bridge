"""The bank and household actions and their websocket twins: transactions,
queries, budget, periods, accounts, rules, and who may call them."""

from __future__ import annotations

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.fibbers_bridge.const import DOMAIN
from custom_components.fibbers_bridge.finance.merchants import savings_key
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.setup import async_setup_component

from .conftest import (
    GOAL_SAVINGS_NUMBER,
    NOW,
    admin_client,
    household,
    refresh,
    setup,
    subentries,
    value,
    without_salary,
    ws_call,
)

ITEM_FIELDS = {
    "id",
    "date",
    "time",
    "booked",
    "amount",
    "currency",
    "description",
    "counterparty",
    "title",
    "note",
    "detail",
    "method",
    "income",
    "category",
    "category_label",
    "category_source",
    "kind",
    "transfer_account",
    "pending",
    "account",
}


async def test_transactions_service_returns_item_rows(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    hass.states.async_set("input_number.payday", "1")
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "payday_entity": "input_number.payday"}
    )
    await setup(hass, entry)
    # A salary was seen: the period runs from it, whatever day the helper says.
    groceries = hass.states.get("sensor.bank_boodschappen_periode")
    assert groceries.attributes["period_start"] == "2026-11-25"

    result = await hass.services.async_call(
        DOMAIN,
        "bank_transactions",
        {"start_date": "2026-11-01"},
        blocking=True,
        return_response=True,
    )
    rows = result["transactions"]
    assert all(set(t) == ITEM_FIELDS for t in rows)
    kinds = {(t["counterparty"], t["amount"]): (t["kind"], t["transfer_account"]) for t in rows}
    assert kinds[("Werkgever", 2500)] == ("income", None)
    # The 600 to the linked savings account is a transfer, named after that account.
    assert kinds[("Spaarrekening ···4321", -600)] == ("transfer", "Spaarrekening ···4321")
    groceries = next(t for t in rows if t["counterparty"] == "Albert Heijn")
    assert (groceries["kind"], groceries["category"], groceries["category_label"]) == (
        "expense",
        "boodschappen",
        "Groceries",
    )
    assert (groceries["category_source"], groceries["account"], groceries["currency"]) == (
        "rule",
        "Example Bank (NL)",
        "EUR",
    )
    assert all(t["date"] >= "2026-11-01" for t in rows)
    dates = [t["date"] for t in rows]
    assert dates == sorted(dates, reverse=True)
    only = await hass.services.async_call(
        DOMAIN,
        "bank_transactions",
        {"entry_id": entry.entry_id, "start_date": "2026-12-09", "end_date": "2026-12-09"},
        blocking=True,
        return_response=True,
    )
    assert [t["counterparty"] for t in only["transactions"]] == ["Albert Heijn"]
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "bank_transactions",
            {"start_date": "2026-12-10", "end_date": "2026-12-01"},
            blocking=True,
            return_response=True,
        )


@pytest.mark.parametrize(
    ("service", "response"), [("bank_refresh", False), ("bank_transactions", True)]
)
async def test_bank_services_need_admin(
    hass: HomeAssistant, entry: MockConfigEntry, hass_read_only_user, service: str, response: bool
) -> None:
    await setup(hass, entry)
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            service,
            {},
            blocking=True,
            return_response=response,
            context=Context(user_id=hass_read_only_user.id),
        )


async def test_bank_services_without_a_bank(hass: HomeAssistant) -> None:
    assert await async_setup_component(hass, DOMAIN, {})
    assert hass.services.has_service(DOMAIN, "bank_refresh")
    with pytest.raises(ServiceValidationError, match="No bank"):
        await refresh(hass)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "bank_transactions", {"entry_id": "nope"}, blocking=True, return_response=True
        )


async def test_transactions_with_time_account_and_limit(
    hass: HomeAssistant, goal_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await setup(hass, goal_entry)
    result = await hass.services.async_call(
        DOMAIN,
        "bank_transactions",
        {"account": "4567", "limit": 2},
        blocking=True,
        return_response=True,
    )
    first = result["transactions"][0]
    assert len(result["transactions"]) == 2
    assert (first["counterparty"], first["time"], first["account"]) == (
        "Jumbo",
        "14:32",
        "Example Bank (NL)",
    )
    assert first["id"] and first["title"] == "Jumbo"
    assert result["has_more"] is True
    # The next page starts after the last row of this one.
    older = await hass.services.async_call(
        DOMAIN,
        "bank_transactions",
        {"account": "4567", "limit": 2, "before": result["transactions"][-1]["id"]},
        blocking=True,
        return_response=True,
    )
    seen = {t["id"] for t in result["transactions"]}
    assert older["transactions"] and not seen & {t["id"] for t in older["transactions"]}
    with pytest.raises(ServiceValidationError, match="no transaction"):
        await hass.services.async_call(
            DOMAIN,
            "bank_transactions",
            {"limit": 2, "before": "nope"},
            blocking=True,
            return_response=True,
        )
    none = await hass.services.async_call(
        DOMAIN, "bank_transactions", {"account": "9999"}, blocking=True, return_response=True
    )
    assert none == {"transactions": [], "has_more": False}


async def test_transactions_websocket(
    hass: HomeAssistant,
    goal_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    hass_ws_client,
    hass_admin_user,
) -> None:
    freezer.move_to(NOW)
    await setup(hass, goal_entry)
    client = await admin_client(hass, hass_ws_client, hass_admin_user)
    # With a limit and no start date: the newest, whatever the period.
    reply = await ws_call(client, {"type": "fibbers_bridge/bank_transactions", "limit": 3})
    assert reply["success"]
    assert [t["date"] for t in reply["result"]["transactions"]] == [
        "2026-12-20",
        "2026-12-19",
        "2026-12-19",
    ]
    older = await ws_call(
        client, {"type": "fibbers_bridge/bank_transactions", "limit": 50, "account": "4567"}
    )
    assert older["result"]["transactions"][-1]["date"] == "2026-11-25"
    # Without a limit: this pay period.
    period = await ws_call(client, {"type": "fibbers_bridge/bank_transactions"})
    assert min(t["date"] for t in period["result"]["transactions"]) == "2026-12-18"
    gone = await ws_call(client, {"type": "fibbers_bridge/bank_transactions/recent"})
    assert not gone["success"] and gone["error"]["code"] == "unknown_command"


async def test_query_websocket_and_service(
    hass: HomeAssistant,
    goal_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    hass_ws_client,
    hass_admin_user,
) -> None:
    freezer.move_to(NOW)
    await setup(hass, goal_entry)
    client = await admin_client(hass, hass_ws_client, hass_admin_user)

    reply = await ws_call(client, {"type": "fibbers_bridge/bank_query"})
    assert reply["success"]
    assert reply["result"] == {
        "range": {"start": "2026-12-18", "end": "2026-12-20"},
        "total": 780,
        "count": 4,
        "rows": [{"key": {}, "total": 780, "count": 4}],
    }

    stores = await ws_call(
        client,
        {
            "type": "fibbers_bridge/bank_query",
            "categories": ["boodschappen"],
            "group_by": ["store"],
        },
    )
    assert [(r["key"]["store"], r["total"]) for r in stores["result"]["rows"]] == [
        ("Jumbo", 100),
        ("Albert Heijn", 50),
        ("Lidl", 30),
    ]

    per_period = await hass.services.async_call(
        DOMAIN,
        "bank_query",
        {
            "range": {"start": "2026-11-01"},
            "kinds": ["salary", "savings"],
            "group_by": ["period", "kind"],
            "order": "key",
        },
        blocking=True,
        return_response=True,
    )
    assert [(tuple(r["key"].values()), r["total"]) for r in per_period["rows"]] == [
        (("2026-11-25", "salary"), 3_000),
        (("2026-12-18", "salary"), 3_000),
        (("2026-12-18", "savings"), -300),
    ]

    by_account = await ws_call(
        client,
        {"type": "fibbers_bridge/bank_query", "group_by": ["account"], "accounts": ["4567"]},
    )
    assert by_account["result"]["rows"][0]["key"] == {"account": "Betaalrekening ···4567"}
    assert "NL00TEST0001234567" not in str(by_account)

    for bad in (
        {"range": {"period": -1}, "group_by": ["day"], "limit": 1},  # fine: one period back
        {"range": {"period": -5}},  # only two periods are known
        {"range": {"period": 1}},
        {"group_by": ["day", "shop", "kind"]},
        {"group_by": ["colour"]},
        {"kinds": ["gift"]},
        {"range": {"start": "2026-12-10", "end": "2026-12-01"}},
    ):
        reply = await ws_call(client, {"type": "fibbers_bridge/bank_query", **bad})
        if bad.get("limit"):
            assert reply["success"] and reply["result"]["range"]["start"] == "2026-11-25"
        else:
            assert not reply["success"], bad
            assert reply["error"]["code"] in ("invalid_format", "fibbers_bridge_error"), bad


async def test_budget_websocket_overrides_and_what_if(
    hass: HomeAssistant,
    goal_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    hass_ws_client,
    hass_admin_user,
) -> None:
    freezer.move_to(NOW)
    await setup(hass, goal_entry)
    client = await admin_client(hass, hass_ws_client, hass_admin_user)

    reply = await ws_call(client, {"type": "fibbers_bridge/bank_budget", "per_day": [30, 60]})
    assert reply["success"]
    budget = reply["result"]
    assert set(budget) == {"period", "goal", "what_if"}
    assert budget["period"] == {
        "start": "2026-12-18",
        "next_payday": "2027-01-25",
        "days": 38,
        "day": 3,
        "days_left": 36,
        "late": False,
        "override": False,
        "from_salary": True,
    }
    goal = budget["goal"]
    assert (goal["balance"], goal["goal"], goal["paydays_left"], goal["days_left"]) == (
        8_450,
        20_000,
        5,
        156,
    )
    # Nothing more spent: the savings, the current account at the start of today,
    # four salaries (no fixed costs found yet in one month of history) and what the
    # payday on the goal date saves.
    base = 8_450 + 1_234.56 + 100 + 4 * 3_000 + 1_975
    assert goal["base_at_goal"] == pytest.approx(base)
    assert budget["what_if"] == [
        {
            "per_day": 30,
            "projected": pytest.approx(base - 30 * 156),
            "difference": pytest.approx(base - 30 * 156 - 20_000),
        },
        {
            "per_day": 60,
            "projected": pytest.approx(base - 60 * 156),
            "difference": pytest.approx(base - 60 * 156 - 20_000),
        },
    ]
    assert (await ws_call(client, {"type": "fibbers_bridge/bank_budget"}))["result"][
        "what_if"
    ] == []

    # Another goal: 2,000 more is spread over this period and the five paydays.
    bigger = (await ws_call(client, {"type": "fibbers_bridge/bank_budget", "goal_amount": 22_000}))[
        "result"
    ]
    for part in ("needed_this_period", "needed_per_payday"):
        assert bigger["goal"][part] == pytest.approx(goal[part] + 2000 / 6, abs=0.01)
    assert bigger["goal"]["base_at_goal"] == pytest.approx(
        goal["base_at_goal"] + 2000 / 6, abs=0.01
    )
    sooner = (
        await ws_call(client, {"type": "fibbers_bridge/bank_budget", "goal_date": "2027-02-25"})
    )["result"]
    assert (sooner["goal"]["goal_date"], sooner["goal"]["days_left"]) == ("2027-02-25", 67)
    assert sooner["goal"]["paydays_left"] == 2
    none = (
        await ws_call(
            client, {"type": "fibbers_bridge/bank_budget", "goal_amount": 0, "per_day": [30]}
        )
    )["result"]
    assert (none["goal"], none["what_if"]) == (None, [])
    # The configured goal is untouched.
    assert household(hass).options["goal_amount"] == 20_000

    past = await ws_call(client, {"type": "fibbers_bridge/bank_budget", "goal_date": "2026-12-20"})
    assert not past["success"] and "after today" in past["error"]["message"]
    gone = await ws_call(client, {"type": "fibbers_bridge/bank_budget", "plan": "Krap"})
    assert not gone["success"]  # plans are gone

    service = await hass.services.async_call(
        DOMAIN, "bank_budget", {"per_day": [45]}, blocking=True, return_response=True
    )
    assert service["what_if"][0]["per_day"] == 45


async def test_periods_websocket_and_service(
    hass: HomeAssistant,
    goal_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    hass_ws_client,
    hass_admin_user,
) -> None:
    freezer.move_to(NOW)
    await setup(hass, goal_entry)
    client = await admin_client(hass, hass_ws_client, hass_admin_user)
    reply = await ws_call(client, {"type": "fibbers_bridge/bank_periods"})
    assert reply["success"]
    periods = reply["result"]["periods"]
    assert [(p["start"], p["end"], p["days"]) for p in periods] == [
        ("2026-11-25", "2026-12-17", 23),
        ("2026-12-18", "2026-12-20", 3),
    ]
    assert periods[-1] == {
        "start": "2026-12-18",
        "end": "2026-12-20",
        "days": 3,
        "income": 3_000,
        # One rent payment isn't a fixed cost yet: that takes three months.
        "fixed": 0,
        "variable": 780,
        "per_day": 260,
        "savings_net": 300,
        "categories": {"boodschappen": 180, "wonen": 600},
    }
    last = await hass.services.async_call(
        DOMAIN, "bank_periods", {"count": 1}, blocking=True, return_response=True
    )
    assert [p["start"] for p in last["periods"]] == ["2026-12-18"]
    too_many = await ws_call(client, {"type": "fibbers_bridge/bank_periods", "count": 14})
    assert not too_many["success"]


async def test_periods_without_a_salary_follow_the_payday_number(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    without_salary()
    await setup(hass, entry)
    result = await hass.services.async_call(
        DOMAIN, "bank_periods", {"count": 2}, blocking=True, return_response=True
    )
    assert [(p["start"], p["end"]) for p in result["periods"]] == [
        ("2026-10-25", "2026-11-24"),
        ("2026-11-25", "2026-12-20"),
    ]
    previous = await hass.services.async_call(
        DOMAIN, "bank_query", {"range": {"period": -1}}, blocking=True, return_response=True
    )
    assert previous["range"] == {"start": "2026-10-25", "end": "2026-11-24"}
    assert previous["total"] == 30  # the 20 Nov Jumbo


async def test_accounts_and_choosing_the_savings_account(
    hass: HomeAssistant, goal_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await setup(hass, goal_entry)
    result = await hass.services.async_call(
        DOMAIN, "bank_accounts", {}, blocking=True, return_response=True
    )
    accounts = result["banks"][0]["accounts"]
    assert [(a["name"], a["number"], a["linked"], a["savings_goal"]) for a in accounts] == [
        ("Betaalrekening", "···4567", True, False),
        ("Spaarrekening", "···4321", True, False),
        ("Oranje Spaarrekening", "A ···· 4567", False, True),
    ]
    assert result["banks"][0]["last_sync"]
    assert "NL00TEST0001234567" not in str(result)
    assert savings_key(GOAL_SAVINGS_NUMBER) == accounts[2]["key"]

    await hass.services.async_call(
        DOMAIN, "bank_set_savings_account", {"account": "hash-savings"}, blocking=True
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    # The goal's account is the household's option now.
    assert household(hass).options["savings_account"] == "hash-savings"
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "bank_set_savings_account", {"account": "nope"}, blocking=True
        )


async def test_accounts_websocket(
    hass: HomeAssistant,
    goal_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    hass_ws_client,
    hass_admin_user,
) -> None:
    freezer.move_to(NOW)
    await setup(hass, goal_entry)
    client = await admin_client(hass, hass_ws_client, hass_admin_user)
    reply = await ws_call(client, {"type": "fibbers_bridge/bank_accounts"})
    assert reply["success"]
    bank = reply["result"]["banks"][0]
    assert bank["entry_id"] == goal_entry.entry_id
    assert [a["savings_goal"] for a in bank["accounts"]] == [False, False, True]


async def test_add_rule_service(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await setup(hass, entry)
    await hass.services.async_call(
        DOMAIN,
        "bank_add_rule",
        {"category": "boodschappen", "keyword": "Thuisbezorgd.nl"},
        blocking=True,
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    groceries = next(s for s in subentries(hass, "category") if s.data["key"] == "boodschappen")
    assert groceries.data["keywords"][-1] == "thuisbezorgd.nl"
    assert value(hass, "sensor.bank_boodschappen_periode") == 42.10 + 12
    assert value(hass, "sensor.bank_bezorgd_periode") == 0
    # Once is enough.
    await hass.services.async_call(
        DOMAIN,
        "bank_add_rule",
        {"category": "Boodschappen", "keyword": " thuisbezorgd.NL "},
        blocking=True,
    )
    groceries = next(s for s in subentries(hass, "category") if s.data["key"] == "boodschappen")
    assert groceries.data["keywords"].count("thuisbezorgd.nl") == 1
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "bank_add_rule", {"category": "nope", "keyword": "x"}, blocking=True
        )


async def test_set_category_service(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await setup(hass, entry)
    rows = (
        await hass.services.async_call(
            DOMAIN, "bank_transactions", {"limit": 50}, blocking=True, return_response=True
        )
    )["transactions"]
    delivery = next(t for t in rows if t["category"] == "bezorgd")
    result = await hass.services.async_call(
        DOMAIN,
        "bank_set_category",
        {"transaction_id": delivery["id"], "category": "boodschappen"},
        blocking=True,
        return_response=True,
    )
    assert result == {"id": delivery["id"], "category": "boodschappen"}
    await hass.async_block_till_done(wait_background_tasks=True)
    assert value(hass, "sensor.bank_boodschappen_periode") == 42.10 + 12
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "bank_set_category",
            {"transaction_id": delivery["id"], "category": "nope"},
            blocking=True,
            return_response=True,
        )


ADMIN_SERVICES = {
    "bank_accounts": ({}, True),
    "bank_set_savings_account": ({"account": "none"}, False),
    "bank_add_rule": ({"category": "overig", "keyword": "x"}, False),
    "bank_set_category": ({"transaction_id": "x", "category": "overig"}, False),
    "bank_rename_savings_account": ({"account": "hash-savings", "name": "Pot"}, False),
    "bank_set_aside": ({"account": "hash-savings"}, False),
    "bank_query": ({}, True),
    "bank_budget": ({}, True),
    "bank_periods": ({}, True),
    "bank_savings": ({}, True),
    "bank_day_budget": ({}, True),
}


@pytest.mark.parametrize("service", list(ADMIN_SERVICES))
async def test_new_bank_services_need_admin(
    hass: HomeAssistant, entry: MockConfigEntry, hass_read_only_user, service: str
) -> None:
    await setup(hass, entry)
    data, response = ADMIN_SERVICES[service]
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            service,
            data,
            blocking=True,
            return_response=response,
            context=Context(user_id=hass_read_only_user.id),
        )


@pytest.mark.parametrize(
    "command",
    [
        "bank_transactions",
        "bank_query",
        "bank_budget",
        "bank_periods",
        "bank_accounts",
        "bank_savings",
        "bank_day_budget",
        "set_category",
        "rename_savings_account",
        "set_aside",
    ],
)
async def test_bank_websocket_commands_need_admin(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    hass_ws_client,
    hass_read_only_access_token,
    command: str,
) -> None:
    await setup(hass, entry)
    reader = await hass_ws_client(hass, hass_read_only_access_token)
    fields = {"set_category": {"transaction_id": "x"}, "rename_savings_account": {"account": "hash-savings"},
              "set_aside": {"account": "hash-savings"}}  # fmt: skip
    reply = await ws_call(reader, {"type": f"fibbers_bridge/{command}", **fields.get(command, {})})
    assert not reply["success"] and reply["error"]["code"] == "unauthorized"


@pytest.mark.parametrize("command", ["categories", "savings_accounts", "spending_table"])
async def test_reading_commands_are_open_to_any_user(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    hass_ws_client,
    hass_read_only_access_token,
    command: str,
) -> None:
    await setup(hass, entry)
    reader = await hass_ws_client(hass, hass_read_only_access_token)
    reply = await ws_call(reader, {"type": f"fibbers_bridge/{command}"})
    assert reply["success"], reply


async def test_bank_websocket_without_a_bank(hass: HomeAssistant, hass_ws_client) -> None:
    assert await async_setup_component(hass, DOMAIN, {})
    client = await hass_ws_client(hass)
    reply = await ws_call(client, {"type": "fibbers_bridge/bank_budget"})
    assert not reply["success"] and reply["error"]["code"] == "fibbers_bridge_error"
    assert "household" in reply["error"]["message"]
