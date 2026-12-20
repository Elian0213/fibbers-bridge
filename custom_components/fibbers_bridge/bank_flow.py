"""Config-flow steps for an Enable Banking bank, and its options.

The flow, as the user sees it:

1. **bank** — Application ID + upload the `.pem` private key from the Enable
   Banking Control Panel. We check the key, ask the API which application it
   belongs to, and check that our redirect URL is in the app's allowed list (the
   most common setup mistake), naming the exact URL to add if it isn't.
2. **bank_country** — country and personal/business.
3. **bank_aspsp** — the bank, from the banks Enable Banking offers there.
4. **bank_auth** — an *external step*: the browser goes to the bank, the user
   approves, the bank sends them to `https://my.home-assistant.io/redirect/oauth`,
   which forwards to this Home Assistant's standard `/auth/external/callback`.
   That view checks the signed `state` and resumes this flow with the `code`.
5. **bank_session** — trade the code for a session and create the entry.

Re-authorisation (a bank consent lasts at most 90-180 days) runs steps 4-5 again
from the stored key and bank, then reloads the entry.

Security: the key is read once from the upload (Home Assistant deletes the temp
file), validated, re-serialised on its own and kept only in the config entry;
never in a form, a log or diagnostics. The `state` sent to the bank is Home
Assistant's signed JWT plus a per-flow nonce, so a callback only resumes the flow
that started it.
"""

from __future__ import annotations

from datetime import timedelta
import hashlib
import logging
import re
import secrets
from typing import Any
from urllib.parse import urlsplit

import voluptuous as vol

from homeassistant.config_entries import SOURCE_REAUTH, ConfigFlowResult, OptionsFlow
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    FileSelector,
    FileSelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
)
from homeassistant.util import dt as dt_util

from . import banklogic
from .bank import account_key, account_label, default_savings_account
from .const import (
    CONF_ACCOUNTS,
    CONF_APPLICATION_ID,
    CONF_ASPSP,
    CONF_COUNTRY,
    CONF_KEY_FILE,
    CONF_KIND,
    CONF_PRIVATE_KEY,
    CONF_PSU_TYPE,
    CONF_REDIRECT_URL,
    CONF_SESSION_ID,
    CONF_VALID_UNTIL,
    CONSENT_MARGIN_S,
    DEFAULT_CONSENT_DAYS,
    DEFAULT_PAYDAY_DAY,
    DEFAULT_PAYDAY_ENTITY,
    DEFAULT_UPDATE_HOURS,
    KIND_BANK,
    MAX_KEY_FILE_BYTES,
    MAX_UPDATE_HOURS,
    MIN_UPDATE_HOURS,
    NO_SAVINGS_ACCOUNT,
    OPT_OWN_IBANS,
    OPT_PAYDAY_DAY,
    OPT_PAYDAY_ENTITY,
    OPT_RULES,
    OPT_SALARY_KEYWORDS,
    OPT_SAVINGS_ACCOUNT,
    OPT_UPDATE_HOURS,
)
from .enablebanking import (
    EnableBankingAuthError,
    EnableBankingClient,
    EnableBankingError,
    EnableBankingKeyRejected,
    InvalidPrivateKey,
    load_private_key,
    private_key_pem,
)

_LOGGER = logging.getLogger(__name__)

# The redirect every Home Assistant can use: My Home Assistant forwards it to the
# user's own instance (/auth/external/callback), so one URL works for everyone.
MY_REDIRECT_URL = "https://my.home-assistant.io/redirect/oauth"

DOCS_URL = "https://github.com/Elian0213/fibbers-bridge/blob/main/docs/BANKING.md"

# Countries Enable Banking covers (EEA + UK), used when the application doesn't
# list its own.
FALLBACK_COUNTRIES = (
    "AT BE BG HR CY CZ DK EE FI FR DE GR HU IS IE IT LV LI LT LU MT NL NO PL PT RO SK SI ES SE GB"
).split()

# Account fields worth keeping in the entry. The holder's name and address that
# some banks return are left out: nothing here needs them.
_ACCOUNT_FIELDS = (
    "uid",
    "identification_hash",
    "account_id",
    "cash_account_type",
    "currency",
    "product",
    "details",
)


