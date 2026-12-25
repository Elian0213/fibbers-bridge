"""Adding the household entry, and its options."""

from __future__ import annotations

import re
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlowResult, ConfigSubentryData, OptionsFlow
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
)
from homeassistant.helpers.translation import async_get_translations

from ..const import (
    CONF_ACCOUNTS,
    CONF_KIND,
    DEFAULT_HOLIDAY_COUNTRY,
    DEFAULT_JOINT_NAME,
    DEFAULT_SAVINGS_NAME,
    DEFAULT_TIGHT_THRESHOLD,
    DOMAIN,
    HOUSEHOLD_UNIQUE_ID,
    KIND_HOUSEHOLD,
    NO_SAVINGS_ACCOUNT,
    OPT_GOAL_AMOUNT,
    OPT_GOAL_DATE,
    OPT_HOLIDAY_COUNTRY,
    OPT_JOINT_NAME,
    OPT_MAIN_EARNER,
    OPT_SAVINGS_ACCOUNT,
    OPT_SAVINGS_ANCHOR_AMOUNT,
    OPT_SAVINGS_ANCHOR_DATE,
    OPT_SAVINGS_NAME,
    OPT_SAVINGS_PATTERN,
    OPT_TABLE_MIN,
    OPT_TABLE_PCT,
    OPT_TABLE_TOTAL_PCT,
    OPT_TIGHT_THRESHOLD,
    SUB_CATEGORY,
    SUB_STORE,
)
from ..finance import merchants, table
from ..finance.household import account_key, account_label, default_savings_account
from ..finance.rules import DEFAULT_CATEGORIES, DEFAULT_ICON, DEFAULT_ICONS
from .config import from_entry
from .data import bank_entries, finance

PERCENT = NumberSelectorConfig(
    min=0, max=500, step=1, unit_of_measurement="%", mode=NumberSelectorMode.BOX
)
MONEY = NumberSelectorConfig(min=0, max=100_000_000, step=0.01, mode=NumberSelectorMode.BOX)
TITLE = "Household"


def holiday_countries() -> list[str]:
    """Country codes the holidays package knows (it imports its registry: executor)."""
    import holidays  # noqa: PLC0415

    return sorted(holidays.list_supported_countries())


async def _default_subentries(hass: Any) -> list[ConfigSubentryData]:
    """The default categories, named in Home Assistant's language, and store brands."""
    strings = await async_get_translations(hass, hass.config.language, "selector", {DOMAIN})
    prefix = f"component.{DOMAIN}.selector.category.options."
    categories = [
        ConfigSubentryData(
            subentry_type=SUB_CATEGORY,
            title=strings.get(prefix + key) or key.replace("_", " ").capitalize(),
            unique_id=key,
            data={
                "key": key,
                "icon": DEFAULT_ICONS.get(key, DEFAULT_ICON),
                "keywords": list(words),
                "order": order * 10,
            },
        )
        for order, (key, words) in enumerate(DEFAULT_CATEGORIES.items())
    ]
    stores: dict[str, list[str]] = {}
    for line in merchants.DEFAULT_STORE_BRANDS.splitlines():
        needle, _, brand = line.partition(":")
        stores.setdefault(brand.strip(), []).append(needle.strip())
    return categories + [
        ConfigSubentryData(
            subentry_type=SUB_STORE, title=brand, unique_id=None, data={"needles": needles}
        )
        for brand, needles in stores.items()
    ]


