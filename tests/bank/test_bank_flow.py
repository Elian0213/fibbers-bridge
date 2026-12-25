"""Adding a bank through the real OAuth callback, re-authorising, and the bank's options.

The Enable Banking API is `FakeClient`; the flow, Home Assistant's callback view,
the coordinator and storage are real.
"""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.fibbers_bridge.bank.api import (
    EnableBankingAuthError,
    EnableBankingError,
    EnableBankingKeyRejected,
    Session,
)
from custom_components.fibbers_bridge.bank.config_flow import _accounts_id
from custom_components.fibbers_bridge.const import DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import (
    APP_ID,
    CHECKING,
    NOW,
    REDIRECT,
    SAVINGS,
    FakeClient,
    later,
    oauth_state,
    refresh,
    setup,
    value,
)


async def _start_bank_flow(hass: HomeAssistant, pem: str, redirect: str = REDIRECT) -> dict:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "bank"}
    )
    assert result["type"] == FlowResultType.FORM and result["step_id"] == "bank"
    with patch(
        "custom_components.fibbers_bridge.bank.config_flow._read_key_upload", return_value=pem
    ):
        return await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "application_id": f" {APP_ID} ",
                "key_file": "0b3fd2a4-2b1d-4b8a-9d7c-2f1d5a9e6c11",
                "redirect_url": redirect,
            },
        )


async def _to_bank(hass: HomeAssistant, pem: str) -> dict:
    result = await _start_bank_flow(hass, pem)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"country": "NL", "psu_type": "personal"}
    )
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"aspsp": "Example Bank"}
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
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"aspsp": "Example Bank"}
    )
    assert result["type"] == FlowResultType.EXTERNAL_STEP
    assert result["url"] == "https://bank.example/consent"
    auth = FakeClient.last_auth
    assert auth["redirect_url"] == REDIRECT and auth["aspsp_name"] == "Example Bank"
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
    assert result["title"] == "Example Bank (NL)"
    assert result["result"].unique_id == _accounts_id([CHECKING, SAVINGS])
    data = result["data"]
    assert data["application_id"] == APP_ID and data["session_id"] == "sess-new"
    assert "name" not in data["accounts"][0]  # the holder's name isn't kept
    assert data["private_key"] == pem  # PKCS8 in, the same PKCS8 out
    assert result["options"] == {}  # the goal's savings account is the household's


async def test_stored_key_is_normalised(hass: HomeAssistant, pem: str) -> None:
    upload = "# downloaded from the Control Panel\n" + pem
    result = await _start_bank_flow(hass, upload)
    assert result["step_id"] == "bank_country"
    flow = hass.config_entries.flow._progress[result["flow_id"]]
    assert flow._bank["private_key"] == pem


async def test_forged_callback_is_refused(
    hass: HomeAssistant, pem: str, hass_client_no_auth
) -> None:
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
async def test_redirect_must_be_https_callback(
    hass: HomeAssistant, pem: str, redirect: str
) -> None:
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
        flow_id, {"state": oauth_state(hass), "error": "access_denied"}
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
        flow_id, {"state": oauth_state(hass), "error": "[click](https://evil.example)"}
    )
    result = await hass.config_entries.flow.async_configure(flow_id)
    assert result["description_placeholders"] == {"error": "unknown"}


async def test_same_accounts_twice_is_refused(
    hass: HomeAssistant, entry: MockConfigEntry, pem: str
) -> None:
    result = await _to_bank(hass, pem)
    flow_id = result["flow_id"]
    await hass.config_entries.flow.async_configure(
        flow_id, {"state": oauth_state(hass), "code": "the-code"}
    )
    result = await hass.config_entries.flow.async_configure(flow_id)
    assert result["type"] == FlowResultType.ABORT and result["reason"] == "already_configured"
    assert "delete:sess-new" in FakeClient.calls  # the unused consent is closed


