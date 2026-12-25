"""Shared bank fixtures: `FakeClient` for the Enable Banking API, bank entry
factories, setup helpers and the household entry.

Transactions are shaped like Example Bank's: unsigned amounts with an indicator, an
`entry_reference`, and a `transaction_id` that isn't stable.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.fibbers_bridge.bank.api import Session
from custom_components.fibbers_bridge.bank.config_flow import _accounts_id
from custom_components.fibbers_bridge.const import DOMAIN, HOUSEHOLD_UNIQUE_ID
from custom_components.fibbers_bridge.finance.merchants import savings_key
from custom_components.fibbers_bridge.household import data as household_data
from homeassistant.config_entries import ConfigEntry, ConfigSubentry, ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.helpers.config_entry_oauth2_flow import _decode_jwt

APP_ID = "11111111-2222-3333-4444-555555555555"
REDIRECT = "https://my.home-assistant.io/redirect/oauth"
CHECKING = {
    "uid": "uid-checking",
    "identification_hash": "hash-checking",
    "account_id": {"iban": "NL00TEST0001234567"},
    "cash_account_type": "CACC",
    "currency": "EUR",
    "product": "Betaalrekening",
    "name": "J. Doe",  # holder name: must not be stored
}
SAVINGS = {
    "uid": "uid-savings",
    "identification_hash": "hash-savings",
    "account_id": {"iban": "NL00TEST0007654321"},
    "cash_account_type": "SVGS",
    "currency": "EUR",
    "product": "Spaarrekening",
}
NOW = "2026-12-20T12:00:00-08:00"  # noon in the time zone of the tests


def tx(amount, day, *, out=True, name="Jumbo", text="", iban=None, ref=None) -> dict:
    side = "creditor" if out else "debtor"
    t = {
        "entry_reference": ref or f"{name}-{day}-{amount}-{out}",
        "transaction_id": None,  # set per read by FakeClient: it isn't stable
        "transaction_amount": {"currency": "EUR", "amount": f"{amount:.2f}"},
        "credit_debit_indicator": "DBIT" if out else "CRDT",
        "status": "BOOK",
        "booking_date": day,
        side: {"name": name},
        "remittance_information": [text] if text else [],
    }
    if iban:
        t[f"{side}_account"] = {"iban": iban}
    return t


class FakeClient:
    """Stands in for EnableBankingClient; counts calls per endpoint."""

    application: dict[str, Any] = {}
    transactions: dict[str, list[dict]] = {}
    balances: dict[str, list[dict]] = {}
    fail: Exception | None = None
    fail_setup: Exception | None = None
    complete = True
    reads = 0
    calls: list[str] = []
    last_auth: dict[str, Any] = {}

    def __init__(self, *_: Any, **__: Any) -> None:
        pass

    @classmethod
    def reset(cls) -> None:
        cls.application = {
            "name": "Mine",
            "active": True,
            "redirect_urls": [REDIRECT],
            "countries": ["NL", "BE"],
        }
        cls.balances = {
            "uid-checking": [
                {
                    "balance_type": "ITAV",
                    "balance_amount": {"amount": "2234.56", "currency": "EUR"},
                },
                {
                    "balance_type": "ITBD",
                    "balance_amount": {"amount": "1234.56", "currency": "EUR"},
                },
            ],
            "uid-savings": [
                {"balance_type": "CLBD", "balance_amount": {"amount": "8450.00", "currency": "EUR"}}
            ],
        }
        cls.transactions = {
            "uid-checking": [
                tx(42.10, "2026-12-09", name="Albert Heijn 1234"),
                tx(12.00, "2026-12-10", name="Thuisbezorgd.nl"),
                tx(30.00, "2026-11-20", name="Jumbo"),  # previous pay period
                tx(600, "2026-12-01", name="Me", iban=SAVINGS["account_id"]["iban"]),
                tx(2500, "2026-11-25", out=False, name="Werkgever BV", text="Salaris nov"),
                tx(75, "2026-12-15", out=False, name="Oma", text="Kerst"),
            ],
            "uid-savings": [
                tx(600, "2026-12-01", out=False, name="Me", iban=CHECKING["account_id"]["iban"]),
                tx(100, "2026-12-12", name="Me", iban=CHECKING["account_id"]["iban"]),
            ],
        }
        cls.fail = cls.fail_setup = None
        cls.complete = True
        cls.reads = 0
        cls.calls = []
        cls.last_auth = {}

    def _hit(self, name: str) -> None:
        type(self).calls.append(name)
        if type(self).fail is not None:
            raise type(self).fail

    async def get_application(self):
        type(self).calls.append("application")
        if type(self).fail_setup is not None:
            raise type(self).fail_setup
        return type(self).application

    async def get_aspsps(self, country, psu_type="personal"):
        type(self).calls.append("aspsps")
        if type(self).fail_setup is not None:
            raise type(self).fail_setup
        if country == "BE":
            return []
        return [
            {"name": "Example Bank", "country": country, "maximum_consent_validity": 15552000},
            {"name": "Sample Bank", "country": country, "beta": True},
        ]

    async def start_authorization(self, **kwargs):
        type(self).calls.append("auth")
        type(self).last_auth = kwargs
        return "https://bank.example/consent"

    async def create_session(self, code):
        type(self).calls.append("session")
        assert code == "the-code"
        return Session(
            session_id="sess-new",
            valid_until="2027-06-18T00:00:00+00:00",
            accounts=[CHECKING, SAVINGS],
            aspsp={"name": "Example Bank", "country": "NL"},
        )

    async def delete_session(self, session_id):
        type(self).calls.append(f"delete:{session_id}")

    async def get_balances(self, uid):
        self._hit("balances")
        return type(self).balances.get(uid, [])

    async def get_transactions(self, uid, **kwargs):
        self._hit("transactions")
        type(self).reads += 1
        rows = [
            {**t, "transaction_id": f"{t['entry_reference']}#{type(self).reads}"}
            for t in type(self).transactions.get(uid, [])
        ]
        return rows, type(self).complete


@pytest.fixture(autouse=True)
def fake_client():
    FakeClient.reset()
    with (
        patch("custom_components.fibbers_bridge.bank.config_flow.EnableBankingClient", FakeClient),
        patch("custom_components.fibbers_bridge.bank.coordinator.EnableBankingClient", FakeClient),
    ):
        yield FakeClient


def bank_entry(
    name: str, title: str, accounts: list[dict], pem: str, **options: Any
) -> MockConfigEntry:
    """A bank entry with id `entry-<name>`."""
    return MockConfigEntry(
        domain=DOMAIN,
        entry_id=f"entry-{name}",
        title=title,
        unique_id=f"unique-{name}",
        data={
            "kind": "enable_banking",
            "application_id": "00000000-0000-0000-0000-000000000000",
            "private_key": pem,
            "redirect_url": REDIRECT,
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


def household_mock(
    hass: HomeAssistant,
    options: dict[str, Any] | None = None,
    subentries: Iterable[ConfigSubentryData] = (),
) -> MockConfigEntry:
    """A household entry that already exists, as after a restart."""
    e = MockConfigEntry(
        domain=DOMAIN,
        title="Household",
        unique_id=HOUSEHOLD_UNIQUE_ID,
        data={"kind": "household"},
        options=options or {},
        subentries_data=list(subentries),
        minor_version=2,
    )
    e.add_to_hass(hass)
    return e


def sub(kind: str, title: str, unique_id: str | None = None, **data: Any) -> ConfigSubentryData:
    return ConfigSubentryData(subentry_type=kind, title=title, unique_id=unique_id, data=data)


@pytest.fixture
def entry(hass: HomeAssistant, pem: str) -> MockConfigEntry:
    e = MockConfigEntry(
        domain=DOMAIN,
        entry_id="entry-example",  # it decides the minutes after a planned time the bank is read
        title="Example Bank (NL)",
        unique_id=_accounts_id([CHECKING, SAVINGS]),
        data={
            "kind": "enable_banking",
            "application_id": APP_ID,
            "private_key": pem,
            "redirect_url": REDIRECT,
            "country": "NL",
            "aspsp": "Example Bank",
            "psu_type": "personal",
            "session_id": "sess-1",
            "valid_until": "2027-06-18T00:00:00+00:00",
            "accounts": [CHECKING, SAVINGS],
        },
        options={"payday_entity": ""},
        minor_version=2,
    )
    e.add_to_hass(hass)
    return e


async def setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


async def later(hass: HomeAssistant, freezer: FrozenDateTimeFactory, hours: float) -> None:
    freezer.tick(timedelta(hours=hours))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def refresh(hass: HomeAssistant) -> None:
    await hass.services.async_call(DOMAIN, "bank_refresh", {}, blocking=True)
    await hass.async_block_till_done(wait_background_tasks=True)


def oauth_state(hass: HomeAssistant) -> dict:
    """The decoded OAuth state the flow sent to the bank, as the callback view passes it."""
    return _decode_jwt(hass, FakeClient.last_auth["state"])


def value(hass: HomeAssistant, entity_id: str) -> float:
    return float(hass.states.get(entity_id).state)


def without_salary() -> None:
    """Drop the salary from the checking account, so the day-number period applies."""
    FakeClient.transactions["uid-checking"] = [
        t
        for t in FakeClient.transactions["uid-checking"]
        if "Werkgever" not in t["entry_reference"]
    ]


def household(hass: HomeAssistant) -> ConfigEntry:
    found = household_data.household_entry(hass)
    assert found is not None
    return found


def subentries(hass: HomeAssistant, kind: str) -> list[ConfigSubentry]:
    return [s for s in household(hass).subentries.values() if s.subentry_type == kind]


async def set_household(hass: HomeAssistant, **options: Any) -> None:
    """Change the household entry's options and let it recompute."""
    found = household(hass)
    hass.config_entries.async_update_entry(found, options={**found.options, **options})
    await hass.async_block_till_done(wait_background_tasks=True)