class HouseholdFlowMixin:
    """The household entry: added by the first bank, or from the menu."""

    async def async_step_household(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        await self.async_set_unique_id(HOUSEHOLD_UNIQUE_ID)  # type: ignore[attr-defined]
        self._abort_if_unique_id_configured()  # type: ignore[attr-defined]
        if user_input is None:
            return self.async_show_form(step_id="household")  # type: ignore[attr-defined]
        return await self._async_create_household()

    async def async_step_system(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Started by the first bank entry: no questions."""
        await self.async_set_unique_id(HOUSEHOLD_UNIQUE_ID)  # type: ignore[attr-defined]
        self._abort_if_unique_id_configured()  # type: ignore[attr-defined]
        return await self._async_create_household()

    async def _async_create_household(self) -> ConfigFlowResult:
        hass = self.hass  # type: ignore[attr-defined]
        accounts = [a for entry in bank_entries(hass) for a in entry.data.get(CONF_ACCOUNTS) or []]
        return self.async_create_entry(  # type: ignore[attr-defined]
            title=TITLE,
            data={CONF_KIND: KIND_HOUSEHOLD},
            options={OPT_SAVINGS_ACCOUNT: default_savings_account(accounts)},
            subentries=await _default_subentries(hass),
        )


class HouseholdOptionsFlow(OptionsFlow):
    """The goal, the names and the money settings. The lists (categories, rules,
    stores, own accounts, savings names, fixed costs) are subentries."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self.async_step_household(user_input)

    async def async_step_household(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                merchants.compile_savings_pattern(
                    user_input.get(OPT_SAVINGS_PATTERN) or merchants.DEFAULT_SAVINGS_PATTERN
                )
            except re.error, ValueError:
                errors[OPT_SAVINGS_PATTERN] = "invalid_savings_pattern"
            aside = from_entry(self.config_entry).set_aside
            if aside is not None and aside.account == user_input.get(OPT_SAVINGS_ACCOUNT):
                errors[OPT_SAVINGS_ACCOUNT] = "goal_set_aside"
            if not errors:
                return self.async_create_entry(data=_cleaned(user_input))
        opts = {**self.config_entry.options, **(user_input or {})}
        data = finance(self.hass)
        countries = await self.hass.async_add_executor_job(holiday_countries)
        country = opts.get(OPT_HOLIDAY_COUNTRY) or self.hass.config.country
        if country not in countries:
            country = DEFAULT_HOLIDAY_COUNTRY
        savings = str(opts.get(OPT_SAVINGS_ACCOUNT) or NO_SAVINGS_ACCOUNT)
        schema = vol.Schema(
            {
                vol.Optional(OPT_GOAL_AMOUNT): NumberSelector(MONEY),
                vol.Optional(OPT_GOAL_DATE): DateSelector(),
                vol.Required(OPT_SAVINGS_ACCOUNT, default=savings): SelectSelector(
                    SelectSelectorConfig(options=self._savings_options(savings))
                ),
                vol.Optional(OPT_MAIN_EARNER): SelectSelector(
                    SelectSelectorConfig(options=list(data.home.persons) if data else [])
                ),
                vol.Required(OPT_HOLIDAY_COUNTRY, default=country): SelectSelector(
                    SelectSelectorConfig(options=countries, mode=SelectSelectorMode.DROPDOWN)
                ),
                vol.Optional(OPT_SAVINGS_ANCHOR_AMOUNT): NumberSelector(MONEY),
                vol.Optional(OPT_SAVINGS_ANCHOR_DATE): DateSelector(),
                vol.Required(OPT_TIGHT_THRESHOLD, default=DEFAULT_TIGHT_THRESHOLD): NumberSelector(
                    MONEY
                ),
                vol.Required(OPT_JOINT_NAME, default=DEFAULT_JOINT_NAME): TextSelector(),
                vol.Required(OPT_SAVINGS_NAME, default=DEFAULT_SAVINGS_NAME): TextSelector(),
                vol.Required(
                    OPT_SAVINGS_PATTERN, default=merchants.DEFAULT_SAVINGS_PATTERN
                ): TextSelector(),
                vol.Required(OPT_TABLE_PCT, default=table.DEFAULT_PCT): NumberSelector(PERCENT),
                vol.Required(OPT_TABLE_TOTAL_PCT, default=table.DEFAULT_TOTAL_PCT): NumberSelector(
                    PERCENT
                ),
                vol.Required(OPT_TABLE_MIN, default=table.DEFAULT_MIN): NumberSelector(MONEY),
            }
        )
        return self.async_show_form(
            step_id="household",
            data_schema=self.add_suggested_values_to_schema(schema, opts),
            errors=errors,
        )

    def _savings_options(self, current: str) -> list[SelectOptionDict]:
        """No account, every bank's accounts, and savings accounts transfers name."""
        choices = {NO_SAVINGS_ACCOUNT: "—"}
        data = finance(self.hass)
        for entry in bank_entries(self.hass):
            if data is not None and (bank := data.banks.get(entry.entry_id)) is not None:
                choices |= bank.savings_choices()
            else:
                choices |= {
                    account_key(a): account_label(a) for a in entry.data.get(CONF_ACCOUNTS) or []
                }
        choices.setdefault(current, "Savings account (no recent transfers)")
        return [SelectOptionDict(value=k, label=v) for k, v in choices.items()]


def _cleaned(values: dict[str, Any]) -> dict[str, Any]:
    pattern = str(values.get(OPT_SAVINGS_PATTERN) or merchants.DEFAULT_SAVINGS_PATTERN).strip()
    return {
        OPT_GOAL_AMOUNT: float(values.get(OPT_GOAL_AMOUNT) or 0),
        OPT_GOAL_DATE: values.get(OPT_GOAL_DATE) or "",
        OPT_SAVINGS_ACCOUNT: values.get(OPT_SAVINGS_ACCOUNT) or NO_SAVINGS_ACCOUNT,
        OPT_MAIN_EARNER: values.get(OPT_MAIN_EARNER) or "",
        OPT_HOLIDAY_COUNTRY: values.get(OPT_HOLIDAY_COUNTRY) or DEFAULT_HOLIDAY_COUNTRY,
        OPT_SAVINGS_ANCHOR_AMOUNT: float(values.get(OPT_SAVINGS_ANCHOR_AMOUNT) or 0),
        OPT_SAVINGS_ANCHOR_DATE: values.get(OPT_SAVINGS_ANCHOR_DATE) or "",
        OPT_TIGHT_THRESHOLD: float(values.get(OPT_TIGHT_THRESHOLD, DEFAULT_TIGHT_THRESHOLD)),
        OPT_JOINT_NAME: str(values.get(OPT_JOINT_NAME) or DEFAULT_JOINT_NAME).strip(),
        OPT_SAVINGS_NAME: str(values.get(OPT_SAVINGS_NAME) or DEFAULT_SAVINGS_NAME).strip(),
        OPT_SAVINGS_PATTERN: pattern,
        OPT_TABLE_PCT: float(values.get(OPT_TABLE_PCT, table.DEFAULT_PCT)),
        OPT_TABLE_TOTAL_PCT: float(values.get(OPT_TABLE_TOTAL_PCT, table.DEFAULT_TOTAL_PCT)),
        OPT_TABLE_MIN: float(values.get(OPT_TABLE_MIN, table.DEFAULT_MIN)),
    }