def _read_key_upload(hass: Any, file_id: str) -> str:
    """Read the uploaded key file (executor). HA deletes the temp file after."""
    from homeassistant.components.file_upload import process_uploaded_file  # noqa: PLC0415

    with process_uploaded_file(hass, file_id) as path:
        if path.stat().st_size > MAX_KEY_FILE_BYTES:
            raise InvalidPrivateKey("file is too large to be a key")
        return path.read_text(encoding="utf-8", errors="strict")


def _encode_state(hass: Any, flow_id: str, redirect_url: str, nonce: str) -> str:
    """Home Assistant's signed OAuth state, which /auth/external/callback expects."""
    from homeassistant.helpers.config_entry_oauth2_flow import (  # noqa: PLC0415
        _encode_jwt,
    )

    return _encode_jwt(hass, {"flow_id": flow_id, "redirect_uri": redirect_url, "nonce": nonce})


def _redirect_allowed(url: str) -> bool:
    """My Home Assistant, or this instance's own callback over HTTPS: the code is a credential."""
    if url == MY_REDIRECT_URL:
        return True
    parts = urlsplit(url)
    return parts.scheme == "https" and bool(parts.netloc) and parts.path == "/auth/external/callback"


_REASON = re.compile(r"[A-Za-z0-9_]{1,64}")


def _reason(value: Any) -> str:
    """An error code fit for an abort message; free text from outside never is."""
    text = value.code if isinstance(value, EnableBankingError) else value
    return text if isinstance(text, str) and _REASON.fullmatch(text) else "unknown"


def _slim_account(account: dict[str, Any]) -> dict[str, Any]:
    slim = {k: account[k] for k in _ACCOUNT_FIELDS if account.get(k) is not None}
    if isinstance(slim.get("account_id"), dict):
        slim["account_id"] = {
            k: v for k, v in slim["account_id"].items() if k in ("iban", "other")
        }
    return slim


def _accounts_id(accounts: list[dict[str, Any]]) -> str:
    keys = ",".join(sorted(account_key(a) for a in accounts))
    return f"enablebanking_{hashlib.sha256(keys.encode()).hexdigest()[:24]}"


