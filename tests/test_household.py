"""The household across bank entries: own accounts, roles and persons.

The pure part builds a `Household` from two members; the rest sets up two bank
entries (Person A at Bank A, Person B at Bank B) with the made-up household of
`household_data` and checks that transfers between them aren't spending.
"""

from __future__ import annotations

from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.fibbers_bridge import household as hh
from custom_components.fibbers_bridge.bank import HOUSEHOLD
from custom_components.fibbers_bridge.const import DOMAIN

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
    )


@pytest.fixture(autouse=True)
def fake_bank():
    FakeClient.reset()
    FakeClient.transactions = data.transactions()
    FakeClient.balances = {uid: data.balances(uid) for uid in data.BALANCES}
    with patch("custom_components.fibbers_bridge.bank.EnableBankingClient", FakeClient):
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
    )
    b = _entry("b", "Bank B", [data.ACCOUNT_B], pem, person_name="Person B", own_ibans=data.IBAN_ELSEWHERE)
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
    assert result["menu_options"] == ["general", "person", "goal"]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "person"}
    )
    assert result["step_id"] == "person"
    fields = [str(key) for key in result["data_schema"].schema]
    assert fields == [
        "person_name",
        "Current account ···0001",
        "Joint account ···0003",
        "Savings account ···0004",
    ]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "person_name": " Person C ",
            "Current account ···0001": "person",
            "Joint account ···0003": "person",
            "Savings account ···0004": "savings",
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
