"""Enable Banking end to end: the config flow, the sensors, caching, re-auth.

The Enable Banking API is replaced by `FakeClient`; everything else (the flow,
Home Assistant's OAuth callback view, the coordinator, storage, the sensors) is real.
Transactions are shaped like ING's: unsigned amounts with an indicator, an
`entry_reference`, and a `transaction_id` that isn't stable.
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
from homeassistant.core import Context, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.config_entry_oauth2_flow import _decode_jwt
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.fibbers_bridge.bank_flow import _accounts_id
from custom_components.fibbers_bridge.const import DOMAIN
from custom_components.fibbers_bridge.enablebanking import (
    EnableBankingAuthError,
    EnableBankingError,
    EnableBankingKeyRejected,
    EnableBankingRateLimited,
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
NOW = "2026-12-20T12:00:00+01:00"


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
    fail_setup: Exception | None = None
    complete = True
    reads = 0
    calls: list[str] = []
    last_auth: dict[str, Any] = {}

    def __init__(self, *_: Any, **__: Any) -> None:
        pass

    @classmethod
    def reset(cls) -> None:
        cls.application = {"name": "Mine", "active": True, "redirect_urls": [REDIRECT], "countries": ["NL", "BE"]}
        cls.balances = {
            "uid-checking": [
                {"balance_type": "ITAV", "balance_amount": {"amount": "2234.56", "currency": "EUR"}},
                {"balance_type": "ITBD", "balance_amount": {"amount": "1234.56", "currency": "EUR"}},
            ],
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
        patch("custom_components.fibbers_bridge.bank_flow.EnableBankingClient", FakeClient),
        patch("custom_components.fibbers_bridge.bank.EnableBankingClient", FakeClient),
    ):
        yield FakeClient


@pytest.fixture
def entry(hass: HomeAssistant, pem: str) -> MockConfigEntry:
    e = MockConfigEntry(
        domain=DOMAIN,
        title="ING (NL)",
        unique_id=_accounts_id([CHECKING, SAVINGS]),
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


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _later(hass: HomeAssistant, freezer: FrozenDateTimeFactory, hours: float) -> None:
    freezer.tick(timedelta(hours=hours))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def _refresh(hass: HomeAssistant) -> None:
    await hass.services.async_call(DOMAIN, "bank_refresh", {}, blocking=True)
    await hass.async_block_till_done()


def _state(hass: HomeAssistant) -> dict:
    """The decoded OAuth state the flow sent to the bank, as the callback view passes it."""
    return _decode_jwt(hass, FakeClient.last_auth["state"])


def _value(hass: HomeAssistant, entity_id: str) -> float:
    return float(hass.states.get(entity_id).state)


# --- config flow ------------------------------------------------------------------


async def _start_bank_flow(hass: HomeAssistant, pem: str, redirect: str = REDIRECT) -> dict:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "bank"}
    )
    assert result["type"] == FlowResultType.FORM and result["step_id"] == "bank"
    with patch("custom_components.fibbers_bridge.bank_flow._read_key_upload", return_value=pem):
        return await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"application_id": f" {APP_ID} ", "key_file": "0b3fd2a4-2b1d-4b8a-9d7c-2f1d5a9e6c11", "redirect_url": redirect},
        )


async def _to_bank(hass: HomeAssistant, pem: str) -> dict:
    result = await _start_bank_flow(hass, pem)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"country": "NL", "psu_type": "personal"}
    )
    return await hass.config_entries.flow.async_configure(result["flow_id"], {"aspsp": "ING"})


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
    assert result["result"].unique_id == _accounts_id([CHECKING, SAVINGS])
    data = result["data"]
    assert data["application_id"] == APP_ID and data["session_id"] == "sess-new"
    assert "name" not in data["accounts"][0]  # the holder's name isn't kept
    assert data["private_key"] == pem  # PKCS8 in, the same PKCS8 out
    assert result["options"]["savings_account"] == "hash-savings"


async def test_stored_key_is_normalised(hass: HomeAssistant, pem: str) -> None:
    upload = "# downloaded from the Control Panel\n" + pem
    result = await _start_bank_flow(hass, upload)
    assert result["step_id"] == "bank_country"
    flow = hass.config_entries.flow._progress[result["flow_id"]]
    assert flow._bank["private_key"] == pem


async def test_forged_callback_is_refused(hass: HomeAssistant, pem: str, hass_client_no_auth) -> None:
    await async_setup_component(hass, "http", {})
    await async_setup_component(hass, "auth", {})
    await _to_bank(hass, pem)
    client = await hass_client_no_auth()
    resp = await client.get(
        "/auth/external/callback", params={"state": "not-signed-by-ha", "code": "the-code"}
    )
    assert resp.status == 400
    assert "session" not in FakeClient.calls


async def test_resume_without_the_flows_nonce_is_refused(hass: HomeAssistant, pem: str) -> None:
    """Anything posted to the flow reaches the external step; only our own state counts."""
    result = await _to_bank(hass, pem)
    flow_id = result["flow_id"]
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"state": {"flow_id": flow_id}, "code": "the-code"}
    )
    result = await hass.config_entries.flow.async_configure(flow_id)
    assert result["type"] == FlowResultType.ABORT and result["reason"] == "bank_rejected"
    assert result["description_placeholders"] == {"error": "invalid_state"}
    assert "session" not in FakeClient.calls


@pytest.mark.parametrize(
    "redirect",
    [
        "http://homeassistant.local:8123/auth/external/callback",
        "https://evil.example/collect",
        "https://ha.example/auth/external/callback/../x",
    ],
)
async def test_redirect_must_be_https_callback(hass: HomeAssistant, pem: str, redirect: str) -> None:
    result = await _start_bank_flow(hass, pem, redirect)
    assert result["errors"] == {"redirect_url": "redirect_invalid"}
    assert "application" not in FakeClient.calls


async def test_own_callback_is_allowed(hass: HomeAssistant, pem: str) -> None:
    own = "https://ha.example.org/auth/external/callback"
    FakeClient.application["redirect_urls"] = [own]
    result = await _start_bank_flow(hass, pem, own)
    assert result["step_id"] == "bank_country"


async def test_redirect_url_must_be_registered(hass: HomeAssistant, pem: str) -> None:
    FakeClient.application["redirect_urls"] = ["https://example.com/cb"]
    result = await _start_bank_flow(hass, pem)
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"redirect_url": "redirect_not_allowed"}
    assert REDIRECT in result["description_placeholders"]["redirect_url"]


async def test_bad_key(hass: HomeAssistant) -> None:
    result = await _start_bank_flow(hass, "not a key")
    assert result["errors"] == {"key_file": "invalid_key"}


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        (EnableBankingKeyRejected("Bad JWT", status=401), "invalid_auth"),
        (EnableBankingError("down"), "bank_cannot_connect"),
    ],
)
async def test_application_check_errors(hass: HomeAssistant, pem: str, failure, error) -> None:
    FakeClient.fail_setup = failure
    result = await _start_bank_flow(hass, pem)
    assert result["errors"] == {"base": error}


async def test_inactive_application(hass: HomeAssistant, pem: str) -> None:
    FakeClient.application["active"] = False
    result = await _start_bank_flow(hass, pem)
    assert result["errors"] == {"base": "app_inactive"}


async def test_country_without_banks(hass: HomeAssistant, pem: str) -> None:
    result = await _start_bank_flow(hass, pem)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"country": "BE", "psu_type": "personal"}
    )
    assert result["errors"] == {"base": "no_banks"}


async def test_rejected_at_the_bank(hass: HomeAssistant, pem: str) -> None:
    result = await _to_bank(hass, pem)
    flow_id = result["flow_id"]
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"state": _state(hass), "error": "access_denied"}
    )
    assert result["type"] == FlowResultType.EXTERNAL_STEP_DONE
    result = await hass.config_entries.flow.async_configure(flow_id)
    assert result["type"] == FlowResultType.ABORT and result["reason"] == "bank_rejected"
    assert result["description_placeholders"] == {"error": "access_denied"}


async def test_bank_error_text_never_reaches_the_dialog(hass: HomeAssistant, pem: str) -> None:
    """The abort message is markdown; the callback's `error` is whatever the URL said."""
    result = await _to_bank(hass, pem)
    flow_id = result["flow_id"]
    await hass.config_entries.flow.async_configure(
        flow_id, {"state": _state(hass), "error": "[click](https://evil.example)"}
    )
    result = await hass.config_entries.flow.async_configure(flow_id)
    assert result["description_placeholders"] == {"error": "unknown"}


