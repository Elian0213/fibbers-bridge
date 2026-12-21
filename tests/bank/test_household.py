"""The household across bank entries: own accounts, roles and persons.

The pure part builds a `Household` from two members; the rest sets up two bank
entries (Person A at Bank A, Person B at Bank B) with the made-up household of
`household_data` and checks that transfers between them aren't spending.
"""

from __future__ import annotations

import asyncio
from datetime import date
import sqlite3
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.fibbers_bridge.bank.coordinator import HOUSEHOLD
from custom_components.fibbers_bridge.bank.household_coordinator import BANKS
from custom_components.fibbers_bridge.bank.logic import household as hh
from custom_components.fibbers_bridge.bank.settings import settings
from custom_components.fibbers_bridge.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from . import household_data as data
from .test_bank import FakeClient

NOW = "2026-12-20T12:00:00+01:00"

MEMBER_A = hh.Member(
    "entry-a",
    "Person A",
    (data.ACCOUNT_A, data.ACCOUNT_JOINT, data.ACCOUNT_SAVINGS),
    roles={"hash-joint": "joint"},
)
MEMBER_B = hh.Member("entry-b", "Person B", (data.ACCOUNT_B,), extra_ibans=data.IBAN_ELSEWHERE)


def test_every_linked_account_and_extra_iban_is_own() -> None:
    home = hh.build([MEMBER_A, MEMBER_B])
    assert home.own_ibans == {
        data.IBAN_A,
        data.IBAN_B,
        data.IBAN_JOINT,
        data.IBAN_SAVINGS,
        data.IBAN_ELSEWHERE,
    }
    assert home.persons == ("Person A", "Person B")
    assert home.savings_ibans == {data.IBAN_SAVINGS}


def test_roles_default_by_account_type_and_follow_the_options() -> None:
    home = hh.build([MEMBER_A, MEMBER_B])
    roles = {a.key: (a.role, a.person) for a in home.accounts}
    assert roles == {
        "hash-a": ("person", "Person A"),
        "hash-joint": ("joint", None),
        "hash-savings": ("savings", None),
        "hash-b": ("person", "Person B"),
    }
    # A savings account picked as an ordinary one, and an unknown role ignored.
    other = hh.Member(
        "entry-a", "Person A", (data.ACCOUNT_SAVINGS,), roles={"hash-savings": "person"}
    )
    assert hh.build([other]).keys("person") == {"hash-savings"}
    odd = hh.Member("entry-a", "Person A", (data.ACCOUNT_A,), roles={"hash-a": "pension"})
    assert hh.build([odd]).keys("person") == {"hash-a"}


def test_an_account_both_link_is_kept_once_with_the_first_entry() -> None:
    both = hh.Member("entry-b", "Person B", (data.ACCOUNT_B, data.ACCOUNT_JOINT))
    home = hh.build([MEMBER_A, both])
    joint = [a for a in home.accounts if a.key == "hash-joint"]
    assert [(a.entry_id, a.role) for a in joint] == [("entry-a", "joint")]


def test_the_options_savings_account_counts_as_savings() -> None:
    picked = hh.Member("entry-a", "Person A", (data.ACCOUNT_A,), savings_account="hash-a")
    assert hh.build([picked]).keys("savings") == {"hash-a"}
    unlinked = hh.Member("entry-a", "Person A", (), savings_account="cp:0123456789abcdef")
    assert hh.build([unlinked]).savings_keys == {"cp:0123456789abcdef"}


def test_account_key_is_stable_without_a_hash() -> None:
    a = {"uid": "u1", "account_id": {"iban": "nl00 test 0000 0000 01"}}
    b = {"uid": "u2", "account_id": {"iban": data.IBAN_A}}
    assert hh.account_key(a) == hh.account_key(b)
    assert hh.account_key(a).startswith("iban:") and "NL00" not in hh.account_key(a)
    assert hh.account_label(data.ACCOUNT_A) == "Current account ···0001"


# --- two bank entries in Home Assistant -------------------------------------------------