async def test_no_accounts_abort_closes_the_session(hass: HomeAssistant, pem: str) -> None:
    async def empty(self, code):
        type(self).calls.append("session")
        return Session("sess-empty", None, [], {})

    result = await _to_bank(hass, pem)
    flow_id = result["flow_id"]
    with patch.object(FakeClient, "create_session", empty):
        await hass.config_entries.flow.async_configure(
            flow_id, {"state": oauth_state(hass), "code": "the-code"}
        )
        result = await hass.config_entries.flow.async_configure(flow_id)
    assert result["reason"] == "no_accounts"
    assert "delete:sess-empty" in FakeClient.calls


async def test_expired_session_keeps_data_and_reauths_through_the_callback(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    hass_client_no_auth,
) -> None:
    await async_setup_component(hass, "http", {})
    await async_setup_component(hass, "auth", {})
    freezer.move_to(NOW)
    await setup(hass, entry)
    FakeClient.fail = EnableBankingAuthError("expired", code="EXPIRED_SESSION")
    await later(hass, freezer, 2)
    await refresh(hass)

    assert value(hass, "sensor.bank_boodschappen_periode") == 42.10  # still on screen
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
    await hass.async_block_till_done(wait_background_tasks=True)
    assert result["type"] == FlowResultType.ABORT and result["reason"] == "reauth_successful"
    assert entry.data["session_id"] == "sess-new"
    assert entry.data["private_key"]  # data_updates kept the rest
    assert "delete:sess-1" in FakeClient.calls  # the old consent is closed
    assert entry.state is ConfigEntryState.LOADED


