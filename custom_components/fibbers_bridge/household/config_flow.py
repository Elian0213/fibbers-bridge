"""Adding the household entry, and its options."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlowResult, OptionsFlow
from homeassistant.helpers.selector import (
    DateSelector,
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

from ..bank.settings import (
    CATEGORIES,
    LANGUAGE,
    LANGUAGES,
    OWN_COUNTERPARTIES,
    OWN_IBANS,
    RULES,
    SAVINGS_PATTERN,
    STORE_BRANDS,
    TABLE_MIN,
    TABLE_PCT,
    errors as settings_errors,
    settings,
)
from ..const import (
    CONF_ACCOUNTS,
    CONF_KIND,
    DEFAULT_HOLIDAY_COUNTRY,
    DEFAULT_JOINT_NAME,
    DEFAULT_SAVINGS_NAME,
    DEFAULT_TIGHT_THRESHOLD,
    HOUSEHOLD_OPTIONS,
    HOUSEHOLD_UNIQUE_ID,
    KIND_HOUSEHOLD,
    NO_SAVINGS_ACCOUNT,
    OPT_FIXED_COSTS,
    OPT_GOAL_AMOUNT,
    OPT_GOAL_DATE,
    OPT_HOLIDAY_COUNTRY,
    OPT_JOINT_NAME,
    OPT_MAIN_EARNER,
    OPT_SAVINGS_ACCOUNT,
    OPT_SAVINGS_ANCHOR_AMOUNT,
    OPT_SAVINGS_ANCHOR_DATE,
    OPT_SAVINGS_NAME,
    OPT_TIGHT_THRESHOLD,
)
from ..finance import fixed_costs
from ..finance.household import account_key, account_label, default_savings_account
from .data import bank_entries, finance

_LOGGER = logging.getLogger(__name__)

MONEY = NumberSelectorConfig(min=0, max=100_000_000, step=0.01, mode=NumberSelectorMode.BOX)
TITLE = "Household"


def holiday_countries() -> list[str]:
    """Country codes the holidays package knows (it imports its registry: executor)."""
    import holidays  # noqa: PLC0415

    return sorted(holidays.list_supported_countries())


class HouseholdFlowMixin:
    """The household entry: added with the first bank, or from the menu."""

    async def async_step_household(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        await self.async_set_unique_id(HOUSEHOLD_UNIQUE_ID)  # type: ignore[attr-defined]
        self._abort_if_unique_id_configured()  # type: ignore[attr-defined]
        if user_input is None:
            return self.async_show_form(step_id="household")  # type: ignore[attr-defined]
        return self._create_household()

    async def async_step_system(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Started by the first bank entry: no questions."""
        await self.async_set_unique_id(HOUSEHOLD_UNIQUE_ID)  # type: ignore[attr-defined]
        self._abort_if_unique_id_configured()  # type: ignore[attr-defined]
        return self._create_household()

    def _create_household(self) -> ConfigFlowResult:
        """The household options the oldest bank entry carried until 0.14 move here."""
        banks = bank_entries(self.hass)  # type: ignore[attr-defined]
        oldest = banks[0].options if banks else {}
        options = {key: oldest[key] for key in HOUSEHOLD_OPTIONS if key in oldest}
        if OPT_SAVINGS_ACCOUNT not in options:
            accounts = [a for entry in banks for a in entry.data.get(CONF_ACCOUNTS) or []]
            options[OPT_SAVINGS_ACCOUNT] = default_savings_account(accounts)
        return self.async_create_entry(  # type: ignore[attr-defined]
            title=TITLE, data={CONF_KIND: KIND_HOUSEHOLD}, options=options
        )