def _entry(name: str, title: str, accounts: list[dict], pem: str, **options) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        entry_id=f"entry-{name}",
        title=title,
        unique_id=f"unique-{name}",
        data={
            "kind": "enable_banking",
            "application_id": "00000000-0000-0000-0000-000000000000",
            "private_key": pem,
            "redirect_url": "https://my.home-assistant.io/redirect/oauth",
            "country": "NL",
            "aspsp": title,
            "psu_type": "personal",
            "session_id": f"sess-{name}",
            "valid_until": "2027-06-18T00:00:00+00:00",
            "accounts": accounts,
        },
        options={"payday_entity": "", **options},
        minor_version=2,
    )


@pytest.fixture(autouse=True)
def fake_bank():
    FakeClient.reset()
    FakeClient.transactions = data.transactions()
    FakeClient.balances = {uid: data.balances(uid) for uid in data.BALANCES}
    with patch("custom_components.fibbers_bridge.bank.coordinator.EnableBankingClient", FakeClient):
        yield FakeClient


@pytest.fixture
def entries(hass: HomeAssistant, pem: str) -> tuple[MockConfigEntry, MockConfigEntry]:
    a = _entry(
        "a",
        "Bank A",
        [data.ACCOUNT_A, data.ACCOUNT_JOINT, data.ACCOUNT_SAVINGS],
        pem,
        person_name="Person A",
        account_roles={"hash-joint": "joint"},
        savings_account="hash-savings",
        income_match="employer a",
        december_day=19,
        december_weekday="friday",
        allowance_match="allowance",
        allowance_day=15,
        goal_amount=8000,
        goal_date="2027-06-25",
    )
    b = _entry(
        "b",
        "Bank B",
        [data.ACCOUNT_B],
        pem,
        person_name="Person B",
        extra_own_ibans=data.IBAN_ELSEWHERE,
        income_match="employer b",
        payday_day=1,
    )
    a.add_to_hass(hass)
    b.add_to_hass(hass)
    return a, b