async def test_same_accounts_twice_is_refused(
    hass: HomeAssistant, entry: MockConfigEntry, pem: str
) -> None:
    result = await _to_bank(hass, pem)
    flow_id = result["flow_id"]
    await hass.config_entries.flow.async_configure(
        flow_id, {"state": _state(hass), "code": "the-code"}
    )
    result = await hass.config_entries.flow.async_configure(flow_id)
    assert result["type"] == FlowResultType.ABORT and result["reason"] == "already_configured"
    assert "delete:sess-new" in FakeClient.calls  # the unused consent is closed


# --- sensors ----------------------------------------------------------------------


async def test_sensors_follow_the_fibbers_contract(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED

    groceries = hass.states.get("sensor.bank_boodschappen_periode")
    assert float(groceries.state) == 42.10  # the 20 Nov Jumbo is last period
    assert groceries.attributes["transactions"] == [
        {"date": "2026-12-09", "amount": 42.1, "shop": "Albert Heijn 1234"}
    ]
    assert groceries.attributes["period_start"] == "2026-11-25"
    assert groceries.attributes["friendly_name"] == "ING (NL) Boodschappen this period"
    assert _value(hass, "sensor.bank_eten_buiten_periode") == 12.0
    # The 600 to savings is an own transfer, not spending.
    assert _value(hass, "sensor.bank_overig_periode") == 0.0
    for category in ("wonen", "vaste_lasten", "kleding", "winkelen", "uitjes", "vervoer", "eenmalig"):
        assert hass.states.get(f"sensor.bank_{category}_periode") is not None

    savings = hass.states.get("sensor.spaarrekening")
    assert float(savings.state) == 15196.0
    assert savings.attributes["last_withdrawal"] == "2026-12-12"
    assert savings.attributes["months"][-1] == {"month": "2026-12", "in": 600.0, "out": 100.0}
    # Income before setup is history, not new extra income.
    assert _value(hass, "sensor.bank_extra_inkomen") == 0.0
    # Booked balance, not the available one that includes the overdraft.
    assert _value(hass, "sensor.ing_nl_betaalrekening_4567_balance") == 1234.56


async def test_extra_income_counts_new_money_only(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup(hass, entry)
    assert _value(hass, "sensor.bank_extra_inkomen") == 0.0

    FakeClient.transactions["uid-checking"].append(
        tx(40, "2026-12-21", out=False, name="Marktplaats", text="verkoop fiets")
    )
    await _later(hass, freezer, 21)
    assert _value(hass, "sensor.bank_extra_inkomen") == 40.0
    # Read again (with fresh transaction_ids): still counted once.
    await _later(hass, freezer, 8)
    assert _value(hass, "sensor.bank_extra_inkomen") == 40.0


async def test_rereads_and_reauth_dont_double_count(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Every read gives new transaction_ids; entry_reference keeps one copy."""
    freezer.move_to(NOW)
    await _setup(hass, entry)
    for _ in range(3):
        await _later(hass, freezer, 2)
        await _refresh(hass)
    assert _value(hass, "sensor.bank_boodschappen_periode") == 42.10

    # A new session (new uids) for the same accounts: same identification hashes.
    accounts = [{**CHECKING, "uid": "uid-checking-2"}, {**SAVINGS, "uid": "uid-savings-2"}]
    FakeClient.transactions["uid-checking-2"] = FakeClient.transactions["uid-checking"]
    FakeClient.transactions["uid-savings-2"] = FakeClient.transactions["uid-savings"]
    hass.config_entries.async_update_entry(entry, data={**entry.data, "accounts": accounts})
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await _later(hass, freezer, 2)
    await _refresh(hass)
    assert _value(hass, "sensor.bank_boodschappen_periode") == 42.10
    assert hass.states.get("sensor.ing_nl_betaalrekening_4567_balance") is not None


async def test_ids_never_hold_a_readable_iban(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    no_hash = {k: v for k, v in CHECKING.items() if k != "identification_hash"}
    hass.config_entries.async_update_entry(entry, data={**entry.data, "accounts": [no_hash, SAVINGS]})
    await _setup(hass, entry)
    unique_ids = [e.unique_id for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)]
    assert unique_ids and not any("NL01" in u for u in unique_ids)


async def test_restart_serves_the_cache_without_calling_the_bank(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup(hass, entry)
    first = len(FakeClient.calls)
    assert first > 0

    await _later(hass, freezer, 5)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert len(FakeClient.calls) == first  # PSD2 read budget untouched
    assert _value(hass, "sensor.bank_boodschappen_periode") == 42.10

    # The next read is 8 h after the last one, not 8 h after the restart.
    await _later(hass, freezer, 2.5)
    assert len(FakeClient.calls) == first
    await _later(hass, freezer, 0.6)
    assert len(FakeClient.calls) > first


async def test_bank_refresh_is_throttled(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup(hass, entry)
    calls = len(FakeClient.calls)
    await _later(hass, freezer, 0.5)
    with pytest.raises(ServiceValidationError, match="Try again in 30 min"):
        await _refresh(hass)
    assert len(FakeClient.calls) == calls
    await _later(hass, freezer, 0.5)
    await _refresh(hass)
    assert len(FakeClient.calls) > calls


async def test_bank_error_keeps_last_data(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup(hass, entry)
    before = hass.states.get("sensor.bank_boodschappen_periode").state

    FakeClient.fail = EnableBankingError("bank down")
    await _later(hass, freezer, 2)
    await _refresh(hass)
    assert hass.states.get("sensor.bank_boodschappen_periode").state == before
    assert hass.states.get("sensor.ing_nl_last_sync").attributes["last_error"] == "bank down"
    assert entry.state is ConfigEntryState.LOADED


async def test_failed_first_read_retries_hourly(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """No cache and the bank is down: load empty, retry in an hour, not every minute."""
    freezer.move_to(NOW)
    FakeClient.fail = EnableBankingError("bank down")
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert _value(hass, "sensor.bank_boodschappen_periode") == 0.0
    assert FakeClient.calls == ["balances", "balances"]  # one try per account

    await _later(hass, freezer, 0.5)
    assert FakeClient.calls == ["balances", "balances"]
    FakeClient.fail = None
    await _later(hass, freezer, 0.5)
    assert _value(hass, "sensor.bank_boodschappen_periode") == 42.10
    # From now on the normal interval.
    calls = len(FakeClient.calls)
    await _later(hass, freezer, 2)
    assert len(FakeClient.calls) == calls


async def test_failing_account_catches_up_from_its_own_last_read(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Savings fails for 10 days while checking syncs: its window starts at its own last read."""
    freezer.move_to(NOW)
    await _setup(hass, entry)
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
                await _later(hass, freezer, 8)
        windows.clear()
        await _later(hass, freezer, 8)
    start = {uid: d.isoformat() for uid, d in windows}
    assert start["uid-savings"] == "2026-12-13"  # 20 Dec minus a week
    assert start["uid-checking"] > "2026-12-20"


async def test_cancelled_extra_income_is_taken_back(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup(hass, entry)
    gift = tx(40, "2026-12-21", out=False, name="Marktplaats", text="verkoop", ref="gift")
    FakeClient.transactions["uid-checking"].append(gift)
    await _later(hass, freezer, 21)
    assert _value(hass, "sensor.bank_extra_inkomen") == 40.0
    gift["status"] = "CNCL"
    await _later(hass, freezer, 8)
    assert _value(hass, "sensor.bank_extra_inkomen") == 0.0


async def test_rate_limit_stops_reading(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup(hass, entry)
    synced = hass.states.get("sensor.ing_nl_last_sync").state
    FakeClient.calls.clear()
    FakeClient.fail = EnableBankingRateLimited("limit", code="ASPSP_RATE_LIMIT_EXCEEDED")
    await _later(hass, freezer, 2)
    await _refresh(hass)
    assert FakeClient.calls == ["balances"]  # not the second account too
    last_sync = hass.states.get("sensor.ing_nl_last_sync")
    assert last_sync.state == synced
    assert last_sync.attributes["last_error"].startswith("Bank rate limit reached")


async def test_page_cap_is_reported(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    FakeClient.complete = False
    await _setup(hass, entry)
    assert "pages of transactions" in hass.states.get("sensor.ing_nl_last_sync").attributes["last_error"]


# --- consent and key ------------------------------------------------------------------


async def test_expired_session_keeps_data_and_reauths_through_the_callback(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    hass_client_no_auth,
) -> None:
    await async_setup_component(hass, "http", {})
    await async_setup_component(hass, "auth", {})
    freezer.move_to(NOW)
    await _setup(hass, entry)
    FakeClient.fail = EnableBankingAuthError("expired", code="EXPIRED_SESSION")
    await _later(hass, freezer, 2)
    await _refresh(hass)

    assert _value(hass, "sensor.bank_boodschappen_periode") == 42.10  # still on screen
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == [SOURCE_REAUTH]
    flow_id = flows[0]["flow_id"]

    FakeClient.fail = None
    result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["type"] == FlowResultType.EXTERNAL_STEP
    client = await hass_client_no_auth()
    resp = await client.get(
        "/auth/external/callback",
        params={"state": FakeClient.last_auth["state"], "code": "the-code"},
    )
    assert resp.status == 200
    result = await hass.config_entries.flow.async_configure(flow_id)
    await hass.async_block_till_done()
    assert result["type"] == FlowResultType.ABORT and result["reason"] == "reauth_successful"
    assert entry.data["session_id"] == "sess-new"
    assert entry.data["private_key"]  # data_updates kept the rest
    assert "delete:sess-1" in FakeClient.calls  # the old consent is closed
    assert entry.state is ConfigEntryState.LOADED


async def test_expired_session_without_data_fails_setup(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    FakeClient.fail = EnableBankingAuthError("expired", code="EXPIRED_SESSION")
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == [SOURCE_REAUTH]


async def test_rejected_key_raises_a_repair_not_a_reauth(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup(hass, entry)
    FakeClient.fail = EnableBankingKeyRejected("Bad JWT", status=401)
    await _later(hass, freezer, 2)
    await _refresh(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"key_rejected_{entry.entry_id}")
    assert issue is not None and issue.translation_placeholders["bank"] == "ING (NL)"


async def test_rejected_key_without_data_fails_setup(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    FakeClient.fail = EnableBankingKeyRejected("Bad JWT", status=401)
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_unusable_stored_key(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    hass.config_entries.async_update_entry(entry, data={**entry.data, "private_key": "garbage"})
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert FakeClient.calls == []


async def test_consent_renewal_a_week_before_access_ends(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    hass_client_no_auth,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await async_setup_component(hass, "http", {})
    await async_setup_component(hass, "auth", {})
    freezer.move_to("2027-06-12T12:00:00+00:00")
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED  # still working meanwhile
    issue_id = f"consent_expiring_{entry.entry_id}"
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None and issue.translation_placeholders["date"] == "2027-06-18"
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == [SOURCE_REAUTH]

    # Later checks don't stack up more flows.
    await _later(hass, freezer, 9)
    assert len(hass.config_entries.flow.async_progress_by_handler(DOMAIN)) == 1

    flow_id = flows[0]["flow_id"]
    await hass.config_entries.flow.async_configure(flow_id, {})
    client = await hass_client_no_auth()
    monkeypatch.setattr(FakeClient, "create_session", _session_until("2027-12-09T00:00:00+00:00"))
    resp = await client.get(
        "/auth/external/callback",
        params={"state": FakeClient.last_auth["state"], "code": "the-code"},
    )
    assert resp.status == 200
    result = await hass.config_entries.flow.async_configure(flow_id)
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.data["valid_until"] == "2027-12-09T00:00:00+00:00"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


def _session_until(valid_until: str):
    async def create_session(self, code):
        type(self).calls.append("session")
        return Session("sess-renewed", valid_until, [CHECKING, SAVINGS], {"name": "ING"})

    return create_session


async def _reauth_with(hass: HomeAssistant, entry: MockConfigEntry, accounts: list[dict]) -> dict:
    async def create_session(self, code):
        return Session("sess-other", "2027-12-01T00:00:00+00:00", accounts, {"name": "ING"})

    entry.async_start_reauth(hass)
    await hass.async_block_till_done()
    flow_id = hass.config_entries.flow.async_progress_by_handler(DOMAIN)[0]["flow_id"]
    await hass.config_entries.flow.async_configure(flow_id, {})
    with patch.object(FakeClient, "create_session", create_session):
        await hass.config_entries.flow.async_configure(
            flow_id, {"state": _state(hass), "code": "the-code"}
        )
        result = await hass.config_entries.flow.async_configure(flow_id)
    await hass.async_block_till_done()
    return result


async def test_reauth_with_another_login_is_refused(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    await _setup(hass, entry)
    stranger = {"uid": "u-x", "identification_hash": "hash-stranger", "cash_account_type": "CACC"}
    result = await _reauth_with(hass, entry, [stranger])
    assert result["reason"] == "reauth_wrong_accounts"
    assert entry.data["session_id"] == "sess-1"
    assert "delete:sess-other" in FakeClient.calls


async def test_reauth_with_fewer_accounts_updates_the_unique_id(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    await _setup(hass, entry)
    result = await _reauth_with(hass, entry, [CHECKING])
    assert result["reason"] == "reauth_successful"
    assert entry.unique_id == _accounts_id([CHECKING])
    # Its balance and the savings sensor go; they'd only ever be unavailable.
    assert hass.states.get("sensor.spaarrekening") is None
    assert hass.states.get("sensor.ing_nl_spaarrekening_4321_balance") is None
    assert hass.states.get("sensor.ing_nl_betaalrekening_4567_balance") is not None


async def test_reauth_with_a_rejected_key(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await _setup(hass, entry)
    entry.async_start_reauth(hass)
    await hass.async_block_till_done()
    flow_id = hass.config_entries.flow.async_progress_by_handler(DOMAIN)[0]["flow_id"]
    FakeClient.fail_setup = EnableBankingKeyRejected("Bad JWT", status=401)
    result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["type"] == FlowResultType.ABORT and result["reason"] == "reauth_key_invalid"


# --- services, options, lifecycle -------------------------------------------------------


async def test_new_pay_period_at_midnight_without_a_read(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    freezer.move_to("2026-12-24T23:59:00+01:00")
    await _setup(hass, entry)
    assert hass.states.get("sensor.bank_boodschappen_periode").attributes["period_start"] == "2026-11-25"
    calls = len(FakeClient.calls)
    freezer.move_to("2026-12-25T00:00:11+01:00")
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    groceries = hass.states.get("sensor.bank_boodschappen_periode")
    assert groceries.attributes["period_start"] == "2026-12-25"
    assert float(groceries.state) == 0.0
    assert len(FakeClient.calls) == calls


async def test_busy_payday_sensor_doesnt_rederive(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    hass.states.async_set("sensor.payday", "25", {"updated": 1})
    hass.config_entries.async_update_entry(entry, options={**entry.options, "payday_entity": "sensor.payday"})
    await _setup(hass, entry)
    coordinator = entry.runtime_data
    with patch.object(coordinator, "_derive", wraps=coordinator._derive) as derive:
        hass.states.async_set("sensor.payday", "25", {"updated": 2})
        await hass.async_block_till_done()
        assert derive.call_count == 0
        hass.states.async_set("sensor.payday", "1", {"updated": 3})
        await hass.async_block_till_done()
        assert derive.call_count == 1


async def test_no_savings_account(hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory) -> None:
    """Savings set to "—": no sensor.spaarrekening, and its transfers out count."""
    freezer.move_to(NOW)
    hass.config_entries.async_update_entry(entry, options={**entry.options, "savings_account": "none"})
    await _setup(hass, entry)
    assert hass.states.get("sensor.spaarrekening") is None
    # The savings account's 100 "to Me" is an own transfer (checking's IBAN): not spending.
    assert _value(hass, "sensor.bank_overig_periode") == 0.0


async def test_no_accounts_abort_closes_the_session(hass: HomeAssistant, pem: str) -> None:
    async def empty(self, code):
        type(self).calls.append("session")
        return Session("sess-empty", None, [], {})

    result = await _to_bank(hass, pem)
    flow_id = result["flow_id"]
    with patch.object(FakeClient, "create_session", empty):
        await hass.config_entries.flow.async_configure(
            flow_id, {"state": _state(hass), "code": "the-code"}
        )
        result = await hass.config_entries.flow.async_configure(flow_id)
    assert result["reason"] == "no_accounts"
    assert "delete:sess-empty" in FakeClient.calls


async def test_transactions_service_and_payday_helper(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    hass.states.async_set("input_number.payday", "1")
    hass.config_entries.async_update_entry(entry, options={**entry.options, "payday_entity": "input_number.payday"})
    await _setup(hass, entry)
    groceries = hass.states.get("sensor.bank_boodschappen_periode")
    assert groceries.attributes["period_start"] == "2026-12-01"

    result = await hass.services.async_call(
        DOMAIN, "bank_transactions", {"start_date": "2026-11-01"}, blocking=True, return_response=True
    )
    kinds = {(t["shop"], t["kind"]) for t in result["transactions"]}
    assert ("Werkgever BV", "salary") in kinds and ("Me", "own") in kinds
    assert all(t["date"] >= "2026-11-01" for t in result["transactions"])
    dates = [t["date"] for t in result["transactions"]]
    assert dates == sorted(dates, reverse=True)
    only = await hass.services.async_call(
        DOMAIN, "bank_transactions", {"entry_id": entry.entry_id, "start_date": "2026-12-09",
                                      "end_date": "2026-12-09"},
        blocking=True, return_response=True,
    )
    assert [t["shop"] for t in only["transactions"]] == ["Albert Heijn 1234"]
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "bank_transactions",
            {"start_date": "2026-12-10", "end_date": "2026-12-01"},
            blocking=True,
            return_response=True,
        )

    # Payday helper moves → new period, no bank call.
    calls = len(FakeClient.calls)
    hass.states.async_set("input_number.payday", "25")
    await hass.async_block_till_done()
    groceries = hass.states.get("sensor.bank_boodschappen_periode")
    assert groceries.attributes["period_start"] == "2026-11-25"
    assert len(FakeClient.calls) == calls


@pytest.mark.parametrize(
    ("service", "response"), [("bank_refresh", False), ("bank_transactions", True)]
)
async def test_bank_services_need_admin(
    hass: HomeAssistant, entry: MockConfigEntry, hass_read_only_user, service: str, response: bool
) -> None:
    await _setup(hass, entry)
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
        await _refresh(hass)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "bank_transactions", {"entry_id": "nope"}, blocking=True, return_response=True
        )


async def test_options_flow_validates_rules_and_reloads(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    await _setup(hass, entry)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == FlowResultType.FORM
    base = {
        "savings_account": "hash-savings",
        "payday_day": 25,
        "update_hours": 12,
        "salary_keywords": "salaris",
    }
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**base, "rules": "boodschappen lidl"}
    )
    assert result["errors"] == {"rules": "invalid_rules"}
    calls = len(FakeClient.calls)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**base, "rules": "boodschappen: lidl\nhuisdieren: dierenarts"}
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert hass.states.get("sensor.bank_huisdieren_periode") is not None
    # Categories dropped from the rules are removed, not left unavailable.
    assert hass.states.get("sensor.bank_kleding_periode") is None
    assert er.async_get(hass).async_get("sensor.bank_kleding_periode") is None
    assert entry.runtime_data._interval == timedelta(hours=12)
    assert len(FakeClient.calls) == calls  # re-sorted from the cache


async def test_options_flow_only_for_banks(hass: HomeAssistant) -> None:
    from custom_components.fibbers_bridge.config_flow import FibbersBridgeConfigFlow

    bridge = MockConfigEntry(domain=DOMAIN, data={})
    assert not FibbersBridgeConfigFlow.async_supports_options_flow(bridge)


async def test_unload_drops_the_listeners(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    hass.config_entries.async_update_entry(entry, options={**entry.options, "payday_entity": "input_number.payday"})
    await _setup(hass, entry)
    coordinator = entry.runtime_data
    assert coordinator._unsubs
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert coordinator._unsubs == []


async def test_diagnostics_hold_no_secrets(hass: HomeAssistant, entry: MockConfigEntry, pem: str) -> None:
    from custom_components.fibbers_bridge.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    await _setup(hass, entry)
    diag = await async_get_config_entry_diagnostics(hass, entry)
    data = diag["entry_data"]
    for key in ("private_key", "session_id", "application_id", "redirect_url"):
        assert data[key] == "**REDACTED**", key
    for account in data["accounts"]:
        for key in ("uid", "identification_hash", "account_id", "product", "name"):
            assert account.get(key, "**REDACTED**") == "**REDACTED**", key
    assert diag["options"]["savings_account"] == "**REDACTED**"
    text = repr(diag)
    for secret in ("PRIVATE KEY", "sess-1", APP_ID, "NL01INGB", "uid-checking", "hash-checking",
                   "Albert Heijn", "Betaalrekening", "J. Doe"):
        assert secret not in text


async def test_removing_the_bank_cleans_up(
    hass: HomeAssistant, entry: MockConfigEntry, hass_storage: dict
) -> None:
    await _setup(hass, entry)
    store_key = f"{DOMAIN}.bank.{entry.entry_id}"
    assert store_key in hass_storage
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert "delete:sess-1" in FakeClient.calls
    assert store_key not in hass_storage


async def test_one_failing_account_doesnt_stall_the_others(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup(hass, entry)
    FakeClient.transactions["uid-checking"].append(tx(9.99, "2026-12-20", name="Lidl", ref="new"))
    real = FakeClient.get_balances

    async def savings_broken(self, uid):
        if uid == "uid-savings":
            raise EnableBankingError("account closed")
        return await real(self, uid)

    await _later(hass, freezer, 2)
    with patch.object(FakeClient, "get_balances", savings_broken):
        await _refresh(hass)
    shops = [t["shop"] for t in hass.states.get("sensor.bank_boodschappen_periode").attributes["transactions"]]
    assert "Lidl" in shops
    assert hass.states.get("sensor.ing_nl_last_sync").attributes["last_error"] == "account closed"


async def test_accounts_dropped_at_reauth_stop_counting(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await _setup(hass, entry)
    assert _value(hass, "sensor.bank_boodschappen_periode") == 42.10

    # Re-authorised with only the savings account: checking's spending must go.
    hass.config_entries.async_update_entry(entry, data={**entry.data, "accounts": [SAVINGS]})
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await _later(hass, freezer, 2)
    await _refresh(hass)
    assert _value(hass, "sensor.bank_boodschappen_periode") == 0.0


def test_account_key_is_stable_without_a_hash() -> None:
    from custom_components.fibbers_bridge.bank import account_key

    a = {"uid": "u1", "account_id": {"iban": "nl01 ingb 0001 2345 67"}}
    b = {"uid": "u2", "account_id": {"iban": "NL01INGB0001234567"}}
    assert account_key(a) == account_key(b)
    assert account_key(a).startswith("iban:") and "NL01" not in account_key(a)