async def household_form(hass: HomeAssistant, **changes: Any) -> dict:
    """Submit the household's options form with what's set and `changes`."""
    found = household(hass)
    result = await hass.config_entries.options.async_init(found.entry_id)
    assert result["step_id"] == "household"
    values = {k: v for k, v in {**found.options, **changes}.items() if v not in ("", None)}
    result = await hass.config_entries.options.async_configure(result["flow_id"], values)
    await hass.async_block_till_done(wait_background_tasks=True)
    return result


async def add_subentry(hass: HomeAssistant, kind: str, title: str, **data: Any) -> ConfigSubentry:
    subentry = ConfigSubentry(data=data, subentry_type=kind, title=title, unique_id=None)
    hass.config_entries.async_add_subentry(household(hass), subentry)
    await hass.async_block_till_done(wait_background_tasks=True)
    return subentry


async def update_category(hass: HomeAssistant, key: str, **data: Any) -> None:
    found = next(s for s in subentries(hass, "category") if s.data["key"] == key)
    title = data.pop("title", found.title)
    hass.config_entries.async_update_subentry(
        household(hass), found, title=title, data={**found.data, **data}
    )
    await hass.async_block_till_done(wait_background_tasks=True)


GOAL_SAVINGS_NUMBER = "A1234567"