async def _setup_both(hass: HomeAssistant, entries) -> None:
    await hass.config_entries.async_setup(entries[0].entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


async def _kinds(hass: HomeAssistant, entry_id: str) -> dict[tuple[str, str], str]:
    result = await hass.services.async_call(
        DOMAIN,
        "bank_transactions",
        {"entry_id": entry_id, "start_date": "2026-09-01"},
        blocking=True,
        return_response=True,
    )
    return {(t["date"], t["shop"]): t["kind"] for t in result["transactions"]}


async def test_transfers_between_partners_are_internal(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    home = hass.data[DOMAIN][HOUSEHOLD]
    assert home.persons == ("Person A", "Person B")

    a = await _kinds(hass, "entry-a")
    b = await _kinds(hass, "entry-b")
    # Partner to partner, at two banks: neither side is spending or income.
    assert a[("2026-12-05", "Person B")] == "own"
    assert b[("2026-12-05", "Person A")] == "own"
    # To the joint account at the other bank, and to an extra own IBAN.
    assert b[("2026-12-01", "Person B")] == "own"
    assert b[("2026-12-07", "Person B")] == "own"
    # To and from savings.
    assert a[("2026-12-19", "Person A")] == "savings"
    # Spending stays spending.
    assert a[("2026-12-20", "Electronics shop")] == "spend"


async def test_unloading_a_partner_rebuilds_the_household(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    assert await hass.config_entries.async_unload("entry-b")
    await hass.async_block_till_done(wait_background_tasks=True)
    home = hass.data[DOMAIN][HOUSEHOLD]
    assert home.persons == ("Person A",)
    assert data.IBAN_B not in home.own_ibans
    a = await _kinds(hass, "entry-a")
    # Without Person B's bank their account is a stranger's again.
    assert a[("2026-12-05", "Person B")] == "extra_income"


async def test_accounts_service_names_roles_and_persons(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    result = await hass.services.async_call(DOMAIN, "bank_accounts", {}, blocking=True, return_response=True)
    seen = {(a["name"], a["role"], a["person"]) for bank in result["banks"] for a in bank["accounts"]}
    assert seen == {
        ("Current account", "person", "Person A"),
        ("Joint account", "joint", None),
        ("Savings account", "savings", None),
        ("Current account", "person", "Person B"),
    }
    assert data.IBAN_A not in str(result)


async def test_person_options_set_the_name_and_roles(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    result = await hass.config_entries.options.async_init("entry-a")
    assert result["menu_options"] == ["general", "person", "household", "categories"]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "person"}
    )
    assert result["step_id"] == "person"
    fields = [str(key) for key in result["data_schema"].schema]
    assert fields[:4] == [
        "person_name",
        "Current account ···0001",
        "Joint account ···0003",
        "Savings account ···0004",
    ]
    defaults = {str(k): k.default() for k in result["data_schema"].schema if callable(k.default)}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            **defaults,
            "person_name": " Person C ",
            "Joint account ···0003": "person",
        },
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)
    entry = hass.config_entries.async_get_entry("entry-a")
    assert entry.options["person_name"] == "Person C"
    assert entry.options["account_roles"]["hash-joint"] == "person"
    home = hass.data[DOMAIN][HOUSEHOLD]
    assert home.persons == ("Person C", "Person B")
    assert home.account("hash-joint").person == "Person C"


def _household(hass: HomeAssistant):
    return hass.data[DOMAIN][BANKS].host.data


async def test_incomes_period_and_fixed_costs_of_the_household(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    home = _household(hass)
    assert hass.data[DOMAIN][BANKS].host.config_entry.entry_id == "entry-a"
    assert [(i.person, i.kind, i.next_date, i.amount) for i in home.incomes] == [
        ("Person A", "salary", date(2027, 1, 25), 3000),
        ("Person A", "allowance", date(2027, 1, 15), 300),
        # New Year's Day is a holiday: the Thursday before.
        ("Person B", "salary", date(2026, 12, 31), 2000),
    ]
    assert home.main.person == "Person A"
    assert (home.period.start, home.period.next_payday) == (date(2026, 12, 18), date(2027, 1, 25))
    assert [c.name for c in home.fixed_costs] == [
        "Energy Company",
        "Insurer",
        "Landlord",
        "Phone Company",
        "Streaming Service",
    ]
    # The allowance is regular income, not extra income.
    kinds = await _kinds(hass, "entry-a")
    assert kinds[("2026-12-15", "Allowance office")] == "salary"


async def test_queries_use_the_household_period_for_any_bank(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    result = await hass.services.async_call(
        DOMAIN,
        "bank_query",
        {"entry_id": "entry-b", "range": {"period": -1}, "group_by": ["account"]},
        blocking=True,
        return_response=True,
    )
    # Person B's own salary days don't cut the periods; Person A's do.
    assert result["range"] == {"start": "2026-11-25", "end": "2026-12-17"}
    assert [r["key"]["account"] for r in result["rows"]] == ["Current account ···0002"]
    every = await hass.services.async_call(
        DOMAIN, "bank_query", {"group_by": ["account"]}, blocking=True, return_response=True
    )
    # Person B spent nothing this period; Person A and the joint account did.
    assert [r["key"]["account"] for r in every["rows"]] == [
        "Current account ···0001",
        "Joint account ···0003",
    ]


async def test_every_entry_uses_the_household_period(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    """Person B is paid on the 1st, but B's category sensors and default
    transactions follow Person A's period, like the day budget does."""
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    home = _household(hass)
    for entry in entries:
        data_ = entry.runtime_data.data
        assert data_.period_start == home.period.start == date(2026, 12, 18)
    states = [s for s in hass.states.async_all("sensor") if s.entity_id.endswith("_periode")]
    assert states and {s.attributes["period_start"] for s in states} == {"2026-12-18"}
    budget = hass.states.get("sensor.household_day_budget").attributes["period"]
    assert budget["start"] == "2026-12-18"


async def test_household_options_only_on_the_host(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    result = await hass.config_entries.options.async_init("entry-b")
    assert "household" not in result["menu_options"]

    result = await hass.config_entries.options.async_init("entry-a")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "household"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"fixed_costs": "Landlord"}
    )
    assert result["errors"] == {"fixed_costs": "invalid_fixed_costs"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"main_earner": "Person B", "fixed_costs": "- Streaming service\nLandlord = Rent"},
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)
    home = _household(hass)
    assert home.main.person == "Person B"
    assert (home.period.start, home.period.next_payday) == (date(2026, 12, 1), date(2026, 12, 31))
    assert "Rent" in [c.name for c in home.fixed_costs]
    assert "Streaming Service" not in [c.name for c in home.fixed_costs]


async def test_the_next_entry_hosts_when_the_host_is_removed(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    await hass.config_entries.async_remove("entry-a")
    await hass.async_block_till_done(wait_background_tasks=True)
    banks = hass.data[DOMAIN][BANKS]
    assert banks.host is not None and banks.host.config_entry.entry_id == "entry-b"
    assert _household(hass).main.person == "Person B"


async def test_household_savings_sensor_and_service(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    state = hass.states.get("sensor.household_savings")
    assert float(state.state) == 5000
    attributes = state.attributes
    assert (attributes["goal"], attributes["goal_date"], attributes["paydays_left"]) == (
        8000,
        "2027-06-25",
        6,
    )
    assert attributes["needed_per_payday"] == 500
    assert (attributes["projected_at_goal_date"], attributes["shortfall"]) == (5900, 2100)
    assert attributes["last_withdrawal"] == "2026-12-19"
    assert attributes["months"][-1] == {
        "month": "2026-12",
        "in": 300,
        "out": 200,
        "net": 100,
        "balance": 5000,
    }
    assert "needed_this_period" not in attributes
    assert attributes["avg_per_payday"] == 150
    assert (attributes["total_in"], attributes["total_out"]) == (1200, 200)
    assert (attributes["withdrawn_this_month"], attributes["first_deposit_date"]) == (200, "2026-09-25")
    remaining = attributes["paydays_remaining"]
    assert len(remaining) == attributes["paydays_left"]
    assert remaining[0] == {"date": "2027-01-25", "person": "Person A"}
    assert 5000 + 6 * attributes["avg_per_payday"] == attributes["projected_at_goal_date"]
    # Only the host has the household's sensors, on one Household device.
    entity = er.async_get(hass).async_get("sensor.household_savings")
    assert entity.config_entry_id == "entry-a" and entity.unique_id == "household_savings"

    result = await hass.services.async_call(
        DOMAIN, "bank_savings", {"months": 2}, blocking=True, return_response=True
    )
    assert result["balance"] == 5000
    assert [m["month"] for m in result["months"]] == ["2026-11", "2026-12"]
    assert result["withdrawals"] == [
        {
            "date": "2026-12-19",
            "amount": 200,
            "probably_for": {"name": "Electronics Shop", "amount": 180, "date": "2026-12-20"},
        }
    ]
    # "Probably for" stays out of entity state.
    assert "Electronics" not in str(state.attributes)


async def test_periods_split_fixed_costs_from_variable_spending(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    result = await hass.services.async_call(
        DOMAIN, "bank_periods", {"count": 2}, blocking=True, return_response=True
    )
    previous, current = result["periods"]
    assert (previous["start"], previous["end"]) == ("2026-11-25", "2026-12-17")
    assert current == {
        "start": "2026-12-18",
        "end": "2026-12-20",
        "days": 3,
        "income": 3000,
        "fixed": 25,  # the phone company
        "variable": 275,  # the supermarket and the electronics shop
        "per_day": 91.67,
        "savings_net": 100,
        "categories": {"overig": 300},
    }
    # Insurance, rent, streaming and energy fell in the previous period.
    assert previous["fixed"] == 130 + 1200 + 15 + 110
    # Three days in: compared with the previous period's first three days.
    assert previous["to_date"]["days"] == 3 and previous["to_date"]["end"] == "2026-11-27"
    comparison = result["comparison"]
    assert comparison["days"] == 3
    assert comparison["current"]["variable"] == 275
    assert comparison["previous_to_date"]["total"] == previous["to_date"]["total"]
    assert comparison["previous_full"]["total"] == previous["fixed"] + previous["variable"]
    assert comparison["difference"]["total"] == round(
        comparison["current"]["total"] - comparison["previous_to_date"]["total"], 2
    )


async def test_day_budget_sensor_service_and_history(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    today = round(4350 / 11, 2)  # 4,480 at the start of today − the insurance, over 11 days
    state = hass.states.get("sensor.household_day_budget")
    assert float(state.state) == round(today - 180, 2)
    attributes = state.attributes
    assert attributes["today"] == {"date": "2026-12-20", "budget": today, "spent": 180, "left": round(today - 180, 2)}
    assert attributes["tomorrow"]["budget"] == 417
    christmas = attributes["week_from_tomorrow"]["days"][4]
    assert christmas["date"] == "2026-12-25" and christmas["note_key"] == "holiday"
    assert christmas["note_params"]["name"]
    assert attributes["next_income"] == {"date": "2026-12-31", "person": "Person B", "amount": 2000}
    assert attributes["explanation_key"] == "until_income"
    assert attributes["period"]["days_total"] == 38
    assert attributes["currency"] == "EUR"
    # Paid on the 19th; January's falls in this 38-day period too, so it's open again.
    phone = {c["name"]: c for c in attributes["fixed_costs"]}["Phone Company"]
    assert (phone["status"], phone["due_date"]) == ("open", "2027-01-19")
    due = [(d["name"], d["due_date"], d["status"]) for d in attributes["fixed_costs_due"]]
    assert ("Phone Company", "2026-12-19", "paid") in due
    summary = attributes["fixed_costs_summary"]
    assert summary["to_keep"] == sum(d["amount"] for d in attributes["fixed_costs_due"] if d["status"] != "paid")
    signals = hass.states.get("sensor.household_money_health").attributes["signals"]
    fixed = next(s for s in signals if s["key"].startswith("fixed_costs"))
    assert fixed["params"]["amount"] == summary["to_keep"]
    assert [i["person"] for i in attributes["incomes"]] == ["Person A", "Person A", "Person B"]

    ahead = await hass.services.async_call(
        DOMAIN, "bank_day_budget", {"date": "2026-12-31"}, blocking=True, return_response=True
    )
    assert ahead["today"]["budget"] == round((2000 - 1215 - 342.86) / 15, 2)
    with pytest.raises(ServiceValidationError, match="62"):
        await hass.services.async_call(
            DOMAIN, "bank_day_budget", {"date": "2027-06-01"}, blocking=True, return_response=True
        )

    # Today's budget is kept, for next week's look back.
    await hass.async_block_till_done(wait_background_tasks=True)
    with sqlite3.connect(hass.config.path("fibbers_bridge.db")) as conn:
        kept = conn.execute("SELECT date, budget FROM budget_history").fetchall()
    assert kept == [("2026-12-20", today)]


async def test_last_week_reads_the_kept_budgets_after_a_restart(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    kept = hass.states.get("sensor.household_day_budget").attributes["today"]["budget"]
    await hass.config_entries.async_reload("entry-a")
    await hass.async_block_till_done(wait_background_tasks=True)
    freezer.move_to("2026-12-28T12:00:00+01:00")
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    last_week = hass.states.get("sensor.household_day_budget").attributes["last_week"]
    assert (last_week["start"], last_week["end"]) == ("2026-12-21", "2026-12-27")
    freezer.move_to("2027-01-04T12:00:00+01:00")
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    days = hass.states.get("sensor.household_day_budget").attributes["last_week"]["days"]
    assert days[0]["date"] == "2026-12-28" and days[0]["budget"] is not None
    result = await hass.services.async_call(
        DOMAIN, "bank_day_budget", {"date": "2026-12-20"}, blocking=True, return_response=True
    )
    assert result["today"]["budget"] == kept


async def test_past_days_without_a_kept_budget_are_rebuilt(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    attributes = hass.states.get("sensor.household_day_budget").attributes
    last_week = attributes["last_week"]
    assert last_week["budget"] is not None
    assert {d["budget_source"] for d in last_week["days"]} == {"reconstructed"}
    assert all(d["budget"] is not None for d in last_week["days"])
    week = attributes["this_week"]
    assert (week["start"], week["end"]) == ("2026-12-14", "2026-12-20")
    assert week["days"][-1]["budget"] == attributes["today"]["budget"]
    assert week["days"][-1]["budget_source"] == "plan"
    assert week["total"] == round(sum(d["budget"] for d in week["days"]), 2)
    assert week["spent"] == round(sum(d["spent"] for d in week["days"]), 2)

    # A day rebuilt afterwards comes out as the budget kept on it.
    kept = attributes["today"]["budget"]
    host = hass.data[DOMAIN][BANKS].host
    freezer.move_to("2026-12-21T12:00:00+01:00")
    assert host._derive(date(2026, 12, 20), as_of=True).plan.budget(date(2026, 12, 20)) == kept
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    week = hass.states.get("sensor.household_day_budget").attributes["this_week"]
    assert week["start"] == "2026-12-21" and week["days"][0]["budget_source"] == "plan"
    assert hass.states.get("sensor.household_day_budget").attributes["last_week"]["days"][-1] == {
        "date": "2026-12-20",
        "spent": 180,
        "budget": kept,
        "budget_source": "kept",
        "no_money": False,
    }


def _zorgtoeslag(fake) -> None:
    fake.transactions["uid-joint"] += [
        data.raw(123, d, "Belastingdienst", text="Zorgtoeslag 2026")
        for d in ("2026-10-20", "2026-11-19", "2026-12-18")
    ]


async def test_belastingdienst_allowances_are_found(
    hass: HomeAssistant, entries, fake_bank, freezer: FrozenDateTimeFactory
) -> None:
    _zorgtoeslag(fake_bank)
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    attributes = hass.states.get("sensor.household_day_budget").attributes
    found = [i for i in attributes["incomes"] if i["name"] == "zorgtoeslag"]
    assert found == [
        {
            "person": "Joint",
            "kind": "allowance",
            "last_date": "2026-12-18",
            "last_amount": 123,
            "next_date": "2027-01-19",
            "amount": 123,
            "late": False,
            "name": "zorgtoeslag",
            "label": "Healthcare allowance",
        }
    ]
    assert [i["name"] for i in attributes["incomes"]].count(None) == 3  # two salaries and the allowance rule
    # It's money to count on: the day it comes starts a new stretch of the budget.
    ahead = await hass.services.async_call(
        DOMAIN, "bank_day_budget", {"date": "2027-01-18"}, blocking=True, return_response=True
    )
    assert ahead["tomorrow"]["note_key"] == "income_expected"
    assert ahead["tomorrow"]["note_params"] == {"person": "Joint"}


async def test_a_configured_allowance_isnt_found_twice(
    hass: HomeAssistant, entries, fake_bank, freezer: FrozenDateTimeFactory
) -> None:
    _zorgtoeslag(fake_bank)
    hass.config_entries.async_update_entry(
        entries[0], options={**entries[0].options, "allowance_match": "allowance, belastingdienst"}
    )
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    incomes = hass.states.get("sensor.household_day_budget").attributes["incomes"]
    assert [(i["kind"], i["name"]) for i in incomes].count(("allowance", None)) == 1
    assert all(i["name"] is None for i in incomes)


async def test_money_health_sensor(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    state = hass.states.get("sensor.household_money_health")
    # 2,100 short of the goal is more than a quarter of it.
    assert state.state == "attention"
    assert state.attributes["options"] == ["good", "almost", "attention"]
    # Last week's budgets are rebuilt from the transactions: nothing was kept yet.
    assert state.attributes["signals"] == [
        {"level": "ok", "key": "last_week_under", "params": {"amount": 2713.64}},
        {"level": "bad", "key": "savings_behind", "params": {"shortfall": 2100}},
        {"level": "ok", "key": "fixed_costs_covered", "params": {"amount": 1480}},
    ]
    assert state.attributes["advice"] == [
        {"key": "save_on_payday", "params": {"amount": 500, "date": "2027-01-25"}},
        {"key": "stop_savings_withdrawals", "params": {"amount": 200}},
    ]


async def test_diagnostics_keep_the_household_out(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    from custom_components.fibbers_bridge.diagnostics import async_get_config_entry_diagnostics

    freezer.move_to(NOW)
    hass.config_entries.async_update_entry(
        entries[0],
        options={
            **entries[0].options,
            "fixed_costs": "Landlord = Rent\n+ Gym, 5, 30, Person A",
            "main_earner": "Person A",
            "savings_anchor_amount": 4321,
        },
    )
    await _setup_both(hass, entries)
    diag = await async_get_config_entry_diagnostics(hass, entries[0])
    household = diag["household"]
    assert household["entries"] == 2 and household["persons"] == 2
    assert household["accounts_by_role"] == {"person": 2, "joint": 1, "savings": 1}
    assert household["fixed_costs"] == 6 and household["explanation"] == "until_income"
    for key in ("person_name", "income_match", "allowance_match", "fixed_costs", "main_earner",
                "account_roles", "extra_own_ibans", "goal_amount", "savings_anchor_amount"):
        assert diag["options"].get(key, "**REDACTED**") == "**REDACTED**", key
    text = repr(diag)
    for secret in ("Person", "Employer", "Landlord", "Gym", "NL00TEST", "hash-", "3000", "4321", "8000"):
        assert secret not in text, secret
    # Only the host has the household.
    assert (await async_get_config_entry_diagnostics(hass, entries[1]))["household"] is None


async def test_budget_projects_the_household_to_the_goal_date(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    result = await hass.services.async_call(
        DOMAIN, "bank_budget", {"per_day": [30]}, blocking=True, return_response=True
    )
    goal = result["goal"]
    assert (goal["days_left"], goal["paydays_left"], goal["shortfall"]) == (187, 6, 2100)
    # 5,000 saved + 4,480 on the current accounts + 6 × 5,300 income − 6 months of
    # fixed costs (8,880).
    assert goal["base_at_goal"] == 32_400
    assert result["what_if"] == [{"per_day": 30, "projected": 26_790, "difference": 18_790}]


async def test_settings_are_taken_over_once_from_every_entry(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    """Both entries' rules are merged and B's own IBAN counts for the household;
    the entries' old options stay, unused."""
    a, b = entries
    hass.config_entries.async_update_entry(a, options={**a.options, "rules": "hobby: example shop\n"})
    hass.config_entries.async_update_entry(b, options={**b.options, "rules": "hobby: club\nboodschappen: lidl\n"})
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    store = settings(hass)
    # The 0.13 default categories are appended once to the edited rules.
    assert store.categories == ["hobby", "boodschappen", "betaalverzoek", "bezorgd", "drogist_apotheek", "bankkosten", "overig"]
    assert [r.keyword for r in store.rules][:3] == ["example shop", "club", "lidl"]
    assert data.IBAN_ELSEWHERE in store.data["own_ibans"]
    assert data.IBAN_ELSEWHERE in hass.data[DOMAIN][HOUSEHOLD].own_ibans
    assert b.options["extra_own_ibans"] == data.IBAN_ELSEWHERE
    assert {e.runtime_data.categories == store.categories for e in entries} == {True}


async def test_categories_command_lists_labels_icons_and_order(
    hass: HomeAssistant, entries, hass_ws_client
) -> None:
    await _setup_both(hass, entries)
    await settings(hass).async_update(
        {"rules": "hobby: example shop\nboodschappen: lidl\n", "categories": "hobby = Hobby, mdi:palette"}
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "fibbers_bridge/categories"})
    reply = await client.receive_json()
    assert reply["success"]
    assert reply["result"]["language"] == "en"
    assert [(c["key"], c["label"], c["icon"], c["order"]) for c in reply["result"]["categories"]] == [
        ("hobby", "Hobby", "mdi:palette", 0),
        ("boodschappen", "Groceries", "mdi:cart-outline", 1),
        ("overig", "Other", "mdi:dots-horizontal-circle-outline", 2),
    ]
    hass.config.language = "nl"
    await client.send_json_auto_id({"type": "fibbers_bridge/categories"})
    reply = await client.receive_json()
    assert reply["result"]["categories"][1]["label"] == "Boodschappen"


async def test_own_counterparties_are_not_spending(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    store = settings(hass)
    await store.async_update({"own_counterparties": "Example Wallet\nNL00TEST0000000077"})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert store.own_names() == ["example wallet"]
    assert "NL00TEST0000000077" in hass.data[DOMAIN][HOUSEHOLD].own_ibans


async def test_spending_table_command(hass: HomeAssistant, entries, hass_ws_client) -> None:
    await _setup_both(hass, entries)
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "fibbers_bridge/spending_table", "months": 3})
    reply = await client.receive_json()
    assert reply["success"], reply
    result = reply["result"]
    assert result["basis"] == "month" and len(result["columns"]) == 3
    assert result["columns"][-1]["partial"] is True
    assert result["threshold"] == {"pct": 25.0, "min": 10.0}
    first = result["rows"][0]
    assert {"category", "label", "icon", "values", "flags", "total", "average"} <= set(first)
    assert all(len(r["values"]) == 3 for r in result["rows"])
    await client.send_json_auto_id({"type": "fibbers_bridge/spending_table", "periods": 2})
    reply = await client.receive_json()
    assert reply["success"] and reply["result"]["basis"] == "period"
    await client.send_json_auto_id({"type": "fibbers_bridge/spending_table", "months": 2, "periods": 2})
    assert not (await client.receive_json())["success"]


async def _held_reload(hass: HomeAssistant, entry: MockConfigEntry, gate: asyncio.Event):
    """Reload `entry`, its setup waiting at `gate`: the window an options change
    opens. Returns the reload task once the entry is unloaded and waiting."""
    from custom_components.fibbers_bridge.bank import entry as bank_entry

    original = bank_entry.async_setup_entry
    started = asyncio.Event()

    async def held(hass_: HomeAssistant, entry_: MockConfigEntry) -> bool:
        started.set()
        await gate.wait()
        return await original(hass_, entry_)

    patcher = patch.object(bank_entry, "async_setup_entry", held)
    patcher.start()
    task = hass.async_create_task(hass.config_entries.async_reload(entry.entry_id))
    await started.wait()
    patcher.stop()
    return task


async def test_a_query_during_a_reload_waits_for_it(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    """An options change reloads the entry; a query in that window is answered
    once the bank is back instead of failing with "No bank is set up"."""
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    gate = asyncio.Event()
    reload = await _held_reload(hass, entries[0], gate)
    assert hass.data[DOMAIN][BANKS].host is None
    query = hass.async_create_task(
        hass.services.async_call(
            DOMAIN, "bank_query", {"group_by": ["category"]}, blocking=True, return_response=True
        )
    )
    await asyncio.sleep(0)
    assert not query.done()
    gate.set()
    await reload
    freezer.tick(1)  # the wait polls on the loop clock
    async_fire_time_changed(hass)
    result = await query
    assert result["range"]["start"] == "2026-12-18"


async def test_without_waiting_the_reload_window_fails(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    """The window the wait covers: the host reloading leaves no household."""
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    gate = asyncio.Event()
    reload = await _held_reload(hass, entries[0], gate)
    with patch("custom_components.fibbers_bridge.bank.services.SETTLE_S", 0):
        with pytest.raises(ServiceValidationError, match="No bank"):
            await hass.services.async_call(
                DOMAIN, "bank_query", {"group_by": ["category"]}, blocking=True, return_response=True
            )
    gate.set()
    await reload


async def test_language_option_sets_holiday_names_and_labels(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    from custom_components.fibbers_bridge.bank.coordinator import holiday_names

    assert holiday_names("NL", 2026, "en")(date(2026, 12, 25)) == "Christmas Day"
    assert holiday_names("NL", 2026, "nl")(date(2026, 12, 25)) == "Eerste kerstdag"
    assert holiday_names("NL", 2026)(date(2026, 12, 25)) == "Eerste kerstdag"
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    store = settings(hass)
    assert store.language == "en"  # Home Assistant's
    await store.async_update({"language": "nl"})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert store.language == "nl"
    days = hass.states.get("sensor.household_day_budget").attributes["week_from_tomorrow"]["days"]
    christmas = next(d for d in days if d["date"] == "2026-12-25")
    assert christmas["note_params"]["name"] == "Eerste kerstdag"
    assert store.describe()[0]["label"] == "Betaalverzoeken"
