"""Enable Banking end to end: the config flow, the sensors, caching, re-auth.

The Enable Banking API is replaced by `FakeClient`; everything else (the flow,
Home Assistant's OAuth callback view, the coordinator, storage, the sensors) is real.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.fibbers_bridge.const import DOMAIN
from custom_components.fibbers_bridge.enablebanking import (
    EnableBankingAuthError,
    EnableBankingError,
    Session,
)

APP_ID = "11111111-2222-3333-4444-555555555555"
REDIRECT = "https://my.home-assistant.io/redirect/oauth"
CHECKING = {
    "uid": "uid-checking",
    "identification_hash": "hash-checking",
    "account_id": {"iban": "NL01INGB0001234567"},
    "cash_account_type": "CACC",
    "currency": "EUR",
    "product": "Betaalrekening",
    "name": "J. Doe",  # holder name: must not be stored
}
SAVINGS = {
    "uid": "uid-savings",
    "identification_hash": "hash-savings",
    "account_id": {"iban": "NL02INGB0007654321"},
    "cash_account_type": "SVGS",
    "currency": "EUR",
    "product": "Spaarrekening",
}


def tx(amount, day, *, out=True, name="Jumbo", text="", iban=None, tid=None) -> dict:
    side = "creditor" if out else "debtor"
    t = {
        "transaction_id": tid or f"{name}-{day}-{amount}-{out}",
        "transaction_amount": {"currency": "EUR", "amount": str(amount)},
        "credit_debit_indicator": "DBIT" if out else "CRDT",
        "status": "BOOK",
        "booking_date": day,
        side: {"name": name},
        "remittance_information": [text] if text else [],
    }
    if iban:
        t[f"{side}_account"] = {"iban": iban}
    return t


@pytest.fixture(scope="module")
def pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


class FakeClient:
    """Stands in for EnableBankingClient; counts calls per endpoint."""

    application: dict[str, Any] = {}
    transactions: dict[str, list[dict]] = {}
    balances: dict[str, list[dict]] = {}
    fail: Exception | None = None
    calls: list[str] = []

    def __init__(self, *_: Any, **__: Any) -> None:
        pass

    @classmethod
    def reset(cls) -> None:
        cls.application = {"name": "Mine", "active": True, "redirect_urls": [REDIRECT], "countries": ["NL", "BE"]}
        cls.balances = {
            "uid-checking": [{"balance_type": "ITAV", "balance_amount": {"amount": "1234.56", "currency": "EUR"}}],
            "uid-savings": [{"balance_type": "CLBD", "balance_amount": {"amount": "15196.00", "currency": "EUR"}}],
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
        cls.fail = None
        cls.calls = []

    def _hit(self, name: str) -> None:
        type(self).calls.append(name)
        if type(self).fail is not None:
            raise type(self).fail

    async def get_application(self):
        type(self).calls.append("application")
        return type(self).application

    async def get_aspsps(self, country, psu_type="personal"):
        type(self).calls.append("aspsps")
        return [
            {"name": "ING", "country": country, "maximum_consent_validity": 15552000},
            {"name": "ABN AMRO", "country": country, "beta": True},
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
            aspsp={"name": "ING", "country": "NL"},
        )

    async def delete_session(self, session_id):
        type(self).calls.append(f"delete:{session_id}")

    async def get_balances(self, uid):
        self._hit("balances")
        return type(self).balances.get(uid, [])

    async def get_transactions(self, uid, **kwargs):
        self._hit("transactions")
        return type(self).transactions.get(uid, [])


@pytest.fixture(autouse=True)
def fake_client():
    FakeClient.reset()
    with (
        patch("custom_components.fibbers_bridge.bank_flow.EnableBankingClient", FakeClient),
        patch("custom_components.fibbers_bridge.bank.EnableBankingClient", FakeClient),
    ):
        yield FakeClient


@pytest.fixture
def entry(hass: HomeAssistant, pem: str) -> MockConfigEntry:
    e = MockConfigEntry(
        domain=DOMAIN,
        title="ING (NL)",
        unique_id=f"enablebanking_{APP_ID}_nl_ing_personal",
        data={
            "kind": "enable_banking",
            "application_id": APP_ID,
            "private_key": pem,
            "redirect_url": REDIRECT,
            "country": "NL",
            "aspsp": "ING",
            "psu_type": "personal",
            "session_id": "sess-1",
            "valid_until": "2027-06-18T00:00:00+00:00",
            "accounts": [CHECKING, SAVINGS],
        },
        options={"savings_account": "hash-savings", "payday_entity": ""},
    )
    e.add_to_hass(hass)
    return e


# --- config flow ------------------------------------------------------------------


async def _start_bank_flow(hass: HomeAssistant, pem: str) -> dict:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "bank"}
    )
    assert result["type"] == FlowResultType.FORM and result["step_id"] == "bank"
    with patch("custom_components.fibbers_bridge.bank_flow._read_key_upload", return_value=pem):
        return await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"application_id": f" {APP_ID} ", "key_file": "0b3fd2a4-2b1d-4b8a-9d7c-2f1d5a9e6c11", "redirect_url": REDIRECT},
        )


async def test_full_flow_through_the_real_callback(
    hass: HomeAssistant, pem: str, hass_client_no_auth
) -> None:
    """Key → country → bank → bank redirect → HA's /auth/external/callback → entry."""
    await async_setup_component(hass, "http", {})
    await async_setup_component(hass, "auth", {})
    result = await _start_bank_flow(hass, pem)
    assert result["step_id"] == "bank_country"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"country": "NL", "psu_type": "personal"}
    )
    assert result["step_id"] == "bank_aspsp"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"aspsp": "ING"})
    assert result["type"] == FlowResultType.EXTERNAL_STEP
    assert result["url"] == "https://bank.example/consent"
    auth = FakeClient.last_auth
    assert auth["redirect_url"] == REDIRECT and auth["aspsp_name"] == "ING"
    # Asked for the bank's maximum (180 days), minus a small margin.
    until = dt_util.parse_datetime(auth["valid_until"])
    assert timedelta(days=179) < until - dt_util.utcnow() < timedelta(days=180)

    # The bank sends the browser back with the state we gave it and a code.
    client = await hass_client_no_auth()
    resp = await client.get(
        "/auth/external/callback", params={"state": auth["state"], "code": "the-code"}
    )
    assert resp.status == 200
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["title"] == "ING (NL)"
    data = result["data"]
    assert data["application_id"] == APP_ID and data["session_id"] == "sess-new"
    assert "name" not in data["accounts"][0]  # the holder's name isn't kept
    assert result["options"]["savings_account"] == "hash-savings"


