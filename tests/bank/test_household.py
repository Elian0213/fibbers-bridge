"""The household across bank entries: own accounts, roles and persons.

The pure part builds a `Household` from two members; the rest sets up two bank
entries (Person A at Bank A, Person B at Bank B) with the made-up household of
`household_data` and checks that transfers between them aren't spending.
"""

from __future__ import annotations

from datetime import date, timedelta
import sqlite3

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.fibbers_bridge.const import DOMAIN
from custom_components.fibbers_bridge.finance import household as hh
from custom_components.fibbers_bridge.household.coordinator import holiday_names
from custom_components.fibbers_bridge.household.data import config, finance, household_entry
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from . import household_data as data
from .conftest import NOW, add_subentry, bank_entry, household_form, household_mock, sub

MEMBER_A = hh.Member(
    "entry-a",
    "Person A",
    (data.ACCOUNT_A, data.ACCOUNT_JOINT, data.ACCOUNT_SAVINGS),
    roles={"hash-joint": "joint"},
)
MEMBER_B = hh.Member("entry-b", "Person B", (data.ACCOUNT_B,))


def test_every_linked_account_and_extra_iban_is_own() -> None:
    home = hh.build([MEMBER_A, MEMBER_B], extra_ibans=data.IBAN_ELSEWHERE)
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


def test_the_goals_savings_account_counts_as_savings() -> None:
    member = hh.Member("entry-a", "Person A", (data.ACCOUNT_A,))
    assert hh.build([member], savings_account="hash-a").keys("savings") == {"hash-a"}
    assert hh.build([member], savings_account="cp:0123456789abcdef").savings_keys == {
        "cp:0123456789abcdef"
    }


def test_account_key_is_stable_without_a_hash() -> None:
    a = {"uid": "u1", "account_id": {"iban": "nl00 test 0000 0000 01"}}
    b = {"uid": "u2", "account_id": {"iban": data.IBAN_A}}
    assert hh.account_key(a) == hh.account_key(b)
    assert hh.account_key(a).startswith("iban:") and "NL00" not in hh.account_key(a)
    assert hh.account_label(data.ACCOUNT_A) == "Current account ···0001"


# --- two bank entries in Home Assistant -------------------------------------------------


@pytest.fixture(autouse=True)
def fake_bank(fake_client):
    fake_client.transactions = data.transactions()
    fake_client.balances = {uid: data.balances(uid) for uid in data.BALANCES}
    return fake_client