async def test_expired_session_without_data_fails_setup(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    FakeClient.fail = EnableBankingAuthError("expired", code="EXPIRED_SESSION")
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == [SOURCE_REAUTH]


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
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED  # still working meanwhile
    issue_id = f"consent_expiring_{entry.entry_id}"
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None and issue.translation_placeholders["date"] == "2027-06-18"
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == [SOURCE_REAUTH]

    # Later checks don't stack up more flows.
    await later(hass, freezer, 9)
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
    await hass.async_block_till_done(wait_background_tasks=True)
    assert result["reason"] == "reauth_successful"
    assert entry.data["valid_until"] == "2027-12-09T00:00:00+00:00"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


def _session_until(valid_until: str):
    async def create_session(self, code):
        type(self).calls.append("session")
        return Session("sess-renewed", valid_until, [CHECKING, SAVINGS], {"name": "Example Bank"})

    return create_session


async def _reauth_with(hass: HomeAssistant, entry: MockConfigEntry, accounts: list[dict]) -> dict:
    async def create_session(self, code):
        return Session(
            "sess-other", "2027-12-01T00:00:00+00:00", accounts, {"name": "Example Bank"}
        )

    entry.async_start_reauth(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    flow_id = hass.config_entries.flow.async_progress_by_handler(DOMAIN)[0]["flow_id"]
    await hass.config_entries.flow.async_configure(flow_id, {})
    with patch.object(FakeClient, "create_session", create_session):
        await hass.config_entries.flow.async_configure(
            flow_id, {"state": oauth_state(hass), "code": "the-code"}
        )
        result = await hass.config_entries.flow.async_configure(flow_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return result


async def test_reauth_with_another_login_is_refused(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    await setup(hass, entry)
    stranger = {"uid": "u-x", "identification_hash": "hash-stranger", "cash_account_type": "CACC"}
    result = await _reauth_with(hass, entry, [stranger])
    assert result["reason"] == "reauth_wrong_accounts"
    assert entry.data["session_id"] == "sess-1"
    assert "delete:sess-other" in FakeClient.calls


async def test_reauth_with_fewer_accounts_updates_the_unique_id(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    await setup(hass, entry)
    result = await _reauth_with(hass, entry, [CHECKING])
    assert result["reason"] == "reauth_successful"
    assert entry.unique_id == _accounts_id([CHECKING])
    # Its balance and the savings sensor go; they'd only ever be unavailable.
    assert hass.states.get("sensor.spaarrekening") is None
    assert hass.states.get("sensor.example_bank_nl_spaarrekening_4321_balance") is None
    assert hass.states.get("sensor.example_bank_nl_betaalrekening_4567_balance") is not None


async def test_reauth_with_a_rejected_key(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await setup(hass, entry)
    entry.async_start_reauth(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    flow_id = hass.config_entries.flow.async_progress_by_handler(DOMAIN)[0]["flow_id"]
    FakeClient.fail_setup = EnableBankingKeyRejected("Bad JWT", status=401)
    result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["type"] == FlowResultType.ABORT and result["reason"] == "reauth_key_invalid"


async def test_options_flow_only_for_banks(hass: HomeAssistant) -> None:
    from custom_components.fibbers_bridge.config_flow import FibbersBridgeConfigFlow

    bridge = MockConfigEntry(domain=DOMAIN, data={})
    assert not FibbersBridgeConfigFlow.async_supports_options_flow(bridge)


async def _options_page(hass: HomeAssistant, entry: MockConfigEntry, page: str) -> dict:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": page}
    )


PERSON = {
    "Betaalrekening ···4567": "person",
    "Spaarrekening ···4321": "savings",
    "income_match": "salaris",
    "payday_day": 25,
    "payday_shift": "previous",
    "december_day": 0,
    "december_weekday": "none",
    "income_min_gap_days": 12,
    "income_amount": "last",
    "allowance_day": 20,
}


async def test_bank_options_are_general_and_person(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    await setup(hass, entry)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == FlowResultType.MENU
    assert result["menu_options"] == ["general", "person"]
    result = await _options_page(hass, entry, "general")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"update_hours": 12}
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data._hours == 12


async def test_person_options_default_and_set_the_payday_rule(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    await setup(hass, entry)
    result = await _options_page(hass, entry, "person")
    defaults = {
        str(key): key.default() for key in result["data_schema"].schema if callable(key.default)
    }
    assert defaults["payday_shift"] == "auto"
    assert defaults["december_day"] == 0 and defaults["december_weekday"] == "none"
    assert defaults["allowance_day"] == 20 and defaults["income_amount"] == "last"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {**PERSON, "payday_day": 23, "december_day": 19.0, "allowance_match": " benefit "},
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (entry.options["payday_day"], entry.options["december_day"]) == (23, 19)
    assert entry.options["allowance_match"] == "benefit"
    assert [r.kind for r in entry.runtime_data.income_rules] == ["salary", "allowance"]
    # Chosen by hand, and back to what the salaries say.
    assert entry.options["payday_shift"] == entry.runtime_data.payday_rule.shift == "previous"
    result = await _options_page(hass, entry, "person")
    defaults = {
        str(key): key.default() for key in result["data_schema"].schema if callable(key.default)
    }
    assert defaults["payday_shift"] == "previous"
    await hass.config_entries.options.async_configure(
        result["flow_id"], {**PERSON, "payday_shift": "auto"}
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.runtime_data.payday_rule.shift == "auto"


@pytest.mark.parametrize(
    ("stored", "kept"), [("previous", None), ("next", "next"), ("none", "none")]
)
async def test_the_default_payday_shift_was_stored_as_if_chosen(
    hass: HomeAssistant, entry: MockConfigEntry, stored: str, kept: str | None
) -> None:
    """The form of before saved every field, so *previous* doesn't say who picked it."""
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "payday_shift": stored, "payday_day": 23}
    )
    await setup(hass, entry)
    assert (
        entry.options.get("payday_shift"),
        entry.options["payday_day"],
        entry.minor_version,
    ) == (kept, 23, 4)
    # From now on it does.
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "payday_shift": "previous"}
    )
    await hass.config_entries.async_reload(entry.entry_id)
    assert entry.options["payday_shift"] == "previous"