async def test_forged_callback_is_refused(hass: HomeAssistant, pem: str, hass_client_no_auth) -> None:
    await async_setup_component(hass, "http", {})
    await async_setup_component(hass, "auth", {})
    result = await _start_bank_flow(hass, pem)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"country": "NL", "psu_type": "personal"}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"aspsp": "ING"})
    client = await hass_client_no_auth()
    resp = await client.get(
        "/auth/external/callback", params={"state": "not-signed-by-ha", "code": "the-code"}
    )
    assert resp.status == 400
    assert "session" not in FakeClient.calls


async def test_redirect_url_must_be_registered(hass: HomeAssistant, pem: str) -> None:
    FakeClient.application["redirect_urls"] = ["https://example.com/cb"]
    result = await _start_bank_flow(hass, pem)
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"redirect_url": "redirect_not_allowed"}
    assert REDIRECT in result["description_placeholders"]["redirect_url"]


async def test_bad_key_and_bad_auth(hass: HomeAssistant) -> None:
    result = await _start_bank_flow(hass, "not a key")
    assert result["errors"] == {"key_file": "invalid_key"}


async def test_rejected_at_the_bank(hass: HomeAssistant, pem: str) -> None:
    result = await _start_bank_flow(hass, pem)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"country": "NL", "psu_type": "personal"}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"aspsp": "ING"})
    flow_id = result["flow_id"]
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"state": {"flow_id": flow_id}, "error": "access_denied"}
    )
    assert result["type"] == FlowResultType.EXTERNAL_STEP_DONE
    result = await hass.config_entries.flow.async_configure(flow_id)
    assert result["type"] == FlowResultType.ABORT and result["reason"] == "bank_rejected"


