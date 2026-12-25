"""The household's lists, each a config subentry a person adds, edits or deletes."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigSubentryFlow, SubentryFlowResult
from homeassistant.helpers.selector import (
    BooleanSelector,
    DateSelector,
    IconSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
)

from ..const import (
    SUB_AMOUNT_RULE,
    SUB_CATEGORY,
    SUB_FIXED_COST,
    SUB_OWN_ACCOUNT,
    SUB_SAVINGS_ACCOUNT,
    SUB_STORE,
)
from ..finance.rules import DEFAULT_ICON, slug
from ..finance.set_aside import PURPOSES
from .config import PURPOSE, set_aside_data, set_aside_problem
from .data import savings_accounts

MONEY = NumberSelector(
    NumberSelectorConfig(min=0, max=1_000_000, step=0.01, mode=NumberSelectorMode.BOX)
)
WORDS = TextSelector(TextSelectorConfig(multiple=True))
NAME = TextSelector()
NOT_SET_ASIDE = "nothing"


def _words(values: Any) -> list[str]:
    return [w.strip().lower() for w in values or () if str(w).strip()]


class _ListFlow(ConfigSubentryFlow):
    """Add and edit one kind of subentry; a subclass says which fields and how
    the form turns into a title and data."""

    _kept: tuple[str, ...] = ()  # data the form doesn't show, kept on reconfigure

    def _schema(self, values: dict[str, Any]) -> dict[Any, Any]:
        raise NotImplementedError

    def _entry(self, user_input: dict[str, Any]) -> tuple[str, dict[str, Any]] | str:
        """(title, data), or an error key."""
        raise NotImplementedError

    def _form(
        self, step_id: str, values: dict[str, Any], error: str | None = None
    ) -> SubentryFlowResult:
        schema = vol.Schema(self._schema(values))
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(schema, values),
            errors={"base": error} if error else None,
        )

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        if user_input is None:
            return self._form("user", {})
        result = self._entry(user_input)
        if isinstance(result, str):
            return self._form("user", user_input, result)
        title, data = result
        return self.async_create_entry(title=title, data=data)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        subentry = self._get_reconfigure_subentry()
        if user_input is None:
            return self._form("reconfigure", {"name": subentry.title, **subentry.data})
        result = self._entry(
            {**{k: subentry.data[k] for k in self._kept if k in subentry.data}, **user_input}
        )
        if isinstance(result, str):
            return self._form("reconfigure", user_input, result)
        title, data = result
        return self.async_update_and_abort(self._get_entry(), subentry, title=title, data=data)


class CategoryFlow(_ListFlow):
    """A category: its name, icon, display order and the keywords that pick it."""

    _kept = ("key",)

    def _schema(self, values: dict[str, Any]) -> dict[Any, Any]:
        return {
            vol.Required("name"): NAME,
            vol.Optional("icon", default=values.get("icon") or DEFAULT_ICON): IconSelector(),
            vol.Optional("keywords"): WORDS,
            vol.Optional("order", default=values.get("order", 50)): NumberSelector(
                NumberSelectorConfig(min=0, max=999, step=1, mode=NumberSelectorMode.BOX)
            ),
        }

    def _entry(self, user_input: dict[str, Any]) -> tuple[str, dict[str, Any]] | str:
        name = str(user_input["name"]).strip()
        if not (key := user_input.get("key") or slug(name)):
            return "invalid_name"
        return name, {
            "key": key,
            "icon": user_input.get("icon") or DEFAULT_ICON,
            "keywords": _words(user_input.get("keywords")),
            "order": int(user_input.get("order") or 0),
        }


class AmountRuleFlow(_ListFlow):
    """Payments matching a keyword and an amount (exact, or a range) go to a category."""

    def _schema(self, values: dict[str, Any]) -> dict[Any, Any]:
        entry = self._get_entry()
        categories = [
            SelectOptionDict(value=s.data["key"], label=s.title)
            for s in entry.subentries.values()
            if s.subentry_type == SUB_CATEGORY
        ]
        return {
            vol.Required("category"): SelectSelector(SelectSelectorConfig(options=categories)),
            vol.Required("keywords"): WORDS,
            vol.Optional("amounts"): WORDS,
            vol.Optional("min"): MONEY,
            vol.Optional("max"): MONEY,
        }

    def _entry(self, user_input: dict[str, Any]) -> tuple[str, dict[str, Any]] | str:
        try:
            amounts = [
                round(float(str(a).replace(",", ".")), 2) for a in user_input.get("amounts") or ()
            ]
        except ValueError:
            return "invalid_amounts"
        low, high = user_input.get("min"), user_input.get("max")
        if not amounts and (low is None or high is None or low > high):
            return "invalid_amounts"
        keywords = _words(user_input.get("keywords"))
        if not keywords:
            return "invalid_keywords"
        shown = " | ".join(f"{a:.2f}" for a in amounts) if amounts else f"{low:.2f}–{high:.2f}"
        return f"{', '.join(keywords)} @ {shown}", {
            "category": user_input["category"],
            "keywords": keywords,
            "amounts": amounts,
            "min": None if amounts else low,
            "max": None if amounts else high,
        }


class StoreFlow(_ListFlow):
    """A store brand and the words of shop names that are that brand."""

    def _schema(self, values: dict[str, Any]) -> dict[Any, Any]:
        return {vol.Required("name"): NAME, vol.Required("needles"): WORDS}

    def _entry(self, user_input: dict[str, Any]) -> tuple[str, dict[str, Any]] | str:
        needles = _words(user_input.get("needles"))
        return (
            (str(user_input["name"]).strip(), {"needles": needles})
            if needles
            else "invalid_keywords"
        )


class OwnAccountFlow(_ListFlow):
    """An account elsewhere that is the household's own: a wallet, another bank. An
    answered question can have added a person, whose name has to match whole."""

    _kept = ("whole_name",)

    def _schema(self, values: dict[str, Any]) -> dict[Any, Any]:
        return {vol.Required("name"): NAME, vol.Required("match"): WORDS}

    def _entry(self, user_input: dict[str, Any]) -> tuple[str, dict[str, Any]] | str:
        match = [str(m).strip() for m in user_input.get("match") or () if str(m).strip()]
        if not match:
            return "invalid_keywords"
        whole = {"whole_name": True} if user_input.get("whole_name") else {}
        return str(user_input["name"]).strip(), {"match": match, **whole}


class SavingsAccountFlow(_ListFlow):
    """A name for one of the household's savings accounts, and what it's set aside for."""

    def _schema(self, values: dict[str, Any]) -> dict[Any, Any]:
        found = savings_accounts(self.hass)
        options = [
            SelectOptionDict(value=a["id"], label=f"{a['name']} ({a['number']})") for a in found
        ]
        if (current := values.get("account")) and current not in {o["value"] for o in options}:
            options.append(SelectOptionDict(value=current, label=current))
        return {
            vol.Required("account"): SelectSelector(SelectSelectorConfig(options=options)),
            vol.Required("name"): NAME,
            vol.Required(PURPOSE, default=NOT_SET_ASIDE): SelectSelector(
                SelectSelectorConfig(
                    options=[NOT_SET_ASIDE, *PURPOSES], translation_key="set_aside_for"
                )
            ),
            vol.Optional("balance"): MONEY,
            vol.Optional("date"): DateSelector(),
        }

    def _entry(self, user_input: dict[str, Any]) -> tuple[str, dict[str, Any]] | str:
        account, name = user_input["account"], str(user_input["name"]).strip()
        purpose = user_input.get(PURPOSE) if user_input.get(PURPOSE) in PURPOSES else None
        balance, day = user_input.get("balance"), user_input.get("date")
        linked = any(a["linked"] for a in savings_accounts(self.hass) if a["id"] == account)
        if purpose and (
            problem := set_aside_problem(self._get_entry(), account, balance, day, linked=linked)
        ):
            return problem
        return name, {"account": account, **set_aside_data(purpose, balance, day, linked=linked)}


class FixedCostFlow(_ListFlow):
    """A correction to the fixed costs found: rename, leave out, or add one."""

    def _schema(self, values: dict[str, Any]) -> dict[Any, Any]:
        return {
            vol.Required("name"): NAME,
            vol.Optional("match"): NAME,
            vol.Optional("ignore", default=bool(values.get("ignore"))): BooleanSelector(),
            vol.Optional("day"): NumberSelector(
                NumberSelectorConfig(min=1, max=31, step=1, mode=NumberSelectorMode.BOX)
            ),
            vol.Optional("amount"): MONEY,
            vol.Optional("owner"): NAME,
        }

    def _entry(self, user_input: dict[str, Any]) -> tuple[str, dict[str, Any]] | str:
        name = str(user_input["name"]).strip()
        day, amount = user_input.get("day"), user_input.get("amount")
        if (day is None) != (amount is None):
            return "invalid_fixed_cost"
        return name, {
            "match": str(user_input.get("match") or name).strip(),
            "ignore": bool(user_input.get("ignore")),
            "day": int(day) if day else None,
            "amount": float(amount) if amount else None,
            "owner": str(user_input.get("owner") or "").strip() or None,
        }


SUBENTRY_FLOWS: dict[str, type[ConfigSubentryFlow]] = {
    SUB_CATEGORY: CategoryFlow,
    SUB_AMOUNT_RULE: AmountRuleFlow,
    SUB_STORE: StoreFlow,
    SUB_OWN_ACCOUNT: OwnAccountFlow,
    SUB_SAVINGS_ACCOUNT: SavingsAccountFlow,
    SUB_FIXED_COST: FixedCostFlow,
}