def goal_month() -> None:
    """Salary on 18 Dec, groceries, rent, and a transfer to an unlinked Oranje Spaarrekening."""
    FakeClient.transactions = {
        "uid-checking": [
            tx(3000, "2026-11-25", out=False, name="Werkgever BV", text="Salaris nov"),
            tx(3000, "2026-12-18", out=False, name="Werkgever BV", text="Salaris dec"),
            tx(50, "2026-12-18", name="Albert Heijn 1234"),
            tx(30, "2026-12-19", name="Lidl 0042"),
            tx(100, "2026-12-20", name="Jumbo 77", text="Pasvolgnr: 001 20-12-2026 14:32"),
            tx(600, "2026-12-19", name="Verhuurder", text="Huur januari"),
            tx(
                500,
                "2026-12-18",
                name="J. Voorbeeld",
                text=f"Naar Oranje Spaarrekening {GOAL_SAVINGS_NUMBER}",
            ),
            tx(
                200,
                "2026-12-19",
                out=False,
                name="J. Voorbeeld",
                text=f"Van Oranje Spaarrekening {GOAL_SAVINGS_NUMBER}",
            ),
        ],
        "uid-savings": [],
    }


GOAL = {
    "savings_account": savings_key(GOAL_SAVINGS_NUMBER),
    "goal_amount": 20_000,
    "goal_date": "2027-05-25",
}


@pytest.fixture
def goal_entry(hass: HomeAssistant, entry: MockConfigEntry) -> MockConfigEntry:
    """The Example Bank entry; the household saves 20,000 by 25 May into the unlinked account."""
    goal_month()
    household_mock(hass, GOAL)
    return entry


async def ws_call(client, message: dict) -> dict:
    await client.send_json_auto_id(message)
    return await client.receive_json()


async def admin_client(hass: HomeAssistant, hass_ws_client, user):
    """A websocket client whose token is issued at the frozen time."""
    token = await hass.auth.async_create_refresh_token(user, "https://example.com/app")
    return await hass_ws_client(hass, hass.auth.async_create_access_token(token))