class BankFlowMixin:
    """The Enable Banking steps of FibbersBridgeConfigFlow (see module docstring)."""

    def __init__(self) -> None:
        super().__init__()
        self._bank: dict[str, Any] = {}
        self._bank_key: Any = None
        self._bank_app: dict[str, Any] = {}
        self._aspsps: dict[str, dict[str, Any]] = {}
        self._bank_external: dict[str, Any] = {}
        self._bank_nonce = ""

    def _bank_client(self) -> EnableBankingClient:
        return EnableBankingClient(
            async_get_clientsession(self.hass), self._bank[CONF_APPLICATION_ID], self._bank_key
        )

    # --- 1. application + key ----------------------------------------------------------

    async def async_step_bank(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        placeholders = {
            "redirect_url": MY_REDIRECT_URL,
            "control_panel_url": "https://enablebanking.com/cp/applications",
            "docs_url": DOCS_URL,
        }
        if user_input is not None:
            redirect = user_input.get(CONF_REDIRECT_URL, MY_REDIRECT_URL).strip()
            placeholders["redirect_url"] = redirect
            errors = await self._check_application(
                user_input[CONF_APPLICATION_ID].strip(), user_input[CONF_KEY_FILE], redirect
            )
            if not errors:
                return await self.async_step_bank_country()

        return self.async_show_form(
            step_id="bank",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_APPLICATION_ID,
                        default=(user_input or {}).get(CONF_APPLICATION_ID, ""),
                    ): TextSelector(),
                    vol.Required(CONF_KEY_FILE): FileSelector(
                        FileSelectorConfig(accept=".pem,.key,application/x-pem-file")
                    ),
                    vol.Optional(
                        CONF_REDIRECT_URL,
                        default=(user_input or {}).get(CONF_REDIRECT_URL, MY_REDIRECT_URL),
                    ): TextSelector(),
                }
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def _check_application(self, app_id: str, file_id: str, redirect: str) -> dict[str, str]:
        """Load the key and ask the API which application it signs for; errors by field."""
        try:
            # Read first, whatever else is wrong: HA deletes the upload only once it's read.
            pem = await self.hass.async_add_executor_job(_read_key_upload, self.hass, file_id)
            self._bank_key = await self.hass.async_add_executor_job(load_private_key, pem)
        except (InvalidPrivateKey, ValueError, UnicodeDecodeError) as err:
            _LOGGER.debug("Rejected Enable Banking key upload: %s", err)
            return {CONF_KEY_FILE: "invalid_key"}
        if not _redirect_allowed(redirect):
            return {CONF_REDIRECT_URL: "redirect_invalid"}
        self._bank = {
            CONF_APPLICATION_ID: app_id,
            CONF_PRIVATE_KEY: private_key_pem(self._bank_key),
            CONF_REDIRECT_URL: redirect,
        }
        try:
            self._bank_app = await self._bank_client().get_application()
        except (EnableBankingAuthError, EnableBankingKeyRejected):
            return {"base": "invalid_auth"}
        except EnableBankingError as err:
            _LOGGER.debug("Enable Banking /application failed: %s", err)
            return {"base": "bank_cannot_connect"}
        allowed = self._bank_app.get("redirect_urls") or []
        if allowed and redirect not in allowed:
            return {CONF_REDIRECT_URL: "redirect_not_allowed"}
        if self._bank_app.get("active") is False:
            return {"base": "app_inactive"}
        return {}

    # --- 2. country --------------------------------------------------------------------

    async def async_step_bank_country(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            self._bank[CONF_COUNTRY] = user_input[CONF_COUNTRY]
            self._bank[CONF_PSU_TYPE] = user_input[CONF_PSU_TYPE]
            try:
                aspsps = await self._bank_client().get_aspsps(
                    user_input[CONF_COUNTRY], user_input[CONF_PSU_TYPE]
                )
            except EnableBankingError as err:
                _LOGGER.debug("Enable Banking /aspsps failed: %s", err)
                errors["base"] = "bank_cannot_connect"
            else:
                self._aspsps = {a["name"]: a for a in aspsps}
                if self._aspsps:
                    return await self.async_step_bank_aspsp()
                errors["base"] = "no_banks"

        countries = sorted(self._bank_app.get("countries") or FALLBACK_COUNTRIES)
        default_country = self.hass.config.country if self.hass.config.country in countries else countries[0]
        return self.async_show_form(
            step_id="bank_country",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_COUNTRY, default=default_country): SelectSelector(
                        SelectSelectorConfig(options=countries, mode=SelectSelectorMode.DROPDOWN)
                    ),
                    vol.Required(CONF_PSU_TYPE, default="personal"): SelectSelector(
                        SelectSelectorConfig(
                            options=["personal", "business"],
                            translation_key="psu_type",
                        )
                    ),
                }
            ),
            errors=errors,
        )

    # --- 3. bank -------------------------------------------------------------------------

    async def async_step_bank_aspsp(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None and user_input[CONF_ASPSP] in self._aspsps:
            self._bank[CONF_ASPSP] = user_input[CONF_ASPSP]
            return await self.async_step_bank_auth()

        options = [
            SelectOptionDict(value=name, label=f"{name} (beta)" if a.get("beta") else name)
            for name, a in sorted(self._aspsps.items(), key=lambda kv: kv[0].lower())
        ]
        return self.async_show_form(
            step_id="bank_aspsp",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ASPSP): SelectSelector(
                        SelectSelectorConfig(options=options, mode=SelectSelectorMode.DROPDOWN)
                    )
                }
            ),
        )

    # --- 4. approve at the bank (external step) ------------------------------------------

    def _consent_until(self) -> str:
        aspsp = self._aspsps.get(self._bank.get(CONF_ASPSP, ""), {})
        seconds = aspsp.get("maximum_consent_validity")
        if not isinstance(seconds, int) or seconds <= CONSENT_MARGIN_S:
            seconds = DEFAULT_CONSENT_DAYS * 86400
        return (dt_util.utcnow() + timedelta(seconds=seconds - CONSENT_MARGIN_S)).isoformat()

    async def async_step_bank_auth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            # Resumed by /auth/external/callback, which checked the signature. The
            # nonce ties it to this flow's own authorisation: the external step has
            # no schema, so anything posted to the flow ends up here too.
            state = user_input.get("state")
            nonce = state.get("nonce") if isinstance(state, dict) else None
            if not (
                self._bank_nonce
                and isinstance(nonce, str)
                and secrets.compare_digest(nonce, self._bank_nonce)
                and state.get("flow_id") == self.flow_id
            ):
                self._bank_external = {"error": "invalid_state"}
                return self.async_external_step_done(next_step_id="bank_rejected")
            self._bank_external = user_input
            next_step = "bank_session" if user_input.get("code") else "bank_rejected"
            return self.async_external_step_done(next_step_id=next_step)

        self._bank_nonce = secrets.token_urlsafe(24)
        try:
            state = _encode_state(
                self.hass, self.flow_id, self._bank[CONF_REDIRECT_URL], self._bank_nonce
            )
        except ImportError:
            return self.async_abort(reason="oauth_unsupported")
        try:
            url = await self._bank_client().start_authorization(
                aspsp_name=self._bank[CONF_ASPSP],
                country=self._bank[CONF_COUNTRY],
                valid_until=self._consent_until(),
                redirect_url=self._bank[CONF_REDIRECT_URL],
                state=state,
                psu_type=self._bank.get(CONF_PSU_TYPE, "personal"),
            )
        except EnableBankingError as err:
            _LOGGER.warning("Could not start the bank authorisation: %s", err)
            return self.async_abort(
                reason="auth_start_failed", description_placeholders={"error": _reason(err)}
            )
        return self.async_external_step(step_id="bank_auth", url=url)

    async def async_step_bank_rejected(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        error = _reason(self._bank_external.get("error"))
        return self.async_abort(reason="bank_rejected", description_placeholders={"error": error})

    # --- 5. session ------------------------------------------------------------------------

    async def async_step_bank_session(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        try:
            session = await self._bank_client().create_session(self._bank_external["code"])
        except EnableBankingError as err:
            _LOGGER.warning("Could not create the bank session: %s", err)
            return self.async_abort(
                reason="session_failed", description_placeholders={"error": _reason(err)}
            )
        if not session.accounts:
            await self._close_session(session.session_id)
            return self.async_abort(reason="no_accounts")

        data = {
            CONF_KIND: KIND_BANK,
            **self._bank,
            CONF_SESSION_ID: session.session_id,
            CONF_VALID_UNTIL: session.valid_until or self._consent_until(),
            CONF_ACCOUNTS: [_slim_account(a) for a in session.accounts],
        }

        if self.source == SOURCE_REAUTH:
            entry = self._get_reauth_entry()
            old = {account_key(a) for a in entry.data.get(CONF_ACCOUNTS) or []}
            if old and not old & {account_key(a) for a in data[CONF_ACCOUNTS]}:
                # Someone else's login: it would silently replace this bank's history.
                await self._close_session(session.session_id)
                return self.async_abort(reason="reauth_wrong_accounts")
            old_session = entry.data.get(CONF_SESSION_ID)
            if old_session and old_session != session.session_id:
                await self._close_session(old_session)
            return self.async_update_reload_and_abort(
                entry, unique_id=_accounts_id(data[CONF_ACCOUNTS]), data_updates=data
            )

        # One entry per set of accounts: the same login twice is refused, a second
        # login at the same bank (a partner's) is not.
        await self.async_set_unique_id(_accounts_id(data[CONF_ACCOUNTS]))
        if self.unique_id in self._async_current_ids(include_ignore=False):
            await self._close_session(session.session_id)
            return self.async_abort(reason="already_configured")

        options = {OPT_SAVINGS_ACCOUNT: default_savings_account(data[CONF_ACCOUNTS])}
        title = f"{self._bank[CONF_ASPSP]} ({self._bank[CONF_COUNTRY]})"
        return self.async_create_entry(title=title, data=data, options=options)

    async def _close_session(self, session_id: str) -> None:
        try:
            await self._bank_client().delete_session(session_id)
        except EnableBankingError:
            pass  # it expires on its own

    # --- re-authorisation ------------------------------------------------------------------

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        if entry_data.get(CONF_KIND) != KIND_BANK:
            return self.async_abort(reason="reauth_unsupported")
        self._bank = {
            k: entry_data[k]
            for k in (
                CONF_APPLICATION_ID,
                CONF_PRIVATE_KEY,
                CONF_REDIRECT_URL,
                CONF_COUNTRY,
                CONF_ASPSP,
                CONF_PSU_TYPE,
            )
            if k in entry_data
        }
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is None:
            return self.async_show_form(
                step_id="reauth_confirm",
                description_placeholders={"bank": self._bank.get(CONF_ASPSP, "your bank")},
            )
        try:
            self._bank_key = await self.hass.async_add_executor_job(
                load_private_key, self._bank[CONF_PRIVATE_KEY]
            )
            aspsps = await self._bank_client().get_aspsps(
                self._bank[CONF_COUNTRY], self._bank.get(CONF_PSU_TYPE, "personal")
            )
        except (InvalidPrivateKey, KeyError, EnableBankingKeyRejected):
            return self.async_abort(reason="reauth_key_invalid")
        except EnableBankingError as err:
            return self.async_abort(
                reason="auth_start_failed", description_placeholders={"error": _reason(err)}
            )
        self._aspsps = {a["name"]: a for a in aspsps}
        return await self.async_step_bank_auth()


class BankOptionsFlow(OptionsFlow):
    """Savings account, payday, sync interval and categorisation rules."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self.config_entry
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                banklogic.parse_rules(user_input.get(OPT_RULES, ""))
            except banklogic.RulesError as err:
                errors[OPT_RULES] = "invalid_rules"
                _LOGGER.debug("Invalid rules: %s", err)
            else:
                cleaned = dict(user_input)
                cleaned[OPT_UPDATE_HOURS] = int(cleaned[OPT_UPDATE_HOURS])
                cleaned[OPT_PAYDAY_DAY] = int(cleaned[OPT_PAYDAY_DAY])
                cleaned.setdefault(OPT_PAYDAY_ENTITY, "")
                return self.async_create_entry(data=cleaned)

        opts = {**entry.options, **(user_input or {})}
        accounts = entry.data.get(CONF_ACCOUNTS) or []
        account_options = [SelectOptionDict(value=NO_SAVINGS_ACCOUNT, label="—")] + [
            SelectOptionDict(value=account_key(a), label=account_label(a)) for a in accounts
        ]
        payday_entity = opts.get(OPT_PAYDAY_ENTITY, DEFAULT_PAYDAY_ENTITY)
        payday_key = (
            vol.Optional(OPT_PAYDAY_ENTITY, description={"suggested_value": payday_entity})
        )
        schema = vol.Schema(
            {
                vol.Required(
                    OPT_SAVINGS_ACCOUNT,
                    default=opts.get(OPT_SAVINGS_ACCOUNT, default_savings_account(accounts)),
                ): SelectSelector(SelectSelectorConfig(options=account_options)),
                payday_key: EntitySelector(
                    EntitySelectorConfig(domain=["input_datetime", "input_number", "sensor"])
                ),
                vol.Required(
                    OPT_PAYDAY_DAY, default=opts.get(OPT_PAYDAY_DAY, DEFAULT_PAYDAY_DAY)
                ): NumberSelector(
                    NumberSelectorConfig(min=1, max=31, step=1, mode=NumberSelectorMode.BOX)
                ),
                vol.Required(
                    OPT_UPDATE_HOURS, default=opts.get(OPT_UPDATE_HOURS, DEFAULT_UPDATE_HOURS)
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_UPDATE_HOURS, max=MAX_UPDATE_HOURS, step=1, unit_of_measurement="h",
                        mode=NumberSelectorMode.SLIDER,
                    )
                ),
                vol.Required(
                    OPT_RULES, default=opts.get(OPT_RULES, banklogic.DEFAULT_RULES)
                ): TextSelector(TextSelectorConfig(multiline=True)),
                vol.Required(
                    OPT_SALARY_KEYWORDS,
                    default=opts.get(OPT_SALARY_KEYWORDS, banklogic.DEFAULT_SALARY_KEYWORDS),
                ): TextSelector(),
                vol.Optional(
                    OPT_OWN_IBANS, description={"suggested_value": opts.get(OPT_OWN_IBANS, "")}
                ): TextSelector(TextSelectorConfig(multiline=True)),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