class HouseholdOptionsFlow(OptionsFlow):
    """The household's goal, names and money settings; its categories and rules."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="init", menu_options=["household", "categories"])

    async def async_step_household(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                fixed_costs.parse_edits(user_input.get(OPT_FIXED_COSTS, ""))
            except fixed_costs.EditsError as err:
                errors[OPT_FIXED_COSTS] = "invalid_fixed_costs"
                _LOGGER.debug("Invalid fixed-cost edits: %s", err)
            else:
                return self.async_create_entry(data=_cleaned(user_input))

        opts = {**self.config_entry.options, **(user_input or {})}
        data = finance(self.hass)
        persons = list(data.home.persons) if data else []
        countries = await self.hass.async_add_executor_job(holiday_countries)
        country = opts.get(OPT_HOLIDAY_COUNTRY) or self.hass.config.country
        if country not in countries:
            country = DEFAULT_HOLIDAY_COUNTRY
        savings = str(opts.get(OPT_SAVINGS_ACCOUNT) or NO_SAVINGS_ACCOUNT)

        def suggested(key: str) -> dict[str, Any]:
            return {"suggested_value": opts.get(key) or None}

        schema = vol.Schema(
            {
                vol.Optional(OPT_GOAL_AMOUNT, description=suggested(OPT_GOAL_AMOUNT)): NumberSelector(MONEY),
                vol.Optional(OPT_GOAL_DATE, description=suggested(OPT_GOAL_DATE)): DateSelector(),
                vol.Required(OPT_SAVINGS_ACCOUNT, default=savings): SelectSelector(
                    SelectSelectorConfig(options=self._savings_options(savings))
                ),
                vol.Optional(OPT_MAIN_EARNER, description=suggested(OPT_MAIN_EARNER)): SelectSelector(
                    SelectSelectorConfig(options=persons)
                ),
                vol.Required(OPT_HOLIDAY_COUNTRY, default=country): SelectSelector(
                    SelectSelectorConfig(options=countries, mode=SelectSelectorMode.DROPDOWN)
                ),
                vol.Optional(OPT_FIXED_COSTS, description=suggested(OPT_FIXED_COSTS)): TextSelector(
                    TextSelectorConfig(multiline=True)
                ),
                vol.Optional(
                    OPT_SAVINGS_ANCHOR_AMOUNT, description=suggested(OPT_SAVINGS_ANCHOR_AMOUNT)
                ): NumberSelector(MONEY),
                vol.Optional(OPT_SAVINGS_ANCHOR_DATE, description=suggested(OPT_SAVINGS_ANCHOR_DATE)): DateSelector(),
                vol.Required(
                    OPT_TIGHT_THRESHOLD, default=opts.get(OPT_TIGHT_THRESHOLD, DEFAULT_TIGHT_THRESHOLD)
                ): NumberSelector(MONEY),
                vol.Required(OPT_JOINT_NAME, default=opts.get(OPT_JOINT_NAME) or DEFAULT_JOINT_NAME): TextSelector(),
                vol.Required(
                    OPT_SAVINGS_NAME, default=opts.get(OPT_SAVINGS_NAME) or DEFAULT_SAVINGS_NAME
                ): TextSelector(),
            }
        )
        return self.async_show_form(step_id="household", data_schema=schema, errors=errors)

    def _savings_options(self, current: str) -> list[SelectOptionDict]:
        """No account, every bank's accounts, and savings accounts transfers name."""
        choices = {NO_SAVINGS_ACCOUNT: "—"}
        data = finance(self.hass)
        for entry in bank_entries(self.hass):
            if data is not None and (bank := data.banks.get(entry.entry_id)) is not None:
                choices |= bank.savings_choices()
            else:
                choices |= {account_key(a): account_label(a) for a in entry.data.get(CONF_ACCOUNTS) or []}
        # An unlinked account whose transfers aged out (or a bank that isn't
        # loaded) stays selectable, or the page can't be saved as it is.
        choices.setdefault(current, "Savings account (no recent transfers)")
        return [SelectOptionDict(value=k, label=v) for k, v in choices.items()]

    async def async_step_categories(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The household's rules, store brands, own accounts and savings pattern."""
        store = settings(self.hass)
        errors: dict[str, str] = {}
        if user_input is not None:
            values = {
                RULES: user_input.get(RULES) or "",
                OWN_IBANS: user_input.get(OWN_IBANS) or "",
                CATEGORIES: user_input.get(CATEGORIES) or "",
                OWN_COUNTERPARTIES: user_input.get(OWN_COUNTERPARTIES) or "",
                STORE_BRANDS: user_input.get(STORE_BRANDS) or "",
                SAVINGS_PATTERN: (user_input.get(SAVINGS_PATTERN) or "").strip(),
                LANGUAGE: user_input.get(LANGUAGE) or "auto",
                TABLE_PCT: float(user_input.get(TABLE_PCT, store.data[TABLE_PCT])),
                TABLE_MIN: float(user_input.get(TABLE_MIN, store.data[TABLE_MIN])),
            }
            errors = settings_errors(values)
            if not errors:
                await store.async_update(values)
                return self.async_create_entry(data=dict(self.config_entry.options))
        current = {**store.data, **(user_input or {})}
        multiline = TextSelector(TextSelectorConfig(multiline=True))
        schema = vol.Schema(
            {
                vol.Required(RULES, default=current[RULES]): multiline,
                vol.Optional(OWN_IBANS, description={"suggested_value": current[OWN_IBANS]}): multiline,
                vol.Optional(
                    OWN_COUNTERPARTIES, description={"suggested_value": current[OWN_COUNTERPARTIES]}
                ): multiline,
                vol.Optional(CATEGORIES, description={"suggested_value": current[CATEGORIES]}): multiline,
                vol.Required(STORE_BRANDS, default=current[STORE_BRANDS]): multiline,
                vol.Required(SAVINGS_PATTERN, default=current[SAVINGS_PATTERN]): TextSelector(),
                vol.Required(LANGUAGE, default=current[LANGUAGE]): SelectSelector(
                    SelectSelectorConfig(options=list(LANGUAGES), translation_key="language")
                ),
                vol.Required(TABLE_PCT, default=current[TABLE_PCT]): NumberSelector(
                    NumberSelectorConfig(min=0, max=500, step=1, unit_of_measurement="%", mode=NumberSelectorMode.BOX)
                ),
                vol.Required(TABLE_MIN, default=current[TABLE_MIN]): NumberSelector(MONEY),
            }
        )
        return self.async_show_form(step_id="categories", data_schema=schema, errors=errors)


def _cleaned(values: dict[str, Any]) -> dict[str, Any]:
    return {
        OPT_GOAL_AMOUNT: float(values.get(OPT_GOAL_AMOUNT) or 0),
        OPT_GOAL_DATE: values.get(OPT_GOAL_DATE) or "",
        OPT_SAVINGS_ACCOUNT: values.get(OPT_SAVINGS_ACCOUNT) or NO_SAVINGS_ACCOUNT,
        OPT_MAIN_EARNER: values.get(OPT_MAIN_EARNER) or "",
        OPT_HOLIDAY_COUNTRY: values.get(OPT_HOLIDAY_COUNTRY) or DEFAULT_HOLIDAY_COUNTRY,
        OPT_FIXED_COSTS: values.get(OPT_FIXED_COSTS) or "",
        OPT_SAVINGS_ANCHOR_AMOUNT: float(values.get(OPT_SAVINGS_ANCHOR_AMOUNT) or 0),
        OPT_SAVINGS_ANCHOR_DATE: values.get(OPT_SAVINGS_ANCHOR_DATE) or "",
        OPT_TIGHT_THRESHOLD: float(values.get(OPT_TIGHT_THRESHOLD, DEFAULT_TIGHT_THRESHOLD)),
        OPT_JOINT_NAME: str(values.get(OPT_JOINT_NAME) or DEFAULT_JOINT_NAME).strip(),
        OPT_SAVINGS_NAME: str(values.get(OPT_SAVINGS_NAME) or DEFAULT_SAVINGS_NAME).strip(),
    }