# --- sensors ----------------------------------------------------------------------


async def test_sensors_follow_the_fibbers_contract(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to("2026-12-20T12:00:00+01:00")
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    groceries = hass.states.get("sensor.bank_boodschappen_periode")
    assert float(groceries.state) == 42.10  # the 20 Nov Jumbo is last period
    assert groceries.attributes["transactions"] == [
        {"date": "2026-12-09", "amount": 42.1, "shop": "Albert Heijn 1234"}
    ]
    assert groceries.attributes["period_start"] == "2026-11-25"
    assert float(hass.states.get("sensor.bank_eten_buiten_periode").state) == 12.0
    # The 600 to savings is an own transfer, not spending.
    assert float(hass.states.get("sensor.bank_overig_periode").state) == 0.0
    for category in ("wonen", "vaste_lasten", "kleding", "winkelen", "uitjes", "vervoer", "eenmalig"):
        assert hass.states.get(f"sensor.bank_{category}_periode") is not None

    savings = hass.states.get("sensor.spaarrekening")
    assert float(savings.state) == 15196.0
    assert savings.attributes["last_withdrawal"] == "2026-12-12"
    assert savings.attributes["months"][-1] == {"month": "2026-12", "in": 600.0, "out": 100.0}
    # Salary isn't extra income; Oma's Christmas money is (it arrived after setup? no:
    # setup counts from today, so earlier income is history, not "new").
    assert float(hass.states.get("sensor.bank_extra_inkomen").state) == 0.0


async def test_extra_income_counts_new_money_only(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to("2026-12-20T12:00:00+01:00")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert float(hass.states.get("sensor.bank_extra_inkomen").state) == 0.0

    FakeClient.transactions["uid-checking"].append(
        tx(40, "2026-12-21", out=False, name="Marktplaats", text="verkoop fiets")
    )
    freezer.move_to("2026-12-21T09:00:00+01:00")
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert float(hass.states.get("sensor.bank_extra_inkomen").state) == 40.0


async def test_restart_serves_the_cache_without_calling_the_bank(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    first = len(FakeClient.calls)
    assert first > 0

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert len(FakeClient.calls) == first  # PSD2 read budget untouched
    assert float(hass.states.get("sensor.bank_boodschappen_periode").state) >= 0

    await hass.services.async_call(DOMAIN, "bank_refresh", {}, blocking=True)
    assert len(FakeClient.calls) > first


async def test_bank_error_keeps_last_data(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    before = hass.states.get("sensor.bank_boodschappen_periode").state

    FakeClient.fail = EnableBankingError("bank down")
    await hass.services.async_call(DOMAIN, "bank_refresh", {}, blocking=True)
    assert hass.states.get("sensor.bank_boodschappen_periode").state == before
    assert entry.state is ConfigEntryState.LOADED


async def test_expired_session_asks_to_reauthorise(
    hass: HomeAssistant, entry: MockConfigEntry, pem: str
) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    FakeClient.fail = EnableBankingAuthError("expired", code="EXPIRED_SESSION")
    await hass.services.async_call(DOMAIN, "bank_refresh", {}, blocking=True)
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == [SOURCE_REAUTH]
    flow_id = flows[0]["flow_id"]

    FakeClient.fail = None
    result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["type"] == FlowResultType.EXTERNAL_STEP
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"state": {"flow_id": flow_id}, "code": "the-code"}
    )
    result = await hass.config_entries.flow.async_configure(flow_id)
    await hass.async_block_till_done()
    assert result["type"] == FlowResultType.ABORT and result["reason"] == "reauth_successful"
    assert entry.data["session_id"] == "sess-new"
    assert "delete:sess-1" in FakeClient.calls  # the old consent is closed


async def test_reauth_starts_a_week_before_access_ends(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to("2027-06-12T12:00:00+00:00")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == [SOURCE_REAUTH]
    assert entry.state is ConfigEntryState.LOADED  # still working meanwhile


async def test_transactions_service_and_payday_helper(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to("2026-12-20T12:00:00+01:00")
    hass.states.async_set("input_number.payday", "1")
    hass.config_entries.async_update_entry(entry, options={**entry.options, "payday_entity": "input_number.payday"})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    groceries = hass.states.get("sensor.bank_boodschappen_periode")
    assert groceries.attributes["period_start"] == "2026-12-01"

    result = await hass.services.async_call(
        DOMAIN, "bank_transactions", {"start_date": "2026-11-01"}, blocking=True, return_response=True
    )
    kinds = {(t["shop"], t["kind"]) for t in result["transactions"]}
    assert ("Werkgever BV", "salary") in kinds and ("Me", "own") in kinds
    assert all(t["date"] >= "2026-11-01" for t in result["transactions"])

    # Payday helper moves → new period, no bank call.
    calls = len(FakeClient.calls)
    hass.states.async_set("input_number.payday", "25")
    await hass.async_block_till_done()
    groceries = hass.states.get("sensor.bank_boodschappen_periode")
    assert groceries.attributes["period_start"] == "2026-11-25"
    assert len(FakeClient.calls) == calls


async def test_options_flow_validates_rules(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == FlowResultType.FORM
    base = {
        "savings_account": "hash-savings",
        "payday_day": 25,
        "update_hours": 6,
        "salary_keywords": "salaris",
    }
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**base, "rules": "boodschappen lidl"}
    )
    assert result["errors"] == {"rules": "invalid_rules"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**base, "rules": "boodschappen: lidl\nhuisdieren: dierenarts"}
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert hass.states.get("sensor.bank_huisdieren_periode") is not None
    # Categories dropped from the rules are removed, not left unavailable.
    assert hass.states.get("sensor.bank_kleding_periode") is None
    assert er.async_get(hass).async_get("sensor.bank_kleding_periode") is None


async def test_diagnostics_hold_no_secrets(hass: HomeAssistant, entry: MockConfigEntry, pem: str) -> None:
    from custom_components.fibbers_bridge.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    text = repr(await async_get_config_entry_diagnostics(hass, entry))
    for secret in ("PRIVATE KEY", "sess-1", "NL01INGB", "uid-checking", "hash-checking", "Albert Heijn"):
        assert secret not in text


async def test_removing_the_bank_closes_the_session(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert "delete:sess-1" in FakeClient.calls


async def test_one_failing_account_doesnt_stall_the_others(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to("2026-12-20T12:00:00+01:00")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    FakeClient.transactions["uid-checking"].append(tx(9.99, "2026-12-20", name="Lidl", tid="new"))
    real = FakeClient.get_balances

    async def savings_broken(self, uid):
        if uid == "uid-savings":
            raise EnableBankingError("account closed")
        return await real(self, uid)

    with patch.object(FakeClient, "get_balances", savings_broken):
        await hass.services.async_call(DOMAIN, "bank_refresh", {}, blocking=True)
    shops = [t["shop"] for t in hass.states.get("sensor.bank_boodschappen_periode").attributes["transactions"]]
    assert "Lidl" in shops
    assert hass.states.get("sensor.ing_nl_last_sync").attributes["last_error"] == "account closed"


async def test_accounts_dropped_at_reauth_stop_counting(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to("2026-12-20T12:00:00+01:00")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert float(hass.states.get("sensor.bank_boodschappen_periode").state) == 42.10

    # Re-authorised with only the savings account: checking's spending must go.
    hass.config_entries.async_update_entry(entry, data={**entry.data, "accounts": [SAVINGS]})
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await hass.services.async_call(DOMAIN, "bank_refresh", {}, blocking=True)
    assert float(hass.states.get("sensor.bank_boodschappen_periode").state) == 0.0


def test_account_key_is_stable_without_a_hash() -> None:
    from custom_components.fibbers_bridge.bank import account_key

    a = {"uid": "u1", "account_id": {"iban": "nl01 ingb 0001 2345 67"}}
    b = {"uid": "u2", "account_id": {"iban": "NL01INGB0001234567"}}
    assert account_key(a) == account_key(b) == "iban:NL01INGB0001234567"