@pytest.fixture
def entries(hass: HomeAssistant, pem: str) -> tuple[MockConfigEntry, MockConfigEntry]:
    """Both banks, and the household they made up before (a restart)."""
    household_mock(
        hass,
        {"savings_account": "hash-savings", "goal_amount": 8000, "goal_date": "2027-06-25"},
        [sub("own_account", "Person B elsewhere", match=[data.IBAN_ELSEWHERE])],
    )
    a = bank_entry(
        "a",
        "Bank A",
        [data.ACCOUNT_A, data.ACCOUNT_JOINT, data.ACCOUNT_SAVINGS],
        pem,
        person_name="Person A",
        account_roles={"hash-joint": "joint"},
        income_match="employer a",
        december_day=19,
        december_weekday="friday",
        allowance_match="allowance",
        allowance_day=15,
    )
    b = bank_entry(
        "b",
        "Bank B",
        [data.ACCOUNT_B],
        pem,
        person_name="Person B",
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
    """(date, counterparty) → what the bank entry made of it."""
    view = finance(hass).banks[entry_id].view
    return {(item.tx["d"], item.tx["shop"]): item.kind for _, item in view.pairs}


async def test_transfers_between_partners_are_internal(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    home = finance(hass).home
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
    home = finance(hass).home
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
    result = await hass.services.async_call(
        DOMAIN, "bank_accounts", {}, blocking=True, return_response=True
    )
    seen = {
        (a["name"], a["role"], a["person"]) for bank in result["banks"] for a in bank["accounts"]
    }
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
    assert result["menu_options"] == ["general", "person"]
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
    home = finance(hass).home
    assert home.persons == ("Person C", "Person B")
    assert home.account("hash-joint").person == "Person C"


def _household(hass: HomeAssistant):
    return finance(hass).household.data


async def test_incomes_period_and_fixed_costs_of_the_household(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    home = _household(hass)
    assert finance(hass).household.config_entry is household_entry(hass)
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


async def test_household_options_live_on_the_household_entry(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    for entry in entries:
        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert result["menu_options"] == ["general", "person"]

    household = household_entry(hass)
    assert household is not None and household.title == "Household"
    assert household.options["goal_amount"] == 8000
    result = await household_form(hass, main_earner="Person B")
    assert result["type"] == FlowResultType.CREATE_ENTRY
    await add_subentry(
        hass, "fixed_cost", "Streaming service", match="Streaming service", ignore=True
    )
    await add_subentry(hass, "fixed_cost", "Rent", match="Landlord", ignore=False)
    home = _household(hass)
    assert home.main.person == "Person B"
    assert (home.period.start, home.period.next_payday) == (date(2026, 12, 1), date(2026, 12, 31))
    assert "Rent" in [c.name for c in home.fixed_costs]
    assert "Streaming Service" not in [c.name for c in home.fixed_costs]


async def test_removing_a_bank_keeps_the_household(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    household = household_entry(hass)
    await hass.config_entries.async_remove("entry-a")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert household_entry(hass) is household and household.options["goal_amount"] == 8000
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
    assert (attributes["needed_this_period"], attributes["needed_per_payday"]) == (342.86, 442.86)
    assert (attributes["projected_at_goal_date"], attributes["shortfall"]) == (5900, 2100)
    assert attributes["last_withdrawal"] == "2026-12-19"
    assert attributes["months"][-1] == {
        "month": "2026-12",
        "in": 300,
        "out": 200,
        "times_out": 1,
        "net": 100,
        "balance": 5000,
    }
    assert attributes["avg_per_payday"] == 150
    assert (attributes["total_in"], attributes["total_out"]) == (1200, 200)
    assert (attributes["withdrawn_this_month"], attributes["first_deposit_date"]) == (
        200,
        "2026-09-25",
    )
    remaining = attributes["paydays_remaining"]
    assert len(remaining) == attributes["paydays_left"]
    assert remaining[0] == {"date": "2027-01-25", "person": "Person A"}
    assert 5000 + 6 * attributes["avg_per_payday"] == attributes["projected_at_goal_date"]
    # The household entry has the household's sensors, on one Household device.
    entity = er.async_get(hass).async_get("sensor.household_savings")
    assert (
        entity.config_entry_id == household_entry(hass).entry_id
        and entity.unique_id == "household_savings"
    )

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
    # 4,480 at the start of today + 2,300 coming in − 1,480 fixed costs − the savings
    # still needed, over the 36 days to the period's end.
    free = 4480 + 2300 - 1480 - 342.86
    today = round(free / 36, 2)
    state = hass.states.get("sensor.household_day_budget")
    assert float(state.state) == round(today - 180, 2)
    attributes = state.attributes
    left = round(today - 180, 2)
    assert attributes["today"] == {
        "date": "2026-12-20",
        "budget": today,
        "spent": 180,
        "left": left,
        "holiday": None,
    }
    assert attributes["tomorrow"]["budget"] == round(
        (free - 180) / 35, 2
    )  # today spent beyond its budget
    christmas = attributes["week_from_tomorrow"]["days"][4]
    assert christmas["date"] == "2026-12-25" and christmas["note_key"] == "holiday"
    assert christmas["note_params"]["name"]
    assert attributes["next_income"] == {"date": "2026-12-31", "person": "Person B", "amount": 2000}
    assert attributes["explanation_key"] == "over_budget"
    assert attributes["period"]["days_total"] == 38
    assert attributes["currency"] == "EUR"
    # Paid on the 19th; January's falls in this 38-day period too, so it's open again.
    phone = {c["name"]: c for c in attributes["fixed_costs"]}["Phone Company"]
    assert (phone["status"], phone["due_date"]) == ("open", "2027-01-19")
    due = [(d["name"], d["due_date"], d["status"]) for d in attributes["fixed_costs_due"]]
    assert ("Phone Company", "2026-12-19", "paid") in due
    summary = attributes["fixed_costs_summary"]
    assert summary["to_keep"] == sum(
        d["amount"] for d in attributes["fixed_costs_due"] if d["status"] != "paid"
    )
    signals = hass.states.get("sensor.household_money_health").attributes["signals"]
    fixed = next(s for s in signals if s["key"].startswith("fixed_costs"))
    assert fixed["params"]["amount"] == summary["to_keep"]
    assert [i["person"] for i in attributes["incomes"]] == ["Person A", "Person A", "Person B"]

    ahead = await hass.services.async_call(
        DOMAIN, "bank_day_budget", {"date": "2026-12-31"}, blocking=True, return_response=True
    )
    assert ahead["today"]["budget"] == attributes["tomorrow"]["budget"]
    with pytest.raises(ServiceValidationError, match="62"):
        await hass.services.async_call(
            DOMAIN, "bank_day_budget", {"date": "2027-06-01"}, blocking=True, return_response=True
        )

    # Today's budget is kept, for next week's look back.
    await hass.async_block_till_done(wait_background_tasks=True)
    with sqlite3.connect(hass.config.path("fibbers_bridge.db")) as conn:
        kept = conn.execute("SELECT date, budget FROM budget_history").fetchall()
    assert kept == [("2026-12-20", today)]


async def test_the_rent_has_a_line_of_its_own_in_the_calculation(
    hass: HomeAssistant, entries, fake_bank, freezer: FrozenDateTimeFactory
) -> None:
    """Rent is a fixed cost in the housing category; Belastingdienst money an allowance."""
    _zorgtoeslag(fake_bank)
    for payment in fake_bank.transactions["uid-joint"]:
        if payment.get("remittance_information") == ["Rent"]:
            payment["remittance_information"] = ["Huur"]
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    found = hass.states.get("sensor.household_day_budget").attributes["calculation"]
    lines = {
        (line["key"], line["name"]): (line["done"], line["expected"]) for line in found["lines"]
    }
    assert lines["rent", None] == (0, -1200)
    assert lines["fixed_costs", None] == (-25, -280)
    due = hass.states.get("sensor.household_day_budget").attributes["fixed_costs_due"]
    assert {bill["name"] for bill in due if bill["rent"]} == {"Landlord"}
    assert lines["allowance", "zorgtoeslag"] == (123, 123)
    # Only for today: another day's budget has no sum of its own.
    ahead = await hass.services.async_call(
        DOMAIN, "bank_day_budget", {"date": "2026-12-31"}, blocking=True, return_response=True
    )
    assert "calculation" not in ahead


async def test_rent_paid_in_two_halves_is_all_rent(
    hass: HomeAssistant, entries, fake_bank, freezer: FrozenDateTimeFactory
) -> None:
    rent = [
        p
        for p in fake_bank.transactions["uid-joint"]
        if p.get("remittance_information") == ["Rent"]
    ]
    for payment in rent:
        fake_bank.transactions["uid-joint"].remove(payment)
    for day in ("2026-10-02", "2026-11-02", "2026-12-02"):
        fake_bank.transactions["uid-joint"] += [
            data.raw(-600, day, "Landlord", text="Huur", ref=f"{day}-{half}") for half in (1, 2)
        ]
    fake_bank.transactions["uid-a"] += [
        data.raw(-4, f"2026-{m}-11", "Example Bank", text="Account fee") for m in (10, 11, 12)
    ]
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    for half in ("First half", "Second half"):
        await add_subentry(hass, "fixed_cost", half, match="Landlord", day=2, amount=600.0)
    budget = hass.states.get("sensor.household_day_budget").attributes
    lines = {line["key"]: line["expected"] for line in budget["calculation"]["lines"]}
    assert lines["rent"] == -1200
    groups = {
        (bill["name"], bill["group"], bill["rent"])
        for bill in budget["fixed_costs_due"]
        if bill["group"]
    }
    assert groups == {
        ("First half", "rent", True),
        ("Second half", "rent", True),
        ("Example Bank", "bank_fees", False),
    }


async def test_last_week_reads_the_kept_budgets_after_a_restart(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    kept = hass.states.get("sensor.household_day_budget").attributes["today"]["budget"]
    await hass.config_entries.async_reload("entry-a")
    await hass.async_block_till_done(wait_background_tasks=True)
    freezer.move_to("2026-12-21T12:00:00+01:00")
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    # Of last week only Sunday's budget was shown: 137.70, with 180 spent.
    signals = hass.states.get("sensor.household_money_health").attributes["signals"]
    assert signals[0]["key"] == "last_week_over"
    assert signals[0]["params"] == {"amount": round(180 - kept, 2), "days": 1, "days_compared": 1}
    last_week = hass.states.get("sensor.household_day_budget").attributes["last_week"]
    assert (last_week["days_compared"], last_week["days_kept"]) == (7, 1)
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
    assert last_week["days_compared"] == 7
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
    host = finance(hass).household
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


def _share_joint_account(hass: HomeAssistant, entries) -> None:
    """Person B's bank links the joint account too."""
    b = entries[1]
    hass.config_entries.async_update_entry(
        b, data={**b.data, "accounts": [data.ACCOUNT_B, data.ACCOUNT_JOINT]}
    )


@pytest.mark.parametrize(
    ("own_salary", "expected"),
    [
        (False, [("Person A", 2000), ("Person B", None)]),
        (True, [("Person A", 3000), ("Person B", 2000)]),
    ],
)
async def test_a_salary_on_the_shared_account_is_one_income(
    hass: HomeAssistant,
    entries,
    fake_bank,
    freezer: FrozenDateTimeFactory,
    own_salary: bool,
    expected: list,
) -> None:
    """Both rules look for "salary", with one paid into the joint account. It's the
    one of the person who has none on an account of their own, else the first's."""
    _share_joint_account(hass, entries)
    for entry in entries:
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, "income_match": "salary"}
        )
    if not own_salary:
        fake_bank.transactions["uid-a"] = []
    fake_bank.transactions["uid-b"] = []
    fake_bank.transactions["uid-joint"] += [
        data.raw(2000, d, "Employer B", text="Salary") for d in data.SALARY_B
    ]
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    salaries = [(i.person, i.amount) for i in _household(hass).incomes if i.kind == "salary"]
    assert salaries == expected


async def test_extra_income_on_the_shared_account_counts_at_one_bank(
    hass: HomeAssistant, entries, fake_bank, freezer: FrozenDateTimeFactory
) -> None:
    _share_joint_account(hass, entries)
    freezer.move_to(NOW)
    await _setup_both(hass, entries)

    async def read(day: str) -> tuple[float, float]:
        """Both banks read, the second one first."""
        freezer.move_to(f"{day}T12:00:00+01:00")
        for entry in reversed(entries):
            await entry.runtime_data.async_force_refresh()
        await hass.async_block_till_done(wait_background_tasks=True)
        return tuple(e.runtime_data.data.extra_income_total for e in entries)

    fake_bank.transactions["uid-joint"].append(data.raw(40, "2026-12-21", "Stranger", ref="gift"))
    fake_bank.transactions["uid-b"].append(data.raw(5, "2026-12-21", "Stranger", ref="own"))
    assert await read("2026-12-21") == (40, 5)
    # Also after a restart that loads the second bank first.
    for entry in entries:
        await hass.config_entries.async_unload(entry.entry_id)
    for entry in reversed(entries):
        await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    fake_bank.transactions["uid-joint"].append(data.raw(30, "2026-12-22", "Stranger", ref="gift 2"))
    assert await read("2026-12-22") == (70, 5)

    # Without the first bank the second counts what comes in from then on.
    await hass.config_entries.async_remove("entry-a")
    await hass.async_block_till_done(wait_background_tasks=True)
    fake_bank.transactions["uid-joint"].append(data.raw(20, "2026-12-23", "Stranger", ref="gift 3"))
    freezer.move_to("2026-12-23T12:00:00+01:00")
    await entries[1].runtime_data.async_force_refresh()
    assert entries[1].runtime_data.data.extra_income_total == 25


async def test_extra_income_counted_twice_before_stays(
    hass: HomeAssistant, entries, fake_bank, freezer: FrozenDateTimeFactory
) -> None:
    """A total from when both banks counted it doesn't drop; a cancelled payment
    still comes off where it was counted."""
    _share_joint_account(hass, entries)
    gift = data.raw(40, "2026-12-19", "Stranger", ref="gift")
    fake_bank.transactions["uid-joint"].append(gift)
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    bank = entries[1].runtime_data
    bank._cache["extra_income"].update(
        total=40.0, seen={"hash-joint:id:gift": ["2026-12-19", 40.0]}
    )
    freezer.move_to("2026-12-21T12:00:00+01:00")
    await bank.async_force_refresh()
    assert bank.data.extra_income_total == 40
    gift["status"] = "CNCL"
    freezer.move_to("2026-12-22T12:00:00+01:00")
    await bank.async_force_refresh()
    assert bank.data.extra_income_total == 0


@pytest.mark.parametrize("order", [(0, 1), (1, 0)], ids=["a first", "b first"])
@pytest.mark.parametrize("again", [False, True], ids=["", "restart"])
async def test_a_cancelled_payment_on_the_shared_account_goes_at_both_banks(
    hass: HomeAssistant,
    entries,
    fake_bank,
    freezer: FrozenDateTimeFactory,
    order: tuple[int, int],
    again: bool,
) -> None:
    """They share the database, and only the first one still finds it there. With `again` the
    second one reads after a restart."""
    _share_joint_account(hass, entries)
    for entry in entries:  # one read a day, so only the reads below
        hass.config_entries.async_update_entry(entry, options={**entry.options, "update_hours": 24})
    gift = data.raw(40, "2026-12-19", "Stranger", ref="gift")
    fake_bank.transactions["uid-joint"].append(gift)
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    for entry in entries:
        entry.runtime_data._cache["extra_income"].update(
            total=40.0, seen={"hash-joint:id:gift": ["2026-12-19", 40.0]}
        )
    gift["status"] = "CNCL"
    freezer.move_to("2026-12-20T16:00:00-08:00")
    first, second = (entries[n] for n in order)
    await first.runtime_data.async_force_refresh()
    if again:
        await second.runtime_data._store.async_save(second.runtime_data._cache)
        await hass.config_entries.async_reload(second.entry_id)
    await second.runtime_data.async_force_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    for entry in entries:
        bank = entry.runtime_data
        assert "id:gift" not in bank.stored("hash-joint")
        assert bank.data.extra_income_total == 0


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
            "expected": True,
            "late": False,
            "name": "zorgtoeslag",
        }
    ]
    assert [i["name"] for i in attributes["incomes"]].count(
        None
    ) == 3  # two salaries and the allowance rule
    # It's money to count on, the day it comes.
    ahead = await hass.services.async_call(
        DOMAIN, "bank_day_budget", {"date": "2027-01-18"}, blocking=True, return_response=True
    )
    assert ahead["tomorrow"]["note_key"] == "income_expected"
    assert ahead["tomorrow"]["note_params"] == {"person": "Joint"}


async def test_a_raised_allowance_follows_the_banks_income_amount(
    hass: HomeAssistant, entries, fake_bank, freezer: FrozenDateTimeFactory
) -> None:
    fake_bank.transactions["uid-joint"] += [
        data.raw(amount, d, "Belastingdienst", text="Zorgtoeslag")
        for d, amount in (("2026-10-20", 100), ("2026-11-19", 100), ("2026-12-18", 150))
    ]
    freezer.move_to(NOW)
    await _setup_both(hass, entries)

    def zorgtoeslag() -> float:
        incomes = hass.states.get("sensor.household_day_budget").attributes["incomes"]
        return next(i["amount"] for i in incomes if i["name"] == "zorgtoeslag")

    assert zorgtoeslag() == 150
    # The joint account came with Person A's bank.
    hass.config_entries.async_update_entry(
        entries[0], options={**entries[0].options, "income_amount": "median"}
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert zorgtoeslag() == 100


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
    # Last week's budgets are rebuilt from the transactions, never shown: no signal.
    assert state.attributes["signals"] == [
        {"level": "warn", "key": "today_over", "params": {"amount": 42.3}},
        {"level": "bad", "key": "savings_behind", "params": {"shortfall": 2100}},
        {"level": "ok", "key": "fixed_costs_covered", "params": {"amount": 1480}},
    ]
    assert state.attributes["advice"] == [
        {"key": "save_this_period", "params": {"amount": 342.86, "date": "2026-12-31"}},
        {"key": "save_on_payday", "params": {"amount": 442.86, "date": "2027-01-25"}},
        {"key": "stop_savings_withdrawals", "params": {"amount": 200}},
    ]


async def test_a_budget_far_below_what_is_usual(
    hass: HomeAssistant, entries, fake_bank, freezer: FrozenDateTimeFactory
) -> None:
    """Ordinary spending, a sofa, and a trip marked as one-off by hand."""
    day = date(2026, 9, 25)
    while day < date(2026, 12, 18):
        fake_bank.transactions["uid-b"].append(data.raw(-300, day.isoformat(), "Clothing shop"))
        day += timedelta(days=10)
    fake_bank.transactions["uid-b"] += [
        data.raw(-2500, "2026-11-28", "Furniture shop"),
        data.raw(-290, "2026-11-29", "Travel agency"),
    ]
    for uid in ("uid-a", "uid-joint", "uid-b"):
        fake_bank.balances[uid][0]["balance_amount"]["amount"] = "100.00"
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    found = await hass.services.async_call(
        DOMAIN,
        "bank_transactions",
        {"start_date": "2026-11-29", "end_date": "2026-11-29"},
        blocking=True,
        return_response=True,
    )
    trip = next(t["id"] for t in found["transactions"] if t["counterparty"] == "Travel Agency")
    await hass.services.async_call(
        DOMAIN, "bank_set_category", {"transaction_id": trip, "category": "eenmalig"}, blocking=True
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    budget = hass.states.get("sensor.household_day_budget").attributes
    # 84 days: nine times 300, the supermarkets (12 × 95, 12 × 40) and the other shops.
    small = 9 * 300 + 60 + 12.5 + 12 * 95 + 12 * 40 + 25.4
    assert budget["usual_per_day"] == round(small / 84, 2)
    assert budget["below_usual"] is True and "2026-12-20" <= budget["lasts_until"] < "2027-01-24"
    signals = hass.states.get("sensor.household_money_health").attributes["signals"]
    signal = next(s for s in signals if s["key"] == "budget_below_usual")
    assert signal["params"]["usual_per_day"] == budget["usual_per_day"]


async def test_bills_a_salary_pays_in_time_need_no_advice(
    hass: HomeAssistant, entries, fake_bank, freezer: FrozenDateTimeFactory
) -> None:
    """300 on the accounts and 1,480 of bills: 130 on the 26th, the rest after
    Person B's salary on the 31st."""
    for uid in ("uid-a", "uid-joint", "uid-b"):
        fake_bank.balances[uid][0]["balance_amount"]["amount"] = "100.00"
    freezer.move_to(NOW)
    await _setup_both(hass, entries)

    def fixed_costs() -> tuple[list[dict], list[dict]]:
        attributes = hass.states.get("sensor.household_money_health").attributes
        return (
            [s for s in attributes["signals"] if s["key"].startswith("fixed_costs")],
            [a for a in attributes["advice"] if a["key"] == "cover_fixed_costs"],
        )

    assert fixed_costs() == (
        [{"level": "ok", "key": "fixed_costs_covered", "params": {"amount": 1480}}],
        [],
    )
    # A bill of 400 on the 28th, before the salary: 300 − 130 − 400.
    await add_subentry(hass, "fixed_cost", "Course", match="Course", day=28, amount=400.0)
    assert fixed_costs() == (
        [{"level": "bad", "key": "fixed_costs_open", "params": {"amount": 1880, "count": 6}}],
        [{"key": "cover_fixed_costs", "params": {"amount": 230, "to_keep": 1880}}],
    )


async def test_diagnostics_keep_the_household_out(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    from custom_components.fibbers_bridge.diagnostics import async_get_config_entry_diagnostics

    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    await household_form(hass, main_earner="Person A", savings_anchor_amount=4321)
    await add_subentry(hass, "fixed_cost", "Rent", match="Landlord")
    await add_subentry(hass, "fixed_cost", "Gym", match="Gym", day=5, amount=30.0, owner="Person A")
    diag = await async_get_config_entry_diagnostics(hass, entries[0])
    shared = await async_get_config_entry_diagnostics(hass, household_entry(hass))
    household = shared["household"]
    assert household["persons"] == 2
    assert household["accounts_by_role"] == {"person": 2, "joint": 1, "savings": 1}
    assert household["fixed_costs"] == 6 and household["explanation"] == "over_budget"
    for key in (
        "person_name",
        "income_match",
        "allowance_match",
        "fixed_costs",
        "main_earner",
        "account_roles",
        "extra_own_ibans",
        "goal_amount",
        "savings_anchor_amount",
    ):
        assert diag["options"].get(key, "**REDACTED**") == "**REDACTED**", key
        assert shared["options"].get(key, "**REDACTED**") == "**REDACTED**", key
    text = repr(diag) + repr(shared)
    for secret in (
        "Person",
        "Employer",
        "Landlord",
        "Gym",
        "NL00TEST",
        "hash-",
        "3000",
        "4321",
        "8000",
    ):
        assert secret not in text, secret
    assert "household" not in diag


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
    # 5,000 saved; this period 4,480 on the current accounts + 2,300 still coming in
    # − 1,480 fixed costs; five periods of 5,300 − 1,480; on the goal date, a payday,
    # only what that payday saves.
    base = 5000 + 5300 + 5 * 3820 + 442.86
    assert goal["base_at_goal"] == base
    assert result["what_if"] == [
        {"per_day": 30, "projected": base - 5610, "difference": base - 5610 - 8000}
    ]

    # Spending exactly the day budget ends on the goal.
    normal = hass.states.get("sensor.household_day_budget").attributes["next_period"]
    free = 5300 - goal["needed_this_period"] + 5 * normal["free"]
    exact = await hass.services.async_call(
        DOMAIN, "bank_budget", {"per_day": [free / 187]}, blocking=True, return_response=True
    )
    assert exact["what_if"][0]["difference"] == pytest.approx(0, abs=0.05)


async def test_own_accounts_elsewhere_are_not_spending(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup_both(hass, entries)
    assert data.IBAN_ELSEWHERE in finance(hass).home.own_ibans
    await add_subentry(
        hass, "own_account", "Wallet", match=["Example Wallet", "nl00 test 0000 0000 77"]
    )
    assert config(hass).own_names == ("example wallet",)
    assert {"NL00TEST0000000077", data.IBAN_ELSEWHERE} <= finance(hass).home.own_ibans


async def test_spending_table_command(hass: HomeAssistant, entries, hass_ws_client) -> None:
    await _setup_both(hass, entries)
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "fibbers_bridge/spending_table", "months": 3})
    reply = await client.receive_json()
    assert reply["success"], reply
    result = reply["result"]
    assert result["basis"] == "month" and len(result["columns"]) == 3
    assert result["columns"][-1]["partial"] is True
    assert result["threshold"] == {"pct": 25.0, "min": 10.0, "total_pct": 15.0}
    first = result["rows"][0]
    assert {"category", "label", "icon", "values", "flags", "total", "average"} <= set(first)
    assert all(len(r["values"]) == 3 for r in result["rows"])
    await client.send_json_auto_id({"type": "fibbers_bridge/spending_table", "periods": 2})
    reply = await client.receive_json()
    assert reply["success"] and reply["result"]["basis"] == "period"
    await client.send_json_auto_id(
        {"type": "fibbers_bridge/spending_table", "months": 2, "periods": 2}
    )
    assert not (await client.receive_json())["success"]


async def test_holiday_names_follow_home_assistants_language(
    hass: HomeAssistant, entries, freezer: FrozenDateTimeFactory
) -> None:
    assert holiday_names("NL", 2026, "en")(date(2026, 12, 25)) == "Christmas Day"
    assert holiday_names("NL", 2026, "nl")(date(2026, 12, 25)) == "Eerste kerstdag"
    assert holiday_names("NL", 2026, None)(date(2026, 12, 25)) == "Eerste kerstdag"
    freezer.move_to(NOW)
    hass.config.language = "nl"
    await _setup_both(hass, entries)
    budget = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, "household_day_budget")

    def christmas() -> str:
        days = hass.states.get(budget).attributes["week_from_tomorrow"]["days"]
        return next(d for d in days if d["date"] == "2026-12-25")["note_params"]["name"]

    assert christmas() == "Eerste kerstdag"
    # Another country loads its own calendar, without a reload.
    await household_form(hass, holiday_country="BE")
    assert christmas() == holiday_names("BE", 2026, "nl")(date(2026, 12, 25))
    assert household_entry(hass).options["holiday_country"] == "BE"


async def test_the_accounts_keep_the_order_they_were_linked_in(
    hass: HomeAssistant, entries
) -> None:
    """A set of them has another one at every start, and with it all their payments."""
    linked = [
        data.ACCOUNT_A | {"identification_hash": f"hash-{n}", "uid": f"uid-{n}"} for n in range(9)
    ]
    hass.config_entries.async_update_entry(entries[0], data={**entries[0].data, "accounts": linked})
    await _setup_both(hass, entries)
    assert list(entries[0].runtime_data.reads_today()) == [f"hash-{n}" for n in range(9)]
